"""按 idx 逐张重出首帧，并等每张跑完再下一张（不并发抢显卡）。

用法：
  .venv\\Scripts\\python.exe scripts\\regenerate_frames.py 65 --idx 2,4,13 --face-lock
  .venv\\Scripts\\python.exe scripts\\regenerate_frames.py 65 --fail-only        # 只重出 qc_status=fail
  .venv\\Scripts\\python.exe scripts\\regenerate_frames.py 65 --fail-only --dry  # 只打印计划

为什么不用 batch-frames：那是"跳过已有首帧 / redo 整集"两条路，重出 16 张会把
27 镜全刷一遍（过检的也刷掉，qc 结论全清空）。这里是一镜一个 `shot_frame` 任务。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8766"
DB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "data", "drama_studio.sqlite3")


def _post(path: str, body: dict) -> dict:
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode() or "{}")


def _get(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=30) as r:
        return json.loads(r.read().decode() or "{}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("eid", type=int)
    ap.add_argument("--idx", default="")
    ap.add_argument("--fail-only", action="store_true")
    ap.add_argument("--face-lock", action="store_true")
    ap.add_argument("--denoise", type=float, default=0.65)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--param", action="append", default=[],
                    help="额外传给 shot_frame 的参数，形如 multi_compose=false（可多次）")
    a = ap.parse_args()

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "select id, idx, shot_size, task, qc_status from shots "
        "where episode_id=? and (card_kind is null or card_kind='') order by idx",
        (a.eid,)).fetchall()
    want = {int(x) for x in a.idx.split(",") if x.strip()} if a.idx else None
    if a.fail_only:
        todo = [r for r in rows if (r["qc_status"] or "") == "fail"]
        if want:
            todo = [r for r in todo if r["idx"] in want]
    elif want:
        todo = [r for r in rows if r["idx"] in want]
    else:
        todo = list(rows)

    print(f"计划重出 {len(todo)} 镜：" + ", ".join(f"s{r['idx']}" for r in todo), flush=True)
    if a.dry or not todo:
        return

    body = {"frame_type": "first", "qc": True, "qc_retry": 1,
            "face_lock": bool(a.face_lock), "face_lock_denoise": a.denoise}
    for kv in a.param:
        k, _, v = kv.partition("=")
        v = v.strip()
        if v.lower() in ("true", "false"):
            body[k.strip()] = v.lower() == "true"
        else:
            try:
                body[k.strip()] = float(v) if "." in v else int(v)
            except ValueError:
                body[k.strip()] = v
    print("附加参数：", {k: v for k, v in body.items() if k in
                     [x.partition("=")[0].strip() for x in a.param]}, flush=True)
    done, bad = [], []
    for i, r in enumerate(todo, 1):
        tag = f"[{i}/{len(todo)}] s{r['idx']} {r['shot_size']}/{r['task']}"
        t0 = time.time()
        try:
            t = _post(f"/api/shots/{r['id']}/frame", body)
        except Exception as e:
            print(f"{tag} 提交失败：{e}", flush=True)
            bad.append({"idx": r["idx"], "err": str(e)})
            continue
        tid = t.get("task_id")
        print(f"{tag} → task {tid}", flush=True)
        last = ""
        while True:
            time.sleep(10)
            try:
                st = _get(f"/api/tasks/{tid}")
            except Exception as e:
                print(f"  轮询失败 {e}", flush=True)
                continue
            cur = f"{st.get('status')} {st.get('progress')} {st.get('stage') or ''}"
            if cur != last:
                print(f"  {int(time.time() - t0):>4}s {cur[:110]}", flush=True)
                last = cur
            if st.get("status") in ("done", "error", "cancelled"):
                ok = st.get("status") == "done"
                note = ""
                try:
                    con2 = sqlite3.connect(DB)
                    con2.row_factory = sqlite3.Row
                    q = con2.execute("select qc_status, qc_note, first_frame_path "
                                     "from shots where id=?", (r["id"],)).fetchone()
                    note = f"qc={q['qc_status']} {(q['qc_note'] or '')[:80]}"
                except Exception:
                    pass
                print(f"  → {st.get('status')} 用时 {int(time.time() - t0)}s {note}", flush=True)
                (done if ok else bad).append({"idx": r["idx"], "status": st.get("status"),
                                              "qc": note, "secs": int(time.time() - t0)})
                break
    print("\n汇总：成功 %d / 失败 %d" % (len(done), len(bad)), flush=True)
    print(json.dumps({"done": done, "bad": bad}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
