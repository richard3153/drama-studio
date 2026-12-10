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
    if kind == "scene" or part == "ortho":
        return ", ".join(x for x in (NO_ANNOTATION_NEG,
                                     "rock, stone, boulder, cliff, rock formation, terrain"
                                     if (flat and part == "detail") else "") if x)
    if flat and part == "detail":
        return ", ".join(x for x in (NO_LAYOUT_NEG,
                                     "rock, stone, boulder, cliff, rock formation, terrain, "
                                     "landscape, layered sediment, thick slab, volume, 3d object") if x)
    return NO_LAYOUT_NEG


def _clip(slots: dict, key: str, n: int) -> str:
    return " ".join(str(slots.get(key) or "").split()[:n])


def scene_part_prompt(slots: dict, preset: str, part: str, lifelike: bool = True) -> str:
    """场景板单格提示词。"""
    from ..style_presets import _scene_vocab, lifelike_tokens, quality_suffix, style_lock_for
    space = _clip(slots, "space", 26)
    era = _clip(slots, "era", 8)
    elems = _clip(slots, "elements", 18)
    light = _clip(slots, "light", 20)
    mood = _clip(slots, "mood", 8)
    lock = style_lock_for("scene", preset)
    tail = ", ".join(x for x in (
        lifelike_tokens(preset, human=False) if lifelike else "",
        _scene_vocab(preset),
        quality_suffix(preset, human=False),
    ) if x)

    if part == "main":
        # 建立镜头：全空间的"定妆照"，后面所有格都以它为视觉基准
        return ", ".join(x for x in (
            space, "wide establishing shot of the whole space",
            "eye-level camera at the far end looking along the main axis",
            "clear foreground midground and background layers",
            era, elems, light, (f"mood: {mood}" if mood else ""),
            "unoccupied interior space, empty set", lock, tail) if x)

    if part == "angle2":
        # 第二角度：给美术和首帧一个"反向机位"参考，必须同空间同光
        return ", ".join(x for x in (
            space, "the same location seen from the opposite camera angle",
            "medium-wide shot from the other end of the space looking back",
            "identical architecture, identical furniture layout, identical lighting",
            era, light, "unoccupied empty space", lock, tail) if x)

    if part == "plan":
        # 顶视平面草图：这是工具图，故意不吃画风锁 —— 套上 anime/3D 词会变成插画版
        # 的"俯视图"，家具比例全丢。用中性制图语言。
        return ", ".join(x for x in (
            f"simple top-down floor plan of {space}",
            "thin clean pencil line drawing on warm beige paper",
            "walls, door openings, furniture footprints and the main aisle drawn as simple outlines",
            "orthographic top view, flat technical drawing, muted beige and grey palette",
            "no perspective, no shading", elems) if x)

    # detail：材质与光影微距（场景板右下格）
    # 【实测 2026-12-07】只写 "close-up detail of ..." 时 Qwen 画的是"换个机位的中景"，
    # 看不出材质。必须明确"填满画面 / 微距镜头 / 不要宽视角"。
    # 另外关键词不能把 elements 整串丢进去（"seats, handrails, mirror, ticket" 四件并列
    # → 模型画回一排座椅）；只取第一个元素做特写主体。
    focus = (str(elems or "").split(",")[0].strip() or space)
    return ", ".join(x for x in (
        f"extreme close-up of one {focus}", "only a small patch of the surface is visible",
        "the detail fills the entire frame, macro lens, raking light across the surface",
        "visible material grain, worn edges, dust and scratches", light,
        "shallow depth of field, no wide view, no rows of seats", lock, tail) if x)


def prop_part_prompt(slots: dict, preset: str, part: str, *, flat: bool = False,
                     surface_text: str = "", name: str = "", lifelike: bool = True) -> str:
    """道具板单格提示词。

    `surface_text`（牌面/券面上的字）**不再进提示词**（2026-12-07 改）：用户明确
    「文字都由代码渲染」。牌面文字改在拼版末尾用 `_text_strip()` 出一张可读的中文
    样张，模型那边一个字都不写 —— 否则一定是一屏伪字。
    """
    from ..style_presets import lifelike_tokens, quality_suffix, style_lock_for
    subject = _clip(slots, "subject", 30) or (name or "").strip()
    material = _clip(slots, "material", 12)
    details = _clip(slots, "details", 20)
    era = _clip(slots, "era", 6)
    lock = style_lock_for("prop", preset)
    tail = ", ".join(x for x in (
        lifelike_tokens(preset, human=False) if lifelike else "",
        quality_suffix(preset, human=False)) if x)
    # 道具表面默认是**无字的**：字由程序贴。这条同时给 hero 与 detail 兜底，
    # 因为模型很爱在"车票/名单/牌匾"上自己补字。
    blank_surface = ("the surface is blank and unprinted: no brand name, no logo, "
                     "no printed words, no engraved lettering")

    if flat:
        if part == "hero":
            # 【实测 2026-12-07】只写 "partly illegible" 三版都还是满纸伪英文名字。
            # 根因是 `details`（"white paper with handwritten names, red pen ink"）被原样
            # 注入 —— 等于命令模型把"很多名字"写出来。这一格**不注入 details**。
            # 【2026-12-09】红圈也撤掉了：圈要落在某个名字上，模型随手圈一个空圈对不上，
            # 改由程序在文字层画（`_paper_face_layer` 的 mark_row）。模型这边只要一张
            # 干净的空白纸 + 好光照，字和圈全部后期贴。
            return ", ".join(x for x in (
                f"top-down view of the single {subject} lying flat and centered",
                "slight curl at the paper edges, even soft studio light",
                "the sheet is completely blank white paper, empty and unprinted, "
                "wide blank margins, no handwriting, no red marks, no stamps, "
                "no lines of text, no readable words, no printed letters",
                era,
                "warm beige parchment background", lock, tail) if x)
        if part == "ortho":
            # 【实测 2026-12-07】写了 "no lettering" 还是给了满纸大红字（模型把 details
            # 里的 "handwritten names" 当真了）。正反面格**不带 details**，且把"完全空白"
            # 说到最重，画面内容交给 hero 格表达即可。
            return ", ".join(x for x in (
                f"flat orthographic illustration of exactly one {subject}",
                "front face on the left and blank back face on the right, side by side, "
                "same paper stock, same wear",
                "both faces are completely blank paper, not a single mark or letter on them, "
                "empty paper, no handwriting, no ink marks, no printed text",
                "plain warm beige background, no perspective", lock) if x)
        # 【实测 2026-12-07】这一格写 `loose unreadable handwriting strokes` 时，模型真的
        # 排了一屏**中文伪字**（"拿手哥是…"），比英文伪字更刺眼。纸纹格只要材质，
        # 不要任何字形 —— 把 handwriting 整个词撤掉，改成纤维 + 墨渗。
        return ", ".join(x for x in (
            f"extreme close-up of the paper surface of the {subject}",
            "a single flat sheet of paper seen straight from above, the sheet fills the entire frame",
            "paper fibre texture, ink bleeding into the fibres, worn and creased thin edges, "
            "no thickness, no bulk",
            "no characters, no letters, no writing of any kind",
            material,
            "flat even soft light, no raking shadows, no side shadow, warm beige paper tone",
            lock, tail) if x)

    if part == "hero":
        return ", ".join(x for x in (
            f"three-quarter view of the single {subject}, centered and dominant",
            material, details, era, blank_surface,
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
            material, "thin grey outline, plain warm beige background", lock) if x)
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
SCENE_BOARD_W, SCENE_BOARD_H = 1480, 1180

