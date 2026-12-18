"""ASR 子进程：whisper-large-v3（本地快照，CPU）+ 能量 VAD + 词级时间戳 → 逐句时间轴。

为什么单独一个进程：
  · 权重 2.9 GB，每次请求重新加载不明智；进程内常驻，逐集复用；
  · transformers 4.49 在 `.tts_deps`、torch 在 ComfyUI 的 .venv，两套依赖只有那个
    解释器齐备，主后端 venv（Py3.13，无 torch）跑不动 → 用 PYTHONPATH 隔离。

协议：一行一个 JSON（stdin 进、stdout 出），与 `_kitten_worker.py` 同构。
  {"cmd":"ping"}                      → {"ready":true,...}
  {"cmd":"transcribe","audio":"...",  → {"ok":true,"segments":[{t0,t1,text}],...}
   "language":"zh","max_line":18}
  {"cmd":"quit"}

设计取舍（都有实测支撑，见 asr_service 文档）
  · **先 VAD 再过模型**：ep12 台词轨前 25 s 是纯数字静音，直接喂 whisper-large-v3
    会吐"请不吝点赞 订阅 转发 打赏支持明镜与点点栏目"这种经典幻觉；
  · **一次前向 + 事后按 VAD 过滤词**：按段切碎分批调用，每段都有固定开销
    （实测 15 段 70 s 音频要 120 s）；整段一次走完约 0.3 RTF，再丢掉落在静音里的词；
  · **词级时间戳**：whisper 的 30 s chunk 时间戳太粗，词级才能按标点并出"一句一行"。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path


def watch_parent() -> None:
    """父进程被硬杀时自己退出（whisper-large-v3 常驻要占约 3 GB 内存）。"""
    ppid = int(os.environ.get("DS_PARENT_PID") or 0)
    if not ppid or os.name != "nt":
        return
    import ctypes
    import threading

    k32 = ctypes.windll.kernel32

    def alive(pid: int) -> bool:
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return False
        k32.CloseHandle(h)
        return True

    def loop() -> None:
        while True:
            time.sleep(5)
            if not alive(ppid):
                os._exit(0)

    threading.Thread(target=loop, daemon=True).start()

import numpy as np

SNAP = os.environ.get(
    "ASR_MODEL",
    r"C:\Users\xuanc\.cache\huggingface\hub\models--openai--whisper-large-v3"
    r"\snapshots\06f233fe06e710322aca913c1bc4249a0d71fce1")
SR = 16000

_END = "。！？!?…；;"
_SOFT = "，,、：:"
_PUNCT = _END + _SOFT + "、\"'）)》」』】…—"
_FULL2HALF = str.maketrans({",": "，", "?": "？", "!": "！", ":": "：", ";": "；"})


def log(msg: str) -> None:
    print(f"[asr] {msg}", file=sys.stderr, flush=True)


def load16k(path: str) -> np.ndarray:
    """任何采样率/声道 → 单声道 16 kHz float32。用 ffmpeg 转一道最稳（也能吃 mp4/m4a）。"""
    import subprocess
    import tempfile
    try:
        import soundfile as sf
        a, sr = sf.read(path, dtype="float32", always_2d=True)
        a = a.mean(axis=1)
        if sr != SR:
            n = int(len(a) * SR / sr)
            a = np.interp(np.linspace(0, len(a) - 1, n), np.arange(len(a)), a)
        return a.astype(np.float32)
    except Exception as e:                       # m4a/aac 之类 soundfile 读不了
        log(f"soundfile 读不了（{e}），转 ffmpeg")
    import imageio_ffmpeg
    from imageio_ffmpeg import get_ffmpeg_exe
    tmp = Path(tempfile.mkdtemp()) / "asr16k.wav"
    subprocess.run([get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", path,
                    "-ac", "1", "-ar", str(SR), str(tmp)], check=True, timeout=900)
    import soundfile as sf
    a, _ = sf.read(str(tmp), dtype="float32", always_2d=True)
    return a.mean(axis=1).astype(np.float32)


def vad_spans(a: np.ndarray, frame: float = 0.02, gap: float = 0.55,
              min_len: float = 0.30) -> list[tuple[float, float]]:
    """纯能量 VAD：底噪取 10 分位，阈值 = max(底噪×3, 0.006)。

    gap=0.55 是按 TTS 轨实测调的：配音在逗号/短句之间会停 0.3–0.5 s，
    合并阈值取 0.35 会把一句台词切成两段（字幕就碎成"别碰我 / 我有急事…"）。
    0.55 之后一句一行，剩下的长停顿才是真的换人说话。
    """
    hop = int(frame * SR)
    n = len(a) // hop
    if n == 0:
        return []
    rms = np.sqrt((a[: n * hop].reshape(n, hop) ** 2).mean(axis=1) + 1e-12)
    floor = float(np.percentile(rms, 10))
    thr = max(floor * 3.0, 0.006)
    on = rms > thr
    spans: list[list[float]] = []
    i = 0
    while i < n:
        if on[i]:
            j = i
            while j + 1 < n and on[j + 1]:
                j += 1
            spans.append([i * frame, (j + 1) * frame])
            i = j + 1
        else:
            i += 1
    merged: list[list[float]] = []
    for s in spans:
        if merged and s[0] - merged[-1][1] < gap:
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    return [(s, e) for s, e in merged if e - s >= min_len]


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKC", t).translate(_FULL2HALF)
    return re.sub(r"\s+", " ", t).strip()


_SPLIT = re.compile(rf"(?<=[{_END}])|(?<=[{_SOFT}])(?=[^{_SOFT}{_END}])")


def _cw(t: str) -> float:
    """字权重：汉字 1，标点/空格 0.3（停顿感轻），ASCII 0.6。"""
    return sum(0.3 if ch in _PUNCT or ch == " " else
               (0.6 if ch.isascii() else 1.0) for ch in t)


def _pieces(text: str, max_line: int = 18) -> list[str]:
    """一句话/一段文本 → 若干"一行装得下"的片段（按标点，必要时在软标点处硬劈）。"""
    parts = [p for p in _SPLIT.split(_norm(text)) if p and p.strip()]
    merged: list[str] = []
    for p in parts:
        if merged and (merged[-1][-1] not in _END
                       and _cw("".join([merged[-1], p])) <= max_line):
            merged[-1] += p
        else:
            merged.append(p)
    pieces: list[str] = []
    for p in merged:
        while _cw(p) > max_line * 1.6:
            cut = max((i for i, ch in enumerate(p[: int(max_line)])
                       if ch in _SOFT), default=-1)
            if cut <= 1:
                cut = int(max_line)
            pieces.append(p[: cut + 1])
            p = p[cut + 1:]
        if p.strip():
            pieces.append(p)
    return pieces


def _snap(t: float, seps: list[tuple[float, float, float]], to_end: bool) -> float:
    """把落在"段间静音"里的边界吸附到静音两侧。

    whisper 把两段台词并成一个 chunk 时（中间其实有停顿），按字数平摊会把分界点落在
    静音里，两句都偏。吸附之后：前一句收在上一个语音段末尾，后一句从下一个语音段开头起，
    这正是耳朵听到的效果。
    """
    for a, b, _ in seps:
        if a < t < b:
            return b if to_end else a
    return t


def split_pack(chunks: list[dict], seps: list[tuple[float, float, float]],
               offsets: list[dict], max_line: int = 18,
               hard_gap: float = 0.80) -> list[dict]:
    """一个 pack 内的 chunk（packed 时间）→ 逐句 + 原始时间。

    时间分配在 **packed 时间**里做（pack 内部是连续语音，比例分配才可信），
    分完再逐句映射回原始时间轴。

    两处对静音的处理，都是踩过坑才加的：
      · 边界落在段间静音里 → 吸附到静音两侧（两句都偏的问题）；
      · 一句文本横跨了静音（whisper 常把"…是给我的"和下一句"数据造假"连成一串，
        中间明明有一大段静音）→ 按两段**语音时长**把字切开，各归各段。
    """
    cand: list[dict] = []
    for c in chunks:
        txt = _norm(c["text"])
        if not txt:
            continue
        pieces = _pieces(txt, max_line)
        if not pieces:
            continue
        total = sum(_cw(p) for p in pieces) or 1.0
        span = max(c["t1"] - c["t0"], 0.25)
        t = c["t0"]
        for p in pieces:
            d = span * _cw(p) / total
            st, en = t, t + d
            t += d
            inside = [(a, b) for a, b, g in seps if a < en and b > st and g >= hard_gap]
            base = {"_st": st, "_en": en, "_offsets": offsets}
            if not inside:
                cand.append({**base, "text": p.strip()})
                continue
            # 被静音切成若干语音区间，按区间时长分字
            bounds: list[tuple[float, float]] = []
            cur = max(st, 0.0)
            for a, b in inside:
                if a > cur:
                    bounds.append((cur, min(a, en)))
                cur = max(cur, b)
            if cur < en:
                bounds.append((cur, en))
            bounds = [x for x in bounds if x[1] - x[0] > 0.08] or [(st, en)]
            weights = [x[1] - x[0] for x in bounds]
            tot_w = sum(weights) or 1.0
            chars, used = list(p.strip()), 0
            for i, (bs, be) in enumerate(bounds):
                take = (len(chars) - used if i == len(bounds) - 1
                        else max(1, round(len(chars) * weights[i] / tot_w)))
                seg_txt = "".join(chars[used: used + take]).strip()
                used += take
                if seg_txt:
                    cand.append({**base, "_st": bs, "_en": be, "text": seg_txt})

    out: list[dict] = []
    for s in cand:
        offs = s.pop("_offsets")
        st, en = s.pop("_st"), s.pop("_en")
        st = _snap(st, seps, to_end=True)
        en = _snap(en, seps, to_end=False)
        if en - st < 0.12:                       # 整句落在静音里（罕见）：退回原边界
            st, en = s.get("t0", st), s.get("t1", en)
        o0 = _packed_to_orig(st, offs)
        o1 = _packed_to_orig(en, offs)
        out.append({"t0": o0, "t1": max(o1, o0 + 0.25), "text": s["text"]})
    return out


def merge_segments(cand: list[dict]) -> list[dict]:
    """收尾：去空、按起点排序、保证时长、相邻不重叠。"""
    cand = sorted(cand, key=lambda s: s["t0"])
    out: list[dict] = []
    for s in cand:
        s["text"] = s["text"].strip(" ，,、：:")
        if not re.sub(rf"[{_PUNCT}\s]", "", s["text"]):
            continue
        s["t0"] = round(s["t0"], 2)
        s["t1"] = round(max(s["t1"], s["t0"] + 0.25), 2)
        if out and s["t0"] < out[-1]["t1"]:
            out[-1]["t1"] = round(max(out[-1]["t0"] + 0.25, s["t0"] - 0.02), 2)
        out.append(s)
    return out


def _pack(spans: list[tuple[float, float]], a: np.ndarray, window: float = 20.0,
          sep: float = 0.5) -> list[dict]:
    """把语音段按顺序压成 ≤window 秒的音频块，段间塞 sep 秒静音。

    为什么压：whisper 每次前向都固定吃 30 s 窗口，**跟实际语音长短无关**。ep12 台词轨
    语音只占 24%（36 s / 147 s），逐段调用等于把 24 次 30 s 窗口算一遍。

    window 取 20 而不是 28：30 s 是硬上限，超过会被静默截断、时间戳全挤到块尾
    （第一版就踩了这个坑，最后几句全落在同一个时间点上）。20 s + 分隔留足余量。
    返回里带 packed→原始时间的映射，回填时按段查表。
    """
    packs: list[dict] = []
    cur: list[tuple[float, float]] = []
    cur_len = 0.0
    for s, e in spans:
        seg = max(0.0, e - s) + 0.10          # 两端各留 50 ms，避免削掉字头
        if cur and cur_len + sep + seg > window:
            packs.append({"spans": cur})
            cur, cur_len = [], 0.0
        cur_len += (sep if cur else 0.0) + seg
        cur.append((s, e))
    if cur:
        packs.append({"spans": cur})

    out = []
    for p in packs:
        chunks, offsets, seps, t = [], [], [], 0.0
        prev_end = None
        for i, (s, e) in enumerate(p["spans"]):
            if i:
                chunks.append(np.zeros(int(sep * SR), dtype=np.float32))
                # 第三项 orig_gap：这两段在原时间轴上真的隔了多久（决定要不要断句）
                seps.append((t, t + sep, max(0.0, s - (prev_end or s))))
                t += sep
            s0 = max(0, int((s - 0.05) * SR))
            s1 = min(len(a), int((e + 0.05) * SR))
            piece = a[s0:s1]
            offsets.append({"at": t, "len": len(piece) / SR, "orig": s - 0.05})
            chunks.append(piece)
            t += len(piece) / SR
            prev_end = e
        out.append({"audio": np.concatenate(chunks), "offsets": offsets,
                    "seps": seps, "spans": p["spans"]})
    return out


def _packed_to_orig(t: float, offsets: list[dict]) -> float:
    """packed 时间 → 原始时间（落在哪一段就按那段的起点平移）。"""
    for i, o in enumerate(offsets):
        if o["at"] <= t <= o["at"] + o["len"]:
            return max(0.0, o["orig"] + (t - o["at"]))
    last = offsets[-1]
    return max(0.0, last["orig"] + min(max(t - last["at"], 0.0), last["len"]))


# whisper 在静音/噪声上爱吐的套话（中文社区里几乎是固定串），一律丢
_JUNK = ("请不吝点赞", "订阅转发", "打赏支持", "明镜与点点", "字幕由", "Amara",
         "下集预告", "感谢观看", "谢谢观看")


def transcribe(asr, path: str, language: str = "zh", max_line: int = 18) -> dict:
    a = load16k(path)
    dur = len(a) / SR
    spans = vad_spans(a)
    if not spans:
        return {"ok": True, "segments": [], "text": "", "duration": round(dur, 2),
                "vad_regions": 0, "note": "整条音轨没有超过阈值的语音段"}

    t0 = time.time()
    packs = _pack(spans, a)
    cand: list[dict] = []
    pack_s: list[float] = []
    for p in packs:
        pack_s.append(round(len(p["audio"]) / SR, 2))
        r = asr(p["audio"], chunk_length_s=0,
                generate_kwargs={"language": language, "task": "transcribe"},
                return_timestamps=True)
        cap = len(p["audio"]) / SR
        got: list[dict] = []
        for c in r.get("chunks") or []:
            txt = _norm(c.get("text") or "")
            if not txt or any(j in txt for j in _JUNK):
                continue
            ts = c.get("timestamp") or (None, None)
            s = min(float(ts[0] or 0.0), cap)
            e = min(float(ts[1] if ts[1] is not None else ts[0] or 0.0), cap)
            got.append({"t0": s, "t1": max(e, s + 0.2), "text": txt})
        got.sort(key=lambda c: c["t0"])          # whisper 偶发非单调
        cand += split_pack(got, p["seps"], p["offsets"], max_line=max_line)
    gen_s = time.time() - t0
    segs = merge_segments(cand)
    text = "".join(s["text"] for s in segs)
    return {"ok": True, "segments": segs, "text": text, "duration": round(dur, 2),
            "vad_regions": len(spans), "packs": len(packs), "pack_s": pack_s,
            "speech_ratio": round(sum(e - s for s, e in spans) / max(dur, 1e-6), 3),
            "gen_s": round(gen_s, 1), "rtf": round(gen_s / max(dur, 1e-6), 2)}


def main() -> None:
    t0 = time.time()
    watch_parent()
    sys.path.insert(0, os.environ.get("TTS_DEPS", r"D:\WFMJ\drama-studio\.tts_deps"))
    import torch
    from transformers import pipeline
    asr = pipeline("automatic-speech-recognition", model=SNAP, device="cpu",
                   torch_dtype=torch.float32)
    print(json.dumps({"ready": True, "model": SNAP, "device": "cpu",
                      "load_s": round(time.time() - t0, 1),
                      "torch": torch.__version__}), flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            job = json.loads(line)
        except Exception:
            continue
        cmd = job.get("cmd")
        if cmd == "quit":
            break
        if cmd == "ping":
            print(json.dumps({"ok": True}), flush=True)
            continue
        try:
            res = transcribe(asr, job["audio"], job.get("language") or "zh",
                             int(job.get("max_line") or 18))
        except Exception as e:
            log(f"失败 {e}")
            res = {"ok": False, "err": f"{type(e).__name__}: {e}"}
        print(json.dumps(res, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()