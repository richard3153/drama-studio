# ComfyUI 工作流模板（`backend/workflows/`）

程序按名字加载这里的 JSON，改写节点参数后提交给本机 ComfyUI（`127.0.0.1:8188`）。

**三条规矩**

1. 这些文件是 **API 格式**（`节点id → {class_type, inputs}`），代码按节点 id 定位赋值——
   只改参数不改 id；要重画工作流请另存新文件并在 service 里换名字。
2. 换机器部署时，`权重文件` 那一列就是必须放到 `backend/models/` 下的清单（模型只从 hf-mirror 取）。
3. 新增工作流：JSON 放进来 → 在对应 service 里加 `workflow=` 与参数映射 →
   在 `scripts/gen_workflow_index.py` 的 `PURPOSE` 里补一句用途 → 重跑脚本。

共 **35** 个工作流。

| 文件 | 用途 | 节点 | 权重文件 | 调用位置 |
|---|---|---|---|---|
| `char_portrait.json` | 角色立绘（SDXL 基线，兜底档） | 7 | `AnythingXL_v50.safetensors` | `asset_service.py`、`prompt_optimizer.py`、`shot_service.py` |
| `char_portrait_flux2.json` | 角色立绘（FLUX.2，质感档） | 10 | `flux-2-klein-4b-fp8.safetensors`<br>`qwen_3_4b.safetensors`<br>`flux2-vae.safetensors` | `asset_service.py`、`vram.py` |
| `char_portrait_qwen.json` | 角色设计图（Qwen-Image，三视图/设计板） | 9 | `qwen_image_2.1_int8_convrot.safetensors`<br>`qwen3vl_8b_int8_convrot.safetensors`<br>`qwen_image_2.1_vae_bf16.safetensors` | `asset_service.py`、`prompt_optimizer.py`、`shot_service.py` |
| `char_portrait_qwen_2512.json` | 角色设计图 2512 版节点组合（当前默认） | 11 | `qwen-image-2512-fp8.safetensors`<br>`Qwen-Image-2512-Lightning-4steps-V1.0-bf16.safetensors`<br>`qwen_2.5_vl_7b_fp8_scaled.safetensors`<br>`qwen_image_vae.safetensors` | `asset_service.py` |
| `char_qwen_edit_multi.json` | 多图参考合成：角色 + 场景 + 道具 → 合成图 | 12 | `qwen_image_edit_2511_fp8_e4m3fn.safetensors`<br>`qwen_2.5_vl_7b_fp8_scaled.safetensors`<br>`qwen_image_vae.safetensors` | `shot_service.py` |
| `char_qwen_img2img.json` | 角色换装 / 局部改（Qwen 图生图，保脸） | 11 | `qwen_image_2.1_int8_convrot.safetensors`<br>`qwen3vl_8b_int8_convrot.safetensors`<br>`qwen_image_2.1_vae_bf16.safetensors` | `asset_service.py`、`craft_rules.py`、`shot_service.py` |
| `cutout_birefnet.json` | 抠图 / 去背景（BiRefNet，CPU 通道） | 3 | — | `cutout_service.py` |
| `grid_storyboard.json` | 分镜拼版表（一版多格，审分镜节奏） | 7 | `AnythingXL_v50.safetensors` | `api.py`、`db.py`、`shot_service.py` |
| `hunyuan3d_shape.json` | 图生 3D 白模（Hunyuan3D，比例校准） | 10 | `hunyuan3d-dit-v2_fp16.safetensors` | `shot_service.py` |
| `i2v_first_last.json` | 首尾帧图生视频（定起落，防漂移） | 18 | `Wan2.2-I2V-A14B-HighNoise-Q4_K_S.gguf`<br>`wan2.2_i2v_A14b_high_noise_lora_rank64_lightx2v_4step_1022.safetensors`<br>`Wan2.2-I2V-A14B-LowNoise-Q4_K_S.gguf`<br>`wan2.2_i2v_A14b_low_noise_lora_rank64_lightx2v_4step_1022.safetensors`<br>`umt5_xxl_fp8_e4m3fn_scaled.safetensors`<br>`wan_2.1_vae.safetensors` | `shot_service.py` |
| `i2v_wan21_480p.json` | 图生视频基线（Wan2.1 480p，快速验证） | 14 | `Wan2_1-I2V-14B-480P_fp8_e4m3fn.safetensors`<br>`lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors`<br>`umt5_xxl_fp8_e4m3fn_scaled.safetensors`<br>`wan_2.1_vae.safetensors` | `shot_service.py` |
| `infinitetalk_talk.json` | 口播说话头（InfiniteTalk，对白镜头） | 19 | `Wan2_1-I2V-14B-480P_fp8_e4m3fn.safetensors`<br>`lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors`<br>`umt5-xxl-enc-fp8_e4m3fn.safetensors`<br>`Wan2_1-InfiniteTalk-Single_fp8_e4m3fn_scaled_KJ.safetensors`<br>`clip_vision_h.safetensors`<br>`wan_2.1_vae.safetensors` | `shot_service.py` |
| `prop_sdxl.json` | 道具单图（SDXL） | 7 | `AnythingXL_v50.safetensors` | `asset_service.py` |
| `prop_text_ideogram4.json` | 带文字道具（Ideogram4 写中文字面） | 15 | `ideogram4_fp8_scaled.safetensors`<br>`ideogram4_unconditional_fp8_scaled.safetensors`<br>`qwen3vl_8b_int8_convrot.safetensors`<br>`flux2-vae.safetensors` | `asset_service.py` |
| `prop_text_inpaint.json` | 道具文字局部重写（只改字不动画面） | 11 | `qwen_image_2.1_int8_convrot.safetensors`<br>`qwen3vl_8b_int8_convrot.safetensors`<br>`qwen_image_2.1_vae_bf16.safetensors` | `text_edit_service.py`、`text_prop.py` |
| `prop_text_moss.json` | 带文字道具（MOSS 文字渲染档） | 10 | `moss_image_sft_int8_convrot.safetensors`<br>`MOSS-Image-SFT-8-steps-dmd.safetensors`<br>`qwen3.5_9b_int8_convrot.safetensors`<br>`flux2-vae.safetensors` | `asset_service.py` |
| `refine_img2img.json` | 局部精修（img2img 低强度，只改瑕疵） | 9 | `AnythingXL_v50.safetensors` | `asset_service.py`、`shot_service.py` |
| `sam3d_body.json` | 人体 3D（SAM3D，体型/姿态参考） | 6 | — | `shot_service.py` |
| `scene_ipadapter.json` | 场景 + 单张参考（IPAdapter 锁风格） | 9 | `AnythingXL_v50.safetensors` | `api.py`、`shot_service.py` |
| `scene_ipadapter_cn.json` | 场景 + 参考 + ControlNet（深度/线稿锁构图） | 16 | `AnythingXL_v50.safetensors`<br>`depth_anything_v2_vitl.pth`<br>`controlnet-depth-sdxl.safetensors`<br>`controlnet-openpose-sdxl.safetensors` | `shot_service.py` |
| `scene_ipadapter_dual.json` | 场景 + 双参考（风格 + 结构） | 11 | `AnythingXL_v50.safetensors` | `shot_service.py` |
| `scene_ipadapter_dual_cn.json` | 场景 + 双参考 + ControlNet（三空景定标） | 18 | `AnythingXL_v50.safetensors`<br>`depth_anything_v2_vitl.pth`<br>`controlnet-depth-sdxl.safetensors`<br>`controlnet-openpose-sdxl.safetensors` | `shot_service.py` |
| `scene_sdxl.json` | 场景概念图（SDXL 基线） | 7 | `AnythingXL_v50.safetensors` | `asset_service.py`、`script_service.py`、`shot_service.py` |
| `upscale_image.json` | 单图超分（Real-ESRGAN 档） | 4 | `RealESRGAN_x2plus.pth` | `api.py`、`asset_service.py` |
| `upscale_seedvr2.json` | 单图超分（SeedVR2，细节优先） | 5 | `seedvr2_ema_3b_fp8_e4m3fn.safetensors`<br>`ema_vae_fp16.safetensors` | `asset_service.py` |
| `video_h3_funcontrol.json` | H3 + Fun-ControlNet（深度序列控运镜） | 20 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors`<br>`minimax_h3_fun_controlnet_union_pruned_int8_convrot.safetensors` | `shot_service.py` |
| `video_h3_i2v.json` | H3 图生视频（主力档） | 16 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors` | `shot_service.py` |
| `video_h3_pi2.json` | pi-H3 2 帧适配（piFlow 轻量控制） | 18 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors` | `shot_service.py` |
| `video_h3_pi4.json` | pi-H3 4 帧适配（多关键帧控制） | 18 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`pi_h3_1_5_4step_dwd_adapter_int8_convrot.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors` | `shot_service.py` |
| `video_h3_r2v.json` | 参考图生视频（r2v：角色/场景参考直接驱动） | 14 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors` | `shot_service.py` |
| `video_h3_retake.json` | Retake 重拍（整段按新提示重生成） | 11 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors` | `video_retake.py` |
| `video_h3_retake_turbo.json` | Retake turbo（局部段重拍，省时） | 12 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors`<br>`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors` | `video_retake.py` |
| `video_h3_turbo.json` | H3 图生视频 turbo（4 步，赶量档） | 17 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors` | `shot_service.py` |
| `video_h3_turbo8.json` | H3 turbo 8 步（质量与速度折中） | 17 | `minimax_h3_fl2va_pruned_int8_convrot.safetensors`<br>`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors`<br>`qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`<br>`minimax_h3_video_vae_fp16.safetensors`<br>`minimax_h3_audio_vae_fp32.safetensors` | `shot_service.py` |
| `video_ltx23_i2v.json` | LTX-2.3 图生视频（另一条技术路线） | 22 | `ltx-2.3-22b-distilled-1.1_transformer_only_fp8_scaled.safetensors`<br>`gemma_3_12B_it_heretic_fp8_e4m3fn.safetensors`<br>`ltx-2.3_text_projection_bf16.safetensors`<br>`LTX23_video_vae_bf16.safetensors`<br>`LTX23_audio_vae_bf16.safetensors` | `shot_service.py` |

> 由 `python scripts/gen_workflow_index.py` 生成；改完工作流重跑一次即可。
