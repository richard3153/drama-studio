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

from pathlib import Path

# 与角色板同一套纸面配色，资产库里两张板放一起不跳
PARCH = (243, 236, 221)
LINE = (206, 194, 174)
INK = (58, 50, 42)
SUB = (122, 108, 90)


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


def part_negative(kind: str, part: str) -> str:
    """该格"不该出现什么"。

    【不能一刀切】道具的 hero/detail 格允许**画面内容**里的字与手写（名单上的手写行、
    券面上的字），把这些也压掉会得到一张白纸；只压"版面标注"那一套（箭头/尺寸线/色卡/
    design sheet 语汇）。场景与三视格则连字母都不要。
    """
    if kind == "scene" or part == "ortho":
        return NO_ANNOTATION_NEG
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

    `surface_text` 只进 hero 格，而且它是**画面内容**（券面/牌面上的字），不是版面标注：
    这类字本来就必须出现在道具本体上，仍由模型写；写不对再用资产卡「📝 改字」局部重绘。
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
    text_bit = ""
    if surface_text and part == "hero":
        text_bit = (f'the Chinese characters "{surface_text}" printed on the front face, '
                    'accurate strokes, correctly spelled, the only lettering')

    if flat:
        if part == "hero":
            # 【实测 2026-12-07】只写 "partly illegible" 三版都还是满纸伪英文名字。
            # 根因是 `details`（"white paper with handwritten names, red pen ink"）被原样
            # 注入 —— 等于命令模型把"很多名字"写出来。这一格**不注入 details**，
            # 改成"大面积留白 + 顶部几笔淡铅笔痕"，宁可像一张还没填写的名单。
            # 具体姓名是叙事层和「📝 改字」的事，不需要模型逐字可读。
            return ", ".join(x for x in (
                f"top-down view of the single {subject} lying flat and centered",
                "slight curl at the paper edges, even soft studio light",
                "the sheet is mostly empty white paper with wide blank margins, "
                "only a red circle mark and two short red underline strokes on the sheet, "
                "no lines of text, no paragraphs, no readable words, no printed letters",
                era, text_bit,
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
        return ", ".join(x for x in (
            f"extreme close-up of the paper surface of the {subject}",
            "the paper fills the entire frame", "paper fibre, ink bleed, worn and creased edges",
            "loose unreadable handwriting strokes", details, material,
            "raking light, shallow depth of field, warm beige tone", lock, tail) if x)

    if part == "hero":
        return ", ".join(x for x in (
            f"three-quarter view of the single {subject}, centered and dominant",
            material, details, era, text_bit,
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
        "the surface fills the entire frame", details, material,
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




def compose_prop_board(got: dict, pid, eid, seed: int, name: str, slots: dict,
                       out_dir: Path, flat: bool = False):
    """拼道具设计板。返回 `(board_path, None)`。"""
    from PIL import Image, ImageDraw
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    board = Image.new("RGB", (PROP_BOARD_W, PROP_BOARD_H), PARCH)
    draw = ImageDraw.Draw(board)
    f_lab = _font(28)

    _paste_contain(board, draw, got.get("hero"), P_BOX_HERO,
                   "主视角 · 俯视平铺" if flat else "主视角 · 参考", f_lab)

    # 多视图：**整张显示，不切格**。
    # 【实测 2026-12-07】一开始按三等分切开贴，模型并不严格在三分线上排布，切出来是
    # 半支笔 / 单截笔尖（第一次实测第 1 格只剩笔的中段）。整图贴进框反而完整，
    # 格子标签交给程序写在下方。
    _paste_contain(board, draw, got.get("ortho"), P_BOX_ORTHO,
                   "正面 / 背面" if flat else "正 / 侧 / 顶 多视角", f_lab)

    _paste_contain(board, draw, got.get("detail"), P_BOX_DETAIL,
                   "纸纹与墨迹" if flat else "材质与纹样", f_lab)

    cat_cn = CATEGORY_CN.get(str(slots.get("category") or "").strip(), "")
    rows = [("类别", cat_cn), ("材质", slots.get("material", "")),
            ("年代", slots.get("era", "")), ("细节", slots.get("details", "")),
            ("用途", slots.get("purpose", "")), ("互动", slots.get("interaction", ""))]
    if str(slots.get("text_content") or "").strip():
        rows.append(("牌面文字", slots.get("text_content", "")))
    _info_block(draw, P_BOX_INFO, "道具信息", rows)
    _swatch_block(board, draw, P_BOX_SWATCH, "配色", got.get("hero"))
    _title(draw, PROP_BOARD_W, name, "道具设计图", cat_cn)

    board_path = out_dir / f"p{pid}_prop{eid}_board_{seed}.png"
    board.save(board_path)
    return board_path, None