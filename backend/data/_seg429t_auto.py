"""#429t 自动收尾：等 task 385 结束 → 统计每段 prompt 的景别锚 → 量化成片接缝/时间线。

背景：ComfyUI 在 headroom 0.5 下 124 帧段要 ~50 分钟，三段 15s 长镜总耗时 2~3 小时，
不能在对话里干等，故把收尾取证写成无人值守脚本，结果落 _seg429t_report.md。

用法：python _seg429t_auto.py [task_id] [shot_id]
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime

sys.stdout.reconfigure(encoding="utf-8")

BASE = "http://127.0.0.1:8766"
COMFY = "http://127.0.0.1:8188"
DATA = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(os.path.dirname(DATA), ".venv", "Scripts", "python.exe")
REPORT = os.path.join(DATA, "_seg429t_report.md")
TASK_ID = int(sys.argv[1]) if len(sys.argv) > 1 else 385
SHOT_ID = int(sys.argv[2]) if len(sys.argv) > 2 else 609
DEADLINE = time.time() + 4 * 3600

ANCHORS = [
    "single continuous take",
    "no scene change",
    "same camera and same lens",
    "do not pull back",
    "same location",
    "same background",
    "same costume",
]


def jget(url: str, timeout: int = 10):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def log(msg: str) -> None:
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with open(os.path.join(DATA, "_seg429t_auto.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def task_now():
    try:
        return jget(f"{BASE}/api/tasks/{TASK_ID}")
    except Exception as e:  # noqa: BLE001
        log(f"取任务失败: {e}")
        return None


def prompts_from_history():
    """从 ComfyUI /history 里捞出本轮所有 H3 视频 prompt（含 node 104 的 length/prompt）。"""
    out = []
    try:
        hist = jget(f"{COMFY}/history?max_items=50", timeout=20)
    except Exception as e:  # noqa: BLE001
        log(f"取 history 失败: {e}")
        return out
    for pid, item in hist.items():
        wf = (item.get("prompt") or [None, None, None])
        wf = wf[2] if len(wf) > 2 else None
        if not isinstance(wf, dict):
            continue
        node = wf.get("104")
        if not isinstance(node, dict):
            continue
        p = str(node.get("inputs", {}).get("prompt", ""))
        imgs = [n.get("inputs", {}).get("image") for n in wf.values()
                if isinstance(n, dict) and "LoadImage" in str(n.get("class_type", ""))]
        out.append({
            "prompt_id": pid[:8],
            "length": node.get("inputs", {}).get("length"),
            "images": sorted({i for i in imgs if i}),
            "cnt": {a: len(re.findall(re.escape(a), p)) for a in ANCHORS},
            "tail": p[-160:],
        })
    return out


def main() -> None:
    log(f"开始监控 task {TASK_ID}（shot {SHOT_ID}）")
    status = ""
    while time.time() < DEADLINE:
        t = task_now()
        if t:
            status = t.get("status", "")
            log(f"task {TASK_ID} {status} prog={t.get('progress')} stage={t.get('stage')}")
            if status in ("done", "failed", "cancelled", "interrupted"):
                break
        time.sleep(120)

    t = task_now() or {}
    lines = [f"# #429t 真机验收报告（task {TASK_ID} / shot {SHOT_ID}）", "",
             f"生成时间：{datetime.now():%Y-%m-%d %H:%M:%S}", "",
             f"- 终态：**{status or t.get('status')}**",
             f"- stage：{t.get('stage')}",
             f"- error：{t.get('error')}", ""]

    # 1) 每段 prompt 的锚
    ps = prompts_from_history()
    lines.append("## 1. 送进 ComfyUI 的每段 prompt（锚是否真落地）")
    lines.append("")
    if ps:
        lines.append("| prompt_id | 帧数 | 首帧图 | " + " | ".join(ANCHORS) + " |")
        lines.append("|---|---|---|" + "---|" * len(ANCHORS))
        for r in sorted(ps, key=lambda x: x["length"] or 0):
            lines.append("| {} | {} | {} | {} |".format(
                r["prompt_id"], r["length"], ",".join(r["images"]),
                " | ".join(str(r["cnt"][a]) for a in ANCHORS)))
        cont = [r for r in ps if r["cnt"]["do not pull back"] or r["cnt"]["same camera and same lens"]]
        lines.append("")
        lines.append(f"- 带连续性锚的段：**{len(cont)}** / {len(ps)}")
    else:
        lines.append("- 没取到 history（ComfyUI 重启会清空）")

    # 2) 成片账本与量化
    lines += ["", "## 2. 成片与接缝量化"]
    try:
        code = (
            "from app.db import SessionLocal, Shot\n"
            "db=SessionLocal(); s=db.get(Shot,%d)\n"
            "print(s.video_path or '', int(s.duration or 0), s.status or '')\n" % SHOT_ID
        )
        r = subprocess.run([PY, "-c", code], cwd=os.path.dirname(DATA),
                           capture_output=True, text=True, encoding="utf-8")
        video, dur, st = (r.stdout.strip().split(" ", 2) + ["", "", ""])[:3] if r.stdout.strip() else ("", "", "")
        lines += [f"- shots.{SHOT_ID} video_path = `{video}`", f"- duration = {dur}s, status = {st}"]
        if video and os.path.exists(video):
            out_png = os.path.join(DATA, "_seg429s", "timeline_after.png")
            os.makedirs(os.path.dirname(out_png), exist_ok=True)
            r1 = subprocess.run([PY, os.path.join(DATA, "_timeline429t.py"), video, out_png, "0.5"],
                                capture_output=True, text=True, encoding="utf-8")
            lines.append(f"- 时间线联系表：`{out_png}`（{r1.returncode}）{r1.stdout.strip()[-200:]}")
            seam_dir = os.path.join(DATA, "_seg429s", "recheck_after")
            os.makedirs(seam_dir, exist_ok=True)
            env = dict(os.environ, SEAM_SEG="5")
            r2 = subprocess.run([PY, os.path.join(DATA, "_seam429t.py"), video, seam_dir],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            lines.append(f"- 接缝量化：`{seam_dir}`（{r2.returncode}）{r2.stdout.strip()[-300:]}")
    except Exception as e:  # noqa: BLE001
        lines.append(f"- 量化失败：{e}")

    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    log(f"报告已写：{REPORT}")


if __name__ == "__main__":
    main()
