"""十套导演/表演 Skill 的落地层（#199，2026-12-10）。

用户点名的十套能力，逐条对应到这里的一个数据块 + 一个取词函数。这不是"再加一堆
提示词"，而是把社区里被验证过的**方法论**变成可执行约束——包括减法约束（一镜一
动作、运镜不许自相矛盾），那几类才是真正减少废片的。

来源（2026-12-10 网络检索沉淀）：
- **CINEDANCE / HIGGSFIELD / Seedance**：MCSLA 五层（Model·Camera·Subject·Look·
  Action）；一镜只做一个主运镜，且文本不许与预设运镜冲突（"选了 Crash Zoom 又写
  slow orbit"是最常见的废片成因）；速度与起止景别必须写清（"慢、匀速、缓停"），
  留白处就是随机性来源；单条 MCSLA 短语 <200 词；多镜要前置 `总数/时长/画幅`。
- **Seedance 2.5 多镜**：`8 shots, 20 seconds, 16:9` 开头，再逐镜编号，每镜一个
  运镜 + 一个焦段；原生音效/配乐单独一行（`Audio: ...`）。
- **ACTING / 表演**：三层结构（全局控制 → 镜内时间线 → 表演节拍）。表演节拍是
  8 维：时间点、人物目的、情绪变化、台词触发词、面部动作（FACS AU + 强度）、
  视线与身体、声音与呼吸、**结束状态与禁止反应**（防"提前开哭"）。
- **微表情**：绝不留泛化情绪词。"生气/难过/惊讶"每一种都至少有 3–4 种物理实现，
  只写泛词必然每次出不同的脸。要拆成眉/眼/嘴/呼吸/视线 + 幅度量化（如"下唇振幅
  不足 1mm 的颤抖"）+ 矛盾指令（嘴角笑、眼睛不笑）。
- **漫剧打斗五维**：核心对抗主体 + 物理受力状态 + 环境交互 + 分镜运镜 + 视觉渲染，
  权重约 20/30/15/20/15。写作方向是"写对抗而非动作"——先写怎么被压制、怎么发力；
  再加重量感与身体疲态；最后用镜头节奏放大力道（蓄力停顿 → 命中快推 + 微震 →
  慢一拍近景看气浪）。允许的冲击帧只有 `speed lines / smear frame / impact burst /
  shockwave ring`，且**只给决定性那一下**。
- **分镜节奏**：动作镜 2–5 秒/镜（战斗里超过 3 秒就显得慢），情绪镜 6–9 秒；
  每个切换必须有动机（beat）；人物出画方向要与下一镜运动方向一致。
- **人物一致性四层栈**：参考图融合 > 种子与采样参数固定 > 提示词锚词 > 后处理。
  上层能解决就不要动下层。
- **九宫格场景**：一个场景拆九个视角（主视/反打/俯拍/俯视平面/四个墙面对切/材质
  细节），九格台词一致才能保证跨镜不"换了个房间"。

设计原则（踩过的坑）：
- **限额**：这些词只做修饰，主线叙事必须留位置。`skill_tokens` 单镜最多 2 条、
  合计 ≤ 30 词。上一轮 P9 s20 就是因为兜底词把提示词堆到 716 字符、场景词被顶到
  第 20 段，模型只认前几句。
- **减法优先**：`one_action_guard` 砍多余动作/冲突运镜，不占 token，收益最大。
- 全部纯函数、无 IO，便于单测。
"""
from __future__ import annotations

import re

# ── 0. 索引（前端/文档可直接展示"装了哪十套"）──────────────────────────────
SKILLS: dict[str, str] = {
    "script": "剧本创作：节拍表 + 短剧钩子密度",
    "consistency": "保持人物一致：四层一致性栈",
    "storyboard": "专业级分镜：景别递进 + 剪辑动机 + 节奏密度",
    "fight_fx": "打斗特效：受力因果链 + 冲击帧白名单",
    "micro_expr": "AI 微表情控制 + 配音配合",
    "emotion": "情绪表达导演：泛化情绪拆解",
    "acting": "ACTING 表演系统：8 维表演节拍",
    "cinedance": "CINEDANCE/HIGGSFIELD 连续视频：MCSLA + 一镜一运镜",
    "nine_grid": "九宫格场景提示词：一场景九视角",
    "manhua_fight": "漫剧多场景打斗：五维公式 + 场景材质适配",
}

