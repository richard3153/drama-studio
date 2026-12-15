"""成片渲染器：EDL → 两遍 ffmpeg（#264 第 0 轮）。

为什么从「一次性 concat filter」改成两遍：
1. 现在 export_final 里所有补丁（混合分辨率就整条重编码、转场插入段要防死循环、坏段
   要预先体检）本质上都是在补偿「一步到位」的脆弱性。两遍之后第一遍就把每段统一成
   同参数，第二遍只剩拼接，出错面小得多。
2. 变速必须逐段做（setpts/atempo），混在一条长 filtergraph 里一旦时间基不一致就整体崩。
3. 进度可报：第一遍按段报，第二遍按拼接/混音/烧字幕报。

编码器现实：本机 ffmpeg 没有 libx264，只能 h264_nvenc（与 export_final 一致）。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from sqlalchemy import select

from ..db import Project, Shot, TaskRecord
from ..scheduler.queue import update_progress
from . import edit_edl
from . import voice_service as vs

FFMPEG, FFPROBE = vs.FFMPEG, vs.FFPROBE
NVENC = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", "-pix_fmt", "yuv420p"]


def _run(args: list, hint: str):
    return vs._run_ff([str(FFMPEG), "-y"] + args, hint)


def _dur(p) -> float:
    return vs._ffprobe_duration(Path(p))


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
        asp = (getattr(proj, "aspect", "") or "9:16") if proj else "9:16"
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


# ---------------------------------------------------------------- 第一遍：逐段 conform

def _conform_video(clip: dict, w: int, h: int, fps: float, out: Path) -> float:
    """把一段裁到 [in,out) 并变速，输出统一参数中间件。返回成片时长。"""
    speed = float(clip.get("speed") or 1.0)
    cin, cout = float(clip["in"]), float(clip["out"])
    if clip.get("kind") == "still":
        dur = max(0.4, (cout - cin) / speed)
        _run(["-loop", "1", "-i", str(clip["src"]), "-t", f"{dur:.3f}",
              "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,"
                     f"crop={w}:{h},setsar=1,fps={fps},format=yuv420p",
              *NVENC, "-an", str(out)], f"静图段 s{clip.get('shot_idx')}")
        return _dur(out) or dur
    vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,"
          f"fps={fps},setpts=(PTS-STARTPTS)/{speed:.4f},fps={fps},format=yuv420p")
    _run(["-ss", f"{cin:.3f}", "-i", str(clip["src"]), "-t", f"{max(0.2, cout - cin):.3f}",
          "-vf", vf, *NVENC, "-an", str(out)], f"变速 conform s{clip.get('shot_idx')}")
    return _dur(out) or (cout - cin) / speed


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
        if abs(speed - 1.0) > 0.01:
            args += ["-af", f"atempo={speed:.4f}"]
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
    """
    parts = []
    for i, _ in enumerate(segs):
        parts.append(f"[{i}:v]settb=AVTB,fps={fps},format=yuv420p[p{i}]")
    prev, acc = "[p0]", float(items[0]["dur"])
    for i in range(1, len(segs)):
        d = float(items[i].get("xfade") or 0)
        if d > 0.001:
            off = max(0.0, acc - d)
            parts.append(f"{prev}[p{i}]xfade=transition=fade:duration={d:.3f}:"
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


def _ambient_track(auds: list[Path], out: Path, work: Path, any_sound: bool) -> Path | None:
    """各段音轨按顺序拼成一条与成片等长的底噪（原生雨声/引擎声）。全静音就不做。"""
    if not any_sound or not auds:
        return None
    lst = work / "ambient_list.txt"
    lst.write_text("".join(f"file '{a.as_posix()}'\n" for a in auds), encoding="utf-8")
    try:
        _run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)],
             "环境音拼接")
        if out.is_file() and out.stat().st_size > 1024:
            return out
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
        return out if out.is_file() else None
    except Exception as e:
        print(f"[#264] 环境音重建失败，跳过：{e}", flush=True)
        return None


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


