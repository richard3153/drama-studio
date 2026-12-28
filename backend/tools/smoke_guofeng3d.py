"""3D 国风（guofeng_3d）全链路冒烟：建项目 → 大纲 → 本集剧本 → 拆解。

只做「文字三段」，出图/出视频另跑（GPU 是串行的，分开跑便于中途止损）。
用法：
    python -m tools.smoke_guofeng3d            # 全跑
    python -m tools.smoke_guofeng3d --resume   # 复用已有项目，从缺的环节续跑

产物：`data/smoke_p31.json`（每一步的状态、耗时、拆解摘要），以及终端日志。
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8766/api"
OUT = Path(__file__).resolve().parent.parent / "data" / "smoke_p31.json"
NAME = "冒烟P31-3D国风-仙侠"
IDEA = ("仙门最末等的烧火杂役阿沅，捡到半枚被雷劈裂的旧铜镜。镜里封着一位只会说反话的山神，"
        "他说镜碎之日、天门开时，要她替自己走一趟不该走的路。第一集：阿沅在灶房被师兄诬陷偷丹，"
        "罚上后山砍柴；暴雨夜她在崖洞躲雨，铜镜自行发烫，映出二十年前山门血案的半张脸。")


def req(method: str, path: str, body: dict | None = None, timeout: int = 120):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else {}


def wait_task(tid, timeout=3600, tag=""):
    t0 = time.time()
    while time.time() - t0 < timeout:
        t = req("GET", f"/tasks/{tid}")
        st = t.get("status")
        if st in ("done", "error", "failed", "ok", "interrupted"):
            print(f"  [{tag}] {st}  {round(time.time()-t0)}s  {str(t.get('message') or '')[:120]}")
            return t
        time.sleep(5)
    print(f"  [{tag}] timeout")
    return {"status": "timeout"}


def find_project(name):
    items = req("GET", "/projects")
    items = items.get("projects") if isinstance(items, dict) else items
    return next((p for p in items if p.get("name") == name), None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    log = {"ts": time.strftime("%Y-%m-%d %H:%M"), "name": NAME}
    p = find_project(NAME) if args.resume else None
    if not p:
        p = req("POST", "/projects", {"name": NAME, "description": "冒烟：3D国风动画风格，仙侠，1 集",
                                      "aspect_ratio": "9:16", "style_preset": "guofeng_3d",
                                      "genre": "xuanhuan_xianxia"})
        print("project", p["id"], p["style_preset"], p["genre"])
    pid = p["id"]
    log["project"] = p

    eps = req("GET", f"/projects/{pid}/episodes")
    eps = eps.get("episodes") if isinstance(eps, dict) else eps

    if not eps:
        t = req("POST", f"/projects/{pid}/outline",
                {"idea": IDEA, "num_episodes": 1, "genre": "玄幻仙侠"})
        print("outline task", t["task_id"])
        log["outline"] = wait_task(t["task_id"], 1800, "outline")
        eps = req("GET", f"/projects/{pid}/episodes")
        eps = eps.get("episodes") if isinstance(eps, dict) else eps
    eid = eps[0]["id"]
    log["episode"] = {"id": eid, "idx": eps[0]["idx"], "title": eps[0]["title"]}

    if not (eps[0].get("script_text") or "").strip():
        t = req("POST", f"/episodes/{eid}/write-script", {})
        print("script task", t["task_id"])
        log["script"] = wait_task(t["task_id"], 2400, "script")
        eps = req("GET", f"/projects/{pid}/episodes")
        eps = eps.get("episodes") if isinstance(eps, dict) else eps

    bd = req("GET", f"/episodes/{eid}/breakdown")
    shots = bd.get("shots") if isinstance(bd, dict) else bd
    if not shots:
        t = req("POST", f"/episodes/{eid}/breakdown", {})
        print("breakdown task", t["task_id"])
        log["breakdown"] = wait_task(t["task_id"], 3600, "breakdown")
        bd = req("GET", f"/episodes/{eid}/breakdown")
        shots = bd.get("shots") if isinstance(bd, dict) else bd

    ep = eps[0] if eps else {}
    log["script_chars"] = len((ep.get("script_text") or ""))
    log["script_head"] = (ep.get("script_text") or "")[:300]
    log["shot_count"] = len(shots or [])
    log["shots"] = [{"idx": s.get("idx"), "size": s.get("shot_size"), "move": s.get("movement"),
                     "dur": s.get("duration"), "brief": (s.get("brief") or "")[:60],
                     "chars": s.get("characters") or []} for s in (shots or [])]
    OUT.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"done: {len(shots or [])} shots, script {log['script_chars']} chars → {OUT}")


if __name__ == "__main__":
    main()