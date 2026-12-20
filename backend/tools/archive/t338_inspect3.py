import sqlite3, json
db = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"
c = sqlite3.connect(db)
c.row_factory = sqlite3.Row
rows = c.execute("select * from shots where episode_id=5 and idx in (1,9,13) order by idx").fetchall()
for r in rows:
    d = dict(r)
    print(f"--- s{d['idx']} id={d['id']} ---")
    for k in ("shot_size", "framing_start", "framing_end", "camera_move", "duration",
              "cut_reason", "scene_no", "props_json", "characters_json"):
        print(f"  {k}: {d.get(k)}")
    print(f"  subject_action: {d.get('subject_action')}")
    print(f"  image_prompt:\n    {d.get('image_prompt')}")
    print(f"  video_prompt: {str(d.get('video_prompt'))[:300]}")
    print()