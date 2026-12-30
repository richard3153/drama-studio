"""#334 提示词优化层：让提示词"结构化、可检查、可复用"。

用户口径（2026-12-20）给的六条原则——明确任务 / 设定角色 / 补充上下文 / 明确限制 /
固定输出格式 / 变量化——拆开看，程序里其实已经吃了大半：
- LLM 侧：每个 system 都是"你是<角色>… + 铁律（限制） + 输出 JSON（格式）"，
  本来就是结构化写法，09 之后没再退化。
- 出图侧：`style_presets.assemble_shot_prompt` 的六模块公式 = 风格锁 / 场景 / 人物 /
  动作光 / 景别运镜 / 品质，顺序即优先级。

**真正没做的是"可检查"这一半**：提示词组装完就直接进 workflow，没有人回头看一眼
它是否自相矛盾（室内写了雨）、是否漏了风格锁、是否同一个词堆了三遍、是否还有
`{变量}` 没被替换掉。这些错在出图阶段表现为"画风漂了/画面乱飞"，但根因在提示词，
事后从图反推代价极高。

所以本模块只做两件事，都不花 GPU：
1. `lint()`：零成本体检，组装完立刻跑，问题进日志与 qc_note（**只报告不改**，
   自动改写提示词会让"为什么这镜一直画不对"失去线索）。
2. `build_system()` / `optimize_draft()`：把"角色+上下文+任务+限制+输出格式"五段式
   固化成一个构造器，新环节不用再手写长 prompt；草稿也能本地重写成锋利版本。
"""
from __future__ import annotations

import re

# 室内不得出现的天气 token（与 script_service._gate_vfx_indoor 同源，这里只做兜底体检）
_RAIN = ("雨丝", "雨点", "雨幕", "暴雨如注", "rain streaks", "rain drops", "pouring rain",
         "闪电", "雷光", "lightning", "湿透的地面", "puddles")
_INDOOR = ("室内", "屋内", "车厢", "电梯", "地下", "洞窟", "墓室", "石室", "走廊", "interior")
_VAR = re.compile(r"\{+[A-Za-z_][A-Za-z0-9_]*\}+|【[a-z_]+】")
_CN_WORD = re.compile(r"[\u4e00-\u9fa5]{3,8}")
_EN_WORD = re.compile(r"[A-Za-z][A-Za-z\-]{4,}")
_LEN_CAP = 1200          # 字符；超过这个量级 CLIP 有效段基本吃满，后半段等于白写
_STYLE_HEAD = 40         # 风格锁应出现在前 40% 位置

# 英文停用词：功能词 + 摄影/画质模板词。
# 不做这层过滤的话，`the/with/frame/skin` 会让每一条提示词都被判"重复"，
# 真问题（人名/道具名堆三遍）会被噪音埋掉——首版实测 20 镜报 19 镜就是这个坑。
_EN_STOP = set("""the with and of in on at to from for a an one two three no not is are be by or as
its his her their this that these those into onto over under after before while where when
frame shot image photo picture scene view angle camera lens composition style light lighting
skin texture quality detail details sharp clear high low level side left right both only full
single continuous other others same very more most than then also but such each per own
black white grey gray dark bright warm cold soft hard deep wide close medium long short
pixel render photographic photorealistic cinematic film still movie grade graded""".split())


def hand_guard(style_lock: str = "") -> str:
    """手部结构正向约束。

    **为什么必须写进正向**：`char_portrait_qwen.json` 的负向词在 `KSampler.cfg == 1.0` 时
    完全不生效（ComfyUI cfg==1 不走 unconditional 分支），NAGuidance 也治不了"几根手指"。
    抬 cfg 到 2.5 只是让负向能说话，正向从来没要求过"手是几只手指"。
    这条是纯解剖约束、不含叙事，因此由程序自动补是安全的（不改变画面意图）。
    """
    return ("anatomically correct hands, five fingers on each hand, "
            "hands consistent with body pose, no extra limbs")


