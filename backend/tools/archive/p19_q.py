import sqlite3
import sys

c = sqlite3.connect("data/drama_studio.sqlite3")
what = sys.argv[1] if len(sys.argv) > 1 else "tasks"
if what == "tasks":
    for r in c.execute("select id,type,status,progress,stage,error from tasks order by id desc limit 6"):
        print(r)
elif what == "shots":
    for r in c.execute("select idx,qc_status,length(first_frame_path),state from shots where episode_id=7 order by idx"):
        print(r)
elif what == "shot":
    i = sys.argv[2]
    for r in c.execute("select idx,qc_status,qc_note from shots where episode_id=7 and idx=?", (i,)):
        print(r)