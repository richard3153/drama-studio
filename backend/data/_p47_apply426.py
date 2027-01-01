"""#426 验收（写库）：重画卡片 + 重建 EDL（钩子镜先行）。

用法：python backend\data\_p47_apply426.py <episode_id>
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import SessionLocal                     # noqa: E402
from app.services import edit_edl, episode_cards    # noqa: E402

EID = int(sys.argv[1]) if len(sys.argv) > 1 else 135

with SessionLocal() as db:
    from sqlalchemy import select
    from app.db import Episode, Project, Shot
    ep = db.get(Episode, EID)
    proj = db.get(Project, 47)
    rows = db.scalars(select(Shot).where(Shot.episode_id == EID)).all()
    body = [s for s in rows if not (s.card_kind or "")]
    body.sort(key=lambda s: int(s.idx or 0))
    eps = db.scalars(select(Episode).where(Episode.project_id == 47)
                     .order_by(Episode.idx)).all()
    last_idx = max([int(e.idx or 0) for e in eps] or [int(ep.idx or 0)])
    print(f"[诊断] is_last={int(ep.idx or 0) >= last_idx} last_idx={last_idx} "
          f"body={len(body)} tail_idx={body[-1].idx} "
          f"hook={episode_cards._hook_line(body[-1])!r}")
    got = episode_cards.ensure(db, EID, force=True)
    for k, v in got.items():
        print(f"[卡] {k}: idx={v['idx']} {v['sec']}s big={v['big']} "
              f"sub={v['sub']} -> {Path(v['path']).name}")
    doc = edit_edl.build(db, 47, EID)
    edit_edl.save(47, EID, doc)
    clips = doc["clips"]
    print(f"[EDL 写库] {len(clips)} 段；前 3 段：")
    for i, c in enumerate(clips[:3], 1):
        print(f"  {i}. id={c['id']} card={c.get('card') or '-'} "
              f"{(float(c['out']) - float(c['in'])):.2f}s scene={c.get('scene')}")
