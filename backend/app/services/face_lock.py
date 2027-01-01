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

为什么 denoise 默认 0.65：0.30/0.40 几乎不改变脸型（等于没做），0.65 起脸宽/眉位开始跟资产板
走，0.80 更贴但会略"显老"。0.70 是更早的折中档，用户看过 0.65/0.70 两档对照后定了 **0.65**
（改动更小、更保底）。

多人镜（#403m）：按"人脸↔角色"做归属，再一张张锁。归属不靠站位猜，靠**人脸嵌入**：
  同一套 `buffalo_l/w600k_r50.onnx`（ArcFace R50，机上现成）给"帧里的脸"和"角色脸锁参考图"
  各算一个 512 维向量，余弦相似度贪心匹配，低于 `FACE_ID_MIN_SIM` 的不锁并写明原因；
  画面左右顺序只用来做同名次冲突时的哨兵，不用来决定谁是谁。

已知边界：
  · 脸区小于 ~40px 时上采样后信息不足，跳过（`FACE_MIN_PX`）；
  · 贴回用椭圆羽化，靠近脸框的发梢/耳廓会带一点重绘痕迹，近距离特写镜收益最大；
  · 多人镜的锁脸成本是"每张脸一次 848 img2img"，两人镜约为单人镜的两倍。
"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter
from sqlalchemy import select

FACE_LOCK_WF = "face_lock_qwen.json"
FACE_LOCK_SIDE = 848          # 脸区上采样边长：够 SDXL/Qwen 编进五官，又不至于让模型"重编场景"
FACE_LOCK_DENOISE = 0.65      # 用户定档：0.30/0.40 不动，0.65 起跟板走，0.80 略老
FACE_CROP_FACTOR = 1.7        # 裁片边长 / 脸框长边：带住发髻与耳廓，太少会让脸"浮"在背景上
FACE_MIN_PX = 40              # 脸框短边低于此值 → 信息不足，跳过
FACE_MASK_PAD = 0.10          # 贴回椭圆的边距（相对裁片边长，仅无脸框时兜底用）
FACE_MASK_BLUR = 0.04         # 贴回羽化半径（相对裁片边长，仅无脸框时兜底用）
FACE_ID_MIN_SIM = 0.28        # 人脸嵌入余弦相似度下限：低于它不认这张脸属于任何角色
# 【#429 实测·提速】脸锁只重绘"脸区那一小块"，却一直是 25 步 fp8 全量采样：16:20 那张
# 848/25 步在 8G 卡上稳态就要 152 秒/张（两人镜 300 秒），冷启动首张还要 +330~450 秒。
# 本机已有的 `Qwen-Image-Edit-2511-Lightning-4steps` 蒸馏 LoRA 可以把 25 步压到 4 步：
#   同一张脸参考 + 同一提示词，实测（848×848，RTX 4070 Laptop 8G）
#     25 步 + NAG（旧）        152 s
#      4 步 + LoRA + NAG       32 s
#      4 步 + LoRA 无 NAG      20 s   ← 与上一档画质肉眼无差，取这一档
# 所以快档 = 4 步 + Lightning LoRA + 关掉 NAG（NAG 在 4 步档只多 12 秒、不改善画面）。
# 快档的脸比 25 步档略"油"（对比图 docs/img/_probe429/），但锁完是缩回小尺寸贴回，
# 最终成片几乎看不出；要极限画质时把 FACE_LOCK_FAST 关掉即可回到 25 步。
FACE_LOCK_STEPS = 25
FACE_FAST_STEPS = 4
FACE_FAST_LORA = "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"
FACE_LOCK_FAST = True         # 默认走快档；meta 里会记 quality=fast|final 便于回溯
# 【#403m 实测】偏航角上限：yuNet 五点里"鼻尖 x 相对两眼中点的偏移 / 眼距"≈ yaw。
# s11 双人镜实测 苏见月 0.265（浅侧，锁完还行）、陆小满 **-0.711**（接近正侧）——
# 拿正脸资产板去重绘那张侧脸，模型把它"掰正"了：眉更浓、脸颊更平滑、侧脸被换成正面，
# 反而离板更远。所以偏航超过 0.35 的脸直接跳过，只锁得住的那些。
FACE_MAX_YAW = 0.35

