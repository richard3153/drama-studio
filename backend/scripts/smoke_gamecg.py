"""游戏CG风格 10 集冒烟（#415）。

按用户 2026-12-30 的要求重跑：`style_preset = game_cg`、10 集、**每集成片目标 3 分钟**。

每集 3 分钟的量级：按项目实测均镜长 3.14s 折算约 57 镜/集。这个脚本只跑到"文本三段 +
分镜表"（大纲 → 剧本 → 拆解 → 按导演口径重排时长），不碰生图与视频：

  · 生图/视频是 60–100 小时的量（570 镜 × 首帧 3–5min + i2v 2–5min），必须单独排一轮挂机；
  · 冒烟要验的是"风格链路通不通、3 分钟装不装得下"，先拿到镜数与时长账本再决定要不要烧显卡。

用法（可断点续跑，已完成阶段自动跳过）：
    python scripts/smoke_gamecg.py project     # 建项目
    python scripts/smoke_gamecg.py outline     # 10 集大纲
    python scripts/smoke_gamecg.py script      # 逐集剧本
    python scripts/smoke_gamecg.py breakdown   # 逐集拆解
    python scripts/smoke_gamecg.py retime      # 按 3 秒红线重排时长
    python scripts/smoke_gamecg.py report      # 每集镜数/时长账本
    python scripts/smoke_gamecg.py all
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

API = "http://127.0.0.1:8766/api"
DB = ROOT / "data" / "drama_studio.sqlite3"
NAME = "游戏CG-玄幻仙侠-10集冒烟"
GENRE = "xuanhuan_xianxia"
STYLE = "game_cg"
EPS = 10
TARGET_S = 180.0

IDEA = (
    "游戏CG质感的玄幻仙侠短剧，10 集，每集成片目标 3 分钟（约 55-60 个镜头，节奏偏快）。"
    "主角是边关铸剑师之子沈砚，父辈铸出的一柄镇海断剑落进归墟海眼，海眼每夜涨一寸，"
    "吞掉的先是渔村、后是整条海岸线。沈砚带着断剑残柄一路向海，与守海人沈鹤年、"
    "被海眼拖走又爬回来的水鬼缠斗。核心视觉：AAA 游戏过场动画级的光影与材质、"
    "海眼的幽蓝光柱、断剑出鞘时的熔金裂纹、巨浪与礁石的高动态构图。"
    "每集一个明确的视觉奇观钩子，结尾留悬念接下一集。"
)


def _req(path: str, body: dict | None = None, method: str = "GET", timeout: int = 600):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode()
    try:
        return json.loads(raw)
    except Exception:
        return raw


def _db():
    c = sqlite3.connect(str(DB), timeout=30)
    c.row_factory = sqlite3.Row
    return c


def _poll(task_id: int, label: str, limit_s: int = 1800) -> bool:
    t0 = time.time()
    last = ""
    while time.time() - t0 < limit_s:
        with _db() as c:
            r = c.execute("select status,progress,stage,error from tasks where id=?",
                          (task_id,)).fetchone()
        if r is None:
            print(f"  {label}: 任务 {task_id} 不存在")
            return False
        if r["status"] in ("done", "failed", "cancelled"):
            ok = r["status"] == "done"
            print(f"  {label}: {r['status']} {int(time.time()-t0)}s"
                  + (f" | {r['error']}" if not ok and r["error"] else ""))
            return ok
        cur = f"{r['status']} {r['progress']:.2f} {r['stage'] or ''}"
        if cur != last:
            print(f"  {label}: {cur}", flush=True)
            last = cur
        time.sleep(4)
    print(f"  {label}: 超时 {limit_s}s")
    return False


# ---------------------------------------------------------------- 阶段

def stage_project() -> int:
    with _db() as c:
        r = c.execute("select id from projects where name=?", (NAME,)).fetchone()
    if r:
        print(f"项目已存在 id={r['id']}，复用")
        return r["id"]
    out = _req("/projects", {"name": NAME, "description": IDEA,
                             "aspect_ratio": "9:16", "style_preset": STYLE,
                             "genre": GENRE}, method="POST")
    pid = out.get("id")
    print(f"建项目 id={pid} style={out.get('style_preset')} genre={out.get('genre')}")
    return pid


def stage_outline(pid: int) -> None:
    with _db() as c:
        n = c.execute("select count(*) n from episodes where project_id=?", (pid,)).fetchone()["n"]
    if n >= EPS:
        print(f"已有 {n} 集大纲，跳过")
        return
    print(f"生成 {EPS} 集大纲…")
    t = _req(f"/projects/{pid}/outline",
             {"idea": IDEA, "num_episodes": EPS, "genre": GENRE}, method="POST")
    _poll(t["task_id"], f"大纲 {EPS} 集", limit_s=2400)


def _episodes(pid: int) -> list[dict]:
    with _db() as c:
        rows = c.execute("select id,idx,title,outline,script_text from episodes "
                         "where project_id=? order by idx", (pid,)).fetchall()
    return [dict(x) for x in rows]


def stage_script(pid: int, force: bool = False, only: int = 0) -> None:
    for e in _episodes(pid)[:EPS]:
        if only and e["idx"] != only:
            continue
        if (e["script_text"] or "").strip() and not force:
            print(f"ep{e['idx']} 已有剧本，跳过")
            continue
        print(f"ep{e['idx']} 写剧本…（目标 {int(TARGET_S)}s）", flush=True)
        t = _req(f"/episodes/{e['id']}/write-script?target_seconds={int(TARGET_S)}",
                 {}, method="POST")
        _poll(t["task_id"], f"ep{e['idx']} 剧本", limit_s=2400)


def stage_breakdown(pid: int, only: int = 0, force: bool = False) -> None:
    for e in _episodes(pid)[:EPS]:
        if only and e["idx"] != only:
            continue
        with _db() as c:
            n = c.execute("select count(*) n from shots where episode_id=?",
                          (e["id"],)).fetchone()["n"]
        if n and not force:
            print(f"ep{e['idx']} 已有 {n} 镜，跳过")
            continue
        if not (e["script_text"] or "").strip():
            print(f"ep{e['idx']} 无剧本，跳过拆解")
            continue
        print(f"ep{e['idx']} 拆解…", flush=True)
        t = _req(f"/episodes/{e['id']}/breakdown?target_seconds={int(TARGET_S)}", {}, method="POST")
        _poll(t["task_id"], f"ep{e['idx']} 拆解", limit_s=14400)


def stage_retime(pid: int) -> None:
    """按用户 2026-12-30 的导演口径重排时长（无台词 3s、台词 3 字/秒、独白 4 字/秒）。"""
    import subprocess
    for e in _episodes(pid)[:EPS]:
        with _db() as c:
            n = c.execute("select count(*) n from shots where episode_id=?",
                          (e["id"],)).fetchone()["n"]
        if not n:
            continue
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "retime_shots.py"),
                            str(e["id"])], cwd=str(ROOT), capture_output=True, text=True)
        tail = (r.stdout or "").strip().splitlines()[-1:] or ["(无输出)"]
        print(f"ep{e['idx']} retime: {tail[0]}")


def stage_report(pid: int) -> dict:
    rows = []
    for e in _episodes(pid)[:EPS]:
        with _db() as c:
            st = c.execute(
                "select count(*) n, coalesce(sum(duration),0) total, "
                "coalesce(sum(case when dialogue is not null and trim(dialogue)<>'' "
                "then 1 else 0 end),0) dlg from shots where episode_id=?",
                (e["id"],)).fetchone()
        n, total = st["n"], round(st["total"], 1)
        rows.append({"ep": e["idx"], "eid": e["id"], "shots": n, "total_s": total,
                     "delta_s": round(total - TARGET_S, 1),
                     "avg_s": round(total / n, 2) if n else 0,
                     "dialogue_shots": st["dlg"],
                     "script_chars": len((e["script_text"] or "").replace("\n", ""))})
    print(f"\n{'集':>3} {'镜数':>5} {'总时长':>8} {'与180s差':>9} {'均镜长':>7} {'台词镜':>6} {'剧本字数':>7}")
    for r in rows:
        print(f"{r['ep']:>3} {r['shots']:>5} {r['total_s']:>8} {r['delta_s']:>9} "
              f"{r['avg_s']:>7} {r['dialogue_shots']:>6} {r['script_chars']:>7}")
    ok = [r for r in rows if r["shots"]]
    if ok:
        print(f"\n合计 {sum(r['shots'] for r in ok)} 镜 / "
              f"{round(sum(r['total_s'] for r in ok),1)}s，"
              f"均 {round(sum(r['total_s'] for r in ok)/len(ok),1)}s 每集")
    out = ROOT / "data" / f"p{pid}_gamecg_smoke.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"账本 → {out}")
    return {"rows": rows}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["project", "outline", "script", "breakdown",
                                      "retime", "report", "all"])
    ap.add_argument("--pid", type=int, default=0)
    ap.add_argument("--force", action="store_true", help="已有剧本也重写")
    ap.add_argument("--ep", type=int, default=0, help="只跑某一集（集号）")
    a = ap.parse_args()
    pid = a.pid or stage_project()
    if a.stage in ("outline", "all"):
        stage_outline(pid)
    if a.stage in ("script", "all"):
        stage_script(pid, force=a.force, only=a.ep)
    if a.stage in ("breakdown", "all"):
        stage_breakdown(pid, only=a.ep, force=a.force)
    if a.stage in ("retime", "all"):
        stage_retime(pid)
    if a.stage in ("report", "all"):
        stage_report(pid)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
