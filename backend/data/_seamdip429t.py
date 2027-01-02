"""#429t 接缝柔化实验：在接缝处做 N 帧线性过渡，看单帧差能不能压到 p90 以内。

只读成片、不动生产链路；用来判断"要不要在拼接时加一道 2~3 帧 dissolve"。

用法：
    python _seamdip429t.py <in.mp4> <out.mp4> [接缝秒数 5.18,9.99] [N=2]
"""
from __future__ import annotations

import os
import subprocess
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

IN = sys.argv[1]
OUT = sys.argv[2]
SEAMS = [float(x) for x in (sys.argv[3].split(",") if len(sys.argv) > 3 else ["5.18", "9.99"])]
N = int(sys.argv[4]) if len(sys.argv) > 4 else 2


def probe(path: str):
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


def main() -> int:
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    w, h, fps = probe(IN)
    p = subprocess.run([exe, "-v", "error", "-i", IN, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                       capture_output=True)
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    n = buf.size // (w * h * 3)
    fr = buf[: n * w * h * 3].reshape(n, h, w, 3).astype(np.float32)
    print(f"{os.path.basename(IN)}: {n} 帧 {w}x{h} {fps}fps, 接缝 {SEAMS}, N={N}")

    out = fr.copy()
    for t in SEAMS:
        k = int(round(t * fps))  # 第 k 帧是后段首帧（0 基）
        # 在 [k-N, k+N] 上做线性插值：以 (k-N) 为锚，(k+N) 为另一端
        a, b = max(k - N, 1), min(k + N, n - 2)
        span = b - a
        if span <= 0:
            continue
        for i in range(a, b + 1):
            wgt = (i - a) / span
            out[i] = (1 - wgt) * fr[a] + wgt * fr[b]
        print(f"  t={t}s 帧 {a}..{b} 做了 {span + 1} 帧线性过渡")

    out = np.clip(out, 0, 255).astype(np.uint8)
    cmd = [exe, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{w}x{h}", "-r", f"{fps}", "-i", "-",
           "-i", IN, "-map", "0:v", "-map", "1:a?", "-c:v", "libx264", "-crf", "16",
           "-pix_fmt", "yuv420p", "-c:a", "copy", "-shortest", OUT]
    r = subprocess.run(cmd, input=out.tobytes(), capture_output=True)
    if r.returncode != 0:
        print(r.stderr.decode("utf-8", "ignore")[-800:])
        return 1
    print("→", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
