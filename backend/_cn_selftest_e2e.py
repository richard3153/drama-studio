"""SDXL ControlNet 端到端自测：预处理 → ControlNet → 出图（2026-12-06）。

上一版 `_cn_selftest.py` 只验证"模型能被加载"，但 openpose 必须先把画面转成骨架图才有意义
（直接拿原图当 hint 会出乱构图）。本脚本走完整链路：

    LoadImage → OpenposePreprocessor / DepthAnything_V2 → ControlNetApplyAdvanced → KSampler → SaveImage

顺便把预处理产物也存下来，方便肉眼核对骨架/深度图对不对。

跑法：python _cn_selftest_e2e.py openpose|depth
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402

CKPT = "RealVisXL_V5.0_fp16.safetensors"
HINT = r"D:\WFMJ\drama-studio\backend\data\projects\4\shots\p4_s10_first_00013_.png"
PROMPT = ("cinematic film still, medium shot, three people in a hospital room doorway, "
          "a black man in black suit seen from behind on the left, "
          "a young nurse in white uniform seen from behind in the center, "
          "a white man in black suit and tie facing camera on the right, "
          "hospital corridor, fluorescent light, teal and orange grading")
NEG = "lowres, blurry, watermark, text"


def wf_openpose(hint: str, cn: str):
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CKPT}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": PROMPT, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": NEG, "clip": ["1", 1]}},
        "4": {"class_type": "LoadImage", "inputs": {"image": hint}},
        "5": {"class_type": "ControlNetLoader", "inputs": {"control_net_name": cn}},
        "11": {"class_type": "OpenposePreprocessor",
               "inputs": {"image": ["4", 0], "detect_hand": "enable",
                          "detect_body": "enable", "detect_face": "enable",
                          "resolution": 1024}},
        "12": {"class_type": "SaveImage",
               "inputs": {"images": ["11", 0], "filename_prefix": "drama_studio/cn_pose_hint"}},
        "6": {"class_type": "ControlNetApplyAdvanced",
              "inputs": {"positive": ["2", 0], "negative": ["3", 0], "control_net": ["5", 0],
                         "image": ["11", 0], "strength": 0.75,
                         "start_percent": 0.0, "end_percent": 0.85}},
        "7": {"class_type": "EmptyLatentImage",
              "inputs": {"width": 832, "height": 468, "batch_size": 1}},
        "8": {"class_type": "KSampler",
              "inputs": {"model": ["1", 0], "positive": ["6", 0], "negative": ["6", 1],
                         "latent_image": ["7", 0], "seed": 777, "steps": 14, "cfg": 5.0,
                         "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["1", 2]}},
        "10": {"class_type": "SaveImage",
               "inputs": {"images": ["9", 0], "filename_prefix": "drama_studio/cn_e2e_pose"}},
    }


def wf_depth(hint: str, cn: str):
    wf = wf_openpose(hint, cn)
    wf["11"] = {"class_type": "DepthAnything_V2",
                "inputs": {"image": ["4", 0], "ckpt_name": "depth_anything_v2_vitl.pth",
                           "resolution": 832}}
    wf["12"]["inputs"]["filename_prefix"] = "drama_studio/cn_depth_hint"
    wf["10"]["inputs"]["filename_prefix"] = "drama_studio/cn_e2e_depth"
    return wf


async def main():
    kind = (sys.argv[1] if len(sys.argv) > 1 else "openpose").lower()
    if kind == "openpose":
        builder, cn = wf_openpose, "controlnet-openpose-sdxl.safetensors"
    elif kind == "depth":
        builder, cn = wf_depth, "controlnet-depth-sdxl.safetensors"
    else:
        print("用法：python _cn_selftest_e2e.py openpose|depth")
        return
    comfy = ComfyUIAdapter()
    name = await comfy.upload_image(HINT)
    t0 = time.time()
    out = await comfy.run(builder(name, cn), filename_prefix=f"drama_studio/cn_e2e_{kind}",
                          timeout=1200)
    print(f"[{kind}] ✅ {time.time()-t0:.0f}s → {out}")


if __name__ == "__main__":
    asyncio.run(main())