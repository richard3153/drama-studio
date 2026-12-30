"""颜值层（#307）：让角色往「美 / 帅」上靠，而不是往「脏 / 暗 / 糙」上靠。

## 为什么需要这一层

写实玄幻冒烟（P14，31 镜）出片后用户的原话是「人物太阴暗了，会降低观看群众对该剧的
期待」。查下来不是某一句提示词写错，而是**三层机制叠在一起，把「好看」系统性地屏蔽掉了**：

1. `style_presets.ANTI_OVER_RENDER_NEG`（photo 族，`cinematic_film` / `photoreal` 都在这族）
   的负向里有 `beauty filter / instagram filter / flawless doll face / poreless glass skin /
   airbrushed / dead glassy eyes`。这几条本意是防「塑料感」，但在写实族里等于**明文禁止
   「好看的脸」**：皮肤不能通透、眼睛不能有神、五官不能精致，模型只能往「毛孔粗大 + 斑 +
   暗沉 + 死眼」走。
2. `IMPERFECTION["photo"]` / `IMPERFECTION_SAFE["photo"]` 的正向写死
   `subtle pores and fine blemishes / slight uneven makeup`（细斑 + 妆不匀）——同一个角色
   31 镜，每镜都在脸上重新撒一遍瑕疵。
3. `PHYSICAL_LIGHT["photo"]` 写死 `no studio rim light`，而「人物好看」在摄影上最依赖的
   恰恰是**轮廓光 + 眼神光**；再叠加角色槽位里的 `tattered / grimy` 和夜雨冷蓝场景，
   人物就被压成灰的了。

所以修法不是加一句 `beautiful`（底模对孤立赞美词几乎没反应，还容易抬高饱和度变塑料），
而是给出一档可切换的**颜值层**，让它同时决定四件事：
正向美型词块 / 皮肤光泽 / 主光是否给亮面与眼神光 / 负向里是否保留那些「反美」词。

## 三档

| 档 | 名字 | 适用 | 效果 |
|---|---|---|---|
| `glow` | 仙气美型 | 玄幻仙侠、古偶、甜宠、漫剧大女主 | 通透皮肤 + 眼神光 + 发丝光泽 + 抬暗部，人物一眼好看 |
| `fresh` | 清透自然 | 都市现实、职场、校园（默认） | 干净的皮肤与眼神，不脏不油，但保留真实质感 |
| `raw` | 粗粝写实 | 犯罪、战争、纪录片、废土 | 保持 #306 之前的行为（毛孔 + 斑 + 无轮廓光） |

项目字段 `projects.beauty_level`：空 = 按题材自动（`genre` 优先，其次风格族），
显式写 `glow/fresh/raw` 则以项目为准。
"""
from __future__ import annotations

LEVELS = ("glow", "fresh", "raw")

LABELS = {"glow": "仙气美型", "fresh": "清透自然", "raw": "粗粝写实"}

HINTS = {
    "glow": "通透皮肤 + 眼神光 + 发丝光泽 + 抬暗部。玄幻仙侠 / 古偶 / 甜宠默认；人物一眼好看，"
            "代价是杂质与粗粝感变少",
    "fresh": "干净皮肤与明亮眼神，保留真实质感。都市现实 / 职场默认；不脏不油，但不会「仙」",
    "raw": "毛孔 + 细斑 + 无轮廓光（#306 之前的原始行为）。犯罪 / 战争 / 纪录片 / 废土适用",
}

# ---------- 题材 → 默认档 ----------
GLOW_GENRES = {
    "xuanhuan_xianxia", "dushi_xuanhuan", "zongcai", "danvzhu", "gongdou",
    "mengbao", "qihuan_naodong", "chongsheng_fuchou",
}
RAW_GENRES = {"xuanyi", "nandai", "wasteland", "zhandou"}

GLOW_STYLES = {"xianxia", "gongbi", "guoman", "fantasy_art", "korean_webtoon"}
RAW_STYLES = {"documentary", "film_noir", "wasteland", "hk_retro", "charcoal"}


def level_for(style_preset: str = "", genre: str = "", explicit: str = "") -> str:
    """解析颜值档：显式 > 题材 > 风格族 > fresh。"""
    e = (explicit or "").strip().lower()
    if e in LEVELS:
        return e
    g = (genre or "").strip()
    if g in GLOW_GENRES:
        return "glow"
    if g in RAW_GENRES:
        return "raw"
    s = (style_preset or "").strip()
    if s in GLOW_STYLES:
        return "glow"
    if s in RAW_STYLES:
        return "raw"
    return "fresh"


