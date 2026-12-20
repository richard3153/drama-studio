"""单次诊断：同一 prompt 跑横图，确认分格是"竖构图"还是"prompt"引起。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402

PROMPT = ("modern TV anime, 3-tone cel shading, close-up, chen mo turns his head sharply, "
          "flickering emergency lights casting erratic shadows on face")
W, H = int(sys.argv[1]), int(sys.argv[2])


async def main():
    comfy = ComfyUIAdapter()
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
        "positive_text": PROMPT, "negative_text": "lowres, blurry",
        "EmptyLatentImage.width": W, "EmptyLatentImage.height": H,
        "KSampler.seed": 777,
        "UNETLoader.unet_name": "qwen_image_2.1_int8_convrot.safetensors",
    })
    out = await comfy.run(wf, filename_prefix=f"drama_studio/qdiag_{W}x{H}",
                          save_root=ASSETS_ROOT / "6" / "shots", timeout=600)
    print(out[0] if out else None)
    await comfy.free_memory()


asyncio.run(main())