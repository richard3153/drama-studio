import json
from app.db import SessionLocal, Task
with SessionLocal() as db:
    for tid in (1916,1917):
        t=db.get(Task,tid)
        print(tid, t.kind, t.status, t.progress)
        r=t.result_json or ""
        print("  result len", len(r))
        print("  ", r[:1200].replace("\n"," "))