def look_guard() -> str:
    """构图/比例/时代三层正向约束（#340）。

    三条都是 P20 逐帧验收出来的具体穿帮，不是泛泛的"画好一点"：
    - **头被裁**：中景卡写了 "framed from the waist up"，模型仍常把头顶切掉（s3/s15 只留脖子以下）。
      正向必须显式要求"整个头和双肩在画内 + 头上有留白"，负向压不住这个。
    - **头身比失衡**：全景/中景的双人镜反复出现"腿过长、上身短"（s8）。写死 7.5 头身 + 脚落地有重量。
    - **时代乱入**：韩铎的 `black leather boots` 被画成现代工装靴（橡胶底、粗缝线、金属扣眼），
      剑冢里还出现过玻璃煤油灯。这类词模型有强先验，只能在正向点名"符合年代的布靴/麻绳/锻铁"，
      并把现代鞋服列成负向一起说。

    三条合一句，长度可控（约 30 词）：CLIP/T5 对尾部词的权重本来就低，拆成三段更吃不到。
    """
    return ("period-accurate ancient Chinese wardrobe and props, hand-forged iron, hemp rope, "
            "aged leather, cloth boots, no modern shoes, no sneakers, no rubber soles, "
            "no zippers, no wristwatch, no backpack, no plastic buckles")


def frame_guard() -> str:
    """有人镜的"头别裁掉"约束：整个头 + 双肩在画内，头上有留白。"""
    return ("the whole head and both shoulders stay inside the frame, "
            "clear headroom above the head, nothing cropped at the top edge")


# 【#350/#351】接地姿态的"绝对高度参照"：#349 把腿拉长修好了，但 s14 第 5 版人坐着头顶
# 仍高过整排货架与墙上海报的顶边；#350 补了"腰高/低于货架顶边"，#351 发现第 7 版里
# 人坐着还是高过收银台台面——**只有相对描述、没有画幅占比上限**，模型就按近景把人放大。
# 结构：`GROUNDED_HEAD` 是 v1 起没变过的稳定前缀（迁移靠它定位），后面是版本尾巴。
GROUNDED_HEAD = ("body weight rests on the ground through the contact points, "
                 "real contact shadow under the body, the folded or curled posture keeps "
                 "real adult body length, thighs and shins stay at true proportion, "
                 "no elongated or stretched-out legs")
_TAIL_V2_LEGACY = (
    ", seated or lying on the floor the body rises only to about the waist height "
    "of a standing adult, and wherever shelves, counters or wall posters are visible "
    "the head stays clearly below their top edge, the shelving towers over the figure")
_TAIL_V2 = (
    ", seated or lying on the floor the body rises only to about the waist height "
    "of a standing adult, and wherever a low wall, a boulder or a tree trunk rises "
    "beside the figure the head stays clearly below its top edge, the surroundings "
    "tower over the figure")
# 【#409 现场】`_TAIL_V2_LEGACY` 里的"货架 / 收银台 / 墙上海报"是便利店语汇。
# P45 ep1 s21（古装海崖全景、沈砚跪地）提示词里因此带着
# `wherever shelves, counters or wall posters are visible … the shelving towers over
# the figure`，等于在一个海崖上要求画一排货架 + 海报墙；QC 判 content=false。
# 现在换成"矮墙/巨石/树干"这类场景无关的绝对高度锚，旧串进迁移表。
# v3：补"台面线"与"占比上限"。s14 第 7 版占画高 62%，坐地人头顶压过收银台台面（210px）——
# 没有占比上限时，全景描一句"上下留白"根本拦不住近景放大。
_TAIL_V3 = (_TAIL_V2 + ", the head also stays below the top of any counter or checkout desk "
            "beside it, and the whole figure fills at most about one third of the frame height")
# v4：「最多三分之一」模型仍出 45%（s14 第 10 版）。用户口径是**三分之一以下**，
# 所以把上限写成"不到三分之一 + 环境主导画面"，给的是构图关系而不是一个可以四舍五入的数。
# 【#409】v3/v4 是历史串（库里只可能是"零售语汇版"），基座必须用 `_TAIL_V2_LEGACY`，
# 否则迁移表里的串永远匹配不到实际存量。
_TAIL_V4 = (_TAIL_V2_LEGACY + ", the head also stays below the top of any counter or checkout "
            "desk beside it, and the whole figure fills less than one third of the frame "
            "height, so the store interior and the shelving dominate the frame")
_TAIL_V3 = (_TAIL_V2_LEGACY + ", the head also stays below the top of any counter or checkout "
            "desk beside it, and the whole figure fills at most about one third of the frame "
            "height")
