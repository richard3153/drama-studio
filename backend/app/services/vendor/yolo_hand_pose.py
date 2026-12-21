"""YOLO11n-Pose 手部检测的纯 ONNX Runtime 前向 + 解码（#344）。

来源
----
模型来自 `ngc23333/handkeypointsyolov11`（仓库 README 标 MIT，训练集是 300 张
**手部 X 光片**的 labelme 标注，1 类 `hand`，`kpt_shape=[21,3]`）。随仓库附带的
`checkpoint/test2/weights/best.onnx` 是 Ultralytics 8.4.226 导出的静态图：

    IN  images   [1, 3, 640, 640] float32  RGB / 255
    OUT output0  [1, 68, 8400]    float32  每列 = (cx, cy, w, h, cls, kx0, ky0, kv0, ... kx20, ky20, kv20)

**本文件不 import ultralytics / torch**：解码（letterbox、置信度阈值、NMS、坐标反变换）
全部在这 200 行里手写，只用 numpy + cv2 + onnxruntime，跟后端已有依赖完全重合。

21 点语义未知，所以只当检测器用
-----------------------------
作者在 README 里写明"项目仅提供 0–20 的编号，未提供解剖名称对照表"，`flip_idx`
也只是按原编号排列。把未标定的 21 点当"腕/掌指/指尖"用会算错指骨比，因此本模块
对外只暴露**手在哪、多大、多可信**（`box` / `score`），21 点只随结果带出供画图对照。
真正的手指几何由 `hand_landmark_onnx`（MediaPipe 版权重，点序有官方定义）来量。

许可（务必看）
-------------
- 本仓库代码 MIT；**权重可执行文件里写着 `license: AGPL-3.0`（Ultralytics 导出默认）**，
  两者冲突时按严格的走：权重只允许在本机下载使用，**不入 git**（.gitignore 已挡
  `tools/`）。要随程序分发必须换成自训（非 ultralytics）导出的权重。
- 训练域是 X 光片，实拍/动漫手属于域外。实测它只在"有没有手、手大概在哪"这一层可用，
  点精度不参与任何判据。
"""
from __future__ import annotations

import numpy as np

IMGSZ = 640
PAD_VALUE = 114          # Ultralytics letterbox 的填充灰度
KPT_N = 21
_COL = 5 + KPT_N * 3     # 68


class HandPoseYolo:
    """手部框检测器：只回答"画面里有没有手、在哪、多大"。"""

    def __init__(self, model_path: str, providers: list[str] | None = None) -> None:
        import onnxruntime as ort

        if providers is None:
            providers = ["CPUExecutionProvider"]
        opt = ort.SessionOptions()
        opt.log_severity_level = 3
        self.session = ort.InferenceSession(model_path, sess_options=opt, providers=providers)
        self.input_name = self.session.get_inputs()[0].name
        self.imgsz = IMGSZ

    # ------------------------------------------------------------ 预处理
    def _letterbox(self, image: np.ndarray):
        """等比缩放 + 居中填充到 imgsz²，返回 blob 和反变换用的 (scale, pad_x, pad_y)。"""
        import cv2

        h, w = image.shape[:2]
        scale = min(self.imgsz / w, self.imgsz / h)
        nw, nh = int(round(w * scale)), int(round(h * scale))
        resized = cv2.resize(image, (nw, nh), interpolation=cv2.INTER_LINEAR)
        canvas = np.full((self.imgsz, self.imgsz, 3), PAD_VALUE, dtype=np.uint8)
        pad_x, pad_y = (self.imgsz - nw) // 2, (self.imgsz - nh) // 2
        canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = resized
        rgb = canvas[:, :, ::-1].astype(np.float32) / 255.0
        blob = np.transpose(rgb, (2, 0, 1))[np.newaxis]
        return blob, float(scale), float(pad_x), float(pad_y)

    # ------------------------------------------------------------ 后处理
    @staticmethod
    def _nms(boxes: np.ndarray, scores: np.ndarray, iou_thr: float) -> list[int]:
        """硬 NMS（手部互不重叠，不需要 MediaPipe 那种加权融合）。"""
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

    def detect(self, image: np.ndarray, conf: float = 0.25,
               iou_thr: float = 0.45) -> list[dict]:
        """检出画面里的手。

        Returns:
            [{"score": float, "box": [x1, y1, x2, y2] 原图像素, "kpts": (21,3) 原图像素}]，
            按置信度降序。`kpts` 的编号语义未标定，只用于可视化，不参与判据。
        """
        if image is None or image.ndim != 3:
            return []
        blob, scale, pad_x, pad_y = self._letterbox(image)
        out = self.session.run(None, {self.input_name: blob})[0]
        pred = np.asarray(out)
        pred = pred[0] if pred.ndim == 3 else pred          # (68, 8400)
        if pred.shape[0] != _COL:                           # 兼容 (8400, 68) 的导出
            pred = pred.T
        scores = pred[4]
        keep = scores >= conf
        if not keep.any():
            return []
        pred, scores = pred[:, keep], scores[keep]
        # 模型输出在 640 空间：(cx, cy, w, h) → 角点
        cx, cy, bw, bh = pred[0], pred[1], pred[2], pred[3]
        boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], axis=1)
        idx = self._nms(boxes, scores, iou_thr)

        h, w = image.shape[:2]
        res = []
        for i in idx:
            b = boxes[i]
            box = [(b[0] - pad_x) / scale, (b[1] - pad_y) / scale,
                   (b[2] - pad_x) / scale, (b[3] - pad_y) / scale]
            box = [float(np.clip(box[0], 0, w - 1)), float(np.clip(box[1], 0, h - 1)),
                   float(np.clip(box[2], 0, w - 1)), float(np.clip(box[3], 0, h - 1))]
            if box[2] - box[0] < 4 or box[3] - box[1] < 4:
                continue
            kp = pred[5:5 + KPT_N * 3, i].reshape(KPT_N, 3).astype(np.float32)
            kp[:, 0] = (kp[:, 0] - pad_x) / scale
            kp[:, 1] = (kp[:, 1] - pad_y) / scale
            res.append({"score": float(scores[i]), "box": box, "kpts": kp})
        res.sort(key=lambda r: -r["score"])
        return res