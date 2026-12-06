"""单测：Qwen img2img 能否在转身/改表情时守住同一张脸。

用法：python _test_qwen_i2i.py <输入图> <输出前缀>
一次跑两个任务：侧面（denoise 0.55）+ 表情（denoise 0.45）。
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402
from app.style_presets import STYLE_PRESETS  # noqa: E402

STYLE = STYLE_PRESETS.get("anime_2d", {}).get("style_lock", "")


async def main(src: str, prefix: str):
    comfy = ComfyUIAdapter()
    root = ASSETS_ROOT / "6" / "assets"
    name = await comfy.upload_image(src)

    jobs = [
        ("side", f"full body side profile view of the same man, facing left, 90 degree "
                 f"profile, standing straight, arms relaxed at sides, same grey uniform "
                 f"shirt and black trousers, plain light-gray backdrop, {STYLE}", 0.55),
        ("expr", f"head and shoulders of the same man, frowning angry expression, thick "
                 f"eyebrows pulled together, same hairstyle, plain beige background, "
                 f"{STYLE}", 0.45),
    ]
    for key, prompt, dn in jobs:
        wf = comfy.load_template("char_qwen_img2img.json")
        wf = comfy.apply_overrides(wf, {
            "LoadImage.image": name,
            "ImageScale.width": 832,
            "ImageScale.height": 1216,
            "TextEncodeQwenImage21.prompt": prompt,
            "KSampler.denoise": dn,
            "KSampler.seed": 12345,
        })
        out = await comfy.run(wf, filename_prefix=f"drama_studio/{prefix}_{key}",
                              save_root=root, timeout=600)
        print(key, "->", out[0] if out else "FAIL")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "i2i_test"))