# yuNet 人脸检测模型：本机 ComfyUI 节点包里已经带了一份，零下载。
_YUNET_CANDIDATES = (
    Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes"
         r"\comfyui-vrgamedevgirl\assets\face_detection_yunet_2023mar.onnx"),
    Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes"
         r"\comfyui-vrgamedevgirl\assets\face_detection_yunet_2023mar (1).onnx"),
)
# ArcFace R50：insightface buffalo_l 里的识别模型，同样零下载（cv2.dnn 直接读 onnx）
_ARCFACE_CANDIDATES = (
    Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models\insightface"
         r"\models\buffalo_l\w600k_r50.onnx"),
)
# ArcFace 标准五点模板（112×112）
_ARC_TEMPLATE = ((38.2946, 51.6963), (73.5318, 51.5014), (56.0252, 71.7366),
                 (41.5493, 92.3655), (70.7299, 92.2041))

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


# ---------------------------------------------------------------- 检测 / 识别

def _detector():
    for p in _YUNET_CANDIDATES:
        if p.exists():
            return p
    return None


def _arcface():
    for p in _ARCFACE_CANDIDATES:
        if p.exists():
            import cv2
            try:
                return cv2.dnn.readNetFromONNX(str(p))
            except Exception as e:  # 模型坏了就当没有，锁脸退化成"只检脸不认人"
                print(f"[facelock] ArcFace 载入失败：{e}", flush=True)
                return None
    return None


