# Wan2.2 TI2V-5B Turbo 4 步档（#397）

给 8G 显存加一档"5B 单体、原生 24fps、4 步出片"的视频通道。**不替换**现有任何档，
只多一个选项。

## 为什么是这一档

| | Wan2.1 480p 14B | **TI2V-5B Turbo 4 步** | MiniMax H3 turbo |
|---|---|---|---|
| 参数量 | 14B（fp8 15.8G） | **5B（fp16 9.3G）** | 20B 级 int8 |
| 原生帧率 | 16fps | **24fps** | 24fps（带音频 latent） |
| 采样步数 | 4（蒸馏 LoRA） | **4（Turbo LoRA，rank64）** | 4 |
| 8G 卡实测 | 单步近千秒级，40 分钟只走 3/4 步 | **49 帧 480×832 用 895s（≈15 min）** | 热态 2-4 分钟/条 |
| 尾帧约束 | 支持（双帧/转场） | **不支持**（latent 节点没有 end_image） | 支持 |

它的定位很清楚：**单帧 i2v 的中速档**，比 14B wan21 轻一半权重、帧率高一半，没有音轨
（音轨仍走 TTS 音床），也不能做首尾帧/转场。

## 权重与接线

### 权重（全部来自 hf-mirror，禁 huggingface.co 直连）

| 文件 | 大小 | 落点 |
|---|---|---|
| `wan2.2_ti2v_5B_fp16.safetensors` | 9.31 GB | `models/diffusion_models/` |
| `Wan22_TI2V_5B_Turbo_lora_rank_64_fp16.safetensors` | 317 MB | `models/loras/` |
| `wan2.2_vae.safetensors` | 1.31 GB | `models/vae/`（本机早有） |
| `umt5_xxl_fp8_e4m3fn_scaled.safetensors` | 6.27 GB | `models/text_encoders/`（本机早有） |

```powershell
curl.exe -L --retry 3 -C - -o "<ComfyUI>\models\diffusion_models\wan2.2_ti2v_5B_fp16.safetensors" `
  "https://hf-mirror.com/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/resolve/main/split_files/diffusion_models/wan2.2_ti2v_5B_fp16.safetensors"
curl.exe -L --retry 3 -C - -o "<ComfyUI>\models\loras\Wan22_TI2V_5B_Turbo_lora_rank_64_fp16.safetensors" `
  "https://hf-mirror.com/hum-ma/Wan2.2-TI2V-5B-Turbo-GGUF/resolve/main/Wan22_TI2V_5B_Turbo_lora_rank_64_fp16.safetensors"
```

### 死胡同（别重复踩）

- `lightx2v/Wan2.2-Lightning` 仓库**只有 14B** 的 4 步 LoRA，**没有 5B**；
- `Comfy-Org/Wan_2.2_ComfyUI_Repackaged` **没有 5B 的 fp8**（只有 fp16）；
- HappyWan 无公开权重（云端 credits），已明确不接。

### 模板 `backend/workflows/i2v_ti2v5b_4step.json`

```
UNETLoader(wan2.2_ti2v_5B_fp16)
  → LoraLoaderModelOnly(Turbo rank64, 1.0)
  → ModelSamplingSD3(shift 5.0)
  → KSampler(4 步 / cfg 1.0 / euler / simple)
       latent ← Wan22ImageToVideoLatent(vae=wan2.2_vae, start_image=LoadImage@0)
       pos/neg ← umt5_xxl_fp8 + CLIPTextEncode
  → VAEDecode → CreateVideo(fps 24) → SaveVideo
```

注意 5B 与 14B 的 **latent 节点签名不同**：`Wan22ImageToVideoLatent` 只有 **一个** 输出
（latent），positive/negative 直接从 CLIPTextEncode 进 KSampler；而 14B 的
`WanFirstLastFrameToVideo` 是三个输出（pos/neg/latent）。

