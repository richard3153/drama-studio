"""导演级分镜自检：对真实一集跑 `director_vocab.audit_shots`（只读，不改库）。

用法：
    .venv\\Scripts\\python.exe scripts\\probe_director_audit.py 65
    .venv\\Scripts\\python.exe scripts\\probe_director_audit.py 65 --all   # 打印全部条目

为什么单独留一个探针：`/api/episodes/{eid}/director-audit` 走的是同一套判据，
但探针不需要起后端，适合在改判据时秒验。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select            # noqa: E402
from sqlalchemy.orm import Session                     # noqa: E402

from app.db import Shot                               # noqa: E402
from app.services import director_vocab as DV          # noqa: E402


def main() -> None:
    if len(sys.argv) < 2:
        print("用法：probe_director_audit.py <episode_id> [--all]")
        return
    eid = int(sys.argv[1])
    show_all = "--all" in sys.argv
    url = "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "data", "drama_studio.sqlite3")
    eng = create_engine(url)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
        # 片头/片尾集数卡（card_kind 非空）不是剧作镜头，与 shot_guard / API 同口径剔除
        rows = [s for s in rows if not (getattr(s, "card_kind", "") or "").strip()]
        data = [{"idx": s.idx, "duration": s.duration, "dialogue": s.dialogue or "",
                 "sfx": s.sfx or "", "subject_action": s.subject_action or "",
                 "composition": s.composition or "", "light": s.light or "",
                 "atmosphere": s.atmosphere or "", "shot_size": s.shot_size or "",
                 "camera_move": s.camera_move or ""} for s in rows]
    res = DV.audit_shots(data)
    st = res["stats"]
    print(f"ep{eid}：{st['shots']} 镜")
    print(f"  台词超字数 {st['dialogue_over']} / 独白超字数 {st['monologue_over']} / "
          f"无台词镜超 3 秒 {st['silent_over']} / 动作笼统 {st['vague_action']} / "
          f"缺动作 {st['no_action']} / 场景同前 {st['same_as_before']} / 缺音效 {st['no_sfx']}")
    lim = None if show_all else 8
    print("\n错误（红线）：")
    for e in (res["errors"] if lim is None else res["errors"][:lim]):
        print("  ❌", e)
    if lim is not None and len(res["errors"]) > lim:
        print(f"  …另有 {len(res['errors']) - lim} 条")
    print("\n提示：")
    for w in (res["warns"] if lim is None else res["warns"][:lim]):
        print("  ⚠", w)
    if lim is not None and len(res["warns"]) > lim:
        print(f"  …另有 {len(res['warns']) - lim} 条")


if __name__ == "__main__":
    main()
