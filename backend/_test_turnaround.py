"""单测：一次出「三视图整图」，再等分成三格。

Qwen 对 turnaround / three views 这类版式服从度好，且同一张图里三个角度
天然同脸、真转身 —— 比三次独立采样（三张不同的脸）+ img2img（转不动）都靠谱。
用法：python _test_turnaround.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from PIL import Image  # noqa: E402

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402
from app.style_presets import STYLE_PRESETS  # noqa: E402

STYLE = STYLE_PRESETS.get("anime_2d", {}).get("style_lock", "")

PROMPT = (
    "character turnaround sheet, three full body views of the SAME young man standing "
    "side by side in a row: leftmost is front view facing the camera, middle is side "
    "profile view facing left, rightmost is back view seen from behind; "
    "same short messy black hair, pale skin, small scar above left eyebrow, "
    "same dark grey short sleeve uniform shirt and black trousers and black shoes, "
    "arms relaxed at sides, empty hands, standing straight, "
    "plain light gray background, evenly spaced, no text, " + STYLE
)
NEG = ("different people in each view, three different men, different outfits, "
       "cropped head, cropped feet, text, letters, watermark, holding object, props")


async def main():
    comfy = ComfyUIAdapter()
    root = ASSETS_ROOT / "6" / "assets"
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
        "TextEncodeQwenImage21.prompt": PROMPT,
        "TextEncodeQwenImage21.negative_prompt": NEG,
        "EmptyLatentImage.width": 1216,
        "EmptyLatentImage.height": 832,
        "KSampler.seed": 777,
    })
    out = await comfy.run(wf, filename_prefix="drama_studio/turnaround_test",
                          save_root=root, timeout=600)
    print("out:", out[0])
    # 等分裁三格，方便判断每个角度是否成立
    src = Path(out[0])
    with Image.open(src) as im:
        im = im.convert("RGB")
        w, h = im.size
        for i, cn in enumerate(("front", "side", "back")):
            box = (int(w * i / 3), 0, int(w * (i + 1) / 3), h)
            im.crop(box).save(src.with_name(f"turnaround_cut_{cn}.png"))
    print("cut ok")


if __name__ == "__main__":
    asyncio.run(main())