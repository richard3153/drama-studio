"""定位 Qwen 竖屏分格退化：同一句提示词跑多个竖屏尺寸。"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402

UNET = "qwen_image_2.1_int8_convrot.safetensors"
PROMPT = ("modern TV anime, 3-tone cel shading, close-up, chen mo turns his head sharply, "
          "flickering emergency lights casting erratic shadows on face")
SIZES = [(768, 1344), (832, 1216), (512, 896)]


async def main():
    root = ASSETS_ROOT / "6" / "shots"
    comfy = ComfyUIAdapter()
    for w, h in SIZES:
        wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
            "positive_text": PROMPT, "negative_text": "lowres, blurry",
            "EmptyLatentImage.width": w, "EmptyLatentImage.height": h,
            "KSampler.seed": 777,
            "UNETLoader.unet_name": UNET,
        })
        try:
            out = await comfy.run(wf, filename_prefix=f"drama_studio/qvert_{w}x{h}",
                                  save_root=root, timeout=600)
            print(f"{w}x{h}:", out[0] if out else None)
        except Exception as e:
            print(f"{w}x{h} failed:", e)
    await comfy.free_memory()


if __name__ == "__main__":
    asyncio.run(main())