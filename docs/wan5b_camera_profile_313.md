# Wan2.2-Fun-5B-Control-Camera 配置档与出图验收（#313② / #315）

## 一句话结论

**出图打通了，相机控制是真的**：同一 prompt、同一 seed，`Static` 两帧几乎不动，`Zoom In` 从第 1 帧到第 33 帧主体与剑一起推近、构图明显收紧（`docs/screenshots/356_wan5b_cam_ab.png`）。
但在 8 GB 卡上**一条 33 帧 480×832 要 231–271 s**，且必须另起 `--lowvram` 实例；所以**只作验证档与特殊镜头（一次性运镜/推拉），不进主链路**。

同时**推翻了上一轮的两个结论**（那份文档写的 96 通道入口 + 需要 24→96 桥，是错的）：

| 上一轮结论 | 现在的事实 | 怎么证的 |
| --- | --- | --- |
| 相机适配器入口 **96** 通道 | **24** 通道 + `PixelUnshuffle(16)` | 官方 `config.json` `in_dim_control_adapter: 24`、`downscale_factor_control_adapter: 16`；权重 `control_adapter.conv.weight = [3072, 6144, 2, 2]` → `24 × 16² = 6144`。上一轮把 `6144/64 = 96` 归因于 `PixelUnshuffle(8)`，是把 ComfyUI 硬编码的 downscale 当成了唯一解 |
| 需要一条 24→96 的"相机嵌入桥" | **不需要**，`WanCameraEmbedding` 直出 24 通道就能喂 | 官方 pipeline 里 24 通道 = 6 条 plücker × 4 帧时域打包（`repeat_interleave(首帧,4) → view(b,f//4,4,c,h,w) → permute → view(...,c*4,...)`），与 ComfyUI `WanCameraEmbedding` 的打包**逐位一致**；本次实测直接接上出图 |

## 结构对账（都对得上，没有一处靠猜）

```
in_dim 100 = 48(噪声 latent) + 48(concat 控制) + 4(mask)      # Wan22FunControlToVideo: latent_channels==48 → Wan22().process_out + repeat(1,2,...)
out_dim  48 = Wan2.2 VAE 的 latent 通道（不是 2.1 的 16）
camera  24ch = 6 plücker × 4 帧时域打包，在像素分辨率上
adapter = PixelUnshuffle(16) + Conv2d(6144→3072, k2s2) + ResidualBlock
          —— 参数名与 ComfyUI WanCamAdapter 完全一致（pixel_unshuffle / conv / residual_blocks.0.conv1|conv2），
             只把 unshuffle 从 8 换成 16、conv 入口从 dim*64 换成 dim*256
```

几何自检（探针实测，两种分辨率都过）：

| 输入 | latent | patch_embedding 输出 | control_adapter 输出 |
| --- | --- | --- | --- |
| 480×832 / 33 帧 | `48×9×30×52` | `(1,3072,9,15,26)` | `(1,3072,9,15,26)` ✓ |
| 256×256 / 9 帧 | `48×3×16×16` | `(1,3072,3,8,8)` | `(1,3072,3,8,8)` ✓ |

## 配置档做了什么（`tools/comfy_plugins/wan_fun_camera_profile/`，**不改 ComfyUI 源码**）

1. `WanCamAdapter16`：`PixelUnshuffle(16)` + `conv(in_dim*256=6144 → dim)`，复用 `wan_model.WanCamResidualBlock`；参数名对齐官方，strict 加载。
2. `FunCameraWanModel(CameraWanModel)`：`in_dim_control_adapter=24`，初始化后把 `control_adapter` 换成上面那个。
3. `WAN22_FunCam5B(comfy.model_base.WAN22)`：`unet_model=FunCameraWanModel` + `image_to_video=True`（只有这个分支把 96 通道 concat 裁到 48、mask 插到 index 48）；`extra_conds` 把 `camera_conditions` 注入成 `CONDRegular`。
4. `WAN22_FunControl_Camera_5B(sm.WAN22_T2V)`：`unet_config = {image_model wan2.1, model_type camera_2.2, in_dim 100, out_dim 48}`，`latent_format` 继承 `WAN22_T2V` 的 `Wan22`（48ch / 空域 /16）。
5. 旧式 dict 节点 `WanCameraConditioning`：positive/negative + `WAN_CAMERA_EMBEDDING` → 带相机条件的 pos/neg。

出图链路（`tools/run_wan5b_camera.py`）：
`UNETLoader → CLIPLoader(wan) → CLIPTextEncode×2 → Wan22FunControlToVideo(+VAELoader) → WanCameraEmbedding → WanCameraConditioning → KSampler → VAEDecode → SaveImage`

## 实测（RTX 4070 Laptop 8 GB，fp8_e4m3fn，480×832，33 帧，20 步，cfg 4.0，seed 42，euler+simple）

