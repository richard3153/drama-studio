"""只读：打印指定镜头的关键字段 + 现有 image_prompt，用于定点返修前的诊断。"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select            # noqa: E402
from sqlalchemy.orm import Session                     # noqa: E402

from app.db import Shot                               # noqa: E402

DB = "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "data", "drama_studio.sqlite3")

KEYS = ("shot_size", "camera_move", "task", "subject_action", "composition", "light",
        "atmosphere", "characters_json", "props_json", "vfx_type", "vfx_note",
        "dialogue", "posture", "state", "qc_status")


def main() -> None:
    eid = int(sys.argv[1])
    idxs = [int(x) for x in sys.argv[2].split(",")] if len(sys.argv) > 2 else []
    eng = create_engine(DB)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
    for s in rows:
        if idxs and s.idx not in idxs:
            continue
        if not idxs and not (s.qc_status or "").startswith("fail"):
            continue
        print(f"\n===== s{s.idx} · {float(s.duration):g}s · {s.shot_size} · {s.task} "
              f"· qc={s.qc_status} =====")
        for k in KEYS:
            v = getattr(s, k, "")
            if v:
                print(f"  {k}: {v}")
        print(f"  qc_note: {s.qc_note}")
        print(f"  --- image_prompt ({len(s.image_prompt or '')} 字) ---")
        print((s.image_prompt or "")[:1500])


if __name__ == "__main__":
    main()