def detect_faces_raw(image_path: str | Path) -> list[dict]:
    """检出人脸，返回 [{"box": (x,y,w,h), "score": s, "lms": ((x,y)*5)}]。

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
    out = []
    for row in faces:
        x, y, w, h = [float(v) for v in row[:4]]
        score = float(row[-1]) if len(row) >= 15 else 1.0
        if score < 0.55 or w <= 2 or h <= 2:
            continue
        lms = tuple((float(row[4 + i * 2]), float(row[5 + i * 2])) for i in range(5))
        out.append({"box": (int(x), int(y), int(w), int(h)), "score": score,
                    "lms": lms, "_area": w * h})
    if not out:
        return []
    out.sort(key=lambda d: -d["_area"])
    biggest = out[0]["_area"]
    out = [d for d in out if d["_area"] >= biggest * 0.4]
    out.sort(key=lambda d: d["box"][0])       # 从左到右，便于日志与冲突哨兵
    for d in out:
        d.pop("_area", None)
    return out


def detect_faces(image_path: str | Path) -> list[tuple[int, int, int, int]]:
    """只要人脸框（对外兼容旧调用），顺序从左到右。"""
    return [d["box"] for d in detect_faces_raw(image_path)]


def face_yaw(lms) -> float:
    """五点定标人脸偏航：鼻尖 x 相对两眼中点的偏移 / 眼距（正脸≈0，正侧脸≈±0.7）。"""
    try:
        (l, r, n) = lms[0], lms[1], lms[2]
        dist = ((float(l[0]) - float(r[0])) ** 2 + (float(l[1]) - float(r[1])) ** 2) ** 0.5
        if dist < 1e-6:
            return 0.0
        return (float(n[0]) - (float(l[0]) + float(r[0])) / 2) / dist
    except Exception:
        return 0.0


def _align_112(img: Image.Image, lms) -> "object":
    """按 ArcFace 五点模板做相似变换，裁成 112×112（RGB ndarray）。"""
    import cv2
    import numpy as np
    src = np.array(lms, dtype=np.float32)
    dst = np.array(_ARC_TEMPLATE, dtype=np.float32)
    M, _ = cv2.estimateAffinePartial2D(src, dst, method=cv2.LMEDS)
    if M is None:
        M = cv2.getAffineTransform(src[:3], dst[:3])
    arr = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    aligned = cv2.warpAffine(arr, M, (112, 112), borderValue=0)
    return cv2.cvtColor(aligned, cv2.COLOR_BGR2RGB)


def _embed(net, img: Image.Image, lms) -> "object | None":
    import cv2
    import numpy as np
    if net is None:
        return None
    try:
        aligned = _align_112(img, lms)
        blob = cv2.dnn.blobFromImage(aligned, 1.0 / 127.5, (112, 112),
                                     (127.5, 127.5, 127.5), swapRB=False)
        net.setInput(blob)
        v = net.forward().reshape(-1).astype(np.float32)
        n = float(np.linalg.norm(v)) or 1.0
        return v / n
    except Exception as e:
        print(f"[facelock] 嵌入失败：{e}", flush=True)
        return None


_EMB_CACHE: dict[str, object] = {}


def ref_embedding(path: str | Path):
    """角色参考图的人脸嵌入（按路径缓存）。取不到返回 None。"""
    key = str(path)
    if key in _EMB_CACHE:
        return _EMB_CACHE[key]
    vec = None
    net = _arcface()
    faces = detect_faces_raw(path)
    if net is not None and faces:
        with Image.open(path) as im:
            vec = _embed(net, im.convert("RGB"), faces[0]["lms"])
    _EMB_CACHE[key] = vec
    return vec


# ---------------------------------------------------------------- 裁片 / 贴回

def _square_crop(img: Image.Image, box, factor: float = FACE_CROP_FACTOR):
    x, y, w, h = box
    cx, cy = x + w / 2, y + h / 2
    side = int(max(w, h) * factor)
    side = max(8, min(side, img.width, img.height))
    x0 = int(max(0, min(img.width - side, cx - side / 2)))
    y0 = int(max(0, min(img.height - side, cy - side / 2)))
    return img.crop((x0, y0, x0 + side, y0 + side)), (x0, y0, side)


def _edge_fade(mask: Image.Image, side: int, band_ratio: float = 0.12) -> Image.Image:
    """给蒙版叠一层"到裁片边界的渐隐"，解决贴回后的**方块接缝**（#429b）。

    为什么会出接缝：蒙版椭圆的纵向范围是"眉上 0.55h → 下巴下 1.42h"，脸框一大或机位一低，
    椭圆的上下沿就会超过 768 的裁片高度，被裁片边界**截成直边**；贴回时那条直边两侧
    分别是"重绘过的脸"和"原帧"，明暗/锐度不同 → 额头上一道横线、锁骨下一道横线，
    整块脸像贴上去的。P47 ep2 s4 第二轮首帧（脸框 412×522）就是这么暴露的。

    做法：乘一张边长 12% 的线性斜坡权重，让任何贴到裁片边缘的蒙版自己淡出到 0。
    """
    import numpy as np
    band = max(4, int(side * band_ratio))
    m = np.asarray(mask, dtype=np.float32) / 255.0
    ramp = np.linspace(0.0, 1.0, band, dtype=np.float32)
    w = np.ones((side, side), dtype=np.float32)
    w[:band, :] *= ramp[:, None]
    w[-band:, :] *= ramp[::-1][:, None]
    w[:, :band] *= ramp[None, :]
    w[:, -band:] *= ramp[::-1][None, :]
    return Image.fromarray((m * w * 255.0).clip(0, 255).astype(np.uint8))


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
        # 【#429b】椭圆必须**整个装进裁片**，否则会被裁片边界截成直线，贴回就出现方块接缝。
        # 旧写法直接按脸框算 (bx±0.42w, by-0.55h..by+1.42h)：脸框 412×522 时椭圆高 1.97h≈1029px，
        # 远超 768 的裁片 → 上下都被截平，P47 ep2 s4 第 2 轮首帧额头与锁骨各出现一条横线。
        # 现在按比例收到裁片内（脸本来就在裁片中央，缩一点仍盖住五官），中心再夹进安全区。
        pad = max(4, int(side * 0.06))
        ew = min(bw * 1.84, side - 2 * pad)
        eh = min(bh * 1.97, side - 2 * pad)
        cx = (bx + bw / 2) - x0
        cy = (by + bh / 2) - y0
        cx = min(max(cx, pad + ew / 2), side - pad - ew / 2)
        cy = min(max(cy, pad + eh / 2), side - pad - eh / 2)
        ImageDraw.Draw(mask).ellipse((cx - ew / 2, cy - eh / 2, cx + ew / 2, cy + eh / 2), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(max(1.5, bh * 0.16)))
    else:
        ImageDraw.Draw(mask).ellipse((int(side * FACE_MASK_PAD), int(side * FACE_MASK_PAD),
                                      side - int(side * FACE_MASK_PAD),
                                      side - int(side * FACE_MASK_PAD)), fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(max(1, side * FACE_MASK_BLUR)))
    # 【#429b】贴到裁片边缘的蒙版一律淡出，否则大脸框/低机位时会留下方块接缝
    mask = _edge_fade(mask, side)
    base = frame.convert("RGB").copy()
    softened = g.filter(ImageFilter.UnsharpMask(radius=1.0, percent=100, threshold=3))
    # 【#403j】留一点点原脸进结果（12%）：抹掉的是放大带来的点噪声，但**不加权的全替换**
    # 会把原帧两颊的泥点、颧骨阴影一起洗掉——那两样恰好是上一轮刚补回的身份线索。
    softened = Image.blend(base.crop((x0, y0, x0 + side, y0 + side)), softened, 0.88)
    base.paste(softened, (x0, y0), mask)
    return base


# ---------------------------------------------------------------- 提示词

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


def face_prompt_for(db, shot, name: str, ref_label: str = "image_1") -> tuple[str, str]:
    """按**指定角色**的圣经生成脸区提示词与负面。取不到就退回一句通用身份句。"""
    from . import character_bible as cb
    from ..db import Character
    pos = ""
    neg = ""
    if name:
        c = db.scalars(select(Character).where(Character.project_id == shot.project_id,
                                              Character.name == name)).first()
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


def face_prompt(db, shot, ref_label: str = "image_1") -> tuple[str, str]:
    """兼容旧调用：用本镜第一个角色。"""
    names = json.loads(shot.characters_json or "[]") \
        if isinstance(shot.characters_json, str) else (shot.characters_json or [])
    name = names[0] if isinstance(names, list) and names else ""
    return face_prompt_for(db, shot, name, ref_label=ref_label)


def _char_faces(db, shot) -> list[tuple[str, str]]:
    """本镜每个角色的脸锁参考图（缺失时退回同版正面立绘）。"""
    from ..db import Character
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")]
    except Exception:
        return []
    out = []
    for nm in names:
        if not nm:
            continue
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id, Character.name == nm)).first()
        if c is None:
            continue
        face = str(getattr(c, "face_lock_path", "") or "")
        if face and Path(face).exists():
            out.append((nm, face))
            continue
        from .shot_service import _latest_front_board
        board = _latest_front_board(db, c.id)
        if board:
            out.append((nm, str(board)))
    return out


def _assign_faces(faces: list[dict], chars: list[tuple[str, str]]) -> list[dict]:
    """人脸 → 角色 的贪心匹配（按余弦相似度从高到低）。

    返回 [{"face": face, "name": name, "ref": path, "sim": float}]，只保留过了阈值的；
    同一角色只认一张脸（同名次冲突时保留相似度更高的那张）。
    """
    net = _arcface()
    if net is None or not chars:
        return []
    refs = [(nm, p, ref_embedding(p)) for nm, p in chars]
    refs = [(nm, p, v) for nm, p, v in refs if v is not None]
    if not refs:
        return []
    pairs = []
    for fi, f in enumerate(faces):
        try:
            with Image.open(f.get("_src")) as im:      # 由 lock_frame 塞进来的原图路径
                q = _embed(net, im.convert("RGB"), f["lms"])
        except Exception:
            q = None
        if q is None:
            continue
        for nm, p, v in refs:
            sim = float((q * v).sum())
            pairs.append((sim, fi, nm, p))
    pairs.sort(key=lambda t: -t[0])
    used_f, used_n, out = set(), set(), []
    for sim, fi, nm, p in pairs:
        if sim < FACE_ID_MIN_SIM:
            break
        if fi in used_f or nm in used_n:
            continue
        used_f.add(fi)
        used_n.add(nm)
        out.append({"face": faces[fi], "name": nm, "ref": p, "sim": round(sim, 3)})
    out.sort(key=lambda d: d["face"]["box"][0])       # 贴回顺序无所谓，日志按左右
    return out


# ---------------------------------------------------------------- 单脸重绘 / 贴回

async def _lock_one(comfy, frame: Image.Image, *, box, lms, ref: Path, pos: str, neg: str,
                    denoise: float, work: Path, save_root: Path, tag: str, src_stem: str,
                    on_stage=None, fast: bool | None = None) -> tuple[Image.Image, dict]:
    """对**一张**脸做重绘并贴回，返回 (新帧, 说明)。异常向上抛，由调用方兜底。

    fast（#429）：True 走 4 步 Lightning 蒸馏档（约 20 秒/脸），False 走 25 步（约 152 秒/脸）。
    """
    x, y, w, h = box
    crop, info = _square_crop(frame, (x, y, w, h))
    use_fast = FACE_LOCK_FAST if fast is None else bool(fast)
    if on_stage:
        on_stage(f"锁脸{tag}：脸框 {w}x{h}，裁片 {crop.size[0]}px，"
                 f"{FACE_FAST_STEPS + 0 if use_fast else FACE_LOCK_STEPS} 步"
                 f"{'快档' if use_fast else '成片档'}")

    work.mkdir(parents=True, exist_ok=True)
    init_local = work / f"{src_stem}_{tag}_face.png"
    crop.resize((FACE_LOCK_SIDE, FACE_LOCK_SIDE), Image.LANCZOS).save(init_local)
    ref_local = work / f"{src_stem}_{tag}_ref{ref.suffix or '.png'}"
    with Image.open(ref) as r:
        r.convert("RGB").resize((FACE_LOCK_SIDE, FACE_LOCK_SIDE), Image.LANCZOS).save(ref_local)

    init_name = await comfy.upload_image(init_local)
    ref_name = await comfy.upload_image(ref_local)

    wf = comfy.load_template(FACE_LOCK_WF)
    wf["9"]["inputs"]["image"] = init_name
    wf["20"]["inputs"]["image"] = ref_name
    wf["10"]["inputs"]["width"] = FACE_LOCK_SIDE
    wf["10"]["inputs"]["height"] = FACE_LOCK_SIDE
    wf["4"]["inputs"]["prompt"] = pos
    wf["4"]["inputs"]["negative_prompt"] = neg
    wf["5"]["inputs"]["denoise"] = float(denoise)
    wf["5"]["inputs"]["seed"] = 0
    if use_fast:
        # 模板里没有 LoraLoaderModelOnly，按节点号动态挂一条（"30" 与模板 1/2/3/4/5/7/9/10/11/12/20 不冲突）。
        # KSampler.model 直接从 UNETLoader 取，绕过 NAGGuidance（模板里 12 号），
        # 4 步档下 NAG 只是白多 12 秒。
        wf["30"] = {"class_type": "LoraLoaderModelOnly",
                    "inputs": {"model": ["1", 0], "lora_name": FACE_FAST_LORA,
                               "strength_model": 1.0}}
        wf["5"]["inputs"]["model"] = ["30", 0]
        wf["5"]["inputs"]["steps"] = FACE_FAST_STEPS
        wf["5"]["inputs"]["cfg"] = 1.0
        wf.pop("12", None)          # NAG 节点摘掉：没有消费者，留着也会被 ComfyUI 跳过
    else:
        wf["5"]["inputs"]["steps"] = FACE_LOCK_STEPS
    outs = await comfy.run(wf, filename_prefix="drama_studio/face_lock",
                           save_root=save_root, on_stage=on_stage)
    if not outs:
        raise RuntimeError("ComfyUI 没有返回图")
    with Image.open(outs[0]) as g:
        merged = _paste_back(frame, info, g, box=(x, y, w, h))
    return merged, {"face_box": [x, y, w, h], "denoise": float(denoise),
                    "quality": "fast" if use_fast else "final",
                    "steps": FACE_FAST_STEPS if use_fast else FACE_LOCK_STEPS,
                    "lora": FACE_FAST_LORA if use_fast else "",
                    "ref": str(ref), "crop": list(info)}


# ---------------------------------------------------------------- 对外入口

async def warmup(comfy, *, side: int = 384, on_stage=None) -> dict:
    """预热快档：把 19.5GB 主模型 + 4 步 Lightning LoRA + TE/VAE 一次性 stage 好。

    为什么要单独做这件事（#429 实测）：ComfyUI 冷启后**第一张**图要 330~450 秒，全花在
    `Model QwenImage prepared for dynamic VRAM loading. 19483MB Staged` 这类权重换页上；
    同一进程里第二张起只要 20~30 秒。用户看到的"单张脸锁图二十多分钟"正是
    「冷启动 + 首帧 + 两张脸锁 + 中途被 interrupt 重来一遍」叠加的结果。
    预热把这笔固定开销挪到"人不看图的时候"付掉。返回耗时，便于面板显示。
    """
    import time
    from PIL import Image as _Im
    t0 = time.time()
    if on_stage:
        on_stage("预热：加载主模型与 4 步 LoRA（首次约 5 分钟，之后 20 秒级）")
    work = Path(comfy.save_root if getattr(comfy, "save_root", None) else "data/downloads") / "_warmup"
    work.mkdir(parents=True, exist_ok=True)
    # 一张纯灰小图当 init：预热只关心"权重进没进显存"，内容无所谓，越小越快。
    seed_img = work / "warmup_gray.png"
    _Im.new("RGB", (side, side), (128, 128, 128)).save(seed_img)
    init_name = await comfy.upload_image(seed_img)
    wf = comfy.load_template(FACE_LOCK_WF)
    wf["9"]["inputs"]["image"] = init_name
    wf["20"]["inputs"]["image"] = init_name
    wf["10"]["inputs"]["width"] = side
    wf["10"]["inputs"]["height"] = side
    wf["4"]["inputs"]["prompt"] = "gray"
    wf["4"]["inputs"]["negative_prompt"] = "color"
    wf["5"]["inputs"]["denoise"] = 1.0
    wf["5"]["inputs"]["seed"] = 0
    wf["5"]["inputs"]["steps"] = FACE_FAST_STEPS
    wf["30"] = {"class_type": "LoraLoaderModelOnly",
                "inputs": {"model": ["1", 0], "lora_name": FACE_FAST_LORA,
                           "strength_model": 1.0}}
    wf["5"]["inputs"]["model"] = ["30", 0]
    wf.pop("12", None)
    outs = await comfy.run(wf, filename_prefix="drama_studio/_warmup",
                           save_root=work, on_stage=on_stage, timeout=1800)
    sec = round(time.time() - t0, 1)
    print(f"[#429] 预热完成 {sec}s（{len(outs)} 张）", flush=True)
    return {"ok": bool(outs), "sec": sec, "lora": FACE_FAST_LORA, "steps": FACE_FAST_STEPS}


# ---------------------------------------------------------------- 对外入口

async def lock_frame(db, comfy, shot, image_path: str | Path, *,
                     denoise: float | None = None, fast: bool | None = None,
                     on_stage=None) -> tuple[Path, dict]:
    """对一帧做脸区锁脸。返回 (新图路径, 说明)；跳过时返回原路径与 {"skipped": 原因}。

    **不改主链路**：新图另存 `*_lock.png`，调用方决定要不要把它当首帧。
    单人镜锁一张脸；多人镜先做"人脸↔角色"归属，再一张张锁（#403m）。
    """
    src = Path(image_path)
    if not src.exists():
        return src, {"skipped": "图不存在"}
    faces = detect_faces_raw(src)
    if not faces:
        return src, {"skipped": "没检出人脸"}
    for f in faces:
        f["_src"] = str(src)

    small = [f for f in faces if min(f["box"][2], f["box"][3]) < FACE_MIN_PX]
    faces = [f for f in faces if f not in small]
    # 【#403m 实测】侧脸不锁：正脸资产板重绘近侧脸 = 把脸"掰正"（s11 陆小满 yaw -0.711，
    # 锁完眉毛变浓、脸颊变平，比不锁更不像）。把越界的脸摘出来，最后写进 meta。
    profile = [f for f in faces if abs(face_yaw(f.get("lms"))) > FACE_MAX_YAW]
    faces = [f for f in faces if f not in profile]

    chars = _char_faces(db, shot)
    if not chars:
        return src, {"skipped": "该镜角色没有脸锁参考图"}
    work = src.parent / "_facelock"
    stem = src.stem.rstrip("_")
    dn = float(denoise or FACE_LOCK_DENOISE)

    if not faces:
        if profile:
            b = profile[0]["box"]
            return src, {"skipped": f"只有侧脸（yaw {face_yaw(profile[0].get('lms')):.2f}，"
                                    f"脸框 {b[2]}x{b[3]}px），正脸板重绘会把脸掰正"}
        b = small[0]["box"] if small else (0, 0, 0, 0)
        return src, {"skipped": f"脸太小（{b[2]}x{b[3]}px）"}

    with Image.open(src) as _im:
        frame = _im.convert("RGB")

    # —— 单人镜：沿用"本镜第一个角色"的老口径，省一次嵌入 ——
    if len(faces) == 1 and len(chars) == 1:
        pos, neg = face_prompt_for(db, shot, chars[0][0])
        frame, info = await _lock_one(comfy, frame, box=faces[0]["box"], lms=faces[0]["lms"],
                                      ref=Path(chars[0][1]), pos=pos, neg=neg,
                                      denoise=dn, work=work, save_root=src.parent, tag="p1", src_stem=stem,
                                      on_stage=on_stage, fast=fast)
        dst = src.with_name(f"{stem}_lock{src.suffix or '.png'}")
        frame.save(dst)
        info.update({"path": str(dst), "denoise": dn, "mode": "single"})
        print(f"[facelock] 完成 {dst.name} denoise={dn}", flush=True)
        return dst, info

    # —— 多人镜（或单人镜但库里有多人）：先归属再逐张锁 ——
    assign = _assign_faces(faces, chars)
    if not assign:
        return src, {"skipped": f"检出 {len(faces)} 张脸，但没匹配上任何角色（人脸嵌入未过阈值）"}

    infos = []
    for i, a in enumerate(assign):
        pos, neg = face_prompt_for(db, shot, a["name"])
        frame, info = await _lock_one(comfy, frame, box=a["face"]["box"], lms=a["face"]["lms"],
                                      ref=Path(a["ref"]), pos=pos, neg=neg, denoise=dn,
                                      work=work, save_root=src.parent, tag=f"p{i + 1}", src_stem=stem,
                                      on_stage=on_stage, fast=fast)
        info.update({"character": a["name"], "sim": a["sim"]})
        infos.append(info)

    dst = src.with_name(f"{stem}_lock{src.suffix or '.png'}")
    frame.save(dst)
    out = {"path": str(dst), "denoise": dn,
           "mode": "multi" if (len(faces) + len(profile)) > 1 else "single",
           "faces": infos, "detected": len(faces) + len(profile), "locked": len(infos)}
    notes = []
    if len(infos) < len(faces):
        notes.append(f"检出 {len(faces)} 张正脸，只锁了 {len(infos)} 张（其余未匹配上角色）")
    if profile:
        notes.append("跳过 %d 张侧脸（yaw %s）" % (
            len(profile), ", ".join(f"{face_yaw(f.get('lms')):.2f}" for f in profile)))
    if notes:
        out["note"] = "；".join(notes)
    print(f"[facelock] 完成 {dst.name} 多人镜锁了 {len(infos)}/{len(faces) + len(profile)} 张脸"
          f"{'（侧脸跳过 %d）' % len(profile) if profile else ''}", flush=True)
    return dst, out

