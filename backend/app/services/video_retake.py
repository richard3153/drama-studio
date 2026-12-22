"""#354 区间重拍（H3Retake）：只重做 start..end 那几秒，整条片原位回写。

为什么要它：
  现在改一个缺陷（比如「分镜 15 又多手指」）= 整镜重出 15-40 分钟，还要重跑一遍
  fx/QC，20 多分钟里 90% 的帧本来是好的。H3Retake 把源片的帧+音轨重新编码成
  H3 的 AV latent，只在你划的窗口里重新去噪，窗口外逐帧原样接回，输出仍是整条片
  （不需要我们自己拼）。

坑位（读 h3_retake.py 源码确认）：
  - start/end 会吸附到 H3 的 latent 网格（17k+5 帧、约 0.14s/槽），划 1.20s 会落到
    最近的槽位，别指望逐帧精确；
  - sampler/sigmas 必须和出原片时一致，否则窗口内外光影/质感会跳（本项目 i2v 用
    res_multistep + simple/25 步，所以默认就是这一组）；
  - start 必须 < end，超出片长会被裁；
  - 源片被重新编码成 /32 对齐的画布，非 32 倍分辨率会有一次轻微重采样。
"""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

from ..adapters.comfyui_adapter import ComfyUIAdapter, ComfyUIError
from ..config import ASSETS_ROOT
from ..db import Shot
from ..scheduler.queue import update_progress

import logging

logger = logging.getLogger(__name__)

MODES = (
    "video + audio (redo the moment)",
    "video only (keep the performance)",
    "audio only (keep the picture)",
)


def _backup(src: Path) -> Path:
    """重拍前留一份原片，命名可读、可回退（不覆盖任何历史备份）。"""
    n = 1
    while True:
        dest = src.with_name(f"{src.stem}_pre_retake{n:02d}{src.suffix}")
        if not dest.exists():
            break
        n += 1
    shutil.copy2(src, dest)
    return dest


def read_recipe(video: Path) -> dict:
    """读片旁 sidecar（出片时写的采样配方）。没有就返回空 dict，调用方用兜底值。"""
    p = video.with_suffix(".json")
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def pick_template(recipe: dict) -> str:
    """带 turbo LoRA 的片子必须用 turbo 版重拍模板：底模 4 步出的是糊的，
    而 turbo 片用 25 步底模重拍又会在窗口内外出现两种质感。"""
    return "video_h3_retake_turbo.json" if recipe.get("lora") else "video_h3_retake.json"


async def run_retake(db, task, params: dict) -> dict:
    shot_id = int(params.get("shot_id") or 0)
    shot = db.get(Shot, shot_id)
    if not shot:
        raise RuntimeError(f"镜头 {shot_id} 不存在")
    src = Path(shot.video_path or "")
    if not src.is_file():
        raise RuntimeError(f"镜 {shot.idx} 还没有视频，先出整镜再重拍")

    start = float(params.get("start", 0.0) or 0.0)
    end = float(params.get("end", 0.0) or 0.0)
    if end <= start:
        raise RuntimeError(f"区间不合法：start={start} end={end}")
    mode = str(params.get("mode") or MODES[0])
    if mode not in MODES:
        raise RuntimeError(f"未知重拍模式 {mode}")
    prompt = str(params.get("prompt") or shot.video_prompt or "").strip()
    if not prompt:
        raise RuntimeError("重拍缺少提示词（本镜 video_prompt 为空）")
    steps = int(params.get("steps") or 0)
    sampler = str(params.get("sampler") or "")
    seed = int(params.get("seed") or 0)

    recipe = read_recipe(src)
    if not steps:
        steps = int(recipe.get("steps") or 25)
    if not sampler:
        sampler = str(recipe.get("sampler") or "res_multistep")
    tpl = pick_template(recipe)
    logger.info("[#354] 镜 %s 重拍配方：%s steps=%d sampler=%s sched=%s",
                shot.idx, tpl, steps, sampler, recipe.get("scheduler") or "simple")

    comfy = ComfyUIAdapter()
    update_progress(db, task, 0.08,
                    f"上传源片 {src.name}（{src.stat().st_size / 1048576:.1f} MB）")
    name = await comfy.upload_file(src)

    wf = comfy.load_template(tpl)
    overrides = {
        "LoadVideo.file": name,
        "H3Retake.prompt": prompt,
        "H3Retake.start_seconds": start,
        "H3Retake.end_seconds": end,
        "H3Retake.mode": mode,
        "H3Retake.seed": seed,
        "KSamplerSelect.sampler_name": sampler,
        "BasicScheduler.steps": steps,
        "CreateVideo.fps": 24,
    }
    wf = comfy.apply_overrides(wf, overrides)

    def _prog(value: int, max_step: int):
        frac = min(1.0, value / max_step) if max_step else 0.0
        update_progress(db, task, 0.15 + 0.7 * frac,
                        f"H3 区间重拍 {start:.1f}s–{end:.1f}s 采样 {value}/{max_step}")

    backup = await asyncio.to_thread(_backup, src)
    logger.info("[#354] 镜 %s 区间重拍 %.2f-%.2f（%s），原片备份 %s",
                shot.idx, start, end, mode, backup.name)

    save_root = ASSETS_ROOT / str(shot.project_id) / "shots"
    try:
        out = await comfy.run(
            wf,
            filename_prefix=f"drama_studio/p{shot.project_id}_s{shot.idx}_retake",
            save_root=save_root, timeout=0, on_progress=_prog)
    except Exception as e:
        # 失败不换片：shot.video_path 一行没动，备份也只是多一份副本
        raise ComfyUIError(f"区间重拍失败（原片未改）：{e}") from e
    finally:
        try:
            await comfy.free_memory()
        except Exception:
            pass
    if not out:
        raise ComfyUIError("区间重拍没有返回文件，检查 SaveVideo 节点")

    shot.video_path = str(out[0])
    update_progress(db, task, 1.0, f"重拍完成 {Path(str(out[0])).name}")
    return {"path": str(out[0]), "backup": str(backup),
            "shot_id": shot.id, "start": start, "end": end, "mode": mode}