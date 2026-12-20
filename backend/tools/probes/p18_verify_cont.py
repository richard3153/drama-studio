"""#329 验收脚本：重算 P18 ep5 的接续尾帧命中、承接文案覆盖，并把结果落成表。

跑法：backend\\.venv\\Scripts\\python.exe _p18_verify_cont.py
"""
from __future__ import annotations

import sys

sys.path.insert(0, r"D:\WFMJ\drama-studio\backend")

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal, Shot  # noqa: E402
from app.services import shot_service  # noqa: E402


def main() -> None:
    db = SessionLocal()
    try:
        shots = list(db.scalars(select(Shot).where(Shot.episode_id == 5).order_by(Shot.idx)))
        hit, rows = 0, []
        for s in shots:
            end = shot_service._continuation_end_frame(db, s)
            if end:
                hit += 1
            rows.append((s.idx, s.shot_size, (s.characters_json or "[]"), bool(end),
                         end.name if end else ""))
        print(f"接续尾帧命中 {hit}/{len(shots)}")
        for r in rows:
            print("  s%-2s %-4s cast=%-24s end=%-5s %s" % r)
        n_act = sum(1 for s in shots if "which ended with" in (s.prev_summary or ""))
        n_entry = sum(1 for s in shots if (s.entry_state or "").strip())
        n_exit = sum(1 for s in shots if (s.exit_state or "").strip())
        print(f"承接文案：动作承接 {n_act}/{len(shots)}  entry {n_entry}/{len(shots)}  exit {n_exit}/{len(shots)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()