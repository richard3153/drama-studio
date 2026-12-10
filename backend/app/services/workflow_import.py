"""ComfyUI 工作流的解析与体检（#191，借鉴 Tela-H3-Studio 的 `_parse_comfy_workflow_json`）。

这个模块**不负责跑工作流**——真跑的是内置模板，参数由业务层按镜头注入。
它的用途是「看懂用户手里的工作流」：

  1. 他从 ComfyUI 导出一份 workflow，想知道它用了哪些模型、多少步、什么画幅；
  2. 他怀疑"模板要的模型我这没有"，想先确认再点生成（否则提交时 400）。

为什么不直接拿解析结果去生成：Drama Studio 的模板是结构化注入（提示词/首尾帧/
分辨率都要按镜头算），拆解到一半换模板会把整条链路的不变量打破。体检是安全边界。

模型存在性靠 ComfyUI 的 `/object_info/<class>` 拿可选枚举——这是 ComfyUI 自己
维护的目录，比扫磁盘准（它认 extra_model_paths、子目录、GGUF 之类）。
"""
from __future__ import annotations

import time

import httpx

# 节点类型 → 需要校验的模型字段
LOADER_FIELDS: dict[str, tuple[str, ...]] = {
    "CheckpointLoaderSimple": ("ckpt_name",),
    "CheckpointLoader": ("ckpt_name",),
    "UNETLoader": ("unet_name",),
    "UnetLoaderGGUF": ("unet_name",),
    "VAELoader": ("vae_name",),
    "CLIPLoader": ("clip_name",),
    "CLIPLoaderGGUF": ("clip_name",),
    "DualCLIPLoader": ("clip_name1", "clip_name2"),
    "LoraLoader": ("lora_name",),
    "LoraLoaderModelOnly": ("lora_name",),
    "ControlNetLoader": ("control_net_name",),
    "UpscaleModelLoader": ("model_name",),
    "StyleModelLoader": ("style_model_name",),
}

# 字段 → 装机目录（给用户看的落地指引）
FIELD_DIR: dict[str, str] = {
    "ckpt_name": "models/checkpoints",
    "unet_name": "models/diffusion_models（或 models/unet）",
    "vae_name": "models/vae",
    "clip_name": "models/text_encoders（或 models/clip）",
    "clip_name1": "models/text_encoders",
    "clip_name2": "models/text_encoders",
    "lora_name": "models/loras",
    "control_net_name": "models/controlnet",
    "model_name": "models/upscale_models",
    "style_model_name": "models/style_models",
}

SAMPLER_CLASSES = {"KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced"}
LATENT_CLASSES = {"EmptyLatentImage", "EmptyFlux2LatentImage", "EmptySD3LatentImage",
                  "EmptyHunyuanLatentVideo", "EmptyMiniMaxH3LatentVideo"}
VIDEO_COMBINE = {"VHS_VideoCombine", "SaveVideo", "SaveWEBM", "SaveAnimatedWEBP"}
IMAGE_SAVE = {"SaveImage", "SaveImageWebsocket"}

# object_info 缓存：{class_type: (ts, {field: [候选...]})}
_INFO_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL = 300.0


async def _object_info_choices(base_url: str, class_type: str) -> dict:
    """取某节点类型的"可选值"表（只取字符串枚举型输入）。失败返回空表。"""
    now = time.time()
    hit = _INFO_CACHE.get(class_type)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1]
    out: dict = {}
    try:
        async with httpx.AsyncClient(timeout=6) as c:
            r = await c.get(f"{base_url.rstrip('/')}/object_info/{class_type}")
            if r.status_code == 200:
                data = (r.json() or {}).get(class_type) or {}
                req = ((data.get("input") or {}).get("required") or {})
                for field, spec in req.items():
                    # spec 形如 [["a.safetensors", "b.safetensors"], {...}]
                    if isinstance(spec, list) and spec and isinstance(spec[0], list):
                        out[field] = [str(x) for x in spec[0]]
    except Exception:
        out = {}
    _INFO_CACHE[class_type] = (now, out)
    return out