# ── 1. 剧本创作 ────────────────────────────────────────────────────────────
# 短剧不是"三幕"，是"每 15–20 秒一个钩子"。节拍表按集内位置给功能，不写剧情。
BEAT_SHEET: tuple[tuple[str, str], ...] = (
    ("0-15s", "冷开场：先给结果或危机，不解释前因"),
    ("15-45s", "信息缺口：抛出一个看不懂的细节，让观众想知道为什么"),
    ("45-90s", "第一次压迫：主角被误解/被夺走/被逼近"),
    ("90-150s", "身份或信息反转：观众比角色多知道一件事"),
    ("150-210s", "代价：主角为一个选择付出可见损失"),
    ("210-260s", "爽点兑现：把压迫还回去，动作要具体不要口号"),
    ("260-290s", "余震：给一个情绪落点，别急着结束"),
    ("290-300s", "钩子：切在一个未完成的动作或一句没说完的话上"),
)

HOOK_RULES: tuple[str, ...] = (
    "每 15–20 秒必须有一个新信息或新压迫，否则观众划走",
    "钩子写在动作上，不写在心里（“他抬手”好过“他决定”）",
    "反转前必须先让观众确信相反的结论",
    "爽点兑现要看得见代价，否则不解气",
    "结尾钩子切在动作中段，不要切在情绪末尾",
)


def script_guide() -> dict:
    """给剧本页/大纲提示用的节拍表（结构化，前端可直接渲染）。"""
    return {"beats": [{"at": a, "job": b} for a, b in BEAT_SHEET],
            "hooks": list(HOOK_RULES),
            "beat_count": len(BEAT_SHEET)}


# ── 2. 保持人物一致（四层栈）───────────────────────────────────────────────
CONSISTENCY_LAYERS: tuple[str, ...] = (
    "L1 参考图融合：同一角色多张图一起喂，解决大部分脸与服装漂移",
    "L2 种子与采样参数：同序列复用 seed + 同采样器，压掉微观变化",
    "L3 提示词锚词：发型/脸型/服装/配饰逐项写死（本工程 _look_tokens 已在做）",
    "L4 后处理：前三条都失效时才局部重绘，成本最高",
)


def consistency_advice(has_refs: bool, fixed_seed: bool) -> list[str]:
    """只报"缺哪一层"，不往提示词里加词——一致性是流程问题不是措辞问题。"""
    out: list[str] = []
    if not has_refs:
        out.append("缺 L1：本镜没有角色参考图，脸必然漂移")
    if not fixed_seed:
        out.append("缺 L2：seed 未固定，同镜重跑构图不一致")
    return out


# ── 3. 专业级分镜 ──────────────────────────────────────────────────────────
# 秒数是"这一镜该多长"，不是建议值：战斗里超过 3 秒就读成慢动作。
SHOT_DENSITY: dict[str, tuple[float, float]] = {
    "fight": (1.5, 3.0),
    "chase": (2.0, 4.0),
    "emotion": (6.0, 9.0),
    "default": (3.0, 6.0),
}

# 景别递进：一场戏内部该按这个顺序走，跳级会晕。
SHOT_PROGRESSION = ("establishing wide", "medium", "close-up", "reaction", "insert detail")


def pacing_of(kind: str) -> tuple[float, float]:
    return SHOT_DENSITY.get(kind, SHOT_DENSITY["default"])


def pacing_note(kind: str) -> str:
    lo, hi = pacing_of(kind)
    return f"本镜建议 {lo:g}–{hi:g} 秒"


