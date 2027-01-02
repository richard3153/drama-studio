"""后台配置：可视化面板的配置源（data/settings.yaml）。

设计取舍：
- 这份文件是"运行时配置"，不进 git（.gitignore 已覆盖 backend/data/*）；
- 模型选择不直接改写 models.yaml（那份带大量中文注释、记录着实测数据，
  yaml.dump 会把注释全丢掉），而是由 pick_model / shot_service 在选档前读这里的覆盖值；
- 服务地址与路径在进程启动最早期写进 os.environ，config.py 用 get(..., 默认值)
  读，所以改完"重启后端生效"；ComfyUI 启动参数（注意力后端）改完要重启 ComfyUI。
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SETTINGS_FILE = DATA_DIR / "settings.yaml"

# 默认值按本机现状给出：与 config.py / models.yaml 的默认保持一致，
# 这样面板首次打开时显示的就是"当前真实在跑的值"，不会因为缺项显示成空。
DEFAULTS: dict[str, Any] = {
    "server": {
        "comfyui_url": "http://127.0.0.1:8188",
        "comfyui_dir": r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI",
        "extra_model_paths": r"D:\Comfy-Desktop\extra_paths.yaml",
        "ollama_url": "http://127.0.0.1:11434",
        "ollama_model": "gemma4:e4b",
        # 【#322】给 Ollama 的 num_gpu（同时上几张卡的层）。留空 = 不指定（Ollama 自己决定）。
        # 现场：Ollama 0.40.23 在 621.47 驱动上拉起 llama-server 直接崩
        # `CUDA error: device kernel image is invalid`（GPU 路径不可用），
        # 但同一模型 `num_gpu=0` 纯 CPU 跑得通（4B 短答 2.3s）。
        # 所以做成可配：显卡/Runner 出问题时填 0 先保功能，修好驱动再清空回 GPU。
        "ollama_num_gpu": "",
        # 首帧视觉质检模型（看图对照镜头卡）。必须用 2b 级：
        # 实测 qwen3-vl:8b 在 8G 卡 + ComfyUI 常驻下只能部分上 GPU，
        # prefill 0.56 t/s、生成 1.6 t/s，一张图要 10 分钟以上（ollama 强制
        # --image-min-tokens 1024，每张图至少 1024 个视觉 token，躲不掉）。
        "qc_model": "qwen3-vl:2b",
        # 【#301】拆解模式：pipeline = 层2 镜头表 + 层3 单镜画面；
        # chunk = 老的分段拆解（一次出 3~6 镜的全字段）。
        # pipeline 任一步失败会自动回落 chunk，不会让整集拆解作废。
        "breakdown_mode": "pipeline",
        # 【#301】层2（切镜）用的模型。留空 = 跟 ollama_model（4b）。
        # 实测这台 8GB 卡上 qwen3:8b + 8k 上下文会往 CPU 掉页，一次镜头表 5 分钟起，
        # 所以默认不用 8b；16G 以上的卡可以改成 qwen3:8b 再试。
        "breakdown_plan_model": "",
        # Blender 可执行文件（真 3D previz 后端）。留空则回退到
        # D:\WFMJ\tools\blender-4.2.23-windows-x64\blender.exe
        "blender_exe": "",
        # 【#429k】ComfyUI 显存档位（只影响下一次拉起，改完要点「重启 ComfyUI」）：
        #   auto      什么都不加，交给 ComfyUI 的 DynamicVRAM（默认，本机现状）
        #   headroom  --vram-headroom N：让 ComfyUI 额外保持 N GB 空闲，给 Ollama/系统让路
        #   disk      --fast-disk：权重走 NVMe 换页（连系统内存都见底时用，明显更慢）
        #   nodynamic --disable-dynamic-vram --lowvram：排障对照档
        # ⚠ 不要照抄网上的 `--lowvram` 单独使用：本机 DynamicVRAM 默认开，
        #   官方 help 写明 "--lowvram doesn't do anything if dynamic vram is enabled"。
        # ⚠ headroom 的数值不是"留得越多越安全"。#429k A/B 实测（8G 卡 / SDXL 832×1216 /
        #   20 步 / 热态）：0.5G 把采样期最低空闲从 0.67G 抬到 1.07G、只多花 1.8s（+9%）；
        #   1.5G 反而掉到 0.60G、单图多花 6.6s（+35%）——超过模型驻留临界点后要靠频繁换页，
        #   既更慢、低谷也更低。所以默认 0.5，不是 1.5。
        # 【#429k4】默认档位从 auto 改成 headroom 0.5（用户 2027-01-02 拍板）。
        #   依据是视频链路实测（#429k3）：H3 turbo 耗时持平、ref2va 反而快 7%，
        #   采样期最低空闲显存 0.31→0.89G（2.9 倍）；并行 LLM 吞吐 9.8→15.2 tok/s。
        #   代价只有单图 +9%——而这个程序的主要产出是视频，所以这个交易是赚的。
        "comfy_vram_profile": "headroom",
        "comfy_vram_headroom_gb": 0.5,
        # 【#429m】整机显卡锁的等待上限（秒）。进程内已由队列 + adapter 闸门串行，
        #   这一层管的是**别的进程**（手工探针 / 回填脚本 / 另开的后端）：见
        #   scheduler/gpu_lockfile.py。等满这个时间还拿不到就报"显卡被另一个进程占着"
        #   （任务标 interrupted，可「继续」），不做"等不到也硬上"。
        #   默认 300s：够一条短视频/一次预热跑完；长视频要等就由用户自己决定继续等。
        "gpu_lock_wait_s": 300,
    },
    "models": {
        "default_image": "img_qwen_image",
        "ref_image_photo": "img_realvisxl",
        "ref_image_anime": "img_animaginexl",
        # 【#385】"其余一律 turbo"：普通分镜视频（i2v）/ 续写 / 批量的默认档就是 H3 turbo。
        # 原来是 vid_wan21_480p（Wan2.1 480P），画质与音画同步都弱一档。
        "default_video": "vid_h3_turbo",
        # 【#429s】长镜分段：想要的时长超过模型单段上限（H3 10s / Wan 5s）时，
        # 拆成 N 段生成 + 末帧接力 + ffmpeg 无损拼接，而不是悄悄截短。
        # **代价：总耗时 ≈ 段数 × 单段耗时**（15s = 三次采样）。默认 on，因为关掉
        # 的后果不是"更快"，是"15s 变 10s 而没人告诉你"。
        "h3_long_segment": "on",
        "h3_seg_seconds": 5,
        # 【#385】"带参考图"档默认 ref2va（参考图专用底模）；其余链路一律 turbo。
        # 转场/首尾帧与分镜参考生视频共用这一个设置项。
        "ref_video": "vid_h3_ref2va",
        "talk_video": "vid_talk_infinitetalk",
        # 放大引擎（upscale 任务用）：auto=按风格族选 ESRGAN（<1GB、秒级）；
        # up_seedvr2_3b=SeedVR2 3B 扩散修复式放大（4.2GB、分钟级、细节保真更好）
        "upscale_model": "auto",
        # H3 视频的长边像素。H3 训练分辨率约 1MP（长边 1344），但 8G 显存跑 1344 时
        # 32B 文本编码器 + int8 主模型疯狂换页：项目 7 冒烟测试一条 3 秒 768x1344 的
        # 视频跑到 70 分钟还停在采样 2/4。降到 960（约 0.5MP）把换页压力砍一半，
        # 16G 以上的卡可以调回 1344。
        "h3_long_side": 960,
        # 【#370】H3 视频解码器：Sol-H3-VAE（24 层非因果、从 36 层原解码器蒸馏，
        # 同 latent 进、同帧出，官方口径 768p 5 秒片段 12.5s→5.0s）。
        #   auto      = 本地有 `minimax_h3_sol_vae_int8_convrot.safetensors` 就换，没有就用模板自带
        #   off       = 强制用模板自带的 `minimax_h3_video_vae_fp16`（**当前默认**）
        #   其它字符串 = 直接当文件名（bf16 底模可填 *_sol_vae_fp16）
        # 只换"喂给 VAEDecode 的那只 VAELoader"，音频 VAE 与条件编码路径不动；
        # pi-H3 档走 DWD Decode、根本不解码视频 latent，不受这里影响。
        # 实测（544x960 / 73 帧 / 只解码不采样 / 8G 卡）：原 fp16 解码器 140.8s，
        # Sol int8 140.9s（**没有更快**），Sol fp16 355.8s（慢 2.5 倍）。
        # 原因是 8G 上解码瓶颈在换页与落盘、不在解码层数；速度没赚到，
        # 而两版解码器输出帧间 PSNR 只有 28.9dB（画面确有差异），所以默认关。
        # 16G 以上的卡想试再切 auto。
        "h3_vae": "off",
        # 【#371】H3 latent 域 3D 放大倍数（0=关）。解码前把视频 latent 放大，
        # 由 `MiniMaxH3LatentUpscaleWithModel` + `minimax_h3_latent_upscaler_3d_v1_bf16` 做，
        # 时序一致（不像 Real-ESRGAN 逐帧超分那样逐帧闪），8G 卡上 1.5 已经吃满，
        # 2.0 只在 16G 以上试。目标尺寸按倍数×当前画幅，向上对齐 32。
        "h3_upscale": 0.0,
        # 【#372】官方 10 个镜头语言 embeddings（minimaxh3_*）注入视频提示词：
        #   auto = 命中镜头内容关键词就挂（最多 2 个），没有相关词就不挂
        #   off  = 完全不挂
        # 只在 H3 系提示词里生效（Wan/LTX 的编码器不认这个语法，写进去等于脏词）。
        "h3_embeds": "auto",
        # LTX-2.3（#204）：长边像素。22B fp8 + Gemma 12B 编码器在 8G 上全靠分页，
        # 512 长边（9:16 → 288x512）是"先跑通"的档；16G 以上可以调到 768/960 换画质。
        # 帧数上限由 shot_service._ltx_length 控（8k+1 @25fps，最多 121 帧≈4.8s）。
        "ltx_long_side": 512,
        # 【#376】"短镜头优先档"：不超过 N 秒的普通镜自动走 LTX-2.3（8G 上约 2 分钟，
        # H3 要 5–45 分钟）；0 或 enabled=false 关闭。这两个键原先**只存在于
        # data/settings.yaml**、DEFAULTS 里没有，于是面板一保存就 KeyError / 被白名单静默丢弃
        # （settings.yaml 里的值能读，但改不动）——现在补齐。
        "ltx_short_shot_enabled": False,
        "ltx_short_shot_max": 3.0,
        # 视频任务"多久没进度就判卡死"。只对"收到过 ws 进度事件"的任务生效，
        # 到点会主动中断 ComfyUI 并报错（可重试），不会无限占着显卡。
        "video_stall_minutes": 45,
        # 视频采样模式（Wan 系模板里的 WanFlowVelocity 节点）：
        #   flow                = 标准 flow matching，latent 按 sigma 叠噪、从纯噪声起跑（默认）
        #   img_to_img_velocity = 图生图速度矢量采样，不再叠噪，直接以参考 latent 为初值
        #                         ｜i2v 下这个 latent 是 WanFirstLastFrameToVideo 造的全零底，
        #                           等于把起点从"纯噪声"换成"零场"，靠首帧条件自己推内容
        # 换了要重跑对比：同一首帧同种子，两条各出一版再定。
        "video_sampling": "flow",
        # 采样 shift（flow matching 的时间步位移）。Wan2.1 内置就是 8.0，改这里等于覆盖它。
        "video_shift": 8.0,
        # 【#310】previz 白模 → H3 Fun-ControlNet 深度硬条件：
        #   off  = 默认关（白模只是"体块示意"，还没写 blocking 的分镜锁不出真实站位，
        #          自动全开会把模板里的默认路人/默认桌子焊进成片）
        #   auto = 每镜自动（有白模就渲深度片；渲不出/画面没层次时自动退回纯 i2v）
        # 单镜还能在 `fx_off` 里写 `no_previz` 摘掉某一镜。
        "previz_control": "off",
        # 权重档：v1（2.14GB / 每 10 层注入）= 8G 卡默认；v2（4.22GB / 每 5 层）= 更贴
        # 官方口径但更吃换页，16G 以上再换。
        "previz_control_patch": "minimax_h3_fun_controlnet_union_pruned_int8_convrot.safetensors",
        # 控制强度与前 75% 生效：H3 官方 T8 节点的默认档（depth / 0.7 / 0.75）。
        # 强度拉满会把白模的方头方肩画进成片，0.5-0.8 是"管站位不管造型"的区间。
        "previz_control_strength": 0.7,
        "previz_control_end": 0.75,
        # 【#429t】长镜分段的接缝柔化：每次 extend 拼完，在新建的那道缝上做 3 帧
        # 线性过渡（15.36→8.03 实测）。代价是整条重编码一次（544×960 约 2–4 s/条），
        # 柔化失败会自动退回未柔化的无损拼接版，不影响出片。写 off 完全不碰编码。
        "seam_soften": "on",
    },
    "lora": {
        "dir": r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models\loras",
        "video_step_lora": "lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors",
        "enable_video_step_lora": True,
    },
    "accel": {
        "attention": "pytorch",   # pytorch | sage
        # 只在"关掉步数蒸馏 LoRA"时才用的采样步数：蒸馏 LoRA 旁路后 4 步必糊，
        # 抬到 20 步（16-24 区间实测可用）。开着蒸馏时工作流自带 4 步，这个值不参与。
        "video_steps": 20,
        # 【#429c】首帧/帧图按档位挂少步蒸馏 LoRA（4~8 步）。实测 2511 编辑通道
        # 271s/张 → 37s、文生图通道 64.6s → 21s。关掉则按模板原步数走（更慢、细节略足），
        # 这是排查"画质变差是不是蒸馏档造成的"时的对照开关。
        "image_distill_lora": True,
        # 【#429e/#429f】首帧出完后，把 `hand_qc` 报 issues 的手按手框裁片重画一遍（20 步、
        # 不挂蒸馏）。默认关。代价按手数算（#429h 实测）：约 2 只/镜 × 25 秒 = +50 秒/镜，
        # 一集 24 镜最多 +20 分钟；ep2 整集 9 镜里 5 镜触发、共 12 只手。这笔开销会被
        # "质检不合格换种子重出"的波动掩盖（ep2 带修手 21.2 分钟 / 不带 27.7 分钟）。
        # #429f 起"可疑手"（指缝窄于 0.16 但没到判死线）也算目标——这是为"3 根手指被 21 点
        # 套成 5 指"这类几何上抓不到的手补的，它不改变 hand_qc 的 ok（不触发重出）。
        # 只有手框短边 ≥30px 的才修（更小的手关键点不可信，重绘等于让模型凭空编指节）。
        "hand_lock": False,
        # 【#429t】把资产库的 `characters.persona` / `props.usage` 接进提示词
        # （persona → 视频层 performance 段，persona 里的体态词 → 首帧 bearing 段，
        # usage → 本镜确有该道具时的 interaction 段）。零 LLM、零显存：只拼字符串。
        # 关掉 = 回到 #429s 状态（字段只落库、生成链路不读）。默认开，因为只有本镜真带
        # 这两个字段的镜头才受影响，字段为空的项目（P47 实测）提示词逐字不变。
        "persona_usage": True,
    },
    # 【#394】本地 LLM 选型（视觉/拆解/剧本各自一档，见 services/llm_router.py）。
    # 留空或 auto = 交给路由按「角色 + 显存 + 实测分」自己挑；填具体模型名 = 钉死这一档。
    # 之所以单独一组：LLM 是**唯一完全不烧 ComfyUI、可以换供应商**的一环，
    # 而三处调用（剧本长文 / 拆解长 JSON / 看图质检）对模型的要求根本不兼容。
    "llm": {
        "script_model": "",      # 剧本/大纲：要文笔与长段连贯
        "breakdown_model": "",   # 拆解：一次 12~25 镜的长 JSON
        "plan_model": "",        # 切镜表：短 JSON，越快越好
        "qc_model": "",          # 首帧质检：必须 vision
        "repair_model": "",      # JSON 修补：小模型够用
        "ban": "",               # 黑名单（逗号分隔），比如某版模型复读就写进来
        # 【P44·2026-12-29】撞上限后的自动续写 / 超长输入的自动分段（用户"全部"口径）。
        # auto_continue：模型 `done_reason=length`（输出被 num_predict 砍断）时，
        #   把已写内容末尾接上，再发一次"从断点继续、不要重复"的请求并拼接，
        #   最多 continue_rounds 轮。拆解这类长 JSON 同样生效（续段不强加 JSON 外壳）。
        # auto_chunk：输入本身就超过 num_ctx 时，把最长的那一段材料切成 2–4 块分别处理，
        #   再合并成一份结果（map-reduce）。input_budget_ratio 是触发线。
        "auto_continue": "on",
        "continue_rounds": 3,
        "auto_chunk": "on",
        "input_budget_ratio": 0.78,
    },
    # 元素特效（fx_engine）——**#197 起默认不再生成画面内容**。
    # 历史：原来出片后逐帧合成雨雪雷电，理由是"让模型自己画雨，雨丝逐帧变形闪烁，
    # 糊成一片；程序层是确定性渲染，不会抖"。
    # 现口径（用户 2026-12-10）："特效部分也通过模型直接生成，不再使用程序代码生成"。
    # 程序层生成的东西（雨丝/雾/闪电/火光/光晕/冲击顿帧/接触下沉）一律停用，
    # 全部改由提示词驱动模型绘制（见 services/fx_prompt.py）。留在下面的参数不是死的
    # ——把 model_only 改回 False 就整条恢复，用于对比或回滚。
    "fx": {
        "enabled": True,
        # 【#197 用户口径】"特效部分也通过模型直接生成，不再使用程序代码生成"。
        # model_only=True 时：雨/雾/雷电/火光/光晕/冲击/接触这些**画面内容**一律
        # 由扩散模型按提示词画，程序层不再生成；只有 light_lock（逐帧去闪烁、
        # 色偏回正）还留着——那是画质稳定，不是"造一个不存在的效果"。
        # 想回到"程序叠特效"的老路，把这里改 False 即可（代码都还在）。
        "model_only": True,
        # 火焰层实测只到"贴地火/熔岩光"的质感，够用在烧穿地面的镜头，
        # 不够用在火舌腾起的特写，所以默认关，需要时手动开。
        "allow_fire": False,
        "rain_density": 0.90,
        "fog_density": 0.35,
        # 只在 model_only=False（程序层真的会叠特效）时才有意义：那时要把提示词里
        # 同类的环境词剥掉，否则"两套雨打架"。model_only=True 下这个开关不生效
        # ——特效全靠提示词，剥了就什么都没了。
        "strip_video_prompt": True,
        # 冲击力设计（#173，impact_fx）：只对打斗/碰撞镜生效（detect_action=="strike"）。
        # 这四样都是"帧间节奏"处理，扩散模型逐帧独立生成做不出来，写提示词只会乱抖。
        "impact_enabled": True,
        "impact_hold": 0.10,      # 顿帧时长（秒）：命中后同一画面冻结这么久
        "impact_flash": 0.78,     # 冲击闪强度（0~1，只作用在命中第一帧）
        "impact_shake": 1.0,      # 震屏幅度倍数（峰值约 16px）
        "impact_smear": 0.35,     # 径向拉伸强度（0.7 会把画面糊成一片）
        # 光影连续性（#175，light_fx）：逐帧去闪烁 + 色偏回正。
        # i2v 每帧重新猜曝光，提示词写"exposure consistent"对它无效，只能成片层做。
        "light_lock": True,
        "light_max_gain": 0.10,   # 单帧曝光最大矫正幅度（±10%，再大就洗画面）
        "light_slew": 0.15,       # 相邻帧增益变化限幅（0.04 太小追不上 i2v 的抖动，实测压不住）
        "light_tint": 0.5,        # 色偏回正强度（1.0 会把闪电/霓虹的偏色也抹掉）
        "light_segment": True,     # 分段取基准：开灯/出阴影这类真实明暗变化不被压平
        # 接触动力学（#176，contact_fx）：受力的重量感与"卡感"。
        # 与 impact 互斥（冲击镜让位），幅度故意很小——再大就像信号不稳
        "contact_enabled": True,
        "contact_sag": 4.6,        # weight：接触后整幅下沉峰值（px @480 短边）
        # 第一版 2.6 真机量测得到但"看得出、不敢说有重量"。4.6 是按"短边 0.96%"
        # 取的——真人坐下/落地时，画面里人物的下降幅度大概就是这个量级
        "contact_rebound": 1.5,    # weight：回弹过冲（跟着 sag 一起放大，否则回弹看起来是"卡住"）
        "contact_settle": 0.60,    # weight：从沉到底到归位的时间（秒）
        "contact_grip_hold": 0.10, # grip：抓住那一下卡住的时长（秒，约 2.4 帧@24fps）
        "contact_push": 2.4,       # grip：被拽的横向位移（px @480 短边）
        # 镜头光晕（#177，lens_flare）：强光直射镜头时的 ghost/拉丝/雾化。
        # 幅度同样克制——gain 0.42 是"看得出有强光"，再往上就成糊了一层白
        "flare_enabled": True,
        "flare_gain": 0.55,      # 光晕总强度（0~1.2，超过 0.7 开始糊画）
        "flare_ghosts": 5,       # 鬼影个数（真实变焦镜头常见 4~8 个）
        "flare_streak": 0.55,    # 横向拉丝强度（anamorphic，0=不拉丝）
        "flare_veil": 0.035,     # 整幅雾化提亮（镜头内散射）
    },
    # 【#319】任务队列：轻量（纯 CPU）通道的并发上限。
    # 抠图 / 音轨识别不占显卡，但都吃 CPU 核；并发太高会互相抢核反而变慢
    # （实测 1 条 CPU 抠图约 0.5 s，3 条同时跑并没有更快，还让进度条疯狂抖）。
    # 默认 1；机器核心多时可以调到 2–4，改完下一条任务派出即生效。
    # 【P44·2026-12-29】生图提示词的文本上限（Qwen-Image 文本编码器内部截断，超出静默丢）。
    # prompt_token_budget：单个编码器能吃的大致 token 数（估算法见 app/prompt_budget.py）。
    # prompt_tail_concat：超预算时把续段用第 2 个编码器 + ConditioningConcat 拼进去；
    #   off 时只做"切到预算内"（续段丢弃，日志会写丢了多少）。
    "img": {
        "prompt_token_budget": 512,
        "prompt_tail_concat": "on",
    },
    "queue": {
        "light_concurrency": 1,
    },
}

# 允许写入的键（白名单；避免前端误传把 yaml 写坏）
_ALLOWED = {
    "server": {"comfyui_url", "comfyui_dir", "extra_model_paths", "ollama_url", "ollama_model",
               "ollama_num_gpu",
               "qc_model", "blender_exe", "breakdown_mode", "breakdown_plan_model",
               # 【#429k】ComfyUI 显存档位（只影响下一次拉起）
               "comfy_vram_profile", "comfy_vram_headroom_gb",
               # 【#429m】整机显卡锁等多久（秒）。漏进白名单的后果很隐蔽：save() 对
               # 白名单外的键是**静默丢弃**，PUT 照样返 200、面板显示"已保存"，
               # 而 yaml 里一直是 300——锁的等待时间永远改不动，排查时还会误判成"锁没生效"。
               "gpu_lock_wait_s"},
    "models": {"default_image", "ref_image_photo", "ref_image_anime",
               "default_video", "ref_video", "talk_video", "upscale_model",
               "h3_long_side", "video_stall_minutes", "video_sampling", "video_shift",
               "ltx_short_shot_enabled", "ltx_short_shot_max",
               # 【#370/#371/#372】H3 模型补齐落地新增的三个开关
               "h3_vae", "h3_upscale", "h3_embeds",
               "previz_control", "previz_control_patch", "previz_control_strength",
               "previz_control_end",
               # 【#429s】长镜分段：漏进白名单 = PUT 返 200 但 yaml 一直是默认值
               "h3_long_segment", "h3_seg_seconds",
               # 【#429t】接缝柔化开关（同一条坑：不在白名单里就永远改不动）
               "seam_soften"},
    "lora": {"dir", "video_step_lora", "enable_video_step_lora"},
    "accel": {"attention", "video_steps", "image_distill_lora", "hand_lock",
              "persona_usage"},
    "fx": {"enabled", "allow_fire", "rain_density", "fog_density", "strip_video_prompt",
           "impact_enabled", "impact_hold", "impact_flash", "impact_shake", "impact_smear",
           "light_lock", "light_max_gain", "light_slew", "light_tint", "light_segment",
           "contact_enabled", "contact_sag", "contact_rebound", "contact_settle",
           "contact_grip_hold", "contact_push",
           "flare_enabled", "flare_gain", "flare_ghosts", "flare_streak", "flare_veil"},
    "queue": {"light_concurrency"},
    "llm": {"script_model", "breakdown_model", "plan_model", "qc_model",
            "repair_model", "ban",
            "auto_continue", "continue_rounds", "auto_chunk", "input_budget_ratio"},
    "img": {"prompt_token_budget", "prompt_tail_concat"},
}


def _deep_merge(base: dict, patch: dict) -> dict:
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in base.items()}
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


_CACHE: dict[str, Any] = {"stamp": None, "cfg": None}


def load() -> dict:
    # 【#384】这份配置被高频调用：`ComfyUIAdapter._run_locked` 每出一张图都问一次
    # 服务地址/并发，原来每次都重新读盘 + 解析 YAML。现在按 (mtime, size) 缓存，
    # 文件一改立刻失效（「后台配置」面板保存后仍然即时生效）。
    # 顺带把"PyYAML C 扩展把进程打崩"的暴露面压到最小（见 app/__init__.py）。
    try:
        _st = SETTINGS_FILE.stat()
        stamp = (_st.st_mtime_ns, _st.st_size)
    except OSError:
        stamp = None
    if _CACHE["stamp"] == stamp and _CACHE["cfg"] is not None:
        return json.loads(json.dumps(_CACHE["cfg"]))
    cfg = json.loads(json.dumps(DEFAULTS))   # 深拷贝
    if SETTINGS_FILE.exists():
        try:
            raw = yaml.safe_load(SETTINGS_FILE.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                cfg = _deep_merge(cfg, raw)
        except Exception:
            pass
    _CACHE["stamp"] = stamp
    _CACHE["cfg"] = cfg
    return json.loads(json.dumps(cfg))


def _to_bool(v) -> bool:
    """把面板/接口可能传的 "false"/"0"/"" 也当假——bool("false") 是 True，
    不处理会把"关掉蒸馏 LoRA"这种开关点成开的。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v).strip().lower() not in ("", "0", "false", "no", "off", "none")


