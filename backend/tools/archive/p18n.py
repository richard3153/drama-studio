import json, urllib.request
d=json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/5/breakdown", timeout=60))
r=d.get("result")
print(type(r))
print(json.dumps(r, ensure_ascii=False)[:3000])
