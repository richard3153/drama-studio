"""场景 / 道具设计板：分格出图 + 程序拼版（2026-12-07）。

用户要求：场景设计图、道具设计图也仿照角色设计板 —— **文字部分完全交给代码渲染拼接**。

旧做法（`SCENE_DESIGN_SPEC` / `PROP_DESIGN_SPEC`）把「主图 + 第二角度 + 平面草图 +
材质特写 + 手绘箭头 + 手写标注 + 尺寸线 + 色卡」整段写进提示词，等于逼底模去画它
根本不会画的中文，出来的永远是伪字（用户现场：「东朔肘本忖待 / 袅掀旭索」）。
角色板已经验证过分工可行：**模型只画单主题画面（提示词里不提 design sheet 语汇），
框线、标签、信息栏、色卡全部由 PIL 写**。

所以这里把场景/道具拆成 3~4 个"一件具体的事"的格：

    场景  main（建立镜头全） / angle2（第二角度） / plan（顶视平面草图） / detail（材质光影）
    道具  hero（3/4 主视） / ortho（正·侧·顶 三视一张横排，程序切成三格） / detail（材质微距）
    扁平纸面道具  hero（俯视平铺） / ortho（正反两面） / detail（纸纹墨迹）

拼版函数返回主图路径；场景额外落一张"主视角纯图"给分镜当环境参考
（整张 board 带 `design_sheet` 标记，`shot_service._scene_anchor` 不会直接喂它）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# 与角色板同一套纸面配色，资产库里两张板放一起不跳
PARCH = (243, 236, 221)
LINE = (206, 194, 174)
INK = (58, 50, 42)
SUB = (122, 108, 90)

# 中文渲染层：槽位值是英文（那是喂底模的），但版面文字必须是中文。
# 缓存落盘，同一份槽位不重复翻（一次 asset 生成多次重跑都能命中）。
_GLOSS_CACHE = Path(__file__).resolve().parents[2] / "data" / "cache" / "cn_gloss.json"
_GLOSS_MEM: dict[str, str] = {}


def _uniq_path(p: Path) -> Path:
    """同名文件已存在就加 `_v2` / `_v3` 后缀，别把上一版覆盖掉。

    场景组用 `md5(set_key)` 当 seed 之后，同组每个机位每次重渲都落在同一个文件名上：
    不换名的话资产库「历史版本」里两条记录指向同一个文件，旧版直接蒸发。
    """
    if not p.exists():
        return p
    n = 2
    while True:
        q = p.with_name(f"{p.stem}_v{n}{p.suffix}")
        if not q.exists():
            return q
        n += 1


def _is_cjk(s: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in s)


def _split_cn_lines(text: str, per: int = 12, max_lines: int = 4) -> list[str]:
    """把一段中文按标点切成等宽短行，供便条/信纸直接排到纸面上。

    【#193】拆解层把「剧情解释」写进 text_content 的情况（如
    「陈默 真相线索：他曾是地下情报网核心成员，三年前因泄露名单被灭口」）——
    旁白不是当事人会写下的话，而且一行几十个字印在纸上完全不成形。
    这里先剥掉「…真相/线索/备注：」这种旁白前缀，再按标点断行、每行限宽。
    """
    t = str(text or "").strip()
    t = re.sub(r"^[^：:]{0,12}(真相|线索|备注|摘要|内容|信息|说明)\s*[:：]\s*", "", t)
    pieces = [p.strip() for p in re.split(r"[\n，。；、,;！？!?]+", t) if p.strip()]
    lines: list[str] = []
    buf = ""
    for p in pieces:
        while len(p) > per:                 # 单段就超宽：硬切
            if buf:
                lines.append(buf)
                buf = ""
            lines.append(p[:per])
            p = p[per:]
        if not p:
            continue
        if len(buf) + len(p) <= per:
            buf += p
        else:
            if buf:
                lines.append(buf)
            buf = p
    if buf:
        lines.append(buf)
    return [x for x in lines if x][:max_lines]


def _load_gloss() -> dict:
    try:
        return json.loads(_GLOSS_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_gloss(d: dict) -> None:
    try:
        _GLOSS_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _GLOSS_CACHE.write_text(json.dumps(d, ensure_ascii=False, indent=0), encoding="utf-8")
    except Exception as e:
        print(f"[design_board] gloss cache write failed: {e}")


async def cn_name(name: str, hint: str = "") -> str:
    """英文实体代号 → 中文名（设计板标题用）。

    为什么不复用 `cn_gloss`：通用翻译是"译成中文美术描述"，`system_list` 会被译成
    「系统列表」，而它在这个项目里是**乘客名单**——只靠代号猜不出语义。
    所以这里把道具/场景的 `subject` / `space` 槽位当上下文一起给模型，
    并要求只回一个 2~8 字的名词，不要描述、不要书名号。
    """
    s = (name or "").strip()
    if not s or _is_cjk(s):
        return s
    key = f"__name2__|{s}|{hint[:40]}"
    cache = _load_gloss()
    hit = _GLOSS_MEM.get(key) or cache.get(key)
    if hit:
        return hit
    try:
        from ..adapters.ollama_adapter import OllamaAdapter
        prompt = (
            "这是一部短剧里的道具/场景资产，代号是英文，请给出它对应的**中文名称**。\n"
            f"- 代号：{s}\n"
            f"- 设定描述：{hint or '（无）'}\n"
            "要求：\n"
            "- 只给**物品本身的名字**，2~6 个汉字（如 system_list → 乘客名单，bus_ticket → 公交票）\n"
            "- 不要形容词、不要状态描写（不能写「皱巴巴的」「红笔圈出的」）、不要书名号引号\n"
            "- 不要解释、不要英文、不要标点\n"
            "只输出这个名称本身。"
        )
        raw = await OllamaAdapter().chat(prompt, system="你只输出一个中文名词，不要任何说明。",
                                         temperature=0.1, timeout=90, num_predict=30)
        got = (raw or "").strip().strip("「」\"'《》 \n")
        got = got.splitlines()[0].strip() if got else ""
        # 长于 8 字基本是把修饰语也写进来了，宁可用代号也不让版式标题挤成一团
        if got and _is_cjk(got) and 2 <= len(got) <= 8:
            _GLOSS_MEM[key] = got
            cache[key] = got
            _save_gloss(cache)
            return got
        print(f"[design_board] cn_name 结果不合规({got!r})，退回代号 {s}")
    except Exception as e:
        print(f"[design_board] cn_name failed, fallback to raw: {e}")
    return s


async def cn_gloss(values: dict[str, str]) -> dict[str, str]:
    """把槽位值批量翻成中文，供设计板的信息栏 / 标题 / 牌面样张渲染。

    为什么要这一步：槽位里存的是英文（`bus interior with seats, rearview mirror, and
    windows`），它必须保持英文喂底模；但**版面是给人看的设计图**，信息栏写英文等于
    排版失败。所以只把"渲染用的那份"换成中文，提示词那份原样不动。

    规则：已经是中文的值直接通过；查缓存；缺的批量问一次本地 LLM；
    任何一步失败都**退回原文**（宁可中英混排，也不能因为翻译挂掉整张板）。
    """
    out: dict[str, str] = {}
    todo: dict[str, str] = {}
    cache = _load_gloss()
    # 枚举型槽位不翻：`category` 的 core/bond/ambient 有专门的中文表（CATEGORY_CN），
    # 交给 LLM 翻只会得到"核心 / 纽带 / 氛围"，信息栏读起来像残句。
    skip = {"category"}
    for k, v in (values or {}).items():
        # 【#196 修复】非文本值（`paper_spec` 这类嵌套 dict / list / 数字）必须原样透传。
        # 原来无条件 `str(v)`，dict 被压成 Python repr 字符串，下游 `spec.get()` 直接
        # `'str' object has no attribute 'get'`，道具板 100% 拼版失败。
        if v is not None and not isinstance(v, (str, int, float)):
            out[k] = v
            continue
        s = str(v or "").strip()
        if not s:
            out[k] = ""
            continue
        if k in skip or _is_cjk(s):
            out[k] = s
            continue
        hit = _GLOSS_MEM.get(s) or cache.get(s)
        if hit:
            out[k] = hit
            _GLOSS_MEM[s] = hit
        else:
            todo[k] = s
    if not todo:
        return out

    try:
        from ..adapters.ollama_adapter import OllamaAdapter
        prompt = (
            "把下面 JSON 里每个英文值译成**简短的中文美术/置景描述**。要求：\n"
            "- 保留专有名词（品牌、地名、人名音译惯用写法）\n"
            "- 每条不超过 40 个汉字，不加句号、不加解释、不加引号\n"
            "- **一条里有多个要点时用中文逗号或顿号分开，不要合并成粘连的一串**\n"
            "- 是名词短语就译成名词短语，是动作就译成动作短语\n"
            "- 已经是中文的值原样返回\n"
            "- 只输出一个 JSON 对象，键与输入完全一致\n\n"
            + json.dumps(todo, ensure_ascii=False, indent=1)
        )
        raw = await OllamaAdapter().chat(
            prompt, system="你只输出 JSON，不要任何说明文字。",
            json_mode=True, temperature=0.2, timeout=200, num_predict=900)
        got = json.loads(raw)
    except Exception as e:
        print(f"[design_board] cn_gloss failed, fallback to raw: {e}")
        out.update(todo)
        return out

    for k, en in todo.items():
        zh = str(got.get(k) or "").strip()
        if zh and _is_cjk(zh):
            out[k] = zh
            _GLOSS_MEM[en] = zh
            cache[en] = zh
        else:
            out[k] = en
    _save_gloss(cache)
    return out


def _font(size: int):
    from .asset_service import _cjk_font           # 延迟导入：避免循环依赖
    return _cjk_font(size)


# ---------------------------------------------------------------------------
# 提示词：每格只说一件事，**绝不出现 design sheet / annotation / swatch**
# ---------------------------------------------------------------------------
# 每格都挂的负面：既然文字、箭头、尺寸线、色卡全部由程序画，模型这边就要明确压掉，
# 否则它会在空处自己补"设计板标配"（英文伪字、虚线箭头、四色小方块）。
NO_LAYOUT_NEG = ("handwritten annotation, callout labels, arrows, dimension lines, "
                 "measurement ticks, color swatches, palette bar, design sheet, "
                 "concept board, multiple panels, collage, grid layout, watermark")
# 【#196】要写字的格子（道具 hero / 正反面格）单独备一条：**不含 watermark**。
# 实测 watermark 这类词会连带压掉"写字"本身——这也是首帧伪字的成因之一。
NO_LAYOUT_NEG_PLAIN = ("handwritten annotation, callout labels, arrows, dimension lines, "
                       "measurement ticks, color swatches, palette bar, design sheet, "
                       "concept board, multiple panels, collage, grid layout")
# 场景和"三视格"连一个字母都不要（那是版面标注最容易长出来的地方）
NO_ANNOTATION_NEG = (NO_LAYOUT_NEG + ", text, letters, words, handwriting, "
                     "legible lettering, chinese characters, gibberish lettering")


def part_negative(kind: str, part: str, flat: bool = False) -> str:
    """该格"不该出现什么"。

    【不能一刀切】道具的 hero/detail 格允许**画面内容**里的字与手写（名单上的手写行、
    券面上的字），把这些也压掉会得到一张白纸；只压"版面标注"那一套（箭头/尺寸线/色卡/
    design sheet 语汇）。场景与三视格则连字母都不要。

    `flat=True` 的纸面道具纸纹格要额外压掉"岩石/山体"：实测把 "paper fibre texture,
    worn creased edges" 单独喂给模型，它会把一张纸的边画成**石头的断面**
    （边缘厚、有体积、像岩层），纸纹格于是变成一张岩石特写，整块板失去"这是纸"的信息。
    """
    if kind == "scene":
        return ", ".join(x for x in (NO_ANNOTATION_NEG,
                                     "rock, stone, boulder, cliff, rock formation, terrain"
                                     if (flat and part == "detail") else "") if x)
    # 【#196】道具的 ortho 格现在由模型写正/反面文字，不能再把 chinese characters 压掉，
    # 否则"正面有字、背面不同"这条永远做不到。
    if part == "ortho":
        return NO_LAYOUT_NEG_PLAIN
    if kind == "prop" and part == "hero":
        return NO_LAYOUT_NEG_PLAIN
    if flat and part == "detail":
        return ", ".join(x for x in (NO_LAYOUT_NEG,
                                     "rock, stone, boulder, cliff, rock formation, terrain, "
                                     "landscape, layered sediment, thick slab, volume, 3d object") if x)
    return NO_LAYOUT_NEG


def _clip(slots: dict, key: str, n: int) -> str:
    return " ".join(str(slots.get(key) or "").split()[:n])


# 「材质与光影」格要的是**质感**，不是"换个机位的中景"。
# 实测（P10 场景 6）elements 首项是 "front windshield showing rain streaks"，
# 于是这一格画成一整块挡风玻璃，看不出任何材质。改成先挑「带材质语汇」的对象：
# 座椅布 / 扶手立柱金属 / 地板地垫 / 玻璃 / 墙面 依次优先，比到分数相同取靠前的。
# 远景光点、路牌、雨丝这类"非材质"元素降权——它们在微距里只剩糊成一片的光斑。
_MATERIAL_HINTS = (
    # 布面与软包（得分最高：微距下纹理最清楚）
    (3, ("座椅布", "座套", "布面", "织物", "布料", "绒", "皮革", "皮面", "沙发", "座垫", "地垫", "地毯",
         "upholster", "fabric", "cloth", "seat", "cushion", "sofa", "velvet", "leather",
         "wool", "linen", "carpet", "rug", "mat")),
    # 金属结构件（扶手 / 立柱 / 拉杆）
    (3, ("扶手", "栏杆", "立柱", "拉杆", "把手", "金属", "钢", "铁", "铜", "铝", "镀铬",
         "handrail", "hand rail", "railing", "rail", "stanchion", "pole", "pillar",
         "metal", "steel", "iron", "brass", "chrome", "aluminium", "aluminum", "handle")),
    # 地面（地板 / 地砖 / 台阶）
    (3, ("地板", "地面", "地砖", "台阶", "踏板", "木地板", "水泥", "水磨石",
         "floor", "floorboard", "tile", "concrete", "cement", "timber", "plank",
         "linoleum", "vinyl", "stone", "step", "tread")),
    # 玻璃与窗体（有反光与污渍，能看出材质）
    (2, ("玻璃", "车窗", "挡风", "镜面", "窗", "glass", "window", "windshield", "pane", "mirror")),
    # 墙面与涂装
    (2, ("墙面", "墙", "油漆", "涂料", "瓷砖", "砖", "wall", "plaster", "paint", "brick")),
    # 古建与户外铺装：砖瓦木石纸绢——国风/年代/街市场景里最经得起微距的东西。
    # 缺这一组时，「上元灯市长街」的 elements 只有"灯笼/街道/天际线"，全部命中不到，
    # 于是掉进车内软包的兜底，材质格画成一张沙发坐垫（P17 实测）。
    (3, ("瓦", "木", "梁", "檐", "窗棂", "门板", "青石", "石板", "石阶", "纸", "绢", "布幡",
         "timber", "wood", "beam", "eave", "lattice", "door panel", "tile roof",
         "paper", "paving", "cobble", "flagstone")),
)
# 越写越像"机位描述"而不是"材质"的词，直接减分
_NON_MATERIAL_HINTS = (
    "灯", "光斑", "路牌", "招牌", "远景", "远处", "窗外", "天空", "雨", "雾", "烟",
    "light", "lamp", "headlight", "sign", "sky", "rain", "fog", "smoke", "distant", "far",
)


def _material_focus(elems: str, space: str = "") -> str:
    """从 `elements` 里挑一个最像「材质 / 表面」的对象做微距主体。

    没有命中任何材质语汇时退回第一个元素（与旧行为一致），再没有就用 space。
    """
    parts = [p.strip() for p in re.split(r"[,，、；;/]", str(elems or "")) if p.strip()]
    if not parts:
        return space
    best, best_score = parts[0], 0
    for p in parts:
        low = p.lower()
        score = 0
        for weight, keys in _MATERIAL_HINTS:
            if any(k in low for k in keys):
                score = max(score, weight)
        if any(k in low for k in _NON_MATERIAL_HINTS):
            score -= 2
        # 同分取靠前的：槽位顺序通常就是导演心里"最重要的那件东西"
        if score > best_score:
            best, best_score = p, score
    if best_score <= 0:
        # 一个材质词都没命中时不能写死车内软包 + 金属扶手：那是 P10 车厢场景的特例，
        # 拿到「上元灯市长街」上就画成一张沙发坐垫（P17 实测）。改成退回这处空间本身
        # 最具代表性的表面，且用通用建筑材质兜底，任何场景都不会跑题到家具。
        surf = "worn paving, carved timber and aged stone"
        sp = str(space or "").strip()
        return f"{sp} — close-up of its most characteristic surface: {surf}" if sp else surf
    return best


# 「时代」槽位经常被 LLM 填成时间点或氛围（P17：上元灯市 → era="节庆之夜"），
# 这种词进正向提示词等于什么都没约束，实测把"古代灯市"放飞成带白色虚线的现代沥青马路。
# 只保留真正的年代词，其余丢弃；丢空后由国风族补一条"石板地面"的实物锚。
_PERIOD_HINTS = ("古", "唐", "宋", "元", "明", "清", "汉", "秦", "民国", "近代", "现代", "当代",
                 "未来", "科幻", "赛博", "蒸汽", "年代", "世纪", "朝",
                 "ancient", "medieval", "tang", "song", "ming", "qing", "han", "republic",
                 "victorian", "modern", "contemporary", "future", "cyberpunk", "retro",
                 "19th", "20th", "1980", "1990")
_CN_PERIOD_PRESETS = ("guofeng_3d", "guofeng_ink", "gongbi", "xianxia", "guochao")


_ERA_NOISE = ("都市", "城市", "室内", "室外", "街头", "乡村", "室内外", "city", "urban", "indoor",
              "outdoor", "street")


def _era_ok(era: str) -> str:
    e = str(era or "").strip()
    if not e or any(k in e.lower() for k in _ERA_NOISE):
        return ""
    return e if any(k in e.lower() for k in _PERIOD_HINTS) else ""


def _period_anchor(preset: str, era: str) -> str:
    """年代槽缺失时，给国风族场景补一条不会跑味的实物锚（防现代路面/标线）。"""
    if era or preset not in _CN_PERIOD_PRESETS:
        return ""
    return ("period China setting, stone-paved ground, timber-and-tile architecture, "
            "no asphalt road, no road markings, no traffic signs")


# ---------- 室内/室外判定（2026-12-23 P23 事故） ----------
# 场景主图里那句 "unoccupied interior space, empty set" 是写死的：荒野废墟的场景板
# 因此长出了**实木书架、满架书籍、圈椅、条案** —— 户外废墟被当成室内房间布置。
# 判据同时看正反两类词：出现"内室/帐/洞/殿"算室内，但只要同串里还有"荒野/废墟/露天"
# 就按室外处理（"帐外的荒野"这类描述很常见）。
_INTERIOR_RE = re.compile(
    r"室内|内室|帐内|帐中|殿内|洞内|屋内|室内|营帐|大帐|帷幔|帐幕|"
    r"interior|indoor|inside|tent|hall|room|chamber|cave|throne|palace|shrine", re.I)
_EXTERIOR_RE = re.compile(
    r"荒野|废墟|野外|室外|露天|郊野|空地|街|广场|庭院|山口|林间|山巅|"
    r"outdoor|open[- ]air|wasteland|ruin|wilderness|street|square|courtyard|"
    r"field|forest|mountainside", re.I)


def _is_interior(text: str) -> bool:
    s = str(text or "")
    return bool(_INTERIOR_RE.search(s)) and not _EXTERIOR_RE.search(s)


def scene_part_prompt(slots: dict, preset: str, part: str, lifelike: bool = True) -> str:
    """场景板单格提示词。"""
    from ..style_presets import (_scene_vocab, lifelike_tokens, quality_suffix,
                                 style_lock_for, medium_pos as _medium_pos)
    space = _clip(slots, "space", 26)
    era = _era_ok(_clip(slots, "era", 8))
    elems = _clip(slots, "elements", 18)
    light = _clip(slots, "light", 20)
    mood = _clip(slots, "mood", 8)
    lock = style_lock_for("scene", preset)
    era_anchor = era or _period_anchor(preset, era)
    # 【#359c】室内/室外必须分开写：写死 "unoccupied interior space" 的那版，荒野废墟
    # 场景板长出了实木书架 + 满架书 + 圈椅 + 条案（P23 场景 17）；反过来，帐内/殿内
    # 又不能留着"云海远山"这类露天词，否则大帐四面通透、看得见山水（P23 场景 18）。
    _interior = _is_interior(f"{space} {slots.get('space') or ''} {elems}")
    if _interior:
        lock = re.sub(r"[^,]*sea of clouds[^,]*,\s*", "", lock).strip(", ")
        _space_kind = ("unoccupied interior space, empty set, fully enclosed by walls and "
                       "a roof, the sky is not visible, no view out to distant mountains "
                       "or clouds")
    else:
        _space_kind = ("unoccupied open-air location, empty set, open to the sky above, "
                       "outdoors only, no indoor furniture, no bookshelves, no armchairs, "
                       "no indoor walls")
    try:
        from ..style_presets import env_scrub as _env_scrub
        lock = _env_scrub(lock, _interior)
    except Exception:
        pass
    tail = ", ".join(x for x in (
        lifelike_tokens(preset, human=False) if lifelike else "",
        _scene_vocab(preset),
        quality_suffix(preset, human=False),
    ) if x)
    # 【#359c】画风词库里同样带着"云海远山 / 仙袍宽袖"：内景剔天空、全场景剔服装
    try:
        from ..style_presets import env_scrub as _env_scrub
        tail = _env_scrub(tail, _is_interior(f"{space} {slots.get('space') or ''} {elems}"))
    except Exception:
        pass
    # 【#318】场景实物比例：门高 2.1m / 层高 2.8~3.3m / 桌 0.75m 这类硬参照。
    # 没有它，模型画"仓库"会给一个 1.2m 的门、或者把货架画成两层楼高；
    # 首帧里人和门一站，比例立刻穿帮。
    try:
        from .real_scale import scene_clause as _scene_clause
        _scale = _scene_clause(f"{space} {slots.get('space') or ''} {elems}",
                               interior=_is_interior(f"{space} {slots.get('space') or ''} {elems}"))
    except Exception:
        _scale = ""

    if part == "main":
        # 【#342】招牌/价签上的文字必须锁死成"不可读"：P21 场景 12 主图上
        # SDXL 在霓虹招牌里画满伪汉字（"录怡公堂"），一眼假。
        # 场景板的招牌文字没有任何叙事功能，能读反而是 bug。
        # 【#359d】这两句原本无条件出现，等于在提示词里**引入了"货架 + 包装 + 招牌"**
        # 这个概念：P23 荒野废墟/军帐两张场景板都长出了塞满彩色商品的实木货架。
        # 现在只有场景本身是店/市/货架时才会写这几句，其余场景用中性"无字"句。
        _retail = bool(re.search(r"店|超市|便利店|货架|商品|市集|市场|摊位|药铺|铺面|柜台|"
                                r"shop|store|shelf|shelves|goods|market|stall|pharmacy|counter",
                                f"{space} {elems}", re.I))
        if _retail:
            _no_text = ("signage and shelf labels shown as soft abstract shapes, "
                        "no legible characters, no readable lettering")
            _flat = ("painted background surfaces with visible brush strokes, flat color "
                     "blocks for shelves and packaging, no photographic shelf goods, "
                     "no lens bokeh, no photorealistic tile reflections")
        else:
            _no_text = ("no shop signage, no product packaging, no store shelves, "
                        "no legible characters, no readable lettering")
            _flat = ("painted background surfaces with visible brush strokes, "
                     "flat color blocking, no photographic detail, no lens bokeh, "
                     "no photorealistic reflections")
        # 建立镜头：全空间的"定妆照"，后面所有格都以它为视觉基准
        # 【#280c】风格锁必须放**句首**：P13 这个位置在句中（第 8 位以后），实测
        # anime_2d 项目的场景主图出成了 UE5 写实渲染——空镜首帧以它为底图，
        # 于是 s1/s18 的画风跟角色板完全断裂。Qwen 对句首 token 权重最高。
        # 【#284】锁后面紧跟一句媒材锚（"手绘平面动画背景"）：只靠风格锁词仍会被
        # "雨夜街道 / 湿地反光 / 高对比阴影"的写实先验带走（P14 场景板复现）。
        return ", ".join(x for x in (
            lock, _medium_pos(preset), space,
            # 【#321】空场句必须紧跟主体词出现，且要写死"一个人都没有"：
            # P17 场景 5 主图只写了句尾 "unoccupied interior space, empty set"，
            # Qwen 在长街里塞了一个小人（"给比例做参照"的先验），结果 3 个空镜首帧
            # 全拿它当底图，长出了大活人。空镜的底图不能自带人。
            "an empty unpopulated location, absolutely nobody in the frame",
            "wide establishing shot of the whole space",
            "eye-level camera at the far end looking along the main axis",
            "clear foreground midground and background layers",
            era_anchor, elems, _scale, light, (f"mood: {mood}" if mood else ""),
            _space_kind,
            "no people, no human figure, no silhouette, no standing person, no crowd",
            _no_text,
            # 【#347 三轮】场景板是首帧的底图，它的画风会顺着 init（denoise 0.85）
            # 一路传染到成片。P21 场景 14 就是在这里出成了写实便利店（货架包装、
            # 地砖反光都是照片级），导致 s14/s17 两镜被判"画风跑偏"。
            # 所以反写实句必须在主图上写死，而不是等 QC 去抓。
            # 【#347 三轮】场景板是首帧的底图，它的画风会顺着 init（denoise 0.85）
            # 一路传染到成片。P21 场景 14 就是在这里出成了写实便利店（货架包装、
            # 地砖反光都是照片级），导致 s14/s17 两镜被判"画风跑偏"。
            # 所以反写实句必须在主图上写死，而不是等 QC 去抓。
            _flat,
            tail) if x)

    if part == "angle2":
        # 第二角度：给美术和首帧一个"反向机位"参考，必须同空间同光
        return ", ".join(x for x in (
            space, "the same location seen from the opposite camera angle",
            "medium-wide shot from the other end of the space looking back",
            "identical architecture, identical furniture layout, identical lighting",
            era_anchor, _scale, light, "unoccupied empty space",
            "no people, no human figure, no silhouette, no crowd",
            lock, _medium_pos(preset), tail) if x)

    if part == "plan":
        # 顶视平面草图：这是工具图，故意不吃画风锁 —— 套上 anime/3D 词会变成插画版
        # 的"俯视图"，家具比例全丢。用中性制图语言。
        # 【P45·2026-12-29】户外场景不能画成室内平面图：P45 场景 13「归墟海畔」
        # （海边悬崖 + 石灯塔）的平面格出的是一张**带房间隔墙、桌椅、卫生间**的
        # 室内户型图——那句 "walls, door openings, furniture footprints" 是写死的。
        # 外景改画场地平面：海岸线 / 崖边 / 礁石 / 路径 / 主体建筑基座轮廓。
        if _interior:
            return ", ".join(x for x in (
                f"simple top-down floor plan of {space}",
                "thin clean pencil line drawing on warm beige paper",
                "walls, door openings, furniture footprints and the main aisle drawn as simple outlines",
                "orthographic top view, flat technical drawing, muted beige and grey palette",
                "no perspective, no shading", elems) if x)
        return ", ".join(x for x in (
            f"simple top-down site plan of {space}",
            "thin clean pencil line drawing on warm beige paper",
            "open-air site layout: coastline, cliff edge, rock outcrops, footpath and the "
            "footprint of the main structure drawn as simple outlines",
            "orthographic top view, flat technical drawing, muted beige and grey palette",
            "no interior room partitions, no furniture footprints, no floor tiles",
            "no perspective, no shading", elems) if x)

    # detail：材质与光影微距（场景板右下格）
    # 【实测 2026-12-07】只写 "close-up detail of ..." 时 Qwen 画的是"换个机位的中景"，
    # 看不出材质。必须明确"填满画面 / 微距镜头 / 不要宽视角"。
    # 另外关键词不能把 elements 整串丢进去（"seats, handrails, mirror, ticket" 四件并列
    # → 模型画回一排座椅）；只取一个元素做特写主体。
    focus = _material_focus(elems, space)
    head = (f"extreme close-up of {focus}" if " and " in focus
            else f"extreme close-up of one {focus}")
    return ", ".join(x for x in (
        head, "only a small patch of the surface is visible",
        "the detail fills the entire frame, macro lens, raking light across the surface",
        "visible material grain, worn edges, dust and scratches", light,
        "shallow depth of field, no wide view of the whole room", lock, tail) if x)


def prop_part_prompt(slots: dict, preset: str, part: str, *, flat: bool = False,
                     surface_text: str = "", name: str = "", lifelike: bool = True,
                     card: bool = False) -> str:
    """道具板单格提示词。

    `surface_text`（牌面/券面上的字）**不再进提示词**（2026-12-07 改）：用户明确
    「文字都由代码渲染」。牌面文字改在拼版末尾用 `_text_strip()` 出一张可读的中文
    样张，模型那边一个字都不写 —— 否则一定是一屏伪字。
    """
    from ..style_presets import lifelike_tokens, quality_suffix, style_lock_for
    subject = _clip(slots, "subject", 30) or (name or "").strip()
    material = _clip(slots, "material", 12)
    details = _clip(slots, "details", 20)
    era = _era_ok(_clip(slots, "era", 6))
    lock = style_lock_for("prop", preset)
    tail = ", ".join(x for x in (
        lifelike_tokens(preset, human=False) if lifelike else "",
        quality_suffix(preset, human=False)) if x)
    # 【#318】实物比例锚：查得到真实尺寸的常用物品（怀表/手机/身份证/A4…）直接把
    # cm 边界写进提示词。此前"这东西多大"全靠模型先验，同一句 "pocket watch"
    # 能画出 4cm 也能画出 25cm。
    try:
        from .real_scale import object_clause as _obj_clause
        _scale = _obj_clause(f"{subject} {details}", name)
    except Exception:
        _scale = ""
    # 【#388-V】徽章/警徽的工艺锚：不给工艺，底模只给一枚光面铜片 + 安全别针
    try:
        from ..style_presets import badge_spec_text as _badge_text
        _badge = _badge_text(name, slots)
    except Exception:
        _badge = ""
    # 【#196 用户口径】"文字既然可以通过模型直接生成，之前的程序生成可以删除"。
    # 原来这里要求表面完全无字、由程序贴，结果是模型只能画伪字、程序再抹掉重贴，
    # 且贴出来的字不跟道具角度（用户否决过两轮）。现在改成把原文交给模型自己写：
    # 实测 Qwen-Image 2.1 一次就把「死亡登记簿」五个中文字写对，且自带透视与材质。
    def _first_line(key: str, n: int = 12) -> str:
        v = str(slots.get(key) or "").replace("\\n", "\n")
        return (v.split("\n")[0] if v else "").strip()[:n]

    _tc = _first_line("text_content")
    _bc = _first_line("back_content")
    # 【#196】拆解层常不给 `back_content`，但 `paper_spec.back` 有现成的背面标题
    # （名单=内部调度批注、票=乘车须知、报告=复检记录）。不回退就会渲染成
    # "背面是白纸"，等于放弃"正反面必须不同"这条口径。
    if not _bc:
        _ps = slots.get("paper_spec")
        if isinstance(_ps, dict):
            _bd = _ps.get("back")
            if isinstance(_bd, dict):
                _bc = str(_bd.get("title") or "").strip()[:12]
    if not _bc and _tc:
        # 连 spec 都没有：至少让背面不重复正面（用户规则：两面内容不得相同）。
        _bc = "背面留白，仅一枚骑缝章"
    blank_surface = ("the surface is plain and unmarked: no brand name, no logo, "
                     "no engraved lettering, no decorations")

    if flat and card:
        # 【#285】硬质卡片分支：工牌/门禁卡/证件/银行卡不是"一张纸"。
        # 走纸类模板时提示词会写 "the sheet is printed with Chinese text ... in aligned
        # rows"，模型于是把**表格**印在卡面上（P14 s5 特写镜把这表格当了画面）。
        # 卡片只给证件版式：照片框 + 姓名行 + 编号行 + 部门行，背面磁条/条码。
        # 也不注入 paper_spec 的表格行——那是纸的写法。
        _card_body = (f'printed in correct Chinese on the card face: "{_tc}"' if _tc
                      else "printed with a photo box, a name line, a number line "
                           "and a small department line, all in correct Chinese")
        if part == "hero":
            return ", ".join(x for x in (
                f"product photograph of exactly one single rigid plastic {subject}, "
                "thumbnail size 85.6mm by 54mm, rounded corners, glossy laminate surface "
                "with a few rain droplets, a punched lanyard hole at the top edge",
                _card_body,
                "the card is a real object lying at a slight three-quarter tilt on a plain "
                "surface with a soft shadow, not a sheet of paper, not a printout",
                "no table, no rows of a list, no annotation labels beside it, no colour "
                "swatches, no dimension lines, no parchment board, no design sheet layout",
                "wide clean margins, no garbage symbols, no repeated letters, no watermark",
                era, "soft neutral grey studio background", lock, tail) if x)
        if part == "ortho":
            _front = f'Chinese characters "{_tc}"' if _tc else "a photo box and a name line"
            _back = f'Chinese characters "{_bc}"' if _bc else \
                "a black magnetic stripe and a printed barcode"
            return ", ".join(x for x in (
                f"two flat product views of exactly one rigid plastic {subject}, "
                "front face on the left and back face on the right, same card",
                f"the left face carries {_front}, the right face carries {_back}, "
                "the two faces never show the same content",
                "glossy plastic laminate, rounded corners, punched lanyard hole, "
                "no paper texture, no fibre",
                "no table, no list rows, no annotation labels, no swatch row",
                "plain neutral grey background, no perspective", lock) if x)
        return ", ".join(x for x in (
            f"macro close-up of the surface of a rigid plastic {subject}",
            "glossy laminate sheen, fine scratches, a few water droplets, the moulded "
            "rounded edge of the card in frame",
            "no lettering, no table, no printed rows, no watermark", lock, tail) if x)

    if flat:
        if part == "hero":
            # 【实测 2026-12-07】只写 "partly illegible" 三版都还是满纸伪英文名字。
            # 根因是 `details`（"white paper with handwritten names, red pen ink"）被原样
            # 注入 —— 等于命令模型把"很多名字"写出来。这一格**不注入 details**。
            # 【2026-12-09】红圈也撤掉了：圈要落在某个名字上，模型随手圈一个空圈对不上，
            # 【#196】改为由模型自己写（`_body` 里给中文原文），程序贴字已下线。
            # 纸面正文由模型自己写（原来这里要求"完全空白纸"，等于逼它画伪字）
            # 【#196】只给一行表头时，模型就只画一行表头，纸看着还是半空。
            # 有结构化 `paper_spec.rows` 就把表头 + 前 3 行拼进引号，让它排出表格。
            _body_txt = _tc
            _ps0 = slots.get("paper_spec")
            if isinstance(_ps0, dict) and _ps0.get("rows"):
                _hd = " ".join(str(x) for x in (_ps0.get("header") or ()))
                _rs = [" ".join(str(c) for c in r if str(c).strip())
                       for r in (_ps0.get("rows") or [])[:3]]
                # 【#196 实测】原来用 " / " 串联，模型把斜杠本身也当纸面文字印了上去
                # （「备注 / 01 陈默 07 已上车 /」）。分隔符必须写成自然语言分句。
                _bits = ([f'a header row "{_hd}"'] if _hd else []) + \
                        [f'one row reading "{x}"' for x in _rs if x]
                _body_txt = "above a table with " + ", ".join(_bits) if _bits else _tc
            _body = (f'the sheet is printed with Chinese text: {_body_txt}, '
                     "the characters are correct and sharp, arranged in aligned rows "
                     "following the paper surface") if _body_txt else \
                "the sheet is plain paper with no lettering"
            return ", ".join(x for x in (
                f"top-down view of the single {subject} lying flat and centered",
                "slight curl at the paper edges, even soft studio light",
                _body,
                "wide clean margins, no garbage symbols, no repeated letters, "
                "no watermark",
                era,
                "warm beige parchment background", lock, tail) if x)
        if part == "ortho":
            # 【实测 2026-12-07】写了 "no lettering" 还是给了满纸大红字（模型把 details
            # 里的 "handwritten names" 当真了）。正反面格**不带 details**，且把"完全空白"
            # 说到最重，画面内容交给 hero 格表达即可。
            # 正反面格也要写字：用户口径是"纸类道具须区分正反面，背面内容不得与正面相同"，
            # 两面都空白就看不出差别，模型反而会各画一堆伪字。
            _front = f'Chinese characters "{_tc}"' if _tc else "plain paper"
            _back = f'Chinese characters "{_bc}"' if _bc else "blank clean paper"
            return ", ".join(x for x in (
                f"flat orthographic illustration of exactly one {subject}",
                "front face on the left and back face on the right, side by side, "
                "same paper stock, same wear",
                f"the left face carries {_front}, the right face carries {_back}, "
                "the two faces never show the same content",
                "no garbage symbols, no repeated letters, no watermark",
                "plain warm beige background, no perspective", lock) if x)
        # 【实测 2026-12-07】这一格写 `loose unreadable handwriting strokes` 时，模型真的
        # 排了一屏**中文伪字**（"拿手哥是…"），比英文伪字更刺眼。纸纹格只要材质，
        # 不要任何字形 —— 把 handwriting 整个词撤掉，改成纤维 + 墨渗。
        return ", ".join(x for x in (
            # 【#196 实测】原来写"整张纸铺满画面 + 不许有字"，模型反而在纸面上
            # 排了一屏伪英文（prop 11 的 detail 格："WOWHIE IOTLIIIES…"）。改成
            # 只拍撕口边缘的纤维剖面，画面里没有大面积纸面，就没有地方写字。
            f"extreme macro of the torn edge of the {subject}",
            "the ragged fibre fringe and the thin cross-section of the sheet fill the whole "
            "frame, photographed straight from above at minimum focus distance",
            "paper fibre texture, ink bleeding into the fibres, worn and creased thin edges, "
            "no thickness, no bulk",
            "no characters, no letters, no writing of any kind, no lines of printed text",
            material,
            "flat even soft light, no raking shadows, no side shadow, warm beige paper tone",
            lock, tail) if x)

    if part == "hero":
        # 【#196】书册/牌子这类非平铺道具：封面标题不再由程序贴（用户指出贴上去的字
        # "没按书本实际角度平行，横在那里"），改为把书名给模型，透视由它自己算。
        if _tc:
            _surface = (f'the cover bears legible Chinese characters "{_tc}", characters '
                        "correct and sharp, following the cover's own perspective")
        else:
            _surface = blank_surface
        return ", ".join(x for x in (
            f"three-quarter view of the single {subject}, centered and dominant",
            material, details, _badge, _surface, era, (_scale if part == "hero" else ""),
            "warm beige parchment background, studio product lighting, soft contact shadow",
            lock, tail) if x)
    if part == "ortho":
        # 【实测 2026-12-07】写 "front view, then side view, then top view" 时 Qwen 只是把
        # 同一支笔**摆了三遍**（三个完全同角度），信息量为零。要它真的换视角，必须把
        # "三格各自看到什么"讲清楚，并且点名"不要三个一样的"。
        return ", ".join(x for x in (
            f"three different views of the same {subject}, arranged in a row, evenly spaced",
            "left: long full side profile; middle: head-on view looking straight at the tip end, "
            "foreshortened; right: top-down view of the whole object from directly above",
            "each view looks clearly different from the others, not three copies of the same angle",
            "identical shape, identical material and color in all three",
            (f'where the cover is visible it shows the same Chinese characters "{_tc}"'
             if _tc else ""),
            material, _badge, _scale, "thin grey outline, plain warm beige background", lock) if x)
    return ", ".join(x for x in (
        f"extreme close-up of the surface of the {subject}",
        "the surface fills the entire frame", details, material, blank_surface,
        "raking light, macro texture, fine scratches and wear, warm beige background",
        lock, tail) if x)


# ---------------------------------------------------------------------------
# 拼版工具
# ---------------------------------------------------------------------------
def _norm_bg(im, target="PARCH", tol: int = 34):
    """把分格图的"白/米白摄影棚底"统一成板底色，消除贴图接缝。

    【为什么需要】contain 贴图时图片比框窄或矮会露出板底色，而模型给的底经常是
    纯白 → 出现一块比周围更白的"贴片"，看着像贴错图（圆珠笔多视图格实测 2026-12-07）。
    只处理"四角同色且很亮"的图（摄影棚底），实景/深底图原样不动。
    """
    from PIL import Image
    import numpy as np
    base = (240, 233, 218) if target == "PARCH" else target
    im = im.convert("RGB")
    w, h = im.size
    if w < 8 or h < 8:
        return im
    px = im.load()
    corners = [px[2, 2], px[w - 3, 2], px[2, h - 3], px[w - 3, h - 3]]
    c0 = corners[0]
    if max(max(abs(a - b) for a, b in zip(c, c0)) for c in corners) > 18:
        return im                                   # 四角不同色 → 实景，别动
    if sum(c0) / 3 < 205:
        return im                                   # 底本身不亮 → 深底，别动
    out = np.array(im, dtype=np.uint8)
    a = out.astype(np.int16)
    bright = (a[:, :, 0] > 205) & (a[:, :, 1] > 200) & (a[:, :, 2] > 185)
    spread = a.max(axis=2) - a.min(axis=2)
    out[bright & (spread < tol)] = base
    return Image.fromarray(out)


def _paste_contain(board, draw, src, box, label: str = "", label_font=None):
    """把一张图 contain 进 box（不裁内容），可选在下方写中文标签。"""
    from PIL import Image
    x, y, bw, bh = box
    draw.rectangle([x, y, x + bw, y + bh], outline=LINE, width=2)
    if src:
        try:
            with Image.open(src) as im:
                im = _norm_bg(im.convert("RGB"))
                sc = min(bw / im.width, bh / im.height)
                im = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))),
                               Image.LANCZOS)
                board.paste(im, (x + (bw - im.width) // 2, y + (bh - im.height) // 2))
        except Exception as e:
            print(f"[design_board] paste {src} failed: {e}")
    if label:
        f = label_font or _font(28)
        tw = draw.textlength(label, font=f)
        draw.text((x + (bw - tw) / 2, y + bh + 12), label, font=f, fill=INK)
    return box


def _wrap(draw, text: str, font, max_w: int) -> list[str]:
    """按像素宽度折行：英文按空格断词，中文按字断（msyh 有拉丁字形，混排也走这条）。"""
    text = " ".join(str(text or "").split())
    if not text:
        return []
    lines, cur = [], ""
    for tok in _tokens(text):
        cand = cur + tok
        if draw.textlength(cand, font=font) <= max_w or not cur:
            cur = cand
        else:
            lines.append(cur.rstrip())
            cur = tok.lstrip()
    if cur.strip():
        lines.append(cur.rstrip())
    return lines


def _tokens(text: str) -> list[str]:
    """切成"不会被拆坏的块"：连续 ASCII 词 + 单个 CJK 字。"""
    out, buf = [], ""
    for ch in text:
        if ch.isascii() and not ch.isspace():
            buf += ch
        else:
            if buf:
                out.append(buf + (" " if ch == " " else ""))
                buf = ""
            if not ch.isspace():
                out.append(ch)
    if buf:
        out.append(buf)
    return out


def _info_block(draw, box, title: str, rows: list[tuple[str, str]], max_lines: int = 3):
    """信息栏：标题 + 「标签：值」，值自动折行。

    字号会按内容多少自动降一档（24 → 22 → 20）—— 槽位文本长短差别很大
    （"modern night" vs 一整句 light），固定字号要么留一大片空、要么把最后两行裁掉。
    文本区宽度足够时（场景/道具的栏都是 500+ px），大部分条目一行就能放下。
    """
    x, y, bw, bh = box
    draw.rectangle([x, y, x + bw, y + bh], outline=LINE, width=2)
    draw.text((x + 20, y + 14), title, font=_font(28), fill=INK)
    top = y + 58
    avail = y + bh - 12 - top
    key_w = 96
    plan: list[tuple[str, list[str]]] = []
    f_k = f_v = None
    lh = 30
    for fs, _lh in ((24, 30), (22, 27), (20, 25)):
        f_k, f_v, lh = _font(fs), _font(fs - 1), _lh
        plan = []
        total = 0
        for k, v in rows:
            if not str(v or "").strip():
                continue
            lines = _wrap(draw, str(v), f_v, bw - key_w - 40)[:max_lines]
            plan.append((k, lines))
            total += len(lines) * lh + 10
        if total <= avail:
            break
    cy = top
    for k, lines in plan:
        if cy + lh > y + bh - 8:
            break
        draw.text((x + 20, cy + 2), k, font=f_k, fill=SUB)
        for ln in lines:
            if cy + lh > y + bh - 6:
                break
            draw.text((x + key_w + 20, cy), ln, font=f_v, fill=INK)
            cy += lh
        cy += 10


def _palette(src, n: int = 5) -> list[tuple[int, int, int]]:
    """配色卡：**主体色优先**的直方图取色。

    演进过程（别再退回旧写法）：
    1. 第一版 "一处平均色 + 明度阶梯" → 五块几乎同色，没有信息量。
    2. 第二版 "五个区域各取平均" → 夜景场景勉强能用，但**主体是黑色小物件、画面大面积
       米白背景**时（圆珠笔/名单纸），五块全取到背景色，色卡变成一片米色（实测
       2026-12-07 圆珠笔板 #E1D4BB / #EFE2C9 / ... 全是背景）。
    3. 现在：先量化统计全图颜色，把"与四角背景色接近"的部分剔掉，剩下的按出现频次
       取前 n 个、彼此色差 ≥ 40。数量不够时才用背景的明度阶梯补齐，保证永远是 5 块。
    """
    from PIL import Image
    try:
        with Image.open(src) as im:
            im = im.convert("RGB")
            small = im.resize((160, max(1, int(160 * im.height / max(1, im.width)))),
                              Image.LANCZOS)
            w, h = im.size
            bg = im.crop((0, 0, max(1, w // 12), max(1, h // 12))) \
                .resize((1, 1), Image.LANCZOS).getpixel((0, 0))[:3]
    except Exception as e:
        print(f"[design_board] palette open failed: {e}")
        return [(150, 140, 125)] * n

    # 量化到 5bit/通道再计数
    counts: dict[tuple[int, int, int], int] = {}
    px = small.load()
    for y in range(small.height):
        for x in range(small.width):
            r, g, b = px[x, y][:3]
            counts[(r >> 3, g >> 3, b >> 3)] = counts.get((r >> 3, g >> 3, b >> 3), 0) + 1

    def dist(c1, c2):
        return max(abs(a - b) for a, b in zip(c1, c2))

    picked: list[tuple[int, int, int]] = []
    body_n = max(1, n - 1)          # 最后一格固定留给"画面底色"，见下
    for key, _cnt in sorted(counts.items(), key=lambda kv: -kv[1]):
        c = tuple(v * 8 + 4 for v in key)
        if dist(c, bg) < 46:            # 背景 / 留白，先跳过
            continue
        if any(dist(c, p) < 40 for p in picked):   # 与已选色太近，跳过
            continue
        picked.append(c)
        if len(picked) >= body_n:
            break

    if len(picked) < body_n:
        # 主体色不够（极简画面）：用背景明度阶梯补，仍保留已选的主体色
        base = tuple(int(v) for v in bg)
        for s in (78, 46, 18, -22, -56, -92):
            if len(picked) >= body_n:
                break
            c = tuple(max(0, min(255, v + s)) for v in base)
            if all(dist(c, p) >= 26 for p in picked):
                picked.append(c)

    # 最后一格 = 画面底色（纸张米白 / 背景色）。必须显式保留，否则一张"白纸 + 红笔"
    # 的板会给出五块红，读不出"这道具本来是什么纸"。（2026-12-07 名单板实测）
    picked = picked[:body_n]
    picked.append(tuple(int(v) for v in bg))
    while len(picked) < n:
        picked.append(tuple(max(0, min(255, int(v) - 40)) for v in bg))
    return picked[:n]


def _swatch_block(board, draw, box, title: str, src, compact: bool = False):
    """色卡：标题在左上，色块一行铺开，色号写在块内底部（块矮时写在块下）。"""
    x, y, bw, bh = box
    draw.rectangle([x, y, x + bw, y + bh], outline=LINE, width=2)
    draw.text((x + 20, y + 12), title, font=_font(26), fill=INK)
    cols = _palette(src, 5)
    pad = 20
    top = y + 54
    cw = (bw - pad * 2 - 12 * (len(cols) - 1)) // len(cols)
    ch = max(36, min(bh - (top - y) - 34, 120))
    for i, c in enumerate(cols):
        sx = x + pad + i * (cw + 12)
        draw.rectangle([sx, top, sx + cw, top + ch], fill=c, outline=(176, 164, 146))
        hexs = "#%02X%02X%02X" % c
        f = _font(17)
        tw = draw.textlength(hexs, font=f)
        draw.text((sx + (cw - tw) / 2, top + ch + 6), hexs, font=f, fill=SUB)


def _title(draw, cw: int, name: str, kind_cn: str, right: str = ""):
    f_name = _font(56)
    shown = name or kind_cn
    draw.text((24, 20), shown, font=f_name, fill=INK)
    nw = draw.textlength(shown, font=f_name)
    draw.text((24 + nw + 24, 40), kind_cn, font=_font(28), fill=SUB)
    if right:
        f_r = _font(28)
        rw = draw.textlength(right, font=f_r)
        draw.text((cw - 24 - rw, 42), right, font=f_r, fill=SUB)


# ---------------------------------------------------------------------------
# 场景设计板
# ---------------------------------------------------------------------------
SCENE_BOARD_W = 1480
SCENE_BOARD_H = 1180          # 兜底高度；实际高度按内容算（见 _grid_scene_boxes）

# 【#317 比例一致性】版式改成"格子比例 = 原料图比例"，不再写死像素框。
# 旧版框是手填的：主视角 900×506（16:9 勉强对）、右列三格 508×270（1.88）、
# 材质格原料是 1024×768（1.33）却被塞进 1.88 的框 —— `_paste_contain` 按 min() 缩放，
# 于是每格左右各留 148px 白条，四格的白边宽度、主体缩放比各不相同，
# 读起来就是"各格比例不协调"。现在格子高度由 `_cell_h()` 按图算，
# 同宽的格子缩放比相同，contain 即铺满，**永不留白条**。
SCENE_COL_L, SCENE_COL_LW = 24, 900      # 左列：主视角 + 信息栏 + 色卡
SCENE_COL_R, SCENE_COL_RW = 948, 508     # 右列：第二视角 / 平面布局 / 材质
SCENE_TOP, SCENE_GAP = 112, 48           # 顶栏高度 / 格间距（label 写在本格下 12px，高约 34）
SCENE_INFO_H, SCENE_SWATCH_H = 320, 142


def _src_ratio(src, default: float = 16 / 9) -> float:
    """取一张原料图的宽高比；取不到就用缺省（绝不抛错，别让拼版因为一张图挂掉）。"""
    from PIL import Image
    try:
        with Image.open(src) as im:
            return (im.width / im.height) if im.height else default
    except Exception:
        return default


def _cell_h(box_w: int, src, default: float = 16 / 9) -> int:
    """按原料图真实比例算格子高度。

    格子比例 == 图比例时，`_paste_contain` 的 `min(bw/iw, bh/ih)` 两侧相等，
    缩放到边即铺满 —— 没有白条、没有额外缩放，同宽格子的主体缩放比天然一致。
    """
    return max(40, int(round(box_w / _src_ratio(src, default))))


def _grid_scene_boxes(got: dict):
    """算场景板四格 + 信息栏 + 色卡的框，并给出画布高度。

    右列三格的高度各按自己的原料图算（主/二角度/平面 1216×688=16:9，材质 16:9），
    所以右列三格等高等宽；左列主视角 900 宽，缩放比 = 508/900 与右列一致。
    """
    main_h = _cell_h(SCENE_COL_LW, got.get("main"))
    boxes, y = {}, SCENE_TOP
    for key in ("angle2", "plan", "detail"):
        h = _cell_h(SCENE_COL_RW, got.get(key))
        boxes[key] = (SCENE_COL_R, y, SCENE_COL_RW, h)
        y += h + SCENE_GAP
    right_bottom = y - SCENE_GAP + 40          # 最后一格的标签
    info_y = SCENE_TOP + main_h + SCENE_GAP
    boxes["main"] = (SCENE_COL_L, SCENE_TOP, SCENE_COL_LW, main_h)
    boxes["info"] = (SCENE_COL_L, info_y, SCENE_COL_LW, SCENE_INFO_H)
    boxes["swatch"] = (SCENE_COL_L, info_y + SCENE_INFO_H + 34, SCENE_COL_LW, SCENE_SWATCH_H)
    height = max(right_bottom, boxes["swatch"][1] + SCENE_SWATCH_H) + 26
    return boxes, max(SCENE_BOARD_H, height)


def compose_scene_board(got: dict, pid, eid, seed: int, name: str, slots: dict,
                        out_dir: Path, plain_src=None):
    """拼场景设计板。返回 `(board_path, main_plain_path)`。

    `main_plain_path` 是主视角的**纯净单图**（无框线无文字），单独入库给分镜当环境
    参考用 —— 整张板带 `design_sheet` 标记，分镜那边会主动跳过。

    `plain_src`（#289）：入库那张纯净主图可以不是版面上的横版主视觉，而是**按项目画幅
    单独出的竖版主视角**。9:16 剧里用横图当锚，`_scene_init_image` 只能 cover 裁中间
    一条竖条，环境信息大半被切掉，是"场景每镜都不一样"的来源之一。
    """
    from PIL import Image, ImageDraw
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    boxes, board_h = _grid_scene_boxes(got)
    board = Image.new("RGB", (SCENE_BOARD_W, board_h), PARCH)
    draw = ImageDraw.Draw(board)
    f_lab = _font(28)

    _paste_contain(board, draw, got.get("main"), boxes["main"], "主视角 · 建立镜头", f_lab)
    _paste_contain(board, draw, got.get("angle2"), boxes["angle2"], "第二视角", f_lab)
    _paste_contain(board, draw, got.get("plan"), boxes["plan"], "平面布局（顶视）", f_lab)
    _paste_contain(board, draw, got.get("detail"), boxes["detail"], "材质与光影", f_lab)

    _info_block(draw, boxes["info"], "场景信息", [
        ("空间", slots.get("space", "")),
        ("时代", slots.get("era", "")),
        ("要素", slots.get("elements", "")),
        ("光线", slots.get("light", "")),
        ("氛围", slots.get("mood", "")),
    ])
    _swatch_block(board, draw, boxes["swatch"], "配色", got.get("main"))

    right = "  ".join(x for x in (str(slots.get("era") or "").strip(),
                                  str(slots.get("mood") or "").strip()) if x)
    _title(draw, SCENE_BOARD_W, name, "场景设计图", right)

    board_path = _uniq_path(out_dir / f"p{pid}_scene{eid}_board_{seed}.png")
    board.save(board_path)

    # 主视角纯净图：分镜环境参考（无框线、无标签、无拼版）
    main_path = None
    src = plain_src or got.get("main")
    if src:
        try:
            main_path = _uniq_path(out_dir / f"p{pid}_scene{eid}_main_{seed}.png")
            with Image.open(src) as im:
                im.convert("RGB").save(main_path)
        except Exception as e:
            print(f"[design_board] scene main copy failed: {e}")
            main_path = None
    return board_path, main_path


# ---------------------------------------------------------------------------
# 道具设计板
# ---------------------------------------------------------------------------
PROP_BOARD_W = 1480
PROP_BOARD_H = 1200          # 兜底高度；实际高度按内容算（见 _grid_prop_boxes）

# 【#317 比例一致性】和场景板同一套规矩：格子比例 = 原料图比例。
# 旧框是手填的 620×600 / 788×400 / 788×300，而原料是 1024×1024 / 1216×832 / 1216×512，
# `_paste_contain` 按 min() 缩放 → 多视图那格只画到 585 宽、左右各空 100px，
# 三格的空边宽度与主体缩放比全不一样，"设计图"看着就是几块大小不一的贴纸。
# 现在高度按图算：hero 620×620（1:1）、多视图 788×539（1.46）、材质 788×332（2.375），
# 服饰版主视图 1024×1216 时自动变 620×736，不用再改版式。
PROP_COL_L, PROP_COL_LW = 24, 620
PROP_COL_R, PROP_COL_RW = 668, 788
PROP_TOP, PROP_GAP = 112, 48
PROP_INFO_H, PROP_SWATCH_H = 400, 200

CATEGORY_CN = {"core": "核心叙事道具", "bond": "角色连接道具", "ambient": "环境氛围道具"}


def _grid_prop_boxes(got: dict):
    """算道具板四格 + 信息栏 + 色卡的框，并给出画布高度（宽固定 1480）。"""
    hero_h = _cell_h(PROP_COL_LW, got.get("hero"), 1.0)
    o_h = _cell_h(PROP_COL_RW, got.get("ortho"), 1216 / 832)
    d_h = _cell_h(PROP_COL_RW, got.get("detail"), 1216 / 512)
    y = PROP_TOP + o_h + PROP_GAP
    boxes = {
        "hero": (PROP_COL_L, PROP_TOP, PROP_COL_LW, hero_h),
        "info": (PROP_COL_L, PROP_TOP + hero_h + PROP_GAP, PROP_COL_LW, PROP_INFO_H),
        "ortho": (PROP_COL_R, PROP_TOP, PROP_COL_RW, o_h),
        "detail": (PROP_COL_R, y, PROP_COL_RW, d_h),
        "swatch": (PROP_COL_R, y + d_h + PROP_GAP, PROP_COL_RW, PROP_SWATCH_H),
    }
    height = max(boxes["info"][1] + PROP_INFO_H,
                 boxes["swatch"][1] + PROP_SWATCH_H) + 30
    return boxes, max(PROP_BOARD_H, height)




def _paper_content_panel(board, draw, box, spec: dict, caption: str = ""):
    """纸类道具的"纸面内容"面板：**表格式中文样张**，由程序排版。

    【2026-12-08 现场（项目 6 system_list / bus_ticket）】用户："前两张设计图不应该是
    白纸，而是应该上面有内容的，内容不见了"。原因有两个：① 拆解层没给 `text_content`，
    样张分支直接不进（`system_list`）；② 给了但是英文 slug（`bus_ticket` 的
    `text_content` 就是字面量 "bus_ticket"），印出来是一串英文标识符。
    纸类道具的设计图必须"看得出这是什么纸"，所以这里按道具类型（名单/车票/报告）
    自动排一份中文内容：表头 + 多行 + 红笔圈记号，画面里仍然一个字都不交给模型。
    """
    x, y, bw, bh = box
    draw.rectangle([x, y, x + bw, y + bh], outline=LINE, width=2)
    _cap = (caption + " · " if caption else "") + "内容参照（模型按此书写）"
    draw.text((x + 20, y + 12), _cap, font=_font(22), fill=SUB)
    f_n = _font(18)
    note = str(spec.get("note") or "")
    if note:
        nw = draw.textlength(note, font=f_n)
        draw.text((x + bw - 20 - nw, y + 15), note, font=f_n, fill=SUB)

    # 纸面标题（居中）
    f_t = _font(34)
    title = str(spec.get("title") or "")
    tw = draw.textlength(title, font=f_t)
    ty = y + 52
    draw.text((x + (bw - tw) / 2, ty), title, font=f_t, fill=INK)
    ty += 54
    draw.line([x + 40, ty, x + bw - 40, ty], fill=LINE, width=2)

    rows = spec.get("rows") or []
    header = spec.get("header") or ()
    ncol = max(1, len(header) or (len(rows[0]) if rows else 1))
    col_w = (bw - 120) // ncol
    f_c = _font(24)
    row_h = 40
    ty += 16
    if header:
        cx = x + 60
        for i, h in enumerate(header):
            draw.text((cx, ty), str(h), font=_font(23), fill=SUB)
            cx += col_w
        ty += 36
        draw.line([x + 50, ty, x + bw - 50, ty], fill=LINE, width=1)
        ty += 10
    mark = spec.get("mark_row", -1)
    for ri, row in enumerate(rows):
        cx = x + 60
        if isinstance(mark, int) and mark >= 0 and ri == mark:
            draw.rounded_rectangle([x + 44, ty - 6, x + bw - 44, ty + row_h - 4],
                                   radius=14, outline=(198, 58, 42), width=3)
        for i, cell in enumerate(row):
            draw.text((cx, ty), str(cell), font=f_c, fill=INK)
            cx += col_w
        ty += row_h
        if ty + row_h > y + bh - 6:
            break


_PAPER_KIND_KEYS = (
    ("manifest", ("manifest", "list", "roster", "ledger", "名单", "名册", "表")),
    ("ticket", ("ticket", "stub", "票")),
    ("report", ("report", "记录", "报告")),
    # 【#193】便条/纸条/折叠纸：项目 9 的「折叠纸」subject 是 "folded paper with text"，
    # 前三类一个都不命中 → 落 generic 分支，纸面只有一行标题 = 用户说的白纸。
    # 放在最后，避免 "list"/"票" 这类更具体的类型被宽泛的 "纸/paper" 抢走。
    ("note", ("note", "便条", "纸条", "字条", "手札", "信纸", "paper", "纸", "letter")),
)


def paper_content_spec(name: str, slots: dict, cast: list[str] | None = None) -> dict:
    """按道具类型给一份中文纸面内容（名单 / 车票 / 报告）。外层包装，见下。

    `cast`：本项目的角色名（真实存在于剧本里的名字）。名单类纸面在拆解层没给
    text_content 时，用它排版面 —— 以前只能排一列「—」，用户看到的就是"一张没人名的
    排班表"（P27）。用项目角色名不算编造，剧本里本来就有人。
    """
    return _apply_back_content(_paper_content_spec_raw(name, slots, cast), slots)


def _apply_back_content(spec: dict, slots: dict) -> dict:
    """拆解层若给了中文 `back_content`，用它当背面标题。

    只在**背面本来就有内容**的纸上替换标题；背面留白的纸（generic/given）不去
    脑补，除非拆解层明确写了 back_content —— 那时才破例排一格。
    """
    bk = str((slots or {}).get("back_content") or "").strip()
    if not (bk and _is_cjk(bk) and len(bk) <= 20):
        return spec
    spec = dict(spec)
    b = spec.get("back")
    if isinstance(b, dict):
        b = dict(b)
        b["title"] = bk
    else:
        b = {"title": bk, "header": ("项", "内容"),
             "rows": [("备注", "按剧情补充")], "mark_row": -1}
    spec["back"] = b
    return spec


_KV_TABLE_HINT = ("序号", "座位", "站名", "班次", "单价", "数量")


def _kv_rows(raw: str):
    """把 `死者姓名：林晚；死亡时间：…；登记编号：…` 解析成 [("键", "值")]。

    【#196】原来所有纸类都往名单/票/报告三个模板里套，于是「死亡登记簿」的
    内容参照面板排出了「末班车 · 乘客名单」——道具名和纸面内容直接打架，
    正是用户反复强调"名字要和内容对上"的那类脏数据。键值型纸面必须原样排。
    """
    txt = str(raw or "").strip()
    if not txt or not _is_cjk(txt):
        return []
    if any(w in txt for w in _KV_TABLE_HINT):     # 明显是表格，不按键值拆
        return []
    out = []
    for seg in re.split(r"[；;|\n]", txt):
        seg = seg.strip().strip("。")
        if not seg:
            continue
        m = re.split(r"[：:]", seg, maxsplit=1)
        if len(m) == 2 and m[0].strip():
            out.append((m[0].strip()[:8], m[1].strip()[:24]))
        else:
            out.append(("—", seg[:24]))
    return out[:7]


def _paper_content_spec_raw(name: str, slots: dict, cast: list[str] | None = None) -> dict:
    """按道具类型给一份中文纸面内容（名单 / 车票 / 报告）。

    【为什么不能直接用 `slots.text_content`】实测项目 6：`system_list` 根本没有这个槽，
    `bus_ticket` 的值是字面量 "bus_ticket"（LLM 把 slug 填进去了）。所以这里只把
    **中文**的 text_content 当权威，其余一律按类型自动排。
    """
    raw = str(slots.get("text_content") or "").strip()
    low = f"{name} {slots.get('subject','')} {slots.get('purpose','')} {slots.get('details','')}".lower()
    kind = "generic"
    for k, keys in _PAPER_KIND_KEYS:
        if any(w in low for w in keys):
            kind = k
            break
    given = raw if (raw and _is_cjk(raw) and len(raw) <= 24) else ""
    # 首行若本身就是表头（「序号 姓名 座位 备注」），拿它当标题等于把表头印两次
    _title_src = given if (given and not any(w in given for w in _KV_TABLE_HINT)) else ""
    # 键值型纸面（登记簿 / 公文 / 单据）优先：标题就是道具名，正文是原文的键值行。
    _kv = _kv_rows(raw)
    if len(_kv) >= 2:
        return {"kind": "labeled",
                "title": (name if _is_cjk(name) else (given or "登记内容")),
                "header": ("项目", "内容"),
                "rows": _kv,
                "mark_row": -1,
                "note": "内容取自道具 text_content，由模型按此原文书写",
                "back": {"title": "背面签注",
                         "header": ("项", "内容"),
                         "rows": [("归档", "已扫描入库"), ("经办", "档案室 印"),
                                  ("日期", "11 月 30 日")],
                         "mark_row": -1}}
    # 【2026-12-08 二次修正】道具名本身已经中文化（乘客名单 / 公交票），regenerate 会把
    # 名字写进 `text_content`。如果继续"中文 text_content 一律当权威"，纸面就只剩一行标题，
    # 又变成用户说的"白纸，内容不见了"。所以：**类型已知时永远排表格**，中文 text_content
    # 只用来替换标题；只有类型认不出来时才退化成一行给定文字。
    if kind == "manifest":
        # 【#356】拆解层没给 text_content 时，这里原来填的是**别的剧集**的样例名单
        # （陈默/林月/周启明…，来自 P9 末班公交）。名字会被模型照抄进画面，等于把
        # 另一部片的人物表印到本项目道具上。
        # 【#388-W P27 现场】改成"一列 —"之后，用户看到的是一张**没人名的排班表**：
        # 表头齐、格子空，等于没做。名单类纸面必须有人名 —— 优先用拆解层给的行，
        # 其次用本项目角色名（剧本里的人，不算编造），都没有才留空。
        _names = [n.strip() for n in (cast or []) if str(n or "").strip()][:6]
        _rows: list[tuple[str, str, str, str]] = []
        _given = [x.strip() for x in str(slots.get("text_content") or "").splitlines() if x.strip()]
        _given = [x for x in _given if _is_cjk(x) and x != (name or "").strip()]
        for i, ln in enumerate(_given[:6], 1):
            parts = [p for p in re.split(r"[\s、,，/|]+", ln) if p]
            if not parts:
                continue
            _rows.append((f"{i:02d}", parts[0][:8],
                          (parts[1][:10] if len(parts) > 1 else "—"), "—"))
        if not _rows and _names:
            _shifts = ("夜班", "早班", "中班", "备勤", "轮休", "替班")
            for i, nm in enumerate(_names, 1):
                _rows.append((f"{i:02d}", nm[:8], _shifts[(i - 1) % len(_shifts)], "—"))
        if not _rows:
            _rows = [(f"{i:02d}", "—", "—", "—") for i in range(1, 7)]
        spec = {"kind": kind, "title": _title_src or name or "名单",
                "header": ("序号", "姓名", "班次", "备注"),
                "rows": _rows,
                "mark_row": -1,
                "blank": not (_title_src or _rows and _rows[0][1] != "—"),
                "note": ("名单按本项目角色与拆解文本排版" if _rows and _rows[0][1] != "—"
                         else "拆解层未给名单文本：只保留表单骨架，内容留空，不编造人名"),
                # 背面：不重复正面内容，只留一栏批注 + 公章（2026-12-09 用户规则：
                # 「背面的文字与正面的文字不应该相同」）
                "back": {"title": "背面批注",
                         "header": ("项", "内容"),
                         "rows": [("批注", "—"), ("签章", "—")],
                         "mark_row": -1}}
        return spec
    if kind == "ticket":
        return {"kind": kind, "title": _title_src or name or "票券",
                "header": ("项目", "内容"),
                "rows": [("线路", "—"), ("日期", "—"),
                         ("票价", "—"), ("票号", "—"), ("检票", "—")],
                "mark_row": -1,
                "blank": not _title_src,
                "note": "拆解层未给票面文本：只保留票面骨架，内容留空",
                "back": {"title": "背面须知",
                         "header": ("条款", "内容"),
                         "rows": [("一", "—"), ("二", "—"), ("三", "—")],
                         "mark_row": -1}}
    if kind == "report":
        return {"kind": kind, "title": _title_src or name or "报告单",
                "header": ("项目", "结果"),
                "rows": [("样本编号", "—"), ("送检时间", "—"),
                         ("结论", "—"), ("备注", "—")],
                "mark_row": -1,
                "blank": not _title_src,
                "note": "拆解层未给报告文本：只保留表头，内容留空",
                "back": {"title": "复检记录",
                         "header": ("次序", "结论"),
                         "rows": [("第一次", "—"), ("第二次", "—"), ("复核人", "—")],
                         "mark_row": -1}}
    if kind == "note":
        # 便条不排表头，按「字条/内容」两列写手写体的短句；背面给一段不同的批注，
        # 满足"背面不得与正面相同"的口径。
        # 内容优先用拆解层给的中文 text_content（一行一条），没有才用剧情向兜底文案——
        # 绝不能用 slots.subject（常是 "folded paper with text" 这种英文描述）。
        tc = [x.strip() for x in str(slots.get("text_content") or "").splitlines() if x.strip()]
        tc = [x for x in tc if _is_cjk(x)]
        # 【#193】拆解层有时把「剧情解释」当纸面字写进来，例如
        # 「陈默 真相线索：他曾是地下情报网核心成员，三年前因泄露名单被灭口」——
        # 这既不是便条该有的行宽，也是旁白而不是当事人会写下的话。
        # 这里剥掉旁白前缀、按标点切行、每行限宽，宁可短也不能糊成一长条。
        lines = _split_cn_lines("".join(tc), per=12, max_lines=4) if tc else []
        # 便条的行首标签会被模型当成纸面文字排上去（实测印出了「正文」两个字），
        # 所以正文行只留内容本身，键位空着。
        if not lines:
            # 【#355 冒烟实测（P22 港风歌曲）】原来这里在没有 text_content 时塞的是
            # **另一部片的样例文案**（事由「三年前那趟车」/日期「11 月 30 日」/
            # 落款「别回头」，来自 P9 末班公交）。结果 P22 的「泛黄纸片」主图、
            # 连「双卡收录机」底下那张衬纸都印上了这段字，s10 纸面特写还把剧集名
            # 「雨夜与断章」串成了歌名「断章的夏天」——成片里出现的是别人家的故事。
            # 口径：拆解层没给文本就**留白**，宁可是张干净纸，也不许编造另一部戏的内容。
            return {"kind": kind,
                    "title": (name if _is_cjk(name) else "") or "手写便条",
                    "header": (), "rows": [], "mark_row": -1, "blank": True,
                    "note": "拆解层未给 text_content：纸面留白，不编造文案",
                    "back": None}
        rows = [("", ln) for ln in lines]
        return {"kind": kind, "title": (name if _is_cjk(name) else "") or _title_src
                or "手写便条",
                # 便条没有表头。原来这里给了 ("字条","内容")，hero 格被模型
                # 当成正文排了上去，纸面上凭空多出「字条 内容」两行（#196 实测）。
                "header": (),
                "rows": rows,
                "mark_row": 0,
                "note": "内容参照；手写字迹由模型书写",
                "back": {"title": "背面批注",
                         "header": ("项", "内容"),
                         "rows": [("折痕", "对折两道"), ("笔记", "另起一行写了半个字")],
                         "mark_row": -1}}
    if given:
        return {"kind": "given", "title": given, "header": ("条目", "内容"),
                "rows": [("名称", given), ("用途", str(slots.get("purpose") or "—")[:18])],
                "mark_row": -1,
                "note": "拆解层给定的牌面文字，由模型书写",
                "back": None}          # 认不出类型的纸：背面留白
    return {"kind": "generic", "title": name or "纸面道具",
            "header": ("条目", "内容"),
            "rows": [("道具", name or "纸面道具"),
                     ("用途", str(slots.get("purpose") or "—")[:18])],
            "mark_row": -1,
            "note": "未识别纸面类型，仅保留标题示意",
            "back": None}


def paper_face(spec: dict, face: str = "front"):
    """取某一面的排版规格。返回 None 表示这一面**本来就是空白纸**（不贴字、由负向保证）。

    【2026-12-09 用户口径】「人看纸，看到的应该是有字的那面；背面有没有字看情况，
    但背面的文字与正面的文字不应该相同」。所以背面不是正面的复制：
    名单背面是调度批注、车票背面是乘车须知、报告背面是复检记录，
    认不出类型的纸背面就是纯白（既不自造字，也不复用正面内容）。
    """
    if not isinstance(spec, dict):
        return None
    if face == "back":
        b = spec.get("back")
        return b if isinstance(b, dict) else None
    return spec


# ---------------------------------------------------------------------------
# 纸面内容规格（给提示词与信息栏用，不再往图上贴字）
# ---------------------------------------------------------------------------
def ensure_paper_slots(name: str, slots: dict, cast: list[str] | None = None) -> dict:
    """拆解层兜底：纸类道具必须带"纸上印什么"（中文），并落一份可复用的 `paper_spec`。

    【2026-12-09 用户口径】「乘客名单不应该是一张空白的纸，纸上应该有乘客名单」。
    只靠 LLM 填 `text_content` 靠不住（项目 6 实测：一个是空槽，一个填的是 slug
    `bus_ticket`），所以在入库前用代码按类型生成规格，落进 prompt_json：
    `text_content` 给下游提示词/卡片看，`paper_spec` 给拼版与分镜贴字用。
    """
    if not isinstance(slots, dict) or not slots:
        return slots
    # 【#412 Q2 现场】纸艺造型物不是"带字的纸"：剪纸 / 窗花 / 纸人 / 纸扎 / 折纸 这一类，
    # 纸上**不该写字**。原判据只看 `is_flat_prop()`（扁的纸），于是「剪纸」被当成"扁平道具"
    # 走完整套 paper_spec，道具板上出现「正面·内容参照（模型按此书写）：剪纸」，
    # 出图真的把"剪纸"两个字刻进了团花中心（P43 prop2 实拍）。
    # 判据用 script_service 的同一份名单，保证与拆解侧的 #403 一口径。
    try:
        from .script_service import _NOT_TEXT_PAPER_WORDS as _NTP
        _nm = str(name or "")
        if any(w in _nm for w in _NTP) or any(w in _nm.lower() for w in _NTP):
            out = dict(slots)
            out.pop("text_content", None)
            out.pop("paper_spec", None)
            return out
    except Exception:
        pass
    try:
        from ..style_presets import is_flat_prop, is_card_prop
    except Exception:
        return slots
    _sub = str(slots.get("subject") or "")
    _det = str(slots.get("details") or "")
    # 【#285】卡片类（工牌/证件/银行卡）不生成 paper_spec 的表格行：
    # 那是"纸"的写法，注入后模型会把表格印到卡面上。
    if is_card_prop(name, _sub, _det):
        out = dict(slots)
        if not str(out.get("text_content") or "").strip() and name.strip():
            out["text_content"] = name.strip()
        out.pop("paper_spec", None)
        return out
    # 【#196】原 `is_book_prop()` 是配合"程序贴封面标题"写的，贴字下线后一并删除。
    # 这里只保留"书册类也必须有纸面内容"这一判断——书册同样要模型写出书名/内页。
    _blob = f"{name}{_sub}{_det}".lower()
    _book = any(k in _blob for k in ("簿", "册", "本子", "卷宗", "台账", "名录", "档案",
                                     "book", "ledger", "notebook", "register", "journal"))
    if not is_flat_prop(_sub, _det, name) and not _book:
        return slots
    spec = paper_content_spec(name, slots, cast)
    out = dict(slots)
    _rows_n = [r for r in (spec.get("rows") or []) if isinstance(r, (list, tuple)) and len(r) >= 2]
    _real_n = [r for r in _rows_n if str(r[1]).strip() and str(r[1]).strip() != "—"]
    _old = out.get("paper_spec") if isinstance(out.get("paper_spec"), dict) else None
    # 【#388-W 复测】老资产里存的 paper_spec 是"表头齐、人名全 —"的空壳（P27 排班表就这么
    # 画的），只补 text_content 不动 paper_spec，拼版照样是一张没人名的空表。
    # 判定：仓库里的 spec 是 manifest 且一条真名都没有，而现在算出了真名 → 整份换掉。
    _old_dead = False
    if _old and _old.get("kind") == "manifest" and _real_n:
        _old_rows = [r for r in (_old.get("rows") or []) if isinstance(r, (list, tuple)) and len(r) >= 2]
        _old_real = [r for r in _old_rows if str(r[1]).strip() and str(r[1]).strip() != "—"]
        _old_dead = not _old_real
    if not _old or _old_dead:
        out["paper_spec"] = spec
    cur = str(out.get("text_content") or "").strip()
    # 名单类的 text_content 若只是道具名本身（"排班表"），等于没有名单，一起换成真实行。
    _need_tc = (not cur) or (not _is_cjk(cur)) or (
        spec.get("kind") == "manifest" and _real_n and cur in (name, str(spec.get("title") or "")))
    if _need_tc:
        # 【#388-W】名单类纸面：text_content 直接按 spec 的行拼出来，下游
        # `_paper_text_seg()` 会把这段原文写进分镜提示词，纸上才有真的人名。
        _real = [(r[1], r[2] if len(r) > 2 else "") for r in _rows_n
                 if str(r[1]).strip() and str(r[1]).strip() != "—"]
        if spec.get("kind") == "manifest" and _real:
            out["text_content"] = "\n".join(
                f"{nm} {sh}".strip() if sh and sh != "—" else nm for nm, sh in _real)
        else:
            out["text_content"] = str(spec.get("title") or "")
    return out


def _text_strip(board, draw, box, text: str, note: str = ""):
    """牌面文字样张：板底那一条可读中文，便于人工核对道具上到底该印什么。

    车票/牌匾/名单这类道具，字是画面内容，以前只能塞进提示词让底模写，结果必然伪字。
    现在把它挪到版面外：这边给出可读的中文样张 + 用途说明，生成时按这个"照着贴"。
    """
    x, y, bw, bh = box
    draw.rectangle([x, y, x + bw, y + bh], outline=LINE, width=2)
    # 标题与脚注同一行（左 / 右），把中间整块留给大字 —— 否则 46px 的大字会压到脚注上，
    # 甚至长出框外（实测 2026-12-07 第一版就是这样）。
    draw.text((x + 20, y + 12), "牌面文字 · 程序渲染", font=_font(22), fill=SUB)
    if note:
        f_n = _font(19)
        nw = draw.textlength(note, font=f_n)
        draw.text((x + bw - 20 - nw, y + 15), note, font=f_n, fill=SUB)

    avail_h = bh - 62
    # 【2026-12-09 坑】text_content 现在是多行（名单/车票正文 3~5 行），
    # `draw.textlength()` 遇到含 \n 的字符串直接抛
    # `can't measure length of multiline text`，整张板在拼版这一步失败（任务 724）。
    # 这里先拆行，再按"行数 + 最长行"一起决定字号，最后逐行左对齐画。
    raw = [ln.strip() for ln in str(text or "").replace("\\n", "\n").split("\n") if ln.strip()]
    if not raw:
        return
    f_big = _font(max(20, min(42, avail_h // max(1, len(raw)) + 8)))
    for ln in raw:
        while draw.textlength(ln, font=f_big) > bw - 60 and f_big.size > 20:
            f_big = _font(f_big.size - 2)
    lines = []
    for ln in raw:
        if draw.textlength(ln, font=f_big) > bw - 60:
            lines.extend(_wrap(draw, ln, f_big, bw - 60))
        else:
            lines.append(ln)
    line_h = int(f_big.size * 1.3)
    # 行数溢出就裁尾（样张是"照着贴"的示意，不需要印全）
    while len(lines) > 1 and line_h * len(lines) > avail_h:
        lines.pop()
    block_h = line_h * len(lines)
    ty = y + 46 + max(0, (avail_h - block_h) // 2)
    for ln in lines:
        draw.text((x + 30, ty), ln, font=f_big, fill=INK)
        ty += line_h


def compose_prop_board(got: dict, pid, eid, seed: int, name: str, slots: dict,
                       out_dir: Path, flat: bool = False, costume: bool = False):
    """拼道具设计板。返回 `(board_path, main_plain_path)`。

    `main_plain_path` 是主视角那格的**纯净单图**（无框线无标注、原尺寸不裁），
    专门给分镜当道具 IPA 参考：整张板是拼版（多格 + 中文信息栏 + 色卡），
    拿去当参考图只会把格线和文字一起喂进去，还会被 `_prop_main_crop` 的
    中心裁切切成半截道具 —— 这就是"资产库的道具图在分镜里用不上"的根因。

    `costume=True` 只是换三格的标签（服装平铺 / 正背两面 / 面料与刺绣，2026-12-18
    角色板上的服装格挪到道具域后的叫法），版式与其余逻辑一字不改。
    """
    from PIL import Image, ImageDraw
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    boxes, board_h = _grid_prop_boxes(got)
    board = Image.new("RGB", (PROP_BOARD_W, board_h), PARCH)
    draw = ImageDraw.Draw(board)
    f_lab = _font(28)

    _lab_hero = "服装平铺 · 整身" if costume else ("主视角 · 俯视平铺" if flat else "主视角 · 参考")
    _lab_ortho = ("正 / 背 两面" if costume else
                  ("正面 / 背面" if flat else "正 / 侧 / 顶 多视角"))
    _lab_detail = ("面料与刺绣" if costume else ("纸纹与墨迹" if flat else "材质与纹样"))

    # 【#196 修复】`hero_src` 原本定义在被删除的"程序贴字"块里，贴字下线时被一起删掉，
    # 拼版直接 `NameError`（道具板 100% 失败）。主视角原图是拼版和 `main_plain` 的输入，
    # 与贴字无关，必须留在外面。
    hero_src = got.get("hero")

    _paste_contain(board, draw, hero_src, boxes["hero"], _lab_hero, f_lab)

    # 多视图：**整张显示，不切格**。
    # 【实测 2026-12-07】一开始按三等分切开贴，模型并不严格在三分线上排布，切出来是
    # 半支笔 / 单截笔尖（第一次实测第 1 格只剩笔的中段）。整图贴进框反而完整，
    # 格子标签交给程序写在下方。
    _paste_contain(board, draw, got.get("ortho"), boxes["ortho"], _lab_ortho, f_lab)

    _paste_contain(board, draw, got.get("detail"), boxes["detail"], _lab_detail, f_lab)

    # 类别：优先查表（slots 里是 core/bond/ambient）；传进来的若是已翻好的中文就直接用
    raw_cat = str(slots.get("category") or "").strip()
    cat_cn = CATEGORY_CN.get(raw_cat) or raw_cat
    rows = [("类别", cat_cn), ("材质", slots.get("material", "")),
            ("年代", slots.get("era", "")), ("细节", slots.get("details", "")),
            ("用途", slots.get("purpose", "")), ("互动", slots.get("interaction", ""))]
    surface = str(slots.get("text_content") or "").strip()
    _info_block(draw, boxes["info"], "道具信息", rows)
    _swatch_block(board, draw, boxes["swatch"], "配色", got.get("hero"))
    _title(draw, PROP_BOARD_W, name, "道具设计图", cat_cn)

    # 纸面内容规格：只用于底部信息栏与背面样张，**不再贴到主视图上**（#196）。
    _spec = (slots.get("paper_spec") if flat else None) or \
        (paper_content_spec(name, slots) if flat else None)
    # 兜一层：`slots` 可能来自 `cn_gloss` 之类的中文化拷贝，`paper_spec` 有可能是
    # 被序列化过的字符串。宁可重排一份，也不能带着 str 进面板。
    if isinstance(_spec, str):
        try:
            _spec = json.loads(_spec)
        except Exception:
            _spec = None
    if flat and not isinstance(_spec, dict):
        _spec = paper_content_spec(name, slots)

    # 主视角纯净单图：另存一份不裁不标的原图，给分镜当参考。
    # 【#196】现在主图上的字是模型自己写的（提示词给了中文原文），
    # 所以这张原图天然带字——分镜拿它当参考，字会跟着一起继承。
    main_plain = None
    if hero_src and Path(hero_src).exists():
        try:
            main_plain = _uniq_path(out_dir / f"p{pid}_prop{eid}_main_{seed}.png")
            Image.open(hero_src).convert("RGB").save(main_plain)
        except Exception as e:
            print(f"[prop board] main plain failed: {e}")
            main_plain = None

    # 纸面内容样张：**只是给人看的内容参照**，不再贴到任何画面上（#196）。
    # 文字改由模型在提示词里拿到同一份原文后自己写；这块留着是为了核对
    # "这页纸到底该写什么"，不是生成输入。
    # 【2026-12-08】原来只在 `slots.text_content` 非空时才加，而且不判语种——
    # 项目 6 两张纸道具因此一张完全空白（system_list）、一张印着英文 slug（bus_ticket）。
    # 现在：扁平纸类道具**一律**加面板，且内容按类型自动排中文。
    # 【坑】不能用 `board.crop((0, 0, W, H + 130))` 加高 —— crop 超出原图范围会填黑，
    # 样张条直接变一块黑底（实测 2026-12-07）。必须新建画布再 paste。
    if flat or (surface and _is_cjk(surface)):
        # 扁平纸类：正面样张 470 + 背面样张 480（背面样张是 2026-12-09 加的，见下）
        add_h = (470 + 480) if flat else 130
        taller_h = board.height + add_h
        board2 = Image.new("RGB", (PROP_BOARD_W, taller_h), PARCH)
        board2.paste(board, (0, 0))
        draw2 = ImageDraw.Draw(board2)
        if flat and _spec:
            box = (24, board.height - 10, PROP_BOARD_W - 48, 430)
            _paper_content_panel(board2, draw2, box, _spec,
                                 caption="正面")
            # 【2026-12-09】正面之外再给背面样张，且**必须是另一份内容**：
            # 用户口径「背面的文字与正面的文字不应该相同」。背面没内容
            # （paper_spec.back 为 None）就明写"背面留白"，避免下次又生成出一张
            # 印着正面字的背面（模型最常犯的错就是把两面画成同一面）。
            _back = paper_face(_spec, "back")
            band = (24, board.height + 430, PROP_BOARD_W - 48, 430)
            try:
                if _back:
                    _paper_content_panel(board2, draw2, band, _back,
                                         caption="背面")
                else:
                    draw2.rectangle([band[0], band[1], band[0] + band[2],
                                     band[1] + band[3]], fill=(255, 255, 255),
                                    outline=(210, 200, 180))
                    draw2.text((band[0] + 24, band[1] + 18),
                               "背面：留白，不印任何文字", font=_font(30),
                               fill=(120, 116, 108))
            except Exception as _e:
                print(f"[prop board] 背面样张失败: {_e}")
        else:
            strip = (24, board.height - 10, PROP_BOARD_W - 48, 110)
            _text_strip(board2, draw2, strip, surface,
                        "内容参照 · 模型按此原文自己书写（不再由程序贴字）")
        board_path = _uniq_path(out_dir / f"p{pid}_prop{eid}_board_{seed}.png")
        board2.save(board_path)
        return board_path, main_plain

    board_path = _uniq_path(out_dir / f"p{pid}_prop{eid}_board_{seed}.png")
    board.save(board_path)
    return board_path, main_plain