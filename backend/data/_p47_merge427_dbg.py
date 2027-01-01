"""#427 合镜诊断：为什么还有那么多镜合不动。只读库、不改库。

打印 ep 抬时长之后每对相邻镜的判定（能不能合、卡在哪条规则）。
"""
import sys
import copy

sys.path.insert(0, "backend")

from sqlalchemy import select                      # noqa: E402

from app.db import SessionLocal, Shot              # noqa: E402
from app.services import post_pipeline as pp       # noqa: E402


def load(eid: int) -> list[dict]:
    db = SessionLocal()
    rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                      .order_by(Shot.idx)).all()
    out = [{
        "idx": r.idx, "scene_no": r.scene_no, "shot_size": r.shot_size,
        "dialogue": r.dialogue or "", "duration": int(r.duration or 3),
        "subject_action": getattr(r, "subject_action", "") or "",
        "characters": [], "card_kind": getattr(r, "card_kind", "") or "",
        "qc_note": "",
    } for r in rows]
    db.close()
    return out


def lift(shots):
    """复刻 apply_pace 的抬时长（只为诊断用）。"""
    for s in shots:
        if str(s.get("card_kind") or "").strip():
            continue
        size = str(s.get("shot_size") or "").strip()
        base = pp._PACE_SEC.get(size, 7)
        dlg = str(s.get("dialogue") or "").strip()
        if dlg:
            body = dlg.split("：", 1)[-1] if "：" in dlg else dlg
            s["duration"] = max(6, min(10, -(-pp._cn_len(body) // 3) + 1))
        else:
            s["duration"] = base


def diag(eid: int):
    shots = load(eid)
    lift(shots)
    body = sum(int(s.get("duration") or 0) for s in shots
               if not str(s.get("card_kind") or "").strip())
    print(f"抬时长后 {len([s for s in shots if not str(s.get('card_kind') or '').strip()])} 镜 / {body}s\n")
    for i in range(len(shots) - 1):
        a, b = shots[i], shots[i + 1]
        tag = f"s{a.get('idx')}({a.get('shot_size')},{a.get('duration')}s,{len(pp._dlg_lines(a.get('dialogue')))}行)"
        tag += f" + s{b.get('idx')}({b.get('shot_size')},{b.get('duration')}s,{len(pp._dlg_lines(b.get('dialogue')))}行)"
        reasons = []
        if str(a.get("card_kind") or "").strip() or str(b.get("card_kind") or "").strip():
            reasons.append("有卡")
        if str(a.get("scene_no")) != str(b.get("scene_no")):
            reasons.append(f"跨场 {a.get('scene_no')}→{b.get('scene_no')}")
        lines = len(pp._dlg_lines(a.get("dialogue")) + pp._dlg_lines(b.get("dialogue")))
        if lines > pp._MERGE_MAX_LINES:
            reasons.append(f"台词{lines}行>上限{pp._MERGE_MAX_LINES}")
        for k, s in ((i, a), (i + 1, b)):
            if pp._is_scene_edge(shots, k, "first") or pp._is_scene_edge(shots, k, "last"):
                reasons.append(f"s{s.get('idx')}是本场边界")
        dlg = "\n".join(pp._dlg_lines(a.get("dialogue")) + pp._dlg_lines(b.get("dialogue")))
        sec = pp._merged_sec(dlg)
        gain = int(a.get("duration") or 0) + int(b.get("duration") or 0) - sec
        if sec > pp._MERGE_MAX_SEC:
            reasons.append(f"合并后{sec}s>上限{pp._MERGE_MAX_SEC}")
        if gain < 0:
            reasons.append(f"合并变长({gain}s)")
        mark = "✗" if reasons else "✓"
        print(f"  {mark} {tag:<44} 合并后{sec}s 省{gain}s  {'/'.join(reasons)}")


if __name__ == "__main__":
    diag(int(sys.argv[1]) if len(sys.argv) > 1 else 136)
