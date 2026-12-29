"""短剧常用角色原型库（cast archetype library）。

【为什么要有这个模块·2026-12-30 用户现场】
「现在生成的角色都太普通了，不符合人类审美」。翻了一遍落库槽位，问题不在
底模，在**喂进去的词**：

    face:  oval face, black eyes, straight nose        ← 三句话，任何人都长这样
    hair:  black hair, tied back
    makeup: (空)

底模拿到这种词，只能按先验画一张"平均脸"。而人类觉得好看的脸，靠的是**具体结构**：
颧骨有没有支撑、下颌线走向、鼻梁高度、眼型开合、唇峰形状、眉骨与眉尾的落点，
再加上 1 个记忆点（痣/疤/耳洞/卧蚕）——这些词在公开的写实人像提示词里都是
固定套路（骨相 + 五官 + 妆造 + 发丝层次 + 眼神光），不是玄学。

所以本模块提供两件事：
1. `TEMPLATES`：18 个短剧高频角色原型（现代 10 / 古装仙侠 8），每个都带
   骨相、五官、妆造、发丝、配饰的具体英文短语，**不写 handsome/beautiful 这种形容词**
   （形容词只会把脸往平均值拉，实测出图"漂亮但不记得住"）。
2. `harmonize(slots, text)`：把原型词**只补空缺、只升级空洞**地并进槽位：
   - 空槽位 → 直接补；
   - face 存在但"没有骨相词"（≤2 段且不含 cheekbone/jawline/nose bridge/eye shape）
     → 追加原型的骨相段，保留原有记忆点；
   - 已有的具体词一律不覆盖（剧本设定 > 原型库）。

风格上不写"网红脸/幼态"：`not infantile, not generic influencer face` 只放在
负向（见 `negative_extra`），正向堆形容词会互相稀释。
"""
from __future__ import annotations

import re

