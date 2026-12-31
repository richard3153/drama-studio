# -*- coding: utf-8 -*-
"""形象/服饰提示词库（look library）——把"人物卡 + 服装卡"从一句自由文本变成有顺序的卡面。

为什么需要它
------------
用户给的 14 张参考图分两类，模板都极其稳定：

**① 人物形象卡（5 张，仙侠玄幻男主）** 的顺序是固定的：
  年龄性别 → 颜值档 → 体型 → 肤色肤质 → 脸型 → 眉 → 眼(眼型+瞳色瞳孔纹理) → 鼻 → 唇 → 下颌
  → 发(颜色+长度+发尾渐变+发丝质感+束法+刘海) → 发冠 → 妆(眼妆/内眼线/面颊光/唇妆)
  → 服装(主袍+外罩+衣料纹理+纹样+配饰) → 氛围(灵光/光带/气泡/花瓣) → 约束句
  → 风格(3D写实国漫CG) → 构图(半身近景) → 姿态(双手自然下垂且不持物) → 状态(无受伤痕迹) → 背景(白色)

**② 服饰卡（9 张，古风女子服饰）** 的顺序也是固定的：
  身份+主色辅色+气质 → 款式(交领/立领长袍) → 领型 → 袖型 → **层次(外罩/外披/半臂)**
  → **腰束(腰封/草绳/布带)+挂饰** → **下装/裙型(塔形轻纱裙/多层大摆)** → 材质 → 纹样+载体
  → 配饰串 → 气质 → 「仅服饰本体，完整服装展示」→ 「高精度3D半写实国漫CG，纯白背景」

对照本程序，缺口不是"没有提示词"，而是**两个维度缺失 + 一段写反了**：
  1. 人物只有 `face` 一个槽（一整句），图里拆成 脸型/眉/眼/鼻/唇/下颌 六项 ——
     这正是"脸每镜都漂"的根源：一句话里没有"哪几处不能改"的信息；
  2. 服饰卡没有 `层次 / 腰束 / 裙型 / 气质` 四项 —— 而这三项正是"同一套衣服漂成另一套"
     的高发点（外披当成了内搭、腰封漂成布带、塔裙漂成直筒）；
  3. 图里把"双手不持物 / 无受伤痕迹 / 不出现实体武器"**写在正向提示词里**，
     程序全靠负向词。实测正向"hold nothing, no visible wounds"比负向更稳 ——
     负向词只在与正向词打架时生效，正向句是每次都生效。

这个模块只做三件事：给顺序、拼卡面、给审计。零模型调用。
"""
from __future__ import annotations

import re

# ---------------------------------------------------------------- 人物形象卡
# (槽位键, 中文名, 英文前缀, 是否必填)
# 顺序即图的顺序：先"多大的人"、再"什么骨相"、再五官、再头发、再妆造、最后服装与约束。
FIGURE_SEQ: list[tuple[str, str, str, bool]] = [
    ("identity", "年龄/性别/身份", "", True),
    ("appearance", "体型骨架", "build: ", True),
    ("skin", "肤色与肤质", "skin: ", True),
    ("face_detail", "脸型/眉/眼/鼻/唇/下颌", "face: ", True),
    ("face", "面部记忆点", "", False),
    ("hair", "发色发型发尾质感", "hair: ", True),
    ("headdress", "发冠头饰", "headdress: ", False),
    ("makeup", "妆面", "makeup: ", False),
    ("clothing", "服装(主袍+外罩+纹理+纹样)", "wearing ", True),
    ("accessories", "随身配饰", "accessory: ", False),
    ("aura", "氛围灵光", "aura: ", False),
    ("expression", "表情与气质", "expression: ", False),
    ("pose", "姿态", "posture: ", False),
]

# 图里的人物卡全部以「半身近景 + 白背景」收尾：这是**角色卡**规格，不是镜头规格。
FIGURE_TAIL_ZH = "3D写实国漫CG，人物形象卡，半身近景，双手自然下垂且不持物，无受伤痕迹，白色背景"
FIGURE_TAIL_EN = ("3D CG realistic Chinese animation look, character design card, "
                  "half-body close shot, both hands hang naturally at the sides holding nothing, "
                  "no visible wounds or blood, plain white background")

# 正向约束句：图里明确写进正向提示词的三条，另外两条是本程序自己的口径。
CONSTRAINT_BITS = {
    "no_props": "both hands hang naturally at the sides and hold nothing, empty hands",
    "no_weapon": "no weapon in hand, no firearm, no blade, unarmed",
    "no_injury": "no visible wounds, no blood, clean unmarked skin",
    "no_crowd": "single figure only, nobody else in the frame",
    "white_bg": "plain white background, no scenery",
}
CONSTRAINT_ZH = {
    "no_props": "双手自然下垂且不持物",
    "no_weapon": "不出现实体武器",
    "no_injury": "无受伤痕迹",
    "no_crowd": "单人，无其他人物",
    "white_bg": "纯白背景",
}