def level_of_project(project) -> str:
    """从项目对象解析（api / 服务层通用入口）。"""
    if project is None:
        return "fresh"
    return level_for(getattr(project, "style_preset", "") or "",
                     getattr(project, "genre", "") or "",
                     getattr(project, "beauty_level", "") or "")


# ---------- 正向：人物美型词块 ----------
def _gender(slots: dict) -> str:
    """male / female / ""（非人形角色返回 ""，不套人形美型词）。"""
    import re
    s = " ".join(str((slots or {}).get(k) or "") for k in
                 ("identity", "face", "appearance")).lower()
    if re.search(r"\b(female|woman|girl|lady|she)\b", s):
        return "female"
    if re.search(r"\b(male|man|boy|he)\b", s):
        return "male"
    return ""


# 长版（角色设计板 / 定妆照：词预算宽松，直接决定「这张脸好不好看」）
FULL = {
    ("glow", "female"): ("beautiful woman, delicate refined facial features, luminous "
                         "translucent skin, bright expressive eyes with clear catchlight, "
                         "glossy healthy long hair, graceful elegant presence"),
    ("glow", "male"): ("handsome man, refined masculine facial features, clear luminous "
                       "skin, sharp bright eyes with catchlight, healthy glossy hair, "
                       "upright confident presence"),
    ("glow", ""): ("refined elegant features, luminous clean surface, bright clear highlights, "
                   "graceful presence"),
    ("fresh", "female"): ("beautiful woman, clear healthy complexion, bright eyes with "
                          "catchlight, neat well-groomed hair, calm confident presence"),
    ("fresh", "male"): ("handsome man, clear healthy complexion, bright eyes with "
                        "catchlight, neat well-groomed hair, calm confident presence"),
    ("fresh", ""): ("clean elegant lines, clear surface, neat detail, calm presence"),
}

# 短版（分镜首帧：77 token 一块，只留最划算的 5-6 词）
SHORT = {
    ("glow", "female"): "beautiful, delicate features, luminous skin, catchlight in eyes",
    ("glow", "male"): "handsome, sharp refined features, luminous skin, catchlight in eyes",
    ("glow", ""): "refined elegant form, luminous detail, clear highlights",
    ("fresh", "female"): "beautiful, clear skin, bright eyes",
    ("fresh", "male"): "handsome, clear skin, bright eyes",
    ("fresh", ""): "clear elegant form, clean detail",
}

# 【P44·2026-12-29】"普通脸"角色不许套颜值短词。
# 现场：项目 44 的陆小满，资产板是「圆方脸 + 粗直眉 + 脸颊泥点 + 麦色皮肤 + 小个子杂役」，
# 首帧却是「细眉、脸更小更白、米白上衣」的通用帅哥——用户当场指出「资产和分镜不是同一个人」。
# 查提示词：外形锚词已经把 `round face, simple features, dirt smudges` 写进去了，
# 但同一条提示词后面还跟着 `handsome, sharp refined features, luminous skin, catchlight in eyes`
# （颜值档 short 块），两句直接对冲，后一句在尾巴上、权重更高，模型按"美型"重画了五官。
# 判据只看槽位里有没有写"普通/粗糙/晒黑"这类设定词：命中就不给美型词，改给中性描述。
_PLAIN_KW = ("simple features", "plain features", "ordinary face", "unremarkable",
             "homely", "round face", "square face", "broad face", "round cheeks",
             "dirt smudge", "weathered", "rough skin", "sun-tanned", "tanned",
             "freckles", "scar", "pockmark")

# 【#411·2026-12-30】"plain honest expression" 从这条里删掉了。
# 现场：P45 ep1 s2 要的是「眉头骤紧，眼睛睁大，嘴唇微张」，出图却是一张平静闭唇的脸。
# 查提示词：外形锚词已经给了表情要求，但尾巴上这条 `plain honest expression`
# 把脸先钉成"老实平静"，模型按最后这句画——和 #P44 的"handsome 对冲外形锚"是同一类事故。
# 表情只能由镜头动作提供，基线档不许盖章任何情绪。
PLAIN_SHORT = "clear readable facial features, matte natural skin"


