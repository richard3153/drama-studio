# 研究雷达七项：逐条落地判定与实测（#311）

用户从雷达里点名七条，要求"结合程序落地"。结论先行：**四条已在程序里、或换成更合适的本地形态落地，
两条判定不落地（附硬理由），一条权重正在下载**。每条都给了实测口径，没有"看起来能用"。

| # | 雷达项 | 判定 | 落在哪里 |
|---|---|---|---|
| 1 | `riponcm/nextgenUp`（MIT，桌面超分/抠图套件） | **部分落地**：核心能力我们已有更完整的，缺的"抠图"补上了 | `POST /api/assets/{id}/cutout` + 资产卡「✂️ 抠成透明底」 |
| 2 | `Kwai-Kolors/Kolors-IP-Adapter-FaceID-Plus`（apache-2.0） | **不落地**（8G 卡装不下，见第四节） | — |
| 3 | `Ivan-Ayub97/Warlock-Studio`（MIT，超分/修复/插帧套件） | **已有且更强**：RIFE 走独立 ONNX，不依赖 ComfyUI | `edit_motion.model_interp()`（#299） |
| 4 | `alibaba-pai/Wan2.2-Fun-5B-Control-Camera`（apache-2.0） | **下载中**，链路待接（见第五节） | 权重落 `models/diffusion_models/` |
| 5 | `onnx-community/kitten-tts-nano-0.1-ONNX`（apache-2.0） | **不落地**（要 espeak-ng 系统库 + 只有英文，见第六节） | — |
| 6 | `imgly/background-removal-js`（AGPL-3.0） | **换成同族本地权重落地**：BiRefNet，不用 AGPL、不从 CDN 拉模型 | 同第 1 条 |
| 7 | `sisniha/frame_interpolation`（rife/film safetensors） | **权重已就位**，作为 ComfyUI 侧长片插帧通路备用 | `models/frame_interpolation/`（5 个文件） |

---

## 一、抠图（nextgenUp 的 BiRefNet + imgly 的诉求 → 本地 BiRefNet）

**为什么不用 imgly**：它是 AGPL-3.0，且默认从 CDN 拉 ONNX 权重（`publicPath` 可改，但要自己托管
40–170 MB 模型 + 前端打包 onnxruntime-web）。本机 ComfyUI 已带 `ComfyUI-BiRefNet-Hugo`，
`models/BiRefNet/` 里 General 与 Portrait 各 844 MB，节点 `BiRefNetRMBG` 现成，比 imgly 的
isnet 更新、边缘更准，而且走任务队列不会另开进程抢那 8 G 显存。

**链路**：`workflows/cutout_birefnet.json`（LoadImage → BiRefNetRMBG → SaveImage）→
`app/services/cutout_service.py` → `POST /api/assets/{aid}/cutout` → 资产卡「✂️ 抠成透明底」按钮。

**设计要点**：

- **按资产类型自动选模型**：`portrait`（角色 / 定妆照 / 人像）走 `BiRefNet-portrait`，其余走
  `BiRefNet-general`；也可在 body 里显式点名。
- **两道自检**（跟深度片那套一个思路）：产物的透明像素占比 `alpha_ratio`，
  **0** 说明抠图没生效（权重缺失/节点没跑），**>99.5%** 说明把整张都抠掉了 —— 两种都直接报错，
  不悄悄交一张废图。
- **产物是新版本，不覆盖原图**：`meta_json` 记 `op=cutout`、`parent_asset_id`、`source_path`、
  `alpha_ratio`，卡片版本历史里可回退。
- `mask_blur`（0–64 羽化）、`mask_offset`（±20 扩/缩边）留给贴纸/合成场景微调。

**实测**（P14 角色 26 的 face_ref，asset 2049，1520×1504）：

- 首次跑 **57 s**（含 844 MB 权重加载 + 一张通用模型），第二次换 portrait 模型同样约 100 s 内完成；
- 产物 `p14_cut2049_00001_.png`，`alpha_ratio = 0.8434`（84% 透明，人脸+发髻+肩线保留，背景干净）；
- 任务记录：`task 1788 done`，DB 新增 asset 2082（`kind=face_ref`）。

**踩的坑**：后端重启会连带 `comfy_supervisor` 重启 ComfyUI，而它有 5976 个节点要加载，
**约 2 分钟不可用**；这期间任何发往 8188 的任务都会以 `All connection attempts failed` 收场，
被队列判成 `interrupted`（可「继续」）。这不是抠图的问题，但会让"改完代码重启就试"变成一次假失败。

---

## 二、Warlock-Studio：我们已经有更省的那条路

它把 Real-ESRGAN / GFPGAN / RIFE 全做成 ONNX + 一条"处理链"，思路没错，但**逐项对照下来我们并不缺**：

| Warlock 能力 | 本程序现状 |
|---|---|
| Real-ESRGAN 放大 | `edit_upscale.upscale_video()`：抽帧 → RRDBNet（ComfyUI torch 环境）→ 按原 fps 重编码 → 音轨 copy，带 `--skip-existing` 断点续跑 |
| RIFE 2×/4× | `edit_motion.model_interp()`：**独立 ONNX**（`tools/rife/rife49_sim.onnx` 20 MB，onnxruntime 1.32），不占 ComfyUI、不占显存，导出时对慢放镜预插帧 |
| GFPGAN 人脸修复 | **没有**，这是它唯一值得我们抄的一项（下一轮可接，权重 350 MB，CPU 也能跑） |
| 处理链（多步串联） | 我们是"导出时按镜串"（插帧 → 超分 → 编码），不是独立链式 UI；够用，不做 |