# ── 18 个原型 ───────────────────────────────────────────────────────────────
# 字段与 SLOT_FIELDS["character"] 对齐，只填本模块负责的几项。
# 词长控制：face ≤ 14 词、makeup ≤ 9、hair ≤ 9、clothing ≤ 12、accessories ≤ 6。
TEMPLATES: list[dict] = [
    # ---------------- 现代 · 男 ----------------
    {
        "key": "ba_zong", "zh": "霸总 / 集团总裁", "era": "modern", "sex": "male",
        "aliases": ["霸总", "总裁", "董事长", "ceo", "集团", "傅先生", "顾总", "陆总", "太子爷"],
        "slots": {
            "identity": "male, late thirties, chairman of a conglomerate",
            "appearance": "tall, broad shoulders, lean build, upright posture",
            "face": ("long narrow face, high cheekbones with subtle support, straight nose bridge, "
                     "deep-set phoenix eyes, thin firm lips, defined jawline, faint shave shadow"),
            "hair": "short textured black hair, side part, clean hairline, slightly swept back",
            "makeup": "matte even base, groomed straight brows, subtle contour along jaw",
            "clothing": ("black tailored three-piece suit, crisp white shirt collar, "
                         "dark silk tie, silver cufflinks"),
            "accessories": "steel chronograph watch",
            "pose": "one hand in trouser pocket, chin slightly lifted, shoulders square",
            "palette": "charcoal black, cold grey, silver",
        },
    },
    {
        "key": "jie_ao_tai_zi", "zh": "桀骜太子爷 / 京城纨绔", "era": "modern", "sex": "male",
        "aliases": ["太子爷", "少爷", "纨绔", "富二代", "贺庭洲", "京圈"],
        "slots": {
            "identity": "male, late twenties, heir of an old money family",
            "appearance": "tall, athletic, relaxed slouch, long legs",
            "face": ("angular face, sharp jaw, high cheekbones, slightly upturned outer eye corners, "
                     "straight nose, full lower lip, small scar through left eyebrow"),
            "hair": "messy medium-length black hair, loose strands over forehead",
            "makeup": "clean matte base, natural brow, faint shadow at outer eye",
            "clothing": "black leather jacket over grey hoodie, silver ring on index finger, dark jeans",
            "accessories": "silver ear stud",
            "pose": "hands in pockets, weight on one leg, half-smile",
            "palette": "black, gunmetal, off-white",
        },
    },
    {
        "key": "zhui_xu", "zh": "赘婿 / 隐忍上门女婿", "era": "modern", "sex": "male",
        "aliases": ["赘婿", "上门女婿", "入赘", "倒插门"],
        "slots": {
            "identity": "male, mid thirties, live-in son-in-law, former soldier",
            "appearance": "medium height, lean wiry build, calloused hands",
            "face": ("oval face, soft brow ridge, straight nose, calm steady eyes, "
                     "thin pressed lips, clean jaw, tired look under eyes"),
            "hair": "short black hair, flat and unstyled, neat sideburns",
            "makeup": "bare skin, no visible makeup, faint stubble",
            "clothing": "washed grey knit sweater, dark slacks, worn leather shoes",
            "accessories": "plain steel wedding band",
            "pose": "hands hanging, shoulders slightly rounded, head level",
            "palette": "grey, navy, warm brown",
        },
    },
    {
        "key": "zhan_shen", "zh": "战神 / 兵王", "era": "modern", "sex": "male",
        "aliases": ["战神", "兵王", "特种兵", "军人", "教官", "队长"],
        "slots": {
            "identity": "male, mid thirties, special forces commander",
            "appearance": "tall, heavy muscular build, thick neck, square shoulders",
            "face": ("square face, heavy brow ridge, deep-set narrow eyes, blunt nose, "
                     "firm wide jaw, scar across right cheekbone, sun-tanned skin"),
            "hair": "short military buzz cut, sharp hairline",
            "makeup": "weathered skin, no makeup, faint dirt on jaw",
            "clothing": "black tactical shirt with rolled sleeves, dog tags, camo trousers, combat boots",
            "accessories": "metal dog tags",
            "pose": "feet shoulder width, arms crossed, chin down",
            "palette": "black, olive, steel",
        },
    },
    # ---------------- 现代 · 女 ----------------
    {
        "key": "bai_yue_guang", "zh": "白月光 / 初恋", "era": "modern", "sex": "female",
        "aliases": ["白月光", "初恋", "前任", "青梅", "宋霜序", "温柔女主"],
        "slots": {
            "identity": "female, mid twenties, violinist",
            "appearance": "slender, small frame, long neck, soft shoulders",
            "face": ("narrow oval face, soft high cheekbones, phoenix eyes with upturned outer corners, "
                     "straight slender nose, small rounded chin, faint dimple on left cheek"),
            "hair": ("center-parted long black hair, glossy, face-framing strands, "
                     "loose waves at the ends"),
            "makeup": ("dewy porcelain base, peach blush on cheekbones, thin winged liner, "
                       "rose-beige glossy lips"),
            "clothing": "ivory silk blouse, camel wool coat, thin gold necklace",
            "accessories": "small pearl studs",
            "pose": "hands folded in front, shoulders back, calm gaze",
            "palette": "ivory, camel, dusty rose",
        },
    },
    {
        "key": "da_nv_zhu", "zh": "清醒大女主 / 马甲大佬", "era": "modern", "sex": "female",
        "aliases": ["大女主", "女主", "女强", "女总裁", "马甲", "复仇女主", "姜辞忧"],
        "slots": {
            "identity": "female, late twenties, founder of an investment firm",
            "appearance": "tall, lean, straight back, long limbs",
            "face": ("angular oval face, defined jawline, high flat cheekbones, narrow calm eyes, "
                     "straight sharp brows, straight nose, matte nude lips, small mole under right eye"),
            "hair": "sleek shoulder-length black hair, blunt ends, tucked behind one ear",
            "makeup": "matte porcelain base, defined straight brows, sharp thin liner, nude-rose lips",
            "clothing": "black sharply tailored suit, silk camisole, pointed heels",
            "accessories": "thin gold chain, minimal stud earrings",
            "pose": "one hand holding a folder, chin level, direct gaze",
            "palette": "black, ivory, gold",
        },
    },
    {
        "key": "e_du_nv_pei", "zh": "恶毒女配 / 绿茶", "era": "modern", "sex": "female",
        "aliases": ["恶毒", "女配", "绿茶", "心机", "小三", "白莲花", "闺蜜反派"],
        "slots": {
            "identity": "female, late twenties, socialite",
            "appearance": "slim, hourglass, high heels, lifted chin",
            "face": ("heart-shaped face, sharp V jaw, high cheekbones, arched thin brows, "
                     "cat-like upturned eyes, sharp cupid's bow, full red lips"),
            "hair": "sleek high ponytail, glossy black, sharp hairline",
            "makeup": ("porcelain base, sharp black eyeliner with extended tail, "
                       "contoured cheekbones, deep red matte lips"),
            "clothing": "burgundy silk slip dress, statement drop earrings, fur stole",
            "accessories": "large drop earrings",
            "pose": "one hand on hip, head tilted, sideways glance",
            "palette": "burgundy, black, gold",
        },
    },
    {
        "key": "hou_ma", "zh": "后妈 / 阔太", "era": "modern", "sex": "female",
        "aliases": ["后妈", "继母", "阔太", "夫人", "太太", "贵妇", "婆婆"],
        "slots": {
            "identity": "female, mid forties, wife of a business family",
            "appearance": "medium height, full figure, upright carriage",
            "face": ("full oval face, soft jaw, arched thin brows, phoenix eyes with faint "
                     "crow's feet, straight nose, thin pressed lips"),
            "hair": "low glossy chignon, side parting, silver hairpin",
            "makeup": "matte fair base, brown eyeliner, muted brick-red lips",
            "clothing": "camel wool cape over qipao, jade bangle, pearl necklace",
            "accessories": "jade bangle",
            "pose": "hands clasped at waist, chin up, still posture",
            "palette": "camel, jade green, pearl white",
        },
    },
    {
        "key": "hui_gu_niang", "zh": "灰姑娘 / 摆摊女主", "era": "modern", "sex": "female",
        "aliases": ["灰姑娘", "摆摊", "打工", "外卖", "保洁", "穷", "普通女孩"],
        "slots": {
            "identity": "female, early twenties, street stall vendor",
            "appearance": "petite, slim, slightly stooped shoulders, quick steps",
            "face": ("soft round-oval face, clear almond eyes, straight small nose, "
                     "full soft lips, light freckles across nose bridge, round chin"),
            "hair": "messy low bun, loose strands at temples, cotton hair tie",
            "makeup": "bare skin, natural flush, no lipstick",
            "clothing": "washed cotton shirt, denim apron, rolled sleeves, canvas shoes",
            "accessories": "worn canvas tote",
            "pose": "hands busy in front, head slightly down",
            "palette": "faded blue, warm beige, brick red",
        },
    },
    {
        "key": "meng_bao", "zh": "萌宝 / 小孩", "era": "modern", "sex": "child",
        "aliases": ["萌宝", "小孩", "儿子", "女儿", "童", "宝宝", "五岁", "六岁", "七岁"],
        "slots": {
            "identity": "child, six years old",
            "appearance": "small, round cheeks, short limbs, child body proportions",
            "face": ("round face, big clear dark eyes with visible double eyelid, button nose, "
                     "small mouth, milk teeth, soft jaw"),
            "hair": "short black hair, soft bangs, small cowlick at crown",
            "makeup": "bare skin, natural rosy cheeks",
            "clothing": "oversized knit cardigan, short trousers, small sneakers",
            "accessories": "tiny backpack",
            "pose": "hands behind back, head tilted up",
            "palette": "cream, sky blue, mustard",
        },
    },
    # ---------------- 古装 / 仙侠 · 男 ----------------
    {
        "key": "xian_zun", "zh": "仙尊 / 师尊", "era": "ancient", "sex": "male",
        "aliases": ["仙尊", "师尊", "师父", "掌门", "真人", "上仙", "长老"],
        "slots": {
            "identity": "male, ageless appearance around thirties, immortal sect master",
            "appearance": "tall, slender, very straight back, long limbs, floating sleeves",
            "face": ("long pale face, high straight nose bridge, thin phoenix eyes with cold gaze, "
                     "straight brows, thin pale lips, sharp jawline, faint shadow under eyes"),
            "hair": ("waist-length black hair, half-tied with a white jade crown, "
                     "smooth strands over shoulders"),
            "makeup": "pale clean base, faint grey shadow at outer eye, muted lips",
            "clothing": ("moon-white layered hanfu, wide sleeves, silver cloud embroidery, "
                         "jade belt, white boots"),
            "accessories": "white jade crown, silver hairpin",
            "pose": "hands behind back, sleeves hanging, chin level",
            "palette": "moon white, silver, pale cyan",
        },
    },
    {
        "key": "mo_zun", "zh": "魔尊 / 反派宗主", "era": "ancient", "sex": "male",
        "aliases": ["魔尊", "魔君", "反派", "邪修", "宗主", "鬼王"],
        "slots": {
            "identity": "male, ageless appearance around thirties, demonic sect lord",
            "appearance": "tall, broad shoulders, heavy presence, slow deliberate steps",
            "face": ("sharp angular face, heavy brow ridge, dark red irises, high cheekbones, "
                     "blade-straight nose, thin smirk, scar at right temple"),
            "hair": "long black hair, loose, few strands across cheek, silver clasp",
            "makeup": "pale base, dark red shadow at outer eye, dark lips",
            "clothing": ("black and crimson robe, metal shoulder guard, wide leather belt, "
                         "black gloves"),
            "accessories": "silver hair clasp, bone ring",
            "pose": "one hand behind back, other hand holding sleeve, head slightly tilted",
            "palette": "black, crimson, tarnished silver",
        },
    },
    {
        "key": "di_jun", "zh": "帝君 / 王侯", "era": "ancient", "sex": "male",
        "aliases": ["帝君", "皇帝", "王爷", "侯爷", "陛下", "太子", "世子"],
        "slots": {
            "identity": "male, late thirties, imperial prince",
            "appearance": "tall, solid build, square shoulders, imposing stance",
            "face": ("broad forehead, strong brow ridge, deep-set eyes, high nose bridge, "
                     "defined jaw, trimmed short beard, faint frown line"),
            "hair": "black hair in a high topknot, gold crown, sideburns trimmed",
            "makeup": "even base, groomed brows, no color on lips",
            "clothing": "dark gold dragon robe, black inner collar, jade belt, black boots",
            "accessories": "gold crown, jade thumb ring",
            "pose": "hands folded in front, chin lifted, feet apart",
            "palette": "black, antique gold, deep jade",
        },
    },
    {
        "key": "jiang_jun", "zh": "少年将军", "era": "ancient", "sex": "male",
        "aliases": ["将军", "少将", "武将", "校尉", "士兵", "统领"],
        "slots": {
            "identity": "male, mid twenties, frontier general",
            "appearance": "tall, lean muscular, wide shoulders, windburned",
            "face": ("sun-tanned face, high cheekbones, bright narrow eyes, straight nose, "
                     "firm jaw, small scar on left cheek, dry cracked lips"),
            "hair": "black hair in a high ponytail, leather hair tie, loose strands",
            "makeup": "weathered skin, dust on cheekbones",
            "clothing": "black scale armor over dark red robe, leather bracers, sword at waist",
            "accessories": "leather bracers, sword",
            "pose": "one hand on sword hilt, feet apart, chin up",
            "palette": "black iron, dark red, dust brown",
        },
    },
    # ---------------- 古装 / 仙侠 · 女 ----------------
    {
        "key": "xian_zi", "zh": "仙子 / 白月光圣女", "era": "ancient", "sex": "female",
        "aliases": ["仙子", "圣女", "仙女", "白月光", "师妹", "神女", "灵女"],
        "slots": {
            "identity": "female, ageless appearance around twenties, immortal sect disciple",
            "appearance": "slender, light frame, long neck, floating hem",
            "face": ("narrow oval face, soft high cheekbones, slender arch brows, "
                     "cool phoenix eyes, straight delicate nose, petal lips, small chin"),
            "hair": ("waist-length black hair half-pinned, jade hairpin, "
                     "two thin strands framing the face"),
            "makeup": "dewy porcelain base, cold pink lips, faint silver shadow at eye tail",
            "clothing": "white gauze robe, silver embroidery, pale blue sash, silk shoes",
            "accessories": "jade hairpin, silver bell tassel",
            "pose": "sleeves crossed at waist, chin slightly down, quiet gaze",
            "palette": "white, pale blue, silver",
        },
    },
    {
        "key": "xiao_shi_mei", "zh": "小师妹 / 灵俏少女", "era": "ancient", "sex": "female",
        "aliases": ["小师妹", "师妹", "少女", "徒弟", "丫鬟", "婢女"],
        "slots": {
            "identity": "female, around eighteen, junior disciple",
            "appearance": "petite, light, quick steps, bouncing ponytail",
            "face": ("round-oval face, big round dark eyes, visible double eyelid, "
                     "button nose, small mouth, dimple on left cheek"),
            "hair": "twin buns, loose strands, red cord ties",
            "makeup": "clear base, peach blush, glossy coral lips",
            "clothing": "pale green disciple robe, cloth belt, cloth shoes",
            "accessories": "red cord hair ties, small cloth pouch",
            "pose": "hands clasped, leaning forward slightly",
            "palette": "pale green, cream, coral",
        },
    },
    {
        "key": "mo_nv", "zh": "魔女 / 妖女", "era": "ancient", "sex": "female",
        "aliases": ["魔女", "妖女", "狐妖", "蛇妖", "女魔头", "毒女"],
        "slots": {
            "identity": "female, ageless appearance around twenties, demon cultivator",
            "appearance": "tall, slim, curved posture, slow steps",
            "face": ("heart-shaped face, sharp jaw, upturned eyes with dark liner, "
                     "high cheekbones, sharp cupid's bow, glossy dark red lips, "
                     "small red mole under left eye"),
            "hair": "high ponytail with red cord, long loose strand over shoulder",
            "makeup": "porcelain base, dark red eye shadow, black liner wing, red glossy lips",
            "clothing": "black gauze robe with silver chains, bare shoulders, thigh slit",
            "accessories": "silver chain belt, red cord",
            "pose": "one hand lifting sleeve, head tilted, sideways glance",
            "palette": "black, blood red, silver",
        },
    },
    {
        "key": "tai_hou", "zh": "太后 / 贵妃", "era": "ancient", "sex": "female",
        "aliases": ["太后", "贵妃", "皇后", "娘娘", "嫔", "诰命", "老夫人"],
        "slots": {
            "identity": "female, mid forties, empress dowager",
            "appearance": "medium height, full figure, heavy presence, still posture",
            "face": ("full oval face, high hairline, phoenix eyes with long tails, "
                     "straight nose, thin closed lips, faint lines at eye corners"),
            "hair": "high elaborate bun, heavy gold diadem, pearl tassels",
            "makeup": "matte fair base, long thin brows, deep red lips",
            "clothing": "crimson robe with gold embroidery, wide sleeves, jade bracelets",
            "accessories": "gold diadem, jade bracelets",
            "pose": "seated upright, hands on knees, level gaze",
            "palette": "crimson, gold, jade",
        },
    },
]