def save(patch: dict) -> dict:
    """合并写入（白名单过滤 + 类型纠正），返回保存后的完整配置。"""
    cur = load()
    clean: dict[str, dict] = {}
    for grp, vals in (patch or {}).items():
        if grp not in _ALLOWED or not isinstance(vals, dict):
            continue
        for k, v in vals.items():
            if k not in _ALLOWED[grp]:
                continue
            if isinstance(DEFAULTS[grp][k], bool):
                v = _to_bool(v)
            elif grp == "models" and k == "h3_upscale":
                # 【#371】latent 放大倍数是**小数**（1.5），不是档位名。
                # 走下面任何一条分支都会被毁：int 分支把 1.5 截成 1（等于关掉放大），
                # models 分支直接丢弃。这里单独按 float 收，再夹到 0 或 1.01–2.0。
                try:
                    v = float(v)
                except Exception:
                    continue
                v = 0.0 if v <= 1.0 else max(1.01, min(2.0, v))
            elif isinstance(DEFAULTS[grp][k], float):
                # 【#376】其它小数键（如 ltx_short_shot_max = 3.0）：同样不能进
                # 下面那条"models 只收字符串"的分支，否则面板存了等于没存。
                try:
                    v = float(v)
                except Exception:
                    continue
            elif isinstance(DEFAULTS[grp][k], int) and not isinstance(v, str):
                try:
                    v = int(v)
                except Exception:
                    continue
            elif isinstance(DEFAULTS[grp][k], int) and isinstance(v, str):
                try:
                    v = int(v.strip())
                except Exception:
                    continue
            elif grp == "models" and not isinstance(v, str):
                # 模型档必须是"档位名"字符串：传 dict/list 时 str() 会存成
                # "{'x': 1}" 这种垃圾键，pick_model 直接找不到档、整条链路崩。
                continue
            elif not isinstance(v, str):
                v = str(v)
            if grp == "accel" and k == "video_steps":
                v = max(1, min(80, int(v)))          # 采样步数兜底夹到可用区间
            if grp == "queue" and k == "light_concurrency":
                # CPU 通道并发：夹到 1–4。上限不是性能限制而是"再高就抢核"，
                # 8 核以下机器 1 条最快（实测 3 条并发没有更快）。
                v = max(1, min(4, int(v)))
            if grp == "accel" and k == "attention":
                v = str(v).strip().lower()
                if v not in ("pytorch", "sage"):
                    continue                          # 只认这两个，别把启动参数写歪
            clean.setdefault(grp, {})[k] = v.strip() if isinstance(v, str) else v
    cfg = _deep_merge(cur, clean)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(
        "# Drama Studio 运行时配置（前端「后台配置」面板读写；不进 git）\n"
        + yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    return cfg


def get(group: str, key: str, default=None):
    return (load().get(group) or {}).get(key, default)


def as_bool(group: str, key: str, default: bool = False) -> bool:
    """读一个"开关"型配置。`on/off/true/false/1/0` 都认（面板传的是字符串）。"""
    v = get(group, key, "on" if default else "off")
    return _to_bool(v)


def model_overrides() -> dict:
    """role → model_key 覆盖（pick_model 用）。

    只覆盖"主链路"角色：portrait/scene/prop/image_edit 统一跟 default_image 走，
    video 跟 default_video 走。参考链路（首帧锁脸/转场双帧/口型）是显式点名，
    不经过这里，避免互相串味。
    """
    m = load().get("models") or {}
    img = (m.get("default_image") or "").strip()
    vid = (m.get("default_video") or "").strip()
    out = {}
    if img:
        for role in ("portrait", "scene", "prop", "image_edit", "grid9"):
            out[role] = img
    if vid:
        out["video"] = vid
    return out


def bootstrap() -> None:
    """进程最早期把服务地址/路径写进环境变量（config.py 之后读到的就是新值）。

    只用 setdefault：外部显式设置的 DRAMA_* 环境变量优先级更高，不被面板覆盖。
    """
    srv = load().get("server") or {}
    mapping = {
        "DRAMA_COMFYUI_URL": srv.get("comfyui_url"),
        "DRAMA_COMFYUI_DIR": srv.get("comfyui_dir"),
        "DRAMA_EXTRA_MODEL_PATHS": srv.get("extra_model_paths"),
        "DRAMA_OLLAMA_URL": srv.get("ollama_url"),
    }
    for k, v in mapping.items():
        if v:
            os.environ.setdefault(k, str(v))
    acc = load().get("accel") or {}
    if str(acc.get("attention") or "").lower() == "sage":
        os.environ.setdefault("DRAMA_USE_SAGE_ATTENTION", "1")
