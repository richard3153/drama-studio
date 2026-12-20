import json
import sqlite3
import sys

sys.path.insert(0, ".")
from app.services import shot_consistency  # noqa: E402

c = sqlite3.connect("data/drama_studio.sqlite3")
rows = list(c.execute(
    "select idx,scene_no,characters_json,props_json,subject_action,state "
    "from shots where episode_id=7 order by idx"))
shots = [{"idx": r[0], "scene_no": r[1],
          "characters": json.loads(r[2] or "[]"),
          "props": json.loads(r[3] or "[]"),
          "action": r[4] or "", "state": r[5] or ""} for r in rows]
print("before", len(shots))
res = shot_consistency.apply(shots, cap=24)
print("after", len(res["shots"]))
print("offcast_fixed", res["offcast_fixed"])
print("offcast_warn", res["offcast_warn"])
print("dropped", res["dropped"])
print("freeze_fixed", res["freeze_fixed"])
for sh in res["shots"]:
    print(sh["idx"], "|", sh["action"][:70])