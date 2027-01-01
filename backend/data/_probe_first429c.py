"""#429c 首帧主通道提速探针：qwen_image_2.1 int8 + 2.1 系列 turbo LoRA。

首帧生产通道（char_portrait_qwen.json）一直是 25 步 + NAG，848~832 竖图约 152s/张。
本机 loras 里有一批 Qwen-Image **2.1** 的少步蒸馏 LoRA，从没接到这条链路上。
这里只改「步数 / LoRA / NAG」，其余（底模、CLIP、VAE、分辨率、提示词、seed）全部锁死。

跑法：
  python backend/data/_probe_first429c.py base     # 25 步 + NAG（现状）
  python backend/data/_probe_first429c.py turbo4   # 4 步 + 2.1 turbo LoRA，摘 NAG
  python backend/data/_probe_first429c.py turbo8   # 8 步同上
  python backend/data/_probe_first429c.py all
每档跑两张：第一张=冷（含权重 stage），第二张=热（稳态）。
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
PREFIX = "probe_qwen/first429c"

# 与生产首帧同一族的口径（古装仙侠、游戏 CG 风、男生特写）
POS = (
    "game CG cinematic still, ancient Chinese xianxia drama, a young male cultivator "
    "in pale blue hanfu robe, long black hair half tied, looking down, "
    "soft rim light from the left, shallow depth of field, grey stone wall background, "
    "detailed skin texture, high detail, 8k"
)
NEG = ("nsfw, lowres, text, watermark, jpeg artifacts, worst quality, blurry, deformed, "
       "extra fingers, bad hands")

TURBO_LORA = "qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors"

FIXED = {
    "1": {"class_type": "UNETLoader",
          "inputs": {"unet_name": "qwen_image_2.1_int8_convrot.safetensors",
                     "weight_dtype": "default"}},
    "2": {"class_type": "CLIPLoader",
          "inputs": {"clip_name": "qwen3vl_8b_int8_convrot.safetensors",
                     "type": "qwen_image", "device": "default"}},
    "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
    "4": {"class_type": "TextEncodeQwenImage21",
          "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": POS,
                     "negative_prompt": NEG, "resolution": 1024}},
    "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["3", 0]}},
    "7": {"class_type": "SaveImage", "inputs": {"images": ["6", 0], "filename_prefix": PREFIX}},
    "8": {"class_type": "EmptyLatentImage", "inputs": {"width": W, "height": H, "batch_size": 1}},
}


def build(kind: str, seed: int = SEED) -> dict:
    wf = {k: {"class_type": v["class_type"], "inputs": dict(v["inputs"])} for k, v in FIXED.items()}
    ks = {"seed": seed, "sampler_name": "euler", "scheduler": "simple",
          "denoise": 1.0, "positive": ["4", 0], "negative": ["4", 1],
          "latent_image": ["8", 0]}
    if kind == "base":
        wf["9"] = {"class_type": "NAGuidance",
                   "inputs": {"model": ["1", 0], "nag_scale": 4.0,
                              "nag_alpha": 0.5, "nag_tau": 2.0}}
        ks.update({"steps": 25, "cfg": 2.5, "model": ["9", 0]})
    elif kind in ("turbo4", "turbo8"):
        # 蒸馏档：LoRA 直挂 UNET，摘掉 NAG（cfg 1.0 时负向分支被绕过，NAG 无意义且拖速度）
        wf["30"] = {"class_type": "LoraLoaderModelOnly",
                    "inputs": {"model": ["1", 0], "lora_name": TURBO_LORA, "strength_model": 1.0}}
        ks.update({"steps": 4 if kind == "turbo4" else 8, "cfg": 1.0, "model": ["30", 0]})
    else:
        raise SystemExit(f"未知档位 {kind}")
    wf["5"] = {"class_type": "KSampler", "inputs": ks}
    return wf


async def run_one(kind: str, tag: str, comfy: ComfyUIAdapter, seed: int) -> float:
    t0 = time.time()
    outs = await comfy.run(build(kind, seed), filename_prefix=f"{PREFIX}_{kind}_{tag}",
                           save_root=OUT, timeout=1800)
    sec = time.time() - t0
    print(f"[{kind}/{tag}] seed={seed} {sec:.1f}s -> "
          f"{Path(outs[0]).name if outs else 'NONE'}", flush=True)
    return sec


async def main(kinds):
    OUT.mkdir(parents=True, exist_ok=True)
    comfy = ComfyUIAdapter()
    for kind in kinds:
        # 两张必须换 seed：ComfyUI 对完全相同的输入直接命中执行缓存（实测 warm 档 1.1s），
        # 那样的"热档"根本不是采样时间。
        await run_one(kind, "cold", comfy, SEED)
        await run_one(kind, "warm", comfy, SEED + 7)


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "all"
    kinds = ["base", "turbo4", "turbo8"] if arg == "all" else [arg]
    asyncio.run(main(kinds))