# 定妆照里绝不该出现的词（出现即说明槽位把剧情状态写进了人设）
_DIRTY_WORDS = ("blood", "bloody", "wound", "wounded", "injur", "bruise", "mud", "dirty",
                "torn", "ragged", "sweat", "血", "受伤", "伤口", "淤青", "泥", "破口", "补丁")
_WEAPON_WORDS = ("sword", "blade", "knife", "spear", "bow", "gun", "dagger", "weapon",
                 "剑", "刀", "枪", "弓", "匕首", "兵器", "法器")
_COLOR_WORDS = ("white", "black", "red", "blue", "green", "grey", "gray", "silver", "gold",
                "jade", "purple", "cyan", "ivory", "cream", "brown", "crimson", "azure",
                "pale", "deep", "dark", "light", "青", "白", "黑", "红", "蓝", "绿", "紫",
                "银", "金", "灰", "朱", "绯", "玄", "墨")


def _s(v) -> str:
    return str(v or "").strip().strip("，,、;； ")


def figure_clause(slots: dict, *, with_tail: bool = False,
                  constraints: tuple[str, ...] = ("no_props", "no_injury")) -> str:
    """槽位 → 按图顺序拼好的人物形象串（英文，缺项跳过）。

    只输出**槽位里真的写了**的段：老项目只有 identity/face/hair/clothing 时，
    这里出来的串与旧版几乎一致（差别只是加了前缀标签），不会把整片版面翻新。
    """
    slots = slots if isinstance(slots, dict) else {}
    parts: list[str] = []
    for key, _zh, prefix, _req in FIGURE_SEQ:
        v = _s(slots.get(key))
        if not v:
            continue
        if key == "skin" and v.lower().startswith("skin"):
            parts.append(v)
        elif key == "face_detail" and v.lower().startswith("face"):
            parts.append(v)
        elif key == "clothing":
            parts.append(f"{prefix}{v}" if prefix else v)
        else:
            parts.append(f"{prefix}{v}" if prefix else v)
    cons = [CONSTRAINT_BITS[k] for k in constraints if CONSTRAINT_BITS.get(k)]
    if cons:
        parts.append(", ".join(cons))
    if with_tail:
        parts.append(FIGURE_TAIL_EN)
    return ", ".join(p for p in parts if p)


def figure_fields(slots: dict) -> dict:
    """把人物卡拆成"哪几段有值"，供日志/前端显示（不判断质量）。"""
    slots = slots if isinstance(slots, dict) else {}
    return {k: _s(slots.get(k)) for k, _zh, _p, _r in FIGURE_SEQ}


# ---------------------------------------------------------------- 服饰卡
# 图的服饰模板顺序。`req` 表示"这一项空着就说明卡没写完"。
OUTFIT_SEQ: list[tuple[str, str, bool]] = [
    ("形制", "整体廓形+制式（如：交领广袖长袍，及踝）", True),
    ("领型", "交领右衽 / 立领 / 圆领 / 无领", True),
    ("袖型", "宽袖 / 窄袖 / 广袖 / 羽状袖 / 公袖", True),
    ("层次", "外罩/外披/半臂/披帛/护肩（图里 9 张全部写了这一项）", True),
    ("腰束", "腰封 / 草绳 / 布带 / 束腰+挂饰", True),
    ("下装", "裙 / 裤 / 袍摆 / 靴裤一体", True),
    ("裙型", "塔形轻纱裙 / 多层大摆 / 直筒（下装为裙时必填）", False),
    ("鞋", "布履 / 皂靴 / 皮靴 / 赤足", True),
    ("材质", "轻纱 / 粗棉麻 / 丝绸 / 厚织锦 / 皮革", True),
    ("主色", "主色一个词，不许写渐变", True),
    ("辅色", "辅色一个词，可空", False),
    ("纹样", "纹样+载体（银线绣鹤羽与云纹 / 金线云纹大氅 / 素面）", True),
    ("配饰", "腰部/腕部/颈部的成套配饰串", False),
    ("气质", "清冷淡雅 / 温婉坚毅 / 冷艳邪魅 / 英姿飒爽", True),
    ("禁止", "该卡专属的时代错位清单", True),
]
OUTFIT_KEYS = tuple(k for k, _n, _r in OUTFIT_SEQ)
OUTFIT_REQUIRED = tuple(k for k, _n, r in OUTFIT_SEQ if r)

