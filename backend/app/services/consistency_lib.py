"""#420 角色一致性锁定 + 合规检查（五张 CHARACTER CONSISTENCY 方法论图蒸馏）。

来源（用户 2026-12-31 给的 5 张图《AI 影视创作·CHARACTER CONSISTENCY》）：
  01「同一角色如何保持一致」→ 角色定位 / 核心标签 / 发型特征 / 标准四视图 /
      **配饰规则：金色吊坠项链为固定识别点，每镜必带** / 镜头气质（低饱和冷光克制）/
      表情参考 / 角色配色 / 动作参考 / 细节特写 + 「统一角色档案卡，在每一段分镜生成时直接调用」
  02「建立表情动作库」→ 先固定机位与光线，每次只换一种表情；表情 6 档 / 头部角度 3 档 /
     常用手势 3 档 / 全身动作 3 档；「手势可以多、人不变」
  03「换场景时提示词怎么写」→ **人物固定 / 镜头变化 / 场景变化** 三段式；
     规则①角色描述放提示词最开头（权重最高，先锁脸/发/穿搭）；②场景词放后半段
  04「角色变样，怎么修」→ 四类偏差各配修法（脸型变化 / 服装跑色 / 发型改变 / 换景后变脸）；
     出图自查五项；**每次只修正一个变量**
  05「男主角色一致性检查清单」→ 三锚点（身份/穿搭/气质）+ 六项一致性矩阵
     （脸型/发型/妆容/服装/配饰/气质）+ 出图前四项（提示词清单/参考图/变量控制/动作分镜）
     + 出图后四项（脸部/服装/配饰/镜头比例校验）+ 快速修正原则（定位→对照定妆→重出→核验）

为什么单独建库：这五张图讲的是一套**闭环纪律**，程序里原本只有零散的零件——
生成侧有槽位、核验侧有 frame_qc，但缺三样东西：
  1. 「配饰是固定识别点，每镜必带」这条硬约束（`_char_short` 把 accessories 排在配额最后，
     实测常被整套裁掉；且 QC 侧**完全没有**配饰判据）；
  2. 「一次只改一个变量」的重出纪律（有 repair 动作映射，但没有"这次改了几项"的核对）；
  3. 偏差**归因**（frame_qc 只会说 identity fail，不区分是脸型/跑色/发型/换景变脸，
     因而无法定点修一处）。

本模块只做纯函数（不碰 DB、不调 LLM），这样组装侧、质检侧、API 侧都能共用，
也能用 `_verify_consistency.py` 零成本验收。
"""
from __future__ import annotations

import re

# ════════════════════════════════════════════════════════════════════
# 一、三锚点（图 01 / 图 05）：角色档案卡把"不变的东西"分成三栏
# ════════════════════════════════════════════════════════════════════
# 每栏对应程序里的哪些槽位。`carry=True` 的那栏是**跨镜硬约束**：
# 图里写的是"金色吊坠项链为固定识别点，每镜必带"，所以它不是"有空就写"，
# 而是每个镜头都要在提示词里出现（特写镜也一样——特写正是认人的时候）。
ANCHORS: tuple[dict, ...] = (
    {"key": "identity", "cn": "身份锚点",
     "items": ("脸型", "五官比例", "发缝与刘海", "肤色"),
     "slots": ("face_detail", "face", "skin", "hair")},
    {"key": "wear", "cn": "穿搭锚点",
     "items": ("主服装单品", "层次", "剪裁"),
     "slots": ("clothing",)},
    {"key": "carry", "cn": "配饰固定识别点",
     "items": ("固定配饰（每镜必带）",),
     "slots": ("accessories",), "carry": True},
    {"key": "aura", "cn": "气质锚点",
     "items": ("神态", "气场", "镜头气质"),
     "slots": ("aura", "makeup")},
)

# 六项一致性矩阵（图 05）。第三列是"怎么判"，给人看；slots 给程序查齐备度。
CHECK_ITEMS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("face", "脸型", "下颌线 / 眉眼比例 / 脸部轮廓", ("face_detail", "face")),
    ("hair", "发型", "发缝位置 / 发长 / 蓬松度", ("hair",)),
    ("makeup", "妆容", "肤色档 / 妆感 / 眉眼状态", ("makeup", "skin")),
    ("costume", "服装", "单品 / 主辅色 / 材质", ("clothing",)),
    ("accessory", "配饰", "固定识别点是否稳定在场", ("accessories",)),
    ("aura", "气质", "冷静强势的神态与动作是否是同一人", ("aura", "expression")),
)

