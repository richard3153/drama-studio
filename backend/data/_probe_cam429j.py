# -*- coding: utf-8 -*-
"""#429j 取证：运镜在真实拆解结果里到底退化成什么样。

判据（先定，再看数）：
  1. 全集运镜种类数 / 运镜库可用种类数 —— 覆盖率低于 30% 即退化；
  2. 单一运镜占比 >50% —— 退化成"一个词打天下"；
  3. 同场景连续 >=3 镜同一运镜 —— 剪出来像幻灯片，是"缺少运动过程"的直接来源；
  4. 有台词镜里"固定"占比 —— 图片要求对白镜必须体现口型与表情变化，固定镜天生吃亏。
"""
import sqlite3
import json
import sys
from collections import Counter, defaultdict

sys.path.insert(0, r"D:\WFMJ\drama-studio\backend")
from app.services import camera_library as cl  # noqa: E402

DB = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"


def main():
    db = sqlite3.connect(DB)
    print(f"运镜库可用种类：{len(cl.MOVES)}")
    total_all = Counter()
    for pid, in db.execute("select id from projects order by id"):
        rows = db.execute(
            "select s.idx, s.scene_no, s.camera_move, s.dialogue, s.duration "
            "from shots s join episodes e on e.id=s.episode_id "
            "where e.project_id=? and coalesce(s.card_kind,'')='' order by s.episode_id, s.idx",
            (pid,)).fetchall()
        if not rows:
            continue
        moves = [(r[0], r[1], (r[2] or "固定").strip(), (r[3] or "").strip()) for r in rows]
        c = Counter(m[2] for m in moves)
        total_all.update(c)
        n = len(moves)
        top, topn = c.most_common(1)[0]
        # 同场景连续同运镜
        runs = []
        run = 1
        for i in range(1, n):
            if moves[i][2] == moves[i - 1][2] and moves[i][1] == moves[i - 1][1]:
                run += 1
            else:
                if run >= 3:
                    runs.append((moves[i - 1][1], moves[i - 1][2], run))
                run = 1
        if run >= 3:
            runs.append((moves[-1][1], moves[-1][2], run))
        dlg = [m for m in moves if m[3]]
        fixed_dlg = sum(1 for m in dlg if m[2] == "固定")
        print(f"\nP{pid}: {n} 镜，运镜 {len(c)} 种  [{', '.join(f'{k}{v}' for k, v in c.most_common())}]")
        print(f"   最多一种 {top} {topn}/{n} = {topn / n:.0%}"
              f" | 有台词镜 {len(dlg)} 其中固定 {fixed_dlg} = {fixed_dlg / max(1, len(dlg)):.0%}")
        if runs:
            print(f"   同场景连续>=3 镜同运镜：{len(runs)} 处 -> {runs[:6]}")
    tot = sum(total_all.values())
    print(f"\n=== 全库 {tot} 镜合计 ===")
    print("  " + ", ".join(f"{k}{v}({v / tot:.0%})" for k, v in total_all.most_common()))
    used = len(total_all)
    print(f"  覆盖率 {used}/{len(cl.MOVES)} = {used / len(cl.MOVES):.0%}")


if __name__ == "__main__":
    main()