# v5【#359e】把"店面/货架主导画面"换成中性环境句：v4 写死了 retail 语汇，
# 于是每个接地镜（包含荒野废墟、军帐、山林）的提示词里都在召唤"店面与货架"。
_TAIL_V5 = (_TAIL_V2 + ", the head also stays below the top of any counter, table or rock "
            "beside it, and the whole figure fills less than one third of the frame height, "
            "so the surrounding environment dominates the frame")
GROUNDED_BODY_V4 = GROUNDED_HEAD + _TAIL_V4
GROUNDED_BODY = GROUNDED_HEAD + _TAIL_V5
# "人比家具还长"这句只在**坐/靠**镜有意义：躺泥水、撞墙前冲的镜里它只是噪声。
GROUNDED_FURNITURE = ", the figure is not longer than the furniture it sits on or beside"
GROUNDED_TAIL_V4 = GROUNDED_BODY_V4 + GROUNDED_FURNITURE
GROUNDED_TAIL = GROUNDED_BODY + GROUNDED_FURNITURE
# 历史版本串，只用于把已入库的提示词迁移到当前口径。
GROUNDED_BODY_V1 = GROUNDED_HEAD
GROUNDED_TAIL_V1 = GROUNDED_BODY_V1 + GROUNDED_FURNITURE
GROUNDED_BODY_V2 = GROUNDED_HEAD + _TAIL_V2_LEGACY
GROUNDED_TAIL_V2 = GROUNDED_BODY_V2 + GROUNDED_FURNITURE
GROUNDED_BODY_V3 = GROUNDED_HEAD + _TAIL_V3
GROUNDED_TAIL_V3 = GROUNDED_BODY_V3 + GROUNDED_FURNITURE
# 【#409】_TAIL_V2 换掉了零售语汇，v3/v4/v5 的"旧零售版"仍留在库里，单列进迁移表，
# 否则旧串认不出来、会被当成"已经写过比例句"而整段保留。
GROUNDED_TAIL_V3_LEGACY = GROUNDED_HEAD + _TAIL_V2_LEGACY + (
    ", the head also stays below the top of any counter or checkout desk "
    "beside it, and the whole figure fills at most about one third of the frame height") \
    + GROUNDED_FURNITURE
# 迁移：一次交替匹配所有形态，**长的分支在前**（v1 的 body 是 v2/v3/v4 的前缀）。
# 当前形态也在表里（映射到自己），这样才能"整体认领"而不是只吃掉前缀——
# 否则 `V1_BODY` 会把当前串的开头当成旧串替换，越替越长。
_LEGACY_TAIL_RE = re.compile("|".join(re.escape(_x) for _x in (
    GROUNDED_TAIL, GROUNDED_BODY,
    GROUNDED_TAIL_V4, GROUNDED_BODY_V4,
    GROUNDED_TAIL_V3_LEGACY,
    GROUNDED_TAIL_V3, GROUNDED_BODY_V3,
    GROUNDED_TAIL_V2, GROUNDED_BODY_V2,
    GROUNDED_TAIL_V1, GROUNDED_BODY_V1)))


def migrate_grounded_tail(txt: str) -> str:
    """把历史版本的接地比例句升级为当前版本（含绝对高度参照 + 占比上限）。幂等。"""
    t = str(txt or "")
    if not t:
        return t
    def _sub(m):
        return GROUNDED_TAIL if m.group(0).endswith(GROUNDED_FURNITURE) else GROUNDED_BODY
    return _LEGACY_TAIL_RE.sub(_sub, t)


def proportion_guard(grounded: bool = False) -> str:
    """全身/中景的头身比与落地约束。

    【#342】`grounded=True`（躺/跪/坐/撑地）时不能写 "both feet planted"：
    P21 s4 的卡是「陈老躺在泥水坑里」，提示词却被追加了
    `both feet planted with real weight`，与"躺着"直接对抗，模型只能二选一。
    接地镜改成"体重压在接触面上、有接触阴影"，同样能压住"悬空/没重量"。
    """
    if grounded:
        return ("seven-and-a-half-head-tall adult figure, correct head-to-body ratio, "
                "legs and torso balanced, " + GROUNDED_TAIL)
    return ("seven-and-a-half-head-tall adult figure, correct head-to-body ratio, "
            "legs and torso balanced, both feet planted with real weight, "
            # 【#391】原来写死 "counters and shelves"（便利店 sit-com 语汇）：
            # P30 废弃阁楼的全景镜因此带着"和柜台货架一样高"的锚，模型会顺手在阁楼里
            # 添一排柜台/货架。改成场景无关的家具尺度锚。
            "the figure keeps life-size height against the furniture and walls of the set, "
            "never taller than a person standing next to that furniture")


