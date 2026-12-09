"""镜头光晕·程序层（#177）：强光直射镜头时的光学伪影。

**为什么必须程序做。** 镜头光晕不是"画面里有什么"，而是**镜头这个光学器件对强光的
反应**：光在镜片组里多次反射，在画面上留下沿"光源—画面中心"连线分布的一串
鬼影（ghost）、一条横向拉丝（anamorphic streak）、以及整幅一层很淡的雾化提亮
（veil）。这些痕迹的位置由**镜头几何**决定，和场景内容无关。扩散模型不知道镜头
在哪，让它"画光晕"只会得到随机光斑——位置、颜色、数量每次都不一样，而且它会把
光晕画进物体的表面上（车灯的光晕糊在车漆上），一眼假。

**所以这里和 #171 的雨/雾/闪电是同一个思路**：提示词只描述**光源**（车灯直射、
路灯逆光），光晕本身由 numpy 逐帧叠上去。

**三条真实性约束（不做就会变成"加了几个白圈"）：**
1. ghost 必须沿光源与画面中心的连线分布，且出现在**中心另一侧**——这是镜片反射
   的几何结果，随机撒点立刻假。
2. 强度必须呼吸：镜头微动时光晕会一闪一闪，恒定亮度看起来是贴图。
3. 颜色要分光：光源冷白 → ghost 偏青紫、streak 偏蓝；烛火/路灯 → ghost 偏琥珀。
   纯白鬼影是最像"加了个滤镜"的做法。

**幅度。** gain 默认 0.42，veil 只有 2~4% 亮度。光晕是"看得出有强光"而不是
"画面糊了一层白"——#173 闪白踩过的坑（0.55 全段拉平变灰雾）在这里同样适用。
"""
from __future__ import annotations

import numpy as np

# 光源类型 → (ghost 主色 RGB 0~1, streak 色, veil 色, 默认强度系数)
FLARE_KINDS = {
    "headlight":  ((0.62, 0.78, 1.00), (0.35, 0.55, 1.00), (0.55, 0.68, 0.92), 1.00),
    "streetlight": ((1.00, 0.86, 0.55), (0.95, 0.72, 0.35), (0.85, 0.72, 0.48), 0.90),
    "screen":     ((0.55, 0.92, 1.00), (0.30, 0.80, 1.00), (0.40, 0.72, 0.85), 0.75),
    "flame":      ((1.00, 0.72, 0.38), (1.00, 0.55, 0.20), (0.90, 0.62, 0.35), 0.85),
    "lightning":  ((0.72, 0.82, 1.00), (0.50, 0.65, 1.00), (0.60, 0.70, 0.90), 1.10),
    "moon":       ((0.78, 0.88, 1.00), (0.55, 0.70, 1.00), (0.50, 0.62, 0.85), 0.70),
    "sunlight":   ((1.00, 0.94, 0.78), (1.00, 0.88, 0.60), (0.95, 0.88, 0.70), 1.05),
}

# 方位词 → 归一化光源坐标（x, y）。取不到就按"左上偏中"给，这是逆光最常见的构图
_POS_WORDS = (
    (("左上",), (0.24, 0.22)),
    (("右上",), (0.76, 0.22)),
    (("左下",), (0.24, 0.76)),
    (("右下",), (0.76, 0.76)),
    (("画面左", "左侧", "左边", "左边来", "左前方"), (0.16, 0.46)),
    (("画面右", "右侧", "右边", "右前方"), (0.84, 0.46)),
    (("正上方", "头顶", "顶灯", "自上", "上方"), (0.50, 0.16)),
    (("正下方", "地面反光", "自下"), (0.50, 0.82)),
    (("正前方", "正中", "迎面", "直射"), (0.52, 0.40)),
)

