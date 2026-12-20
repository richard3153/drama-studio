"""P19 首帧联系表：5 列 × 5 行，每格左上角标镜号。临时脚本，不入库。"""
import sqlite3
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

DB = "data/drama_studio.sqlite3"
OUT = Path("../docs/screenshots/p19_firstframes_sheet.png")
CELL_W, CELL_H, PAD, LABEL_H = 480, 274, 8, 26
COLS = 5

c = sqlite3.connect(DB)
rows = [(idx, p, st) for idx, p, st in c.execute(
    "select idx, first_frame_path, qc_status from shots where episode_id=7 order by idx")]
rows = [(i, p, s) for i, p, s in rows if p and Path(p).exists()]
ROWS = (len(rows) + COLS - 1) // COLS

W = COLS * (CELL_W + PAD) + PAD
H = ROWS * (CELL_H + LABEL_H + PAD) + PAD
sheet = Image.new("RGB", (W, H), (18, 18, 20))
draw = ImageDraw.Draw(sheet)
try:
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 17)
except Exception:
    font = ImageFont.load_default()

for k, (idx, p, st) in enumerate(rows):
    r, col = divmod(k, COLS)
    x = PAD + col * (CELL_W + PAD)
    y = PAD + r * (CELL_H + LABEL_H + PAD)
    try:
        with Image.open(p) as im:
            im = im.convert("RGB")
            im.thumbnail((CELL_W, CELL_H), Image.LANCZOS)
            sheet.paste(im, (x + (CELL_W - im.width) // 2, y + (CELL_H - im.height) // 2))
    except Exception as e:
        draw.text((x + 8, y + 8), f"ERR {e}", fill=(255, 80, 80), font=font)
    tag = f"s{idx}  {st or '-'}"
    color = (120, 230, 150) if st == "pass" else ((255, 190, 90) if st == "fail" else (170, 170, 170))
    draw.text((x + 6, y + CELL_H + 3), tag, fill=color, font=font)

OUT.parent.mkdir(parents=True, exist_ok=True)
sheet.save(OUT)
print(OUT, sheet.size, "frames:", len(rows))