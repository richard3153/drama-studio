"""镜头生成服务（M3）：首帧 / 尾帧 / 双帧 i2v 视频 / 九宫格故事板。

分工（对齐 Jellyfish / ArcReel 的 stage 划分）：
- 首帧、尾帧：单图生成（SDXL 底模，按风格族选模型），走镜头卡里已组装好的提示词；
- 视频：Wan2.2 i2v 双帧链路（Q4 GGUF + 4 步 LoRA），首帧必给、尾帧按 needs_end_frame 决定；
- 九宫格：宫格候选构图，仅动漫族开放，裁单格可直接当首帧。
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
import re
import shutil
from pathlib import Path

from sqlalchemy import select

from ..adapters.comfyui_adapter import ComfyUIAdapter, ComfyUIError
from ..config import BASE_DIR, COMFYUI_DIR
from .. import settings as app_settings
from ..db import AssetImage, Character, Project, SessionLocal, Shot, TaskRecord
from ..scheduler.queue import update_progress
from ..scheduler.vram import pick_model, registry
from ..style_presets import ANTI_OVER_RENDER_NEG, anti_over_render_neg, style_family
from .dialects import clamp_duration, negative_for as dialect_negative, wrap_video_prompt
from .prompt_templates import neg_for
from . import character_bible as cbible
from . import h3_embeds, h3_extras
from . import consistency_lib   # #421 姿态三轴（与组装侧同源，避免两处拼法漂移）

logger = logging.getLogger(__name__)

ASSETS_ROOT = BASE_DIR / "data" / "projects"


def _write_meta_sidecar(media_path: str | Path, payload: dict) -> None:
    """在产物旁写同名 `.meta.json`（#191，借鉴 Tela 的 `outputs/xxx.meta.json`）。

    为什么不只写库里的 `AssetImage.meta_json`：产物会被手动复制、发给别人、挪到别的
    目录，库里的元数据不跟着文件走。侧车跟着文件走，打开目录就知道这条片是怎么来的。

    失败一律静默：元数据是附注，绝不能因为它把刚跑出来的成片搞挂。
    """
    try:
        p = Path(media_path)
        meta = dict(payload)
        from datetime import datetime
        meta["generated_at"] = datetime.now().isoformat(timespec="seconds")
        meta["file"] = p.name
        p.with_suffix(".meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning("写 meta 侧车失败（忽略）：%s", e)

# 2026-12-09：`FRAME_WF = "scene_sdxl.json"` 已删除 —— 首帧退出 SDXL 后没有任何调用点
# （`_gen_frame` 现在直接走 `_qwen_frame`）。模板文件本身留着，别的链路没引用它。
# 视频模板：低显存档默认 Wan2.1 480P fp8 + 4 步蒸馏（单模型，8G 实测 480x832x33 ≈108s）；
# Wan2.2 Q4 GGUF 双模型画质更好但 GGUF 权重在显存不足时要 CPU 反量化，实测 18 分钟/33 帧，只作高质离线档。
# 2026-11-24 全局拍板：视频一律 MiniMax H3（本地 Q2_K gguf，ImageToVideo 节点，24fps 音视频 latent）
VIDEO_WF_BY_MODEL = {
    "vid_wan21_480p": "i2v_wan21_480p.json",
    "vid_wan22_flf_q4": "i2v_first_last.json",
    "vid_h3_int8": "video_h3_i2v.json",
    "vid_h3_turbo": "video_h3_turbo.json",
    # 【#340】H3 Turbo 8 步档：同一套底模 + 同一份 LoRA，只把采样步数 4→8，
    # 用来压换脸/偏色这类"收敛不够"的问题。漏登记会回落到 VIDEO_WF（Wan2.1），
    # 加载后直接报"模板中不存在节点 class_type=MiniMaxH3ImageToVideo"。
    "vid_h3_turbo8": "video_h3_turbo8.json",
    # 【#360】pi-H3 1.5（2/4 步蒸馏 + DWD 免 VAE 解码）：与 turbo 同一份底模，
    # 换成 LakonLab pi-Flow 适配器 + pi-Flow Scheduler + DWD Decode 解码。
    # 模板里没有 LoraLoaderModelOnly（适配器走 "Load LakonLab Adapter"），
    # 配方 sidecar 的 lora 字段会空着，改由 adapter 字段记（见下方 _recipe）。
    "vid_h3_pi2": "video_h3_pi2.json",
    "vid_h3_pi4": "video_h3_pi4.json",
    # 【#373】Pika H3 Flex：Pika 在 H3 上后训练的 6 步蒸馏 LoRA（PDMD 蒸馏 + ReFL/DPO），
    # 走官方模板口径：lcm 采样器 + 手动 sigma 表（1.0→0.0 七个断点）+ fl2va LoRA。
    # 与 turbo 档同一份 int8 底模，只是 LoRA 与调度不同，缓存可复用。
    # 【#429p 摘除】vid_h3_pika6 / vid_h3_pika6_r2va 已从本表和 models.yaml 一并摘掉：
    # 768×1344/124 帧正式参数下仍是颜色反转 + 噪点、90 帧后退化成色块（抽帧见
    # docs/img/_acc429n/），加上 2026-12-24 在 544×960 上的同形态判读，两轮结论一致。
    # 工作流与 LoRA 权重留在盘上；老脚本点名这两个键时由 resolve_video_model() 回落 turbo。
    # 【#374】H3 参考生视频（ref2va）正式档位：模板是 `video_h3_r2v.json`
    # （MiniMaxH3ReferenceToVideo，最多 9 图参考）。这里登记 i2v 模板而不是 r2v 模板，
    # 是因为 r2v 模板**没有** ImageToVideo 节点：参考图凑不出来时硬套 i2v 的
    # overrides 会直接 400（"模板中不存在节点 class_type=MiniMaxH3ImageToVideo"）。
    # 真正切模板在下面 r2v 分支里做，参考图齐了才换。
    "vid_h3_r2v": "video_h3_i2v.json",
    # 【#374】同名家族的第二档：`vid_h3_ref2va` 用官方**参考图专用**底模
    # （minimax_h3_ref2va_pruned_int8_convrot，本地早就有 19.53G 那份，一直没接）。
    # 与 r2v 档的区别只有 UNETLoader 的权重：r2v 拿 fl2va 主模型硬吃参考图，
    # ref2va 是专门按参考图训练的，身份/场景保真度更好。同样先按 i2v 装模板。
    "vid_h3_ref2va": "video_h3_i2v.json",
    # 【#378】ref2va 的 6bit 版：官方仓库那只 `minimax_h3_ref2va_pruned_w6a8`
    # （14.89 GiB）下完后补的档位。与 int8 版只差 UNETLoader 的权重，
    # 8G 上 staged 从 19.5G 降到 14.9G，长片/多参考图时更不容易被换页拖死。
    # 【#385c】ref2va + 官方 ref2v 同族 4 步蒸馏 LoRA：模板拓扑与 #385b 的 guide 版完全一致，
    # 只多一个 LoraLoaderModelOnly（minimax_h3_ref2v_turbo_4step_v0.1）且采样 25→4 步。
    # 同镜同 seed 实测 13 分 06 秒 → **2 分 40 秒**，首帧差 6.3/255、帧锐度 2.55-3.00 与
    # 25 步的 2.09-3.16 同档、末帧单调推进不回位（见 docs/img/h3_ref2v_lora4_ab.png）。
    # 同样先按 i2v 装模板，真模板在 r2v 分支里换。
    "vid_h3_ref2va_lora4": "video_h3_i2v.json",
    "vid_h3_ref2va_w6a8": "video_h3_i2v.json",
    # 【#383】Pika Flex 6 步 × ref2va（ref2va 专用 6 步蒸馏 LoRA）——【#429p 摘除】同 vid_h3_pika6，
    # 不再登记；工作流 video_h3_pika6_ref2va.json 与 LoRA 权重仍在盘上。
    # 【#375】w6a8 6bit 底模档：模板与 turbo 完全一致，只把 UNETLoader 的权重换成
    # `minimax_h3_fl2va_pruned_w6a8.safetensors`（14.89 GiB，比 int8 小 24%）。
    "vid_h3_w6a8": "video_h3_w6a8.json",
    # 【#204】LTX-2.3 22B distilled（本地权重）单阶段 i2v：25fps、原生音频 latent，
    # 模板由 ComfyUI blueprint `image_to_video_ltx_2_3` 简化而来（去掉了需要
    # ltx-2.3-spatial-upscaler 的二阶段上采样，本机没有那份权重）。
    "vid_ltx23_distilled": "video_ltx23_i2v.json",
    # 【#397】Wan2.2 TI2V-5B + Turbo 4 步 LoRA（lightx2v 蒸馏，hum-ma 转 fp16）：
    # 5B 单模型、原生 24fps/121 帧=5s、48ch latent（VAE 用 wan2.2_vae）。
    # 模板的 latent 节点是 Wan22ImageToVideoLatent —— 没有 end_image、也没有
    # positive/negative 输出，所以它**只能单帧 i2v**，双帧/转场链路不能派给它。
    "vid_wan22_ti2v5b_4s": "i2v_ti2v5b_4step.json",
}
VIDEO_WF = "i2v_wan21_480p.json"
DEFAULT_VIDEO_MODEL = "vid_h3_turbo"   # 兜底常量；实际以 settings.models.default_video 为准
# 【#385】兜底也改 turbo：settings 读不到时的老兜底是 Wan2.1 480P，画质/音画同步都差一档，
# 而且与"其余一律 turbo"的口径不一致。

# 参考生视频（转场镜 / 首尾帧双帧约束）可用档：模板里必须真有 end_image 输入。
#   · vid_h3_ref2va    → video_h3_i2v.json（ref2va 专用底模，MiniMaxH3ImageToVideo + 24fps
#                        音视频 latent；选它走分镜视频时还会自动挂 r2v 参考图模板）
#   · vid_h3_turbo     → MiniMaxH3ImageToVideo（首帧 + 可选尾帧，24fps，带原生音频 latent）
#   · vid_wan22_flf_q4 → WanFirstLastFrameToVideo（首尾帧强制双帧，16fps，High/LowNoise 双模型 4 步）
# 单帧 i2v 模板（i2v_wan21_480p.json / video_h3_i2v.json 里尾帧是可断开的）也能双帧，但
# 转场链路要求两端都锁帧 + 1–2s 短帧，只在这几档上做过验证，其它档不进面板。
# 【#385】用户拍板：**"带参考图"这档默认就用 ref2va**（参考图专用底模，身份/场景保真度
# 比 turbo 高），其余（普通分镜视频 / 口型 / 续写）一律 turbo。转场链路 `_h3_dims` +
# `MiniMaxH3ImageToVideo` 节点名与 turbo 完全一致，所以 ref2va 直接可以顶上去。
# 【#429p】已摘除的视频档：不在 models.yaml 登记、不在任何映射表里，只留在这里做"老请求回落"。
# 为什么留着这层：前端缓存 / 手工脚本 / 旧任务参数里可能还带着这两个键，直接 KeyError 或
# 静默回落到 VIDEO_WF（Wan2.1 模板）都会变成难查的现场；这里统一改成"回落默认档 + 一句人话"。
REMOVED_VIDEO_MODELS = {
    "vid_h3_pika6": "Pika Flex 6 步（i2v）",
    "vid_h3_pika6_r2va": "Pika Flex 6 步 × ref2va",
}
REMOVED_VIDEO_REASON = ("实测出片损坏：768×1344 正式参数下颜色反转 + 噪点、90 帧后退化成色块，"
                        "抽帧见 docs/img/_acc429n/")


def resolve_video_model(key: str | None) -> tuple[str, str]:
    """把"可能已摘除的档位"换成可用档。返回 (实际用的档, 给用户看的提示)。

    - 空 → 默认档，无提示；
    - 已摘除的两档 → 默认档，附一句"已从候选摘除、本次改用 X"；
    - 其它 → 原样返回，无提示。
    """
    k = (key or "").strip()
    if not k:
        return "", ""
    if k in REMOVED_VIDEO_MODELS:
        fallback = default_video_model()
        return fallback, (f"{REMOVED_VIDEO_MODELS[k]} 已从候选里摘除（{REMOVED_VIDEO_REASON}），"
                          f"本次改用 {fallback}")
    return k, ""


# 显存余量告警（#429p）：headroom 0.5 档下同一档 turbo 的实测——
# 124 帧 427.6s（采样期最低空闲 0.86G）vs 56 帧 290.1s（最低 0.37G），按帧算慢 53%。
# 也就是说"标称耗时"只在机器空载时成立；余量被桌面/后台吃掉后，一镜的时间会翻倍。
VRAM_TIGHT_GB = 0.5          # 低于这个余量就告警（headroom 档位留的就是 0.5G）
VRAM_TIGHT_RATIO = 1.5       # 提示口径：慢 50% 以上


def vram_cost_warning(free_gb: float | None, model_label: str = "") -> str:
    """余量不足时给一句可读的告警；余量正常返回空串。"""
    if free_gb is None:
        return ""
    if free_gb >= VRAM_TIGHT_GB:
        return ""
    return (f"当前显卡只剩 {free_gb:.2f}G（低于 {VRAM_TIGHT_GB:.1f}G）：实测同档会比标称慢 "
            f"{int((VRAM_TIGHT_RATIO - 1) * 100)}% 以上{('（' + model_label + '）') if model_label else ''}。"
            "关掉占显存的程序能明显提速；不着急可以照跑。")


REF_VIDEO_MODELS = ("vid_h3_ref2va", "vid_h3_turbo", "vid_h3_turbo8", "vid_wan22_flf_q4")


# 走 `MiniMaxH3ReferenceToVideo`（<Picture N> 多参考图，**无 first/last_frame 输入**）的档位家族。
# 这些档只能做"纯参考图生视频"，不能做首尾帧约束；转场链路遇到它们要改派 turbo。
_R2V_FAMILY = ("vid_h3_r2v", "vid_h3_ref2va", "vid_h3_ref2va_lora4",
               "vid_h3_ref2va_w6a8")

# 【#397】TI2V-5B 档位常量 + 统一的 fps 口径。
TI2V5B_MODEL = "vid_wan22_ti2v5b_4s"


def _video_fps(model_key: str, family: str) -> int:
    """各家族原生帧率：LTX 25 / H3 24 / TI2V-5B 24 / 其余 Wan 16。

    之前三处调用点都是硬写 `24 if family == "minimax_h3" else 16`，5B 挂进 wan22 家族
    后会被当成 16fps —— 24fps 原生帧按 16fps 播就是 1.5 倍慢动作，音画全错。
    """
    if family == "ltx":
        return 25
    if family == "minimax_h3" or model_key == TI2V5B_MODEL:
        return 24
    return 16


def default_video_model() -> str:
    """生视频主链路默认档（后台配置可改，改完即时生效）。"""
    return (app_settings.get("models", "default_video") or "").strip() or DEFAULT_VIDEO_MODEL


def video_sampling_overrides(wf: dict) -> dict:
    """视频采样模式补丁（Wan 系模板里的 WanFlowVelocity 节点）。

    模板里没有该节点（H3 音视频模板、旧模板）就原样返回空字典，链路不受影响。
    sampling:
      · flow                —— 标准 flow matching，latent 按 sigma 叠噪、从纯噪声起跑；
                               shift 8.0 与 Wan2.1 内置默认一致，等于不改行为。
      · img_to_img_velocity —— 图生图速度矢量采样，不叠噪，以参考 latent 为初值。

    "velocity" 到底好不好必须看片：i2v 的参考 latent 是 WanFirstLastFrameToVideo
    造的全零底，换成不叠噪后起点不再是标准噪声样本，要靠首帧 concat 条件自己推画面。
    所以默认仍是 flow，配置项留给实拍对比用。
    """
    classes = {n.get("class_type") for n in wf.values() if isinstance(n, dict)}
    if "WanFlowVelocity" not in classes:
        return {}
    ids = [nid for nid, n in wf.items()
           if isinstance(n, dict) and n.get("class_type") == "WanFlowVelocity"]
    sampling = (app_settings.get("models", "video_sampling") or "flow").strip()
    if sampling not in ("flow", "img_to_img_velocity"):
        sampling = "flow"
    try:
        shift = float(app_settings.get("models", "video_shift") or 8.0)
    except (TypeError, ValueError):
        shift = 8.0
    out = {}
    for i in range(len(ids)):
        prefix = "WanFlowVelocity" if len(ids) == 1 else f"WanFlowVelocity@{i}"
        out[f"{prefix}.sampling"] = sampling
        out[f"{prefix}.shift"] = shift
    return out


def ref_video_model() -> str:
    """参考生视频（带参考图 / 首尾帧 / 转场双帧）档位。

    #385 用户拍板：默认 **ref2va**（参考图专用底模，身份与场景保真度更好），
    其余链路（普通分镜视频、口型、镜内续写）一律 turbo。
    """
    return (app_settings.get("models", "ref_video") or "").strip() or "vid_h3_ref2va"


def talk_video_model() -> str:
    """口型（音频驱动）档位。"""
    return (app_settings.get("models", "talk_video") or "").strip() or "vid_talk_infinitetalk"


def ref_image_key(style_fam: str) -> str:
    """九宫格拼版（SDXL）底模：动漫/手绘族与写实/3D 族分开配。

    原注释写的是"参考生图（首帧锁脸通道）"——首帧自 2026-12-09 起全量走 Qwen-Image，
    这条 SDXL 选型只剩九宫格拼版还在用（见 `generate_grid_storyboard`）。
    """
    if style_fam in ("anime", "paint"):
        return (app_settings.get("models", "ref_image_anime") or "").strip() \
            or "img_animaginexl"
    return (app_settings.get("models", "ref_image_photo") or "").strip() \
        or "img_realvisxl"
# 2026-11-26 实测账（推翻 11-24 的"H3 一律"拍板，按显存分层）：
#   H3 int8/turbo 用同一份 20GB int8 底模，8G 卡全靠 comfy_aimdo 分页，
#   冷启动后首条 >40 分钟（#365 直接撞 2400s 超时）、热态也要 2-4 分钟起，
#   而且长采样会撞 `access violation reading 0x…` 把进程打死（#359）。
#   → 8G 默认走 Wan2.1 480P（fp8 + 4step LoRA，实测 108s/条）；
#   显存 ≥16G 或单镜要 H3 音视频 latent 时，显式传 model_key="vid_h3_turbo"。
GRID_WF = "grid_storyboard.json"
IPA_WF = "scene_ipadapter.json"      # SDXL IPAdapter 锁脸（easy ipadapterApply，PLUS 预设）
IPA_WF_DUAL = "scene_ipadapter_dual.json"  # 双人镜链式双 IPA（两张单人参考串接）
# 2026-12-09：`IPA_WEIGHT`(0.5) 与 `IPA_WEIGHT_LEGACY`(0.75) 随首帧 SDXL 通道一起删了 ——
# 现在唯一还在用 IPA 的是九宫格拼版，它自己显式传 `ipa_weight`（默认 0.65）。
# 双人/多人镜的 IPA 预设（2026-12-05）：FACEID PLUS V2 只迁移"这张脸是谁"，
# 不迁移参考图的构图/背景。PLUS (high strength) 会把"脸占满画面"的版式一起搬过来，
# 无论提示词怎么写都出贴脸特写。
IPA_PRESET_MULTI = "FACEID PLUS V2"
IPA_PRESET_LAYOUT = "PLUS (high strength)"
# ControlNet 构图通道（2026-12-06）：SDXL IPA 只能锁"人是谁"，锁不住"站哪、多大、什么景别"。
# openpose 只给肢体位置、depth 给空间与景别，两者叠在 conditioning 上（不动 model 链，IPA 的
# model patch 照旧生效）。
# 【2026-12-09】规划器 `_cn_plan` 已随首帧 SDXL 通道删除，`_ipa_gen` 的 `cn` 参数现在没有
# 任何调用方会传（恒 None）。这两条带 CN 的模板与四个权重常量**留着**：`_ipa_gen` 里的 cn 分支
# 仍是可用的通用能力（比如将来给九宫格加 depth 钉版式），删了就得整段重写。
IPA_WF_CN = "scene_ipadapter_cn.json"            # 单 IPA + depth + openpose
IPA_WF_DUAL_CN = "scene_ipadapter_dual_cn.json"  # 链式双 IPA + depth + openpose
CN_DEPTH_W = 0.68      # depth：构图/景别/空间钉死。A/B 实测：0.55 太弱（构图被 IPA 版式抢走，
                       # 出成贴脸特写），0.65/0.75 都能保住三人站位，取中间值兼顾质感与结构
CN_POSE_W = 0.4        # openpose：肢体位置。单独使用时会把人物按骨架占比放成特写，
                       # 所以只在 cn_mode=both 时作为辅助层，且提前收手
CN_POSE_END = 0.45     # openpose 提前收手：后半程让提示词决定姿态微调
CN_DEPTH_END = 0.75
# 尾帧续接首帧的重绘强度（2026-12-05）：0.42 时脸/服装/站位/光线基本不动，
# 只有姿态与表情能小幅推进；再高就会换脸换景（等于又变成两次独立生成）。
END_FRAME_DENOISE = 0.42

# 【#294】Qwen 图像通道的 CFG。**默认 1.0 不动**：qwen_image_2.1_int8 是
# CFG 蒸馏档，抬 cfg 会二次引导炸对比度（README #40 / CHANGELOG 已记过"cfg=1 蒸馏"）。
# 负向要生效只能走注意力层：模板里插了 `NAGuidance`（Normalized Attention Guidance，
# 官方描述就是 "enabling negative prompts on distilled/schnell models"），
# 采样时把 KSampler.negative 那条条件真正用上，cfg 仍是 1。
# 环境变量 DS_QWEN_CFG 留着做对照实验，默认不覆盖模板值。
QWEN_CFG = float(os.getenv("DS_QWEN_CFG", "1.0") or 1.0)

# 【#429c】首帧/帧图的墙钟预算。原来 900 秒，对 8G 卡是**会把正确结果掐掉**的：
# 2511 编辑档 20 步一测 271s/张，加上冷启动 stage 19.5GB 要 330~450s，一次就顶到
# 700s 以上；再叠一次排队就直接被标 interrupted，而 ComfyUI 侧刚算完的图被 abort 丢掉，
# 用户看到的是"又慢又白跑"。放到 1800s，真正的卡死仍由 adapter 里的无进度看门狗
# （`video_stall_minutes` + ws 心跳）负责判死，墙钟不再是唯一裁判。
_FRAME_TIMEOUT = float(os.getenv("DS_FRAME_TIMEOUT", "1800"))

# 【#413b】近景空镜锚这一档专用的 img2img CFG。
# 实测（`scripts/probe_closeup_cfg.py`，同一张无人海畔底板）：
#   cfg 1.0 / denoise 0.75 → 纯空镜，一个人都不长
#   cfg 2.5 / denoise 0.75 → 仍无人
#   cfg 3.5 / denoise 0.75 → 右侧长出持剑的人（贴边被裁）
#   cfg 3.5 / denoise 0.90 → 近景人像 + 海景，构图成立
# 结论：cfg=1 时正向提示词几乎不参与，init 说什么就是什么；"近景拍不成/一看就是
# 全身全景"这一整类现象都是它造成的。这里只给近景空镜锚抬高，不动其他通道
# （场景弱锚/定妆锚的历史形态已被用户接受，全局抬 cfg 会连带改掉它们）。
I2I_CFG_CLOSEUP = float(os.getenv("DS_I2I_CFG_CLOSEUP", "3.5") or 3.5)

# 首帧引擎（2026-12-09 定稿）：**只有 Qwen-Image 一条**。资产板 100% 是 Qwen 出的，
# 首帧必须同族，整集画风才可能一致。SDXL 已从首帧链路退出，只保留两条轻量用途：
# `refine_img2img`（3D 白模细化）与 `grid_storyboard`（九宫格）；`frame_engine=sdxl`
# 现在会**降级为 qwen 并在进度里说明**，不再真的切过去（对比实测见 CHANGELOG #178：
# 同镜同 seed 下 SDXL 版结构崩坏——腿劈叉、碎玻璃当图层贴脸前、比例错位）。
# 原 SDXL 首帧专用的 7 个函数（_img2img / _cn_plan / _pose_preflight / _cn_hint_fit /
# _trim_hint_cache / _pose_ratio / _face_crop_path）已在 #180 一并删除，
# 首帧相关的任何新逻辑都写在 `_qwen_frame` 里。`_ipa_gen` 例外：九宫格拼版还在用它。
# 以同场景上一镜为 init 时的重绘强度：构图承接，姿态小幅推进
QWEN_CHAIN_DENOISE = 0.55

# 2026-12-06：竖屏首帧被 anime 底模画成"上下两格漫画分镜"（480x832 实测：白边框 + 同一张脸
# 上下各画一遍）。提示词里并没有 panel 类词，是 "TV anime + 竖向窄画幅" 的常见退化解；
# 首帧是 i2v 的驱动图，一旦分成两格，视频会照着两格运动。这里统一从负向挡掉分格/边框/拼贴。
NO_PANEL_NEG = ("comic panel, manga page, multiple panels, split screen, two panels, "
                "three panels, stacked panels, triptych, diptych, frame border, "
                "white border, black border, panel gutter, divided frame, "
                "collage, contact sheet, storyboard grid, film strip, "
                "two images on one canvas, inset image")

NEGATIVE = ("nsfw, lowres, bad anatomy, bad hands, text, watermark, "
            "gibberish letters, printed words, typography, logo, badge text, signage, "
            "signature, jpeg artifacts, worst quality, blurry, deformed, "
            + NO_PANEL_NEG + ", " + ANTI_OVER_RENDER_NEG)


# 【#353】赤脚负向：正向写"穿鞋"挡不住（P21 s14 三版实测），负向才管用。
_FEET_SIZES = ("全景", "远景")
_SHOE_WORD_RE = re.compile(
    r"赤脚|光脚|赤足|裸足|袜|barefoot|bare feet|bare foot|naked feet|shoes?|boots?|"
    r"sneakers?|sandals?|slippers?|footwear", re.I)


def _part_guard_size_ok(shot) -> bool:
    """【#353b】"手部特写取景守卫"（#291）只该在特写/近景里生效。

    全景/远景里动作提到"双手抓住大腿"是常态，把它判成"手部特写"就会往正向里塞
    "手占满画面、脸出画"，与景别锚直接对撞（P21 s14 实测：出成中景、人占 53%）。
    """
    _sz = str(getattr(shot, "shot_size", "") or "")
    return any(k in _sz for k in ("特写", "近景", "close"))


def _barefoot_neg(shot) -> str:
    """全景/远景里挡"光脚"。返回空串表示不需要（剧情就是赤脚、或景别看不到脚）。

    P21 s14（林默靠墙滑坐在地）：`_footwear_fix` 已把"the feet are covered by shoes"
    写进正向提示词，模型仍然连着三版画成光脚——正向提醒对脚这一小块区域的权重太低。
    负向词（barefoot / bare feet）是这类"缺件"缺陷唯一稳定的旋钮。
    """
    if shot is None:
        return ""
    try:
        size = str(getattr(shot, "shot_size", "") or "")
        if size not in _FEET_SIZES:
            return ""
        chars = str(getattr(shot, "characters_json", "") or "").strip("[] ")
        if not chars or chars in ("{}", "null"):
            return ""
        blob = " ".join(str(getattr(shot, k, "") or "") for k in
                        ("subject_action", "blocking", "state", "composition", "task"))
        if re.search(r"赤脚|光脚|赤足|裸足|袜|barefoot|bare feet", blob, re.I):
            return ""      # 剧情本来就要光脚（踩泥水、拖鞋掉了），不能挡
        return (", barefoot, bare feet, bare foot, naked feet, bare toes, "
                "toes without shoes, missing shoes")
    except Exception:
        return ""


# 【#194 真根因】全局负向里有一串"禁止写字"的词：text / gibberish letters /
# printed words / typography / logo / badge text / signage / signature。
# 模型被明令"不许出现文字"，可道具上又必须读出内容，它就只能"假装写字"——
# 这就是所有伪字的来源。实测：摘掉这些词 + 正向用中文引号给出原文，Qwen-Image 2.1
# 一次就把「死亡登记簿」五个字写对了（`t194_textprobe_00001_.png`：烫金、贴合封面透视）。
_TEXT_NEG_ITEMS = ("gibberish letters", "printed words", "badge text", "gibberish writing",
                   "typography", "signage", "watermark", "signature", "logo", "text")


def neg_allow_text(neg: str) -> str:
    """把负向里的"禁字"词摘掉（只在镜内确实有要读的文字时用）。"""
    out = ""
    for seg in str(neg or "").split(","):
        w = seg.strip().lower()
        if not w:
            continue
        if w in _TEXT_NEG_ITEMS:
            continue
        out += (", " if out else "") + seg.strip()
    return out


def _text_props(db, shot: Shot, limit: int = 2) -> list[tuple[str, str]]:
    """本镜里"纸上/面上必须有可读文字"的道具：[(名字, 原文)]。

    口径：`prompt_json.text_content` 非空且含中文（英文 slug 不算内容）。
    """
    try:
        from ..db import Prop
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
        names = [str(x).strip() for x in names if str(x).strip()]
        if not names:
            return []
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by_name = {p.name: p for p in rows}
        out = []
        for n in names[:limit]:
            obj = by_name.get(n)
            if obj is None:
                continue
            try:
                tc = str(json.loads(obj.prompt_json or "{}").get("text_content") or "").strip()
            except Exception:
                tc = ""
            if tc and _is_cjk_text(tc):
                out.append((n, tc))
        return out
    except Exception:
        return []


def _paper_texts(db, shot: Shot, limit: int = 2) -> list[tuple[str, str, str]]:
    """本镜带字纸道具的 (名字, 正面原文, 背面原文)。背面为空串表示该纸背面留白。"""
    try:
        from ..db import Prop
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
        names = [str(x).strip() for x in names if str(x).strip()]
        if not names:
            return []
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by = {p.name: p for p in rows}
        out = []
        for n in names[:limit]:
            obj = by.get(n)
            if obj is None:
                continue
            try:
                pj = json.loads(obj.prompt_json or "{}")
            except Exception:
                pj = {}
            f = str(pj.get("text_content") or "").replace("\\n", "\n").strip()
            b = str(pj.get("back_content") or "").replace("\\n", "\n").strip()
            if f and _is_cjk_text(f):
                out.append((n, f.split("\n")[0].strip(), b.split("\n")[0].strip() if b else ""))
        return out
    except Exception:
        return []


def _is_cjk_text(t: str) -> bool:
    n = sum(1 for ch in str(t or "") if "\u4e00" <= ch <= "\u9fff")
    return n >= 2


def _text_clause(items: list[tuple[str, str]]) -> str:
    """把"要写什么字"写进正向：交给模型自己渲染，不做程序贴。

    每个道具取原文首行、截到 12 字（长句塞进提示词会稀释构图），
    并明确"这些字必须正确、清晰、按表面透视排布"。
    """
    if not items:
        return ""
    parts = []
    for nm, tc in items:
        line = str(tc).replace("\\n", "\n").split("\n")[0].strip()
        line = line[:12]
        if not line:
            continue
        # 【#196 实测】原来写成 `the {道具名} bears …`，模型把道具名当成纸上的大标题，
        # s11 因此写出「乘客沾单」（错字），还自己补了一屏小字行、全是伪字。
        # 现在只说"纸面上这一行字"，并明确不许多加标题、不许补小字。
        parts.append(
            f'the paper bears legible Chinese characters "{line}" printed in a straight row '
            "on its surface, no title or header above that row")
    if not parts:
        return ""
    return (", " + "; ".join(parts) +
            ", the characters must be correct, sharp and follow the surface perspective, "
            "lettering like printed on the paper rather than pasted on, "
            "the rest of the page stays clean without extra rows of small text")


# 【#365 P25】风格锁里原本混在正向的否定从句，统一搬到这里走 negative_text：
# positive 里写 "not X" 会被底模当成名词画出来（P22 卡带、P24 砖石柱同病）。
PRESET_EXTRA_NEG = {
    "xianxia": "anime cel shading, flat colors, flat vector fill, cel-shaded outline",
}


def negative_for(preset_key: str, genre: str = "", no_hands: bool = False,
                 beauty: str = "") -> str:
    """按风格族取负向（2026-11-26）：3D/动漫族不能带 "cgi plastic look / 3d render look"，
    否则 3D 国风被硬拽成写实电影风。

    #302 起补三组**具体**负向（用户点名的「畸形手 / 塑料感 / 水印」）：
    - 手与解剖：extra fingers / fused fingers / six fingers / oversized hands……
      （只写 bad hands 太笼统，Qwen 在竖幅近距离手部镜几乎每张多一根）
    - 皮肤材质：plastic skin / waxy skin / doll skin / airbrushed（"塑料感"）
    - 衣物与道具重复：double-layer clothing / duplicated objects / floating props
      （P14 s9 双层衣服、s22/s23 道具奇怪都是这两类）

    `beauty`（#307）：glow/fresh 档摘掉 `beauty filter / dead glassy eyes` 这类
    "禁止好看"的负向词（塑料感仍由 plastic/waxy/doll-like skin 守住）。
    """
    extra = ("extra fingers, fused fingers, six fingers, missing fingers, malformed hands, "
             "oversized hands, giant hand, macro hand, hand filling the frame, "
             "disproportionate hands, deformed wrists, extra limbs, "
             # 【#347】P21 s15 现场：一只巨拳指节 6 个、没有身体也没有被按的玻璃。
             # 上面那串 hand 词是"手本身畸形"，缺的是"多出一只手/一条手臂闯进画面"
             # 与"指节数量"两族，补上。
             "duplicate hand, second hand, extra arm, another arm entering the frame, "
             "six knuckles, extra knuckle, hand without forearm, "
             "plastic skin, waxy skin, doll-like skin, airbrushed skin, "
             "double-layer clothing, duplicated objects, floating props, "
             "two of the same object, stray hands, disembodied hand, "
             "floating hand in foreground, hand larger than head, hand detached from body, "
             "two hands at different scales")
    if no_hands:
        # #305 实测：正向里明明一个 hand 词都没有（S5 拆分镜），图里右下角照样补了一只大前景手。
        # 病灶在负向——上面这串有 15 个 hand/finger 词，等于把"手"这个概念反复喂回注意力。
        # 这类镜（prop_out 拆分镜、无人物空镜）改给一份**不含任何 hand/finger 词**的负向。
        # 【#347 回归】`anti_over_render_neg` 尾巴里带着 `bad hands`，直接把这条规则破了：
        # 实测 no_hands 输出里仍有 `bad hands`（见 _t347_prompt_unit）。这里再滤一道，
        # 凡是含 hand / finger / wrist 的负向项一律摘掉——否则"不写手的正向 + 写手的负向"
        # 依然会把注意力拉到手的位置上，右下角照样补一只大前景手。
        _anti = anti_over_render_neg(preset_key, beauty)
        _anti = ", ".join(x.strip() for x in _anti.split(",")
                          if not re.search(r"hand|finger|wrist|palm|knuckle", x, re.I))
        out = ("nsfw, lowres, bad anatomy, text, watermark, signature, "
               "jpeg artifacts, worst quality, blurry, deformed, "
               "cropped figure, extra limbs, "
               + NO_PANEL_NEG + (", " + _anti if _anti else ""))
        _ft, _fn = _fam_anchor(preset_key)
        if _ft:
            out = out + (", " + _fn if _fn else "")
        return _beauty_neg(beauty, out) if beauty else out
    out = ("nsfw, lowres, bad anatomy, bad hands, " + extra + ", text, watermark, "
           "signature, jpeg artifacts, worst quality, blurry, deformed, "
           + NO_PANEL_NEG + ", " + anti_over_render_neg(preset_key, beauty))
    _pn = PRESET_EXTRA_NEG.get(str(preset_key or ""), "")
    if _pn:
        out = out + ", " + _pn
    _ft, _fn = _fam_anchor(preset_key)
    if _ft:
        out = out + (", " + _fn if _fn else "")
    return _beauty_neg(beauty, out) if beauty else out


def _beauty_neg(beauty: str, text: str) -> str:
    """【#307】把 neg 串里与颜值档冲突的词摘掉（glow 摘 6 条 / fresh 摘 2 条）。"""
    try:
        from ..beauty import neg_clean
        return neg_clean(beauty, text)
    except Exception:
        return text


def _beauty_of(project) -> str:
    """【#307】项目 → 颜值档（glow/fresh/raw）。解析失败按空处理=旧行为。"""
    try:
        from ..beauty import level_of_project
        return level_of_project(project) if project is not None else ""
    except Exception:
        return ""


# 【#203】手部主语的镜头：action 开头就是"手/指/拳/腕"，这类镜的"特写"指手不指脸。
_HAND_LEAD_RE = re.compile(
    r"^(?:[^，,。]{0,6})?(?:手|指节|指尖|掌心|手掌|手腕|拳头|拳|knuckle|hand|fist|palm|wrist|finger)",
    re.I)


# 基础设施类错误（ComfyUI 进程不在 / 正在重启）：回落文生图同样是向同一个 8188 提交，
# 必然再失败一次、白等一轮 timeout，所以这类错误直接上抛让任务落 interrupted。
_INFRA_ERR_HINTS = ("连不上 ComfyUI", "ComfyUI 未就绪", "ComfyUI 无响应",
                    "提交 ComfyUI 超时", "All connection attempts failed",
                    "ConnectError", "ConnectTimeout", "ReadTimeout")


def _is_infra_error(e: Exception) -> bool:
    s = str(e)
    return any(h in s for h in _INFRA_ERR_HINTS)


def _res(project: Project | None) -> tuple[int, int]:
    """视频/宫格分辨率：跟随项目全局画幅（低清快速档，像素成本直接决定 i2v 时长）。"""
    from ..aspect import shot_dims
    aspect = getattr(project, "aspect_ratio", None) if project else None
    return shot_dims(aspect)


def _frame_res(project: Project | None) -> tuple[int, int]:
    """首尾帧的生成与落盘分辨率（约 1MP，与场景/道具资产同级）。

    【#288 2026-12-16】以前首帧用 `_res`（9:16 = 480x832，0.4MP）。Qwen 本来就是在
    长边 1344（768x1344）出图，保存时又被 `resize((w,h))` 压回 480x832 —— 白丢 40%
    细节。更糟的是这张低清帧会成为下一镜的锚图（接力/换锚/场景 init），一放大就糊，
    于是"风格锁、人物锁每隔几镜漂一次"。改成 1MP 桶后出图成本不变（尺寸本来就是
    它），只是不再降采样；视频仍走 `_res`，不受影响。
    """
    from ..aspect import frame_dims
    aspect = getattr(project, "aspect_ratio", None) if project else None
    return frame_dims(aspect)


def _h3_length(duration: int) -> int:
    """MiniMax H3 帧数网格 17k+5（24fps，124≈5s，训练范围约 124-362 帧 ≈ 5-15s）。"""
    n = max(5, int(round(duration * 24)))
    return min(362, n + (5 - n % 17) % 17)


# ---------------------------------------------------------------- 长镜分段（#429s）
# 15s / 362 帧这条需求在 8G 卡上一直走不通：方言层 `MAX_SECONDS["minimax_h3"]=10`
# 会把 15s 悄悄截成 10s（241 帧），而硬提上限直接 362 帧单条提交实测 OOM / 20 分钟不出片。
# 换个做法：**同一镜拆成 N 段 ≤5s 分别生成，段间用末帧接力，最后 ffmpeg 无损拼接**——
# 链路全部复用既有 `generate_shot_video`（首段）与 `extend_shot_video`（后续段），
# 不新写采样逻辑，所以显存、档位回落、sidecar 记账都和单段一致。
def plan_segments(want: int, cap: int, seg: int) -> dict:
    """把"想拍 want 秒"拆成每段 ≤ min(seg, cap) 的段列表（纯函数，便于自检）。

    · want ≤ cap：不用拆（need=False），照单段走，行为与以前完全一致；
    · 否则按 seg 切，最后一段放余数（13s/5s → [5,5,3]，不会出现 0.5s 的碎片段）。
    """
    want = max(1, int(want))
    cap = max(1, int(cap))
    seg = max(1, min(int(seg or cap), cap))
    if want <= cap:
        return {"need": False, "total": want, "cap": cap, "seg": seg, "n": 1,
                "seconds": [want]}
    seconds = []
    left = want
    while left > 0:
        s = min(seg, left)
        seconds.append(s)
        left -= s
    # 尾巴太短（<2s）就把上一段切一点给它，避免最后一段只是两帧的抖动
    if len(seconds) > 1 and seconds[-1] < 2 and seconds[-2] > 2:
        _borrow = 2 - seconds[-1]
        seconds[-2] -= _borrow
        seconds[-1] += _borrow
    return {"need": True, "total": want, "cap": cap, "seg": seg,
            "n": len(seconds), "seconds": seconds}


def _segment_plan(shot, params: dict, family: str):
    """要不要分段：开关在 settings `models.h3_long_segment`（默认 on）+ 单段秒数。

    只有"想要的时长超过模型单段上限"才会触发；正常 4–5s 的镜头一条路都不变。
    """
    if params.get("_seg_part"):
        return None
    if not app_settings.as_bool("models", "h3_long_segment", True):
        return None
    want = int(params.get("duration") or getattr(shot, "duration", 0) or 5)
    cap = clamp_duration(999, family)        # 方言层的单段上限
    seg = int(app_settings.get("models", "h3_seg_seconds", 5) or 5)
    plan = plan_segments(want, cap, seg)
    return plan if plan["need"] else None


_MOVE_EN = {
    "推": "slow push-in", "拉": "slow pull-back", "摇": "pan", "移": "lateral truck",
    "跟": "follow", "升": "crane up", "降": "crane down", "环绕": "arc around the subject",
    "升降": "crane", "甩": "whip pan",
}


def segment_continuity_clause(shot) -> str:
    """【#429t】段间连续性锚：告诉模型"这是同一条长镜的一截"，别自己重新构图。

    为什么需要它：#429s 冒烟里 s14（中景、推、`camera_motivation` 写着"从中景推到近景"）
    段1/段2 正常推进到脸部特写，**段3 却拉回到"全身抱桶"的原始动作镜**——模型只拿到
    "同一句提示词 + 上一段末帧"，读到"中景/推"就自己把画面重新构图了一次。
    景别锁不是靠加更多形容词，而是明确三件事：一条长镜、不许切、**不许往后退**。
    """
    move = (getattr(shot, "camera_move", "") or "").strip()
    move_en = _MOVE_EN.get(move, "")
    bits = ["single continuous take, no cut, no scene change, same camera and same lens"]
    if move_en:
        bits.append(f"continue the {move_en} with the same slow speed as the opening of this shot")
    # 地点/服装也要锁：#429s 基线联系表里段3 不只把景别拉回全身，连**背景地点**
    # （宗门土路 → 山景宫门）和**服装**（灰褐粗布 → 浅黄袍）都换了——"no scene change"
    # 一句话压不住，得把"跟本段第一帧同一处景、同一身衣"说明白。
    bits.append("stay in the same location, same background and same costume as the first frame of this segment")
    if move == "拉":
        # 拉镜本来就要往后退，禁"后退"会跟本体要求打架；这里守的是"别反着推回来"
        bits.append("keep pulling back in the same direction, never push back in")
        bits.append("the subject stays the same size or slightly smaller than at the start of this segment")
    else:
        bits.append("do not pull back, do not zoom out, do not reframe")
        bits.append("the subject stays the same size or slightly larger than at the start of this segment")
    return ", ".join(bits)


def _previz_control_on(shot: Shot) -> bool:
    """【#310】这一镜要不要走 previz 深度硬控制。

    开关在 `settings.yaml → models.previz_control`（`auto` 默认 / `off` 全局关），
    单镜可以在 `fx_off` 里写 `no_previz` 摘掉——链路已经跑通、也能一眼看出开关，
    暂时不为了一个布尔值加一次表结构迁移。
    """
    mode = (app_settings.get("models", "previz_control", "auto") or "auto").strip().lower()
    if mode in ("off", "0", "false", "no"):
        return False
    off = {x.strip().lower() for x in (getattr(shot, "fx_off", "") or "").split(",") if x.strip()}
    if "no_previz" in off or "previz" in off:
        return False
    return bool(getattr(shot, "first_frame_path", ""))


def _previz_patch_name() -> str:
    """Fun-ControlNet 权重档：v1（911MB→2.14GB / 5 注入层）默认，v2（4.22GB / 10 层）可切。"""
    name = (app_settings.get("models", "previz_control_patch", "") or "").strip()
    return name or "minimax_h3_fun_controlnet_union_pruned_int8_convrot.safetensors"


def _ltx_length(duration: int) -> int:
    """LTX-2.3 帧数网格 8k+1 @25fps（97≈4s，121≈4.8s 是蒸馏档的实用上限）。

    8G 显存跑 121 帧已经是"整夜能跑完一条"的量级，再长只会把换页次数翻倍。
    """
    n = min(121, max(9, int(round(duration * 25))))
    return max(9, n - ((n - 1) % 8))


def _ltx_dims(project: Project | None) -> tuple[int, int]:
    """LTX 画幅：长边按 `models.ltx_long_side`（默认 512）缩放，双向对齐 32。

    22B 蒸馏档 + Gemma 3 12B 编码器在 8G 上只能靠分页，画幅是第一调节旋钮；
    512 长边约 0.2MP，先把"能不能跑通"坐实，画质档留给 16G 以上机器改配置。
    """
    w, h = _res(project)
    try:
        from .. import settings as _S
        long_side = float(_S.get("models", "ltx_long_side", 512) or 512)
    except Exception:
        long_side = 512.0
    long_side = max(320.0, long_side)
    scale = long_side / max(1, max(w, h))
    # 短边下限只到 256：给 320 会把 9:16 的 288 顶成 320，画幅从 0.5625 变 0.625，
    # 首帧被拉伸；按 32 对齐后 288 本身是合法值。
    return (max(256, round(w * scale / 32) * 32), max(256, round(h * scale / 32) * 32))


def _h3_dims(project: Project | None) -> tuple[int, int]:
    """H3 画幅：按项目画幅把长边放到 `models.h3_long_side`（默认 960），双向对齐 32。

    H3 训练分辨率约 1MP（1344x768），但 8G 显存跑 1344 时 32B 文本编码器 + int8 主模型
    持续换页：项目 7 冒烟测试一条 3 秒 768x1344 视频跑了 70 分钟仍停在采样 2/4（并且
    ws 中途掉线导致看门狗失效）。默认降到 960（约 0.5MP，`h3_long_side` 可配），
    16G 以上显存建议调回 1344 换取画质。首帧会被拉伸到画布尺寸，比例保持一致。
    """
    w, h = _res(project)
    try:
        from .. import settings as _S
        long_side = float(_S.get("models", "h3_long_side", 960) or 960)
    except Exception:
        long_side = 960.0
    long_side = max(320.0, long_side)
    scale = long_side / max(1, max(w, h))
    return (max(320, round(w * scale / 32) * 32), max(320, round(h * scale / 32) * 32))


def _is_single_portrait(path: str, meta: dict | None = None) -> bool:
    """参考图必须是单人特写（face_ref / 单人立绘），不能是整张多视角版式。

    判定顺序（2026-11-22 治理：此前竖版硬判把 672x652 近正方形三视图裁脸图整批误拒，
    实际喂给 IPAdapter 的只剩 253px 拼版小图，身份信号弱 → 脸锁不住）：
    1. meta 明确标记单脸特写（source=sheet_crop / compose 拼版裁脸）→ 直接可用；
    2. 文件名含版式词且无特写 meta → 拒（整张版式当 IPA 参考会把版式一起学进去）；
    3. 宽高比兜底：只拒宽横版拼版（w > h*1.25）；竖版/近正方形单人图均可用。
    """
    p = Path(path)
    if not p.exists():
        return False
    m = meta or {}
    if m.get("source") == "sheet_crop" or m.get("compose"):
        return True
    if any(k in p.name.lower() for k in ("sheet", "view", "board", "refine", "grid")):
        return False
    try:
        from PIL import Image
        with Image.open(p) as im:
            w, h = im.size
        return w <= h * 1.25
    except Exception:
        return False


def _face_candidates(db, cid: int) -> list[str]:
    """一个角色的可用单人参考图，按「特写优先→分辨率大优先→版本新优先」排序。

    分辨率即身份信号强度：672px 裁脸图远胜 253px 拼版小图（放大后糊成色块）。
    #187：按角色所属项目收口（`character_id` 全局唯一，但 id 复用后会撞到别人家的图）。
    """
    q = select(AssetImage).where(AssetImage.character_id == cid)
    ch = db.get(Character, cid)
    if ch is not None:
        q = q.where(AssetImage.project_id == ch.project_id)
    rows = db.scalars(q.order_by(AssetImage.id.desc())).all()
    out: list[tuple[str, tuple]] = []
    for r in rows:
        if r.kind not in ("face_ref", "base_look"):
            continue
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        if not _is_single_portrait(r.file_path, meta):
            continue
        try:
            from PIL import Image
            with Image.open(r.file_path) as im:
                area = im.size[0] * im.size[1]
        except Exception:
            area = 0
        score = (0 if r.kind == "face_ref" else 1, -area, -r.id)
        out.append((r.file_path, score))
    out.sort(key=lambda x: x[1])
    return [p for p, _ in out]


def _ref_overrides(shot: Shot) -> dict:
    """镜头级参考覆盖：{"角色名": path, "__scene__": path}，路径不存在自动忽略回落自动选。"""
    try:
        d = json.loads(getattr(shot, "ref_overrides_json", "") or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _char_ref_paths(db, shot: Shot, limit: int = 2) -> list[str]:
    """按镜头 characters_json 顺序收集每人的单人特写参考图。

    优先级（2026-11-22 治理）：镜头卡手动指定 ref_overrides_json
    > 角色级默认脸锁 Character.face_lock_path（溯源窗口「设为默认参考」钉死版本）
    > 自动择优（_face_candidates：特写优先→分辨率大优先→版本新优先）。
    """
    from ..db import Character
    names = json.loads(shot.characters_json or "[]") if isinstance(shot.characters_json, str) else (shot.characters_json or [])
    if not isinstance(names, list) or not names:
        return []
    overrides = _ref_overrides(shot)
    chars = db.scalars(select(Character).where(Character.project_id == shot.project_id)).all()
    by_name = {c.name: c for c in chars}
    out: list[str] = []
    for n in names:
        # 【#381】随身配饰锚点（"角色名#acc"）：同一角色多喂一张图，位置在该角色脸锁之后、
        # 下一个角色之前。不占 ref_overrides_json[角色名] 那个槽位——那个槽位是"换装"用的，
        # 两者可以同时生效（换装 + 挂配饰）。
        acc = overrides.get(f"{n}#acc")
        if acc and Path(acc).exists():
            out.append(acc)
            if len(out) >= limit + 1:
                break
        ov = overrides.get(n)
        if ov and Path(ov).exists():
            out.append(ov)
            if len(out) >= limit:
                break
            continue
        c = by_name.get(n)
        if not c:
            continue
        lock = getattr(c, "face_lock_path", "") or ""
        if lock and Path(lock).exists():
            out.append(lock)
            if len(out) >= limit:
                break
            continue
        cands = _face_candidates(db, c.id)
        if cands:
            out.append(cands[0])
        if len(out) >= limit:
            break
    return out


def _char_ref_path(db, shot: Shot) -> str | None:
    """单人参考（宫格用）：取第一个角色的。"""
    refs = _char_ref_paths(db, shot, limit=1)
    return refs[0] if refs else None


# 2026-12-05 移除 `_dual_ref_composite`：
# 它把两张单人脸左右拼成一张"双人格参考"喂给槽0，但 IPA_WF_DUAL 本身已是链式双 IPA，
# 拼版图的版式会被 IPAdapter 一起学走（s10 出成两张脸并排的肖像拼版）。
# 现在双人镜直接走双路，各喂一张单人脸，此函数不再需要。


# ============================================================
# 2026-12-06 ControlNet 构图通道
# 解决的问题：SDXL + IPAdapter 只锁"这张脸是谁"，锁不住"站哪、占画多大、什么景别"。
# 证据（#139 期间 12 次 A/B）：PLUS 预设锁得住脸但把版式一起搬（贴脸特写），
# FACEID PLUS V2 版式对了但脸不对。构图必须由 ControlNet 单独给。
# ============================================================


def _fnum(params: dict, key: str, default: float) -> float:
    """读浮点参数，显式 0 要生效。

    2026-12-06 修正：原写法 `float(params.get(k) or DEFAULT)` 把 0 当假值吞掉 ——
    用户传 `cn_depth=0`（想彻底关掉 depth）会被换回 0.68，等于关不掉。
    """
    v = params.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


_ALIAS_CACHE: dict[int, dict[str, list[str]]] = {}


def _project_aliases(db, project_id: int) -> dict[str, list[str]]:
    """项目级「中文角色名 → 英文指代」别名表（进程内缓存）。

    拆解出的 `blocking` 写英文/拼音（`chen mo center right`），角色表只有中文名，
    两边对不上，站位解析就一直把人和方位分错。这里从**单角色镜**的英文文本里
    反推每个角色的英文指代（详见 `blocking_layout.learn_aliases`）。
    """
    if not project_id:
        return {}
    if project_id in _ALIAS_CACHE:
        return _ALIAS_CACHE[project_id]
    try:
        from .blocking_layout import learn_aliases
        rows = db.query(Shot).filter(Shot.project_id == project_id).all()
        recs = []
        for s in rows:
            try:
                cs = json.loads(s.characters_json or "[]")
            except Exception:
                cs = []
            if not isinstance(cs, list) or len(cs) != 1:
                continue
            txt = " ".join(str(x) for x in (s.image_prompt, s.blocking,
                                            s.subject_action, s.key_frame_prompt)
                           if x)
            recs.append((cs, txt))
        al = learn_aliases(recs)
    except Exception as e:
        print(f"[alias] 别名学习失败 p{project_id}: {e}", flush=True)
        al = {}
    _ALIAS_CACHE[project_id] = al
    return al


def _char_looks(db, project_id: int, names: list[str]) -> dict[str, str]:
    """多人镜每个角色的"一眼认得出"外观短句（衣服 + 身份），返回 {角色名: 短语}。

    **为什么必须有**：多人镜的提示词长期只写动作（`passengers scramble for balance`），
    画面里"有两个人"全靠 IPAdapter 去猜。加上站位之后更糟 —— 模型看到两个人形、
    提示词里又没写人，就把它们画成两团色块或座椅状物件（s3 连续多版）。
    一句 `chen mo in dark grey uniform shirt` 就能把"这是谁、穿什么"钉住。

    【2026-12-07】不再返回括号串 `chen mo (male, 30s, bus driver, ...)` ——
    括号堆积实测会让底模当成注释忽略，改成自然短语后直接嵌进句子里。
    """
    picked = [str(n).strip() for n in (names or []) if str(n).strip()]
    if not picked:
        return {}
    out: dict[str, str] = {}
    try:
        rows = db.query(Character).filter(
            Character.project_id == project_id,
            Character.name.in_(picked)).all()
    except Exception as e:
        print(f"[brief] 角色外观查询失败: {e}", flush=True)
        return {}
    for r in rows:
        try:
            pj = json.loads(r.prompt_json or "{}")
        except Exception:
            pj = {}
        cloth = str(pj.get("clothing") or "").strip()
        ident = str(pj.get("identity") or "").strip()
        # 【#295 真 bug】原来把 clothing 与 identity 用 ", " 拼起来再取**前 6 个词**：
        # 周城的 clothing 是 "dark grey oversized hoodie + worn black jeans + rubber rain boots"，
        # 取前 6 词正好断在 "worn" —— 提示词里于是出现
        # "id badge in dark grey oversized hoodie + worn stands frame left"，
        # 模型读到的是一件"被穿着的破布"，服装锚词整段失效（s14~s17 换脸换衣的直接原因之一）。
        # 现在：服装按 "+" 切成整件，取前两件完整单品；性别单独放最前面。
        _pieces = [x.strip() for x in re.split(r"[+,，、]", cloth) if x.strip()]
        _fit = ", ".join(_pieces[:2])
        _sex = "man" if re.search(r"\bmale\b", ident) else (
            "woman" if re.search(r"\bfemale\b", ident) else "")
        bits = [x for x in (_sex, _fit) if x]
        if not bits:
            continue
        out[r.name] = ", ".join(bits)
    return out


async def _ipa_gen(comfy, model, prompt: str, negative: str, ref_path: str,
                   w: int, h: int, seed: int, steps: int, cfg: float,
                   weight: float, save_root: Path, prefix: str, timeout: float = 900,
                   multi: bool = False, real: bool = False, ref_path2: str | None = None,
                   weight2: float | None = None, people: bool = False,
                   cn: dict | None = None, wide_multi: bool = False):
    """SDXL IPAdapter 文生图：参考图只锁身份（脸/发型/服装基调），构图由提示词决定。

    实测坑（都踩过）：
    - 别手接 IPAdapterAdvanced（本机版本出抽象色块），走 easy ipadapterApply + PLUS 预设；
    - 画布别用 1216x832 宽幅，IPA 会把一个角色复制成三个人；短片统一 480x832 竖版。

    2026-12-06 新增 cn：构图通道（depth + openpose 双 ControlNet，挂在 conditioning 上，
    不碰 IPA 的 model 链）。mode=off 或没有 hint 时不启用。
    【2026-12-09】产出 cn 的规划器 `_cn_plan` 已随首帧 SDXL 通道删除，现在**没有任何调用方
    会传 cn**（九宫格调用时恒为 None）。这条分支保留成通用能力，别再指望它自动有 hint。
    """
    from .prompt_clean import dedupe_prompt

    use_cn = bool(cn and cn.get("hint") and cn.get("mode") not in (None, "off"))
    depth_on = use_cn and cn["mode"] in ("both", "depth")
    pose_on = use_cn and cn["mode"] in ("both", "pose") and not cn.get("pose_skip")
    # 双路都关掉（例如 pose 预检判定没有骨架、mode=pose）→ 退回无 ControlNet 的模板
    use_cn = depth_on or pose_on
    # 双人镜走链式双 IPA（两张单人参考各挂一个 easy ipadapterApply），
    # 不用双人格拼接图——实测拼接图会被 IPA 学成"角色设定板拼版"。
    if multi:
        wf = comfy.load_template(IPA_WF_DUAL_CN if use_cn else IPA_WF_DUAL)
        ref_name = await comfy.upload_image(ref_path)
        ref2_name = await comfy.upload_image(ref_path2)
        # 2026-12-06：开了 depth ControlNet 之后，底模会在"结构强约束"下退回平面图解画法
        # （实测 s10 同一 seed 段从 RealVisXL 写实出成 cel shading 动漫脸，白袍变纯色块）。
        # 这是条件分布被改后的典型副作用，负面里显式压掉 2D 画法即可拉回。
        if use_cn and real == "photo":
            negative = (negative or "") + (", anime, cartoon, cel shading, illustration, "
                                           "lineart, line art, flat color, comic book style, "
                                           "2d drawing, painted sketch")
        # 2026-11-26 现场：角色 + 场景锚 的双通道（people=False）会让双通道都把"人"学进来，
        # 竖版 480x832 上直接复制成两张脸（s1 头顶多一个同样的头）。双人镜（people=True）才允许两张脸。
        if not people:
            negative = (negative or "") + ", multiple people, duplicate character, cloned face, twin"
        ipa_ov = {}
        if people:
            # 2026-12-05：双人/多人镜"两路各司其职"。
            # 槽0 = PLUS（版式迁移强）降到 0.35 且 55% 步数后停手，只负责带长相；
            # 槽1 = FACEID PLUS V2（只搬身份向量、不搬构图）负责第二个人的脸。
            # 之前两路都是 PLUS high strength，等于把"一张脸占满画面"的版式搬两遍——
            # 提示词写 "medium shot / three people in frame" 也稳定出贴脸特写。
            # 2026-12-06 二次收紧：角色定妆图是**米色背景板**，PLUS 会把这层底色一起搬进来，
            # 双人全景镜（s3）背景稳定出成纯米色、提示词里的 "bus interior with seats..."
            # 完全压不住（+ depth 空景也会把人压没）。权重再降一档、40% 步数就交棒给提示词，
            # 并在负面里显式压掉"纯色背景板"。
            negative = (negative or "") + (", plain background, blank background, beige background, "
                                           "studio backdrop, flat color background, "
                                           # 多人镜的构图偏执：模型遇到两张脸参考就往"大头"解
                                           "close-up, portrait, headshot, face fills the frame, "
                                           "cropped head, bust shot")
            if wide_multi:
                # 【2026-12-07 全景多人专用】远景里人物只有画面高度 1/4，两张脸加起来
                # 不到 40px —— 第二路 FACEID 在这里没有任何收益，只会把"脸"放大成大特写。
                # 槽1 改吃**场景锚图**（环境有来源），槽0 只留一个主角的脸，
                # 结构由站位 depth 图给，人物细节交给提示词里的人数/外观短语。
                ipa_ov = {
                    "easy ipadapterApply@0.preset": IPA_PRESET_LAYOUT,
                    "easy ipadapterApply@0.weight": round(weight * 0.55, 3),
                    "easy ipadapterApply@0.end_at": 0.35,
                    "easy ipadapterApply@1.preset": IPA_PRESET_LAYOUT,
                    "easy ipadapterApply@1.weight": 0.32,
                    "easy ipadapterApply@1.end_at": 0.45,
                }
            else:
                ipa_ov = {
                    "easy ipadapterApply@0.preset": IPA_PRESET_LAYOUT,
                    "easy ipadapterApply@0.weight": round(weight * 0.7, 3),
                    "easy ipadapterApply@0.end_at": 0.45,
                    # 【2026-12-07】槽1 原来 0.9 / end 0.65 —— 等于把第二张脸一路糊到 65% 步数，
                    # 实测多人全景镜稳定被拉成"贴脸特写 + 几个发光物件"（`p6_s3_first_00009/00010`）。
                    # 多人镜的脸只该"够认出是谁"，不该决定图画多大：降到 0.6、50% 交棒。
                    "easy ipadapterApply@1.preset": IPA_PRESET_MULTI,
                    "easy ipadapterApply@1.weight": 0.6,
                    "easy ipadapterApply@1.end_at": 0.5,
                }
        else:
            # 角色 + 场景锚的组合：槽1 吃的是场景图，不能走 FACEID（没有脸）
            # 2026-12-06：场景路补 end_at。两路都一路作用到采样结束，等于拿"室内大光比
            # 的场景图"反复重绘人脸 —— 实测接上场景参考后 s1 人物眼睛从深棕变成亮蓝、
            # 脸型也漂了（同一张角色板）。场景只该负责前段把环境色调/元素铺进去，
            # 后段交回提示词与角色路，所以 50% 步数后停手。
            ipa_ov = {
                "easy ipadapterApply@0.weight": weight,
                "easy ipadapterApply@1.weight": weight2 if weight2 is not None else weight,
                "easy ipadapterApply@1.end_at": 0.5,
            }
        # 2026-12-06：负面串是一路拼出来的（基础负面 + 动漫抑制 + 多人抑制 + 方言层），
        # 现场取回实际提交的 node3 发现 `text, watermark` / `anime` 各出现两次——
        # 负面同样吃 77 token 预算，重复段不加强权重只摊薄注意力，落库前统一去重。
        if negative:
            negative = dedupe_prompt(negative)
        overrides = {
            "positive_text": prompt,
            "negative_text": negative,
            "LoadImage@0.image": ref_name,
            "LoadImage@1.image": ref2_name,
            "EmptyLatentImage.width": w,
            "EmptyLatentImage.height": h,
            "KSampler.seed": seed,
            "KSampler.steps": steps,
            "KSampler.cfg": cfg,
            **ipa_ov,
        }
        if use_cn:
            # 双模板的 LoadImage 顺序：@0=角色1 @1=角色2 @2=构图 hint
            overrides["LoadImage@2.image"] = await comfy.upload_image(cn["hint"])
            # ControlNetApplyAdvanced 顺序：@0=depth @1=openpose。
            overrides["ControlNetApplyAdvanced@0.strength"] = (
                cn["depth_strength"] if depth_on else 0.0)
            overrides["ControlNetApplyAdvanced@1.strength"] = (
                cn["pose_strength"] if pose_on else 0.0)
            overrides["ControlNetApplyAdvanced@0.end_percent"] = cn.get("depth_end", CN_DEPTH_END)
            overrides["ControlNetApplyAdvanced@1.end_percent"] = cn.get("pose_end", CN_POSE_END)
            # 2026-12-06 修正：只把 strength 压到 0 是不够的——节点仍在图里，
            # ComfyUI 照样执行它、照样把那份 2.5GB ControlNet 权重塞进显存。
            # 改成直接改连线：没开的那一层不被 KSampler 依赖 → 整条支路被跳过。
            # 模板默认 KSampler 就接 @0(depth)，所以只有"要 openpose"时才动连线。
            if pose_on:
                overrides["KSampler.positive"] = ["45", 0]
                overrides["KSampler.negative"] = ["45", 1]
                if not depth_on:   # 只开 openpose：让它直接吃提示词，别经 depth 层
                    overrides["ControlNetApplyAdvanced@1.positive"] = ["2", 0]
                    overrides["ControlNetApplyAdvanced@1.negative"] = ["3", 0]
        if model.get("family") == "sdxl":
            overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
        wf = comfy.apply_overrides(wf, overrides)
        return await comfy.run(wf, filename_prefix=prefix, save_root=save_root, timeout=timeout)

    # 单人镜：单 IPA（+ 可选 ControlNet）
    wf = comfy.load_template(IPA_WF_CN if use_cn else IPA_WF)
    ref_name = await comfy.upload_image(ref_path)
    # IPA 权重偏高时底模容易在同一张里复制出第二个同样的人，负面里显式压掉；
    # 双人镜（multi）需要两个人，不能压 multiple people。
    if not multi and not wide_multi:
        negative = (negative or "") + ", multiple people, duplicate character, cloned face, twin"
    negative = (negative or "") + ", character sheet, multiple views, sketch, rough lines"
    # 【2026-11-29】参考图里本来就带版式（角色定妆图是从羊皮纸设计板上裁下来的，
    # 四周残留手写标注）→ 负面里显式压掉版式与文字，避免首帧四角长出乱码标注。
    negative += (", parchment, aged paper, paper texture, handwritten annotation labels, "
                 "handwritten notes, pointing arrows, color swatches, palette row, "
                 "layout board, border frame, text, gibberish lettering, watermark")
    # 写实底模脸型变异治理（用户实测：RealVisXL 上脸型漂移）：负面里锁脸型一致性
    # 2026-11-26 修复：3D 国风族不能吃 "plastic skin / waxy skin / over-smoothed skin" 这套写实负面
    # —— 3D 渲染要的就是光滑渲染皮肤，压它等于把角色板风格打回写实（首镜出"中年学者"的原因之一）。
    if model.get("family") == "sdxl" and real:
        face_neg = (", different face, inconsistent face, changing facial features, "
                    "distorted face, asymmetrical face, cross-eyed")
        if real == "photo":
            face_neg += (", doll face, plastic skin, airbrushed skin, over-smoothed skin, "
                         "beauty filter, uncanny valley, waxy skin")
        else:  # "3d"：只锁脸型一致 + 反向压写实，不压光滑质感
            face_neg += ", flat 2D shading, photographic realism, live-action photo"
        if use_cn and real == "photo":
            # 同 multi 分支：depth ControlNet 会把底模推向平面图解画法
            face_neg += (", anime, cartoon, cel shading, illustration, lineart, line art, "
                         "flat color, comic book style, 2d drawing, painted sketch")
        negative += face_neg
    # 同 multi 分支：负面重复段去重（实测 node3 里 `text, watermark` / `anime` 各两遍）
    if negative:
        negative = dedupe_prompt(negative)
    overrides = {
        "positive_text": prompt,
        "negative_text": negative,
        "LoadImage.image": ref_name,
        "easy ipadapterApply.weight": weight,
        "EmptyLatentImage.width": w,
        "EmptyLatentImage.height": h,
        "KSampler.seed": seed,
        "KSampler.steps": steps,
        "KSampler.cfg": cfg,
    }
    if use_cn:
        # 单模板的 LoadImage 顺序：@0=角色脸 @1=构图 hint
        overrides["LoadImage@1.image"] = await comfy.upload_image(cn["hint"])
        overrides["ControlNetApplyAdvanced@0.strength"] = (
            cn["depth_strength"] if depth_on else 0.0)
        overrides["ControlNetApplyAdvanced@1.strength"] = (
            cn["pose_strength"] if pose_on else 0.0)
        overrides["ControlNetApplyAdvanced@0.end_percent"] = cn.get("depth_end", CN_DEPTH_END)
        overrides["ControlNetApplyAdvanced@1.end_percent"] = cn.get("pose_end", CN_POSE_END)
        # 同 multi 分支：未启用的那一层直接断连线，别白加载 2.5GB 权重
        if pose_on:
            overrides["KSampler.positive"] = ["45", 0]
            overrides["KSampler.negative"] = ["45", 1]
            if not depth_on:
                overrides["ControlNetApplyAdvanced@1.positive"] = ["2", 0]
                overrides["ControlNetApplyAdvanced@1.negative"] = ["3", 0]
    if model.get("family") == "sdxl":
        overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
    wf = comfy.apply_overrides(wf, overrides)
    return await comfy.run(wf, filename_prefix=prefix, save_root=save_root, timeout=timeout)


def _motion_static_tokens(shot: Shot) -> str:
    """运动动作控制 → 首帧/尾帧静态姿态 token（运行时兜底，与 script_service 组装同源）。

    独立生成（不经 rebuild-prompts）时提示词可能落后于 motion_json 编辑，
    生成前补上：身体姿态+手部动作+表情状态+视线。
    """
    try:
        m = json.loads(getattr(shot, "motion_json", "") or "{}")
    except Exception:
        m = {}
    if not isinstance(m, dict):
        return ""
    parts = []
    if (m.get("posture") or "").strip():
        parts.append(f"body posture: {m['posture'].strip()}")
    if (m.get("gesture") or "").strip():
        parts.append(f"hand action: {m['gesture'].strip()}")
    if (m.get("expression") or "").strip():
        parts.append(f"facial state: {m['expression'].strip()}")
    if (m.get("gaze") or "").strip():
        parts.append(f"gaze: {m['gaze'].strip()}")
    # 【#421】图 02 三轴：头部角度 / 手势 / 全身动作（枚举档位）。
    # 与上面的自由文本并列，不互相覆盖——档位定"哪一格"，自由句定"具体什么样"。
    _pose = consistency_lib.pose_clause(m, with_lock=True)
    if _pose:
        parts.append(_pose)
    return ", ".join(parts)


def _motion_video_tokens(shot: Shot) -> str:
    """运动动作控制 → 视频运动 token：幅度限定 + 次级联动 + 稳定性约束。"""
    try:
        m = json.loads(getattr(shot, "motion_json", "") or "{}")
    except Exception:
        m = {}
    if not isinstance(m, dict):
        return ""
    inten = {"subtle": "subtle, minimal amplitude", "natural": "natural amplitude",
             "strong": "broad, deliberate amplitude"}.get(m.get("intensity", ""), "")
    parts = [m[k].strip() for k in ("posture", "gesture", "expression", "gaze")
             if (m.get(k) or "").strip()]
    if inten:
        parts.append(f"action amplitude: {inten}")
    if (m.get("secondary") or "").strip():
        parts.append(f"secondary motion: {m['secondary'].strip()}")
    parts.append("smooth natural motion, stable framing, no jitter, no morphing, "
                 "feet do not slide")
    return ", ".join(x for x in parts if x)


def _vocab_already_in(prompt: str, vtok: str, ratio: float = 0.6) -> bool:
    """词库串是否已经（基本）在提示词里。

    不能用"第一段整体子串匹配"：风格词库给的是 `modern TV anime style`，
    而镜头模板写的是 `modern TV anime`（少了 style）——整串匹配失败，
    于是整条风格词被**再注入一遍**（实测 s5：`modern TV anime, 3-tone cel shading`
    在提示词里出现两次）。重复的风格词会把 Qwen 推向"角色设定卡 / 多格展示"，
    这是竖屏出三格的直接诱因之一。改为按词覆盖率判断。
    """
    segs = [s.strip().lower() for s in (vtok or "").split(",") if s.strip()]
    if not segs:
        return True
    low = prompt.lower()
    words_low = set(w.strip(".,;:()") for w in low.replace(",", " ").split())
    hit = 0
    for seg in segs:
        ws = [w.strip(".,;:()") for w in seg.split() if w.strip()]
        if not ws:
            hit += 1
            continue
        if all(w in words_low for w in ws) or seg in low:
            hit += 1
    return hit / len(segs) >= ratio


def _append_vocab_unique(prompt: str, vtok: str) -> str:
    """逐段去重追加：已经在提示词里的片段不再重复。"""
    low = prompt.lower()
    add = [s.strip() for s in (vtok or "").split(",")
           if s.strip() and s.strip().lower() not in low]
    if not add:
        return prompt
    return prompt + ", " + ", ".join(add)


def _vocab_kinds(shot) -> tuple:
    """风格词库该取哪几类：fx（速度线/粒子/光斑）只在**真有动作或有特效**的镜注入。

    【2026-12-07 事故】s5（"陈默转头"特写、零动作）被无条件注入了 `anime_2d` 的
    `fx: speed lines on fast motion`。9:16 竖长画幅 + 速度线 + 动漫底模，
    模型直接理解成"漫画分镜页"，输出上下三格分镜条（`p6_s5_first_00001~00005`，
    Qwen 与 animaginexl 两个家族都中招）。原本 #105 的结论就是"调用方按镜头只传 style"，
    但 `_vocab_positive` 一直用默认三件套，这条收敛从来没真正生效。
    """
    kinds = ["style", "atmosphere"]
    try:
        if _vfx_tokens(shot, "image") or _action_level(shot):
            kinds.append("fx")
    except Exception:
        kinds.append("fx")  # 判定失败时保守回退到老行为
    return tuple(kinds)


def _vocab_positive(preset: str, genre: str = "", idx: int = 0,
                    max_hooks: int | None = 1, hook_hint: str = "",
                    preset_kinds: tuple = ("style", "atmosphere", "fx")) -> str:
    """风格词库 + 题材词库正向 token（anime cel 词系 / xianxia 仙侠词系 / 特效词系…
    + 红果爆款题材层：战神/赘婿/霸总/宫斗… 的 mood+hooks 名场面视觉）。

    idx / max_hooks / hook_hint：题材 hooks 按镜收敛（2026-12-05）。原来每镜都塞满
    4 条名场面钩子，ICU 病房写实镜被要求同时出现"系统面板+升级金光+背包卡片+倒计时"。
    现在由 hook_policy(vfx_type) 决定给几条、给哪条。"""
    from ..style_vocab import combined_shot_vocab
    gk = ("mood", "hooks") if (max_hooks is None or max_hooks > 0) else ()
    return combined_shot_vocab(preset, genre, rotate=idx or 0, genre_kinds=gk,
                               preset_kinds=preset_kinds,
                               max_hooks=max_hooks, hook_hint=hook_hint)


def _vf_hook(shot) -> tuple[int, str]:
    """按镜头特效类型取 hooks 策略（shot 可为 ORM 行或 dict）。"""
    from .prompt_clean import hook_policy
    v = (getattr(shot, "vfx_type", None)
         if not isinstance(shot, dict) else shot.get("vfx_type")) or ""
    return hook_policy(v)


def _action_level(shot) -> str:
    """动作镜识别（打斗词库）：subject_action/blocking/dialogue 命中打击/追逐词。

    【#203b】不读 sfx：s3 撕纸的「纸张撕裂声」曾被判成打斗，一个人坐着撕纸的镜头
    被写进 "wind-up then strike path then contact"。声音不是画面，与 vfx 同源。
    """
    from .action_vocab import detect_action
    return detect_action(getattr(shot, "subject_action", "") or "",
                         getattr(shot, "blocking", "") or "",
                         getattr(shot, "dialogue", "") or "")


def _action_tokens(shot, kind: str) -> str:
    """打斗词库 token（kind: image/video/negative）；非动作镜返回空串。"""
    from .action_vocab import action_tokens
    return action_tokens(_action_level(shot), kind)


# 镜头是不是"室内"（#182）：int_ext 是拆解层硬字段，取值中英混用（内/外/INT/EXT/内景…）。
# 判不出来就返回 None —— 这种情况宁可不改，也不要按名字瞎猜把室外的雨关掉。
_INT_MARKS = ("内", "室内", "内景", "INT", "INTERIOR", "INSIDE")
_EXT_MARKS = ("外", "室外", "外景", "EXT", "EXTERIOR", "OUTSIDE")

# 本镜提到"窗"的证据词：室内镜只有明确拍到窗/玻璃，才有资格叠玻璃雨痕。
_WINDOW_WORDS = ("窗", "玻璃", "挡风", "雨刷", "车窗外", "窗外", "窗台", "落地窗",
                 "window", "glass", "windshield", "wiper", "pane")

# 户外天气类特效 key：室内镜一律不许挂（雷雨比单纯下雨更荒谬——车厢里打闪）。
# 烟雾/火光不在此列：着火冒烟、干冰是室内真实事件，留给拆解自己判断。
_INDOOR_BANNED_VFX = ("rain_storm", "lightning_storm")


def _indoor_shot(shot) -> bool | None:
    """True=室内 / False=室外 / None=判不出（int_ext 空或写成 INT/EXT 双值）。"""
    v = str(getattr(shot, "int_ext", "") or "").strip().upper()
    if not v:
        return None
    if "INT/EXT" in v or "内/外" in v or "内外" in v:
        return None
    ext = any(m in v for m in _EXT_MARKS)
    ind = any(m in v for m in _INT_MARKS)
    if ind and not ext:
        return True
    if ext and not ind:
        return False
    return None


def _people_count(shot) -> int:
    """这一镜有几个人（读 characters_json；解析不了按 0 算，宁可不加多人负向）。"""
    raw = str(getattr(shot, "characters_json", "") or "").strip()
    if not raw:
        return 0
    try:
        v = json.loads(raw)
    except Exception:
        return 0
    if isinstance(v, list):
        return len([x for x in v if str(x).strip()])
    return 1 if v else 0


def _gaze_down(shot, prompt: str = "") -> bool:
    """这一镜要不要把视线钉在画面下方（低头 / 垂眼 / 看地面 / 盯手上的东西）。

    【#P44 s2】卡写「头部向下倾斜，目光朝地面」，实际出成「回头看向镜头」。
    判据只认**明确的向下视线**：低头、垂下眼、目光落在地面/手/纸上、俯视。
    不认"抬头/看向远处/望向山峦"这类——它们本来就要看别处，不该被压。
    """
    txt = " ".join(str(getattr(shot, k, "") or "") for k in
                   ("action", "subject_action", "blocking", "image_prompt"))
    txt = (txt + " " + str(prompt or "")).lower()
    if not txt.strip():
        return False
    up = ("抬头", "抬起眼", "仰头", "望向天空", "眺望", "looking up", "chin up", "head raised")
    if any(k in txt for k in up):
        return False
    down = ("低头", "垂下眼", "垂眼", "目光朝地面", "目光落在地", "看着地面",
            "看了眼自己的手", "盯着手", "俯视", "向下看", "目光向下",
            "looking down", "eyes down", "head lowered", "head bowed",
            "gaze downward", "staring at the floor", "looking at the ground")
    return any(k in txt for k in down)


def _shot_text_blob(shot) -> str:
    """这一镜所有可能描述环境的文字（用来找"窗"的证据）。"""
    keys = ("atmosphere", "blocking", "subject_action", "composition",
            "vfx_note", "scene_name", "light", "state")
    return " ".join(str(getattr(shot, k, "") or "") for k in keys).lower()


def _vfx_tokens(shot, kind: str) -> str:
    """特效词库 token（#81，kind: image/video）：vfx_type/vfx_note 显式优先，
    正文关键词兜底；非特效镜返回空串。

    #171 起：视频侧要剔除"程序层已经接管"的特效词（雨/雾/雷电/火光）。
    这些效果改由 fx_engine 出片后逐帧叠，如果提示词里再写一遍 heavy rain，
    模型会自己画一场雨，和程序层叠成两套雨——一个歪、一个直，很难看。
    首帧提示词不动：首帧得有雨的氛围，i2v 承接才自然。

    #182 补一条**室内**规则：室内的镜（int_ext=内）不管 image 还是 video，
    雨词一律剔除。原因和程序层同一件事——模型不认识"我在室内"，
    提示词里写 heavy rain 它就往车厢里下。首帧那条"要留雨的氛围"只管室外镜。
    """
    from .vfx_vocab import detect_vfx, vfx_tokens
    # 【#203】sfx 不进画面特效判定。
    # 现场 P9 s20：sfx 写的是「轰隆——雷声炸响，伴随**玻璃碎裂**的细微声响」——
    # 这是一句**声音**的描写，却被正文兜底判成 shatter_debris，于是首帧里真的画满
    # 飞散的玻璃碎片（连着五版都有，VL 每次都判 extra「多出：破碎玻璃碎片」）。
    # 声音归音频层：画面要不要碎玻璃，只问 vfx_type / 动作 / 走位 / 氛围，
    # 绝不问音效——"听到玻璃碎"和"看见玻璃碎"是两件事。
    keys = detect_vfx(getattr(shot, "vfx_type", "") or "",
                      getattr(shot, "vfx_note", "") or "",
                      getattr(shot, "subject_action", "") or "",
                      getattr(shot, "blocking", "") or "",
                      getattr(shot, "atmosphere", "") or "",
                      "",
                      getattr(shot, "dialogue", "") or "")
    if keys and _indoor_shot(shot) is True:
        kept = [k for k in keys if k not in _INDOOR_BANNED_VFX]
        if len(kept) != len(keys):
            logger.info("室内镜 %s 提示词剔除户外天气特效（int_ext=内）：%s",
                        getattr(shot, "id", "?"), ",".join(set(keys) - set(kept)))
        keys = kept
    if kind == "video" and keys:
        try:
            fx_cfg = app_settings.load().get("fx") or {}
            # 【#197】只有"程序层真的会叠特效"时才需要把同类环境词从提示词里剥掉
            # （否则两套雨打架）。model_only=True 下程序层不产任何画面内容，
            # 这些词必须**留在提示词里**，模型才会画雨/雷/火光。
            if (not fx_cfg.get("model_only", True)) and fx_cfg.get("enabled", True) \
                    and fx_cfg.get("strip_video_prompt", True):
                from . import fx_engine
                taken = fx_engine.covered_keys(keys, fx_cfg)
                keys = [k for k in keys if k not in taken]
        except Exception:
            pass
    toks = vfx_tokens(keys, kind)
    # 【#197】程序层停用后，光晕/粒子/接触/冲击这几类原本"只由程序叠"的效果
    # 在提示词里没有对应说法。补一层模型侧词库，让模型自己去画。
    if kind == "video":
        try:
            from .fx_prompt import fx_model_tokens
            extra = fx_model_tokens(shot)
            if extra:
                toks = ", ".join(x for x in (toks, extra) if x)
        except Exception as e:
            logger.warning("特效模型侧词库失败 %s: %s", getattr(shot, "id", "?"), e)
    return toks


def _skill_tokens(shot, kind: str) -> str:
    """导演/表演 Skill 层（#199）：十套能力里"能写进画面描述"的那几条。

    只出 2 条、合计 ≤30 词的修饰语；分镜节奏/一致性栈/剧本节拍属于**流程约束**，
    不在这里出词——本工程被 716 字符的提示词坑过一次，主线叙事必须留位置。
    任何异常都吞掉：这一层是增益，不该把出图任务带崩。
    """
    try:
        from .director_skills import skill_tokens
        return skill_tokens(shot, kind)
    except Exception as e:
        logger.warning("导演 Skill 层失败 %s: %s", getattr(shot, "id", "?"), e)
        return ""


def _gate_indoor_weather(shot, text: str, *, where: str = "") -> str:
    """室内镜的提示词天气闸门（#183）。

    #182 只摘了程序层的雨**图层**，可镜 1 成片里雨丝仍在——因为 `video_prompt`
    里本来就写着 "heavy rain streaks / raindrops splash on the wet ground"，
    模型照着画。程序层关掉雨、提示词又让模型画雨，等于两套闸门互相抵消。
    这里在**送模型之前**把降水/湿身词摘掉；判不出内外景时原样返回。
    """
    if not text:
        return text
    if _indoor_shot(shot) is not True:
        return text
    try:
        from .weather_gate import strip_indoor_weather
        new, hits = strip_indoor_weather(text)
        if hits:
            # 用 print 而不是 logger.info：本工程的 app logger 默认 WARNING，
            # info 打不进 _server.out.log，事后没法确认闸门到底跑没跑（#182 踩过）
            print(f"[#183] 室内镜 {getattr(shot, 'id', '?')} {where}提示词剔除天气词 "
                  f"{len(hits)} 段: {' | '.join(hits[:3])}", flush=True)
            return new
    except Exception as e:
        logger.warning("室内天气闸门失败 %s: %s", getattr(shot, "id", "?"), e)
    return text


def _shot_neg(stage: str, preset: str, extra: str = "", genre: str = "") -> str:
    """stage 负面基线 + 全局负面 + 风格词库负面 + 题材词库负面。

    风格串味治理：动漫模型必须禁摄影词（photorealistic 会拉出脏中间态），
    写实模型禁动漫词，词库按风格自动给出。
    题材串味治理：霸总剧禁贫民窟、种田剧禁赛博都市、悬疑禁明亮欢乐色等。
    """
    from ..style_vocab import style_vocab_negative, style_genre_negative
    parts = [neg_for(stage, extra), style_vocab_negative(preset),
             style_genre_negative(genre)]
    return ", ".join(x for x in parts if x)


def _is_design_image(db, row, depth: int = 0) -> bool:
    """这张资产图是不是「设计图 / 版式板」（多面板 + 箭头标注 + 色卡 + 羊皮纸底）。

    2026-11-29 修复：之前只认 meta.design_sheet —— 而「微调(refine)」衍生图的 meta 只有
    refined_from，没继承 design_sheet，于是场景设计图的 refine 版被当成"普通成图"喂进
    IPAdapter 场景槽（weight 0.3），首帧直接被画成设定板：羊皮纸底 + 一堆手写标注乱码。
    判定改为三层：自身标记 → 提示词里的 design sheet 词 → 顺着 refined_from 往上追源图。
    """
    try:
        meta = json.loads(row.meta_json or "{}")
    except Exception:
        meta = {}
    if meta.get("design_sheet") or meta.get("design_kind") or meta.get("iso_layout"):
        return True
    txt = (row.prompt or "").lower()
    if "design sheet" in txt or "isometric" in txt or "concept board" in txt:
        return True
    src = meta.get("refined_from") or meta.get("upscaled_from") or meta.get("from_reference")
    if src and depth < 4:
        from ..db import AssetImage
        try:
            s = db.get(AssetImage, int(src))
        except Exception:
            s = None
        if s is not None:
            return _is_design_image(db, s, depth + 1)
    return False


def _scene_row(db, shot: Shot):
    """按 scene_name 找场景资产（先精确名，后大小写/空白容错名，防拆解命名漂移）。"""
    from ..db import Scene
    name = (getattr(shot, "scene_name", "") or "").strip()
    if not name:
        return None
    sc = db.scalars(select(Scene).where(
        Scene.project_id == shot.project_id,
        Scene.name == name)).first()
    if sc:
        return sc
    for cand in db.scalars(select(Scene).where(
            Scene.project_id == shot.project_id)).all():
        if (cand.name or "").strip().lower() == name.lower():
            return cand
    return None


def _scene_closeup_image(db, shot: Shot, save_root: Path, qw: int, qh: int) -> Path | None:
    """【#413】「近景空镜底板」cover 裁成首帧画幅，供单人近景/特写当 init。

    底板不是模型资产，而是"按近景机位先拍一张没人的场景"（`scripts/gen_closeup_plate.py`
    走 Qwen t2i 出图），落盘在 `data/projects/<pid>/assets/`：

      · `p<pid>_closeup_s<scene_no>.png` —— 某一场景专用（优先）
      · `p<pid>_closeup_plate.png`      —— 项目通用

    为什么要有这东西：场景板是全景观角，当近景 init 会把构图锁成"人站在海边的小全身"
    （P45 ep1 s2 连出四版），而定妆正脸锚又会把棚拍底与角色卡粗布衣一起带进来。
    把"构图"与"环境"拆成两张图，是这张卡上唯一能同时拿到"近景 + 海边"的路。
    """
    try:
        from PIL import Image, ImageFilter
        pid = shot.project_id
        assets = Path(save_root).parent / "assets"
        cands: list[Path] = []
        sn = getattr(shot, "scene_no", None)
        if sn not in (None, ""):
            cands.append(assets / f"p{pid}_closeup_s{sn}.png")
        cands.append(assets / f"p{pid}_closeup_plate.png")
        src = next((p for p in cands if p.exists()), None)
        if src is None:
            return None
        # 【#413c】缓存 key 带上底板指纹：换底板（版本/时间戳变化）后必须重算，
        # 否则会拿旧底板的 init 继续出图（换第二版底板时踩过一次）。
        _st = src.stat()
        _key = f"{int(_st.st_mtime)}_{_st.st_size}"
        out = Path(save_root) / f"p{pid}_s{shot.idx}_closeupinit_{_key}.png"
        if out.exists():
            return out
        im = Image.open(src).convert("RGB")
        sw, sh = im.size
        tr = qw / qh
        if sw / sh > tr:
            nw = int(round(sh * tr))
            x0 = (sw - nw) // 2
            im = im.crop((x0, 0, x0 + nw, sh))
        else:
            nh = int(round(sw / tr))
            y0 = (sh - nh) // 2
            im = im.crop((0, y0, sw, y0 + nh))
        im = im.filter(ImageFilter.GaussianBlur(0.4)).resize((qw, qh), Image.LANCZOS)
        # 【#413c】人形占位：纯空镜对"人"的引导太弱，seed 一变模型就不画人
        # （s2 00027 出了纯空镜，QC 还给了 pass 88 —— QC 在"画没画人"上不可信）。
        # 在 init 上糊一个"头 + 肩"的中性灰剪影，denoise 0.90 会把它重绘成真人，
        # 同时把人物位置钉在画面中央偏右、头顶留出空间。
        try:
            from PIL import ImageDraw
            lay = Image.new("L", (qw, qh), 0)
            d = ImageDraw.Draw(lay)
            hx, hy = int(qw * 0.56), int(qh * 0.345)      # 头中心
            hr = int(qh * 0.072)                          # 头半径（占画高 14%）
            d.ellipse((hx - hr, hy - hr, hx + hr, hy + hr), fill=255)
            # 肩：从下巴下方展开，往下出画；宽度 0.32 画宽，避免糊成一根竖条
            d.rounded_rectangle(
                (hx - int(qw * 0.16), hy + int(hr * 0.85),
                 hx + int(qw * 0.16), qh),
                radius=int(qw * 0.05), fill=255)
            lay = lay.filter(ImageFilter.GaussianBlur(int(qh * 0.011)))
            im = Image.composite(Image.new("RGB", (qw, qh), (58, 60, 64)), im, lay)
        except Exception as _e2:
            print(f"[#413] 人形占位跳过: {_e2}", flush=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out)
        return out
    except Exception as _e:
        print(f"[#413] 近景空镜底板不可用 s{getattr(shot, 'idx', '?')}: {_e}", flush=True)
        return None


def _scene_init_image(db, shot: Shot, save_root: Path, qw: int, qh: int) -> Path | None:
    """把场景资产图 cover 裁切成首帧画幅，作为 img2img 的 init（全景镜专用）。

    为什么不直接喂参考图：参考图是"弱条件"，Qwen 会保留大结构但重掷细节，
    灯光每版都变；init 是"强条件"，denoise 0.62 时空间/光源基本是确定的。
    cover（等比缩放 + 中心裁切）而不是拉伸：横图裁成竖幅只丢掉左右两侧的座椅，
    中央过道与天花板灯带完整保留 —— 正好是全景要的东西。
    """
    try:
        from PIL import Image
        src = _scene_anchor(db, shot, save_root)
        if not src or not Path(src).exists():
            return None
        out = Path(save_root) / f"p{shot.project_id}_s{shot.idx}_sceneinit.png"
        if out.exists():
            return out
        im = Image.open(src).convert("RGB")
        sw, sh = im.size
        tr = qw / qh
        if sw / sh > tr:
            nw = int(round(sh * tr))
            im = im.crop(((sw - nw) // 2, 0, (sw - nw) // 2 + nw, sh))
        else:
            nh = int(round(sw / tr))
            im = im.crop((0, (sh - nh) // 2, sw, (sh - nh) // 2 + nh))
        im = im.resize((qw, qh), Image.LANCZOS)
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out)
        return out
    except Exception:
        return None


_OBJ_ONLY_HINT = ("paper", "sheet", "document", "notebook", "ledger", "list",
                  "screen", "steering wheel", "palm", "fingertip", "hand", "hands",
                  "fingers", "phone", "badge", "ticket")
_FACE_HINT_EN = ("face", "eyes", "expression", "gaze", "stare", "staring",
                 "looking", "glance", "eyebrow", "cheek")


def _obj_only_shot(shot: Shot, text: str) -> bool:
    """这一镜是不是"只有物件/手、脸不参与"的特写。

    【#204j 为什么要单独判】`_closeup_no_face` 的判据是"特写/近景 + 没有面部动作词"，
    它服务的是"要不要塞脸部锚词/脸参考图"，宽泛是有意的（笔尖特写也不该出现脸）。
    但拿它来决定"能不能用同角色人脸帧当 init"就太严：s1（手指按屏幕，背景就是陈默的
    大脸）会被判成无脸镜，于是整条近景/特写锚链从第二镜起就断掉。

    判定写成"物件词命中 且 面部词未命中"。**故意偏向保守**：宁可把一镜人物镜误判成
    物件镜（降级回文生图 + 参考图，没有副作用），也不能把"手按方向盘"锚成一张脸。
    """
    low = (text or "").lower()
    if not any(k in str(getattr(shot, "shot_size", "") or "") for k in ("特写", "近景")):
        return False
    # 【#294b】两人以上的镜**永远不是物件镜**。原来只认"物件词命中 + 面部词未命中"，
    # s7（苏芮侧身躲开周城的手，2 人特写）因为句子里有个 "hand" 就被判成物件镜：
    # 脸参考图被撤、NAG 还按物件镜抬到 7.0 → 真出成一张**空站台**（人不入画）。
    # 手/掌/指这些词在"两人互动"的句子里几乎必然出现，所以先按人数排掉。
    try:
        _n = len([x for x in json.loads(getattr(shot, "characters_json", "") or "[]")
                  if str(x).strip()])
    except Exception:
        _n = 1
    if _n >= 2:
        return False
    # 【#293】拆解层 #292b 给纯物件特写落库的英文标记（`_prop_closeup_vars`），
    # 见了就一律当物件镜：P14 s24「半截金属芯片悬浮」提示词里就写着
    # "object only, no person in frame, macro product shot"，但这里只认中文/物件词，
    # 于是仍然拿「周城定妆正脸」当 init，出图是一张大脸、芯片不在画内。
    if "object only, no person in frame" in low:
        return True
    # 【#388-AF】屏幕类道具特写（`_prop_closeup_vars` 的屏幕后缀）：口吻改成了肯定式
    # "the display surface is the only subject in this frame"，上面那条字面量匹配不到，
    # 于是 s25 又把程小雨的[脸锁+立绘]当参考图喂进去 → 出成"她举着手机"的中景。
    # 参考图一进来，提示词写"只有屏幕"也没用：脸锁在编辑通道里等于直接下单画这个人。
    if "the only subject in this frame" in low or "macro crop inside the bezel" in low:
        return True
    return any(w in low for w in _OBJ_ONLY_HINT) and not any(w in low for w in _FACE_HINT_EN)


def _prop_subject_shot(shot: Shot) -> bool:
    """物件是不是这一镜的**主体**（只用于"能否拿道具资产图当 init"）。

    和 `_obj_only_shot` 是两个方向：那个故意宽（宁可判成物件，避免拿人脸帧当锚），
    这个故意紧（宁可不用道具图，也不要拿登记簿的资产图去锚一张人物特写）。

    判据只看 `blocking` 的冒号前缀——拆解写 blocking 的格式是"主体：细节"：
      · `画面中央：半张被撕下的死亡登记簿` → 前缀是"画面中央"，主体是纸 ✓
      · `陈默位于画面左侧，登记簿在右侧前景` → 没有冒号，整句以角色开头，人是主体 ✗
    """
    sz = str(getattr(shot, "shot_size", "") or "")
    if not any(k in sz for k in ("特写", "近景")):
        return False
    blk = str(getattr(shot, "blocking", "") or "")
    parts = re.split(r"[：:]", blk, maxsplit=1)
    if len(parts) < 2:
        return False
    head = parts[0]
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")
                 if str(x).strip()]
    except Exception:
        names = []
    # 【#247】多人镜一律不拿道具图当 init：s7/s8 是"3 人 + 车票"的近景，
    # 原判据只看 blocking 冒号前缀里有没有角色名，前缀写"画面中央"就判成物件镜，
    # 于是拿一张车票资产图当底图 → 人物根本画不进来（QC 连续两轮"角色没入画"）。
    if len(names) > 1:
        return False
    # 【#293】动作句里有脸/眼/表情时，人就是主体，不能拿道具主图当 init。
    # P14 s10「双手攥着文件，指节发白，眼神从怀疑转为惊骇」blocking 前缀写的是
    # 「画面中央：文件」，按老判据是物件镜 → 拿道具纸图当 init，denoise 0.62 之下
    # 出图直接是"一张白纸表格占满画面"，人整个没了。
    try:
        _act = str(getattr(shot, "subject_action", "") or "")
        if _act and re.search(_FACE_ZH_RE.pattern, _act):
            return False
    except Exception:
        pass
    return not any(n in head for n in names)


def _prop_part_mix(shot: Shot) -> bool:
    """「人 + 手的局部动作 + 道具 + 表情」的特写（P14 s10 双手攥着文件、眼神惊骇）。

    【#293】这一档既不能拿道具纸图当 init（人整个没了），也不能拿定妆正脸当 init
    （画面只剩一颗头，文件与手全丢）。判据：特写/近景 + 解剖词 + 道具词 + 脸词。
    """
    sz = str(getattr(shot, "shot_size", "") or "")
    if not any(k in sz for k in ("特写", "近景", "close")):
        return False
    try:
        names = [str(x).strip() for x in json.loads(shot.props_json or "[]") if str(x).strip()]
    except Exception:
        names = []
    if not names:
        return False
    act = str(getattr(shot, "subject_action", "") or "")
    if not act:
        return False
    _anat = re.compile(r"指节|指尖|手指|掌心|手掌|手腕|拳头|双手|只手")
    return bool(_anat.search(act) and re.search(_FACE_ZH_RE.pattern, act))


def _near_anchor_image(db, shot: Shot) -> str:
    """近景/特写：取**同片同角色、同景别档、QC 已过**的前一张首帧当 init。

    【#204j 用户口径】"有参考图或首尾帧的情况下，应该用 img2img 的方式，而不是文生图。"
    全景/远景有场景主图可当锚，近景/特写没有 —— 场景主图那种大视角喂进去，
    特写会被锁成"空镜 + 一颗头"（2026-12-07 实测）。所以这里换成**同角色的上一张首帧**：
    脸、发型、服装、画风都是既定值，模型只需要按本镜提示词改动作/光位/景别。

    三重限制，把"继承坏图"的风险压到最低：
      · 单人镜才用（多人镜走合成通道，各自的脸由单人图保证）；
      · 同景别档（特写只找特写、近景只找近景）—— 差一档构图就差一个身位；
      · `qc_status == "pass"`（warn 也会把瑕疵带进来）。
    只往前找，不让后面的镜倒灌前面的镜。
    """
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]") if str(x).strip()]
    except Exception:
        return ""
    if len(names) != 1:
        return ""

    def _cls(sz: str) -> str:
        low = sz.lower()
        if "特写" in sz or "close" in low:
            return "close"
        if "近景" in sz:
            return "near"
        return ""

    _want = _cls(str(getattr(shot, "shot_size", "") or ""))
    if not _want:
        return ""

    # 【#278d】锚图不能把**上一场手里那件道具**一起搬过来。
    # P13 实测：s5 的动作是"手机屏幕突然亮起"，提示词里只有 smartphone，
    # 但 near-anchor 选到 s4（林默举照片的特写，QC pass），denoise 0.6 一进一出，
    # 手机镜里直接立起一张装框照片——这就是"手机被画成货架照片"的真正机制，
    # 不是词表问题。规则：候选帧所在镜的道具里，只要有一件**手持类**不在本镜 props 里
    # （照片 vs 手机），就不许拿它当锚；宁可退回场景弱锚（0.93），也不继承错道具。
    def _handheld_cores(raw) -> set:
        try:
            names = [str(x).strip() for x in json.loads(raw or "[]") if str(x).strip()]
        except Exception:
            names = []
        try:
            from .script_service import _is_handheld_prop, _zh_core
            return {_zh_core(n) for n in names if _is_handheld_prop(n)}
        except Exception:
            return set()

    _cur_hh = _handheld_cores(getattr(shot, "props_json", ""))
    try:
        rows = db.scalars(select(Shot).where(
            Shot.project_id == shot.project_id,
            Shot.id != shot.id,
            Shot.first_frame_path != "",
        ).order_by(Shot.idx.desc())).all()
    except Exception:
        return ""
    for r in rows:
        if r.idx >= shot.idx:
            continue
        if str(getattr(r, "qc_status", "") or "") != "pass":
            continue
        try:
            rn = [str(x).strip() for x in json.loads(r.characters_json or "[]")
                  if str(x).strip()]
        except Exception:
            continue
        if rn != names:
            continue
        if _cls(str(getattr(r, "shot_size", "") or "")) != _want:
            continue
        if _handheld_cores(getattr(r, "props_json", "")) - _cur_hh:
            continue        # 候选帧手里拿着本镜没有的道具 → 换下一张
        p = str(getattr(r, "first_frame_path", "") or "")
        if p and Path(p).exists():
            return p
    return ""


# 【#287】这些词说明本镜的主体是手/腕，定妆正脸当 init 会把手部镜改成大头照。
# 只收**手部**：`boots/legs/feet/knee/sleeve/cuff` 不能进这个表——服装槽里永远写着
# "black leather ankle boots"，旧版物理守卫还会补 "both feet on the ground"，
# 拿整条提示词去匹配的话每张近景/特写都会被判成"脚部特写"，正脸锚永远接不上。
_PORTRAIT_PART_RE = re.compile(
    r"hands?|fingers?|fingertip|palm|wrist|thumb|knuckles?|fist|手|指|掌|腕",
    re.I)

# 【#287d】只有"脸/表情确实是主体"的镜才配吃定妆正脸锚。
# P14 s24 是"金属芯片悬浮特写"，锚上正脸后画面变成周城的大头照、芯片成了项链坠——
# 主体被换掉了。判据：本镜有道具、且提示词里没有任何脸部线索 → 不接正脸锚。
# 注意必须带词边界：裸 `face` 会命中 "surface"（P14 s24 的 "waterdrops sliding off surface"
# 就这样把"芯片特写"判成了脸部镜）。
_FACE_CUE_RE = re.compile(
    r"\b(faces?|eyes?|eyelid|mouth|lips?|smile|grin|smirk|expression|gaze|stare|"
    r"glance|brow|jaw|cheek|temple|tear|breath|pant)\b", re.I)

# 【#292】部位特写的解剖证据：只有"指节/指尖/掌心"这类词才说明画面主体是手本身。
# 单靠 `_PORTRAIT_PART_RE` 会把「手指在手机屏幕上」这种屏幕镜也算成手部特写。
_PART_ANATOMY_RE = re.compile(
    r"指节|指尖|手指|掌心|手掌|手腕|拳头|指甲|脚踝|脚趾", re.I)

# 【#292】中文里"脸在戏里"的信号。必须和 script_service 的拆解层判据同源：
# 少一个词就会两处判定打架——s10「双手攥文件…**眼神**从怀疑转为惊骇」只写了「眼神」，
# 运行时那版漏掉「眼/目光」，于是把它当手部特写撤了正脸锚，出成一只手。
_FACE_ZH_RE = re.compile(r"脸|面部|眼|目光|眼神|表情|嘴|嘴角|眉|五官|泪|脸颊|下巴|头发|喉|脖|颈")


def _action_blob(shot) -> str:
    """动作本体（不含服装/道具/光影那套模板词）。

    判"主体是手还是脸"必须只看动作：整条 image_prompt 里永远有
    "metal ID badge clipped to pocket"、"watch on his wrist"、"black leather ankle boots"，
    拿全文匹配等于把每张近景都判成手/脚特写（P14 s12 就是这么被 'wrist' 挡掉的）。
    """
    parts = []
    for k in ("subject_action", "action", "beat", "description"):
        v = getattr(shot, k, "")
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    return " ".join(parts).strip()


def _portrait_anchor_image(db, shot: Shot, save_root: Path, qw: int, qh: int,
                           text: str = "", bg: str | None = None) -> Path | None:
    """近景/特写改锚**角色定妆正脸**（用户口径 2026-12-16）。

    【为什么要换】原来这一档用的是「同角色同景别、上一张 QC 过的首帧」当 init
    （`_near_anchor_image`）。机制上等于"拿上一镜的构图，只改内容"：denoise 0.6
    下构图几乎不动，于是**第一张出歪的镜会被后面一路继承**。P14 实测就是这条链：
    s21 出一张低机位小腿 → s22/s23/s24/s25 同角色同景别接着往上接，五镜全是腿和靴子，
    苏芮还连着五镜"弯腰撑膝"。锚图是"成品帧"，错误会复利；定妆照是**干净的、只含这个人**
    的标准图，不会把别人的错误姿势带进来。

    【和 #204j 那条"脸图不能当 init"的区别】当时以 `face_lock_path` 当 init、denoise
    0.70/0.76 各跑一次，结论是"构图被死锁成正面大头 + 白底"。现在条件变了：
      · 那时是**纯文生图 + 一张脸图**，身份全靠 init，所以不敢抬 denoise；
      · 现在 `_face_ref_paths` 已把 [脸锁, 立绘] 作为**参考图**喂进 Qwen 文本编码器，
        身份由参考图承担 → init 的职责只剩"给一个正脸构图"，可以放心把 denoise
        抬到 0.80，背景按提示词重画；
      · 另外在调用处补一句"脸后面是场景"的正向重申（Qwen 负向空转，只能正向压白底）。
    三者缺一，"白底大头"就会复发，所以别单独调低 `portrait_anchor_denoise`。

    【取景】定妆照是"头肩"尺度，所以按目标画幅 cover 裁切时**顶部留 4% 边**、
    往下取到头肩：裁掉的是脚和地面，不是头顶。手/脚/衣料类特写直接不接这个锚。
    """
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]") if str(x).strip()]
    except Exception:
        return None
    if len(names) != 1:
        return None      # 多人镜各自的脸由单人合成通道保证，这里不掺和
    _sz = str(getattr(shot, "shot_size", "") or "")
    _low = _sz.lower()
    if not ("特写" in _sz or "近景" in _sz or "close" in _low or "near" in _low):
        return None
    _subj = _action_blob(shot) or text
    # 中文动作里"面部/表情/嘴角"是**强脸部信号**：s12「被攥住手腕…面部表情从震惊转为冷峻」
    # 主体明明是脸，但动作里带"腕"，只看手部词会把它误挡掉。「眼神」不算——s10 是
    # 「双手攥文件…眼神从怀疑转为惊骇」，主体是文件，算进去就会把文件特写改成大头照。
    _face_strong = bool(re.search(_FACE_ZH_RE.pattern, _subj or ""))
    if _subj and _PORTRAIT_PART_RE.search(_subj) and not _face_strong:
        return None      # 手部/腕部特写：正脸锚会把主体换成头
    try:
        _has_pr = bool(json.loads(getattr(shot, "props_json", "") or "[]"))
    except Exception:
        _has_pr = False
    # 有道具但动作通篇没提脸 → 这是物件镜，正脸锚会把"芯片特写"画成"大头照 + 项链"
    if _has_pr and _subj and not (_FACE_CUE_RE.search(_subj) or _face_strong):
        return None
    try:
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id,
            Character.name == names[0])).first()
    except Exception:
        return None
    if c is None:
        return None
    src = str(getattr(c, "face_lock_path", "") or "")
    if not src or not Path(src).exists():
        # 没钉脸锁的角色：退到最新一张 face_ref（与 `_face_ref_paths` 同一取法）
        try:
            from ..db import AssetImage as _AI
            _r = db.scalars(select(_AI).where(
                _AI.character_id == c.id,
                _AI.kind == "face_ref").order_by(_AI.id.desc())).first()
            src = str(getattr(_r, "file_path", "") or "") if _r else ""
        except Exception:
            src = ""
    if not src or not Path(src).exists():
        return None
    try:
        import hashlib
        from PIL import Image, ImageFilter
        _tag = hashlib.md5((src + "|" + str(bg or "") + "|v5").encode("utf-8")).hexdigest()[:8]
        out = Path(save_root) / f"p{shot.project_id}_s{shot.idx}_portraitinit_{_tag}.png"
        if out.exists():
            return out
        im = Image.open(src).convert("RGB")
        sw, sh = im.size
        tr = qw / qh
        if sw / sh > tr:
            nw = int(round(sh * tr))
            x0 = (sw - nw) // 2
            im = im.crop((x0, 0, x0 + nw, sh))
        else:
            nh = int(round(sw / tr))
            y0 = min(int(round(sh * 0.04)), max(0, sh - nh))
            im = im.crop((0, y0, sw, y0 + nh))
        im = im.resize((qw, qh), Image.LANCZOS)
        # 【#287c】定妆照几乎都是"白底棚拍"。纯用它当 init，哪怕 denoise 0.80，
        # 模型也把整块白背景当成已定稿保留下来（P14 s21/s28 实测：脸对了、背景全白），
        # 正负向都压不住——负向在 Qwen 通道空转，正向"脸后面是车站"也顶不动 init 的大色块。
        # 所以先做一次"廉价抠像"：以四边中位色当背景色，容差内的像素直接换成场景板。
        # 不是精细 matte（头发丝会有 1-2px 残边），但 denoise 0.80 会把它全洗掉，
        # 而白底这个"大面积定稿"被物理删除，模型只能照提示词重画环境。
        try:
            if bg is not None and Path(bg).exists():
                import numpy as _np
                _b = Image.open(str(bg)).convert("RGB")
                if _b.size != (qw, qh):
                    _b = _b.resize((qw, qh), Image.LANCZOS)
                _b = _b.filter(ImageFilter.GaussianBlur(max(6, qw // 40)))
                _a = _np.asarray(im).astype(_np.int16)
                _e = _np.asarray(_b).astype(_np.int16)
                _border = _np.concatenate([
                    _a[:4].reshape(-1, 3), _a[-4:].reshape(-1, 3),
                    _a[:, :4].reshape(-1, 3), _a[:, -4:].reshape(-1, 3)])
                _bgc = _np.median(_border, axis=0)
                # 只有"背景真是均匀底色"才敢替换，否则（真实场景背景）原样保留。
                # 【#412】原先的死条件是"必须够亮"（min > 120），只覆盖白底棚拍。
                # P45 的定妆照是**暗灰影棚底**（边框中位 (99,105,100)），于是整段换底
                # 被跳过：近景 init 带着灰底进模型，denoise 0.80 出来后就是"灰底大头照、
                # 海边没了"（s2 第一版 QC 88 分但根本不能用）。改成按**均匀度**判棚底：
                # 边框中位色不太暗（min > 60）且四边方差小（std < 18）就认为可替换。
                _bstd = float(_border.std())
                if _bgc.min() > 60 and _bstd < 18:
                    _dist = _np.abs(_a - _bgc).sum(axis=2)
                    _keep = (_dist >= 54).astype(_np.float32)      # 1=人，0=背景
                    _soft = Image.fromarray((_keep * 255).astype(_np.uint8), mode="L")
                    # 抗锯齿边缘像素是"人色 + 白底"的混合值，容差判不掉，会留下一圈白描边
                    # （实测 s21 每根发丝都镶一条白线）。先腐蚀 2px 把人往外缩，
                    # 让这圈混色归属背景，再羽化，边缘才是场景色而不是白色。
                    _soft = _soft.filter(ImageFilter.MinFilter(5))
                    _soft = _soft.filter(ImageFilter.GaussianBlur(4))
                    _k = (_np.asarray(_soft).astype(_np.float32) / 255.0)[..., None]
                    _mix = _a * _k + _e * (1.0 - _k)
                    im = Image.fromarray(_mix.clip(0, 255).astype(_np.uint8), mode="RGB")
        except Exception as _e2:
            print(f"[#287c] 定妆照换底失败（保留原图）s{getattr(shot, 'idx', '?')}: {_e2}",
                  flush=True)
        out.parent.mkdir(parents=True, exist_ok=True)
        im.save(out)
        return out
    except Exception as _e:
        print(f"[#287] 定妆正脸 init 生成失败 s{getattr(shot, 'idx', '?')}: {_e}", flush=True)
        return None


def _prop_init_image(db, shot: Shot, save_root: Path, qw: int, qh: int) -> Path | None:
    """把**道具资产主图** cover 裁成目标画幅，当物件镜的 img2img init。

    【2026-12-09 用户口径】「道具资产图当 init」——纸/物件特写镜每次重绘，
    纸的大小、位置、朝向全在掷骰子（项目 6 s2 三版：12% 面积 → 3% 面积 → 换站位），
    程序贴字只能"纸够大就贴"。用资产主图当 init，纸的占比与俯视角度就是定值。

    只给**不含人物**的物件镜用（`nchar == 0` 且道具在本镜动作里）。原因很实在：
    道具主图是"棚拍俯视图"，而中景手持镜是"车内平视 + 人手"，机位与场景完全不搭，
    拿它当整幅 init 会把画面变成一张放在米黄桌面上的纸（denoise 低了不融合、
    高了纸又糊）。人物镜的稳定解是固定 seed + 生成后程序贴字，不是这张图。
    """
    try:
        from PIL import Image
        from ..db import AssetImage
        names = json.loads(shot.props_json or "[]") if isinstance(shot.props_json, str) \
            else (shot.props_json or [])
        names = [str(x).strip() for x in names if str(x).strip()]
        if not names:
            return None
        # 【#293】判"道具在本镜用没用上"只许看中文动作字段。
        # 原来把 `image_prompt` 也拼进 low：这段英文里挂着角色的随身物
        # （"metal ID badge clipped to pocket"）和别的道具外观，于是 s22「掏芯片」
        # 被 `badge` 命中 → 拿工牌主图当 init，出的图是手里一枚工牌、芯片没影。
        low = " ".join(str(getattr(shot, k, "") or "") for k in
                       ("blocking", "subject_action", "beat")).lower()
        from ..db import Prop
        for n in names:
            p = db.scalars(select(Prop).where(Prop.project_id == shot.project_id,
                                              Prop.name == n)).first()
            if not p:
                continue
            slots = json.loads(p.prompt_json or "{}")
            if not isinstance(slots.get("paper_spec"), dict):
                continue          # 只对纸面类道具做 init（别的道具主图是分隔板，不适合）
            if not _prop_in_action(str(slots.get("subject") or ""), low) and n not in low:
                continue
            # 【#422】手动锚点优先：用户上传/指定的设计图直接当 init，不再去猜"哪张是主视图"
            _anc = str(getattr(p, "anchor_path", "") or "")
            if _anc and Path(_anc).is_file():
                src = _anc
            else:
                imgs = db.scalars(select(AssetImage).where(
                    AssetImage.project_id == shot.project_id,
                    AssetImage.kind == "prop").order_by(AssetImage.id.desc())).all()
                src = None
                fallback = None
                for r in imgs:
                    try:
                        meta = json.loads(r.meta_json or "{}")
                    except Exception:
                        meta = {}
                    if meta.get("entity_id") != p.id:
                        continue
                    if not Path(r.file_path).exists():
                        continue
                    # 【2026-12-09 实测定】只认**主视角纯净单图**（拼版时另外落的那张，
                    # meta.prop_main / plain_view = True）。旧资产没有这个标记，
                    # 早期设计板（带「设计图 / 俯视平铺 / 配色」标注）也会被当成主图——
                    # 拿它当 init 等于让首帧学版式，实测直接出一整张带标注的拼版图。
                    if meta.get("prop_main") or meta.get("plain_view"):
                        if not _is_design_image(db, r):
                            src = r.file_path
                            break
                        fallback = fallback or r.file_path
                    elif fallback is None and "_main_" in Path(r.file_path).name:
                        fallback = r.file_path
                src = src or fallback
            if not src:
                continue
            out = Path(save_root) / f"p{shot.project_id}_s{shot.idx}_propinit.png"
            if not out.exists():
                im = Image.open(src).convert("RGB")
                sw, sh = im.size
                tr = qw / qh
                if sw / sh > tr:
                    nw = int(round(sh * tr))
                    im = im.crop(((sw - nw) // 2, 0, (sw - nw) // 2 + nw, sh))
                else:
                    nh = int(round(sw / tr))
                    im = im.crop((0, (sh - nh) // 2, sw, (sh - nh) // 2 + nh))
                im = im.resize((qw, qh), Image.LANCZOS)
                out.parent.mkdir(parents=True, exist_ok=True)
                im.save(out)
                # 【#196】道具图上的字现在是模型写的真中文，**不能再抹**——
                # 抹掉就等于把唯一一份正确文字毁掉，再让首帧去猜。
            return out
    except Exception as _e:
        print(f"[prop-init] s{getattr(shot, 'idx', '?')} 失败: {_e}", flush=True)
    return None


def _scene_env_split(db, shot: Shot) -> tuple[str, str]:
    """返回 (场景空间词, 光位+可见光提示)。拆开是为了把光词插回**场景槽**位置。

    2026-12-08：光词原来一律追加到提示词末尾，Qwen 的文本编码器对末尾服从度最低，
    于是"顶灯亮"这句基本等于没写（s2 三版实测）。插回场景词后面才吃得到权重。
    """
    sc = _scene_row(db, shot)
    # 【#363 P24】旧实现用 `txt.isascii()` 一票否决：description 里只要混进一个中文
    # 逗号（P24 场景描述是 "modern studio: large windows, easels, canvases，foreground…"），
    # 整段空间词就被清空 → 合成图/首帧只剩光位词，模型自由发挥出一间"民国木梁房"。
    # 改法：先取槽位里的英文 space+elements（最干净），再退到 description，
    # 两种都用**逐字符去非 ASCII**（不是整段否决）。
    def _ascii_only(s: str) -> str:
        s = re.sub(r"[^\x20-\x7E]+", " ", str(s or ""))
        s = re.sub(r"\s*[,;:]\s*(?=[,;:])", "", s)
        # 分景锚句 "interior of the same room as 「中文母场景名」" 去掉中文名后会剩
        # "of the same room as," 这种断句，模型会照着造一间"莫名的同一间屋"。
        s = re.sub(r"\bsame\s+room\s+as\s*(?=[,;:]|$)", "same room", s, flags=re.I)
        s = re.sub(r"\bas\s*,\s*", ", ", s)
        return " ".join(s.split()).strip(" ,.;:")

    txt = ""
    try:
        _pj0 = json.loads(getattr(sc, "prompt_json", "") or "{}") if sc is not None else {}
        _sp = _ascii_only(_pj0.get("space") or "")
        # 【#365】场景 `elements` 里的剧情道具必须摘掉：P25 试剑台 elements 写着
        # "a floating broken sword in the center"，这句话跟着空间词进每一个镜头的
        # 合成图/首帧，于是 33 镜环境里都凭空躺一把两米长剑（s1 合成图实拍）。
        try:
            from . import craft_rules as _craft
            _el = _ascii_only(_craft.strip_prop_segments(_pj0.get("elements") or ""))
        except Exception:
            _el = _ascii_only(_pj0.get("elements") or "")
        if _sp:
            txt = ", ".join(x for x in (_sp, _el) if x)
    except Exception:
        txt = ""
    if not txt:
        txt = _ascii_only((getattr(sc, "description", "") or "") if sc else "")
    for cut in ("environment design sheet", "design sheet", "concept board", "one large",
                "warm beige parchment"):
        if cut in txt:
            txt = txt.split(cut)[0]
    txt = txt.strip(" ,.")
    txt = _ascii_only(txt)
    # 【2026-12-08】把场景资产的 `light` 槽也带出来。
    # 现场证据：`p7_scene2_main` 的资产图是"暖黄顶灯 + 冷蓝窗光"的冷暖对撞，
    # 而分镜首帧整片灰暗、一处暖光都没有。查下来 `_scene_env_tokens` 只取了
    # `space`（"subway car interior with metal seats and handrails"），
    # 场景级光源 `dim yellow overhead fluorescent lights, cool blue tones from outside rain`
    # **从来没进过提示词** —— 每镜只用自己那句 shots.light，于是那个空间的固定光
    # 一条不剩。这就是用户说的"一到分镜画风就变掉了"最直接的一条。
    slight = ""
    try:
        _pj = json.loads(getattr(sc, "prompt_json", "") or "{}") if sc is not None else {}
        _l = str(_pj.get("light") or "").strip()
        if _l and all(c.isascii() for c in _l):
            # 【2026-12-08 三修】把 "dim / dimly / faint" 这类**自我削弱**的副词摘掉。
            # 场景资产写的 `dim yellow overhead fluorescent lights` 与资产图本身不符
            # （图上灯带是亮着的暖白），而这句原样进提示词等于命令模型"把灯画暗"，
            # 再叠加 night + 冷蓝窗光，画面必然整片压黑（s2 连续三版实测）。
            _l = re.sub(r"\b(dim|dimly|faint|faintly|very low|barely lit)\s+", "",
                        _l, flags=re.I)
            slight = " ".join(_l.split()[:12])
    except Exception:
        slight = ""
    # 只收英文（中文场景名对底模无效，混进去只会稀释 token）
    if txt and (not txt.isascii() or len(txt.split()) < 3):
        txt = ""
    if not txt and not slight:
        return "", ""
    _hint = _light_visible_hint(slight, " ".join(x for x in (txt, str(getattr(sc, "name", "") or "")) if x))
    return txt, ", ".join(x for x in (slight, _hint) if x)


def _scene_env_tokens(db, shot: Shot) -> str:
    """场景的英文环境描述（去掉版式词），给"没有可喂场景参考图"时兜底。

    2026-11-29：场景资产只有设计图 → 场景 IPA 槽空出来，画面环境全靠提示词，
    而提示词里的场景名是中文（"ICU 病房"），SDXL 读不懂 → 首帧变成一面素墙。
    这里把场景资产英文描述里的环境短语（"hospital room with medical equipment and beds"）
    补进提示词，环境才有信号。
    """
    txt, tail = _scene_env_split(db, shot)
    return ", ".join(x for x in (txt, tail) if x)


def _light_visible_hint(light: str, scene_text: str = "") -> str:
    """把光源色温翻译成"可见的光斑/受光面"，让灯真的出现在画面里。

    【#295 场景串光真 bug】原实现把每个色温都硬编码成**某一种空间**的灯：
    暖光 → "warm ceiling light strips glowing along the car roof / pools of light on
    the floor and seats"，冷光 → "cool blue light spilling in from the windows"。
    这两句是车厢内的写法。P14 全片都在**露天公交站台**，首帧提示词里于是同时出现
    "warm ceiling light strips along the car roof" 和 "light spilling in from the
    windows"——s7/s30 的夜色一半紫一半灰、站台顶上凭空长出一条车顶灯带，
    用户说的"夜间光照场景不一致"就是它。现在按场景文本分档：
    户外街道 / 车厢 / 室内房间，各写自己的光斑。
    """
    low = (light or "").lower()
    if not low:
        return ""
    sc = (scene_text or "").lower()
    _outdoor = any(k in sc for k in ("street", "platform", "bus stop", "outdoor", "road",
                                     "alley", "bridge", "roof", "pavement", "bus bay"))
    _vehicle = any(k in sc for k in ("train", "car", "bus interior", "cabin", "carriage",
                                     "ceiling light strip"))
    _indoor = (not _outdoor and not _vehicle) and bool(sc)
    out: list[str] = []
    if any(k in low for k in ("yellow", "warm", "amber", "tungsten", "incandescent",
                              "orange")):
        if _vehicle:
            out.append("warm ceiling light strips glowing along the car roof, "
                       "warm pools of light on the floor and seats")
        elif _outdoor or not sc:
            out.append("warm street lamp glow pooling on the wet pavement, "
                       "a soft amber rim on nearby surfaces")
        else:
            out.append("warm room light falling on the near wall and floor")
    if any(k in low for k in ("green",)):
        out.append("green glow washing over the nearby surfaces")
    if any(k in low for k in ("red", "emergency")):
        out.append("red indicator glow on the walls")
    if any(k in low for k in ("blue", "cool", "rain", "moon")):
        if _vehicle:
            out.append("cool blue light spilling in through the car windows")
        elif _outdoor or not sc:
            out.append("cool blue light from the street lamps rimming the shelter and "
                       "the wet ground")
        else:
            out.append("cool blue window light spilling across the floor")
    return ", ".join(out[:2])


PROP_SHORT_EN = {
    "乘客名单": "passenger manifest",
    "皱褶车票": "crumpled bus ticket",
    "沾血匕首": "blood-stained knife",
    "圆珠笔": "ballpoint pen",
    "车内后视镜": "rearview mirror",
}

# ── 纸面/屏幕类道具：画面零伪字治理 ─────────────────────────────────────────
# 【2026-12-08 现场（项目 7 s16）】黄报告特写那一镜，纸上被模型画满乱码汉字
# （`p7_s16_first_00008_.png`）。前一轮加的通用负面
# `text, letters, words, numbers, ui labels, watermark` 压不住它——那套词是压
# "字幕/UI"的，而模型画的是**纸张本身的印刷体纹理**，属于道具材质，不在同一语义里。
# 治理分两层：正向把纸面写成"空白"，负向补"纸面印刷体/手写笔画"。
_PAPER_EN_RE = re.compile(
    r"\b(paper|report|document|notice|letter|form|contract|newspaper|page|screen|"
    r"phone|tablet|sign|poster|bill|receipt|book|ledger|sheet|list|ticket|slip|"
    r"manifest|roster|memo|note|folio|dossier|logbook)\b", re.I)
_PAPER_CN_KEYS = ("纸", "报告", "文件", "协议", "合同", "报纸", "告示", "信", "屏幕",
                  "手机", "平板", "名单", "车票", "票", "单", "册", "本子")
# 【#196】原 `_PAPER_NEG`（压 printed text / handwriting / typography）已删除：
# 它正是纸面伪字的来源——模型被禁止写字，只能画'像字的笔画'。
# 现在只有屏幕类保留压制（`_SCREEN_NEG`），纸类用 `_PAPER_FAKE_NEG`（只压伪字）。
# 【#196 修复】删 `_PAPER_NEG` 时把紧邻的 `_PROP_STOP` 一起吞了，首帧全部
# `NameError: _PROP_STOP`。这里原样补回。
_PROP_STOP = {"with", "from", "that", "this", "their", "which", "texture", "stains",
              "surface", "visible", "lines", "slightly", "handheld", "rugged", "large",
              "small", "single", "heavy", "metal", "glossy", "yellowed", "crumpled",
              "folded", "medical", "legal", "transparent", "tempered", "brushed"}
# 【#196 修复】`_PROP_SYN` 同上，被同一次误删带走，`_prop_in_action` 会 NameError。
_PROP_SYN = {
    "radio": ("walkie", "radio", "talkie"),
    "report": ("report", "paper", "document", "sheet", "file"),
    "document": ("document", "paper", "sheet", "contract", "agreement", "file"),
    "sheet": ("sheet", "paper", "page", "report", "document"),
    "paper": ("paper", "sheet", "page", "document", "report"),
    "phone": ("phone", "screen", "tablet", "mobile"),
    "tablet": ("tablet", "screen", "pad", "phone"),
    "door": ("door", "glass", "cabin", "gate"),
}


def _prop_in_action(brief: str, low: str) -> bool:
    """道具是不是这一镜的行动主体（出现在 blocking / subject_action 里）。"""
    for k in re.findall(r"[a-z]{4,}", str(brief or "").lower()):
        if k in _PROP_STOP:
            continue
        if k in low:
            return True
        if any(s in low for s in _PROP_SYN.get(k, ())):
            return True
    return False


def _prop_brief(db, shot: Shot, limit: int = 2) -> list[str]:
    """道具的英文外观短句：取 `props.prompt_json.subject` 的首段。

    `PROP_SHORT_EN` 只覆盖项目 2/6 的五个道具，项目 7 的「DNA 报告单」「对讲机」
    「无赔偿免责协议」都不在里面，所以真名要靠库里 prompt_json 的 subject 反查。
    """
    try:
        from ..db import Prop
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
        names = [str(x).strip() for x in names if str(x).strip()]
        if not names:
            return []
        # 【#295】"挂了但没用上"的道具不该进外观短句：s22 的动作只是"抽出半截芯片"，
        # 工牌是贯穿道具（挂在 props_json 上），短句照旧进提示词 → 手上多出一张
        # 写着"工牌"的卡片，看起来像凭空长出来的道具。只在多道具镜里做这个过滤。
        if len(names) >= 2:
            _blob = _action_blob(shot) or ""
            _hero = [n for n in names if n in _blob]
            if _hero:
                names = _hero
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by_name = {p.name: p for p in rows}
        out: list[str] = []
        for n in names[:limit]:
            p = by_name.get(n)
            subj = ""
            if p is not None:
                try:
                    subj = str(json.loads(p.prompt_json or "{}").get("subject") or "")
                except Exception:
                    subj = ""
            subj = subj.split(",")[0].strip()
            # 【#196】书册类原来禁止写字（"plain unmarked cover"），是配合程序贴封面标题的。
            # 贴字下线后反过来：书名交给模型写（`_text_clause` 会给中文原文），
            # 透视由模型自己算，不会再出现"横在那里"的错位。
            out.append(subj or PROP_SHORT_EN.get(n, "") or "")
        return [x for x in out if x]
    except Exception:
        return []


def _paper_prop(db, shot: Shot) -> list[str]:
    """这一镜是否"以纸面/屏幕为主体之一"，返回命中的道具英文短句（可能为空）。"""
    try:
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
    except Exception:
        names = []
    briefs = _prop_brief(db, shot, limit=4)
    hit: list[str] = []
    for i, b in enumerate(briefs):
        zh = names[i] if i < len(names) else ""
        if _PAPER_EN_RE.search(b) or any(k in str(zh) for k in _PAPER_CN_KEYS):
            hit.append(b)
    return hit


def _drop_unused_props(db, shot: Shot, prompt: str) -> tuple[str, list[str]]:
    """特写/近景里把"这一镜根本没用到的道具"从提示词里摘掉。

    【2026-12-08 现场（项目 7 s22）】掐喉特写的提示词里挂着
    "a yellowed medical report sheet with a crumpled texture and water stains" ——
    `props_json` 记的是**本集道具并集**，不是这一镜真正上手的道具。特写里凭空多
    一张纸，模型为了把它装进画面就会把镜头拉开、再补一组"拿着纸的场景"，这正是
    用户说的"背景凭空加元素"。判定复用 `_prop_in_action`：道具名没出现在
    blocking / subject_action 里就整段删掉，只对特写/近景生效（中全景里道具
    可能只是摆在环境里，blocking 不一定点名）。
    """
    try:
        act = " ".join([str(getattr(shot, "blocking", "") or ""),
                        str(getattr(shot, "subject_action", "") or ""),
                        str(getattr(shot, "beat", "") or "")]).lower()
    except Exception:
        act = ""
    removed: list[str] = []
    for b in _prop_brief(db, shot, limit=4):
        if _prop_in_action(b, act):
            continue
        segs = [s.strip() for s in (prompt or "").split(",") if s.strip()]
        keys = [w for w in re.findall(r"[a-z]{4,}", b.lower()) if w not in _PROP_STOP]
        out: list[str] = []
        for s in segs:
            low = s.lower()
            hit = b.lower() in low or sum(1 for k in keys if k in low) >= 2
            if hit and any(k in low for k in ("paper", "sheet", "report", "document",
                                              "form", "contract", "phone", "tablet",
                                              "screen", "radio", "walkie")):
                continue
            out.append(s)
        prompt = ", ".join(out)
        removed.append(b)
    return prompt, removed


def _in_project(project_id: int, path) -> bool:
    """参考图是否属于本项目的目录（#184）。

    现场：用户反馈"新建的 P8 资产库没被用上，反而用了以前项目的图"。
    数据层并没有跨项目串（资产表都带 project_id），但**参考图路径这一层没有任何
    归属校验**——`ref_overrides_json` 的历史值、`Scene.anchor_path` 的遗留指向、
    手动指定过的路径，只要文件还在就会被直接喂进编码器。清库只清数据不清目录时，
    旧项目的图就成了"幽灵参考图"：画面画风、人物长相全按旧项目走。
    这里统一硬拦：路径必须落在 `data/projects/<pid>/` 下，否则丢弃并报出来。
    """
    try:
        p = Path(str(path or ""))
        # 库里存的多是相对 backend/ 的路径（`data/projects/8/assets/...`），
        # 必须按 BASE_DIR 解析，不能按进程 cwd —— 否则换个启动目录就会把
        # 本项目的图当成"跨项目"全部拦掉。
        if not p.is_absolute():
            p = BASE_DIR / p
        p = p.resolve()
        root = (BASE_DIR / "data" / "projects" / str(project_id)).resolve()
        p.relative_to(root)
        return p.exists()
    except Exception:
        return False


def _keep_project_refs(project_id: int, paths, where: str = "") -> list[str]:
    """过滤掉不属于本项目的参考图，并打印被拦下的路径。"""
    out: list[str] = []
    for p in paths or []:
        if not p:
            continue
        if _in_project(project_id, p):
            out.append(str(p))
        else:
            print(f"[#184] 拦下跨项目参考图（{where}）：{p}", flush=True)
    return out


def _prop_anchor(db, shot: Shot, save_root: Path) -> str | None:
    """取镜头里**第一个有资产图的道具**，裁成主体方形，供 IPA 槽使用。

    2026-12-06 用户质问：「资产里已经生成了角色所有细节，为什么没直接当参考图？」
    查下来道具是最彻底的一条 —— `shot_service` 里**从来没有引用过 props 的任何一张图**，
    只有 `_prop_tokens_for()` 往提示词里塞英文文本（"blank system list with red pen circle"）。
    道具设计图躺在资产库里，对分镜生成零贡献。

    道具设计图和场景设计图一样是**多面板版式**（主视图 + 材质特写 + 色卡 + 尺寸线），
    整张喂 IPA 会重演"学走版式"的老问题，所以这里先裁出中心主体区。
    扁平纸面道具（名单/车票）整张就是主图，裁松一点；立体器物（笔/刀/镜）主体在中央。
    """
    try:
        from ..db import Prop, AssetImage
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
        names = [str(x).strip() for x in names if str(x).strip()]
        if not names:
            return None
        props = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by_name = {p.name: p for p in props}
        # 顺序很关键：props_json 里第一个道具往往只是"场景里有的东西"，
        # 真正的主体写在提示词里（s1 = "the hand grips the ballpoint pen tightly"）。
        # 所以按"英文短名在提示词里是否出现、出现得多靠后"重排，命中的当参考图。
        _plow = f"{shot.image_prompt or ''} {shot.subject_action or ''}".lower()
        _scored = []
        for _n in names:
            _p = by_name.get(_n)
            _subj = ""
            if _p is not None:
                try:
                    _subj = (json.loads(_p.prompt_json or "{}").get("subject") or "").lower()
                except Exception:
                    _subj = ""
            _pos = _plow.find(PROP_SHORT_EN.get(_n, "").lower()) if PROP_SHORT_EN.get(_n) else -1
            if _pos < 0 and _subj:
                _pos = _plow.find(_subj.split(",")[0].strip())
            # 【#293】中文道具名出现在中文动作句里 = 最强信号，排到最前。
            # 否则英文外观串会串门（s22「掏芯片」的提示词里挂着角色的
            # "metal ID badge clipped to pocket"，工牌因此抢了芯片的参考图位置，
            # 出图是手里一枚工牌、芯片没影）。props_json 的顺序本身没有语义。
            _zh = str(getattr(shot, "subject_action", "") or "")
            _zh_hit = bool(_n and _n in _zh)
            _scored.append((0 if _zh_hit else (1 if _pos >= 0 else 2),
                            _pos if _pos >= 0 else 10 ** 6, _n))
        names = [x[2] for x in sorted(_scored)]
        rows = db.scalars(select(AssetImage).where(
            AssetImage.project_id == shot.project_id,
            AssetImage.kind == "prop").order_by(AssetImage.id.desc())).all()
        pick, pick_whole = None, False
        for n in names:
            p = by_name.get(n)
            if not p:
                continue
            # 【#422】手动锚点优先：设过锚点的道具直接用那张图（整张当参考，不裁中心）
            _anc = str(getattr(p, "anchor_path", "") or "")
            if _anc and Path(_anc).is_file() and _in_project(shot.project_id, _anc):
                pick, pick_whole = _anc, True
                break
            plain_hit = board_hit = None
            for r in rows:
                try:
                    meta = json.loads(r.meta_json or "{}")
                except Exception:
                    meta = {}
                if int(meta.get("entity_id") or 0) != int(p.id):
                    continue
                if not (r.file_path and _in_project(shot.project_id, r.file_path)):
                    continue
                # 纯净主视单图优先（同一次生成里最新的一份）；整张设计板只作兜底，
                # 因为它是拼版：多格 + 中文信息栏，喂给 IPAdapter 会把格线和字一起带进画面。
                if meta.get("plain_view"):
                    if plain_hit is None:
                        plain_hit = r.file_path
                elif board_hit is None:
                    board_hit = r.file_path
            pick = plain_hit or board_hit
            pick_whole = bool(plain_hit)
            if pick:
                break
        if not pick:
            return None
        from ..style_presets import is_flat_prop
        p_obj = by_name.get(names[0]) if names else None
        flat = False
        if p_obj is not None:
            try:
                slots = json.loads(p_obj.prompt_json or "{}")
            except Exception:
                slots = {}
            flat = is_flat_prop(slots.get("subject", ""), slots.get("details", ""), p_obj.name)
        return _prop_main_crop(pick, save_root, flat=flat, whole=pick_whole)
    except Exception:
        return None


def _prop_main_crop(ref: str, save_root: Path, flat: bool = False, size: int = 640,
                    whole: bool = False) -> str:
    """把道具资产图裁成主体方形（缓存）。

    `whole=True` 用于**纯净单图**（道具设计板的主视格原图）：这种图本来就只有一件道具，
    整图等比塞进方形即可。绝不能走中心裁——道具板的中心裁切会把一件摆件切成半截，
    这是"资产图在分镜里用不上"的直接原因之一。
    """
    try:
        from PIL import Image as PImage
        src = Path(ref)
        st = src.stat()
        import hashlib
        key = hashlib.md5(f"prop|{src.resolve()}|{st.st_mtime_ns}|{st.st_size}|{flat}|{whole}"
                          .encode("utf-8")).hexdigest()[:16]
        out = save_root.parent / "tmp_ref" / f"propmain_{key}.png"
        if out.exists():
            return str(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        im = PImage.open(src).convert("RGB")
        w, h = im.size
        if whole:
            im.thumbnail((size, size), PImage.LANCZOS)
            canvas = PImage.new("RGB", (size, size), (250, 248, 243))
            canvas.paste(im, ((size - im.width) // 2, (size - im.height) // 2))
            canvas.save(out)
            return str(out)
        side = int(min(w, h) * (0.86 if flat else 0.62))
        cx, cy = w // 2, int(h * (0.46 if flat else 0.44))
        box = (max(0, cx - side // 2), max(0, cy - side // 2),
               min(w, cx + side // 2), min(h, cy + side // 2))
        im = im.crop(box).resize((size, size), PImage.LANCZOS)
        im.save(out)
        return str(out)
    except Exception:
        return ref


_FACEFUL = ("face", "eyes", "eye ", "pupils", "expression", "mouth", "gaze",
            "stare", "glare", "tear", "portrait", "smile", "frown")


def _closeup_no_face(shot: Shot, text: str) -> bool:
    """这一镜是不是"特写/近景、但画面主体不是脸"（手握笔、笔尖压纸、票面之类）。

    【为什么单独抽出来】判定最早只认 `"hand" in prompt`，而 s1 的动作词是
    "the pen tip presses hard against the paper"——一个字没提 hand，于是照样
    注入了 hair / face 锚词，Qwen 把"笔尖特写"画成"坐姿全身少年"。
    现在放宽到"凡特写/近景、且不带面部动作词"，全部按"无脸"处理。
    同一判定被 `_look_tokens`（锚词取舍）和 `_qwen_frame`（是否传参考脸）共用，
    两边必须一致：一边按无脸裁锚词、另一边却把脸参考图塞进去，就是把模型往两个方向拽。
    """
    low = (text or "").lower()
    size = str(getattr(shot, "shot_size", "") or "")
    close = any(k in size for k in ("特写", "近景", "close", "detail"))
    # 【#239】只按"特写且没有面部动作词"判无脸，误伤太狠：P11 s1 是**林晚躲闪的特写**，
    # 只因动作句里没写 face/eyes，就被当成"手握笔"那类物件特写 → hair/face 锚词全被裁掉，
    # 生成的脸只能靠底模先验（用户看到的就是"和资产完全不像"）。
    # 而且原来的 `"hand" in low` 连 "handrail"（扶手）都算命中，特写镜几乎必中。
    # 现在的口径：只有"景别近 + 画面主体确实是手/物件"才算无脸；
    # 人物特写一律保留五官锚词。
    _obj = re.search(r"\b(hands?|fingers?|palm|wrist|pen|key object|ticket|receipt|"
                     r"newspaper|paper|document|phone|screen|cup|glass|badge|button)\b", low)
    # 【#295】中文动作里明确写到"脸/目光/表情"时，这镜**不是**无脸镜。
    # 现场：s14（周城松手、目光死死盯着裂开的信封）被 `props 信封 + 特写` 判成物件镜，
    # 于是脸锁参考图被撤、NAG 按物件抬高，出来的脸完全不是资产里那个人。
    # 英文提示词里的 gaze 往往在翻译时被压掉，所以这里回查中文原文。
    try:
        _zh = str(getattr(shot, "subject_action", "") or "") + str(getattr(shot, "action", "") or "")
    except Exception:
        _zh = ""
    if _zh and any(k in _zh for k in ("脸", "面部", "表情", "嘴角", "目光", "眼神", "眼眶",
                                      "瞪", "脸色", "眼里")):
        return False
    try:
        _props = json.loads(getattr(shot, "props_json", "") or "[]") \
            if isinstance(getattr(shot, "props_json", ""), str) else (getattr(shot, "props_json", "") or [])
    except Exception:
        _props = []
    return bool(close and (_obj or _props) and not any(k in low for k in _FACEFUL))


VIEW_INDEX_NAME = "_view_index.json"


def _assets_dir_of(path_str: str) -> Path | None:
    """从资产图路径反推项目的 assets 目录（`.../projects/<pid>/assets/xxx.png`）。"""
    try:
        p = Path(path_str)
    except Exception:
        return None
    return p.parent if p.parent.name == "assets" else None


def _view_index_read(dir_: Path) -> dict:
    """`_view_index.json`：{角色id: {front, side, back, sheet, face}}，值存文件名。

    【为什么要有这个文件】立绘和三视图的原子出图（`p23_view_front_00001_.png`）文件名里
    **没有版本 hash**——hash 只打进了拼版/特写（`p23_portrait55_face_1666678432.png`）。
    原来 `_outfit_ref_for` 靠 hash 反查同版立绘，在 P23 这类项目上必然查不到，
    于是"全身立绘进参考"的功能静默失效，服装置换全靠文字猜。生成时把"谁的正视图是
    哪张"记下来，是唯一稳的关联方式。
    """
    fp = dir_ / VIEW_INDEX_NAME
    try:
        d = json.loads(fp.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _view_index_write(dir_: Path, eid, front: str, side: str, back: str,
                      sheet: str, face: str) -> None:
    if eid is None:
        return
    try:
        d = _view_index_read(dir_)
        # 【B3-②】合并而不是整条覆盖：left 是事后单独补的一张，重出三视图时不能把它冲掉
        ent = d.get(str(int(eid))) or {}
        ent.update({"front": Path(front).name, "side": Path(side).name,
                    "back": Path(back).name, "sheet": Path(sheet).name,
                    "face": Path(face).name})
        d[str(int(eid))] = ent
        (dir_ / VIEW_INDEX_NAME).write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        print(f"[outfit] 写 {VIEW_INDEX_NAME} 失败（不阻断）：{e}", flush=True)


def _view_index_patch(dir_: Path, eid, **kv) -> None:
    """给已有的角色条目补格子（不重写 front/side/back/sheet/face）。

    B3-② 左视立绘是**事后单独补**的一张，不经过三视图拼版，所以不能用
    `_view_index_write`（它要求同时给齐 front/side/back）。这里只合并传入的键：
    `_view_index_patch(assets, 78, left="p29_view_left_00002_.png")`。
    """
    if eid is None:
        return
    try:
        d = _view_index_read(dir_)
        ent = d.get(str(int(eid))) or {}
        for k, v in kv.items():
            if v:
                ent[k] = str(v)
        d[str(int(eid))] = ent
        (dir_ / VIEW_INDEX_NAME).write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        print(f"[B3] 补写 {VIEW_INDEX_NAME} 失败（不阻断）：{e}", flush=True)


def _is_single_standing(cand: Path) -> bool:
    """竖版单人立绘判据：竖构图、宽度不超过 900（整张设计板 2520/1480 宽一律排除）。

    原判据是 `w < 600`，而三视图的单视角出图是 **640×960** —— 正好被自己排除，
    "全身立绘"这条支路在 640 档项目里从来没有生效过。
    """
    try:
        from PIL import Image
        with Image.open(cand) as im:
            w, h = im.size
    except Exception:
        return False
    return w <= 900 and h > w * 1.1


def _outfit_ref_for(face_path: str) -> str | None:
    """从脸锁图反查**同一个角色的正面全身立绘**（三视图的「正面」那一格）。

    三级取法，越靠前越可信：
    1. `_view_index.json`：生成三视图时记下的 eid → front 映射（唯一精确关系）；
    2. 旧命名约定：`p7_portrait5_face_<ver>.png` ↔ `p7_board_front_<ver>.png`（同版 hash）；
    3. mtime 兜底：同目录 `*view_front*.png` 里取"生成时间最接近、且不晚于脸图"的那张。
       三视图是「正/侧/背 → 拼版+特写」按顺序出的，正面图总在这张脸图之前几分钟内，
       而下一个角色的正面图在这张脸之后 —— 所以"最近的前一张"就是同一个人的。

    只收竖版单人立绘（`_is_single_standing`）：整张设计板喂进参考会让模型连版式、
    箭头、色卡一起学走。
    """
    p = Path(face_path)
    d = _assets_dir_of(str(p)) or p.parent

    # ① 索引
    idx = _view_index_read(d)
    for rec in idx.values():
        if not isinstance(rec, dict) or rec.get("face") != p.name:
            continue
        f = d / str(rec.get("front") or "")
        if f.is_file() and _is_single_standing(f):
            return str(f)

    # ② 同版 hash
    m = re.search(r"_(\d{5,})(?=\.png$)", p.name, re.I)
    if m:
        for cand in sorted(d.glob(f"*front*{m.group(1)}*.png")):
            if cand != p and _is_single_standing(cand):
                return str(cand)

    # ③ mtime 兜底
    try:
        ft = p.stat().st_mtime
    except Exception:
        return None
    best, best_gap = None, 20 * 60
    for cand in d.glob("*view_front*.png"):
        try:
            gap = ft - cand.stat().st_mtime
        except Exception:
            continue
        if 0 <= gap < best_gap and _is_single_standing(cand):
            best, best_gap = cand, gap
    return str(best) if best else None


_WIDE_SIZES = ("全景", "远景", "wide", "establish", "long shot", "full shot")
_ERA_ANCIENT_HINT = ("古", "仙", "宗门", "王朝", "江湖", "宫", "侠")


def _outfit_choice(db, shot: Shot, name: str) -> str:
    """本镜给"这个人"用的**换装参考**：镜头级手动指定 > 角色默认全身立绘 > 无。

    手动指定复用 `ref_overrides_json[角色名]`（溯源窗口点一下就写这里），
    所以"同一场戏换装"只要在那一镜点一张服装图，不必改角色资产。
    """
    ov = _ref_overrides(shot).get(name)
    if ov and Path(ov).exists():
        return ov
    try:
        from ..db import Character
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id, Character.name == name)).first()
        if c is None:
            return ""
        lock = getattr(c, "face_lock_path", "") or ""
        if lock and Path(lock).exists():
            return _outfit_ref_for(lock) or ""
        return _latest_front_board(db, c.id) or ""
    except Exception:
        return ""


_PERSON_WORDS = ("passenger", "commuter", "rider", "driver", "conductor", "guard",
                 "officer", "man", "woman", "boy", "girl", "person", "people", "figure")


def _name_en_map(db, project_id: int) -> dict[str, list[str]]:
    """中文角色名 → 英文名/称谓（`prompt_json.name_en` + 内置拼音表）。

    拆解层写 blocking 用英文名（`passenger at frame center`），而 characters_json
    存中文名。没有这层映射，就分不清"画面中心这个人是谁"，参考图只能按数组顺序
    瞎取（项目 7 s16 因此画成了林默举着乘客的协议）。
    """
    out: dict[str, list[str]] = {}
    try:
        rows = db.query(Character).filter(Character.project_id == project_id).all()
    except Exception:
        return out
    for r in rows:
        vals = [str(x).lower() for x in _NAME_ALIAS.get(r.name, ())]
        try:
            pj = json.loads(r.prompt_json or "{}")
        except Exception:
            pj = {}
        ne = str(pj.get("name_en") or "").strip().lower()
        if ne:
            vals.append(ne)
        if vals:
            out[r.name] = vals
    return out


def _lead_by_blocking(db, shot: Shot, names: list[str]) -> str:
    """从 blocking 里判定"画面主体是谁"，用于参考图挑人。

    【为什么需要】多人镜的参考图只够喂一个人（喂两套会出宫格）。原来按
    `characters_json` 顺序取第一个，但顺序是拆解层随手排的：项目 7 s16 的
    blocking 明写 `passenger at frame center, holding yellow report`，
    characters 却是 `["林默","乘客"]` → 参考图喂了林默，画出来就是林默在拿纸，
    而这一镜该是乘客举着协议。

    【只认"整个人在画面中心"】必须排除 `passenger's hand at frame center` 这种
    局部特写：掐喉镜（s22/s26/s27）blocking 都写成"乘客的手在中心"，但画面里
    露脸的是被掐的林默，把主体判成乘客反而会画错人。
    """
    if len(names) < 2:
        return names[0] if names else ""
    blk = (getattr(shot, "blocking", "") or "").lower()
    try:
        al = _project_aliases(db, shot.project_id)
    except Exception:
        al = {}
    nem = _name_en_map(db, shot.project_id)
    for m in re.finditer(
            r"([a-z][a-z .\-]{1,24}?)(?:'s)?\s*(hand|hands|fingers|finger|head|face|eyes)?"
            r"\s*at (?:the )?(?:frame |picture |image )?center", blk):
        who, part = m.group(1).strip(), (m.group(2) or "")
        if part in ("hand", "hands", "fingers", "finger", "head", "face", "eyes"):
            continue
        for nm in names:
            alis = [nm.lower()] + [str(a).lower() for a in (al.get(nm) or [])] \
                + [x for x in nem.get(nm, [])]
            if any(a and a in who for a in alis):
                return nm
    return names[0]


def _face_ref_paths(db, shot: Shot, limit: int = 6, lead: str = "") -> list[str]:
    """本镜出场角色的参考图：**每人两张** —— 面部特写 + 同版正面全身立绘。

    用户反复问的那句"资产里已经生成了角色的所有细节，为什么没直接作为参考图"
    在这里落地：首帧不再只靠 hair/face 的文字锚词让模型自由发挥——Qwen 2.1 的
    文本编码器支持参考图（`TextEncodeQwenImage21.images`，参考图会被编码进序列）。

    【2026-12-08 补第二张：立绘】原来只传一张 `face_lock`（面部特写裁图），
    结果脸对了、**衣服全靠文字猜**：项目 7 s2 里角色穿的成了另一套，用户当场说
    "并没有锚定在资产设计图上，而是锚定在单图上"。设计板里本来就有一张
    381×832 的正面全身（`p7_board_front_<ver>.png`），与脸锁图同版本，
    一起喂进去才能同时定"长什么样"和"穿什么"。
    顺序固定为 [脸, 立绘]：`_qwen_frame` 里的提示词按这个顺序解释两张图。
    """
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")]
    except Exception:
        return []
    names = [x for x in names if x]
    if lead and lead in names:
        names = [lead] + [x for x in names if x != lead]
    out: list[str] = []
    for nm in names:
        if not nm:
            continue
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id, Character.name == nm)).first()
        if c is None:
            continue
        face = c.face_lock_path or ""
        if face and Path(face).exists():
            out.append(face)
            body = _outfit_ref_for(face)
            if body:
                out.append(body)
        else:
            # 【2026-12-08】没有脸锁 ≠ 没有资产图。老项目/手动建的角色常常只生成了
            # 设计板没钉脸锁，原来这里直接 continue → 该角色在分镜里一张参考都没有，
            # 全靠文字锚词自由发挥（用户投诉"资产库的图没进分镜"的一半来源）。
            # 回退到同版正面立绘：脸占比小但仍能定发型/服装/配色/体型。
            body = _latest_front_board(db, c.id)
            if body:
                out.append(body)
        if len(out) >= limit:
            break
    return _keep_project_refs(shot.project_id, out[:limit], "角色")


def _multi_face_refs(db, shot: Shot, max_people: int = 3) -> list[str]:
    """多人镜：**每个角色各一张脸**，而不是只喂第一个人（#184）。

    【为什么以前只喂一个人】`_qwen_frame` 里多人镜先用 `_face_ref_paths(limit=2)`
    兜底，而单人就是"脸 + 立绘"两张 —— 第一个角色就把额度吃满，第二个人从头到尾
    没有任何参考图，只能靠文字锚词自由生成。用户看到的"小角色一到分镜就变脸、
    画风跟资产库不是一套"，根因就在这里。

    【为什么不喂立绘】历史结论（2026-12-08）：两张全身立绘同时进 Qwen 文本编码器，
    模型会把它们当成"多图对照任务"，直接输出 2×3 宫格拼贴（连 `_PANEL_NEG` 都压不住）。
    脸裁图信息量小、不带版式，每人一张是安全上限；≤3 人，超出只取前 3（前景优先由
    `lead` 排序保证）。
    """
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")]
    except Exception:
        return []
    names = [x for x in names if x][:max_people]
    out: list[str] = []
    for nm in names:
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id, Character.name == nm)).first()
        if c is None:
            print(f"[#184] 多人镜参考：角色「{nm}」在本项目资产库里不存在，跳过", flush=True)
            continue
        face = c.face_lock_path or ""
        if face and Path(face).exists():
            out.append(face)
            continue
        body = _latest_front_board(db, c.id)
        if body:
            out.append(body)
        else:
            print(f"[#184] 多人镜参考：角色「{nm}」既无脸锁也无立绘", flush=True)
    return _keep_project_refs(shot.project_id, out, "多人镜")


def _person_at_center(db, shot: Shot) -> bool:
    """blocking 里"画面中心"的主语是不是一个角色（而不是道具/屏幕）。

    【为什么需要】`_closeup_no_face` 只看"特写/近景 + 无面部词"，项目 7 有 15 镜命中，
    但其中 s16 的 blocking 是 `passenger at frame center, holding yellow report`
    —— 画面中心明明站着乘客，只是提示词没写 face 词。若按"物件镜"喂道具图，
    这一镜会退化成"一张纸的特写"，人整个丢掉。必须再问一遍 blocking。
    """
    blk = (getattr(shot, "blocking", "") or "").lower()
    if "center" not in blk:
        return False
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]") if str(x).strip()]
    except Exception:
        names = []
    if not names:
        return False
    try:
        al = _project_aliases(db, shot.project_id)
    except Exception:
        al = {}
    nem = _name_en_map(db, shot.project_id)
    for m in re.finditer(
            r"([a-z][a-z .\-]{1,24}?)(?:'s)?\s*(hand|hands|fingers|finger|head|face|eyes)?"
            r"\s*at (?:the )?(?:frame |picture |image )?center", blk):
        who, part = m.group(1).strip(), (m.group(2) or "")
        if part in ("hand", "hands", "fingers", "finger", "head", "face", "eyes"):
            continue
        # ① 命中角色别名表 / 英文名 → 就是这个人
        for nm in names:
            alis = [nm.lower()] + [str(a).lower() for a in (al.get(nm) or [])] + nem.get(nm, [])
            if any(a and a in who for a in alis):
                return True
        # ② 命中"人物称谓"词表 → 也算有人在画面中心。
        # 项目 7 的 blocking 写的是 `passenger at frame center`，而别名表里"乘客"
        # 存的是一串外观词（hair cut / sides charcoal），对不上名字，所以要有这一层。
        if any(w in who for w in _PERSON_WORDS):
            return True
    return False


def _latest_front_board(db, cid: int) -> str | None:
    """角色最新一版正面全身立绘（竖版单人，`*front*.png`）。

    【2026-12-10 修 ①】原来这里写的是 `getattr(r, "path", "")` —— `AssetImage` 的列名
    是 `file_path`，没有 `path` 属性，所以本函数**一直返回 None**。
    【2026-12-10 修 ②】光改列名还不够：compose 拼角色板时拆出来的立绘
    （`p8_board_front_<ver>.png`）**根本不写 asset_images 表**，表里只有
    `p8_portrait7_board_*.png`（整板 1480 宽）和 `p8_portrait7_face_*.png`，
    两条都过不了"含 front + 竖版单人"的筛子 —— 函数照样恒为 None。
    所以先按版本号从脸锁反查同版正面立绘（`_outfit_ref_for`），再走表里旧命名兜底。
    """
    from ..db import AssetImage
    pid = None
    try:
        c = db.get(Character, cid)
        if c is not None:
            pid = c.project_id
            lock = getattr(c, "face_lock_path", "") or ""
            if lock and _in_project(pid, lock):
                p = _outfit_ref_for(lock)
                if p and _in_project(pid, p):
                    return p
    except Exception:
        pid = None
    try:
        rows = db.scalars(select(AssetImage).where(
            AssetImage.character_id == cid).order_by(AssetImage.id.desc()).limit(40)).all()
    except Exception:
        return None
    for r in rows:
        p = getattr(r, "file_path", "") or ""
        if not p or "front" not in Path(p).name.lower():
            continue
        if pid is not None and not _in_project(pid, p):
            continue
        if not Path(p).exists():
            continue
        try:
            from PIL import Image
            with Image.open(p) as im:
                w, h = im.size
        except Exception:
            continue
        if w < 600 and h > 600:
            return p
    return None


_CLOSE_APPAREL = ("shirt", "jacket", "coat", "suit", "tie", "uniform", "sleeve",
                  "glove", "belt", "scarf", "cap", "hat")
_CLOSE_DROP = ("male", "female", "man,", "woman", "boy", "girl", "person", "people", "hair",
               "cut", "skin", "beard", "scar", "eyebrow", "eyes", "eye", "iris", "face",
               "cheek", "jaw", "lips", "mouth", "expression", "smile", "frown", "tall", "slim",
               # 下装/鞋必须一起摘掉：瘦身第一版留下了 "black trousers, non-slip driving
               # shoes"，Qwen 为了把裤子和鞋画出来，老老实实又画了一个蹲着的全身
               # （`p6_s1_first_00025`）。特写里只该有"袖口"，腰以下一律不给。
               "trousers", "pants", "skirt", "dress", "shoe", "boot")
_CLOSE_SCENE = ("interior with", "rearview", "mirror", "seats", "seat ", "seat,", "handrail",
                "aisle", "ceiling", "floor", "cabin", "window", "two people in frame",
                "only two people in frame", "only three people in frame",
                "no other characters", "clear gaps between them", "left", "right")


_CLOSE_LOWER = ("trousers", "pants", "skirt", "dress", "shoe", "boot", "sock")


def _strip_lower(seg: str) -> str:
    """服装段内部摘掉腰以下（"shirt+white tie+khaki trousers" → "shirt+white tie"）。

    特写里只要袖口/领口，裤子和鞋一旦留在提示词里，模型就会为了把它们画出来
    重新拉开成全身（`_CLOSE_DROP` 里已记过这个坑），但 `_CLOSE_APPAREL` 命中
    "shirt" 时整段是保留下来的，下装就跟着漏进去。
    """
    parts = re.split(r"\s*\+\s*", seg or "")
    if len(parts) < 2:
        return seg
    keep = [p for p in parts if not any(k in p.lower() for k in _CLOSE_LOWER)]
    return " + ".join(keep) if keep else seg


def _tighten_closeup(prompt: str) -> str:
    """物件/手特写镜的提示词瘦身：把"人物叙述 + 场景大词"摘掉，只留物件与光。

    【为什么必须瘦身，而不是再加一句 close-up】实测三轮（`p6_s1_first_00022/23`
    以及手工瘦身版 `00024`）：
      - 只在句尾追加 "extreme close-up …" → 完全无效，仍是坐姿全身；
      - 把紧构图句插到风格词之后（更靠前）→ 依然全身，画面里还多出一支巨型钢笔；
      - 把 "male, messy black short cut, … black trousers, non-slip driving shoes,
        bus interior with seats, rearview mirror" 这些**人物/环境大词整串删掉**、
        只留"手 + 笔 + 纸 + 布光" → 一次就对（`00024`：手占满画面、笔尖压纸）。
    结论：Qwen 对"特写"这类构图约束的服从度，远不如"根本不给它画全身的理由"。
    """
    parts = [p.strip() for p in (prompt or "").split(",") if p.strip()]
    style: list[str] = []
    body: list[str] = []
    bg_done = False
    for i, p in enumerate(parts):
        low = p.lower()
        if i < 2 and any(k in low for k in ("anime", "cel shading", "style", "3d", "render")):
            style.append(p)
            continue
        if any(k in low for k in _CLOSE_APPAREL):
            body.append(_strip_lower(p))
            continue
        if any(k in low for k in _CLOSE_DROP):
            continue
        if any(k in low for k in _CLOSE_SCENE):
            if not bg_done:
                body.append("blurred dark background")
                bg_done = True
            continue
        body.append(p)
    return ", ".join(style + body)


def _insert_comp(prompt: str, comp: str) -> str:
    """把构图句插到画风词之后（Qwen 里越靠前越管构图，但不能顶掉画风词）。

    原来这段 "3-tone cel shading," 定点插入的写法在 `_qwen_frame` 里复制了三份，
    2026-12-08 抽出来，特写/脸特写/全景三条分支共用。
    """
    if "3-tone cel shading," in (prompt or ""):
        return prompt.replace("3-tone cel shading,", "3-tone cel shading, " + comp + ",", 1)
    return comp + ", " + (prompt or "")


_FACE_VISUAL_Q = (
    "Look at the anime face in this picture and answer with ONE json object only, no prose:\n"
    '{"eye": "eye size+shape, e.g. large round / narrow almond", "iris": "iris color", '
    '"brow": "eyebrow thickness+shape", "bangs": "bang style, e.g. straight blunt/shorter parted", '
    '"face": "face outline, e.g. soft oval / square jaw", "mouth": "mouth size+shape"}'
)


def _vl_face_visual(path: str, timeout: float = 60.0) -> str:
    """让本地 VL 看一眼角色的脸锁图，写出「五官描述」（眼睛/眉/刘海/脸型/嘴）。

    【为什么必须看图，而不是照抄槽位】P10 的 `face` 槽只有 "oval face, pale skin,
    small mole under left eye" —— 一个眼睛都没有。分镜首帧于是按底模先验画一张
    通用动漫脸（细长眼、尖下巴），与资产板上"大圆眼 + 齐刘海 + 圆润脸"完全是两个人
    （用户反复投诉的那条）。实测把看图得出的 "large round eyes, thin eyebrows,
    slight oval face, straight bangs, small straight mouth" 写进提示词前段后，
    同一 seed 出的脸立刻回到资产板上那张脸。
    """
    try:
        import base64
        import httpx
        from ..config import OLLAMA_URL
        b64 = base64.b64encode(Path(path).read_bytes()).decode()
        payload = {"model": (app_settings.get("server", "qc_model") or "").strip()
                            or "qwen3-vl:2b",
                   "stream": False, "think": False, "format": "json",
                   "messages": [{"role": "user", "content": _FACE_VISUAL_Q,
                                 "images": [b64]}],
                   "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 400}}
        pick: dict = {}
        with httpx.Client(timeout=timeout) as c:
            for _try in range(2):     # 2b 级模型写崩小 JSON 的概率约 20%，重发一次即可
                r = c.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=payload)
                r.raise_for_status()
                msg = (r.json() or {}).get("message") or {}
                # 这个 2b 模型即使 format=json 也会先把推理写进 thinking，content 常被
                # done_reason=length 截成半句 JSON（实测 {"eye": "large round", "iris": "dark", "brow":
                # 就断了）。所以 content 优先、thinking 兜底，两边都按 "key": "value" 抠。
                import re as _re
                for src in ((msg.get("content") or ""), (msg.get("thinking") or "")):
                    for k, v in _re.findall(
                            r'"(eye|iris|brow|bangs|face|mouth)"\s*[:：]\s*"([^"\n]{2,40})"',
                            src or "", _re.I):
                        pick.setdefault(k.lower(), v)
                if not pick:      # 再退一步：不带引号的 key: value
                    for src in ((msg.get("content") or ""), (msg.get("thinking") or "")):
                        for k, v in _re.findall(
                                r'\b(eye|iris|brow|bangs|face|mouth)\b\s*[:：]\s*([^,;.\n"]{2,40})',
                                src or "", _re.I):
                            pick.setdefault(k.lower(), v)
                if pick:
                    break

        def _clean(v: str, drop: tuple[str, ...] = ()) -> str:
            """去掉"eyes are / 泛化定语"，只留描述词本身，避免 "medium eyes eyes"。"""
            t = str(v or "").strip(" .;:,").lower()
            for d in drop:
                if t.startswith(d + " "):
                    t = t[len(d) + 1:]
            for junk in ("are ", "is ", "the ", "her ", "his "):
                if t.startswith(junk):
                    t = t[len(junk):]
            return t.strip(" .;:,")

        eye = _clean(pick.get("eye", ""), ("eyes", "eye"))
        iris = _clean(pick.get("iris", ""), ("iris", "irises"))
        brow = _clean(pick.get("brow", ""), ("eyebrows", "eyebrow", "brows"))
        bangs = _clean(pick.get("bangs", ""), ("bangs", "bang"))
        face = _clean(pick.get("face", ""), ("face",))
        mouth = _clean(pick.get("mouth", ""), ("mouth",))
        out: list[str] = []
        if eye:
            out.append(f"{eye} eyes")
        if iris and iris not in ("dark", "black", "dark", "brown"):
            out.append(f"{iris} irises")
        elif iris:
            out.append(f"{iris} irises")
        if brow:
            out.append(f"{brow} eyebrows")
        if bangs:
            out.append(f"{bangs} bangs")
        if face:
            out.append(f"{face} face")
        if mouth:
            out.append(f"{mouth} mouth")
        txt = ", ".join(out)[:160]
        # 至少要有一句关于眼睛或脸型，否则宁可不注入（防止把胡话写进提示词）
        return txt if any(w in txt for w in ("eye", "face")) else ""
    except Exception as e:
        print(f"[#234] 脸描述失败（跳过）：{e}", flush=True)
        return ""


def _face_marks(slots: dict) -> str:
    """角色固定面部标记：痣 / 疤 / 肤色。跨镜必须每次都写。

    【#295 用户现场】s18 的苏芮左眼下一颗泪痣，s20/s21/s28/s29 全没有；肤色也一镜冷白一镜偏暖。
    痣和疤在 `prompt_json.face` 里，但那一槽会被词数预算挤掉，而且**肤色从来没写进任何槽**
    （只写了 makeup），于是每次渲染色温一变，脸就换一个色。这里把三项抽出来单独成句。
    """
    try:
        face = str((slots or {}).get("face") or "")
        low = face.lower()
        out = []
        m = re.search(r"(small mole under (?:the )?(?:left|right) eye|mole (?:under|below) "
                      r"(?:the )?(?:left|right) eye|small mole[^,]*)", face, re.I)
        if m:
            out.append(m.group(1).strip())
        s = re.search(r"(small scar[^,]*)", face, re.I)
        if s and not any("scar" in x.lower() for x in out):
            out.append(s.group(1).strip())
        # 【P44·2026-12-29】泥点/雀斑这类"脏脸标记"和痣/疤同性质：都是**跨镜识别锚**，
        # 而它们恰好写在 `face` 槽的**最后一段**（"square rounded face, thick straight
        # eyebrows, plain honest features, dirt smudges on both cheeks"），
        # 被词数预算整段砍掉。资产板上两颊有泥、首帧干干净净——用户说的"细节还是有差异"
        # 有一半来自这里。所以和痣/疤一样单独成句，永不参与预算。
        _dirt = re.search(r"((?:dirt|mud|smudge|grime)[^,;]*)", face, re.I)
        if _dirt:
            # 【P44·2026-12-29 二次】只写 "dirt smudges on both cheeks" 时，出图是
            # **几乎看不见的一点脏**——底模把"泥点"理解成"轻微瑕疵"而不是设定。
            # 加 "clearly visible" 是让它变成一条可见的画面事实，不是氛围描述。
            _d = _dirt.group(1).strip()
            if _d and not any(_d.lower() in x.lower() for x in out):
                out.append(f"{_d}, clearly visible")
        _fr = re.search(r"((?:freckles|pockmarks|burn mark|scratch on the cheek)[^,;]*)",
                        face, re.I)
        if _fr:
            _f = _fr.group(1).strip()
            if _f and not any(_f.lower() in x.lower() for x in out):
                out.append(_f)
        # 肤色：从 makeup / appearance 推，缺省给一个中性值，保证全片同一色温词
        # 【P45·2026-12-29】非人形（水鬼/妖/灵体）没有肤色这回事：给"light warm
        # skin tone"会把海灵画成有皮肤的活人。命中非人形且槽位里没写肤色词时直接跳过。
        skin = ""
        make = str((slots or {}).get("makeup") or "").lower()
        for keys, en in (("porcelain", "porcelain skin"), ("fair", "fair skin"),
                         ("warm", "warm skin"), ("tan", "tanned skin"),
                         ("pale", "pale skin")):
            if keys in low or keys in make or keys in str((slots or {}).get("appearance") or "").lower():
                skin = en
                break
        if skin:
            out.append(skin)
        else:
            try:
                from ..beauty import is_nonhuman as _isnh
                _nh = _isnh(slots)
            except Exception:
                _nh = False
            if not _nh:
                out.append("light warm skin tone")
        return ", ".join(x for x in out if x)
    except Exception:
        return ""


_COLOR_WORDS = ("black", "white", "grey", "gray", "brown", "tan", "khaki", "olive",
                "beige", "cream", "navy", "blue", "red", "crimson", "green", "gold",
                "golden", "silver", "purple", "yellow", "orange", "charcoal", "indigo",
                "maroon", "jade", "cyan", "pink")

_HAIR_STYLE_WORDS = ("bun", "topknot", "tied", "braid", "ponytail", "updo", "bob",
                     "short", "long", "shaved", "buzz", "curly", "wavy", "straight",
                     "loose", "parted", "bangs", "fringe", "crew cut", "pigtail")

# 【P44·2026-12-29】"认人用的"标记词：泥点/痣/疤/雀斑/额角碎发/刘海，以及鞋。
# 它们在槽位里几乎总是写在最后一段，而最后一段正是词数预算最先砍掉的那段。
# 这些词少一句，画面就换一个人；代价只有 2–6 词，所以一律绕过预算强行补回。
_MARK_SEG_RE = re.compile(
    r"(dirt|mud|smudge|grime|mole|scar|freckle|pockmark|burn mark|strands?|"
    r"bangs|fringe|parted|侧边碎发)", re.I)
_SHOE_SEG_WORDS = ("sandal", "shoe", "boot", "slipper", "clog", "草鞋", "布鞋")


def _palette_color(slots: dict) -> str:
    """从 `palette` 槽取服装主色（"earth tones/brown" → "brown"）。

    【P44·2026-12-29】服装槽只写形制、不写颜色时（"simple hemp tunic"），
    模型按先验给一件米白麻衣，而资产板是褐色粗麻——同一角色两套衣服色。
    设定里其实有 `palette`，只是从来没进过提示词。
    """
    pal = str((slots or {}).get("palette") or "").lower()
    if not pal:
        return ""
    hits = [c for c in _COLOR_WORDS if c in pal]
    # "black/dark blue" 这类两色，取前两个，去重保序
    out: list[str] = []
    for c in hits:
        if c in ("gray",):
            c = "grey"
        if c not in out:
            out.append(c)
    return " ".join(out[:2])


def _has_any(text: str, words) -> bool:
    low = (text or "").lower()
    return any(w in low for w in words)


def _look_tokens(db, shot: Shot, max_chars: int = 860, subject_text: str = "") -> str:
    """从角色资产的九段式槽位里取「外形锚词」注入镜头提示词。

    2026-12-06 用户现场：资产库里的陈默（浓眉、短脸、灰色工装衬衫）和分镜首帧里的陈默
    （长脸、细平眉、嘴角下垂）**完全不是一个人**。查下来不是 IPA 参考图错（`face3_*`
    裁出来的确实是陈默的脸），而是提示词里**一个外貌词都没有**：
    镜头卡只有 "medium shot, chen mo slams the bar down" 这类动作描述，
    角色长相全靠 IPA（weight 0.5）和底模自己的先验——动漫底模的先验就是
    "标准帅脸"，IPA 0.5 压不住。所以把 hair / clothing 第一段当锚词补进前段提示词。
    只取前两人、每人两个短语：镜头提示词吃 77 token，锚词要给场景/动作留位置。
    """
    try:
        from ..db import Character
        names = json.loads(shot.characters_json or "[]") \
            if isinstance(shot.characters_json, str) else (shot.characters_json or [])
        names = [str(x).strip() for x in names if str(x).strip()]
        if not names:
            return ""
        chars = db.scalars(select(Character).where(
            Character.project_id == shot.project_id)).all()
        by_name = {c.name: c for c in chars}
        bits: list[str] = []
        _girls: list[str] = []
        _ties: list[tuple[int, str]] = []
        for n in names[:2]:
            c = by_name.get(n)
            if not c:
                continue
            try:
                slots = json.loads(c.prompt_json or "{}")
            except Exception:
                slots = {}
            # 【2026-12-07】手部/物件特写不注入 hair / face。
            # s1 是「手握笔特写」，锚词里却塞了 messy black short cut + pale skin，
            # Qwen 读成「半身举笔的少年」，脸还跟资产对不上——用户当场指着图说
            # "分镜里的陈默和资产不是一个脸"。画面里本来就不该有脸，
            # 少给一组五官词，模型就没理由把人画进来；clothing 保留，
            # 手和袖口的颜色仍与资产一致。
            face_hidden = _closeup_no_face(shot, subject_text)
            # 【2026-12-08】全景/远景也只取 clothing，不再塞 hair / face。
            # 现场：项目 7 s2 是「全景·空车厢·车门猛地弹开」，提示词里写的是
            # "wide shot, full spatial layout readable"，可生成结果是一张**占满画面的大头**
            # ——因为外形锚词里塞了整套五官描述，模型必须先满足"这张脸长什么样"，
            # 于是把脸放大到能看清五官的尺寸，"全景"就被扔掉了。
            # 全景里人脸只有几十像素，五官锚词既看不出收益，又会顶掉构图，
            # 只留 clothing 让衣服/配色仍与资产一致即可。
            _size_s = str(getattr(shot, "shot_size", "") or "")
            if any(k in _size_s for k in ("全景", "远景", "wide", "establish")):
                face_hidden = True
            # 多人镜不再取 `face` 槽：五官已经由下面的 VL 脸描述（eyes/brows/bangs/
            # mouth）覆盖，重复一段会把第二个角色的头发/衣服挤出预算
            # （P10 s3 首帧里老陈的"灰白乱发"整段没进提示词，看着像二十几岁）。
            _keys = (("clothing",) if face_hidden else
                     (("hair", "clothing") if len(names) > 1 else ("hair", "face", "clothing")))
            # 【P44·2026-12-29 用户现场】"返修后人物细节还是有差异"。逐段对完资产板，
            # 差的不是脸，是**每个槽位的最后一段**，而它们正是这个角色最好认的东西：
            #   face 末段 "dirt smudges on both cheeks"（两颊泥点）
            #   hair 末段 "a few loose strands at the temples"（额角碎发）
            #   clothing 末段 "straw sandals"（草鞋）
            # 旧口径 4 段 / 12 词：face 3+3+3=9，第 4 段正好超；hair 7+2+7=16 超；
            # clothing 5+3+4=14 超。三段**全部**被整段丢弃，于是首帧白净脸、油头、
            # 深色布鞋——都不是"模型不听话"，是那句话根本没发出去。
            # 单人镜放宽到 5 段 / 18 词；多人镜保持 4 / 14（两人份有 token 压力）。
            _single = len(names) == 1
            _SEG_CAP = 5 if _single else 4
            _WORD_CAP = 18 if _single else 14
            # 【P45·2026-12-29 现场】多人镜的外观词块是**平铺**的，两个角色的词会被
            # 模型当成同一个人的描述：ep1 s2/s3 首帧提示词变成
            #   "…, refined elegant form, luminous detail, clear highlights, male,
            #    simple dark robe, warm skin, short, non-human, ageless, sea spirit …"
            # 前半截是沈砚（人类男性），后半截是水鬼（非人海绵体），中间没有任何
            # 归属标记 —— 于是"male / warm skin / short"被读成水鬼的外观，
            # 水鬼被画成一个人形男子。修法：多人镜给每个角色的词块加一句归属标签，
            # 只用序数、不动既有的 "person N is … in image_N" 句。
            _fig_lbl = ""
            if not _single:
                _fig_lbl = ("the first figure" if names.index(n) == 0
                            else "the second figure")
            _lbl_done = False
            for key in _keys:
                raw = str(slots.get(key) or "")
                # 【2026-12-07 冒烟实测】这里原先只取 `split(",")[0]`，即**每个槽位
                # 只留第一个逗号前的片段**：face = "round youthful face, wide dark eyes,
                # thick straight eyebrows, soft jawline" 进提示词只剩 "round youthful
                # face"，等于一个形容词；hair 只剩 "black hair"。模型无从知道这张脸
                # 长什么样，只能按 anime 风格画成通用帅哥 —— 这就是"分镜里的林默和
                # 资产里的林默不是一个脸"在提示词层的直接原因（参考图只是辅助）。
                # 现在取前 3 段、最多 12 词：够描述眼型/眉型/脸型，又不至于把
                # 景别/风格词挤掉。
                segs = [s.strip() for s in raw.split(",") if s.strip()][:_SEG_CAP]
                if not segs:
                    continue
                # 【#295 真 bug】原来是 `" ".join(segs).split()[:12]` —— 按**词数**硬切，
                # 苏芮的 face 是 "oval face with high cheekbones, deep set eyes,
                # small mole under left eye"，切到 12 词正好断在 "small mole under left"，
                # "eye" 被砍掉。条件词一断，模型就当成噪音丢掉，于是 s18 有痣、s20/s21 没痣，
                # 用户看到的就是"同一张脸的痣和肤色不一致"。现在按**整段**取舍：
                # 依次累加完整短语，超预算就停，绝不切半句。
                seg, _used = [], 0
                for _s in segs:
                    _w = len(_s.split())
                    if _used + _w > _WORD_CAP:
                        break
                    seg.append(_s)
                    _used += _w
                # 被预算挤掉、但属于"身份关键标记"的段落（泥点/痣/疤/草鞋/碎发/刘海）
                # 单独补回来：这类词是**认人**用的，少一句就换一个人；
                # 它们代价也就 2–6 词，挤掉的只是形容词，不吃构图。
                for _s in segs:
                    if _s in seg:
                        continue
                    if _MARK_SEG_RE.search(_s) or _has_any(_s, _SHOE_SEG_WORDS):
                        seg.append(_s)
                        print(f"[P44] {c.name} {key} 关键尾段补回：{_s}", flush=True)
                seg = ", ".join(seg)
                # 【P44·2026-12-29】槽位缺"颜色/形制"时补合成最低限度，不让模型自由发挥：
                # ① 服装段没有颜色词 → 用 palette 的主色打头（褐色粗麻 → brown ...）；
                # ② 发型段没有形制词（bun/tied/short…）→ 补 "tied back"，
                #    否则「束顶发髻」会被画成披散乱发（P44 s1 首帧就是这么变的）。
                if key == "clothing" and seg and not _has_any(seg, _COLOR_WORDS):
                    _pc = _palette_color(slots)
                    if _pc:
                        seg = f"{_pc} {seg}"
                        print(f"[P44] {c.name} 服装补主色：{_pc}", flush=True)
                # 【P44·2026-12-29 第四轮】色名升级 + "整件染色"陈述句。
                # 只在服装槽原文写了非白系颜色时生效（白麻衣本来就是白的）。
                # 依据：四档措辞探针，见 `character_bible._COLOR_TO_DYE` 上方记录——
                # 只换色名不够、只加 dyed 也不够，必须有一句明确的染色陈述。
                if key == "clothing" and seg:
                    try:
                        from . import character_bible as _cbb
                        seg = _cbb.upgrade_colors(seg, dye=True)
                        _dye = _cbb.dye_clause(str(slots.get("clothing") or ""),
                                               noun="tunic")
                        if _dye and _dye.lower() not in seg.lower():
                            seg = f"{seg}, {_dye}"
                            print(f"[P44] {c.name} 服装染色句：{_dye}", flush=True)
                    except Exception as _e:
                        print(f"[P44] 服装染色句失败 {_e}", flush=True)
                if key == "hair" and seg and not _has_any(seg, _HAIR_STYLE_WORDS):
                    seg = f"{seg}, tied back"
                    print(f"[P44] {c.name} 发型补形制：tied back", flush=True)
                if seg and seg.lower() not in ", ".join(bits).lower():
                    if _fig_lbl and not _lbl_done:
                        seg = f"{_fig_lbl}: {seg}"
                        _lbl_done = True
                    bits.append(seg)
                # 固定面部标记（痣 / 疤 / 肤色）单独补一次：这三项是跨镜身份识别的锚，
                # 一旦被预算挤掉就会"同一角色不同镜不同脸"。
                _marks = _face_marks(slots)
                if _marks and _marks.lower() not in ", ".join(bits).lower():
                    bits.append(_marks)
            # 【#234】真正的"同脸"锚：看脸锁图得出的五官描述 + 明确指向参考图。
            # 只靠槽位永远对不上：`face` 槽里没有眼睛（P10 只有 "oval face, pale skin,
            # small mole"），模型就按底模先验画一张通用动漫脸。实测同一 seed 加下面
            # 这一句，眼睛从"细长怒目"变回资产板的"大圆眼 + 粗睫毛 + 齐刘海"。
            if not face_hidden:
                _fl = str(getattr(c, "face_lock_path", "") or "")
                if not _fl:
                    try:
                        from ..db import AssetImage as _AI
                        _r = db.scalars(select(_AI).where(
                            _AI.character_id == c.id,
                            _AI.kind == "face_ref").order_by(_AI.id.desc())).first()
                        _fl = str(getattr(_r, "file_path", "") or "") if _r else ""
                    except Exception:
                        _fl = ""
                visual = str(slots.get("face_visual") or "").strip()
                if not visual and _fl and Path(_fl).exists():
                    visual = _vl_face_visual(_fl)
                    if visual:
                        slots["face_visual"] = visual
                        try:
                            c.prompt_json = json.dumps(slots, ensure_ascii=False)
                            db.commit()
                            print(f"[#234] {c.name} 脸描述已缓存：{visual}", flush=True)
                        except Exception:
                            db.rollback()
                # 只有本镜**真的会喂这张脸**时才能写"和参考图同一个人"，
                # 否则（角色没有脸锁/脸参考图）这句话指向不存在的图 1 图 2。
                if _fl and Path(_fl).exists():
                    # 【#234 二次修复】身份句必须带"性别 + 年龄 + 国籍"。
                    # 实测 s3（林晚 + 老陈 双人近景）：只写 "identical face" 时，
                    # 林晚被画成一个男的（大衣对、脸和性别全错）——男性角色在两人镜里
                    # 占了上风，模型把两张脸都往底模男性先验上靠。identity 槽里本来就有
                    # "female, 24, young office worker"，取出来写进锚句即可。
                    import re as _re2
                    _idn = str(slots.get("identity") or "")
                    _low = _idn.lower()
                    _g = "woman" if "female" in _low else ("man" if "male" in _low else "")
                    _m = _re2.search(r"\b(\d{1,2})\b", _idn)
                    _eth = str(slots.get("ethnicity") or "").strip().lower()
                    # 【P44·2026-12-29】identity 里没写数字年龄时（"male, young adult,
                    # outer disciple servant"），`who` 只剩 "chinese man"，年龄锚整段丢失，
                    # 十九岁的杂役被画成十二三岁的小孩。文字年龄也要认。
                    _agew = ""
                    for _k, _en in (("young adult", "young adult"), ("teen", "teenage"),
                                    ("middle-aged", "middle-aged"), ("elderly", "elderly"),
                                    ("child", "child")):
                        if _k in _low:
                            _agew = _en
                            break
                    who = " ".join(x for x in (
                        f"{_m.group(1)}-year-old" if _m else _agew, _eth, _g)
                        if x).strip()
                    if len(names) == 1:
                        # 【P44·2026-12-29】单人镜的身份句从"same face and same hair"升级成
                        # **逐项复刻式**：只写"同一张脸"时，模型理解成"同风格的脸"，
                        # 于是把脸画圆一点、眼画大一点、皮肤磨白一点，仍然算"遵从"。
                        # 逐项点名（比例/眼型/眉/下颌/肤色）才是能对得上资产板的指令。
                        # 同时删掉原来的 "detailed expressive eyes" —— 那句话是**美化**
                        # 指令，正是"眼睛比资产板大一圈"的来源。
                        tie = (f"the same {'person' if not who else who} as image_1 and "
                               "image_2, identical person, the face is copied from the "
                               "reference images without any redesign: identical facial "
                               "proportions, identical eye shape and size, identical "
                               "eyebrows, identical jawline, identical skin tone, "
                               "identical hairline")
                    else:
                        tie = (f"person {names.index(n) + 1} is the "
                               f"{'person' if not who else who} in image_{names.index(n) + 1}, "
                               "same face and same hair")
                    if visual:
                        tie = f"{tie}, {visual}"
                    if tie.lower() not in ", ".join(bits).lower():
                        _ties.append((names.index(n), tie))
                    if _g:
                        _girls.append(_g)
        # 锚句按 person 顺序排在提示词最前面（原来是逐条 insert(0)，后处理的角色跑到
        # 前面、先处理的角色被截断——s3 里林晚的五官整段被切掉）。
        _head = [t for _, t in sorted(_ties)]
        # 双人镜再补一句"两个不同的人"：不写的话模型容易把两人画成同一张脸
        # （P10 s3 首帧两版都是两个男的，脸还几乎一样）。放最前面，别被长度截掉。
        if len(_girls) >= 2 and len(set(_girls)) == 2:
            _head.insert(0, "two distinct people, a woman and a man")
        bits = _head + bits
        out = ", ".join(bits)
        if len(out) <= max_chars:
            return out
        # 【#234】不能直接 out[:max_chars]：会把最后一个短语截成 "straight black bob c"，
        # 扩散模型读到半截词等于噪音。退到最后一个完整逗号短语。
        cut = out.rfind(", ", 0, max_chars)
        return out[:cut] if cut > 0 else out[:max_chars]
    except Exception:
        return ""


def _localize_props(db, shot: Shot, text: str) -> str:
    """把提示词里混进来的**中文道具名**换成英文主体词。

    2026-12-06：道具资产名统一改成中文（乘客名单/圆珠笔/车内后视镜）之后，
    镜头卡里的 `subject_action` / `image_prompt` 里也同步成了中文
    —— 实测提示词变成 "the hand grips the 圆珠笔 tightly"，SDXL 读不懂中文，
    这半句直接作废（主体词失效 = 又回到"拿名字当主体"的老毛病）。
    这里按 props 表把中文名映射回它的英文 subject 前半句。
    """
    if not text:
        return text
    if not any("\u4e00" <= c <= "\u9fff" for c in text):
        return text
    # 镜头提示词吃 77 token，道具换成 subject 全句会把主体词挤没
    # （实测替换后变成 "the hand grips the a sleek black ballpoint pen with a silver clip..."）。
    # 所以优先用短名词；没有内置映射时再回退到 subject 首段的核心词。
    SHORT = PROP_SHORT_EN
    try:
        from ..db import Prop
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
    except Exception:
        rows = []
    for p in rows:
        nm = (p.name or "").strip()
        if not nm or nm not in text:
            continue
        rep = SHORT.get(nm)
        if not rep:
            try:
                slots = json.loads(p.prompt_json or "{}")
            except Exception:
                slots = {}
            seg = (slots.get("subject") or "").split(",")[0].strip()
            words = [w for w in seg.split() if w.lower() not in
                     ("a", "an", "the", "sleek", "black", "white", "old", "small", "large")]
            rep = " ".join(words[-2:]) if words else ""
        # 【#391 P30 s1 现场】内置短名是"通用类名"（煤油灯 → kerosene lamp），
        # 底模对类名的先验是一盏**金属玻璃罩马灯**：项目里明明是陶土灯碗，
        # 首帧却画成金属马灯（违反"古装不许金属冲压件"口径）。
        # 道具设定里的 subject 才是唯一权威造型，优先用它（截到 7 个词控 token），
        # 内置短名只在 subject 为空时兜底。
        try:
            _slots = json.loads(p.prompt_json or "{}")
        except Exception:
            _slots = {}
        _seg = str((_slots or {}).get("subject") or "").split(",")[0].strip()
        if _seg:
            _w7 = _seg.split()[:7]
            while _w7 and _w7[-1].lower() in ("with", "and", "of", "in", "on", "the", "a"):
                _w7.pop()
            _rep2 = " ".join(_w7).strip()
            if _rep2:
                rep = _rep2
        text = text.replace(nm, rep)
    # 清掉替换后可能出现的双冠词（"the a xxx" / "a a xxx"）
    for bad in ("the a ", "a a ", "the the ", "the  "):
        while bad in text:
            text = text.replace(bad, "the " if bad.startswith("the") else "a ")
    return " ".join(text.split())


def _scene_anchor(db, shot: Shot, save_root: Path | None = None) -> str | None:
    """场景参考图三级回退（2026-11-22 治理：此前只认手动锚图，覆盖率≈0）：

    1. 镜头卡 ref_overrides_json 的 "__scene__"（溯源窗口手动指定，优先级最高）；
    2. Scene.anchor_path 手动锚图（资产页「设为锚点」）；
    3. 自动回退：该场景名下的单张成图（非设计图）最新一张。

    2026-11-29：设计图整张不进场景槽 —— 喂进去等于让首帧学版式。
    2026-12-07：**删除 `_scene_main_crop()`**。它按固定坐标（x 6%~80%、y 1%~48%）
    裁旧版场景设计图的主视图，而新版场景板（`design_board.compose_scene_board`）
    版式已改成「主图 24,112,900,506 通栏」，固定坐标裁出来是拼缝和标签条。
    新版改为**拼版时另外落一张主视角纯净单图**（meta `plain_view/scene_main`），
    走上面第 3 步的 `plain` 分支直接命中，不再需要任何裁剪。
    """
    from ..db import AssetImage
    # #184：手动指定与锚点都要过归属校验——清库只清数据不清目录时，
    # 旧的 ref_overrides / anchor_path 指向的文件还在，就会把旧项目的场景图
    # 当成"本镜场景"喂进去（用户说的"用了以前项目的资产库"就是这么来的）。
    ov = _ref_overrides(shot).get("__scene__")
    if ov and _in_project(shot.project_id, ov):
        return str(ov)
    if ov:
        print(f"[#184] 场景 overrides 被拦下（不属于项目 {shot.project_id}）：{ov}", flush=True)
    sc = _scene_row(db, shot)
    if not sc:
        return None
    if getattr(sc, "anchor_path", "") and _in_project(shot.project_id, sc.anchor_path):
        return sc.anchor_path
    # 自动回退：meta.entity_id 挂在该场景名下的场景图（最新优先）
    imgs = db.scalars(select(AssetImage).where(
        AssetImage.project_id == shot.project_id,
        AssetImage.kind == "scene").order_by(AssetImage.id.desc())).all()
    plain = None
    sheet = None
    for r in imgs:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        if meta.get("entity_id") != sc.id:
            continue
        p = Path(r.file_path)
        if not p.exists() or not _in_project(shot.project_id, p):
            continue
        # 【2026-11-29】场景资产本身就出「场景设计图」（多面板+箭头标注+色卡+羊皮纸），
        # 它的 refine 衍生图以前没继承 design_sheet 标记，被当成普通成图喂进场景 IPA 槽
        # （weight 0.3）→ 首帧画成设定板、边上全是手写标注乱码。设计图整张一律不喂。
        if _is_design_image(db, r):
            if sheet is None:
                sheet = r.file_path
            continue
        if plain is None:
            plain = r.file_path
    if plain:
        return plain
    # 只有旧版设计图（没有 plain_view 单图）时才走到这里 —— 不裁了，直接放弃回退，
    # 让首帧走纯文生图，比喂一张裁歪的拼版图安全。
    if sheet:
        print(f"[scene_anchor] 场景 {sc.id} 只有设计图、无 plain 单图，跳过场景参考")
    return None


def _style_lock_text(preset: str | None) -> str:
    """项目风格锁原句（`style_presets` 里的 style_lock）。取不到返回空串。"""
    try:
        from ..style_presets import get_style
        s = get_style(preset or "anime_2d") or {}
        return (s.get("style_lock") or "").strip()
    except Exception:
        return ""


# 【#327】按风格族的"反族"负向 + 句尾族锚。2D 族（国漫/厚涂/水墨）最大失效模式是
# 被半写实先验拉成 3D CG：`_ANTI_NEG_BY_FAM` 为动漫族**故意不含** cgi/3d render 词
# （那是为了防"塑料感"误伤），结果 3D 渲染没有任何负向拦；同时风格锁写在第 1 段、
# 编辑/合成类底模对头部服从度低。P19（guoman）实测 25 镜里 11 镜被质检判
# "要 2D 动画，画面是 3D"。两处一起补：正向句尾再锚一次 + 负向加反族词。
_FAM_TAIL_2D = ("single flat cel-shaded 2D animation frame, clean ink lineart, "
                "flat matte color fills, painterly 2D background, no 3D render, "
                "no photoreal skin")
_FAM_NEG_2D = ("3d render, cgi, octane render, unreal engine, vray render, "
               "photorealistic, realistic skin texture, subsurface scattering, "
               "plastic 3d model, pixar style, disney 3d")
_FAM_TAIL_3D = ("single clean stylized 3D CG frame, physically based shading, "
                "consistent 3D character model, no live-action photo")
_FAM_NEG_3D = "live-action photograph, real human photo, 2D flat cel shading"
# 【#391】黏土定格（clay_stopmotion）不能吃上面那组 3D 族锚：`single clean stylized 3D CG
# frame, physically based shading` 说的是"干净 CG 面"，与"手捏黏土、有指纹和工具痕、小布景"
# 正好相反——P30 首轮实跑里风格锁只有一句 `clay stop-motion look`，句尾又被这句 CG 锚拉回来，
# 出图必然往光面 CG 玩具跑。黏土自己有一套媒材锚：手工痕 + 哑光 + 微缩布景光。
_FAM_TAIL_CLAY = ("hand-sculpted plasticine miniature, matte clay surface with fingerprints "
                  "and tool marks, practical miniature set lighting, stop-motion frame")
_FAM_NEG_CLAY = ("live-action photograph, real human photo, photorealistic, smooth plastic, "
                 "glossy vinyl toy, clean CG render, airbrushed surface")


def _fam_anchor(preset: str | None) -> tuple[str, str]:
    """返回 (句尾正向族锚, 负向反族词)；写实族两者都为空。"""
    try:
        fam = style_family(preset)
    except Exception:
        return "", ""
    if fam in ("anime", "paint"):
        return _FAM_TAIL_2D, _FAM_NEG_2D
    if fam == "3d":
        # 【#391】黏土定格走黏土自己的媒材锚（见 `_FAM_TAIL_CLAY` 注释）
        if str(preset or "") == "clay_stopmotion":
            return _FAM_TAIL_CLAY, _FAM_NEG_CLAY
        return _FAM_TAIL_3D, _FAM_NEG_3D
    return "", ""


def _force_style_head(text: str, lock: str, *, window: int = 140) -> str:
    """【#250】把风格锁钉成本次提示词的第一个词。

    现场：ep9 里 8 个镜头的提示词是「one single cinematic frame, exactly two people…」
    开头，风格词在 700~900 字符之后 —— 扩散模型只认前几句，于是这几镜全部漂成写实 CG，
    跟赛璐璐的镜头剪在一起不是一部片。这里不再依赖上游某条分支"记得加风格头"，
    凡是过 Qwen 的首帧，进来先补一遍。
    """
    if not text or not lock:
        return text
    first = lock.split(",")[0].strip().lower()
    if first and first in (text or "").lower()[:window]:
        return text
    return f"{lock}, {text}"


def _qwen_hires(w: int, h: int, target: int = 1344) -> tuple[int, int]:
    """Qwen 的出图尺寸：长边拉到 1344（约 1MP）再缩回项目画幅。

    【实测】竖屏按项目画幅 480×832（0.4MP）出图，Qwen 会退化成"上下三格分镜条"；
    拉到长边 592×1024（0.6MP）**仍然**分格（`p6_s5_first_00001/00002`）；
    768×1344（0.98MP）一次就正常（`qdiag_768x1344`：单幅竖构图、无边框、画风与资产板一致）。
    同一句提示词出横图 832×480 也正常（`qdiag_832x480`），所以问题不是 prompt、
    也不是"竖构图"本身，而是**竖屏下的像素不足**。阈值取 1MP。
    """
    scale = target / max(w, h)
    qw = max(512, int(round(w * scale / 16.0)) * 16)
    qh = max(512, int(round(h * scale / 16.0)) * 16)
    return qw, qh


def _neg_add_kind(neg: str, shot, prompt: str = "") -> str:
    """【#294】按镜型补一小段负向（手/物件/脸/场景/全景）。

    只补"这类画面特有的坏法"，不复述底板（底板已在 `_shot_neg` 里）。
    判据全用画面已有信息：景别 + 提示词里的 "no person in frame" 标记 + 手部解剖词，
    不做语义猜测，避免把人物镜误判成物件镜（#293 那类误伤刚修完）。
    """
    try:
        from .negative_lib import KIND
        sz = str(getattr(shot, "shot_size", "") or "")
        low = (prompt or "").lower()
        try:
            _n = len([x for x in json.loads(getattr(shot, "characters_json", "") or "[]")
                      if str(x).strip()])
        except Exception:
            _n = 1
        kind = ""
        if _n <= 1 and ("no person in frame" in low or "object only" in low
                        or "the only subject in this frame" in low):
            kind = "object"
        elif _n == 1 and (_PART_ANATOMY_RE.search(prompt or "") or any(
                k in low for k in ("close-up of a hand", "hands in frame", "fingers"))):
            # 【#294b】只有单人镜才按手部特写压——两人互动句里必然有 hand/fingers
            kind = "hand"
        elif any(k in sz for k in ("全景", "远景", "wide", "full")):
            kind = "wide"
        elif any(k in sz for k in ("特写", "近景", "close", "detail")):
            kind = "face"
        add = KIND.get(kind, "")
        # 【#388-AF】特写/大特写的景别锁：`face` 那组词只压"证件照化"，
        # 不压"拉成中景"，于是模型照样给半身。这里按景别单独补一条。
        if any(k in sz for k in ("特写", "close-up", "extreme close")) and kind != "object":
            _cls = KIND.get("closeup", "")
            if _cls:
                add = (add + ", " + _cls) if add else _cls
        # 【#356】单人镜再补一层"不许凭空多出人/胳膊/腿"。
        # P22 现场：s7 肩部特写里出现一只陌生女性的手搭在肩上、s13 右下角多出一条
        # 别人的牛仔裤大腿 —— 单人镜里的第三人，`solo` 这组词就是治它的。
        if _n == 1 and kind != "object" and kind in ("hand", "face", "wide", ""):
            _solo = KIND.get("solo", "")
            if _solo:
                add = (add + ", " + _solo) if add else _solo
        # 【#294b】夜戏统一压"白天灰调 / 霓虹紫"。P14 全片是夜雨站台，
        # 但 s2 出成灰白天光、s7 整片霓虹紫（空站台），两镜跟场景锚完全不是一个观感。
        if "night" in low:
            add = (add + ", " + KIND["night"]) if add else KIND["night"]
        if not add:
            return neg
        return (neg + ", " + add) if neg else add
    except Exception:
        return neg


# 【#294b】物件镜正向清洗：命中这些词的分句会被删掉（人物器官 / 人物指代）。
# 反过来，这些词出现在提示词里就说明"画里该有个人"，与 object only 直接冲突。
_OBJ_PERSON_RE = re.compile(
    r"\b(hairs?|faces?|shoulders?|skin|eyes?|head|heads|body|bodies|figure|figures|"
    r"person|people|character|characters|hands?|fingers?|palms?|arms?|legs?|chins?|"
    r"lips|mouth|brows?|eyebrows?)\b", re.I)

# 【#295】手部/部位特写的正向清洗：只剜"脸与表演"，手和物件必须留着。
# 现场：s3（手指触碰工牌背面）、s4（手指悬在口袋边）的提示词里混进了
# "eyelids lower and the gaze drifts off target, mouth corners pull down, eyes gloss over,
# a single shallow swallow" —— 这是拆解层的表演节拍，被无条件塞进了**手部特写**。
# 正向里只要还有一处写眼睛/嘴角/喉头，Qwen 就一定在画面边缘补一张脸，
# 于是出现用户说的"脸和手比例不对、脸畸形"。`_OBJ_PERSON_RE` 不能复用：
# 它连 hand/finger 都删，手部特写会被剜成空镜。
_PART_FACE_RE = re.compile(
    r"\b(hairs?|faces?|eyes?|eyelids?|gaze|pupils?|lashes|lips|mouth|brows?|eyebrows?|"
    r"cheeks?|jaw|jawline|chins?|head|heads|shoulders?|breath|breathes?|swallow|smiles?|"
    r"smirk|expression|nostrils?|nostril|throat|adam's apple)\b", re.I)


def _prop_signatures(db, shot_or_pid, names) -> list:
    """【#295】把道具中文名换成提示词里那一段英文的"签名"（用于整段删除）。

    道具描述在提示词里是长句（`a rectangular plastic card with rounded corners, standard
    size 85.6mm x 54mm, glossy ...`），拿名词全串匹配会被改写过的措辞绕过；取开头 5 个词
    和去掉冠词的核心短语两个签名，命中任一即视为这件道具的段落。
    """
    out = []
    _pid = getattr(shot_or_pid, "project_id", shot_or_pid)
    try:
        from ..db import Prop
        _sel = select(Prop).where(Prop.project_id == _pid)
        rows = db.scalars(_sel).all()
    except Exception:
        return out
    for r in rows:
        if str(getattr(r, "name", "") or "") not in list(names or []):
            continue
        try:
            pj = json.loads(getattr(r, "prompt_json", "") or "{}")
        except Exception:
            pj = {}
        sub = str(pj.get("subject") or "").strip().lower()
        if not sub:
            continue
        w = sub.split()
        out.append(" ".join(w[:5]))
        out.append(" ".join(w[1:4]) if w[0] in ("a", "an", "the") else " ".join(w[:3]))
    return [s for s in out if len(s) > 6]


def _hand_part_shot(shot: Shot, text: str) -> bool:
    """手/脚/腕这类**部位特写**：画内只有手和物件，脸必须在画外。

    判据看提示词里的部位特写标记（由 `_part_shot_vars` 生成），并要求单人镜。
    多人互动镜（掐喉、被攥住手腕）不走这一档——那里两张脸都该在画内。
    """
    low = (text or "").lower()
    if not any(k in str(getattr(shot, "shot_size", "") or "")
               for k in ("特写", "近景", "close", "detail")):
        return False
    if re.search(r"close-?up on (the )?(face|head|eyes)", low) \
            or "the face fills the frame" in low:
        return False
    if not any(m in low for m in (
            "close-up on the hand", "close-up on two hands",
            "extreme close-up on the hand", "extreme close-up on two hands",
            "hand and object only", "face and head out of frame", "clenched fist",
            "close-up detail shot of a hand", "one hand only", "hand only",
            "two hands only")):
        return False
    try:
        _n = len([x for x in json.loads(getattr(shot, "characters_json", "") or "[]")
                  if str(x).strip()])
    except Exception:
        _n = 1
    return _n <= 1

_FACE_CAM_BY_IDX = (
    "three-quarter view, the head turned about 25 degrees off camera, one cheek in shadow",
    "slight low angle, chin lifted and head turned away from the camera, eyes looking "
    "down the lens line, the far eye partly hidden by the nose bridge",
    "over-the-shoulder framing, the face turned past the camera, the far side of the "
    "face catching the key light, only one ear visible",
    "profile three-quarter, temple and jawline rimmed by the street light, "
    "the head turned almost side-on, the far eye just past the nose",
    "slight dutch tilt, the face turned toward the platform, hair moving, "
    "the chin dropped and the eyes lifted, one cheek turned from the lens",
    "eye-level but off-center framing, the head tilted toward the far shoulder, "
    "the shoulder cutting the lower third, one cheek angled away from the camera",
)

# 中文表情 → 干净英文视觉词（原样机翻会变成 "corner of mouth muscles twitch curling
# a cold smile eyes shifting from soft to cold sharp" 这种断句全错的串，模型基本读不懂）
_EXPR_ZH_EN = (
    (("冷笑", "狞笑", "阴笑", "邪笑"), "a thin cold smirk, one corner of the mouth pulled up, "
                                      "eyes narrowed and cold"),
    (("震惊", "惊骇", "惊恐", "猛地睁"), "eyes wide, brows lifted, lips parted in shock"),
    (("愤怒", "怒", "咬牙", "暴怒"), "brows knitted hard, jaw clenched, nostrils flared"),
    (("泪", "哭", "悲"), "eyes glossy with tears, brows drawn up at the inner corners"),
    (("疲惫", "倦", "累"), "heavy eyelids, slack mouth, dark circles under the eyes"),
    (("微笑", "笑"), "a faint closed-mouth smile, eyes softening"),
    (("怀疑", "狐疑", "审视"), "one eyebrow raised, eyes flicking sideways, mouth tight"),
)


def _face_variety_clause(shot, prompt: str) -> str:
    """【#294b】单人正脸特写：补一句"机位变体 + 表情"，破"四张脸几乎同图"。

    P14 s20/s21/s28/s29 四镜都是「苏芮嘴角/眼神」特写，落库提示词只有
    `close-up` + 一串机翻长句，构图又被定妆正脸 init 锁成正面对称平光 →
    四张图肉眼几乎分不出来。这里按 shot.idx 取一个固定机位变体（同镜重跑不变），
    再把中文表情换成模型认识的英文视觉词。
    """
    try:
        sz = str(getattr(shot, "shot_size", "") or "")
        if not any(k in sz for k in ("特写", "近景", "close", "near")):
            return ""
        names = [x for x in json.loads(getattr(shot, "characters_json", "") or "[]")
                 if str(x).strip()]
        if len(names) != 1:
            return ""
        low = (prompt or "").lower()
        if "no person in frame" in low or "face out of frame" in low:
            return ""
        blob = _action_blob(shot) or ""
        expr = ""
        for keys, en in _EXPR_ZH_EN:
            if any(k in blob for k in keys):
                expr = en
                break
        cam = _FACE_CAM_BY_IDX[int(getattr(shot, "idx", 0) or 0) % len(_FACE_CAM_BY_IDX)]
        tail = "background of the location stays readable behind the head, shallow depth of field"
        return ", ".join(x for x in (cam, expr, tail) if x)
    except Exception:
        return ""


def _face_anchor_loose(shot, prompt: str) -> bool:
    """【#294b】脸特写且机位变体非正面时，定妆正脸锚必须放松。

    denoise 0.80 仍会把定妆照的**正面对称构图**带过来：s20（变体=过肩）只偏了一点，
    s28（变体=轻荷兰角）直接画回正面胸像，两张脸还是同一个模子。锚只该提供
    身份和光位，构图得由提示词决定——这一档把 denoise 抬到 0.88。
    """
    try:
        sz = str(getattr(shot, "shot_size", "") or "")
        if not any(k in sz for k in ("特写", "近景", "close", "near")):
            return False
        names = [x for x in json.loads(getattr(shot, "characters_json", "") or "[]")
                 if str(x).strip()]
        if len(names) != 1:
            return False
        low = (prompt or "").lower()
        if "no person in frame" in low or "face out of frame" in low:
            return False
        # 【#412】"放松"只该给真正偏离正面的机位。原实现无条件 return True，于是
        # **平视正面的近景**也被判成变体——定妆正脸锚被跳过，兜底却把场景板当 init
        # （denoise 0.93→0.97 都压不住那张全景的空间布局），P45 ep1 s2 连出四版
        # "人站在海边全景里"。平视/正面没有构图漂移问题：定妆锚是唯一能把画幅
        # 拉到近景的 init（它本身就是头肩尺度），必须留着。
        _ang = str(getattr(shot, "camera_angle", "") or "")
        if _ang and not re.search(r"过肩|侧|背|荷兰|俯|仰|低角|高角|斜|over.?shoulder"
                                 r"|side|back|dutch|low.angle|high.angle|tilt", _ang):
            return False
        i = int(getattr(shot, "idx", 0) or 0) % len(_FACE_CAM_BY_IDX)
        # 六个变体里没有一个该画成"正面对称证件照"，所以这一档全部放松。
        # 实测 s29（idx%6=5，轻微偏心构图）留在白名单外就照旧画回正面胸像。
        _ = i
        return True
    except Exception:
        return False


async def _qwen_frame(db, task, shot: Shot, project: Project, *, prompt: str, neg: str,
                      frame_type: str, save_root: Path, prefix: str,
                      w: int, h: int, seed: int, comfy, prop_blank: bool = False,
                      identity_boost: bool = False) -> Path:
    """人物中近景 / 特写首帧走 Qwen-Image —— 与角色设计板同底模、同风格锁。

    【为什么】角色资产 100% 走 `img_qwen_image`（设计板 5 格同族才可能严格同脸），
    而首帧历来硬锁 SDXL（IPAdapter 只存在于 SDXL）。两个底模家族的画风不同源，
    资产板的陈默和分镜里的陈默"不是一个人"——这才是用户反复投诉的真因。
    折中方案（用户 2026-12-07 拍板）：中近景/特写切 Qwen，全景/多人/动作仍留 SDXL。

    【为什么不用锁脸】Qwen 通道没有 IPAdapter，也没有 openpose/depth。
    【实测：脸特写不能当 init 重新构图】以 `face_lock_path` 为 init、denoise 0.70 与
    0.76 各跑一次（`qframe_face070` / `qframe_face076`）—— 构图被死锁成"正面大头 + 白底"，
    还带进 init 右上角那块红色噪点，根本出不来"转头特写"。与 img2img 转身失败同病：
    改构图和守脸共用一个旋钮。所以**重新构图的镜头一律纯文生图**；
    img2img 只在"构图相同、只承接/微调"时用（本函数里就是跨镜接力与重出）。
    【五官靠什么对上】`_look_tokens` 已把 hair / face / clothing 槽位锚词插进提示词前段，
    同底模下这组锚词足以复现同一个角色（实测 `qframe_t2i`：黑乱发、左眉上方疤、
    灰衬衫、霓虹车窗，与设计板是同一张脸），比 SDXL IPA 更贴资产板。
    """
    model_key, model = await pick_model("scene", "high", model_key="img_qwen_image",
                                        allowed_families=frozenset(("qwen_image",)))
    # 【#247】"key object" 是拆解层英语化时的意译（本意"画面主体"），模型照字面画了一把钥匙
    # ——p11 s3 的镜头卡是"雨水顺着车窗玻璃流下"，连续两版首帧都是"一只手捏着钥匙"。
    # 这类"翻译造成的实体幻觉"在出图前就地消掉：主体词一律改成 main subject。
    if prompt:
        prompt = re.sub(r"\bkey\s+(object|element|subject|item)\b", "main subject",
                        prompt, flags=re.I)
    # 【#361】"no X" 从句搬到 neg（主通道同样中招）。
    # 现场：P23 s3（荒野废墟·全景）的镜头卡带着 `no shop shelves, no product displays,
    # no store counter` 三句补丁，首帧左右两边就长出一整套货架 + 柜台 + 成排商品
    # （旧首帧 00006 的桌椅门楼同病）。Qwen 只认名词不认否定，正向里写"没有货架"
    # 等于点名要画货架。这里统一把否定从句剔出正文，被否掉的名词追加进 neg
    # —— `no sea of clouds`/`no moon`/`not anime cel shading` 这类真判据不会丢。
    _neg_extra: list[str] = []
    if prompt:
        try:
            _nchar = len([x for x in json.loads(shot.characters_json or "[]") if str(x).strip()])
        except Exception:
            _nchar = 0
        _p_clean, _neg_extra = _split_negations(prompt, people_present=_nchar > 0)
        if _neg_extra:
            prompt = _p_clean
            neg = ", ".join([x for x in ([neg or ""] + _neg_extra) if x])
            print(f"[#361] s{shot.idx} 正向剔除 {len(_neg_extra)} 条否定从句 → neg",
                  flush=True)
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    qw, qh = _qwen_hires(w, h)
    # 【#198】场景词**最终兜底**：Qwen 是首帧唯一的出图通道（SDXL 分支已删），
    # 场景空间词一旦在上游任何环节断掉，画面就只剩"人物 + 动作"，模型会自由发挥
    # 场景。现场：P9 s20 分镜写"陈默死死扣住方向盘"（末班公交·车内），提示词里
    # 只有 `Chen Mo grips steering wheel tightly`，没有一句"这是车厢/驾驶座"，
    # 模型便画成**雨夜街道上站着一个伸手的人**——既是场景错，也直接违反
    # "车内不许下雨"。这里在最靠近模型的地方补一次，任何上游丢词都能救回来。
    # 插在画风两段之后、景别之前：先定"在哪儿"，再定"拍多大"。
    try:
        _sp_txt, _ = _scene_env_split(db, shot)
        # 【#342】空镜特写不注入完整场景词：P21 s24（电子屏数字·特写）就是被这一句
        # `unattended convenience store interior, neat rows of fully stocked shelves`
        # 顶成"收银台 + 两排货架"全景的——上游 `_closeup_scene` 已把场景降级成
        # "a dark blurred interior behind the detail"，这里再把完整场景插进来就白改了。
        _scene_skip = False
        try:
            _cj = json.loads(getattr(shot, "characters_json", "") or "[]")
            _scene_skip = (not _cj) and any(
                k in str(getattr(shot, "shot_size", "") or "") for k in ("特写", "近景"))
        except Exception:
            _scene_skip = False
        if _sp_txt and _scene_skip:
            print(f"[#342] s{shot.idx} 空镜特写跳过场景词注入", flush=True)
            _sp_txt = ""
        if _sp_txt:
            _parts = [x.strip() for x in (prompt or "").split(",") if x.strip()]
            _idx = next((i for i, x in enumerate(_parts)
                         if _sp_txt.lower() in x.lower()), -1)
            if _idx < 0:
                prompt = ", ".join(_parts[:2] + [_sp_txt] + _parts[2:])
                print(f"[#198] s{shot.idx} 场景词补注入：{_sp_txt[:60]}", flush=True)
            elif _idx > 3:
                # 【#198 关键】词在，但排在很后面 —— 等于没写。
                # 各类运行时兜底（外形锚词/打斗词/特效词/站位词/承接词）全都往
                # 末尾追加，一圈下来提示词涨到 700+ 字符，场景词被顶到第 9 段之后。
                # 文本编码器对尾部服从度最低，模型只认前几句（画风 + 景别 + 动作），
                # 于是"车厢"这个前提整段失效，背景由模型自由发挥（P9 s20 画成雨夜街道）。
                _parts.pop(_idx)
                prompt = ", ".join(_parts[:2] + [_sp_txt] + _parts[2:])
                print(f"[#198] s{shot.idx} 场景词前移（原第 {_idx + 1} 段 → 第 3 段）："
                      f"{_sp_txt[:60]}", flush=True)
    except Exception as _e:
        print(f"[#198] 场景词兜底失败 s{shot.idx}: {_e}", flush=True)
    # 【#250】风格硬锁：项目 style_lock 必须是第一个词，见 _force_style_head 的现场记录。
    _lk = _style_lock_text(getattr(project, "style_preset", None))
    if _lk:
        # 【#292】部位特写：风格锁里的 "expressive detailed eyes" 是画脸指令，
        # 钉在最前面等于先要求"画一张脸"，后面的"手占满画面"根本压不住（s32 实测）。
        _lk_use = _lk
        try:
            _blob_h = _action_blob(shot) or ""
            if (re.search(r"指节|指尖|手指|掌心|手掌|手腕|拳头|指甲", _blob_h)
                    and not re.search(_FACE_ZH_RE.pattern, _blob_h)):
                _lk_use = re.sub(r",?\s*expressive detailed eyes?,?", ",", _lk).strip(" ,")
        except Exception:
            _lk_use = _lk
        _before = prompt
        prompt = _force_style_head(prompt, _lk_use)
        if prompt != _before:
            print(f"[#250] s{shot.idx} 风格锁补到最前：{_lk_use[:60]}", flush=True)
    # 【#253】实体记忆的 retriever：把**前面镜头已经确认过的状态**带到这一镜。
    # 镜头卡是拆解时定死的静态文本，但片中人物会倒下、会淋湿、道具会换手——
    # 没有这一层，每一镜都在独立想象状态（上镜右手持棍、下镜左手、再下镜没了）。
    _cont = ""
    try:
        from .entity_state import retrieve as _state_retrieve
        _nm0 = [str(x).strip() for x in (json.loads(shot.characters_json or "[]")
                                         if isinstance(shot.characters_json, str)
                                         else (shot.characters_json or [])) if str(x).strip()]
        _pp0 = [str(x).strip() for x in (json.loads(shot.props_json or "[]")
                                         if isinstance(shot.props_json, str)
                                         else (shot.props_json or [])) if str(x).strip()]
        _cont = _state_retrieve(db, shot, _nm0, _pp0)
        if _cont:
            prompt = _cont + prompt
            print(f"[#253] s{shot.idx} 连续性前缀：{_cont[:90]}", flush=True)
    except Exception as _e:
        print(f"[#253] 状态账本取用失败 s{shot.idx}: {_e}", flush=True)
    # 【#263】人体结构兜底：只在正向里补一句"人站在地上"的约束。
    # 老提示词里有"演什么"，没有一句写重心的落点/脚与地面的接触/手臂在躯干延长线上，
    # 于是模型按画册里最抢眼的姿势画——反折腰、浮空、手穿过道具都是这么来的。
    try:
        from .physics_guard import apply_frame as _pg_frame
        # 【#294b】纯物件特写跳过：`physics_guard` 补的是 "anatomically consistent head and
        # neck, symmetric shoulders, the head sits naturally on the shoulders" —— 对物件镜
        # 等于明说"画一个人"。s24 芯片悬浮镜的头顶就是在这一句之后长出来的。
        if not _obj_only_shot(shot, prompt or ""):
            _pf = _pg_frame(prompt, shot)
            if _pf != prompt:
                prompt = _pf
                print(f"[#263] s{shot.idx} 补人体结构约束", flush=True)
    except Exception as _e:
        print(f"[#263] 人体结构兜底失败 s{shot.idx}: {_e}", flush=True)
    # 【#327】2D 族句尾族锚：风格锁在第 1 段，但 Qwen 对尾部也有服从性，
    # 头尾各锚一次才压得住"半写实 → 3D CG"的漂移（P19 单镜实测 11/25 被判 3D）。
    _fam_tail, _fam_neg = _fam_anchor(getattr(project, "style_preset", None))
    if _fam_tail and _fam_tail.split(",")[0].lower() not in (prompt or "").lower()[-200:]:
        prompt = f"{prompt}, {_fam_tail}"
    # 【#198】落库的 prompt 必须等于**实际发给模型的这一串**。
    # 原来 `_record_frame` 记的是 `shot.image_prompt`（拆解落库的原始值），
    # 而运行时兜底（场景词/外形锚词/站位词/特效词/室内天气摘除）全都是在它之后
    # 现拼上去的 —— 于是资产库里看到的那句话，从头到尾不是模型看到的那句话，
    # 排查时最关键的证据一直是错的（P9 s20 就因此一度误判成"场景词没注入"）。
    shot._sent_prompt = prompt
    print(f"[#198] s{shot.idx} 最终正向 {len(prompt)} 字符 | 前段: {prompt[:120]} "
          f"| 尾段: {prompt[-110:]}", flush=True)
    # 手部/物件特写：镜号说明写的"特写"是手，但 Qwen 倾向画成半身举物。
    # 只在画面主体确实不是脸时补一句紧构图（正向、短、不超 token）。
    _low = (prompt or "").lower()
    _size_s = str(getattr(shot, "shot_size", "") or "")
    _facey = any(k in _low for k in ("face", "eyes", "eye ", "pupils", "expression",
                                    "mouth", "gaze", "stare", "glare", "tear", "smile"))
    # 【#203】"是不是脸特写"要看镜头卡的动作，不能看拼好的提示词。
    # 现场 P9 s20：action 是「陈默右手死死扣住方向盘，指节泛白，手臂肌肉紧绷」——纯手部。
    # 但后端往提示词里注入了表演词（gaze fixed / brows knit），"gaze" 命中了 _facey，
    # 于是这一镜被当成脸特写处理：不瘦身、不紧构图，画出来是半身+大脸，空出来的
    # 半个画面被底模用碎玻璃填满（连着三版都有玻璃渣）。判定改看内容源。
    _act_low = (getattr(shot, "subject_action", "") or "").lower()
    _hand_led = bool(_HAND_LEAD_RE.search(_act_low[:12])) and not any(
        k in _act_low for k in ("脸", "眼", "目光", "表情", "嘴", "face", "eyes", "gaze"))
    _hand_focus = _hand_led and any(k in _size_s for k in ("特写", "近景", "close"))
    if _hand_focus:
        _facey = False
    _wide = any(k in _size_s for k in ("全景", "远景", "wide", "establish"))
    # 【2026-12-08】全景/远景的构图必须显式写成"人小、环境大"。
    # 现场：项目 7 s2（全景·车门弹开）出成了一张占满画面的 Q 版大头 + 上方另一个人头，
    # 提示词明明写着 "wide shot, full spatial layout readable"。两个原因叠加：
    #   ① 外形锚词里的整套五官描述逼着模型把脸画大（已在 `_look_tokens` 按景别摘掉）；
    #   ② 没有任何一句正面的话要求"人小" —— 参考图是正面大头特写，
    #      模型很自然地继承了它的景别。这里补一句明确的空间构图，并在负面压掉
    #      "一张图两个构图"的拼贴（duplicate / inset / 两格），它是 i2v 的驱动图，
    #      一旦一图两画面，视频就会照着两个画面去运动。
    _PANEL_NEG = ("multiple panels, split screen, two panels, collage, contact sheet, "
                  "storyboard grid, frame border, inset image, picture in picture, "
                  "duplicate character, two heads, duplicated face, mirrored image")
    # 【#247】空镜不分景别都要压人形：p11 s3 的镜头卡是"雨水顺着倾斜的车窗玻璃蜿蜒而下"
    # （特写、无角色），旧逻辑只在 _wide 分支压人，于是特写在 00005/00007 两版里
    # 都画成了一个男人的大头 —— 空镜不给人形否定，Qwen 必塞一个人。
    if not _wide:
        try:
            _nc = len([x for x in json.loads(shot.characters_json or "[]") if str(x).strip()])
        except Exception:
            _nc = 0
        _src_empty = " ".join(str(getattr(shot, k, "") or "") for k in
                              ("subject_action", "blocking", "state"))
        _local_hand = bool(re.search(r"手|手臂|指节", _src_empty))
        _crowd_hint = bool(re.search(r"众|人群|群众|乘客|围观|一群|许多人", _src_empty))
        if _nc == 0 and not _local_hand and not _crowd_hint:
            # 空镜不能留"主体置中"这种**英雄物件**句式：s3 的镜头卡是"雨水在车窗上流"，
            # 提示词里那句 "main subject centered" 会让模型硬塞一个居中大物件（还带手）。
            prompt = re.sub(r",?\s*main subject centered", "", prompt or "", flags=re.I)
            prompt = _insert_comp(
                prompt, "empty scene, no people at all, unoccupied space, only the environment "
                        "and the objects in frame, still and quiet, a study of texture and light "
                        "on the surface, no single hero object centered")
            _empty_neg = (", person, people, human, figure, silhouette, face, portrait, "
                          "man, woman, head, bust, close-up portrait, hand, hands, arm, "
                          "sleeve, fingers, palm, "
                          # 【#248】00011 实测：写"雨水在车窗玻璃上流"被画成一只手举着雨刷器
                          # ——玻璃 + 往下流 + 竖画幅，Qwen 的先验就是"抓着刮水器擦玻璃"。
                          # 空镜负向必须把"手持工具/器械"整条压掉，否则每版都会长出个杆状物。
                          "windshield wiper, wiper blade, squeegee, mechanical arm, robot arm, "
                          "pole, stick, tool, device, gadget, held object")
            neg = (neg + _empty_neg) if neg else _PANEL_NEG + _empty_neg
    # 【#294b】纯物件特写的构图句单开一档。原来它落在下面的 `elif not _facey` 分支
    # （"the object and the hand fill the whole frame"）或 `_facey` 分支
    # （"extreme close-up on the face"）—— 后者直接把"一张脸"写进正向，s24 反复出人
    # 就是这么来的。物件镜的构图句里不能出现 hand / face 任何一个词。
    _objonly_comp = False
    try:
        _objonly_comp = _obj_only_shot(shot, prompt or "")
    except Exception:
        _objonly_comp = False
    if _objonly_comp:
        prompt = _insert_comp(
            prompt, "extreme close-up on the object, the object fills most of the frame, "
                    "macro product shot, surface detail in sharp focus, water droplets "
                    "on the surface, background heavily out of focus, shallow depth of field")
        neg = (neg + ", " + _PANEL_NEG + ", person, people, human, figure, silhouette, "
                      "face, portrait, bust shot, full body, wide shot") if neg else _PANEL_NEG
    elif _wide:
        # 【2026-12-09 五修】空镜（无人物）走同一支时必须换词：上面那句"character stands
        # small within a large space"会硬塞一个远小人进来 —— Qwen 对"环境 + 有人"的
        # 先验极强，不给否定就必出人。空镜给正向的空场描述，再在负面压掉人影。
        _n_chars_q = 0
        try:
            _n_chars_q = len([x for x in json.loads(shot.characters_json or "[]")
                              if str(x).strip()])
        except Exception:
            _n_chars_q = 0
        if _n_chars_q == 0:
            _comp = ("wide establishing composition of an empty space, no people anywhere, "
                     "the whole layout readable from a distance, strong perspective depth, "
                     "static and still, unoccupied")
            prompt = _insert_comp(prompt, _comp)
            neg = (neg + ", " + _PANEL_NEG + ", person, people, human, figure, silhouette, "
                          "crowd, passenger, driver, face, close-up, portrait") if neg else _PANEL_NEG
        else:
            _comp = ("wide establishing composition, the character stands small within a large space, "
                     "full body visible from a distance, the environment occupies most of the frame, "
                     "strong perspective depth, natural casual posture, feet close together")
            prompt = _insert_comp(prompt, _comp)
            neg = (neg + ", " + _PANEL_NEG + ", close-up, extreme close-up, face fills the frame, "
                          "bust shot, portrait, fighting stance, legs apart, wide-legged stance, "
                          "battle pose, hero pose, dramatic pose, action figure pose") if neg else _PANEL_NEG
    elif _hand_focus:
        # 【#203】手部特写：**不瘦身**，只前置一句"手和方向盘占满画面"。
        # 走过一次 `_tighten_closeup`（真删内容）的版本把方向盘、车厢全删干净了，
        # 模型面对"一只手 + 空背景"直接改画成"人站在飞散的碎玻璃里"（`00016`）——
        # 提示词越空，Qwen 越会用碎片/光斑把画面填满。保留实体、只加构图约束才对。
        _obj = "wheel" if "wheel" in (prompt or "").lower() else "object"
        prompt = _insert_comp(
            prompt, "extreme close-up on the hand, the hand and the "
                    f"{_obj} fill the whole frame, knuckles in sharp focus, "
                    "background heavily out of focus, shallow depth of field")
    elif not _facey and ("hand" in _low or any(k in _size_s for k in ("特写", "近景", "close"))):
        # 物件/手特写：先瘦身，再把紧构图句插到风格词之后（同一条提示词里越靠前越管构图）。
        prompt = _tighten_closeup(prompt)
        # 【2026-12-07 定稿】紧构图只做"前置 + 瘦身 + 压全身"，**不要**去负面压 head/face：
        # 加了 "head, face, portrait, person" 的那一版（`p6_s1_first_00027`）反而更崩——
        # 模型既不敢画脸、又必须画手和纸，最后画出"坐在地上、平板悬在胸前的全身"，
        # 平板上还冒出成片伪字。物件特写的天花板就是"半身 + 手占画面下半部"
        # （`p6_s1_first_00026`：上半身、笔尖压纸、雨窗氛围），这是 Qwen 文生图的现况，
        # 硬压只会换来更差的构图。要真正的"只有手和纸"，得走参考图/局部重绘，另立项。
        _comp = ("extreme close-up framing, the object and the hand fill the whole frame, "
                 "shallow depth of field, no full body, no wide view")
        # 【2026-12-08 现场（项目 7 s26）】瘦身把"两个人"的锚点删干净之后，掐喉特写
        # 变成了"他自己托着下巴"（`p7_s26_first_00007`）——画面里只有一个脖子，
        # 模型只能让手摸自己的。这里补一句最短的人-人关系：手属于甲、脖子属于乙。
        if ("throat" in _low or "neck" in _low) and (
                "two people" in _low or "only two" in _low or _low.count("'s") >= 2):
            _comp += (", one man's hand clamped around another man's throat, "
                      "two different men, the throat belongs to the man being held")
        prompt = _insert_comp(prompt, _comp)
        neg = (neg + ", " + _PANEL_NEG + ", full body, wide shot, wide angle, "
                      "establishing shot, room interior") if neg else _PANEL_NEG
    elif _facey and any(k in _size_s for k in ("特写", "close")):
        # 【2026-12-07】"脸的特写"同样要管构图，只是不能瘦身（脸就是主体）。
        # 原来这里什么都不做，于是 `p6_s2_first_00007`（瞳孔放大·特写）被画成
        # "整条车厢 + 坐着刷平板的全身"，人物占画面不到三分之一，特写意图全丢。
        try:
            _n = len(json.loads(shot.characters_json or "[]"))
        except Exception:
            _n = 1
        # 【#425f】原句 "extreme close-up on the face, the face fills most of the frame,
        # no full body" 会把背景一起抹掉：P47 ep1 s3/s7（近景·林霄）出来就是一张灰底
        # 正脸胸像，接在 s1/s2 的悬崖全景后面，像翻证件照。现在只保留"脸是主体"，
        # 但明确要求头后的空间仍在，并否掉棚拍白底——近景本来就不该是无环境的大头。
        _comp = ("close-up framing, the face is the subject, shallow depth of field, "
                 "the space behind the head stays readable in soft focus, "
                 "natural environment behind the character, not a plain studio backdrop, "
                 "no full body" if _n <= 1 else
                 "tight close-up, both characters large in frame, upper bodies only, "
                 "no full body")
        prompt = _insert_comp(prompt, _comp)
        neg = (neg + ", " + _PANEL_NEG + ", full body, wide shot, wide angle, "
                      "tiny distant figure") if neg else _PANEL_NEG

    try:
        _p = json.loads(task.params_json or "{}")
    except Exception:
        _p = {}
    try:
        _nchar_all = len(json.loads(shot.characters_json or "[]"))
    except Exception:
        _nchar_all = 1
    init, denoise, init_from = None, 0.0, ""
    # 【2026-12-12】previz 反哺首帧：3D 视口里手工摆过的人物朝向/站位（"应用"按钮）
    # 要真的作用到画面，唯一可靠的办法是把那张 previz 图当 img2img 的底图——
    # 构图（谁在画面哪一侧、朝哪、机位多高）由它锁死，材质与五官交给提示词重画。
    # 优先级排在所有 init 分支前面：用户明确点了"应用"，就不该再被场景锚图盖掉。
    # denoise 0.55 是"守站位、放风格"的折中——低于 0.45 会把体块灰皮与圆柱手留在画面上，
    # 高于 0.7 人物又会自己挪位置，等于白调。
    # denoise 分档实测（2026-12-12，s3 车内双人）：
    #   0.55 = 只把灰模轻微上色，出来还是"黏土渲染"，脸和衣服都没落地；
    #   0.82 = 站位/机位/朝向仍然是 previz 那一套，材质、脸、车厢细节全部重画 —— 这才是"微调"。
    # 所以默认 0.82；想更贴近原图就把 previz_denoise 往下调（0.6–0.7 之间能保住灰模的影子）。
    if frame_type == "first" and _p.get("previz_init"):
        _pz = latest_previz3d(db, shot.id)
        if _pz and Path(_pz.file_path).is_file():
            init, denoise, init_from = _pz.file_path, float(
                _p.get("previz_denoise") or 0.82), "previz 3D 站位图"
            # 【#230】纸面合成镜：previz 里那块纸板要糊掉再当 init。
            # 不糊的话模型会照着白板画一张大纸，合成纸只能盖住它中间，
            # 结果就是"两层纸 + 旧标题露在上面"（s4 的 00011/00013/00015/00016 都是这个病）。
            if _p.get("prop_blank") or prop_blank or getattr(shot, "_prop_blank", False):
                try:
                    from . import paper_compose
                    _side = Path(_pz.file_path).with_suffix(".json")
                    _sq = (json.loads(_side.read_text(encoding="utf-8"))
                           .get("prop_quads") or []) if _side.is_file() else []
                    if _sq and len(_sq[0].get("quad") or []) == 4:
                        _bp = Path(_pz.file_path).with_name(
                            Path(_pz.file_path).stem + "_noprop.png")
                        paper_compose.blank_prop(_pz.file_path, _sq[0]["quad"], _bp)
                        init, init_from = str(_bp), "previz 3D 站位图（道具已抹）"
                        print(f"[previz-init] s{shot.idx} 道具体块已抹除：{_bp.name}", flush=True)
                except Exception as _e:
                    print(f"[previz-init] 抹除道具失败，用原图：{_e}", flush=True)
            print(f"[previz-init] s{shot.idx} 以 previz 当底图：{Path(init).name} "
                  f"denoise {denoise}", flush=True)
    if not init and frame_type == "end" and shot.first_frame_path and Path(shot.first_frame_path).exists():
        init, denoise, init_from = shot.first_frame_path, END_FRAME_DENOISE, "本镜首帧"
    elif not init and frame_type == "first" and _p.get("chain_from_prev"):
        prev = db.scalars(select(Shot).where(
            Shot.episode_id == shot.episode_id, Shot.idx == shot.idx - 1)).first()
        if prev is not None and (prev.scene_name or "") == (shot.scene_name or ""):
            for cand in (prev.end_frame_path, prev.first_frame_path):
                if cand and Path(cand).exists():
                    init, denoise, init_from = cand, QWEN_CHAIN_DENOISE, f"上一镜 s{prev.idx}"
                    break
    elif not init and frame_type == "first" and _p.get("keep_composition") \
            and shot.first_frame_path and Path(shot.first_frame_path).exists():
        init, denoise, init_from = shot.first_frame_path, 0.5, "本镜上一版"
    # 【2026-12-08 四修·全景用场景资产图当 init】
    # 前面四版 s2（纯文生图，参考图从"立绘+场景"到"只有场景"）全部失败在同一个点：
    # 空间关系每次重掷，顶灯亮不亮全看运气。资产图本身已经画对了（暖灯带 + 冷蓝车窗 +
    # 金属座椅 + 纵深过道），只要让它当 init、只把人物"画进去"，环境一致性就是确定的。
    # 这与"拿脸锁图当 init 会锁死大头构图"不同：这里锁死的正是我们想锁的环境。
    # 画幅差（16:9 锚图 vs 9:16 首帧）用 cover 中心裁切解决，不拉伸。
    # 【#204k 2026-12-11】用户口径升级："没有资产图的才用文生图。"
    # 原来道具 init 只给"画面里零角色"的镜，于是 s20（手紧握方向盘、画面里没有别人）
    # 这种"人物在场但主体是物件"的特写又落回文生图。现在放宽到物件镜，但加一条：
    # 本镜 props_json 必须非空，避免把"死亡登记簿"的资产图锚到方向盘上。
    _has_prop = False
    try:
        _has_prop = bool(json.loads(getattr(shot, "props_json", "") or "[]"))
    except Exception:
        _has_prop = False
    _objinit_ok = False
    try:
        # 【#294b】纯物件特写（拆解层已落 "object only, no person in frame"）走道具图当 init：
        # 这类镜提示词里没人、blocking 也没有"主体："前缀，`_prop_subject_shot` 一律判否，
        # 所以之前根本用不上道具图。s24「芯片悬浮」因此只能纯文生图，NAG 抬到 7.0 也只是
        # 从"大脸+芯片"变成"全身+悬浮芯片"，人始终去不掉。让资产图负责构图，人才进不来。
        _objinit_ok = "object only, no person in frame" in (prompt or "").lower()
    except Exception:
        _objinit_ok = False
    _prop_ok = bool(_has_prop and (_prop_subject_shot(shot) or _objinit_ok))
    if not init and frame_type == "first" and _p.get("prop_init") is not False \
            and (_nchar_all == 0 or _prop_ok):
        # 物件镜：纸类道具的资产主图当 init，纸的大小/位置/朝向固定
        try:
            _pinit = _prop_init_image(db, shot, save_root, qw, qh)
            if _pinit:
                init, denoise, init_from = str(_pinit), float(
                    _p.get("prop_denoise") or 0.62), "道具资产图"
        except Exception as _e:
            print(f"[prop-init] s{shot.idx} 接入失败: {_e}", flush=True)
    # 【#204j 2026-12-11】用户口径："有参考图或首尾帧的情况下，应该用 img2img 的方式，
    # 而不是文生图。"——只要存在**形状对得上的锚图**，就走 img2img 让画面落到既定环境里，
    # 不再每次重掷空间关系。
    # 景别分档（锚图是场景主图，视角是"站进去看"的全景，只能喂给容纳得下环境的景别）：
    #   · 全景/远景：denoise 0.85（环境骨架保留，人物由参考图 + 提示词画进去）
    #   · 中景：denoise 0.92（环境只当空间骨架，人物占比更大，重画力度要够）
    #   · 近景/特写：**不喂**。场景主图那种大视角当 init，特写会被锁成"空镜 + 一颗头"，
    #     这是 2026-12-07 实测过的老坑（脸图/场景图当 init → 正面大头 + 白底）。
    _sz_now = str(getattr(shot, "shot_size", "") or "")
    _is_wide = _wide
    _is_mid = (not _is_wide) and any(k in _sz_now for k in ("中景", "medium"))
    if not init and frame_type == "first" and _p.get("scene_init") is not False \
            and _nchar_all < 2 and (_is_wide or _is_mid):
        try:
            _sinit = _scene_init_image(db, shot, save_root, qw, qh)
            if _sinit:
                _dn = float(_p.get("scene_denoise") or 0.85)
                if _is_mid:
                    _dn = float(_p.get("scene_denoise_mid") or 0.92)
                # 【#347 三轮】画风会顺着 init 传染：场景板是"建立镜头"的定妆照，
                # 它要是出成写实（SDXL 把 2.5D 厚涂读成照片级），denoise 0.85 留着
                # 六成结构也留着六成质感，首帧照样写实，QC 判"画风跑偏"，反复重出无解。
                # 非写实风格族一律把场景锚当"弱锚"用：denoise 抬到 0.92，
                # 空间骨架还在（透视/货架/柜台位置不变），但质感交回给提示词的 2D 词重画。
                # 写实族维持 0.85 —— 那张图的质感正是要继承的东西。
                try:
                    _fam_init = style_family(getattr(project, "style_preset", None) or "")
                except Exception:
                    _fam_init = ""
                _soft_dn = float(_p.get("scene_denoise_soft_family") or 0.92)
                if _fam_init and _fam_init != "photo" and _dn < _soft_dn:
                    _dn = _soft_dn
                init, denoise, init_from = str(_sinit), _dn, "场景资产图"
        except Exception as _e:
            print(f"[scene-init] s{shot.idx} 失败: {_e}", flush=True)
    # 【#287】近景/特写改锚「角色定妆正脸」（用户 2026-12-16 拍板）。
    # 原先是「同角色同景别、上一张 QC 过的首帧」——错误会复利：P14 里 s21 出了一张
    # 低机位小腿，后面 s22–s25 同角色同景别一路接着锚，五镜全是腿靴。定妆照只含这个人，
    # 不带别人的错误姿势；身份由参考图（脸锁 + 立绘）负责，init 只负责给一个正脸构图，
    # 所以 denoise 可以抬到 0.80，让背景按提示词重画（否则会把白底一起继承）。
    # 【#292】部位特写（手/指/掌/腕/拳/脚）**不能**拿"角色定妆正脸"或"同角色近景锚"
    # 当 init：那两张图里主体就是一张脸，denoise 0.60–0.80 也压不掉构图，P14 s32
    # （掐掌心）连续 8 版全是苏芮大头照就是这么来的。这一档只走纯文生图 +
    # 立绘参考图（服装配色），景别由提示词里写死的「只手占满画面」决定。
    _part_anchor_skip = False
    _pure_part = False
    # 【#412】这一档是"脸特写/近景 + 机位变体"：它的意图是**构图交给提示词**（见 #294b）。
    _loose_face = False
    try:
        _blob_p = _action_blob(shot) or ""
        _part_anchor_skip = bool(
            _PORTRAIT_PART_RE.search(_blob_p)
            and _PART_ANATOMY_RE.search(_blob_p)
            and not re.search(_FACE_ZH_RE.pattern, _blob_p)
            and not _FACE_CUE_RE.search(_blob_p))
        if _part_anchor_skip:
            _pure_part = True
            print(f"[#292] s{shot.idx} 部位特写：跳过定妆正脸/近景锚，改纯文生图", flush=True)
        # 【#293】"人物 + 局部动作 + 道具"的特写（s10「双手攥着文件、指节发白、眼神惊骇」）：
        # 定妆正脸当 init 一定出成胸像大头（文件、手全没了），可不该因此去掉人。
        # 这一档同样跳过锚图，改纯文生图 + 脸锁/立绘参考图，让"双手+物件"由提示词驱动。
        if not _part_anchor_skip and _prop_part_mix(shot):
            _part_anchor_skip = True
            print(f"[#293] s{shot.idx} 手+物件+表情的特写：跳过人像锚，纯文生图", flush=True)
        # 【#294b】脸特写 + 非正面机位变体：连定妆正脸 init 一起跳过。
        # 实测把 denoise 从 0.80 抬到 0.88 也没用——s21/s28 依旧画回正面胸像，
        # 因为 init 本身就是一张正面对称平光的证件照，画面结构 100% 由它决定。
        # 构图必须交给提示词，身份交给脸锁参考图（t2i 分支会把脸图当 image_1/image_2 编码）。
        if not _part_anchor_skip and _face_anchor_loose(shot, prompt):
            _part_anchor_skip = True
            _loose_face = True
            print(f"[#294b] s{shot.idx} 机位非正面：跳过定妆正脸锚，改纯文生图+脸锁参考",
                  flush=True)
    except Exception:
        pass
    # 【#413】近景空镜锚（用户 2026-12-30 拍板 A 方案）：场景板是"建立镜头"的全景，
    # 拿它当近景 init 只会把构图锁成"人站在海边的小全身"；定妆正脸锚能收进近景，
    # 但棚拍底与角色卡粗布衣会一起带进来。于是把"构图"和"环境"拆成两张图：
    # 先按近景机位拍一张**没人的海畔空镜**（`scripts/gen_closeup_plate.py`），
    # 再用它当 init 把人画进去。这张底板按**项目**登记（`assets/p<pid>_closeup_plate.png`），
    # 同场景若要单独一张，命名 `p<pid>_closeup_s<scene_no>.png` 优先级更高。
    # 只给"单人 + 近景/特写 + 不是物件镜"的镜用。
    # 【#413b 实证】denoise 0.62 / 0.85 两版都**完全不长人**（出图和底板几乎一样），
    # 用 `scripts/probe_closeup_cfg.py` 同一张底板对照 cfg ∈ {1.0,2.5,3.5} 才找到根因：
    # img2img 那条链路 cfg 被钉在 1.0，正向提示词只有 1 倍引导，构图 100% 由 init 决定
    # —— init 是空镜就出空镜。cfg 3.5 + denoise 0.90 第一次出"近景人像 + 海景"。
    # 所以这一档单独抬 cfg（见 `I2I_CFG_CLOSEUP`），denoise 定 0.90。
    if not init and frame_type == "first" and _p.get("closeup_anchor") is not False \
            and _nchar_all == 1 and not _is_wide and not _is_mid \
            and not _part_anchor_skip \
            and not _obj_only_shot(shot, prompt):
        try:
            _cup = _scene_closeup_image(db, shot, save_root, qw, qh)
            if _cup:
                init, denoise, init_from = str(_cup), float(
                    _p.get("closeup_denoise") or 0.90), "近景空镜锚"
                # 【#413c】这一档必须回到"镜头卡原文"（`shots.image_prompt`），
                # 不能用运行时装配出来的超长 prompt：cfg 抬到 3.5 后每一句都真的参与，
                # 而运行时那版把过肩/侧脸/仰俯等相互矛盾的镜头词全叠在一起，实测直接
                # 退回纯空镜（s2 00022/00024 两张）。探针用镜头卡原文 + cfg3.5 + 0.90
                # 稳定出"近景人像 + 海景"。
                _plain = str(getattr(shot, "image_prompt", "") or "").strip()
                if _plain:
                    prompt = _plain
                # 注意：**不要**在这里追加"人物居中"的构图句。负面词表里有
                # `perfectly centered portrait`（防证件照），cfg 抬到 3.5 后负向真正参与，
                # 正向写"centred"会和它正面打架 —— 实测加这句直接退回纯空镜。
                print(f"[#413] s{shot.idx} 近景空镜锚：{Path(_cup).name} "
                      f"denoise {denoise} cfg {I2I_CFG_CLOSEUP} "
                      f"prompt=镜头卡原文({len(prompt)} 字)", flush=True)
        except Exception as _e:
            print(f"[#413] s{shot.idx} 近景空镜锚失败: {_e}", flush=True)
    if not init and frame_type == "first" and _p.get("near_anchor") is not False \
            and _nchar_all == 1 and not _is_wide and not _is_mid \
            and not _part_anchor_skip \
            and not _obj_only_shot(shot, prompt):
        try:
            # 背景板：拿场景 init（已按画幅裁好）当"脸后面的空间"，
            # 顺手做掉定妆照的白底（见 _portrait_anchor_image 里的 #287c）
            _bgp = None
            try:
                _bgp = _scene_init_image(db, shot, save_root, qw, qh)
            except Exception:
                _bgp = None
            _pimg = _portrait_anchor_image(db, shot, save_root, qw, qh, prompt,
                                           bg=str(_bgp) if _bgp else None)
            if _pimg:
                _dn = float(_p.get("portrait_anchor_denoise") or 0.80)
                # 【#294b】机位变体非正面 → 放松锚（见 _face_anchor_loose）
                if _face_anchor_loose(shot, prompt):
                    _dn = max(_dn, 0.88)
                    print(f"[#294b] s{shot.idx} 机位变体非正面：锚 denoise 抬到 {_dn}",
                          flush=True)
                init, denoise, init_from = str(_pimg), _dn, "角色定妆正脸"
                # 定妆照的先天缺陷是干净背景：Qwen 的负向节点是 ConditioningZeroOut（cfg 2.5），
                # 写 "white background" 进负向等于没写，只能正向把"脸后面是什么"说出来。
                try:
                    _env_txt, _ = _scene_env_split(db, shot)
                except Exception:
                    _env_txt = ""
                if _env_txt:
                    prompt = (prompt.rstrip(" ,.") +
                              f", the space around the subject is {_env_txt}, "
                              "environment visible behind the head, natural depth of field, "
                              "not a plain studio backdrop")
                print(f"[#287] s{shot.idx} 改锚定妆正脸：{Path(_pimg).name} "
                      f"denoise {denoise}", flush=True)
        except Exception as _e:
            print(f"[#287] s{shot.idx} 定妆正脸锚失败: {_e}", flush=True)
    # 【#204j】没有定妆图可锚时，退回"同角色上一张 QC-pass 首帧"当 init。
    # 这是把用户口径落在最后一档景别上——整片 22 镜里 17 镜是近景/特写，只要它们还走
    # 纯文生图，"脸不像"就会一直复发。
    if not init and frame_type == "first" and _p.get("near_anchor") is not False \
            and _nchar_all == 1 and not _is_wide and not _is_mid \
            and not _part_anchor_skip \
            and not _obj_only_shot(shot, prompt):
        try:
            _nid = _near_anchor_image(db, shot)
            if _nid:
                init, denoise, init_from = _nid, float(
                    _p.get("near_anchor_denoise") or 0.60), "同角色同景别锚"
        except Exception as _e:
            print(f"[near-anchor] s{shot.idx} 失败: {_e}", flush=True)
    # 【#204k】最后一档兜底：只要还有资产图，就不该落到纯文生图。
    # denoise 0.93 表示"只借同一个车厢的材质、光源方向和色调"，构图几乎完全交给提示词——
    # 它不锁构图，但能保证特写里的座椅纹路、车窗冷光、顶灯暖调跟全景同一套。
    #
    # 【#342】但**空镜特写**必须跳过这一档：P21 s24 是「便利店电子屏数字跳变·特写」，
    # 场景弱锚把场景板（收银台+两排货架的全景）当 init，denoise 0.93 也压不住那张图里的
    # 空间布局，连出两版都是同一张收银台全景（QC 三次判"要特写、画面接近全景"）。
    # 空镜特写本来就没有人要对脸，构图必须完全由提示词决定。
    _soft_closeup_skip = bool(
        _nchar_all == 0
        and any(k in str(getattr(shot, "shot_size", "") or "") for k in ("特写", "近景")))
    if not init and frame_type == "first" and _p.get("scene_init") is not False \
            and _nchar_all <= 1 and not _soft_closeup_skip:
        try:
            _soft = _scene_init_image(db, shot, save_root, qw, qh)
            if _soft:
                _dn_s = float(_p.get("scene_denoise_soft") or 0.93)
                # 【#412】"跳过定妆锚改纯文生图"这一档（单人近景/特写 + 机位变体）不能
                # 在这里被场景图悄悄接管：0.93 仍会把场景板的**全景空间布局**带过来，
                # 于是每张"近景"都被画成"人站在全景里的小全身"（P45 ep1 s2 连出三版）。
                # 这一档只借色调与光位，denoise 抬到 0.97 —— 构图真正由提示词决定。
                if _loose_face:
                    _dn_s = max(_dn_s, float(_p.get("scene_denoise_loose") or 0.97))
                    print(f"[#412] s{shot.idx} 单人近景/特写：场景图只当色调底，"
                          f"denoise 抬到 {_dn_s}", flush=True)
                init, denoise, init_from = str(_soft), _dn_s, "场景弱锚"
        except Exception as _e:
            print(f"[scene-soft] s{shot.idx} 失败: {_e}", flush=True)
    # 【2026-12-07】画面内零伪字：陈默手里永远有"平板"，模型一定会往屏幕上糊字
    # （`p6_s2_first_00009`：屏幕上是成片绿色伪英文）。用户对伪字是零容忍，
    # 这里统一在负面里压掉"文字类"内容——屏幕只允许有柔光/色块。
    # 【#390b】先判这一镜是不是"屏幕读数镜"：是的话，"numbers/words"这些通用负向词
    # 会直接把 00:00 也一起压掉（模型被禁止画数字，只能画一块红牌或干脆空白），
    # 所以读数镜改用不含 numbers 的那套。
    _readout_src = " ".join(str(getattr(shot, k, "") or "") for k in
                            ("subject_action", "state", "exit_state", "exit_state_cn",
                             "image_prompt", "key_frame_prompt", "video_prompt"))
    _is_readout = bool(_READOUT_RE.search(_readout_src))
    neg = (neg + (", subtitles, ui labels, watermark, gibberish writing, logo, "
                  "gibberish characters, printed words"
                  if _is_readout else
                  ", text, letters, words, numbers, subtitles, ui labels, watermark, "
                  "gibberish writing, logo")) if neg else neg
    # 【2026-12-08 二修】上面那套词压的是"字幕/UI"，压不住**道具材质上的印刷体**：
    # s16 的黄报告整页被画满乱码汉字。对纸面/屏幕类道具做两层治理——正向把纸面写成
    # "空白干净无字"，负向补"纸面印刷体/手写笔画/填满的表格线"。正向比负向更管用，
    # 但两层一起上才稳（实测只加负向时模型改成"很淡的铅笔字"，仍然看得见）。
    _papers = _paper_prop(db, shot)
    # 【2026-12-08】特写/近景先摘掉"这一镜没用到的道具"：s22 掐喉特写里凭空多出
    # 一张黄报告，模型为了装下它把镜头拉开、补了一组持纸场景。放在 `_paper_prop`
    # 之前做，删掉的道具同时从 `_papers` 里剔除，否则下面又会把它"补"回句尾。
    _dropped: list[str] = []
    _size_sz = str(getattr(shot, "shot_size", "") or "")
    if any(k in _size_sz for k in ("特写", "近景", "close")):
        prompt, _dropped = _drop_unused_props(db, shot, prompt)
        if _dropped:
            _papers = [p for p in _papers if p not in _dropped]
    if _papers:
        _ptxt = _papers[0]
        # 先把"这张纸被写成平板"的说法掐掉（`handheld tablet with glitching interface`），
        # 否则模型画的是发光设备，纸上写字这条链路就无从下手。
        prompt = _paper_not_screen(prompt)
        if _DEVICE_SCREEN_RE.search(_ptxt):
            # 【#390b】读数镜例外（见 `_READOUT_RE` 注释）：不压空白，改成"黑玻璃 + 一行
            # 七段红色数码"，且负向不压数码。
            if _is_readout:
                prompt = (prompt.rstrip(" ,.") +
                          ", the panel carries one line of seven-segment red numerals "
                          "at its centre, evenly spaced and legible, the glass around "
                          "them is black and unlit")
                neg = (neg + ", " + _SCREEN_NEG_READOUT) if neg else _SCREEN_NEG_READOUT
            else:
                # 屏幕类仍然要"不显示内容"：屏幕上的字属于后期字幕层，不归底模画。
                _blank = _paper_blank(_ptxt)
                if _blank and _ptxt in prompt:
                    prompt = prompt.replace(_ptxt, _blank)
                elif _blank:
                    prompt = (prompt.rstrip(" ,.") + ", " + _blank)
                neg = (neg + ", " + _SCREEN_NEG) if neg else _SCREEN_NEG
        else:
            # 【#196 用户口径】"文字既然可以通过模型直接生成，之前的程序生成可以删除"。
            # 纸类不再抹成空白纸：把正文原文（正面/背面按镜头朝向选）连同"字要正确、
            # 贴合纸面透视"一起写进正向，反向只压伪字，不再压"写字"本身。
            _pf = _paper_texts(db, shot)
            _front = _pf[0][1] if _pf else ""
            _back = _pf[0][2] if _pf else ""
            _face0 = _paper_face_of(shot)
            _want = (_back or _front) if _face0 == "back" else _front
            if _want and _want not in (prompt or ""):
                prompt = (prompt.rstrip(" ,.") +
                          f', the sheet carries legible Chinese characters "{_want[:12]}", '
                          "characters correct and sharp, printed in a straight row that "
                          "follows the paper surface, wide clean margins")
            neg = (neg + ", " + _PAPER_FAKE_NEG) if neg else _PAPER_FAKE_NEG
        # 【2026-12-09 用户口径】「人看纸，看到的是有字的那面；背面有没有字看情况」。
        # 朝向必须由本镜动作决定，否则模型会随手把有字的正面甩给镜头、或者把两面
        # 画成同一面。这里把"哪一面朝观众"写进提示词（贴字环节按同一个面选文本）。
        _face = _paper_face_of(shot)
        if _DEVICE_SCREEN_RE.search(_ptxt):
            pass
        elif _face == "back":
            # 【#196】原来这条写的是 "the surface is clean and unprinted"——和上面
            # "纸上要写字"直接打架，模型只能折中：写一行标题 + 一屏看不清的小字。
            # 现在按"有字的那面朝上"来说，只约束朝向与可读性。
            prompt = (prompt.rstrip(" ,.") +
                      ", the sheet is turned over so its reverse side faces the camera, "
                      "flat and fully visible, the characters on this side read upright "
                      "and are never mirrored or cropped")
        else:
            prompt = (prompt.rstrip(" ,.") +
                      ", the sheet faces up toward the camera, flat and fully visible, "
                      "the characters read upright and are never mirrored or cropped")
    # 【2026-12-08 三修】光靠"道具描述+负面"压不住屏幕伪字，因为**动作句本身在要求写字**。
    # 项目 7 s21 的提示词原文是 `walkie-talkie screen displays rapidly scrolling green
    # numbers counting down` —— 模型忠实执行了这句话，屏幕上就是一串绿色乱码数字。
    # 只有把"屏幕显示 XX"这一动作改写成"屏幕泛光、不显示内容"，伪字才可能归零；
    # 真正的倒计时数字属于后期合成层（字幕/贴图），不归底模画。
    # 【#390b】读数镜跳过这一步：它会把"屏幕显示 XX"整句改写成"面板空白无字符"，
    # 反而把刚写进去的七段数码否掉；读数镜的伪字由上面那套（不含 numbers 的）负向压。
    if not _is_readout:
        prompt = _screen_show_blank(prompt)
    # 【#278e】手持道具的比例/解剖守卫。P13 实测：props 修对之后手机确实是手机了，
    # 但 s7/s9 出的是"一只巨大的手托着一块悬浮的手机贴在画面上"——因为动作句写
    # "turns phone screen toward camera"，模型就把道具当近景贴纸单独画一遍。
    # 这里补一句解剖连续性约束，只在"有人 + 手持道具 + 不是纸类"时生效。
    if _nchar_all >= 1 and not _papers:
        try:
            from .script_service import _is_handheld_prop
            _hh_names = [str(x).strip() for x in json.loads(getattr(shot, "props_json", "") or "[]")
                         if str(x).strip()]
            _hh_hit = [x for x in _hh_names if _is_handheld_prop(x)]
        except Exception:
            _hh_hit = []
        if _hh_hit:
            prompt = (prompt.rstrip(" ,.") +
                      ", the handheld object is held in one hand at natural human scale, "
                      "the arm reads continuous from shoulder to fingertips, fingers wrap "
                      "around the object instead of hovering beside it, hands proportional "
                      "to the body, no cut-out or pasted-on object")
            neg = (neg + ", oversized hand, giant fingers, floating object, cut-out sticker, "
                          "object pasted on top of the frame, hand detached from the arm") \
                if neg else neg
    # 【#280b】角色板"随身道具"面板泄漏：角色设计板右下角有一格 accessory（耳机/手表/
    # 钱包/钥匙/便签/笔），首帧一旦把整张板当参考图喂进去，模型就把耳机当成本人的
    # 招牌配件——P13 全片 20 多镜里林默耳朵上一直挂着耳机，剧本里根本没有这件东西。
    # 只在"本镜道具清单没点名这件东西"时压，避免把真需要耳机的镜压掉。
    if _nchar_all >= 1:
        try:
            _prop_names_low = " ".join(
                str(x) for x in json.loads(getattr(shot, "props_json", "") or "[]")).lower()
        except Exception:
            _prop_names_low = ""
        _acc_neg, _acc_pos = [], []
        for _zh, _en in (("耳机", "headphones"), ("耳麦", "headset"),
                         ("手表", "wrist watch"), ("钱包", "wallet")):
            if _zh in _prop_names_low or _en in _prop_names_low:
                continue
            _acc_neg.append(_en)
        if _acc_neg:
            neg = (neg + ", " if neg else "") + (
                ", ".join(_acc_neg) +
                ", headphones on head, headphones around neck, earphones, earbuds, "
                "wristwatch, smartwatch, wallet held in hand")
            prompt = (prompt.rstrip(" ,.") +
                      ", wears only the clothing described here and no accessory taken from "
                      "the character sheet's accessory panel, bare ears, empty wrists")
    # 同理，"突然的冷暖对比"这类叙事句不是光位（项目 7 s2）。这里再兜一次：
    # 存储的 image_prompt 是早前组装的，模板侧改了也追不到存量镜头。
    try:
        from .script_service import _light_detemporal
        prompt = _light_detemporal(prompt)
    except Exception:
        pass
    # 【2026-12-08】"背景凭空加元素"第三道保险：场景与提示词都没有火时，压掉火/烟/
    # 橙色主光。s22 的橙光根因是 light 槽的承接叙事（已在 script_service 修掉），
    # 这里防的是模型自己脑补"上一镜烧起来了"。
    if not any(k in _low for k in ("fire", "flame", "burn", "spark", "smoke",
                                   "explosion", "ember", "torch", "candle")):
        # 【2026-12-08 二修】原来这里压的是 `orange glow`，结果把**暖黄顶灯**也一起压了。
        # 现场：项目 7 的场景资产 `light` 明明写着 "dim yellow overhead fluorescent lights"，
        # 全片却一处暖光都打不出来，画面清一色灰蓝（s2/s3 连续多版）。
        # 暖黄灯光在语义上就是 orange/yellow glow，泛压等于自断光源。
        # 收窄成"火/烟/天空"这些真正的火场特征，火色本身仍由 fire/flames/sparks 兜住。
        neg = (neg + ", fire, flames, sparks, explosion, smoke, embers, burning orange sky, "
                      "orange fire glow, wall of fire, blurred orange background") \
            if neg else neg
    # 【2026-12-08】多人镜人数硬约束（项目 7 s3）：提示词写的是"林默 + 乘客"两人，
    # 出图却站着三个同款黑发青年——底模对 "two people in frame" 不买账，会自己加
    # 一个背景路人。负向压掉"第三人/人群"，正向由 _multi_layout_hint 写 only N people。
    if _nchar_all > 1:
        neg = (neg + ", three people, four people, extra person, background person, "
                      "crowd, bystander, group photo, crowd of people") if neg else neg
    # 【#357】单人镜同样要压"背景多出来的人"：P22 s5（阿俊一人在店里）出图时
    # 柜台后站着一个戴耳机的陌生男生，QC 的 people 项只能"数到 2 人，需人工确认"。
    # 单人镜此前没有任何人数负向词，模型就把场景主图里的路人一起画进来。
    elif _nchar_all == 1:
        neg = (neg + ", second person, background person, passerby, stranger, "
                      "silhouette of another person, shop assistant, duplicate figure, "
                      "crowd, two people") if neg else neg
    # 【#357】正向着装是深蓝、夜景里却被画成纯黑（P22 s6/s10：阿俊 17 岁深蓝校服，
    # QC 判 identity「上衣要深蓝/白，画面是黑色外套」）。深蓝在钨丝灯下会被底模
    # 一路压成黑西装，正向写十遍 "dark navy" 也不如负向把"黑西装"这条路径堵掉。
    _p_low = str(getattr(shot, "image_prompt", "") or "").lower()
    if "navy" in _p_low and ("blazer" in _p_low or "uniform" in _p_low or "suit" in _p_low):
        neg = (neg + ", black suit, black blazer, charcoal suit, black jacket") if neg else neg
    # 【#279d】空镜（动作写"空镜/空无一人"且名单为空）里不许出现人。
    # P13 s1/s18 两镜都是"空镜"卡，出图却站了一个人（模型把场景主图里的路人一起画进来）。
    if _nchar_all == 0 and any(k in str(getattr(shot, "subject_action", "") or "")
                               for k in ("空镜", "无人", "没有人", "空无一人", "空场")):
        neg = (neg + ", person, people, human figure, silhouette of a person, face, "
                      "shopper, background person, crowd") if neg else neg
        # 【#279d 二修】P13 s18 加了负向人像词后，出图变成"半张脸怼镜头"——动漫底模
        # 把 "close-up" 直接理解成"人物脸部特写"。空镜的 close-up 其实是"贴着环境拍"，
        # 所以把景别词改写成不含人物的说法。
        # 【#295 修】这里原来写死 "tight framing on the empty shelving"——那是超市货架镜
        # 的措辞，用在 P14 s9（露天站台空镜）上等于让模型画一排货架，出图成了
        # "铁架后面一张巨脸"。改成通用空镜句，并显式写"画面里没有人"。
        if "close-up" in prompt:
            prompt = re.sub(r"\bclose[- ]up\b",
                            "tight framing on the empty space, shallow depth of field, "
                            "no people in frame, the location itself is the subject",
                            prompt)
    # 【2026-12-07】首帧默认**纯文生图**，不拿任何已有帧当 init。
    # 原来无条件"上一镜帧 → 本镜上一版"两级回退，导致一次坏图（分格/畸形）被
    # 逐版继承、越修越像，永远回不来：s5 的 00007/00008/00009 三版构图几乎逐像素一致，
    # 而同一提示词纯文生图（诊断 `qdiagp_A`）一次就正常。
    # 需要保持构图/承接上一镜时，用 params.keep_composition / params.chain_from_prev 显式开启。

    # 【#194】镜内有"要读出内容"的道具时：摘掉负向里的禁字词 + 正向补中文原文，
    # 交给 Qwen-Image 自己渲染（实测一次写对 5 个中文字，且透视/材质都对——
    # 这正是"网上 AI 短剧文字正常"的做法：文字由原生双语渲染模型直出，不是程序贴）。
    # 纸类已在上面按正反面写过一次；这里只处理"非纸类的带字道具"（书册、牌子、票证）。
    _tp = [] if _papers else _text_props(db, shot)
    if _tp:
        neg = neg_allow_text(neg)
        _clause = _text_clause(_tp)
        if _clause and _clause.strip() not in (prompt or ""):
            prompt = (prompt or "") + _clause

    # 【#294】镜型负向（文章第三层：哪类画面容易坏在哪）。手/物件/脸/场景/全景
    # 各补一小段，总量仍压在 40 词内，避免"压太宽 → 画面发灰变木"。
    neg = _neg_add_kind(neg, shot, prompt)

    # 【P44·2026-12-29】角色圣经反向：肤色/鞋/面料/束发/儿童比例。
    # 放在镜型负向之后、机位变体之前——机位词是正向的，负面这里只做"堵路"。
    _bn = _bible_neg_for_shot(db, shot)
    if _bn:
        neg = (neg + ", " + _bn) if neg else _bn

    # 【#294b】单人正脸特写：补机位变体与干净表情词（破"同图脸"）
    _fv = _face_variety_clause(shot, prompt or "")
    if _fv and _fv.split(",")[0] not in (prompt or ""):
        # 不能追加在句尾：Qwen 的文本编码对靠后的短语权重极低，实测追加到末尾时
        # s21/s28 仍是同一张正面照。机位词要**紧跟景别**（close-up 之后立刻说角度）。
        _pl = [x.strip() for x in (prompt or "").split(",") if x.strip()]
        _at = None
        for _i, _seg in enumerate(_pl):
            if any(k in _seg.lower() for k in ("close-up", "close up", "near shot",
                                              "medium close", "extremely close")):
                _at = _i + 1
                break
        if _at is None:
            prompt = (prompt or "").rstrip(" ,.") + ", " + _fv
        else:
            prompt = ", ".join(_pl[:_at] + [_fv] + _pl[_at:])

    # 【P44·2026-12-29】首帧也上景别硬约束（与合成图的 `_plate_prompt` 同一口径，
    # 头尾各钉一次）。此前只有合成图走 `_plate_size_clause`，首帧的中景靠镜头卡的
    # "medium shot" 一个词，9:16 竖幅下被场景空间词一路拉成全景——
    # 用户看到的"人物细节对不上"，有一半是**人只剩三成画高、脸只有几十像素**，
    # 根本没法比对。景别不对，身份返修就无从验收。
    try:
        _szc, _szn = _plate_size_clause(shot)
    except Exception:
        _szc, _szn = "", []
    if _szc and _szc[:24].lower() not in (prompt or "").lower():
        _pp = [x.strip() for x in (prompt or "").split(",") if x.strip()]
        if len(_pp) >= 3:
            prompt = ", ".join(_pp[:2] + [_szc] + _pp[2:])
        else:
            prompt = (prompt or "") + ", " + _szc
        prompt = prompt.rstrip(" ,.") + ", " + _szc
        print(f"[P44] s{shot.idx} 首帧景别硬约束：{_szc[:48]}…", flush=True)
    if _szn:
        neg = (neg + ", " + ", ".join(_szn)) if neg else ", ".join(_szn)

    # 【#294】纯物件特写把 NAG 电压抬高：Qwen 在 768×1344 竖幅上的默认先验就是
    # "竖构图画一张脸"，`object only, no person in frame` 这句正向压不住它
    # （P14 s24「芯片悬浮」两版都是一张大脸 + 芯片挂在下巴前）。物件镜没有人物身份
    # 要保，负向给足 7.0 不会伤到脸锁。
    _neg_kw: dict = {}
    _objk = _obj_only_shot(shot, prompt or "")
    # 【#295】手/腕/拳这类部位特写：只剜脸与表演，保留手与物件。
    _partk = (not _objk) and _hand_part_shot(shot, prompt or "")
    if _objk or _partk:
        _neg_kw["NAGuidance.nag_scale"] = 7.0 if _objk else 4.8
        _kre = _OBJ_PERSON_RE if _objk else _PART_FACE_RE
        try:
            _keep, _dropped = [], []
            for _sg in (prompt or "").split(","):
                _s = _sg.strip()
                if not _s:
                    continue
                # 否定句本身必须留（"no person in frame" / "face and head out of frame"）
                if _kre.search(_s) and not re.search(
                        r"\b(no|not|out of frame|away from)\b", _s, re.I):
                    _dropped.append(_s)
                    continue
                _keep.append(_s)
            if _dropped:
                prompt = ", ".join(_keep)
                _tag = "物件镜" if _objk else "部位特写"
                print(f"[#294b/#295] s{shot.idx} {_tag}剜掉人物/表演段 "
                      f"{len(_dropped)} 处: " + " | ".join(_dropped)[:160], flush=True)
            if _partk and "face and head out of frame" not in (prompt or "").lower():
                prompt = (prompt or "").rstrip(" ,.") + ", face and head out of frame"
            # 【#295 三修】部位特写里同时挂着两件道具（s22「指尖捏出半张芯片」还带着工牌）：
            # 两件东西挤在同一只手里，模型会把它们糊成一张印着字的卡（芯片被画成工牌上的
            # 贴片）。先做**道具收窄**：只留动作里真的点到的那件，其余整段删掉；
            # 若动作里确实点到两件，再补一句"空间分离"，不让它们重叠。
            if _objk or _partk:
                _props = []
                try:
                    _props = [str(x) for x in json.loads(
                        getattr(shot, "props_json", "") or "[]") if str(x).strip()]
                except Exception:
                    _props = []
                if len(_props) >= 2:
                    _blob = _action_blob(shot) or ""
                    _hero = [n for n in _props if n in _blob]
                    _rest = [n for n in _props if n not in _hero]
                    if _hero and _rest:
                        try:
                            _sigs = _prop_signatures(db, shot, _rest)
                        except Exception:
                            _sigs = []
                        # 中文道具名本身也可能是提示词里的"贴字内容"（`_text_clause` 会把
                        # 中文原文交给模型写），所以把名字也当签名一起删。
                        _sigs = list(_sigs) + [n for n in _rest if n]
                        _kept = []
                        _cut = 0
                        for _sg in prompt.split(","):
                            _s = _sg.strip()
                            _low = _s.lower()
                            if _s and any(sig and sig in _low for sig in _sigs):
                                _cut += 1
                                continue
                            _kept.append(_s)
                        if _cut:
                            prompt = ", ".join(x for x in _kept if x)
                            print(f"[#295] s{shot.idx} 部位特写道具收窄：删掉 {_rest} "
                                  f"({_cut} 段)，只留动作里的 {_hero}", flush=True)
                        _props = _hero
                if len(_props) >= 2 and "clearly separated" not in (prompt or "").lower():
                    prompt = (prompt or "").rstrip(" ,.") + (
                        ", only one object is pinched between thumb and index finger, "
                        "the second object lies flat under the palm lower in the frame, "
                        "the two objects sit in clearly separated positions, "
                        "different sizes and different materials, no overlap, "
                        "no merged silhouettes")
        except Exception as _e:
            print(f"[#295] s{shot.idx} 部位特写清洗失败: {_e}", flush=True)

    # 【2026-12-08】多人镜走"先出单人再合成"（用户拍板的高成本路线）。
    # 触发条件：≥2 个角色、首帧、不处于接力/保构图重刷（那两种已有 init，构图由 init 决定）。
    # params.multi_compose=false 可关掉做对照实验。
    # 【2026-12-08 二修】特写/近景不做合成：s5「一只伸出的手」、s22「掐喉」这类镜的
    # 主体是局部（手/喉/眼），两张"单人全身图"没有身份意义，合成器也摆不出这个机位；
    # 交给原来的一图多人链路更合理。
    _sz_raw = str(getattr(shot, "shot_size", "") or "")
    # 【#295】部位特写（哪怕镜头卡挂着两个人）也不做「单人图再合成」：
    # s13 是「苏芮攥住周城手腕」的双人**手部**特写，提示词写死了 "two hands only"，
    # 合成器拿两张全身单人图摆不出「两只手」，只会交回两张人像。
    _partframe = any(m in (prompt or "").lower() for m in (
        "two hands only", "hand and object only", "hands only", "face and head out of frame",
        "one hand only", "hand only"))
    _local_shot = (any(k in _sz_raw for k in ("特写", "close", "detail")) and _nchar_all < 2) \
        or _partframe
    # 【#427】合镜会系统性地造出"一镜两人对话"的镜，而"先出单人再合成"这条通道
    # 要求**每个角色都有立绘参考图**，缺一个就直接抛
    # 「角色「弟子」没有面部/立绘参考图，无法先出单人」——整镜首帧失败。
    # 合镜本身不丢内容，不该因为一个新配角还没配图就整镜出不来：缺图就降级成
    # 整镜单图（该角色只靠文字描述），并留一条日志说明质量代价。
    _mc_ok = True
    if _nchar_all >= 2 and frame_type == "first" and not init and not _local_shot \
            and _p.get("multi_compose") is not False and _p.get("multi_compose") != False:
        try:
            _nm_all = [str(x).strip() for x in json.loads(shot.characters_json or "[]")
                       if str(x).strip()]
        except Exception:
            _nm_all = []
        _no_ref = [nm for nm in _nm_all[:2] if nm and not _refs_for_name(db, shot, nm)]
        if _no_ref:
            _mc_ok = False
            print(f"[#427] s{shot.idx} 跳过双人合成：{'、'.join(_no_ref)} 还没有立绘参考图"
                  f"（新角色先出立绘才能上双人镜；本镜降级为整镜单图）", flush=True)
    if _mc_ok and _nchar_all >= 2 and frame_type == "first" and not init and not _local_shot \
            and _p.get("multi_compose") is not False and _p.get("multi_compose") != False:
        return await _qwen_multi_compose(db, task, shot, project, prompt=prompt, neg=neg,
                                         frame_type=frame_type, save_root=save_root,
                                         prefix=prefix, w=w, h=h, seed=seed, comfy=comfy,
                                         model=model, qw=qw, qh=qh, state_prefix=_cont)

    if init:
        update_progress(db, task, 0.18,
                        f"Qwen 首帧（init={init_from}，denoise {denoise}，构图承接）")
        uploaded = await comfy.upload_image(init)
        wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
            "positive_text": prompt, "negative_text": neg,
            "LoadImage.image": uploaded,
            "ImageScale.width": qw, "ImageScale.height": qh,
            "KSampler.denoise": denoise, "KSampler.seed": seed,
            # 【#294】cfg 保持 1.0（蒸馏档，抬了会二次引导）；负向改由模板里的
            # NAGuidance 生效，见 `QWEN_CFG` 注释。物件镜在这里再抬 NAG 电压。
            # 【#413b】唯一例外：近景空镜锚（空镜 init + 靠提示词画人）必须抬 cfg，
            # 否则 init 主导、一个人都长不出来，见 `I2I_CFG_CLOSEUP` 的实测表。
            "KSampler.cfg": (I2I_CFG_CLOSEUP if init_from == "近景空镜锚" else QWEN_CFG),
            **_neg_kw,
            "UNETLoader.unet_name": model["weight"],
        })
        # 【#204i】init 只负责构图，不提供身份。这里补角色参考图（脸/立绘），
        # 否则场景图当 init 的全景镜里，人物完全靠文字自由发挥（s22 实测换脸 + 少一人）。
        _irefs: list[str] = []
        try:
            _inames = [str(x).strip() for x in json.loads(shot.characters_json or "[]")
                       if str(x).strip()]
        except Exception:
            _inames = []
        if _inames and not _obj_only_shot(shot, prompt or "") \
                and not _hand_part_shot(shot, prompt or ""):
            try:
                if len(_inames) > 1:
                    # 多人：每人一张脸（喂两张立绘会让 Qwen 出宫格拼贴）
                    _irefs = _multi_face_refs(db, shot, max_people=3)
                else:
                    # 【#413c】近景空镜锚只喂**一张脸锁特写**：cfg 抬到 3.5 后
                    # Qwen 会把第二张（正面立绘）当"第二个人物的素材"整张抄进画面，
                    # s2 实测出成"左右各一个半脸"的双人拼贴（00026，QC 报 2 人）。
                    # 身份由脸锁保证，立绘在这一档纯属噪声。
                    _irefs = _face_ref_paths(
                        db, shot, limit=(1 if init_from == "近景空镜锚" else 2))
            except Exception as _e:
                print(f"[#204i] s{shot.idx} 参考图取用失败: {_e}", flush=True)
                _irefs = []
        _irefs = _keep_project_refs(shot.project_id, _irefs, "首帧")
        if _irefs:
            _n_ref = await _inject_ref_nodes(wf, comfy, _irefs)
            print(f"[#204i] s{shot.idx} img2img 补参考图 {_n_ref} 张（init={init_from}）: "
                  + " | ".join(Path(str(x)).name for x in _irefs), flush=True)
    else:
        update_progress(db, task, 0.18, f"Qwen 首帧文生图（{model_key}，同资产板底模）")
        # 【2026-12-07】把资产的脸锁图当**参考图**喂进 Qwen 文本编码器。
        # 与"当 init 做 img2img"有本质区别：参考图只是被编码进序列（类似 edit 模型的
        # 条件图），构图仍由提示词决定；而 img2img 会连构图一起锁死（实测 denoise 0.70
        # 直接变成"正面大头 + 白底"）。所以这里只加参考、不设 init。
        # 物件特写镜（画面里本来就没有脸）不传，避免模型又把头画进来。
        # **多人镜也不传**：两张脸同时进编码器会互相污染，实测 s11（刀抵喉·双人特写）
        # 出来的是"两个一模一样的黑发少年"，白发的神秘人整个消失。
        try:
            _nchar = len(json.loads(shot.characters_json or "[]"))
        except Exception:
            _nchar = 1
        # 【2026-12-08 实测结论】多人镜传"每人一张立绘"会直接崩：s3（林默 + 乘客）
        # 喂两张立绘后，Qwen 把两张参考当成"多图对照任务"，输出一张 2×3 的宫格拼贴
        # （同一对人重复六次），连 _PANEL_NEG 都压不住。所以多人镜改传"每人一张脸"。
        _lead_name = ""
        _prop_ref = None
        # 【2026-12-08】物件/手特写原来是 `refs = []` —— 人物镜全片里这类镜占比不小，
        # 等于整镜一张资产图都没用。但**不能直接按 `_closeup_no_face` 就喂道具**：
        # 那个判定是"特写/近景 + 无面部词"，项目 7 的 27 镜里有 15 镜命中，其中
        # 掐喉特写 s22/s26/s27 全被算成"物件镜" —— 喂"协议/报告单"等于把
        # `_drop_unused_props` 刚摘掉的那张纸反向塞回画面。
        # 正确口径：**道具只有在本镜动作里真的被用到时才是主体**（复用 `_prop_in_action`），
        # 否则画面主体仍是人（手/喉/眼特写），回落到人物两件套。
        _obj_shot = False
        if _closeup_no_face(shot, prompt) and not _person_at_center(db, shot):
            _act = " ".join(str(getattr(shot, k, "") or "") for k in
                            ("subject_action", "blocking", "beat", "action_beats_json")).lower()
            try:
                _briefs = _prop_brief(db, shot, limit=2)
            except Exception:
                _briefs = []
            _obj_shot = any(_prop_in_action(b, _act) for b in _briefs)
            # 【#231】纸面合成镜不能再喂道具参考图：那张主图上印着"陈默车祸现场 2014"，
            # 喂进去模型就一定照着画一张自己的纸（00023/00024 画面左边那张大字纸就是它），
            # 合成纸永远只是"第二层"。这类镜的纸由程序贴，参考图只用于取色/取字形。
            # 【#232】这里原来只看 `shot._prop_blank` 这个瞬态标记 —— 实测拿不到（00025/00026 的
            # 那条带字纸带、那张写着"陈默车祸现场"的小纸都是它：参考图喂进去了）。
            # 改成直接问 `paper_target()`，跟贴字那一步用同一个判据，不靠标记传导。
            _pb = bool(prop_blank) or bool(getattr(shot, "_prop_blank", False))
            if not _pb:
                try:
                    _pb = bool(paper_target(db, shot))
                except Exception:
                    _pb = False
            if _obj_shot and not _pb:
                try:
                    _prop_ref = _prop_anchor(db, shot, save_root)
                except Exception:
                    _prop_ref = None
            refs = [_prop_ref] if (_prop_ref and Path(_prop_ref).exists()) else []
        elif _nchar > 1 and not _part_anchor_skip:
            # 【2026-12-10 #184】多人镜原先是 `refs = []`（注释说"两张脸会互相污染"），
            # 然后被下面的兜底用 `_face_ref_paths(limit=2)` 填成"第一个人两张"——
            # 结果第二个人一张参考图都没有，出图必然换脸、换衣服、换画风。
            # 现在改成"每人一张脸裁图"：脸图信息量小、不带版式，不会触发宫格拼贴；
            # 立绘仍不喂（两张全身立绘会把 Qwen 带进"多图对照"任务，实测出 2×3 宫格）。
            refs = _multi_face_refs(db, shot, max_people=3)
        else:
            refs = []
        _multi_ref = len(refs) > 1
        if not refs and _nchar == 1:
            # 单人：脸 + 立绘两件套（顺序固定，`_qwen_frame` 按顺序解释）
            refs = _face_ref_paths(db, shot, limit=2)
        # 【#293】部位特写 / 物件特写不喂"脸锁大头照"：那张参考图本身就是一张正脸，
        # 喂进编辑通道等于直接下单"画这个人"。P14 s3（手指触碰工牌背面）因此出成
        # "周城的脸 + 一只手举着工牌"，s24（芯片悬浮）出成周城正面大脸。
        try:
            _objj = _obj_only_shot(shot, prompt)
            # 【#295】手部/部位特写同样撤脸（`_face`/`_portrait`），只留立绘与道具：
            # 脸参考在编辑通道里等于"按这张脸画一个人"。
            _partj = (not _objj) and _hand_part_shot(shot, prompt)
            # 【#295 二修】单人**脸**特写（构图交给机位变体、锚已撤）只喂脸裁图：
            # 一旦把立绘/整板（全身站姿）也喂进去，Qwen 会照着整板画一张全身站姿
            # ——s20/s21/s28/s29 四镜在 #295 第一轮全部从"脸特写"退化成"站着的全身照"，
            # 原因就是 `_closeup_no_face` 改成正确识别"有脸"之后，立绘参考跟着回来了。
            if refs and _face_anchor_loose(shot, prompt):
                _faceonly = [r for r in refs if "_face" in Path(str(r)).name]
                if _faceonly:
                    refs = _faceonly[:1]
                    # 提示词里"the same woman as image_1 and image_2"是 `_look_tokens` 按双参考
                    # 写的；只喂一张脸却仍写着 image_2，Qwen 会自己补第二个人物——s29 就出了
                    # 「前景大脸 + 背景同一个人的全身小像」的复制人。指代必须跟着参考数改。
                    prompt = re.sub(r"as image_1 and image_2", "as image_1", prompt)
                    prompt = re.sub(r"as images 1 and 2", "as image_1", prompt)
                    print(f"[#295] s{shot.idx} 脸特写只喂脸裁图（撤立绘/整板）", flush=True)
            if refs and ((_part_anchor_skip and _pure_part) or _objj or _partj):
                _drop = ("_face", "_portrait", "_board") if (_objj or _partj) \
                    else ("_face",)
                _keep = [r for r in refs if r and not any(k in Path(r).name for k in _drop)]
                if _keep:
                    refs = _keep
                print(f"[#293] s{shot.idx} 部位/物件特写：撤脸锁参考图，"
                      f"剩 {len(refs)} 张（立绘/道具）", flush=True)
        except Exception:
            pass
        # 【2026-12-08】全景/远景只喂立绘，不喂面部特写。
        # 脸锁图是 390×370 的正面大头，进了文本编码器就是把"景别"一起带进来 ——
        # 这正是 s2 出成"占满画面的大头"的另一半原因。全景里人脸只有几十像素，
        # 换脸风险远小于构图风险，所以这一档只保留立绘（定服装、配色、体型）。
        _outfit_only = False
        if _wide and len(refs) >= 2 and not _multi_ref:
            # 【#241】原来这里只留立绘（`refs[1:2]`），把面部参考整个丢掉 ——
            # 全景/远景恰恰是人脸只有几十像素、最容易被底模自由发挥的景别。
            # 用户的投诉正是从全景镜开始的（"人小、脸完全不是资产那个人"）。
            # 现在保留"脸 + 立绘"两张：脸定身份，立绘定服装配色体型。
            refs = refs[:2]
            # 【#362】但位次反过来：全景优先立绘（见 `_prefer_outfit_first`）
            refs = _prefer_outfit_first(refs)
        # 【2026-12-08】场景设计图进 Qwen 参考序列（全景/远景先开门）。
        # 现场证据：s2 全景 vs `p7_scene2_main_1298487580.png` —— 资产图里
        # "暖黄顶灯对撞冷蓝车窗"的冷暖反差在分镜里整个消失，整片被压成灰暗。
        # 根因是场景图从来没进过 Qwen：它只被 `grade_to_scene_anchor` 事后调色，
        # 而两图幅面比例差太多（16:9 锚图 vs 9:16 首帧），LAB 均值迁移只会把首帧压暗。
        # 全景/远景本来就是"人小、环境大"，把场景图当**环境参考**喂进去最安全。
        _sc = None
        if _wide:
            try:
                _sc = _scene_anchor(db, shot, save_root)
            except Exception:
                _sc = None
            if _sc and Path(_sc).exists():
                if init_from == "场景资产图":
                    # init 已经是这张场景图了，再当参考图喂一遍等于"空镜强化"，
                    # 人物会被环境吞掉（出成空车厢）。这时参考图只喂人物，且**保留脸**。
                    refs = _prefer_outfit_first(_face_ref_paths(db, shot, limit=2)[:2])
                    _outfit_only = False
                    _sc = None
                else:
                    # 【#241】原来这里是 `refs = [str(_sc)]` —— 把人物参考**整段覆盖**，
                    # 全景镜于是变成"只有场景图、一张人脸参考都没有"，身份彻底交给文字。
                    # 改为：人物参考在前（image_1..n，位置越靠前影响力越大），场景在后。
                    refs = (refs[:2] if refs else []) + [str(_sc)]
                    _outfit_only = False
            else:
                _sc = None
        refs = _keep_project_refs(shot.project_id, refs, "首帧")
        # 【#291】手部特写不吃脸参考图。Qwen 的图像编辑通道里，一张 768 正脸参考
        # 基本等于"照这张脸画一个人"——P14 s32（掐掌心）提示词写死了"手占满画面、
        # 脸出画"，只要脸锁还在参考序列里，出来的还是一张大头照。
        # 这一档只留立绘（定服装/配色/体型），拿走脸。
        try:
            _pb2 = _action_blob(shot)
            _pface = bool(re.search(_FACE_ZH_RE.pattern, _pb2 or ""))
            if (_pb2 and _PORTRAIT_PART_RE.search(_pb2) and not _pface
                    and not _FACE_CUE_RE.search(_pb2) and not _wide and len(refs) > 1
                    and len(json.loads(shot.characters_json or "[]")) == 1):
                refs = refs[-1:]
                print(f"[#291] s{shot.idx} 手部特写：撤掉脸参考图，只留立绘", flush=True)
        except Exception:
            pass
        # 【#241】身份修复档：参考图只留人脸（多人=每人一张脸），把场景/立绘全部撤掉。
        # 依据是这一档的失败原因是"脸不像"，不是"场景不像"——参考图越杂，
        # 编码器越倾向于把几张图平均成一个"中间人"。
        if identity_boost:
            try:
                _nb = len([x for x in json.loads(shot.characters_json or "[]") if str(x).strip()])
            except Exception:
                _nb = 1
            try:
                _fb = _multi_face_refs(db, shot, max_people=3) if _nb > 1 \
                    else _face_ref_paths(db, shot, limit=1)
            except Exception as _e:
                _fb = []
                print(f"[#241] 身份修复取脸失败 s{shot.idx}: {_e}", flush=True)
            if _fb:
                refs = _fb
                _sc = None
                _prop_ref = None
                print(f"[#241] s{shot.idx} 身份修复：参考图只留人脸 {len(refs)} 张", flush=True)
        # 【#254】DyRef 式的"参考图分角色"：再补一张**只负责画风与色板**的参考图。
        # 现场问题：风格一直靠提示词里的文字锁（#250 把它顶到最前），但文字只能"请求"
        # 画风；场景设计板本身就是这个项目用同一个底模画出来的，它带的线宽、上色方式、
        # 调色板是**像素级**证据。喂它当 style 槽，比任何形容词都硬。
        # 只在"有人物 + 非特写道具镜 + 参考图还没满 3 张"时补，避免多图互相稀释。
        _sty = None
        if _nchar >= 1 and not _prop_ref and not identity_boost and len(refs) < 3:
            try:
                _sty = _scene_anchor(db, shot, save_root)
            except Exception:
                _sty = None
            if _sty and (str(_sty) in [str(x) for x in refs] or not Path(_sty).exists()):
                _sty = None
            if _sty:
                refs = list(refs) + [str(_sty)]
                print(f"[#254] s{shot.idx} 补画风参考图 {Path(_sty).name}", flush=True)
        if refs:
            print(f"[#184] s{shot.idx} 首帧参考图 {len(refs)} 张: "
                  + " | ".join(Path(str(x)).name for x in refs), flush=True)
        _multi_names: list[str] = []
        if _multi_ref and refs:
            try:
                _multi_names = [str(x).strip() for x in
                                json.loads(shot.characters_json or "[]")
                                if str(x).strip()][:len(refs)]
            except Exception:
                _multi_names = []
        if refs:
            # 【2026-12-08】参考图从"一张脸"扩成"脸 + 立绘 + 环境"后，不能再靠 len(refs)
            # 猜每张是什么：必须按顺序逐张点名，否则三张图会被模型平均成一张"平均值脸"。
            _ORD = ("first", "second", "third", "fourth")
            kinds: list[str] = []
            for p in refs:
                n = Path(str(p)).name.lower()
                if _sc and str(p) == str(_sc):
                    kinds.append("scene")
                elif _sty and str(p) == str(_sty):
                    kinds.append("style")
                elif _prop_ref and str(p) == str(_prop_ref):
                    kinds.append("prop")
                elif "face" in n:
                    kinds.append("face")
                else:
                    kinds.append("body")
            segs: list[str] = []
            for i, k in enumerate(kinds):
                w_ord = _ORD[i] if i < len(_ORD) else f"image {i + 1}"
                if k == "face":
                    # 【#241】把"身份来自这张图"写成硬约束：模型对 "same face" 的服从度
                    # 远低于 "do not redesign"。行业做法（Moyin 6 层锚点 / ArcReel 角色 DNA）
                    # 都是先把参考图钉成唯一身份来源，再谈别的。
                    seg = (f"the {w_ord} reference image is the identity of this character, "
                           "copy that exact face: same facial proportions, same eye shape, "
                           "same eyebrows, same jawline, same hairstyle, same age; do not "
                           "redesign, restyle or beautify the face")
                    if _multi_names and _multi_ref and i < len(_multi_names):
                        # #184：多人镜每人一张脸，必须逐张指认，否则模型把两张脸
                        # 平均成一个"既不像 A 也不像 B"的人。
                        _side = ""
                        try:
                            _side = _side_of(_multi_names[i],
                                             getattr(shot, "blocking", "") or "")
                        except Exception:
                            _side = ""
                        if _side in ("left", "right"):
                            seg += (f" (that is the character on the {_side}; a different "
                                    "person from the other reference images — keep both faces "
                                    "distinct)")
                        else:
                            seg += (" (a different person from the other reference images — "
                                    "keep both faces distinct, do NOT merge them)")
                    elif _lead_name and len(refs) > 2:
                        _side = _side_of(_lead_name, getattr(shot, "blocking", "") or "")
                        _where = (f"the man on the {_side}" if _side in ("left", "right")
                                  else "the man in the foreground")
                        seg += f" (that is {_where})"
                    segs.append(seg)
                elif k == "body":
                    segs.append(f"the {w_ord} reference image defines the outfit and body build: "
                                "same clothing, same colors, same fabric, same build")
                elif k == "scene":
                    segs.append(f"the {w_ord} reference image defines the location and the lighting: "
                                "same space, same set dressing, same colors, same light sources, "
                                "same time of day")
                elif k == "prop":
                    segs.append(f"the {w_ord} reference image defines this exact object: same shape, "
                                "same size proportions, same material, same color, same surface wear")
                elif k == "style":
                    # 【#254】style 槽只给"怎么画"，不给"画什么"：必须明写忽略它的内容，
                    # 否则模型会把场景板的构图一起抄进这一镜。
                    segs.append(f"the {w_ord} reference image defines ONLY the rendering style and "
                                "the color palette: same linework, same shading technique, same "
                                "palette, same level of detail; ignore its layout, its framing and "
                                "everything depicted inside it")
            # 【#254】DyRef 的核心不是"多喂图"，而是**每张图各有分工**：subject/pose/
            # background/lighting/style 各司其职，模型才不会把三张图平均成一张。
            # 这里在逐图说明之前先给一张"角色分工表"，让 image_1..n 的身份一目了然。
            _ROLE = {"face": "identity (face and hair only)",
                     "body": "outfit and body build",
                     "scene": "location and lighting",
                     "prop": "this exact object",
                     "style": "rendering style and colour palette only"}
            _roles = "; ".join(f"image_{i + 1} = {_ROLE.get(k, 'reference')}"
                               for i, k in enumerate(kinds))
            _ref_txt = f"reference roles: {_roles}. " + "; ".join(segs) + "; "
            if _prop_ref:
                prompt = (_ref_txt + "reproduce that object as the main subject, ignore the "
                          "reference's background and framing, " + prompt)
                neg = (neg + ", different object, different shape, different color, "
                              "white background, plain white backdrop") if neg else neg
            else:
                prompt = (_ref_txt + "take ONLY the identity, the outfit and the location from the "
                          "references, ignore their framing, their poses and their crops, " + prompt)
                neg = (neg + ", different face, different hairstyle, different person, "
                              "different clothes, different outfit, white background, "
                              "plain white backdrop, studio backdrop") if neg else neg
                # 【#320】P17 s5 实测：镜头卡是「阿昭 + 小满」，出图却有 **两个一模一样的小满**
                # （同一张脸复制两份）。多人镜的提示词写了"两个人"，模型就靠复制现成的那张脸凑数。
                # 负向补"复制/克隆/多余同款人"一族，配合参考图逐张点名压住。
                if _multi_names:
                    neg = (neg + ", duplicate character, two copies of the same person, "
                                  "cloned face, identical twins, repeated person, "
                                  "extra person with the same look")
        # 【#320】P17 s1 实测：首帧提示词里出现 "warm skin, warm skin"（颜值层的肤色句
        # 与 _face_marks 的肤色锚各写一次），重复段白占 77 token 预算、还稀释主体词。
        # 图像侧正向词此前只对负向做了去重，正向一直没做——这里在选模板前统一过一遍。
        try:
            from .prompt_clean import dedupe_prompt as _dd_prompt
            prompt = _dd_prompt(prompt)
        except Exception:
            pass
        # 【#252】首帧按底模家族选模板：qwen_image 走 TextEncodeQwenImage21（文生图 +
        # images 列表），qwen_image_edit 走 TextEncodeQwenImageEditPlus（image1/image2 编辑）。
        # 后者就是 2511 的通道，它把"参考图直灌"做成模型级能力，不再靠提示词求它像。
        _fam = str((model or {}).get("family") or "qwen_image")
        # 【#257】把 2511 真正接进首帧。
        # 上一轮只改了 `models.yaml` 的 `defaults.default_models.image_edit`，而本函数开头
        # 第 2547 行是**硬编码** `model_key="img_qwen_image"` + 白名单 `{"qwen_image"}` ——
        # 2511 属于 `qwen_image_edit` 家族，被白名单整条挡在门外。于是 #252 写好的
        # EditPlus 分支（含"别抄参考构图"的拆解句）从上线起就是**死代码**，
        # 实测 p11 s20 任务记录 `model_key=img_qwen_image` 是铁证。
        # 只在"有脸参考图、纯文生图"这一档切过去：这是它被实测验证过的场景
        # （探针 480×832 / 20 步 / 173 秒 / 赛璐璐正确）；带 init 的 img2img 与
        # 道具定格镜仍走轻模型，避免 19GB fp8 在 8GB 卡上重演历史上那次 20 分钟超时。
        _has_face = any("face" in Path(str(p)).name.lower() for p in (refs or []))
        if _fam == "qwen_image" and _has_face and not identity_boost:
            try:
                _e2511 = (registry().get("models") or {}).get("img_qwen_edit_2511")
                if _e2511:
                    model = dict(_e2511)
                    _fam = "qwen_image_edit"
                    model_key = "img_qwen_edit_2511"
                    print(f"[#257] s{shot.idx} 首帧切 2511 编辑通道"
                          f"（参考图 {len(refs)} 张，含脸）", flush=True)
            except Exception as _e:
                print(f"[#257] 2511 取档失败，沿用 qwen_image：{_e}", flush=True)
        if _fam == "qwen_image_edit":
            # 【#252 实测】2511 的编辑通道会连**构图**一起抄：喂一张正面胸像脸锁，
            # 出来的首帧就是"正面胸像居中大头"，跟镜头卡要的景别/机位无关。
            # 直灌身份是它强的地方，照抄版式是它危险的地方，必须在指令最前面拆开。
            prompt = ("compose a brand new frame, the reference image supplies ONLY the "
                      "identity and the outfit of the person in it: do not copy its framing, "
                      "its crop, its camera distance, its pose or its background; "
                      + prompt)
            neg = (neg + ", " if neg else "") + ("copy of the reference image framing, same pose as "
                                                 "the reference portrait, blank background")
        # 【P44·2026-12-29】撞生图提示词上限 → 切段续写（用户口径"新的里面自动续写"）。
        # 必须放在**所有正向拼装完成之后**：风格锁 / 场景词 / 站位 / 人体约束 / 族尾锚
        # 都是在这行之前现拼上去的（实测 s11 落库 2280 字符，发给编码器时 4068 字符），
        # 早切等于拿半截字符串判断要不要切，续段也就接错了对象。
        prompt, _ptail = _split_image_prompt(shot, prompt)
        _tpl = ("char_qwen_edit_multi.json" if _fam == "qwen_image_edit"
                else "char_portrait_qwen.json")
        _ov: dict = {"EmptyLatentImage.width": qw, "EmptyLatentImage.height": qh,
                     "KSampler.seed": seed,
                     "UNETLoader.unet_name": model["weight"], **_neg_kw}
        if _tpl == "char_qwen_edit_multi.json":
            _ov["TextEncodeQwenImageEditPlus.prompt"] = prompt
            _ov.setdefault("KSampler.steps", int((model or {}).get("steps") or 20))
            _ov.setdefault("KSampler.cfg", float((model or {}).get("cfg") or 2.5))
            if neg:
                # 模板里负向是 ConditioningZeroOut（cfg 2.5 下等于"不做负向"）。
                # 要负向就换成 CLIPTextEncode 并把 12 号节点的输入改成它。
                _ov["CLIPTextEncode.text"] = neg
                # 【#279e 真 bug】这里原来写死 ["20", 0]，但下面插参考图的 LoadImage
                # 也从 20 号开始编号，直接把 CLIPTextEncode 覆盖成 LoadImage →
                # ConditioningZeroOut 收到 IMAGE，ComfyUI 校验 400
                # （P13 s19 实测：ConditioningZeroOut received_type(IMAGE) mismatch
                # input_type(CONDITIONING)）。改为按模板里真实的 CLIPTextEncode 节点号接线。
                _tpl_idx = comfy.index_by_class(comfy.load_template(_tpl))
                _neg_nodes = _tpl_idx.get("CLIPTextEncode") or []
                if _neg_nodes:
                    _ov["ConditioningZeroOut.conditioning"] = [str(_neg_nodes[0]), 0]
        else:
            _ov.update({"positive_text": prompt, "negative_text": neg})
        if (model or {}).get("clip_weight"):
            _ov["CLIPLoader.clip_name"] = model["clip_weight"]
        if (model or {}).get("vae_weight"):
            _ov["VAELoader.vae_name"] = model["vae_weight"]
        wf = comfy.apply_overrides(comfy.load_template(_tpl), _ov)
        _apply_distill_lora(wf, model)
        if refs:
            idx = comfy.index_by_class(wf)
            enc = (idx.get("TextEncodeQwenImage21")
                   or idx.get("TextEncodeQwenImageEditPlus") or [None])[0]
            _edit = bool(idx.get("TextEncodeQwenImageEditPlus"))
            imgs: dict[str, list] = {}
            # 【#279e】新节点号必须从模板现有最大号往后排：原来从 20 起，和模板里
            # 20 号 CLIPTextEncode（负向）撞号，负向节点被 LoadImage 顶掉（见上）。
            nid = max([int(k) for k in wf if str(k).isdigit()] or [0]) + 1
            for i, p in enumerate(refs, start=1):
                if _edit and i > 3:
                    # 本机 TextEncodeQwenImageEditPlus 的 schema 是 image1/image2/image3 三个槽
                    # （comfy_extras/nodes_qwen.py 实测），第 4 张起没有位置，喂了也会被丢。
                    break
                try:
                    up = await comfy.upload_image(p)
                except Exception:
                    continue
                wf[str(nid)] = {"class_type": "LoadImage", "inputs": {"image": up}}
                imgs[f"image_{i}"] = [str(nid), 0]
                nid += 1
            if _edit and enc and not imgs:
                # 【#292c】参考图一张都没上传成功（Comfy 正在重启时会走到这里）：
                # 模板里 image1/2 默认挂着 placeholder_a/b.png，不摘掉 ComfyUI 校验
                # 直接 400（Invalid image file: placeholder_a.png），P14 s7 实测。
                # 此时宁可按纯文生图跑，也别整镜失败。
                for k in ("image1", "image2", "image3"):
                    wf[enc]["inputs"].pop(k, None)
                _used0 = set()
                for nid_s in [n for n in list(wf) if wf[n].get("class_type") == "LoadImage"]:
                    if str(wf[nid_s]["inputs"].get("image", "")).startswith("placeholder"):
                        wf.pop(nid_s, None)
                print(f"[#292c] s{shot.idx} 参考图全部上传失败，摘掉占位图节点改纯文生图",
                      flush=True)
            if enc and imgs:
                if _edit:
                    for k, v in imgs.items():
                        # 【#279e 二修】编辑节点的槽名是 image1/image2/image3（无下划线），
                        # 原来按 image_1 写进去 → ComfyUI TypeError: unexpected keyword
                        # argument 'image_1'（P13 s19 实测）。
                        wf[enc]["inputs"][k.replace("image_", "image")] = v
                    # 模板里 image2 默认挂着 placeholder_b.png：只喂 1~2 张时必须把没用的
                    # 槽和它的 LoadImage 节点一起摘掉，否则 ComfyUI 校验直接 400
                    # （Invalid image file: placeholder_b.png），整镜出图失败。
                    # 【#279e 三修】imgs 的键是 image_1（节点槽名是 image1），原来的
                    # `if k in imgs` 永远不成立 → image1..3 全被弹掉，参考图静默丢失。
                    _wired = {k.replace("image_", "image") for k in imgs}
                    for k in ("image1", "image2", "image3"):
                        if k in _wired:
                            continue
                        wf[enc]["inputs"].pop(k, None)
                    _used = {v[0] for v in imgs.values()}
                    for nid_s in [n for n in list(wf) if wf[n].get("class_type") == "LoadImage"]:
                        if nid_s in _used:
                            continue
                        # 只删"还在用占位名"的节点：模型侧真实传入的图不许误删
                        if str(wf[nid_s]["inputs"].get("image", "")).startswith("placeholder"):
                            wf.pop(nid_s, None)
                else:
                    # resolution=0：参考图按自身分辨率拼进序列；1024 会把脸压糊，
                    # 实测同一提示词下 res=0 的五官明显更贴资产板。
                    wf[enc]["inputs"]["images"] = imgs
                    wf[enc]["inputs"]["resolution"] = 0
                _src = ("每人一张脸" if _multi_names
                        else "脸锁 + 立绘" if len(imgs) > 1
                        else "单张脸锁" if kinds and kinds[0] == "face"
                        else "场景图" if kinds and kinds[0] == "scene"
                        else "道具图" if kinds and kinds[0] == "prop"
                        else "资产图")
                update_progress(db, task, 0.22,
                                f"Qwen 首帧参考图 {len(imgs)} 张（{_src}）")
        # 【P44·2026-12-29】提示词续段的接线放在最后：此时编码器节点/参考图都挂好了，
        # 复制出来的第 2 个编码器会原样带上 clip/vae/images/resolution。
        if _ptail:
            wf = _append_prompt_tail(wf, _ptail, comfy, shot.idx)
    out = await comfy.run(wf, filename_prefix=prefix, save_root=save_root,
                          timeout=_FRAME_TIMEOUT)
    if not out:
        raise ComfyUIError("Qwen 首帧生成没有返回文件")
    if (qw, qh) != (w, h):
        from PIL import Image
        with Image.open(out[0]) as im:
            im.convert("RGB").resize((w, h), Image.LANCZOS).save(out[0])
    return out[0]


_DISTILL_DEFAULTS = {
    # family → (LoRA 文件名, 步数, cfg)
    "qwen_image_edit": ("Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors", 4, 1.0),
    "qwen_image": ("qwen_image_2.1_turbo_lora_avg_rank_178_bf16.safetensors", 8, 1.0),
}


def _distill_of(model: dict | None) -> tuple[str, int, float]:
    """这一档该挂哪个蒸馏 LoRA、几步、多少 cfg（返回空串=不挂）。

    优先级：`models.yaml` 里显式写的 `lora_weight` > 按 family 的内置默认。
    内置默认存在的理由：`backend/data/*` 不进 git，换机器/重装后档位上不会有
    `lora_weight`，只有内置默认才能让提速跟着代码走。**但绝不硬塞**：LoRA 文件不在
    `lora.dir` 里就直接返回空（否则 ComfyUI 会 400 `lora not found`，整镜失败）。
    """
    lora = str((model or {}).get("lora_weight") or "").strip()
    if lora:
        return lora, int((model or {}).get("steps") or 4), float((model or {}).get("cfg") or 1.0)
    fam = str((model or {}).get("family") or "")
    d = _DISTILL_DEFAULTS.get(fam)
    if not d:
        return "", 0, 0.0
    name, steps, cfg = d
    try:
        from .. import settings as _S
        d0 = Path(str(_S.get("lora", "dir") or ""))
        if d0.is_dir() and not (d0 / name).exists():
            print(f"[#429c] 蒸馏 LoRA 不在 {d0}，退回模板原步数：{name}", flush=True)
            return "", 0, 0.0
    except Exception:
        pass
    return name, steps, cfg


def _apply_distill_lora(wf: dict, model: dict | None) -> dict:
    """【#429c】首帧少步蒸馏 LoRA 接线（默认开，后台 `accel.image_distill_lora` 可关）。

    背景：首帧两条通道（char_portrait_qwen / char_qwen_edit_multi）都不挂 LoRA，
    一直 20~25 步 + NAG。同机同参实测（832×1216、同一提示词、qwen_image_2.1 int8）：

        25 步 + NAG              64.6s
        8 步 + 2.1 turbo LoRA    21.5s   细节与 25 步基本同级（发丝/刺绣都在）
        4 步 + 2.1 turbo LoRA    11.5s   面部结构完整，发丝与刺绣略简

    所以按档位里有没有 `lora_weight` 决定挂不挂：写了就挂上，并把 steps/cfg 换成
    蒸馏档的（4~8 步 / cfg 1.0），同时**摘掉 NAGGuidance**——cfg 1.0 下负向分支本来
    就被绕过，NAG 只是白算一遍模型的代价。没写 `lora_weight` 就原样返回，老档位行为不变。

    返回同一个 wf（原地改），调用方无需接返回值。
    """
    lora, _steps, _cfg = _distill_of(model)
    if not lora:
        return wf
    try:
        from .. import settings as _S
        if not _S.get("accel", "image_distill_lora", True):
            return wf
    except Exception:
        pass
    kinds = {k: (v.get("class_type") if isinstance(v, dict) else None) for k, v in wf.items()}
    unets = [k for k, c in kinds.items() if c == "UNETLoader"]
    samplers = [k for k, c in kinds.items() if c in ("KSampler", "KSamplerAdvanced")]
    if not unets or not samplers:
        return wf
    nags = [k for k, c in kinds.items() if c == "NAGuidance"]
    # 只接管"当前模型来源确实来自 UNETLoader 或它上面的 NAG"的工作流：
    # 别的模板（比如已挂了自己 LoRA 的）不硬改，避免把别人的链路接乱。
    _src_ok = True
    for s in samplers:
        src = (wf[s].get("inputs") or {}).get("model")
        if not (isinstance(src, (list, tuple)) and len(src) > 0
                and str(src[0]) in set(unets) | set(nags)):
            _src_ok = False
    if not _src_ok:
        return wf
    nid = str(max([int(k) for k in wf if str(k).isdigit()] or [0]) + 1)
    wf[nid] = {"class_type": "LoraLoaderModelOnly",
               "inputs": {"model": [unets[0], 0], "lora_name": lora,
                          "strength_model": float((model or {}).get("lora_strength") or 1.0)}}
    for n in nags:
        wf.pop(n, None)
    for s in samplers:
        ins = wf[s].setdefault("inputs", {})
        ins["steps"] = int(_steps or 4)
        ins["cfg"] = float(_cfg or 1.0)
        ins["model"] = [nid, 0]
    return wf


def _split_image_prompt(shot: Shot, prompt: str) -> tuple[str, str]:
    """按镜号切段（薄封装，日志里打 s{idx}）。"""
    return _split_image_prompt_text(f"s{getattr(shot, 'idx', 0)}", prompt)


def _split_image_prompt_text(label: str, prompt: str) -> tuple[str, str]:
    """把超出生图编码器预算的正向提示词切成 (前段, 续段)；没超就给 (原文, "")。

    调用点必须在**正向最终拼装完成之后**（`_qwen_frame` 里 `_tpl` 之前），
    因为风格锁 / 场景词 / 站位 / 人体约束 / 族尾锚都是在那之前现拼上去的：
    `shots.image_prompt` 落库 2280 字符，实际发给编码器 4068 字符（P44 s11 实测）。

    口径（见 `prompt_budget` 模块头）：画风→景别→主体→场景留前段，
    站位/手部/光线/质感这些"补充说明"进续段。
    """
    try:
        from ..prompt_budget import split_prompt, est_tokens, note
        try:
            lim = int(app_settings.get("img", "prompt_token_budget", 512) or 512)
        except Exception:
            lim = 512
        total = est_tokens(prompt)
        head, tail = split_prompt(prompt, lim)
        if not tail:
            return prompt, ""
        if not app_settings.as_bool("img", "prompt_tail_concat", True):
            print(f"[续写] {label} 生图提示词 {total} token 超预算 {lim}，"
                  f"续段按开关丢弃 {est_tokens(tail)} token（prompt_tail_concat=off）",
                  flush=True)
            return head, ""
        print(f"[续写] {label} 生图提示词 {total} token 超预算：{note(head, tail, lim)}"
              f" → 续段走第 2 编码器", flush=True)
        return head, tail
    except Exception as e:
        print(f"[续写] {label} 切段失败，按原提示词出图：{e}", flush=True)
        return prompt, ""


def _append_prompt_tail(wf: dict, tail: str, comfy, shot_idx: int = 0, label: str = "") -> dict:
    """把提示词的"续段"接到第 2 个文本编码器，并用 ConditioningConcat 拼回正向。

    【为什么这么做】Qwen-Image 的文本编码器对 `prompt` 有内部长度截断，超出的从句
    静默丢弃（日志里没有任何痕迹）。首帧提示词现在 700–900 字符，断在半句上等于没写。
    切段续写把"画风/景别/主体/场景"留在第 1 段、"站位/手部/光线/质感/兜底"放进第 2 段，
    两个条件各自编码后拼接——后段虽然权重低于前段，但比"被丢掉"强。

    实现要点：
    - 复制原编码器节点（同 clip/vae/images/resolution），只换 `prompt`；
    - 新节点号从当前最大值往后排（历史上撞号把负向节点顶掉过，见 #279e）；
    - 只改**正向**接线（`[enc, 0]`），负向 `[enc, 1]` 与其它引用一律不动；
    - 任何异常都退回原 wf（宁可少一段提示词，也不能整镜出图失败）。
    """
    tag = label or f"s{shot_idx}"
    try:
        idx = comfy.index_by_class(wf)
        enc = (idx.get("TextEncodeQwenImage21")
               or idx.get("TextEncodeQwenImageEditPlus")
               or idx.get("TextEncodeQwenImageEdit") or [None])[0]
        if not enc:
            print(f"[续写] {tag} 模板里没有 Qwen 文本编码器，续段无法接入", flush=True)
            return wf
        src = wf[str(enc)]
        nid = max([int(k) for k in wf if str(k).isdigit()] or [0]) + 1
        node = {"class_type": src.get("class_type"),
                "inputs": {k: (json.loads(json.dumps(v)) if isinstance(v, (dict, list)) else v)
                           for k, v in (src.get("inputs") or {}).items()}}
        key = "prompt" if "prompt" in node["inputs"] else None
        if key:
            node["inputs"][key] = tail
        else:
            # TextEncodeQwenImageEdit 系列的字段名可能是 text/prompt，兜底按首个字符串字段写
            for k, v in node["inputs"].items():
                if isinstance(v, str) and len(v) > 8:
                    node["inputs"][k] = tail
                    break
        wf[str(nid)] = node
        cat = str(nid + 1)
        wf[cat] = {"class_type": "ConditioningConcat",
                   "inputs": {"conditioning_to": [str(enc), 0],
                              "conditioning_from": [str(nid), 0]}}
        rewired = 0
        for _nid, nd in wf.items():
            # 【P44·2026-12-29 真 bug】新拼的 ConditioningConcat 自己的 `conditioning_to`
            # 就是 `[enc, 0]`，不排除的话会被下面这轮"改接正向引用"改成 `[cat, 0]`
            # ——自引用，ComfyUI 直接 400：
            # `ConditioningConcat：25 (ConditioningConcat) -> 25 (ConditioningConcat)`。
            if str(_nid) in (str(nid), cat):
                continue
            ins = nd.get("inputs") or {}
            for k, v in list(ins.items()):
                if isinstance(v, list) and len(v) == 2 and str(v[0]) == str(enc) and v[1] == 0:
                    ins[k] = [cat, 0]
                    rewired += 1
        if not rewired:
            print(f"[续写] {tag} 没有节点引用正向条件，续段未生效（保留原 wf）", flush=True)
            wf.pop(str(nid), None)
            wf.pop(cat, None)
            return wf
        print(f"[续写] {tag} 续段已接入第 2 编码器（节点 {nid}→{cat}，"
              f"改接 {rewired} 处正向引用）", flush=True)
        return wf
    except Exception as e:
        print(f"[续写] {tag} 续段接入失败，沿用单段提示词：{e}", flush=True)
        return wf


def _qwen_frame_ok(shot: Shot, chars, prompt: str) -> bool:
    """哪些镜头切 Qwen：单人 + 中景/近景/特写 + 画面上确实有这个人。

    排除项都是"Qwen 干不了"的：空镜要走场景锚图 img2img（SDXL 通道），
    多人镜要靠双路 IPAdapter 分别锁两张脸（Qwen 没有 IPA，两张脸必然串），
    全景要 ControlNet 控空间关系。

    【2026-12-07 收紧过一轮，又放开】
    最早要求"提示词里必须有这张脸"才放行，本意是防物件特写被外形锚词顶成大头照。
    但那条风险源于"以 face_lock 作 init"，而首帧已改为默认纯文生图，风险不再存在；
    同时 SDXL 版实测更差（`p6_s1_first_00017`：手部畸形、白衬衫跑装、画面脏）。
    所以现在只剩两个硬条件：**单人** + **中景/近景/特写**。
    手部特写的构图偏差改由 `_qwen_frame` 里的紧构图补词处理。

    【2026-12-08 再改：凡有角色的镜头一律 Qwen】
    用户现场（项目 7 分镜 1 / 2）直接指出「两镜完全接不起来、画面风格完全不一致」。
    查证：s1 特写 → Qwen（2.5D 厚涂暗调），s2 全景 → 落回 SDXL AnimagineXL（明亮
    Q 版粗描边卡通）。同一个项目、同一个风格锁，只因为景别不同就换了两套底模家族，
    画风必然断裂 —— 这不是提示词能救的，是引擎分流本身错了。
    资产板（角色/场景/道具）100% 是 Qwen 出的，首帧也必须同族，整集才可能一致。
    实测 Qwen 出「多人 + 车厢纵深大全景」是成立的（`probe_multi_00001`：司机右前近机位、
    乘客左后，画风与角色板同族），所以"全景只能 SDXL"这条前提并不成立。
    空镜（characters 为空）仍走 SDXL 的场景锚图 img2img：场景设计图本身就是 Qwen 出的，
    以它为 init 重绘，画风跟着设计图走，不受底模影响。
    需要 ControlNet 精确站位时用 `frame_engine=sdxl` 手动切回。
    【2026-12-09 作废】上面这句"切回 sdxl"已撤销：A/B 实测（CHANGELOG #178）SDXL 在同镜
    同 seed 下结构崩坏，精确站位的收益抵不过崩图代价。现在首帧只有 Qwen 一条通道，
    `frame_engine=sdxl` 会被降级成 qwen 而不是真的切过去。
    """
    names = [str(x).strip() for x in (chars or []) if str(x).strip()]
    if not names:
        return False
    return True


async def _paper_object_shot(db, shot: Shot) -> bool:
    """本镜是不是"纸类物件镜"：无人物 + 纸类道具真在本镜动作里出现。

    用来把这类镜**留在 Qwen 通道**——只有 Qwen 接 img2img init，
    SDXL 那条会静默忽略 init，道具资产图当底图就白做了。
    """
    try:
        names = json.loads(shot.props_json or "[]") if isinstance(
            shot.props_json, str) else (shot.props_json or [])
    except Exception:
        return False
    if not isinstance(names, list) or not names:
        return False
    low = " ".join(str(getattr(shot, k, "") or "") for k in
                   ("blocking", "subject_action", "beat", "image_prompt")).lower()
    from ..db import Prop
    for n in names:
        n = str(n).strip()
        if not n:
            continue
        p = db.scalars(select(Prop).where(Prop.project_id == shot.project_id,
                                          Prop.name == n)).first()
        if not p:
            continue
        try:
            slots = json.loads(p.prompt_json or "{}")
        except Exception:
            continue
        if isinstance(slots.get("paper_spec"), dict) and \
                _prop_in_action(str(slots.get("subject") or ""), low):
            return True
    return False


async def _inject_ref_nodes(wf, comfy, refs: list[str]) -> int:
    """把参考图挂到 `TextEncodeQwenImage21.images`（动态追加 LoadImage 节点）。

    【#204i 为什么要把这段抽出来】原先只有文生图模板走参考图注入，img2img 模板
    （`char_qwen_img2img.json`）没有这个逻辑 —— 而全景/远景首帧正是走 img2img 的
    （用场景资产图当 init）。结果是：**构图由场景图锁死、人物却一张参考图都没有**，
    脸全靠文字自由发挥。P9 s22 就是典型：场景/隧道/车灯全对，陈默的脸是另一张脸，
    林晚直接没画出来。
    """
    idx = comfy.index_by_class(wf)
    enc = (idx.get("TextEncodeQwenImage21") or [None])[0]
    if not enc:
        return 0
    imgs: dict[str, list] = {}
    nid = 20
    for i, p in enumerate(refs, start=1):
        try:
            up = await comfy.upload_image(p)
        except Exception:
            continue
        wf[str(nid)] = {"class_type": "LoadImage", "inputs": {"image": up}}
        imgs[f"image_{i}"] = [str(nid), 0]
        nid += 1
    if not imgs:
        return 0
    # resolution=0：参考图按自身分辨率拼进序列（1024 会把脸压糊）
    wf[enc]["inputs"]["images"] = imgs
    wf[enc]["inputs"]["resolution"] = 0
    return len(imgs)


async def _qwen_t2i(comfy, model, prompt: str, neg: str, refs: list[str],
                   qw: int, qh: int, seed: int, save_root: Path, prefix: str) -> Path:
    """单次 Qwen 文生图（可带参考图）——抽出来给"先出单人再合成"复用。

    【P44·2026-12-29】提示词撞编码器上限时在这里切段续写：多人镜的单人图与合成图
    都走这一个函数（`_qwen_multi_compose` 里两处调用），所以续段接线挂在这里
    就同时覆盖了「单人首帧 / 多人单人图 / 多人合成图」三条路。
    """
    _head, _ptail = _split_image_prompt_text(prefix, prompt)
    wf = comfy.apply_overrides(comfy.load_template("char_portrait_qwen.json"), {
        "positive_text": _head, "negative_text": neg,
        "EmptyLatentImage.width": qw, "EmptyLatentImage.height": qh,
        "KSampler.seed": seed,
        "KSampler.cfg": QWEN_CFG,   # 【#294】cfg 维持 1.0，负向靠模板里的 NAGuidance
        "UNETLoader.unet_name": model["weight"],
    })
    if refs:
        await _inject_ref_nodes(wf, comfy, refs)
    if _ptail:
        wf = _append_prompt_tail(wf, _ptail, comfy, label=prefix)
    out = await comfy.run(wf, filename_prefix=prefix, save_root=save_root,
                          timeout=_FRAME_TIMEOUT)
    if not out:
        raise ComfyUIError(f"Qwen 单人图生成没有返回文件（{prefix}）")
    return out[0]


# 单人图用的体位词（中文键 → 英文短语），与 script_service._POSTURE_EN 同一套取值
_POSTURE_EN_S = {"sit": "sitting", "stand": "standing", "kneel": "kneeling",
                 "crouch": "crouching", "lie": "lying on the floor", "run": "running",
                 "walk": "walking", "lean": "leaning against the door frame"}


def _scene_ref(db, shot: Shot) -> str:
    """本镜场景的资产锚图（`scenes.anchor_path`），取不到返回空串。

    【#194 用户口径】"出现 2 个人时，B 也应该有资产在库里；生成多人镜时 A 资产、
    B 资产、场景资产、道具资产都应该作为参考项一起服务于生图"。场景这张原来完全没进
    参考——构图靠文字描述"末班公交内景"，光影与座椅排布每次都不一样。
    名字常带后缀（镜头写「末班公交 - 车内」、资产叫「末班公交」），做双向包含匹配。
    """
    try:
        from ..db import Scene
        nm = str(getattr(shot, "scene_name", "") or "").strip()
        if not nm:
            return ""
        # 【#364 锁空间】先拿"三空景定标"里与本镜机位对应的那一张（正面/左前45°/右反打）。
        # 只拿一张主视角喂全片时，反打镜只能靠文字猜门在哪面墙 —— 同一个房间每换机位
        # 就换一次建筑。空景是按机位定过标的，直接对上就不会串。
        try:
            from . import craft_rules as _craft
            _ang = _craft.pick_scene_angle(db, shot)
            if _ang and Path(_ang).is_file():
                return _ang
        except Exception:
            pass
        rows = db.scalars(select(Scene).where(Scene.project_id == shot.project_id)).all()
        hit = None
        for sc in rows:
            sn = str(getattr(sc, "name", "") or "").strip()
            if sn and (sn in nm or nm in sn):
                hit = sc
                break
        if hit is None:
            return ""
        p = str(getattr(hit, "anchor_path", "") or "")
        return p if p and Path(p).exists() else ""
    except Exception:
        return ""


def _prop_main_ref(db, shot: Shot, limit: int = 1) -> list[str]:
    """本镜道具的**主视角干净图**（`p{pid}_prop{eid}_main_*.png`）。

    道具图没有独立的表字段，是按命名约定落在 `projects/<pid>/assets/` 下的；
    目录从首帧路径反推（`.../projects/9/shots/x.png` → `.../projects/9/assets/`），
    比按配置拼路径稳。取最新一张（版本号最大）。
    """
    try:
        from ..db import Prop
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
        names = [str(x).strip() for x in names if str(x).strip()][:limit]
        if not names:
            return []
        # 【#342】"道具状态与参考图冲突"：道具板画的是**收拢**的伞，而这一镜的动作是
        # 「撑开雨伞」——把折伞板喂进去，模型只会照着板子画一把折着的伞举在胸前
        # （P21 s1 连出两版都是这样：雨在、两人站位对、伞折着）。
        # 参考图表达的是"这东西长什么样"，不表达"它此刻是什么状态"；状态只能由文字说。
        _act_cn = " ".join(str(getattr(shot, k, "") or "") for k in
                           ("subject_action", "composition", "blocking", "state"))
        _open_act = bool(re.search(r"撑开|撑起|撑着|撑伞|打开.{0,3}伞|展开.{0,3}伞", _act_cn))
        if _open_act:
            names = [n for n in names if "伞" not in n]
        if not names:
            return []
        # 【#422】手动锚点优先：资产页「⚓ 设为锚点」钉过的图（用户上传的设计图或指定版本），
        # 这一镜就只认它——不再按 p{pid}_prop{eid}_main_*.png 的命名约定去猜最新一张。
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by_name = {p.name: p for p in rows}
        out: list[str] = []
        for n in names:
            obj = by_name.get(n) or _find_prop(rows, n)
            anc = str(getattr(obj, "anchor_path", "") or "") if obj is not None else ""
            if anc and Path(anc).is_file() and anc not in out:
                out.append(anc)
        if out:
            return out
        ff = str(getattr(shot, "first_frame_path", "") or "")
        if not ff:
            return []
        ads = Path(ff).parent.parent / "assets"
        if not ads.is_dir():
            return []
        for n in names:
            obj = by_name.get(n) or _find_prop(rows, n)
            if obj is None:
                continue
            cand = sorted(ads.glob(f"p{shot.project_id}_prop{obj.id}_main_*.png"))
            if cand:
                out.append(str(cand[-1]))
        return out
    except Exception:
        return []


def _prop_en_short(db, shot: Shot) -> list[tuple[str, str]]:
    """本镜道具的英文短名（#247 用）。返回 [(中文名, 英文短名)]。

    "道具没入画"这类失败换种子没用，得在提示词里**点名**再画一遍；点名要用英文短名
    （SDXL/Qwen 都认），否则又变成"the hand grips the 车票"。
    """
    try:
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
        names = [str(x.get("name") if isinstance(x, dict) else x).strip() for x in names]
        names = [n for n in names if n and n not in ("无", "None")]
        if not names:
            return []
        from ..db import Prop
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by_name = {p.name: p for p in rows}
        out = []
        for nm in names:
            rep = PROP_SHORT_EN.get(nm)
            if not rep:
                obj = by_name.get(nm) or _find_prop(rows, nm)
                if obj is not None:
                    try:
                        pj = json.loads(obj.prompt_json or "{}")
                    except Exception:
                        pj = {}
                    subj = str((pj or {}).get("subject") or obj.description or "")
                    words = [w for w in re.split(r"[,\s]+", subj)
                             if w and w.lower() not in ("a", "an", "the")]
                    rep = " ".join(words[:5])
            if rep:
                out.append((nm, rep.strip()))
        return out
    except Exception:
        return []


def _find_prop(rows, name: str):
    """按名字找道具，容忍同名异写（#356）。

    P22 现场：库里的道具叫「双卡收录机」，s11 的 props_json 写的是「收录机」，
    `by_name` 精确匹配直接落空 → 这一镜既拿不到道具参考图，也拿不到外观描述，
    模型只好自己重新发明一台（画成绿黄机）；s13 更是画成电子秤状的白盒。
    所以精确匹配失败时按「包含关系 + 别名表」再找一次，长名优先。
    """
    nm = str(name or "").strip().strip("「」【】 ")
    if not nm:
        return None
    for p in rows:
        if p.name == nm:
            return p
    alias = ""
    try:
        from . import prop_lexicon as _plx
        alias = _plx._ALIASES.get(nm, "")
    except Exception:
        alias = ""
    if alias:
        for p in rows:
            if p.name == alias:
                return p
    cands = [p for p in rows if nm in (p.name or "") or (p.name or "") in nm]
    if cands:
        return sorted(cands, key=lambda p: -len(p.name or ""))[0]
    return None


def _prop_subject(db, shot: Shot, name: str) -> str:
    """道具的英文主体描述（合成指令点名 + 尺寸句用）。"""
    try:
        from ..db import Prop
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        p = _find_prop(rows, name)
        if p is not None:
            try:
                pj = json.loads(p.prompt_json or "{}")
            except Exception:
                pj = {}
            return str((pj or {}).get("subject") or p.description or p.base_prompt or "")
    except Exception:
        pass
    return ""


def _prop_scale_tokens(db, shot: Shot, prompt: str) -> str:
    """道具物理尺寸尺度句（#242）：把"这东西到底多大"写成确定性约束。

    【为什么不能只靠提示词里的形容词】用户的原话是"这个实物应该一只手就能拿的东西，
    为什么做的像海报大小，都挡整个身体了"。模型对 "a small notice" 的理解完全是概率的，
    同一句话在 A5 与海报之间随机落点。行业里治这个病靠**几何锚**（DramaDirector 检索
    真实镜头的 depth+pose 当首帧条件），我们没有那条支路，就退一步用**物理尺寸**锚：
    道具设定里本来就写着 "roughly 10x6 cm" / "70 cm"，按它换算成"占人物身高最多几分之几"，
    写进提示词前段。同一句话在任何景别下都指向同一个物理量，比"small"稳定得多。
    """
    try:
        from ..db import Prop
        names = json.loads(shot.props_json or "[]") \
            if isinstance(shot.props_json, str) else (shot.props_json or [])
        names = [str(x.get("name") if isinstance(x, dict) else x).strip() for x in names]
        names = [n for n in names if n]
        if not names:
            return ""
        # 空镜没有人体参照物，尺度句没有意义
        chars = json.loads(shot.characters_json or "[]") \
            if isinstance(shot.characters_json, str) else (shot.characters_json or [])
        if not [c for c in chars if str(c).strip()]:
            return ""
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by_name = {p.name: p for p in rows}
        _act = " ".join(str(getattr(shot, k, "") or "") for k in
                        ("subject_action", "blocking", "beat")).lower()
        low_prompt = (prompt or "").lower()
        # 【#302】本镜点名了几个道具时，**只锚动作里真在用的那一个**。
        # 旧版按 props_json 顺序返回第一个命中项，P14 s16（动作：抽出信封夹层露出文件，
        # props=[工牌, 文件]）于是被锚成「工牌 = 一张卡」，画面里就出现一张卡大小的
        # 文件、以及一只巨型手——用户说的「道具奇怪 / 手巨型化」。
        _act_raw = str(getattr(shot, "subject_action", "") or "")
        _named = [n for n in names if n and n in _act_raw]
        for n in (_named or names):
            obj = by_name.get(n)
            if obj is None:
                continue
            try:
                _pj = json.loads(obj.prompt_json or "{}")
            except Exception:
                _pj = {}
            subj = str((_pj or {}).get("subject") or obj.description or obj.base_prompt or "")
            if not subj:
                continue
            # 只在本镜真的用得上这个道具时注入：名字出现在提示词里，或动作里在用它。
            # 否则会给"掐喉特写"这类镜头平白塞一句"这张纸多大"，把无关道具招回画面。
            if (n.lower() in low_prompt) or (n and n in _act_raw) or _prop_in_action(subj, _act):
                _clause = cbible.prop_scale_clause(subj)
                # 【#318】槽位为空、只剩中文 description 时（rebuild-slots 没跑成功的项目
                # 很常见），上面那句会抽不出英文主语 → 退回实物锚库的英文尺度句。
                if not _clause:
                    try:
                        from .real_scale import object_clause as _obj_clause
                        _clause = _obj_clause(f"{n} {subj}", n)
                    except Exception:
                        _clause = ""
                return _clause
        return ""
    except Exception as e:
        print(f"[#242] 道具尺度句生成失败: {e}", flush=True)
        return ""


def _identity_block(db, shot: Shot, name: str, ref_label: str = "image_1") -> str:
    """「同一个人」硬锚句（#241 升级为角色圣经六层）。

    【#239 为什么必须在生成时查库】拆解发生在资产确认**之前**：P11 全部 23 镜的
    `char_looks_json` 都是空数组（资产生成时角色行还不存在），于是 `solo_prompts_json`
    里一个人的外观词都没有，两条单人提示词甚至一模一样。单人图只能靠底模先验画人
    ——用户看到的"分镜里的人和资产图完全不像"就是这么来的。
    资产库才是唯一真相：生成时直接从 `characters.prompt_json` 取槽位，不回读拆解缓存。

    【#241 与旧版的差别】旧版只写 `same face and same hair` + 三段形容词，属于"文字复述"。
    新版走 `character_bible.bible_prompt()`：先把身份钉在参考图上（"不得重新设计这张脸"），
    再按 脸/发/上衣/下装/鞋/配饰/色板 逐层点名——每层都对应质检的一项，
    这样"哪一层不像"能被定位，而不是笼统地"像不像"。
    全景/远景不塞五官（会把远处的人顶成大头，历史实测），只留发型与服装。
    """
    try:
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id, Character.name == name)).first()
        if c is None:
            return ""
        try:
            slots = json.loads(c.prompt_json or "{}")
        except Exception:
            slots = {}
        if not isinstance(slots, dict):
            slots = {}
        _size = str(getattr(shot, "shot_size", "") or "") + \
            str(getattr(shot, "framing_start", "") or "")
        _wide = any(k in _size for k in ("全景", "远景", "wide", "establishing"))
        bible = cbible.bible_of(slots)
        txt = cbible.bible_prompt(bible, ref_label=ref_label, wide=_wide)
        if txt:
            return txt
        # 槽位全空时的最后兜底：至少把"这是参考图里的人"说清楚
        return f"the exact same person as {ref_label}, identical face and hair"
    except Exception as e:
        print(f"[#239] 身份锚句生成失败 {name}: {e}", flush=True)
        return ""


def _age_clause_of(db, shot: Shot, name: str) -> str:
    """角色年龄/体态锚（#248）。合成阶段每人都要带一句，否则默认画年轻人。"""
    try:
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id, Character.name == name)).first()
        if c is None:
            return ""
        slots = json.loads(c.prompt_json or "{}")
        if not isinstance(slots, dict):
            return ""
        return cbible.bible_of(slots).get("age") or ""
    except Exception:
        return ""


def _bible_neg_for_shot(db, shot: Shot, names: list[str] | None = None) -> str:
    """按角色圣经六层反推负面（肤色 / 鞋 / 面料 / 束发 / 儿童比例）。

    【P44·2026-12-29 用户现场】正向写了两遍 `sun-tanned skin`，首帧还是白净脸——
    因为底模先验就是"磨皮干净的 3D 少年"，而负面里一条肤色词都没有，等于给它留了路。
    `bible_neg()` 把每层的对立形列出来（麦色↔瓷白、草鞋↔布鞋、粗麻↔绸缎），
    这里只负责把本镜出场的前两个人拼起来。
    """
    try:
        if names is None:
            raw = shot.characters_json or "[]"
            names = json.loads(raw) if isinstance(raw, str) else (raw or [])
        names = [str(x).strip() for x in names if str(x).strip()][:2]
        if not names:
            return ""
        chars = db.scalars(select(Character).where(
            Character.project_id == shot.project_id)).all()
        by_name = {c.name: c for c in chars}
        out: list[str] = []
        for n in names:
            c = by_name.get(n)
            if c is None:
                continue
            try:
                slots = json.loads(c.prompt_json or "{}")
            except Exception:
                slots = {}
            txt = cbible.bible_neg(cbible.bible_of(slots))
            if txt:
                out.append(txt)
        if out:
            print(f"[P44] s{shot.idx} 圣经负面 {len(out)} 人", flush=True)
        return ", ".join(out)
    except Exception as e:
        print(f"[P44] 圣经负面生成失败 {e}", flush=True)
        return ""


def _prefer_outfit_first(refs: list[str]) -> list[str]:
    """全景/远景：把全身立绘提到 image_1，胸像特写降到 image_2。

    【#362 为什么要换序】参考图在位次上是有权重的，image_1 最强。胸像特写（512×512）
    排第一，等于告诉模型"把这颗头画大"——这就是全景合成图反复出成人占画高 70%、
    纯文本压到 49% 就到顶的那股拉力。交换后语义不变：`_look_tokens` 写的是
    "the same person as image_1 and image_2"，两张本来就是同一个人。
    """
    if len(refs) < 2:
        return refs
    try:
        a, b = Path(str(refs[0])), Path(str(refs[1]))
        if not _is_single_standing(a) and _is_single_standing(b):
            print(f"[#362] 全景优先：立绘 {b.name} 提到 image_1（脸 {a.name} 降为 image_2）",
                  flush=True)
            return [str(refs[1]), str(refs[0])] + list(refs[2:])
    except Exception:
        pass
    return refs


def _refs_for_name(db, shot: Shot, name: str) -> list[str]:
    """单人参考图：面部特写 + 全身立绘（顺序按景别）。

    【2026-12-23 全景优先喂立绘】全景/远景里脸只有几十像素，把 512×512 的胸像特写
    排成 image_1 就是在跟模型说"把这颗头画大"——实测全景合成图人占画高 71%，
    反复压到 49% 就到顶，真正的原因是参考图顺序。全景/远景把**全身立绘放第一位**，
    胸像降为 image_2（只用来对五官）；特写/近景维持 [脸, 立绘]。
    提示词侧不受影响：`_look_tokens` 写的是 "the same person as image_1 and image_2"，
    两张都是同一个人，交换顺序不改语义。
    """
    c = db.scalars(select(Character).where(
        Character.project_id == shot.project_id, Character.name == name)).first()
    if c is None:
        return []
    face = getattr(c, "face_lock_path", "") or ""
    if not face or not Path(face).exists():
        body = _outfit_choice(db, shot, name)
        return [body] if body else []
    body = _outfit_choice(db, shot, name)
    if not body:
        return [face]
    size = str(getattr(shot, "shot_size", "") or "")
    if any(k in size for k in _WIDE_SIZES):
        return [body, face]
    return [face, body]


# 多人布局/体位短语：单人版必须整段清掉，否则单人图里也会画出"第二个人"的站位
_SOLO_DROP = ("people in frame", "one person in frame", "no other characters",
              "clear gaps", "at left", "at right", "at frame left", "at frame right",
              "in the foreground", "further back", "one sitting", "one standing",
              "one lying", "one running", "one walking", "one leaning", "one kneeling",
              "one crouching", "both standing", "both running", "both sitting",
              # 【#195】单人图不能继承"过肩/背影"机位：单人阶段若生成背影，合成时模型
              # 拿不到这张脸，只能复制另一个人的脸（P9 s9 实测：林晚被画成又一个陈默）。
              "over-the-shoulder", "over-the-shoulder shot", "over the shoulder",
              "from behind", "rear view", "back view", "seen from the back")


_MALE_HINT = ("男性", "男子", "少年", "老汉", "大叔", "小伙", "他", "male", "man ", "boy")
_FEMALE_HINT = ("女性", "女子", "少女", "姑娘", "女孩", "老太", "她", "female", "girl", "woman")


def _gender_word(db, shot: Shot, name: str) -> str:
    """角色的性别词（female / male / 空）。

    【#195 为什么必须有】角色槽位里 `gender` 可以是空的（P9 林晚就没填），
    空了以后单人生成与合成提示词里都没有"这是女的"——模型默认按前一个人的样子
    再画一个男的，双人镜就变成"两个人共用一张脸"。
    取法：槽位 gender → 中文 description/base_prompt 的性别词 → 都没有返回空（不猜）。
    """
    try:
        from ..db import Character
        c = db.scalars(select(Character).where(Character.project_id == shot.project_id,
                                               Character.name == name)).first()
        if c is None:
            return ""
        try:
            pj = json.loads(c.prompt_json or "{}")
        except Exception:
            pj = {}
        # 性别在正式槽位 `identity` 里（"female, 25 years old"），不在 gender 键上
        blob0 = " ".join(str(pj.get(k) or "") for k in
                         ("identity", "appearance", "face", "hair", "clothing"))
        low0 = blob0.lower()
        if re.search(r"\b(female|woman|women|girl|lady)\b", low0) or "女性" in blob0 \
                or "女子" in blob0:
            return "female"
        if re.search(r"\b(male|man|men|boy|gentleman)\b", low0) or "男性" in blob0 \
                or "男子" in blob0:
            return "male"
        blob = f"{c.description or ''} {c.base_prompt or ''}"
        has_f = any(k in blob for k in _FEMALE_HINT)
        has_m = any(k in blob for k in _MALE_HINT)
        if has_f and not has_m:
            return "female"
        if has_m and not has_f:
            return "male"
    except Exception:
        pass
    return ""


def _solo_prompt(prompt: str, looks: list[str], keep_i: int,
                 names: list[str] | None = None, blocking: str = "",
                 posture_word: str = "") -> str:
    """从双人提示词里剥出"只有第 keep_i 个人"的版本。

    【为什么需要】"先出单人再合成"的第一步必须真的只画一个人：把整句双人提示词
    直接拿去生成，出来的还是一张双人图，等于没拆。
    可剥的三类内容：
      · 别人的外观段 —— 外观短句已随镜头落库（`char_looks_json`），按逗号段精确删除；
      · 布局/体位段 —— 关键词固定（people in frame / at left / one sitting …），整段丢；
      · 配角版还要剥掉"主角的戏" —— 承接句（still holding the paper）和点名主角的
        动作句（lin mo turns head to left）都是主角的，配角照抄就会画成"两个人各拿一张纸"。
        配角动作改由 blocking 派生（"moving towards center"），这段本来就写的是配角在干嘛。
    """
    parts = [p.strip() for p in (prompt or "").split(",") if p.strip()]
    drop: set[int] = set()
    for i, lk in enumerate(looks or []):
        if i == keep_i or not lk:
            continue
        for seg in [x.strip() for x in str(lk).split(",") if x.strip()]:
            for j, p in enumerate(parts):
                if j in drop:
                    continue
                if p.lower() == seg.lower():
                    drop.add(j)
                    break
    _lead = ""
    if keep_i > 0:
        # 配角版：把"主角的戏"整段摘掉。
        # 区间 = 从第 3 段（承接/动作开始处）到"本角色外观段"之前 —— 这一段全是
        # state_short 和主角动作（s3 实测是 "still holding the paper" /
        # "looking up as the door opens" / "lin mo turns head sharply to left"）。
        # 不去逐词判断英文人名（"lin mo" 与 characters 里的中文名对不上，判不出来），
        # 改按位置整段切；切掉的戏换成语料里本来就写配角在干嘛的 blocking。
        _first = ""
        if keep_i < len(looks) and looks[keep_i]:
            _first = str(looks[keep_i]).split(",")[0].strip()
        k = len(parts)
        if _first:
            for j in range(len(parts) - 1, 1, -1):
                if parts[j].lower() == _first.lower():
                    k = j
                    break
        if 2 < k <= len(parts):
            for j in range(2, k):
                drop.add(j)
        # 配角动作：blocking 里"谁在动"那句（去掉 at frame left/center 这类布局词）
        for seg in [x.strip() for x in (blocking or "").split(",") if x.strip()]:
            sl = seg.lower()
            if any(k2 in sl for k2 in ("frame center", "frame left", "frame right",
                                       "at left", "at right", "in frame")):
                continue
            _lead = seg
            break
    out = [p for j, p in enumerate(parts) if j not in drop]
    out = [p for p in out if not any(k in p.lower() for k in _SOLO_DROP)]
    # 【#195】原句太软：过肩镜里"前景那个大背影"照样被画进来（P9 s9 单人版实测）。
    solo = ("solo shot, exactly one single character, no other person anywhere in frame, "
            "no foreground shoulder or head, nobody entering the frame")
    # 幂等：这个函数会被调用两次（`_gen_frame` 的 `_look_tokens` 会把所有人外观
    # 再插一遍，所以要再剥一次），第二次进来时不能叠加出两句 solo 指令。
    out = [p for p in out if not p.lower().startswith("solo shot")]
    # 放最前：T5 类编码器对句首权重最高，插在第 3 位时实测压不住"过肩背影"。
    out = [solo] + out
    if posture_word:
        out = [p for p in out if p.lower() != posture_word.lower()]
        out = out[:3] + [posture_word] + out[3:]
    if _lead:
        out = out[:4] + [_lead] + out[4:]
    return ", ".join(out)


def _garment(look: str) -> str:
    """从外观长句里抽出"服装"那一串（`+` 连接的套装),用于合成指令点名。

    【为什么要单独抽】合成 prompt 只写 "same clothes as image 2" 是软约束，
    实测 s18 第 3 版两个人**都**被套上了乘客的黑风衣——模型把两张图当成了
    "同一套衣服的两种穿法"。把每人的服装用颜色+品类写死，才有区分度。
    """
    t = str(look or "")
    segs = [x.strip() for x in t.split(",")]
    keep = []
    for s in segs:
        low = s.lower()
        if any(k in low for k in ("shirt", "tie", "trousers", "pants", "coat", "jacket",
                                  "suit", "boots", "shoes", "sweater", "vest", "uniform",
                                  "skirt", "dress", "hoodie", "trench")):
            keep.append(s.replace("+", ", "))
    return ", ".join(keep)[:140]


_NAME_ALIAS = {"林默": ("lin mo", "linmo"), "陈默": ("chen mo", "chenmo"),
               "乘客": ("passenger",), "司机": ("driver",), "列车员": ("conductor",)}

# 纸面道具的统一净化描述。
# 【2026-12-08 实测】原文 "a yellowed medical report sheet with a crumpled texture and
# water stains" 有两个坑：① "medical report" 一出现，模型就往纸上画表格线和表头字
# （s17 `00013` 胸前那张纸出现了 grid + "UDDDD" 式伪字）；② "water stains" 让纸面
# 变成大片黄斑，看起来像脏污。改成只描述"一张空白黄纸"，材质细节一律不写。
_PAPER_BLANK_EN = ("a single blank off-white paper sheet, a physical sheet of paper, matte paper surface, "
                   "one flat unfolded sheet only, plain flat paper with soft fiber "
                   "texture and light creases, empty unprinted surface, not a screen, "
                   "not a tablet, not a backlit panel, no glow, "
                   "not a form and not a document, no ruled lines, no grid, no table, "
                   "no border, no box, no header, no characters, no writing")


_DEVICE_SCREEN_RE = re.compile(
    r"\b(radio|walkie|talkie|phone|smartphone|tablet|monitor|console|dashboard|"
    r"screen|display|handset|device)\b", re.I)
_SCREEN_BLANK_SUFFIX = (", its display panel is a plain unlit dark glass surface with a soft "
                        "uniform glow, completely blank, no characters, no digits, no icons, "
                        "no menu, no ui overlay")
# 【#196】纸类道具的负向只剩"别写伪字"：不再压 text/printed words——
# 那些词会让模型不敢写字，只能画"长得像字"的笔画，这正是伪字的来源。
_PAPER_FAKE_NEG = ("gibberish characters, garbled text, mangled letters, "
                   "duplicated characters, smudged illegible writing, "
                   "tablet, touch screen, display panel, glowing panel")

_SCREEN_NEG = ("screen text, digital numbers on screen, led digits, glowing characters, "
               "ui overlay, menu text, app icons, subtitle bar, battery icon")
# 【#390b P27 ep15 s24】屏幕上要读的**纯数码读数**（00:00 这类）例外：
# 这一镜的信息点就是"数字归零"，把屏幕压成空白等于把戏删掉。实测压空白的后果是
# 模型把 00:00 画成墙上的一块红色 LED 牌（版本 B 原样）：手机不见了，读数还在。
# 所以读数镜走"黑玻璃 + 一行七段数码"，负向只压 UI/图标/伪字，不压数码本身。
_READOUT_RE = re.compile(r"\b\d{1,2}\s*[:：]\s*\d{2}\b")
_SCREEN_NEG_READOUT = ("ui overlay, menu text, app icons, subtitle bar, battery icon, "
                       "gibberish characters, gibberish writing, printed words, logo, "
                       "clock on the wall, wall-mounted display, "
                       # 读数镜的"屏幕里是什么"才是主战场：不压的话模型会把整间厂房当成
                       # 屏幕内容画进玻璃（s24 一版：屏内是一座染厂，00:00 缩在顶端）。
                       "reflection of the room, machinery behind the glass, factory visible "
                       "in the screen, background seen through the display, photo on screen, "
                       "wallpaper on screen, split screen")
# 屏幕"显示内容"的动作句：`screen displays/shows/reads ... numbers/digits/code ...`
_SCREEN_SHOW_RE = re.compile(
    r"(?:the )?(?:small |tiny |lit |glowing )?(screen|display|panel|lcd)\s+"
    r"(?:displays?|shows?|reads?|flashes?)\s+"
    r"[^,]*?\b(?:numbers?|digits?|text|characters?|words?|codes?|data|readings?|"
    r"icons?|menu|countdown|symbols?)\b[^,]*", re.I)


def _screen_show_blank(prompt: str) -> str:
    """把"屏幕显示 XX"改写成"屏幕泛光、无内容"，掐掉屏幕伪字的**指令来源**。

    负面词与"空白屏"描述都只是补救，真正让模型写字的是动作句本身：
    `screen displays rapidly scrolling green numbers counting down`。
    这里保留设备与光色（绿色背光能造氛围、也是这一镜的信息点），只把"内容"去掉。
    实测触发词：displays / shows / reads / flashes + numbers|digits|text|code|countdown…
    """
    def _rep(m: re.Match) -> str:
        seg = m.group(0).lower()
        color = next((c for c in ("green", "red", "blue", "amber", "white")
                      if c in seg), "")
        glow = f"glows with a plain bright {color} backlight" if color \
            else "glows with a plain soft backlight"
        return f"{m.group(1)} {glow}, the panel stays blank with no characters"

    return _SCREEN_SHOW_RE.sub(_rep, prompt or "")


# 纸被写成平板：`a handheld tablet with glitching interface`
_PAPER_AS_SCREEN_RE = re.compile(
    r"\b(?:a |an |the |his |her |their )?(?:handheld |small |large |glowing |lit |digital |printed )?"
    r"(?:tablet|ipad|touchscreen|touch screen|phone screen|display panel|led panel)\b", re.I)
_PAPER_UI_FRAG_RE = re.compile(
    r"\b(?:with|bearing|showing|displaying|streaming)\s+(?:a |an |the )?"
    r"(?:glitching|glowing|scrolling|holographic|digital|animated|flickering|blank|blue|green)?"
    r"[\w\s'-]{0,24}?(?:interface|ui|hud|window|dashboard|screen content)\b", re.I)


# 纸**翻到背面**的动作/描述（2026-12-09）。
# 用户规则：「人看纸，看到的应该是有字的那面；背面是不是有字看情况，
# 且背面的文字与正面的文字不应该相同」。所以每一镜都要先判定朝向：
# 命中这里 → 贴背面那套内容（名单背面是调度批注、车票背面是乘车须知），
# 没命中 → 正面朝观众、贴正面内容。
_PAPER_BACK_RE = re.compile(
    r"\b(?:turn(?:s|ed|ing)?(?:\s+\w+){0,2}\s+over|flip(?:s|ped|ping)?(?:\s+\w+){0,2}\s+over|"
    r"turned away|reverse side|back side|back of (?:the )?(?:sheet|paper|list|ticket|page)|"
    r"other side|blank back)\b|背面|反面|翻过|翻面|翻到背", re.I)


def _paper_face_of(shot) -> str:
    """本镜观众看到的是纸的哪一面：`"front"` 或 `"back"`（默认正面）。"""
    txt = " ".join(str(getattr(shot, k, "") or "") for k in
                   ("subject_action", "blocking", "beat", "dialogue", "image_prompt"))
    return "back" if _PAPER_BACK_RE.search(txt) else "front"


def _paper_not_screen(prompt: str) -> str:
    """纸类道具镜里，掐掉"把这张纸写成平板"的说法。

    【2026-12-09 现场（项目 6 s2）】拆解层把"乘客名单"写成了
    `handheld tablet with glitching interface`，于是首帧出来是一块发蓝光、
    满屏乱码的平板——后面所有"贴纸面文字"的逻辑都无从下手（检测不到白纸）。
    纸就是纸：把 tablet/ipad/touchscreen 换成 paper sheet，UI 短语整段删掉。
    """
    t = _PAPER_UI_FRAG_RE.sub("", str(prompt or ""))
    t = _PAPER_AS_SCREEN_RE.sub("a plain paper sheet", t)
    t = re.sub(r"\s+,", ",", t)
    return re.sub(r"\s*,\s*,+", ", ", t).strip(" ,")


def _paper_blank(subject: str) -> str:
    """**屏幕类**道具 → 净化成"不显示内容"的描述；非屏幕道具原样返回。

    【#196 口径变更】纸类道具不再走这个函数：用户已确认"文字交给模型直接生成"，
    纸上必须写字（见 `_paper_texts`）。只有屏幕属于后期字幕层，才继续压成空白。

    【2026-12-08 现场（项目 7 s21）】对讲机屏幕特写那镜，屏幕上是成片绿色乱码数字。
    根因不只是负面压不住，而是这个函数把**整个对讲机**替换成了 `_PAPER_BLANK_EN`
    ——一张空白黄纸。设备类道具不能整段换掉（机身、天线、旋钮都得留），
    只能追加一句"屏幕是纯黑玻璃、不显示任何字符"，把字压掉而保留物件。
    """
    s = str(subject or "").strip()
    if not s:
        return ""
    if _DEVICE_SCREEN_RE.search(s):
        return "one single " + s + _SCREEN_BLANK_SUFFIX
    if _PAPER_EN_RE.search(s):
        return _PAPER_BLANK_EN
    return "one single " + s


def _side_of(name: str, blocking: str) -> str:
    """从 blocking 里解析某人站在画面哪边（`passenger at frame left, Lin Mo at frame right`）。

    【2026-12-08 定位到的真 bug】老版 `_compose_prompt` 把 list 第一个角色（林默）
    硬写成 "the man on the left"，但 s17 的 blocking 是"林默在右、乘客在左"——服装串、
    道具归属句、动作主语全部左右颠倒。
    """
    low = (blocking or "").lower()
    keys = [name.lower()] + list(_NAME_ALIAS.get(name, ()))
    for k in keys:
        m = re.search(re.escape(k) + r"[^,;]{0,30}?(frame left|frame right|left side|right side)", low)
        if m:
            return "left" if "left" in m.group(1) else "right"
    # 【#248】拆解的 blocking 是中文（"左侧：老陈（左），中景偏右：中年男子"），
    # 上面那套英文正则一个都匹配不到，于是 _who 里退回硬编码的"第一个人在右"，
    # 和 _compose_prompt 的默认"第一个人在左"直接打架 —— s21 的合成指令里
    # 同一个林晚同时被写成"左侧女性"和"右侧人物"，模型只能瞎猜。
    # 中文站位：看名字前后 10 个字内出现"左/右"（排掉同时出现的情况）。
    for m in re.finditer(re.escape(name), blocking or ""):
        seg = (blocking or "")[max(0, m.start() - 10):m.end() + 10]
        has_l, has_r = "左" in seg, "右" in seg
        if has_l and not has_r:
            return "left"
        if has_r and not has_l:
            return "right"
    return ""


_ZH_CACHE: dict[str, str] = {}


def _zh_to_en(text: str, timeout: float = 25.0) -> str:
    """中文句子 → 英文动作句（合成指令用）。

    【#248 为什么必须翻】Qwen-Image 的中文理解集中在"画什么"，对**动作关系**的
    服从度明显低于英文（s7 "抓住手腕用力拉扯" 出了"两人握手"，s21 "手中警棍"
    出了"空手并排站"）。合成指令是英文语境，夹一句中文动作模型只当装饰。
    """
    t = str(text or "").strip()
    if not t or not re.search(r"[\u4e00-\u9fff]", t):
        return t
    if t in _ZH_CACHE:
        return _ZH_CACHE[t]
    try:
        import httpx
        from ..config import OLLAMA_URL
        # 【2026-12-28】原来是写死的 `qwen3.5:4b`，那档已从本机移除；改走 `repair` 角色
        # （短小任务档，现在由 gemma4:e4b 兼）。实测译文更好，热态 0.3~0.4s/条。
        # 不改成 qwen3-vl:2b 的理由：它对纯文本 prompt 会被思考通道吃光预算，实测 4/4 返回空串。
        try:
            from . import llm_router
            model = llm_router.pick("repair", len(t))[0] or "gemma4:e4b"
        except Exception:
            model = "gemma4:e4b"
        payload = {"model": model, "stream": False, "think": False,
                   "messages": [{"role": "system", "content":
                                 "You translate Chinese shot descriptions into one short English "
                                 "sentence. Keep character names as-is (Chinese characters are "
                                 "fine). Keep concrete body parts, directions and props. "
                                 "No explanation, output the sentence only."},
                                {"role": "user", "content": t}],
                   # num_ctx 显式给 4096：不写就按模型默认上下文分配 KV，gemma4:e4b 在 8G 卡上
                   # 会和 ComfyUI 抢显存；翻译只要 120 token 输出，4096 足够。
                   "options": {"temperature": 0, "num_predict": 120, "num_ctx": 4096}}
        with httpx.Client(timeout=timeout) as c:
            r = c.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=payload)
            r.raise_for_status()
            out = str(((r.json() or {}).get("message") or {}).get("content") or "").strip()
        out = re.sub(r"^[\"'“”]|[\"'“”]$", "", out).strip()
        if out and re.search(r"[a-zA-Z]{3,}", out):
            _ZH_CACHE[t] = out
            return out
    except Exception as e:
        print(f"[#248] 动作翻译失败，退回原文: {e}", flush=True)
    return t


def _restage_action(names: list[str], blocking: str, action: str,
                    side_map: dict[str, str],
                    genders: dict[str, str] | list[str] | None = None) -> str:
    """把 subject_action 改写成"画面里的位置"说法，供合成指令使用。

    原句是拆解层产出的英文（`passenger tilts the report closer to Lin Mo's face`），
    名字是拼音/英文别名，合成器看不懂谁是谁，只能靠 the man on the left/right。
    不做这一步时，s17 的合成指令里**一个动作词都没有**，模型直接照着其中一张
    单人立绘交差（实测：一次只画林默、一次只画乘客）。
    """
    txt = str(action or "").strip()
    if not txt:
        return ""
    # 【#248】中文动作先翻成英文再换名：中文留在英文合成指令里时模型基本不执行
    # （s7 "抓住手腕拉扯" → "两人握手"）。翻译失败（ollama 掉线）才退回原文。
    txt = _zh_to_en(txt)
    for nm in names:
        side = side_map.get(nm, "")
        if not side:
            continue
        _g = (genders or {}).get(nm) if isinstance(genders, dict) else ""
        _w = "woman" if _g == "female" else ("man" if _g == "male" else "person")
        rep = f"the {_w} on the {side}"
        for k in [nm] + list(_NAME_ALIAS.get(nm, ())):
            txt = re.sub(re.escape(k), rep, txt, flags=re.I)
    return txt.strip(" ,.")


def _compose_prompt(names: list[str], shot: Shot, looks: list[str] | None = None,
                    post: dict | None = None, props: list[str] | None = None,
                    genders: list[str] | None = None,
                    papers: list[tuple] | None = None,
                    db=None) -> str:
    """合成指令：一张图里恰好两个人；每人的服装按名字点名，禁止互相串。

    【2026-12-08 三次试错记录】
    1. 第一版 "keep the person from the first image ... add the person from the
       second image"：s18 出了**三个人**（右侧多一个黑衬衫青年）——"add"这个动词
       让模型以为还能再加人，两张单人图各自的背景人物也被保留。
    2. 加强否定词到 negative 槽（CLIPTextEncode 文本）：s18 直接掉成一片黑糊
       （`00008`，只剩剪影）——这条 edit 链路 cfg 只有 2.5，吃不消强 negative。
       否定语义只能写进 positive。
    3. 只写 "same clothes as image 2"：s18 第 3 版两个人**都**变成黑风衣乘客，
       林默的蓝衬衫白领带没了。所以改成把每人的服装串直接写进指令。
    4. 【本轮】道具不进指令就被擦掉：s17 的黄报告（两人之间）、s20 的对讲机
       （林默手里）都没画出来——合成器把"另一张单图里没有的东西"当杂物删了。
       现在把主体道具点名，并交代它相对谁的位置，纸面额外要求空白无字。
    """
    a = names[0] if names else "the first character"
    b = names[1] if len(names) > 1 else "the second character"
    lk = [str(x) for x in (looks or [])]
    # 【#195 同脸根因】下面所有句子原先硬编码 "the man on the left / the second man"。
    # 双人镜里只要一个是女的（P9 s9 林晚），这句就把她也写成男人，模型照做——
    # 出来就是"两个同款男性"，再叠加"不同脸"的要求才勉强分出两张脸。
    gd = [str(x or "").strip().lower() for x in (genders or [])]
    ga = gd[0] if len(gd) > 0 and gd[0] in ("male", "female") else "person"
    gb = gd[1] if len(gd) > 1 and gd[1] in ("male", "female") else "person"
    g1 = _garment(lk[0]) if len(lk) > 0 else ""
    g2 = _garment(lk[1]) if len(lk) > 1 else ""
    bk_raw = getattr(shot, "blocking", "") or ""
    bk = bk_raw.lower()
    # 左右站位以 blocking 为准（老版本硬编码"第一个角色在左"，s17 正好左右颠倒）
    side_a = _side_of(a, bk_raw) or "left"
    side_b = _side_of(b, bk_raw) or ("right" if side_a == "left" else "left")
    side_map = {a: side_a, b: side_b}
    far = any(k in bk for k in ("shadow", "further back", "behind", "background", "looming"))
    _pose2 = str((post or {}).get(b) or (post or {}).get(names[1] if len(names) > 1 else "") or "")
    _pose_en = {"lie": "lying on the floor", "sit": "sitting", "kneel": "kneeling",
                "crouch": "crouching", "run": "running", "lean": "leaning on the seat rail"}
    _pw = _pose_en.get(_pose2.split(":")[0].strip().lower() if _pose2 else "", "")
    _low_all0 = f"{bk} {str(getattr(shot, 'subject_action', '') or '')}".lower()
    _close = any(k in _low_all0 for k in ("between", "hands it", "passes", "hand over",
                                          "hands over", "holds it out", "tilts",
                                          "closer to", "face"))
    where = (f"{_pw} on the {side_b} side" if _pw
             else (f"stands further back on the {side_b} side" if far
                   else f"stands on the {side_b} side"))
    if _close and not _pw:
        where = "is the one in the foreground"
    # 【2026-12-08 第 4 次实测·构图诊断】"两人左右并列、一样大"这种构图，这条 edit
    # 链路压不住：s17 连 3 版都是单人（`00008` 林默抱纸、`00010` 乘客单站、`00011`
    # 林默抱纸），加了动作句也照旧。而 s3 / s24 两个正样本都是**一前一后**（前景人 +
    # 中景人），说明模型能容纳两人的前提是"两个人有明确纵深差"。所以"道具在两人之间/
    # 贴近脸"这类镜改成过肩构图：前景那人侧背、中景那人面向镜头。
    if _close:
        parts = ["one single cinematic frame, exactly two people, no third person, "
                 f"over-the-shoulder composition: the {gb} on the {side_b} stands in the "
                 f"foreground at the {side_b} edge of the frame, turned three-quarters away "
                 f"from the camera with the shoulder and profile visible, the {ga} on the "
                 f"{side_a} faces the camera in the middle ground, both people fully in frame, "
                 "clear difference in depth between the two"]
        # 【2026-12-08 五修】过肩版会多画一个人：s17 `00015` 出了三个（左侧背身 +
        # 中间林默 + 右侧风衣），因为道具句把"面对镜头的人"单独点了一次名，模型
        # 就把他当成第三个主体。这里补一句把人数钉死，前景那位只露背和肩。
        parts.append("only these two people are in the frame, no third person, the "
                     "foreground figure is seen only from behind with the face not visible")
    else:
        # 【#251】原来这一句是全场统一的 "a medium two-shot, both people in the same
        # frame at the same size" —— 9 个双人镜的下发指令头一模一样，模型自然交出
        # 同一张"两人并排站车厢"。现在景别跟镜头卡走，纵深关系按镜号轮换：
        # 一前一后 / 一左一右带斜角 / 一个坐着一个站着，避免整集同构图。
        _sz = str(getattr(shot, "shot_size", "") or "")
        _fw = ("medium close-up" if any(k in _sz for k in ("近景", "特写"))
               else "wide" if any(k in _sz for k in ("全景", "远景")) else "medium")
        _v = int(getattr(shot, "idx", 0) or 0) % 3
        # 【#279b】重互动镜不能套"两人并排/一前一后站着"的构图先验。
        # P13 实测：s21 的动作是"突然张开双臂把林默完全包围"，合成器给出的还是
        # 两人并排、正对镜头、双臂摊开——姿势僵硬、动作不成立。动作句里有接触类
        # 动词时改成"面对面 + 已经贴上去"的中间态描述。
        _act_zh = str(getattr(shot, "subject_action", "") or "")
        _interact = any(k in _act_zh for k in (
            "包围", "抱", "扑", "掐", "扭打", "抓住", "拽", "推倒", "扇", "拉进", "锁喉",
            "按在", "压在", "撞进", "砸", "捂住", "贴近", "凑近", "拦住", "挡在"))
        if _interact:
            _arr = ("caught mid-interaction: the two figures face each other with bodies "
                    "angled into the action, one figure already closing in on the other, "
                    "weight shifted onto the front foot, arms and hands committing to the "
                    "movement, neither figure standing square to the camera, no static pose")
        else:
            _arr = (
                "one figure stands slightly in front of the other, clear depth separation",
                "the two figures stand at a slight diagonal to each other, bodies angled "
                "towards the centre of the frame",
                "one figure is seated and the other stands over them, different heights",
            )[_v]
        parts = [f"one single cinematic frame, exactly two people, no third person, "
                 f"a {_fw} two-shot, {_arr}"]
    if g1:
        parts.append(f"the {ga} on the {side_a} wears {g1}")
    else:
        parts.append(f"the {ga} on the {side_a} keeps the same outfit as in image 1")
    if g2:
        parts.append(f"the {gb} {where} and wears {g2}")
    else:
        parts.append(f"the {gb} {where}")
    parts.append("the face and hairstyle of the second figure come from image 2, its "
                 "outfit stays its own")
    # 领带/内搭串色治理：s17 `00012`（过肩版）人数终于对了，但中景的乘客内搭变成
    # "深蓝衬衫+白领带"（那是林默的）——乘客的外观串里本来就没写内搭，模型就顺手
    # 从前景那人身上借。所以对"风衣/外套类且没写衬衫"的一方，明确要求外套扣紧。
    _g1l, _g2l = (g1 or "").lower(), (g2 or "").lower()
    if "tie" in _g1l or "tie" in _g2l:
        _owner = side_a if "tie" in _g1l else side_b
        _other = side_b if _owner == side_a else side_a
        parts.append(f"only the person on the {_owner} wears a tie, the white collar "
                     f"belongs to that figure alone; the person on the {_other} has no "
                     "tie, no white collar")
    if g2 and ("coat" in _g2l or "jacket" in _g2l) and "shirt" not in _g2l:
        parts.append(f"the {gb} on the {side_b} keeps the coat buttoned shut, "
                     "nothing but its own dark collar shows under it")
    if ga != gb and "person" not in (ga, gb):
        parts.append(f"the two figures are clearly different at a glance: one is a {ga}, "
                     f"the other is a {gb}, the gender difference must be unmistakable")
    parts.append("they are two different people with different faces and different clothes, "
                 "do not swap their outfits, do not dress both of them the same way, "
                 "do not blend their clothing")
    # 动作句：老版本合成指令里**一个动作词都没有**，模型直接照抄其中一张单人立绘
    # （s17 实测：一版只画林默抱着纸，一版只画乘客站过道，两次人数都是 1）。
    _act = _restage_action(names, bk_raw, getattr(shot, "subject_action", "") or "",
                           side_map, {a: ga, b: gb} if len(names) > 1 else {a: ga})
    if _act:
        # 【#251】动作句原先挂在指令末尾（第 8~9 句），合成器读到那里已经只剩"两人
        # 并排站着"的先验；挪到第 2 句，让姿势先于服装/道具生效。
        parts.insert(1, f"action: {_act}")
    # 道具：合成器会把"只在其中一张单图里出现过"的东西当杂物删掉（s17 的黄报告、
    # s20 的对讲机都是这么丢的），所以必须点名 + 交代它跟谁的关系。
    # 但**只点名这一镜真正用到的道具**：s24 的 props_json 也挂着"DNA 报告单"（全片
    # 道具表），那一镜剧情是"林默躺在地上"，硬塞一张纸就又造出一个错误道具。
    _low_all = f"{bk} {str(getattr(shot, 'subject_action', '') or '')}".lower()
    # 道具"被单人握持"时点名最稳（s20 对讲机一次就对）；"在两人之间/正在递交"时
    # 不写死归属人，只说它悬在两人之间、贴近另一人的脸——写"某人手里"会让合成器
    # 把另一个人整个省掉（s17 `00008`/`00009` 两次都只剩林默）。
    # 【#248】道具"这一镜用不用"必须用**中文道具名**跟中文动作比：`props` 传进来的是
    # 英文外观短句（"black telescopic baton"），`_prop_in_action` 只认 ASCII 词，
    # 跟中文动作永远比不上 —— s21 的警棍因此从来没进过合成指令，VL 只能判"缺警棍"。
    # 先按 props_json 的中文名匹配，命中了再用它拿英文名与尺寸句；匹配不上再退回旧逻辑。
    _names_cn: list[str] = []
    try:
        _names_cn = [str(x).strip() for x in json.loads(shot.props_json or "[]") if str(x).strip()]
    except Exception:
        _names_cn = []
    _pr_cn = [n for n in _names_cn if n in _low_all]
    _pr = [str(p).strip() for p in (props or [])
           if str(p).strip() and _prop_in_action(str(p), _low_all)]
    _p0 = ""
    if _pr_cn:
        _p0 = _pr_cn[0]
    elif _pr:
        _p0 = _pr[0]
    if _p0:
        if any(k in _low_all for k in ("floor", "ground", "dropped", "fallen")):
            rel = "lying on the floor between them"
        elif any(k in _low_all for k in ("between", "hands it", "passes", "hand over",
                                         "hands over", "holds it out", "tilts")):
            # 【2026-12-08 实测】过肩构图下"前景那人"永远落在 image1（林默）身上——
            # 模型不按左右，只按图序。所以道具归属改用"面向镜头的那人"（image2=乘客）
            # 来指，否则纸会跑到前景那人手里，动作方向整个反掉（s17 `00014`）。
            rel = ("raised between the two people, held out from the foreground hand toward "
                   "the figure who faces the camera")
        else:
            # 【#248】道具归属不能按"主角在左"硬写：s21 的警棍在老陈手里（右侧男性），
            # 旧逻辑写成 "held by the female on the left"，模型就把警棍塞进林晚手边、
            # 缩成一小截，VL 直接判"警棍没入画"。改为按动作原文里"离道具最近的那个人"定归属。
            _act_raw = str(getattr(shot, "subject_action", "") or "")
            _pi = _act_raw.find(str(_p0))
            _owner, _best = "", 10 ** 6
            for _nm in names[:2]:
                for _m in re.finditer(re.escape(_nm), _act_raw):
                    if _pi >= 0 and _m.start() <= _pi and (_pi - _m.start()) < _best:
                        _best, _owner = _pi - _m.start(), _nm
            if _owner:
                _os = side_map.get(_owner) or ("left" if _owner == a else "right")
                _og = "female" if _owner == a and ga == "female" else (
                    "male" if (_owner == a and ga == "male") or (_owner == b and gb == "male") else "person")
                rel = f"held by the {_og} on the {_os} side"
            else:
                rel = f"held by the {ga} on the {side_a}"
        # 【#196】纸类道具不再要求空白：把原文写进去，让模型直接渲染（与首帧同一口径）。
        _is_paper = bool(_PAPER_EN_RE.search(str(_p0))) or any(
            k in str(_p0) for k in ("票", "纸", "名单", "单据", "报表", "信", "册", "照片"))
        if _DEVICE_SCREEN_RE.search(str(_p0)):
            _blank = _paper_blank(_p0)
        elif _is_paper:
            _pw = papers or []
            _ptxt0 = _pw[0][1] if _pw else ""
            _blank = (f'the paper sheet carries legible Chinese characters "{_ptxt0[:12]}", '
                      "characters correct and sharp, following the paper surface"
                      ) if _ptxt0 else "a plain paper sheet"
        else:
            # 【#248】非纸类道具（s21 警棍）原来也走这条分支，被写成 "a plain paper sheet"
            # ——模型真就画了一张纸，警棍彻底消失。改为用道具自己的英文短名 + 物理尺寸句。
            _en = dict(_prop_en_short(db, shot)).get(_p0, "") if db is not None else ""
            _subj = (_prop_subject(db, shot, _p0) if db is not None else "")
            _blank = (f"the {_en or _p0}" +
                      (f" ({_subj.split(',')[0][:40]})" if _subj else ""))
            if _subj:
                _sc = cbible.prop_scale_clause(_subj)
                if _sc:
                    _blank += ", " + _sc
        parts.append(f"keep the main prop in the frame: {_blank}, {rel}, "
                     "same shape and color as in the source image")
        if _is_paper or _DEVICE_SCREEN_RE.search(str(_p0)):
            parts.append("only one single sheet is in the frame, the prop is small and never "
                         "covers or replaces either person, both people stay fully visible")
        else:
            parts.append("the prop stays clearly visible and in proportion to the hand holding "
                         "it, it never covers either person's face, both people stay fully visible")
    # 【#279c 真 bug】这一行原来写死 "same subway interior"——那是 P11「末班地铁」做
    # 多人合成时留下的常量，从此**每一个多人镜**（不管哪个项目、哪个场景）都被要求
    # 画成地铁车厢：P13 s21（便利店包围镜）合成出来是地铁双人对站。改成从场景行取
    # 真实空间词；取不到时才用中性说法。
    _sp_env, _sp_light = ("", "")
    if db is not None:
        try:
            _sp_env, _sp_light = _scene_env_split(db, shot)
        except Exception:
            _sp_env, _sp_light = ("", "")
    _env_sentence = (f"same {_sp_env}" if _sp_env else
                     "the same location as the establishing shot")
    parts.append(f"{_env_sentence}, one continuous setting across the whole frame, "
                 "one consistent light direction, "
                 "one consistent rendering style across the whole frame, "
                 "single seamless frame, no collage, no split panels")
    # 【#199】多人镜也要吃微表情。这条合成路径**不走** `_gen_frame` 的兜底链，
    # 所以 skill_tokens 在这里原本完全不生效——P9 s9 重跑后落库提示词里一个表情词
    # 都没有，就是这条分支绕过了注入点。表情只给主角（names[0]），不写"两人都"，
    # 否则两张脸会同步做同一个表情，比不写还假。
    _expr = _skill_tokens(shot, "image")
    if _expr:
        parts.append(f"{a}'s face: {_expr}")
    return ", ".join(parts)


def _side_by_side(solos: list, save_root, prefix: str, w: int, h: int):
    """多人镜最后一档兜底：两张单人图左右并置（各自裁掉边缘 5% 后拼）。

    【#194】不追求接缝好看——它的意义是"这一镜一定有画面"，把 failed 变成"可返修"。
    左右各占半幅并互相叠 40px，避免中间出现一条硬缝；边缘用羽化 alpha 过渡。
    """
    from PIL import Image

    half = w // 2 + 40
    a = Image.open(solos[0]).convert("RGB").resize((half, h), Image.LANCZOS)
    b = Image.open(solos[1]).convert("RGB").resize((half, h), Image.LANCZOS)
    canvas = Image.new("RGB", (w, h))
    canvas.paste(a, (-40, 0))
    # 右图左边缘做 40px 羽化，压到左图上方，接缝不再是硬切
    mask = Image.new("L", (b.width, b.height), 255)
    for x in range(40):
        for_y = int(255 * (x / 40.0))
        for y in range(0, b.height, 1):
            mask.putpixel((x, y), for_y)
    canvas.paste(b, (w // 2 - 40, 0), mask)
    from pathlib import Path as _P
    # prefix 是 ComfyUI 的命名（带 "drama_studio/" 子目录），本地落盘时把子目录去掉：
    # 直接用 f"{prefix}_sbs.png" 会拼成 data/projects/13/shots/drama_studio/... 而该目录不存在，
    # 于是整镜 FileNotFoundError 失败（P14 s7 #294b 实测）。
    _leaf = str(prefix).replace("\\", "/").split("/")[-1]
    p = _P(str(save_root)) / f"{_leaf}_sbs.png"
    p.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(p)
    return p


def _merge_img_model(model: dict) -> dict:
    """多人合成专用底模：把 2511 edit 换回轻量 `img_qwen_image`。

    【为什么必须分开（现场记录）】`defaults.default_models.image_edit` 切到 2511 之后，
    多人合成路径也跟着加载 19GB 的 fp8 edit 权重；本机 8GB 显存要 offload 大半个模型，
    历史实测（#194 注释：P9 s9 两次）20 分钟不返回，而 `_qwen_t2i` 的超时是 900 秒，
    即"一镜最多白烧 15 分钟 × 9 个双人镜"。合成这一步的活是"把两张已经带好身份的单人图
    收敛成一张"，不需要 2511 的身份直灌能力；单人图/单帧仍在 2511 上出，风格不受影响。
    """
    try:
        if str(model.get("family") or "") == "qwen_image_edit":
            light = (registry().get("models") or {}).get("img_qwen_image")
            if light:
                return dict(light)
    except Exception as _e:
        print(f"[#256] 合成换轻模型失败，沿用原档：{_e}", flush=True)
    return model


async def _qwen_multi_compose(db, task, shot: Shot, project: Project, *, prompt: str, neg: str,
                             frame_type: str, save_root: Path, prefix: str,
                             w: int, h: int, seed: int, comfy, model,
                             qw: int, qh: int, state_prefix: str = "") -> Path:
    """多人镜：先每人出一张单人图，再用 Qwen-Image-Edit 合成成一张。

    【为什么绕这一圈（用户 2026-12-08 拍板的高成本路线）】
    双人镜一次成图时，第二个人物**完全不被锚定**：项目 7 s3 的 40 岁乘客被画成
    另一个年轻帅哥，因为他只占提示词里 12 个词，底模按"青年男性"先验自己补了一个人。
    把两张立绘同时塞进 `TextEncodeQwenImage21` 也不行 —— 实测输出 2×3 宫格拼贴，
    Qwen 把多图当成"多图对照任务"。唯一可靠的多图通道是 `TextEncodeQwenImageEditPlus`
    （edit 模型，image1/image2 各自独立编码，指令式合成）。
    代价：每人一张单人图（~35s）+ 一次编辑合成（~5min），一镜约 6 分钟。
    """
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]") if str(x).strip()]
    except Exception:
        names = []
    if len(names) < 2:
        raise ComfyUIError("多人合成通道要求至少两个角色")
    # 【#256】合成步骤换回轻模型（见 _merge_img_model 注释：避免一镜白烧 15 分钟）
    model = _merge_img_model(model)
    try:
        _looks_raw = json.loads(getattr(shot, "char_looks_json", "") or "[]")
    except Exception:
        _looks_raw = []
    _looks_raw = [str(x) for x in _looks_raw] if isinstance(_looks_raw, list) else []
    _look_map = {nm: (_looks_raw[i] if i < len(_looks_raw) else "")
                 for i, nm in enumerate(names)}
    # 【#248】角色名单按"这一镜真的在场"重排：拆解常把全片主角塞进 characters_json，
    # 而站位只写了两个人（s7 名单=林晚/老陈/中年男子，blocking 只有老陈+中年男子）。
    # 旧逻辑取 names[:2] → 单人图出的是**林晚 + 老陈**，跟镜头卡动作（中年男子拽老陈）
    # 根本不是一回事，出图只能变成"女性扶着男性"。先按站位/动作过滤，再取两人。
    if len(names) > 2:
        _bk_txt = f"{getattr(shot, 'blocking', '') or ''} {getattr(shot, 'subject_action', '') or ''}"
        _hit = [n for n in names if n and n in _bk_txt]
        if len(_hit) >= 2:
            names = _hit
    looks = [_look_map.get(nm, "") for nm in names]

    # 道具英文短句（props.prompt_json.subject 首段）：合成指令要点名，
    # 否则"只在一张单图里出现过"的道具会被当杂物删掉。
    _props_all = _prop_brief(db, shot, limit=2)

    solos: list[Path] = []
    try:
        _post = json.loads(getattr(shot, "posture_json", "") or "{}")
    except Exception:
        _post = {}
    for i, nm in enumerate(names[:2]):
        refs = _refs_for_name(db, shot, nm)
        if not refs:
            raise ComfyUIError(f"角色「{nm}」没有面部/立绘参考图，无法先出单人")
        # 【#194】单人图也吃场景与道具参考：本人站在什么车厢里、手里那张纸长什么样，
        # 都由资产图定，而不是每次靠文字重新想象（否则合成时两张单人图的背景对不上，
        # 场景锚也没地方生效）。
        for _extra in ([_scene_ref(db, shot)] + _prop_main_ref(db, shot, limit=1)):
            if _extra and _extra not in refs:
                refs.append(_extra)
        update_progress(db, task, 0.2 + i * 0.15,
                        f"先出单人 {i + 1}/{min(len(names), 2)}：{nm}（单人构图，不带另一人）")
        # 优先用组装层落库的单人提示词：它是在"每人外观/单人布局/本人动作/本身体位"
        # 都还分离着的时候渲染出来的，干净。运行时的 `_solo_prompt` 只作为兜底
        # （老数据没有这一列时），因为它必须从拼好的整句里回剥，`_look_tokens`
        # 又会把所有角色外观再插一遍，实测会把乘客的单人图画成林默。
        p = ""
        try:
            _sp = json.loads(getattr(shot, "solo_prompts_json", "") or "[]")
        except Exception:
            _sp = []
        if isinstance(_sp, list) and i < len(_sp) and str(_sp[i]).strip():
            p = str(_sp[i]).strip()
        # 【#195】落库的单人提示词是拆解时按"双人过肩镜"写的，含 over-the-shoulder 与
        # 双人布局词；不过一遍就必然画出第二个人（P9 s9 单人版里那个大背影）。
        if p:
            p = _solo_prompt(p, looks, i, names, getattr(shot, "blocking", "") or "",
                             _POSTURE_EN_S.get(str(_post.get(nm) or ""), ""))
        if not p:
            p = _solo_prompt(prompt, looks, i, names, getattr(shot, "blocking", "") or "",
                             _POSTURE_EN_S.get(str(_post.get(nm) or ""), ""))
            p = _solo_prompt(p, looks, i, names, getattr(shot, "blocking", "") or "",
                             _POSTURE_EN_S.get(str(_post.get(nm) or ""), ""))
        # 【#239】单人图必须**明确只画这一个人、且长得和资产一样**。
        # ① 先摘掉"另一个人的名字"：拆解缓存为空时两条单人提示词会一模一样
        #    （P11 s2 的乘客1 那条直接写着 "Lin Wan left"），生成的就是主角的脸。
        _al = _name_en_map(db, shot.project_id)
        _segs = [x.strip() for x in p.split(",") if x.strip()]
        _keep_segs = []
        for _sg in _segs:
            _low = _sg.lower()
            _drop_it = False
            for _other in names:
                if _other == nm:
                    continue
                for _alias in [_other] + list(_al.get(_other, [])):
                    _alias = str(_alias).strip().lower()
                    if _alias and re.search(rf"\b{re.escape(_alias)}\b", _low):
                        _drop_it = True
                        break
                if _drop_it:
                    break
            if not _drop_it:
                _keep_segs.append(_sg)
        p = ", ".join(_keep_segs)
        # ② 身份锚句（性别年龄+五官+发型+服装+指向参考图）
        _idb = _identity_block(db, shot, nm, ref_label="image_1")
        if _idb:
            p = p.rstrip(" ,.") + ", " + _idb
        # ③ 场景锚词：单人图背景必须和主镜一致（P11 s2 单人生成成了"夜景街道"，
        #    合成时两张单人图的背景对不上，合成只能靠场景参考图硬拉）。
        _senv = _scene_env_tokens(db, shot)
        if _senv and _senv[:16].lower() not in p.lower():
            p = p.rstrip(" ,.") + ", " + _senv
        # 纸面道具的单人图同样要"空白纸"：主角单人图里那张报告，是合成时唯一
        # 的道具依据，若单图阶段就糊满伪字，合成只会把伪字一起搬过去。
        # 【#195】单人图必须让"脸"进画：补性别词 + 明确正面/四分之三侧脸。
        # 没有这两句时，过肩镜的单人版会画成纯背影（实测 s9 林晚），合成拿不到脸。
        _g = _gender_word(db, shot, nm)
        _add = [x for x in (_g, "face clearly visible, three-quarter front view, full head in frame")
                if x and x.lower() not in p.lower()]
        if _add:
            p = p.rstrip(" ,.") + ", " + ", ".join(_add)
        # 【#196】单人图里的纸同样要带字（多人镜里那张名单是唯一的道具依据，
        # 单人阶段画成白纸，合成阶段就没有文字可继承）。
        _pp = [x for x in _props_all if _PAPER_EN_RE.search(str(x))]
        if _pp:
            if _DEVICE_SCREEN_RE.search(str(_pp[0])):
                p = (p.rstrip(" ,.") + f", {_paper_blank(_pp[0])}")
            else:
                _pw1 = _paper_texts(db, shot)
                if _pw1 and _pw1[0][1]:
                    p = (p.rstrip(" ,.") +
                         f', the paper carries legible Chinese characters "{_pw1[0][1][:12]}", '
                         "characters correct and sharp, following the paper surface")
        # 【#361】单人图同样要清 "no X" 从句：Qwen 只认名词不认否定，正向写
        # "no shop shelves" 就等于点名画货架（主通道 `_qwen_frame` 同款修法）。
        p, _xneg1 = _split_negations(p, people_present=True)  # 双人镜单人图：必然有人物
        if _xneg1:
            neg = ", ".join([x for x in ([neg or ""] + _xneg1) if x])
        out = await _qwen_t2i(comfy, model, p, neg, refs, qw, qh, seed + i,
                             save_root, f"{prefix}_solo{i + 1}")
        solos.append(out)

    # 【#194 换合成方案】原来这一步用 Qwen-Image-Edit(2511) 把两张单人图合成。
    # 本机 8GB 显存实测每次都卡死在 55%：fp8 的 Edit 模型要 offload 大半，20 分钟
    # 都不返回（P9 s9 连跑两次都是「超时 20 分钟」），一镜成本远高于收益。
    # 改成两步都便宜的路子：
    #   ① 单人A 当 init 的普通 img2img（denoise 0.62，一次采样 ~50s），A 的脸与构图
    #      由 init 直接继承，第二人靠 `_compose_prompt`（含各人 looks / 站位 / 道具）落位；
    #   ② 仍失败则 PIL 左右拼接兜底，保证"这一镜一定有图"，不至于整镜 failed。
    # 【#194 用户口径】合成阶段把**四类资产一起当参考**：A 单人图、B 单人图、
    # 场景锚图、道具主图。两张单人图已经各自带过场景/道具参考，这里再把原资产塞进来，
    # 是为了让"这一镜的场景与道具"有唯一答案（两张单人图的背景可能不一致）。
    _genders = [_gender_word(db, shot, nm) for nm in names[:2]]
    _refs_all = [str(solos[0]), str(solos[1])]
    for _extra in ([_scene_ref(db, shot)] + _prop_main_ref(db, shot, limit=1)):
        if _extra and _extra not in _refs_all:
            _refs_all.append(_extra)
    update_progress(db, task, 0.55,
                    f"合成：{len(_refs_all)} 张参考（双人 + 场景 + 道具）合成单帧")
    # 【#195】多图参考最容易犯的错是"把两张参考的脸平均成一张"（P9 s9 实测两人同脸）。
    # 解法是把"谁站在哪一侧、各是什么性别/发型/衣着"逐人写死，并明确两个人不一样。
    _who = ""
    # 【#248】站位必须只从 blocking 解析一次，左右两段话共用同一份映射。
    # 旧代码这里是 `"frame right" if _i == 0 else "frame left"`——第一个人硬写成在右，
    # 而 `_compose_prompt` 里同一人默认在左（blocking 是中文、"左侧：林晚"解析不出来时），
    # s21 的合成指令于是同时出现"左侧女性"和"右侧林晚"，模型只能各画一半。
    _bk_all = getattr(shot, "blocking", "") or ""
    _sA = _side_of(names[0], _bk_all) or "left"
    _sB = _side_of(names[1], _bk_all) or ("right" if _sA == "left" else "left") \
        if len(names) > 1 else "right"
    for _i, _nm in enumerate(names[:2]):
        _lk = str(looks[_i]).strip() if _i < len(looks) and looks[_i] else ""
        _gd = _gender_word(db, shot, _nm)
        # 【#239】拆解缓存 char_looks_json 可能是空的（拆解早于资产确认），
        # 空的时候合成指令里只剩"female"一个词，两张脸必然被平均。改为回查资产槽位。
        _idb = "" if _lk else _identity_block(db, shot, _nm, ref_label=f"image_{_i + 1}")
        # 【#248】年龄锚无论如何都要进合成指令：`looks` 是缓存，老数据没有这一层，
        # 而"50 岁的保安"正是靠这句才不会在合成时被画成二十几岁。
        _age = _age_clause_of(db, shot, _nm)
        _has_age = bool(_age) and str(_age.split(",")[0]).lower() in (_lk or "").lower()
        _desc = ", ".join([x for x in ("" if _has_age else _age, _gd, _lk or _idb) if x])
        _side = f"frame {_sA}" if _i == 0 else f"frame {_sB}"
        _who += f"; the figure on {_side} is {_nm} ({_desc}), face from its own reference"
    _szc = str(getattr(shot, "shot_size", "") or "")
    _close_merge = any(k in _szc for k in ("特写", "近景", "close", "detail"))
    _merge_tail = (", two distinctly different people with different faces, different "
                   "hairstyles and different clothing" + _who +
                   ", both characters standing in the same single scene, one seamless frame")
    if _close_merge:
        # 【#294b/#325】特写/近景的双人合成必须**从第一句就收画幅**：旧写法先要求
        # "same floor line / same eye level / weight on one leg"（全是全身站姿语言），
        # 末尾才补一句 close-up——两句权重差不多，模型按先出现的全身先验落笔。
        # P18 S1（师徒特写）实测就是一张"两个全身人站在雨夜街道"的中全景。
        _merge_tail += (", both figures framed tight: heads, shoulders and chests only, "
                        "both faces large in the frame and clearly readable, the nearer "
                        "figure slightly larger in frame, shoulders overlapping in depth, "
                        "caught mid-action rather than posing")
    else:
        # 【#280a】P13 s23 实测：合成指令只写了"两人"，模型把第二个人画成一个
        # 小人站在第一个人胸口上（比例完全错）；s21/s22 又都落成"两人并排立正
        # 面向镜头"的立绘感。这两条先验必须显式否定：同地平线/同眼高/成年同比例，
        # 且两人在纵深上错开、身体朝向彼此，而不是排队照相。
        _merge_tail += (", both figures stand on the same floor line at the same eye level "
                        "and the same adult body scale, one figure slightly nearer the "
                        "camera and the other a step behind, bodies angled toward each "
                        "other with weight on one leg, caught in the middle of the action "
                        "rather than posing")
    _merge_tail += (", no collage, no split screen, no panel layout, no duplicated body, "
                    "do not copy one face onto both figures")
    _papers_all = _paper_texts(db, shot)
    # 【#294b】双人特写/近景走合成时，合并指令默认把两人摆成"同地平线全身站立"——
    # s7（镜头卡写的是特写）合成出来是一张双人全身照，景别与镜头卡不符。
    # 特写/近景的合并指令必须显式收画幅：上半身进画、胸线以下切掉。
    # 【#325】收画幅已并入上面的 `_close_merge` 分支（先入为主），这里只补负向词，
    # 避免同一句 "close-up framing" 在提示词里出现两次互相稀释。
    # 【#295 四修】合成通道会把两张单人图的夜景"中和"成灰白天光：s7 的合成结果地面灰白、
    # 天空发灰，跟同场其他镜的冷蓝夜雨完全不是一场戏（用户第 11 条）。合成指令里
    # 「consistent lighting」管不住这件事，必须把夜景的先验正面写进合并句。
    # 【#325 P18 现场】旧句写死了"street-lamp / 湿沥青反光"这套**城市夜景**先验：
    # 汉代墓室里的一场特写被合成成"雨夜城市街道 + 路灯 + 电线杆"（S1 实测）。
    # 夜景先验必须按场景年代分档：古代/室内 → 火把 + 油灯；现代都市 → 路灯霓虹。
    _lit = f"{getattr(shot, 'image_prompt', '') or ''} {getattr(shot, 'light', '') or ''}".lower()
    _sc_hint = (f"{_scene_env_tokens(db, shot)} "
                f"{getattr(shot, 'scene_name', '') or ''} "
                f"{getattr(shot, 'image_prompt', '') or ''}").lower()
    _premodern = any(k in _sc_hint for k in (
        "tomb", "ancient", "dynasty", "han ", "tang ", "palace", "temple", "tunnel",
        "cave", "catacomb", "sarcophagus", "torch", "oil lamp", "hanfu",
        "古墓", "墓", "汉代", "古代", "宫殿", "客栈", "油灯"))
    if "night" in _lit or "night" in (getattr(shot, "scene_name", "") or ""):
        # 【#327 P19 现场】旧代码把"前现代 + 夜"一律写成"dark enclosed ancient interior"，
        # 于是 [外][夜] 暴雨的锁妖井边被合成成"洞窟 + 火把 + 无雨"（s2 实测），
        # 与剧本的暴雨外景直接冲突。内外景必须分开写。
        # 【#327 二修】首版用 `k in _sc_hint` 判室内，被**子串**骗了：镜头卡的
        # "with headroom above" 命中 "room"、"grey streaks at temples" 命中 "temple"，
        # 结果 int_ext 明明写着"外"，仍然走室内火把分支（s21 实测：悬崖井边变砖墙洞窟）。
        # 现在以 int_ext 为权威；只有它为空时才退回关键词，且一律按词边界匹配。
        _ie = (getattr(shot, "int_ext", "") or "")
        if "内" in _ie:
            _indoor = True
        elif "外" in _ie:
            _indoor = False
        else:
            _indoor = bool(re.search(
                r"\b(indoor|interior|cave|cavern|tomb|catacomb|room|hall|chamber|"
                r"underground|basement|tunnel)\b", _sc_hint))
        if _premodern and _indoor:
            _merge_tail += (", the scene is a dark enclosed ancient interior lit only by "
                            "warm torch flame and a dim oil lamp, heavy darkness beyond "
                            "the firelight, smoke haze in the air, no electric light, "
                            "no street lamps, no daylight, no wet asphalt, no modern city")
        elif _premodern:
            _merge_tail += (", the scene is outdoors at night in heavy rain, torch flame and "
                            "oil lanterns are the only light sources, wet stone ground "
                            "reflecting the flames, rain streaks visible, no electric light, "
                            "no street lamps, no modern buildings, no daylight")
        else:
            _merge_tail += (", the whole scene is at night, cool blue street-lamp key light and "
                            "warm sodium accents, dark night sky, wet pavement mirroring the lamps, "
                            "deep shadows, no daylight, no overcast grey, no flat white ambient")
    out = []
    _mp = _compose_prompt(names, shot, looks, _post, _props_all,
                          _genders, _papers_all, db=db) + _merge_tail
    # 【#248/#250】风格头必须补在最前：合成指令里只有句中的厚涂描述，
    # 两张单人图 + 场景图一起喂时，模型会按写实 CG 先验落笔（s7 00003 出了写实人像）。
    # #250 起不再从 `shot.image_prompt` 抠前两段（那两段本身就可能是空的或不是风格词），
    # 直接用项目风格锁原句，缺了就补。
    _lk = _style_lock_text(getattr(project, "style_preset", None))
    if _lk:
        _mp = _force_style_head(_mp, _lk)
    elif (getattr(shot, "image_prompt", "") or "").strip():
        _style_head = ", ".join([x.strip() for x in
                                 (shot.image_prompt or "").split(",")[:2] if x.strip()])
        if _style_head and _style_head.lower() not in _mp.lower()[:140]:
            _mp = f"{_style_head}, {_mp}"
    # 【#199 / #198 补漏】合成路径此前从不写 `_sent_prompt`，`_record_frame` 于是
    # 一直记 `shot.image_prompt`（拆解原值）——多人镜的"实际发了什么"根本查不到。
    # 【#256】状态账本前缀在这里补回：`_qwen_frame` 早在进合成分支之前就算好了
    # `_cont`（上镜倒下/淋湿/换手持棍），但合成路径**整句重建**提示词，旧代码把这层
    # 直接丢了——双人镜恰恰是最需要"姿势与持有物承接"的镜。
    if state_prefix:
        _mp = state_prefix + _mp
        print(f"[#256] s{shot.idx} 合成路径补连续性前缀", flush=True)
    # 【#280a】合成专用负向：小人/玩偶/并排立正/贴纸式人像。多人合成最容易出的三类废图。
    _cneg = (neg + ", " if neg else "") + (
        "miniature person, tiny figure standing on the other person's body, small doll figure, "
        "action figure, chibi, child-sized adult, two adults in a lineup, both facing the camera "
        "squarely like a photo pose, character sheet pose, mannequin pose, stiff symmetric pose, "
        "pasted-on second figure")
    if _close_merge:
        _cneg += (", full body shot, feet, legs, wide shot, distant figures, tiny heads, "
                  "crowded environment")
    # 【#327】合成底模 img_qwen_image 是"半写实"先验：2D 族（国漫/厚涂/水墨…）的
    # 双人镜一律被它拉成 3D CG（P19 s2 实测：单人镜是赛璐璐国漫，合成镜变 3D 渲染，
    # 质检按"要 2D 动画，画面是 3D"判 fail —— 判据没错，是这一步漂了）。
    # 风格锁写在最前对编辑/合成类模型权重偏低，必须在**句尾**再加一次族锚，并把反族词写进负向。
    try:
        _fam = style_family(getattr(project, "style_preset", None))
    except Exception:
        _fam = ""
    if _fam in ("anime", "paint"):
        _mp += (", single flat cel-shaded 2D animation frame, clean ink lineart, "
                "flat color fills, painterly 2D background, no 3D render, no photoreal skin")
        _cneg += (", 3d render, cgi, octane render, unreal engine, photorealistic, "
                  "realistic skin texture, subsurface scattering, plastic 3d model, "
                  "pixar style, disney 3d")
    elif _fam == "3d":
        _mp += (", single clean stylized 3D CG frame, physically based shading, "
                "consistent 3D character model, no live-action photo")
        _cneg += ", live-action photograph, real human photo, 2D flat cel shading"
    shot._sent_prompt = _mp
    try:
        out = [await _qwen_t2i(comfy, model, _mp,
                               _cneg, _refs_all, qw, qh, seed + 99, save_root,
                               f"{prefix}_merge")]
    except Exception as e:
        print(f"[#194] 多参考合成失败：{type(e).__name__}: {e}", flush=True)
        out = []
    if not out:
        # 回退一档：A 单人图当 init 的 img2img（脸与构图由 init 继承，B 靠提示词落位）
        update_progress(db, task, 0.62, "合成回退：单人A 当 init 的 img2img（denoise 0.62）")
        try:
            up1 = await comfy.upload_image(str(solos[0]))
            wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
                "positive_text": _mp,
                "negative_text": neg,
                "LoadImage.image": up1,
                "ImageScale.width": qw, "ImageScale.height": qh,
                "KSampler.denoise": 0.62, "KSampler.seed": seed + 99,
                "UNETLoader.unet_name": model["weight"],
            })
            out = await comfy.run(wf, filename_prefix=prefix, save_root=save_root, timeout=600)
        except Exception as e:
            print(f"[#194] 双人 img2img 合成失败，回退左右拼接：{type(e).__name__}: {e}", flush=True)
            out = []
    if not out:
        out = [_side_by_side(solos, save_root, prefix, w, h)]
    if (qw, qh) != (w, h):
        from PIL import Image
        with Image.open(out[0]) as im:
            im.convert("RGB").resize((w, h), Image.LANCZOS).save(out[0])
    return out[0]


# 【历史分支，已停用，2026-12-08】原来的两种判断：
#   1) 多人镜一律 Qwen —— 依据是实测：SDXL 双路 IPAdapter + depth 站位图连跑 9 版
#      （`p6_s3_first_00007` ～ `00015`）全部崩成"大头 / 两个人偶 / 座椅状物体"；
#      同一句提示词在 Qwen 上一次就出对（`probe_multi_00001`）。
#   2) 单人镜只有 特写/近景/中景 放行，全景/远景留在 SDXL。
# 第 2 条正是项目 7「s1 厚涂 vs s2 Q 版卡通」断裂的来源，已整条删除：
# 景别不该决定底模家族，底模只该由风格锁决定。


_PAPER_WORDS = ("newspaper", "newsprint", "paper", "document", "printed report",
                "report", "notice", "flyer", "poster", "leaflet", "sheet",
                "coffee", "cup", "tucked", "its edges", "blank",
                "printed", "letters", "headline", "headlines",
                "报纸", "通报", "文件", "公文", "传单", "纸张", "告示", "咖啡杯", "杯子")


def _strip_paper_words(prompt: str, names: list[str] | None = None) -> str:
    """把提示词里"纸/报纸/通报"那些短句整段摘掉（#230 纸面合成的配套）。

    纸面合成镜要让模型画空手，但镜头卡里的提示词本来就写着"手里拿着一张旧报纸"，
    只加负面词压不住（模型照样画）。这里按逗号切段、逐段判断，命中的段整段丢，
    顺序和其余描述保持不变。
    """
    hits = [w.lower() for w in _PAPER_WORDS] + [str(n).strip().lower() for n in (names or []) if str(n).strip()]
    keep = []
    for seg in [s.strip() for s in (prompt or "").split(",") if s.strip()]:
        low = seg.lower()
        if any(h and h in low for h in hits):
            continue
        # 纸上的字也别留给模型：带引号/数字/“reads”的短句一律摘掉，
        # 否则它会把"陈默车祸现场 2014"写到手上、袖口上（s4 的 00021 实测）。
        if any(ch.isdigit() for ch in seg) or "read" in low or "文字" in seg \
                or "reads" in low or "\"" in seg or "“" in seg:
            continue
        keep.append(seg)
    return ", ".join(keep)


async def _gen_frame(db, task, shot: Shot, project: Project, *, frame_type: str,
                     params: dict | None = None) -> Path:
    params = params or {}
    preset = (project.style_preset if project else "") or "anime_2d"
    genre = (getattr(project, "genre", "") if project else "") or ""
    fam = style_family(preset)
    # 【2026-12-09 定稿：首帧只剩 Qwen 一条通道】这里原来要按风格族从 SDXL 池里点名底模
    # （3d/photo→RealVisXL、anime/paint→AnimagineXL）并写进 task.model_key。现在提前到
    # 函数末尾无条件走 `_qwen_frame`，底模由它自己 `pick_model("scene","high",
    # model_key="img_qwen_image")` 定，这段 sdxl 选型整个作废。
    # 保留 `fam` 是因为下面还有 `_default_w` / `real` 两处按族取值的旧逻辑在（虽已不走），
    # 以及 `_look_tokens` 等兜底函数内部仍按风格族分支。
    prompt = shot.end_frame_prompt if frame_type == "end" else shot.image_prompt
    if frame_type == "end" and not (prompt or "").strip():
        # 【2026-12-08】尾帧提示词为空时回落，而不是整镜失败。
        # 项目 7 的 s1 尾帧一直空着（`needs_end_frame=1`、`end_frame_path=""`），
        # 成片里 s1→s2 只能硬切 —— 而用户看到的正是"分镜 1 和 2 完全接不起来"。
        # 拆解偶尔不给 end prompt，这时用首帧提示词 + 本镜动作推进当尾帧，
        # 尾帧本来也是以首帧为底图 img2img（denoise 0.42），构图一致、动作小幅推进即可。
        base = (shot.image_prompt or "").strip()
        act = (shot.subject_action or "").strip()
        if base:
            prompt = base + (", " + act if act else "") + \
                ", slight motion progression, same framing and lighting"
    if not prompt:
        raise RuntimeError(f"镜头 #{shot.idx} 的{'尾帧' if frame_type == 'end' else '首帧'}提示词为空，先点「重组装提示词」")
    # 生成时兜底承接：独立生成（无接力源）的同场景镜头也带上镜连续性提示，
    # 压"每个镜头都重新开始"的断裂感（接力 img2img 走 chain_shot_frame 自有承接词）
    if frame_type == "first":
        prev = db.scalars(select(Shot).where(
            Shot.episode_id == shot.episode_id,
            Shot.idx == shot.idx - 1)).first()
        if prev is not None and (prev.scene_name or "") == (shot.scene_name or "") \
                and "same location" not in prompt.lower():
            # 【2026-12-07】这里原来写的是 "continuous scene from the previous shot"。
            # Qwen-Image 把 "continuous ... from the previous shot" 读成"连续多帧"，
            # 直接在竖长画幅里画成上下三格、而且第 2/3 格几乎是同一构图的两个变体
            # （`p6_s5_first_00007/00008`）。它对应的 SDXL 无此问题，但同一句提示词
            # 两个通道共用，只能在词面上避开"连续帧"语义：改说"同一地点、同一光照"。
            prompt = (prompt + ", same location as the previous shot, "
                      "consistent lighting and character appearance")
    # 运行时兜底：motion_json 里存了动作控制但提示词未含 → 生成前补上（编辑即时生效）
    mtok = _motion_static_tokens(shot)
    if mtok and mtok[:24].lower() not in prompt.lower():
        prompt = prompt + ", " + mtok
    # 运行时兜底：风格词库（按风格锁挂载的领域词）未进提示词时补上
    _hm, _hh = _vf_hook(shot)
    vtok = _vocab_positive(preset, genre, shot.idx, max_hooks=_hm, hook_hint=_hh,
                              preset_kinds=_vocab_kinds(shot))
    if vtok and not _vocab_already_in(prompt, vtok):
        prompt = _append_vocab_unique(prompt, vtok)
    # 运行时兜底：打斗词库（动作镜动态姿态词，负面词在 neg 定义后追加）
    atok = _action_tokens(shot, "image")
    if atok and atok[:24].lower() not in prompt.lower():
        prompt = prompt + ", " + atok
    # 运行时兜底：特效词库（#81 特效镜编排词）
    xtok = _vfx_tokens(shot, "image")
    if xtok and xtok[:24].lower() not in prompt.lower():
        prompt = prompt + ", " + xtok
    # 运行时兜底：导演/表演 Skill 层（#199 微表情等静态可表达项）。
    # 与前移结论一致——**插前段第 3 位**，不放句尾（句尾对编码器服从度最低）。
    stok = _skill_tokens(shot, "image")
    if stok and stok[:20].lower() not in prompt.lower():
        _parts = [p.strip() for p in prompt.split(",") if p.strip()]
        if len(_parts) >= 3:
            prompt = ", ".join(_parts[:3] + [stok] + _parts[3:])
        else:
            prompt = prompt + ", " + stok
    # 运行时兜底：角色外形锚词。**必须插进前段**，不能追加到末尾——
    # 镜头提示词吃 77 token，CLIP 超长直接截尾，末尾追加等于没写。
    # 【#291】手/指/腕特写：不插角色外形锚词。
    # P14 s32（"左手手指掐进掌心、指节泛白"，特写）连续三版都是苏芮的大头照——
    # 原因不只是参考图：`_look_tokens` 把 "female, long dark brown hair tied in a
    # messy low bun, 黑西装白衬衫" 插在提示词第 2 位，模型读到的画面主体就是"这个人"，
    # 后面那句 "pinches her palm" 权重不够。手部镜的外形锚只需要衣料/配色，
    # 交给参考图（立绘）承担，文字层把位置让给"手"本身。
    def _part_shot_now(sh) -> bool:
        _b = _action_blob(sh)
        if not _b or not _PORTRAIT_PART_RE.search(_b):
            return False
        if re.search(_FACE_ZH_RE.pattern, _b):
            return False
        if _FACE_CUE_RE.search(_b):
            return False
        return any(k in str(getattr(sh, "shot_size", "") or "") for k in ("特写", "近景", "close"))

    _part_now = False
    try:
        _part_now = _part_shot_now(shot)
    except Exception:
        _part_now = False
    ltok = "" if _part_now else _look_tokens(db, shot, subject_text=prompt)
    # 【#294b】纯物件特写（"object only, no person in frame"）一律不注入外形锚词。
    # `_look_tokens` 给单人镜会写 "the same chinese man as image_1 and image_2, same face
    # and same hair, ... oversized hoodie + jeans + boots"，而且插在**第 3 位**（画风、
    # 场景之后）—— 这句话一进提示词，模型就有了一个完整的人可画，后面写多少遍
    # "object only, no person in frame" 都拉不回来：s24 的芯片悬浮镜连着三版都是
    # 周城的大脸，芯片只有指甲盖大挂在画面角落。物件镜只需要道具和光。
    _objnow = False
    try:
        _objnow = _obj_only_shot(shot, prompt or "")
    except Exception:
        _objnow = False
    if _objnow:
        ltok = ""
    if ltok and ltok.split(",")[0].strip().lower() not in prompt.lower():
        parts = [p.strip() for p in prompt.split(",") if p.strip()]
        if len(parts) >= 2:
            prompt = ", ".join(parts[:2] + [ltok] + parts[2:])
        else:
            prompt = prompt + ", " + ltok
    # 运行时兜底：场景英文环境词（场景只有设计图、场景 IPA 槽空着时，
    # 靠提示词里的中文场景名 "ICU 病房" 底模读不懂 → 补英文环境短语）
    etok = _scene_env_tokens(db, shot)
    # 【#390c】物件特写**不注入场景空间词**：这句话是给"人在场景里"用的，
    # 落到"手机屏占满画面"的镜头上，模型会直接把整间厂房当成屏幕内容画进玻璃
    # （s24 二版仍能看见大缸与红灯在屏内）。物件镜只留光位尾句，光方向还要。
    if _objnow:
        etok = ""
    if etok and etok[:16].lower() not in prompt.lower():
        # 优先插回"场景槽"（空间词在原句里的位置），而不是句尾追加。
        _txt, _tail = _scene_env_split(db, shot)
        if _txt and _txt in prompt and _tail:
            prompt = prompt.replace(_txt, f"{_txt}, {_tail}", 1)
        else:
            prompt = prompt + ", " + etok
    # 中文道具名 → 英文主体词（道具改名后镜头卡里会残留中文名，SDXL 不认）
    prompt = _localize_props(db, shot, prompt)
    # 【#242】道具物理尺寸锚：按道具设定里的真实 cm 数，写成"占人物身高最多几分之几"。
    # 插在前段（第 3 位）—— 构图类约束排在句尾等于没写（CLIP 77 token 截尾）。
    _psc = _prop_scale_tokens(db, shot, prompt)
    if _psc and _psc[:32].lower() not in (prompt or "").lower():
        _pparts = [p.strip() for p in prompt.split(",") if p.strip()]
        if len(_pparts) >= 3:
            prompt = ", ".join(_pparts[:2] + [_psc] + _pparts[2:])
        else:
            prompt = prompt + ", " + _psc
    # 【#318】全景/远景补一句建筑尺度锚（门 2.1m / 层高 2.8~3.3m / 成人 1.7m）。
    # 场景板里已经写了，但首帧是另一条提示词；不补的话空镜里门画成半人高、
    # 仓库画成两层楼，跟人一站立刻穿帮。只在宽景注入，特写不占额度。
    try:
        _sz = (str(getattr(shot, "shot_size", "") or "")
               + str(getattr(shot, "framing_start", "") or ""))
        if any(k in _sz for k in ("全景", "远景", "wide", "establishing")):
            from .real_scale import scene_clause as _scene_scale
            # 【#325】空镜不给"成人 1.7m"锚：写了人模型就画人（S5 实测出一个
            # 穿军绿衬衫蓝牛仔的现代人站在汉代墓道里）
            _has_body = bool(getattr(shot, "characters", None)) or bool(
                json.loads(shot.characters_json or "[]")
                if isinstance(getattr(shot, "characters_json", None), str)
                else getattr(shot, "characters_json", None))
            _scl = _scene_scale(prompt, with_person=_has_body)
            if _scl and _scl[:24].lower() not in (prompt or "").lower():
                _sparts = [p.strip() for p in prompt.split(",") if p.strip()]
                if len(_sparts) >= 3:
                    prompt = ", ".join(_sparts[:2] + [_scl] + _sparts[2:])
                else:
                    prompt = prompt + ", " + _scl
    except Exception as e:
        print(f"[#318] 场景尺度句注入失败: {e}", flush=True)
    # 【2026-12-07】多人镜的空间关系写成词。SDXL 那边已经有站位深度图当结构 hint，
    # 但 Qwen 通道没有任何 ControlNet，「谁在左谁在右、谁离机位近」只能靠提示词承；
    # 而且双方同时有词也不会打架——depth 管几何，词管语义，方向一致时互相加强。
    try:
        from .blocking_layout import blocking_tokens, parse_blocking
        _bl_chars = json.loads(shot.characters_json or "[]") \
            if isinstance(shot.characters_json, str) else (shot.characters_json or [])
        _bl_chars = [str(c).strip() for c in _bl_chars if str(c).strip()]
        if len(_bl_chars) >= 2:
            _bl_al = _project_aliases(db, shot.project_id)
            _bl = parse_blocking(getattr(shot, "blocking", "") or "", _bl_chars,
                                 getattr(shot, "shot_size", "") or "",
                                 aliases=_bl_al)
            _btok = blocking_tokens(_bl, getattr(shot, "shot_size", "") or "",
                                    looks=_char_looks(db, shot.project_id, _bl_chars))
            _seg = ", ".join(x for x in (_btok, etok) if x)
            # **必须插进前段**，不能追加到末尾：CLIP 只有 77 token，长提示词末尾
            # 会被整段截掉 —— 实测 s3 的 "2 people in one frame, chen mo frame right..."
            # 明明拼进去了，落到 ComfyUI 的 node2 上却根本没生效（被截尾）。
            # 位置放在画风两段之后、外形锚词之前：先定"几个人、谁在哪"，再定长相。
            if _seg:
                _parts = [p.strip() for p in prompt.split(",") if p.strip()]
                # 只把**第一段画风**留在前面，人物信息紧接其后：SDXL 的 CLIP 只有 77 token，
                # 风格词占两段之后位置就不够了 —— 实测 "2 people in one frame" 排在第 20 段
                # 外面，等于没写，模型把两个深度块画成了两个企鹅状的色块。
                if _parts:
                    prompt = ", ".join([_parts[0], _seg] + _parts[1:])
                else:
                    prompt = _seg
            print(f"[blocking] s{shot.idx} 多人空间词 ok: {_btok}", flush=True)
    except Exception as e:
        print(f"[blocking] 空间词注入失败 s{shot.idx}: {e}", flush=True)

    # 【2026-12-10 #183】室内镜的降水/湿身词在这里摘掉：上面几段兜底注入完才是
    # 最终提示词，再晚就被 77 token 截尾规则压坏顺序，再早则漏掉兜底词里的天气词。
    prompt = _gate_indoor_weather(shot, prompt, where="首帧")
    # 【#230】纸面合成镜：让扩散模型画**空手**，纸只由合成贴上去。
    # 原来提示词让模型画"一张对折的报纸"，模型自己画的那张往往比 previz 纸大 20~30%
    # 且往上偏（把标题栏顶到胸线以上），合成纸只能盖住它中间一块，于是出现
    # "两层纸 + 旧标题从合成纸上方露出来"（P10 s4 的 00011/00013 都是这个毛病）。
    # 与其跟检出较劲，不如从源头让画面里根本没有纸：手摆成"捧着"的姿势，纸后贴。
    if params.get("prop_blank"):
        # 只加"空手"不够：提示词里原本就写着"她手里拿着一张报纸"，模型会照画。
        # 所以先把纸/报纸那几个词所在的短句整段摘掉，再补空手描述。
        _names = []
        try:
            _pj = json.loads(shot.props_json or "[]") \
                if isinstance(shot.props_json, str) else (shot.props_json or [])
            _names = [str(x.get("name") if isinstance(x, dict) else x) for x in _pj]
        except Exception:
            _names = []
        prompt = _strip_paper_words(prompt, _names)
        _blank = ("both hands raised to chest height at the left and right sides, palms turned inward, "
                  "thumb and index finger of each hand lightly pinched together as if pinching a thin edge, "
                  "remaining fingers gently curled in, elbows tucked in close to the body, "
                  "completely empty hands, holding nothing, no paper, no document, no printed sheet, "
                  "no thin strip, no ribbon, no long narrow band, no banner, no newspaper in frame")
        _parts = [p.strip() for p in prompt.split(",") if p.strip()]
        if _parts:
            prompt = ", ".join([_parts[0], _blank] + _parts[1:])
        else:
            prompt = _blank
    # 【#241】质检分类 → 定点修复的三个开关（不再是"一律换种子重掷"）
    # · identity_boost：身份不对 → 身份句顶到最前 + 参考图只留脸（见 _qwen_frame）
    # · neg_boost：多手/多人/悬浮物 → 负面加结构类硬排除
    # · framing_boost：景别偏了 → 构图句再插一次（模型对尾部服从度最低，重复前段仍有收益）
    if params.get("identity_boost"):
        # 【#325 P18 实测】空镜也会被 QC 判"角色一致性不符"（画面里本来就不该有人），
        # 修复请求就带着 identity_boost 回来：身份句 + 小满的脸一起进提示词，
        # 于是"墓道深处的空镜"被画成一个穿冲锋衣的现代男人（S5 00002/00004 两版都是）。
        # 无人镜不认这条修复：不许出现"照参考图复制这张脸"。
        try:
            _ib_cast = json.loads(shot.characters_json or "[]") \
                if isinstance(shot.characters_json, str) else (shot.characters_json or [])
            _ib_has = bool([str(c).strip() for c in _ib_cast if str(c).strip()])
        except Exception:
            _ib_has = True
        if not _ib_has:
            print(f"[#325] s{getattr(shot, 'idx', '?')} 空镜忽略 identity_boost（无人物参考）", flush=True)
        else:
            _ib = ("the person's face is copied from the reference image and must stay identical "
                   "to it, do not change the facial features, do not beautify, ")
            prompt = _ib + prompt
    # 【#247】道具没入画 / 缺人：这两类换种子基本掷不出来，必须在提示词里**点名**。
    # · prop_boost：把道具写成"拿在手里、完整在画面内、不被身体挡"
    # · people_boost：把人数和"一个都不能少"写成硬约束
    # 注意：负面 `neg` 要到下面 0.15 进度之后才定义，这里只能先攒着，稍后统一追加
    # （P11 s7/s8 实测：直接 `neg +=` 会 UnboundLocalError，整镜出图挂掉）。
    _ext_neg: list[str] = []
    # 【#248】年龄锚负面：>=45 岁的角色，正面写"别变年轻"不够，负面也要点名。
    # 多人合成里第二个人没有这一句时会被按默认先验画成二十几岁（老陈 s21/s22 实测）。
    try:
        _cn_age = json.loads(shot.characters_json or "[]") \
            if isinstance(shot.characters_json, str) else (shot.characters_json or [])
        _cn_age = [str(c).strip() for c in _cn_age if str(c).strip()]
    except Exception:
        _cn_age = []
    for _nm in _cn_age[:4]:
        try:
            _ch = db.scalars(select(Character).where(
                Character.project_id == shot.project_id, Character.name == _nm)).first()
            if _ch is None:
                continue
            _sl = json.loads(_ch.prompt_json or "{}")
            _bp = cbible.bible_of(_sl) if isinstance(_sl, dict) else {}
            _an = cbible.age_neg(_bp)
            if _an:
                _ext_neg.append(_an)
        except Exception:
            continue
    if params.get("prop_boost"):
        _pe = _prop_en_short(db, shot)
        if _pe:
            _en = " and ".join(x[1] for x in _pe[:2])
            _pb = (f"the {_en} is clearly visible and held in the character's hand at chest height, "
                   f"fully inside the frame, in front of the body, not cropped, not hidden, ")
            # 【#275】屏幕类道具（手机/平板/监视器）走 prop_boost 时，模型会把参考图里的
            # 场景内容画进屏幕，整块屏幕于是长成"一张照片/一张纸"（P12 s7/s9/s10/s13/s16
            # 五镜实测：镜头卡写"按压手机绿色拨号键"，画面变成举手拿一张货架照片）。
            # 正向点名"薄、窄、竖屏自发光"，负向压掉纸片/相框/平板，屏幕内容交给剧情词。
            _pn = " ".join(x[0] for x in _pe[:2])
            if any(k in _pn for k in ("手机", "电话", "平板", "屏幕", "监视器", "显示器")):
                _pb = ("a thin flat handheld smartphone with a glowing vertical screen, "
                       "narrow enough to hold in one hand, the screen emits its own light, "
                       "the screen surface is glass, no printed picture on it, " + _pb)
                _ext_neg.append("framed photograph, paper print, printed photo, poster, "
                                "picture frame, clipboard, tablet computer, book cover, "
                                "mirror, photo inside screen, collage")
            prompt = _pb + prompt
            _ext_neg.append("missing prop, empty hands, no prop in frame, prop out of frame, "
                            "prop behind the body")
    if params.get("people_boost"):
        try:
            _cn = json.loads(shot.characters_json or "[]") \
                if isinstance(shot.characters_json, str) else (shot.characters_json or [])
            _cn = [str(c).strip() for c in _cn if str(c).strip()]
        except Exception:
            _cn = []
        if len(_cn) >= 2:
            _pb2 = (f"exactly {len(_cn)} people in frame standing close together, all of them "
                    f"visible, none cropped, none hidden behind another person, none missing, ")
            prompt = _pb2 + prompt
            # 只加"别缺人"不够：实测 s7 从 0 人变 11 人（把车厢路人全画进来了）。
            # 缺人镜的修法是"限定这几位、别招背景群众"，不是"多画人"。
            _ext_neg.append("missing person, only one person, empty frame, cropped person, "
                            "person out of frame, crowd, background crowd, many background "
                            "passengers, extra people")
    if params.get("neg_boost"):
        _ext_neg.append("extra person, extra hands, extra pair of hands, third arm, duplicated "
                        "limbs, duplicated face, floating object, object floating in mid-air, "
                        "disconnected body parts, merged bodies")
    if params.get("framing_boost"):
        _fs = str(getattr(shot, "framing_start", "") or getattr(shot, "shot_size", "") or "")
        if any(k in _fs for k in ("特写", "近景", "close")):
            prompt = _insert_comp(prompt, "tight framing, the subject fills the frame, "
                                          "no wide background, no full body")
        else:
            prompt = _insert_comp(prompt, "full spatial layout readable, the subject stands "
                                          "small within the space, no face fills the frame")
    # 【#307 实测】特写镜的"巨头 + 小人"：P14 S9 出过一颗占半幅的头，下面接一个站在
    # 地上的小身体（头身比彻底崩）。正向摘掉裙/鞋（_head_shot_clothes）之后，
    # 负向再挡一遍"头身分离 / 头大于身"，两头一起收。
    _fs_h = str(getattr(shot, "framing_start", "") or getattr(shot, "shot_size", "") or "")
    # 【#325 P18 实测】空镜（characters=[]）也被套上了人像特写句：
    # S9「青铜灯亮起照亮鬼影」的提示词里同时有 "head and shoulders framing only,
    # the face occupies most of the frame" 和 "object only, no person in frame"
    # 两句互斥的话，结果是灯画成了现代提灯、鬼影根本没出现。无人镜改器物特写句。
    try:
        _cast_h = json.loads(shot.characters_json or "[]") \
            if isinstance(shot.characters_json, str) else (shot.characters_json or [])
        _has_ppl = bool([str(c).strip() for c in _cast_h if str(c).strip()])
    except Exception:
        _has_ppl = True
    if not _has_ppl:
        # 【#325 P18】空镜里"全身从头到脚留在画内"同样是下单"画一个人"，
        # 全景空镜改成"整个空间从地到顶都可见"；顺手摘掉"角色外观一致"这句。
        # 【#347】全景锚改写成量化占位后（script_service._SIZE_ANCHOR），这里不能再用
        # 写死的旧句做 key —— 失配就会把"身体占画高四分之三"留在空镜提示词里，
        # 反而更强地暗示"画一个人"。改成跟着常量走，旧句保留做兼容（老提示词还在库里）。
        try:
            from .script_service import _SIZE_ANCHOR as _SA
            _full_new = _SA.get("全景", "")
        except Exception:
            _full_new = ""
        for _k in (_full_new, "full body from head to feet with headroom above"):
            if _k:
                prompt = prompt.replace(
                    _k,
                    "the whole empty space visible from floor to ceiling, walls and floor "
                    "readable, nothing cropped")
        prompt = prompt.replace(", consistent lighting and character appearance", "")
    if any(k in _fs_h for k in ("特写", "近景", "close-up", "close up", "closeup")) and not _has_ppl:
        prompt = _insert_comp(
            prompt,
            "tight detail framing on the object itself, the object fills most of the frame, "
            "surface texture and edges clearly readable, no face, no standing figure")
        _ext_neg.append("person, people, human figure, face, standing figure, "
                        "someone standing in the background, wide shot")
    elif any(k in _fs_h for k in ("特写", "近景", "close-up", "close up", "closeup")):
        _ext_neg.append("detached head, floating head, head separated from torso, "
                        "oversized head, tiny body, head larger than body, "
                        "two bodies, mismatched head and body scale")
        # 【#307 实测续】只挡"巨头小人"还不够：P14 S9 改完后变成一张站着的全身中景，
        # 与镜头卡要的"瞳孔收缩特写"完全不是一个景别。正向把裁切位写死（胸线以上），
        # 负向挡"站姿/腿/脚/全身"，两头夹住景别。
        prompt = _insert_comp(
            prompt,
            "head and shoulders framing only, the face occupies most of the frame, "
            "cropped at the chest, no legs, no feet, no standing full figure")
        _ext_neg.append("full body, full-length figure, legs, feet, standing figure, "
                        "wide shot, distant figure, tiny face, environment dominant")
    # 【2026-12-08】这里不再写底模名。上面 `pick_model` 选的是 SDXL 池里的模型，
    # 但真正走哪条通道要到下面 `_qwen_frame_ok` 才定；原来把 {model_key} 写进进度，
    # 于是 Qwen 任务在任务列表里显示"生成首帧（img_animaginexl）"，
    # 用户看到只会以为又用错底模了（项目 7 任务 590 实测）。
    # 具体模型由两条通道各自在 0.18 进度里报自己的名字。
    update_progress(db, task, 0.15, f"生成{ '尾帧' if frame_type=='end' else '首帧' }")
    comfy = ComfyUIAdapter()
    w, h = _frame_res(project)   # 【#288】首帧落 1MP，不再压回 480x832
    save_root = ASSETS_ROOT / str(shot.project_id) / "shots"
    _no_hands = (str(getattr(shot, "contact_kind", "") or "") == "prop_out"
                 or not str(getattr(shot, "characters_json", "") or "").strip("[]"))
    neg = _shot_neg("shot_first_frame", preset,
                    negative_for(preset, no_hands=_no_hands, beauty=_beauty_of(project)),
                    genre=genre)
    # 【#353】赤脚只能靠负向压：正向 `_footwear_fix` 写的 "the feet are covered by shoes
    # that match the outfit, no bare feet" 实测被模型当软建议——P21 s14 的 9/17/18 三版
    # 全是光脚（同一句正向提示词在，图里还是赤脚）。Qwen/SDXL 对负向词的服从度高得多，
    # 所以这里补一条结构化负向：全景/远景 + 有角色 + 剧情没写赤脚 → 挡 barefoot。
    _bare_neg = _barefoot_neg(shot)
    if _bare_neg:
        neg = (neg + _bare_neg) if neg else _bare_neg.lstrip(", ")
    if _ext_neg and not _no_hands:
        neg = (neg + ", " + ", ".join(_ext_neg)) if neg else ", ".join(_ext_neg)
    # 【2026-12-29 站位法】多人镜：正向已经按站位库给了纵深/朝向/间距，
    # 负向再挡一次"平排合影 / 集体看镜头"——这是这套图里被点名最多的废片形态。
    _nch = _people_count(shot)
    if _nch >= 2 and not _no_hands:
        from .staging import neg_for as _stg_neg
        _stg_txt = " ".join(str(getattr(shot, k, "") or "")
                            for k in ("action", "image_prompt", "blocking"))
        neg = (neg + ", " + _stg_neg(_nch, _stg_txt)) if neg else _stg_neg(_nch, _stg_txt)
    aneg = _action_tokens(shot, "negative")
    if aneg:
        neg += f", {aneg}"
    # 【#P44 s2 现场】镜头卡写「头部向下倾斜，目光朝地面」，出图是「男孩回头看向镜头」——
    # 近景/中景只要画里有一张正脸，底模默认把视线交给镜头（证件照惯性），
    # 卡里的视线指令被当成氛围词吞掉。低头/垂眼类镜在负向点名"看镜头"那一族。
    if _gaze_down(shot, prompt):
        # 负向挡不住全部：底模对"眼睛的位置"更吃正向描述。正向把眼睑/下巴写死，
        # 负向挡"看镜头"，两头夹住视线（P44 s2 第二版仍侧脸看观众）。
        prompt = _insert_comp(
            prompt,
            "eyes cast down toward the floor, eyelids lowered, chin slightly tucked, "
            "gaze directed away from the camera")
        neg += (", looking at the camera, eye contact with the camera, facing the camera, "
                "head raised, chin up, looking up, posing for the camera, "
                "portrait pose, staring at viewer")
    # 【#355 P22 s7 现场】特写镜（人+道具占满画面）时，背景只剩边缘一条，
    # 模型会把"夜 + 霓虹"当成"港式夜市街"，室内唱片行被画成旺角马路
    # （货架变路边摊、窗外变街景）。场景名是硬事实，室内镜补一条负向把街景挡住。
    if _indoor_shot(shot) is True:
        _scene_txt = " ".join(str(x or "") for x in
                              (prompt, getattr(shot, "scene_name", ""),
                               getattr(shot, "int_ext", ""))).lower()
        if not any(k in _scene_txt for k in ("街", "street", "马路", "巷", "alley", "市集", "market")):
            neg += (", outdoor street, roadside market stalls, night market, traffic, "
                    "passing cars, pedestrians on the pavement, shopfronts across the road, "
                    "open sky")
    # 【#325 P18 实测】前现代场景（墓道/古代/汉）里模型会自己装现代照明：
    # S5 空墓道首帧画出一排**带电线的小射灯**，S9 的青铜灯被画成现代提灯。
    # 提示词里没有任何现代词，这是底模的"黑暗场景默认用灯"先验，只能靠负面压。
    try:
        from .script_service import _PREMODERN_CUES as _PM_CUES
        _pm_blob = " ".join(str(x or "") for x in (
            prompt, getattr(shot, "scene_name", ""), getattr(shot, "int_ext", ""),
            getattr(shot, "tod", "")))
        if _PM_CUES.search(_pm_blob):
            neg += (", electric lamp, ceiling light, light bulb, wall-mounted spotlight, "
                    "light fixture with cable, power cable, fluorescent tube, LED strip, "
                    "modern lantern, gas lamp, plastic, concrete wall, asphalt")
            _pm_pos = ("the only light sources are open torch flame and a small oil lamp, "
                       "no electric light anywhere")
            if _pm_pos[:24].lower() not in (prompt or "").lower():
                prompt = prompt + ", " + _pm_pos
    except Exception as _e:
        print(f"[#325] 年代负面注入失败：{_e}", flush=True)
    # 【#363 P24】反向也成立：**现代场景**里模型会自己装年代道具——P24 现代画室的首帧
    # 反复长出煤油灯、雕花木檐、蕾丝桌布、复古书架，整片变民国戏。上面那段只管"前现代
    # 禁电灯"，这里补"现代禁油灯/古家具"，正向再钉一句现代照明。
    try:
        _epos, _eneg = _scene_era_mod(db, shot)
        if _epos and _epos.lower() not in (prompt or "").lower():
            prompt = (prompt or "").rstrip(" ,.") + ", " + _epos
        if _eneg:
            neg += ", " + _eneg
    except Exception as _e:
        print(f"[#363] 时代负面注入失败：{_e}", flush=True)
    # 【#242】道具尺度/结构防线（用户点名的三类画面病：物品像海报、多一双手、杯子悬空）
    # 正向已经写死了物理尺寸，负向再挡一遍"尺度失控 + 结构断裂"：
    # 悬浮物、没人拿的物体、多出来的手臂/手、物体与手分离。
    if _psc and not _no_hands:
        neg += (", oversized prop, prop as large as a poster, prop bigger than the torso, "
                "prop floating in the air, object floating unsupported, prop detached from "
                "the hand, object not held by any hand, extra hands, extra pair of hands, "
                "third arm, disembodied hand, duplicated arms, object merged into the body")
    # 【#230】纸面合成镜：画面里不许有纸，纸由合成贴（见上面 prop_blank 段）
    if params.get("prop_blank"):
        neg += (", newspaper, paper sheet, sheet of paper, document, printed report, "
                "flyer, poster, clipboard, book, booklet, paper in hands, "
                "thin paper strip, paper ribbon, narrow band, banner, string between hands")
    # #84：镜头本身没有人物（空镜/环境镜）→ 人形词必须走负向硬排除。
    # 判断依据是 characters_json 为空，不是"参考图缺失"（参考图缺失仍是有人的镜头，
    # 加人形负面会把人物抹掉）。正向提示词里的 "no people" 对 SDXL 基本无效。
    _shot_chars = json.loads(shot.characters_json or "[]") \
        if isinstance(shot.characters_json, str) else (shot.characters_json or [])
    if not [x for x in _shot_chars if str(x).strip()]:
        neg += (", people, person, human, human figure, man, woman, child, girl, boy, "
                "character, characters, face, portrait, portrait photography, "
                "silhouette, back view, hands, arms, legs, body")
    # #183 室内镜：正面摘干净了还得在负面挡一道（模型很爱补"湿润氛围"）
    if _indoor_shot(shot) is True:
        try:
            from .weather_gate import indoor_weather_negative
            neg += ", " + indoor_weather_negative()
        except Exception:
            pass
    # 2026-12-06 注：这里曾加过「close-up 且无 face 词 → 负面压 face」的规则，
    # 实测对 s1（"the hand grips the pen"）无效，且会误伤正常的人物特写镜
    # （prompt 写 "close-up, chen mo stares" 不含 face 词就会被压成空镜），已撤除。
    # seed：默认随机（保持既有行为）。要复现/微调同一构图时传 seed，或传
    # fixed_seed=true 让每镜用一个由 shot.id 派生的定值——同一镜重跑构图一致，
    # 程序贴字与光照调整才有意义（2026-12-09：s2 三版各掷一次骰子，纸的大小全不同）。
    _sp = params.get("seed")
    try:
        seed = int(_sp) if _sp not in (None, "", 0, -1) else 0
    except Exception:
        seed = 0
    if not seed:
        if params.get("fixed_seed"):
            seed = 10007 * int(shot.id) + int(shot.idx or 0)
        else:
            seed = random.randint(0, 2**31 - 1)
    prefix = f"drama_studio/p{shot.project_id}_s{shot.idx}_{frame_type}"

    # ── 首帧引擎：只剩 Qwen 一条（2026-12-09 定稿）──────────────────────────
    # 曾经是"中近景→Qwen / 全景多人空镜→SDXL"的折中分流，后来 auto 一律 Qwen，
    # 现在把 SDXL 分支整个删掉。依据（CHANGELOG #178 的 A/B）：同一镜同 seed，
    # SDXL 版腿劈叉、碎玻璃当图层贴在脸前、躯干比例错位 —— 不是画风差异，是结构崩坏；
    # 而它唯一的独占优势（ControlNet 精确站位）在这种崩坏面前没有意义。
    # 全景/多人的空间关系改由"场景资产图当 init + denoise 0.85 + 站位词 + 先出单人再合成"
    # 承担（见 `_qwen_frame` 的 scene-init 分支与 `_qwen_multi_compose`）。
    _req = str(params.get("frame_engine") or "auto").lower()
    # 【#291】局部特写取景守卫：手/腕/指类镜，提示词只写"她掐掌心"时 Qwen 会画一张
    # 大头照（P14 s32：动作是"左手手指掐进掌心、指节泛白"，出图是苏芮正脸特写，
    # 手根本不在画内）。Qwen 的负向节点是 ConditioningZeroOut，写 "no face" 无效，
    # 只能用正向把取景说死：手占满画面、脸出画、在腕部切掉。
    try:
        _pb = _action_blob(shot)
        _face_strong = bool(re.search(_FACE_ZH_RE.pattern, _pb or ""))
        # 【#353b】这条守卫只管"局部特写"镜，必须按景别收口：P21 s14 是全景
        # （人靠墙滑坐在地、双手抓住大腿），动作里有"双手"→ 命中 _PORTRAIT_PART_RE、
        # 又没有脸词 → 守卫把 "extreme close-up on the hand only, ... face out of frame,
        # cropped at the wrist" 塞进一个全景镜头，还顺手把 "symmetric shoulders" 这类
        # 人体锚点删了。00021/00022 两版的"中景构图 + 人占 53%"就是这条从句拱出来的：
        # 正向里同时存在"全景、人只占四分之一"和"手占满画面、脸出画"，模型各听一半。
        # 全景/远景里"手在做什么"交给动作句和景别锚，不需要手部取景守卫。
        _part_size_ok = _part_guard_size_ok(shot)
        if _part_size_ok and _pb and _PORTRAIT_PART_RE.search(_pb) and not _face_strong \
                and not _FACE_CUE_RE.search(_pb):
            _clause = ("extreme close-up on the hand only, the hand and fingers fill most of "
                       "the frame in the foreground, palm and knuckles clearly visible, "
                       "face out of frame, cropped at the wrist")
            if "face out of frame" not in prompt.lower():
                prompt = prompt.rstrip(" ,.") + ", " + _clause
                print(f"[#291] s{shot.idx} 手部特写取景守卫已注入", flush=True)
            # 【#292】把"往头上拽"的词清掉：风格锁 "expressive detailed eyes"、天气槽
            # "wet hair and soaked shoulders"、人体守卫 "head and neck / symmetric shoulders"
            # 任何一条留着，Qwen 都会把画幅收到脸上（s32 实测：只改动作句+换锚仍是大头照）。
            for _pat in (r"expressive detailed eyes?,?\s*",
                         r"(heavy rain[^,]*,?\s*)?wet hair and soaked shoulders,?\s*",
                         r"anatomically consistent head and neck,?\s*",
                         r"symmetric shoulders,?\s*",
                         r"the head sits naturally on the shoulders,?\s*",
                         r"environment visible behind the head,?\s*",
                         r"not a plain studio backdrop,?\s*"):
                prompt = re.sub(_pat, "", prompt, flags=re.I)
            prompt = re.sub(r",\s*,", ", ", prompt).strip(" ,")
            print(f"[#292] s{shot.idx} 部位特写：已清掉眼部/头发/头颈类词", flush=True)
    except Exception:
        pass
    if _req == "sdxl":
        # 不抛错：外部还可能有带 frame_engine=sdxl 的调用（A/B 脚本、旧前端、旧任务重放），
        # 抛错会让整镜 failed。降级并在进度里写明，比静默吞掉好排查。
        update_progress(db, task, 0.14,
                        "frame_engine=sdxl 已停用（A/B 实测结构崩坏）→ 改走 Qwen-Image")
        # 进度条这条活不过半秒（紧接着就被 Qwen 的 0.18/0.22 覆盖），所以同时落一行日志：
        # 谁在请求 sdxl 通道，事后只在 _server.out.log 里查得到。
        print(f"[frame] s{shot.idx} 请求 frame_engine=sdxl → 已停用，降级 Qwen-Image",
              flush=True)
    # 【#361】首帧第二级：本镜已有合成图 → 以它为 init 做 img2img，构图/站位/道具
    # 位置被 denoise 0.32 锁住，模型只负责补细节、修手、统一画风。
    # 只对 ≤1 个角色的镜头启用：双人镜继续走 `_qwen_multi_compose`（先出单人再合成），
    # 那条路在多人镜上实测更稳，不能被一张合成图顶掉。
    _plate = (getattr(shot, "composite_path", "") or "").strip()
    if (frame_type == "first" and _plate and Path(_plate).is_file()
            and params.get("plate_refine", True) and len(_plate_names(shot)) <= 1):
        try:
            update_progress(db, task, 0.2,
                            f"首帧：以合成图为底图精修（{Path(_plate).name}）")
            return await _qwen_plate_refine(db, task, shot, project, prompt=prompt, neg=neg,
                                            save_root=save_root, prefix=prefix, w=w, h=h,
                                            seed=seed, comfy=comfy, plate=_plate)
        except Exception as _e:
            # 合成图精修失败不能拖垮整镜：退回纯文生图并留日志（合成图仍留在库里可重跑）
            print(f"[#361] s{shot.idx} 合成图精修失败，回退纯文生图：{_e}", flush=True)
    return await _qwen_frame(db, task, shot, project, prompt=prompt, neg=neg,
                             frame_type=frame_type, save_root=save_root,
                             prefix=prefix, w=w, h=h, seed=seed, comfy=comfy,
                             # 【#232】纸面合成镜的标志必须显式传下去：靠 shot 上的瞬态属性
                             # 不保险（00029 又冒出一条印着"陈默车祸现场 2014"的纸带，
                             # 说明参考图还是被喂了）。
                             prop_blank=bool(params.get("prop_blank")),
                             # 【#241】身份修复：参考图只留脸、且脸排第一
                             identity_boost=bool(params.get("identity_boost")))


def grade_to_scene_anchor(db, shot: Shot, img_path: str, alpha: float = 0.7) -> bool:
    """把首帧的颜色/明暗对齐到本场景的锚图（LAB 均值方差迁移）。

    【2026-12-08 现场（项目 7 全片）】用户说"分镜 1 和分镜 2 接不起来、画面风格
    完全不一致"。逐镜看提示词都没错，但整片首帧亮度在 19~76 之间乱跳（s9 雨夜 19、
    s16 特写 76、s3 突然 67）——同一个雨夜车厢，有的镜头像白天开灯，有的黑成一片。
    根因是 Qwen 对 light 槽的服从度只有"半句"，同一句 "dim yellow flickering"
    在不同景别下画出的曝光完全不同。

    generation 层调 prompt 是概率修复，这里做确定性的收尾：把每帧的 LAB 统计
    （均值/方差）向场景锚图靠 alpha 比例。L 通道限幅 ±22，避免把雨夜高光压成
    灰片、也避免把暗调特写提成日戏。

    原图另存为 `*_raw.png` 便于回退。
    """
    try:
        import numpy as np
        import cv2
    except Exception:
        return False
    from pathlib import Path as _P
    p = _P(img_path)
    if not p.exists():
        return False
    anchor = ""
    try:
        from ..models import Scene
        from sqlalchemy import select as _sel
        sc = db.scalars(_sel(Scene).where(
            Scene.project_id == shot.project_id,
            Scene.name == (shot.scene_name or ""))).first()
        if sc is not None:
            anchor = sc.anchor_path or ""
    except Exception:
        anchor = ""
    if not anchor or not _P(anchor).exists():
        return False
    src = cv2.imread(str(p))
    tgt = cv2.imread(anchor)
    if src is None or tgt is None:
        return False
    lab = cv2.cvtColor(src, cv2.COLOR_BGR2LAB).astype(np.float32)
    tlab = cv2.cvtColor(tgt, cv2.COLOR_BGR2LAB).astype(np.float32)
    for i in range(3):
        m_s, s_s = lab[..., i].mean(), lab[..., i].std() + 1e-6
        m_t, s_t = tlab[..., i].mean(), tlab[..., i].std() + 1e-6
        ch = (lab[..., i] - m_s) * (s_t / s_s) + m_t
        if i == 0:
            ch = np.clip(ch, lab[..., i] - 22, lab[..., i] + 22)
        lab[..., i] = ch * alpha + lab[..., i] * (1 - alpha)
    out = cv2.cvtColor(np.clip(lab, 0, 255).astype(np.uint8), cv2.COLOR_LAB2BGR)
    raw = p.with_name(p.stem + "_raw" + p.suffix)
    if not raw.exists():
        cv2.imwrite(str(raw), src)
    cv2.imwrite(str(p), out)
    return True


def _still_prop_spec(shot: Shot) -> dict | None:
    """本镜是不是"道具定格镜"（#185）：`motion_json` 里带 `still_prop` 就是。

    【为什么要这种镜】中景手持纸只有 ~160px 宽，程序贴上去的中文只剩 6~8px，
    模型自己"画字"又必然是伪字。镜头一旦推近纸面，字就彻底糊成乱码——
    项目 8 镜 1 的视频尾段就是这样（模型自己把镜头推到纸上）。
    解法不是让模型画得更清楚，而是**这类文字看一眼就要能读**的镜，单独拆一镜：
    首帧直接是道具静态图（程序画的真中文），视频用 ffmpeg 定格/极轻推镜，
    整条链路一次模型都不碰，字永远清晰、永远不伪。

    标记形如：
        {"still_prop": "纸质名单", "fill": 0.94, "zoom": 0.03, "hold": True}
    """
    try:
        d = json.loads(getattr(shot, "motion_json", "") or "{}")
    except Exception:
        return None
    if not isinstance(d, dict) or not str(d.get("still_prop") or "").strip():
        return None
    return d


# 【#339】局部特写镜（只有一只手 / 一截手腕 / 剑柄，脸与头明确在画外）不做 i2v。
# 现场：P20 s13 首帧是"拳头握断剑剑柄"的极特写，i2v 后第 2 秒变成"白衣人背影
# 张开双臂站在发光洞穴里"——4 步 turbo 拿到一张没有脸的特写，会本能地把"整个人"
# 补全进来，连衣服发型都重画。这类镜叙事上要的就是"局部细节 + 呼吸感"，
# 用静图极轻推镜（zoom 3%）比任何 i2v 都准，而且零显存。
# 判据只认提示词里的**显式取景句**，不靠猜：
#   "extreme close-up on a clenched right hand" / "cropped at the wrist" /
#   "face and head out of frame" / "one hand only, the back of the hand faces the camera"
_LOCAL_CLOSEUP_RE = re.compile(
    r"extreme close-up (?:on|of) (?:a |the )?(?:single )?(?:clenched |clutching |closed )?"
    r"(?:right |left )?(?:hand|fist|fingers|knuckles)"
    r"|cropped at the wrist|face and head out of frame|head out of frame",
    re.IGNORECASE,
)


def _local_closeup_spec(shot: Shot) -> dict | None:
    """局部特写镜 → 返回静图推镜参数（复用定格镜那条 ffmpeg 路径）。

    两条入口：提示词里有显式取景句（自动），或 `motion_json` 里写了
    `{"local_closeup": true, "zoom": 0.03}`（人工标记——提示词有时写的是
    "medium full shot" 而首帧实际只拍了一只手，P20 s1 就是这样）。
    """
    try:
        d = json.loads(getattr(shot, "motion_json", "") or "{}")
    except Exception:
        d = {}
    if isinstance(d, dict) and d.get("local_closeup"):
        return {"zoom": float(d.get("zoom") or 0.03)}
    blob = " ".join([str(getattr(shot, "image_prompt", "") or ""),
                     str(getattr(shot, "end_frame_prompt", "") or "")])
    if not _LOCAL_CLOSEUP_RE.search(blob):
        return None
    return {"zoom": 0.03}


def split_prop_shot(db, shot: Shot, prop_name: str, main_ratio: float = 0.6) -> dict:
    """把手部动作镜拆成「人物中景 + 道具定格特写」两镜（#304）。

    【为什么不再靠提示词】P14 S5「把滑落的工牌掖回口袋」、S22「抽出金属芯片」，
    只要画面要讲清手上的小物件，Qwen Image 就交一张"手凑到镜头前"的 POV，人手必然
    巨大。七轮机制都压不住：构图槽去手部、动作主语降级、contact 段整段删空、负向堆到
    6 个 hand 词组、景别从中近退回中全景——退回中全景后变成"人物正常 + 前景一只手举着
    工牌"，更难看。真因是任务本身：**让模型同时画"人"和"手上的小物件"，它只会二选一**。

    所以这类镜头按电影语法拆两镜：
      ① 人物镜：双手垂在身侧或插兜、道具**不入画**——模型只管脸和身体；
      ② 道具镜：直接拿道具纯净主视图当画面（#185 still_prop），首帧+ffmpeg 轻推，
         一次模型都不碰，中文也不会被重画成伪字。
    总时长守在原镜时长上：①取 main_ratio，②拿剩下的（各自至少 1s）。

    返回 {"main_id","prop_id","main_duration","prop_duration","prop"}。
    """
    from datetime import datetime
    total = int(shot.duration or 4)
    main_d = max(1, min(total - 1, int(round(total * main_ratio))))
    prop_d = max(1, total - main_d)
    names = ""
    try:
        names = "、".join(json.loads(shot.characters_json or "[]"))
    except Exception:
        names = ""

    # ① 后面的镜号整体后移一位（倒序改，避免 (episode_id, idx) 撞车）
    later = db.scalars(
        select(Shot).where(Shot.episode_id == shot.episode_id, Shot.idx > shot.idx)
        .order_by(Shot.idx.desc())).all()
    for s in later:
        s.idx = int(s.idx) + 1
    db.flush()

    # ② 原镜改写成人物质感镜：道具出画、手回身侧
    old_action = shot.subject_action or ""
    shot.duration = main_d
    shot.shot_size = "中全景"
    shot.framing_start = "中全景"
    shot.framing_end = "中全景"
    shot.composition = "中全景构图，人物从膝盖以上入画，双手自然垂在身侧，画面里没有道具"
    shot.subject_action = (f"{names}站在雨里，低头看向地面上的{prop_name}，"
                           f"双手自然垂在身侧" if names else
                           f"人物站在雨里，低头看向地面上的{prop_name}，双手自然垂在身侧")
    shot.contact_kind = "prop_out"   # 拆分标记：道具在这镜不入画（组装期靠它清空道具槽）
    shot.contact = ""
    shot.props_json = "[]"
    shot.motion_json = ""
    # 承接锚（state/prev_summary）里常写着"手上/手部特写"这类描述，不清掉会原样
    # 进提示词，和"双手垂在身侧"直接打架（2026-12-17 实测：S5 重装后动作句是
    # "still Close-up of Zhou Cheng's lowered hand at center"）。
    shot.state = ""
    shot.prev_summary = ""
    # 【#329】拆分后的新镜也要断掉旧的入口/出口，否则卡片还挂着上一镜的承接句
    shot.entry_state = ""
    shot.exit_state = ""
    shot.entry_state_cn = ""
    shot.exit_state_cn = ""
    shot.blocking = ""
    shot.first_frame_path = ""
    shot.video_path = ""
    shot.qc_status = ""
    shot.qc_note = ""
    shot.qc_json = ""
    shot.status = "prompted"

    # ③ 新镜：道具定格特写
    s2 = Shot(
        project_id=shot.project_id, episode_id=shot.episode_id, idx=int(shot.idx) + 1,
        scene_no=shot.scene_no, scene_name=shot.scene_name, int_ext=shot.int_ext, tod=shot.tod,
        duration=prop_d, shot_size="特写", camera_move="固定", camera_speed="", camera_dir="",
        framing_start="特写", framing_end="特写", camera_angle="平视",
        focal_length=shot.focal_length, transition_in="cut", beat=shot.beat, task="", state="",
        posture_json="[]", char_looks_json="[]", solo_prompts_json="[]",
        blocking="", character_path="",
        subject_action=f"道具「{prop_name}」正面特写，居中，占满画面",
        light=shot.light, composition="道具正面特写，居中，占画幅九成",
        characters_json="[]", props_json=json.dumps([prop_name], ensure_ascii=False),
        dialogue="", sfx=shot.sfx, atmosphere=shot.atmosphere,
        mood_tags_json=shot.mood_tags_json, light_grade=shot.light_grade,
        motion_json=json.dumps({"still_prop": prop_name, "fill": 0.92, "zoom": 0.03,
                                "hold": True}, ensure_ascii=False),
        needs_end_frame=0, status="prompted", created_at=datetime.now(),
    )
    db.add(s2)
    db.flush()
    return {"main_id": shot.id, "prop_id": s2.id, "main_duration": main_d,
            "prop_duration": prop_d, "prop": prop_name, "old_action": old_action}


def _prop_plate_image(db, shot: Shot, prop_name: str) -> str | None:
    """取道具的**纯净主视单图**（带真实中文内容的那张），供定格镜直接当画面。

    只认 `plain_view` 的 prop_main：整张设计板是拼版，塞进画幅会带上格线与中文
    信息栏，而且板上的样张是多张纸，不是"一张纸的特写"。
    """
    from ..db import Prop, AssetImage
    try:
        p = db.scalars(select(Prop).where(Prop.project_id == shot.project_id,
                                          Prop.name == prop_name)).first()
    except Exception:
        p = None
    if p is None:
        return None
    rows = db.scalars(select(AssetImage).where(
        AssetImage.project_id == shot.project_id,
        AssetImage.kind == "prop").order_by(AssetImage.id.desc())).all()
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        if int(meta.get("entity_id") or 0) != int(p.id):
            continue
        if not meta.get("plain_view"):
            continue
        if _in_project(shot.project_id, r.file_path):
            return str(r.file_path)
    return None


def _paper_bbox(im) -> tuple[int, int, int, int]:
    """找出"纸"在道具图里的包围盒，用来**裁掉纸外的底色/黄边**。

    道具主图是"一张纸摆在中性底上"，纸占 84%~88%；不裁掉这圈底色，
    纸在 9:16 画幅里只能占到 80% 宽，字白白小一圈。
    判据用饱和度：纸接近中性白（S 很低），拍摄底色通常带一点暖黄（S 偏高）。
    逐行/逐列投影取占比 > 45% 的第一段，取不到就返回整图。
    """
    W, H = im.size
    small = im.resize((min(240, W), min(240, int(240 * H / W)) or 1))
    w, h = small.size
    px = small.load()
    rows, cols = [], []
    for y in range(h):
        c = 0
        for x in range(w):
            r, g, b = px[x, y]
            mx, mn = max(r, g, b), min(r, g, b)
            s = (mx - mn) / mx if mx else 0
            if s < 0.075 and mx > 150:
                c += 1
        rows.append(c / w)
    for x in range(w):
        c = 0
        for y in range(h):
            r, g, b = px[x, y]
            mx, mn = max(r, g, b), min(r, g, b)
            s = (mx - mn) / mx if mx else 0
            if s < 0.075 and mx > 150:
                c += 1
        cols.append(c / h)
    def _span(v):
        idx = [i for i, f in enumerate(v) if f > 0.45]
        return (idx[0], idx[-1]) if idx else None
    ry, rx = _span(rows), _span(cols)
    if not ry or not rx:
        return (0, 0, W, H)
    y0, y1 = int(ry[0] * H / h), int((ry[1] + 1) * H / h)
    x0, x1 = int(rx[0] * W / w), int((rx[1] + 1) * W / w)
    if (x1 - x0) < W * 0.3 or (y1 - y0) < H * 0.3:
        return (0, 0, W, H)
    return (max(0, x0), max(0, y0), min(W, x1), min(H, y1))


def _plate_bbox(im) -> tuple[int, int, int, int]:
    """道具是**卡片/芯片这类中性色物件**时，用"和四角底色不一样"来裁。

    【2026-12-17 现场】`_paper_bbox` 靠饱和度找纸（白纸 vs 暖黄底），可工牌是
    "浅灰底上的白卡"：两者饱和度都近乎 0、亮度都 >150，于是整张图被当成纸，
    定格镜出来是一张带灰边的产品图——上下两条灰带，像没渲染完。
    这里改成背景差分：四角取底色，逐像素和底色差 >18 的算主体，
    再用行/列投影找包围盒。
    """
    from PIL import Image
    W, H = im.size
    small = im.resize((min(200, W), min(200, int(200 * H / W)) or 1))
    w, h = small.size
    px = small.load()
    cx = [px[2, 2], px[w - 3, 2], px[2, h - 3], px[w - 3, h - 3]]
    bg = tuple(sum(c[i] for c in cx) // 4 for i in range(3))

    rows, cols = [0] * h, [0] * w
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            if abs(r - bg[0]) + abs(g - bg[1]) + abs(b - bg[2]) > 54:
                rows[y] += 1
                cols[x] += 1
    def _span(v, n):
        idx = [i for i, c in enumerate(v) if c > 0.02 * n]
        return (idx[0], idx[-1]) if idx else None
    ry, rx = _span(rows, w), _span(cols, h)
    if not ry or not rx:
        return (0, 0, W, H)
    x0, x1 = int(rx[0] * W / w), int((rx[1] + 1) * W / w)
    y0, y1 = int(ry[0] * H / h), int((ry[1] + 1) * H / h)
    # 留一点边，别把卡片圆角和投影切掉
    pad = int(0.012 * max(W, H))
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(W, x1 + pad), min(H, y1 + pad)
    if (x1 - x0) < W * 0.12 or (y1 - y0) < H * 0.12:
        return (0, 0, W, H)
    return (x0, y0, x1, y1)


def _plate_alpha(im, bg_src=None):
    """道具图的主体轮廓蒙版（L 模式）。

    【#305 现场】裁掉灰带之后，S6 工牌仍是"一张浅灰底产品图被贴进夜景"——
    卡片自身轮廓之外那圈浅灰底还在，一眼就是贴图。这里改成按四角底色做差分：
    |像素-底色| > 8 的算主体，取最大连通块、闭运算、填洞、羽化 1.2px。
    实测工牌（#E5E4E4 底上的白卡）覆盖率 20.6%，卡片圆角、挂绳孔、自带投影都保住了。
    抠不出来（覆盖 <3% 或 >97%）时返回 None，调用方回落圆角矩形蒙版。
    """
    import numpy as np
    from PIL import Image, ImageFilter
    from scipy import ndimage

    src = bg_src if bg_src is not None else im
    a = np.asarray(src.convert("RGB")).astype(np.int16)
    h, w, _ = a.shape
    q = max(4, min(h, w) // 12)
    pads = [a[:q, :q], a[:q, -q:], a[-q:, :q], a[-q:, -q:]]
    bg = np.median(np.concatenate([x.reshape(-1, 3) for x in pads], 0), axis=0)
    b = np.asarray(im.convert("RGB")).astype(np.int16)
    d = np.abs(b - bg).max(axis=2)
    m = d > 8
    if m.mean() < 0.03 or m.mean() > 0.97:
        return None
    lab, n = ndimage.label(m)
    if n < 1:
        return None
    sizes = ndimage.sum(m, lab, range(1, n + 1))
    m = lab == (int(np.argmax(sizes)) + 1)
    m = ndimage.binary_closing(m, np.ones((9, 9)))
    m = ndimage.binary_fill_holes(m)
    if m.mean() < 0.02:
        return None
    alpha = Image.fromarray((m * 255).astype(np.uint8))
    return alpha.filter(ImageFilter.GaussianBlur(1.2))


def _compose_still_frame(db, shot: Shot, project: Project, src: str,
                         spec: dict) -> Path:
    """把道具图摆进项目画幅：**纸面完整不裁字**，四周用场景/纸色虚化延展填满。

    不用 cover 裁切：9:16 画幅套一张近方形的纸，cover 会切掉左右各 1/4，
    「序号」列和「备注」列会直接出画——那这镜就白拆了。
    【宽度优先】先裁掉纸外底色（`_paper_bbox`），再让纸占画幅宽度 96%，
    高度超出 92% 才按高度收。背景用本镜场景图虚化压暗（像"纸放在车厢里"），
    没有场景图才用纸色延展，否则灰底 + 黄纸色块像没渲染完的合成图。
    """
    from PIL import Image, ImageDraw, ImageFilter
    W, H = _frame_res(project)   # 【#288】与首帧同尺寸，避免 0.4MP 画布二次放大
    im = Image.open(src).convert("RGB")
    _full = im.copy()          # 底色采样必须用未裁的原图（裁完四角就全是卡片了）
    # 先按"纸"（饱和度高、偏白）裁；纸裁不出来（中性底上的白卡/芯片）就换背景差分裁
    bb = _paper_bbox(im)
    if (bb[2] - bb[0]) > im.width * 0.94 and (bb[3] - bb[1]) > im.height * 0.94:
        bb = _plate_bbox(im)
    im = im.crop(bb)
    fill = float(spec.get("fill") or 0.96)

    tw = int(W * fill)
    th = int(im.height * tw / im.width)
    if th > H * 0.92:
        th = int(H * 0.92)
        tw = int(im.width * th / im.height)
    paper = im.resize((max(1, tw), max(1, th)), Image.LANCZOS)

    # 背景默认用**纸色延展**（柔和的米色桌面，看起来就是"俯拍桌上的一张纸"）；
    # 场景图模糊后基本是一团暗色，上下 20% 会变成纯黑边，反而像图没铺满。
    # 需要"纸放在车厢里"的实景感时，在 motion_json 里写 {"bg": "scene"}。
    bg_img = None
    if str(spec.get("bg") or "").lower() == "scene":
        try:
            cand = _scene_anchor(db, shot, ASSETS_ROOT / str(shot.project_id) / "tmp_ref")
            if cand and _in_project(shot.project_id, cand):
                bg_img = Image.open(cand).convert("RGB")
        except Exception:
            bg_img = None
    if bg_img is None:
        bg_img = im
    sc = max(W / bg_img.width, H / bg_img.height) * 1.18
    bg = bg_img.resize((int(bg_img.width * sc) + 2, int(bg_img.height * sc) + 2),
                       Image.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=max(16, W / 14)))
    bx, by = max(0, (bg.width - W) // 2), max(0, (bg.height - H) // 2)
    canvas = bg.crop((bx, by, bx + W, by + H))
    dim = float(spec.get("bg_dim") or 0.88)
    canvas = canvas.point(lambda v: int(v * dim))

    x, y = (W - paper.width) // 2, (H - paper.height) // 2
    # 【#305】贴图不再整块方形糊上去：旧版 paste 会把道具图自带的浅灰底色一起贴成
    # 一个可见的"产品图方块"（S6 工牌实测一眼假）。改为按圆角矩形 alpha 蒙版贴，
    # 边缘羽化，卡片轮廓之外全透明，方块边消失；投影也用同一个蒙版，不再是矩形黑块。
    mask = _plate_alpha(im, _full)
    if mask is None:
        rad = float(spec.get("mask_radius") if spec.get("mask_radius") is not None else 0.06)
        _m = min(paper.width, paper.height)
        _rad = max(2, int(_m * max(0.0, min(0.3, rad))))
        _pad = max(1, int(_m * 0.008))
        mask = Image.new("L", paper.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            (_pad, _pad, paper.width - 1 - _pad, paper.height - 1 - _pad),
            radius=_rad, fill=255)
        mask = mask.filter(ImageFilter.GaussianBlur(radius=max(0.8, paper.width / 500)))
    else:
        mask = mask.resize(paper.size, Image.LANCZOS)
    sh = Image.new("L", (W, H), 0)
    sh.paste(mask, (x + max(4, W // 100), y + max(6, H // 90)))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=max(10, W / 40)))
    black = Image.new("RGB", (W, H), (0, 0, 0))
    canvas = Image.composite(black, canvas, sh)
    canvas.paste(paper, (x, y), mask)

    out_dir = ASSETS_ROOT / str(shot.project_id) / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    n = 1
    while True:
        p = out_dir / f"p{shot.project_id}_s{shot.idx}_first_{n:05d}_.png"
        if not p.exists():
            break
        n += 1
    canvas.save(p)
    return p


async def _still_prop_frame(db, task, shot: Shot, project: Project, spec: dict) -> Path:
    """定格镜的首帧：直接落道具图，不走模型、不调色、不贴字（纸上本来就是真中文）。"""
    name = str(spec.get("still_prop") or "").strip()
    update_progress(db, task, 0.2, f"定格镜：取道具「{name}」静态图（不过模型）")
    src = _prop_plate_image(db, shot, name)
    if not src:
        raise RuntimeError(f"道具「{name}」没有纯净主视图，无法做定格镜（先出一次道具图）")
    out = _compose_still_frame(db, shot, project, src, spec)
    update_progress(db, task, 0.9, f"定格首帧就绪（{Path(out).name}）")
    return out


def _still_prop_video(db, task, shot: Shot, project: Project, spec: dict,
                      duration: int) -> dict:
    """定格镜的视频：ffmpeg 由首帧生成，极轻推镜（默认 3%），字不可能糊。

    不走 i2v 的理由：任何视频模型都会**重新画**纸面文字，5 秒里有 4 秒是伪字，
    而且每帧字形都在变，比一张静态图糟得多。观众要看的是"名单上写着谁"，
    不是"纸在抖"。
    """
    import subprocess
    from ..config import FFMPEG as _ff
    W, H = _res(project)
    fps = 24
    dur = max(2, min(8, int(duration or 4)))
    z = float(spec.get("zoom") if spec.get("zoom") is not None else 0.03)
    z = max(0.0, min(0.12, z))
    src = Path(shot.first_frame_path)
    if not src.exists():
        raise RuntimeError("先出首帧再生成视频")
    out_dir = src.parent
    n = 1
    while True:
        dst = out_dir / f"p{shot.project_id}_s{shot.idx}_video_{n:05d}__fx.mp4"
        if not dst.exists():
            break
        n += 1
    update_progress(db, task, 0.3,
                    f"定格镜：ffmpeg 生成 {dur}s（推镜 {int(z * 100)}%，不过模型）")
    if z <= 0.001:
        vf = f"scale={W}:{H},fps={fps},format=yuv420p"
    else:
        frames = max(1, dur * fps)
        vf = (f"scale={W * 2}:{H * 2},"
              f"zoompan=z='min(1+{z}*on/{frames},{1 + z})':"
              f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
              f"d=1:s={W}x{H}:fps={fps},format=yuv420p")
    cmd = [str(_ff), "-y", "-loglevel", "error", "-loop", "1", "-framerate", str(fps),
           "-i", str(src), "-t", str(dur), "-vf", vf,
           # 这台机的 ffmpeg 是 ComfyUI 自带版（编译时 --disable-libx264），
           # 只能走 libopenh264，和 fx_engine 的成片编码保持一致。
           "-c:v", "libopenh264", "-b:v", "8M",
           "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not dst.exists():
        raise RuntimeError(f"定格视频生成失败：{(r.stderr or '')[-400:]}")
    shot.video_path = str(dst)
    shot.status = "video_ready"
    _meta = {"shot_id": shot.id, "episode_id": shot.episode_id, "shot_idx": shot.idx,
             "model_key": "still_plate", "fps": fps, "frames": dur * fps,
             "duration_s": dur, "width": W, "height": H,
             "still_prop": spec.get("still_prop"), "zoom": z, "end_frame": False,
             "note": "道具定格镜：首帧 + ffmpeg zoompan 推镜，不过扩散模型（保纸面文字不被重画）"}
    _write_meta_sidecar(dst, _meta)
    db.add(AssetImage(project_id=shot.project_id, kind="shot_video",
                      file_path=str(dst),
                      prompt=f"still prop closeup: {spec.get('still_prop')}",
                      meta_json=json.dumps(_meta, ensure_ascii=False)))
    db.commit()
    update_progress(db, task, 1.0, "定格视频写入镜头卡")
    return {"shot_id": shot.id, "video_path": str(dst), "frames": dur * fps,
            "still": True}


def paper_target(db, shot: Shot) -> dict | None:
    """判断本镜要不要"纸面合成"，要的话把贴着要用的四元组一次算好。

    只管**道具特写镜**（景别特写/微距，或 blocking 写明"画面中央"是道具）：
    普通中景里桌上的一张报纸只占几十像素，贴上去反而像贴纸。
    返回 {prop, quad, occl, paper_path, side} 或 None。
    """
    size = str(getattr(shot, "shot_size", "") or "")
    blk = str(getattr(shot, "blocking", "") or "")
    if not (any(k in size for k in ("特写", "微距")) or "画面中央" in blk):
        return None
    _pz = latest_previz3d(db, shot.id)
    if not _pz or not Path(_pz.file_path).is_file():
        return None
    side_f = Path(_pz.file_path).with_suffix(".json")
    if not side_f.is_file():
        return None
    try:
        side = json.loads(side_f.read_text(encoding="utf-8"))
    except Exception:
        return None
    for q in (side.get("prop_quads") or []):
        name = str(q.get("name") or "")
        quad = q.get("quad") or []
        if len(quad) != 4:
            continue
        # 【#295】previz 里给每件道具都算了投影四边形，但只要这一件**没进动作**就别贴：
        # s22 的动作是"从袖口抽出半截芯片"，工牌只是贯穿道具（还挂在 props_json 上），
        # 程序贴字照样把一张写着"工牌"的卡片糊到手上——看起来像凭空多出来的道具。
        # 只在"这一镜挂了多件道具"时做强过滤，单道具镜保持原行为。
        try:
            _pn = len([x for x in json.loads(getattr(shot, "props_json", "") or "[]")
                       if str(x).strip()])
        except Exception:
            _pn = 0
        if _pn >= 2 and name and name not in (_action_blob(shot) or ""):
            continue
        paper_path = _prop_plate_image(db, shot, name)
        if not paper_path:
            continue
        occl = [[o["rect"][0], o["rect"][1], o["rect"][2], o["rect"][3]]
                for o in (side.get("prop_occluders") or []) if o.get("rect")]
        return {"prop": name, "quad": quad, "occl": occl,
                "paper_path": paper_path, "side": side,
                "previz_path": str(_pz.file_path)}
    return None


def compose_paper_for_shot(db, shot: Shot, frame_path: str | Path) -> dict | None:
    """带字纸道具的"纸面合成"：把道具主图的纸面按 previz 投影四边形贴回首帧。

    返回 {prop, path, quad} 或 None（不需要/缺四边形/缺纯净主图）。
    """
    from . import paper_compose

    tgt = paper_target(db, shot)
    if not tgt:
        return None
    # 留一份"未合成"的原图：合成参数要反复调（字位/色调/遮挡），
    # 没有原图就只能每次重跑 40 秒的扩散，调不动。
    plain = Path(frame_path).with_name(Path(frame_path).stem + "_plain.png")
    try:
        if not plain.is_file():
            shutil.copyfile(frame_path, plain)
    except Exception:
        pass
    # 【#232】合成必须从"未合成原图"起算，不能拿已经合成过的成片当底：
    # 重试/回退会把同一张图再合成一次，第二次用的是另一版 previz 四边形，
    # 于是纸被贴了两遍 —— 画面上多出一条斜着的"第二张纸"（00025 左侧那条带字的窄边）。
    src = str(plain) if plain.is_file() else str(frame_path)
    res = paper_compose.compose_paper_to_frame(src, tgt["paper_path"], tgt["quad"],
                                              out_path=frame_path,
                                              occluders=tgt["occl"],
                                              previz_path=tgt.get("previz_path"))
    return {"prop": tgt["prop"], **res}


async def _produce_frame(db, task, shot: Shot, project: Project, frame_type: str,
                         params: dict) -> Path:
    """出图 + 场景调色 + 纸面贴字，三步走完返回成品路径。

    抽成独立函数是为了首帧质检不合格时能整条重跑（重跑必须重走调色与贴字，
    否则新图是空白纸、亮度也没对齐）。
    """
    # 【#230】首帧（且要纸面合成）先让模型画空手，纸随后由合成贴上：
    # "模型自己画纸 + 合成纸"必然出现两层纸，尺寸/字位都对不上。
    if frame_type == "first" and params.get("paper_compose", True):
        try:
            if paper_target(db, shot):
                params["prop_blank"] = True
                # `_qwen_frame` 读的是 task.params_json（历史参数），拿不到本次运行时
                # 往 params 里塞的键，所以在镜头对象上挂一个瞬态标记给它看。
                shot._prop_blank = True
        except Exception:
            pass
    path = await _gen_frame(db, task, shot, project, frame_type=frame_type, params=params)
    # 场景调色：把本帧明暗/色温对齐到场景锚图（解决全片 19~76 的亮度乱跳）
    if params.get("grade", True):
        try:
            if grade_to_scene_anchor(db, shot, str(path)):
                update_progress(db, task, 0.88, "场景调色（对齐场景锚图）")
        except Exception:
            pass
    # 【#196】曾把"程序贴字"整段下线，认为字交给模型按提示词写就好。
    # 【#227】那条结论对中文不成立（P10 s4 实测首帧伪字、i2v 阶段更散），
    # 现在改成"纸面合成"：字形只来自道具资产图，按 previz 的 3D 纸面投影贴回去。
    if params.get("paper_compose", True) and frame_type == "first":
        try:
            _pc = compose_paper_for_shot(db, shot, path)
            if _pc:
                update_progress(db, task, 0.9, "纸面合成（道具主图贴回，保字形）")
                print(f"[paper-compose] s{shot.idx} {_pc.get('prop')} 已合成到 {Path(path).name}",
                      flush=True)
        except Exception as _e:
            print(f"[paper-compose] s{shot.idx} 跳过：{_e}", flush=True)
    return path


def _record_frame(db, shot: Shot, frame_type: str, path: Path,
                  extra_meta: dict | None = None) -> None:
    if frame_type == "end":
        shot.end_frame_path = str(path)
    else:
        shot.first_frame_path = str(path)
        if not shot.video_path:
            shot.status = "first_ready"
    # 【#198】优先记"实际发给模型的那一串"（`_qwen_frame` 里挂上来的瞬态属性）。
    # 没有时（老任务/别的通道）才回落到镜头卡里存的原值。
    _prompt = getattr(shot, "_sent_prompt", None) \
        or (shot.end_frame_prompt if frame_type == "end" else shot.image_prompt)
    _meta = {"shot_id": shot.id, "episode_id": shot.episode_id, "shot_idx": shot.idx,
             "kind": f"shot_{frame_type}", "prompt": _prompt}
    if extra_meta:
        _meta.update(extra_meta)
    _write_meta_sidecar(path, _meta)
    db.add(AssetImage(project_id=shot.project_id, kind=f"shot_{frame_type}",
                      file_path=str(path),
                      prompt=_prompt,
                      meta_json=json.dumps(_meta, ensure_ascii=False)))
    db.commit()


# ═══════════════════════════════════════════════════════════════════════════
# 【#361】合成图（composition plate）：资产 → 合成图 → 首帧 → 视频
#
# 用户口径（2026-12-23）：「资产后、分镜生视频前，增加一步图生图，把角色资产、
# 场景资产、道具资产，根据分镜需求先结合生图。」
#
# 【和既有链路的关系】首帧原来是"一轮 Qwen 文生图 + 三类资产当参考图"
# （`_qwen_frame`）。问题在于：参考图只是**条件**，构图/站位/道具摆放全靠提示词
# 一次到位，出错了也没有中间态可审——只能整张重掷（一镜 40s 起，多人合成 5min）。
# 现在拆成两级：
#   ① 合成图（本段）：把该镜的角色脸锁/立绘 + 场景锚图 + 道具主图一起喂进去，
#      先出一张"人站在这个场景里、手里拿着这个道具"的基准图，落库、可看、可重跑；
#   ② 首帧：以合成图为 init 做 img2img（denoise 0.32），只补细节/修手/贴风格，
#      构图与站位被 0.32 锁住，不再从头想象。
# 合成图不存在的镜头，首帧仍走原来的纯文生图（完全向后兼容）。
# 多人口播级双人镜不走这条（`_qwen_multi_compose` 的"先出单人再合成"更稳），
# 所以 `_gen_frame` 里只在 ≤1 个角色时启用合成图底图。
# ═══════════════════════════════════════════════════════════════════════════

_PLATE_CLAUSE = (
    "one single composed frame, one single image filling the whole canvas, "
    "the referenced character stands inside the referenced location, "
    "the character keeps exactly the same face, facial features, hairstyle and age "
    "as the character reference images, same body type and same outfit as the reference, "
    "the location keeps exactly the same architecture, wall colour, windows and furniture "
    "as the location reference image, "
    "the referenced prop is in frame, clearly visible and correctly scaled to the hand holding it, "
    "one consistent light direction and one consistent rendering style across the whole frame, "
    "the person is small relative to the set, correct human-to-environment scale, "
    "the whole canvas is one continuous scene seen through one single lens")

_PLATE_NEG = (
    "collage, split screen, multiple panels, two panels, character sheet, three views, "
    "turnaround sheet, reference sheet, concept sheet, inset image, picture in picture, "
    "text, letters, watermark, signature, deformed limbs, extra fingers, extra person, "
    "giant person, oversized figure, tiny set, miniature room, floating props, "
    "shop shelves, store shelves, product display, shop counter, market stall, "
    "furniture in the foreground")


_NEG_LEAD = re.compile(r"^(?:no|not|never|without|avoid|excluding)\b[\s:,-]*", re.I)
_NEG_FILLER = re.compile(r"^(?:any|at all|more|single|one|the)\b[\s]*", re.I)


_NEG_PEOPLE_RE = re.compile(r"\b(person|people|human|figure|silhouette|bust|portrait)\b", re.I)


def _split_negations(text: str, people_present: bool = False) -> tuple[str, list[str]]:
    """把提示词里的 "no .../never .../without ..." 从句**搬到 neg 文本**（#361）。

    【为什么非搬不可】镜头卡提示词是给**正向条件**写的老手，里面塞了大量
    "no shop shelves, no product displays, no store counter" 这类补丁句。这些句子
    放在正向文本里，Qwen 只认名词不认否定——实测 P23 s3（荒野废墟）合成图与首帧
    都在画面左右两边长出了**货架 + 柜台 + 成排商品**，正是这三句里的名词。

    【为什么不是简单丢掉】这些从句里也有真判据（`no sea of clouds`、`no moon`、
    `not anime cel shading`、`no bare feet`）。直接删等于放开约束，天上会重新长云海
    和月亮。所以正文只留肯定描述，被否掉的名词挪进 neg——否定本来就该由 neg 干。

    返回 `(干净的正文, 该否掉的名词列表)`。
    """
    pos: list[str] = []
    extra: list[str] = []
    for part in (text or "").split(","):
        p = part.strip()
        if not p:
            continue
        m = _NEG_LEAD.match(p)
        if not m:
            pos.append(p)
            continue
        rest = p[m.end():].strip(" .;:")
        rest = _NEG_FILLER.sub("", rest).strip(" .;:")
        # 【#361②】"no person in frame" 这类从句在**有人物**的镜头里两头都不能去：
        # 留在正文 → 模型照着画出一个人（哪怕这一镜本来没人）；挪进 neg → 把该有的
        # 主角一起否掉（P23 s5 实测：镜头卡明明有人，却带着 `no person in frame`，
        # 这是空镜守卫误伤）。有人物时这类从句直接丢，语义交给 characters/布局词。
        if people_present and _NEG_PEOPLE_RE.search(rest):
            print(f"[#361] 丢弃误伤从句：no {rest}", flush=True)
            continue
        if len(rest) >= 3 and rest.lower() not in ("people", "person"):
            extra.append(rest)
    return ", ".join(pos), extra


def _strip_negations(text: str) -> str:
    """只要干净正文（合成图 `_plate_prompt` 旧调用点用）。"""
    return _split_negations(text)[0]


def _plate_size_clause(shot: Shot) -> tuple[str, list[str]]:
    """合成图的**景别直接约束**（#361②）。

    【为什么要有这一句】合成图的价值是"锁构图"，但第一版实测：镜头卡写「全景、
    人物占高不到三分之一」，出来的人占 71% 画高——因为角色参考图是**胸像特写**，
    模型天然把脸画大；而合成图锁住的构图会被首帧精修原样继承（denoise 0.32），
    景别错了就是整镜错。QC 那边"站姿全景不设占高门槛"，也不会拦。

    所以景别必须在**尾段**再说一次（文本编码器对尾部最近的一句最敏感），并且
    配套压掉"特写/大头/人撑满画幅"的负向词。返回 `(正向句, 额外负向词)`。
    """
    s = str(getattr(shot, "shot_size", "") or "")
    if any(k in s for k in ("远景", "全景", "wide", "establish")):
        return ("wide establishing shot, extreme long shot, wide-angle lens, the camera pulled "
                "far back, the horizon sits at the middle of the frame, the ground plane takes "
                "the bottom half of the frame, the figure occupies about one quarter of the "
                "frame height and stands in the lower third, a small lone figure dwarfed by the "
                "vast location, the location fills almost the whole frame, lots of empty space "
                "around the figure",
                ["close-up", "portrait", "large face", "figure filling the frame",
                 "cropped legs", "tight framing", "medium shot", "half body",
                 "upper body only", "zoomed in"])
    if any(k in s for k in ("中景", "medium")):
        # 【P44·2026-12-29】原来只写 "framed from the knees up, about half of the frame
        # height"，9:16 竖幅实测给出的是**整间藏经阁 + 一个不足三成画高的小人**。
        # 但也不能写 "head close to the top edge"——那样模型会把人物挤到画幅下角
        # （00014 实测：人物缩在左下，占高不到 1/4，比不写还差）。站位词必须
        # **位置中性**：居中 + 占满竖向 + 膝上裁切，只给占高，不给坐标。
        return ("medium shot, the character is centred in the frame and fills most of the "
                "vertical frame, cropped between the waist and the knees, medium camera "
                "distance, the location still readable behind the character",
                ["wide shot", "long shot", "full body in frame", "full-length view",
                 "distant tiny figure", "the entire room visible", "close-up", "large face",
                 "figure pushed into the corner of the frame"])
    if any(k in s for k in ("近景", "close")):
        return ("medium close-up framed from the chest up, the figure occupies about two "
                "thirds of the frame height, the location visible behind the character",
                ["full body", "wide empty background"])
    if any(k in s for k in ("特写", "detail")):
        return ("tight close-up, the subject fills the frame, shallow depth of field, "
                "the location softly readable behind",
                ["full body", "wide shot"])
    return ("", [])


def _plate_names(shot: Shot) -> list[str]:
    """本镜真正在场的角色名（≤2），拆解把全片主角都塞进 characters_json 时按站位过滤。"""
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")
                 if str(x).strip()]
    except Exception:
        names = []
    if len(names) > 2:
        _bk = f"{getattr(shot, 'blocking', '') or ''} {getattr(shot, 'subject_action', '') or ''}"
        _hit = [n for n in names if n and n in _bk]
        if len(_hit) >= 2:
            names = _hit
    return names[:2]


def _plate_refs(db, shot: Shot) -> tuple[list[str], dict]:
    """合成图的输入：角色 → 场景 → 道具，最多 4 张（模型侧 image_1..4）。

    顺序不能乱：`_look_tokens` 里写死了"the same … as image_1 and image_2"，
    角色参考必须排在最前，否则人物会去对场景图的风格。
    """
    used: dict = {"characters": [], "scene": "", "props": []}
    refs: list[str] = []
    for nm in _plate_names(shot):
        for p in _refs_for_name(db, shot, nm)[:2]:
            if p and p not in refs:
                refs.append(p)
                used["characters"].append({"name": nm, "path": p})
    try:
        sc = _scene_ref(db, shot)
    except Exception:
        sc = ""
    if sc and sc not in refs:
        refs.append(sc)
        used["scene"] = sc
    for p in _prop_main_ref(db, shot, limit=2):
        if p and p not in refs:
            refs.append(p)
            used["props"].append(p)
    return refs[:4], used


def _scene_era_mod(db, shot: Shot) -> tuple[str, str]:
    """按场景槽位的 era 返回 (正向补强, 负向词)。

    【#363 P24】合成图里整间画室冒出煤油灯、雕花木檐、蕾丝桌布——时代错位。
    场景资产侧已经按 era 管过（`style_presets.scene_negative_extra`），但**分镜通道
    （合成图/首帧）从来没接**，于是老式道具又回来了。这里复用同一份判据。
    """
    try:
        from ..style_presets import scene_negative_extra
        sc = _scene_row(db, shot)
        if sc is None:
            return "", ""
        slots = json.loads(getattr(sc, "prompt_json", "") or "{}")
        neg = scene_negative_extra(slots)
        blob = (str(slots.get("space") or "") + " " + str(slots.get("era") or "")).lower()
        pos = ""
        if any(w in blob for w in ("modern", "contemporary", "urban", "当代", "现代", "都市")):
            pos = "modern electric light fixtures, contemporary fittings"
        return pos, neg
    except Exception:
        return "", ""


def _plate_prompt(db, shot: Shot, project: Project | None) -> tuple[str, list[str]]:
    """合成图提示词：本镜的镜头卡提示词 + 景别硬约束 + "把这三类参考合成一张"。

    这里是**构图层**，不是细节层：站位/动作/道具来自镜头卡，画风锁照旧钉在最前面
    （`_force_style_head`），景别约束放在**最后一段**（尾部服从度最高），最末再接
    `_PLATE_CLAUSE`。参考图是三视图/设计板，不压就一定会出拼版，所以负向也要加厚。

    返回 `(正向提示词, 由 "no …" 从句搬来的额外负向词)`。
    """
    base = (getattr(shot, "image_prompt", "") or "").strip() \
        or (getattr(shot, "key_frame_prompt", "") or "").strip()
    if not base:
        raise RuntimeError(f"镜头 #{shot.idx} 的提示词为空，先点「重组装提示词」再出合成图")
    # 【#361】正向文本里的 "no …" 补丁句会被 Qwen 当名词画进画面 → 搬进 neg
    base, extra_neg = _split_negations(base, people_present=bool(_plate_names(shot)))
    preset = (getattr(project, "style_preset", "") or "anime_2d") if project else "anime_2d"
    _lk = _style_lock_text(preset)
    if _lk:
        base = _force_style_head(base, _lk)
    # 场景英文环境词缺失时补一次（与 `_qwen_frame` 的兜底同源：空间词断了，
    # 合成图会把人物放进纯色背景，后面的首帧就一路错下去）
    try:
        etok = _scene_env_tokens(db, shot)
        if etok and etok[:16].lower() not in base.lower():
            _parts = [x.strip() for x in base.split(",") if x.strip()]
            base = ", ".join(_parts[:2] + [etok] + _parts[2:])
    except Exception:
        pass
    # 【#363】时代补强/否向（场景 era 是现代时压掉煤油灯、雕花木檐、蕾丝桌布）
    try:
        _epos, _eneg = _scene_era_mod(db, shot)
        if _epos and _epos.lower() not in base.lower():
            base = base.rstrip(" ,.") + ", " + _epos
        if _eneg:
            extra_neg = extra_neg + [x.strip() for x in _eneg.split(",") if x.strip()]
    except Exception:
        pass
    # 景别硬约束：**头尾各一次**（#361②）。
    # 只放尾部实测不够：全景镜头出成人占 71% 画高——角色参考图是胸像特写，模型天然
    # 把脸画大，尾部一句压不住前段"人物立绘"的先验。这里在风格锁之后先钉一次
    # （第 3 段），尾部再重复一次，并在 neg 里压掉特写/半身/人撑满画幅。
    try:
        _sz_clause, _sz_neg = _plate_size_clause(shot)
    except Exception:
        _sz_clause, _sz_neg = "", []
    if _sz_clause:
        _parts = [x.strip() for x in base.split(",") if x.strip()]
        base = ", ".join(_parts[:2] + [_sz_clause] + _parts[2:])
        base = base.rstrip(" ,.") + ", " + _sz_clause
    extra_neg = extra_neg + list(_sz_neg)
    # 【#363 P24】合成图里角色被"减龄"：林默设定 32 岁，出图是 20 出头的小生脸。
    # 原因是提示词里"颜值层"的 handsome / clear skin / bright eyes 权重比年龄词高。
    # 这里把每个出场角色的**年龄锚**插到风格锁之后（前段权重最高）。
    try:
        _ages = []
        for _nm in _plate_names(shot):
            _a = (_age_clause_of(db, shot, _nm) or "").strip()
            if _a and _a.lower() not in base.lower():
                _ages.append(_a)
        if _ages:
            _parts = [x.strip() for x in base.split(",") if x.strip()]
            base = ", ".join(_parts[:2] + [", ".join(_ages)] + _parts[2:])
            print(f"[#363] s{shot.idx} 合成图补年龄锚：{_ages}", flush=True)
    except Exception as _e:
        print(f"[#363] s{shot.idx} 年龄锚注入失败：{_e}", flush=True)
    # 【#364 声画合一 ⑤】固定锚点词库：整集用同一套措辞描述风格/空间/人物/道具，
    # 不让每个镜头各自改写（改写就会漂：同一间画室一会儿"工作室"一会儿"画室"，
    # 模型两次理解的空间不是同一个）。词库见 craft_rules.anchor_lexicon。
    try:
        from . import craft_rules as _craft
        _anc = _craft.anchor_clause(db, shot, kind="plate")
        if _anc:
            _txt = _anc.lower()
            _miss = [p.strip() for p in _anc.split(",")
                     if p.strip() and p.strip().lower()[:24] not in base.lower()]
            if _miss:
                _parts = [x.strip() for x in base.split(",") if x.strip()]
                base = ", ".join(_parts[:3] + [", ".join(_miss)] + _parts[3:])
                print(f"[#364] s{shot.idx} 注入固定锚点 {len(_miss)} 条", flush=True)
    except Exception as _e:
        print(f"[#364] s{shot.idx} 锚点注入失败：{_e}", flush=True)
    return base.rstrip(" ,.") + ", " + _PLATE_CLAUSE, extra_neg


async def _qwen_plate_refine(db, task, shot: Shot, project: Project, *, prompt: str, neg: str,
                             save_root: Path, prefix: str, w: int, h: int, seed: int,
                             comfy, plate: str) -> Path:
    """首帧第二级：以合成图为 init 的 img2img（denoise 0.32）。

    denoise 取 0.32 的依据：0.55 是模板默认（会重画构图，等于白做合成图）；
    0.25 以下只做降噪、手部与边缘修不动（实测 `char_qwen_img2img` 老用法 0.42
    用于尾帧推进）。0.32 只让模型在"已定的构图"里补细节、修结构、统一画风。
    """
    _model_key, _model = await pick_model("scene", "high", model_key="img_qwen_image",
                                          allowed_families=frozenset(("qwen_image",)))
    # 与合成图同一套清洗：正向文本里的 "no …" 会被当成名词画进去（#361）
    prompt, _xneg = _split_negations(prompt, people_present=bool(_plate_names(shot)))
    _sz_clause, _sz_neg = _plate_size_clause(shot)
    if _sz_clause:
        prompt = prompt.rstrip(" ,.") + ", " + _sz_clause
    prompt = prompt.rstrip(" ,.") + ", " + _PLATE_CLAUSE
    neg = ", ".join([x for x in ([neg or ""] + _xneg + _sz_neg + [_PLATE_NEG]) if x])
    qw, qh = _qwen_hires(w, h)
    wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
        "positive_text": prompt, "negative_text": neg,
        "ImageScale.width": qw, "ImageScale.height": qh,
        "KSampler.seed": int(seed), "KSampler.denoise": 0.32,
        "UNETLoader.unet_name": _model["weight"],
    })
    try:
        up = await comfy.upload_image(plate)
        wf["9"]["inputs"]["image"] = up
    except Exception as e:
        raise ComfyUIError(f"合成图上传失败：{e}")
    # 身份参考（脸锁/立绘）仍挂上：init 锁构图，参考图锁脸。
    refs: list[str] = []
    for nm in _plate_names(shot):
        for p in _refs_for_name(db, shot, nm)[:1]:
            if p and p not in refs:
                refs.append(p)
    if refs:
        await _inject_ref_nodes(wf, comfy, refs)
    out = await comfy.run(wf, filename_prefix=prefix, save_root=save_root,
                          timeout=_FRAME_TIMEOUT)
    if not out:
        raise ComfyUIError(f"合成图精修没有返回文件（{prefix}）")
    print(f"[#361] s{shot.idx} 首帧以合成图为底图精修（denoise 0.32）", flush=True)
    return out[0]


async def compose_shot_plate(db, task, shot: Shot, project: Project, params: dict | None = None
                             ) -> Path:
    """出一张本镜的合成图并落库（`shots.composite_path`）。"""
    params = params or {}
    if (getattr(shot, "card_kind", "") or "").strip():
        raise RuntimeError("这是片头/片尾集数卡：卡面由程序绘制，不需要合成图")
    refs, used = _plate_refs(db, shot)
    if not refs:
        raise RuntimeError(f"镜头 #{shot.idx} 没有任何可用资产参考图（角色/场景/道具）")
    prompt, extra_neg = _plate_prompt(db, shot, project)
    preset = (getattr(project, "style_preset", "") or "anime_2d") if project else "anime_2d"
    genre = (getattr(project, "genre", "") or "") if project else ""
    neg = ", ".join([negative_for(preset, genre)] + extra_neg + [_PLATE_NEG])
    w, h = _frame_res(project)
    try:
        seed = int(params.get("seed") or (int(datetime.now().timestamp()) % 1_000_000_000))
    except Exception:
        seed = int(datetime.now().timestamp()) % 1_000_000_000
    model_key, model = await pick_model("scene", "high", model_key="img_qwen_image",
                                        allowed_families=frozenset(("qwen_image",)))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(shot.project_id) / "shots"
    prefix = f"p{shot.project_id}_s{shot.idx}_comp"
    qw, qh = _qwen_hires(w, h)
    update_progress(db, task, 0.2,
                    f"合成图：{len(used['characters'])} 角色 + 场景 + {len(used['props'])} 道具 → 一张基准图")
    print(f"[#361] s{shot.idx} 合成图参考 {len(refs)} 张：{used}", flush=True)
    path = await _qwen_t2i(comfy, model, prompt, neg, refs, qw, qh, seed, save_root, prefix)
    # 【#365】落盘验收：后端在 8G 上崩过一次（libcrypto 0xc0000005），留下一个
    # 长度正确、内容全 0 的 png 并被记成成功；首帧拿它当 init 直接出黑图。
    # 这里在写库前必须能真的打开一次，打不开就抛错让任务失败重跑，绝不入库。
    # 【#366】`verify()` 只查结构/CRC，截断图照样过（P25 s4/s7 就是这么入库的），
    # 必须 `load()` 真正解码一遍。
    try:
        from PIL import Image as _Img
        with _Img.open(path) as _im:
            _im.load()
    except Exception as _e:
        try:
            Path(path).unlink(missing_ok=True)
        except Exception:
            pass
        raise RuntimeError(f"合成图落盘损坏（{path}）：{_e}")
    # 【#361②】旧合成图不丢：打进候选区，人一眼能对照"有/无景别约束"两版。
    # 候选里带 `kind: "plate"`，点它就等于把这张换回 `composite_path`（见 select-candidate）。
    _old = (shot.composite_path or "").strip()
    if _old and Path(_old).is_file() and _old != str(path):
        try:
            rows = json.loads(shot.candidates_json or "[]")
        except Exception:
            rows = []
        rows = [r for r in rows if str(r.get("path")) != _old]
        rows.insert(0, {"path": _old, "score": 0, "verdict": "plate",
                        "note": "旧合成图（上一版，无景别硬约束）", "selected": False,
                        "kind": "plate"})
        shot.candidates_json = json.dumps(rows, ensure_ascii=False)
    shot.composite_path = str(path)
    _meta = {"shot_id": shot.id, "episode_id": shot.episode_id, "shot_idx": shot.idx,
             "kind": "shot_composite", "prompt": prompt, "refs": used, "seed": seed,
             "model_key": model_key,
             "stage": "plate（资产合成基准图；首帧以它为 init 做 img2img）"}
    _write_meta_sidecar(path, _meta)
    db.add(AssetImage(project_id=shot.project_id, kind="shot_composite",
                      file_path=str(path), prompt=prompt,
                      meta_json=json.dumps(_meta, ensure_ascii=False)))
    db.commit()
    update_progress(db, task, 0.9, "合成图落库（可直接用于首帧底图）")
    return path


async def generate_shot_plate(db, task, params: dict) -> dict:
    """任务入口：单镜合成图。params: shot_id, seed?（省略则随机）"""
    shot = db.get(Shot, int(params["shot_id"]))
    if not shot:
        raise RuntimeError("镜头不存在")
    project = db.get(Project, shot.project_id)
    path = await compose_shot_plate(db, task, shot, project, params)
    return {"shot_id": shot.id, "path": str(path), "kind": "shot_composite"}


async def batch_shot_plates(db, task, params: dict) -> dict:
    """任务入口：整集批量合成图。params: episode_id, redo（默认 False，只补缺的）"""
    eid = int(params["episode_id"])
    redo = bool(params.get("redo", False))
    shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                       .order_by(Shot.idx)).all()
    # 【#369】片头/片尾集数卡不吃合成图（卡面是程序画的印刷体，没有资产可合）
    shots = [s for s in shots if not (getattr(s, "card_kind", "") or "").strip()]
    todo = [s for s in shots if redo or not (s.composite_path or "").strip()
            or not Path(s.composite_path).is_file()]
    # 【#361】双人镜跳过：它们在 `_gen_frame` 里走 `_qwen_multi_compose`（先出单人再合成），
    # 合成图不会被拿去当 init，跑了也是白烧 40s/镜。要人工看双人镜的构图，单点那镜即可。
    multi = [s.idx for s in todo if len(_plate_names(s)) > 1]
    todo = [s for s in todo if len(_plate_names(s)) <= 1]
    done, failed = [], []
    for i, s in enumerate(todo):
        update_progress(db, task, i / max(1, len(todo)),
                        f"合成图 {i + 1}/{len(todo)}：第 {s.idx} 镜")
        try:
            p = await compose_shot_plate(db, task, s, db.get(Project, s.project_id), {})
            done.append({"shot_id": s.id, "path": str(p)})
        except Exception as e:
            failed.append({"shot_id": s.id, "error": str(e)})
            print(f"[#361] s{s.idx} 合成图失败：{e}", flush=True)
    return {"episode_id": eid, "done": done, "failed": failed,
            "skipped": len(shots) - len(todo), "skipped_multi": multi}


async def generate_shot_qc(db, task, params: dict) -> dict:
    """单独质检：对已有首帧让 VL 看一遍，不合格可换种子重跑。

    与 generate_shot_frame 内置的自动质检分开，是因为两种诉求不同：
    出图时是"顺手体检"，这里是人点按钮"专门复查"（改过提示词、换过资产后重看）。
    params: shot_id, retry（默认 0，不重跑；给 1 表示不合格再来一次）
    """
    from .frame_qc import qc_frame, qc_summary

    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    if not (shot.first_frame_path or "").strip() or not Path(shot.first_frame_path).is_file():
        raise RuntimeError("本镜还没有首帧：先出首帧再质检")
    try:
        retry = max(0, min(3, int(params.get("retry", 0) or 0)))
    except Exception:
        retry = 0
    project = db.get(Project, shot.project_id)
    path = Path(shot.first_frame_path)
    res = {}
    for attempt in range(retry + 1):
        update_progress(db, task, 0.3 if not attempt else 0.6, "视觉质检（对照镜头卡）")
        res = await qc_frame(db, shot, str(path), free_comfy=(attempt == 0))
        shot.qc_status = (res.get("verdict") or "error")[:12]
        shot.qc_note = qc_summary(res)
        shot.qc_json = json.dumps(res, ensure_ascii=False)
        db.commit()
        # 【#253】writer：把这一镜**画面实际呈现**的状态写进实体账本（供后续镜头取用）。
        # 证据来自质检已经拿到的 VL 动作描述，不额外调用模型、不多烧显存。
        try:
            from .entity_state import record as _state_record
            _ev = (res.get("evidence") or {})
            _desc = " ".join(str(_ev.get(k) or "") for k in ("action", "prop_item"))

            def _lst(v):
                try:
                    return [str(x) for x in (json.loads(v) if isinstance(v, str) else (v or []))]
                except Exception:
                    return []

            _n = _state_record(db, shot, _desc, _lst(shot.characters_json),
                               _lst(shot.props_json))
            if _n:
                print(f"[#253] s{shot.idx} 实体状态回写 {_n} 条", flush=True)
        except Exception as _e:
            print(f"[#253] 状态回写失败 s{shot.idx}: {_e}", flush=True)
        if res.get("verdict") != "fail" or attempt >= retry:
            break
        update_progress(db, task, 0.75, f"不合格，重跑（{attempt + 1}/{retry}）：{(res.get('note') or '')[:40]}")
        p2 = {"grade": True, "paper_text": True}   # 不传 seed = 换种子重掷
        path = await _produce_frame(db, task, shot, project, "first", p2)
        _record_frame(db, shot, "first", path)
    return {"shot_id": shot.id, "path": str(path), "qc": res,
            "qc_status": shot.qc_status, "qc_note": shot.qc_note}


async def qc_episode_frames(db, task, params: dict) -> dict:
    """整集体检：把本集所有已出首帧的镜头过一遍 VL，供分镜页一次性标红。

    params: episode_id, only_missing（默认 True，只查从未质检过的；False=全部重查）,
            include_error（默认 False：顺带补检上轮判成 error 的镜）
    """
    from .frame_qc import qc_frame, qc_summary

    eid = int(params["episode_id"])
    only_missing = params.get("only_missing", True)
    include_error = bool(params.get("include_error", False))

    def _pending(s) -> bool:
        st = (s.qc_status or "").strip()
        if not only_missing:
            return True
        # 【#306】生成时的自动质检会和 ComfyUI 抢显存：VL 被挤到 CPU 推理，
        # 31 镜里有 13 镜直接落成 error（"总预算内一句话都没答出来"）。
        # error 不是"检查过"，是"没检查成"，补检时要把它们重新拉进来。
        return (not st) or (include_error and st == "error")

    rows = db.scalars(select(Shot).where(Shot.episode_id == eid).order_by(Shot.idx)).all()
    todo = [s for s in rows if (s.first_frame_path or "").strip()
            and Path(s.first_frame_path).is_file()
            # 【#369】集数卡是程序画的印刷体，没有生成误差，送 VL 只会被挑刺
            and not (getattr(s, "card_kind", "") or "").strip()
            # 【#247】道具定格镜（程序画的道具静态图）不送 VL：没有生成误差，
            # 送检只会让模型在纸面上"看出"一个人/一堆字，把好帧标红。
            and not _still_prop_spec(s)
            and _pending(s)]
    stat = {"total": len(todo), "pass": 0, "fail": 0, "error": 0, "skipped": len(rows) - len(todo)}
    if not todo:
        return stat
    for i, s in enumerate(todo):
        update_progress(db, task, 0.05 + 0.9 * i / len(todo), f"第 {s.idx} 镜质检（{i + 1}/{len(todo)}）")
        res = await qc_frame(db, s, s.first_frame_path, free_comfy=(i == 0))
        s.qc_status = (res.get("verdict") or "error")[:12]
        s.qc_note = qc_summary(res)
        s.qc_json = json.dumps(res, ensure_ascii=False)
        db.commit()
        stat[res.get("verdict") if res.get("verdict") in stat else "error"] += 1
    return stat


def backfill_shot_characters(db, episode_id: int) -> int:
    """把"站位里写了人、名单里没有"的角色补回 `characters_json`（#247）。

    【为什么需要】拆解偶尔只把角色名写进 `blocking`（"左侧：林晚（站立），
    右侧：中年男子（倒地/挣扎）"），`characters_json` 却是 `[]`。后果是双向的：
    出图时名单为空 → 单人描述/脸锁一个都不注入；质检时又按 0 人判 →
    "空镜里出现了 2 人"（P11 s15 实测）。补回名单后，出图与质检看到的是同一份角色表。
    只按**项目角色表里的名字**精确匹配，不猜、不造人；幂等。
    """
    fixed = 0
    try:
        shots = db.scalars(select(Shot).where(Shot.episode_id == episode_id)
                           .order_by(Shot.idx)).all()
        if not shots:
            return 0
        chars = db.scalars(select(Character).where(
            Character.project_id == shots[0].project_id)).all()
        names = [c.name for c in chars if c.name]
        for s in shots:
            try:
                cur = json.loads(s.characters_json or "[]") \
                    if isinstance(s.characters_json, str) else (s.characters_json or [])
            except Exception:
                cur = []
            cur = [str(n).strip() for n in cur if str(n).strip()]
            src = " ".join(str(getattr(s, k, "") or "") for k in
                           ("subject_action", "blocking"))
            # 【#251】动作行明写"空镜/无人/没有人物"时不许回填：s15 的动作是
            # "空镜在末班地铁车厢，中景"，blocking 却抄了一句"左侧林晚、右侧中年男子"，
            # 于是被补成 2 人 → 空镜画成了两人并排站，跟 s14/s17 撞成同一张构图。
            _act0 = str(getattr(s, "subject_action", "") or "")
            if re.search(r"空镜|无人|没有人|无人物|空场|空无一人", _act0):
                continue
            found = [n for n in names if n in src and n not in cur]
            if not found:
                continue
            s.characters_json = json.dumps(cur + found, ensure_ascii=False)
            fixed += 1
        if fixed:
            db.commit()
            print(f"[#247] characters_json 回填 {fixed} 镜", flush=True)
    except Exception as e:
        print(f"[#247] characters_json 回填失败: {e}", flush=True)
    return fixed


def backfill_char_looks(db, episode_id: int) -> int:
    """用角色圣经把空掉的 `char_looks_json` 补回来（#243 资产先行门禁的一部分）。

    【为什么需要】拆解发生在资产确认之前，`char_looks_json` 天然会是 `[]`；
    一旦它空了，`solo_prompts_json` 里的单人描述、站位词、`_look_tokens` 全都跟着空，
    生成时只能靠底模先验编人。P11 的 23 镜全军覆没就是这个原因。
    修法不是"让拆解重新跑一遍"（要花几十分钟），而是**开跑前把空的地方从资产库补齐**：
    角色圣经本来就有全部外观信息，回填是纯本地操作，零成本、幂等。
    """
    fixed = 0
    try:
        shots = db.scalars(select(Shot).where(Shot.episode_id == episode_id)
                           .order_by(Shot.idx)).all()
        chars = db.scalars(select(Character).where(
            Character.project_id == shots[0].project_id)).all() if shots else []
        by_name = {c.name: c for c in chars}
        for s in shots:
            try:
                names = json.loads(s.characters_json or "[]") \
                    if isinstance(s.characters_json, str) else (s.characters_json or [])
            except Exception:
                names = []
            names = [str(n).strip() for n in names if str(n).strip()]
            if not names:
                continue
            try:
                cur = json.loads(s.char_looks_json or "[]") \
                    if isinstance(s.char_looks_json, str) else (s.char_looks_json or [])
            except Exception:
                cur = []
            cur = [str(x) for x in cur if str(x).strip()]
            # 【#248】不再"已满就跳过"：外观串里没有年龄锚（"50-year-old"）的一律重算。
            # 老数据是 #241 回填的，那时候还没有年龄层，直接跳过会让老陈继续年轻化。
            # 【#359f】以前只在"缺人 / 缺年龄锚"时才重算，于是角色槽位**改版之后**（P23 墨瞳从
            # 白衣魅魔改成鳞甲蛇妖、林尘换了袍子），库里那份拆解快照一直不刷新，
            # 首帧照着旧外观出图——资产板是蛇妖、成片里站着白衣女人。
            # 外观是纯本地拼串（零成本），直接每次都按当前资产重算再比对。
            size = str(getattr(s, "shot_size", "") or "") + \
                str(getattr(s, "framing_start", "") or "")
            wide = any(k in size for k in ("全景", "远景", "wide", "establishing"))
            looks = []
            for n in names:
                c = by_name.get(n)
                if c is None:
                    looks.append("")
                    continue
                try:
                    slots = json.loads(c.prompt_json or "{}")
                except Exception:
                    slots = {}
                looks.append(cbible.bible_looks(cbible.bible_of(slots), wide=wide))
            if json.dumps(looks, ensure_ascii=False) != json.dumps(cur, ensure_ascii=False):
                s.char_looks_json = json.dumps(looks, ensure_ascii=False)
                fixed += 1
        if fixed:
            db.commit()
    except Exception as e:
        print(f"[#243] char_looks 回填失败: {e}", flush=True)
    return fixed


# 【#366】职能占位词：拆解 LLM 常把"反派/男主"这类职能当人名写进镜头名单，
# 而候选确认时人只确认了真名（堕仙/沈砚），于是 preflight 永久卡"角色不在资产库"，
# 整集既不能出图也不能导出——P25 s26 的「反派」就是这么卡住的。
# 处理口径：①角色可自带别名表（`prompt_json.aliases`），别名一律归到真名；
# ②没登记别名的职能词，若全项目只有一个角色的描述/身份里写着这个词，就自动认领并回写别名；
# ③仍认不出来的职能词只警告、不挡路（画不出"反派"这张脸，硬挡只会让人去改数据库）。
CHAR_ROLE_LABELS = {
    "反派", "反派头目", "大反派", "主角", "男主", "女主", "男二", "女二", "男配", "女配",
    "配角", "群演", "路人", "众人", "旁白", "画外音", "未知角色", "面具人",
    # 【#404 Q2 现场】集体名词也是"画不出脸"的一类：拆解把「工作组」写进 characters，
    # 于是资产清单里多出一个叫「工作组」的角色候选（一张立绘、进 IPA 参考池），
    # 而镜头里要的只是"几名穿工装的成员"。按职能占位词处理：本镜警告、不拦整集。
    "工作组", "工作队", "检查组", "施工队", "剧组", "军队", "官兵", "士兵", "士兵们",
    "村民", "村民们", "乡亲", "群众", "群众们", "人群", "工人们", "工友", "伙计们",
    "学生们", "学生", "孩子们", "宾客", "宾客们", "记者", "记者们", "保安", "保镖们",
    "仆人", "仆人们", "侍女", "侍从", "家丁", "护卫", "守卫", "衙役", "族人", "族人们",
}


def _char_aliases(c) -> list[str]:
    """角色别名表（存 prompt_json.aliases，资产页可改）；坏 JSON/缺字段一律当空表。"""
    try:
        pj = json.loads(c.prompt_json or "{}")
    except Exception:
        return []
    if not isinstance(pj, dict):
        return []
    raw = pj.get("aliases") or []
    if isinstance(raw, str):
        raw = [x for x in re.split(r"[,，/、\s]+", raw) if x]
    return [str(x).strip() for x in raw if str(x).strip()]


def _char_blob(c) -> str:
    """角色的全部可读文本，用来判断"这个词是不是在描述这个角色"。"""
    parts = [getattr(c, "name", ""), getattr(c, "description", "") or ""]
    try:
        pj = json.loads(c.prompt_json or "{}")
        if isinstance(pj, dict):
            for k in ("identity", "appearance", "role", "title"):
                v = pj.get(k)
                if isinstance(v, str):
                    parts.append(v)
    except Exception:
        pass
    return " ".join(parts)


def resolve_role_aliases(db, episode_id: int) -> list[str]:
    """把镜头名单里的别名 / 职能占位词归到真名并落库，返回「旧→新」记录。"""
    from ..db import Character, Shot
    shots = db.scalars(select(Shot).where(Shot.episode_id == episode_id)).all()
    if not shots:
        return []
    project_id = shots[0].project_id
    chars = db.scalars(select(Character).where(Character.project_id == project_id)).all()
    if not chars:
        return []
    alias_map = {}
    for c in chars:
        alias_map[c.name] = c.name
        for a in _char_aliases(c):
            alias_map.setdefault(a, c.name)
    changed = []

    def _bind(label: str) -> str | None:
        """职能词自动认领：只有一个角色的描述里出现这个词才算数。"""
        hits = [c for c in chars if label in _char_blob(c)]
        if len(hits) != 1:
            return None
        c = hits[0]
        try:
            pj = json.loads(c.prompt_json or "{}")
            if not isinstance(pj, dict):
                pj = {}
        except Exception:
            pj = {}
        al = pj.get("aliases") or []
        if isinstance(al, str):
            al = [x for x in re.split(r"[,，/、\s]+", al) if x]
        al = [str(x).strip() for x in al if str(x).strip()]
        if label not in al:
            al.append(label)
        pj["aliases"] = al
        c.prompt_json = json.dumps(pj, ensure_ascii=False)
        alias_map[label] = c.name
        print(f"[#366] 职能词「{label}」自动认领到角色「{c.name}」", flush=True)
        return c.name

    for s in shots:
        try:
            names = json.loads(s.characters_json or "[]") \
                if isinstance(s.characters_json, str) else (s.characters_json or [])
        except Exception:
            names = []
        if not names:
            continue
        out, touched = [], False
        for n in names:
            n = str(n).strip()
            if not n:
                continue
            real = alias_map.get(n)
            if real is None and n in CHAR_ROLE_LABELS:
                real = _bind(n)
            if real and real != n:
                changed.append(f"s{s.idx} 「{n}」→「{real}」")
                touched = True
            nm = real or n
            if nm not in out:
                out.append(nm)
        if touched and out != [str(x).strip() for x in names if str(x).strip()]:
            s.characters_json = json.dumps(out, ensure_ascii=False)
    if changed:
        db.commit()
        print(f"[#366] 角色别名归并 {len(changed)} 处", flush=True)
    return sorted(set(changed))


def preflight_episode(db, episode_id: int) -> dict:
    """开跑前体检（#243「资产先行」硬门禁）。

    【为什么要门禁】ArcReel / Toonflow 都把"资产库"放在分镜之前当硬前置；我们的
    拆解却可以早于资产确认，于是"角色行还不存在"这件事一路静默传到最后出图，
    变成 23 镜全部换脸。等到出图才发现，已经烧掉几十分钟 GPU。
    门禁只挡**没有它就必然错**的东西（角色缺资产/缺脸锁），场景锚图与道具板缺了只警告
    ——那两类还有文字兜底，不该拦着整集不跑。

    返回：{"ok": bool, "blockers": [...], "warnings": [...], "looks_filled": n}
    """
    from ..db import Scene
    alias_fixed = resolve_role_aliases(db, episode_id)   # #366 先归并别名，再判定缺资产
    shots = db.scalars(select(Shot).where(Shot.episode_id == episode_id)
                       .order_by(Shot.idx)).all()
    if not shots:
        return {"ok": False, "blockers": ["本集还没有分镜，先拆解"], "warnings": [],
                "looks_filled": 0}
    project_id = shots[0].project_id
    chars = db.scalars(select(Character).where(Character.project_id == project_id)).all()
    by_name = {c.name: c for c in chars}
    scenes = db.scalars(select(Scene).where(Scene.project_id == project_id)).all()
    used_chars, blockers, warnings = set(), [], []
    for a in alias_fixed:
        warnings.append(f"角色别名归并：{a}")
    if alias_fixed:
        chars = db.scalars(select(Character).where(Character.project_id == project_id)).all()
        by_name = {c.name: c for c in chars}
    for s in shots:
        # 【#369】集数卡不是剧作镜头：没有角色/场景/道具，也不该拦整集
        if (getattr(s, "card_kind", "") or "").strip():
            continue
        try:
            names = json.loads(s.characters_json or "[]") \
                if isinstance(s.characters_json, str) else (s.characters_json or [])
        except Exception:
            names = []
        for n in [str(x).strip() for x in names if str(x).strip()]:
            used_chars.add(n)
        sname = str(getattr(s, "scene_name", "") or "").strip()
        if sname and not any((sc.name or "") and ((sc.name in sname) or (sname in sc.name))
                             for sc in scenes):
            warnings.append(f"s{s.idx} 场景「{sname}」不在场景资产库里（只能靠文字兜底）")
    for n in sorted(used_chars):
        c = by_name.get(n)
        if c is None:
            if n in CHAR_ROLE_LABELS:
                # 职能词画不出脸：不挡整集，只提示去资产页把同名别名挂到具体角色
                warnings.append(f"「{n}」是职能占位词、没有对应的角色资产（本镜按「该职能由在场角色承担」出图）")
                continue
            blockers.append(f"角色「{n}」不在资产库里（先确认角色资产再拆解/出图）")
            continue
        face = str(getattr(c, "face_lock_path", "") or "")
        if not face:
            blockers.append(f"角色「{n}」没有脸锁参考图（角色圣经缺图，出图必换脸）")
        elif not Path(face).is_file():
            blockers.append(f"角色「{n}」的脸锁文件不存在：{Path(face).name}")
    chars_filled = backfill_shot_characters(db, episode_id)
    looks_filled = backfill_char_looks(db, episode_id)
    if chars_filled:
        warnings.append(f"已从站位文案回填 {chars_filled} 镜的角色名单（characters 原本为空）")
    if looks_filled:
        warnings.append(f"已从角色圣经回填 {looks_filled} 镜的外观锚词（char_looks 原本为空）")
    return {"ok": not blockers, "blockers": blockers, "warnings": warnings,
            "looks_filled": looks_filled, "characters": sorted(used_chars)}


def refresh_prompts_after_looks(db, episode_id: int) -> int:
    """外观锚回填之后，立刻把本集提示词重算一遍（#402）。

    【现场 Q2 水墨冒烟】`backfill_char_looks` 只写 `char_looks_json`，而 `image_prompt`
    是拆解那一刻拼死的快照字符串，出图读的是快照 —— 回填等于白做。首帧提示词里于是留着
    `girl, simple cotton tunic-style top, warm skin, long,`（发/鞋整段丢失）和
    `elderly woman, loose hemp top-simple dark trousers-worn cloth, short,`，
    还带出 `He He takes a cut paper from his bosom` 这种性别错——禾禾是 14 岁女孩。

    P31 报告第五节第 2 条把这件事记成"回填后必须手动再点一次重建提示词"，
    本轮把它自动化：纯本地拼串（零 LLM、秒级），在出图前跑一次。
    """
    from ..db import Project as _P
    from . import script_service as _ss
    try:
        shots = db.scalars(select(Shot).where(Shot.episode_id == episode_id)).all()
        if not shots:
            return 0
        proj = db.get(_P, shots[0].project_id)
        preset = (getattr(proj, "style_preset", "") or "anime_2d")
        n = _ss.reassemble_episode_prompts(
            db, episode_id, shots[0].project_id, preset,
            bool(getattr(proj, "lifelike", 1)), bool(getattr(proj, "lifelike_full", 0)))
        print(f"[#402] 外观回填后重算提示词：ep{episode_id} {n} 镜", flush=True)
        return n
    except Exception as e:
        print(f"[#402] 重算提示词失败（不影响出图）：{e}", flush=True)
        return 0


async def _apply_frame_locks(db, task, shot, path, params: dict, frame_type: str,
                             *, prog_face: float = 0.86, prog_hand: float = 0.89,
                             prog_face_sub: float = 0.88,
                             prog_hand_sub: float = 0.89) -> tuple:
    """出图之后的两步"原地重绘"：脸区锁脸 → 手部局部重绘。返回 (新路径, meta 或 None)。

    【#429g】为什么抽成函数：这两步原来只写在 `generate_shot_frame` 的**主路径**里，
    QC 不合格换种子重出（`_produce_frame` + `_record_frame`）之后不会再走一遍。
    ep2 整集 smoke 当场抓到后果：6 镜触发修手，其中 4 镜的 `*_handlock.png` 生成之后
    又被 QC 重出的新图覆盖，最终落库的 `first_frame_path` 指向没修手的那张——
    修手的时间与显存全白花，且 meta 里连痕迹都没留下。锁脸有同样的问题（#403 起就有）。

    两步都不抛异常：失败只写 meta，绝不让出图本身失败。
    """
    face_lock_info = None
    if frame_type == "first" and params.get("face_lock"):
        try:
            from .face_lock import lock_frame
            from ..adapters.comfyui_adapter import ComfyUIAdapter
            # 【#429】face_lock_fast 缺省 = 走 4 步蒸馏快档（20 秒/脸，旧 25 步档 152 秒）。
            # 想回成片档：调用方传 face_lock_fast=False。
            _fast = params.get("face_lock_fast")
            update_progress(db, task, prog_face, "脸区锁脸（只重绘脸，不动构图）")
            locked, face_lock_info = await lock_frame(
                db, ComfyUIAdapter(), shot, path,
                denoise=params.get("face_lock_denoise"),
                fast=(True if _fast is None else bool(_fast)),
                on_stage=lambda s: update_progress(db, task, prog_face_sub, s))
            if locked and str(locked) != str(path):
                path = locked
        except Exception as _e:
            face_lock_info = {"error": f"{type(_e).__name__}: {_e}"}
            print(f"[facelock] 跳过：{_e}", flush=True)
    # 【#429e】手部局部重绘：`hand_qc` 报 issues（或 suspect）的手，按手框裁片重画（默认**关**）。
    # 为什么不并进锁脸那条链：手要的是"改结构"（三指→五指），锁脸是"保结构改骨相"，
    # 两者 denoise 与模型档都不同（手走 20 步不挂蒸馏，脸走 4 步快档）。失败只写 meta。
    hand_lock_info = None
    _want_hl = params.get("hand_lock")
    if _want_hl is None:
        try:
            from .. import settings as _S
            _want_hl = bool(_S.get("accel", "hand_lock", False))
        except Exception:
            _want_hl = False
    if frame_type == "first" and _want_hl:
        try:
            from .hand_lock import lock_hands
            from ..adapters.comfyui_adapter import ComfyUIAdapter
            update_progress(db, task, prog_hand, "手部局部重绘（只重画手框，不动构图）")
            _hl, hand_lock_info = await lock_hands(
                ComfyUIAdapter(), path,
                denoise=params.get("hand_lock_denoise"),
                max_hands=int(params.get("hand_lock_max") or 2),
                on_stage=lambda s: update_progress(db, task, prog_hand_sub, s))
            if _hl and str(_hl) != str(path):
                path = _hl
        except Exception as _e:
            hand_lock_info = {"error": f"{type(_e).__name__}: {_e}"}
            print(f"[handlock] 跳过：{_e}", flush=True)
    _fm = {}
    if face_lock_info is not None:
        _fm["face_lock"] = face_lock_info
    if hand_lock_info is not None:
        _fm["hand_lock"] = hand_lock_info
    return path, (_fm or None)


async def generate_shot_frame(db, task, params: dict) -> dict:
    """params: shot_id, frame_type=first|end

    params 里新增两个质检开关（都可省略）：
      qc       默认 True。首帧出完自动用 qwen3-vl:8b 对照镜头卡看一遍（人数/景别/道具/
               伪字/多余元素/动作），结果写回 shots.qc_status/qc_note/qc_json。
      qc_retry 默认 1。不合格自动换种子重跑几次（上限 3）。仍不合格就停下、标红给人。
    """
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    # 【#369】集数卡：卡面由程序绘制（PIL，印刷级中文），禁止任何模型重出——
    # 扩散模型的"顺手重出首帧"会把「第 3 集」糊成一堆伪汉字。
    if (getattr(shot, "card_kind", "") or "").strip():
        raise RuntimeError("这是片头/片尾集数卡：卡面由程序绘制（分镜页「🎬 片头/片尾卡」可重建），不走模型出图")
    project = db.get(Project, shot.project_id)
    frame_type = params.get("frame_type", "first")
    # 【#359f】出图前先按当前资产库刷一遍外观锚：角色槽位改过版（P23 墨瞳从白衣魅魔
    # 改成鳞甲蛇妖）时，库里那份拆解快照不会自己更新，首帧就会照着旧外观出图。
    try:
        if backfill_char_looks(db, shot.episode_id):
            # 【#402】只改库里那份 char_looks 不够：image_prompt 是拆解时的快照，
            # 不重算就还是半截外观。这里顺手把本集提示词就地重组装（零 LLM）。
            refresh_prompts_after_looks(db, shot.episode_id)
            db.expire_all()
            shot = db.get(Shot, params["shot_id"])
    except Exception as e:
        print(f"[#359f] 外观刷新跳过: {e}", flush=True)
    # 【#185】道具定格镜：首帧就是道具静态图（程序画的真中文），不过模型。
    _still = _still_prop_spec(shot) if frame_type == "first" else None
    if _still:
        path = await _still_prop_frame(db, task, shot, project, _still)
    else:
        path = await _produce_frame(db, task, shot, project, frame_type, params)
    # 【#403 方案 A】脸区锁脸 + 【#429e】手部局部重绘：抽到 `_apply_frame_locks`，
    # 因为 QC 换种子重出之后**也要再走一遍**（#429g 修复，见该函数的注释）。
    path, _fm = await _apply_frame_locks(db, task, shot, path, params, frame_type)
    face_lock_info = (_fm or {}).get("face_lock")
    hand_lock_info = (_fm or {}).get("hand_lock")
    update_progress(db, task, 0.9, "写入镜头卡")
    _record_frame(db, shot, frame_type, path, extra_meta=_fm)
    result = {"shot_id": shot.id, "frame_type": frame_type, "path": str(path)}
    if face_lock_info is not None:
        result["face_lock"] = face_lock_info
    if hand_lock_info is not None:
        result["hand_lock"] = hand_lock_info
    if _still:
        # 固定版没有"生成误差"，质检没有意义；直接记 pass 并在页面说明原因
        shot.qc_status = "pass"
        shot.qc_note = "定格镜：直接采用道具静态图（纸面文字来自道具图本身，不经过视频模型），跳过视觉质检"
        db.commit()
        return result

    # —— 首帧视觉质检（2026-12-09 新增）——
    # 提示词调到收益见底后，剩下的错只有"看图"才发现：多一个人、道具没入画、纸上糊伪字、
    # 凭空多一块发光屏幕。交给本地 VL 判，不合格就换种子重跑。
    # 全程不抛异常：质检失败只把 qc_status 记成 error，绝不让出图本身失败。
    if frame_type == "first" and params.get("qc", True):
        try:
            from .frame_qc import qc_frame, qc_summary
            tries = params.get("qc_retry", 1)
            try:
                # 【#325 P18 现场】上限从 3 降到 1。8G 卡上双人镜一次合成 ≈5 分钟，
                # content 类不合格（"VL 把 12 岁看成成年女性""拽住≈拉住"这种措辞差）
                # 换种子重掷**根本修不好**：S1 实测连跑 4 轮、白烧 20 分钟仍 fail。
                # 重掷只对偶发构图崩坏有意义，content 类判红留给人看更快。
                tries = max(0, min(1, int(tries)))
            except Exception:
                tries = 1
            for attempt in range(tries + 1):
                update_progress(db, task, 0.94, "首帧质检（视觉模型对照镜头卡）")
                res = await qc_frame(db, shot, str(path))
                shot.qc_status = (res.get("verdict") or "error")[:12]
                shot.qc_note = qc_summary(res)
                shot.qc_json = json.dumps(res, ensure_ascii=False)
                db.commit()
                result["qc"] = res
                if res.get("verdict") != "fail" or attempt >= tries:
                    break
                # 【#229】"道具像海报"这种错换种子重掷没用——它是机位/体块定死的。
                # 正确做法是退回去把道具体块按画幅占比调小、重渲 previz，再出图。
                # 【#241】把"一律换种子"升级成"按分类定点修"（DramaAgent 的思路）：
                # 每一类失败对应一个**不同的**旋钮，换种子只对"偶发构图崩坏"有用。
                repair = list(res.get("repair") or [])
                if "prop_rescale" in repair and not params.get("prop_scale_fixed"):
                    try:
                        # 这里必须就地 import：`from . import blender_previz` 原本只写在
                        # generate_previz3d 函数体里，QC 这个分支引用到的是一个未定义名，
                        # NameError 又被下面的 except 吞成一行"[qc] 比例回退失败"，
                        # 等于「道具比例失真 → 缩体块重渲」这条定点修复从来跑不到。
                        from . import blender_previz
                        _old = blender_previz.prop_cover()
                        blender_previz.set_prop_cover(round(_old * 0.72, 3))
                        update_progress(db, task, 0.95,
                                        f"道具比例失真，缩体块重渲 previz（占比 {_old:.2f}→{_old * 0.72:.2f}）")
                        try:
                            await generate_previz3d(db, task, {"shot_id": shot.id, "overrides": []})
                        finally:
                            blender_previz.set_prop_cover(_old)
                        p3 = dict(params)
                        p3["prop_scale_fixed"] = True
                        path = await _produce_frame(db, task, shot, project, frame_type, p3)
                        # 【#429g】重出后必须重上锁脸/修手，否则修手白做（见 _apply_frame_locks）
                        path, _fm3 = await _apply_frame_locks(
                            db, task, shot, path, params, frame_type,
                            prog_face=0.951, prog_hand=0.952,
                            prog_face_sub=0.953, prog_hand_sub=0.954)
                        _record_frame(db, shot, frame_type, path, extra_meta=_fm3)
                        result["path"] = str(path)
                        result["prop_scale_fixed"] = True
                        continue
                    except Exception as _e:
                        print(f"[qc] 比例回退失败：{_e}", flush=True)
                p2 = dict(params)
                p2.pop("seed", None)          # 换一颗种子重掷，别再掷出同一张
                p2["fixed_seed"] = False
                acts: list[str] = []
                if "identity_boost" in repair:
                    # 脸不像：参考图只留人脸 + 身份句顶前，这一档**不能**靠换种子
                    p2["identity_boost"] = True
                    acts.append("身份加强")
                if "neg_boost" in repair:
                    p2["neg_boost"] = True
                    acts.append("结构负面")
                if "prop_boost" in repair:
                    # 【#247】道具没入画：点名 + 手里/画面内硬约束，光加负面永远掷不出来
                    p2["prop_boost"] = True
                    acts.append("道具点名入画")
                if "people_boost" in repair:
                    p2["people_boost"] = True
                    p2["identity_boost"] = True
                    acts.append("全员入画")
                if "framing_boost" in repair:
                    p2["framing_boost"] = True
                    acts.append("构图重插")
                if "panel" in repair:
                    # 【#303】分格拼版：主修法是换种子（版式退化是随机事件），
                    # 同时把反拼版负面再加一档——P14 s5 实测负向里已有 panel 词仍出了 3 格。
                    p2["neg_boost"] = True
                    acts.append("换种子+反拼版负面")
                if "text_route" in repair:
                    # 伪字/字不清：有纸面合成目标就转"空手 + 程序贴字"，否则只压伪字
                    _pt = None
                    try:
                        _pt = paper_target(db, shot)
                    except Exception:
                        _pt = None
                    if _pt:
                        p2["prop_blank"] = True
                        acts.append("转纸面合成")
                    else:
                        p2["neg_boost"] = True
                        acts.append("压伪字")
                update_progress(db, task, 0.95,
                                f"不合格 → 定点修复（{'/'.join(acts) or '换种子'}），"
                                f"第 {attempt + 1}/{tries} 次：{(res.get('note') or '')[:36]}")
                path = await _produce_frame(db, task, shot, project, frame_type, p2)
                # 【#429g】换种子重出的新图同样要上锁脸/修手。原来这一行后面直接
                # `_record_frame`，于是前面几步花的钱全被这次重出冲掉——ep2 smoke 里
                # 6 镜触发修手、4 镜最终落库的却是没修手的那张。
                path, _fm2 = await _apply_frame_locks(
                    db, task, shot, path, params, frame_type,
                    prog_face=0.955, prog_hand=0.956,
                    prog_face_sub=0.957, prog_hand_sub=0.958)
                _record_frame(db, shot, frame_type, path, extra_meta=_fm2)
                result["path"] = str(path)
                result["qc_retry"] = attempt + 1
                result["repair"] = acts or ["seed"]
        except Exception as e:
            print(f"[qc] skip: {e}")
            result["qc"] = {"verdict": "error", "note": f"质检异常：{e}"}

    # —— 候选制（#245，借鉴 Plotloom 的 candidates/ → selected.*）——
    # 一镜出 N 张（不同种子），逐张质检，按分数排序，最高分自动当选并写回镜头卡，
    # 其余候选留在 `shots.candidates_json` 里等人一眼挑定（"AI 判 pass"永远不如"人看一眼"）。
    # 默认 N=1（不额外烧算力），需要时显式传 candidates=2/3。
    try:
        _n_cand = max(1, min(4, int(params.get("candidates") or 1)))
    except Exception:
        _n_cand = 1
    if frame_type == "first" and _n_cand > 1 and not _still:
        try:
            from .frame_qc import qc_frame as _qc_again
            cands: list[dict] = []

            def _rec(p, r, sel=False, locked=False):
                return {"path": str(p), "score": int((r or {}).get("score") or 0),
                        "verdict": (r or {}).get("verdict") or "error",
                        "note": (r or {}).get("note") or "", "selected": sel,
                        "_res": r, "_locked": locked}

            # 第 1 张走的是主路径，已经过 _apply_frame_locks（锁脸 + 修手）
            cands.append(_rec(path, result.get("qc"), True, locked=True))
            for k in range(2, _n_cand + 1):
                update_progress(db, task, 0.96, f"候选 {k}/{_n_cand}（换种子重出，逐张质检）")
                pk = dict(params)
                pk.pop("seed", None)
                pk["fixed_seed"] = False
                pk["qc_retry"] = 0
                pk.pop("candidates", None)
                _p = await _produce_frame(db, task, shot, project, frame_type, pk)
                _record_frame(db, shot, frame_type, _p)
                _r = await _qc_again(db, shot, str(_p))
                cands.append(_rec(_p, _r, False))
            best = max(cands, key=lambda c: (c["score"], c["verdict"] == "pass"))
            # 【#429h】候选 2..N 是裸图（逐张上锁会 N 倍成本），所以当选中的是裸图时，
            # 只对**选中的这一张**补一次锁脸/修手，再重新质检一次。
            # 不这么做的话最终落库的是没修手的图——#429g 修掉的那个病在这里同样存在。
            # 已知偏差：候选分数仍是在裸图上打的，上锁后可能变（所以补一次 qc 并覆盖分数）；
            # 要让 N 张分数完全可比就得多付 N-1 次上锁，不值得。
            if not best.get("_locked"):
                update_progress(db, task, 0.962,
                                f"选中候选补锁（锁脸 + 修手）→ 重新质检")
                _bp, _fm4 = await _apply_frame_locks(
                    db, task, shot, Path(best["path"]), params, frame_type,
                    prog_face=0.965, prog_hand=0.968,
                    prog_face_sub=0.970, prog_hand_sub=0.972)
                best["path"] = str(_bp)
                _record_frame(db, shot, frame_type, _bp, extra_meta=_fm4)
                try:
                    _r4 = await _qc_again(db, shot, str(_bp))
                    if _r4:
                        best["score_bare"] = best["score"]
                        best["score"] = int((_r4 or {}).get("score") or 0)
                        best["verdict"] = (_r4 or {}).get("verdict") or "error"
                        best["note"] = (_r4 or {}).get("note") or ""
                        best["_res"] = _r4
                        best["qc_after_lock"] = True
                except Exception as _e4:
                    print(f"[#429h] 补锁后复检失败（保留原分数）：{_e4}", flush=True)
            for c in cands:
                c["selected"] = (c["path"] == best["path"])
            shot.candidates_json = json.dumps(
                [{kk: vv for kk, vv in c.items() if kk not in ("_res", "_locked")} for c in cands],
                ensure_ascii=False)
            shot.first_frame_path = best["path"]
            shot.qc_status = (best["verdict"] or "error")[:12]
            shot.qc_note = (best["note"] or "")[:400]
            if best.get("_res"):
                shot.qc_json = json.dumps(best["_res"], ensure_ascii=False)
            db.commit()
            result["path"] = best["path"]
            result["candidates"] = len(cands)
            result["qc"] = best.get("_res") or result.get("qc")
            update_progress(db, task, 0.98,
                            f"候选 {len(cands)} 张，选中 {best['score']} 分那张")
        except Exception as _e:
            print(f"[#245] 候选制失败（保留首张，不影响出图）：{_e}", flush=True)
    return result


def _previz_assets(db, shot_id: int, project_id: int | None = None) -> list[AssetImage]:
    q = select(AssetImage).where(AssetImage.kind == "previz3d")
    if project_id is not None:
        q = q.where(AssetImage.project_id == project_id)
    rows = db.scalars(q.order_by(AssetImage.id.desc())).all()
    out = []
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        if meta.get("shot_id") == shot_id:
            out.append(r)
    return out


def _previz_mesh_assets(db, shot_id: int, project_id: int | None = None) -> list[AssetImage]:
    q = select(AssetImage).where(AssetImage.kind == "previz_mesh")
    if project_id is not None:
        q = q.where(AssetImage.project_id == project_id)
    rows = db.scalars(q.order_by(AssetImage.id.desc())).all()
    out = []
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        if meta.get("shot_id") == shot_id:
            out.append(r)
    return out


def latest_previz_mesh(db, shot_id: int) -> AssetImage | None:
    """本镜最新的 previz 场景 GLB（画布 3D 环绕视口读它）。"""
    shot = db.get(Shot, shot_id)
    for r in _previz_mesh_assets(db, shot_id, getattr(shot, "project_id", None)):
        if r.file_path and Path(r.file_path).is_file():
            return r
    return None


def latest_previz3d(db, shot_id: int) -> AssetImage | None:
    shot = db.get(Shot, shot_id)
    for r in _previz_assets(db, shot_id, getattr(shot, "project_id", None)):
        if Path(r.file_path).is_file():
            return r
    return None


def previz3d_index(db, episode_id: int) -> list[dict]:
    """整集 Blender previz 索引：shot_id → 最新一张。"""
    from ..db import Episode
    ep = db.get(Episode, episode_id)
    if not ep:
        return []
    rows = db.scalars(select(AssetImage).where(
        AssetImage.project_id == ep.project_id,
        AssetImage.kind == "previz3d").order_by(AssetImage.id.desc())).all()
    latest: dict[int, dict] = {}
    for r in rows:
        try:
            meta = json.loads(r.meta_json or "{}")
        except Exception:
            meta = {}
        sid = meta.get("shot_id")
        if not sid or sid in latest or not Path(r.file_path).is_file():
            continue
        if meta.get("episode_id") not in (None, episode_id):
            continue
        latest[sid] = {"shot_id": sid, "asset_id": r.id,
                       "glb": meta.get("glb") or None,
                       "created_at": r.created_at.isoformat() if getattr(r, "created_at", None) else None}
    # 补 has_mesh：同一镜有没有导出的场景 GLB（3D 视口能不能开）
    for sid, it in latest.items():
        it["has_mesh"] = bool(latest_previz_mesh(db, sid))
    return list(latest.values())


_PREVIZ_SIZE = {
    "9:16": (544, 960), "16:9": (960, 544), "1:1": (768, 768),
    "3:4": (720, 960), "4:3": (960, 720), "21:9": (1120, 480),
}


async def generate_previz3d(db, task, params: dict) -> dict:
    """真几何 previz：Blender 按镜头卡参数搭空间 + 摆人形，渲体块图并导 GLB。

    **不需要首帧** —— 从镜头字段（景别/机位角/blocking/场景名）凭空搭出来，
    所以可以在出首帧之前就用它验"这个机位装不装得下这两个人"。
    同一次 Blender 调用顺带导出场景 GLB，画布的 3D 环绕视口直接读它
    （替代原来"2D 白模 → Hunyuan3D 单图重建"那条通道）。
    """
    from . import blender_previz
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    project = db.get(Project, shot.project_id)
    exe = blender_previz.blender_exe()
    if not exe:
        raise RuntimeError("没找到 blender.exe：请在后台设置 server.blender_exe，"
                           "或把 Blender 解压到 D:\\WFMJ\\tools\\")
    w, h = _PREVIZ_SIZE.get((getattr(project, "aspect_ratio", "") or "9:16").strip(), (544, 960))
    out_dir = ASSETS_ROOT / str(shot.project_id) / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    # 版本号自增，不覆盖上一版（与首帧/视频的 _00001_ 命名习惯一致）
    n = len(list(out_dir.glob(f"p{shot.project_id}_s{shot.idx}_previz_*.png"))) + 1
    out_path = out_dir / f"p{shot.project_id}_s{shot.idx}_previz_{n:05d}_.png"
    glb_path = out_path.with_suffix(".glb")

    update_progress(db, task, 0.15, f"Blender 搭景（{getattr(shot, 'shot_size', '') or '中景'}）")
    bodies = previz_bodies(db, shot)
    # 视口里手工调的"整人转向 / 站位偏移"：params 里带 overrides 就按它覆盖自动推断，
    # 渲出来的图和 GLB 就跟视口里看到的一致（"应用"按钮走的就是这条）。
    _ov = params.get("overrides") or []
    # 【2026-12-12】Blender 偶发 0xC0000005（TBBmalloc/ucrtbase）——崩在"渲完图、导 GLB 之前"
    # 就会只留一张 PNG、任务仍报 done，视口拿到的是旧 GLB，用户以为自己调的姿态没生效。
    # 这里按"GLB 在不在"判成败并自动重掷，最多 3 次；仍失败且调用方要求必须有网格
    # （应用按钮）就直接报错，不再静默交半成品。
    _tries = max(1, min(4, int(params.get("mesh_retry") or 3)))
    out = None
    for _i in range(_tries):
        if _i:
            n += 1
            out_path = out_dir / f"p{shot.project_id}_s{shot.idx}_previz_{n:05d}_.png"
            glb_path = out_path.with_suffix(".glb")
            update_progress(db, task, 0.2 + 0.05 * _i,
                            f"Blender 崩了（第 {_i} 次重试，常见于 TBBmalloc 冲突）")
            print(f"[previz] s{shot.idx} 第 {_i + 1} 次重试：GLB 没出来", flush=True)
        out = Path(await asyncio.to_thread(
            blender_previz.render_previz, shot, str(out_path), w, h,
            glb=str(glb_path), bodies=bodies, overrides=_ov))
        if out.is_file() and glb_path.is_file() and glb_path.stat().st_size > 1024:
            break
    if not out.is_file():
        raise RuntimeError("Blender 没有输出图片")
    if not (glb_path.is_file() and glb_path.stat().st_size > 1024):
        _msg = (f"Blender 渲出了图但没导出场景 GLB（进程崩溃，已重试 {_tries} 次）。"
                "3D 视口拿不到新网格，请再点一次重出/应用")
        if params.get("require_mesh"):
            raise RuntimeError(_msg)
        print(f"[previz] {_msg}", flush=True)
    side = {}
    side_f = out.with_suffix(".json")
    if side_f.is_file():
        try:
            side = json.loads(side_f.read_text(encoding="utf-8"))
        except Exception:
            side = {}
    update_progress(db, task, 0.9, "写入 previz 资产")
    img = AssetImage(project_id=shot.project_id, kind="previz3d",
                     file_path=str(out),
                     prompt=(getattr(shot, "blocking", "") or "")[:400],
                     meta_json=json.dumps({"shot_id": shot.id, "shot_idx": shot.idx,
                                           "episode_id": params.get("episode_id"),
                                           "camera": side, "previz": True,
                                           "overrides": _ov,
                                           "glb": str(glb_path) if glb_path.is_file() else ""},
                                          ensure_ascii=False))
    db.add(img)
    db.commit()
    db.refresh(img)
    # GLB 单独登记成 previz_mesh：3D 视口按 asset 取文件，跟图片资产解耦
    # （图片会被"看大图"用，GLB 是给 mesh 视口和下载用的）。
    mesh_id = None
    if glb_path.is_file() and glb_path.stat().st_size > 1024:
        try:
            m = AssetImage(project_id=shot.project_id, kind="previz_mesh",
                           file_path=str(glb_path),
                           prompt=f"previz s{shot.idx}",
                           meta_json=json.dumps({"shot_id": shot.id, "shot_idx": shot.idx,
                                                 "episode_id": params.get("episode_id"),
                                                 "bytes": glb_path.stat().st_size,
                                                 # 多角色 previz：视口按这份名单建"带名字的标签 +
                                                 # 逐人姿势/站位"，名字与 pose 是 Blender 摆人时
                                                 # 用的同一份，两边不会对不上。
                                                 "people": side.get("people") or [],
                                                 # 机位：视口开局就按这张图用的相机摆镜头，
                                                 # 否则 2D previz 是"从车头沿过道看"，3D 一开却是
                                                 # 默认三分之四环绕——同一镜的两个视图对不上。
                                                 "camera": side.get("camera"),
                                                 "aim": side.get("aim"),
                                                 "lens_mm": side.get("lens_mm"),
                                                 "size": [w, h],
                                                 "previz": True}, ensure_ascii=False))
            db.add(m)
            db.commit()
            db.refresh(m)
            mesh_id = m.id
        except Exception:
            db.rollback()
            mesh_id = None
    return {"asset_id": img.id, "mesh_asset_id": mesh_id, "shot_id": shot.id,
            "path": str(out), "glb": str(glb_path) if mesh_id else None,
            "size": [w, h], "camera": side}


def previz_bodies(db, shot) -> dict[str, str]:
    """镜头里的角色名 → 该角色的人体/着衣 GLB，供 Blender previz 摆真人。

    优先着衣（有袖子领子，量特写肩线最准），没有着衣就退素体；都没有就留空，
    Blender 端自动退回圆柱+球体替身——previz 绝不能因为缺资产而渲不出来。
    """
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")
                 if str(x).strip()]
    except Exception:
        names = []
    if not names:
        return {}
    rows = db.execute(select(Character).where(
        Character.project_id == shot.project_id)).scalars().all()
    by_name = {c.name: c for c in rows}
    out: dict[str, str] = {}
    for nm in names:
        c = by_name.get(nm)
        if not c:
            continue
        row = latest_character_layered_mesh(db, c.id) or latest_character_mpfb_body(db, c.id)
        p = str(getattr(row, "file_path", "") or "") if row else ""
        if p and Path(p).is_file():
            out[nm] = p
    return out


def shot_rig(shot) -> dict:
    """读镜头上的线控 spec（没有就返回 None，前端据此显示"未设置"）。"""
    raw = getattr(shot, "camera_rig_json", "") or ""
    if not raw.strip():
        return None
    try:
        d = json.loads(raw)
    except Exception:
        return None
    return d if isinstance(d, dict) and d else None


async def generate_camera_rig(db, task, params: dict) -> dict:
    """线控运镜预览片：按镜头上的 spec 渲一条 Blender 动画（不花一分钱云端算力）。

    为什么不直接出视频：视频按秒计费、一镜几分钟，而"这个机位走到那个落点会不会
    把人切出画"在灰模里 40 秒就能看清。预览片是给导演看走位的，不是给观众看的。
    """
    from . import camera_rig
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    rig = shot_rig(shot)
    if not rig:
        raise RuntimeError("本镜还没有线控运镜参数：先在导演台「线控运镜」里选一个预设并保存")
    project = db.get(Project, shot.project_id)
    w, h = _PREVIZ_SIZE.get((getattr(project, "aspect_ratio", "") or "9:16").strip(), (544, 960))
    out_dir = ASSETS_ROOT / str(shot.project_id) / "rigs"
    out_dir.mkdir(parents=True, exist_ok=True)
    n = len(list(out_dir.glob(f"p{shot.project_id}_s{shot.idx}_rig_*.mp4"))) + 1
    out_path = out_dir / f"p{shot.project_id}_s{shot.idx}_rig_{n:05d}_.mp4"

    update_progress(db, task, 0.1,
                    f"线控运镜 {rig.get('preset', '')} · {rig.get('duration', 0)}s")
    bodies = previz_bodies(db, shot)
    got = await asyncio.to_thread(camera_rig.render_preview, shot, rig, out_path, w, h,
                                  bodies=bodies)
    if not Path(got).is_file():
        raise RuntimeError("Blender 没有输出预览片")
    shot.camera_rig_video = str(got)
    db.commit()
    return {"shot_id": shot.id, "path": str(got), "duration": rig.get("duration"),
            "size": [w, h], "preset": rig.get("preset", ""),
            "bytes": Path(got).stat().st_size}


_U2NET_SESSION = None


def _u2net_mask(im):
    """u2net 人体抠图 → L 蒙版。CPU onnxruntime，320x320 一次约 100ms。"""
    global _U2NET_SESSION
    import numpy as np
    from PIL import Image, ImageFilter
    import onnxruntime as ort
    model = BASE_DIR / "models" / "u2net.onnx"
    if not model.is_file():
        return None
    if _U2NET_SESSION is None:
        _U2NET_SESSION = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
    sess = _U2NET_SESSION
    src = im.convert("RGB")
    small = src.resize((320, 320), Image.BILINEAR)
    arr = np.asarray(small, dtype=np.float32) / 255.0
    arr = (arr - np.array([0.485, 0.456, 0.406], dtype=np.float32)) / np.array([0.229, 0.224, 0.225], dtype=np.float32)
    arr = np.transpose(arr, (2, 0, 1))[None, ...]
    out = sess.run(None, {sess.get_inputs()[0].name: arr})[0]
    pred = np.squeeze(out)
    pred = (pred - pred.min()) / max(1e-6, float(pred.max() - pred.min()))
    alpha = Image.fromarray((pred * 255).astype(np.uint8)).resize(src.size, Image.BILINEAR)
    alpha = alpha.filter(ImageFilter.GaussianBlur(1.6))
    alpha = alpha.point(lambda v: 255 if v > 105 else 0)
    if alpha.getbbox() is None:
        return None
    return alpha
def _glb_stats(path: Path) -> dict:
    """读 GLB 头 + JSON chunk，给前端报面数/顶点数（不引第三方库）。"""
    import struct
    try:
        data = path.read_bytes()
        if len(data) < 20 or data[:4] != b"glTF":
            return {"faces": None, "vertices": None}
        _magic, _ver, _len = struct.unpack("<III", data[:12])
        off = 12
        doc = {}
        while off + 8 <= len(data):
            clen, ctype = struct.unpack("<II", data[off:off + 8])
            chunk = data[off + 8: off + 8 + clen]
            if ctype == 0x4E4F534A:   # JSON
                doc = json.loads(chunk.decode("utf-8"))
                break
            off += 8 + clen
        meshes = doc.get("meshes") or []
        verts = 0
        faces = 0
        for m in meshes:
            for prim in (m.get("primitives") or []):
                attrs = prim.get("attributes") or {}
                if "POSITION" in attrs:
                    verts += int((doc.get("accessors") or [{}])[attrs["POSITION"]].get("count") or 0)
                if "indices" in prim:
                    faces += int((doc.get("accessors") or [{}])[prim["indices"]].get("count") or 0) // 3
                elif "POSITION" in attrs:
                    faces += int((doc.get("accessors") or [{}])[attrs["POSITION"]].get("count") or 0) // 3
        return {"faces": faces, "vertices": verts, "mesh_count": len(meshes),
                "bytes": len(data)}
    except Exception:
        return {"faces": None, "vertices": None}


def _decimate_glb(path: Path, target_faces: int = 120000) -> dict:
    """把 Hunyuan3D 的 80 万面网格减到 previz 够用的 12 万面。

    原版 GLB 约 15MB / 87 万三角面，浏览器能开但没必要：白模只看体块。
    trimesh + fast_simplification 二次误差减面，1 秒内完成，失败就保留原网格。
    """
    try:
        import trimesh
        m = trimesh.load(str(path), force="mesh")
        faces = len(m.faces) if hasattr(m, "faces") else 0
        # 单次 QED 在多连通/边界多的体块上可能只降到一半，迭代到接近目标
        for _ in range(3):
            if not faces or faces <= target_faces * 1.05:
                break
            m = m.simplify_quadric_decimation(face_count=int(target_faces))
            faces = len(m.faces) if hasattr(m, "faces") else 0
        m.export(str(path))
    except Exception:
        pass
    return _glb_stats(path)
# 人物设计板版式（提示词固定）：中上一条「正 / 侧 / 背」三视图，左服装分层、右随身
# 道具、正下方面部特写、最底一排表情头。
_DESIGN_TRI_BAND = (0.275, 0.045, 0.685, 0.395)


def _design_front_fullbody(im, band=_DESIGN_TRI_BAND, split_third=True):
    """从角色设定图裁出「三视图正面整身」，取不到返回 None。

    在这之前这里固定裁中列（0.29..0.74 × 0.005..0.985）——那是给旧版「左面部特写 +
    右三视图」横幅写的坐标。版式改成人物设计板之后，整条中列从上到下依次是三视图侧面、
    面部特写、一个表情头，喂给 Hunyuan3D 自然只重建出一颗头肩：陈默那版「全身白模」
    实测就是半身，根因在这里。

    【#316】21:9 版式（2520×1080）里正面整身是**独立的一格**，不再是从三格带里切第一格，
    所以 `split_third=False` 时按整段裁（band 直接就是那一格）。
    """
    import numpy as np

    w, h = im.size
    x0, y0 = int(band[0] * w), int(band[1] * h)
    x1, y1 = int(band[2] * w), int(band[3] * h)
    if x1 - x0 < 32 or y1 - y0 < 32:
        return None
    region = im.crop((x0, y0, x1, y1))
    gray = np.array(region.convert("L"))
    cw = region.width // 3 if split_third else region.width   # 三格等分，第一格是正面
    cell = gray[:, 0:cw] < 170                 # 只认描边与深色服装；浅灰底/米色纸底不算

    rows = cell.sum(axis=1) >= 1
    segs, start = [], None
    for y in range(len(rows)):
        if rows[y] and start is None:
            start = y
        elif not rows[y] and start is not None:
            segs.append([start, y - 1])
            start = None
    if start is not None:
        segs.append([start, len(rows) - 1])
    if not segs:
        return None
    merged = [segs[0]]
    for s in segs[1:]:
        if s[0] - merged[-1][1] <= 25:          # 白衬衫会把行切成数段，gap 内先合并
            merged[-1][1] = s[1]
        else:
            merged.append(s)
    # 取最高的一整段＝人物本体，下面「正面」那行标签自然被隔开
    top, bot = max(merged, key=lambda r: r[1] - r[0])
    if bot - top < region.height * 0.30:
        return None

    cols = np.where(cell[top:bot + 1, :].sum(axis=0) >= 1)[0]
    if not len(cols):
        return None
    left, right = int(cols[0]), int(cols[-1])
    pad_x = max(3, int((right - left) * 0.08))
    pad_y = max(3, int((bot - top) * 0.02))
    box = (x0 + max(0, left - pad_x), y0 + max(0, top - pad_y),
           x0 + min(cw, right + pad_x), y0 + min(region.height, bot + pad_y))
    return im.crop(box)


def _design_body_source(im, character):
    """白模 / 素体的重建输入：三视图正面整身优先，取不到退回旧中列裁切（不退化）。"""
    if (character.portrait_mode or "sheet") != "sheet":
        return im
    w, h = im.size
    # 【#316】21:9 三视图（2520×1080，宽高比 2.33）自成新版式：正面格是一整格，
    # 按导出的 band 直接裁，不再做三格等分。判据用宽高比而不是 meta，是因为
    # 老资产（1480×1250 / 1152×992）都远低于 2.0，不会被误判。
    if h and (w / h) >= 2.0:
        try:
            from .asset_service import TURN21_FRONT_BAND as _b
        except Exception:
            _b = (0.275, 0.0963, 0.5087, 0.9148)
        front = _design_front_fullbody(im, band=_b, split_third=False)
        if front is not None and front.height >= 96 and front.width >= 48:
            return front
    front = _design_front_fullbody(im)
    if front is not None and front.height >= 96 and front.width >= 48:
        return front
    return im.crop((int(w * 0.29), int(h * 0.005), int(w * 0.74), int(h * 0.985)))


async def generate_character_white_mesh(db, task, params: dict) -> dict:
    """角色级全身 3D 白模：从角色设计板中间那一整身重建，不依赖某个镜头。

    为什么用角色板：镜头近景只能重建到画面里有的部分（s1 就只有一个头）。角色板
    中间本来就是完整全身（头/躯干/裙/腿/鞋），u2net 去掉纸纹背景后，Hunyuan3D
    能一次重建出可环绕的全身体块，这才是 Blender 那种角色白模。
    """
    from PIL import Image

    cid = int(params["character_id"])
    character = db.get(Character, cid)
    if not character:
        raise RuntimeError("角色不存在")
    rows = [i for i in db.scalars(
        select(AssetImage).where(AssetImage.project_id == character.project_id,
                                 AssetImage.kind == "base_look").order_by(AssetImage.id.desc())).all()
        if json.loads(i.meta_json or "{}").get("entity_type") == "character"
        and json.loads(i.meta_json or "{}").get("entity_id") == cid]
    if not rows:
        raise RuntimeError("该角色还没有设计图：先渲染一张角色设计图再做全身白模")
    src = rows[0].file_path
    if not Path(src).is_file():
        raise RuntimeError("角色设计图文件丢失，请重新渲染")

    update_progress(db, task, 0.08, "从设计板裁出三视图正面整身、去纸纹背景")
    with Image.open(src) as im0:
        im = _design_body_source(im0.convert("RGB"), character)
        alpha = _u2net_mask(im)
        if alpha is not None:
            white = Image.new("RGB", im.size, (255, 255, 255))
            white.paste(im, mask=alpha)
            im = white
        g = im.convert("L")
        bbox = g.point(lambda v: 255 if v < 250 else 0).getbbox()
        if bbox:
            pad = int(max(bbox[2] - bbox[0], bbox[3] - bbox[1]) * 0.04)
            im = im.crop((max(0, bbox[0] - pad), max(0, bbox[1] - pad),
                          min(im.width, bbox[2] + pad), min(im.height, bbox[3] + pad)))
        side = max(im.size)
        canvas = Image.new("RGB", (side, side), (255, 255, 255))
        canvas.paste(im, ((side - im.width) // 2, (side - im.height) // 2))
        out_dir = ASSETS_ROOT / str(character.project_id) / "shots"
        out_dir.mkdir(parents=True, exist_ok=True)
        mesh_src = out_dir / f"p{character.project_id}_c{cid}_mesh_in_{random.randint(0, 99999):05d}_.png"
        canvas.save(mesh_src)

    comfy = ComfyUIAdapter()
    update_progress(db, task, 0.18, "上传整身重建底图")
    img_name = await comfy.upload_image(mesh_src)
    wf = comfy.load_template("hunyuan3d_shape.json")
    res = int(params.get("resolution") or 3072)
    octree = int(params.get("octree") or 256)
    prefix = f"drama_studio/p{character.project_id}_c{cid}_mesh"
    wf = comfy.apply_overrides(wf, {
        "ImageOnlyCheckpointLoader.ckpt_name": "hunyuan3d-dit-v2_fp16.safetensors",
        "LoadImage.image": img_name,
        "KSampler.seed": random.randint(0, 2**31 - 1),
        "KSampler.steps": int(params.get("steps") or 20),
        "KSampler.cfg": float(params.get("cfg") or 8.0),
        "EmptyLatentHunyuan3Dv2.resolution": res,
        "VAEDecodeHunyuan3D.octree_resolution": octree,
        "VoxelToMesh.threshold": float(params.get("threshold") or 0.6),
        "SaveGLB.filename_prefix": prefix,
    })
    update_progress(db, task, 0.3, f"Hunyuan3D 全身重建（{res} / octree {octree}）")
    out = await comfy.run(wf, filename_prefix=prefix,
                          save_root=ASSETS_ROOT / str(character.project_id) / "shots",
                          timeout=2400)
    await comfy.free_memory()
    glbs = [p for p in out if p.suffix.lower() == ".glb"]
    if not glbs:
        raise ComfyUIError("3D 重建没有返回 GLB")
    glb = glbs[0]
    if glb.stat().st_size < 1024:
        raise ComfyUIError(f"GLB 过小（{glb.stat().st_size}B），重建可能失败")
    update_progress(db, task, 0.86, "网格减面（保留全身体块）")
    stats = _decimate_glb(glb, int(params.get("max_faces") or 120000))
    update_progress(db, task, 0.92, "写入角色 3D 白模资产")
    meta = {"entity_type": "character", "entity_id": cid,
            "character_name": character.name, "source_design": src,
            "white_mesh": True, "character_mesh": True,
            "resolution": res, "octree": octree, "thumbnail": src}
    meta.update(stats)
    row = AssetImage(project_id=character.project_id, kind="white_mesh",
                     file_path=str(glb), prompt="hunyuan3d v2 character full-body mesh, untextured",
                     meta_json=json.dumps(meta, ensure_ascii=False))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"asset_id": row.id, "character_id": cid, "path": str(glb),
            "faces": stats.get("faces"), "vertices": stats.get("vertices")}


def _char_mesh_rows(db, cid: int):
    """角色白模候选：#187 按角色所属项目收口，避免 id 复用后取到别项目同号角色的网格。"""
    q = select(AssetImage).where(AssetImage.kind == "white_mesh")
    ch = db.get(Character, cid)
    if ch is not None:
        q = q.where(AssetImage.project_id == ch.project_id)
    return db.scalars(q.order_by(AssetImage.id.desc())).all()


def latest_character_white_mesh(db, cid: int) -> AssetImage | None:
    rows = _char_mesh_rows(db, cid)
    for r in rows:
        meta = json.loads(r.meta_json or "{}")
        if (meta.get("entity_type") == "character" and meta.get("entity_id") == cid
                and not meta.get("body_base") and not meta.get("blender_rigged")):
            return r
    return None


def latest_character_body_base(db, cid: int) -> AssetImage | None:
    """【已下线】SAM3D 人体素体。

    SAM3D 单图人体重建通道按用户口径彻底下线，素体一律由 MPFB 参数化人体提供
    （`latest_character_mpfb_body`）。这里保留一个永远返回 None 的桩：
    老项目历史资产里还挂着 `body_base: true` 的记录，浏览器书签 / 旧缓存的前端
    还会请求这条数据，返回 None 让前端走"没有"分支，比 404 干净，也比删掉引用炸掉旧页面好。
    """
    return None


def latest_character_layered_mesh(db, cid: int) -> AssetImage | None:
    rows = _char_mesh_rows(db, cid)
    for r in rows:
        meta = json.loads(r.meta_json or "{}")
        if (meta.get("entity_type") == "character" and meta.get("entity_id") == cid
                and meta.get("layered_mesh")):
            return r
    return None


# 【已下线】SAM3D 人体素体 —— 用户口径：SAM3D 通道彻底下线，素体一律走 MPFB。
# 老代码在这里做「设计图正面整身 → U2Net 去背 → sam3d_body.json 单图人体重建 →
# 3.6 万面 MHR 网格」。问题有三：
#   1) 输出是开口壳体，没有手指拓扑，手部只能靠离线 *_preposed.glb 补救；
#   2) 与 MPFB 人体并存在资产库里，两套素体坐标/骨架不同（Y-up / 1.662m vs 1.72m），
#      衣层、previz、绑骨都得各调一份参数；
#   3) 单次重建要跑 ComfyUI 十几分钟，换来的是"不如 MPFB 干净"的底模。
# 保留 stub 是为了让历史记录（body_base: true 的老资产）和旧调用方不炸，
# 任务类型 character_body_base 已从调度表与 API 端点一并移除，正常流程不会再走到这里。
async def generate_character_body_base(db, task, params: dict) -> dict:
    raise RuntimeError("SAM3D 人体素体已下线：请改用「🧬 MPFB 人体」生成参数化人体")


async def generate_character_layered_mesh(db, task, params: dict) -> dict:
    """角色「MPFB 着衣」：MPFB 参数化人体 + MPFB 衣库（mhclo 资产）逐件套上。

    老实现是 SAM3D 素体 + 程序化衬衫/围裙/鞋/发（`garment_layers.build_layers`）。
    SAM3D 通道已彻底下线（用户口径），着衣改走 MPFB 衣库：衣服是真的 mhclo 资产，
    跟着骨架蒙皮、有袖子有领子，不再是按截面扫出来的筒状壳。
    每件衣服是独立对象，前端 3D 视口可以逐层显隐。
    """
    cid = int(params["character_id"])
    character = db.get(Character, cid)
    if not character:
        raise RuntimeError("角色不存在")

    body_row = latest_character_mpfb_body(db, cid)
    if not body_row or not Path(body_row.file_path or "").is_file():
        raise RuntimeError("该角色还没有 MPFB 人体：先在角色卡点「🧬 MPFB 人体」生成一版")

    from . import blender_mpfb_body as bmb

    slots = {}
    try:
        slots = json.loads(character.prompt_json or "{}")
    except Exception:
        slots = {}
    garments = params.get("garments") or bmb.garments_for(character, slots)
    # 衣库缺件（裙装、发型包）用程序化几何补，见 blender_mpfb_body 的 3b 段
    procedural = params.get("procedural")
    if procedural is None:
        procedural = bmb.procedural_for(slots)

    out_dir = ASSETS_ROOT / str(character.project_id) / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = random.randint(0, 99999)
    glb = out_dir / f"p{character.project_id}_c{cid}_dressed_{tag:05d}_.glb"
    meta_path = out_dir / f"p{character.project_id}_c{cid}_dressed_{tag:05d}_.json"

    body_params = json.loads(body_row.meta_json or "{}").get("body_params") or mpfb_params_for(character)
    update_progress(db, task, 0.2, f"MPFB 生成人体并套衣库（{len(garments)} 件）")
    stats = await asyncio.to_thread(
        bmb.build, str(glb), str(meta_path), preview_dir=None, timeout=1200,
        garments=garments, procedural=procedural, **body_params)
    update_progress(db, task, 0.9, "导出着衣 GLB")
    if not glb.is_file():
        raise RuntimeError("MPFB 着衣没有导出 GLB")

    applied = [g for g in (stats.get("garments") or []) if g and g[1] == "OK"]
    if not applied:
        raise RuntimeError("衣库里没有匹配到任何服装：确认 MPFB 资产包已装（设置 → MPFB → 资产库）")

    file_stats = _glb_stats(glb)
    layer_names = [g[2] for g in applied] + [p[0] for p in (stats.get("procedural") or []) if p[1] == "OK"]
    # 衣库缺的件单独列出来，前端能直接提示"风衣/铅笔裙 本地衣库没有"，而不是让人以为已经穿上
    missing = [g[0].split("|")[0] for g in (stats.get("garments") or []) if g[1] == "MISSING"]
    meta = {"entity_type": "character", "entity_id": cid,
            "character_name": character.name,
            "layered_mesh": True, "body_base": False,
            "mpfb_dressed": True, "body_mesh_id": body_row.id,
            "topology": "MPFB 参数化人体 + 衣库 mhclo 资产 + 程序化补件",
            "garments": stats.get("garments"), "layer_names": layer_names,
            "garment_missing": missing,
            "procedural": stats.get("procedural") or [],
            "layer_count": len(layer_names),
            "body_params": body_params,
            "thumbnail": (json.loads(body_row.meta_json or "{}").get("thumbnail"))}
    meta.update(file_stats)
    row = AssetImage(project_id=character.project_id, kind="white_mesh",
                     file_path=str(glb),
                     prompt="MPFB parametric human dressed with library clothes",
                     meta_json=json.dumps(meta, ensure_ascii=False))
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"asset_id": row.id, "character_id": cid, "path": str(glb),
            "faces": meta.get("faces"), "vertices": meta.get("vertices"),
            "layer_count": meta.get("layer_count"), "garments": stats.get("garments")}


async def generate_character_blender_mesh(db, task, params: dict) -> dict:
    """角色网格进 Blender：保守档后处理 + 19 骨绑骨 + 姿势预览（#209）。

    两种来源（`source` 参数）：
      · white   —— Hunyuan3D 全身外壳。跑 voxel 重采样（台阶是它的固有缺陷）。
      · layered —— MPFB 着衣白模，同 white 处理。

    （`body` = SAM3D 素体已随该通道整体下线；干净人体 + 标准骨架直接用 MPFB 人体，
    它自带 137 骨与权重，无需再来一遍后处理绑骨。）

    产物是**带 skin 的 GLB**（前端 MeshViewer 能直接按骨骼名摆姿）+ 四张姿势预览图
    （rest / turn / step / wave）。绑在外壳上的效果要打折：外壳双臂贴在躯干上，
    抬到 62° 就会拉丝。
    """
    from . import blender_character_mesh as bcm

    cid = int(params["character_id"])
    character = db.get(Character, cid)
    if not character:
        raise RuntimeError("角色不存在")
    source = (params.get("source") or "white").strip().lower()
    if source == "body":
        raise RuntimeError("SAM3D 素体已下线：要「干净人体 + 标准骨架」请用「🧬 MPFB 人体」，"
                           "它自带 137 骨与权重，不需要再走一遍 Blender 后处理绑骨")
    getter = {"white": latest_character_white_mesh,
              "layered": latest_character_layered_mesh}.get(source)
    if getter is None:
        raise RuntimeError(f"未知的网格来源：{source}")
    row = getter(db, cid)
    if not row or not Path(row.file_path or "").is_file():
        raise RuntimeError("该角色还没有对应网格：先点「全身白模 / 着衣白模」生成一版")

    out_dir = ASSETS_ROOT / str(character.project_id) / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = random.randint(0, 99999)
    glb = out_dir / f"p{character.project_id}_c{cid}_{source}_blender_{tag:05d}_.glb"
    meta_path = out_dir / f"p{character.project_id}_c{cid}_{source}_blender_{tag:05d}_.json"
    preview_dir = ASSETS_ROOT / str(character.project_id) / "shots"

    update_progress(db, task, 0.15,
                    f"Blender 后处理（体素 {bcm.DEFAULT_PARAMS['voxel'] * 1000:.0f}mm / "
                    f"平滑 {bcm.DEFAULT_PARAMS['smooth_iter']} 次）")
    # 素体有干净拓扑，别拿体素把它重采样成台阶
    stats = await asyncio.to_thread(
        bcm.postprocess, row.file_path, str(glb), str(meta_path),
        preview_dir=str(preview_dir),
        prefix=f"p{character.project_id}_c{cid}_{source}_pose_{tag:05d}",
        # 素体也走体素重采样：实测跳过 remesh 时 Bone Heat 求解失败，手臂骨权重为 0，
        # 摆姿时肢体纹丝不动（rigbody2 那一版就是这样）。重采样后求解才稳定。
        remesh=True, timeout=1800)
    update_progress(db, task, 0.88, "建 19 骨人形骨架、自动权重、导出带 skin 的 GLB")
    if not glb.is_file():
        raise RuntimeError("Blender 没有导出 GLB")

    previews = {}
    for p_tag in (stats.get("previews") or []):
        p = preview_dir / f"p{character.project_id}_c{cid}_{source}_pose_{tag:05d}_{p_tag}.png"
        if p.is_file():
            previews[p_tag] = str(p)
    meta = {"entity_type": "character", "entity_id": cid,
            "character_name": character.name,
            "blender_post": True, "blender_rigged": True,
            "mesh_source": source, "source_asset_id": row.id,
            "source_glb": row.file_path,
            "post_params": {k: bcm.DEFAULT_PARAMS[k] for k in
                            ("height", "voxel", "smooth_factor", "smooth_iter", "target_faces")},
            "poses": list(bcm.POSE_PRESETS.keys()), "pose_previews": previews,
            "bones": stats.get("bones"), "rig": stats.get("rig"),
            "faces": stats.get("faces"), "vertices": stats.get("verts"),
            "thumbnail": previews.get("rest") or (json.loads(row.meta_json or "{}").get("thumbnail"))}
    row_new = AssetImage(project_id=character.project_id, kind="white_mesh",
                         file_path=str(glb),
                         prompt=f"blender post-processed + rigged character mesh ({source})",
                         meta_json=json.dumps(meta, ensure_ascii=False))
    db.add(row_new)
    db.commit()
    db.refresh(row_new)
    return {"asset_id": row_new.id, "character_id": cid, "source": source,
            "path": str(glb), "bones": stats.get("bones"),
            "faces": stats.get("faces"), "poses": list(previews.keys())}


def latest_character_blender_mesh(db, cid: int) -> AssetImage | None:
    rows = _char_mesh_rows(db, cid)
    for r in rows:
        meta = json.loads(r.meta_json or "{}")
        if meta.get("entity_type") == "character" and meta.get("entity_id") == cid \
                and meta.get("blender_rigged") and not meta.get("mpfb_body"):
            return r
    return None


# ---------- MPFB 参数化人体替身（#211） ----------
_ETH_ASIAN = ("chinese", "korean", "japanese", "southeast asian", "asian")
_ETH_CAUC = ("russian", "european", "american", "british", "german", "french")


def mpfb_params_for(character) -> dict:
    """把角色槽位翻成 MPFB 的 MHM 宏参数。

    能翻的只有"类型级"信息：性别、年龄、壮瘦、人种。翻不了的是这个人的脸——
    MPFB 出的是通用脸，这一点在使用侧必须说清楚（它只是身体替身）。
    """
    import re
    from . import blender_mpfb_body as bmb

    try:
        slots = json.loads(character.prompt_json or "{}")
    except Exception:
        slots = {}
    text = " ".join(str(v) for v in slots.values()).lower() + " " + (character.description or "").lower()

    p = dict(bmb.DEFAULT_PARAMS)

    # 性别判定：不能再用 `"male" in text` —— "female" 里就含 "male"，
    # 林晚的 identity 是 "female,24,young office worker"，两个条件同时成立，
    # 结果谁都没覆盖，一直落 DEFAULT_PARAMS 的 gender=0.86（= 男性体型）。
    # 所以 male 用词边界匹配，并且 female 命中就压过 male。
    female = bool(re.search(r"\bfemale\b|\bwoman\b|\bgirl\b|\blady\b|[女她]", text))
    male = bool(re.search(r"\bmale\b|\bman\b|\bboy\b|\bguy\b|[男他]", text))
    if female:
        p["gender"] = 0.06
    elif male:
        p["gender"] = 0.94

    m = re.search(r"(\d{1,2})\s*(?:years? old|岁)", text)
    if m:
        years = int(m.group(1))
        # MakeHuman 的 age 是 0..1 的宏观值，成年段大约 0.4~0.75
        p["age"] = max(0.35, min(0.85, 0.35 + (years - 18) * 0.012))

    if any(w in text for w in ("muscular", "strong", "athletic", "健壮", "壮")):
        p["muscle"] = 0.72
    if any(w in text for w in ("thin", "slim", "瘦")):
        p["weight"] = 0.38
        p["muscle"] = 0.45
    if any(w in text for w in ("heavy", "fat", "胖")):
        p["weight"] = 0.75

    eth = (slots.get("ethnicity") or "").strip().lower()
    if eth in _ETH_ASIAN:
        p["asian"], p["caucasian"] = 0.88, 0.12
    elif eth in _ETH_CAUC:
        p["asian"], p["caucasian"] = 0.08, 0.92
    elif eth:
        p["asian"], p["caucasian"] = 0.35, 0.55

    # 身高：设计板上写的是"163cm / 175cm"，以前一律按 DEFAULT_PARAMS 的 1.72 出，
    # 结果两个人一样高（老陈人设 175、林晚 163）。这里按槽位解析、按角色各自落值——
    # 这也是"每个角色一套独立 MPFB"的落点：体型参数全部来自这个角色自己的槽位。
    mh = re.search(r"(\d{3})\s*(?:cm|公分|厘米)", text) or re.search(r"(\d\.\d{1,2})\s*m\b", text)
    if mh:
        try:
            h = float(mh.group(1))
            if h > 10:          # 175 → 1.75
                h /= 100.0
            if 1.3 <= h <= 2.2:
                p["target_height"] = round(h, 3)
        except ValueError:
            pass

    # 胸肌压平只对男性体型有意义：female 身套 flatten 会把胸廓压成一块板（林晚第一版就是这样）。
    p["chest_flatten"] = 0.8 if float(p.get("gender") or 0.5) >= 0.5 else 0.0
    return p


async def generate_character_mpfb_body(db, task, params: dict) -> dict:
    """MPFB 参数化人体：干净四边面 + 137 骨标准骨架（含手指/表情骨）+ 姿势预览。

    与 `generate_character_blender_mesh` 的区别是"不拟合这张图"：那边拿 SAM3D /
    Hunyuan3D 的网格做后处理，表面是重采样壳；这边直接生成人体拓扑，没有台阶、
    不需要自动权重、肢体根部不会因为权重糊在一起。代价是脸是通用脸。
    """
    from . import blender_mpfb_body as bmb

    cid = int(params["character_id"])
    character = db.get(Character, cid)
    if not character:
        raise RuntimeError("角色不存在")

    out_dir = ASSETS_ROOT / str(character.project_id) / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = random.randint(0, 99999)
    glb = out_dir / f"p{character.project_id}_c{cid}_mpfb_{tag:05d}_.glb"
    meta_path = out_dir / f"p{character.project_id}_c{cid}_mpfb_{tag:05d}_.json"

    body = mpfb_params_for(character)
    if params.get("gender") is not None:
        body["gender"] = float(params["gender"])
    for k in ("muscle", "weight", "age", "target_height",
              "chest_flatten", "asian", "caucasian", "proportions", "height"):
        if params.get(k) is not None:
            body[k] = float(params[k])

    update_progress(db, task, 0.15, "MPFB 生成人体（四边面，约 1.9 万顶点）")
    stats = await asyncio.to_thread(
        bmb.build, str(glb), str(meta_path),
        preview_dir=str(out_dir),
        prefix=f"p{character.project_id}_c{cid}_mpfb_pose_{tag:05d}",
        timeout=900, **body)
    update_progress(db, task, 0.9, "标准骨架已就位，导出带 skin 的 GLB")
    if not glb.is_file():
        raise RuntimeError("MPFB 没有导出 GLB")

    previews = {}
    for p_tag in (stats.get("previews") or []):
        if p_tag.endswith(":MISSING"):
            continue
        p = out_dir / f"p{character.project_id}_c{cid}_mpfb_pose_{tag:05d}_{p_tag}.png"
        if p.is_file():
            previews[p_tag] = str(p)

    meta = {"entity_type": "character", "entity_id": cid,
            "character_name": character.name,
            "mpfb_body": True, "blender_rigged": True, "mesh_source": "mpfb",
            "body_params": body,
            "poses": list(previews.keys()), "pose_previews": previews,
            "bones": stats.get("bones"), "bone_count": stats.get("bones_raw") or len(stats.get("bones") or []),
            "rig": "mpfb_standard", "renamed": stats.get("renamed"),
            "faces": stats.get("faces"), "vertices": stats.get("vertices"),
            "height": stats.get("height_after"),
            "default_pose": "sheet",
            "thumbnail": previews.get("sheet") or previews.get("rest")}
    row_new = AssetImage(project_id=character.project_id, kind="white_mesh",
                         file_path=str(glb),
                         prompt="MPFB parametric human body (quad topology, standard rig)",
                         meta_json=json.dumps(meta, ensure_ascii=False))
    db.add(row_new)
    db.commit()
    db.refresh(row_new)
    return {"asset_id": row_new.id, "character_id": cid,
            "path": str(glb), "bones": len(stats.get("bones") or []),
            "faces": stats.get("faces"), "poses": list(previews.keys())}


def latest_character_mpfb_body(db, cid: int) -> AssetImage | None:
    rows = _char_mesh_rows(db, cid)
    for r in rows:
        meta = json.loads(r.meta_json or "{}")
        if meta.get("entity_type") == "character" and meta.get("entity_id") == cid \
                and meta.get("mpfb_body"):
            return r
    return None


def impact_plan(shot, fx_cfg: dict) -> dict | None:
    """给这一镜算冲击参数（#173）。返回 None = 这镜不该有冲击。

    判据是"画面里有没有物理接触的那一下"（急刹/撞座椅/刀锋抵喉都算），不限定
    打斗镜——否则像 ep1 这种一个 strike 都没有的集，冲击层永远不触发，等于没接。
    只看动作/走位，不看 sfx（音效里的"车门撞击声"画面里并没有那一下）。
    两档：hard = 闪白+震屏+拉伸；soft = 只有轻震（"指尖抵住镜面"上闪白会把
    恐怖感闪没）。
    """
    from .action_vocab import detect_impact
    lvl = detect_impact(getattr(shot, "subject_action", "") or "",
                        getattr(shot, "blocking", "") or "")
    if not lvl:
        return None
    dur = float(getattr(shot, "duration", 0) or 0) or 4.0
    at = float(getattr(shot, "impact_at", 0) or 0) or dur * 0.55
    at = min(max(at, 0.3), max(dur - 0.25, 0.3))
    hard = lvl == "hard"
    return {
        "at": at,
        "hold": float(fx_cfg.get("impact_hold", 0.10)),
        "flash": float(fx_cfg.get("impact_flash", 0.78)) if hard else 0.0,
        "shake": float(fx_cfg.get("impact_shake", 1.0)) * (1.0 if hard else 0.7),
        "smear": float(fx_cfg.get("impact_smear", 0.35)) if hard else 0.0,
    }


def _auto_video_model(shot, params: dict):
    """【#204f 短镜头优先档】短镜头自动走 LTX-2.3，长镜头仍交 H3。返回 model_key 或 None。

    8G 卡实测（同一个 s20 首帧）：LTX 单条 90–120 秒，H3 同镜 330 秒起、
    5 秒全景镜能拖到 45 分钟——瓶颈全在 39G/23G 权重的换页次数，跟分辨率关系不大。
    所以"短镜头优先档"省的是实打实的时间，不是画质换速度。

    不覆盖的两类：显式 model_key（用户点名）；prefer_tier（档位语义交给 pick_model，
    这里返回 None）。特效镜（vfx_type 非 none）也不走——LTX 是 distilled cfg=1，
    没有负向通道，粒子/光效容易糊成一片，这类交给 H3。
    """
    key = (params.get("model_key") or "").strip()
    if key:
        return key
    if (params.get("prefer_tier") or "").strip():
        return None                      # 用户按档位点名，别抢
    if app_settings.get("models", "ltx_short_shot_enabled", False) is False:
        # 默认关：2026-12-13 用户拍板「默认 vid_h3_turbo，只在特殊需求时用 LTX」。
        # LTX distilled 单条实测 30–60 分钟（cfg=1 无负向通道，人物/字形都偏糊），
        # 比 H3 turbo 更慢，所以自动优先档默认停用；要 LTX 请按镜传 model_key。
        return default_video_model()
    try:
        thr = float(app_settings.get("models", "ltx_short_shot_max") or 3.0)
    except (TypeError, ValueError):
        thr = 3.0
    dur = float(params.get("duration") or getattr(shot, "duration", 0) or 4)
    vfx = (getattr(shot, "vfx_type", "") or "").strip().lower()
    if (dur <= thr and vfx in ("", "none")
            and (getattr(shot, "first_frame_path", "") or "")):
        logger.info("[#204f] 短镜头 %.1fs ≤ %.1fs 且无特效 → 走 LTX 优先档", dur, thr)
        return "vid_ltx23_distilled"
    return default_video_model()


def _cast_of(shot) -> list[str]:
    try:
        return sorted({str(x).strip() for x in (json.loads(shot.characters_json or "[]") or []) if str(x).strip()})
    except Exception:
        return []


_SIZE_FAMILY = {"远": "wide", "全景": "wide", "中": "mid", "近": "mid", "特写": "close", "大特写": "close"}
_SIZE_ORDER = {"wide": 0, "mid": 1, "close": 2}

# 【#340】"主体在地面/低位"的识别词，用于挡掉"低位 → 站立"的接续尾帧。
# 【#349】"坐地" 这个两字词漏掉了最常用的写法："滑坐在地""瘫坐在地上""靠墙坐下"——
# 词里是"坐在"不是"坐地"，正则匹配不到，于是 P21 s14（背靠墙壁滑坐在地、蜷缩成弓形）
# 被当成站姿，追加了 `both feet planted with real weight`，与画面直接对抗。
# 补成"坐在…地/靠墙坐/瘫坐/蜷缩/弓着"一族；蹲/跪/趴/躺原本就有。
_GROUNDED_RE = re.compile(
    r"(撑地|伏地|躺|卧|跪|蹲|趴|蜷|弓着|"
    r"坐地|坐在地上|坐在地板|坐在.{0,4}地|瘫坐|滑坐|靠墙坐|倚坐|盘腿坐|席地|"
    r"lies on|lying|prone|kneels?|kneeling|crouch|sits? on the (floor|ground)|"
    r"slumps? (down|against)|sprawled|slumped|curled up)", re.I)


def _size_family(text: str) -> str:
    t = str(text or "")
    for k, v in _SIZE_FAMILY.items():
        if k in t:
            return v
    return ""


def _continuation_end_frame(db, shot):
    """【#329】接续尾帧：返回下镜首帧路径（可用作本镜 end_image），否则 None。

    判据（全部满足才接）：
      1. 同 episode、idx 紧邻（下一条）；
      2. 同 scene_name（跨场就是导演要的切，不该硬接）；
      3. 人物有交集、且**人数完全相等**（人换了再接就会把 A 硬拉到 B 的脸上；
         空镜接空镜也允许，同场的空镜链本来就是同一空间）；
      4. 景别跨度 ≤1 档（wide/mid/close）——特写硬接全景会变成"镜头自己撞上去"，
         但 全景→近景、近景→特写 这种正常剪辑语言必须放行（否则几乎永远接不上）；
         另加：**特写不接非特写**（近→中 属拉远，turbo 档会把主体重画成下镜的人）；
      5. 下镜首帧文件真实存在；
      6. 下镜首帧本身质检没被判 fail —— 拿一张废帧（分格拼版/比例失真/空镜混人）
         做尾帧，等于把废帧的毛病传染进本镜末段。实测 P18 s14 首帧 QC fail
         （"画面是分格拼版"），接上去后 s13 末段被往静物构图拉，得不偿失。
    """
    try:
        nxt = db.scalars(select(Shot).where(Shot.episode_id == shot.episode_id,
                                            Shot.idx == shot.idx + 1)).first()
        if not nxt:
            return None
        if (nxt.scene_name or "") != (shot.scene_name or ""):
            return None
        c1, c2 = _cast_of(shot), _cast_of(nxt)
        if c1 or c2:
            if not (set(c1) & set(c2)):
                return None
            # 【#339】人数必须相等。P20 s1 实测：单人近景（手捏断剑残片）接到 s2 的
            # 双人中景首帧，i2v 后 1.5 秒整幅画面被重画成"两人对峙"，本镜的叙事被吃掉。
            # 旧判据只挡"人数差 >1"，1 人 → 2 人正好漏过去。
            if len(c1) != len(c2):
                return None
        f1, f2 = _size_family(getattr(shot, "shot_size", "")), _size_family(getattr(nxt, "shot_size", ""))
        if f1 and f2 and abs(_SIZE_ORDER[f1] - _SIZE_ORDER[f2]) > 1:
            return None
        # 【#339】特写只能接特写：close → mid 是"拉远"，4 步 turbo 档吃不住，末段会
        # 把主体整个重画（同一现场证据）。推进方向（mid → close）仍然放行。
        if f1 == "close" and f2 and f2 != "close":
            return None
        if (getattr(nxt, "qc_status", "") or "") == "fail":
            return None
        # 【#340】本镜主体处于低位/地面支撑姿态时不接尾帧。
        # P20 s4 现场：近景「沈砚仰头靠在石壁、双手撑地撑起上半身，韩铎俯视持剑」，
        # 下镜 s5 是全景「两人站立拔剑对峙」。人数相等、景别只差一档，旧判据放行，
        # 结果 i2v 用 4 秒把半躺的人拉起来站到韩铎对面，剑也不见了——构图整个被重画。
        # 低位 → 站立是最容易崩的转场，这种镜宁可硬切（切本来就符合剪辑语言）。
        if _GROUNDED_RE.search(f"{getattr(shot, 'subject_action', '') or ''} "
                               f"{getattr(shot, 'state', '') or ''}"):
            return None
        fp = (nxt.first_frame_path or "").strip()
        if not fp or not Path(fp).exists():
            return None
        return Path(fp)
    except Exception as e:
        logger.warning("[#329] 接续尾帧判定失败 %s: %s", getattr(shot, "idx", "?"), e)
        return None


async def generate_shot_video(db, task, params: dict) -> dict:
    """双帧 i2v：首帧必给，尾帧按 needs_end_frame。params: shot_id, duration?"""
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    # 【#369】集数卡（片头/片尾）不做 i2v：卡面是程序绘制的印刷体中文，
    # 任何视频模型都会把它重新"画"一遍并糊成伪汉字；成片里按静帧段处理即可。
    if (getattr(shot, "card_kind", "") or "").strip():
        raise RuntimeError("这是片头/片尾集数卡：卡面由程序绘制，不做视频生成（成片里按静帧段处理）")
    if not shot.first_frame_path or not Path(shot.first_frame_path).exists():
        raise RuntimeError("先出首帧再生成视频")

    # 【#185】道具定格镜：ffmpeg 由首帧出片（极轻推镜），一次模型都不碰。
    # 任何 i2v 都会重新画纸面文字 → 5 秒里 4 秒是伪字，比静态图糟得多。
    _still = _still_prop_spec(shot)
    if _still:
        return _still_prop_video(db, task, shot, db.get(Project, shot.project_id),
                                 _still, params.get("duration") or shot.duration or 4)

    # 【#339】局部特写镜（只手/手腕/剑柄，头脸在画外）走同一条静图推镜通道，
    # 理由见 _LOCAL_CLOSEUP_RE 上方的现场记录。
    _local = _local_closeup_spec(shot)
    if _local:
        return _still_prop_video(db, task, shot, db.get(Project, shot.project_id),
                                 _local, params.get("duration") or shot.duration or 4)

    project = db.get(Project, shot.project_id)
    model_key, model = await pick_model("video", params.get("prefer_tier"),
                                        _auto_video_model(shot, params))
    # 【#429p】队列里可能还躺着"摘除前提交"的旧任务（params.model_key 还指着 pika6 档）。
    # 这类键已经不在一张表里，pick_model 会直接抛"档位不存在"或悄悄回落到 Wan 模板，
    # 两种都不能接受：这里统一换成默认档，并留一条日志说明换档原因。
    if model_key in REMOVED_VIDEO_MODELS:
        _fb = default_video_model()
        logger.warning("[#429p] 任务里的档 %s 已摘除，本次改用 %s", model_key, _fb)
        model_key, model = await pick_model("video", None, _fb)
    # 【#385】"带参考图"这档定死在 ref2va：本镜被显式要求要参考图（params.video_refs / r2v）
    # 而档位还停在默认 i2v（turbo 等）时，自动升格到 ref_video_model()（默认 vid_h3_ref2va）。
    # 不升格的话下面 r2v 分支会退回 `video_h3_r2v.json`（fl2va 主模型硬吃参考图）——
    # 参考图专用底模就摆在盘上没用上，等于用户白选了 ref2va 档。
    if (params.get("video_refs") or params.get("r2v")) and model_key not in _R2V_FAMILY:
        _rv = ref_video_model()
        _rm = (registry().get("models") or {}).get(_rv) or {}
        if _rv in _R2V_FAMILY and not _rm.get("broken"):
            logger.info("[#385] s%s 要参考图：%s → %s（带参考图默认档）",
                        getattr(shot, "idx", "?"), model_key, _rv)
            model_key, model = _rv, _rm
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "wan22")
    wf_name = VIDEO_WF_BY_MODEL.get(model_key, VIDEO_WF)
    is_h3 = family == "minimax_h3"
    is_ltx = family == "ltx"
    # 【#429s】想要的时长超过模型单段上限（如 15s > H3 的 10s）时走分段：
    # 不再悄悄截短，而是拆成 N 段生成 + 末帧接力 + 无损拼接。
    _plan = _segment_plan(shot, params, family)
    if _plan:
        # 【#429t】分段是"边出段边回写 video_path"，所以取消/失败会把账本留在半成品上
        # （实测：取消 task 384 后 shot 609 指向段1 的 5s 文件，原来那条 15.53s 成片被顶掉，
        # 得手工改库才还原）。这里兜住：任何异常/取消都把成片账本回滚到"上一版成片"，
        # 半成品只留在磁盘上，不再被账本指向。
        _prev_video = {"video_path": shot.video_path or "",
                       "duration": shot.duration,
                       "status": shot.status}
        try:
            return await _generate_shot_video_segments(db, task, params, _plan)
        except BaseException:
            _rollback_video_ledger(db, shot.id, _prev_video)
            raise
    # 两套模板的采样键名不同：Wan2.2 双模型用两个 KSamplerAdvanced，Wan2.1 单段用 KSampler
    samp_prefix = "KSamplerAdvanced" if wf_name == "i2v_first_last.json" else "KSampler"

    fps = _video_fps(model_key, family)
    raw_duration = int(params.get("duration") or shot.duration or 5)
    duration = clamp_duration(raw_duration, family)      # 模型方言层收住时长上限
    # 【#329】接续尾帧提前判定：它要参与 has_end（决定提示词"首尾帧"措辞、
    # 是否受 49 帧单帧封顶），不能等到上传阶段才算。
    _cont_end = _continuation_end_frame(db, shot)
    if is_h3:
        # H3：帧数网格 17k+5 @24fps，成片带原生音频；1MP 训练分辨率画幅
        length = _h3_length(duration)
        w, h = _h3_dims(project)
        has_end = bool(shot.needs_end_frame and shot.end_frame_path
                       and Path(shot.end_frame_path).exists()) or bool(_cont_end)
    elif is_ltx:
        # LTX-2.3 distilled：8k+1 帧 @25fps，单阶段 i2v（首帧 inplace 锁死），
        # 音频 latent 与视频帧数必须同网格，否则 ConcatAVLatent 报形状不匹配。
        length = _ltx_length(duration)
        w, h = _ltx_dims(project)
        has_end = False   # 本模板没有尾帧输入（首尾帧 LTX 需要另一套 blueprint）
    else:
        length = max(17, min(121, int(round(duration * fps / 4.0)) * 4 + 1))
        # 单帧 i2v（无尾帧约束）超过约 3s 后 4 步蒸馏模型容易漂移、末帧跑飞（实测 65 帧末帧塌进货架），
        # 所以单帧模式封顶 49 帧；需要更长就走首尾帧双约束。
        has_end = bool(shot.needs_end_frame and shot.end_frame_path
                       and Path(shot.end_frame_path).exists()) or bool(_cont_end)
        if not has_end:
            length = min(length, 49)
    # 【2026-12-10 #183】室内镜：视频提示词里的降水/湿身词先摘掉再包模板，
    # 否则模型照着 "heavy rain falls through the whole shot" 在车厢里下一场雨。
    _vp = _gate_indoor_weather(shot, shot.video_prompt or "", where="视频")
    prompt = wrap_video_prompt(_vp, family, duration,
                               has_end_frame=bool(shot.needs_end_frame))
    # 运行时兜底：motion_json 动作控制 + 稳定性约束（编辑即时生效，旧提示词也补）
    preset = (project.style_preset if project else "") or "anime_2d"
    genre = (getattr(project, "genre", "") if project else "") or ""
    mtok = _motion_video_tokens(shot)
    if mtok and "no morphing" not in prompt:
        prompt = f"{prompt}, {mtok}"
    vtok = _vocab_positive(preset, genre)
    if vtok and vtok.split(",")[0].strip().lower() not in prompt.lower():
        prompt = f"{prompt}, {vtok}"
    # 运行时兜底：打斗词库（动作镜编排词 + 平台安全负面）
    atok = _action_tokens(shot, "video")
    if atok and atok[:24].lower() not in prompt.lower():
        prompt = f"{prompt}, {atok}"
    # 运行时兜底：特效词库（#81 特效镜动态编排）
    xtok = _vfx_tokens(shot, "video")
    if xtok and xtok[:24].lower() not in prompt.lower():
        prompt = f"{prompt}, {xtok}"
    # 运行时兜底：导演/表演 Skill 层（#199 表演推进 / 打斗受力链 / 场景交互物）。
    # 插前段，让 clean_video_prompt 瘦身时不会把它当尾部冗余砍掉。
    stok = _skill_tokens(shot, "video")
    if stok and stok[:20].lower() not in prompt.lower():
        _parts = [p.strip() for p in prompt.split(",") if p.strip()]
        if len(_parts) >= 3:
            prompt = ", ".join(_parts[:3] + [stok] + _parts[3:])
        else:
            prompt = f"{prompt}, {stok}"
    # 2026-12-05：提交前统一去重（旧镜头书里已污染的 video_prompt 也一并收口）。
    # style_lock 与 vocab 的 style 组是同一套词，重复 token 会摊薄注意力。
    from .prompt_clean import clean_video_prompt
    prompt = clean_video_prompt(prompt, has_first_frame=True)
    # 【#199】一镜一动作 + 运镜不自相矛盾。这是**减法**守卫：不占 token 预算，
    # 且治的是最费算力的废片——一镜里塞三个动作，模型会把它们平均成缓慢漂移。
    try:
        from .director_skills import one_action_guard
        prompt, _guards = one_action_guard(prompt)
        for _g in _guards:
            logger.info("[#199] 镜 %s 提示词守卫：%s", getattr(shot, "id", "?"), _g)
    except Exception as e:
        logger.warning("一镜一动作守卫失败 %s: %s", getattr(shot, "id", "?"), e)
    # 【#263】物理/风格双收口：动作段后补受力链，并把 style_lock 顶回第 1 句。
    # 首帧侧 #250 已经锁了，视频侧还漏着——i2v 模型读到的第 1 句是 action beats，
    # 风格词排在 400 字符之后，等于没写（ep9 成片里 s5/s6/s8/s10 漂成写实 CG 就是这个）。
    try:
        from .physics_guard import apply_video as _pg_video
        _lk_v = _style_lock_text(getattr(project, "style_preset", None) if project else None)
        _pv = _pg_video(prompt, shot, _lk_v)
        if _pv != prompt:
            logger.info("[#263] 镜 %s 视频提示词收口（物理句+风格锁）", getattr(shot, "id", "?"))
            prompt = _pv
    except Exception as e:
        logger.warning("视频物理守卫失败 %s: %s", getattr(shot, "id", "?"), e)
    # 【#263】镜间接力：同场景相邻镜继承运动方向（跨场景不补，转场是导演要的切）。
    try:
        from .physics_guard import handoff_clause as _pg_handoff
        _prev = db.scalars(select(Shot).where(Shot.episode_id == shot.episode_id,
                                             Shot.idx == shot.idx - 1)).first()
        _ho = _pg_handoff(_prev, shot)
        if _ho and "carry over from the previous shot" not in prompt.lower():
            _segs = [x.strip() for x in prompt.split(",") if x.strip()]
            prompt = ", ".join(_segs[:1] + [_ho] + _segs[1:])
            logger.info("[#263] 镜 %s 补镜间接力句", getattr(shot, "id", "?"))
    except Exception as e:
        logger.warning("镜间接力句失败 %s: %s", getattr(shot, "id", "?"), e)

    # 【#372】官方镜头语言 embeddings：只在 H3 系挂（Wan/LTX 的编码器不认这个语法）。
    # 放在所有清洗/守卫之后 —— clean_video_prompt 会把 "embedding:xxx" 当普通词丢掉，
    # 挂早了等于没挂。命中什么进日志，成片不对时能直接看出是哪个母题带的运镜。
    if is_h3:
        _emb_text = f"{getattr(shot, 'video_prompt', '') or ''} {_vp or ''}"
        prompt, _emb_hits = h3_embeds.inject(prompt, _emb_text)
        if _emb_hits:
            logger.info("[#372] 镜 %s 挂镜头语言 embedding：%s",
                        shot.idx, "、".join(f"minimaxh3_{h}" for h in _emb_hits))

    update_progress(db, task, 0.1, f"上传首帧/尾帧（{model_key}，{duration}s / {length} 帧）")
    comfy = ComfyUIAdapter()
    wf = comfy.load_template(wf_name)
    # 【#379】侧车要记「真正发出去的提示词」，不是发之前那一份。
    # r2v 分支会在前面拼 `<Picture 1>...` 编号说明，之前只在 wf override 里拼，
    # 侧车 video_prompt 记的还是没有编号的原文 —— 用侧车反查"这一镜到底给模型看了什么"
    # 会得出"参考图没生效"的错误结论（本轮就踩了一次）。这里单独留一份发送版。
    _sent_prompt = prompt
    _r2v_refs = 0
    # 【#364 零色偏 ③ / 一镜到底 ②】续写起点：同场同人同景别的相邻镜，直接用上一镜
    # 末尾"最清晰的 3~5 张帧"里最后一张开拍，而不是拿本镜首帧重新起画。
    # 为什么：i2v 每镜都从一张静态图重新起画，段与段的色温/曝光一定跳（同一场戏
    # 一会儿偏青一会儿偏黄）；从上一镜的真实末帧续写，颜色和光位天然连续。
    # 只在 `take_groups` 允许（同场/同人/景别相邻/非低位姿态）时才接，其余照旧硬切——
    # 切本来就是剪辑语言，"能一镜到底就不硬切"不等于"所有镜都硬接"。
    _relay_path, _relay_meta = ("", {})
    if params.get("relay", True) and not params.get("no_relay"):
        try:
            from . import craft_rules as _craft
            _relay_path, _relay_meta = _craft.relay_start_frame(db, shot)
        except Exception as _e:
            logger.warning("[#364] 续写起点判定失败 s%s: %s", shot.idx, _e)
            _relay_path, _relay_meta = ("", {})
    if _relay_path and Path(_relay_path).is_file():
        start_src = _relay_path
        logger.info("[#364] s%s 续写自 s%s 末帧（%s）", shot.idx, _relay_meta.get("from"),
                    Path(_relay_path).name)
    else:
        start_src = shot.first_frame_path
    start_name = await comfy.upload_image(start_src)

    seed = random.randint(0, 2**31 - 1)
    # 【#310】params 里给了 seed 就用它：验深度控制开关的 A/B 实测必须同一噪声起点，
    # 否则两条片子的差异分不清是控制片的作用还是种子抖动。
    if params.get("seed"):
        seed = int(params["seed"])
    # 【#263】结构类负面词（反折关节/多余肢体/悬空/穿模）：视频模型对这些尤其敏感。
    _struct_neg = ""
    try:
        from .physics_guard import neg_extra as _pg_neg
        _struct_neg = _pg_neg(shot)
    except Exception:
        _struct_neg = ""
    # 【#310】深度控制片文件名（空 = 这镜没走控制），落进 .meta.json 侧车便于回溯
    _ctrl_rel = ""
    if is_ltx:
        # LTX-2.3：提示词进两个 CLIPTextEncode（模板里正/负各一，顺序固定），
        # 采样走 CFGGuider(cfg=1) + ManualSigmas 蒸馏步表，没有 KSampler 的 seed 字段，
        # 种子落在 RandomNoise。帧数同时喂给视频 latent 与音频 latent（形状必须一致）。
        neg = dialect_negative(family, _shot_neg("shot_video", preset, extra=_struct_neg, genre=genre))
        overrides = {
            "LoadImage@0.image": start_name,
            "CLIPTextEncode@0.text": prompt,
            "CLIPTextEncode@1.text": neg,
            "EmptyLTXVLatentVideo.width": w,
            "EmptyLTXVLatentVideo.height": h,
            "EmptyLTXVLatentVideo.length": length,
            "LTXVEmptyLatentAudio.frames_number": length,
            "LTXVEmptyLatentAudio.frame_rate": fps,
            "LTXVConditioning.frame_rate": fps,
            "LTXVImgToVideoInplace.strength": 0.9,
            "RandomNoise.noise_seed": seed,
            "CreateVideo.fps": fps,
        }
        end_name = None
        wf = comfy.apply_overrides(wf, overrides)
    elif is_h3:
        # H3 走 BasicGuider（cfg=1 无负面输入）；提示词直接进 ImageToVideo 节点。
        # 尾帧可选：无尾帧时断开 last_frame（退化单帧 i2v），
        # LoadImage@1 仍会执行，指向首帧防空跑报错。
        overrides = {
            "LoadImage@0.image": start_name,
            "MiniMaxH3ImageToVideo.prompt": prompt,
            "MiniMaxH3ImageToVideo.width": w,
            "MiniMaxH3ImageToVideo.height": h,
            "MiniMaxH3ImageToVideo.length": length,
            "RandomNoise.noise_seed": seed,
            "CreateVideo.fps": fps,
        }
        end_name = None
        if shot.needs_end_frame and shot.end_frame_path and Path(shot.end_frame_path).exists():
            end_name = await comfy.upload_image(shot.end_frame_path)
            overrides["LoadImage@1.image"] = end_name
        elif _cont_end:
            # 【#329】接续镜（H3 同 wan 口径）：本镜尾帧 = 下镜首帧
            end_name = await comfy.upload_image(str(_cont_end))
            overrides["LoadImage@1.image"] = end_name
            logger.info("[#329] 镜 %s 用下镜首帧做尾帧（%s）", shot.idx, Path(str(_cont_end)).name)
        else:
            overrides["MiniMaxH3ImageToVideo.last_frame"] = None
            overrides["LoadImage@1.image"] = start_name
        # 【#310】previz 白模 → 深度硬条件。白模以前只"给人看"，人物站位和机位
        # 全靠 i2v 自己猜，同一场戏相邻镜经常一人两米高、一人贴墙。这里把白模
        # 机位渲成一条逐帧深度片，喂 H3 Fun-ControlNet，几何由 Blender 说了算。
        # 失败必须退回纯 i2v：控制片是锦上添花，不该让整条视频挂掉。
        if _previz_control_on(shot):
            try:
                from . import previz_depth
                update_progress(db, task, 0.12, "渲 previz 深度控制片（Blender / Cycles CPU）")
                ctrl = await asyncio.to_thread(
                    previz_depth.control_clip, shot,
                    ASSETS_ROOT / str(shot.project_id) / "shots",
                    w, h, length, fps, None, False)
                wf = comfy.load_template("video_h3_funcontrol.json")
                _ctrl_rel = ctrl.name
                overrides["VHS_LoadVideoPath.video"] = ctrl.as_posix()
                overrides["ModelPatchLoader.name"] = _previz_patch_name()
                overrides["MiniMaxH3FunControlNetApply.strength"] = float(
                    app_settings.get("models", "previz_control_strength", 0.7) or 0.7)
                overrides["MiniMaxH3FunControlNetApply.end_percent"] = float(
                    app_settings.get("models", "previz_control_end", 0.75) or 0.75)
                logger.info("[#310] 镜 %s 深度控制片 %s（%.1f MB）",
                            shot.id, ctrl.name, ctrl.stat().st_size / 1048576)
            except Exception as e:
                logger.warning("[#310] 镜 %s 深度控制片不可用，退回纯 i2v：%s", shot.id, e)
                wf = comfy.load_template(wf_name)
        # 【#354】r2v（复刻导演台 ①）：i2v 只有一个首帧，"另外两个角色长什么样、这个场景
        # 什么货架"全靠文字猜。这里把首帧 + 出场角色三视图 + 场景主图当 <Picture N> 参考
        # 一起喂进官方 MiniMaxH3ReferenceToVideo，让身份/场景/构图在三处同时被钉住。
        # 只在本镜被显式要求（params.video_refs / r2v）时启用：参考图越多越慢，
        # 不该无差别套到 24 镜上；装配失败一律退回纯 i2v，不让整条视频挂掉。
        # 【#374】三个触发口：显式 `params.video_refs / params.r2v`（单镜试跑），
        # 或者干脆选了 `vid_h3_r2v` 档（整批/默认档）——档位本身就代表"要参考生视频"。
        if bool(params.get("video_refs") or params.get("r2v")
                or model_key in _R2V_FAMILY):
            try:
                from . import video_refs as _vrefs
                refs = await asyncio.to_thread(_vrefs.collect, db, shot)
                if refs:
                    ups = [await comfy.upload_image(r["path"]) for r in refs]
                    # 【#378】档位 → 模板做成查表，避免再为「同一家族换个权重」加三元表达式
                    # 【#385b】`vid_h3_ref2va` 改用「参考图 + 锁首帧」模板，不再是纯 r2v：
                    # ReferenceToVideo 没有 first_frame 输入，#385 实测同镜同 seed 下第 0 帧
                    # 与已审首帧平均差 84/255（重画成白衣束发正中特写），第一张参考图当锚
                    # 在 25 步里根本压不住构图。新模板在 ReferenceToVideo 后面串
                    # MiniMaxH3AddGuide，把首帧写进 minimax_keyframes[0]、尾帧写进 [-1]，
                    # 与 <Picture i> 两条通路在同一个 conditioning 里共存。
                    # 实测（P25 s1 / seed 1234567 / 544x960 / 124 帧）：首帧 diff 5.85/255，
                    # 与 turbo 的 4.53 同量级；耗时 13 分 32 秒（纯 r2v 是 15 分 38 秒）。
                    _R2V_TPL = {
                        "vid_h3_r2v": "video_h3_r2v.json",
                        "vid_h3_ref2va": "video_h3_ref2va_guide.json",
                        # 【#385c】同一份 guide 拓扑 + ref2v 官方 4 步 LoRA（steps=4）
                        "vid_h3_ref2va_lora4": "video_h3_ref2va_guide_lora4.json",
                        "vid_h3_ref2va_w6a8": "video_h3_ref2va_w6a8.json",
                        # 【#429p】vid_h3_pika6_r2va 已摘除（出片损坏），不再进这张表
                    }
                    wf = comfy.load_template(_R2V_TPL.get(model_key, "video_h3_r2v.json"))
                    _sent_prompt = _vrefs.prompt_prefix(refs) + prompt
                    _r2v_refs = len(refs)
                    overrides = {
                        "MiniMaxH3ReferenceToVideo.prompt": _sent_prompt,
                        "MiniMaxH3ReferenceToVideo.width": w,
                        "MiniMaxH3ReferenceToVideo.height": h,
                        "MiniMaxH3ReferenceToVideo.length": length,
                        "RandomNoise.noise_seed": seed,
                        "CreateVideo.fps": fps,
                    }
                    # 【#385b】模板里有 AddGuide 才注入首尾帧：其余 r2v 模板（r2v / w6a8 /
                    # pika6_ref2va）根本没有 LoadImage 节点，硬塞 override 会直接抛
                    # "模板中不存在节点 class_type=LoadImage"。LoadImage@0/@1 取的是模板里
                    # 110/111 两个节点（attach 追加的 200+ 参考图排在它们后面，下标不受影响）。
                    if any(n.get("class_type") == "MiniMaxH3AddGuide" for n in wf.values()):
                        # 两级 AddGuide：120 锚第 0 帧、121 锚末帧（frame_idx=-1）。
                        # 【#385b 现场】没有真尾帧时**必须把 121 从图里摘掉**：LoadImage@1 会
                        # 退回首帧防空跑，如果 121 还挂着，等于"末帧也钉在首帧上"——task 2587
                        # 就是这么跑的，中间帧与首帧差 106/255，末帧却回落到 28/255，
                        # 最后 1 秒人物整体退回起手构图。摘掉后 BasicGuider 直接吃 120。
                        overrides["LoadImage@0.image"] = start_name
                        if (shot.needs_end_frame and shot.end_frame_path
                                and Path(shot.end_frame_path).exists()):
                            end_name = await comfy.upload_image(shot.end_frame_path)
                            overrides["LoadImage@1.image"] = end_name
                        elif _cont_end:
                            end_name = await comfy.upload_image(str(_cont_end))
                            overrides["LoadImage@1.image"] = end_name
                        else:
                            overrides["BasicGuider.conditioning"] = ["120", 0]
                            wf.pop("121", None)
                            overrides["LoadImage@1.image"] = start_name
                        logger.info("[#385b] 镜 %s ref2va 锚首帧（AddGuide@0%s）",
                                    shot.idx, "，+ 尾帧@-1" if end_name else "，无尾帧（已摘 121）")
                    wf = _vrefs.attach(wf, refs, ups)
                    logger.info("[#354] 镜 %s r2v 参考 %d 张：%s", shot.idx, len(refs),
                                "、".join(f"{i + 1}:{r['role']}/{r['label']}"
                                          for i, r in enumerate(refs)))
                else:
                    logger.info("[#354] 镜 %s 没有可用参考图，保持纯 i2v", shot.idx)
            except Exception as e:
                logger.warning("[#354] 镜 %s r2v 装配失败，退回纯 i2v：%s", shot.id, e)
                wf = comfy.load_template(wf_name)
        wf = comfy.apply_overrides(wf, overrides)
        # 【#370/#371】解码器换成 Sol-H3-VAE + 可选 latent 域放大。
        # 放在 apply_overrides 之后：五套模板（i2v/turbo/turbo8/funcontrol/r2v）走的是
        # 同一个出口，一处接线覆盖全部；pi-H3 档没有 VAEDecode，这里会自动跳过。
        wf, _h3x = h3_extras.apply(wf, w, h)
    else:
        neg = dialect_negative(family, _shot_neg("shot_video", preset, extra=_struct_neg, genre=genre))
        aneg = _action_tokens(shot, "negative")
        if aneg:
            neg += f", {aneg}"
        overrides = {
            "positive_text": prompt,
            "negative_text": neg,
            "LoadImage@0.image": start_name,
            f"{samp_prefix}.seed": seed,
            "WanFirstLastFrameToVideo.length": length,
            "CreateVideo.fps": fps,
        }
        if samp_prefix == "KSamplerAdvanced":
            overrides.pop("KSamplerAdvanced.seed", None)
            overrides["KSamplerAdvanced@0.noise_seed"] = seed
            overrides["KSamplerAdvanced@1.noise_seed"] = seed
        end_name = None
        if shot.needs_end_frame and shot.end_frame_path and Path(shot.end_frame_path).exists():
            end_name = await comfy.upload_image(shot.end_frame_path)
            overrides["LoadImage@1.image"] = end_name
        elif _cont_end:
            # 【#329】接续镜：同场、紧邻、同批人 → 直接把下一镜的首帧当本镜尾帧。
            # 为什么这么做：P18 ep5 实测 20 镜 end_frame_path 全空，每镜都在单帧 i2v
            # 自由演化，镜与镜之间没有任何像素级约束——用户看到的就是"各演各的"。
            # 双帧 i2v 让本镜最后一帧 ≈ 下镜第一帧，"接着演"这件事在物理上成立。
            end_name = await comfy.upload_image(str(_cont_end))
            overrides["LoadImage@1.image"] = end_name
            logger.info("[#329] 镜 %s 用下镜首帧做尾帧（%s）", shot.idx, Path(str(_cont_end)).name)
        else:
            overrides["WanFirstLastFrameToVideo.end_image"] = None   # None = 摘掉该输入，退化为单帧 i2v
            # [2026-11-29] 双帧模板 node111 的 image 默认是 "{{END_IMAGE}}" 字面量，
            # 不替换就会原样提交进 ComfyUI（日志 "No such file or directory: ...\{{END_IMAGE}}"），
            # LoadImage 拿到坏图 → 这条镜白跑几分钟到几十分钟。没有尾帧时把它指向首帧，
            # end_image 已断开，不会真的把首帧当尾帧接进去。
            overrides["LoadImage@1.image"] = start_name

        w, h = _res(project)
        overrides["WanFirstLastFrameToVideo.width"] = w
        overrides["WanFirstLastFrameToVideo.height"] = h
        overrides.update(video_sampling_overrides(wf))
        wf = comfy.apply_overrides(wf, overrides)
    # 耗时提示按模型档动态：turbo LoRA 4 步热态 2-4min/条；但 ComfyUI 刚重启时 20GB 底模
    # 要从磁盘 staged + 8G 卡换页，首条实测能到 15-30min（2026-11-26 #365 现场），别写"2-4 分钟"骗人
    if is_h3:
        # 【#377】按档位给耗时提示。旧代码只有 turbo / 其它两档，于是 6 步档（已摘除）、
        # turbo8（8 步）、w6a8、ref2va 全被写成"int8 全量 25 步" —— 与实际步数不符，
        # 用户在进度条上看到的说明是错的。这里按 key 分开写。
        # 【#429p】原 pika6 两档的条目已随档位一起摘掉（留着会让人以为还能选）。
        _EST = {
            "vid_h3_turbo": "turbo 4 步，热态 2-4 分钟/条；冷启换页时 15-40 分钟",
            "vid_h3_turbo8": "turbo 8 步，约 turbo 的 2 倍耗时（收敛更稳）",
            "vid_h3_w6a8": "w6a8 6bit 底模（14.9G，比 int8 少换页）",
            "vid_h3_r2v": "参考生视频：多 8 张参考图的 VAE 编码，比 i2v 慢一档",
            "vid_h3_ref2va": "参考生视频（ref2va 专用底模 + AddGuide 锁首帧）：多参考图编码，比 i2v 慢一档",
            "vid_h3_ref2va_lora4": "参考生视频（ref2va 底模 + 官方 4 步蒸馏 LoRA + 锁首帧）：约 2-4 分钟/条（#385c 实测 2 分 40 秒）",
            "vid_h3_ref2va_w6a8": "参考生视频（ref2va 6bit 底模）：省 24% 权重量，速度与 int8 同量级",
            "vid_h3_pi2": "pi-H3 二步 DWD（草稿档，最快）",
            "vid_h3_pi4": "pi-H3 四步 DWD（质量档）",
        }
        est = _EST.get(model_key, "int8 全量 25 步，建议 turbo 档（换页久，可调 models.h3_long_side 降分辨率）")
    else:
        # wan21 480p 4 步在 8G 卡上实测单步近千秒（#118 现场：40 分钟才走完 3/4 步），
        # 写"2-4 分钟/条"会让用户以为卡死。已取消总时长上限，慢就让它慢慢跑。
        _EST = {
            "vid_wan22_ti2v5b_4s": "TI2V-5B 4 步 turbo（5B 单模型 24fps；fp16 9.3G 在 8G 卡上靠换页，首条最慢）",
            "vid_ltx23_distilled": "LTX-2.3 22B distilled（25fps，原生音频 latent）",
        }
        est = _EST.get(model_key, "单条 30-60 分钟，低显存换页，无总时长上限")
    # 【#429p】余量告警：标称耗时只在机器空载时成立。同一档 turbo 实测 124 帧 427.6s
    # （采样期最低空闲 0.86G）vs 56 帧 290.1s（最低 0.37G），按帧算慢 53%。
    # 这里读一次 vram_free，余量不足就把告警挂进进度文案——比事后"怎么这么慢"有用。
    _vw = ""
    try:
        _st = await comfy.system_stats()
        _free_gb = float((_st.get("devices") or [{}])[0].get("vram_free") or 0) / 1024 ** 3
        _vw = vram_cost_warning(_free_gb, model_key)
        if _vw:
            logger.warning("[#429p] %s", _vw)
    except Exception as e:
        logger.info("[#429p] 读显存余量失败（不影响出片）：%s", e)
    _vw_s = f"｜{_vw}" if _vw else ""
    update_progress(db, task, 0.3, f"{model_key} 推理中（8G 显存{est}）{_vw_s}")

    def _vid_progress(value: int, max_step: int):
        """采样步进（ComfyUI /ws）：0.30 → 0.85，界面不再整段不动。"""
        frac = min(1.0, value / max_step) if max_step else 0.0
        update_progress(db, task, 0.3 + 0.55 * frac,
                        f"{model_key} 采样 {value}/{max_step}（8G 显存{est}）{_vw_s}")

    save_root = ASSETS_ROOT / str(shot.project_id) / "shots"
    try:
        out = await comfy.run(wf, filename_prefix=f"drama_studio/p{shot.project_id}_s{shot.idx}_video",
                              save_root=save_root, timeout=0, on_progress=_vid_progress)
    except Exception as e:
        try:
            from .prompt_bank import reinforce_on_error
            reinforce_on_error(family, prompt, e)   # 自强化：失败弱化命中词块（基础设施故障不计）
        except Exception:
            pass
        raise
    try:
        from .prompt_bank import reinforce_from_prompt
        reinforce_from_prompt(family, prompt, ok=True)        # 自强化：成功强化命中词块
    except Exception:
        pass
    await comfy.free_memory()
    if not out:
        raise ComfyUIError("视频生成没有返回文件，检查 SaveVideo 节点")

    shot.video_path = str(out[0])

    # 【#354】把这条片的采样配方记在片旁边（步数/采样器/调度器/是否带 turbo LoRA）。
    # 区间重拍必须和出原片走同一条 sigma 链，否则窗口内外光影、颗粒会跳；配方落 sidecar，
    # 重拍时直接读，不靠猜"这镜当时是几档出的"。
    try:
        _bs = next((n for n in wf.values() if n.get("class_type") == "BasicScheduler"), {})
        _ps = next((n for n in wf.values() if n.get("class_type") == "pi-Flow Scheduler"), {})
        _ks = next((n for n in wf.values() if n.get("class_type") == "KSamplerSelect"), {})
        _lo = next((n for n in wf.values() if n.get("class_type") == "LoraLoaderModelOnly"), None)
        _ad = next((n for n in wf.values() if n.get("class_type") == "Load LakonLab Adapter"), None)
        _ms = next((n for n in wf.values() if n.get("class_type") == "ManualSigmas"), {})
        _ms_sig = ((_ms or {}).get("inputs") or {}).get("sigmas") or ""
        _steps = (_bs or _ps).get("inputs", {}).get("steps")
        if _steps is None and _ms_sig:
            # 【#383】ManualSigmas 档没有 BasicScheduler，步数 = sigma 断点数 - 1。
            # 【#429p】pika6 两档摘除后暂时没有档位走这条分支，但 sidecar 记账逻辑与
            # 区间重拍复现都靠它（以后接别的死步数蒸馏档还得用），保留不删。
            _steps = max(1, len([x for x in str(_ms_sig).replace(",", " ").split() if x]) - 1)
        _recipe = {
            "model_key": model_key,
            # 【#360】pi-H3 档没有 BasicScheduler（走 pi-Flow Scheduler 的少步 sigma 链），
            # 步数必须从 pi 节点读，否则 sidecar 会写死 25 步，后续重拍/复现全错。
            "steps": int(_steps or 25),
            "scheduler": (_bs.get("inputs") or {}).get("scheduler") or (
                "pi-flow" if _ps else ("manual-sigmas" if _ms_sig else "simple")),
            "sampler": (_ks.get("inputs") or {}).get("sampler_name", "res_multistep"),
            "lora": ((_lo or {}).get("inputs") or {}).get("lora_name"),
            "adapter": ((_ad or {}).get("inputs") or {}).get("adapter_name"),
            "seed": seed, "length": length, "fps": fps,
        }
        Path(shot.video_path).with_suffix(".json").write_text(
            json.dumps(_recipe, ensure_ascii=False, indent=1), "utf-8")
    except Exception as e:
        logger.warning("[#354] 视频配方 sidecar 落盘失败（不影响出片）：%s", e)

    # ── 程序化元素特效（fx_engine）──────────────────────────────────
    # 为什么不在提示词里"让模型画雨"：Wan/Qwen 画的雨丝每帧形状都在变，
    # 连起来就是闪烁糊片。这里改成出片后逐帧合成确定性图层，雨丝/闪电按
    # 物理量演化，帧间只平移不下抖动。只叠"不需要锚点"的环境层（雨雾雷电、
    # 火光烘光），局部火焰/爆炸要主体位置，本工程没有分割深度链路，不接。
    try:
        fx_cfg = app_settings.load().get("fx") or {}
    except Exception:
        fx_cfg = {}
    if fx_cfg.get("enabled", True):
        try:
            from . import fx_engine
            from .vfx_vocab import detect_vfx
            from ..config import FFMPEG as _ff_bin
            fx_keys = detect_vfx(getattr(shot, "vfx_type", "") or "",
                                 getattr(shot, "vfx_note", "") or "",
                                 getattr(shot, "subject_action", "") or "",
                                 getattr(shot, "blocking", "") or "",
                                 getattr(shot, "atmosphere", "") or "",
                                 getattr(shot, "sfx", "") or "")
            fx_w, fx_h = _res(project)
            fx_layers = fx_engine.layers_for_keys(fx_keys, fx_cfg)
            _model_only = bool(fx_cfg.get("model_only", True))
            if _model_only:
                # 【#197】特效交给模型：程序层不再生成雨雾雷电火光。
                # 这里只记一条日志，让人能确认"是模型画的，不是没生效"。
                if fx_layers:
                    print(f"[#197] 镜 {shot.id} 特效交由模型绘制，程序层跳过："
                          f"{','.join(x.get('kind', '') for x in fx_layers)}", flush=True)
                fx_layers = []
            # ── 室内不下雨（#182）─────────────────────────────────────────
            # 雨丝是"人站在雨里"的表达。室内镜直接叠满屏雨，等于在车厢里下雨——
            # 这是"背景凭空加元素"里最扎眼的一种（项目 8 镜 1 就中过）。
            # 分三种处理：
            #   室外（int_ext=外）→ 原样保留全屏雨；
            #   室内 + 本镜提到窗/玻璃（车窗、雨刷、落地窗）→ 换成玻璃雨痕层
            #     （水珠挂着缓慢下滑，不是斜雨丝），才是"隔着玻璃看雨"；
            #   室内 + 没提窗 → 雨直接去掉，只留雾/闪电等其它层。
            # int_ext 判不出来（空 / INT-EXT 双值）时不动，宁可不改也不瞎猜。
            if fx_layers and _indoor_shot(shot) is True:
                _win = any(w in _shot_text_blob(shot) for w in _WINDOW_WORDS)
                _mode = str(fx_cfg.get("indoor_rain", "glass")).lower()
                _kept, _changed = [], False
                for _ly in fx_layers:
                    if _ly.get("kind") == "lightning":
                        # 室内打闪：闪电劈进车厢，比下雨更离谱。整层去掉。
                        _changed = True
                        logger.info("fx 室内镜 %s：去掉闪电层（int_ext=内）", shot.id)
                        continue
                    if _ly.get("kind") != "rain":
                        _kept.append(_ly)
                        continue
                    _changed = True
                    if _win and _mode != "off":
                        _kept.append({"kind": "rain_glass",
                                      "density": float(fx_cfg.get("rain_glass_density", 0.55))})
                        logger.info("fx 室内镜 %s：全屏雨 → 玻璃雨痕（本镜拍到窗）", shot.id)
                    else:
                        logger.info("fx 室内镜 %s：去掉雨层（int_ext=内，%s）",
                                    shot.id, "未拍到窗" if _win is False else "indoor_rain=off")
                if _changed:
                    fx_layers = _kept
            # 逐镜开关（分镜页勾掉的特效层）。"all" 一刀全关，其余按层名过滤。
            # 必须在每种特效各自判之前算好，否则关了雨雾光晕还是照叠
            _foff = {x.strip() for x in (getattr(shot, "fx_off", "") or "").split(",") if x.strip()}
            _alloff = "all" in _foff
            if _alloff:
                fx_layers = []
            elif _foff:
                # rain_glass 也是"雨"：用户在前端点掉「雨」时，室内换出来的
                # 玻璃雨痕要一起关，否则关了开关画面里还有水珠
                fx_layers = [x for x in fx_layers
                             if x.get("kind") not in _foff
                             and not (x.get("kind") == "rain_glass" and "rain" in _foff)]
            # 镜头光晕（#177）：强光直射镜头才有。位置/颜色从这一镜的文字里认
            # （拆解写的 flare 描述优先，其次 light / atmosphere / vfx_note）。
            # 光晕本身是镜片组对强光的反应，模型画不出来，只能程序叠。
            flare_plan = None
            if (not _model_only) and fx_cfg.get("flare_enabled", True) and not _alloff \
                    and "flare" not in _foff:
                from .lens_flare import plan_flare
                _fl_txt = " ".join(str(getattr(shot, k, "") or "") for k in
                                   ("flare", "light", "atmosphere", "vfx_note", "vfx_type"))
                flare_plan = plan_flare(_fl_txt, fx_cfg,
                                        w=int(fx_w), h=int(fx_h)) if fx_w else None
                if flare_plan:
                    fx_layers = list(fx_layers) + [{"kind": "flare", "plan": flare_plan}]
            # 冲击力设计（#173）：只有打斗镜才对齐命中时刻。顿帧/闪白/震屏/拉伸
            # 全是帧间节奏处理，扩散模型逐帧独立生成根本做不出来，写提示词只会乱抖，
            # 所以动作编排留在提示词里，冲击的"表达"在这里做。
            impact = None
            if (not _model_only) and fx_cfg.get("impact_enabled", True) and not _alloff \
                    and "impact" not in _foff:
                impact = impact_plan(shot, fx_cfg)
            # 光影连续性（#175）：帧级去闪烁 + 色偏回正。i2v 每帧重新猜曝光，
            # 提示词压不住，只能在成片这一层做。默认开，可在 settings.fx 关。
            light = None
            if fx_cfg.get("light_lock", True) and not _alloff and "light" not in _foff:
                light = {"max_gain": float(fx_cfg.get("light_max_gain", 0.10)),
                         "slew": float(fx_cfg.get("light_slew", 0.15)),
                         "tint": float(fx_cfg.get("light_tint", 0.5)),
                         "segment": bool(fx_cfg.get("light_segment", True))}
            # 接触动力学（#176）：抓握/落地/推门的受力。plan_contact 内部会让位于冲击镜
            # （一镜里既闪白又下沉又震屏，只会糊成一团什么都看不出）
            contact = None
            if (not _model_only) and fx_cfg.get("contact_enabled", True) and not _alloff \
                    and "contact" not in _foff:
                from .contact_fx import plan_contact
                contact = plan_contact(shot, fx_cfg, impact=impact,
                                       w=int(fx_w), h=int(fx_h))
            if fx_layers or impact or light or contact:
                # 【#197】命名区分：只有真正"往画面里加了东西"才叫 _fx。
                # 现在程序层停用，绝大多数镜只剩 light（去闪烁），产物再叫 _fx
                # 会让人误以为特效还在跑（也让人分不清"没生效"和"已改成模型画"）。
                _has_content = bool(fx_layers or impact or contact or flare_plan)
                dst = str(Path(out[0]).with_name(
                    Path(out[0]).stem + ("_fx.mp4" if _has_content else "_lc.mp4")))
                _tag = "/".join(x["kind"] for x in fx_layers) or ""
                if impact:
                    _tag = (_tag + "+冲击顿帧").strip("+")
                if light:
                    _tag = (_tag + "+光影稳定").strip("+")
                if contact:
                    _tag = (_tag + f"+接触{contact['kind']}").strip("+")
                if flare_plan:
                    _tag = (_tag + f"+光晕{flare_plan['kind']}").strip("+")
                if not _has_content:
                    _tag = _tag or "仅光影稳定"
                update_progress(db, task, 0.90, f"后期处理（{_tag}）")
                fx_engine.composite_video(out[0], dst, fx_layers, w=fx_w, h=fx_h,
                                          fps=int(fps), ffmpeg=str(_ff_bin),
                                          impact=impact, light=light, contact=contact)
                out = [dst]
                # 【必须写回】不写回的话镜头卡指的永远是**没特效的原片**，
                # 磁盘上多一个 _fx.mp4 没人看——#173/#175/#176/#177 全部白做，
                # 而且不报错。这是和 fps 错位同级的"静默失效"。
                shot.video_path = str(dst)
                logger.info("后期处理 %s -> %s（%s）", shot.id, Path(dst).name, _tag)
        except Exception as e:      # 特效层是增强，失败不能毁掉刚跑出来的片
            logger.warning("fx 合成失败（保留原片）：%s", e)

    # 【#328】时长对齐（逐镜）：单帧 i2v 为了不跑飞被 49 帧封顶（16fps≈3.06s），
    # 拆解里 4-5s 的镜只剩 3 秒；成片是"按视频真实长度拼"的，于是整集越拼越短、
    # 台词节拍和 SRT 也跟着整体前移。这里出片后直接把片子拉到声明的 duration
    # （setpts 重定时，动作节奏等比还原，不补静止帧），只做"变短"的方向，
    # 最多拉长 1.75 倍，防止把 2s 硬撑成 5s 那种慢动作。
    _retimed = None
    try:
        from .voice_service import _ffprobe_duration as _probe_dur
        _want = float(shot.duration or 0) or float(duration or 0)
        _got = _probe_dur(Path(out[0]))
        if _want and _got and (_want - _got) > 0.25 and _want <= _got * 1.75:
            from ..config import FFMPEG as _ff2
            _rt = Path(out[0]).with_name(Path(out[0]).stem + "_rt.mp4")
            _r = subprocess.run([str(_ff2), "-y", "-v", "error", "-i", str(out[0]),
                                 "-filter:v", f"setpts=PTS*{_want / _got:.6f}",
                                 "-r", str(int(fps)), "-an",
                                 "-c:v", "libx264", "-preset", "veryfast",
                                 "-crf", "18", "-pix_fmt", "yuv420p", str(_rt)],
                                capture_output=True, text=True)
            if _r.returncode == 0 and _rt.exists() and _rt.stat().st_size > 1024:
                _retimed = {"from": round(_got, 2), "to": round(_want, 2)}
                out = [str(_rt)]
                shot.video_path = str(_rt)
                update_progress(db, task, 0.96,
                                f"时长对齐 {_got:.2f}s → {_want:.2f}s")
            else:
                logger.warning("时长对齐失败（保留原片）：%s", (_r.stderr or "")[-300:])
    except Exception as _e:      # 对齐是增强，失败不能毁掉刚跑出来的片
        logger.warning("时长对齐异常（保留原片）：%s", _e)

    shot.status = "video_ready"
    _meta = {"shot_id": shot.id, "episode_id": shot.episode_id, "shot_idx": shot.idx,
             "model_key": model_key, "weight": model.get("weight"), "family": family,
             "retime": _retimed,
             "fps": fps, "frames": length, "duration_s": round(length / float(fps), 2),
             "duration_requested": duration, "width": int(w) if is_h3 else None,
             "height": int(h) if is_h3 else None, "end_frame": bool(end_name),
             "first_frame": Path(shot.first_frame_path).name if shot.first_frame_path else "",
             "end_frame_file": Path(shot.end_frame_path).name if end_name else "",
             "video_prompt": _sent_prompt, "video_sampling": app_settings.get("models", "video_sampling", "flow"),
             "seed": seed, "control_depth": _ctrl_rel,
             # 【#379】参考生视频实际挂了几张图（0 = 退回纯 i2v），查片时不用再翻 ComfyUI history
             "ref_images": _r2v_refs}
    _write_meta_sidecar(out[0], _meta)
    db.add(AssetImage(project_id=shot.project_id, kind="shot_video",
                      file_path=str(out[0]), prompt=_sent_prompt,
                      meta_json=json.dumps(_meta, ensure_ascii=False)))
    db.commit()
    update_progress(db, task, 1.0, "成片写入镜头卡")
    return {"shot_id": shot.id, "video_path": str(out[0]), "frames": length}


def _rollback_video_ledger(db, shot_id: int, prev: dict) -> None:
    """【#429t】分段中断（异常或取消）后，把镜头卡的成片账本还原成上一版。

    只还原 `video_path` / `duration` / `status` 三个字段——提示词、首帧这些分段没碰过。
    半成品文件**不删**：它在磁盘上还能人工翻看，只是不再被账本指向；
    真正的"删文件"属于清理动作，不该藏在异常收尾里悄悄做。
    """
    try:
        db.rollback()                 # 先丢掉中断时未提交的半成品写
        db.expire_all()
        s = db.get(Shot, shot_id)
        if s is None:
            return
        if (s.video_path or "") != (prev.get("video_path") or ""):
            s.video_path = prev.get("video_path") or ""
            if prev.get("duration") is not None:
                s.duration = prev["duration"]
            if prev.get("status"):
                s.status = prev["status"]
            db.commit()
            logger.warning("[#429t] 分段中断：shot %s 的成片账本回滚为 %s",
                           shot_id, s.video_path or "（空）")
    except Exception as e:            # 回滚失败不能掩盖原始异常
        logger.exception("[#429t] 分段中断回滚失败：%s", e)


async def _generate_shot_video_segments(db, task, params: dict, plan: dict) -> dict:
    """【#429s】长镜分段生成：首段走 generate_shot_video，后续段走 extend_shot_video。

    为什么这么拼而不是新写一个采样器：`extend_shot_video` 已经是"取本镜末帧 → i2v →
    concat demuxer 无损拼接"的成熟链路（参数不一致还会回退重编码），分段只要把
    "每段几秒"喂进去即可。显存占用、档位回落、sidecar 记账、进度文案全都沿用同一套。

    代价要说清：**总耗时 ≈ 段数 × 单段耗时**，15s 三段就是三次采样，不是一次。
    """
    shot = db.get(Shot, params["shot_id"])
    seconds = list(plan["seconds"])
    n = len(seconds)
    logger.info("[#429s] s%s 长镜分段：%ss → %d 段 %s", getattr(shot, "idx", "?"),
                plan["total"], n, seconds)

    first = seconds[0]
    update_progress(db, task, 0.05, f"长镜分段 1/{n}（{first}s，共 {plan['total']}s）")
    await generate_shot_video(db, task, {**params, "duration": first, "_seg_part": True})
    model_key = task.model_key

    # 【#429t】段间连续性锚：每段都显式声明"同一条长镜、不许切、不许往后退"。
    # 上一轮冒烟的景别漂移（段3 从特写拉回全身）就是缺这句话。
    cont = segment_continuity_clause(shot) if n > 1 else ""

    for i, sec in enumerate(seconds[1:], start=2):
        update_progress(db, task, min(0.95, 0.05 + 0.9 * (i - 1) / max(1, n)),
                        f"长镜分段 {i}/{n}（续写 {sec}s，末帧接力）")
        await extend_shot_video(db, task, {"shot_id": shot.id, "seconds": sec,
                                          "model_key": model_key, "_seg_part": True,
                                          "continuity": cont})

    db.refresh(shot)
    # 账本跟着成片走：出的是 15.5s 的片子，`shots.duration` 还写着 3s 就自相矛盾
    # （#429s 冒烟实测：shot 609 duration=3、成片 15.53s，靠 EDL 兜底才没被切短）。
    if int(shot.duration or 0) != int(plan["total"]):
        shot.duration = int(plan["total"])
        db.flush()
    update_progress(db, task, 1.0, f"长镜 {plan['total']}s 完成（{n} 段拼接）")
    return {"shot_id": shot.id, "video_path": shot.video_path, "segments": n,
            "segment_seconds": seconds, "seconds": plan["total"],
            "clamped_from": plan["total"], "model_key": model_key}


GRID_SHOTS = [
    "full body wide shot, center composition",
    "medium shot from waist up, slight low angle",
    "close-up on face, shallow depth of field",
    "over-the-shoulder shot from behind the subject",
    "side profile view, subject facing left",
    "high angle looking down",
    "low angle looking up, dramatic",
    "wide establishing shot with the subject small in frame",
    "three-quarter view, subject facing right",
]


async def generate_grid_storyboard(db, task, params: dict) -> dict:
    """九宫格候选构图（仅动漫/国潮/3D）：9 格逐张生成再拼联系表。

    为什么不一次性让底模画 "3x3 宫格"：SDXL 对面板布局服从度很差，实测会出多人叠影、
    脸和服装每格都不一样。逐格生成 + 同角色词 + 固定 seed 血统，再做 3x3 联系表，
    既保证一致性，每格本身也是可直接用的 480x832 首帧候选。
    """
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    project = db.get(Project, shot.project_id)
    preset = (project.style_preset if project else "") or "anime_2d"
    genre = (getattr(project, "genre", "") if project else "") or ""
    if style_family(preset) not in ("anime", "paint", "3d"):
        raise RuntimeError("九宫格只对动漫/国潮/3D 风格开放（写实风格分辨率损耗大，建议关掉宫格）")
    if not shot.image_prompt:
        raise RuntimeError("镜头首帧提示词为空，先点「重组装提示词」")

    _grid_fam = style_family(preset)
    try:
        model_key, model = await pick_model("grid9", "low",
                                            model_key=ref_image_key(_grid_fam),
                                            style_family=_grid_fam,
                                            allowed_families=frozenset(("sdxl",)))
    except RuntimeError:
        # 写实族选中的 RealVisXL 没有 grid9 角色（九宫格模板是 SDXL 动漫拼版），
        # 面板把参考生图指向非宫格档时不能让整条任务 failed —— 退到注册表里带 grid9 的 SDXL 档。
        model_key, model = await pick_model("grid9", "low",
                                            style_family=_grid_fam,
                                            allowed_families=frozenset(("sdxl",)))
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]

    comfy = ComfyUIAdapter()
    save_root = ASSETS_ROOT / str(shot.project_id) / "shots"
    w, h = _res(project)
    base_seed = random.randint(0, 2**31 - 1)

    cells = []
    ref = None if params.get("use_ref") is False else _char_ref_path(db, shot)
    for i, spec in enumerate(GRID_SHOTS):
        update_progress(db, task, 0.1 + 0.08 * i, f"宫格 {i + 1}/9：{spec.split(',')[0]}")
        prompt_i = f"{shot.image_prompt}, {spec}"
        prefix = f"drama_studio/p{shot.project_id}_s{shot.idx}_g{i + 1}"
        out = None
        if ref:
            # 宫格也用 IPAdapter 锁脸：9 格构图不同、但必须是同一张脸
            try:
                out = await _ipa_gen(comfy, model, prompt_i,
                                    _shot_neg("shot_first_frame", preset,
                                              negative_for(preset, beauty=_beauty_of(project)),
                                              genre=genre), ref, w, h,
                                     base_seed + i, 22, 6.0,
                                     float(params.get("ipa_weight", 0.65)), save_root,
                                     prefix, timeout=600)
            except Exception:
                out = None
        if out:
            cells.append(str(out[0]))
            continue
        overrides = {
            "positive_text": prompt_i,
            "negative_text": _shot_neg("shot_first_frame", preset,
                                       negative_for(preset, beauty=_beauty_of(project)),
                                       genre=genre),
            "EmptyLatentImage.width": w,
            "EmptyLatentImage.height": h,
            "KSampler.seed": base_seed + i,
            "KSampler.steps": 22,
            "KSampler.cfg": 6.0,
        }
        if model.get("family") == "sdxl":
            overrides["CheckpointLoaderSimple.ckpt_name"] = model["weight"]
        wf_i = comfy.apply_overrides(comfy.load_template(GRID_WF), overrides)
        out = await comfy.run(wf_i, filename_prefix=prefix, save_root=save_root, timeout=600)
        if out:
            cells.append(str(out[0]))

    if not cells:
        raise ComfyUIError("宫格候选一张都没生成出来")

    update_progress(db, task, 0.85, "拼 3x3 联系表")
    from PIL import Image
    sheet = Image.new("RGB", (w * 3, h * 3), (24, 24, 24))
    for i, p in enumerate(cells[:9]):
        img = Image.open(p).convert("RGB").resize((w, h), Image.LANCZOS)
        sheet.paste(img, ((i % 3) * w, (i // 3) * h))
    sheet_path = save_root / f"p{shot.project_id}_s{shot.idx}_gridsheet.png"
    sheet.save(sheet_path)

    db.add(AssetImage(project_id=shot.project_id, kind="grid9", file_path=str(sheet_path),
                      prompt=shot.image_prompt,
                      meta_json=json.dumps({"shot_id": shot.id, "cells": cells},
                                           ensure_ascii=False)))
    db.commit()
    update_progress(db, task, 1.0, "宫格与 9 格候选写入资产库")
    return {"shot_id": shot.id, "grid_path": str(sheet_path), "cells": cells}


async def pick_grid_cell(db, task, params: dict) -> dict:
    """把某格宫格候选直接设为本镜首帧。params: shot_id, cell_path"""
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    cell = params["cell_path"]
    if not Path(cell).exists():
        raise RuntimeError("宫格候选文件不存在")
    shot.first_frame_path = cell
    shot.status = "first_ready"
    db.commit()
    return {"shot_id": shot.id, "first_frame_path": cell}


# ---------- 视频续写 / 镜头接力（末帧驱动的连贯性） ----------
# 原理（对齐 FLF/续写范式）：视频生成模型只能看到首帧（或首尾帧），跨镜头/跨段的
# 画面一致性靠"上一段的真实末帧"作为下一段的起点来保证，而不是靠提示词重新想象。
# 两级应用：
# - 镜间接力：上镜尾帧/视频末帧 → 下镜首帧 img2img（denoise 低，保留构图光影，仅按
#   下镜提示词微调内容）——解决"每镜独立生成，镜头间构图光影跳变"；
# - 镜内续写：本镜视频末帧 → 再生成一段 i2v → ffmpeg 无损拼接——解决"单镜 5s 上限"。

import subprocess  # noqa: E402
from datetime import datetime  # noqa: E402
from ..config import FFMPEG  # noqa: E402


def _ffmpeg(args: list[str]) -> None:
    proc = subprocess.run([str(FFMPEG), "-y", "-loglevel", "error", *args],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg 失败: {proc.stderr[-300:]}")


def _video_meta(path) -> tuple[float, float, int, int]:
    """解析 (duration, fps, w, h)。本机 ffprobe 不在 PATH，统一从 ffmpeg 的 banner 里抠。"""
    import subprocess
    from ..config import FFMPEG as _ff
    try:
        p = subprocess.run([str(_ff), "-hide_banner", "-i", str(path)],
                           capture_output=True, text=True, timeout=60)
    except Exception:
        return 0.0, 0.0, 0, 0
    err = (p.stderr or "") + (p.stdout or "")
    dur = 0.0
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    fps = 0.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*fps", err)
    if m:
        fps = float(m.group(1))
    w = h = 0
    m = re.search(r",\s*(\d{2,5})x(\d{2,5})[\s,\[]", err)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
    return dur, fps, w, h


def _seam_soften_enabled() -> bool:
    try:
        return str(app_settings.get("models.seam_soften", "on")).lower() not in ("off", "0", "false", "no")
    except Exception:
        return True


def _soften_seam(video: Path, seam_s: float, span: int = 1) -> bool:
    """【#429t】接缝柔化：在 seam_s 处把 span*2+1 帧向两侧锚帧线性过渡。

    为什么值得做：task 388 真机量化 5.18s 接缝单帧差 15.36（p90 的 1.04 倍，全场最跳），
    归因脚本证明跳变主要是构图/姿态变化（只补亮度 13.36、逐通道对齐 13.69，都无效）；
    接缝 3 帧过渡（span=1）实测 15.36→8.03，第二处 7.13→6.61，目视无鬼影。
    代价：整条重编码一次（544×960 约 2–4 s/条；不做这段就只有一次无损 copy）。
    任何一步不满足就原样返回 False，调用方继续用未柔化的成片 —— 不许因此失败。
    """
    import subprocess
    dur, fps, W, H = _video_meta(video)
    if not (dur and fps and W and H):
        return False
    # 编码器：优先 imageio-ffmpeg 自带（有 libx264）；否则退回 config.FFMPEG 的 mpeg4
    from ..config import FFMPEG as _ff
    exe, venc = str(_ff), ["-c:v", "mpeg4", "-q:v", "3"]
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        venc = ["-c:v", "libx264", "-crf", "16", "-preset", "medium"]
    except Exception:
        pass
    # 【坑】rawvideo 输入默认按 25fps 解释，再给 `-r 24.13` 就会触发一次时间重采样
    # （ffmpeg 丢/补帧），帧数看着没变、内容却整体错位——实测远端帧差从 0.7 涨到 2.8。
    # 所以先用真实帧数反推精确帧率，输入端 `-framerate` 与输出端 `-r` 写成同一个数，
    # 重采样退化成恒等，帧 1:1 通过。
    n = 0
    try:
        pr = subprocess.run([exe, "-hide_banner", "-i", str(video), "-f", "null", "-"],
                            capture_output=True, text=True, timeout=300)
        found = re.findall(r"frame=\s*(\d+)", (pr.stderr or "") + (pr.stdout or ""))
        n = int(found[-1]) if found else 0
    except Exception:
        n = 0
    if n < 4:
        return False
    fps = n / dur
    k = int(round(seam_s * fps))
    lo, hi = k - span, k + span
    if lo < 1 or hi > n - 2:
        return False
    fsz = (W * H * 3) // 2     # yuv420p 裸帧：直接插值 yuv，省掉 rgb↔yuv 的色域来回（会整体偏色）
    try:
        import numpy as np
    except Exception:
        np = None
    tmp = video.with_name(video.stem + "_seam.mp4")
    rd = wr = None
    try:
        rd = subprocess.Popen([exe, "-v", "error", "-i", str(video),
                               "-f", "rawvideo", "-pix_fmt", "yuv420p", "-"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        wr = subprocess.Popen([exe, "-y", "-v", "error", "-f", "rawvideo",
                               "-pix_fmt", "yuv420p", "-s", f"{W}x{H}",
                               "-framerate", repr(fps), "-i", "-", "-i", str(video),
                               "-map", "0:v:0", "-map", "1:a?", *venc,
                               "-r", repr(fps),
                               "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                               str(tmp)],
                              stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE)
        i, window = 0, []
        while True:
            buf = rd.stdout.read(fsz)
            if not buf or len(buf) < fsz:
                break
            if i < lo or i > hi:
                wr.stdin.write(buf)
            else:
                window.append(buf)
                if i == hi:
                    a, b = window[0], window[-1]
                    cnt = len(window) - 1
                    if np is not None:
                        fa = np.frombuffer(a, np.uint8).astype(np.float32)
                        fb = np.frombuffer(b, np.uint8).astype(np.float32)
                        for j, _f in enumerate(window):
                            w = j / cnt
                            wr.stdin.write((fa * (1 - w) + fb * w).astype(np.uint8).tobytes())
                    else:
                        for j, _f in enumerate(window):
                            w = j / cnt
                            wr.stdin.write(bytes(int(a[p] * (1 - w) + b[p] * w)
                                                 for p in range(fsz)))
                    window = []
            i += 1
        wr.stdin.close()
        rc = wr.wait(timeout=300)
        if rc != 0 or window:
            return False
    except Exception:
        logger.warning("[#429t] 接缝柔化失败，保留未柔化成片", exc_info=True)
        return False
    finally:
        for pr in (rd, wr):
            try:
                if pr and pr.poll() is None:
                    pr.kill()
            except Exception:
                pass
    if tmp.exists() and tmp.stat().st_size > 0:
        tmp.replace(video)
        return True
    return False


def _extract_last_frame(video_path: str, out_png: Path) -> Path:
    """取视频最后一帧（-sseof 从尾部回退 0.3s 保证落在末帧上）。"""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    _ffmpeg(["-sseof", "-0.3", "-i", video_path, "-frames:v", "1", "-update", "1",
             str(out_png)])
    if not out_png.exists() or out_png.stat().st_size == 0:
        raise RuntimeError(f"末帧提取失败：{video_path}")
    return out_png


def _chain_source_frame(db, shot: Shot, save_root: Path) -> tuple[str, str]:
    """接力源帧：优先显式尾帧（FLF 生成的落幅），否则从已生成视频提取真实末帧。"""
    if shot.needs_end_frame and shot.end_frame_path and Path(shot.end_frame_path).exists():
        return str(shot.end_frame_path), "end_frame"
    if shot.video_path and Path(shot.video_path).exists():
        png = save_root / f"p{shot.project_id}_s{shot.idx}_lastframe.png"
        _extract_last_frame(shot.video_path, png)
        return str(png), "video_last_frame"
    raise RuntimeError("上镜没有尾帧也没有视频，先点「尾帧」或「视频」再接力")


async def chain_shot_frame(db, task, params: dict) -> dict:
    """镜头接力：上镜末帧 → 下镜首帧（承接构图/光影/人物外观）。

    params: {shot_id(上镜), strength?}
    下一镜 = 同集 idx+1。

    【2026-12-08 重构】原实现是链路之外的"野路子"：自己 pick_model 选 **SDXL scene 模型**
    再 _img2img denoise 0.35，既不是 img_qwen_image，也不喂角色脸/立绘参考图。
    结果就是项目 7 这一整批首帧：资产板是 2.5D 厚涂，接力出来的是 SDXL 的另一套画风，
    且 denoise 0.35 把上一镜的构图整个搬过来（s1 双手捧纸特写 → s2 全景被画成同一张手部特写）。
    现在统一委托给 generate_shot_frame(chain_from_prev=True)：走 Qwen 通道，
    参考图仍按资产板取，denoise 由 QWEN_CHAIN_DENOISE 控制，景别/画风都在同一条链上。
    """
    src = db.get(Shot, params["shot_id"])
    if not src:
        raise RuntimeError("上镜不存在")
    dst = db.scalars(select(Shot).where(Shot.episode_id == src.episode_id,
                                        Shot.idx == src.idx + 1)).first()
    if not dst:
        raise RuntimeError("没有下一镜（本镜已是最后一镜）")
    if not dst.image_prompt:
        raise RuntimeError(f"镜头 #{dst.idx} 的首帧提示词为空，先「重组装提示词」")
    return await generate_shot_frame(db, task, {
        "shot_id": dst.id, "frame_type": "first",
        "ipa_weight": params.get("ipa_weight"),
        "chain_from_prev": True,
    })


# ---------- 转场镜（方案二，可选开关）：场景切换边界双帧 i2v 过渡 ----------

# 转场机制提示词（Domer/Versely：双端首尾帧约束 + 明确的过渡机制词，避免糊状叠化）
_TRANSITION_MECHANISM = {
    "whip_pan": "rapid whip pan sweeping from the previous scene into the new scene, "
                "heavy motion blur at the seam, blur settling into a sharp new frame",
    "object_pass": "a foreground silhouette sweeps across the frame and briefly blocks "
                   "the view, revealing the new scene as it passes",
    "light_flash": "a burst of light blooms over the frame and fades, revealing the new scene",
    "match_cut": "smooth morphing transition where the composition geometry carries over "
                 "into the new scene",
    "generic": "the camera moves continuously as the scene transforms smoothly into a new location",
}


def transition_clip_path(project_id: int, from_idx: int, to_idx: int) -> Path:
    """转场镜产物规范路径（成片拼接按此查找边界转场镜）。"""
    return ASSETS_ROOT / str(project_id) / "shots" / f"transition_s{from_idx}_s{to_idx}.mp4"


async def generate_transition_clip(db, task, params: dict) -> dict:
    """转场镜：上镜末帧（A）→ 双帧 i2v → 下镜首帧（B），1-2s 过渡镜。

    Domer 方法论：双端都锁帧时生成的过渡几乎不可见；桥接镜 1-2 秒足够，
    太长会漂移。params: {from_shot_id, to_shot_id, mechanism?}
    """
    src = db.get(Shot, params["from_shot_id"])
    dst = db.get(Shot, params["to_shot_id"])
    if not src or not dst:
        raise RuntimeError("边界镜头不存在")
    if dst.project_id != src.project_id or dst.episode_id != src.episode_id:
        raise RuntimeError("边界镜头必须同集相邻")

    project = db.get(Project, src.project_id)
    save_root = ASSETS_ROOT / str(src.project_id) / "shots"
    update_progress(db, task, 0.1, "提取上镜末帧（尾帧 > 视频末帧）")
    src_frame, src_kind = _chain_source_frame(db, src, save_root)
    if not dst.first_frame_path or not Path(dst.first_frame_path).exists():
        raise RuntimeError(f"下镜 #{dst.idx} 缺首帧，先生成它再出转场镜")

    # 参考生视频档（面板可切换，模板与节点名完全不同，overrides 必须按档分派）：
    #   · vid_h3_turbo  → video_h3_turbo.json，MiniMaxH3ImageToVideo + 24fps 音视频 latent；
    #   · vid_wan22_flf_q4 → i2v_first_last.json，WanFirstLastFrameToVideo + 双 KSamplerAdvanced
    #     （High/LowNoise 各一）+ 16fps。转场是 1–2s 过渡件，两档都够快。
    # 【#385】ref2va 档的模板是 MiniMaxH3ReferenceToVideo —— **没有 first_frame/last_frame
    # 输入**（只有 <Picture N> 参考图），转场要的是"两端都锁帧"，套它等于主动丢掉双帧约束，
    # 而且 25 步无 LoRA 比 turbo 慢 6 倍。所以转场镜遇到 ref2va/r2v 家族一律改派 turbo 模板：
    # 转场镜本来就是纯过渡（双端已由相邻镜锁死），不需要参考图，速度优先。
    rv = ref_video_model()
    if rv not in REF_VIDEO_MODELS:
        rv = "vid_h3_turbo"
    model_key, model = await pick_model("video", None, rv)
    if model_key not in REF_VIDEO_MODELS:
        # pick_model 可能因档位不可用回退到别的视频档：回退档的模板/方言/帧数网格都不一样，整条按 H3 走。
        model_key = "vid_h3_turbo"
        model = (registry().get("models") or {}).get(model_key) or model
    if model_key in _R2V_FAMILY:
        logger.info("[#385] 转场镜 %s→%s：%s 是 ReferenceToVideo 架构（无首尾帧输入），改派 turbo 模板",
                    src.idx, dst.idx, model_key)
        model_key = "vid_h3_turbo"
        model = (registry().get("models") or {}).get(model_key) or model
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family") or "minimax_h3"
    wf_name = VIDEO_WF_BY_MODEL[model_key]
    comfy = ComfyUIAdapter()
    wf = comfy.load_template(wf_name)

    fps = _video_fps(model_key, family)
    duration = clamp_duration(max(1, min(2, int(params.get("duration") or 1))), family)
    mech = _TRANSITION_MECHANISM.get(
        (params.get("mechanism") or "").strip().lower(),
        _TRANSITION_MECHANISM["generic"])
    prompt = wrap_video_prompt(
        f"{mech}, smooth cinematic transition between scenes, "
        f"consistent lighting and character appearance", family, duration, has_end_frame=True)

    update_progress(db, task, 0.3, f"双帧过渡推理（s{src.idx}→s{dst.idx}，{duration}s）")
    start_name = await comfy.upload_image(src_frame)
    end_name = await comfy.upload_image(dst.first_frame_path)
    seed = random.randint(0, 2 ** 31 - 1)
    overrides = {
        "LoadImage@0.image": start_name,
        "LoadImage@1.image": end_name,
        "CreateVideo.fps": fps,
    }
    if family == "minimax_h3":
        length = _h3_length(duration)
        w, h = _h3_dims(project)
        overrides.update({
            "MiniMaxH3ImageToVideo.prompt": prompt,
            "MiniMaxH3ImageToVideo.width": w,
            "MiniMaxH3ImageToVideo.height": h,
            "MiniMaxH3ImageToVideo.length": length,
            "RandomNoise.noise_seed": seed,
        })
    else:
        # Wan 双帧（首尾帧）：16fps、帧数 4n+1，画幅取分镜桶并对齐 16；
        # 两个 KSamplerAdvanced（HighNoise/LowNoise）共用一个种子，条件走 WanFirstLastFrameToVideo。
        length = max(17, min(49, int(round(duration * fps / 4.0)) * 4 + 1))
        w, h = _res(project)
        w, h = max(320, w // 16 * 16), max(320, h // 16 * 16)
        neg = dialect_negative(
            family, "low quality, blurry, watermark, text, static freeze, jump cut, "
                    "inconsistent character, flickering")
        overrides.update({
            "positive_text": prompt,
            "negative_text": neg,
            "KSamplerAdvanced@0.noise_seed": seed,
            "KSamplerAdvanced@1.noise_seed": seed,
            "WanFirstLastFrameToVideo.width": w,
            "WanFirstLastFrameToVideo.height": h,
            "WanFirstLastFrameToVideo.length": length,
        })
    overrides.update(video_sampling_overrides(wf))
    wf = comfy.apply_overrides(wf, overrides)
    if family == "minimax_h3":
        wf, _h3x = h3_extras.apply(wf, w, h)   # 【#370/#371】转场镜同一套收尾
    out = await comfy.run(wf, timeout=0, save_root=save_root,
                          filename_prefix=f"drama_studio/p{src.project_id}_trans_{src.idx}_{dst.idx}")
    await comfy.free_memory()
    if not out:
        raise ComfyUIError("转场镜没有返回文件")

    # 产物规范路径：成片拼接按 transition_s{a}_s{b}.mp4 约定查找
    final_path = transition_clip_path(src.project_id, src.idx, dst.idx)
    if Path(out[0]) != final_path:
        final_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out[0], final_path)
    db.add(AssetImage(project_id=src.project_id, kind="transition",
                      file_path=str(final_path), prompt=prompt,
                      meta_json=json.dumps({"from_idx": src.idx, "to_idx": dst.idx,
                                            "from_shot": src.id, "to_shot": dst.id,
                                            "frames": length, "model_key": model_key,
                                            "source": src_kind}, ensure_ascii=False)))
    db.commit()
    update_progress(db, task, 1.0, f"转场镜完成（s{src.idx}→s{dst.idx}）")
    return {"from_idx": src.idx, "to_idx": dst.idx, "path": str(final_path), "frames": length}


async def extend_shot_video(db, task, params: dict) -> dict:
    """镜内续写：本镜视频末帧 → 再生成一段 i2v → ffmpeg 拼接（Wan 无原生续写，
    末帧接力是 ComfyUI 生态标准做法）。params: {shot_id, seconds?(默认 3)}"""
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    if not shot.video_path or not Path(shot.video_path).exists():
        raise RuntimeError("先生成本镜视频再续写")

    project = db.get(Project, shot.project_id)
    model_key, model = await pick_model("video", params.get("prefer_tier"),
                                        params.get("model_key") or default_video_model())
    # 【#429p】同 generate_shot_video：旧任务里带摘除档时换默认档，不让它卡住续写
    if model_key in REMOVED_VIDEO_MODELS:
        _fb = default_video_model()
        logger.warning("[#429p] 续写任务里的档 %s 已摘除，本次改用 %s", model_key, _fb)
        model_key, model = await pick_model("video", None, _fb)
    if (model.get("family") or "") == "ltx":
        # 【#204】LTX 单阶段模板没有尾帧输入，续写靠"末帧接力"接不上它；
        # 回退到单帧 i2v 默认档（Wan2.1 480P），而不是让用户看到一个
        # "模板中不存在节点 class_type=WanFirstLastFrameToVideo" 的报错。
        logger.info("[#204] 续写不支持 ltx 档，回退 vid_wan21_480p（原 %s）", model_key)
        model_key, model = await pick_model("video", None, "vid_wan21_480p")
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]
    family = model.get("family", "wan22")
    wf_name = VIDEO_WF_BY_MODEL.get(model_key, VIDEO_WF)
    is_h3 = family == "minimax_h3"
    samp_prefix = "KSamplerAdvanced" if wf_name == "i2v_first_last.json" else "KSampler"

    fps = _video_fps(model_key, family)
    duration = clamp_duration(int(params.get("seconds") or 3), family)
    if is_h3:
        length = _h3_length(duration)
        w, h = _h3_dims(project)
    else:
        length = max(17, min(81, int(round(duration * fps / 4.0)) * 4 + 1))
        w, h = _res(project)
    save_root = ASSETS_ROOT / str(shot.project_id) / "shots"

    update_progress(db, task, 0.15, "提取视频末帧")
    last_png = _extract_last_frame(shot.video_path,
                                   save_root / f"p{shot.project_id}_s{shot.idx}_extend_seed.png")

    comfy = ComfyUIAdapter()
    wf = comfy.load_template(wf_name)
    start_name = await comfy.upload_image(str(last_png))
    # 续写段提示词：保持人物/场景/运镜基调，仅自然延续动作
    preset = (project.style_preset if project else "") or "anime_2d"
    genre = (getattr(project, "genre", "") if project else "") or ""
    prompt = wrap_video_prompt(shot.video_prompt, family, duration, has_end_frame=False)
    mtok = _motion_video_tokens(shot)
    if mtok and "no morphing" not in prompt:
        prompt = f"{prompt}, {mtok}"
    # 【#429t】分段续写时由调用方传入连续性锚（一条长镜、不许切、不许往后退）；
    # 手动点「续写」不带这个参数，行为与以前逐字一致。
    _cont = (params.get("continuity") or "").strip()
    # 【#429t 真机踩到】这里原来是"拿锚的第一个短语去 prompt 里查重"（照抄 vtok 的写法），
    # 但锚是以 `single continuous take` 开头的，而成片模板里本来就有这句 —— 于是查重永远命中，
    # 锚被整段吃掉，task 384 的段2 推给 ComfyUI 的 prompt 里一句连续性都没有。
    # 改成整段包含判断：只有整条锚真的在，才算已有。
    if _cont and _cont not in prompt:
        prompt = f"{prompt}, {_cont}"
    _hm, _hh = _vf_hook(shot)
    vtok = _vocab_positive(preset, genre, shot.idx, max_hooks=_hm, hook_hint=_hh,
                              preset_kinds=_vocab_kinds(shot))
    if vtok and vtok.split(",")[0].strip().lower() not in prompt.lower():
        prompt = f"{prompt}, {vtok}"
    seed = random.randint(0, 2**31 - 1)
    if is_h3:
        # H3 续写：末帧作首帧，单帧 i2v（断开 last_frame，LoadImage@1 指向末帧防空跑）
        overrides = {
            "LoadImage@0.image": start_name,
            "MiniMaxH3ImageToVideo.prompt": prompt,
            "MiniMaxH3ImageToVideo.width": w,
            "MiniMaxH3ImageToVideo.height": h,
            "MiniMaxH3ImageToVideo.length": length,
            "RandomNoise.noise_seed": seed,
            "CreateVideo.fps": fps,
            "MiniMaxH3ImageToVideo.last_frame": None,
            "LoadImage@1.image": start_name,
        }
    else:
        overrides = {
            "positive_text": prompt,
            "negative_text": dialect_negative(family, _shot_neg("shot_video", preset, genre=genre)),
            "LoadImage@0.image": start_name,
            f"{samp_prefix}.seed": seed,
            "WanFirstLastFrameToVideo.length": length,
            "WanFirstLastFrameToVideo.width": w,
            "WanFirstLastFrameToVideo.height": h,
            "CreateVideo.fps": fps,
        }
        if samp_prefix == "KSamplerAdvanced":
            overrides.pop(f"{samp_prefix}.seed", None)
            overrides["KSamplerAdvanced@0.noise_seed"] = seed
            overrides["KSamplerAdvanced@1.noise_seed"] = seed
        overrides["WanFirstLastFrameToVideo.end_image"] = None   # 单帧续写
    overrides.update(video_sampling_overrides(wf))
    wf = comfy.apply_overrides(wf, overrides)
    if is_h3:
        wf, _h3x = h3_extras.apply(wf, w, h)   # 【#370/#371】续写段同一套收尾
    update_progress(db, task, 0.4, f"{model_key} 续写推理（+{duration}s / {length} 帧）")
    try:
        out = await comfy.run(wf, filename_prefix=f"drama_studio/p{shot.project_id}_s{shot.idx}_ext",
                              save_root=save_root, timeout=2400)
    except Exception as e:
        try:
            from .prompt_bank import reinforce_on_error
            reinforce_on_error(family, prompt, e)   # 自强化：失败弱化命中词块（基础设施故障不计）
        except Exception:
            pass
        raise
    try:
        from .prompt_bank import reinforce_from_prompt
        reinforce_from_prompt(family, prompt, ok=True)
    except Exception:
        pass
    await comfy.free_memory()
    if not out:
        raise ComfyUIError("续写段没有返回文件，检查 SaveVideo 节点")

    update_progress(db, task, 0.8, "ffmpeg 无损拼接原片+续写段")
    merged = save_root / f"p{shot.project_id}_s{shot.idx}_video_ext{int(datetime.now().timestamp())}.mp4"
    _seam_s = _video_meta(Path(shot.video_path))[0] if shot.video_path else 0.0
    # ComfyUI 自带 ffmpeg 是精简版（无 libx264）：同参数 mp4 走 concat demuxer
    # 无损 copy；万一两段参数不一致 copy 失败，回退内置 mpeg4 重编码。
    list_file = save_root / f"p{shot.project_id}_s{shot.idx}_concat.txt"
    list_file.write_text(f"file '{shot.video_path}'\nfile '{out[0]}'\n", encoding="utf-8")
    try:
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(list_file),
                 "-c", "copy", str(merged)])
    except RuntimeError:
        update_progress(db, task, 0.82, "concat copy 失败（参数不一致）→ mpeg4 重编码")
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(list_file),
                 "-c:v", "mpeg4", "-q:v", "3", "-an", str(merged)])
    list_file.unlink(missing_ok=True)

    # 【#429t】接缝柔化：只在本次新建的那一道缝上做 3 帧线性过渡（段2 出 5s 缝、
    # 段3 出 10s 缝，各由自己这次 extend 负责一次），失败只告警、不拦成片。
    if _seam_s > 0.2 and _seam_soften_enabled():
        if _soften_seam(merged, _seam_s):
            logger.info("[#429t] s%s 接缝 %.2fs 已柔化（3 帧过渡）",
                        getattr(shot, "idx", "?"), _seam_s)

    prev = shot.video_path
    shot.video_path = str(merged)
    shot.status = "video_ready"
    db.add(AssetImage(project_id=shot.project_id, kind="shot_video",
                      file_path=str(merged), prompt=prompt,
                      meta_json=json.dumps({"shot_id": shot.id, "fps": fps,
                                            "extended_from": prev, "added_seconds": duration,
                                            "model_key": model_key}, ensure_ascii=False)))
    db.commit()
    update_progress(db, task, 1.0, "续写成片写入镜头卡")
    return {"shot_id": shot.id, "video_path": str(merged), "added_seconds": duration,
            "previous": prev}

# ---------- 音频驱动说话镜（InfiniteTalk，任务 #40 口型对齐） ----------

TALK_WF = "infinitetalk_talk.json"
TALK_FPS = 16.0
TALK_WINDOW = 49          # InfiniteTalk 单窗口帧数（4n+1），8G 显存 swap30 实测稳档
TALK_MAX_FRAMES = 337     # ≈21s 台词上限，防超长台词把 8G 卡成僵尸任务


async def generate_shot_talk(db, task, params: dict) -> dict:
    """音频驱动说话镜（Wan2.1 InfiniteTalk Single，用户拍板的口型对齐路线）：
    首帧 + 台词配音 → 口型/表情全程跟音频的说话视频。
    台词读 shot.dialogue（支持「角色名（语气）：台词」），多行逐句 TTS 后拼接，
    音色按 characters.voice 锁定值解析；音色没锁直接报错引导先锁。
    params: {shot_id, duration?(未用，时长由音频长度决定)}
    """
    shot = db.get(Shot, params["shot_id"])
    if not shot:
        raise RuntimeError("镜头不存在")
    if not shot.first_frame_path or not Path(shot.first_frame_path).exists():
        raise RuntimeError("先出首帧再生成说话镜头")
    if not (shot.dialogue or "").strip():
        raise RuntimeError("本镜没有台词，先在镜头卡里填台词（角色名（语气）：台词）")

    project = db.get(Project, shot.project_id)
    model_key, model = await pick_model("video", None, talk_video_model())
    task.model_key = model_key
    task.vram_gb = model["vram_gb"]

    # —— 台词 → 逐行 TTS（语气层）→ ffmpeg 拼接 ——
    from .voice_service import (_assign_voices, _ffprobe_duration, _parse_lines,
                                _tone_params, _tts_one)
    lines = _parse_lines(shot.dialogue)
    voices = _assign_voices(db, shot.project_id)
    narrator = getattr(project, "narrator_voice", "")
    missing = sorted({w for w, _, _ in lines if w and w != "旁白" and w not in voices})
    if not narrator and any(not w or w == "旁白" for w, _, _ in lines):
        missing.insert(0, "【旁白/无前缀台词】")
    if missing:
        raise RuntimeError("说话镜需要配音，以下说话人还没锁定音色：" + "、".join(missing))

    audio_dir = ASSETS_ROOT / str(shot.project_id) / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    segs = []
    for seq, (who, tone, text) in enumerate(lines):
        voice = narrator if (not who or who == "旁白") else voices[who]
        rate, pitch = _tone_params(tone)
        seg = audio_dir / f"p{shot.project_id}_s{shot.idx}_talk{seq:02d}.mp3"
        update_progress(db, task, 0.05 + 0.12 * (seq + 1) / len(lines),
                        f"TTS 第 {seq + 1}/{len(lines)} 句（{who or '旁白'}·{tone or '平静'}）")
        await _tts_one(text, voice, seg, rate=rate, pitch=pitch)
        segs.append(seg)

    update_progress(db, task, 0.2, "拼接台词音频")
    talk_audio = audio_dir / f"p{shot.project_id}_s{shot.idx}_talk.mp3"
    silence = audio_dir / "_silence.mp3"
    if not silence.exists():
        _ffmpeg(["-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono", "-t", "0.35",
                 "-c:a", "libmp3lame", "-q:a", "6", str(silence)])
    if len(segs) == 1:
        segs[0].replace(talk_audio)
    else:
        list_file = audio_dir / f"p{shot.project_id}_s{shot.idx}_talkconcat.txt"
        parts = []
        for i, s in enumerate(segs):
            parts.append(f"file '{s}'")
            if i < len(segs) - 1:
                parts.append(f"file '{silence}'")
        list_file.write_text("\n".join(parts), encoding="utf-8")
        _ffmpeg(["-f", "concat", "-safe", "0", "-i", str(list_file),
                 "-c", "copy", str(talk_audio)])
        list_file.unlink(missing_ok=True)

    audio_sec = _ffprobe_duration(talk_audio)
    # 帧数对齐 4n+1（VAE 时间压缩因子 4）：至少一个窗口，按音频时长 +1s 余量
    frames = max(TALK_WINDOW, min(TALK_MAX_FRAMES,
                 int(math.ceil((audio_sec + 1.0) * TALK_FPS)) // 4 * 4 + 1))

    # —— InfiniteTalk 推理 ——
    update_progress(db, task, 0.3, f"上传首帧与配音（{audio_sec:.1f}s → {frames} 帧）")
    comfy = ComfyUIAdapter()
    start_name = await comfy.upload_image(shot.first_frame_path)
    audio_name = await comfy.upload_audio(talk_audio)
    w, h = _res(project)
    seed = random.randint(0, 2 ** 31 - 1)
    wf = comfy.load_template(TALK_WF)
    preset = (project.style_preset if project else "") or "anime_2d"
    genre = (getattr(project, "genre", "") if project else "") or ""
    prompt = shot.video_prompt or shot.image_prompt or "a person talking"
    mtok = _motion_video_tokens(shot)
    if mtok:
        prompt = f"{prompt}, {mtok}"
    _hm, _hh = _vf_hook(shot)
    vtok = _vocab_positive(preset, genre, shot.idx, max_hooks=_hm, hook_hint=_hh,
                              preset_kinds=_vocab_kinds(shot))
    if vtok and vtok.split(",")[0].strip().lower() not in prompt.lower():
        prompt = f"{prompt}, {vtok}"
    from .model_vocab import model_tokens, model_negative   # 说话镜方言：微动作+口型同步，负面挡大动作
    overrides = {
        "WanVideoTextEncode.positive_prompt":
            f"{prompt}, {model_tokens('infinitalk', 'video')}, "
            "consistent character appearance",
        "WanVideoTextEncode.negative_prompt": ", ".join(x for x in (
            dialect_negative("wan22", _shot_neg("shot_video", preset, genre=genre)),
            model_negative("infinitalk", "video")) if x),
        "LoadImage@0.image": start_name,
        "LoadAudio.audio": audio_name,
        "MultiTalkWav2VecEmbeds.num_frames": frames,
        "WanVideoImageToVideoMultiTalk.width": w,
        "WanVideoImageToVideoMultiTalk.height": h,
        "WanVideoSampler.seed": seed,
        "CreateVideo.fps": 16,
    }
    wf = comfy.apply_overrides(wf, overrides)
    est_min = frames / TALK_WINDOW * 85     # 49 帧窗口实测约 80-85 分钟（swap30 + LoRA 运行时 patch，8G 极限档）
    update_progress(db, task, 0.4,
                    f"InfiniteTalk 推理中（{frames} 帧 ≈ {est_min:.0f} 分钟，口型跟音频；建议挂后台等）")
    save_root = ASSETS_ROOT / str(shot.project_id) / "shots"
    out = await comfy.run(wf, filename_prefix=f"drama_studio/p{shot.project_id}_s{shot.idx}_talk",
                          save_root=save_root, timeout=max(7200, est_min * 60 * 1.3))
    await comfy.free_memory()
    if not out:
        raise ComfyUIError("说话镜头没有返回文件，检查 SaveVideo 节点")

    shot.video_path = str(out[0])
    shot.status = "video_ready"
    db.add(AssetImage(project_id=shot.project_id, kind="shot_video",
                      file_path=str(out[0]), prompt=prompt,
                      meta_json=json.dumps({"shot_id": shot.id, "fps": 16,
                                            "frames": frames, "talk": True,
                                            "audio_sec": round(audio_sec, 2),
                                            "model_key": model_key,
                                            "dialogue": shot.dialogue}, ensure_ascii=False)))
    db.commit()
    update_progress(db, task, 1.0, "说话镜头成片写入镜头卡")
    return {"shot_id": shot.id, "video_path": str(out[0]), "frames": frames,
            "audio_sec": round(audio_sec, 2)}


