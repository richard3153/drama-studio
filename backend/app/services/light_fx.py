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

**但全片中值会把真实的明暗变化也压平**（#178 修正）：镜头里有人开灯、走出阴影、
闪电扫过——这是**内容**，不是抖动，压掉它等于把戏削掉。所以改成**分段**：
先找亮度变化点（把区间一分为二时两半中值差最大、且差得够多的那个位置），
每一段用自己的中值当基准。整镜稳定时切不出段，行为与全片中值完全一致；
真有开灯就切成两段，前后各自稳住、台阶保留。

**不改意图亮度**：目标是这镜自己的中值，不是某个固定值。全片压黑还是全片过曝，
都原样保留，只把"帧与帧之间的不一致"抹掉。
"""
from __future__ import annotations

import numpy as np
from PIL import Image

# 统计用的降采样尺寸：64×64 足够代表整帧曝光，再大只是浪费解码时间
_STAT_SIZE = (64, 64)
_LUMA = np.array([0.299, 0.587, 0.114], np.float32)


def _smooth(x: np.ndarray, win: int = 5) -> np.ndarray:
    """边缘复制的移动平均。

    **不能用中值滤波**（踩过）：交替闪烁是周期 2 的信号，奇数窗口中值会退化成
    "3 个亮 + 2 个暗"取 3 那一边，结果还是隔帧翻——等于没平滑，片头照样被切出
    假段。均值会把两色摊成中间值，才真的平掉。
    """
    x = np.asarray(x, np.float32)
    if len(x) < 3:
        return x.copy()
    k = np.ones(min(win, len(x)), np.float32)
    k /= k.sum()
    pad = len(k) // 2
    xp = np.pad(x, pad, mode="edge")
    return np.convolve(xp, k, mode="valid")


def _segments(x: np.ndarray, thr: float = 0.10, min_len: int = 10,
              depth: int = 2) -> list[tuple[int, int]]:
    """按亮度变化点把序列切成若干段，返回 [(start, end), ...]。

    判据刻意简单：在合法位置里找"两半中值差最大"的切点，差值超过
    thr×本段中值才真的切。

    **必须先平滑再找切点**（踩过）：直接拿原始亮度算两半中值，交替闪烁
    （0.36/0.28 隔帧翻）会因为奇偶个数不等让两半中值差出 8%，在片头切出
    两个假段。平滑之后交替项被摊平，假段就没了；而真台阶（开灯）平滑后
    仍然是台阶。闪白单帧同理被摊成一个小鼓包，切不出来。
    """
    n = len(x)
    ys = _smooth(x, 5)
    bounds = [0, n]
    for _ in range(depth):                      # 最多切 2 刀 → 3 段（够一镜一次开关灯）
        # 刀口 = 让"两段各自偏离自己均值"的总残差最小的位置。
        # **不能用两半中值差当判据**（踩过）：台阶在 60 处，切在 10 也算出同样的
        # 中值差（少数派那半被多数派的中值吞掉），于是刀口被选在片头，把整镜切碎。
        # 最小残差法对台阶只有一个最优解，就是台阶本身。
        best = None
        for s, e in zip(bounds[:-1], bounds[1:]):
            if e - s < 2 * min_len:
                continue
            for k in range(s + min_len, e - min_len + 1):
                a, b = ys[s:k], ys[k:e]
                err = float(((a - a.mean()) ** 2).sum() + ((b - b.mean()) ** 2).sum())
                if best is None or err < best[0]:
                    best = (err, k, s, e)
        if not best:
            break
        _, k, s, e = best
        base = max(float(np.mean(ys[s:e])), 1e-4)
        step = abs(float(ys[s:k].mean() - ys[k:e].mean()))
        if step < thr * base:                   # 台阶不够高 → 这不是明暗变化，是抖动
            break
        bounds = sorted(bounds + [k])
    return [(a, b) for a, b in zip(bounds[:-1], bounds[1:]) if b > a]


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
               tint: float = 0.5, win: int = 5, segment: bool = True) -> dict:
    """扫一遍全片，产出逐帧的光影矫正计划。

    frames: PNG 帧路径列表（已按顺序）。
    segment: 分段取基准（默认开）。关掉就退回全片中值——那是 #175 的老行为，
             只在排查"某镜被切错了段"时用。
    返回 {"gain": [...], "tint": [...], "lum_before": [...], "lum_after": [...],
          "segments": [[s, e], ...]}，后两项与 segments 只用于诊断/验证输出。
    """
    if not frames:
        return {"gain": [], "tint": [], "lum_before": [], "lum_after": [], "segments": []}
    lums, rgbs = [], []
    for fp in frames:
        lum, rgb = _stat(fp)
        lums.append(max(lum, 1e-4))
        rgbs.append(np.maximum(rgb, 1e-4))
    lums_a = np.asarray(lums, np.float32)
    rgbs_a = np.asarray(rgbs, np.float32)

    segs = _segments(lums_a) if segment else [(0, len(lums_a))]
    # 每段以自己的中值当基准：段内交替抖动被反相抵消，段与段之间的台阶保留
    target = np.empty(len(lums_a), np.float32)
    for s, e in segs:
        target[s:e] = float(np.median(lums_a[s:e]))
    gain = np.clip(target / lums_a, 1 - max_gain, 1 + max_gain)
    # 相邻帧增益变化限幅：挡住"目标突变"造成的瞬时跳变（slew 必须大于交替抖动幅度，
    # 否则会把刚好反相的那一下削掉，等于白算——第一版 0.04 就是这个坑）。
    # 分段之后这个限幅还多干一件事：把段与段之间的台阶拉成一小段斜坡，
    # 不然"开灯"那一帧会看到整幅亮度硬跳
    for i in range(1, len(gain)):
        lo, hi = gain[i - 1] - slew, gain[i - 1] + slew
        gain[i] = float(np.clip(gain[i], lo, hi))
    # 限幅后可能偏离目标，从尾部回拉一次（仍不突破 slew）
    for i in range(len(gain) - 1, 0, -1):
        lo, hi = gain[i] - slew, gain[i] + slew
        gain[i - 1] = float(np.clip(gain[i - 1], lo, hi))

    tints = np.clip((np.array([np.median(rgbs_a[s:e], axis=0) for s, e in segs
                               for _ in range(e - s)], np.float32) / rgbs_a) ** tint,
                    0.92, 1.08)
    return {
        "gain": [float(g) for g in gain],
        "tint": [[float(x) for x in row] for row in tints],
        "lum_before": [float(x) for x in lums_a],
        "lum_after": [float(x * g) for x, g in zip(lums_a, gain)],
        "segments": [[int(s), int(e)] for s, e in segs],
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