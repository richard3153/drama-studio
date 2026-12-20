"""P19 s2 合成镜修复前后对比图（左：旧链路 3D+洞内火把；右：新链路 2D+雨夜外景）。"""
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

SH = Path("data/projects/19/shots")
PAIRS = [
    (SH / "p19_s2_first_merge_00001_.png", "修复前  #327 之前：3D 半写实 + 洞内火把 + 无雨"),
    (SH / "p19_s2_first_merge_00003_.png", "修复后  #327：2D 赛璐璐 + 暴雨外景 + 火把/油灯"),
]
CELL_W = 960
PAD, LABEL_H = 14, 40
font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 24)

imgs = []
for p, label in PAIRS:
    im = Image.open(p).convert("RGB")
    im.thumbnail((CELL_W, 10 ** 5), Image.LANCZOS)
    imgs.append((im, label))

H = max(i.height for i, _ in imgs) + LABEL_H + PAD * 2
W = sum(i.width for i, _ in imgs) + PAD * (len(imgs) + 1)
sheet = Image.new("RGB", (W, H), (16, 16, 18))
d = ImageDraw.Draw(sheet)
x = PAD
for im, label in imgs:
    sheet.paste(im, (x, PAD + LABEL_H))
    d.text((x + 4, PAD + 6), label, fill=(240, 240, 240), font=font)
    x += im.width + PAD
out = Path("../docs/screenshots/p19_s2_merge_before_after.png")
sheet.save(out)
print(out, sheet.size)