import json, urllib.request, time
B="http://127.0.0.1:8766"
def get(u): return json.load(urllib.request.urlopen(B+u, timeout=60))
for _ in range(50):
    d=get("/api/tasks?limit=8")
    rows=d if isinstance(d,list) else d.get("items",[])
    st={t.get("id"):t.get("status") for t in rows if (t.get("id") or 0)>=1918}
    print(st, flush=True)
    if st and all(v in ("done","error","failed","interrupted","canceled") for v in st.values()):
        break
    time.sleep(20)