# ── 4. 打斗特效（受力因果链）──────────────────────────────────────────────
# 因果链是硬规则：没有接触就不许有反应，没有蓄力就不许有命中。
STRIKE_CHAIN = ("visible target, wind-up, strike path, clear contact, body reaction, "
                "shift in center of gravity")

# 允许出现的冲击帧词——只给决定性那一下。堆在每一拳上会糊成光污染。
IMPACT_FX_WHITELIST: tuple[str, ...] = (
    "speed lines", "smear frame", "impact burst", "shockwave ring",
)

# 漫剧五维（权重 20/30/15/20/15）：本工程只用后三维补词，前两维由拆解负责。
MANHUA_WEIGHTS = {"subject": 0.20, "force": 0.30, "scene": 0.15,
                  "camera": 0.20, "render": 0.15}


def fight_tokens(level: str) -> str:
    """level: strike / chase / ''。受力链压到 16 词——打斗镜还要塞表情和场景词。"""
    if level == "strike":
        return ("wind-up, strike path, clear contact, body reaction, weight shift; "
                "one impact burst on the decisive hit only")
    if level == "chase":
        return ("chase keeps momentum across frame: visible direction change, cloth and "
                "hair trailing, no weightless floating")
    return ""


# ── 5. 微表情 + 配音 ───────────────────────────────────────────────────────
# 每条 = 眉 / 眼 / 嘴 / 呼吸（或视线）。刻意带幅度，否则模型会把"轻微"渲染成没有。
MICRO_EXPRESSION: dict[str, str] = {
    "克制愤怒": "brows press down with a faint vertical crease between them, gaze locked "
                "and steady, lips pressed thin, jaw tightening, breathing slow and "
                "deliberately even",
    "压抑悲伤": "eyelids lower and the gaze drifts off target, mouth corners pull down "
                "a fraction, eyes gloss over without a tear falling, a single shallow "
                "swallow",
    "震惊": "upper eyelids lift, brows rise slightly, lips part a hair, breath stops "
            "for a beat, the whole body freezes mid-gesture",
    "心虚": "gaze flickers off to the side twice, smile dies before it reaches the "
            "eyes, throat moves in a small swallow, fingers rub the cuff",
    "轻蔑": "one brow lifts, one corner of the mouth pulls up while the eyes stay flat "
            "and cold, chin tilts up slightly",
    "强装镇定": "face flattens completely, breath forced slow, pupils shrink a touch, "
                "gaze holds then slides away, one hand smooths a sleeve crease",
    "决绝": "brows settle low and level, gaze fixed and hard, lips part once as if to "
            "speak then close, shoulders drop as tension releases",
    "如释重负": "breath leaves in one long exhale, shoulders drop, eyes soften and "
                "refocus, the mouth relaxes into something almost a smile",
    "警觉紧张": "brows knit a fraction, gaze fixed and slightly wide, breath shallow and "
                "held, shoulders lifted a touch",
    "害怕-惊恐": "pupils dilate and the eyes widen, lips part, breath turns short and "
                 "fast, the body pulls back before the mind decides to",
}

# 打斗镜专用短版（每条 ≤9 词）。用户口径"打斗里也要有表情"，但一镜总预算就那么点：
# 受力链 16 词是硬需求，完整表情 22 词进来就把场景词全挤掉了。所以打斗镜只留
# **最可读的三处**（眉/眼/嘴），删掉呼吸与微动作——远景中景里那些本来也看不见。
MICRO_SHORT: dict[str, str] = {
    "克制愤怒": "brows lowered, lips pressed thin, jaw tight",
    "压抑悲伤": "eyelids lowered, mouth corners down, eyes glossed",
    "震惊": "brows up, lips parted, breath stopped",
    "心虚": "gaze flicking aside, smile gone flat",
    "轻蔑": "one brow lifted, one mouth corner raised, eyes flat",
    "强装镇定": "face flat, breath forced slow, gaze sliding aside",
    "决绝": "brows low, gaze hard, jaw set",
    "如释重负": "long exhale, shoulders drop, eyes soften",
    "警觉紧张": "brows knit, gaze fixed, breath shallow",
    "害怕-惊恐": "pupils dilated, lips parted, body pulling back",
}

