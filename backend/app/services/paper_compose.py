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


def head_box(img, dark: int = 72) -> tuple[int, int, int, int] | None:
    """在竖版画面里找"头部"（深色头发块），返回 (x, y, w, h) 像素框。

    【#230】为什么需要它：previz 的纸面四边形是"previz 那张图里的像素"，
    而首帧经过扩散后景别会漂（previz 是道具特写机位，成片常被拉成中景），
    直接按 previz 像素铺，纸就会落到腰上、还比头大一圈。
    头发是画面里最稳的深色块（几乎每帧都在中上偏中），用它当"人头尺子"，
    把 previz 的像素按两次头高之比换算过来，纸的落点/尺寸就跟着人走了。
    浅发角色或暗场找不到块时返回 None，调用方自行回退。
    """
    import cv2
    import numpy as np

    H, W = img.shape[:2]
    x0, x1 = int(0.26 * W), int(0.74 * W)
    y0, y1 = int(0.02 * H), int(0.52 * H)
    roi = img[y0:y1, x0:x1]
    if roi.size == 0:
        return None
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
    m = ((gray < dark).astype(np.uint8)) * 255
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((11, 11), np.uint8))
    n, _lab, stats, _c = cv2.connectedComponentsWithStats(m, 8)
    best = None
    for i in range(1, n):
        _x, _y, w, h, area = stats[i]
        if area < 0.008 * roi.shape[0] * roi.shape[1]:
            continue
        if h < 0.10 * roi.shape[0] or w < 0.18 * roi.shape[1]:
            continue
        # 头发的长宽比在 0.9~1.9 之间；太扁的是座椅/窗框
        if not (0.7 <= h / max(w, 1) <= 2.2):
            continue
        if best is None or area > best[4]:
            best = (_x, _y, w, h, area)
    if best is None:
        return None
    return int(x0 + best[0]), int(y0 + best[1]), int(best[2]), int(best[3])


def blank_prop(previz_path: str | Path, quad, out_path: str | Path,
               grow: float = 1.12) -> str:
    """把 previz 里的道具体块糊掉，做一张"画面里没有道具"的 init。

    【#230】previz 的纸体块是一块又白又平的板，img2img 会照着它画出一张大纸，
    于是"模型自己画的纸 + 合成纸"叠成两层。先把它 inpaint 掉再当 init，
    模型就没有可描的板子，只会画空手，纸完全交给合成。
    """
    import cv2
    import numpy as np

    img = cv2.imread(str(previz_path), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"读不到 previz：{previz_path}")
    H, W = img.shape[:2]
    q = np.float32(_order_quad(quad))
    c = q.mean(axis=0)
    q = (q - c) * float(grow) + c
    m = np.zeros((H, W), np.uint8)
    cv2.fillPoly(m, [np.int32(q)], 255)
    m = cv2.dilate(m, np.ones((15, 15), np.uint8))
    fixed = cv2.inpaint(img, m, 8, cv2.INPAINT_TELEA)
    cv2.imwrite(str(out_path), fixed)
    return str(out_path)