### 适配器改动（一处收口）

`comfyui_adapter.apply_overrides` 新增：

1. `NODE_ALIASES`：`WanFirstLastFrameToVideo` → 找不到时退回 `Wan22ImageToVideoLatent`。
   于是 `shot_service` 里那套 wan 分支（`WanFirstLastFrameToVideo.width/height/length`）
   **一行都不用改**就能驱动 5B；
2. **`None` 容忍**：`end_image=None` 表示"摘掉这个输入"，节点本来就没这个字段时静默跳过，
   不再抛 `节点 Wan22ImageToVideoLatent 无输入字段 end_image`。

### 帧率口径（必须改，否则慢动作）

原来三处调用点都是硬写 `24 if family == "minimax_h3" else 16`。5B 挂在 `wan22` 家族下会被
当成 16fps —— 24fps 原生帧按 16fps 播就是 **1.5 倍慢动作**，音画全错。现在统一走
`_video_fps(model_key, family)`：LTX 25 / H3 与 TI2V-5B 24 / 其余 Wan 16。

### 不能做的事

- **双帧/转场**：模板没有 `end_image`，`REF_VIDEO_MODELS` 里**不登记**它，转场链路不会派给它；
- **原生音频**：5B 没有音频 latent，成片音轨仍走 TTS 音床；
- **不要指望"快"**：fp16 9.3G 在 8G 卡上必然换页，`offload: blockswap` 只是让换页有秩序。
  进度条文案已按档改写（"5B 单模型 24fps；fp16 9.3G 在 8G 卡上靠换页，首条最慢"），
  不再套用 wan21 的"单条 30-60 分钟"。

## 真跑记录（#397，2026-12-27）

`tools/smoke_ti2v5b.py` 一次成片，没有改任何参数就通过了：

| 项 | 实测 |
|---|---|
| 模板 | `i2v_ti2v5b_4step.json`（UNET 5B fp16 + Turbo rank64 LoRA 1.0 + ModelSamplingSD3 shift 5.0） |
| 输入 | `projects/27/shots/p27_s3_first_00003_.png`（首帧） |
| 画幅 / 帧数 | 480×832，`length=49` |
| 耗时 | **895 s（14 分 55 秒）**，全程显存占用 6.75/8.19 GB、GPU 100% |
| 产物 | `data/downloads/ti2v5b_smoke_00001_.mp4`，0.7 MB |
| ffprobe 复核 | 480×832、`r_frame_rate=24/1`、`nb_frames=49`、时长 2.04 s |
| 画面 | 雨夜巷道 + 闪电 + 人物近景，三帧（0/24/48）比对：人物结构稳定、无融化、运动幅度小（4 步 Turbo 的正常表现） |

**结论（要老实说的部分）**：这一档**能出片**，但在这台 8G 卡上**不快**——49 帧 480×832 花了
近 15 分钟，比 H3 turbo 热态的 2-4 分钟慢得多。原因是 fp16 9.3G 装不进 8G，全程在换页。
它的价值不在速度，而在于：

1. **纯本地、Wan 家族、原生 24fps**——不依赖 H3 权重，也不吃云端；
2. 5B 比 14B wan21 轻一半，**换页后仍能跑完**（wan21 同样条件下 40 分钟走不完 4 步）；
3. 给了"5B 单模型 + 4 步蒸馏"这条路一个可用的落地样本，将来换 12-16G 卡直接提速数倍。

**默认仍不建议切到它**：日常出片还是 `vid_h3_turbo`（有音轨、有尾帧、快 4-7 倍）。
它适合"要做一版不依赖 H3 的对照片"或者"手上的卡将来变大"的场景。

## 怎么选它

后台配置把 `models.default_video` 切成 `vid_wan22_ti2v5b_4s` 即全局生效；
单条镜头上「模型」下拉里选同名档即可。**默认仍是 `vid_h3_turbo`**（有音轨、有尾帧）。