# 出图前 / 出图后两张清单（图 05 的两块卡片）
PRE_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("prompt", "提示词清单", "六项锚点是否都在正向串里，且人物段排在场景段之前"),
    ("ref", "参考图", "脸锁/定妆照是否存在（换景=只改场景，参考图不换）"),
    ("vars", "变量控制", "这一次相对上一版只改了一个变量"),
    ("action", "动作分镜", "动作可拍（有主体、部位特写不写全身）"),
)
POST_ITEMS: tuple[tuple[str, str, str], ...] = (
    ("face", "脸部校验", "脸型/眉眼比例是否与定妆照一致"),
    ("costume", "服装校验", "单品与主色是否跑色"),
    ("accessory", "配饰校验", "固定识别点是否还在身上"),
    ("framing", "镜头比例", "景别与头身比是否与本镜镜头卡相符"),
)

# ════════════════════════════════════════════════════════════════════
# 二、固定识别配饰（图 01「每镜必带」）
# ════════════════════════════════════════════════════════════════════
# 【现场】P45 沈砚的 accessories 槽写的是 `broken sword hilt`（断剑剑柄）——
# 那是**道具**，不是配饰。旧 `_char_short` 把它当随身配饰写进了每一镜的外观串
# （实测 budget=22 输出里有 "short, broken sword hilt"），等于给所有镜头挂了
# 一截断剑；而真正的"每镜必带"配饰又因为配额排最后被裁掉。
# 所以先分两类：武器/道具类**不是**识别点，纯配饰类才是。
_CARRY_BAD = (
    "sword", "blade", "hilt", "dagger", "knife", "spear", "lance", "bow ", "arrow",
    "shield", "staff", "cane", "whip", "fan ", "umbrella", "lantern", "basket",
    "bag", "box", "satchel", "scroll", "book", "cup", "bowl", "rope", "candle",
    "剑", "刀", "匕首", "枪", "戟", "弓", "箭", "盾", "棒", "杖", "鞭", "扇",
    "伞", "灯笼", "包", "箱", "篮", "卷轴", "书", "杯", "碗", "绳", "笛", "令牌",
)
# 真·配饰（图里点名的是"金色吊坠项链"）
_CARRY_GOOD = (
    "necklace", "pendant", "choker", "locket", "chain", "amulet", "brooch",
    "earring", "ear stud", "bracelet", "bangle", "ring", "cuff", "anklet",
    "项链", "吊坠", "颈饰", "璎珞", "项圈", "长命锁", "戒指", "耳环", "耳钉",
    "耳坠", "手镯", "手串", "玉镯", "玉佩", "腰佩", "腰饰", "腰牌", "香囊", "护身符",
    "扳指", "臂钏", "步摇",
)
# 中文配饰 → 英文短语（写成短语而不是单词：单独的 "tassels" 太弱，模型不认）
_CARRY_EN: tuple[tuple[str, str], ...] = (
    ("璎珞", "a beaded collar necklace"),
    ("长命锁", "a locked pendant necklace"),
    ("项链", "a pendant necklace"),
    ("吊坠", "a pendant necklace"),
    ("颈饰", "a neck ornament"),
    ("项圈", "a choker"),
    ("玉佩", "a jade pendant"),
    ("腰佩", "a waist pendant"),
    ("腰饰", "a waist ornament"),
    ("腰牌", "a waist plaque"),
    ("香囊", "a cloth sachet at the waist"),
    ("护身符", "an amulet"),
    ("戒指", "a ring"),
    ("扳指", "a thumb ring"),
    ("耳环", "earrings"),
    ("耳坠", "drop earrings"),
    ("耳钉", "stud earrings"),
    ("手镯", "a bracelet"),
    ("手串", "a beaded bracelet"),
    ("臂钏", "an armlet"),
    ("玉镯", "a jade bangle"),
    ("步摇", "a dangling hair ornament"),
)

_SPLIT = re.compile(r"[,，、;；/|]+")


def _segs(v) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in _SPLIT.split(str(v or "")) if x.strip()]


def carry_of(slots: dict) -> str:
    """角色的**固定识别点**原文（配饰）。返回 '' 表示这个角色没有识别点。

    优先级：显式覆盖 `carry_accessory` > `accessories` > 服饰卡的配饰项。
    显式覆盖允许空串——写空串就等于"这个角色不锁配饰"，不会被下面的回退捡回来。
    """
    slots = slots if isinstance(slots, dict) else {}
    if "carry_accessory" in slots:
        return str(slots.get("carry_accessory") or "").strip()
    cands = _segs(slots.get("accessories"))
    try:
        card = slots.get("costume_card") or {}
        if isinstance(card, dict):
            cands += _segs(card.get("配饰") or card.get("accessory"))
    except Exception:
        pass
    for seg in cands:
        low = seg.lower()
        if any(b in low for b in _CARRY_BAD) and not any(g in low for g in _CARRY_GOOD):
            continue          # 武器/道具，不是配饰
        if any(g in low for g in _CARRY_GOOD):
            return seg
    return ""


