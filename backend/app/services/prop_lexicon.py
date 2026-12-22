"""道具词表（#331）：把"分镜里真的被搬动/被拿在手上的实物"补进道具库。

为什么需要这一层
----------------
拆解时的道具晋升只看**LLM 写进 `props` 字段的名字**（`_finalize_props` 的 `ref_counts`
就是这些名字的计数）。LLM 对"环境里的东西"很吝啬：它会写"陈九斤用铁锹挖土"，
但不会把「铁锹」放进 `props`；会写"油灯的光晃了一下"，但不会把「油灯」当道具。
结果就是资产库里只有剧本台词点名的关键道具（P18 全片只有青铜灯、罗盘两件），
而镜头画面里反复出现的铁锹、油灯、火把、白骨、麻绳全都没有设计图 ——
每出一镜，底模就按自己的理解重新发明一次这些物件的形状、材质、比例，
跨镜形象必然不一致（用户看到的"道具忽大忽小、忽青铜忽铁皮"就是这个）。

这一层做两件事：
1. `scan()`：在镜头的全部文本里按词表找**可搬动实物**，给出引用计数与首次出现镜号；
2. `appearance()`：给每个词一条稳定的英文外观描述，登记时写进 `props.base_prompt`。
   这条描述就是"道具圣经"——之后每一镜的道具提示词都从这里取，不再让模型自由发挥。

只收"能被一个人拿起来、放下、摔碎"的东西。石门、石棺、石壁、台阶这类长在场景上的
结构件一律不收（它们属于场景设计图，收进道具库会多出一堆诡异的设计图，
项目 9 的 s17/s18/s21 就是这么坏的）。
"""
from __future__ import annotations

import re

