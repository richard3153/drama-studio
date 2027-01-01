"""#429f hand_qc 收严探针：找一条能抓"融合手"的**像素级**判据。

背景（#429d/#429e）：21 点几何量（指骨比、指尖距、指间夹角）对"3 根实体手指被检测器
硬套成 5 指"完全无感——关键点是检测器编出来的，几何关系自然都"正常"。
P47 上肉眼判坏的 5 只手，issues 只有 2 只报得出来。

所以要换到**像素层**：真手指之间有一条暗缝（阴影/背景），融合成一片的手没有。
本脚本对每对相邻指尖，在两点连线上采一条亮度剖面，量"中间相对两端的暗谷深度"。

用法：python _probe_handqc429f.py
输出：每只手三对指缝的 α（谷深），配合肉眼标注定阈值。
"""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services import hand_qc  # noqa: E402

BASE = Path(r"backend/data/projects/47/shots")
# (文件, 肉眼标注) —— 标注只看"手指能不能数清"，不看脸不看衣服
SAMPLES = [
    ("p47_s1_first_00011_.png", "好(20步)", None),
    ("p47_s1_first_00007_.png", "混", None),
    ("p47_s7_first_00009_.png", "混", None),
    ("p47_s15_first_merge_00004_.png", "坏", None),
    ("p47_s1_first_00012_.png", "混", None),
    ("p47_s3_first_00018_.png", "坏", None),
]
PANES = (("index", "middle"), ("middle", "ring"), ("ring", "pinky"))


def valley(img_gray: np.ndarray, a, b, samples: int = 13) -> float:
    """沿 a→b 连线采亮度剖面，返回"中间比两端暗多少"（0~1，越大缝越深）。

    采样用 3×3 均值抗噪；两端各取 3 点均值当基准，中间取最小 3 点均值当谷底。
    """
    h, w = img_gray.shape[:2]
    ax, ay = float(a[0]), float(a[1])
    bx, by = float(b[0]), float(b[1])
    prof = []
    for i in range(samples):
        t = i / (samples - 1)
        x = ax + (bx - ax) * t
        y = ay + (by - ay) * t
        xi, yi = int(round(x)), int(round(y))
        if xi < 1 or yi < 1 or xi >= w - 1 or yi >= h - 1:
            prof.append(None)
            continue
        prof.append(float(img_gray[yi - 1:yi + 2, xi - 1:xi + 2].mean()))
    vals = [v for v in prof if v is not None]
    if len(vals) < 7:
        return -1.0
    arr = np.asarray(vals, dtype=np.float32)
    edge = float(np.mean([arr[:3].mean(), arr[-3:].mean()]))
    k = max(2, len(arr) // 5)
    mid = arr[len(arr) // 2 - k // 2: len(arr) // 2 + k // 2 + 1]
    bottom = float(mid.min()) if len(mid) else float(arr.min())
    rng = float(arr.max() - arr.min()) or 1.0
    return round((edge - bottom) / max(rng, 8.0), 3)


def main() -> None:
    for f, tag, _ in SAMPLES:
        p = BASE / f
        if not p.exists():
            print("缺图", f)
            continue
        img = cv2.imread(str(p))
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        rep = hand_qc.analyze(p)
        print(f"== {f}  [{tag}]  hands={rep['hands']}  {rep['why'][:60]}")
        for i, m in enumerate(rep["per_hand"]):
            # 拿 21 点：analyze 不返回关键点，改用 draw 那条路重新检一次
            hands = hand_qc._detect(img, 0.5, 0.5, 4)
            if i >= len(hands):
                break
            land = hands[i]["land"]
            alphas = {}
            for a, b in PANES:
                alphas[f"{a[:2]}-{b[:2]}"] = valley(gray, land[hand_qc.tip(a)], land[hand_qc.tip(b)])
            vv = [v for v in alphas.values() if v >= 0]
            print(f"   #{i} w={m['w_frac']:.3f} box={[int(v) for v in m['box']]} "
                  f"alpha={alphas} min={round(min(vv), 3) if vv else None} issues={m['issues']}")


if __name__ == "__main__":
    main()
