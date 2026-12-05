"""把 layout 槽位补进已有的首帧/尾帧模板（幂等）。

#139 现场：短版分镜模板只有外观串、没有站位，三人镜被底模压成并排大头。
"""
import json
import re

from app.db import PromptTemplate, SessionLocal
from app.services.prompt_templates import _vars_of

SNIP = "{% if layout %}{{ layout }}{% endif %}"
STAGES = ("shot_first_frame", "shot_end_frame")

with SessionLocal() as db:
    rows = db.query(PromptTemplate).filter(PromptTemplate.stage.in_(STAGES)).all()
    print(f"待检查模板 {len(rows)} 条")
    for r in rows:
        c = r.content or ""
        if "{{ layout }}" in c:
            print(f"  [skip] id={r.id} p={r.project_id} {r.name}")
            continue
        # 插到 char_short 段之后；没有 char_short 段就插在 style_short 之后
        m = re.search(r"\{%\s*if\s+char_short\s*%\}.*?\{%\s*endif\s*%\}", c, re.S)
        if m:
            pos = m.end()
        else:
            m2 = re.search(r"\{\{\s*style_short\s*\}\}", c)
            pos = m2.end() if m2 else 0
        r.content = c[:pos] + SNIP + c[pos:]
        r.variables_json = json.dumps(sorted(_vars_of(r.content)), ensure_ascii=False)
        print(f"  [patch] id={r.id} p={r.project_id} {r.name}")
    db.commit()
print("done")