# 版式（2026-12-07 实测调整过一次：初版 plan 的标签压到"配色"标题、信息栏只塞下 3 行）
#   主视角 900×506 独占左上（16:9，与出图比例一致，不留白）
#   右列自上而下：第二视角 / 平面布局 / 材质与光影
#   【间距规则】每格下方 12px 起写标签，标签高约 30px —— 到下一格至少要留 44px，
#   否则下一格的框线和画面会把上一格的标签压掉（初版就是这样，"第二视角"被覆盖半截）。
BOX_MAIN = (24, 112, 900, 506)
BOX_ANGLE = (948, 112, 508, 270)
BOX_PLAN = (948, 440, 508, 270)
BOX_DETAIL = (948, 768, 508, 270)
BOX_INFO = (24, 672, 900, 320)
BOX_SWATCH = (24, 1016, 900, 150)


def compose_scene_board(got: dict, pid, eid, seed: int, name: str, slots: dict,
                        out_dir: Path):
    """拼场景设计板。返回 `(board_path, main_plain_path)`。

    `main_plain_path` 是主视角的**纯净单图**（无框线无文字），单独入库给分镜当环境
    参考用 —— 整张板带 `design_sheet` 标记，分镜那边会主动跳过。
    """
    from PIL import Image, ImageDraw
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    board = Image.new("RGB", (SCENE_BOARD_W, SCENE_BOARD_H), PARCH)
    draw = ImageDraw.Draw(board)
    f_lab = _font(28)

    _paste_contain(board, draw, got.get("main"), BOX_MAIN, "主视角 · 建立镜头", f_lab)
    _paste_contain(board, draw, got.get("angle2"), BOX_ANGLE, "第二视角", f_lab)
    _paste_contain(board, draw, got.get("plan"), BOX_PLAN, "平面布局（顶视）", f_lab)
    _paste_contain(board, draw, got.get("detail"), BOX_DETAIL, "材质与光影", f_lab)

    _info_block(draw, BOX_INFO, "场景信息", [
        ("空间", slots.get("space", "")),
        ("时代", slots.get("era", "")),
        ("要素", slots.get("elements", "")),
        ("光线", slots.get("light", "")),
        ("氛围", slots.get("mood", "")),
    ])
    _swatch_block(board, draw, BOX_SWATCH, "配色", got.get("main"))

    right = "  ".join(x for x in (str(slots.get("era") or "").strip(),
                                  str(slots.get("mood") or "").strip()) if x)
    _title(draw, SCENE_BOARD_W, name, "场景设计图", right)

    board_path = out_dir / f"p{pid}_scene{eid}_board_{seed}.png"
    board.save(board_path)

    # 主视角纯净图：分镜环境参考（无框线、无标签、无拼版）
    main_path = None
    src = got.get("main")
    if src:
        try:
            main_path = out_dir / f"p{pid}_scene{eid}_main_{seed}.png"
            with Image.open(src) as im:
                im.convert("RGB").save(main_path)
        except Exception as e:
            print(f"[design_board] scene main copy failed: {e}")
            main_path = None
    return board_path, main_path


# ---------------------------------------------------------------------------
# 道具设计板
# ---------------------------------------------------------------------------
PROP_BOARD_W, PROP_BOARD_H = 1480, 1200

P_BOX_HERO = (24, 112, 620, 600)
P_BOX_ORTHO = (668, 112, 788, 400)
P_BOX_DETAIL = (668, 556, 788, 300)
P_BOX_INFO = (24, 760, 620, 400)
P_BOX_SWATCH = (668, 916, 788, 244)

CATEGORY_CN = {"core": "核心叙事道具", "bond": "角色连接道具", "ambient": "环境氛围道具"}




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
    _cap = (caption + " · " if caption else "") + "程序渲染"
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


def paper_content_spec(name: str, slots: dict) -> dict:
    """按道具类型给一份中文纸面内容（名单 / 车票 / 报告）。外层包装，见下。"""
    return _apply_back_content(_paper_content_spec_raw(name, slots), slots)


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


