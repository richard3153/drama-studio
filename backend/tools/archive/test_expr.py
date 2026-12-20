"""单测表情格：以现有三视图正面格裁出面部特写 → img2img 出 8 表情。

用法：python _test_expr.py [denoise] [front图片名]
产物：data/projects/6/assets/p6_board_heads_*.png（可被 _rebuild_board.py 取用）
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402
from app.services import asset_service as A  # noqa: E402

UNET = "qwen_image_2.1_int8_convrot.safetensors"
SLOTS = {
    "identity": "male, 30s, bus driver", "ethnicity": "chinese",
    "face": "pale skin, small scar above left eyebrow",
    "hair": "messy black short cut",
    "clothing": "dark grey uniform shirt, black trousers, non-slip driving shoes",
}


async def main():
    denoise = float(sys.argv[1]) if len(sys.argv) > 1 else A.EXPR_DENOISE
    front_name = sys.argv[2] if len(sys.argv) > 2 else "p6_board_front_20261212.png"
    root = ASSETS_ROOT / "6" / "assets"
    front = root / front_name
    if not front.exists():
        cands = sorted(root.glob("p6_board_front_*.png"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        if not cands:
            raise SystemExit("找不到正面格")
        front = cands[0]
    print("front:", front.name)

    face_sq, face_board = A._face_from_front(front)
    face_board.save(root / "expr_face_src.png")     # 供肉眼比对"基准脸"
    A.EXPR_DENOISE = denoise
    comfy = ComfyUIAdapter()
    A.BASE_NEG = f"{A.NEGATIVE}, {A.CHAR_VIEW_NEG}, two people, multiple figures, collage, " \
                 f"panel grid, text, letters, chinese characters, watermark, headless body"
    neg = f"{A.BASE_NEG}, {A.BOARD_HEAD_NEG}"
    out = await A._heads_from_face(comfy, face_sq, SLOTS, "anime_2d", root, 20261214, 6, neg, UNET)
    await comfy.free_memory()
    print("heads:", out)


if __name__ == "__main__":
    asyncio.run(main())