_BY_KEY = {t["key"]: t for t in TEMPLATES}

# 骨相/五官锚：face 里出现这些词，才算"这张脸是设计过的"
_FACE_ANCHORS = (
    "cheekbone", "jawline", "jaw line", "nose bridge", "brow ridge", "phoenix eye",
    "almond eye", "double eyelid", "cupid", "chin", "temple", "forehead",
    "eyelid", "iris", "nasolabial", "hairline",
)

_FILL_KEYS = ("identity", "appearance", "face", "hair", "makeup",
              "clothing", "accessories", "pose", "palette")

# 装扮类槽位：角色已经有具体造型时不许用原型覆盖/填充（见 harmonize 里的说明）
_COSTUME_KEYS = ("identity", "appearance", "hair", "clothing", "accessories",
                 "pose", "palette")

# 别名匹配只看「名字 + 描述」这一小段，不把整段剧本当人设：
# 本项目描述落库实测 90 字，100 字窗口装得下名字+描述，装不下后面的剧本正文
# （正文里"转向师父沈鹤年"的「师父」曾把老船夫判成仙尊，补出玉冠银簪）
_MATCH_WINDOW = 100


def _match_scope(text: str) -> str:
    """把"角色是谁"的信号从一坨文本里切出来：取第一行、且不超过窗口字数。"""
    s = str(text or "")
    for sep in ("\n", "△"):
        if sep in s:
            s = s.split(sep, 1)[0]
    return s[:_MATCH_WINDOW].strip()


