"""P2 资产服务：资产图生成 + 初图 10% 微调（img2img）、活人感负面约束、低显存串行。"""
import asyncio
import json
import random
import tempfile
from datetime import datetime
from pathlib import Path

from ..adapters.comfyui_adapter import ComfyUIAdapter
from ..aspect import asset_dims
from ..config import ASSETS_ROOT
from ..db import AssetImage, Character, Project, Scene
from ..scheduler.vram import pick_model, registry
from ..style_presets import (ANTI_OVER_RENDER_NEG, CHAR_SHEET_NEG, CHAR_VIEW_NEG,
                             CHAR_VIEW_NEG_BACK,
                             QUALITY_SUFFIX, QUALITY_SUFFIX_ENV, character_view_prompt,
                             char_view_neg_extra,
                             anti_over_render_neg, quality_suffix, style_family,
                             style_neg_extra)

# 角色/场景/道具的“中性”正向尾巴（不再堆砌 masterpiece/8k，规避过度渲染）
# 【2026-11-28】场景/道具改为「设计图」版式后，这里的尾巴不能再写
# "clean plain background"（那是白底单品的语言，会把设计图的米黄纸纹底顶掉），
# 也不能重复写 "design sheet"（版式已在 base_prompt 最前，重复会让 iso 布局图
# 等单张成图通道也长出面板）。只留"主体聚焦 + 版面一致"。
POSITIVE_SUFFIX = {
    # 【2026-11-27】portrait 的版式词已由 assemble_character_design_prompt 写在
    # base_prompt 开头（设计图版式最前、权重最高），此处不再重复，防止 token 溢出
    "portrait": "",
    "scene": "consistent art style, unoccupied space, high detail",
    "prop": "single object focus, consistent design across panels, high detail",
}
NEGATIVE = (
    "nsfw, lowres, bad anatomy, bad hands, text, watermark, "
    "signature, jpeg artifacts, worst quality, blurry, deformed, " + ANTI_OVER_RENDER_NEG
)


def _beauty_of(db, params: dict) -> str:
    """本地解析颜值档（#307）：params 显式给的优先，否则按项目风格/题材自动推断。"""
    lvl = str(params.get("beauty") or "").strip()
    if lvl in ("glow", "fresh", "raw"):
        return lvl
    try:
        from ..beauty import level_of_project
        p = db.get(Project, params.get("project_id")) if db is not None else None
        lvl = level_of_project(p) if p else ""
    except Exception:
        lvl = ""
    if lvl:
        params["beauty"] = lvl
    return lvl


def _negative_for(role: str, preset_key: str, beauty: str = "") -> str:
    """按风格族取负向：3D/动漫族不能带 "cgi plastic look / 3d render look"（会把 3D 拽成写实）。

    `beauty`（#307）：glow/fresh 档摘掉 `beauty filter / flawless doll face /
    poreless glass skin / dead glassy eyes` 这类"禁止好看"的负向词。"""
    base = ("nsfw, lowres, bad anatomy, bad hands, text, watermark, "
            "signature, jpeg artifacts, worst quality, blurry, deformed, "
            + anti_over_render_neg(preset_key, beauty))
    if beauty:
        from ..beauty import neg_clean
        base = neg_clean(beauty, base)
    if role in ("scene", "prop"):
        base += NEGATIVE_ENV_SUFFIX
    return base

# 场景/道具专用负向：人形排除必须走负向（SDXL 对正向 "no people" 几乎无响应，
# 反而会因 people 这个词把人拽进画面）。这一层是 #84「废弃矿洞出少女」的根治手段。
NEGATIVE_ENV_SUFFIX = (
    ", people, person, persons, human, human figure, man, woman, child, girl, boy, "
    "crowd, group of people, character, characters, anime girl, anime boy, "
    "face, facial closeup, portrait, headshot, silhouette, back view, "
    "hands, arms, legs, body, standing figure, sitting figure, cosplay"
)
NEGATIVE_ENV = NEGATIVE + NEGATIVE_ENV_SUFFIX

KIND_BY_ROLE = {"portrait": "base_look", "scene": "scene", "prop": "prop"}

# family → role → 模板名
FAMILY_TEMPLATE = {
    "sdxl": {
        "portrait": "char_portrait.json",
        "scene": "scene_sdxl.json",
        "prop": "prop_sdxl.json",
    },
    "qwen_image": {
        "portrait": "char_portrait_qwen.json",
        "scene": "char_portrait_qwen.json",
        "prop": "char_portrait_qwen.json",
    },
    # Qwen-Image 2512（2026-11-29 从用户工作流目录新增）：同一底模家族的换代档，
    # 4 步 Lightning LoRA 蒸馏，提示词方言沿用 qwen_image（见下方 image_dialect 映射）
    "qwen_image_2512": {
        "portrait": "char_portrait_qwen_2512.json",
        "scene": "char_portrait_qwen_2512.json",
        "prop": "char_portrait_qwen_2512.json",
    },
    "flux2_klein": {
        "portrait": "char_portrait_flux2.json",
        "scene": "char_portrait_flux2.json",
        "prop": "char_portrait_flux2.json",
    },
    # 文字渲染专用家族（2026-11-28 用户指定，全部本地权重）：只服务 role=prop 的带文字道具
    "moss_image": {
        "prop": "prop_text_moss.json",
    },
    "ideogram4": {
        "prop": "prop_text_ideogram4.json",
    },
}

# 带文字道具的语言 → 文字渲染档（用户指定分工，不碰云端）
TEXT_MODEL_BY_LANG = {"zh": "img_moss_text", "en": "img_ideogram4_text"}

# 微调（img2img）默认幅度 10%（denoise 0.10-0.15 区间）
DEFAULT_POLISH_STRENGTH = 0.12

# 真实参考图重绘默认幅度：0.5 是平衡点——太低（<0.35）等于没换风格，
# 太高（>0.65）结构和文字会漂（键帽/屏幕文字必须靠低 denoise 保真）
REF_REDRAW_STRENGTH = 0.5

# 超分放大模型（本地 ComfyUI upscale_models 目录实测在位）：
# 写实照片族用 Nomos8k（照片级细节），动漫/插画族用 4x-ESRGAN，通用兜底 RealESRGAN_x2plus
UPSCALE_MODEL_REAL = "4xNomos8kSCHAT-L.pth"
UPSCALE_MODEL_ANIME = "4x-ESRGAN.pth"
UPSCALE_MODEL_DEFAULT = "RealESRGAN_x2plus.pth"
UPSCALE_MAX_SIDE = 4096          # 4x 后超限则 PIL 缩回，防前端加载/存储爆炸


def _refs_root(project_id: int) -> Path:
    return ASSETS_ROOT / str(project_id) / "refs"


async def download_reference(project_id: int, image_url: str) -> Path:
    """下载外部参考图到项目 refs 目录，返回本地路径。"""
    import httpx
    root = _refs_root(project_id)
    root.mkdir(parents=True, exist_ok=True)
    suffix = ".png"
    lower = image_url.lower().split("?")[0]
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        if lower.endswith(ext):
            suffix = ext
            break
    dest = root / f"ref{random.randint(0, 2**31 - 1)}{suffix}"
    async with httpx.AsyncClient(timeout=60, follow_redirects=True) as c:
        r = await c.get(image_url)
        r.raise_for_status()
        dest.write_bytes(r.content)
    return dest


