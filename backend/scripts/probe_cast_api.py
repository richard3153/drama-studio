"""端到端验证 POST /api/characters/{cid}/cast-template（改库前先快照，验证后还原）。

只对指定角色做一次"保底套用"，打印 key/face/base_prompt 片段，然后恢复原值。
"""
import json
import sqlite3
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CID = int(sys.argv[1]) if len(sys.argv) > 1 else 13
DB = ROOT / "data" / "drama_studio.sqlite3"

db = sqlite3.connect(str(DB))
old = db.execute("select prompt_json, base_prompt from characters where id=?", (CID,)).fetchone()
if old is None:
    sys.exit(f"角色 {CID} 不存在")
print("快照已取，prompt_json 长度", len(old[0] or ""))

body = json.dumps({"key": "", "force": False, "rebuild_prompt": True}).encode()
req = urllib.request.Request(f"http://127.0.0.1:8766/api/characters/{CID}/cast-template",
                             data=body, headers={"Content-Type": "application/json"},
                             method="POST")
try:
    with urllib.request.urlopen(req, timeout=60) as r:
        res = json.loads(r.read())
    print("HTTP 200  key =", res.get("key"), " name =", res.get("name"))
    print("face :", (res["slots"].get("face") or "")[:130])
    print("makeup:", (res["slots"].get("makeup") or "")[:80])
    print("base_prompt :", (res.get("base_prompt") or "")[:220])
finally:
    db.execute("update characters set prompt_json=?, base_prompt=? where id=?", (old[0], old[1], CID))
    db.commit()
    db.close()
    print("\n已还原角色", CID, "的原槽位与原提示词")
