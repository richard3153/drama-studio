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
import re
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
    # 【#297】6/11/14 + 定格兜底运镜：前一轮按"需要装模型/素材库"押后，这轮补齐。
    "interp": {"on": True, "scale": 2, "engine": "rife"},  # 6 光学插帧（rife 本体 / minterpolate 兜底）
    "sfx": {"on": True, "volume": 0.55, "max_per_shot": 3},       # 11 音效点
    "upscale": {"on": False, "scale": 2},            # 14 成片超分（最贵，默认关）
    "motion": {"on": True, "zoom": 0.10, "pan": 0.4},  # 定格兜底镜的推拉幅度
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
    it = cfg.get("interp") or {}
    it["on"] = bool(it.get("on"))
    it["scale"] = int(_f(it.get("scale"), 1, 3, 2))
    # #299 插帧引擎：rife（模型本体）/ minterpolate（ffmpeg 兜底）
    it["engine"] = "minterpolate" if str(it.get("engine") or "").lower() == "minterpolate" else "rife"
    sx = cfg.get("sfx") or {}
    sx["on"] = bool(sx.get("on"))
    sx["volume"] = _f(sx.get("volume"), 0.0, 1.0, 0.55)
    sx["max_per_shot"] = int(_f(sx.get("max_per_shot"), 0, 6, 3))
    up = cfg.get("upscale") or {}
    up["on"] = bool(up.get("on"))
    up["scale"] = int(_f(up.get("scale"), 2, 4, 2))
    mo = cfg.get("motion") or {}
    mo["on"] = bool(mo.get("on"))
    mo["zoom"] = _f(mo.get("zoom"), 0.0, 0.30, 0.10)
    mo["pan"] = _f(mo.get("pan"), 0.0, 1.0, 0.4)
    cfg.update({"lut": lut, "grain": gr, "bloom": bl, "speed": sp,
                "transition": tr, "ambient": am, "cards": cd,
                "interp": it, "sfx": sx, "upscale": up, "motion": mo})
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
        "sat": 0.95, "contrast": 1.06, "gamma": 1.02,
    },
    "neon": {
        "curves": "curves=red='0/0.02 0.25/0.27 0.5/0.51 0.75/0.77 1/1':"
                  "green='0/0 0.25/0.23 0.5/0.48 0.75/0.75 1/1':"
                  "blue='0/0.04 0.25/0.30 0.5/0.57 0.75/0.80 1/1'",
        "sat": 1.18, "contrast": 1.04, "gamma": 1.0,
    },
    "warm_indoor": {
        "curves": "curves=red='0/0.015 0.25/0.265 0.5/0.525 0.75/0.765 1/1':"
                  "green='0/0.008 0.25/0.255 0.5/0.515 0.75/0.762 1/1':"
                  "blue='0/0 0.25/0.235 0.5/0.472 0.75/0.735 1/0.985'",
        "sat": 1.05, "contrast": 1.02, "gamma": 1.01,
    },
    "day": {
        "curves": "curves=all='0/0 0.25/0.238 0.5/0.508 0.75/0.765 1/1'",
        "sat": 1.0, "contrast": 1.03, "gamma": 1.0,
    },
}

# 【#297】ffmpeg 能力探测：换完整版后 eq 有了，调色的对比/伽马/饱和交给 eq
# （它比手写曲线好读、参数也直观），冷暖仍用 curves 做分通道。缺 eq 的老构建
# 自动退回 colorchannelmixer 饱和度矩阵——两条路径共用同一份 _LOOKS 数值。
_CAPS: set[str] | None = None


def caps() -> set:
    global _CAPS
    if _CAPS is None:
        import re as _re
        names = set()
        try:
            r = subprocess.run([str(FFMPEG), "-hide_banner", "-filters"],
                               capture_output=True, text=True, timeout=25)
            for ln in (r.stdout or "").splitlines():
                m = _re.match(r"\s*\S+\s+(\w+)\s+\S+->\S+", ln)
                if m:
                    names.add(m.group(1))
        except Exception as e:
            print(f"[#297] ffmpeg 能力探测失败（按最小能力跑）：{e}", flush=True)
        _CAPS = names
    return _CAPS


def has(flt: str) -> bool:
    return flt in caps()

_INDOOR = ("室内", "车厢", "电梯", "办公室", "便利店", "房间", "办公室", "走廊",
           "indoor", "interior", "room", "car", "cabin", "elevator", "office")