# 【#419】键别名：用户给的 9 张服饰卡里「层次/腰束/裙型/气质」四项，图的标题分别可能写成
# 腰封/腰带、外罩/外披、裙摆型、风格气质。老卡只有 11 键时 LLM 也会自造同义键，
# 这里统一收拢，避免"卡里明明写了、代码读不到"（首轮验证里 `腰封` 就整个丢了）。
KEY_ALIASES = {
    "层次": ("外罩", "外披", "叠穿", "外穿"),
    "腰束": ("腰封", "腰带", "腰部", "束腰", "腰饰"),
    "裙型": ("裙摆型", "裙子形制", "裙式"),
    "气质": ("风格气质", "气场", "整体气质"),
    "禁止": ("禁忌", "避免", "负面词"),
    "配饰": ("首饰", "饰品"),
    "纹样": ("花纹", "图案"),
}


def card_val(card: dict, key: str) -> str:
    """取卡面某键：先按标准键，再按别名的原顺序回退（第一个非空值胜出）。"""
    card = card if isinstance(card, dict) else {}
    v = _s(card.get(key))
    if v:
        return v
    for a in KEY_ALIASES.get(key, ()):
        v = _s(card.get(a))
        if v:
            return v
    return ""


def en_plain(v: str) -> str:
    """整值命中才翻译，否则原句返回。

    给「形制 / 下装 / 主色 / 辅色」用：这几项是**一句话概述**，句子里天然含领型、袖型、
    下装词。扫关键词会翻出互相打架的部件——首轮验证里「明代…长袍**外罩无袖**长褂」
    扫出 `sleeveless`，与独立键「袖型=羽状长袖」直接冲突；下装又和「裙型」重复出两遍 skirt。
    """
    v = _s(v)
    if not v:
        return ""
    return OUTFIT_EN.get(v, v)


def en_of(v: str) -> str:
    """中文部件值 → 英文短语（**保留原句**，只往前加英文锚点）。

    旧版只做整值映射（怕中英混排），代价是"外罩冰青透纱长褂，罩在主袍之上"这种整句
    原样落进英文提示词，英文段里突然一段中文会被稀释。这里改成：
      整值命中 → 直接用英文；否则扫关键词，把命中的英文按出现顺序排在前面，原句原样跟在后面。
    中英并存是有意的：Qwen-Image 认中文服装词，英文锚点负责让它"听懂哪一件"，
    中文原句负责不丢细节（颜色/层数/材质）。纯英文值原样返回。

    命中做**区间抑制**：短词落在更长的命中区间里就丢掉（"塔形轻纱裙"里不要再冒一个 skirt）。
    """
    v = _s(v)
    if not v:
        return ""
    if v in OUTFIT_EN:
        return OUTFIT_EN[v]
    if not re.search(r"[\u4e00-\u9fff]", v):
        return v  # 已经是英文，不动
    hits: list[tuple[int, int, str]] = []
    for zh, en in OUTFIT_EN.items():
        i = v.find(zh)
        if i >= 0:
            hits.append((i, i + len(zh), en))
    if not hits:
        return v
    keep = [h for h in hits
            if not any(o[0] <= h[0] and h[1] <= o[1] and (o[1] - o[0]) > (h[1] - h[0])
                       for o in hits)]
    keep.sort(key=lambda x: x[0])
    uniq: list[str] = []
    for _s0, _s1, en in keep:
        if en not in uniq:
            uniq.append(en)
    return ", ".join(uniq) + ", " + v

# 图里的两句收尾：服饰卡是"只画衣服"，不是"人穿着衣服"。
OUTFIT_TAIL_ZH = "仅服饰本体，完整服装展示，无人头无手，高精度3D半写实国漫CG，纯白背景"
OUTFIT_TAIL_EN = ("garment only, the complete outfit displayed on an invisible mannequin, "
                  "no head, no hands, no person, high-precision 3D semi-realistic Chinese "
                  "animation CG, plain white background")

