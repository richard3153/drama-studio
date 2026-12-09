
"""冲击力设计（Impact Design）：命中瞬间的顿帧 / 冲击闪 / 震屏 / 径向拉伸。"""
from __future__ import annotations

import math

import numpy as np
from PIL import Image

# ============ 冲击力设计（Impact Design，#173）============
# 影视/动画里"打得有分量"靠的不是把动作画得更狠，而是**命中那一瞬的节奏与画面处理**：
#   - 顿帧（hit stop）：命中的 2~3 帧画面冻结，力量才"顶得住"
#   - 冲击闪（impact frame）：命中帧插一帧全白/高反差，模拟视网膜过曝
#   - 震屏（screen shake）：命中后画面位移、指数衰减
#   - 径向拉伸（smear）：沿速度方向做缩放模糊，表现爆发
# 这四样扩散模型一件都做不了——它是逐帧独立生成，没有"帧间节奏"的概念，
# 写进提示词只会换来逐帧乱抖。所以提示词层只负责"动作编排"，
# 冲击的**表达**全部在这里做，而且是确定性的。

def _shake(img: np.ndarray, amp: float, phase: float) -> np.ndarray:
    """整幅平移：模拟机器被打到。amp 是像素幅度，phase 决定当前偏移。"""
    if amp < 0.5:
        return img
    h, w, _ = img.shape
    dy = int(round(math.sin(phase * 1.7) * amp))
    dx = int(round(math.cos(phase * 2.3) * amp * 0.7))
    if dy == 0 and dx == 0:
        return img
    out = np.empty_like(img)
    ys = np.clip(np.arange(h) + dy, 0, h - 1)
    xs = np.clip(np.arange(w) + dx, 0, w - 1)
    out = img[ys][:, xs]
    return out


def _flash(img: np.ndarray, k: float) -> np.ndarray:
    """冲击闪：往白里压。k=0 无变化，k=1 全白。"""
    if k <= 0.001:
        return img
    return np.clip(img * (1.0 - k) + k, 0, 1)


def _smear(img: np.ndarray, amount: float, steps: int = 5) -> np.ndarray:
    """径向拉伸模糊：以画面中心为原点做多次缩放叠加。

    真正的径向模糊要按角度积分，太慢；这里用"缩放平均"近似——
    对人物打斗镜头视觉上等价（中心清晰、外圈拉丝），成本是 5 次 resize。
    """
    if amount <= 0.02:
        return img
    h, w, _ = img.shape
    acc = img.astype(np.float32)
    for i in range(1, steps + 1):
        s = 1.0 + amount * 0.06 * i            # 每层放大一点点，叠出速度感
        nh, nw = max(8, int(h * s)), max(8, int(w * s))
        up = np.asarray(Image.fromarray((img * 255).astype(np.uint8)).resize(
            (nw, nh), Image.BILINEAR), np.float32) / 255.0
        y0 = (nh - h) // 2
        x0 = (nw - w) // 2
        acc += up[y0:y0 + h, x0:x0 + w]
    return np.clip(acc / (steps + 1), 0, 1)


def apply_impact(img: np.ndarray, t: float, hit_t: float, cfg: dict,
                 fps: int = 16) -> np.ndarray:
    """在命中前后施加冲击处理。t/hit_t 单位秒。

    时间轴（dt = t - hit_t）：
      dt < 0            还没打到，不动
      第一帧             冲击闪拉满 + 一点拉伸（这是"视网膜过曝"的那一帧）
      hold 内其余帧      闪退到 10%，靠重复帧本身表达"顶住"
      hold ~ 0.5s       震屏 + 拉伸，按 (1-d)^2 衰减

    第一版把 flash 全段拉平到 0.55，实测整片变灰雾而不是"闪"——冲击闪的关键是
    **一帧极亮、下一帧立刻掉下去**，中间态只会像蒙了层脏玻璃。
    """
    dt = t - hit_t
    if dt < -0.02 or dt > 0.6:
        return img
    hold = float(cfg.get("hold", 0.10))
    flash = float(cfg.get("flash", 0.78))
    shake = float(cfg.get("shake", 1.0))
    smear = float(cfg.get("smear", 0.35))
    out = img
    frame = 1.0 / max(int(fps or 16), 1)
    if dt <= hold:
        first = dt < frame * 0.6          # 命中第一帧
        k = flash if first else flash * 0.10
        if smear > 0:
            out = _smear(out, smear * (0.9 if first else 0.45))
        out = _flash(out, k)
        out = _shake(out, (3.0 if first else 2.0) * shake, dt * 40)
    else:
        d = (dt - hold) / max(0.5 - hold, 1e-3)      # 0→1 衰减
        decay = (1.0 - d) ** 2
        if smear > 0:
            out = _smear(out, smear * decay * 0.55)
        out = _shake(out, 16.0 * shake * decay, dt * 26)
        out = _flash(out, 0.10 * flash * decay)
    return out
