# -*- coding: utf-8 -*-
"""#429n 第 5 项：三档（含 r2v）抽样画质/一致性验收 —— 抽帧 + 客观指标。

只做两件事：
1. 每个片段按 5%/25%/50%/75%/95% 抽 5 帧，拼成横向对照条（附首帧参考图）；
2. 算三个和"画质塌没塌"直接相关的数：清晰度（Laplacian 方差）、
   帧间运动量（相邻帧平均绝对差）、以及"冻帧率"（运动量 < 0.5 的帧对占比）。

为什么不用 ffmpeg：这台机器 C:\\ffmpeg 是空壳目录，没有二进制。cv2 5.1.0 能读 mp4。
"""
import json
import sys
from pathlib import Path

import cv2
import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

OUT = Path(r"D:\WFMJ\drama-studio\docs\img\_acc429n")
OUT.mkdir(parents=True, exist_ok=True)
SRC = Path(r"D:\WFMJ\drama-studio\backend\data\projects\47\shots\p47_s9_first_00014_handlock.png")

OD = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\output\drama_studio")
CLIPS = [
    ("turbo", "turbo 4步（基准）", OD / "video_00003_.mp4", 427.6),
    ("ref2va", "ref2va 4步（基准）", OD / "video_ref2va_guide_lora4_00002_.mp4", 408.1),
    ("pika6", "pika6 6步", OD / "video_00007_.mp4", 558.4),
    ("pika6_r2va", "pika6_ref2va 6步", OD / "video_pika_r2v_00001_.mp4", 516.0),
    ("r2v25", "纯 r2v 25步", OD / "video_r2v_00001_.mp4", 1841.7),
]

PICK = (0.05, 0.25, 0.50, 0.75, 0.95)
THUMB_W = 360


def load_all_frames(path: Path):
    cap = cv2.VideoCapture(str(path))
    fps = cap.get(cv2.CAP_PROP_FPS)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frames = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        frames.append(f)
    cap.release()
    return frames, fps, n


def label(img, text):
    h, w = img.shape[:2]
    bar = np.full((34, w, 3), 20, np.uint8)
    cv2.putText(bar, text, (8, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (255, 255, 255), 1, cv2.LINE_AA)
    return np.vstack([bar, img])


def main():
    ref = cv2.imread(str(SRC))
    ref_thumb = cv2.resize(ref, (THUMB_W, int(THUMB_W * ref.shape[0] / ref.shape[1])))
    ref_thumb = label(ref_thumb, "SRC first frame")

    rows, metrics = [], []
    for key, name, path, secs in CLIPS:
        if not path.exists():
            print(f"MISSING {path}")
            continue
        frames, fps, ncount = load_all_frames(path)
        total = len(frames)
        h, w = frames[0].shape[:2]

        # 清晰度：每帧 Laplacian 方差（只要 0~1 的相对量，不做绝对判定）
        sharp = np.array([cv2.Laplacian(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY),
                                        cv2.CV_64F).var() for f in frames])
        # 运动量：相邻帧平均绝对差（0~255）
        motion = np.array([float(np.mean(cv2.absdiff(frames[i - 1], frames[i])))
                           for i in range(1, total)])
        frozen = float(np.mean(motion < 0.5) * 100)

        thumbs = []
        for p in PICK:
            idx = min(total - 1, int(round(p * (total - 1))))
            t = cv2.resize(frames[idx], (THUMB_W, int(THUMB_W * h / w)))
            thumbs.append(label(t, f"{int(p*100)}%  #{idx}"))
        row = np.hstack([ref_thumb] + thumbs)
        rows.append(label(row, f"{name}   {w}x{h}  {total}f"))

        m = {
            "key": key, "name": name, "file": path.name, "w": w, "h": h,
            "frames": total, "fps": round(float(fps), 2),
            "size_mb": round(path.stat().st_size / 1048576, 2),
            "secs_gen": secs,
            "sharp_mean": round(float(sharp.mean()), 1),
            "sharp_min": round(float(sharp.min()), 1),
            "sharp_p10": round(float(np.percentile(sharp, 10)), 1),
            "motion_mean": round(float(motion.mean()), 2),
            "frozen_pct": round(frozen, 1),
        }
        metrics.append(m)
        print(json.dumps(m, ensure_ascii=False))

        cv2.imwrite(str(OUT / f"strip_{key}.jpg"), row, [cv2.IMWRITE_JPEG_QUALITY, 92])

    if rows:
        sheet = np.vstack([np.pad(r, ((0, 12), (0, 0), (0, 0)), constant_values=0) for r in rows])
        cv2.imwrite(str(OUT / "sheet_all.jpg"), sheet, [cv2.IMWRITE_JPEG_QUALITY, 90])
        print("sheet_all:", sheet.shape)

    (OUT / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=1), "utf-8")
    print("OUT:", OUT)


if __name__ == "__main__":
    main()