# 只收图上真出现过的部件值（其余原样保留中文——Qwen-Image 认中文服装词）
OUTFIT_EN = {
    "交领": "cross-collar", "交领右衽": "cross-collar right-over-left",
    "立领": "mandarin collar", "立领盘扣": "mandarin collar with knot buttons",
    "圆领": "round collar", "翻领": "lapel collar", "无领": "collarless",
    "高立领": "high mandarin collar",
    "宽袖": "wide hanging sleeves", "窄袖": "narrow fitted sleeves",
    "广袖": "flowing broad sleeves", "短袖": "short sleeves", "无袖": "sleeveless",
    "羽状长袖": "feather-shaped long sleeves",
    "外罩": "outer layer", "外披": "over-robe", "半臂": "half-sleeve jacket",
    "披帛": "silk stole", "护肩": "shoulder guard", "披风": "cloak",
    "腰封": "wide waist sash", "束腰": "cinched waist", "草绳": "braided straw rope",
    "布带": "cloth belt", "腰链": "waist chain",
    "裙": "skirt", "长袍": "long robe", "长衫": "long tunic", "长裤": "trousers",
    "袍摆": "robe hem", "靴裤一体": "boot-cut trousers",
    "塔形轻纱裙": "tiered gauze skirt", "多层大摆裙": "multi-layer full skirt",
    "布履": "cloth shoes", "皂靴": "black boots", "战靴": "combat boots",
    "皮鞋": "leather shoes", "运动鞋": "sneakers", "赤足": "barefoot",
    "轻纱": "sheer gauze", "粗棉麻": "coarse cotton-linen", "棉麻": "cotton-linen",
    "丝绸": "silk", "粗布": "coarse cloth", "厚织锦": "heavy brocade",
    "皮革": "leather", "呢料": "wool", "涤纶": "polyester",
    "银线": "silver thread", "金线": "gold thread", "刺绣": "embroidery",
    "云纹": "cloud pattern", "暗纹": "subtle woven pattern", "素面": "plain surface",
    "织金团花": "gold-woven roundels", "印花": "printed graphic",
    "流苏": "tassels", "玉佩": "jade pendant", "香囊": "scented pouch",
    "葫芦": "gourd charm", "腰牌": "waist tablet",
}


def outfit_clause(card: dict) -> str:
    """服饰卡 → 按图顺序的拼接句（英文，空项跳过）。

    与 `costume_card.clause_of` 的区别：这里**顺序按图**（领→袖→层次→腰束→下装→裙型），
    并且把"层次/腰束/裙型"当成独立部件输出；老卡这四项为空，输出与旧版等价。
    """
    card = card if isinstance(card, dict) else {}
    out: list[str] = []
    # 形制 / 下装是概述句：只做整值映射，避免与独立的领型/袖型/裙型互相打架
    for key in ("形制", "领型", "袖型"):
        v = card_val(card, key)
        if v:
            out.append(en_plain(v) if key == "形制" else en_of(v))
    v = card_val(card, "层次")
    if v:
        out.append(en_of(v))
    v = card_val(card, "腰束")
    if v:
        out.append(en_of(v))
    v = card_val(card, "下装")
    if v:
        out.append(en_plain(v))
    v = card_val(card, "裙型")
    if v:
        out.append(en_of(v))
    v = card_val(card, "鞋")
    if v:
        out.append(en_plain(v))
    v = card_val(card, "材质")
    if v:
        out.append(en_of(v))
    main = card_val(card, "主色")
    if main:
        out.append(f"{en_plain(main)} primary color")
    sub = card_val(card, "辅色")
    if sub:
        out.append(f"{en_plain(sub)} trim")
    pat = card_val(card, "纹样")
    if pat:
        out.append(en_of(pat))
    acc = card_val(card, "配饰")
    if acc:
        # 配饰是一串（"玉佩、银链、珍珠流苏耳坠"）：整值查不到时逐件扫，
        # 否则一整串中文会占掉一大段英文提示词额度。
        out.append(en_of(acc))
    mood = card_val(card, "气质")
    if mood:
        out.append(f"{en_plain(mood)} overall temperament")
    return ", ".join(p for p in out if p)


def outfit_template(groups: bool = True) -> str:
    """给拆解/建卡 prompt 的服饰卡填写顺序（一行一页，白名单式）。"""
    lines = []
    for k, note, req in OUTFIT_SEQ:
        lines.append(f"  · {k}{'（必填）' if req else ''}：{note}")
    return ("【服饰卡按这个顺序填，一项一个短语，不许写「或」】\n" + "\n".join(lines)) if groups else "\n".join(lines)


def figure_template() -> str:
    """给候选角色槽位填写 prompt 的人物卡顺序（图的顺序）。"""
    lines = []
    for k, zh, _p, req in FIGURE_SEQ:
        lines.append(f"  · {k}{'（必填）' if req else ''}：{zh}")
    return ("【人物卡按这个顺序填（先多大的人 → 骨相 → 肤色 → 五官 → 头发 → 妆 → 服装 → 灵光）】\n"
            + "\n".join(lines))


