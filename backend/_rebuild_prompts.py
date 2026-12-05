"""#139 修复：把 ep1 存量旧提示词（缺人物外观）按当前模板重组装。

先整集快照备份，再重组装，最后打印 s10 结果供核对。
用法：python _rebuild_prompts.py [--apply]
"""
import json
import sys
import time
from datetime import datetime

from sqlalchemy import select

from app.db import Episode, Project, SessionLocal, Shot
from app.services import script_service

APPLY = "--apply" in sys.argv
EID = 1
FIELDS = ("image_prompt", "end_frame_prompt", "key_frame_prompt", "video_prompt")

with SessionLocal() as db:
    ep = db.get(Episode, EID)
    if not ep:
        raise SystemExit(f"episode {EID} 不存在")
    p = db.get(Project, ep.project_id)
    rows = db.scalars(select(Shot).where(Shot.episode_id == EID).order_by(Shot.idx)).all()
    snap = {str(r.id): {f: (getattr(r, f) or "") for f in FIELDS} for r in rows}
    tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = f"data/prompt_rebuild_backup_{tag}.json"
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"episode_id": EID, "project_id": ep.project_id,
                   "created": tag, "shots": snap}, f, ensure_ascii=False, indent=1)
    print(f"[backup] {path}  ({len(rows)} 镜)")
    print("[db] preset=%s lifelike=%s full=%s" % (
        p.style_preset, p.lifelike, p.lifelike_full))
    print("[before] s10 image_prompt len=%d char_short?" % len(snap.get("10", {}).get("image_prompt", "")))

    if not APPLY:
        print("[dry] 未写库，加 --apply 执行")
        raise SystemExit(0)

    t0 = time.time()
    n = script_service.reassemble_episode_prompts(
        db, EID, ep.project_id, p.style_preset or "anime_2d",
        bool(p.lifelike), bool(p.lifelike_full))
    print(f"[done] 重组装 {n} 镜，用时 {time.time() - t0:.1f}s")

    r = db.get(Shot, 10)
    for f in FIELDS:
        v = getattr(r, f) or ""
        print(f"\n===== s10 {f} ({len(v)}) =====\n{v}")