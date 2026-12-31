"""角色圣经（Character Bible）—— 把 `characters.prompt_json` 的散槽位规范化成
**可独立校验的六层锚点**，并生成"参考图直灌"用的强身份句。

【为什么要有这一层（2026-12-13）】
用户第 N 次投诉"分镜里的人和角色资产图不像"。当时的做法是运行时从槽位里
拼一句 `the same 28-year-old chinese woman as image_1, same face and same hair`，
再接三段五官/发型/服装——这是**文字复述**，模型收到的是形容词，不是身份。

行业里做得好的项目（Moyin Creator 的「角色圣经 + 6 层身份锚点」、ArcReel 的
「角色设计图先行、每张分镜都以它为基准」）都指向同一件事：一致性要拆成
**一层一层的可核对项**，每层都能单独被判"对/不对"，而不是一句笼统的"像不像"。

六层（对齐 Moyin 的分法，按我们能拿到的槽位落地）：
    ① face   脸型/五官        slots.face + face_visual
    ② hair   发型/发色        slots.hair
    ③ top    上衣             slots.clothing 第 1 段
    ④ bottom 下装             slots.clothing 第 2 段
    ⑤ shoe   鞋               slots.clothing 第 3 段
    ⑥ extra  配饰/色板/身形   slots.accessories / palette / appearance

本模块不依赖 fastapi/sqlalchemy，任何层都能安全 import（shot_service 与
frame_qc 都要用，避免循环依赖）。
"""
from __future__ import annotations

import re

# 六层的展示名（质检文案与 UI 用中文）
LAYER_CN = {"face": "脸型五官", "hair": "发型发色", "top": "上衣",
            "bottom": "下装", "shoe": "鞋", "extra": "配饰色板身形"}

_SHOE_WORDS = ("sneaker", "boot", "shoe", "heel", "sandal", "loafer", "slipper",
               "鞋", "靴")
# 【#338】下装词必须"强"，不能收裸 short：`short robe`（短袍）是上装，
# 收了裸 short 之后 P18 小满的资产串
# `coarse grey hemp short robe with rope belt, patched sleeves, faded blue cloth
#  trousers, straw sandals` 会被拆成 top=patched sleeves / bottom=短袍，
# **真正的蓝裤被整段丢弃**；QC 于是拿"灰短袍"当她的下装去对，看到画面是蓝裤
# 就判"人物与角色资产不一致"，s1 连判两轮 fail（图其实是对的）。
_BOTTOM_WORDS = ("legging", "jean", "pant", "trouser", "skirt", "shorts", "slack",
                 "裤", "裙")
_TOP_WORDS = ("sweater", "hoodie", "shirt", "blazer", "suit", "jacket", "coat",
              "dress", "tee", "t-shirt", "uniform", "vest", "trench", "cardigan",
              "robe", "gown", "tunic", "汉服", "袍",
              "毛衣", "卫衣", "衬衫", "西装", "外套", "大衣", "连衣裙", "T恤", "制服",
              "马甲", "风衣", "针织")


def _seg_clothing(clothing: str) -> dict:
    """把 `clothing` 串拆成 上衣 / 下装 / 鞋 三槽。

    资产槽位的书写惯例是 `black oversized sweater - high-waisted grey leggings -
    white sneakers`（` - ` 分隔），也见过 `/`、`,`、`·`。没有明确分隔时按关键词归类，
    归不进去的一律算上衣（上衣永远存在）。
    """
    raw = str(clothing or "").strip()
    if not raw:
        return {"top": "", "bottom": "", "shoe": ""}
    segs = [s.strip() for s in re.split(r"\s+-\s+|\s*/\s*|\s*·\s*|；|;", raw) if s.strip()]
    if len(segs) < 2:
        segs = [s.strip() for s in raw.split(",") if s.strip()] or [raw]
    out = {"top": "", "bottom": "", "shoe": ""}
    for s in segs:
        low = s.lower()
        if any(w in low or w in s for w in _SHOE_WORDS):
            out["shoe"] = out["shoe"] or s
        elif any(w in low or w in s for w in _BOTTOM_WORDS):
            # 【#338】下装槽被"归不进去"的段落（袍/围裙）占过时，真正的裤子要能顶掉它：
            # 资产串里常是"短袍在前、裤子在后"，先到先得不合理。
            out["bottom"] = s
        elif any(w in low or w in s for w in _TOP_WORDS):
            out["top"] = out["top"] or s
        else:
            # 归不进去：上衣还空着就补上衣，否则当下装
            key = "top" if not out["top"] else ("bottom" if not out["bottom"] else "shoe")
            out[key] = out[key] or s
    if not out["top"] and segs:
        out["top"] = segs[0]
    return out


