# -*- coding: utf-8 -*-
"""给 P47 补「长老乙」角色并锁死一个未被占用的男声（TTS 前置）。"""
import sqlite3
from pathlib import Path

DB = Path(__file__).resolve().parents[2] / "backend" / "data" / "drama_studio.sqlite3"
if not DB.exists():
    DB = Path(__file__).resolve().parents[2] / "data" / "drama_studio.sqlite3"

con = sqlite3.connect(str(DB))
cur = con.cursor()
rows = cur.execute("select id,name,coalesce(voice,'') from characters where project_id=47").fetchall()
print("before:", rows)
names = {r[1] for r in rows}
taken = {r[2] for r in rows if r[2]}
cands = ["zh-CN-YunyeNeural", "zh-CN-YunyangNeural", "zh-CN-YunfengNeural", "zh-CN-YunjieNeural"]
pick = next((c for c in cands if c not in taken), cands[0])
if "长老乙" not in names:
    cur.execute(
        "insert into characters (project_id,name,description,base_prompt,created_at,voice)"
        " values (47,'长老乙','仙门长老乙，年长男性，青灰道袍，须发斑白，声音苍老低沉','elder, grey robe, aged male xianxia sect elder','2027-01-01 00:00:00',?)",
        (pick,))
    print("inserted 长老乙 ->", pick)
else:
    cur.execute("update characters set voice=? where project_id=47 and name='长老乙'", (pick,))
    print("updated 长老乙 ->", pick)
con.commit()
print("after:", cur.execute("select id,name,coalesce(voice,'') from characters where project_id=47").fetchall())
con.close()
