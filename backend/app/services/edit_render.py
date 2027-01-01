"""成片渲染器：EDL → 两遍 ffmpeg（#264 第 0 轮）；#296 起带特效层。

为什么从「一次性 concat filter」改成两遍：
1. 现在 export_final 里所有补丁（混合分辨率就整条重编码、转场插入段要防死循环、坏段
   要预先体检）本质上都是在补偿「一步到位」的脆弱性。两遍之后第一遍就把每段统一成
   同参数，第二遍只剩拼接，出错面小得多。
2. 变速必须逐段做（setpts/atempo），混在一条长 filtergraph 里一旦时间基不一致就整体崩。
3. 进度可报：第一遍按段报，第二遍按拼接/混音/烧字幕报。

编码器现实：本机 ffmpeg 没有 libx264，只能 h264_nvenc（与 export_final 一致）。

【#296 特效层】七项都在第一遍（conform）里落：
- 调色 / 颗粒 / 暗角 / 泛光 → 每段自己的滤镜链（所以"夜雨青蓝"和"室内暖调"能在
  同一部片里共存，而不是一刀切全片）。
- 硬切镜的"白闪入 / 黑场入"→ 段首 fade，不改时长。
- 叠化类转场 → 只换 xfade 的 transition 名，时长仍由剪辑工程决定。
- 环境音床 / 片头片尾卡 → 独立产物，卡片会整体后移时间轴，偏移量显式传给混音与字幕。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from sqlalchemy import select

from ..db import Episode, Project, Shot, TaskRecord
from ..scheduler.queue import update_progress
from . import edit_edl, edit_fx
from . import voice_service as vs

FFMPEG, FFPROBE = vs.FFMPEG, vs.FFPROBE
NVENC = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", "-pix_fmt", "yuv420p"]


def _run(args: list, hint: str):
    return vs._run_ff([str(FFMPEG), "-y"] + args, hint)


def _dur(p) -> float:
    return vs._ffprobe_duration(Path(p))


def _probe(p) -> dict:
    return vs._video_probe(Path(p))


# ---------------------------------------------------------------- 画幅基准

def _base_params(doc: dict, pid: int, db=None) -> tuple[int, int, float]:
    """成片画幅/帧率基准：取面积最大的**视频**源（#204h 教训：别拿第一段当基准，
    否则一条 448×768 的短镜排在第一就把整片压到 448 宽）。全静图时按项目画幅兜底。"""
    probes = []
    for c in doc.get("clips") or []:
        if c.get("kind") == "video" and Path(c.get("src") or "").is_file():
            p = vs._video_probe(Path(c["src"]))
            if p["w"] and p["h"]:
                probes.append(p)
    if not probes:
        # 整集只有静图：按项目画幅（缺省 9:16）兜底
        try:
            proj = db.get(Project, pid) if db is not None else None
        except Exception:
            proj = None
        asp = (getattr(proj, "aspect_ratio", "") or getattr(proj, "aspect", "") or "9:16") if proj else "9:16"
        long_side = int(getattr(proj, "h3_long_side", 0) or 0) or 960 if proj else 960
        try:
            aw, ah = [int(x) for x in asp.replace("：", ":").split(":")]
            w = int(round(long_side * aw / max(aw, ah) / 2)) * 2
            h = int(round(long_side * ah / max(aw, ah) / 2)) * 2
        except Exception:
            w, h = 544, 960
        return w, h, 24.0
    base = max(probes, key=lambda p: p["w"] * p["h"])
    fps = base["fps"] or 24.0
    return base["w"], base["h"], fps


# ---------------------------------------------------------------- 特效滤镜链

def _segment_filters(w: int, h: int, fps: float, speed: float, key: str,
                     cfg: dict, look: str, enter: str, *,
                     still_motion: str = "", interp: str = "",
                     pre_dense: bool = False,
                     kf_zoom: str = "", kf_op: str = "") -> tuple[list[str], str]:
    """构造一段（video/still 通用）的 filter_complex，输出标签 [key_out]。

    `still_motion`：静图段的前置运镜（zoompan），非空时不再走"缩放+裁切"那条。
    `interp`：慢放镜的插帧（minterpolate），必须排在 setpts **之前**，否则是在
    重复帧之间插帧（插出来的仍是重复帧）。
    `pre_dense`：【#299】素材本身已经是高帧率（RIFE 预插过的 2× 帧数文件），
    这里只需跳过"先降到成片 fps"那一步，插帧已在外部做完。
    """
    lut = cfg.get("lut") or {}
    bloom = cfg.get("bloom") or {}
    gr = cfg.get("grain") or {}
    # 【#396】镜头内关键帧：有 kf 缩放/位移时，取景窗由 kf 决定（zoompan），
    # 静图段的自动缓推要让位——两个 zoompan 叠在一起会互相覆盖取景。
    if kf_zoom:
        head = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,"
                f"crop={w}:{h},setsar=1,{kf_zoom}")
    elif still_motion:
        head = f"[0:v]{still_motion},setsar=1"
    else:
        head = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},"
                f"setsar=1")
    if interp:
        head += f",{interp}"
    # 插帧时**不能在插帧后立刻降回 24fps**（等于把刚补的中间帧丢掉一半）；
    # 顺序是 插帧到 fps/speed → setpts 拉长 → 末尾 fps 归一，见下方 setpts 一行。
    if not (interp or pre_dense):
        head += f",fps={fps}"
    if enter:
        head += f",{enter}"
    head += f",setpts=(PTS-STARTPTS)/{speed:.4f},fps={fps}"
    parts = [f"{head},format=yuv420p[{key}_b]"]

    cur = f"[{key}_b]"
    stage = 0
    # 【#396】不透明度关键帧：亮度系数（单轨上等价于对黑场的不透明度），
    # 放在调色之前——先按导演意图压暗，再上风格色，否则 LUT 会把压暗过程又拉回来。
    if kf_op:
        parts.append(f"{cur}{kf_op},format=yuv420p[{key}_kf]")
        cur = f"[{key}_kf]"
        stage += 1
    # 【#364 零色偏 ③】段间接力 LUT：按上一段末帧算出的逐通道增益/偏置。
    # 放在调色档位**之前**——它修的是"这段素材本身偏色"，先校素材再上风格色，
    # 顺序反过来会把风格色的偏置也一起当素材偏差抹掉。
    _cl = str(cfg.get("color_lut") or "")
    if _cl:
        parts.append(f"{cur}{_cl},format=yuv420p[{key}_cm]")
        cur = f"[{key}_cm]"
        stage += 1
    if bool(lut.get("on")) and float(lut.get("strength") or 0) > 0.01:
        s = float(lut["strength"])
        parts.append(f"{cur}format=gbrp,split=2[{key}_l0][{key}_l1]")
        parts.append(f"[{key}_l1]{edit_fx.grade_chain(look, s)}[{key}_lg]")
        parts.append(f"[{key}_l0][{key}_lg]blend=all_mode=normal:all_opacity={s:.3f}"
                     f"[{key}_lout]")
        cur = f"[{key}_lout]"
        stage += 1
    if bool(bloom.get("on")) and float(bloom.get("strength") or 0) > 0.01:
        b = float(bloom["strength"])
        sigma, knee = edit_fx.bloom_params(w)
        parts.append(f"{cur}format=gbrp,split=2[{key}_b0][{key}_b1]")
        parts.append(f"[{key}_b1]gblur=sigma={sigma},"
                     f"curves=all='0/0 {knee}/1'[{key}_bg]")
        parts.append(f"[{key}_b0][{key}_bg]blend=all_mode=screen:all_opacity={b:.3f}"
                     f"[{key}_bout]")
        cur = f"[{key}_bout]"
        stage += 1
    tail = edit_fx.grain_chain(float(gr.get("amount") or 0), float(gr.get("vignette") or 0))
    if tail:
        parts.append(f"{cur}{tail},format=yuv420p[{key}_out]")
    elif stage:
        parts.append(f"{cur}format=yuv420p[{key}_out]")
    else:
        parts.append(f"[{key}_b]null[{key}_out]")
    return parts, f"[{key}_out]"


# ---------------------------------------------------------------- 第一遍：逐段 conform

def _conform_video(clip: dict, w: int, h: int, fps: float, out: Path, *,
                   cfg: dict | None = None, look: str = "day",
                   enter: str = "", card: bool = False) -> float:
    """把一段裁到 [in,out) 并变速，输出统一参数中间件。返回成片时长。"""
    speed = float(clip.get("speed") or 1.0)
    cin, cout = float(clip["in"]), float(clip["out"])
    cfg = cfg or {"lut": {"on": False}, "bloom": {"on": False},
                  "grain": {"on": False, "amount": 0, "vignette": 0}}
    key = f"c{clip.get('shot_idx')}"
    dur = max(0.4, (cout - cin) / speed)
    # 【#297】定格兜底镜：不再死定格，给缓推/缓拉/左右移（模式按镜号轮换）。
    from . import edit_motion
    mot = cfg.get("motion") or {}
    still_motion = ""
    # 【#396】镜头内关键帧优先于「定格运镜」的自动缓推
    from . import edit_kf
    kf_zoom, kf_op = edit_kf.chain(clip, w, h, fps)
    if clip.get("kind") == "still" and mot.get("on", True) and not card and not kf_zoom:
        still_motion = edit_motion.still_filter(
            w, h, fps, dur, zoom=float(mot.get("zoom") or 0.10),
            pan=float(mot.get("pan") or 0.4),
            mode=edit_motion.pick_mode(int(clip.get("shot_idx") or 0)))
    # 【#297】慢放镜插帧：i2v 出的短素材按 0.5x 铺满时长的，先插帧再拉长，
    # 否则画面会一顿一顿（一帧重复三遍）。开关在「成片特效层 → 光学插帧」。
    # 【#299】优先 RIFE 本体（真插到 2×/4× 帧数），拿不到权重才回落 minterpolate。
    itp = ""
    src_override = None
    pre_cin, pre_cout = cin, cout
    _icfg = cfg.get("interp") or {}
    if clip.get("kind") == "video" and speed < 0.995 and _icfg.get("on"):
        if edit_motion.rife_available() and (_icfg.get("engine") or "rife") == "rife":
            pre = out.with_name(out.stem + "_rife.mp4")
            if edit_motion.model_interp(Path(clip["src"]), pre, cin, cout, factor=2):
                src_override = pre        # 已经是 2× 帧数、同长
                pre_cin, pre_cout = 0.0, dur
        if src_override is None:
            itp = edit_motion.interp_clause(fps, speed)
    parts, vlabel = _segment_filters(w, h, fps, speed, key, cfg, look, enter,
                                     still_motion=still_motion, interp=itp,
                                     pre_dense=src_override is not None,
                                     kf_zoom=kf_zoom, kf_op=kf_op)
    if clip.get("kind") == "still":
        args = ["-loop", "1", "-framerate", f"{fps:.3f}", "-i", str(clip["src"]),
                "-t", f"{dur:.3f}"]
    elif src_override is not None:
        args = ["-i", str(src_override), "-t", f"{max(0.2, pre_cout - pre_cin):.3f}"]
    else:
        args = ["-ss", f"{cin:.3f}", "-i", str(clip["src"]),
                "-t", f"{max(0.2, cout - cin):.3f}"]
    args += ["-filter_complex", ";".join(parts), "-map", vlabel, *NVENC, "-an", str(out)]
    _run(args, f"conform s{clip.get('shot_idx')}")
    if src_override is not None:
        try:
            Path(src_override).unlink(missing_ok=True)   # RIFE 中间件用完就删
        except Exception:
            pass
    return _dur(out) or dur


def _conform_audio(clip: dict, out: Path) -> Path | None:
    """每段单独导出与画面等长的音轨（原生环境音保留）。没有音轨就补等长静音，
    这样环境音轨的拼接永远和画面对齐，不会因为个别镜头没声而整体前移。"""
    speed = float(clip.get("speed") or 1.0)
    cin, cout = float(clip["in"]), float(clip["out"])
    dur = max(0.4, (cout - cin) / speed)
    src = Path(clip.get("src") or "")
    if clip.get("kind") == "video" and src.is_file() and vs._has_audio(src):
        args = ["-ss", f"{cin:.3f}", "-i", str(src), "-t", f"{max(0.2, cout - cin):.3f}",
                "-vn"]
        # 【#299】i2v 出来的每镜都自带原生音频（H3 fl2va / LTX AV 都解码音频），
        # 但每镜电平差很远（-30dB 到 -8dB 都有），直接拼会一段响一段没声。
        # 逐段做一次 loudnorm 拉到同一目标，再进环境音轨——拼接后不再忽大忽小。
        af = []
        if abs(speed - 1.0) > 0.01:
            af.append(f"atempo={speed:.4f}")
        af.append("loudnorm=I=-21:LRA=11:TP=-2")
        # 【#364 声画合一 ⑤】5 秒原声母带：每镜前 5 秒的原生音轨按母带电平保留（环境声、
        # 脚步、衣料、呼吸都在这一段里），之后才降到 -5dB 让位给 BGM/配音/音效。
        # 不做这条时，混音阶段整条 env 轨与 BGM 拉平，动作声全被音乐盖掉，"声画两张皮"。
        try:
            from . import craft_rules as _craft
            af.append(_craft.native_master_af())
        except Exception:
            pass
        args += ["-af", ",".join(af)]
        args += ["-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", str(out)]
        try:
            _run(args, f"音轨 conform s{clip.get('shot_idx')}")
            if out.is_file() and out.stat().st_size > 512:
                return out
        except Exception as e:
            print(f"[#264] s{clip.get('shot_idx')} 音轨 conform 失败，退化静音：{e}", flush=True)
    _run(["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", f"{dur:.3f}",
          "-c:a", "aac", "-b:a", "128k", str(out)], "静音段")
    return out


# ---------------------------------------------------------------- 第二遍：拼接

def _concat_copy(segs: list[Path], out: Path, work: Path):
    lst = work / "concat_list.txt"
    lst.write_text("".join(f"file '{s.as_posix()}'\n" for s in segs), encoding="utf-8")
    _run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-an", str(out)],
         "拼接（无损 copy）")


def _xfade_chain(items: list[dict], segs: list[Path], fps: float, out: Path):
    """真·交叉淡化：相邻段重叠 xfade 秒。总时长会因为重叠变短，timeline() 已同口径扣减。

    【踩过的坑】xfade 的 duration=0 不是「硬切」，它会**在 offset 处直接结束输出**——
    只给一段设了重叠、其余 0 的时候，整条片会被截成几秒。所以重叠为 0 的衔接必须走
    concat 滤镜，不能用一个 duration=0 的 xfade 凑合。

    【#296】transition 名由特效层给（fade / fadewhite / slideleft），时长不变。
    """
    parts = []
    for i, _ in enumerate(segs):
        parts.append(f"[{i}:v]settb=AVTB,fps={fps},format=yuv420p[p{i}]")
    prev, acc = "[p0]", float(items[0]["dur"])
    for i in range(1, len(segs)):
        d = float(items[i].get("xfade") or 0)
        if d > 0.001:
            off = max(0.0, acc - d)
            trans = str(items[i].get("xfade_type") or "fade")
            parts.append(f"{prev}[p{i}]xfade=transition={trans}:duration={d:.3f}:"
                         f"offset={off:.3f}[x{i}]")
            prev = f"[x{i}]"
            acc = off + float(items[i]["dur"])
        else:
            parts.append(f"{prev}[p{i}]concat=n=2:v=1:a=0[c{i}]")
            prev = f"[c{i}]"
            acc = acc + float(items[i]["dur"])
    args = []
    for s in segs:
        args += ["-i", str(s)]
    args += ["-filter_complex", ";".join(parts), "-map", prev, *NVENC, "-an", str(out)]
    _run(args, "拼接（交叉淡化）")


def _delay_audio(src: Path, out: Path, offset: float) -> Path:
    """整条音轨后移 offset 秒（片头卡长度），前面补静音。"""
    d = int(round(max(0.0, float(offset)) * 1000))
    try:
        _run(["-i", str(src), "-af", f"adelay={d}|{d}", "-c:a", "aac", "-b:a", "160k",
              "-ar", "44100", "-ac", "2", str(out)], "音轨对位片头卡")
        if out.is_file() and out.stat().st_size > 1024:
            return out
    except Exception as e:
        print(f"[#296] 音轨对位片头卡失败，保留原样：{e}", flush=True)
    return src


def _normalize_audio(src: Path, out: Path, target_db: float = -30.0, cap_db: float = 12.0) -> Path:
    """把一条音轨整体拉到目标平均电平（±cap_db 内），避免"某几镜的雨声自带 -15dB"
    把台词埋掉。只做整条线性增益，不压缩动态。"""
    cur = _audio_mean_db(src)
    if cur is None:
        return src
    gain = max(-cap_db, min(cap_db, target_db - cur))
    if abs(gain) < 0.3:
        return src
    try:
        _run(["-i", str(src), "-af", f"volume={gain:.2f}dB", "-c:a", "aac", "-b:a", "160k",
              "-ar", "44100", "-ac", "2", str(out)], "环境音归一")
        print(f"[#296] 环境音归一 {cur:.1f}dB → {target_db:.1f}dB（{gain:+.1f}dB）", flush=True)
        return out if (out.is_file() and out.stat().st_size > 1024) else src
    except Exception as e:
        print(f"[#296] 环境音归一失败，保留原样：{e}", flush=True)
        return src


def _ambient_track(auds: list[Path], out: Path, work: Path, any_sound: bool,
                   expect: float = 0.0) -> Path | None:
    """各段音轨按顺序拼成一条与成片等长的底噪（原生雨声/引擎声）。全静音就不做。

    【踩过的坑】先试 `-c copy` 无损拼接：34 段 AAC（m4a）copy concat 出来只有 ~7s，
    文件看着正常、时长却悄悄截断，后面 amix 又用 `duration=first` 把整条环境音
    连带截断，成片后半段就只剩合成床。所以现在**拼完必须校验时长**，不对就重编码。
    """
    if not any_sound or not auds:
        return None
    lst = work / "ambient_list.txt"
    lst.write_text("".join(f"file '{a.as_posix()}'\n" for a in auds), encoding="utf-8")
    try:
        _run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)],
             "环境音拼接")
        if out.is_file() and out.stat().st_size > 1024:
            got = _dur(out)
            if not expect or abs(got - expect) <= max(1.0, expect * 0.05):
                return out
            print(f"[#296] 环境音 copy 拼接时长异常 {got:.1f}s（期望 ~{expect:.1f}s），改重编码",
                  flush=True)
    except Exception as e:
        print(f"[#264] 环境音 copy 拼接失败，转重编码：{e}", flush=True)
    args = []
    for a in auds:
        args += ["-i", str(a)]
    fc = "".join(f"[{i}:a]" for i in range(len(auds))) + \
         f"concat=n={len(auds)}:v=0:a=1[aout]"
    try:
        _run(args + ["-filter_complex", fc, "-map", "[aout]",
                     "-c:a", "aac", "-b:a", "160k", "-ar", "44100", str(out)], "环境音拼接（重编码）")
        if out.is_file() and out.stat().st_size > 1024:
            return out
    except Exception as e:
        print(f"[#264] 环境音重建失败，跳过：{e}", flush=True)
    return None


def _bed_mixed(native: Path | None, bed: Path | None, out: Path,
               total_dur: float) -> Path | None:
    """原生环境音 + 合成底噪 → 一条。合成床只在场景没有原生声时补位，
    但两者同时存在时也不是二选一：原生给"实景感"，床给"连续的空间"，
    用 amix 叠起来（床已经被生成时压过音量，不会再盖台词）。"""
    if not bed:
        return native
    if not native:
        return bed
    try:
        # 两条都先 apad 到成片长度再 atrim：`duration=first` 会用第一条（原生环境音，
        # 往往只有前十几秒有声）把整条截掉，成片后半段就没有环境音了。
        _run(["-i", str(native), "-i", str(bed),
              "-filter_complex",
              f"[0:a]aresample=44100,aformat=channel_layouts=stereo,apad,"
              f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[a0];"
              f"[1:a]aresample=44100,aformat=channel_layouts=stereo,apad,"
              f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[a1];"
              f"[a0][a1]amix=inputs=2:duration=longest:normalize=0[aout]",
              "-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", str(out)],
             "环境音 + 合成床")
        if out.is_file() and out.stat().st_size > 1024:
            return out
    except Exception as e:
        print(f"[#296] 环境音与合成床叠加失败，只用原生：{e}", flush=True)
    return native


def _mix_extra(base: Path | None, extra: Path | None, out: Path,
               total_dur: float) -> Path | None:
    """在现有音轨上再叠一条（音效点用）。逻辑与 _bed_mixed 同口径：都先 apad 再混，
    不然短的那条会把整条截断。"""
    if not extra:
        return base
    if not base:
        return extra
    try:
        _run(["-i", str(base), "-i", str(extra),
              "-filter_complex",
              f"[0:a]aresample=44100,aformat=channel_layouts=stereo,apad,"
              f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[a0];"
              f"[1:a]aresample=44100,aformat=channel_layouts=stereo,apad,"
              f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[a1];"
              f"[a0][a1]amix=inputs=2:duration=longest:normalize=0[aout]",
              "-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", str(out)],
             "音效点叠加")
        if out.is_file() and out.stat().st_size > 1024:
            return out
    except Exception as e:
        print(f"[#297] 音效点叠加失败，保留原音轨：{e}", flush=True)
    return base


# ---------------------------------------------------------------- 音频与字幕

_GAIN_CACHE: dict = {}


def _voice_gain(mp3: Path, target_rms_db: float = -19.0, ceil_peak_db: float = -1.5) -> float:
    """这句配音该加多少 dB，才能不被环境音盖住（#269）。

    只统计「说话帧」的能量（20ms 一帧、跳过前后静音），否则带长静音的文件会被算成
    很轻、补偿过度。上限 ±12dB、并且不越过 -1.5dBFS 峰值，避免削波。
    """
    try:
        key = (str(mp3), mp3.stat().st_mtime)
    except OSError:
        return 0.0
    if key in _GAIN_CACHE:
        return _GAIN_CACHE[key]
    import numpy as np
    r = subprocess.run([str(FFMPEG), "-v", "error", "-i", str(mp3), "-ac", "1",
                        "-ar", "16000", "-f", "s16le", "-"], capture_output=True)
    y = np.frombuffer(r.stdout, dtype="<i2").astype("f4") / 32768.0
    g = 0.0
    if y.size > 3200:
        fr = y[: y.size // 320 * 320].reshape(-1, 320)
        e = np.sqrt((fr ** 2).mean(1))
        speech = fr[e > max(float(e.max()) * 0.15, 1e-4)]
        if speech.size > 320:
            rms = float(np.sqrt((speech ** 2).mean()))
            peak = float(np.abs(speech).max())
            g = target_rms_db - 20 * np.log10(max(rms, 1e-9))
            g = min(g, ceil_peak_db - 20 * np.log10(max(peak, 1e-9)))
            g = max(-12.0, min(12.0, g))
    _GAIN_CACHE[key] = round(float(g), 2)
    return _GAIN_CACHE[key]


def line_plan(items: list[dict], vo_dir: Path, tempo_max: float = 1.35,
              offset: float = 0.0) -> list[dict]:
    """每句台词在成片里的落点、语速修正与增益（#269）。

    和渲染器、分轨导出共用这一份，避免「成片听到的」和「导出的分轨」两套口径。
    - 落点：第一句 0.15s 起播、行间 0.35s 呼吸、越镜尾贴镜尾（原口径）
    - 语速：句子比镜内可用时间还长时，先 atempo 加速塞进去（最多 1.35×，
      再快就听得出变调了）；还不够才截断，并在 truncated 里标出来
    - 增益：按说话帧 RMS 归一到 -19dBFS（峰值不超过 -1.5dBFS）
    - offset：片头卡带来的整体后移（#296）
    """
    out = []
    for s in items:
        cursor = float(s["start"]) + offset
        shot_end = float(s["end"]) + offset
        cur_line = cursor + 0.15
        for ln in (s.get("lines") or []):
            mp3 = vo_dir / (ln.get("vo") or "")
            if not ln.get("vo") or not mp3.is_file():
                raise RuntimeError(f"缺少配音文件 {mp3.name}（先在配音页生成台词配音）")
            adur = _dur(mp3) or 2.0
            start = min(cur_line, max(cursor, shot_end - adur))
            avail = max(shot_end - start, 0.5)
            tempo = 1.0
            if adur > avail + 0.05:
                tempo = min(tempo_max, adur / max(avail - 0.05, 0.2))
            dur_eff = adur / tempo
            start = min(start, max(cursor, shot_end - dur_eff))
            play = min(dur_eff, max(shot_end - start, 0.3))
            out.append({"path": mp3, "start": round(start, 3), "adur": round(adur, 3),
                        "tempo": round(tempo, 3), "play": round(play, 3),
                        "gain_db": _voice_gain(mp3), "text": ln.get("text") or "",
                        "who": ln.get("who") or "",
                        "truncated": dur_eff > play + 0.02})
            cur_line = start + play + 0.35
    return out


SR = 44100


def _decode_stereo(path: Path, tempo: float = 1.0, gain_db: float = 0.0) -> "object":
    """把一句配音解码成 44.1k / 双声道 / float32 数组（语速与增益在这一步做完）。

    这里刻意不用 adelay+amix 拼：此版 ffmpeg（N-126386）在
    `adelay` + `amix` 组合上会**偶发死锁**——同一条命令有时 0.2s 跑完、
    有时永远不返回（`-nostdin` 也不管用）。单条 atempo 链本身是稳的，
    所以只让 ffmpeg 处理单文件，落点由 numpy 按样本数摆。
    """
    import numpy as np
    af = []
    if abs(gain_db) > 0.01:
        af.append(f"volume={gain_db}dB")
    if tempo > 1.001:
        af.append(f"atempo={min(max(tempo, 0.5), 4.0):.4f}")
    cmd = [str(FFMPEG), "-v", "error", "-i", str(path)]
    if af:
        cmd += ["-filter:a", ",".join(af)]
    cmd += ["-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True)
    y = np.frombuffer(r.stdout, dtype="<f4").astype("f4")
    if y.size < 2:
        return np.zeros((0, 2), dtype="f4")
    return y[: y.size // 2 * 2].reshape(-1, 2)


VOICE_BOOST_DB = 2.0     # 台词整轨整体提 2dB（#271）
VOICE_CEIL = 0.891       # 天花板 -1.0 dBFS（16bit 落盘还有余量，不削顶）
VOICE_KNEE = 0.708       # 软限幅拐点 -3.0 dBFS，以下逐样本线性、不动动态


def _soft_limit(bank, boost_db: float = VOICE_BOOST_DB,
                ceil: float = VOICE_CEIL, knee: float = VOICE_KNEE):
    """台词整轨提音量 + 软限幅（#271）。

    「谁动我的票？」这类短句 + 底噪最响的镜，归一化后只领先环境音 5.5dB（判据 6dB）。
    直接整轨 +2dB 会把已经接近 -1.5dBFS 的峰值顶出去，所以在拐点以上用 tanh 做软膝：
    只吃掉峰值那几个 dB，RMS 基本不动——台词抬高、又不会削出方波。
    """
    import numpy as np
    if not getattr(bank, "size", 0):
        return bank
    x = np.abs(bank) * (10.0 ** (boost_db / 20.0))
    out = x.copy()
    hi = x > knee
    if bool(hi.any()):
        span = max(float(ceil) - float(knee), 1e-6)
        out[hi] = knee + span * np.tanh((x[hi] - knee) / span)
    np.clip(out, 0.0, float(ceil), out=out)
    return (np.sign(bank) * out).astype("f4")


def voice_bank(plan: list[dict], total_dur: float) -> "object":
    """按 line_plan 把台词铺成一条**样本级精确**的整轨（float32, N×2）。

    铺完再过一遍 `_soft_limit`：整轨 +2dB 并软限幅到 -1.0dBFS（#271）。
    渲染器与分轨导出都吃这条 bank，所以两边听到的电平永远一致。
    """
    import numpy as np
    bank = np.zeros((max(int(round(total_dur * SR)), 0), 2), dtype="f4")
    for ln in plan:
        y = _decode_stereo(ln["path"], float(ln["tempo"]), float(ln["gain_db"]))
        if not y.size:
            continue
        y = y[: int(round(float(ln["play"]) * SR))]
        st = int(round(float(ln["start"]) * SR))
        end = min(bank.shape[0], st + y.shape[0])
        if end > st > -1:
            bank[st:end] += y[: end - st]
    return _soft_limit(bank)


def write_wav(path: Path, bank) -> Path:
    """float32 整轨落成 16bit PCM WAV（标准库 wave，不经过 ffmpeg）。"""
    import wave
    import numpy as np
    pcm = (np.clip(bank, -1.0, 1.0) * 32767.0).round().astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return path


def srt_rows_for(plan: list[dict], sub_w: int, sub_h: int) -> list[tuple]:
    """台词 → 字幕行（长句按屏幕宽度折行，时间按字数分摊）。"""
    rows = []
    for ln in plan:
        start, play, text = float(ln["start"]), float(ln["play"]), ln["text"]
        chunks = vs._split_subtitle_line(text, sub_w, sub_h)
        if len(chunks) == 1:
            rows.append((start, start + play, text))
            continue
        weights = [sum(vs._char_units(ch) for ch in c) for c in chunks]
        tw = sum(weights) or 1
        cur = start
        for k, ch in enumerate(chunks):
            end_k = start + play if k == len(chunks) - 1 else cur + play * weights[k] / tw
            rows.append((cur, end_k, ch))
            cur = end_k
    return rows


def _plan_and_mix(items: list[dict], vo_dir: Path, pid: int, eid: int,
                  novoice: Path, ambient: Path | None, total_dur: float,
                  sub_w: int, sub_h: int, out: Path, offset: float = 0.0) -> tuple[Path, list[tuple], int]:
    """台词铺成一条整轨 → BGM 铺底 + 闪避 → 环境音 → 贴片音 → amix。
    与 export_final 同一套口径（0.15s 起播、行间 0.35s 呼吸、越镜尾贴镜尾）。
    offset = 片头卡长度（#296），所有落点整体后移。"""
    filters, inputs = [], []
    fx_labels: list[str] = []
    plan = line_plan(items, vo_dir, offset=offset)
    srt_rows = srt_rows_for(plan, sub_w, sub_h)
    duck_iv: list[tuple] = [(float(l["start"]), float(l["start"]) + float(l["play"])) for l in plan]
    n = len(plan)
    voice_label = None
    vwav = None
    if n:
        vwav = out.with_name(f"_voice_ep{eid}.wav")
        write_wav(vwav, voice_bank(plan, total_dur))
        inputs.append({"path": vwav})
        filters.append(f"[1:a]apad,atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[voiceraw]")
        voice_label = "[voiceraw]"

    try:
        from ..audio_mix import load as _load_mix
        from .. import sfx_library as _sfx
        mixcfg = _load_mix(pid, eid)
    except Exception as e:
        print(f"[#264] 分轨配置读取失败（{e}），本集只混台词", flush=True)
        mixcfg, _sfx = {"bgm": {}, "shots": {}}, None

    duck = (mixcfg.get("duck") or {}) if isinstance(mixcfg, dict) else {}
    try:
        duck_amt = max(0.0, min(float(12.0 if duck.get("amount_db") is None else duck.get("amount_db")), 30.0))
    except (TypeError, ValueError):
        duck_amt = 12.0
    duck_on = bool(duck.get("enabled")) and n > 0 and bool(duck_iv)
    note = ""

    bgm_on = False
    bgm = (mixcfg.get("bgm") or {}) if isinstance(mixcfg, dict) else {}
    bgm_path = _sfx.resolve(bgm.get("ref")) if (_sfx and bgm.get("ref")) else None
    if bgm_path:
        idx = len(inputs) + 1
        inputs.append({"path": bgm_path, "loop": True})
        vol = float(bgm.get("volume") or 0.22)
        fi = max(min(float(bgm.get("fade_in") or 0.8), total_dur), 0.0)
        fo = max(min(float(bgm.get("fade_out") or 2.0), total_dur), 0.0)
        vol_arg = f"{vol}"
        if duck_on:
            vol_arg = f"{vs._duck_gain_expr(vol, duck_amt, duck_iv)}:eval=frame"
            note = f" + BGM（闪避 -{duck_amt:.0f}dB）"
        else:
            note = " + BGM"
        filters.append(
            f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume={vol_arg},"
            f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d={fi},afade=t=out:st={max(total_dur - fo, 0):.3f}:d={fo}[bgmraw]")
        bgm_on = True

    amb_label = None
    amb_cfg = (mixcfg.get("ambient") or {}) if isinstance(mixcfg, dict) else {}
    if ambient and bool(amb_cfg.get("enabled", True)):
        idx = len(inputs) + 1
        inputs.append({"path": ambient})
        vol = float(amb_cfg.get("volume") or 0.55)
        try:
            # #269 调过默认值：原 0.6/-6dB 实测台词只领先 3dB，观众听成"糊在一起"。
            # 现取 0.55/-8dB —— 台词窗内仍领先约 6dB，同时保住雨声/车厢底噪的空间感。
            amb_duck = float(8.0 if amb_cfg.get("duck_db") is None else amb_cfg.get("duck_db"))
        except (TypeError, ValueError):
            amb_duck = 6.0
        amb_duck = max(0.0, min(amb_duck, 24.0))
        vol_arg = f"{vol}"
        if n > 0 and duck_iv and amb_duck > 0:
            vol_arg = f"{vs._duck_gain_expr(vol, amb_duck, duck_iv)}:eval=frame"
            note += f" + 环境音（台词 -{amb_duck:.0f}dB）"
        else:
            note += " + 环境音"
        filters.append(
            f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume={vol_arg},"
            f"apad,atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[ambraw]")
        amb_label = "[ambraw]"

    if _sfx:
        for k, s in enumerate(items):
            item = (mixcfg.get("shots") or {}).get(str(s.get("shot_idx"))) or {}
            p = _sfx.resolve(item.get("ref")) if item.get("ref") else None
            if not p:
                continue
            idx = len(inputs) + 1
            inputs.append({"path": p})
            vol = float(item.get("volume") or 0.6)
            off = max(float(item.get("offset") or 0), 0.0)
            st = float(s["start"]) + off + offset
            filters.append(
                f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume={vol},"
                f"adelay={int(st * 1000)}|{int(st * 1000)},"
                f"atrim=0:{st + float(s['dur']):.3f},asetpts=PTS-STARTPTS[fx{k}]")
            fx_labels.append(f"[fx{k}]")

    mix = ([voice_label] if voice_label else []) + (["[bgmraw]"] if bgm_on else []) \
        + ([amb_label] if amb_label else []) + fx_labels
    if not mix:
        return novoice, srt_rows, n          # 全片没台词也没音乐
    if len(mix) == 1:
        filters.append(f"{mix[0]}asplit=2[mixA][mixB]")
        mix = ["[mixA]", "[mixB]"]
    head = ";".join(filters)
    fc = (head + ";" if head else "") + "".join(mix) + \
         f"amix=inputs={len(mix)}:duration=longest:normalize=0[mixout]"
    cmd = ["-i", str(novoice)]
    for it in inputs:
        if it.get("loop"):
            cmd += ["-stream_loop", "-1"]
        cmd += ["-i", str(it["path"])]
    cmd += ["-filter_complex", fc, "-map", "0:v", "-map", "[mixout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(out)]
    _run(cmd, "混音（台词" + note + (f" + {len(fx_labels)} 条贴片音" if fx_labels else "") + "）")
    if vwav:
        try:
            vwav.unlink()
        except OSError:
            pass
    return out, srt_rows, n


# ---------------------------------------------------------------- 主流程

def render(db, t: TaskRecord, params: dict) -> dict:
    pid, eid = int(params["project_id"]), int(params["episode_id"])
    doc = edit_edl.load(db, pid, eid)
    clips = edit_edl.hook_first(list(doc.get("clips") or []))
    if not clips:
        raise RuntimeError("剪辑工程是空的（本集没有任何镜头视频或首帧）")

    cfg = edit_fx.load(pid, eid)
    project = db.get(Project, pid)
    episode = db.get(Episode, eid)

    export_dir = vs._proj_dir(pid) / "export"
    work = export_dir / f"edit_ep{eid}"
    work.mkdir(parents=True, exist_ok=True)
    vo_dir = vs._proj_dir(pid) / "audio"
    w, h, fps = _base_params(doc, pid, db)

    # 调色档位要"这一镜是哪个空间/时段"：clip 里只存了场景名，
    # 提示词里的 light/天气在 shots 表里，一次性读出来按 shot_idx 配。
    shots = {s.idx: s for s in db.scalars(select(Shot).where(Shot.episode_id == eid)).all()}

    # 片头卡先行：它决定整条时间轴的后移量
    # 【#369】集数卡已经落成分镜（片头卡 idx=0、片尾卡 idx=max+1），它们本身就在
    # clips 里；这里必须先关掉特效层那张旧卡，否则一集会出现两张"第 N 集"。
    if any(getattr(s, "card_kind", "") for s in shots.values()):
        if (cfg.get("cards") or {}).get("on"):
            print("[#369] 本集已含分镜级片头/片尾卡，跳过特效层卡片（避免重复）", flush=True)
        cfg = {**cfg, "cards": {**(cfg.get("cards") or {}), "on": False}}
    head_card, tail_card = edit_fx.build_cards(cfg, project, episode, work, w, h, fps)
    offset = _dur(head_card) if head_card else 0.0
    if offset:
        print(f"[#296] 片头卡 {offset:.2f}s，台词/字幕整体后移", flush=True)

    # 第一遍：逐段 conform（调色/泛光/颗粒/入点效果与变速都在这里定死）
    # 【#396】代理模式：剪辑工程里 proxy.on 打开时，视频段改用 540p 代理素材。
    # 代理与源同长同时间轴，所以 in/out 不用换算；只影响画面分辨率与解码速度。
    proxy_on = bool((doc.get("proxy") or {}).get("on"))
    n_proxy = 0
    if proxy_on:
        from . import edit_export as _ex
        ph = int((doc.get("proxy") or {}).get("h") or 540)
        new_clips = []
        for c in clips:
            if c.get("kind") == "video":
                p = _ex.proxy_for(pid, Path(c.get("src") or ""), ph)
                if p is not None:
                    c = {**c, "src": str(p), "proxy": True}
                    n_proxy += 1
            new_clips.append(c)
        clips = new_clips
        if n_proxy:
            print(f"[#396] 代理渲染：{n_proxy}/{len(clips)} 段走 540p 代理", flush=True)
    update_progress(db, t, 0.03, f"逐段 conform {len(clips)} 段（{w}×{h}@{fps:g}）")
    segs, auds, any_sound = [], [], False
    styles: list[str] = []
    look_cache: dict[str, str] = {}
    for i, c in enumerate(clips):
        seg = work / f"seg{i + 1:03d}.mp4"
        aud = work / f"seg{i + 1:03d}.m4a"
        sh = shots.get(c.get("shot_idx"))
        text = " ".join([str(getattr(sh, "image_prompt", "") or ""),
                         str(getattr(sh, "subject_action", "") or "")]) if sh else ""
        # 【#302】调色按**场次**统一，不按单镜文本判定。
        # 旧版把这一镜的 image_prompt 一起喂给 look_of，同一场夜戏里台词/道具词不同，
        # 判定就会在「夜雨青蓝」和「室内暖调」之间跳（P14 s7 / s30 就是这样一片冷一片暖）。
        # 同场只算一次：取该场第一条镜的场景+动作当代表，整场共用同一个 look。
        # 【#303 真 bug】上一版直接用 scene_key 却**从没定义过它**，渲染在第一次
        # conform 就 NameError 崩掉。场次键取 clip 的 scene 字段（回落到镜号，单镜成场）。
        scene_key = str(c.get("scene") or "") or f"shot_{c.get('shot_idx') or i}"
        if scene_key not in look_cache:
            look_cache[scene_key] = edit_fx.look_of(scene_key, text)
        look = look_cache[scene_key]
        # 【#369】卡镜不参与调色：卡面是程序画的近黑底 + 单一奶白字，
        # 套「夜雨青蓝」这类 LUT 会让"第 3 集"泛蓝、奶白变灰，等于把字洗掉。
        is_card = bool(getattr(sh, "card_kind", "") or c.get("card"))
        if is_card:
            look = "day"
        prev = clips[i - 1] if i else None
        style = "over"
        if (cfg.get("transition") or {}).get("on"):
            same = bool(prev) and prev.get("scene") == c.get("scene")
            ptxt = str(getattr(shots.get(prev.get("shot_idx")), "subject_action", "") or "") if prev else ""
            style = edit_fx.transition_style(ptxt, text, same)
        styles.append(style)
        # 只有"硬切"才需要入点效果；有重叠的走 xfade，叠加两个 fade 会把画面压黑
        enter = ""
        if (cfg.get("transition") or {}).get("on") and not float(c.get("xfade") or 0):
            enter = edit_fx.enter_clause(style, float((cfg.get("transition") or {}).get("flash") or 0.12),
                                         float((cfg.get("transition") or {}).get("blackout") or 0.22))
        _cfg_seg = cfg
        # 【#364 零色偏 ③】同场相邻段：拿上一段末帧当参考算 LUT，段与段之间不再跳色
        if prev and c.get("kind") == "video" and prev.get("kind") == "video" \
                and str(prev.get("scene") or "") == str(c.get("scene") or ""):
            try:
                from . import craft_rules as _craft
                _lut = _craft.color_lut_for_clips(prev, c, work)
                if _lut:
                    _cfg_seg = dict(cfg)
                    _cfg_seg["color_lut"] = _lut
            except Exception as _e:
                print(f"[#364] 段间色差校正失败 s{c.get('shot_idx')}：{_e}", flush=True)
        _conform_video(c, w, h, fps, seg, cfg=_cfg_seg, look=look, enter=enter,
                       card=is_card)
        segs.append(seg)
        if _conform_audio(c, aud):
            auds.append(aud)
            if c.get("kind") == "video" and Path(c.get("src") or "").is_file() \
                    and vs._has_audio(Path(c["src"])):
                any_sound = True
        update_progress(db, t, 0.03 + 0.42 * (i + 1) / len(clips),
                        f"conform {i + 1}/{len(clips)}（镜 {c.get('shot_idx')}·{look}）")

    # 时间轴（与界面预览同一份算法）
    items = edit_edl.timeline(doc)
    for i, it in enumerate(items):
        it["xfade_type"] = edit_fx.XFADE_FOR.get(styles[i] if i < len(styles) else "over", "fade")
        sh = shots.get(it.get("shot_idx"))
        it["text_hint"] = str(getattr(sh, "image_prompt", "") or "") if sh else ""
    total_plan = items[-1]["end"] if items else 0.0

    update_progress(db, t, 0.5, "拼接")
    novoice = work / f"ep{eid}_novoice.mp4"
    if any(float(c.get("xfade") or 0) > 0 for c in clips[1:]):
        _xfade_chain(items, segs, fps, novoice)
    else:
        try:
            _concat_copy(segs, novoice, work)
        except Exception as e:
            print(f"[#264] 无损拼接失败，转 concat filter：{e}", flush=True)
            args = []
            for s in segs:
                args += ["-i", str(s)]
            fc = "".join(f"[{i}:v]" for i in range(len(segs))) + \
                 f"concat=n={len(segs)}:v=1:a=0[vout]"
            _run(args + ["-filter_complex", fc, "-map", "[vout]", *NVENC, "-an", str(novoice)],
                 "拼接（重编码）")

    # 片头/片尾：与正片同参数，直接无损 concat
    if head_card or tail_card:
        seq = ([head_card] if head_card else []) + [novoice] + ([tail_card] if tail_card else [])
        if len(seq) > 1:
            body = work / f"ep{eid}_withcards.mp4"
            _concat_copy(seq, body, work)
            novoice = body

    total_dur = _dur(novoice) or total_plan
    sub_w, sub_h = vs._video_size(novoice)

    # 【#396】覆盖轨：贴片动效/角标压在成片上，最后一步做（改落点只重跑这一段）
    ov_n = 0
    ovs = doc.get("overlays") or []
    if ovs:
        update_progress(db, t, 0.55, f"覆盖轨合成（{len(ovs)} 条）")
        try:
            from . import edit_export as _ex
            merged = _ex.apply_overlays(novoice, ovs, sub_w, sub_h, fps, work, offset=offset)
            if merged != novoice:
                novoice = merged
                ov_n = len(ovs)
                total_dur = _dur(novoice) or total_dur
        except Exception as e:
            print(f"[#396] 覆盖轨合成失败（成片不含贴片）：{e}", flush=True)

    update_progress(db, t, 0.6, "混音")
    ambient = _ambient_track(auds, work / "ambient.m4a", work, any_sound,
                             expect=total_plan)
    if ambient and offset:
        # 原生环境音也必须跟着片头卡后移，否则片头卡一出来就在下雨/有车厢底噪。
        ambient = _delay_audio(ambient, work / "ambient_delay.m4a", offset)
    if (cfg.get("ambient") or {}).get("on"):
        update_progress(db, t, 0.64, "环境音床（按场景生成）")
        bed = edit_fx.ambient_bed(items, work / "bed.wav",
                                  float((cfg.get("ambient") or {}).get("volume") or 0.5),
                                  float((cfg.get("ambient") or {}).get("xfade") or 0.15),
                                  offset=offset)
        ambient = _bed_mixed(ambient, bed, work / "ambient_bed.m4a", total_dur)
    # 【#297】⑪ 音效点：脚步/开关门/手机震动/翻纸/撞击，本地合成，按镜头动作贴点
    sfx_n = 0
    if (cfg.get("sfx") or {}).get("on"):
        update_progress(db, t, 0.66, "音效点（脚步/门/手机/纸/撞击）")
        from . import edit_sfx
        sfx = edit_sfx.build_track(
            items, shots, work / "sfx.wav",
            volume=float((cfg.get("sfx") or {}).get("volume") or 0.55),
            max_per_shot=int((cfg.get("sfx") or {}).get("max_per_shot") or 3),
            offset=offset, total=total_dur)
        if sfx:
            sfx_n = 1
            ambient = _mix_extra(ambient, sfx, work / "ambient_sfx.m4a", total_dur)
    mixed, srt_rows, n_lines = _plan_and_mix(
        items, vo_dir, pid, eid, novoice, ambient, total_dur, sub_w, sub_h,
        export_dir / f"final_ep{eid}_edit_mix.mp4", offset=offset)

    srt = export_dir / f"final_ep{eid}_edit.srt"
    # 【#319 定档】剪辑工程版同样只烧 TTS 时间戳（`srt_rows` 由台词轨排出来），
    # 识别字幕 `*_asr.srt` 不参与烧录，避免两种时间轴混用后整片错位。
    srt.write_text("".join(
        f"{i + 1}\n{vs._srt_ts(a)} --> {vs._srt_ts(b)}\n{t}\n\n"
        for i, (a, b, t) in enumerate(srt_rows)), encoding="utf-8")

    final = export_dir / f"final_ep{eid}_edit.mp4"
    if srt_rows and (doc.get("subtitles") or {}).get("burn", True):
        update_progress(db, t, 0.85, f"烧录字幕（{len(srt_rows)} 行）")
        sub_arg = str(srt).replace("\\", "/").replace(":", "\\:")
        style = vs._subtitle_style(sub_w, sub_h)
        _run(["-i", str(mixed), "-vf", f"subtitles='{sub_arg}':force_style='{style}'",
              "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23",
              "-c:a", "copy", str(final)], "烧录字幕")
    else:
        final.write_bytes(Path(mixed).read_bytes())

    done = _dur(final)
    # 【#297】⑭ 成片超分：最贵的一项，默认关；开了只对最终 mp4 跑一次
    up_line = ""
    if (cfg.get("upscale") or {}).get("on"):
        update_progress(db, t, 0.92, f"成片超分 ×{int((cfg.get('upscale') or {}).get('scale') or 2)}（Real-ESRGAN）")
        try:
            from . import edit_upscale
            up = edit_upscale.upscale_video(final, int((cfg.get("upscale") or {}).get("scale") or 2),
                                            work=work / "up", log=print)
            final = up
            done = _dur(final)
            up_line = up.name
        except Exception as e:
            print(f"[#297] 成片超分失败（保留原分辨率）：{e}", flush=True)
            up_line = f"失败：{e}"[:200]

    n_still = sum(1 for c in clips if c.get("kind") == "still")
    n_video = len(clips) - n_still
    n_slow = sum(1 for c in clips if c.get("kind") == "video"
                 and float(c.get("speed") or 1) < 0.995)
    # 【#299】i2v 每镜带的原生音频（H3 fl2va / LTX AV）本身就有环境声与动作声，
    # 统计出来让"这段环境音是谁给的"可核对，而不是全算到程序合成头上。
    n_native = 0
    for c in clips:
        sp = Path(c.get("src") or "")
        if c.get("kind") == "video" and sp.is_file() and vs._has_audio(sp):
            n_native += 1
    try:
        from . import edit_motion
        interp_engine = ("rife" if (edit_motion.rife_available()
                                    and (cfg.get("interp") or {}).get("engine", "rife") == "rife")
                         else "minterpolate")
    except Exception:
        interp_engine = "minterpolate"
    update_progress(db, t, 1.0, f"成片完成 {done:.1f}s（剪辑工程版）")
    fx_on = [k for k, v in cfg.items() if isinstance(v, dict) and v.get("on")]
    return {"file": str(final), "srt": str(srt), "mix": str(mixed),
            "segments": len(clips), "subtitles": len(srt_rows),
            "duration": round(done, 2), "planned": round(total_plan, 2),
            "canvas": f"{w}x{h}", "fps": fps, "speed_clips": sum(
                1 for c in clips if abs(float(c.get("speed") or 1) - 1) > 0.01),
            "xfade_clips": sum(1 for c in clips[1:] if float(c.get("xfade") or 0) > 0),
            "fx": fx_on, "cards": {"head": round(offset, 2),
                                  "tail": round(_dur(tail_card), 2) if tail_card else 0.0},
            "transitions": {s: styles.count(s) for s in set(styles)},
            # 【#297】"动/静"口径必须显式报出来：上一轮 33 镜静图也能报"成片完成"，
            # 用户是看了片子才发现全是幻灯片。
            "motion": {"video": n_video, "still": n_still,
                       "still_motion": bool((cfg.get("motion") or {}).get("on", True)),
                       "slow_interp": n_slow, "interp_engine": interp_engine},
            "sfx": bool(sfx_n), "native_audio": n_native, "upscale": up_line,
            # 【#396】新增三项：代理段数 / 覆盖轨条数 / 带关键帧的镜数
            "proxy": {"on": proxy_on, "clips": n_proxy},
            "overlays": ov_n,
            "keyframed": sum(1 for c in clips if len(c.get("kf") or []) >= 2)}


def upscale_film(db, t: TaskRecord, params: dict) -> dict:
    """【#299】只对已渲好的成片跑整片超分（不重渲）。

    为什么独立成一个任务：148s 成片 2x 在 8G 卡上是 ~2.7 小时（2.7s/帧），塞在
    `render()` 里会让「成片完成」这个信号晚两小时，用户以为卡死；拆出来后先出原
    分辨率能马上看，超分在后台慢慢跑，完成后多一个 `_2x.mp4`。
    """
    pid = int(params.get("project_id") or 0)
    eid = int(params.get("episode_id") or 0)
    scale = int(params.get("scale") or 2)
    export_dir = vs._proj_dir(pid) / "export"
    src = export_dir / f"final_ep{eid}_edit.mp4"
    if not src.is_file():
        raise RuntimeError(f"成片不存在：{src}（先渲一遍）")
    from . import edit_upscale
    ok, why = edit_upscale.available()
    if not ok:
        raise RuntimeError(f"超分环境没就绪：{why}")
    update_progress(db, t, 0.02, f"整片超分 ×{scale}（Real-ESRGAN，{src.stat().st_size // 1048576}MB 源）")
    # 工作目录按倍数分开：2x 与 4x 的抽帧同名，混用一个目录会把上轮的帧当这轮的复用
    work = export_dir / f"edit_ep{eid}" / f"up_film_{scale}x"
    out = edit_upscale.upscale_video(
        src, scale, work=work, resume=True,
        log=print, on_progress=lambda f, s: update_progress(db, t, f, str(s)[:180]))
    a, b = _probe(src), _probe(out)
    return {"file": str(out), "source": str(src), "scale": scale,
            "from": f"{a['w']}x{a['h']}", "to": f"{b['w']}x{b['h']}",
            "duration": round(_dur(out), 2), "bytes": out.stat().st_size}