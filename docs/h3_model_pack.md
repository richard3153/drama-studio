# MiniMax-H3 模型包补齐与落地（#370–#376）

> 起点：`https://hf-mirror.com/Comfy-Org/MiniMax-H3` 官方 40 个文件、合计 **535.4 GB**，
> 而 D 盘剩余 **523 GB** —— "全量下载"物理不成立。所以这一轮不是"把仓库搬下来"，
> 而是**按流水线真正缺的环节补 7 个文件（39.3 GiB）**，逐个接到 `drama-studio` 的生成链路上。
>
> 下载/校验口径：只用 `https://hf-mirror.com/<repo>/resolve/main/<path>?download=true`
> 直链 + Range 断点续传 + 逐文件字节校验，**不走 `snapshot_download`**（hf-mirror 的 API
> 配额 10000 req/5min，第一次尝试就被打成 429 整体退出，已落盘 7.7 GB 作废）。

## 一、补了哪些文件、放在哪

ComfyUI 模型根（本机）：`D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models`

| 文件 | 目录 | 大小 | 作用 | 对应开关/档位 |
| --- | --- | --- | --- | --- |
| `minimax_h3_sol_vae_int8_convrot.safetensors` | `vae` | 1.85 GB | Sol-H3-VAE（24 层非因果解码器，**内含 encoder**，可直接替换共享 VAELoader） | `models.h3_vae` |
| `minimax_h3_sol_vae_fp16.safetensors` | `vae` | 3.35 GB | 同上 fp16 版（8G 实测更慢，只留作对照） | `models.h3_vae = <文件名>` |
| `minimax_h3_latent_upscaler_3d_v1_bf16.safetensors` | `latent_upscale_models` | 0.64 GB | latent 域 3D 放大（解码前放大，时序一致） | `models.h3_upscale` |
| `minimaxh3_*.safetensors` ×10 | `embeddings` | 0.5–1.4 GB | 官方 10 个镜头语言母题 | `models.h3_embeds` |
| `pika_h3_flex_fl2va_v1_bf16.safetensors` | `loras` | 1.82 GB | Pika 的 H3 6 步蒸馏 LoRA（fl2va） | 档位 `vid_h3_pika6` |
| `pika_h3_flex_ref2va_v1_bf16.safetensors` | `loras` | 1.82 GB | 同上 ref2va 版（配 `vid_h3_ref2va` 用，**未接**） | — |
| `minimax_h3_fl2va_pruned_w6a8.safetensors` | `diffusion_models` | 14.89 GB | 6bit 权重 + 8bit 激活底模（比 int8 小 24%） | 档位 `vid_h3_w6a8` |

明确**没下**（用户口径"7 不要"）：`minimax_h3_fl2va_bf16` / `ref2va_bf16`（各 61.7 GB）、
`minimax_h3_ref2va_pruned_bf16`（37.5 GB）。`ref2va_pruned_w6a8` 下到 2.3 GB 时中断，
`.part` 保留可续（`h3_dl2.py` 的 `ORDER` 加回该行即可）。

## 二、五个落地开关 / 档位

### ① `models.h3_vae`（#370）—— 视频解码器

`auto` / `off` / 任意 `*.safetensors` 文件名。实现在 `backend/app/services/h3_extras.py`：

* 只找 `VAEDecode` 节点 → 顺着它的 `vae` 输入找到那只 `VAELoader` → 改 `vae_name`。
  音频 `VAEDecodeAudio` 与条件编码路径**不动**；pi-H3 档走 DWD Decode、没有 `VAEDecode`，自动跳过。
* 之所以能"只换一只 VAE"：本地这份 int8 权重表头里**同时含 encoder 116 个 key + latents_mean/std**，
  换上去连条件编码一起是 Sol 的编码器，不必再挂第二只 VAE（省约 2 GB 显存）。
* ComfyUI 0.45.2 原生识别（`comfy/sd.py` 按 `decoder.blocks.0.scale1` 判 noncausal，无前缀 key 重映射），
  文件名本身不改任何行为。