def _iter_nodes(wf: dict):
    """兼容两种格式：API 格式（id → 节点）与 UI 格式（nodes 数组）。"""
    if not isinstance(wf, dict):
        return
    if isinstance(wf.get("nodes"), list):
        for n in wf["nodes"]:
            nid = str(n.get("id", ""))
            yield nid, {
                "class_type": n.get("type") or "",
                "inputs": n.get("widgets_values") and {} or {},
                "_ui": n,
            }
        return
    for nid, node in wf.items():
        if isinstance(node, dict) and "class_type" in node:
            yield str(nid), node


def parse_workflow(wf: dict) -> dict:
    """纯解析（不联网）：模型引用、采样参数、画幅、输出前缀、节点清单。"""
    models: list[dict] = []
    sampler: dict = {}
    size: dict = {}
    output: list[dict] = []
    classes: dict[str, int] = {}
    warnings: list[str] = []

    if isinstance(wf, dict) and isinstance(wf.get("nodes"), list):
        warnings.append("这是 UI 格式工作流（含 nodes/links）。参数能读，但无法逐字段解析；"
                        "建议在 ComfyUI 用「导出(API)」重新导出 API 格式。")

    for nid, node in _iter_nodes(wf):
        cls = node.get("class_type") or ""
        inputs = node.get("inputs") or {}
        if not cls:
            continue
        classes[cls] = classes.get(cls, 0) + 1

        for field in LOADER_FIELDS.get(cls, ()):
            v = inputs.get(field)
            if isinstance(v, str) and v.strip():
                models.append({"node": nid, "class_type": cls, "field": field,
                               "value": v.strip(), "dir": FIELD_DIR.get(field, "")})
        if cls in SAMPLER_CLASSES and not sampler:
            sampler = {k: inputs.get(k) for k in
                       ("steps", "cfg", "sampler_name", "scheduler", "denoise", "seed", "noise_seed")
                       if inputs.get(k) is not None}
        if cls in LATENT_CLASSES and not size:
            size = {k: inputs.get(k) for k in ("width", "height", "batch_size", "length")
                    if inputs.get(k) is not None}
        if cls in IMAGE_SAVE or cls in VIDEO_COMBINE:
            output.append({"node": nid, "class_type": cls,
                           "filename_prefix": inputs.get("filename_prefix") or inputs.get("filename") or "",
                           "frame_rate": inputs.get("frame_rate")})

    return {
        "format": "ui" if (isinstance(wf, dict) and isinstance(wf.get("nodes"), list)) else "api",
        "node_count": sum(classes.values()),
        "classes": dict(sorted(classes.items(), key=lambda kv: -kv[1])),
        "models": models,
        "sampler": sampler,
        "size": size,
        "output": output,
        "warnings": warnings,
    }


async def inspect_workflow(wf: dict, base_url: str) -> dict:
    """解析 + 联网核对模型是否在本机 ComfyUI 里。"""
    info = parse_workflow(wf)
    checked: list[dict] = []
    missing = 0
    cache: dict[str, dict] = {}
    for m in info["models"]:
        cls, field, val = m["class_type"], m["field"], m["value"]
        if cls not in cache:
            cache[cls] = await _object_info_choices(base_url, cls)
        choices = cache[cls].get(field)
        row = dict(m)
        if choices is None:
            # 拿不到枚举（节点未安装 / 字段不是枚举）：不下结论，交给前端标"未知"
            row["known"] = False
            row["exists"] = None
        else:
            row["known"] = True
            # 允许子目录写法差异：模板可能写 "sub/x.safetensors"，枚举里只有 "x.safetensors"
            ok = val in choices or any(c.endswith("/" + val) or val.endswith("/" + c) for c in choices)
            row["exists"] = bool(ok)
            if not ok:
                missing += 1
                row["suggest"] = [c for c in choices
                                  if val.split("/")[-1].split(".")[0][:8].lower()
                                  in c.lower()][:3]
        checked.append(row)
    info["models"] = checked
    info["missing_count"] = missing
    info["comfyui_ok"] = bool(cache) or not info["models"]
    return info