# name -> (英文外观描述, 分类)
# 英文描述会被拼进 props.base_prompt，所以写"形状/材质/颜色/磨损/相对尺寸"，
# 不写用途与剧情（用途随镜头变，形状不能变）。
PROP_LEXICON: dict[str, tuple[str, str]] = {
    # —— 年代实物（#355 冒烟 P22 港风歌曲）：现代/年代戏的道具同样要"形状锁定" ——
    # 现场：一台「双卡收录机」在 s3 是银白卧式机、s11 是绿黄机、s13 变成电子秤形状的
    # 白色小盒。根因是道具描述只有"剧本关键道具（全片出现 5 次）"这句元数据、
    # 没有任何外观词，每镜都靠模型重新发明。这里给稳定外观，跨镜取同一份。
    "双卡收录机": ("a 1990s portable double-cassette boombox, rectangular body about the "
                   "size of a shoebox, matte dark grey plastic shell with a thin silver trim "
                   "line, two horizontally stacked cassette decks side by side under a smoked "
                   "tinted window, row of rectangular piano keys in red and grey, two round "
                   "speaker grilles at both ends, small chrome volume knob, telescopic antenna, "
                   "visible scuffs on the corners", "prop"),
    "卡带": ("a single compact audio cassette, clear frosted plastic shell showing the two "
             "spools of dark brown magnetic tape, white paper label with narrow ruled lines on "
             "the front, small screws at the four corners, palm-sized", "prop"),
    "黑胶唱片": ("a 12-inch black vinyl record, fine concentric grooves catching a thin "
                 "rainbow highlight, circular paper centre label in faded cream with a small "
                 "printed logo, slight paper-sleeve wear on the edge", "prop"),
    "吉他背带": ("a worn wide leather guitar strap, dark oxblood leather with cracked grain "
                 "along the fold lines, stitched edges, one brass adjustment buckle and a "
                 "rectangular embossed stamp near the end, about the length of an arm", "prop"),
    "泛黄纸片": ("a single sheet of aged yellowed writing paper, soft creases along the folds, "
                 "slightly frayed edges, faint foxing spots, hand-written ink lines on one "
                 "side only, about the size of a postcard", "paper"),
    # —— 照明 ——
    "油灯": ("a small clay oil lamp with a chipped bowl lip, blackened wick, "
             "dry soot crust around the rim, warm amber flame about the size of a thumb, "
             "palm-sized, matte earthenware, no metal parts", "lighting"),
    "火把": ("a hand-held torch of bundled dry reeds wrapped with tarred cloth, "
             "charred black head, oily rag bindings, rough wooden handle as long as a forearm, "
             "orange flame with drifting sparks", "lighting"),
    "蜡烛": ("a short dripping white candle on a small iron dish, "
             "wax pooled and hardened around the base, wick burnt to a soft yellow flame, "
             "hand-length", "lighting"),
    "灯笼": ("a paper lantern with a bamboo rib frame, aged yellow paper panels, "
             "a stub of candle inside, thin braided cord handle, "
             "roughly head-sized, slightly dented on one side", "lighting"),
    "火折子": ("a short bamboo fire-starter tube with a brass cap, "
               "scorched mouth, tinder fibres visible at the opening, thumb-length", "lighting"),
    "手电": ("a battered metal flashlight with a scratched knurled barrel, "
             "clouded lens, peeling black paint, forearm-length, single worn switch", "lighting"),
    # —— 挖掘/工具 ——
    "铁锹": ("a rust-pitted spade with a worn wooden shaft and a D-grip handle, "
             "the steel blade dull-edged and caked with dried earth, "
             "shaft about waist-high, blade as wide as a hand span", "tool"),
    "铲子": ("a short-handled iron scoop shovel, pitted with rust, "
             "dried mud crust along the blade shoulder, handle stained dark by sweat", "tool"),
    "镐头": ("a heavy pickaxe with a rusted double-pointed iron head and a cracked wooden handle, "
             "head lashed with old rope, worn smooth where it is gripped", "tool"),
    "铁锤": ("a small iron mallet with a chipped striking face and a short ash handle, "
             "rusted band at the joint, forearm-length", "tool"),
    "凿子": ("a chisel of dark forged steel with a mushroomed striking end, "
             "grime packed in the bevel, hand-length", "tool"),
    "匕首": ("a short straight dagger with a pitted iron blade, "
             "a plain bone grip bound with dark cord, a single brass guard, "
             "blade as long as a hand", "weapon"),
    "短刀": ("a stubby single-edged knife with a dark patinated blade, "
             "a wrapped leather grip and a blunt iron pommel, hand-and-a-half long", "weapon"),
    "砍刀": ("a heavy cleaver-like blade with a thick spine, "
             "rusted edge and a rough wooden handle wrapped in cloth, forearm-length", "weapon"),
    "绳索": ("a coil of hemp rope, fibres frayed at both ends, "
             "grey-brown and stiff with age, coil about the size of two fists", "tool"),
    "麻绳": ("a length of coarse hemp rope, twisted three-strand, "
             "frayed ends, dust in the fibres, greyish brown", "tool"),
    "铁链": ("a length of hand-forged iron chain with thick oval links, "
             "heavy rust scale, one link bent open, links as wide as two fingers", "tool"),
    # —— 容器/器物 ——
    "陶罐": ("a squat unglazed earthenware jar with a rolled rim and a chip missing, "
             "grey-brown body, faint wheel-throwing ridges, "
             "roughly the size of a human head", "container"),
    "瓷瓶": ("a slender celadon vase with faint crackle glaze, "
             "a narrow neck and a slightly flared mouth, fine hairline crack at the shoulder, "
             "forearm-height", "container"),
    "香炉": ("a three-legged bronze censer with a domed lid and small smoke holes, "
             "green-black patina, ash crusted in the bowl, two-fist sized", "container"),
    "木匣": ("a small wooden chest with a hinged lid, dark lacquer flaking off, "
             "a tarnished brass lock plate, corner joints pegged, "
             "about the size of two hands together", "container"),
    "铁盒": ("a small rectangular iron box with a rusted hinge and a pitted lid, "
             "edges dented, paint long gone, palm-and-a-half sized", "container"),
    "锦盒": ("a silk-covered presentation box with faded brocade embroidery, "
             "brass corner fittings and a tasselled clasp, "
             "silk worn thin at the corners, about the size of two hands", "container"),
    "水囊": ("a stitched leather waterskin with a wooden stopper and a shoulder strap, "
             "dark with use, seams resewn with sinew, forearm-sized", "container"),
    "水壶": ("a dented tin canteen with a screw cap and a cloth strap, "
             "paint worn to bare metal at the edges, palm-and-a-half sized", "container"),
    # —— 钱币/饰品 ——
    "铜钱": ("a handful of cast bronze coins with square centre holes, "
             "green verdigris in the recesses, edges worn smooth, "
             "each coin as wide as a thumbnail", "valuable"),
    "玉璧": ("a flat disc of pale green jade with a central hole, "
             "incised spiral grooves, one edge chipped, "
             "diameter as wide as a palm", "valuable"),
    "玉佩": ("a small carved jade pendant in the shape of a curled beast, "
             "translucent pale green, a drilled hole for a cord, thumb-length", "valuable"),
    "铜镜": ("a round bronze mirror, one face polished bright, the back cast with "
             "concentric bands of beasts and clouds, heavy green patina, "
             "diameter as wide as a palm", "valuable"),
    "铜铃": ("a small bronze bell with a looped top and a clapper inside, "
             "verdigris in the casting seams, dull ring, thumb-sized", "valuable"),
    "印章": ("a small square-cut seal of dark stone with a carved base, "
             "ink residue in the incisions, faceted grip, thumb-sized", "valuable"),
    # —— 纸质/书写 ——
    "竹简": ("a bundle of narrow bamboo slips bound with decayed cord, "
             "ink characters faded to grey, one slip split lengthwise, "
             "bundle as wide as two palms", "paper"),
    "卷轴": ("a rolled paper scroll with wooden end rods, "
             "yellowed and creased, a faded silk tie, "
             "roll as long as a forearm", "paper"),
    "地图": ("a folded hand-drawn map on coarse paper, "
             "brown crease lines, ink route marks faded at the folds, "
             "edges furred, unfolded about the size of two palms", "paper"),
    "图纸": ("a large sheet of drafting paper with faded pencil lines and "
             "a torn corner, creased into quarters", "paper"),
    "笔记本": ("a cloth-bound pocket notebook with a broken spine, "
               "loose pages, pencil stub tucked in the cover, palm-sized", "paper"),
    "照片": ("a small creased black-and-white photograph with a white border, "
             "silvered highlights, one dog-eared corner", "paper"),
    # —— 遗骸 ——
    "白骨": ("a scatter of human bones, dry and chalk-white with earth packed in the joints, "
             "one long bone broken mid-shaft, surfaces porous and stained", "remains"),
    "尸骨": ("a collapsed human skeleton still partly wrapped in rotted cloth, "
             "ribs caved in, skull tilted, bone surfaces dull and earthy", "remains"),
    "骷髅": ("a human skull with a cracked cranium and dark hollow sockets, "
             "jaw hanging loose, earth crusted in the sutures, "
             "about the size of two fists", "remains"),
    "头骨": ("a human skull, ochre-stained and cracked along one temple, "
             "empty sockets packed with dust, two-fist sized", "remains"),
}

