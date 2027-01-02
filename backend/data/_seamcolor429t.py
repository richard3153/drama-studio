"""#429t 接缝跳变归因：5.18s 那处 15.36 的单帧差，到底是"曝光/颜色整体偏了"还是"构图变了"。

做法（零 GPU、只读成片）：
  1. 取接缝前后各 N 帧（默认 ±6）；
  2. 用与 _seam429t.py 完全相同的口径（灰度平均绝对差）算出原始帧差；
  3. 把"后段"按前段最后一帧做一次**逐通道均值+方差对齐**（gain/offset），再算一次帧差；
     如果帧差大幅下降 → 这处跳变主要是曝光/色彩漂移，加一道接缝配色就能吃掉；
     如果几乎不变 → 是构图/姿态变了，配色没用，只能改生成侧（例如段首多给一帧参考）。

用法：
    python _seamcolor429t.py <video.mp4> [接缝秒数 5.18]
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

SEAM = float(sys.argv[2]) if len(sys.argv) > 2 else 5.18
SPAN = 6


def probe(path: str) -> tuple[int, int, float]:
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    p = subprocess.run([exe, "-i", path], capture_output=True, text=True, errors="ignore")
    w = h = 0
    fps = 24.0
    for line in p.stderr.splitlines():
        if "Video:" in line and "fps" in line:
            for tok in line.split(","):
                tok = tok.strip()
                if tok.endswith("fps"):
                    fps = float(tok.replace("fps", "").strip())
                if "x" in tok and tok.replace("x", "").isdigit():
                    w, h = (int(x) for x in tok.split("x"))
    return w, h, fps


def grab(path: str, t0: float, count: int, outdir: str) -> list[np.ndarray]:
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    from PIL import Image
    subprocess.run([exe, "-v", "error", "-y", "-ss", f"{t0:.3f}", "-i", path,
                    "-frames:v", str(count), os.path.join(outdir, "f_%03d.png")], capture_output=True)
    files = sorted(os.listdir(outdir))
    return [np.asarray(Image.open(os.path.join(outdir, f)).convert("RGB"), dtype=np.float32) for f in files]


def gray(a: np.ndarray) -> np.ndarray:
    return a @ np.array([0.299, 0.587, 0.114], dtype=np.float32)


def match(src: np.ndarray, ref: np.ndarray) -> np.ndarray:
    """把 src 逐通道对齐到 ref 的均值/标准差（gain/offset 版，与 ffmpeg colorlevels 同构）。"""
    out = np.empty_like(src)
    for c in range(3):
        s, r = src[..., c], ref[..., c]
        sm, ss = float(s.mean()), float(s.std()) or 1.0
        rm, rs = float(r.mean()), float(r.std()) or 1.0
        out[..., c] = (s - sm) / ss * rs + rm
    return np.clip(out, 0, 255)


def main() -> int:
    path = sys.argv[1]
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    w, h, fps = probe(path)
    print(f"视频 {os.path.basename(path)}  {w}x{h}  {fps}fps  接缝 t={SEAM}s")

    # 接缝前最后一帧 / 接缝后第一帧（用帧号定位，避免 -ss 精度误差）
    f_seam = int(round(SEAM * fps))
    with tempfile.TemporaryDirectory() as td:
        # 取接缝前 SPAN 帧（从 f_seam-SPAN 开始，共 2*SPAN 帧）
        t0 = max((f_seam - SPAN) / fps, 0)
        frames = grab(path, t0, 2 * SPAN + 2, td)
    if len(frames) < 4:
        print("帧数不足")
        return 2

    g = [gray(f) for f in frames]
    diffs = [float(np.abs(g[i + 1] - g[i]).mean()) for i in range(len(g) - 1)]
    k = SPAN - 1  # 接缝处：frames[k] 是前段末帧，frames[k+1] 是后段首帧
    raw = diffs[k]
    print(f"\n原始帧差（灰度平均绝对差）: 接缝 {raw:.2f}")
    print("邻域:", " ".join(f"{d:.1f}" for d in diffs))

    # 1) 全局亮度差
    dl = float(g[k + 1].mean() - g[k].mean())
    print(f"接缝两侧整体亮度差: {dl:+.2f} 灰阶")

    # 2) 逐通道均值差
    for c, name in enumerate("RGB"):
        print(f"  {name} 通道均值差: {float(frames[k+1][..., c].mean() - frames[k][..., c].mean()):+.2f}")

    # 3) 只做亮度平移后的帧差
    shifted = np.clip(g[k + 1] - dl, 0, 255)
    print(f"只补亮度后帧差: {float(np.abs(shifted - g[k]).mean()):.2f}")

    # 4) 三通道 gain/offset 对齐后的帧差（这才是接缝配色能拿到的下限）
    matched = match(frames[k + 1], frames[k])
    print(f"逐通道均值/方差对齐后帧差: {float(np.abs(gray(matched) - g[k]).mean()):.2f}")

    # 5) 参照：后段内部相邻帧的平均跳变（说明"这段本身在动多少"）
    inner = [float(np.abs(g[i + 1] - g[i]).mean()) for i in range(k + 1, len(g) - 1)]
    print(f"后段内部相邻帧跳变均值: {np.mean(inner):.2f}" if inner else "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
