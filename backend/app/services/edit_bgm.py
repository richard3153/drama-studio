"""BGM 自动剪辑器（#267 第 2 轮）。

一句话：把一首 BGM 按成片的**场景边界**和它自己的**节拍/小节**对齐，自动铺满整集。

做法四步：
1. 解码成 44.1k 单声道 → 谱通量（spectral flux）onset 包络；
2. 对包络做自相关求 BPM（60–180 区间），再用锁相搜索求第一拍偏移；
3. 拿 EDL 时间线的场景切换点当"必须落在小节线上"的锚点，选一个源起点 S
   让最多场景边界踩在小节线上（全局相位对齐），或每场从新小节重起；
4. numpy 直接拼波形：整小节循环（循环长度 = m 个小节，接缝 80ms 淡出淡入，
   不做交叉淡化——交叉淡化会让循环后的节拍相位漂移）、结尾淡出、峰值归一。

为什么不用 ffmpeg 的 aloop/afade 拼：aloop 的循环点只能按样本对齐，
小节长度不是整数样本，几轮之后就会听到"拍点偏了"；这里用 numpy 按样本精确定位。

产物：`data/projects/<pid>/edit/bgm/ep<eid>_bgm.wav`（长度 = 成片长度），
并写回 audio_mix 的 bgm.ref + duck 配置，渲染时直接可用。
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import numpy as np

from . import edit_edl
from . import voice_service as vs

FFMPEG, FFPROBE = vs.FFMPEG, vs.FFPROBE

SR = 44100
WIN = 2048
HOP = 1024
FPS = SR / HOP                      # 43.07 帧/秒
SEAM = 0.08                         # 循环接缝淡出淡入（秒）


# ---------------------------------------------------------------- 读音频
def _decode(path: Path) -> np.ndarray:
    """ffmpeg 解成 44.1k 单声道 float32。-vn 丢掉封面图（有些 mp3 带封面会让解码多一路流）。"""
    cmd = [str(FFMPEG), "-v", "error", "-i", str(path), "-vn",
           "-ac", "1", "-ar", str(SR), "-f", "s16le", "-"]
    p = subprocess.run(cmd, capture_output=True)
    if p.returncode != 0:
        raise RuntimeError(f"解码失败：{path.name} {p.stderr.decode('utf-8', 'ignore')[:200]}")
    y = np.frombuffer(p.stdout, dtype="<i2").astype(np.float32) / 32768.0
    if y.size == 0:
        raise RuntimeError(f"解出来是空音频：{path.name}")
    return y


def _onset_env(y: np.ndarray) -> np.ndarray:
    """谱通量 onset 包络：每帧频谱相对上一帧的正向增量之和。"""
    n = 1 + max(0, (len(y) - WIN) // HOP)
    idx = np.arange(WIN)[None, :] + HOP * np.arange(n)[:, None]
    frames = y[idx] * np.hanning(WIN)[None, :]
    mag = np.abs(np.fft.rfft(frames, axis=1))
    mag = np.log1p(10.0 * mag)
    flux = np.diff(mag, axis=0, prepend=mag[:1])
    env = np.maximum(flux, 0.0).sum(axis=1)
    env -= env.mean()
    peak = float(np.abs(env).max()) or 1.0
    return env / peak


def _tempo(env: np.ndarray) -> tuple[float, float]:
    """自相关测速 → (bpm, 拍长帧数 p, 非整数)。只在 60–180 里找，避免半/双倍速歧义。"""
    ac = np.correlate(env, env, mode="full")[len(env) - 1:]
    lag_lo = max(4, int(round(FPS * 60 / 180)))     # 180 BPM
    lag_hi = min(len(ac) - 2, int(round(FPS * 60 / 60)))  # 60 BPM
    if lag_hi <= lag_lo:
        return 120.0, FPS * 0.5
    seg = ac[lag_lo:lag_hi + 1]
    lags = np.arange(lag_lo, lag_hi + 1)
    bpms = 60.0 * FPS / lags
    # 对数正态先验（中心 110 BPM，σ=0.6 个八度）：抑制 180/90、60/120 这类半倍/双倍误判。
    # 不加先验时自相关在 2× 处同样高，长曲子几乎必被判成边界值 180。
    prior = np.exp(-0.5 * (np.log2(bpms / 110.0) / 0.6) ** 2)
    best = int(np.argmax(seg * prior)) + lag_lo
    # 抛物线插值，把拍长细化到小数帧
    if 0 < best < len(ac) - 1:
        a, b, c = ac[best - 1], ac[best], ac[best + 1]
        den = (a - 2 * b + c)
        shift = 0.5 * (a - c) / den if abs(den) > 1e-9 else 0.0
        best = best + max(-0.5, min(0.5, shift))
    bpm = 60.0 * FPS / best
    return bpm, float(best)


def _phase(env: np.ndarray, period: float) -> float:
    """锁相：找一个相位，使整条包络在 phase + k*period 上取样之和最大。"""
    best_p, best_v = 0.0, -1e9
    for ph in np.arange(0.0, period, max(0.1, period / 64)):
        pos = np.arange(ph, len(env) - 1, period)
        v = float(env[np.round(pos).astype(int)].mean())
        if v > best_v:
            best_v, best_p = v, ph
    return best_p / FPS


def analyze(path: Path) -> dict:
    y = _decode(path)
    dur = len(y) / SR
    env = _onset_env(y)
    bpm, period = _tempo(env)
    offset = _phase(env, period)
    beat = 60.0 / bpm
    beats = [offset + k * beat for k in range(min(int((dur - offset) / beat) + 1, 400))]
    # 置信度：拍点上的 onset 强度 / 包络标准差。环境音、drone 这类无节拍素材会掉到 0.3 以下。
    idx = np.round(np.array(beats) * FPS).astype(int)
    idx = idx[(idx >= 0) & (idx < len(env))]
    conf = float(env[idx].mean() / (env.std() + 1e-9)) if idx.size else 0.0
    return {"dur": round(dur, 3), "bpm": round(bpm, 1), "beat": round(beat, 4),
            "offset": round(offset, 4), "confidence": round(conf, 2),
            "beat_ok": conf >= 0.5,
            "beats": [round(t, 4) for t in beats]}


# ---------------------------------------------------------------- 场景边界
def scene_starts(doc: dict) -> list[dict]:
    """场景切换点（第 1 场从 0 开始）。整集一个场景时只有 1 条。"""
    tl = edit_edl.timeline(doc)
    starts, prev = [], None
    for seg in tl:
        sc = seg.get("scene") or ""
        if prev is None or sc != prev:
            starts.append({"t": round(float(seg["start"]), 3), "scene": sc,
                           "clip": seg.get("shot_idx")})
        prev = sc
    return starts


def anchors(doc: dict) -> list[dict]:
    """小节线要对齐的参考点：场景切换（权重 2）+ 台词入口（权重 1）。

    单场景剧集（ep9 全在「末班地铁车厢」）只看场景点等于没锚点，所以台词入口必须进来：
    让每段对白开头落在小节线上，音乐"起句"再让人说话，听感才对。
    """
    tl = edit_edl.timeline(doc)
    out = [{"t": 0.0, "kind": "scene", "label": "开场", "w": 2.0, "grid": "bar"}]
    prev_scene = tl[0].get("scene") if tl else None
    last_line = -9.0
    for seg in tl:
        t = round(float(seg["start"]), 3)
        sc = seg.get("scene") or ""
        if sc != prev_scene:
            out.append({"t": t, "kind": "scene", "label": f"场景：{sc}", "w": 2.0, "grid": "bar"})
            prev_scene = sc
        if seg.get("lines") and (t - last_line) >= 0.5:
            who = (seg["lines"][0] or {}).get("who") or ""
            # 台词只要求踩"拍"（半个小节），要求它踩小节线的话 8 句台词得硬塞 8 个空小节，
            # 音乐会一顿一顿的；踩拍点听感已经够齐。
            out.append({"t": t, "kind": "line", "label": f"台词入口 {who}".strip(),
                        "w": 1.0, "grid": "beat"})
            last_line = t
    return out


def _err(t: float, grid: float) -> float:
    """t 到「grid 间隔的小节线」的距离（秒）。"""
    if grid <= 0:
        return 0.0
    r = t % grid
    return min(r, grid - r)


def plan(doc: dict, an: dict, mode: str = "global", bars: int = 4,
         xfade: float = SEAM) -> dict:
    """出铺曲方案：每段从源的哪个位置起、循环多长、接缝在哪。"""
    tl = edit_edl.timeline(doc)
    if not tl:
        raise ValueError("EDL 是空的，先按分镜重建")
    total = float(tl[-1]["end"])
    starts = anchors(doc)
    beat = an["beat"]
    bars = max(1, int(bars))
    bar = beat * bars
    off = an["offset"]
    src_dur = an["dur"]
    # 没明显节拍（环境音/drone/flat 音乐）：不硬套 BPM，退回 4 秒一段的等长循环，
    # 报告里也标 beat_ok=False，别让界面显示一个假 BPM。
    if not an.get("beat_ok", True):
        beats_ok = False
        bar, beat, off = 4.0, 1.0, 0.0
    else:
        beats_ok = True

    jmax = max(1, int(round(bar / beat)))           # 一个小节里的拍数

    def anchor_err(t: float, S: float, a: dict) -> float:
        g = bar if a.get("grid") == "bar" else beat
        return _err(t - S + off, g)

    # 全局：源起点 S 取 offset + j*beat（永远是拍点），让锚点整体踩小节/拍点
    best_j, best_cost = 0, None
    for j in range(jmax):
        S = off + j * beat
        cost = sum(a["w"] * anchor_err(a["t"], S, a) ** 2 for a in starts)
        if best_cost is None or cost < best_cost:
            best_cost, best_j = cost, j
    S_global = off + best_j * beat

    def loop_len(start: float) -> float:
        m = int((src_dur - start) // bar)
        if m < 1:
            return max(0.5, min(src_dur - start, total))
        L = m * bar
        return L if L < total else total

    segments = []
    if mode == "per_scene":
        # 每场从新小节起：同一首曲子按场错开一个小节，听感有变化又始终踩拍点
        m_loop = max(1, int((src_dur - off) // bar))
        cuts = [0.0] + [a["t"] for a in starts if a["kind"] == "scene" and a["t"] > 0]
        for i, t0 in enumerate(cuts):
            t1 = cuts[i + 1] if i + 1 < len(cuts) else total
            S = off + (i % m_loop) * bar
            segments.append({"t0": round(t0, 3), "t1": round(t1, 3),
                             "src_from": round(S, 4), "loop": round(min(loop_len(S), max(t1 - t0, bar)), 4),
                             "scene": f"第 {i + 1} 场", "err_ms": 0})
        for a in starts:
            a["err_ms"] = 0        # 每场重起 = 起点天然在小节线上
    else:
        L = loop_len(S_global)
        segments.append({"t0": 0.0, "t1": round(total, 3),
                         "src_from": round(S_global, 4), "loop": round(L, 4),
                         "scene": "整集连续", "err_ms": 0})
        for a in starts:
            a["err_ms"] = int(round(anchor_err(a["t"], S_global, a) * 1000))

    seams = []
    for seg in segments:
        L = seg["loop"]
        if L <= 0 or L >= total:
            continue
        k = seg["t0"] + L
        while k < seg["t1"] - 1e-6:
            seams.append(round(k, 3))
            k += L
    return {"mode": mode, "bars": bars, "bar": round(bar, 4), "beat": round(beat, 4),
            "bpm": an["bpm"], "beat_ok": beats_ok, "total": round(total, 3),
            "scenes": starts, "segments": segments, "seams": seams,
            "xfade": round(xfade, 3),
            "max_err_ms": max([s.get("err_ms", 0) for s in starts] or [0]),
            "mean_err_ms": int(round(sum(s.get("err_ms", 0) for s in starts) / max(len(starts), 1)))}


# ---------------------------------------------------------------- 拼波形
def build(src: Path, plan_doc: dict, out: Path, fade_in: float = 0.8,
          fade_out: float = 2.0) -> dict:
    y = _decode(src)
    src_dur = len(y) / SR
    total = float(plan_doc["total"])
    n = int(round(total * SR))
    buf = np.zeros(n + 1, np.float32)

    def read_loop(start: float, length: float, L: float) -> np.ndarray:
        """从 start 起读 length 秒；到 start+L 就回绕到 start（在小节线上循环，不漂拍）。"""
        i0 = int(round(start * SR))
        cnt = max(1, int(round(length * SR)))
        span = max(1, int(round((L or length) * SR)))
        pos = (i0 + (np.arange(cnt) % span)) % len(y)
        return y[pos]

    for seg in plan_doc["segments"]:
        t0, t1 = float(seg["t0"]), float(seg["t1"])
        dur = max(0.0, t1 - t0)
        if dur <= 0:
            continue
        L = float(seg["loop"]) or dur
        # 逐循环块铺，块间 80ms 淡出淡入（不做交叉淡化，保相位）
        t = 0.0
        while t < dur - 1e-6:
            blk = min(L, dur - t)
            if blk < 0.02:
                break
            s = read_loop(float(seg["src_from"]), blk, L)
            w = np.ones_like(s)
            f = int(min(SEAM, blk / 2) * SR)
            if f > 1:
                ramp = (1 - np.cos(np.linspace(0, np.pi, f))) / 2
                if t > 1e-6:
                    w[:f] *= ramp
                if t + blk < dur - 1e-6:
                    w[-f:] *= ramp[::-1]
            i0 = int(round((t0 + t) * SR))
            seg_n = min(len(s), len(buf) - i0)
            if seg_n <= 0:
                break
            buf[i0:i0 + seg_n] += s[:seg_n] * w[:seg_n]
            t += blk

    # 整片淡入/淡出
    fi = max(0, int(fade_in * SR)) if fade_in > 0 else 0
    if fi > 1:
        buf[:fi] *= (1 - np.cos(np.linspace(0, np.pi, fi))) / 2
    fo = max(0, int(fade_out * SR)) if fade_out > 0 else 0
    if fo > 1:
        buf[-fo:] *= (1 + np.cos(np.linspace(0, np.pi, fo))) / 2

    peak = float(np.abs(buf).max())
    if peak > 1e-6:
        buf = buf / peak * 0.89          # 峰值 -1dBFS，混音里的 volume 才有可比性

    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    import wave
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.clip(buf, -1, 1) * 32767).astype("<i2").tobytes())
    import os
    os.replace(tmp, out)
    return {"file": str(out), "dur": round(len(buf) / SR, 3), "src_dur": round(src_dur, 3),
            "peak_db": round(20 * math.log10(max(peak, 1e-9)), 1)}


# ---------------------------------------------------------------- 一步到位
def pick(pid: int, eid: int, limit: int = 4) -> dict:
    """按剧情给一集自动选 BGM（#302：让「02_BGM 整列为空」有一个一键解法）。

    选曲口径（都不是随手取的）：
    1. 只在本机已下载的库里选（离线硬约束，且不碰云端）；
    2. 时长要够铺满成片——短曲要在场景切换点重入，接缝越多越容易出「突然安静」，
       所以时长 ≥ 成片 60% 的优先，越接近整条越好；
    3. 情绪对得上：拿整集剧本 + 场景文本，和曲名/描述/标签做中文情绪词命中，
       夜雨/悬疑/告别这套文本要的是「压抑、克制的钢琴/氛围」，不是史诗鼓点。
    返回 top-N 候选与命中理由，调用方自己决定要不要真用第一首。
    """
    import re
    from sqlalchemy import select
    from .. import audio_mix, sfx_library as sfx
    from ..db import Episode, SessionLocal, Shot

    with SessionLocal() as db:
        doc = edit_edl.load(db, pid, eid)
        ep_row = db.get(Episode, eid)
        text = ""
        if ep_row is not None:
            text = " ".join(str(getattr(ep_row, k, "") or "") for k in
                            ("title", "synopsis", "outline", "content"))
        text += " " + " ".join(str(s.get("note") or "") for s in doc.get("shots") or [])
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)).all()
        text += " " + " ".join(f"{s.subject_action or ''}{(s.dialogue or '')}" for s in rows)
    total = 0.0
    for c in doc.get("clips") or []:
        sp = float(c.get("speed") or 1.0) or 1.0
        total += max((float(c.get("out") or 0) - float(c.get("in") or 0)) / sp
                     - float(c.get("xfade") or 0), 0.0)
    # 渲染/分轨过的话，对账报告里的 total 才是含片头卡的真长度，优先用它
    rep = Path(edit_edl.edit_dir(pid)) / f"edit_ep{eid}" / "tracks" / "track_report.json"
    try:
        if rep.is_file():
            total = float(json.loads(rep.read_text(encoding="utf-8")).get("total") or total)
    except Exception:
        pass
    total = total or 1.0

    # 剧情 → 想要的曲风：从剧本/场景/台词里读情绪，再拿这套词去比曲名。
    # （旧版要求「曲名命中」且「剧本也命中同一个词」，两个都得中才算分，结果只剩「夜」这种
    #   泛词，最后挑出「蟋蟀夜间氛围」「侏儒行走卡通」——比没有 BGM 更糟。）
    MOOD = {
        "雨": ("雨", "rain"), "夜": ("夜", "night"), "离别": ("离别", "告别", "离开"),
        "孤独": ("孤独", "一个人", "独自"), "压抑": ("压抑", "低落", "沉重"),
        "悬疑": ("悬疑", "秘密", "信", "信封", "不解"), "紧张": ("紧张", "对峙", "冲突"),
    }
    mood_tags = set()
    ctx = (text or "").lower()
    for tag, kws in MOOD.items():
        if any(k in ctx for k in kws):
            mood_tags.add(tag)

    # 曲风词：想要（加）/ 明确不要（减）。这套是「夜雨站台、克制、留白」的取向。
    want = {"氛围": 6, "ambient": 5, "drone": 5, "钢琴": 6, "piano": 6, "弦乐": 5,
            "strings": 4, "低沉": 5, "缓慢": 4, "slow": 4, "忧伤": 5, "sad": 4,
            "emotional": 4, "cinematic": 3, "电影感": 3, "阴暗": 3, "dark": 3,
            "悬疑": 4, "mystery": 4, "tension": 4, "雨": 3, "rain": 3, "夜": 2, "night": 2}
    avoid = {"epic": -7, "action": -5, "war": -5, "trailer": -5, "battle": -6,
             "恐怖": -9, "horror": -9, "惊悚": -9, "scary": -9, "命中": -6, "jump": -6,
             "卡通": -9, "cartoon": -9, "鬼祟": -9, "搞笑": -9, "funny": -9, "儿歌": -9,
             "蟋蟀": -9, "昆虫": -9, "鸟": -6, "自然": -6, "动物": -7, "欢快": -8,
             "热血": -8, "震撼": -4, "鼓": -4, "节奏快": -5, "战斗": -8,
             "preview": -6, "试听": -6, "短版": -5}
    cand = []
    for r in sfx.rows():
        if r.get("track") != "bgm" or not r.get("downloaded"):
            continue
        d = float(r.get("duration") or 0) or 0.0
        if d < 12:
            continue
        name = f"{r.get('name') or ''} {r.get('desc') or ''} {' '.join(r.get('tags') or [])}".lower()
        score = 0.0
        hits = []
        for k, w in want.items():
            if k in name:
                score += w
                hits.append(k)
        for k, w in avoid.items():
            if k in name:
                score += w
        # 剧本情绪点到曲名同族词，额外加权（只有「夜」时加得很少，避免泛词主导）
        for tag in mood_tags:
            if tag in name:
                score += 3 if tag in ("夜", "雨") else 5
        # 时长：够长加分（最多 +10，短曲要在场景点循环重入，接缝越多越容易「突然安静」）
        ratio = d / total
        score += min(ratio, 1.0) * 10
        if ratio < 0.3:
            score -= 5
        # 长曲偏好：本地库里 BGM 全在 12~57s，循环点就是接缝点，能少循环一次就少一次
        if d >= 50:
            score += 6
        elif d >= 40:
            score += 4
        elif d >= 30:
            score += 2
        cand.append({"ref": r["id"], "name": r.get("name"), "duration": d,
                     "score": round(score, 2), "hits": hits,
                     "why": ("命中 " + "、".join(dict.fromkeys(hits)) if hits else "无曲风词命中") +
                            f"；时长 {d:.0f}s / 成片 {total:.0f}s"})
    cand.sort(key=lambda x: (-x["score"], -x["duration"]))
    return {"episode_id": eid, "total": round(total, 3), "picked": cand[0] if cand else None,
            "candidates": cand[:limit], "pool": len(cand)}


def auto(pid: int, eid: int, ref: str, mode: str = "global", bars: int = 4,
         volume: float = 0.22, fade_in: float = 0.8, fade_out: float = 2.0,
         duck: bool = True, amount_db: float = 12.0) -> dict:
    """分析 → 方案 → 拼 BGM 轨 → 写回 audio_mix（含闪避）。ref 可为音效库 id 或绝对路径。"""
    from ..db import SessionLocal
    from .. import audio_mix, sfx_library as sfx

    src = sfx.resolve(ref) if ref else None
    if not src or not Path(src).is_file():
        raise ValueError(f"找不到 BGM 素材：{ref}")
    src = Path(src)

    with SessionLocal() as db:
        doc = edit_edl.load(db, pid, eid)
    an = analyze(src)
    p = plan(doc, an, mode=mode, bars=bars)
    out = Path(edit_edl.edit_dir(pid)) / "bgm" / f"ep{eid}_bgm.wav"
    info = build(src, p, out, fade_in=fade_in, fade_out=fade_out)
    audio_mix.set_bgm(pid, eid, str(out), volume=volume, fade_in=0.0, fade_out=0.0)
    if duck:
        audio_mix.set_duck(pid, eid, enabled=True, amount_db=amount_db)
    return {"ok": True, "analysis": an, "plan": p, "track": info,
            "src_name": (sfx.find(ref) or {}).get("name") or src.name,
            "file_url": f"/api/episodes/{eid}/bgm-file",
            "mix": audio_mix.summary(pid, eid)}