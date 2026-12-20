import json, sys
from pathlib import Path
from PIL import Image, ImageDraw

root = Path(r"D:\WFMJ\drama-studio")
shots_dir = root / "backend/data/projects/18/shots"
out_dir = root / "docs/screenshots"
out_dir.mkdir(parents=True, exist_ok=True)

import urllib.request
data = json.loads(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/5/shots").read())
data.sort(key=lambda x: x["idx"])

cols, rows = 5, 4
tw, th = 480, 270
sheet = Image.new("RGB", (cols*tw, rows*(th+26)), (18,18,20))
d = ImageDraw.Draw(sheet)
for i, s in enumerate(data[:20]):
    p = s.get("first_frame_path") or ""
    cell_x, cell_y = (i % cols)*tw, (i // cols)*(th+26)
    d.text((cell_x+6, cell_y+4), f"S{s['idx']} {s.get('shot_size','')} qc={s.get('qc_status') or '-'}", fill=(230,230,230))
    if p and Path(p).exists():
        im = Image.open(p).convert("RGB")
        im.thumbnail((tw, th))
        sheet.paste(im, (cell_x, cell_y+22))
p1 = out_dir / "p18_firstframes_sheet.png"
sheet.save(p1)
print(p1, sheet.size)

def pair(a, b, name, label_a, label_b):
    ia, ib = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
    ia.thumbnail((960, 560)); ib.thumbnail((960, 560))
    h = max(ia.height, ib.height)
    cv = Image.new("RGB", (ia.width + ib.width + 12, h + 30), (18,18,20))
    dd = ImageDraw.Draw(cv)
    cv.paste(ia, (0, 26)); cv.paste(ib, (ia.width + 12, 26))
    dd.text((6, 6), label_a, fill=(255,180,120))
    dd.text((ia.width + 18, 6), label_b, fill=(150,220,255))
    out = out_dir / name
    cv.save(out)
    print(out, cv.size)

pair(shots_dir/"p18_s5_first_00002_.png", shots_dir/"p18_s5_first_00006_.png",
     "p18_s5_before_after.png", "BEFORE: modern man + LED tunnel", "AFTER: empty tomb corridor, torch + oil lamp")
pair(shots_dir/"p18_s12_first_00001_.png", shots_dir/"p18_s12_first_00003_.png",
     "p18_s12_before_after.png", "BEFORE: giant eyes on the wall", "AFTER: corpse on floor, blood pool")
