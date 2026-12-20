import sqlite3, json
db = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"
c = sqlite3.connect(db); c.row_factory = sqlite3.Row
for r in c.execute("select idx, subject_action, blocking, props_json, characters_json, image_prompt from shots where episode_id=5 and idx in (7,17)"):
    d = dict(r)
    print(f"--- s{d['idx']} ---")
    print("  中文动作:", d["subject_action"])
    print("  action_en:", d.get("action_en"))
    print("  blocking:", d.get("blocking"))
    print("  props:", d["props_json"], " chars:", d["characters_json"])
    print("  prompt:", d["image_prompt"])
    print()
print("列:", [x[1] for x in c.execute("pragma table_info(shots)") if "en" in x[1]])