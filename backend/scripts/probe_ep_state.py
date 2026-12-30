"""只读：打印某一集每镜的首帧/QC 状态（排查"还剩哪几镜没出图"用）。
用法：.venv\\Scripts\\python.exe scripts\\probe_ep_state.py 65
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
    eid = int(sys.argv[1]) if len(sys.argv) > 1 else 65
    eng = create_engine(DB)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
    bad = []
    for s in rows:
        ff = s.first_frame_path or ""
        ok = bool(ff) and os.path.exists(ff)
        state = "OK" if ok else ("MISSING" if ff else "NONE")
        if not ok:
            bad.append(s.idx)
        print(f"s{s.idx:<3} {float(s.duration or 0):>3g}s qc={(s.qc_status or '-'):<10} "
              f"ff={state:<8} prompt={len(s.image_prompt or '')}字 "
              f"{(s.image_prompt or '')[:50]}")
    print(f"\n共 {len(rows)} 镜，缺首帧 {len(bad)} 镜：{bad}")


if __name__ == "__main__":
    main()