def _split_cn(s: str, n: int) -> str:
    """取前 n 个逗号分段（槽位里常写成 "a, b, c"，全要塞进提示词会顶掉别的词）。"""
    parts = [x.strip() for x in str(s or "").split(",") if x.strip()]
    return ", ".join(parts[:n])


def _s(v: str, n: int = 0) -> str:
    """【#419】单段槽位的干净取值（n>0 时同样只取前 n 个逗号分段）。"""
    return _split_cn(v, n) if n else str(v or "").strip()


def _age_clause(age: str, gender: str, build: str) -> str:
    """年龄/体态锚（#248）：**多人合成本身不认年龄**，第二个人只吃到脸图 + 外观词，
    模型默认按二三十岁画。老陈设定 50 岁，s21/s22 里被画成小伙子就是这个原因。
    这里把"多大年纪 + 该有的岁月痕迹"写成确定性英文句，进提示词前段并进负面。
    """
    try:
        a = int(age)
    except Exception:
        a = 0
    bits = []
    if a:
        bits.append(f"{a}-year-old")
    if gender:
        bits.append(gender)
    if a >= 60:
        bits.append("elderly, deeply lined face, sagging skin, white or grey hair")
    elif a >= 45:
        bits.append("middle-aged, mature weathered face, visible nasolabial folds and "
                    "forehead lines, slightly sagging jawline")
    elif a >= 30:
        bits.append("adult, mature face, faint age lines at the eyes")
    if build:
        bits.append(build)
    return ", ".join([b for b in bits if b])


# 年龄锚的负面：>=40 岁的角色禁止被画年轻
def age_neg(bible: dict) -> str:
    m = re.search(r"\b(\d{1,2})-year-old\b", str((bible or {}).get("who") or ""))
    if not m:
        return ""
    try:
        a = int(m.group(1))
    except Exception:
        return ""
    if a >= 60:
        return "young face, youthful skin, smooth skin, teenage, twenty-year-old"
    if a >= 45:
        return ("young man, young face, youthful skin, teenager, college student, "
                "smooth wrinkle-free face")
    if a >= 35:
        return "teenager, high school student, child"
    return ""


# ── 圣经负面：正面每层写了什么，就挡掉"另一套画法" ───────────────────────────
# 【P44·2026-12-29 用户现场】资产板是麦色皮肤 + 两颊泥点的杂役，返修后的首帧仍然
# 白净、圆眼、深色布鞋。查下来正向其实写了两遍 "sun-tanned skin"，没用——底模先验
# 就是"磨皮干净的 3D 少年"，而负面里既没有肤色、也没有布鞋/绸缎这类替代路径，
# 等于放任模型走先验。这里按六层各写一条对立形，与 `bible_prompt` 的分层正面一一对应。
_SKIN_TAN_WORDS = ("tanned", "sun-tanned", "bronze", "olive", "weathered", "dusky",
                   "dark skin", "tan skin")


def _garment_colors(text: str) -> list[str]:
    """从服装描述里挑出颜色词（只挑原文写到的，不编造）。"""
    low = str(text or "").lower()
    hits = []
    for w in ("brown", "earth tone", "ochre", "khaki", "dark grey", "dark gray",
              "black", "navy", "deep blue", "dark green", "maroon", "crimson",
              "white", "cream", "ivory", "beige", "grey", "gray", "red", "green",
              "blue", "yellow", "purple"):
        if w in low:
            hits.append(w)
    return hits


# ── 服装**颜色**：从"色名"升级为"染过的色" ─────────────────────────────────
# 【P44·2026-12-29 第四轮 用户现场】s1 上衣出成米白，设定是 brown coarse-hemp（棕麻）。
# 四档措辞探针（同 seed、同工作流，只改文本，图见 docs/screenshots/p44/23_color_probe.png）：
#   A 原样 "brown coarse-hemp tunic"                → 米白/浅灰（错）
#   B 全换成 "chestnut-brown dyed …" + 长锚句        → 棕，但人被画小了（词太长）
#   C 提示词最前面加 "costume colour locked: …"      → 仍米白（前置句被稀释）
#   D "brown dyed coarse-hemp tunic"（只加 dyed）    → 略深，仍偏米黄
#   E "chestnut-brown coarse-hemp tunic"（只换色名）  → 仍米白
#   G 服装段内加一句 "the tunic is dyed deep earthy brown all over" → **棕麻到位、尺寸不变**
# 结论：Qwen 把 hemp/coarse 当"原色粗麻"（=米白/浅灰）先验，只有**明确的染色动词**
# 才能覆盖它；只换色名或只加 dyed 都不够。所以服装段统一过一遍这里的两个函数。
_COLOR_TO_DYE = {
    "brown": "chestnut-brown", "dark brown": "dark chestnut-brown",
    "grey": "slate grey", "gray": "slate grey", "dark grey": "charcoal grey",
    "dark gray": "charcoal grey", "black": "ink-black", "blue": "indigo",
    "deep blue": "indigo", "navy": "navy blue", "green": "moss green",
    "dark green": "pine green", "red": "cinnabar red", "crimson": "crimson",
    "maroon": "maroon", "yellow": "ochre", "khaki": "olive khaki",
    "ochre": "ochre", "purple": "plum", "beige": "oatmeal",
}
# 白系不算"染色"（白麻衣本来就该是白的），不追加染色句也不改色名
_WHITE_FAMILY = ("white", "cream", "ivory", "beige")


