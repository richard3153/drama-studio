import json
import sqlite3
import sys

sys.path.insert(0, ".")
from app.services import shot_consistency as sc  # noqa: E402

c = sqlite3.connect("data/drama_studio.sqlite3")
rows = list(c.execute("select id,idx,characters_json,props_json,subject_action,state "
                      "from shots where episode_id=7 order by idx"))
shots = [{"idx": r[1], "characters": json.loads(r[2] or "[]"),
          "props": json.loads(r[3] or "[]"), "action": r[4] or "", "state": r[5] or "",
          "_id": r[0]} for r in rows]
fixed = sc.fix_self_vfx(shots)
print("fixed", fixed)
for sh in shots:
    c.execute("update shots set subject_action=?, state=? where id=?",
              (sh["action"], (sh["state"] or "")[:80], sh["_id"]))
c.commit()
print("patched", len(fixed))