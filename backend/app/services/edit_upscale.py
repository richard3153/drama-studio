"""成片级超分（#297 第 14 项）：Real-ESRGAN，只对最终 mp4 跑一次。

链路：抽帧 → ComfyUI 的 torch 环境跑 RRDBNet（见 tools/realesrgan_cli.py）→ 按原 fps
重编码 → 音轨直接 copy 回来。**不做逐镜超分**：逐镜超分会让每镜重新编码一次，
既慢又会在切点引入不同锐度；成片一次过，参数统一。

可用性检查放在 `available()`：缺 torch/权重/脚本时返回原因，界面显示"未就绪"而不是
悄悄失败。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from . import voice_service as vs

FFMPEG = vs.FFMPEG
ROOT = Path(__file__).resolve().parents[3]      # D:\WFMJ\drama-studio
CLI = ROOT / "tools" / "realesrgan_cli.py"
COMFY_MODELS = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models\upscale_models")
COMFY_PY = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe")
NVENC = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20", "-pix_fmt", "yuv420p"]

# 只认能对上 RRDBNet(3ch) 结构的权重。实测本机：
#   4x-ESRGAN.pth(64MB)        → 23×RRDB / nf64 / gc32，Sequential 命名，可用
#   RealESRGAN_x2plus.pth      → conv_first 是 12 通道（不是 RGB 超分），载入即 size mismatch
#   RealESRGAN_x4plus.pth(5MB) → body.* 另一套结构且体积残缺，不可用
# 因此 2 倍目标也用 4x 模型推理后再 LANCZOS 降到目标尺寸（质量优于直接 2x 模型）。
_WEIGHTS = [("4x-ESRGAN.pth", 4)]


def available() -> tuple[bool, str]:
    if not CLI.is_file():
        return False, f"缺失超分脚本：{CLI}"
    if not COMFY_PY.is_file():
        return False, f"缺失 torch 环境：{COMFY_PY}"
    for name, ms in _WEIGHTS:
        p = COMFY_MODELS / name
        if p.is_file() and p.stat().st_size > 20 * 1024 * 1024:
            return True, f"{name}（×{ms}）"
    return False, "upscale_models 里没有可用的 RRDBNet 权重"


def _pick_weight(scale: int) -> tuple[Path, int]:
    """返回 (权重, 权重自身的倍数)。倍数与目标不同时，CLI 内部按 LANCZOS 缩到目标。"""
    for name, ms in _WEIGHTS:
        p = COMFY_MODELS / name
        if p.is_file() and p.stat().st_size > 20 * 1024 * 1024:
            return p, ms
    raise RuntimeError("没有可用的超分权重")


def upscale_video(src: Path, scale: int = 2, work: Path | None = None,
                  log=print, limit: int = 0) -> Path:
    """返回超分后的 mp4（同目录，文件名带 _x{scale}）。失败抛异常，由上层记日志。"""
    ok, why = available()
    if not ok:
        raise RuntimeError(f"超分未就绪：{why}")
    src = Path(src)
    work = Path(work or src.parent / f"{src.stem}_up{scale}")
    frames = work / "frames"
    outs = work / "up"
    frames.mkdir(parents=True, exist_ok=True)
    outs.mkdir(parents=True, exist_ok=True)
    for d in (frames, outs):
        for p in d.glob("*.png"):
            p.unlink()

    fps = (vs._video_probe(src) or {}).get("fps") or 24.0
    log(f"抽帧（{fps:.2f}fps）…")
    # 新版 ffmpeg(7.1/8.x) 已删掉 `-vsync`，改 `-fps_mode passthrough`（等价于每帧都留）。
    args = ["-i", str(src), "-fps_mode", "passthrough", "-q:v", "1"]
    if limit:
        args += ["-frames:v", str(limit)]
    args += [str(frames / "f%05d.png")]
    vs._run_ff([str(FFMPEG), "-y"] + args, "超分抽帧")

    model, ms = _pick_weight(scale)
    log(f"Real-ESRGAN 推理（{model.name}，目标 ×{scale}，分块 256）…")
    r = subprocess.run([str(COMFY_PY), str(CLI), "--in", str(frames), "--out", str(outs),
                        "--model", str(model), "--scale", str(scale),
                        "--model_scale", str(ms), "--tile", "256"],
                       capture_output=True, text=True, encoding="utf-8", errors="ignore")
    if r.returncode != 0:
        raise RuntimeError(f"超分推理失败：{(r.stderr or r.stdout or '')[-400:]}")

    out = src.with_name(f"{src.stem}_x{scale}.mp4")
    log("重编码…")
    vs._run_ff([str(FFMPEG), "-y", "-framerate", f"{fps:.4f}",
                "-i", str(outs / "f%05d.png"), "-i", str(src),
                "-map", "0:v", "-map", "1:a?", *NVENC,
                "-c:a", "copy", "-shortest", str(out)], "超分重编码")
    for d in (frames, outs):
        for p in d.glob("*.png"):
            try:
                p.unlink()
            except OSError:
                pass
    return out