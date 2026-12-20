# ep5 整集视频重跑：备份并清空 video_path → batch-videos(with_end_frame) → export-final
import sqlite3, json, time, urllib.request, sys

DB = r"data\drama_studio.sqlite3"
API = "http://127.0.0.1:8766"
LOG = r"data\projects\18\_rerun_videos.log"

def log(msg):
    line = time.strftime("%H:%M:%S ") + str(msg)
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")

def post(path, body=None):
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(API + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=60).read().decode())

def get(path):
    return json.loads(urllib.request.urlopen(API + path, timeout=60).read().decode())

def task(tid):
    d = get(f"/api/tasks/{tid}")
    return d

def wait_task(tid, label, poll=30):
    t0 = time.time()
    while True:
        d = task(tid)
        st = d.get("status")
        log(f"  [{label}] {st} {round(float(d.get('progress') or 0),2)} {d.get('stage')}")
        if st in ("done", "failed", "cancelled"):
            return st
        if time.time() - t0 > 6 * 3600:
            log("  超时放弃")
            return "timeout"
        time.sleep(poll)

# 1) 备份并清空 video_path / end_frame_path
c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
rows = c.execute("select id,idx,video_path,end_frame_path from shots where episode_id=5").fetchall()
bak = {str(r["idx"]): {"video_path": r["video_path"], "end_frame_path": r["end_frame_path"]} for r in rows}
bpath = r"data\projects\18\_video_paths_backup_%d.json" % int(time.time())
with open(bpath, "w", encoding="utf-8") as f:
    json.dump(bak, f, ensure_ascii=False, indent=1)
c.execute("update shots set video_path='', end_frame_path='' where episode_id=5")
c.commit()
log(f"已备份 {bpath}，清空 20 镜 video_path")
c.close()

# 2) 批量视频
r = post("/api/episodes/5/batch-videos", {"with_end_frame": True})
tid = r["task_id"]
log(f"batch_videos task={tid}")
st = wait_task(tid, "videos", poll=60)
log(f"视频批次结束：{st}")

# 3) 成片
r2 = post("/api/episodes/5/export-final", {})
tid2 = r2.get("task_id") or r2.get("task", {}).get("id")
log(f"export-final task={tid2}")
if tid2:
    st2 = wait_task(tid2, "export", poll=20)
    log(f"成片结束：{st2}")

# 4) 逐镜状态
c = sqlite3.connect(DB)
for row in c.execute("select idx,video_path,length(coalesce(video_path,'')) from shots where episode_id=5 order by idx"):
    log(f"  s{row[0]} video={'OK' if row[1] else '缺'} {row[1] or ''}")
c.close()
log("全部完成")