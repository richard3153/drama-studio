# pi-H3（MiniMax H3 2/4 步 DWD 加速）接入说明（#360）

> 结论先说：**pi-H3 已在本机跑通并接成可选的 `vid_h3_pi2` / `vid_h3_pi4` 两档**，
> 2 步版在同镜同 seed 下比 turbo 快 **1.7 倍**（53.8s vs 90.8s），4 步版只快 1.2 倍；
> 代价是**服装颜色、道具形制、天光**的漂移比 turbo 明显，因此**只建议当快稿/预演档，
> 默认档仍是 `vid_h3_turbo`**。

## 1. 它是什么

- 论文/项目方：Stanford（Hansheng Chen 等，部分作者在 Luma AI）的 **pi-H3**，
  把 MiniMax H3 蒸馏成 **2 步 / 4 步**生成器，并带 **DWD（Decoding Without a Decoder）**：
  最后一步直接预测像素、**跳过视频 VAE 解码**。官方口径单张 B200 上 5s HD 3.8s / 15s 18.6s。
- 权重：HuggingFace `Lakonik/pi-H3` 的 `pi_h3_1_5_{2,4}step_dwd_adapter[_int8_convrot].safetensors`
  （本机走 `hf-mirror.com` 镜像下载，各 2,192,176,240 字节，落 `models/loras/`）。
- ComfyUI 侧：`Lakonik/ComfyUI-piFlow`，关键节点
  `Load LakonLab Adapter`（装 LoRA + DWD 头）、`pi-Flow Scheduler`、`DWD Decode`。
- 参数（1.5 版，2/4 步相同）：`max_raw_t=1.0`、`final_step_size_scale=0.5`、`min_raw_t=0`，
  步数由适配器本身决定（2step / 4step 两个文件）。

## 2. 本机落地方式

| 项 | 位置/值 |
| --- | --- |
| 节点包 | `D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\custom_nodes\ComfyUI-piFlow`（codeload zip 解压） |
| 适配器 | `models\loras\pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors` / `..._4step_...` |
| 底模 | 沿用 `minimax_h3_fl2va_pruned_int8_convrot.safetensors` |
| 工作流模板 | `backend\workflows\video_h3_pi2.json` / `video_h3_pi4.json`（API 格式，节点号 100–117 与 turbo 模板同构） |
| 档位 | `models.yaml` 的 `vid_h3_pi2` / `vid_h3_pi4`（`auto: false`，必须显式点名） |
| 调用 | `POST /api/shots/{sid}/video  {"model_key":"vid_h3_pi2","duration":3,"seed":12345}` |

`shot_service.py` 的视频配方 sidecar 已能读 pi 调度器：落盘的 `*_.json` 里会写
`steps: 2 / scheduler: "pi-flow" / adapter: "pi_h3_1_5_2step_dwd_adapter_int8_convrot.safetensors"`，
不再像原来那样从 `BasicScheduler` 读死 25 步。

## 3. 踩坑：fxai_toolkit 的 monkeypatch 把 DWD 打死

第一次实跑（task 2389）在 `SamplerCustomAdvanced` 报
`AttributeError: 'Tensor' object has no attribute 'signature'`。

根因：`custom_nodes\fxai_toolkit` 启动时无条件 `apply_patch()`，用自己的一份实现整体替换了
`MiniMaxH3Model._run_blocks`，而它的第 4 个参数是 **rope_freqs 表**；ComfyUI 0.45.2 原生签名
第 4 参是 **layout 布局对象**（rope 由内部自己算）。piFlow 的 DWD 包装器按原生契约把第 4 参
当 layout 用，去读 `layout.signature` 就拿到 Tensor 崩了。turbo 一直没事，是因为它不经过
piFlow 包装器。

修法（就地改 fxai，不禁用整包——仓库里没有任何工作流引用 FxAi 节点，但保留节点更稳）：
`fxai_minimax_core_patch.py` 的 `_run_blocks` 改为收 `layout`、进函数先
`rope_freqs = h3.rope_rotation_table(self.rope_freqs(layout.position_ids, h.device), h.dtype)`；
`_patched_forward` 的 `block_loop_wrap` 与 else 分支都改成把 `layout` 传下去
（给内层 block 的 `rope_freqs` 仍保留在 dict 里）。

## 4. 实测（P23 · episode 11 · shot 142 · 3s · seed 12345 · 960×544 · 73 帧）

| 档位 | 采样 | ComfyUI 总耗时 | 相对 turbo |
| --- | --- | --- | --- |
| `vid_h3_turbo`（4 步 + VAE 解码） | 4/4 @ ~15s/it | **90.8s** | 1.00× |
| `vid_h3_pi2`（2 步 + DWD） | 2/2 @ ~15s/it | **53.8s** | **1.69×** |
| `vid_h3_pi4`（4 步 + DWD） | 4/4 @ ~15s/it | **76.0s** | 1.19× |

- 注意：本仓库 turbo 档本来就是 **4 步**（不是 25 步），所以官方口径的「25→2」倍率在这里
  不成立；省下来的主要是一次全片 VAE 解码（约 15s）+ 一半步数。
- 4 步并不比 turbo 快多少（同样 4 步，DWD 头有额外开销），只有 2 步才明显划算。

**画质（同镜同 seed，见 `docs/pi_h3_compare.png`）**：三档都会把首帧的雨夜往「大月亮 +
更亮的天光」推（提示词里本来就有 moonlight，这是 H3 的通病，不是 pi 特有）。差别在于：

- turbo：袍色、断剑形制、暗调最贴首帧，额外加了月亮但**没有多余发光体**；
- pi2：雨丝消失、袍子变浅、断剑被拉成细长尖刺，画面整体偏「油画/3D」；
- pi4：男装直接变成米色褙子、手间凭空长出一颗强发光球，偏离最大。

→ pi 档适合**选镜头、试动作节奏、粗剪预演**（快 40%），成片仍走 turbo；
若某镜只有 pi 出得好，可用 pi 出片再人工挑。

## 5. 限制与后续

- 适配器只支持 **FL2VA** 主干：可用首帧/尾帧，**不能吃参考图**，所以没做 r2v/retake 档
  （`REF_VIDEO_MODELS` 也未含 pi 档）。
- 1.5 对提示词格式更敏感：短句/散装词会明显差于 1.0；本程序现有长句提示词是合适的。
- 需要 ComfyUI ≥ 0.45.0（本机 0.45.2 达标）；官方模板里的 `BlockSparseAttention` 要 0.48+，
  本机没有 → 走稠密注意力（与 turbo 模板一致）。
- 想进一步提速可等 0.48 的内建稀疏注意力，或改用 1.5 的 `..._2step_adapter`（走 VAE 解码）
  做画质对照；目前没有做的必要。