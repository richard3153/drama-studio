# -*- coding: utf-8 -*-
"""补证片段（49 帧、提示词与首帧同镜头）抽帧：判断 i2v 到底会不会保住首帧的人/衣/背景。"""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.stdout.reconfigure(encoding="utf-8")
OUT = Path(r"D:\WFMJ\drama-studio\docs\img\_acc429n")
SRC = Path(r"D:\WFMJ\drama-studio\backend\data\projects\47\shots\p47_s9_first_00014_handlock.png")
VID = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\output\drama_studio\video_00008_.mp4")
W = 300

cap = cv2.VideoCapture(str(VID))
frames = []
while True:
    ok, f = cap.read()
    if not ok:
        break
    frames.append(f)
cap.release()
print("frames:", len(frames), frames[0].shape)

ref = cv2.imread(str(SRC))
tiles = []


def tile(img, text, w=W):
    t = cv2.resize(img, (w, int(w * img.shape[0] / img.shape[1])))
    bar = np.full((30, w, 3), 20, np.uint8)
    cv2.putText(bar, text, (6, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    return np.vstack([bar, t])


tiles.append(tile(ref, "SRC first frame"))
n = len(frames)
for i in [0, 8, 16, 24, 32, 40, n - 1]:
    tiles.append(tile(frames[i], f"#{i}/{n-1}"))

row = np.hstack(tiles)
cv2.imwrite(str(OUT / "matched_short.jpg"), row, [cv2.IMWRITE_JPEG_QUALITY, 92])
print("saved", row.shape)

# 客观量：首帧 vs 末帧的整体差异、以及躯干区平均色（青袍是 BGR 上 G/B 高的青色）
f0, fl = frames[0].astype(np.float32), frames[-1].astype(np.float32)
print("mean abs diff first-vs-last:", round(float(np.mean(np.abs(f0 - fl))), 2))


def torso_color(img):
    h = img.shape[0]
    reg = img[int(h * 0.45):int(h * 0.62), int(img.shape[1] * 0.30):int(img.shape[1] * 0.70)]
    return [round(float(x), 1) for x in reg.reshape(-1, 3).mean(axis=0)]


print("torso BGR first:", torso_color(frames[0]), " last:", torso_color(frames[-1]))
print("torso BGR src  :", torso_color(ref))
