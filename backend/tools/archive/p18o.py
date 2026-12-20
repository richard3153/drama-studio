import json, urllib.request
d=json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/5/breakdown", timeout=60))
r=d["result"]
print(list(r.keys()))
for k in r:
    v=r[k]
    if isinstance(v,list): print(k, "list", len(v))
    elif isinstance(v,dict): print(k, "dict", list(v.keys())[:10])
    else: print(k, "=", v)
print("CAND", json.dumps(r.get("candidates"), ensure_ascii=False)[:1500])
