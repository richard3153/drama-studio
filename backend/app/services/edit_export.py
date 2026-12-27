"""成片侧补充能力（2026-12-27 用户清单）：代理文件 / 覆盖轨合成 / 交付预设 / 序列渲染。

四件事的共同点：都在**成片已有的像素上再加工**，不碰分镜、不碰首帧，所以独立成模块，
`edit_render.render()` 只调用，不内联——渲染主流程已经够长了。
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import voice_service as vs

FFMPEG = vs.FFMPEG
NVENC = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", "-pix_fmt", "yuv420p"]


def _run(args: list, hint: str):
    return vs._run_ff([str(FFMPEG), "-y"] + args, hint)


# ---------------------------------------------------------------- 代理文件

def proxy_dir(pid: int) -> Path:
    d = vs._proj_dir(pid) / "proxy"
    d.mkdir(parents=True, exist_ok=True)
    return d


def proxy_for(pid: int, src: Path, height: int = 540) -> Path | None:
    """给一个源视频做 540p 代理并缓存。静图不需要代理（它本来就只有一张）。

    命名带源文件体积与修改时间：源一换，代理自动重做，不用手动清缓存——
    否则重出过的镜还在用旧代理，剪辑页看到的和成片不是一条片子。
    """
    src = Path(src)
    if not src.is_file():
        return None
    if src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
        return None
    try:
        st = src.stat()
        tag = f"{int(st.st_size)}_{int(st.st_mtime)}"
    except OSError:
        return None
    out = proxy_dir(pid) / f"{src.stem}_{height}p_{tag}.mp4"
    if out.is_file() and out.stat().st_size > 1024:
        return out
    try:
        _run(["-i", str(src), "-vf", f"scale=-2:{int(height)}", *NVENC,
              "-an", str(out)], f"代理 {src.name}")
        return out if out.is_file() and out.stat().st_size > 1024 else None
    except Exception as e:
        print(f"[#396] 代理生成失败 {src.name}：{e}", flush=True)
        return None


def ensure_proxies(pid: int, doc: dict, height: int = 540, on_progress=None) -> dict:
    """一次性把 EDL 里所有视频段都做一遍代理。返回 {成功, 跳过, 失败}。"""
    clips = [c for c in (doc.get("clips") or []) if c.get("kind") == "video"]
    ok = skip = fail = 0
    for i, c in enumerate(clips):
        src = Path(c.get("src") or "")
        if on_progress:
            on_progress((i + 1) / max(1, len(clips)), f"代理 {i + 1}/{len(clips)}")
        if not src.is_file():
            fail += 1
            continue
        p = proxy_for(pid, src, height)
        if p is None:
            fail += 1
        elif p.name.endswith(f"{int(src.stat().st_size)}_{int(src.stat().st_mtime)}.mp4"):
            ok += 1
        else:
            skip += 1
    return {"ok": ok, "fail": fail, "skipped": skip, "clips": len(clips),
            "height": height, "dir": str(proxy_dir(pid))}


# ---------------------------------------------------------------- 覆盖轨合成

def run_proxy(db, t, params: dict) -> dict:
    """任务入口：把本集所有视频段转成代理（GPU 编码，几十秒一集）。

    用户关掉代理时不需要删文件——代理按「源体积+时间戳」命名，过期自然不命中。
    """
    from ..scheduler.queue import update_progress
    from . import edit_edl as ed

    pid = int(params["project_id"])
    eid = int(params["episode_id"])
    h = int(params.get("h") or 540)
    doc = ed.load(db, pid, eid)

    def prog(f, msg):
        update_progress(db, t, max(0.01, min(0.99, f)), msg)

    r = ensure_proxies(pid, doc, h, on_progress=prog)
    update_progress(db, t, 1.0,
                    f"代理完成：{r['clips']} 段 / 高度 {h}p / 失败 {r['fail']}")
    return r

def apply_overlays(base: Path, overlays: list[dict], w: int, h: int, fps: float,
                   work: Path, offset: float = 0.0) -> Path:
    """把贴片（动效 mp4 / 带 alpha 的 mov）压在成片上。

    【为什么放渲染最后一段做】它只依赖已经拼好的整片，不依赖逐段 conform；
    放在最后意味着改一条贴片的落点只重跑这十几秒，不用重渲整集。

    【口径】
    - `t` 是时间线绝对秒（含片头卡的 offset，与字幕同一坐标系）。
    - `x/y` ∈ -1..1：-1 贴左/上边，0 居中，1 贴右/下边。
    - `scale` 是相对画幅宽度的占比：0.35 = 贴片宽度占画面的 35%。
    - `opacity` 走 alpha：无 alpha 的 mp4 也能半透明压上去（先补 alpha 再乘）。
    """
    live = []
    for o in overlays:
        p = Path(o.get("path") or "")
        if p.is_file() and p.stat().st_size > 1024:
            live.append((o, p))
    if not live:
        return base

    args = ["-i", str(base)]
    for _o, p in live:
        args += ["-i", str(p)]
    parts = [f"[0:v]format=yuv420p[base]"]
    cur = "[base]"
    for i, (o, _p) in enumerate(live):
        sw = max(16, int(round(w * float(o.get("scale") or 0.35) / 2)) * 2)
        t0 = float(o.get("t") or 0) + offset
        t1 = t0 + float(o.get("dur") or 3.0)
        # 【必须 setpts 平移】overlay 的第二路输入默认从 0 秒开始按主时间轴取帧：
        # 贴片本身只有 3.7s，落到 9s 时它已经 EOF，enable 再怎么写都是空帧
        # （实测过：overlays 计数=1、画面里什么都没有）。先把贴片整体推到 t0。
        parts.append(f"[{i + 1}:v]setpts=PTS-STARTPTS+{t0:.3f}/TB,"
                     + ("colorkey=0x000000:0.16:0.04," if o.get("key") else "")
                     + f"scale={sw}:-2,format=rgba,"
                     f"colorchannelmixer=aa={float(o.get('opacity') if o.get('opacity') is not None else 1.0):.3f}"
                     f"[ov{i}]")
        x = (w - sw) * (float(o.get("x") or 0) + 1) / 2
        y = f"({h}-h)*({float(o.get('y') or 0) + 1})/2"
        parts.append(f"{cur}[ov{i}]overlay=x={x:.1f}:y='{y}':"
                     f"enable='between(t,{t0:.3f},{t1:.3f})':"
                     f"eof_action=pass:shortest=0[o{i}]")
        cur = f"[o{i}]"
    parts.append(f"{cur}fps={fps:.3f},format=yuv420p[vout]")
    out = work / f"overlay_{int(len(live))}.mp4"
    _run(args + ["-filter_complex", ";".join(parts), "-map", "[vout]",
                 "-map", "0:a?", "-c:a", "copy", *NVENC, str(out)], "覆盖轨合成")
    return out if out.is_file() and out.stat().st_size > 1024 else base


# ---------------------------------------------------------------- 字幕独立导出

def subtitle_rows(db, pid: int, eid: int) -> list[tuple]:
    """按剪辑工程排字幕，**不渲染**。

    与燃烧字幕同一份算法（edit_render.line_plan + srt_rows_for），所以导出的 .srt
    和画面上烧的那条逐字对齐；配音文件缺失时退化成"按字数均分镜长"的估算行，
    而不是直接报错——投稿前想先拿一版字幕文件去平台填，这时候往往还没渲染。
    """
    from . import edit_edl as ed
    from . import edit_render as er

    doc = ed.load(db, pid, eid)
    items = ed.timeline(doc)
    vo_dir = vs._proj_dir(pid) / "audio"
    rows = []
    try:
        plan = er.line_plan(items, vo_dir)
        doc_canvas = doc.get("canvas") or {}
        w = int(doc_canvas.get("w") or 1080)
        h = int(doc_canvas.get("h") or 1920)
        rows = er.srt_rows_for(plan, w, h)
    except Exception as e:
        print(f"[#396] 台词时间轴缺失，按字数均分：{e}", flush=True)
        for it in items:
            lines = it.get("lines") or []
            if not lines:
                continue
            span = float(it["dur"])
            total = sum(max(1, len(l["text"])) for l in lines) or 1
            cur = float(it["start"])
            for l in lines:
                d = span * max(1, len(l["text"])) / total
                rows.append((cur, cur + d, l["text"]))
                cur += d
    return rows


def _srt_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    hh = int(sec // 3600)
    mm = int((sec % 3600) // 60)
    ss = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        ss += 1
        ms -= 1000
    return f"{hh:02d}:{mm:02d}:{ss:02d},{ms:03d}"


def _ass_ts(sec: float) -> str:
    sec = max(0.0, float(sec))
    hh = int(sec // 3600)
    mm = int((sec % 3600) // 60)
    ss = sec % 60
    return f"{hh:d}:{mm:02d}:{ss:05.2f}"


def write_srt(rows: list[tuple], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(
        f"{i + 1}\n{_srt_ts(a)} --> {_srt_ts(b)}\n{t}\n\n"
        for i, (a, b, t) in enumerate(rows)), encoding="utf-8")
    return path


def write_ass(rows: list[tuple], path: Path, w: int = 1080, h: int = 1920) -> Path:
    """ASS：带样式（描边 + 底部居中 + 安全边距），PR/剪映/播放器都认。

    字号按画幅短边算（不是写死 48）——竖屏 1080×1920 和横屏 1920×1080 同一个值，
    导进投屏会被压成蚂蚁字。
    """
    fs = max(18, int(round(min(w, h) * 0.042)))
    margin_v = int(round(h * 0.08))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Microsoft YaHei,{fs},&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,40,40,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    body = []
    for a, b, t in rows:
        txt = str(t).replace("\n", "\\N")
        body.append(f"Dialogue: 0,{_ass_ts(a)},{_ass_ts(b)},Default,,0,0,0,,{txt}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(head + "\n".join(body) + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- 交付预设

PRESETS = {
    "vertical_1080": {"name": "平台竖版 1080×1920", "w": 1080, "h": 1920, "cq": 23},
    "vertical_720": {"name": "平台竖版 720×1280", "w": 720, "h": 1280, "cq": 26},
    "horizontal_1080": {"name": "横版 1920×1080", "w": 1920, "h": 1080, "cq": 23},
    "square_1080": {"name": "方版 1080×1080", "w": 1080, "h": 1080, "cq": 23},
    "master": {"name": "母版（原尺寸高码率）", "w": 0, "h": 0, "cq": 16},
    "preview": {"name": "审片预览（540p）", "w": 0, "h": 540, "cq": 30},
    "audio": {"name": "只出音频（m4a）", "w": 0, "h": 0, "cq": 0, "audio_only": True},
}


def export_preset(db, t, params: dict) -> dict:
    """按预设转一版交付片。`presets` 可给多个，一次任务出多条（AME 队列的等价物）。"""
    from ..scheduler.queue import update_progress
    from . import edit_edl as ed

    pid = int(params["project_id"])
    eid = int(params["episode_id"])
    names = params.get("presets") or ["vertical_1080"]
    src = vs._proj_dir(pid) / "export" / f"final_ep{eid}_edit.mp4"
    if not src.is_file():
        raise RuntimeError("还没有成片：先按剪辑工程渲染一遍")
    out_dir = vs._proj_dir(pid) / "export" / f"presets_ep{eid}"
    out_dir.mkdir(parents=True, exist_ok=True)
    made, failed = [], []
    for i, key in enumerate(names):
        pr = PRESETS.get(key)
        update_progress(db, t, i / max(1, len(names)),
                        f"预设 {i + 1}/{len(names)}：{pr['name'] if pr else key}")
        if not pr:
            failed.append({"preset": key, "error": "未知预设"})
            continue
        try:
            if pr.get("audio_only"):
                out = out_dir / f"ep{eid}_{key}.m4a"
                _run(["-i", str(src), "-vn", "-c:a", "aac", "-b:a", "192k", str(out)],
                     f"预设 {key}")
            else:
                out = out_dir / f"ep{eid}_{key}.mp4"
                vf = []
                if pr["w"] and pr["h"]:
                    vf.append(f"scale={pr['w']}:{pr['h']}:force_original_aspect_ratio=increase")
                    vf.append(f"crop={pr['w']}:{pr['h']}")
                elif pr["h"]:
                    vf.append(f"scale=-2:{pr['h']}")
                args = ["-i", str(src)]
                if vf:
                    args += ["-vf", ",".join(vf)]
                args += ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(pr["cq"]),
                         "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(out)]
                _run(args, f"预设 {key}")
            if out.is_file() and out.stat().st_size > 1024:
                made.append({"preset": key, "name": pr["name"], "file": str(out),
                             "mb": round(out.stat().st_size / 1048576, 2)})
            else:
                failed.append({"preset": key, "error": "产出为空"})
        except Exception as e:
            failed.append({"preset": key, "error": str(e)[:200]})
    update_progress(db, t, 1.0, f"预设导出：成功 {len(made)} / 失败 {len(failed)}")
    return {"made": made, "failed": failed, "source": str(src),
            "dir": str(out_dir), "order": names}


def render_sequence(db, t, params: dict) -> dict:
    """多序列渲染：把每集已渲好的成片按区间裁出来拼成一条（预告 / 合集）。

    【为什么不重新 conform】序列是"从成片里挑段落"，挑的依据是成片本身。重新 conform
    会得到一条跟成片细节不同的片子（重跑一遍调色/颗粒），那就不是"预告"而是"另剪一版"。
    """
    from ..scheduler.queue import update_progress
    from . import edit_edl as ed

    pid = int(params["project_id"])
    sid = int(params["sid"])
    seq = ed.load_sequence(pid, sid)
    if not seq or not seq.get("items"):
        raise RuntimeError("序列为空或不存在")
    items = seq["items"]
    out_dir = vs._proj_dir(pid) / "export"
    out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / f"seq{sid}"
    work.mkdir(parents=True, exist_ok=True)

    segs = []
    for i, it in enumerate(items):
        film = out_dir / f"final_ep{it['eid']}_edit.mp4"
        update_progress(db, t, i / max(1, len(items)) * 0.8,
                        f"序列 {i + 1}/{len(items)}：第 {it['eid']} 集 "
                        f"{it['in']}–{it['out']}s")
        if not film.is_file():
            raise RuntimeError(f"第 {it['eid']} 集还没有成片（final_ep{it['eid']}_edit.mp4）")
        seg = work / f"q{i + 1:02d}.mp4"
        span = float(it["out"]) - float(it["in"])
        _run(["-ss", f"{it['in']:.3f}", "-i", str(film), "-t", f"{span:.3f}",
              "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20",
              "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", str(seg)],
             f"序列段 {i + 1}")
        segs.append(seg)

    lst = work / "concat.txt"
    lst.write_text("".join(f"file '{s.as_posix()}'\n" for s in segs), encoding="utf-8")
    out = out_dir / f"sequence_{sid}.mp4"
    _run(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)],
         "序列拼接")
    update_progress(db, t, 1.0, f"序列完成：{out.name}")
    return {"file": str(out), "items": len(segs),
            "duration": round(vs._ffprobe_duration(out), 2),
            "name": seq.get("name"), "sid": sid}


def sequence_manifest(pid: int, sid: int) -> dict:
    """序列的素材健康表：每段对应的成片在不在、还够不够长。"""
    from . import edit_edl as ed
    seq = ed.load_sequence(pid, sid)
    if not seq:
        return {"ok": False, "why": "序列不存在"}
    out = []
    for it in seq["items"]:
        film = vs._proj_dir(pid) / "export" / f"final_ep{it['eid']}_edit.mp4"
        dur = vs._ffprobe_duration(film) if film.is_file() else 0.0
        out.append({**it, "film": film.name, "film_ok": film.is_file(),
                    "film_dur": round(dur, 2),
                    "fits": bool(dur and dur >= float(it["out"]) - 0.05)})
    return {"ok": True, "seq": seq, "items": out}