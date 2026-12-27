"""Qwen4-35B-A3B 生产链路试跑（临时项目，跑完删）。

只做三件事：把 script/breakdown 面板钉到 qwen4-probe:temp → 建临时项目 →
大纲 / 剧本 / 拆解 全走一遍 → 把结果与错误落盘 → 把面板恢复原值。
"""
from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8766/api"
MODEL = "qwen4-probe:temp"
BACKEND = Path(r"D:\WFMJ\drama-studio\backend")
SETTINGS = BACKEND / "data" / "settings.yaml"
OUT = BACKEND / "data" / "qwen4_e2e.json"


def req(method: str, path: str, body: dict | None = None, timeout=120):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def wait_task(tid: str, timeout=1800):
    t0 = time.time()
    while time.time() - t0 < timeout:
        t = req("GET", f"/tasks/{tid}")
        if t.get("status") in ("done", "error", "failed", "ok", "interrupted"):
            return t
        time.sleep(5)
    return {"status": "timeout"}


def main():
    shutil.copy(SETTINGS, SETTINGS.with_suffix(".yaml.qwen4bak"))
    log = {"ts": time.strftime("%Y-%m-%d %H:%M"), "model": MODEL}
    req("PUT", "/settings", {"llm": {"script_model": MODEL, "breakdown_model": MODEL}})
    sv = req("GET", "/settings")
    log["settings_llm"] = sv.get("llm")
    print("pinned:", json.dumps(log["settings_llm"], ensure_ascii=False))

    p = req("POST", "/projects", {"name": f"qwen4probe-{int(time.time()) % 1000}",
                                 "description": "Qwen4 生产链路试跑",
                                 "style_preset": "photoreal"})
    pid = p.get("id") or p.get("project_id")
    log["project"] = {"id": pid, "raw": p}
    print("project", pid)

    try:
        t = req("POST", f"/projects/{pid}/outline",
                {"idea": "外卖骑手陈默每晚 23:40 收到同一笔无人接听的订单，地址指向三年前姐姐失踪的老楼。",
                 "num_episodes": 6, "genre": "悬疑"})
        tid = t.get("task_id")
        print("outline task", tid)
        r = wait_task(tid)
        log["outline_task"] = r
        print("outline:", r.get("status"), str(r.get("result"))[:120])

        eps = req("GET", f"/projects/{pid}/episodes")
        eps = eps.get("episodes") if isinstance(eps, dict) else eps
        log["episodes"] = eps
        if not eps:
            raise RuntimeError("没有分集")
        eid = eps[0]["id"]

        t = req("POST", f"/episodes/{eid}/write-script", {})
        tid = t.get("task_id")
        print("script task", tid)
        r = wait_task(tid, timeout=2400)
        log["script_task"] = r
        print("script:", r.get("status"))

        t = req("POST", f"/episodes/{eid}/breakdown", {})
        tid = t.get("task_id")
        print("breakdown task", tid)
        r = wait_task(tid, timeout=3600)
        log["breakdown_task"] = r
        print("breakdown:", r.get("status"))
        bd = req("GET", f"/episodes/{eid}/breakdown")
        log["breakdown"] = bd
    finally:
        OUT.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        shutil.copy(SETTINGS.with_suffix(".yaml.qwen4bak"), SETTINGS)
        print("settings restored; log →", OUT)


if __name__ == "__main__":
    main()