"""抠图：把一张图的主体抠成透明底 PNG（本地 BiRefNet，零云端、零 token）。

【#311 来源】研究雷达项 `imgly/background-removal-js`（浏览器端 ONNX 抠图，★7.4k）。
评估后**不引入它**，改用本机已有的同一模型族：

  · imgly 是 **AGPL-3.0**，且默认从 CDN 拉 ONNX 权重（`publicPath` 可改，但要自己
    托管 40–170MB 模型 + 前端 onnxruntime-web 打包），与"全本地离线、不接云"冲突；
  · 本机 ComfyUI 已装 `ComfyUI-BiRefNet-Hugo`（models/BiRefNet 里 General 与 Portrait
    各 844MB），节点是 `BiRefNetRMBG`，比 imgly 的 isnet 更新、边缘更准；
  · 走 ComfyUI 还有一个好处：8G 卡在跑生成任务时不会另开一个进程抢显存，
    任务队列天然串行。

【#193 双通道】上面那条 GPU 通道有个硬伤：**必须等卡空**。8G 卡在跑 i2v 批出时，
抠一张图要排在几十分钟队伍后面，而这活本身只是单帧前向。于是并了一条纯 CPU 通道
（`cutout_cpu.py`，RMBG-1.4 ONNX + onnxruntime，约 1 s/张，不碰显存）：

  · `engine=auto`（默认）：**显卡空闲就上 BiRefNet（边缘更细）**，显卡在忙才走 CPU 通道
    （不等队列）——#319 定档，两种都是本地算，只是挑哪个；
  · `engine=cpu` / `engine=comfy`：强制指定，便于 A/B。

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
from . import cutout_cpu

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


def _pick_engine(params: dict, task_id: int | None = None) -> tuple[str, str]:
    """auto → **显卡空闲优先 BiRefNet（边缘更细）**，显卡在忙才走 CPU 通道。

    #319 用户定档：以前 auto 是"有 CPU 权重就走 CPU"，等于让最好质量的档永远不上场；
    现在按显卡忙闲二选一，两种通道都还是本地算，只是挑哪个。
    返回 (engine, 原因)，原因写进任务进度里，省得以后排查"这次为什么走 CPU"。
    """
    want = (params.get("engine") or "auto").lower()
    if want in ("cpu", "comfy"):
        return want, "指定"
    ok, why = cutout_cpu.available()
    if not ok:                              # 没有 CPU 权重：只剩 GPU 一条路
        return "comfy", f"auto：{why}"
    from ..scheduler.queue import gpu_busy_for
    if gpu_busy_for(task_id):
        return "cpu", "auto：显卡在忙，走 CPU 通道（不排队）"
    return "comfy", "auto：显卡空闲，优先 BiRefNet（边缘更细）"


async def run_cutout(db: Session, task: TaskRecord, params: dict) -> dict:
    """任务入口：一张图 → 抠图 → 透明底 PNG → 落一张新资产版本。"""
    from ..scheduler.queue import update_progress

    src = Path(params.get("source_path") or "")
    if not src.is_file():
        raise RuntimeError(f"源图不存在：{src}")
    kind = params.get("kind") or "prop"
    pid = int(params.get("project_id") or 0)
    engine, why = _pick_engine(params, task.id)
    cpu_error = ""      # CPU 通道翻车原因（auto 退回 BiRefNet 时留档，便于以后排查）

    if engine == "cpu":
        update_progress(db, task, 0.2, f"CPU 抠图（RMBG-1.4 ONNX，{why}）…")
        # 文件名要唯一：带上 task.id，否则同一张源图抠两次会**写到同一个文件**，
        # 两条资产记录指向同一路径，版本历史（回退）就失真了（2113/2114 就是这样撞的）。
        out = Path(ASSETS_ROOT) / str(pid) / "assets" / (
            f"p{pid}_cut{params.get('asset_id') or ''}_{src.stem[-8:]}_t{task.id}.png")
        try:
            res = cutout_cpu.cut(
                src, out,
                refine=bool(params.get("refine", True)),
                blur=max(0.0, min(8.0, float(params.get("mask_blur") or 0.6))) or 0.0,
                offset=int(params.get("mask_offset") or 0))
        except Exception as e:
            if (params.get("engine") or "auto").lower() == "cpu":
                raise
            # auto 下 CPU 翻车不至于让整单失败：退回 GPU 那条
            cpu_error = f"{type(e).__name__}: {e}"
            update_progress(db, task, 0.25, f"CPU 抠图失败（{e}），退回 BiRefNet…")
            engine = "comfy"
        else:
            ratio = float(res["alpha_ratio"])
            if ratio <= 0.001:
                raise RuntimeError("抠图没生效：产物没有任何透明像素")
            if ratio > 0.995:
                raise RuntimeError("抠图把整张都抠掉了：确认主体在画面中央、边缘完整")
            img = AssetImage(
                project_id=pid,
                character_id=params.get("character_id"),
                kind=kind,
                file_path=res["file"],
                prompt="",
                meta_json=json.dumps({
                    "model_key": "rmbg14_onnx",
                    "workflow": "",
                    "op": "cutout",
                    "engine": "cpu",
                    "parent_asset_id": params.get("asset_id"),
                    "source_path": str(src),
                    "entity_type": params.get("entity_type", ""),
                    "entity_id": params.get("entity_id"),
                    "alpha_ratio": ratio,
                    "foreground_ratio": res["foreground_ratio"],
                    "edge_ratio": res["edge_ratio"],
                    "local_only": True,
                }, ensure_ascii=False),
            )
            db.add(img)
            db.commit()
            db.refresh(img)
            update_progress(db, task, 1.0,
                            f"抠图完成（CPU，透明 {(1 - res['foreground_ratio']) * 100:.1f}%，"
                            f"半透明边 {res['edge_ratio'] * 100:.1f}%）")
            return {"assets": [{"asset_id": img.id, "file_path": img.file_path, "kind": kind}],
                    "alpha_ratio": ratio, "engine": "cpu", "model": "rmbg14_onnx",
                    "local_only": True}

    model = pick_model(params.get("kind_tag") or kind, params.get("model"))

    # CPU 通道走轻量队列（不占 GPU 锁）时，这里的 BiRefNet 兜底就得自己抢一下 GPU 锁，
    # 否则会跟正在跑的 i2v 抢显存（8G 卡直接 OOM）。
    from ..scheduler import queue as task_queue

    async with task_queue.gpu_guard(task.id):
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
            # auto 从 CPU 退回 GPU 的原因：不记下来就只能靠猜"这次为什么没用 CPU"
            "cpu_error": cpu_error,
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
            "cpu_error": cpu_error, "engine": "comfy", "local_only": True}