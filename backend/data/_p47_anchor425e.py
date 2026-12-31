"""#425e：把特写旧锚句换成新锚句（保留环境），并把 s12/s23 机位设回 侧45。"""
import sqlite3
import os

OLD = "the subject fills the frame edge to edge, no empty room around it"
NEW = ("the head and shoulders fill the frame, the space behind the subject stays visible "
       "in soft focus, natural depth of field, not a plain studio backdrop")

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "drama_studio.sqlite3")
con = sqlite3.connect(DB)
rows = con.execute("select idx, image_prompt from shots where episode_id=135").fetchall()
n = 0
for idx, p in rows:
    if p and OLD in p:
        con.execute("update shots set image_prompt=? where episode_id=135 and idx=?",
                    (p.replace(OLD, NEW), idx))
        n += 1
        print(f"s{idx} 锚句已换")
for idx in (12, 23):
    con.execute("update shots set camera_angle='侧45' where episode_id=135 and idx=?", (idx,))
con.commit()
print("锚句替换", n, "镜；s12/s23 机位=侧45")
print(con.execute("select idx, camera_angle, substr(image_prompt,1,60) from shots "
                  "where episode_id=135 and idx in (12,23)").fetchall())
