import json, urllib.request
B="http://127.0.0.1:8766"
def get(u):
    return json.load(urllib.request.urlopen(B+u, timeout=60))
shots=get("/api/episodes/5/shots")
print("KEYS", sorted(shots[0].keys()))
for s in shots:
    ab=s.get("action_beats")
    n=len(ab) if isinstance(ab,list) else 1
    print(s["idx"], "dur", s.get("duration"), s.get("shot_size"), s.get("camera_move"), s.get("dir"), s.get("speed"), "beats", n, "| tr:", s.get("transition_in"))
open("_p18_shots.json","w",encoding="utf-8").write(json.dumps(shots,ensure_ascii=False,indent=1))