# 中文状态词 → 表情档。拆解层落库的 `state` 是"紧张/惊恐/车门大开"这种短状态词，
# **不是**英文可用的表演描述；直接拼进英文提示词就是往英文串里塞中文，模型读不懂。
# 必须先映射到具体档位——这也正是"泛化情绪必须拆细"那条的落地。
_STATE_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
    (("惊恐", "恐惧", "骇", "发抖", "颤栗"), "害怕-惊恐"),
    (("震惊", "惊愕", "愕然", "愣", "呆住", "错愕"), "震惊"),
    (("紧张", "绷", "警觉", "戒备", "屏息", "揪"), "警觉紧张"),
    (("怒", "恨", "咬牙", "怒视", "顶撞"), "克制愤怒"),
    (("悲", "哭", "泪", "委屈", "难过", "失落", "死寂", "压抑"), "压抑悲伤"),
    (("心虚", "慌", "闪躲", "回避", "掩饰"), "心虚"),
    (("轻蔑", "不屑", "冷眼", "嘲讽", "讥"), "轻蔑"),
    (("镇定", "平静", "强撑", "硬撑", "稳住"), "强装镇定"),
    (("决绝", "下定", "狠", "决意", "认命"), "决绝"),
    (("释然", "松了口", "放松", "安心", "疲惫"), "如释重负"),
)

# 泛化情绪 → 具体实现。写剧本/拆解时用它逼出"哪一种"，否则每次出一张不同的脸。
EMOTION_VARIANTS: dict[str, tuple[str, ...]] = {
    "生气": ("克制怒火（下颌收紧、目光压人、不出声）",
             "突然爆发（先愣一下再眉压眼利、张口质问、身体前倾）",
             "彻底心寒（怒意退去、眉眼放平、视线缓慢移开）"),
    "难过": ("克制悲伤（眼眶湿润但不落泪）",
             "无声落泪（一滴缓慢滑过、嘴角轻颤不哭喊）",
             "崩溃前兆（呼吸急促、抬手遮嘴）"),
    "惊讶": ("轻微意外（眉毛抬起、嘴唇微张、吸气）",
             "震惊（倒吸气、眼睛睁大、身体僵住）",
             "难以置信（缓慢眨眼、头微偏、单眉抬起）"),
    "害怕": ("警觉（动作停住、瞳孔放大、缓慢转头）",
             "惊恐（呼吸急促、身体后退、视线锁死）",
             "强撑（面色发紧、快速扫视、强行稳住表情）"),
    "压迫": ("沉默注视（不动、不眨眼、呼吸极浅）",
             "逼近（一步上前、下颌抬高、视线下压）"),
}


def _emotion_key(text: str) -> str:
    """认出这一镜属于哪个表情档（返回档名，认不出返回 ''）。三层：档名 → state 词 → 泛词。"""
    blob = str(text or "")
    if not blob:
        return ""
    for key in MICRO_EXPRESSION:
        if key in blob:
            return key
    for words, key in _STATE_MAP:
        if any(w in blob for w in words):
            return key
    if any(w in blob for w in ("怒", "恨", "咬牙", "瞪")):
        return "克制愤怒"
    if any(w in blob for w in ("悲", "哭", "泪", "委屈", "难过")):
        return "压抑悲伤"
    if any(w in blob for w in ("惊", "愣", "愕", "瞪大")):
        return "震惊"
    if any(w in blob for w in ("怕", "恐惧", "颤", "发抖")):
        return "害怕-惊恐"
    return ""


