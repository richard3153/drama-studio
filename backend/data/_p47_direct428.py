"""#428 导演/编剧判据预演：对指定集跑 direction_rules.audit，打印违规清单与计数。

只读数据库、不改库、不调 LLM。用来给"改前/改后"留数字。
用法：backend\\.venv\\Scripts\\python.exe backend\\data\\_p47_direct428.py [eid ...]
"""
import sys

sys.path.insert(0, "backend")

from sqlalchemy import select                      # noqa: E402

from app.db import SessionLocal, Shot              # noqa: E402
from app.services import direction_rules as DR     # noqa: E402


def rows_of(eid: int) -> list[dict]:
    db = SessionLocal()
    try:
        rs = db.scalars(select(Shot).where(Shot.episode_id == eid)
                        .order_by(Shot.idx)).all()
        return [{
            "idx": r.idx,
            "scene_no": r.scene_no,
            "shot_size": r.shot_size or "",
            "camera_angle": getattr(r, "camera_angle", "") or "",
            "camera_motivation": getattr(r, "camera_motivation", "") or "",
            "screen_direction": getattr(r, "screen_direction", "") or "",
            "axis_cross": getattr(r, "axis_cross", "") or "",
            "characters_json": getattr(r, "characters_json", "") or "[]",
            "dialogue": getattr(r, "dialogue", "") or "",
            "subject_action": getattr(r, "subject_action", "") or "",
            "atmosphere": getattr(r, "atmosphere", "") or "",
            "beat": getattr(r, "beat", "") or "",
            "duration": getattr(r, "duration", 0) or 0,
            "card_kind": getattr(r, "card_kind", "") or "",
        } for r in rs]
    finally:
        db.close()


def main(argv: list[str]) -> int:
    eids = [int(x) for x in argv[1:]] or [135, 136, 137]
    for eid in eids:
        rows = rows_of(eid)
        if not rows:
            print(f"ep{eid}: 没有镜头")
            continue
        res = DR.audit(rows, target_sec=0)
        st = res["stats"]
        print(f"===== ep{eid}（{st.get('shots')} 镜 / 总时长 {st.get('total_sec')}s）=====")
        print(DR.report(res, limit=40))
        print(f"  统计：{st}")
        print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
