"""方案 A：**脸区局部重绘锁脸**（只动脸，不动构图）。

问题背景（P44）：资产板与首帧"不是同一个人"。两轮提示词层修复把发型/服装/泥点拉回来了，
只剩**骨相**（脸宽、眉位、眼形、下巴）一直在漂——Qwen 首帧通道没有 IPAdapter，
身份全靠文字锚，模型会用自己的"清秀少年"先验覆盖五官。

为什么不走 SDXL + IPAdapter FaceID（实测结论，别再试一遍）：
  在本机拿 `ip-adapter-faceid-plusv2_sdxl` 对同一张脸区做 img2img，
  denoise 0.35/0.50 × 告白白国漫V3 / 3D电商 四组，结果是**换了画风而不是换回这张脸**：
  脸变胖、唇变红、泥点被画成"刺青"——因为 ① FaceID 的 embedding 是真人脸训练的，
  3D 卡通风脸对它是分布外；② SDXL 与 Qwen 不是同一个渲染器，怎么调都不会"同源"。
详见图 `docs/screenshots/p44/20_faceid_probe.png` 与 CHANGELOG「#P44-续三」。

本模块的做法（同源通道，零新模型）：
  ① `cv2.FaceDetectorYN`（yuNet，机上现成，零下载）在首帧上找人脸框；
  ② 以脸框中心取 1.7× 方形裁片 → 上采样到 848（脸在 9:16 中景里只有 ~80px）；
  ③ 裁片喂 Qwen-Image img2img，参考图 = 该角色**脸锁特写**（与出首帧时同一张），
     提示词用 `character_bible.bible_prompt` 的"同一张脸、不许重设计"口径，
     负面直接压"漂亮/大眼/红唇/尖下巴"这些美型偏置；
  ④ 按羽化椭圆贴回原帧，**其余像素一个都不改**。

为什么 denoise 默认 0.70：0.30/0.40 几乎不改变脸型（等于没做），0.65 起脸宽/眉位开始跟资产板
走，0.80 更贴但会略"显老"。0.70 是实测折中档（P44 s1：脸框 73x99）。

已知边界（v1 刻意保守）：
  · 只处理**单人镜且只检出一张脸**的镜头；多人镜像素级归属不可靠，宁可跳过并在 meta 里写明；
  · 脸区小于 ~40px 时上采样后信息不足，跳过（`FACE_MIN_PX`）；
  · 贴回用椭圆羽化，靠近脸框的发梢/耳廓会带一点重绘痕迹，近距离特写镜收益最大。
"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter
from sqlalchemy import select

FACE_LOCK_WF = "face_lock_qwen.json"
FACE_LOCK_SIDE = 848          # 脸区上采样边长：够 SDXL/Qwen 编进五官，又不至于让模型"重编场景"
FACE_LOCK_DENOISE = 0.70      # 实测折中档（0.30/0.40 不动、0.65/0.80 才真的改脸型）
FACE_CROP_FACTOR = 1.7        # 裁片边长 / 脸框长边：带住发髻与耳廓，太少会让脸"浮"在背景上
FACE_MIN_PX = 40              # 脸框短边低于此值 → 信息不足，跳过
FACE_MASK_PAD = 0.10          # 贴回椭圆的边距（相对裁片边长）
FACE_MASK_BLUR = 0.04         # 贴回羽化半径（相对裁片边长）

# yuNet 人脸检测模型：本机 ComfyUI 节点包里已经带了一份，零下载。
_YUNET_CANDIDATES = (
    Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes"
         r"\comfyui-vrgamedevgirl\assets\face_detection_yunet_2023mar.onnx"),
    Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes"
         r"\comfyui-vrgamedevgirl\assets\face_detection_yunet_2023mar (1).onnx"),
)

# 美型偏置的显式反面（这条负面是"脸像不像"的关键：模型默认会把人往"好看"推）
BEAUTY_NEG = (
    "beautiful face, pretty boy, handsome idol, big round eyes, double eyelid, "
    "red lips, glossy lips, sharp pointed chin, V-shaped jawline, narrow face, "
    "porcelain fair skin, airbrushed skin, anime boy, child proportions, "
    "arched thin eyebrows, raised eyebrows, slanted angry eyebrows, "
    "flat pasted skin, waxy flat face, smudged blurry face, lost shading, "
    "freckles, skin speckles, dots on skin, mottled skin, dirty speckled texture, "
    "heavy dirt, mud on face, soot patch, black smudge, dirt covering the cheek, "
    "large dark stains, big blotch on cheek, tattoo on cheek, "
    "photo, realistic skin pores, text, watermark, deformed eyes, two faces"
)
# 【#403g】脸区只有几十像素时，模型会把皮肤画"平"（4× 放大能看出磨皮感）。
# 尾句因此明确要求"保留原帧的明暗"并把眉毛钉死在参考图那一版（粗平眉是陆小满的身份特征）。
# 【#403h】泥点只写 faint dust，别写 dirt/small dirt smudges——写重了模型会在两颊糊出
# 一大块黑斑（A/B 图 `p44_facelock_ab.png` 里 d0.55/d0.70 两档都犯过）。
FACE_TAIL = ("close-up of the head and shoulders, matte stylized skin, "
             "keep the original shading and light direction of the frame, "
             "keep the same thick straight eyebrows as the reference, "
             "smooth even skin tone, faint dust on the cheeks only, "
             "soft even side light, one single face")


def _detector():
    import cv2
    for p in _YUNET_CANDIDATES:
        if p.exists():
            return p
    return None


def detect_faces(image_path: str | Path) -> list[tuple[int, int, int, int]]:
    """返回人脸框列表 [(x, y, w, h)]；没有检测器/没检出都返回空列表（调用方跳过即可）。

    【#403l】yuNet 在"书页/卷轴/扫帚"这类强纹理上会给出假脸，`score` 被一并取出并按
    面积做一次归并：比最大脸小 60% 以上的一律当误检丢掉，否则单人镜会被判成"多人镜"
    （P44 s1 `00024` 就这样被跳过过一次，画面里只有一个人）。
    """
    model = _detector()
    if model is None:
        print("[facelock] 找不到 yuNet 模型，跳过", flush=True)
        return []
    import cv2
    import numpy as np
    with Image.open(image_path) as im:
        rgb = im.convert("RGB")
        bgr = cv2.cvtColor(np.array(rgb), cv2.COLOR_RGB2BGR)
        det = cv2.FaceDetectorYN.create(str(model), "", (rgb.width, rgb.height), 0.5, 0.3, 50)
        det.setInputSize((rgb.width, rgb.height))
        _, faces = det.detect(bgr)
    if faces is None:
        return []
    boxes = []
    for row in faces:
        x, y, w, h = [float(v) for v in row[:4]]
        score = float(row[-1]) if len(row) >= 15 else 1.0
        if score < 0.55 or w <= 2 or h <= 2:
            continue
        boxes.append((int(x), int(y), int(w), int(h), w * h))
    if not boxes:
        return []
    boxes.sort(key=lambda b: -b[4])
    biggest = boxes[0][4]
    return [(x, y, w, h) for x, y, w, h, a in boxes if a >= biggest * 0.4]


def _square_crop(img: Image.Image, box, factor: float = FACE_CROP_FACTOR):
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    side = int(max(w, h) * factor)
    side = max(8, min(side, img.width, img.height))
    x0 = int(max(0, min(img.width - side, cx - side / 2)))
    y0 = int(max(0, min(img.height - side, cy - side / 2)))
    return img.crop((x0, y0, x0 + side, y0 + side)), (x0, y0, side)


def _paste_back(frame: Image.Image, info, gen: Image.Image, box=None) -> Image.Image:
    x0, y0, side = info
    # 【#403i】脸区只有一两百像素，重绘是在 848 上做的，等于把 5–7× 放大后的图又缩回去：
    # 模型在这段放大里"编"出来的高频皮纹，缩回目标尺寸就变成两颊一片密集小点
    # （4× 放大时最像"雀斑墙"）。缩之前先做一次 median，把这种 1px 级点噪声抹掉，
    # 再用轻锐化把五官轮廓找回来——比直接锐化温和得多。
    g = gen.convert("RGB").filter(ImageFilter.MedianFilter(7))
    g = g.resize((side, side), Image.LANCZOS)
    mask = Image.new("L", (side, side), 0)
    # 【#403k】蒙版别用"整张裁片的内切椭圆"：裁片是 1.7× 脸框，内切椭圆会一直铺到胸口，
    # 把衣领/肩线的明暗一起磨平（4× 对照图左侧肩膀就是这么糊掉的）。
    # 改成按**脸框**画椭圆：横向 ±0.42w，纵向从"眉上 0.55h"到"下巴下 0.42h"，只在头上。
    if box:
        bx, by, bw, bh = box
        ex0 = bx - bw * 0.42 - x0
        ex1 = bx + bw * 1.42 - x0
        ey0 = by - bh * 0.55 - y0
        ey1 = by + bh * 1.42 - y0
        ImageDraw.Draw(mask).ellipse((ex0, ey0, ex1, ey1), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(max(1.5, bh * 0.16)))
    else:
        ImageDraw.Draw(mask).ellipse(
            (int(side * FACE_MASK_PAD), int(side * FACE_MASK_PAD),
             side - int(side * FACE_MASK_PAD), side - int(side * FACE_MASK_PAD)), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(max(1, side * FACE_MASK_BLUR)))
    base = frame.convert("RGB").copy()
    softened = g.filter(ImageFilter.UnsharpMask(radius=1.0, percent=100, threshold=3))
    # 【#403j】留一点点原脸进结果（12%）：抹掉的是放大带来的点噪声，但**不加权的全替换**
    # 会把原帧两颊的泥点、颧骨阴影一起洗掉——那两样恰好是上一轮刚补回的身份线索。
    softened = Image.blend(base.crop((x0, y0, x0 + side, y0 + side)), softened, 0.88)
    base.paste(softened, (x0, y0), mask)
    return base


def _strip_dirt(pos: str) -> str:
    """把正向里的 dirt/smudge 从句摘掉。

    【#403h】init 就是原帧脸区裁片，泥点本来就在像素里；再在文字里强调一遍，
    模型会把它重绘成"两颊一大块黑斑"（A/B 实测 d0.55/0.60/0.70 三档都犯）。
    脸区重绘只需要管骨相/眉形/眼形，脏污交给底图。
    """
    out = []
    for seg in pos.split(","):
        s = seg.strip()
        if not s:
            continue
        low = s.lower()
        # 命中脏污词就整段丢掉（这些段都是独立短语，不会带走五官信息）
        if any(w in low for w in ("dirt", "smudge", "mud", "soot")):
            continue
        out.append(s)
    return ", ".join(out)


def face_prompt(db, shot, ref_label: str = "image_1") -> tuple[str, str]:
    """按角色圣经生成脸区提示词与负面。取不到就退回一句通用身份句。"""
    from . import character_bible as cb
    from ..db import Character
    names = json.loads(shot.characters_json or "[]") \
        if isinstance(shot.characters_json, str) else (shot.characters_json or [])
    pos = ""
    neg = ""
    if isinstance(names, list) and names:
        c = db.scalars(select(Character).where(Character.project_id == shot.project_id,
                                              Character.name == names[0])).first()
        if c is not None:
            try:
                slots = json.loads(c.prompt_json or "{}")
            except Exception:
                slots = {}
            if isinstance(slots, dict):
                bible = cb.bible_of(slots)
                pos = cb.bible_prompt(bible, ref_label=ref_label) or ""
                try:
                    neg = cb.bible_neg(bible) or ""
                except Exception:
                    neg = ""
    if not pos:
        pos = f"the exact same person as {ref_label}, identical face and hairstyle"
    return f"{_strip_dirt(pos)}, {FACE_TAIL}", ", ".join([x for x in (neg, BEAUTY_NEG) if x])


async def lock_frame(db, comfy, shot, image_path: str | Path, *,
                     denoise: float | None = None, on_stage=None) -> tuple[Path, dict]:
    """对一帧做脸区锁脸。返回 (新图路径, 说明)；跳过时返回原路径与 {"skipped": 原因}。

    **不改主链路**：新图另存 `*_lock.png`，调用方决定要不要把它当首帧。
    """
    src = Path(image_path)
    if not src.exists():
        return src, {"skipped": "图不存在"}
    faces = detect_faces(src)
    if not faces:
        return src, {"skipped": "没检出人脸"}
    if len(faces) > 1:
        # 多人镜像素归属不可靠（谁的脸对应谁的角色），v1 宁可跳过也不猜
        return src, {"skipped": f"检出 {len(faces)} 张脸，多人镜暂不处理"}
    x, y, w, h = faces[0]
    if min(w, h) < FACE_MIN_PX:
        return src, {"skipped": f"脸太小（{w}x{h}px）"}

    names = json.loads(shot.characters_json or "[]") \
        if isinstance(shot.characters_json, str) else (shot.characters_json or [])
    if not isinstance(names, list) or len(names) != 1:
        return src, {"skipped": "本镜不是单人镜"}

    from .shot_service import _char_ref_paths
    refs = _char_ref_paths(db, shot, limit=1)
    if not refs:
        return src, {"skipped": "该角色没有脸锁参考图"}
    ref = Path(refs[0])

    with Image.open(src) as _im:
        frame = _im.convert("RGB")
    crop, info = _square_crop(frame, (x, y, w, h))
    if on_stage:
        on_stage(f"锁脸：脸框 {w}x{h}，裁片 {crop.size[0]}px")

    # 临时裁片落在项目目录下，便于复现/回看（不进 git）
    work = src.parent / "_facelock"
    work.mkdir(parents=True, exist_ok=True)
    init_local = work / f"{src.stem}_face.png"
    crop.resize((FACE_LOCK_SIDE, FACE_LOCK_SIDE), Image.LANCZOS).save(init_local)
    ref_local = work / f"{src.stem}_ref{ref.suffix or '.png'}"
    with Image.open(ref) as r:
        r.convert("RGB").resize((FACE_LOCK_SIDE, FACE_LOCK_SIDE), Image.LANCZOS).save(ref_local)

    init_name = await comfy.upload_image(init_local)
    ref_name = await comfy.upload_image(ref_local)
    pos, neg = face_prompt(db, shot)

    wf = comfy.load_template(FACE_LOCK_WF)
    wf["9"]["inputs"]["image"] = init_name
    wf["20"]["inputs"]["image"] = ref_name
    wf["10"]["inputs"]["width"] = FACE_LOCK_SIDE
    wf["10"]["inputs"]["height"] = FACE_LOCK_SIDE
    wf["4"]["inputs"]["prompt"] = pos
    wf["4"]["inputs"]["negative_prompt"] = neg
    wf["5"]["inputs"]["denoise"] = float(denoise or FACE_LOCK_DENOISE)
    wf["5"]["inputs"]["seed"] = 0
    outs = await comfy.run(wf, filename_prefix="drama_studio/face_lock",
                           save_root=src.parent, on_stage=on_stage)
    if not outs:
        return src, {"skipped": "ComfyUI 没有返回图"}

    with Image.open(outs[0]) as g:
        merged = _paste_back(frame, info, g, box=(x, y, w, h))
    dst = src.with_name(f"{src.stem.rstrip('_')}_lock{src.suffix or '.png'}")
    merged.save(dst)
    info_out = {"path": str(dst), "face_box": [x, y, w, h],
                "denoise": float(denoise or FACE_LOCK_DENOISE),
                "ref": str(ref), "crop": list(info)}
    print(f"[facelock] 完成 {dst.name} denoise={info_out['denoise']}", flush=True)
    return dst, info_out

