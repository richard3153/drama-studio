import json, urllib.request
d=json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/5/breakdown", timeout=60))
print(list(d.keys()))
for k in ("characters","scenes","props"):
    v=d.get(k) or []
    print(k, len(v))
    for x in v:
        print("   ", x.get("name"), "|", (x.get("description") or "")[:40], "| slots", len(json.dumps(x.get("slots") or {}, ensure_ascii=False)))
