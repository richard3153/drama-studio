import json, urllib.request, time
B="http://127.0.0.1:8766"
def post(u, body=None):
    data=json.dumps(body or {}).encode()
    req=urllib.request.Request(B+u, data=data, headers={"Content-Type":"application/json"}, method="POST")
    return json.load(urllib.request.urlopen(req, timeout=180))
def get(u):
    return json.load(urllib.request.urlopen(B+u, timeout=60))
t=post("/api/episodes/5/write-script")
print("task", t)
tid=t.get("task_id") or t.get("id")
for _ in range(80):
    d=get(f"/api/tasks/{tid}")
    if d.get("status") in ("done","error","interrupted","canceled"):
        print(d.get("status"), d.get("message")); break
    time.sleep(6)
eps=get("/api/projects/18/episodes")
for e in eps:
    if e["id"]==5:
        print("LEN", len(e.get("script_text") or ""))
        print((e.get("script_text") or "")[:2500])
