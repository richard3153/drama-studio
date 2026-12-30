"""打印某个项目的「阶段交付契约」自检表（#414）。

对应《AI 漫剧工作流》12 个阶段的三段式（给它什么 / 它负责什么 / 最后拿到），
以及 11、12 号要的量化审查（镜长分布、对白密度、3 秒红线）。

用法：
    python scripts/check_contract.py 45            # 全项目
    python scripts/check_contract.py 45 --ep 65    # 只量某一集
    python scripts/check_contract.py 45 --json     # 机器可读

退出码：全部 ok → 0；有 warn → 0；有 block → 2（方便串到批处理里）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import SessionLocal  # noqa: E402
from app.services import stage_contract  # noqa: E402

MARK = {"ok": "✓", "warn": "!", "block": "✗"}
COLOR = {"ok": "\033[32m", "warn": "\033[33m", "block": "\033[31m"}
RESET = "\033[0m"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("project_id", type=int)
    ap.add_argument("--ep", type=int, default=None, help="只看这一集的量化")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    with SessionLocal() as db:
        rep = stage_contract.report(db, a.project_id, a.ep)

    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 2 if rep["counts"].get("block") else 0

    c = rep["counts"]
    print(f"\n项目 {a.project_id} 阶段契约：✓{c.get('ok', 0)}  !{c.get('warn', 0)}  "
          f"✗{c.get('block', 0)}\n")
    for s in rep["stages"]:
        lv = s["level"]
        print(f"{COLOR[lv]}{MARK[lv]}{RESET} {s['no']} {s['title']}")
        print(f"    给它什么：{s['give']}")
        print(f"    它负责  ：{s['duty']}")
        print(f"    最后拿到：{s['deliver']}")
        print(f"    → {s['detail']}")
        for m in s["missing"][:6]:
            print(f"      · 缺 {m}")
        print()

    m = rep["measure"]
    print("—— 量化审查（11/12）——")
    print(f"镜数 {m['shots']}｜总时长 {m['total_s']}s｜均镜长 {m['avg_shot_s']}s｜"
          f"中位 {m['median_shot_s']}s｜最短 {m['min_shot_s']}s｜最长 {m['max_shot_s']}s")
    print(f"镜长分布 {m['shot_len_hist']}")
    print(f"对白 {m['dialogue_chars']} 字｜密度 {m['words_per_sec']} 字/秒｜"
          f"无台词镜 {m['no_dialogue']} 个")
    if m["duration_mismatch"]:
        print(f"违反「无台词 3 秒」红线 {len(m['duration_mismatch'])} 处："
              + "、".join(m["duration_mismatch"]))
    print()
    return 2 if c.get("block") else 0


if __name__ == "__main__":
    raise SystemExit(main())
