"""表情提示词公式库（#382）。

来源：用户提供的《AI 人物表情提示词公式》四张图表，七大情绪类共 59 条 + 11 条通用光影增效词。

为什么单独建库、不塞进 `director_skills.MICRO_EXPRESSION`：
  * 那边是**自动注入**的微表情档（10 档，每档压到 22 词以内，打斗镜还有 9 词短版），
    预算极紧，塞不进"苹果肌饱满 + 露 6–8 颗牙齿 + 眼尾弯成月牙"这种细度；
  * 这里是**手动点名**用的：分镜「🎬 动作」面板、角色锚点库的表情出图，用户主动挑一条。
    所以每条都保留中文原公式（给人看、给中文剧本对词），另配一条英文（给 CLIP/Qwen 看）。

英文写法三条硬规矩（都是前几轮踩出来的）：
  1. 只写**可观测的肌肉与光影**（嘴角/眉/眼睑/瞳孔/颊/下颌/光位），不写"他很开心"这种情绪形容词；
  2. 正向串里**不出现 no / not**（会被当成名词画出来），要"没有笑意"就写
     `mouth corners lifted with no warmth in the eyes` 这种描述性短语，不写 no smile；
  3. 头/颈/手的位移单独写（`chin raised` / `head turned to one side`），否则改不动。
"""

GROUPS: tuple[tuple[str, str], ...] = (
    ("joy", "愉悦笑意类"),
    ("sad", "悲伤情绪类"),
    ("anger", "愤怒鄙夷类"),
    ("shock", "惊讶茫然类"),
    ("cold", "冷淡疲惫类"),
    ("firm", "坚定决绝类"),
    ("complex", "复杂细腻情绪类"),
)

