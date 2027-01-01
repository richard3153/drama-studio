"""#426 验收：EDL 顺序（钩子镜先行）+ 片头/片尾卡（1s + 钩子句）。

用法：python backend\data\_p47_edl426.py [--apply]   （--apply 才写库并重画卡）
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.db import SessionLocal                     # noqa: E402
from app.services import edit_edl, episode_cards    # noqa: E402

EID = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 136
APPLY = "--apply" in sys.argv

with SessionLocal() as db:
    doc = edit_edl.build(db, 47, EID)
    print(f"[EDL] e{EID} 段数 {len(doc['clips'])}")
    for i, c in enumerate(doc["clips"][:4], 1):
        print(f"  {i}. id={c['id']} card={c.get('card') or '-'} "
              f"dur={float(c['out']) - float(c['in']):.2f} xfade={c.get('xfade')} "
              f"scene={c.get('scene')}")
    head = doc["clips"][0].get("card") if doc["clips"] else ""
    print("[EDL] 第 1 段是卡片吗：", bool(head))
    tail = [c.get("card") for c in doc["clips"] if c.get("card")]
    print("[EDL] 卡片顺序：", tail)

if APPLY:
    with SessionLocal() as db:
        got = episode_cards.ensure(db, EID, force=True)
        for k, v in got.items():
            print(f"[卡] {k}: idx={v['idx']} {v['sec']}s big={v['big']} "
                  f"sub={v['sub']} -> {v['path']}")
else:
    with SessionLocal() as db:
        from sqlalchemy import select
        from app.db import Shot
        rows = db.scalars(select(Shot).where(Shot.episode_id == EID,
                                             Shot.card_kind != "")).all()
        for r in rows:
            print(f"[卡·预览] {r.card_kind} idx={r.idx} {r.duration}s "
                  f"{Path(r.first_frame_path or '').name}")
