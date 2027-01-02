"""#429t 时间线联系表：把一条视频按固定间隔抽帧、拼成一张带时间码的横条。

用途：肉眼判断"景别有没有漂"——分段拼接最怕某一段自己把构图重来一次。

用法：
    python _timeline429t.py <video.mp4> [输出png] [每 0.5 秒一格]
"""
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8")


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    path = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(__file__), "_timeline429t.png")
    step = float(sys.argv[3]) if len(sys.argv) > 3 else 0.5

    import imageio_ffmpeg
    from PIL import Image, ImageDraw
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    p = subprocess.run([exe, "-i", path], capture_output=True, text=True, errors="ignore")
    dur = 0.0
    for line in p.stderr.splitlines():
        if "Duration:" in line:
            hms = line.split("Duration:")[1].split(",")[0].strip()
            h, m, s = hms.split(":")
            dur = int(h) * 3600 + int(m) * 60 + float(s)
            break
    ts, t = [], 0.1
    while t < dur:
        ts.append(round(t, 2))
        t += step

    tiles = []
    tmpdir = os.path.dirname(out) or "."
    for t in ts:
        tmp = os.path.join(tmpdir, f"_tl_{int(t*1000)}.png")
        subprocess.run([exe, "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", path, "-frames:v", "1", tmp],
                       capture_output=True)
        if not os.path.exists(tmp):
            continue
        im = Image.open(tmp).convert("RGB")
        im.thumbnail((180, 320))
        c = Image.new("RGB", (im.width, im.height + 18), (15, 15, 15))
        c.paste(im, (0, 18))
        ImageDraw.Draw(c).text((4, 4), f"{t:.1f}s", fill=(255, 215, 110))
        tiles.append(c)
        os.remove(tmp)
    if not tiles:
        print("没抽到帧")
        return 1
    cols = min(len(tiles), 12)
    rows = (len(tiles) + cols - 1) // cols
    w, h = tiles[0].width, tiles[0].height
    big = Image.new("RGB", (cols * (w + 4), rows * (h + 4)), (0, 0, 0))
    for i, im in enumerate(tiles):
        big.paste(im, ((i % cols) * (w + 4), (i // cols) * (h + 4)))
    big.save(out)
    print(f"{len(tiles)} 帧 / {dur:.2f}s → {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