def dye_name(color: str) -> str:
    return _COLOR_TO_DYE.get(str(color or "").strip().lower(), "")


def upgrade_colors(text: str, *, dye: bool = False) -> str:
    """把服装描述里的笼统色名换成具体染料色名（brown → chestnut-brown）。

    `dye=True` 时给第一个色名加 `dyed`（只给上衣用，下装/鞋不需要）。
    已经带染料色名的（"chestnut-brown"）不会被二次替换。
    """
    t = str(text or "")
    if not t:
        return ""
    # 先把已有的染料色名占位，避免 "chestnut-brown" → "chestnut-chestnut-brown"
    holds: dict[str, str] = {}
    for i, v in enumerate(sorted(set(_COLOR_TO_DYE.values()), key=len, reverse=True)):
        if v and v.lower() in t.lower():
            key = f"\x00{i}\x00"
            holds[key] = v
            t = re.sub(re.escape(v), key, t, flags=re.I)
    for k, v in sorted(_COLOR_TO_DYE.items(), key=lambda kv: -len(kv[0])):
        if k in _WHITE_FAMILY:
            continue
        pat = rf"(?<![\w-]){re.escape(k)}(?![\w-])"
        if not re.search(pat, t, flags=re.I):
            continue
        t = re.sub(pat, v, t, flags=re.I)
        if dye:
            t = re.sub(rf"(?<![\w-]){re.escape(v)}(?![\w-])", f"{v} dyed", t,
                       count=1, flags=re.I)
            dye = False
    for k, v in holds.items():
        t = t.replace(k, v)
    return t


def dye_clause(text: str, *, noun: str = "garment") -> str:
    """"整件都是染的"陈述句——这句才是把米白拉回棕麻的那一句。

    只在原文写了非白系颜色时生成，白/米白/象牙色衣装返回空串。
    褐色沿用探针 G 里**逐字验证过**的那句 "dyed deep earthy brown all over"；
    其他色按染料色名生成。
    """
    cols = [c for c in _garment_colors(text) if c not in _WHITE_FAMILY]
    if not cols:
        return ""
    base = cols[0]
    if base.startswith("brown"):
        return f"the {noun} is dyed deep earthy brown all over"
    name = dye_name(base) or base
    return f"the {noun} is dyed deep {name} all over"