| 场景 | 耗时 | 结果 |
| --- | --- | --- |
| `Static`（基线） | **231 s** | 首尾帧构图几乎不动（只呼吸感），人物/剑/云海稳定 |
| `Zoom In` | **271 s** | 第 33 帧主体明显推近、剑出画、构图收紧 → **相机控制生效** |
| 首轮 `Pan Left`（10 步 / cfg 1.0） | 231 s | 能出图但灰雾、只见轮廓：**低步数 + 无负向 = 欠拟合，不能用来评价运镜** |

- 产物：`354_wan5b_static.png` / `354_wan5b_static.mp4`、`355_wan5b_zoomin.png` / `355_wan5b_zoomin.mp4`、四格 A/B `356_wan5b_cam_ab.png`。
- 48ch VAE：`models/vae/wan2.2_vae.safetensors`，1,409,400,960 B（`hf-mirror.com/Comfy-Org/Wan_2.2_ComfyUI_Repackaged/.../vae/wan2.2_vae.safetensors`）。

## 三个必须记住的坑

1. **`--lowvram` 是硬前提，不是优化**。默认实例（8188）上 fp8 权重只占 5.2 GB 却贴着 8 GB 上限，forward 十分钟不返回；另起 8189 `--lowvram` 后同样参数 231 s 出满 33 帧。fp16（10.7 GB）在 8 GB 卡上单次 forward 1150 s，等于不可用。
2. **fp8 会把相机适配器一起降精度，而 6144 通道卷积在 cuDNN 没有 fp8 内核**：单次 `control_adapter.forward` > 7 分钟（bf16 首调 6.78 s、256² 0.87 s）。插件在 `load_model_weights` 里挂钩子把 adapter 转回 bf16 并打日志——**这一步不做，看着就是"卡死"**。
3. **`start_image` 在这版 ComfyUI 已改名 `ref_image`**：节点 `Wan22FunControlToVideo` 的 schema 只有 `ref_image` / `control_video`；硬塞 `start_image` 不报错但走的是"首帧作为控制"的旧分支，`mask[:, :, :4] = 0` 把前四帧钉住，实测整片发黑几乎无内容。**要做 i2v，用 `ref_image`。**

附带修的真实故障：ComfyUI 重启后彻底起不来，根因是 `Comfyui-Index-TTS2/__init__.py` import 时打印 emoji，Windows GBK 编码抛 `UnicodeEncodeError`，ComfyUI 打这条 warning 时自己再写 GBK stderr 二次抛错 → 进程直接死。已在 `backend/app/adapters/comfy_supervisor.py` 的 `_start()` 给子进程加 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`（改后要重启后端才生效，会连带冷启 ComfyUI 2–5 分钟）。

## 复现

```powershell
# 1) 另起 lowvram 实例（8G 卡必须）
cd "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI"
$env:PYTHONUTF8="1"; $env:PYTHONIOENCODING="utf-8"
Start-Process -FilePath ".\ComfyUI\.venv\Scripts\python.exe" `
  -ArgumentList "-u","-s","ComfyUI\main.py","--port","8189","--lowvram","--disable-auto-launch",`
                "--extra-model-paths-config","D:\Comfy-Desktop\extra_paths.yaml" `
  -RedirectStandardOutput "_comfy_8189.out.log" -RedirectStandardError "_comfy_8189.err.log" -WindowStyle Hidden

# 2) 出片（A/B 只换 --pose 与 --prefix）
cd D:\WFMJ\drama-studio\backend
.\.venv\Scripts\python.exe -X utf8 ..\tools\run_wan5b_camera.py `
  --comfy http://127.0.0.1:8189 --pose "Zoom In" --width 480 --height 832 --length 33 `
  --steps 20 --cfg 4.0 --seed 42 --prefix wan5b_t2v_zoomin --out "355_wan5b_zoomin.png"

# 3) 性能探针（会占满显存，先停掉其它实例）
& "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe" -X utf8 `
  ..\tools\probe_wan5b_camera.py --dtype fp8 --height 480 --width 832 --length 33

# 4) 档位自检（不需 GPU）
& "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe" -X utf8 ..\tools\check_wan5b_profile.py
```

## 判定与后续

- **值得接进程序的场景**：需要"机器给机位运动"的镜头（推近/拉远/横摇/升降/环绕），尤其分镜里写死运镜、i2v 又压不住漂移的时候。一次 4–5 分钟、33 帧≈2 s，等价于"一镜一跑"，成本可接受。
- **不接的场景**：常规对白镜（走 i2v 更省）、需要长镜（81 帧以上在 8 GB 上时间线性涨）、需要精细人脸（5B + fp8 的脸偏塑料）。
- **未做**：`Static` vs 运镜的**运动矢量级**量化（现在只有目视 + 首尾帧）；`ref_image` 走 i2v 的质量验证；把 `--lowvram` 固化进 settings（现在 8189 是手起实例，supervisor 不认）。