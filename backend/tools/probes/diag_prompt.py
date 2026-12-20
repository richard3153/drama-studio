"""单变量诊断：同一尺寸 784×1344 下，逐个剥掉提示词块，定位"竖屏三格"的真凶。

用法：python _diag_prompt.py A|B|C|D|E
  A 完整生产提示词（应复现三格）
  B 去掉角色外形锚词（messy black short cut / pale skin / ...）
  C 去掉风格词库段（modern TV anime style, thin clean lineart, ...）
  D 只留核心句（等于 _diag_qwen 的短提示词）
  E 完整但同步 TextEncode.resolution = 长边
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402

CORE = ("modern TV anime, 3-tone cel shading, messy black short cut, pale skin, "
        "dark grey uniform shirt, close-up, chen mo turns his head sharply, "
        "flickering emergency lights casting erratic shadows on face, "
        "same location as the previous shot, consistent lighting and character appearance")
STYLE = ("modern TV anime style, thin clean lineart, crisp highlights, "
         "stylized directional lighting")
ENV = "bus interior with seats, rearview mirror, and windows"

PROMPTS = {
    "A": f"{CORE}, {STYLE}, {ENV}",
    "B": f"modern TV anime, 3-tone cel shading, close-up, chen mo turns his head sharply, "
         f"flickering emergency lights casting erratic shadows on face, "
         f"same location as the previous shot, {STYLE}, {ENV}",
    "C": f"modern TV anime, 3-tone cel shading, messy black short cut, pale skin, "
         f"dark grey uniform shirt, close-up, chen mo turns his head sharply, "
         f"flickering emergency lights casting erratic shadows on face, "
         f"same location as the previous shot, {ENV}",
    "D": "modern TV anime, 3-tone cel shading, close-up, chen mo turns his head sharply, "
         "flickering emergency lights casting erratic shadows on face",
    "E": f"{CORE}, {STYLE}, {ENV}",
}
W, H = 784, 1344
variant = (sys.argv[1] if len(sys.argv) > 1 else "A").upper()
prompt = PROMPTS[variant]


async def main():
    comfy = ComfyUIAdapter()
    ov = {
        "positive_text": prompt, "negative_text": "lowres, blurry",
        "EmptyLatentImage.width": W, "EmptyLatentImage.height": H,
        "KSampler.seed": 1234,
        "UNETLoader.unet_name": "qwen_image_2.1_int8_convrot.safetensors",
    }
    if variant == "E":
        ov["TextEncodeQwenImage21.resolution"] = max(W, H)
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), ov)
    out = await comfy.run(wf, filename_prefix=f"drama_studio/qdiagp_{variant}",
                          save_root=ASSETS_ROOT / "6" / "shots", timeout=900)
    print(variant, out[0] if out else None)
    await comfy.free_memory()


asyncio.run(main())