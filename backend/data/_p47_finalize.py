# -*- coding: utf-8 -*-
"""#425 步骤 2 收尾：重建剪辑工程 → 渲染 → 导成片 → 抽帧。

用法：python _p47_finalize.py
前提：22 镜视频已出齐（batch_videos 完成）。
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import _p47_post as P  # noqa: E402

BASE = r"D:\WFMJ\drama-studio"
EID = 135
LOG = os.path.join(BASE, "_finalize425.log")


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        f.flush()


def wait(tid, tag, timeout=3600):
    t0 = time.time()
    last = None
    while True:
        t = P.req("/api/tasks/%d" % tid)
        line = "%.3f %s" % (float(t.get("progress") or 0), (t.get("stage") or "")[:70])
        if line != last:
            log("%s task%d %s" % (tag, tid, line))
        last = line
        st = t.get("status")
        if st in ("done", "error", "failed", "interrupted", "cancelled"):
            log("%s 结束 %s %s" % (tag, st, (t.get("error") or "")[:200]))
            return st, t
        if time.time() - t0 > timeout:
            log("%s 超时" % tag)
            return "timeout", t
        time.sleep(15)


def main():
    # 1) 先删旧剪辑工程，让 /edl 按当前 25 镜重建
    edl = os.path.join(BASE, "backend", "data", "projects", "47", "edit", "ep135.json")
    if os.path.isfile(edl):
        os.replace(edl, edl + ".old18.json")
        log("旧剪辑工程已改名 ep135.json.old18.json")
    doc = P.req("/api/episodes/%d/edl" % EID)
    clips = doc.get("clips") or []
    log("重建剪辑工程：%d 段，时长 %s" % (len(clips), (doc.get("_timeline") or {}).get("duration")))

    # 2) 渲染剪辑版（内部产出 final_ep135_edit.mp4，含转场/字幕/BGM）
    out = P.req("/api/episodes/%d/edl/render" % EID, {})
    tid = out.get("task_id")
    log("render -> task %s" % tid)
    st, _ = wait(tid, "render")
    if st != "done":
        log("渲染未成功，后续直接走分镜拼接路径")

    # 3) 导出成片
    out = P.req("/api/episodes/%d/export-final" % EID, {})
    tid = out.get("task_id")
    log("export -> task %s" % tid)
    st, t = wait(tid, "export", timeout=1800)
    log("导出结果 %s" % json.dumps(t.get("result") or {}, ensure_ascii=False)[:300])


if __name__ == "__main__":
    main()