def carry_en(text: str, max_words: int = 4) -> str:
    """识别点 → 英文短语（≤max_words 词）。已经是英文就按词截，中文走映射表。"""
    t = str(text or "").strip()
    if not t:
        return ""
    low = t.lower()
    # 英文配饰：保留"冠词 + 名词"这种能独立成句的形态
    if re.search(r"[a-z]", low) and not re.search(r"[\u4e00-\u9fff]", t):
        words = t.replace(",", " ").split()
        out = words[:max_words]
        if out and out[0].lower() in ("a", "an", "the"):
            return " ".join(out)
        return " ".join((["a"] + out)[:max_words])
    for cn, en in _CARRY_EN:
        if cn in t:
            # 带上原文里的颜色/材质限定（"金色吊坠项链" → gold a pendant necklace 太重，
            # 这里只取颜色词加到前面，其余细节交给资产图）
            color = next((c for c in ("金", "银", "玉", "铜", "黑", "白", "红", "青")
                          if c in t), "")
            c_en = {"金": "gold", "银": "silver", "玉": "jade", "铜": "bronze",
                    "黑": "black", "白": "white", "红": "red", "青": "cyan"}.get(color, "")
            if not c_en:
                return en
            body = re.sub(r"^(a|an|the)\s+", "", en)
            # 表里已经写过颜色（玉佩→jade pendant）就别再叠一层："jade jade pendant"
            if re.search(rf"\b{c_en}\b", body):
                return en
            return f"{c_en} {body}".strip()
    return ""


def carry_clause(slots: dict, max_words: int = 4) -> str:
    """`_char_short` 用的识别点英文串（认得出配饰才算，认不出返回空）。"""
    return carry_en(carry_of(slots), max_words=max_words)


def carry_rest(slots: dict) -> str:
    """去掉识别点之后剩下的配饰（避免同一件东西在同一句里写两遍）。"""
    slots = slots if isinstance(slots, dict) else {}
    used = carry_of(slots)
    return ", ".join(s for s in _segs(slots.get("accessories")) if s != used)


# ════════════════════════════════════════════════════════════════════
# 三、三段式与顺序闸门（图 03）
# ════════════════════════════════════════════════════════════════════
THREE_PART: tuple[tuple[str, str], ...] = (
    ("figure", "人物固定：脸型/五官/发缝刘海/肤色/服装单品/固定配饰"),
    ("lens", "镜头变化：景别/角度/动作/情绪/运镜"),
    ("scene", "场景变化：地点/时间/天气/光线/氛围色调"),
)
ORDER_RULES: tuple[str, ...] = (
    "角色描述放在提示词最开头，权重最高，先锁人脸、发型与穿搭",
    "场景词放后半段，避免覆盖人物固定项",
)


def order_gate(prompt: str, figure_seg: str = "", scene_seg: str = "") -> dict:
    """顺序闸门：人物段必须出现在场景段之前（图 03 规则②）。

    判法不用猜词性——调用方把**自己拼进去的那两段原文**递进来，这里比位置。
    这样"动作句里顺嘴提到走廊"不会被误判成场景段提前。
    """
    p = str(prompt or "")
    f = str(figure_seg or "").strip().strip(",")
    s = str(scene_seg or "").strip().strip(",")
    if not p or not f or not s:
        return {"ok": True, "why": "段不全，跳过"}
    at_f = p.find(f)
    at_s = p.find(s)
    if at_f < 0 or at_s < 0:
        return {"ok": True, "why": "段未在提示词中出现（可能被裁），跳过"}
    ok = at_f < at_s
    return {"ok": ok, "at_figure": at_f, "at_scene": at_s,
            "why": "人物段在场景段之前" if ok else "场景段跑到了人物段前面"}


def three_part(figure: str = "", lens: str = "", scene: str = "") -> str:
    """按 人物固定 → 镜头变化 → 场景变化 的顺序拼一条提示词（空段自动跳过）。"""
    return ", ".join(x.strip().strip(",") for x in (figure, lens, scene) if str(x or "").strip())


