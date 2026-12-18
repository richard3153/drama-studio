"""已有音轨 → 逐句时间轴（SRT）—— 本地 whisper-large-v3 + 能量 VAD，CPU 跑。

【#194 缺口】现在整套字幕的时间轴都来自 TTS **合成时的已知时长**：
`voice_service` 把每句 wav 的长度累加成 srt_rows。一旦声音不是本程序合成的——
外录人声、换配音、改台词后重配、剪映里换过的音轨——就没有任何对齐手段，只能重合成。

这一条补上"给一段音频，回一套逐句时间轴"：

  · 权重：本机已有 `openai/whisper-large-v3` 的 HF 快照（2.9 GB，transformers 格式），
    零下载、零联网；
  · 解释器：ComfyUI 的 .venv（有 torch）+ `.tts_deps`（transformers 4.49），
    主后端 venv 是 Py3.13 无 torch，跑不动 —— 走子进程，跟 kitten 一个套路；
  · 纯 CPU：实测 147 s 台词轨 43 s 跑完（**0.30 RTF**），不占显存、不排队。

三段处理（每一步都是踩坑换来的，细节见 `_asr_worker.py` 顶部注释）：
  1. **VAD 先切**：纯数字静音的段落直接喂 whisper 会吐"请不吝点赞订阅转发…"幻觉；
  2. **压缩打包**：whisper 每次前向固定吃 30 s 窗口，跟语音长短无关。台词轨语音只占
     24%，逐段调用等于算 24 次窗口；把语音段压进 ≤20 s 的块，整条只要 3 次；
  3. **句级还原**：chunk 在 packed 时间里按标点分句、按字权重摊时间，跨静音的地方
     按两段语音时长切字，最后映射回原始时间轴。

验收（ep12 台词轨，19 行 TTS 字幕）：
  · 与音轨真实能量起点比：20 句 |误差| 均值 **0.05 s**、最大 0.29 s；
  · 与 TTS 时间戳 SRT 比：相似度均值 0.95，起点偏移恒为 **+2.72 s**（σ 0.43）——
    这是两条时间轴整体错位（那版 SRT 出自更早的剪法），不是对齐误差，用 `offset`
    参数可以整体平移回去。
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # backend/
WORKER = Path(__file__).with_name("_asr_worker.py")

PYTHON = os.environ.get(
    "ASR_PYTHON",
    r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe")
DEPS = os.environ.get("ASR_DEPS", r"D:\WFMJ\drama-studio\.tts_deps")
MODEL = os.environ.get(
    "ASR_MODEL",
    r"C:\Users\xuanc\.cache\huggingface\hub\models--openai--whisper-large-v3"
    r"\snapshots\06f233fe06e710322aca913c1bc4249a0d71fce1")

_lock = asyncio.Lock()
_proc: asyncio.subprocess.Process | None = None
_ready: dict = {}


def available() -> tuple[bool, str]:
    missing = []
    if not Path(PYTHON).exists():
        missing.append(f"解释器 {PYTHON}")
    if not Path(DEPS, "transformers").is_dir():
        missing.append(f"依赖目录 {DEPS}")
    if not Path(MODEL, "model.safetensors").exists():
        missing.append(f"模型 {MODEL}")
    if missing:
        return False, "缺：" + "；".join(missing)
    return True, "ok"


async def _spawn() -> asyncio.subprocess.Process:
    global _proc, _ready
    ok, why = available()
    if not ok:
        raise RuntimeError("ASR 不可用：" + why)
    env = dict(os.environ)
    env["PYTHONPATH"] = DEPS
    env["TTS_DEPS"] = DEPS
    env["ASR_MODEL"] = MODEL
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["HF_ENDPOINT"] = "https://hf-mirror.com"
    env["HF_HUB_OFFLINE"] = "1"          # 全本地：连 hf-mirror 都不需要
    env["DS_PARENT_PID"] = str(os.getpid())   # 父进程被硬杀时子进程自己退
    proc = await asyncio.create_subprocess_exec(
        PYTHON, str(WORKER),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env, cwd=str(ROOT))
    line = await asyncio.wait_for(proc.stdout.readline(), timeout=600)
    info = json.loads(line.decode("utf-8", "ignore") or "{}")
    if not info.get("ready"):
        proc.kill()
        raise RuntimeError("ASR 起不来：" + str(info.get("err") or info)[:400])
    _proc, _ready = proc, info
    return proc


async def _ensure() -> asyncio.subprocess.Process:
    global _proc
    if _proc is None or _proc.returncode is not None:
        _proc = None
        await _spawn()
    return _proc


async def warmup() -> dict:
    async with _lock:
        await _ensure()
    return {"ok": True, **_ready}


async def transcribe(audio: str | Path, language: str = "zh",
                     max_line: int = 18) -> dict:
    """一段音频 → {segments:[{t0,t1,text}], duration, vad_regions, ...}。"""
    audio = Path(audio)
    if not audio.is_file():
        raise RuntimeError(f"音频不存在：{audio}")
    async with _lock:
        proc = await _ensure()
        job = {"cmd": "transcribe", "audio": str(audio),
               "language": language or "zh", "max_line": int(max_line)}
        proc.stdin.write((json.dumps(job, ensure_ascii=False) + "\n").encode("utf-8"))
        await proc.stdin.drain()
        # 0.30 RTF 是实测均值；给 4 倍余量，超长音频（>10 min）另算
        wait = 300 + 1200
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=wait)
        res = json.loads(line.decode("utf-8", "ignore") or "{}")
    if not res.get("ok"):
        if proc.returncode is not None:
            globals()["_proc"] = None
        raise RuntimeError("ASR 失败：" + str(res.get("err"))[:400])
    return res


def _ts(sec: float) -> str:
    """与 voice_service._srt_ts 同格式（00:00:00,000），保证能直接复用现有字幕渲染。"""
    sec = max(0.0, float(sec))
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = int(sec % 60)
    ms = int(round((sec - int(sec)) * 1000))
    if ms >= 1000:
        s, ms = s + 1, 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(segments: list[dict], offset: float = 0.0) -> str:
    rows = []
    for i, s in enumerate(segments, 1):
        a = max(0.0, float(s["t0"]) + offset)
        b = max(a + 0.25, float(s["t1"]) + offset)
        rows.append(f"{i}\n{_ts(a)} --> {_ts(b)}\n{s['text']}\n\n")
    return "".join(rows)


async def run_align(db, task, params: dict) -> dict:
    """任务入口：把一段音轨对齐成 SRT（不改原字幕，落 `<stem>_asr.srt`）。"""
    from ..scheduler.queue import update_progress

    src = Path(params.get("audio_path") or "")
    if not src.is_file():
        raise RuntimeError(f"音频不存在：{src}")
    update_progress(db, task, 0.1, f"载入 whisper-large-v3（{src.name}）…")
    t0 = time.time()
    res = await transcribe(src, params.get("language") or "zh",
                           int(params.get("max_line") or 18))
    dur = float(res.get("duration") or 0)
    update_progress(db, task, 0.85,
                    f"识别完成（{len(res['segments'])} 句，{dur:.0f}s 音频用 "
                    f"{res.get('gen_s')}s，RTF {res.get('rtf')}）")

    offset = float(params.get("offset") or 0)
    out = Path(params.get("out_path") or "") if params.get("out_path") else \
        src.with_name(f"{src.stem}_asr.srt")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(to_srt(res["segments"], offset), encoding="utf-8")
    update_progress(db, task, 1.0, f"已写 {out.name}（{len(res['segments'])} 行）")
    return {"srt": str(out), "segments": res["segments"], "duration": dur,
            "vad_regions": res.get("vad_regions"), "packs": res.get("packs"),
            "speech_ratio": res.get("speech_ratio"),
            "rtf": res.get("rtf"), "elapsed": round(time.time() - t0, 1),
            "offset": offset, "language": params.get("language") or "zh",
            "local_only": True}


async def shutdown() -> None:
    global _proc
    if _proc and _proc.returncode is None:
        try:
            _proc.stdin.write(b'{"cmd":"quit"}\n')
            await _proc.stdin.drain()
            await asyncio.wait_for(_proc.wait(), timeout=10)
        except Exception:
            try:
                _proc.kill()
            except Exception:
                pass
    _proc = None