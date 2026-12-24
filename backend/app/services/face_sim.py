"""#381 人脸身份相似度（本机 CPU 跑，不占显存）。

锚点库的硬伤是"同一角色的 8 张必须同一个人"。纯肉眼验收不可行：
24 张图逐个看一遍，漏掉一张（实测「柔和」那张换成了短发灰衬衫的另一个人），
整组就得重来。这里用 InsightFace buffalo_l 的两个 onnx 做量化判据：

- `det_10g.onnx`   SCRFD 人脸检测 + 5 关键点（stride 8/16/32，2 anchors）
- `w600k_r50.onnx` ArcFace ResNet50，112×112 BGR，输出 512 维、L2 归一化后取余弦

不装 insightface 包（要编译 wheel、Py3.13 没现成的），直接 onnxruntime + OpenCV
自己做检测解码与相似变换对齐——就是 insightface 里 `norm_crop` 的那一套。

模型路径 `backend/models/face/`，来源 hf-mirror.com/deepghs/insightface。
"""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

MODEL_DIR = Path(__file__).resolve().parents[2] / "models" / "face"
_DET_PATH = MODEL_DIR / "det_10g.onnx"
_REC_PATH = MODEL_DIR / "w600k_r50.onnx"

# ArcFace 的标准 5 点（112×112），左眼/右眼/鼻尖/左嘴角/右嘴角
_ARCFACE_5PT = np.array([
    [38.2946, 51.6963],
    [73.5318, 51.5014],
    [56.0252, 71.7366],
    [41.5493, 92.3655],
    [70.7299, 92.2041],
], dtype=np.float32)

_det_sess = None
_rec_sess = None
_det_failed = False


def available() -> bool:
    return _DET_PATH.exists() and _REC_PATH.exists()


def _sessions():
    global _det_sess, _rec_sess
    if _det_sess is None:
        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 2
        _det_sess = ort.InferenceSession(str(_DET_PATH), so, providers=["CPUExecutionProvider"])
    if _rec_sess is None:
        so = ort.SessionOptions()
        so.log_severity_level = 3
        so.intra_op_num_threads = 2
        _rec_sess = ort.InferenceSession(str(_REC_PATH), so, providers=["CPUExecutionProvider"])
    return _det_sess, _rec_sess


def _distance2bbox(points, distance):
    x1 = points[:, 0] - distance[:, 0]
    y1 = points[:, 1] - distance[:, 1]
    x2 = points[:, 0] + distance[:, 2]
    y2 = points[:, 1] + distance[:, 3]
    return np.stack([x1, y1, x2, y2], axis=-1)


def _distance2kps(points, distance):
    out = []
    for i in range(0, distance.shape[1], 2):
        out.append(points[:, 0] + distance[:, i])
        out.append(points[:, 1] + distance[:, i + 1])
    return np.stack(out, axis=-1)


def _nms(dets, thresh=0.4):
    x1, y1, x2, y2, sc = dets[:, 0], dets[:, 1], dets[:, 2], dets[:, 3], dets[:, 4]
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = sc.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        inter = w * h
        iou = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[1:][iou <= thresh]
    return keep


def detect(img: np.ndarray, input_size: int = 640, conf: float = 0.5):
    """返回 [(bbox(4), kps(5,2), score)]，按面积从大到小。"""
    det, _ = _sessions()
    h, w = img.shape[:2]
    scale = min(input_size / w, input_size / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(img, (nw, nh))
    canvas = np.zeros((input_size, input_size, 3), dtype=np.uint8)  # 补 0 而不是灰边
    canvas[:nh, :nw] = resized
    blob = (canvas.astype(np.float32) - 127.5) / 128.0
    blob = blob.transpose(2, 0, 1)[None]

    out_names = [o.name for o in det.get_outputs()]
    scores_all, bbox_all, kps_all = [], [], []
    outs = det.run(None, {det.get_inputs()[0].name: blob})
    for idx, stride in enumerate((8, 16, 32)):
        sc = outs[idx]
        bb = outs[idx + 3]
        kp = outs[idx + 6]
        fh = input_size // stride
        fw = input_size // stride
        na = sc.shape[0] // (fh * fw)
        centers = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32)
        centers = (centers * stride).reshape(-1, 2)
        centers = np.repeat(centers, na, axis=0)
        sc = sc.reshape(-1)
        bb = bb.reshape(-1, 4) * stride
        kp = kp.reshape(-1, 10) * stride
        keep = sc >= conf
        if not keep.any():
            continue
        scores_all.append(sc[keep])
        bbox_all.append(_distance2bbox(centers, bb)[keep])
        kps_all.append(_distance2kps(centers, kp)[keep].reshape(-1, 5, 2))
    if not scores_all:
        return []
    boxes = np.vstack(bbox_all) / scale
    kpss = np.vstack(kps_all) / scale
    scores = np.concatenate(scores_all)
    dets = np.hstack([boxes, scores[:, None]])
    keep = _nms(dets)
    res = [(boxes[i], kpss[i], float(scores[i])) for i in keep]
    res.sort(key=lambda t: (t[0][2] - t[0][0]) * (t[0][3] - t[0][1]), reverse=True)
    return res


def _align(img: np.ndarray, kps: np.ndarray, size: int = 112) -> np.ndarray:
    dst = _ARCFACE_5PT * (size / 112.0)
    M, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), dst, method=cv2.LMEDS)
    if M is None:
        M = cv2.getAffineTransform(kps[:3].astype(np.float32), dst[:3].astype(np.float32))
    return cv2.warpAffine(img, M, (size, size), borderValue=0.0)


def face_vec(path) -> np.ndarray | None:
    """取图中最大的人脸 → 512 维单位向量；没检测到脸返回 None。"""
    global _det_failed
    if _det_failed or not available():
        return None
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        return None
    try:
        faces = detect(img)
    except Exception:
        _det_failed = True
        return None
    if not faces:
        return None
    _, kps, _ = faces[0]
    crop = _align(img, kps)
    _, rec = _sessions()
    blob = ((crop.astype(np.float32) - 127.5) / 127.5).transpose(2, 0, 1)[None]
    v = rec.run(None, {rec.get_inputs()[0].name: blob})[0][0]
    n = np.linalg.norm(v)
    return (v / n) if n else None


def sim(path_a, path_b) -> float | None:
    va, vb = face_vec(path_a), face_vec(path_b)
    if va is None or vb is None:
        return None
    return float(np.dot(va, vb))


def face_crop_box(path, pad: float = 0.35):
    """人脸框外扩一圈（用于 face_lock 取脸做 img2img init）。"""
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        return None
    faces = detect(img)
    if not faces:
        return None
    x1, y1, x2, y2 = faces[0][0]
    w, h = x2 - x1, y2 - y1
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    side_w, side_h = w * (1 + pad * 2), h * (1 + pad * 2)
    X1 = max(0, int(cx - side_w / 2))
    Y1 = max(0, int(cy - side_h / 2))
    X2 = min(img.shape[1], int(cx + side_w / 2))
    Y2 = min(img.shape[0], int(cy + side_h / 2))
    return X1, Y1, X2, Y2