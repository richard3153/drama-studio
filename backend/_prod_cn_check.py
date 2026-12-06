"""生产链路复检：走 HTTP 接口跑首帧，确认 _gen_frame + _cn_plan 全链正常。

用法：python _prod_cn_check.py <shot_id> [cn_mode] [cn_depth]
不传 cn_mode 时走服务端默认（depth）。
"""
import json
import sqlite3
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8766"
DB = "data/drama_studio.sqlite3"


def shot_row(sid):
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "select id, idx, project_id, shot_size, characters_json, first_frame_path "
        "from shots where id=?", (sid,)).fetchone()
    con.close()
    return dict(row) if row else {}


def post(path, body):
    req = urllib.request.Request(
        BASE + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=60) as r:
        return json.load(r)


def main():
    sid = int(sys.argv[1])
    body = {"frame_type": "first"}
    if len(sys.argv) > 2 and sys.argv[2]:
        body["cn_mode"] = sys.argv[2]
    if len(sys.argv) > 3:
        body["cn_depth"] = float(sys.argv[3])
    shot = shot_row(sid)
    if not shot:
        print(f"shot {sid} 不存在")
        return
    print(f"shot {sid} idx={shot.get('idx')} size={shot.get('shot_size')} "
          f"chars={shot.get('characters_json')}")
    print("old first:", shot.get("first_frame_path"))
    res = post(f"/api/shots/{sid}/frame", body)
    tid = res.get("task_id") or res.get("id")
    print("task:", tid, res)

    last = None
    t0 = time.time()
    while True:
        t = get(f"/api/tasks/{tid}")
        st, pr, stage = t.get("status"), t.get("progress"), t.get("stage")
        line = f"{st} {pr}% {stage}"
        if line != last:
            print(f"[{int(time.time()-t0):>4}s] {line}")
            last = line
        if st in ("done", "failed", "cancelled", "interrupted"):
            if t.get("error"):
                print("error:", t["error"])
            print("result:", json.dumps(t.get("result_json"), ensure_ascii=False)[:600])
            break
        if time.time() - t0 > 900:
            print("timeout 900s")
            break
        time.sleep(3)

    shot2 = shot_row(sid)
    print("new first:", shot2.get("first_frame_path"))


if __name__ == "__main__":
    main()