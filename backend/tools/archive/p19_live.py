import sqlite3

c = sqlite3.connect("data/drama_studio.sqlite3")
for r in c.execute("select id,type,status,progress,stage from tasks "
                   "where status in ('running','pending','queued','cancelling') "
                   "order by id"):
    print(r)