def bible_neg(bible: dict) -> str:
    """六层反向词（肤色 / 鞋 / 面料 / 束发 / 年龄体态）。空值不编造。"""
    if not bible:
        return ""
    out: list[str] = []
    face = str(bible.get("face") or "").lower()
    # 【#419】皮肤是独立槽位后，"肤"要从 skin + face_detail 一起判：
    # 否则「珍珠冷白」写在 skin 里、face 只写"细长桃花眼"，肤色负面一条都不生效。
    _face_all = " ".join(str(bible.get(k) or "") for k in ("face", "skin", "face_detail")).lower()
    hair = str(bible.get("hair") or "").lower()
    top = str(bible.get("top") or "").lower()
    shoe = str(bible.get("shoe") or "").lower()
    if any(k in _face_all for k in _SKIN_TAN_WORDS):
        out.append("pale porcelain skin, fair white skin, translucent glowing skin, "
                   "airbrushed flawless face, beauty filter")
    # 【P44·2026-12-29 第三轮】脸型/眉型也会被"美型先验"顶掉：资产板是方宽脸 + 平直粗眉，
    # 首帧出的是**尖下巴 + 上扬怒眉**（同一套行头，但一眼是另一个人）。这两句是负向，
    # 成本为零，且只在槽位真的写了方脸/平眉时生效。
    if any(k in _face_all for k in ("square", "round face", "square rounded", "wide jaw")):
        out.append("sharp pointed chin, narrow triangular face, long thin face, "
                   "V-shaped jawline")
    if any(k in _face_all for k in ("straight eyebrow", "straight thick eyebrow",
                                    "flat eyebrow", "平眉", "平缓长眉")):
        out.append("slanted angry eyebrows, arched thin eyebrows, raised one eyebrow")
    if "sandal" in shoe:
        out.append("closed leather shoes, cloth slippers, modern sneakers, tall boots")
    if any(k in top for k in ("hemp", "coarse", "patch", "worn", "linen", "cotton")):
        out.append("silk brocade robe, glossy satin, shiny synthetic fabric, "
                   "plastic costume")
    # 【P44·2026-12-29 第四轮】服装**颜色**也会漂：设定是"brown coarse-hemp tunic"（粗麻褐衫），
    # 首帧出来是**米白上衣**——形状、领型、裤、鞋都对，只有颜色不对。颜色词那几句在正向里
    # 被后面的画风/光效词稀释掉了，这里按"原文真的写了非白色系"补反向，零成本。
    _tops = _garment_colors(top)
    _dark = [c for c in _tops if c not in ("white", "cream", "ivory", "beige")]
    if _dark:
        # 探针 G 的配套负面：Qwen 把 hemp/coarse 画成"原色未染麻布"，得把这条路堵掉；
        # white undershirt 是同一张图里"外层深、里衬雪白"的来源。
        out.append("white robe, cream-white tunic, ivory garment, off-white clothes, "
                   "pale beige outfit, light grey robe, bleached linen shirt, "
                   "undyed natural linen, unbleached hemp colour, raw beige cotton, "
                   "white undershirt")
    if any(k in hair for k in ("bun", "topknot", "tied", "updo")):
        out.append("loose hair hanging over the eyes, shaggy unkempt hair")
    # 年轻角色反向：挡住"儿童比例"这条最常见的漂移路径（P44 陆小满十九岁被画成小孩）
    who = str(bible.get("who") or "").lower()
    m = re.search(r"\b(\d{1,2})-year-old\b", who)
    young = bool(m and 14 <= int(m.group(1)) < 30) or "young adult" in who
    if young:
        out.append("child proportions, oversized head, toddler body, little kid, "
                   "schoolboy")
    return ", ".join(out)


def bible_of(slots) -> dict:
    """槽位字典 → 六层圣经。槽位缺项就留空，绝不编造。"""
    if not isinstance(slots, dict):
        slots = {}
    clo = _seg_clothing(str(slots.get("clothing") or ""))
    # 【B1】有服装拆解卡时，六层里的 top/bottom/shoe 三层的**取值**改用卡面部件：
    # 卡面是拆解阶段逐项确认过的（领型/袖型/鞋各自独立成项），比从一句 clothing 里
    # 用关键词切出来的更靠得住；`clothing` 仍然保留作兜底与人工可读描述。
    card = slots.get("costume_card") if isinstance(slots.get("costume_card"), dict) else None
    if card:
        try:
            from .costume_card import card_ok, clause_of  # noqa: F401
            if card_ok(card):
                _top = ", ".join(x for x in (
                    str(card.get("形制") or ""), str(card.get("领型") or ""),
                    str(card.get("袖型") or ""), str(card.get("材质") or "")) if x)
                _col = "、".join(x for x in (str(card.get("主色") or ""),
                                            str(card.get("辅色") or ""),
                                            str(card.get("纹样") or "")) if x)
                if _col:
                    _top = f"{_top}（{_col}）" if _top else _col
                _bot = str(card.get("下装") or "")
                _shoe = str(card.get("鞋") or "")
                if _top:
                    clo["top"] = _top
                if _bot:
                    clo["bottom"] = _bot
                if _shoe:
                    clo["shoe"] = _shoe
        except Exception:
            pass
    ident = str(slots.get("identity") or "")
    low = ident.lower()
    gender = "woman" if re.search(r"\b(female|woman|girl|lady)\b", low) or "女" in ident \
        else ("man" if re.search(r"\b(male|man|boy)\b", low) or "男" in ident else "")
    age = ""
    m = re.search(r"\b(\d{1,2})\b", ident)
    if m:
        age = m.group(1)
    # 【P44·2026-12-29】identity 常常只写文字年龄（"male, young adult, outer disciple
    # servant"），没有数字。旧代码只认数字，`who` 就退化成 "chinese man"，
    # 年龄锚整段消失 —— 十九岁的杂役被画成十二三岁的小孩，`bible_neg` 里的
    # "儿童比例"负面也因此从不生效。文字年龄也要进 `who`。
    _agew = ""
    if not age:
        for _k, _en in (("young adult", "young adult"), ("teen", "teenage"),
                        ("middle-aged", "middle-aged"), ("elderly", "elderly"),
                        ("child", "child")):
            if _k in low:
                _agew = _en
                break
    return {
        "who": " ".join(x for x in (
            f"{age}-year-old" if age else _agew,
            str(slots.get("ethnicity") or "").strip().lower(),
            gender) if x),
        "age": _age_clause(age, gender, _split_cn(slots.get("appearance"), 2)),
        # 【P44·2026-12-29】`face_visual` 取 4 段：肤色常写在第 4 段
        # （"square rounded face, thick straight eyebrows, narrow brown eyes,
        # sun-tanned skin, small plain mouth"），取 3 段就把肤色丢了，
        # 于是 `bible_neg` 判不出"麦色"，白净脸的负面一条都不生效。
        "face": " ".join(x for x in (_split_cn(slots.get("face_visual"), 4),
                                     _split_cn(slots.get("face"), 3)) if x),
        "hair": _split_cn(slots.get("hair"), 3),
        "top": clo["top"],
        "bottom": clo["bottom"],
        "shoe": clo["shoe"],
        "accessory": _split_cn(slots.get("accessories"), 2),
        "palette": _split_cn(slots.get("palette"), 2),
        "build": _split_cn(slots.get("appearance"), 2),
        "expression": _split_cn(slots.get("expression"), 1),
        # 【#419】用户给的 14 张形象/服饰卡里的四段，原来圣经里一段都没有：
        #   skin        —— 珍珠冷白 / 暖瓷白 / 冷月白通透（肤质是锁脸第二锚点）
        #   face_detail —— 脸型→眉→眼→鼻→唇→下颌的六项顺序串
        #   headdress   —— 发冠/发簪（不是随身配件，位置在头上，混进 accessory 会跑位）
        #   makeup      —— 眼妆/内线/面颊光/唇妆（槽位早就有，圣经从来不读）
        "skin": _s(slots.get("skin")),
        "face_detail": _s(slots.get("face_detail")),
        "headdress": _s(slots.get("headdress")),
        "makeup": _s(slots.get("makeup")),
        "aura": _s(slots.get("aura")),
    }


