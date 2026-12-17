"""分轨导出（#268 第 3 轮；#302 拆成两种导出口径）。

两种口径，共用同一批全长 stems（保证两种导出听起来完全一样）：

- `mode="full"` 整体导出：`tracks/` 下 4 条与成片等长的 WAV，直接丢进别的剪辑器重混。
- `mode="shots"` 按分镜批量导出：`tracks_shots/s01…sNN/` 每镜一个文件夹、各 4 条 WAV，
  长度=该镜在成片时间轴上的实际时长（含变速、含叠化重叠的扣减），另出一份 `shots_manifest.json`。
- `mode="both"` 两份都出。

轨名固定：
- `01_台词.wav`  voice：每句配音按镜内落点铺（与渲染器同一套口径：0.15s 起播、行间 0.35s、越镜尾贴镜尾）
- `02_BGM.wav`   bgm  ：自动剪好的那条 BGM，含音量/淡入淡出，**含台词闪避**（就是成片里听到的）
- `03_音效.wav`  sfx  ：成片页的每镜贴片音 + 特效层的「音效点」（脚步/门/手机/纸/撞击）
- `04_环境音.wav` amb ：原生底噪 + 按场景生成的环境音床（渲染时的 ambient_bed.m4a）

四条加起来 = 成片音轨（amix normalize=0，无压缩），所以能直接丢进别的剪辑器重混。
另外出一份 `track_report.json`：每条的长度/峰值/RMS/是否为空，避免"导出了但整条是静音"这种假成功。

`video=True` 时逐镜再出 mp4：画面从成片里按镜切，音轨用该镜四轨现混（切点与 stems 完全同源）。
"""
from __future__ import annotations

import json
import math
import subprocess
import wave
from pathlib import Path

import numpy as np

from .. import audio_mix
from . import edit_edl
from . import edit_fx
from . import edit_render
from . import voice_service as vs

FFMPEG, FFPROBE = vs.FFMPEG, vs.FFPROBE
SR = 44100
SHOT_TRACK_NAMES = {"voice": "01_台词.wav", "bgm": "02_BGM.wav",
                    "sfx": "03_音效.wav", "amb": "04_环境音.wav"}


def _run(args, hint):
    return vs._run_ff([str(FFMPEG), "-y"] + args, hint)


def _dur(p) -> float:
    return vs._ffprobe_duration(Path(p))


def _duck_iv(plan: list[dict]) -> list[tuple]:
    """闪避区间 = 每句台词的实际发声段（渲染器同一份 line_plan，含语速修正后的长度）。"""
    return [(float(ln["start"]), float(ln["start"]) + float(ln["play"])) for ln in plan]


