"""#370/#371 H3 视频链路收尾补丁：Sol-H3-VAE 解码器 + latent 域 3D 放大。

为什么单独放一个模块：这两件事都是"工作流已经装配完、提交前"的最后一道改写，
而且要在**所有** H3 模板上一致生效（i2v / turbo / turbo8 / funcontrol / r2v 五套），
写进 shot_service 的四个分支里会重复四遍、以后加模板还会漏。

口径来源
--------
* Sol-H3-VAE：H3 原解码器（36 层）蒸馏出的 24 层非因果解码器，**同一个 latent 进、
  同一帧出**，只是解码快。ComfyUI 0.45 原生识别（comfy/sd.py 按
  `decoder.blocks.0.scale1` 判 noncausal 并做 key 重映射），文件名不改任何行为。
* latent 放大：`MiniMaxH3LatentUpscaleWithModel`（core，PR 17412）+ 
  `minimax_h3_latent_upscaler_3d_v1_bf16`，在解码**之前**放大视频 latent。
  与"出片后逐帧 Real-ESRGAN"的区别：逐帧超分每帧单独猜细节 → 帧间闪烁；
  latent 域放大一个 clip 一起算 → 时序一致。

两条都**只动视频这条路**：音频 VAE、条件编码路径、pi-H3 的 DWD Decode 一律不碰。
"""

from __future__ import annotations

import logging
from pathlib import Path

from .. import settings as app_settings

logger = logging.getLogger(__name__)

SOL_VAE_INT8 = "minimax_h3_sol_vae_int8_convrot.safetensors"
SOL_VAE_FP16 = "minimax_h3_sol_vae_fp16.safetensors"
LATENT_UPSCALER = "minimax_h3_latent_upscaler_3d_v1_bf16.safetensors"


def _models_root() -> Path | None:
    """推出 ComfyUI 的 models 根目录。

    配置里只记了 lora 目录（`lora.dir`，例如 …\\models\\loras），
    vae / latent_upscale_models 都在它的同级，取父目录即可。
    """
    raw = (app_settings.get("lora", "dir") or "").strip()
    if not raw:
        return None
    p = Path(raw)
    return p.parent if p.name.lower() == "loras" else p


def _exists(folder: str, name: str) -> bool:
    root = _models_root()
    if root is None:
        return False
    return (root / folder / name).is_file()


def pick_video_vae() -> str:
    """要换成哪只视频 VAE；返回空串 = 保持模板自带。"""
    want = (app_settings.get("models", "h3_vae") or "auto").strip()
    if want.lower() in ("", "off", "0", "false", "no"):
        return ""
    if want.lower() != "auto":
        return want
    for name in (SOL_VAE_INT8, SOL_VAE_FP16):
        if _exists("vae", name):
            return name
    return ""


def upscale_factor() -> float:
    try:
        f = float(app_settings.get("models", "h3_upscale") or 0)
    except Exception:
        return 0.0
    # 1.0 = 没放大（等于不插节点）；上限 2.0，再大 8G 卡必爆、16G 也只到 2K 有用
    return f if 1.01 <= f <= 2.0 else 0.0


def _nodes(wf: dict) -> dict[str, dict]:
    return {k: v for k, v in wf.items()
            if isinstance(v, dict) and v.get("class_type")}


def _next_id(wf: dict) -> int:
    ids = [int(k) for k in wf if str(k).isdigit()]
    return (max(ids) if ids else 0) + 1


def apply(wf: dict, w: int, h: int) -> tuple[dict, dict]:
    """就地改写工作流，返回 (wf, 摘要)。摘要进日志/侧车，便于回溯用了哪套解码。"""
    info: dict = {}
    nodes = _nodes(wf)

    # 解码节点：只有 VAEDecode 才知道"哪只 VAE 是视频解码器"。
    # pi-H3 档用 DWD Decode（latent 直出图），压根没有 VAEDecode → 这里什么都不做。
    decs = [k for k, v in nodes.items() if v.get("class_type") == "VAEDecode"]
    if not decs:
        return wf, info

    vae_name = pick_video_vae()
    if vae_name:
        for dec_id in decs:
            ref = (nodes[dec_id].get("inputs") or {}).get("vae")
            if not (isinstance(ref, list) and ref and str(ref[0]) in nodes):
                continue
            vae_id = str(ref[0])
            node = nodes[vae_id]
            if node.get("class_type") != "VAELoader":
                continue      # 解码器不是从 VAELoader 直接来的（自定义链），不冒险改
            old = (node.get("inputs") or {}).get("vae_name")
            if old and old != vae_name:
                node.setdefault("inputs", {})["vae_name"] = vae_name
                info["vae_from"] = old
                info["vae_to"] = vae_name
                logger.info("[#370] H3 视频解码器 %s → %s", old, vae_name)

    scale = upscale_factor()
    if not scale:
        return wf, info

    nid = _next_id(wf)
    loader_id, up_id = str(nid), str(nid + 1)
    tw = max(32, int(round(w * scale / 32.0)) * 32)
    th = max(32, int(round(h * scale / 32.0)) * 32)
    wf[loader_id] = {"class_type": "LatentUpscaleModelLoader",
                     "_meta": {"title": "H3 latent 放大模型"},
                     "inputs": {"model_name": LATENT_UPSCALER}}
    wf[up_id] = {"class_type": "MiniMaxH3LatentUpscaleWithModel",
                 "_meta": {"title": "H3 latent 放大"},
                 "inputs": {"model": [loader_id, 0], "samples": None,
                            "width": tw, "height": th}}
    for dec_id in decs:
        ref = (nodes[dec_id].get("inputs") or {}).get("samples")
        if not (isinstance(ref, list) and ref):
            continue
        wf[up_id]["inputs"]["samples"] = [str(ref[0]), int(ref[1] or 0)]
        wf[dec_id].setdefault("inputs", {})["samples"] = [up_id, 0]
        break     # 只放大第一条视频解码链；多解码器模板不存在，出现也不重复放大
    info["upscale"] = f"{w}x{h}→{tw}x{th} (x{scale:g})"
    logger.info("[#371] H3 latent 放大 %sx%s → %sx%s（x%g）", w, h, tw, th, scale)
    return wf, info