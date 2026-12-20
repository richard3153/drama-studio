from app.db import SessionLocal
from app.services.prompt_templates import resolve
with SessionLocal() as db:
    for pid in (None, 18):
        t, tid = resolve(db, pid, "shot_video")
        print("pid", pid, "tid", tid)
        print(t)
        print("-"*60)
