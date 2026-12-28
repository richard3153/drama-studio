"""把「候选口径」修补回**修复之前**拆解出来的旧结果（无需重跑拆解）。

背景：拆解结果（含 candidates）存在 `tasks.result_json` 里，一次拆解 25 分钟起。
口径类修复（#397 代词、#403 纸艺造型不算带字纸、#404 集体名词不进角色候选）
落地后，已经拆完的集数不会自动变干净——要么重拆（贵），要么用它把旧结果改干净。

    python -m tools.patch_breakdown_candidates --project 43 --dry-run
    python -m tools.patch_breakdown_candidates --project 43

只动三处，其余字段原样保留：
  ① `candidates.characters` 去掉 `_PRONOUN_NAMES` / `_GROUP_NOUN_NAMES` 里的名字；
  ② `candidates.props` 里名字被判为「纸艺造型物」的，删掉描述里"纸质文本道具…"
     那半句（否则出图会在一朵窗花上写满伪汉字）；
  ③ `prop_notes` 追加 `patch_dropped_*` 留痕。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import select                      # noqa: E402

from app.db import SessionLocal, TaskRecord        # noqa: E402
from app.services.script_service import (          # noqa: E402
    _GROUP_NOUN_NAMES, _PRONOUN_NAMES, _is_text_paper_prop,
)

# "…；纸质文本道具（全片出现 1 次，按「带字纸」规则直接晋升）：牌面必须有真实内容…"
_TEXT_PAPER_TAIL = re.compile(r"[；;]?\s*纸质文本道具[^；;]*?(?:禁止画成空白纸)?\s*$")


def patch_episode(db, eid: int, dry: bool) -> dict:
    rows = db.scalars(select(TaskRecord).where(TaskRecord.type == "breakdown")
                      .order_by(TaskRecord.id.desc())).all()
    mine = [t for t in rows
            if json.loads(t.params_json or "{}").get("episode_id") == eid
            and t.status == "done"]
    if not mine:
        return {"episode": eid, "skipped": "没有 done 状态的拆解任务"}
    task = mine[0]
    res = json.loads(task.result_json or "{}")
    cands = res.get("candidates") or {}
    report = {"episode": eid, "task": task.id}

    chars = cands.get("characters") or []
    drop = [c.get("name") for c in chars
            if str(c.get("name") or "").strip() in (_PRONOUN_NAMES | _GROUP_NOUN_NAMES)]
    if drop:
        cands["characters"] = [c for c in chars
                               if str(c.get("name") or "").strip()
                               not in (_PRONOUN_NAMES | _GROUP_NOUN_NAMES)]
        report["dropped_characters"] = drop

    fixed_props = []
    for p in (cands.get("props") or []):
        name = str(p.get("name") or "").strip()
        desc = str(p.get("description") or "")
        if name and not _is_text_paper_prop(name) and "纸质文本道具" in desc:
            p["description"] = _TEXT_PAPER_TAIL.sub("", desc).strip()
            fixed_props.append(name)
            # 槽位里的带字纸开关也要关掉，否则补全时还会按"有字"生成
            for k in ("looks_textual", "text_prop", "text_content"):
                if k in p:
                    p[k] = False if isinstance(p[k], bool) else ""
    if fixed_props:
        report["text_paper_unflagged"] = fixed_props

    if report.get("dropped_characters") or report.get("text_paper_unflagged"):
        notes = res.get("prop_notes") or {}
        if report.get("dropped_characters"):
            notes.setdefault("patch_dropped_characters", []).extend(report["dropped_characters"])
        if report.get("text_paper_unflagged"):
            notes.setdefault("patch_text_paper_unflagged", []).extend(fixed_props)
        res["prop_notes"] = notes
        res["candidates"] = cands
        if not dry:
            task.result_json = json.dumps(res, ensure_ascii=False)
            db.commit()
        report["applied"] = not dry
    else:
        report["applied"] = False
        report["note"] = "本来就没有要修的候选"
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", type=int, required=True)
    ap.add_argument("--episode", type=int, action="append",
                    help="可重复；不给就本项目全部集")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    out = []
    with SessionLocal() as db:
        from app.db import Episode
        eps = db.scalars(select(Episode).where(Episode.project_id == a.project)
                         .order_by(Episode.idx)).all()
        targets = [e for e in eps if not a.episode or e.id in a.episode]
        for e in targets:
            out.append(patch_episode(db, e.id, a.dry_run))
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()