"""#429c 首帧主力通道（2511 编辑档）提速探针。

生产首帧在"参考图里有脸"时会切到 `char_qwen_edit_multi.json`（Qwen-Image-Edit 2511，
fp8，20 步 cfg 2.5），这是 P47 绝大多数首帧真正走的那条路。本机早有
`Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16`（锁脸已用它验证过 4 步与 25 步
像素均差 0.72/255），但首帧这条通道从没挂过。

这里只改步数 / cfg / LoRA，底模、CLIP、VAE、分辨率、参考图、提示词、seed 全部锁死。

  python backend/data/_probe_edit429c.py base
  python backend/data/_probe_edit429c.py l4
  python backend/data/_probe_edit429c.py l8
"""
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.comfyui_adapter import ComfyUIAdapter   # noqa: E402

W, H = 832, 1216
SEED = 20270101
OUT = Path("docs/img/_probe429c")
PREFIX = "probe_qwen/edit429c"
FACE = Path("backend/data/projects/47/assets/p47_portrait1_face_397551696.png")
LORA = "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"

# 生产口径：只借身份与服装，不抄构图（shot_service 里 #252 的原句）
POS = ("compose a brand new frame, the reference image supplies ONLY the identity and "
       "the outfit of the person in it: do not copy its framing, its crop, its camera "
       "distance, its pose or its background; game CG cinematic still, ancient Chinese "
       "xianxia drama, a young male cultivator in pale blue hanfu robe, long black hair "
       "half tied, standing in a grey stone courtyard, soft rim light from the left, "
       "shallow depth of field, detailed skin texture, 8k")
NEG = ("third person, extra character, duplicate person, cloned face, two copies of the "
       "same man, crowd, people in the background, blended clothing, merged outfits, "
       "collage, split panels, text, watermark, lowres, blurry, deformed, bad hands")

FIXED = {
    "1": {"class_type": "UNETLoader",
          "inputs": {"unet_name": "qwen_image_edit_2511_fp8_e4m3fn.safetensors",
                     "weight_dtype": "default"}},
    "2": {"class_type": "CLIPLoader",
          "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors",
                     "type": "qwen_image", "device": "default"}},
    "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
    "20": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": NEG}},
    "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["3", 0]}},
    "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": PREFIX}},
    "8": {"class_type": "EmptyLatentImage", "inputs": {"width": W, "height": H, "batch_size": 1}},
}


def build(kind: str, up_name: str, seed: int = SEED) -> dict:
    wf = {k: {"class_type": v["class_type"], "inputs": dict(v["inputs"])} for k, v in FIXED.items()}
    wf["10"] = {"class_type": "LoadImage", "inputs": {"image": up_name}}
    wf["4"] = {"class_type": "TextEncodeQwenImageEditPlus",
               "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": POS,
                          "image1": ["10", 0]}}
    wf["12"] = {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["20", 0]}}
    ks = {"seed": seed, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0,
          "positive": ["4", 0], "negative": ["12", 0], "latent_image": ["8", 0]}
    if kind == "base":
        ks.update({"steps": 20, "cfg": 2.5, "model": ["1", 0]})
    elif kind in ("l4", "l8"):
        wf["30"] = {"class_type": "LoraLoaderModelOnly",
                    "inputs": {"model": ["1", 0], "lora_name": LORA, "strength_model": 1.0}}
        ks.update({"steps": 4 if kind == "l4" else 8, "cfg": 1.0, "model": ["30", 0]})
    else:
        raise SystemExit(f"未知档位 {kind}")
    wf["5"] = {"class_type": "KSampler", "inputs": ks}
    return wf


async def main(kinds):
    OUT.mkdir(parents=True, exist_ok=True)
    comfy = ComfyUIAdapter()
    up = await comfy.upload_image(FACE)
    print("uploaded face ->", up, flush=True)
    for kind in kinds:
        for tag, seed in (("cold", SEED), ("warm", SEED + 7)):
            t0 = time.time()
            outs = await comfy.run(build(kind, up, seed),
                                   filename_prefix=f"{PREFIX}_{kind}_{tag}",
                                   save_root=OUT, timeout=1800)
            print(f"[{kind}/{tag}] seed={seed} {time.time() - t0:.1f}s -> "
                  f"{Path(outs[0]).name if outs else 'NONE'}", flush=True)


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "all"
    asyncio.run(main(["base", "l4", "l8"] if arg == "all" else [arg]))
