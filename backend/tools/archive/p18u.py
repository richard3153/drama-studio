import json, urllib.request
d=json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/tasks?limit=12", timeout=60))
for t in d if isinstance(d,list) else d.get("items",[]):
    print(t.get("id"), t.get("kind"), t.get("status"), round(float(t.get("progress") or 0),2), (t.get("message") or "")[:50])
