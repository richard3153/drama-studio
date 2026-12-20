"""SDXL ControlNet 落地自测（2026-12-06）。

目的只有一个：确认刚下到的两个 diffusers 单文件 ControlNet 能被本机 ComfyUI 真正加载并推理，
顺便量一下 8G 显存跑 "SDXL 底模 + ControlNet" 的耗时/是否 OOM —— 这是把多人镜改成
"构图由 ControlNet 钉死、身份交给 IPAdapter" 之前必须确认的前提。

跑法：
    python _cn_selftest.py            # 两个都测
    python _cn_selftest.py depth      # 只测一个
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402

CKPT = "RealVisXL_V5.0_fp16.safetensors"
MODELS = {
    "depth": "controlnet-depth-sdxl.safetensors",
    "openpose": "controlnet-openpose-sdxl.safetensors",
}
# 提示图随便拿一张镜头首帧当 hint（depth 对任意图都能吃；openpose 吃真人骨架图才准，
# 但这里只验证"能不能加载+跑通"，构图质量不在自测范围）
HINT = r"D:\WFMJ\drama-studio\backend\data\projects\4\shots\p4_s10_first_00013_.png"


def build(prompt: str, hint_name: str, cn_name: str, w=832, h=468, steps=8, seed=12345):
    return {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CKPT}},
        "2": {"class_type": "CLIPTextEncode",
              "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode",
              "inputs": {"text": "lowres, blurry, watermark, text", "clip": ["1", 1]}},
        "4": {"class_type": "LoadImage", "inputs": {"image": hint_name}},
        "5": {"class_type": "ControlNetLoader", "inputs": {"control_net_name": cn_name}},
        "6": {"class_type": "ControlNetApplyAdvanced",
              "inputs": {"positive": ["2", 0], "negative": ["3", 0], "control_net": ["5", 0],
                         "image": ["4", 0], "strength": 0.8,
                         "start_percent": 0.0, "end_percent": 1.0}},
        "7": {"class_type": "EmptyLatentImage",
              "inputs": {"width": w, "height": h, "batch_size": 1}},
        "8": {"class_type": "KSampler",
              "inputs": {"model": ["1", 0], "positive": ["6", 0], "negative": ["6", 1],
                         "latent_image": ["7", 0], "seed": seed, "steps": steps, "cfg": 5.0,
                         "sampler_name": "dpmpp_2m", "scheduler": "karras", "denoise": 1.0}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["1", 2]}},
        "10": {"class_type": "SaveImage",
               "inputs": {"images": ["9", 0], "filename_prefix": "drama_studio/cn_selftest"}},
    }


async def run_one(comfy: ComfyUIAdapter, kind: str):
    cn = MODELS[kind]
    name = await comfy.upload_image(HINT)
    wf = build("cinematic film still, medium shot, three people in a hospital room, "
               "two men in black suits, one nurse in white uniform",
               name, cn)
    t0 = time.time()
    try:
        out = await comfy.run(wf, filename_prefix=f"drama_studio/cn_selftest_{kind}",
                              timeout=900)
        dt = time.time() - t0
        print(f"[{kind}] ✅ 跑通 {dt:.0f}s → {out}")
        return True
    except Exception as e:
        dt = time.time() - t0
        print(f"[{kind}] ❌ 失败 {dt:.0f}s：{repr(e)[:400]}")
        return False


async def main():
    kinds = sys.argv[1:] or list(MODELS)
    comfy = ComfyUIAdapter()
    ok = {}
    for k in kinds:
        if k not in MODELS:
            print(f"未知 {k}，可选 {list(MODELS)}")
            continue
        ok[k] = await run_one(comfy, k)
    print("\n结果：", json.dumps(ok, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main())