def _dressed(slots: dict) -> int:
    """角色是否已经被写过具体造型：identity/clothing/hair 里填了几样。"""
    return sum(1 for k in ("identity", "clothing", "hair")
               if str((slots or {}).get(k) or "").strip())

# ── 兜底基线：没有命中任何原型的角色，也不能交一张平均脸 ──────────────────
# 实测（2026-12-30，项目 45 三个角色）：沈砚写成 `oval face, sharp features,
# faint scar on cheek`、沈鹤年写成 `angular face, deep-set eyes, subtle lines of age`
# ——都是"没别名可命中"的普通角色，原型库对它们一句话都不做，于是下一次出图还是
# 平均脸。这里给男/女 × 古装/现代四条**只讲结构**的基线：脸型走向、颧骨支撑、
# 鼻梁、眼型、唇形、下颌线，不写形容词、不写服装（服装是角色自己的事）。
_BASELINE = {
    ("male", "ancient"): {
        "face": ("long narrow face, high cheekbones with restrained support, straight nose "
                 "bridge, narrow phoenix eyes, thin firm lips, clear jawline, "
                 "faint stubble shadow along jaw"),
        "makeup": "clean matte base, straight brows, no visible color",
        "hair": "long black hair in a topknot, face-framing strands at temples",
    },
    ("female", "ancient"): {
        "face": ("narrow oval face, soft high cheekbones, phoenix eyes with slightly upturned "
                 "outer corners, straight slender nose, small rounded chin, clear jawline, "
                 "faint dimple on left cheek"),
        "makeup": "porcelain base, thin arched brows, soft rose lips",
        "hair": ("long black hair half-tied with a jade pin, loose strands framing "
                 "the cheeks"),
    },
    ("male", "modern"): {
        "face": ("long face, high cheekbones with subtle support, straight nose bridge, "
                 "deep-set almond eyes, thin firm lips, defined jawline, faint shave shadow"),
        "makeup": "matte even base, groomed straight brows, subtle jaw contour",
        "hair": "short textured black hair, clean hairline, slightly swept back",
    },
    ("female", "modern"): {
        "face": ("narrow oval face, soft high cheekbones, almond eyes with clear double "
                 "eyelid, straight slender nose, small rounded chin, defined jawline, "
                 "faint mole under right eye"),
        "makeup": "dewy light base, soft arched brows, rose-bean lips",
        "hair": "shoulder-length black hair with layered ends, face-framing strands",
    },
}