**实测（544×960 / 73 帧 / 同一空 latent / 只解码不采样 / RTX 4070 Laptop 8G）**

| 解码器 | 耗时 |
| --- | --- |
| 模板自带 `minimax_h3_video_vae_fp16` | **140.8 s** |
| `minimax_h3_sol_vae_int8_convrot` | **140.9 s**（与原来持平，官方说的提速在 8G 上没出现） |
| `minimax_h3_sol_vae_fp16` | 355.8 s（慢 2.5×） |

结论：**默认改成 `off`**。8G 卡解码瓶颈在权重换页与 PNG 落盘，不在解码层数；而两版解码器
输出帧的帧间 PSNR 只有 28.9 dB（画面确实不同），"速度没赚到、画面变了"没有理由默认开。
开关保留，16G 以上可以切 `auto` 再测。

> 计时口径说明：数字含 `SaveImage` 的 PNG 编码（两档相同），因此**差值**可信、**绝对值**偏大。
> 更早那次 124 帧的跑分（165 s vs 264 s）节点集不同，不可与上表直接比较，已废弃。

### ② `models.h3_upscale`（#371）—— latent 域 3D 放大

`0` = 关（默认）；`1.01–2.0` = 倍数。开启时在 `VAEDecode` 之前插入
`LatentUpscaleModelLoader` + `MiniMaxH3LatentUpscaleWithModel`，目标尺寸 = 画幅 × 倍数、向上对齐 32
（544×960 × 1.5 → 832×1440）。与"出片后 Real-ESRGAN 逐帧超分"的区别是时序一致（一个 clip 一起算，
不逐帧猜细节），代价是显存：8G 上 1.5 已接近上限，2.0 大概率 OOM。

### ③ `models.h3_embeds`（#372）—— 官方 10 个镜头语言 embedding

`auto`（默认）/ `off`。原理：`MiniMaxH3Tokenizer` 继承 `SD1Tokenizer`，`clip.tokenize()` 会解析
`embedding:<文件名>`（`comfy/sd1_clip.py` 的 embedding_identifier），所以提示词里写
`embedding:minimaxh3_storm_magic` 就等于挂上"雷劫/风暴"那套母题（运镜 + 特效 + 光照）。

`h3_embeds.py` 里是 10 个母题的中英关键词表，按优先级命中、**最多 2 个**（再多会互相抢注意力）：

| embedding | 命中词（节选） |
| --- | --- |
| `art_is_explosion` | explosion / blast / 爆炸 / 炸裂 / 冲击波 |
| `storm_magic` | lightning / storm / 雷劫 / 天雷 / 风暴 |
| `dark_magic` | curse / demonic / 魔气 / 诅咒 / 咒印 / 阴煞 |
| `fire_breath` | flame / inferno / 火焰 / 烈焰 / 焚 |
| `spiral_ascent` | spiral / soaring / 螺旋 / 腾空 / 冲天 |
| `bullet_time` | slow motion / 子弹时间 / 时间定格 / 凝滞 |
| `blooming_flowers` | petal / blossom / 花瓣 / 花雨 / 落花 |
| `four_seasons` | four seasons / 四季 / 春夏秋冬 |
| `truman_show` | sky dome / 仰望 / 天幕 / 苍穹 |
| `kiss_camera` | kiss / embrace / 亲吻 / 拥抱 |

只在 H3 系挂（Wan/LTX 的编码器不认这个语法，写进去就是脏 token），且必须挂在提示词清洗**之后**
（`clean_video_prompt` 会把 `embedding:xxx` 当普通词丢掉）。命中/未命中都进日志：
`[#372] 镜 7 挂镜头语言 embedding：minimaxh3_storm_magic`。

> 验证口径：embedding 名字写错时 ComfyUI **只 warning 并忽略**，画面不会报错。所以核对方式是
> ①`models/embeddings` 里确实有同名 `.safetensors`（10 个全在）；②ComfyUI 控制台搜 `embedding`
> 看有没有 `failed to load embedding` 之类告警。

