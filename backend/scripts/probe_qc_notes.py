"""只读：打印某一集每镜的 QC 判决与原因（qc_note / qc_json 摘要）。
用法：.venv\\Scripts\\python.exe scripts\\probe_qc_notes.py 65 [--fail]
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
    only_fail = "--fail" in sys.argv
    eng = create_engine(DB)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
    for s in rows:
        st = (s.qc_status or "").strip()
        if only_fail and st != "fail":
            continue
        print(f"— s{s.idx} [{st or '-'}] {s.qc_note or ''}")
        if s.qc_json:
            print(f"    {str(s.qc_json)[:400]}")


if __name__ == "__main__":
    main()