def filled_layers(bible: dict) -> list[str]:
    """这本圣经里真正有内容的层（质检只判这些层，缺项不当错）。"""
    if not bible:
        return []
    return [k for k in ("face", "hair", "top", "bottom", "shoe") if bible.get(k)]


def bible_looks(bible: dict, *, wide: bool = False) -> str:
    """给 `char_looks_json` / 单人提示词用的短外观串（一行）。
    全景/远景不带五官（会把"人小"顶成大头，历史实测）。
    """
    if not bible:
        return ""
    # 【#248】年龄锚放最前：多人合成里它是唯一能压住"默认画年轻人"的一句话
    bits = [bible.get("age") or ""]
    if not wide:
        bits.append(bible.get("face") or "")
        # 【#419】六项面部顺序串（脸型→眉→眼→鼻→唇→下颌）只取前 3 段：
        # 短外观串是放进合成图/多人画面的，全塞会把服装与动作词顶掉。
        bits.append(_split_cn(bible.get("face_detail"), 3))
        bits.append(bible.get("skin") or "")
        bits.append(bible.get("hair") or "")
        bits.append(bible.get("headdress") or "")
    else:
        bits.append(bible.get("hair") or "")
    bits += [bible.get("top") or "", bible.get("bottom") or "", bible.get("shoe") or ""]
    return ", ".join([b for b in bits if b])


