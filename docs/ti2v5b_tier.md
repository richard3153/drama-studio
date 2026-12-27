# Wan2.2 TI2V-5B Turbo 4 步档（#397）

给 8G 显存加一档"5B 单体、原生 24fps、4 步出片"的视频通道。**不替换**现有任何档，
只多一个选项。

## 为什么是这一档

| | Wan2.1 480p 14B | **TI2V-5B Turbo 4 步** | MiniMax H3 turbo |
|---|---|---|---|
| 参数量 | 14B（fp8 15.8G） | **5B（fp16 9.3G）** | 20B 级 int8 |
| 原生帧率 | 16fps | **24fps** | 24fps（带音频 latent） |
| 采样步数 | 4（蒸馏 LoRA） | **4（Turbo LoRA，rank64）** | 4 |
| 8G 卡实测 | 单步近千秒级，40 分钟只走 3/4 步 | 待测（本条目付印时权重刚下完） | 热态 2-4 分钟/条 |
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

## 怎么选它

后台配置把 `models.default_video` 切成 `vid_wan22_ti2v5b_4s` 即全局生效；
单条镜头上「模型」下拉里选同名档即可。**默认仍是 `vid_h3_turbo`**（有音轨、有尾帧）。