# Wan2.2-Fun-5B-Control-Camera 配置档（#313 第②项）

## 一句话结论

ComfyUI 现在**认得出、装得上**这颗 `in_dim 100` 的 5B 相机权重了（`load_diffusion_model`
2.5 s 通过、831 个张量形状全对）；要真正出一张图，还差两件本机没有的东西：
**48 通道的 Wan2.2 VAE** 和 **96 通道的相机嵌入节点**。

## 为什么"检测不到"不是权重坏了

| 事实 | 数值 |
| --- | --- |
| `patch_embedding.weight` | `[3072, 100, 1, 2, 2]` → `in_dim 100` |
| `out_dim` | 48（Wan2.2 VAE 的 latent 通道数，不是 Wan2.1 的 16） |
| 结构 | `dim 3072 / ffn 14336 / 24 heads / 30 层`（5B 规模） |
| 控制方式 | `control_adapter.*` 存在、`img_emb.*` 不存在、`add_ref_conv: false` |

`comfy/model_detection.py:775` 见到 `control_adapter.conv.weight` 就直接判
`model_type = "camera_2.2"`；`comfy/supported_models.py` 里 `WAN22_Camera` 的档位写死
`in_dim: 36`。`matches()` 要求类里声明的每个键都相等，所以 `in_dim 100` 谁都匹配不上
→ `Could not detect model type`。

## 配置档做了什么（`custom_nodes/wan_fun_camera_profile/`）

1. **注册新档位** `WAN22_FunControl_Camera_5B`，`unet_config = {image_model: wan2.1,
   model_type: camera_2.2, in_dim: 100}`。运行时 `comfy.supported_models.models.append(...)`，
   **不改 ComfyUI 源码**，升级不会丢。A14B 相机档（`in_dim 36`）不会误命中。
2. **模型包装 `WAN22_FunCam5B`**：`BaseModel.__init__` 直接指定 `FunCameraWanModel`，
   并设 `image_to_video=True`——这一步是关键，`concat_cond` 只有在这个分支才会把
   96 通道的 concat latent 裁到 48、把 4 通道 mask 插到 `concat_mask_index=48` 上，
   拼出 `48(噪声) + 48(控制) + 4(mask) = 100`；`False` 分支原样返回 96 通道，对不上。
3. **相机适配器入口 96 通道**：官方 `config.json` 写 `in_dim_control_adapter: 24`，但权重里
   `control_adapter.conv.weight` 是 `[3072, 6144, 2, 2]`，而 ComfyUI 的 `WanCamAdapter`
   按 `in_dim × 64` 算入口（`PixelUnshuffle(8)` + `conv(k2,s2)`）→ `6144 / 64 = 96`。
   所以只需把入口传成 96，适配器结构一行不用改（曾试过按 `downscale 16` 改
   `PixelUnshuffle(16)` + `k2s1p1`，输出变成 `H/16+1`，与 latent 差一格，反证了 96 才是对的）。

## 实测（ComfyUI 内嵌 venv，torch 2.12.1+cu130）

```
[wan_fun_cam] 已注册 WAN22_FunControl_Camera_5B（in_dim 100 / 相机入口 96ch），共 111 档
LOAD OK FunCameraWanModel in_dim 100 ca_in (3072, 6144, 2, 2) secs 2.5
x 通道 = (1, 52, 2, 32, 32)          # 48 concat + 4 mask，加上噪声 48 = 100 ✓
相机适配器输出 = (1, 3072, 2, 4, 4)   # 输入 96ch@64×64 → latent 网格 4×4 ✓
```

`load_diffusion_model` 用 `strict` 语义加载了全部 831 个张量，**没有任何 shape 不匹配**
——这说明适配器入口 96 的判断是对的。

## 还差什么（要出图必须补的两个前提）

1. **Wan2.2 的 48 通道 VAE**：本机 `models/vae` 里只有 `wan_2.1_vae`（16 通道），
   `Wan22FunControlToVideo` 会按 `vae.latent_channels` 走 48 分支（`Wan22().process_out`
   + `repeat(1,2,...)`），没有 48 通道 VAE 连 latent 都构不出来。官方仓库
   `alibaba-pai/Wan2.2-Fun-5B-Control-Camera` 自带 `Wan2.2_VAE.pth`（走 hf-mirror 下，
   约 1.3 GB）。
2. **96 通道的相机嵌入**：`comfy_extras/nodes_camera_trajectory.py` 的 `WanCameraEmbedding`
   产出的是 `[B, 24, T/4, H, W]`（6 条 plücker × 4 帧时域打包），是本机 A14B 相机档的口径。
   这颗 5B 权重入口要 96 通道（`24 × 4`）。要把 `WanCameraEmbedding` 的输出接上，得再补
   一个把 24 → 96 的桥（通道重复/重排的语义要对着官方实现核，不能拍脑袋），**这轮不猜**。
3. **显存**：BF16 10.5 GB > 8 GB，必须靠 ComfyUI 的自动 offload（`--lowvram`）或 fp8。
   加载阶段（CPU 常驻）已验证可用；采样速度未测。

## 复现

```powershell
# 档位注册自检
& "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe" -X utf8 tools\check_wan5b_profile.py
```

插件本体在 `tools/comfy_plugins/wan_fun_camera_profile/__init__.py`，部署方式是把整个目录
拷/软链到 `ComfyUI\custom_nodes\` 下（本机已放好）。

## 后续（下一轮可直接接）

- 下 `Wan2.2_VAE.pth` → 跑 `Wan22FunControlToVideo` + `WanCameraEmbedding`（先不带相机嵌入，
  验证 100 通道能出图）→ 再补 96 通道桥做 A/B。
- 若官方语义核起来费劲，备选是 WanVideoWrapper 的 `WanVideoModelLoader`（它按 config.json
  直接读 `in_dim_control_adapter` / `downscale_factor_control_adapter`，不需要 ComfyUI 认档）。