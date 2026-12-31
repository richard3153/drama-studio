"""分镜流水线（#301）：层 2「场景 → 镜头表」+ 层 3「单镜 → 画面」。

## 为什么要拆两层（2026-12-17 本机实测，8GB 卡）

现状（`script_service._breakdown_scene`）一次调用要带：

    CUTTING_RULES + RHYTHM_RULES + 语法档 + 转场 + 镜头任务表 + 节拍表 + 30+ 字段 schema
    = 6559 字 ≈ 3900 prompt token

8k 上下文里只剩 2k 给正文和输出，于是每 4 行切一段、每段只敢出 3~6 镜，
而且 1200 token 以内就被切断（实测 4b 22.5s / 8b 35.8s 都交了断 JSON）。

拆层后的实测（同机、同模型、关思考）：

    单镜任务（瘦 system）：prompt 427 token、输出 131 token、4b 5.8s / 8b 7.0s，JSON 完整
    三镜塞一次：4b 只回 1 镜（漏 2 镜）／8b 正确 3 镜 8.6s

结论：**切镜要看全场，交给 8b 一次只出「镜头表」（16 个瘦字段）；
画面落地只看一镜，交给 4b 每镜一次。** 两边都不再撞输出预算。

## 分工边界（重要）

- 层 2 负责"切几刀、谁在画面里、多大景别、镜头动不动"——这些要跨镜看阶梯，单镜看不出来；
- 层 3 只负责"这一镜画成什么样"——`subject_action`（身体部位级）/构图/局部光/接触/特效；
- **最终英文提示词仍然由 `shot_service` 的模板 + 词库组装**，层 3 不产出英文提示词，
  避免 LLM 文本和风格锁/负面词库/物理守卫两套体系打架（这是 #90~#96 反复踩过的坑）。

## 失败策略

- 层 2 整场失败 → 由调用方回落到老的分段拆解（`_breakdown_scene`），不丢整集；
- 层 3 单镜失败 → 用层 2 的 `brief` 当 `subject_action` 兜底，记进 `_detail_failed`，
  镜头照样入库（宁可描述粗一点，也不要让一镜失败把整场拖下水）。
"""
from __future__ import annotations

import json
import os
import re
from typing import Callable

from ..adapters.ollama_adapter import OllamaAdapter, effective_model
from .. import settings as app_settings

# 层 2 的瘦 schema：只保留"切镜决策"必须的字段。
# 30+ 字段的老 schema 正是把输出预算吃光的元凶（schema 本身 2459 字）。
PLAN_SCHEMA = {
    "shots": [{
        "no": 1,
        "duration": 4,
        "shot_size": "远景/全景/中景/近景/特写",
        "camera_move": ("固定|推|拉|移|跟|升|降|摇|环绕|旋转|甩镜|抖动|呼吸|俯仰|斜移|"
                        "遮挡|变焦眩晕|升降旋转|POV|穿梭|追随平移|背后跟拍|侧向平移|"
                        "仰拍推进|低位前冲|横向甩移|快速拉远|俯冲|环绕升空|静止特写|越肩|"
                        "对角站位|分离到同框|双人环绕|多维运动"),
        "camera_speed": "slow|normal|fast|whip",
        "camera_angle": "平视|俯拍|仰拍|过肩|POV|航拍|斜角",
        "framing_end": "落幅景别（只有运镜镜需要；固定镜填空串）",
        "beat": "hook|pressure|escalation|turn|peak|cliffhanger|atmosphere",
        "task": "establish|reveal|action|reaction|insert|transition",
        "characters": ["入镜角色名（只能引用资产清单）"],
        "props": ["本镜动作里真的出现的道具名（没有就空数组）"],
        "dialogue": "本镜台词原文（无则空串；多句用换行，格式「角色名（语气）：台词」）",
        "state": "本镜结束时的持久状态（流血/湿透/攥着某物；无则空串）",
        "transition_in": "hard_cut|match_cut|whip_pan|object_pass|light_flash|dissolve",
        "brief": "这一镜拍什么（中文 ≤25 字：画面主体 + 动作，不写氛围不写形容词）",
        # 【#359】覆盖账：剧本每个动作行前都带〔n〕编号，本镜必须老实报出它拍的是哪几条。
        # 程序拿这份账做"零漏拍"校验（漏了就自动补镜），所以不许为了好看把编号凑满。
        "covers": [2],
        # 【#332】导演思维：切这一刀的理由。与 camera_motivation（镜头为什么动）分开：
        # 这条回答"为什么从上一个信息切到这一个信息"，写不出就说明这刀只是好看。
        "why": "切这一刀的理由（中文 ≤12 字：揭示信息/情绪转折/空间关系/节奏打断/"
               "观众判断变化；禁止写“好看/氛围/电影感/过渡”）",
        "scene_intent": "本场意图（中文 ≤30 字：这场戏讲什么 + 观众该感受什么；"
                        "只在本场第 1 镜填，其余留空串）",
        "posture": {"角色名": "sit|stand|kneel|crouch|lie|run|walk|lean"},
        "axis_left": "画面左侧固定站谁（只在本场第 1 镜填，其余留空串）",
        "axis_right": "画面右侧固定站谁（只在本场第 1 镜填，其余留空串）",
        "light_baseline": "本场主光基线（只在本场第 1 镜填：主光方向+色温+明暗反差）",
        # 【#345】镜头账本三字段（落 shot_ledger 表，由 shot_guard 做零 LLM 校验）。
        # 不要写成长句——这三个字段是"给程序判的"，不是"给模型看的形容词"。
        "visible_evidence": "观众在这镜必须看见的证据（中文 ≤20 字：哪个物件/哪个动作结果；"
                            "没有就空串）",
        "size_limit": "本镜景别硬限制（如「禁特写」「只准中景/近景」；用户或导演没规定就空串）",
        "depends_on": [3],   # 依赖的前几镜镜号（本镜要继承它的状态/道具/位置）；没有就空数组
    }]
}

# 层 3 的 schema：一镜的画面落地字段，全部中文（英文由后台词库组装）。
DETAIL_SCHEMA = {
    "subject_action": "谁 + 哪个身体部位 + 做什么 + 朝向（中文 ≤20 汉字，禁止形容词）",
    "composition": "构图（**必填**：主体在画面左侧/右侧/中间/前景 + 构图法如 三分/居中/过肩/对称）",
    "blocking": "多人镜必填：谁在画面左、谁在右、谁在前景（如 周城在左侧、苏芮在右侧）；单人镜空串",
    "light": "本镜**局部**光源（中文 ≤20 汉字，如 手机屏从下方照亮下巴）；没有额外光源填空串",
    "atmosphere": "氛围（中文，可空串）",
    "flare": "强光源直射镜头时：在画面哪一侧 + 什么色（无则空串）",
    "contact_kind": "none|grip|weight|open",
    "contact": "谁碰谁 + 碰到哪个部位 + 力往哪去（无接触空串）",
    "vfx_type": "none|slow_motion|time_freeze|glow|energy|explosion|lightning|rain|fog|petals|light_rays|wind|shatter|water|flashback",
    "vfx_note": "特效是什么 + 什么时机触发 + 环境如何反应（无则空串）",
    "impact_at": "打击命中在本镜第几秒（仅打斗/碰撞镜，如 1.8；无则空串）",
    "sfx": "本镜音效（如 雨声/车门开合；无则空串）",
    "end_action": "动作结束时的姿态（无则空串）",
}

