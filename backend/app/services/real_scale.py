"""实物比例锚库（#318）。

问题：资产出图/首帧出图时，"这东西多大"完全靠模型先验 —— 同一句 "a pocket watch"
可能画成 5cm，也可能画成 25cm；人物经常被画成 5 头身或 10 头身；场景里的门画成
1.2m 或 3m，跟人站一起立刻穿帮。用户的要求是：**先从真实世界取数，给每类常用
物品/场景/人物设定正常比例边界，再把这些边界写进生成与质检**。

数据来源（全部是公开标准 / 权威资料，见 docs/real_world_scale_anchors.md）：
- 人体比例：Wikipedia "Body proportions"（平均 7.5 头身，理想 8 头身）、
  Richer 7.5 头身法、Mather 2010（4789 名男性实测头高/身高 ≈ 0.13）；
  清华大学出版社《时装画的人体比例》（成人 7~7.5 头长）。
- 纸品：ISO 216（A4 210×297mm、A5 148×210mm）。
- 证件：GA 458-2013《居民身份证质量要求》（85.60×54.00×1.00mm）。
- 建筑/家具：JGJ 367-2015《住宅室内装饰装修设计规范》（灯具底距地 ≥2.10m）、
  GB 50352《民用建筑统一设计标准》、GB/T 3328-2016《家具 床类主要尺寸》、
  地方标准门洞优先尺寸（2100/2200/2300mm）、卧室基本家具尺寸表
  （单人床 2000×800×450、双人床 2000×1500×450、书桌 900~1200×500~600×700~800）。
- 器物：故宫藏品实测（金丝眼镜镜片 4.3×3.2cm、眼镜盒长 14cm；怀表直径 6cm 大表）、
  常见商品标注（怀表表径 4.5~4.7cm、厚度 1.0~1.2cm）。

用法（三个入口，都是纯函数，不碰 DB，不联网）：
- `object_clause(text)`   道具板 / 首帧道具句，返回英文尺度句；
- `scene_clause(text)`    场景板 / 空镜首帧，返回建筑尺度句；
- `person_clause()`       角色三视图 / 全身镜，返回人体比例句；
- `bounds_cm(text)`       质检用：返回 (下限, 上限)，拿 VL 报的占身高比例反推。

所有数值单位统一用 cm（场景内部的 m 在句子里换算）。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, asdict
from pathlib import Path


# ── 人体比例（#318）────────────────────────────────────────────────────────
# 成人平均 7.5 头身（Richer / Wikipedia），实测范围 6.5~8.5 头身（Mather 2010：
# 头高/身高 0.097~0.153）。肩宽约 2 个头宽（男性略宽），手臂约 3 头长，
# 手长约等于脸长（下巴到发际线）。这些是"正常人"的边界，超出就是生成失真。
PERSON = {
    "heads_tall": (6.5, 8.5),        # 正常成人（写实）；7.5 为均值，8 为理想
    "heads_typical": 7.5,
    "head_height_ratio": (0.097, 0.153),   # 头高/身高（Mather 2010 实测区间）
    "shoulder_width_heads": (1.8, 2.4),    # 肩宽 = N 个头宽
    "arm_length_heads": (2.8, 3.2),        # 指尖到肩峰
    "hand_length_ratio": (0.10, 0.115),    # 手长/身高（≈18~20cm / 1.75m）
    "foot_length_ratio": (0.14, 0.16),     # 脚长/身高
    "adult_height_cm": (150, 195),         # 成年东亚/通用正常身高区间
}

# 这些风格本来就该夸张，不注入写实人体比例（chibi 是 3~4 头身）
STYLIZED_PRESETS = {"chibi_q", "blind_box", "plush_toy", "clay_stopmotion",
                    "pixel_art", "voxel", "low_poly"}


@dataclass(frozen=True)
class Anchor:
    id: str
    kind: str            # object / scene
    zh: tuple[str, ...]
    en: tuple[str, ...]
    lo: float            # 最长边下限 cm
    hi: float            # 最长边上限 cm
    typ: float           # 典型值 cm
    hint: str            # 尺度参照（"一只手平放"那种人话）
    src: str

    def as_dict(self) -> dict:
        d = asdict(self)
        d["zh"] = list(self.zh)
        d["en"] = list(self.en)
        # 尺寸统一 1 位小数：内置表里有英寸/毫米换算来的值（25.4 直乘会留
        # 24.383999999999997 这种尾巴），配置页的 number input 会原样显示成浮点噪声。
        for k in ("lo", "hi", "typ"):
            try:
                d[k] = round(float(d[k]), 1)
            except Exception:
                pass
        return d


# ── 常用物品（最长边，cm）──────────────────────────────────────────────────
OBJECTS: tuple[Anchor, ...] = (
    # 手持小物 —— 一只手能完全握住
    Anchor("phone", "object", ("手机", "智能手机", "电话机", "移动电话"),
           ("smartphone", "mobile phone", "cell phone", "iphone"), 14, 17, 15.9,
           "a slab no longer than one hand, one-hand grip", "常见旗舰机 15.9×7.5×0.8cm"),
    Anchor("pocket_watch", "object", ("怀表", "挂表"),
           ("pocket watch", "fob watch"), 4.0, 5.6, 4.7,
           "coin-sized, lies flat in the palm", "商品标注表径 4.5~4.7cm；故宫大表 6cm"),
    Anchor("wrist_watch", "object", ("手表", "腕表"),
           ("wristwatch", "wrist watch", "watch on the wrist"), 3.5, 4.6, 4.0,
           "case smaller than a matchbox", "男表表径 38~44mm"),
    Anchor("id_card", "object", ("身份证", "银行卡", "门禁卡", "工牌", "证件卡", "卡片"),
           ("id card", "credit card", "bank card", "access card", "badge"), 8.0, 9.0, 8.56,
           "standard card, fits in a wallet slot", "GA 458-2013：85.60×54.00mm"),
    Anchor("a4_sheet", "object", ("a4纸", "a4", "打印纸", "文件纸"),
           ("a4 sheet", "a4 paper", "printed sheet"), 29.0, 30.0, 29.7,
           "one sheet, held in two hands", "ISO 216：210×297mm"),
    Anchor("a5_sheet", "object", ("a5", "a5纸", "a5本"),
           ("a5 sheet", "a5 paper"), 20.5, 21.5, 21.0,
           "half of an A4, one hand spans it", "ISO 216：148×210mm"),
    Anchor("paper_note", "object", ("纸条", "便签", "票据", "车票", "receipt", "小票"),
           ("note", "receipt", "ticket stub", "slip of paper"), 7.0, 15.0, 10.0,
           "palm-sized slip", "常见票据 8~14cm"),
    Anchor("envelope", "object", ("信封",), ("envelope",), 11.0, 23.0, 22.0,
           "fits in one hand, addressed on the front", "C5 162×229mm / DL 110×220mm"),
    Anchor("document_folder", "object", ("档案袋", "文件袋", "卷宗", "档案盒", "文件夹"),
           ("document folder", "file folder", "case file", "archive box"), 22.0, 34.0, 31.0,
           "holds A4 sheets flat, carried under one arm", "A4 档案袋约 24×33cm"),
    Anchor("book", "object", ("书", "书本", "簿", "册", "笔记本"),
           ("book", "notebook", "ledger"), 14.0, 27.0, 21.0,
           "one hand holds it open", "32开 13×18.4cm / 16开 18.4×26cm"),
    Anchor("key", "object", ("钥匙",), ("key", "keys"), 5.0, 7.5, 6.0,
           "fits between two fingers", "常见 5~7cm"),
    Anchor("lighter", "object", ("打火机",), ("lighter",), 7.0, 8.6, 8.0,
           "smaller than a palm", "标准砂轮打火机 8.0×2.5cm"),
    Anchor("pen", "object", ("钢笔", "圆珠笔", "笔", "铅笔"),
           ("pen", "ballpoint", "pencil"), 12.0, 15.5, 14.0,
           "spans a palm and a bit more", "常见 13~15cm"),
    Anchor("glasses", "object", ("眼镜", "墨镜", "老花镜"),
           ("glasses", "spectacles", "sunglasses"), 12.5, 15.5, 14.0,
           "temple arms about the width of a face", "故宫藏品：镜片 4.3×3.2cm、盒长 14cm"),
    Anchor("wallet", "object", ("钱包", "皮夹"), ("wallet", "billfold"), 9.5, 12.5, 11.0,
           "fits in a back pocket", "常见 11×9cm"),
    Anchor("cash_note", "object", ("钞票", "现金", "纸币", "人民币"),
           ("banknote", "cash", "bank note"), 12.0, 16.5, 15.5,
           "fits in a palm, folds once", "百元钞 155×77mm"),
    Anchor("photo_print", "object", ("照片", "相片", "合影"),
           ("photo print", "photograph", "snapshot"), 9.0, 16.0, 15.2,
           "6-inch print, one hand holds it", "6寸 10.2×15.2cm"),
    Anchor("medicine_bottle", "object", ("药瓶", "药盒", "试剂瓶"),
           ("medicine bottle", "pill bottle", "vial"), 5.0, 11.0, 8.0,
           "fits in a fist", "常见 5~10cm"),
    Anchor("flashlight", "object", ("手电筒", "电筒"), ("flashlight", "torch"), 12.0, 22.0, 16.0,
           "one-hand grip, forearm length", "常见 12~20cm"),
    Anchor("camera", "object", ("相机", "单反", "摄像机"),
           ("camera", "dslr", "camcorder"), 12.0, 20.0, 14.0,
           "two hands, hangs from a strap", "机身宽 12~15cm"),
    Anchor("phone_charger", "object", ("充电器", "充电宝", "移动电源"),
           ("power bank", "charger"), 9.0, 16.0, 14.0, "pocket-sized block", "常见 10000mAh 14×7cm"),
    Anchor("cigarette", "object", ("香烟", "烟",), ("cigarette",), 7.5, 9.0, 8.4,
           "shorter than a finger", "标准 84mm"),
    Anchor("umbrella_fold", "object", ("折叠伞", "雨伞"),
           ("folding umbrella", "umbrella"), 24.0, 34.0, 30.0,
           "fits in a bag, forearm length when folded", "三折伞收纳 25~33cm"),
    Anchor("umbrella_long", "object", ("长柄伞", "直柄伞"),
           ("long umbrella", "stick umbrella"), 78.0, 100.0, 90.0,
           "reaches from ground to chest", "长柄伞 80~100cm"),
    Anchor("knife", "object", ("菜刀", "厨刀", "刀"),
           ("kitchen knife", "cleaver", "knife"), 25.0, 34.0, 30.0,
           "blade spans a hand and a half", "中式菜刀约 30cm"),
    Anchor("dagger", "object", ("匕首", "短刀", "军刺"),
           ("dagger", "combat knife"), 18.0, 32.0, 25.0,
           "forearm length", "常见 20~30cm"),
    Anchor("pistol", "object", ("手枪", "配枪", "警枪"),
           ("pistol", "handgun", "revolver"), 16.0, 22.0, 19.0,
           "one-hand weapon, about a forearm", "常见 17~20cm"),
    Anchor("rifle", "object", ("步枪", "长枪", "狙击枪"),
           ("rifle", "shotgun", "sniper rifle"), 70.0, 120.0, 95.0,
           "long arm, taller than the torso is long", "常见 75~110cm"),
    Anchor("baton", "object", ("警棍", "甩棍", "棍"),
           ("baton", "nightstick"), 45.0, 65.0, 55.0,
           "forearm to elbow length, hangs from a belt", "伸缩警棍 50~60cm"),
    Anchor("handcuffs", "object", ("手铐",), ("handcuffs",), 8.0, 12.0, 9.0,
           "two rings around a wrist", "标准 8~10cm"),
    Anchor("steel_pipe", "object", ("钢管", "铁管", "水管"),
           ("steel pipe", "pipe", "iron pipe"), 60.0, 300.0, 100.0,
           "club-like, thicker than a wrist", "直径 2~6cm，手持段 60~120cm"),
    Anchor("brick", "object", ("砖", "砖头", "红砖"),
           ("brick",), 22.0, 25.0, 24.0, "one hand, heavier than it looks",
           "标准砖 240×115×53mm"),
    Anchor("shovel", "object", ("铁锹", "铲子", "镐"),
           ("shovel", "spade", "pickaxe"), 90.0, 130.0, 110.0,
           "from ground to chest when stood on end", "总长 100~120cm"),
    Anchor("suitcase", "object", ("行李箱", "拉杆箱", "箱子"),
           ("suitcase", "luggage", "carry-on"), 45.0, 75.0, 55.0,
           "knee-high, rolls beside a person", "20寸 55×35×23cm"),
    Anchor("backpack", "object", ("背包", "双肩包", "书包"),
           ("backpack", "rucksack"), 38.0, 52.0, 45.0,
           "covers the back from shoulders to waist", "常见 45×30×15cm"),
    Anchor("briefcase", "object", ("公文包", "手提包", "手提袋"),
           ("briefcase", "handbag", "tote bag"), 28.0, 42.0, 38.0,
           "A4 fits inside, carried in one hand", "常见 38×28cm"),
    Anchor("bucket", "object", ("水桶", "桶"), ("bucket", "pail"), 26.0, 38.0, 32.0,
           "knee-high", "常见 30cm 高"),
    Anchor("extinguisher", "object", ("灭火器",), ("fire extinguisher",), 45.0, 62.0, 55.0,
           "from floor to mid-thigh", "4kg 手提式约 50~60cm"),
    Anchor("helmet", "object", ("安全帽", "头盔"), ("hard hat", "helmet"), 24.0, 32.0, 28.0,
           "fits over a head", "常见 25~30cm"),
    Anchor("walkie_talkie", "object", ("对讲机",), ("walkie talkie", "radio"), 9.0, 14.0, 12.0,
           "fits in a palm", "常见 10~13cm"),
    Anchor("binoculars", "object", ("望远镜",), ("binoculars",), 11.0, 19.0, 15.0,
           "two fists wide", "常见 12~18cm"),
    Anchor("microphone", "object", ("话筒", "麦克风"), ("microphone", "mic"), 14.0, 22.0, 18.0,
           "forearm length with the grip", "手持麦 15~20cm"),
    Anchor("cpu_tower", "object", ("主机", "电脑主机", "服务器"),
           ("pc tower", "desktop computer", "server"), 35.0, 60.0, 45.0,
           "sits under a desk, knee-high", "中塔机箱 45×20×45cm"),
    Anchor("laptop", "object", ("笔记本电脑", "笔记本电脑", "笔电"),
           ("laptop", "notebook computer"), 28.0, 38.0, 34.0,
           "width of a forearm and a half", "14寸 32×22cm"),
    Anchor("keyboard", "object", ("键盘",), ("keyboard",), 28.0, 46.0, 44.0,
           "wider than two hands", "全尺寸 44cm"),
    Anchor("mouse", "object", ("鼠标",), ("computer mouse", "mouse"), 9.0, 13.0, 11.0,
           "palm-sized", "常见 11cm"),
    Anchor("monitor", "object", ("显示器", "电脑屏幕"), ("monitor", "desktop screen"), 45.0, 70.0, 53.0,
           "arm's width, stands on a desk", "24寸 53×31cm"),
    Anchor("tv", "object", ("电视", "电视机"), ("television", "tv"), 80.0, 145.0, 123.0,
           "wider than a person's arm span at 55 inch", "55寸 123×71cm"),
    Anchor("fridge", "object", ("冰箱",), ("refrigerator", "fridge"), 170.0, 190.0, 180.0,
           "taller than a person", "高 170~190cm、宽 55~70cm（整体最大外形取高）"),
    Anchor("washing_machine", "object", ("洗衣机",),
           ("washing machine",), 82.0, 88.0, 85.0,
           "waist-high box", "常见 60×60×85cm（整体最大外形取高）"),
    Anchor("microwave", "object", ("微波炉",), ("microwave",), 45.0, 55.0, 50.0,
           "wider than a laptop", "常见 50×40cm"),
    Anchor("desk_lamp", "object", ("台灯",), ("desk lamp", "table lamp"), 30.0, 55.0, 45.0,
           "reaches from desk to shoulder height", "常见 40~50cm"),
    Anchor("chair", "object", ("椅子", "座椅", "凳子"),
           ("chair", "stool", "seat"), 42.0, 100.0, 90.0,
           "seat at knee height, back at waist", "座高 42~46cm、总高 80~95cm"),
    Anchor("table", "object", ("桌子", "餐桌", "办公桌", "书桌"),
           ("table", "desk"), 70.0, 240.0, 120.0,
           "tabletop at hip height", "高 70~78cm"),
    Anchor("bed", "object", ("床", "双人床", "单人床"), ("bed",), 190.0, 220.0, 200.0,
           "longer than a person is tall", "2000×1500mm（双人）/2000×800mm（单人）"),
    Anchor("wardrobe", "object", ("衣柜", "柜子", "立柜"),
           ("wardrobe", "closet", "cabinet"), 180.0, 240.0, 210.0,
           "taller than a person", "高 ≥180cm、深 55~65cm、多门款高到 240cm（整体最大外形取高）"),
    Anchor("sofa", "object", ("沙发",), ("sofa", "couch"), 120.0, 250.0, 180.0,
           "seat at knee height, back at waist", "双人 126~150cm / 三人 175~196cm"),
    Anchor("shelf", "object", ("货架", "书架", "架子"),
           ("shelf", "shelving", "rack"), 80.0, 220.0, 180.0,
           "taller than a person when full height", "高 180~200cm、深 40~60cm"),
    Anchor("trash_bin", "object", ("垃圾桶", "垃圾箱"),
           ("trash can", "bin", "dumpster"), 25.0, 120.0, 95.0,
           "indoor knee-high, outdoor waist-high", "室内 30cm / 户外 90~110cm"),
    Anchor("oil_drum", "object", ("油桶", "铁桶"), ("oil drum", "barrel"), 55.0, 95.0, 88.0,
           "waist-high cylinder", "200L 桶 高 88cm、直径 60cm"),
    Anchor("bicycle", "object", ("自行车", "单车"), ("bicycle", "bike"), 160.0, 190.0, 175.0,
           "wheel to wheel longer than a person", "常见 175×60×100cm"),
    Anchor("motorcycle", "object", ("摩托", "摩托车"), ("motorcycle", "motorbike"), 190.0, 230.0, 210.0,
           "longer than a person is tall", "常见 200~220cm"),
    Anchor("car", "object", ("汽车", "轿车", "小汽车"), ("car", "sedan", "sedan car"), 430.0, 520.0, 470.0,
           "4~5 m long, roof at chest height", "紧凑型 4.5~4.7m，宽 1.8m"),
    Anchor("van", "object", ("面包车", "商务车", "mpv"), ("van", "minivan", "mpv"), 460.0, 540.0, 500.0,
           "taller than a person", "长 4.8~5.3m、高 1.9~2.2m"),
    Anchor("bus", "object", ("公交车", "大巴", "客车"), ("bus", "coach"), 900.0, 1300.0, 1100.0,
           "three-storey length, taller than two people", "10~12m 长、3.0~3.2m 高"),
    Anchor("elevator", "object", ("电梯", "轿厢"), ("elevator", "lift"), 140.0, 220.0, 160.0,
           "fits two to four people standing", "轿厢 1.4×1.6×2.3m"),
)


# ── 场景尺度（内部统一 m，输出时换算）──────────────────────────────────────
SCENES: tuple[Anchor, ...] = (
    Anchor("home", "scene", ("家", "住宅", "公寓", "卧室", "客厅", "厨房", "卫生间"),
           ("apartment", "home interior", "living room", "bedroom"), 240, 330, 280,
           "ceiling 2.4-3.3 m, door 2.1 m", "GB 50096/JGJ 367：净高 ≥2.4m，门 2.1m"),
    Anchor("office", "scene", ("办公室", "写字楼", "会议室"),
           ("office", "meeting room"), 260, 320, 290,
           "ceiling 2.6-3.2 m, door 2.1 m", "办公室净高 2.6~3.0m"),
    Anchor("warehouse", "scene", ("仓库", "厂房", "车间", "废仓"),
           ("warehouse", "factory floor", "workshop"), 400, 900, 600,
           "ceiling 4-9 m, roller door 3-5 m", "工业厂房层高 4~8m"),
    Anchor("classroom", "scene", ("教室", "学校", "课堂"),
           ("classroom", "lecture hall"), 300, 380, 330,
           "ceiling 3.0-3.8 m, desk 0.75 m", "教室净高 3.0~3.6m"),
    Anchor("hospital", "scene", ("医院", "病房", "走廊", "诊室"),
           ("hospital", "ward", "clinic corridor"), 260, 320, 290,
           "ceiling 2.6-3.2 m, corridor 2.4-3 m wide", "医疗建筑走廊净宽 ≥2.4m"),
    Anchor("police", "scene", ("警局", "审讯室", "派出所", "拘留室"),
           ("police station", "interrogation room"), 260, 320, 280,
           "ceiling 2.6-3.0 m, table 0.75 m", "审讯室常见 3×4m"),
    Anchor("street", "scene", ("街道", "马路", "巷子", "路口", "人行道"),
           ("street", "road", "alley", "sidewalk"), 300, 1200, 900,
           "lane 3-3.5 m wide, kerb 0.15 m", "城市次干道 3.0~3.5m 车道"),
    Anchor("subway", "scene", ("地铁", "车厢", "站台"),
           ("subway", "metro car", "platform"), 280, 400, 380,
           "car 2.8-3 m wide, 3.8 m tall", "B型车宽 2.8m、高 3.8m"),
    Anchor("car_interior", "scene", ("车内", "驾驶室", "车厢内"),
           ("car interior", "cabin"), 120, 160, 140,
           "cabin 1.4 m wide, roof 1.2 m above seat", "轿车内宽约 1.4m"),
    Anchor("prison", "scene", ("监狱", "牢房", "看守所"),
           ("prison cell", "jail"), 260, 340, 300,
           "ceiling 3 m, cell 3×4 m", "监室常见 3×4m、净高 3m"),
    Anchor("temple", "scene", ("寺庙", "大殿", "祠堂"),
           ("temple hall", "shrine"), 400, 1200, 700,
           "hall 5-12 m high, columns 0.4-0.6 m across", "古建大殿 7~12m"),
    Anchor("old_house", "scene", ("老宅", "四合院", "弄堂", "老房子"),
           ("old house", "courtyard house", "lane house"), 280, 420, 330,
           "ceiling 2.8-4 m, door 2.1 m", "传统民居檐高 3~4m"),
)


_ALL: tuple[Anchor, ...] = ()
_BY_ID: dict[str, Anchor] = {}
_ZH_IDX: dict[str, tuple[Anchor, ...]] = {}
_EN_IDX: dict[str, tuple[Anchor, ...]] = {}

# 用户改动落在 backend/data/scale_anchors.json（不入库、重启不丢）：
#   deleted  —— 被删掉的内置 id
#   overrides—— 内置 id 的改值（只存被改过的字段）
#   custom   —— 用户新增的条目（完整 Anchor）
STORE_PATH = Path(__file__).resolve().parents[2] / "data" / "scale_anchors.json"
_STORE_MTIME: float = -1.0
_STORE: dict = {"version": 1, "deleted": [], "overrides": {}, "custom": []}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _families() -> tuple[Anchor, ...]:
    try:
        from .real_scale_families import generate
        return tuple(Anchor(*row) for row in generate())
    except Exception as exc:          # 批量条目坏了也不能拖垮主库
        print(f"[#319] 批量锚条目加载失败: {exc}")
        return ()


def _read_store() -> dict:
    global _STORE, _STORE_MTIME
    try:
        st = STORE_PATH.stat()
    except OSError:
        return _STORE
    if st.st_mtime == _STORE_MTIME:
        return _STORE
    try:
        raw = json.loads(STORE_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[#319] 锚库覆盖文件读取失败: {exc}")
        return _STORE
    _STORE = {
        "version": int(raw.get("version") or 1),
        "deleted": list(raw.get("deleted") or []),
        "overrides": dict(raw.get("overrides") or {}),
        "custom": list(raw.get("custom") or []),
    }
    _STORE_MTIME = st.st_mtime
    return _STORE


def _write_store() -> None:
    global _STORE_MTIME
    STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(_STORE, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STORE_PATH)
    _STORE_MTIME = STORE_PATH.stat().st_mtime


def _anchor_of(d: dict) -> Anchor | None:
    try:
        zh = d.get("zh") or []
        en = d.get("en") or []
        if isinstance(zh, str):
            zh = [x.strip() for x in zh.split("/") if x.strip()]
        if isinstance(en, str):
            en = [x.strip() for x in en.split("/") if x.strip()]
        zh = tuple(str(x).strip() for x in zh if str(x).strip())
        en = tuple(str(x).strip().lower() for x in en if str(x).strip())
        if not zh or not en:
            return None
        lo = float(d["lo"])
        hi = float(d["hi"])
        if lo > hi:
            lo, hi = hi, lo
        typ = float(d.get("typ") or (lo + hi) / 2)
        typ = min(max(typ, lo), hi)
        return Anchor(str(d["id"]), str(d.get("kind") or "object"), zh, en, lo, hi, typ,
                      str(d.get("hint") or "").strip(),
                      str(d.get("src") or "用户自定义").strip())
    except Exception:
        return None


def _rebuild() -> None:
    global _ALL, _BY_ID, _ZH_IDX, _EN_IDX
    base = OBJECTS + SCENES + _families()
    store = _read_store()
    deleted = set(store["deleted"])
    over = store["overrides"]
    items: list[Anchor] = []
    for a in base:
        if a.id in deleted:
            continue
        patch = over.get(a.id)
        if patch:
            merged = a.as_dict()
            merged.update({k: v for k, v in patch.items() if k in
                           ("zh", "en", "lo", "hi", "typ", "hint", "src", "kind")})
            merged["id"] = a.id
            a = _anchor_of(merged) or a
        items.append(a)
    seen = {a.id for a in items}
    for d in store["custom"]:
        a = _anchor_of({**d, "id": d.get("id") or ""})
        if a is None or not a.id or a.id in seen:
            continue
        items.append(a)
        seen.add(a.id)
    _ALL = tuple(items)
    _BY_ID = {a.id: a for a in items}
    zh_idx: dict[str, list[Anchor]] = {}
    en_idx: dict[str, list[Anchor]] = {}
    for a in items:
        for zh in a.zh:
            if len(zh) >= 2:
                zh_idx.setdefault(zh[:2], []).append(a)
        for en in a.en:
            head = en.split(" ")[0]
            if len(head) >= 2:
                en_idx.setdefault(head, []).append(a)
    _ZH_IDX = {k: tuple(v) for k, v in zh_idx.items()}
    _EN_IDX = {k: tuple(v) for k, v in en_idx.items()}


def reload() -> dict:
    """写入覆盖层后重建立索引；返回当前条数。"""
    _rebuild()
    return {"total": len(_ALL)}


_rebuild()


def lookup(text: str, kind: str | None = None) -> Anchor | None:
    """按名称/描述找最匹配的锚。中文按子串（≥2 字），英文按词边界。

    取匹配到的**最长别名**那条 —— "pocket watch" 命中 pocket_watch，
    不会被更短的 "watch" 抢走；"笔记本电脑" 不会退化成 "笔"。

    千条量级下不能逐条 in 扫描：先用「中文前 2 字 / 英文首词」建倒排桶，
    只对桶里的候选做完整匹配。
    """
    t = _norm(text)
    if not t:
        return None
    cands: dict[str, Anchor] = {}
    if len(t) >= 2:
        for i in range(len(t) - 1):
            bucket = _ZH_IDX.get(t[i:i + 2])
            if bucket:
                for a in bucket:
                    cands[a.id] = a
    for w in set(re.findall(r"[a-z0-9]+", t)):
        bucket = _EN_IDX.get(w)
        if bucket:
            for a in bucket:
                cands[a.id] = a
    if not cands:
        return None
    best: tuple[int, Anchor] | None = None
    for a in cands.values():
        if kind and a.kind != kind:
            continue
        score = 0
        for zh in a.zh:
            if len(zh) >= 2 and zh in t:
                score = max(score, len(zh) * 2)      # 中文按 2 倍计权
        for en in a.en:
            if len(en) < 4:
                continue
            if re.search(rf"(?<![a-z]){re.escape(en)}(?![a-z])", t):
                score = max(score, len(en))
        if score and (best is None or score > best[0]):
            best = (score, a)
    return best[1] if best else None


def bounds_cm(text: str) -> tuple[float, float] | None:
    """道具/场景的实物尺寸边界（cm）。查不到返回 None。"""
    a = lookup(text)
    if a is None:
        return None
    return float(a.lo), float(a.hi)


def _cm(v: float) -> str:
    return f"{v:.0f}" if abs(v - round(v)) < 0.05 else f"{v:.1f}"


def _article(en: str) -> str:
    if not en[:1].isalpha():          # "a4 sheet" 这类不能加冠词
        return en
    return ("an " if en[:1] in "aeiou" else "a ") + en


def object_clause(text: str, name: str = "") -> str:
    """道具尺度句（英文，进正向提示词）。查不到锚返回空串。"""
    a = lookup(f"{name} {text}", kind="object")
    if a is None:
        return ""
    en = a.en[0]
    lo, hi = _cm(a.lo), _cm(a.hi)
    return (f"real-world size: {_article(en)} is {lo}-{hi} cm across, {a.hint}; "
            "it must not be scaled up to a poster or a door panel")


def scene_clause(text: str, with_person: bool = True, interior: bool | None = None) -> str:
    """场景尺度句：给门/顶/家具一个真实参照，防止"门只有半人高"。

    【#325 P18】with_person=False（空镜/无人镜）时**不许出现"a standing adult"**：
    S5（墓道全景、characters=[]）实测就是被这句 1.7m 成人锚勾出一个穿军绿衬衫
    + 蓝牛仔裤的现代人站在汉代墓道里——空镜里一旦写了人，模型必然画人。

    【#359c】interior=False（外景）时必须换成露天参照：P23 场景 17「荒野废墟」的
    提示词里塞着 "interior ceiling about 2.8-3.0 m / chair seat 0.45 m / table top
    0.75 m"，模型据此把废墟布置成了带书架、圈椅、条案的室内房间。
    """
    if interior is False:
        return ("real-world scale: stone blocks about 0.4-0.6 m across, broken wall "
                "stumps about 2-3 m tall, a standing adult is 1.7 m")
    a = lookup(text, kind="scene")
    if a is None:
        if not with_person:
            return ("real-world architecture: interior ceiling about 2.8-3.0 m, "
                    "door opening 2.0-2.1 m high and 0.9 m wide, "
                    "stone blocks about 0.4 m across")
        return ("real-world architecture: interior ceiling about 2.8-3.0 m, "
                "door opening 2.0-2.1 m high and 0.9 m wide, chair seat 0.45 m, "
                "table top 0.75 m, a standing adult is 1.7 m")
    # hint 里已经写了层高/门高，不再重复换算，避免 "ceiling 4-9 m ... ceiling about 4-9 m"
    if not with_person:
        return f"real-world architecture: {a.hint}"
    return (f"real-world architecture: {a.hint}, a standing adult is 1.7 m tall")


def person_clause(preset: str = "", heads: float | None = None) -> str:
    """人体比例句。风格化预设（chibi 等）返回空串。"""
    if preset in STYLIZED_PRESETS:
        return ""
    h = heads or PERSON["heads_typical"]
    return (f"realistic human proportions: adult figure about {h:g} heads tall, "
            "head height one seventh of total height, shoulder width about two head-widths, "
            "arms reach mid-thigh, hand length equal to face length, "
            "no oversized head, no shortened legs")


def human_ratio_bounds() -> dict:
    return dict(PERSON)


def catalog(keyword: str = "", kind: str = "", page: int = 1, size: int = 60) -> dict:
    """给 API/前端用：分页列锚库，可按关键字与类型筛。

    千条量级不能一次吐全量（前端表格会卡），默认一页 60 条；
    `size<=0` 表示不分页（导出用）。
    """
    kw = _norm(keyword)
    rows = []
    for a in _ALL:
        if kind and a.kind != kind:
            continue
        if kw:
            hay = _norm(" ".join(a.zh + a.en + (a.id, a.hint, a.src)))
            if kw not in hay:
                continue
        rows.append(a)
    rows.sort(key=lambda a: (a.kind != "object", a.zh[0] if a.zh else a.id))
    total = len(rows)
    if size <= 0:
        items = rows
        page = 1
    else:
        page = max(1, int(page or 1))
        start = (page - 1) * size
        items = rows[start:start + size]
    return {"total": total, "page": page, "size": size,
            "pages": max(1, (total + size - 1) // size) if size > 0 else 1,
            "items": [a.as_dict() for a in items]}


# ── 可编辑层（#319）───────────────────────────────────────────────────────
def _builtin_ids() -> set[str]:
    return {a.id for a in (OBJECTS + SCENES + _families())}


def _validated(payload: dict, aid: str) -> Anchor:
    d = dict(payload)
    d["id"] = aid
    d.setdefault("kind", "object")
    if d["kind"] not in ("object", "scene"):
        d["kind"] = "object"
    a = _anchor_of(d)
    if a is None:
        raise ValueError("条目不合法：至少要有中文名、英文名和 lo/hi 两个数值")
    if a.lo <= 0 or a.hi <= 0:
        raise ValueError("尺寸必须大于 0")
    if a.hi > 100000:
        raise ValueError("尺寸过大（cm），场景请用 cm 表示层高：8m 写 800")
    return a


def _new_id(payload: dict) -> str:
    base = payload.get("id") or ""
    if base:
        return str(base).strip()
    en = payload.get("en") or ""
    if isinstance(en, list):
        en = en[0] if en else ""
    slug = re.sub(r"[^a-z0-9]+", "_", str(en).lower()).strip("_")[:24]
    aid = f"u_{slug}" if slug else f"u_{int(time.time() * 1000)}"
    existing = {a.id for a in _ALL}
    n = 1
    while aid in existing:
        n += 1
        aid = f"u_{slug}_{n}" if slug else f"u_{int(time.time() * 1000)}_{n}"
    return aid


def upsert(payload: dict) -> dict:
    """新增或改值。内置条目改动写覆盖层，新增写 custom；立即重建索引。"""
    aid = _new_id(payload)
    a = _validated(payload, aid)
    store = _read_store()
    if aid in _builtin_ids():
        keep = {k: v for k, v in a.as_dict().items() if k not in ("id", "kind")}
        store["overrides"][aid] = keep
        if aid in store["deleted"]:
            store["deleted"].remove(aid)
    else:
        custom = [c for c in store["custom"] if str(c.get("id")) != aid]
        custom.append(a.as_dict())
        store["custom"] = custom
    _write_store()
    _rebuild()
    return a.as_dict()


def remove(aid: str) -> dict:
    aid = str(aid or "").strip()
    store = _read_store()
    if not aid:
        raise ValueError("缺少 id")
    if aid in _builtin_ids():
        store["overrides"].pop(aid, None)
        if aid not in store["deleted"]:
            store["deleted"].append(aid)
    else:
        store["custom"] = [c for c in store["custom"] if str(c.get("id")) != aid]
    _write_store()
    _rebuild()
    return {"id": aid, "total": len(_ALL)}


def restore(aid: str) -> dict:
    """把内置条目恢复成出厂值（清掉覆盖与删除标记）。"""
    aid = str(aid or "").strip()
    store = _read_store()
    store["overrides"].pop(aid, None)
    if aid in store["deleted"]:
        store["deleted"].remove(aid)
    _write_store()
    _rebuild()
    return {"id": aid, "total": len(_ALL)}


def import_rows(rows: list[dict], replace: bool = False) -> dict:
    """批量导入（CSV 转成的 dict 列表 / JSON 数组）。id 冲突时覆盖。"""
    store = _read_store()
    if replace:
        store["custom"] = []
    ok, bad = 0, []
    custom = {str(c.get("id")): c for c in store["custom"]}
    builtin = _builtin_ids()
    for i, row in enumerate(rows or []):
        try:
            aid = _new_id({**row, "id": row.get("id") or ""})
            a = _validated(row, aid)
            if aid in builtin:
                store["overrides"][aid] = {k: v for k, v in a.as_dict().items()
                                           if k not in ("id", "kind")}
            else:
                custom[aid] = a.as_dict()
            ok += 1
        except Exception as exc:
            bad.append({"row": i + 1, "error": str(exc)})
    store["custom"] = list(custom.values())
    _write_store()
    _rebuild()
    return {"imported": ok, "failed": len(bad), "errors": bad[:20], "total": len(_ALL)}


def export_rows() -> list[dict]:
    return [a.as_dict() for a in _ALL]


def stats() -> dict:
    store = _read_store()
    return {
        "total": len(_ALL),
        "objects": sum(1 for a in _ALL if a.kind == "object"),
        "scenes": sum(1 for a in _ALL if a.kind == "scene"),
        "builtin": len(OBJECTS) + len(SCENES) + len(_families()),
        "custom": len(store["custom"]),
        "overridden": len(store["overrides"]),
        "deleted": len(store["deleted"]),
        "store": str(STORE_PATH),
    }