_KIND_WORDS = {
    "headlight": ("车灯", "车头灯", "大灯", "远光", "车灯直射", "headlight", "headlights"),
    "streetlight": ("路灯", "街灯", "白炽灯泡", "灯柱", "钠灯", "streetlight", "street lamp"),
    "screen": ("屏幕", "手机屏", "显示屏", "监视器", "屏幕光", "screen glow"),
    "flame": ("烛", "火苗", "打火机", "火把", "火光", "flame", "candle"),
    "lightning": ("闪电", "雷光", "电光", "lightning"),
    "moon": ("月光", "月亮", "moonlight", "moon"),
    "sunlight": ("阳光", "日光", "夕阳", "逆光", "太阳", "烈日", "正午", "sunlight",
                 "sun flare", "backlit"),
}


def _blob(w: int, h: int, cx: float, cy: float, rad: float, soft: float) -> np.ndarray:
    """归一化的径向渐变（1=中心，0=边缘）。rad 以短边为基准。"""
    yy, xx = np.mgrid[0:h, 0:w]
    r = max(rad * min(w, h), 1.0)
    d = np.sqrt((xx - cx * w) ** 2 + (yy - cy * h) ** 2) / r
    return np.clip(1.0 - d, 0.0, 1.0) ** soft


def _pick(text: str) -> tuple[str, float, float] | None:
    t = (text or "").lower()
    if not t:
        return None
    kind = None
    for k, words in _KIND_WORDS.items():
        if any(w in t for w in words):
            kind = k
            break
    if not kind:
        return None
    pos = (0.26, 0.24)
    for words, xy in _POS_WORDS:
        if any(w in (text or "") for w in words):
            pos = xy
            break
    return kind, pos[0], pos[1]


def plan_flare(text: str, cfg: dict | None = None, w: int = 480, h: int = 832) -> dict | None:
    """从一句话里认出"有没有强光源直射镜头"，并给出光晕参数。None = 本镜不加。

    入参是**拼起来的文本**（拆解写的 flare 描述 + light + atmosphere + vfx_note），
    由调用方拼接——这里只管认词，不猜镜头。
    """
    cfg = cfg or {}
    # 开关在这里也判一次：调用方漏判时不会静默叠上去（双保险，成本为零）
    if not cfg.get("flare_enabled", True):
        return None
    got = _pick(text)
    if not got:
        return None
    kind, px, py = got
    _, _, _, k_gain = FLARE_KINDS[kind]
    gain = float(cfg.get("flare_gain", 0.42)) * k_gain
    return {
        "kind": kind,
        "pos": (px, py),
        "gain": max(0.0, min(1.2, gain)),
        "ghosts": int(cfg.get("flare_ghosts", 5)),
        "streak": float(cfg.get("flare_streak", 0.55)),
        "veil": float(cfg.get("flare_veil", 0.035)),
        "w": int(w), "h": int(h),
    }