def flare_guard() -> str:
    """金属刀剑的高光别爆：s4 剑尖处是一团纯白耀斑。"""
    return ("soft highlight rolloff on metal, no clipped white specular hotspot on the blade, "
            "no lens flare blob")


# 【#349】补"坐在…地 / 靠墙坐 / 瘫坐 / 滑坐 / 蜷缩"一族：原来只有"坐地"两字，
# 而实际写法是"背靠墙壁滑坐在地"（"坐在"不是"坐地"），于是 s14 被当成站姿追加了
# `both feet planted with real weight`。与 `shot_service._GROUNDED_RE` 保持同一套词。
_GROUNDED_RE = re.compile(
    r"(撑地|伏地|躺|卧|跪|蹲|趴|蜷|弓着|"
    r"坐地|坐在地上|坐在地板|坐在.{0,4}地|瘫坐|滑坐|靠墙坐|倚坐|盘腿坐|席地|"
    r"lies on|lying|prone|kneels?|kneeling|crouch|sits? on the (floor|ground)|"
    r"slumps? (down|against)|sprawled|slumped|curled up)", re.I)


def _grounded(d: dict | None) -> bool:
    """【#342】这一镜的主体是不是"不站着"（躺/跪/坐/撑地）。

    和 `shot_service._GROUNDED_RE` 同一套词：那边挡的是"接地镜拿站立图当尾帧"，
    这边挡的是"接地镜被追加双脚落地"。两处判据同源，避免一边松一边紧。
    """
    if not isinstance(d, dict):
        return False
    blob = " ".join(str(d.get(k) or "") for k in
                    ("action", "subject_action", "blocking", "posture", "composition"))
    return bool(_GROUNDED_RE.search(blob))


_GROUNDED_LEG = ("body weight rests on the ground through the contact points, "
                 "real contact shadow under the body")


def fix_grounded_stance(txt: str) -> str:
    """【#342】把已存在的 "both feet planted with real weight" 换成接地版。

    幂等段认领（"seven-and-a-half-head-tall"）会让 `ensure_shot_guards` 认为
    "比例段已补齐"而不再追加，于是躺/跪镜里那句"双脚落地"会永远留在库里
    （P21 s4 就是重建后仍带 `both feet planted`）。这里就地改写，不靠追加。
    """
    t = str(txt or "")
    if "both feet planted with real weight" not in t.lower():
        return t
    return re.sub(r"both feet planted with real weight", _GROUNDED_LEG, t, flags=re.I)


def ensure_shot_guards(txt: str, shot_size: str, n_cast: int, has_blade: bool = False,
                       premodern: bool = True, grounded: bool | None = None) -> str:
    """逐段幂等补齐构图/比例/高光/时代约束，返回要追加的逗号串（已齐则空串）。

    为什么按段去重、而不是像 #340 那样用 `period-accurate` 一个词认领：
    现代题材**不该有** `look_guard`，若仍用 `has_look_guard()` 当"已补齐"的标记，
    现代镜每次调用都会被判定"还没补齐"，于是每跑一次组装就多粘一遍 frame/proportion。
    这里每段自带认领词，缺哪段补哪段。
    """
    size = shot_size or ""
    low = (txt or "").lower()
    tight = any(k in size for k in ("特写", "大特写"))
    # 【#342】"七头身 + 双脚落地"只对真正看得到全身的景别成立。近景/中景写"双脚落地"
    # 会诱导模型把画幅拉到全身（P21 s5 近景脸上被追加了 `both feet planted with real weight`）。
    full_body = any(k in size for k in ("全景", "远景", "全身", "大全景"))
    add: list[str] = []
    if n_cast and not tight and "both shoulders stay inside the frame" not in low:
        add.append(frame_guard())
    # 【#347】非人镜的比例锚是另一句（`script_service._nonhuman_anchor_fix` 换上去的），
    # 也要能认领，否则每次重组装都再追加一遍"七头身成人"，然后被再换一次
    _ratio_claimed = ("seven-and-a-half-head-tall" in low
                      or "non-human creature proportions" in low)
    if n_cast and full_body and not _ratio_claimed:
        add.append(proportion_guard(bool(grounded)))
    if has_blade and "no clipped white specular hotspot" not in low:
        add.append(flare_guard())
    if premodern and "period-accurate" not in low:
        add.append(look_guard())
    return ", ".join(add)