# ════════════════════════════════════════════════════════════════════
# 四、表情动作库的另外三轴（图 02）
# ════════════════════════════════════════════════════════════════════
# 表情本身已在 `expression_lib`（59 条 + 11 条光位），这里补图 02 的另外三轴。
# 图里的纪律：**先固定机位与光线，每次只换一种表情**；头部只改转向，
# 发型物质与面部比例不动；手势可以多、人不变。
HEAD_ANGLES: tuple[tuple[str, str, str], ...] = (
    ("face_on", "正视", "facing the camera head-on, both eyes level"),
    ("head_turn", "转头", "head turned to one side, eyes toward the same side"),
    ("profile", "侧面", "true side profile, one eye visible"),
)
GESTURES: tuple[tuple[str, str, str], ...] = (
    ("pocket", "插兜站立", "one hand in the pocket, shoulders square"),
    ("chin", "抬手思考", "one hand raised to the chin, elbow low"),
    ("explain", "摆手说明", "one open palm turned up, explaining gesture"),
)
BODY_POSES: tuple[tuple[str, str, str], ...] = (
    ("upright", "挺拔站姿", "standing upright, weight even on both feet"),
    ("observe", "侧身观察", "body angled to one side, weight on the back foot, watching"),
    ("gaze", "优雅凝视", "still stance, chin slightly lowered, long steady gaze"),
)
POSE_RULES: tuple[str, ...] = (
    "先固定机位与光线，每次只换一种表情",
    "头部只改转向，发型物质与面部比例不动",
    "手势可以多、人不变：换手势不重写人物锚点",
)


def _pick(table, key: str) -> str:
    k = str(key or "").strip().lower()
    for row in table:
        if row[0] == k or row[1] == str(key or "").strip():
            return row[2]
    return ""


def pose_tokens(head: str = "", gesture: str = "", body: str = "") -> str:
    """头部角度 + 手势 + 全身动作 → 一段英文（三轴各自可空）。"""
    return ", ".join(x for x in (_pick(HEAD_ANGLES, head), _pick(GESTURES, gesture),
                                 _pick(BODY_POSES, body)) if x)


# ── 三轴在 motion_json 里占的三个键 ─────────────────────────────────────
# 为什么不复用既有的 `posture` / `gesture`：那两个是**自由文本**（"seated, leaning
# forward" / "hands clasped"），这里是**枚举档位**。混用一个键会出现"用户在 UI 里
# 选了档位，把原来手写的自由句覆盖掉"这种静默丢数据的情况，而自由句往往更精确。
# 所以并列存放：档位负责"这一镜是哪一格"，自由句负责"具体到什么样子"。
POSE_KEYS: tuple[str, ...] = ("head_angle", "gesture_tier", "body_stance")
POSE_TABLES = {"head_angle": HEAD_ANGLES, "gesture_tier": GESTURES,
               "body_stance": BODY_POSES}
POSE_CN = {"head_angle": "头部角度", "gesture_tier": "手势", "body_stance": "全身动作"}
# 图 02 的纪律：头部只改转向、手势可多人不变——所以英文里要明确"其余不动"
POSE_HEAD_LOCK = "same hairstyle and facial proportions, only the head direction changes"


def pose_resolve(key: str, value) -> str:
    """档位值 → 英文 token。

    三种入参都认（同一份数据会被 LLM、UI、老数据分别写入）：
      · 枚举 key：`face_on` / `pocket` / `upright`
      · 中文档位名：`正视` / `插兜站立` / `挺拔站姿`
      · 英文自由句（≥3 词或以大写开头）：原样透传，不做映射
    """
    v = str(value or "").strip()
    if not v:
        return ""
    table = POSE_TABLES.get(key) or ()
    hit = _pick(table, v)
    if hit:
        return hit
    if len(v.split()) >= 3:          # 用户手写的英文句子，别动它
        return v
    return ""


def pose_of(motion) -> dict:
    """从 motion（或整条 shot）里取三轴 → {key: 英文 token}，空的键不出现。"""
    m = motion if isinstance(motion, dict) else {}
    out = {}
    for k in POSE_KEYS:
        tok = pose_resolve(k, m.get(k))
        if tok:
            out[k] = tok
    return out


def pose_clause(motion, with_lock: bool = False) -> str:
    """三轴 → 一段英文（可直接拼进首帧/视频提示词）。空 motion 返回空串。

    `with_lock=True` 时在头部转向档后补一句"发型与面部比例不变"——图 02 的
    纪律「头部只改转向，发型物质与面部比例不动」，不写这句模型会把侧头
    理解成换了个角度重新画脸。
    """
    got = pose_of(motion)
    parts = []
    head = got.get("head_angle")
    if head:
        parts.append(head)
        if with_lock and head != _pick(HEAD_ANGLES, "face_on"):
            parts.append(POSE_HEAD_LOCK)
    for k in ("gesture_tier", "body_stance"):
        if got.get(k):
            parts.append(got[k])
    return ", ".join(parts)