def _paper_content_spec_raw(name: str, slots: dict) -> dict:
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
    # 【2026-12-08 二次修正】道具名本身已经中文化（乘客名单 / 公交票），regenerate 会把
    # 名字写进 `text_content`。如果继续"中文 text_content 一律当权威"，纸面就只剩一行标题，
    # 又变成用户说的"白纸，内容不见了"。所以：**类型已知时永远排表格**，中文 text_content
    # 只用来替换标题；只有类型认不出来时才退化成一行给定文字。
    if kind == "manifest":
        spec = {"kind": kind, "title": given or "末班车 · 乘客名单",
                "header": ("序号", "姓名", "座位", "备注"),
                "rows": [("01", "陈默", "07", "已上车"), ("02", "林月", "12", "—"),
                         ("03", "周启明", "03", "未到"), ("04", "孙倩", "19", "已上车"),
                         ("05", "吴子豪", "08", "未到"), ("06", "郑文", "21", "—")],
                "mark_row": 3,
                "note": "黑笔手写姓名，红笔圈出其中一行；纸面文字全部后期合成",
                # 背面：不重复正面内容，只留一栏调度批注 + 公章（2026-12-09 用户规则：
                # 「背面的文字与正面的文字不应该相同」）
                "back": {"title": "内部调度批注",
                         "header": ("项", "内容"),
                         "rows": [("批注", "夜班末趟加开一车"), ("签章", "调度室 印"),
                                  ("日期", "11 月 30 日")],
                         "mark_row": -1}}
        return spec
    if kind == "ticket":
        return {"kind": kind, "title": given or "夜班公交 · 车票",
                "header": ("项目", "内容"),
                "rows": [("线路", "47 路 · 夜班"), ("日期", "11 月 30 日 23:47"),
                         ("票价", "2 元"), ("票号", "00 37 62"), ("检票", "已盖章")],
                "mark_row": -1,
                "note": "雨水浸润边角、字迹略晕；票面信息由程序排版",
                "back": {"title": "乘车须知",
                         "header": ("条款", "内容"),
                         "rows": [("一", "凭票乘车，当日当次有效"),
                                  ("二", "票面污损恕不退换"),
                                  ("三", "服务电话 96 366")],
                         "mark_row": -1}}
    if kind == "report":
        return {"kind": kind, "title": given or "检验报告单",
                "header": ("项目", "结果"),
                "rows": [("样本编号", "A-0731"), ("送检时间", "11 月 30 日"),
                         ("结论", "不匹配"), ("备注", "—")],
                "mark_row": -1,
                "note": "报告类道具按此排版；画面内文字由程序合成",
                "back": {"title": "复检记录",
                         "header": ("次序", "结论"),
                         "rows": [("第一次", "样本污染"), ("第二次", "不匹配"),
                                  ("复核人", "张宁")],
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
        rows = ([("正文", ln) for ln in lines] if lines else
                [("事由", "三年前那趟车"), ("日期", "11 月 30 日"), ("落款", "别回头")])
        return {"kind": kind, "title": given or "手写便条",
                "header": ("字条", "内容"),
                "rows": rows,
                "mark_row": 0,
                "note": "便条类道具：手写字迹，正文由程序排版合成",
                "back": {"title": "背面批注",
                         "header": ("项", "内容"),
                         "rows": [("折痕", "对折两道"), ("笔记", "另起一行写了半个字")],
                         "mark_row": -1}}
    if given:
        return {"kind": "given", "title": given, "header": ("条目", "内容"),
                "rows": [("名称", given), ("用途", str(slots.get("purpose") or "—")[:18])],
                "mark_row": -1,
                "note": "拆解层给定的牌面文字；画面内仍由程序合成",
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
# 纸面内容 → 直接贴回主视图那张纸上（2026-12-09）
# ---------------------------------------------------------------------------
# 上一版把纸面内容做成"版面下方的一块样张"，纸上还是空白 —— 用户看的是那张白纸：
# 「乘客名单它不应该是一个空白的纸，纸上应该有乘客名单」。所以内容必须**贴到纸上**：
# ① 程序按纸的透视四角 warp 一张墨迹层上去（纸纹、光照、投影全部保留，因为只叠墨）；
# ② 红笔圈也由程序画，落在 mark_row 那一行，不再靠模型随手圈一个空圈。

_PAPER_INK = (36, 38, 50)
_PAPER_RED = (198, 52, 40)


def _paper_face_layer(spec: dict, w: int, h: int):
    """按目标纸面尺寸排一张"墨迹层"（RGBA，纸底色全透明）。"""
    from PIL import Image, ImageDraw

    ss = 2                                  # 超采样：透视缩放后字才不毛
    W, H = max(1, int(w * ss)), max(1, int(h * ss))
    # 小纸字号补偿：分镜里手持的名单只有 ~140×180px，按 0.030H 排出来的字
    # 缩到成片就是 8~10px，糊成一团。短边越小，字号比例放大（上限 1.6 倍），
    # 行高本身由 body_h/nrow 算，不会因此重叠（0.030*1.6 < 最小行高 0.052）。
    _k = max(1.0, min(1.6, 210.0 / max(1.0, float(min(w, h)))))
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    mx = int(W * 0.10)
    top = int(H * 0.085)
    inner_w = W - mx * 2

    f_t = _font(max(14, int(H * 0.048 * _k)))
    title = str(spec.get("title") or "")
    if title:
        tw = d.textlength(title, font=f_t)
        if tw > inner_w:
            for size in range(f_t.size - 2, 12, -2):
                f_t = _font(size)
                tw = d.textlength(title, font=f_t)
                if tw <= inner_w:
                    break
        d.text((mx + (inner_w - tw) / 2, top), title, font=f_t, fill=_PAPER_INK)
    top += int(H * 0.078)

    header = spec.get("header") or ()
    rows = spec.get("rows") or []
    # 【小纸紧凑模式】分镜手持的纸只有 140px 宽，四列（序号/姓名/座位/备注）
    # 每列不到 30px，中文会互相压成一团（项目 6 s2 实测）。窄纸改成单列文本：
    # 每行拼成 "01 张三 7"，红圈仍按行号落。
    compact = w < 230
    if compact:
        # 只留"序号 姓名"两段：3 段在 140px 宽的纸上必然横向打架
        rows = [" ".join([str(c).strip() for c in row
                          if str(c).strip() and str(c).strip() != "-"][:2])
                for row in rows]
        header = ()
        ncol = 1
    ncol = max(1, len(header) or (len(rows[0]) if rows else 1)) if not compact else 1
    col_w = inner_w / ncol
    f_c = _font(max(11, int(H * 0.030 * _k)))

    # 行高自适应：行少就把行拉开填满纸面，否则内容全挤在纸上半截、下半截一大片白
    body_top = top + (int(H * 0.048) if header else 0) + int(H * 0.016)
    body_h = H - int(H * 0.09) - body_top
    nrow = max(1, len(rows))
    rh = int(min(max(body_h / nrow, H * (0.070 if compact else 0.052)),
                 H * (0.100 if compact else 0.082)))

    if header:
        for i, t in enumerate(header):
            d.text((mx + col_w * i, top), str(t), font=_font(max(11, int(H * 0.028 * _k))),
                   fill=(96, 88, 76))
        top += int(H * 0.048)
        d.line([mx, top, mx + inner_w, top], fill=(120, 110, 96), width=max(1, int(H * 0.003)))
        top += int(H * 0.016)

    mark = spec.get("mark_row", -1)
    for ri, row in enumerate(rows):
        if top + rh > H - int(H * 0.06):
            break
        if isinstance(mark, int) and mark >= 0 and ri == mark:
            # 手绘感红圈：一条半径带轻微扰动的闭合曲线（三层偏移椭圆会画成"两只眼睛"）
            import math
            cx = mx + inner_w * 0.5
            cy = top + rh * 0.46
            rx = inner_w * 0.5 + W * 0.012
            ry = rh * 0.52
            pts = []
            for k in range(56):
                a = 2 * math.pi * k / 56
                jit = 1 + 0.028 * math.sin(a * 3 + 0.8) + 0.018 * math.cos(a * 5 + 2.1)
                pts.append((cx + rx * math.cos(a) * jit, cy + ry * math.sin(a) * jit))
            pts.append(pts[0])
            d.line(pts, fill=_PAPER_RED, width=max(2, int(H * 0.0035)), joint="curve")
        if compact:
            # 每行按纸宽收缩字号，避免横向溢出（小纸 + 3 段内容容易超宽）
            _line = str(row)
            _fs, _ff = f_c.size, f_c
            while _fs > max(9, int(H * 0.020)) and \
                    d.textlength(_line, font=_ff) > inner_w * 0.96:
                _fs -= 1
                _ff = _font(_fs)
            d.text((mx, top), _line, font=_ff, fill=_PAPER_INK)
        else:
            for i, cell in enumerate(row):
                d.text((mx + col_w * i, top), str(cell), font=f_c, fill=_PAPER_INK)
        top += rh
    return layer


def _order_quad(pts):
    """四角排序成 左上 / 右上 / 右下 / 左下。"""
    import numpy as np
    p = np.asarray(pts, dtype="float32").reshape(-1, 2)
    s = p.sum(axis=1)
    diff = np.diff(p, axis=1).ravel()
    return np.array([p[int(np.argmin(s))], p[int(np.argmin(diff))],
                     p[int(np.argmax(s))], p[int(np.argmax(diff))]], dtype="float32")


def paper_quad(img_bgr, min_frac: float = 0.15):
    """从主视图里找那张纸的四角。找不到返回 None（调用方退化为不贴字）。

    【2026-12-09 三修】原来的判据 `b>232 且 r-b<12` 只认"打印纸白"，
    分镜首帧里纸是**米黄、被夜灯压暗**的（项目 6 s2 实测纸面 RGB≈(235,224,198)，
    B=198 直接被排除 → "找不到纸面四角"，字一个也没贴上）。改成 HSV 的
    "亮 + 低饱和 + 允许淡暖"：V≥145 且 S≤72 且 r-b≤55。白衬衫/白墙仍可能命中，
    靠下面的面积与长宽比守卫挡住。
    """
    import cv2
    import numpy as np

    b, g, r = cv2.split(img_bgr)
    b_i = b.astype("int16")
    r_i = r.astype("int16")
    hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    v_i = hsv[:, :, 2].astype("int16")
    s_i = hsv[:, :, 1].astype("int16")
    strict = ((b_i > 232) & ((r_i - b_i) < 12)).astype(np.uint8) * 255
    warm = ((v_i >= 145) & (s_i <= 72) & ((r_i - b_i) <= 55)).astype(np.uint8) * 255
    mask = cv2.bitwise_or(strict, warm)

    def _pick(m):
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cs:
            return None
        cc = max(cs, key=cv2.contourArea)
        if cv2.contourArea(cc) < img_bgr.shape[0] * img_bgr.shape[1] * float(min_frac):
            return None
        hl = cv2.convexHull(cc)
        pr = cv2.arcLength(hl, True)
        for e in (0.02, 0.03, 0.04, 0.06, 0.08, 0.1):
            a = cv2.approxPolyDP(hl, e * pr, True)
            if len(a) == 4:
                return _order_quad(a)
        return None

    q = _pick(mask)
    if q is not None:
        return q
    # 【2026-12-09 四修】夜景镜里纸被压到 V≈100（项目 6 s2 首帧实测 BGR(73,83,97)），
    # 上面那两路"亮纸"判据全不中，贴字整镜跳过。暗场纸的共性是**低饱和 + 比画面
    # 中位亮度亮**，按这个再找一次；白墙/座位靠面积与四边形状守卫挡。
    v_med = float(np.median(v_i))
    dark = ((v_i >= 90) & (s_i <= 82) & ((r_i - b_i) <= 60) &
            (v_i >= max(80.0, v_med * 1.18))).astype(np.uint8) * 255
    return _pick(dark)


def blank_paper_ink(path, min_frac: float = 0.05) -> bool:
    """把**纸面上已有的印刷字/红笔**抹掉（inpaint），只留纸本身。返回是否动过。

    【2026-12-09】两处要用：
    ① 道具主图当 img2img init 时——init 带着程序贴的中文名单，denoise 0.62 会让模型
       复刻出一排"长得像中文的伪字"（`末亊车 · 蘸鬃奢亰`），所以 init 必须是干净纸；
    ② 设计板拼版时——hero 若是已贴过字的图（regenerate 复用 / 手动换图），
       直接再贴会出**双重影**（实测正面标题叠成两层）。贴字前先抹一遍即可幂等。
    """
    try:
        import cv2
        import numpy as np
        img = cv2.imread(str(path))
        if img is None:
            return False
        q = paper_quad(img, min_frac=min_frac)
        if q is None:
            return False
        h, w = img.shape[:2]
        poly = np.zeros((h, w), np.uint8)
        cv2.fillPoly(poly, [q.astype(np.int32)], 255)
        poly = cv2.erode(poly, np.ones((7, 7), np.uint8), iterations=1)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        b = img[:, :, 0].astype("int16")
        g = img[:, :, 1].astype("int16")
        r = img[:, :, 2].astype("int16")
        ink = (gray < 168) & (poly > 0)
        red = (r > 95) & ((r - b) > 38) & ((r - g) > 38) & (poly > 0)
        m = ((ink | red).astype(np.uint8)) * 255
        if not m.any():
            return False
        m = cv2.dilate(m, np.ones((3, 3), np.uint8), iterations=1)
        out = cv2.inpaint(img, m, 7, cv2.INPAINT_TELEA)
        cv2.imwrite(str(path), out)
        return True
    except Exception as e:
        print(f"[paper] 抹字失败: {e}")
        return False


def paper_text_overlay(hero_path, spec: dict, out_path, *, min_area: float = 0.05,
                       max_area: float = 0.98, face: str = "front") -> bool:
    """把 `spec` 的纸面内容按纸的透视贴上去，写到 `out_path`。成功返回 True。

    - 只叠墨迹：纸的纹理、折痕、光照、投影全部保留，所以出来的不像"贴纸"；
    - 红笔/印章等**压在上面的笔画**自动避让：原图红色像素膨胀后从 alpha 里抠掉，
      否则程序字会盖住那支压在纸上的红笔。
    - `face="back"` 贴的是**背面**那套内容（与正面不同）；背面本来就留白的纸
      返回 False，交给提示词负向保证"整面空白"。
    """
    import cv2
    import numpy as np
    from pathlib import Path as _P

    spec = paper_face(spec, face)
    if not isinstance(spec, dict):
        return False

    img = cv2.imread(str(hero_path))
    if img is None:
        return False
    q = paper_quad(img, min_frac=min_area)
    if q is None:
        print(f"[paper] 找不到纸面四角，跳过贴字：{_P(str(hero_path)).name}")
        return False
    w = int(max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[3] - q[2])))
    h = int(max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2])))
    # 小纸门槛：分镜里手持的名单只有 ~140×180px（480 宽的首帧），原来卡 160
    # 会把这类正常镜头全挡掉（项目 6 s2 实测 w=141 → 直接放弃贴字）。
    if w < 100 or h < 100:
        return False
    # 面积/长宽比守卫：设计板里纸本来就占大半画面，但分镜首帧里"白"可能是墙、衬衫、
    # 车灯，贴上去就是一片游走的字。面积过小、或长宽比离谱（贴到条形白墙）直接放弃。
    frac = abs(cv2.contourArea(q.astype("float32"))) / float(img.shape[0] * img.shape[1])
    ar = h / max(1.0, float(w))
    if frac >= max_area:
        # 纸铺满整幅（物件特写镜：道具主图当 init，画面里就只有这张纸）。
        # 这时"纸就是画布"，直接按整幅矩形贴，不做四边透视与长宽比校验——
        # 否则 area=1.00 会被当成"贴到白墙上"而整镜跳过贴字（项目 6 s2 实测）。
        H0, W0 = img.shape[:2]
        q = np.array([[0, 0], [W0, 0], [W0, H0], [0, H0]], dtype="float32")
        w, h = W0, H0
        frac, ar = 1.0, h / max(1.0, float(w))
    if frac < min_area or not (0.45 <= ar <= 2.6):
        print(f"[paper] 纸面形状不合格（area={frac:.2f} ar={ar:.2f}），跳过贴字")
        return False

    layer = _paper_face_layer(spec, w, h)
    # 【坑】`_paper_face_layer` 内部按 ss=2 超采样，返回的层是 2w×2h。
    # src 四点必须用**层自己的尺寸**，写成 w/h 只会取到左上四分之一，
    # 字被放大一倍且向右下溢出纸面（2026-12-09 实测第一版就是这样）。
    lw, lh = layer.size
    bgra = cv2.cvtColor(np.array(layer), cv2.COLOR_RGBA2BGRA)
    src = np.array([[0, 0], [lw, 0], [lw, lh], [0, lh]], dtype="float32")
    M = cv2.getPerspectiveTransform(src, q.astype("float32"))
    warped = cv2.warpPerspective(bgra, M, (img.shape[1], img.shape[0]),
                                 flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0, 0))
    alpha = warped[:, :, 3].astype("float32") / 255.0
    if alpha.max() <= 0:
        return False

    b = img[:, :, 0].astype("int16")
    g = img[:, :, 1].astype("int16")
    r = img[:, :, 2].astype("int16")
    red = ((r > 105) & ((r - b) > 45) & ((r - g) > 45)).astype(np.uint8)
    if red.any():
        red = cv2.dilate(red, np.ones((9, 9), np.uint8), iterations=1)
        alpha[red > 0] = 0
    a3 = alpha[:, :, None]
    out = img.astype("float32") * (1 - a3) + warped[:, :, :3].astype("float32") * a3
    cv2.imwrite(str(out_path), out.clip(0, 255).astype(np.uint8))
    return True


