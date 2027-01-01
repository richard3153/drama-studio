"""#427 合镜预演：慢节奏档 + 台词密集集，验证「先合镜再删再压」能否把镜数收进目标。

只读数据库、不改库、不调 LLM。
用法：backend\\.venv\\Scripts\\python.exe backend\\data\\_p47_merge427.py [eid]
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
    out = []
    for r in rows:
        out.append({
            "idx": r.idx, "scene_no": r.scene_no,
            "shot_size": r.shot_size, "dialogue": r.dialogue or "",
            "duration": int(r.duration or 3),
            "subject_action": getattr(r, "subject_action", "") or "",
            "characters": [], "card_kind": getattr(r, "card_kind", "") or "",
            "qc_note": "",
        })
    db.close()
    return out


def show(tag: str, shots: list[dict]):
    body = [s for s in shots if not str(s.get("card_kind") or "").strip()]
    total = sum(int(s.get("duration") or 0) for s in body)
    print(f"\n=== {tag}：{len(body)} 镜 / {total}s ===")
    for s in body:
        lines = pp._dlg_lines(s.get("dialogue") or "")
        d = " | ".join(x[:22] for x in lines) if lines else "—"
        act = str(s.get("subject_action") or "")[:26]
        print(f"  s{s['idx']:>2} {str(s.get('shot_size') or ''):<3}"
              f" {int(s.get('duration') or 0):>2}s  台词{len(lines)}行 {d}"
              f"  动作:{act}")
    return len(body), total


def run(eid: int):
    shots = load(eid)
    if not shots:
        print(f"ep{eid} 没有镜头行")
        return
    n0, t0 = show(f"ep{eid} 拆解原始", shots)

    pace_shots = copy.deepcopy(shots)
    r = pp.apply_pace(pace_shots, "slow", 60, 9)
    n1, t1 = show(f"ep{eid} slow+target60 之后", pace_shots)
    print("\n  返回值:", r)
    print("  报告:", pp.report({"size_opened": 0, **r}))
    print(f"\n  结论：{n0} 镜 {t0}s → {n1} 镜 {t1}s（目标 60s，允许 +10%）")


def synth(n_talk: int = 12, n_silent: int = 6):
    """合成一个更极端的台词密集集：n_talk 句台词（每镜一句）+ n_silent 无台词镜。"""
    shots, idx = [], 0
    for i in range(n_talk):
        shots.append({
            "idx": idx, "scene_no": 1 + i // 4, "shot_size": "近景",
            "dialogue": f"林霄（沉声）：第{i + 1}句台词在这里说完整，约十六七个字。",
            "duration": 4, "subject_action": f"林霄转向对手说第{i + 1}句",
            "characters": ["林霄"], "card_kind": "", "qc_note": "",
        })
        idx += 1
        if i < n_silent:
            shots.append({
                "idx": idx, "scene_no": 1 + i // 4, "shot_size": "全景",
                "dialogue": "", "duration": 4,
                "subject_action": f"山谷风起，衣袂翻动（过场{i + 1}）",
                "characters": [], "card_kind": "", "qc_note": "",
            })
            idx += 1
    n0, t0 = show("合成集（12 句台词 + 6 空镜）", shots)
    r = pp.apply_pace(shots, "slow", 60, 9)
    n1, t1 = show("合成集 slow+target60 之后", shots)
    print("\n  返回值:", r)
    print(f"\n  结论：{n0} 镜 {t0}s → {n1} 镜 {t1}s")


if __name__ == "__main__":
    eid = int(sys.argv[1]) if len(sys.argv) > 1 else 136
    run(eid)
    print("\n" + "=" * 70)
    synth()