def pose_miss(prompt: str, motion) -> list[str]:
    """生成侧核验：motion 里填了档位，但提示词里没有落地 → 返回缺的轴名。

    存在的意义：模板槽位是会被裁的（77 token），"填了"不等于"进了画面"。

    判据不能拿 token 的前两个词比：档位英文里大量 "one hand…" / "both feet…" 这类
    通用词，旧提示词本来就含 hand / feet，比了等于恒过（第一版实测就是这样假通过）。
    改成取 token 去停用词后**最长的那个实词**——`pocket` / `shoulders` / `turned` /
    `profile` 这种词不会在别处顺嘴出现，出现即证明这一轴真的进了串。
    """
    p = str(prompt or "").lower()
    got = pose_of(motion)
    if not p or not got:
        return []
    miss = []
    for k, tok in got.items():
        words = [w for w in re.split(r"[^a-z]+", str(tok).lower()) if len(w) >= 4]
        key = max(words, key=len) if words else ""
        if key and key not in p:
            miss.append(POSE_CN.get(k, k))
    return miss


def pose_axis_options() -> list[dict]:
    """给 UI / API 的三轴选项表（单一来源：UI 不再自己抄一份档位名）。"""
    out = []
    for k in POSE_KEYS:
        out.append({"key": k, "cn": POSE_CN[k],
                    "options": [{"v": v, "cn": cn, "en": en}
                                for v, cn, en in POSE_TABLES[k]]})
    return out


def pose_norm(raw) -> dict:
    """LLM 给的 pose_axis（中文名/key 混杂）→ 存库用的 {motion_json 键: 枚举key}。

    认两套键名：拆解 schema 里的短名 `head/gesture/body`（LLM 写这个），
    以及 `motion_json` 里的长名 `head_angle/gesture_tier/body_stance`（存这个）。
    短名 `gesture` 与 motion_json 里的自由文本 `gesture` **同名但不同物**——
    这里只解析 `pose_axis` 对象，不会碰 motion_json 那段自由文本。

    认不出来的一律丢弃（不猜），空 dict 表示这一镜没指定档位。
    """
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k in POSE_KEYS:
        short = k.split("_")[0] if k != "body_stance" else "body"
        v = str(raw.get(k) or raw.get(short) or "").strip()
        if not v:
            continue
        table = POSE_TABLES[k]
        hit = next((row[0] for row in table if row[0] == v.lower() or row[1] == v), "")
        if hit:
            out[k] = hit
    return out


# ════════════════════════════════════════════════════════════════════
# 五、四类偏差与修法（图 04）+ 单变量纪律（图 04/05）
# ════════════════════════════════════════════════════════════════════
# 每类偏差都写成"定位 → 对照定妆 → 只改一处 → 再核验"里的**那一处**：
# `touch` 是允许动的槽位，`keep` 是必须原样保留的东西，`neg` 是这一类专属的差分负向。
DEVIATIONS: tuple[dict, ...] = (
    {"key": "face_shape", "cn": "脸型变化",
     "why": "下颌线、眉眼比例、五官距离被重算",
     "fix": "拿正面定妆照对照，只重写 face_detail 里的脸型段，其余一字不动",
     "touch": ("face_detail",),
     "keep": ("hair", "clothing", "accessories", "seed", "face_lock"),
     "neg": ("different face shape, wider jaw, narrower face, reshaped cheekbones, "
             "changed facial proportions")},
    {"key": "costume_color", "cn": "服装跑色",
     "why": "主色/辅色被底模按先验换了一套",
     "fix": "把主服装单品与主辅色写全（形制+颜色+材质），单品不许换",
     "touch": ("clothing",),
     "keep": ("face_detail", "hair", "accessories", "seed", "face_lock"),
     "neg": ("wrong garment color, recolored costume, different fabric, "
             "different garment silhouette")},
    {"key": "hair_change", "cn": "发型改变",
     "why": "发缝、发长、蓬松度被改（短发/换发型）",
     "fix": "锁定发缝位置、刘海分法、发长与蓬松度，明写不变短发",
     "touch": ("hair",),
     "keep": ("face_detail", "clothing", "accessories", "seed", "face_lock"),
     "neg": ("short hair, changed hairstyle, different hair part, flat hair, "
             "receding hairline, different hair length")},
    {"key": "scene_face_drift", "cn": "换景后变脸",
     "why": "换场景时把人物基础设定一起重写了",
     "fix": "沿用定妆照，只改场景描述（地点/时间/光线/氛围），人物段原样带过去",
     "touch": ("scene",),
     "keep": ("face_detail", "hair", "clothing", "accessories", "seed", "face_lock"),
     "neg": ("different person in the new location, new face, changed identity "
             "after scene change")},
)
DEV_BY_KEY = {d["key"]: d for d in DEVIATIONS}

