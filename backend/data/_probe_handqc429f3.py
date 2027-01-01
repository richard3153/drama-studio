"""#429f hand_qc 收严：在**全量首帧**上统计 candidate 判据的分布，避免只用 10 只手定阈值。

要回答的问题：把"最窄指缝 min(gaps)"的门槛从 0.10 收到 0.15，会不会大面积误杀好手？

输出：每个项目每只手的 min(gaps) / gaps 均值 / index÷middle / score / w_frac，末尾给分位数。
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import hand_qc  # noqa: E402

DATA = Path("backend/data/projects")
rows = []
n_img = 0
for proj in sorted(DATA.glob("[0-9]*")):
    for p in sorted((proj / "shots").glob("*_first_*.png")):
        if "_handlock" in p.name or "_lock" in p.name or "_merge" in p.name:
            continue
        n_img += 1
        try:
            rep = hand_qc.analyze(p)
        except Exception as e:  # noqa: BLE001
            print("ERR", p.name, e)
            continue
        for m in rep["per_hand"]:
            g = m.get("gaps") or {}
            if len(g) < 3:
                continue
            sp = m.get("spans") or {}
            im = sp.get("index", 0) / sp["middle"] if sp.get("middle") else 0
            rows.append((proj.name, p.name, m["score"], m["w_frac"],
                         min(g.values()), float(np.mean(list(g.values()))), im,
                         m["issues"]))

print(f"扫了 {n_img} 张首帧，拿到 {len(rows)} 只手的完整指标\n")
rows.sort(key=lambda r: r[4])
print(f"{'proj':>4} {'score':>6} {'w':>6} {'minGap':>7} {'avgGap':>7} {'i/m':>6}  issues / file")
for r in rows:
    print(f"{r[0]:>4} {r[2]:>6.3f} {r[3]:>6.3f} {r[4]:>7.3f} {r[5]:>7.3f} {r[6]:>6.3f}  "
          f"{r[7]} {r[1][:28]}")

if rows:
    mg = np.array([r[4] for r in rows])
    print("\nmin(gaps) 分位:", {q: round(float(np.percentile(mg, q)), 3) for q in (1, 5, 10, 25, 50)})
    im = np.array([r[6] for r in rows])
    print("index/middle 分位:", {q: round(float(np.percentile(im, q)), 3) for q in (50, 90, 95, 99, 100)})
    print("min(gaps)<0.15 的手数:", int((mg < 0.15).sum()), "/", len(mg))
    print("min(gaps)<0.13 的手数:", int((mg < 0.13).sum()), "/", len(mg))
