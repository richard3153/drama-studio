"""多人站位法（staging）——把「AI 短剧站位指南」那套图蒸馏成可执行的提示词零件。

## 来源与结论（用户 2026-12-29 提供的 7 张图）

- **双人 4 型**：并排（同一水平线）/ 一前一后 / 一左一右（中间留空）/ 前景+后景；
  另有面对面 1.2–1.8m、前后错落 纵 1.2 横 0.5、背靠背 0.2–0.3、并肩 0.5–0.7、斜侧护卫 ~1m。
- **三人**：前后 / 左右 / **一前一后+左右错开（三角 0.8–1m）**；三个人挤成一排是典型废片。
- **4–6 人**：并排 0.9m / 半圆围合 0.6–0.8 / 前坐后站（同列 0.9m，前后 1m）。
- **群像**：中轴统一视线、留出通道、先结构后人物、对称提升秩序感。
- **视线**：对话时两人要面向彼此、视线在中间交汇；别都看同一侧；别都看镜头。
  情绪→视线：思考/冷静 看下或看远，质问/愤怒 直视对方，惊诧/好奇 视线向上，悲伤 视线低垂。
- **写作顺序**：人物数量 → 左右位置 → 前后关系 → 面朝方向 → 动作 → 视线 → 人物占比。

## 这里做什么

程序侧原本的 `_multi_layout_hint` 只输出 `male at left, female at right` 这种**同一平面**的
左右排布——正好撞上图里点名的"站成一条线 / 班级合影"。本模块把它换成**带纵深、带朝向、
带间距、带视线**的站位句，并提供配套负向（挡平排、挡同时看镜头、挡两人看同一侧）。

不产生任何模型调用，纯字符串；`clause()` 供拆解/重组装提示词用，`neg_for()` 供首帧负向用。
"""
from __future__ import annotations

import re

#: 写作顺序（照图上的口径，也是本模块拼句子的顺序）
PROMPT_ORDER_ZH = ("人物数量 → 左右位置 → 前后关系 → 面朝方向 → 动作 → 视线 → 人物占比")

#: 站位库：key → 中文名 / 适用 / 间距 / 英文零件
#: 英文刻意写短：这类句子会挤进 77 token 的 CLIP 预算（SDXL 通道），
#: 长句会把后面的景别/场景顶掉（见 script_service._multi_layout_hint 的实测注记）。
PATTERNS: dict[str, dict] = {
    "side_by_side": {
        "zh": "并排 / 并肩同行", "use": "聊天、同行、朋友、平等关系",
        "gap": "0.6 m",
        "en": ("standing shoulder to shoulder about 0.6 metres apart on the same ground line, "
               "turned the same way they are walking, the nearer one glancing sideways at the other"),
    },
    "face_to_face": {
        "zh": "一左一右 / 面对面", "use": "对峙、争论、谈判、施压",
        "gap": "1.2 m",
        "en": ("{a} on frame left and {b} on frame right, open space between them about "
               "1.2 metres, both turned inward in three-quarter view facing each other, "
               "eyes meeting in the gap, neither looking at the camera"),
    },
    "front_back": {
        "zh": "一前一后", "use": "主从、跟随、带路、追赶、回头",
        "gap": "1.2 m 深 + 0.5 m 横",
        "en": ("{a} in the foreground, {b} one step behind and offset to the other side "
               "about 1.2 metres back and slightly smaller in frame, "
               "{a} turned back toward {b}"),
    },
    "fg_bg": {
        "zh": "前景 + 后景", "use": "观察、对比、悬念、暗中注视",
        "gap": "近大远小",
        "en": ("{a} close in the foreground filling a large part of the frame, "
               "{b} smaller further back in softer focus, {a} watching {b}"),
    },
    "back_to_back": {
        "zh": "背靠背警戒", "use": "防守、应对突发",
        "gap": "0.3 m",
        "en": ("{a} and {b} standing back to back about 0.3 metres apart, "
               "both facing outward away from each other, alert"),
    },
    "diagonal_guard": {
        "zh": "斜侧护卫", "use": "保护、护送、主从分明",
        "gap": "1 m",
        "en": ("{a} half a step ahead on the diagonal, {b} about one metre behind and to "
               "the side in a guarding stance, {b} smaller in frame"),
    },
    "triangle": {
        "zh": "三角错落（一人前、两人后）", "use": "三人交谈、围观、群戏",
        "gap": "0.8–1 m",
        "en": ("one figure in the foreground, the other two behind and offset to left and "
               "right, the three forming a triangle about 0.9 metres apart, "
               "no two of them on the same depth plane, faces turned toward whoever speaks"),
    },
    "arc": {
        "zh": "半圆围合", "use": "围坐、围炉、小组讨论、亲密互动",
        "gap": "0.6–0.8 m",
        "en": ("seated in a shallow arc around a common centre, about 0.7 metres apart, "
               "shoulders angled inward, attention on the middle"),
    },
    "two_row": {
        "zh": "前坐后站双层", "use": "家宴、客厅群像、集体谈话",
        "gap": "同列 0.9 m / 前后 1 m",
        "en": ("front row seated, back row standing one metre behind and offset between the "
               "seated heads, about 0.9 metres apart within each row, "
               "back row clearly higher and further"),
    },
    "row_even": {
        "zh": "横向并排（错肩）", "use": "关系平等的集体闲聊",
        "gap": "0.9 m",
        "en": ("standing in one row about 0.9 metres apart, each body angled a little "
               "inward so the row does not read as a line-up"),
    },
    "crowd_symmetric": {
        "zh": "群像中轴对称", "use": "发布会、典礼、会场、仪式",
        "gap": "纵横 1.2–1.5 m + 中轴通道",
        "en": ("crowd arranged symmetrically about the centre axis, a clear aisle running "
               "through the middle, front rows lower and back rows higher, "
               "every head turned toward the same focal point"),
    },
}