# 「出图自查」五项（图 04 底部）——人眼清单，给报告用
SELF_CHECK: tuple[str, ...] = ("脸型眉眼", "发缝刘海", "服装主色", "固定配饰", "妆容统一")


def diff_slots(before: dict, after: dict,
               keys: tuple[str, ...] = ("face_detail", "face", "hair", "skin",
                                        "makeup", "clothing", "accessories",
                                        "headdress", "aura", "scene")) -> list[str]:
    """两次设定之间**真的变了**的槽位（空串与缺失视为同值）。"""
    a = before if isinstance(before, dict) else {}
    b = after if isinstance(after, dict) else {}
    out = []
    for k in keys:
        va = str(a.get(k) or "").strip()
        vb = str(b.get(k) or "").strip()
        if va != vb:
            out.append(k)
    return out


def single_variable(before: dict, after: dict) -> dict:
    """「一次只改一项」核对：返回改了哪几项、是否合规。"""
    changed = diff_slots(before, after)
    return {"changed": changed, "ok": len(changed) <= 1,
            "why": "只改一项" if len(changed) <= 1 else f"同时改了 {len(changed)} 项：{'、'.join(changed)}"}


def diagnose(fail_cats=(), changed=(), vl_text: str = "") -> dict:
    """把 QC 的失败项 + 这次动过的槽位 → 四类偏差之一 + 修法。

    判定顺序（从严到松）：
      1. 动过 hair → 发型改变（最容易被底模顺手改掉的一项）；
      2. 动过 scene 且身份判错 → 换景后变脸；
      3. 动过 clothing 或画面描述里有颜色词 → 服装跑色；
      4. 其余身份类失败 → 脸型变化（默认，最保守）。
    """
    cats = {str(x) for x in (fail_cats or ())}
    ch = {str(x) for x in (changed or ())}
    text = str(vl_text or "").lower()
    if "hair" in ch:
        key = "hair_change"
    elif "scene" in ch and (cats & {"identity", "content"}):
        key = "scene_face_drift"
    elif "clothing" in ch or re.search(r"衣|服|颜色|色|garment|cloth|jacket|robe|coat", text):
        key = "costume_color" if (cats & {"identity", "content"} or "clothing" in ch) else "face_shape"
    else:
        key = "face_shape"
    d = dict(DEV_BY_KEY[key])
    d["changed"] = sorted(ch)
    d["fail_cats"] = sorted(cats)
    return d


# ════════════════════════════════════════════════════════════════════
# 六、出图前 / 出图后 两张清单（图 05）
# ════════════════════════════════════════════════════════════════════
_NONHUMAN_HINT = re.compile(
    r"non-?human|spirit|ghost|wraith|phantom|monster|creature|demon|beast|skeleton|"
    r"妖|鬼|非人|灵体|怪物", re.I)


def coverage(slots: dict) -> dict:
    """六项矩阵齐备度：每项在槽位里有没有可判内容。

    「缺」和「不适用」必须分开（否则整集报告全是噪声）：
      · 配饰项——角色压根没写配饰 = 本角色不锁识别点，**不算缺**；
        写了但写的是道具（`broken sword hilt`）= 真缺，要报"槽位写的是道具"；
      · 妆容项——非人角色（水鬼/妖/鬼）本来就不上妆，不算缺。
    """
    slots = slots if isinstance(slots, dict) else {}
    nonhuman = bool(_NONHUMAN_HINT.search(" ".join(str(v) for v in slots.values() if v)))
    out = {}
    for key, cn, how, keys in CHECK_ITEMS:
        hit = next((k for k in keys if str(slots.get(k) or "").strip()), "")
        ok, note = bool(hit), ""
        if not ok and key == "accessory":
            raw = str(slots.get("accessories") or "").strip()
            if raw:
                ok, note = False, "配饰槽写的是道具/武器，不能当识别点"
            else:
                ok, note = True, "本角色不锁配饰"
        if not ok and key == "makeup" and nonhuman:
            ok, note = True, "非人角色不适用"
        out[key] = {"cn": cn, "how": how, "ok": ok, "from": hit, "note": note}
    return out