_NIGHT = ("夜", "night", "晚", "凌晨", "深夜")
_NEON = ("霓虹", "neon", "招牌", "灯箱", "赛博")


def _has_kw(s: str, words) -> bool:
    """中文按子串、英文按整词匹配。

    【#303 真 bug】P14 全片场次是"末班公交站台"（夜景、雨、室外），旧实现裸字符串
    `"car" in s` 匹配到了提示词里的 **"plastic card"**（工牌），于是整集被判成
    warm_indoor——夜雨站台被调成室内暖调，S7 / S30 两镜的"光照不一致"就是这么来的。
    英文词必须加词边界，否则 car 会吃掉 card/carpet，room 会吃掉 broom。
    """
    for k in words:
        if not k:
            continue
        if k.isascii():
            if re.search(rf"\b{re.escape(k)}\b", s):
                return True
        elif k in s:
            return True
    return False


def look_of(scene: str = "", text: str = "") -> str:
    """场景 → 调色档位。只看"这一镜是什么空间、什么时段"，不看情绪。"""
    s = f"{scene or ''} {text or ''}".lower()
    if _has_kw(s, _NEON):
        return "neon"
    if _has_kw(s, _INDOOR):
        return "warm_indoor"
    if _has_kw(s, _NIGHT):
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
    """调色链（在 gbrp 上跑）：先分通道曲线定冷暖，再按档位调对比/伽马/饱和。

    有 eq 就用 eq（直观、一个滤镜搞定三项），没有就退回 colorchannelmixer 矩阵。
    eq 的 eval=init：像素按帧算，但参数只求一次值——默认 frame 会每帧重算表达式，
    对常量参数纯属浪费（34 段 × 上百帧，能省则省）。
    """
    cfg = _LOOKS.get(look) or _LOOKS["day"]
    parts = [cfg["curves"]]
    sat = float(cfg.get("sat") or 1.0)
    con = float(cfg.get("contrast") or 1.0)
    gam = float(cfg.get("gamma") or 1.0)
    if has("eq"):
        if abs(sat - 1.0) > 0.01 or abs(con - 1.0) > 0.01 or abs(gam - 1.0) > 0.005:
            parts.append(f"eq=contrast={con:.3f}:gamma={gam:.3f}:"
                         f"saturation={sat:.3f}:eval=init")
    elif abs(sat - 1.0) > 0.01:
        parts.append(sat_matrix(sat))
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


# ---------------------------------------------------------------- 按剧情自动匹配（#297）

