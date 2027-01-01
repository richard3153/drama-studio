# -*- coding: utf-8 -*-
"""#427 验收：给 P47 补 ep2 的三个说话人（弟子/执事/黑影）并锁音色。

合镜之后 ep2 有几镜是「两句台词」（林霄 + 弟子 / 执事 + 林霄 / 林霄 + 黑影），
TTS 会逐行要音色，缺一个就整集不念，所以先补齐再跑配音。
"""
import sqlite3
from pathlib import Path

DB = Path(__file__).resolve().parents[2] / "backend" / "data" / "drama_studio.sqlite3"
if not DB.exists():
    DB = Path(__file__).resolve().parents[2] / "data" / "drama_studio.sqlite3"

WANT = [
    ("弟子", "zh-CN-YunxiaNeural",
     "外门弟子，少年男性，青布弟子服，说话慌张急促",
     "young male disciple, plain blue sect robe, flustered"),
    ("执事", "zh-CN-YunyangNeural",
     "仙门执事，中年男性，深灰长袍，语气严肃公事公办",
     "middle-aged male sect steward, dark grey robe, stern official tone"),
    ("黑影", "zh-CN-YunjianNeural",
     "竹林中的黑影，身份不明，声音沙哑压低",
     "mysterious shadow figure in bamboo forest, hoarse low voice"),
]

con = sqlite3.connect(str(DB))
cur = con.cursor()
rows = cur.execute("select id,name,coalesce(voice,'') from characters where project_id=47").fetchall()
print("before:", rows)
names = {r[1] for r in rows}
for name, voice, desc, prompt in WANT:
    if name in names:
        cur.execute("update characters set voice=? where project_id=47 and name=?", (voice, name))
        print(f"updated {name} -> {voice}")
    else:
        cur.execute(
            "insert into characters (project_id,name,description,base_prompt,created_at,voice)"
            " values (47,?,?,?,'2027-01-01 00:00:00',?)", (name, desc, prompt, voice))
        print(f"inserted {name} -> {voice}")
con.commit()
print("after:", cur.execute("select id,name,coalesce(voice,'') from characters where project_id=47").fetchall())
con.close()
