"""Kitten-TTS-2 语音合成服务（20+ 语种，含简体中文）——替代 IndexTTS-2 的中文档。

为什么换：
IndexTTS-2 走 CUDA、加载 ~40s、和渲染抢显存，中文发音还带轻微外腔；Kitten-TTS-2 是
1.7B 的语音语言模型 + meanflow 声码器，CPU 就能跑，24kHz，支持 5–30s 零样本克隆，
中文/日英混排都过它自己的文本前端，不依赖 espeak。

设计（与 indextts_service 同构）
- 常驻子进程：模型加载十几秒到几分钟，逐句重启不可接受 → 首次用时拉起，逐句复用。
- 独立解释器：kittenml 要 transformers 5.x，IndexTTS-2 要 4.49，两套依赖互斥，
  所以依赖放在 `.kitten_deps`，用 PYTHONPATH 隔离；torch 复用 ComfyUI 的 .venv。
- 全本地：权重是本地目录（HF 缓存布局的快照目录），声码器权重也是本地文件，
  进程内把 hf_hub_download 打桩成本地路径，运行期零联网。
- 单进程串行：一把 asyncio 锁。

环境变量（都可覆盖，默认按本机实际布局）
  KITTEN_PYTHON   ComfyUI 的 .venv\\Scripts\\python.exe
  KITTEN_DEPS     kittenml 及其依赖目录
  KITTEN_MODEL    模型仓库目录（内含 config.json / lm / voices / speaker）
  KITTEN_DECODER  s3gen_meanflow.safetensors（声码器）
  KITTEN_DEVICE   cpu | cuda（默认 cpu：不占显存，不和渲染抢卡）
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]          # backend/
WORKER = Path(__file__).with_name("_kitten_worker.py")

PYTHON = os.environ.get(
    "KITTEN_PYTHON",
    r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe")
DEPS = os.environ.get("KITTEN_DEPS", r"D:\WFMJ\drama-studio\.kitten_deps")
MODEL = os.environ.get(
    "KITTEN_MODEL",
    r"D:\WFMJ\drama-studio\models\kitten\models--KittenML--kitten-tts-2"
    r"\snapshots\c93cb7c271baa51d9ae8204d5277988906f235a2")
DECODER = os.environ.get(
    "KITTEN_DECODER", r"D:\WFMJ\drama-studio\models\kitten\s3gen_meanflow.safetensors")
DEVICE = os.environ.get("KITTEN_DEVICE", "cpu")
# 参考上下文（in-context 参考音频）默认关：实测开着会把一句中文压到 0.2–1 s 且先吐文本；
# 关掉后靠说话人嵌入定音色，时长正常。要试原汁原味就置 KITTEN_REF_PROMPT=1。
REF_PROMPT = os.environ.get("KITTEN_REF_PROMPT", "0") == "1"

AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
_CJK = re.compile(r"[\u4e00-\u9fff]")

_lock = asyncio.Lock()
_spawn_lock = asyncio.Lock()   # 防止两个请求同时拉起两份 1.7B 模型（一份约 3 GB 内存）
_proc: asyncio.subprocess.Process | None = None
_ready_info: dict = {}


def available() -> tuple[bool, str]:
    """解释器 / 依赖 / 模型目录 / 声码器 四样齐了才算就绪。"""
    missing = []
    if not Path(PYTHON).exists():
        missing.append(f"解释器 {PYTHON}")
    if not Path(DEPS, "kittenml").is_dir():
        missing.append(f"依赖目录 {DEPS}")
    if not Path(MODEL, "config.json").exists():
        missing.append(f"模型 {MODEL}")
    if not Path(DECODER).exists():
        missing.append(f"声码器 {DECODER}")
    if missing:
        return False, "缺：" + "；".join(missing)
    return True, "ok"


def loaded() -> bool:
    """子进程是否已经在跑（真加载过模型）。查询状态别为了这个去 warmup。"""
    return _proc is not None and _proc.returncode is None


def cached_voices() -> list[str]:
    """已经问过 worker 拿到的音色名；没有就让调用方显示"未加载"而不是去建模。"""
    return list(_voices)


def is_reference_voice(voice: str) -> bool:
    """voice 是本机参考音频文件（音色库里加入的条目就是这种）→ 走克隆。"""
    if not voice:
        return False
    p = Path(voice)
    return p.suffix.lower() in AUDIO_EXT and p.exists()


def wants_chinese(text: str) -> bool:
    """文本里有没有汉字——决定这条台词归 kitten 还是 IndexTTS-2。"""
    return bool(_CJK.search(text or ""))


def _is_builtin(voice: str) -> bool:
    """`kitten:196_xianxia_master_zh` 这种写法直指内置音色（含各地口音/角色音）。"""
    return (voice or "").lower().startswith("kitten:")


async def _spawn() -> asyncio.subprocess.Process:
    global _proc, _ready_info
    async with _spawn_lock:
        if _proc is not None and _proc.returncode is None:
            return _proc
        ok, why = available()
        if not ok:
            raise RuntimeError("Kitten-TTS 不可用：" + why)
        env = dict(os.environ)
        env["KITTEN_DEPS"] = DEPS
        env["KITTEN_MODEL"] = MODEL
        env["KITTEN_DECODER"] = DECODER
        env["KITTEN_DEVICE"] = DEVICE
        env["PYTHONPATH"] = DEPS
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env["HF_ENDPOINT"] = "https://hf-mirror.com"
        env["HF_HUB_DISABLE_XET"] = "1"
        env["DS_PARENT_PID"] = str(os.getpid())   # 父进程被硬杀时子进程自己退
        proc = await asyncio.create_subprocess_exec(
            PYTHON, str(WORKER),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env=env, cwd=str(ROOT))
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), timeout=900)
        except BaseException:
            try:
                proc.kill()
            except Exception:
                pass
            raise
        info = json.loads(line.decode("utf-8", "ignore") or "{}")
        if not info.get("ready"):
            proc.kill()
            raise RuntimeError("Kitten-TTS 起不来：" + str(info.get("err") or info)[:400])
        _proc, _ready_info = proc, info
        return proc


async def _ensure() -> asyncio.subprocess.Process:
    global _proc
    if _proc is None or _proc.returncode is not None:
        _proc = None
        await _spawn()
    return _proc


async def warmup() -> dict:
    """预热：第一次配音前调用，把十几秒的加载挪到后台。"""
    async with _lock:
        await _ensure()
    return {"ok": True, **_ready_info}


_voices: list[str] = []


async def list_voices() -> list[str]:
    """内置音色名清单（115+ 条，中文有 zh_chinese / 192_news_cctv_zh / 196_xianxia_master_zh 等）。"""
    global _voices
    if _voices:
        return _voices
    async with _lock:
        proc = await _ensure()
        proc.stdin.write(b'{"cmd":"voices"}\n')
        await proc.stdin.drain()
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=300)
        res = json.loads(line.decode("utf-8", "ignore") or "{}")
        if res.get("ok"):
            _voices = list(res.get("voices") or [])
    return _voices


async def _synth_wav(text: str, out_wav: Path, ref: str | None = None,
                     voice: str | None = None, preset: str = "stable") -> dict:
    proc = await _ensure()
    job = {"text": text, "out": str(out_wav), "preset": preset,
           "ref_prompt": REF_PROMPT}
    if ref:
        job["ref"] = str(ref)
    else:
        job["voice"] = voice
    proc.stdin.write((json.dumps(job, ensure_ascii=False) + "\n").encode("utf-8"))
    await proc.stdin.drain()
    line = await asyncio.wait_for(proc.stdout.readline(), timeout=1800)
    res = json.loads(line.decode("utf-8", "ignore") or "{}")
    if not res.get("ok"):
        if proc.returncode is not None:
            globals()["_proc"] = None
        raise RuntimeError("Kitten-TTS 合成失败：" + str(res.get("err"))[:300])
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


async def synthesize(text: str, voice: str, out_path: Path, preset: str = "stable") -> dict:
    """用 voice（参考音频路径 / `kitten:内置音色名` / 内置音色名）念 text。"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ref, builtin = None, None
    if _is_builtin(voice):
        builtin = voice.split(":", 1)[1]
    elif is_reference_voice(voice):
        ref = voice
    else:
        builtin = voice or None
    async with _lock:
        if out_path.suffix.lower() == ".wav":
            return await _synth_wav(text, out_path, ref=ref, voice=builtin, preset=preset)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / "kitten.wav"
            res = await _synth_wav(text, tmp, ref=ref, voice=builtin, preset=preset)
            if not _to_mp3(tmp, out_path):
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