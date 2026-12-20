"""P19 成片抽帧联系表：每条镜头视频取 50% 处一帧，5×5 拼图，标 s{idx} 与时长。"""
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from app.config import FFMPEG

DB = Path(__file__).resolve().parent / "data" / "drama_studio.sqlite3"
OUT = Path(r"D:\WFMJ\drama-studio\docs\screenshots\p19_video_frames_sheet.png")


def dur(p: Path) -> float:
    r = subprocess.run([str(FFMPEG.with_name("ffprobe.exe")), "-v", "error",
                        "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def main():
    c = sqlite3.connect(DB)
    rows = list(c.execute("select idx, video_path, duration from shots where episode_id=7 order by idx"))
    tmp = Path(tempfile.mkdtemp())
    cells = []
    for idx, vp, want in rows:
        if not vp or not Path(vp).exists():
            continue
        d = dur(Path(vp))
        out = tmp / f"s{idx}.png"
        subprocess.run([str(FFMPEG), "-y", "-v", "error", "-ss", f"{d * 0.5:.2f}",
                        "-i", vp, "-frames:v", "1", str(out)], capture_output=True)
        if out.exists():
            cells.append((idx, out, d, float(want or 0)))
    cw, ch = 400, 225
    cols = 5
    rows_n = (len(cells) + cols - 1) // cols
    pad, label = 6, 20
    W = cols * (cw + pad) + pad
    H = rows_n * (ch + label + pad) + pad
    sheet = Image.new("RGB", (W, H), (18, 18, 20))
    dr = ImageDraw.Draw(sheet)
    for i, (idx, p, d, want) in enumerate(cells):
        r_, c_ = divmod(i, cols)
        x = pad + c_ * (cw + pad)
        y = pad + r_ * (ch + label + pad)
        im = Image.open(p).convert("RGB").resize((cw, ch))
        sheet.paste(im, (x, y))
        ok = abs(d - want) <= 0.3
        dr.text((x + 4, y + ch + 4), f"s{idx}  {d:.2f}s / {want:.0f}s  {'OK' if ok else 'DIFF'}",
                fill=(120, 230, 140) if ok else (255, 180, 80))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(OUT)
    print("saved", OUT, sheet.size, "cells", len(cells))


if __name__ == "__main__":
    main()