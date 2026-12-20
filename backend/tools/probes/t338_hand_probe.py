"""#338 hand_qc 换判据前的标定：量"指缝间距"与"相邻指向量夹角"的正常分布。

用法：python _t338_hand_probe.py [episode_id...]
默认量 project 18 ep5(5) 与 project 19 ep7(7) 的全部首帧。
"""
import math
import sqlite3
import sys

import cv2
import numpy as np

sys.path.insert(0, r"D:\WFMJ\drama-studio\backend")
from app.services import hand_qc as HQ  # noqa: E402

DB = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"
EPS = [int(x) for x in sys.argv[1:]] or [5, 7]

PAIRS = [("index", "middle"), ("middle", "ring"), ("ring", "pinky")]


def tip(i):
    return {"thumb": 4, "index": 8, "middle": 12, "ring": 16, "pinky": 20}[i]


def mcp(i):
    return {"thumb": 2, "index": 5, "middle": 9, "ring": 13, "pinky": 17}[i]


def extra(land, world, m):
    palm = float(np.linalg.norm(land[9][:2] - land[0][:2])) or 1.0
    out = {}
    for a, b in PAIRS:
        da = float(np.linalg.norm(land[tip(a)][:2] - land[tip(b)][:2])) / palm
        va = land[tip(a)][:2] - land[mcp(a)][:2]
        vb = land[tip(b)][:2] - land[mcp(b)][:2]
        na, nb = np.linalg.norm(va), np.linalg.norm(vb)
        ang = math.degrees(math.acos(max(-1, min(1, float(np.dot(va, vb) / (na * nb)))))) if na > 1e-6 and nb > 1e-6 else -1
        out[f"{a}-{b}"] = (round(da, 3), round(ang, 1),
                           round(abs(m["spans"][a] - m["spans"][b]), 3),
                           round(min(m["straight"][a], m["straight"][b]), 2))
    return out


c = sqlite3.connect(DB)
rows = []
for eid in EPS:
    for idx, fp in c.execute("select idx, first_frame_path from shots where episode_id=? order by idx", (eid,)):
        if fp:
            rows.append((eid, idx, fp))

print(f"共 {len(rows)} 帧待量\n")
allrec = []
for eid, idx, fp in rows:
    img = cv2.imread(str(fp))
    if img is None:
        print(f"  ep{eid} s{idx} 读不到图")
        continue
    hands = HQ._detect(img)
    if not hands:
        continue
    for h in hands:
        m = HQ._measure_one(h["land"], h["world"])
        ex = extra(h["land"], h["world"], m)
        wf = (h["box"][2] - h["box"][0]) / img.shape[1]
        print(f"ep{eid} s{idx} score={h['score']:.2f} w={wf:.2f} straight="
              f"{ {k: v for k, v in m['straight'].items()} }")
        for k, v in ex.items():
            print(f"    {k}: gap={v[0]} ang={v[1]}° dSpan={v[2]} straightMin={v[3]}")
            allrec.append((k, v[0], v[1], v[2], v[3]))

print("\n=== 汇总（gap / ang / dSpan 的分位） ===")
for k in [f"{a}-{b}" for a, b in PAIRS]:
    sub = [r for r in allrec if r[0] == k]
    if not sub:
        continue
    gaps = sorted(x[1] for x in sub)
    angs = sorted(x[2] for x in sub)
    ds = sorted(x[3] for x in sub)
    q = lambda arr, p: arr[min(len(arr) - 1, int(len(arr) * p))]
    print(f"{k}  n={len(sub)}  gap min={gaps[0]} p10={q(gaps,.1)} p50={q(gaps,.5)} max={gaps[-1]}"
          f" | ang min={angs[0]} p50={q(angs,.5)} max={angs[-1]}"
          f" | dSpan min={ds[0]} p50={q(ds,.5)} max={ds[-1]}")