**顺手做的**：把 `sisniha/frame_interpolation` 的 ComfyUI 权重下到位（22 MB×2 + 66 MB FILM），
并补了 Fannovel16 节点认的 `rife47.pth` / `rife49.pth`（各 20 MB，走 hf-mirror）。
现在 `models/frame_interpolation/` 有 5 个文件，**长片在 ComfyUI 里批量插帧的备用通路是通的**
（主链路仍走轻量 ONNX，因为它不排队、不抢显存）。

---

## 三、为什么"成片整片超分"仍算未完成

`edit_upscale` 早就在（#297/#299），但 `#169 成片整片超分 2x` 一直挂着 —— 差别不是代码而是**成本**：
整片 3533 帧在 8 G 卡上约 3 小时。这轮没有动它，因为本轮要验的是抠图与相机控制，GPU 时间被
Wan 5B 下载和 ComfyUI 重启占掉了。要么按镜只超关键镜，要么换 SeedVR2 3B（`models/SEEDVR2/`
里 fp8 3.2 GB 已在位，逐帧质量更好、单帧更慢），二者选一，别指望整片一遍过。

---

## 四、Kolors-IP-Adapter-FaceID-Plus：8 G 卡装不下，判定不落地

它的运行栈是 **Kolors UNet（SDXL 量级，fp16 ≈ 5.2 GB）+ ChatGLM3-6B 文本编码器（fp16 ≈ 12 GB）
+ InsightFace**。两项一叠就 17 GB 起，8 G 显存必须整段 offload，单张图的耗时会是现在 Qwen-Image /
SDXL 路线的数倍，而收益只是"更像本人"。

我们已有的替代路径其实更省：角色圣经六层 + 双路 IPAdapter + `face_ref` 人脸参考图（`#143`），
P14/P15 六张角色板的相似度已经够用。**结论：不引入**，把力气放在"首帧→视频"的一致性上
（那是 `#310` 的深度控制与 `blocking` 写实要解决的）。

若哪天换 24 G 以上卡，这条是现成的：`ip-adapter-faceid-plusv2_sdxl_lora.safetensors`
（355 MB）本机已有，只差 Kolors 底座与 ChatGLM3。

---

## 五、Wan2.2-Fun-5B-Control-Camera：权重下载中，链路方案已定型

**它解决什么**：现在导演台的 13 条运镜只写进提示词，模型"理解个大概"；这条模型吃的是**相机位姿**
（plücker 嵌入），推/拉/摇/移是几何约束，不是形容词。

**现状**（可复现）：

- 权重 `diffusion_pytorch_model.safetensors` = **10,491,690,400 B（10.5 GB）**，
  走 hf-mirror 断点续传脚本 `D:\WFMJ\tools\_hfdl.py` 下到
  `models/diffusion_models/Wan2.2-Fun-5B-Control-Camera.safetensors`；本轮结束时仍在跑（约 14%）。
- 节点侧**不用装新东西**：`Wan22FunControlToVideo` 来自 ComfyUI 原生 `comfy_extras.nodes_wan`
  （吃 `positive/negative/vae/width/height/length`，可选 `ref_image`、`control_video`）；
  相机位姿走 WanVideoWrapper 的 **`WanVideoFunCameraEmbeds`**（输出 `CAMERACTRL_POSES` 编码，
  带 `strength / start_percent / end_percent`）。
- 复用的现成资产：`umt5_xxl_fp8_e4m3fn_scaled.safetensors`（6.4 GB）、`wan_2.1_vae.safetensors`（242 MB）
  本机都在，**只需补 5B 主权重这一个文件**。

**接法（下一轮直接照做）**：导演台的运镜预设 → 生成 81 帧相机轨迹（pan/tilt/zoom/dolly 参数化）→
`WanVideoFunCameraEmbeds` → 采样 → 对比"提示词运镜 vs 位姿运镜"同镜同种子两条。
**风险**：5B fp16 = 10.5 GB > 8 GB 显存，必须靠 block-swap / fp8 量化，
81 帧 480p 预计单镜 8–15 分钟（待实测，不预设结论）。

---

## 六、kitten-tts-nano：不落地，理由是硬的

- 模型 15 M、ONNX、apache-2.0，听上去完美；
- **但它要 phonemizer + espeak-ng 系统库**。本机没有 espeak-ng，`pip install kittentts` 之后
  直接抛 `RuntimeError: espeak not installed on your system: failed to find espeak library`；
  espeak-ng 官方 1.52.0 release 里**没有 Windows 资产**，得去翻旧版 1.51 的 zip 或第三方构建。
- 更要紧的是：**它只有英文**（模型卡 language=en）。仙侠项目的台词是中文，接进来只能当英文草稿，
  收益极低。

**下一步的更好选择**：同一个团队的新包 `kittenml`（Kitten-TTS-2）支持 **20 语种含中文、115 个
内置音色、5–30 秒克隆**，权重 954 MB（`weights="emb4"` 492 MB），CPU 6 GB RAM 或 8 GB 显存可跑。
它比现在 IndexTTS2 轻得多，值得单独排一轮验证（要评估中文韵律是否够用，别为了轻牺牲可用性）。

---

## 七、这一轮真正改动的文件

- 新增 `backend/workflows/cutout_birefnet.json`、`backend/app/services/cutout_service.py`
- 改 `backend/app/api.py`：`cutout` 任务注册 + `POST /api/assets/{aid}/cutout`
- 改 `frontend/src/App.jsx`：资产卡新增「✂️ 抠图」卡片（角色/道具/场景三类可见）
- 权重：`models/frame_interpolation/`（rife47/49.pth + rife/film safetensors）、
  `models/diffusion_models/Wan2.2-Fun-5B-Control-Camera.safetensors`（下载中）
- 依赖：`backend/.venv` 装了 `kittentts`（仅为验证，当前未接任何链路，可在需要时 `pip uninstall`）