#: 关键词 → 站位（按优先级从上到下匹配，第一个命中即用）
_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("back_to_back", ("背靠背", "背对背", "警戒", "防守", "back to back")),
    ("diagonal_guard", ("护卫", "护送", "保护", "搀扶", "guard", "escort")),
    ("crowd_symmetric", ("发布会", "典礼", "仪式", "会场", "宴席", "大典", "群像", "众人",
                         "ceremony", "audience", "crowd")),
    ("two_row", ("家宴", "前坐后站", "坐着", "围坐", "两排")),
    ("arc", ("围坐", "围炉", "围着", "围成一圈", "半圆", "circle around", "arc")),
    ("fg_bg", ("暗中", "远处", "遥望", "观察", "注视", "偷看", "盯着", "watch")),
    ("front_back", ("跟随", "跟在", "带路", "追赶", "追着", "跑向", "身后", "回头",
                    "领路", "follow", "chase", "behind")),
    ("face_to_face", ("对峙", "质问", "争吵", "争辩", "谈判", "怒视", "逼问", "瞪", "拦",
                      "指责", "施压", "冷笑", "厉声", "confront", "argue")),
    ("row_even", ("并排", "一排", "列队", "众弟子", "站成一排")),
    ("side_by_side", ("并肩", "同行", "一起走", "散步", "并走", "walk together")),
]

#: 视线情绪 → 一句视线说明（图 10 的"根据情绪调整视线方向"）
GAZE_CUES: list[tuple[str, str, str]] = [
    ("down", ("低头", "垂下头", "垂眼", "垂下眼", "看地面", "目光朝地面", "视线向下",
              "向下倾斜", "黯然"), "eyes cast down toward the floor, eyelids lowered"),
    ("far", ("看远处", "望向", "眺望", "出神", "沉思", "若有所思"),
     "eyes focused on something far beyond the frame, unfocused foreground gaze"),
    ("up", ("抬头", "仰望", "惊诧", "好奇", "张望"),
     "eyes lifted slightly upward, chin raised a touch"),
    ("hold", ("直视", "瞪", "逼视", "怒视", "质问", "冷冷地看"),
     "eyes locked straight on the other person, not blinking"),
]

