"""只读：打印某几镜 image_prompt 的原文（分段显示，便于看景别词/道具/风格锁）。
用法：.venv\\Scripts\\python.exe scripts\\probe_prompt_text.py 65 4,12,16
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select          # noqa: E402
from sqlalchemy.orm import Session                   # noqa: E402

from app.db import Shot                              # noqa: E402

DB = "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "data", "drama_studio.sqlite3")


def main() -> None:
    eid = int(sys.argv[1])
    idxs = {int(x) for x in (sys.argv[2] if len(sys.argv) > 2 else "").split(",") if x}
    eng = create_engine(DB)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
    for s in rows:
        if idxs and s.idx not in idxs:
            continue
        print(f"\n===== s{s.idx} | {s.shot_size} | {s.task} | 道具 {s.props_json} =====")
        p = s.image_prompt or ""
        for i in range(0, len(p), 220):
            print(p[i:i + 220])


if __name__ == "__main__":
    main()
