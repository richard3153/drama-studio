"""#429f hand_qc 收严探针 v2：直接打印指缝剖面的原始形状。

v1（暗谷深度）失败：负值乱跳，说明"指缝一定暗"的假设不成立（逆光/亮背景都会翻）。
v2 改看**剖面的形状特征**，一次拿三个候选量：
  · tv   相邻差分绝对值之和（融合=平滑，TV 小；分离=两次跳变，TV 大）
  · rng  极差
  · cut  Canny 边缘图在这条线上的穿越次数（分离≈2 次，融合=0）
"""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import hand_qc  # noqa: E402

BASE = Path(r"backend/data/projects/47/shots")
# 肉眼标注（只看手指能否数清）：good / bad，后缀说明哪类缺陷
SAMPLES = [
    ("p47_s1_first_00011_.png", {0: "good", 1: "good"}),
    ("p47_s1_first_00007_.png", {0: "good", 1: "good", 2: "bad-3指"}),
    ("p47_s7_first_00009_.png", {0: "bad-4指粗", 1: "bad-鳍"}),
    ("p47_s15_first_merge_00004_.png", {0: "bad-拇指错位"}),
    ("p47_s1_first_00012_.png", {0: "good", 1: "good", 2: "bad-3指"}),
    ("p47_s3_first_00018_.png", {0: "bad-远景"}),
]
PANES = (("index", "middle"), ("middle", "ring"), ("ring", "pinky"))


def profile_metrics(gray, edge, a, b, samples=15):
    h, w = gray.shape[:2]
    prof, ecut = [], 0
    for i in range(samples):
        t = i / (samples - 1)
        x = int(round(a[0] + (b[0] - a[0]) * t))
        y = int(round(a[1] + (b[1] - a[1]) * t))
        if x < 1 or y < 1 or x >= w - 1 or y >= h - 1:
            prof.append(np.nan)
            continue
        prof.append(float(gray[y - 1:y + 2, x - 1:x + 2].mean()))
        if edge[y, x] > 0 and 0 < i < samples - 1:
            ecut += 1
    arr = np.asarray(prof, dtype=np.float32)
    if np.isnan(arr).any():
        arr = arr[~np.isnan(arr)]
    if len(arr) < 8:
        return None
    d = np.abs(np.diff(arr))
    return {"tv": round(float(d.sum()), 1), "rng": round(float(arr.max() - arr.min()), 1),
            "cut": ecut, "dmax": round(float(d.max()), 1),
            "shape": "".join(_bar(v, arr) for v in arr)}


def _bar(v, arr):
    lo, hi = float(arr.min()), float(arr.max())
    if hi - lo < 1e-6:
        return "-"
    k = (v - lo) / (hi - lo)
    return " .:-=+*#%@"[min(9, int(k * 9.99))]


def main():
    for f, labels in SAMPLES:
        p = BASE / f
        if not p.exists():
            print("缺图", f)
            continue
        img = cv2.imread(str(p))
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        edge = cv2.Canny(gray, 40, 110)
        hands = hand_qc._detect(img, 0.5, 0.5, 4)
        print(f"\n===== {f}")
        for i, hd in enumerate(hands):
            land = hd["land"]
            tag = labels.get(i, "?")
            alphas = {}
            shapes = []
            for a, b in PANES:
                mm = profile_metrics(gray, edge, land[hand_qc.tip(a)], land[hand_qc.tip(b)])
                key = f"{a[:2]}-{b[:2]}"
                if mm:
                    alphas[key] = (mm["tv"], mm["rng"], mm["cut"], mm["dmax"])
                    shapes.append(f"{key}:{mm['shape']}")
            print(f"  #{i} [{tag}]")
            print(f"     tv/rng/cut/dmax = {alphas}")
            for s in shapes:
                print(f"     {s}")


if __name__ == "__main__":
    main()
