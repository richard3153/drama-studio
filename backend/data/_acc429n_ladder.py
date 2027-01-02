# -*- coding: utf-8 -*-
"""看"从哪一帧变掉"：按每 10 帧一条阶梯，判断是"渐进漂移"还是"硬切"。"""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
OUT = Path(r"D:\WFMJ\drama-studio\docs\img\_acc429n")
OD = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\output\drama_studio")
CLIPS = {"turbo": OD / "video_00003_.mp4", "ref2va": OD / "video_ref2va_guide_lora4_00002_.mp4",
         "pika6": OD / "video_00007_.mp4", "pika6_r2va": OD / "video_pika_r2v_00001_.mp4",
         "r2v25": OD / "video_r2v_00001_.mp4"}
W = 240


def ladder(path, idxs, tag):
    cap = cv2.VideoCapture(str(path))
    frames = []
    i = 0
    want = set(idxs)
    got = {}
    while True:
        ok, f = cap.read()
        if not ok:
            break
        if i in want:
            got[i] = f.copy()
        i += 1
    cap.release()
    for i in idxs:
        f = got[i]
        h = int(W * f.shape[0] / f.shape[1])
        t = cv2.resize(f, (W, h))
        bar = np.full((28, W, 3), 20, np.uint8)
        cv2.putText(bar, f"#{i}", (6, 21), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
        frames.append(np.vstack([bar, t]))
    row = np.hstack(frames)
    cv2.imwrite(str(OUT / f"ladder_{tag}.jpg"), row, [cv2.IMWRITE_JPEG_QUALITY, 90])
    print(tag, row.shape)


for tag, p in CLIPS.items():
    ladder(p, list(range(0, 124, 10)) + [123], tag)
