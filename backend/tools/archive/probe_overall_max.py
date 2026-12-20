"""#322 口径统一后的现场验收：改过的条目 + 提示词注入 + QC 边界。

必须在**新进程**里跑（活着的 uvicorn 还持有旧模块）。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services import real_scale as rs, real_scale_families as f  # noqa: E402

IDS = ["bookshelf_60", "bookshelf_120", "fridge", "wardrobe", "wardrobe_2d", "wardrobe_4d",
       "std_parking_space", "bar_stool", "shoe_cabinet_60", "podium", "file_cabinet",
       "office_chair", "washing_machine", "dishwasher", "desk_60", "mailer", "door_2400",
       "desk_100", "door_1000"]


def main() -> int:
    print("== 改过的条目（整体最大外形）==")
    for i in IDS:
        a = rs._BY_ID.get(i)
        if not a:
            print(f"  {i:<20} 缺失")
            continue
        print(f"  {i:<20} {a.lo:>6}~{a.hi:<6} typ {a.typ:<6} {a.zh[0]}")

    print("\n== 提示词注入（object_clause 前 110 字）==")
    for s in ("她站在冰箱前", "书架靠墙立着", "把包裹放进文件柜", "他靠在高脚凳上", "车停进停车位"):
        c = rs.object_clause(s)
        b = rs.bounds_cm(s)
        print(f"  {s:<12} -> {b}\n      {c[:110]}")

    print("\n== 统计 ==")
    st = rs.stats()
    print(" ", {k: st[k] for k in ("total", "objects", "scenes", "custom", "overridden") if k in st})
    print("  OVERALL_MAX 生效条目：", len(f.OVERALL_MAX))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())