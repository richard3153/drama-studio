# -*- coding: utf-8 -*-
"""#425g：s3/s7 改拍法（从「贴脸正面镜」改成「带环境的中景身体动作镜」）。

根因：#412 起单人贴脸镜走「定妆照当 img2img init + denoise 0.80」，
30 度内偏转与定妆照几乎重合 → 出灰底正面胸像；改提示词/锚句/机位都被写回，无效。
按经验 recast-shot-before-prompt-fix：改拍法，把角色从「贴脸」撤到「中景身体动作」，
景别+动作一换，出图分支就不再走定妆锚，自然带出场景。
"""
import sqlite3
import sys
from pathlib import Path

APPLY = "--apply" in sys.argv
root = Path(__file__).resolve().parents[2]
db = None
for cand in (root / "backend" / "data" / "drama_studio.sqlite3", root / "data" / "drama_studio.sqlite3"):
    if cand.exists():
        db = cand
        break
con = sqlite3.connect(str(db))
con.row_factory = sqlite3.Row
cur = con.cursor()

NEW = {
    3: dict(
        shot_size="中景",
        subject_action="林霄从地上撑起半个身子，抬头望向崖顶，眼中血色一闪，身后是翻涌的黑色海浪",
        camera_angle="侧45",
        camera_move="缓推",
        framing_start="中景",
        framing_end="近景",
    ),
    7: dict(
        shot_size="中景",
        subject_action="林霄单膝跪地向前倾身，一手撑住岩壁，云雾从崖下翻上来裹住他",
        camera_angle="斜角",
        camera_move="固定",
        framing_start="中景",
        framing_end="中景",
    ),
}

for idx, patch in NEW.items():
    row = cur.execute(
        "select id,shot_size,coalesce(camera_angle,'') a,substr(subject_action,1,40) act from shots"
        " where episode_id=135 and idx=?", (idx,)).fetchone()
    if not row:
        print(f"s{idx}: 不存在，跳过")
        continue
    print(f"s{idx} (id={row['id']}) 旧: {row['shot_size']}/{row['a']}/{row['act']}")
    print(f"      新: {patch['shot_size']}/{patch['camera_angle']}/{patch['subject_action'][:40]}")
    if APPLY:
        sets = ", ".join(f"{k}=?" for k in patch)
        cur.execute(f"update shots set {sets} where id=?", (*patch.values(), row["id"]))
if APPLY:
    con.commit()
    print("已落库")
else:
    print("（预演，未写库；加 --apply 生效）")
con.close()
