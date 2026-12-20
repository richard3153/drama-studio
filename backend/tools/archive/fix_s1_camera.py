"""#323 数据修复：P17 ep3 S1 被误判成 crane down（雪粒"落下"命中旧正则）。定场镜改固定。"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.db import SessionLocal, Shot
from sqlalchemy import select

with SessionLocal() as db:
    rows = db.scalars(select(Shot).where(Shot.episode_id == 3).order_by(Shot.idx)).all()
    s1 = rows[0]
    print("before:", s1.idx, s1.camera_move, s1.camera_dir, s1.framing_start, s1.framing_end,
          "|", s1.subject_action)
    s1.camera_move = "固定"
    s1.camera_dir = ""
    s1.camera_speed = "normal"
    s1.framing_start = s1.shot_size or "全景"
    s1.framing_end = ""
    s1.camera_motivation = ""
    db.commit()
    print("after:", s1.camera_move, s1.framing_start, s1.framing_end)