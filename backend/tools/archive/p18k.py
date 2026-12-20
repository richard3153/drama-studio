import json
from sqlalchemy import select
from app.db import SessionLocal, Character, Scene, Prop
with SessionLocal() as db:
    for c in db.scalars(select(Character).where(Character.project_id==18)).all():
        pj = c.prompt_json or ""
        print("CHAR", c.id, c.name, "| base", len(c.base_prompt or ""), "| pj", len(pj), "| ref", c.ref_image or "", "| board", getattr(c,"board_path",""))
    for s in db.scalars(select(Scene).where(Scene.project_id==18)).all():
        print("SCENE", s.id, s.name, "| prompt", len(s.prompt or ""), "| img", s.image_path or "")
    for p in db.scalars(select(Prop).where(Prop.project_id==18)).all():
        print("PROP", p.id, p.name, "| prompt", len(p.prompt or ""))
