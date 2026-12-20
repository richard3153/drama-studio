# ep5 整集视频重跑（提速档 vid_wan21_480p）→ export-final
import sqlite3, json, time, urllib.request

API = "http://127.0.0.1:8766"
LOG = r"data\projects\18\_rerun_videos2.log"
MODEL = "vid_wan21_480p"

def log(msg):
    line = time.strftime("%H:%M:%S ") + str(msg)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def post(path, body=None):
    req = urllib.request.Request(API + path, data=json.dumps(body or {}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=60).read().decode())

def get(path):
    return json.loads(urllib.request.urlopen(API + path, timeout=60).read().decode())

def wait_task(tid, label, poll=45):
    t0 = time.time()
    while True:
        d = get(f"/api/tasks/{tid}")
        st = d.get("status")
        log(f"  [{label}] {st} {round(float(d.get('progress') or 0),2)} {d.get('stage')}")
        if st in ("done", "failed", "cancelled"):
            return st
        if time.time() - t0 > 8 * 3600:
            return "timeout"
        time.sleep(poll)

r = post("/api/episodes/5/batch-videos", {"with_end_frame": True, "model_key": MODEL})
tid = r["task_id"]
log(f"batch_videos task={tid} model={MODEL}")
st = wait_task(tid, "videos", poll=60)
log(f"视频批次结束：{st}")

r2 = post("/api/episodes/5/export-final", {})
tid2 = r2.get("task_id") or (r2.get("task") or {}).get("id")
log(f"export-final task={tid2}")
if tid2:
    log("成片结束：%s" % wait_task(tid2, "export", poll=20))

c = sqlite3.connect(r"data\drama_studio.sqlite3")
for row in c.execute("select idx,video_path from shots where episode_id=5 order by idx"):
    log(f"  s{row[0]} video={'OK' if row[1] else '缺'} {row[1] or ''}")
c.close()
log("全部完成")