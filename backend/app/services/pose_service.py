"""双人/单人 openpose 骨架图生成（COCO-18，纯代码绘制，不依赖任何模型）。

【为什么要它】局部特写里 Qwen 没有"第二具身体"的概念：项目 7 s26/s27（掐喉）反复出成
"他自己托着下巴/掐自己"。单靠提示词描述"别人的手"没有用，必须给结构硬约束。

【为什么不是从图里提骨架】`OpenposePreprocessor` 需要一个"已经画对的源图"，是个死循环；
这里直接按关键点坐标画，姿态完全可控，也符合"结构交给代码"的既定原则。

【坐标系】所有关键点用 0~1 归一化坐标，渲染时按目标宽高缩放。画布外（越界）的点照样画，
出画部分自然被裁掉 —— 用来表示"身体在画外、只有手臂进画"。

【格式】必须用 OpenPose 官方 18 色 + 官方 limbs 顺序，ControlNet 是靠颜色认关键点类型的，
自己配一套颜色模型读不懂。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

# OpenPose COCO-18 官方配色（不要改）
_COLORS = [(255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0), (170, 255, 0),
           (85, 255, 0), (0, 255, 0), (0, 255, 85), (0, 255, 170), (0, 255, 255),
           (0, 170, 255), (0, 85, 255), (0, 0, 255), (85, 0, 255), (170, 0, 255),
           (255, 0, 170), (255, 0, 85), (255, 0, 255)]

# 骨骼连接（OpenPose COCO-18 官方 limbs）
_LIMBS = [(1, 2), (1, 5), (2, 3), (3, 4), (5, 6), (6, 7), (1, 8), (8, 9), (9, 10),
          (1, 11), (11, 12), (12, 13), (1, 0), (0, 14), (14, 16), (0, 15), (15, 17)]

# 关键点序号：0 鼻 1 颈 2 右肩 3 右肘 4 右腕 5 左肩 6 左肘 7 左腕
#            8 右髋 9 右膝 10 右踝 11 左髋 12 左膝 13 左踝 14 右眼 15 左眼 16 右耳 17 左耳
_KP = {"nose": 0, "neck": 1, "r_sh": 2, "r_el": 3, "r_wr": 4, "l_sh": 5, "l_el": 6,
       "l_wr": 7, "r_hip": 8, "r_knee": 9, "r_ank": 10, "l_hip": 11, "l_knee": 12,
       "l_ank": 13, "r_eye": 14, "l_eye": 15, "r_ear": 16, "l_ear": 17}


def _p(x: float, y: float) -> tuple[float, float]:
    return (x, y)


# ── 姿态配方库（0~1 归一化坐标） ────────────────────────────────────────────
# throat_grip：掐喉特写。A（掐人者）站在画外左下方，只有一条前伸的手臂进画；
# B（被掐者）仰头，只给头/颈/双肩（不给腿脚——给了模型一定会画全身，特写就废了）。
POSE_LIB: dict[str, dict] = {
    "throat_grip": {
        "note": "双人掐喉特写：前景一条手臂掐住中景仰起的脖子，两人只到肩",
        # 这组数值是实测过的一版（720×1280 下等价于 肩(150,900) 肘(330,760) 腕(505,600)），
        # 用来跑 SDXL openpose 拿到了"仰头 + 手掌扣喉 + 手臂自左下伸入"的正确姿态，
        # 别凭感觉改——腕点往左挪 0.1 手臂就够不到脖子，往右挪就变成掐自己。
        "a": {  # 掐人者（身体在画外，只有手臂进画）
            "r_sh": _p(0.208, 0.703), "r_el": _p(0.458, 0.594), "r_wr": _p(0.701, 0.469),
        },
        "b": {  # 被掐者（仰头，只给头/颈/双肩）
            "nose": _p(0.653, 0.355), "neck": _p(0.683, 0.457),
            "r_eye": _p(0.694, 0.338), "l_eye": _p(0.628, 0.344),
            "r_ear": _p(0.772, 0.389), "l_ear": _p(0.583, 0.395),
            "r_sh": _p(0.833, 0.504), "l_sh": _p(0.539, 0.508),
        },
    },
    "throat_grip_xl": {  # 手腕压得更实，适合"手指深陷"的镜
        "note": "同上，但腕点压在颈正中，手指更明确地扣住喉咙",
        "a": {"r_sh": _p(0.208, 0.720), "r_el": _p(0.458, 0.610), "r_wr": _p(0.715, 0.480)},
        "b": {
            "nose": _p(0.650, 0.340), "neck": _p(0.685, 0.452),
            "r_eye": _p(0.692, 0.322), "l_eye": _p(0.626, 0.328),
            "r_ear": _p(0.770, 0.374), "l_ear": _p(0.581, 0.380),
            "r_sh": _p(0.832, 0.497), "l_sh": _p(0.537, 0.501),
        },
    },
}


def render_pose(recipe: str | dict, width: int, height: int, out_path: str | Path,
                line_width: int | None = None, dot: int | None = None) -> Path:
    """把姿态配方渲染成 openpose 骨架图（黑底彩线，OpenPose 官方配色）。"""
    spec = POSE_LIB[recipe] if isinstance(recipe, str) else recipe
    w, h = int(width), int(height)
    lw = line_width or max(4, round(w / 90))
    r = dot or max(6, round(w / 72))

    people: list[dict[int, tuple[float, float]]] = []
    for key in ("a", "b", "c", "d"):
        if key not in spec:
            continue
        pts: dict[int, tuple[float, float]] = {}
        for name, (nx, ny) in spec[key].items():
            pts[_KP[name]] = (nx * w, ny * h)
        people.append(pts)

    img = Image.new("RGB", (w, h), (0, 0, 0))
    dr = ImageDraw.Draw(img)
    for pts in people:
        for a, b in _LIMBS:
            if a in pts and b in pts:
                dr.line([pts[a], pts[b]], fill=_COLORS[a], width=lw)
    for pts in people:
        for i, p in pts.items():
            dr.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=_COLORS[i])

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    return out


def pose_path_for_shot(shot_dir: str | Path, shot_idx: int, recipe: str = "throat_grip",
                       width: int = 720, height: int = 1280) -> Path:
    """按镜号落一个稳定的骨架图文件名，便于和首帧同名配套。"""
    out = Path(shot_dir) / f"s{shot_idx}_pose_{recipe}.png"
    return render_pose(recipe, width, height, out)