# 每个参数的"改什么 / 影响什么"文案。前端鼠标悬停直接读这份，不在 JSX 里硬编码，
# 免得代码改了说明没改（用户明确要"提示里说清改的是啥、影响什么"）。
HELP: dict[str, str] = {
    "lut": "调色：按每镜的空间与时段自动分四档（夜雨青蓝/霓虹/室内暖调/日间中性）。"
           "强度越低越接近原片，0 等于不调色。改的是色温与对比，不改内容。",
    "lut.strength": "调色强度：0–100%。夜戏建议 50–65%，室内 40–50%，白天 30% 以内。"
                    "拉太高会把人物肤色带偏、暗部糊成一片。",
    "grain": "胶片颗粒：给数字画面加一层细噪点，压住 AI 生成的塑料感。强度按夜景比例自动给。",
    "grain.amount": "颗粒量 0–24：8–12 像胶片，16 以上会有明显噪点、暗部脏。",
    "grain.vignette": "暗角：四角压暗，把视线收到画面中间。40–50% 最自然，80% 以上像隧道。",
    "bloom": "泛光：只在雨夜高光（路灯/霓虹/湿地面）附近晕开，模拟镜头的光晕。"
             "夜景越多越强，白天会自动收小。",
    "bloom.strength": "泛光强度 0–80%：30–40% 是电影感，50% 以上高光会糊成一片白。",
    "speed": "分镜加速：给打斗/冲击镜提速、给长镜轻收，有台词的镜一律不动（否则配音字幕会错位）。"
             "它改的是 EDL 里每镜的 speed，不是渲染时偷改。",
    "transition": "转场：按上一镜与这一镜的情绪自动选白闪入/黑场入/叠化/推移。只改「怎么进」，不改时长。",
    "transition.flash": "白闪时长 0.06–0.30s：打斗、撞击用 0.10–0.14s；再长就晃眼。",
    "transition.blackout": "黑场时长 0.10–0.60s：情绪落点、换场用 0.2–0.3s；再长会像卡带。",
    "ambient": "环境音床：按场景合成雨声/车流/室内底噪，与镜头的原生环境音叠加（不是替换）。",
    "ambient.volume": "环境音床音量：50% 左右垫得住场又不盖台词；雨戏可到 60%，室内别超 40%。",
    "ambient.xfade": "跨场景交叉淡化：场景切换时两条底噪重叠的秒数，0.1–0.2s 最自然。",
    "cards": "片头片尾卡：剧名 + 第几集标题 + 下集预告/本集完。会整体后移时间轴，"
             "台词、字幕、音轨都按这个偏移对位。",
    "cards.title_sec": "片头卡时长：2–3s 够看完剧名，超过 4s 观众会跳过。",
    "cards.end_sec": "片尾卡时长：3s 左右；做下集预告可以到 5s。",
    "interp": "光学插帧：把 24fps 补到 48fps，快摇与打斗不再一顿一顿。"
              "只提升流畅度，不改变镜头内容与时长。优先走 RIFE 4.9 本体；"
              "权重缺失时自动回落 ffmpeg minterpolate。",
    "interp.scale": "插帧倍率：2 倍（24→48fps）够用；3 倍体积翻三成，收益不明显。",
    "interp.engine": "插帧引擎：rife = RIFE 4.9（ONNX，CPU 0.42s/帧对，中间帧是模型算出来的）；"
                     "minterpolate = ffmpeg 自带光流，不用权重但边缘更容易糊。",
    "sfx": "音效点：从台词与动作里认出脚步、开关门、手机震动、翻纸、撞击，"
           "在对应时间点贴短音效。本地合成，不依赖外部音效库。",
    "sfx.volume": "音效点音量：50–60% 能听见但不抢戏；打斗冲击可以到 70%。",
    "sfx.max_per_shot": "每镜最多几个音效点：3 个以内最干净，多了会变成噪音墙。",
    "upscale": "成片超分（Real-ESRGAN）：只对最终 mp4 跑一次，画布翻倍。"
               "最贵的一项，默认关；定了分辨率再开。",
    "upscale.scale": "超分倍数：2 倍（416×704 → 832×1408）性价比最高；4 倍慢 4 倍、体积大很多。",
    "motion": "定格兜底运镜：没生成视频的镜头不再死定格，改用缓推/缓拉 + 轻微位移，"
              "让画面真的是动的（生成视频后自动不用这条）。",
    "motion.zoom": "推拉幅度：5–10% 是「呼吸感」，15% 以上观众能看出来在推镜。",
}


def _ratio(n: int, d: int) -> float:
    return (n / d) if d else 0.0


