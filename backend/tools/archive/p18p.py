import json, urllib.request, time
B="http://127.0.0.1:8766"
def get(u):
    return json.load(urllib.request.urlopen(B+u, timeout=60))
def post(u, body=None):
    req=urllib.request.Request(B+u, data=json.dumps(body or {}).encode(), headers={"Content-Type":"application/json"}, method="POST")
    return json.load(urllib.request.urlopen(req, timeout=900))
d=get("/api/episodes/5/breakdown")
cand=d["result"]["candidates"]
body={"characters":cand.get("characters",[]),"scenes":cand.get("scenes",[]),
      "props":cand.get("props",[]),"generate_images":True}
r=post("/api/projects/18/confirm-candidates", body)
print(json.dumps({k:(v if not isinstance(v,list) else v[:12]) for k,v in r.items()}, ensure_ascii=False)[:2000])
