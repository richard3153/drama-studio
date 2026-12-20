"""#333 探针：视觉宪法文本 + 对已有整集跑 QA（只读，不写库）。"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.db import SessionLocal, Project, Shot
from app.services import storyboard_skill as SB

db = SessionLocal()
pid = int(sys.argv[1]) if len(sys.argv) > 1 else 19
p = db.get(Project, pid)
print("=" * 60)
print(SB.constitution(db, p))
print("=" * 60)

rows = db.query(Shot).filter(Shot.project_id == pid).order_by(Shot.episode_id, Shot.idx).all()
eps = {}
for r in rows:
    eps.setdefault(r.episode_id, []).append({
        "idx": r.idx, "shot_size": r.shot_size, "camera_move": r.camera_move,
        "duration": r.duration, "brief": r.subject_action or "", "why": r.cut_reason or "",
    })
for eid, ss in list(eps.items())[:3]:
    total = sum(float(s["duration"] or 0) for s in ss)
    r = SB.qa(ss, total_sec=total)
    print(SB.format_report(r, name=f"P{pid} ep{eid}") or "(无报告)")
    print("-" * 60)
db.close()