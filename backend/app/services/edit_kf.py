"""镜头内关键帧（借 Premiere 的变换关键帧）：位置 / 缩放 / 不透明度。

口径与取舍（2026-12-27，用户列的功能缺口清单 P1）：
- `kf` 的 `t` 是**本镜在时间线上的本地秒**（已扣变速），不是源片时间。剪辑页拖的是
  时间线上的位置，用户脑子里没有"源片第几秒"，所以存时间线时间、渲染端换算。
- 位置/缩放走 `zoompan`：`z` 是相对成片画幅的放大倍数（1.0 = 满幅），`x/y` 是取景窗
  在画面里的偏移（-1..1，0 = 居中）。这个组合能表达推、拉、左右摇、上下移，
  正好对应"镜头内推拉"——以前只有整镜变速与镜间叠化，镜头内是死的。
- 不透明度走 `geq` 的亮度系数：单轨时间线上画面背后就是黑场，所以"不透明度 60%"
  与"亮度乘 0.6"在成片上完全等价。这条比 alpha 通道便宜，也不吃显卡。
  代价：**只压暗、不做真透明叠加**（要真透明叠在别的轨上，用 overlays[] 覆盖轨）。
- 关键帧最多 16 个、按 t 排序；不足 2 个时直接不加滤镜（保持原渲染路径，零成本）。
"""
from __future__ import annotations

KF_MAX = 16
Z_MIN, Z_MAX = 0.5, 2.0
OFF_MAX = 1.0


def _f(v, d: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def norm(kf) -> list[dict]:
    """收成可控范围并按时间排序。t 由调用方（edit_edl）按镜长再夹一次。"""
    out = []
    for i, k in enumerate(kf or []):
        if not isinstance(k, dict):
            continue
        out.append({
            "t": round(max(0.0, _f(k.get("t"), 0.0)), 3),
            "z": round(min(Z_MAX, max(Z_MIN, _f(k.get("z"), 1.0))), 3),
            "x": round(min(OFF_MAX, max(-OFF_MAX, _f(k.get("x"), 0.0))), 3),
            "y": round(min(OFF_MAX, max(-OFF_MAX, _f(k.get("y"), 0.0))), 3),
            "o": round(min(1.0, max(0.0, _f(k.get("o"), 1.0))), 3),
        })
    out.sort(key=lambda k: k["t"])
    return out[:KF_MAX]


def _ramp(kfs: list[dict], field: str) -> str:
    """把这一个字段的 keyframes 折成 ffmpeg 表达式（分段线性，变量 T = 秒）。"""
    if len(kfs) == 1:
        return f"{kfs[0][field]:.4f}"
    parts = []
    for i in range(len(kfs) - 1):
        a, b = kfs[i], kfs[i + 1]
        t0, t1 = a["t"], b["t"]
        v0, v1 = a[field], b[field]
        if abs(t1 - t0) < 1e-4:
            continue
        seg = f"{v0:.4f}+({v1 - v0:.4f})*(T-{t0:.3f})/{t1 - t0:.3f}"
        parts.append((t1, seg))
    if not parts:
        return f"{kfs[0][field]:.4f}"
    expr = f"{kfs[-1][field]:.4f}"
    for t1, seg in reversed(parts):
        expr = f"if(lt(T,{t1:.3f}),{seg},{expr})"
    return expr


def has_zoom(kfs: list[dict]) -> bool:
    return len(kfs) >= 2 and any(abs(k["z"] - 1) > 1e-3 or abs(k["x"]) > 1e-3
                                 or abs(k["y"]) > 1e-3 for k in kfs)


def has_opacity(kfs: list[dict]) -> bool:
    return len(kfs) >= 2 and any(abs(k["o"] - 1) > 1e-3 for k in kfs)


def zoom_clause(kfs: list[dict], w: int, h: int, fps: float) -> str:
    """zoompan 片段。T 换成输出帧号 on/fps——zoompan 内部没有 time 变量，
    用 `on`（已输出帧数）除以 fps 与时间线时间严格对应。"""
    if not has_zoom(kfs):
        return ""
    z = _ramp(kfs, "z").replace("T", f"(on/{fps:.6f})")
    x = _ramp(kfs, "x").replace("T", f"(on/{fps:.6f})")
    y = _ramp(kfs, "y").replace("T", f"(on/{fps:.6f})")
    # x/y 是 -1..1 的偏移：0 → 居中，±1 → 贴到窗边。夹在 0..1 里，避免出黑边。
    cx = f"min(1,max(0,0.5+({x})/2))"
    cy = f"min(1,max(0,0.5+({y})/2))"
    return (f"zoompan=z='{z}':x='(iw-iw/zoom)*{cx}':y='(ih-ih/zoom)*{cy}'"
            f":d=1:s={w}x{h}:fps={fps:.3f}")


def opacity_clause(kfs: list[dict]) -> str:
    """亮度系数：单轨上等价于对黑场的不透明度。"""
    if not has_opacity(kfs):
        return ""
    o = _ramp(kfs, "o")
    # 0.02 保底：全 0 时 geq 会算出纯黑，ffmpeg 仍要编码，给它留一点信号省得被当空帧
    return (f"geq=lum='max(2,lum(X,Y)*({o}))':cb='cb(X,Y)':cr='cr(X,Y)'")


def chain(clip: dict, w: int, h: int, fps: float) -> tuple[str, str]:
    """返回 (zoom 链, 不透明度链)。两段都由调用方接进 filter_complex。"""
    kfs = norm(clip.get("kf") or [])
    if len(kfs) < 2:
        return "", ""
    return zoom_clause(kfs, w, h, fps), opacity_clause(kfs)