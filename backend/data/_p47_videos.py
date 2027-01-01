# -*- coding: utf-8 -*-
"""批量出视频（#425 步骤 2）：body 从 _videos_body.json 读，日志 _videos425.log。"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _p47_post as P  # noqa: E402

BASE = r"D:\WFMJ\drama-studio"
body = json.load(open(os.path.join(BASE, "_videos_body.json"), encoding="utf-8-sig"))
with open(os.path.join(BASE, "_videos425.log"), "a", encoding="utf-8") as f:
    out = P.req("/api/episodes/135/batch-videos", body)
    f.write("start -> %s\n" % json.dumps(out, ensure_ascii=False))
    f.flush()
    tid = out.get("task_id")
    if not tid:
        print("no task_id")
        raise SystemExit(1)
    last = None
    while True:
        t = P.req("/api/tasks/%d" % tid)
        line = "%.3f %s" % (float(t.get("progress") or 0), (t.get("stage") or "")[:70])
        if line != last:
            f.write("%s task%d %s\n" % (time.strftime("%H:%M:%S"), tid, line))
            f.flush()
        last = line
        if t.get("status") in ("done", "error", "failed", "interrupted", "cancelled"):
            f.write("end: %s %s\n" % (t.get("status"), (t.get("error") or "")[:300]))
            f.flush()
            break
        time.sleep(20)
