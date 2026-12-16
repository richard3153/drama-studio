"""RIFE 4.9（ONNX）离线帧插值 CLI —— 给 Drama Studio 的慢放镜补中间帧。

为什么是 ONNX：RIFE 原版的 ncnn 可执行包（rife-ncnn-vulkan）在本机网络上拿不到
（GitHub release 直连与 gh-proxy 镜像都只有 ~1MB/3min），但作者 hzwer 的 RIFE 4.9
有权重、社区导出的 ONNX 版（20.5MB）走 hf-mirror 12 秒就下完了。ONNX 版是同一个
模型结构（IFNet + 光流 + 遮挡 mask），跑在 onnxruntime 上，不需要 Vulkan、不需要编译。

用法：
  python tools/rife_cli.py --in a.mp4 --out b.mp4 --factor 2
  python tools/rife_cli.py --in a.mp4 --out b.mp4 --factor 4 --crf 18 --no-audio

约定：
  · 只补帧、不改时长——输出 fps = 输入 fps × factor，时长不变。要拉长请在外面用 setpts。
  · 输入分辨率会 edge-pad 到 64 的倍数（RIFE 的光流下采样要求），出帧再裁回原尺寸。
  · 音轨默认原样拷贝（-c:a copy），视频重编码走 libx264（有 NVENC 时可用 --nvenc）。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
# ffmpeg 与 app/config.py 同口径：优先 D:\WFMJ\tools\ffmpeg\bin（完整版），再找仓库内 tools/ffmpeg
_FF_CANDIDATES = [
    Path(r"D:\WFMJ\tools\ffmpeg\bin"),
    HERE / "ffmpeg" / "bin",
]
_FF_DIR = next((p for p in _FF_CANDIDATES if (p / "ffmpeg.exe").is_file()), None)
if _FF_DIR is None:
    raise SystemExit("找不到完整版 ffmpeg.exe（试过 %s）" % ", ".join(map(str, _FF_CANDIDATES)))
FFMPEG = _FF_DIR / "ffmpeg.exe"
FFPROBE = _FF_DIR / "ffprobe.exe"
DEFAULT_MODEL = HERE / "rife" / "rife49_sim.onnx"


def _probe(path: Path) -> dict:
    out = subprocess.run(
        [str(FFPROBE), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,r_frame_rate,nb_frames,codec_name",
         "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    st = j["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    fps = float(num) / float(den or 1)
    return {"w": int(st["width"]), "h": int(st["height"]), "fps": fps,
            "dur": float(j.get("format", {}).get("duration") or 0)}


def _pad_to(x: np.ndarray, mult: int = 64) -> tuple[np.ndarray, int, int]:
    _, _, h, w = x.shape
    ph, pw = (-h) % mult, (-w) % mult
    if ph or pw:
        x = np.pad(x, ((0, 0), (0, 0), (0, ph), (0, pw)), mode="edge")
    return x, h, w


def _frames(inp: Path, w: int, h: int):
    """逐帧吐 rgb24 → (1,3,H,W) float32 0–1。"""
    p = subprocess.Popen(
        [str(FFMPEG), "-v", "error", "-i", str(inp), "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE, bufsize=w * h * 3 * 4)
    n = w * h * 3
    while True:
        buf = p.stdout.read(n)
        if len(buf) < n:
            break
        a = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
        yield np.ascontiguousarray(a.transpose(2, 0, 1)[None].astype(np.float32) / 255.0)
    p.stdout.close()
    p.wait()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--out", dest="dst", required=True)
    ap.add_argument("--factor", type=int, default=2, choices=[2, 4])
    ap.add_argument("--model", default=str(DEFAULT_MODEL))
    ap.add_argument("--crf", type=int, default=18)
    ap.add_argument("--preset", default="medium")
    ap.add_argument("--nvenc", action="store_true")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--threads", type=int, default=0)
    a = ap.parse_args()

    src, dst = Path(a.src), Path(a.dst)
    model = Path(a.model)
    if not model.is_file():
        print(f"[rife] 权重缺失：{model}", file=sys.stderr)
        return 2
    info = _probe(src)
    w, h, fps = info["w"], info["h"], info["fps"]
    print(f"[rife] in {w}x{h} @{fps:.3f}fps dur={info['dur']:.2f}s → x{a.factor}", flush=True)

    import onnxruntime as ort
    so = ort.SessionOptions()
    if a.threads:
        so.intra_op_num_threads = a.threads
    providers = ort.get_available_providers()
    sess = ort.InferenceSession(str(model), so, providers=providers)
    print(f"[rife] providers={providers}", flush=True)

    venc = ["-c:v", "h264_nvenc", "-preset", "p5", "-cq", str(a.crf)] if a.nvenc else \
           ["-c:v", "libx264", "-preset", a.preset, "-crf", str(a.crf)]
    cmd = [str(FFMPEG), "-v", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
           "-r", f"{fps * a.factor:.6f}", "-i", "-"]
    if not a.no_audio:
        cmd += ["-i", str(src), "-map", "0:v:0", "-map", "1:a?", "-c:a", "copy"]
    cmd += venc + ["-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst)]
    enc = subprocess.Popen(cmd, stdin=subprocess.PIPE, bufsize=w * h * 3 * 4)

    def emit(fr: np.ndarray) -> None:
        out = (np.clip(fr[0].transpose(1, 2, 0), 0, 1) * 255).astype(np.uint8)
        enc.stdin.write(out.tobytes())

    prev = None
    n_out = n_in = 0
    steps = [k / a.factor for k in range(1, a.factor)]
    for cur in _frames(src, w, h):
        n_in += 1
        if prev is None:
            emit(cur)
            n_out += 1
        else:
            a0, hh, ww = _pad_to(prev)
            a1, _, _ = _pad_to(cur)
            for t in steps:
                o = sess.run(None, {"img0": a0, "img1": a1,
                                    "timestep": np.array([t], np.float32)})[0]
                emit(o[:, :, :hh, :ww])
                n_out += 1
            emit(cur)
            n_out += 1
        prev = cur
        if n_in % 48 == 0:
            print(f"[rife] {n_in} frames in → {n_out} out", flush=True)
    enc.stdin.close()
    enc.wait()
    print(f"[rife] done {n_in} → {n_out} frames, {dst}", flush=True)
    return 0 if enc.returncode == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())