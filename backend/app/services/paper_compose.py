# -*- coding: utf-8 -*-
"""纸面合成：把道具主图的**纸面**透视贴回首帧，保住汉字字形。

为什么要这条通道（P10 第 4 镜实测）：
  · 首帧可以靠提示词压住乱码（"one legible headline line only" + previz 当底图），
    但纸面第二三行取决于模型当天心情，纯提示词版直接是伪字；
  · 视频阶段更要命：首帧干净，H3 在 i2v 里把纸面重画一遍，标题被打散成
    「陈政车 0 0 8 0 6 2014」，右侧还长出一片密集填字。
  · 结论：**汉字不该让扩散模型画**。字形只从资产图取，位置由 previz 的
    3D 纸面投影四边形给出（blender_previz 渲图时一并写进侧车 `prop_quads`）。

对齐口径：
  · 四边形来自 previz 那一帧的相机投影；首帧是同一机位 img2img 出来的，
    纸的位置与之基本重合（差几像素不影响观感）。
  · 合成用"底图局部亮度当乘子"做光影贴合：纸被顶灯打亮、被手挡住的地方会跟着暗，
    不会像贴纸一样浮在画面上。
"""
from __future__ import annotations

from pathlib import Path


def _paper_crop(img, inset: float = 0.03):
    """裁掉纸外的底色留白，只留纸本身。

    道具主图是"一张纸摆在中性底上"，四周留白占 10~15%。不裁掉这圈，
    贴回画面时纸的四周会带一圈底色，看起来像贴了张拍立得。
    """
    import numpy as np

    h, w = img.shape[:2]
    border = np.concatenate([
        img[0:3, :, :].reshape(-1, 3), img[h - 3:h, :, :].reshape(-1, 3),
        img[:, 0:3, :].reshape(-1, 3), img[:, w - 3:w, :].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    diff = np.abs(img.astype("float32") - bg).sum(axis=2)
    mask = (diff > 26).astype("uint8")
    if mask.sum() < 0.05 * w * h:
        return img
    ys, xs = np.where(mask > 0)
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    if (y1 - y0) < h * 0.3 or (x1 - x0) < w * 0.3:
        return img
    py, px = int((y1 - y0) * inset), int((x1 - x0) * inset)
    return img[max(0, y0 + py):min(h, y1 - py), max(0, x0 + px):min(w, x1 - px)]


def _order_quad(quad):
    """四角按 左上 → 右上 → 右下 → 左下 排好（previz 侧车已经是这个顺序，这里兜底）。"""
    pts = [(float(p[0]), float(p[1])) for p in quad]
    if len(pts) != 4:
        raise ValueError("quad 需要 4 个点")
    cx = sum(p[0] for p in pts) / 4.0
    cy = sum(p[1] for p in pts) / 4.0
    top = sorted(pts, key=lambda p: p[1])[:2]
    bot = sorted(pts, key=lambda p: p[1])[2:]
    tl, tr = sorted(top, key=lambda p: p[0])
    bl, br = sorted(bot, key=lambda p: p[0])
    if (tl[0] - cx) * (br[0] - cx) < 0:      # 极端透视下的兜底：按上下就够用
        pass
    return [tl, tr, br, bl]


def _detect_paper_quad(base, hint):
    """在首帧里找模型自己画的那张纸，把 previz 的四边形对齐到它。

    为什么需要这一步：提示词写 "blank newsprint, no text"，Qwen 照样在纸上写字，
    而且画的纸常常比 previz 的纸块大一圈。只按 previz 四边形贴，就会出现
    "上面一层模型纸（带伪字）+ 下面一层合成纸"两层纸。先检到模型那张纸，
    再把资产纸面铺满它，两层就并成一层。
    检不到/形状太离谱就返回 None（退回 previz 四边形）。
    """
    import cv2
    import numpy as np

    H, W = base.shape[:2]
    pts = np.float32(_order_quad(hint))
    x0, y0 = max(0, int(pts[:, 0].min()) - 60), max(0, int(pts[:, 1].min()) - 60)
    x1, y1 = min(W, int(pts[:, 0].max()) + 60), min(H, int(pts[:, 1].max()) + 60)
    if x1 - x0 < 40 or y1 - y0 < 40:
        return None
    roi = base[y0:y1, x0:x1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]
    thr = max(110, int(np.percentile(v, 60)))
    mask = ((v > thr) & (s < 70)).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < 0.35 * cv2.contourArea(pts.reshape(-1, 1, 2).astype(np.int32)):
        return None
    box = None
    peri = cv2.arcLength(c, True)
    ap = cv2.approxPolyDP(c, 0.02 * peri, True)
    if len(ap) == 4:
        box = ap.reshape(4, 2).astype(np.float32)
    if box is None:
        box = cv2.boxPoints(cv2.minAreaRect(c))
    got = _order_quad((box + np.float32([x0, y0])).tolist())
    # 夹到 previz 四边形外扩 25% 的范围里：模型画的纸常比纸块大一圈，
    # 完全放开会把人的手一起圈进去（贴完像举着一块公告板）。
    hx0, hy0 = pts[:, 0].min(), pts[:, 1].min()
    hx1, hy1 = pts[:, 0].max(), pts[:, 1].max()
    mx, my = 0.25 * (hx1 - hx0), 0.25 * (hy1 - hy0)
    got = [[min(max(x, hx0 - mx), hx1 + mx), min(max(y, hy0 - my), hy1 + my)] for x, y in got]
    # 面积比合理性：夹完还不该小一半、也不该大到两倍半
    _a = lambda q: abs((q[1][0] - q[0][0]) * (q[3][1] - q[0][1]))
    r = _a(got) / max(_a(pts.tolist()), 1.0)
    if not (0.55 <= r <= 2.6):
        return None
    return got


def compose_paper_to_frame(frame_path: str | Path, paper_path: str | Path,
                           quad, *, out_path: str | Path | None = None,
                           feather: float = 2.4, shade: float = 0.94,
                           occluders=None, align: str = "auto",
                           cool: tuple[float, float, float] = (1.0, 1.0, 1.0)) -> dict:
    """把纸面透视贴到 `quad` 里。成功返回 {ok, quad, path}，失败抛异常。

    occluders：[[x0,y0,x1,y1], …] 前景遮挡矩形（previz 里杯子/手机投出来的）。
      纸是"搭在杯口"的时候，纸面必须让开这块，否则合成完那只杯子就没了。
    shade：整体压暗系数（夜景里纸不该是纯白）
    cool ：通道乘子，默认轻微偏冷，跟"夜色车厢顶灯"的色温对上
    """
    import cv2
    import numpy as np

    fp = Path(frame_path)
    base = cv2.imread(str(fp), cv2.IMREAD_COLOR)
    if base is None:
        raise RuntimeError(f"读不到首帧：{fp}")
    paper = cv2.imread(str(paper_path), cv2.IMREAD_COLOR)
    if paper is None:
        raise RuntimeError(f"读不到道具主图：{paper_path}")
    paper = _paper_crop(paper)
    ph, pw = paper.shape[:2]
    # 先试着让"模型画的那张纸"当对齐目标，退不回来才用 previz 的四边形。
    # align="previz" 可强制只用 previz（调试/对比用）。
    _hint = _order_quad(quad)
    if align == "auto":
        try:
            _det = _detect_paper_quad(base, _hint)
        except Exception:
            _det = None
        dst = np.float32(_det or _hint)
        used = "detected" if _det else "previz"
    else:
        dst = np.float32(_hint)
        used = "previz"
    # 四边形略微放大 4%：模型画的纸边缘通常比检出的紧一圈，
    # 不放大就会留一条"旧纸边"，像贴了张便利贴。
    _c = dst.mean(axis=0)
    dst = ((dst - _c) * 1.04 + _c).astype(np.float32)
    src = np.float32([[0, 0], [pw, 0], [pw, ph], [0, ph]])
    M = cv2.getPerspectiveTransform(src, dst)
    H, W = base.shape[:2]
    warped = cv2.warpPerspective(paper, M, (W, H), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_REPLICATE)
    mask = cv2.warpPerspective(np.full((ph, pw), 255, np.uint8), M, (W, H))
    if mask.max() == 0:
        raise RuntimeError("四边形落在画面外，合成取消")

    # 色调贴合：把纸面的中位色拉到"底图同一块纸"的中位色。
    # 道具主图是暖米色的棚拍纸，直接贴进夜色车厢就是一块暖黄补丁；
    # 对齐中位色之后它会自己变成这块场景里的冷灰白，只剩字形是"外来"的。
    sel = mask > 200
    ratio = np.ones(3, dtype=np.float32)
    if sel.sum() > 200:
        base_px = base[sel].astype(np.float32)
        lum = base_px.sum(axis=1)
        bright = base_px[lum > np.percentile(lum, 62)] if base_px.shape[0] > 200 else base_px
        base_med = np.median(bright, axis=0)
        paper_med = np.median(paper.reshape(-1, 3).astype(np.float32), axis=0)
        ratio = np.clip(base_med / np.maximum(paper_med, 1.0), 0.55, 1.55)
    warped = np.clip(warped.astype(np.float32) * ratio.reshape(1, 1, 3), 0, 255)

    # 光影贴合：底图同区域的模糊亮度当乘子，纸就"长"在画面光照里
    gray = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY).astype(np.float32)
    blur = cv2.GaussianBlur(gray, (0, 0), max(6.0, max(H, W) / 60.0))
    band = blur[mask > 32]
    mean = float(band.mean()) if band.size else float(gray.mean())
    gain = np.clip(blur / max(mean, 1.0), 0.82, 1.14)
    tint = np.array(cool, dtype=np.float32).reshape(1, 1, 3)
    wf = warped.astype(np.float32) * gain[..., None] * shade * tint
    wf = np.clip(wf, 0, 255)

    alpha = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), feather) / 255.0
    # 前景遮挡（杯子/手）：把这些矩形从纸面里挖掉，杯子才还压得住纸。
    # 只在"合成位置≈previz 位置"时才挖 —— 检出的纸挪了一大截的时候，
    # previz 的遮挡框已经对不上了，硬挖会在字上开一个黑洞。
    _hint_c = np.float32(_hint).mean(axis=0)
    _dst_c = dst.mean(axis=0)
    _w = float(np.float32(_hint)[2][0] - np.float32(_hint)[1][0])
    if float(np.linalg.norm(_dst_c - _hint_c)) > 0.12 * max(_w, 1.0):
        occluders = []
    for rc in (occluders or []):
        try:
            x0, y0, x1, y1 = [int(round(float(v))) for v in rc[:4]]
        except Exception:
            continue
        x0, x1 = max(0, min(W, x0)), max(0, min(W, x1))
        y0, y1 = max(0, min(H, y0)), max(0, min(H, y1))
        if x1 - x0 < 2 or y1 - y0 < 2:
            continue
        hole = np.zeros((H, W), np.float32)
        hole[y0:y1, x0:x1] = 1.0
        hole = cv2.GaussianBlur(hole, (0, 0), feather * 1.6)
        alpha = alpha * (1.0 - hole)
    a = alpha[..., None]
    out = (wf * a + base.astype(np.float32) * (1.0 - a)).astype(np.uint8)

    dst_path = Path(out_path) if out_path else fp
    cv2.imwrite(str(dst_path), out)
    return {"ok": True, "path": str(dst_path),
            "quad": [[round(float(x), 1), round(float(y), 1)] for x, y in dst],
            "paper_size": [pw, ph]}