"""#425c 定点重出：按 shot id 逐镜出首帧（串行，每镜等待完成）。

用法：python _p47_single.py 562 563 564
日志：_single425c.log
"""
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8766/api"


def req(path, body=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(BASE + path, data=data,
                               method=method or ("POST" if data is not None else "GET"),
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=120) as f:
        return json.loads(f.read().decode())


def wait(tid, label):
    t0 = time.time()
    while True:
        t = req(f"/tasks/{tid}")
        st = t.get("status")
        print(f"[{label}] {st} {int(time.time()-t0)}s", flush=True)
        if st in ("done", "failed", "cancelled", "interrupted"):
            return st
        time.sleep(12)


def main():
    ids = [int(x) for x in sys.argv[1:]]
    for sid in ids:
        try:
            r = req(f"/shots/{sid}/frame", {})
            tid = r.get("task_id")
            print(f"shot {sid} -> task {tid}", flush=True)
            st = wait(tid, f"s{sid}")
            print(f"shot {sid} {st}", flush=True)
        except Exception as e:
            print(f"shot {sid} ERROR {e}", flush=True)
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
