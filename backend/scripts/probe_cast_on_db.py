"""用真实库里的角色跑一遍"原型合并"（只读，不写库、不出图）。

跑法（在 backend 目录下）：
  .venv\Scripts\python.exe scripts\probe_cast_on_db.py 45
输出每个角色的：命中原型、face 前 90 字、合并后 face 前 90 字、是否被改动。
"""
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services import cast_templates as ct          # noqa: E402
from app.services.script_service import sanitize_asset_slots  # noqa: E402

pid = int(sys.argv[1]) if len(sys.argv) > 1 else 45
db = sqlite3.connect(str(ROOT / "data" / "drama_studio.sqlite3"))
rows = db.execute("select id,name,description,prompt_json from characters where project_id=?",
                  (pid,)).fetchall()
print(f"项目 {pid}：{len(rows)} 个角色\n")
for cid, name, desc, pj in rows:
    slots = json.loads(pj or "{}")
    text = f"{name} {desc or ''}"
    after, key = ct.harmonize(slots, text)
    print(f"#{cid} {name}")
    print(f"  命中原型 : {key or '（无）'}   平均脸判定: {ct.is_plain_face(slots.get('face',''))}")
    print(f"  face 前  : {(slots.get('face') or '（空）')[:110]}")
    print(f"  face 后  : {(after.get('face') or '（空）')[:110]}")
    changed = [k for k in after if str(after.get(k)) != str(slots.get(k))]
    print(f"  变动槽位 : {changed or '无'}")
    print(f"  makeup   : {(after.get('makeup') or '（空）')[:80]}")
    print()

# 槽位清洗入口的端到端（纯函数，不进库）
demo = {"identity": "female, twenties, poor disciple",
        "face": "oval face, black eyes, straight nose",
        "hair": "black hair, tied back"}
out = sanitize_asset_slots("character", dict(demo), evidence="小师妹 青云宗 外门弟子")
print("=== sanitize_asset_slots 端到端（小师妹）===")
print("face :", out.get("face"))
print("makeup:", out.get("makeup"))
