import sqlite3, os
c = sqlite3.connect(os.path.join(os.path.dirname(__file__), 'data', 'drama_studio.sqlite3'))
for idx, fp, vp, sp, dur in c.execute("select idx, first_frame_path, video_path, shot_size, duration from shots where episode_id=7 and idx>=22 order by idx"):
    print(idx, "ff_exists=", bool(fp) and os.path.exists(fp), "|", fp)
    print("   size=", sp, "dur=", dur, "vid=", vp)