def layer_flare(t: float, w: int, h: int, rng, spec: dict, cache: dict | None = None):
    """返回 (rgb, alpha)，与 fx_engine 其它图层接口一致（over 混合）。

    cache 里缓存静态的 mask 场：每帧重算 6 个径向渐变会把这步的耗时翻三倍，
    而位置/尺寸在一镜内是固定的，只有亮度在呼吸。
    """
    cache = cache if cache is not None else {}
    plan = spec.get("plan") or {}
    if not plan:
        return None
    kind = plan.get("kind", "headlight")
    ghost_rgb, streak_rgb, veil_rgb, _ = FLARE_KINDS.get(kind, FLARE_KINDS["headlight"])
    gain = float(spec.get("gain", plan.get("gain", 0.42)))
    px, py = plan.get("pos", (0.26, 0.24))

    key = ("flare", w, h, round(px, 3), round(py, 3),
           int(plan.get("ghosts", 5)), round(float(plan.get("streak", 0.55)), 2))
    masks = cache.get(key)
    if masks is None:
        # 光源本体：一个亮核 + 一圈大柔光
        core = _blob(w, h, px, py, 0.042, 1.8)
        halo = _blob(w, h, px, py, 0.22, 2.4)
        # ghost：沿"光源 → 画面中心"的连线往另一侧排，这是镜片反射的几何结果。
        # 【坑】系数不能乘 2——(0.5-px)*f*2 在 px=0.24 时把 ghost 推到 x>1，
        # 整组跑出画面，画面上只剩"一团雾"。f 取 0.85~1.55 时 ghost 稳稳落在对侧。
        ghosts = []
        n = max(int(plan.get("ghosts", 5)), 1)
        for j in range(n):
            f = 0.85 + 0.70 * (j + 1) / n
            gx = min(max(0.5 + (0.5 - px) * f, 0.02), 0.98)
            gy = min(max(0.5 + (0.5 - py) * f, 0.02), 0.98)
            rad = 0.052 + 0.032 * ((j % 3))
            # 甜甜圈：镜片反射的光斑中间是空的，实心圆点看起来是"贴了白点"
            outer = _blob(w, h, gx, gy, rad, 1.0)
            inner = _blob(w, h, gx, gy, rad * 0.52, 1.0)
            ring = np.clip(outer - 0.72 * inner, 0.0, 1.0)
            ghosts.append((ring, 0.52 / (1 + 0.20 * j)))
        # 横向拉丝：极扁的椭圆，但边缘必须柔——用 2.6 次方衰减，否则就是一条
        # 1px 硬边的白划痕（第一版 0.9% 高度 + 1.2 次方，画面里像划伤）
        yy, xx = np.mgrid[0:h, 0:w]
        sx = (xx - px * w) / (0.92 * w)
        sy = (yy - py * h) / max(0.020 * h, 1.0)
        streak = np.clip(1.0 - np.sqrt(sx * sx + sy * sy), 0.0, 1.0) ** 2.6
        masks = {"core": core, "halo": halo, "ghosts": ghosts, "streak": streak}
        cache[key] = masks

    core = masks["core"]
    halo = masks["halo"]
    streak = masks["streak"]
    # 呼吸：镜头微动 / 光源闪烁。每个 ghost 相位错开，免得整组一起明灭
    breath = 0.86 + 0.14 * np.sin(t * 5.1)
    breathe = 0.80 + 0.20 * np.sin(t * 3.3 + 1.1)

    a_core = gain * core * 0.95 * breath
    a_halo = gain * halo * 0.28 * breathe
    a_gh = np.zeros((h, w), np.float32)
    for m, k in masks["ghosts"]:
        a_gh = a_gh + gain * m * k * (0.72 + 0.28 * np.sin(t * 4.2 + k * 30))
    a_st = gain * float(plan.get("streak", 0.55)) * streak * 0.55 * breathe
    # veil（镜头内散射）：整幅一层极淡的光源色。做成"全屏均匀 alpha"而不是单独
    # 后处理，是为了让它和光晕走同一条混合通道——两套路径会有一处忘了做，
    # 光晕有、雾化没有，看起来像贴上去的
    veil = float(plan.get("veil", 0.035))

    # **分光**：亮核近白、鬼影走光源冷色、拉丝走更饱和的蓝（anamorphic 镀膜）。
    # 全场一个色是"加了滤镜"的典型特征——尤其在亮背景（雾/雪/白墙）上，
    # 同色叠加等于什么都没加，只有色偏才看得出是光晕。
    a = a_core + a_halo + a_gh + a_st + veil
    den = np.maximum(a, 1e-6)[..., None]
    core_rgb = (1.00, 0.98, 0.94)
    rgb = (np.array(core_rgb, np.float32) * (a_core + a_halo)[..., None]
           + np.array(ghost_rgb, np.float32) * a_gh[..., None]
           + np.array(streak_rgb, np.float32) * a_st[..., None]
           + np.array(veil_rgb, np.float32) * veil) / den
    return rgb, np.clip(a, 0.0, 0.92)