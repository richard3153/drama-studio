"""按导演口径重排某一集每个镜头的时长（只改 `shots.duration` 一列）。

判据（全部来自用户 2026-12-30 交的《小说转分镜·导演级提示词》+ 本项目既有硬规则）：
  1. 台词 3 字/秒、内心独白 4 字/秒（图 03 的字数表）→ 这一镜**至少**要够念完；
  2. 念完之后 +1 秒表演停顿（反应/喘息），但**不超过**本项目的单镜上限 6 秒；
  3. 无台词且无独白 → 3 秒（图 05 的红线）；
  4. 单镜下限 3 秒（本项目 12-09 定档，图里"打斗 2-3 秒"的 2 秒不采用，
     2 秒镜在 8G 卡上 i2v 出来的动作几乎没有起承转）；
  5. 片头/片尾集数卡不动。

只动 duration，不动镜号、不动首帧/视频（镜号一动，按 idx 拼的产物名全错位）。
改之前把旧时长快照到 `data/ep{eid}_durations_before.json`，要回滚读那个文件即可。

用法：
    .venv\\Scripts\\python.exe scripts\\retime_shots.py 65 --dry
    .venv\\Scripts\\python.exe scripts\\retime_shots.py 65
    .venv\\Scripts\\python.exe scripts\\retime_shots.py 65 --restore   # 用快照回滚
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select                    # noqa: E402
from sqlalchemy.orm import Session                             # noqa: E402

from app.db import Shot                                        # noqa: E402
from app.services import director_vocab as DV                  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = "sqlite:///" + os.path.join(HERE, "data", "drama_studio.sqlite3")

MIN_SEC = 3.0
MAX_SEC = 6.0
TAIL = 1.0          # 念完台词后留给表演的 1 秒


def plan(dialogue: str, cur: float) -> tuple[float, str]:
    """算这一镜该给多少秒，以及依据。"""
    lines = DV.split_dialogue(dialogue or "")
    need = 0.0
    why = "无台词（红线 3 秒）"
    for ln in lines:
        rate = DV.MONOLOGUE_CHARS_PER_SEC if ln["mono"] else DV.DIALOGUE_CHARS_PER_SEC
        sec = math.ceil(ln["chars"] / rate) if ln["chars"] else 0
        if sec > need:
            need = sec
            why = (f"{'独白' if ln['mono'] else '台词'} {ln['chars']} 字 ÷ {rate} 字/秒"
                   f" ≈ {sec} 秒 + 1 秒停顿")
    if need <= 0:
        return MIN_SEC, why
    want = need + TAIL
    dur = min(MAX_SEC, max(MIN_SEC, want))
    if dur != want:
        why += f"（收口到 {dur:g} 秒）"
    return float(dur), why


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("eid", type=int)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--restore", action="store_true", help="按快照回滚旧时长")
    a = ap.parse_args()

    snap = os.path.join(HERE, "data", f"ep{a.eid}_durations_before.json")
    eng = create_engine(DB)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == a.eid)
                          .order_by(Shot.idx)).all()
        body = [s for s in rows if not (getattr(s, "card_kind", "") or "").strip()]
        cards = [s for s in rows if (getattr(s, "card_kind", "") or "").strip()]

        if a.restore:
            if not os.path.exists(snap):
                print(f"没有快照：{snap}")
                return
            old = json.load(open(snap, encoding="utf-8"))
            n = 0
            for s in body:
                if str(s.idx) in old:
                    s.duration = float(old[str(s.idx)])
                    n += 1
            if a.dry:
                db.rollback()
            else:
                db.commit()
            print(f"{'（dry）' if a.dry else ''}已回滚 {n} 镜时长")
            return

        old = {str(s.idx): float(s.duration or 0) for s in body}
        if not os.path.exists(snap) and not a.dry:
            json.dump(old, open(snap, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            print(f"旧时长已快照 → {snap}")

        print(f"ep{a.eid}：{len(body)} 剧作镜 + {len(cards)} 集数卡（卡不动）")
        print(f"\n{'镜':>4} {'旧':>4} {'新':>4}  依据")
        d_old = d_new = 0.0
        changed = 0
        for s in body:
            new, why = plan(s.dialogue or "", float(s.duration or 0))
            o = float(s.duration or 0)
            d_old += o
            d_new += new
            mark = "  ←" if abs(new - o) > 1e-6 else ""
            if abs(new - o) > 1e-6:
                changed += 1
            print(f"s{s.idx:<3} {o:>4g} {new:>4g}  {why}{mark}")
            s.duration = new
        c = sum(float(s.duration or 0) for s in cards)
        print(f"\n合计：{d_old:g}s → {d_new:g}s（剧作镜），加集数卡 {c:g}s → 全片 {d_new + c:g}s")
        print(f"改动 {changed} 镜")
        if a.dry:
            db.rollback()
            print("（dry-run，未写库）")
        else:
            db.commit()
            print("已写库")


if __name__ == "__main__":
    main()