def has_look_guard(text: str) -> bool:
    return "period-accurate" in (text or "").lower()


def shot_guards(shot_size: str, n_cast: int, has_blade: bool = False,
                premodern: bool = True, grounded: bool = False) -> str:
    """按镜位挑要补的约束，返回逗号串（无则空串）。

    - 有人 + 非特写 → 头别裁（特写本来就要裁，硬加会把构图顶回去）
    - 有人 + 近景/中景/全景/远景 → 头身比与落地
    - 有刀剑 → 高光别爆
    - **仅前现代题材** → 时代感（空镜也要：玻璃煤油灯就是空镜里冒出来的）

    【#342 现代题材误伤】`look_guard()` 曾被无条件追加，于是现代都市题材（外卖员、便利店）
    也被要求 `period-accurate ancient Chinese wardrobe … cloth boots, no sneakers`，
    等于让模型给当代角色穿古装布靴、禁运动鞋。时代词必须由 `_premodern()` 判定后才加。
    """
    size = shot_size or ""
    tight = any(k in size for k in ("特写", "大特写"))
    full_body = any(k in size for k in ("全景", "远景", "全身", "大全景"))
    parts: list[str] = []
    if n_cast and not tight:
        parts.append(frame_guard())
    if n_cast and full_body:
        parts.append(proportion_guard(bool(grounded)))
    if has_blade:
        parts.append(flare_guard())
    if premodern:
        parts.append(look_guard())
    return ", ".join(parts)


def build_system(role: str, context: str, task: str,
                 constraints: list[str] | None = None, fmt: str = "") -> str:
    """五段式 system 构造器（角色 / 上下文 / 任务 / 限制 / 输出格式）。

    限制写成列表而不是散文：模型对编号条的遵守率明显高于段落里的"请注意…"。
    """
    out = [f"角色：{role.strip()}", f"上下文：{context.strip()}", f"任务：{task.strip()}"]
    if constraints:
        out.append("限制条件：\n" + "\n".join(f"{i}. {c.strip()}"
                                          for i, c in enumerate(constraints, 1)))
    if fmt.strip():
        out.append(f"输出格式：{fmt.strip()}")
    return "\n".join(out)


def _dup_terms(text: str) -> list[str]:
    """真重复：中文专名（≥3 字）或英文实词（≥5 字符、非停用词）出现 ≥3 次。

    功能词与摄影模板词不算——它们本来就该反复出现（filter 见 `_EN_STOP`）。
    """
    cnt: dict[str, int] = {}
    for w in _CN_WORD.findall(text):
        cnt[w] = cnt.get(w, 0) + 1
    for w in _EN_WORD.findall(text):
        if w.lower() in _EN_STOP:
            continue
        cnt[w] = cnt.get(w, 0) + 1
    return sorted([w for w, c in cnt.items() if c >= 3], key=len, reverse=True)[:5]


def has_hand_guard(text: str) -> bool:
    low = (text or "").lower()
    return any(t in low for t in ("anatomically correct", "five fingers",
                                  "correct hands", "well-formed hands", "no extra limbs"))


def lint(prompt: str, *, kind: str = "image", n_people: int = 0,
         style_lock: str = "") -> dict:
    """提示词体检。返回 {ok, issues[], chars}；issues 每条是 (code, 说明)。"""
    p = (prompt or "").strip()
    issues: list[tuple[str, str]] = []
    if not p:
        return {"ok": False, "chars": 0, "issues": [("empty", "提示词为空")]}

    left = _VAR.findall(p)
    if left:
        issues.append(("var", f"未替换的变量占位符：{left[:4]}"))

    if len(p) > _LEN_CAP:
        issues.append(("long", f"长度 {len(p)} 字符超 {_LEN_CAP}，后半段会被模型忽略"))

    if style_lock:
        # 风格锁必须在前面：写到尾部时它的影响力已被场景/动作词盖过，画风开始漂
        head = p[: max(int(len(p) * _STYLE_HEAD / 100), 30)]
        key = style_lock.split(",")[0].strip()[:14]
        if key and key.lower() not in head.lower():
            issues.append(("style_back", f"风格锁「{key}」不在前 40% 位置，画风容易漂"))

    if any(k in p for k in _INDOOR) and any(k in p for k in _RAIN):
        issues.append(("indoor_weather", "室内镜里出现雨/雷/积水类 token，模型会照画"))

    dup = _dup_terms(p)
    if dup:
        issues.append(("dup", f"同一实词重复 ≥3 次：{dup}"))

    if n_people and kind == "image" and not has_hand_guard(p):
        issues.append(("hands", "有人的画面缺手部结构约束（畸形手高发）"))

    return {"ok": not issues, "chars": len(p), "issues": issues}


