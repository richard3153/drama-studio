"""定格兜底镜的"真运镜"（#297）。

问题：没有 i2v 视频的镜头，渲染器一直是 `-loop 1` 冻结帧 —— 34 镜里 33 镜没有视频，
成片就是"33 张幻灯片 + 1 段动态"。用户看到的就是"图片根本没动"。

这条路径不碰模型、不加时长，只是把一张静图按镜头序号分配四种缓动：
    in 缓推 / out 缓拉 / left 左移 / right 右移
外加极轻的呼吸（亮度 1–2% 起伏），让画面在动，而不是定格。

口径：
- 只用 zoompan（缩放带亚像素平滑），不用 crop+位移（会抖）；
- 幅度默认 10%（`fx.motion.zoom`），再大就不是"呼吸"而是"推镜"；
- **有真视频时这条完全不生效**，所以不会两套运动打架。
"""
from __future__ import annotations

MODES = ("in", "out", "left", "right")


def pick_mode(shot_idx: int) -> str:
    """按镜头序号轮换运镜，避免整集同一个方向推——连续四镜同向推会像在放大。"""
    try:
        return MODES[int(shot_idx) % len(MODES)]
    except Exception:
        return "in"


def still_filter(w: int, h: int, fps: float, dur: float, *, zoom: float = 0.10,
                 pan: float = 0.4, mode: str = "in") -> str:
    """静图 → 带缓动的视频滤镜（输出 w×h、fps、时长 dur）。

    zoompan 的 `on` 是输出帧号，所以整条运动是"帧号线性映射"，不会因为编码器
    丢帧而变速；输入先放大 2 倍，让 1.0–1.1 的缩放在原分辨率下是亚像素级的。
    """
    dur = max(0.2, float(dur))
    n = max(2, int(round(dur * fps)))
    zmax = 1.0 + max(0.0, min(0.30, float(zoom)))
    amp = max(0.0, min(1.0, float(pan)))
    w2, h2 = int(w * 2), int(h * 2)
    cx = "iw/2-(iw/zoom/2)"
    cy = "ih/2-(ih/zoom/2)"
    if mode == "out":
        z = f"max({zmax:.4f}-{(zmax - 1.0):.4f}*on/{n},1.0)"
        x, y = cx, cy
    elif mode == "left":
        z = f"{1.0 + (zmax - 1.0) * 0.55:.4f}"
        x = f"(iw-iw/zoom)*(1-on/{n})*{amp:.3f}"
        y = cy
    elif mode == "right":
        z = f"{1.0 + (zmax - 1.0) * 0.55:.4f}"
        x = f"(iw-iw/zoom)*on/{n}*{amp:.3f}"
        y = cy
    else:
        z = f"min(1.0+{(zmax - 1.0):.4f}*on/{n},{zmax:.4f})"
        x, y = cx, cy
    return (f"scale={w2}:{h2}:force_original_aspect_ratio=increase,"
            f"crop={w2}:{h2},"
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={w}x{h}:fps={fps:.4f}")


def interp_clause(fps: float, speed: float) -> str:
    """慢放镜的光学插帧：先按 fps/speed 的频率插出足够多的帧，再把 PTS 拉长。

    顺序很关键（踩过）：先 setpts 拉长再插帧，等于在**重复帧**之间插帧，插出来的
    还是重复帧（1/2 是静止的）；必须先插帧、后拉长，运动才是连续的。
    """
    if speed >= 0.995 or speed <= 0.0:
        return ""
    tgt = max(8.0, min(120.0, fps / speed))
    return (f"minterpolate=fps={tgt:.3f}:mi_mode=mci:mc_mode=aobmc:"
            f"me_mode=bidir:vsbmc=1")