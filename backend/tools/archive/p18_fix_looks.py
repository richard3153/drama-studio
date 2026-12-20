# 备份 DB → 统一陈九斤服装措辞 → 全局加"单幅无拼版"负向 → s11 罗盘强调
import sqlite3, json, shutil, time, os

DB = r"data\drama_studio.sqlite3"
bak = DB + ".bak_" + time.strftime("%Y%m%d_%H%M%S")
shutil.copy2(DB, bak)
print("backup ->", bak)

OLD_TOP = "tattered dark grey hanfu top"
NEW_TOP = "worn long-sleeved grey hanfu robe reaching the knees (medium grey, clearly lighter than black, long sleeves, not a short-sleeve shirt)"
OLD_TRO = "loose black trousers"
NEW_TRO = "loose black wide-leg trousers (pure black, not grey, not skinny)"

NEG = "single continuous frame, no panel borders, no split screen, no collage, no grid lines"

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row

def patch(txt):
    if not txt:
        return txt
    t = txt.replace(OLD_TOP, NEW_TOP).replace(OLD_TRO, NEW_TRO)
    if NEG not in t and ("film still" in t or "cinematic" in t):
        t = t.rstrip().rstrip(",") + ", " + NEG
    return t

# 角色定义
for r in c.execute("select id,description,base_prompt from characters where project_id=18"):
    d = patch(r["description"] or "")
    b = patch(r["base_prompt"] or "")
    if d != (r["description"] or "") or b != (r["base_prompt"] or ""):
        c.execute("update characters set description=?,base_prompt=? where id=?", (d, b, r["id"]))
        print("character patched", r["id"])

FIELDS = ("image_prompt", "key_frame_prompt", "video_prompt", "end_frame_prompt", "char_looks_json")
n = 0
for r in c.execute("select id,idx," + ",".join(FIELDS) + " from shots where project_id=18"):
    vals = {}
    for f in FIELDS:
        old = r[f] or ""
        new = patch(old)
        if f in ("image_prompt", "key_frame_prompt") and r["idx"] == 11 and new and "compass" in new.lower():
            if "held up in his hand" not in new:
                new = new.replace(", a circular brass compass with a glass cover",
                                  ", a circular brass compass with a glass cover held up in his hand, fully visible in frame")
        if new != old:
            vals[f] = new
    if vals:
        sets = ",".join(f + "=?" for f in vals)
        c.execute("update shots set " + sets + " where id=?", list(vals.values()) + [r["id"]])
        n += 1
c.commit()
print("shots patched", n)
for r in c.execute("select idx,substr(image_prompt,1,240) from shots where project_id=18 and idx in (11,17) order by idx"):
    print(r[0], "|", r[1])
c.close()