_FOOTWEAR = (
    (r"a foot in (?:a |the )?(?:shoe|boot)s?", "a foot in a cloth boot"),
    (r"\b(?:sneakers?|running shoes?|work boots?|rubber soles?|zippers?)\b", "cloth boots"),
)


def _is_negated(s: str, pos: int) -> bool:
    """命中位置是否处在否定短语里（`no sneakers` / `without zippers`）。

    【#340 现场】负向清单里本来就有 `no sneakers / no rubber soles / no zippers`，
    早先一刀替换把这三项改成了 `no cloth boots`，与正向的 `cloth boots` 自相
    矛盾（出图时脚上既要求布靴又禁止布靴，s7/s12 提示词各出现 3 次）。负向
    短语不动，只换演员描述里的鞋型。
    """
    head = s[:pos].lower()
    tail = head[-18:]
    return bool(re.search(r"(?:\bno|\bnot|\bwithout|\bavoid)\b[^,.;]{0,14}$", tail))


def fix_era_wear(txt: str) -> str:
    """前现代题材的鞋型/配件串帮词 → 古代同义（#340）。

    【P20 s9 现场】脚部特写的模板固定句是 `a foot in a shoe`，一出图就是两只
    现代工装靴。这里只在脚本侧换词，不动模板——模板也被 3D/国风项目复用。
    """
    out = str(txt or "")
    for pat, rep in _FOOTWEAR:
        out = re.sub(pat, lambda m: m.group(0) if _is_negated(m.string, m.start()) else rep, out)
    return out


# 现代题材强信号词：命中即判"非前现代"，优先于古代线索（#342）。
# 【为什么需要】P21 现代都市冒烟里，便利店分镜含 `wardrobe racks`——`wardrobe` 里就含着
# `robe`，被 `_premodern` 的子串匹配误判成古装题材，进而触发 `fix_era_wear` 与 `look_guard`。
_MODERN_CUES = (
    "手机", "智能手机", "电动车", "外卖", "便利店", "霓虹", "地铁", "公交", "空调",
    "办公室", "电脑", "键盘", "汽车", "红绿灯", "电梯", "超市", "电梯间", "电视机",
    "phone", "smartphone", "neon", "convenience store", "supermarket", "office",
    "laptop", "computer", "keyboard", "elevator", "subway", "traffic light",
    "air condition", "scooter", "delivery rider", "fluorescent light",
)
# 古代线索用词边界，避免 robe ⊂ wardrobe、tomb ⊂ tomboy 这类子串误判。
_PREM_ANCIENT = re.compile(
    r"古代|古装|仙侠|玄幻|武侠|王朝|江湖|宗门|剑冢|"
    r"\b(ancient|medieval|dynasty|sect|sects|cultivator|cultivators|immortal|"
    r"puttees|robe|robes|sword tomb)\b", re.I)


def _premodern(shot: dict) -> bool:
    """这一镜是否属于前现代（古装/玄幻/民国等）题材——决定要不要清现代鞋型词。

    【#342】两条判定纪律：
    1. 现代强信号词优先：出现手机/便利店/霓虹等，直接判"非前现代"，不看古代线索；
    2. 古代线索一律走词边界正则（`\\\\brobe\\\\b`），不再用裸子串——`wardrobe` 曾把便利店判成古装。
    """
    blob = " ".join(str(shot.get(k) or "") for k in
                    ("scene_name", "image_prompt", "characters", "props",
                     "shot_size", "atmosphere"))[:4000]
    low = blob.lower()
    if any(c.lower() in low for c in _MODERN_CUES):
        return False
    return bool(_PREM_ANCIENT.search(blob))