# 【P45·2026-12-29】非人形角色（水鬼/妖/灵体/兽）不许吃人形美型词与肤色词。
# 现场：项目 45 ep1 s1 的水鬼提示词是 `refined elegant form, luminous detail,
# light warm skin tone`——「暖白肤色」把一团海灵画成了有皮肤的活人。
_NONHUMAN_KW = ("non-human", "nonhuman", "spirit", "ghost", "monster", "beast",
                "demon", "undead", "skeleton", "puppet", "elemental", "apparition",
                "妖", "鬼", "灵体", "兽", "妖灵", "魂魄")
NONHUMAN_SHORT = "clear readable silhouette, consistent surface detail"


def is_nonhuman(slots: dict) -> bool:
    """设定是不是非人形（只读 identity / etype / appearance，避免误伤正常人）。"""
    slots = slots or {}
    blob = " ".join(str(slots.get(k) or "") for k in
                    ("identity", "etype", "kind", "appearance")).lower()
    return any(k in blob for k in _NONHUMAN_KW)


def is_plain(slots: dict) -> bool:
    """角色设定是否是"普通长相/不修边幅"——这类角色不能叠美型词。"""
    slots = slots or {}
    blob = " ".join(str(slots.get(k) or "") for k in
                    ("face", "appearance", "face_visual", "identity")).lower()
    return any(k in blob for k in _PLAIN_KW)


# 光：颜值层要的是"亮面 + 眼神光 + 轮廓光"，不是"暗部塑形"
LIGHT_FULL = {
    "glow": ("bright soft key light on the face, clean luminous skin highlights, "
             "catchlight in both eyes, gentle rim light on hair and shoulders, "
             "lifted shadow detail"),
    "fresh": ("soft key light on the face, natural skin highlights, catchlight in the eyes, "
              "gentle fill, clean shadow edges"),
}
LIGHT_SHORT = {
    "glow": "soft bright key light, catchlight in eyes, hair rim light",
    "fresh": "soft key light, catchlight in eyes",
}

# 负向里必须摘掉的「反美」词（这些词在写实族里等于禁止好看）
NEG_STRIP = {
    "glow": ("beauty filter, instagram filter, flawless doll face, poreless glass skin, "
             "airbrushed, dead glassy eyes, "),
    "fresh": ("beauty filter, instagram filter, "),
    "raw": "",
}

# 质感尾巴里的瑕疵词（glow 版把"细斑"换成"细毛孔 + 通透"，仍有毛孔防塑料）
_BLEMISH = "subtle pores and fine blemishes"
_GLOW_SKIN = "fine pores and healthy luminous skin"
_SAFE_SKIN = "visible pores"


def subject_tokens(level: str, slots: dict, short: bool = False) -> str:
    """人物美型词块。raw 档返回空串（保持旧行为）。

    【P44】设定是"普通脸/糙脸"的角色，任何档位都不给美型词：
    `handsome, sharp refined features` 会把资产板上的方脸粗眉重画成通用帅哥。
    """
    if level not in ("glow", "fresh"):
        return ""
    # 非人形优先：妖/鬼/灵体连"普通人的脸"都没有，给中性轮廓词
    if is_nonhuman(slots):
        return NONHUMAN_SHORT
    if is_plain(slots):
        return PLAIN_SHORT
    key = (level, _gender(slots))
    src = SHORT if short else FULL
    return src.get(key) or src.get((level, ""), "")


def light_tokens(level: str, short: bool = False) -> str:
    if level not in LIGHT_FULL:
        return ""
    return (LIGHT_SHORT if short else LIGHT_FULL).get(level, "")


def style_extra(level: str) -> str:
    """风格短锁补词（只给 glow 档，避免每条都变「仙光」）。"""
    return "soft beauty glow, clean highlights" if level == "glow" else ""


# ---------- 负向 / 质感尾巴改写 ----------
def neg_clean(level: str, text: str) -> str:
    """把负向里与颜值档冲突的词摘掉（numpy 无关，纯字符串）。"""
    strip = NEG_STRIP.get(level, "")
    if not strip or not text:
        return text
    out = text
    for w in [x.strip() for x in strip.split(",") if x.strip()]:
        out = re_sub_word(out, w)
    return _tidy(out)


