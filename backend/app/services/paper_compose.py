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


def _detect_paper(base, hint):
    """在首帧里找模型自己画的那张纸：返回 (四边形, 全画面蒙版) 或 (None, None)。

    用途只有两个——**擦掉**模型画的那张纸（带伪字、尺寸还常偏大），以及
    采样它的色调。位置和大小仍以 previz 的四边形为准：那是按"纸 0.30×0.42 米
    + 真实机位焦距"投出来的，用它纸和人的比例才对得上。
    """
    import cv2
    import numpy as np

    H, W = base.shape[:2]
    pts = np.float32(_order_quad(hint))
    x0, y0 = max(0, int(pts[:, 0].min()) - 60), max(0, int(pts[:, 1].min()) - 60)
    x1, y1 = min(W, int(pts[:, 0].max()) + 60), min(H, int(pts[:, 1].max()) + 60)
    if x1 - x0 < 40 or y1 - y0 < 40:
        return None, None
    roi = base[y0:y1, x0:x1]
    hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]
    thr = max(110, int(np.percentile(v, 60)))
    m = ((v > thr) & (s < 70)).astype(np.uint8) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cnts:
        return None, None
    c = max(cnts, key=cv2.contourArea)
    if cv2.contourArea(c) < 0.20 * cv2.contourArea(pts.reshape(-1, 1, 2).astype(np.int32)):
        return None, None
    full = np.zeros((H, W), np.uint8)
    # 填凸包而不是原轮廓：模型的纸边缘常带一圈暖色毛边（阈值抓不住），
    # 只按阈值填会留下一圈"旧纸毛边"，贴完像有两层纸。
    cv2.fillPoly(full, [cv2.convexHull(c)], 255, offset=(x0, y0))
    # 但阈值也会吃到外套高光、车窗亮面，把擦除区撑到 1.7 倍宽。
    # 所以只认 previz 四边形外扩 30% 之内的部分——模型画的纸再离谱也在这一圈里。
    _c = pts.mean(axis=0)
    lim = ((pts - _c) * 1.30 + _c).astype(np.int32)
    allow = np.zeros((H, W), np.uint8)
    cv2.fillPoly(allow, [lim.reshape(-1, 1, 2)], 255)
    full = cv2.bitwise_and(full, allow)
    peri = cv2.arcLength(c, True)
    ap = cv2.approxPolyDP(c, 0.02 * peri, True)
    box = (ap.reshape(4, 2).astype(np.float32) if len(ap) == 4
           else cv2.boxPoints(cv2.minAreaRect(c)))
    got = _order_quad((box + np.float32([x0, y0])).tolist())
    # 再把四边形本身填进去：阈值分割会漏掉纸最上沿的细边（那边正好是浅色描边），
    # 漏掉就会在合成纸上方留一行模型写的字（"2014." 那一条）。
    cv2.fillPoly(full, [np.int32(got)], 255)
    full = cv2.bitwise_and(full, allow)
    return got, full


def _detect_paper_quad(base, hint):
    """兼容老调用方：只要四边形。"""
    return _detect_paper(base, hint)[0]


