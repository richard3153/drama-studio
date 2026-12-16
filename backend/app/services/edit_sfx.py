"""音效点（#297 第 11 项）：本地合成音效库 + 按剧情贴点。

为什么不下载素材库：这一项原本被标为"需要本地音效库"，但真要商用还得看授权、
还要按 44.1k/立体声逐条对齐。这里用 numpy 合成一套"够用"的短音效（脚步、开关门、
手机震动、翻纸、衣物摩擦、撞击），体积为零、授权无风险，参数可随镜头调。

口径：
- **不替换原生环境音**，只在其上贴点（与 ⑨ 环境音床同一套混音口径）；
- 每镜最多 3 个点（`fx.sfx.max_per_shot`），多了就是噪音墙；
- 贴点位置按"动作/台词在哪一句"折算到镜内相对位置，再换算成时间轴绝对时间。
"""
from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np

SR = 44100


# ---------------------------------------------------------------- 合成基元

def _env(n: int, a: float = 0.004, d: float = 0.25) -> np.ndarray:
    """快起慢落的包络（attack/release 都是秒）。"""
    t = np.arange(n) / SR
    att = np.clip(t / max(a, 1e-4), 0, 1)
    dec = np.exp(-t / max(d, 1e-4))
    return att * dec


def _noise(n: int) -> np.ndarray:
    rng = np.random.default_rng(7)
    return rng.standard_normal(n)