def re_sub_word(text: str, word: str) -> str:
    """删除一个短语（允许前后多余的逗号/空格），大小写不敏感。"""
    import re
    pat = r"\s*,?\s*" + re.escape(word).replace(r"\ ", r"\s+") + r"\s*,?"
    return re.sub(pat, ", ", text, flags=re.I)


def _tidy(text: str) -> str:
    import re
    t = re.sub(r"\s*,\s*", ", ", text or "")
    t = re.sub(r"(?:,\s*){2,}", ", ", t)
    return t.strip(" ,")


def quality_fix(level: str, text: str, human: bool = True) -> str:
    """画质尾巴替换：glow/fresh 去掉「细斑」「妆不匀」这类减分项，保留毛孔防塑料。"""
    if level == "raw" or not text:
        return text
    out = text.replace(_BLEMISH, _GLOW_SKIN)
    if level == "glow":
        out = out.replace(_SAFE_SKIN, "fine pores and luminous skin")
        out = out.replace("slight uneven makeup", "even clean makeup")
        out = out.replace("a few stray hairs out of place", "neat glossy hair")
        out = out.replace("a few stray hairs", "neat glossy hair")
        out = out.replace("no studio rim light", "soft rim light on hair and shoulders")
        out = out.replace("faint nasolabial and under-eye detail, ", "")
        out = out.replace("slightly asymmetric facial features, ", "")
    return _tidy(out)


# ---------- 服装：把「脏 / 破」软化（只对 glow，且只在词面上动，不改形制） ----------
_SOFTEN = {
    "tattered": "simple",
    "ragged": "plain",
    "ripped": "plain",
    "torn": "plain",
    "threadbare": "plain",
    "shabby": "plain",
    "grimy": "",
    "filthy": "",
    "dirty": "",
    "soiled": "",
    "stained": "",
    "muddy": "",
    "sweat-soaked": "",
    "sweat soaked": "",
}


def soften(text: str) -> str:
    """把服装/外观槽位里的「脏破」词换掉——形制、颜色、材质一个字不动。

    为什么不是删掉整句：跨镜身份一致性靠的就是「灰色粗布衫 + 黑裤 + 草鞋」这一串，
    删了服装词比不美更糟（#306 已经证明过：没有服装词，一集换四套衣服）。
    """
    if not text:
        return text
    out = str(text)
    for a, b in _SOFTEN.items():
        import re
        out = re.sub(r"\b" + re.escape(a) + r"\b", b, out, flags=re.I)
    return _tidy(out)


# ---------- 体型：把「壮 / 糙」的体貌词换成「匀称 / 秀挺」（glow 档） ----------
# 起因：沈离的 appearance 槽位是 `172cm, athletic build, tall stature`。
# 身高是对的（不能改设定），但 "athletic build / tall stature" 叠在写实底模上，
# 出来的是一张骨架偏宽、下颌偏方的「硬朗脸」——和设定卡里那种清瘦通透完全反着走。
# 所以只动形容词、不动数值：172cm 保留，athletic → slender graceful。
_BODY_GLOW = {
    "athletic build": "slender graceful figure",
    "athletic physique": "slender graceful figure",
    "athletic": "slender",
    "muscular": "toned",
    "brawny": "lithe",
    "burly": "graceful",
    "stocky": "compact neat",
    "heavyset": "soft full figure",
    "broad-shouldered": "balanced shoulders",
    "broad shoulders": "balanced shoulders",
    "square-jawed": "clean jawline",
    "rugged": "refined",
    "wiry": "lithe",
    "gaunt": "delicate",
    "haggard": "composed",
    "weathered": "clear-skinned",
    "tall stature": "tall slender silhouette",
}


def body_soften(text: str) -> str:
    """glow 档专用：只改体貌形容词，数值（身高/体重/年龄）一个不动。"""
    if not text:
        return text
    import re
    out = str(text)
    for a, b in _BODY_GLOW.items():
        out = re.sub(r"\b" + re.escape(a) + r"\b", b, out, flags=re.I)
    return _tidy(out)


# ---------- 前端 / 接口用 ----------
def catalog() -> dict:
    return {"levels": [{"v": k, "label": LABELS[k], "hint": HINTS[k]} for k in LEVELS],
            "auto": "空 = 按题材自动（玄幻仙侠→仙气美型 / 犯罪战争→粗粝写实 / 其余→清透自然）"}