import json, urllib.request, sqlite3
d = json.load(urllib.request.urlopen("http://127.0.0.1:8766/api/episodes/3/shots", timeout=30))
rows = d if isinstance(d, list) else d.get("items") or []
for r in rows:
    if r.get("idx") in (1, 6, 13):
        print(r["idx"], "move=", r.get("camera_move"), "dir=", r.get("camera_dir"),
              "speed=", r.get("camera_speed"), "mot=", (r.get("camera_motivation") or "")[:40])
        vp = r.get("video_prompt") or ""
        print("   has 'camera:'", "camera:" in vp, "| has 'dolly'", "dolly" in vp,
              "| has 'crane'", "crane" in vp)
        if "camera:" in vp:
            i = vp.index("camera:")
            print("   ", vp[i:i + 200])
c = sqlite3.connect(r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3")
for r in c.execute("select name, base_prompt from characters where project_id=17"):
    print("CHAR", r[0], "| has wait-artifact:", "wait eyes" in (r[1] or ""))
    if "wait" in (r[1] or ""):
        i = r[1].index("wait")
        print("   ...", r[1][max(0, i - 90):i + 40])