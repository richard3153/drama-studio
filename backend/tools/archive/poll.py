import sqlite3
con = sqlite3.connect(r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3")
for tid in (1958,1959):
    r = con.execute("select status,stage,progress from tasks where id=?",(tid,)).fetchone()
    print(tid, r[0], f"{r[2]:.2f}", (r[1] or "")[:40])