def _fix_len(p: Path, total: float) -> dict:
    """把一条 stem 强制成**精确** total 秒，并顺手算峰值/RMS。

    为什么不能只靠 ffmpeg 的 atrim/-t：环境音那条是从逐段 m4a 拼出来的，
    里面存在 PTS 断点，atrim 按时间戳切、写出的样本数会多 0.1–0.2s
    （实测 91.044 的 atrim 写出 91.203）。四条轨长度不一致，后期一放就错位，
    所以这里按样本数硬对齐，并用标准库 wave 直接落盘。
    """
    n = int(round(total * SR))
    r = subprocess.run([str(FFMPEG), "-v", "error", "-i", str(p), "-ac", "2",
                        "-ar", str(SR), "-f", "s16le", "-"], capture_output=True)
    y = np.frombuffer(r.stdout, dtype="<i2")
    y = y[:len(y) - len(y) % 2].reshape(-1, 2)
    if y.shape[0] < n:
        y = np.vstack([y, np.zeros((n - y.shape[0], 2), dtype="<i2")])
    else:
        y = y[:n]
    with wave.open(str(p), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(y.tobytes())
    mono = y.mean(axis=1).astype(np.float32) / 32768.0
    peak = float(np.abs(mono).max()) if mono.size else 0.0
    rms = float(np.sqrt((mono ** 2).mean())) if mono.size else 0.0
    return ({"dur": round(mono.size / SR, 3),
             "peak_db": round(20 * math.log10(max(peak, 1e-9)), 1),
             "rms_db": round(20 * math.log10(max(rms, 1e-9)), 1),
             "silent": peak < 1e-4}, mono)


def _db(x: np.ndarray) -> float:
    return round(20 * math.log10(max(float(np.sqrt((x ** 2).mean())), 1e-9)), 1)


def _balance(voice: np.ndarray, amb: np.ndarray, iv: list[tuple]) -> dict:
    """台词窗内 台词 vs 环境音 谁更响。环境音盖过台词 = 观众听不清，必须报出来。

    台词按**说话帧**算（跳过句首句尾的静音），环境音按整窗算——否则一句 2 秒的话里
    有 0.6 秒静音，RMS 会被拉低 6dB，看起来像"被盖住"其实没被盖。
    """
    rows = []
    for s, e in iv:
        a, b = int(s * SR), int(e * SR)
        if b - a < SR * 0.05:
            continue
        seg = voice[a:b]
        fr = seg[: len(seg) // 320 * 320].reshape(-1, 320)
        e_fr = np.sqrt((fr ** 2).mean(1)) if fr.size else np.zeros(1)
        sp = fr[e_fr > max(float(e_fr.max()) * 0.15, 1e-4)] if fr.size else fr
        v = _db(sp.ravel() if sp.size else seg)
        n = _db(amb[a:b])
        rows.append({"t": round(s, 2), "voice_db": v, "amb_db": n, "delta": round(v - n, 1)})
    bad = [r for r in rows if r["delta"] < 6.0]      # 台词领先不到 6dB，就偏糊
    return {"lines": len(rows), "buried": len(bad),
            "worst_delta": min([r["delta"] for r in rows], default=None),
            "rows": rows}


def _slice_shots(files: dict[str, Path], items: list[dict], card_off: float,
                 total: float, outdir: Path, eid: int) -> dict:
    """把四条全长 stems 按分镜边界切成一镜一套（#302）。

    【为什么切全长 stems，而不是每镜单独跑一遍混音】每镜单独铺轨要重算 line_plan、
    闪避区间、BGM 循环接缝，任何一处口径差一点，逐镜导出和整体导出就对不上，
    拼回去会有跳变。切全长是"同一条轨上的剪切"，两种导出天然一致。

    【片头卡偏移】`items` 的 start/end 是时间轴口径（不含片头卡），四条 stem 是成片口径
    （含片头卡，前面垫了 2~3s 静音）。切片必须 +card_off，否则每一镜都提前一整个片头卡。
    """
    outdir.mkdir(parents=True, exist_ok=True)
    raw, meta = {}, None
    for key, p in files.items():
        with wave.open(str(p), "rb") as w:
            ch, sw, sr = w.getnchannels(), w.getsampwidth(), w.getframerate()
            raw[key] = w.readframes(w.getnframes())
        meta = meta or {"ch": ch, "sw": sw, "sr": sr}
    ch, sw, sr = meta["ch"], meta["sw"], meta["sr"]
    frame_bytes = ch * sw
    n_total = len(raw["voice"]) // frame_bytes

    rows = []
    for i, s in enumerate(items):
        st = max(0.0, float(s["start"]) + card_off)
        du = max(0.05, float(s["dur"]))
        a = min(int(round(st * sr)), n_total)
        b = min(int(round((st + du) * sr)), n_total)
        if b <= a:                      # 被片尾卡截掉的尾巴，跳过而不是写一条 0 长度空文件
            continue
        idx = int(s.get("shot_idx") or i + 1)
        sub = outdir / f"s{idx:02d}"
        sub.mkdir(parents=True, exist_ok=True)
        row = {"idx": idx, "dir": sub.name, "start": round(st, 6),
               "dur": round((b - a) / sr, 6), "kind": s.get("kind") or "video", "tracks": {}}
        for key, fn in SHOT_TRACK_NAMES.items():
            seg = raw[key][a * frame_bytes:b * frame_bytes]
            fp = sub / fn
            with wave.open(str(fp), "wb") as w:
                w.setnchannels(ch)
                w.setsampwidth(sw)
                w.setframerate(sr)
                w.writeframes(seg)
            y = np.frombuffer(seg, dtype="<i2").astype(np.float32) / 32768.0
            peak = float(np.abs(y).max()) if y.size else 0.0
            rms = float(np.sqrt((y ** 2).mean())) if y.size else 0.0
            row["tracks"][key] = {"file": fp.name,
                                  "peak_db": round(20 * math.log10(max(peak, 1e-9)), 1),
                                  "rms_db": round(20 * math.log10(max(rms, 1e-9)), 1),
                                  "silent": peak < 1e-4}
        rows.append(row)

    manifest = {"episode_id": eid, "mode": "shots", "total": round(total, 3),
                "card_offset": round(card_off, 3), "count": len(rows),
                "track_names": SHOT_TRACK_NAMES,
                "note": "每个 sNN 文件夹 = 该镜在成片时间轴上的同一段（含变速与叠化扣减）；"
                        "四条同长，时间原点都是该镜起点。",
                "shots": rows}
    (outdir / "shots_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    silent = [r["idx"] for r in rows if all(v["silent"] for v in r["tracks"].values())]
    return {"dir": str(outdir), "count": len(rows), "card_offset": round(card_off, 3),
            "all_silent_shots": silent, "shots": rows}


def _mux_shot_clips(rows: list[dict], film: Path, outdir: Path) -> dict:
    """逐镜 mp4 = 成片里该镜的画面段 + 该镜四轨混音（#302 补画面）。

    【为什么从成片里切，而不是从镜头原片重拼】原片有变速、有叠化、有定格兜底、
    有调色/颗粒/字幕烧录，重拼一遍等于把渲染器再实现一次，且很难保证和成片一模一样。
    直接从成片切：所见即所得，切出来的段和观众看到的完全同源。
    """
    if not film.is_file():
        return {"count": 0, "error": "成片还没渲染（先点「按工程渲染」），逐镜画面无法从成片切"}
    made, fail = [], []
    for r in rows:
        sub = outdir / r["dir"]
        files = [sub / SHOT_TRACK_NAMES[k] for k in ("voice", "bgm", "sfx", "amb")]
        if not all(f.is_file() for f in files):
            fail.append({"idx": r["idx"], "why": "缺轨文件"})
            continue
        mix = sub / "mix.wav"
        out = sub / f"{r['dir']}_clip.mp4"
        try:
            _run(["-i", str(files[0]), "-i", str(files[1]), "-i", str(files[2]), "-i", str(files[3]),
                  "-filter_complex",
                  "[0:a][1:a][2:a][3:a]amix=inputs=4:duration=longest:normalize=0[a]",
                  "-map", "[a]", "-ac", "2", "-c:a", "pcm_s16le", str(mix)],
                 f"逐镜混音 s{r['idx']:02d}")
            _run(["-ss", f"{r['start']:.3f}", "-t", f"{r['dur']:.3f}", "-i", str(film),
                  "-i", str(mix), "-map", "0:v", "-map", "1:a",
                  "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)],
                 f"逐镜出片 s{r['idx']:02d}")
            made.append({"idx": r["idx"], "file": out.name,
                         "bytes": out.stat().st_size if out.is_file() else 0})
        except Exception as e:
            fail.append({"idx": r["idx"], "why": str(e)[:120]})
    return {"count": len(made), "failed": fail, "items": made}


def export_tracks(pid: int, eid: int, db, work: Path | None = None,
                  mode: str = "full", video: bool = False) -> dict:
    """mode: full=整体导出 / shots=按分镜批量 / both=两份都出；video=True 时逐镜再出 mp4（#302）。"""
    mode = (mode or "full").strip().lower()
    if mode not in ("full", "shots", "both"):
        mode = "full"
    doc = edit_edl.load(db, pid, eid)
    items = edit_edl.timeline(doc)
    if not items:
        raise ValueError("剪辑工程是空的")
    export_dir = vs._proj_dir(pid) / "export"
    plan_total = float(items[-1]["end"])
    # 长度口径跟着成片走：渲染时混音是按 novoice 视频的真实时长截的（EDL 计划时长会差零点几秒）
    film = export_dir / f"final_ep{eid}_edit.mp4"
    film_dur = _dur(film) if film.is_file() else 0.0
    total = film_dur if film_dur > 0.5 else plan_total
    t = f"{total:.3f}"

    work = work or export_dir / f"edit_ep{eid}"
    outdir = export_dir / f"edit_ep{eid}" / "tracks"
    outdir.mkdir(parents=True, exist_ok=True)
    vo_dir = vs._proj_dir(pid) / "audio"

    # #296：成片加了片头卡后，画面整体后移，分轨必须用同一个 offset，
    # 否则导出的台词会比画面对不上（差 2.6s 就完全听不出是哪句了）。
    card_off = 0.0
    try:
        cfg = edit_fx.load(pid, eid)
        if (cfg.get("cards") or {}).get("on"):
            card = work / "card_title.mp4"
            card_off = (_dur(card) if card.is_file()
                        else float((cfg.get("cards") or {}).get("title_sec") or 0.0))
    except Exception as e:
        print(f"[#296] 分轨读取片头卡偏移失败，按 0 计：{e}", flush=True)
    plan = edit_render.line_plan(items, vo_dir, offset=card_off)
    mixcfg = audio_mix.load(pid, eid)
    duck = mixcfg.get("duck") or {}
    try:
        duck_amt = max(0.0, min(float(duck.get("amount_db", 12.0)), 30.0))
    except (TypeError, ValueError):
        duck_amt = 12.0
    iv = _duck_iv(plan)
    duck_on = bool(duck.get("enabled")) and bool(iv)

    files: dict[str, Path] = {}

    print("[#269] 开始 台词轨", flush=True)
    # ① 台词（直接复用渲染器的样本级铺轨：line_plan + voice_bank，
    #    不再走 adelay+amix——此版 ffmpeg 那条路会偶发死锁）
    vp = outdir / "01_台词.wav"
    if plan:
        edit_render.write_wav(vp, edit_render.voice_bank(plan, total))
    else:
        _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
              "-c:a", "pcm_s16le", str(vp)], "导出台词轨（空白）")
    files["voice"] = vp

    print("[#269] 开始 BGM 轨", flush=True)
    # ② BGM（含闪避，等于成片里那条）
    bp = outdir / "02_BGM.wav"
    bgm = mixcfg.get("bgm") or {}
    from .. import sfx_library as sfx
    bgm_path = sfx.resolve(bgm.get("ref")) if bgm.get("ref") else None
    if bgm_path:
        vol = float(bgm.get("volume") or 0.22)
        vol_arg = f"{vol}"
        if duck_on:
            vol_arg = f"{vs._duck_gain_expr(vol, duck_amt, iv)}:eval=frame"
        fi = max(min(float(bgm.get("fade_in") or 0.8), total), 0.0)
        fo = max(min(float(bgm.get("fade_out") or 2.0), total), 0.0)
        _run(["-stream_loop", "-1", "-i", str(bgm_path),
              "-af", f"aresample={SR},aformat=channel_layouts=stereo,volume={vol_arg},"
                     f"atrim=0:{t},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:st=0:d={fi},afade=t=out:st={max(total - fo, 0):.3f}:d={fo}",
              "-t", t, "-ac", "2", "-c:a", "pcm_s16le", str(bp)], "导出 BGM 轨")
    else:
        _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
              "-c:a", "pcm_s16le", str(bp)], "导出 BGM 轨（未配 BGM）")
    files["bgm"] = bp

    print("[#269] 开始 音效轨", flush=True)
    # ③ 音效 = 成片页的「每镜贴片音」 + 特效层的「音效点」（脚步/开关门/手机震动/翻纸/撞击）
    #
    # 【#302 修的真问题】旧版只贴 mixcfg.shots，成片里真正听到的音效点（edit_sfx 合成、
    # 在渲染时并进 ambient_sfx.m4a 的那条）完全没进分轨。于是 04 环境音拿的是没有音效点的
    # ambient，四条相加对不上成片——「相加≈成片音轨」这句话是假的。现在把音效点单独合进 03。
    fp = outdir / "03_音效.wav"
    sfx_inputs = []          # (path, volume, delay_sec, why)
    for s in items:
        item = (mixcfg.get("shots") or {}).get(str(s.get("shot_idx")))
        if not item or not item.get("ref"):
            continue
        p = sfx.resolve(item.get("ref"))
        if p:
            sfx_inputs.append((p, float(item.get("volume") or 0.6),
                               float(s["start"]) + max(float(item.get("offset") or 0), 0.0),
                               "贴片音"))
    fx_cfg = {}
    try:
        fx_cfg = edit_fx.load(pid, eid)
    except Exception as e:
        print(f"[#302] 读特效配置失败，音效点按关处理：{e}", flush=True)
    points_on = bool((fx_cfg.get("sfx") or {}).get("on"))
    kinds_used = ""
    if points_on:
        try:
            from sqlalchemy import select
            from ..db import Shot
            from . import edit_sfx
            sdict = {r.idx: r for r in db.scalars(
                select(Shot).where(Shot.episode_id == eid)).all()}
            fx_sfx = fx_cfg.get("sfx") or {}
            pw = edit_sfx.build_track(
                items, sdict, work / "sfx_points.wav",
                volume=float(fx_sfx.get("volume") or 0.55),
                max_per_shot=int(fx_sfx.get("max_per_shot") or 3),
                offset=card_off, total=total)
            if pw and Path(pw).is_file():
                sfx_inputs.append((Path(pw), 1.0, 0.0, "音效点"))
        except Exception as e:
            print(f"[#302] 音效点生成失败，只贴贴片音：{e}", flush=True)
    if sfx_inputs:
        args, fc, labels = [], [], []
        for k, (p, vol, st, _why) in enumerate(sfx_inputs):
            args += ["-i", str(p)]
            ms = max(int(round(st * 1000)), 0)
            fc.append(f"[{k}:a]aresample={SR},aformat=channel_layouts=stereo,volume={vol},"
                      f"adelay={ms}|{ms},asetpts=PTS-STARTPTS[f{k}]")
            labels.append(f"[f{k}]")
        fc.append("".join(labels) + f"amix=inputs={len(labels)}:duration=longest:normalize=0,"
                  f"apad,atrim=0:{t},asetpts=PTS-STARTPTS[aout]")
        kinds_used = "、".join(sorted({w for *_x, w in sfx_inputs}))
        _run(args + ["-filter_complex", ";".join(fc), "-map", "[aout]",
                     "-t", t, "-ac", "2", "-c:a", "pcm_s16le", str(fp)],
             f"导出音效轨（{len(labels)} 条：{kinds_used}）")
    else:
        _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
              "-c:a", "pcm_s16le", str(fp)], "导出音效轨（本集没配贴片音、也没开音效点）")
    files["sfx"] = fp

    print("[#269] 开始 环境音轨", flush=True)
    # ④ 环境音 = 原生底噪 + 按场景生成的环境音床（= 成片里 ambient_sfx 之前那一条）
    #
    # 【#302】旧版拿 ambient_delay.m4a（只有原生底噪），漏了「环境音床」这一层，
    # 所以 04 注定比成片安静一大截。ambient_bed.m4a 才是渲染时 native+bed 的合成结果，
    # 且已按片头卡后移过，直接用它。
    ap = outdir / "04_环境音.wav"
    amb_src, amb_why = None, ""
    for cand, why_ in (("ambient_bed.m4a", "原生底噪 + 场景环境音床"),
                       ("ambient_delay.m4a", "只有原生底噪（没渲染过环境音床）"),
                       ("ambient.m4a", "只有原生底噪（未后移片头卡）")):
        if (work / cand).is_file():
            amb_src, amb_why = work / cand, why_
            break
    if amb_src is None:
        auds = sorted(work.glob("seg*.m4a"))
        if auds:
            try:
                amb_src = edit_render._ambient_track(auds, work / "ambient.m4a", work, True,
                                                     expect=plan_total)
                amb_why = "从逐段人声现抽的底噪"
            except Exception as e:
                print(f"[#268] 环境音抽取失败（{e}），本条留空", flush=True)
    amb_cfg = mixcfg.get("ambient") or {}
    if amb_src and Path(amb_src).is_file() and bool(amb_cfg.get("enabled", True)):
        vol = float(amb_cfg.get("volume") or 0.55)
        try:
            amb_duck = max(0.0, min(float(amb_cfg.get("duck_db", 8.0)), 24.0))
        except (TypeError, ValueError):
            amb_duck = 8.0
        vol_arg = f"{vs._duck_gain_expr(vol, amb_duck, iv)}:eval=frame" if (iv and amb_duck > 0) else f"{vol}"
        _run(["-i", str(amb_src),
              "-af", f"aresample={SR},aformat=channel_layouts=stereo,volume={vol_arg},"
                     f"apad,atrim=0:{t},asetpts=PTS-STARTPTS",
              "-t", t, "-ac", "2", "-c:a", "pcm_s16le", str(ap)], "导出环境音轨")
    else:
        _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
              "-c:a", "pcm_s16le", str(ap)], "导出环境音轨（无环境音源）")
    files["amb"] = ap

    report = {"episode_id": eid, "project_id": pid, "mode": mode,
              "total": round(total, 3),
              "planned": round(plan_total, 3), "aligned_to_film": film_dur > 0.5,
              "lines": len(plan), "truncated_lines": [p["text"][:20] for p in plan if p["truncated"]],
              "fixes": [{"t": p["start"], "gain_db": p["gain_db"], "tempo": p["tempo"],
                         "text": p["text"][:16]}
                        for p in plan if p["gain_db"] or p["tempo"] > 1.001],
              "duck": {"enabled": duck_on, "amount_db": duck_amt, "intervals": len(iv)},
              "sources": {"sfx": kinds_used, "amb": amb_why},
              "tracks": {}}
    why = {"voice": "本集没有台词",
           "bgm": "混音配置里没选 BGM（成片页可一键自动选曲）",
           "sfx": "既没配贴片音、特效层也没开音效点",
           "amb": "没有环境音源（镜头视频本身无音、也没渲染环境音床）"}
    arr = {}
    for key, p in files.items():
        st, mono = _fix_len(p, total)
        arr[key] = mono
        report["tracks"][key] = {"file": str(p), "name": p.name, **st,
                                 "note": why[key] if st["silent"] else ""}
    report["balance"] = _balance(arr["voice"], arr["amb"], iv) if iv else None
    if mode in ("shots", "both"):
        print("[#302] 开始按分镜切片", flush=True)
        shots_dir = outdir.parent / "tracks_shots"
        report["shots"] = _slice_shots(files, items, card_off, total, shots_dir, eid)
        if video:
            print("[#302] 开始逐镜出片（画面从成片切）", flush=True)
            # 成片在 export/ 根下（不是 tracks 的父目录 edit_epNN 里），两条路都试一遍
            film = None
            for cand in (outdir.parent.parent / f"final_ep{eid}_edit.mp4",
                         outdir.parent / f"final_ep{eid}_edit.mp4"):
                if cand.is_file():
                    film = cand
                    break
            report["clips"] = _mux_shot_clips(report["shots"].get("shots") or [],
                                              film or (outdir.parent.parent / f"final_ep{eid}_edit.mp4"),
                                              shots_dir)
    (outdir / "track_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report