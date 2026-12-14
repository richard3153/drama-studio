"""本地音色克隆服务（IndexTTS-2 · zero-shot）。

把本地音色库里的**任意一条真实录音**当参考音，直接给角色配音，无需训练、不联网。

设计要点
- 常驻子进程：模型加载 ~40s，逐句重启不可接受；进程只在第一次用时拉起，之后逐句复用。
- 独立解释器：ComfyUI 主环境 transformers 5.21 与 IndexTTS-2 不兼容（现场降级会把
  Qwen-Image / Qwen3-VL 质检一起弄挂），所以子进程用 `INDEXTTS_PYTHON` 起，transformers
  从 `.tts_deps` 取 4.49，torch 复用 ComfyUI 的 .venv。
- 单卡串行：一把 asyncio 锁，避免和渲染任务抢显存时互相踩。
- 产物：统一写 wav；上层要 mp3 时用 ffmpeg 转（成片混音按扩展名约定）。

环境变量（都可覆盖，默认按本机实际布局）
  INDEXTTS_PYTHON  ComfyUI 的 .venv\\Scripts\\python.exe
  INDEXTTS_DEPS    transformers 4.49 等隔离依赖目录
  INDEXTTS_NODE    Comfyui-Index-TTS2 节点目录（内含 indextts 包）
  INDEXTTS_MODEL   IndexTTS-2 权重目录
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # backend/
WORKER = Path(__file__).with_name("_indextts_worker.py")

PYTHON = os.environ.get(
    "INDEXTTS_PYTHON",
    r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe")
DEPS = os.environ.get("INDEXTTS_DEPS", r"D:\WFMJ\drama-studio\.tts_deps")
NODE = os.environ.get(
    "INDEXTTS_NODE",
    r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes\Comfyui-Index-TTS2")
MODEL = os.environ.get(
    "INDEXTTS_MODEL",
    r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models\TTS\IndexTTS-2")

AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}

_lock = asyncio.Lock()
_proc: asyncio.subprocess.Process | None = None
_ready_info: dict = {}


def available() -> tuple[bool, str]:
    """能不能用：解释器 / 依赖目录 / 节点目录 / 权重 四样齐了才算就绪。"""
    missing = []
    if not Path(PYTHON).exists():
        missing.append(f"解释器 {PYTHON}")
    if not Path(DEPS).is_dir():
        missing.append(f"依赖目录 {DEPS}")
    if not Path(NODE, "indextts", "infer_v2.py").exists():
        missing.append(f"节点目录 {NODE}")
    if not Path(MODEL, "config.yaml").exists():
        missing.append(f"权重 {MODEL}")
    if missing:
        return False, "缺：" + "；".join(missing)
    return True, "ok"


def is_reference_voice(voice: str) -> bool:
    """voice 是本机参考音频文件（音色库加入时就是这么写的）→ 走克隆；否则交给 HTTP 服务。"""
    if not voice:
        return False
    p = Path(voice)
    return p.suffix.lower() in AUDIO_EXT and p.exists()


async def _spawn() -> asyncio.subprocess.Process:
    global _proc, _ready_info
    ok, why = available()
    if not ok:
        raise RuntimeError("本地克隆不可用：" + why)
    env = dict(os.environ)
    env["INDEXTTS_DEPS"] = DEPS
    env["INDEXTTS_NODE"] = NODE
    env["INDEXTTS_MODEL"] = MODEL
    env["PYTHONPATH"] = DEPS
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    proc = await asyncio.create_subprocess_exec(
        PYTHON, str(WORKER),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, env=env, cwd=str(ROOT))
    line = await asyncio.wait_for(proc.stdout.readline(), timeout=600)
    info = json.loads(line.decode("utf-8", "ignore") or "{}")
    if not info.get("ready"):
        proc.kill()
        raise RuntimeError("IndexTTS-2 起不来：" + str(info.get("err") or info)[:400])
    _proc, _ready_info = proc, info
    return proc


async def _ensure() -> asyncio.subprocess.Process:
    global _proc
    if _proc is None or _proc.returncode is not None:
        _proc = None
        await _spawn()
    return _proc


async def warmup() -> dict:
    """预热（第一次配音前调用，把 40s 模型加载挪到后台）。"""
    async with _lock:
        await _ensure()
    return {"ok": True, **_ready_info}


async def _synth_wav(text: str, ref_audio: str, out_wav: Path) -> dict:
    proc = await _ensure()
    job = {"ref": str(ref_audio), "text": text, "out": str(out_wav)}
    proc.stdin.write((json.dumps(job, ensure_ascii=False) + "\n").encode("utf-8"))
    await proc.stdin.drain()
    line = await asyncio.wait_for(proc.stdout.readline(), timeout=900)
    res = json.loads(line.decode("utf-8", "ignore") or "{}")
    if not res.get("ok"):
        # 子进程可能已经崩了，下一次调用重新拉起
        if proc.returncode is not None:
            globals()["_proc"] = None
        raise RuntimeError("IndexTTS-2 合成失败：" + str(res.get("err"))[:300])
    return res


def _to_mp3(src: Path, dst: Path) -> bool:
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        exe = get_ffmpeg_exe()
    except Exception:
        exe = shutil.which("ffmpeg")
    if not exe:
        return False
    try:
        subprocess.run([exe, "-y", "-loglevel", "error", "-i", str(src),
                        "-codec:a", "libmp3lame", "-b:a", "128k", str(dst)],
                       check=True, timeout=180)
        return dst.exists() and dst.stat().st_size > 1000
    except Exception:
        return False


async def synthesize(text: str, ref_audio: str, out_path: Path) -> dict:
    """用 ref_audio 这个人的音色念 text，落到 out_path（.mp3 会自动转码）。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    async with _lock:
        if out_path.suffix.lower() == ".wav":
            res = await _synth_wav(text, ref_audio, out_path)
        else:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td) / "clone.wav"
                res = await _synth_wav(text, ref_audio, tmp)
                if not _to_mp3(tmp, out_path):
                    # 转码不可用时退化成直接给 wav（上层按真实后缀判 MIME）
                    alt = out_path.with_suffix(".wav")
                    shutil.copyfile(tmp, alt)
                    res = dict(res, out=str(alt), fallback="wav")
    return res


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