"""GFPGAN 人脸修复 CLI（#313）——用 ComfyUI 的 torch 跑，不污染后端 venv。

为什么不用 `pip install gfpgan`：它把 basicsr 拖进来，而 basicsr 还在
`from torchvision.transforms.functional_tensor import rgb_to_grayscale`（该模块
torchvision 0.17 就删了），在 torch 2.12 环境里 import 必炸。实际推理只需要
GFPGAN 的 **网络结构** 和权重，不需要它的训练/评估框架——所以这里：
  · 用 `comfy_mtb/extern/GFPGAN/gfpgan/archs/gfpganv1_clean_arch.py`（仓库自带，
    唯一的 basicsr 依赖是 `@ARCH_REGISTRY.register()` 装饰器，塞个空壳就过）
  · 人脸检测/对齐用本机已有的 insightface **SCRFD ONNX**（`models/insightface/det_10g.onnx`），
    它直接给 5 个关键点，和 facexlib 的 arcface 模板对齐口径一致
  · 5 点 → 512×512 的相似变换用 cv2.estimateAffinePartial2D，贴回时带羽化掩膜

用法（必须用 ComfyUI 的 python）：
  python face_restore_cli.py --in a.png --out b.png [--weight 0.7]
  python face_restore_cli.py --dir frames_in --out-dir frames_out --weight 0.7
  python face_restore_cli.py --selftest
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import time
import types
from pathlib import Path

import cv2
import numpy as np

COMFY_ROOT = Path(os.environ.get(
    "COMFY_ROOT", r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI"))
GFPGAN_PKG = Path(os.environ.get(
    "GFPGAN_PKG", str(COMFY_ROOT / "custom_nodes/comfy_mtb/extern/GFPGAN")))
FACE_MODEL = COMFY_ROOT / "models/facerestore_models/GFPGANv1.4.pth"
DET_MODEL = COMFY_ROOT / "models/insightface/models/buffalo_l/det_10g.onnx"

# arcface 112 模板（56.0252/… 这套是 insightface 的标准目标点），GFPGAN 用 512 输入 → ×(512/112)
_ARCFACE_DST = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                         [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)


def _stub_basicsr() -> None:
    """给 gfpgan 的 arch 文件喂一个假 basicsr（只用它的注册装饰器）。"""
    if "basicsr" in sys.modules:
        return
    b = types.ModuleType("basicsr")
    u = types.ModuleType("basicsr.utils")
    r = types.ModuleType("basicsr.utils.registry")

    class _Reg:
        def register(self, *a, **k):
            def deco(cls):
                return cls
            return deco

    r.ARCH_REGISTRY = _Reg()
    u.registry = r
    b.utils = u
    # stylegan2_clean_arch 还要 `default_init_weights`（只做权重初始化，推理用不到）
    a = types.ModuleType("basicsr.archs")
    au = types.ModuleType("basicsr.archs.arch_util")

    def default_init_weights(module_list, scale=1, bias_fill=0, **kwargs):
        return None

    au.default_init_weights = default_init_weights
    a.arch_util = au
    b.archs = a
    sys.modules.update({"basicsr": b, "basicsr.utils": u, "basicsr.utils.registry": r,
                        "basicsr.archs": a, "basicsr.archs.arch_util": au})


def _import_arch(name: str):
    """把 vendored GFPGAN 目录伪装成包再按子模块导入（绕开 gfpgan/__init__ 的重依赖）。"""
    _stub_basicsr()
    root = GFPGAN_PKG / "gfpgan"
    for pkg, sub in (("gfpgan", root), ("gfpgan.archs", root / "archs")):
        if pkg in sys.modules:
            continue
        m = types.ModuleType(pkg)
        m.__path__ = [str(sub)]
        sys.modules[pkg] = m
    return importlib.import_module(name)


class Detector:
    """SCRFD（insightface onnx）：bbox + 5 关键点。"""

    def __init__(self, path: Path = DET_MODEL, size: int = 640, thresh: float = 0.45):
        import onnxruntime as ort
        self.sess = ort.InferenceSession(str(path), providers=["CUDAExecutionProvider",
                                                              "CPUExecutionProvider"])
        self.inp = self.sess.get_inputs()[0].name
        self.size, self.thresh = size, thresh
        self._fmc = 3

    def detect(self, img: np.ndarray) -> list[dict]:
        h, w = img.shape[:2]
        s = self.size / max(h, w)
        nh, nw = int(round(h * s)), int(round(w * s))
        canvas = np.zeros((self.size, self.size, 3), np.uint8)
        canvas[:nh, :nw] = cv2.resize(img, (nw, nh))
        blob = ((canvas[:, :, ::-1].astype(np.float32) - 127.5) / 128.0).transpose(2, 0, 1)[None]
        outs = self.sess.run(None, {self.inp: blob})
        res = []
        for i in range(self._fmc):
            stride = 8 * (2 ** i)
            scores = outs[i].reshape(-1)
            # SCRFD 的 bbox/kps 输出是"到锚点中心的距离"，不是坐标——直接当坐标用会全错
            #（第一版就是这样，一张 1344 高的首帧检出 0 张脸）。这里按 insightface 的解码来。
            gy, gx = self.size // stride, self.size // stride
            centers = np.stack(np.mgrid[:gy, :gx][::-1], axis=-1).astype(np.float32).reshape(-1, 2)
            centers *= stride
            # 每个网格点上的锚点数（det_10g 的 8/16/32 倍分别是 2/2/2）
            n_anchor = max(1, int(round(scores.size / max(1, centers.shape[0]))))
            if n_anchor > 1:
                centers = np.repeat(centers, n_anchor, axis=0)
            bd = outs[i + self._fmc].reshape(-1, 4) * stride
            kp = outs[i + 2 * self._fmc].reshape(-1, 10) * stride
            keep = scores >= self.thresh
            if not keep.any():
                continue
            c = centers[keep]
            bd, kp, sc = bd[keep], kp[keep], scores[keep]
            x1 = c[:, 0] - bd[:, 0]
            y1 = c[:, 1] - bd[:, 1]
            x2 = c[:, 0] + bd[:, 2]
            y2 = c[:, 1] + bd[:, 3]
            pts = np.stack([c[:, 0:1] + kp[:, 0::2], c[:, 1:2] + kp[:, 1::2]], axis=-1) / s
            for j in range(len(sc)):
                res.append({"score": float(sc[j]),
                            "bbox": [float(x1[j] / s), float(y1[j] / s),
                                     float(x2[j] / s), float(y2[j] / s)],
                            "kps": pts[j]})
        res = _nms(res, 0.4)
        res.sort(key=lambda d: -d["score"])
        return res[:8]


def _nms(items: list[dict], thr: float) -> list[dict]:
    keep: list[dict] = []
    for it in sorted(items, key=lambda d: -d["score"]):
        b = it["bbox"]
        drop = False
        for k in keep:
            c = k["bbox"]
            ix = max(0.0, min(b[2], c[2]) - max(b[0], c[0]))
            iy = max(0.0, min(b[3], c[3]) - max(b[1], c[1]))
            inter = ix * iy
            a1 = max(1e-6, (b[2] - b[0]) * (b[3] - b[1]))
            a2 = max(1e-6, (c[2] - c[0]) * (c[3] - c[1]))
            if inter / (a1 + a2 - inter) > thr:
                drop = True
                break
        if not drop:
            keep.append(it)
    return keep


class GFPGAN:
    def __init__(self, path: Path = FACE_MODEL, device: str = "cuda"):
        import torch
        self.torch = torch
        mod = _import_arch("gfpgan.archs.gfpganv1_clean_arch")
        net = mod.GFPGANv1Clean(out_size=512, num_style_feat=512, channel_multiplier=2,
                                decoder_load_path=None, fix_decoder=True, num_mlp=8,
                                input_is_latent=True, different_w=True, narrow=1,
                                sft_half=True)
        sd = torch.load(str(path), map_location="cpu", weights_only=False)
        key = "params_ema" if "params_ema" in sd else "params"
        net.load_state_dict(sd[key], strict=True)
        net.eval()
        self.net = net.to(device)
        self.dev = device

    def restore(self, face_bgr: np.ndarray) -> np.ndarray:
        torch = self.torch
        x = torch.from_numpy(face_bgr[:, :, ::-1].astype(np.float32) / 255.).permute(2, 0, 1)[None]
        with torch.no_grad():
            # forward 返回 (image, out_rgbs) —— 取 image，别把整份中间层当成图
            out, _ = self.net(((x.to(self.dev) - 0.5) / 0.5), return_rgb=True)
        out = (out * 0.5 + 0.5).clamp(0, 1)[0].permute(1, 2, 0).cpu().numpy()
        return out[:, :, ::-1] * 255.0


def _align(img: np.ndarray, kps: np.ndarray, size: int = 512):
    dst = _ARCFACE_DST * (size / 112.0)
    M, _ = cv2.estimateAffinePartial2D(kps.astype(np.float32), dst, method=cv2.LMEDS)
    if M is None:
        return None, None
    crop = cv2.warpAffine(img, M, (size, size), borderMode=cv2.BORDER_REPLICATE,
                          flags=cv2.INTER_LINEAR)
    return crop, M


def _paste(img: np.ndarray, face: np.ndarray, M: np.ndarray, weight: float) -> np.ndarray:
    Mi = cv2.invertAffineTransform(M)
    back = cv2.warpAffine(face, Mi, (img.shape[1], img.shape[0]),
                          borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_LINEAR)
    m = np.zeros((512, 512), np.float32)
    cv2.rectangle(m, (10, 10), (501, 501), 1.0, -1)
    m = cv2.GaussianBlur(m, (31, 31), 0)[..., None]
    m = cv2.warpAffine(m, Mi, (img.shape[1], img.shape[0]), flags=cv2.INTER_LINEAR)[..., None]
    m = np.clip(m * float(weight), 0.0, 1.0)
    return (img.astype(np.float32) * (1 - m) + back.astype(np.float32) * m).clip(0, 255).astype(np.uint8)


def restore_image(img: np.ndarray, det: Detector, gan: GFPGAN, weight: float = 0.7,
                  only_center: bool = False) -> tuple[np.ndarray, int]:
    faces = det.detect(img)
    if only_center and faces:
        cx, cy = img.shape[1] / 2, img.shape[0] / 2
        faces = [min(faces, key=lambda f: (f["bbox"][0] + f["bbox"][2]) / 2 - cx
                     if abs((f["bbox"][1] + f["bbox"][3]) / 2 - cy) < img.shape[0] / 6 else 1e9)]
    # 小脸不修：2560 宽的画面里 30px 以下的脸 GFPGAN 只会糊出塑料感
    faces = [f for f in faces if (f["bbox"][2] - f["bbox"][0]) >= 24]
    out = img.copy()
    done = 0
    for f in faces:
        crop, M = _align(img, f["kps"])
        if crop is None:
            continue
        face = gan.restore(crop)
        out = _paste(out, face, M, weight)
        done += 1
    return out, done


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src")
    ap.add_argument("--out", dest="dst")
    ap.add_argument("--dir", dest="src_dir")
    ap.add_argument("--out-dir", dest="dst_dir")
    ap.add_argument("--weight", type=float, default=0.7)
    ap.add_argument("--only-center", action="store_true")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--skip-existing", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    t0 = time.time()
    det = Detector()
    gan = GFPGAN(device=a.device)
    print(f"[face] models ready in {time.time() - t0:.1f}s device={a.device}", flush=True)

    if a.selftest:
        print(json.dumps({"ok": True, "det": str(DET_MODEL), "gan": str(FACE_MODEL)}))
        return 0

    jobs = []
    if a.src and a.dst:
        jobs = [(Path(a.src), Path(a.dst))]
    elif a.src_dir and a.dst_dir:
        Path(a.dst_dir).mkdir(parents=True, exist_ok=True)
        jobs = [(p, Path(a.dst_dir) / p.name) for p in sorted(Path(a.src_dir).iterdir())
                if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
    if not jobs:
        print("need --in/--out or --dir/--out-dir", file=sys.stderr)
        return 2

    n_face = 0
    for i, (src, dst) in enumerate(jobs, 1):
        if a.skip_existing and dst.exists() and dst.stat().st_size > 1024:
            continue
        img = cv2.imdecode(np.fromfile(str(src), dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            print(f"[face] skip unreadable {src}", flush=True)
            continue
        out, k = restore_image(img, det, gan, a.weight, a.only_center)
        dst.parent.mkdir(parents=True, exist_ok=True)
        ok, buf = cv2.imencode(dst.suffix if dst.suffix else ".png", out)
        buf.tofile(str(dst))
        n_face += k
        if i % 10 == 0 or i == len(jobs):
            print(f"[face] {i}/{len(jobs)} frames, faces={n_face}, "
                  f"{time.time() - t0:.1f}s", flush=True)
    print(json.dumps({"frames": len(jobs), "faces": n_face,
                      "secs": round(time.time() - t0, 1)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())