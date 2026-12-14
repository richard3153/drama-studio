"""IndexTTS-2 常驻克隆工（被 indextts_service 以子进程方式拉起，不要直接调用）。

为什么单独起进程：
ComfyUI 主环境是 transformers 5.21，而 IndexTTS-2 / Qwen3-TTS 的节点与代码都还停在 4.x
（实测报 `LlamaConfig accepts only keyword arguments` / `Qwen3TTSTokenizerV2Encoder has no setter`），
在 ComfyUI 里现场降级会把 Qwen-Image、Qwen3-VL(质检) 一起弄挂。所以把 TTS 拆成独立进程：
复用 ComfyUI 的 torch，但 transformers 等依赖从 `.tts_deps` 里取 4.49，互不干扰。

协议：stdout 只走 JSON（一行一条），库的日志全部改道 stderr。
  启动就绪 → {"ready": true, ...}
  每个任务 → {"ok": true, "out": "...", "secs": 1.2}  /  {"ok": false, "err": "..."}
输入：stdin 每行一个 JSON {"ref": 参考音频, "text": 文本, "out": 输出wav}
"""
import json
import os
import sys
import time
import traceback

DEPS = os.environ.get("INDEXTTS_DEPS", r"D:\WFMJ\drama-studio\.tts_deps")
NODE = os.environ.get(
    "INDEXTTS_NODE",
    r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes\Comfyui-Index-TTS2")
MODEL_DIR = os.environ.get(
    "INDEXTTS_MODEL",
    r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models\TTS\IndexTTS-2")

# 协议通道：先复制一份干净 stdout，再把 fd 1 指向 stderr，库里的 print 就不会污染协议
PROTO = os.fdopen(os.dup(1), "w", encoding="utf-8", buffering=1)
sys.stdout = sys.stderr

sys.path.insert(0, DEPS)
sys.path.insert(0, NODE)


def emit(obj):
    PROTO.write(json.dumps(obj, ensure_ascii=False) + "\n")
    PROTO.flush()


def main():
    import torchaudio
    import soundfile as sf

    def _save(path, tensor, sr, **kw):
        arr = tensor.detach().cpu().numpy()
        if arr.dtype.name != "int16":
            arr = (arr * 32767).clip(-32768, 32767).astype("int16")
        sf.write(str(path), arr.T if arr.ndim > 1 else arr, int(sr))

    torchaudio.save = _save          # torchaudio 2.11 要 torchcodec，改用 soundfile

    from indextts.infer_v2 import IndexTTS2

    t0 = time.time()
    cfg = os.path.join(MODEL_DIR, "config.yaml")
    if not os.path.exists(cfg):
        emit({"ready": False, "err": f"模型缺 config.yaml：{cfg}"})
        return
    tts = IndexTTS2(cfg_path=cfg, model_dir=MODEL_DIR, use_fp16=True, device="cuda:0",
                    use_cuda_kernel=False)
    emit({"ready": True, "load_secs": round(time.time() - t0, 1)})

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
        try:
            out = job["out"]
            os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
            t1 = time.time()
            tts.infer(spk_audio_prompt=job["ref"], text=job["text"],
                      output_path=out, verbose=False)
            emit({"ok": True, "out": out, "secs": round(time.time() - t1, 2),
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