def expression_tokens(text: str, short: bool = False) -> str:
    """从本镜文字里认情绪档，返回 1 条微表情短语（认不出返回空）。

    `short=True` 取 ≤9 词的打斗版（只留眉/眼/嘴三处）。
    认法分三层，先精确后宽泛：已有档名 → `state` 短词映射 → 泛词兜底。
    `state` 那一层是必须的：P9 落库的是"紧张/惊恐/风雨欲来"，跟"压抑悲伤"这种
    档名一个字都不重合，不走映射就全部漏判（自测 22 镜全 0 词就是这么来的）。
    """
    key = _emotion_key(text)
    if not key:
        return ""
    return (MICRO_SHORT if short else MICRO_EXPRESSION).get(key, "")


def voice_note(emotion: str) -> str:
    """配音侧的配合：情绪决定语速/停顿/气息，不是决定音量。"""
    return {
        "克制愤怒": "语速偏慢、字与字之间留缝，句尾不上扬",
        "压抑悲伤": "语速放慢、句中断一次，尾音收住不拖",
        "震惊": "前两字加快、后半句停住，留一段空白",
        "心虚": "语速忽快忽慢、句尾吞掉半个字",
        "轻蔑": "语速平、每句前停半秒，重音落在最后一个词",
        "强装镇定": "音量压稳、气息浅，句子不超八拍",
        "决绝": "一句一顿、不换气、尾音硬收",
        "如释重负": "长呼气起句、语速松、尾音自然落下",
    }.get(emotion, "")


# ── 6. 情绪表达导演 ────────────────────────────────────────────────────────
def emotion_variants(name: str) -> list[str]:
    """泛化情绪 → 具体实现清单（给拆解/剧本层做选择题，不直接进提示词）。"""
    for k, v in EMOTION_VARIANTS.items():
        if k in str(name or ""):
            return list(v)
    return []


# ── 7. ACTING 8 维表演节拍 ─────────────────────────────────────────────────
# 只把第 6、8 维做成提示词（视线身体 / 结束状态与禁止），其余由拆解给字段。
ACTING_DIMS: tuple[str, ...] = (
    "01 时间点", "02 人物目的", "03 情绪变化", "04 台词触发词",
    "05 面部动作 FACS + 强度", "06 视线与身体", "07 声音与呼吸",
    "08 结束状态与禁止反应",
)


def acting_tokens(start_state: str, end_state: str) -> str:
    """把"起点 → 终点"写成模型能演的句式；两端都空则不加词。"""
    a, b = str(start_state or "").strip(), str(end_state or "").strip()
    if not a and not b:
        return ""
    if a and b and a != b:
        return (f"the performance starts at {a} and arrives at {b}, the change happens "
                "in clear stages rather than all at once")
    return f"the face holds at {a or b}, no unrequested emotion change"


# ── 8. CINEDANCE / HIGGSFIELD 连续视频 ────────────────────────────────────
# MCSLA：Model · Camera · Subject · Look · Action。本工程 Model 由任务定，
# 这里只管 Camera / Subject / Look / Action 的次序与冲突。
MCSLA_ORDER = ("camera", "subject", "action", "look")

# 视觉上互斥的运镜对：同时出现会让模型折中成一个模糊的漂移。
_CONFLICT_PAIRS: tuple[tuple[str, str], ...] = (
    ("dolly in", "dolly out"), ("push in", "pull back"), ("zoom in", "zoom out"),
    ("orbit", "static camera"), ("handheld", "locked off"),
    ("crane up", "crane down"), ("whip pan", "slow pan"),
    ("truck left", "truck right"),
)

_CAMERA_WORDS = (
    "dolly in", "dolly out", "push in", "pull back", "zoom in", "zoom out", "orbit",
    "handheld", "crane up", "crane down", "whip pan", "slow pan", "truck left",
    "truck right", "arc shot", "static camera", "locked off", "tracking shot",
)

