"""#429t 接缝量化：给一条分段拼接成片，量"帧差中位数 / p90"和两处接缝的跳变幅度。

用法：
    python _seam429t.py <video.mp4> [输出目录]

判据（沿用 #429s 的口径）：
    帧差中位数   —— 正常运镜的基线呼吸
    p90          —— 动作/运镜里的正常上限
    接缝帧差     —— 应落在 p90 以内才算"看不出"；> 2×p90 记"轻跳"

输出：
    <out>/sheet.png      每处接缝前后各 2 帧 + 首帧/末帧的对比条
    <out>/report.json    全部数字，便于跨轮次对比
"""
import json
import os
import subprocess
import sys

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")


def probe(path: str) -> dict:
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    # 用 ffmpeg -i 的 stderr 解析元信息（ImageMagick/ffprobe 不一定在）
    p = subprocess.run([exe, "-i", path], capture_output=True, text=True, errors="ignore")
    txt = p.stderr
    meta = {"ffmpeg": exe}
    for line in txt.splitlines():
        line = line.strip()
        if line.startswith("Duration:"):
            hms = line.split("Duration:")[1].split(",")[0].strip()
            h, m, s = hms.split(":")
            meta["duration"] = round(int(h) * 3600 + int(m) * 60 + float(s), 3)
        if "Video:" in line and "fps" in line:
            meta["video"] = line.split("Video:")[1].strip()[:120]
            for tok in line.split(","):
                tok = tok.strip()
                if tok.endswith("fps"):
                    try:
                        meta["fps"] = float(tok.replace("fps", "").strip())
                    except ValueError:
                        pass
                if "x" in tok and tok.replace("x", "").isdigit():
                    meta["size"] = tok
    return meta


def decode(path: str, w: int, h: int) -> np.ndarray:
    import imageio_ffmpeg
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    p = subprocess.run(
        [exe, "-v", "error", "-i", path, "-f", "rawvideo", "-pix_fmt", "gray", "-"],
        capture_output=True,
    )
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    n = buf.size // (w * h)
    return buf[: n * w * h].reshape(n, h, w)


def sheet(path: str, marks: list[tuple[str, float]], out_png: str) -> None:
    import imageio_ffmpeg
    from PIL import Image, ImageDraw
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    tiles = []
    for label, t in marks:
        tmp = out_png.replace(".png", f"_{label}.png")
        subprocess.run(
            [exe, "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1", tmp],
            capture_output=True,
        )
        if os.path.exists(tmp):
            im = Image.open(tmp).convert("RGB")
            im.thumbnail((300, 560))
            canvas = Image.new("RGB", (im.width, im.height + 22), (18, 18, 18))
            canvas.paste(im, (0, 22))
            ImageDraw.Draw(canvas).text((6, 5), f"{label}  {t:.2f}s", fill=(255, 220, 120))
            tiles.append(canvas)
            os.remove(tmp)
    if not tiles:
        return
    W = sum(t.width for t in tiles) + 6 * (len(tiles) - 1)
    H = max(t.height for t in tiles)
    big = Image.new("RGB", (W, H), (0, 0, 0))
    x = 0
    for t in tiles:
        big.paste(t, (x, 0))
        x += t.width + 6
    big.save(out_png)


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    path = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(__file__), "_seam429t")
    os.makedirs(out, exist_ok=True)
    meta = probe(path)
    w, h = (int(x) for x in meta.get("size", "544x960").split("x"))
    fps = meta.get("fps", 24.0)
    frames = decode(path, w, h)
    n = frames.shape[0]
    d = np.abs(np.diff(frames.astype(np.int16), axis=0)).mean(axis=(1, 2))
    med = float(np.median(d))
    p90 = float(np.percentile(d, 90))
    # 接缝按"预期分段长度"定位：段长 seg 秒，边界落在 k*seg；取边界邻域内的最大帧差。
    # 不能只取全片最大跳变——动作幅度大的镜头会把真接缝顶掉。
    seg = float(os.environ.get("SEAM_SEG", "5"))
    bounds = []
    for k in range(1, int((meta.get("duration") or 0) // seg) + 1):
        f = int(round(k * seg * fps))
        if f >= n - 2:
            break
        lo, hi = max(f - int(fps * 0.3), 1), min(f + int(fps * 0.3), n - 1)
        idx = lo + int(np.argmax(d[lo:hi]))
        bounds.append({"frame": idx + 1, "t": round((idx + 1) / fps, 2), "diff": round(float(d[idx]), 2),
                       "ratio_vs_p90": round(float(d[idx]) / p90, 2) if p90 else None})
    # 全片最大跳变（不当作接缝，只作"动作峰值"参照）
    order = np.argsort(d)[::-1]
    peaks: list[int] = []
    for i in order:
        if all(abs(int(i) - s) > int(fps) for s in peaks):
            peaks.append(int(i))
        if len(peaks) == 2:
            break
    peaks.sort()
    rep = {
        "video": os.path.basename(path),
        "duration": meta.get("duration"),
        "frames": n,
        "fps": fps,
        "size": f"{w}x{h}",
        "diff_median": round(med, 2),
        "diff_p90": round(p90, 2),
        "seg_seconds": seg,
        "seams": bounds,
        "motion_peaks": [
            {"frame": s + 1, "t": round((s + 1) / fps, 2), "diff": round(float(d[s]), 2)}
            for s in peaks
        ],
    }
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    marks = [("head", 0.1)]
    for s in bounds:
        t = s["t"]
        marks += [(f"s{s['frame']}_before", max(t - 0.2, 0)), (f"s{s['frame']}_after", t + 0.05)]
    marks.append(("tail", max((n - 3) / fps, 0)))
    sheet(path, marks, os.path.join(out, "sheet.png"))
    with open(os.path.join(out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    print("→", os.path.join(out, "sheet.png"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
