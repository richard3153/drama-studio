import json, urllib.request
d=json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/5/breakdown", timeout=60))
g=d["result"]["grammar"]
print(json.dumps(g, ensure_ascii=False)[:2500])
