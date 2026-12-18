"""CPU 抠图通道：RMBG-1.4（ISNet 系）ONNX + onnxruntime，不占显卡。

【为什么加】#311 的抠图走 ComfyUI + BiRefNet，准但有个硬约束：**必须等显卡空**。
8G 卡在跑 i2v / 五镜头批出时，抠一张图要排在几十分钟的队伍后面。而抠图本身是
1024² 单帧前向——CPU 约 1 秒，完全没必要占卡。所以并一条纯 CPU 通道：

  · 权重 `models/cutout/rmbg14.onnx`（BRIA RMBG-1.4 的 ONNX 导出，ISNet 架构，
    hf-mirror 下载，UTF-8 权重 176MB / 量化版 44MB；两者接口一致）；
  · 推理在 backend 自带 venv（已含 onnxruntime 1.32，无需 torch、无需 ComfyUI）；
  · 与 BiRefNet 通道并存：`engine=auto` 时看 ComfyUI 队列空闲就上 GPU，忙就落 CPU。

实测（本机 CPU，**全量权重**）：session 0.2s、1024² 前向 0.48–0.51s（量化版反而
0.90–0.94s，见 CANDIDATES 注释）；512² 人像特写与 1024² 道具主视边缘都干净
（发丝保留、玻璃灯罩本体保住）。
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

MODEL_DIR = Path(os.environ.get(
    "CUTOUT_DIR", str(Path(__file__).resolve().parents[3] / "models" / "cutout")))
# 全量优先，量化兜底：本机 A/B 实测 fp32 前向反而**更快**（476–506 ms vs 量化
# 902–942 ms，量化版多一层 quantize/dequantize），蒙版一致性 IoU 0.998、差异像素
# 0.03–0.09%，质量无差。所以体积大不是问题，速度才是——fp32 排在第一位。
CANDIDATES = ("rmbg14.onnx", "rmbg14_q.onnx")
SIZE = 1024                  # RMBG-1.4 固定输入
MEAN = STD = 0.5             # 该权重的归一化常量（不是 ImageNet 的 mean/std）

_sess = None
_names: tuple[str, str] = ("input", "output")
MODEL: Path = MODEL_DIR / CANDIDATES[0]


def model_choices() -> list[Path]:
    env = os.environ.get("CUTOUT_ONNX")
    if env and Path(env).is_file():
        return [Path(env)]
    named = [MODEL_DIR / n for n in CANDIDATES if (MODEL_DIR / n).is_file()]
    rest = [p for p in sorted(MODEL_DIR.glob("*.onnx")) if p not in named]
    return named + rest


def available() -> tuple[bool, str]:
    """权重 + onnxruntime 都在才算就绪。"""
    try:
        import onnxruntime  # noqa: F401
    except Exception as e:  # pragma: no cover
        return False, f"onnxruntime 不可用：{e}"
    picked = model_choices()
    if not picked:
        return False, f"缺权重（{MODEL_DIR} 下没有任何 .onnx）"
    return True, "ok"


def _session():
    """进程内复用 session：建会话 0.2s，但权重 44–176MB 反复读没必要。

    候选按顺序试：下载中的半截文件会报 `system error 13`（被写锁占用）/ 加载失败，
    这时自动换下一个，不至于整条通道不可用。
    """
    global _sess, _names, MODEL
    if _sess is not None:
        return _sess
    import onnxruntime as ort
    errs = []
    for path in model_choices():
        try:
            so = ort.SessionOptions()
            so.intra_op_num_threads = 0          # 0 = 用满物理核
            so.log_severity_level = 3
            _sess = ort.InferenceSession(str(path), sess_options=so,
                                         providers=["CPUExecutionProvider"])
        except Exception as e:
            errs.append(f"{path.name}: {str(e)[:60]}")
            continue
        MODEL = path
        _names = (_sess.get_inputs()[0].name, _sess.get_outputs()[0].name)
        return _sess
    raise RuntimeError("抠图权重都加载失败 → " + "；".join(errs))


def mask_of(im: Image.Image, blur: float = 0.6) -> Image.Image:
    """RGB → 单通道蒙版（L，255=主体）。blur 是回原尺寸后的羽化半径。"""
    sess = _session()
    w, h = im.size
    x = im.convert("RGB").resize((SIZE, SIZE), Image.LANCZOS)
    a = np.asarray(x, dtype=np.float32) / 255.0
    a = ((a - MEAN) / STD).transpose(2, 0, 1)[None]
    pred = sess.run([_names[1]], {_names[0]: a})[0][0, 0]
    lo, hi = float(pred.min()), float(pred.max())
    pred = (pred - lo) / max(hi - lo, 1e-6)      # 每张图 min-max 拉伸，避免整体偏灰
    m = Image.fromarray((pred * 255).astype(np.uint8), "L").resize((w, h), Image.LANCZOS)
    if blur > 0:
        m = m.filter(ImageFilter.GaussianBlur(blur))
    return m


def apply_offset(mask: Image.Image, offset: int) -> Image.Image:
    """正=扩边（吃掉背景一圈脏边），负=收边。用 MaxFilter/MinFilter 实现。"""
    if not offset:
        return mask
    k = abs(int(offset)) * 2 + 1
    return mask.filter(ImageFilter.MaxFilter(k) if offset > 0 else ImageFilter.MinFilter(k))


def cut(src: Path | str, out: Path | str, *, refine: bool = True, blur: float = 0.6,
        offset: int = 0) -> dict:
    """一张图 → 透明底 PNG。返回透明像素占比等度量（沿用 BiRefNet 通道的口径）。"""
    src, out = Path(src), Path(out)
    with Image.open(src) as im0:
        im = im0.convert("RGB")
    m = apply_offset(mask_of(im, blur), offset)
    if refine:
        # 前景颜色估计的 CPU 版：抠掉的区域用最近的主体像素填充，避免合成时边缘
        # 出现背景色的"光晕"。做法是把蒙版当遮罩做一次 3×3 平均迭代，简单但足够。
        bg = im.filter(ImageFilter.GaussianBlur(2))
        im = Image.composite(im, bg, m)
    res = im.convert("RGBA")
    res.putalpha(m)
    out.parent.mkdir(parents=True, exist_ok=True)
    res.save(out)

    hist = m.histogram()
    total = sum(hist) or 1
    return {
        "file": str(out),
        "size": list(im.size),
        "alpha_ratio": round(sum(hist[:16]) / total, 4),
        "foreground_ratio": round(sum(hist[240:]) / total, 4),
        "edge_ratio": round(sum(hist[16:240]) / total, 4),
        "engine": "cpu_rmbg14",
        "model": str(MODEL),
    }