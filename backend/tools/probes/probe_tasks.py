import sqlite3, json
con = sqlite3.connect(r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3")
cur = con.cursor()
for tid in (1950,1951,1952,1953,1954,1955,1956):
    r = cur.execute("select id,type,status,stage,error,started_at,finished_at from tasks where id=?",(tid,)).fetchone()
    print(r[0], r[1], r[2], "|", (r[3] or "")[:60], "|", (r[4] or "")[:200])
