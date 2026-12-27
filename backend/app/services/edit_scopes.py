"""示波器（借 Lumetri 的直方图 / 波形图 / 矢量图）：给剪辑页一个**客观读数**。

为什么要有它（2026-12-27 用户清单 P1）：
以前只有 LUT 与调色预设，没有读数。夜景 / 月光这类暗调戏全靠肉眼判断"是不是太黑"，
导出到平台被二次压缩之后才发现黑成一团——那时已经来不及了。

实现取舍：
- **抽帧算，不算整条**。一条 150s 的成片逐帧统计要几十秒，剪辑页拖一下就卡；
  取用户指定的时间点一帧（默认当前选中镜的中点），96×54 缩略后统计，约 120ms。
- 三张图都返回**归一化后的二维数组**，前端 canvas 直接画，不再二次换算。
- 只用 numpy + ffmpeg，不引入 matplotlib（出图会多一个依赖，也没必要）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import voice_service as vs

FFMPEG = vs.FFMPEG
GRAB_W = 96          # 抽帧宽度：示波器看分布，不需要细节
HIST_BINS = 64
WAVE_BINS = 48
VEC_BINS = 48


def _grab(src: Path, at: float) -> "object | None":
    """抽一帧成 rgb24 数组（H×W×3, uint8）。失败返回 None，不抛。"""
    import numpy as np
    try:
        p = vs._video_probe(src)
        w, h = int(p.get("w") or 0), int(p.get("h") or 0)
    except Exception:
        w, h = 0, 0
    if w <= 0 or h <= 0:
        w, h = 16, 9
    gw = GRAB_W
    gh = max(2, int(round(gw * h / max(w, 1) / 2)) * 2)
    # 静图（片头尾卡 / 单图镜）不吃 -ss：image2 单帧 seek 会直接空输出。
    # 不在这里按扩展名分支，先带 seek 跑一次，空了再退回不带 seek —— 一条铁律覆盖两种源。
    for seek in (["-ss", f"{max(0.0, float(at)):.3f}"], []):
        cmd = [str(FFMPEG), "-v", "error"] + seek + [
            "-i", str(src), "-frames:v", "1",
            "-vf", f"scale={gw}:{gh}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=30)
        except Exception:
            continue
        buf = r.stdout
        if len(buf) >= gw * gh * 3:
            return np.frombuffer(buf[: gw * gh * 3], dtype="uint8").reshape(gh, gw, 3)
    return None


def _to_yuv(a):
    """BT.601 全量程近似：示波器只需要相对分布，不做色彩管理。"""
    import numpy as np
    f = a.astype("f4")
    r, g, b = f[..., 0], f[..., 1], f[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u = -0.168736 * r - 0.331264 * g + 0.5 * b + 128.0
    v = 0.5 * r - 0.418688 * g - 0.081312 * b + 128.0
    return y, u, v


def _hist(a) -> dict:
    import numpy as np
    out = {}
    for i, k in enumerate(("r", "g", "b")):
        h, _ = np.histogram(a[..., i], bins=HIST_BINS, range=(0, 256))
        out[k] = (h / max(1, h.max())).round(3).tolist()
    y, _u, _v = _to_yuv(a)
    h, _ = np.histogram(y, bins=HIST_BINS, range=(0, 256))
    out["y"] = (h / max(1, h.max())).round(3).tolist()
    return out


def _waveform(a) -> list[list[int]]:
    """列 → 亮度分布。返回 [bin][col]，bin 0 = 最暗。"""
    import numpy as np
    y, _u, _v = _to_yuv(a)
    gh, gw = y.shape
    bins = np.clip((y / 256.0 * WAVE_BINS).astype("int16"), 0, WAVE_BINS - 1)
    acc = np.zeros((WAVE_BINS, gw), dtype="f4")
    cols = np.arange(gw)[None, :].repeat(gh, axis=0)
    np.add.at(acc, (bins.ravel(), cols.ravel()), 1.0)
    acc = acc / max(1.0, acc.max())
    # 纵向按显示行序返回（0 = 顶部 = 高亮），前端直接画
    return (acc[::-1] * 255).astype("uint8").tolist()


def _vectorscope(a) -> list[list[int]]:
    """U/V 二维分布，48×48。中心 = 无饱和，边缘 = 高饱和。"""
    import numpy as np
    _y, u, v = _to_yuv(a)
    uu = np.clip((u / 256.0 * VEC_BINS).astype("int16"), 0, VEC_BINS - 1)
    vv = np.clip((v / 256.0 * VEC_BINS).astype("int16"), 0, VEC_BINS - 1)
    acc = np.zeros((VEC_BINS, VEC_BINS), dtype="f4")
    np.add.at(acc, (vv.ravel(), uu.ravel()), 1.0)
    acc = acc / max(1.0, acc.max())
    return (acc[::-1] * 255).astype("uint8").tolist()


def _summary(a) -> dict:
    import numpy as np
    y, u, v = _to_yuv(a)
    sat = np.sqrt((u - 128.0) ** 2 + (v - 128.0) ** 2)
    return {
        "lum_mean": round(float(y.mean()), 1),
        "black_pct": round(float((y < 16).mean() * 100), 1),
        "white_pct": round(float((y > 235).mean() * 100), 1),
        "sat_mean": round(float(sat.mean()), 1),
        "contrast": round(float(y.std()), 1),
    }


def _verdict(s: dict) -> list[str]:
    """把读数翻成人话——用户要的是"这镜能不能用"，不是三个数字。"""
    out = []
    if s["lum_mean"] < 28:
        out.append(f"平均亮度 {s['lum_mean']}：偏暗，手机上看会糊成一片")
    elif s["lum_mean"] > 190:
        out.append(f"平均亮度 {s['lum_mean']}：偏亮，高光容易先糊掉")
    if s["black_pct"] > 35:
        out.append(f"纯黑占比 {s['black_pct']}%：暗部细节已经压死")
    if s["white_pct"] > 12:
        out.append(f"过曝像素 {s['white_pct']}%：高光切了")
    if s["contrast"] < 18:
        out.append(f"对比度 {s['contrast']}：发灰，像隔着玻璃拍")
    if s["sat_mean"] > 55:
        out.append(f"平均饱和 {s['sat_mean']}：颜色过艳，平台二次压缩会先崩这里")
    return out or ["读数正常"]


def frame_scope(src: Path, at: float) -> dict:
    a = _grab(src, at)
    if a is None:
        return {"ok": False, "why": "抽帧失败（文件不存在或没有视频轨）"}
    s = _summary(a)
    return {"ok": True, "at": round(float(at), 3), "src": Path(src).name,
            "hist": _hist(a), "wave": _waveform(a), "vector": _vectorscope(a),
            "summary": s, "notes": _verdict(s)}


def clip_scope(doc: dict, clip_id: str, at: float | None = None) -> dict:
    """按 clip 取一帧统计；at 省略时取该镜中点。"""
    from . import edit_edl as ed
    row = next((c for c in ed.timeline(doc) if c.get("id") == clip_id), None)
    if not row:
        return {"ok": False, "why": f"剪辑工程里没有 {clip_id}"}
    src = Path(row.get("src") or "")
    if not src.is_file():
        return {"ok": False, "why": f"素材不在：{src.name}"}
    local = float(row["dur"]) / 2 if at is None else float(at)
    local = max(0.0, min(float(row["dur"]) - 0.05, local))
    # 本地时间 → 源片时间（变速要还原）
    src_t = float(row["in"]) + local * float(row.get("speed") or 1.0)
    r = frame_scope(src, src_t)
    if r.get("ok"):
        r["clip_id"] = clip_id
        r["shot_idx"] = row.get("shot_idx")
        r["local"] = round(local, 3)
    return r


def film_report(doc: dict, film: Path | None) -> dict:
    """整集亮度体检：每镜中点取一帧，列出最暗/最亮/过曝的镜。

    用户的实际痛点是"整集里个别镜黑得离谱"，逐帧统计没必要，逐镜取中点就够定位。
    """
    from . import edit_edl as ed
    rows = ed.timeline(doc)
    items = []
    for r in rows:
        src = Path(r.get("src") or "")
        if not src.is_file():
            continue
        src_t = float(r["in"]) + float(r["dur"]) * 0.5 * float(r.get("speed") or 1.0)
        a = _grab(src, src_t)
        if a is None:
            continue
        s = _summary(a)
        items.append({"clip_id": r["id"], "shot_idx": r.get("shot_idx"), **s})
    if not items:
        return {"ok": False, "why": "没有可读帧"}
    dark = sorted(items, key=lambda x: x["lum_mean"])[:3]
    bright = sorted(items, key=lambda x: -x["lum_mean"])[:3]
    hot = [x for x in items if x["white_pct"] > 12]
    lums = [x["lum_mean"] for x in items]
    spread = round(max(lums) - min(lums), 1)
    notes = []
    if spread > 95:
        notes.append(f"整集亮度跨度 {spread}：极端镜与常规镜差得太多，剪辑点会跳")
    if hot:
        notes.append("过曝像素 >12% 的镜：" + "、".join(f"s{x['shot_idx']}" for x in hot[:6]))
    if dark and dark[0]["lum_mean"] < 26:
        notes.append(f"最暗镜 s{dark[0]['shot_idx']}（{dark[0]['lum_mean']}）建议抬一档或被平台压黑")
    return {"ok": True, "clips": len(items), "spread": spread,
            "dark": dark, "bright": bright, "notes": notes or ["整集亮度分布正常"]}