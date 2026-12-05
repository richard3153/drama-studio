"""把 DB 里的首帧/尾帧模板同步成代码里的新顺序（景别前移 + layout 槽）。

只覆盖"系统短模板拷贝"特征明显的记录（含 style_short + char_short），
用户自建的完全自定义模板不碰。
"""
import json

from app.db import PromptTemplate, SessionLocal
from app.services.prompt_templates import SYSTEM_TEMPLATES, _vars_of

STAGES = ("shot_first_frame", "shot_end_frame")

with SessionLocal() as db:
    rows = db.query(PromptTemplate).filter(PromptTemplate.stage.in_(STAGES)).all()
    print(f"待检查模板 {len(rows)} 条")
    for r in rows:
        c = r.content or ""
        name, new = SYSTEM_TEMPLATES[r.stage]
        is_short_copy = ("{{ style_short }}" in c and "{{ char_short }}" in c)
        if not is_short_copy:
            print(f"  [keep] id={r.id} p={r.project_id} {r.name}（非短模板拷贝）")
            continue
        if c == new:
            print(f"  [same] id={r.id} p={r.project_id} {r.name}")
            continue
        r.content = new
        r.variables_json = json.dumps(sorted(_vars_of(new)), ensure_ascii=False)
        if r.is_system:
            r.name = name
        print(f"  [sync] id={r.id} p={r.project_id} {r.name}  {len(c)} → {len(new)} 字符")
    db.commit()
print("done")