_BOOK_WORDS = ("登记簿", "花名册", "名册", "名录", "台账", "账本", "帐本", "簿", "册",
               "本子", "手册", "记事本", "日记本", "笔记本", "档案袋", "卷宗",
               "ledger", "book", "register", "journal", "notebook", "logbook", "dossier")


def is_book_prop(name: str, subject: str = "", details: str = "") -> bool:
    """书册类道具（有硬封面、有厚度，字只印在封面上）。

    【2026-12-10 用户口径】「非平铺道具的字仍是伪字：给书册类也做封面标题由程序贴，
    然后根据道具的角度调整字体形状」。平铺纸走 `paper_text_overlay` 贴整页内容；
    书册只贴**封面标题**一条（正文在册子里，镜头看不到，也没必要画），
    字体按封面四边形做透视，看起来像烫印在封面上而不是贴了一张标签。
    """
    try:
        from ..style_presets import is_flat_prop
    except Exception:
        is_flat_prop = None
    if is_flat_prop and is_flat_prop(subject, details, name):
        return False          # 平铺纸优先走整页贴字
    low = f"{name} {subject} {details}".lower()
    return any(w in low for w in _BOOK_WORDS)


def book_cover_quad(img_bgr, min_frac: float = 0.10):
    """找**封面**的四角。与 `paper_quad` 相反：封面通常是深色，判据用边缘/色相。

    三路，从严到宽：
    ① **暖深色块**（封面的典型色：棕褐/酒红/墨绿，`V<140 且 r>b`）——最准。
       夜街暗部是冷色（r<b），这一路能把它排除；实测 s4 首帧的深棕簿册正是这样被找到的。
    ② Canny 最大四边形（封面是浅色、或与背景同色系时的退路）。
    ③ 默认框："中心偏上横条"，带 3% 上宽下窄微透视。
       —— 宁可位置略偏，也好过整册一个字都没有。
    """
    import cv2
    import numpy as np

    H, W = img_bgr.shape[:2]

    def _pick4(mask):
        m = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best, best_a = None, 0.0
        for c in cs:
            a = cv2.contourArea(c)
            if a < H * W * float(min_frac) or a > H * W * 0.96:
                continue
            hl = cv2.convexHull(c)
            pr = cv2.arcLength(hl, True)
            for e in (0.02, 0.03, 0.04, 0.06, 0.08, 0.1):
                ap = cv2.approxPolyDP(hl, e * pr, True)
                if len(ap) != 4:
                    continue
                q = _order_quad(ap)
                bw = max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[3] - q[2]))
                bh = max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2]))
                ar = bh / max(1.0, bw)
                if 0.35 <= ar <= 2.8 and a > best_a:
                    best, best_a = q, a
                break
        return best

    b = img_bgr[:, :, 0].astype("int16")
    r = img_bgr[:, :, 2].astype("int16")
    v = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)[:, :, 2].astype("int16")
    warm_dark = (((v < 142) & (v > 18) & ((r - b) > 12)).astype(np.uint8)) * 255
    q = _pick4(warm_dark)
    if q is not None:
        return q

    g = cv2.GaussianBlur(cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    ed = cv2.dilate(cv2.Canny(g, 40, 120), np.ones((5, 5), np.uint8), iterations=2)
    q = _pick4(ed)
    if q is not None:
        return q

    cx, cy = W / 2.0, H * 0.46
    bw, bh = W * 0.56, H * 0.26
    return np.array([[cx - bw / 2, cy - bh / 2], [cx + bw / 2, cy - bh / 2],
                     [cx + bw * 0.485, cy + bh / 2], [cx - bw * 0.485, cy + bh / 2]],
                    dtype="float32")


def blank_book_ink(path, min_frac: float = 0.10) -> bool:
    """抹掉**深色封面上的浅色伪字**（模型自绘的"中旦白族单号"之类）。返回是否动过。

    `blank_paper_ink` 认的是亮纸，靠 `paper_quad` 找白底；书册封面是深色，
    那条路一个像素都找不到，于是程序标题只能叠在伪字上（实测 s4：五个字压在
    一排金色乱码上，两层字互相打架）。这里反过来找"封面内比底色亮很多的像素"
    —— 封面的烫金字/印刷字几乎都是这个特征 —— 再 inpaint。
    """
    try:
        import cv2
        import numpy as np
        img = cv2.imread(str(path))
        if img is None:
            return False
        q = book_cover_quad(img, min_frac=min_frac)
        if q is None:
            return False
        h, w = img.shape[:2]
        poly = np.zeros((h, w), np.uint8)
        cv2.fillPoly(poly, [q.astype(np.int32)], 255)
        poly = cv2.erode(poly, np.ones((9, 9), np.uint8), iterations=1)
        v = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 2]
        inside = v[poly > 0]
        if inside.size == 0:
            return False
        base = float(np.median(inside))
        ink = ((v > base + 26) & (poly > 0)).astype(np.uint8) * 255
        if ink.sum() == 0:
            return False
        # 只抹**细笔画**：封面的高光/反光是一大片亮区，按亮阈值一起抹会在封面上
        # 糊出一块灰雾（实测第一版右上角那块发白痕迹）。先用大核开运算提取"大块高光"，
        # 再从待 inpaint 的 mask 里减掉，只留细线状的字。
        big = cv2.morphologyEx(ink, cv2.MORPH_OPEN, np.ones((15, 15), np.uint8))
        if big.sum():
            big = cv2.dilate(big, np.ones((9, 9), np.uint8), iterations=2)
            ink = cv2.subtract(ink, big)
        if ink.sum() == 0:
            return False
        ink = cv2.dilate(ink, np.ones((5, 5), np.uint8), iterations=2)
        fixed = cv2.inpaint(img, ink, 5, cv2.INPAINT_TELEA)
        out = img.copy()
        out[poly > 0] = fixed[poly > 0]
        cv2.imwrite(str(path), out)
        return True
    except Exception as e:
        print(f"[book] blank ink failed: {e}")
        return False


