"""Kitten-TTS-2 常驻合成工（被 kitten_service 以子进程方式拉起，不要直接调用）。

为什么单独进程：
kittenml 依赖 huggingface_hub + transformers 5.x，和 IndexTTS-2 要求的 4.x 互斥，
放进后端主进程会把两边都污染。这里复用 ComfyUI 的 torch，其余依赖从 `.kitten_deps`
取，纯本地目录加载权重（不走 Hub）。

协议：stdout 只走 JSON（一行一条），库日志改道 stderr。
  启动就绪 → {"ready": true, "voices": n, "load_secs": 12.3}
  每个任务 → {"ok": true, "out": "...", "secs": 1.2, "dur": 3.4}
           → {"ok": false, "err": "..."}
输入：stdin 每行一个 JSON
  {"text": 台词, "ref": 参考音频(可选), "voice": 内置音色名(可选), "out": 输出wav,
   "preset": "stable|expressive"}
ref 与 voice 二选一；ref 优先（零样本克隆）。
"""
import json
import os
import sys
import time
import traceback


def watch_parent() -> None:
    """父进程被硬杀（taskkill / Stop-Process）时自己退出。

    父进程正常关闭会发 quit；但重启脚本是强杀，管道断开也不一定立刻感知（尤其正卡在
    一次长合成里）。常驻模型一份 1.7B，留着就是白占几 GB 内存——每 5 秒看一眼父进程。
    """
    ppid = int(os.environ.get("DS_PARENT_PID") or 0)
    if not ppid or os.name != "nt":
        return
    import ctypes
    import threading

    k32 = ctypes.windll.kernel32

    def alive(pid: int) -> bool:
        h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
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

DEPS = os.environ.get("KITTEN_DEPS", r"D:\WFMJ\drama-studio\.kitten_deps")
MODEL = os.environ.get(
    "KITTEN_MODEL",
    r"D:\WFMJ\drama-studio\models\kitten\models--KittenML--kitten-tts-2"
    r"\snapshots\c93cb7c271baa51d9ae8204d5277988906f235a2")
DECODER = os.environ.get(
    "KITTEN_DECODER", r"D:\WFMJ\drama-studio\models\kitten\s3gen_meanflow.safetensors")

# 协议通道：先复制一份干净 stdout，再把 fd 1 指向 stderr，库里的 print 不会污染协议
PROTO = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr

sys.path.insert(0, DEPS)
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


def emit(obj):
    PROTO.write(json.dumps(obj, ensure_ascii=False) + "\n")
    PROTO.flush()


def _patch_decoder():
    """s3gen 声码器权重改成读本地文件，彻底不碰 Hub。

    kittenml 的 S3Codec 里硬写 hf_hub_download(ResembleAI/chatterbox-turbo)，
    这里把它换成返回本地路径的实现（同 repo/同文件名才拦，其余照旧）。
    """
    import huggingface_hub
    import kittenml.kittentts2.vocoder as V

    orig = huggingface_hub.hf_hub_download

    def _local(repo_id=None, filename=None, *a, **kw):
        if repo_id == V.CHATTERBOX_REPO and filename == V.S3GEN_WEIGHTS:
            if os.path.exists(DECODER):
                return DECODER
        return orig(repo_id=repo_id, filename=filename, *a, **kw)

    V.hf_hub_download = _local


def main():
    import soundfile as sf

    watch_parent()
    _patch_decoder()
    from kittenml.get_model import KittenTTS

    t0 = time.time()
    if not os.path.exists(os.path.join(MODEL, "config.json")):
        emit({"ready": False, "err": f"模型缺 config.json：{MODEL}"})
        return
    dev = os.environ.get("KITTEN_DEVICE", "cpu")
    # 权重打包变体：packed（默认，ternary 910 MB）/ emb4（469 MB）/ full（3.3 GB）。
    # 三套是"同模型的等价打包"，但 packed 对中文只吐 4–6 个音频 token 就收尾，
    # 所以留了 KITTEN_WEIGHTS 让上层换包重试，不用改代码。
    _w = (os.environ.get("KITTEN_WEIGHTS") or "").strip() or None
    m = KittenTTS(MODEL, backend="torch", device=dev, weights=_w)
    names = []
    try:
        # available_voices 是 property，不是方法
        names = list(getattr(m, "available_voices", None) or [])
    except Exception:
        pass
    emit({"ready": True, "voices": len(names), "device": dev,
          "load_secs": round(time.time() - t0, 1)})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            job = json.loads(line)
        except Exception:
            emit({"ok": False, "err": "bad json"}); continue
        if job.get("cmd") == "quit":
            break
        if job.get("cmd") == "voices":
            emit({"ok": True, "voices": names}); continue
        try:
            out = job["out"]
            os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
            t1 = time.time()
            kw = {"preset": job.get("preset") or "stable"}
            # 实测：带 in-context 参考音频（近 300 token 前缀）时模型会先吐一串文本再进音频、
            # 40 来个 token 就收尾，中文只剩 0.2–1 s；关掉它靠 spk_proj 定音色反而稳。
            kw["use_reference_prompt"] = bool(job.get("ref_prompt"))
            # token 预算必须给上限：off-by-one 时不封顶会一直采样到 1000 token（实测 300 s+）
            kw["max_new_tokens"] = int(job.get("max_new_tokens") or 300)
            if job.get("seed") is not None:
                kw["advanced"] = {"seed": int(job["seed"])}
            if job.get("ref"):
                m.generate_to_file(job["text"], out, reference=job["ref"], **kw)
            else:
                m.generate_to_file(job["text"], out, voice=job.get("voice"), **kw)
            dur = 0.0
            try:
                info = sf.info(out)
                dur = round(info.frames / info.samplerate, 2)
            except Exception:
                pass
            emit({"ok": True, "out": out, "dur": dur,
                  "secs": round(time.time() - t1, 2),
                  "bytes": os.path.getsize(out) if os.path.exists(out) else 0})
        except Exception as e:
            emit({"ok": False, "err": f"{type(e).__name__}: {e}",
                  "tb": traceback.format_exc()[-600:]})


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        emit({"ready": False, "err": f"{type(e).__name__}: {e}"})
        sys.exit(1)