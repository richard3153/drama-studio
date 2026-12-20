"""单测：只出「随身道具」一格，验证把工牌改成 blank surface 之后伪字是否消失。

用法：python _test_props.py
产物：data/projects/6/assets/p6_board_props_<seed>.png
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402
from app.services.asset_service import NEGATIVE, _board_part_prompt  # noqa: E402

SLOTS = {
    "identity": "male, 30s, bus driver", "ethnicity": "chinese",
    "face": "pale skin, small scar above left eyebrow",
    "hair": "messy black short cut",
    "clothing": "dark grey uniform shirt, black trousers, non-slip driving shoes",
    "accessories": "handheld tablet with glitching interface",
}
# 静物格负面：BASE_NEG + 这组"文字/人体"排除
NEG = ("hands, face, portrait, person, mannequin, body parts, shoes, boots, feet, "
       "tablet, phone, screen, eye, eyeball, iris, pupil, "
       "text, letters, words, numbers, printed characters, handwriting, "
       "label, logo, poster, document, barcode")


async def main():
    comfy = ComfyUIAdapter()
    root = ASSETS_ROOT / "6" / "assets"
    prompt = _board_part_prompt(SLOTS, "anime_2d", "props")
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
        "TextEncodeQwenImage21.prompt": prompt,
        "TextEncodeQwenImage21.negative_prompt": f"{NEGATIVE}, {NEG}",
        "EmptyLatentImage.width": 768,
        "EmptyLatentImage.height": 768,
        "KSampler.seed": 20261208,
    })
    out = await comfy.run(wf, filename_prefix="drama_studio/p6_board_props",
                          save_root=root, timeout=600)
    await comfy.free_memory()
    print("props:", out[0])


if __name__ == "__main__":
    asyncio.run(main())