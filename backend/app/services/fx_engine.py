"""程序化元素特效合成引擎（离线版 Element Effects）。

为什么要有它：扩散模型画火、闪电、粒子时会逐帧变形和闪烁，因为每一帧都是独立
采样，没有物理连续性。这里把特效做成"元素层"，由程序按解析公式生成——位置、
长度、亮度都是时间的函数，帧与帧之间绝对连续，不存在抖动。

两类能力，边界划得很清楚：

  · 环境层（无锚点、全屏）：雨 / 雾 / 雪 / 浮尘 / 灰烬
    不需要知道主体在哪，铺满画面即可，永远不会穿帮。

  · 元素层（全屏氛围）：闪电频闪 / 火光热浪
    靠"整场照明变化 + 热扰动"表达，仍然不需要锚点。

刻意不做：局部火焰、局部爆炸、角色手上的特效。这些必须先知道"在哪、多大"，
本工程没有人物分割/深度链路，硬放必然穿帮。要这类效果只能走素材叠加。

接口：
    layers = [{"kind": "rain", "density": 1.0}, {"kind": "fog", "density": 0.6},
              {"kind": "lightning", "at": [1.2, 3.8]}, {"kind": "fire_glow", "warm": 0.8}]
    composite_video(src, dst, layers, w, h, fps)
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

FFMPEG = None


# ---------------------------------------------------------------- 基础工具

def value_noise(w: int, h: int, scale: int, rng) -> np.ndarray:
    """低分辨率随机场双三次放大 —— 便宜好用的类分形噪声。"""
    gw, gh = max(2, w // max(2, scale)), max(2, h // max(2, scale))
    g = (rng.random((gh, gw)) * 255).astype(np.uint8)
    return np.asarray(Image.fromarray(g).resize((w, h), Image.BICUBIC), np.float32) / 255.0


def scroll(field: np.ndarray, dx: int, dy: int) -> np.ndarray:
    """整场平移（循环），用来让噪声层随时间漂移，不做逐帧重采样。"""
    return np.roll(np.roll(field, dy, axis=0), dx, axis=1)


def seg_field(points_list, sigma, shape) -> np.ndarray:
    """把若干折线画成高斯亮度场。"""
    acc = np.zeros(shape, np.float32)
    h, w = shape
    for pts, s in zip(points_list, np.atleast_1d(sigma)):
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            x0 = int(max(0, min(ax, bx) - 4 * s))
            x1 = int(min(w, max(ax, bx) + 4 * s))
            y0 = int(max(0, min(ay, by) - 4 * s))
            y1 = int(min(h, max(ay, by) + 4 * s))
            if x1 <= x0 or y1 <= y0:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1]
            vx, vy = bx - ax, by - ay
            L2 = vx * vx + vy * vy
            if L2 <= 1e-6:
                continue
            t = np.clip(((xx - ax) * vx + (yy - ay) * vy) / L2, 0.0, 1.0)
            d2 = (xx - (ax + t * vx)) ** 2 + (yy - (ay + t * vy)) ** 2
            acc[y0:y1, x0:x1] += np.exp(-d2 / (2.0 * s * s))
    return acc


def dot_field(xs, ys, radii, shape) -> np.ndarray:
    acc = np.zeros(shape, np.float32)
    h, w = shape
    for x, y, r in zip(xs, ys, radii):
        rad = int(r * 3) + 1
        x0, x1 = max(0, int(x) - rad), min(w, int(x) + rad)
        y0, y1 = max(0, int(y) - rad), min(h, int(y) + rad)
        if x1 <= x0 or y1 <= y0:
            continue
        yy, xx = np.mgrid[y0:y1, x0:x1]
        d2 = (xx - x) ** 2 + (yy - y) ** 2
        acc[y0:y1, x0:x1] += np.exp(-d2 / (2.0 * r * r))
    return acc


# ---------------------------------------------------------------- 分形闪电

def _midpoint(rng, p0, p1, depth: int, rough: float):
    pts = [p0, p1]
    for _ in range(depth):
        nxt = [pts[0]]
        for a, b in zip(pts, pts[1:]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy) + 1e-6
            off = rng.normal(0, rough * length)
            nx, ny = -dy / length, dx / length
            nxt.append(((a[0] + b[0]) / 2 + nx * off, (a[1] + b[1]) / 2 + ny * off))
            nxt.append(b)
        pts = nxt
    return pts


def bolt(rng, w: int, h: int):
    """一条主雷 + 若干分叉，从画面顶部斜劈下来。"""
    x0 = rng.uniform(0.15, 0.85) * w
    x1 = x0 + rng.uniform(-0.35, 0.35) * w
    main = _midpoint(rng, (x0, -0.05 * h), (x1, rng.uniform(0.45, 0.85) * h), 6, 0.20)
    branches = []
    for _ in range(rng.integers(2, 4)):
        i = int(rng.integers(len(main) // 5, max(len(main) // 5 + 1, len(main) - 3)))
        p = main[i]
        ang = rng.uniform(0.4, 1.1) * (1 if rng.random() < 0.5 else -1)
        end = (p[0] + math.sin(ang) * rng.uniform(0.12, 0.28) * h,
               p[1] + math.cos(ang) * rng.uniform(0.12, 0.28) * h)
        branches.append(_midpoint(rng, p, end, 4, 0.26))
    return [main] + branches


# ---------------------------------------------------------------- 图层渲染

def layer_rain(t: float, w: int, h: int, rng, density: float = 1.0):
    n = int(340 * max(0.1, density))
    r = rng
    v = r.uniform(760, 1500, n)
    x0, y0 = r.uniform(-0.1 * w, 1.1 * w, n), r.uniform(-0.2 * h, 1.2 * h, n)
    ln, dep = r.uniform(16, 46, n), r.uniform(0, 1, n)
    vx, vy = 0.20 * v, v
    x = (x0 + vx * t) % (w + 120) - 60
    y = (y0 + vy * t) % (h + 160) - 80
    k = np.clip(ln / np.hypot(vx, vy), 0, 1)
    f = seg_field([[(x[i], y[i]), (x[i] - vx[i] * k[i], y[i] - vy[i] * k[i])]
                   for i in range(n)], 0.55 + 1.15 * dep, (h, w))
    a = np.clip(f * 0.32, 0, 0.78)
    rgb = np.zeros((h, w, 3), np.float32) + np.array([176, 200, 224], np.float32) / 255.0
    return rgb, a


def layer_rain_glass(t: float, w: int, h: int, rng, density: float = 0.55):
    """窗玻璃上的雨痕（#182，室内镜专用）。

    和 layer_rain 的物理差别：rain 是"人站在雨里"——满屏斜向雨丝高速下坠；
    这层是"人隔着玻璃看雨"——**水珠挂着，几乎不动，只沿玻璃缓慢下滑**，
    每颗后面带一条短拖尾。室内镜直接叠满屏雨丝，等于在客厅里下雨，
    是典型的"背景凭空加元素"（项目 8 镜 1 车厢特写就中过这一枪）。

    刻意做得克制：珠体直径 1.5~4.5px，密度只有雨丝的两成，alpha 封顶 0.5，
    目的是"窗外在下雨"的氛围，不是给画面糊一层水膜。
    """
    n = int(90 * max(0.15, density))
    r = rng
    x0 = r.uniform(0, w, n)
    y0 = r.uniform(-0.1 * h, 1.1 * h, n)
    rad = r.uniform(1.5, 4.5, n)
    spd = r.uniform(4, 30, n)            # 像素/秒：最慢的几乎黏在玻璃上
    wob = r.uniform(0.5, 2.2, n)         # 横向摆动（玻璃表面不平，珠会走之字）
    ph = r.uniform(0, 6.28, n)
    y = (y0 + spd * t) % (h + 80) - 40
    x = x0 + np.sin(t * 0.7 + ph) * wob
    # 珠体（圆点）+ 拖尾（沿下滑方向拉一条柔线，长度随速度走）
    body = dot_field(x, y, rad, (h, w))
    tail_len = rad * 1.6 + spd * 0.12
    tail = seg_field([[(float(x[i]), float(y[i])),
                       (float(x[i]), float(y[i]) - float(tail_len[i]))]
                      for i in range(n)],
                     np.maximum(rad * 0.45, 0.5), (h, w))
    a = np.clip(body * 0.62 + tail * 0.22, 0, 0.5)
    # 中心淡出：人物脸/手都在画面中部，水珠在中间会读成"汗"。隔着玻璃看雨，
    # 视觉上本来就是四周挂水、中间透亮，所以中间压到 28%、只留淡淡的湿感。
    yy, xx = np.mgrid[0:h, 0:w]
    nx = np.abs(xx - w * 0.5) / (w * 0.5)
    ny = np.abs(yy - h * 0.46) / (h * 0.5)
    edge = np.clip((np.maximum(nx, ny * 0.85) - 0.45) / 0.55, 0, 1)
    a = a * (0.28 + 0.72 * edge).astype(np.float32)
    rgb = np.zeros((h, w, 3), np.float32) + np.array([198, 216, 236], np.float32) / 255.0
    return rgb, a.astype(np.float32)


def layer_fog(t: float, w: int, h: int, rng, density: float = 0.6):
    base = value_noise(w, h, 64, rng)
    fine = value_noise(w, h, 24, rng)
    a = 0.55 * scroll(base, int(t * 26), int(t * 5)) + 0.45 * scroll(fine, int(-t * 14), int(t * 9))
    # 只保留噪声的高值区，做成"飘过的薄雾团"，而不是给整幅画罩一层灰
    a = np.clip((a - 0.52) * 2.4, 0, 1) * (0.42 * density)
    band = np.linspace(0.35, 1.0, h, dtype=np.float32)[:, None]   # 越靠地面越浓
    a = a * band
    rgb = np.zeros((h, w, 3), np.float32) + np.array([150, 162, 178], np.float32) / 255.0
    return rgb, a.astype(np.float32)


def layer_lightning(t: float, w: int, h: int, rng, at=(1.2, 3.8), shots=None, seed: int = 913):
    """按给定时刻放电：一条核心雷 + 粗辉光 + 全场补光。

    每次放电的雷形状只生成一次并缓存（用独立的确定性随机源），
    否则每帧重新采样会让闪电逐帧变形——那正是扩散模型的老毛病，不能自己再犯。
    """
    flashes = at or ()
    if not flashes:
        return None
    best, hit = None, -1
    for idx, ft in enumerate(flashes):
        dt = t - ft
        if -0.0001 <= dt <= 0.30:
            if best is None or dt < best:
                best, hit = dt, idx
    if best is None:
        return None
    decay = math.exp(-best * 9.0)
    if decay < 0.03:
        return None

    if shots is None:
        shots = {}
    if hit not in shots:
        shots[hit] = bolt(np.random.default_rng(seed + hit), w, h)
    parts = shots[hit]

    core = seg_field(parts[:1], 1.35, (h, w))
    glow = seg_field(parts[1:], 2.6, (h, w))
    total = np.clip(core * 1.35 + glow * 0.5, 0, 3.0) * decay

    a = np.clip(total * 0.9, 0, 1)
    rgb = np.zeros((h, w, 3), np.float32) + np.array([196, 220, 255], np.float32) / 255.0

    # 全场补光：整体提亮（低 alpha 的大面积填充）
    fill = np.full((h, w, 3), np.array([150, 178, 230], np.float32) / 255.0, np.float32)
    fill_a = np.full((h, w), 0.30 * decay, np.float32)
    return rgb, a, (fill, fill_a)


def layer_fire(t: float, w: int, h: int, rng, cache=None, intensity: float = 1.0,
               height: float = 0.30):
    """2D 火舌：噪声平流 + 冷却 + 色带映射。

    火焰是唯一需要"状态"的图层——每帧在上一帧的结果上向上平流，而不是每帧重造。
    这跟 Niagara 的模拟器是一个思路，所以火苗的形状会连续长大、摇曳、熄灭。
    height 是火焰占画面高度的比例（只烧底部一条，避免糊住主体）。
    """
    cache = cache if cache is not None else {}
    fw = max(8, w // 4)
    # buffer 用整幅高度，不要用火焰区高度：roll 是循环的，buffer 太矮火苗会从头绕回底部
    fh = max(16, h // 4)
    buf = cache.get("buf")
    if buf is None or buf.shape != (fh, fw):
        buf = np.zeros((fh, fw), np.float32)
        cache["buf"] = buf

    # 1) 向上平流（每帧 2 行，火苗才长得起来），带一点横向拖尾
    buf = np.roll(buf, -2, axis=0)
    buf[:, 1:] = buf[:, 1:] * 0.90 + buf[:, :-1] * 0.10

    # 2) 底部注入热源
    feed = (rng.random(fw).astype(np.float32) ** 1.6) * 1.7 * intensity
    buf[-1] = np.clip(buf[-1] * 0.50 + feed, 0, 2.0)
    buf[-2] = np.clip(buf[-2] * 0.80 + feed * 0.50, 0, 1.6)

    # 3) 横向平滑 + 按行冷却（越靠顶部冷得越快，火才长得出尖）
    buf = 0.22 * np.roll(buf, 1, axis=1) + 0.56 * buf + 0.22 * np.roll(buf, -1, axis=1)
    rowcool = (0.990 - 0.135 * np.linspace(0, 1, fh, dtype=np.float32))[:, None]
    buf *= rowcool
    cache["buf"] = buf

    # 4) 上采样 + 色带（黑 → 暗红 → 橙 → 黄白）
    img = Image.fromarray((np.clip(buf, 0, 1) * 255).astype(np.uint8)).resize(
        (w, fh * 4), Image.BILINEAR)
    v = np.asarray(img, np.float32) / 255.0
    v = v[-int(h * height):] if int(h * height) < v.shape[0] else v

    pad = np.zeros((h, w), np.float32)
    pad[h - v.shape[0]:] = v                       # 贴底
    r = np.clip(pad * 3.2, 0, 1)
    g = np.clip(pad * 3.2 - 1.05, 0, 1)
    b = np.clip(pad * 3.2 - 2.2, 0, 1)
    rgb = np.stack([r, g * 0.72, b * 0.35], -1)
    a = np.clip(pad * 1.15, 0, 0.92)
    return rgb.astype(np.float32), a.astype(np.float32)


def layer_fire_glow(t: float, w: int, h: int, rng, warm: float = 0.8, flicker=0.12):
    """火光热浪：底部橙红烘光 + 逐行热扰动（给底片做亚像素位移）。"""
    y = np.linspace(0, 1, h, dtype=np.float32)[:, None]
    grad = np.clip((y - 0.55) / 0.45, 0, 1) ** 2.0            # 只染底部一带
    flick = 1.0 + flicker * math.sin(t * 11.3) * math.sin(t * 4.7 + 1.1)
    a = (grad * 0.20 * warm * flick).astype(np.float32)
    a = np.repeat(a, w, axis=1)
    rgb = np.zeros((h, w, 3), np.float32) + np.array([255, 138, 62], np.float32) / 255.0
    # 热扰动幅度（像素）：只在下部，且很轻，否则会把人物和道具拉歪
    warp = (0.42 * warm * flick * grad[:, 0]).astype(np.float32)
    return rgb, a, warp


# ---------------------------------------------------------------- 合成

def _probe_fps(ff: str, src: Path) -> float | None:
    """读源片真实 fps（从 ffmpeg 的 banner 里抓 '25 fps'）。拿不到就返回 None。"""
    try:
        p = subprocess.run([ff, "-hide_banner", "-i", str(src)],
                           capture_output=True, text=True, timeout=30)
        m = re.search(r"([\d.]+)\s+fps", p.stderr or "")
        if m:
            v = float(m.group(1))
            return v if 1 <= v <= 120 else None
    except Exception:
        pass
    return None


def _probe_audio(ff: str, src: Path) -> bool:
    """源片是否带音轨（H3/LTX 都出原生音频，重建画面时不能把它丢掉）。"""
    try:
        p = subprocess.run([ff, "-hide_banner", "-i", str(src)],
                           capture_output=True, text=True, timeout=30)
        return " Audio:" in (p.stderr or "")
    except Exception:
        return False


def _apply_heat_warp(base: np.ndarray, warp_rows: np.ndarray, phase: float) -> np.ndarray:
    """按行做亚像素水平位移，模拟热空气折射。"""
    h, w, _ = base.shape
    out = base.copy()
    for yy in range(h):
        amp = float(warp_rows[yy])
        if amp < 0.05:
            continue
        shift = amp * math.sin(phase + yy * 0.09)
        if abs(shift) < 0.05:
            continue
        src = np.clip(np.arange(w) - shift, 0, w - 1)
        i0 = np.floor(src).astype(int)
        i1 = np.minimum(i0 + 1, w - 1)
        frac = (src - i0)[None, :, None]
        out[yy] = base[yy][i0] * (1 - frac) + base[yy][i1] * frac
    return out


def render_frame(base: np.ndarray, t: float, layers, rng, w: int, h: int, cache: dict):
    """把一层层特效叠到底片上（bottom-up 加色/over）。"""
    out = base.copy()
    for spec in layers:
        kind = spec.get("kind", "")
        density = float(spec.get("density", 1.0))

        if kind == "rain":
            rgb, a = layer_rain(t, w, h, rng, density)
            out = out * (1 - a[..., None]) + rgb * a[..., None]

        elif kind == "rain_glass":
            # 室内镜的"窗外雨"（#182）：玻璃雨痕，不是满屏雨丝
            rgb, a = layer_rain_glass(t, w, h, rng, density)
            out = out * (1 - a[..., None]) + rgb * a[..., None]

        elif kind == "fog":
            rgb, a = layer_fog(t, w, h, rng, density)
            out = out * (1 - a[..., None]) + rgb * a[..., None]

        elif kind == "lightning":
            res = layer_lightning(t, w, h, rng, at=tuple(spec.get("at") or (1.2, 3.8)),
                                  shots=cache.setdefault("bolts", {}))
            if res:
                rgb, a, (fill, fill_a) = res
                out = out * (1 - fill_a[..., None]) + fill * fill_a[..., None]
                out = out * (1 - a[..., None]) + rgb * a[..., None]

        elif kind == "flare":
            # 镜头光晕（#177）：位置由 spec["plan"] 定，mask 在 cache 里缓存。
            # **走加法而不是 over**：光晕是光在镜片组里的叠加，加法在暗部得到
            # "发光"，over 会把暗部洗成灰雾（over 是"用这个颜色覆盖掉"，雨雾才用它）。
            from .lens_flare import layer_flare
            res = layer_flare(t, w, h, rng, spec, cache=cache)
            if res:
                rgb, a = res
                out = np.clip(out + rgb * a[..., None], 0.0, 1.0)

        elif kind == "fire_glow":
            rgb, a, warp = layer_fire_glow(t, w, h, rng,
                                           warm=float(spec.get("warm", 0.8)),
                                           flicker=float(spec.get("flicker", 0.12)))
            if float(warp.max()) > 0.05:
                out = _apply_heat_warp(out, warp, phase=t * 6.0)
            out = out * (1 - a[..., None]) + rgb * a[..., None]

        elif kind == "fire":
            rgb, a = layer_fire(t, w, h, rng,
                                cache=cache.setdefault("fire", {}),
                                intensity=float(spec.get("intensity", 1.0)),
                                height=float(spec.get("height", 0.30)))
            out = out * (1 - a[..., None]) + rgb

    return np.clip(out, 0, 1)


def composite_video(src: str | Path, dst: str | Path, layers, w=480, h=832, fps=16,
                    ffmpeg: str | None = None, tmp: Path | None = None,
                    impact: dict | None = None, light: dict | None = None,
                    contact: dict | None = None):
    """解码 → 逐帧叠特效 → 重新编码。返回 dst 路径。

    impact（#173 冲击力设计）不为空时，额外做命中瞬间的顿帧/闪白/震屏/拉伸：
    命中帧之后的 hold 段直接复制命中帧、不再渲染——这正是"顿帧"的定义，
    靠重复帧把时间"顶住"，比让模型画出重量感可靠得多。

    light（#175 光影连续性）不为空时，先扫全片统计曝光/色温再逐帧拉回，
    压掉 i2v 的逐帧闪烁与色温漂移。参数见 settings.fx 的 light_* 五项。

    contact（#176 接触动力学）不为空时，在接触时刻做整幅微下沉+回弹（weight）
    或抓握那一下的卡帧+轻推（grip）。与 impact 互斥，由 plan_contact 决定。
    """
    ff = ffmpeg or FFMPEG
    if not ff:
        raise RuntimeError("没有指定 ffmpeg 路径")
    src, dst = Path(src), Path(dst)
    own_tmp = tmp is None          # 只清理自己建的目录，别删调用方传进来的
    tmp = Path(tmp or dst.with_name(dst.stem + "_fx"))
    src_dir, out_dir = tmp / "in", tmp / "out"
    src_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(src),
                        str(src_dir / "%05d.png")], check=True)
        frames = sorted(src_dir.glob("*.png"))
        # 以实际帧尺寸为准：调用方是按项目画幅算的 w/h，但 ComfyUI 实际吐出来的
        # 分辨率不一定一致（实测 960×544 的 16:9 片撞上 480×832 的参数，
        # 图层和底片广播直接 ValueError，整条 shot_video 任务失败）
        if frames:
            try:
                w, h = Image.open(frames[0]).size
            except Exception:
                pass
        # fps 同样以源片为准。ComfyUI 出片常是 25fps，而调用方按项目设置的 16fps
        # 传进来——时间轴一错，impact 的命中帧、contact 的接触帧、卡帧位置全部
        # 错位（实测 1.6s 的接触被算到第 27 帧，真片里该在第 41 帧，等于不生效）
        real_fps = _probe_fps(ff, src)
        if real_fps:
            fps = int(round(real_fps))
        rng = np.random.default_rng(20261209)
        cache: dict = {}
        # #177 光晕单独拎出来，在曝光矫正之后再叠（理由见循环内注释）
        flare_layers = [x for x in layers if x.get("kind") == "flare"]
        content_layers = [x for x in layers if x.get("kind") != "flare"]
        # #175 光影计划：必须在渲染前先扫一遍全片，因为目标值来自"这镜自己的中值"，
        # 边渲染边统计就只能用前几帧当目标，开头几帧会被过度矫正
        lplan = None
        if light:
            from .light_fx import apply_light, build_plan
            lplan = build_plan(frames,
                               max_gain=float(light.get("max_gain", 0.10)),
                               slew=float(light.get("slew", 0.15)),
                               tint=float(light.get("tint", 0.5)),
                               segment=bool(light.get("segment", True)))
        hit_i = int(round(float(impact.get("at", 0)) * fps)) if impact else None
        hold_n = int(round(float(impact.get("hold", 0.10)) * fps)) if impact else 0
        held = None
        # #176 grip：抓住那一下卡一帧（复制接触后第一帧位置的上一帧输出）
        grip_i = None
        if contact and contact.get("kind") == "grip":
            # i 是 0-based 帧索引，帧号 = i+1；接触发生在 at 秒 → 卡在 at 之后那一帧
            grip_i = int(round(float(contact.get("at", 0)) * fps))
        prev_o = None
        for i, fp in enumerate(frames):
            if held is not None and hit_i is not None and hit_i < i <= hit_i + hold_n:
                # 顿帧：复制"未闪白"的命中画面。不能复制已经闪白的帧——那样会连白
                # 三帧，看起来像闪屏故障而不是"力量顶住"。闪白只属于命中那 1 帧。
                Image.fromarray((held * 255).astype(np.uint8)).save(out_dir / f"{i + 1:05d}.png")
                continue
            b = np.asarray(Image.open(fp).convert("RGB"), np.float32) / 255.0
            # #176 grip：抓握那一下卡一帧——复制上一帧的输出（不再渲染），
            # 让接触瞬间"顶住"一小下。weight 档走下面的位移曲线，不需要卡帧。
            if (grip_i is not None and i == grip_i and prev_o is not None):
                # 卡帧不能"干卡"：复制出来的这一帧要带上 contact 那一刻的位移，
                # 否则抓握的"横向被带走"永远只发生在真被跳过的帧上，等于没做
                from .contact_fx import apply_contact
                o = apply_contact(prev_o, float(contact.get("at", 0)), contact, fps=fps)
                Image.fromarray((o * 255).astype(np.uint8)).save(out_dir / f"{i + 1:05d}.png")
                prev_o = o
                continue
            o = render_frame(b, i / fps, content_layers, rng, w, h, cache)
            # #177 光晕不进内容层：它要叠在**曝光矫正之后**。实测过压在内容层的
            # 后果——flare 先把画面提亮，light 再把整幅拉回全片中值，正好把光晕
            # 抹掉（量测差异只剩 6% 的全局匀色，肉眼完全看不出）。物理上也对：
            # 光晕是镜片在成像前发生的光学现象，属于最后一道。
            if impact and i == hit_i:
                # 顿帧要复制的画面：在**闪白之前**，但要在光影矫正与光晕之后。
                # #173 踩过复制已闪白帧的坑（连白三帧像闪屏故障）；取未矫正帧则会让
                # 定格那几帧的曝光和前后不一致，正好抵消 #175 要的效果。
                hsrc = apply_light(o, i, lplan) if lplan is not None else o
                if flare_layers:
                    hsrc = render_frame(hsrc, i / fps, flare_layers, rng, w, h, cache)
                held = hsrc.copy()
            if impact:
                from .impact_fx import apply_impact
                o = apply_impact(o, i / fps, float(impact.get("at", 0)), impact, fps=fps)
            # 接触动力学位移放在光影矫正之前：位移是"画面内容"，光影稳定是"曝光"，
            # 先动画面再稳曝光，顺序反了会让下沉的几帧被当成亮度突变去纠
            if contact:
                from .contact_fx import apply_contact
                o = apply_contact(o, i / fps, contact, fps=fps)
            # 光影矫正放在特效之后：雨/雾/闪电本身会改变亮度，先叠再稳才对得上，
            # 否则闪电那一帧会被当成"闪烁"直接抹平
            if lplan is not None:
                o = apply_light(o, i, lplan)
            if flare_layers:
                o = render_frame(o, i / fps, flare_layers, rng, w, h, cache)
            Image.fromarray((o * 255).astype(np.uint8)).save(out_dir / f"{i + 1:05d}.png")
            prev_o = o

        # 【#204】音轨接力：H3 / LTX 这类带原生音频的档（踩踏、雨声、玻璃碎裂）在
        # 逐帧重建画面后如果只从 PNG 序列编码，整条音轨会消失——项目 9 的 s20
        # 就是 H3 出了 aac 音轨、落到镜头卡只剩无声 h264。这里把源片音轨直通接回。
        _enc = [ff, "-y", "-loglevel", "error", "-framerate", str(fps),
                "-i", str(out_dir / "%05d.png")]
        _vtail = ["-pix_fmt", "yuv420p", "-b:v", "8M"]
        if _probe_audio(ff, src):
            subprocess.run(_enc + ["-i", str(src), "-map", "0:v:0", "-map", "1:a:0",
                                   "-c:v", "libopenh264"] + _vtail +
                           ["-c:a", "copy", "-shortest", str(dst)], check=True)
        else:
            subprocess.run(_enc + ["-c:v", "libopenh264"] + _vtail + [str(dst)], check=True)
        # 【#277】产物完整性校验：ffmpeg 偶发在收尾那一刻被杀/写残，留下一个
        # **没有 moov atom 的半截 mp4**（P12 s3 实测 2.5MB、ffprobe 直接
        # "Invalid data found"，而 freeimage 那一步 rc=0 照样返回）——残片被
        # 写回镜头卡 video_path，成片拼接到这一镜整条失败
        # （rc=3199971767 / moov atom not found，一镜坏片废掉整集成片）。
        # 现在宁可这一镜退回原片，也不让残片进下游。
        if not dst.exists() or dst.stat().st_size < 4096 or not _probe_fps(ff, dst):
            try:
                dst.unlink(missing_ok=True)
            except Exception:
                pass
            raise RuntimeError(f"特效合成产物不可播（{dst.name}），已删除，保留原片")
    finally:
        # 一镜两套 PNG 序列约 20MB，不清理的话批量跑 15 镜就积下几百兆
        if own_tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    return dst
# ---------- vfx key → 程序层映射（接入生成链路用） ----------
# 只有"不需要锚点"的特效才在这里有映射：雨/雾/闪电是环境层，火光靠整场补光。
# 局部火焰、爆炸、手上能量这些都要求知道主体在哪，本工程没有分割/深度链路，
# 硬放必然穿帮，所以不在映射里——那些仍然交给提示词让模型自己画。
_FX_MAP = {
    "rain_storm": lambda c: [
        {"kind": "rain", "density": float(c.get("rain_density", 0.9))},
        {"kind": "fog", "density": float(c.get("fog_density", 0.35))},
    ],
    "fog_smoke": lambda c: [{"kind": "fog", "density": 0.75}],
    "lightning_storm": lambda c: [
        {"kind": "rain", "density": 1.0},
        {"kind": "fog", "density": float(c.get("fog_density", 0.35))},
        {"kind": "lightning", "at": [0.5, 1.3, 1.9]},
    ],
    "explosion_fire": lambda c: (
        ([{"kind": "fire", "intensity": 1.15, "height": 0.34}]
         if c.get("allow_fire") else [])
        + [{"kind": "fire_glow", "warm": 0.75, "flicker": 0.12}]
    ),
}
# 镜头光晕（#177）不走 key 通道：它需要"这一镜的光源在哪"这个信息，而 vfx key 只
# 说明"有没有这类效果"。由 shot_service 显式追加 {"kind": "flare", "plan": ...}。


def layers_for_keys(keys, cfg: dict | None = None) -> list[dict]:
    """把特效 key 列表翻成图层配置；同类图层只留第一个（两层雨必然打架）。"""
    cfg = cfg or {}
    out, seen = [], set()
    for k in keys or []:
        for spec in _FX_MAP.get(k, lambda _c: [])(cfg):
            if spec["kind"] in seen:
                continue
            seen.add(spec["kind"])
            out.append(spec)
    return out

def covered_keys(keys, cfg: dict | None = None) -> set[str]:
    """哪些 key 已经被程序层接管（这些 key 的动态编排词就该从视频提示词里删掉，
    否则模型自己又画一场雨，和程序层叠成两套）。"""
    cfg = cfg or {}
    out = set()
    for k in keys or []:
        fn = _FX_MAP.get(k)
        if fn and fn(cfg):
            out.add(k)
    return out
