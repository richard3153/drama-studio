"""单测单个设计板分格（outfit / detail / props / heads），提示词与负面全部取自生产代码。

用法：python _test_part.py <part> [seed]
产物：data/projects/6/assets/p6_board_<part>_<n>.png（可直接被 _rebuild_board.py 取用）
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402
from app.services.asset_service import (  # noqa: E402
    BOARD_HEAD_NEG, BOARD_OBJ_NEG, BOARD_OUTFIT_NEG, NEGATIVE, _board_part_prompt,
)

SLOTS = {
    "identity": "male, 30s, bus driver", "ethnicity": "chinese",
    "face": "pale skin, small scar above left eyebrow",
    "hair": "messy black short cut",
    "clothing": "dark grey uniform shirt, black trousers, non-slip driving shoes",
    "accessories": "handheld tablet with glitching interface",
}
SIZES = {"outfit": (960, 640), "detail": (768, 768), "props": (768, 768), "heads": (1216, 832)}
BASE_NEG = (f"{NEGATIVE}, two people, multiple figures, collage, panel grid, text, letters, "
            f"chinese characters, watermark, headless body, disembodied eyes, "
            f"floating facial features")


async def main():
    part = sys.argv[1] if len(sys.argv) > 1 else "outfit"
    seed = int(sys.argv[2]) if len(sys.argv) > 2 else 20261213
    if part not in SIZES:
        raise SystemExit(f"part 只能是 {list(SIZES)}")
    if part == "heads":
        neg_extra = BOARD_HEAD_NEG
    elif part == "outfit":
        neg_extra = BOARD_OUTFIT_NEG
    else:
        neg_extra = BOARD_OBJ_NEG
    comfy = ComfyUIAdapter()
    root = ASSETS_ROOT / "6" / "assets"
    w, h = SIZES[part]
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
        "TextEncodeQwenImage21.prompt": _board_part_prompt(SLOTS, "anime_2d", part),
        "TextEncodeQwenImage21.negative_prompt": f"{BASE_NEG}, {neg_extra}",
        "EmptyLatentImage.width": w,
        "EmptyLatentImage.height": h,
        "KSampler.seed": seed,
    })
    out = await comfy.run(wf, filename_prefix=f"drama_studio/p6_board_{part}",
                          save_root=root, timeout=600)
    await comfy.free_memory()
    print(f"{part}:", out[0])


if __name__ == "__main__":
    asyncio.run(main())