_ANCIENT_HINT = re.compile(
    r"robe|hanfu|hanfu|cultivat|sect|palace|dynasty|immortal|sword|daoist|temple|"
    r"古装|仙|宗|宫|殿|阁|袍|剑|道|朝|侯|妃|帝|尊|掌门|弟子|江湖", re.I)


def _baseline(slots: dict, text: str = "") -> dict | None:
    """没有别名命中时的结构基线；判不出性别就返回 None（宁可不改）。"""
    sex = _sex_of(slots)
    if sex not in ("male", "female"):
        blob = str(text or "").lower()
        if re.search(r"\b(he|his|him|man|male|boy)\b", blob):
            sex = "male"
        elif re.search(r"\b(she|her|woman|female|girl)\b", blob):
            sex = "female"
        else:
            return None
    blob = " ".join([str(text or "")] + [str(slots.get(k) or "") for k in _FILL_KEYS])
    era = "ancient" if _ANCIENT_HINT.search(blob) else "modern"
    base = _BASELINE[(sex, era)]
    return {"key": f"baseline_{sex}_{era}", "zh": f"结构基线（{'古装' if era == 'ancient' else '现代'}·{'男' if sex == 'male' else '女'}）",
            "era": era, "sex": sex, "slots": dict(base)}


def all_templates() -> list[dict]:
    """给前端「角色模板库」面板用的只读列表。"""
    return [{"key": t["key"], "zh": t["zh"], "era": t["era"], "sex": t["sex"],
             "slots": dict(t["slots"])} for t in TEMPLATES]


