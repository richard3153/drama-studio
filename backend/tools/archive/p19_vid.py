import sqlite3, os, sys
c = sqlite3.connect(os.path.join(os.path.dirname(__file__), 'data', 'drama_studio.sqlite3'))
rows = list(c.execute("select idx, video_path, qc_status from shots where episode_id=7 order by idx"))
miss = []
for idx, vp, qc in rows:
    ok = bool(vp) and os.path.exists(vp)
    print(f"s{idx}\t{'OK ' if ok else 'MISS'}\t{qc}\t{vp}")
    if not ok:
        miss.append(idx)
print("missing:", miss)