# 层 2 单次最多拆几条叙事行 / 出几镜。
# 【实测 2026-12-17】ep12 单场 57 块：4 块/次 ≈12.5s 出 3 镜，6 块/次 ≈20s 出 3 镜。
# 4 块一档总耗时更省，且 3 镜的输出预算（700）不会被写断。
_PLAN_CHUNK_BLOCKS = 4
_PLAN_SHOTS_SOFT_MAX = 5
# 层 2 / 层 3 的上下文与输出预算：4096 足够（规则 2000 token + 剧本 300 + 输出 700）。
# 刻意不用 8192——8GB 卡上 KV cache 多一倍，模型会往 CPU 掉页，实测 8b+8k 一次调用 5 分钟起。
# 【#332】导演思维注入后 system 长了约 340 字（≈250 token）：4096 会把尾部的
# 输出格式要求截掉（Ollama 是从尾部截），所以层 2/层 3 各抬一档到 5120，
# 仍远低于 8192 的掉页阈值。
# 【#333/#335】视觉宪法 + 三层范式又加了约 400 字，且实测 system 已 4165 字符（≈2600 token），
# 叠上剧本块与资产清单后留给输出的只剩几百 token，而尾部正是输出格式要求 → 再抬一档到 6144。
# 【#345】账本三字段（visible_evidence / size_limit / depends_on）每镜多约 15~30 token，
# 输出预算从 900 抬到 1024；上下文仍用 6144（8G 卡掉页阈值之上，不再抬）。
_PLAN_CTX = 6144
_PLAN_PREDICT = 1024
_DETAIL_CTX = 4608
_DETAIL_PREDICT = 420


def _setting(key: str, default: str = "") -> str:
    try:
        return str(app_settings.get("server", key) or default).strip()
    except Exception:
        return default


def breakdown_mode() -> str:
    """拆解模式：pipeline（新流水线）/ chunk（老的分段拆解）。"""
    m = _setting("breakdown_mode", "pipeline").lower()
    return "chunk" if m == "chunk" else "pipeline"


def _ollama_models() -> list[str]:
    """本机 ollama 已有的模型名（失败返回空表，交给调用方兜底）。"""
    import httpx
    url = _setting("ollama_url", "http://127.0.0.1:11434")
    try:
        r = httpx.get(f"{url.rstrip('/')}/api/tags", timeout=5)
        r.raise_for_status()
        return [str(m.get("name") or "") for m in (r.json().get("models") or [])]
    except Exception:
        return []


def plan_model() -> str:
    """层 2（切镜）模型：【#394】交给 llm_router 按 `plan` 角色挑。

    历史（仍作参考）：这台 8GB 卡上 8b + 8k 上下文会往 CPU 掉页，一次 1600 token 的
    镜头表能跑 5 分钟；4b 同任务 12.5~20s。现在路由器把"塞不塞得进显存"算进去了，
    面板里 `server.breakdown_plan_model` 或 `llm.plan_model` 写了就钉死。
    """
    want = (_setting("breakdown_plan_model", "") or "").strip()
    models = _ollama_models()
    if want and (not models or want in models):
        return want
    try:
        from . import llm_router
        return llm_router.pick("plan", 1600)[0]
    except Exception:
        return effective_model()


def shot_model() -> str:
    """层 3（单镜画面）模型：走 `breakdown` 角色（同一个长 JSON 链路）。"""
    try:
        from . import llm_router
        return llm_router.pick("breakdown", 2000)[0]
    except Exception:
        return effective_model()


def _assets_text(assets: dict) -> str:
    chars = "\n".join(f"- {c['name']}：{str(c.get('look') or '')[:60]}"
                      for c in (assets.get("characters") or [])) or "（无）"
    scenes = "\n".join(f"- {s['name']}" for s in (assets.get("scenes") or [])) or "（无）"
    props = "\n".join(f"- {p['name']}" for p in (assets.get("props") or [])) or "（无）"
    return (f"【已确认角色（characters 只能填这些名字）】\n{chars}\n"
            f"【已确认场景】\n{scenes}\n"
            f"【已确认道具（props 只能填这些名字）】\n{props}")


def _plan_system(project_name: str, constitution: str = "") -> str:
    from . import script_service as S
    from . import shot_grammar as G
    from . import golden_structure as golden
    from . import director_thinking as DT
    schema = json.dumps(PLAN_SCHEMA, ensure_ascii=False)
    return (
        f"你是拥有20年资历的影视导演，为短剧《{project_name}》做**切镜决策**："
        "把剧本段落拆成镜头表，只决定「切几刀、每刀拍什么、多大景别、镜头动不动」。\n\n"
        # 【#333】视觉宪法：项目级色调/风格 token/画幅/镜头语言基线，整集共用一套
        + (f"{constitution}\n\n" if constitution else "")
        # 【#332】导演思维：每刀必须有理由（why），写不出就说明只是好看
        + f"{DT.CUT_BLOCK}\n\n"
        f"{S.CUTTING_RULES}\n\n{S.RHYTHM_RULES}\n\n{G.profile_text()}\n\n"
        f"{golden.tasks_guide()}\n{golden.episode_beat_plan(90)}\n\n"
        "输出 JSON，结构严格遵守：\n" + schema + "\n"
        "铁律：\n"
        "- 每镜 3~6 秒；镜数不限，戏多就多拆，**不许把两件事压进一镜**，也不许为凑数注水\n"
        # 【#359】why 全空的现场：P23 25 镜 no_why=[1..25]，导演思维审计等于废掉。
        # 小模型会把 why 当"可选备注"整列省掉，所以这里写成无效判据。
        "- **why 是必填项**：每镜都要写「为什么从上一镜切到这一镜」（≤12 字），"
        "整列留空 = 这条镜头表不合格，会被程序打回\n"
        "- brief 只写「画面主体 + 动作」，≤25 汉字；氛围/光影/修辞留给后面的环节\n"
        "- characters / props 只能引用资产清单里的名字；清单里没有的人或物写进台词或 brief 也算，"
        "但**不要自己起新名字**——新实体由后续环节统一登记\n"
        "- 本镜动作里真的出现（拿着/摊开/指着/看着/被用上）的道具才写进 props，其余一个都不要写\n"
        "- 室内镜不写降水；单镜里只允许一个人物动作回合 + 一个入场事件\n"
        "- 每场第 1 镜填 axis_left / axis_right / light_baseline，其余镜头这三项留空串\n"
        "- 相邻镜景别至少差一级，禁止连续同景别（除非是刻意排比）\n"
        # 【#418】30 种运镜（用户图：远蓝乐《30 种运镜大全》+ PixTV 五页实战）按"戏"选，
        # 而不是每镜都"推"。这里只给分组要点，35 条全列会把层 2 的输出预算吃光。
        "- **运镜按戏选**（有由头才动，写不出由头填「固定」）：\n"
        "  · 建置/交代 → 由远到近、摇、升、拉（先给空间再给人）\n"
        "  · 情绪逼近 → 推（slow）、静止特写（机位不动，让微表情承戏）\n"
        "  · 对峙/关系 → 越肩、对角站位、双人环绕、环绕\n"
        "  · 打斗/冲击 → 低位前冲、横向甩移、俯冲、快速拉远、追随平移、抖动\n"
        "  · 转折/心理 → 变焦眩晕（希区柯克）、斜移（不安）、旋转（失控）、环绕升空\n"
        "  · 转场/主观 → 甩镜、遮挡（前景掠过）、穿梭（穿过窄缝）、POV、背后跟拍\n"
        "  · 高档运镜（旋转/甩镜/变焦眩晕/升降旋转/多维运动）全片不超过 20%，"
        "同一运镜不许连续 4 刀；镜头不能全片不动（图里口诀：镜头动起来才有故事感）\n"
        "- **只输出 JSON，不要再输出其它文字**"
    )


