"""只读：打印一集所有镜头的首帧/质检/时长状态，用于决定定点重出哪几镜。"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select            # noqa: E402
from sqlalchemy.orm import Session                     # noqa: E402

from app.db import Shot                               # noqa: E402

DB = "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "data", "drama_studio.sqlite3")


def main() -> None:
    eid = int(sys.argv[1]) if len(sys.argv) > 1 else 65
    eng = create_engine(DB)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
    n_ff = 0
    bad = []
    for s in rows:
        ff = "Y" if (s.first_frame_path or "").strip() else "-"
        if ff == "Y":
            n_ff += 1
        card = "卡" if (s.card_kind or "").strip() else "  "
        qc = (s.qc_status or "")[:12]
        print(f"s{s.idx:<3}{card} ff={ff} qc={qc:<12} {s.shot_size:<6} "
              f"{s.task:<11} {float(s.duration):>3g}s  {(s.qc_note or '')[:60]}")
        if ff == "-" and not (s.card_kind or "").strip():
            bad.append(s.idx)
    print(f"\n共 {len(rows)} 镜，有首帧 {n_ff}，无首帧 {bad}")


if __name__ == "__main__":
    main()
