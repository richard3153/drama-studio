"""把 docs/scale_anchors_dimcom.csv 灌进锚库（POST /api/scale-anchors/import）并抽检。"""
import csv
import json
import pathlib
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8766"
CSV = pathlib.Path(r"D:\WFMJ\drama-studio\docs\scale_anchors_dimcom.csv")


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def post(path, payload):
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=180) as r:
        return json.loads(r.read().decode("utf-8"))


rows = list(csv.DictReader(CSV.read_text(encoding="utf-8").splitlines()))
print("待导入", len(rows), "条")
out = post("/api/scale-anchors/import", {"rows": rows})
print("imported", out["imported"], "failed", out["failed"], "total", out["total"])
for e in out.get("errors") or []:
    print("  ERR", e)
print("stats", json.dumps(out["stats"], ensure_ascii=False))

for q in rows[:6]:
    key = q["zh"]
    r = get("/api/scale-anchors?q=" + urllib.parse.quote(key) + "&size=2")
    hit = [(x["zh"][0], x["lo"], x["hi"]) for x in r["items"][:2]]
    print(f"  {key:>10} -> {r['total']} 条 {hit}")