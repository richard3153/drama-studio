"""#300 研究雷达：每天从公开免费源头检索「能立刻在本地落地」的技能 / 方法论 / 程序，
按本程序当前真实缺口的优先级排序，逐条给出：优化内容、改进点、解决什么问题、出处、合规风险。
是否采用只做记录，由用户拍板——这里不自动改任何代码。

三个源头（都免费、无需账号、国内可直连，实测 2026-12-17 可用）：
- GitHub REST 搜索   https://api.github.com/search/repositories   工具/程序
- arXiv Atom API     http://export.arxiv.org/api/query            方法论论文
- hf-mirror 元数据   https://hf-mirror.com/api/models             本地权重（**禁止 huggingface.co 直连**）

硬约束（写死，不做开关）：
1. 不涉及云端：命中 OpenAI / Replicate / fal.ai / Runway / ElevenLabs / "api key 必填" /
   pricing / subscription / billing 一类词的条目**直接剔除**，剔除条数照实记进 meta。
   "cloud / hosted" 这类会误伤的宽词不剔除，但降分并挂风险提示，让人自己确认能否离线跑。
2. 必须本地可落地：要求有本地运行证据（onnx/gguf/safetensors/权重/离线说明）或宽松许可证；
   论文条目一律标 ref_only——**只读思路、实现自己写**，不搬运代码。
3. 合规：许可证分五档（宽松 / 弱著佐 / 强著佐 / 非商用 / 未知）。强著佐、非商用、未知
   都只允许"参考思路"，不允许把代码抄进本仓库；这一点每条都写进 risk 字段。

评分口径（可解释，score_parts 一路带回前端）：
    基线 = 该缺口在本程序里有多痛（topic.base，60-95）
    + 新鲜度 0..6（18 个月内）
    + 热度 0..8（GitHub stars / HF downloads，对数）
    + 本地证据 0..6
    - 云端疑点 25 / 未知许可证 10 / 强著佐 6 / 非商用 8 / 两年未更新 8
分档：A≥85 可立刻落 / B 70-85 值得排期 / C 50-70 备选 / D<50 仅存档
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

from .. import config

STORE_DIR = config.DATA_DIR / "research"
STORE = STORE_DIR / "radar.json"
UA = "drama-studio-radar/1.0 (+local research, contact: dev@local)"
SCAN_TTL_H = 24.0          # 一天一次
AUTO_CHECK_S = 1800        # 每小时看一次是否到期
GH_MIN_GAP = 10.5          # GitHub 搜索未登录 10 次/分钟；实测 6.6s 会被判超限，留到 10.5s

_running = False
_gh_next = 0.0

# ---------------------------------------------------------------- 主题（缺口）表
# gap    = 现在到底缺什么（照实写，不美化）
# module = 要改的文件
# patch  = 该主题通用的改法（具体方案会先落到这一句）
# steps  = 落地三步，许可证不合规时第一步就换成"只读思路"
TOPICS = [
    {
        "id": "interp", "name": "帧插值 / 慢放", "base": 92,
        "kw": ["interpolation", "rife", "vfi", "frame interpolat", "插帧"],
        "gap": "慢放镜只有 RIFE 4.9 ONNX 一个模型，纯 CPU 推理，2s→4s 要几十秒；"
               "缺更快或更好的本地 VFI 备选，慢放镜一多就成瓶颈",
        "module": "backend/app/services/edit_motion.py · tools/rife_cli.py",
        "patch": "把 model_interp() 的引擎表从 rife/minterpolate 两档扩成可插拔多档"
                 "（按镜头时长与显存自动挑），新引擎走同一套 pre_dense 预插接口",
        "steps": ["在 tools/ 下加一层 CLI 适配（保持 decode→插帧→encode 管道不变）",
                  "edit_motion 注册新引擎并写 available 探测，缺权重时降级回 RIFE",
                  "拿 ep12 的 s7/s20 慢放镜做 A/B：帧数、耗时、mpdecimate 丢帧数"],
        "q": {"gh": "frame interpolation onnx", "arxiv": 'all:"frame interpolation"',
              "hf": "frame interpolation"},
    },
    {
        "id": "upscale", "name": "超分 / 提清晰度", "base": 90,
        "kw": ["super resolution", "super-resolution", "upscal", "esrgan", "超分"],
        "gap": "整片 2x 超分 3533 帧约 2.7 小时（Real-ESRGAN x4plus 逐帧、CPU/GPU 混合），"
               "是目前单步最贵的环节；缺更快的轻量模型或分块推理",
        "module": "backend/app/services/edit_upscale.py · tools/realesrgan_cli.py",
        "patch": "在 upscale_video 里加引擎参数，按 scale 与片长自动挑模型；"
                 "保留 --skip-existing 断点续跑语义",
        "steps": ["新模型转 ONNX 放 tools/（走 hf-mirror 下载，禁止直连）",
                  "CLI 加 --engine，帧目录与倍数目录的命名规则不动",
                  "用 ep12 up_film_2x 已抽好的 3533 帧跑同一批，比耗时与 SSIM"],
        "q": {"gh": "real esrgan alternative upscaler", "arxiv": 'all:"real-world super-resolution"',
              "hf": "super resolution upscale"},
    },
    {
        "id": "ipadapter", "name": "角色一致性 / 身份保持", "base": 91,
        "kw": ["identity", "face", "portrait", "ip-adapter", "ipadapter", "instantid", "pulid",
               "faceid", "consistency", "角色"],
        "gap": "风格锁与人物锁仍会漂移（脸型、痣、肤色跨镜不一致），现在靠 IPAdapter + 角色圣经"
               "六层固化 + 参考图直灌三件套，缺更强的身份编码方案",
        "module": "backend/app/services/character_bible.py · pipeline_service.py",
        "patch": "在首帧管线里加一档身份注入后端（保持 character_bible 的六层数据契约不变），"
                 "按镜头类型选 IPAdapter / 身份编码器",
        "steps": ["先验证该方案在 8G 卡上的显存占用（H3 长镜已很紧）",
                  "接到 pipeline_service 的首帧分支，A/B 只换身份后端",
                  "用 ep12 的 s18/s20/s21/s28/s29 五镜做脸型+痣+肤色三判据复核"],
        "q": {"gh": "instantid pulid face consistency", "arxiv": 'all:"identity-preserving generation"',
              "hf": "ip-adapter face"},
    },
    {
        "id": "foley", "name": "音效 / 拟音生成", "base": 88,
        "kw": ["foley", "sound effect", "sfx", "audio generation", "拟音", "音效"],
        "gap": "34 镜的原生音轨只有环境底噪与动作混响，脚步、开门、手机震动这类点音效"
               "本机没有模型，只能靠音效库 + numpy 合成，命中率低",
        "module": "backend/app/services/edit_sfx.py",
        "patch": "在 edit_sfx 的点音效生成里加一档本地模型后端，按镜头 sfx 标签出短样本，"
                 "失败仍回落合成",
        "steps": ["权重走 hf-mirror 下载到本地 models 目录并登记体积/显存",
                  "生成结果统一 48k 单声道、按镜头时长裁剪，接进 mix 前的音效轨",
                  "用 s3（工牌）/s21（跌落）/s26（手机）三镜听感验收"],
        "q": {"gh": "foley sound effect generation local", "arxiv": 'all:"video-to-audio generation"',
              "hf": "foley audio"},
    },
    {
        "id": "matting", "name": "抠图 / 主体分离", "base": 86,
        "kw": ["matting", "background removal", "rembg", "segment", "salient", "抠图", "去背景"],
        "gap": "资产图、纸面合成、多人镜合成都需要干净主体，现在靠程序拼版与手工，"
               "缺本地一键抠图（要求透明底 + 边缘不糊）",
        "module": "backend/app/services/design_board.py · paper_compose.py",
        "patch": "加一个抠图服务入口，输出带 alpha 的 PNG，供设计板与纸面合成复用",
        "steps": ["选 ONNX 版权重（避免额外 torch 依赖）放 tools/",
                  "服务层做尺寸自适应与边缘羽化，输出固定 rgba PNG",
                  "拿 prop1/prop3 两张道具板做前后景替换验证"],
        "q": {"gh": "background removal onnx", "arxiv": 'all:"image matting"',
              "hf": "background removal"},
    },
    {
        "id": "qc", "name": "质检 / 客观判据", "base": 84,
        "kw": ["hand pose", "hand keypoint", "hand mesh", "aesthetic predictor",
               "quality assessment", "defect detection", "face landmark", "skin tone"],
        "gap": "frame_qc 与 text_judge 靠 VL 模型判，手指畸形/比例失调这类硬伤只能靠人眼，"
               "缺可量化的客观指标（手部关键点、脸型一致度、肤色差）",
        "module": "backend/app/services/frame_qc.py",
        "patch": "在 QC 里加一层数值判据（关键点/比例/肤色 ΔE），VL 只做语义描述，"
                 "两者都写进质检报告",
        "steps": ["关键点模型转 ONNX，单帧推理 <200ms 才收",
                  "写三条阈值判据：手指数、手掌/脸宽比、跨镜肤色 ΔE",
                  "回放 ep12 已知问题镜（s3/s4/s5/s13/s26/s32）验召回"],
        "q": {"gh": "hand keypoint detection onnx", "arxiv": 'all:"hand pose estimation"',
              "hf": "hand pose"},
    },
    {
        "id": "vram", "name": "显存 / 推理加速", "base": 83,
        "kw": ["attention", "quantiz", "gguf", "offload", "vram", "memory efficient", "sageattention",
               "flash attention"],
        "gap": "8G 卡跑 H3 长镜必须降档，batch 一开就 OOM；缺更省显存的注意力/量化方案",
        "module": "backend/app/adapters/comfyui_adapter.py · data/models.yaml",
        "patch": "在 models.yaml 加一档省显存配置（注意力后端 / 分块），按显存自动建议",
        "steps": ["先量当前 H3 单镜峰值显存做基线",
                  "接一个可回退的加速开关，失败不影响出片",
                  "同镜同参数跑三遍比峰值显存与耗时"],
        "q": {"gh": "sageattention vram efficient diffusion", "arxiv": 'all:"efficient attention inference"',
              "hf": "quantized diffusion"},
    },
    {
        "id": "asr", "name": "语音识别 / 字幕对齐", "base": 80,
        "kw": ["speech recognition", "asr", "whisper", "forced alignment", "subtitle", "字幕"],
        "gap": "字幕时间轴来自 TTS 合成时间戳；换成外录人声或改台词后没有对齐手段",
        "module": "backend/app/services/voice_service.py",
        "patch": "加一条「已有音频 → 逐句时间轴」的本地对齐路径，输出与现字幕同格式",
        "steps": ["选离线权重（gguf/onnx）并登记体积",
                  "对齐结果按句切分后写 .srt，复用现有字幕渲染",
                  "拿 ep12 已有音轨跑一遍，与 TTS 时间戳比偏移"],
        "q": {"gh": "faster-whisper subtitle alignment", "arxiv": 'all:"forced alignment speech"',
              "hf": "whisper ggml"},
    },
    {
        "id": "lipsync", "name": "口型 / 说话头", "base": 79,
        "kw": ["lip sync", "lipsync", "talking head", "audio driven", "口型"],
        "gap": "InfiniteTalk 在 8G 卡上勉强跑，单镜排队久；缺更轻的本地口型方案做备选",
        "module": "backend/app/services/pipeline_service.py · workflows/",
        "patch": "加一条轻量口型 workflow，与 InfiniteTalk 并存，按镜长自动挑",
        "steps": ["权重走 hf-mirror，先量单镜耗时与显存",
                  "导入为 workflow（用现有 workflow_import 校验）",
                  "拿一句台词镜做 A/B，看口型贴合与面部崩坏"],
        "q": {"gh": "wav2lip alternative lightweight", "arxiv": 'all:"audio-driven talking head"',
              "hf": "lipsync"},
    },
    {
        "id": "bgm", "name": "BGM / 音乐生成", "base": 77,
        "kw": ["music generation", "bgm", "text to music", "musicgen", "音乐"],
        "gap": "MiniMax Music 3 权重齐但未接线，BGM 仍靠曲库循环；缺更轻的本地生成源",
        "module": "backend/app/services/edit_bgm.py",
        "patch": "在 BGM 源里加「本地生成」一项，输出仍是可被节拍检测吃的 wav",
        "steps": ["选权重并登记（现有 dit int8 2.4GB 已可跑，先接线再考虑换）",
                  "生成后按镜头卡时长裁剪，接进现有节拍对齐与闪避",
                  "ep12 片头 8s 出两条对比听感"],
        "q": {"gh": "text to music local model", "arxiv": 'all:"text-to-music generation"',
              "hf": "music generation"},
    },
    {
        "id": "tts", "name": "本地语音合成", "base": 76,
        "kw": ["text to speech", "tts", "voice cloning", "vocoder", "语音合成"],
        "gap": "配音链路里 edge-tts 是云服务，与「全本地离线」冲突；IndexTTS 已接但只有一档",
        "module": "backend/app/services/indextts_service.py · voice_service.py",
        "patch": "把本地 TTS 扩成多档，云 TTS 只留作对照，默认走本地",
        "steps": ["新引擎按 indextts_service 的接口对齐（文本+参考音→wav）",
                  "登记显存与首字延迟，超 8G 的直接排除",
                  "同一段台词三档盲听，比自然度与断句"],
        "q": {"gh": "local tts onnx voice cloning", "arxiv": 'all:"zero-shot text-to-speech"',
              "hf": "tts onnx"},
    },
    {
        "id": "control", "name": "运镜 / 轨迹控制", "base": 74,
        "kw": ["camera control", "camera motion", "trajectory", "motion control", "camera"],
        "gap": "镜头卡里运镜只是文字词，模型自由发挥；缺显式轨迹控制（推拉摇移的量化）",
        "module": "backend/app/services/camera_rig.py · shot_grammar.py",
        "patch": "把 camera_rig 的机位参数翻成模型可吃的控制信号，失败仍走文字运镜",
        "steps": ["确认该方案支持 i2v 而非仅 t2v",
                  "接进首帧+视频两段提示词组装处，保持 77 token 预算",
                  "同一镜三种运镜各出一版看是否真按轨迹走"],
        "q": {"gh": "camera control video diffusion", "arxiv": 'all:"camera motion control video"',
              "hf": "camera control"},
    },
    {
        "id": "deflicker", "name": "去闪烁 / 亮度稳定", "base": 71,
        "kw": ["flicker", "temporal consistency", "deflicker", "stabiliz", "闪烁"],
        "gap": "逐镜 i2v 拼接后相邻镜亮度跳变（尤其夜景与室内暖调混排），"
               "现在只靠 loudnorm 式的手工调色，画面侧没有时序平滑",
        "module": "backend/app/services/edit_render.py · edit_fx.py",
        "patch": "在渲染前对每段做一次亮度/色温时序平滑，参数进 fx 面板可关",
        "steps": ["先做纯 ffmpeg 方案（deflicker/eq 时序）验证是否够用",
                  "不够再上模型，输出仍要能吃进现有 _conform_video",
                  "拿 s7/s30 夜戏两镜看帧间亮度方差"],
        "q": {"gh": "video deflicker temporal consistency", "arxiv": 'all:"temporal consistency video generation"',
              "hf": "deflicker"},
    },
    {
        "id": "previz", "name": "3D 预演 / 白模", "base": 68,
        "kw": ["blender", "mpfb", "rig", "ik", "motion capture", "pose library", "previz"],
        "gap": "Blender+MPFB 白模能出静态站位，动作靠手摆；缺动作库/IK 让 previz 直接出运动",
        "module": "backend/app/services/blender_previz.py · blender_mpfb_body.py",
        "patch": "给 previz 加动作片段库与 IK 约束，输出仍是白模 mp4 供首帧参考",
        "steps": ["选 CC0/宽松许可的动作库（许可证先过一遍）",
                  "按 shot 的 action 词映射动作片段",
                  "s8 追逐镜出白模与成片对照"],
        "q": {"gh": "blender motion library ik cc0", "arxiv": 'all:"human motion synthesis"',
              "hf": "motion capture"},
    },
]

# ---------------------------------------------------------------- 本程序能力表
# 对照基准：每个缺口主题下，本程序**现在实际有什么**（模块 / 权重 / 实测数字），以及已知上限。
# 这张表是"扫到的东西 vs 我们自己"的比照物 —— 没有它，雷达只能按热度排序，分不清
# "真的补缺口"和"我们早就有了"。
#
# keys 只放**具体实现名**（rife / esrgan / birefnet…），不放 onnx、cuda 这种形态词，
# 否则所有本地权重都会被误判成"已有"。
CAPS = {
    "interp": {
        "have": {
            "rife": "RIFE 4.9 ONNX（20MB，纯 CPU 推理，独立进程不抢显存）",
            "minterpolate": "ffmpeg minterpolate 兜底（质量一般，零依赖）",
        },
        "limit": "只有 CPU 推理这一条路，2s→4s 要几十秒；慢放镜一多就成整片瓶颈。",
        "keys": ["rife", "minterpolate"],
        "blockers": [],
    },
    "upscale": {
        "have": {
            "esrgan": "Real-ESRGAN x4plus 逐帧 + 断点续跑（整片 3533 帧约 2.7 h）",
            "lanczos": "ffmpeg lanczos 兜底",
        },
        "limit": "逐帧推理、无分块无批量，是单步最贵环节；8G 卡上大图还要降 tile。",
        "keys": ["esrgan", "real-esrgan", "realesrgan"],
        "blockers": [],
    },
    "ipadapter": {
        "have": {
            "ip-adapter": "IPAdapter（双路加权）+ face_ref 直灌",
            "character bible": "角色圣经六层固化（脸型/痣/肤色/发型/服装/随身物）",
            "faceid-plusv2": "ip-adapter-faceid-plusv2_sdxl_lora 权重已在本地（355MB，未接线）",
        },
        "limit": "跨镜仍会漂；再加一条身份编码要跟 H3 长镜抢显存。",
        "keys": ["ip-adapter", "ipadapter", "character bible"],
        "blockers": [],
    },
    "foley": {
        "have": {
            "sfx library": "音效库拼接 + numpy 合成（命中率低）",
        },
        "limit": "本机没有任何音频生成模型，脚步/开门/震动这类点音效只能靠库。",
        "keys": [],
        "blockers": [],
    },
    "matting": {
        "have": {
            "birefnet": "BiRefNet General / Portrait（844MB×2，ComfyUI 节点，实测 alpha 0.8434）",
            "paper compose": "纸面合成与程序拼版（保字形）",
        },
        "limit": "走 ComfyUI 占顺序；批量抠图没有独立 CLI 通道。",
        "keys": ["birefnet", "rmbg", "bria"],
        "blockers": [],
    },
    "qc": {
        "have": {
            "qwen3-vl": "Qwen3-VL 质检（11 项，语义描述）",
            "frame qc": "frame_qc 分类 → 定点修复闭环",
        },
        "limit": "全是语义判断，手指畸形/比例失调没有数值判据，仍靠人眼。",
        "keys": ["qwen-vl", "qwen3-vl", "frame qc"],
        "blockers": [],
    },
    "vram": {
        "have": {
            "lowvram": "ComfyUI --lowvram + 自动降档（按实测显存建议 h3_long_side）",
            "fp8": "fp8 / gguf 文本编码器（umt5 fp8、Q8_0）",
            "offload": "模型 offload + 分块（8G 跑 H3 长镜的现行办法）",
        },
        "limit": "靠降档换显存，画质与时长都要让；batch 一开就 OOM。",
        "keys": ["sageattention", "flash attention", "flash-attn", "xformers"],
        "blockers": [],
    },
    "asr": {
        "have": {
            "tts timeline": "字幕时间轴来自 TTS 合成时间戳（不是识别）",
        },
        "limit": "外录人声/改台词后没有对齐手段，只能重合成。",
        "keys": [],
        "blockers": [],
    },
    "lipsync": {
        "have": {
            "infinitetalk": "InfiniteTalk（8G 卡勉强跑，单镜排队久）",
        },
        "limit": "只有这一档，长台词镜排队严重，没有轻量备选。",
        "keys": ["infinitetalk", "infinite talk"],
        "blockers": [],
    },
    "bgm": {
        "have": {
            "music library": "曲库循环 + 节拍检测/边界吸附/闪避（BGM 自动剪辑引擎）",
            "minimax music": "MiniMax Music 3 权重齐（dit int8 2.4GB），**未接线**",
        },
        "limit": "生成侧没接进链路，片头/转场仍是曲库拼。",
        "keys": [],
        "blockers": ["已有的 MiniMax Music 3 权重还没接线，先接线再谈换模型"],
    },
    "tts": {
        "have": {
            "edge-tts": "edge-tts 在线音色（14 个，零显存，但与全离线冲突）",
            "indextts": "IndexTTS-2 常驻克隆（CUDA，加载 ~40s，抢显存）",
            "kitten": "Kitten-TTS-2（115 音色，英文可用、**中文实测塌成 0.16–0.24s 气音**，默认关）",
        },
        "limit": "中文只剩 IndexTTS-2 一档能打，且要跟渲染抢卡。",
        "keys": ["edge-tts", "indextts", "index-tts", "kitten"],
        "blockers": ["Kitten 中文档已实测不可用，替换前先解决它（换 emb4 打包 / 走 C++ GGUF）"],
    },
    "control": {
        "have": {
            "previz": "Blender+MPFB 白模 previz（blocking 已按米数写实）",
            "funcontrol": "H3 Fun-ControlNet Depth（白模 View Distance 当几何硬条件，默认 off 按镜开）",
            "wan5b": "Wan2.2-Fun-5B-Control-Camera 配置档（in_dim 100 已能加载，831 张量全对）",
        },
        "limit": "运镜仍以文字词为主；5B 相机档还出不了图。",
        "keys": ["fun-control", "funcontrol", "previz"],
        "blockers": ["5B 相机档缺 48 通道 Wan2.2 VAE 与 96ch 相机嵌入桥，先补前置才出得了图"],
    },
    "deflicker": {
        "have": {
            "manual grade": "手工调色（逐镜改，没有时序平滑）",
        },
        "limit": "画面侧完全没有时序处理，相邻镜亮度跳变只能靠人眼挑。",
        "keys": [],
        "blockers": [],
    },
    "previz": {
        "have": {
            "blender": "Blender + MPFB 人体（GLB，可拖关节/整体转向）",
            "mpfb assets": "MPFB 官方资产包（裙/发/外套）",
        },
        "limit": "动作靠手摆，没有动作库/IK，previz 只到静态站位。",
        "keys": ["blender", "mpfb"],
        "blockers": [],
    },
}

APPLY_CN = {"apply": "适用", "partial": "部分适用", "no": "不适用"}
FEAS_CN = {"ok": "可落地", "cond": "有条件", "no": "不可行"}

# ---------------------------------------------------------------- 过滤词表
# 硬剔除：明摆着是云服务 / 收费 / 要靠 key 才能跑
HARD_BLOCK = [
    r"\bopenai\b", r"\banthropic\b", r"\bgemini\b", r"\bazure\b", r"\baws\b", r"\bgcp\b",
    r"\breplicate\b", r"\bfal\.ai\b", r"\brunway\b", r"\bpika\b", r"\bkling\b", r"\bvidu\b",
    r"\bmidjourney\b", r"\bdall-?e\b", r"\bsora\b", r"\belevenlabs\b", r"\bhailuo\b",
    r"\bapi[-_ ]?key\b", r"\bapi key\b", r"\brequires? (an )?api\b", r"\bpricing\b",
    r"\bsubscription\b", r"\bbilling\b", r"\bpaid (plan|tier|api)\b", r"\bcredits?\b",
    r"\bworkspace plan\b", r"\bserverless\b", r"\bhuggingface\.co\b", r"hugging ?face (hub|inference)",
    r"\bcomfy\.org\b", r"\bcloud api\b", r"\bhosted api\b", r"付费", r"收费", r"云服务", r"云端接口",
]
# 软疑点：可能只是描述里顺口一提"不用云"，降分 + 挂风险，不剔除
SOFT_CLOUD = [r"\bcloud\b", r"\bhosted\b", r"\bsaas\b", r"\bendpoint\b", r"\bapi\b", r"\bweb ui\b.*\bhosted\b"]
LOCAL_EVIDENCE = [r"\bonnx\b", r"\bgguf\b", r"\bggml\b", r"\bsafetensors\b", r"\.pth\b", r"\.ckpt\b",
                  r"\boffline\b", r"\blocal(ly)?\b", r"\bcpu\b", r"\bcuda\b", r"\bstandalone\b",
                  r"\bpip install\b", r"\bcomfyui\b", r"\bweights\b", r"本地", r"离线"]
# 跨领域：听着同名，实际不是我们这条链路（脑部 MRI 插值、地震道插值…）
DENY_DOMAIN = [r"\bmri\b", r"\bbrain\b", r"\bmedical\b", r"\beeg\b", r"\becg\b", r"\bseismic\b",
               r"\bastronom", r"\bgenom", r"\bradar\b", r"\bsatellite\b", r"\bwireless\b",
               r"\bremote sensing\b", r"\bhyperspectral\b", r"\bpoint cloud\b"]
# 整包 GUI / 平台型仓库：能用但不是我们这种 CLI 管线的可直接接的东西
BROAD_APP = [r"\bsuite\b", r"\bgui\b", r"\bdesktop app\b", r"\ball-in-one\b", r"\bplatform\b",
             r"\bno-code\b", r"\bwindows app\b"]
# 只能跑在浏览器/前端的东西：我们是 Python + ffmpeg 后端
WEB_ONLY = [r"\bjavascript\b", r"\btypescript\b", r"\bbrowser\b", r"\bwasm\b", r"\bnode\.js\b"]
# 小语种专供的权重：我们只需要中文/英文，别的语言包不排期
LANG_NOISE = [r"\bkorean\b", r"\bindonesian\b", r"\bpular\b", r"\bfula\b", r"\bvietnamese\b",
              r"\bthai\b", r"\bturkish\b", r"\barabic\b", r"\bhebrew\b", r"\bswahili\b",
              r"\bhindi\b", r"\bbengali\b", r"\bportuguese\b"]
# 别的宿主/平台的插件：jellyfin 插件、Unity 示例、安卓 App —— 接了也用不上
DENY_APP = [r"\bjellyfin\b", r"\bplex\b", r"\bkodi\b", r"\bunity\b", r"\bunreal\b",
            r"\bandroid\b", r"\bios app\b", r"小程序", r"\bchrome extension\b"]

LIC_BUCKET = {
    "mit": "permissive", "apache-2.0": "permissive", "bsd-2-clause": "permissive",
    "bsd-3-clause": "permissive", "isc": "permissive", "unlicense": "permissive",
    "cc0-1.0": "permissive", "0bsd": "permissive", "wtfpl": "permissive",
    "mpl-2.0": "weak", "lgpl-2.1": "weak", "lgpl-3.0": "weak", "epl-2.0": "weak",
    "gpl-2.0": "strong", "gpl-3.0": "strong", "agpl-3.0": "strong", "osl-3.0": "strong",
}
BUCKET_CN = {"permissive": "宽松（可引用）", "weak": "弱著佐（可引用，改动需开源）",
             "strong": "强著佐（只参考思路）", "nc": "非商用（只参考思路）",
             "unknown": "未知（只参考思路）"}
BUCKET_RISK = {
    "permissive": "",
    "weak": "弱著佐：可以引用，但本仓库若改动了它的源文件，那部分要按同许可开源。",
    "strong": "强著佐：不要把代码抄进本仓库，只按思路自行实现。",
    "nc": "非商用许可：商用场景不能用，只按思路自行实现。",
    "unknown": "许可证未标注/无法识别：按不可引用处理，只按思路自行实现，必要时联系作者。",
}


def _bucket(lic: str) -> str:
    s = (lic or "").strip().lower()
    if not s or s in ("noassertion", "other", "unknown", "none", "proprietary"):
        return "unknown"
    if "nc" in s.split("-") or "non-commercial" in s or "noncommercial" in s:
        return "nc"
    if s in LIC_BUCKET:
        return LIC_BUCKET[s]
    if s.startswith("cc-by-nc"):
        return "nc"
    if s.startswith("cc-by"):
        return "permissive" if s.endswith("4.0") or s.endswith("3.0") else "weak"
    return "unknown"


def _hit(pats, text):
    return any(re.search(p, text, re.I) for p in pats)


def _clean(s, n=180):
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", s or "")
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[*_`#>]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:n]


def _http(url, timeout=20):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "identity"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _http_json(url, timeout=20):
    return json.loads(_http(url, timeout))


def _gh_wait():
    global _gh_next
    gap = _gh_next - time.monotonic()
    if gap > 0:
        time.sleep(gap)
    _gh_next = time.monotonic() + GH_MIN_GAP


def _months_ago(iso: str) -> Optional[float]:
    if not iso:
        return None
    try:
        s = iso.replace("Z", "+00:00")[:25]
        d = datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - d).days / 30.44
    except Exception:
        return None


# ---------------------------------------------------------------- 三个源头
def _gh(topic: dict, stats: dict):
    q = topic["q"]["gh"]
    url = ("https://api.github.com/search/repositories?q=" +
           urllib.parse.quote(q) + "&sort=stars&order=desc&per_page=6")
    js = None
    for attempt in range(2):
        _gh_wait()
        try:
            js = _http_json(url, 25)
            break
        except urllib.error.HTTPError as e:
            # 未登录搜索 10 次/分钟：撞限流就等到窗口重置再试一次，不把这轮整片 GitHub 作废
            if e.code in (403, 429) and attempt == 0:
                reset = e.headers.get("X-RateLimit-Reset") if e.headers else None
                wait = 45
                if reset:
                    try:
                        wait = max(20, min(70, int(reset) - int(time.time()) + 2))
                    except Exception:
                        wait = 45
                time.sleep(wait)
                continue
            raise
    out = []
    for it in (js or {}).get("items") or []:
        lic = ((it.get("license") or {}) or {}).get("spdx_id") or ""
        if lic in ("NOASSERTION", "NOASSERTION ", None):
            lic = ""
        out.append({
            "source": "github", "title": it.get("full_name") or "",
            "url": it.get("html_url") or "",
            "desc": _clean(it.get("description") or ""),
            "license": (lic or "").lower(),
            "stars": int(it.get("stargazers_count") or 0),
            "updated": it.get("pushed_at") or "",
            "extra": {"topics": it.get("topics") or [], "lang": it.get("language") or "",
                      "archived": bool(it.get("archived"))},
        })
    stats["github"] = stats.get("github", 0) + 1
    return out


_ARXIV_ENTRY = re.compile(r"<entry>(.*?)</entry>", re.S)


def _arxiv(topic: dict, stats: dict):
    q = topic["q"]["arxiv"]
    url = ("http://export.arxiv.org/api/query?search_query=" + urllib.parse.quote(q) +
           "&sortBy=submittedDate&sortOrder=descending&max_results=4")
    txt = _http(url, 25)
    out = []
    for m in _ARXIV_ENTRY.findall(txt):
        def tag(t):
            mm = re.search(rf"<{t}[^>]*>(.*?)</{t}>", m, re.S)
            return _clean(re.sub(r"<[^>]+>", " ", mm.group(1)) if mm else "")
        ident = tag("id")
        if not ident:
            continue
        out.append({
            "source": "arxiv", "title": tag("title")[:180], "url": ident,
            "desc": tag("summary")[:260], "license": "", "stars": 0,
            "updated": tag("published"), "extra": {"authors": tag("name")[:80]},
        })
    stats["arxiv"] = stats.get("arxiv", 0) + 1
    return out


def _hf(topic: dict, stats: dict):
    url = ("https://hf-mirror.com/api/models?search=" +
           urllib.parse.quote(topic["q"]["hf"]) + "&limit=6&sort=downloads&direction=-1")
    js = _http_json(url, 25)
    out = []
    for it in js if isinstance(js, list) else []:
        card = it.get("cardData") or {}
        lic = (card.get("license") or it.get("license") or "")
        if isinstance(lic, list):
            lic = lic[0] if lic else ""
        mid = it.get("id") or it.get("modelId") or ""
        if not mid:
            continue
        tags = it.get("tags") or []
        if not lic:
            # hf 的卡面许可证大多只在 tags 里（license:apache-2.0），cardData 常常是空的
            for t in tags:
                if isinstance(t, str) and t.lower().startswith("license:"):
                    lic = t.split(":", 1)[1]
                    break
        # 没人下载的冷门微调模型（某小语种 whisper、某数据集上的实验权重）不值得我们排期
        if (int(it.get("downloads") or 0) < 300) and (int(it.get("likes") or 0) < 20):
            stats["hf_lowq"] = stats.get("hf_lowq", 0) + 1
            continue
        out.append({
            "source": "hf-mirror", "title": mid,
            "url": "https://hf-mirror.com/" + mid,
            "desc": _clean(it.get("pipeline_tag") or "") + " · " +
                    _clean(", ".join((it.get("tags") or [])[:8]), 120),
            "license": str(lic).lower(), "stars": int(it.get("likes") or 0),
            "updated": it.get("lastModified") or "",
            "extra": {"downloads": int(it.get("downloads") or 0), "tags": it.get("tags") or []},
        })
    stats["hf"] = stats.get("hf", 0) + 1
    return out


# ---------------------------------------------------------------- 打分与分析
def _score(topic, it, blocked_soft, bucket):
    """中性 40 起算，缺口权重最多 +31，热度最多 +14 —— 不允许"只要沾上主题就能进 A"。
    早期版本直接用缺口分当底（90 起），结果 1 星的野仓库也能排 A，纯属自欺。"""
    parts = {"base": 40, "topic": int((topic["base"] - 60) * 0.9), "fresh": 0,
             "pop": 0, "local": 0, "penalty": 0}
    text = " ".join([it["title"], it["desc"], " ".join(it["extra"].get("topics") or []),
                     " ".join(it["extra"].get("tags") or [])])
    m = _months_ago(it["updated"])
    if m is not None:
        parts["fresh"] = 6 if m <= 6 else 4 if m <= 12 else 2 if m <= 18 else 0
        if m > 24:
            parts["penalty"] += 8
    if it["source"] == "github":
        parts["pop"] = min(14, int(math.log10(max(it["stars"], 1)) * 4.2))
    elif it["source"] == "hf-mirror":
        dl = max(it["extra"].get("downloads") or 0, it["stars"] * 50, 1)
        parts["pop"] = min(14, int(math.log10(dl) * 3.0))
    else:
        parts["pop"] = 0      # 论文不比热度
    if _hit(LOCAL_EVIDENCE, text):
        parts["local"] += 4
    if it["extra"].get("lang") in ("Python", "C++", "C", "Rust"):
        parts["local"] += 2
    if it["source"] == "arxiv":
        # 论文只能按思路自行实现，落地成本明显高于现成权重/代码；
        # 但"方法论"是用户明确要的一类，给一点思路分，别全压到"仅存档"。
        parts["penalty"] += 8
        parts["local"] += 4
    if _hit(BROAD_APP, text):
        parts["penalty"] += 14
    if _hit(WEB_ONLY, text):
        parts["penalty"] += 10
    if it["source"] == "github":
        # 无人问津的仓库不一定没用（专门的 onnx 小工具往往只有几颗星），但排期优先级要低
        if it["stars"] < 20:
            parts["penalty"] += 12
        elif it["stars"] < 100:
            parts["penalty"] += 4
    if blocked_soft:
        parts["penalty"] += 25
    if bucket == "unknown":
        parts["penalty"] += 10
    elif bucket == "nc":
        parts["penalty"] += 8
    elif bucket == "strong":
        parts["penalty"] += 6
    parts["total"] = max(0, parts["base"] + parts["topic"] + parts["fresh"] + parts["pop"] +
                         parts["local"] - parts["penalty"])
    return parts


def _tier(total):
    if total >= 80:
        return "A", "可立刻落"
    if total >= 66:
        return "B", "值得排期"
    if total >= 50:
        return "C", "备选"
    return "D", "仅存档"


def _analyse(topic, it, bucket, soft):
    """把一条检索结果翻成人能拍板的四段话：优化内容 / 改进点 / 解决什么问题 / 风险。"""
    src_cn = {"github": "GitHub", "arxiv": "arXiv 论文", "hf-mirror": "hf-mirror 权重"}[it["source"]]
    lic = it["license"] or "未标注"
    when = (it["updated"] or "")[:10]
    head = f"{it['title']}（{src_cn}"
    if it["source"] == "github":
        head += f"，★{it['stars']}"
    elif it["source"] == "hf-mirror":
        head += f"，下载 {it['extra'].get('downloads') or 0}"
    head += f"）"
    what = head + (f" — {it['desc']}" if it["desc"] else "")
    if it["source"] == "hf-mirror":
        what += f" ｜ 许可 {lic} ｜ 最近更新 {when or '未知'}"

    if it["source"] == "arxiv":
        improve = (f"论文不是拿来用的代码：只抽它的做法，改 {topic['module']}。"
                   f"本篇落点是「{topic['patch']}」里的一个候选实现，先按其思路写最小版本自测。")
        solves = topic["gap"]
        steps = ["读方法段，写出能在本机跑的最小实现（不引其代码）",
                 "接进上面的模块，保持现有数据契约不变",
                 "拿 ep12 已知问题镜做前后对比"]
        risk = "仅参考思路：论文与其代码的许可都要单独看，未明确许可一律不搬代码。"
    else:
        improve = f"改 {topic['module']} —— {topic['patch']}"
        solves = topic["gap"]
        steps = list(topic["steps"])
        if bucket != "permissive":
            steps[0] = steps[0] + "（先按许可证确认是引用还是重写）"
        risk = BUCKET_RISK.get(bucket, "")
    if soft:
        risk = (risk + " " if risk else "") + \
            "描述里出现 cloud / hosted / api 一类词：先确认能纯离线跑，否则不采用。"
    if it["source"] == "github" and it["extra"].get("archived"):
        risk = (risk + " " if risk else "") + "仓库已归档，只适合抄思路。"
    if it["source"] == "hf-mirror":
        risk = (risk + " " if risk else "") + "权重必须走 hf-mirror 下载，禁止直连 huggingface.co。"
    return {"what": what, "improve": improve, "solves": solves, "steps": steps,
            "risk": risk.strip(), "license": lic, "license_bucket": bucket,
            "license_cn": BUCKET_CN[bucket]}


# ---------------------------------------------------------------- 与本程序逐条对照
LOCAL_GB = 8.0          # 本机 RTX 4070 Laptop 8188 MiB，判定显存是否够用时以此为准
_GB_RE = re.compile(r"(\d+(?:\.\d+)?)\s*gb\b", re.I)
_QUANT = ["fp8", "int8", "int4", "gguf", "quantiz", "quantized", "lowvram", "low vram",
          "offload", "cpu", "onnx"]
_ARTIFACT = ["safetensors", "onnx", "gguf", "ckpt", ".pth", ".pt", "bin", "onnxruntime"]
# 苹果端特有词：CoreML / Metal / Swift 这几个出现，基本就是只能在 Mac/iPhone 上跑。
# 必须加 \b —— _hit 用 re.search，"ios" 会把 "scenarios" 也命中了（yolo26 就这样被判成 iOS 应用）。
MOBILE_ONLY = [r"\bios\b", r"\bandroid\b", r"\biphone\b", r"\bipad\b", r"\bxcode\b",
               r"\bcoreml\b", r"\bcore ml\b", r"\bswift\b", r"\bswiftui\b",
               r"\bapp store\b", r"\bmobile app\b"]


def _text_of(it) -> str:
    return " ".join([it["title"], it["desc"], " ".join(it["extra"].get("topics") or []),
                     " ".join(it["extra"].get("tags") or [])])


def _self_compare(topic, it):
    """拿这条结果跟本程序现有实现比：重合在哪、还剩多少增量。
    keys 只放具体实现名（rife / esrgan / birefnet…），所以命中 = 它做的正是我们已经做了的事。"""
    cap = CAPS.get(topic["id"]) or {}
    have = cap.get("have") or {}
    keys = cap.get("keys") or []
    low = _text_of(it).lower()
    hits = [k for k in keys if k in low]
    overlap = 0
    if hits:
        overlap = min(90, 30 + 30 * len(hits))
        if any(k in it["title"].lower() for k in keys):
            overlap = min(95, overlap + 15)     # 标题直接报出同名实现 → 基本是同一个东西
    return {
        "overlap": overlap,
        "matched": [have[k] for k in hits if k in have],
        "matched_keys": hits,
        "have_total": len(have),
        "gap": topic["gap"],
        "module": topic["module"],
        "limit": cap.get("limit", ""),
        "blockers": list(cap.get("blockers") or []),
    }


def _feasibility(topic, it, bucket, soft, cmp_):
    """技术可行性：分成 6 个必须过的关卡，逐条给判定和证据，而不是一句话"可行"。
    state: ok 满足 / cond 有条件（要额外做事）/ no 直接不行。"""
    text = _text_of(it)
    low = text.lower()
    checks = []

    def add(k, state, note):
        checks.append({"k": k, "state": state, "note": note})

    # 1) 运行面：我们后端是 Python + ffmpeg，权重走 ComfyUI，界面是 React 单页。
    #    这一关必须**总有结论**：老版本只在命中词表时才写，结果 iOS/CoreML 的仓库一条 check 都没有，
    #    直接按"六关全过"排到第一（真事：carlo-/sepconv-ios 拿过 87 分）。
    mobile = _hit(MOBILE_ONLY, text)
    if _hit(WEB_ONLY, text):
        if _hit(_ARTIFACT, text):
            add("运行面", "cond", "JS/浏览器侧封装，但带 onnx/safetensors 权重 —— 只取权重，别搬它的前端")
        else:
            add("运行面", "no", "浏览器/JS 侧实现，没有可复用的权重，我们这边得整段重写")
    elif mobile:
        add("运行面", "no", "iOS / Android / CoreML 端实现，与本机 Windows + CUDA 链路不通用")
    elif _hit(DENY_APP, text):
        add("运行面", "no", "依附别的宿主（移动端/别的引擎），接不进现有链路")
    elif _hit(BROAD_APP, text):
        add("运行面", "cond", "整包应用/平台，只能用其中一块，得先拆出来")
    elif it["extra"].get("lang") in ("Python", "C++", "C", "Rust", "CUDA"):
        add("运行面", "ok", f"{it['extra'].get('lang')} 实现，跟我们后端/CLI 同栈")
    elif it["source"] == "hf-mirror":
        add("运行面", "ok", "权重与语言无关，safetensors/onnx 都能在本机加载")
    elif it["extra"].get("lang"):
        add("运行面", "cond", f"{it['extra'].get('lang')} 实现，不是我们的主力语言，得包一层 CLI")
    elif it["source"] == "arxiv":
        add("运行面", "cond", "论文没有现成代码，运行面等于自己写一遍（Python 侧无障碍，成本在实现）")
    else:
        add("运行面", "cond", "没标语言/平台，先看仓库根目录再判")

    # 2) 显存：8G 卡是硬门槛。描述里的 GB 多指"推荐/训练"，所以超了判"有条件"而不是"不行"，
    #    只有明确写死推理显存且远超本机才拦。
    gbs = [float(x) for x in _GB_RE.findall(text)]
    big = max(gbs) if gbs else 0.0
    if big >= 32:
        add("显存", "no", f"标注 {big:g}GB，量级就不是 8G 卡能碰的")
    elif big > LOCAL_GB:
        add("显存", "cond", f"标注 {big:g}GB > 本机 {LOCAL_GB:g}GB：先确认是训练还是推理需求，推理上分块/offload")
    elif _hit(_QUANT, text):
        add("显存", "ok", "自带量化/CPU/onnx 路径，8G 卡能塞")
    elif big:
        add("显存", "ok", f"标注 {big:g}GB，本机放得下")
    else:
        add("显存", "ok", "未标注显存需求，按小模型/CPU 路径对待")

    # 3) 交付形态：权重能直接接、代码能 clone，论文只能当思路
    if it["source"] == "arxiv":
        add("交付形态", "cond", "论文，没有现成权重或代码，落地要自己写一遍")
    elif it["source"] == "hf-mirror":
        add("交付形态", "ok", "权重直接下，进 ComfyUI 或自写 CLI 都行")
    elif _hit(_ARTIFACT, text):
        add("交付形态", "ok", "有现成权重/可执行文件，接上就能跑")
    elif _hit(["release", "weights", "checkpoint", "download"], text):
        add("交付形态", "cond", "代码有了，权重还要另找/另下")
    else:
        add("交付形态", "ok", "开源代码仓库，clone 即用（权重看 release）")

    # 4) 许可：能不能改、能不能商用
    lic_note = {"permissive": ("ok", f"许可 {it['license'] or '宽松'}，可直接引用与修改"),
                "weak": ("cond", "弱著佐：改了要按同许可放出改动"),
                "strong": ("cond", "强著佐：改过的部分必须开源，闭源产品慎用"),
                "nc": ("cond", "非商用：自用可以，商用要另找"),
                "unknown": ("cond", "许可未标注，只能参考思路、不搬代码")}
    add("许可", *lic_note.get(bucket, ("cond", "许可情况不明")))

    # 5) 纯离线：用户的硬约束
    if soft:
        add("纯离线", "cond", "描述里出现 cloud / api / hosted，得先确认能完全离线跑")
    elif it["source"] == "hf-mirror":
        add("纯离线", "ok", "权重可走 hf-mirror 拉下来本地跑")
    else:
        add("纯离线", "ok", "代码/权重可落本地，无云端依赖")

    # 6) 前置依赖：本机自己还差什么（这条最容易被忽略，往往才是真阻塞）
    if cmp_["blockers"]:
        add("前置依赖", "cond", "本机还有未解决前置：" + "；".join(cmp_["blockers"]))
    else:
        add("前置依赖", "ok", "现有链路无需先补别的")

    states = [c["state"] for c in checks]
    level = "no" if "no" in states else ("cond" if "cond" in states else "ok")
    return {"level": level, "level_cn": FEAS_CN[level], "checks": checks,
            "local_gb": LOCAL_GB}


def _fit(topic, it, parts, cmp_, feas):
    """适配度 = 缺口痛感 34% + 可行性 30% + 增量（1−重合）22% + 质量 14%。
    可行性是硬顶：不可行的东西再热门也不许排前面 —— 这正是老版本"只看热度"的病。"""
    need = min(100.0, max(0.0, (topic["base"] - 60) / 35.0 * 100))
    feas_s = {"ok": 100.0, "cond": 55.0, "no": 15.0}[feas["level"]]
    novelty = 100.0 - cmp_["overlap"]
    qual = min(100.0, parts["pop"] / 14.0 * 60 + parts["fresh"] / 6.0 * 40)
    raw = 0.34 * need + 0.30 * feas_s + 0.22 * novelty + 0.14 * qual
    if feas["level"] == "no":
        raw = min(raw, 25.0)
    elif feas["level"] == "cond":
        raw = min(raw, 78.0)
    if cmp_["overlap"] >= 90:
        raw = min(raw, 40.0)          # 本程序已经有了，增量几乎为零
    if cmp_["blockers"]:
        raw = min(raw, 82.0)          # 前置没通，再好也只能排期
    # 显存这一关单独再压一点：8G 卡是本机最硬的现实约束，"要 offload 才能跑"和
    # "许可要确认"不是一个量级的风险。
    vram = next((c for c in feas["checks"] if c["k"] == "显存"), None)
    if vram and vram["state"] == "cond":
        raw -= 6.0
    return {"fit": int(round(max(0.0, raw))),
            "fit_parts": {"need": int(round(need)), "feas": int(round(feas_s)),
                          "novelty": int(round(novelty)), "quality": int(round(qual))}}


def _apply_of(feas, cmp_):
    """三档判定。重合 ≥90% 不当"不适用"：说明它跟我们同源（比如都基于 Real-ESRGAN），
    模型本身没价值，但外壳/批处理/工程细节可能有 —— 那正是"部分适用"。"""
    if feas["level"] == "no":
        return "no"
    if feas["level"] == "ok" and not cmp_["blockers"] and cmp_["overlap"] < 60:
        return "apply"
    return "partial"


def _pros_cons(topic, it, cmp_, feas, bucket, parts):
    pros, cons = [], []
    if cmp_["have_total"] == 0:
        pros.append(f"真空白：{topic['name']}这块本程序没有任何现成实现，扫到即增量")
    elif cmp_["overlap"] == 0:
        pros.append(f"与现有 {cmp_['have_total']} 项实现零重合，是另一条路")
    else:
        cons.append(f"与本程序已有重合 {cmp_['overlap']}%：" + "；".join(cmp_["matched"] or cmp_["matched_keys"])[:120])
    if feas["level"] == "ok":
        pros.append("六项关卡全过：拿到就能接，不用改架构")
    if bucket == "permissive":
        pros.append(f"许可 {it['license'] or '宽松'}，可直接改")
    m = _months_ago(it["updated"])
    if m is not None and m <= 6:
        pros.append("近半年仍在更新")
    if it["source"] == "github" and it["stars"] >= 500:
        pros.append(f"社区成熟（★{it['stars']}），踩坑有人踩过")
    elif it["source"] == "github" and it["stars"] < 20:
        cons.append(f"社区极小（★{it['stars']}），出问题只能自己啃")
    for c in feas["checks"]:
        if c["state"] == "no":
            cons.append(f"{c['k']}不合：{c['note']}")
        elif c["state"] == "cond":
            cons.append(f"{c['k']}要额外做：{c['note']}")
    if m is not None and m > 24:
        cons.append("两年没更新，依赖多半已烂")
    if not pros:
        pros.append("暂时只算个备选思路")
    return pros[:4], cons[:5]


def _verdict(it, cmp_, feas, apply_):
    """适配度的中文结论 —— 必须和 apply 三档一致，不能"判 partial 却写适用"。"""
    conds = [c for c in feas["checks"] if c["state"] == "cond"]
    if apply_ == "no":
        if feas["level"] == "no":
            bad = next(c["note"] for c in feas["checks"] if c["state"] == "no")
            return f"不适用 —— {bad}。"
        return "不适用 —— 关键关卡没过。"
    if apply_ == "apply":
        return f"适用 —— 直接补「{it['topic_name']}」这个缺口，按下面步骤接就行。"
    if cmp_["overlap"] >= 90:
        return (f"部分适用 —— 与本程序同源（重合 {cmp_['overlap']}%："
                f"{(cmp_['matched'] or cmp_['matched_keys'])[0]}），模型别搬，只抽它的外壳/批处理/工程写法。")
    if cmp_["overlap"] >= 60:
        tail = f"本机现有方案的天花板是「{cmp_['limit']}」" if cmp_["limit"] else "增量和现有实现有重叠"
        return f"部分适用 —— 与本程序已有方案重合 {cmp_['overlap']}%，只有当它能突破这点才值得换：{tail}"
    if cmp_["blockers"]:
        return "部分适用 —— 本机前置没通（" + "；".join(cmp_["blockers"])[:80] + "），补完再谈接这条。"
    if conds:
        return f"部分适用 —— 主体可用，但要先过「{conds[0]['k']}」：{conds[0]['note']}"
    return f"部分适用 —— 能做，但只是现有「{it['topic_name']}」链路的一处补强，不是换方案。"


def _id(url):
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]


def _rejudge(o):
    """已拍板、但本轮没再扫到的条目：原始 desc 已经不在存档里，就拿 what 当文本重算一遍判定，
    免得页面上出现"已采用 + 没有判定"的空壳（imgly 那种浏览器实现，本该被判不适用）。"""
    topic = next((t for t in TOPICS if t["id"] == o.get("topic")), None)
    if not topic:
        return o
    it = {"title": o.get("title") or "", "desc": o.get("what") or "", "url": o.get("url") or "",
          "license": o.get("license") or "", "stars": o.get("stars") or 0,
          "source": o.get("source") or "github", "updated": o.get("updated") or "",
          "extra": {"lang": o.get("lang") or ""}, "topic": topic["id"], "topic_name": topic["name"]}
    text = _text_of(it)
    soft, bucket = _hit(SOFT_CLOUD, text), _bucket(it["license"])
    parts = o.get("score_parts") or _score(topic, it, soft, bucket)
    cmp_ = _self_compare(topic, it)
    feas = _feasibility(topic, it, bucket, soft, cmp_)
    fv = _fit(topic, it, parts, cmp_, feas)
    apply_ = _apply_of(feas, cmp_)
    pros, cons = _pros_cons(topic, it, cmp_, feas, bucket, parts)
    o.update({"fit": fv["fit"], "fit_parts": fv["fit_parts"], "apply": apply_,
              "apply_cn": APPLY_CN[apply_], "verdict": _verdict(it, cmp_, feas, apply_),
              "self_cmp": cmp_, "feas": feas, "pros": pros, "cons": cons,
              "rejudged": True})
    return o


# ---------------------------------------------------------------- 主流程
def state() -> dict:
    if not STORE.exists():
        return {"version": 1, "last_scan": "", "items": [], "meta": {},
                "running": _running, "topics": [{"id": t["id"], "name": t["name"]} for t in TOPICS]}
    try:
        js = json.loads(STORE.read_text("utf-8"))
    except Exception:
        js = {"version": 1, "last_scan": "", "items": [], "meta": {}}
    js["running"] = _running
    js.setdefault("topics", [{"id": t["id"], "name": t["name"]} for t in TOPICS])
    # 老存档（没有适配度字段的那批）只补一个占位，别假装算过 —— 前端会提示"重新检索才有判定"
    stale = 0
    for it in js.get("items") or []:
        if "fit" not in it:
            it["fit"] = it.get("score") or 0
            it["apply"] = ""
            it["apply_cn"] = ""
            it["fit_parts"] = {}
            stale += 1
    if stale:
        js.setdefault("meta", {})["stale_items"] = stale
    # 排序口径是「适配度第一键、旧总分第二键」，不能只在扫描末尾排一次：
    # 老存档是按旧总分存的，直接读出来会把"适配度高但总分低"的条目压在后面，
    # 而界面上明写着"列表已按适配度从高到低排"——读的时候也必须按同一口径排。
    if js.get("items"):
        js["items"].sort(key=lambda x: (-x.get("fit", 0), -x.get("score", 0),
                                        x.get("topic", ""), x.get("title", "")))
    return js


def _save(js: dict):
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(js, ensure_ascii=False, indent=1), "utf-8")
    os.replace(tmp, STORE)


def due() -> bool:
    """距上次检索是否已满 SCAN_TTL_H 小时。

    这里连着踩过两个坑：
    1) 单位错误：把"月"换算成"天"就直接跟 24 比，等于要求 24 天；
    2) 时区错误：`last_scan` 写的是本机本地时间（UTC+8），却按 UTC 解析，
       刚扫完的记录会变成"8 小时后"，永远判不出到期 —— 启动从此不再自动检索。
    现在以 epoch 秒 `last_scan_ts` 为准，显示用的字符串只负责给人看。"""
    st = state()
    ts = st.get("last_scan_ts")
    if isinstance(ts, (int, float)) and ts > 0:
        return (time.time() - ts) / 3600.0 >= SCAN_TTL_H
    s = st.get("last_scan")
    if not s:
        return True
    try:
        # 老格式没有 ts：按本地时间解析（不能当 UTC）
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
        return (time.time() - dt.timestamp()) / 3600.0 >= SCAN_TTL_H
    except Exception:
        return True


def scan(on_progress: Optional[Callable[[float, str], None]] = None) -> dict:
    """跑一轮检索。纯 IO，不碰 GPU。
    互斥标志必须在 finally 里复位：中途异常若把它留在 True，之后手动/定时再也起不来。"""
    global _running
    if _running:
        return {"ok": False, "why": "已有一轮在跑"}
    _running = True
    try:
        return _scan_impl(on_progress)
    finally:
        _running = False


def _scan_impl(on_progress: Optional[Callable[[float, str], None]] = None) -> dict:
    t0 = time.time()
    prev = state()
    old = {it["id"]: it for it in prev.get("items") or []}
    stats, errors = {}, {}
    raw = []
    try:
        total_t = len(TOPICS)
        for i, t in enumerate(TOPICS):
            for fn, key in ((_gh, "github"), (_arxiv, "arxiv"), (_hf, "hf")):
                try:
                    for it in fn(t, stats):
                        it["topic"] = t["id"]
                        it["topic_name"] = t["name"]
                        raw.append(it)
                except Exception as e:      # 单源头失败不影响整轮
                    errors[key] = f"{type(e).__name__}: {e}"[:160]
            if on_progress:
                on_progress((i + 1) / total_t, f"已检索 {t['name']}")
    finally:
        pass

    # 主题内过滤：必须命中该主题锚词，且不碰硬性云/收费词
    kept, dropped = [], []
    for it in raw:
        t = next(x for x in TOPICS if x["id"] == it["topic"])
        text = " ".join([it["title"], it["desc"], " ".join(it["extra"].get("topics") or []),
                         " ".join(it["extra"].get("tags") or [])])
        low = text.lower()
        if not any(k.lower() in low for k in t["kw"]):
            dropped.append({"title": it["title"], "why": "与主题锚词无关"})
            continue
        if _hit(HARD_BLOCK, text):
            dropped.append({"title": it["title"], "why": "命中云端/收费词"})
            continue
        if _hit(DENY_DOMAIN, text):
            dropped.append({"title": it["title"], "why": "跨领域（不是我们的视频/图像链路）"})
            continue
        if _hit(LANG_NOISE, text):
            dropped.append({"title": it["title"], "why": "小语种专供（我们只用中/英）"})
            continue
        if _hit(DENY_APP, text):
            dropped.append({"title": it["title"], "why": "别的平台的插件/示例"})
            continue
        if it["source"] == "github" and it["extra"].get("fork"):
            dropped.append({"title": it["title"], "why": "纯 fork，没有独立改动"})
            continue
        soft = _hit(SOFT_CLOUD, text)
        bucket = _bucket(it["license"])
        parts = _score(t, it, soft, bucket)
        ana = _analyse(t, it, bucket, soft)
        # 与本程序对照 → 技术可行性 → 适配度（三者的顺序不能换：可行性要用到对照结论里的前置依赖）
        cmp_ = _self_compare(t, it)
        feas = _feasibility(t, it, bucket, soft, cmp_)
        fitv = _fit(t, it, parts, cmp_, feas)
        apply_ = _apply_of(feas, cmp_)
        pros, cons = _pros_cons(t, it, cmp_, feas, bucket, parts)
        tier = _tier(parts["total"])
        if it["source"] == "arxiv" and tier[0] == "A":
            # 论文永远不排进"可立刻落"：它只能给思路，落地还得自己写一遍
            tier = ("B", "值得排期")
        iid = _id(it["url"])
        keep = old.get(iid) or {}
        kept.append({
            "id": iid, "source": it["source"], "title": it["title"], "url": it["url"],
            "topic": t["id"], "topic_name": t["name"],
            "stars": it["stars"], "updated": (it["updated"] or "")[:19],
            "lang": it["extra"].get("lang") or "",
            "score": parts["total"], "score_parts": parts,
            "tier": tier[0], "tier_cn": tier[1],
            "seen_first": keep.get("seen_first") or datetime.now().strftime("%Y-%m-%d %H:%M"),
            "seen_last": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "status": keep.get("status") or "new", "decided_at": keep.get("decided_at") or "",
            "note": keep.get("note") or "",
            "fit": fitv["fit"], "fit_parts": fitv["fit_parts"],
            "apply": apply_, "apply_cn": APPLY_CN[apply_],
            "verdict": _verdict(it, cmp_, feas, apply_),
            "self_cmp": cmp_, "feas": feas,
            "pros": pros, "cons": cons,
            **ana,
        })

    # 同一条（同 url）被多个主题命中时只留分高的那次
    best = {}
    for it in kept:
        if it["id"] not in best or (it["fit"], it["score"]) > (best[it["id"]]["fit"], best[it["id"]]["score"]):
            best[it["id"]] = it
    # 每个主题最多留 4 条，且同一主题里来源要摊开（代码 / 权重 / 论文各一条优先），
    # 否则一个热词会把整页占满，人反而不想看了。同主题内先按适配度取。
    by_topic = {}
    for it in sorted(best.values(), key=lambda x: (-x["fit"], -x["score"])):
        by_topic.setdefault(it["topic"], []).append(it)
    items = []
    per_src = {"github": 2, "hf-mirror": 2, "arxiv": 1}   # 论文只留一条，别让它把整页占满
    for tid, lst in by_topic.items():
        took, seen_src = [], {}
        for it in lst:
            if len(took) >= 4:
                break
            if seen_src.get(it["source"], 0) >= per_src.get(it["source"], 2):
                continue
            took.append(it)
            seen_src[it["source"]] = seen_src.get(it["source"], 0) + 1
        items.extend(took)
    # 已拍板的条目永远留着（哪怕这轮没检索到），保证决策可追溯
    kept_ids = {i["id"] for i in items}
    for iid, o in old.items():
        if iid not in kept_ids and o.get("status") in ("accepted", "deferred", "rejected"):
            if not o.get("feas"):
                try:
                    o = _rejudge(o)
                except Exception:
                    pass
            items.append(o)
    items.sort(key=lambda x: (-x.get("fit", 0), -x.get("score", 0), x["topic"], x["title"]))

    st = {
        "version": 1,
        "last_scan": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "last_scan_ts": time.time(),
        "last_scan_secs": round(time.time() - t0, 1),
        "items": items,
        "meta": {
            "topics": len(TOPICS),
            "raw": len(raw),
            "kept": len(items),
            "dropped": len(dropped),
            "dropped_sample": dropped[:12],
            "source_calls": stats,
            "errors": errors,
            "policy": ["不涉及云端/收费：硬词直接剔除",
                       "必须本地可落地：无本地运行证据或强著佐/非商用/未知许可 → 只参考思路",
                       "论文只取思路，自行实现，不搬代码",
                       "是否采用由用户拍板，程序不自动改代码"],
            "fit_policy": ["排序第一键 = 适配度：缺口痛感 34% + 技术可行性 30% + 增量(1−与我们已有重合) 22% + 质量(热度/新鲜) 14%",
                           "可行性 6 关：运行面 / 显存(8G 硬门槛) / 交付形态 / 许可 / 纯离线 / 前置依赖，任一关不过就压到 25 分以内",
                           "对照基准是 radar.py 里的 CAPS：每主题写明本程序已有实现、实测数字、已知上限、未解前置",
                           "重合 ≥90% 判为不适用（我们早就这么做了），60–90% 判部分适用"],
            "caps": [{"id": t["id"], "name": t["name"],
                      "have": len((CAPS.get(t["id"]) or {}).get("have") or {}),
                      "blockers": len((CAPS.get(t["id"]) or {}).get("blockers") or []),
                      "limit": (CAPS.get(t["id"]) or {}).get("limit", "")} for t in TOPICS],
        },
        "topics": [{"id": t["id"], "name": t["name"], "base": t["base"]} for t in TOPICS],
    }
    _save(st)
    return {"ok": True, "kept": len(items), "dropped": len(dropped),
            "secs": st["last_scan_secs"], "errors": errors}


def decide(item_id: str, status: str, note: str = "") -> dict:
    if status not in ("new", "accepted", "deferred", "rejected"):
        raise ValueError("status 只能是 new/accepted/deferred/rejected")
    st = state()
    hit = None
    for it in st.get("items") or []:
        if it["id"] == item_id:
            it["status"] = status
            it["decided_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            if note:
                it["note"] = note[:300]
            hit = it
            break
    if not hit:
        raise KeyError("没有这条方案（可能已被新一轮检索替换）")
    _save({k: v for k, v in st.items() if k != "running"})
    return hit


async def auto_loop():
    """启动后按需扫一轮，之后每 30 分钟看一次是否过 24h。
    放后台协程，绝不阻塞启动；离线/断网只记错误。"""
    import asyncio
    await asyncio.sleep(20)          # 让健康检查、模型自检先跑
    while True:
        try:
            if due() and not _running:
                print("[radar] 距上次检索已满 24h，开始自动检索（约 2-3 分钟，后台跑）")
                r = await asyncio.to_thread(scan)
                print(f"[radar] 自动检索完成：保留 {r.get('kept')} 条，"
                      f"剔除 {r.get('dropped')} 条，用时 {r.get('secs')}s"
                      + (f"，错误 {r.get('errors')}" if r.get("errors") else ""))
        except Exception as e:
            print(f"[radar] 自动检索失败：{type(e).__name__}: {e}")
        await asyncio.sleep(AUTO_CHECK_S)