def get(key: str) -> dict | None:
    return _BY_KEY.get(str(key or "").strip())


def _sex_of(slots: dict) -> str:
    blob = " ".join(str(slots.get(k) or "") for k in ("identity", "appearance", "face")).lower()
    if re.search(r"\bchild\b|\bboy\b|\bgirl\b|岁|童", blob) and re.search(r"child|童", blob):
        return "child"
    if re.search(r"\bfemale\b|\bwoman\b|\bgirl\b|\bwoman\b|女|妈|姐|妃|太后|娘娘", blob):
        return "female"
    if re.search(r"\bmale\b|\bman\b|\bmen\b|男|先生|总|爷|尊|帝|将", blob):
        return "male"
    return ""


def match(text: str, slots: dict | None = None) -> dict | None:
    """按别名命中数挑原型；并列时用性别/年代过滤。

    不做语义模型：短剧人设的关键词非常固定（霸总/白月光/恶毒女配…），
    别名表足够，而且可解释、可手改。
    """
    body = str(text or "").lower()
    if not body:
        return None
    best, best_score = None, 0
    for t in TEMPLATES:
        score = 0
        for a in t["aliases"]:
            if a.lower() in body:
                score += 3 if len(a) >= 2 else 1
        slots = slots or {}
        sex = _sex_of(slots)
        if sex and t["sex"] == sex:
            score += 1
        # "女配" 里含 "女"，性别加分不能压过别名命中，所以只做 tie-break 权重
        if score > best_score:
            best, best_score = t, score
    return best if best_score >= 3 else None