def hand_edges(img, head: tuple[int, int, int, int] | None = None, ret_mask: bool = False):
    """找画面左右两只手（肤色块）的中心，返回 None 或 dict(xl, xr, y, h, mask)。

    【#232】模型画"举纸"时两只手的间距总是比 previz 的纸宽，合成纸贴在中间，
    就变成"手在纸两侧虚空捏着"。这里按肤色找到两只手，把纸的左右沿挪到手心，
    手就真的压住纸边了。纸宽改动限制在标称宽度的 ±22% 内，避免为了够手把纸拉成横幅。
    """
    import cv2
    import numpy as np

    H, W = img.shape[:2]
    y0 = 0.30 * H
    if head:
        y0 = max(y0, head[1] + head[3] * 0.85)     # 别把脸算成手
    roi = img[int(y0):H, :]
    if roi.size == 0:
        return None
    ycrcb = cv2.cvtColor(roi, cv2.COLOR_BGR2YCrCb)
    m = cv2.inRange(ycrcb, np.array([70, 133, 82], np.uint8),
                    np.array([255, 178, 132], np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, lab, stats, cent = cv2.connectedComponentsWithStats(m, 8)
    left, right = [], []
    _min = 0.004 * roi.shape[0] * roi.shape[1]
    for i in range(1, n):
        x, _y, w, h, area = stats[i]
        if area < _min:
            continue
        cx = float(cent[i][0])
        (left if cx < W * 0.5 else right).append(
            (area, cx, float(cent[i][1]) + y0, int(h), int(i)))
    if not left or not right:
        return None
    lb, rb = max(left), max(right)
    full = np.zeros((H, W), np.uint8)
    if ret_mask:
        full[int(y0):H, :] = ((lab == lb[4]) | (lab == rb[4])).astype(np.uint8) * 255
    return {"xl": lb[1], "xr": rb[1], "y": (lb[2] + rb[2]) / 2.0,
            "h": max(lb[3], rb[3]), "mask": full}


def compose_paper_to_frame(frame_path: str | Path, paper_path: str | Path,
                           quad, *, out_path: str | Path | None = None,
                           feather: float = 2.4, shade: float = 0.94,
                           occluders=None, align: str = "auto", scale: float = 1.0,
                           max_of_frame: float = 0.34, fit_of_frame: float = 0.30,
                           previz_path: str | Path | None = None,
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
    H, W = base.shape[:2]
    # 位置与尺寸都只认 previz 的四边形（#230）：它是按"纸 0.21×0.30 米 + 真实焦距"
    # 投出来的，又因为首帧现在用 previz 当 init，构图漂移只有 10% 量级。
    # 之前试过"用画面里那张纸定位置"，但检出在浅灰外套的镜里极不稳（把手臂、衣摆一起
    # 圈进来，误差比漂移还大），不如直接把 previz 当基准 + 一圈固定宽度的擦除环。
    _hint = _order_quad(quad)
    dst = np.float32(_hint)
    _c = dst.mean(axis=0)
    # 先按"人头尺子"把 previz 像素换算到这张成片（#230）：
    # previz 是道具特写机位，成片常被拉成中景，两边像素/米不是一个比例。
    # 用两次头发块的高度比当换算系数，再把 previz 纸的落点平移到成片的头位置。
    # 找不到头发块（浅发/暗场）就原样按 previz 铺，至少尺寸/长宽比是对的。
    used_head = False
    if previz_path and Path(str(previz_path)).is_file():
        try:
            _pv = cv2.imread(str(previz_path), cv2.IMREAD_COLOR)
            _hb = head_box(base) if _pv is not None else None
            _hp = head_box(_pv) if _pv is not None else None
            if _hb and _hp and _hp[3] > 8:
                _r = float(_hb[3]) / float(_hp[3])
                _fc = np.float32([_hb[0] + _hb[2] / 2.0, _hb[1] + _hb[3] / 2.0])
                _pc = np.float32([_hp[0] + _hp[2] / 2.0, _hp[1] + _hp[3] / 2.0])
                dst = ((dst - _pc) * _r + _fc).astype(np.float32)
                _c = dst.mean(axis=0)
                head_scale = _r
                used_head = True
        except Exception as _e:
            print(f"[paper-compose] 头尺换算失败，按 previz 原样铺：{_e}", flush=True)
    # 硬上限：纸高不超过画幅的 `max_of_frame`（0.34 ≈ 胸上景里一张 A4）。
    _h0 = float(abs(dst[3][1] - dst[0][1]))
    _k = min(float(scale), (float(max_of_frame) * H / max(_h0, 1.0)))
    dst = ((dst - _c) * _k + _c).astype(np.float32)
    used = "head" if used_head else "previz"

    # 【#230】纸太小就说明"特写"没拍成特写：成片景别被拉宽了，纸只占 0.17 画幅，
    # 一眼像贴纸、三行字也糊成灰。按"纸要占 fit_of_frame"把画面裁紧到道具特写，
    # 再把四边形换到裁剪后的坐标 —— 纸因此是从道具主图**按最终尺寸**渲的（字更实），
    # 人也跟着变大，"一只手拿得住的 A4 + 看得清的字"两件事同时成立。
    _ph_px = float(abs(dst[3][1] - dst[0][1]))
    _want = float(fit_of_frame) * H
    if _ph_px > 4 and _ph_px < 0.92 * _want:
        _f = _ph_px / _want                        # 裁掉的边长比例
        _hc = max(64, int(round(H * _f)))
        _wc = max(64, int(round(W * _f)))
        _cx, _cy = float(dst[:, 0].mean()), float(dst[:, 1].mean())
        _top = _cy - _hc / 2.0
        if used_head and _hb:                      # 顶边至少留出头发 + 一点额头
            _top = min(_top, _hb[1] - 0.05 * H)
        _top = max(0.0, min(H - _hc, _top))
        _left = max(0.0, min(W - _wc, _cx - _wc / 2.0))
        crop = base[int(_top):int(_top) + _hc, int(_left):int(_left) + _wc]
        if crop.size:
            base = cv2.resize(crop, (W, H), interpolation=cv2.INTER_LANCZOS4)
            dst = ((dst - np.float32([_left, _top])) * (H / float(_hc))).astype(np.float32)
            _c = dst.mean(axis=0)
            used += "+crop"

    # 【#232】把纸的左右沿挪到两只手上（手才算"捏住纸边"）。
    # 只在两只手都找到、且需要的宽度在家常范围内时才动，宽高比仍然守住道具主图。
    _hs = None
    try:
        _hs = hand_edges(base, _hb if used_head else None, ret_mask=True)
        if _hs:
            _xl, _xr = float(_hs["xl"]), float(_hs["xr"])
            _span = _xr - _xl
            _w0 = float(abs(dst[1][0] - dst[0][0]))
            if _span > 0.25 * W and 0.78 * _w0 <= _span <= 1.22 * _w0:
                _xc = (_xl + _xr) / 2.0
                # 只横向缩放：纵向尺寸保住"一只手拿得住"的物理比例
                dst = np.float32([
                    [_xc - _span / 2.0, dst[0][1]],
                    [_xc + _span / 2.0, dst[1][1]],
                    [_xc + _span / 2.0, dst[2][1]],
                    [_xc - _span / 2.0, dst[3][1]]])
                _c = dst.mean(axis=0)
                used += "+hands"
    except Exception as _e:
        print(f"[paper-compose] 找手失败，按 previz 落点：{_e}", flush=True)

    src = np.float32([[0, 0], [pw, 0], [pw, ph], [0, ph]])
    M = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(paper, M, (W, H), flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_REPLICATE)
    mask = cv2.warpPerspective(np.full((ph, pw), 255, np.uint8), M, (W, H))
    if mask.max() == 0:
        raise RuntimeError("四边形落在画面外，合成取消")

    work = base
    # 擦掉"previz 纸位附近、但合成纸盖不住"的那一圈。
    # 为什么擦一圈而不是擦整块：模型画的纸常常比 previz 纸宽/高一点（还带它自己写的字），
    # 只贴合成纸会在四周露出那条旧纸边；而整块擦又会让 inpaint 在大面积上拉出白雾。
    # 半径 1.22 倍外加 10px，够吃掉 10% 量级的漂移，露在外面的部分也会被纸和阴影压住。
    keep = cv2.erode(mask, np.ones((7, 7), np.uint8))
    ring = np.zeros((H, W), np.uint8)
    # 环宽只留"构图漂移"的余量：首帧改用 prop_blank 让模型画空手后，画面里
    # 根本不该再有自己的纸，这一圈只是擦掉手/袖口边缘被纸沿压住的地方。
    _r = np.float32((dst - _c) * 1.16 + _c)
    cv2.fillPoly(ring, [np.int32(_r)], 255)
    ring = cv2.dilate(ring, np.ones((9, 9), np.uint8))
    m = cv2.bitwise_and(ring, cv2.bitwise_not(keep))
    # 【#232】注意：模型偶尔会在两手之间画"一条细窄的纸带"（00025 那条带字窄边）。
    # 试过在合成时按"亮低饱和"或"两手之间横带"去擦，前者选不出（纸带 V≈130 与外套同亮度），
    # 后者会把纸两侧的座椅/车窗糊成一片 —— 都不如从提示词侧堵（见 shot_service 的纸条负面词）。
    for rc in (occluders or []):
        try:
            kx0, ky0, kx1, ky1 = [int(round(float(v))) for v in rc[:4]]
        except Exception:
            continue
        m[max(0, ky0):max(0, ky1), max(0, kx0):max(0, kx1)] = 0
    if m.max() > 0:
        _inp = cv2.inpaint(base, m, 6, cv2.INPAINT_TELEA)
        _rm = cv2.GaussianBlur(m.astype(np.float32), (0, 0), 3)[..., None] / 255.0
        work = np.clip(base * (1 - _rm) + _inp * _rm, 0, 255).astype(np.uint8)

    # 色调贴合：把纸面的中位色拉到"画面里那块纸"的中位色（擦之前先采样）。
    # 道具主图是暖米色的棚拍纸，直接贴进夜色车厢就是一块暖黄补丁。
    H2, W2 = H, W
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