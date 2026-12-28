"""Q2 冒烟：把 ep1 的首帧/质检结果生成 Markdown 表，回填进 docs/smoke_q2_guofeng_ink.md。

用法：  python tools/q2_qc_table.py            # 只打印
        python tools/q2_qc_table.py --write    # 回填报告里的 {QC_TABLE} 占位
口径：  直接查 drama_studio.sqlite3 的 shots 表（first_frame_path / qc_status / qc_json）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

DB = Path(__file__).resolve().parents[1] / "data" / "drama_studio.sqlite3"
DOC = Path(__file__).resolve().parents[2] / "docs" / "smoke_q2_guofeng_ink.md"
EP = 2          # ep1
PROJ = 43


def build() -> str:
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "select idx, scene_name, shot_size, subject_action, first_frame_path,"
        " qc_status, qc_json from shots where episode_id=? order by idx", (EP,)
    ).fetchall()
    con.close()

    done = [r for r in rows if (r["first_frame_path"] or "").strip()]
    status = {}
    for r in done:
        status[(r["qc_status"] or "未判")] = status.get((r["qc_status"] or "未判"), 0) + 1
    ok = status.get("pass", 0)
    total = len(done)

    lines = [
        f"| 镜 | 景别 | 场景 | 镜头卡（动作） | QC | 判死项 | 备注 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in done:
        qc = {}
        try:
            qc = json.loads(r["qc_json"] or "{}")
        except Exception:
            qc = {}
        cats = ",".join(qc.get("fail_cats") or []) or "—"
        note = (qc.get("note") or "").replace("|", "/")
        if len(note) > 46:
            note = note[:46] + "…"
        action = (r["subject_action"] or "").replace("|", "/")
        if len(action) > 22:
            action = action[:22] + "…"
        lines.append(
            f"| s{r['idx']} | {r['shot_size'] or '—'} | {r['scene_name'] or '—'} | "
            f"{action or '—'} | {r['qc_status'] or '—'} | {cats} | {note or '—'} |"
        )
    head = (f"ep1 首帧出图 {total} 张（含片头/片尾卡），质检 pass {ok} / "
            f"fail {status.get('fail', 0)} / error {status.get('error', 0)}，"
            f"通过率 {ok / total:.0%}。\n")
    return head + "\n" + "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    table = build()
    if args.write:
        t = DOC.read_text(encoding="utf-8")
        if "{QC_TABLE}" not in t:
            print("报告里没有 {QC_TABLE} 占位，跳过")
        else:
            DOC.write_text(t.replace("{QC_TABLE}", table), encoding="utf-8")
            print("已回填", DOC)
    else:
        print(table)


if __name__ == "__main__":
    main()