### ④ 新档位（`backend/data/models.yaml`）

| 档位 | 工作流 | 底模 | 说明 |
| --- | --- | --- | --- |
| `vid_h3_pika6` | `video_h3_pika6.json` | int8 + Pika fl2va LoRA | 6 步蒸馏：`lcm` 采样器 + `ManualSigmas` 七断点 `1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0` |
| `vid_h3_w6a8` | `video_h3_w6a8.json` | `minimax_h3_fl2va_pruned_w6a8` | 与 turbo 同结构，只换权重；ComfyUI 的 `quant_ops` 里注册为 `w6a8_int8` |
| `vid_h3_r2v` | 先按 `video_h3_i2v.json` 装，参考图齐了换 `video_h3_r2v.json` | int8 fl2va | 参考生视频（旧 #354 实验路径转正式档） |
| `vid_h3_ref2va` | 同上，换 `video_h3_ref2va.json` | `minimax_h3_ref2va_pruned_int8_convrot` | **参考图专用底模**（本地早就有 19.53 GB 那份，一直没接） |

`vid_h3_r2v` / `vid_h3_ref2va` 的模板登记成 `video_h3_i2v.json` 是刻意的：r2v 模板里
**没有** `MiniMaxH3ImageToVideo` 节点，参考图凑不出来（本镜没首帧、角色/场景图缺）时必须
退回纯 i2v，否则 `apply_overrides` 会因为找不到节点直接 400。参考图装配走
`video_refs.collect`：首帧 → 出场角色三视图 → 场景主图，上限 8 张。

## 三、顺手修掉的两处"面板存了等于没存"

| 问题 | 现象 | 修法 |
| --- | --- | --- |
| `models.h3_upscale` 是小数 | `settings.save()` 的类型分派只认 `bool` / `int` / `str`，`1.5` 被 int 分支截成 `1` 或直接被"models 只收字符串"丢弃 | `save()` 增加 float 分支（夹到 0 或 1.01–2.0）；`DEFAULTS` 里改成 `0.0` |
| `ltx_long_side` / `ltx_short_shot_max` / `ltx_short_shot_enabled` | 三个键在 `data/settings.yaml` 里有、UI 里也有，但不在 `_ALLOWED` 白名单 → 保存被静默丢弃；补进白名单后又因 `DEFAULTS` 缺键 `KeyError` | 三个键同时补进 `_ALLOWED["models"]` 与 `DEFAULTS["models"]` |

`PUT /api/settings` 的校验也补齐：`h3_vae` 只收 `auto` / `off` / `*.safetensors`，
`h3_embeds` 只收 `auto` / `off`，`h3_upscale` 只收 `0` 或 `1.01–2.0`，越界直接 400 而不是静默夹值。

## 四、还没验证 / 已知边界

1. **`vid_h3_pika6` 只落了工作流与档位，没出片对比**。官方模板口径已逐项对齐（int8 底模 +
   pika LoRA 1.0 + `lcm` + 七断点 sigma + int8 视频 VAE + fp32 音频 VAE，无 SigmaShift 节点），
   但"6 步 vs turbo 4 步"在同首帧同 seed 下谁更好、是否真快，仍要一镜 A/B 才能定默认档。
2. **`h3_upscale` 没做过整镜实测**：插入链在模板改写层面自检通过（544×960→832×1440），
   8G 上是否 OOM、要不要改走 `MiniMaxH3VAELoaderTiled` 还没跑。
3. **`h3_embeds` 没在真实 H3 出片里验证过画面变化**，只验证了名字存在 + 命中逻辑。
4. **`vid_h3_w6a8` 未实测**：文件已落盘、`UNETLoader` 选项里能看到，但显存占用/速度/画质未跑。
5. **`vid_h3_ref2va` 未实测**：底模在本地很久了，这轮才接线，参考生视频的画质提升待验证。
6. `pika_h3_flex_ref2va_v1_bf16.safetensors` 已下载但**未接**（ref2va 档 + Pika 6 步的组合）。