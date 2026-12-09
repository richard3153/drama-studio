"""接触动力学·程序层（#176）：受力的"重量"和"卡感"。

**和 #173 冲击力的分工（必须分清，否则两套抖动打架）。**
- #173 impact 管的是**表达的强度**：打击/撞击那一下的闪白、震屏、径向拉伸、顿帧。
- 这里管的是**接触是否成立**：人落地/坐下/跪下时身体压下去的那点重量，抓住/攥住
  那一下的"卡"。全是幅度极小、方向单一的处理，绝不叠闪白。

所以两者**互斥**：`plan_contact` 先问一句"这镜有冲击吗"，有就直接让位。
一镜里既闪白又下沉又震屏，只会糊成一团，什么都看不出来。

**为什么不都交给提示词。** 接触形变本身（皮肤被攥出凹陷、布料绷紧）模型能画一部分，
那部分写进提示词；但"重量落下来"是**时间轴上的事**——帧与帧之间整体沉一下再回弹，
或者抓的那一下卡住一帧。扩散模型逐帧独立生成，画不出"相对于上一帧的位移"。
这一点和 #173 顿帧、#170 速度矢量是同一个结论。

**幅度定得很小是有意的。** weight 峰值 2.6px、回弹 -0.9px（16fps 下约 60ms 沉下去、
300ms 弹回）；grip 只卡 1 帧。再大就会像信号不稳，而不是重量。
"""
from __future__ import annotations

import numpy as np

# 数值都按 480×832 / 16fps 调过；换画幅按短边等比缩放（_scale_px）
_BASE_SHORT = 480

CONTACT_KINDS = ("grip", "weight", "open")


def _scale_px(px: float, w: int, h: int) -> float:
    return px * (min(int(w or _BASE_SHORT), int(h or _BASE_SHORT)) / _BASE_SHORT)


def plan_contact(shot, cfg: dict | None = None, impact: dict | None = None,
                 w: int = 480, h: int = 832) -> dict | None:
    """给这一镜算接触参数。返回 None = 这镜不做接触处理。

    impact 非空直接让位（见模块 docstring）：冲击镜的"力量感"由闪白/震屏表达，
    再加一层下沉会互相抵消。
    """
    cfg = cfg or {}
    if impact:
        return None
    kind = str(getattr(shot, "contact_kind", "") or "").strip().lower()
    if kind not in CONTACT_KINDS:
        return None
    dur = float(getattr(shot, "duration", 0) or 0) or 4.0
    at = float(getattr(shot, "contact_at", 0) or 0) or dur * 0.5
    at = min(max(at, 0.2), max(dur - 0.2, 0.2))
    if kind == "weight":
        return {
            "kind": "weight",
            "at": at,
            "sag": _scale_px(float(cfg.get("contact_sag", 2.6)), w, h),
            "rebound": _scale_px(float(cfg.get("contact_rebound", 0.9)), w, h),
            "settle": float(cfg.get("contact_settle", 0.45)),
        }
    if kind == "grip":
        return {
            "kind": "grip",
            "at": at,
            # 抓/掐/拽的那一下卡一帧：电影里抓握镜头常用这一下"顶住"
            "hold": float(cfg.get("contact_grip_hold", 0.06)),
            "push": _scale_px(float(cfg.get("contact_push", 1.4)), w, h),
        }
    # open（推门/掀盖/拔刀/拉抽屉）：纯提示词，程序层不动画面
    return None


def _shift_y(img: np.ndarray, px: float) -> np.ndarray:
    """整幅垂直平移（正=向下），边缘复制填充，不出现黑边。"""
    n = int(round(px))
    if n == 0:
        return img
    out = np.empty_like(img)
    h = img.shape[0]
    if n > 0:
        n = min(n, h - 1)
        out[:n] = img[0]
        out[n:] = img[:h - n]
    else:
        n = min(-n, h - 1)
        out[h - n:] = img[-1]
        out[:h - n] = img[n:]
    return out


def _shift_x(img: np.ndarray, px: float) -> np.ndarray:
    """整幅水平平移（正=向右），用于 grip 的"被拽一把"。"""
    n = int(round(px))
    if n == 0:
        return img
    out = np.empty_like(img)
    w = img.shape[1]
    if n > 0:
        n = min(n, w - 1)
        out[:, :n] = img[:, :1]
        out[:, n:] = img[:, :w - n]
    else:
        n = min(-n, w - 1)
        out[:, w - n:] = img[:, -1:]
        out[:, :w - n] = img[:, n:]
    return out


def apply_contact(img: np.ndarray, t: float, cfg: dict, fps: int = 16) -> np.ndarray:
    """按 plan_contact 的结果处理这一帧。cfg 里 at=接触时刻（秒）。"""
    at = float(cfg.get("at", 0) or 0)
    dt = t - at
    if dt < 0 or dt > 0.8:
        return img
    kind = cfg.get("kind")
    if kind == "weight":
        sag = float(cfg.get("sag", 2.6))
        rebound = float(cfg.get("rebound", 0.9))
        settle = max(float(cfg.get("settle", 0.45)), 1e-3)
        if dt < 0.10:
            # 压下去：0 → sag（接触后 100ms 内完成，人落地的冲击就是这么短）
            k = dt / 0.10
            return _shift_y(img, sag * k)
        # 弹回：阻尼余弦，过冲一点再归位。
        # 曲线必须满足三件事：d=0 从 sag 接上（不能跳）、d=1 回到 0（否则 settle
        # 之后到 0.8s 之间会常驻一个偏移，然后突然跳回原位）、中间有一次向上过冲。
        # 试过 `sag*cos(pi*d*1.15) - ...`：d=1 时残留 -0.86*sag，就是那个"跳一下"。
        d = min((dt - 0.10) / max(settle - 0.10, 1e-3), 1.0)
        off = ((sag + rebound) * (1 - d) ** 2 * np.cos(2 * np.pi * 0.8 * d)
               - rebound * (1 - d))
        return _shift_y(img, off)
    if kind == "grip":
        push = float(cfg.get("push", 1.4))
        hold = float(cfg.get("hold", 0.06))
        if dt <= hold:
            # 抓住那一下：整幅被轻微带偏一点（方向固定向右，无锚点只能做整体）
            return _shift_x(img, push * (1 - dt / max(hold, 1e-3)))
        d = min((dt - hold) / 0.30, 1.0)
        # 衰减起点给 0.6 而不是更低：hold 只有一帧，卡帧之后的第一帧必须还能
        # 看到"被带走"的痕迹，否则整条 grip 链子在 16fps 下只剩一帧静帧
        return _shift_x(img, push * 0.6 * (1 - d) ** 2)
    return img