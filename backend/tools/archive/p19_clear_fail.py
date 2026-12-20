"""把 P19 质检 fail 的镜头清成"无首帧"，让 batch-frames 只重出这些镜。"""
import sqlite3

c = sqlite3.connect("data/drama_studio.sqlite3")
rows = list(c.execute(
    "select id, idx from shots where episode_id=7 and qc_status='fail' order by idx"))
for sid, idx in rows:
    c.execute("update shots set first_frame_path='', qc_status='', qc_note='', "
              "qc_json=NULL where id=?", (sid,))
c.commit()
print("cleared:", [r[1] for r in rows])