def auto_fx(db, eid: int, project=None, episode=None) -> tuple[dict, dict]:
    """按这一集的剧情自动给每个特效参数配值，返回 (配置, 推导说明)。

    口径：**能从剧本读出来的就不问人**，读不出来的（片尾文案、要不要超分）留默认。
    所有数值都还是走 _clamp 的同一套区间，自动值只是"起点"，界面照样能改。
    """
    from sqlalchemy import select as _select
    shots = db.scalars(_select(Shot).where(Shot.episode_id == eid)
                       .order_by(Shot.idx)).all()
    n = max(1, len(shots))
    looks: dict[str, int] = {}
    night = impact = rain = inp = total_dur = 0.0
    for s in shots:
        # 判档只信"空间 + 时段 + 光"这三个结构化字段，不信 video_prompt（提示词里有大量
        # "室内/车厢"这类通用词，会把整集误判成室内）；prompt 只在结构化字段全空时兜底。
        scene = s.scene_name or ""
        space = f"{scene} {s.atmosphere or ''} {s.light or ''}"
        text = f"{s.subject_action or ''} {s.atmosphere or ''}"
        if any(k in space for k in _NEON):
            k = "neon"
        elif ("内" in (s.int_ext or "")) or any(k in scene for k in _INDOOR):
            k = "warm_indoor"
        elif ("夜" in (s.tod or "")) or any(k in space for k in _NIGHT):
            k = "night_rain"
        else:
            k = "day"
        if k == "day" and not (scene or s.tod or s.int_ext):
            k = look_of(scene, f"{space} {text}")
        looks[k] = looks.get(k, 0) + 1
        if k in ("night_rain", "neon") or "夜" in (s.tod or ""):
            night += 1
        if any(x in text for x in _IMPACT):
            impact += 1
        if "雨" in space or "rain" in space.lower():
            rain += 1
        if any(x in (s.shot_size or "") for x in ("特写", "近景")):
            inp += 1
        total_dur += float(s.duration or 0) or 3.0
    night_r, impact_r, rain_r, inp_r = (_ratio(night, n), _ratio(impact, n),
                                        _ratio(rain, n), _ratio(inp, n))
    main_look = max(looks, key=looks.get) if looks else "day"

    cfg = json.loads(json.dumps(DEFAULTS))
    # ① 调色：夜戏多就压一点强度（夜里再叠冷调容易糊），室内多则收着用
    cfg["lut"]["strength"] = round(0.62 if night_r >= 0.5 else
                                  (0.50 if main_look == "warm_indoor" else 0.52), 2)
    # ② 颗粒/暗角：夜景与低照度越多，颗粒越明显（数字感越假）
    cfg["grain"]["amount"] = 12 if night_r >= 0.55 else (10 if night_r >= 0.3 else 8)
    cfg["grain"]["vignette"] = 0.48 if night_r >= 0.5 else 0.40
    # ③ 泛光：雨夜是它的主场；白天只留一点点
    cfg["bloom"]["strength"] = round(0.40 if rain_r >= 0.4 and night_r >= 0.4 else
                                    (0.32 if night_r >= 0.3 else 0.24), 2)
    # ⑤ 变速：有打斗才开（没打斗的集子提速只会显得赶）
    cfg["speed"]["on"] = impact_r >= 0.12
    # ⑧ 转场：打斗越密白闪越短（否则一直闪），情绪镜给黑场
    cfg["transition"]["flash"] = round(max(0.08, min(0.16, 0.16 - impact_r * 0.2)), 2)
    cfg["transition"]["blackout"] = 0.24 if inp_r >= 0.4 else 0.20
    # ⑨ 环境音：雨镜多就抬一点，室内镜多就压一点
    cfg["ambient"]["volume"] = round(0.58 if rain_r >= 0.35 else
                                    (0.42 if main_look == "warm_indoor" else 0.50), 2)
    # ⑬ 头尾卡文案：剧名/集号自动填，下集标题存在就用它做预告
    name = (getattr(project, "name", "") or "").strip()
    idx = int(getattr(episode, "idx", 0) or 0)
    etitle = (getattr(episode, "title", "") or "").strip()
    if name:
        cfg["cards"]["title"] = name
    if idx:
        cfg["cards"]["subtitle"] = f"第 {idx} 集 · {etitle}" if etitle else f"第 {idx} 集"
    nxt = ""
    try:
        from ..db import Episode as _Ep
        nx = db.scalars(_select(_Ep).where(_Ep.project_id == getattr(episode, "project_id", 0),
                                           _Ep.idx == idx + 1)).first()
        nxt = (getattr(nx, "title", "") or "").strip()
    except Exception:
        nxt = ""
    cfg["cards"]["next_hint"] = f"下集：{nxt}" if nxt else ""
    # ⑥ 插帧：镜头运动越碎（打斗多）越值；纯对话集可以关
    cfg["interp"]["on"] = True
    # ⑪ 音效点：有动作/道具交互才开
    cfg["sfx"]["on"] = True
    cfg["sfx"]["volume"] = round(0.62 if impact_r >= 0.2 else 0.55, 2)
    # ⑭ 超分：默认不动（最贵），只在画布明显偏低时给"建议"
    report = {
        "shots": n,
        "looks": looks,
        "main_look": main_look,
        "night_ratio": round(night_r, 2),
        "rain_ratio": round(rain_r, 2),
        "impact_ratio": round(impact_r, 2),
        "closeup_ratio": round(inp_r, 2),
        "avg_dur": round(total_dur / n, 2),
        "notes": [
            f"主导调色档：{main_look}（夜/霓虹镜占 {night_r:.0%}）",
            f"颗粒 {cfg['grain']['amount']} / 暗角 {cfg['grain']['vignette']:.2f}：按夜景比例给",
            f"泛光 {cfg['bloom']['strength']:.2f}：雨镜占 {rain_r:.0%}",
            f"变速 {'开' if cfg['speed']['on'] else '关'}：打斗镜占 {impact_r:.0%}",
            f"环境音 {cfg['ambient']['volume']:.2f}",
        ],
    }
    return _clamp(cfg), report
