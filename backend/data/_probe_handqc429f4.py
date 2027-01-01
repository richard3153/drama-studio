"""#429f 验收：收严 hand_lock 的筛选口径后，肉眼标注的 10 只手是否都被正确选中。

口径：`issues`（判死/告警）**或** `suspect`（指缝 <0.16，只触发重绘）非空 → 修。
本脚本打每只手的 min(gaps) / issues / suspect / 是否被选中，并核对 `ok` 没被改动。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import hand_lock, hand_qc  # noqa: E402

BASE = Path(r"backend/data/projects/47/shots")
# 肉眼标注：good=手指能数清且形态正常；bad=肉眼崩
S = [
    ("p47_s1_first_00011_.png", {0: "good", 1: "good"}),
    ("p47_s1_first_00007_.png", {0: "good", 1: "good", 2: "bad-3指"}),
    ("p47_s7_first_00009_.png", {0: "bad-4指粗", 1: "bad-鳍"}),
    ("p47_s15_first_merge_00004_.png", {0: "bad-拇指错位"}),
    ("p47_s1_first_00012_.png", {0: "good", 1: "good", 2: "bad-3指"}),
    ("p47_s3_first_00018_.png", {0: "bad-远景"}),
]

hit = miss = false_pos = 0
for f, labels in S:
    p = BASE / f
    if not p.exists():
        continue
    rep = hand_qc.analyze(p)
    picked, _ = hand_lock.hand_targets(p)
    picked_boxes = {(d["box"][0], d["box"][1]) for d in picked}
    print(f"\n== {f}   ok={rep['ok']}  hands={rep['hands']}  suspect={rep.get('suspect')}")
    for i, m in enumerate(rep["per_hand"]):
        g = m.get("gaps") or {}
        mn = min([v for v in g.values() if v] or [1.0])
        is_picked = (int(m["box"][0]), int(m["box"][1])) in picked_boxes
        tag = labels.get(i, "?")
        want = not tag.startswith("good")
        mark = "✓" if is_picked == want else "✗"
        print(f"  {mark} #{i} [{tag}] minGap={mn:.3f} issues={m['issues']} "
              f"suspect={m['suspect']} → 选中={is_picked}")
        if want and is_picked:
            hit += 1
        elif want and not is_picked:
            miss += 1
        elif (not want) and is_picked:
            false_pos += 1
print(f"\n坏手命中 {hit} / 漏 {miss} / 好手误标 {false_pos}")
