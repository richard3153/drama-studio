"""新风格全链路冒烟（默认：水墨国风 guofeng_ink + 种田致富 zhongtian，3 集）。

分段跑，便于中途止损：
    python -m tools.smoke_newstyle --stage text     # 建项目 → 大纲(3集) → 每集剧本 → 每集拆解
    python -m tools.smoke_newstyle --stage assets   # 每集确认候选并批量生成资产图
    python -m tools.smoke_newstyle --stage produce  # 每集一键全流程（首帧→视频→TTS→成片）

产物：`data/smoke_newstyle.json`（每阶段状态、耗时、拆解摘要、QC 结果）。
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8766/api"
OUT = Path(__file__).resolve().parent.parent / "data" / "smoke_q2.json"

NAME = "冒烟Q2-水墨国风-种田"
STYLE = "guofeng_ink"
GENRE = "zhongtian"
ASPECT = "9:16"
NUM_EPS = 3

IDEA = (
    "八十年代浙南山村。守寡的剪纸艺人何阿婆靠卖窗花糊口，孙女禾禾跟着她学剪。"
    "禾禾发现阿婆剪的纸人会自己动——纸上剪出什么，第二天山里就应验什么。"
    "第一集：村里小学要拆了改晒谷场，禾禾偷偷剪了一张「学校不拆」的窗花贴在门楣上，"
    "第二天工作组说校舍列入文保、不拆了。"
    "第二集：镇上收山货的贩子压价收笋干，禾禾剪了一条「秤准价好」的纸鱼塞进秤盘，"
    "贩子的秤砣当场裂开，村人拿回了公道。"
    "第三集：阿婆病倒，禾禾急着剪「阿婆好起来」，一刀下去把纸人剪破了；"
    "老木匠告诉她剪纸有规矩——剪得出因果，替不了人的命。禾禾把破纸人烧给阿婆，"
    "自己端起了剪刀，替阿婆把没剪完的那张《百子图》剪完。"
)


def req(method: str, path: str, body: dict | None = None, timeout: int = 120):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"{method} {path} -> {e.code}: {detail}") from None


def wait_task(tid, timeout=7200, tag=""):
    t0 = time.time()
    last = ""
    while time.time() - t0 < timeout:
        t = req("GET", f"/tasks/{tid}")
        st = t.get("status")
        msg = str(t.get("message") or "")
        if msg != last:
            print(f"  [{tag}] {st} {round(time.time()-t0)}s {msg[:110]}")
            last = msg
        if st in ("done", "error", "failed", "ok", "interrupted", "cancelled"):
            print(f"  [{tag}] => {st}  {round(time.time()-t0)}s  {msg[:160]}")
            return t
        time.sleep(6)
    print(f"  [{tag}] TIMEOUT")
    return {"status": "timeout"}


def get_projects():
    items = req("GET", "/projects")
    return items.get("projects") if isinstance(items, dict) else items


def get_eps(pid):
    items = req("GET", f"/projects/{pid}/episodes")
    return items.get("episodes") if isinstance(items, dict) else items


def pick_items(arr):
    """对应前端 pickItems：全选，slots = 候选自身去掉 name/description/portrait_mode。"""
    out = []
    for c in arr or []:
        slots = {k: v for k, v in c.items()
                 if k not in ("name", "description", "portrait_mode", "base_prompt")}
        out.append({"name": c.get("name"), "description": c.get("description") or "",
                    "slots": slots, "base_prompt": c.get("base_prompt") or "",
                    "portrait_mode": "sheet"})
    return out


def load_log():
    if OUT.is_file():
        try:
            return json.loads(OUT.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"ts": time.strftime("%Y-%m-%d %H:%M"), "name": NAME, "style": STYLE,
            "genre": GENRE, "episodes": {}}


def save_log(log):
    OUT.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")


def ensure_project(log):
    p = next((x for x in get_projects() if x.get("name") == NAME), None)
    if not p:
        p = req("POST", "/projects", {
            "name": NAME, "description": f"冒烟：剪纸拼贴风格，种田致富，{NUM_EPS} 集",
            "aspect_ratio": ASPECT, "style_preset": STYLE, "genre": GENRE})
        print("project", p["id"], p["style_preset"], p["genre"])
    log["project"] = {"id": p["id"], "name": p["name"], "aspect": p.get("aspect_ratio"),
                      "style": p.get("style_preset"), "genre": p.get("genre")}
    return p


def bd_payload(eid):
    """`GET /episodes/{eid}/breakdown` 返回的是任务包装 {task_id,status,result}，
    真正的 shots/candidates 在 result 里（前端也是 `setBreakdown(bd.result)`）。"""
    bd = req("GET", f"/episodes/{eid}/breakdown")
    body = (bd or {}).get("result") if isinstance(bd, dict) else None
    if not isinstance(body, dict) or not body:
        body = bd if isinstance(bd, dict) else {}
    return body


def stage_text(log, pid):
    eps = get_eps(pid)
    if not eps:
        t0 = time.time()
        t = req("POST", f"/projects/{pid}/outline",
                {"idea": IDEA, "num_episodes": NUM_EPS, "genre": "种田致富"})
        r = wait_task(t["task_id"], 3600, "outline")
        log["outline"] = {"status": r.get("status"), "secs": round(time.time() - t0),
                          "error": r.get("error")}
        save_log(log)
        eps = get_eps(pid)
    print(f"episodes: {len(eps)}")
    for ep in eps:
        eid = ep["id"]
        key = str(ep.get("idx"))
        slot = log["episodes"].setdefault(key, {"id": eid, "title": ep.get("title")})
        slot["title"] = ep.get("title")

        ep_now = next((e for e in get_eps(pid) if e["id"] == eid), ep)
        if not (ep_now.get("script_text") or "").strip():
            t0 = time.time()
            t = req("POST", f"/episodes/{eid}/write-script", {})
            r = wait_task(t["task_id"], 3600, f"script ep{key}")
            slot["script"] = {"status": r.get("status"), "secs": round(time.time() - t0),
                              "error": r.get("error")}
            save_log(log)
            ep_now = next((e for e in get_eps(pid) if e["id"] == eid), ep_now)

        slot["script_chars"] = len(ep_now.get("script_text") or "")
        slot["script_head"] = (ep_now.get("script_text") or "")[:200]

        bd = bd_payload(eid)
        shots = bd.get("shots")
        if not shots:
            t0 = time.time()
            t = req("POST", f"/episodes/{eid}/breakdown", {})
            r = wait_task(t["task_id"], 7200, f"breakdown ep{key}")
            slot["breakdown"] = {"status": r.get("status"), "secs": round(time.time() - t0),
                                 "error": r.get("error")}
            save_log(log)
            bd = bd_payload(eid)
            shots = bd.get("shots")

        slot["shot_count"] = len(shots or [])
        slot["shots"] = [{"idx": s.get("idx"), "size": s.get("shot_size"),
                          "move": s.get("movement"), "dur": s.get("duration"),
                          "brief": (s.get("brief") or "")[:50],
                          "chars": s.get("characters") or [],
                          "scene": s.get("scene_name")} for s in (shots or [])]
        cands = (bd or {}).get("candidates") or {}
        slot["candidates"] = {k: [c.get("name") for c in (v or [])] for k, v in cands.items()}
        slot["known_assets"] = {k: [c.get("name") for c in (v or [])]
                                for k, v in ((bd or {}).get("known_assets") or {}).items()}
        save_log(log)
        print(f"ep{key}: script {slot['script_chars']} chars, {slot['shot_count']} shots, "
              f"cands {slot['candidates']}")


def stage_assets(log, pid):
    for ep in get_eps(pid):
        key = str(ep.get("idx"))
        eid = ep["id"]
        slot = log["episodes"].setdefault(key, {"id": eid})
        bd = bd_payload(eid)
        cands = (bd or {}).get("candidates") or {}
        if not any(cands.get(k) for k in ("characters", "scenes", "props")):
            print(f"ep{key}: 无候选，跳过")
            continue
        t0 = time.time()
        r = req("POST", f"/projects/{pid}/confirm-candidates", {
            "characters": pick_items(cands.get("characters")),
            "scenes": pick_items(cands.get("scenes")),
            "props": pick_items(cands.get("props")),
            "generate_images": True,
        }, timeout=300)
        print(f"ep{key}: 建资产 角色{len(r.get('character_ids') or [])} "
              f"场景{len(r.get('scene_ids') or [])} 道具{len(r.get('prop_ids') or [])} "
              f"图任务{len(r.get('task_ids') or [])}")
        done = []
        for tid in r.get("task_ids") or []:
            t = wait_task(tid, 3600, f"asset ep{key} t{tid}")
            done.append({"task": tid, "status": t.get("status"), "error": t.get("error")})
        slot["assets"] = {"secs": round(time.time() - t0), "tasks": done,
                          "created": {"characters": r.get("character_ids"),
                                      "scenes": r.get("scene_ids"),
                                      "props": r.get("prop_ids")},
                          "skipped_dup": r.get("skipped_dup")}
        slot["preflight"] = req("GET", f"/episodes/{eid}/preflight")
        save_log(log)


def stage_produce(log, pid):
    for ep in get_eps(pid):
        key = str(ep.get("idx"))
        eid = ep["id"]
        slot = log["episodes"].setdefault(key, {"id": eid})
        pf = req("GET", f"/episodes/{eid}/preflight")
        slot["preflight"] = pf
        if not pf.get("ok"):
            print(f"ep{key}: 门禁未过 {pf.get('blockers')}")
            save_log(log)
            continue
        t0 = time.time()
        r = req("POST", f"/episodes/{eid}/full-pipeline", {}, timeout=300)
        t = wait_task(r["task_id"], 21600, f"produce ep{key}")
        slot["produce"] = {"status": t.get("status"), "secs": round(time.time() - t0),
                           "error": t.get("error"), "message": t.get("message")}
        save_log(log)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", default="text", choices=["text", "assets", "produce"])
    args = ap.parse_args()

    log = load_log()
    log["ts"] = time.strftime("%Y-%m-%d %H:%M")
    p = ensure_project(log)
    save_log(log)
    {"text": stage_text, "assets": stage_assets, "produce": stage_produce}[args.stage](log, p["id"])
    save_log(log)
    print("done →", OUT)


if __name__ == "__main__":
    main()