# ---------------------------------------------------------------- 审计
def audit_figure(slots: dict) -> dict:
    """人物卡体检：缺项 / 冲突 / 一句话里塞了剧情状态。"""
    slots = slots if isinstance(slots, dict) else {}
    f = figure_fields(slots)
    missing = [k for k, _zh, _p, req in FIGURE_SEQ if req and not f.get(k)]
    warns: list[str] = []
    blob = " ".join(f.values()).lower()
    dirty = [w for w in _DIRTY_WORDS if w in blob]
    if dirty:
        warns.append(f"人设里带剧情脏污状态（{','.join(dirty[:3])}）：定妆照会照着画，"
                     "脏污应放到镜头 state，不要写进人设")
    if "face_detail" in f and f["face_detail"]:
        fd = f["face_detail"].lower()
        # 图里的五官顺序是 脸型→眉→眼→鼻→唇→下颌；缺眼或唇就等于"脸没有可核对的锚"
        if "eye" not in fd and "眼" not in f["face_detail"]:
            warns.append("face_detail 没写眼睛（眼型+瞳色是跨镜锁脸的第一锚点）")
        if not any(w in fd for w in ("lip", "mouth", "唇")):
            warns.append("face_detail 没写唇形")
    if "hair" in f and f["hair"]:
        if len(f["hair"]) < 8:
            warns.append("hair 太短：图里的写法至少包含 长度+发色+质感+束法")
    if "clothing" in f and f["clothing"]:
        if not any(c in f["clothing"].lower() for c in _COLOR_WORDS):
            warns.append("clothing 里没有任何颜色词（服装主色会在每镜重新猜）")
    weapons = [w for w in _WEAPON_WORDS if w in blob]
    if weapons:
        warns.append(f"人设里写了武器/法器（{','.join(weapons[:2])}）：定妆照应空手，"
                     "武器交给道具资产与镜内动作")
    return {"slot": "figure", "missing": missing, "warnings": warns,
            "filled": [k for k, v in f.items() if v], "clause": figure_clause(slots)}


def audit_outfit(card: dict) -> dict:
    """服饰卡体检：缺件 / 卡面里混进人物 / 主色写成渐变。"""
    card = card if isinstance(card, dict) else {}
    missing = [k for k in OUTFIT_REQUIRED if not card_val(card, k)]
    warns: list[str] = []
    blob = " ".join(card_val(card, k) for k in OUTFIT_KEYS)
    if any(w in blob for w in ("人物", "模特", "全身人", "人脸", "person", "model", "face")):
        warns.append("卡面里混进了「人物/人脸」：服饰卡是「仅服饰本体」，出图会画出人头")
    for k in ("主色", "辅色"):
        if "渐变" in card_val(card, k):
            warns.append(f"{k} 写了渐变：图里的口径是一个词，渐变交给衣料纹理")
    if not card_val(card, "层次"):
        warns.append("没写层次（外罩/外披/半臂）：这是「同一套衣服漂成另一套」的第一高发点")
    if not card_val(card, "腰束"):
        warns.append("没写腰束（腰封/草绳/布带）：腰线一漂，整套形制就变了")
    if card_val(card, "下装") and ("裙" in card_val(card, "下装")) and not card_val(card, "裙型"):
        warns.append("下装是裙但没写裙型（塔形轻纱裙 / 多层大摆 / 直筒）")
    return {"slot": "outfit", "missing": missing, "warnings": warns,
            "clause": outfit_clause(card)}


def format_audit(rep: dict) -> str:
    """一行式审计输出（进日志）。没问题就返回空串，不刷屏。"""
    if not rep:
        return ""
    if not rep.get("missing") and not rep.get("warnings"):
        return ""
    bits = []
    if rep.get("missing"):
        bits.append("缺 " + "/".join(rep["missing"]))
    lines = [f"[#419] {rep.get('slot')} 体检：" + ("；".join(bits) if bits else "无缺项")]
    for w in rep.get("warnings") or []:
        lines.append(f"  ⚠ {w}")
    return "\n".join(lines)


# ---------------------------------------------------------------- 负向词
NEG_FIGURE_EN = ("same face on every person, generic handsome face, plastic skin, "
                 "over-smoothed airbrushed face, mismatched eye colour, "
                 "different hairstyle between shots")
NEG_FIGURE_ZH = ("不要网红脸/统一美颜脸、不要塑料皮肤、不要每镜换一张脸、不要瞳色不一致")
NEG_OUTFIT_EN = ("person wearing the outfit, head visible, hands visible, mannequin face, "
                 "gradient colour wash, modern zipper, printed graphic tee")
NEG_OUTFIT_ZH = ("不要画出人头与人手、不要模特脸、不要渐变糊色、不要现代拉链与印花T恤")
