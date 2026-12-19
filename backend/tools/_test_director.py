import json, sys, io, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.services import director_pass as dp

rows = json.load(io.open(r"D:\WFMJ\drama-studio\docs\ep3_shots_dump.json", encoding="utf-8"))
for i, r in enumerate(rows, 1):
    r["idx"] = i
    r["action"] = r.pop("subject_action")
    r["characters"] = r.get("characters") or []
    r.setdefault("tod", "夜")
stats = dp.apply(rows)
print(stats)
print()
for r in rows:
    print(f'S{r["idx"]:>2} {r["shot_size"]:>3} {r["camera_move"]:>3} {r["framing_start"] or "-"}->'
          f'{r["framing_end"] or "(hold)"}  trans={r["transition_in"] or "-"}  '
          f'light={(r["light"] or "")[:34]}')
print()
print("ground S1:", [r.get("motion_ground") for r in rows if r["idx"] == 1])