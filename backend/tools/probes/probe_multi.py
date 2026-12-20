"""多人全景镜通道探针：绕过整条组装链，用一句干净提示词直接跑一次 Qwen T2I。

目的：把"提示词污染"和"底模能力"两个变量分开。同一句提示词若也画不出来，
说明不是组装逻辑的锅，得改提示词模板或换通道。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, '.')
from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402

PROMPT = (
    "modern TV anime, 3-tone cel shading, wide shot, interior of an old city bus at night, "
    "two men standing in the aisle, the driver in a dark grey uniform stands on the right "
    "closer to camera, a passenger in a dark coat stands on the left further back, "
    "empty seats and metal handrails, dim flickering ceiling lights, high contrast shadows"
)
NEG = "text, watermark, extra people, deformed limbs, close-up, portrait, comic panel, multiple panels"


async def main():
    comfy = ComfyUIAdapter()
    wf = comfy.load_template('char_portrait_qwen.json')
    over = {
        "positive_text": PROMPT,
        "negative_text": NEG,
        "EmptyLatentImage.width": 480,
        "EmptyLatentImage.height": 832,
        "KSampler.seed": 20261207,
        "KSampler.steps": 26,
        "KSampler.cfg": 4.0,
    }
    wf = comfy.apply_overrides(wf, over)
    out = await comfy.run(wf, filename_prefix="probe_multi", save_root=Path("data/projects/6/shots"),
                          timeout=900)
    print(out)


asyncio.run(main())