# 这些词虽然在上表里，但如果卡片正文只是"提到"而不是"在画面里出现"，不该晋升。
# 目前不启用：词表本身已经足够克制（只收可搬实物）。

_SPLIT = re.compile(r"[\s，。；、,.;:!?！？：（）()【】\[\]\"'“”‘’]+")

# 动作里只写"拔刀/持刀"，不会写"短刀"这个全名。别名表把动作片段映射到词表名，
# 否则"陈九斤拔刀质问"这一镜的道具永远进不了库（P18 s11 就是这样漏的）。
_ALIASES: dict[str, str] = {
    # 【#355】同一件东西在剧本里有多种写法，必须归一到词表主名：
    # P22 s11 的 props_json 写的是「收录机」，库里的道具名是「双卡收录机」，
    # 名字对不上 → 道具参考图取不到 → 这一镜的机器又换了个形状（画成绿黄机）。
    "收录机": "双卡收录机", "录音机": "双卡收录机", "双卡录音机": "双卡收录机",
    "磁带": "卡带", "录音带": "卡带", "盒式磁带": "卡带",
    "唱片": "黑胶唱片", "黑胶": "黑胶唱片",
    "便条": "泛黄纸片", "纸片": "泛黄纸片", "字条": "泛黄纸片",
    "拔刀": "短刀", "持刀": "短刀", "握刀": "短刀", "举刀": "短刀",
    "刀身": "短刀", "刀锋": "短刀", "刀柄": "短刀",
    "短匕": "匕首", "掏出匕首": "匕首",
    "打火": "火折子", "吹燃火折": "火折子",
}


def scan(texts: list[str]) -> dict[str, int]:
    """统计词表里每个道具在给定文本列表中的引用次数（同一段只算一次）。"""
    hits: dict[str, int] = {}
    for t in texts:
        if not t:
            continue
        for name in PROP_LEXICON:
            if name in t:
                hits[name] = hits.get(name, 0) + 1
        for frag, name in _ALIASES.items():
            if frag in t and name not in hits and name not in t:
                hits[name] = hits.get(name, 0) + 1
    return hits


def appearance(name: str) -> str:
    """词表里的稳定英文外观描述；不在词表里回空串（调用方自行用实体描述）。"""
    return (PROP_LEXICON.get(name) or ("", ""))[0]


def category(name: str) -> str:
    return (PROP_LEXICON.get(name) or ("", ""))[1]


def known_names() -> list[str]:
    return sorted(PROP_LEXICON)