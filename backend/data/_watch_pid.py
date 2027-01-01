# -*- coding: utf-8 -*-
"""盯一个已提交的 ComfyUI prompt_id：采样显存 + 等它结束，落成和探针一致的 JSON。

【#429k4 现场】探针在长任务上会静默消失（native 崩溃），与其反复重跑整条，
不如把"已经提交出去的那个任务"单独盯住——数据一样，成本低一个数量级。

用法：python _watch_pid.py <prompt_id> <tag> <length> <steps> <wf>
"""
import json
import os
import statistics
import sys
import time
import urllib.request

COMFY = "http://127.0.0.1:8188"
OUT = os.path.dirname(os.path.abspath(__file__))


def _get(path: str, t: float = 10.0):
    return json.load(urllib.request.urlopen(f"{COMFY}{path}", timeout=t))


def main() -> None:
    pid, tag = sys.argv[1], sys.argv[2]
    length = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    steps = int(sys.argv[4]) if len(sys.argv) > 4 else 0
    wf = sys.argv[5] if len(sys.argv) > 5 else "r2v"
    t0 = time.time()
    samples, series, done, err = [], [], None, ""
    while True:
        try:
            st = _get("/system_stats", 8)
            v = st["devices"][0]["vram_free"] / 1024 ** 3
            samples.append(v)
            if len(samples) % 5 == 1:
                series.append(round(v, 2))
        except Exception:
            pass
        try:
            h = _get(f"/history/{pid}", 10)
        except Exception:
            h = {}
        if pid in h:
            s = h[pid].get("status") or {}
            if s.get("completed") or s.get("status_str") == "success":
                done = "success"
                break
            if s.get("status_str") == "error":
                done = "error"
                err = json.dumps(s)[:900]
                break
        if time.time() - t0 > 5400:
            done = "timeout"
            break
        time.sleep(2)

    # 用 ComfyUI 自己的时间戳算耗时（更准，去掉探针启动开销）
    secs = round(time.time() - t0, 1)
    try:
        h = _get(f"/history/{pid}", 15)
        msgs = {m[0]: m[1].get("timestamp") for m in ((h[pid]["status"].get("messages")) or [])}
        a, b = msgs.get("execution_start"), msgs.get("execution_success")
        if a and b:
            secs = round((b - a) / 1000, 1)
    except Exception:
        pass

    prof = {}
    try:
        s = _get("/system_stats", 8)
        prof = {"profile": "headroom", "headroom_gb": 0.5,
                "launch_args": [x for x in (s["system"].get("argv") or []) if "vram" in x]}
    except Exception:
        pass
    res = {"tag": tag, "workflow": wf, "profile": prof.get("profile"),
           "headroom_gb": prof.get("headroom_gb"),
           "launch_args": prof.get("launch_args") or [],
           "size": [768, 1344], "length": length, "steps": steps,
           "seconds": secs, "result": done, "error": err,
           "free_min_gb": round(min(samples), 2) if samples else None,
           "free_avg_gb": round(statistics.mean(samples), 2) if samples else None,
           "samples": len(samples), "series_gb": series,
           "measured_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    p = os.path.join(OUT, f"_ab429k_video_{tag}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    sys.stdout.flush()
    os._exit(0)


if __name__ == "__main__":
    main()