def _detail_system() -> str:
    from . import director_thinking as DT
    from . import storyboard_skill as SB
    return (
        "你是短剧的分镜摄影师，只把一个**已经定好的镜头**写成可执行的画面描述。\n"
        # 【#332】导演思维：用手段写，不用形容词写
        f"{DT.DETAIL_BLOCK}\n"
        # 【#333】三层提示词范式：基础设定 / 氛围画质 / 画面内容，三层不许互相串
        f"{SB.THREE_LAYER_HINT}\n"
        "铁律：\n"
        "- 只输出 JSON；一镜只写一件事，不许把别的镜头的内容写进来\n"
        "- subject_action 写到身体部位级（谁 + 哪个部位 + 做什么 + 朝向），禁止形容词和氛围词；"
        "**只能是一句话**，不要输出数组或对象\n"
        "- subject_action 必须就是「本镜要拍」那一件事，**不许换成别的动作**"
        "（例：本镜要拍「水里漂着的信封」，就不能写成「主角把工牌塞进口袋」）\n"
        "- composition 必填：写清主体在画面左/右/中/前景 + 构图法（三分/居中/过肩/对称）\n"
        "- light 只写这一镜的**局部**光源；主光方向由本场基线决定，不要重新指定\n"
        "- 画面里出现的道具只能是给定清单里的，没给的一个都不要写\n"
        "- 室内/车厢/电梯里不许出现雨丝、雨点、积水、湿透的地面\n"
        "- 没有强光直射镜头就填空串；没有特效填 none；没有接触填 none\n"
        "- 所有字段都用中文（camera/vfx/contact 的枚举值除外）"
    )


def _numbered_blocks_text(scene: dict, blocks: list[dict], bindex: dict) -> str:
    """动作行带全局编号的剧本正文（`〔3〕△...`），供层 2 报 covers 用。

    【#359 冒烟 P23 现场】玄幻仙侠场 9 条动作行，模型只用 8 镜就把"墨瞳咬虎妖头颅"
    和"剑刺虎妖心脏、尸体化金光"两条整段丢了，换成"林尘蹬腿站起/瞳孔收缩"这类
    自己编的动作 —— 断剑刺妖是这集的核心转折，丢了整段戏就没了因果。
    根因不是提示词不严，而是模型压缩时**没有任何账可对**：漏了也没人知道。
    编号 + covers 让"哪条没拍"变成可计算的事实，再由 `_cover_gaps` 补镜。
    """
    out = [f"{scene.get('no')}-{scene.get('name')}[{scene.get('int_ext')}][{scene.get('tod')}]"]
    for b in blocks:
        tag = f"〔{bindex.get(id(b), 0)}〕"
        if b.get("type") == "dialogue":
            emo = f"({b['emotion']})" if b.get("emotion") else ""
            out.append(f"{tag}{b['speaker']}{emo}:{b['text']}")
        elif b.get("type") == "sfx":
            out.append(f"{tag}【音效】{b['text']}")
        elif b.get("type") == "subtitle":
            out.append(f"{tag}【字幕】{b['text']}")
        else:
            out.append(f"{tag}△{b['text']}")
    return "\n".join(out)


def _covers_of(sh: dict) -> list[int]:
    """读镜头表里的 covers → 去重升序的整数列表（脏值一律丢）。"""
    raw = sh.get("covers")
    vals = raw if isinstance(raw, list) else []
    nums = []
    for v in vals:
        try:
            n = int(str(v).strip().strip("〔〕[]"))
        except Exception:
            continue
        if n > 0:
            nums.append(n)
    return sorted(set(nums))


def _cover_gaps(blocks: list[dict], bindex: dict, plan_shots: list[dict]) -> list[int]:
    """哪些动作行一条镜头都没认领（只算 △ 动作行；音效/字幕行不需要镜头）。"""
    covered: set[int] = set()
    for sh in plan_shots:
        covered.update(_covers_of(sh))
    gaps = []
    for b in blocks:
        if (b.get("type") or "") != "action":
            continue
        n = bindex.get(id(b), 0)
        if n and n not in covered:
            gaps.append(n)
    return gaps


def _sort_by_cover(plan_shots: list[dict]) -> list[dict]:
    """按 covers 最小号排序，让补出来的镜头落回它该在的叙事位置。"""
    def key(sh):
        c = _covers_of(sh)
        return c[0] if c else 10 ** 6
    return sorted(plan_shots, key=key)


# 【#359 二道闸】`covers` 是模型自己报的账，实测会"虚报"：P23 第二轮它把
# 「墨瞳嘶吼咬住虎妖头颅」「剑光直刺心脏」都填进了 covers，画面却只有
# 「墨瞳尖牙微张」「断剑推离掌心三寸」—— 编号对上了，戏还是没拍。
# 所以再加一道**内容对账**：把动作行切成 2 字词元，去掉人名/道具名（那些是
# 谁在演，不是演了什么）后，要求镜头文本里至少命中一个**特有词元**。
# 零命中 = 这条动作行事实上没被拍 → 由代码直接补镜，不再问模型愿不愿意。
_BEAT_STOP = set("""一声 一只 一个 一柄 一道 一片 一阵 一头 一具 一丝 一点 一双 一股
自己 身体 手中 手里 身上 身后 面前 眼前 之上 之下 中间 然后 随即 猛然 缓缓 突然 瞬间
的时 时候 已经 正在 开始 继续 一样 这样 那样 因为 所以 但是 而且 没有 不是 就是 只能
左右 上下 前后 内外 远近 高低 一切 所有 整个 满身 各自 彼此 无声 用力 轻轻 重重""".split())


def _beat_tokens(text: str) -> set[str]:
    """动作行 → 特有 2 字词元集合（粗粒度即可，目标是"抓不到特征就报警"）。"""
    s = re.sub(r"[\s，。、,；;：:！!？?“”\"'…—·（）()\[\]【】△]", "", text or "")
    if len(s) < 2:
        return set()
    toks = {s[i:i + 2] for i in range(len(s) - 1)}
    return {t for t in toks if t not in _BEAT_STOP}


# 血腥词：平台合规不允许正面呈现，也正好是模型"拒写"的触发点。
# 处理方式不是删整条动作，而是把这一小句换成等价的无血表达 —— 戏保住、合规也过。
_GORE_SWAP = (
    ("鲜血喷溅", "劲风卷起洞壁石屑"), ("鲜血四溅", "劲风卷起洞壁石屑"),
    ("鲜血淋漓", "暗色气浪翻涌"), ("鲜血", "暗色气浪"),
    ("头颅", "兽首"), ("咬住", "咬向"), ("撕咬", "扑咬"),
    ("尸体崩解", "妖躯崩解"), ("尸体", "妖躯"),
    ("刺穿", "贯穿"), ("刺入", "贯入"),
)


def _beat_sanitize(text: str) -> str:
    out = text or ""
    for a, b in _GORE_SWAP:
        out = out.replace(a, b)
    return re.sub(r"\s+", " ", out).strip()


def _beat_gap_detail(blocks: list[dict], bindex: dict, plan_shots: list[dict],
                     names: set[str]) -> list[dict]:
    """内容对账：返回真正没被拍到的动作行 [{"n","text"}]。

    判定只看"演了什么"：命中任意非人名/非道具名的特有词元即算拍到。
    """
    shot_texts = []
    for sh in plan_shots:
        own = [str(sh.get(k) or "") for k in ("brief", "subject_action")]
        shot_texts.append("".join(own))
    pool = set()
    for t in shot_texts:
        pool |= _beat_tokens(t)
    gaps = []
    for b in blocks:
        if (b.get("type") or "") != "action":
            continue
        n = bindex.get(id(b), 0)
        bt = _beat_tokens(str(b.get("text") or ""))
        bt = {t for t in bt if t not in names and not any(t in nm or nm in t for nm in names if len(nm) >= 2)}
        if not bt:
            continue
        if not (bt & pool):
            gaps.append({"n": n, "text": str(b.get("text") or "")})
    return gaps


