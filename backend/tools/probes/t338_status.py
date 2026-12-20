import sqlite3, os, json
db = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"
c = sqlite3.connect(db)
q = lambda s, *a: c.execute(s, a).fetchall()

print("== ep5 (project 18) ==")
rows = q("select idx, shot_size, video_path, first_frame_path, cut_reason, substr(image_prompt,1,0) from shots where episode_id=5 order by idx")
novid = [r[0] for r in rows if not r[2]]
nofirst = [r[0] for r in rows if not r[3]]
nowhy = [r[0] for r in rows if not (r[4] or "").strip()]
print(f"镜数 {len(rows)} 缺视频 {novid} 缺首帧 {nofirst} 缺切镜理由 {len(nowhy)}")

print("\n== ep5 各场景开场镜 ==")
rows2 = q("select scene_no, idx, shot_size from shots where episode_id=5 order by scene_no, idx")
seen = set()
for sc, idx, sz in rows2:
    if sc not in seen:
        seen.add(sc)
        print(f"  {sc} 开场 s{idx} = {sz}")

print("\n== ep5 成片/剪辑 ==")
for f in ["export/final_ep5.mp4", "export/final_ep5_edit.mp4"]:
    p = os.path.join(r"D:\WFMJ\drama-studio\backend\data\projects\18", f)
    print(f"  {f}: {'存在 ' + str(round(os.path.getsize(p)/1e6,1)) + 'MB' if os.path.exists(p) else '缺失'}")

print("\n== P19 ep1 ==")
for eid, in q("select id from episodes where project_id=19"):
    rows = q("select idx, shot_size, qc_note, video_path from shots where episode_id=? order by idx", eid)
    fails = [r[0] for r in rows if r[2] and ("fail" in str(r[2]).lower())]
    print(f"  ep{eid}: {len(rows)} 镜, qc含fail {fails}, 有视频 {sum(1 for r in rows if r[3])}")

print("\n== ep5 特写/近景分布 ==")
for sz, n in q("select shot_size, count(*) from shots where episode_id=5 group by shot_size order by count(*) desc"):
    print(f"  {sz}: {n}")