def preflight(char_names=(), slots_by_name: dict | None = None, prompt: str = "",
              figure_seg: str = "", scene_seg: str = "", has_ref: bool = False,
              changed=None, has_action: bool = True, size: str = "") -> dict:
    """出图前四项（图 05 左卡）+ 六项覆盖度。

    `changed` 传"这一版相对上一版动了哪些槽"；传 None 表示**没有上一版可比**，
    这时"变量控制"记 unknown 而不是 pass——"没查"不许写成"没问题"（同 #347 口径）。
    """
    slots_by_name = slots_by_name or {}
    cover = {n: coverage(slots_by_name.get(n) or {}) for n in (char_names or ())}
    miss = {n: [v["cn"] for v in c.values() if not v["ok"]] for n, c in cover.items()}
    gate = order_gate(prompt, figure_seg, scene_seg)
    items = []
    # ① 提示词清单：六项齐 + 顺序对
    bad = [f"{n}缺{'、'.join(v)}" for n, v in miss.items() if v]
    if not gate["ok"]:
        bad.append(gate["why"])
    items.append({"k": "prompt", "ok": not bad,
                  "why": "；".join(bad) if bad else "六项齐备且人物段在前"})
    # ② 参考图
    items.append({"k": "ref", "ok": bool(has_ref),
                  "why": "有脸锁/定妆照" if has_ref else "缺脸锁参考图——换景必变脸"})
    # ③ 变量控制
    if changed is None:
        items.append({"k": "vars", "ok": True, "st": "unknown",
                      "why": "没有上一版可比，这一项未评估（重出时必须人工确认只改一项）"})
    else:
        ch = [str(x) for x in changed]
        items.append({"k": "vars", "ok": len(ch) <= 1,
                      "why": "只改一项" if len(ch) <= 1
                      else f"同时改了 {len(ch)} 项：{'、'.join(ch)}"})
    # ④ 动作分镜
    items.append({"k": "action", "ok": bool(has_action),
                  "why": "动作可拍" if has_action else "动作缺失，模型只能自己编姿势"})
    return {"items": items, "ok": all(i["ok"] for i in items),
            "coverage": cover, "missing": miss, "order": gate}


_CARRY_MODS = ("gold", "silver", "jade", "bronze", "black", "white", "red", "cyan",
               "a", "an", "the")


def _carry_hit(term: str, text: str) -> bool:
    """识别点是否出现在画面描述里。

    整串优先（`gold pendant necklace`），整串不中就去掉颜色/冠词再比
    （`pendant necklace`），再不中拿**名词核心**（最后两个词）比。
    VL 描述只会写"戴着一条项链"，不会复述"金色"——拿整串判会把对的判成错的。
    """
    t = str(term or "").strip().lower()
    hay = str(text or "").lower()
    if not t or not hay:
        return False
    if t in hay:
        return True
    words = [w for w in t.replace(",", " ").split() if w]
    core = [w for w in words if w not in _CARRY_MODS]
    if core and " ".join(core) in hay:
        return True
    if len(core) >= 2 and " ".join(core[-2:]) in hay:
        return True
    return bool(core) and core[-1] in hay and len(core[-1]) >= 4


def post_audit(qc: dict | None, vl_text: str = "", carry_terms: tuple[str, ...] = ()) -> dict:
    """出图后四项（图 05 右卡）：把 frame_qc 的结论翻成"人能不能一眼核验"的四项。

    frame_qc 侧的现实（改这个函数前先看 frame_qc.judge）：
      · 脸 → identity / content 判据；
      · 服装 → identity 里的颜色比对（`_look_expect` 已带 top/bottom/hair color）；
      · **配饰 → 没有任何判据**（`_look_expect` 只把 accessory 塞进 layers，没人读），
        所以这里改用 VL 描述文本做"在不在场"的关键词比对；
      · 镜头比例 → size / size_occ。
    """
    qc = qc or {}
    cats = {str(x) for x in (qc.get("fail_cats") or ())}
    text = str(vl_text or "").lower()
    items = []
    items.append({"k": "face", "ok": not (cats & {"identity", "content"}),
                  "why": "脸部与定妆一致" if not (cats & {"identity", "content"})
                  else "身份/内容判据失败，先核脸型与眉眼比例"})
    colorish = bool(re.search(r"颜色|色|garment|cloth|jacket|robe|coat|costume|suit|dress", text))
    items.append({"k": "costume", "ok": not ("identity" in cats and colorish),
                  "why": "服装颜色未报差异" if not ("identity" in cats and colorish)
                  else "身份失败且描述涉及服装颜色，先核跑色"})
    if carry_terms and str(vl_text or "").strip():
        hit = [t for t in carry_terms if _carry_hit(t, vl_text)]
        items.append({"k": "accessory", "ok": bool(hit),
                      "why": f"画面描述里命中识别点：{'、'.join(hit[:2])}" if hit
                      else "画面描述里没有固定识别点——配饰丢了"})
    elif carry_terms:
        # 没有画面描述文本（QC 只存了判定文案，没存 VL 原始描述）：
        # 记 unknown 而不是 fail ——「没查到」和「查到了不对」必须分开（同 #347 口径）。
        items.append({"k": "accessory", "ok": True, "st": "unknown",
                      "why": f"缺画面描述文本，这项未取证；应在场：{'、'.join(carry_terms[:2])}"})
    else:
        items.append({"k": "accessory", "ok": True, "st": "skip",
                      "why": "本角色没有配饰识别点，跳过"})
    items.append({"k": "framing", "ok": not (cats & {"size", "size_occ"}),
                  "why": "景别/头身比正常" if not (cats & {"size", "size_occ"})
                  else "景别或头身比不符，先核镜头比例"})
    return {"items": items, "ok": all(i["ok"] for i in items),
            "fail_cats": sorted(cats)}