def bible_prompt(bible: dict, ref_label: str = "image_1", *, wide: bool = False) -> str:
    """「参考图直灌」强身份句。

    与旧版（`same face and same hair` + 三段形容词）的区别：
    ① 先钉死"身份来自参考图、不得重新设计"，再给特征当**核对项**，不是当创作依据；
    ② 分层点名（脸/发/上衣/下装/鞋），每层都对应质检的一项，改哪层能被立刻定位；
    ③ 全景不塞五官（会把远处的人顶成大头），只留发型与服装。
    """
    if not bible:
        return ""
    who = bible.get("who") or "person"
    head = (f"the exact same {who} as {ref_label}, identical person, "
            "the face and the hairstyle are copied from the reference image without any "
            "redesign: identical facial proportions, identical eye shape, identical "
            "eyebrows, identical jawline, identical hairstyle, do not restyle or "
            "re-imagine the face")
    bits = []
    if bible.get("age"):
        # 【#248】年龄与岁月痕迹必须写在参考图指令之后、五官之前：合成时不带这一句，
        # 50 岁的保安会被画成二十几岁的小伙（P11 s21/s22 实测）。
        bits.append(f"age and build: {bible['age']}, keep this age exactly, "
                    "do not rejuvenate the face")
    if not wide and bible.get("face"):
        bits.append(f"face: {bible['face']}")
    # 【#419】肤/六项面部/发冠/妆造四层：来自用户给的 14 张形象与服饰卡。
    # 顺序照卡面（脸型→眉→眼→鼻→唇→下颌，肤在前），因为这串顺序本身就是
    # "哪里不能改"的清单——旧版只有一整句 face，改没改都判不出来。
    if not wide and bible.get("skin"):
        bits.append(f"skin: {bible['skin']}")
    if not wide and bible.get("face_detail"):
        bits.append(f"facial features in fixed order (face shape, brows, eyes, nose, "
                    f"lips, jaw): {bible['face_detail']}, keep every one of them unchanged")
    if bible.get("hair"):
        bits.append(f"hair: {bible['hair']}")
    if bible.get("headdress"):
        bits.append(f"headpiece worn on the head: {bible['headdress']}")
    if not wide and bible.get("makeup"):
        bits.append(f"makeup: {bible['makeup']}")
    # 【P44·2026-12-29 第四轮】服装两层过一遍 `upgrade_colors`：
    # 笼统色名（brown）→ 染料色名（chestnut-brown），上衣再加一个 `dyed`。
    # 依据见 `_COLOR_TO_DYE` 上方那段探针记录：Qwen 对 hemp/coarse 的原色先验很强，
    # "染过的"是唯一能把它压下去的说法。
    _top = upgrade_colors(bible.get("top") or "", dye=True)
    _bot = upgrade_colors(bible.get("bottom") or "")
    for k, label, val in (("top", "top", _top), ("bottom", "bottom", _bot),
                          ("shoe", "footwear", bible.get("shoe") or "")):
        if val:
            bits.append(f"{label}: {val}")
    # 【P44·2026-12-29 第四轮】服装颜色单独钉一句：颜色词夹在"领型/袖型/材质"长句里，
    # 会被画风与光效词稀释（P44 s1 的 brown 粗麻衫出成米白上衣）。这里只列原文写到的颜色，
    # 不做否定式的"not white"——否定从句交给 `bible_neg`。
    _cols = _garment_colors(" ".join(str(bible.get(k) or "")
                                     for k in ("top", "bottom", "shoe")))
    if _cols:
        bits.append("wardrobe colors: " + ", ".join(dict.fromkeys(_cols)) +
                    ", keep these garment colors exactly")
    # 探针 G 验证过的那一句：没有它，"chestnut-brown" 也会被画成米黄。
    # 只看上衣——下装颜色（褐色裤子）会把"袍衫染色"说成裤子的颜色（裴照踩过）。
    _dye = dye_clause(str(bible.get("top") or ""), noun="tunic")
    if _dye:
        bits.append(_dye)
    if bible.get("accessory"):
        bits.append(f"accessory: {bible['accessory']}")
    if bible.get("palette"):
        bits.append(f"color palette: {bible['palette']}")
    return ", ".join([head] + bits)


def bible_expect(bible: dict) -> dict:
    """质检期望值（frame_qc 用）：每层的颜色词与服装形制。"""
    if not bible:
        return {}
    return {"hair": bible.get("hair") or "",
            "top": bible.get("top") or "",
            "bottom": bible.get("bottom") or "",
            "shoe": bible.get("shoe") or "",
            "accessory": bible.get("accessory") or "",
            "palette": bible.get("palette") or ""}


# ── 道具物理尺寸（治"一张 A5 通报画成海报大"）───────────────────────────────
# 只做三档：hand（一只手能拿）/ sheet（双手捧着的纸张）/ large（必须靠墙、靠人抬）。
# 依据是道具设定里本来就写着的物理尺寸（"roughly 10x6 cm"、"70 cm"），
# 没有写尺寸时才退回到类目先验。
_ROD_WORDS = ("baton", "棍", "棒", "stick", "rod", "umbrella", "伞", "pole", "杆",
              "pipe", "管", "sword", "刀", "knife", "枪", "rifle")
# 【#342】撑开的伞是"伞面"不是"细杆"：直径 90–110cm 的伞面在画面里本来就占到
# 人物身高的六成（P21 s1 因此被判"道具比例失真，像海报"）。收拢的伞才按杆件算。
_UMBRELLA_WORDS = ("umbrella", "伞", "parasol", "阳伞")
# 【#342】载具不是"手持道具"：电动车/摩托/自行车本来就该占人大半个身高，
# 落到 hand 档（上限 16%）会把"人站车边"判成"一手举起一辆车"。
_VEHICLE_WORDS = ("electric bicycle", "electric scooter", "e-bike", "ebike", "motorcycle",
                  "moped", "scooter", "bicycle", "bike", "电动车", "电动自行车", "摩托车",
                  "踏板车", "自行车", "三轮车")
_PANEL_WORDS = ("poster", "海报", "banner", "横幅", "board", "告示", "billboard",
                "map", "地图", "flag", "旗")
