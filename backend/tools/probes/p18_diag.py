import os
import sqlite3

DB = os.path.join(os.path.dirname(__file__), 'data', 'drama_studio.sqlite3')
c = sqlite3.connect(DB)
cols = [r[1] for r in c.execute("PRAGMA table_info(shots)")]
print("episodes:", list(c.execute("select id, project_id, title, shot_count from episodes where project_id=18")))
sfx = [x for x in ("transition_in", "continuity", "match_cut", "needs_end_frame", "end_frame_path",
                   "blocking", "camera_move", "shot_size", "scene_name", "int_ext", "time_of_day") if x in cols]
print("cols:", sfx)
q = ("select idx, scene_no, shot_size, camera_move, " + ",".join(sfx) +
     ", subject_action, dialogue, first_frame_path, video_path from shots where episode_id=5 order by idx")
for row in c.execute(q):
    print("----")
    print(row)