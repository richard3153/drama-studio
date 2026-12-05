"""单任务盯跑：进度 25 分钟不动就取消，避免再次白等一个半小时。

用法：python _watch_task.py <task_id> [stall_min] [max_hours]
日志：backend/_watch_<task_id>.log
"""
import json
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime

API = "http://127.0.0.1:8766/api"
tid = int(sys.argv[1])
stall_min = float(sys.argv[2]) if len(sys.argv) > 2 else 25.0
max_hours = float(sys.argv[3]) if len(sys.argv) > 3 else 4.0
LOG = f"_watch_{tid}.log"


def log(msg):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def get(path):
    with urllib.request.urlopen(API + path, timeout=30) as r:
        return json.load(r)


def post(path):
    req = urllib.request.Request(API + path, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read().decode()[:200]
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "ignore")[:200]


def main():
    log(f"开始盯 #{tid}（无进度上限 {stall_min:g} 分钟，总上限 {max_hours:g} 小时）")
    t0 = time.monotonic()
    last_mark = None
    last_change = time.monotonic()
    while True:
        try:
            t = get(f"/tasks/{tid}")
        except Exception as e:                       # 服务重启中：不算 stall
            log(f"查询失败：{e}（继续等）")
            time.sleep(60)
            last_change = time.monotonic()
            continue
        st, prog, stage = t["status"], round(t.get("progress") or 0.0, 4), (t.get("stage") or "")
        mark = (prog, stage)
        if mark != last_mark:
            log(f"{st} {prog*100:.2f}% · {stage[:80]}")
            last_mark, last_change = mark, time.monotonic()
        if st in ("done", "failed", "cancelled", "interrupted"):
            log(f"任务终态 {st}：{(t.get('error') or stage)[:200]}")
            return
        idle = (time.monotonic() - last_change) / 60.0
        if idle >= stall_min:
            code, body = post(f"/tasks/{tid}/cancel")
            log(f"⚠ {idle:.0f} 分钟无进度 → 已取消（HTTP {code} {body}）")
            return
        if (time.monotonic() - t0) / 3600.0 >= max_hours:
            log(f"到达总上限 {max_hours:g} 小时，停止盯跑（任务未取消，仍在跑）")
            return
        time.sleep(60)


main()