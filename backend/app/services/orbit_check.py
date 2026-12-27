"""B3 360° 环绕验收：把定妆立绘转一圈，用眼睛（和三个硬指标）判断一致性。

为什么需要它：单张定妆照再好看，也证明不了"这个人换个角度还是这个人"。实际翻车
现场（P24/P25）大多是"正面没问题，一到 3/4 侧脸就换人"——而短剧里 3/4 侧脸占了
大半镜头。环绕验收就是把这个盲区摊开：同一套提示词、同一张底图，按 45° 递进转 8 帧，
拼成一条环绕带，让人一眼看出"转到第几帧开始不像了"。

三个可判指标（全部程序算，不靠人眼打分）：
  1. `face_dhash`：脸部裁剪的 dHash 汉明距离（0=几乎一致，>14 视为换人）——
     纯像素级指纹，对光照宽容，对五官结构敏感，够用且不需要额外模型；
  2. `aspect_drift`：主体包围盒宽高比相对正面帧的偏移（>18% 说明体型/服装被改胖改瘦）；
  3. `color_shift`：服装区域平均色相对正面帧的 RGB 距离（>38 说明换了衣服颜色）。

通道选择：Qwen-Image-Edit 2511 单图编辑（`_qwen_edit_two`，只喂 image1），
指令只写"转角度"，别的全部要求保持不变——这与 #381 五修的结论一致：
单图 edit 是唯一能同时保住"同脸同装"又能真的改姿态的通道；img2img 到 0.62
姿势一动不动，喂两张时又会把第二张的衣服整段抄走。

用法（服务层）：
    from .orbit_check import generate_orbit
    res = await generate_orbit(db, task, {"character_id": 55, "views": 8})
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from ..config import ASSETS_ROOT
from ..db import Character

logger = logging.getLogger(__name__)

ANGLES = (0, 45, 90, 135, 180, 225, 270, 315)
ANGLE_CN = {0: "正面", 45: "右前 45°", 90: "右侧 90°", 135: "右后 135°",
            180: "背面", 225: "左后 225°", 270: "左侧 270°", 315: "左前 315°"}

EDIT_PROMPT = ("rotate the same person to {angle} degrees around the vertical axis "
               "({cn} view), full body, the camera stays at chest height and the same distance; "
               "keep the face, hairstyle, garment cut, colours, fabric and props exactly "
               "identical to the input image; no change of clothing, no change of background")

NEG = ("ghosting, double exposure, translucent duplicate, semi-transparent silhouette, "
       "motion blur echo, outline echo, two overlapping copies of the same person, "
       "different person, changed face, new hairstyle, different clothes, different colours, "
       "extra limbs, distorted body, cropped feet, cut head, watermark, text")

# 判据阈值（改动要同步 docs/costume_and_orbit.md）
TH_DHASH = 14      # 脸部指纹汉明距离上限
TH_ASPECT = 0.18   # 体型读数参考线（仅作提示，不参与判定，理由见 verdict_of）
TH_COLOR = 38.0    # 服装平均色 RGB 距离上限


# ---------------------------------------------------------------- 图像度量

def _dhash(im, size: int = 8) -> int:
    g = im.convert("L").resize((size + 1, size))
    px = list(g.getdata())
    bits = 0
    k = 0
    for y in range(size):
        row = px[y * (size + 1):(y + 1) * (size + 1)]
        for x in range(size):
            bits |= (1 if row[x] > row[x + 1] else 0) << k
            k += 1
    return bits


def _ham(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def _bbox(im, tol: int = 55):
    """主体包围盒：找与四角背景色差异大于 tol 的像素范围。

    tol 取 55（不是 22）：实测 P29 定妆照背景是带渐变的灰，tol=22 会把整张图都判成
    "主体"，宽高比恒等于 1.0，于是 `aspect_drift` 恒为 0 —— 指标看着有值其实没信息量。
    tol=55 时包围盒落到真人身形上（ar 0.42、覆盖率 0.35）。覆盖率 >92% 视为没分出
    主体，直接返回 None，让上游把这一帧的体型指标标成"不可用"而不是给个 0。
    """
    g = im.convert("RGB").resize((160, 160))
    w, h = g.size
    px = g.load()
    corners = [px[1, 1], px[w - 2, 1], px[1, h - 2], px[w - 2, h - 2]]
    bg = tuple(sum(c[i] for c in corners) // 4 for i in range(3))
    xs, ys = [], []
    for y in range(h):
        for x in range(w):
            r, gg, b = px[x, y]
            if abs(r - bg[0]) + abs(gg - bg[1]) + abs(b - bg[2]) > tol * 3:
                xs.append(x)
                ys.append(y)
    if not xs:
        return None
    bb = (min(xs), min(ys), max(xs), max(ys))
    cover = ((bb[2] - bb[0]) / w) * ((bb[3] - bb[1]) / h)
    return None if cover > 0.92 else bb


def _face_crop(im):
    """脸部裁剪：取包围盒上部 1/3 的中间 60% —— 不做人脸检测，够用且零依赖。"""
    bb = _bbox(im)
    if not bb:
        w, h = im.size
        return im.crop((int(w * 0.25), int(h * 0.05), int(w * 0.75), int(h * 0.35)))
    x0, y0, x1, y1 = bb
    w, h = x1 - x0, y1 - y0
    return im.crop((x0 + int(w * 0.2), y0, x0 + int(w * 0.8), y0 + int(h * 0.34)))


def _garment_mean(im):
    """服装区域平均色：包围盒中部 30% 高度带（躯干），排除背景。"""
    from PIL import ImageStat
    bb = _bbox(im)
    if not bb:
        return tuple(round(v, 1) for v in ImageStat.Stat(im.convert("RGB")).mean)
    x0, y0, x1, y1 = bb
    h = y1 - y0
    box = (x0 + int((x1 - x0) * 0.25), y0 + int(h * 0.34),
           x0 + int((x1 - x0) * 0.75), y0 + int(h * 0.62))
    crop = im.convert("RGB").crop(box)
    return tuple(round(v, 1) for v in ImageStat.Stat(crop).mean)


def measure(base_path: str, path: str, skip_face: bool = False) -> dict:
    """算一帧相对基准帧的三个指标。

    `skip_face=True`（背面帧）：脸那一栏返回 None —— 背面根本没有脸，硬算出来的
    dHash 是头发的指纹，会给一个"通过"的假安心。宁可标"不适用"。
    """
    from PIL import Image
    import math
    with Image.open(base_path) as b0, Image.open(path) as p0:
        b = b0.convert("RGB")
        p = p0.convert("RGB")
        d0, d1 = _dhash(_face_crop(b)), _dhash(_face_crop(p))
        bb0, bb1 = _bbox(b), _bbox(p)
        a0 = (bb0[2] - bb0[0]) / max(1, bb0[3] - bb0[1]) if bb0 else 0
        a1 = (bb1[2] - bb1[0]) / max(1, bb1[3] - bb1[1]) if bb1 else 0
        c0, c1 = _garment_mean(b), _garment_mean(p)
    return {
        "face_dhash": None if skip_face else _ham(d0, d1),
        "aspect_drift": round(abs(a1 - a0) / a0, 3) if (a0 and a1) else None,
        "color_shift": round(math.dist(c0, c1), 1),
        "face_na": bool(skip_face),
        "aspect_na": not (a0 and a1),
    }


def verdict_of(m: dict) -> tuple[bool, str]:
    """判定只用两个指标：脸指纹、服装配色。

    `aspect_drift` **不参与判定**，只作读数。原因（P29 真跑 8 帧后发现）：人是转的，
    侧脸的投影宽度天然比正面窄 30% 左右 —— 90°/270° 帧的"体型偏移 34%"是**对的角度
    效应**，不是"被改胖改瘦"。拿它当判据会把正确结果判成缺陷。要真判体型必须同角度
    比对参考，本工具没有那个参考，所以它只显示数字、不进结论。
    """
    bad = []
    if m.get("face_dhash") is not None and m["face_dhash"] > TH_DHASH:
        bad.append(f"脸 {m['face_dhash']}>{TH_DHASH}")
    if m.get("color_shift", 0) > TH_COLOR:
        bad.append(f"配色 {m['color_shift']}>{TH_COLOR:.0f}")
    return (not bad), "；".join(bad)


# ---------------------------------------------------------------- 底图解析

def front_view_of(db, ch: Character) -> str | None:
    """取该角色的正面全身立绘：先查 `_view_index.json`，再退回资产目录里最新的 view_front。

    坑（P29 真跑暴露）：索引里的 `front` 只有文件名（`p29_view_front_00005_.png`），
    早先直接 `Path(p).is_file()` 判存在 —— 相对路径按**进程 CWD** 解析，永远不存在，
    于是三个角色全部掉进 glob 兜底，拿到同一张"最新"立绘。必须补 `root / p`。
    """
    root = ASSETS_ROOT / str(ch.project_id) / "assets"
    idx = root / "_view_index.json"
    if idx.exists():
        try:
            d = json.loads(idx.read_text(encoding="utf-8"))
            ent = d.get(str(ch.id)) or {}
            p = ent.get("front")
            if p:
                cand = Path(p)
                if not cand.is_absolute():
                    cand = root / p
                if cand.is_file():
                    return str(cand)
        except Exception:
            pass
    cands = sorted(root.glob(f"p{ch.project_id}_view_front_*.png"), key=lambda x: -x.stat().st_mtime)
    for c in cands:
        try:
            from PIL import Image
            with Image.open(c) as im:
                if im.height > im.width:
                    return str(c)
        except Exception:
            continue
    return cands[0].as_posix() if cands else None


# ---------------------------------------------------------------- 环绕带

_CJK_FONTS = ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhl.ttc",
              "C:/Windows/Fonts/simhei.ttf", "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc")


def _font(size: int = 15):
    """取一个能渲染中文的字体；一个都取不到时返回 (默认字体, False)。

    踩过的坑：直接用 `ImageDraw.text` 默认位图字体写「45° 右前 45°」，
    中文全渲染成方块（▮▮），而且角度数字被重复了一次（`{angle}° {ANGLE_CN}` 里
    ANGLE_CN 自带「45°」）。没有中文字体时退化成纯 ASCII 标签 `045 R45`。
    """
    from PIL import ImageFont
    for p in _CJK_FONTS:
        try:
            if Path(p).exists():
                return ImageFont.truetype(p, size), True
        except Exception:
            continue
    return ImageFont.load_default(), False


def _label(angle: int, ok: bool, cjk: bool) -> str:
    cn = ANGLE_CN.get(angle, "")
    short = {0: "F", 45: "FR", 90: "R", 135: "BR", 180: "B", 225: "BL", 270: "L", 315: "FL"}.get(angle, "")
    txt = f"{angle:03d} {short}" if not cjk else f"{angle:03d}° {cn}"
    return txt if ok else txt + " ✗"

async def generate_orbit(db, task, params: dict) -> dict:
    """按 45° 递进转 8 帧（可配 `views`），拼环绕带 + 三指标报告。

    params: {character_id, views=8, denoise?, model_key?}
    """
    from PIL import Image, ImageDraw
    from . import asset_service as A
    from ..scheduler.vram import pick_model
    from ..adapters.comfyui_adapter import ComfyUIAdapter

    cid = int(params.get("character_id") or 0)
    ch = db.get(Character, cid)
    if ch is None:
        raise ValueError(f"角色 {cid} 不存在")
    base = params.get("base_path") or front_view_of(db, ch)
    if not base:
        raise ValueError(f"角色 {ch.name} 没有可用的正面立绘（先出三视图/定妆照）")

    views = max(4, min(8, int(params.get("views") or 8)))
    angles = ANGLES[:views] if views == 8 else [round(360 / views * i) for i in range(views)]
    model_key, model = await pick_model("image_edit", "high", model_key="img_qwen_edit_2511",
                                        allowed_families=frozenset(("qwen_image_edit",)))
    task.model_key = model_key
    task.vram_gb = model.get("vram_gb")

    out_dir = ASSETS_ROOT / str(ch.project_id) / "assets" / "orbit"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    comfy = ComfyUIAdapter()
    with Image.open(base) as im0:
        qw, qh = im0.size
    seed = int(params.get("seed") or 0) or 20261227

    frames = []
    for i, ang in enumerate(angles):
        if i == 0:
            frames.append({"angle": ang, "path": base, "reused": True, **{}})
            continue
        prompt = EDIT_PROMPT.format(angle=ang, cn=ANGLE_CN.get(ang, f"{ang}°"))
        from ..scheduler.queue import update_progress
        update_progress(db, task, 0.1 + 0.8 * i / views, f"环绕 {i + 1}/{views}（{ANGLE_CN.get(ang, ang)}）")
        p = await A._qwen_edit_two(comfy, model, prompt, NEG, base, None,
                                   qw, qh, seed, out_dir,
                                   f"drama_studio/p{ch.project_id}_orbit_{cid}_{ang:03d}")
        frames.append({"angle": ang, "path": str(p), "reused": False})

    # 逐帧度量（基准 = 正面帧）；背面帧不参与脸部判定
    for f in frames:
        if f["reused"]:
            f.update({"face_dhash": 0, "aspect_drift": 0.0, "color_shift": 0.0,
                      "face_na": False, "aspect_na": False, "ok": True, "bad": ""})
            continue
        m = measure(base, f["path"], skip_face=(f["angle"] == 180))
        ok, bad = verdict_of(m)
        f.update({**m, "ok": ok, "bad": bad})

    # 拼环绕带（N 帧一行 + 角度标签；有中文字体才写中文，否则退 ASCII 缩写）
    try:
        with Image.open(base) as im0:
            tw = 260
            th = int(im0.height * tw / max(1, im0.width))
        sheet = Image.new("RGB", (tw * len(frames), th + 28), (246, 246, 246))
        dr = ImageDraw.Draw(sheet)
        font, cjk = _font(15)
        for i, f in enumerate(frames):
            with Image.open(f["path"]) as im:
                sheet.paste(im.convert("RGB").resize((tw, th)), (i * tw, 28))
            dr.text((i * tw + 6, 5), _label(f["angle"], f["ok"], cjk), font=font,
                    fill=(20, 20, 20) if f["ok"] else (190, 30, 30))
        strip = out_dir / f"orbit_{cid}_{stamp}.png"
        sheet.save(strip)
    except Exception as e:
        logger.warning("[B3] 拼图失败：%s", e)
        strip = None

    bad_frames = [f for f in frames if not f["ok"]]
    score = round(100 * (len(frames) - len(bad_frames)) / len(frames))
    note = f"环绕 {len(frames)} 帧，一致 {len(frames) - len(bad_frames)} 帧（{score} 分）"
    if bad_frames:
        note += "；" + "，".join(f"{f['angle']}° {f['bad']}" for f in bad_frames)
    _na = [f for f in frames if f.get("face_na") or f.get("aspect_na")]
    if _na:
        note += "；" + "，".join(
            f"{f['angle']}° " + "/".join(x for x in (
                "背面不计脸" if f.get("face_na") else "",
                "体型指标不可用（未分出主体轮廓）" if f.get("aspect_na") else "") if x)
            for f in _na)
    return {"character_id": cid, "name": ch.name, "base": base,
            "frames": frames, "strip": str(strip) if strip else "",
            "score": score, "note": note,
            "angles": angles}