def compose_paper_to_frame(frame_path: str | Path, paper_path: str | Path,
                           quad, *, out_path: str | Path | None = None,
                           feather: float = 2.4, shade: float = 0.94,
                           occluders=None, align: str = "auto", scale: float = 1.0,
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
    # 尺寸口径：**用 previz 的物理比例做尺子，用画面里那张纸做落点**。
    # previz 的四边形是按"纸 0.30×0.42 米 + 真实焦距"投出来的，比例可信，
    # 但它的景别和扩散出来的首帧并不完全一样（首帧更宽、纸在胸口偏上），
    # 直接按 previz 像素铺，纸会跑到腰上、还比手大一圈。
    # 所以：先找模型画的那张纸拿到位置和实际高度，把高度夹在 previz 高度的
    # 0.80–1.15 倍之间（防模型画歪/画大），宽度按道具主图自身的长宽比。
    _hint = _order_quad(quad)
    dst = np.float32(_hint)
    _c = dst.mean(axis=0)
    dst = ((dst - _c) * float(scale) + _c).astype(np.float32)

    H, W = base.shape[:2]
    det_mask = None
    _det = None
    if align == "auto":
        try:
            _det, det_mask = _detect_paper(base, _hint)
        except Exception:
            det_mask = None
    if _det is not None:
        dq = np.float32(_det)
        h_det = float(abs(dq[3][1] - dq[0][1]))
        h_hint = float(abs(dst[3][1] - dst[0][1]))
        # 默认就用画面里那张纸的高度（它和画里的手、头是同一套透视，最不容易穿帮），
        # 只有离谱到 previz 高度的 0.62 倍以下 / 1.15 倍以上才拉回来。
        ht = min(max(h_det, 0.62 * h_hint), 1.15 * h_hint)
        # 检出轮廓比纸面本身大一圈（纸边的投影、描边也算进去了），
        # 收 5% 回来，纸才不会把两只手吃掉。
        ht *= 0.95
        wt = ht * (pw / float(ph))
        cc = dq.mean(axis=0)
        x0c, x1c = cc[0] - wt / 2.0, cc[0] + wt / 2.0
        y0c, y1c = cc[1] - ht / 2.0, cc[1] + ht / 2.0
        dst = np.float32([[x0c, y0c], [x1c, y0c], [x1c, y1c], [x0c, y1c]])
        used = "det+previz-scale"
    else:
        used = "previz"

    src = np.float32([[0, 0], [pw, 0], [pw, ph], [0, ph]])
    M = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(paper, M, (W, H), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_REPLICATE)
    mask = cv2.warpPerspective(np.full((ph, pw), 255, np.uint8), M, (W, H))
    if mask.max() == 0:
        raise RuntimeError("四边形落在画面外，合成取消")

    work = base
    if det_mask is not None:
        # 擦纸：只擦"模型画的纸比 previz 多出来的那一圈"。
        # 纸盖住的地方不用补——底下会被纸面完全盖住，补了反而浪费。
        # 留着整块去 inpaint，几十像素宽的大洞只会拉出一片白雾。
        # 保留区要**收进纸面里侧**：模型纸的边缘常常比 previz 纸宽出一圈，
        # 若按纸边外扩保留，那条边就留在合成纸外面，看起来像隔了块灰玻璃。
        keep = cv2.erode(mask, np.ones((7, 7), np.uint8))
        # 再加一圈"紧贴合成纸的擦除环"：不管检出准不准，纸沿外侧 14px 一律清掉，
        # 否则模型写在纸边的那行字会从合成纸边上露出来。
        halo = np.zeros((H, W), np.uint8)
        cv2.fillPoly(halo, [np.int32(dst)], 255)
        halo = cv2.dilate(halo, np.ones((14, 14), np.uint8))
        m = cv2.bitwise_and(cv2.bitwise_or(cv2.dilate(det_mask, np.ones((9, 9), np.uint8)), halo),
                            cv2.bitwise_not(keep))
        for rc in (occluders or []):
            try:
                kx0, ky0, kx1, ky1 = [int(round(float(v))) for v in rc[:4]]
            except Exception:
                continue
            m[max(0, ky0):max(0, ky1), max(0, kx0):max(0, kx1)] = 0
        if m.max() > 0:
            _inp = cv2.inpaint(base, m, 6, cv2.INPAINT_TELEA)
            _rm = cv2.GaussianBlur(cv2.dilate(m, np.ones((7, 7), np.uint8)).astype(np.float32),
                                   (0, 0), 3)[..., None] / 255.0
            work = np.clip(base * (1 - _rm) + _inp * _rm, 0, 255).astype(np.uint8)

    # 色调贴合：把纸面的中位色拉到"画面里那张纸"的中位色（擦之前先采样）。
    # 道具主图是暖米色的棚拍纸，直接贴进夜色车厢就是一块暖黄补丁。
    tone_src = base if det_mask is None else base
    sel = (det_mask > 200) if det_mask is not None else (mask > 200)
    ratio = np.ones(3, dtype=np.float32)
    if sel.sum() > 200:
        base_px = tone_src[sel].astype(np.float32)
        lum = base_px.sum(axis=1)
        bright = base_px[lum > np.percentile(lum, 62)] if base_px.shape[0] > 200 else base_px
        base_med = np.median(bright, axis=0)
        paper_med = np.median(paper.reshape(-1, 3).astype(np.float32), axis=0)
        ratio = np.clip(base_med / np.maximum(paper_med, 1.0), 0.55, 1.55)
    warped = np.clip(warped.astype(np.float32) * ratio.reshape(1, 1, 3), 0, 255)

    # 光影贴合：底图同区域的模糊亮度当乘子，纸就"长"在画面光照里
    gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY).astype(np.float32)
    blur = cv2.GaussianBlur(gray, (0, 0), max(6.0, max(H, W) / 60.0))
    band = blur[mask > 32]
    mean = float(band.mean()) if band.size else float(gray.mean())
    gain = np.clip(blur / max(mean, 1.0), 0.82, 1.14)
    tint = np.array(cool, dtype=np.float32).reshape(1, 1, 3)
    wf = warped.astype(np.float32) * gain[..., None] * shade * tint
    wf = np.clip(wf, 0, 255)

    alpha = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), feather) / 255.0
    # 前景遮挡（杯子/手）：把这些矩形从纸面里挖掉，杯子才还压得住纸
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
    out = wf * a + work.astype(np.float32) * (1.0 - a)
    # 纸边的软阴影：真纸被手举着会在身后/边缘压出一圈暗，
    # 顺带把擦除区的过渡压实。
    _sh = cv2.GaussianBlur(mask.astype(np.float32), (0, 0), max(6.0, feather * 4)) / 255.0
    out = out * (1.0 - 0.20 * _sh[..., None] * (1.0 - a))
    out = np.clip(out, 0, 255).astype(np.uint8)

    dst_path = Path(out_path) if out_path else fp
    cv2.imwrite(str(dst_path), out)
    return {"ok": True, "path": str(dst_path), "align": used,
            "quad": [[round(float(x), 1), round(float(y), 1)] for x, y in dst],
            "height_px": round(float(dst[3][1] - dst[0][1]), 1),
            "paper_size": [pw, ph]}