#: 平排/合影类负向（多人才加，单人镜加了会伤构图）
NEG_BASE = ("characters lined up in a flat row, line-up photo, class photo composition, "
            "all characters on the same depth plane, identical standing poses, "
            "figures overlapping and blocking each other")
NEG_GAZE = "all characters looking at the camera, all characters looking the same direction"


def _dup(labels: list[str]) -> bool:
    """标签重复（两个 male）时，方位词比性别更好用。"""
    seen = [str(x or "").strip().lower() for x in labels]
    return len(set(seen)) < len(seen)


def pick(n: int, text: str = "") -> str:
    """按人数 + 文本挑一个站位。三人及以上默认**不排成一行**。"""
    low = str(text or "").lower()
    for key, kws in _RULES:
        if any(k.lower() in low for k in kws):
            # 双人不该落进"围坐/中轴群像"这类多人位
            if n == 2 and key in ("arc", "two_row", "crowd_symmetric", "row_even", "triangle"):
                continue
            # 三人及以上不该落进"背靠背/斜侧护卫"这种二人关系
            if n >= 3 and key in ("back_to_back", "diagonal_guard", "side_by_side",
                                  "face_to_face", "front_back", "fg_bg"):
                continue
            return key
    if n <= 2:
        return "face_to_face"
    if n == 3:
        return "triangle"
    if n >= 6:
        return "crowd_symmetric"
    return "two_row"


# ── 体位守卫 / 景别收口（#411，2026-12-30 第二批图 02/04）────────────────────
# 图 02：双人交谈用特写/过肩/近景交替的正反打，视线与左右关系保持一致；
# 图 04：上一镜收尾姿态 = 下一镜起始姿态。
# 现场：P45 ep1 三个双人镜分别写的是「沈鹤年俯身看剑」「一人跪一人站俯视」「沈砚向前倾倒」，
# 全被默认的 face_to_face 模板压成"两人对称站立、视线在中间交汇"，QC 三镜全判"内容与动作不符"。
# 判据：中文动作句里出现体位词时，站位模板只给"谁在哪侧、隔多远"，不再替模型决定站/坐/跪。
_POSTURE = ("跪", "俯身", "弯腰", "屈膝", "蹲", "躺", "倒地", "跌倒", "倒下",
            "伏", "趴", "坐", "倾倒", "踉跄")
#: 站姿专属模板（体位词命中时要让位）
_STANDING_KEYS = ("face_to_face", "side_by_side", "row_even", "back_to_back", "diagonal_guard")
#: 近景级景别：两个人的 1.2 米间距塞不进胸上景别，会被模型解成"退后拉全身"
_TIGHT_SIZES = ("中近景", "近景", "特写", "大特写")


def gaze_of(text: str = "") -> str:
    low = str(text or "").lower()
    for key, kws, _en in GAZE_CUES:
        if any(k.lower() in low for k in kws):
            return key
    return ""


def _names(labels: list[str], n: int) -> list[str]:
    """把标签整理成能塞进句子的指代。重复标签改用方位描述。"""
    out = []
    if _dup(labels):
        for i in range(n):
            if n == 2:
                # 【#410】这里不能再返回 "the figure on frame left"：face_to_face 模板
                # 自己就会拼 "… on frame left and … on frame right"，两段叠加后
                # 提示词里出现 "the figure on frame left on frame left"（P45 s15/s16
                # 实测），模型读到两个方位、权重被稀释。改成不带方位的指代。
                out.append("the left-hand figure" if i == 0 else "the right-hand figure")
            elif n == 3:
                out.append(("the foreground figure", "the figure on frame left",
                            "the figure on frame right")[i])
            else:
                out.append(f"person {i + 1}")
        return out
    for i in range(n):
        lab = str(labels[i] if i < len(labels) else "" or "").strip() or f"person {i + 1}"
        out.append(f"the {lab}" if not lab.startswith("the ") else lab)
    return out


