"""#425c 定点取证/落库：对现有 ep135 分镜跑一遍「贴脸镜换机位」，看改几镜、改成什么。

用法：python _p47_facevar.py [--apply]
--apply 才写库（image_prompt / camera_angle / qc_note），否则只打印。
"""
import json
import sqlite3
import sys
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "drama_studio.sqlite3")
sys.path.insert(0, os.path.dirname(HERE))

from app.services import script_service as ss  # noqa: E402

EID = int(os.environ.get("EID", "135"))
apply = "--apply" in sys.argv

con = sqlite3.connect(DB)
con.row_factory = sqlite3.Row
rows = con.execute(
    "select idx, scene_no, scene_name, shot_size, camera_angle, characters_json, "
    "image_prompt, qc_note, card_kind from shots where episode_id=? order by idx", (EID,)
).fetchall()

shots = []
for r in rows:
    d = dict(r)
    try:
        d["characters"] = json.loads(d.pop("characters_json") or "[]")
    except Exception:
        d["characters"] = []
    shots.append(d)

before = {s["idx"]: (s["shot_size"], s["camera_angle"], s["image_prompt"]) for s in shots}
n = ss._vary_face_framing(shots)
print(f"改动 {n} 镜 / 共 {len(shots)} 镜\n")
for s in shots:
    b = before[s["idx"]]
    if (s["camera_angle"], s["image_prompt"]) == (b[1], b[2]):
        continue
    print(f"s{s['idx']} {s['shot_size']} {b[1]} -> {s['camera_angle']}")
    old80 = (b[2] or "")[:80]
    print(f"   old: {old80}")
    print(f"   new: {(s['image_prompt'] or '')[:80]}")

if apply and n:
    cur = con.cursor()
    for s in shots:
        b = before[s["idx"]]
        if (s["camera_angle"], s["image_prompt"]) == (b[1], b[2]):
            continue
        cur.execute(
            "update shots set image_prompt=?, camera_angle=?, qc_note=? where episode_id=? and idx=?",
            (s["image_prompt"], s["camera_angle"], s["qc_note"], EID, s["idx"]),
        )
    con.commit()
    print(f"\n已写库 {n} 镜（episode {EID}）")
