import sqlite3
p = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"
c = sqlite3.connect(p)
for r in c.execute("select id,project_id,stage,name,content,variables_json from prompt_templates where stage='shot_video' and (project_id is null or project_id=17) order by id"):
    print("===", r[0], "proj", r[1], r[3])
    print(r[4])
    print("VARS:", r[5])
    print()