def enforce(shots: list[dict], preset: str = "") -> dict:
    """整集提示词体检 + 手部约束补齐（两处组装链路共用）。

    会改写的只有一处：有人的镜缺手部结构约束时追加 `hand_guard()`。
    其余问题只写进 `qc_note` 与日志——自动改写创作内容会让"这镜为什么一直画不对"失去线索。
    """
    lock = ""
    try:
        from ..style_presets import get_style
        lock = str((get_style(preset) or {}).get("style_lock") or "")
    except Exception:
        pass
    # 【#335】"画面有没有人"统一走 post_pipeline：名单里挂着人、动作句里却没人 = 空镜，
    # 这种镜补手部约束会和空镜清词规则互相抹掉。
    try:
        from .post_pipeline import visual_has_people
    except Exception:
        visual_has_people = lambda s: bool((s or {}).get("characters"))  # noqa: E731
    guard, bad = 0, []
    for sh in shots or []:
        n_people = 1 if visual_has_people(sh) else 0
        # 【#340】构图/比例/时代三层约束：按镜位与道具挑，一次补齐（幂等，靠 period-accurate 认领）。
        _size = str(sh.get("shot_size") or sh.get("framing_start") or "")
        _props = sh.get("props") or []
        _blade = any(re.search(r"剑|刀|sword|blade|saber|scimitar", str(x), re.I) for x in _props)
        for field, kind in (("image_prompt", "image"), ("video_prompt", "video")):
            txt = str(sh.get(field) or "")
            if not txt:
                continue
            # 【#340】穿帮鞋型：局部脚部特写的模板固定句是 "a foot in a shoe"，
            # 一出图就是现代运动鞋/皮鞋（P20 s9 左右各一只工装靴）。
            # 前现代题材把它落到布靴，时代描述与 look_guard 同口径。
            if _premodern(sh):
                _fixed = fix_era_wear(txt)
                if _fixed != txt:
                    sh[field] = _fixed
                    txt = _fixed
            if kind == "image":
                if _grounded(sh):
                    _fixg = fix_grounded_stance(txt)
                    if _fixg != txt:
                        sh[field] = _fixg
                        txt = _fixg
                _g = ensure_shot_guards(txt, _size, n_people, _blade,
                                        premodern=_premodern(sh), grounded=_grounded(sh))
                if _g:
                    sh[field] = f"{txt}, {_g}"
                    txt = sh[field]
                    guard += 1
            r = lint(txt, kind=kind, n_people=n_people,
                     style_lock=lock if kind == "image" else "")
            codes = [c for c, _ in r["issues"]]
            if "hands" in codes:
                sh[field] = f"{txt}, {hand_guard()}"
                guard += 1
                codes = [c for c in codes if c != "hands"]
            if codes:
                note = (sh.get("qc_note") or "").strip()
                tag = f"提示词:{field.split('_')[0]}:{','.join(codes)}"
                if tag not in note:
                    sh["qc_note"] = (note + " | " + tag).strip(" |")
                bad.append((sh.get("idx"), field.split("_")[0], ",".join(codes)))
    return {"guard": guard, "bad": bad}


def format_report(res: dict, name: str = "") -> str:
    if not res or res.get("ok"):
        return ""
    head = f"[#334] 提示词体检{('·' + name) if name else ''}（{res['chars']} 字符）："
    return head + "；".join(f"{c}={m}" for c, m in res["issues"])


def optimize_draft(text: str, kind: str = "image", audience: str = "") -> str:
    """把一句模糊需求整理成五段式（零 LLM）。思路：不替用户编内容，只补结构。"""
    t = (text or "").strip()
    if not t:
        return ""
    if kind == "image":
        role, task = "你是资深分镜美术，负责写单帧出图提示词", "把下面这句画面意图写成可出图的提示词"
        cons = ["主体 + 动作写到身体部位级，不写心理活动",
                "光只写局部光源与方向，不重新定义主光",
                "风格锁前置，品质词后置",
                "同一实词不重复三次以上"]
        fmt = "一段英文提示词：<风格锁> <场景> <人物外观> <动作与光> <景别/运镜> <品质后缀>"
    else:
        role, task = "你是短剧分镜师，负责写图生视频提示词", "把下面这句画面意图写成视频提示词"
        cons = ["一镜一件事，只写这一镜的动作过程",
                "写清运动方向与幅度，禁止定格",
                "不引入本镜之外的人物或道具"]
        fmt = "一段中文动作描述 + 英文运动向量"
    if audience:
        cons = cons + [f"目标观众：{audience}"]
    return build_system(role, f"原始意图：{t}", task, cons, fmt)