def _band(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    """简易带通：FFT 上把带外压掉（比 scipy 依赖少，几百毫秒的短音足够）。"""
    n = len(x)
    if n < 16:
        return x
    f = np.fft.rfftfreq(n, 1 / SR)
    X = np.fft.rfft(x)
    mask = ((f >= lo) & (f <= hi)).astype(float)
    # 边缘做一点斜坡，避免硬切造成的"咔"声
    k = max(1, len(mask) // 200)
    mask = np.convolve(mask, np.ones(k) / k, mode="same")
    return np.fft.irfft(X * mask, n)


def _sine(freq: float, n: int, detune: float = 0.0) -> np.ndarray:
    t = np.arange(n) / SR
    x = np.sin(2 * np.pi * freq * t)
    if detune:
        x = 0.6 * x + 0.4 * np.sin(2 * np.pi * (freq * (1 + detune)) * t)
    return x


def synth(kind: str) -> np.ndarray:
    """返回单声道 float32 波形（±1 内）。"""
    if kind == "foot_wet":
        n = int(0.16 * SR)
        x = _band(_noise(n), 900, 5200) * _env(n, 0.002, 0.045)
        x += 0.25 * _sine(110, n) * _env(n, 0.001, 0.03)     # 落地的那一下闷响
    elif kind == "foot_wood":
        n = int(0.18 * SR)
        x = _band(_noise(n), 180, 2200) * _env(n, 0.002, 0.06)
        x += 0.35 * _sine(180, n) * _env(n, 0.001, 0.05)
    elif kind == "foot":
        n = int(0.15 * SR)
        x = _band(_noise(n), 400, 3800) * _env(n, 0.002, 0.05)
    elif kind == "door_open":
        # 缓慢的吱呀：频率上滑 + 窄带噪声，尾部再加一点"开到位"的轻响
        n = int(0.85 * SR)
        t = np.arange(n) / SR
        f = 220 + 260 * (t / t[-1])
        creak = np.sin(2 * np.pi * np.cumsum(f) / SR) * _env(n, 0.05, 0.35)
        x = 0.55 * creak + 0.25 * _band(_noise(n), 300, 1400) * _env(n, 0.05, 0.3)
    elif kind == "door_close":
        n = int(0.30 * SR)
        x = _band(_noise(n), 80, 900) * _env(n, 0.001, 0.08)
        x += 0.8 * _sine(72, n) * _env(n, 0.001, 0.10)
    elif kind == "phone":
        # 两段短震动，像贴在桌面上的那种"嗡—嗡"
        n = int(0.7 * SR)
        t = np.arange(n) / SR
        buzz = (np.sin(2 * np.pi * 168 * t) + 0.5 * np.sin(2 * np.pi * 336 * t))
        gate = ((t > 0.02) & (t < 0.22)).astype(float) + ((t > 0.36) & (t < 0.58)).astype(float)
        x = 0.6 * buzz * gate * 0.6
    elif kind == "paper":
        n = int(0.55 * SR)
        x = _band(_noise(n), 1800, 9000) * (_env(n, 0.03, 0.16) * 0.9)
        # 两下翻动：中间补一个更轻的包络
        t = np.arange(n) / SR
        x += 0.35 * _band(_noise(n), 2200, 8000) * np.where(t > 0.26,
                                                           _env(n, 0.02, 0.10), 0)
    elif kind == "fabric":
        n = int(0.35 * SR)
        x = _band(_noise(n), 600, 4200) * _env(n, 0.02, 0.09)
    elif kind == "impact":
        n = int(0.26 * SR)
        x = _band(_noise(n), 60, 700) * _env(n, 0.0005, 0.07)
        x += 0.9 * _sine(58, n) * _env(n, 0.0005, 0.09)
    else:
        n = int(0.12 * SR)
        x = _noise(n) * _env(n)
    peak = float(np.max(np.abs(x))) or 1.0
    return (x / peak * 0.9).astype(np.float32)


# ---------------------------------------------------------------- 贴点规则

# (关键词组, 音效, 镜内相对位置)。位置是"大概在第几成处"，不是精确同步——
# 精确对位要靠事件表，而这一层是"补质感"，给人耳一个动作存在的证据。
_CUES: list[tuple[tuple[str, ...], str, float]] = [
    (("手机", "震动", "phone", "buzz"), "phone", 0.40),
    (("推门", "开门", "拉门", "door open"), "door_open", 0.18),
    (("关上", "关门", "slam", "shut the door"), "door_close", 0.42),
    (("脚步", "走进", "跑", "踏", "footstep", "walks", "steps"), "foot", 0.12),
    (("信", "信封", "纸", "翻", "paper", "envelope", "letter"), "paper", 0.45),
    (("外套", "衣", "拉链", "cloth", "fabric"), "fabric", 0.30),
    (("打", "扇", "撞", "摔", "夺", "掐", "punch", "slap", "hit", "shove"), "impact", 0.55),
]

_INDOOR = ("室内", "车厢", "电梯", "便利店", "房间", "走廊", "indoor", "room", "cabin")


def cues_for(text: str, scene: str, dur: float, limit: int = 3) -> list[tuple[float, str, float]]:
    """一镜 → [(镜内秒, 音效, 增益)]。同一种音效只贴一次（重复贴=噪音）。"""
    blob = f"{text or ''} {scene or ''}".lower()
    wet = any(k in blob for k in ("雨", "rain", "湿", "wet"))
    indoor = any(k in blob for k in _INDOOR)
    out: list[tuple[float, str, float]] = []
    used: set[str] = set()
    for keys, kind, pos in _CUES:
        if len(out) >= limit:
            break
        if not any(k in blob for k in keys):
            continue
        if kind == "foot":
            kind = "foot_wood" if indoor else ("foot_wet" if wet else "foot")
        if kind in used:
            continue
        used.add(kind)
        gain = 0.9 if kind.startswith("impact") else (0.55 if kind.startswith("foot") else 0.7)
        out.append((round(max(0.0, min(dur * 0.9, dur * pos)), 2), kind, gain))
    return out


# ---------------------------------------------------------------- 本地音效库（优先）

# 库里 4127 条是"录音素材"（雨声/车流/大厅氛围居多），短音效要按词挑、按时长卡。
# 挑不到就用上面的合成件兜底——两条路给同一个 kind，混音层不关心来源。
_LIB_KEYS: dict[str, tuple[str, ...]] = {
    "foot": ("脚步", "footstep", "脚步声音", "走路"),
    "foot_wet": ("脚步", "踩水", "水", "footstep"),
    "foot_wood": ("脚步", "木", "footstep"),
    "door_open": ("开门", "door open", "开锁"),
    "door_close": ("关门", "撞门", "door slam", "关门声"),
    "impact": ("撞击", "冲击", "impact", "打击", "耳光", "拳头"),
}
_LIB_CACHE: dict[str, str] = {}
_LIB_ROOT = Path(__file__).resolve().parents[2] / "data" / "sfx_library" / "media"


def library_for(kind: str) -> Path | None:
    """在本地音效库里挑一条 ≤6s 的短音效（按关键词命中数与时长排序）。"""
    if kind in _LIB_CACHE:
        p = _LIB_CACHE[kind]
        return Path(p) if p and Path(p).is_file() else None
    keys = _LIB_KEYS.get(kind)
    if not keys:
        return None
    idx = _LIB_ROOT.parent / "index.json"
    best: tuple[float, Path] | None = None
    try:
        import json
        recs = json.loads(idx.read_text(encoding="utf-8"))
        for r in recs.values():
            f = r.get("file") or f"{r.get('id')}.{r.get('ext') or 'mp3'}"
            p = _LIB_ROOT / f
            if not p.is_file():
                continue
            d = r.get("duration")
            if d and float(d) > 6.0:
                continue
            blob = " ".join([str(r.get("name") or ""), str(r.get("desc") or ""),
                             " ".join(r.get("tags") or [])]).lower()
            hit = sum(1 for k in keys if k.lower() in blob)
            if not hit:
                continue
            score = hit * 10 - (float(d) if d else 3.0)
            if best is None or score > best[0]:
                best = (score, p)
    except Exception as e:
        print(f"[#297] 音效库检索失败（用合成件）：{e}", flush=True)
        best = None
    _LIB_CACHE[kind] = str(best[1]) if best else ""
    return best[1] if best else None


def _read_wav(path: Path) -> np.ndarray:
    """把任意素材（mp3/wav）读成单声道 float32：借 ffmpeg 解码，避免引音频库依赖。"""
    import subprocess
    import tempfile
    from ..config import FFMPEG
    tmp = Path(tempfile.gettempdir()) / f"sfx_{path.stem}_{abs(hash(str(path))) % 99999}.wav"
    if not tmp.is_file():
        r = subprocess.run([str(FFMPEG), "-y", "-i", str(path), "-ac", "1", "-ar", str(SR),
                            "-t", "2.5", str(tmp)], capture_output=True)
        if r.returncode != 0 or not tmp.is_file():
            return np.zeros(0, dtype=np.float32)
    with wave.open(str(tmp), "rb") as f:
        if f.getsampwidth() != 2:
            return np.zeros(0, dtype=np.float32)
        raw = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
    x = raw.astype(np.float32) / 32768.0
    if not len(x):
        return x
    # 前 40ms 是静音的话剪掉：库里素材十个有八个带前导空白，贴点会迟到
    head = int(0.04 * SR)
    nz = np.nonzero(np.abs(x[: head * 2]) > 0.02)[0]
    if len(nz):
        x = x[max(0, int(nz[0]) - int(0.01 * SR)):]
    peak = float(np.max(np.abs(x))) or 1.0
    return (x / peak * 0.9)[: int(2.5 * SR)].astype(np.float32)


def sample_for(kind: str) -> np.ndarray:
    """优先用库里的真实录音，没有就合成。"""
    p = library_for(kind)
    if p:
        x = _read_wav(p)
        if len(x) > SR // 20:
            return x
    return synth(kind)

def build_track(items: list[dict], shots: dict, out: Path, *, volume: float = 0.55,
                max_per_shot: int = 3, offset: float = 0.0,
                total: float | None = None) -> Path | None:
    """按时间轴把音效点铺到一条静音轨上，返回 wav（失败返回 None）。"""
    total = float(total or (items[-1]["end"] if items else 0.0)) + float(offset or 0.0)
    if total <= 0.2:
        return None
    n = int(total * SR) + SR // 2
    buf = np.zeros(n, dtype=np.float32)
    hit = 0
    for it in items:
        sh = shots.get(it.get("shot_idx"))
        if not sh:
            continue
        text = " ".join([str(getattr(sh, "subject_action", "") or ""),
                         str(getattr(sh, "dialogue", "") or ""),
                         str(getattr(sh, "description", "") or "")])
        dur = float(it.get("dur") or 0)
        for at, kind, gain in cues_for(text, it.get("scene") or "", dur, max_per_shot):
            t0 = float(it["start"]) + float(offset or 0.0) + at
            wav = sample_for(kind)
            if not len(wav):
                continue
            i0 = int(t0 * SR)
            if i0 < 0 or i0 >= n:
                continue
            i1 = min(n, i0 + len(wav))
            buf[i0:i1] += wav[: i1 - i0] * (gain * volume)
            hit += 1
    if not hit:
        return None
    peak = float(np.max(np.abs(buf))) or 1.0
    if peak > 0.98:
        buf *= 0.98 / peak
    pcm = (np.clip(buf, -1, 1) * 32767).astype(np.int16)
    stereo = np.repeat(pcm[:, None], 2, axis=1).reshape(-1)
    out.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out), "wb") as f:
        f.setnchannels(2)
        f.setsampwidth(2)
        f.setframerate(SR)
        f.writeframes(stereo.tobytes())
    print(f"[#297] 音效点 {hit} 个 → {out.name}（{total:.1f}s）", flush=True)
    return out if out.is_file() and out.stat().st_size > 2048 else None