# 【#355 P22 s7 现场】穿戴类道具（背带/腰带/绳/围巾/领带…）天生"不是一只手拿的"，
# 且斜挎时会横跨半个躯干。QC 原来拿 hand_ok=no + covers 判"道具比例失真"，
# 一张完全正确的"背带压肩特写"被判 58 分死掉（连续两版复现）。
_WEARABLE_WORDS = ("strap", "belt", "sash", "scarf", "tie", "necklace", "pendant",
                   "bracelet", "watch band", "glove", "apron", "garter", "harness",
                   "背带", "腰带", "皮带", "挎带", "肩带", "绳", "索", "围巾", "领带",
                   "项链", "吊坠", "手链", "手镯", "手套", "围裙", "袖标", "臂章")


def is_wearable(text: str) -> bool:
    t = str(text or "").lower()
    return bool(t) and any(w in t for w in _WEARABLE_WORDS)
_SHEET_WORDS = ("report", "通报", "document", "文件", "letter", "信", "photo", "照片",
                "book", "册", "menu", "单页", "form", "声明", "notice")
_CATEGORY_HINT = (
    ("ticket|票|card|卡|coin|钥匙|key|phone|手机|cup|杯|pen|笔|watch|表|ring|戒指",
     "hand", 0.16),
    ("report|通报|document|文件|letter|信|photo|照片|book|册|menu|单页|form|声明",
     "sheet", 0.30),
    ("poster|海报|banner|横幅|board|告示|map|地图", "large", 0.55),
)


def _max_dim_cm(text: str) -> float:
    """从描述里抽最大物理尺寸（cm）。"10x6 cm" → 10；"70 cm" → 70；抽不到返回 0。"""
    t = str(text or "").lower()
    best = 0.0
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:x|×|\*)\s*(\d+(?:\.\d+)?)\s*cm", t):
        best = max(best, float(m.group(1)), float(m.group(2)))
    if best:
        return best
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*cm\b", t):
        best = max(best, float(m.group(1)))
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:mm|毫米)", t):
        best = max(best, float(m.group(1)) / 10.0)
    return best


def prop_size_class(text: str) -> tuple[str, float]:
    """道具描述 → (档位, 允许占人物身高的最大比例)。

    档位：`hand` 一只手能拿 / `sheet` 双手捧的纸 / `rod` 棍棒类细长物 /
    `large` 必须架着或两人抬的大板。

    返回的比例是**上限**：超过它，这一帧的"道具/人"尺度就一定错了
    （A5 通报占身高 30% 已经是双手捧到胸前的极限，占到 50% 就是海报了）。

    优先级：先看**真实尺寸**（设定里本来就写了 "roughly 10x6 cm"、"70 cm"），
    抽不到才退到类目先验——这样同一张"通报"换了尺寸描述，判定会跟着变。
    """
    t = str(text or "").lower()
    dim = _max_dim_cm(t)
    # 【#318】设定里没写尺寸时，查实物比例锚库（怀表/手机/身份证/警棍…）。
    # 以前这类道具一律落到"类目先验"的 hand 档，实际尺寸差 5 倍也判不出来。
    if not dim:
        try:
            from .real_scale import bounds_cm as _bounds_cm
            _b = _bounds_cm(t)
            if _b:
                dim = float(_b[1])
        except Exception:
            pass
    is_rod = any(w in t for w in _ROD_WORDS)
    is_umbrella = any(w in t for w in _UMBRELLA_WORDS)
    is_vehicle = any(w in t for w in _VEHICLE_WORDS)
    if is_vehicle and not is_umbrella:
        # 【#342】电动车全长 ~170cm、车把到地 ~100cm，人站边上大致到腰胸，
        # 占身高 70–95% 都合法；上限 0.95，只拦"画成卡车/两层楼"这种。
        return "vehicle", 0.95
    if is_umbrella:
        # 【#342】伞有"收拢/撑开"两种体量，都合法，不能按杆件 45cm 的门槛一刀切：
        # 收拢折伞 24–34cm（握在手里），撑开伞面直径 ~100cm（罩住上半身）。
        # VL 只会报"占身高多少"，拿它跟细杆上限比必然误杀——上限放到 0.62，
        # 真撑开也不过六成身高；超过这个数才是伞画成门板。
        return "umbrella", 0.62
    if dim:
        if dim >= 45:
            return ("rod" if is_rod else "large"), (0.85 if is_rod else 0.55)
        if dim >= 18:
            # 【#391 P30 s1 现场】18cm 以上一律判 sheet 是错的：煤油灯按实物锚
            # 取到 "10-25 cm"，于是被当"双手捧着的纸"，正向句写成
            # "held in two hands at chest height, 占身高三分之一"——
            # 模型照着画了一盏得两只手抱的灯，QC 再以"一只手拿不住"判死。
            # 一手能握的直立小件（灯/壶/瓶/盒）在 18–45cm 这段很常见，
            # 只有**纸/板/册**这类扁平件才该进 sheet 档。
            _sheetish = bool(any(w in t for w in _SHEET_WORDS)) or \
                bool(re.search(r"\bpaper|sheet|card|board|plate|page\b", t))
            if _sheetish:
                return "sheet", 0.30
            return "carry", 0.26
        return "hand", 0.16
    for pat, cls, ratio in _CATEGORY_HINT:
        if re.search(pat, t):
            return cls, ratio
    if is_rod:
        return "rod", 0.85
    if any(w in t for w in _PANEL_WORDS):
        return "large", 0.55
    if any(w in t for w in _SHEET_WORDS):
        return "sheet", 0.30
    return "hand", 0.16


