"""首帧引擎对比实验：同一句镜头提示词，Qwen 纯文生图 vs 以角色脸为 init 的 img2img。

用法：python _test_qwen_frame.py [shot_id]
产物：data/projects/6/shots/qframe_*（临时，不进资产库）
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.aspect import shot_dims  # noqa: E402
from app.config import ASSETS_ROOT  # noqa: E402
from app.db import Character, Project, SessionLocal, Shot  # noqa: E402

UNET = "qwen_image_2.1_int8_convrot.safetensors"
NEG = ("lowres, text, watermark, jpeg artifacts, worst quality, blurry, deformed, "
       "extra person, multiple faces, bad hands, extra fingers")


async def run_text2img(comfy, prompt, w, h, seed, root, tag):
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
        "positive_text": prompt,
        "negative_text": NEG,
        "EmptyLatentImage.width": w,
        "EmptyLatentImage.height": h,
        "KSampler.seed": seed,
        "UNETLoader.unet_name": UNET,
    })
    out = await comfy.run(wf, filename_prefix=f"drama_studio/qframe_{tag}",
                          save_root=root, timeout=600)
    return out[0] if out else None


async def run_i2i(comfy, prompt, init, w, h, seed, root, tag, denoise):
    name = await comfy.upload_image(init)
    wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
        "positive_text": prompt,
        "negative_text": NEG,
        "LoadImage.image": name,
        "ImageScale.width": w,
        "ImageScale.height": h,
        "KSampler.denoise": denoise,
        "KSampler.seed": seed,
        "UNETLoader.unet_name": UNET,
    })
    out = await comfy.run(wf, filename_prefix=f"drama_studio/qframe_{tag}",
                          save_root=root, timeout=600)
    return out[0] if out else None


async def main():
    shot_id = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    db = SessionLocal()
    shot = db.get(Shot, shot_id)
    project = db.get(Project, shot.project_id)
    face_lock = None
    ch = json.loads(shot.characters_json or "[]")
    if ch:
        row = db.query(Character).filter(Character.name == ch[0],
                                         Character.project_id == shot.project_id).first()
        face_lock = getattr(row, "face_lock_path", None) if row else None
    slot_txt = ("male, 30s, chinese bus driver, pale skin, small scar above left eyebrow, "
                "messy black short cut, dark grey uniform shirt, black trousers")
    prompt = f"{shot.image_prompt}, {slot_txt}"
    w, h = shot_dims(getattr(project, "aspect_ratio", None))
    root = ASSETS_ROOT / str(shot.project_id) / "shots"
    root.mkdir(parents=True, exist_ok=True)
    print(f"shot {shot_id} size={shot.shot_size} dims={w}x{h} face_lock={face_lock}")
    comfy = ComfyUIAdapter()
    seed = 20261215
    p1 = await run_text2img(comfy, prompt, w, h, seed, root, "t2i")
    print("t2i:", p1)
    if face_lock and Path(face_lock).exists():
        p2 = await run_i2i(comfy, prompt, face_lock, w, h, seed, root, "face070", 0.70)
        print("face-init 0.70:", p2)
        p3 = await run_i2i(comfy, prompt, face_lock, w, h, seed, root, "face076", 0.76)
        print("face-init 0.76:", p3)
    await comfy.free_memory()


if __name__ == "__main__":
    asyncio.run(main())