def line_plan(items: list[dict], vo_dir: Path, tempo_max: float = 1.35) -> list[dict]:
    """每句台词在成片里的落点、语速修正与增益（#269）。

    和渲染器、分轨导出共用这一份，避免「成片听到的」和「导出的分轨」两套口径。
    - 落点：第一句 0.15s 起播、行间 0.35s 呼吸、越镜尾贴镜尾（原口径）
    - 语速：句子比镜内可用时间还长时，先 atempo 加速塞进去（最多 1.35×，
      再快就听得出变调了）；还不够才截断，并在 truncated 里标出来
    - 增益：按说话帧 RMS 归一到 -19dBFS（峰值不超过 -1.5dBFS）
    """
    out = []
    for s in items:
        cursor, shot_end = float(s["start"]), float(s["end"])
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
                  sub_w: int, sub_h: int, out: Path) -> tuple[Path, list[tuple], int]:
    """台词铺成一条整轨 → BGM 铺底 + 闪避 → 环境音 → 贴片音 → amix。
    与 export_final 同一套口径（0.15s 起播、行间 0.35s 呼吸、越镜尾贴镜尾）。"""
    filters, inputs = [], []
    fx_labels: list[str] = []
    plan = line_plan(items, vo_dir)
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
            st = float(s["start"]) + off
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
    clips = doc.get("clips") or []
    if not clips:
        raise RuntimeError("剪辑工程是空的（本集没有任何镜头视频或首帧）")

    export_dir = vs._proj_dir(pid) / "export"
    work = export_dir / f"edit_ep{eid}"
    work.mkdir(parents=True, exist_ok=True)
    vo_dir = vs._proj_dir(pid) / "audio"
    w, h, fps = _base_params(doc, pid, db)

    # 第一遍：逐段 conform（变速与裁切都在这里定死，第二遍不再碰时间）
    update_progress(db, t, 0.03, f"逐段 conform {len(clips)} 段（{w}×{h}@{fps:g}）")
    segs, auds, any_sound = [], [], False
    for i, c in enumerate(clips):
        seg = work / f"seg{i + 1:03d}.mp4"
        aud = work / f"seg{i + 1:03d}.m4a"
        _conform_video(c, w, h, fps, seg)
        segs.append(seg)
        if _conform_audio(c, aud):
            auds.append(aud)
            if c.get("kind") == "video" and Path(c.get("src") or "").is_file() \
                    and vs._has_audio(Path(c["src"])):
                any_sound = True
        update_progress(db, t, 0.03 + 0.45 * (i + 1) / len(clips),
                        f"conform {i + 1}/{len(clips)}（镜 {c.get('shot_idx')}）")

    # 时间轴（与界面预览同一份算法）
    items = edit_edl.timeline(doc)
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
    total_dur = _dur(novoice) or total_plan
    sub_w, sub_h = vs._video_size(novoice)

    update_progress(db, t, 0.6, "混音")
    ambient = _ambient_track(auds, work / "ambient.m4a", work, any_sound)
    mixed, srt_rows, n_lines = _plan_and_mix(
        items, vo_dir, pid, eid, novoice, ambient, total_dur, sub_w, sub_h,
        export_dir / f"final_ep{eid}_edit_mix.mp4")

    srt = export_dir / f"final_ep{eid}_edit.srt"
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
    update_progress(db, t, 1.0, f"成片完成 {done:.1f}s（剪辑工程版）")
    return {"file": str(final), "srt": str(srt), "mix": str(mixed),
            "segments": len(clips), "subtitles": len(srt_rows),
            "duration": round(done, 2), "planned": round(total_plan, 2),
            "canvas": f"{w}x{h}", "fps": fps, "speed_clips": sum(
                1 for c in clips if abs(float(c.get("speed") or 1) - 1) > 0.01),
            "xfade_clips": sum(1 for c in clips[1:] if float(c.get("xfade") or 0) > 0)}