# 一句话里出现三个以上动作动词，模型会把它们平均成"什么都没做"。
_ACTION_VERBS = (
    "grips", "grabs", "turns", "raises", "lifts", "pushes", "pulls", "steps",
    "walks", "runs", "sits", "stands", "reaches", "throws", "strikes", "kicks",
    "opens", "closes", "picks", "drops", "kneels", "leans", "swings", "dodges",
)


def one_action_guard(prompt: str, max_actions: int = 2) -> tuple[str, list[str]]:
    """一镜一动作 + 运镜不自相矛盾的减法守卫。

    返回 (处理后的提示词, 处理说明)。它**只删不加**，所以不占 token 预算——
    这是这一层里收益最大的一条：实测"一镜里三个动作"出来的片子在时间轴上一律
    被平均成缓慢漂移，看着像没动。
    """
    notes: list[str] = []
    text = str(prompt or "")
    if not text:
        return text, notes

    lo = text.lower()
    # ① 冲突运镜：留下先出现的那个，把配对里的另一个**整词**摘掉。
    #    只删单词会破坏句子（"orbit, static camera" 删成 "orbit, camera" 更费解），
    #    所以配对一律用能独立成立的短语，并在删完后清掉空出来的空格与逗号。
    for a, b in _CONFLICT_PAIRS:
        lo = text.lower()
        if a in lo and b in lo:
            drop = b if lo.index(a) < lo.index(b) else a
            text = re.sub(rf"\s*{re.escape(drop)}\s*,?\s*", " ", text, count=1, flags=re.I)
            text = re.sub(r"\s{2,}", " ", text)
            text = re.sub(r"\s+,", ",", text).strip(" ,")
            notes.append(f"运镜冲突：去掉「{drop}」（与另一条互斥）")
            lo = text.lower()

    # ② 动作超量：保留出现在最前面的 max_actions 个动词，其余不加"动词"但也不硬删
    #    —— 硬删会破坏句子语法（"turns and" 这种残句进编码器更糟）。
    #    改为记一条提示，交给调用方决定拆分镜。
    hits = [w for w in _ACTION_VERBS if re.search(rf"\b{w}\b", lo)]
    if len(hits) > max_actions:
        notes.append(f"一镜 {len(hits)} 个动作（{', '.join(hits[:5])}）："
                     "建议拆镜，模型会把它们平均成慢漂移")
    return text, notes


def mcsla_order_note() -> str:
    return ("prompt order: camera → subject → action → look; one primary camera move "
            "per shot, speed and start/end framing spelled out")


# ── 9. 九宫格场景提示词 ────────────────────────────────────────────────────
# 一格一句话。九格都写全，跨镜才不会"换了个房间"（本工程 scene 资产板只拍 2–3 格）。
NINE_GRID: tuple[str, ...] = (
    "01 主视：进门方向的正打全景，交代空间尺寸与主光位",
    "02 反打：从对面墙回看入口，确认门的相对位置",
    "03 俯拍：45° 俯视，交代家具/道具的平面关系",
    "04 平面：正俯视布局图，只画地贴与体块，不画细节",
    "05 左墙：墙面材质、挂件、光源",
    "06 右墙：对称面的差异细节（避免左右完全镜像的假空间）",
    "07 顶面：灯具形态与数量（决定这场的阴影逻辑）",
    "08 地面：材质、磨损、可交互物（水/尘/碎石/纸）",
    "09 材质微距：决定性道具的表面质感与文字载体",
)


def nine_grid_prompts() -> list[str]:
    return list(NINE_GRID)


def scene_grid_hint() -> str:
    """塞进场景环境词的一句：提醒"空间是连续的"，不是新造描述。"""
    return ("consistent room geometry across shots: same door side, same window side, "
            "same light source position")


