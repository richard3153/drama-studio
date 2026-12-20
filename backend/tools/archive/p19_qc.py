import sqlite3

c = sqlite3.connect("data/drama_studio.sqlite3")
for r in c.execute("select qc_status, count(*) from shots where episode_id=7 group by qc_status"):
    print(r)
print("--- fails ---")
for r in c.execute("select idx, qc_status, qc_note from shots where episode_id=7 "
                   "and qc_status!='pass' order by idx"):
    print(r[0], r[1], (r[2] or "")[:150])