def vl_text_of(*qs) -> str:
    """把 frame_qc 的取证字典（q1..q7）摊平成一段可搜文本。"""
    buf: list[str] = []

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
        elif v is not None:
            buf.append(str(v))

    for q in qs:
        walk(q)
    return " ".join(buf)


def report_line(rep: dict) -> str:
    """一张清单压成一行日志。"""
    bad = [f"{i['k']}:{i['why']}" for i in rep.get("items") or [] if not i["ok"]]
    return "；".join(bad) if bad else "全过"


# ════════════════════════════════════════════════════════════════════
# 七、标准四视图（图 01「标准四视图：正面·四分之三侧·侧面·背景」）
# ════════════════════════════════════════════════════════════════════
# 图里第四格写的是「背景」，看缩略图是**背面**（back view），不是"背景图"。
# 四格与程序现有产物的对应关系（这一栏是"核对"而不是"新增出图"）：
#   · 正面   ← `_view_index.json` 的 `front` 立绘
#   · 侧面   ← `side` 立绘（90°）
#   · 背面   ← `back` 立绘（180°）
#   · 3/4 侧 ← **不合成立绘**：2026-12-28 用户拍板"斜角彻底不合成"（Qwen-Edit 逐帧
#     转视角必留半透明叠影），改由六帧表里的**斜角实拍帧**承担。所以这一格不是"缺"，
#     而是"另一条腿出"——但它必须真的存在（项目里得先有足够的 3/4 侧镜头）。
FOUR_VIEW: tuple[dict, ...] = (
    {"k": "front", "cn": "正面", "en": "front view", "src": "view", "view_key": "front"},
    {"k": "three_quarter", "cn": "四分之三侧", "en": "front three-quarter view",
     "src": "shot", "view_key": "",
     "note": "斜角立绘不合成（2026-12-28 口径），由成片里的斜角实拍帧承担"},
    {"k": "side", "cn": "侧面", "en": "side profile", "src": "view", "view_key": "side"},
    {"k": "back", "cn": "背面", "en": "back view", "src": "view", "view_key": "back"},
)


def four_view_audit(views: dict, oblique_shots: int = 0) -> dict:
    """四视图核对：每格是「已有 / 由实拍承担 / 缺」。

    `views` 传角色已有立绘键（front/side/back/left）；`oblique_shots` 传六帧表
    挑到的斜角实拍帧数。**只出读数，不改出图行为**——要不要补 3/4 侧立绘是
    另一个决定（见上面口径：用户已否掉合成）。
    """
    have = set(x for x in (views or {}) if views.get(x)) if isinstance(views, dict) else set(views or ())
    cells, miss = [], []
    for v in FOUR_VIEW:
        if v["src"] == "view":
            ok = v["view_key"] in have
            st = "ready" if ok else "missing"
        else:
            ok = int(oblique_shots or 0) > 0
            st = "covered_by_shot" if ok else "missing"
            if not ok:
                st = "missing"
        if not ok:
            miss.append(v["cn"])
        cells.append({"k": v["k"], "cn": v["cn"], "en": v["en"], "st": st,
                      "note": v.get("note", "")})
    return {"cells": cells, "ok": not miss, "missing": miss,
            "why": ("四视图齐备" if not miss
                    else f"缺 {'、'.join(miss)}（3/4 侧由斜角实拍帧承担，不合成立绘）")}
