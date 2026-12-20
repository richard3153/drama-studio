import os
import sqlite3

DB = os.path.join(os.path.dirname(__file__), 'data', 'drama_studio.sqlite3')
c = sqlite3.connect(DB)
rows = list(c.execute(
    "select idx, scene_no, shot_size, camera_move, transition_in, continuity_guidance, "
    "needs_end_frame, (end_frame_path is not null and end_frame_path<>''), "
    "subject_action, dialogue, (first_frame_path<>''), (video_path<>'') "
    "from shots where episode_id=5 order by idx"))
for (idx, sc, sz, cm, ti, cg, ne, ef, act, dlg, ff, vp) in rows:
    print(f"s{idx} sc{sc} [{sz}|{cm}] trans={ti!r} end={ne}/{ef} ff={ff} vid={vp}")
    print(f"   cont={cg!r}")
    print(f"   act={act!r}")
    if dlg:
        print(f"   dlg={dlg!r}")