def is_plain_face(face: str) -> bool:
    """face 是否"没有设计过"。

    判据只有一条是硬的：**一个骨相锚词都没有**。原来还要求"段数≤2"，但实测落库的
    平均脸典型是 `oval face, black eyes, straight nose`——三段，正好跳过旧判据，
    于是原型库对它什么都不做（这就是用户说的"还是太普通"）。骨相词才是分水岭：
    有颧骨/下颌线/鼻梁/眼型的脸，哪怕只有两段也是设计过的；没有这些词，写十段
    也只是在描述同一张平均值脸。
    """
    segs = [s.strip() for s in str(face or "").split(",") if s.strip()]
    low = str(face or "").lower()
    if not segs:
        return True
    if any(a in low for a in _FACE_ANCHORS):
        # 有骨相词但仍极短（≤2 段）：多半只写了 "defined jawline, straight nose"，
        # 五官与妆造还是空的，算半成品，仍按"可升级"处理。
        return len(segs) <= 2
    return True


def _structural_part(tpl_face: str, n: int = 4) -> str:
    """取原型 face 的前 n 段（脸型/颧骨/鼻梁/眼型），用于"往已有脸上加结构"。"""
    segs = [s.strip() for s in str(tpl_face or "").split(",") if s.strip()]
    return ", ".join(segs[:n])


