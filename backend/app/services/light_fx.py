"""光影连续性·程序层（#175）：帧级去闪烁 + 色偏回正。

**为什么这条必须由程序做，而不是靠提示词。**
i2v 模型逐帧独立生成，每一帧都重新"猜"一次曝光和色温：同一镜里光线会忽明忽暗
（flicker），色温会缓慢漂移（一趟 3 秒的镜头能从中性偏到发青）。在提示词里写
"exposure consistent" 对逐帧采样的扩散模型基本无效——它每帧都重新读一遍指令。
`light_grades.py` 里也早有结论：视频提示词塞调色词，会让模型每帧重新想颜色，
反而更闪。所以文字侧只保留"保持首帧"的约束句，真正的稳定交给 numpy。

**目标值的取舍（踩过一版）**：第一版用滚动中值当目标，想着"不受闪电/闪光拖累"。
但交替闪烁（亮-暗-亮-暗）的滚动窗口里多数派会来回翻转，中值跟着来回跳，
结果矫正量也跟着跳，闪烁几乎没被压下去（实测 0.092 → 0.083，等于没做）。
所以改成**全片中值当目标**：它是这一镜的"基准曝光"，交替抖动会被干净反相抵消。
代价是镜头内部真有大幅明暗变化（有人开灯，后半段亮 2 倍）时会被削掉一部分——
但 max_gain 只有 10%，2 倍的变化压完还是 1.8 倍，观感不受影响。

**不改意图亮度**：目标是这镜自己的中值，不是某个固定值。全片压黑还是全片过曝，
都原样保留，只把"帧与帧之间的不一致"抹掉。
"""
from __future__ import annotations

import numpy as np
from PIL import Image

# 统计用的降采样尺寸：64×64 足够代表整帧曝光，再大只是浪费解码时间
_STAT_SIZE = (64, 64)
_LUMA = np.array([0.299, 0.587, 0.114], np.float32)


def _stat(path) -> tuple[float, np.ndarray]:
    """一帧的 (亮度均值, RGB 三通道均值)。整帧缩到 64×64 再算。"""
    im = Image.open(path).convert("RGB")
    im = im.resize(_STAT_SIZE, Image.BILINEAR)
    a = np.asarray(im, np.float32) / 255.0
    return float((a @ _LUMA).mean()), a.reshape(-1, 3).mean(0)


def _rolling_median(x: np.ndarray, win: int = 5) -> np.ndarray:
    """奇数窗口滚动中值。窗口大于帧数时退化成全局中值（整镜只有 5 帧也稳）。"""
    n = len(x)
    if n <= 2:
        return x.copy()
    win = min(win | 1, n if n % 2 else n - 1)
    half = win // 2
    out = np.empty(n, np.float32)
    for i in range(n):
        lo, hi = max(0, i - half), min(n, i + half + 1)
        out[i] = np.median(x[lo:hi])
    return out


def build_plan(frames, *, max_gain: float = 0.10, slew: float = 0.15,
               tint: float = 0.5, win: int = 5) -> dict:
    """扫一遍全片，产出逐帧的光影矫正计划。

    frames: PNG 帧路径列表（已按顺序）。
    返回 {"gain": [...], "tint": [...], "lum_before": [...], "lum_after": [...]}，
    后两项只用于诊断/验证输出。
    """
    if not frames:
        return {"gain": [], "tint": [], "lum_before": [], "lum_after": []}
    lums, rgbs = [], []
    for fp in frames:
        lum, rgb = _stat(fp)
        lums.append(max(lum, 1e-4))
        rgbs.append(np.maximum(rgb, 1e-4))
    lums_a = np.asarray(lums, np.float32)
    rgbs_a = np.asarray(rgbs, np.float32)

    target = float(np.median(lums_a))          # 全片中值：交替闪烁的最优反相基准
    gain = np.clip(target / lums_a, 1 - max_gain, 1 + max_gain)
    # 相邻帧增益变化限幅：挡住"目标突变"造成的瞬时跳变（slew 必须大于交替抖动幅度，
    # 否则会把刚好反相的那一下削掉，等于白算——第一版 0.04 就是这个坑）
    for i in range(1, len(gain)):
        lo, hi = gain[i - 1] - slew, gain[i - 1] + slew
        gain[i] = float(np.clip(gain[i], lo, hi))
    # 限幅后可能偏离目标，从尾部回拉一次（仍不突破 slew）
    for i in range(len(gain) - 1, 0, -1):
        lo, hi = gain[i] - slew, gain[i] + slew
        gain[i - 1] = float(np.clip(gain[i - 1], lo, hi))

    med_rgb = np.median(rgbs_a, axis=0)
    tints = np.clip((med_rgb / rgbs_a) ** tint, 0.92, 1.08)
    return {
        "gain": [float(g) for g in gain],
        "tint": [[float(x) for x in row] for row in tints],
        "lum_before": [float(x) for x in lums_a],
        "lum_after": [float(x * g) for x, g in zip(lums_a, gain)],
    }


def apply_light(arr: np.ndarray, i: int, plan: dict) -> np.ndarray:
    """按计划矫正第 i 帧（0 基）。arr 是 0~1 的 float32 HxWx3。

    顺序：先削色偏（逐通道乘 tint），再整体增益。两者都只在 ±8~10% 内，
    不会把画面洗白，也不会改掉"这镜本来就该很暗"的意图。
    """
    gain = plan.get("gain") or []
    if not gain or i >= len(gain):
        return arr
    out = arr
    tints = plan.get("tint") or []
    if i < len(tints):
        t = tints[i]
        if abs(t[0] - 1) + abs(t[1] - 1) + abs(t[2] - 1) > 1e-3:
            out = out * np.asarray(t, np.float32)
    g = gain[i]
    if abs(g - 1) > 1e-3:
        out = out * g
    return np.clip(out, 0.0, 1.0)


def flicker_score(seq) -> float:
    """闪烁指标：相邻帧亮度差的均值。用于验证"治理前 vs 治理后"。"""
    x = np.asarray([v for v in seq if v is not None], np.float32)
    if len(x) < 2:
        return 0.0
    return float(np.abs(np.diff(x)).mean())


def color_drift(plan: dict) -> float:
    """色漂指标：逐帧 tint 偏离 1 的绝对量之和的均值。"""
    t = plan.get("tint") or []
    if not t:
        return 0.0
    return float(np.mean([sum(abs(v - 1.0) for v in row) for row in t]))