# (key, group, 中文标签, 中文公式原文, 英文提示词)
ITEMS: tuple[tuple[str, str, str, str, str], ...] = (
    # ── 一、愉悦笑意类 ────────────────────────────────────────────────
    ("genki_smile", "joy", "元气微笑",
     "嘴角上扬至颧骨，苹果肌饱满，露6-8颗牙齿，眼尾弯成月牙，瞳孔明亮，柔和光影",
     "mouth corners lifted high toward the cheekbones, apple cheeks full, six to eight upper teeth "
     "showing, eye corners curved into crescents, pupils bright, soft light"),
    ("big_laugh", "joy", "大笑",
     "嘴角咧至耳根，露整排牙齿，眼角笑出细纹，鼻翼微张，头微仰，元气满满，明亮色调",
     "mouth corners pulled wide to the ears, a full row of teeth showing, fine creases at the eye "
     "corners, nostrils slightly flared, chin lifted, bright high-key light"),
    ("giggle", "joy", "偷笑",
     "嘴角抿起上扬，脸颊鼓起，眼神狡黠，目光躲闪，手掌轻捂嘴，低饱和度色调",
     "lips pressed together and curled upward, cheeks puffed, sly eyes flicking aside, one hand "
     "loosely covering the mouth, low-saturation grade"),
    ("shy_smile", "joy", "害羞笑",
     "嘴角轻扬，脸颊泛红，耳朵发红，头微低，眼神低垂，睫毛轻颤，柔和柔光",
     "mouth corners lifted gently, cheeks flushed, ears red, chin dipped, gaze lowered, lashes "
     "trembling, soft diffused light"),
    ("tsundere_smirk", "joy", "傲娇冷笑",
     "嘴角单侧上扬，眉峰微挑，眼神轻蔑，下颌微抬，侧脸角度，冷色调光影",
     "one mouth corner lifted, one brow arched, dismissive eyes, chin raised, three-quarter face, "
     "cool-toned light"),
    ("soft_smile", "joy", "温柔浅笑",
     "嘴角轻弯，眼尾下垂带暖意，瞳孔柔和，目光平视，周身有柔光晕，暖色调",
     "mouth corners curved softly, outer eye corners lowered and warm, pupils gentle, gaze level, "
     "faint halo of light around the head, warm tone"),
    ("doting_smile", "joy", "宠溺笑",
     "嘴角弯成弧形，眼尾带笑意，瞳孔温柔，目光注视前方，暖黄色光影",
     "mouth curved into an arc, warmth at the eye corners, gentle pupils, gaze straight ahead, "
     "warm yellow light"),
    ("smug_smile", "joy", "得意笑",
     "嘴角上扬，挑眉，眼神得意，头微抬，双手抱胸，高光打在面部",
     "mouth corners up, brows raised, smug eyes, chin slightly lifted, arms folded across the "
     "chest, highlight landing on the face"),
    ("heart_flutter", "joy", "心动羞涩",
     "瞳孔放大发亮，眼尾泛粉，嘴角不自觉轻扬，视线慌忙移开，耳尖通红，暖柔逆光",
     "pupils wide and bright, pink at the outer eye corners, mouth corners lifting on their own, "
     "gaze darting away, ear tips bright red, warm soft backlight"),
    ("teasing", "joy", "戏谑玩味",
     "单边眉峰轻挑，嘴角斜向上勾起，眼神慵懒带玩味，头部微侧，冷调柔光",
     "one brow lightly arched, one mouth corner hooked up at an angle, lazy playful eyes, head "
     "tilted to one side, cool soft light"),
    ("comforting", "joy", "温柔安抚",
     "眉眼舒展平缓，目光柔和直视，嘴角浅浅放平带暖意，肢体放松，大面积暖漫射光",
     "brows and eyes smoothed level, gaze soft and direct, mouth corners flattened with warmth, "
     "shoulders relaxed, broad warm diffused light"),
    ("head_pat", "joy", "宠溺摸头",
     "嘴角弯成弧形，眼神温柔，目光注视下方，手抬起，暖黄色光影",
     "mouth curved into an arc, tender eyes, gaze lowered, one hand raised, warm yellow light"),
    ("wink", "joy", "调皮眨眼",
     "单眼眨动，嘴角上扬，眼神狡黠，头微歪，暖色调光影",
     "one eye winks shut, mouth corner lifted, sly eyes, head tilted, warm toned light"),
    ("scheming_smile", "joy", "腹黑笑",
     "嘴角单侧上扬，眼神深邃带算计，眉峰微挑，冷色调",
     "one mouth corner lifted, deep calculating eyes, brow arched, cool tone"),
    ("tender_gaze", "joy", "温柔注视",
     "眼神柔和，瞳孔明亮，嘴角轻扬，目光注视前方，暖光",
     "soft eyes, bright pupils, mouth corner faintly lifted, gaze straight ahead, warm light"),
    ("expectant", "joy", "期待睁眼",
     "眼睛睁大，瞳孔明亮，眼神期待，嘴角上扬，头微抬，暖色调",
     "eyes widened, pupils bright, expectant gaze, mouth corners up, chin slightly lifted, "
     "warm tone"),
    ("contented_sigh", "joy", "满足喟叹",
     "嘴角弯成弧形，眼神满足，头微仰，呼出一口气，柔和光影",
     "mouth curved into an arc, satisfied eyes, chin tipped up, a slow breath released, "
     "soft light"),
    ("sly_grin", "joy", "狡黠坏笑",
     "双眼弯起，眼珠滴溜溜转，嘴角大幅度单边上扬，鼻尖轻皱，暖调侧光",
     "eyes curved upward, eyeballs darting, one mouth corner pulled up wide, nose bridge lightly "
     "wrinkled, warm side light"),

    # ── 二、悲伤情绪类 ────────────────────────────────────────────────
    ("bitter_smile", "sad", "苦笑",
     "嘴角扯出僵硬弧度，眉头微蹙，眼神无奈，眼底带疲惫，面部肌肉紧绷，低饱和色调",
     "mouth corners dragged into a stiff arc, brows faintly knitted, helpless eyes, tired look "
     "under the eyes, facial muscles tight, low-saturation grade"),
    ("aggrieved_pout", "sad", "委屈瘪嘴",
     "嘴角下撇，下唇外翻，眼眶泛红，鼻头微红，头微低，眼神委屈，柔和阴影",
     "mouth corners pulled down, lower lip pushed out, eye rims red, nose tip pink, chin dipped, "
     "aggrieved gaze, soft shadow"),
    ("quiet_sob", "sad", "小声抽泣",
     "嘴角下撇，泪珠挂睫，鼻翼翕动，肩膀微抖，头微低，冷色调",
     "mouth corners down, tears hanging on the lashes, nostrils quivering, shoulders shaking "
     "faintly, chin dipped, cool tone"),
    ("loud_cry", "sad", "放声大哭",
     "嘴巴大张，眼泪直流，眉头紧锁，肩膀剧烈抖动，头微仰，高对比度光影",
     "mouth wide open, tears streaming down, brows locked tight, shoulders shaking hard, chin "
     "tipped up, high-contrast light"),
    ("held_tears", "sad", "隐忍落泪",
     "嘴角抿紧，眼眶泛红，泪珠在眼眶打转，眼神倔强，下颌紧绷，侧光",
     "lips pressed tight, eye rims red, tears welling and circling the eyes, stubborn gaze, jaw "
     "clenched, side light"),
    ("weeping", "sad", "啜泣",
     "嘴角微颤，泪珠滑落脸颊，鼻头通红，眼神低垂，低饱和色调",
     "mouth trembling faintly, a tear sliding down the cheek, nose tip bright red, gaze lowered, "
     "low-saturation grade"),
    ("dejected", "sad", "失落低头",
     "头微低，眼神黯淡，嘴角下撇，肩膀微垂，低饱和色调",
     "chin dipped, eyes dull, mouth corners down, shoulders slackened, low-saturation grade"),
    ("wistful_sigh", "sad", "怅然叹气",
     "眉眼松弛下垂，嘴角下撇，双目放空，缓缓吐出一口气，低饱和灰调柔光",
     "brows and eyelids sagging, mouth corners down, gaze unfocused into the distance, a slow "
     "breath let out, low-saturation grey soft light"),

    # ── 三、愤怒鄙夷类 ────────────────────────────────────────────────
    ("fake_smile", "anger", "假笑",
     "嘴角上扬无笑意，眼神空洞，苹果肌僵硬，眉峰平直，面部表情不自然，冷光",
     "mouth corners lifted with warmth absent from the eyes, hollow gaze, apple cheeks stiff, "
     "brows flat and level, an unnatural set to the whole face, cold light"),
    ("furious_glare", "anger", "愤怒瞪眼",
     "眉头倒竖，眼睛圆睁，瞳孔收缩，鼻翼扩张，咬牙切齿，面部青筋微露，冷硬光影",
     "brows drawn steeply down, eyes wide, pupils narrowed, nostrils flared, teeth clenched, "
     "veins faintly raised at the temple, cold hard light"),
    ("roar", "anger", "暴躁怒吼",
     "嘴巴大张，眉头紧锁，眼神凶狠，头发微炸，拳头紧握，强烈明暗对比",
     "mouth wide open, brows locked, ferocious eyes, hair slightly dishevelled, fists clenched, "
     "strong chiaroscuro"),
    ("sullen_frown", "anger", "愠怒皱眉",
     "眉峰凸起，嘴角下撇，眼神不悦，下颌紧绷，面部肌肉僵硬，侧光",
     "brows pushed up into a ridge, mouth corners down, displeased eyes, jaw tight, facial "
     "muscles stiff, side light"),
    ("cold_sneer", "anger", "冷笑嘲讽",
     "嘴角单侧上扬，眼神轻蔑，眉峰微挑，下颌微抬，冷色调",
     "one mouth corner lifted, contemptuous eyes, brow arched, chin raised, cool tone"),
    ("disdain", "anger", "不屑撇嘴",
     "嘴角下撇，眉峰上挑，眼神不屑，头微侧，低饱和光影",
     "mouth corners down, brow tips raised, disdainful eyes, head turned slightly, "
     "low-saturation light"),
    ("irritated", "anger", "烦躁不耐",
     "眉峰持续下压，眼皮不耐烦半耷拉，嘴角向下紧绷，鼻翼微蹙，硬冷侧光",
     "brows pressing down steadily, eyelids half lowered with impatience, mouth corners tight and "
     "pulled down, nostrils pinched, hard cold side light"),
    ("side_glance", "anger", "轻蔑斜睨",
     "头部侧偏，眼睛斜向上瞟，嘴角下撇，眉峰下压，冷调分割光影",
     "head turned to one side, eyes sliding up at an angle, mouth corners down, brows pressed low, "
     "cold split light"),

    # ── 四、惊讶茫然类 ────────────────────────────────────────────────
    ("surprised", "shock", "惊讶瞪眼",
     "眉毛上扬，眼睛圆睁，嘴巴微张呈“O”型，瞳孔放大，眼神茫然，顶光",
     "brows lifted, eyes round, mouth slightly open into an O, pupils wide, stunned gaze, "
     "overhead light"),
    ("stunned_vacant", "shock", "错愕失神",
     "眼睛睁大，眼神空洞，嘴巴微张，面部表情呆滞，头微歪，柔和阴影",
     "eyes widened, gaze empty, mouth slightly open, face slack and blank, head tilted, "
     "soft shadow"),
    ("shocked_hand", "shock", "震惊捂嘴",
     "眼睛圆睁，瞳孔放大，手捂嘴，身体微僵，眼神震惊，高对比度",
     "eyes round, pupils wide, one hand covering the mouth, body frozen, shocked gaze, "
     "high contrast"),
    ("surprise_brow", "shock", "意外挑眉",
     "眉峰上扬，眼睛微睁，嘴角微张，眼神意外，柔和光影",
     "brows lifted, eyes slightly wide, mouth corners parted, taken-aback gaze, soft light"),
    ("blank_stare", "shock", "茫然发呆",
     "眼神涣散，嘴巴微张，头微低，瞳孔失焦，面部无表情，低饱和色调",
     "gaze scattered, mouth slightly open, chin dipped, pupils unfocused, face slack and flat, "
     "low-saturation grade"),

    # ── 五、冷淡疲惫类 ────────────────────────────────────────────────
    ("cold_flat", "cold", "高冷面无表情",
     "嘴角平直，眉头舒展，眼神淡漠，下颌线清晰，面部无多余表情，冷色调",
     "mouth line flat, brows smooth, indifferent eyes, jawline crisp, face free of extra "
     "expression, cool tone"),
    ("languid", "cold", "慵懒淡漠",
     "眼皮半耷拉，眼神慵懒，嘴角平直，头微歪，周身散发慵懒气息，暖光",
     "eyelids half lowered, languid eyes, mouth line flat, head tilted, an air of indolence, "
     "warm light"),
    ("aloof", "cold", "疏离冷漠",
     "眼神冰冷，嘴角平直，眉头微蹙，下颌微抬，侧脸角度，冷硬光影",
     "ice-cold eyes, mouth line flat, brows faintly knitted, chin raised, three-quarter face, "
     "cold hard light"),
    ("yawn", "cold", "困倦打哈欠",
     "嘴巴大张，眼皮耷拉，眼神惺忪，眼角泛红，头微仰，柔和暖光",
     "mouth wide open in a yawn, eyelids drooping, sleepy eyes, eye corners reddened, chin "
     "tipped up, soft warm light"),
    ("tired_eyes", "cold", "疲惫耷拉眼",
     "眼皮下垂，眼神疲惫，眼袋明显，嘴角下撇，头微低，低饱和色调",
     "upper eyelids drooping, tired eyes, visible eye bags, mouth corners down, chin dipped, "
     "low-saturation grade"),
    ("drowsy_squint", "cold", "困倦眯眼",
     "眼皮半阖，眼球无神，眼下暗沉，嘴角松弛下垂，脑袋微微歪斜，低饱和柔光，氛围感昏沉",
     "eyelids half shut, listless eyeballs, dark shadows under the eyes, mouth corners slack and "
     "down, head tilted slightly, low-saturation soft light, a heavy hazy atmosphere"),
    ("lazy_brow", "cold", "慵懒挑眉",
     "眼皮半耷拉，仅眉峰缓慢上挑，眼神漫不经心，嘴角平直松弛，暖调平铺光",
     "eyelids half lowered, only the brows rising slowly, indifferent eyes, mouth slack and flat, "
     "warm flat light"),
    ("half_asleep", "cold", "慵懒犯困",
     "双眼眯成细线，眼皮沉重盖住半瞳，嘴角松弛微张，暖黄昏暗床头光",
     "eyes narrowed to thin lines, heavy lids covering half the pupils, mouth slack and slightly "
     "open, warm dim bedside light"),

    # ── 六、坚定决绝类 ────────────────────────────────────────────────
    ("determined", "firm", "坚定眼神",
     "眼神锐利，眉头舒展，嘴角抿紧，下颌微抬，目光平视前方，强烈明暗对比",
     "eyes sharp, brows smooth, lips pressed tight, chin raised, gaze level and forward, "
     "strong chiaroscuro"),
    ("resolute_frown", "firm", "决绝皱眉",
     "眉头紧锁，眼神决绝，嘴角抿成直线，下颌紧绷，侧光",
     "brows locked, resolute eyes, mouth pressed into a straight line, jaw tight, side light"),
    ("stubborn", "firm", "倔强不服输",
     "眉头微锁，下颌用力绷紧，嘴角抿成直线，眼神直视带韧劲，硬侧光",
     "brows slightly locked, jaw braced hard, mouth a straight line, gaze direct and tough, "
     "hard side light"),

    # ── 七、复杂细腻情绪类 ────────────────────────────────────────────
    ("guilty_dodge", "complex", "心虚躲闪",
     "眼神飘忽不敢对视，视线向下偏移，嘴角局促抿紧，耳根泛红，肩膀拘谨收紧，弱冷侧光",
     "gaze shifty and avoiding contact, eyes dropped and shifted aside, mouth corners tight and "
     "small, ear roots reddened, shoulders drawn in, weak cold side light"),
    ("anxious", "complex", "忐忑不安",
     "眉头轻皱，眼珠左右乱转，指尖无意识攥紧，嘴角紧绷，面部轻微紧绷，低对比度灰调光影",
     "brows faintly knitted, eyeballs darting left and right, fingertips clenched unconsciously, "
     "mouth corners tight, face faintly strained, low-contrast grey light"),
    ("panicked", "complex", "慌张无措",
     "双眼慌乱睁大，嘴巴微张，眉头紧蹙，手脚轻微僵硬，面部紧绷，高对比冷光",
     "eyes wide and flustered, mouth slightly open, brows tightly knitted, hands and feet stiff, "
     "face tight, high-contrast cold light"),
    ("nostalgic", "complex", "怀念怅然",
     "目光放空望向远方，嘴角淡淡下撇，眉头轻蹙，眼底淡淡朦胧雾气，低饱和暖灰调",
     "gaze emptied into the distance, mouth corners faintly down, brows lightly knitted, a haze of "
     "mist behind the eyes, low-saturation warm grey grade"),
    ("wary", "complex", "警惕戒备",
     "双眼微眯收紧，瞳孔缩小，眉头下压，下颌紧绷，嘴角平直紧绷，冷硬侧逆光",
     "eyes narrowed and tightened, pupils shrunk, brows pressed down, jaw tight, mouth line flat "
     "and tense, cold hard side-back light"),
    ("forced_calm", "complex", "故作镇定",
     "眉眼强行放平，嘴角刻意抿直，眼底藏慌乱，下颌用力收紧，明暗分割强烈的硬光",
     "brows and eyes forced level, mouth deliberately pressed straight, panic held behind the "
     "eyes, jaw clamped, hard split light"),
    ("timid", "complex", "胆怯缩肩",
     "双眼半睁下垂，眼眶微红，嘴角抿紧向下，肩膀下意识耸起，冷调弱光",
     "eyes half open and drooping, eye rims faintly red, mouth pressed down, shoulders hunched up "
     "unconsciously, cool weak light"),
    ("relieved", "complex", "释然释怀",
     "眉头彻底舒展，嘴角平缓上扬，瞳孔松弛柔和，全身放松，通透暖白光",
     "brows fully smoothed, mouth corners rising gently, pupils relaxed and soft, the whole body "
     "loosened, clear warm white light"),
    ("awkward", "complex", "尴尬抠手",
     "眼神左右躲闪，嘴角僵硬扯出假弧度，脸颊发烫泛红，低饱和灰蒙蒙色调",
     "gaze dodging left and right, mouth pulled into a stiff fake arc, cheeks hot and flushed, "
     "low-saturation hazy grey grade"),
)

