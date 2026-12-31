"""#425d：把 s3/s12/s23 里的旧 30 度变体句换成 45 度版本（含环境重申）。"""
import sqlite3
import os

OLD = ("three-quarter view, face turned about 30 degrees away from the camera, "
       "environment still readable in soft focus behind the character")
NEW = ("three-quarter view, face turned about 45 degrees from camera, cheekbone and "
       "jawline visible, head and shoulders angled away from the lens, "
       "environment visible behind the head, not a plain studio backdrop")

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "drama_studio.sqlite3")
con = sqlite3.connect(DB)
rows = con.execute(
    "select idx, image_prompt from shots where episode_id=135 and image_prompt like ?",
    (f"%{OLD[:40]}%",)).fetchall()
n = 0
for idx, p in rows:
    if OLD in p:
        con.execute("update shots set image_prompt=? where episode_id=135 and idx=?",
                    (p.replace(OLD, NEW), idx))
        n += 1
        print(f"s{idx} 已替换 45 度变体")
con.commit()
print("共", n, "镜")
