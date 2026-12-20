"""清掉 dimc_ 开头的自定义锚（上一轮 id 不稳定产生的重复），供重新导入。"""
import json
import urllib.request

BASE = "http://127.0.0.1:8766"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def delete(aid):
    req = urllib.request.Request(BASE + "/api/scale-anchors/" + aid, method="DELETE")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


items = get("/api/scale-anchors/export?fmt=json")["items"]
targets = [a for a in items if str(a.get("id", "")).startswith("dimc_")]
print("待删", len(targets), [a["id"] for a in targets])
for a in targets:
    delete(a["id"])
print("删完 total", get("/api/scale-anchors/export?fmt=json")["total"])