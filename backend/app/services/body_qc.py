r"""人体占画幅量测（#352，量测 + 重投闭环的第一步）。

为什么要有这个模块
------------------
#351 连续四轮都栽在同一件事上：**"人在画幅里占多大"没有任何量测**。
生成侧只能靠提示词写"约三分之一"，而实测同一套提示词反复重出，人占画高在
36%~50% 之间抖（50 / 36 / 44 三版）——提示词这条杠杆在 36% 饱和。
QC 侧的 `size` 判据只能拿 `q7`（VL 目测 head_h/body_h），而 q7 在 P21 上长期
返回 -1（"模型瞎估"），于是 `size` 记 unknown、永远拦不住"人比收银台还高"。

这个模块用**COCO 人体姿态**的 ONNX 模型量出一个真实像素占比，
让"人占画高超过阈值"变成可判死、可触发重投的硬判据。

模型与许可
----------
`yolov8n-pose.onnx`（Ultralytics YOLOv8n-Pose，COCO 17 关键点），ONNX 导出版本取自
镜像 `hf-mirror.com/Xenova/yolov8n-pose`（用户约束：模型一律走 hf-mirror，禁 huggingface 直连）。
权重**不入 git**（Ultralytics 导出默认 AGPL-3.0），放 `D:\WFMJ\tools\body_pose\`，
与 `hand_yolo11n_pose.onnx` 同一策略：本机下载可用，随程序分发必须换自训权重。

    IN  images   [1, 3, 640, 640] float32 RGB / 255
    OUT output0  [1, 56, 8400]    每列 = (cx, cy, w, h, score, kx0..kv16)

解码（letterbox / 阈值 / NMS / 反变换）全部手写，只用 numpy + cv2 + onnxruntime，
不 import ultralytics 与 torch（后端 venv 里没有 torch）。
"""
from __future__ import annotations

import os
from pathlib import Path

IMGSZ = 640
PAD_VALUE = 114
KPT_N = 17
_COL = 5 + KPT_N * 3          # 56

_MODEL_DIRS = [os.environ.get("BODY_POSE_DIR") or "",
               r"D:\WFMJ\tools\body_pose",
               str(Path(__file__).resolve().parents[2] / "data" / "models" / "body")]
_MODEL_NAME = "yolov8n-pose.onnx"

_sessions: dict[str, object] = {}


def _find(name: str = _MODEL_NAME) -> str:
    for d in _MODEL_DIRS:
        if d:
            p = Path(d) / name
            if p.exists() and p.stat().st_size > 1024 * 1024:
                return str(p)
    return ""


def available() -> tuple[bool, str]:
    if not _find():
        return False, "人体姿态权重缺失（tools/body_pose/yolov8n-pose.onnx）"
    return True, ""


def _load(model_path: str):
    sess = _sessions.get(model_path)
    if sess is not None:
        return sess
    import onnxruntime as ort

    opt = ort.SessionOptions()
    opt.log_severity_level = 3
    opt.intra_op_num_threads = 2          # 判据跑在任务线程里，别抢 GPU 前端/其它线程的核
    sess = ort.InferenceSession(model_path, sess_options=opt,
                                providers=["CPUExecutionProvider"])
    _sessions[model_path] = sess
    return sess


def _letterbox(image):
    import cv2
    import numpy as np

    h, w = image.shape[:2]
    scale = min(IMGSZ / w, IMGSZ / h)
    nw, nh = int(round(w * scale)), int(round(h * scale))
    resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((IMGSZ, IMGSZ, 3), PAD_VALUE, dtype=np.uint8)
    px, py = (IMGSZ - nw) // 2, (IMGSZ - nh) // 2
    canvas[py:py + nh, px:px + nw] = resized
    rgb = canvas[:, :, ::-1].astype(np.float32) / 255.0
    blob = np.transpose(rgb, (2, 0, 1))[np.newaxis]
    return blob, float(scale), float(px), float(py)


def _nms(boxes, scores, iou_thr: float) -> list[int]:
    import numpy as np

    order = np.argsort(-scores)
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        ix1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        iy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        ix2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        iy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(0.0, ix2 - ix1) * np.maximum(0.0, iy2 - iy1)
        a_i = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        a_r = (boxes[rest, 2] - boxes[rest, 0]) * (boxes[rest, 3] - boxes[rest, 1])
        iou = inter / np.maximum(a_i + a_r - inter, 1e-9)
        order = rest[iou <= iou_thr]
    return keep