# ── 10. 漫剧多场景打斗（场景材质适配）─────────────────────────────────────
# 打斗必须有环境交互物，否则是"贴着背景打架"。按场景材质换动词。
SCENE_MATERIAL: dict[str, str] = {
    "雨": "rain spray bursting off each impact, water shaking off cloth",
    "雪": "snow bursting up from footfalls, breath steaming in the cold",
    "泥": "mud and gravel kicking loose under the boots",
    "水": "water splashing up in sheets, ripples spreading from each step",
    "尘": "dust puffing out from every contact, grit hanging in the air",
    "沙": "sand scattering low across the ground",
    "铁": "metal ringing, sparks skittering across the floor",
    "木": "splinters snapping off the wood, boards creaking under weight",
    "玻璃": "glass cracking and skittering, reflections breaking apart",
    "火": "embers swirling up, heat shimmer bending the background",
    "车厢": "the vehicle body rocking on its suspension at each impact, loose objects sliding",
    "驾驶": "the steering wheel jolting, the dashboard rattling at each impact",
    "室内": "loose papers scattering, furniture knocking under the impact",
    "巷": "walls funneling the sound, trash and debris scattering",
}


def scene_impact_tokens(scene_text: str) -> str:
    """按场景材质给 1 条环境交互短语（≤ 14 词）。"""
    blob = str(scene_text or "")
    for k, v in SCENE_MATERIAL.items():
        if k in blob:
            return v
    return ""


# ── 汇总入口：单镜最多 2 条、≤ 30 词 ─────────────────────────────────────
_MAX_ITEMS = 2


def _get(obj, key) -> str:
    """兼容 ORM 对象与 dict（自测脚本直接从 sqlite 取行，是 dict）。"""
    if isinstance(obj, dict):
        return str(obj.get(key) or "")
    return str(getattr(obj, key, "") or "")


def skill_tokens(shot, kind: str = "video") -> str:
    """这一镜该带哪些 Skill 词（已限额）。

    kind: "image" 只给静态能表达的（微表情）；"video" 再加表演推进 / 打斗受力 /
    场景交互。分镜节奏、一致性、剧本层**不进提示词**——那是流程约束，写进画面
    描述只会挤掉叙事（本工程被 716 字符的提示词坑过一次）。
    """
    out: list[str] = []
    blob = " ".join(_get(shot, k) for k in
                    ("subject_action", "blocking", "state", "atmosphere",
                     "vfx_note", "scene_name", "description"))

    # 先判打斗：打斗镜的排序与预算跟普通镜不一样（表情要给，但只能是短版，
    # 因为受力链 16 词是硬需求，完整表情 22 词进来会把场景词全挤掉）。
    lvl = ""
    if kind == "video":
        try:
            from .action_vocab import detect_impact
            _fight_words = ("打", "拳", "踢", "刀", "枪", "撞", "扑", "扭")
            lvl = "strike" if any(w in blob for w in _fight_words) else ""
            if not lvl and detect_impact(blob) == "hard":
                lvl = "strike"
        except Exception:
            lvl = ""

    if lvl:
        # 用户口径：打斗里也要有表情。但一镜预算就那么多，所以给**短版**
        # （≤9 词，只留眉/眼/嘴），把完整版留给非打斗镜。
        _e = expression_tokens(blob, short=True)
        if _e:
            out.append(_e)
        out.append(fight_tokens(lvl))
        si = scene_impact_tokens(blob)
        if si:
            out.append(si)
    else:
        # 非打斗镜：微表情是主菜，给完整版
        e = expression_tokens(blob)
        if e:
            out.append(e)

    # 去重 + 限额。打斗镜要装三类（短表情 / 受力链 / 场景），条数与预算都放宽一档；
    # 非打斗镜仍守 2 条 28 词。
    # 词数预算比条数更重要：两条 22 词的表情叠一起就是 44 词，比条数超限更糟。
    _max_items = 3 if lvl else _MAX_ITEMS
    _budget = 38 if lvl else 28
    seen, picked, used = set(), [], 0
    for x in out:
        if not x:
            continue
        k = x[:40]
        if k in seen:
            continue
        w = len(x.split())
        if picked and used + w > _budget:
            continue
        seen.add(k)
        picked.append(x)
        used += w
        if len(picked) >= _max_items:
            break
    return ", ".join(picked)