# 通用增效词：表格末尾那行"光影风格词"，可自由替换、叠加到任意一条上
LIGHT_STYLES: tuple[tuple[str, str], ...] = (
    ("warm_diffuse", "暖黄漫射光", "warm yellow diffused light"),
    ("soft_back", "柔光逆光", "soft backlight"),
    ("window_sunset", "窗边落日柔光", "soft sunset light through a window"),
    ("cream_halo", "奶油柔和光晕", "creamy soft halo of light"),
    ("warm_side", "暖调侧光", "warm side light"),
    ("cold_blue_side", "冷蓝侧光", "cold blue side light"),
    ("cold_hard_top", "冷硬顶光", "cold hard overhead light"),
    ("teal_shadow", "青灰阴影", "teal-grey shadow"),
    ("split_chiaroscuro", "分割明暗冷光", "split chiaroscuro cold light"),
    ("cold_hard_back", "冷硬侧逆光", "cold hard side-back light"),
    ("low_sat_grey", "低饱和灰调", "low-saturation grey grade"),
)

_GROUP_CN = dict(GROUPS)
_LIGHT = {k: (cn, en) for k, cn, en in LIGHT_STYLES}
_INDEX = {it[0]: it for it in ITEMS}


def groups() -> list[dict]:
    """分组清单 + 每组条数（前端做标签页用）。"""
    cnt: dict[str, int] = {}
    for it in ITEMS:
        cnt[it[1]] = cnt.get(it[1], 0) + 1
    return [{"key": g, "name": cn, "count": cnt.get(g, 0)} for g, cn in GROUPS]


