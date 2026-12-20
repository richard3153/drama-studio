import sqlite3, json
p = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"
c = sqlite3.connect(p)
for r in c.execute("select id,name,prompt_json,base_prompt from scenes where project_id=17"):
    print("==", r[0], r[1])
    print("PROMPT_JSON:", (r[2] or "")[:400])
    print("BASE:", (r[3] or "")[:300])
    print()