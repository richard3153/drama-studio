"""单测：出「8 个表情头」一格（4 列 × 2 行），验证同脸、表情区分、无手。

提示词与负面全部取自生产代码（`_board_part_prompt` + `BOARD_HEAD_NEG`），
避免测试与线上漂移。产物可直接被 `_rebuild_board.py` 取用重拼。

用法：python _test_heads.py
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402
from app.services.asset_service import (  # noqa: E402
    BOARD_HEAD_NEG, NEGATIVE, _board_part_prompt,
)

SLOTS = {
    "identity": "male, 30s, bus driver", "ethnicity": "chinese",
    "face": "pale skin, small scar above left eyebrow",
    "hair": "messy black short cut",
    "clothing": "dark grey uniform shirt, black trousers, non-slip driving shoes",
    "accessories": "handheld tablet with glitching interface",
}
BASE_NEG = (f"{NEGATIVE}, two people, multiple figures, collage, panel grid, text, letters, "
            f"chinese characters, watermark, headless body, disembodied eyes, "
            f"floating facial features")


async def main():
    comfy = ComfyUIAdapter()
    root = ASSETS_ROOT / "6" / "assets"
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
        "TextEncodeQwenImage21.prompt": _board_part_prompt(SLOTS, "anime_2d", "heads"),
        "TextEncodeQwenImage21.negative_prompt": f"{BASE_NEG}, {BOARD_HEAD_NEG}",
        "EmptyLatentImage.width": 1216,
        "EmptyLatentImage.height": 832,
        "KSampler.seed": 8,
    })
    # 前缀带 p6_board_heads 才能被 _rebuild_board.py 当成「表情格最新一张」
    out = await comfy.run(wf, filename_prefix="drama_studio/p6_board_heads",
                          save_root=root, timeout=600)
    await comfy.free_memory()
    print("heads:", out[0])


if __name__ == "__main__":
    asyncio.run(main())