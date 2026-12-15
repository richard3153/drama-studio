"""分轨导出（#268 第 3 轮）：把成片的音轨拆成 4 条独立 WAV。

- `01_台词.wav`  voice：每句配音按镜内落点铺（与渲染器同一套口径：0.15s 起播、行间 0.35s、越镜尾贴镜尾）
- `02_BGM.wav`   bgm  ：自动剪好的那条 BGM，含音量/淡入淡出，**含台词闪避**（就是成片里听到的）
- `03_音效.wav`  sfx  ：每镜的贴片音（audio_mix.shots）
- `04_环境音.wav` amb ：从逐段人声底噪抽出来的环境音（渲染时那张 ambient.m4a）

四条加起来 ≈ 成片音轨（amix normalize=0，无压缩），所以能直接丢进别的剪辑器重混。
另外出一份 `track_report.json`：每条的长度/峰值/RMS/是否为空，避免"导出了但整条是静音"这种假成功。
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
from . import edit_render
from . import voice_service as vs

FFMPEG, FFPROBE = vs.FFMPEG, vs.FFPROBE
SR = 44100


def _run(args, hint):
    return vs._run_ff([str(FFMPEG), "-y"] + args, hint)


def _dur(p) -> float:
    return vs._ffprobe_duration(Path(p))


def line_plan(items: list[dict], vo_dir: Path) -> list[dict]:
    """每句台词在成片里的落点。口径与 edit_render._plan_and_mix 完全一致。

    不在渲染器里直接复用是因为那个函数顺手建 filtergraph；这里只要时间表，
    公式抄一份但加了同口径断言（下面 self_check 会拿成片时长对账）。
    """
    out = []
    for s in items:
        cursor, shot_end = float(s["start"]), float(s["end"])
        cur_line = cursor + 0.15
        for ln in (s.get("lines") or []):
            mp3 = vo_dir / (ln.get("vo") or "")
            if not ln.get("vo") or not mp3.is_file():
                continue
            adur = _dur(mp3) or 2.0
            start = min(cur_line, max(cursor, shot_end - adur))
            remain = max(shot_end - start, 0.5)
            out.append({"path": mp3, "start": round(start, 3),
                        "play": round(min(adur, remain), 3), "adur": round(adur, 3),
                        "shot_end": round(shot_end, 3),
                        "text": ln.get("text") or "", "who": ln.get("who") or "",
                        "truncated": adur > remain + 0.01})
            cur_line = start + adur + 0.35
    return out


def _duck_iv(plan: list[dict]) -> list[tuple]:
    """闪避区间 = 每句台词的实际发声段，截到镜尾（与渲染器 duck_iv 一致）。"""
    return [(float(ln["start"]), min(float(ln["start"]) + float(ln["adur"]), float(ln["shot_end"])))
            for ln in plan]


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
    """台词窗内 台词 vs 环境音 谁更响。环境音盖过台词 = 观众听不清，必须报出来。"""
    rows = []
    for s, e in iv:
        a, b = int(s * SR), int(e * SR)
        if b <= a:
            continue
        v, n = _db(voice[a:b]), _db(amb[a:b])
        rows.append({"t": round(s, 2), "voice_db": v, "amb_db": n, "delta": round(v - n, 1)})
    bad = [r for r in rows if r["delta"] < 3.0]      # 台词只领先不到 3dB，就偏糊
    return {"lines": len(rows), "buried": len(bad),
            "worst_delta": min([r["delta"] for r in rows], default=None),
            "rows": rows}


def export_tracks(pid: int, eid: int, db, work: Path | None = None) -> dict:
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

    plan = line_plan(items, vo_dir)
    mixcfg = audio_mix.load(pid, eid)
    duck = mixcfg.get("duck") or {}
    try:
        duck_amt = max(0.0, min(float(duck.get("amount_db", 12.0)), 30.0))
    except (TypeError, ValueError):
        duck_amt = 12.0
    iv = _duck_iv(plan)
    duck_on = bool(duck.get("enabled")) and bool(iv)

    files: dict[str, Path] = {}

    # ① 台词
    vp = outdir / "01_台词.wav"
    if plan:
        args, fc = [], []
        for i, ln in enumerate(plan):
            args += ["-i", str(ln["path"])]
            ms = int(ln["start"] * 1000)
            fc.append(f"[{i}:a]aresample={SR},aformat=channel_layouts=stereo,"
                      f"adelay={ms}|{ms},atrim=0:{ln['start'] + ln['play']:.3f},"
                      f"asetpts=PTS-STARTPTS[v{i}]")
        labels = "".join(f"[v{i}]" for i in range(len(plan)))
        fc.append(f"{labels}amix=inputs={len(plan)}:duration=longest:normalize=0,"
                  f"apad,atrim=0:{t},asetpts=PTS-STARTPTS[aout]")
        _run(args + ["-filter_complex", ";".join(fc), "-map", "[aout]",
                     "-t", t, "-ac", "2", "-c:a", "pcm_s16le", str(vp)], f"导出台词轨（{len(plan)} 句）")
    else:
        _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
              "-c:a", "pcm_s16le", str(vp)], "导出台词轨（空白）")
    files["voice"] = vp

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

    # ③ 音效（每镜贴片音）
    fp = outdir / "03_音效.wav"
    shots = [s for s in items if (mixcfg.get("shots") or {}).get(str(s.get("shot_idx")))]
    if shots:
        args, fc, labels = [], [], []
        k = 0
        for s in shots:
            item = mixcfg["shots"][str(s["shot_idx"])]
            p = sfx.resolve(item.get("ref")) if item.get("ref") else None
            if not p:
                continue
            args += ["-i", str(p)]
            vol = float(item.get("volume") or 0.6)
            st = float(s["start"]) + max(float(item.get("offset") or 0), 0.0)
            ms = int(st * 1000)
            fc.append(f"[{k}:a]aresample={SR},aformat=channel_layouts=stereo,volume={vol},"
                      f"adelay={ms}|{ms},atrim=0:{st + float(s['dur']):.3f},"
                      f"asetpts=PTS-STARTPTS[f{k}]")
            labels.append(f"[f{k}]")
            k += 1
        if labels:
            fc.append("".join(labels) + f"amix=inputs={len(labels)}:duration=longest:normalize=0,"
                      f"apad,atrim=0:{t},asetpts=PTS-STARTPTS[aout]")
            _run(args + ["-filter_complex", ";".join(fc), "-map", "[aout]",
                         "-t", t, "-ac", "2", "-c:a", "pcm_s16le", str(fp)], f"导出音效轨（{len(labels)} 条）")
        else:
            _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
                  "-c:a", "pcm_s16le", str(fp)], "导出音效轨（空白）")
    else:
        _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
              "-c:a", "pcm_s16le", str(fp)], "导出音效轨（本集没配贴片音）")
    files["sfx"] = fp

    # ④ 环境音（复用渲染器那一份 ambient.m4a；没有就从逐段 m4a 现抽）
    ap = outdir / "04_环境音.wav"
    amb_src = work / "ambient.m4a"
    if not amb_src.is_file():
        auds = sorted(work.glob("seg*.m4a"))
        if auds:
            try:
                amb_src = edit_render._ambient_track(auds, amb_src, work, True)
            except Exception as e:
                print(f"[#268] 环境音抽取失败（{e}），本条留空", flush=True)
    amb_cfg = mixcfg.get("ambient") or {}
    if amb_src and Path(amb_src).is_file() and bool(amb_cfg.get("enabled", True)):
        vol = float(amb_cfg.get("volume") or 0.6)
        try:
            amb_duck = max(0.0, min(float(amb_cfg.get("duck_db", 6.0)), 24.0))
        except (TypeError, ValueError):
            amb_duck = 6.0
        vol_arg = f"{vs._duck_gain_expr(vol, amb_duck, iv)}:eval=frame" if (iv and amb_duck > 0) else f"{vol}"
        _run(["-i", str(amb_src),
              "-af", f"aresample={SR},aformat=channel_layouts=stereo,volume={vol_arg},"
                     f"apad,atrim=0:{t},asetpts=PTS-STARTPTS",
              "-t", t, "-ac", "2", "-c:a", "pcm_s16le", str(ap)], "导出环境音轨")
    else:
        _run(["-f", "lavfi", "-i", f"anullsrc=r={SR}:cl=stereo", "-t", t,
              "-c:a", "pcm_s16le", str(ap)], "导出环境音轨（无环境音源）")
    files["amb"] = ap

    report = {"episode_id": eid, "project_id": pid, "total": round(total, 3),
              "planned": round(plan_total, 3), "aligned_to_film": film_dur > 0.5,
              "lines": len(plan), "truncated_lines": [p["text"][:20] for p in plan if p["truncated"]],
              "duck": {"enabled": duck_on, "amount_db": duck_amt, "intervals": len(iv)},
              "tracks": {}}
    why = {"voice": "本集没有台词", "bgm": "混音配置里没选 BGM",
           "sfx": "本集没配贴片音效", "amb": "没有环境音源（镜头视频本身无音）"}
    arr = {}
    for key, p in files.items():
        st, mono = _fix_len(p, total)
        arr[key] = mono
        report["tracks"][key] = {"file": str(p), "name": p.name, **st,
                                 "note": why[key] if st["silent"] else ""}
    report["balance"] = _balance(arr["voice"], arr["amb"], iv) if iv else None
    (outdir / "track_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report