def item_dict(it: tuple) -> dict:
    key, group, cn, formula, en = it
    return {"key": key, "group": group, "group_cn": _GROUP_CN.get(group, ""),
            "cn": cn, "formula": formula, "en": en}


def catalog(q: str = "") -> dict:
    """整库或按关键词过滤（匹配中文标签 / 中文公式 / 英文串）。"""
    kw = (q or "").strip().lower()
    rows = [item_dict(it) for it in ITEMS]
    if kw:
        rows = [r for r in rows
                if kw in r["cn"].lower() or kw in r["formula"].lower() or kw in r["en"].lower()]
    return {
        "groups": groups(),
        "items": rows,
        "lights": [{"key": k, "cn": cn, "en": en} for k, cn, en in LIGHT_STYLES],
        "total": len(ITEMS),
    }


def slot_of(key: str) -> int:
    """条目在库里的序号（1 起），当作锚点图的「槽位号」。

    【#384】原来是 `_LIB_SLOT.get(lib, {}).get(key, 90 + i)`——expr_lib 不在槽位表里，
    于是每条都落到 `90 + i`，i 又是**本次任务内**的循环下标：第一批永远是 90，
    第二批第 3 条是 92…… 结果同一角色不同表情共用同一个槽位号，
    文件名 `..._64_90_0000X_.png` 长得一样，seed 派生也撞在一起（本该"一条一个钉住的 seed"）。
    改成按库内固定序号取，59 条各占一个号，跨任务稳定。
    """
    for n, it in enumerate(ITEMS, start=1):
        if it[0] == key:
            return n
    return 0


def en_of(key: str, light: str = "") -> str:
    """取一条的英文串；`light` 给了就先摘掉原串里的光影段再换上新的。

    做法是保守的：只按 `, ` 切段、命中 LIGHT 表里的英文或已知光位词才丢，
    宁可留一点原文，也不要把表情段一起扔了。
    """
    it = _INDEX.get(key)
    if not it:
        return ""
    body = it[4]
    if not light or light not in _LIGHT:
        return body
    drop = {en for _k, _cn, en in LIGHT_STYLES}
    parts = [p.strip() for p in body.split(", ")]
    kept = [p for p in parts if p not in drop]
    return ", ".join(kept + [_LIGHT[light][1]])


def cn_of(key: str) -> str:
    it = _INDEX.get(key)
    return it[2] if it else ""


def formula_of(key: str) -> str:
    it = _INDEX.get(key)
    return it[3] if it else ""