def prop_scale_clause(subject: str) -> str:
    """写进正向提示词的尺度约束（确定性一句话，不靠模型自己猜）。

    `subject` 传道具设定里的**英文主体描述**（"a rectangular paper ticket ... 10x6 cm"），
    中文道具名不进英文提示词，但尺寸关键词三种语言都认。
    """
    txt = str(subject or "")
    cls, ratio = prop_size_class(txt)
    # 【#318】真实尺寸句：查得到锚库就给 cm 区间，让模型把"多大"当数字而非形容词。
    _dim_txt = ""
    _anchor = None
    try:
        from .real_scale import lookup as _lookup
        _anchor = _lookup(txt)
        if _anchor is not None:
            _lo = f"{_anchor.lo:.0f}" if abs(_anchor.lo - round(_anchor.lo)) < 0.05 else f"{_anchor.lo:.1f}"
            _hi = f"{_anchor.hi:.0f}" if abs(_anchor.hi - round(_anchor.hi)) < 0.05 else f"{_anchor.hi:.1f}"
            _dim_txt = f" (real size {_lo}-{_hi} cm)"
    except Exception:
        pass
    # 抽一个最短的英文名词短语做主语（取到第一个逗号）
    noun = (txt.split(",")[0] or "the object").strip()[:90]
    # 【#318】槽位为空、只剩中文描述时（"黄铜外壳老式怀表…"），不能把中文原样塞进
    # 英文提示词 —— 锚库命中就用它的英文名（a pocket watch）当主语。
    if _anchor is not None and not re.search(r"[A-Za-z]{3,}", noun):
        noun = _anchor.en[0]
    if not noun.lower().startswith(("a ", "an ", "the ")):
        noun = "the " + noun
    if cls == "hand":
        return (f"{noun} is a small hand-held object{_dim_txt}, no larger than the palm of one hand, "
                f"it occupies at most about one sixth of the character's body height")
    if cls == "carry":
        # 【#391】18–45cm 的直立小件（灯/壶/瓶/盒）：一只手就该拿得住，
        # 但不能写成"不超过掌心"，否则模型会把它画成一个太小的摆件。
        return (f"{noun}{_dim_txt} is a hand-carried object no taller than the character's head, "
                "gripped in one hand at chest height, one hand is enough to hold it, "
                "it never needs both arms and never covers the torso")
    if cls == "sheet":
        return (f"{noun} is a sheet{_dim_txt} about the size of a hand-held form, it occupies at most "
                f"about one third of the character's body height, held in two hands at chest "
                "height, never covering the whole torso and never bigger than the character's "
                "shoulders")
    if cls == "umbrella":
        # 【#342】伞必须自己一支：落到下面 large 分支会写成"双手抱的大平板"，
        # 模型就真去画一块板子。撑开/收拢两种体量分开描述，各自给上限。
        _open = bool(re.search(r"\bopen(ed)?\b|unfolded|撑开|打开", txt, re.I))
        if _open:
            return (f"{noun}{_dim_txt} is an open umbrella, its canopy diameter is roughly "
                    "the width of the character's shoulders to arms' span, held overhead by "
                    "one hand at the shaft, the canopy arches above the head and never "
                    "stands as wide as a doorway")
        return (f"{noun}{_dim_txt} is a folded umbrella held in one hand by the shaft, "
                "roughly forearm length, pointing down or tucked under the arm, it never "
                "rises above the character's chest")
    if cls == "vehicle":
        # 【#342】载具只能"人站边上/人骑在上面"，不能写成手持物。
        return (f"{noun}{_dim_txt} is a full-size two-wheeled vehicle, its handlebars reach about "
                "the character's chest and its length about the character's own height, the "
                "character stands beside it or sits on it, the vehicle is never lifted off the "
                "ground and never held in one hand")
    if cls == "rod":
        return (f"{noun}{_dim_txt} is a long slim object held by its grip in one hand, it extends "
                "along the arm and never stands as wide as a panel")
    return (f"{noun}{_dim_txt} is a large flat panel, clearly wider than the character's shoulders, "
            "held with both arms")