def book_title_overlay(hero_path, title: str, out_path, *, min_frac: float = 0.10) -> bool:
    """把**封面标题**按封面透视贴上去（书册类专用）。成功返回 True。

    颜色按封面亮度自动选：深封面用烫金（会像真的烫印），浅封面用深墨。
    同样避让红色印章/贴纸。字是"印"上去的：带描边阴影 + alpha 0.94，
    不会像贴了一张白标签。
    """
    import cv2
    import numpy as np
    from PIL import Image, ImageDraw

    title = str(title or "").strip()
    if not title:
        return False
    img = cv2.imread(str(hero_path))
    if img is None:
        return False
    q = book_cover_quad(img, min_frac=min_frac)
    bw = int(max(np.linalg.norm(q[0] - q[1]), np.linalg.norm(q[3] - q[2])))
    bh = int(max(np.linalg.norm(q[0] - q[3]), np.linalg.norm(q[1] - q[2])))
    if bw < 120 or bh < 60:
        return False

    poly = np.zeros(img.shape[:2], np.uint8)
    cv2.fillPoly(poly, [q.astype(np.int32)], 255)
    v = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 2]
    mean_v = float(v[poly > 0].mean()) if (poly > 0).any() else 120.0
    if mean_v < 118:
        fill, stroke = (55, 175, 212, 255), (16, 18, 22, 235)     # 烫金 + 深描边
    else:
        fill, stroke = (28, 24, 20, 255), (238, 236, 230, 225)    # 深墨 + 浅描边

    lw, lh = max(360, bw * 2), max(150, bh * 2)
    layer = Image.new("RGBA", (lw, lh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    # 【#194 首测修正】第一版字号取 lh*0.44，实测字把整本册子吃满、还横溢到背景上
    # （`_t_book_title.png`：五个字压住封面下缘和裤腿）。真实书脊/封面的书名只占
    # 宽度一半左右、落在封面顶部 —— 收到 0.55 宽 + 上 30% 处，才像"印上去的"。
    f = _font(max(28, int(lh * 0.24)))
    while d.textlength(title, font=f) > lw * 0.55 and f.size > 22:
        f = _font(f.size - 2)
    tw = d.textlength(title, font=f)
    tx = (lw - tw) / 2.0
    ty = lh * 0.30 - f.size * 0.6
    d.text((tx, ty), title, font=f, fill=fill,
           stroke_width=max(2, int(f.size * 0.055)), stroke_fill=stroke)

    bgra = cv2.cvtColor(np.array(layer), cv2.COLOR_RGBA2BGRA)
    src = np.array([[0, 0], [lw, 0], [lw, lh], [0, lh]], dtype="float32")
    M = cv2.getPerspectiveTransform(src, q.astype("float32"))
    warped = cv2.warpPerspective(bgra, M, (img.shape[1], img.shape[0]),
                                 flags=cv2.INTER_LINEAR, borderValue=(0, 0, 0, 0))
    alpha = (warped[:, :, 3].astype("float32") / 255.0) * 0.94
    if alpha.max() <= 0:
        return False

    b = img[:, :, 0].astype("int16")
    g2 = img[:, :, 1].astype("int16")
    r = img[:, :, 2].astype("int16")
    red = ((r > 105) & ((r - b) > 45) & ((r - g2) > 45)).astype(np.uint8)
    if red.any():
        red = cv2.dilate(red, np.ones((9, 9), np.uint8), iterations=1)
        alpha[red > 0] = 0
    a3 = alpha[:, :, None]
    out = img.astype("float32") * (1 - a3) + warped[:, :, :3].astype("float32") * a3
    cv2.imwrite(str(out_path), out.clip(0, 255).astype(np.uint8))
    return True


def ensure_paper_slots(name: str, slots: dict) -> dict:
    """拆解层兜底：纸类道具必须带"纸上印什么"（中文），并落一份可复用的 `paper_spec`。

    【2026-12-09 用户口径】「乘客名单不应该是一张空白的纸，纸上应该有乘客名单」。
    只靠 LLM 填 `text_content` 靠不住（项目 6 实测：一个是空槽，一个填的是 slug
    `bus_ticket`），所以在入库前用代码按类型生成规格，落进 prompt_json：
    `text_content` 给下游提示词/卡片看，`paper_spec` 给拼版与分镜贴字用。
    """
    if not isinstance(slots, dict) or not slots:
        return slots
    try:
        from ..style_presets import is_flat_prop
    except Exception:
        return slots
    _sub = str(slots.get("subject") or "")
    _det = str(slots.get("details") or "")
    if not is_flat_prop(_sub, _det, name) and not is_book_prop(name, _sub, _det):
        return slots
    spec = paper_content_spec(name, slots)
    out = dict(slots)
    if not isinstance(out.get("paper_spec"), dict):
        out["paper_spec"] = spec
    cur = str(out.get("text_content") or "").strip()
    if not cur or not _is_cjk(cur):
        out["text_content"] = str(spec.get("title") or "")
    return out


def _text_strip(board, draw, box, text: str, note: str = ""):
    """牌面文字样张：**文字由程序写，模型一个字都不写**。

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
                       out_dir: Path, flat: bool = False):
    """拼道具设计板。返回 `(board_path, main_plain_path)`。

    `main_plain_path` 是主视角那格的**纯净单图**（无框线无标注、原尺寸不裁），
    专门给分镜当道具 IPA 参考：整张板是拼版（多格 + 中文信息栏 + 色卡），
    拿去当参考图只会把格线和文字一起喂进去，还会被 `_prop_main_crop` 的
    中心裁切切成半截道具 —— 这就是"资产库的道具图在分镜里用不上"的根因。
    """
    from PIL import Image, ImageDraw
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    board = Image.new("RGB", (PROP_BOARD_W, PROP_BOARD_H), PARCH)
    draw = ImageDraw.Draw(board)
    f_lab = _font(28)

    # 纸面内容：先算出来，主视图那格就要贴上去（不能只做版面下方的样张）
    if flat and not isinstance(slots.get("paper_spec"), dict):
        slots = dict(slots)
        slots["paper_spec"] = paper_content_spec(name, slots)
    _spec = (slots.get("paper_spec") if flat else None) or \
        (paper_content_spec(name, slots) if flat else None)
    hero_src = got.get("hero")
    if flat and _spec and hero_src:
        txt = out_dir / f"p{pid}_prop{eid}_hero_text_{seed}.png"
        try:
            # 先抹掉图面上可能已有的字（**复制一份再抹，不动原图**）。
            # 幂等：regenerate 复用已贴过字的 hero 时，直接再贴会出双重影（实测标题叠成两层）。
            import shutil as _sh
            base = Path(hero_src)
            clean = out_dir / f"p{pid}_prop{eid}_hero_clean_{seed}.png"
            try:
                _sh.copy(base, clean)
                if blank_paper_ink(clean):
                    base = clean
            except Exception:
                pass
            if paper_text_overlay(str(base), _spec, txt):
                hero_src = str(txt)
        except Exception as e:
            print(f"[prop board] paper text overlay failed: {e}")

    # 【#194】书册类：封面标题由程序贴（按封面四边形做透视，字体跟着角度走）。
    if (not flat) and hero_src and is_book_prop(name, str(slots.get("subject") or ""),
                                                str(slots.get("details") or "")):
        try:
            _bspec = slots.get("paper_spec") if isinstance(slots.get("paper_spec"), dict) \
                else paper_content_spec(name, slots)
            _bt = str((_bspec or {}).get("title") or "").strip()
            if not _bt:
                _bt = str(slots.get("text_content") or "").replace("\\n", "\n").split("\n")[0].strip()[:10]
            _txt = out_dir / f"p{pid}_prop{eid}_hero_text_{seed}.png"
            # 先抹掉模型自绘的封面伪字，再贴程序标题（否则两层字打架）
            import shutil as _sh2
            _base = Path(hero_src)
            _bclean = out_dir / f"p{pid}_prop{eid}_hero_bclean_{seed}.png"
            try:
                _sh2.copy(_base, _bclean)
                if blank_book_ink(_bclean):
                    _base = _bclean
            except Exception:
                pass
            if book_title_overlay(_base, _bt, _txt):
                hero_src = str(_txt)
                print(f"[prop board] 书册封面标题已程序贴：{name} → {_bt}")
        except Exception as e:
            print(f"[prop board] book title overlay failed: {e}")

    _paste_contain(board, draw, hero_src, P_BOX_HERO,
                   "主视角 · 俯视平铺" if flat else "主视角 · 参考", f_lab)

    # 多视图：**整张显示，不切格**。
    # 【实测 2026-12-07】一开始按三等分切开贴，模型并不严格在三分线上排布，切出来是
    # 半支笔 / 单截笔尖（第一次实测第 1 格只剩笔的中段）。整图贴进框反而完整，
    # 格子标签交给程序写在下方。
    _paste_contain(board, draw, got.get("ortho"), P_BOX_ORTHO,
                   "正面 / 背面" if flat else "正 / 侧 / 顶 多视角", f_lab)

    _paste_contain(board, draw, got.get("detail"), P_BOX_DETAIL,
                   "纸纹与墨迹" if flat else "材质与纹样", f_lab)

    # 类别：优先查表（slots 里是 core/bond/ambient）；传进来的若是已翻好的中文就直接用
    raw_cat = str(slots.get("category") or "").strip()
    cat_cn = CATEGORY_CN.get(raw_cat) or raw_cat
    rows = [("类别", cat_cn), ("材质", slots.get("material", "")),
            ("年代", slots.get("era", "")), ("细节", slots.get("details", "")),
            ("用途", slots.get("purpose", "")), ("互动", slots.get("interaction", ""))]
    surface = str(slots.get("text_content") or "").strip()
    _info_block(draw, P_BOX_INFO, "道具信息", rows)
    _swatch_block(board, draw, P_BOX_SWATCH, "配色", got.get("hero"))
    _title(draw, PROP_BOARD_W, name, "道具设计图", cat_cn)

    # 主视角纯净单图：另存一份不裁不标的原图，只给分镜当参考。
    # 【2026-12-09】贴过纸面内容的那张（hero_src）才是分镜该拿的 —— 否则分镜里
    # 道具参考图又是一张白纸，首帧生成出来自然还是白纸。
    main_plain = None
    if hero_src and Path(hero_src).exists():
        try:
            main_plain = out_dir / f"p{pid}_prop{eid}_main_{seed}.png"
            Image.open(hero_src).convert("RGB").save(main_plain)
        except Exception as e:
            print(f"[prop board] main plain failed: {e}")
            main_plain = None

    # 纸面内容样张（文字全由程序写）。
    # 【2026-12-08】原来只在 `slots.text_content` 非空时才加，而且不判语种——
    # 项目 6 两张纸道具因此一张完全空白（system_list）、一张印着英文 slug（bus_ticket）。
    # 现在：扁平纸类道具**一律**加面板，且内容按类型自动排中文。
    # 【坑】不能用 `board.crop((0, 0, W, H + 130))` 加高 —— crop 超出原图范围会填黑，
    # 样张条直接变一块黑底（实测 2026-12-07）。必须新建画布再 paste。
    if flat or (surface and _is_cjk(surface)):
        # 扁平纸类：正面样张 470 + 背面样张 480（背面样张是 2026-12-09 加的，见下）
        add_h = (470 + 480) if flat else 130
        taller_h = PROP_BOARD_H + add_h
        board2 = Image.new("RGB", (PROP_BOARD_W, taller_h), PARCH)
        board2.paste(board, (0, 0))
        draw2 = ImageDraw.Draw(board2)
        if flat and _spec:
            box = (24, PROP_BOARD_H - 10, PROP_BOARD_W - 48, 430)
            _paper_content_panel(board2, draw2, box, _spec,
                                 caption="正面")
            # 【2026-12-09】正面之外再给背面样张，且**必须是另一份内容**：
            # 用户口径「背面的文字与正面的文字不应该相同」。背面没内容
            # （paper_spec.back 为 None）就明写"背面留白"，避免下次又生成出一张
            # 印着正面字的背面（模型最常犯的错就是把两面画成同一面）。
            _back = paper_face(_spec, "back")
            band = (24, PROP_BOARD_H + 430, PROP_BOARD_W - 48, 430)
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
            strip = (24, PROP_BOARD_H - 10, PROP_BOARD_W - 48, 110)
            _text_strip(board2, draw2, strip, surface,
                        "生成时按此样张贴到票面 / 牌面；画面内文字一律不交给模型")
        board_path = out_dir / f"p{pid}_prop{eid}_board_{seed}.png"
        board2.save(board_path)
        return board_path, main_plain

    board_path = out_dir / f"p{pid}_prop{eid}_board_{seed}.png"
    board.save(board_path)
    return board_path, main_plain