def detect(image, conf: float = 0.30, iou_thr: float = 0.5) -> list[dict]:
    """检出画面里的人。返回 [{"score", "box":[x1,y1,x2,y2] 原图像素, "kpts":(17,3)}]，按分数降序。"""
    import numpy as np

    path = _find()
    if not path or image is None or getattr(image, "ndim", 0) != 3:
        return []
    sess = _load(path)
    blob, scale, px, py = _letterbox(image)
    out = sess.run(None, {sess.get_inputs()[0].name: blob})[0]
    pred = np.asarray(out)
    pred = pred[0] if pred.ndim == 3 else pred
    if pred.shape[0] != _COL:
        pred = pred.T
    scores = pred[4]
    keep = scores >= conf
    if not keep.any():
        return []
    pred, scores = pred[:, keep], scores[keep]
    cx, cy, bw, bh = pred[0], pred[1], pred[2], pred[3]
    boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)
    idx = _nms(boxes, scores, iou_thr)

    h, w = image.shape[:2]
    res = []
    for i in idx:
        b = boxes[i]
        box = [float(np.clip((b[0] - px) / scale, 0, w - 1)),
               float(np.clip((b[1] - py) / scale, 0, h - 1)),
               float(np.clip((b[2] - px) / scale, 0, w - 1)),
               float(np.clip((b[3] - py) / scale, 0, h - 1))]
        if box[2] - box[0] < 8 or box[3] - box[1] < 8:
            continue
        kp = pred[5:5 + KPT_N * 3, i].reshape(KPT_N, 3).astype(np.float32)
        kp[:, 0] = (kp[:, 0] - px) / scale
        kp[:, 1] = (kp[:, 1] - py) / scale
        res.append({"score": float(scores[i]), "box": box, "kpts": kp})
    res.sort(key=lambda r: -r["score"])
    return res


def measure(path: str | Path) -> dict:
    """量一张图里"人占画高"。拿不到证据时 `ok=False`，调用方应当退回 unknown 而不是判死。

    Returns:
        {"ok": bool, "occ": float(占画高 0~1), "conf": float, "box": [...],
         "top": 头顶像素 y, "bottom": 脚底像素 y, "reason": "..."}
    """
    import cv2

    ok, why = available()
    if not ok:
        return {"ok": False, "occ": -1.0, "reason": why}
    img = cv2.imread(str(path))
    if img is None:
        return {"ok": False, "occ": -1.0, "reason": "读不到图"}
    dets = detect(img)
    if not dets:
        return {"ok": False, "occ": -1.0, "reason": "姿态模型没检出人体"}
    h = img.shape[0]
    d = dets[0]
    x1, y1, x2, y2 = d["box"]
    # 关键点里可见的头/脚能把框收紧一档（框有时把地面反光、雨伞一起圈进来）
    kp = d["kpts"]
    vis = kp[:, 2] >= 0.35
    if vis.any():
        ys = kp[vis, 1]
        y1 = min(y1, float(ys.min()))
        y2 = max(y2, float(ys.max()))
    occ = max(0.0, min(1.0, (y2 - y1) / float(h)))
    return {"ok": True, "occ": round(occ, 4), "conf": round(d["score"], 3),
            "box": [round(v, 1) for v in (x1, y1, x2, y2)],
            "top": round(float(y1), 1), "bottom": round(float(y2), 1),
            "count": len(dets), "reason": ""}


def draw(path: str | Path, out: str | Path) -> dict:
    """把量测框画出来，供人工核对判据是否可信。"""
    import cv2

    img = cv2.imread(str(path))
    m = measure(path)
    if img is not None and m.get("ok"):
        x1, y1, x2, y2 = [int(v) for v in m["box"]]
        cv2.rectangle(img, (x1, y1), (x2, y2), (0, 0, 255), 2)
        cv2.line(img, (0, int(m["top"])), (img.shape[1], int(m["top"])), (0, 255, 0), 1)
        cv2.line(img, (0, int(m["bottom"])), (img.shape[1], int(m["bottom"])), (0, 255, 0), 1)
        cv2.putText(img, f"occ={m['occ']:.0%} conf={m['conf']}", (12, 34),
                    cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
        cv2.imwrite(str(out), img)
    return m