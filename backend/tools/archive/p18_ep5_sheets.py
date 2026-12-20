"""#330 验收联系表：ep5 20 镜的首帧 / 视频中点帧，各拼一张 5×4。

用法：backend\\.venv\\Scripts\\python.exe _p18_ep5_sheets.py
输出：docs/screenshots/p18_ep5_firstframes_sheet.png、p18_ep5_videoframes_sheet.png
"""
from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw

FF = r"D:\WFMJ\tools\ffmpeg\bin\ffmpeg.exe"
BASE = Path(r"D:\WFMJ\drama-studio\backend")
DB = BASE / "data" / "drama_studio.sqlite3"
OUT = Path(r"D:\WFMJ\drama-studio\docs\screenshots")
TMP = BASE / "data" / "projects" / "18" / "_sheet_tmp"


def mid_frame(video: Path, dst: Path) -> bool:
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([FF, "-y", "-i", str(video), "-vf", "thumbnail,scale=480:-2",
                        "-frames:v", "1", str(dst)], capture_output=True)
    return r.returncode == 0 and dst.exists()


def build(rows, kind: str) -> Path:
    cols, cw, ch, cap = 5, 384, 240, 26
    tiles = []
    for idx, qc, path in rows:
        txt = f"s{idx} qc={qc or '-'}"
        if kind == "video":
            v = Path(path or "")
            dst = TMP / f"s{idx}.png"
            if not (v.exists() and mid_frame(v, dst)):
                tiles.append((txt + " 缺片", None))
                continue
            im = Image.open(dst)
        else:
            p = Path(path or "")
            if not p.exists():
                tiles.append((txt + " 缺帧", None))
                continue
            im = Image.open(p)
        tiles.append((txt, im.convert("RGB").resize((cw, ch), Image.LANCZOS)))
    n = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cw * cols, (ch + cap) * n), (16, 16, 18))
    d = ImageDraw.Draw(sheet)
    for i, (txt, im) in enumerate(tiles):
        x, y = (i % cols) * cw, (i // cols) * (ch + cap)
        if im:
            sheet.paste(im, (x, y + cap))
        d.text((x + 6, y + 7), txt, fill=(240, 240, 245))
    OUT.mkdir(parents=True, exist_ok=True)
    dst = OUT / f"p18_ep5_{kind}frames_sheet.png"
    sheet.save(dst)
    return dst


def main() -> None:
    c = sqlite3.connect(DB)
    try:
        first = list(c.execute("select idx,qc_status,first_frame_path from shots "
                               "where episode_id=5 order by idx"))
        vids = list(c.execute("select idx,qc_status,video_path from shots "
                              "where episode_id=5 order by idx"))
    finally:
        c.close()
    print("wrote", build(first, "first"))
    print("wrote", build(vids, "video"))


if __name__ == "__main__":
    main()