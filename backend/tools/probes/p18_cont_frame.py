"""#329 验收：抽 s13 新视频末帧，与 s14 首帧拼对比图（证明"接续尾帧"真的生效）。

为什么用"末帧 vs 下镜首帧"而不是看提示词/日志：用户投诉的是画面各演各的，
只有像素级对上才算这个问题被解决。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

FF = r"D:\WFMJ\tools\ffmpeg\bin\ffmpeg.exe"
SHOTS = Path(r"D:\WFMJ\drama-studio\backend\data\projects\18\shots")
OUT = Path(r"D:\WFMJ\drama-studio\docs\screenshots")


def last_frame(video: Path, dst: Path) -> Path:
    # -sseof 取尾部 0.35s，再取第一帧 = 可靠拿到末帧（末尾常有黑场，宁可多留一点）
    subprocess.run([FF, "-y", "-sseof", "-0.35", "-i", str(video), "-frames:v", "1",
                    "-update", "1", str(dst)], capture_output=True, check=True)
    return dst


def main() -> None:
    vid = SHOTS / "p18_s13_video_00002__lc.mp4"
    nxt = SHOTS / "p18_s14_first_00002_.png"
    old = SHOTS / "p18_s13_video_00001__lc.mp4"
    if not vid.exists():
        sys.exit(f"缺视频 {vid}")
    a = last_frame(vid, SHOTS / "_s13_new_last.png")
    b = last_frame(old, SHOTS / "_s13_old_last.png")
    imgs = [("s13 新片末帧（接 s14 首帧）", Image.open(a)), ("s14 首帧（下一镜）", Image.open(nxt)),
            ("s13 旧片末帧（修前）", Image.open(b))]
    w = 640
    tiles = []
    for cap, im in imgs:
        r = im.convert("RGB")
        r = r.resize((w, int(r.height * w / r.width)), Image.LANCZOS)
        tiles.append((cap, r))
    h = max(t[1].height for t in tiles)
    sheet = Image.new("RGB", (w * len(tiles), h + 30), (18, 18, 20))
    d = ImageDraw.Draw(sheet)
    for i, (cap, im) in enumerate(tiles):
        sheet.paste(im, (i * w, 30))
        d.text((i * w + 8, 9), cap, fill=(230, 230, 235))
    dst = OUT / "p18_s13_cont_endframe.png"
    sheet.save(dst)
    print("wrote", dst, sheet.size)


if __name__ == "__main__":
    main()