def harmonize(slots: dict, text: str = "", key: str = "",
              allow_baseline: bool = True) -> tuple[dict, str]:
    """把原型词并进槽位：**只补空、只升级空洞**，已有的具体设定一律不动。

    命中顺序：显式 key → 别名命中 → 结构基线（按性别/年代，`allow_baseline` 控制）。
    返回 (新槽位, 命中的原型 key)。基线也没判出来时原样返回、key 为空。
    """
    out = dict(slots or {})
    tpl = get(key) if key else None
    # 【2026-12-30 沈鹤年现场】别名匹配只能看"这个角色是谁"，不能看整部剧本。
    # `sanitize_asset_slots` 的 evidence 是「描述 + 全部已写集的剧本正文」，几千字；
    # 正文里随便一句"转向师父沈鹤年"就含别名「师父」→ 老船夫被判成仙尊，凭空长了
    # `white jade crown, silver hairpin`（沈鹤年第一次重渲就是这么被污染的）。
    # 描述在 evidence 里排最前（本项目实测 90 字），所以只看开头那 100 字，剧本正文进不来。
    if tpl is None:
        _t = _match_scope(text) or " ".join(
            str(out.get(k) or "") for k in ("identity", "description", "appearance", "face"))
        tpl = match(_t, out)
    if tpl is None and allow_baseline:
        # 基线判年代要看得宽一点（剧本里的仙/宗/宫是有效证据），这里给全文
        tpl = _baseline(out, text)
    if tpl is None:
        return out, ""
    # 非人角色不进人类原型（水鬼/妖/灵体有自己的外形词，见 beauty.is_nonhuman）
    try:
        from ..beauty import is_nonhuman
        if is_nonhuman(out):
            return out, ""
    except Exception:
        pass
    # 「这个角色是否已经被设计过」按**进来时**的槽位判一次，不能边填边算
    # （边算的话补完 identity/hair 就成了"已设计"，后面的 clothing/accessories 被误跳过）
    _d0 = _dressed(out)
    for k in _FILL_KEYS:
        want = str(tpl["slots"].get(k) or "").strip()
        if not want:
            continue
        # 【2026-12-30】装扮类槽位（身份/发型/服装/配饰/姿态/配色/体型）只在角色
        # **还没被设计过**时才补：identity/clothing/hair 里已有两样、说明这个人是
        # 有具体造型的（沈鹤年＝深靛长袍的老船夫），此时把原型的 `white jade crown,
        # silver hairpin` 塞进空的 accessories，就是给穷人戴玉冠。结构类（face/makeup）
        # 照补——那才是"去平均脸"的正题。
        if k in _COSTUME_KEYS and _d0 >= 2:
            continue
        cur = str(out.get(k) or "").strip()
        if not cur:
            out[k] = want
            continue
        if k == "face" and is_plain_face(cur):
            # 保留原有记忆点（痣/疤/耳洞/雀斑/酒窝），以及年龄痕迹
            # （沈鹤年这种长辈角色写的是 "subtle lines of age"，不能被基线洗掉）
            marks = [s.strip() for s in cur.split(",") if s.strip()
                     and re.search(r"mole|scar|freckle|dimple|wrinkle|age line|lines of|"
                                   r"grey|gray|white hair|beard|stubble|"
                                   r"痣|疤|雀斑|酒窝|耳洞|皱|白须|胡须", s, re.I)]
            base = str(tpl["slots"]["face"])
            segs = [s.strip() for s in cur.split(",") if s.strip()]
            if len(segs) <= 3:
                # 典型平均脸：直接换成原型的设计脸，原有记忆点接回去
                out["face"] = ", ".join([base] + [m for m in marks
                                                  if m.lower() not in base.lower()])
            else:
                # 描述已经很长（五官形状/皮肤/眉毛都写了）但没骨相：不要整段推翻，
                # 把原型的前四段结构（脸型/颧骨/鼻梁/眼型）插到最前面。
                out["face"] = ", ".join([_structural_part(base)] + segs)
            # `face_visual` 是 qwen3-vl 从**旧的那张角色板**反读出来的五官描述
            # （见 shot_service._vl_face_visual、character_bible 第 338 行），
            # 旧板是平均脸，它写的就是"square jaw face"这类与之匹配的词。脸换了
            # 却留着旧的反读描述，会在提示词里直接打架（长窄脸 vs 方下颌）。
            # 删掉即可：下次出图/出镜时 VL 会按新板重新反读。
            if out.pop("face_visual", None):
                pass
    return out, tpl["key"]


def guide_line() -> str:
    """给槽位补全/拆解提示词的一段「按原型写骨相」硬要求（短，不占太多上下文）。"""
    names = "、".join(t["zh"] for t in TEMPLATES)
    return ("face 必须写**骨相**：颧骨支撑(cheekbones)、下颌线(jawline)、鼻梁(nose bridge)、"
            f"眼型(phoenix/almond eye)、唇形，再给 1 个记忆点（痣/疤/耳洞/卧蚕）；"
            f"禁止只写 oval face / black eyes / handsome 这种平均脸描述。"
            f"可直接套用短剧角色原型库：{names}。"
            "makeup 不许留空（清透底妆+眉+唇色三段即可），hair 要写发丝层次。")


def negative_extra() -> str:
    """原型库配套负向：把人往"平均值"拉的词挡掉（只在支持负向的通道生效）。"""
    return ("generic influencer face, plastic surgery look, infantile child face, "
            "flat featureless face, over-smoothed skin, no bone structure")