async def generate_from_reference(db, task, params: dict) -> dict:
    """真实参考图 → img2img 风格化重绘。

    适用：现实中真实存在的物品/场景（便利店、保温瓶、键盘、手机……）。
    文生图画这类实物会文字乱码、结构失真（实测键帽全乱）；真实照片做底图
    走 denoise≈0.5 的 img2img，结构、比例、屏幕/键帽文字全部保真，只换画风。
    params: {project_id, entity_type, entity_id, image_url | ref_path, strength?, base_prompt?}
    """
    from ..scheduler.queue import update_progress
    from ..db import Scene, Prop

    etype = params["entity_type"]
    eid = params["entity_id"]
    # 提示词来源：显式传入 > 实体当前 base_prompt（风格锁+主体已在里面）
    prompt = params.get("base_prompt")
    if not prompt:
        row = (db.get(Prop, eid) if etype == "prop" else db.get(Scene, eid))
        if row is None:
            raise RuntimeError("实体不存在")
        prompt = row.base_prompt
    if not prompt:
        raise RuntimeError("实体提示词为空，先完成资产生成")

    # 参考图：URL 下载或本地路径
    ref_path = params.get("ref_path")
    if not ref_path and params.get("image_url"):
        ref_path = await download_reference(params["project_id"], params["image_url"])
    if not ref_path or not Path(ref_path).exists():
        raise RuntimeError("缺少参考图（image_url 或 ref_path）")

    strength = float(params.get("strength") or REF_REDRAW_STRENGTH)
    # 重绘统一走 SDXL 写实低档（refine_img2img.json 是 CheckpointLoaderSimple 模板）
    model_key, model = await pick_model("scene", "low", allowed_families={"sdxl"})
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]

    comfy = ComfyUIAdapter()
    wf = comfy.load_template("refine_img2img.json")
    update_progress(db, task, 0.1, "上传参考图")
    img_name = await comfy.upload_image(str(ref_path))
    try:
        from PIL import Image
        with Image.open(ref_path) as im:
            sw, sh = im.size
    except Exception:
        sw, sh = 1024, 1024
    overrides = {
        "CheckpointLoaderSimple.ckpt_name": model["weight"],
        "LoadImage.image": img_name,
        "ImageScale.width": sw,
        "ImageScale.height": sh,
        "ImageScale.crop": "disabled",
        "positive_text": prompt,
        "negative_text": NEGATIVE,
        "KSampler.denoise": strength,
        "KSampler.seed": random.randint(0, 2**31 - 1),
    }
    wf = comfy.apply_overrides(wf, overrides)
    update_progress(db, task, 0.3, f"参考图重绘（denoise {strength}，{model_key}）")
    save_root = ASSETS_ROOT / str(params["project_id"]) / "assets"
    files = await comfy.run(wf,
                            filename_prefix=f"drama_studio/p{params['project_id']}_{etype}{eid}_ref",
                            save_root=save_root, timeout=900)
    await comfy.free_memory()

    saved = []
    role_kind = {"scene": "scene", "prop": "prop"}.get(etype, "base_look")
    for f in files:
        img = AssetImage(project_id=params["project_id"], kind=role_kind,
                         character_id=None, file_path=str(f),
                         prompt=prompt,
                         meta_json=json.dumps({"entity_type": etype, "entity_id": eid,
                                               "from_reference": str(ref_path),
                                               "redraw_strength": strength,
                                               "model_key": model_key},
                                              ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": role_kind})
    return {"assets": saved, "reference": str(ref_path), "strength": strength}


async def upscale_asset(db, task, params: dict) -> dict:
    """对已生成图片做像素级超分放大（不动构图/身份/seed，纯后处理）。

    零 UNet：只加载 <320MB 的 ESRGAN 系放大器，显存占用 <1GB，几秒出图，
    与扩散生成完全串行也不抢档位。params: {asset_id, model?, project_id?}
    """
    from ..scheduler.queue import update_progress
    from PIL import Image

    src = db.get(AssetImage, params["asset_id"])
    if not src or not Path(src.file_path).exists():
        raise RuntimeError("源图不存在")

    # 放大引擎：显式 params.engine > 后台配置 models.upscale_model > auto（ESRGAN 按风格族）
    # auto/esrgan = 纯像素后处理（<1GB、秒级）；up_seedvr2_3b = 扩散修复式放大（4.2GB）
    engine = str(params.get("engine") or "").strip()
    if not engine:
        try:
            from .. import settings as app_settings
            engine = str(app_settings.get("models", "upscale_model") or "auto").strip()
        except Exception:
            engine = "auto"
    seedvr2 = engine in ("seedvr2", "up_seedvr2_3b")
    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(src.project_id) / "assets"

    if seedvr2:
        m = registry().get("models", {}).get("up_seedvr2_3b") or {}
        weight = m.get("weight") or "seedvr2_ema_3b_fp8_e4m3fn.safetensors"
        vae_weight = m.get("vae_weight") or "ema_vae_fp16.safetensors"
        task.model_key = "upscale:seedvr2_3b"
        task.vram_gb = float(m.get("vram_gb") or 4.2)
        update_progress(db, task, 0.1, "上传源图到 ComfyUI")
        img_name = await comfy.upload_image(src.file_path)
        # 目标短边 = 源图短边 2 倍（偶数、夹在 1024-2048）；超过 4096 由后面的 PIL 兜底缩回
        try:
            with Image.open(src.file_path) as im:
                _w, _h = im.size
        except Exception:
            _w, _h = 832, 1216
        target = max(1024, min(2048, (min(_w, _h) * 2) // 2 * 2))
        wf = comfy.load_template("upscale_seedvr2.json")
        wf = comfy.apply_overrides(wf, {
            "LoadImage.image": img_name,
            "SeedVR2LoadDiTModel.model": weight,
            "SeedVR2LoadVAEModel.model": vae_weight,
            "SeedVR2VideoUpscaler.resolution": target,
            "SeedVR2VideoUpscaler.max_resolution": UPSCALE_MAX_SIDE,
        })
        update_progress(db, task, 0.4, f"SeedVR2 3B 修复式放大（短边→{target}px，8G 分块编码/解码）")
        files = await comfy.run(wf,
                                filename_prefix=f"drama_studio/p{src.project_id}_upscale{src.id}",
                                save_root=save_root, timeout=900)
        model_name = "seedvr2_3b"
        await comfy.free_memory()
    else:
        # 按源图风格族选放大器（可显式覆盖）
        model_name = params.get("model")
        if not model_name:
            fam = "realistic"
            try:
                meta = json.loads(src.meta_json or "{}")
                preset = meta.get("style_preset") or ""
                if not preset:
                    project = db.get(Project, src.project_id)
                    preset = project.style_preset if project else ""
                from ..style_presets import style_family
                fam = style_family(preset)
            except Exception:
                pass
            model_name = (UPSCALE_MODEL_REAL if fam == "realistic"
                          else UPSCALE_MODEL_ANIME if fam == "anime"
                          else UPSCALE_MODEL_DEFAULT)
        task.model_key = f"upscale:{model_name}"
        task.vram_gb = 1

        wf = comfy.load_template("upscale_image.json")
        update_progress(db, task, 0.1, "上传源图到 ComfyUI")
        img_name = await comfy.upload_image(src.file_path)
        wf = comfy.apply_overrides(wf, {
            "LoadImage.image": img_name,
            "UpscaleModelLoader.model_name": model_name,
        })
        update_progress(db, task, 0.4, f"超分放大（{model_name}，无 UNet 纯后处理）")
        files = await comfy.run(wf,
                                filename_prefix=f"drama_studio/p{src.project_id}_upscale{src.id}",
                                save_root=save_root, timeout=300)
        await comfy.free_memory()

    saved = []
    # 衍生图必须继承源图的实体归属（entity_type/entity_id），
    # 否则 /projects/{pid}/assets 的 img_by_entity 归不到资产下 → 前端历史版本永远看不到
    _src_meta = json.loads(src.meta_json or "{}")
    _ety = _src_meta.get("entity_type") or ("character" if src.character_id else None)
    _eid = _src_meta.get("entity_id") or src.character_id
    for f in files:
        # 4x 后超限缩回（LANCZOS，画质损失可忽略），防前端/存储问题
        try:
            with Image.open(f) as im:
                w, h = im.size
            if max(w, h) > UPSCALE_MAX_SIDE:
                scale = UPSCALE_MAX_SIDE / max(w, h)
                with Image.open(f) as im:
                    im.resize((int(w * scale), int(h * scale)), Image.LANCZOS).save(f)
        except Exception:
            pass
        img = AssetImage(project_id=src.project_id, kind=src.kind,
                         character_id=src.character_id, file_path=str(f),
                         prompt=src.prompt,
                         meta_json=json.dumps({"upscaled_from": src.id,
                                               "upscale_model": model_name,
                                               **({"entity_type": _ety, "entity_id": _eid} if _ety else {})},
                                              ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": img.kind})
    return {"assets": saved, "upscale_model": model_name}


def _shot_upscale_model(db, project_id: int, scale: int, explicit: str | None = None) -> str:
    """超分模型：2x 直接用 RealESRGAN_x2plus（原生 2 倍，不浪费算力），
    4x 按项目风格族选（写实 4xNomos8kSCHAT-L / 动漫 4x-ESRGAN）。"""
    if explicit:
        return str(explicit)
    if scale <= 2:
        return "RealESRGAN_x2plus.pth"
    fam = "realistic"
    try:
        project = db.get(Project, project_id)
        fam = style_family(project.style_preset if project else "")
    except Exception:
        pass
    if fam == "realistic":
        return UPSCALE_MODEL_REAL
    if fam == "anime":
        return UPSCALE_MODEL_ANIME
    return UPSCALE_MODEL_DEFAULT


def _auto_scale(sw: int, sh: int) -> int:
    """按源图尺寸自动选倍数：4x 放得进 4096 就 4x，否则 2x。

    P10 的首帧实际只有 480×832（低显存档），2x 只到 960×1664，成片仍偏软；
    4x 到 1920×3328 才是"能用的超分"。1344 高的镜像 4x 会超 4096，自动落回 2x。
    """
    return 4 if max(sw, sh) * 4 <= UPSCALE_MAX_SIDE else 2


async def _pixel_upscale_to(comfy, src_path: str, out_dir: Path, prefix: str,
                            model_name: str, target_wh: tuple[int, int]) -> list[Path]:
    """跑一次纯像素超分工作流，并把结果裁到 target_wh（只缩不放）。

    【为什么不调 denoise】超分只允许"补像素"，不允许重画：一旦走扩散重绘，
    五官/道具会被重新解释（用户最恨的"越修越不像"）。ESRGAN 系放大是确定性的，
    同一张图同一模型永远出同一结果。
    """
    from PIL import Image
    img_name = await comfy.upload_image(src_path)
    wf = comfy.load_template("upscale_image.json")
    wf = comfy.apply_overrides(wf, {
        "LoadImage.image": img_name,
        "UpscaleModelLoader.model_name": model_name,
    })
    files = await comfy.run(wf, filename_prefix=prefix, save_root=Path(out_dir), timeout=300)
    if not files:
        raise RuntimeError("超分工作流没有返回文件")
    out: list[Path] = []
    for f in files:
        try:
            with Image.open(f) as im:
                w, h = im.size
            tw, th = target_wh
            k = min(1.0, tw / w, th / h)
            if abs(k - 1.0) > 1e-3:
                with Image.open(f) as im:
                    im.resize((max(2, int(w * k)), max(2, int(h * k))),
                              Image.LANCZOS).save(f)
            out.append(Path(f))
        except Exception:
            out.append(Path(f))
    return out


async def upscale_shot_frame(db, task, params: dict) -> dict:
    """镜头首帧/尾帧一键超分（像素级，构图与身份零改动）。

    params: {shot_id, which: first|end, scale: 2|4, model?}
    产物落在同目录 `<原名>_x{scale}.png`，并把 `shots.first_frame_path`
    指到高清版——后续重跑视频/质检/接力都直接用高清帧，不额外加开关。
    """
    from PIL import Image
    from sqlalchemy import select
    from ..db import Shot
    from ..scheduler.queue import update_progress

    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    which = "end" if str(params.get("which") or "first") == "end" else "first"
    src = (shot.end_frame_path if which == "end" else shot.first_frame_path) or ""
    if not src or not Path(src).exists():
        raise RuntimeError(f"本镜还没有{'尾帧' if which == 'end' else '首帧'}，先出帧再超分")

    with Image.open(src) as im:
        sw, sh = im.size
    # scale=0/缺省 → 自动（4x 装得进 4096 就 4x，否则 2x）
    scale = int(params.get("scale") or 0)
    scale = _auto_scale(sw, sh) if scale <= 0 else (4 if scale >= 4 else 2)
    model_name = _shot_upscale_model(db, shot.project_id, scale, params.get("model"))
    task.model_key = f"upscale:{model_name}"
    task.vram_gb = 1.0

    # 目标尺寸：源图 × scale，再用 UPSCALE_MAX_SIDE 兜顶
    tw, th = sw * scale, sh * scale
    k = min(1.0, UPSCALE_MAX_SIDE / max(tw, th))
    target = (max(2, int(tw * k) // 2 * 2), max(2, int(th * k) // 2 * 2))

    out_dir = Path(src).parent
    update_progress(db, task, 0.15,
                    f"像素超分 {scale}x（{model_name}，无 UNet）→ {target[0]}×{target[1]}")
    comfy = ComfyUIAdapter()
    files = await _pixel_upscale_to(
        comfy, src, out_dir,
        f"drama_studio/p{shot.project_id}_s{shot.idx}_{which}_up{scale}x",
        model_name, target)
    await comfy.free_memory()

    got = Path(files[0])
    final = out_dir / f"{Path(src).stem}_x{scale}{got.suffix}"
    if got != final:
        if final.exists():
            final.unlink()
        got.replace(final)

    # 登记衍生图（资产库历史版本可见），不改 entity 归属
    try:
        img = AssetImage(project_id=shot.project_id,
                         kind=("shot_end" if which == "end" else "shot_first"),
                         character_id=None, file_path=str(final), prompt="",
                         meta_json=json.dumps({"upscaled_from_path": src,
                                               "upscale_model": model_name,
                                               "shot_id": shot.id}, ensure_ascii=False))
        db.add(img)
        db.commit()
    except Exception:
        db.rollback()

    if which == "end":
        shot.end_frame_path = str(final)
    else:
        shot.first_frame_path = str(final)
    db.commit()
    update_progress(db, task, 1.0, "超分完成")
    return {"shot_id": shot.id, "which": which, "path": str(final),
            "from": src, "size": list(target), "model": model_name}


def _already_upscaled(p: str) -> bool:
    """幂等判据：同名带 `_x2/_x4/_up2x/_up4x` 后缀视为已超分，批量时跳过。"""
    stem = Path(p).stem.lower()
    return any(t in stem for t in ("_x2", "_x4", "_up2x", "_up4x"))


async def upscale_episode_frames(db, task, params: dict) -> dict:
    """一键超分整集：所有已出首帧的镜头依次 2x（已超分过的跳过，可反复点）。

    params: {episode_id, project_id, scale?}
    """
    from sqlalchemy import select
    from ..db import Shot
    from ..scheduler.queue import update_progress

    eid = int(params["episode_id"])
    scale = int(params.get("scale") or 0)      # 0 = 逐镜按源图尺寸自动选 4x/2x
    shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                       .order_by(Shot.idx)).all()
    done, skipped, failed = 0, 0, 0
    total = max(1, len(shots))
    for i, s in enumerate(shots):
        p = s.first_frame_path or ""
        if not p or not Path(p).exists() or _already_upscaled(p):
            skipped += 1
            continue
        try:
            await upscale_shot_frame(db, task, {"shot_id": s.id, "which": "first",
                                                "scale": scale})
            done += 1
        except Exception as e:
            failed += 1
            print(f"[upscale] 第{s.idx}镜超分失败：{e}", flush=True)
        update_progress(db, task, min(0.99, (i + 1) / total),
                        f"超分 {scale}x：已完成 {done} 镜 / 跳过 {skipped} / 失败 {failed}")
    update_progress(db, task, 1.0, f"超分完成：{done} 镜（跳过 {skipped}，失败 {failed}）")
    return {"upscaled": done, "skipped": skipped, "failed": failed, "scale": scale}


def _supported_families(role: str) -> frozenset:
    """该 role 实际有工作流模板的家族集合（按磁盘文件校验，不是按声明）。

    pick_model 据此排除"注册了但模板文件缺失"的家族（实测 flux2_klein 被兜底选中后
    加载 char_portrait_flux2.json 直接报"模板不存在"，整批任务失败）。
    """
    wf_dir = Path(__file__).resolve().parent.parent.parent / "workflows"
    ok = set()
    for fam, m in FAMILY_TEMPLATE.items():
        name = m.get(role)
        if name and (wf_dir / name).exists():
            ok.add(fam)
    return frozenset(ok)


# 拆解自动发现时写进 description 的套话，补槽位时要先剔掉，否则会当成画面内容
_AUTOSLOT_BOILERPLATE = ("拆解自动发现", "需补全槽位", "剧本新场景", "剧本关键道具",
                         "自动晋升", "全片出现", "全片计数")


def _fallback_slots(role: str, name: str, description: str, slots: dict) -> dict:
    """给「槽位还没重铸」的场景/道具补一份能进拼版的最小槽位。

    只保证拼版有主语、信息栏有字可写，不代表外观已定稿——用户补完槽位重渲染即覆盖。
    场景 = 空间名；道具 = 物件名。描述里剩下的实义片段并进主语，套话剔除。
    """
    out = dict(slots or {})
    nm = " ".join((name or "").split())
    desc = " ".join((description or "").split())
    for junk in _AUTOSLOT_BOILERPLATE:
        desc = desc.replace(junk, "")
    desc = desc.strip(" ·—,，。;；:：()（）[]【】")
    subject = ", ".join(x for x in (nm, desc) if x) or nm
    if role == "scene":
        if not str(out.get("space") or "").strip():
            out["space"] = subject
        for k in ("era", "elements", "light", "mood"):
            out.setdefault(k, "")
    else:
        if not str(out.get("subject") or "").strip():
            out["subject"] = subject
        for k in ("purpose", "material", "details", "era"):
            out.setdefault(k, "")
        if not str(out.get("category") or "").strip():
            out["category"] = "core"
    return out


async def generate_asset(db, task, params: dict) -> dict:
    """通用资产图生成。params: {project_id, role, base_prompt, entity_id, entity_type,
    prefer_tier?, width?, height?}"""
    reg = registry()
    role = params["role"]                     # portrait / scene / prop
    beauty = _beauty_of(db, params)           # 【#307】颜值档：glow/fresh/raw
    # 【守卫】空提示词直接拒绝：拆解自动发现的角色（槽位未补全、base_prompt 空）
    # 一旦放行，提示词只剩风格填充词 → SDXL 出乱线稿垃圾图，浪费 GPU 且误导用户。
    # 场景/道具例外：它们下面会补一份最小槽位走拼版（名字就是主语），
    # 不再因为"还没重铸槽位"就退回单张设计图（伪字来源，2026-12-12）。
    if not (params.get("base_prompt") or "").strip() and (
            role == "portrait" or not (params.get("entity_name") or "").strip()):
        raise RuntimeError(
            f"资产的主体提示词为空（拆解自动发现的候选，槽位尚未补全）："
            f"{params.get('entity_type', '')} #{params.get('entity_id', '')}。"
            f"请先在资产编辑器补全槽位/描述后再渲染")
    if role == "portrait":
        # 【2026-11-27 版式改版】角色资产从「三视图 sheet」改为「人物设计图」：
        # 中心全身立绘 + 环绕服装分层/表情/材质/随身物件 + 手写标注（用户要求，
        # 参照 RunningHub 上的人物设计图工作流）。版式改为 3:4 竖版，
        # 横幅 16:9 装不下"竖立绘 + 上下两排细节"。
        params["portrait_mode"] = "sheet"
        w = int(params.get("width") or 768)
        h = int(params.get("height") or 1024)
    else:
        # 场景/道具跟随项目全局画幅（角色定妆照固定竖版不参与）
        from ..aspect import asset_dims
        project = db.get(Project, params.get("project_id"))
        w, h = asset_dims(project.aspect_ratio if project else None)

    # 【2026-12-07】场景/道具设计图改走「分格出图 + 程序拼版」（与角色设计板同一套分工）：
    # 模型只画单主题画面，框线/标签/信息栏/色卡全部由 PIL 写。旧的单张成图通道
    # （把 design sheet 版式写进提示词、逼模型画手写标注）只在两种情况保留：
    #   · `design_sheet=False`（iso 布局图等单张成图通道）
    #   · 槽位还没重铸（没有 space/subject 就没有主体词，拆格只会出空画面）
    if role in ("scene", "prop") and params.get("design_sheet", True):
        _slots = dict(params.get("slots") or {})
        _key = "space" if role == "scene" else "subject"
        if not str(_slots.get(_key) or "").strip():
            # 【2026-12-12 现场】拆解自动发现的新场景/道具，槽位常常是空的。旧逻辑这时
            # 静默掉进"单张成图"通道：提示词里塞着设计图版式（多面板+手写标注），
            # 模型只能自己画版式——出来的就是「一张单图 + 一屏伪字」，用户两张截图正是此状。
            # 现在先补一份最小槽位（名字当主语、描述当要素），再**一律走拼版**；
            # 标签、信息栏、色卡仍然只由 PIL 写，模型一个字都不用画。
            _slots = _fallback_slots(role, params.get("entity_name") or "",
                                     params.get("description") or "", _slots)
            params["slots"] = _slots
            if not (params.get("base_prompt") or "").strip():
                params["base_prompt"] = str(_slots.get(_key) or "")
        if str(_slots.get(_key) or "").strip():
            if role == "scene":
                return await generate_scene_board(db, task, params)
            return await generate_prop_board(db, task, params)
        raise RuntimeError(
            f"{role} #{params.get('entity_id')} 连名字都没有，无法补槽位出设计板；请先在资产编辑器填名称/描述")

    # 自动选档已由 models.yaml defaults.default_models 承担（2026-11-24 全局拍板：
    # 图片=Qwen-Image）。此前的 photo→flux2 / 3d→qwen 自动规则删除——用户显式传
    # model_key/prefer_tier 时仍走各自通道（如首帧 IPA 锁 SDXL、微调锁 low）。
    # —— 带文字道具：【已回退】不再走 GPT-Image 2.5 云端整图 ——
    # 云端整图重渲会把构图、纸纹、光影、角色气质全部换掉，本质是"另画一张"，
    # 用户要的是"在已生成的图上只把字改对"。所以此处分流已移除：
    # 道具一律走本地底模；字没写对 → 前端用资产卡的「📝 改字」调
    # POST /assets/{aid}/text-edit（mask 局部重绘，只动文字框，见 text_edit_service）。
    # 本地底模本身已能写准中文（text_content 槽位把要写的字塞进提示词，实测五字全对）。

    prefer = params.get("prefer_tier")

    # —— 带文字道具：按语言显式点名文字渲染档（2026-11-28 用户拍板）——
    # 中文 → img_moss_text（MOSS-Image SFT INT8 + 8 步 DMD 蒸馏；实测 768x1344/36s，
    #        「灵石兑换券」五字竖排一次写对，纸纹/朱印/水墨全保真）
    # 英文 → img_ideogram4_text（Ideogram 4 fp8 双模型 + Qwen3-VL 8B 编码器；实测 ~160s）
    # 两档都是本地权重，不碰任何云端 API。用户显式指定 model_key 时尊重用户选择。
    surface = (params.get("surface_text") or "").strip() if role == "prop" else ""
    text_lang = ""
    if surface and not params.get("model_key"):
        from ..text_prop import detect_lang
        text_lang = detect_lang(surface)
        # 两类文字档都要求 16 倍数画幅（Ideogram4Scheduler / EmptyFlux2LatentImage 的硬约束）
        w = max(256, (int(w) + 15) // 16 * 16)
        h = max(256, (int(h) + 15) // 16 * 16)

    if text_lang in TEXT_MODEL_BY_LANG:
        model_key, model = await pick_model(role, None, TEXT_MODEL_BY_LANG[text_lang])
    else:
        model_key, model = await pick_model(role, prefer,
                                            params.get("model_key"),
                                            style_family=style_family(params.get("style_preset") or ""),
                                            allowed_families=_supported_families(role))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]

    family = model.get("family", "sdxl")
    template_name = FAMILY_TEMPLATE.get(family, {}).get(role)
    if not template_name:
        raise RuntimeError(f"family={family} role={role} 尚无模板")

    comfy = ComfyUIAdapter()
    wf = comfy.load_template(template_name)
    suffix = POSITIVE_SUFFIX[role]
    # 场景/道具：负向提示换 NEGATIVE_ENV（人形硬排除），画质尾词换无皮肤/发丝版
    negative = _negative_for(role, params.get("style_preset") or "", beauty)
    quality = quality_suffix(params.get("style_preset") or "",
                             human=(role not in ("scene", "prop")),
                             # 角色设计图 prompt 已压到 60+ 词，画质词必须用精简版，
                             # 否则连同方言词一起溢出 SDXL 的 77-token 块（实测版式退化）
                             compact=(role == "portrait"),
                             beauty=beauty)
    if role == "portrait":
        # 【硬性要求】sheet 三视图专属词块：信息栏需画姓名/身高小字，全局 NEG 的裸
        # "text" 会压制它 → 剔除裸 text（watermark/乱码拦截仍在 NEG 与 CHAR_SHEET_NEG 里）。
        neg_parts = [p.strip() for p in negative.split(",") if p.strip() and p.strip() != "text"]
        negative = ", ".join(neg_parts) + f", {CHAR_SHEET_NEG}"
    from .model_vocab import image_dialect   # 模型方言词库（family 已知 → 直接取该族母语词）
    if text_lang:
        # 文字渲染档的提示词要"干净"：base_prompt 里为 Qwen 写的中文手写指令、
        # 以及整段风格套词（smooth stylized skin / toon-shaded / cinematic bloom …）
        # 都不该进文字档——中文件只留主体+文字指令，英文件用槽位拼 caption。
        drop = ("visibly rendered on the surface", "accurate strokes",
                "handwritten brush calligraphy", "correctly spelled",
                "no gibberish lettering")
        segs = [s.strip() for s in (params["base_prompt"] or "").split(",")]
        base = ", ".join(s for s in segs if s and not any(k in s for k in drop))
        slots = params.get("prop_slots") or {}
        if text_lang == "zh":
            # 中文件保留风格套词（MOSS 靠它们保持 3D 国风质感），只把"已含同一串字"的
            # 描述剔掉（否则模型会把「灵石兑换券」画两遍），再强调"只准出现这几个字"
            from ..text_caption import _strip_text
            base = _strip_text(surface, base)
            prompt = (f'{base}，画面主体上以清晰可读的中文书写「{surface}」，'
                      '笔画结构正确、逐字可辨、字体与载体材质相符；'
                      f'画面中只出现「{surface}」这几个字，禁止任何其他文字、小字、'
                      '印章文字、装饰性字样、英文乱码')
        else:
            # Ideogram 4 必须吃结构化 JSON caption（实测自然语言 prompt 一律回灰底
            # 「Image blocked by safety filter」，连 "a red apple" 都被拦；README 有记录）
            from ..text_caption import build_caption
            prompt = build_caption(str(slots.get("subject") or "").strip() or base,
                                   surface, w, h,
                                   details=str(slots.get("details") or ""),
                                   material=str(slots.get("material") or ""),
                                   era=str(slots.get("era") or ""))
        # 文字档统一负向（两族共用；Ideogram4 模板里 negative 走 ConditioningZeroOut，不写文本）
        negative = ("blurry, deformed, extra objects, watermark, gibberish text, "
                    "distorted characters, misspelled letters, human, hands, frame")
        quality = ""
    else:
        # qwen_image_2512 是 qwen_image 的换代档，方言词/自强化词块同源复用
        dial_family = "qwen_image" if family.startswith("qwen_image") else family
        _bb = _beauty_block(beauty, params.get("slots") or {}) if role == "portrait" else ""
        prompt = ", ".join(x for x in (_bb, params['base_prompt'], suffix, quality,
                                       image_dialect(dial_family, role)) if x)
    seed = random.randint(0, 2**31 - 1)
    overrides = {
        "positive_text": prompt,
        "negative_text": negative,
        "EmptyLatentImage.width": w,
        "EmptyLatentImage.height": h,
    }
    # 一次渲染任务 = 一个 render_session（compose 多图归一次计数；前端「渲染 N 次」按此去重）
    render_session = f"{task.id}-{int(datetime.now().timestamp() * 1000)}"
    if family == "ideogram4":
        # Ideogram4 采样链（SamplerCustomAdvanced）没有 KSampler，也没有独立负向文本节点：
        # seed 在 RandomNoise，宽高还要同步给 Ideogram4Scheduler，negative 由 ConditioningZeroOut 提供。
        overrides.pop("negative_text", None)
        overrides.update({"RandomNoise.noise_seed": seed,
                          "Ideogram4Scheduler.width": w, "Ideogram4Scheduler.height": h})
    else:
        overrides["KSampler.seed"] = seed
    if family == "sdxl":
        overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
    elif family == "flux2_klein":
        overrides["UNETLoader.unet_name"] = model["weight"]
    elif family == "qwen_image_2512":
        # Qwen-Image 2512：底模 + Lightning 4 步蒸馏 LoRA + 专用 TE/VAE 全部由注册表给
        overrides.update({"UNETLoader.unet_name": model["weight"],
                          "CLIPLoader.clip_name": model["clip_weight"],
                          "VAELoader.vae_name": model["vae_weight"],
                          "LoraLoaderModelOnly.lora_name": model["lora_weight"]})
    elif family == "moss_image":
        # MOSS 工作流权重由注册表给（换档不用改模板）
        overrides.update({"UNETLoader.unet_name": model["weight"],
                          "CLIPLoader.clip_name": model["clip_weight"],
                          "LoraLoaderModelOnly.lora_name": model["lora_weight"]})
    elif family == "ideogram4":
        # 两个 UNETLoader：@0 主模型、@1 unconditional（模板里 @0 在前）
        overrides.update({"UNETLoader@0.unet_name": model["weight"],
                          "UNETLoader@1.unet_name": model["uncond_weight"],
                          "CLIPLoader.clip_name": model["clip_weight"]})
    wf = comfy.apply_overrides(wf, overrides)

    def on_stage(msg):
        print(f"[task {task.id}] {msg}")

    from ..scheduler.queue import update_progress
    update_progress(db, task, 0.05, f"选档 {model_key}（{model['vram_gb']}GB）")
    save_root = ASSETS_ROOT / str(params["project_id"]) / "assets"
    try:
        files = await comfy.run(wf, filename_prefix=f"drama_studio/p{params['project_id']}_{role}{params.get('entity_id','')}",
                                save_root=save_root, timeout=1200, on_stage=on_stage)
    except Exception as e:
        # 自强化：失败产物反向弱化本次命中的词块（基础设施故障不计入，见 prompt_bank）
        try:
            from .prompt_bank import reinforce_on_error
            reinforce_on_error(family, prompt, e)
        except Exception:
            pass
        raise
    # 自强化：成功产物强化本次命中的词块（kept+1，权重提升/转正）
    try:
        from .prompt_bank import reinforce_from_prompt
        reinforce_from_prompt(family, prompt, ok=True)
    except Exception:
        pass
    update_progress(db, task, 0.9, "生成完成，写入资产库")
    await comfy.free_memory()

    kind = KIND_BY_ROLE[role]
    saved = []
    # 【2026-11-28】场景/道具现在出的是「设计图」（多面板+标注），必须打标记：
    # ① 分镜首帧的自动回退会拿"该场景最新一张图"当 IPAdapter 环境参考，
    #    设计图的箭头/标注/多视角一旦进了参考会把首帧画成设定板（#100 现场）；
    # ② 前端资产卡要靠这个标记区分"设计图"与"旧版单张图"。
    is_design = role in ("scene", "prop") and bool(params.get("design_sheet", True))
    for f in files:
        meta = {"model_key": model_key, "workflow": template_name,
                "entity_type": params.get("entity_type", ""),
                "entity_id": params.get("entity_id"),
                "render_session": render_session}
        if is_design:
            meta["design_sheet"] = True
            meta["design_kind"] = role
        if params.get("iso_layout"):
            # iso 45° 布局图：不是设计图，也不是分镜要用的环境参考。
            # 打标记是为了①资产卡封面不拿它冒充"设计图"②自动设锚时能被更好的图覆盖。
            meta["iso_layout"] = True
        img = AssetImage(project_id=params["project_id"], kind=kind,
                         character_id=params.get("entity_id") if role == "portrait" else None,
                         file_path=str(f), prompt=prompt,
                         meta_json=json.dumps(meta, ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": kind})

    # 人物设计图（一次成图）自动裁 face_ref：立绘居中，头在画面上部中央，
    # 裁中间列的上部区域即可当 IPA 锁脸参考（避开四角的细节/表情小图）。
    if role == "portrait" and params.get("portrait_mode") == "sheet" and files:
        try:
            from PIL import Image
            eid = params.get("entity_id")
            with Image.open(files[0]) as im:
                iw, ih = im.size
                # 中心列 x:0.30-0.70，上部 y:0.03-0.30 —— 只框住主立绘的头肩。
                # 裁太宽会把右上表情小图一起带进参考（IPAdapter 会学成"拼版"）。
                face = im.convert("RGB").crop((int(iw * 0.30), int(ih * 0.03),
                                               int(iw * 0.70), int(ih * 0.30)))
            face_path = Path(files[0]).with_name(
                f"p{params['project_id']}_portrait{eid}_sheetface_{files[0].stem.rsplit('_', 1)[-1]}.png")
            face_path.parent.mkdir(parents=True, exist_ok=True)
            face.save(face_path)
            fimg = AssetImage(project_id=params["project_id"], kind="face_ref",
                              character_id=eid, file_path=str(face_path), prompt=prompt,
                              meta_json=json.dumps({"source": "sheet_crop", "sheet": str(files[0]),
                                                    "face_only": True,
                                                    "entity_type": "character", "entity_id": eid},
                                                   ensure_ascii=False))
            db.add(fimg)
            db.commit()
            saved.append({"asset_id": fimg.id, "file_path": str(face_path), "kind": "face_ref"})
        except Exception as e:   # 裁脸失败不阻断主产物
            print(f"[sheet face_ref] crop failed: {e}")
        # 2026-12-06：裁完脸再给设计图叠「真字」标题条（顺序不能反，
        # 裁脸用的是原始版面坐标 0.30~0.70 / 0.03~0.30）。
        try:
            from ..db import Character as _C
            _c = db.get(_C, params.get("entity_id"))
            _nm = (_c.name if _c else "") or "角色"
            _decorate_sheet(str(files[0]), f"{_nm} · 角色设计稿")
        except Exception as e:
            print(f"[sheet decorate] skip: {e}")

    # 初图 10% 微调（自动，分级生效：角色板/三视图 OFF，场景/道具/单人立绘 ON）
    if params.get("auto_polish") and not (
            role == "portrait" and params.get("portrait_mode") in ("sheet", "board")):
        import asyncio
        from ..scheduler.queue import create_task
        for item in saved:
            p = {"project_id": params["project_id"], "asset_id": item["asset_id"],
                 "role": role, "entity_type": params.get("entity_type", ""),
                 "entity_id": params.get("entity_id"),
                 "style_preset": params.get("style_preset", ""),
                 "strength": DEFAULT_POLISH_STRENGTH}
            t = create_task(db, "polish", p)
            asyncio.create_task(_run_polish_task(t.id))
    return {"assets": saved, "model_key": model_key}


async def _run_polish_task(task_id: int):
    """自动微调任务执行器：独立会话 + heavy 锁（与生图串行，低显存安全）。"""
    import asyncio
    from ..db import SessionLocal, TaskRecord
    from ..scheduler import queue as task_queue

    await asyncio.sleep(0.2)
    with SessionLocal() as db:
        t = db.get(TaskRecord, task_id)
        if not t or t.status != "pending":
            return
        params = json.loads(t.params_json or "{}")
        await task_queue.run_task(db, t, lambda: refine_asset(db, t, params))


def _cjk_font(size: int = 40):
    """信息栏中文字体：按平台探测 truetype，全部失败回退默认（中文会变方框但不出错）。"""
    from PIL import ImageFont
    for p in ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simhei.ttf",
              "/System/Library/Fonts/PingFang.ttc",
              "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc"):
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _decorate_sheet(path: str, title: str, subtitle: str = "") -> str:
    """给资产设计图加「真字」标题条，替掉模型画出来的乱码。

    2026-12-06 用户现场：角色设计图上的文字说明全是伪字（"东朔肘本忖待 / 袅掀旭索"）。
    根因不是负面词不够 —— `CHAR_SHEET_SPEC` 里明确写了
    "small handwritten annotation labels beside every element"，
    等于逼着底模去画它根本不会画的字。SDXL / Qwen 的画内文字只能碰运气，
    哪怕碰对了也是英文，中文必崩。

    所以改成分工：**模型只画画面（提示词里已要求 blank panels, no text），
    文字说明由程序写**。这里不遮挡画面，而是在上下加米色边条，
    标题/副标题用系统微软雅黑渲染，100% 正确、永不乱码。
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
        src = Path(path)
        with Image.open(src) as im:
            im = im.convert("RGB")
            w, h = im.size
            top = max(72, int(h * 0.058))
            bot = max(56, int(h * 0.046)) if subtitle else 0
            bg = (243, 236, 221)                      # 与羊皮纸底同色系，接缝不跳
            canvas = Image.new("RGB", (w, h + top + bot), bg)
            canvas.paste(im, (0, top))
            d = ImageDraw.Draw(canvas)
            f_title = _cjk_font(max(26, int(top * 0.46)))
            f_sub = _cjk_font(max(16, int(bot * 0.40))) if subtitle else None
            d.text((int(w * 0.035), int(top * 0.20)), title, font=f_title, fill=(58, 50, 42))
            if subtitle and f_sub is not None:
                tw = d.textlength(subtitle, font=f_sub)
                d.text((w - tw - int(w * 0.035), h + top + int(bot * 0.24)),
                       subtitle, font=f_sub, fill=(120, 108, 92))
            canvas.save(src, quality=95)
        return str(src)
    except Exception as e:
        print(f"[sheet decorate] 叠字失败（不阻断）：{e}")
        return path


async def generate_portrait_composed(db, task, params: dict) -> dict:
    """方案 A：正/侧/背三次单视角出图（同 seed）→ PIL 横向拼三视图 + 面部参考裁切。
    params: project_id/entity_id/slots/style_preset/prefer_tier/model_key/lifelike/lifelike_full"""
    from ..scheduler.queue import update_progress
    import asyncio

    # 【#355】服装槽位为空不许放羊：先补年代/年龄适配的日常装，青少年再挂上衣齿负向。
    slots = _ensure_costume(params.get("slots") or {})
    preset = params.get("style_preset") or "anime_2d"
    lifelike = params.get("lifelike", True)
    full = params.get("lifelike_full", False)

    model_key, model = await pick_model("portrait", params.get("prefer_tier"),
                                        params.get("model_key"),
                                        style_family=style_family(preset),
                                        allowed_families=_supported_families("portrait"))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "sdxl")
    template_name = FAMILY_TEMPLATE.get(family, {}).get("portrait", "char_portrait.json")

    seed = random.randint(0, 2**31 - 1)      # 三视角同 seed，尽量稳住五官
    w, h = (640, 960)
    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(params["project_id"]) / "assets"
    files: list[Path] = []
    # 【#388-P】槽位没写肩甲时，把"凭空长出来的肩部装甲"压掉（正/背会各长一边）
    _neg_extra = char_view_neg_extra(slots, preset)
    _view_neg = f"{NEGATIVE}, {CHAR_VIEW_NEG}" + (f", {_neg_extra}" if _neg_extra else "")

    for i, view in enumerate(("front", "side", "back")):
        update_progress(db, task, 0.05 + i * 0.25, f"生成 {view} 视角（{i + 1}/3）")
        prompt = character_view_prompt(slots, preset, view, lifelike, full)
        # 【#391】背视图单独加"脸不许朝镜头"的负向（见 CHAR_VIEW_NEG_BACK）
        _vn = _view_neg + (f", {CHAR_VIEW_NEG_BACK}" if view == "back" else "")
        try:                                     # 【P44】异性骨相压掉（见 gender_neg）
            from ..style_presets import gender_neg as _gneg
            _g = _gneg(slots)
            if _g:
                _vn += f", {_g}"
        except Exception:
            pass
        overrides = {
            "positive_text": prompt,
            "negative_text": _vn,
            "EmptyLatentImage.width": w,
            "EmptyLatentImage.height": h,
            "KSampler.seed": seed,
        }
        if family == "sdxl":
            overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
        elif family == "flux2_klein":
            overrides["UNETLoader.unet_name"] = model["weight"]
        elif family == "qwen_image":
            # Qwen-Image 走 UNETLoader（diffusion_models 目录）；weight 随注册表可换
            overrides["UNETLoader.unet_name"] = model["weight"]

        wf = comfy.load_template(template_name)

        if view in ("side", "back") and files and family not in ("qwen_image",):
            # 决策 A1 扩展（2026-11-21）：side/back 都不再独立采样——同 seed 独立采样
            # 实测服装漂移（赵总 front 西装 vs side 夹克）。以正面图为条件 img2img 重绘：
            # 服装/身份/体型随条件图锁定，姿势转向靠视角 prompt + denoise 驱动。
            # 参数实测：denoise 0.55 + cfg 5.0 会把写实背面漂成插画 → 0.5/2.5。
            view_cn = "侧面" if view == "side" else "背面"
            update_progress(db, task, 0.3 if view == "side" else 0.55,
                            f"{view_cn}视角：以正面图为条件 img2img 重绘")
            wf = comfy.load_template("refine_img2img.json")
            front_name = await comfy.upload_image(str(files[0]))
            overrides = {
                "positive_text": prompt,
                "negative_text": _view_neg,
                "LoadImage.image": front_name,
                "ImageScale.width": w,
                "ImageScale.height": h,
                "ImageScale.crop": "center",
                # 实测：denoise 0.55 + cfg 5.0 会把写实背面漂成插画（林小满/赵总两例）
                # → 0.5 保背面服从度，cfg 2.5 贴 RealVisXL 写实推荐区间压风格漂移。
                # 2026-12-06 回调：0.5 在 Qwen-Image 上**根本转不了身** —— 拼版出来的
                # 侧面/背面和正面三张一模一样（用户一眼就能看出"三视图是假的"）。
                # 提到 0.65：仍以正面图为条件（服装/身份不漂），但留够自由度做转身。
                "KSampler.seed": seed,
                "KSampler.denoise": 0.65,
                "KSampler.steps": 28,
                "KSampler.cfg": 2.5,
            }
            if family == "sdxl":
                overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
            else:
                # refine_img2img.json 是 SDXL img2img 模板（CheckpointLoaderSimple），
                # 主模型为 flux2 等非 sdxl 家族时，背面 img2img 临时换 sdxl 低档执行
                skey, smodel = await pick_model("portrait", "low", allowed_families={"sdxl"})
                overrides["CheckpointLoaderSimple.ckpt_name"] = smodel["weight"]
            wf = comfy.apply_overrides(wf, overrides)
            out = await comfy.run(wf,
                                  filename_prefix=f"drama_studio/p{params['project_id']}_view_{view}",
                                  save_root=save_root, timeout=600)
            files.extend(out)
            continue

        wf = comfy.apply_overrides(wf, overrides)
        # 2026-12-06：Qwen-Image 走独立采样出侧/背，不用 img2img 续接。
        # 三轮实测：denoise 0.5 → 侧背和正面一模一样（根本不转身，用户一眼看出假）；
        # denoise 0.65 → 转身了但制服漂成 T 恤、裤子变蓝、手里方向盘变形。
        # "姿势"和"服装"在 img2img 里是同一个旋钮，调不出一致+转身。
        # Qwen 对视角词的服从度本来就强（侧脸/背面 prompt 直接响应），
        # 服装一致性交给槽位文字描述，比硬拽 denoise 稳。
        out = await comfy.run(wf,
                              filename_prefix=f"drama_studio/p{params['project_id']}_view_{view}",
                              save_root=save_root, timeout=600)
        files.extend(out)

    proj_id = params["project_id"]
    eid = params.get("entity_id")
    beauty = _beauty_of(db, params)

    # ── 面部特写（胸像）：从正面整身图裁出来，再 img2img 补细节 ──────────────
    # 【#316】旧版把正面图上部 0..0.42 直接放大贴进 660×380 的格子，出来是"糊脸占满
    # 半张板"，三视图的人只有 318px 高 —— 头比人还大，用户说的"比例压缩失衡"就是它。
    # 现在按"头高 = 整身格里的 1.7 倍"反算裁切高度（见 `_bust_crop`），特写格与三视图
    # 格同高，两边的头就对得上了；640×960 里那颗 128px 的头必须重绘才不糊。
    update_progress(db, task, 0.82, "面部特写：正面图裁胸像区并重绘")
    face_bust = None
    try:
        face_bust = await _bust_closeup(comfy, files[0], save_root, seed, proj_id, slots,
                                        preset, model, family, beauty=beauty)
    except Exception as e:                       # 特写失败不毁整张三视图
        print(f"[turn21] bust closeup failed: {e}")

    update_progress(db, task, 0.90, "PIL 拼版：21:9 面部特写 + 三视图 + 信息栏")
    name = params.get("entity_name") or ""
    eth_label = ""
    eth_v = (slots.get("ethnicity") or "").strip().lower()
    if eth_v:
        from ..style_presets import ETHNICITY_PRESETS
        eth_label = ETHNICITY_PRESETS.get(eth_v, (eth_v, ""))[0]
    sheet_path, face_path = _compose_turn21(files[:3], face_bust, proj_id, eid, seed,
                                            name, eth_label)
    # 【#421】脸锁不再从"胸像里再裁一个正方形"（那一步会在下巴处切断），
    # 直接回正面立绘、按 SCRFD 的人脸框裁 512×512 —— 脸锁要的是"一张能认出是谁的脸"。
    try:
        _face_lock_crop(files[0], face_path)
    except Exception as e:
        print(f"[#421] face_lock crop failed: {e}", flush=True)
    # 【#362】把"这个角色的正/侧/背是哪三张"落账：立绘文件名里**没有版本 hash**，
    # 脸锁与立绘只能靠生成时记下的这份索引关联（否则全景"优先喂立绘"永远查不到图）。
    if eid is not None and len(files) >= 3:
        try:
            from .shot_service import _view_index_write
            _view_index_write(save_root, eid, files[0], files[1], files[2],
                              sheet_path, face_path)
        except Exception as e:
            print(f"[#362] 写立绘索引失败（不阻断）：{e}", flush=True)

    update_progress(db, task, 0.95, "写入资产库")
    await comfy.free_memory()
    saved = []
    _meta = {"compose": "A", "layout": "turn21x9", "ratio": "21:9",
             "views": ["front", "side", "back"], "face_from": "bust",
             "entity_type": "character", "entity_id": eid,
             "seed": seed, "model_key": model_key}
    for path, kind in ((sheet_path, "base_look"), (face_path, "face_ref")):
        img = AssetImage(project_id=proj_id, kind=kind, character_id=eid,
                         file_path=str(path),
                         prompt=character_view_prompt(slots, preset, "front", lifelike, full),
                         meta_json=json.dumps(_meta, ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": kind})

    # 脸锁跟着新图走（与 board 通道同一套规则：只覆盖"自动生成的 face"）
    try:
        from ..db import Character as _Char
        ch = db.get(_Char, int(eid)) if eid is not None else None
        if ch is not None and face_path.exists():
            cur = (getattr(ch, "face_lock_path", "") or "").strip()
            auto_locked = (not cur) or (f"_portrait{int(eid)}_face_" in Path(cur).name)
            if auto_locked:
                ch.face_lock_path = str(face_path)
                db.commit()
                print(f"[turn21] 角色#{eid} 自动脸锁 -> {face_path.name}")
    except Exception as e:
        print(f"[turn21] auto face_lock failed: {e}")
    return {"assets": saved, "model_key": model_key, "compose": "A", "layout": "turn21x9"}


# ── B3-② 左视立绘（270°）─────────────────────────────────────────────
# 为什么单独出一张：环绕验收里 270° 原来是把 side 立绘水平镜像，代价是交领/右衽、
# 单侧配饰、衣摆开衩这些**不对称**结构被整体翻反 —— 国风戏里那是身份细节，翻反了
# 就等于换了一件衣服，验收表反而会骗人。补一张真正的左视立绘（朝向相反、不是翻转），
# 270° 就有了自己的底图。
#
# 通道选择：跟三视图的 side/back 同一条路 —— **独立采样**（Qwen-Image 对视角词服从度高，
# 服装一致性交给槽位文字），不走 Qwen-Edit 旋转。旋转类编辑在 640×960 全身上会留
# 半透明重影（v1/v2 两版提示词实测），而这里要的恰恰是"零重影"。
async def generate_left_view(db, task, params: dict) -> dict:
    """给一个已有三视图的角色补一张左视（270°）立绘。

    params: {project_id, entity_id, entity_name, style_preset, lifelike,
             lifelike_full, slots, prefer_tier?, model_key?, seed?}
    """
    from ..scheduler.queue import update_progress

    pid = int(params["project_id"])
    eid = params.get("entity_id")
    if eid is None:
        raise ValueError("缺少 entity_id（左视立绘只能给已存在的角色补）")
    preset = params.get("style_preset") or "anime_2d"
    slots = params.get("slots") or {}
    if not slots:
        raise ValueError("角色槽位为空（先出三视图，左侧视图要与三视图同一套词）")
    lifelike = bool(params.get("lifelike", True))
    full = bool(params.get("lifelike_full", False))

    model_key, model = await pick_model("portrait", params.get("prefer_tier"),
                                        params.get("model_key"),
                                        style_family=style_family(preset),
                                        allowed_families=_supported_families("portrait"))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "sdxl")
    template_name = FAMILY_TEMPLATE.get(family, {}).get("portrait", "char_portrait.json")

    seed = int(params.get("seed") or 0) or random.randint(0, 2 ** 31 - 1)
    w, h = 640, 960
    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(pid) / "assets"
    save_root.mkdir(parents=True, exist_ok=True)

    update_progress(db, task, 0.1, "左视立绘（270°）：独立采样，不做镜像、不做旋转编辑")
    prompt = character_view_prompt(slots, preset, "left", lifelike, full)
    neg = f"{NEGATIVE}, {CHAR_VIEW_NEG}"
    extra = char_view_neg_extra(slots, preset)
    if extra:
        neg += f", {extra}"
    overrides = {
        "positive_text": prompt,
        "negative_text": neg,
        "EmptyLatentImage.width": w,
        "EmptyLatentImage.height": h,
        "KSampler.seed": seed,
    }
    if family == "sdxl":
        overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
    elif family in ("flux2_klein", "qwen_image"):
        overrides["UNETLoader.unet_name"] = model["weight"]

    wf = comfy.apply_overrides(comfy.load_template(template_name), overrides)
    out = await comfy.run(wf, filename_prefix=f"drama_studio/p{pid}_view_left",
                          save_root=save_root, timeout=600)
    if not out:
        raise RuntimeError("左视立绘没有产出文件（ComfyUI 返回空）")
    path = Path(out[0])

    # 记进立绘索引（只补 left 这一格，front/side/back 不动）
    try:
        from .shot_service import _view_index_patch
        _view_index_patch(save_root, eid, left=path.name)
    except Exception as e:
        print(f"[B3] 写 left 索引失败（不阻断）：{e}", flush=True)

    img = AssetImage(project_id=pid, kind="base_look", character_id=int(eid),
                     file_path=str(path), prompt=prompt,
                     meta_json=json.dumps({"compose": "left_view", "view": "left",
                                           "ratio": "2:3", "views": ["left"],
                                           "entity_type": "character", "entity_id": int(eid),
                                           "seed": seed, "model_key": model_key},
                                          ensure_ascii=False))
    db.add(img)
    db.commit()
    db.refresh(img)
    update_progress(db, task, 1.0, "左视立绘完成")
    await comfy.free_memory()
    return {"asset_id": img.id, "character_id": int(eid), "path": str(path),
            "view": "left", "model_key": model_key, "seed": seed}


# ── #362 角色衣橱：一个角色 8 套服装（换装用）─────────────────────────────
# 用户口径：「像场景设计图组合一样，在角色"三视图+特写"图这边再加一组关联角色人物的
# 8 个服装图，用于不同场景换装。」
# 为什么不是"平铺服装图"：分镜要的是"这个人穿着这套衣服"——平铺的衣物图进首帧只会
# 把衣服画成一堆布料。所以每张都是**同一张脸、同一个体型、同一个画风、立姿正面全身**，
# 只有衣服在换，直接可以当首帧/合成图的换装参考喂进去。
WARDROBE_ANCIENT = [
    ("daily", "日常常服", "a simple everyday long robe in muted {pal}, hemp cloth, cloth sash at the waist, "
                          "soft cloth boots, no armor"),
    ("battle", "战斗劲装", "a fitted combat outfit with narrow sleeves and a tight waist sash, leather bracers, "
                           "small lamellar shoulder plates, hair tied up tight, sturdy boots"),
    ("formal", "礼宴华服", "an ornate layered ceremonial robe with wide sleeves, subtle woven pattern, "
                           "jade pendant at the belt, embroidered collar"),
    ("night", "夜行黑衣", "an all-black close-fitting night-walking robe, narrow sleeves, cloth sash, "
                          "plain high crossed collar, cloth straps crossed over the chest, "
                          "soft-soled cloth boots, no head covering, natural visible face"),
    ("sect", "宗门制服", "a sect disciple uniform robe with crossed collar, the sect emblem embroidered on the chest, "
                         "white inner collar, straight hem, cloth boots"),
    ("worn", "粗布旧衣", "a worn patched hemp robe, frayed cuffs and hem, rope belt, dust on the fabric, "
                         "mended with visible stitches"),
    ("cloak", "厚裘斗篷", "a heavy fur-lined cloak over a plain long robe, thick collar, snow boots, "
                          "the cloak hangs open at the front"),
    ("inner", "寝衣内衫", "a plain pale inner robe worn loose, soft cloth sash, no outer layers, cloth socks, "
                          "hair untied and down"),
]

# 固定槽位号（两套词表 key 一致），文件名按它编号，不跟循环下标走
_WARDROBE_SLOT = {k: i + 1 for i, (k, _l, _en) in enumerate(WARDROBE_ANCIENT)}


WARDROBE_MODERN = [
    ("daily", "日常便装", "a casual everyday shirt with an open jacket, plain trousers, sneakers"),
    ("battle", "行动装备", "a tactical jacket with straps and pouches, fingerless gloves, cargo trousers, "
                           "sturdy boots"),
    ("formal", "正装礼服", "a tailored dark suit with a crisp shirt, no tie, polished leather shoes"),
    ("night", "夜行黑衣", "an all-black hooded outfit, gloves, slim trousers, soft-soled shoes"),
    ("sect", "职业制服", "a work uniform that matches the character's job, badge on the chest, "
                         "plain shirt underneath"),
    ("worn", "旧衣磨破", "a faded worn t-shirt, scuffed jacket, ripped jeans, dusty shoes"),
    ("cloak", "长风衣", "a long wool overcoat over a knit sweater, scarf, boots"),
    ("inner", "家居服", "a loose cotton home outfit, soft pants, slippers, relaxed"),
]

# 【#362 五次修·踩坑】别在负向里堆「脸」相关的词。夜行黑衣重出时负向同时含
# "different face" + "face covered / veil over the face"，正负两张脸互相拽，模型
# 直接把脸画成一个空白椭圆（asset 3230）——比戴口罩还糟。负向只留「换人/多余人/
# 画幅/排版」这四类，服装本身的问题靠正向词条解决。
_WARDROBE_NEG = ("a different character, another person's face, extra person, two people, "
                 "second figure, reflection copy, "
                 "cropped feet, cut off at the ankles, bare feet, "
                 "collage, multiple views, grid, split panels, text, watermark, logo, "
                 "full body sheet, character sheet, color palette, arrows, annotations")


def _era_neg(era: str) -> str:
    """【#362 实测补丁】古代词条里写了「胸前一对手工布带」，模型照样画成现代战术
    背带 + 钉扣皮带 + 军靴（P23 夜行黑衣首版即此）。时代感靠负向词硬压。"""
    if era != "ancient":
        return ""
    return (", modern tactical gear, nylon webbing, plastic buckles, metal D-rings, "
            "zippers, cargo trousers, combat boots, tactical vest, shoulder holster, "
            "military uniform, wristwatch, modern footwear")


def _palette_of(slots: dict) -> str:
    """从角色现有服装槽里抽颜色词，保证 8 套衣服和角色原设定同一个色系。

    【#363 P24 现场】只认英文色名，而本项目槽位是中文写的（「黑色风衣」「灰夹克」），
    于是全部落到 "deep ink and off-white" 兜底色——8 套衣服与角色设定脱色。
    补一张中文色名映射（按词长从长到短匹配，避免「米白」被「白」抢走）。
    """
    import re as _re
    blob = " ".join(str(slots.get(k) or "") for k in ("clothing", "appearance", "identity")).lower()
    hits = [w for w in ("black", "white", "grey", "gray", "brown", "blue", "red", "green",
                        "beige", "cream", "crimson", "navy", "ink", "silver", "gold")
            if _re.search(rf"\b{w}\b", blob)]
    _zh = {"米白": "cream", "藏青": "navy", "深灰": "grey", "浅灰": "grey", "墨绿": "green",
           "酒红": "crimson", "黑": "black", "白": "white", "灰": "grey", "褐": "brown",
           "棕": "brown", "蓝": "blue", "红": "red", "绿": "green", "银": "silver",
           "金": "gold", "米": "beige"}
    _b = blob.replace("黑眼圈", "").replace("金属", "").replace("黑影", "")
    for zh in sorted(_zh, key=len, reverse=True):
        # 「黑眼圈」「金属」「金色 logo」这类不是服装色：先摘掉再匹配
        if zh in _b:
            en = _zh[zh]
            if en not in hits:
                hits.append(en)
            _b = _b.replace(zh, " ")     # 长词吃掉短词：米白 之后不再算 白/米
    if not hits:
        return "deep ink and off-white"
    return ", ".join(dict.fromkeys(hits[:3]))


def _era_of(db, project_id: int, slots: dict, name: str) -> str:
    """古装 / 现代：按角色槽位 + 剧名先判，判不出再看项目风格锁。"""
    from .prompt_optimizer import _premodern
    blob = " ".join(str(slots.get(k) or "") for k in ("clothing", "identity", "appearance"))
    try:
        if _premodern({"scene_name": name, "image_prompt": blob, "characters": name}):
            return "ancient"
    except Exception:
        pass
    low = blob.lower()
    if any(k in blob for k in ("袍", "衫", "裙", "裳", "襟", "袖", "靴", "冠", "簪")):
        return "ancient"
    if any(k in low for k in ("shirt", "suit", "jeans", "hoodie", "jacket", "uniform")):
        return "modern"
    try:
        proj = db.get(Project, project_id)
        preset = str(getattr(proj, "style_preset", "") or "")
        if any(k in preset for k in ("xianxia", "wuxia", "guofeng", "ancient")):
            return "ancient"
    except Exception:
        pass
    return "modern"


def _face_ref_of(ch, front: str, tag: str = "faceref") -> str:
    """这个角色的「面部特写」文件路径 —— 服装 / 习惯动作 / 道具配饰 / 常用表情 四处的硬参考。

    【用户口径 2026-12-29】「服装、习惯动作、道具配饰应该锁死人物面部特写；常用表情
    应该在人物面部特写的基础上进行微调。」所以这四条链路都必须拿到同一张脸特写：
      1. 优先 `characters.face_lock_path`（出三视图 / 手动设锚点时落的，已是肩线以上特写）；
      2. 没有脸锁（老项目、手动上传图、脸锁文件被删）时，从正面全身立绘**现抠一张**：
         SCRFD 量脸框后按 4:5 外扩到"头 + 颈肩"，存到系统临时目录（不污染资产库）。
    旧口径是"没有脸锁就只喂立绘"，实测同组 8 张能出 3~5 种脸 —— 这正是要修的东西。
    """
    p = str(getattr(ch, "face_lock_path", "") or "")
    if p and Path(p).is_file():
        return p
    if not front or not Path(front).is_file():
        return ""
    try:
        from PIL import Image, ImageFilter
        from . import face_sim
        box = face_sim.face_crop_box(front, pad=0.9) if face_sim.available() else None
        with Image.open(front) as im0:
            im = im0.convert("RGB")
        W, H = im.size
        if box:
            x1, y1, x2, y2 = box
            cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
            w, h = max(32, x2 - x1), max(32, y2 - y1)
            # 统一成 4:5（832×1024 的比例），宁可多带衣领也不切头顶
            want_w, want_h = w, w * 1.25
            if want_h < h:
                want_h, want_w = h, h / 1.25
            X1 = int(max(0, min(W - want_w, cx - want_w / 2)))
            Y1 = int(max(0, min(H - want_h, cy - want_h * 0.42)))
            im = im.crop((X1, Y1, int(min(W, X1 + want_w)), int(min(H, Y1 + want_h))))
        else:
            # 检出不到脸：取上部中央（立绘口径下头在这个位置），比整张图当脸参考强
            im = im.crop((int(W * 0.28), int(H * 0.02), int(W * 0.72), int(H * 0.02 + H * 0.55)))
        if im.width > 900:
            im = im.resize((900, int(round(im.height * 900 / im.width))), Image.LANCZOS)
        elif im.width < 640:
            # 立绘只有 640×960 时脸框裁出来才 ~200 px，直接当 init 会糊成马赛克
            # （=拿一张低清图当全片身份参考）。拉到 640 宽再补一档锐化。
            im = im.resize((640, int(round(im.height * 640 / im.width))), Image.LANCZOS)
            im = im.filter(ImageFilter.UnsharpMask(radius=1.4, percent=70, threshold=2))
        cid = int(getattr(ch, "id", 0) or 0)
        out = Path(tempfile.gettempdir()) / "drama_studio_face" / f"c{cid}_{tag}.png"
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out)
        print(f"[face_ref] 角色#{cid} 无脸锁，从立绘现抠面部特写 -> {out.name}", flush=True)
        return str(out)
    except Exception as e:
        print(f"[face_ref] 现抠面部特写失败（回落只喂立绘）：{e}", flush=True)
        return ""


def _wardrobe_prompt(slots: dict, preset: str, outfit_en: str, palette: str, era: str,
                     face_first: bool = True, edit: bool = False) -> str:
    lock = ""
    try:
        lock = style_lock_for("character", preset)
    except Exception:
        lock = ""
    who = str(slots.get("identity") or "").strip()
    era_clause = ("period-accurate ancient Chinese tailoring, layered fabric, natural drape"
                  if era == "ancient" else "contemporary tailoring, real fabric texture")
    if edit:
        # edit 通道（Edit-2511）：image1 是立绘、image2 是面部特写。指令式写法——
        # 只允许动衣服，"其余一切不变"必须明写，否则 2511 会顺手把姿势/背景一起重画。
        parts = [
            lock,
            f"Change only the clothing of the figure in image 1 into {outfit_en}; "
            f"keep everything else exactly the same, {who}".strip(),
            f"the new outfit uses this colour palette: {palette}, {era_clause}",
            ("keep the face exactly identical to the close-up in image 2: the same eye shape, "
             "the same iris colour, the same nose, mouth, jawline and cheekbones, the same skin tone "
             "and the same apparent age, do not beautify and do not change the facial proportions"),
            "keep the same pose, the same body build, the same height, the same hairstyle, "
            "the same camera framing and the same plain light grey studio background of image 1",
            # 【2026-12-29 修·残影】实测「只换衣服」会被 2511 理解成"在新衣服上再叠一层"：
            # 项目 43 日常常服重出时，长袍裙摆和原裤装同时出现，下半身成了一片半透明叠加层。
            # 必须明写"旧衣服整件消失、只剩一层布"，否则负向词（ghost / afterimage）压不住。
            "the original garment is fully replaced and gone: no part of the old clothing remains, "
            "no translucent overlay, no second layer of fabric, no overlapping skirt or hem, "
            "only one single opaque layer of clean cloth on the whole body",
            # 【2026-12-29 修·参考图泄漏】image2 是脸特写（近景、和全身图不同尺度），2511 会把它
            # 当成"画面里的第二个对象"拓印成一大团半透明头像（禾禾宗门制服/战斗劲装实测，左后方
            # 整片淡影 = image2 的脸）。必须显式声明它只是脸部参考、不许出现在画面里。
            "image 2 is a face reference only: do not paint image 2 itself into the picture, "
            "no large face, no half-transparent head, no portrait outline, no second head anywhere, "
            "the background stays empty plain light grey with nothing but the single figure",
            "full body, standing straight, front view, arms relaxed at the sides, single figure, "
            "whole figure in frame with space above the head and below the feet",
            "soft even lighting, the face is clearly rendered with natural eyes, nose and mouth",
        ]
        # 【#419】用户给的 14 张形象/服饰卡都把这些写进**正向**（程序原来只有负向）：
        # 不持物 / 无武器 / 无伤。定妆照带武器或血迹，后续所有镜头都要背这个包袱。
        parts.append(_look_constraints())
        _extra = _look_detail(slots)
        if _extra:
            parts.append(_extra)
        try:
            from .costume_card import clause_of
            _c = clause_of((slots or {}).get("costume_card") or {})
            if _c:
                parts.insert(2, f"garment spec (must match item by item): {_c}")
        except Exception:
            pass
        return ", ".join(x for x in parts if x)
    parts = [
        lock,
        f"the same person as in image_1 and image_2, {who}".strip(),
        "full body, standing straight, front view, arms relaxed at the sides, whole figure in frame "
        "with space above the head and below the feet, keep the same body build and stance",
        f"wearing {outfit_en}",
        f"colour palette: {palette}, {era_clause}",
        # 【2026-12-29 锁脸口径】image_1 是面部特写、image_2 是正面全身立绘：
        # 五官/脸型/肤色/年纪只能抄 image_1（立绘上脸只占几十像素，抄不出五官差异），
        # 发型/体型/身高抄 image_2。旧句统一写成"对 image_1 保持一致"，
        # 等于让模型拿一张脸图去对身高和体型 —— 实测脸型会跟着走样。
        (("keep the face exactly identical to the close-up in image_1: the same eye shape, "
          "the same iris colour, the same nose, mouth, jawline and cheekbones, the same skin tone "
          "and the same apparent age; keep the hairstyle, body build and height consistent with image_2")
         if face_first else
         ("keep the face, hairstyle, body build, height and skin tone exactly identical to image_1")),
        "single figure, plain light grey studio background, soft even lighting",
        "the face is clearly rendered with natural eyes, nose and mouth, "
        "the facial proportions are not altered, the face is not beautified",
    ]
    # 【B1】有服装拆解卡就把 11 项部件拼进去：一句 outfit 概述撑不住"领型/袖型/鞋"这三处
    # 形制漂移高发点，卡面把每一处都写死（同一套衣服才可能两镜长得一样）。
    try:
        from .costume_card import clause_of
        _card = (slots or {}).get("costume_card") or {}
        _c = clause_of(_card)
        if _c:
            parts.insert(4, f"garment spec (must match item by item): {_c}")
    except Exception:
        pass
    # 【#419】正向约束句 + 肤/发冠/妆造三段（形象卡口径）。老项目这三段为空时不加词。
    parts.append(_look_constraints())
    _extra = _look_detail(slots)
    if _extra:
        parts.insert(5, _extra)
    return ", ".join(x for x in parts if x)


def _look_audit(ch, slots: dict) -> None:
    """【#419】形象/服饰卡体检（只打日志，不改数据）。`look_library.format_audit` 无问题返回空串。

    【#420】补图 05 的出图前清单：六项一致性矩阵缺哪项、固定识别点是什么。
    只打日志——出图前发现缺锚点，比出图后被质检判 identity fail 便宜得多。
    """
    try:
        from .look_library import audit_figure, audit_outfit, format_audit
        for rep in (audit_figure(slots),
                    audit_outfit((slots or {}).get("costume_card") or {})):
            line = format_audit(rep)
            if line:
                print(f"  {getattr(ch, 'name', '')} {line}", flush=True)
    except Exception as e:
        print(f"[#419] 体检跳过：{e}", flush=True)
    try:
        from .consistency_lib import carry_clause, carry_of, coverage
        miss = [v["cn"] for v in coverage(slots or {}).values() if not v["ok"]]
        if miss:
            print(f"  {getattr(ch, 'name', '')} 六项一致性缺：{'、'.join(miss)}", flush=True)
        _c = carry_of(slots or {})
        if _c:
            print(f"  {getattr(ch, 'name', '')} 固定识别点：{_c} → {carry_clause(slots, 4)}"
                  f"（每镜必带）", flush=True)
    except Exception as e:
        print(f"[#420] 一致性清单跳过：{e}", flush=True)


def _look_constraints() -> str:
    """【#419】定妆照的正向约束：不持物 / 无武器 / 无伤（图里写正向，程序原来只写负向）。"""
    try:
        from .look_library import CONSTRAINT_BITS
        return ", ".join(CONSTRAINT_BITS[k] for k in ("no_props", "no_weapon", "no_injury"))
    except Exception:
        return ""


def _look_detail(slots: dict) -> str:
    """【#419】肤 / 发冠 / 妆造 三段拼句（形象卡里有、旧槽位里没有的三处锚点）。"""
    slots = slots if isinstance(slots, dict) else {}
    bits = []
    for key, label in (("skin", "skin"), ("headdress", "headpiece on the head"),
                       ("makeup", "makeup")):
        v = str(slots.get(key) or "").strip()
        if v:
            bits.append(f"{label}: {v}, keep exactly the same")
    return ", ".join(bits)


async def generate_character_wardrobe(db, task, params: dict) -> dict:
    """给一个角色出 8 套服装定妆图（同一张脸，只换衣服），落 `AssetImage.kind="wardrobe"`。

    params: project_id / character_id / keys(可选，只重出某几套) / redo / seed
    """
    from ..db import Character, Project
    from ..scheduler.queue import update_progress

    pid = int(params["project_id"])
    cid = int(params["character_id"])
    ch = db.get(Character, cid)
    if ch is None:
        raise RuntimeError(f"角色 {cid} 不存在")
    try:
        slots = json.loads(ch.prompt_json or "{}")
    except Exception:
        slots = {}
    if not isinstance(slots, dict):
        slots = {}
    try:
        proj = db.get(Project, pid)
        preset = str(getattr(proj, "style_preset", "") or "anime_2d")
    except Exception:
        preset = "anime_2d"

    era = _era_of(db, pid, slots, ch.name)
    table = WARDROBE_ANCIENT if era == "ancient" else WARDROBE_MODERN
    _look_audit(ch, slots)  # 【#419】出图前体检：缺项/武器/层次腰束裙型缺失，只打日志不动数据
    palette = _palette_of(slots)
    only = params.get("keys") or []
    if isinstance(only, str):
        only = [x.strip() for x in only.split(",") if x.strip()]
    if only:
        table = [t for t in table if t[0] in only]

    # 两个输入：正面全身立绘（定体型/发型/画风）+ 脸裁图（定五官）
    from .shot_service import (_outfit_ref_for, _latest_front_board,
                               _qwen_t2i, _inject_ref_nodes)
    front = ""
    face = _face_ref_of(ch, "", tag="wardrobe_face")   # 有脸锁就直接拿；没有先返回空
    if face and Path(face).exists():
        front = _outfit_ref_for(face) or ""
    if not front:
        front = _latest_front_board(db, cid) or ""
    if not front or not Path(front).exists():
        raise RuntimeError(f"角色「{ch.name}」没有可用的正面全身立绘，先出三视图再生成服装")
    if not face:
        # 脸锁缺失 / 文件被删：从刚拿到的正面立绘现抠一张面部特写（锁脸口径见 _face_ref_of）
        face = _face_ref_of(ch, front, tag="wardrobe_face")
    # 【#362 四次修】脸裁图放 image_1、立绘放 image_2：Qwen 对第一张参考图的权重
    # 明显更重——夜行黑衣重出时脸直接换成另一个人（asset 3229），改成脸优先。
    imgs = [front]
    face_first = False
    if face and Path(face).exists() and Path(face).name != Path(front).name:
        imgs = [face, front]
        face_first = True

    # 【#362 二次修·性能】原用 FP8 Edit-2511（staged 19.5GB）跑 8G 卡：实测首步就
    # 18~30 s/it，20 步 = 6~10 分钟/张、8 套近一小时，第二张起还会在 RAM/VRAM 之间反复
    # 换页卡死。改用快档 Qwen-Image 2.1 int8 + `char_qwen_img2img.json`（同尺寸 70~80s/张），
    # 身份锁改成两路输入：
    #   init（LoadImage→VAEEncode, denoise 0.6）= 正面全身立绘 → 保体型/发型/画风/站姿；
    #   image_1（TextEncodeQwenImage21.images）= 脸裁图 → 保五官。
    # 语义编辑强度比 Edit-2511 弱，但 8 套是「换衣服」不是「换场景」，0.6 去噪够用。
    # 【2026-12-29 锁脸口径】衣橱通道可切换：
    #   edit = Edit-2511 双图编辑（image1=立绘、image2=面部特写，指令只换衣服，约 250 s/张）→ 默认；
    #   t2i  = 旧快档（Qwen-Image 2.1 int8 文生图 + 脸/立绘两路参考，约 45~80 s/张）。
    # 默认给 edit 是因为用户口径要求"服装锁死面部特写"：t2i 实测（project 43 禾禾）80 s 出图
    # 但脸直接画成 20 岁盘发成年女性，参考图只是弱条件；edit 实测同一张脸（麻花辫/13~14 岁）。
    # 代价：8 套从 ~6 分钟涨到 ~35 分钟/角色，冷启动首张还要多等 4~6 分钟模型加载，
    # 所以下面 edit 分支的 timeout 提到 1800 s（900 s 曾在冷启动时把首张 KSampler 打断）。
    wmode = str(params.get("mode") or "").strip().lower()
    if wmode not in ("t2i", "edit"):
        wmode = "edit"
    if wmode == "edit":
        model_key, model = await pick_model("image_edit", "high", model_key="img_qwen_edit_2511",
                                            allowed_families=frozenset(("qwen_image_edit",)))
    else:
        model_key, model = await pick_model("image_edit", "high", model_key="img_qwen_image",
                                            allowed_families=frozenset(("qwen_image",)))
    task.model_key = model_key
    task.vram_gb = model.get("vram_gb", 13.5)
    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(pid) / "assets"
    save_root.mkdir(parents=True, exist_ok=True)

    saved = []
    total = max(1, len(table))
    for i, (key, label, outfit_en) in enumerate(table):
        # 【#362】取消要真停：任务被置 cancelled 后旧协程曾继续把剩下 7 套全排进
        # ComfyUI 队列（上一版实测，取消后仍跑了 20s/it 的孤儿作业占满 GPU）。
        try:
            db.refresh(task)
            if str(getattr(task, "status", "") or "") in ("cancelled", "failed"):
                print(f"[#362] {ch.name} 衣橱任务已取消，停在 {i}/{total}", flush=True)
                return {"character_id": cid, "saved": saved, "cancelled": True}
        except Exception:
            pass
        update_progress(db, task, i / (total + 0.6), f"服装 {i + 1}/{total}：{label}")
        prompt = _wardrobe_prompt(slots, preset, outfit_en.format(pal=palette), palette, era,
                                  face_first=face_first, edit=(wmode == "edit"))
        seed = int(params.get("seed") or 0) or random.randint(0, 2**31 - 1)
        # 文件名用固定槽位号，不能拿循环下标（keys=["night"] 时会把夜行衣写成 _01，
        # 和日常常服撞名，人和文件对不上）
        slot = _WARDROBE_SLOT.get(key, i + 1)
        prefix = f"drama_studio/p{pid}_wardrobe_{cid}_{slot:02d}"
        try:
            if wmode == "edit":
                # 【2026-12-29 锁脸口径】Edit 2511 双图：image1=正面全身立绘（保体型/发型/
                # 画风/站姿），image2=面部特写（钉五官）。指令只换衣服，其余一律不变。
                # 注意 _qwen_edit_two 是本模块自己的函数（不在 shot_service 里）。
                # 【2026-12-29 修·残影续】正向里已写"旧衣整件消失、只有一层不透明布"，
                # 负向再补"双层/半透明/裙摆叠影"，两头夹一层，专治下半身透视叠加。
                p = await _qwen_edit_two(comfy, model, prompt, _WARDROBE_NEG + _era_neg(era)
                                         + ", ghost, semi-transparent figure, double exposure, "
                                           "afterimage, a second figure, "
                                           "outline of the original clothing, "
                                           "two layers of clothing, translucent garment, "
                                           "see-through skirt, overlapping hem, double outfit, "
                                           "large face in the background, ghost face, faded head, "
                                           "portrait of the reference image, collage",
                                         front, (face if face and Path(face).exists() else None),
                                         832, 1216, seed, save_root, prefix, timeout=1800)
            else:
                # 【#362 三次修】不用 img2img 了：第一张实测（wardrobe_55_01）虽然衣服对，
                # 但 0.6 去噪把立绘底子里的「仙山 + 云雾 + 背后长剑」整片带了过来，
                # 衣服也基本还是原来那件。改成**纯文生图 + 两张参考图**
                # （image_1 面部特写定五官，image_2 正面全身立绘定体型/发型/画风），
                # 背景、构图、服装全部由文字重新生成，不再继承底图。
                p = await _qwen_t2i(comfy, model, prompt, _WARDROBE_NEG + _era_neg(era),
                                    [str(x) for x in imgs], 832, 1216, seed,
                                    save_root, prefix)
            out = [p]
        except Exception as e:
            print(f"[#362] {ch.name} 服装「{label}」失败（继续下一套）：{e}", flush=True)
            continue
        if not out:
            continue
        p = Path(out[0])
        meta = {"kind": "wardrobe", "era": era, "outfit_key": key, "label": label,
                "seed": seed, "character_id": cid, "entity_type": "character",
                "entity_id": cid, "refs": [str(x) for x in imgs]}
        img = AssetImage(project_id=pid, kind="wardrobe", character_id=cid,
                         file_path=str(p), prompt=prompt,
                         meta_json=json.dumps(meta, ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "path": str(p), "key": key, "label": label})

    update_progress(db, task, 0.97, f"衣橱完成 {len(saved)}/{total}（{era}）")
    try:
        await comfy.free_memory()
    except Exception:
        pass
    print(f"[#362] {ch.name} 衣橱：{len(saved)}/{total} 套（{era}，参考 {len(imgs)} 张）", flush=True)
    return {"character_id": cid, "name": ch.name, "era": era,
            "outfits": saved, "total": total}


def wardrobe_of(db, cid: int) -> list[dict]:
    """某角色已有的服装图（按 outfit_key 去重，保留最新一套）。"""
    from sqlalchemy import select as _sel
    rows = db.scalars(_sel(AssetImage).where(
        AssetImage.character_id == cid, AssetImage.kind == "wardrobe")
        .order_by(AssetImage.id.desc())).all()
    seen, out = set(), []
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        key = str(meta.get("outfit_key") or r.id)
        if key in seen:
            continue
        seen.add(key)
        out.append({"path": r.file_path, "key": key,
                    "label": str(meta.get("label") or key), "asset_id": r.id,
                    "era": meta.get("era") or ""})
    order = {k: i for i, (k, _, _) in enumerate(WARDROBE_ANCIENT)}
    out.sort(key=lambda x: order.get(x["key"], 99))
    return out


# ── #381 角色锚点库：习惯动作 / 常用表情 / 随身道具配饰，各 8 项 ────────────
# 用户口径：「如服装一样关联角色那般，增加该角色不重样的习惯动作 8 个、不重样的
# 常用表情 8 个、不重样的常用道具配饰 8 个。这些之后在生图时可以作为角色锚点，
# 互相搭配生成更形象的角色。」
#
# 三条设计约束（照衣橱那套踩过的坑定）：
# 1. **同一张脸**：动作/配饰图都吃「脸裁图 + 正面全身立绘」两路参考，只换姿势与随身物；
#    表情图只吃脸裁图（胸像），否则模型会把"表情"画成"换个人"。
# 2. **一项一个意思，绝不重复**：8 项之间动作部位/肌肉/物件都不许撞（用户明确要"不重样"）。
#    撞了等于同一个锚点出现两次，搭配时互相打架。
# 3. **正向词里不写 no / 不写否定**：`no sword` 会被当成名词画出一把剑（本项目老毛病）。
#    不想要的东西一律进 negative。
#
# anchor_en 是"锚点句"：在别处生图时可以直接拼进正向提示词，比中文机翻可靠。
CHAR_ACTIONS_ANCIENT = [
    ("sleeve", "整袖拢手", "standing, both hands tucked into opposite sleeves in front of the chest, "
                           "shoulders relaxed, chin slightly lowered, calm and self-possessed"),
    ("behind", "背手而立", "standing, both hands clasped behind the back, chest open, weight on one leg, "
                           "looking straight ahead, quiet authority"),
    # 原「按剑而立」：edit 通道不会凭空补出剑（立绘本来没有剑），出成双手垂站 → 换成抱臂。
    # 'sword' 这个键留给「随身配饰」组的佩剑，两处不重样。
    ("arms", "抱臂而立", "standing, arms folded across the chest, one hand gripping the opposite upper arm, "
                         "weight on one leg, chin slightly lifted, cool and watchful"),
    # 拂袖：写「mid-turn」会出成侧身 45° + 一大团半透明重影（原站姿没消干净），
    # 改成身体朝前、只让一侧袖子外扫，位移小了重影就没了
    ("flick", "拂袖转身", "standing with the body facing front, one arm swept outward to the side so the wide "
                          "sleeve swings up and the fabric flares, robe hem lifted by the motion, "
                          "head turned slightly to look aside"),
    ("drink", "举壶仰饮", "one hand raising a wine gourd to the mouth, head tilted back slightly, "
                          "the other arm hanging down, elbow up"),
    ("kneel", "单膝点地", "kneeling on one knee, one hand braced on the ground for support, "
                          "the other forearm resting on the raised knee, head lifted"),
    # 原「双指掐诀」：Qwen edit 画不准"中指食指并拢、其余收进掌心"，两次都出成普通举手 → 换竖掌。
    # 整只手做单位、手指并拢朝上，是这个模型唯一稳定能画对的手型。
    ("mudra", "单掌竖胸", "standing, right palm raised vertically in front of the chest with the fingers "
                          "together pointing straight up and the palm facing outward, elbow tucked in, "
                          "left hand held at the waist, chin slightly lowered, solemn"),
    # 原「负手缓行」：单图 edit 只改站姿不搬腿，出成正面站着 → 换成作揖（手与上身变化大、古装常用）
    ("salute", "拱手作揖", "standing, both hands clasped together in front of the chest in a cupped-fist salute, "
                           "elbows slightly out, upper body inclined forward, head lowered a little, respectful"),
]

CHAR_ACTIONS_MODERN = [
    ("pocket", "双手插兜", "standing, both hands in the jacket pockets, shoulders slightly hunched, "
                           "chin tucked, casual and guarded"),
    ("phone", "低头看手机", "standing, holding a phone in one hand at chest height, head tilted down, "
                           "thumb on the screen, the other hand at the side"),
    ("collar", "拎领口散热", "standing, one hand pulling the collar away from the neck, head slightly back, "
                             "exhaling, the other hand on the hip"),
    ("lean", "靠墙斜倚", "leaning one shoulder against a wall, arms crossed, one ankle crossed over the other, "
                         "looking sideways"),
    ("stretch", "抬手伸腰", "both arms stretched overhead, back arched slightly, head tilted back, "
                            "shoulders lifted"),
    ("smoke", "夹烟侧头", "holding a cigarette between two fingers near the mouth, head turned to the side, "
                          "eyes narrowed against the smoke, the other hand in the pocket"),
    ("sit", "翘腿而坐", "sitting with one leg crossed over the other, one elbow on the armrest, "
                        "chin propped on the knuckles"),
    ("run", "回头疾走", "mid-stride hurrying forward while looking back over the shoulder, "
                       "one arm swinging, coat tail flying"),
]

# 表情用「肌肉变化」写，不用情绪形容词：模型认得"眉头压低/嘴角一侧上扬"，
# 不认"他很愤怒"。8 项互不重叠，覆盖喜怒惊悲讥痛冷柔。
CHAR_EXPRESSIONS = [
    ("calm", "沉静凝视", "calm neutral face, lips together, gaze level and steady, brow relaxed"),
    ("smile", "浅笑", "a faint closed-mouth smile, corners of the mouth slightly lifted, eyes softened"),
    ("anger", "压抑怒意", "brows drawn down and together, jaw clenched, nostrils slightly flared, "
                          "eyes fixed hard forward"),
    ("shock", "震惊", "eyes wide open, brows raised high, mouth slightly open, breath caught"),
    ("grief", "悲恸", "inner brows lifted and drawn together, lower eyelids tensed, mouth corners pulled down, "
                      "eyes wet"),
    ("sneer", "讥诮", "one corner of the mouth lifted in a smirk, one eyebrow raised, "
                      "chin slightly lifted, eyes half-lidded"),
    ("pain", "忍痛", "eyes squeezed shut, brows deeply furrowed, teeth clenched, "
                     "a thin line of tension at the jaw"),
    # 「柔和」不写 soft/gentle：这两个词会把 img2img 拽去"棚拍美颜写真"，
    # 实测 tender 那张出来成了短发灰衬衫的另一个人（同批其余 7 张都正常）。
    # 只写肌肉状态：眼睑松、上睑多盖一点虹膜、眉不皱、唇角平。
    ("tender", "柔和", "lower eyelids relaxed, upper eyelids covering slightly more of the iris, "
                       "brows level and unknitted, lips closed with the corners level, "
                       "gaze steady and warm, all facial muscles relaxed"),
]

# 随身道具配饰：每项都是"拿在手上/戴在身上"的具体物件，同角色 8 项不重复品类
# （剑/扇/葫芦/玉佩/斗笠/念珠/笔/铃），方便与动作、表情交叉搭配。
# 配饰一律「拿到手上举示」而不是"挂在腰上"：全身立绘腰间的物件只有几十像素，
# 出图不是消失就是糊成一团（第一版念珠直接没画出来、玉佩变成胸口一块大圆牌）。
# 手托/手拎能让模型看清形态，作为生图参考也更好用。
CHAR_ACCESSORIES_ANCIENT = [
    ("sword", "佩剑", "a straight single-handed jian sword in a plain dark scabbard with a bronze guard, "
                      "worn at the left hip, hilt angled back"),
    ("fan", "折扇", "a folded paper fan with a bamboo frame held loosely in one hand, "
                    "plain ink-wash surface with no lettering"),
    ("gourd", "酒葫芦", "a small dried-gourd wine flask with a cord loop, held up in one hand by the loop, "
                        "clearly showing its waist-pinched gourd shape"),
    ("jade", "玉佩", "a round white jade pendant carved with a cloud pattern, laid flat in the open palm "
                     "of one raised hand, a silk cord hanging down from it"),
    ("hat", "斗笠", "a wide conical woven bamboo hat with a clearly pointed top, held up at chest height "
                    "in one hand and tilted so the cone faces the camera"),
    ("beads", "念珠", "a string of dark wooden prayer beads dangling from the fingers of one raised hand, "
                      "two full loops clearly visible"),
    ("brush", "判官笔", "a short heavy iron rod shaped like a giant writing brush, plain cylindrical tip "
                        "and dark metal ferrule, held upright in one hand"),
    ("bell", "铜铃", "a small bronze bell held up between two fingers at chest height, "
                     "its short cloth cord hanging below the hand"),
]

CHAR_ACCESSORIES_MODERN = [
    ("watch", "腕表", "a plain steel wristwatch with a dark dial on the left wrist"),
    ("glasses", "墨镜", "black-framed sunglasses, either worn or hooked on the collar"),
    ("lighter", "打火机", "a worn metal lighter held in one hand, lid flipped open"),
    ("phone", "手机", "a plain dark smartphone held in one hand, screen off"),
    ("lanyard", "工牌挂绳", "a staff badge on a plain lanyard around the neck, blank card"),
    ("bag", "工具包", "a small canvas tool pouch on a shoulder strap, buckled flap"),
    ("cig", "烟盒", "a battered metal cigarette case held in one hand, lid open"),
    ("earbuds", "耳机", "a single wireless earbud in one ear, the other held between two fingers"),
]

# 固定槽位号：文件名按它编号，不跟循环下标走（同衣橱的教训：keys=["x"] 时下标会撞名）
def _slots(table: list) -> dict:
    return {k: i + 1 for i, (k, _l, _a) in enumerate(table)}


_LIB_TABLES = {
    "action": (CHAR_ACTIONS_ANCIENT, CHAR_ACTIONS_MODERN),
    "expression": (CHAR_EXPRESSIONS, CHAR_EXPRESSIONS),   # 表情不分古今
    "accessory": (CHAR_ACCESSORIES_ANCIENT, CHAR_ACCESSORIES_MODERN),
}

LIB_LABELS = {"action": "习惯动作", "expression": "常用表情", "accessory": "道具配饰",
              "expr_lib": "表情公式库"}   # #382：从表情公式库按条现出，不进 8 项表
_LIB_SLOT = {lib: _slots(t[0]) for lib, t in _LIB_TABLES.items()}
# img2img 的 cfg：与单人图同源（Qwen 系在 1.0 附近最稳，靠 NAGuidance 压负向）
QWEN_CFG_LIB = 1.0
# 表情走 img2img 的强度：0.42 身份很稳但表情变化太弱（calm/anger 几乎一摸一样），
# 0.5 起眉眼嘴能明显变；0.82 是 #381 的实跑档（表情可辨，但 #384 复核发现三人三色）。
# #384 改 0.58 + init 换成「立绘裁胸像」：胸像自带肤色/发际/衣领，0.58 足够让眉眼嘴动，
# 又不会把骨相重画成另一个人。
# 注意：这个常量必须叫 LIB_EXPR_DENOISE —— 本模块 2900 行后另有设定卡「表情格」用的
# EXPR_DENOISE=0.82，模块级赋值后者会覆盖前者，曾让 #381 以为在跑 0.5、实际一直跑 0.82。
LIB_EXPR_DENOISE = 0.58
# 【2026-12-29 锁脸口径】表情改成「脸特写当 init + 只微调」后的强度。
# 0.45 的取舍：脸特写已带全部骨相/肤质像素，0.45 只够改眉峰、眼角、嘴角与下颊肌肉；
# 想更明显（如惊愕/愤怒）可走接口的 denoise 覆盖（0.30–0.95 已开放）。
EXPR_FACE_DENOISE = 0.45
# 动作/配饰的强度：姿势要能大改（站着→半跪、空手→握剑），所以比表情高一档；
# 0.6 以上开始脱离立绘的服装质感，0.55 实测能改姿势又留住麻袍与乱发。
BODY_DENOISE = 0.62

# 动作/配饰是全身或大半身，表情是胸像：版式不同，负面词也分两套
_LIB_NEG_BODY = ("a different character, another person's face, extra person, two people, "
                 "second figure, reflection copy, cropped feet, cut off at the ankles, bare feet, "
                 # 三修加的：t2i 那批出来是"仙侠网红戏服 + 高马尾 + 黑靴"，跟本人立绘两回事
                 "different outfit, restyled hair, high ponytail, modern clothing, slim-fit costume, "
                 "sneakers, dress shoes, leather boots, ankle boots, "
                 # #384 四修：edit 通道会顺手"美化"重画的脸 —— 眼白发光、下颌变尖、
                 # 脖子拉长、面部小疤被抹平，跟立绘判若两人。这些只进负向
                 # （正向写 "no X" 会被当名词画出来）。
                 "beautified face, different facial proportions, sharpened chin, elongated neck, "
                 "glowing eyes, white eyes, blank eyes, milky irises, one blank eye, "
                 # 锚点图要干净棚拍底：立绘上那些法术光点/雾气被 edit 继承进来后，
                 # 整张图发灰发雾，既像重影又不像同一个人（#384 实测背手而立）。
                 "floating glowing orb, magic light particles, light spots, lens flare, "
                 "ghost, semi-transparent limb, blurry silhouette, misty body, "
                 "collage, multiple views, grid, split panels, text, watermark, logo, "
                 "full body sheet, character sheet, color palette, arrows, annotations, "
                 "empty background with no figure")
_LIB_NEG_FACE = ("a different character, another person's face, a different man, a different woman, "
                 "older face, younger face, hairstyle changed, restyled hair, "
                 "extra person, two people, full body, wide shot, distant figure, "
                 "modern shirt, business suit, t-shirt, necktie, corporate headshot, "
                 "collage, multiple views, grid, split panels, text, watermark, logo, "
                 "character sheet, color palette, blank face, featureless face, faceless, "
                 "mask, heavy shadow over the eyes")


def _costume_words(base_prompt: str) -> str:
    """从角色 base_prompt 里抠出"人本身"的短语（服装/发型/肤色/体型/年龄）。

    【为什么必须抠】动作图要改姿势 → denoise 必须升到 0.62，一升就丢服装：
    实测「负手缓行」重绘成高马尾 + 干净灰袍 + 黑靴，跟立绘的乱发麻袍草履两个人。
    init 图在 0.62 时只能给个底子，真正把衣服拉回来的得靠正向文本里写死
    （"simple grey robe, worn wooden clogs, short black hair, slightly messy" 这些）。
    反过来，base_prompt 开头那串 "character design sheet / side panels / parchment
    background" 是设定卡版式指令，原样喂进去会画成设定卡，必须剔掉。
    """
    drop = ("sheet", "panel", "background", "parchment", "label", "text", "watermark",
            "palette", "arrow", "annotation", "layout", "grid", "collage", "close-up",
            "material", "swatch", "no ", "light", "catchlight", "luminous", "shadow",
            "highlight", "painted", "brushwork", "proportions", "glossy", "rim ",
            "presence", "posture:", "expression:")
    outfit_hit = ("robe", "trouser", "boot", "clog", "sandal", "sleeve", "belt", "sash",
                  "armor", "cloak", "hanfu", "jacket", "coat", "shirt", "dress", "hat",
                  "cloth", "fabric", "linen", "silk", "leather", "tunic", "skirt")
    hair_hit = ("hair", "braid", "beard", "scar")
    body_hit = ("build", "ethnicity", "age", "male", "female", "skin", "lip", "eye",
                "posture", "height", "thin", "frail")
    outfit, hair, body, rest = [], [], [], []
    for seg in str(base_prompt or "").split(","):
        s = seg.strip()
        if not s or len(s) > 90:
            continue
        low = s.lower()
        if any(d in low for d in drop):
            continue
        if any(k in low for k in outfit_hit):
            outfit.append(s)
        elif any(k in low for k in hair_hit):
            hair.append(s)
        elif any(k in low for k in body_hit):
            body.append(s)
    # 顺序=重要性：先服饰鞋履，再发型，再体型年纪。渲染词（高光/轮廓光）已剔掉，
    # 否则 10 条预算全被 "catchlight in both eyes" 之流占满，衣服反而进不来。
    seq = outfit + hair + body + rest
    seen, uniq = set(), []
    for s in seq:
        if s.lower() in seen:
            continue
        seen.add(s.lower())
        uniq.append(s)
    return ", ".join(uniq[:12])


def _lib_prompt(slots: dict, preset: str, lib: str, anchor_en: str, era: str,
                palette: str, i2i: bool = False, costume: str = "", edit: bool = False,
                face_ref: bool = False) -> str:
    """锚点图提示词。三类共用"同一张脸"的锁，"景别"按类分开写死。

    【为什么景别必须写死在这里】景别是锚点能不能用起来的前提：动作图要能看清手在
    哪里（半身会把手切掉 → 这个锚点就废了），表情图要能看清眉嘴角（全身会糊成一个小点）。
    """
    try:
        lock = style_lock_for("character", preset)
    except Exception:
        lock = ""
    who = str(slots.get("identity") or "").strip()
    if edit:
        # 单图 edit：唯一的图像条件就是立绘。必须明说"原站姿要整条消失"——
        # 不说这句，2511 会把新姿势画在原站姿下面，得到一个半透明重影
        # （probe_kneel3 实测：上面一个雾状站立的鬼影）。
        head = (f"Replace the pose of the figure in image 1 completely; the standing figure of image 1 "
                f"must disappear entirely, leaving one single figure in the new pose, {who}").strip()
        keep = ("keep the hairstyle, the clothing, the body build, the footwear and the painting style "
                "of image 1 identical")
        if face_ref:
            # 【#384 四修】edit 只吃 image1 时，姿势是对的、脸被重画：实测「背手而立」出来
            # 眼白发光、下颌变尖（同一角色立绘上不是这样），因为重绘阶段模型没有"原脸"的像素约束。
            # 补一张面部特写当 image2 —— 它不含姿势和构图，不会被整段抄走，只用来钉眼睛/鼻嘴/颧骨/肤色。
            # 【2026-12-29 锁脸口径】原句把角色写死成「他」+「短乱黑发 / 破灰袍 / 布缠小腿 /
            # 左颊细疤」——那是沈砚一个人的特征，套到禾禾（14 岁学生）、阿婆（老妇）身上
            # 等于每次出图都在往另一个角色上拽。改成只锁"五官不变量"，衣服发型交给 image 1。
            keep = ("keep the face exactly the same as the close-up in image 2: the same eye shape, "
                    "the same iris colour, the same nose, mouth, jawline and cheekbones, the same "
                    "skin tone and the same apparent age as image 2, do not beautify and do not "
                    "change the facial proportions; keep the hairstyle, the clothing, the body build, "
                    "the footwear and the painting style of image 1 identical")
    elif i2i:
        # img2img：init 就是本人那张脸，"同一人"改成指输入图（没有 image_1/image_2 了）
        head = f"the same person as the input image, {who}".strip()
        keep = ("keep the identical facial structure, eye shape, nose, mouth, jawline, "
                "hairstyle and hair colour, identical skin tone and age as the input image")
    else:
        head = f"the same person as in image_1 and image_2, {who}".strip()
        keep = "keep the face, hairstyle, body build, height and skin tone exactly identical to image_1"
    if lib == "expression":
        body = ("close-up head-and-shoulders portrait, face fills most of the frame, "
                "eyes at the upper third, the costume visible at the collar and shoulders, "
                "plain light grey studio background, soft even frontal lighting, "
                "natural skin texture, film-still realism")
        extra = ("do not beautify, do not change age, the face is fully visible and evenly lit, "
                 "only the expression changes")
    elif lib == "action":
        body = ("full body, whole figure in frame with space above the head and below the feet, "
                "plain light grey studio background, soft even lighting, "
                "hands fully inside the frame")
        extra = f"wearing the character's standard outfit in {palette} tones, {costume}"
    else:  # accessory
        body = ("half body, chest up, the object clearly held or worn in view, "
                "plain light grey studio background, soft even lighting")
        extra = f"outfit in {palette} tones, {costume}"
    # 顺序=权重。动作/配饰的姿势句必须紧跟角色头句，放到 body/keep 之后会被稀释：
    # 实测 denoise 0.62「负手缓行」出来还是正面站立双手垂着（衣服对了、姿势没动）。
    if lib == "expression":
        parts = [lock, head, body, anchor_en, keep, extra,
                 (costume if i2i else ""),   # #384：肤色/发色/年纪必须进文本，光靠 init 会被 0.58 冲淡
                 "single figure, clean composition, high detail"]
    elif edit:
        # edit 的锚点句要贴着 head 走（指令式 prompt，越靠前越算数）
        parts = [lock, head, anchor_en, body, keep, extra,
                 "single figure, clean composition, high detail"]
    else:
        parts = [lock, head, anchor_en, body, keep, extra,
                 "single figure, clean composition, high detail"]
    return ", ".join(x for x in parts if x)


def _bust_init(front_path: str, qw: int, qh: int, prefix: str) -> str:
    """从正面全身立绘上裁一张"胸像"当 img2img 的 init。

    【#384 为什么不再拿脸锁当 init】脸锁是从立绘上抠出来的小图（只带五官），
    放大到 832×1024 后原图信息不足，denoise 0.82 一重绘就开始"重新编一个人"：
    8 张表情里出现三种脸型、三种肤色（偏冷白/偏黄/偏红），第 7 张直接脸变形。
    胸像裁图本身带肤色、颈肩、衣领、发际线和原来的光影，像素底子给足，
    denoise 才能压到 0.58 还让表情变得动。

    【#384 二修·函数名踩坑】本函数原本也叫 `_bust_crop`，和文件后部出三视图
    胸像格的老函数（`_bust_crop(im, aspect)`，吃 PIL 对象）**重名**，后定义的把
    先定义的整个覆盖掉，实跑直接 `takes 2 positional arguments but 4 were given`，
    3 条样本 0/3 全废。现改名为 `_bust_init`，裁切高度也不再写死"整幅 46%"，
    而是先量主体外框（`_subject_bbox`）拿人高，按"头高 × 2.7"反推，
    这样立绘头顶留白多少都不影响胸像取景。
    """
    from PIL import Image
    with Image.open(front_path) as im0:
        im = im0.convert("RGB")
    W, H = im.size
    try:
        bx0, by0, bx1, by1 = _subject_bbox(im)
    except Exception:
        bx0, by0, bx1, by1 = 0, 0, W, H
    if bx1 - bx0 < 32 or by1 - by0 < 32:
        bx0, by0, bx1, by1 = 0, 0, W, H
    subj_h = max(1, by1 - by0)
    head_h = subj_h / 7.5                 # 成人约七头身：人高 / 7.5 = 头高
    hc = int(round(head_h * 2.7))         # 头 + 颈肩 + 上胸 = 标准胸像
    hc = max(64, min(H, hc))
    wc = int(round(hc * qw / qh))         # 832:1024 → 宽 = 高 × 0.8125
    if wc > W:
        wc = W
        hc = int(round(wc * qh / qw))
    cx = (bx0 + bx1) // 2
    x0 = max(0, min(W - wc, cx - wc // 2))
    y0 = max(0, min(H - hc, by0 - int(round(hc * 0.10))))  # 头顶留一成空
    im = im.crop((x0, y0, x0 + wc, y0 + hc)).resize((qw, qh), Image.LANCZOS)
    out = Path(tempfile.gettempdir()) / "drama_studio_i2i" / f"{prefix.split('/')[-1]}_bust.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(out)
    return str(out)


async def _qwen_i2i(comfy, model, prompt: str, neg: str, init_path: str, denoise: float,
                    qw: int, qh: int, seed: int, save_root: Path, prefix: str) -> Path:
    """Qwen-Image 2.1 img2img：以一张图作 init，低 denoise 只改"该改的地方"。

    【#381 二次修】表情这类"只换五官肌肉、绝不能换人"的图，纯文生图锁不住身份：
    首跑 8 张出来是 8 个不同的男人（脸型/眼型/发型全变）。改成以脸裁图为 init、
    denoise 0.42 —— 像素底子就是本人，只有眉眼嘴被重绘。
    """
    from PIL import Image
    with Image.open(init_path) as im0:
        im = im0.convert("RGB")
        tw_ratio, th_ratio = qw / im.width, qh / im.height
        s = max(tw_ratio, th_ratio)
        im = im.resize((max(qw, int(im.width * s) + 1), max(qh, int(im.height * s) + 1)),
                       Image.LANCZOS)
        left = (im.width - qw) // 2
        top = (im.height - qh) // 2
        im = im.crop((left, top, left + qw, top + qh))
    # init 图放系统临时目录：早先落在资产目录里，一堆 *_init.png 混进资产库
    init = Path(tempfile.gettempdir()) / "drama_studio_i2i" / f"{prefix.split('/')[-1]}_init.png"
    init.parent.mkdir(parents=True, exist_ok=True)
    im.save(init)
    uploaded = await comfy.upload_image(str(init))
    wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
        "positive_text": prompt, "negative_text": neg,
        "LoadImage.image": uploaded,
        "ImageScale.width": qw, "ImageScale.height": qh,
        "KSampler.denoise": denoise,
        "KSampler.seed": seed,
        "KSampler.cfg": QWEN_CFG_LIB,
        "UNETLoader.unet_name": model["weight"],
    })
    out = await comfy.run(wf, filename_prefix=prefix, save_root=save_root, timeout=900)
    if not out:
        raise RuntimeError(f"Qwen img2img 没有返回文件（{prefix}）")
    return out[0]


async def _qwen_edit_two(comfy, model, prompt: str, neg: str, img_a: str, img_b: str,
                         qw: int, qh: int, seed: int, save_root: Path, prefix: str,
                         timeout: int = 900) -> Path:
    """Qwen-Image-Edit 2511 双图编辑：image1 定"这个人"，image2 定"这个姿势/这个物件"。

    【#381 四修 —— 这才是动作锚点的正解】
    走了三条弯路的实测结论：
      · 纯 t2i（脸 + 立绘两张参考）：姿势能改，但换人换装（8 张全是高马尾仙侠戏服）；
      · img2img 0.5~0.62（立绘当 init）：人对了，姿势**完全改不动**（"单膝点地"出成站立，
        "负手缓行"还是正面站着）；
      · t2i + 从 base_prompt 抠出的服装词：草履和姿势都对了，衣服质感仍被改"新"。
    Edit 多图一次给两个条件：身份/服装/画风全从 image1 抄，只按指令把姿势换成 image2 的。
    """
    uploaded_a = await comfy.upload_image(str(img_a))
    wf = comfy.load_template("char_qwen_edit_multi.json")
    ov = {
        "TextEncodeQwenImageEditPlus.prompt": prompt,
        "LoadImage@0.image": uploaded_a,
        "EmptyLatentImage.width": qw, "EmptyLatentImage.height": qh,
        "KSampler.seed": seed,
        "KSampler.steps": int((model or {}).get("steps") or 20),
        "KSampler.cfg": float((model or {}).get("cfg") or 2.5),
        "UNETLoader.unet_name": model["weight"],
    }
    idx = comfy.index_by_class(wf)
    if neg:
        # 模板负向默认是 ConditioningZeroOut（等于没负向）：换成 CLIPTextEncode 再接线
        ov["CLIPTextEncode.text"] = neg
        _neg_nodes = idx.get("CLIPTextEncode") or []
        if _neg_nodes:
            ov["ConditioningZeroOut.conditioning"] = [str(_neg_nodes[0]), 0]
    wf = comfy.apply_overrides(wf, ov)
    enc = (idx.get("TextEncodeQwenImageEditPlus") or [None])[0]
    if img_b:
        ov_b = await comfy.upload_image(str(img_b))
        wf = comfy.apply_overrides(wf, {"LoadImage@1.image": ov_b})
    elif enc:
        # 【#381 五修】只喂 image1：实测喂两张时 2511 把 image2 当"素材"整张抄过来
        # （灰棉袍 + 黑袜皮鞋 + 影棚光全跟着走），指令里写多少遍"只看它的姿势"都没用。
        # 单图 edit 才是它真正擅长的"保人改动作"。摘掉 image2 槽与对应占位节点，
        # 否则 ComfyUI 会因为 placeholder_b.png 不存在直接 400。
        wf[enc]["inputs"].pop("image2", None)
        for nid in [n for n in list(wf) if wf[n].get("class_type") == "LoadImage"]:
            if str(wf[nid]["inputs"].get("image", "")).startswith("placeholder"):
                wf.pop(nid, None)
    out = await comfy.run(wf, filename_prefix=prefix, save_root=save_root,
                          timeout=max(120, int(timeout)))
    if not out:
        raise RuntimeError(f"Qwen edit 双图没有返回文件（{prefix}）")
    return out[0]


async def generate_character_library(db, task, params: dict) -> dict:
    """给一个角色出 8 张锚点图（动作 / 表情 / 配饰 三选一），落 `AssetImage.kind=<lib>`。

    params: project_id / character_id / lib(action|expression|accessory) / keys / redo / seed
    """
    from ..db import Character, Project
    from ..scheduler.queue import update_progress

    pid = int(params["project_id"])
    cid = int(params["character_id"])
    lib = str(params.get("lib") or "action")
    custom = params.get("custom") or []
    # #382：lib="expr_lib" = 从表情公式库（59 条）里挑条目现出，不属于"每组固定 8 项"那三张表。
    # 存成独立 kind（不进 action/expression/accessory），这样锚点库的 8/8/8 不会被撑成 9 项。
    if lib not in _LIB_TABLES and not (lib == "expr_lib" and custom):
        raise RuntimeError(f"未知锚点类别 {lib}（只认 action/expression/accessory/expr_lib）")
    # 出图口径按"表达什么"算，不按"存哪一栏"算：公式表情与常用表情同一条通道、同一尺寸、同一负面词
    sub = "expression" if lib == "expr_lib" else lib
    ch = db.get(Character, cid)
    if ch is None:
        raise RuntimeError(f"角色 {cid} 不存在")
    try:
        slots = json.loads(ch.prompt_json or "{}")
    except Exception:
        slots = {}
    if not isinstance(slots, dict):
        slots = {}
    try:
        proj = db.get(Project, pid)
        preset = str(getattr(proj, "style_preset", "") or "anime_2d")
    except Exception:
        preset = "anime_2d"

    era = _era_of(db, pid, slots, ch.name)
    _look_audit(ch, slots)  # 【#419】锚点图出图前同一套体检
    if lib == "expr_lib":
        # 公式库条目自带中英文，不用按时代挑表（59 条本身已是通用表演）
        from .expression_lib import cn_of, en_of
        table = []
        for c in custom:
            if not isinstance(c, dict):
                continue
            key = str(c.get("key") or "").strip()
            en = str(c.get("en") or "").strip() or en_of(key)
            label = str(c.get("label") or "").strip() or cn_of(key) or key
            if key and en:
                table.append((f"x_{key}", label, en))
    else:
        ancient, modern = _LIB_TABLES[lib]
        table = ancient if era == "ancient" else modern
    palette = _palette_of(slots)
    only = params.get("keys") or []
    if isinstance(only, str):
        only = [x.strip() for x in only.split(",") if x.strip()]
    if only:
        table = [t for t in table
                 if t[0] in only or (lib == "expr_lib" and t[0][2:] in only)]
    if not table:
        return {"character_id": cid, "lib": lib, "saved": [], "skipped": "没有要出的项"}

    from .shot_service import (_outfit_ref_for, _latest_front_board,
                               _qwen_t2i, _inject_ref_nodes, _qwen_frame)
    front = ""
    face = _face_ref_of(ch, "", tag="lib_face")      # 有脸锁就直接拿
    if face and Path(face).exists():
        front = _outfit_ref_for(face) or ""
    if not front:
        front = _latest_front_board(db, cid) or ""
    if not front or not Path(front).exists():
        raise RuntimeError(f"角色「{ch.name}」没有可用的正面全身立绘，先出三视图再生成锚点图")
    if not face:
        # 没有脸锁就从立绘现抠一张（锁脸口径见 _face_ref_of）；三条锚点链路都要这张脸
        face = _face_ref_of(ch, front, tag="lib_face")
    # 脸优先：Qwen 对第一张参考图权重更重（衣橱 #362 四次修踩过换脸）
    imgs = [front]
    if face and Path(face).exists() and Path(face).name != Path(front).name:
        imgs = [face, front]
    # 【#381 首跑踩坑】表情**不能**只喂脸裁图：8 张跑出来是 8 个不同的男人（照片级影棚头像），
    # 连发型和衣服都变了。原因是脸裁图分辨率小、只带五官，没有画风/发型/服装锚，
    # 模型每张都重新"编"一个人。现在三类统一喂「脸裁图 + 正面全身立绘」两张，
    # 景别靠提示词里的 close-up 锁（首跑证明：景别靠文字能锁住，身份靠单图锁不住）。

    # 出图模式：edit=单图 edit（立绘定人、指令改姿势，动作/配饰默认）；
    # i2i=立绘/img 作 init 低 denoise 重绘（表情默认）；t2i=两图参考文生图。
    mode = str(params.get("mode") or "").strip().lower()
    if mode not in ("t2i", "i2i", "edit"):
        mode = "i2i" if sub == "expression" else "edit"
    if mode == "edit":
        model_key, model = await pick_model("image_edit", "high", model_key="img_qwen_edit_2511",
                                            allowed_families=frozenset(("qwen_image_edit",)))
    else:
        model_key, model = await pick_model("image_edit", "high", model_key="img_qwen_image",
                                            allowed_families=frozenset(("qwen_image",)))
    task.model_key = model_key
    task.vram_gb = model.get("vram_gb", 13.5)
    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(pid) / "assets"
    save_root.mkdir(parents=True, exist_ok=True)

    # 尺寸：表情是胸像（832×1024），动作/配饰是竖图（832×1216）
    if sub == "expression":
        qw, qh = 832, 1024
    else:
        qw, qh = 832, 1216

    saved = []
    errs = []      # #384：收集每条的具体报错，全组失败时直接写进任务 error（日志会被 watchdog 覆盖）
    total = max(1, len(table))
    for i, (key, label, anchor_en) in enumerate(table):
        try:
            db.refresh(task)
            if str(getattr(task, "status", "") or "") in ("cancelled", "failed"):
                print(f"[#381] {ch.name} {LIB_LABELS.get(lib, lib)}任务已取消，停在 {i}/{total}", flush=True)
                return {"character_id": cid, "lib": lib, "saved": saved, "cancelled": True}
        except Exception:
            pass
        update_progress(db, task, i / (total + 0.6),
                        f"{LIB_LABELS.get(lib, lib)} {i + 1}/{total}：{label}")
        # 【#381 三修】动作/配饰原来走 t2i（脸 + 立绘两张参考），实测整组换人换装：
        # 8 张全是"高马尾 + 干净仙侠戏服 + 黑靴"，跟沈砚的乱发灰麻袍草履完全不是一个角色
        # （t2i 里参考图只是弱条件，模型每张自己编）。改成和表情同一条 i2i 路线：
        # 动作以正面全身立绘为 init（构图本来就是全立姿），配饰同样用立绘，
        # denoise 0.55 让姿势/手持物能改、但发型服装画风从像素里继承下来。
        # #384：表情原来的 init 是「脸锁小图」（只带五官），放大到 832×1024 后信息不足，
        # denoise 0.82 一重绘就换人换肤色；现在改成「立绘裁胸像」当 init，只靠立绘即可，
        # 不再强依赖脸锁文件是否存在。
        use_i2i = bool(face and Path(face).exists()) or \
            (sub == "expression" and bool(front and Path(front).exists()))
        costume = _costume_words(getattr(ch, "base_prompt", "") or "")
        # #384 四修：动作/配饰的 edit 通道额外带一张脸特写（face_ref=image2），治"姿势对了人变了"
        # 【2026-12-29 锁脸口径】动作/配饰/表情三类一律带脸特写当 image2：
        # 用户要求"服装、习惯动作、道具配饰锁死面部特写"，edit 通道不给脸参考就是纯靠文字押脸。
        face_ref = bool(mode == "edit" and face and Path(face).exists())
        prompt = _lib_prompt(slots, preset, sub, anchor_en, era, palette,
                             i2i=(mode == "i2i" and use_i2i), costume=costume,
                             edit=(mode == "edit"), face_ref=face_ref)
        neg = (_LIB_NEG_FACE if sub == "expression" else _LIB_NEG_BODY) + _era_neg(era)
        if mode == "edit":
            neg += (", ghost, semi-transparent figure, a second figure behind, fading duplicate, "
                    "outline of the original standing pose, afterimage, double exposure")
        # 【#384】expr_lib 的槽位号原来是 `90 + i`（i 是本次任务的循环下标），
        # 每条都撞在 90/91/92…，文件名与 seed 派生全打架。改成按库内固定序号取。
        if lib == "expr_lib":
            from .expression_lib import slot_of
            slot = slot_of(key[2:] if key.startswith("x_") else key) or (90 + i)
        else:
            slot = _LIB_SLOT.get(lib, {}).get(key, 90 + i)
        # #384：同角色同条目固定 seed。「每张随机」会让返修无从对比——
        # 上一版 8 张表情里第 3/4/7 张脸不一样，重出也只能靠运气；
        # 钉成 (cid, slot) 派生的稳定值后，同一张脸可以反复调 denoise 对比。
        seed = int(params.get("seed") or 0) or ((cid * 100003 + slot * 7919) % (2 ** 31 - 1))
        prefix = f"drama_studio/p{pid}_charlib_{lib}_{cid}_{slot:02d}"
        # 【#384b】redo=false（点「继续」/ 看门狗自动续跑）只补缺：已有合格产物的条目直接跳过。
        # 现场：整机蓝屏把 6 张动作任务打断在 5/6，watchdog 按原 params（redo=true）续跑，
        # 从第 1 张起把已经合格的 4 张又画一遍 —— 4 分钟/张，24 分钟白烧；
        # 而且新产物与旧产物同名（slot 固定 + seed 固定），覆盖前没有任何提示。
        if not params.get("redo"):
            _have = next((x for x in library_of(db, cid, lib)
                          if x.get("key") == key and x.get("path") and Path(x["path"]).is_file()), None)
            if _have:
                print(f"[#384b] {ch.name} {LIB_LABELS.get(lib, lib)}「{label}」已有产物，"
                      f"跳过（补缺模式）", flush=True)
                saved.append({"asset_id": _have.get("asset_id"), "path": _have["path"],
                              "key": key, "label": label, "anchor_en": anchor_en,
                              "skipped": True})
                continue
        try:
            if mode == "edit":
                # 【#381 五修·正解】单图 edit：image1=正面全身立绘，指令只改姿势/手持物。
                # 实测这是唯一同时满足"同脸同装 + 姿势真能变"的通道；img2img 到 0.62
                # 姿势仍一动不动，喂两张时 2511 又会把第二张的衣服整段抄走。
                p = await _qwen_edit_two(comfy, model, prompt, neg, front,
                                         (face if face_ref else None),
                                         qw, qh, seed, save_root, prefix)
            elif mode == "i2i" and use_i2i:
                # 表情：立绘裁胸像当 init（只重绘眉眼嘴，肤色/发际/衣领从像素继承）；
                # 动作/配饰：全身立绘当 init（改姿势不改人）
                if sub == "expression":
                    # 【用户口径 2026-12-29】表情必须"在面部特写的基础上微调"，不是拿立绘
                    # 裁胸像重画一遍。init 直接用脸特写（本函数上面已保证拿到 face），
                    # denoise 压到 EXPR_FACE_DENOISE（0.45）：像素底子就是这张脸，
                    # 重绘只落在眉/眼/嘴的肌肉变化上，脸型/骨质/痣/肤质全继承。
                    # 旧口径（立绘裁胸像 + 0.58）暖机后肉眼可见"每个表情像同父异母的兄弟"。
                    if face and Path(face).is_file():
                        init = face
                        dn = EXPR_FACE_DENOISE
                    else:
                        init = _bust_init(front, qw, qh, prefix)
                        dn = LIB_EXPR_DENOISE
                else:
                    init = front
                    dn = BODY_DENOISE
                # #384：允许按调用方指定重绘幅度（做"锁人 vs 表情强度"A/B 用）
                _dn_override = float(params.get("denoise") or 0)
                if 0.30 <= _dn_override <= 0.95:
                    dn = _dn_override
                p = await _qwen_i2i(comfy, model, prompt, neg, init, dn,
                                    qw, qh, seed, save_root, prefix)
            else:
                p = await _qwen_t2i(comfy, model, prompt, neg,
                                    [str(x) for x in imgs], qw, qh, seed, save_root, prefix)
        except Exception as e:
            print(f"[#381] {ch.name} {LIB_LABELS[lib]}「{label}」失败（继续下一项）：{e}", flush=True)
            errs.append(f"{label}: {type(e).__name__} {e}")
            continue
        if not p:
            continue
        p = Path(p)
        meta = {"kind": lib, "lib": lib, "era": era, "item_key": key, "label": label,
                "anchor_en": anchor_en, "seed": seed, "character_id": cid,
                "entity_type": "character", "entity_id": cid,
                "refs": [str(x) for x in imgs]}
        img = AssetImage(project_id=pid, kind=lib, character_id=cid,
                         file_path=str(p), prompt=prompt,
                         meta_json=json.dumps(meta, ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "path": str(p), "key": key,
                      "label": label, "anchor_en": anchor_en})

    update_progress(db, task, 0.97,
                    f"{LIB_LABELS.get(lib, lib)}完成 {len(saved)}/{total}（{era}）")
    # 【#384 三修】原来整组全失败也照样报"完成 0/3"、任务状态 done，用户以为跑完了
    # （实际 3 条全被 `_bust_crop()` 参数不匹配打死）。0 成功必须冒泡成失败。
    if not saved and total:
        raise RuntimeError(f"{LIB_LABELS.get(lib, lib)} 0/{total} 全部失败："
                           + "；".join(errs[:3]))
    try:
        await comfy.free_memory()
    except Exception:
        pass
    print(f"[#381] {ch.name} {LIB_LABELS.get(lib, lib)}：{len(saved)}/{total} 项"
          f"（{era}，参考 {len(imgs)} 张）", flush=True)
    return {"character_id": cid, "name": ch.name, "lib": lib, "era": era,
            "items": saved, "total": total}


def library_of(db, cid: int, lib: str) -> list[dict]:
    """某角色某一类锚点图（按 item_key 去重，保留最新一版）。"""
    from sqlalchemy import select as _sel
    if lib not in _LIB_TABLES and lib != "expr_lib":
        return []
    rows = db.scalars(_sel(AssetImage).where(
        AssetImage.character_id == cid, AssetImage.kind == lib)
        .order_by(AssetImage.id.desc())).all()
    seen, out = set(), []
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        key = str(meta.get("item_key") or r.id)
        if key in seen:
            continue
        seen.add(key)
        out.append({"path": r.file_path, "key": key, "asset_id": r.id,
                    "label": str(meta.get("label") or key),
                    "anchor_en": str(meta.get("anchor_en") or ""),
                    "era": meta.get("era") or ""})
    order = _LIB_SLOT.get(lib, {})
    out.sort(key=lambda x: order.get(x["key"], 99))
    return out


def library_all(db, cid: int) -> dict:
    """三类的合集，给前端一次取完（GET /characters/{cid}/library）。"""
    return {lib: library_of(db, cid, lib) for lib in ("action", "expression", "accessory")}


def library_anchor_text(db, cid: int, picks: dict) -> str:
    """把「动作 / 表情 / 配饰」三个 key 拼成一句英文锚点串（生图正向提示词直接用）。

    picks: {"action": key, "expression": key, "accessory": key}，缺的项跳过。
    返回空串 = 什么都没选（调用方据此不注入）。
    """
    parts = []
    for lib in ("action", "expression", "accessory"):
        k = str((picks or {}).get(lib) or "").strip()
        if not k:
            continue
        for x in library_of(db, cid, lib):
            if x["key"] == k and x.get("anchor_en"):
                parts.append(x["anchor_en"])
                break
    return ", ".join(parts)


def library_path_of(db, cid: int, lib: str, key: str) -> str:
    """取某一项的图路径（落库时写进镜头参考用）。"""
    for x in library_of(db, cid, lib):
        if x["key"] == key:
            return x["path"]
    return ""


# ── 21:9 角色三视图（#316）──────────────────────────────────────────────────
# 用户 2026-12-18：角色资产改回「三视图 + 特写」，版式改 21:9 宽屏；服装挪到道具设计图，
# 表情交回分镜提示词（分镜那侧本来就有 `facial state:` 注入，见 shot_service）。
# 版式：留白 28 / 间隙 16 / 顶部标题带 104 / 底部标签带 76，
#       左起 面部特写（649 宽）+ 正面 + 侧面 + 背面（各 589×884，正好 2:3）。
TURN21_W, TURN21_H = 2520, 1080
_T21_M, _T21_GAP, _T21_TOP, _T21_FOOT = 28, 16, 104, 76


def _turn21_geometry() -> tuple[dict, int]:
    """算一次各格像素矩形。拼版和"白模裁哪一格"共用同一份几何，避免两处漂移。"""
    body_h = TURN21_H - _T21_TOP - _T21_FOOT - 16          # 884
    vw = int(round(body_h * 2 / 3))                        # 589 = 884 的 2:3
    face_w = TURN21_W - 2 * _T21_M - 3 * vw - 3 * _T21_GAP  # 649
    rects = {"face": (_T21_M, _T21_TOP, face_w, body_h)}
    x = _T21_M + face_w + _T21_GAP
    for k in ("front", "side", "back"):
        rects[k] = (x, _T21_TOP, vw, body_h)
        x += vw + _T21_GAP
    return rects, body_h


def _t21_front_band() -> tuple[float, float, float, float]:
    """正面整身格在整张图里的归一化矩形（白模/素体重建从这里裁）。"""
    rects, _ = _turn21_geometry()
    x, y, w, h = rects["front"]
    return (x / TURN21_W, y / TURN21_H, (x + w) / TURN21_W, (y + h) / TURN21_H)


TURN21_FRONT_BAND = _t21_front_band()
TURN21_FACE_ASPECT = (_turn21_geometry()[0]["face"][2]
                      / _turn21_geometry()[0]["face"][3])


def _subject_bbox(im, tol: int = 26):
    """人物剪影外框。影棚浅灰底：与画面上下边中位色的通道差和超过 tol 的算人。"""
    import numpy as np
    a = np.asarray(im.convert("RGB"), dtype=np.int16)
    edge = np.concatenate([a[:6].reshape(-1, 3), a[-6:].reshape(-1, 3)])
    bg = np.median(edge, axis=0)
    mask = np.abs(a - bg).sum(axis=2) > tol
    ys, xs = np.where(mask)
    if not len(xs) or len(xs) < 400:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


BUST_HEAD_RATIO = 3.2      # 特写里的头高 = 三视图整身格头高的倍数（3.2 ≈ 头+颈肩，不是一个胸像）
BUST_DENOISE = 0.38        # 胸像重绘去噪：只补纹理，不改脸型/发型/领口


def _bust_crop(im, aspect: float):
    """从正面整身图裁"头肩特写"：裁切高度 = 整身格高 / 3.2（≈ 头 + 颈 + 肩）。

    【#421 2026-12-28 用户现场】这一格叫"面部特写"，但出来是**半身像**：
    头只占格子 40%，肩膀、锁骨、衣领全在画面里，脸没有成为主体。
    原因是裁切高度 = 整身格高 / 1.7 —— 那是 4.4 个头高，等于把胸口也框进来。
    口径：既然这一格要当全片脸锁（face_ref），就必须是**肩线以上的头肩特写**，
    头占格子 2/3 左右；裁切高度按 3.2 个头高（头 1 + 颈 0.3 + 肩胸 1.9 收边）。
    三视图与特写的"头大小倍率"仍由同一个倍数控制，不会一边大一边小。
    """
    W, H = im.size
    box = _subject_bbox(im)
    x0, y0, x1, y1 = box if box else (int(W * 0.28), 0, int(W * 0.72), H)
    # 【#421 二修】先按人脸框定，再退回"人高反推"：
    # 立绘不是标准的七头身（重绘风格里常见 5.5~6 头身），拿 H/7.5 当"一个头"会系统性裁大，
    # 于是又变成半身像。这里直接用本机 SCRFD（models/face/det_10g.onnx，CPU）量出真脸框，
    # 往上一截头发、往下一截肩线，取景和真人证件照口径一致。
    face_h = 0
    face_cx = (x0 + x1) // 2
    face_top = 0
    try:
        from . import face_sim
        if face_sim.available():
            import cv2
            import numpy as _np
            dets = face_sim.detect(cv2.cvtColor(_np.asarray(im), cv2.COLOR_RGB2BGR))
            if dets:
                fb = dets[0][0]
                fx1, fy1, fx2, fy2 = [float(v) for v in fb]
                face_h = max(1.0, fy2 - fy1)
                face_cx = int(round((fx1 + fx2) / 2))
                face_top = fy1
    except Exception as e:
        print(f"[#421] face detect skip: {e}")
    if face_h >= 24:
        # 2.2 = 脸 1 + 额发 0.40 + 颈与肩线 0.8；实测这一档脸占格子约 6 成，
        # 肩线正好落在底边（k=2.5 还会带一截胸，k=2.0 会把下巴顶到画外）
        crop_h = int(round(face_h * 2.2))
        top = int(round(face_top - face_h * 0.40))
        crop_h = max(96, min(H, crop_h))
        top = max(0, min(H - crop_h, top))
        crop_w = min(W, max(64, int(round(crop_h * aspect))))
        cx = face_cx
    else:
        crop_h = int(round(H / BUST_HEAD_RATIO))
        crop_w = min(W, max(64, int(round(crop_h * aspect))))
        cx = (x0 + x1) // 2
        top = max(0, min(H - crop_h, y0 - int(crop_h * 0.02)))
    left = max(0, min(W - crop_w, cx - crop_w // 2))
    return im.crop((left, top, left + crop_w, top + crop_h))


def _bust_prompt(slots: dict, preset: str, beauty: str = "") -> str:
    """面部特写的提示词：正脸、平静、无手持物，取景到肩线以上。

    【#421】原来写的是 `chest-up portrait … upper chest in frame`，模型照字面把胸口、
    衣领、锁骨都画进来，一格子全是衣裳 —— 出来的"面部特写"其实是半身像。
    改成 head-and-shoulders close-up：脸占格子主体，肩膀作为底边收口。
    """
    from ..style_presets import ethnicity_token, get_style, quality_suffix
    s = get_style(preset)
    eth = ethnicity_token(slots)

    def clip(key: str, n: int) -> str:
        return " ".join(str(slots.get(key) or "").split()[:n])

    _bt = _beauty_block(beauty, slots)
    return ", ".join(x for x in (
        _bt, clip("identity", 10), clip("face", 14), clip("hair", 10), eth,
        "head-and-shoulders close-up portrait of exactly one adult person, "
        "the head occupies most of the frame, face centered, "
        "framed from just below the shoulders so the shoulder line sits at the bottom edge",
        "adult facial proportions, normal realistic eye size, looking straight into "
        "the camera, neutral calm expression, relaxed mouth, no smiling",
        clip("clothing", 10),
        "plain light-gray studio backdrop, soft even studio light, "
        "clean face-focused studio portrait",
        s["style_lock"], quality_suffix(preset, human=True, beauty=beauty)) if x)


_BUST_NEG = ("holding object, holding prop, props in hands, hands raised, "
             "exaggerated expression, smiling, open mouth, teeth showing, laughing, "
             "collage, multiple people, two people, inset, panel grid, "
             # 【#421】把"半身像/全身"这类取景从面部特写里剔掉
             "half body, half-body shot, chest visible, upper chest, waist visible, "
             "torso in frame, full upper body, wide framing, standing figure, "
             "crop above the eyes, cut off top of head, extreme close-up of one eye, "
             "child, kid, teenager, chibi, oversized head, bobblehead, "
             "huge eyes, doll eyes, staring wide eyes, text, letters, watermark")


async def _bust_closeup(comfy, front_path, save_root: Path, seed: int, pid, slots: dict,
                        preset: str, model: dict, family: str, beauty: str = ""):
    """正面整身 → 胸像裁切（649:884 比例）→ img2img 重绘成 656×896。

    为什么必须重绘：640×960 的正面图里那颗头只有 ~128px，直接放大就是马赛克；
    而这张胸像同时要当 face_ref（全片脸锁）。denoise 0.38 只在 init 结构上补纹理。
    SDXL 家族没有 Qwen img2img 模板，退回 LANCZOS 放大（脸会软，但比例仍对）。
    """
    from PIL import Image
    aspect = TURN21_FACE_ASPECT
    with Image.open(front_path) as im0:
        init = _bust_crop(im0.convert("RGB"), aspect)
    tw, th = 656, 896
    init = init.resize((tw, th), Image.LANCZOS)
    init_path = Path(save_root) / f"p{pid}_bust_init_{seed}.png"
    init_path.parent.mkdir(parents=True, exist_ok=True)
    init.save(init_path)
    if family == "sdxl":
        return init_path
    uploaded = await comfy.upload_image(str(init_path))
    wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
        "positive_text": _bust_prompt(slots, preset, beauty=beauty),
        "negative_text": f"{NEGATIVE}, {_BUST_NEG}",
        "LoadImage.image": uploaded,
        "ImageScale.width": tw,
        "ImageScale.height": th,
        "KSampler.denoise": BUST_DENOISE,
        "KSampler.seed": seed,
        "UNETLoader.unet_name": model["weight"],
    })
    out = await comfy.run(wf, filename_prefix=f"drama_studio/p{pid}_bust",
                          save_root=save_root, timeout=600)
    return out[0] if out else init_path


def _face_lock_crop(front_path, out_path, size: int = 512):
    """【#421】按人脸框从正面立绘裁一张正方形脸锁。

    为什么不再从胸像里裁：胸像是 656×896，旧代码取"0.62 宽的正方形、顶部留 3%"，
    正方形边长 406px < 头高，于是下巴以下全被切掉（实测新胸像上 512 的脸被切在鼻子）。
    这里直接用 SCRFD 量脸：边长 = 2.0 × 脸高（脸 + 额头 + 一点下巴），中心对齐脸中线，
    盖不到时退回"顶部居中的 0.5 人宽"。
    """
    from PIL import Image
    im = Image.open(front_path).convert("RGB")
    W, H = im.size
    side = 0
    cx = W // 2
    top = int(H * 0.06)
    try:
        from . import face_sim
        if face_sim.available():
            import cv2
            import numpy as np
            dets = face_sim.detect(cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR))
            if dets:
                fx1, fy1, fx2, fy2 = [float(v) for v in dets[0][0]]
                fh = max(1.0, fy2 - fy1)
                side = int(round(fh * 2.0))
                cx = int(round((fx1 + fx2) / 2))
                top = int(round(fy1 - fh * 0.55))
    except Exception as e:
        print(f"[#421] face lock detect skip: {e}")
    if side < 32:
        bx0, by0, bx1, by1 = _subject_bbox(im)
        side = int(round((bx1 - bx0) * 0.5)) or int(W * 0.5)
        cx = (bx0 + bx1) // 2
        top = by0
    side = max(32, min(side, min(W, H)))
    left = max(0, min(W - side, cx - side // 2))
    top = max(0, min(H - side, top))
    im.crop((left, top, left + side, top + side)).resize((size, size),
                                                         Image.LANCZOS).save(out_path)
    return out_path


def _compose_turn21(views: list, face_im, pid, eid, seed: int, name: str, eth_label: str):
    """把「胸像 + 正/侧/背」拼成 21:9 (2520×1080)。

    一格都没被拉伸：三视图是 640×960 的 2:3，格子 589×884 也是 2:3；胸像按格子比例
    裁好再 cover。旧版"比例压缩失衡"的根因有两个 —— 特写格比三视图格宽 3 倍，
    且特写是从正面图直接放大（头被放大 2.4 倍），现在两处都收口了。
    """
    from PIL import Image, ImageDraw
    rects, _ = _turn21_geometry()
    # 胸像是「重绘落盘后的路径」，这里统一开成 PIL 图；打开失败就留空框，别毁整张板
    if face_im is not None and not hasattr(face_im, "convert"):
        try:
            with Image.open(face_im) as _f:
                face_im = _f.convert("RGB")
        except Exception as e:
            print(f"[turn21] open bust failed: {e}")
            face_im = None
    PARCH, LINE, INK = (243, 236, 221), (206, 194, 174), (58, 50, 42)
    sheet = Image.new("RGB", (TURN21_W, TURN21_H), PARCH)
    draw = ImageDraw.Draw(sheet)
    f_t = _cjk_font(26)

    def paste_cover(im, box):
        x, y, w, h = box
        draw.rectangle([x, y, x + w, y + h], outline=LINE, width=2)
        if isinstance(im, (str, Path)):
            with Image.open(im) as _im:
                im = _im.convert("RGB")       # convert 出的是副本，句柄关掉不影响 paste
        else:
            im = im.convert("RGB")
        sc = max(w / im.width, h / im.height)
        im2 = im.resize((max(w, int(round(im.width * sc))),
                         max(h, int(round(im.height * sc)))), Image.LANCZOS)
        left, top = (im2.width - w) // 2, (im2.height - h) // 2
        sheet.paste(im2.crop((left, top, left + w, top + h)), (x, y))

    def label(box, text):
        x, y, w, h = box
        tw = draw.textlength(text, font=f_t)
        draw.text((x + (w - tw) / 2, y + h + 8), text, font=f_t, fill=INK)

    # 左起第一格：面部特写（胸像）
    if face_im is not None:
        paste_cover(face_im, rects["face"])
    else:
        x, y, w, h = rects["face"]
        draw.rectangle([x, y, x + w, y + h], outline=LINE, width=2)
    label(rects["face"], "面部特写")

    for key, cn, im in zip(("front", "side", "back"), ("正面", "侧面", "背面"), views):
        paste_cover(im, rects[key])
        label(rects[key], cn)

    # 标题带：角色名 + 版式说明；右上角国家形象 + 5 块主色（HEX）
    f_name = _cjk_font(52)
    draw.text((_T21_M, 18), name or "角色", font=f_name, fill=INK)
    _nw = draw.textlength(name or "角色", font=f_name)
    draw.text((_T21_M + _nw + 22, 38), "角色三视图 · 21:9", font=_cjk_font(26),
              fill=(122, 108, 90))
    if eth_label:
        f_e = _cjk_font(26)
        txt = f"国家形象 · {eth_label}"
        tw = draw.textlength(txt, font=f_e)
        draw.text((TURN21_W - _T21_M - tw, 16), txt, font=f_e, fill=(122, 108, 90))
    try:
        from app.services.design_board import _palette as _design_palette
        cols = _design_palette(views[0], 5) or [(46, 44, 44)] * 5
    except Exception:
        cols = [(46, 44, 44)] * 5
    _cw, _gap, _f_hex = 54, 6, _cjk_font(12)
    _total = _cw * len(cols) + _gap * (len(cols) - 1)
    sx = TURN21_W - _T21_M - _total
    for c in cols:
        draw.rectangle([sx, 58, sx + _cw, 100], fill=c, outline=(176, 164, 146))
        _hexs = "#%02X%02X%02X" % tuple(c)
        _hx = draw.textlength(_hexs, font=_f_hex)
        draw.text((sx + (_cw - _hx) / 2, 66), _hexs, font=_f_hex, fill=(255, 255, 255))
        sx += _cw + _gap

    sheet_path = (ASSETS_ROOT / str(pid) / "assets"
                  / f"p{pid}_portrait{eid}_sheet_{seed}.png")
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(sheet_path)

    # 脸锁：从胸像里裁头（按 0.62 宽的正方形、顶部留 3%）——比旧的 160px 高三倍
    face_path = sheet_path.with_name(f"p{pid}_portrait{eid}_face_{seed}.png")
    try:
        if face_im is not None:
            fi = face_im.convert("RGB")
            side = int(fi.width * 0.62)
            left = (fi.width - side) // 2
            top = int(fi.height * 0.03)
            fi.crop((left, top, left + side, top + side)).resize(
                (512, 512), Image.LANCZOS).save(face_path)
        else:
            with Image.open(sheet_path) as im:
                x, y, w, h = rects["face"]
                side = int(w * 0.62)
                im.convert("RGB").crop((x + (w - side) // 2, y + int(h * 0.03),
                                        x + (w - side) // 2 + side,
                                        y + int(h * 0.03) + side)).save(face_path)
    except Exception as e:
        print(f"[turn21] face_ref failed: {e}")
    return sheet_path, face_path


def _board_view_prompt(slots: dict, preset: str, view: str, lifelike: bool = True,
                       beauty: str = "") -> str:
    """三视图 / 面部特写用的「纯净」提示词。

    用户 2026-12-06 明确要求：三视图和面部特写里**不能出现随身道具和表情戏**——
    之前 Qwen 会在立绘手里塞一个方向盘/平板，脸也永远皱着眉，那是资产图，
    不是定妆照。所以这里只取「人本身」的槽位（身份/体型/五官/发型/服装/妆容），
    显式丢掉 accessories / pose / expression 三段，并要求双手空着。
    """
    from ..style_presets import (VIEW_SPEC, ethnicity_token, get_style, lifelike_tokens,
                                 quality_suffix)
    s = get_style(preset)
    eth = ethnicity_token(slots)
    # 【顺序决定像不像】2026-12-06 实测：把 VIEW_SPEC（40+ 词的构图规格）放最前时，
    # 三视图出来的是"标准帅脸"——没有疤、脸型偏圆、服装漂成短袖，完全不是角色本人。
    # 视角词占了最前面的注意力，人的特征被稀释到第 50 词之后。
    # 改成「先人后视角」：identity / 国家 / 五官 / 发型 / 服装 打头，再给视角规格。
    parts = []
    _bt = _beauty_block(beauty, slots)
    if _bt:
        parts.append(_bt)
    for key in ("identity", "face", "hair", "clothing"):
        v = " ".join(str(slots.get(key) or "").split()[:14])
        if beauty == "glow" and key == "identity":
            # 【#307】identity 里的「athletic build / tall stature」在写实底模上会画出
            # 偏宽骨架 + 方下颌的硬朗脸（沈离实测），glow 档只换形容词、编号与身高不动。
            from ..beauty import body_soften
            v = body_soften(v)
        if beauty in ("glow", "fresh") and key == "clothing":
            from ..beauty import soften
            v = soften(v)
        if v:
            parts.append(v)
        if key == "identity" and eth:
            parts.append(eth)
    parts.extend([VIEW_SPEC[view], s["style_lock"]])
    for key in ("appearance", "makeup"):
        v = " ".join(str(slots.get(key) or "").split()[:14])
        if v and beauty == "glow" and key == "appearance":
            from ..beauty import body_soften
            v = body_soften(v)
        if v:
            parts.append(v)
    parts.append("arms relaxed and hanging at both sides, empty hands, clean silhouette, "
                 "neutral calm face, nothing held in the hands")
    if lifelike:
        parts.append(lifelike_tokens(preset, human=True, pose=False, consistent=True,
                                     beauty=beauty))
    parts.append(quality_suffix(preset, human=True, beauty=beauty))
    return ", ".join(p for p in parts if p)


def _beauty_block(level: str, slots: dict) -> str:
    """颜值层的正向词块（人物美型 + 亮面主光）。raw/空 返回空串。"""
    if level not in ("glow", "fresh"):
        return ""
    from ..beauty import light_tokens, subject_tokens
    return ", ".join(x for x in (subject_tokens(level, slots), light_tokens(level)) if x)


def _board_face_prompt(slots: dict, preset: str, beauty: str = "") -> str:
    """面部特写：正脸、平静表情、无手持物。"""
    from ..style_presets import ethnicity_token, get_style, quality_suffix
    s = get_style(preset)
    eth = ethnicity_token(slots)

    def clip(key: str, n: int) -> str:
        return " ".join(str(slots.get(key) or "").split()[:14])

    # 【#307】这张脸是全片的"脸锁源"，美型词必须在这里就位
    _bt = ""
    if beauty in ("glow", "fresh"):
        from ..beauty import light_tokens, subject_tokens
        _bt = ", ".join(x for x in (subject_tokens(beauty, slots, short=False),
                                    light_tokens(beauty)) if x)

    return (f"{_bt}, " if _bt else "") + (
            f"{clip('face', 14)}, {clip('hair', 10)}, {eth}, "
            f"front-facing head and shoulders portrait of one adult person, adult facial "
            f"proportions, normal realistic eye size, looking straight into "
            f"the camera, neutral calm expression, relaxed mouth, no smiling, "
            f"{clip('clothing', 8)}, "
            f"plain warm beige background, {s['style_lock']}, clean studio headshot, "
            f"{quality_suffix(preset, human=True, beauty=beauty)}")


def _board_part_prompt(slots: dict, preset: str, part: str, beauty: str = "") -> str:
    """设计板分格提示词（board 通道）。

    【为什么不写 design sheet】2026-12-06 用户现场：设计板上的文字说明永远是伪字。
    根因是 `CHAR_SHEET_SPEC` 里 `design sheet` + 一堆 annotation 语汇，
    模型学到的是"带手写标注的设定板"这个整体语义 —— 删掉标注词它照样画伪字。
    所以这里彻底不提 design sheet / annotation，每格只描述**一件具体的事**
    （平铺的衣服 / 三张脸 / 一块布 / 几个小物），文字和版式全部交给程序。
    """
    from ..style_presets import ethnicity_token, get_style
    s = get_style(preset)
    style = s["style_lock"]
    eth = ethnicity_token(slots)

    def clip(key: str, n: int) -> str:
        return " ".join(str(slots.get(key) or "").split()[:n])

    cloth, hair, face, acc = clip("clothing", 12), clip("hair", 8), clip("face", 10), clip("accessories", 8)

    if part == "outfit":
        # 【坑】原来写死 "outer garment, inner shirt, trousers, belt, footwear" 这套清单，
        # 模型会照着清单编造 —— 实测给只有一件短袖制服的角色补出了深色外套 + 白衬衫、
        # 两条裤子和三双鞋。衣物必须完全由 clothing 槽位决定，不列固定清单。
        # 【第二个坑】只写 "each item appearing exactly once" 无效，模型仍会左右各摆一套
        # （同一件衬衫长袖短袖各一、两双鞋）。必须正向点名件数 + 负面压重复。
        # 【#308 实测】上面两条只解决了一半：`one shirt, one pair of trousers, one pair
        # of shoes` 这半句本身还是清单。六个仙侠角色的 clothing 槽位全是 "…gown, …cape,
        # …heels"，出来六张板子的服装格统统是"裙子旁边摆一条米色长裤 + 平底鞋/运动鞋"
        # —— 裤子是提示词里点名要的，不是模型乱加。
        # 改法：从 clothing 槽位里**只取一件主衣 + 一件鞋**（品类由槽位里的词决定，
        # 裙装就不会再冒出裤子），其余描述性短语（垂坠感/开叉/刺绣）留给 the garments are。
        import re as _re
        _c = str(slots.get("clothing") or "")
        _parts = [x.strip() for x in _re.split(r"\s+-\s+|\s*,\s*", _c) if x.strip()]
        _garment = _parts[0] if _parts else _c
        _foot = next((p for p in _parts if _re.search(
            r"heel|boot|shoe|sandal|slipper|footwear|flat", p, _re.I)), "")
        _two = bool(_foot)
        _enumerated = f"{_garment}, {_foot}" if _two else _garment
        _cnt, _word = (2, "items") if _two else (1, "item")
        # 【#308 补 2】"no trousers" 这类词写在正向里等于把 trousers 也塞进编码器
        # （玄翎那版照样摆出一条米色长裤 + 一条牛仔短裤，而且它本来就是裙装）。
        # 现在正向只描述"这两件是什么"，禁止项统一交给 `_outfit_neg_extra()` 拼进负向。
        return (f"flat lay product shot of exactly {_cnt} {_word} of clothing: "
                f"{_enumerated}, laid out in a single row on warm beige parchment, top-down "
                f"view, only these pieces, empty parchment background, "
                f"{style}, studio product lighting, consistent design")
    if part == "heads":
        # 8 个常用表情，4 列 × 2 行一次出图：同一张画布内的脸天然是同一个人。
        # 【坑 1】正向写 "hand nowhere near face" 无效（扩散模型读不懂否定），
        # 思考格照样伸手扶下巴 → `hands` 类词只能进负面（BOARD_HEAD_NEG）。
        # 【坑 2】只写 "clothing collar visible" 时模型会自己加白内衬 + 深色外套领，
        # 与角色服装不符 → 领口必须用 clothing 槽位的原文钉住。
        # 【坑 3 / 2026-12-07 冒烟实测】这里原先硬编码了
        # `mature adult man, narrow sharp eyes, angular jawline`：① 女性/老年角色会被
        # 强行画成青年男性；② 它和 img2img 的 init（本角色的面部特写）互相打架，
        # 模型干脆"两个都不听"，8 格表情退化成同一张脸。现在只留本角色的槽位描述，
        # 并把"每格表情必须不同"写成可执行的具体差异。
        # 【#307】表情格是 img2img 重绘，denoise 0.82 会重画大半张脸 —— 这里不给美型词，
        # 8 格表情就会把 init（美型脸）往"疲惫/憔悴"方向拽回去。
        _bt = _beauty_block(beauty, slots)
        return (f"{_bt}, " if _bt else "") + (
                f"eight head and shoulder portraits of the SAME adult person arranged in a grid of "
                f"four columns and two rows, adult facial proportions, normal realistic eye size, "
                f"each cell showing a clearly different expression "
                f"with different eyebrow angle, eyelid position and mouth shape, "
                f"row one: neutral calm, faint smile, frowning worried, eyes wide surprised; "
                f"row two: angry scowl, sad downcast, pensive eyes glancing sideways, "
                f"exhausted tired; "
                f"identical hairstyle and identical face in every cell, "
                f"{clip('identity', 5)}, {face}, {hair}, {clip('clothing', 8)}, {eth}, "
                f"evenly spaced, plain light gray background, "
                f"{style}, clean character expression study")
    if part == "face":
        # 【#290】把三视图里裁出来的 ~160px 小脸，重绘成一张 768 见方的高清正脸。
        # 它是全片的脸锁源：旧流程直接把这个 160px 小图 contain 到 620x370 存成
        # face_ref，等于拿一张马赛克去当身份参考，分镜里"这个人每镜长一点不一样"
        # 首先是参考图本身没有细节可锁。提示词只描述"同一张脸 + 同发型 + 同领口"，
        # 表情保持中性（表情由表情条单独负责）。
        _bt = _beauty_block(beauty, slots)
        return (f"{_bt}, " if _bt else "") + (
                f"head and shoulders portrait of a single adult person facing the camera, "
                f"neutral calm expression, eyes open looking at the lens, "
                f"adult facial proportions, normal realistic eye size, sharp focus on the face, "
                f"{clip('identity', 6)}, {face}, {hair}, {clip('clothing', 8)}, {eth}, "
                f"head centered, plain light gray background, soft even studio light, "
                f"{style}, clean character reference photo")
    if part == "detail":
        # 实测踩坑 1：写 "clothing material" 时 Qwen 会补一个"穿着这身衣服的人"进来，
        # 于是出成皮靴特写 → 镜头钉死在布料本身。
        # 实测踩坑 2：正向里写 "no eyes / no person" 反而把眼睛画出来了 ——
        # 扩散模型读不懂否定，只会强化那个名词。所有排除项只放负面。
        # 【#306】原来写死 "the grey cotton uniform cloth"：玄幻仙侠的粗布道袍、
        # 影体的鳞甲全被画成灰棉制服布（墨瞳的设计板材质格出的竟是牛仔裤纹）。
        # 现在把 clothing 槽位原文交给模型，只保留"要看到织纹/缝线/一颗扣子"的构图约束。
        return (f"extreme macro texture of woven fabric filling the whole frame: "
                f"{cloth or 'coarse woven cloth'}, visible weave threads, a stitched seam "
                f"and one button, raking side light, plain warm beige background, {style}, "
                f"texture swatch")
    # 【实测】道具格写 "corporate ID badge" 时模型一定会往卡面上排小字，出来就是乱码。
    # 事后加负面压不住（BASE_NEG 里本来就有 text/letters），因为"工牌"这个语义自带文字。
    # 改法是在**正向**里把卡面描述成空白塑料面 —— 给模型一个"没有字也很好"的落点。
    # 【2026-12-07 冒烟实测】这里原先硬编码的是「公交司机的四件东西：红色工牌+钥匙+笔+纸票」，
    # 于是任何角色（包括穿风衣的乘客）都出一模一样的工牌钥匙笔 —— 那不是"他的随身物"，
    # 是上一部戏的道具。现在改为按本角色 accessories 派生，缺省只给通用小物，且不出现卡面。
    # 【#306】只"派生 + 追加"仍然不够：玄幻角色（守灯人林九 / 影体墨瞳）的道具格里
    # 照样躺着现代钱包、金属钥匙串、圆珠笔 —— accessories 为空时那四件是写死的兜底。
    # 现在的口径：道具格**只能**画 accessories 槽位里的东西；
    # 槽位为空就画同期画的通用小物（布囊 / 玉佩 / 铜钱），绝不出现现代文具与钥匙。
    acc = [s.strip() for s in (clip("accessories", 24) or "").split(",") if s.strip()][:4]
    if acc:
        personal = "".join(f"{a}, " for a in acc)
        count = len(acc)
        return (f"{count} small personal items belonging to the character, laid out separately "
                f"with space between them on warm beige parchment, top-down flat lay, "
                f"soft cast shadow under every object, subtle material sheen: "
                f"{personal}each item exactly once, no extra items, plain blank surfaces, "
                f"{style}, painted illustration, object study")
    return (f"three small period personal items of one character, laid out separately "
            f"with space between them on warm beige parchment, top-down flat lay, "
            f"soft cast shadow under every object, subtle material sheen: "
            f"a small linen pouch tied with a cord, a plain jade pendant on a thin cord, "
            f"a worn bronze coin, each item exactly once, plain blank surfaces, "
            f"{style}, painted illustration, object study")


def _board_turnaround_prompt(slots: dict, preset: str, beauty: str = "") -> str:
    """三视图：**一次出图，画布上排三个人（正/侧/背）**，再由程序等分裁成三格。

    为什么不是三次独立采样：Qwen 每次重新采样就是重新掷骰子，三张脸会是三个人
    （实测 task 503/505）。为什么也不是 img2img：Qwen 的 img2img 在 denoise 0.55
    时根本不转身，0.45 也照样把脸改成熟（实测 `i2i_t1_*`）。
    同一张画布内的三个角度才是天然同脸、真转身。
    """
    from ..style_presets import ethnicity_token, get_style
    s = get_style(preset)
    eth = ethnicity_token(slots)

    def clip(key: str, n: int) -> str:
        v = " ".join(str(slots.get(key) or "").split()[:n])
        if beauty and key in ("clothing", "appearance"):
            from ..beauty import soften
            v = soften(v)
        return v

    # 【#307】颜值层词块放最前：三视图就是"这张脸/这身造型好不好看"的定妆照，
    # 旧版第一个词是 `character turnaround sheet`（版式词），人物的"美"完全交给底模先验，
    # 叠上 photo 族的减分链（细斑 + 妆不匀 + 无轮廓光）就成了"雨里淋了三天的难民"。
    _bt = _beauty_block(beauty, slots)
    # 【#388-Q P28/P29 实测】真正的三视图是这条"一张画布三个人"的通道，
    # 而 #388-G/H/M 的三条约束当初只挂进了旧的 character_view_prompt（640×960
    # 单视角通道），这里根本没生效——所以重渲结果靠的是运气，不是约束。
    # 现在补进来；未成年角色另把写死的 "adult person / adult body proportions"
    # 换成未成年比例，否则「12 岁」会被成人模板盖掉。
    from ..style_presets import (creature_limb_clause, footwear_clause, minor_clause,
                                 single_side_clause, style_neg_extra,
                                 stylized_register_clause)
    _minor = minor_clause(slots)
    _extras = [x for x in (single_side_clause(slots), creature_limb_clause(slots),
                           stylized_register_clause(preset), footwear_clause(slots, preset),
                           _minor) if x]
    _who = "person" if _minor else "adult person"
    _prop_line = ("youthful body proportions, smaller frame, " if _minor
                  else "adult body proportions, normal head-to-body ratio, ")
    return (f"{_bt}, " if _bt else "") + (
        f"character turnaround sheet, three full body views of the SAME {_who} standing "
        f"side by side in a row, evenly spaced: leftmost front view facing the camera, "
        f"middle side profile view facing left, rightmost back view seen from behind, "
        f"in the back view only the back of the head and the back of the body are visible, "
        f"the face is completely hidden and no facial features show; "
        f"{clip('identity', 8)}, {clip('face', 14)}, {clip('hair', 10)}, {eth}, "
        f"{clip('clothing', 14)}, "
        f"{_prop_line}"
        f"arms relaxed at sides, empty hands, standing straight, "
        f"{', '.join(_extras)}, "
        f"plain light gray background, no text, {s['style_lock']}")


def _cut_turnaround(turn_path, save_root: Path, pid, seed: int) -> dict:
    """把「三视图整图」等分成 front / side / back 三格并落盘。

    整图里三个角度是同一张画布采样出来的，所以三格天然同脸、真转身、同服装——
    这是纯文生图跨图锁不住脸的唯一可靠绕法。两侧各留 3% 余量，
    避免把邻格的人裁进来（实测人物会略微越过三等分线）。
    """
    from PIL import Image
    out: dict = {}
    with Image.open(turn_path) as im:
        im = im.convert("RGB")
        tw, th = im.size
    for idx, key in enumerate(("front", "side", "back")):
        x0 = int(tw * idx / 3)
        x1 = int(tw * (idx + 1) / 3)
        pad = int((x1 - x0) * 0.03)
        part = im.crop((x0 + pad, 0, x1 - pad, th))
        pp = Path(save_root) / f"p{pid}_board_{key}_{seed}.png"
        pp.parent.mkdir(parents=True, exist_ok=True)
        part.save(pp)
        out[key] = pp
    return out


def _subject_bbox(im, thr: int = 26):
    """用灰度色差找出「人物」在纯色底上的外接框。

    为什么要这一步：三视图整图里人物并不会精确落在三等分格的正中（实测正面格偏右
    约 4%），照固定比例裁头会一半白底一半截掉耳朵。这里按实际像素找主体再居中。
    """
    try:
        import numpy as np
    except Exception:
        return (0, 0, im.width, im.height)
    a = np.asarray(im.convert("RGB")).astype("int16")
    k = max(2, min(8, im.width // 20, im.height // 20))
    corners = np.concatenate([a[:k, :k].reshape(-1, 3), a[:k, -k:].reshape(-1, 3),
                              a[-k:, :k].reshape(-1, 3), a[-k:, -k:].reshape(-1, 3)])
    bg = corners.mean(axis=0)
    d = np.abs(a - bg).sum(axis=2)
    ys, xs = np.where(d > thr)
    if not len(xs):
        return (0, 0, im.width, im.height)
    return (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)


def _face_from_front(front_path, box_w: int = 620, box_h: int = 370):
    """从三视图正面格裁出「面部特写」——它是整张板上唯一的同脸源。

    返回 `(square_face, board_face)`：
    - `square_face`：正方形头像原尺寸，只做等比缩放，用于喂 img2img 当 init。
      不能预先 contain 到 620×370 再锐化，否则表情格会继承锐化过的边缘、放大噪点。
    - `board_face`：放进版面框的版本（contain 到 box_w×box_h + UnsharpMask）。

    三视图每格约 405×832：先取上部 22% 的头肩带，再按实际像素找主体居中，
    最后按主体外接框裁正方形（人物不会精确落在格正中，固定比例裁会一半白底一半截耳朵）。
    """
    from PIL import Image, ImageFilter
    with Image.open(front_path) as im:
        im = im.convert("RGB")
        fw, fh = im.size
        head_band = im.crop((0, 0, fw, int(fh * 0.22))).copy()
    bx0, by0, bx1, by1 = _subject_bbox(head_band)
    side = max(bx1 - bx0, by1 - by0)
    mx = my = int(side * 0.06)                       # 6% 呼吸余量，别把下巴切掉
    cx, cy = (bx0 + bx1) // 2, (by0 + by1) // 2
    fx0 = max(0, cx - side // 2 - mx)
    fy0 = max(0, cy - side // 2 - my)
    sq = head_band.crop((fx0, fy0, min(head_band.width, fx0 + side + 2 * mx),
                         min(head_band.height, fy0 + side + 2 * my)))
    fsc = min(box_w / sq.width, box_h / sq.height)   # contain：源只有 ~160px 见方，
    board_face = sq.resize((max(1, int(sq.width * fsc)),   # cover 到 620×380 要放大 4 倍
                            max(1, int(sq.height * fsc))),  # 会糊成马赛克且横向切掉半张
                           Image.LANCZOS).filter(
        ImageFilter.UnsharpMask(radius=4, percent=105, threshold=3))
    return sq, board_face


def _expr_init_grid(face_img, tw: int = 1216, th: int = 832, cols: int = 4, rows: int = 2,
                    gap: int = 6):
    """把一张脸复制成 4 列 × 2 行 的网格图，作为表情格 img2img 的 init。

    为什么要这张拼图：纯文生图每次都重新掷骰子，8 格表情与三视图必然不是同一张脸
    （用户明确要求"严格同脸，以面部特写为准"）。把**面部特写本身**复制 8 份做 init，
    再低去噪改表情，脸和衣服就都是继承来的，不是提示词描述出来的。
    """
    from PIL import Image
    face = face_img.convert("RGB")
    cw = (tw - gap * (cols + 1)) // cols
    ch = (th - gap * (rows + 1)) // rows
    # cover 到格子比例：宁可切掉两侧少量肩膀，也不留白边（白边会被模型当成"画面边框"）
    sc = max(cw / face.width, ch / face.height)
    face = face.resize((max(cw, int(round(face.width * sc))),
                        max(ch, int(round(face.height * sc)))), Image.LANCZOS)
    left = (face.width - cw) // 2
    top = max(0, (face.height - ch) // 3)              # 略偏上，保住头顶和眉毛
    face = face.crop((left, top, left + cw, top + ch))
    # 源只有 ~183px 见方，放大到 296×408 是 1.6 倍，边缘会糊成雾；轻度锐化让模型
    # 看到清晰的眼缘/眉线，img2img 才会沿用这张脸的结构（实测决定"像不像"的关键一环）
    from PIL import ImageFilter
    face = face.filter(ImageFilter.UnsharpMask(radius=1.6, percent=60, threshold=2))
    grid = Image.new("RGB", (tw, th), (250, 250, 250))
    for r in range(rows):
        for c in range(cols):
            grid.paste(face, (gap + c * (cw + gap), gap + r * (ch + gap)))
    return grid


def _compose_board_image(got: dict, pid, eid, seed: int, name: str, eth_label: str,
                         face_img=None):
    """把分图拼成一张角色设计板。

    版式（1480×1120）：
        顶部  角色名 + 「角色设计板」+ 国家形象
        左列  服装（分层拆解） / 材质细节 / 配色色卡
        中列  三视图（正 / 侧 / 背 横排） / 面部特写
        右列  随身道具
        底部  表情条：8 个常用表情（4×2 出图，程序切成 8 格横排）

    用户 2026-12-06 明确清单：三视图、面部特写、服装拆解、配色、材质、道具、表情，
    并且**道具和表情不能混进三视图与面部特写**——那两格出图时就把
    accessories / pose / expression 槽位摘掉了（见 `_board_view_prompt`），
    道具和表情各自独立成格。
    框线、标签、色卡全部由程序绘制 —— 这是"文字不再交给模型"的落点。
    单独拆出来是为了调版式时能直接用分图重拼（`_rebuild_board.py`），
    不必再等 5 次出图。
    """
    from PIL import Image, ImageDraw
    CW, CH = 1480, 1250
    PARCH = (243, 236, 221)
    LINE = (206, 194, 174)
    INK = (58, 50, 42)
    board = Image.new("RGB", (CW, CH), PARCH)
    draw = ImageDraw.Draw(board)
    f_t = _cjk_font(30)

    def paste_contain(key: str, box, label: str = ""):
        """一张图 contain 进 box（不裁内容，留羊皮纸底），下方可选写中文标签。"""
        x, y, bw, bh = box
        draw.rectangle([x, y, x + bw, y + bh], outline=LINE, width=2)
        src = got.get(key)
        if src:
            try:
                with Image.open(src) as im:
                    im = im.convert("RGB")
                    sc = min(bw / im.width, bh / im.height)
                    im = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))),
                                   Image.LANCZOS)
                    board.paste(im, (x + (bw - im.width) // 2, y + (bh - im.height) // 2))
            except Exception as e:
                print(f"[board] paste {key} failed: {e}")
        if label:
            tw = draw.textlength(label, font=f_t)
            draw.text((x + (bw - tw) / 2, y + bh + 12), label, font=f_t, fill=INK)

    # 中列：三视图横排（每格 212×318，含 12px 间隙）+ 面部特写
    vw, vh, gap = 212, 318, 12
    vx = 24 + 360 + 24
    for i, (key, cn) in enumerate((("front", "正面"), ("side", "侧面"), ("back", "背面"))):
        x = vx + i * (vw + gap)
        paste_contain(key, (x, 112, vw, vh), cn)
    # 面部特写：**直接从正面三视图裁**，不再单独出图。
    fy = 112 + vh + 50
    # 理由：Qwen 纯文生图跨图锁不住脸 —— 单独出的"面部特写"和三视图里的脸会是两个人
    # （实测 task 503：特写是圆脸少年，三视图是另一个人）。从同一张图上裁，
    # 至少保证「特写 = 三视图正面」是同一个人。它同时是表情格 img2img 的 init。
    face = face_img
    if face is None:
        face = _face_from_front(got["front"])[1]
    draw.rectangle([vx, fy, vx + 660, fy + 380], outline=LINE, width=2)
    # 【#290】版面这一格只占 660x380，图必须是**等比缩进框内**再贴。高清正脸入库是
    # 768x768，以前是按 620x370 预先 contain 过的成品直接 paste，现在源变大了，
    # 不缩就会溢出到三视图和表情条上（实测首版就是这样糊了半张板）。
    _bw, _bh = 660 - 6, 380 - 6
    _sc = min(_bw / face.width, _bh / face.height)
    _fp = face.resize((max(1, int(face.width * _sc)), max(1, int(face.height * _sc))),
                      Image.LANCZOS) if face.width > _bw or face.height > _bh else face
    board.paste(_fp, (vx + (660 - _fp.width) // 2, fy + (380 - _fp.height) // 2))
    _tw = draw.textlength("面部特写", font=f_t)
    draw.text((vx + (660 - _tw) / 2, fy + 392), "面部特写", font=f_t, fill=INK)

    # 左列：服装拆解 / 材质（材质加高，因为配色挪到右列了）
    paste_contain("outfit", (24, 112, 360, 270), "服装（分层拆解）")
    paste_contain("detail", (24, 424, 360, 480), "材质细节")

    # 右列：随身道具 / 配色（道具图是方图，框保持接近方形，否则上下大片留白）
    paste_contain("props", (1096, 112, 360, 380), "随身道具")

    # 配色色卡：2026-12-07 冒烟发现旧实现是「正面图服装区平均色 ±40 明度」的四块，
    # 四块几乎同一颜色、没有色号、也没抓到主体色（深蓝衬衫+卡其裤只出四种灰），
    # 与场景板/道具板（直方图取主体色 5 块 + HEX 色号）明显不一致。
    # 改为复用 design_board 的主体色直方图，块下写 HEX。
    from app.services.design_board import _palette as _design_palette
    cols = _design_palette(got["front"], 5) or [(46, 44, 44)] * 5
    draw.rectangle([1096, 560, 1096 + 360, 560 + 250], outline=LINE, width=2)
    _cw, _gap = 62, 6
    _total = _cw * len(cols) + _gap * (len(cols) - 1)
    _sx0 = 1096 + (360 - _total) // 2
    # 字号 12：右列只有 360 宽，5 块各 62。"#C49464" 在 16 号下约 70px，会跨块重叠
    # （实测首版 5 个色号糊成 "#C49464#1C2C4G..." 一行）。
    _f_hex = _cjk_font(12)
    for i, c in enumerate(cols):
        sx = _sx0 + i * (_cw + _gap)
        draw.rectangle([sx, 610, sx + _cw, 700], fill=c, outline=(176, 164, 146))
        _hexs = "#%02X%02X%02X" % tuple(c)
        _tw2 = draw.textlength(_hexs, font=_f_hex)
        draw.text((sx + (_cw - _tw2) / 2, 708), _hexs, font=_f_hex, fill=(122, 108, 90))
    _tw = draw.textlength("配色", font=f_t)
    draw.text((1096 + (360 - _tw) / 2, 822), "配色", font=f_t, fill=INK)

    # ── 底部表情条：8 个常用表情 ────────────────────────────────────────
    # 出图是一张 4 列 × 2 行的 1216×832 画布（同一张脸画 8 次），这里切成 8 块横排。
    # 不按"4×2 网格"贴回版面，是因为右列只有 360 宽，2 列 4 行会把脸压到 170 宽；
    # 铺成一条 1430 宽的 8 格带，每格 170×210，脸能看清表情。
    heads_src = got.get("heads")
    faces: list = []
    if heads_src:
        try:
            from PIL import Image as _Im
            with _Im.open(heads_src) as im:
                im = im.convert("RGB")
                hw, hh = im.size
            # 宽高比 > 1.2 认为是 4×2 网格；老版 640×960 竖图（1×3）仍按竖排切
            cols, rows = (4, 2) if hw / hh > 1.2 else (1, 3)
            for r in range(rows):
                for c in range(cols):
                    x0, x1 = hw * c / cols, hw * (c + 1) / cols
                    y0, y1 = hh * r / rows, hh * (r + 1) / rows
                    dx, dy = (x1 - x0) * 0.02, (y1 - y0) * 0.02
                    faces.append(im.crop((int(x0 + dx), int(y0 + dy),
                                          int(x1 - dx), int(y1 - dy))))
        except Exception as e:
            print(f"[board] heads split failed: {e}")

    EMO_LABELS = ("平静", "微笑", "皱眉", "惊讶", "愤怒", "悲伤", "思考", "疲惫")
    if faces:
        f_s = _cjk_font(22)
        ew, eh, egap = 170, 210, 10
        ex0, ey = 25, 1000
        draw.text((25, 964), "表情 · 8 种常用", font=_cjk_font(26), fill=(122, 108, 90))
        for i, fc in enumerate(faces[:8]):
            x = ex0 + i * (ew + egap)
            draw.rectangle([x, ey, x + ew, ey + eh], outline=LINE, width=2)
            sc = min(ew / fc.width, eh / fc.height)
            f2 = fc.resize((max(1, int(fc.width * sc)), max(1, int(fc.height * sc))),
                           Image.LANCZOS)
            board.paste(f2, (x + (ew - f2.width) // 2, ey + (eh - f2.height) // 2))
            lab = EMO_LABELS[i] if i < len(EMO_LABELS) else ""
            if lab:
                _lw = draw.textlength(lab, font=f_s)
                draw.text((x + (ew - _lw) / 2, ey + eh + 8), lab, font=f_s, fill=INK)

    f_name = _cjk_font(56)
    draw.text((24, 20), name or "角色", font=f_name, fill=INK)
    _nw = draw.textlength(name or "角色", font=f_name)
    draw.text((24 + _nw + 24, 40), "角色设计板", font=_cjk_font(28), fill=(122, 108, 90))
    if eth_label:
        _f_e = _cjk_font(28)
        _etw = draw.textlength(f"国家形象 · {eth_label}", font=_f_e)
        draw.text((1480 - 24 - _etw, 42), f"国家形象 · {eth_label}", font=_f_e, fill=(122, 108, 90))

    board_path = ASSETS_ROOT / str(pid) / "assets" / f"p{pid}_portrait{eid}_board_{seed}.png"
    board_path.parent.mkdir(parents=True, exist_ok=True)
    board.save(board_path)
    face_path = board_path.with_name(f"p{pid}_portrait{eid}_face_{seed}.png")
    # 锁脸参考 = 拼版里那张面部特写（与三视图同源，避免"资产和分镜两张脸"）
    try:
        face.save(face_path)
    except Exception as e:
        print(f"[board] face_ref failed: {e}")
    return board_path, face_path


# 设计板按格区分的负面词 —— 提到模块级，测试脚本（`_test_heads.py`）要和生产完全同源。
# 三视图 + 面部特写要"干净"：不带手持道具、不带表情戏（用户明确要求）。
BOARD_CLEAN_NEG = ("holding object, holding prop, props in hands, hand holding, bag, "
                   "exaggerated expression, angry face, shouting, open mouth, bag strap, "
                   "lanyard, accessory dangling, "
                   # 2026-12-07：三视图缺 identity 时 Qwen 一律画成少年（实测 30 岁 HR 经理
                   # 出成 12 岁小孩、头身比 1:4）。正向补了 adult + 正常头身比，负面再压死儿童化。
                   "child, kid, little boy, schoolboy, teenager, chibi, super deformed, "
                   "oversized head, bobblehead, "
                   # 2026-12-07 第二轮实测：三视图年龄对了，但「面部特写」这一格被 Qwen
                   # 画成娃娃脸（眼球占半张脸、瞪眼），它同时是 8 表情的 img2img init
                   # 和全片脸锁 → 8 个表情全是同一个瞪眼，首帧也会继承这张脸。
                   "huge eyes, oversized eyes, doll eyes, staring wide eyes, "
                   "oversized irises, cartoon baby face")
# 【关键】负面必须按格分开：给静物格准备的 hands/face/portrait/person 如果套在人像格上，
# 会直接把人和脸压没（"hands, face, portrait" 对全身立绘是最强的减法）。
BOARD_OBJ_NEG = ("hands, face, portrait, person, mannequin, body parts, shoes, boots, feet, "
                 "tablet, phone, screen, eye, eyeball, iris, pupil, "
                 "text, letters, printed characters, handwriting")
BOARD_HEAD_NEG = ("two people, duplicate faces, different faces in each cell, extra heads, "
                  "body, torso, chest, hands, fingers, hand on chin, hand touching face")
# 服装拆解格专用：衣服本身的鞋子是正向内容，不能进负面（OBJ_NEG 里有 shoes/boots/feet），
# 改成压"重复摆放"——模型在 flat lay 上会自动左右各摆一套。
BOARD_OUTFIT_NEG = ("hands, face, portrait, person, mannequin, body parts, "
                    "duplicate, duplicate garment, two shirts, extra shoes, repeated items, "
                    "mirrored copy, two columns, "
                    "text, letters, printed characters, handwriting")
# 兼容旧名（generate 内部用它拼 negative）
CLEAN_NEG, OBJ_NEG, HEAD_NEG, OUTFIT_NEG = (BOARD_CLEAN_NEG, BOARD_OBJ_NEG,
                                            BOARD_HEAD_NEG, BOARD_OUTFIT_NEG)


def _outfit_neg_extra(slots: dict) -> str:
    """服装平铺格的"品类禁加词"（#308）。

    只有裙装/长袍类角色才禁裤子与衬衫：写实/现代角色本来就是衬衫长裤，禁了等于反向。
    这几个词必须进负向——写进正向等于把 `trousers` 也塞进编码器（实测玄翎照样出牛仔裤）。
    """
    c = str((slots or {}).get("clothing") or "").lower()
    skirtish = any(k in c for k in ("skirt", "gown", "dress", "robe", "hanfu", "chiffon"))
    has_pants = any(k in c for k in ("trouser", "pants", "jeans"))
    if skirtish and not has_pants:
        return ("trousers, pants, shorts, jeans, shirt, blazer, hoodie, sneakers, "
                "extra garment, duplicate garment")
    return "duplicate garment, extra garment"


# 【#316 实测事故】服饰三格的第一版直接复用 `_board_part_prompt(..., "outfit")`，
# 那套函数取的是**角色槽位**的 `clothing` 字段，而道具实体根本没有 clothing 槽位
# （只有 subject / material / details）→ 提示词退化成
# `flat lay product shot of exactly 1 item of clothing: , laid out ...`（衣物名是空的），
# 模型自由发挥，主视格出成"五六个小人站成一排贴在羊皮纸上"，
# 面料格没有任何颜色锚，出成粉色蕾丝内衣特写，与本体的白紫羽毛完全无关。
# 所以服饰格必须**自取文**：先认角色槽位（clothing），没有就拼道具槽位
# （subject + material + details），并逐格给出"只有衣服、没有人"的硬约束。
COSTUME_NEG = (
    # 人一定要压死：服饰格里冒出人物就等于这格废了
    "person, people, crowd, group of figures, model, woman, girl, child, doll, "
    "mannequin head, hands, arms, legs, face, portrait, skin, cleavage, lingerie, "
    "bra, corset, underwear, swimwear, bald head, bare head, skull, faceless head, "
    "neck stump, neck, shoulders, "
    # 场外元素
    "hanger, hook, clip, stand, pole, wardrobe, closet, room interior, shop, shelf, "
    "label, tag, text, letters, watermark, logo, "
    # 面料格别出整件衣服
    "full dress, whole outfit in frame, garment silhouette, "
    # 重复与镜像
    "duplicate outfit, several identical dresses, mirrored copy, two columns, grid"
)


_GARMENT_WORDS = (
    "shirt", "blouse", "jacket", "coat", "suit", "uniform", "dress", "skirt",
    "trousers", "pants", "jeans", "sweater", "hoodie", "robe", "gown", "tunic",
    "apron", "overalls", "tee", "vest", "cardigan", "windbreaker", "anorak",
)


def _char_age(slots: dict) -> int | None:
    """从槽位里抠年龄：先看 age 槽，再看 identity/description 里的数字。"""
    import re as _re
    raw = str(slots.get("age") or "")
    m = _re.search(r"\d{1,2}", raw)
    if not m:
        blob = " ".join(str(slots.get(k) or "") for k in ("identity", "description", "face"))
        m = _re.search(r"(?:^|[,\s，])(\d{1,2})\s*(?:岁|yo|y/o|years?)\b", blob) or \
            _re.search(r"\b(1[0-9]|[2-5][0-9]|6[0-9])\b", blob)
    try:
        return int(m.group(1)) if m and m.lastindex else (int(m.group(0)) if m else None)
    except Exception:
        return None


def _ensure_costume(slots: dict) -> dict:
    """【#355 冒烟实测（P22 港风歌曲）】角色没有服装槽位时，绝不把衣服交给模型自由发挥。

    现场：阿俊 `description` 只有 `male, 17, music student，168cm, slim frame…`，
    **一个字都没写穿什么**，`clothing` 槽是空的 → 旧兜底 `_costume_text()` 退化成
    "one traditionally styled outfit"，模型按 90 年代港片脑补成「灰西装 + 深领带 +
    蓝西裤」，17 岁校服少年长成 27 岁中介；三视图一定稿，13 个镜头全跟着错。

    口径：① 有 clothing / outfit 就直接用；② 否则从 description 里找服装词；
    ③ 都找不到就按「年龄档 × 身份词」给一套该年代最不起眼的日常装，
    并把「西装/领带/皮鞋」写进负向（青少年角色尤其要压死）。
    返回同 dict（原地补 `clothing` 与 `_teen_guard` 标记）。
    """
    out = dict(slots or {})
    has_cloth = str(out.get("clothing") or "").strip()
    if not has_cloth:
        for k in ("outfit", "wardrobe", "costume"):
            v = str(out.get(k) or "").strip()
            if v:
                has_cloth = v
                break
    blob = " ".join(str(out.get(k) or "") for k in
                    ("description", "identity", "appearance", "role")).lower()
    if not has_cloth:
        found = [w for w in _GARMENT_WORDS if w in blob]
        if found:
            has_cloth = blob  # 描述里写了衣服：原文交给取词，别自己编
    age = _char_age(out)
    teen = age is not None and age < 20
    student = any(w in blob for w in ("student", "school", "学生", "校服", "uniform", "中学"))
    if not str(out.get("clothing") or "").strip():
        female = any(w in blob for w in ("female", "woman", "girl", "女"))
        if student:
            out["clothing"] = (
                "school uniform: plain white short-sleeve shirt buttoned to the collar, "
                "dark navy school blazer with a plain chest pocket, straight dark navy "
                "school trousers, worn dark leather lace-up shoes, no necktie"
                if not female else
                "school uniform: plain white short-sleeve shirt with a sailor collar, "
                "dark navy pleated knee-length school skirt, white ankle socks, "
                "worn black leather loafers, no necktie")
        elif teen:
            out["clothing"] = (
                "plain white cotton short-sleeve shirt, plain dark straight trousers, "
                "canvas sneakers" if not female else
                "plain light cotton blouse, plain dark mid-length skirt, canvas sneakers")
        else:
            out["clothing"] = (
                "plain period shirt with rolled sleeves, plain dark trousers, plain shoes"
                if not female else
                "plain period blouse, plain dark mid-length skirt, plain flat shoes")
    if teen:
        # 【#356】拆解层常把"校服"译成 "grey school blazer, dark blue trousers"——
        # 模型按商务西装理解，再加一条领带就成了 27 岁中介。校服必须把内搭与
        # 禁领带写死；青少年还要给脸和身形的年龄锚。
        cloth = str(out.get("clothing") or "")
        low = cloth.lower()
        if "blazer" in low or "uniform" in low or "school" in low:
            if "shirt" not in low:
                cloth = f"{cloth}, plain white shirt underneath"
            if "tie" not in low:
                cloth = f"{cloth}, no necktie"
            out["clothing"] = cloth
        ident = str(out.get("identity") or "")
        anchor = "teenage build, youthful unlined face, no stubble, no wrinkles"
        if "teenage" not in ident.lower():
            out["identity"] = f"{ident}, {anchor}".strip(", ")
        out["_teen_guard"] = "1"
    return out


def _teen_neg_extra(slots: dict) -> str:
    """青少年角色的负向：西装/领带/油头/胡须/中年体态一律禁。"""
    if not str(slots.get("_teen_guard") or ""):
        return ""
    return ("business suit, blazer, necktie, tie, formal menswear, waistcoat, "
            "middle-aged face, stubble, beard, receding hairline, heavy jaw, "
            "bulky middle-aged body")


def _trim_tail(text: str, n: int) -> str:
    words = str(text or "").split()[:n]
    while words and words[-1].lower().strip(",.") in (
            "at", "the", "a", "an", "of", "and", "with", "in", "on", "to", "for",
            "its", "his", "her", "their", "by", "from"):
        words.pop()
    return " ".join(words)


def _costume_text(slots: dict) -> tuple[str, str]:
    """服饰取文 → (主衣描述, 面料描述)。

    两种来源都要吃：角色槽位（clothing）与道具槽位（subject / material / details）。
    角色槽位按逗号切，只取第一件主衣 + 一双鞋（#308：清单式提示词会把裤子硬加进裙装）；
    道具槽位本身就是"这一件衣服"的完整描述，整条使用。
    """
    import re as _re
    out: list[str] = []
    c = str(slots.get("clothing") or "").strip()
    if c:
        parts = [x.strip() for x in _re.split(r"\s+-\s+|\s*,\s*", c) if x.strip()]
        foot = next((p for p in parts if _re.search(
            r"heel|boot|shoe|sandal|slipper|footwear|flat", p, _re.I)), "")
        if parts:
            out.append(parts[0])
        if foot and foot != (parts[0] if parts else ""):
            out.append(foot)
    for key, n in (("subject", 18), ("details", 14)):
        v = _trim_tail(slots.get(key), n)
        if v:
            out.append(v)
    garment = ", ".join(dict.fromkeys(out)) or "one traditionally styled outfit"
    return garment, _trim_tail(slots.get("material"), 14)


def _costume_part_prompt(slots: dict, preset: str, part: str) -> str:
    """服饰三格提示词（#316）：服装从角色板挪到道具域后的写法。"""
    from ..style_presets import get_style
    s = get_style(preset)
    garment, mat = _costume_text(slots)
    mat_s = f", made of {mat}" if mat else ""
    if part == "front":
        return (f"flat lay product photo of exactly one outfit: {garment}{mat_s}, "
                f"the whole outfit laid out flat and arranged neatly in a single row, "
                f"top-down view from directly above, garment only on an empty warm beige "
                f"parchment background, nothing else in frame, "
                f"{s['style_lock']}, studio product lighting, consistent design")
    if part == "both":
        # 【第二版实测】"invisible body / ghost mannequin" 写法在背面格里长出**光头**——
        # 隐形模特是电商术语，模型理解成"有身体没脸"。改成两张平铺（正/背各一），
        # 与主视格同一套视觉语言，彻底没有人体可画。
        return (f"two flat lay product shots side by side on an empty warm beige parchment "
                f"background, viewed from directly above: the left one is the front of the "
                f"outfit laid out flat with its sleeves and skirt spread open, the right one "
                f"is the very same outfit turned over and laid out flat showing its back, "
                f"{garment}{mat_s}, garment only in both, identical fabric, identical trims, "
                f"identical colour, {s['style_lock']}, studio product lighting")
    # 面料微距：颜色必须钉在衣服本身（material / subject 里的色与材），否则模型拿
    # "刺绣 + 蕾丝"自己编一套粉色内衣（实测）。第二版实测仍有"整条裙子缩在画面里"，
    # 所以正向必须明确"画面被布料填满、看不到整件衣服的轮廓"。
    return ", ".join(x for x in (
        garment,
        mat_s.lstrip(", "),
        "macro photograph filling the whole frame with the surface of this fabric, "
        "extreme close-up of weave, feather barb, embroidery, stitching and edge finishing, "
        "metal clasps and trims, the fabric surface runs past all four edges, "
        "no full dress, no garment silhouette, no body, no skin, no chest, no person, "
        "no hanger, no head",
        s["style_lock"],
        "macro product photography, soft even studio light, shallow depth of field") if x)


EXPR_DENOISE = 0.82   # 表情格 img2img 去噪；见 _heads_from_face 的注释


async def _heads_from_face(comfy, face_sq, slots: dict, preset: str, save_root: Path,
                           seed: int, pid, neg_text: str, unet: str,
                           beauty: str = "") -> Path:
    """表情格：以「面部特写」为 init 做 img2img，8 格同脸同装。

    用户要求「严格同脸，以面部特写为准；服装要与三视图保持一致」。纯文生图做不到——
    跨图每次重新掷骰子，8 格必然是另一个人（实测 task 503/508 都不是特写那张脸）。
    锁脸的两条路里，SDXL IPAdapter 会换底模家族（画风与 Qwen 资产板不一致），
    所以选中 img2img：init 就是特写本身复制 8 份，脸型、眉眼间距、领口衬衫都是
    **继承**来的；denoise 只负责在该结构上改表情。

    denoise 取值：0.40 以下眼睛嘴几乎不动（表情格会变成 8 张一样的脸）；
    0.62 以上开始脱离 init、发型和领口漂移。0.52 实测能改出皱眉/惊讶/愤怒的差异，
    同时保住 init 的脸型。这是本项目"转身/改表情 × 守脸"共用旋钮下的可用区间。

    【2026-12-07 复测修正】0.68 在这里**依然出 8 张一样的平静脸**：Qwen 走 cfg=1
    （蒸馏模型），提示词对"皱眉/愤怒"的引导极弱，图像基本跟着 init 走。把 denoise
    提到 0.82 才真正改出眉眼与嘴型差异，代价是发型轮廓小幅漂移 —— 用户对"8 个常用
    表情要真的不一样"的要求优先于发丝的像素级一致，脸型仍由 init 结构守住。
    """
    from PIL import Image
    tw, th = 1216, 832
    grid = _expr_init_grid(face_sq, tw, th)
    init_path = Path(save_root) / f"p{pid}_board_expr_init_{seed}.png"
    init_path.parent.mkdir(parents=True, exist_ok=True)
    grid.save(init_path)

    uploaded = await comfy.upload_image(init_path)
    wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
        "positive_text": _board_part_prompt(slots, preset, "heads", beauty=beauty),
        "negative_text": neg_text,
        "LoadImage.image": uploaded,
        "ImageScale.width": tw,
        "ImageScale.height": th,
        "KSampler.denoise": EXPR_DENOISE,
        "KSampler.seed": seed,
        "UNETLoader.unet_name": unet,
    })
    out = await comfy.run(wf, filename_prefix=f"drama_studio/p{pid}_board_heads",
                          save_root=save_root, timeout=600)
    return out[0]


FACE_DENOISE = 0.42     # 高清正脸重绘去噪；见 _face_closeup


async def _face_closeup(comfy, face_sq, slots: dict, preset: str, save_root: Path,
                        seed: int, pid, neg_text: str, unet: str,
                        px: int = 768, beauty: str = "") -> Path | None:
    """把三视图裁出的 ~160px 面部特写，重绘成 px 见方的高清正脸（#290）。

    【为什么必须重画】三视图是一张 1216×832 上排三个人，每格只有 ~405px 宽，
    切出来的"头肩带"再裁正方形，脸部**真实像素约 160×160**。旧流程把这 160px
    contain 到 620×370 存成 face_ref，等于拿一张马赛克当全片的身份参考 ——
    分镜里"这个人每镜只像七分"首先是参考图里没有可锁的细节。
    这里用 img2img 在这张脸上重绘一张 768 见方：构图/脸型/发型/领口都继承 init，
    denoise 0.42 只够补纹理（眉眼间距、皮肤、发丝），不会换人。
    """
    from PIL import Image
    init = Image.open(face_sq) if isinstance(face_sq, (str, Path)) else face_sq
    init = init.convert("RGB").resize((px, px), Image.LANCZOS)
    init_path = Path(save_root) / f"p{pid}_face_init_{seed}.png"
    init_path.parent.mkdir(parents=True, exist_ok=True)
    init.save(init_path)

    uploaded = await comfy.upload_image(init_path)
    wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
        "positive_text": _board_part_prompt(slots, preset, "face", beauty=beauty),
        "negative_text": neg_text,
        "LoadImage.image": uploaded,
        "ImageScale.width": px,
        "ImageScale.height": px,
        "KSampler.denoise": FACE_DENOISE,
        "KSampler.seed": seed,
        "UNETLoader.unet_name": unet,
    })
    out = await comfy.run(wf, filename_prefix=f"drama_studio/p{pid}_face_hi",
                          save_root=save_root, timeout=600)
    return out[0] if out else None


async def generate_portrait_board(db, task, params: dict) -> dict:
    """角色设计板（board 通道）：分格出图 + 程序拼成版。

    用户 2026-12-06 拍板的方向：**设计图的整体形态要保留**（主立绘居中 + 服装平铺 +
    表情头 + 材质 + 道具），但画面里的文字必须由程序写，不能让模型画。
    所以拆成 5 次单主题出图（每次只画一件具体的事，不出现 design sheet 语汇），
    再用 PIL 拼成一张竖版设计板：框线、标签、色卡、信息栏全是程序渲染的真字。
    """
    from ..scheduler.queue import update_progress
    from ..style_presets import ETHNICITY_PRESETS, get_style

    eid = params.get("entity_id")
    # 【#355】服装槽位为空不许放羊：先补年代/年龄适配的日常装，青少年再挂上衣齿负向。
    slots = _ensure_costume(params.get("slots") or {})
    # 【#388-S 用户拍板】兽形角色统一改写成「人形兽人」：三视图是站姿三格版式，
    # 四足体型根本表达不出来（P28 黑煞槽位写 four-legged，出图永远直立 + 多一条腿）。
    try:
        from ..style_presets import humanize_beast_slots
        _hb = humanize_beast_slots(slots)
        if _hb != slots:
            slots = _hb
            params = {**params, "slots": slots}
            if eid and db is not None:
                from ..db import Character
                _ent = db.get(Character, eid)
                if _ent is not None:
                    _persist = {k: v for k, v in slots.items() if k != "_quad_to_biped"}
                    _ent.prompt_json = json.dumps(_persist, ensure_ascii=False)
                    db.commit()
                    print(f"[#388-S] 兽形槽位改人形兽人：char{eid}", flush=True)
    except Exception as _e:
        print(f"[#388-S] 兽形槽位改写跳过：{_e}", flush=True)
    preset = params.get("style_preset") or "anime_2d"
    lifelike = params.get("lifelike", True)
    full = params.get("lifelike_full", False)
    beauty = _beauty_of(db, params)      # 【#307】颜值档：glow/fresh/raw

    model_key, model = await pick_model("portrait", params.get("prefer_tier"),
                                        params.get("model_key"),
                                        allowed_families=_supported_families("portrait"))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "sdxl")
    template_name = FAMILY_TEMPLATE.get(family, {}).get("portrait", "char_portrait.json")

    seed = random.randint(0, 2**31 - 1)
    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(params["project_id"]) / "assets"
    pid = params["project_id"]
    eid = params.get("entity_id")

    # 按格负面统一走模块级常量（BOARD_*_NEG），测试脚本复用同一份，避免生产/测试漂移
    jobs = [
        # 三视图：一次出图（画布上三个人），下面按格裁开 —— 保证同脸 + 真转身
        ("turn", _board_turnaround_prompt(slots, preset, beauty=beauty), 1216, 832, CLEAN_NEG),
        ("outfit", _board_part_prompt(slots, preset, "outfit"),
         960, 640, f"{OUTFIT_NEG}, {_outfit_neg_extra(slots)}"),
        ("detail", _board_part_prompt(slots, preset, "detail"), 768, 768, OBJ_NEG),
        ("props", _board_part_prompt(slots, preset, "props"), 768, 768, OBJ_NEG),
        # heads 不在这里：它必须等三视图裁出面部特写后再走 img2img（见下）
    ]
    BASE_NEG = (f"{NEGATIVE}, {CHAR_VIEW_NEG}, two people, multiple figures, collage, "
                f"panel grid, text, letters, chinese characters, watermark, headless body, "
                f"disembodied eyes, floating facial features")
    # 【#355】年龄 <20 的角色把「西装/领带/中年脸」压死（P22 阿俊就是这么变成 27 岁的）
    _tn = _teen_neg_extra(slots)
    if _tn:
        BASE_NEG = f"{BASE_NEG}, {_tn}"
    if beauty:
        from ..beauty import neg_clean
        BASE_NEG = neg_clean(beauty, BASE_NEG)
    # 【#388-P】槽位没写肩甲 → 三视图整图通道也压掉凭空长出的肩部装甲
    _sv = char_view_neg_extra(slots, preset)
    if _sv:
        BASE_NEG = f"{BASE_NEG}, {_sv}"
    # 【#388-R】风格级"照片味"负向：game_cg / guofeng_3d 不许出成实拍剧照
    _sne = style_neg_extra(preset)
    if _sne:
        BASE_NEG = f"{BASE_NEG}, {_sne}"
    got: dict[str, Path] = {}
    for i, (key, prompt, pw, ph, neg_extra) in enumerate(jobs):
        update_progress(db, task, 0.04 + i * 0.11, f"设计板 {i + 1}/{len(jobs)}：{key}")
        overrides = {
            "positive_text": prompt,
            "negative_text": ", ".join(x for x in (BASE_NEG, neg_extra) if x),
            "EmptyLatentImage.width": pw,
            "EmptyLatentImage.height": ph,
            "KSampler.seed": seed,
        }
        if family == "sdxl":
            overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
        else:
            overrides["UNETLoader.unet_name"] = model["weight"]
        try:
            wf = comfy.apply_overrides(comfy.load_template(template_name), overrides)
            out = await comfy.run(wf, filename_prefix=f"drama_studio/p{pid}_board_{key}",
                                  save_root=save_root, timeout=600)
            if out:
                got[key] = out[0]
        except Exception as e:                      # 单格失败不毁整张板
            print(f"[board] {key} failed: {e}")

    # 三视图整图 → 等分裁成 front / side / back 三格（同一张脸、真转身）
    turn = got.pop("turn", None)
    if turn:
        try:
            got.update(_cut_turnaround(turn, save_root, pid, seed))
        except Exception as e:
            print(f"[board] turnaround cut failed: {e}")

    if "front" not in got:
        raise RuntimeError("设计板三视图生成失败（正面缺失）")

    # 面部特写 = 三视图正面格裁出来的那张脸，它是板上唯一的"标准脸"
    face_sq = face_board = None
    try:
        face_sq, face_board = _face_from_front(got["front"])
    except Exception as e:
        print(f"[board] face crop failed: {e}")

    # 【#290】把 160px 小脸重绘成 768 见方的高清正脸：它同时是表情格 init、
    # 版面里的"面部特写"格、以及入库的 face_ref（全片脸锁）。失败则回落旧的放大版。
    if face_sq is not None and family != "sdxl":
        update_progress(db, task, 0.56, "设计板：高清正脸（160px 重绘到 768，脸锁源）")
        try:
            _hi = await _face_closeup(comfy, face_sq, slots, preset, save_root, seed, pid,
                                      f"{BASE_NEG}, {HEAD_NEG}", model["weight"],
                                      beauty=beauty)
            if _hi:
                from PIL import Image as _PImg
                with _PImg.open(_hi) as _im:
                    face_board = _im.convert("RGB").copy()
                face_sq = face_board     # 版面、入库、表情格 init 全用这张高清脸
                got["face_hi"] = _hi
                print(f"[board] 高清正脸 -> {Path(_hi).name}")
        except Exception as e:            # 失败不阻断：退回旧的 160px 放大版
            print(f"[board] face closeup failed: {e}")

    # 表情格：以面部特写为 init 做 img2img —— 脸和服装都是继承的，保证严格同脸
    if face_sq is not None and family != "sdxl":
        update_progress(db, task, 0.60, "设计板 5/5：表情（基于面部特写 img2img，严格同脸）")
        try:
            got["heads"] = await _heads_from_face(
                comfy, face_sq, slots, preset, save_root, seed, pid,
                f"{BASE_NEG}, {HEAD_NEG}", model["weight"], beauty=beauty)
        except Exception as e:                      # 单格失败不毁整张板
            print(f"[board] heads(i2i) failed: {e}")
    elif face_sq is not None:
        # SDXL 家族没有对应的 Qwen img2img 模板，退回纯文生图（脸会与特写不同源）
        update_progress(db, task, 0.60, "设计板 5/5：表情（SDXL 回退文生图）")
        try:
            wf = comfy.apply_overrides(comfy.load_template(template_name), {
                "positive_text": _board_part_prompt(slots, preset, "heads", beauty=beauty),
                "negative_text": ", ".join(x for x in (BASE_NEG, HEAD_NEG) if x),
                "EmptyLatentImage.width": 1216, "EmptyLatentImage.height": 832,
                "KSampler.seed": seed,
                "CheckpointLoaderSimple.ckpt_name": model["weight"],
            })
            out = await comfy.run(wf, filename_prefix=f"drama_studio/p{pid}_board_heads",
                                  save_root=save_root, timeout=600)
            if out:
                got["heads"] = out[0]
        except Exception as e:
            print(f"[board] heads fallback failed: {e}")

    update_progress(db, task, 0.92, "PIL 拼版：三视图 + 面部特写 + 服装 / 表情 / 材质 / 道具")
    name = params.get("entity_name") or ""
    eth_label = ""
    eth_v = (slots.get("ethnicity") or "").strip().lower()
    if eth_v:
        eth_label = ETHNICITY_PRESETS.get(eth_v, (eth_v, ""))[0]
    board_path, face_path = _compose_board_image(got, pid, eid, seed, name, eth_label,
                                                 face_img=face_board)
    await comfy.free_memory()

    saved = []
    for path, kind in ((board_path, "base_look"), (face_path, "face_ref")):
        img = AssetImage(project_id=pid, kind=kind, character_id=eid, file_path=str(path),
                         prompt=character_view_prompt(slots, preset, "front", lifelike, full),
                         meta_json=json.dumps({"compose": "board",
                                               "parts": list(got.keys()), "seed": seed,
                                               "entity_type": "character", "entity_id": eid,
                                               "model_key": model_key},
                                              ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": kind})

    # 【2026-12-07】首版设计板自动写角色默认脸锁。
    # 分镜端解析脸锁只认 characters.face_lock_path（空 = 自动择优），
    # 不在这里写的话，新角色从头到尾都没有脸锁，同一角色在不同镜头里就会换脸
    # ——这正是"资产的陈默"和"分镜里的陈默"完全不是一张脸的直接原因。
    try:
        from ..db import Character as _Char
        ch = db.get(_Char, int(eid))
        if ch is not None and face_path.exists():
            cur = (getattr(ch, "face_lock_path", "") or "").strip()
            # 2026-12-07 冒烟实测：旧实现只在"锁为空"时写一次，于是**重跑角色板后
            # 脸锁仍钉在旧 face 上**——项目 7 的林默重画成成年版了，首帧却还在用
            # 第一版"少年脸"当参考，等于白改。规则改为：锁指向本角色**自动生成的
            # face**（文件名含 _portrait{id}_face_）时，随新板刷新；指向其它文件
            # （用户手动上传/钉死的参考）时才不动。
            auto_locked = (not cur) or (f"_portrait{int(eid)}_face_" in Path(cur).name)
            if auto_locked:
                ch.face_lock_path = str(face_path)
                db.commit()
                print(f"[board] 角色#{eid} 自动脸锁 -> {face_path.name}")
            else:
                print(f"[board] 角色#{eid} 保留手动脸锁 -> {Path(cur).name}")
    except Exception as e:      # 锁脸失败不能拖垮出图
        print(f"[board] auto face_lock failed: {e}")
    return {"assets": saved, "model_key": model_key, "compose": "board"}


def _model_family_overrides(model: dict, family: str) -> dict:
    """按家族给出「权重类」覆盖项（board 通道的每格出图共用）。"""
    if family == "sdxl":
        return {"CheckpointLoaderSimple.ckpt_name": model["weight"]}
    if family == "qwen_image_2512":
        return {"UNETLoader.unet_name": model["weight"],
                "CLIPLoader.clip_name": model["clip_weight"],
                "VAELoader.vae_name": model["vae_weight"],
                "LoraLoaderModelOnly.lora_name": model["lora_weight"]}
    if family == "moss_image":
        return {"UNETLoader.unet_name": model["weight"],
                "CLIPLoader.clip_name": model["clip_weight"],
                "LoraLoaderModelOnly.lora_name": model["lora_weight"]}
    return {"UNETLoader.unet_name": model["weight"]}


async def _run_board_parts(comfy, model, family, template_name, jobs, save_root: Path,
                           pid, seed: int, db, task, tag: str, fname_tag: str = "") -> dict:
    """按格出图。jobs: `[(key, prompt, w, h, neg)]` → `{key: Path}`。

    单格失败只跳过该格（拼版那边 paste 不到就留空框），不毁整张板。

    `fname_tag` 必须带实体 id（`prop4_board`）。**踩坑**：一开始直接用 tag
    （`prop_board`）当文件名，结果所有道具的主视格全叫 `p6_prop_board_hero`，
    ComfyUI 靠自增后缀勉强不覆盖，但资产目录里堆一堆 `p6_prop_board_hero_00005_`
    完全分不清属于哪个道具，人工排查和下游引用都会串。（2026-12-07）
    """
    from ..scheduler.queue import update_progress
    got: dict[str, Path] = {}
    step = 0.72 / max(1, len(jobs))
    for i, job in enumerate(jobs):
        key, prompt, pw, ph, neg = job[:5]
        # 【#364 实测】job 允许带第 6 项「单独 seed」：三空景共用一个 seed 时，
        # 同一个潜空间布局会把反打也画成正面那一版（窗在背景、门在左），
        # 换 seed 才能真的转到房间另一头。
        jseed = int(job[5]) if len(job) > 5 else seed
        update_progress(db, task, 0.05 + i * step, f"{tag} {i + 1}/{len(jobs)}：{key}")
        overrides = {
            "positive_text": prompt,
            "negative_text": neg,
            "EmptyLatentImage.width": max(256, int(pw) // 16 * 16),
            "EmptyLatentImage.height": max(256, int(ph) // 16 * 16),
            "KSampler.seed": jseed,
        }
        overrides.update(_model_family_overrides(model, family))
        # 单格重试一次：ComfyUI 偶尔在换模型/显存碎片时直接报错（实测 "main failed" → 整张板报废），
        # 隔 3 秒重排一次基本都能过；两次都失败才跳过该格。
        for attempt in (1, 2):
            try:
                wf = comfy.apply_overrides(comfy.load_template(template_name), overrides)
                out = await comfy.run(wf, filename_prefix=f"drama_studio/p{pid}_{fname_tag or tag}_{key}",
                                      save_root=save_root, timeout=900)
                if out:
                    got[key] = out[0]
                    break
            except Exception as e:
                print(f"[{tag}] {key} failed (attempt {attempt}): {e}")
                if attempt == 1:
                    try:
                        await comfy.free_memory()
                    except Exception:
                        pass
                    await asyncio.sleep(3)
    return got


def _board_part_negative(role: str, preset: str, extra: str = "", part: str = "",
                         flat: bool = False) -> str:
    """设计板分格的负面：人形排除（场景/道具老规矩）+ 该格专属的版式压制。

    `design_board.part_negative` 按格给词：三视格/场景格连字母都压掉；道具主视/细节格
    只压"版面标注"（箭头、尺寸线、色卡、design sheet 语汇），因为那里的手写与字是画面内容。
    `flat=True` 时纸纹格还会压掉岩石/山体（实测纸边被画成岩层断面）。
    """
    from .design_board import part_negative
    extra_neg = extra
    # 【#284】场景格（除"平面草图"格——那张本来就是中性制图）追加媒材负向：
    # anime_2d 项目的场景主图被写实先验带走，正向风格锁压不住（P13/P14 各一遍）。
    if role == "scene" and part != "plan":
        try:
            from ..style_presets import medium_neg
            _mn = medium_neg(preset)
            if _mn:
                extra_neg = ", ".join(x for x in (extra, _mn) if x)
        except Exception:
            pass
    return ", ".join(x for x in (_negative_for(role, preset),
                                 part_negative(role, part, flat=flat), extra_neg) if x)


def _canon_from_slots(slots: dict) -> str:
    """把主场景的槽位压成一句「组外观锚」。

    这段文本会原样追加到组内每个场景的每一格提示词里：座椅颜色、扶手材质、地板、
    灯具这些"一眼认出是不是同一辆车"的特征全部固定，避免每个机位各画一辆新车。
    """
    def _g(k):
        return " ".join(str((slots or {}).get(k) or "").split())[:220]
    bits = [x for x in (_g("space"), _g("elements"), _g("material"), _g("light")) if x]
    if not bits:
        return ""
    return ("identical physical set as the establishing shot, " + ", ".join(bits)
            + ", exactly the same vehicle body, livery, seat colour, floor and handrail "
              "materials, same light fixtures and same colour temperature, no redesign")


def _project_aspect(db, pid) -> str:
    """项目画幅（#289）：场景/道具分格要按它出图，否则竖屏项目拿横图当锚。"""
    from ..aspect import normalize_aspect
    try:
        pj = db.get(Project, int(pid))
    except Exception:
        pj = None
    return normalize_aspect(getattr(pj, "aspect_ratio", None) if pj is not None else None)


def _scene_group(db, pid: int, eid) -> dict | None:
    """取场景所属的「同一物理空间」组（组内共用外观锚 + 同一个 seed）。"""
    import hashlib
    from sqlalchemy import select
    from ..db import Scene
    if not eid:
        return None
    try:
        me = db.get(Scene, int(eid))
    except Exception:
        me = None
    if me is None:
        return None
    key = (getattr(me, "set_key", "") or "").strip()
    if not key:
        return None
    members = db.scalars(select(Scene).where(Scene.project_id == pid,
                                             Scene.set_key == key)
                         .order_by(Scene.id)).all()
    master = members[0] if members else me
    canon = next((m.set_canon.strip() for m in members if (m.set_canon or "").strip()), "")
    if not canon:
        try:
            canon = _canon_from_slots(json.loads(master.prompt_json or "{}"))
        except Exception:
            canon = ""
    seed = int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16) % (2 ** 31 - 1)
    return {"key": key, "canon": canon, "seed": seed, "members": members,
            "master": master, "master_main": _latest_scene_main(db, pid, master.id),
            "is_master": master.id == me.id}


async def generate_scene_board(db, task, params: dict) -> dict:
    """场景设计板：4 格单主题出图 → 程序拼版（框线、标签、信息栏、色卡全程序画）。

    用户 2026-12-07 要求：场景设计图也仿照角色设计板，文字部分完全交给代码渲染。
    旧通道一整段 `SCENE_DESIGN_SPEC`（主图 + 二角度 + 平面草图 + 材质 + 手绘箭头 +
    手写标注 + 色卡）逼着底模写中文标注，出来的全是伪字。
    """
    from ..scheduler.queue import update_progress
    from .design_board import cn_gloss, cn_name, compose_scene_board, scene_part_prompt

    slots = params.get("slots") or {}
    preset = params.get("style_preset") or "anime_2d"
    lifelike = params.get("lifelike", True)
    pid = params["project_id"]
    eid = params.get("entity_id")

    model_key, model = await pick_model("scene", params.get("prefer_tier"),
                                        params.get("model_key"),
                                        style_family=style_family(preset),
                                        allowed_families=_supported_families("scene"))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "sdxl")
    template_name = FAMILY_TEMPLATE.get(family, {}).get("scene")
    if not template_name:
        raise RuntimeError(f"family={family} role=scene 尚无模板")

    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(pid) / "assets"
    save_root.mkdir(parents=True, exist_ok=True)
    group = _scene_group(db, pid, eid)
    # 组内共用同一个 seed：同底模 + 同 seed，配色/材质/线条风格基本锁死，
    # 各机位只是"换个机位看同一个空间"，而不是各画一辆新车。
    seed = int(group["seed"]) if group else random.randint(0, 2 ** 31 - 1)
    canon = (group or {}).get("canon") or ""
    if group:
        print(f"[scene board] 场景#{eid} 属于组 {group['key']}（{len(group['members'])} 个机位），"
              f"共用 seed={seed}，外观锚 {len(canon)} 字")

    jobs = [
        # 主/二角度/平面/材质统一 16:9 横画 —— 【#317】四格共用同一个比例，
        # 拼版时格子高度按图算，四格的缩放比因此完全一致（此前材质格是 1024×768，
        # 塞进 1.88 的框里左右各空 148px，是"场景图比例不协调"的主因）。
        ("main", scene_part_prompt(slots, preset, "main", lifelike), 1216, 688, ""),
        ("angle2", scene_part_prompt(slots, preset, "angle2", lifelike), 1216, 688, ""),
        ("plan", scene_part_prompt(slots, preset, "plan", lifelike), 1216, 688, ""),
        ("detail", scene_part_prompt(slots, preset, "detail", lifelike), 1216, 688, ""),
    ]
    # 【#289】竖屏项目额外出一张**按项目画幅的竖版主视角**，当场景锚图入库。
    # 旧做法是拿 1216×688 横图当锚，分镜端 cover 裁到 9:16 只剩中间一条竖条，
    # 左右各 2/3 的空间信息全丢 —— 于是"同一个站台每镜长得都不一样"。
    _asp = _project_aspect(db, pid)
    _aw, _ah = asset_dims(_asp)
    if _ah > _aw:
        # 【#388-N P29】竖版主视角虽然按 9:16 出了，但内容跑掉：画面 2/3 是蓝天，
        # 广场本体被压到最下面一条——这种图当首帧锚图，分镜一裁就只剩天空。
        # 补构图约束：主体压满画面、地平线压低、禁大面积空天。
        jobs.append(("main_v",
                     scene_part_prompt(slots, preset, "main", lifelike) +
                     ", vertical portrait composition, tall framing, the set fills the "
                     "full height of a 9:16 frame, no letterbox, "
                     "the architecture and key set pieces fill at least two thirds of the "
                     "frame, horizon line low in the frame, no large empty sky",
                     _aw, _ah, ""))
    # 外观锚追加到三个"画面"格（平面草图是线稿工具图，不吃材质/涂装词）
    if canon:
        jobs = [(k, p if k == "plan" else f"{p}, {canon}", w, h, n) for k, p, w, h, n in jobs]
    # 【#363 P24】场景否向词：室内禁露天/断顶、现代禁砖石废墟。走 negative_text，
    # 不写进正向（正向上写 "no X" 会被底模当名词画出来，画室就是这么长出砖柱的）。
    from ..style_presets import scene_negative_extra as _sne
    from ..style_presets import style_neg_extra as _sne2
    _sneg = ", ".join(x for x in (_sne(slots), _sne2(preset)) if x)
    jobs = [(k, p, w, h, _board_part_negative("scene", preset,
                                              ", ".join(x for x in (n, _sneg) if x), k))
            for k, p, w, h, n in jobs]
    # 分格原图落到 `assets/_parts/`：它们是拼版原料，不是成品资产图。
    # 混在 assets/ 顶层会被人工和脚本当成"第 N 版资产图"，之前已经造成过误选。
    got = await _run_board_parts(comfy, model, family, template_name, jobs,
                                 save_root / "_parts",
                                 pid, seed, db, task, "scene_board",
                                 fname_tag=f"scene{eid}_board")
    if "main" not in got:
        raise RuntimeError("场景设计板主视角生成失败")

    update_progress(db, task, 0.86, "程序拼版：主视角 + 第二角度 + 平面布局 + 材质 / 信息栏（中文）/ 色卡")
    # 标题也要一起中文化：实体名在库里可能是英文 slug，直接印上去就是英文大标题
    disp = await cn_gloss(slots)
    _nm = await cn_name(params.get("entity_name") or "", str(slots.get("space") or ""))
    board_path, main_path = compose_scene_board(
        got, pid, eid, seed, _nm, disp, save_root,
        plain_src=got.get("main_v") or got.get("main"))
    await comfy.free_memory()

    saved = []
    _gmeta = {"set_key": (group or {}).get("key", ""), "group_seed": seed,
              "canon_len": len(canon)}
    rows = [(board_path, {"design_sheet": True, "design_kind": "scene", "compose": "board",
                          "parts": list(got.keys()), "seed": seed, "model_key": model_key,
                          "entity_type": "scene", "entity_id": eid, **_gmeta})]
    if main_path is not None:
        # 主视角纯图单独立一条：分镜场景参考拿它（整张板带 design_sheet，会被跳过）
        rows.append((main_path, {"plain_view": True, "scene_main": True, "seed": seed,
                                 "model_key": model_key, "entity_type": "scene",
                                 "entity_id": eid, "from_board": True, **_gmeta}))
    for path, meta in rows:
        img = AssetImage(project_id=pid, kind="scene", file_path=str(path),
                         prompt=params.get("base_prompt") or "",
                         meta_json=json.dumps(meta, ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": "scene"})

    # 【2026-12-07】场景板重做后同步场景锚图。
    # 分镜的场景参考读的是 `scenes.anchor_path`，板子重做了却不同步的话，
    # 资产库里明明是新的场景板，分镜里永远拿第一版旧的纯净图
    # ——"资产库的图在分镜里没用上"的一半根因就在这里。
    # 只覆盖三种情况：锚图为空 / 文件已丢失 / 原锚图本来就是 board 产物；
    # 用户手动设的自定义锚图不动。
    if main_path is not None and eid:
        try:
            from ..db import Scene as _Scene
            sc = db.get(_Scene, int(eid))
            cur = (getattr(sc, "anchor_path", "") or "").strip() if sc is not None else ""
            board_name_prefix = f"p{pid}_scene{int(eid)}_main_"
            # iso 布局图（自动生成的占位锚）也让位给设计板主视角：iso 是"看结构"的
            # 微缩剖面，拿来当分镜环境参考会把镜头画成玩具模型。
            cur_is_iso = False
            if cur:
                try:
                    from sqlalchemy import select as _sel
                    for _r in db.scalars(_sel(AssetImage).where(
                            AssetImage.project_id == pid,
                            AssetImage.file_path == cur)).all():
                        if json.loads(_r.meta_json or "{}").get("iso_layout"):
                            cur_is_iso = True
                            break
                except Exception:
                    cur_is_iso = False
            if sc is not None and (not cur or not Path(cur).exists() or cur_is_iso
                                   or Path(cur).name.startswith(board_name_prefix)):
                # 组内非主场景：锚图统一指向主场景主视角图（同一空间只认一张"定妆照"），
                # 分镜首帧的环境参考因此天然是同一辆车 → 三个机位拍出来才像同一辆。
                _use = str(main_path)
                if group and not group.get("is_master"):
                    _mm = (group.get("master_main") or "").strip()
                    if _mm and Path(_mm).exists():
                        _use = _mm
                sc.anchor_path = _use
                db.commit()
                print(f"[scene board] 场景#{eid} 锚图同步 -> {Path(_use).name}")
        except Exception as e:
            print(f"[scene board] anchor sync failed: {e}")
    return {"assets": saved, "model_key": model_key, "compose": "board"}


async def generate_scene_angles(db, task, params: dict) -> dict:
    """【锁空间 ①】场景三空景定标：正面 / 左前 45° / 右反打，全部**无人**。

    为什么单独一批而不是塞进设计板：设计板是给美术看的四格（主视/二角度/平面/材质），
    拼版之后没法直接当"机位参考图"喂给分镜（带框线、标签、色卡，模型会照着画版面）。
    这里出的是三张**干净空景**，`assets/p{pid}_scene{eid}_angles.json` 记角度→文件，
    分镜按镜头卡的 `camera_angle` 取对应那张当环境参考（见 `craft_rules.pick_scene_angle`）。
    """
    from ..scheduler.queue import update_progress
    from .design_board import scene_part_prompt
    from . import craft_rules as craft

    pid = int(params["project_id"])
    eid = int(params.get("scene_id") or params.get("entity_id") or 0)
    if not eid:
        raise RuntimeError("缺少 scene_id")
    sc = db.get(Scene, eid)
    if sc is None:
        raise RuntimeError(f"场景 #{eid} 不存在")
    project = db.get(Project, pid)
    preset = (getattr(project, "style_preset", "") or "anime_2d") if project else "anime_2d"
    lifelike = params.get("lifelike", True)
    redo = bool(params.get("redo", False))
    want = [a for a in (params.get("angles") or list(craft.ANGLES)) if a in craft.ANGLES]
    if not want:
        want = list(craft.ANGLES)

    idx = craft.load_angles(pid, eid)
    todo = []
    for a in want:
        p = str((idx.get(a) or {}).get("path") or "")
        if redo or not p or not Path(p).is_file():
            todo.append(a)
    if not todo:
        update_progress(db, task, 1.0, "三空景已齐（正面 / 左前45° / 右反打）")
        return {"scene_id": eid, "angles": idx, "skipped": want}

    try:
        slots = json.loads(sc.prompt_json or "{}")
    except Exception:
        slots = {}
    group = _scene_group(db, pid, eid)
    seed = int(group["seed"]) if group else random.randint(0, 2 ** 31 - 1)
    canon = (group or {}).get("canon") or ""
    base = scene_part_prompt(slots, preset, "main", lifelike)
    if canon:
        base = f"{base}, {canon}"
    # 同一组场景共用同一个 seed，三张空景之间才不会各画一套家具
    from ..style_presets import scene_negative_extra as _sne
    from ..style_presets import style_neg_extra as _sne2
    neg = _board_part_negative("scene", preset,
                               ", ".join(x for x in (_sne(slots), _sne2(preset)) if x),
                               "main")
    asp = _project_aspect(db, pid)
    w, h = asset_dims(asp)

    model_key, model = await pick_model("scene", params.get("prefer_tier"),
                                        params.get("model_key"),
                                        style_family=style_family(preset),
                                        allowed_families=_supported_families("scene"))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "sdxl")
    template_name = FAMILY_TEMPLATE.get(family, {}).get("scene")
    if not template_name:
        raise RuntimeError(f"family={family} role=scene 尚无模板")

    jobs = []
    for a in todo:
        jneg = neg
        jseed = seed
        jbase = base
        if a == "reverse":
            # 反打量的是「进门那面墙」：窗必须在镜头背后（正向已写死），
            # 负向再压掉窗景，并且正向里把设定中的窗/夜景分句整段摘掉——
            # 只写"窗在背后"没用，模型照样把落地窗端端正正摆在背景。
            jbase = f"{craft.strip_window_segments(base)}, {craft.REVERSE_WALL_CLAUSE}"
            jneg = (neg + ", big window wall, floor-to-ceiling window, city skyline through glass, "
                          "window frame in the background, same framing as the front view")
            jseed = seed + 9176
        jobs.append((a, craft.empty_plate_prompt(jbase, a), w, h, jneg, jseed))
    comfy = ComfyUIAdapter()
    got = await _run_board_parts(comfy, model, family, template_name, jobs,
                                 craft.assets_dir(pid), pid, seed, db, task,
                                 "场景空景定标", fname_tag=f"scene{eid}_angle")
    await comfy.free_memory()

    saved = []
    for a, path in got.items():
        meta = {"scene_angle": a, "plain_view": True, "from_angles": True,
                "seed": seed, "model_key": model_key, "entity_type": "scene",
                "entity_id": eid, "aspect": asp,
                "set_key": (group or {}).get("key", "")}
        img = AssetImage(project_id=pid, kind="scene", file_path=str(path),
                         prompt=params.get("base_prompt") or "",
                         meta_json=json.dumps(meta, ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        idx[a] = {"path": str(path), "asset_id": img.id, "seed": seed}
        saved.append({"angle": a, "path": str(path), "asset_id": img.id})
    craft.save_angles(pid, eid, idx)
    update_progress(db, task, 0.98, f"三空景落库 {len(saved)} 张（{craft.ANGLE_ZH.get(todo[0], '')}…）")
    return {"scene_id": eid, "angles": idx, "saved": saved, "missing": [a for a in want if a not in idx]}


async def generate_prop_board(db, task, params: dict) -> dict:
    """道具设计板：3 格单主题出图 → 程序拼版。

    与场景同一套分工。立体道具出「3/4 主视 + 正侧顶三视（一张横图切三格）+ 材质微距」；
    扁平纸面道具（名单/车票/照片）换「俯视平铺 + 正反两面 + 纸纹墨迹」——
    沿用 `is_flat_prop` 判定，因为"立体器物"的语汇会把一张纸画成雕花器皿（历史事故）。
    """
    from ..scheduler.queue import update_progress
    from .design_board import cn_gloss, cn_name, compose_prop_board, prop_part_prompt
    from ..style_presets import is_flat_prop, is_card_prop, is_costume_prop

    slots = params.get("slots") or {}
    preset = params.get("style_preset") or "anime_2d"
    lifelike = params.get("lifelike", True)
    pid = params["project_id"]
    eid = params.get("entity_id")
    name = params.get("entity_name") or ""
    surface = (params.get("surface_text") or "").strip()
    flat = is_flat_prop(str(slots.get("subject") or ""), str(slots.get("details") or ""), name)
    # 【#388】纸面道具去塑料化：拆解槽位会把"排班表"写成 "glossy laminated plastic
    # roster board"，判定层认它是纸、分格提示词却照槽位画成一块黑亮塑料板。
    # 在**出图入口**统一改词，改完写回实体，后续 re-render / 分镜提示词都用同一份。
    from ..style_presets import paperize_prop_slots, eraize_prop_slots
    _pz = paperize_prop_slots(name, slots)
    # 【#388-O】古代/仙侠剧里"现代铁皮油桶"这类槽位改成前工业器物；
    # era 由项目题材/简介判定（同 _guard_prop_era 的口径），判不出就不动。
    try:
        from .script_service import _era_of
        from ..db import Project
        _proj = db.get(Project, pid) if db is not None else None
        if _proj is not None:
            _era = _era_of(_proj, None)
            _pz2 = eraize_prop_slots(name, _pz, _era)
            if _pz2 != _pz:
                print(f"[#388-O] 道具时代化：prop{eid} {name}（{_era}）", flush=True)
                _pz = _pz2
    except Exception as _e:
        print(f"[#388-O] 时代判定跳过：{_e}", flush=True)
    # 【#388-W】名单类纸面（排班表/名单）必须有人名：传本项目角色名给排版层。
    _cast: list[str] = []
    try:
        from ..db import Character, Project as _P
        if db is not None:
            _p0 = db.get(_P, pid)
            if _p0 is not None:
                _cast = [c.name for c in (db.query(Character)
                                          .filter(Character.project_id == pid)
                                          .order_by(Character.id).all()) if c.name]
    except Exception as _e:
        print(f"[#388-W] 名单角色名读取跳过：{_e}", flush=True)
    try:
        from .design_board import ensure_paper_slots
        _pz = ensure_paper_slots(name, _pz, _cast)
    except Exception as _e:
        print(f"[#388-W] 纸面内容补全跳过：{_e}", flush=True)
    if _pz != slots:
        slots = _pz
        params = {**params, "slots": slots}
        if eid and db is not None:
            try:
                from ..db import Prop
                _ent = db.get(Prop, eid)
                if _ent is not None:
                    _ent.prompt_json = json.dumps(slots, ensure_ascii=False)
                    db.commit()
                    print(f"[#388] 纸面道具槽位去塑料化：prop{eid} {name}", flush=True)
            except Exception as _e:
                db.rollback()
                print(f"[#388] 槽位回写失败（不影响出图）：{_e}", flush=True)
    # 【#285】工牌/证件/银行卡：平的但不是纸，走卡片版式（见 prop_part_prompt 的 card 分支）
    card = is_card_prop(name, str(slots.get("subject") or ""), str(slots.get("details") or ""))
    # 【#316】服装/服饰：角色板上的服装格挪到道具域后走服饰版式（平铺 + 正背 + 面料）。
    # 卡片/纸面优先——一张"纸质服装图样"仍按纸走；服饰与 flat 互斥。
    costume = (not flat and not card) and is_costume_prop(
        name, str(slots.get("subject") or ""), str(slots.get("details") or ""))

    model_key, model = await pick_model("prop", params.get("prefer_tier"),
                                        params.get("model_key"),
                                        style_family=style_family(preset),
                                        allowed_families=_supported_families("prop"))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "sdxl")
    template_name = FAMILY_TEMPLATE.get(family, {}).get("prop")
    if not template_name:
        raise RuntimeError(f"family={family} role=prop 尚无模板")

    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(pid) / "assets"
    save_root.mkdir(parents=True, exist_ok=True)
    seed = random.randint(0, 2 ** 31 - 1)

    kw = {"flat": flat, "surface_text": surface, "name": name, "lifelike": lifelike,
          "card": card}
    if costume:
        # 服饰三格：整身平铺 / 正背两面 / 面料与刺绣。提示词自 `_costume_text` 取文
        # （角色槽位 clothing 或道具槽位 subject+material 都吃），负向用 COSTUME_NEG
        # 压死"人 / 内衣 / 重复套"，再叠加本体品类禁加词（裙装不加裤）。
        jobs = [
            ("hero", _costume_part_prompt(slots, preset, "front"), 1024, 1216, ""),
            ("ortho", _costume_part_prompt(slots, preset, "both"), 1216, 832, ""),
            ("detail", _costume_part_prompt(slots, preset, "detail"), 1216, 512, ""),
        ]
        _cneg = f"{COSTUME_NEG}, {_outfit_neg_extra(slots)}"
        jobs = [(k, p, w, h, f"{_board_part_negative('prop', preset, _cneg, k, flat=False)}")
                for k, p, w, h, _ in jobs]
    else:
        jobs = [
            ("hero", prop_part_prompt(slots, preset, "hero", **kw), 1024, 1024, ""),
            ("ortho", prop_part_prompt(slots, preset, "ortho", **kw), 1216, 832, ""),
            ("detail", prop_part_prompt(slots, preset, "detail", **kw), 1216, 512, ""),
        ]
        _pne = style_neg_extra(preset)      # 【#388-R】风格级照片味负向
        jobs = [(k, p, w, h, _board_part_negative(
                    "prop", preset, ", ".join(x for x in (n, _pne) if x), k, flat=flat))
                for k, p, w, h, n in jobs]
    got = await _run_board_parts(comfy, model, family, template_name, jobs,
                                 save_root / "_parts",
                                 pid, seed, db, task, "prop_board",
                                 fname_tag=f"prop{eid}_board")
    if "hero" not in got:
        raise RuntimeError("道具设计板主视角生成失败")

    update_progress(db, task, 0.86, "程序拼版：主视 + 多视图 + 材质 / 信息栏（中文）/ 色卡")
    # 标题单独走「实体名中文化」：英文 slug（bus_ticket / system_list）直接印上去
    # 就是英文大标题；而通用翻译又会把 system_list 译成「系统列表」，所以带上
    # subject 槽位当上下文，由 cn_name 判它实际是什么东西。
    disp = await cn_gloss(slots)
    disp_name = await cn_name(name, f"{slots.get('subject') or ''}；{slots.get('purpose') or ''}")
    board_path, main_plain = compose_prop_board(got, pid, eid, seed, disp_name, disp, save_root,
                                                flat=flat, costume=costume)
    await comfy.free_memory()

    saved = []
    img = AssetImage(project_id=pid, kind="prop", file_path=str(board_path),
                     prompt=params.get("base_prompt") or "",
                     meta_json=json.dumps({"design_sheet": True, "design_kind": "prop",
                                           "compose": "board", "flat": flat,
                                           "costume": bool(costume),
                                           "parts": list(got.keys()), "seed": seed,
                                           "model_key": model_key,
                                           "entity_type": "prop", "entity_id": eid},
                                          ensure_ascii=False))
    db.add(img)
    db.commit()
    db.refresh(img)
    saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": "prop"})
    # 主视角纯净单图单独立一条：分镜的道具 IPA 参考拿它，不拿整张板
    if main_plain is not None and Path(main_plain).exists():
        pimg = AssetImage(project_id=pid, kind="prop", file_path=str(main_plain),
                          prompt=params.get("base_prompt") or "",
                          meta_json=json.dumps({"plain_view": True, "prop_main": True,
                                                "flat": flat, "seed": seed,
                                                "model_key": model_key,
                                                "entity_type": "prop", "entity_id": eid,
                                                "from_board": True}, ensure_ascii=False))
        db.add(pimg)
        db.commit()
        db.refresh(pimg)
        saved.append({"asset_id": pimg.id, "file_path": pimg.file_path, "kind": "prop"})
    return {"assets": saved, "model_key": model_key, "compose": "board"}


async def refine_asset(db, task, params: dict) -> dict:
    """初图 → img2img 低幅度微调（默认 denoise 0.12），修复塑料感/增加自然质感。"""
    from ..scheduler.queue import update_progress
    src = db.get(AssetImage, params["asset_id"])
    if not src:
        raise RuntimeError("源图不存在")
    strength = float(params.get("strength") or DEFAULT_POLISH_STRENGTH)
    role = params.get("role", "portrait")

    # 微调统一走 SDXL 低档模型（潜空间一致、显存最省），按风格族选底模。
    # refine_img2img.json 是 SDXL img2img 模板，必须锁死 sdxl 族：
    # 实测 flux2_klein 源图的 polish 把 flux2 权重塞进 CheckpointLoaderSimple → 400
    preset = params.get("style_preset") or ""
    if not preset:
        project = db.get(Project, src.project_id)
        preset = project.style_preset if project else ""
    model_key, model = await pick_model("portrait", "low",
                                        style_family=style_family(preset),
                                        allowed_families={"sdxl"})
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]

    comfy = ComfyUIAdapter()
    wf = comfy.load_template("refine_img2img.json")
    update_progress(db, task, 0.1, "上传初图到 ComfyUI")
    img_name = await comfy.upload_image(src.file_path)
    base_prompt = src.prompt.split(", character reference sheet")[0]
    try:
        from PIL import Image
        with Image.open(src.file_path) as im:
            sw, sh = im.size
    except Exception:
        sw, sh = 832, 1216
    overrides = {
        "CheckpointLoaderSimple.ckpt_name": model["weight"],
        "LoadImage.image": img_name,
        "ImageScale.width": sw,          # 微调保持原图尺寸，不裁不加边
        "ImageScale.height": sh,
        "ImageScale.crop": "disabled",
        "positive_text": f"{base_prompt}, subtle natural texture, film-like grain, "
                         f"unretouched detail, keep composition and identity unchanged, "
                         f"preserve every handwritten annotation and lettering exactly as is",
        "negative_text": NEGATIVE,
        "KSampler.denoise": strength,
        "KSampler.seed": random.randint(0, 2**31 - 1),
    }
    wf = comfy.apply_overrides(wf, overrides)
    update_progress(db, task, 0.3, f"img2img 微调（denoise {strength}）")
    save_root = ASSETS_ROOT / str(src.project_id) / "assets"
    files = await comfy.run(wf,
                            filename_prefix=f"drama_studio/p{src.project_id}_refine{src.id}",
                            save_root=save_root, timeout=600)
    await comfy.free_memory()

    saved = []
    # 衍生图必须继承源图的实体归属（同 upscale：否则历史版本归不到资产下）
    _src_meta = json.loads(src.meta_json or "{}")
    _ety = _src_meta.get("entity_type") or ("character" if src.character_id else None)
    _eid = _src_meta.get("entity_id") or src.character_id
    # 【2026-11-29】版式标记也要继承：场景设计图 refine 之后 meta 只剩 refined_from，
    # 被下游当成"普通单张成图"喂进分镜首帧的 IPAdapter 场景槽 → 首帧画成设定板。
    _design_flags = {k: _src_meta[k] for k in ("design_sheet", "design_kind", "iso_layout")
                     if k in _src_meta}
    for f in files:
        img = AssetImage(project_id=src.project_id, kind=src.kind,
                         character_id=src.character_id, file_path=str(f),
                         prompt=src.prompt,
                         meta_json=json.dumps({"polish_strength": strength,
                                               "refined_from": src.id,
                                               "model_key": model_key,
                                               **_design_flags,
                                               **({"entity_type": _ety, "entity_id": _eid} if _ety else {})},
                                              ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        saved.append({"asset_id": img.id, "file_path": img.file_path, "kind": img.kind})
    return {"assets": saved, "strength": strength}


async def generate_portrait(db, task, params: dict) -> dict:
    """兼容 M1 接口：角色定妆照。"""
    params = dict(params)
    params["role"] = "portrait"
    params.setdefault("entity_type", "character")
    params["entity_id"] = params.get("character_id") or params.get("entity_id")
    return await generate_asset(db, task, params)


def _scene_iso_image(db, project_id: int, scene_id: int) -> str | None:
    """找场景名下最新的 iso 45° 布局图（meta.iso_layout 或提示词含 isometric）。"""
    from sqlalchemy import select as _select
    from ..db import AssetImage as _AI
    rows = db.scalars(_select(_AI).where(
        _AI.project_id == project_id,
        _AI.kind == "scene").order_by(_AI.id.desc())).all()
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        if meta.get("entity_id") != scene_id:
            continue
        if not Path(r.file_path).exists():
            continue
        if bool(meta.get("iso_layout")) or "isometric" in (r.prompt or "").lower():
            return r.file_path
    return None


def _latest_scene_main(db, pid: int, sid: int) -> str | None:
    """找场景设计板产出的「主视角纯净图」（无框线无文字，最适合当环境参考/锚图）。"""
    from sqlalchemy import select
    rows = db.scalars(select(AssetImage).where(AssetImage.project_id == pid,
                                              AssetImage.kind == "scene")
                      .order_by(AssetImage.id.desc())).all()
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        if meta.get("entity_id") != sid:
            continue
        if not meta.get("plain_view"):
            continue
        if Path(r.file_path).exists():
            return r.file_path
    return None


async def auto_scene_anchors(db, task, params: dict) -> dict:
    """一键补齐场景锚图（缩略图法落地）。

    对项目每个场景：已有锚图→跳过；已有 iso 布局图→直接设锚；
    两者皆无→生成 45° 等距剖面布局全景图（iso diorama，完整空间结构）
    并设为 Scene.anchor_path。生成复用 generate_asset 渲染链路（kind=scene 入库）。
    """
    from sqlalchemy import select
    from ..db import Scene
    from ..scheduler.queue import update_progress
    from ..style_presets import assemble_scene_prompt

    pid = params["project_id"]
    project = db.get(Project, pid)
    preset = (project.style_preset if project else "") or "anime_2d"
    lifelike = bool(project.lifelike) if project else True
    scenes = db.scalars(select(Scene).where(Scene.project_id == pid)).all()
    anchored, skipped = [], []
    total = len(scenes)
    for i, sc in enumerate(scenes):
        update_progress(db, task, 0.05 + 0.9 * i / max(total, 1),
                        f"场景 {i + 1}/{total}：{sc.name}")
        if sc.anchor_path and Path(sc.anchor_path).exists():
            skipped.append(sc.name)
            continue
        # 【2026-12-12】已有设计板主视角纯净图时优先用它：iso 剖面图是"看结构"的，
        # 当分镜环境参考会把镜头画成微缩模型（用户截图里的"单图"就是这个 iso 图占位）。
        main_img = _latest_scene_main(db, pid, sc.id)
        if main_img:
            sc.anchor_path = main_img
            db.commit()
            anchored.append(sc.name)
            continue
        iso = _scene_iso_image(db, pid, sc.id)
        if not iso:
            # 生成 45° iso 布局全景图（与资产页 iso_layout 出图同一提示词结构）
            slots = json.loads(sc.prompt_json or "{}")
            base = (assemble_scene_prompt(slots, preset, lifelike,
                                          fallback_subject=sc.name, design_sheet=False)
                    if slots else (sc.base_prompt or sc.name))
            iso_prompt = (
                "isometric cutaway diorama, 45-degree elevated dollhouse view of the complete space, "
                "entire layout visible in one frame, walls, furniture and prop placement clearly arranged, "
                f"miniature 3D model style, soft studio lighting, plain dark background. Scene: {base}")
            await generate_asset(db, task, {
                "project_id": pid, "role": "scene", "entity_type": "scene",
                "entity_id": sc.id, "base_prompt": iso_prompt,
                "design_sheet": False, "iso_layout": True,
                "style_preset": preset})
            iso = _scene_iso_image(db, pid, sc.id)
        if iso:
            sc.anchor_path = iso
            db.commit()
            anchored.append(sc.name)
        else:
            skipped.append(sc.name)
    update_progress(db, task, 1.0,
                    f"场景锚图完成：{len(anchored)} 个设锚，{len(skipped)} 个已有/跳过")
    return {"anchored": anchored, "skipped": skipped}


async def run_asset_extras(db, task, params: dict) -> dict:
    """【#424】资产批量生成之后的「顺带补齐」：衣橱 8 套 + 锚点库三类各 8 项。

    为什么做成一条独立任务而不是在 confirm-candidates 里直接跑：衣橱/锚点库都要读
    角色刚出好的正面全身立绘 + 脸锁，而确认候选那一刻它们还在 ComfyUI 队列里排着。
    任务按入队顺序抢 GPU 串行锁，所以把这条排在资产任务之后就等于"资产出完再补"。

    params: project_id / character_ids(list[int]) / wardrobe(bool) / libs(list[str])
    返回逐角色明细（补了几套 / 几项 / 为什么跳过），前端原样显示。
    """
    from ..db import AssetImage  # noqa: F401  (保持与同文件其它入口一致的导入习惯)
    from ..scheduler.queue import update_progress
    from .shot_service import _latest_front_board

    pid = int(params["project_id"])
    cids = [int(x) for x in (params.get("character_ids") or [])]
    do_wardrobe = bool(params.get("wardrobe", True))
    # 【#424 修】`or` 会把显式传的空列表当成"没传"→ 只勾衣橱不勾锚点库时反而三类全补。
    # 必须用"键是否存在"判断：传了 [] 就是一项都不补。
    _libs = params.get("libs", None)
    if _libs is None:
        _libs = ["action", "expression", "accessory"]
    libs = [str(x) for x in _libs if str(x) in ("action", "expression", "accessory")]
    report = {"wardrobe": {}, "library": {}, "skipped": []}
    n = max(1, len(cids))
    for idx, cid in enumerate(cids):
        try:
            db.refresh(task)
            if str(getattr(task, "status", "") or "") in ("cancelled", "failed"):
                return {**report, "cancelled": True}
        except Exception:
            pass
        ch = db.get(Character, cid)
        if ch is None:
            report["skipped"].append(f"角色 {cid} 不存在")
            continue
        face = getattr(ch, "face_lock_path", "") or ""
        front = _latest_front_board(db, cid) or ""
        if not front or not Path(front).exists():
            report["skipped"].append(f"{ch.name}：还没有正面全身立绘（资产图没出成，先修资产再补）")
            continue
        update_progress(db, task, (idx + 0.05) / n, f"顺带补齐 {idx + 1}/{n}：{ch.name}")

        if do_wardrobe:
            have = {x.get("key") for x in wardrobe_of(db, cid)}
            allk = [k for k, _, _ in WARDROBE_ANCIENT]
            todo = [k for k in allk if k not in have]
            if not todo:
                report["wardrobe"][ch.name] = "已齐，跳过"
            else:
                try:
                    r = await generate_character_wardrobe(
                        db, task, {"project_id": pid, "character_id": cid,
                                   "keys": todo, "redo": False})
                    # 【#424 修】衣橱返回的键叫 outfits、锚点库叫 items，都不是 saved；
                    # 写死 saved 会让报告恒为「补 0/8 套」，和图已经落盘的事实相反。
                    _n = len(r.get("outfits") or r.get("saved") or [])
                    report["wardrobe"][ch.name] = f"补 {_n}/{len(todo)} 套"
                except Exception as e:
                    report["wardrobe"][ch.name] = f"失败：{type(e).__name__}: {e}"

        for lib in libs:
            have = {x.get("key") for x in library_of(db, cid, lib)}
            tbl = _LIB_TABLES.get(lib) or ([], [])
            # 古今两张表的 key 相同、只有英文词不同；两张合起来取 key，避免漏补
            _seen_k: list[str] = []
            for _kk, _, _ in list(tbl[0]) + list(tbl[1]):
                if _kk not in _seen_k:
                    _seen_k.append(_kk)
            todo = [k for k in _seen_k if k not in have]
            key = f"{ch.name}·{lib}"
            if not todo:
                report["library"][key] = "已齐，跳过"
                continue
            try:
                r = await generate_character_library(
                    db, task, {"project_id": pid, "character_id": cid,
                               "lib": lib, "keys": todo, "redo": False})
                _n = len(r.get("items") or r.get("saved") or [])
                report["library"][key] = f"补 {_n}/{len(todo)} 项"
            except Exception as e:
                report["library"][key] = f"失败：{type(e).__name__}: {e}"
    update_progress(db, task, 1.0,
                    f"顺带补齐完成：衣橱 {len(report['wardrobe'])} 人 / 锚点库 {len(report['library'])} 组")
    return report
