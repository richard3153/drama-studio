"""#330 P18 ep5 整集重跑流水线（无人值守）。

1. 等 task 1989（batch-frames redo）跑完；
2. 备份并清空 video_path / end_frame_path（让 batch-videos 重新出片）；
3. POST batch-videos → 等完成；
4. POST export-final → 等完成；
5. 把每镜首帧/视频/质检状态打到日志里。

用法：backend\\.venv\\Scripts\\python.exe _p18_rerun_pipeline.py
日志：backend\\data\\projects\\18\\_rerun.log（追加写，带时间戳）
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(r"D:\WFMJ\drama-studio\backend")
DB = BASE / "data" / "drama_studio.sqlite3"
LOG = BASE / "data" / "projects" / "18" / "_rerun.log"
API = "http://127.0.0.1:8766"


def log(msg: str) -> None:
    line = f"[{datetime.now():%H:%M:%S}] {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(API + path, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode("utf-8"))


def task_row(tid: int):
    c = sqlite3.connect(DB)
    try:
        r = list(c.execute("select id,status,progress,stage,error from tasks where id=?", (tid,)))
        return r[0] if r else None
    finally:
        c.close()


def wait_task(tid: int, label: str, poll: int = 60, timeout_h: float = 6.0) -> bool:
    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout_h * 3600:
        row = task_row(tid)
        if not row:
            log(f"{label}: task {tid} 不存在")
            return False
        _id, status, prog, stage, err = row
        if stage and stage != last:
            last = stage
            log(f"{label}: {prog:.2f} {stage}")
        if status in ("done", "completed"):
            log(f"{label}: done（{(time.time()-t0)/60:.1f} 分钟）")
            return True
        if status in ("failed", "cancelled"):
            log(f"{label}: {status} err={err}")
            return False
        time.sleep(poll)
    log(f"{label}: 超时 {timeout_h}h 未完成")
    return False


def main() -> None:
    log("=== #330 开始 ===")
    if not wait_task(1989, "首帧(1989)"):
        log("首帧批次失败，终止")
        return

    log("清空 video_path / end_frame_path")
    r = subprocess.run([str(BASE / ".venv" / "Scripts" / "python.exe"),
                        str(BASE / "_p18_reset_videos.py")],
                       capture_output=True, text=True, encoding="utf-8", cwd=str(BASE))
    log((r.stdout or "").strip() or (r.stderr or "").strip())

    tid = post("/api/episodes/5/batch-videos", {"with_end_frame": True})["task_id"]
    log(f"批量视频 task={tid}")
    if not wait_task(tid, f"视频({tid})", poll=90, timeout_h=5.0):
        log("视频批次失败，终止")
        return

    tid2 = post("/api/episodes/5/export-final", {})["task_id"]
    log(f"成片 task={tid2}")
    wait_task(tid2, f"成片({tid2})", poll=30, timeout_h=1.0)

    c = sqlite3.connect(DB)
    try:
        for r in c.execute("select idx,qc_status,substr(video_path,-30),needs_end_frame,"
                           "substr(subject_action,1,24) from shots where episode_id=5 order by idx"):
            log("  s%-2s qc=%-4s vid=%-30s end=%s %s" % r)
        for r in c.execute("select id,status,result_json from tasks where type='stitch' order by id desc limit 1"):
            log(f"  成片: {r}")
    finally:
        c.close()
    log("=== #330 结束 ===")


if __name__ == "__main__":
    sys.exit(main())