"""#428b 回填 screen_direction（视线方向）——只改这一个字段，不碰其它列。

为什么需要单独一个脚本：`screen_direction` 是 #428 才进 `SHOT_SCHEMA` 的字段，
在此之前拆出来的集（P47 ep1/ep3、ep4 以后）库里全是空值；而 ep2 重拆两次，
本地模型也只填了 1/9。轴位 `axis_left/axis_right` 却是稳定的，
所以按 `direction_rules.derive_screen_direction()` 确定性回填。

两种改动：
1) 空值 → 由轴位派生；
2) 双人镜却写成单方向（模型写的 `facing_right`）→ 纠正为 `both_face_each_other`。

用法：
    python backend/data/_p47_backfill428.py 136 [135 137 ...]
    python backend/data/_p47_backfill428.py 136 --dry   # 只打印不写库
"""
import sys
import json
import sqlite3
import os

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.services import direction_rules as DR   # noqa: E402

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "drama_studio.sqlite3")


def main(argv):
    dry = "--dry" in argv
    eids = [int(a) for a in argv if a.isdigit()]
    if not eids:
        print("用法: python _p47_backfill428.py <eid> [eid ...] [--dry]")
        return
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    total = 0
    for eid in eids:
        rows = [dict(r) for r in db.execute(
            "select id,idx,characters_json,axis_left,axis_right,screen_direction "
            "from shots where episode_id=? order by idx", (eid,))]
        print(f"===== ep{eid}（{len(rows)} 镜）=====")
        for r in rows:
            cast = [c for c in json.loads(r["characters_json"] or "[]") if str(c).strip()]
            old = (r["screen_direction"] or "").strip()
            want = DR.derive_screen_direction(cast, r["axis_left"] or "", r["axis_right"] or "")
            if not want:
                continue
            if not old:
                new = want                                  # ① 空值 → 派生
            elif len(cast) >= 2 and want == "both_face_each_other" and "both" not in old.lower():
                new = want                                  # ② 双人镜写成单方向 → 纠正
            else:
                continue                                    # ③ 已有值且不矛盾 → 尊重模型
            print(f"  s{r['idx']:>2} {old!r:>24s} -> {new!r:>24s}  人={cast} L={r['axis_left']!r} R={r['axis_right']!r}")
            if not dry:
                db.execute("update shots set screen_direction=? where id=?", (new, r["id"]))
            total += 1
    if not dry:
        db.commit()
    print(f"共 {total} 镜{'（dry-run 未写库）' if dry else '已写库'}")


if __name__ == "__main__":
    main(sys.argv[1:])