def clause(labels: list[str], n: int, text: str = "", *, tail: str = "",
           size: str = "") -> str:
    """产出一句站位（自带前导逗号），顺序＝图上的写作顺序：数量→左右→前后→朝→视线。

    `size` 传该镜景别：近景级会把双人间距压到 0.6 米，否则"两人 1.2 米分开 + 胸上景别"
    在几何上不成立，模型只能退后拉全身（P45 ep1 s16/s23 现场）。
    """
    if n <= 1:
        return ""
    key = pick(n, text)
    who = _names(labels, n)
    pat = PATTERNS.get(key) or PATTERNS["triangle"]
    sz = (size or "").strip()
    # 体位守卫：动作写了跪/俯身/倾倒，就不再套"对称站立对视"的站姿模板
    posture = next((w for w in _POSTURE if w in (text or "")), "")
    body = ""
    if n == 2 and posture and key in _STANDING_KEYS:
        body = (f"{who[0]} on frame left and {who[1]} on frame right, "
                f"about {pat['gap']} apart, clearly separated, "
                "their bodies held at clearly different heights as their postures differ, "
                "each turned the way their own action turns them")
    if not body:
        if n == 2:
            body = pat["en"].format(a=who[0], b=who[1])
        elif n == 3 and key not in ("arc", "two_row", "row_even", "crowd_symmetric"):
            # 三人默认三角错落：图里点名的废片就是"三个人挤成一排"
            body = PATTERNS["triangle"]["en"]
        else:
            body = pat["en"]
    # 近景级：双人间距必须收窄，否则与"胸上景别"打架
    if n == 2 and sz in _TIGHT_SIZES:
        body = body.replace("about 1.2 metres", "about 0.6 metres") \
                   .replace("about 1.2 m", "about 0.6 m")
    # 视线：图的第 ④ 条——视线要跟情绪走，不能一律看镜头
    # 与"目光朝地面/看远处"打架时，先把对望那句摘掉，否则一句让两人对视、
    # 一句让人低头，模型只会挑一个执行（P44 s2 实测过这种自相矛盾）。
    g = gaze_of(text)
    if g in ("down", "far", "up"):
        body = body.replace("eyes meeting in the gap, ", "")
        body += ", " + next(e for k, _w, e in GAZE_CUES if k == g)
    elif g == "hold" and n == 2 and "eyes meeting" not in body:
        body += ", eyes locked on each other"
    if tail:
        body += ", " + tail
    # 【#410】兜底去重：任何模板与指代叠加出 "… on frame left on frame left"
    # 这种双方位时压回一句（P45 s15/s16/s23 实测），否则模型会按两个方位各画一半。
    body = re.sub(r"on frame (left|right)\s+on frame \1", r"on frame \1", body)
    return ", " + body


def neg_for(n: int, text: str = "") -> str:
    """多人镜负向：挡平排合影 + 挡集体看镜头/看同一侧。"""
    if n <= 1:
        return ""
    out = NEG_BASE
    if n >= 3:
        out += ", " + NEG_GAZE
    else:
        out += ", all characters looking at the camera"
    return out


def note_zh(n: int, text: str = "") -> str:
    """给日志/体检用的中文一行说明。"""
    if n <= 1:
        return ""
    key = pick(n, text)
    p = PATTERNS.get(key, {})
    return f"{n} 人 · {p.get('zh', key)} · 间距 {p.get('gap', '')} · 适用：{p.get('use', '')}"


def plan(n: int, text: str = "") -> dict:
    """结构化站位方案（前端/QC 可直接展示，不必解析英文）。"""
    key = pick(n, text)
    p = PATTERNS.get(key, {})
    return {"key": key, "zh": p.get("zh", key), "gap": p.get("gap", ""),
            "use": p.get("use", ""), "gaze": gaze_of(text),
            "clause": clause([""] * max(0, n), n, text).lstrip(", "),
            "order": PROMPT_ORDER_ZH}


def _tag_ok(lab: str) -> bool:
    return bool(re.search(r"[a-zA-Z]", str(lab or "")))