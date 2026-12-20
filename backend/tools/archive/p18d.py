import json, urllib.request, time
B="http://127.0.0.1:8766"
def post(u, body=None):
    data=json.dumps(body or {}).encode()
    req=urllib.request.Request(B+u, data=data, headers={"Content-Type":"application/json"}, method="POST")
    return json.load(urllib.request.urlopen(req, timeout=180))
def get(u):
    return json.load(urllib.request.urlopen(B+u, timeout=60))
t=post("/api/episodes/5/breakdown", {})
print("task", t)
tid=t.get("task_id") or t.get("id")
for _ in range(150):
    d=get(f"/api/tasks/{tid}")
    if d.get("status") in ("done","error","interrupted","canceled"):
        print(d.get("status"), (d.get("message") or "")[:300]); break
    time.sleep(8)
shots=get("/api/episodes/5/shots")
print("SHOTS", len(shots))
for s in shots:
    print(s["idx"], s.get("shot_size"), s.get("camera_move"), s.get("dir"), "|", (s.get("action_beats") or "")[:80].replace("\n"," "))
