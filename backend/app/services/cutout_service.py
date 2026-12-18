"""抠图：把一张图的主体抠成透明底 PNG（本地 BiRefNet，零云端、零 token）。

【#311 来源】研究雷达项 `imgly/background-removal-js`（浏览器端 ONNX 抠图，★7.4k）。
评估后**不引入它**，改用本机已有的同一模型族：

  · imgly 是 **AGPL-3.0**，且默认从 CDN 拉 ONNX 权重（`publicPath` 可改，但要自己
    托管 40–170MB 模型 + 前端 onnxruntime-web 打包），与"全本地离线、不接云"冲突；
  · 本机 ComfyUI 已装 `ComfyUI-BiRefNet-Hugo`（models/BiRefNet 里 General 与 Portrait
    各 844MB），节点是 `BiRefNetRMBG`，比 imgly 的 isnet 更新、边缘更准；
  · 走 ComfyUI 还有一个好处：8G 卡在跑生成任务时不会另开一个进程抢显存，
    任务队列天然串行。

产出与"改字"一致：落成一张**新的资产版本**（同 kind、meta 标 `op=cutout`），
不覆盖原图，卡片版本历史里能一键回退。
"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
from sqlalchemy.orm import Session

from ..adapters.comfyui_adapter import ComfyUIAdapter
from ..db import AssetImage, TaskRecord
from ..config import ASSETS_ROOT

# 节点里的模型名（不是文件名）：BiRefNet-general 通用、BiRefNet-portrait 人像。
# 实测 combo 里还有 512x512 / HR / matting 等变体，本机只下了 General、Portrait 两份权重。
_MODELS = {"general": "BiRefNet-general", "portrait": "BiRefNet-portrait"}


def pick_model(kind: str | None, explicit: str | None = None) -> str:
    """auto：角色/人像走 portrait，其余走 general。"""
    if explicit in _MODELS:
        return explicit
    if (kind or "") in ("character", "base_look", "portrait"):
        return "portrait"
    return "general"


def _alpha_ratio(path: Path) -> float:
    """透明像素占比：0 说明抠图没生效（整张不透明），接近 1 说明抠掉了整张。"""
    with Image.open(path) as im:
        if im.mode not in ("RGBA", "LA"):
            return 0.0
        a = im.getchannel("A")
        hist = a.histogram()
        total = sum(hist) or 1
        return sum(hist[:16]) / total


async def run_cutout(db: Session, task: TaskRecord, params: dict) -> dict:
    """任务入口：一张图 → BiRefNet → 透明底 PNG → 落一张新资产版本。"""
    from ..scheduler.queue import update_progress

    src = Path(params.get("source_path") or "")
    if not src.is_file():
        raise RuntimeError(f"源图不存在：{src}")
    kind = params.get("kind") or "prop"
    model = pick_model(params.get("kind_tag") or kind, params.get("model"))
    pid = int(params.get("project_id") or 0)

    update_progress(db, task, 0.1, f"上传源图（{src.name}）…")
    comfy = ComfyUIAdapter()
    name = await comfy.upload_image(src, subfolder="drama_studio_cut")
    wf = comfy.load_template("cutout_birefnet.json")
    wf = comfy.apply_overrides(wf, {
        "LoadImage.image": name,
        "BiRefNetRMBG.model": _MODELS.get(model, "BiRefNet-general"),
        "BiRefNetRMBG.refine_foreground": bool(params.get("refine", True)),
        "BiRefNetRMBG.mask_blur": int(params.get("mask_blur") or 0),
        "BiRefNetRMBG.mask_offset": int(params.get("mask_offset") or 0),
    })
    update_progress(db, task, 0.35, f"BiRefNet 抠图（{model}）…")
    files = await comfy.run(
        wf,
        filename_prefix=f"drama_studio/p{pid}_cut{params.get('asset_id') or ''}",
        save_root=Path(ASSETS_ROOT) / str(pid) / "assets",
        timeout=600,
        on_stage=lambda m: print(f"[task {task.id}] {m}"),
    )
    if not files:
        raise RuntimeError("ComfyUI 没有返回产物")
    out = Path(files[0])
    ratio = _alpha_ratio(out)
    if ratio <= 0.001:
        raise RuntimeError("抠图没生效：产物没有任何透明像素（检查 BiRefNet 权重是否在位）")
    if ratio > 0.995:
        raise RuntimeError("抠图把整张都抠掉了：确认主体在画面中央、边缘完整")

    img = AssetImage(
        project_id=pid,
        character_id=params.get("character_id"),
        kind=kind,
        file_path=str(out),
        prompt="",
        meta_json=json.dumps({
            "model_key": "birefnet_rmbg",
            "workflow": "cutout_birefnet.json",
            "op": "cutout",
            "parent_asset_id": params.get("asset_id"),
            "source_path": str(src),
            "entity_type": params.get("entity_type", ""),
            "entity_id": params.get("entity_id"),
            "birefnet": model,
            "alpha_ratio": round(ratio, 4),
            "local_only": True,
        }, ensure_ascii=False),
    )
    db.add(img)
    db.commit()
    db.refresh(img)
    update_progress(db, task, 1.0,
                    f"抠图完成（透明像素 {ratio * 100:.1f}%，{model}）")
    return {"assets": [{"asset_id": img.id, "file_path": img.file_path, "kind": kind}],
            "alpha_ratio": round(ratio, 4), "birefnet": model,
            "local_only": True}