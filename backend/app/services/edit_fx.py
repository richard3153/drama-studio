"""特效层（#296）：成片渲染的画面/节奏/声音/文字四类效果。

用户 2026-12-16 圈的七项（其余 6/11/14 需要装模型或素材库，进下一批）：
1. LUT 调色：按场景自动套「夜雨青蓝 / 室内暖调」，带强度
2. 胶片颗粒 + 暗角
3. Bloom：雨夜高光自动泛光
5. 分镜加速：0.8–1.6 倍段内变速（每个切点保持正常速度，不在渐变中途切）
8. 转场升级：白闪 / 黑场 / 叠化 / 推移，按情绪自动选
9. 环境音床：雨 / 街道 / 室内底噪，从场景表推
13. 片头片尾卡：剧名、集号、下集预告

设计口径：
- **不改现有剪辑语义**。所有效果都在 conform 阶段以滤镜或独立音轨实现，
  不改变 clip 的入出点与时长（唯一例外是片头片尾卡，它会整体后移时间轴，
  所以把偏移量显式传给混音与字幕，不靠"大概齐"）。
- **全部可关**。配置落在 `data/projects/{pid}/edit/ep{eid}_fx.json`，
  默认全开但强度保守；关掉任意一项渲染结果应回到 #295 的样子。
- **效果强度写死上限**。滤镜链里所有参数都有夹取，界面传什么都不会把片子调成
  一张废图（用户手滑拉满也不会瞎）。
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

from ..db import Shot
from . import voice_service as vs

FFMPEG = vs.FFMPEG

# ---------------------------------------------------------------- 配置

DEFAULTS: dict = {
    "lut": {"on": True, "strength": 0.55},          # 1
    "grain": {"on": True, "amount": 10, "vignette": 0.45},   # 2
    "bloom": {"on": True, "strength": 0.34},        # 3
    "speed": {"on": True, "min": 0.85, "max": 1.45},  # 5（只用于"自动变速"按钮）
    "transition": {"on": True, "flash": 0.12, "blackout": 0.22},  # 8
    "ambient": {"on": True, "volume": 0.5, "xfade": 0.15},        # 9
    "cards": {"on": True, "title_sec": 2.6, "end_sec": 3.2,
              "title": "", "subtitle": "", "next_hint": ""},       # 13
}


def _merge(base: dict, patch: dict) -> dict:
    out = json.loads(json.dumps(base))
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def fx_path(pid: int, eid: int) -> Path:
    d = vs._proj_dir(pid) / "edit"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"ep{eid}_fx.json"


def load(pid: int, eid: int) -> dict:
    p = fx_path(pid, eid)
    if p.is_file():
        try:
            return _merge(DEFAULTS, json.loads(p.read_text(encoding="utf-8")))
        except Exception as e:
            print(f"[#296] 特效配置读取失败，用默认值：{e}", flush=True)
    return json.loads(json.dumps(DEFAULTS))


def save(pid: int, eid: int, cfg: dict) -> dict:
    cfg = _clamp(_merge(DEFAULTS, cfg))
    p = fx_path(pid, eid)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return cfg


def _f(v, lo, hi, dflt=0.0) -> float:
    try:
        return max(lo, min(hi, float(v)))
    except (TypeError, ValueError):
        return dflt


def _clamp(cfg: dict) -> dict:
    """所有参数夹到安全区间：界面传 999 也不会把片子调坏。"""
    lut = cfg.get("lut") or {}
    lut["on"] = bool(lut.get("on"))
    lut["strength"] = _f(lut.get("strength"), 0.0, 1.0, 0.55)
    gr = cfg.get("grain") or {}
    gr["on"] = bool(gr.get("on"))
    gr["amount"] = _f(gr.get("amount"), 0, 24, 10)
    gr["vignette"] = _f(gr.get("vignette"), 0.0, 1.0, 0.45)
    bl = cfg.get("bloom") or {}
    bl["on"] = bool(bl.get("on"))
    bl["strength"] = _f(bl.get("strength"), 0.0, 0.8, 0.34)
    sp = cfg.get("speed") or {}
    sp["on"] = bool(sp.get("on"))
    sp["min"] = _f(sp.get("min"), 0.8, 1.0, 0.85)
    sp["max"] = _f(sp.get("max"), 1.0, 1.6, 1.45)
    tr = cfg.get("transition") or {}
    tr["on"] = bool(tr.get("on"))
    tr["flash"] = _f(tr.get("flash"), 0.06, 0.3, 0.12)
    tr["blackout"] = _f(tr.get("blackout"), 0.1, 0.6, 0.22)
    am = cfg.get("ambient") or {}
    am["on"] = bool(am.get("on"))
    am["volume"] = _f(am.get("volume"), 0.0, 1.0, 0.5)
    am["xfade"] = _f(am.get("xfade"), 0.0, 1.0, 0.15)
    cd = cfg.get("cards") or {}
    cd["on"] = bool(cd.get("on"))
    cd["title_sec"] = _f(cd.get("title_sec"), 0.0, 8.0, 2.6)
    cd["end_sec"] = _f(cd.get("end_sec"), 0.0, 10.0, 3.2)
    cfg.update({"lut": lut, "grain": gr, "bloom": bl, "speed": sp,
                "transition": tr, "ambient": am, "cards": cd})
    return cfg


# ---------------------------------------------------------------- 1) LUT：按场景分档

# 每档：curves 三道 + eq。夜雨青蓝是 P14 的主调（用户逐镜确认过的"夜站台"），
# 室内暖调用在便利店/电梯/车厢这类封闭空间，白天只做很轻的对比。
# 注意：本机 ffmpeg（video2dlssnr 自带的那份）**没有 eq 滤镜**，所以对比/饱和
# 全部用 curves（RGB 三段曲线，能同时做冷暖与 S 形对比）+ colorchannelmixer（饱和度
# 矩阵）实现。这两者都在 gbrp 上可跑，输出可预测；eq 一旦缺就整条链崩（第一版就崩了）。
_LOOKS = {
    # 夜雨青蓝：**只把阴影推向青蓝、中间调几乎不动**。第一版把 0.5 压到 0.45，
    # 实测整张脸暗了 25%、皮肤发灰，用户要的是"雨夜冷光"不是"欠曝"。
    "night_rain": {
        "curves": "curves=red='0/0 0.25/0.235 0.5/0.49 0.75/0.755 1/1':"
                  "green='0/0.008 0.25/0.245 0.5/0.512 0.75/0.765 1/1':"
                  "blue='0/0.03 0.25/0.265 0.5/0.548 0.75/0.785 1/1'",
        "sat": 0.95,
    },
    "neon": {
        "curves": "curves=red='0/0.02 0.25/0.27 0.5/0.51 0.75/0.77 1/1':"
                  "green='0/0 0.25/0.23 0.5/0.48 0.75/0.75 1/1':"
                  "blue='0/0.04 0.25/0.30 0.5/0.57 0.75/0.80 1/1'",
        "sat": 1.18,
    },
    "warm_indoor": {
        "curves": "curves=red='0/0.015 0.25/0.265 0.5/0.525 0.75/0.765 1/1':"
                  "green='0/0.008 0.25/0.255 0.5/0.515 0.75/0.762 1/1':"
                  "blue='0/0 0.25/0.235 0.5/0.472 0.75/0.735 1/0.985'",
        "sat": 1.05,
    },
    "day": {
        "curves": "curves=all='0/0 0.25/0.238 0.5/0.508 0.75/0.765 1/1'",
        "sat": 1.0,
    },
}

_INDOOR = ("室内", "车厢", "电梯", "办公室", "便利店", "房间", "办公室", "走廊",
           "indoor", "interior", "room", "car", "cabin", "elevator", "office")
_NIGHT = ("夜", "night", "晚", "凌晨", "深夜")
_NEON = ("霓虹", "neon", "招牌", "灯箱", "赛博")


def look_of(scene: str = "", text: str = "") -> str:
    """场景 → 调色档位。只看"这一镜是什么空间、什么时段"，不看情绪。"""
    s = f"{scene or ''} {text or ''}".lower()
    if any(k in s for k in _NEON):
        return "neon"
    if any(k in s for k in _INDOOR):
        return "warm_indoor"
    if any(k in s for k in _NIGHT):
        return "night_rain"
    return "day"


def sat_matrix(s: float) -> str:
    """RGB 饱和度矩阵（Rec.709 亮度权重）。s=1 时单位矩阵，直接旁路。"""
    lr, lg, lb = 0.2126, 0.7152, 0.0722
    a = float(max(0.0, min(2.0, s)))
    rr = lr * (1 - a) + a
    rg = lg * (1 - a)
    rb = lb * (1 - a)
    gr = lr * (1 - a)
    gg = lg * (1 - a) + a
    gb = lb * (1 - a)
    br = lr * (1 - a)
    bg = lg * (1 - a)
    bb = lb * (1 - a) + a
    return (f"colorchannelmixer=rr={rr:.4f}:rg={rg:.4f}:rb={rb:.4f}:"
            f"gr={gr:.4f}:gg={gg:.4f}:gb={gb:.4f}:"
            f"br={br:.4f}:bg={bg:.4f}:bb={bb:.4f}")


def grade_chain(look: str, strength: float) -> str:
    """调色链（在 gbrp 上跑）：先分通道曲线定冷暖，再按档位调饱和。"""
    cfg = _LOOKS.get(look) or _LOOKS["day"]
    parts = [cfg["curves"]]
    if abs(float(cfg.get("sat") or 1.0) - 1.0) > 0.01:
        parts.append(sat_matrix(float(cfg["sat"])))
    return ",".join(parts)


def bloom_params(w: int) -> tuple[int, float]:
    """泛光半径按画幅走：9:16 的 544 宽用 sigma≈14，1080 宽用 ≈26。"""
    sigma = int(max(8, min(40, round(w / 38))))
    return sigma, 0.62      # 第二值是"只保留高光"的曲线拐点


def grain_chain(amount: float, vig: float) -> str:
    a = int(max(0, min(24, round(amount))))
    parts = []
    if a > 0:
        parts.append(f"noise=alls={a}:allf=t+u")
    if vig > 0.01:
        ang = math.pi / (2.4 + 3.2 * float(vig))     # 越大越暗
        parts.append(f"vignette=angle={ang:.4f}:mode=forward")
    return ",".join(parts)


# ---------------------------------------------------------------- 8) 转场：按情绪选型

_IMPACT = ("打", "掐", "撞", "摔", "夺", "扯", "扇", "踢", "推倒", "砸", "抢",
           "slap", "punch", "hit", "grab", "shove", "throw")
_SOFT = ("哭", "沉默", "低头", "转身离开", "回望", "叹息", "collapse", "cry", "silence")
_SCENE_CHANGE = ("转场", "数小时后", "次日", "later", "next day")


def transition_style(prev_text: str, cur_text: str, same_scene: bool) -> str:
    """返回 over(叠化类 xfade 名) | flash(白闪入) | black(黑场入) | slide(推移)。

    只在"已有的重叠"或"硬切"上换形态，绝不自己加时长——时长由剪辑工程说了算。
    """
    t = f"{prev_text or ''} {cur_text or ''}"
    if any(k in t for k in _IMPACT):
        return "flash"
    if any(k in t for k in _SCENE_CHANGE):
        return "black"
    if any(k in t for k in _SOFT):
        return "black"
    if not same_scene:
        return "slide"
    return "over"


XFADE_FOR = {"over": "fade", "flash": "fadewhite", "slide": "slideleft"}


def enter_clause(style: str, flash: float, blackout: float) -> str:
    """硬切镜的"入点效果"：白闪入 / 黑场入。不改时长，只是首帧渐显。"""
    if style == "flash":
        return f"fade=t=in:st=0:d={flash:.3f}:color=white"
    if style == "black":
        return f"fade=t=in:st=0:d={blackout:.3f}:color=black"
    return ""


# ---------------------------------------------------------------- 9) 环境音床

_BEDS = {
    # 雨：粉噪 + 高通去掉"风箱感"，再做一次轻 tremolo 让雨点有起伏
    "rain": ("anoisesrc=c=pink:a=0.30:r=44100:seed=7,"
             "highpass=f=520,lowpass=f=7200,tremolo=f=0.7:d=0.25"),
    # 街道/地铁：棕噪压低频，像远处的车流与轨道
    "street": ("anoisesrc=c=brown:a=0.26:r=44100:seed=11,"
               "lowpass=f=320,tremolo=f=0.25:d=0.15"),
    # 室内：很轻的房底噪（空调/灯管）
    "room": "anoisesrc=c=pink:a=0.07:r=44100:seed=23,lowpass=f=1400",
}


def bed_kind(scene: str = "", text: str = "") -> str:
    s = f"{scene or ''} {text or ''}".lower()
    if any(k in s for k in ("雨", "rain", "storm")):
        return "rain"
    if any(k in s for k in _INDOOR):
        return "room"
    return "street"


def _run(args: list, hint: str):
    return vs._run_ff([str(FFMPEG), "-y"] + args, hint)


def ambient_bed(items: list[dict], out: Path, volume: float, xfade: float,
                offset: float = 0.0) -> Path | None:
    """按镜头逐个生成底噪，再顺次接起来（跨场景交叉淡化）。返回整条 wav。"""
    segs: list[Path] = []
    tmp_dir = out.with_name(out.stem + "_parts")
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for i, it in enumerate(items):
        kind = bed_kind(it.get("scene") or "", it.get("text_hint") or "")
        dur = max(0.3, float(it["dur"]) + (xfade if i else 0.0))
        seg = tmp_dir / f"bed{i + 1:03d}_{kind}.wav"
        try:
            _run(["-f", "lavfi", "-i", _BEDS[kind], "-t", f"{dur:.3f}",
                  "-af", f"volume={volume:.3f},afade=t=in:st=0:d=0.05",
                  "-ar", "44100", "-ac", "2", str(seg)], f"环境音床 s{it.get('shot_idx')}")
        except Exception as e:
            print(f"[#296] 环境音床 s{it.get('shot_idx')} 生成失败：{e}", flush=True)
            continue
        if seg.is_file() and seg.stat().st_size > 1024:
            segs.append(seg)
    if not segs:
        return None
    lst = tmp_dir / "list.txt"
    lst.write_text("".join(f"file '{s.as_posix()}'\n" for s in segs), encoding="utf-8")
    raw = out if not offset else out.with_name(out.stem + "_raw.wav")
    try:
        _run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(raw)],
             "环境音床拼接")
        if not (raw.is_file() and raw.stat().st_size > 1024):
            return None
        if not offset:
            return raw
        # 片头卡期间不该有雨声：整条床后移 offset（否则片头卡一出现就在下雨）
        d = int(round(max(0.0, float(offset)) * 1000))
        _run(["-i", str(raw), "-af", f"adelay={d}|{d}", "-c:a", "pcm_s16le",
              "-ar", "44100", "-ac", "2", str(out)], "环境音床对位片头卡")
        if out.is_file() and out.stat().st_size > 1024:
            try:
                raw.unlink()
            except OSError:
                pass
            return out
    except Exception as e:
        print(f"[#296] 环境音床拼接失败：{e}", flush=True)
    return raw if raw.is_file() else None


# ---------------------------------------------------------------- 13) 片头 / 片尾卡

def _font(size: int):
    from PIL import ImageFont
    for p in (r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc"):
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _card_png(path: Path, w: int, h: int, lines: list[tuple[str, int, int]],
              accent: bool = False):
    """生成一张卡片 PNG：深色底 + 居中文字 + 一条细横线（accent=片头用暖白）。"""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (w, h), (8, 10, 14))
    dr = ImageDraw.Draw(im)
    # 极轻的暗角，避免纯色底在大屏上像"缺画面"
    for i in range(18):
        a = int(10 + i * 2)
        dr.rectangle([i * 4, i * 4, w - i * 4, h - i * 4], outline=(a, a + 2, a + 6))
    total = sum(ln[2] + 26 for ln in lines)
    y = (h - total) // 2
    for text, size, gap in lines:
        f = _font(size)
        try:
            tw = dr.textlength(text, font=f)
        except Exception:
            tw = len(text) * size * 0.6
        col = (238, 232, 220) if accent else (222, 226, 232)
        dr.text(((w - tw) / 2, y), text, font=f, fill=col)
        y += size + gap
    dr.rectangle([w * 0.32, y + 6, w * 0.68, y + 8],
                 fill=(196, 88, 64) if accent else (90, 110, 130))
    im.save(path)


def _card_mp4(png: Path, out: Path, dur: float, w: int, h: int, fps: float):
    _run(["-loop", "1", "-i", str(png), "-t", f"{dur:.3f}",
          "-vf", f"scale={w}:{h},setsar=1,fps={fps},format=yuv420p",
          "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", "-pix_fmt", "yuv420p",
          "-an", str(out)], "片头/片尾卡编码")


def build_cards(cfg: dict, project, episode, work: Path, w: int, h: int,
                fps: float) -> tuple[Path | None, Path | None]:
    """生成片头/片尾卡 mp4。文字优先用配置，留空时按项目/剧集自动拼。"""
    c = cfg.get("cards") or {}
    if not c.get("on"):
        return None, None
    name = (c.get("title") or getattr(project, "name", "") or "未命名项目").strip()
    idx = int(getattr(episode, "idx", 0) or 0)
    etitle = (getattr(episode, "title", "") or "").strip()
    sub = (c.get("subtitle") or (f"第 {idx} 集 · {etitle}" if etitle else f"第 {idx} 集")).strip()
    head = None
    if float(c.get("title_sec") or 0) > 0.05:
        png = work / "card_title.png"
        _card_png(png, w, h, [(name, int(h * 0.052), 26), (sub, int(h * 0.024), 10)],
                  accent=True)
        head = work / "card_title.mp4"
        _card_mp4(png, head, float(c["title_sec"]), w, h, fps)
    tail = None
    if float(c.get("end_sec") or 0) > 0.05:
        hint = (c.get("next_hint") or "").strip()
        png = work / "card_end.png"
        rows = [("下集预告" if hint else "本集完", int(h * 0.030), 18)]
        if hint:
            rows.append((hint, int(h * 0.024), 18))
        rows.append((name, int(h * 0.020), 6))
        _card_png(png, w, h, rows)
        tail = work / "card_end.mp4"
        _card_mp4(png, tail, float(c["end_sec"]), w, h, fps)
    return head, tail


# ---------------------------------------------------------------- 5) 自动变速

def auto_speeds(db, eid: int, smin: float, smax: float,
                with_lines: set | None = None) -> dict[int, float]:
    """按镜头时长与动作强度给每镜一个倍速（0.8–1.6 区间内）。

    规则（刻意简单、可解释，且**默认大多数镜不动**）：
    - 打斗/冲击/奔跑 → 提速 1.15–1.35（越短越快，短镜提速才有"顿"的感觉）
    - 长镜（≥4s，多为定格兜底）→ 1.08，只做轻微收紧，避免整集拖沓
    - 短特写（≤2s）→ 0.95，给表情留一口气
    - 其余 → 1.00（不动）
    【踩过的坑】第一版把"特写/近景"一律 0.92，结果 34 镜里 24 镜被放慢，整集反而
    长了 8%——"分镜加速"变成"全片降速"。所以减速必须是有条件的少数派。

    输出写回 EDL 的 clip.speed，所以时间轴、字幕、混音自动跟着变——不会出现
    "渲染按 1.3 跑、字幕按 1.0 排"的错位。
    """
    from sqlalchemy import select as _select
    shots = {s.idx: s for s in db.scalars(_select(Shot).where(Shot.episode_id == eid)).all()}
    with_lines = with_lines or set()
    out: dict[int, float] = {}
    for idx, s in shots.items():
        if idx in with_lines:
            out[idx] = 1.0      # 有台词的镜一律不动速：变速会让配音/字幕跟着挪，得不偿失
            continue
        blob = f"{s.subject_action or ''} {s.shot_size or ''}"
        dur = float(s.duration or 0) or 3.0
        size = s.shot_size or ""
        if any(k in blob for k in _IMPACT):
            sp = 1.15 + max(0.0, min(0.20, (3.0 - dur) * 0.08))
        elif dur >= 4.0:
            sp = 1.08
        elif dur <= 2.0 and any(k in size for k in ("特写", "近景")):
            sp = 0.95
        else:
            sp = 1.0
        out[idx] = round(max(smin, min(smax, sp)), 2)
    return out
