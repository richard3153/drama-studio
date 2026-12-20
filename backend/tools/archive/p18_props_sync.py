"""#331 一次性：把 ep5 镜头里出现的道具补登记进 props（不入库，_ 前缀）。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.db import Episode, Prop, SessionLocal, Shot  # noqa: E402
from app.services import prop_lexicon  # noqa: E402

FIELDS = ("subject_action", "blocking", "composition", "props_json",
          "dialogue", "image_prompt", "video_prompt", "key_frame_prompt")

with SessionLocal() as db:
    ep = db.get(Episode, 5)
    pid = ep.project_id
    shots = db.query(Shot).filter(Shot.episode_id == 5).order_by(Shot.idx).all()
    texts = [" ".join(str(getattr(s, f, "") or "") for f in FIELDS) for s in shots]
    hits = prop_lexicon.scan(texts)
    have = {p.name for p in db.query(Prop).filter(Prop.project_id == pid).all()}
    print("已有道具:", sorted(have))
    print("命中:", sorted(hits.items(), key=lambda kv: -kv[1]))
    added = []
    for name, cnt in sorted(hits.items(), key=lambda kv: -kv[1]):
        if name in have:
            continue
        ap = prop_lexicon.appearance(name)
        if not ap:
            continue
        db.add(Prop(project_id=pid, name=name,
                    description=(f"分镜画面道具（本集 {cnt} 镜出现，词表补登记）："
                                 "形状/材质锁定，跨镜必须一致，尺寸按实物比例锚"),
                    base_prompt=ap,
                    prompt_json=json.dumps({"subject": ap,
                                            "category": prop_lexicon.category(name)},
                                           ensure_ascii=False)))
        added.append(name)
    db.commit()
    print("已登记:", added)
    for p in db.query(Prop).filter(Prop.project_id == pid).all():
        print("  ", p.id, p.name, "|", (p.base_prompt or "")[:60])