def _fallback_shots(gaps: list[dict], sizes: list[str]) -> list[dict]:
    """模型不肯补的漏拍动作，直接由代码出镜头表（层 3 仍会把它写成画面）。"""
    out = []
    order = ["中景", "近景", "全景", "特写"]
    for i, g in enumerate(gaps[:4]):
        txt = _beat_sanitize(g["text"])
        brief = txt[:24]
        out.append({
            "no": 0,
            "duration": 3,
            "shot_size": order[i % len(order)],
            "camera_move": "固定",
            "camera_speed": "normal",
            "camera_angle": "平视",
            "framing_end": "",
            "beat": "escalation",
            "task": "action",
            "characters": [],
            "props": [],
            "dialogue": "",
            "state": "",
            "transition_in": "hard_cut",
            "brief": brief or "复现剧本动作",
            # 关键：covers 直接写死这条动作行，后续对账不会再判它漏
            "covers": [g["n"]],
            "why": "剧本明确要求的动作",
            "scene_intent": "",
            "posture": {},
            "axis_left": "", "axis_right": "", "light_baseline": "",
            "visible_evidence": brief[:20],
            "size_limit": "", "depends_on": [],
            "_forced": 1,
        })
    return out


def _soft_cover(blocks: list[dict], bindex: dict, plan_shots: list[dict]) -> list[dict]:
    """【#388-X 三道闸：软覆盖】补镜两闸跑完仍有动作行没成镜时，把它并进最近的既有镜头。

    前两闸一道靠模型"补这几条"，一道靠代码硬补镜头，都建立在一个前提上：这一场还放得下
    新镜头。实际不总成立 —— 场景时长预算已经顶到上限、或者模型第二次仍旧漏写，于是
    `uncovered_beats` 就成了一份"知道了但没修"的清单（P27 12 条 / P28 10 条 / P29 4 条）。
    软覆盖不再加镜：把这条动作行的原文并到**同场位置最近**的镜头里，写成 `extra_action`，
    由层 3 / 提示词一起看见 —— 至少这一刀画面上有这件事，而不是账上记着缺。

    返回被软覆盖的 [{"n","shot","text"}]。
    """
    covered: set[int] = set()
    for sh in plan_shots:
        covered.update(_covers_of(sh))
    todo = []
    for b in blocks:
        if (b.get("type") or "") != "action":
            continue
        n = bindex.get(id(b)) or 0
        if n and n not in covered:
            todo.append({"n": n, "text": str(b.get("text") or "").strip()})
    if not todo or not plan_shots:
        return []
    # 【#388-AA】层 3 实跑（P27 ep15 任务 2672）暴露两件事：
    #   ① pipeline 通道的 plan_shots **不带 covers**，`abs(10**6 - n)` 对每镜都相等 →
    #      8 条动作行全压到最后那一镜，s25 的动作句变成 5 个分句拼起来的长串，
    #      3 秒的镜头根本演不了；
    #   ② 剧本里被误判成 action 的音效/旁白/镜头说明行（"电话那头传来一个沙哑的声音"、
    #      "镜头急速拉近在沈砚震惊而痛苦的表情上"）也被并进了动作句。
    # 修法：不可演的跳过并单独记账；其余按动作行顺序等比铺到候选镜头（下面是主循环）。
    _NOT_STAGEABLE = ("传来", "电话那头", "背景是", "旁白", "画外音", "音乐响起",
                      "镜头", "字幕", "字卡", "推近", "拉远", "跟拍", "摇镜", "叠化")
    # 动作行必须"有人在做"：名字要出现在句首那一小句里，或者句子里有实打实的身体动词。
    # 反例（P27 ep15 实跑漏进来的）："地图中央，一个红色的标记点正疯狂闪烁，那是沈砚的公寓坐标。"
    # —— 提到了沈砚，但那是"谁的公寓"，不是"谁在动"，并进动作句会把地图描述塞给演员。
    _who = {str(n) for sh in plan_shots for n in _as_list(sh.get("characters")) if n}
    _PRONOUN = ("他", "她", "两人", "二人", "三人", "众人", "所有人")
    _BODY_VERB = ("蹲下", "蹲着", "站起", "站着", "站定", "跪下", "跪着", "坐着", "坐下",
                  "躺在", "躺下", "走进", "跑", "冲上", "冲进", "后退", "退后", "抬起",
                  "抬头", "落下", "低头", "转身", "转过", "抓", "推向", "推开", "按住",
                  "按下", "举起", "举着", "握住", "握着", "伸出", "探出", "收回", "捂住",
                  "扣住", "拽住", "拖着", "扯", "撕开", "扔掉", "抛", "踢", "扑上", "爬",
                  "扶住", "摸着", "擦", "摇头", "点头")
    # 一律用双字词：单字"坐"会被"公寓坐标"命中、"点"会被"标记点"命中（都实测踩过）。
    _ok, _skipped = [], []
    for g in todo:
        t = g["text"]
        if not t:
            continue
        if any(w in t for w in _NOT_STAGEABLE):
            _skipped.append(g)
            continue
        if _who:
            _head = t.split("，")[0]
            _named = any(n in _head for n in _who) or any(p in _head for p in _PRONOUN)
            _acting = any(n in t for n in _who) and any(v in t for v in _BODY_VERB)
            if not (_named or _acting):
                _skipped.append(g)
                continue
        _ok.append(g)
    todo = _ok
    if not todo:
        return [dict(g, skip=True) for g in _skipped]
    # 候选镜：排除强制补镜（它们已经为别的动作行而来），优先时长>=3s 的镜头
    cand = [sh for sh in plan_shots if not sh.get("_forced")] or list(plan_shots)
    cand.sort(key=lambda sh: (_covers_of(sh)[0] if _covers_of(sh) else 10 ** 6,
                              int(sh.get("no") or 0)))
    done = []
    _has_cov = any(_covers_of(sh) for sh in cand)
    _cap = max(1, -(-len(todo) // max(len(cand), 1)))       # 每条镜头最多收几条
    _load: dict = {}
    for _i, g in enumerate(todo):
        # 【#388-AA】按"动作行顺序 → 镜头顺序"等比铺开，而不是"离我最近就都给我"。
        # 旧的纯最近逻辑有两个坑：① 部分镜有 covers、其余没有时，没有 covers 的镜头距离
        # 恒为 10**6，全部动作行都倒给同一个有 covers 的镜（P27 ep15 s25 收到 8 条）；
        # ② 只按距离挑会把后段的动作行塞进更靠前的镜头，时间顺序反了。
        # 现在第 k 条动作行落到第 floor(k*镜数/条数) 个镜头（镜头按 covers/序号排好），
        # 既保住顺序，也天然均摊。
        _ranked = sorted(cand, key=lambda sh: (
            (_covers_of(sh)[0] if _covers_of(sh) else 10 ** 6),
            int(sh.get("no") or 0)))
        best = _ranked[min(len(_ranked) - 1, _i * len(_ranked) // len(todo))]
        if best is None:
            continue
        extra = str(best.get("extra_action") or "")
        if g["text"] and g["text"] not in extra:
            best["extra_action"] = f"{extra}；{g['text']}" if extra else g["text"]
        best["covers"] = sorted(set(_covers_of(best)) | {g["n"]})
        _load[id(best)] = _load.get(id(best), 0) + 1
        done.append({"n": g["n"], "shot": best.get("no"), "text": g["text"][:24]})
    # 不可演的（音效/镜头说明/纯环境）单独回报，调用方据此把它们从"漏拍"账里摘出去，
    # 免得第三道闸明明生效了、账上还留一条 uncovered。
    done.extend(dict(g, skip=True) for g in _skipped)
    return done


async def _plan_chunk(scene: dict, assets: dict, project_name: str, model: str,
                      blocks: list[dict], head: str, num_predict: int,
                      constitution: str = "", bindex: dict | None = None) -> dict:
    from . import script_service as S
    text = (_numbered_blocks_text(scene, blocks, bindex) if bindex
            else S._blocks_text(scene, blocks))
    prompt = (f"剧本场景（每行前的〔n〕是动作行编号）：\n{text}\n\n{_assets_text(assets)}\n\n"
              f"{head}请输出本段镜头表 JSON。")
    return await S._chat_json(prompt, _plan_system(project_name, constitution), model=model,
                              num_ctx=_PLAN_CTX, num_predict=num_predict, retries=1,
                              cache_tag=f"plan:{scene.get('name')}:{head[:40]}",
                              recover_hint=("上次输出被截断。请重新输出**完整闭合**的 JSON："
                                            "shot 只保留 no/duration/shot_size/camera_move/"
                                            "beat/task/characters/props/brief 这些必需字段，"
                                            "其余一律留空串或空数组，务必写完最后的 }。"))


async def _fill_candidates(scene: dict, assets: dict, project_name: str, model: str,
                           unknown_chars: list[str], unknown_props: list[str]) -> dict:
    """层 2 之后：把镜头表里出现、但资产库没有的新实体补成完整槽位。

    单独一次调用（而不是塞进切镜提示词）的原因：候选槽位有 15 个字段/角色，
    和"切几刀"完全是两种注意力，混在一起两边都写不细——这也是老方案
    "资产描述被写糊"的直接来源。只在真有新实体时才发这一次。
    """
    from . import script_service as S
    todo = []
    if unknown_chars:
        todo.append(f"新角色（只需这些）：{'、'.join(unknown_chars)}")
    if unknown_props:
        todo.append(f"新道具（只需这些）：{'、'.join(unknown_props)}")
    if not todo:
        return {"new_characters": [], "new_scenes": [], "new_props": []}
    schema = json.dumps(S.CANDIDATE_SCHEMA, ensure_ascii=False)
    from . import director_thinking as DT
    system = (
        f"你是短剧的美术指导，为《{project_name}》把新出现的角色/道具写成资产槽位。\n"
        # 【#332】导演思维：实体不是清单，是调度工具（场景怎样限制人物、角色想要什么、
        # 道具在动作里真的被用上）。pipeline 模式下"结构化拆解"的实体环节就是这一次调用，
        # 所以 BREAKDOWN_BLOCK 挂在这里，而不是挂在切镜的 _plan_system 上。
        f"{DT.BREAKDOWN_BLOCK}\n"
        "只填给定的这几个实体，一个都不要多写；剧本没写的细节按人物身份合理推断，"
        "但**不要编造剧本里没有的身份、地名、线路号**。\n"
        "输出 JSON（只需有内容的那些数组）：\n" + schema + "\n只输出 JSON。"
    )
    prompt = (f"剧本场景：\n{S._scene_script_text(scene)}\n\n" + "\n".join(todo) +
              "\n\n已知资产（不要重复登记）：" + "、".join(
                  [c["name"] for c in assets.get("characters") or []] +
                  [p["name"] for p in assets.get("props") or []]) +
              "\n请输出这些新实体的槽位 JSON。")
    try:
        data = await S._chat_json(prompt, system, model=model, num_ctx=_PLAN_CTX,
                                  num_predict=1400, retries=1,
                                  recover_hint="上次输出被截断。请压短每个字段（英文≤12词），"
                                               "只保证 JSON 闭合。")
    except Exception as e:
        print(f"[#301] 候选槽位补全失败（不影响镜头）：{type(e).__name__}: {e}", flush=True)
        return {"new_characters": [], "new_scenes": [], "new_props": []}
    out = {}
    for k in ("new_characters", "new_scenes", "new_props"):
        items = data.get(k)
        out[k] = [x for x in items if isinstance(x, dict) and str(x.get("name") or "").strip()] \
            if isinstance(items, list) else []
    return out


def _as_text(v, keep: int = 0) -> str:
    """把 LLM 可能给出的 list/dict 压成一句中文。

    【实测】单镜任务里 `subject_action` 有 ~1/6 的概率返回
    `[{"character":"周城","body_part":"全身","action":"站立在积水中"}]`——
    直接 str() 会变成一堆引号和花括号进提示词，模型照着画就没法看。
    """
    if v is None:
        return ""
    if isinstance(v, str):
        out = v.strip()
    elif isinstance(v, dict):
        parts = [str(x).strip() for x in v.values() if isinstance(x, (str, int, float))]
        out = "，".join([p for p in parts if p])
    elif isinstance(v, (list, tuple)):
        parts = [_as_text(x) for x in v]
        out = "，".join([p for p in parts if p])
    else:
        out = str(v).strip()
    return out[:keep] if keep else out


def _as_list(v) -> list[str]:
    """角色/道具名列表归一：LLM 偶发给 "「周城、苏芮」" 这样的整串字符串。"""
    if isinstance(v, str):
        return [x.strip() for x in re.split(r"[、,，/；;\s]+", v) if x.strip()]
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def _clean_action(text: str, fallback: str = "") -> str:
    """把"写坏的动作句"洗一遍，洗不干净就用 brief 兜底。

    【实测 2026-12-17】单镜任务会稳定犯两类错：
    1. 把摄影机写进动作："镜头下焦对准周城右手……随后向上摇动至积水倒影"；
    2. 用「+」罗列部位代替动词："苏芮的脸 + 手部 + 被雨水打湿并紧握"、"苏芮用手部扫视四周"。
    这两类句子进提示词后，模型会照着画"一个镜头"或"一只手在扫视"，比 brief 还差。
    """
    t = (text or "").strip()
    # 先剥「特写镜头：/镜头推进，」这类前缀——剥完内容本身可能是好的
    t = re.sub(r"^(远景|全景|中景|近景|特写|长焦|广角|过肩|俯拍|仰拍|手持)?(镜头|画面)?"
               r"(推进|拉远|推近|摇过|扫过|下焦|对焦|跟拍|跟镜)?\s*[：:，,]\s*", "", t)
    t = re.sub(r"^(镜头|摄影机)(推进|拉远|推近|摇过|扫过|下焦|对焦|跟拍)?\s*[，,]?\s*", "", t)
    # 只认"摄影机动作"这类明确措辞——「朝向画面右侧」是有效的站位信息，不能误杀
    bad = ("镜头", "对焦", "下焦", "变焦", "运镜", "摇过", "摇向", "摇至", "摇镜", "摇动",
           "推近", "推至", "拉远", "跟拍", "跟镜", "扫过画面")
    if any(b in t for b in bad) or "+" in t or "＋" in t \
            or re.search(r"用手部|部位扫视|部位看向", t):
        t = ""
    if not t:
        t = (fallback or "").strip()
    if not t:
        # 连 brief 都没有时，宁可留着原句（把「镜头」降级成「画面」），也不能返回空串——
        # 空动作句会让 slot 组装整段缺主语，比一句带摄影机的描述更糟。
        t = re.sub(r"[+＋]", "、", (text or "").strip())
    t = re.sub(r"^(远景|全景|中景|近景|特写|长焦|广角|过肩|俯拍|仰拍|手持)?"
               r"(镜头|画面)?\s*[：:，,]\s*", "", t)
    t = re.sub(r"^(镜头|摄影机)(推进|拉远|推近|摇过|扫过|下焦|对焦|跟拍)?\s*[：:，,]?\s*", "", t)
    # 兜底用的 brief 自己也可能带「跑过镜头/镜头外」——把「镜头」换成「画面」，
    # 语义不变，但不会让后面的物理守卫把这句当成摄影机指令。
    t = t.replace("镜头外", "画面外").replace("镜头内", "画面内").replace("镜头", "画面")
    return t.strip()


def _camera_word(move: str, speed: str) -> str:
    """camera_move + camera_speed → 镜头卡上的中文 camera 字段（"缓推"/"推"）。"""
    if not move or move == "固定":
        return "固定"
    if move in ("推", "拉") and speed == "slow":
        return "缓" + move
    return move


def _merge_to_budget(shots: list[dict], budget: int) -> tuple[list[dict], int]:
    """#416 按镜数预算收口：把超产的镜头两两合并，返回 (新表, 合并掉的镜数)。

    为什么要有这一步：拆解镜数对剧本写法极敏感——同一档剧本（P46 ep1 game_cg）
    实测 43 动作行拆出 26 镜（0.6 镜/行）、117 动作行拆出 220 镜（1.9 镜/行），
    靠"字数配额"或"镜数预算提示"都压不住，只能由程序兜底。

    合并规则（宁可少一刀，不可丢一句词）：
    - 只合并**相邻且都没有台词**的两镜；有台词的镜一律不动（合并会吃掉一句台词，
      配音与字幕立刻对不上）。
    - 保留前者的景别/机位/角度/机位运动（观众看到的是切点位置），后者的 brief
      并进 extra_action，covers 取并集，duration 相加封顶 6 秒。
    """
    budget = int(budget or 0)
    if budget <= 0:
        return shots, 0
    cur = list(shots)
    merged = 0
    cap = max(1, int(round(budget * 1.05)))
    while len(cur) > cap:
        nxt: list[dict] = []
        hit = 0
        i = 0
        while i < len(cur):
            a = cur[i]
            b = cur[i + 1] if i + 1 < len(cur) else None
            if (b is not None
                    and not str(a.get("dialogue") or "").strip()
                    and not str(b.get("dialogue") or "").strip()):
                m = dict(a)
                m["brief"] = (str(a.get("brief") or "")[:16] + "→"
                              + str(b.get("brief") or "")[:16])[:25]
                _cv = []
                for x in list(a.get("covers") or []) + list(b.get("covers") or []):
                    if x not in _cv:
                        _cv.append(x)
                m["covers"] = _cv
                try:
                    m["duration"] = min(6, int(round(float(a.get("duration") or 3)
                                                    + float(b.get("duration") or 3))))
                except Exception:
                    m["duration"] = 5
                m["extra_action"] = str(b.get("brief") or "")
                nxt.append(m)
                hit += 1
                i += 2
                continue
            nxt.append(a)
            i += 1
        if not hit:
            break
        cur = nxt
        merged += hit
    return cur, merged


def _trim_to_budget(shots: list[dict], budget: int) -> tuple[list[dict], int]:
    """#416 按镜数预算删减：超产时丢掉"信息量最低"的镜，返回 (新表, 删掉的镜数)。

    为什么删而不是合并：合并会把两镜的时长叠进一镜（封顶 6s），整集时长反而被吃掉
    （P46 ep1 实测 220 镜 → 26 镜 134s，看着接近 3 分钟其实是把戏砍了）。删减则是
    "从超长的集里挑出 55 个该拍的镜"，时长自然落到 55×3.3s≈180s。

    保留优先级（高→低）：有台词 > hook/turn/cliffhanger/peak 节拍 >
    establish/action > reveal/reaction > insert/transition/atmosphere。
    硬保护：每场首镜（建置）与末镜（卡点）不删；每场至少留 2 镜。
    """
    budget = int(budget or 0)
    if budget <= 0:
        return shots, 0
    cur = list(shots)
    if len(cur) <= budget:
        return cur, 0

    def _score(sh: dict) -> int:
        s = 0
        if str(sh.get("dialogue") or "").strip():
            s += 100
        beat = str(sh.get("beat") or "").strip().lower()
        if beat in ("hook", "turn", "cliffhanger", "peak"):
            s += 40
        elif beat in ("pressure", "escalation"):
            s += 20
        task = str(sh.get("task") or "").strip().lower()
        s += {"establish": 25, "action": 22, "reveal": 14,
              "reaction": 10, "insert": 5, "transition": 3}.get(task, 8)
        try:
            s += max(0, min(6, int(round(float(sh.get("duration") or 3)))))
        except Exception:
            pass
        return s

    dropped = 0
    while len(cur) > budget:
        # 每场候选：非首非末，最低分
        best_i, best_s = -1, 10 ** 9
        seen_scene: dict[str, list[int]] = {}
        for i, sh in enumerate(cur):
            key = str(sh.get("scene_no") or sh.get("scene") or "")
            seen_scene.setdefault(key, []).append(i)
        for key, idxs in seen_scene.items():
            if len(idxs) <= 2:
                continue
            for i in idxs[1:-1]:
                sc = _score(cur[i])
                if sc < best_s:
                    best_s, best_i = sc, i
        if best_i < 0:
            break
        # 只剩台词镜可删时停手：删一句台词，配音/字幕就对不上，宁肯这一场超预算
        if best_s >= 100:
            break
        cur.pop(best_i)
        dropped += 1
    return cur, dropped


async def breakdown_scene(scene: dict, assets: dict, project_name: str, *,
                          model: str = "", on_progress: Callable | None = None,
                          constitution: str = "", scene_sec: float = 0.0,
                          shots_budget: int = 0) -> dict:
    """单场景 → 镜头（层 2 表 + 层 3 画面），返回结构与 `_breakdown_scene` 一致。

    on_progress(phase: str, done: int, total: int)
    constitution: 项目级视觉宪法文本（storyboard_skill.constitution）
    scene_sec: 本场剧本时长估计，用于镜数预算提示（0=不提示）
    shots_budget: 本场目标镜数（#416，0=不干预，沿用"镜数不限"）
    """
    from . import script_service as S

    p_model = model or plan_model()
    s_model = shot_model() if not model else model
    blocks = scene.get("blocks") or []
    chunks = S._scene_chunks(blocks, per=_PLAN_CHUNK_BLOCKS)
    # 【#359】动作行全局编号：`covers` 报的就是这份号，跨段不重号（每段 4 行、编号连续）
    bindex = {id(b): i + 1 for i, b in enumerate(blocks)}

    plan_shots: list[dict] = []
    prev_tail = ""
    used_sizes: list[str] = []
    # 【#416】镜数预算（用户 2026-12-30「每集 3 分钟」的落地手段）。
    # 实测两次拆解同一档剧本（P46 ep1，game_cg）：
    #   1244 字 5 场 43 动作行 → 26 镜 86.0s（0.6 镜/行，欠账一半）
    #   4119 字 13 场 117 动作行 → 单场 9 行就拆出 17~18 镜（1.9 镜/行，超账三倍）
    # 也就是"镜数 = 动作行 × 系数"根本不稳定，靠字数配额卡不住 3 分钟。所以把
    # 目标镜数作为**硬预算**下发到每一段：段内动作行不够拆就把连续小动作并进同一镜的
    # action_beats，而不是一行一镜。
    _budget = int(shots_budget or 0)
    _tot_blocks = max(1, len(blocks))
    for i, chunk in enumerate(chunks):
        if on_progress:
            on_progress("plan", i + 1, len(chunks))
        head = ""
        if _budget:
            _seg = max(2, int(round(_budget * len(chunk) / _tot_blocks)))
            head += (f"【镜数预算·硬指标】本场目标 {_budget} 镜（全片按时长配额算出），"
                     f"本段 {len(chunk)} 行动作 → 必须拆 {max(1, _seg - 1)}~{_seg + 1} 镜。"
                     f"**禁止一行一镜**：同一秒内连续的小动作（伸手→攥紧→指节泛白）并进"
                     f"同一镜的 action_beats，只有景别/机位真的换了才切一刀。"
                     f"这条优先于 system 里「镜数不限」。\n")
        if len(chunks) > 1:
            head += (f"【分段切镜】本场共 {len(chunks)} 段，这是第 {i + 1} 段，"
                     f"**只拆下面这段剧本**，"
                     + ("" if _budget else f"输出 3~{_PLAN_SHOTS_SOFT_MAX} 镜，")
                     + f"no 从 1 开始编写（程序会统一重排），段与段的交界处不要重复别人的动作。\n")
            if prev_tail:
                head += f"【承接】上一段最后一镜：{prev_tail}\n"
            if used_sizes:
                head += f"【已用景别】{'/'.join(used_sizes[-4:])}（本段开头别再用同一级）\n"
        data = await _plan_chunk(scene, assets, project_name, p_model, chunk, head,
                                num_predict=_PLAN_PREDICT, constitution=constitution,
                                bindex=bindex)
        shots = data.get("shots")
        if not isinstance(shots, list):
            continue
        for sh in shots:
            if not isinstance(sh, dict):
                continue
            plan_shots.append(sh)
            _sz = str(sh.get("shot_size") or "").strip()
            if _sz:
                used_sizes.append(_sz)
        if plan_shots:
            tail = plan_shots[-1]
            prev_tail = f"{str(tail.get('shot_size') or '')}{str(tail.get('brief') or '')[:24]}"

    if not plan_shots:
        raise RuntimeError(f"层2 镜头表为空：{scene.get('name')}")

    # ---------- 【#359】零漏拍：对账 → 缺的单独补镜 ----------
    # 冒烟 P23 现场就是这么丢掉两段核心戏的：9 条动作行只出 8 镜，模型把
    # 「墨瞳咬住虎妖头颅」「剑光直刺虎妖心脏、尸体化金光」直接抹掉，换成自己编的
    # 「林尘蹬腿站起/瞳孔收缩」。断剑刺妖是本集唯一转折点，丢了观众看到的只是
    # 一个人站起来瞪眼——**不是画质问题，是叙事缺失**，比画崩更致命。
    # 现在：covers 对账 → 没被认领的动作行打包再问一次「只拍这几条」→ 按号插回原位。
    gaps = _cover_gaps(blocks, bindex, plan_shots)
    if gaps:
        gap_blocks = [b for b in blocks if bindex.get(id(b)) in gaps]
        head = ("【漏拍补镜】上一版镜头表**漏掉了下面这几条动作行**，它们必须独立成镜，"
                "一条都不许再省。只拆这几条，输出 1~%d 镜，covers 填对应编号。\n" % len(gap_blocks))
        try:
            got = await _plan_chunk(scene, assets, project_name, p_model, gap_blocks, head,
                                    num_predict=_PLAN_PREDICT, constitution=constitution,
                                    bindex=bindex)
            add = [sh for sh in (got.get("shots") or []) if isinstance(sh, dict)]
            # 只收真正认领了缺口的镜头，别的算跑题
            add = [sh for sh in add if set(_covers_of(sh)) & set(gaps)]
            if add:
                plan_shots.extend(add)
                plan_shots = _sort_by_cover(plan_shots)
                print(f"[#359] 漏拍补镜 {len(add)} 镜（缺口 {gaps}）", flush=True)
        except Exception as e:
            print(f"[#359] 漏拍补镜失败：{type(e).__name__}: {e}", flush=True)
        gaps = _cover_gaps(blocks, bindex, plan_shots)
        if gaps:
            print(f"[#359] 仍有动作行未成镜：{gaps}（{scene.get('name')}）", flush=True)

    # ---------- 【#359】二道闸：内容对账（防 covers 虚报）+ 代码硬补镜 ----------
    _names = {str(c.get("name") or "") for c in assets.get("characters") or []}
    _names |= {str(p.get("name") or "") for p in assets.get("props") or []}
    for _sh in plan_shots:
        _names |= set(_as_list(_sh.get("characters"))) | set(_as_list(_sh.get("props")))
    _names = {n for n in _names if n}
    bgaps = _beat_gap_detail(blocks, bindex, plan_shots, _names)
    if bgaps:
        forced = _fallback_shots(bgaps, [str(s.get("shot_size") or "") for s in plan_shots])
        plan_shots.extend(forced)
        plan_shots = _sort_by_cover(plan_shots)
        print(f"[#359] 内容对账补镜 {len(forced)} 镜（"
              f"{'；'.join(g['text'][:16] for g in bgaps[:4])}）", flush=True)

    # ---------- 【#388-X】三道闸：软覆盖 ----------
    # 前两闸之后仍没成镜的动作行，不再加镜，直接并进最近的既有镜头（写 extra_action）。
    # 不加镜的原因：场景时长预算已满时再加镜会被后面的裁剪吃掉，账上还是缺口。
    _soft_all = _soft_cover(blocks, bindex, plan_shots)
    _soft = [d for d in _soft_all if not d.get("skip")]
    _soft_skip = {d["n"] for d in _soft_all if d.get("skip")}
    if _soft:
        plan_shots = _sort_by_cover(plan_shots)
        print(f"[#388-X] 软覆盖 {len(_soft)} 条动作行并入既有镜头（未新增分镜）："
              + "；".join(f"#{d['n']}→s{d['shot']}" for d in _soft[:6]), flush=True)
    if len(_soft_all) > len(_soft):
        print(f"[#388-AA] 跳过 {len(_soft_all) - len(_soft)} 条不可演行（音效/镜头说明/无人称）："
              + "、".join(f"#{d['n']}" for d in _soft_all if d.get("skip")), flush=True)

    # ---------- 【#416】镜数预算收口 ----------
    # 放在三道闸之后、层 3 单镜画面之前：合并发生在最贵的一步（逐镜写画面）之前，
    # 省的是实打实的调用时间；也保证"账上镜数 = 实际出图镜数"。
    _merged_n = 0
    # 【#416】镜数超产时默认走**删减**（保时长），合并走 env 开关（会吃时长）。
    # 实测（P46 ep1，2026-12-30）：同一档剧本拆出 26/38/124/220 镜四档，
    # 倍率 0.44~1.9 镜/行，靠 prompt 压不住，只能程序兜底。
    _merge_on = str(os.getenv("DS_MERGE_TO_BUDGET", "0")).strip() in ("1", "true", "yes")
    if _budget:
        if _merge_on:
            plan_shots, _merged_n = _merge_to_budget(plan_shots, _budget)
            if _merged_n:
                print(f"[#416] 镜数收口（合并）：合并 {_merged_n} 镜 → 本场 {len(plan_shots)} 镜"
                      f"（预算 {_budget}，{scene.get('name')}）", flush=True)
        else:
            plan_shots, _merged_n = _trim_to_budget(plan_shots, _budget)
            if _merged_n:
                print(f"[#416] 镜数收口（删减）：删 {_merged_n} 镜 → 本场 {len(plan_shots)} 镜"
                      f"（预算 {_budget}，{scene.get('name')}）", flush=True)

    # 新实体：镜头表里出现、资产库没有的 → 一次调用补成完整槽位
    known_c = {c["name"] for c in assets.get("characters") or []}
    known_p = {p["name"] for p in assets.get("props") or []}
    unk_c = sorted({n for sh in plan_shots for n in _as_list(sh.get("characters"))
                    if n not in known_c})
    unk_p = sorted({n for sh in plan_shots for n in _as_list(sh.get("props"))
                    if n not in known_p})
    cand = {"new_characters": [], "new_scenes": [], "new_props": []}
    if unk_c or unk_p:
        if on_progress:
            on_progress("candidates", 1, 1)
        cand = await _fill_candidates(scene, assets, project_name, p_model, unk_c, unk_p)

    # 层 3 的上下文：角色外观表（含刚补的新角色）
    looks: dict[str, str] = {c["name"]: str(c.get("look") or "")[:80]
                             for c in assets.get("characters") or []}
    for c in cand.get("new_characters") or []:
        nm = str(c.get("name") or "").strip()
        if nm:
            looks[nm] = " ".join(str(c.get(k) or "") for k in
                                 ("clothing", "face", "hair")).strip()[:80]
    prop_names = [p["name"] for p in assets.get("props") or []]
    prop_names += [str(p.get("name") or "").strip() for p in cand.get("new_props") or []]
    prop_names = [p for p in dict.fromkeys(prop_names) if p]
    # 整场剧本只喂前 700 字：单镜任务要的是"这镜在戏里的位置"，不是整场全文；
    # 全文会把 prefill 拉到 1000+ token，34 镜累计就是几分钟白等。
    scene_text = S._scene_script_text(scene)[:700]
    baseline = next((str(sh.get("light_baseline") or "").strip() for sh in plan_shots
                     if str(sh.get("light_baseline") or "").strip()), "")

    out_shots: list[dict] = []
    failed: list[int] = []
    prev_act = ""
    for j, plan in enumerate(plan_shots, 1):
        if on_progress:
            on_progress("detail", j, len(plan_shots))
        size = _as_text(plan.get("shot_size")) or "中景"
        move = _as_text(plan.get("camera_move")) or "固定"
        speed = _as_text(plan.get("camera_speed")).lower() or "normal"
        who = _as_list(plan.get("characters"))
        props = _as_list(plan.get("props"))
        brief = _as_text(plan.get("brief"), 80)
        brief = _clean_action(brief) or brief
        detail = {}
        prompt = (
            f"剧本场景：\n{scene_text}\n\n"
            f"本场主光基线：{baseline or '（本场未给，按场景时段自然写）'}\n"
            f"角色外观：" + ("；".join(f"{n}={looks.get(n, '（沿用资产卡）')}" for n in who) or "（空镜）") + "\n"
            f"可用道具：{'、'.join(prop_names) or '（无）'}\n\n"
            f"上一镜画面：{prev_act or '（本场首镜）'}\n"
            f"本镜：第 {j} 镜 / {size} / {move}（{speed}）/ "
            f"{str(plan.get('camera_angle') or '平视')} / {plan.get('duration') or 4} 秒 / "
            f"拍点 {str(plan.get('beat') or '')}\n"
            f"本镜要拍：{brief}\n"
            f"本镜入镜角色：{'、'.join(who) or '空镜'}\n"
            f"本镜道具：{'、'.join(props) or '无'}\n"
            f"本镜台词：{str(plan.get('dialogue') or '无')}\n"
            f"镜头结束时的状态：{str(plan.get('state') or '无')}\n\n"
            "请只写这一镜的画面 JSON。"
        )
        try:
            detail = await S._chat_json(prompt, _detail_system(), model=s_model,
                                        num_ctx=_DETAIL_CTX, num_predict=_DETAIL_PREDICT,
                                        retries=1,
                                        cache_tag=f"detail:{scene.get('name')}:{j}:{brief}")
            if not isinstance(detail, dict):
                detail = {}
        except Exception as e:
            print(f"[#301] 第 {j} 镜画面落地失败，用镜头表兜底：{type(e).__name__}: {e}", flush=True)
            failed.append(j)
            detail = {}
        act = _clean_action(_as_text(detail.get("subject_action"), 120), brief)
        if not act:
            act = brief
        # 【#388-X】软覆盖进来的动作行必须进画面：并到这一镜的动作句尾，层 3 才看得见。
        _extra_act = _as_text(plan.get("extra_action"), 120)
        if _extra_act and _extra_act not in act:
            act = f"{act}；{_extra_act}" if act else _extra_act
        # 【#359】层 3 偶尔把"构图"当"动作"交上来：P23 s14 的 subject_action 是
        # 「镇魔司少将上半身占据画面右侧三分之二」——一个姿势都没有，视频只能定格。
        # 只写位置/占比、没有任何身体动作的，退回镜头表的 brief（它至少写清了谁在做什么）。
        if act and re.search(r"(占据画面|位于画面|约占|处于画面|画幅)", act) and not re.search(
                r"(握|推|挥|转|按|抓|松|咬|刺|抬|落|站|跪|走|看|盯|睁|闭|低|举|撞|拍|捏|扣|"
                r"伸|收|拉|扯|撕|扔|抛|踏|踢|冲|退|扑|爬|坐|躺|撑|扶|摸|擦|点|摇头|点头)", act):
            act = brief
        _angle = _as_text(plan.get("camera_angle"))
        comp = _as_text(detail.get("composition"), 60)
        if not comp:
            # 构图留空会让 image_slots.composition 空着，下游只能靠模板兜底；
            # 这里用「角度 + 景别 + 居中/三分」给一个诚实的底线值。
            comp = f"{_angle}{size}，主体居中" if _angle else f"{size}，主体居中"
        blocking = _as_text(detail.get("blocking"), 80) if len(who) > 1 else ""
        prev_act = (f"{size}{act[:26]}") or ""
        dur = 4
        try:
            dur = max(1, int(float(str(plan.get("duration") or 4))))
        except (TypeError, ValueError):
            dur = 4
        out_shots.append({
            "no": j,
            "duration": dur,
            "shot_size": size,
            "camera": _camera_word(move, speed),
            "camera_move": move,
            "camera_speed": speed if speed in ("slow", "normal", "fast", "whip") else "normal",
            "camera_angle": _as_text(plan.get("camera_angle")),
            "framing_start": size,
            "framing_end": _as_text(plan.get("framing_end")),
            "focus_transition": "",
            "focal_length": "",
            "camera_dir": "",
            # 切镜阶段没有由头就不许动：层 2 要求写不出由头填固定，
            # 这里补一条空动机，让 `_enforce_motivated_camera` 照样能执法。
            "camera_motivation": "",
            "impact_at": _as_text(detail.get("impact_at")),
            "contact_kind": _as_text(detail.get("contact_kind")) or "none",
            "contact": _as_text(detail.get("contact"), 200),
            "contact_at": "",
            "blocking": blocking,
            "axis_left": _as_text(plan.get("axis_left")),
            "axis_right": _as_text(plan.get("axis_right")),
            "axis_cross": "",
            "light_baseline": _as_text(plan.get("light_baseline"), 200),
            "flare": _as_text(detail.get("flare"), 160),
            "posture": plan.get("posture") if isinstance(plan.get("posture"), dict) else {},
            "character_path": "",
            "end_action": _as_text(detail.get("end_action"), 120),
            "characters": who,
            "props": props,
            "dialogue": _as_text(plan.get("dialogue")),
            "sfx": _as_text(detail.get("sfx")),
            "subject_action": act,
            "light": _as_text(detail.get("light"), 80),
            "composition": comp,
            "atmosphere": _as_text(detail.get("atmosphere"), 120),
            "beat": _as_text(plan.get("beat")),
            "task": _as_text(plan.get("task")),
            "state": _as_text(plan.get("state"), 80),
            "transition_in": _as_text(plan.get("transition_in")),
            "vfx_type": _as_text(detail.get("vfx_type")) or "none",
            "vfx_note": _as_text(detail.get("vfx_note"), 160),
            "mood_tags": [],
            # 【#332】导演思维留痕：这一刀的理由与本场意图，落到分镜卡上供人复核
            "cut_reason": _as_text(plan.get("why"), 40),
            "scene_intent": _as_text(plan.get("scene_intent"), 80),
            # 供下游诊断：这一镜的画面是 LLM 写的还是 brief 兜底的
            "_detail_ok": 0 if j in failed else 1,
            "_brief": brief,
        })

    # 【#335】合并审计：缺理由 / 套话理由 / 景别分布 / 运镜占比 / 重复 brief / 预算，
    # 一次说完。原来 #332 的 plan_lint 与 #333 的 qa 各报一遍，同一镜会被点两次名。
    try:
        from . import storyboard_skill as _sb
        _rep = _sb.audit(plan_shots, total_sec=scene_sec,
                         name=str(scene.get("name") or ""))
        _txt = _sb.format_report(_rep)
        if _txt:
            print(_txt, flush=True)
    except Exception:
        pass

    return {
        "shots": out_shots,
        "new_characters": cand.get("new_characters") or [],
        "new_scenes": [],
        "new_props": cand.get("new_props") or [],
        "_detail_failed": failed,
        # 【#359】漏拍账：补镜后仍未成镜的动作行编号（空 = 全覆盖）
        # 不可演的行（音效/镜头说明/无人在场）已被软覆盖剔除，不算漏拍
        "_uncovered": [n for n in _cover_gaps(blocks, bindex, plan_shots)
                       if n not in _soft_skip],
        # 内容对账后仍未落到画面的动作行（理论上为空，非空说明强制补镜也没写进动作）
        "_beat_gaps": [g["n"] for g in _beat_gap_detail(blocks, bindex, plan_shots, _names)],
        # 【#388-X】软覆盖账：这些动作行没有独立成镜，但已并入既有镜头的 extra_action
        "_soft_cover": [d["n"] for d in _soft],
        # 【#388-AA】不可演行：整行不是"人在做什么"（音效/镜头说明/物件自显）
        "_soft_skip": sorted(_soft_skip),
    }