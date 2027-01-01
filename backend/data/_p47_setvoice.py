# -*- coding: utf-8 -*-
"""把长老乙音色改成可用的 edge-tts 男声。用前一个参数指定音色。"""
import sqlite3
import sys
from pathlib import Path

voice = sys.argv[1] if len(sys.argv) > 1 else "zh-CN-YunfengNeural"
root = Path(__file__).resolve().parents[2]
for cand in (root / "backend" / "data" / "drama_studio.sqlite3", root / "data" / "drama_studio.sqlite3"):
    if cand.exists():
        db = cand
        break
con = sqlite3.connect(str(db))
con.execute("update characters set voice=? where project_id=47 and name='长老乙'", (voice,))
con.commit()
print("db:", db)
print(con.execute("select id,name,coalesce(voice,'') from characters where project_id=47").fetchall())
con.close()
