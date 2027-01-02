"""API 路由（M1：系统状态 / 项目 / 角色+定妆照 / 任务与 SSE）。"""
import asyncio
import json
import logging
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select, func, or_

from .adapters.comfyui_adapter import ComfyUIAdapter, latest_preview
from .adapters.ollama_adapter import OllamaAdapter
from .config import COMFYUI_URL
from .config import ASSETS_ROOT
from .db import (AssetImage, Character, CharacterAppearance, Episode, Project, Prop,
                 PromptTemplate, Scene,
                 SessionLocal, Shot, StashCandidate, TaskRecord, init_db, task_to_dict)
from .services.prompt_templates import STAGES
from .scheduler import queue as task_queue
from .scheduler.vram import comfy_free_vram_gb, registry
from .services.asset_service import (generate_asset, generate_portrait,
                                     generate_portrait_composed, refine_asset)
from .services import asset_service, pipeline_service, script_service, shot_service, voice_service, text_edit_service, cutout_service, cutout_cpu, asr_service, face_restore_service
from .services import asset_slots    # 【G4 #429r】场景结构化槽位（从镜头账本派生）
from .services import image_story
from .services import costume_card, orbit_check   # 【B1/B3】服装拆解卡 + 360° 环绕验收
from .services import edit_edl, edit_render, edit_bgm, edit_tracks, edit_fx, video_retake
from .services import edit_export, edit_scopes
from .services import craft_rules
from .services import motion_graphics
from .services import consistency_lib
from .services.script_service import MOVING_CAMERA, build_candidate_prompts
from .style_presets import (STYLE_PRESETS, assemble_character_design_prompt,
                            assemble_character_prompt,
                            is_style_hidden, style_sample_path,
                            assemble_prop_prompt, assemble_scene_prompt,
                            visible_presets)

router = APIRouter(prefix="/api")

logger = logging.getLogger("drama.api")

# 独占类批量任务：同一个 episode 同一时刻只允许一条（它们逐镜写同一批产物，并行会互相碾压）。
# 发起接口各有自己的去重，这里再给「继续/重试」补一道——旧任务被中断晾几天后点「继续」，
# 会把正在跑的新链冲掉。
_EXCLUSIVE_TASK_TYPES = ("rechain_from", "batch_frames", "batch_videos",
                         "batch_transitions", "full_pipeline", "edit_upscale_film",
                         "batch_plates")


# ---------- 系统状态 ----------

@router.get("/models")
async def models_list():
    """轻量模型档列表（分镜页「视频档」下拉用）：只返回 role 含 video 的档，排除口型专用档。"""
    from . import settings as _S
    reg = registry()
    ms = reg.get("models", {})
    default_video = ((_S.model_overrides() or {}).get("video")
                     or ((reg.get("defaults", {}) or {}).get("default_models", {}) or {}).get("video"))
    out = []
    for key, m in ms.items():
        roles = m.get("role") or []
        if isinstance(roles, str):
            roles = [roles]
        if "video" not in roles or "talk" in key:
            continue
        # 只列"真有工作流模板"的档：vid_wan_i2v_aio 这类没有映射的档，
        # 选了会回退到 wan21 模板换权重（结构不匹配，跑到 ComfyUI 才报错）。
        if key not in shot_service.VIDEO_WF_BY_MODEL:
            continue
        out.append({"key": key, "label": m.get("label") or key,
                    "family": m.get("family"), "vram_gb": m.get("vram_gb"),
                    "tier": m.get("tier"), "default": key == default_video})
    return {"models": out, "default": default_video}

# ---------- 后台配置面板 ----------

# 实为 SD1.5 却标称 sdxl 的档：注册表里没写 `ref_image: false` 时也不能进参考生图，
# 否则 SD1.5 权重配 SDXL IPAdapter（plus.sdxl.vit.h）必然报权重维度错。
_REF_IMAGE_BLOCK = {"img_anythingxl"}


def _ref_image_ok(key: str, info: dict) -> bool:
    if info.get("ref_image", True) is False:
        return False
    return key not in _REF_IMAGE_BLOCK


def _scan_loras(dir_override: str | None = None) -> list[dict]:
    """扫描 LoRA 目录（面板里给"可用 LoRA"下拉用；不依赖 ComfyUI 是否在线）。

    dir_override：保存时若同时改了 lora.dir，要按"新目录"校验选中的文件名，
    否则校验的是旧目录、存进去的是新目录，等于没校验。
    """
    from . import settings as S
    d = Path(dir_override or S.get("lora", "dir") or "")
    out: list[dict] = []
    if not d or not d.is_dir():
        return out
    for p in sorted(d.rglob("*")):
        if p.suffix.lower() not in (".safetensors", ".pt", ".ckpt", ".bin"):
            continue
        try:
            out.append({"name": p.name, "path": str(p),
                        "size_gb": round(p.stat().st_size / 1024**3, 2)})
        except OSError:
            continue
    return out


def _model_options() -> dict:
    """按用途给面板分组：生图 / 参考生图（SDXL 族）/ 生视频 / 参考生视频 / 口型 / 放大。"""
    ms = registry().get("models", {})
    groups = {"image": [], "ref_image": [], "video": [], "ref_video": [], "talk": [],
              "upscale": []}
    # 放大引擎的首项固定是"自动（ESRGAN 按风格族）"——它不是模型档，只是后处理默认
    groups["upscale"].append({"key": "auto", "label": "自动 ESRGAN 4x（快速·秒级·默认）",
                              "family": "esrgan", "vram_gb": 1, "tier": "low"})
    for key, m in ms.items():
        # 被实测判死的档（models.yaml 标 `broken: true`）不进任何下拉：
        # 2026-12-24 vid_h3_ref2va_w6a8 实跑 828.9s 出整条 8×8 块噪，选它只会白等 14 分钟。
        # 权重留在盘上不删（排查用），只是不给入口；显式点名仍会由 pick_model 报错拦住。
        if m.get("broken"):
            continue
        roles = m.get("role") or []
        if isinstance(roles, str):
            roles = [roles]
        item = {"key": key, "label": m.get("label") or key,
                "family": m.get("family"), "vram_gb": m.get("vram_gb"),
                "tier": m.get("tier"), "styles": m.get("styles") or [],
                "weight": m.get("weight")}
        if "upscale" in roles:
            groups["upscale"].append(item)
            continue          # 放大档不进「生图」下拉（选了做资产会撞模板缺失）
        if "video" in roles:
            if "talk" in key:
                groups["talk"].append(item)
            elif key in shot_service.VIDEO_WF_BY_MODEL:
                # 没模板映射的视频档不进下拉：选了必崩（模板回退后节点/权重对不上）
                groups["video"].append(item)
                # 参考生视频（带参考图 / 首尾帧 / 转场双帧）只列真能锁双帧且实测过的档：
                # #385 起 ref2va（参考图专用底模）排第一并作为默认，H3 turbo 次之，
                # Wan2.2 首尾帧 Q4 兜底（16fps、更省显存）。
                if key in shot_service.REF_VIDEO_MODELS:
                    groups["ref_video"].append(item)
        else:
            groups["image"].append(item)
            # 参考生图（首帧锁脸通道）只吃 SDXL 族：IPAdapter 模板按 family 选 plus.sdxl.vit.h
            # AnythingXL 这类"标称 sdxl 实为 SD1.5"的档在 models.yaml 里标了 ref_image: false，
            # 列进去等于给用户一个必崩选项（SD1.5 权重配 SDXL IPAdapter）。
            if m.get("family") == "sdxl" and _ref_image_ok(key, m):
                groups["ref_image"].append(item)
    # 参考生视频组的顺序跟 REF_VIDEO_MODELS 一致（models.yaml 是无序 dict，不排的话
    # 默认档 ref2va 可能被挤到列表中间，用户看不出它是默认）
    _order = {k: i for i, k in enumerate(shot_service.REF_VIDEO_MODELS)}
    groups["ref_video"].sort(key=lambda it: _order.get(it["key"], 99))
    return groups


async def _h3_side_advice() -> dict | None:
    """按 ComfyUI 实测显存给出 h3_long_side 建议值（#191，借鉴 Tela 的显存安全线）。

    为什么按"总显存"而不是"空闲显存"分档：ComfyUI 常驻时会吃着一部分显存，
    空闲值随工作流浮动（刚 free 过能到 90%，跑完一条视频可能只剩 3G），拿它分档
    会让同一个面板在两次打开之间给出不同建议。总显存是稳定事实，空闲值只做展示。

    档位依据（来自本机实测，不是拍的）：
      · 960  约 0.5MP —— 8G 卡唯一能稳定跑完的档，1344 会卡在采样 2/4；
      · 1088 约 0.65MP —— 12~16G 的折中，画质比 960 明显、换页量仍可控；
      · 1344 约 1MP   —— H3 训练分辨率，16G 以上才建议。
    """
    try:
        st = await ComfyUIAdapter().system_stats()
        dv = (st.get("devices") or [{}])[0]
        total = float(dv.get("vram_total") or 0) / 1024 ** 3
        free = float(dv.get("vram_free") or 0) / 1024 ** 3
    except Exception:
        return None
    if total <= 0:
        return None
    if total < 10:
        sug = 960
        why = "10GB 以下：1344 会让 32B 文本编码器与主模型反复换页（8G 实测卡在采样 2/4 达 70 分钟）"
    elif total < 15.5:
        sug = 1088
        why = "12~15GB：1088 是画质与换页的折中（约 0.65MP），比 960 多一档细节"
    else:
        sug = 1344
        why = "16GB 以上：可跑 H3 训练分辨率 1MP，细节最接近模型预期"
    from . import settings as S
    cur = int(S.get("models", "h3_long_side", 960) or 960)
    return {
        "vram_total_gb": round(total, 1),
        "vram_free_gb": round(free, 1),
        "current": cur,
        "suggested": sug,
        "reason": why,
        "match": cur == sug,
    }


def _comfy_vram_snapshot() -> dict | None:
    """ComfyUI 显存档位快照（#429k）。算不出来就返回 None，不能因此把设置页打挂。"""
    try:
        from . import settings as _S
        from .adapters.comfy_vram_profile import describe
        return describe(_S.get("server", "comfy_vram_profile", "auto"),
                        _S.get("server", "comfy_vram_headroom_gb", 1.5),
                        _S.get("server", "comfyui_dir", ""))
    except Exception:
        return None


def _comfy_gate_status() -> dict:
    """ComfyUI 单卡闸门状态（#326）。取不到就返回空表，不能因为排查项把设置页打挂。"""
    try:
        from .adapters.comfyui_adapter import gpu_gate_status
        return gpu_gate_status()
    except Exception:
        return {}


async def _run_warmup(db, t, params):
    """【#429】预热首帧快档：把 19.5GB 主模型 + 4 步 LoRA + TE/VAE stage 好。

    实测依据：ComfyUI 冷启后第一张图 330~450 秒，全在权重换页；之后稳态 20~30 秒。
    这笔钱让人在图库里干等最没意义，所以单独给一条任务，页面空着时先付掉。
    """
    from .adapters.comfyui_adapter import ComfyUIAdapter
    from .scheduler.queue import update_progress
    from .services.face_lock import warmup
    update_progress(db, t, 0.05, "预热 4 步快档（首张会慢，之后每张 20 秒级）")
    res = await warmup(ComfyUIAdapter(),
                       on_stage=lambda s: update_progress(db, t, 0.3, s))
    update_progress(db, t, 1.0, f"预热完成：{res.get('sec', 0)} 秒"
                               f"（{res.get('steps')} 步 + {Path(str(res.get('lora', ''))).name}）")
    return res


@router.post("/comfy/warmup")
async def comfy_warmup():
    """一键预热出图快档（#429）。返回 task_id，进度在任务栏里看。"""
    with SessionLocal() as db:
        t = task_queue.create_task(db, "comfy_warmup", {"kind": "warmup"})
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "comfy_warmup",
            "hint": "预热只加载权重、不出图成品；首次约 5~7 分钟，之后 20 秒级"}


@router.get("/settings")
async def settings_get():
    from . import settings as S
    cfg = S.load()
    opts = _model_options()
    try:
        ollama_models = await OllamaAdapter().list_models()
    except Exception:
        ollama_models = []
    return {
        "config": cfg,
        "options": opts,
        "loras": _scan_loras(),
        "ollama_models": ollama_models,
        "effective": {
            "models": S.model_overrides(),
            "comfyui_url": COMFYUI_URL,
            # CPU 通道上限：配置里写的是"下次生效"，这里给运行时的真实值，方便面板对照
            "queue": {
                "light_concurrency": task_queue.light_limit(),
                "light_running": task_queue.light_running(),
                # 【#326】GPU 串行锁快照：谁在持卡、排了几条、谁在等。
                # 前端「任务队列」页用它显示"显卡被 #1958 占着，后面还有 2 条"，
                # 不用再靠任务列表里一堆 pending 猜。
                "gpu": task_queue.gpu_queue_status(),
                "comfy_gate": _comfy_gate_status(),
            },
        },
        # 显存自适应建议（借鉴 Tela 的显存安全线思路，2026-12-10）。
        # 为什么值得做：h3_long_side 原先只能改 yaml，而它的取值直接决定"能不能跑完"——
        # 8G 卡跑 1344 时 32B 文本编码器与 int8 主模型反复换页，实测一条 3 秒视频
        # 卡在采样 2/4 达 70 分钟。这里读 ComfyUI 实测显存直接给结论，省掉试错。
        "vram_advice": await _h3_side_advice(),
        # 【#429k】ComfyUI 显存档位快照：当前档、下次拉起会追加什么参数、本机支不支持。
        # 放在这里的原因：档位只写在 settings 里是看不见的——用户改了 yaml 以为生效，
        # 实际要重启 ComfyUI；而网上抄来的参数（如 --gpu-memory-utilization）本机根本没有。
        "comfy_vram": _comfy_vram_snapshot(),
        # 生效方式说明（前端直接展示，避免用户改完不知道为什么没反应）
        "effect_hint": {
            "models": "即时生效（下一次生成任务按新档位选模）",
            "lora": "即时生效（提交工作流时按开关处理）",
            "accel.video_steps": "即时生效（下次提交采样参数）",
            "accel.attention": "需重启 ComfyUI 生效（面板「重启 ComfyUI」即带 --use-sage-attention 拉起；sage 需已安装 sageattention）",
            "server.ollama_model": "即时生效（下一次剧本/拆解调用即换模型）",
            # 【#394】按角色分开选档后，面板改 llm.* 同样是即时生效
            "llm.*": "即时生效（下一次剧本/拆解/切镜/质检按新档选模；留空或 auto = 交给路由按显存+实测挑）",
            "server.comfyui_dir": "需重启 ComfyUI 生效（安装目录与 python 解释器按它重算）",
            "server.extra_model_paths": "需重启 ComfyUI 生效（启动参数 --extra-model-paths-config 按它重算）",
            "server.comfy_vram_profile": "需重启 ComfyUI 生效（显存档位是启动参数：auto / headroom / disk / nodynamic）",
            "server.comfy_vram_headroom_gb": "需重启 ComfyUI 生效（headroom 档下额外保留的空闲显存 GB 数）",
            "server.comfyui_url": "需重启后端生效（服务地址在进程启动时写入环境变量）",
            "server.ollama_url": "需重启后端生效（服务地址在进程启动时写入环境变量）",
            "queue.light_concurrency": "即时生效（下一条 CPU 任务派出时按新上限排队；已在跑的不受影响）",
        },
    }


@router.put("/settings")
def settings_put(body: dict):
    from . import settings as S
    patch = body or {}
    errs: list[str] = []

    # ① 结构校验：每个组必须是对象。正常前端只传变化键，但脚本/旧前端传
    #    "models": "abc" 时下面的 .items() 会直接 500（日志只剩一片 traceback，
    #    前端只看到 "Internal Server Error"）。
    for grp in S._ALLOWED:
        if grp in patch and patch[grp] is not None and not isinstance(patch[grp], dict):
            errs.append(f"{grp} 必须传对象（{{键: 值}}），收到 {type(patch[grp]).__name__}")
    if errs:
        raise HTTPException(400, "；".join(errs))

    srv = patch.get("server") or {}
    lora = patch.get("lora") or {}
    accel = patch.get("accel") or {}
    models = patch.get("models") or {}

    # ② 服务地址格式：传数字/乱写会被 save() str() 成 "123" 存进去，之后所有
    #    ComfyUI/Ollama 请求全挂，而且要"重启后端"才看得出来。
    for k in ("comfyui_url", "ollama_url"):
        if k in srv:
            u = srv[k]
            parsed = urlparse(u.strip()) if isinstance(u, str) else None
            if not (parsed and parsed.scheme in ("http", "https") and parsed.hostname):
                errs.append(f"server.{k} = {u!r}：必须是 http://主机:端口 形式")

    # ③ 路径存在性：存进去不存在的路径 = 面板显示正常、真跑起来找不到
    #    python / 权重 / LoRA，报错还指向别处。
    for k, what in (("comfyui_dir", "目录"), ("extra_model_paths", "文件")):
        v = srv.get(k)
        if isinstance(v, str) and v.strip() and not Path(v.strip()).exists():
            errs.append(f"server.{k} = {v}：{what}不存在")
    lora_dir_new = (lora.get("dir") or "").strip()
    if lora_dir_new and not Path(lora_dir_new).is_dir():
        errs.append(f"lora.dir = {lora_dir_new}：LoRA 目录不存在")

    # ④ 数值/枚举：传 "abc" 时 save() 是静默跳过，前端却提示"已保存"，
    #    用户以为改了、其实原值没动。
    if "video_steps" in accel:
        try:
            int(str(accel["video_steps"]).strip())
        except Exception:
            errs.append(f"accel.video_steps = {accel['video_steps']!r}：必须是整数")
    if "attention" in accel and str(accel["attention"]).strip().lower() not in ("pytorch", "sage"):
        errs.append(f"accel.attention = {accel['attention']!r}：只支持 pytorch / sage")

    # 【#319】CPU 通道并发上限：只认 1–4 的整数。save() 会把越界值夹住，但那样
    # 前端提示"已保存"、实际却是 4，等于骗人——这里直接报错说清范围。
    qv = (patch.get("queue") or {}).get("light_concurrency")
    if qv is not None:
        try:
            _n = int(str(qv).strip())
            if not (1 <= _n <= 4):
                raise ValueError
        except Exception:
            errs.append(f"queue.light_concurrency = {qv!r}：只能是 1–4 的整数"
                        "（CPU 任务同时跑几条；核少时 1 条最快）")

    # 【#429m】整机显卡锁的等待上限：0–7200 秒。0 表示"占着就直接失败、不等"。
    # 不校验的话面板能写进 -5 / 'abc'，锁的轮询判据 `now-t0 >= wait_s` 立刻成立，
    # 表现成"一提交就报显卡被占"，很难想到是这里写坏了。
    gv = (patch.get("server") or {}).get("gpu_lock_wait_s")
    if gv is not None:
        try:
            _g = float(str(gv).strip())
            if not (0 <= _g <= 7200):
                raise ValueError
        except Exception:
            errs.append(f"server.gpu_lock_wait_s = {gv!r}：只能是 0–7200 的秒数"
                        "（0 = 不等，直接失败；默认 300）")

    # ⑤ 档位校验：面板可写任意字符串，写错不该等到任务跑起来才炸。    #    参考生图必须落 SDXL 族（首帧走 scene_ipadapter、九宫格走 grid_storyboard，
    #    换成 Qwen/Flux 权重工作流里 CheckpointLoader 直接 400）。
    reg = registry().get("models", {})
    # 【#276】`models` 组里混着两类键：**档位名**（default_image / default_video …）与
    # **数值参数**（h3_long_side / ltx_long_side / video_stall_minutes / video_shift）。
    # 旧校验对全组都按档位名去 registry 里查，于是"把 h3_long_side 调到 704 提速"
    # 这种操作永远 400（"models.yaml 里没有这个档"），8G 卡只能去手改 yaml。
    # 数值键在这里只校验"是正整数（或正数）"，不查 registry。
    _NUM_MODEL_KEYS = {"h3_long_side", "ltx_long_side", "ltx_short_shot_max",
                       "video_stall_minutes", "video_shift",
                       "previz_control_strength", "previz_control_end"}
    # 【#310】`models` 组里还有两个**字符串参数**（不是档位名）：控制开关与权重文件名。
    # 不在这里放行的话，改它们会被当成"models.yaml 里没有这个档"直接 400。
    _STR_MODEL_KEYS = {"previz_control", "previz_control_patch",
                       # 【H3 落地】Sol-H3-VAE 解码器开关与官方镜头语言 embedding 开关
                       "h3_vae", "h3_embeds",
                       # 【#429s/#429t】长镜分段与接缝柔化：都是 on/off 字符串开关，
                       # 不放行的话面板改不动（PUT 400 说"models.yaml 里没有这个档"）。
                       "h3_long_segment", "seam_soften"}
    for k, v in models.items():
        if k not in S._ALLOWED["models"]:
            continue
        if k in _STR_MODEL_KEYS:
            s = str(v or "").strip()
            if k == "previz_control" and s.lower() not in ("auto", "off"):
                errs.append(f"models.{k} 只能是 auto / off")
            # 【#378】h3_embeds 除 auto / off 外还能点名母题（手动挂载，逗号分隔，最多 2 个）。
            # 只校验"认识的名字"，避免把拼错的名字静默写进提示词（写错等于没挂，还查不出来）。
            if k == "h3_embeds" and s.lower() not in ("auto", "off"):
                from .services import h3_embeds as _he
                for _part in s.replace(";", ",").replace("，", ",").split(","):
                    _n = (_part.strip().lower().replace("embedding:", "")
                          .replace("minimaxh3_", "").strip())
                    if _n and _n not in _he.NAMES:
                        errs.append(f"models.h3_embeds 里的 {_part.strip()!r} 不是官方母题"
                                    f"（可选：{', '.join(_he.NAMES)}）")
                if not errs and len([p for p in s.replace(";", ",").replace("，", ",").split(",")
                                     if p.strip()]) > 2:
                    errs.append("models.h3_embeds 最多点名 2 个母题")
            if k == "h3_vae" and s.lower() not in ("auto", "off") and not s.endswith(".safetensors"):
                errs.append("models.h3_vae 只能是 auto / off 或 .safetensors 文件名")
            if k == "previz_control_patch" and s and not s.endswith(".safetensors"):
                errs.append("models.previz_control_patch 必须是 .safetensors 文件名")
            # 【#429s/#429t】两个开关只收 on / off（写别的会在运行期被当成"非 off"静默放行）
            if k in ("h3_long_segment", "seam_soften") and s.lower() not in ("on", "off"):
                errs.append(f"models.{k} 只能是 on / off")
            continue
        # 【H3 落地】latent 放大倍数：0 = 关；开启必须是 1.01–2.0 之间（节点要求 32 对齐，
        # 由 h3_extras.upscale_factor 夹住），范围外直接报错而不是静默夹。
        if k == "h3_upscale":
            try:
                _u = float(str(v).strip())
            except Exception:
                errs.append(f"models.h3_upscale = {v!r}：必须是数字（0 = 关闭）")
                continue
            if _u != 0 and not (1.01 <= _u <= 2.0):
                errs.append(f"models.h3_upscale = {v!r}：只能填 0（关闭）或 1.01–2.0")
            continue
        if k in _NUM_MODEL_KEYS:
            try:
                _n = float(str(v).strip())
                if _n <= 0:
                    raise ValueError
            except Exception:
                errs.append(f"models.{k} = {v!r}：必须是正数")
            continue
        if not isinstance(v, str) or not v.strip():
            errs.append(f"models.{k} 必须是档位名字符串，收到 {type(v).__name__}")
            continue
        key = v.strip()
        # 放大引擎的 auto/esrgan 是"后处理模式"，不是 models.yaml 里的档
        if k == "upscale_model" and key in ("auto", "esrgan"):
            continue
        info = reg.get(key)
        if not info:
            errs.append(f"{k} = {key}：models.yaml 里没有这个档")
            continue
        roles = set(info.get("role") or [])
        fam = info.get("family")
        if k in ("ref_image_photo", "ref_image_anime"):
            if fam != "sdxl" or not (roles & {"scene", "portrait"}):
                errs.append(f"{k} = {key}：参考生图只能用 SDXL 族（首帧/九宫格模板绑死 SDXL）")
            elif info.get("ref_image", True) is False or key in _REF_IMAGE_BLOCK:
                errs.append(f"{k} = {key}：该档实为 SD1.5（models.yaml 标了 ref_image: false），首帧 IPAdapter 绑死 SDXL，选了必崩")
        elif k == "default_image":
            if not (roles & {"portrait", "scene", "prop", "image_edit"}):
                errs.append(f"{k} = {key}：不是图像档")
        elif k == "upscale_model":
            # 放大引擎只接受 auto（ESRGAN 后处理）或 role=upscale 的注册档
            if key not in ("auto", "esrgan") and "upscale" not in roles:
                errs.append(f"{k} = {key}：不是放大档（可选 auto 或 role=upscale 的档）")
        elif "video" not in roles:
            errs.append(f"{k} = {key}：不是视频档")

    # ⑥ 视频档必须有工作流模板：shot_service 里 default_video 走
    #    VIDEO_WF_BY_MODEL.get(key, wan21)，没有映射的档会"拿 wan21 模板套别的权重"，
    #    结构对不上，跑到 ComfyUI 才报节点/权重错；参考生视频更硬——模板节点名与
    #    帧率/帧数网格绑死，只接受 REF_VIDEO_MODELS 里那两档（H3 turbo / Wan2.2 首尾帧 Q4）。
    wf_map = shot_service.VIDEO_WF_BY_MODEL
    for k in ("default_video", "ref_video", "talk_video"):
        v = models.get(k)
        if isinstance(v, str) and v.strip() and k != "talk_video" and v.strip() not in wf_map:
            errs.append(f"models.{k} = {v.strip()}：没有对应工作流模板（可选："
                        + "、".join(sorted(wf_map)) + "）")
    rv = (models.get("ref_video") or "").strip()
    if rv and rv not in shot_service.REF_VIDEO_MODELS:
        errs.append(f"models.ref_video = {rv}：首尾帧/转场双帧只接受 "
                    + "、".join(shot_service.REF_VIDEO_MODELS)
                    + "（其余视频档是单帧模板，没有 end_image 约束）")
    lora_pick = (lora.get("video_step_lora") or "").strip()
    if lora_pick and lora_pick not in {x["name"] for x in _scan_loras(lora_dir_new or None)}:
        errs.append(f"lora.video_step_lora = {lora_pick}：LoRA 目录里找不到这个文件")
    if errs:
        raise HTTPException(400, "；".join(errs))

    # ② 只有"真改了的键"才算需要重启（前端保存时会把整份 config 一起回传，
    #    按 body 有没有该组来判会让每次保存都提示重启后端+重启 ComfyUI）。
    before = S.load()
    cfg = S.save(patch)
    changed_srv = {k for k in (cfg.get("server") or {})
                   if (before.get("server") or {}).get(k) != (cfg.get("server") or {}).get(k)}
    changed_acc = {k for k in (cfg.get("accel") or {})
                   if (before.get("accel") or {}).get(k) != (cfg.get("accel") or {}).get(k)}
    need = []
    # ComfyUI 启动相关（安装目录 / extra_model_paths / 注意力）→ supervisor 每次拉起现读配置，
    # 点「重启 ComfyUI」即生效；服务地址在后端进程启动时写环境变量 → 重启后端。
    if changed_srv & {"comfyui_url", "ollama_url"}:
        need.append("重启后端")
    if (changed_srv & {"comfyui_dir", "extra_model_paths"}) or ("attention" in changed_acc):
        need.append("重启 ComfyUI")
    return {"ok": True, "config": cfg, "need_restart": need,
            "changed": {"server": sorted(changed_srv), "accel": sorted(changed_acc)}}


@router.get("/settings/loras")
def settings_loras():
    from . import settings as S
    return {"dir": S.get("lora", "dir"), "loras": _scan_loras()}


# ---------- 本地 LLM 选型（#394） ----------

@router.get("/llm/models")
def llm_models():
    """本地 LLM 选型视图：每个角色现在选的是哪个模型、为什么、还有什么候选。

    【为什么要有这个接口】以前「用哪个 LLM」只有一个 `server.ollama_model`，
    面板上看不出"这台 8G 卡到底能跑哪个"、"为什么质检是 2b 而拆解是 4b"。
    现在按角色分开给：剧本（要文笔）/ 拆解（要长 JSON）/ 切镜（要快）/ 质检（要 vision），
    每个角色都带候选的实测分与显存账（`est_gb` vs `可用`），换模型前就能判断值不值。
    """
    from .services import llm_router
    return llm_router.report()


@router.post("/llm/bench")
def llm_bench(body: dict = Body(default={})):
    """跑本机实测（结构化 JSON / 创意长文 / 长上下文 prefill），写 `data/llm_bench.json`。

    同步执行（每个模型 1~3 分钟），前端请用异步/轮询，不要在页面加载时调。
    """
    import sys as _sys
    models = [m for m in (body.get("models") or []) if isinstance(m, str) and m.strip()]
    quick = bool(body.get("quick"))
    scripts = [str(Path(__file__).resolve().parent.parent / "tools" / "llm_bench.py")]
    cmd = [_sys.executable, scripts[0]] + models + (["--quick"] if quick else [])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=3600,
                           cwd=str(Path(__file__).resolve().parent.parent))
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "实测超时（>1 小时），缩小到单个模型再试")
    if p.returncode != 0:
        raise HTTPException(500, (p.stderr or p.stdout or "实测脚本失败")[-800:])
    from .services import llm_router
    llm_router.installed(force=True)
    return {"ok": True, "tail": (p.stdout or "")[-1500:], "bench": llm_router.report()["bench"]}


@router.post("/settings/restart-comfy")
async def settings_restart_comfy():
    """按当前启动参数重启 ComfyUI（改注意力后端等需要它）。

    队列非空时拒绝：正在采样时重启会把任务打断成 interrupted。
    """
    from .adapters import comfy_supervisor as sv
    try:
        q = await ComfyUIAdapter().queue_state()
        busy = bool(q.get("queue_running") or q.get("queue_pending"))
    except Exception:
        # 连不上 8188 不能当"队列空闲"：8G 冷启动 7-14 分钟全程端口不开，
        # 这时点重启会把正在加载权重的进程 taskkill 掉，启动进度清零重来。
        starting = await asyncio.to_thread(sv.proc_count) > 0 \
            or await asyncio.to_thread(sv.listen_present)
        if starting:
            raise HTTPException(409, "ComfyUI 正在启动中（进程已起、8188 还没就绪），等它就绪后再重启")
        busy = False
    if busy:
        raise HTTPException(409, "ComfyUI 队列非空（正在推理/排队），等跑完再重启")
    ok = await asyncio.to_thread(sv.restart)
    return {"ok": ok, "comfy": sv.snapshot()}


@router.get("/preview/latest")
def preview_latest():
    """生成中实时预览（#309，借鉴 tela 的 `--preview`）。

    ComfyUI 在采样途中会把潜空间近似解码成小图推送，本接口只转发"最近一帧"。
    它不是产物、不能当质检依据（模糊/颜色偏），只是让 5-10 分钟的单镜渲染"看得见在画什么"。
    404 的两种情况：ComfyUI 没带 `--preview-method` 启动（默认 none），或当前没有任务在跑。
    """
    p = latest_preview()
    if not p:
        raise HTTPException(404, "暂无生成中预览（需 ComfyUI 以 --preview-method 启动，且任务正在推理）")
    # 【实测 2026-12-19 真 bug】不能直接 FileResponse：ComfyUI 正在**持续覆写**这张
    # 预览图，FileResponse 先按 stat 到的字节数写 Content-Length，再流式读文件，
    # 读的时候文件已经长大了 → uvicorn 抛 "Response content longer than Content-Length"，
    # 前端拿到半张裂图，后端每次轮询都刷一条异常堆栈。改成一次性读进内存再返回。
    try:
        data = Path(p).read_bytes()
    except OSError:
        raise HTTPException(404, "预览帧正在写入，稍后再试")
    if not data:
        raise HTTPException(404, "暂无生成中预览")
    return Response(content=data, media_type="image/png", headers=_NO_STORE)


@router.post("/workflows/inspect")
async def workflows_inspect(body: dict):
    """解析并体检一份 ComfyUI 工作流（#191，对齐 Tela 的 workflow 导入器）。

    只做只读解析，不落库、不覆盖模板——目的是在动手改模板之前先知道
    「这份工作流引用了哪些模型、哪些本机没有、采样和画幅是多少」。
    """
    from .services.workflow_import import inspect_workflow
    wf = (body or {}).get("workflow")
    if wf is None:
        raw = (body or {}).get("json") or ""
        if isinstance(raw, str) and raw.strip():
            try:
                wf = json.loads(raw)
            except Exception as e:
                raise HTTPException(400, f"JSON 解析失败：{e}")
    if not isinstance(wf, dict) or not wf:
        raise HTTPException(400, "没收到工作流内容（传 {workflow: {...}} 或 {json: \"...\"}）")
    return await inspect_workflow(wf, COMFYUI_URL)


@router.get("/system")
async def system():
    try:
        reg = registry() or {}
    except Exception:
        # 注册表读坏也不能让这个 2 秒轮询的接口 500（更别把进程带走）
        reg = {}
    info: dict = {"models": reg.get("models", {}), "defaults": reg.get("defaults", {})}
    try:
        stats = await ComfyUIAdapter().system_stats()
        d = stats["devices"][0]
        _free_gb = d["vram_free"] / 1024**3
        info["comfyui"] = {"url": COMFYUI_URL, "up": True,
                           "vram_total_gb": round(d["vram_total"] / 1024**3, 2),
                           "vram_free_gb": round(_free_gb, 2),
                           # 【#429p】余量不足的告警文案由后端给（前端只管显示）：
                           # 阈值/口径只在 shot_service 一处，避免前端再抄一遍 0.5G。
                           "vram_tight": _free_gb < shot_service.VRAM_TIGHT_GB,
                           "vram_warn": shot_service.vram_cost_warning(_free_gb)}
    except Exception as e:
        info["comfyui"] = {"url": COMFYUI_URL, "up": False, "error": str(e)}
    try:
        info["ollama"] = {"up": True, "models": await OllamaAdapter().list_models()}
    except Exception:
        info["ollama"] = {"up": False, "models": []}
    return info


# ---------- 项目 ----------

class ProjectIn(BaseModel):
    name: str
    description: str = ""
    aspect_ratio: str = "9:16"   # 全局画幅：16:9/21:9/4:3/1:1/3:4/9:16
    # 【#388】API 建项目必须能带风格锁与题材。
    # P26 现场：`POST /projects` 不收 style_preset，静默落到默认 `anime_2d`，
    # 民国探案被整片画成 2D 动漫、角色穿现代西装；genre 留空还会让题材词库整体不生效。
    style_preset: str = ""
    genre: str = ""


@router.post("/projects")
def create_project(body: ProjectIn):
    from .aspect import normalize_aspect
    from .db import alloc_project_id, project_name_exists
    with SessionLocal() as db:
        clean_name = (body.name or "").replace("\u3000", " ").strip()
        if not clean_name:
            raise HTTPException(400, "项目名不能为空")
        # 同名项目直接拒：项目名是用户唯一的"这是哪个项目"的判断依据，
        # 两个同名项目并存时资产/分镜在两张卡之间看起来就是"串了"。
        dup = project_name_exists(db, clean_name)
        if dup is not None:
            raise HTTPException(409, f"已有同名项目「{clean_name}」（id={dup}）。"
                                     "请换个名字，或先删掉旧项目再新建。")
        _style = (body.style_preset or "").strip()
        if _style and _style not in STYLE_PRESETS:
            raise HTTPException(400, f"未知风格锁「{_style}」，可用 /api/style-presets 查全部 key")
        p = Project(id=alloc_project_id(db), name=clean_name,
                    description=body.description,
                    aspect_ratio=normalize_aspect(body.aspect_ratio),
                    style_preset=_style or "anime_2d",
                    genre=(body.genre or "").strip(),
                    # 新建项目就把旁白音色锁成默认值：配音页不用先报"旁白未锁音色"，
                    # 角色自动分配音色时也早已把默认旁白音色排除在外（见 taken_voices）。
                    narrator_voice=voice_service.NARRATOR_DEFAULT)
        db.add(p)
        db.commit()
        db.refresh(p)
        return {"id": p.id, "name": p.name, "description": p.description,
                "aspect_ratio": p.aspect_ratio,
                "style_preset": p.style_preset, "genre": p.genre}


@router.get("/style-presets")
def style_presets(include_hidden: bool = False):
    """风格预设列表。

    默认只给 AI 短剧 / AI 漫剧用得上的（STYLE_HIDDEN 里的暂不显示），
    前端下拉用这个口径；带 `?include_hidden=true` 可拿全量 57 种。
    """
    src = visible_presets() if not include_hidden else STYLE_PRESETS
    return {k: {"label": v["label"], "category": v["category"],
                "style_lock": v["style_lock"], "motion_hint": v["motion_hint"],
                "hidden": is_style_hidden(k),
                "thumb": f"/api/style-samples/{k}.jpg"
                         if style_sample_path(k) else None}
            for k, v in src.items()}


@router.get("/style-samples/{filename}")
def style_sample(filename: str):
    """风格示例缩略图（tools/gen_style_samples.py 生成，384×512 jpg）。"""
    key = filename[:-4] if filename.endswith(".jpg") else filename
    p = style_sample_path(key)
    if not p:
        raise HTTPException(404, "该风格还没有示例图")
    return FileResponse(p, media_type="image/jpeg",
                        headers={"Cache-Control": "public, max-age=86400"})


@router.get("/style-genres")
def style_genres():
    """题材词库列表（红果爆款反向解析）：key + 中文名 + 典型场景，供前端题材下拉。"""
    from .style_vocab import GENRE_LABELS, GENRE_VOCAB
    return {k: {"label": GENRE_LABELS.get(k, k),
                "sample_setting": (GENRE_VOCAB[k].get("setting") or [""])[0]}
            for k in GENRE_VOCAB}


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    style_preset: str | None = None
    lifelike: int | None = None        # 活人感提示词机制 1/0
    lifelike_full: int | None = None   # 全量瑕疵（含五官不完美）1/0
    auto_polish: int | None = None     # 初图 10% 微调 1/0（按资产类型分级生效）
    grid_storyboard: int | None = None # 宫格故事板（仅动漫风格建议开）
    aspect_ratio: str | None = None    # 全局画幅：16:9/21:9/4:3/1:1/3:4/9:16
    genre: str | None = None           # 题材锁（红果爆款题材词库 key，""=不挂题材词库）
    transition_bridge: int | None = None  # 转场镜开关：场景切换边界双帧 i2v 生成过渡镜
    transition_fx: str | None = None   # 成片兜底转场：''=不加 / fadeblack / fadewhite
    beauty_level: str | None = None    # 颜值档（#307）：glow/fresh/raw，''=按题材自动


@router.put("/projects/{pid}")
def update_project(pid: int, body: ProjectUpdate):
    from .aspect import normalize_aspect
    from .style_vocab import GENRE_VOCAB
    if body.style_preset and body.style_preset not in STYLE_PRESETS:
        raise HTTPException(400, "未知风格预设")
    if body.genre and body.genre not in GENRE_VOCAB:
        raise HTTPException(400, "未知题材词库 key")
    if body.transition_fx and body.transition_fx not in ("fadeblack", "fadewhite"):
        raise HTTPException(400, "兜底转场仅支持 fadeblack/fadewhite")
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        if body.name is not None:
            from .db import project_name_exists
            clean_name = (body.name or "").replace("\u3000", " ").strip()
            if not clean_name:
                raise HTTPException(400, "项目名不能为空")
            dup = project_name_exists(db, clean_name, exclude_id=pid)
            if dup is not None:
                raise HTTPException(409, f"已有同名项目「{clean_name}」（id={dup}），请换个名字。")
            p.name = clean_name
        if body.description is not None:
            p.description = body.description
        if body.style_preset is not None:
            p.style_preset = body.style_preset
        if body.lifelike is not None:
            p.lifelike = body.lifelike
        if body.lifelike_full is not None:
            p.lifelike_full = body.lifelike_full
        if body.auto_polish is not None:
            p.auto_polish = body.auto_polish
        if body.grid_storyboard is not None:
            p.grid_storyboard = body.grid_storyboard
        if body.aspect_ratio is not None:
            p.aspect_ratio = normalize_aspect(body.aspect_ratio)
        if body.genre is not None:
            p.genre = body.genre
        if body.transition_bridge is not None:
            p.transition_bridge = body.transition_bridge
        if body.transition_fx is not None:
            p.transition_fx = body.transition_fx
        if body.beauty_level is not None:
            from .beauty import LEVELS
            v = (body.beauty_level or "").strip().lower()
            if v and v not in LEVELS:
                raise HTTPException(400, "颜值档仅支持 glow / fresh / raw，空=自动")
            p.beauty_level = v
        db.commit()
        reassembled = 0
        # 【#85 根治】全局风格锁/活人感变更后，存量实体的 base_prompt 还是旧风格文本
        # （旧图均为 anime_2d 词块开头）。若不同步重算，角色通道（直接用 base_prompt）
        # 与无槽位资产会继续按旧锁出图，用户看到"改了锁但画风没变"。
        # 这里对有槽位的实体按新锁重新组装；手工改过 base_prompt 的（无槽位）不动。
        if (body.style_preset is not None or body.lifelike is not None
                or body.lifelike_full is not None or body.beauty_level is not None):
            lifelike = bool(p.lifelike)
            lifelike_full = bool(getattr(p, "lifelike_full", 0))
            for etype, model in (("character", Character), ("scene", Scene), ("prop", Prop)):
                for row in db.scalars(select(model).where(model.project_id == pid)).all():
                    slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
                    if not slots:
                        continue
                    if etype == "character":
                        row.base_prompt = assemble_character_design_prompt(
                            slots, p.style_preset, beauty=_blev(p))
                    elif etype == "scene":
                        row.base_prompt = assemble_scene_prompt(
                            slots, p.style_preset, lifelike, fallback_subject=row.name)
                    else:
                        row.base_prompt = assemble_prop_prompt(
                            slots, p.style_preset, lifelike, fallback_subject=row.name)
                    reassembled += 1
            db.commit()
        return {"id": p.id, "name": p.name, "style_preset": p.style_preset,
                "genre": getattr(p, "genre", ""),
                "transition_bridge": getattr(p, "transition_bridge", 0),
                "transition_fx": getattr(p, "transition_fx", ""),
                "beauty_level": getattr(p, "beauty_level", "") or "",
                "beauty_effective": _beauty_effective(p),
                "lifelike": p.lifelike, "lifelike_full": p.lifelike_full,
                "auto_polish": p.auto_polish, "grid_storyboard": p.grid_storyboard,
                "aspect_ratio": p.aspect_ratio, "reassembled_prompts": reassembled}


@router.get("/beauty-levels")
def beauty_levels():
    """颜值档（#307）：glow / fresh / raw + 自动规则说明，供前端配置弹窗下拉。"""
    from .beauty import catalog
    return catalog()


def _beauty_effective(p) -> str:
    from .beauty import level_of_project
    return level_of_project(p)


def _blev(p) -> str:
    """颜值档（#307）短写：给提示词组装器传 beauty 用。解析失败返回空=旧行为。"""
    try:
        return _beauty_effective(p)
    except Exception:
        return ""


@router.get("/projects")
def list_projects():
    with SessionLocal() as db:
        rows = db.scalars(select(Project).order_by(Project.id.desc())).all()
        return [{"id": p.id, "name": p.name, "description": p.description,
                 "style_preset": p.style_preset,
                 "genre": getattr(p, "genre", ""),
                 "transition_bridge": getattr(p, "transition_bridge", 0),
                 "transition_fx": getattr(p, "transition_fx", ""),
                 "beauty_level": getattr(p, "beauty_level", "") or "",
                 "beauty_effective": _beauty_effective(p),
                 "lifelike": p.lifelike, "lifelike_full": p.lifelike_full,
                 "auto_polish": p.auto_polish, "grid_storyboard": p.grid_storyboard,
                 "aspect_ratio": p.aspect_ratio,
                 "created_at": str(p.created_at)} for p in rows]


@router.delete("/projects/{pid}")
def delete_project(pid: int):
    """删除项目：级联清库（角色/场景/道具/暂存/集/镜/资产图/外观/项目级模板/任务记录）+ 删磁盘资产目录。

    有 pending/running 任务引用该项目时拒绝删除，避免 worker 写库时踩空。

    【重名治理】任务归属不再只看 params_json 里的 project_id：老任务大多只记
    episode_id/shot_id/asset_id（实测 162 条里 139 条没有 project_id），按旧逻辑删不干净，
    这些残留任务点「继续」后会把剧本/分镜写回已删项目——项目 id 被 SQLite 复用时
    就是"新建同名项目，资产和分镜乱套"。这里改成：列 + 参数推断双通道，
    并且磁盘目录删除失败要报出来，不能 ignore_errors 静默成功。
    """
    from .config import ASSETS_ROOT
    from .scheduler.queue import infer_project_id
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")

        def _owned(t) -> bool:
            """这条任务是不是这个项目的。"""
            if getattr(t, "project_id", None) == pid:
                return True
            try:
                params = json.loads(t.params_json or "{}")
            except Exception:
                return False
            if params.get("project_id") == pid:
                return True
            return infer_project_id(db, params) == pid

        tasks = db.scalars(select(TaskRecord)).all()
        busy = [t for t in tasks if t.status in ("pending", "running") and _owned(t)]
        if busy:
            raise HTTPException(409, f"该项目还有 {len(busy)} 个进行中的任务，"
                                     "等任务结束或取消后再删除")

        removed_tasks = 0
        for t in tasks:
            if _owned(t):
                db.delete(t)
                removed_tasks += 1

        # 顺序无关的子表（无下级引用）
        for model in (AssetImage, CharacterAppearance, StashCandidate, PromptTemplate):
            for row in db.scalars(select(model).where(model.project_id == pid)).all():
                db.delete(row)
        # shots → episodes（先记下 episode id：镜头账本按 episode 存，删完就查不到了）
        ep_ids = [e.id for e in db.scalars(select(Episode).where(Episode.project_id == pid)).all()]
        for s in db.scalars(select(Shot).where(Shot.project_id == pid)).all():
            db.delete(s)
        for e in db.scalars(select(Episode).where(Episode.project_id == pid)).all():
            db.delete(e)
        # characters / scenes / props
        for model in (Character, Scene, Prop):
            for row in db.scalars(select(model).where(model.project_id == pid)).all():
                db.delete(row)

        # 这个库里 SessionLocal 是 autoflush=False：不显式 flush，后面任何 select/原生 SQL
        # 都还看得见"自己刚删掉的行"——兜底扫尾会据此误报"漏了表"，purge 也会在旧状态上判断。
        db.flush()

        # ---------- 没有 ORM 模型的原生 SQL 表：项目删了它们不会跟着走 ----------
        # entity_states（角色/道具的连续性状态）与 shot_ledger（镜头账本）都是服务模块里
        # `CREATE TABLE IF NOT EXISTS` 建的裸表，不在这份模型清单里。漏掉它们的后果不是报错，
        # 而是"删了项目、库里还留着这个项目的角色状态"——实测 P11/P13/P18/P21 删完仍有 10 条
        # 残留（正是 `data/projects` 里那些已经不存在的项目号）。id 被 SQLite 复用时，新项目
        # 会捡到旧项目的状态，就是 #187 那类"新项目冒出旧画面"的温床。
        removed_states = 0
        try:
            from sqlalchemy import text as _sql_text

            def _has_table(_db, name: str) -> bool:
                """裸表是按需 `CREATE TABLE IF NOT EXISTS` 建的，首次用到之前根本不存在。"""
                return bool(_db.execute(
                    _sql_text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:n"),
                    {"n": name}).first())

            if _has_table(db, "entity_states"):
                removed_states += db.execute(
                    _sql_text("DELETE FROM entity_states WHERE project_id = :p"), {"p": pid}).rowcount or 0
            if _has_table(db, "shot_ledger") and ep_ids:
                marks = ",".join(str(int(i)) for i in ep_ids)
                removed_states += db.execute(
                    _sql_text(f"DELETE FROM shot_ledger WHERE episode_id IN ({marks})")).rowcount or 0
        except Exception as e:      # 清残留失败不该阻断整个人为的删除动作
            print(f"[delete_project] 清 entity_states/shot_ledger 失败（不阻断）：{e}")

        # 兜底：任何"以后新加的、带 project_id 的表"都自动清一遍。
        # 上面是显式清单（删得干净、顺序可控），这里是防"新表忘了加进清单"的兜底——
        # 少一张表就多一类幽灵数据，而这在界面上完全看不出来。
        swept = 0
        try:
            from .db import Base
            for mapper in Base.registry.mappers:
                model = mapper.class_
                if model is Project or not hasattr(model, "project_id"):
                    continue
                rows = db.scalars(select(model).where(model.project_id == pid)).all()
                if rows:
                    # 走到这里说明"显式清单"漏了这张表——名字必须打出来，否则永远没人知道
                    print(f"[delete_project] 兜底扫尾：{model.__name__} 还剩 {len(rows)} 条（项目 {pid}）")
                for row in rows:
                    db.delete(row)
                    swept += 1
        except Exception as e:
            print(f"[delete_project] 兜底扫尾失败（不阻断）：{e}")
        db.flush()
        # #187：先把"别的项目里指着本项目的引用"清掉，再删项目。
        # 不清的话，项目 id 被 SQLite 复用后这些路径会指向新项目同名文件——
        # 就是"删了旧项目、新建项目，新项目里冒出旧画面"的来源之一。
        try:
            from .services.project_scope import purge_foreign_references
            purged = purge_foreign_references(db, pid)
            if purged:
                print(f"[#187] 删除项目 {pid} 前清掉 {purged} 条别项目引用")
        except Exception as e:
            print(f"[#187] 清理跨项目引用失败（不阻断删除）：{e}")
        db.delete(p)
        db.commit()

    # 磁盘资产目录整体删除（图片/视频产物都在这里）
    import shutil
    asset_dir = Path(ASSETS_ROOT) / str(pid)
    removed = 0
    warning = ""
    if asset_dir.exists():
        for _ in range(3):          # 播放器/ffmpeg 短暂占用时重试，不要一次失败就认了
            shutil.rmtree(asset_dir, ignore_errors=True)
            if not asset_dir.exists():
                break
        if asset_dir.exists():
            warning = (f"资产目录未能完全删除（文件被占用）：{asset_dir}。"
                       "残留文件会被同 id 的新项目当成自己的产物，请关闭预览后手动删除。")
        else:
            removed = 1
    return {"deleted": pid, "assets_dir_removed": removed,
            "tasks_removed": removed_tasks, "states_removed": removed_states,
            "swept": swept, "warning": warning}


# ---------- 角色 + 定妆照 ----------

class CharacterIn(BaseModel):
    name: str
    description: str = ""
    base_prompt: str
    prefer_tier: str | None = None      # low/mid/high，None=自动按显存选
    width: int | None = None
    height: int | None = None


@router.post("/projects/{pid}/characters")
async def create_character(pid: int, body: CharacterIn):
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        ch = Character(project_id=pid, name=body.name,
                       description=body.description, base_prompt=body.base_prompt)
        # 音色跨集锁定：新角色自动分配一个项目内未被占用、性别匹配的音色
        ch.voice = voice_service.pick_free_voice(db, pid, body.description) or ""
        db.add(ch)
        db.commit()
        db.refresh(ch)
        project = db.get(Project, pid)
        # 【#321 硬绑】新角色也走「三视图 + 特写正面」拼版，不再派旧的
        # portrait（整张人物设计图）任务；空槽位由 _character_task_params 兜底。
        _atype, params = _character_task_params(
            db, pid, ch, project.style_preset,
            bool(project.lifelike), bool(project.lifelike_full),
            bool(project.auto_polish), body.prefer_tier,
            body.width, body.height, None)
        t = task_queue.create_task(db, _atype, params)
        db.commit()
        task_id = t.id
        resp = {"character_id": ch.id, "task_id": task_id}
    # 锁外启动异步执行
    task_queue.spawn_bg(_run_bg(task_id))
    return resp


async def _run_portrait(task_id: int):
    await _run_task(task_id)


async def _run_bg(task_id: int):
    """统一执行入口：登记 task_id → 执行协程，供暂停/取消端点定位（含排队等锁者）。"""
    task_queue.register_runner(task_id, asyncio.current_task())
    await _run_task(task_id)


async def _run_face_restore_video(db, t, params):
    """成片/单镜视频的逐帧人脸修复（#313）。抽帧→GFPGAN→重编码，音轨 copy。"""
    from .scheduler.queue import update_progress

    src = Path(params.get("source_path") or "")
    dst = Path(params.get("out_path") or "")
    if not src.is_file():
        raise RuntimeError(f"源视频不存在：{src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    loop = asyncio.get_running_loop()

    def _cb(frac: float, msg: str):
        update_progress(db, t, frac, msg)

    res = await loop.run_in_executor(
        None,
        lambda: face_restore_service.restore_video(
            src, dst, weight=float(params.get("weight") or 0.7),
            on_progress=lambda f, m: loop.call_soon_threadsafe(_cb, f, m),
            resume=bool(params.get("resume")), only_center=bool(params.get("only_center"))))
    update_progress(db, t, 1.0,
                    f"视频修脸完成（{res.get('faces', 0)} 张脸 / {res.get('frames', 0)} 帧）")
    # 接替本镜视频（原片留在磁盘，随时可回退）；成片渲染直接读 shot.video_path
    sid = params.get("shot_id")
    if sid and dst.is_file():
        shot = db.get(Shot, int(sid))
        if shot:
            shot.video_path = str(dst)
            db.commit()
    return res


async def _run_task(task_id: int):
    """通用任务执行器：按 type 分发到 service。"""
    with SessionLocal() as db:
        t = db.get(TaskRecord, task_id)
        params = json.loads(t.params_json)
        # 引用对象闸门：主键会复用，残留任务的 id 可能已经指向别的项目（防串数据）
        pid = t.project_id or task_queue.infer_project_id(db, params)
        mismatch = task_queue.task_target_error(db, params, pid)
        if mismatch:
            raise RuntimeError(mismatch)
        fn = {
            "portrait": lambda: generate_portrait(db, t, params),
            "asset": lambda: generate_asset(db, t, params),
            "asset_compose": lambda: generate_portrait_composed(db, t, params),
            "asset_board": lambda: asset_service.generate_portrait_board(db, t, params),
            "character_wardrobe": lambda: asset_service.generate_character_wardrobe(db, t, params),
            "character_library": lambda: asset_service.generate_character_library(db, t, params),
            # 【#424】资产批量生成之后顺带补齐衣橱/锚点库（内部再逐个调上面两条）
            "asset_extras": lambda: asset_service.run_asset_extras(db, t, params),
            # 【B3-②】单独补一张左视（270°）立绘，替掉 side 镜像
            "character_left_view": lambda: asset_service.generate_left_view(db, t, params),
            "rebuild_slots": lambda: script_service.rebuild_slots(db, t, params),
            "ref_redraw": lambda: asset_service.generate_from_reference(db, t, params),
            "upscale": lambda: asset_service.upscale_asset(db, t, params),
            "upscale_shot": lambda: asset_service.upscale_shot_frame(db, t, params),
            "upscale_shots": lambda: asset_service.upscale_episode_frames(db, t, params),
            "polish": lambda: refine_asset(db, t, params),
            "text_edit": lambda: text_edit_service.run_text_edit(db, t, params),
            "cutout": lambda: cutout_service.run_cutout(db, t, params),
            "asr_align": lambda: asr_service.run_align(db, t, params),
            "face_restore": lambda: face_restore_service.run_face_restore(db, t, params),
            "face_restore_video": lambda: _run_face_restore_video(db, t, params),
            "scene_anchor": lambda: asset_service.auto_scene_anchors(db, t, params),
            "outline": lambda: script_service.generate_outline(db, t, params),
            "continue_outline": lambda: script_service.continue_outline(db, t, params),
            "outline_images": lambda: image_story.outline_from_images(db, t, params),
            # 【B1/B3】服装拆解卡（纯 LLM）与 360° 环绕验收（Qwen-Edit 逐 45° 转 8 帧）
            "costume_cards": lambda: asyncio.to_thread(costume_card.ensure_cards, db,
                                                       int(params.get("project_id") or 0),
                                                       force=bool(params.get("force"))),
            "orbit_check": lambda: orbit_check.generate_orbit(db, t, params),
            "script": lambda: script_service.write_episode_script(db, t, params),
            "breakdown": lambda: script_service.breakdown_episode(db, t, params),
            "refine": lambda: script_service.refine_text(db, t, params),
            "shot_frame": lambda: shot_service.generate_shot_frame(db, t, params),
            "shot_qc": lambda: shot_service.generate_shot_qc(db, t, params),
            "shot_plate": lambda: shot_service.generate_shot_plate(db, t, params),
            "batch_plates": lambda: shot_service.batch_shot_plates(db, t, params),
            "scene_angles": lambda: asset_service.generate_scene_angles(db, t, params),
            "shot_retouch": lambda: craft_rules.retouch(db, t, params),
            "episode_qc": lambda: shot_service.qc_episode_frames(db, t, params),
            "previz3d": lambda: shot_service.generate_previz3d(db, t, params),
            "camera_rig": lambda: shot_service.generate_camera_rig(db, t, params),
            "character_white_mesh": lambda: shot_service.generate_character_white_mesh(db, t, params),
            "character_layered_mesh": lambda: shot_service.generate_character_layered_mesh(db, t, params),
            "character_blender_mesh": lambda: shot_service.generate_character_blender_mesh(db, t, params),
            "character_mpfb_body": lambda: shot_service.generate_character_mpfb_body(db, t, params),
            "shot_video": lambda: shot_service.generate_shot_video(db, t, params),
            "shot_retake": lambda: video_retake.run_retake(db, t, params),
            "shot_talk": lambda: shot_service.generate_shot_talk(db, t, params),
            "shot_chain": lambda: shot_service.chain_shot_frame(db, t, params),
            "shot_extend": lambda: shot_service.extend_shot_video(db, t, params),
            "grid9": lambda: shot_service.generate_grid_storyboard(db, t, params),
            "tts": lambda: voice_service.tts_episode(db, t, params),
            "stitch": lambda: asyncio.to_thread(voice_service.export_final, db, t, params),
            "edit_render": lambda: asyncio.to_thread(edit_render.render, db, t, params),
            "motion_graphics": lambda: asyncio.to_thread(motion_graphics.render, db, t, params),
            "edit_upscale_film": lambda: asyncio.to_thread(edit_render.upscale_film, db, t, params),
            # 【#396】成片侧新增三类任务：代理转码 / 交付预设 / 多序列渲染
            "edl_proxy": lambda: asyncio.to_thread(edit_export.run_proxy, db, t, params),
            "export_presets": lambda: asyncio.to_thread(edit_export.export_preset, db, t, params),
            "sequence_render": lambda: asyncio.to_thread(edit_export.render_sequence, db, t, params),
            "batch_frames": lambda: pipeline_service.batch_frames(db, t, params),
            "batch_transitions": lambda: pipeline_service.batch_transitions(db, t, params),
            "batch_videos": lambda: pipeline_service.batch_videos(db, t, params),
            "rechain_from": lambda: pipeline_service.rechain_from(db, t, params),
            "full_pipeline": lambda: pipeline_service.full_pipeline(db, t, params),
            "export_jianying": lambda: asyncio.to_thread(pipeline_service.export_jianying, db, t, params),
            "export_fcpxml": lambda: asyncio.to_thread(pipeline_service.export_fcpxml, db, t, params),
            # 【#429】出图快档预热（只 stage 权重，不产出成品图）
            "comfy_warmup": lambda: _run_warmup(db, t, params),
        }.get(t.type)
        if fn is None:
            raise RuntimeError(f"未知任务类型 {t.type}")
        # 【#318】纯 CPU 任务不进 GPU 串行闸门：否则 asr_align / engine=cpu 的抠图
        # 照样排在几十分钟的 i2v 后面，"不占显卡的通道"就白做了。判定用任务类型+
        # 已解析的引擎（auto 时看 CPU 权重在不在）；真要用 GPU 的兜底路径自己抢锁。
        light = False
        if t.type == "asr_align":
            light = True
        elif t.type == "cutout":
            eng = str(params.get("engine") or "auto").lower()
            if eng == "cpu":
                light = True
            elif eng == "auto":
                # #319：auto = 显卡空闲优先 BiRefNet（重任务、拿锁），显卡忙才走 CPU 轻通道。
                # 判据取"此刻"的显卡占用：空闲 → 重任务排队（通常排不上，锁空即拿）；
                # 忙 → 不进 GPU 队，直接 CPU，避免出现"auto 也排在 i2v 后面几十分钟"。
                try:
                    from .services import cutout_cpu
                    ok, _ = cutout_cpu.available()
                    light = bool(ok and task_queue.gpu_busy())
                except Exception:
                    light = False
        await task_queue.run_task(db, t, fn, heavy=not light)


def _cover_image_id(items) -> int | None:
    """资产卡封面：设计板 > 主视角纯净图 > 普通成图 > 衍生（微调/超分），iso 布局图不当封面。

    【2026-12-12 现场】场景卡"又变回单图"的观感来源：一键补锚生成了 iso 剖面图，
    它 id 最新，卡片就按"最后一张"显示它——设计板明明在库里，用户只看到一张单图。
    """
    best, best_score = None, -1.0
    for i in items:
        try:
            meta = json.loads(i.meta_json or "{}")
        except Exception:
            meta = {}
        if meta.get("iso_layout"):
            continue
        score = 1.0
        if meta.get("compose") == "board" or meta.get("design_sheet"):
            score = 3.0
        elif meta.get("plain_view") or meta.get("scene_main"):
            score = 2.0
        if meta.get("refined_from") or meta.get("upscaled_from"):
            score = min(score, 0.5)
        if score >= best_score:          # 同分取更靠后（更新）的一张
            best, best_score = i, score
    return best.id if best is not None else None


@router.get("/expression-lib")
def expression_library(q: str = ""):
    """表情提示词公式库（#382）：七类 59 条 + 11 条通用光影增效词。

    `q` 给中文标签 / 中文公式 / 英文串任一关键词都能命中（前端搜索框直连）。
    只读接口：库是代码里的常量，不在 DB 里（改了随代码走，不会被运行数据覆盖）。
    """
    from .services.expression_lib import catalog
    return catalog(q)


@router.get("/characters")
def list_characters(project_id: int):
    with SessionLocal() as db:
        rows = db.scalars(select(Character).where(Character.project_id == project_id)
                          .order_by(Character.id)).all()
        return [{"id": c.id, "name": c.name, "voice": getattr(c, "voice", "") or ""}
                for c in rows]


@router.get("/cast-templates")
def list_cast_templates():
    """短剧常用角色原型库（只读，给资产页/角色卡当"模板"用）。

    2026-12-30 用户现场：「现在生成的角色都太普通了，不符合人类审美」。
    原型库给的是**骨相+五官+妆造+发丝**的具体英文短语，不是 handsome/beautiful。
    """
    from .services import cast_templates as ct
    return {"templates": ct.all_templates(), "negative_extra": ct.negative_extra()}


class CastTemplateIn(BaseModel):
    key: str = ""            # 空串=按名字/描述自动匹配
    force: bool = False      # true=用原型覆盖已有槽位（默认只补空/只升级平均脸）
    rebuild_prompt: bool = True


@router.post("/characters/{cid}/cast-template")
def apply_cast_template(cid: int, body: CastTemplateIn):
    """把一个角色原型并进该角色的槽位，并（默认）重算 base_prompt。

    默认 `force=False`：只补空槽、只把"没有骨相词"的平均脸升级成设计过的脸；
    剧本里已有的具体设定（痣/疤/服装形制）不会被原型覆盖。
    """
    from .services import cast_templates as ct
    from .style_presets import assemble_character_design_prompt
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        try:
            slots = json.loads(ch.prompt_json or "{}")
        except Exception:
            slots = {}
        text = f"{ch.name} {ch.description or ''}"
        if body.force and body.key:
            tpl = ct.get(body.key)
            if not tpl:
                raise HTTPException(400, "原型不存在")
            for k, v in tpl["slots"].items():
                if str(v or "").strip():
                    slots[k] = v
            key = body.key
        else:
            slots, key = ct.harmonize(slots, text, key=body.key)
        if not key:
            raise HTTPException(400, "没匹配到角色原型：请显式指定 key")
        ch.prompt_json = json.dumps(slots, ensure_ascii=False)
        p = db.get(Project, ch.project_id)
        preset = (p.style_preset if p else "anime_2d") or "anime_2d"
        if body.rebuild_prompt:
            _d = (ch.description or "").strip()
            if not _d or "拆解自动发现" in _d or "需补全槽位" in _d:
                _fbt = ch.name
            else:
                _fbt = f"{ch.name}，{_d}"[:60]
            ch.base_prompt = assemble_character_design_prompt(
                slots, preset, bool(getattr(p, "lifelike", 1)) if p else True,
                fallback_subject=_fbt,
                beauty=_blev(p) if p else "")
        db.commit()
        return {"ok": True, "key": key, "name": ch.name, "slots": slots,
                "base_prompt": ch.base_prompt}


@router.get("/characters/{cid}")

def get_character(cid: int):
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        imgs = db.scalars(select(AssetImage).where(AssetImage.character_id == cid)).all()
        return {"id": ch.id, "name": ch.name, "description": ch.description,
                "base_prompt": ch.base_prompt,
                "face_lock_path": getattr(ch, "face_lock_path", "") or "",
                "images": [{"id": i.id, "kind": i.kind, "path": i.file_path} for i in imgs]}


class FaceLockIn(BaseModel):
    path: str = ""                   # 参考图绝对路径；空串=解除锁定（回到自动择优）


@router.post("/characters/{cid}/face-lock")
def set_face_lock(cid: int, body: FaceLockIn):
    """角色级默认脸锁：钉死该角色所有镜头 IPAdapter 参考用的那张图（100% 一致性）。

    path 传空解除锁定，回到自动择优（特写优先→分辨率大优先→版本新优先）。
    锁定路径不存在时 400（防锁死到失效图）。
    """
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        p = (body.path or "").strip()
        if p and not Path(p).exists():
            raise HTTPException(400, f"参考图不存在：{p}")
        ch.face_lock_path = p
        db.commit()
        return {"id": ch.id, "face_lock_path": ch.face_lock_path}


class WardrobeIn(BaseModel):
    redo: bool = False               # true=已存在的整套重出；false=只补缺的
    keys: list[str] | None = None    # 只出某几套（daily/battle/formal/night/sect/worn/cloak/inner）
    # 【2026-12-29】出图通道：不填=t2i（Qwen-Image 2.1，约 45 s/张）；
    # edit=Edit-2511 双图编辑（image1 立绘 + image2 面部特写，约 4 min/张，锁脸明显更死）
    mode: str | None = None


@router.get("/characters/{cid}/wardrobe")
def get_wardrobe(cid: int):
    """角色衣橱：8 套换装图（每套同脸同体型，只换衣服）。"""
    from .services import asset_service
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        # project_id 必须返回：前端 img 走 /api/asset-file-by-path?...&p=<pid>，
        # 缺 pid 会拼成 p=undefined → 422 → 整排裂图（2026-12-29 修）
        return {"character_id": cid, "name": ch.name,
                "project_id": ch.project_id,
                "outfits": asset_service.wardrobe_of(db, cid)}


@router.post("/characters/{cid}/wardrobe")
async def make_wardrobe(cid: int, body: WardrobeIn):
    """给角色出 8 套服装定妆图（Qwen-Image-Edit 2511，同一张脸只换衣）。

    参考图取「正面全身立绘 + 脸裁图」：立绘定体型/发型/画风，脸裁图定五官。
    已存在且 `redo=false` 时只补缺的 keys，避免每点一次就重烧 8×40s。
    """
    from .services import asset_service
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        have = {x["key"] for x in asset_service.wardrobe_of(db, cid)}
        keys = body.keys or None
        if keys:
            todo = [k for k in keys if body.redo or k not in have]
        elif body.redo:
            todo = None
        else:
            allk = [k for k, _, _ in asset_service.WARDROBE_ANCIENT]
            todo = [k for k in allk if k not in have]
            if not todo:
                return {"task_id": None, "skipped": "8 套已齐（要重出请勾「重出」）"}
        t = task_queue.create_task(db, "character_wardrobe",
                                   {"project_id": ch.project_id, "character_id": cid,
                                    "keys": todo or [], "redo": bool(body.redo),
                                    # t2i=快档（45 s/张，锁脸偏弱）；edit=Edit-2511（约 4 min/张，真锁脸）
                                    "mode": str(body.mode or "").strip().lower() or None})
        db.commit()
        tid = t.id
    # 锁外启动异步执行（与建角色/三视图同一条路：create_task 只落库，
    # 不 spawn 就永远 pending——踩过一次）
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "character_wardrobe",
            "keys": todo or [],
            "todo": len(todo) if todo is not None else 8}


class LibraryIn(BaseModel):
    """角色锚点库：一次出一类（动作 / 表情 / 配饰）各 8 项。"""
    lib: str = "action"                    # action / expression / accessory / expr_lib
    redo: bool = False                     # true=已存在的重出；false=只补缺的
    keys: list[str] | None = None          # 只出某几项
    mode: str | None = None                # t2i / i2i；不填=表情 i2i、动作配饰 t2i
    seed: int | None = None
    # #384：i2i 重绘幅度（0.4–0.85）。不填用默认（表情 0.58 / 动作配饰 0.62）。
    # 锁人靠低 denoise，但压太低表情就不动，所以留一个可调口子做 A/B。
    denoise: float | None = None
    # #382：lib="expr_lib" 时给要出的公式条目 [{key,label,en}]（来自 /api/expression-lib）
    custom: list[dict] | None = None


@router.get("/characters/{cid}/library")
def get_library(cid: int, lib: str | None = None):
    """角色锚点库：习惯动作 / 常用表情 / 随身道具配饰，各 8 项。

    不带 `lib` 时三类一次全返回（前端一个面板三个标签）。
    """
    from .services import asset_service
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        if lib:
            if lib not in asset_service._LIB_TABLES and lib != "expr_lib":
                raise HTTPException(400, f"未知类别 {lib}（只认 action/expression/accessory/expr_lib）")
            return {"character_id": cid, "name": ch.name,
                    "lib": lib, "items": asset_service.library_of(db, cid, lib)}
        return {"character_id": cid, "name": ch.name,
                "groups": asset_service.library_all(db, cid)}


@router.post("/characters/{cid}/library")
async def make_library(cid: int, body: LibraryIn):
    """给角色出 8 张锚点图（同一张脸，只换姿势 / 表情 / 随身物）。

    与衣橱同一条路：`redo=false` 只补缺的，避免每点一次就重烧 8×70s。
    """
    from .services import asset_service
    lib = str(body.lib or "action")
    custom = [c for c in (body.custom or []) if isinstance(c, dict)]
    if lib == "expr_lib":
        if not custom:
            raise HTTPException(400, "expr_lib 需要在 custom 里给出要出的公式条目")
    elif lib not in asset_service._LIB_TABLES:
        raise HTTPException(400, f"未知类别 {lib}（只认 action/expression/accessory/expr_lib）")
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        have = {x["key"] for x in asset_service.library_of(db, cid, lib)}
        if lib == "expr_lib":
            # 公式表情按条出：库里已存的 key 会带 x_ 前缀（与 8 项表的短 key 区分开）
            keys = [str(c.get("key") or "").strip() for c in custom]
            todo = [k for k in keys if k and (body.redo or f"x_{k}" not in have)]
            keep = set(todo)
            custom = [c for c in custom if str(c.get("key") or "").strip() in keep]
            if not todo:
                return {"task_id": None, "skipped": "这些公式条目已出过图（要重出请勾「重出」）"}
        else:
            keys = body.keys or None
            if keys:
                todo = [k for k in keys if body.redo or k not in have]
            elif body.redo:
                todo = None
            else:
                table = asset_service._LIB_TABLES[lib][0]
                todo = [k for k, _l, _a in table if k not in have]
                if not todo:
                    return {"task_id": None,
                            "skipped": f"{asset_service.LIB_LABELS[lib]} 8 项已齐（要重出请勾「重出」）"}
        t = task_queue.create_task(db, "character_library",
                                   {"project_id": ch.project_id, "character_id": cid,
                                    "lib": lib, "keys": todo or [],
                                    "custom": custom,
                                    "redo": bool(body.redo),
                                    "mode": (body.mode or "").strip().lower(),
                                    "denoise": float(body.denoise or 0),
                                    "seed": int(body.seed or 0)})
        db.commit()
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "character_library", "lib": lib,
            "keys": todo or [], "todo": len(todo) if todo is not None else 8}


class ShotAnchorIn(BaseModel):
    """本镜锚点：{"action": key, "expression": key, "accessory": key}（空串=清掉该项）。"""
    action: str = ""
    expression: str = ""
    accessory: str = ""


@router.post("/shots/{sid}/char-anchor")
def set_shot_char_anchor(sid: int, body: ShotAnchorIn):
    """把角色的锚点（动作/表情/配饰）挂到**本镜**，让生图时"这个人"长这样。

    三条通道，各走各的既有机制（不新开表、不动角色资产）：
      · 动作 → `motion_json.posture/gesture`（本来就会被拼进正向提示词）；
      · 表情 → `motion_json.expression`（同上，`facial state:` 那句）；
      · 配饰 → `ref_overrides_json["角色名#acc"]`（比脸锁多喂一张图，由 `_char_ref_paths` 收）。
    只对**本镜**生效：同一场戏换姿势/换配饰，点一下重出即可，不影响别的镜头。
    """
    from .services import asset_service
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        try:
            names = [str(x).strip() for x in json.loads(s.characters_json or "[]")
                     if str(x).strip()]
        except Exception:
            names = []
        if not names:
            raise HTTPException(400, "本镜没有角色，无需挂锚点")
        name = names[0]
        from .db import Character as _C
        ch = db.scalars(select(_C).where(_C.project_id == s.project_id,
                                        _C.name == name)).first()
        if ch is None:
            raise HTTPException(400, f"角色「{name}」不在本项目资产库里")
        # 先校一遍 key，错 key 直接 400（不静默吞掉：锚点写错等于没挂，事后查不出来）
        for lib, key in (("action", body.action), ("expression", body.expression),
                         ("accessory", body.accessory)):
            if key and not asset_service.library_path_of(db, ch.id, lib, key):
                raise HTTPException(
                    400, f"{name} 还没有「{asset_service.LIB_LABELS[lib]}」里的 {key} 图，"
                         f"先去资产页生成")
        try:
            motion = json.loads(s.motion_json or "{}")
            if not isinstance(motion, dict):
                motion = {}
        except Exception:
            motion = {}
        try:
            ov = json.loads(s.ref_overrides_json or "{}")
            if not isinstance(ov, dict):
                ov = {}
        except Exception:
            ov = {}
        # 动作：anchor 句首是姿态词（standing / walking / kneeling…），拆成 posture + gesture
        # 两句落到 motion_json 的常规位置。清空时还原成"挂锚点之前"的原值（存 _prev），
        # 不能一律置空——那会把导演自己写的姿态一起抹掉。
        if body.action:
            act = next(x for x in asset_service.library_of(db, ch.id, "action")
                       if x["key"] == body.action)
            if "anchor_action" not in motion:
                motion["_prev_posture"] = str(motion.get("posture") or "")
                motion["_prev_gesture"] = str(motion.get("gesture") or "")
            _head, _, _tail = act["anchor_en"].partition(", ")
            if _head in ("standing", "walking", "kneeling", "sitting", "leaning",
                         "mid-turn", "mid-stride") or _head.startswith(("standing", "walking",
                                                                        "kneeling", "sitting")):
                motion["posture"] = _head
                motion["gesture"] = _tail or act["anchor_en"]
            else:
                motion["posture"] = ""
                motion["gesture"] = act["anchor_en"]
            motion["anchor_action"] = body.action
        else:
            motion.pop("anchor_action", None)
            motion["posture"] = motion.pop("_prev_posture", motion.get("posture") or "")
            motion["gesture"] = motion.pop("_prev_gesture", motion.get("gesture") or "")
        if body.expression:
            ex = next(x for x in asset_service.library_of(db, ch.id, "expression")
                      if x["key"] == body.expression)
            if "anchor_expression" not in motion:
                motion["_prev_expression"] = str(motion.get("expression") or "")
            motion["expression"] = ex["anchor_en"]
            motion["anchor_expression"] = body.expression
        else:
            motion.pop("anchor_expression", None)
            motion["expression"] = motion.pop("_prev_expression", motion.get("expression") or "")
        s.motion_json = json.dumps(motion, ensure_ascii=False)
        # 配饰：多一张参考图（不动脸锁/服装那个槽位）
        acc_key = f"{name}#acc"
        if body.accessory:
            p = asset_service.library_path_of(db, ch.id, "accessory", body.accessory)
            if p:
                ov[acc_key] = p
        else:
            ov.pop(acc_key, None)
        s.ref_overrides_json = json.dumps(ov, ensure_ascii=False)
        db.commit()
        return {"shot_id": sid, "character": name,
                "action": body.action, "expression": body.expression,
                "accessory": body.accessory,
                "anchor_text": asset_service.library_anchor_text(
                    db, ch.id, {"action": body.action, "expression": body.expression,
                                "accessory": body.accessory}),
                "motion": motion, "ref_overrides": ov}


@router.post("/shots/{sid}/outfit")
def set_shot_outfit(sid: int, body: FaceLockIn):
    """本镜换装：把某套服装图写成该角色的镜头级参考（`ref_overrides_json`）。

    复用既有的手动参考通道，所以只对**本镜**生效，不动角色资产、不影响其他镜头
    ——同一场戏里换装只要在那一镜点一张服装图，重新出图即生效。
    """
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        p = (body.path or "").strip()
        if p and not Path(p).exists():
            raise HTTPException(400, f"服装图不存在：{p}")
        try:
            names = [str(x).strip() for x in json.loads(s.characters_json or "[]")
                     if str(x).strip()]
        except Exception:
            names = []
        if not names:
            raise HTTPException(400, "本镜没有角色，无需换装")
        name = names[0]
        try:
            cur = json.loads(s.ref_overrides_json or "{}")
            if not isinstance(cur, dict):
                cur = {}
        except Exception:
            cur = {}
        if p:
            cur[name] = p
        else:
            cur.pop(name, None)
        s.ref_overrides_json = json.dumps(cur, ensure_ascii=False)
        db.commit()
        return {"shot_id": sid, "character": name, "outfit": p,
                "ref_overrides": cur}


# 资产图响应一律禁用浏览器缓存：asset_images.id 会因删项目被复用（旧项目 17 号 = 另一个项目的镜头图），
# 同一个 /api/assets/17/file 地址在不同项目/不同版本上字节完全不同，缓存住就是"串图"。
_NO_STORE = {"Cache-Control": "no-store, max-age=0", "Pragma": "no-cache"}


@router.get("/assets/{aid}/file")
def asset_file(aid: int, p: int | None = None):
    """取资产图。p=项目号：带上则校验归属（图片地址按项目唯一，换项目再也不会撞到旧缓存）。"""
    from .scope_middleware import path_allowed
    with SessionLocal() as db:
        img = db.get(AssetImage, aid)
        if not img:
            raise HTTPException(404)
        if p is not None and img.project_id != p:
            raise HTTPException(404, "该图不属于此项目")
    fp = Path(img.file_path)
    # #188 第二重边界：即使 id 对上了，文件也得落在本项目目录里
    ok, why = path_allowed(p, str(fp))
    if not ok:
        print(f"[#188] 拦下跨项目文件：assets#{aid} {fp.name} — {why}")
        raise HTTPException(404, "该文件不属于此项目")
    if not fp.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(fp, headers=_NO_STORE)


@router.get("/asset-file-by-path")
def asset_file_by_path(path: str, p: int | None = None):
    """按绝对路径取项目资产图（场景锚点缩略图/画布节点用）。

    仅限 data/projects 目录内，防路径穿越；#188 起带 p 时再校验路径归属本项目。
    """
    from .scope_middleware import path_allowed
    ok, why = path_allowed(p, path)
    if not ok:
        print(f"[#188] 拦下跨项目文件：{Path(path).name} — {why}")
        raise HTTPException(404, "该文件不属于此项目")
    pth = Path(path).resolve()
    if ASSETS_ROOT.resolve() not in pth.parents:
        raise HTTPException(400, "路径越界")
    if not pth.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(pth, headers=_NO_STORE)


# ---------- 任务 ----------

@router.get("/tasks")
def list_tasks(limit: int = 50, p: int | None = None):
    """任务列表。带 `p` 时只返回本项目的（外加两类豁免）。

    #189：任务表原先不分项目，队列页会把 A 项目的任务列到 B 项目里，还能对着它点
    「取消 / 继续」——项目隔离在任务层一直是漏的。
    两类豁免：
      - `project_id IS NULL` 的老任务：归属判不出来，按 #188 的规矩放行，
        宁可多显示也不要让用户找不到自己刚跑的任务。
      - `running / pending`：GPU 是单机共享、任务全局串行。若按项目藏起来，
        切到别的项目就是"GPU 明明在跑却看不到任务、也不知道为什么排队"。
    """
    with SessionLocal() as db:
        q = select(TaskRecord)
        if p is not None:
            q = q.where(or_(TaskRecord.project_id == p,
                            TaskRecord.project_id.is_(None),
                            TaskRecord.status.in_(("running", "pending"))))
        rows = db.scalars(q.order_by(TaskRecord.id.desc()).limit(limit)).all()
        return [task_to_dict(t) for t in rows]


@router.post("/tasks/{tid}/retry")
async def retry_task(tid: int):
    """重试失败/中断任务（服务重启 interrupted、显存/服务中断 failed 等都按原参数重跑）。"""
    with SessionLocal() as db:
        t = db.get(TaskRecord, tid)
        if not t:
            raise HTTPException(404, "任务不存在")
        if t.status in ("running", "pending"):
            raise HTTPException(400, f"任务状态 {t.status} 不可重试")
        params = json.loads(t.params_json or "{}")
        # 【#384b】角色锚点库按「补缺」语义续跑：原 params 里的 redo=true 是"整批重出"，
        # 续跑沿用它会从第 1 格起把已出好的 8 格全部重画（4 分钟/张）。实测蓝屏打断在 5/6，
        # watchdog 连续两次、每次都想重画 6 张。这里落成 redo=false，生成侧据此跳过已有项。
        if t.type == "character_library" and params.get("redo"):
            params["redo"] = False
            t.params_json = json.dumps(params, ensure_ascii=False)
        # 独占类批量任务（整集/整链级别的编排）不允许两条同时跑：它们都会逐镜写同一批产物，
        # 并行就是互相碾压。典型现场：旧的重链被中断晾了几天，用户又点了「全链重刷」发起新链，
        # 之后回去点旧的「继续」→ 两条链同时改同一集的镜头。
        if t.type in _EXCLUSIVE_TASK_TYPES:
            ep_id = params.get("episode_id")
            dup = None
            for other in db.scalars(select(TaskRecord).where(
                    TaskRecord.type == t.type,
                    TaskRecord.status.in_(("running", "pending", "paused")))).all():
                if other.id == t.id:
                    continue
                if json.loads(other.params_json or "{}").get("episode_id") == ep_id:
                    dup = other
                    break
            if dup:
                raise HTTPException(
                    400, f"该集已有同类任务 #{dup.id} 在跑/排队（{dup.status}），"
                         "先等它跑完或取消它，再继续这条")
        pid = t.project_id or task_queue.infer_project_id(db, params)
        mismatch = task_queue.task_target_error(db, params, pid)
        if mismatch:
            # 残留任务（项目已删/主键已复用）点了「继续」会把产物写进别的项目：
            # 直接拒，让用户回页面重新发起。
            raise HTTPException(409, mismatch)
        # 重链断点续跑（#237）：编排时每镜开跑前会把 resume_idx 落库，
        # 进程被杀/看门狗超时后「继续」从断点镜重来，而不是从 from_idx 把前面几镜重做。
        if t.type == "rechain_from" and params.get("resume_idx"):
            try:
                resume = int(params["resume_idx"])
            except (TypeError, ValueError):
                resume = None
            if resume and resume > int(params.get("from_idx") or 1):
                params["from_idx"] = resume
                t.params_json = json.dumps(params, ensure_ascii=False)
        t.status = "pending"
        t.error = ""
        t.stage = ""
        t.progress = 0.0
        t.finished_at = None
        db.commit()
    at = task_queue.spawn_bg(_run_bg(tid))
    task_queue.register_runner(tid, at)
    return {"task_id": tid, "status": "requeued"}


@router.post("/tasks/{tid}/pause")
def pause_task(tid: int):
    """暂停任务：仅排队中（pending / 等锁）可暂停；GPU 推理中只能取消。"""
    with SessionLocal() as db:
        t = db.get(TaskRecord, tid)
        if not t:
            raise HTTPException(404, "任务不存在")
        if t.status == "pending":
            t.status = "paused"
            db.commit()
        elif t.status == "running" and (task_queue.is_waiting(tid) or (t.stage or "") == ""):
            # 尚在等锁、未进 GPU 推理（排队态）：先落库 paused 再取消协程——
            # 顺序反了会有竞态：CancelledError 收尾读到旧快照 running 会覆写成 cancelled
            db.rollback()
            t.status = "paused"
            t.stage = "等待 GPU 空闲，已暂停"
            db.commit()
            task_queue.cancel_running(tid)
        else:
            raise HTTPException(400, f"任务状态 {t.status} 不支持暂停（推理中的任务只能取消）")
        return {"task_id": tid, "status": t.status}


@router.post("/tasks/{tid}/resume")
async def resume_task(tid: int):
    """继续已暂停的任务（重新排队派发）。"""
    with SessionLocal() as db:
        t = db.get(TaskRecord, tid)
        if not t:
            raise HTTPException(404, "任务不存在")
        if t.status != "paused":
            raise HTTPException(400, f"任务状态 {t.status} 不是暂停态")
        t.status = "pending"
        db.commit()
    at = task_queue.spawn_bg(_run_bg(tid))
    task_queue.register_runner(tid, at)
    return {"task_id": tid, "status": "pending"}


@router.post("/tasks/{tid}/cancel")
def cancel_task(tid: int):
    """取消任务：排队/暂停直接改状态；运行中取消其执行协程（CancelledError 收尾）。"""
    with SessionLocal() as db:
        t = db.get(TaskRecord, tid)
        if not t:
            raise HTTPException(404, "任务不存在")
        if t.status in ("done", "failed", "cancelled", "interrupted"):
            raise HTTPException(400, f"任务已结束（{t.status}），无需取消")
        if t.status in ("pending", "paused"):
            t.status = "cancelled"
            t.error = "手动取消"
            db.commit()
            # 【#360】pending 有两种：真在排队（没有任何协程，改状态即可）和
            # 「已派发、在等 GPU 锁」（run_task 里状态也是 pending）。后一种光改 DB
            # 状态没用——协程拿到锁就照跑，跑完把 status 覆盖成 done，而 error 里
            # 还留着「手动取消」，列表上出现「已完成 + 手动取消」这种自相矛盾的记录
            # （实测 task 2390）。所以这里顺手把执行协程也撤掉。
            task_queue.cancel_running(tid)
            return {"task_id": tid, "status": "cancelled"}
        # running：取消协程，run_task 的 CancelledError 分支负责收尾标 cancelled
        if not task_queue.cancel_running(tid):
            raise HTTPException(400, "任务没有在运行的协程可取消")
        return {"task_id": tid, "status": "cancelling"}


@router.get("/tasks/stream")
async def task_stream():
    q = task_queue.subscribe()

    async def gen():
        try:
            # 重连回放（#79）：页面重开时只靠 SSE 增量推送，正在跑的任务不会出现，
            # 任务栏一直显示"空闲"直到下一个事件。连接建立时先回放
            # 进行中/排队中/暂停的任务快照，前端 onmessage 会自然并入列表。
            with SessionLocal() as db:
                rows = db.scalars(select(TaskRecord).where(
                    TaskRecord.status.in_(("running", "pending", "paused"))
                ).order_by(TaskRecord.id.desc()).limit(30)).all()
            for t in rows:
                yield f"data: {json.dumps({'event': 'task_update', 'task': task_to_dict(t)}, ensure_ascii=False, default=str)}\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except (ConnectionResetError, BrokenPipeError):
            # 前端刷新/切页把 SSE 连接断掉时，下一次写 data 会撞 WinError 10054。
            # 这是正常断连、不是服务端故障；不吞掉的话 uvicorn 每次记 40 行 traceback，
            # 历史上已累积 500+ 条，真正的报错全被这个噪声埋了。
            return
        finally:
            task_queue.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


@router.get("/tasks/{tid}")
def get_task(tid: int):
    """单任务查询（前端按 task_id 精准轮询）。

    2026-11-29 修复：前端原来靠 /tasks?limit=3 列表"猜"自己的任务，
    一旦本任务被后面新入队的任务挤出前 3（批量镜头很容易），列表里就查不到，
    前端永远停在"进行中"、按钮一直灰着；服务重启把它标成 interrupted 时同理。
    """
    with SessionLocal() as db:
        t = db.get(TaskRecord, tid)
        if not t:
            raise HTTPException(404, "任务不存在")
        return task_to_dict(t)


# ---------- P1 剧本：大纲 / 分集 / 拆解 / 精修 ----------

class OutlineIn(BaseModel):
    idea: str
    num_episodes: int = 3
    genre: str = ""


@router.post("/projects/{pid}/outline")
async def generate_outline(pid: int, body: OutlineIn):
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        params = {"project_id": pid, "idea": body.idea,
                  "num_episodes": body.num_episodes, "genre": body.genre}
        t = task_queue.create_task(db, "outline", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


class ContinueOutlineIn(BaseModel):
    idea: str = ""
    add_episodes: int = 10
    genre: str = ""


@router.post("/projects/{pid}/outline/continue")
async def continue_outline(pid: int, body: ContinueOutlineIn):
    """续写分集：保留已有分集，从下一集继续生成 add 集并逐集 AI 写剧本"""
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        params = {"project_id": pid, "idea": body.idea,
                  "add_episodes": body.add_episodes, "genre": body.genre}
        t = task_queue.create_task(db, "continue_outline", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


class EpisodeIn(BaseModel):
    idx: int = 1
    title: str = ""
    outline: str = ""
    script_text: str = ""


@router.post("/projects/{pid}/episodes")
def add_episode(pid: int, body: EpisodeIn):
    with SessionLocal() as db:
        ep = Episode(project_id=pid, idx=body.idx, title=body.title,
                     outline=body.outline, script_text=body.script_text,
                     status="script" if body.script_text else "draft")
        db.add(ep)
        db.commit()
        db.refresh(ep)
        return {"id": ep.id, "idx": ep.idx, "title": ep.title}


@router.get("/projects/{pid}/contract")
def project_contract(pid: int, ep: int | None = None):
    """阶段交付契约自检（#414）。

    把《AI 漫剧工作流》12 个阶段的"给它什么 / 它负责什么 / 最后拿到"变成可跑的判据：
    逐阶段返回 ok / warn / block 与缺失明细，另附 11、12 号要的量化审查
    （镜长分布、对白密度、无台词 3 秒红线）。`ep` 指定时量化只算这一集。
    只读，不改任何数据。
    """
    from .services import stage_contract
    with SessionLocal() as db:
        return stage_contract.report(db, pid, ep)


@router.get("/projects/{pid}/episodes")
def list_episodes(pid: int):
    with SessionLocal() as db:
        rows = db.scalars(select(Episode).where(Episode.project_id == pid)
                          .order_by(Episode.idx)).all()
        return [{"id": e.id, "idx": e.idx, "title": e.title, "outline": e.outline,
                 "script_text": e.script_text, "status": e.status} for e in rows]


class EpisodeUpdate(BaseModel):
    title: str | None = None
    outline: str | None = None
    script_text: str | None = None


@router.put("/episodes/{eid}")
def update_episode(eid: int, body: EpisodeUpdate):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "分集不存在")
        if body.title is not None:
            ep.title = body.title
        if body.outline is not None:
            ep.outline = body.outline
        if body.script_text is not None:
            ep.script_text = body.script_text
            ep.status = "script"
        db.commit()
        return {"id": ep.id, "status": ep.status}


@router.post("/episodes/{eid}/write-script")
async def write_script(eid: int, model: str | None = None, target_seconds: int = 0):
    """写本集剧本。`target_seconds`（#416）：目标成片时长，>0 时把秒数换算成
    场数/可拆镜节拍/字数配额写进 prompt；0 = 沿用旧口径（不传即 0）。"""
    with SessionLocal() as db:
        if not db.get(Episode, eid):
            raise HTTPException(404, "分集不存在")
        t = task_queue.create_task(db, "script", {"episode_id": eid, "model": model,
                                                  "target_seconds": int(target_seconds or 0)})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


@router.post("/episodes/{eid}/breakdown")
async def breakdown(eid: int, model: str | None = None, target_seconds: int = 0,
                    target_shots: int = 0, pace: str = ""):
    """拆解本集。`target_seconds` / `target_shots`（#416）：把目标时长或目标镜数
    下发成每场镜数预算，超产/欠产都由 prompt 侧收口；都不传 = 沿用旧行为。
    `pace`（#426）：`slow` = 慢节奏档（6-8 秒/镜、每分钟 6-10 镜），默认 std 不变。"""
    _pace = (pace or "").strip().lower()
    if _pace not in ("", "std", "slow"):
        raise HTTPException(400, "pace 只支持 std / slow")
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep or not ep.script_text:
            raise HTTPException(400, "分集不存在或剧本正文为空")
        t = task_queue.create_task(db, "breakdown", {"episode_id": eid, "model": model,
                                                     "target_seconds": int(target_seconds or 0),
                                                     "target_shots": int(target_shots or 0),
                                                     "pace": _pace})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


@router.get("/episodes/{eid}/breakdown")
def get_breakdown(eid: int):
    """拆解状态查询（前端轮询依赖）：
    - 本集有 pending/running 的拆解任务 → 如实返回 running（前端继续等待新结果，
      决不能提前返回旧 done，否则"重新拆解"看起来像没反应）；
    - 无进行中任务 → 返回最近 done（known_assets 按当前资产库实时过滤：资产删除后
      「资产库复用 N」自动同步）或最近 failed（展示失败原因）。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        pid = ep.project_id if ep else None
        rows = db.scalars(select(TaskRecord)
                          .where(TaskRecord.type == "breakdown")
                          .order_by(TaskRecord.id.desc())).all()
        mine = [t for t in rows if json.loads(t.params_json or "{}").get("episode_id") == eid]
        # 1) 有进行中的拆解 → running
        active = next((t for t in mine if t.status in ("pending", "running")), None)
        if active is not None:
            return {"task_id": active.id, "status": active.status,
                    "result": {}, "error": ""}
        # 2) 无进行中 → 以**最新一条终态**任务为准。
        #    2026-11-29 修复：旧逻辑"先找最近的 done，找不到才看 failed"，
        #    重拆被服务重启标成 interrupted 时会拿更早的 done 冒充本次结果，
        #    前端立刻显示旧候选、看起来像新拆解成功；最新失败也永远看不到原因。
        #    现在：状态与原因取最新任务，候选结果仍取最近 done（失败不清空已有成果）。
        newest = mine[0] if mine else None
        if newest is None:
            return {"task_id": None, "status": "none", "result": {}, "error": ""}
        done_row = next((t for t in mine if t.status == "done"), None)
        result = json.loads((done_row or newest).result_json or "{}")
        live = {
            "characters": {c.name for c in db.scalars(select(Character).where(Character.project_id == pid))},
            "scenes": {s.name for s in db.scalars(select(Scene).where(Scene.project_id == pid))},
            "props": {p.name for p in db.scalars(select(Prop).where(Prop.project_id == pid))},
        }
        ka = result.get("known_assets") or {}
        ka = {k: [n for n in (ka.get(k) or []) if n in live.get(k, set())]
              for k in ("characters", "scenes", "props")}
        result["known_assets"] = ka
        return {"task_id": newest.id, "status": newest.status,
                "result": result, "error": newest.error}


class RefineIn(BaseModel):
    text: str
    action: str = "polish"       # polish / continue


@router.post("/refine")
async def refine(body: RefineIn):
    with SessionLocal() as db:
        t = task_queue.create_task(db, "refine",
                                   {"text": body.text, "action": body.action})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


# ---------- 候选确认（Jellyfish 范式）：拆解结果 → 正式资产 + 批量生图 ----------

class CandidateList(BaseModel):
    """拆解候选（M2.2 槽位化）：slots 非空时 base_prompt 由代码组装；否则直接用 base_prompt。"""
    name: str
    description: str = ""
    slots: dict = {}
    base_prompt: str = ""
    portrait_mode: str = "sheet"     # 仅角色：sheet=三视图 / single=单人 / board=角色板
    gen_mode: str = "auto"           # 仅角色：auto/compose(A)/board(B)/layout(C)/sheet


class ConfirmIn(BaseModel):
    characters: list[CandidateList] = []
    scenes: list[CandidateList] = []
    props: list[CandidateList] = []
    generate_images: bool = True
    prefer_tier: str | None = None
    # 【#424】资产出完之后顺带补齐衣橱/锚点库（默认关：每角色多烧 5–12 分钟）
    fill_extras: bool = False
    extras_wardrobe: bool = True                 # 补齐范围：衣橱 8 套
    extras_libs: list[str] | None = None         # 补齐范围：锚点库三类，默认全上


def _portrait_dims(mode: str | None) -> tuple[int, int]:
    """【2026-11-27 版式改版】角色资产改为「人物设计图」：3:4 竖版 1024x1360。
    中心竖立绘 + 上下两排细节/表情/分层，横幅装不下（旧 16:9 三视图已废弃）。"""
    return (768, 1024)


# 槽位里属于"分类元数据"、单独存在等于没内容的键。拆解兜底晋升的道具经常只有
# {"category": "core"}——字典非空但主体词/材质/用途全无，组装出来的提示词只剩一个
# 英文名（"rearview mirror" 出成整车、"system list" 出成盔甲），所以判空要穿透它。
_SLOT_META_KEYS = {"category", "etype", "kind", "role"}


def _slots_weak(slots) -> bool:
    """槽位是否"实质为空"：没有 dict、或去掉元数据键后没有任何非空值。"""
    if not isinstance(slots, dict) or not slots:
        return True
    for k, v in slots.items():
        if k in _SLOT_META_KEYS:
            continue
        if isinstance(v, str):
            if v.strip():
                return False
        elif v not in (None, "", [], {}):
            return False
    return True


@router.post("/projects/{pid}/confirm-candidates")
async def confirm_candidates(pid: int, body: ConfirmIn):
    """确认拆解候选：槽位 → 代码组装提示词 → 写入资产表 → 可选批量生图（串行队列）。
    跨集脸不变原则：同名同类型资产已存在时跳过（角色脸部锁定，服饰变化走角色板变体）。"""
    created: dict = {"character_ids": [], "scene_ids": [], "prop_ids": [],
                     "task_ids": [], "skipped_dup": [], "filled_slots": [],
                     "skipped_empty": [], "aliases": []}
    with SessionLocal() as db:
        project = db.get(Project, pid)
        if not project:
            raise HTTPException(404, "项目不存在")
        preset = project.style_preset
        lifelike = bool(project.lifelike)
        lifelike_full = bool(getattr(project, "lifelike_full", 0))
        auto_polish = bool(project.auto_polish)

        def _dup_row(table, name):
            return db.scalars(select(table).where(table.project_id == pid,
                                                 table.name == name)).first()

        def _row_slots_empty(row) -> bool:
            """占位行判定：看 prompt_json 槽位，而不是 base_prompt。

            【2026-12-19 P17 现场】建行时槽位缺失会走名字兜底（`_fb`），base_prompt
            因此永远非空。老代码用 `not row.base_prompt` 判"占位"，于是兜底行永远
            判不成占位：第二次确认即使补到了完整槽位也会落进 `skipped_dup` 的 else
            分支 continue 掉，道具/场景/角色停在只有名字的提示词上，出图只能是
            "一张有个名字的图"。判槽位才是真判据。
            """
            try:
                return not (json.loads(getattr(row, "prompt_json", "") or "{}") or {})
            except Exception:
                return True

        def _rename_prop_in_shots(_db, _pid, old, new):
            """道具改名后同步所有分镜的 props_json 引用（props_json = ["系统名单", ...]）。"""
            rows = _db.scalars(select(Shot).where(Shot.project_id == _pid)).all()
            hit = 0
            for sh in rows:
                raw = (sh.props_json or "").strip()
                if not raw or old not in raw:
                    continue
                try:
                    arr = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(arr, list):
                    continue
                changed = False
                out = []
                for it in arr:
                    if isinstance(it, str) and it == old:
                        out.append(new)
                        changed = True
                    elif isinstance(it, dict) and it.get("name") == old:
                        it = dict(it, name=new)
                        out.append(it)
                        changed = True
                    else:
                        out.append(it)
                if changed:
                    sh.props_json = json.dumps(out, ensure_ascii=False)
                    hit += 1
            if hit:
                _db.commit()
            return hit

        # ---------- 前置：空槽位候选先做一次批量「设计补全」 ----------
        # 拆解兜底晋升的实体只有名字（"剧本新角色（拆解自动发现，需补全槽位）"），
        # 槽位为空 → base_prompt 为空 → 生成守卫直接拒绝，整批任务 failed。
        # 所以在建资产/派任务之前，用一次 LLM 调用把它们补成可渲染的设计。
        missing = []
        for etype, lst in (("character", body.characters), ("scene", body.scenes),
                           ("prop", body.props)):
            for c in lst:
                if _slots_weak(c.slots):
                    missing.append({"entity_type": etype, "name": c.name,
                                    "description": c.description})
        filled: dict = {}
        if missing:
            # 注意：补全与「是否生图」无关——建资产就需要 base_prompt（资产页随时可渲染），
            # 而且不补全的占位实体永远渲染失败。
            # 分批调用：单次 LLM 出太多实体会被截断/漏项（实测 11 个候选时后两个静默丢失），
            # 每批 6 个、逐批合并。
            # 【#193】原来这里是裸 await：本机 4B 模型单批能干到 5~10 分钟，
            # 这个端点就整个挂在那里（前端 axios 早就超时、用户看到"确认失败"，
            # 而服务端其实还在跑）。现在每批给硬上限，超时就用名字兜底
            # 主体词（`_fb`），宁可设计图糙一点，也不能让"确认候选"这一步卡死。
            # 【#321 P17 现场】90s/6 个在纯 CPU 推理下必然超时：10 个候选里
            # 第一批（2 角色 + 4 场景）整批丢光，只有道具批赶上。CPU 模式
            # （ollama_num_gpu=0）把批缩到 3 个、单批放宽到 240s；有 GPU 时维持原值。
            try:
                from . import settings as _settings
                _cpu = str(_settings.get("server", "ollama_num_gpu", "") or "").strip() == "0"
            except Exception:
                _cpu = False
            _bs = 3 if _cpu else 6
            _to = 240 if _cpu else 90
            for i in range(0, len(missing), _bs):
                try:
                    got = await asyncio.wait_for(
                        script_service.prefill_candidates_batch(
                            db, pid, missing[i:i + _bs],
                            genre=getattr(project, "genre", "") or "",
                            style_hint=preset),
                        timeout=_to)
                except asyncio.TimeoutError:
                    print(f"[#193] 槽位补全超时（{_to}s，第 {i // _bs + 1} 批），"
                          f"{len(missing[i:i + _bs])} 个实体走名字兜底", flush=True)
                    got = {}
                except Exception as e:
                    print(f"[#193] 槽位补全失败：{type(e).__name__}: {e}", flush=True)
                    got = {}
                if got:
                    filled.update(got)
            created["filled_slots"] = [f"{t}:{n}" for (t, n) in filled.keys()]
            lost = [f"{m['entity_type']}:{m['name']}" for m in missing
                    if (m["entity_type"], m["name"]) not in filled]
            if lost:
                created["slots_missing"] = lost

        def _fb(name: str, desc: str) -> str:
            """兜底主体词：占位描述不进提示词，只留名字（Qwen-Image 吃中文）。"""
            d = (desc or "").strip()
            if not d or "拆解自动发现" in d or "需补全槽位" in d:
                return name
            return f"{name}，{d}"[:60]

        # 【#363】配饰证据：人物描述 + 全剧剧本原文。补全模型会自己给角色"送"项链/手表，
        # 这些词一旦进 base_prompt 就会出现在每一帧里（见 sanitize_asset_slots 注释）。
        _ev_box: dict = {}

        def _ev_text() -> str:
            if "v" not in _ev_box:
                try:
                    _eps = db.scalars(
                        select(Episode).where(Episode.project_id == pid)).all()
                    _ev_box["v"] = " ".join((e.script_text or "") for e in _eps)
                except Exception:
                    _ev_box["v"] = ""
            return _ev_box["v"]

        _scene_names = [x.name for x in (body.scenes or [])]

        def _slots_for(etype: str, c: CandidateList) -> dict:
            _ev = (c.description or "") + " " + _ev_text() if etype == "character" else ""

            def _fin(v: dict) -> dict:
                # 【#363 P24】分景（画室地面/画室角落…）必须绑回母场景，
                # 否则补全模型每个分景当独立地点写，出图变成"室外工地/别处房间"。
                if etype == "scene":
                    script_service.link_sub_scenes([(c.name, v)], _scene_names)
                # 【#388-S 用户拍板】兽形角色入库就写成人形兽人（三视图是站姿三格版式）
                if etype == "character":
                    try:
                        from .style_presets import humanize_beast_slots
                        v = humanize_beast_slots(v)
                    except Exception:
                        pass
                return v

            if not _slots_weak(c.slots):
                # 前端可能把上一次（未清洗）的槽位直接传回来：入库前统一过一遍
                # 清洗（角色只留中性表情/站姿、道具纸面不留可读文字）
                return _fin(script_service.sanitize_asset_slots(etype, c.slots, evidence=_ev))
            got = filled.get((etype, c.name), {}) or {}
            # 批量补全漏项时，退回原槽位里的非空字段（category 之类）不至于丢，
            # 主体词由调用方 fallback_subject 兜底
            if got:
                # #182：**category 不许被补全降级**。拆解把「纸质名单」判成 core
                # （它推动剧情：名单上少了个人），补全的 LLM 却按"一张纸"给了 ambient，
                # 于是资产卡上显示成环境陈设。核心/连接道具的叙事地位由拆解决定，
                # 补全只负责外观。
                merged = dict(got)
                src_cat = str((c.slots or {}).get("category") or "").strip().lower()
                if src_cat in ("core", "bond"):
                    merged["category"] = src_cat
                return _fin(script_service.sanitize_asset_slots(etype, merged, evidence=_ev))
            return _fin(script_service.sanitize_asset_slots(
                etype, c.slots if isinstance(c.slots, dict) else {}, evidence=_ev))

        def _sync_desc(etype: str, row, slots: dict) -> None:
            """槽位补全成功后，把资产卡上的占位描述换成可读摘要。

            占位文案「剧本新角色（拆解自动发现，需补全槽位）」在槽位其实已经补全
            之后仍留在卡片上（2026-12-11 冒烟 P10 现场：两张角色卡都写着"需补全槽位"，
            用户会以为补全失败了）。这里只改占位文案，用户手写过的描述一律不动。

            【#422】槽位名单与拼接逻辑收到 `script_service.asset_desc_from_slots`：
            原来这里内联的五项白名单把 skin / face_detail / headdress / aura 全部漏掉，
            卡面上永远看不到"肤/五官/发冠"，是 #419 的遗留。
            """
            d = (row.description or "").strip()
            if d and "需补全槽位" not in d and "拆解自动发现" not in d:
                return
            desc = script_service.asset_desc_from_slots(etype, slots)
            if desc:
                row.description = desc

        # ---------- 别名归并：同一个人不许建两张脸 ----------
        # 【#359】P23 现场：人物表写「镇魔司少将」，剧本对白头写「少将:(傲慢)」，
        # 拆解把两条都当候选报上来 → 资产库出现"镇魔司少将"和"少将"两个角色、
        # 两套服装（一银甲一灰袍），分镜里同一个人换了两次皮。
        # 名字是简称/全称关系时按已有资产归并，并把分镜里的旧名改成正式名。
        def _alias_map(table, names: list[str]) -> dict:
            exist = db.scalars(select(table).where(table.project_id == pid)).all()
            amap: dict = {}
            for nm in names:
                nm = (nm or "").strip()
                if len(nm) < 2 or any(r.name == nm for r in exist):
                    continue
                for r in exist:
                    rn = (r.name or "").strip()
                    if len(rn) >= 2 and (nm in rn or rn in nm):
                        amap[nm] = r
                        break
            return amap

        char_alias = _alias_map(Character, [c.name for c in body.characters])
        if char_alias:
            rev = {k: v.name for k, v in char_alias.items()}
            for sh in db.scalars(select(Shot).where(Shot.project_id == pid)).all():
                raw = (sh.characters_json or "").strip()
                if not raw or not any(k in raw for k in rev):
                    continue
                try:
                    arr = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(arr, list):
                    continue
                out2 = [rev.get(x, x) if isinstance(x, str) else x for x in arr]
                if out2 != arr:
                    sh.characters_json = json.dumps(out2, ensure_ascii=False)
            db.commit()

        for c in body.characters:
            if c.name in char_alias:
                created["aliases"].append(f"{c.name}→{char_alias[c.name].name}")
                continue
            slots = _slots_for("character", c)
            row = _dup_row(Character, c.name)
            if row is not None:
                # 同名已存在：脸不变原则不重建；但此前是空提示词占位（拆解自动发现）时，
                # 这次补到的槽位必须回填——否则它永远渲染失败、用户永远修不好。
                if _row_slots_empty(row) and slots:
                    row.prompt_json = json.dumps(slots, ensure_ascii=False)
                    # slots 有值时 fallback 不会被使用（组装器内部判断），无需分支
                    row.base_prompt = assemble_character_design_prompt(
                        slots, preset, lifelike,
                        fallback_subject=_fb(c.name, c.description),
                        beauty=_blev(project))
                    # 音色纠偏：这行当初是拆解自动发现的占位（描述里没有任何性别词），
                    # 旧逻辑男女都落男声（P9 林晚被锁成云希男声）。现在 identity 到手了，
                    # 判出性别与现锁音色相反就换成同性别空闲音色。
                    _fixed = voice_service.reconcile_voice(
                        db, pid, row, f"{c.description} {slots.get('identity', '')}")
                    if _fixed:
                        created.setdefault("voice_fixed", []).append(f"{c.name}→{_fixed}")
                    _sync_desc("character", row, slots)
                    db.commit()
                    created["filled_slots"].append(f"character:{c.name}(回填)")
                elif (row.base_prompt or "").strip():
                    # 【#359】形态冲突上报：剧本明写非人（蛇妖/兽形/灵体），已有角色卡
                    # 却是人形美女（P23 墨瞳 = succubus + 白纱裙 + 高跟凉鞋）时，
                    # 这张卡的动作根本演不出来（盘肩/毒牙咬妖）。不在确认环节擅自重铸
                    # （脸不变原则），但必须报出来，让调用方用 rebuild-slots 定点重做。
                    _hint = script_service._nonhuman_form_hint(
                        c.name, script_service._entity_script_excerpt(db, pid, c.name, 12),
                        others=[r.name for r in db.scalars(
                            select(Character).where(Character.project_id == pid)).all()])
                    _cur = json.dumps(json.loads(row.prompt_json or "{}"), ensure_ascii=False)
                    if _hint and not any(w in _cur for w in (
                            "snake", "serpent", "scaled", "demon", "beast", "spirit",
                            "ghost", "skeleton", "puppet", "monster", "non-human",
                            "妖", "蛇", "兽", "鳞", "灵体", "魂", "骷髅")):
                        created.setdefault("form_conflict", []).append(f"character:{c.name}")
                    created["skipped_dup"].append(f"角色:{c.name}")
                    continue
            else:
                # 【2026-11-27 版式改版】角色 = 人物设计图（中心立绘+环绕细节+手写标注），
                # 不再三视图；用短版组装器把版式压进 SDXL 的单个 77-token 块。
                # 槽位仍空时用名字作兜底主体词（Qwen-Image 吃中文），
                # 宁可出一张可用的设计图，也不派一个必失败的空提示词任务。
                prompt = assemble_character_design_prompt(
                    slots, preset, lifelike,
                    fallback_subject=_fb(c.name, c.description),
                    beauty=_blev(project))
                row = Character(project_id=pid, name=c.name, description=c.description,
                                base_prompt=c.base_prompt or prompt,
                                prompt_json=json.dumps(slots, ensure_ascii=False),
                                portrait_mode="sheet",
                                gen_mode=c.gen_mode or "auto")
                # 音色跨集锁定：新角色自动分配未占用音色；同名角色已被 _dup_row 复用（继承已锁音色）
                _desc = f"{c.description} {slots.get('identity', '')}"
                row.voice = voice_service.pick_free_voice(db, pid, _desc) or ""
                _sync_desc("character", row, slots)
                db.add(row)
                db.commit()
                db.refresh(row)
            created["character_ids"].append(row.id)
        for s in body.scenes:
            sname = script_service.norm_scene_name(s.name) or s.name
            slots = _slots_for("scene", s)
            row = _dup_row(Scene, sname)
            if row is not None:
                if _row_slots_empty(row) and slots:
                    row.prompt_json = json.dumps(slots, ensure_ascii=False)
                    row.base_prompt = assemble_scene_prompt(
                        slots, preset, lifelike, fallback_subject=sname)
                    _sync_desc("scene", row, slots)
                    db.commit()
                    created["filled_slots"].append(f"scene:{sname}(回填)")
                else:
                    created["skipped_dup"].append(f"场景:{sname}")
                    continue
            else:
                # LLM 漏 space 槽位时回退场景名，保证提示词永远有空间主体词
                row = Scene(project_id=pid, name=sname, description=s.description,
                            base_prompt=s.base_prompt or assemble_scene_prompt(
                                slots, preset, lifelike, fallback_subject=sname),
                            prompt_json=json.dumps(slots, ensure_ascii=False))
                _sync_desc("scene", row, slots)
                db.add(row)
                db.commit()
                db.refresh(row)
            created["scene_ids"].append(row.id)
        # 【#388-W】名单类纸面（排班表/名单）要有人名：本项目角色名优先（剧本里的人，
        # 不算编造），再退到库里已有的角色。以前这里传不出名单，纸上只有一列「—」。
        _cast_names: list[str] = [c.name for c in body.characters if getattr(c, "name", "")]
        try:
            _cast_names += [c.name for c in db.query(Character)
                            .filter(Character.project_id == pid).all() if c.name]
        except Exception:
            pass
        _cast_names = list(dict.fromkeys([n for n in _cast_names if n]))
        for p in body.props:
            # 先按原（英文）名取槽位：`_slots_for` 的补全结果按 (类型, 名字) 索引，
            # 名字改掉之后再去取会取不到，把刚补全的设计丢掉。
            slots = _slots_for("prop", p)
            # 【2026-12-08】道具名必须中文：拆镜 LLM 给的是英文 slug（system_list /
            # bus_ticket / bloody_knife），前端卡片、设计板标题、分镜卡三处都会显示它。
            # 之前只在设计板标题上过了一层 `cn_name`，卡片名仍是 slug，用户看到的就是
            # "道具资产又回到英文了"。这里落库前就转成中文，并把项目内所有镜头的
            # props_json 引用一起改掉，否则名字一改分镜就找不到资产。
            disp = p.name
            try:
                from .services.design_board import cn_name as _cn_name
                disp = await _cn_name(p.name, f"{slots.get('subject') or ''}；{slots.get('purpose') or ''}")
            except Exception:
                disp = p.name
            slot_name = p.name
            p.name = disp
            # 纸类道具：入库前就把"纸上印什么"定死（中文），别再让下游看到空白纸
            try:
                from .services.design_board import ensure_paper_slots
                slots = ensure_paper_slots(p.name, slots, _cast_names)
            except Exception:
                pass
            row = _dup_row(Prop, p.name)
            if row is not None:
                if _row_slots_empty(row) and slots:
                    row.prompt_json = json.dumps(slots, ensure_ascii=False)
                    row.base_prompt = assemble_prop_prompt(
                        slots, preset, lifelike, fallback_subject=p.name)
                    _sync_desc("prop", row, slots)
                    db.commit()
                    created["filled_slots"].append(f"prop:{p.name}(回填)")
                else:
                    created["skipped_dup"].append(f"道具:{p.name}")
                    continue
            else:
                # LLM 漏 subject 槽位时回退道具名，保证提示词永远有物品本体词
                row = Prop(project_id=pid, name=p.name, description=p.description,
                           base_prompt=p.base_prompt or assemble_prop_prompt(
                               slots, preset, lifelike, fallback_subject=p.name),
                           prompt_json=json.dumps(slots, ensure_ascii=False))
                _sync_desc("prop", row, slots)
                db.add(row)
                db.commit()
                db.refresh(row)
            created["prop_ids"].append(row.id)
            if slot_name != p.name:
                # 镜头里的旧引用同步成中文名（props_json 是 name 直连，不改就断链）
                _rename_prop_in_shots(db, pid, slot_name, p.name)

        # 【#321】槽位仍然空着的实体：自动排一个 rebuild_slots 任务自愈。
        # 之前只能靠用户逐个点「重建槽位」（冒烟时没人点，资产永远停在名字版）。
        # 这些 id 同时进 _slot_defer：本次不派资产出图任务，等槽位落地再重出。
        _slot_defer: set = set()
        for etype, ids, table in (("character", created["character_ids"], Character),
                                  ("scene", created["scene_ids"], Scene),
                                  ("prop", created["prop_ids"], Prop)):
            for eid in ids:
                row = db.get(table, eid)
                if row is None or not _row_slots_empty(row):
                    continue
                _slot_defer.add(eid)
                _t = task_queue.create_task(db, "rebuild_slots", {
                    "entity_type": etype, "entity_id": eid, "project_id": pid,
                    "name": getattr(row, "name", "") or "",
                    "description": getattr(row, "description", "") or ""})
                created["task_ids"].append(_t.id)
                created.setdefault("slot_task_ids", []).append(_t.id)
                created.setdefault("slot_pending", []).append(
                    f"{etype}:{getattr(row, 'name', '')}")

        if body.generate_images:
            jobs = ([("portrait", "character", i) for i in created["character_ids"]]
                    + [("scene", "scene", i) for i in created["scene_ids"]]
                    + [("prop", "prop", i) for i in created["prop_ids"]])
            for role, etype, eid in jobs:
                table = {"character": Character, "scene": Scene, "prop": Prop}[etype]
                entity = db.get(table, eid)
                # 最后一道闸：提示词仍为空就不派任务（不再制造"必失败"的红色任务）
                if not (entity.base_prompt or "").strip():
                    created["skipped_empty"].append(f"{etype}:{entity.name}")
                    continue
                # 【#321】槽位还是空的（只有名字兜底）：先排队补槽位，这次不烧 GPU。
                # 名字兜底出来的图与角色/场景设计对不上，重出成本远高于等一次 LLM。
                if _row_slots_empty(entity) and eid in _slot_defer:
                    created.setdefault("deferred_images", []).append(f"{etype}:{entity.name}")
                    continue
                if etype == "character":
                    width, height = _portrait_dims(entity.portrait_mode)
                    type_, params = _character_task_params(db, pid, entity, preset,
                                                           lifelike, lifelike_full,
                                                           auto_polish, body.prefer_tier,
                                                           width, height)
                else:
                    from .aspect import asset_dims
                    width, height = asset_dims(getattr(project_row, "aspect_ratio", None)
                                               if (project_row := db.get(Project, pid)) else None)
                    type_ = "asset"
                    # 【2026-12-13 冒烟现场】场景/道具的槽位、名字、描述必须一起带进任务：
                    # 设计图已改为「分格出图 + 程序拼版」，拼版要 space/subject 槽位；只传
                    # base_prompt 时 generate_asset 补不出最小槽位，直接报"连名字都没有"
                    # （P11 的 scene #9 / prop #16 #17 三连失败就是这个）。与 /regenerate
                    # 通道（约 L2490）保持同一份参数契约。
                    try:
                        _slots = json.loads(entity.prompt_json or "{}")
                    except Exception:
                        _slots = {}
                    if not isinstance(_slots, dict):
                        _slots = {}
                    params = {"project_id": pid, "role": role, "entity_type": etype,
                              "entity_id": eid, "base_prompt": entity.base_prompt,
                              "slots": _slots,
                              "entity_name": getattr(entity, "name", "") or "",
                              "description": getattr(entity, "description", "") or "",
                              "design_sheet": True,
                              "prefer_tier": body.prefer_tier,
                              "width": width, "height": height,
                              "auto_polish": auto_polish,
                              "style_preset": preset}
                    if etype == "prop":
                        params["prop_slots"] = _slots
                        try:
                            from .text_prop import surface_text
                            _st = surface_text(params["entity_name"], _slots)
                            if _st:
                                params["surface_text"] = _st
                        except Exception:
                            pass
                t = task_queue.create_task(db, type_, params)
                created["task_ids"].append(t.id)
    # 全部入队后再统一启动（heavy 锁保证串行）
    for tid in created["task_ids"]:
        task_queue.spawn_bg(_run_bg(tid))
    # 【#424】「顺带补齐衣橱 / 锚点库」——必须排在资产任务之后入队：
    # 衣橱/锚点库要读刚出好的正面全身立绘 + 脸锁，而此刻它们还在队列里；
    # 任务按入队顺序抢 GPU 串行锁，所以这一条天然在资产图出完之后才跑。
    if body.fill_extras and created["character_ids"]:
        with SessionLocal() as dbx:
            # 【#424 修】不能写 `or [三类]`：前端"一个都不勾（只补衣橱）"传的是 []，
            # 用 `or` 会被当成没传 → 反而三类全补，白烧 9–12 分钟/角色。
            _want = body.extras_libs if body.extras_libs is not None else ["action", "expression", "accessory"]
            _libs = [x for x in _want if x in ("action", "expression", "accessory")]
            _ex = task_queue.create_task(dbx, "asset_extras", {
                "project_id": pid,
                "character_ids": list(created["character_ids"]),
                "wardrobe": bool(body.extras_wardrobe),
                "libs": _libs,
            })
            dbx.commit()
            created["extras_task_id"] = _ex.id
        print(f"[#424] 顺带补齐已排队：task {created['extras_task_id']}，"
              f"角色 {len(created['character_ids'])} 个，衣橱={body.extras_wardrobe}，锚点={_libs}",
              flush=True)
        task_queue.spawn_bg(_run_bg(created["extras_task_id"]))
    # 【#306 现场·写实玄幻 P14】资产入库后必须重算一遍分镜提示词。
    # 拆解发生在资产之前，`shots.image_prompt` 组装时 chars/props/scenes 三张字典
    # 还是空的 → 提示词里没有服装、没有道具外观、没有场景短句，只剩「动作 + 肤色 +
    # 风格」。实测后果：31 镜全省略服装（7 镜身份判错：上衣要灰出黑长袍、下装要黑
    # 出灰紧身裤）、4 镜道具整件消失（要长剑/油灯，画面没有）、远景没有环境锚而退成中景。
    # 以前只能手动点 rebuild-prompts，冒烟时没人点，整集提示词一直是残的。
    try:
        with SessionLocal() as db2:
            eps = db2.scalars(select(Episode).where(Episode.project_id == pid)).all()
            _n = 0
            for _ep in eps:
                _n += script_service.reassemble_episode_prompts(
                    db2, _ep.id, pid, preset, lifelike, lifelike_full) or 0
        created["prompts_rebuilt"] = _n
    except Exception as e:            # 提示词重算失败不能把资产入库整个拖垮
        print(f"[#306] 资产入库后重算提示词失败：{type(e).__name__}: {e}", flush=True)
    return created


# ---------- 候选暂存区（跨集资产复用 / 脸不变原则） ----------

class StashItem(BaseModel):
    entity_type: str                     # character / scene / prop
    name: str
    description: str = ""
    slots: dict = {}
    portrait_mode: str = "sheet"


class StashIn(BaseModel):
    episode_id: int | None = None
    items: list[StashItem] = []


@router.post("/projects/{pid}/stash")
def stash_candidates(pid: int, body: StashIn):
    """拆解候选 → 暂存区（本集不确认，留给后续集或剧本变化后处理）。"""
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        ids = []
        for it in body.items:
            # 【硬性要求】角色候选一律三视图：portrait_mode 入库前归一 sheet
            row = StashCandidate(project_id=pid, episode_id=body.episode_id,
                                 entity_type=it.entity_type, name=it.name,
                                 description=it.description,
                                 slots_json=json.dumps(it.slots, ensure_ascii=False),
                                 portrait_mode="sheet" if it.entity_type == "character"
                                 else it.portrait_mode)
            db.add(row)
            db.commit()
            db.refresh(row)
            ids.append(row.id)
        return {"stashed": len(ids), "ids": ids}


@router.get("/projects/{pid}/stash")
def list_stash(pid: int):
    with SessionLocal() as db:
        rows = db.scalars(select(StashCandidate)
                          .where(StashCandidate.project_id == pid)
                          .order_by(StashCandidate.id.desc())).all()
        return [{"id": r.id, "entity_type": r.entity_type, "name": r.name,
                 "description": r.description,
                 "slots": json.loads(r.slots_json or "{}"),
                 "portrait_mode": r.portrait_mode,
                 "episode_id": r.episode_id, "created_at": str(r.created_at)}
                for r in rows]


@router.delete("/stash/{sid}")
def delete_stash(sid: int):
    with SessionLocal() as db:
        row = db.get(StashCandidate, sid)
        if not row:
            raise HTTPException(404, "暂存候选不存在")
        db.delete(row)
        db.commit()
        return {"deleted": sid}


class StashConfirmIn(BaseModel):
    ids: list[int]
    generate_images: bool = True
    prefer_tier: str | None = None


@router.post("/projects/{pid}/stash/confirm")
async def stash_confirm(pid: int, body: StashConfirmIn):
    """暂存区候选 → 正式资产（复用 confirm 逻辑；同名跳过=脸不变原则）。"""
    with SessionLocal() as db:
        rows = [db.get(StashCandidate, i) for i in body.ids]
        rows = [r for r in rows if r and r.project_id == pid]
        payload = ConfirmIn(
            characters=[CandidateList(
                name=r.name, description=r.description,
                slots=json.loads(r.slots_json or "{}"), portrait_mode=r.portrait_mode)
                for r in rows if r.entity_type == "character"],
            scenes=[CandidateList(name=r.name, description=r.description,
                                  slots=json.loads(r.slots_json or "{}"))
                    for r in rows if r.entity_type == "scene"],
            props=[CandidateList(name=r.name, description=r.description,
                                 slots=json.loads(r.slots_json or "{}"))
                   for r in rows if r.entity_type == "prop"],
            generate_images=body.generate_images, prefer_tier=body.prefer_tier)
        for r in rows:   # 已入库的暂存项移除
            db.delete(r)
        db.commit()
    result = await confirm_candidates(pid, payload)
    return result


# ---------- 项目资产总览 ----------

@router.get("/projects/{pid}/assets")
def project_assets(pid: int):
    from .services import project_scope
    with SessionLocal() as db:
        chars = db.scalars(select(Character).where(Character.project_id == pid)).all()
        scenes = db.scalars(select(Scene).where(Scene.project_id == pid)).all()
        props = db.scalars(select(Prop).where(Prop.project_id == pid)).all()
        imgs = db.scalars(select(AssetImage).where(AssetImage.project_id == pid)).all()
        img_by_entity: dict = {}
        for i in imgs:
            meta = json.loads(i.meta_json or "{}")
            key = (meta.get("entity_type"), meta.get("entity_id"), i.kind)
            img_by_entity.setdefault(key, []).append(i)
        def _render_count(rows):
            """真实渲染次数（不把复用/衍生物计进去）：
            - refined_from/upscaled_from/from_reference = 微调/超分/重绘衍生图，不计
            - compose 拼版（sheet+face_ref 同 seed）= 一次渲染，按 seed 去重
            - 普通渲染一图一次；新数据有 render_session 标记，按标记去重
            """
            sessions = set()
            for i in rows:
                meta = json.loads(i.meta_json or "{}")
                if any(k in meta for k in ("refined_from", "upscaled_from", "from_reference")):
                    continue
                if meta.get("render_session"):
                    sessions.add(meta["render_session"])
                elif meta.get("compose"):
                    sessions.add(f"compose:{meta.get('seed')}")
                else:
                    sessions.add(f"img:{i.id}")
            return len(sessions)
        return {
            "characters": [{"id": c.id, "name": c.name, "description": c.description,
                            "base_prompt": c.base_prompt,
                            "slots": json.loads(c.prompt_json or "{}"),
                            "portrait_mode": c.portrait_mode,
                            "has_prompt": bool((c.base_prompt or "").strip()) or bool(json.loads(c.prompt_json or "{}")),
                            "image_ids": [i.id for i in img_by_entity.get(("character", c.id, "base_look"), [])],
                            # 取 id 最大的那条：同一角色跑过多版白模时，最新版本才是用户点开想看的那个
                            # （早期按 img_by_entity 原顺序取 next，拿到的是 786 那颗头肩错误版）。
                            "white_mesh_id": next((i.id for i in sorted(img_by_entity.get(("character", c.id, "white_mesh"), []), key=lambda x: x.id, reverse=True)
                                                   if not json.loads(i.meta_json or "{}").get("body_base")
                                                   and not json.loads(i.meta_json or "{}").get("layered_mesh")
                                                   and not json.loads(i.meta_json or "{}").get("blender_rigged")), None),
                            # SAM3D 素体已下线：body_mesh_id 恒为 None，前端入口一并移除。
                            # 保留字段是为了不让旧前端崩（读到 None 即走空态）。
                            "body_mesh_id": None,
                            "layered_mesh_id": next((i.id for i in sorted(img_by_entity.get(("character", c.id, "white_mesh"), []), key=lambda x: x.id, reverse=True)
                                                   if json.loads(i.meta_json or "{}").get("layered_mesh")), None),
                            "blender_mesh_id": next((i.id for i in sorted(img_by_entity.get(("character", c.id, "white_mesh"), []), key=lambda x: x.id, reverse=True)
                                                   if json.loads(i.meta_json or "{}").get("blender_rigged")
                                                   and not json.loads(i.meta_json or "{}").get("mpfb_body")), None),
                            "mpfb_mesh_id": next((i.id for i in sorted(img_by_entity.get(("character", c.id, "white_mesh"), []), key=lambda x: x.id, reverse=True)
                                                   if json.loads(i.meta_json or "{}").get("mpfb_body")), None),
                            "render_count": _render_count(img_by_entity.get(("character", c.id, "base_look"), [])),
                            # 【#422】角色锚点 = face_lock_path（分镜参考优先级最高那档）
                            "anchor_path": (getattr(c, "face_lock_path", "") or ""),
                            "anchor_image_id": next((i.id for i in imgs
                                                     if i.file_path == (getattr(c, "face_lock_path", "") or "")),
                                                    None),
                            "upload_ids": [i.id for i in imgs
                                           if i.kind == "char_upload"
                                           or (json.loads(i.meta_json or "{}").get("entity_type") == "character"
                                               and int(json.loads(i.meta_json or "{}").get("entity_id") or 0) == c.id
                                               and json.loads(i.meta_json or "{}").get("manual_upload"))]}
                           for c in chars],
            "scenes": [{"id": s.id, "name": s.name, "description": s.description,
                        "base_prompt": s.base_prompt,
                        "slots": json.loads(s.prompt_json or "{}"),
                        "has_prompt": bool((s.base_prompt or "").strip()) or bool(json.loads(s.prompt_json or "{}")),
                        # #187：锚图若指向别的项目目录，出口就置空（不给前端一个别人的地址）
                        "anchor_path": ("" if project_scope.owns_path(pid, getattr(s, "anchor_path", "") or "") is False
                                        else (getattr(s, "anchor_path", "") or "")),
                        "anchor_image_id": next((i.id for i in imgs
                                                 if i.file_path == getattr(s, "anchor_path", "")), None),
                        "image_ids": [i.id for i in img_by_entity.get(("scene", s.id, "scene"), [])],
                        "cover_image_id": _cover_image_id(img_by_entity.get(("scene", s.id, "scene"), [])),
                        # 【#422】手动上传的场景设计图（可一键设为锚点）
                        "upload_ids": [i.id for i in imgs
                                       if i.kind == "scene_upload"
                                       or (json.loads(i.meta_json or "{}").get("entity_type") == "scene"
                                           and int(json.loads(i.meta_json or "{}").get("entity_id") or 0) == s.id
                                           and json.loads(i.meta_json or "{}").get("manual_upload"))],
                        # 同一物理空间的机位组（同组共享外观锚 + 同 seed + 同锚图）
                        "set_key": getattr(s, "set_key", "") or "",
                        "set_canon": getattr(s, "set_canon", "") or "",
                        "render_count": _render_count(img_by_entity.get(("scene", s.id, "scene"), []))}
                       for s in scenes],
            "props": [{"id": p.id, "name": p.name, "description": p.description,
                       "base_prompt": p.base_prompt,
                       "slots": json.loads(p.prompt_json or "{}"),
                       "has_prompt": bool((p.base_prompt or "").strip()) or bool(json.loads(p.prompt_json or "{}")),
                       "image_ids": [i.id for i in img_by_entity.get(("prop", p.id, "prop"), [])],
                       "cover_image_id": _cover_image_id(img_by_entity.get(("prop", p.id, "prop"), [])),
                       # 【#422】道具锚点（手动上传/指定的设计图），空=按命名约定自动取 main 图
                       "anchor_path": getattr(p, "anchor_path", "") or "",
                       "anchor_image_id": next((i.id for i in imgs
                                                if i.file_path == (getattr(p, "anchor_path", "") or "")),
                                               None),
                       "upload_ids": [i.id for i in imgs
                                      if i.kind == "prop_upload"
                                      or (json.loads(i.meta_json or "{}").get("entity_type") == "prop"
                                          and int(json.loads(i.meta_json or "{}").get("entity_id") or 0) == p.id
                                          and json.loads(i.meta_json or "{}").get("manual_upload"))],
                       "render_count": _render_count(img_by_entity.get(("prop", p.id, "prop"), []))}
                      for p in props],
            "total_images": len(imgs),
        }


# ---------- #422 手动上传设计图 + 手动锚点 ----------
# 用户口径：「三类资产要能自己上传角色/场景/道具设计图，并把这些上传的图手动设成锚点，
# 作为后面分镜生成的参考」。锚点不新造机制，接的都是分镜链路**已经在读**的字段：
#   角色 → characters.face_lock_path（`_char_ref_paths` 里优先级最高的一档）
#   场景 → scenes.anchor_path（首帧 init + 环境锁）
#   道具 → props.anchor_path（#422 新增列，`_prop_anchor / _prop_main_ref / _prop_init_image` 优先读）
_UPLOAD_KIND = {"character": "char_upload", "scene": "scene_upload", "prop": "prop_upload"}
_UPLOAD_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


def _asset_entity(db, etype: str, eid: int):
    if etype == "character":
        return db.get(Character, eid)
    if etype == "scene":
        return db.get(Scene, eid)
    if etype == "prop":
        return db.get(Prop, eid)
    return None


def _anchor_path_of(etype: str, obj) -> str:
    return (getattr(obj, "face_lock_path", "") or "") if etype == "character" \
        else (getattr(obj, "anchor_path", "") or "")


def _set_anchor_path(etype: str, obj, path: str):
    if etype == "character":
        obj.face_lock_path = path
    else:
        obj.anchor_path = path


def _entity_image_rows(db, pid: int, etype: str, eid: int):
    """某实体名下的全部图（生成图 + 手动上传图），按 id 升序。"""
    rows = db.scalars(select(AssetImage).where(AssetImage.project_id == pid)
                      .order_by(AssetImage.id)).all()
    out = []
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        hit = False
        if etype == "character":
            hit = (r.character_id == eid) or (
                meta.get("entity_type") == "character" and int(meta.get("entity_id") or 0) == eid)
        else:
            hit = (meta.get("entity_type") == etype and int(meta.get("entity_id") or 0) == eid)
        if hit:
            out.append((r, meta))
    return out


class EntityAnchorIn(BaseModel):
    asset_image_id: int | None = None
    path: str | None = None


@router.get("/entities/{etype}/{eid}/anchor")
def get_entity_anchor(etype: str, eid: int):
    """锚点面板数据：当前锚点 + 这个实体名下所有可选图（生成图 / 上传图）。"""
    if etype not in _UPLOAD_KIND:
        raise HTTPException(400, f"不支持的资产类型：{etype}")
    with SessionLocal() as db:
        obj = _asset_entity(db, etype, eid)
        if not obj:
            raise HTTPException(404, "资产不存在")
        pid = int(obj.project_id)
        cur = _anchor_path_of(etype, obj)
        imgs, cur_id = [], None
        for r, meta in _entity_image_rows(db, pid, etype, eid):
            if not Path(r.file_path).is_file():
                continue
            uploaded = (r.kind == _UPLOAD_KIND[etype]) or bool(meta.get("manual_upload"))
            if cur and r.file_path == cur:
                cur_id = r.id
            imgs.append({"id": r.id, "kind": r.kind, "uploaded": uploaded,
                         "name": meta.get("name") or Path(r.file_path).name,
                         "url": f"/api/assets/{r.id}/file?p={pid}"})
        return {"entity_type": etype, "entity_id": eid, "project_id": pid,
                "name": obj.name, "anchor_path": cur if Path(cur).is_file() else "",
                "anchor_image_id": cur_id, "images": imgs}


@router.post("/projects/{pid}/assets/upload")
async def upload_asset_images(pid: int,
                              files: list[UploadFile] = File(...),
                              entity_type: str = Form(...),
                              entity_id: int = Form(...)):
    """手动上传设计图 → 落盘 + 登记成该实体名下的资产图（只落盘，不烧 GPU）。"""
    if entity_type not in _UPLOAD_KIND:
        raise HTTPException(400, f"不支持的资产类型：{entity_type}")
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        obj = _asset_entity(db, entity_type, entity_id)
        if not obj or int(obj.project_id) != pid:
            raise HTTPException(404, "资产不存在或不属于该项目")
        ename = obj.name
    d = ASSETS_ROOT / str(pid) / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for f in files:
        suffix = Path(f.filename or "").suffix.lower()
        if suffix not in _UPLOAD_EXT:
            raise HTTPException(400, f"不支持的图片格式：{suffix or '未知'}（{f.filename}）")
        data = await f.read()
        if not data:
            raise HTTPException(400, f"空文件：{f.filename}")
        if len(data) > 24 * 1024 * 1024:
            raise HTTPException(400, f"图片过大（> 24MB）：{f.filename}")
        name = (f.filename or f"upload{suffix}")[:120]
        p = d / f"p{pid}_{entity_type}{entity_id}_{time.time_ns()}{suffix}"
        p.write_bytes(data)
        with SessionLocal() as db:
            img = AssetImage(project_id=pid,
                             character_id=entity_id if entity_type == "character" else None,
                             kind=_UPLOAD_KIND[entity_type], file_path=str(p),
                             prompt=f"手动上传设计图（{ename}）",
                             meta_json=json.dumps({"entity_type": entity_type,
                                                   "entity_id": entity_id,
                                                   "source": "manual_upload",
                                                   "manual_upload": True,
                                                   "name": name}, ensure_ascii=False))
            db.add(img)
            db.commit()
            db.refresh(img)
            out.append({"ok": True, "asset_id": img.id, "name": name,
                        "path": str(p), "url": f"/api/assets/{img.id}/file?p={pid}"})
    return {"ok": True, "images": out}


@router.post("/entities/{etype}/{eid}/set-anchor")
def set_entity_anchor(etype: str, eid: int, body: EntityAnchorIn):
    """把某张图设成该实体的锚点：之后分镜首帧一律优先引用它。"""
    if etype not in _UPLOAD_KIND:
        raise HTTPException(400, f"不支持的资产类型：{etype}")
    warn = ""
    with SessionLocal() as db:
        obj = _asset_entity(db, etype, eid)
        if not obj:
            raise HTTPException(404, "资产不存在")
        pid = int(obj.project_id)
        if body.asset_image_id:
            img = db.get(AssetImage, body.asset_image_id)
            if not img or not Path(img.file_path).is_file():
                raise HTTPException(404, "参考图不存在")
            if int(img.project_id) != pid:
                raise HTTPException(400, "参考图不属于该项目")
            path = img.file_path
        elif body.path and Path(body.path).exists():
            path = body.path
        else:
            raise HTTPException(400, "需要 asset_image_id 或有效 path")
        _set_anchor_path(etype, obj, path)
        db.commit()
        # 角色锚点最终喂给 IPAdapter 当"这张脸是谁"，多人的图会把版式一起学走
        if etype == "character":
            try:
                from .services import face_sim
                if face_sim.available():
                    import cv2
                    import numpy as np
                    from PIL import Image
                    im = Image.open(path).convert("RGB")
                    dets = face_sim.detect(cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR))
                    if len(dets) > 1:
                        warn = (f"这张图里检测到 {len(dets)} 张脸，角色锚点建议用单人正脸图；"
                                "多人的图当参考会把版式一起带进首帧")
            except Exception:
                pass
        return {"ok": True, "anchor_path": path,
                "anchor_image_id": body.asset_image_id, "warning": warn}


@router.post("/entities/{etype}/{eid}/clear-anchor")
def clear_entity_anchor(etype: str, eid: int):
    if etype not in _UPLOAD_KIND:
        raise HTTPException(400, f"不支持的资产类型：{etype}")
    with SessionLocal() as db:
        obj = _asset_entity(db, etype, eid)
        if not obj:
            raise HTTPException(404, "资产不存在")
        _set_anchor_path(etype, obj, "")
        db.commit()
        return {"ok": True, "anchor_path": ""}


@router.delete("/assets/{aid}")
def delete_asset_image(aid: int):
    """删单张图（上传错了重来 / 清掉旧版本）。锚点指到它时一并解除，不留下死链。"""
    with SessionLocal() as db:
        img = db.get(AssetImage, aid)
        if not img:
            raise HTTPException(404, "图片不存在")
        pid = int(img.project_id)
        try:
            meta = json.loads(img.meta_json or "{}")
        except Exception:
            meta = {}
        etype = meta.get("entity_type") or ("character" if img.character_id else "")
        eid = int(meta.get("entity_id") or img.character_id or 0)
        cleared = False
        if etype in _UPLOAD_KIND and eid:
            obj = _asset_entity(db, etype, eid)
            if obj and _anchor_path_of(etype, obj) == img.file_path:
                _set_anchor_path(etype, obj, "")
                cleared = True
        fp = Path(img.file_path)
        db.delete(img)
        db.commit()
        try:
            if fp.is_file() and (ASSETS_ROOT / str(pid)) in fp.parents:
                fp.unlink()
        except Exception as e:
            print(f"[#422] 删图失败：{fp} — {e}", flush=True)
        return {"ok": True, "deleted": aid, "anchor_cleared": cleared}


# ---------- 无限画布（#122）：项目级自由编排画布 ----------
# 存盘用 data/projects/<pid>/canvas.json（与项目目录同生共死：删项目时整目录一起清掉），
# 不塞 DB——画布是"排版态"而不是业务数据，整图 PUT 最省事，也方便用户手改/备份。
CANVAS_MAX_BYTES = 4 * 1024 * 1024      # 单项目画布 JSON 上限（约 800 节点 + 连线）
CANVAS_MAX_NODES = 800
CANVAS_MAX_EDGES = 1600


def _canvas_path(pid: int) -> Path:
    return ASSETS_ROOT / str(pid) / "canvas.json"


def _canvas_default(pid: int) -> dict:
    return {"version": 1, "project_id": pid, "nodes": [], "edges": [],
            "view": {"x": 0, "y": 0, "z": 1}}


@router.get("/projects/{pid}/canvas")
def get_canvas(pid: int):
    """读画布。文件不存在 / 坏 JSON 一律回空画布（不让一个坏文件把整页卡死）。"""
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
    p = _canvas_path(pid)
    if not p.exists():
        return _canvas_default(pid)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return _canvas_default(pid)
    if not isinstance(doc, dict):
        return _canvas_default(pid)
    doc.setdefault("nodes", [])
    doc.setdefault("edges", [])
    doc.setdefault("view", {"x": 0, "y": 0, "z": 1})
    doc["project_id"] = pid
    # #187：画布里的节点若引用了别的项目目录下的文件，只报告不删（排版态是用户手排的，
    # 删节点不可逆）。前端可据此提示"本项目画布里有 N 个节点指向别的项目"。
    from .services import project_scope
    foreign = project_scope.canvas_foreign_nodes(pid)
    if foreign:
        doc["_foreign"] = foreign
    return doc


class CanvasIn(BaseModel):
    nodes: list[dict] = []
    edges: list[dict] = []
    view: dict | None = None
    # 前端整图覆盖式保存：节点/连线由前端算，后端只做面积/数量/大小闸门与原子落盘。


@router.put("/projects/{pid}/canvas")
def put_canvas(pid: int, body: CanvasIn):
    """整图保存（先写 .tmp 再 replace，写一半断电也不会留下半截 JSON）。"""
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
    if len(body.nodes) > CANVAS_MAX_NODES:
        raise HTTPException(400, f"节点过多（{len(body.nodes)} > {CANVAS_MAX_NODES}）")
    if len(body.edges) > CANVAS_MAX_EDGES:
        raise HTTPException(400, f"连线过多（{len(body.edges)} > {CANVAS_MAX_EDGES}）")
    doc = {"version": 1, "project_id": pid,
           "nodes": body.nodes, "edges": body.edges,
           "view": body.view or {"x": 0, "y": 0, "z": 1},
           "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    payload = json.dumps(doc, ensure_ascii=False)
    if len(payload.encode("utf-8")) > CANVAS_MAX_BYTES:
        raise HTTPException(400, f"画布数据过大（{len(payload.encode('utf-8'))//1024}KB > 4MB）")
    p = _canvas_path(pid)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(payload, encoding="utf-8")
    tmp.replace(p)
    return {"ok": True, "nodes": len(body.nodes), "edges": len(body.edges),
            "bytes": len(payload.encode("utf-8")), "saved_at": doc["updated_at"]}


@router.delete("/projects/{pid}/canvas")
def reset_canvas(pid: int):
    """清空画布（只删画布文件，不碰任何资产/镜头产物）。"""
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
    p = _canvas_path(pid)
    p.unlink(missing_ok=True)
    return {"ok": True}


@router.post("/projects/{pid}/canvas/upload")
async def canvas_upload_ref(pid: int, file: UploadFile = File(...)):
    """画布「参考上传」：把用户挑的图落成项目内 asset（kind=canvas_ref）。

    只做落盘 + 登记，不烧 GPU；拿到 path 后由前端写进
    PATCH /shots/{sid} 的 ref_overrides（角色名 / __scene__），
    生成首帧时与角色定妆照走同一条参考链路（双 IPA 槽位）。
    """
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        raise HTTPException(400, f"不支持的图片格式：{suffix or '未知'}")
    data = await file.read()
    if not data:
        raise HTTPException(400, "空文件")
    if len(data) > 24 * 1024 * 1024:
        raise HTTPException(400, "图片过大（> 24MB）")
    d = ASSETS_ROOT / str(pid) / "canvas_refs"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"ref_{time.time_ns()}{suffix}"
    p.write_bytes(data)
    with SessionLocal() as db:
        img = AssetImage(project_id=pid, kind="canvas_ref", file_path=str(p),
                         prompt="画布上传参考",
                         meta_json=json.dumps({"source": "canvas_upload",
                                               "name": file.filename or p.name},
                                              ensure_ascii=False))
        db.add(img)
        db.commit()
        db.refresh(img)
        aid = img.id
    return {"ok": True, "asset_id": aid, "path": str(p),
            "url": f"/api/assets/{aid}/file?p={pid}"}


# ---------- #395 创意/大纲：多图 → 分镜 ----------
# 与「一句话生成分集」并列的第二种起点：用户手上一堆图（草稿/参考图/自拍照着/AI 出的一批图），
# 要的是"这些图连起来是什么故事、怎么拍成片子"。落成真分镜（图直接作首帧），
# 而不是只回一段文字——否则下游视频/质检/剪辑全都接不上。见 services/image_story.py。

_OUTLINE_IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


@router.post("/projects/{pid}/outline/images/upload")
async def outline_images_upload(pid: int, files: list[UploadFile] = File(...)):
    """上传一组图（多选），登记成 kind=outline_ref 的资产。只落盘，不烧 GPU。"""
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
    d = ASSETS_ROOT / str(pid) / "outline_imgs"
    d.mkdir(parents=True, exist_ok=True)
    out = []
    for f in files:
        suffix = Path(f.filename or "").suffix.lower()
        if suffix not in _OUTLINE_IMG_EXT:
            raise HTTPException(400, f"不支持的图片格式：{suffix or '未知'}（{f.filename}）")
        data = await f.read()
        if not data:
            raise HTTPException(400, f"空文件：{f.filename}")
        if len(data) > 24 * 1024 * 1024:
            raise HTTPException(400, f"图片过大（> 24MB）：{f.filename}")
        p = d / f"ol_{time.time_ns()}{suffix}"
        p.write_bytes(data)
        with SessionLocal() as db:
            img = AssetImage(project_id=pid, kind="outline_ref", file_path=str(p),
                             prompt="大纲图片分镜输入",
                             meta_json=json.dumps({"source": "outline_images",
                                                   "name": (f.filename or p.name)[:120]},
                                                  ensure_ascii=False))
            db.add(img)
            db.commit()
            db.refresh(img)
            out.append({"asset_id": img.id, "name": (f.filename or p.name)[:120],
                        "url": f"/api/assets/{img.id}/file?p={pid}"})
    return {"ok": True, "images": out}


@router.get("/projects/{pid}/outline/images")
def outline_images_list(pid: int):
    """已上传的图（按上传顺序）。刷新页面后前端靠它还原缩略图条。"""
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        rows = db.scalars(select(AssetImage)
                          .where(AssetImage.project_id == pid,
                                 AssetImage.kind == "outline_ref")
                          .order_by(AssetImage.id)).all()
        images = []
        for r in rows:
            if not Path(r.file_path).is_file():
                continue                     # 文件被手动删了就不展示（但不删库记录以外的东西）
            try:
                name = json.loads(r.meta_json or "{}").get("name") or Path(r.file_path).name
            except Exception:
                name = Path(r.file_path).name
            images.append({"asset_id": r.id, "name": name,
                           "url": f"/api/assets/{r.id}/file?p={pid}"})
    return {"images": images}


@router.delete("/projects/{pid}/outline/images/{aid}")
def outline_images_delete(pid: int, aid: int):
    """从待串联的图里移除一张（删库记录 + 删文件；不影响已生成的分镜）。"""
    with SessionLocal() as db:
        a = db.get(AssetImage, aid)
        if not a or a.project_id != pid or a.kind != "outline_ref":
            raise HTTPException(404, "图片不存在")
        p = Path(a.file_path)
        db.delete(a)
        db.commit()
    p.unlink(missing_ok=True)
    return {"ok": True}


class OutlineFromImagesIn(BaseModel):
    asset_ids: list[int]
    idea: str = ""          # 一句话创意（可空：不给就按图片自己判断故事）
    genre: str = ""         # 题材；空则用项目自己的 genre
    # #397：0=自动分集（≤6 张一集，≥7 张每集约 4 图）；N=指定集数
    episodes: int = 0
    # #397：上传图与项目画幅不一致时的适配方式 auto/crop/pad/keep
    fit: str = "auto"


@router.post("/projects/{pid}/outline/from-images")
async def outline_from_images(pid: int, body: OutlineFromImagesIn):
    """把选中的图串成 1~N 集分镜（异步任务）。产物 = Episode×k + Shot×N（图作首帧）。"""
    if not body.asset_ids:
        raise HTTPException(400, "请先选择至少 1 张图")
    fit = (body.fit or "auto").strip().lower()
    if fit not in ("auto", "crop", "pad", "keep"):
        raise HTTPException(400, f"不支持的画幅适配方式：{fit}（auto/crop/pad/keep）")
    with SessionLocal() as db:
        proj = db.get(Project, pid)
        if not proj:
            raise HTTPException(404, "项目不存在")
        ids = [int(x) for x in body.asset_ids][:image_story.MAX_IMAGES]
        have = set(db.scalars(select(AssetImage.id)
                              .where(AssetImage.id.in_(ids),
                                     AssetImage.project_id == pid,
                                     AssetImage.kind == "outline_ref")).all())
        ids = [i for i in ids if i in have]
        if not ids:
            raise HTTPException(400, "这些图不属于本项目，请重新上传")
        eps = max(0, min(int(body.episodes or 0), image_story.EP_MAX))
        params = {"project_id": pid, "asset_ids": ids,
                  "idea": (body.idea or "").strip(),
                  "genre": (body.genre or "").strip() or (getattr(proj, "genre", "") or ""),
                  "episodes": eps, "fit": fit}
        t = task_queue.create_task(db, "outline_images", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "n_images": len(ids), "episodes": eps, "fit": fit,
            "aspect": getattr(proj, "aspect_ratio", "") or "9:16"}


class CostumeCardsIn(BaseModel):
    force: bool = False        # true = 重跑已有卡（换了造型/换了题材才需要）


class AssetExtrasIn(BaseModel):
    """【#424】手动触发一次「顺带补齐」（也用于确认候选时勾选失败后的重试）。"""
    character_ids: list[int] | None = None    # 不填 = 全项目角色
    wardrobe: bool = True
    libs: list[str] | None = None             # action / expression / accessory


@router.post("/projects/{pid}/assets/extras")
async def queue_asset_extras(pid: int, body: AssetExtrasIn | None = None):
    """给项目里的角色补齐衣橱 8 套 + 锚点库三类各 8 项（只补缺，幂等）。

    与 `confirm-candidates` 的 `fill_extras` 是同一条任务（`asset_extras`），
    差别只是这里可以随时手动补：修好某个角色的立绘之后不必重跑整批资产。
    """
    b = body or AssetExtrasIn()
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        if b.character_ids:
            cids = [int(x) for x in b.character_ids]
        else:
            cids = [c.id for c in db.scalars(
                select(Character).where(Character.project_id == pid)).all()]
        if not cids:
            raise HTTPException(400, "这个项目还没有角色")
        libs = [x for x in (b.libs if b.libs is not None
                            else ["action", "expression", "accessory"])
                if x in ("action", "expression", "accessory")]
        t = task_queue.create_task(db, "asset_extras", {
            "project_id": pid, "character_ids": cids,
            "wardrobe": bool(b.wardrobe), "libs": libs})
        db.commit()
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "asset_extras",
            "characters": len(cids), "wardrobe": bool(b.wardrobe), "libs": libs}


@router.post("/projects/{pid}/characters/costume-cards")
async def build_costume_cards(pid: int, body: CostumeCardsIn | None = None):
    """【B1】给项目内每个角色补一张服装拆解卡（11 项部件）。

    只调本地 LLM（`shot` 角色），不占显卡、不烧 token。已有的卡默认跳过（幂等），
    `force=true` 才重写。卡面落在 `Character.prompt_json["costume_card"]`，
    随后 `bible_of` 的 top/bottom/shoe 三层与衣柜提示词都会按卡面取值。
    """
    force = bool((body or CostumeCardsIn()).force)
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        res = await asyncio.to_thread(costume_card.ensure_cards, db, pid, force=force)
        return {**res, "cards": costume_card.cards_summary(db, pid)}


@router.get("/projects/{pid}/characters/costume-cards")
async def list_costume_cards(pid: int):
    """【B1】查看各角色的服装卡（缺项用 `missing` 标出来，便于人工补）。"""
    with SessionLocal() as db:
        return {"cards": costume_card.cards_summary(db, pid)}


class OrbitIn(BaseModel):
    character_id: int
    mode: str = "sheet"       # sheet=六帧表（零合成，默认）/ synth=旧的 45° 环绕合成（已弃用）
    shots: int = 3            # 六帧表里斜角实拍帧的格数
    include_left: bool = True # 有 left 立绘时是否把 270° 也放进表
    views: int = 8            # 仅 mode=synth：4/6/8
    seed: int | None = None


@router.post("/projects/{pid}/characters/{cid}/orbit")
async def start_orbit_check(pid: int, cid: int, body: OrbitIn):
    """【B3】角色一致性验收表。

    默认产出**六帧表**：三视图立绘（0/90/180，可选 +270 左视）+ 3 张斜角实拍帧。
    全部是磁盘上已有的真图，**零合成**——绕开了 Qwen-Edit 转视角必出的半透明重影。
    产物：`assets/orbit/six_{cid}_{ts}.png`；返回体每格带 `face_dhash / color_shift`。

    `mode="synth"` 才走旧的 45° 递进合成环带（保留用于复现 v1/v2 实验，不要用来验收）。
    """
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch or ch.project_id != pid:
            raise HTTPException(404, "角色不存在或不属于本项目")
        params = {"project_id": pid, "character_id": cid,
                  "mode": (body.mode or "sheet").lower(),
                  "shots": max(1, min(6, int(body.shots or 3))),
                  "include_left": bool(body.include_left),
                  "views": max(4, min(8, int(body.views or 8))),
                  "seed": int(body.seed or 0)}
        t = task_queue.create_task(db, "orbit_check", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "character_id": cid, "mode": params["mode"],
            "shots": params["shots"]}


@router.post("/projects/{pid}/characters/{cid}/left-view")
async def start_left_view(pid: int, cid: int, body: dict | None = None):
    """【B3-②】给角色补一张**左视（270°）立绘**，替掉"side 水平镜像"。

    镜像会把交领/右衽、单侧配饰、衣摆开衩整体翻反；左视立绘是独立采样出来的真图，
    270° 才有自己的底图。产物：`assets/p{pid}_view_left_*.png`，并写进 `_view_index.json`。
    """
    body = body or {}
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch or ch.project_id != pid:
            raise HTTPException(404, "角色不存在或不属于本项目")
        proj = db.get(Project, pid)
        slots = json.loads(getattr(ch, "prompt_json", "{}") or "{}")
        if not slots:
            raise HTTPException(400, "该角色还没有槽位（先出三视图，左视要与三视图同一套词）")
        params = {"project_id": pid, "entity_type": "character",
                  "entity_id": cid, "entity_name": ch.name,
                  "style_preset": proj.style_preset if proj else "anime_2d",
                  "lifelike": bool(proj.lifelike) if proj else True,
                  "lifelike_full": bool(proj.lifelike_full) if proj else False,
                  "slots": slots,
                  "prefer_tier": body.get("prefer_tier"),
                  "model_key": body.get("model_key"),
                  "seed": body.get("seed")}
        t = task_queue.create_task(db, "character_left_view", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "character_id": cid, "view": "left"}


@router.get("/projects/{pid}/characters/{cid}/consistency")
async def character_consistency(pid: int, cid: int, limit: int = 8):
    """【B3】六帧表（同步、零显卡）：立绘 3~4 格 + 斜角实拍帧。

    与 `POST /orbit` 是同一份实现（`consistency_sheet`）：`/orbit` 走任务队列（前端按钮用），
    这里同步返回（跑脚本/看数据用）。斜角合成环带已弃用 —— 要复现旧实验请用
    `/orbit` 且显式传 `mode="synth"`。
    """
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        try:
            return orbit_check.check_shots(db, pid, cid, limit=max(1, min(24, limit)))
        except ValueError as e:
            raise HTTPException(400, str(e))


class TextEditIn(BaseModel):
    text: str                          # 要写的文字（中文如「青云宗令牌」，英文如 "QING YUN"）
    box: dict | None = None            # 归一化框 {x,y,w,h}，0-1；缺省按资产类型给默认框
    denoise: float | None = None       # 重绘强度（0.55-0.98，默认 0.88；迭代时每轮 +0.03）
    seed: int | None = None
    extra_prompt: str | None = None
    lang: str | None = None            # zh / en；不填按文字内容自动判
    auto_loop: bool = True             # **自动迭代**：每轮画完用本地 OCR 判字，不达标就缩框重画
    max_rounds: int = 3                # 迭代上限（1-6），缩框面积每轮压到上一轮 85% 以内
    min_hit: float | None = None       # 命中率阈值，不填按语言默认（zh 0.75 / en 0.8）


@router.post("/assets/{aid}/text-edit")
async def asset_text_edit(aid: int, body: TextEditIn):
    """图片文字**局部**微调：在已生成的图上只重画框内文字，框外媒质/光影一字不动。

    纯本地通道（Qwen-Image 2.1 + mask 局部重绘），不产生任何 token 与云端调用。
    2026-11-28 从"只服务道具"扩到三类资产：
      · 道具设计图 —— 牌面/券面/铭文
      · 场景设计图 —— 门额/牌匾/招牌/墙面标识
      · 角色设计图 —— 面板旁的手写标注与底部信息行
    2026-11-28 再加**自动迭代**（`auto_loop` 默认开）：每轮画完用本地 OCR（RapidOCR，
    CPU 即可，零 token/零显存）读框内的字并判定"清楚无乱码"，不达标就按读得最差的那块字
    重新框选（面积逐步收窄到上一轮 85% 以内）再画一轮，直到达标或用完 `max_rounds`。
    """
    with SessionLocal() as db:
        a = db.get(AssetImage, aid)
        if not a:
            raise HTTPException(404, "图片不存在")
        if not Path(a.file_path).exists():
            raise HTTPException(400, "源图文件已丢失，无法局部微调")
        meta = json.loads(a.meta_json or "{}")
        kind_tag = "character" if a.kind == "base_look" else (
            a.kind if a.kind in ("scene", "prop") else "prop")
        box = text_edit_service._clamp_box(body.box, kind_tag)
        params = {"asset_id": aid, "project_id": a.project_id,
                  "source_path": str(a.file_path), "kind": a.kind,
                  "character_id": a.character_id,
                  "entity_type": meta.get("entity_type", ""),
                  "entity_id": meta.get("entity_id"),
                  "text": body.text, "box": box, "lang": body.lang,
                  "denoise": body.denoise, "seed": body.seed,
                  "extra_prompt": body.extra_prompt,
                  "auto_loop": body.auto_loop,
                  "max_rounds": max(1, min(6, body.max_rounds or 3)),
                  "min_hit": body.min_hit}
        t = task_queue.create_task(db, "text_edit", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "text_edit", "box": box,
            "surface_kind": kind_tag, "local_only": True,
            "auto_loop": body.auto_loop, "max_rounds": params["max_rounds"]}


class CutoutIn(BaseModel):
    model: str | None = None        # general / portrait；不填按资产类型自动（角色→portrait）
    refine: bool = True             # 前景颜色估计，边缘更干净
    mask_blur: int = 0              # 0-64，>0 边缘羽化（贴纸/合成时用 2-4）
    mask_offset: int = 0            # -20..20，正=扩边（吃掉背景里的一圈脏边）
    engine: str = "auto"            # auto / cpu / comfy（#193：auto 有 CPU 权重就走 CPU）


@router.post("/assets/{aid}/cutout")
async def asset_cutout(aid: int, body: CutoutIn):
    """把一张资产图**抠成透明底 PNG**（#311，本地 BiRefNet）。

    来源是研究雷达的 `imgly/background-removal-js`：同一能力，但那个是 AGPL-3.0
    且默认从 CDN 拉模型，与本程序"全本地离线"冲突；本机 ComfyUI 已带 BiRefNet
    权重（844MB×2），走节点更准也更省事。产物落成**新的资产版本**，不覆盖原图。
    """
    with SessionLocal() as db:
        a = db.get(AssetImage, aid)
        if not a:
            raise HTTPException(404, "图片不存在")
        if not Path(a.file_path).exists():
            raise HTTPException(400, "源图文件已丢失，无法抠图")
        meta = json.loads(a.meta_json or "{}")
        kind_tag = "character" if a.kind in ("base_look", "portrait") else a.kind
        params = {"asset_id": aid, "project_id": a.project_id,
                  "source_path": str(a.file_path), "kind": a.kind,
                  "kind_tag": kind_tag, "character_id": a.character_id,
                  "entity_type": meta.get("entity_type", ""),
                  "entity_id": meta.get("entity_id"),
                  "model": body.model, "refine": body.refine,
                  "engine": body.engine,
                  "mask_blur": max(0, min(64, body.mask_blur)),
                  "mask_offset": max(-20, min(20, body.mask_offset))}
        t = task_queue.create_task(db, "cutout", params)
    task_queue.spawn_bg(_run_bg(t.id))
    cpu_ok, cpu_why = cutout_cpu.available()
    return {"task_id": t.id, "task_type": "cutout",
            "birefnet": cutout_service.pick_model(kind_tag, body.model),
            "cpu_channel": {"ready": cpu_ok, "why": cpu_why},
            "local_only": True}


class FaceRestoreIn(BaseModel):
    weight: float = 0.7             # 0-1：0.5 只修五官轮廓，1.0 全量重建（过 0.8 会塑料化）
    only_center: bool = False       # 只修画面中心那张脸（群像远景提速）


@router.post("/assets/{aid}/face-restore")
async def asset_face_restore(aid: int, body: FaceRestoreIn):
    """资产图人脸修复（#313，本地 GFPGAN v1.4）。

    来源是研究雷达的 `Warlock-Studio`：它整套放大/插帧我们都有更省的 ONNX 方案，
    唯一值得抄的就是人脸重建——成片/首帧放大后脸会"软"，补一层 512 人脸重建比
    再放大一档更值。产物落**新的资产版本**，不覆盖原图；带 alpha 的抠图资产会把
    Alpha 原样搬回来。
    """
    ok, why = face_restore_service.available()
    if not ok:
        raise HTTPException(400, f"人脸修复未就绪：{why}")
    with SessionLocal() as db:
        a = db.get(AssetImage, aid)
        if not a:
            raise HTTPException(404, "图片不存在")
        if not Path(a.file_path).exists():
            raise HTTPException(400, "源图文件已丢失")
        meta = json.loads(a.meta_json or "{}")
        params = {"asset_id": aid, "project_id": a.project_id,
                  "source_path": str(a.file_path), "kind": a.kind,
                  "character_id": a.character_id,
                  "entity_type": meta.get("entity_type", ""),
                  "entity_id": meta.get("entity_id"),
                  "weight": max(0.0, min(1.0, float(body.weight))),
                  "only_center": bool(body.only_center)}
        t = task_queue.create_task(db, "face_restore", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "face_restore",
            "model": "gfpgan_v14", "local_only": True}


class ShotFaceRestoreIn(BaseModel):
    which: str = "first"            # first / end / video
    weight: float = 0.7
    only_center: bool = False


@router.post("/shots/{sid}/face-restore")
async def shot_face_restore(sid: int, body: ShotFaceRestoreIn):
    """镜头首帧/尾帧/成片视频的人脸修复。帧：新资产 + 指回镜头字段；视频：逐帧修再重编码。"""
    ok, why = face_restore_service.available()
    if not ok:
        raise HTTPException(400, f"人脸修复未就绪：{why}")
    which = str(body.which or "first")
    weight = max(0.0, min(1.0, float(body.weight)))
    with SessionLocal() as db:
        shot = db.get(Shot, sid)
        if not shot:
            raise HTTPException(404, "镜头不存在")
        if which == "video":
            src = Path(shot.video_path or "")
            if not src.is_file():
                raise HTTPException(400, "该镜头还没有视频")
            dst = src.with_name(f"{src.stem}_face.mp4")
            params = {"project_id": shot.project_id, "shot_id": shot.id,
                      "source_path": str(src), "out_path": str(dst),
                      "weight": weight, "only_center": bool(body.only_center)}
            t = task_queue.create_task(db, "face_restore_video", params)
        else:
            path = shot.end_frame_path if which == "end" else shot.first_frame_path
            src = Path(path or "")
            if not src.is_file():
                raise HTTPException(400, f"该镜头还没有{'尾' if which == 'end' else '首'}帧")
            params = {"project_id": shot.project_id, "shot_id": shot.id,
                      "source_path": str(src), "kind": "frame",
                      "which": "end" if which == "end" else "first",
                      "weight": weight, "only_center": bool(body.only_center)}
            t = task_queue.create_task(db, "face_restore", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "face_restore" if which != "video" else "face_restore_video",
            "model": "gfpgan_v14", "local_only": True}


@router.delete("/entities/{etype}/{eid}")
def delete_entity(etype: str, eid: int):
    """删除资产（角色/场景/道具）：级联删除其全部生成图（文件+记录）、角色造型变体，
    并解除镜头首帧/尾帧/视频对已删文件的引用，防止后续进程错误调用。"""
    if etype not in ENTITY_TABLES:
        raise HTTPException(400, "实体类型错误")
    with SessionLocal() as db:
        entity = db.get(ENTITY_TABLES[etype], eid)
        if not entity:
            raise HTTPException(404, "资产不存在")
        # 该实体的全部生成图（meta_json 里 entity_type/entity_id 匹配 + character_id 兜底）
        imgs = db.scalars(select(AssetImage).where(AssetImage.project_id == entity.project_id)).all()
        del_paths: list[str] = []
        for i in imgs:
            meta = json.loads(i.meta_json or "{}")
            own = (meta.get("entity_type") == etype and meta.get("entity_id") == eid)
            if etype == "character" and i.character_id == eid:
                own = True
            if own:
                del_paths.append(str(i.file_path))
                db.delete(i)
        # 角色造型变体级联
        if etype == "character":
            for a in db.scalars(select(CharacterAppearance).where(
                    CharacterAppearance.character_id == eid)):
                db.delete(a)
        # 镜头引用解除（按已删文件路径匹配）
        cleared = 0
        # 先做一次归一化集合：之前每镜都重建一遍 [p.replace(...) for p in del_paths]，
        # 镜头多、图多时是 O(镜 × 图) 的列表拼接（一个角色几十版图 × 上百镜白算几千次）
        del_norm = {p.replace("\\", "/") for p in del_paths}
        for s in db.scalars(select(Shot).where(Shot.project_id == entity.project_id)):
            touched = False
            if s.first_frame_path and str(s.first_frame_path).replace("\\", "/") in del_norm:
                s.first_frame_path = ""; touched = True
            if s.end_frame_path and str(s.end_frame_path).replace("\\", "/") in del_norm:
                s.end_frame_path = ""; touched = True
            if s.video_path and str(s.video_path).replace("\\", "/") in del_norm:
                s.video_path = ""; touched = True
            if touched:
                if not s.first_frame_path:
                    s.status = "planned" if s.status in ("first_ready", "end_ready", "video_ready") else s.status
                cleared += 1
        db.delete(entity)
        db.commit()
        # DB 提交成功后再删物理文件
        for p in del_paths:
            try:
                Path(p).unlink(missing_ok=True)
            except Exception:
                pass
        return {"deleted": eid, "type": etype, "images_removed": len(del_paths),
                "shots_cleared": cleared}


@router.delete("/asset-images/{image_id}")
def delete_asset_image(image_id: int):
    """删除单张历史版本（文件+记录）。若被镜头首帧/尾帧/视频或造型脸参考引用，
    引用自动置空并回退状态，防止后续进程（IPA/首帧/宫格）错误调用已删图。"""
    with SessionLocal() as db:
        img = db.get(AssetImage, image_id)
        if not img:
            raise HTTPException(404, "图片不存在")
        file_path = str(img.file_path or "")
        cleared = {"shots": 0, "appearances": 0}
        # 镜头引用清理（首帧/尾帧/视频按路径匹配）
        shots = db.scalars(select(Shot).where(
            (Shot.first_frame_path == img.file_path)
            | (Shot.end_frame_path == img.file_path)
            | (Shot.video_path == img.file_path))).all()
        for s in shots:
            if s.first_frame_path == img.file_path:
                s.first_frame_path = ""
            if s.end_frame_path == img.file_path:
                s.end_frame_path = ""
            if s.video_path == img.file_path:
                s.video_path = ""
            if not s.first_frame_path:
                s.status = "planned" if s.status in ("first_ready", "end_ready", "video_ready") else s.status
            elif not s.end_frame_path and s.status == "video_ready":
                s.status = "first_ready"
            cleared["shots"] += 1
        # 造型变体脸参考引用清理
        apps = db.scalars(select(CharacterAppearance).where(
            CharacterAppearance.face_ref_path == img.file_path)).all()
        for a in apps:
            a.face_ref_path = ""
            cleared["appearances"] += 1
        db.delete(img)
        db.commit()
        # 文件删除放最后（DB 提交成功才动文件；缺文件不阻塞记录删除）。
        # 注意：commit 后 img 已过期，再读 img.file_path 会抛 ObjectDeletedError，
        # 以前被 except 吞掉 → 删记录但文件永久留在磁盘。必须用前面缓存下来的路径。
        if file_path:
            others = db.scalar(select(AssetImage.id).where(
                AssetImage.file_path == file_path).limit(1))
            if others is None:
                try:
                    Path(file_path).unlink(missing_ok=True)
                except Exception as e:
                    print(f"[warn] 删除资产文件失败 {file_path}: {e}")
        return {"deleted": image_id, "cleared": cleared}


# ---------- 资产编辑 / 重新渲染（手动调整闭环） ----------

class EntityUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    base_prompt: str | None = None
    slots: dict | None = None            # 结构化槽位（提供时自动重组 base_prompt）
    portrait_mode: str | None = None     # 仅角色：sheet / single / board
    gen_mode: str | None = None          # 仅角色：auto/compose/board/layout/sheet


ENTITY_TABLES = {"character": Character, "scene": Scene, "prop": Prop}


@router.put("/entities/{etype}/{eid}")
def update_entity(etype: str, eid: int, body: EntityUpdate):
    if etype not in ENTITY_TABLES:
        raise HTTPException(400, "实体类型错误")
    with SessionLocal() as db:
        row = db.get(ENTITY_TABLES[etype], eid)
        if not row:
            raise HTTPException(404, "实体不存在")
        if body.name is not None:
            row.name = body.name
        if body.description is not None:
            row.description = body.description
        preset = row.style_preset if hasattr(row, "style_preset") else None
        if body.slots is not None:
            row.prompt_json = json.dumps(body.slots, ensure_ascii=False)
            # 槽位变更 → 按公式重组提示词（风格锁 + 活人感 + 组装器）
            project = db.get(Project, row.project_id)
            preset = project.style_preset if project else "anime_2d"
            lifelike = bool(project.lifelike) if project else True
            lifelike_full = bool(getattr(project, "lifelike_full", 0)) if project else False
            if etype == "character":
                # 【2026-11-27 版式改版】角色资产 = 人物设计图，短版组装器
                mode = "sheet"
                row.portrait_mode = mode
                row.base_prompt = assemble_character_design_prompt(body.slots, preset)
            elif etype == "scene":
                row.base_prompt = assemble_scene_prompt(body.slots, preset, lifelike,
                                                        fallback_subject=row.name)
            elif etype == "prop":
                row.base_prompt = assemble_prop_prompt(body.slots, preset, lifelike,
                                                       fallback_subject=row.name)
        elif body.base_prompt is not None:
            row.base_prompt = body.base_prompt
        if body.portrait_mode is not None and etype == "character" and body.slots is None:
            row.portrait_mode = "sheet"   # 【硬性要求】改版式请求一律落 sheet
        if body.gen_mode is not None and etype == "character":
            if body.gen_mode not in CHAR_GEN_MODES:
                raise HTTPException(400, "未知角色生成方式")
            row.gen_mode = body.gen_mode
        db.commit()
        return {"id": row.id, "name": row.name, "base_prompt": row.base_prompt,
                "slots": json.loads(row.prompt_json or "{}"),
                "portrait_mode": getattr(row, "portrait_mode", None),
                "gen_mode": getattr(row, "gen_mode", "auto")}


class AnchorIn(BaseModel):
    asset_image_id: int | None = None
    path: str | None = None


@router.post("/scenes/{sid}/set-anchor")
def set_scene_anchor(sid: int, body: AnchorIn):
    """场景锚定图（缩略图法）：后续该场景的所有镜头首帧生成会注入此图锁环境一致。"""
    with SessionLocal() as db:
        s = db.get(Scene, sid)
        if not s:
            raise HTTPException(404, "场景不存在")
        if body.asset_image_id:
            img = db.get(AssetImage, body.asset_image_id)
            if not img or not Path(img.file_path).exists():
                raise HTTPException(404, "参考图不存在")
            s.anchor_path = img.file_path
        elif body.path and Path(body.path).exists():
            s.anchor_path = body.path
        else:
            raise HTTPException(400, "需要 asset_image_id 或有效 path")
        db.commit()
        return {"id": s.id, "name": s.name, "anchor_path": s.anchor_path}


@router.post("/scenes/{sid}/clear-anchor")
def clear_scene_anchor(sid: int):
    with SessionLocal() as db:
        s = db.get(Scene, sid)
        if not s:
            raise HTTPException(404, "场景不存在")
        s.anchor_path = ""
        db.commit()
        return {"id": s.id, "anchor_path": ""}


class SceneGroupIn(BaseModel):
    set_key: str = ""               # 组键（场景组名，如 bus_night）；空=退出组
    set_canon: str | None = None    # 组外观锚（留空=按主场景槽位自动生成）


def _scene_group_token(a: str, b: str) -> str:
    """两个场景名的公共片段（≥2 个汉字/字符），用来判断是不是"同一个空间的另一个机位"。

    「深夜公交」「公交车过道」「公交车前门」→「公交」；「办公室」「办公室走廊」→「办公室」。
    判不出来的宁可分组失败，也不要硬把无关场景塞进一组（会把别人的涂装带进来）。
    """
    a, b = (a or "").strip(), (b or "").strip()
    if not a or not b:
        return ""
    best = ""
    for i in range(len(a)):
        for j in range(i + 2, len(a) + 1):
            seg = a[i:j]
            if seg in b and len(seg) > len(best):
                best = seg
    return best


@router.post("/scenes/{sid}/set-group")
def set_scene_group(sid: int, body: SceneGroupIn):
    """把场景挂进「同一物理空间」组：组内共用外观锚 + 同 seed + 同锚图。"""
    from .services.asset_service import _canon_from_slots, _latest_scene_main
    with SessionLocal() as db:
        s = db.get(Scene, sid)
        if not s:
            raise HTTPException(404, "场景不存在")
        key = (body.set_key or "").strip()[:80]
        if key:
            master = db.scalars(select(Scene).where(Scene.project_id == s.project_id,
                                                    Scene.set_key == key)
                                .order_by(Scene.id)).first()
            canon = (body.set_canon or "").strip()
            if not canon:
                src = master if (master is not None and master.id != s.id) else s
                canon = _canon_from_slots(json.loads(src.prompt_json or "{}"))
            s.set_key = key
            if canon:
                s.set_canon = canon
                for m in db.scalars(select(Scene).where(Scene.project_id == s.project_id,
                                                        Scene.set_key == key)).all():
                    if not (m.set_canon or "").strip():
                        m.set_canon = canon
            db.commit()
            master_main = _latest_scene_main(db, s.project_id, master.id if master else s.id)
            if master_main and master_main != (s.anchor_path or "") and (
                    not s.anchor_path or not Path(s.anchor_path).exists()):
                s.anchor_path = master_main
                db.commit()
        else:
            s.set_key = ""
            db.commit()
        return {"id": s.id, "set_key": s.set_key, "set_canon": s.set_canon,
                "anchor_path": s.anchor_path}


@router.post("/projects/{pid}/auto-scene-groups")
def auto_scene_groups(pid: int):
    """按场景名自动分组（同一辆公交/同一个房间的不同机位），并回填组外观锚。

    只做"名字里有 ≥2 字公共片段"的分组，判不出来就留独立——宁缺勿错。
    """
    from .services.asset_service import _canon_from_slots
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        rows = db.scalars(select(Scene).where(Scene.project_id == pid)
                          .order_by(Scene.id)).all()
        groups: list[list] = []
        for s in rows:
            if (s.set_key or "").strip():
                continue
            for g in groups:
                tok = _scene_group_token(g[0].name, s.name)
                if tok:
                    g.append(s)
                    break
            else:
                groups.append([s])
        made = []
        for g in groups:
            if len(g) < 2:
                continue
            key = _scene_group_token(g[0].name, g[1].name) or g[0].name
            canon = next((x.set_canon for x in g if (x.set_canon or "").strip()), "")
            if not canon:
                canon = _canon_from_slots(json.loads(g[0].prompt_json or "{}"))
            for s in g:
                s.set_key = key[:80]
                if canon:
                    s.set_canon = canon
            made.append({"set_key": key, "scenes": [x.name for x in g]})
        db.commit()
        return {"groups": made, "count": len(made)}


@router.post("/projects/{pid}/auto-scene-anchors")
async def auto_scene_anchors(pid: int):
    """一键补齐场景锚图：无锚场景自动生成 45° iso 等距剖面布局全景图并设为锚点。

    已有锚图的场景跳过；已有 iso 布局图的直接设锚（不重复渲染）。
    防重复：同项目已有 scene_anchor 任务在跑/排队时拒绝重复发起。
    """
    with SessionLocal() as db:
        if not db.get(Project, pid):
            raise HTTPException(404, "项目不存在")
        dup = next((t for t in db.scalars(select(TaskRecord).where(
            TaskRecord.type == "scene_anchor",
            TaskRecord.status.in_(("running", "pending", "paused")))).all()
            if json.loads(t.params_json or "{}").get("project_id") == pid), None)
        if dup:
            raise HTTPException(400, f"场景锚图任务 #{dup.id} 已在进行中，勿重复发起")
        t = task_queue.create_task(db, "scene_anchor", {"project_id": pid})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "scene_anchor"}


@router.post("/entities/{etype}/{eid}/rebuild-slots")
async def rebuild_slots(etype: str, eid: int):
    """旧资产槽位重铸：本地 LLM 按方法论模板从「名称+描述」反推结构化槽位。"""
    if etype not in ENTITY_TABLES:
        raise HTTPException(400, "实体类型错误")
    with SessionLocal() as db:
        row = db.get(ENTITY_TABLES[etype], eid)
        if not row:
            raise HTTPException(404, "实体不存在")
        params = {"entity_type": etype, "entity_id": eid, "project_id": row.project_id,
                  "name": row.name, "description": row.description}
        t = task_queue.create_task(db, "rebuild_slots", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


class RegenerateIn(BaseModel):
    project_id: int
    entity_type: str            # character / scene / prop
    entity_id: int
    model_key: str | None = None    # 手动指定模型（优先于 prefer_tier）
    prefer_tier: str | None = None  # low/mid/high
    width: int | None = None
    height: int | None = None
    iso_layout: bool = False        # 场景专用：生成 45° 等距空间布局全景图（场景缩略图/锚点候选）
    # 道具专用：历史字段（旧版=是否走 GPT-Image 2.5 云端整图）。
    # 现已回退：道具一律本地生成，"改字"改走 POST /assets/{aid}/text-edit 局部重绘。
    # 保留该字段只为兼容老前端请求体，不再影响生成路径。
    text_mode: bool | None = None


ROLE_BY_ENTITY = {"character": "portrait", "scene": "scene", "prop": "prop"}

# 角色生成方式（决策 1）：compose=三视图+正面胸像特写（21:9 2520×1080，**唯一默认**）/
# board=角色设计板（1480×1250，含服装/表情/材质/道具格，老版式，仅显式 gen_mode="board" 才走）
# 【#321 硬绑】用户 2026-12-19 拍板：角色资产只出「三视图 + 特写正面」，不再出整张人物设计图。
# 旧的 auto/sheet/layout 三个值一律按 compose 处理（老项目库里存的 gen_mode 不用迁移）。
CHAR_GEN_MODES = ("compose", "board")


def _character_fallback_slots(entity) -> dict:
    """槽位还没重铸的角色：用名字/描述拼一份最小槽位，保证三视图通道能出图。

    与场景/道具的 `_fallback_slots` 同一个思路——空槽位不是"不能出图"，而是
    "提示词只有视角+风格锁、没有人物信息"，那出来的就是无名路人。
    """
    name = (getattr(entity, "name", "") or "").strip()
    desc = (getattr(entity, "description", "") or "").strip()
    base = (getattr(entity, "base_prompt", "") or "").strip()
    ident = desc or base or name
    slots = {"identity": ident} if ident else {}
    if name:
        slots["name"] = name
    return slots


def _character_task_params(db, pid, entity, preset, lifelike, lifelike_full,
                           auto_polish, tier, w, h, model_key=None):
    """角色生成任务分派：默认且唯一走「三视图 + 胸像特写」拼版（21:9）。"""
    import json as _json
    from .style_presets import style_family
    slots = _json.loads(getattr(entity, "prompt_json", "{}") or "{}")
    gm = getattr(entity, "gen_mode", "auto") or "auto"
    base = {"project_id": pid, "role": "portrait", "entity_type": "character",
            "entity_id": entity.id, "entity_name": entity.name,
            "style_preset": preset,
            "lifelike": lifelike, "lifelike_full": lifelike_full,
            "auto_polish": auto_polish}
    # 老版式：只有显式 gen_mode="board" 才走角色设计板（前端已不再提供该入口）
    if gm == "board" and slots:
        base.update({"task_type": "asset_board", "slots": slots,
                     "prefer_tier": tier, "model_key": model_key})
        return "asset_board", base
    # 【硬绑】其余一切情况（含老库里的 auto/sheet/layout/single、空槽位）→ 三视图拼版。
    # 空槽位兜底成最小槽位，绝不再回落到"整张人物设计图"（那正是被用户否掉的版式）。
    if not slots:
        slots = _character_fallback_slots(entity)
        if slots:
            try:
                entity.prompt_json = _json.dumps(slots, ensure_ascii=False)
                db.commit()
            except Exception:
                db.rollback()
    base.update({"task_type": "asset_compose", "slots": slots or {},
                 "prefer_tier": tier, "model_key": model_key})
    return "asset_compose", base


@router.post("/entities/{etype}/{eid}/from-reference")
async def gen_from_reference(etype: str, eid: int, body: dict):
    """真实参考图 → img2img 风格化重绘（实物类资产专用）。
    body: {project_id, image_url | ref_path, strength?, base_prompt?}"""
    if etype not in ("scene", "prop"):
        raise HTTPException(400, "参考图重绘仅支持场景/道具")
    with SessionLocal() as db:
        t = task_queue.create_task(db, "ref_redraw",
                                   {"entity_type": etype, "entity_id": eid, **body})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "ref_redraw"}


@router.post("/regenerate")
async def regenerate(body: RegenerateIn):
    """对单个资产重新渲染：使用实体当前 base_prompt + 指定模型档位，生成新版本。"""
    if body.entity_type not in ENTITY_TABLES:
        raise HTTPException(400, "实体类型错误")
    with SessionLocal() as db:
        entity = db.get(ENTITY_TABLES[body.entity_type], body.entity_id)
        if not entity:
            raise HTTPException(404, "实体不存在")
        project = db.get(Project, body.project_id)
        preset = project.style_preset if project else "anime_2d"
        lifelike = bool(project.lifelike) if project else True
        lifelike_full = bool(project.lifelike_full) if project else False
        auto_polish = bool(project.auto_polish) if project else False
        width, height = body.width, body.height
        if (width is None or height is None) and body.entity_type == "character":
            if width is None and height is None:
                width, height = _portrait_dims("sheet")
        # 槽位存在时按当前风格锁+活人感重组装（保证每次渲染词块一致）
        slots = json.loads(getattr(entity, "prompt_json", "{}") or "{}")
        if body.entity_type == "prop" and slots:
            # 【#357】载体类道具的历史脏字（旧代码把道具名写进 text_content / paper_spec）：
            # 出图前先剔掉，否则卡带标签上会一直印着「卡带」。
            from .text_prop import strip_carrier_text
            _clean_slots = strip_carrier_text(getattr(entity, "name", "") or "", slots)
            if _clean_slots != slots:
                slots = _clean_slots
                entity.prompt_json = json.dumps(slots, ensure_ascii=False)
                db.commit()
            # 带文字道具：槽位里没有"牌面文字"时用道具名补上（名字通常就是要写的字：
            # 灵石兑换券 / 青云宗令牌 / 招魂幡）。落库而不是只塞本次 params，
            # 这样编辑器里看得见，组装提示词时也读得到同一份文字内容。
            from .text_prop import looks_textual
            if not str(slots.get("text_content") or "").strip():
                tname = (getattr(entity, "name", "") or "").strip()
                # 2026-12-06 修正：判定只看**名字自己**是不是牌面类，不要再传 slots。
                # 传 slots 时，任何槽位里出现 manifest/ledger/ticket 字样都会让判定为真
                # ——「圆珠笔」的 purpose 写着 "mark the name on the manifest"（写字的是名单、
                # 不是笔），于是笔被判成文字道具，"pen"/"圆珠笔" 被当成牌面文字写进画面，
                # 实测笔杆上印出了 "pebn" 三个大字。
                if tname and len(tname) <= 12 and looks_textual(tname):
                    slots["text_content"] = tname
                    entity.prompt_json = json.dumps(slots, ensure_ascii=False)
                    db.commit()
        if body.entity_type == "prop" and slots:
            # 【#388】纸面道具去塑料化：槽位里 "glossy laminated plastic board" 之类会把
            # 一张排班表画成黑亮硬板（P27 现场）。重组装之前先改词，写回库。
            from .style_presets import paperize_prop_slots, eraize_prop_slots
            _pz = paperize_prop_slots(getattr(entity, "name", "") or "", slots)
            # 【#388-O】古代剧里被写成现代工业容器的道具，重渲前先改成前工业器物
            try:
                from .services.script_service import _era_of as _eraof
                _pz = eraize_prop_slots(getattr(entity, "name", "") or "", _pz,
                                        _eraof(project, None))
            except Exception as _e:
                print(f"[#388-O] 时代判定跳过：{_e}", flush=True)
            if _pz != slots:
                slots = _pz
                entity.prompt_json = json.dumps(slots, ensure_ascii=False)
                db.commit()
            # 老资产（#163 之前入库的）槽位里没有 paper_spec：重渲染时补上并落库，
            # 否则拼版只能每次现算，分镜侧也拿不到统一的纸面内容。
            from .services.design_board import ensure_paper_slots
            _cast_names: list[str] = []
            try:
                _cast_names = [c.name for c in db.query(Character)
                               .filter(Character.project_id == body.project_id)
                               .order_by(Character.id).all() if c.name]
            except Exception:
                pass
            fixed = ensure_paper_slots(getattr(entity, "name", "") or "", slots, _cast_names)
            if fixed != slots:
                slots = fixed
                entity.prompt_json = json.dumps(slots, ensure_ascii=False)
                db.commit()
        # 【#363 P24 二次现场】重出通道原来**不过清洗**：confirm 阶段剔掉的配饰还躺在
        # prompt_json 里，regenerate 直接拿它重组装 → 林默的"怀表链项链 + 戒指"又画回来
        # （assets/p24_portrait60_sheet_866912952.png）。这里在出图前统一过一遍：
        # 角色按「人物描述 + 全剧剧本」做配饰证据过滤，场景按母场景兜分景锚点。
        if slots:
            from .services import script_service as _ss
            if body.entity_type == "character":
                try:
                    _eps = db.scalars(
                        select(Episode).where(Episode.project_id == body.project_id)).all()
                    _ev = ((getattr(entity, "description", "") or "") + " "
                           + " ".join((e.script_text or "") for e in _eps))
                except Exception:
                    _ev = getattr(entity, "description", "") or ""
                slots = _ss.sanitize_asset_slots("character", slots, evidence=_ev)
                # 【#388-S】兽形 → 人形兽人：必须在这里改（改在出图函数里太晚，
                # base_prompt / 前端提示词框仍是 "four-legged beast body" 的旧词，
                # 库、资产、画面三处各说一套）。
                try:
                    from .style_presets import humanize_beast_slots
                    _hb = humanize_beast_slots(slots)
                    if _hb != slots:
                        slots = _hb
                        print(f"[#388-S] 重渲前兽形槽位改人形兽人：char{body.entity_id}",
                              flush=True)
                except Exception as _e:
                    print(f"[#388-S] 人形化跳过：{_e}", flush=True)
                entity.prompt_json = json.dumps(slots, ensure_ascii=False)
                db.commit()
            elif body.entity_type == "scene":
                _names = [x.name for x in db.scalars(
                    select(Scene).where(Scene.project_id == body.project_id)).all()]
                _ss.link_sub_scenes([(entity.name, slots)], _names)
                entity.prompt_json = json.dumps(slots, ensure_ascii=False)
                db.commit()
        if slots:
            if body.entity_type == "character":
                prompt = assemble_character_design_prompt(slots, preset)
            elif body.entity_type == "scene":
                prompt = assemble_scene_prompt(slots, preset, lifelike,
                                               fallback_subject=entity.name)
            else:
                prompt = assemble_prop_prompt(slots, preset, lifelike,
                                              fallback_subject=entity.name)
            # 重组结果回写 base_prompt：否则库里/store 里的仍是旧风格锁文本，
            # 角色 layout 通道与前端提示词框会继续拿旧 2D 词（#85 假象来源之一）
            if entity.base_prompt != prompt:
                entity.base_prompt = prompt
                db.commit()
        else:
            prompt = entity.base_prompt
            # 全新道具（还没重铸槽位）：名字本身是带文字物件时，也把要写的字塞进提示词，
            # 否则底模只会画一团形似文字的花纹
            if body.entity_type == "prop":
                from .text_prop import looks_textual, detect_lang
                if looks_textual(entity.name or "", {}):
                    tname = (entity.name or "").strip()
                    if tname and tname not in prompt:
                        # 文字语言跟着道具名走：英文名不能再写"中文书法"指令（会把 Ideogram4
                        # 的 caption 高层描述污染成"Chinese characters"，容易诱发中文伪字）
                        if detect_lang(tname) == "en":
                            prompt = (f'{prompt}, with the English text "{tname}" carved on the surface, '
                                      'bold legible capitals, spelled exactly, the only lettering')
                        else:
                            prompt = (f'{prompt}, Chinese characters "{tname}" visibly rendered on the surface, '
                                      'accurate strokes, handwritten brush calligraphy, correctly spelled')
        if body.iso_layout and body.entity_type == "scene":
            # 场景缩略图法：45° 等距剖面布局全景图，展示完整空间结构（用户参照 iso diorama 风格）
            # 【2026-11-28】场景资产已是「场景设计图」，base_prompt 里有面板/箭头/色卡版式；
            # 拼进 iso 提示词前必须剥掉，否则"等距剖面"会被画成一张设定板。
            from .style_presets import strip_design_spec
            prompt = (f"isometric cutaway diorama, 45-degree elevated dollhouse view of the complete space, "
                      f"entire layout visible in one frame, walls, furniture and prop placement clearly arranged, "
                      f"miniature 3D model style, soft studio lighting, plain dark background. "
                      f"Scene: {strip_design_spec(prompt)}")
        if body.entity_type == "character":
            type_, params = _character_task_params(db, body.project_id, entity, preset,
                                                   lifelike, lifelike_full, auto_polish,
                                                   body.prefer_tier, width, height,
                                                   body.model_key)
            if type_ == "asset":
                params["base_prompt"] = prompt
        else:
            type_ = "asset"
            params = {"project_id": body.project_id,
                      "role": ROLE_BY_ENTITY[body.entity_type],
                      "entity_type": body.entity_type, "entity_id": body.entity_id,
                      "base_prompt": prompt,
                      # 槽位给 board 通道用：场景/道具设计图已改为分格出图 + 程序拼版，
                      # 每格的提示词由槽位（space/subject/material/light…）单独组装
                      "slots": slots,
                      "entity_name": getattr(entity, "name", "") or "",
                      "model_key": body.model_key, "prefer_tier": body.prefer_tier,
                      "width": width, "height": height, "auto_polish": auto_polish,
                      # iso 布局图是"单张成图"通道，不参与设计图版式/标记
                      "design_sheet": not bool(body.iso_layout),
                      "iso_layout": bool(body.iso_layout),
                      "description": getattr(entity, "description", "") or "",
                      "style_preset": preset}
            if body.entity_type == "prop":
                # 【2026-11-28 用户拍板】带文字道具按语言走本地文字渲染档：
                # 中文 → MOSS-Image SFT INT8（img_moss_text），英文 → Ideogram 4 fp8（img_ideogram4_text）。
                # 这里只把"要写的字 + 语言"落进 params，选档与模板在 asset_service 里完成；
                # 两个文字档全是本地权重，不触任何云端 API。text_mode 字段保留兼容旧前端。
                params["prop_slots"] = slots
                params["entity_name"] = getattr(entity, "name", "") or ""
                from .text_prop import surface_text
                _st = surface_text(params["entity_name"], slots)
                if _st:
                    params["surface_text"] = _st
        t = task_queue.create_task(db, type_, params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": type_}


@router.get("/text_image/status")
def text_image_status():
    """【已下线】带文字道具的云端通道（GPT-Image 2.5）已按用户要求移除：
    该模型无本地权重且整图重渲会换构图，现在带文字道具走本地底模 + 局部改字。
    保留该端点只为让老前端拿到明确答复，不再探测任何 API。"""
    return {"ok": False, "removed": True,
            "reason": "云端通道已下线：带文字道具改走本地底模 + 「📝 改字」局部重绘"}


class RefineIn(BaseModel):
    asset_id: int                    # 源 AssetImage id（取最新版本即可）
    strength: float = 0.12           # 10% 幅度微调（0.10-0.15）
    project_id: int | None = None


@router.post("/refine-image")
async def refine_image(body: RefineIn):
    """对单张已生成图片做 10% img2img 微调：修复塑料感、补自然质感，构图与身份不变。"""
    with SessionLocal() as db:
        src = db.get(AssetImage, body.asset_id)
        if not src:
            raise HTTPException(404, "图片不存在")
        role = {"base_look": "portrait", "scene": "scene", "prop": "prop"}.get(src.kind, "portrait")
        params = {"project_id": src.project_id, "asset_id": src.id, "role": role,
                  "strength": max(0.08, min(0.2, float(body.strength)))}
        t = task_queue.create_task(db, "polish", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


class UpscaleIn(BaseModel):
    asset_id: int                    # 源 AssetImage id
    model: str | None = None         # 超分模型（默认按风格族自动选）
    engine: str | None = None        # 放大引擎：auto/up_seedvr2_3b（缺省跟后台配置）


class UpscaleShotIn(BaseModel):
    shot_id: int
    which: str = "first"             # first / end
    scale: int = 0                   # 0=自动（4x 装得进 4096 就 4x）/ 2 / 4
    model: str | None = None         # 指定放大器（缺省按倍数/风格族自动选）


@router.post("/upscale-shot")
async def upscale_shot(body: UpscaleShotIn):
    """一键超分：镜头首帧/尾帧像素级放大（2x 或 4x），构图/身份/seed 全不变。

    纯后处理（ESRGAN 系，<1GB 显存、秒级），产物 `<原名>_x2.png`，并把
    `shots.first_frame_path` 指到高清版，后续视频/质检/接力直接用高清帧。
    """
    with SessionLocal() as db:
        shot = db.get(Shot, body.shot_id)
        if not shot:
            raise HTTPException(404, "镜头不存在")
        params = {"project_id": shot.project_id, "shot_id": shot.id,
                  "which": "end" if str(body.which) == "end" else "first",
                  "scale": 0 if int(body.scale) <= 0 else (4 if int(body.scale) >= 4 else 2),
                  "model": body.model}
        t = task_queue.create_task(db, "upscale_shot", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


class UpscaleEpisodeIn(BaseModel):
    scale: int = 0                   # 0=逐镜自动 / 2 / 4


@router.post("/episodes/{eid}/upscale-shots")
async def upscale_episode_shots(eid: int, body: UpscaleEpisodeIn | None = None):
    """一键超分整集：本集所有已出首帧的镜头依次放大（已超分的自动跳过）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "分集不存在")
        sc = int((body.scale if body else 0) or 0)
        params = {"project_id": ep.project_id, "episode_id": ep.id,
                  "scale": 0 if sc <= 0 else (4 if sc >= 4 else 2)}
        t = task_queue.create_task(db, "upscale_shots", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


@router.post("/upscale-image")
async def upscale_image(body: UpscaleIn):
    """像素级超分放大（零 UNet 纯后处理，显存 <1GB、秒级）：
    写实族=4xNomos8kSCHAT-L，动漫族=4x-ESRGAN，通用=RealESRGAN_x2plus。"""
    with SessionLocal() as db:
        src = db.get(AssetImage, body.asset_id)
        if not src:
            raise HTTPException(404, "图片不存在")
        params = {"project_id": src.project_id, "asset_id": src.id,
                  "model": body.model, "engine": body.engine}
        t = task_queue.create_task(db, "upscale", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id}


# ---------- 镜头卡 / 故事板（M3 基础） ----------

def _shot_dict(s: Shot, scene_anchor: str | None = None) -> dict:
    return {
        "id": s.id, "idx": s.idx, "scene_no": s.scene_no, "scene_name": s.scene_name,
        "int_ext": s.int_ext, "tod": s.tod, "duration": s.duration,
        "shot_size": s.shot_size, "camera_move": s.camera_move,
        "camera_move2": getattr(s, "camera_move2", "") or "",
        "camera_speed": s.camera_speed, "camera_dir": s.camera_dir,
        "camera_motivation": getattr(s, "camera_motivation", ""),
        "impact_at": float(getattr(s, "impact_at", 0) or 0),
        "framing_start": s.framing_start, "framing_end": s.framing_end,
        "camera_angle": s.camera_angle, "focal_length": s.focal_length,
        "focus_transition": s.focus_transition, "blocking": s.blocking,
        "transition_in": getattr(s, "transition_in", ""),
        "beat": getattr(s, "beat", ""),
        "task": getattr(s, "task", ""),   # 镜头叙事任务（一镜一事）：establish/reveal/action/reaction/insert/transition
        "state": getattr(s, "state", ""),  # 本镜结束时的持久状态（跨镜继承）
        "character_path": s.character_path, "subject_action": s.subject_action,
        "light": s.light, "composition": s.composition,
        "characters": json.loads(s.characters_json or "[]"),
        "props": json.loads(s.props_json or "[]"),
        "motion": json.loads(getattr(s, "motion_json", "") or "{}"),
        "dialogue": s.dialogue, "sfx": s.sfx,
        "image_prompt": s.image_prompt, "end_frame_prompt": s.end_frame_prompt,
        "video_prompt": s.video_prompt, "needs_end_frame": s.needs_end_frame,
        "first_frame_path": s.first_frame_path, "end_frame_path": s.end_frame_path,
        # 【#361】合成图（角色+场景+道具 → 一张基准图）：前端靠它显示「🧩 合成图 ✓」
        "composite_path": s.composite_path or "",
        "video_path": s.video_path, "status": s.status,
        # 场景锚定图（缩略图法）：该镜首帧生成时会注入此图锁环境一致
        "scene_anchor_path": scene_anchor or "",
        "framing_start_key": s.framing_start,
        # M2.6：动作拍点 / 氛围 / 视效 / 轴线与承接 / 模板
        "action_beats": json.loads(s.action_beats_json or "[]"),
        "atmosphere": s.atmosphere,
        "mood_tags": json.loads(s.mood_tags_json or "[]"),
        "vfx_type": s.vfx_type, "vfx_note": s.vfx_note,
        "key_frame_prompt": s.key_frame_prompt,
        "prompt_template_id": s.prompt_template_id,
        "screen_direction": s.screen_direction,
        "axis_left": getattr(s, "axis_left", ""),
        "axis_right": getattr(s, "axis_right", ""),
        "axis_cross": getattr(s, "axis_cross", ""),
        "light_baseline": getattr(s, "light_baseline", ""),
        # #176 接触动力学
        "contact_kind": getattr(s, "contact_kind", "") or "",
        "contact": getattr(s, "contact", "") or "",
        "contact_at": float(getattr(s, "contact_at", 0) or 0),
        # #177 镜头光晕
        "flare": getattr(s, "flare", "") or "",
        "fx_off": getattr(s, "fx_off", "") or "",
        "composition_anchor": s.composition_anchor,
        "prev_summary": s.prev_summary, "next_goal": s.next_goal,
        "continuity_guidance": s.continuity_guidance,
        # 【#329】入口/出口状态（中英各一份）：分镜页「切入/转出」两行直接读中文版
        "entry_state": getattr(s, "entry_state", "") or "",
        "exit_state": getattr(s, "exit_state", "") or "",
        "entry_state_cn": getattr(s, "entry_state_cn", "") or "",
        "exit_state_cn": getattr(s, "exit_state_cn", "") or "",
        "ref_overrides": json.loads(getattr(s, "ref_overrides_json", "") or "{}"),
        # 首帧视觉质检：分镜页按 qc_status 标绿/标红，qc_note 直接显示不合格原因
        "qc_status": getattr(s, "qc_status", "") or "",
        "qc_note": getattr(s, "qc_note", "") or "",
        "qc": json.loads(getattr(s, "qc_json", "") or "{}"),
        # #213 线控运镜：卡片上标「🎛」用，spec 细节由 /camera-rig 单取
        "camera_rig": json.loads(getattr(s, "camera_rig_json", "") or "{}"),
        "camera_rig_video": (getattr(s, "camera_rig_video", "") or "")
                            if Path(getattr(s, "camera_rig_video", "") or "").is_file() else "",
        # 【#369】集数卡：'' = 正常镜头；open/end/finale = 程序绘制的片头/片尾卡
        "card_kind": getattr(s, "card_kind", "") or "",
    }


class CardsIn(BaseModel):
    force: bool = True      # True = 卡面重画（改了剧名/集名/集数之后用）；False = 只补缺的


@router.post("/episodes/{eid}/cards")
def build_episode_cards(eid: int, body: CardsIn | None = None):
    """【#369】重建本集「片头集数卡 + 片尾未完待续/全剧终卡」（分镜级，纯 CPU 绘制）。

    卡面用 PIL 画：剧名 / 第 N 集 / 集名 / 共 M 集，片尾按"是否最后一集"自动选
    未完待续（带下集提示）或全剧终。不走模型、不占显存，0.1 秒一张。
    """
    from .services import episode_cards
    force = True if body is None else bool(body.force)
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        res = episode_cards.ensure(db, eid, force=force)
    if not res:
        raise HTTPException(400, "本集还没有分镜，先拆解再建卡")
    return {"episode_id": eid, **res}


@router.post("/projects/{pid}/cards")
def build_project_cards(pid: int, body: CardsIn | None = None):
    """【#369】整个项目每集各补两张集数卡（幂等；老项目一次补齐用）。"""
    from .services import episode_cards
    force = True if body is None else bool(body.force)
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        res = episode_cards.ensure_project(db, pid, force=force)
    return {"project_id": pid, "episodes": res, "count": len(res)}


@router.get("/episodes/{eid}/shots")
def list_shots(eid: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
        # 场景名 → 锚定图（缩略图法）：镜头卡片直接展示参考图清单
        anchors = {}
        for sc in db.scalars(select(Scene).where(Scene.project_id == ep.project_id)).all():
            if getattr(sc, "anchor_path", ""):
                anchors[sc.name] = sc.anchor_path
        # #187 读时净化：库里若残留指向别的项目目录的路径（手动指定/历史 overrides/
        # 删项目没清引用），在这个出口就置空，前端不会去请求、也就不会把别人的画面
        # 渲染到本项目里。
        from .services import project_scope
        return [project_scope.scrub_row(ep.project_id, _shot_dict(r, anchors.get((r.scene_name or "").strip())))
                for r in rows]


class ShotUpdate(BaseModel):
    shot_size: str | None = None    # 景别（导演台"景别"按钮写入）
    dialogue: str | None = None    # 台词（「角色名（语气）：台词」，说话镜/配音共用）
    ref_overrides: dict | None = None   # 手动指定参考 {"角色名": path, "__scene__": path}，空值=清除
    motion: dict | None = None     # 运动动作控制 {posture,gesture,expression,gaze,intensity,secondary}
    camera_move: str | None = None
    camera_move2: str | None = None     # 【#429j】第二段运镜（可空，一镜最多两段）；传空串=清空
    camera_speed: str | None = None
    camera_dir: str | None = None
    camera_motivation: str | None = None   # 运镜动机（中文）：镜头为什么动
    impact_at: float | None = None         # 冲击点（秒）：打斗/碰撞镜的命中时刻，0=自动
    framing_start: str | None = None
    framing_end: str | None = None
    camera_angle: str | None = None
    focal_length: str | None = None
    focus_transition: str | None = None
    blocking: str | None = None
    character_path: str | None = None
    subject_action: str | None = None
    end_action: str | None = None
    needs_end_frame: int | None = None
    image_prompt: str | None = None
    end_frame_prompt: str | None = None
    video_prompt: str | None = None
    key_frame_prompt: str | None = None
    atmosphere: str | None = None
    vfx_type: str | None = None
    vfx_note: str | None = None
    action_beats: list[dict] | None = None
    screen_direction: str | None = None
    axis_left: str | None = None      # 180度轴线：画面左侧固定站谁
    axis_right: str | None = None
    axis_cross: str | None = None     # 越轴由头（空=守轴线）
    light_baseline: str | None = None  # 本场主光基线（空=程序按本场首镜自动推）
    contact_kind: str | None = None   # 接触类型 grip/weight/open（空/none=本镜不跑接触层）
    contact: str | None = None        # 接触描述（力的链条，中文）
    contact_at: float | None = None   # 接触发生时刻（秒），0=程序按 duration*0.4 自动
    flare: str | None = None          # 镜头光晕：强光源在哪+什么色（空=本镜不加）
    fx_off: str | None = None         # 逐镜关闭的特效层（逗号分隔：all/vfx/rain/fog/lightning/flare/light/impact/contact）
    continuity_guidance: str | None = None
    transition_in: str | None = None   # 与上镜的转场方式：''/hard_cut/match_cut/whip_pan/object_pass/light_flash/dissolve


@router.patch("/shots/{sid}")
def update_shot(sid: int, body: ShotUpdate):
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        for k, v in body.model_dump(exclude_none=True).items():
            if k == "action_beats":
                s.action_beats_json = json.dumps(v, ensure_ascii=False)
            elif k == "ref_overrides":
                cur = json.loads(getattr(s, "ref_overrides_json", "") or "{}")
                for ok, ov in v.items():      # 值为空串/null → 清除该覆盖，回落自动选
                    if ov:
                        cur[ok] = ov
                    else:
                        cur.pop(ok, None)
                s.ref_overrides_json = json.dumps(cur, ensure_ascii=False)
            elif k == "motion":
                # 运动动作控制：字段白名单 + 值裁剪，防任意键/超长文本进提示词
                cur = json.loads(getattr(s, "motion_json", "") or "{}")
                for mk in ("posture", "gesture", "expression", "gaze",
                           "intensity", "secondary"):
                    mv = (v.get(mk) or "").strip()
                    if mv:
                        cur[mk] = mv[:200]
                    else:
                        cur.pop(mk, None)
                # 【#421】图 02 三轴：枚举档位，只收表里有的档（写错就丢弃）。
                # 与上面六个自由文本键分开处理——文本键是"照收"，档位键必须校验，
                # 否则一个手误的英文串会原样进提示词，等于没锁。
                for mk in consistency_lib.POSE_KEYS:
                    mv = str(v.get(mk) or "").strip()
                    _hit = next((row[0] for row in consistency_lib.POSE_TABLES[mk]
                                 if row[0] == mv.lower() or row[1] == mv), "")
                    if _hit:
                        cur[mk] = _hit
                    else:
                        cur.pop(mk, None)
                s.motion_json = json.dumps(cur, ensure_ascii=False)
            elif hasattr(s, k):
                setattr(s, k, v)
        if body.needs_end_frame is None and (body.camera_move or body.character_path):
            move = s.camera_move or "固定"
            s.needs_end_frame = 1 if (move in MOVING_CAMERA or s.character_path) else 0
        db.commit()
        return _shot_dict(s)


@router.get("/shots/{sid}/camera-suggest")
def camera_suggest(sid: int, alt: int = 0, apply: bool = False):
    """运镜建议（纯规则、零 LLM）：把「组合运镜」从死字段变成点一下就能用。

    【#429l】模型两轮实拆 26 镜从不填 `camera_move2`，而相邻字段没有可信派生源，
    硬凑就是臆造。故改为人在镜头上点一下，由 `camera_suggest.suggest()` 出候选：
    语境（有无台词/人数/景别/拍点/时长/是否场首镜）→ 主运镜 + 第二段，附中文由头。

    - `alt`  ：0=推荐，1..n=备选（前端连点换一个）
    - `apply`：True 时直接写回镜头卡（camera_move/camera_move2/camera_speed），
              并按位移型运镜重算 needs_end_frame，再重算本集提示词
    """
    from .services import camera_suggest as cs
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        rows = (db.query(Shot).filter(Shot.episode_id == s.episode_id)
                .order_by(Shot.idx.asc(), Shot.id.asc()).all())
        ep_shots = [_shot_dict(r) for r in rows]
        i = next((k for k, r in enumerate(rows) if r.id == s.id), 0)
        prev = ep_shots[i - 1] if i > 0 else None
        rep = cs.suggest(_shot_dict(s), ep_shots=ep_shots, prev_shot=prev)

    # 备选切换：只换主运镜，第二段按新主运镜重算（前端"再点一下"走这条）
    alts = rep.get("alts") or []
    if alt > 0 and alts:
        pick = alts[(alt - 1) % len(alts)]
        with SessionLocal() as db:
            d2 = _shot_dict(db.get(Shot, sid))
        d2["camera_move"] = pick["v"]
        rep2 = cs.suggest(d2, ep_shots=[{**x, "camera_move": (pick["v"] if x["id"] == sid
                                                            else x["camera_move"])}
                                        for x in ep_shots], prev_shot=prev)
        rep2["why"] = [f"备选：{pick['v']}（{pick['why']}）"] + rep2.get("why", [])
        rep = rep2

    if not apply:
        return rep

    with SessionLocal() as db:
        s3 = db.get(Shot, sid)
        a = rep["applied"]
        s3.camera_move = a["camera_move"]
        s3.camera_move2 = a["camera_move2"] or ""
        if a.get("speed"):
            s3.camera_speed = a["speed"]
        s3.needs_end_frame = 1 if ((s3.camera_move or "固定") in MOVING_CAMERA
                                   or (s3.character_path or "").strip()) else 0
        db.commit()
        ep = db.get(Episode, s3.episode_id)
        n = 0
        if ep and not rep.get("noop"):     # 已经是这个值就别白跑一次重算
            p = db.get(Project, ep.project_id)
            # 【#429l】只重算本镜：整集重算实测 33s（P48 26 镜），而"点一下"是交互动作。
            # 单镜走同一套 render，结果与整集重算的该镜逐字一致（探针 H 段断言）。
            n = script_service.reassemble_episode_prompts(
                db, ep.id, ep.project_id, (p.style_preset if p else "") or "anime_2d",
                bool(p.lifelike), bool(p.lifelike_full), only_shot_id=s3.id)
        db.refresh(s3)
        out = _shot_dict(s3)
        out["reassembled"] = n
        out["suggest"] = rep
        return out


@router.get("/shots/{sid}/refs")
def shot_refs(sid: int):
    """镜头参考溯源：本镜首帧/视频生成时实际引用的资产图 + 全部候选（调整窗口用）。

    - 角色：按 characters_json 顺序，used=face_ref>base_look（或镜头级手动指定），
      candidates=该角色资产库全部单人图（新→旧）；
    - 场景：used=Scene.anchor_path（或手动指定），candidates=项目 scene 资产；
    - 道具：仅提示词级引用（不挂图），如实标注。
    """
    from .db import Character
    from .services import project_scope
    from .services.shot_service import _ref_overrides, _face_candidates, _scene_anchor
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        # #187：手动指定的参考图若指向别的项目目录，这里直接丢弃（生成链路 #184 已拦，
        # 但"参考溯源"面板会把它当成本镜在用的图显示出来，等于把别人的画面展示给用户）。
        ov = {k: v for k, v in _ref_overrides(s).items()
              if v and project_scope.owns_path(s.project_id, v) is not False}
        names = json.loads(s.characters_json or "[]")
        chars = {c.name: c for c in db.scalars(select(Character).where(
            Character.project_id == s.project_id)).all()}
        chars_out = []
        for n in names:
            c = chars.get(n)
            cid = c.id if c else None
            cands = []
            used_path, used_kind, source = "", "", ""
            if cid:
                cands = [{"path": p, "kind": "face_ref"} for p in _face_candidates(db, cid)]
                # 与生成链路同源：override > 角色级脸锁 > 自动择优第一张
                lock = getattr(c, "face_lock_path", "") or ""
                if ov.get(n) and Path(ov[n]).exists():
                    used_path, used_kind, source = ov[n], "override", "manual"
                elif lock and Path(lock).exists():
                    used_path, used_kind, source = lock, "face_lock", "locked"
                elif cands:
                    used_path, used_kind, source = cands[0]["path"], cands[0]["kind"], "auto"
            outfits = []
            lib = {"action": [], "expression": [], "accessory": []}
            picks = {}
            if cid:
                try:
                    from .services import asset_service as _asv
                    outfits = [x for x in _asv.wardrobe_of(db, cid) if Path(x["path"]).exists()]
                    for _lib in ("action", "expression", "accessory"):
                        lib[_lib] = [{"key": x["key"], "label": x["label"], "path": x["path"]}
                                     for x in _asv.library_of(db, cid, _lib)
                                     if Path(x["path"]).exists()]
                    try:
                        _m = json.loads(s.motion_json or "{}")
                    except Exception:
                        _m = {}
                    # #381 本镜已挂的锚点：动作/表情在 motion_json，配饰在 ref_overrides
                    picks = {"action": str((_m or {}).get("anchor_action") or ""),
                             "expression": str((_m or {}).get("anchor_expression") or ""),
                             "accessory": ("saved" if ov.get(f"{n}#acc") else "")}
                except Exception:
                    outfits = []
            chars_out.append({"name": n, "character_id": cid, "used_path": used_path,
                              "used_kind": used_kind, "source": source,
                              "candidates": cands, "outfits": outfits,
                              "library": lib, "anchor_picks": picks})
        # 场景：与生成链路同源（_scene_anchor 三级回退）；source 区分手动/锚点/自动回退
        scene_used, scene_src = "", ""
        if ov.get("__scene__") and Path(ov["__scene__"]).exists():
            scene_used, scene_src = ov["__scene__"], "manual"
        else:
            auto_scene = _scene_anchor(db, s)
            if auto_scene:
                scene_used = auto_scene
                sc = db.scalars(select(Scene).where(
                    Scene.project_id == s.project_id,
                    Scene.name == (s.scene_name or "").strip())).first()
                scene_src = ("anchor" if sc and sc.anchor_path
                             and Path(sc.anchor_path).exists()
                             and sc.anchor_path == auto_scene else "auto")
        scene_cands = [{"path": r.file_path, "kind": r.kind} for r in
                       db.scalars(select(AssetImage).where(
                           AssetImage.project_id == s.project_id,
                           AssetImage.kind == "scene")
                           .order_by(AssetImage.id.desc())).all()
                       if Path(r.file_path).exists()]
        # 道具：首帧链路只走提示词，不用图（如实标注）
        props_out = []
        for pn in json.loads(s.props_json or "[]"):
            cnt = db.scalar(select(func.count()).select_from(AssetImage).where(
                AssetImage.project_id == s.project_id,
                AssetImage.kind == "prop",
                AssetImage.prompt.like(f"%{pn}%")))
            props_out.append({"name": pn, "asset_count": cnt or 0,
                              "usage": "prompt_only"})
        return {"shot_id": s.id, "idx": s.idx, "characters": chars_out,
                "scene": {"name": s.scene_name, "used_path": scene_used,
                          "source": scene_src, "candidates": scene_cands},
                "props": props_out}


@router.post("/episodes/{eid}/props/sync")
def sync_episode_props(eid: int, dry_run: bool = False):
    """#331 从本集镜头补登记道具（词表扫描 → 缺的写进 props 表）。

    为什么需要这条：拆解的道具晋升只看 LLM 写在 props 字段里的名字，
    镜头里反复出现的铁锹/油灯/火把/白骨全都不在库，于是每出一镜底模就重新
    发明一次它们的形状，跨镜形象不一致。这里按词表把"画面里真的出现、
    且一个人能拿起来"的实物补进库，并写入固定的英文外观描述（道具圣经）。
    """
    from .services import prop_lexicon
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        pid = ep.project_id
        shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                           .order_by(Shot.idx)).all()
        have = {p.name for p in db.scalars(select(Prop).where(Prop.project_id == pid)).all()}
        texts = []
        for sh in shots:
            texts.append(" ".join(str(getattr(sh, f, "") or "") for f in
                                  ("subject_action", "blocking", "composition", "props_json",
                                   "dialogue", "image_prompt", "video_prompt",
                                   "key_frame_prompt")))
        hits = prop_lexicon.scan(texts)
        added, exist = [], []
        for name, cnt in sorted(hits.items(), key=lambda kv: -kv[1]):
            if name in have:
                exist.append(name)
                continue
            ap = prop_lexicon.appearance(name)
            if not ap:
                continue
            if not dry_run:
                row = Prop(project_id=pid, name=name,
                           description=f"分镜画面道具（本集 {cnt} 镜出现，词表补登记）：形状/材质锁定，"
                                       "跨镜必须一致，尺寸按实物比例锚",
                           base_prompt=ap,
                           prompt_json=json.dumps({"subject": ap, "category": prop_lexicon.category(name)},
                                                   ensure_ascii=False))
                db.add(row)
                have.add(name)
            added.append({"name": name, "shots": cnt})
        if not dry_run:
            db.commit()
        return {"ok": True, "dry_run": dry_run, "added": added, "already": exist,
                "hit_total": len(hits)}


@router.get("/props/lexicon")
def props_lexicon():
    """道具词表（前端提示用）：名称 → 分类，说明"哪些物件会被自动补进库"。"""
    from .services import prop_lexicon
    return {"items": [{"name": n, "category": prop_lexicon.category(n)}
                      for n in prop_lexicon.known_names()]}


@router.post("/prompts/lint")
def prompts_lint(body: dict):
    """提示词体检（#334）：零 LLM，返回问题清单，不改写。"""
    from .services import prompt_optimizer
    res = prompt_optimizer.lint(
        str(body.get("text") or ""), kind=str(body.get("kind") or "image"),
        n_people=int(body.get("n_people") or 0),
        style_lock=str(body.get("style_lock") or ""))
    return {"ok": res["ok"], "chars": res["chars"],
            "issues": [{"code": c, "msg": m} for c, m in res["issues"]],
            "report": prompt_optimizer.format_report(res)}


@router.post("/prompts/optimize")
def prompts_optimize(body: dict):
    """把草稿提示词重写成五段式（角色/上下文/任务/限制/输出格式），零 LLM。"""
    from .services import prompt_optimizer
    out = prompt_optimizer.optimize_draft(
        str(body.get("text") or ""), kind=str(body.get("kind") or "image"),
        audience=str(body.get("audience") or ""))
    return {"ok": bool(out), "prompt": out}


@router.get("/director-vocab")
def director_vocab_meta():
    """导演级分镜词表 + 字数红线（2026-12-30，四张《小说转分镜·导演级提示词》蒸馏）。

    零 LLM：只回词表与换算表，供资产页/分镜页做下拉、字数提示与编辑器校验。
    """
    from .services import director_vocab as DV
    return DV.vocab_block()


@router.get("/episodes/{eid}/director-audit")
def episode_director_audit(eid: int):
    """整集导演级自检**完整清单**（不折叠）：台词字数 / 无台词镜时长 / 动作笼统 /
    「场景同前」/ 缺音效。与 /shot-guard 里的第 ⑧ 组是同一套判据，这边不截断。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        from .services import director_vocab as DV
        from sqlalchemy import select
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
        # 【#369】片头/片尾集数卡不是剧作镜头，不进这轮自检：
        # 否则会稳定报出"片头卡没写 subject_action / 无台词 4 秒"这类假缺陷。
        rows = [s for s in rows if not (getattr(s, "card_kind", "") or "").strip()]
        res = DV.audit_shots([{
            "idx": s.idx,
            "duration": s.duration,
            "dialogue": s.dialogue or "",
            "sfx": s.sfx or "",
            "subject_action": s.subject_action or "",
            "composition": s.composition or "",
            "light": s.light or "",
            "atmosphere": s.atmosphere or "",
            "shot_size": s.shot_size or "",
            "camera_move": s.camera_move or "",
        } for s in rows])
        res["episode_id"] = eid
        return res


@router.get("/episodes/{eid}/shot-guard")
def episode_shot_guard(eid: int, strict: int | None = None):
    """【#345】镜头账本守卫：零 LLM 校验结构不变量，返回 errors/warns/stats + 人读报告。

    与视觉 QC 分工：QC 看"这张图画得对不对"，这里看"这集拆得对不对"——
    依赖成环、景别限制被违反、目的镜没写可见证据、承接断链、道具凭空出现。

    `strict`：不传 = 自动（本集账本有行才检查"目的镜缺可见证据"；
    老项目重拆前账本为空，那一项全是噪音）。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        from .services import shot_guard as guard
        res = guard.check(db, eid, strict=None if strict is None else bool(strict))
        res["report"] = guard.report(res)
        return res


@router.post("/episodes/{eid}/rebuild-prompts")
def rebuild_episode_prompts(eid: int):
    """不重跑 LLM，按当前模板/运镜/拍点就地重组装全部镜头提示词。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        p = db.get(Project, ep.project_id)
        n = script_service.reassemble_episode_prompts(
            db, eid, ep.project_id, p.style_preset or "anime_2d",
            bool(p.lifelike), bool(p.lifelike_full))
        return {"ok": True, "shots": n}


@router.get("/episodes/{eid}/consistency-audit")
def consistency_audit(eid: int):
    """#420 角色一致性体检（纯规则、零 LLM、秒级）：出图前四项 + 出图后四项 + 四类偏差修法。

    来源：用户给的 5 张 CHARACTER CONSISTENCY 图（见 `services/consistency_lib.py` 抬头）。
    这个端点不生成任何东西，只回答三个问题：
      1. **出图前**：每个角色的六项锚点齐不齐、固定识别配饰有没有真的写进本镜提示词、
         有没有镜头的角色根本没脸锁参考图；
      2. **出图后**：已跑过 QC 的镜，脸/服装/配饰/镜头比例四项各自什么结论；
      3. **怎么修**：判失败的镜归到四类偏差之一，并给出「只改这一处、其余不动」的修法。
    修图前先跑这个，比逐镜重出便宜得多（一次查询 vs 一次 8 分钟出图）。
    """
    from .services import consistency_lib as cl
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        chars = db.scalars(select(Character)
                           .where(Character.project_id == ep.project_id)).all()
        slots_by, lock_of = {}, {}
        for c in chars:
            try:
                slots_by[c.name] = json.loads(c.prompt_json or "{}")
            except Exception:
                slots_by[c.name] = {}
            lock_of[c.name] = str(getattr(c, "face_lock_path", "") or "") or \
                str(getattr(c, "base_prompt", "") or "")
        shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                           .order_by(Shot.idx)).all()

        # 角色卡：识别点 + 六项齐备度（整集共用，只出一次）
        char_card = {}
        for nm, sl in slots_by.items():
            cov = cl.coverage(sl)
            char_card[nm] = {
                "carry": cl.carry_of(sl) or "",
                "carry_en": cl.carry_clause(sl, 4) or "",
                "missing": [v["cn"] for v in cov.values() if not v["ok"]],
                "coverage": {k: v["ok"] for k, v in cov.items()},
                "locked": bool(lock_of.get(nm)),
            }

        pre_fail, post_fail, devs, summary = [], [], [], {"pre_ok": 0, "pre_bad": 0,
                                                          "post_ok": 0, "post_bad": 0,
                                                          "no_qc": 0, "no_cast": 0}
        # 【#421】姿态三轴：填了几镜、几镜真的进了提示词（"填了"不等于"进画面"）
        pose_stat = {"filled": 0, "landed": 0, "miss": []}
        for s in shots:
            try:
                names = json.loads(s.characters_json or "[]")
            except Exception:
                names = []
            names = [str(x) for x in (names or []) if str(x).strip()]
            if not names:
                summary["no_cast"] += 1
                continue
            try:
                looks = json.loads(s.char_looks_json or "[]")
            except Exception:
                looks = []
            looks = [str(x) for x in (looks or []) if str(x).strip()]
            prompt = str(s.image_prompt or "")
            # 【#421】三轴落地核验：motion_json 里填了档位，提示词里没出现 → 报缺
            try:
                _mj = json.loads(s.motion_json or "{}")
            except Exception:
                _mj = {}
            if cl.pose_of(_mj):
                pose_stat["filled"] += 1
                _pmiss = cl.pose_miss(prompt, _mj)
                if _pmiss:
                    pose_stat["miss"].append({"idx": s.idx, "axes": _pmiss})
                else:
                    pose_stat["landed"] += 1
            # 识别点是否**真的写进了**本镜提示词（生成侧核验，比看图便宜）
            carry_terms = [cl.carry_clause(slots_by.get(n) or {}, 4) for n in names]
            carry_terms = [c for c in carry_terms if c]
            missing_carry = [c for c in carry_terms if c.lower() not in prompt.lower()]
            _act = " ".join(str(getattr(s, k, "") or "")
                            for k in ("subject_action", "blocking")).strip()
            rep = cl.preflight(
                char_names=names, slots_by_name=slots_by,
                prompt=prompt, figure_seg=(looks[0] if looks else ""), scene_seg="",
                has_ref=bool(s.first_frame_path) or all(lock_of.get(n) for n in names),
                changed=None,
                has_action=bool(_act))
            if missing_carry:
                rep["items"] = [dict(i) for i in rep["items"]]
                rep["items"][0] = dict(rep["items"][0])
                rep["items"][0]["ok"] = False
                rep["items"][0]["why"] = (rep["items"][0].get("why", "")
                                          + f"；缺固定识别点：{'、'.join(missing_carry)}").strip("；")
            for it in rep["items"]:
                if not it["ok"]:
                    pre_fail.append({"idx": s.idx, "k": it["k"], "why": it.get("why", "")})
            summary["pre_ok" if rep["ok"] else "pre_bad"] += 1

            # 出图后：只对已经有 QC 结论的镜做（没跑过质检的镜不编结论）
            try:
                qc = json.loads(s.qc_json or "{}")
            except Exception:
                qc = {}
            if not qc or not str(s.qc_status or "").strip():
                summary["no_qc"] += 1
                continue
            post = cl.post_audit(qc, vl_text="", carry_terms=tuple(carry_terms))
            for it in post["items"]:
                if not it["ok"]:
                    post_fail.append({"idx": s.idx, "k": it["k"], "why": it.get("why", "")})
            summary["post_ok" if post["ok"] else "post_bad"] += 1
            if not post["ok"]:
                d = cl.diagnose(post["fail_cats"], changed=(), vl_text=str(s.qc_note or ""))
                d.pop("changed", None)
                d["idx"] = s.idx
                devs.append(d)

        # 同类偏差只留一条修法示例，避免 30 镜刷 30 行同样的话
        seen, dev_brief = set(), []
        for d in devs:
            if d["key"] in seen:
                continue
            seen.add(d["key"])
            dev_brief.append({"key": d["key"], "cn": d["cn"], "why": d["why"],
                              "fix": d["fix"], "touch": list(d["touch"]),
                              "keep": list(d["keep"]), "neg": d["neg"],
                              "shots": [x["idx"] for x in devs if x["key"] == d["key"]][:20]})
        return {
            "episode_id": eid, "idx": ep.idx, "project_id": ep.project_id,
            "shots": len(shots), "summary": summary,
            "chars": char_card,
            "pre_fails": pre_fail[:200], "post_fails": post_fail[:200],
            "deviations": dev_brief,
            "pose": pose_stat,
            "pose_axes": cl.pose_axis_options(),
            "checklist": {
                "pre": [{"k": k, "cn": cn, "how": how} for k, cn, how in cl.PRE_ITEMS],
                "post": [{"k": k, "cn": cn, "how": how} for k, cn, how in cl.POST_ITEMS],
                "matrix": [{"k": k, "cn": cn, "how": how} for k, cn, how, _s in cl.CHECK_ITEMS],
                "self_check": list(cl.SELF_CHECK),
            },
            "rules": {"three_part": [f"{k}：{v}" for k, v in cl.THREE_PART],
                      "order": list(cl.ORDER_RULES),
                      "pose": list(cl.POSE_RULES)},
        }


# ---------- 导演台（对齐 RunningHub RHTV 的可视化控件，2026-11-27） ----------

@router.get("/pose-axes")
def pose_axes():
    """#421 图 02 的三轴选项表（头部角度 / 手势 / 全身动作）。

    前端动作控制弹窗用它渲染下拉，避免 UI 自己再抄一份档位名——
    抄一份就会出现"库里改了档位名、界面还是旧的、写进去的值后端不认"。
    """
    return {"axes": consistency_lib.pose_axis_options(),
            "keys": list(consistency_lib.POSE_KEYS),
            "rules": list(consistency_lib.POSE_RULES)}

@router.get("/director/meta")
def director_meta():
    """摄像机控制枚举 + 镜头预设 + 风格库 + 人物调节词条（一次取全，前端本地筛选）。"""
    from . import director
    return director.meta()


# 允许导演台一键写入的镜头字段白名单：只放开"镜头语言"字段，
# 提示词/台词/参考图仍走各自通道，避免按钮误伤内容
_DIRECTOR_FIELDS = {"shot_size", "camera_angle", "camera_move", "camera_speed",
                    "camera_dir", "framing_start", "framing_end", "focal_length",
                    "focus_transition", "transition_in", "character_path",
                    "atmosphere", "needs_end_frame", "light_grade",
                    "camera_motivation", "impact_at", "axis_left", "axis_right", "axis_cross",
                    "light_baseline",
        "contact_kind", "contact", "contact_at", "flare", "fx_off"}


class DirectorApply(BaseModel):
    fields: dict
    reassemble: bool = True     # 写入后立刻整集重组装提示词（零 LLM，秒级）


@router.post("/shots/{sid}/director-apply")
def director_apply(sid: int, body: DirectorApply):
    """导演台按钮 → 镜头字段：一次写入并重算本集提示词，让"点一下"真的改变出图。"""
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        applied = {}
        for k, v in (body.fields or {}).items():
            if k not in _DIRECTOR_FIELDS:
                continue
            if k == "needs_end_frame":
                s.needs_end_frame = int(bool(v))
            elif k == "light_grade":
                # 光影/色彩预设只认已登记的 key，空串=跟随项目（防止前端拼错变死值）
                from .light_grades import GRADE_BY_KEY
                val = str(v or "").strip()
                if val and val not in GRADE_BY_KEY:
                    continue
                s.light_grade = val
                applied[k] = val
            elif k in ("contact_at", "impact_at"):
                # 时刻列是 Float：前端可能传数字也可能传 "1.8"，统一转 float，
                # 0/空 → None（None 才是"交给程序自动取时刻"）
                try:
                    setattr(s, k, (float(v) or None) if str(v).strip() else None)
                except (TypeError, ValueError):
                    continue
                applied[k] = v
            elif isinstance(v, str):
                if hasattr(s, k):
                    setattr(s, k, v[:200])
            applied[k] = v
        # 位移型运镜/人物轨迹自动挂尾帧（i2v 双帧需要终点）
        if "camera_move" in applied or "character_path" in applied:
            s.needs_end_frame = 1 if ((s.camera_move or "固定") in MOVING_CAMERA
                                      or (s.character_path or "").strip()) else 0
        db.commit()
        ep = db.get(Episode, s.episode_id)
        n = 0
        if body.reassemble and ep:
            p = db.get(Project, ep.project_id)
            n = script_service.reassemble_episode_prompts(
                db, ep.id, ep.project_id, p.style_preset or "anime_2d",
                bool(p.lifelike), bool(p.lifelike_full))
        db.refresh(s)
        out = _shot_dict(s)
        out["reassembled"] = n
        out["applied"] = applied
        return out


class LightGradeIn(BaseModel):
    grade: str = ""             # 空串=关闭（回到按 tod/light 自动）
    reassemble: bool = True


class BeautyLevelIn(BaseModel):
    level: str = ""             # 空串=按题材自动（glow/fresh/raw）
    reassemble: bool = True


@router.post("/projects/{pid}/beauty-level")
def set_project_beauty_level(pid: int, body: BeautyLevelIn):
    """颜值层（#307）：让角色往「美 / 帅」上靠，而不是往「脏 / 暗 / 糙」上靠。

    纯提示词实现（全本地、不调云端）：写 projects.beauty_level →
    ① 重算全项目角色/场景/道具的 base_prompt（角色板与资产图直接变）→
    ② 零 LLM 重算全部集的镜头提示词（首帧/尾帧/关键帧的"人好看"词块）。
    """
    from .beauty import LEVELS, LABELS, level_of_project
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        lvl = (body.level or "").strip().lower()
        if lvl and lvl not in LEVELS:
            raise HTTPException(400, "颜值档仅支持 glow / fresh / raw，空=自动")
        p.beauty_level = lvl
        db.commit()
        eff = level_of_project(p)
        # ① 存量实体 base_prompt 重算（角色板走 base_prompt，不重算就还是旧脸）
        assets_n = 0
        _lifelike = bool(p.lifelike)
        for etype, model in (("character", Character), ("scene", Scene), ("prop", Prop)):
            for row in db.scalars(select(model).where(model.project_id == pid)).all():
                slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
                if not slots:
                    continue
                if etype == "character":
                    row.base_prompt = assemble_character_design_prompt(
                        slots, p.style_preset, beauty=_blev(p))
                elif etype == "scene":
                    row.base_prompt = assemble_scene_prompt(
                        slots, p.style_preset, _lifelike, fallback_subject=row.name)
                else:
                    row.base_prompt = assemble_prop_prompt(
                        slots, p.style_preset, _lifelike, fallback_subject=row.name)
                assets_n += 1
        db.commit()
        eps_n = shots_n = 0
        if body.reassemble:
            for ep in db.scalars(select(Episode).where(Episode.project_id == pid)).all():
                n = script_service.reassemble_episode_prompts(
                    db, ep.id, pid, p.style_preset or "anime_2d",
                    bool(p.lifelike), bool(p.lifelike_full))
                if n:
                    eps_n += 1
                    shots_n += n
        return {"project_id": pid, "beauty_level": lvl, "beauty_effective": eff,
                "label": LABELS.get(eff, eff), "assets": assets_n,
                "episodes": eps_n, "shots": shots_n}


@router.post("/projects/{pid}/light-grade")
def set_project_light_grade(pid: int, body: LightGradeIn):
    """全片光影/色彩预设（对齐 RHTV 节点底部滤镜条）。

    纯提示词实现：写 projects.light_grade → 零 LLM 重算该项目全部集的首帧/尾帧/
    关键帧提示词。不调云端、不耗 token、不用重新拆解；生成仍走本地底模。
    """
    from .light_grades import GRADE_BY_KEY
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        g = (body.grade or "").strip()
        if g and g not in GRADE_BY_KEY:
            raise HTTPException(400, f"未知的光影预设：{g}")
        p.light_grade = g
        db.commit()
        eps_n = shots_n = 0
        if body.reassemble:
            for ep in db.scalars(select(Episode).where(Episode.project_id == pid)).all():
                n = script_service.reassemble_episode_prompts(
                    db, ep.id, pid, p.style_preset or "anime_2d",
                    bool(p.lifelike), bool(p.lifelike_full))
                if n:
                    eps_n += 1
                    shots_n += n
        return {"project_id": pid, "light_grade": g,
                "episodes": eps_n, "shots": shots_n}


# ---------- 镜头生成（M3：首帧 / 尾帧 / 视频 / 宫格） ----------

class ShotGenBody(BaseModel):
    frame_type: str = "first"      # first | end
    prefer_tier: str | None = None
    duration: int | None = None
    ipa_weight: float | None = None  # IPAdapter 锁脸强度（0.55/0.70/0.85 三档）
    model_key: str | None = None     # 显式指定生成模型（如 vid_h3_turbo 提速档）
    strength: float | None = None    # 白模 img2img denoise（0.72–0.80 建议）
    source: str | None = None        # 白模显式底图（默认本镜首帧）
    resolution: int | None = None    # 3D 白模 latent resolution（默认 3072）
    octree: int | None = None        # 3D 白模八叉树分辨率（默认 256）
    steps: int | None = None         # 3D 白模采样步数（默认 20）
    max_faces: int | None = None     # 3D 白模减面目标（默认 120000，浏览器 previz）
    seed: int | None = None          # 【#310】固定种子：A/B 实测要同一噪声起点才可比
    # 尾帧续接（2026-12-05）：尾帧默认以本镜首帧为底图 img2img，保证首尾同源，
    # 双帧 i2v 才不会在 4 秒里把 A 形变成 B（s10"糊成色块"的根因）。
    end_from_first: bool | None = None   # False = 退回旧行为（独立文生图）
    end_denoise: float | None = None     # 续接重绘强度，默认 0.42
    # ControlNet 构图通道（2026-12-06）：depth 管空间/景别，openpose 管肢体位置。
    # 两路默认都开；mode=off 关全部，depth/pose 只开一路。
    cn_mode: str | None = None           # both | depth | pose | off
    cn_depth: float | None = None        # depth 强度，默认 0.75
    cn_pose: float | None = None         # openpose 强度，默认 0.55
    mesh_source: str | None = None       # Blender 后处理的网格来源：white | body | layered
    cn_hint: str | None = None           # 显式构图 hint 图（默认自动挑：首帧>白模>场景锚）
    cn_from_first: bool | None = None    # False = 不用上一版首帧当 hint
    # 全景镜"场景资产图 init"（2026-12-08）：以场景设计图当 img2img 底图，
    # 环境/灯光与资产图 1:1 一致；denoise 决定"人物能进来多少"。
    scene_init: bool | None = None       # False = 关掉，退回纯文生图
    # 【#354】r2v 参考素材：首帧 + 角色三视图 + 场景主图当 <Picture N> 喂进视频
    video_refs: bool | None = None       # True = 本镜改用 r2v（否则仍走 i2v）
    scene_denoise: float | None = None   # 默认 0.62；人物进不来可提到 0.8 以上
    # 物件镜"道具资产图 init"（2026-12-09）：纸类/物件特写（本镜无人物）以道具
    # 资产主图当 img2img 底图，纸的占比与朝向固定；纸面文字由模型按道具描述直出
    # （#196 起程序贴字已删除，勿再以为后面还有一道贴图层）。
    prop_init: bool | None = None        # False = 关掉
    prop_denoise: float | None = None    # 默认 0.62
    # 复现性：seed 给具体值即复现该构图；fixed_seed=true 用 shot.id 派生定值
    # （同一镜重跑一致，贴字/调光才有意义）。
    seed: int | None = None
    fixed_seed: bool | None = None
    # 首帧视觉质检（2026-12-09）：出完图自动用 qwen3-vl:8b 对照镜头卡看一遍，
    # 不合格换种子重跑；结果写回 shots.qc_status/qc_note（分镜页标红依据）。
    qc: bool | None = None            # False = 本次不出质检
    qc_retry: int | None = None       # 不合格自动重跑次数，默认 1，上限 3
    # 首帧引擎（2026-12-09 定稿）：**只有 Qwen 一条**。传 `sdxl` 不再切通道，
    # 会被降级成 qwen 并在任务进度里写明（A/B 实测 SDXL 同 seed 下结构崩坏，
    # 见 CHANGELOG #178）。留着这个参数是为了兼容旧前端/旧脚本，别让请求 422。
    frame_engine: str | None = None   # qwen | auto（sdxl 已停用，降级 qwen）
    # previz 反哺（2026-12-12）：3D 视口里摆完人点「应用」，就以本镜最新 previz 图当
    # img2img 底图重出首帧 —— 站位/朝向/机位由 3D 锁死，材质与五官交给提示词重画。
    previz_init: bool | None = None       # True = 用 previz 当底图
    previz_denoise: float | None = None   # 重绘强度，默认 0.82（守住站位、重画材质）
    # 【#245】候选制：本次出 N 张（1–4）不同种子的候选，逐张质检按分排序，
    # 最高分自动当选写回首帧，其余留 candidates_json 供人挑。默认 1。
    candidates: int | None = None
    # 【#338】近景/特写镜默认会拿"同角色同景别、QC 已过"的上一张首帧当 img2img 底图
    # （denoise 0.60）。这一档在"同一机位、只换动作"时很好用，但遇到**要新构图**的镜
    # 会把旧构图整段带过来：P18 ep5 s13 动作是"推开尸体露出青铜灯"，底图是蹲姿看灯，
    # denoise 0.6 压不掉，出图里既没尸体也没灯，QC 直接判「道具没入画」。
    # 前端没暴露这个开关，脚本/接口重出这类镜时要显式关掉。
    near_anchor: bool | None = None          # False = 不用近景锚，退回场景弱锚或文生图
    near_anchor_denoise: float | None = None  # 要保留锚但动作幅度大时抬到 0.75–0.85
    # 【#413】近景空镜锚（A 方案）：无人空镜当 init，人物由提示词画进去。
    # 0.62 实测模型完全不画人（Qwen 对 init 结构保留太强），0.82 起才开始长人。
    closeup_anchor: bool | None = None        # False = 跳过近景空镜锚
    closeup_denoise: float | None = None      # 默认见 shot_service（0.85）
    # 方案 A 脸区锁脸（2026-12-29）：出完首帧后只对**脸区**做一次 Qwen img2img，
    # 参考图 = 该角色脸锁特写，把骨相拉回资产板；构图/服装/背景像素不动。
    # 默认关：单镜多花 ~1 分钟。多人镜/脸太小自动跳过（meta 里写明原因）。
    face_lock: bool | None = None           # True = 首帧出完再锁一次脸
    face_lock_denoise: float | None = None  # 默认 0.70（0.30/0.40 几乎不改脸型）
    # 【#429】锁脸快档：True=4 步 Lightning 蒸馏（实测 20 秒/脸），False=25 步成片档（152 秒/脸）。
    # 缺省（None）按 face_lock.FACE_LOCK_FAST（当前 True）走，前端不传也能享受提速。
    face_lock_fast: bool | None = None
    # 【#409】多人镜"先出单人再合成"的开关。合成器按半身人像拼，全景双人镜会被拼成
    # 近景（P45 ep1 s21：卡是全景 1/3 画高，合成后 45%）。这类镜改单次多参考生图。
    multi_compose: bool | None = None
    # 【#429e】手部局部重绘：`hand_qc` 报 issues 的手按手框裁片重画（20 步、不挂蒸馏）。
    # 缺省（None）走后台 `accel.hand_lock`（当前默认关）。每只手 +20~30 秒。
    hand_lock: bool | None = None
    hand_lock_denoise: float | None = None   # 默认 0.55（0.72 留 dup、0.85 直接糊成鬼影）
    hand_lock_max: int | None = None         # 一镜最多修几只，默认 2


@router.post("/shots/{sid}/split-prop")
def split_prop(sid: int, body: dict | None = None):
    """把手部动作镜拆成「人物中景 + 道具定格特写」两镜（#304）。

    只改分镜表（时长、镜号、动作/构图、motion_json），不跑模型；拆完自己再点
    「重出首帧」和「重组装提示词」。拆完总时长不变。
    """
    b = body or {}
    prop = str(b.get("prop") or "").strip()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        if not prop:
            try:
                pl = json.loads(s.props_json or "[]")
            except Exception:
                pl = []
            prop = str((pl or [""])[0] or "")
        if not prop:
            raise HTTPException(400, "这镜没有道具，拆不了道具特写")
        out = shot_service.split_prop_shot(db, s, prop, float(b.get("main_ratio") or 0.6))
        db.commit()
        return {"ok": True, **out}


@router.post("/shots/{sid}/frame")
async def gen_shot_frame(sid: int, body: ShotGenBody | None = None):
    b = body or ShotGenBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        t = TaskRecord(type="shot_frame", status="pending",
                       params_json=json.dumps({"shot_id": sid, "frame_type": b.frame_type,
                                               "ipa_weight": b.ipa_weight,
                                               "end_from_first": b.end_from_first,
                                               "end_denoise": b.end_denoise,
                                               "cn_mode": b.cn_mode,
                                               "cn_depth": b.cn_depth,
                                               "cn_pose": b.cn_pose,
                                               "cn_hint": b.cn_hint,
                                               "cn_from_first": b.cn_from_first,
                                               "scene_init": b.scene_init,
                                               "scene_denoise": b.scene_denoise,
                                               "prop_init": b.prop_init,
                                               "prop_denoise": b.prop_denoise,
                                               "seed": b.seed,
                                               "fixed_seed": b.fixed_seed,
                                               "qc": True if b.qc is None else b.qc,
                                               "qc_retry": 1 if b.qc_retry is None else b.qc_retry,
                                               "previz_init": bool(b.previz_init),
                                               "previz_denoise": b.previz_denoise,
                                               "candidates": max(1, min(4, int(b.candidates or 1))),
                                               "frame_engine": b.frame_engine,
                                               "near_anchor": b.near_anchor,
                                               "near_anchor_denoise": b.near_anchor_denoise,
                                               "closeup_anchor": b.closeup_anchor,
                                               "closeup_denoise": b.closeup_denoise,
                                               "face_lock": bool(b.face_lock),
                                               "face_lock_denoise": b.face_lock_denoise,
                                               "face_lock_fast": b.face_lock_fast,
                                               "hand_lock": b.hand_lock,
                                               "hand_lock_denoise": b.hand_lock_denoise,
                                               "hand_lock_max": b.hand_lock_max,
                                               "multi_compose": b.multi_compose},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_frame"}


class ShotPlateBody(BaseModel):
    """合成图参数（#361）。seed 省略则随机，便于同镜多版挑选。"""
    seed: int | None = None


@router.post("/shots/{sid}/plate")
async def gen_shot_plate(sid: int, body: ShotPlateBody | None = None):
    """出一张本镜的合成图：角色 + 场景 + 道具资产先合成成一张基准图。

    产物落 `shots.composite_path`，首帧会自动以它为 init 做 img2img（denoise 0.32）。
    """
    b = body or ShotPlateBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        t = TaskRecord(type="shot_plate", status="pending",
                       params_json=json.dumps({"shot_id": sid, "seed": b.seed},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_plate"}


class BatchPlateBody(BaseModel):
    redo: bool = False


@router.post("/episodes/{eid}/batch-plates")
async def episode_batch_plates(eid: int, body: BatchPlateBody | None = None):
    """整集批量合成图：默认只补还没合成图的镜头（redo=true 全部重跑）。"""
    b = body or BatchPlateBody()
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "集不存在")
        t = task_queue.create_task(db, "batch_plates",
                                   {"episode_id": eid, "redo": bool(b.redo)})
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "batch_plates"}


class SceneAnglesBody(BaseModel):
    """三空景定标参数（#364 锁空间）。"""
    angles: list[str] | None = None       # 省略 = 正面 + 左前45° + 右反打
    redo: bool = False


@router.post("/scenes/{sid}/angles")
async def scene_angles(sid: int, body: SceneAnglesBody | None = None):
    """出这一场景的三张**空景定标**（正面 / 左前 45° / 右反打）。

    分镜端按镜头卡的 `camera_angle` 自动取对应角度当环境参考（见 craft_rules.pick_scene_angle）。
    """
    b = body or SceneAnglesBody()
    with SessionLocal() as db:
        sc = db.get(Scene, sid)
        if not sc:
            raise HTTPException(404, "场景不存在")
        pid = int(sc.project_id)
        t = task_queue.create_task(db, "scene_angles",
                                   {"project_id": pid, "scene_id": sid,
                                    "angles": b.angles, "redo": bool(b.redo)})
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "scene_angles", "scene_id": sid}


@router.get("/scenes/{sid}/angles")
async def scene_angles_get(sid: int):
    """看这一场景已经定标了哪几个角度（含文件是否存在）。"""
    from .services import craft_rules as craft
    with SessionLocal() as db:
        sc = db.get(Scene, sid)
        if not sc:
            raise HTTPException(404, "场景不存在")
        idx = craft.load_angles(int(sc.project_id), sid)
        out = {}
        for a in craft.ANGLES:
            row = idx.get(a) or {}
            p = str(row.get("path") or "")
            out[a] = {"angle_zh": craft.ANGLE_ZH[a], "path": p,
                      "ok": bool(p and Path(p).is_file())}
        return {"scene_id": sid, "angles": out,
                "missing": [a for a, v in out.items() if not v["ok"]]}


class SceneSlotsBody(BaseModel):
    """G4：adopt=人点「采用」（才会改画面）；revert=摘掉派生键回到原样。"""
    adopt: bool = False
    revert: bool = False


@router.get("/projects/{pid}/asset-slots")
def asset_slots_preview(pid: int):
    """场景结构化槽位预览（只读）。

    三个字段全部**从镜头账本派生**（不是模型填的）：space_type ← shots.int_ext、
    tod ← shots.tod、light_dir ← shots.light。带 support/sources/conflicts，
    冲突的键不给值——硬凑的值会直接进提示词，等于往资产图里塞错的光和空间。
    """
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        rows = asset_slots.preview(db, pid)
    return {"project_id": pid,
            "scenes": rows,
            "n": len(rows),
            "n_derive": sum(1 for r in rows if r["support"] > 0),
            "n_conflict": sum(1 for r in rows if r["conflicts"]),
            "n_lock": sum(1 for r in rows if r["space_lock"] or r["light_lock"])}


@router.post("/scenes/{sid}/asset-slots")
def scene_slots_apply(sid: int, body: SceneSlotsBody | None = None):
    """写回场景派生槽位。默认只记录（不改画面），adopt=True 才让提示词用结构值。

    返回 `added`（提示词里新增的段），人可以直接核对"点了采用到底加了什么"，
    不满意就 revert=1 摘掉。
    """
    b = body or SceneSlotsBody()
    with SessionLocal() as db:
        sc = db.get(Scene, sid)
        if not sc:
            raise HTTPException(404, "场景不存在")
        res = asset_slots.apply_scene(db, sc, adopt=b.adopt, revert=b.revert)
        db.commit()
    return res


class ExtraSlotBody(BaseModel):
    """usage=道具怎么被使用；persona=角色什么脾气。text 给空串=清空该键。"""
    key: str
    text: str = ""
    use_suggest: bool = False


@router.get("/projects/{pid}/slot-suggest")
def slot_suggest_preview(pid: int):
    """道具用途 / 角色人设建议（只读、零 LLM）。

    两个字段拆解从来不给（模型不填），但**都有可用的确定性来源**：
    `usage` ← 镜头账本里这个道具出现镜头的 subject_action；`persona` ← 台词里的
    表演提示（`林越（自嘲）：…`）+ 人物描述里的外形词。规则只负责"词表命中"，
    命中不等于准确，所以默认只出建议，人点「写回」才落库。
    """
    from .services import asset_suggest as suggest
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        res = suggest.preview(db, pid)
    return {"project_id": pid, "props": res["props"], "characters": res["characters"],
            "n_filled": sum(1 for x in res["props"] + res["characters"] if x["current"]),
            "n": len(res["props"]) + len(res["characters"])}


@router.post("/assets/{etype}/{eid}/extra-slot")
def asset_extra_slot(etype: str, eid: int, body: ExtraSlotBody):
    """把 usage / persona 写回资产槽位。

    **只动 prompt_json，不动 base_prompt**：persona 是表演口径、usage 是操作口径，
    塞进外观提示词只会污染设计图。text 传空串=清空；use_suggest=True 取建议值。
    """
    from .services import asset_suggest as suggest
    with SessionLocal() as db:
        if etype == "prop":
            obj = db.get(Prop, eid)
        elif etype == "character":
            obj = db.get(Character, eid)
        else:
            raise HTTPException(400, "etype 只能是 prop / character")
        if not obj:
            raise HTTPException(404, "资产不存在")
        try:
            res = suggest.apply(db, obj, body.key, body.text, body.use_suggest)
        except ValueError as e:
            raise HTTPException(400, str(e))
        db.commit()
    return res


@router.post("/episodes/{eid}/scene-angles")
async def episode_scene_angles(eid: int, body: SceneAnglesBody | None = None):
    """整集三空景定标：给本集用到的每个场景各派一条任务（已齐的跳过）。"""
    from .services import craft_rules as craft
    b = body or SceneAnglesBody()
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "集不存在")
        pid = int(ep.project_id)
        names = {str(getattr(s, "scene_name", "") or "").strip()
                 for s in db.scalars(select(Shot).where(Shot.episode_id == eid)).all()}
        names.discard("")
        scenes = [s for s in db.scalars(select(Scene).where(Scene.project_id == pid)).all()
                  if any(str(s.name or "").strip() and (str(s.name).strip() in n or n in str(s.name).strip())
                         for n in names)]
        todo, ready = [], []
        for sc in scenes:
            idx = craft.load_angles(pid, sc.id)
            have = {a for a in craft.ANGLES
                    if (idx.get(a) or {}).get("path") and Path(str(idx[a]["path"])).is_file()}
            (ready if (have >= set(craft.ANGLES) and not b.redo) else todo).append(sc)
        tids = []
        for sc in todo:
            t = task_queue.create_task(db, "scene_angles",
                                       {"project_id": pid, "scene_id": sc.id,
                                        "angles": b.angles, "redo": bool(b.redo)})
            tids.append(t.id)
    for tid in tids:
        task_queue.spawn_bg(_run_bg(tid))
    return {"task_ids": tids, "dispatched": len(tids),
            "ready": [{"scene_id": s.id, "name": s.name} for s in ready]}


class RetouchBody(BaseModel):
    """局部精修参数（#364 省成本）：只改框内那一小块。"""
    target: str = "frame"                 # frame | plate
    box: list[float] | None = None        # 归一化 [x0,y0,x1,y1]；省略=画面中下 5% 面积
    prompt: str = ""
    negative: str = ""
    denoise: float = 0.32
    apply: bool = True                    # False = 只出图不写回镜头


@router.post("/shots/{sid}/retouch")
async def shot_retouch(sid: int, body: RetouchBody | None = None):
    """局部精修：裁出瑕疵区做 Qwen img2img，羽化贴回，其余 95% 像素原样保留。"""
    b = body or RetouchBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        t = task_queue.create_task(db, "shot_retouch", {
            "shot_id": sid, "target": b.target, "box": b.box, "prompt": b.prompt,
            "negative": b.negative, "denoise": b.denoise, "apply": bool(b.apply)})
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_retouch", "shot_id": sid}


@router.get("/projects/{pid}/anchor-lexicon")
async def anchor_lexicon_get(pid: int):
    """看当前整集固定锚点词库（风格锁 / 每个空间的固定陈设 / 人物外观 / 道具外观）。"""
    from .services import craft_rules as craft
    with SessionLocal() as db:
        pj = db.get(Project, pid)
        if not pj:
            raise HTTPException(404, "项目不存在")
        lx = craft.anchor_lexicon(db, pj)
        return {"project_id": pid, "file": str(craft.anchor_path(pid)), "lexicon": lx}


@router.post("/projects/{pid}/anchor-lexicon")
async def anchor_lexicon_build(pid: int):
    """按当前资产库重建锚点词库（改了角色/场景/道具的固定描述之后要重建一次）。"""
    from .services import craft_rules as craft
    with SessionLocal() as db:
        pj = db.get(Project, pid)
        if not pj:
            raise HTTPException(404, "项目不存在")
        lx = craft.build_anchor_lexicon(db, pj)
        return {"project_id": pid, "file": str(craft.anchor_path(pid)),
                "counts": {k: len(v) if isinstance(v, dict) else 1 for k, v in lx.items()
                           if k in ("space", "characters", "props")}}


class QcBody(BaseModel):
    """视觉质检参数。"""
    retry: int = 0                        # 单镜：不合格自动重跑次数（0=只判不改）
    only_missing: bool | None = None      # 整集：True=只查从未质检的镜头
    include_error: bool = False           # 整集：连上轮判成 error 的一起补检（#306）


@router.post("/shots/{sid}/qc")
async def qc_shot(sid: int, body: QcBody | None = None):
    """对已有首帧单独跑一次视觉质检。retry>0 时不合格会换种子重跑。"""
    b = body or QcBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        if not (s.first_frame_path or "").strip():
            raise HTTPException(400, "本镜还没有首帧：先出首帧再质检")
        t = TaskRecord(type="shot_qc", status="pending",
                       params_json=json.dumps({"shot_id": sid, "shot_idx": s.idx,
                                               "episode_id": s.episode_id,
                                               "retry": b.retry}, ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_qc"}


@router.post("/episodes/{eid}/qc")
async def qc_episode(eid: int, body: QcBody | None = None):
    """整集首帧体检：一次把本集所有已出首帧的镜头过一遍 VL，结果供分镜页标红。"""
    b = body or QcBody()
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        t = TaskRecord(type="episode_qc", status="pending", project_id=ep.project_id,
                       params_json=json.dumps({"episode_id": eid, "episode_idx": ep.idx,
                                               "only_missing": b.only_missing if b.only_missing is not None else True,
                                               "include_error": bool(b.include_error)},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "episode_qc"}


class PrevizOverride(BaseModel):
    name: str = ""
    yaw: float = 0.0     # 整人绕竖轴转角，度；顺时针为正
    dx: float = 0.0      # 站位增量（米，Blender X，画面左右）
    dy: float = 0.0      # 站位增量（米，Blender Y，远近）


class PrevizGenBody(BaseModel):
    overrides: list[PrevizOverride] | None = None


@router.post("/shots/{sid}/previz3d")
async def gen_previz3d_api(sid: int, body: PrevizGenBody | None = None):
    """真 3D previz（Blender）：按镜头卡参数搭空间出体块图。

    与 white-model 的差别：**不要求已有首帧** —— 它是凭空搭出来的，
    所以能在开跑首帧之前先验机位。
    body.overrides：3D 视口里手工调过的整人转向/站位，重渲时按它覆盖自动推断，
    保证"视口里看到的"和"渲出来的图/GLB"是同一套站位。
    """
    b = body or PrevizGenBody()
    ov = []
    for it in (b.overrides or []):
        try:
            nm = str(getattr(it, "name", "") or "").strip()
            if not nm:
                continue
            ov.append({"name": nm,
                       "yaw": round(float(it.yaw or 0), 2),
                       "dx": round(float(it.dx or 0), 3),
                       "dy": round(float(it.dy or 0), 3)})
        except Exception:
            continue
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        ep_idx = None
        if s.episode_id:
            ep = db.get(Episode, s.episode_id)
            ep_idx = ep.idx if ep else None
        t = TaskRecord(type="previz3d", status="pending",
                       params_json=json.dumps({"shot_id": sid, "shot_idx": s.idx,
                                               "episode_id": s.episode_id, "episode_idx": ep_idx,
                                               "overrides": ov,
                                               # 带了 overrides = 视口里的"应用"：
                                               # GLB 是这份姿态的载体，没导出来就等于没应用，
                                               # 宁可报错也不要静默交一张旧网格。
                                               "require_mesh": bool(ov)},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "previz3d"}


@router.get("/shots/{sid}/previz3d")
def previz3d_meta(sid: int):
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        img = shot_service.latest_previz3d(db, sid)
    if not img:
        return {"has": False, "shot_id": sid}
    return {"has": True, "shot_id": sid, "asset_id": img.id,
            "url": f"/api/assets/{img.id}/file?p={s.project_id}",
            "created_at": img.created_at.isoformat() if img.created_at else None}


@router.get("/shots/{sid}/previz3d-file")
def shot_previz3d_file(sid: int):
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
        img = shot_service.latest_previz3d(db, sid)
    if not img:
        raise HTTPException(404, "previz 尚未生成")
    return FileResponse(Path(img.file_path), headers=_NO_STORE)


@router.get("/episodes/{eid}/previz3d")
def episode_previz3d(eid: int):
    with SessionLocal() as db:
        rows = shot_service.previz3d_index(db, eid)
    return {"episode_id": eid, "count": len(rows), "items": rows}


@router.get("/shots/{sid}/previz-mesh")
def previz_mesh_meta(sid: int):
    """本镜 previz 场景 GLB 的元信息（画布 3D 环绕视口读它，取代原白模 mesh）。"""
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        row = shot_service.latest_previz_mesh(db, sid)
    if not row:
        return {"has": False, "shot_id": sid}
    meta = {}
    try:
        meta = json.loads(row.meta_json or "{}")
    except Exception:
        meta = {}
    size = None
    try:
        size = Path(row.file_path).stat().st_size
    except Exception:
        size = None
    return {"has": True, "shot_id": sid, "asset_id": row.id, "bytes": size,
            "url": f"/api/shots/{sid}/previz-mesh-file?v={row.id}",
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "meta": meta}


@router.get("/shots/{sid}/previz-mesh-file")
def shot_previz_mesh_file(sid: int):
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
        row = shot_service.latest_previz_mesh(db, sid)
    if not row:
        raise HTTPException(404, "previz 场景 GLB 尚未生成")
    return FileResponse(Path(row.file_path), media_type="model/gltf-binary", headers=_NO_STORE)


@router.post("/episodes/{eid}/previz3d")
async def gen_episode_previz3d(eid: int, only_missing: int = 1, need_mesh_only: int = 0):
    """整集批量 previz。

    only_missing=1（默认）只排还没有 previz 的镜；need_mesh_only=1 时把
    "有 previz 图但没有场景 GLB"的旧镜也算进来（GLB 是后加的能力，存量
    老图重跑一次才会带上 3D 场景）。only_missing=0 则全量重跑。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "分集不存在")
        shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                           .order_by(Shot.idx)).all()
        have = {}
        if only_missing:
            for it in shot_service.previz3d_index(db, eid):
                have[it["shot_id"]] = it
        tids, skipped = [], []
        for s in shots:
            if only_missing and s.id in have:
                if not need_mesh_only or have[s.id].get("has_mesh"):
                    skipped.append({"shot_id": s.id, "shot_idx": s.idx,
                                    "why": "已有 previz" if not need_mesh_only else "已有 previz + GLB"})
                    continue
            t = TaskRecord(type="previz3d", status="pending",
                           params_json=json.dumps({"shot_id": s.id, "shot_idx": s.idx,
                                                   "episode_id": eid, "episode_idx": ep.idx},
                                                  ensure_ascii=False))
            db.add(t)
            db.commit()
            db.refresh(t)
            tids.append(t.id)
    for tid in tids:
        task_queue.spawn_bg(_run_bg(tid))
    head = tids[-1] if tids else None
    return {"task_id": head, "task_ids": tids, "queued": len(tids),
            "skipped": skipped, "task_type": "previz3d"}


# ---------- #213 线控运镜（camera rig） ----------
class CameraRigBody(BaseModel):
    spec: dict = {}          # 完整 spec；缺项由 camera_rig.normalize 补默认
    preset: str = ""         # 只传 preset 时按预设铺一份 spec（前端"点一下就套"）


def _rig_response(db, s) -> dict:
    from .services import camera_rig
    raw = shot_service.shot_rig(s)
    spec = camera_rig.normalize(raw, s.duration) if raw else None
    video = getattr(s, "camera_rig_video", "") or ""
    has_video = bool(video) and Path(video).is_file()
    return {
        "shot_id": s.id, "has": bool(spec), "spec": spec,
        "presets": camera_rig.PRESETS, "eases": sorted(camera_rig.EASES),
        "description": camera_rig.describe_zh(spec) if spec else "",
        "prompt": camera_rig.prompt_en(spec, s.framing_start or "", s.framing_end or "") if spec else "",
        "fields": camera_rig.apply_fields(spec) if spec else {},
        "has_video": has_video,
        "video_url": f"/api/shots/{s.id}/camera-rig-file?v={int(Path(video).stat().st_mtime)}"
                     if has_video else "",
        "duration": s.duration,
    }


@router.get("/shots/{sid}/camera-rig")
def get_camera_rig(sid: int):
    """本镜线控运镜 spec + 全部预设（前端导演台渲染滑块与路径图用）。"""
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        return _rig_response(db, s)


@router.put("/shots/{sid}/camera-rig")
def put_camera_rig(sid: int, body: CameraRigBody):
    """保存线控 spec（不动提示词）。写提示词走下面的 /apply。"""
    from .services import camera_rig
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        spec = body.spec or {}
        if body.preset and not spec:
            spec = camera_rig.preset_spec(body.preset, s.duration)
        rig = camera_rig.normalize(spec, s.duration)
        s.camera_rig_json = json.dumps(rig, ensure_ascii=False)
        db.commit()
        db.refresh(s)
        return _rig_response(db, s)


@router.post("/shots/{sid}/camera-rig/apply")
def apply_camera_rig(sid: int):
    """把线控 spec 落到运镜字段并重算本集提示词（零 LLM，秒级）。

    为什么要两步（保存 / 应用）：滑块拖动过程会连发 PUT，但"写提示词"要重算整集，
    不能跟着每一次拖动跑。用户调完点「写入运镜」才走这里。
    """
    from .services import camera_rig
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        rig = shot_service.shot_rig(s)
        if not rig:
            raise HTTPException(400, "本镜还没有线控运镜参数")
        rig = camera_rig.normalize(rig, s.duration)
        fields = camera_rig.apply_fields(rig)
        for k, v in fields.items():
            setattr(s, k, v)
        s.camera_rig_json = json.dumps(rig, ensure_ascii=False)
        # 位移型运镜要尾帧：起终景别不同、或机位真的在动，都等于"画面会变"，尾帧必须出
        s.needs_end_frame = 1 if (s.framing_start != s.framing_end
                                  or fields["camera_move"] != "固定") else 0
        db.commit()
        ep = db.get(Episode, s.episode_id) if s.episode_id else None
        n = 0
        if ep:
            project = db.get(Project, s.project_id)
            try:
                n = script_service.reassemble_episode_prompts(
                    db, ep.id, s.project_id, getattr(project, "style_preset", "anime_2d") or "anime_2d",
                    bool(getattr(project, "lifelike", 1)),
                    bool(getattr(project, "lifelike_full", 0)))
            except Exception as e:
                # 提示词重算失败不该把已经写好的字段回滚（用户能在提示词页手动补）
                return {"ok": True, "fields": fields, "reassembled": 0,
                        "warning": f"字段已写入，但提示词重算失败：{e}"}
        return {"ok": True, "fields": fields, "reassembled": n}


@router.post("/shots/{sid}/camera-rig/preview")
async def gen_camera_rig_preview(sid: int):
    """渲一条线控运镜预览片（Blender 逐帧机位，本地算力，不调云端）。"""
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        if not shot_service.shot_rig(s):
            raise HTTPException(400, "先保存线控运镜参数，再出预览片")
        ep_idx = None
        if s.episode_id:
            ep = db.get(Episode, s.episode_id)
            ep_idx = ep.idx if ep else None
        t = TaskRecord(type="camera_rig", status="pending", project_id=s.project_id,
                       params_json=json.dumps({"shot_id": sid, "shot_idx": s.idx,
                                               "episode_id": s.episode_id, "episode_idx": ep_idx},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "camera_rig"}


@router.get("/shots/{sid}/camera-rig-file")
def shot_camera_rig_file(sid: int):
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
        path = getattr(s, "camera_rig_video", "") or ""
    if not path or not Path(path).is_file():
        raise HTTPException(404, "线控运镜预览片尚未生成")
    return FileResponse(Path(path), media_type="video/mp4", headers=_NO_STORE)


def _active_character_mesh_task(db, task_type: str, cid: int):
    """同角色同类型已有排队/运行任务时复用，避免连点生成多份重复 GLB。"""
    rows = db.scalars(select(TaskRecord).where(
        TaskRecord.type == task_type,
        TaskRecord.status.in_(("pending", "running", "paused"))
    ).order_by(TaskRecord.id.desc())).all()
    for r in rows:
        try:
            p = json.loads(r.params_json or "{}")
        except Exception:
            continue
        if int(p.get("character_id") or 0) == int(cid):
            return r
    return None


@router.post("/characters/{cid}/white-mesh")
async def gen_character_white_mesh_api(cid: int, body: ShotGenBody | None = None):
    """角色全身 3D 白模：角色设计板中间整身 → Hunyuan3D 重建 → Blender 式黏土 GLB。"""
    b = body or ShotGenBody()
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        active = _active_character_mesh_task(db, "character_white_mesh", cid)
        if active:
            return {"task_id": active.id, "task_type": "character_white_mesh", "dedup": True}
        rows = [i for i in db.scalars(
            select(AssetImage).where(AssetImage.project_id == c.project_id,
                                     AssetImage.kind == "base_look").order_by(AssetImage.id.desc())).all()
            if json.loads(i.meta_json or "{}").get("entity_type") == "character"
            and json.loads(i.meta_json or "{}").get("entity_id") == cid]
        if not rows:
            raise HTTPException(400, "该角色还没有设计图：先渲染一张角色设计图")
        t = TaskRecord(type="character_white_mesh", status="pending", project_id=c.project_id,
                       params_json=json.dumps({"character_id": cid,
                                               "resolution": b.resolution, "octree": b.octree,
                                               "steps": b.steps, "max_faces": b.max_faces},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "character_white_mesh"}


@router.get("/characters/{cid}/white-mesh")
def character_white_mesh_meta(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        row = shot_service.latest_character_white_mesh(db, cid)
        if not row:
            return {"has": False, "character_id": cid}
        if not Path(row.file_path or "").is_file():
            return {"has": False, "character_id": cid, "reason": "asset_file_missing"}
        meta = json.loads(row.meta_json or "{}")
    return {"has": True, "character_id": cid, "asset_id": row.id,
            "url": f"/api/characters/{cid}/white-mesh-file?v={row.id}",
            "faces": meta.get("faces"), "vertices": meta.get("vertices"),
            "bytes": meta.get("bytes"), "name": c.name,
            "created_at": row.created_at.isoformat() if row.created_at else None}


@router.get("/characters/{cid}/white-mesh-file")
def character_white_mesh_file(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404)
        row = shot_service.latest_character_white_mesh(db, cid)
    if not row:
        raise HTTPException(404, "角色 3D 白模尚未生成")
    p = Path(row.file_path or "")
    if not p.is_file():
        raise HTTPException(404, "角色 3D 白模文件已丢失，请重新生成")
    return FileResponse(p, media_type="model/gltf-binary", headers=_NO_STORE)


@router.post("/characters/{cid}/layered-mesh")
async def gen_character_layered_mesh_api(cid: int, body: ShotGenBody | None = None):
    """角色分层服装白模：素体 + 衬衫/围裙/白鞋/短发独立层 → 可分解 GLB。"""
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        active = _active_character_mesh_task(db, "character_layered_mesh", cid)
        if active:
            return {"task_id": active.id, "task_type": "character_layered_mesh", "dedup": True}
        if not shot_service.latest_character_mpfb_body(db, cid):
            raise HTTPException(400, "该角色还没有 MPFB 人体：先点「🧬 MPFB 人体」生成一版，再做着衣分层")
        t = TaskRecord(type="character_layered_mesh", status="pending", project_id=c.project_id,
                       params_json=json.dumps({"character_id": cid}, ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "character_layered_mesh"}


@router.get("/characters/{cid}/layered-mesh")
def character_layered_mesh_meta(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        row = shot_service.latest_character_layered_mesh(db, cid)
        if not row:
            return {"has": False, "character_id": cid, "kind": "layered"}
        if not Path(row.file_path or "").is_file():
            return {"has": False, "character_id": cid, "kind": "layered",
                    "reason": "asset_file_missing"}
        meta = json.loads(row.meta_json or "{}")
    return {"has": True, "character_id": cid, "kind": "layered", "asset_id": row.id,
            "url": f"/api/characters/{cid}/layered-mesh-file?v={row.id}",
            "faces": meta.get("faces"), "vertices": meta.get("vertices"),
            "bytes": meta.get("bytes"), "name": c.name,
            "topology": meta.get("topology"), "layer_count": meta.get("layer_count"),
            "layer_names": meta.get("layer_names"),
            "body_source": meta.get("body_source"), "warning": meta.get("warning") or "",
            "created_at": row.created_at.isoformat() if row.created_at else None}


@router.get("/characters/{cid}/layered-mesh-file")
def character_layered_mesh_file(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404)
        row = shot_service.latest_character_layered_mesh(db, cid)
    if not row:
        raise HTTPException(404, "角色分层服装白模尚未生成")
    p = Path(row.file_path or "")
    if not p.is_file():
        raise HTTPException(404, "角色分层服装白模文件已丢失，请重新生成")
    return FileResponse(p, media_type="model/gltf-binary", headers=_NO_STORE)


class MpfbBodyReq(BaseModel):
    """MPFB 人体的体型参数。以前这里复用 ShotGenBody，而 ShotGenBody 里根本没有
    gender/age/muscle/weight/target_height，所以不管前端传什么都会落 DEFAULT_PARAMS
    （1.72m、偏男），两个人出成一样高、一样的体型。现在每个字段都能单独按角色传。"""
    gender: float | None = None          # 0..1，>0.5 偏男
    age: float | None = None
    muscle: float | None = None
    weight: float | None = None
    height: float | None = None          # MakeHuman 身高宏参数（0..1，比例用）
    proportions: float | None = None
    target_height: float | None = None   # 米（1.75 = 老陈）
    chest_flatten: float | None = None
    asian: float | None = None
    caucasian: float | None = None
    mpfb_gender: float | None = None     # 旧前端用的别名


_BODY_KEYS = ("gender", "age", "muscle", "weight", "height", "proportions",
              "target_height", "chest_flatten", "asian", "caucasian")


@router.post("/characters/{cid}/mpfb-body")
async def gen_character_mpfb_body_api(cid: int, body: MpfbBodyReq | None = None):
    """MPFB 参数化人体替身（#211）：干净四边面 + 标准骨架（含手指/表情骨）。

    这不是"照这张图拟合"，脸是通用脸——定位是走位 / 构图 / 动作预演。
    不传参数时按这个角色自己的槽位推（`mpfb_params_for`）：性别、年龄、胖瘦、人种，
    以及槽位里写的 163cm / 175cm。
    """
    b = body or MpfbBodyReq()
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        active = _active_character_mesh_task(db, "character_mpfb_body", cid)
        if active:
            return {"task_id": active.id, "task_type": "character_mpfb_body", "dedup": True}
        params = {"character_id": cid}
        for k in _BODY_KEYS:
            v = getattr(b, k, None)
            if v is not None:
                params[k] = float(v)
        if params.get("gender") is None and (b.mpfb_gender is not None):
            params["gender"] = float(b.mpfb_gender)
        t = TaskRecord(type="character_mpfb_body", status="pending", project_id=c.project_id,
                       params_json=json.dumps(params, ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "character_mpfb_body"}


@router.get("/characters/{cid}/mpfb-body")
def character_mpfb_body_meta(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        row = shot_service.latest_character_mpfb_body(db, cid)
        if not row:
            return {"has": False, "character_id": cid, "kind": "mpfb"}
        if not Path(row.file_path or "").is_file():
            return {"has": False, "character_id": cid, "kind": "mpfb",
                    "reason": "asset_file_missing"}
        meta = json.loads(row.meta_json or "{}")
    return {"has": True, "character_id": cid, "kind": "mpfb", "asset_id": row.id,
            "url": f"/api/characters/{cid}/mpfb-body-file?v={row.id}",
            "faces": meta.get("faces"), "vertices": meta.get("vertices"),
            "bones": meta.get("bone_count") or len(meta.get("bones") or []),
            "bone_names": meta.get("bones"), "rig": meta.get("rig"),
            "body_params": meta.get("body_params"), "height": meta.get("height"),
            "poses": meta.get("poses") or [],
            "pose_previews": meta.get("pose_previews") or {},
            "pose_urls": {k: f"/api/characters/{cid}/mpfb-pose/{k}?v={row.id}"
                          for k in (meta.get("pose_previews") or {})},
            "name": c.name,
            "created_at": row.created_at.isoformat() if row.created_at else None}


@router.get("/characters/{cid}/mpfb-pose/{pose}")
def character_mpfb_pose(cid: int, pose: str):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404)
        row = shot_service.latest_character_mpfb_body(db, cid)
    if not row:
        raise HTTPException(404, "角色的 MPFB 人体尚未生成")
    meta = json.loads(row.meta_json or "{}")
    p = Path(((meta.get("pose_previews") or {}).get(pose)) or "")
    if not p.is_file():
        raise HTTPException(404, f"姿势 {pose} 的预览图不存在")
    return FileResponse(p, media_type="image/png", headers=_NO_STORE)


@router.get("/characters/{cid}/mpfb-body-file")
def character_mpfb_body_file(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404)
        row = shot_service.latest_character_mpfb_body(db, cid)
    if not row:
        raise HTTPException(404, "角色的 MPFB 人体尚未生成")
    p = Path(row.file_path or "")
    if not p.is_file():
        raise HTTPException(404, "MPFB 人体文件已丢失，请重新生成")
    return FileResponse(p, media_type="model/gltf-binary", headers=_NO_STORE)


@router.post("/characters/{cid}/blender-mesh")
async def gen_character_blender_mesh_api(cid: int, body: ShotGenBody | None = None):
    """角色网格进 Blender：保守档后处理 + 19 骨绑骨 + 姿势预览（#209）。

    source: white（外壳）/ body（素体，默认）/ layered（分层）。素体的绑定质量明显最好。
    """
    b = body or ShotGenBody()
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        active = _active_character_mesh_task(db, "character_blender_mesh", cid)
        if active:
            return {"task_id": active.id, "task_type": "character_blender_mesh", "dedup": True}
        source = (getattr(b, "mesh_source", None) or "body").lower()
        if source not in ("white", "body", "layered"):
            source = "body"
        t = TaskRecord(type="character_blender_mesh", status="pending", project_id=c.project_id,
                       params_json=json.dumps({"character_id": cid, "source": source},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "character_blender_mesh"}


@router.get("/characters/{cid}/blender-mesh")
def character_blender_mesh_meta(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404, "角色不存在")
        row = shot_service.latest_character_blender_mesh(db, cid)
        if not row:
            return {"has": False, "character_id": cid, "kind": "blender"}
        if not Path(row.file_path or "").is_file():
            return {"has": False, "character_id": cid, "kind": "blender",
                    "reason": "asset_file_missing"}
        meta = json.loads(row.meta_json or "{}")
    return {"has": True, "character_id": cid, "kind": "blender", "asset_id": row.id,
            "url": f"/api/characters/{cid}/blender-mesh-file?v={row.id}",
            "faces": meta.get("faces"), "vertices": meta.get("vertices"),
            "bones": meta.get("bones"), "rig": meta.get("rig"),
            "mesh_source": meta.get("mesh_source"),
            "poses": meta.get("poses") or [],
            "pose_previews": meta.get("pose_previews") or {},
            "pose_urls": {k: f"/api/characters/{cid}/blender-pose/{k}?v={row.id}"
                          for k in (meta.get("pose_previews") or {})},
            "post_params": meta.get("post_params"),
            "name": c.name,
            "created_at": row.created_at.isoformat() if row.created_at else None}


@router.get("/characters/{cid}/blender-pose/{pose}")
def character_blender_pose(cid: int, pose: str):
    """Blender 离线渲的姿势图：前端 3D 视口里拿它当"骨骼驱动效果"的对照。"""
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404)
        row = shot_service.latest_character_blender_mesh(db, cid)
    if not row:
        raise HTTPException(404, "角色的 Blender 网格尚未生成")
    meta = json.loads(row.meta_json or "{}")
    p = Path(((meta.get("pose_previews") or {}).get(pose)) or "")
    if not p.is_file():
        raise HTTPException(404, f"姿势 {pose} 的预览图不存在")
    return FileResponse(p, media_type="image/png", headers=_NO_STORE)


@router.get("/characters/{cid}/blender-mesh-file")
def character_blender_mesh_file(cid: int):
    with SessionLocal() as db:
        c = db.get(Character, cid)
        if not c:
            raise HTTPException(404)
        row = shot_service.latest_character_blender_mesh(db, cid)
    if not row:
        raise HTTPException(404, "角色的 Blender 网格尚未生成")
    p = Path(row.file_path or "")
    if not p.is_file():
        raise HTTPException(404, "角色的 Blender 网格文件已丢失，请重新生成")
    return FileResponse(p, media_type="model/gltf-binary", headers=_NO_STORE)


@router.post("/shots/{sid}/video")
async def gen_shot_video_api(sid: int, body: ShotGenBody | None = None):
    b = body or ShotGenBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        # 实测判死的档在提交时就挡回去（models.yaml `broken: true`）：
        # 原来只靠 pick_model 在后台任务里抛错，接口先回 200、任务再 failed，
        # 前端看到的是"任务失败"而不是"这档不能用"。ref2va_w6a8 就属于这种情况。
        # 【#429p】已从候选摘除的档（pika6 两档）不报 400：老前端缓存 / 手工脚本 / 旧任务
        # 参数里可能还带着这两个键，直接挡回去等于用户对着一个"看不懂的错误"干瞪眼。
        # 统一换成默认档跑，并把换档原因随响应带回去（前端弹提示）。
        _note = ""
        if b.model_key:
            _resolved, _note = shot_service.resolve_video_model(b.model_key)
            if _note:
                logger.warning("[#429p] 视频档 %s 已摘除，回落 %s", b.model_key, _resolved)
                b.model_key = _resolved
        if b.model_key:
            _bm = (registry().get("models") or {}).get(b.model_key) or {}
            if _bm.get("broken"):
                raise HTTPException(400, _bm.get("broken_reason")
                                    or f"模型 {b.model_key} 已被禁用（实测出片损坏）")
        t = TaskRecord(type="shot_video", status="pending",
                       params_json=json.dumps({"shot_id": sid, "prefer_tier": b.prefer_tier,
                                               "duration": b.duration,
                                               "model_key": b.model_key,
                                               "model_note": _note,
                                               "video_refs": bool(b.video_refs),
                                               "seed": b.seed}, ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_video", "note": _note}


class ShotRetakeBody(BaseModel):
    """#354 区间重拍：只重做 start..end 这几秒，整条片原位回写。"""
    start: float = 0.0
    end: float = 0.0
    mode: str = "video + audio (redo the moment)"
    prompt: str | None = None      # 不给就用本镜 video_prompt
    seed: int | None = None
    steps: int | None = None       # 默认 25，必须与出原片时一致
    sampler: str | None = None     # 默认 res_multistep


@router.post("/shots/{sid}/retake")
async def retake_shot_video_api(sid: int, body: ShotRetakeBody):
    """复刻导演台 Retake：改一处缺陷不再整镜重出 20 分钟。"""
    if body.end <= body.start:
        raise HTTPException(400, "区间不合法：end 必须大于 start")
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        if not (s.video_path or ""):
            raise HTTPException(400, "本镜还没有视频，先出整镜")
        t = TaskRecord(type="shot_retake", status="pending",
                       params_json=json.dumps({
                           "shot_id": sid, "start": body.start, "end": body.end,
                           "mode": body.mode, "prompt": body.prompt,
                           "seed": body.seed or 0, "steps": body.steps,
                           "sampler": body.sampler}, ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_retake"}


@router.post("/shots/{sid}/talk")
async def gen_shot_talk_api(sid: int, body: ShotGenBody | None = None):
    """音频驱动说话镜（InfiniteTalk）：首帧+台词配音 → 口型跟音频的说话视频。"""
    b = body or ShotGenBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        if not (s.dialogue or "").strip():
            raise HTTPException(400, "本镜没有台词，先在镜头卡里填写台词再生成说话镜头")
        t = TaskRecord(type="shot_talk", status="pending",
                       params_json=json.dumps({"shot_id": sid}, ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_talk"}


@router.post("/shots/{sid}/grid")
async def gen_shot_grid(sid: int, body: ShotGenBody | None = None):
    b = body or ShotGenBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        t = TaskRecord(type="grid9", status="pending",
                       params_json=json.dumps({"shot_id": sid, "ipa_weight": b.ipa_weight},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "grid9"}


class ChainNextBody(BaseModel):
    strength: float | None = None     # 接力重绘幅度 0.2-0.5，默认 0.35


@router.post("/shots/{sid}/chain-next")
async def chain_next_frame(sid: int, body: ChainNextBody | None = None):
    """镜头接力：本镜末帧（尾帧优先，否则视频末帧）→ 下一镜首帧 img2img，
    构图光影连贯，人物位置自然衔接。"""
    b = body or ChainNextBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        t = TaskRecord(type="shot_chain", status="pending",
                       params_json=json.dumps({"shot_id": sid, "strength": b.strength},
                                              ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_chain"}


class ExtendBody(BaseModel):
    seconds: int = 3                  # 续写时长（方言层按模型上限收口）


@router.post("/shots/{sid}/extend-video")
async def extend_shot_video_api(sid: int, body: ExtendBody | None = None):
    """镜内续写：本镜视频末帧 → 续写一段 i2v → ffmpeg 拼接，单镜时长不够时用。"""
    b = body or ExtendBody()
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404, "镜头不存在")
        t = TaskRecord(type="shot_extend", status="pending",
                       params_json=json.dumps({"shot_id": sid, "seconds": b.seconds,
                                               "prefer_tier": None}, ensure_ascii=False))
        db.add(t)
        db.commit()
        db.refresh(t)
        tid = t.id
    task_queue.spawn_bg(_run_bg(tid))
    return {"task_id": tid, "task_type": "shot_extend"}


class GridPickBody(BaseModel):
    cell_path: str


@router.post("/shots/{sid}/pick-grid-cell")
async def pick_grid_cell(sid: int, body: GridPickBody):
    with SessionLocal() as db:
        return await shot_service.pick_grid_cell(db, None, {"shot_id": sid, "cell_path": body.cell_path})


@router.get("/shots/{sid}/candidates")
def shot_candidates(sid: int):
    """候选列表（#245）：每张候选的分数/判定/是否选中。"""
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
        try:
            rows = json.loads(s.candidates_json or "[]")
        except Exception:
            rows = []
        for r in rows:
            if isinstance(r, dict):
                r["url"] = f"/api/shots/{sid}/candidate-file?path={r.get('path', '')}"
                r["name"] = Path(str(r.get("path") or "")).name
        return {"shot_id": sid, "selected": s.first_frame_path or "", "candidates": rows}


@router.get("/shots/{sid}/candidate-file")
def shot_candidate_file(sid: int, path: str = ""):
    """按路径取候选图（只允许本项目产物目录内的文件）。"""
    from .scope_middleware import path_allowed
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
    raw = (path or "").strip()
    if not raw or not Path(raw).is_file():
        raise HTTPException(404, "候选图不存在")
    ok, why = path_allowed(s.project_id, raw)
    if not ok:
        print(f"[#245] 拦下跨项目候选图：{Path(raw).name} — {why}")
        raise HTTPException(404, "该文件不属于本项目")
    return FileResponse(Path(raw), headers=_NO_STORE)


class CandidatePickIn(BaseModel):
    path: str = ""


@router.post("/shots/{sid}/select-candidate")
def shot_select_candidate(sid: int, body: CandidatePickIn):
    """把某张候选定为这一镜的首帧（原候选全部保留，可来回切）。"""
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
        try:
            rows = json.loads(s.candidates_json or "[]")
        except Exception:
            rows = []
        hit = next((r for r in rows if str(r.get("path")) == body.path), None)
        if hit is None:
            raise HTTPException(400, "这张不是本镜的候选")
        if not Path(body.path).is_file():
            raise HTTPException(400, "候选文件已丢失")
        # 【#361②】合成图候选：点它 = 把这张换回本镜的合成图底图（不是当首帧），
        # 用来在"有/无景别硬约束"两版之间来回切，切完重出首帧即可。
        if str(hit.get("kind") or "") == "plate":
            prev = (s.composite_path or "").strip()
            s.composite_path = body.path
            # 换底图＝两张互换：新选的从候选里拿走，旧底图放回候选，避免同一张
            # 既当底图又躺在候选里（点两次会看起来"没反应"）
            rows = [r for r in rows if str(r.get("path")) not in (body.path, prev)]
            if prev and prev != body.path and Path(prev).is_file():
                rows.insert(0, {"path": prev, "score": 0, "verdict": "plate",
                                "note": "上一版合成图", "selected": False,
                                "kind": "plate"})
            s.candidates_json = json.dumps(rows, ensure_ascii=False)
            db.commit()
            return {"shot_id": sid, "composite": body.path}
        for r in rows:
            r["selected"] = (str(r.get("path")) == body.path)
        s.candidates_json = json.dumps(rows, ensure_ascii=False)
        s.first_frame_path = body.path
        s.qc_status = str(hit.get("verdict") or "pass")[:12]
        s.qc_note = (str(hit.get("note") or "") + "（人工选定候选）")[:400]
        s.status = "first_ready"
        db.commit()
        return {"shot_id": sid, "selected": body.path}


@router.get("/shots/{sid}/frame-file")
def shot_frame_file(sid: int, which: str = "first"):
    from .scope_middleware import path_allowed
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
    # 2026-11-29 修复：原来先 Path(path or "") 再判空——Path("") 是 "."，exists() 恒真，
    # 于是"本镜没有尾帧"时会拿目录去 FileResponse，直接 500 而不是 404。
    raw = (s.end_frame_path or "") if which == "end" else (s.first_frame_path or "")
    if not raw.strip() or not Path(raw).is_file():
        raise HTTPException(404, "帧图尚未生成")
    # #188 第二重边界：id 对上还不够，文件也得落在本项目目录里
    ok, why = path_allowed(s.project_id, raw)
    if not ok:
        print(f"[#188] 拦下跨项目帧图：s{s.idx} {Path(raw).name} — {why}")
        raise HTTPException(404, "该文件不属于本项目")
    return FileResponse(Path(raw), headers=_NO_STORE)


@router.get("/shots/{sid}/video-file")
def shot_video_file(sid: int):
    from .scope_middleware import path_allowed
    with SessionLocal() as db:
        s = db.get(Shot, sid)
        if not s:
            raise HTTPException(404)
    # 同上：Path("") 会变成当前目录，必须先用原始字符串判空
    raw = (s.video_path or "").strip()
    if not raw or not Path(raw).is_file():
        raise HTTPException(404, "视频尚未生成")
    ok, why = path_allowed(s.project_id, raw)
    if not ok:
        print(f"[#188] 拦下跨项目视频：s{s.idx} {Path(raw).name} — {why}")
        raise HTTPException(404, "该文件不属于本项目")
    return FileResponse(Path(raw), media_type="video/mp4", headers=_NO_STORE)


@router.get("/shots/{sid}/artifact-meta")
def shot_artifact_meta(sid: int):
    """读该镜产物的 `.meta.json` 侧车（#191，对齐 Tela 的产物元数据）。

    三级回退：磁盘侧车 → 库里 AssetImage.meta_json → 只报文件名。
    为什么要有这个端点：侧车是给人看的（打开目录就能读），前端镜头卡想显示
    「这条片用了什么模型/多少帧」时不该去扫目录，统一从这里拿。
    """
    with SessionLocal() as db:
        shot = db.get(Shot, sid)
        if not shot:
            raise HTTPException(404, "镜头不存在")
        out: dict = {}
        for label, raw in (("first", shot.first_frame_path),
                           ("end", shot.end_frame_path),
                           ("video", shot.video_path)):
            raw = (raw or "").strip()
            if not raw:
                continue
            side = Path(raw).with_suffix(".meta.json")
            if side.is_file():
                try:
                    out[label] = json.loads(side.read_text(encoding="utf-8"))
                    continue
                except Exception:
                    pass
            row = db.scalar(select(AssetImage).where(
                AssetImage.project_id == shot.project_id,
                AssetImage.file_path == raw).limit(1))
            if row and row.meta_json:
                try:
                    out[label] = json.loads(row.meta_json)
                except Exception:
                    out[label] = {"raw": row.meta_json}
            else:
                out[label] = {"file": Path(raw).name, "note": "旧产物，没有侧车"}
        return {"shot_id": sid, "artifacts": out}


@router.get("/shots/{sid}/grid")
def shot_grid_meta(sid: int):
    """返回该镜最近一次九宫格的单元格列表（前端刷新后仍能选格）。

    宫格仅支持动漫/国潮/3D 族；写实等其他风格下不返回历史宫格，
    避免风格切换后旧资产继续出现在新风格分镜卡上。
    """
    from .style_presets import style_family
    with SessionLocal() as db:
        shot = db.get(Shot, sid)
        if not shot:
            raise HTTPException(404, "镜头不存在")
        fam = style_family(
            (db.get(Project, shot.project_id).style_preset if db.get(Project, shot.project_id) else "") or "")
        if fam not in ("anime", "paint", "3d"):
            return {"grid_path": "", "cells": []}
        # #188：按项目收口——宫格靠 meta.shot_id 匹配，id 复用后会拿到别项目的九宫格
        rows = db.scalars(select(AssetImage).where(
            AssetImage.project_id == shot.project_id,
            AssetImage.kind == "grid9").order_by(AssetImage.id.desc())).all()
        for r in rows:
            meta = json.loads(r.meta_json or "{}")
            if meta.get("shot_id") == sid:
                return {"grid_path": r.file_path, "cells": meta.get("cells", [])}
    return {"grid_path": "", "cells": []}


@router.get("/shots/{sid}/cell-file")
def shot_cell_file(sid: int, i: int = 0):
    with SessionLocal() as db:
        from .style_presets import style_family
        shot = db.get(Shot, sid)
        if not shot:
            raise HTTPException(404, "镜头不存在")
        fam = style_family(
            (db.get(Project, shot.project_id).style_preset if db.get(Project, shot.project_id) else "") or "")
        if fam not in ("anime", "paint", "3d"):
            raise HTTPException(404, "当前风格不支持宫格")
        rows = db.scalars(select(AssetImage).where(
            AssetImage.project_id == shot.project_id,
            AssetImage.kind == "grid9").order_by(AssetImage.id.desc())).all()
        for r in rows:
            meta = json.loads(r.meta_json or "{}")
            if meta.get("shot_id") == sid:
                cells = meta.get("cells", [])
                if 0 <= i < len(cells) and Path(cells[i]).exists():
                    from .scope_middleware import path_allowed
                    ok, why = path_allowed(shot.project_id, cells[i])
                    if not ok:
                        print(f"[#188] 拦下跨项目宫格：s{shot.idx} — {why}")
                        raise HTTPException(404, "该文件不属于本项目")
                    return FileResponse(cells[i])
    raise HTTPException(404, "宫格尚未生成")


@router.get("/dialects")
def list_dialects():
    from .services.dialects import MAX_SECONDS
    return [{"family": k, "max_seconds": v} for k, v in MAX_SECONDS.items()]


# ---------- 配音与成片（edge-tts + concat + SRT/NVENC 烧字幕） ----------

class VoiceIn(BaseModel):
    voice: str


@router.get("/voice-presets")
def voice_presets():
    """音色下拉菜单（来自 data/voice_sources.yaml，后台「音色源」可直接增删）。"""
    return voice_service.voice_menu()


@router.get("/projects/{pid}/voice-availability")
def voice_availability(pid: int):
    """音色占用表：{voice: 占用者名}（角色 + 旁白）。前端下拉禁用已占用项。"""
    with SessionLocal() as db:
        return voice_service.taken_voices(db, pid)


class NarratorVoiceIn(VoiceIn):
    pass


@router.post("/projects/{pid}/narrator-voice")
async def set_narrator_voice(pid: int, body: VoiceIn):
    """锁定旁白/无前缀台词音色（空 = 未设置，配音会要求先设置）。音色不可与角色重复。"""
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        if body.voice:
            clash = voice_service.taken_voices(db, pid).get(body.voice)
            if clash and clash != "旁白":
                raise HTTPException(400, f"音色已被角色「{clash}」使用，请换一个")
        p.narrator_voice = body.voice
        db.commit()
        return {"project_id": pid, "narrator_voice": p.narrator_voice}


@router.get("/projects/{pid}/narrator-voice")
def get_narrator_voice(pid: int):
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            raise HTTPException(404, "项目不存在")
        return {"project_id": pid, "narrator_voice": getattr(p, "narrator_voice", "") or ""}


@router.get("/voice-preview-file")
async def voice_preview_file(voice: str, pid: int = 1):
    """试听音色：GET 直接返回样音 mp3（无缓存则现生成，同音色缓存复用）。

    本地音色走自建 HTTP 服务，返回的可能是 wav → MIME 按文件头判，别硬写 audio/mpeg。
    """
    if not voice:
        raise HTTPException(400, "请先选择音色")
    try:
        f = await voice_service.voice_preview(voice, pid)
    except Exception as e:
        raise HTTPException(502, f"试听生成失败：{e}")
    return FileResponse(f, media_type=voice_service.audio_media_type(f))


@router.get("/tts/kitten/status")
async def tts_kitten_status(warm: int = 0):
    """Kitten-TTS-2 就绪状态（**不再触发生成模型加载**）。

    旧实现在这里直接 `warmup()`：一个状态查询会把 1.7B 模型拉起来，实测请求 25 s 都没
    返回（模型加载本身十几秒到几分钟），任何轮询都会叠上去。现在只读本地事实：四样依赖
    在不在、子进程是否已加载、已缓存的音色。确实要预热（配音页第一次用）再加 `?warm=1`。
    """
    from .services import kitten_service
    ok, why = kitten_service.available()
    out = {"ok": ok, "why": why, "device": kitten_service.DEVICE,
           "model": kitten_service.MODEL, "loaded": kitten_service.loaded(),
           "voices": kitten_service.cached_voices(), "local_only": True}
    if warm and ok:
        try:
            info = await asyncio.wait_for(kitten_service.warmup(), timeout=180)
            out["loaded"] = True
            out["load_secs"] = info.get("load_secs")
            out["voices"] = await asyncio.wait_for(kitten_service.list_voices(), timeout=60)
        except Exception as e:
            out["ok"] = False
            out["why"] = f"{type(e).__name__}: {e}"
    return out


# ---------- 音色源（本地音色清单 + 本地 TTS 服务） ----------

class VoiceSourceIn(BaseModel):
    provider: str | None = None
    local_url: str | None = None
    local_api: str | None = None
    local_timeout: int | None = None


class VoiceItemIn(BaseModel):
    group: str = "本地音色"
    label: str
    voice: str
    gender: str
    provider: str = "local"


@router.get("/voice-sources")
def get_voice_sources():
    """音色源总览：{file, provider, local, groups, count, builtin_keys}。"""
    from . import voice_sources
    return voice_sources.public()


@router.put("/voice-sources")
def put_voice_sources(body: VoiceSourceIn):
    """改全局音色源（edge 在线 / local_http 本地）与本地服务连接参数。"""
    from . import voice_sources
    try:
        return voice_sources.set_source(
            provider=body.provider,
            local={k: v for k, v in {
                "url": body.local_url, "api": body.local_api,
                "timeout": body.local_timeout}.items() if v is not None} or None)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/voice-sources/items")
def add_voice_source_item(body: VoiceItemIn):
    """新增一条音色（本地音色写 provider=local，voice 填本地服务里的音色/参考音频名）。"""
    from . import voice_sources
    try:
        return voice_sources.add_item(body.group, body.label, body.voice,
                                      body.gender, body.provider)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.delete("/voice-sources/items/{key}")
def del_voice_source_item(key: str):
    """删除自定义音色（内置 14 个 edge 音色受保护，不可删）。"""
    from . import voice_sources
    try:
        return voice_sources.remove_item(key)
    except ValueError as e:
        raise HTTPException(400, str(e))


class VoiceProbeIn(BaseModel):
    url: str | None = None
    api: str | None = None


@router.post("/voice-sources/probe")
def probe_voice_source(body: VoiceProbeIn | None = None):
    """探测本地 TTS 服务：可达性 + 尽力列音色（/v1/voices、/voices）。"""
    from . import voice_sources
    b = body or VoiceProbeIn()
    return voice_sources.probe(url=b.url, api=b.api)


# ---------- 本地音色库（积木音色库 1248 款真实录音参考音频） ----------

class VoiceLibraryAddIn(BaseModel):
    group: str | None = None


@router.get("/voice-library")
def voice_library_list(q: str = "", gender: str = "", category: str = "",
                       page: int = 1, size: int = 20, age: str = "", lang: str = "",
                       job: str = "", scene: str = "", tone: str = "", langName: str = ""):
    """本地音色库分页查询：关键词 + 性别/分类/年龄/语言口音/语种/职业角色/使用场景/情绪八层筛选。"""
    from . import voice_library
    return voice_library.query(q, gender, category, page, size,
                               age=age, lang=lang, job=job, scene=scene, tone=tone,
                               lang_name=langName)


@router.get("/voice-library/{code}/audio")
def voice_library_audio(code: str):
    """播放原声样本（不经过 TTS，零延迟；本地引擎接好之前也能先挑音色）。"""
    from . import voice_library
    p = voice_library.audio_path(code)
    if not p:
        raise HTTPException(404, f"音色库 {code} 的样本还没下载完成")
    return FileResponse(p, media_type="audio/wav" if p.suffix.lower() == ".wav" else "audio/mpeg")


@router.post("/voice-library/{code}/add")
def voice_library_add(code: str, body: VoiceLibraryAddIn | None = None):
    """把库里的一条加入配音清单（provider=local，voice=参考音频绝对路径）。"""
    from . import voice_library
    b = body or VoiceLibraryAddIn()
    try:
        return voice_library.add_to_sources(code, b.group)
    except ValueError as e:
        raise HTTPException(400, str(e))


class VoiceLibraryBatchIn(BaseModel):
    codes: list[str] = []


@router.post("/voice-library/add-batch")
def voice_library_add_batch(body: VoiceLibraryBatchIn):
    """批量加入（当前页 20 条）：返回 {added, skipped, failed, state}。"""
    from . import voice_library
    return voice_library.add_batch(body.codes)


class VoiceLibraryCategoryIn(BaseModel):
    category: str
    gender: str = ""


@router.post("/voice-library/add-category")
def voice_library_add_category(body: VoiceLibraryCategoryIn):
    """按分类整批写入（如「定制与克隆」391 条）：返回 {added, skipped, matched, state}。"""
    from . import voice_library
    try:
        return voice_library.add_category(body.category, body.gender)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/voice-library/remove-all")
def voice_library_remove_all():
    """清空「积木音色库」分组（撤销整批写入；内置 edge 音色不受影响）。"""
    from . import voice_library
    return voice_library.remove_library()


# ---------------------------------------------------------------- 音效库（分轨素材）
@router.get("/sfx")
def sfx_list(q: str = "", track: str = "", page: int = 1, size: int = 20,
             max_dur: float = 0, cat: str = "", dur: str = ""):
    """本地音效库：关键词 + 用途(bgm/amb/voice/sfx) + 大类 + 时长段筛选，按下载状态与时长排序。"""
    from . import sfx_library
    return sfx_library.query(q, track, page, size, max_dur, cat=cat, dur=dur)


@router.get("/sfx/{sid}/audio")
def sfx_audio(sid: str, quality: str = "proxy"):
    """试听/预览：默认返回 128k 代理（省带宽），quality=orig 取原码。合成混音走原码，不受影响。"""
    from . import sfx_library
    q = "proxy" if (quality or "").lower() in ("", "proxy", "preview", "auto") else "orig"
    p = sfx_library.audio_path(sid, q)
    if not p:
        raise HTTPException(404, f"音效 {sid} 还没下载完成")
    mt = "audio/mpeg" if p.suffix.lower() == ".mp3" else "audio/wav"
    return FileResponse(p, media_type=mt, filename=p.name)


@router.put("/sfx/{sid}/track")
def sfx_set_track(sid: str, payload: dict):
    """人工纠正分轨：payload {"track": "bgm|amb|voice|sfx"}，传空串恢复自动归类。"""
    from . import sfx_library
    return sfx_library.set_track(sid, str(payload.get("track") or ""))


@router.get("/audio-mix")
def audio_mix_get(project_id: int, episode_id: int):
    """成片分轨编排：BGM + 每镜贴片音（台词轨由配音模块自动排布，不在这里）。"""
    from . import audio_mix
    return audio_mix.summary(project_id, episode_id)


class AudioMixBgmIn(BaseModel):
    project_id: int
    episode_id: int
    ref: str = ""
    volume: float | None = None      # None = 沿用已保存值（只改 ref 时不冲掉音量/淡入淡出）
    fade_in: float | None = None
    fade_out: float | None = None


@router.put("/audio-mix/bgm")
def audio_mix_bgm(body: AudioMixBgmIn):
    from . import audio_mix
    audio_mix.set_bgm(body.project_id, body.episode_id, body.ref, body.volume,
                      body.fade_in, body.fade_out)
    return audio_mix.summary(body.project_id, body.episode_id)


class AudioMixShotIn(BaseModel):
    project_id: int
    episode_id: int
    idx: int
    ref: str = ""
    volume: float | None = None      # None = 沿用（只换音效不动音量）
    offset: float | None = None


@router.put("/audio-mix/shot")
def audio_mix_shot(body: AudioMixShotIn):
    from . import audio_mix
    audio_mix.set_shot(body.project_id, body.episode_id, body.idx, body.ref, body.volume, body.offset)
    return audio_mix.summary(body.project_id, body.episode_id)



class AudioMixDuckIn(BaseModel):
    project_id: int
    episode_id: int
    enabled: bool | None = None       # None = 不改，只调强度时不带上开关就不会误切
    amount_db: float | None = None
    attack: float | None = None
    release: float | None = None
    threshold: float | None = None


@router.put("/audio-mix/duck")
def audio_mix_duck(body: AudioMixDuckIn):
    """台词闪避（ducking）：台词出现时按侧链自动压低 BGM。默认关，合成时生效。"""
    from . import audio_mix
    audio_mix.set_duck(body.project_id, body.episode_id, body.enabled, body.amount_db,
                       body.attack, body.release, body.threshold)
    return audio_mix.summary(body.project_id, body.episode_id)



@router.post("/characters/{cid}/voice")
async def set_character_voice(cid: int, body: VoiceIn):
    """设置角色配音音色（空 = 未设置）。音色唯一 + 必须与角色性别匹配。"""
    with SessionLocal() as db:
        ch = db.get(Character, cid)
        if not ch:
            raise HTTPException(404, "角色不存在")
        if body.voice:
            clash = voice_service.taken_voices(db, ch.project_id,
                                               exclude_character_id=ch.id).get(body.voice)
            if clash:
                raise HTTPException(400, f"音色已被「{clash}」使用，每个角色/旁白音色必须唯一")
            # 性别匹配：女角色禁用男声、男角色禁用女声（描述判不出性别时不强判）
            desc = f"{ch.description or ''} {getattr(ch, 'prompt_json', '') or ''}"
            g = voice_service.guess_gender(desc)
            vg = voice_service.voice_gender(body.voice)
            if g and vg and g != vg:
                want = "女声" if g == "f" else "男声"
                raise HTTPException(400, f"角色「{ch.name}」按描述应为{want}，请选对应性别的音色（性别不对就先改角色描述）")
        ch.voice = body.voice
        db.commit()
        return {"id": ch.id, "name": ch.name, "voice": ch.voice}


@router.post("/episodes/{eid}/tts")
async def episode_tts(eid: int):
    """本集全部台词批量 TTS（edge-tts 在线，零显存）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        t = task_queue.create_task(db, "tts", {"episode_id": eid,
                                               "project_id": ep.project_id})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "tts"}


@router.post("/episodes/{eid}/export-final")
async def episode_export_final(eid: int):
    """成片合成：逐镜无损拼接 → 台词混音 → SRT → NVENC 烧字幕。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        t = task_queue.create_task(db, "stitch", {"episode_id": eid,
                                                  "project_id": ep.project_id})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "stitch"}


# ---------- 剪辑工程（EDL）：成片侧的唯一事实来源（#264 第 0 轮） ----------

class EdlUpgradeIn(BaseModel):
    clip_ids: list[str] | None = None   # 留空 = 全部升级
    all: bool = False


@router.get("/episodes/{eid}/edl")
async def episode_edl(eid: int):
    """读剪辑工程：不存在时按分镜自动建一份。附时间轴换算与「素材可升级」清单。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return doc


@router.put("/episodes/{eid}/edl")
async def episode_edl_save(eid: int, body: dict = Body(...)):
    """保存剪辑工程。只做数值/结构校验（区间、速度、重叠），不探测素材，可以频繁调用。

    【#396 增量合并】剪辑页拖入出点走的是 450ms 防抖保存，body 里**只有 `clips`**。
    早先直接覆盖整份 doc，于是拖一下进度条就把 `markers / overlays / proxy` 全抹了
    （实测：打点 → 点关键帧预设 → 标记消失）。现在先读旧 doc 再合并，body 里显式给了的键
    仍然以 body 为准（清空标记、删覆盖轨照常生效）。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        prev = {}
        try:
            p = edit_edl.edl_path(ep.project_id, eid)
            if p.is_file():
                prev = json.loads(p.read_text(encoding="utf-8")) or {}
        except Exception:
            prev = {}
        doc = edit_edl.save(ep.project_id, eid,
                            {**prev, **body, "episode_id": eid, "project_id": ep.project_id})
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return doc


@router.post("/episodes/{eid}/edl/reset")
async def episode_edl_reset(eid: int):
    """按当前分镜重建剪辑工程（丢弃手改的入出点/变速/重叠）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.build(db, ep.project_id, eid)
        doc = edit_edl.save(ep.project_id, eid, doc)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = []
        return doc


@router.post("/episodes/{eid}/edl/apply-upgrade")
async def episode_edl_apply_upgrade(eid: int, body: EdlUpgradeIn = None):
    """把「已升级的镜头产物」写回 clip（用户点确认后才动，绝不自动替换）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        rep = {r["clip_id"]: r for r in edit_edl.upgrade_report(db, ep.project_id, eid)}
        want = set((body.clip_ids if body and body.clip_ids else [])
                   or (list(rep) if (not body or body.all) else []))
        shots = {s.idx: s for s in db.scalars(
            select(Shot).where(Shot.episode_id == eid)).all()}
        applied = []
        for c in doc.get("clips") or []:
            r = rep.get(c.get("id"))
            if not r or c.get("id") not in want:
                continue
            s = shots.get(c.get("shot_idx"))
            to_kind = r.get("to_kind") or r.get("kind") or "video"
            dur = 0.0
            speed = float(c.get("speed") or 1.0)
            if to_kind == "video":
                dur = voice_service._ffprobe_duration(Path(r["path"]))
                # 【#299】still→video 升级要守住原镜位时长：i2v 通常只有 2-4s，而静图段
                # 可能因为 EDL 手工拉长到 5s。视频比镜位短就按 speed 慢放铺满（渲染端
                # 有 RIFE 预插，慢放是顺的），比直接把整集节奏改短要好。
                planned = max(0.5, (float(c["out"]) - float(c["in"])) / max(0.05, speed))
                if dur > 0.3 and dur < planned * 0.85:
                    speed = max(0.35, round(dur / planned, 3))
                else:
                    speed = 1.0
                    dur = min(dur, planned) if dur > planned else dur
            else:
                dur = max(float(s.duration or 0) or voice_service.SEG_STILL_DEFAULT, 1.0)
                speed = 1.0
            c["src"], c["src_ver"], c["kind"] = r["path"], r["new"], to_kind
            c["in"], c["out"] = 0.0, round(dur, 3)
            c["src_dur"] = round(dur, 3)
            c["speed"] = speed
            applied.append(c.get("id"))
        if applied:
            doc = edit_edl.save(ep.project_id, eid, doc)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return {"applied": applied, "doc": doc}


@router.post("/episodes/{eid}/edl/markers")
async def episode_edl_marker_add(eid: int, body: dict = Body(...)):
    """在时间线上打一个标记（借 Premiere 的 marker）：`{t, label, kind}`。

    `t` 是**时间线上的绝对秒**（不是镜号）；`label` 一句话，比如"这里加心跳音效""这段重出"。
    同一秒（±0.05s）已有标注就覆盖，避免连点堆一串重复标记。
    标记存在 EDL 的 `markers[]` 里，导出 FCPXML 时落成 PR 标记——审片的批注跟着工程走，
    不另开表。
    """
    try:
        at = float(body.get("t"))
    except (TypeError, ValueError):
        raise HTTPException(400, "t 必须是时间线上的秒数")
    label = str(body.get("label") or "").strip()
    if not label:
        raise HTTPException(400, "label 不能为空")
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        mk = [m for m in (doc.get("markers") or []) if abs(float(m.get("t") or 0) - at) > 0.05]
        mk.append({"t": at, "label": label, "kind": str(body.get("kind") or "note")})
        doc["markers"] = mk
        doc = edit_edl.save(ep.project_id, eid, doc)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return doc


@router.delete("/episodes/{eid}/edl/markers/{index}")
async def episode_edl_marker_del(eid: int, index: int):
    """删掉第 index 个标记（按导出顺序，即按时间先后）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        mk = list(doc.get("markers") or [])
        if not (0 <= index < len(mk)):
            raise HTTPException(404, "标记不存在")
        mk.pop(index)
        doc["markers"] = mk
        doc = edit_edl.save(ep.project_id, eid, doc)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return doc


# ---------- #396 从 PR/AE 补的成片侧能力：示波器 / 覆盖轨 / 代理 / 预设 / 序列 / 字幕 ----------

@router.get("/episodes/{eid}/edl/scope")
async def episode_edl_scope(eid: int, clip_id: str = "", at: float | None = None):
    """示波器读数：直方图 + 波形图 + 矢量图 + 一句人话结论。

    `clip_id` 给某一段（`at` 是镜内秒，省略取中点）；不给就用整集体检。
    这是**在看片上做判断**的工具，不改任何数据。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        from .services import edit_scopes
        if clip_id:
            return edit_scopes.clip_scope(doc, clip_id, at)
        film = Path(voice_service._proj_dir(ep.project_id)) / "export" / f"final_ep{eid}_edit.mp4"
        return edit_scopes.film_report(doc, film)


class OverlayIn(BaseModel):
    path: str = ""
    job: str = ""            # 动效任务号：给了就按 job 找产物
    label: str = ""
    t: float = 0.0
    dur: float = 3.0
    x: float = 0.0
    y: float = 0.0
    scale: float = 0.35
    opacity: float = 1.0
    key: bool | None = None  # 去黑底；不传则按后缀自动（.mp4 无 alpha → 抠黑，.mov 保留）


@router.post("/episodes/{eid}/edl/overlays")
async def episode_edl_overlay_add(eid: int, body: OverlayIn):
    """把一条动效/贴片挂到时间线上（覆盖轨）。

    素材路径优先用 `body.path`；只给 `job` 时按 `data/assets/{pid}/motion/{job}` 找
    `out.mov`（带 alpha）→ `out.mp4`。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        p = (body.path or "").strip()
        if not p and body.job:
            jdir = Path("data/assets") / str(ep.project_id) / "motion" / body.job
            try:
                from .services.motion_graphics import ASSETS_ROOT
                jdir = Path(ASSETS_ROOT) / str(ep.project_id) / "motion" / body.job
            except Exception:
                pass
            for nm in ("out.mov", "out.mp4"):
                if (jdir / nm).is_file():
                    p = str(jdir / nm)
                    break
        if not p or not Path(p).is_file():
            raise HTTPException(400, "找不到覆盖轨素材（先在动效工具里渲一条）")
        doc = edit_edl.load(db, ep.project_id, eid)
        ovs = list(doc.get("overlays") or [])
        # 动效产物 .mp4 一般没有 alpha（黑底 + 亮内容），直接压上去是一块黑板；
        # 除非调用方明确说不要，否则 mp4 默认抠黑，.mov（prores4444）保留 alpha。
        key = body.key
        if key is None:
            key = Path(p).suffix.lower() == ".mp4"
        ovs.append({"id": f"ov{len(ovs) + 1}", "path": p, "job": body.job,
                    "label": body.label or Path(p).stem, "t": body.t, "dur": body.dur,
                    "x": body.x, "y": body.y, "scale": body.scale, "opacity": body.opacity,
                    "key": bool(key)})
        doc["overlays"] = ovs
        doc = edit_edl.save(ep.project_id, eid, doc)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return doc


@router.delete("/episodes/{eid}/edl/overlays/{index}")
async def episode_edl_overlay_del(eid: int, index: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        ovs = list(doc.get("overlays") or [])
        if not (0 <= index < len(ovs)):
            raise HTTPException(404, "覆盖轨不存在")
        ovs.pop(index)
        doc["overlays"] = ovs
        doc = edit_edl.save(ep.project_id, eid, doc)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return doc


@router.post("/episodes/{eid}/edl/proxy")
async def episode_edl_proxy(eid: int, body: dict | None = None):
    """开/关代理剪辑；打开时先起一个后台任务把代理转出来（4K 源在剪辑页不卡）。

    `on=true` 时立即返回 task_id，代理转完再重渲染草稿；`on=false` 直接写回工程。
    """
    body = body or {}
    on = bool(body.get("on", True))
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        doc["proxy"] = {"on": on, "h": int(body.get("h") or (doc.get("proxy") or {}).get("h") or 540)}
        doc = edit_edl.save(ep.project_id, eid, doc)
        if not on:
            doc["_timeline"] = edit_edl.timeline(doc)
            return {"doc": doc, "task_id": None}
        t = task_queue.create_task(db, "edl_proxy",
                                   {"episode_id": eid, "project_id": ep.project_id,
                                    "h": int(doc["proxy"]["h"])})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "edl_proxy", "proxy": doc["proxy"]}


@router.post("/episodes/{eid}/export/presets")
async def episode_export_presets(eid: int, body: dict | None = None):
    """按交付预设一次出海多条片子（平台版 / 母版 / 预览 / 纯音频）。

    body: `{"presets": ["vertical_1080", "preview"]}`；省略给平台竖版一条。
    """
    body = body or {}
    presets = [str(x) for x in (body.get("presets") or ["vertical_1080"])]
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        from .services.edit_export import PRESETS
        bad = [p for p in presets if p not in PRESETS]
        if bad:
            raise HTTPException(400, f"未知预设 {bad}，可用 {list(PRESETS)}")
        t = task_queue.create_task(db, "export_presets",
                                   {"episode_id": eid, "project_id": ep.project_id,
                                    "presets": presets})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "export_presets", "presets": presets}


@router.get("/episodes/{eid}/subtitles")
def episode_subtitles(eid: int, fmt: str = "srt"):
    """字幕独立文件（srt / ass），**不用先渲染**——投稿平台要单独字幕时就靠它。"""
    fmt = (fmt or "srt").lower()
    if fmt not in ("srt", "ass"):
        raise HTTPException(400, "fmt 只支持 srt / ass")
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        from .services import edit_export
        rows = edit_export.subtitle_rows(db, ep.project_id, eid)
        if not rows:
            raise HTTPException(400, "这一集还没有台词时间轴（先出配音或剧本）")
        doc = edit_edl.load(db, ep.project_id, eid)
        cv = doc.get("canvas") or {}
        out = Path(voice_service._proj_dir(ep.project_id)) / "export" / f"final_ep{eid}_edit.{fmt}"
        if fmt == "srt":
            edit_export.write_srt(rows, out)
            media = "application/x-subrip"
        else:
            edit_export.write_ass(rows, out, int(cv.get("w") or 1080), int(cv.get("h") or 1920))
            media = "text/plain"
    return FileResponse(out, media_type=media, filename=out.name)


@router.get("/projects/{pid}/sequences")
def list_sequences(pid: int):
    """多序列（预告 / 合集）：每条序列按 `eid + 成片绝对区间` 引用，不嵌套 EDL。"""
    return {"sequences": edit_edl.list_sequences(pid)}


@router.post("/projects/{pid}/sequences")
def save_sequence(pid: int, body: dict = Body(...)):
    seq = edit_edl.save_sequence(pid, body)
    return seq


@router.delete("/projects/{pid}/sequences/{sid}")
def delete_sequence(pid: int, sid: int):
    return {"deleted": edit_edl.delete_sequence(pid, sid)}


@router.get("/projects/{pid}/sequences/{sid}/manifest")
def sequence_manifest(pid: int, sid: int):
    """素材体检：每段引用的成片在不在、够不够长。"""
    from .services import edit_export
    return edit_export.sequence_manifest(pid, sid)


@router.post("/projects/{pid}/sequences/{sid}/render")
async def render_sequence(pid: int, sid: int):
    with SessionLocal() as db:
        if not edit_edl.load_sequence(pid, sid):
            raise HTTPException(404, "序列不存在")
        t = task_queue.create_task(db, "sequence_render",
                                   {"project_id": pid, "sid": sid})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "sequence_render"}


@router.post("/episodes/{eid}/edl/render")
async def episode_edl_render(eid: int):
    """按剪辑工程渲染成片（两遍 ffmpeg：逐段 conform → 拼接/混音/烧字幕）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        doc = edit_edl.load(db, ep.project_id, eid)
        if not doc.get("clips"):
            raise HTTPException(400, "剪辑工程为空：本集还没有任何镜头视频或首帧")
        t = task_queue.create_task(db, "edit_render", {"episode_id": eid,
                                                       "project_id": ep.project_id})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "edit_render"}


@router.post("/episodes/{eid}/edl/upscale")
async def episode_edl_upscale(eid: int, body: dict | None = None):
    """【#299】对**已渲好的成片**单独跑整片超分，不重新渲染。

    整片 2x 在 8G 卡上是"2.7s/帧"的活（148s 约 2.7 小时），塞进渲染任务里会让
    「渲染完成」这个信号晚两小时才出现，中间看着像卡死。所以拆成独立任务：
    先出原分辨率成片能立刻验收，再挂超分慢慢跑，跑完给 `_2x.mp4`。
    """
    body = body or {}
    scale = float(body.get("scale") or 2.0)
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        from .services import voice_service as _vs
        src = Path(_vs._proj_dir(ep.project_id)) / "export" / f"final_ep{eid}_edit.mp4"
        if not src.is_file():
            raise HTTPException(400, "还没有成片：先渲一遍（成片 .mp4 不存在）")
        t = task_queue.create_task(db, "edit_upscale_film",
                                   {"episode_id": eid, "project_id": ep.project_id,
                                    "scale": scale})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "edit_upscale_film", "source": str(src)}


# ---------- 成片特效层（#296）：调色/颗粒/泛光/转场/环境音床/片头片尾卡 ----------

@router.get("/episodes/{eid}/fx")
async def episode_fx(eid: int):
    """读本集的特效配置（缺省就返回默认值，不落盘）。

    `help` 是每个参数的"改什么/影响什么"文案，界面悬停直接读它；`ready` 报能力探测
    结果（eq 滤镜、音效库、超分环境），没就绪的项界面显示成灰的，不让用户白等。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        ready = {"eq": edit_fx.has("eq"), "zoompan": edit_fx.has("zoompan"),
                 "minterpolate": edit_fx.has("minterpolate"),
                 "upscale": False, "upscale_why": ""}
        # #299 RIFE 4.9 ONNX 是否就位（权重 + CLI + onnxruntime 三样齐全）
        try:
            from .services import edit_motion
            ready["rife"] = edit_motion.rife_available()
            ready["rife_why"] = "" if ready["rife"] else (
                "没找到 RIFE 权重（tools/rife/rife49_sim.onnx）或缺 onnxruntime，"
                "插帧会回落 minterpolate")
        except Exception as e:
            ready["rife"], ready["rife_why"] = False, str(e)[:160]
        try:
            from .services import edit_upscale
            ok, why = edit_upscale.available()
            ready["upscale"], ready["upscale_why"] = ok, why
        except Exception as e:
            ready["upscale_why"] = str(e)[:160]
        return {"fx": edit_fx.load(ep.project_id, eid), "help": edit_fx.HELP,
                "ready": ready}


@router.post("/episodes/{eid}/fx/auto")
async def episode_fx_auto(eid: int):
    """按这一集的剧情自动匹配全部特效参数（不覆盖用户已手改的？——覆盖，但返回说明）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        proj = db.get(Project, ep.project_id)
        cfg, report = edit_fx.auto_fx(db, eid, project=proj, episode=ep)
        cfg = edit_fx.save(ep.project_id, eid, cfg)
        return {"fx": cfg, "report": report}


@router.put("/episodes/{eid}/fx")
async def episode_fx_save(eid: int, body: dict = Body(...)):
    """保存特效配置。所有数值都会被夹到安全区间——界面传 999 也不会把片子调坏。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        cfg = edit_fx.save(ep.project_id, eid, body.get("fx") or body)
        return {"fx": cfg}


@router.post("/episodes/{eid}/fx/auto-speed")
async def episode_fx_auto_speed(eid: int):
    """按动作强度给每镜算倍速并**写回剪辑工程**（所以时间轴/字幕/混音自动跟着变），
    而不是渲染时偷偷改速——那样字幕和画面一定错位。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        cfg = edit_fx.load(ep.project_id, eid)
        sp = cfg.get("speed") or {}
        doc = edit_edl.load(db, ep.project_id, eid)
        has_lines = {c.get("shot_idx") for c in (doc.get("clips") or []) if c.get("lines")}
        speeds = edit_fx.auto_speeds(db, eid, float(sp.get("min") or 0.85),
                                     float(sp.get("max") or 1.45), with_lines=has_lines)
        changed = 0
        for c in doc.get("clips") or []:
            v = speeds.get(c.get("shot_idx"))
            if v is None:
                continue
            if abs(float(c.get("speed") or 1.0) - v) > 0.001:
                changed += 1
            c["speed"] = v
        doc = edit_edl.save(ep.project_id, eid, doc)
        doc["_timeline"] = edit_edl.timeline(doc)
        doc["_upgrades"] = edit_edl.upgrade_report(db, ep.project_id, eid)
        return {"changed": changed, "doc": doc}


class BatchIn(BaseModel):
    ipa_weight: float | None = None
    duration: int | None = None
    chain: bool = True              # 批量首帧链式接力（上镜末帧→下镜首帧）
    from_idx: int | None = None     # 向后重链起始镜号
    model_key: str | None = None    # 视频模型显式指定（如 vid_h3_turbo 提速档；缺省走全局默认）
    # 【#245】候选制：每镜出 N 张（1–4），逐张质检取最高分当选，其余留档可选
    candidates: int = 1
    # 【#245】redo=True：不跳过已有首帧（换管线/换模型后整集重出）
    redo: bool = False
    # [2026-12-07] 批量视频是否先补尾帧再走双帧 i2v。实测 8G 卡上 H3 双帧约 5 分钟/条、
    # 单帧 i2v 约 2 分钟/条；3 秒短镜用单帧已经够稳，默认关掉可以省一半时间。
    with_end_frame: bool = True
    # 【#403】批量首帧时顺带锁脸（方案 A 脸区重绘）。默认关：每镜多一次 Qwen img2img
    # （8G 实测 +50~70s/镜），整集 24 镜大概多 20~28 分钟。多人镜/脸太小自动跳过。
    face_lock: bool = False
    face_lock_denoise: float | None = None
    # 【#429】锁脸快档（4 步蒸馏，20 秒/脸）。None = 按后端默认（当前 True）。
    face_lock_fast: bool | None = None
    # 【#426】场景基准样张门控：每场只先出 1 张样张，人看过再放量。默认关——
    # 开了会把"一次跑完整集"变成"跑一轮停一轮"，批量半自动就不成立了。
    gate_per_scene: bool = False
    # 【#429e】批量首帧时顺带修手（hand_qc 报 issues 的手按手框重画）。默认关：
    # 每只手 +20~30 秒，一集 24 镜里通常 3~6 镜需要修，约多 3~5 分钟。
    hand_lock: bool = False
    hand_lock_denoise: float | None = None
    hand_lock_max: int | None = None


@router.post("/episodes/{eid}/batch-frames")
async def episode_batch_frames(eid: int, body: BatchIn = None):
    """批量首帧：跳过已有首帧的镜头（幂等断点续跑）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        params = {"episode_id": eid, "project_id": ep.project_id,
                  "ipa_weight": body.ipa_weight if body else None,
                  "chain": body.chain if body else True,
                  "candidates": max(1, min(4, int(body.candidates or 1))) if body else 1,
                  "redo": bool(body.redo) if body else False}
        if body and body.face_lock:
            params["face_lock"] = True
            params["face_lock_denoise"] = body.face_lock_denoise
            params["face_lock_fast"] = body.face_lock_fast
        if body and body.gate_per_scene:
            params["gate_per_scene"] = True
        if body and body.hand_lock:
            params["hand_lock"] = True
            params["hand_lock_denoise"] = body.hand_lock_denoise
            params["hand_lock_max"] = body.hand_lock_max
        t = task_queue.create_task(db, "batch_frames", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "batch_frames"}


@router.post("/episodes/{eid}/batch-videos")
async def episode_batch_videos(eid: int, body: BatchIn = None):
    """批量视频：有首帧缺视频的镜头逐个 i2v（缺尾帧自动补）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        params = {"episode_id": eid, "project_id": ep.project_id,
                  "ipa_weight": body.ipa_weight if body else None,
                  "duration": body.duration if body else None,
                  "model_key": body.model_key if body else None,
                  "with_end_frame": body.with_end_frame if body else True}
        t = task_queue.create_task(db, "batch_videos", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "batch_videos"}


@router.post("/episodes/{eid}/batch-transitions")
async def episode_batch_transitions(eid: int, scope: str = "scenes"):
    """批量转场镜（方案二可选开关）：默认只做「场景切换边界」，scope=all 时把
    同场景里尺度跳得狠、又标了 match_cut/object_pass/whip_pan 的边界也补上，
    这样同一场戏内部也不会是一律硬切。幂等：已有产物跳过。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        if scope not in ("scenes", "all"):
            raise HTTPException(400, "scope 只支持 scenes / all")
        dup = next((t for t in db.scalars(select(TaskRecord).where(
            TaskRecord.type == "batch_transitions",
            TaskRecord.status.in_(("running", "pending", "paused")))).all()
            if json.loads(t.params_json or "{}").get("episode_id") == eid), None)
        if dup:
            raise HTTPException(400, f"该集已有转场镜任务在跑（任务 #{dup.id}）")
        t = task_queue.create_task(db, "batch_transitions",
                                   {"episode_id": eid, "project_id": ep.project_id,
                                    "scope": scope})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "batch_transitions", "scope": scope}


def _grammar_shot(r) -> dict:
    """Shot 行 → shot_grammar 需要的瘦 dict（字段名跟着拆解产物走）。"""
    return {
        "idx": r.idx, "scene_name": r.scene_name or "", "tod": r.tod or "",
        "scene_no": r.scene_no or "", "shot_size": r.shot_size or "",
        "task": r.task or "", "duration": r.duration or 4,
        "transition_in": r.transition_in or "",
        "action": r.subject_action or "", "blocking": r.blocking or "",
        "character_path": r.character_path or "", "dialogue": r.dialogue or "",
        "atmosphere": r.atmosphere or "",
        "characters": json.loads(r.characters_json or "[]"),
        "props": json.loads(r.props_json or "[]"),
    }


@router.get("/episodes/{eid}/shot-grammar")
def episode_shot_grammar(eid: int):
    """镜头语法体检（#136）：尺度塌陷 / 硬切过载 / 缺插入镜 / 缺定场 / 节奏平。

    返回 issues 每条都带镜号，前端直接跳到该镜改；insert_plan 是该补的过渡件清单。"""
    from .services import shot_grammar
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
        shots = [_grammar_shot(r) for r in rows]
        return {"audit": shot_grammar.audit(shots),
                "insert_plan": shot_grammar.plan_inserts(shots),
                "reference": shot_grammar.REFERENCE_PROFILE}


@router.post("/episodes/{eid}/shot-grammar/apply")
def episode_shot_grammar_apply(eid: int):
    """按规则重标 transition_in 并落库：不动画面，只把「该软的地方」标成能注入
    转场词的 match_cut / object_pass / light_flash / whip_pan。
    已经出过视频的镜头要重新生成才会带上新转场词（提示词进的是视频通道）。"""
    from .services import shot_grammar
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
        shots = [_grammar_shot(r) for r in rows]
        changes = shot_grammar.enforce_transitions(shots)
        by_idx = {s["idx"]: s for s in shots}
        for r in rows:
            s = by_idx.get(r.idx)
            if s is not None and (r.transition_in or "") != s["transition_in"]:
                r.transition_in = s["transition_in"]
        db.commit()
        return {"changed": len(changes), "changes": changes,
                "audit": shot_grammar.audit(shots)}


@router.post("/episodes/{eid}/rechain-from")
async def episode_rechain_from(eid: int, body: BatchIn = None):
    """向后重链：以 from_idx-1 镜为锚点，从 from_idx 镜起逐镜 末帧→接力首帧→视频 连锁重生成。
    断链即停，修复后可从断点镜再链。全链重刷传 from_idx=1（第 1 镜也会重生成）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        # 防重复：同集已有重链在跑/排队时拒绝重复发起（避免多条链互相碾压产物）。
        # 参数在 Python 侧精确解析（LIKE '%"episode_id": 1%' 会误伤集 11/12…）
        dup = next((t for t in db.scalars(select(TaskRecord).where(
            TaskRecord.type == "rechain_from",
            TaskRecord.status.in_(("running", "pending", "paused")))).all()
            if json.loads(t.params_json or "{}").get("episode_id") == eid), None)
        if dup:
            raise HTTPException(400, f"该集已有重链任务在跑（任务 #{dup.id}），"
                                     "可在底部「队列详情」里取消后再发")
        from_idx = (body.from_idx if body and body.from_idx else 1)
        params = {"episode_id": eid, "project_id": ep.project_id,
                  "ipa_weight": body.ipa_weight if body else None,
                  "duration": body.duration if body else None,
                  "model_key": body.model_key if body else None,
                  "from_idx": from_idx}
        t = task_queue.create_task(db, "rechain_from", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "rechain_from", "from_idx": from_idx}


@router.get("/episodes/{eid}/preflight")
def episode_preflight(eid: int):
    """开跑前体检（#243）：角色资产/脸锁缺失会拦下整集，char_looks 会就地回填。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        res = shot_service.preflight_episode(db, eid)
    return res


@router.post("/episodes/{eid}/full-pipeline")
async def episode_full_pipeline(eid: int, body: BatchIn = None):
    """一键全流程：缺首帧 → 缺视频（自动补尾帧）→ TTS → 成片合成。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        # 【#243】资产先行门禁：角色缺资产/缺脸锁时直接拦下，不要烧几十分钟 GPU
        # 之后才发现 23 镜全是别人。场景锚图/道具板缺失只警告，不阻断。
        pf = shot_service.preflight_episode(db, eid)
        if not pf.get("ok"):
            raise HTTPException(409, "资产未就绪：" + "；".join(pf.get("blockers") or [])[:300])
        params = {"episode_id": eid, "project_id": ep.project_id,
                  "ipa_weight": body.ipa_weight if body else None,
                  "duration": body.duration if body else None,
                  "model_key": body.model_key if body else None}
        t = task_queue.create_task(db, "full_pipeline", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "full_pipeline", "preflight": pf}


@router.post("/episodes/{eid}/export-jianying")
async def episode_export_jianying(eid: int):
    """导出剪映草稿 draft_content.json（视频轨+台词文本轨）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        t = task_queue.create_task(db, "export_jianying",
                                   {"episode_id": eid, "project_id": ep.project_id})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "export_jianying"}


@router.post("/episodes/{eid}/export-fcpxml")
async def episode_export_fcpxml(eid: int):
    """导出 FCPXML 1.8（Premiere/达芬奇/FCPX 可导入）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        t = task_queue.create_task(db, "export_fcpxml",
                                   {"episode_id": eid, "project_id": ep.project_id})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "export_fcpxml"}


@router.get("/episodes/{eid}/export-files")
def episode_export_files(eid: int):
    """导出文件清单（剪映草稿/FCPXML 下载链接）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        export_dir = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        files = {}
        # #246 起草稿是目录形态（draft_content.json + draft_meta_info.json），兼容老的单文件
        jy = export_dir / f"jianying_ep{eid}" / "draft_content.json"
        if not jy.exists():
            jy = export_dir / f"jianying_ep{eid}_draft_content.json"
        jy_meta = export_dir / f"jianying_ep{eid}" / "draft_meta_info.json"
        fx = export_dir / f"ep{eid}.fcpxml"
        files["jianying"] = f"/api/episodes/{eid}/jianying-file" if jy.exists() else ""
        files["jianying_meta"] = f"/api/episodes/{eid}/jianying-meta-file" if jy_meta.exists() else ""
        files["jianying_dir"] = str(jy.parent) if jy.exists() else ""
        files["fcpxml"] = f"/api/episodes/{eid}/fcpxml-file" if fx.exists() else ""
        return files


@router.get("/episodes/{eid}/jianying-meta-file")
def episode_jianying_meta_file(eid: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        f = voice_service.ASSETS_ROOT / str(ep.project_id) / "export" / f"jianying_ep{eid}" / "draft_meta_info.json"
    if f.exists():
        return FileResponse(f, media_type="application/json", filename="draft_meta_info.json")
    raise HTTPException(404, "草稿元信息尚未导出")


@router.get("/episodes/{eid}/jianying-file")
def episode_jianying_file(eid: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        base = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        f = base / f"jianying_ep{eid}" / "draft_content.json"
        if not f.exists():
            f = base / f"jianying_ep{eid}_draft_content.json"
    if f.exists():
        return FileResponse(f, media_type="application/json", filename=f"ep{eid}_draft_content.json")
    raise HTTPException(404, "剪映草稿尚未导出")


@router.get("/episodes/{eid}/fcpxml-file")
def episode_fcpxml_file(eid: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        f = voice_service.ASSETS_ROOT / str(ep.project_id) / "export" / f"ep{eid}.fcpxml"
    if f.exists():
        return FileResponse(f, media_type="application/xml", filename=f"ep{eid}.fcpxml")
    raise HTTPException(404, "FCPXML 尚未导出")


def _episode_export_paths(export_dir: Path, eid: int) -> tuple[Path, Path, Path]:
    """定位成片三件套（成片 / 混音版 / SRT）。

    两条渲染链路产物名不同：「合成成片」写 final_epN.mp4，剪辑页 EDL 渲染写
    final_epN_edit.mp4（见 edit_edl.render，两者互不覆盖）。原状态接口只认前者，
    EDL 渲染完成后成片页仍是空态——预览、下载、字幕全部不出现，用户以为没渲染成功。
    先按 _edit 找（信息更全，带字幕与混音），再退回不带后缀的。
    """
    for stem in (f"final_ep{eid}_edit", f"final_ep{eid}"):
        final = export_dir / f"{stem}.mp4"
        if final.exists():
            return final, export_dir / f"{stem}_mix.mp4", export_dir / f"{stem}.srt"
    return (export_dir / f"final_ep{eid}.mp4",
            export_dir / f"final_ep{eid}_mix.mp4",
            export_dir / f"final_ep{eid}.srt")


@router.get("/episodes/{eid}/export-status")
def episode_export_status(eid: int):
    """成片/字幕文件现状（前端刷新用）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        export_dir = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        final, mixf, srt = _episode_export_paths(export_dir, eid)
        return {"final_ready": final.exists(),
                "final_file": f"/api/episodes/{eid}/final-file" if final.exists() else "",
                "mix_ready": mixf.exists(),
                "mix_file": f"/api/episodes/{eid}/final-mix-file" if mixf.exists() else "",
                "srt_ready": srt.exists(),
                "srt_file": f"/api/episodes/{eid}/srt-file" if srt.exists() else ""}


@router.get("/episodes/{eid}/final-file")
def episode_final_file(eid: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        export_dir = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        f, _, _ = _episode_export_paths(export_dir, eid)
    if f.exists():
        return FileResponse(f, media_type="video/mp4")
    raise HTTPException(404, "成片尚未生成")


class BgmAnalyzeIn(BaseModel):
    ref: str


@router.post("/episodes/{eid}/bgm/analyze")
async def episode_bgm_analyze(eid: int, body: BgmAnalyzeIn):
    """只做分析：BPM / 第一拍偏移 / 拍点表 / 置信度（beat_ok=False 表示无明显节拍）。"""
    from . import sfx_library as sfx
    src = sfx.resolve(body.ref) if body.ref else None
    if not src:
        raise HTTPException(404, f"找不到 BGM 素材：{body.ref}")
    try:
        return await asyncio.to_thread(edit_bgm.analyze, Path(src))
    except Exception as e:
        raise HTTPException(400, f"分析失败：{e}")


class BgmAutoIn(BaseModel):
    ref: str
    mode: str = "global"        # global = 整集一条连续铺 | per_scene = 每场从新小节起
    bars: int = 4               # 循环长度按几个小节
    volume: float = 0.22
    fade_in: float = 0.8
    fade_out: float = 2.0
    duck: bool = True
    amount_db: float = 12.0


@router.post("/episodes/{eid}/bgm/auto")
async def episode_bgm_auto(eid: int, body: BgmAutoIn):
    """自动剪 BGM：按 EDL 的场景切换/台词入口做节拍吸附，铺满整集并写回混音配置。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        pid = ep.project_id
    try:
        return await asyncio.to_thread(
            edit_bgm.auto, pid, eid, body.ref, body.mode, max(1, min(body.bars, 16)),
            body.volume, body.fade_in, body.fade_out, body.duck, body.amount_db)
    except Exception as e:
        raise HTTPException(400, f"自动剪 BGM 失败：{e}")


@router.post("/episodes/{eid}/bgm/pick")
async def episode_bgm_pick(eid: int, body: dict | None = Body(None)):
    """一键选曲：按剧情从本地曲库挑一首，并直接铺满整集（#302）。

    body.apply=False 时只给候选（不改混音配置）。选曲口径见 `edit_bgm.pick()`。
    """
    apply = bool((body or {}).get("apply", True))
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        pid = ep.project_id
    try:
        info = await asyncio.to_thread(edit_bgm.pick, pid, eid)
    except Exception as e:
        raise HTTPException(400, f"选曲失败：{e}")
    if not info.get("picked"):
        raise HTTPException(400, "本地曲库里没有可用的 BGM（先下载几首）")
    if not apply:
        return {"ok": True, "applied": False, **info}
    try:
        made = await asyncio.to_thread(edit_bgm.auto, pid, eid, info["picked"]["ref"])
    except Exception as e:
        raise HTTPException(400, f"选曲成功但铺轨失败：{e}")
    return {"ok": True, "applied": True, **info, "auto": made}


@router.get("/episodes/{eid}/bgm-file")
def episode_bgm_file(eid: int):
    """自动剪出来的 BGM 轨（波形已归一，长度=成片长度），供界面试听。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        f = Path(edit_edl.edit_dir(ep.project_id)) / "bgm" / f"ep{eid}_bgm.wav"
    if f.exists():
        return FileResponse(f, media_type="audio/wav")
    raise HTTPException(404, "还没有自动剪过 BGM")


TRACK_KEYS = {"voice": "01_台词.wav", "bgm": "02_BGM.wav",
              "sfx": "03_音效.wav", "amb": "04_环境音.wav"}


@router.post("/episodes/{eid}/tracks/export")
async def episode_tracks_export(eid: int, body: dict | None = Body(None)):
    """分轨导出（#302 两种口径）。

    body.mode:
    - `full`  整体导出：4 条与成片等长的 WAV（默认，向后兼容）
    - `shots` 按分镜批量导出：`tracks_shots/s01…sNN/` 每镜 4 条 + `shots_manifest.json`
    - `both`  两份都出
    """
    mode = str((body or {}).get("mode") or "full").lower()
    video = bool((body or {}).get("video"))
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        pid = ep.project_id
        try:
            return await asyncio.to_thread(edit_tracks.export_tracks, pid, eid, db,
                                           None, mode, video)
        except Exception as e:
            raise HTTPException(400, f"分轨导出失败：{e}")


@router.get("/episodes/{eid}/tracks-zip")
def episode_tracks_zip(eid: int, scope: str = "shots"):
    """把整份分轨打包下载。scope=shots（按分镜，默认）/ full（整体）。"""
    import io
    import zipfile
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        sub = "tracks_shots" if scope != "full" else "tracks"
        base = voice_service.ASSETS_ROOT / str(ep.project_id) / "export" / \
            f"edit_ep{eid}" / sub
    if not base.is_dir():
        raise HTTPException(404, "还没导出过这个口径，先点对应的导出按钮")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(base.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(base).as_posix())
    buf.seek(0)
    name = f"ep{eid}_tracks_{'shots' if scope != 'full' else 'full'}.zip"
    return StreamingResponse(buf, media_type="application/zip",
                             headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/episodes/{eid}/track-file")
def episode_track_file(eid: int, name: str = "voice"):
    """单条分轨下载/试听。name ∈ voice / bgm / sfx / amb。"""
    fn = TRACK_KEYS.get(name)
    if not fn:
        raise HTTPException(404, f"未知轨道：{name}")
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        f = voice_service.ASSETS_ROOT / str(ep.project_id) / "export" / \
            f"edit_ep{eid}" / "tracks" / fn
    if f.exists():
        return FileResponse(f, media_type="audio/wav", filename=f"ep{eid}_{fn}")
    raise HTTPException(404, "这条轨还没导出（先点分轨导出）")


@router.get("/episodes/{eid}/edit-file")
def episode_edit_file(eid: int):
    """剪辑工程渲染出来的成片（与「合成成片」的 final_ep{eid}.mp4 并存，互不覆盖）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        f = voice_service.ASSETS_ROOT / str(ep.project_id) / "export" / f"final_ep{eid}_edit.mp4"
    if f.exists():
        return FileResponse(f, media_type="video/mp4")
    raise HTTPException(404, "剪辑成片尚未渲染")


@router.get("/episodes/{eid}/final-mix-file")
def episode_final_mix_file(eid: int):
    """分轨混音版（BGM/贴片音 + 台词，未烧字幕）：音轨已经调好、想自己再剪一版的场景用。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        export_dir = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        _, f, _ = _episode_export_paths(export_dir, eid)
    if f.exists():
        return FileResponse(f, media_type="video/mp4", filename=f"ep{eid}_mix.mp4")
    raise HTTPException(404, "分轨混音版尚未生成（先合成一次成片）")


@router.get("/episodes/{eid}/srt-file")
def episode_srt_file(eid: int):
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        export_dir = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        _, _, f = _episode_export_paths(export_dir, eid)
    if f.exists():
        return FileResponse(f, media_type="text/plain", filename=f"ep{eid}.srt")
    raise HTTPException(404, "字幕尚未生成")


# ---------- #194 已有音轨 → 逐句 SRT（本地 whisper + VAD） ----------

class AlignSrtIn(BaseModel):
    audio_path: str | None = None   # 不填：自动取剪辑分轨的 01_台词.wav → 否则成片音轨
    language: str = "zh"
    max_line: int = 18              # 一行最多几个字（超了在软标点处断）
    offset: float = 0.0             # 整体平移（秒）：拿旧 SRT 比对算出的恒定差可以用它校正
    out_name: str | None = None     # 不填：<音轨名>_asr.srt


@router.get("/asr/status")
def asr_status():
    ok, why = asr_service.available()
    return {"ready": ok, "why": why, "model": asr_service.MODEL,
            "python": asr_service.PYTHON, "local_only": True}


AUDIO_EXTS = {".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg"}


@router.post("/episodes/{eid}/align-srt")
async def episode_align_srt(eid: int, body: AlignSrtIn):
    """把一集**已有的音轨**对齐成逐句 SRT（不改原字幕，落 `_asr.srt`）。

    补的是 #194 的缺口：以前字幕时间轴只能来自 TTS 合成时长，外录/换配音就没辙。
    """
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        export = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        cands = [export / f"edit_ep{eid}" / "tracks" / "01_台词.wav",
                 export / f"edit_ep{eid}" / "01_台词.wav",
                 export / f"final_ep{eid}.mp4",
                 export / f"final_ep{eid}_edit.mp4"]
        src = Path(body.audio_path) if body.audio_path else next(
            (c for c in cands if c.exists()), None)
        if body.audio_path:
            # 只接受音频文件：以前随便给个路径也进 whisper，传目录/二进制会让任务在后面才炸
            if not src.is_file() or src.suffix.lower() not in AUDIO_EXTS:
                raise HTTPException(400, "audio_path 必须是音频文件（wav/mp3/m4a/flac/aac/ogg）")
        if not src or not src.exists():
            raise HTTPException(400, "没有可用音轨：先合成成片 / 导出分轨，或显式给 audio_path")
        # 只取文件名：out_name 带目录/`..`会让 Path.with_name 抛 ValueError（500），
        # 也不该允许把字幕写到别处
        name = Path(body.out_name or f"{src.stem}_asr.srt").name or f"{src.stem}_asr.srt"
        if not name.lower().endswith(".srt"):
            name += ".srt"
        # #319 定档：烧录字幕固定用 TTS 时间戳那份（final_ep{eid}.srt / final_ep{eid}_edit.srt），
        # 识别结果只作校对参考。这里直接占位保护，别让一次改名把烧录源覆盖掉。
        if name in (f"final_ep{eid}.srt", f"final_ep{eid}_edit.srt"):
            raise HTTPException(
                400, f"{name} 是烧录用字幕（TTS 时间戳），识别结果请换个名字（如 xxx_asr.srt）")
        out = src.with_name(name)
        params = {"audio_path": str(src), "out_path": str(out),
                  "language": body.language, "max_line": max(8, min(40, body.max_line)),
                  "offset": body.offset, "episode_id": eid,
                  "project_id": ep.project_id}
        t = task_queue.create_task(db, "asr_align", params)
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "asr_align", "audio": str(src),
            "out": str(out), "local_only": True}


@router.get("/episodes/{eid}/asr-srt-file")
def episode_asr_srt_file(eid: int):
    """#194 识别出来的字幕（`*_asr.srt`，与 TTS 时间戳那份 `final_ep{eid}.srt` 并存）。"""
    with SessionLocal() as db:
        ep = db.get(Episode, eid)
        if not ep:
            raise HTTPException(404, "剧集不存在")
        export = voice_service.ASSETS_ROOT / str(ep.project_id) / "export"
        cands = [export / f"edit_ep{eid}" / "tracks" / "01_台词_asr.srt",
                 export / f"final_ep{eid}_asr.srt"]
        f = next((c for c in cands if c.exists()), None)
    if not f:
        raise HTTPException(404, "还没有识别字幕（先点「对已有音轨逐句识别」）")
    return FileResponse(f, media_type="text/plain", filename=f"ep{eid}_asr.srt")


# ---------- 提示词模板（M2.6，Jellyfish 表同构） ----------

def _tpl_dict(t) -> dict:
    return {"id": t.id, "project_id": t.project_id, "stage": t.stage, "name": t.name,
            "content": t.content, "variables": json.loads(t.variables_json or "[]"),
            "is_default": t.is_default, "is_system": t.is_system,
            "stage_label": STAGES.get(t.stage, t.stage)}


@router.get("/prompt-templates")
def list_prompt_templates(project_id: int | None = None):
    with SessionLocal() as db:
        q = select(PromptTemplate)
        if project_id is not None:
            q = q.where((PromptTemplate.project_id == project_id) |
                        (PromptTemplate.project_id.is_(None)))
        else:
            q = q.where(PromptTemplate.project_id.is_(None))
        return [_tpl_dict(t) for t in db.scalars(q.order_by(PromptTemplate.stage,
                                                           PromptTemplate.id)).all()]


@router.get("/prompt-templates/stages")
def prompt_template_stages():
    return [{"stage": k, "label": v} for k, v in STAGES.items()]


class TemplateUpdate(BaseModel):
    name: str | None = None
    content: str | None = None
    is_default: int | None = None


@router.put("/prompt-templates/{tid}")
def update_prompt_template(tid: int, body: TemplateUpdate):
    from .services.prompt_templates import _vars_of
    with SessionLocal() as db:
        t = db.get(PromptTemplate, tid)
        if not t:
            raise HTTPException(404, "模板不存在")
        if t.is_system and (body.content is not None or body.name is not None):
            raise HTTPException(400, "系统预置模板只读，请先「复制为自定义」再改")
        if body.name is not None:
            t.name = body.name
        if body.content is not None:
            t.content = body.content
            t.variables_json = json.dumps(sorted(_vars_of(body.content)), ensure_ascii=False)
        if body.is_default is not None:
            if body.is_default:
                # 同 scope 同 stage 只能有一条默认
                for other in db.scalars(select(PromptTemplate).where(
                        PromptTemplate.stage == t.stage,
                        PromptTemplate.project_id == t.project_id)).all():
                    other.is_default = 1 if other.id == t.id else 0
            else:
                t.is_default = 0
        db.commit()
        return _tpl_dict(t)


class TemplateCreate(BaseModel):
    project_id: int
    stage: str
    name: str
    content: str
    is_default: int = 0


@router.post("/prompt-templates")
def create_prompt_template(body: TemplateCreate):
    from .services.prompt_templates import STAGES as _S, _vars_of
    if body.stage not in _S:
        raise HTTPException(400, "未知 stage")
    with SessionLocal() as db:
        t = PromptTemplate(project_id=body.project_id, stage=body.stage, name=body.name,
                           content=body.content,
                           variables_json=json.dumps(sorted(_vars_of(body.content)),
                                                     ensure_ascii=False),
                           is_default=body.is_default, is_system=0)
        db.add(t)
        db.commit()
        db.refresh(t)
        return _tpl_dict(t)


@router.delete("/prompt-templates/{tid}")
def delete_prompt_template(tid: int):
    with SessionLocal() as db:
        t = db.get(PromptTemplate, tid)
        if not t:
            raise HTTPException(404, "模板不存在")
        if t.is_system:
            raise HTTPException(400, "系统预置模板不可删除，只能改内容或另建自定义模板")
        db.delete(t)
        db.commit()
        return {"ok": True}


# ---------- 自强化提示词库（#90：Qwen-Image / MiniMax H3 实战词块统计） ----------

@router.get("/prompt-bank")
def prompt_bank_view():
    """词库全量视图：按 family 分组，weight=kept-1.5*failed 降序，含拉黑标记。"""
    from .services.prompt_bank import snapshot
    return snapshot()


class BankChunkIn(BaseModel):
    family: str                     # qwen_image | minimax_h3 | sdxl | flux2_klein
    kind: str = "image"             # image | video
    action: str = "add"             # add | remove
    text: str = ""
    key: str = ""                   # remove 时的词块 key


@router.post("/prompt-bank/chunk")
def prompt_bank_chunk(body: BankChunkIn):
    """手动增删词块（add 默认 kept=1 视为人工已验证；remove 按 key 删除）。"""
    from .services.prompt_bank import add_chunk, remove_chunk
    if body.action == "remove":
        ok = remove_chunk(body.family, body.key)
    else:
        text = (body.text or "").strip()
        if not text:
            raise HTTPException(400, "text 不能为空")
        ok = add_chunk(body.family, text, body.kind)
    if not ok:
        raise HTTPException(400, "操作失败（重复词块 / 池已满 / key 不存在）")
    return {"ok": True}


@router.post("/prompt-bank/harvest")
def prompt_bank_harvest():
    """提炼入库：扫描现存成功产物提示词（资产图/镜头视频），高频短语自动进词库。
    图片源 → qwen_image（场景/道具/角色图提示词）；视频源 → minimax_h3（镜头 video_prompt）。"""
    from .services.prompt_bank import harvest
    from .services.model_vocab import MODEL_PROMPT_VOCAB
    docs_img, docs_vid = [], []
    with SessionLocal() as db:
        for a in db.scalars(select(AssetImage).where(AssetImage.kind.in_(
                ("scene", "prop", "portrait", "character")))).all():
            if a.prompt and a.file_path and Path(a.file_path).exists():
                docs_img.append(a.prompt)
        for s in db.scalars(select(Shot).where(Shot.video_path != "")).all():
            if s.video_prompt and s.video_path and Path(s.video_path).exists():
                docs_vid.append(s.video_prompt)

    def _phrases(fams):
        out = set()
        for f in fams:
            for v in MODEL_PROMPT_VOCAB.get(f, {}).values():
                out.update(p.strip().lower() for p in str(v).split(",") if p.strip())
        return out

    # 跨族禁用：视频族方言词不进 Qwen 图片库；图像族 + wan 系方言词不进 H3 视频库
    img_fams = ("sdxl", "flux2_klein", "qwen_image")
    vid_fams = ("minimax_h3", "wan", "infinitalk")
    added_img = harvest(docs_img, "qwen_image", "image", forbid_extra=_phrases(vid_fams))
    added_vid = harvest(docs_vid, "minimax_h3", "video",
                        forbid_extra=_phrases(img_fams + ("wan", "infinitalk")))
    return {"sources": {"image": len(docs_img), "video": len(docs_vid)},
            "added": {"qwen_image": added_img, "minimax_h3": added_vid}}


@router.get("/radar")
def radar_state():
    """#300 研究雷达：读最近一轮的检索结果与决策状态（不触发检索）。"""
    from .services import radar as r
    return r.state()


@router.post("/radar/scan")
def radar_scan():
    """手动触发一轮检索。检索要 2 分多钟（GitHub 未登录限流 10 次/分，必须缓慢发），
    所以直接丢线程跑，接口立刻返回，前端轮询 /radar 看 running。"""
    import threading
    from .services import radar as r
    if r._running:
        return {"ok": False, "why": "已有一轮在跑"}
    threading.Thread(target=r.scan, daemon=True).start()
    return {"ok": True, "started": True}


@router.post("/radar/decide")
def radar_decide(body: dict = Body(...)):
    """用户拍板：accepted 采用 / deferred 搁置 / rejected 不采用。只记录，不改代码。"""
    from .services import radar as r
    iid = str(body.get("id") or "")
    status = str(body.get("status") or "")
    if not iid:
        raise HTTPException(400, "缺少 id")
    try:
        return r.decide(iid, status, str(body.get("note") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except KeyError as e:
        raise HTTPException(404, str(e))


@router.get("/skills")
def list_director_skills():
    """#199 十套导演/表演 Skill 的清单与口径（只读，供前端/文档展示）。

    这里返回的是**方法论落地位置**而不是提示词全文：真正进提示词的只有
    `skill_tokens` 出的 ≤28 词修饰语，其余几条（节拍表、一致性栈、节奏密度、
    九宫格）是流程约束，写进画面描述只会挤掉叙事。
    """
    from .services import director_skills as ds
    from .services import capability_catalog as cc
    from .services import manhua_team as mt
    return {
        "count": len(ds.SKILLS),
        # #298 全程序能力总览：按生产链路分组的 46 项已落地技能（人工口径 + 文件校验）
        "catalog": cc.catalog(),
        # #358 漫剧专家团队：14 个角色的职责/门禁/验收 + 合规口径（纯数据，前端直读）
        "team": mt.overview(),
        "skills": [{"id": k, "name": v} for k, v in ds.SKILLS.items()],
        # 限额是**分档**的：普通镜 2 条/28 词，打斗镜 3 条/38 词（短表情 + 受力链 + 场景交互）。
        # 早期这里只回普通档，看起来像全局限额，容易让人误判打斗镜的预算。
        "budget": {"max_items": ds._MAX_ITEMS, "max_words": 28,
                   "fight": {"max_items": 3, "max_words": 38},
                   "note": "普通镜 2 条/28 词；打斗镜 3 条/38 词"},
        "script": ds.script_guide(),
        "consistency_layers": list(ds.CONSISTENCY_LAYERS),
        "shot_density": {k: list(v) for k, v in ds.SHOT_DENSITY.items()},
        "acting_dims": list(ds.ACTING_DIMS),
        "nine_grid": ds.nine_grid_prompts(),
        "emotion_variants": {k: list(v) for k, v in ds.EMOTION_VARIANTS.items()},
        "impact_fx_whitelist": list(ds.IMPACT_FX_WHITELIST),
        "mcsla": ds.mcsla_order_note(),
    }


# ── 漫剧专家团队（#358）────────────────────────────────────────────────────
@router.get("/team")
def manhua_team_overview():
    """漫剧专家团队：角色名册、阶段主责与门禁、交接协议、S 级指标、合规口径。

    只读纯数据；前端「技能总览 → 漫剧专家团队」分区直接渲染。合规条款按
    16 号令条号标注，改口径请同时改 `services/manhua_team.py` 的注释。
    """
    from .services import manhua_team as mt
    return mt.overview()


@router.get("/team/role/{rid}")
def manhua_team_role(rid: str):
    from .services import manhua_team as mt
    r = mt.role(rid)
    if not r:
        raise HTTPException(404, "无此角色：%s" % rid)
    return r


@router.post("/team/classify")
async def manhua_team_classify(body: dict):
    """分类定级：预算（万元）/ 是否特殊题材 / 是否首页首屏主推 → 一类/二类/三类 + 许可与标注要求。"""
    from .services import manhua_team as mt
    return mt.classify(
        budget_wan=body.get("budget_wan") or 0,
        special=bool(body.get("special")),
        special_topics=body.get("special_topics") or [],
        homepage_push=bool(body.get("homepage_push")),
    )


@router.post("/team/check-text")
async def manhua_team_check_text(body: dict):
    """台词/字幕文本门禁：命中红线词给定位与改法，超 15 字的句子单列。不阻断写入。"""
    from .services import manhua_team as mt
    return mt.check_text(str(body.get("text") or ""),
                         line_chars=int(body.get("line_chars") or 15))


# ── 实物比例锚库（#318）──────────────────────────────────────────────────
@router.get("/scale-anchors")
async def scale_anchors(q: str = "", kind: str = "", page: int = 1, size: int = 60):
    """常用物品/场景/人物的真实比例边界（cm），可分页。

    数据来自公开标准、商品标注与人体制式（ISO 216 / GA 458-2013 / GB 50096 /
    GB/T 3328 / JGJ 367 / 邮政纸箱规格 / 人体比例实测），见
    `docs/real_world_scale_anchors.md`。这些边界同时用于三处：资产出图提示词注入、
    首帧道具尺度句、质检数值判据。
    `kind` 取 `object` / `scene`；`size<=0` 返回全量（导出用）。
    """
    from .services import real_scale as rs
    data = rs.catalog(q, kind, page=page, size=size)
    return {**data, "person": rs.human_ratio_bounds(),
            "stylized_presets": sorted(rs.STYLIZED_PRESETS), "stats": rs.stats()}


@router.get("/scale-anchors/match")
async def scale_anchors_match(text: str = ""):
    """调试用：看一段道具/场景描述会命中哪条锚，以及会写进提示词的那句话。"""
    from .services import real_scale as rs
    a = rs.lookup(text)
    return {"matched": a.as_dict() if a else None,
            "object_clause": rs.object_clause(text),
            "scene_clause": rs.scene_clause(text),
            "bounds_cm": rs.bounds_cm(text)}


@router.post("/scale-anchors")
async def scale_anchor_create(body: dict):
    """新增一条锚（id 不传则自动生成）。内置 id 传入即视为改值。"""
    from .services import real_scale as rs
    try:
        item = rs.upsert(body or {})
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "item": item, "stats": rs.stats()}


@router.put("/scale-anchors/{anchor_id}")
async def scale_anchor_update(anchor_id: str, body: dict):
    """改一条锚：lo / hi / typ / hint / src / zh / en / kind。内置条目写入覆盖层。"""
    from .services import real_scale as rs
    payload = dict(body or {})
    payload["id"] = anchor_id
    try:
        item = rs.upsert(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "item": item, "stats": rs.stats()}


@router.delete("/scale-anchors/{anchor_id}")
async def scale_anchor_delete(anchor_id: str):
    """删一条锚：内置条目是隐藏（可 restore），自定义条目直接移除。"""
    from .services import real_scale as rs
    try:
        out = rs.remove(anchor_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, **out, "stats": rs.stats()}


@router.post("/scale-anchors/{anchor_id}/restore")
async def scale_anchor_restore(anchor_id: str):
    """把内置条目恢复出厂值（清掉改值与删除标记）。"""
    from .services import real_scale as rs
    out = rs.restore(anchor_id)
    return {"ok": True, **out, "stats": rs.stats()}


@router.post("/scale-anchors/import")
async def scale_anchor_import(body: dict):
    """批量导入：`{"rows":[{zh,en,lo,hi,typ,hint,src,kind}], "replace":false}`。

    也接受 CSV 文本（`csv` 字段，首行表头：zh,en,lo,hi,typ,hint,src,kind）。
    """
    from .services import real_scale as rs
    import csv
    import io
    rows = body.get("rows")
    if rows is None and body.get("csv"):
        rows = list(csv.DictReader(io.StringIO(body["csv"])))
    if not isinstance(rows, list):
        raise HTTPException(400, "rows 必须是数组，或提供 csv 文本")
    out = rs.import_rows(rows, bool(body.get("replace")))
    return {"ok": True, **out, "stats": rs.stats()}


@router.get("/scale-anchors/export")
async def scale_anchor_export(fmt: str = "json"):
    """导出全量锚（json / csv），方便批量改完再导回来。"""
    from .services import real_scale as rs
    from fastapi.responses import PlainTextResponse
    import csv
    import io
    items = rs.export_rows()
    if fmt != "csv":
        return {"total": len(items), "items": items}
    buf = io.StringIO()
    fields = ["id", "kind", "zh", "en", "lo", "hi", "typ", "hint", "src"]
    w = csv.DictWriter(buf, fieldnames=fields)
    w.writeheader()
    for it in items:
        w.writerow({**{k: it.get(k) for k in fields if k not in ("zh", "en")},
                    "zh": "/".join(it.get("zh") or []),
                    "en": "/".join(it.get("en") or [])})
    return PlainTextResponse(buf.getvalue(), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": 'attachment; filename="scale_anchors.csv"'})


# ================================================================ 动效（#390）
# HyperFrames 把 HTML+GSAP 合成渲成片段。这里只做四件事：报模板/能力、建任务、
# 列产物、回文件。真正的渲染在 services/motion_graphics.py，跑在线程里。

@router.get("/motion/templates")
async def motion_templates():
    """模板元数据 + 尺寸档 + 引擎能力探测（缺 node/ffmpeg/Chrome 会列在 missing 里）。"""
    return {"templates": motion_graphics.TEMPLATES, "sizes": motion_graphics.SIZES,
            "status": motion_graphics.status()}


@router.get("/projects/{pid}/motion")
async def motion_list(pid: int):
    return {"jobs": motion_graphics.list_jobs(pid), "status": motion_graphics.status()}


@router.post("/projects/{pid}/motion")
async def motion_create(pid: int, body: dict | None = None):
    """建一条动效任务。body: {template, size, body:{字段…}, duration?, fps?, format?}"""
    body = body or {}
    tpl = body.get("template") or "sticker_card"
    try:
        spec = motion_graphics.spec_for(tpl, body)          # 参数错在这里就 400
    except Exception as e:                                   # noqa: BLE001
        raise HTTPException(400, str(e))
    if not motion_graphics.status()["ok"]:
        raise HTTPException(400, "动效引擎缺件：" + "、".join(motion_graphics.status()["missing"]))
    job_id = body.get("job_id") or motion_graphics._slug(tpl)
    fmt = (body.get("format") or "mp4").lower()
    with SessionLocal() as db:
        t = task_queue.create_task(db, "motion_graphics",
                                   {"project_id": pid, "template": tpl, "spec": spec,
                                    "job_id": job_id, "format": fmt,
                                    "fps": int(body.get("fps") or 30)})
    task_queue.spawn_bg(_run_bg(t.id))
    return {"task_id": t.id, "task_type": "motion_graphics", "job_id": job_id,
            "duration": spec["duration"], "size": spec.get("size")}


def _motion_file(pid: int, job_id: str, name: str) -> Path:
    """job_id 只许字母数字下划线短横，别让 URL 走出项目目录。"""
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", job_id or ""):
        raise HTTPException(400, "非法的动效作业名")
    p = Path(motion_graphics.ASSETS_ROOT) / str(pid) / "motion" / job_id / name
    if not p.is_file():
        raise HTTPException(404, "文件不存在")
    return p


@router.get("/motion/{pid}/{job_id}/cover")
def motion_cover(pid: int, job_id: str):
    return FileResponse(_motion_file(pid, job_id, "cover.png"),
                        media_type="image/png", headers=_NO_STORE)


@router.get("/motion/{pid}/{job_id}/file")
def motion_file(pid: int, job_id: str):
    """直接回渲染结果（mp4 预览用；mov 就是带 alpha 的 ProRes）。"""
    d = Path(motion_graphics.ASSETS_ROOT) / str(pid) / "motion" / job_id
    for name, mt in (("out.mp4", "video/mp4"), ("out.mov", "video/quicktime"),
                     ("out.webm", "video/webm")):
        p = d / name
        if p.is_file():
            return FileResponse(p, media_type=mt, headers=_NO_STORE)
    raise HTTPException(404, "还没渲染完")


@router.delete("/projects/{pid}/motion/{job_id}")
async def motion_delete(pid: int, job_id: str):
    ok = motion_graphics.delete_job(pid, job_id)
    if not ok:
        raise HTTPException(404, "动效作业不存在")
    return {"deleted": job_id}


# 允许 uvicorn 启动时建表
init_db()

