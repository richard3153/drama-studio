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
| `pika_h3_flex_fl2va_v1_bf16.safetensors` | `loras` | 1.82 GB | Pika 的 H3 6 步蒸馏 LoRA（fl2va） | 档位 `vid_h3_pika6`（**实测判废**，见 §六） |
| `pika_h3_flex_ref2va_v1_bf16.safetensors` | `loras` | 1.82 GB | 同上 ref2va 版（官方配 `ref2va_pruned_int8_convrot`） | 档位 `vid_h3_pika6_r2va`（**实测判废**，见 §六） |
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
不逐帧猜细节）。

**8G 实测：不实用，默认仍是 `0`。** `h3_upscale=1.5` + turbo 4 步同镜（shot 192 / seed 1234567）：
**跑到 50 分钟才刚过「采样 3/4」**，而未放大的同一镜整条只要 **437 s**。显存没炸（`nvidia-smi` 7.3/8.2 GB
贴着墙走、GPU 100%），但权重每次换页都要在更大的激活张量上来回搬，单步被拉到 40 分钟量级 → 任务已
`cancel`（task 2524）并复位成 `0`。结论：8G 上放大等于"一个镜头换一条片子"，只适合 16G 以上或纯静帧出图。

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

> 验证口径：embedding 名字写错时 ComfyUI 只会 `logging.warning` 然后**当作没挂**继续跑，画面不报错。
> 本轮把这一环查实了：
> * 用 ComfyUI 自带 python 调 `comfy.sd1_clip.load_embed(name, dirs, 5120, embed_key="qwen3vl_32b")`，
>   10 个文件**全部返回 `[N, 5120] bf16`**（N = 50/123/94/59/118/142/97/131/137/90），维度正是 32B 编码器的 5120；
> * 解析链确认：`MiniMaxH3Tokenizer` → `SD1Tokenizer` → `Qwen3VLSDTokenizer` → `SDTokenizer`
>   （`embedding_identifier = "embedding:"`），所以 `embedding:minimaxh3_*` 会被真正替换成向量；
> * 反向对照跑了两次最小工作流（`CLIPLoader(minimax)` → `CLIPTextEncode` → `PreviewAny`）：存在的名字与
>   故意写错的名字**都返回 success** —— 证明"不报错"不能当验证依据，只能靠维度/加载检查。
> * 本轮真实出片（shot 192，3777 字符提示词）里没有任何母题词，侧车 `video_prompt` 里 `embedding:` 出现
>   0 次，属于"正确不挂"。**画面层面的效果仍未经人眼确认**（需要挑一个真含雷/魔气/花瓣的镜头重出对比）。

### ④ 新档位（`backend/data/models.yaml`）

| 档位 | 工作流 | 底模 | 说明 |
| --- | --- | --- | --- |
| `vid_h3_pika6` | `video_h3_pika6.json` | int8 + Pika fl2va LoRA | 6 步蒸馏：`lcm` 采样器 + `ManualSigmas` 七断点 `1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0`；**实测出糊块，已标 `broken`（§六）** |
| `vid_h3_pika6_r2va` | `video_h3_pika6_ref2va.json` | `ref2va_pruned_int8_convrot` + Pika ref2va LoRA | 同配方接到参考生视频（参考图装配与 `vid_h3_ref2va` 共用）；**实测出糊块，已标 `broken`（§六）** |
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

## 四、A/B 实测数据（#377，同镜同 seed：shot 192 / seed 1234567 / 5 s / 124 帧 / 544×960）

| 档位 | 耗时 | 说明 |
| --- | --- | --- |
| `vid_h3_turbo`（冷启） | 655.3 s | ComfyUI 14:07 才把 20 GB int8 底模 staged 完，这 4 分钟不该算进模型速度 |
| `vid_h3_pika6` | **413.6 s** | 复用缓存，LoRA 已挂；**耗时没错，但这档出的是糊块（§六），数字只作反面参考** |
| `vid_h3_turbo`（热态） | **437 s** | 公平基线 |
| `vid_h3_w6a8` | 552.7 s | 含 14.89 GB 权重冷加载；staged **15240 MB**（int8 是 19995 MB），省 24% 显存/磁盘 |

结论：
* **②Pika 6 步 vs turbo 4 步：热态几乎持平（413.6 s vs 437 s，快 5%）**，之前那个 1.58× 是拿 turbo 冷启
  算的，不成立。既然不省时间，**不转默认档**；后续抽帧还发现它出的是糊块（§六），现**已判废并标 `broken`**。
  省时间的正确选择是 `vid_h3_turbo`（4 步，热态 437 s，画面正常）。
* **⑤w6a8 可以跑、不更快**：同一 turbo 4 步结构，只换权重，速度落在 int8 同量级；它的价值是省 5 GB 磁盘
  与 24% 显存，适合同时要开别的模型时用。
* 时间大头不在采样：437 s 里视频 VAE 解码 ≈ 140 s（#370 实测），换成 Sol-VAE 也不减。

## 五、③ 参考生视频（r2v / ref2va）实跑与两处真 bug（#378 / #379）

**参考图装配是通的。** 拿 shot 192 直接调 `video_refs.collect`，返回 3 张（顺序即 `<Picture N>` 编号）：
本镜首帧 → 沈砚的三视图（`p25_portrait64_sheet_*.png`）→ 试剑台场景主图
（`p25_scene25_main_*.png`）。ComfyUI history 也对得上：`ref2v` 模板、`ref_images` 3–4 张、
`UNETLoader` 分别是 `fl2va_pruned_int8_convrot`（r2v 档）与 `ref2va_pruned_int8_convrot`（ref2va 档）。

| 档位 | 模板 | 底模 | 步数 | 实测（5s / 124 帧 / 544×960） |
| --- | --- | --- | --- | --- |
| `vid_h3_r2v` | `video_h3_r2v.json` | fl2va int8 | 25 | **954.8 s**（3 张参考图） |
| `vid_h3_ref2va` | `video_h3_ref2va.json` | ref2va int8 | 25 | **937.9 s**（3 张参考图，`ref_images=3`、`<Picture>` 编号 3 处都进了侧车） |
| `vid_h3_ref2va_w6a8` | `video_h3_ref2va_w6a8.json` | ref2va w6a8 | 25 | **828.9 s，但整条片子是废片**（见下） |
| `vid_h3_pika6_r2va` | `video_h3_pika6_ref2va.json` | ref2va int8 + Pika ref2va LoRA | 6 | **303.0 s（3.1× 加速）但出糊块**，已判废（见 §六） |

> 口径说明：`vid_h3_ref2va` 那次同时开着手动母题 `storm_magic`（两个变量），所以它的画面偏中近景，
> 不能当"纯参考图"的构图基准；`<Picture>` 编号与 `ref_images=3` 是这一跑的证据，构图差异归 embedding。

### 废弃结论：ref2va 的 6bit 版权重出的是噪声（该档已禁用）

task 2535 用 `vid_h3_ref2va_w6a8` 跑同一镜（shot 192 / seed 1234567 / 5 s / 544×960 / 124 帧）：

- **采样本身正常**：702 s 走完 25 步、828.9 s 出片，比 int8 的 937.9 s 还快 12%，显存也省 24% —— 单看日志一切正常；
- **画面是废的**：整条片子是 8×8 块状彩噪。抽检帧 0/5/30/90/120 的相邻像素差只有 6.4–7.2（跟正常帧同量级），
  所以"统计上看不出异常"，只有看图才发现是块噪——**这也是本轮的教训：视频档验收必须抽帧看图，不能只看任务 status 与耗时**；
- **对照**：同参数 int8 ref2va（00010）出片正常；fl2va w6a8（00006）出片正常；
  两个 w6a8 文件采样哈希（6 段 × 256 MB）不同，不是"镜像把同一个文件发了两遍"。
- **未定的两种可能**：①镜像给的 `ref2va_w6a8` 权重与官方 ref2va 的条件化输入不匹配（8×8 块很像 latent patch 错位）；
  ②`MiniMaxH3ReferenceToVideo` 节点没有对 w6a8 做正确的解量化。
- **处置**：`models.yaml` 标 `broken: true`，`_model_options()` 不再列出，`pick_model()` 对显式点名直接报错
  （老脚本/老任务点名会被拦住，不至于白等 14 分钟）；权重文件留在盘上不删，供后续排查。
  **参考生视频一律走 `vid_h3_ref2va`（int8）。**

第 30 帧原图证据（544×960，整屏 8×8 块噪，看不到任何画面内容）：

![ref2va w6a8 废片帧](img/h3_ref2va_w6a8_broken.png)

参考生视频比 turbo 4 步慢一个量级的原因很直白：这些模板走的是**全量 25 步**，不是蒸馏档。
「参考图 + 快」这条路 2026-12-24 试过了（`vid_h3_pika6_r2va`，303 s，快 3.1×），但画面废，见下节。

## 五点五、Pika Flex 6 步 × ref2va 接线与判废（#383，2026-12-24）

### 接线（已完成）

ComfyUI 的 `models/loras/` 里原本就躺着**两份** Pika 蒸馏 LoRA，ref2va 那只一直没接：

| LoRA | 已用档位 |
| --- | --- |
| `pika_h3_flex_fl2va_v1_bf16.safetensors` | `vid_h3_pika6` |
| `pika_h3_flex_ref2va_v1_bf16.safetensors` | 本轮接成 `vid_h3_pika6_r2va` |

官方模板 `video_pika_h3_flex_ref2va.json`（ComfyUI venv 的 `comfyui_workflow_templates_json/templates/`）
给了配对配方，照着落成 `backend/workflows/video_h3_pika6_ref2va.json`：

* 底模 `minimax_h3_ref2va_pruned_int8_convrot`（ref2va 专用，不是 fl2va）；
* `LoraLoaderModelOnly` = `pika_h3_flex_ref2va_v1_bf16`，strength 1.0，**`BasicGuider.model` 必须接 LoRA 输出**（接底模等于没上蒸馏）；
* `lcm` 采样器 + `ManualSigmas` 七断点 `1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0`；
* `MiniMaxH3ReferenceToVideo` 留在 **104 号节点**（`video_refs.attach()` 硬编码这个 id）。

`models.yaml` 新增 `vid_h3_pika6_r2va`，`shot_service.py` 四处登记（`VIDEO_WF_BY_MODEL` / r2v 触发元组 /
`_R2V_TPL` / `_EST`），参考图装配与 `vid_h3_ref2va` 完全共用。

**跑通了、也快了**：task 2560（shot 192 / seed 1234567 / 5 s / 544×960）**303.0 s 出片**，
比 int8 的 937.9 s 快 **3.1×**；日志里「采样 1/6」正常推进，说明 LoRA 与 sigma 链都生效了。

### 但出的是糊块（抽帧判读）

抽 0/1/2/3/4/4.9 s 六帧：整片只有蓝/紫大色块与几个深色斑团，**没有人形、没有试剑台、没有剑**。
邻像素差 0.67–1.48（正常帧 2–4），也就是"画面被抹平"而不是"带噪点"。

![Pika Flex 6 步 vs 正常档对照](img/h3_pika_broken_ab.png)

同一镜、同一 seed 的四个档位放在一起看很清楚：上面两格是 Pika 6 步（fl2va / ref2va 两版都糊，形态一模一样），
下面两格是 `vid_h3_ref2va`（25 步）与 `vid_h3_turbo`（8 步 LoRA / 4 步），画面正常。

### 两轮排除性实验

| 假设 | 做法 | 结果 |
| --- | --- | --- |
| VAE 不配（convrot 底模配了 fp16 VAE） | 换官方同款 `minimax_h3_video_vae_int8_convrot`（task 2561） | **画面没机会验证**：3 GB int8 VAE 与 20 GB staged 底模抢显存，加载 8 分钟、**17 分 45 秒仍未跑完一轮**（int8 全量 25 步才 937 s）→ 本机不可用，已中断并回滚 fp16 |
| 采样器不对（`lcm` 在 H3 上不稳） | 换 `res_multistep`（turbo 档验证可用的那只，task 2562） | **每步约 7 分钟**，15 分钟才「采样 2/6」，6 步需 40+ 分钟 → 不可用，已取消 |

反过来，`vid_h3_ref2va`（fp16 VAE + 25 步）和 `vid_h3_turbo`（fp16 VAE + 4 步）**同一台机器、同一只 VAE 都正常**，
所以问题不在 VAE、不在显存、不在参考图装配，而在 **Pika Flex 这套 6 步蒸馏配方本身**。

### 结论：判废

官方模板给的是 **1344×768 满分辨率 + `ResolutionSelector`（0.98 缩放、32 对齐）**，蒸馏轨迹是在那个面积上标的；
本机 8G 只能跑 544×960（面积约 1/2.4），6 步走完模型没收敛，直接塌成色块。
这也是 `lcm` 6 步反而比 25 步更"模糊"的原因——步数少到没有容错空间。

处置：

* `models.yaml` 给 `vid_h3_pika6` 与 `vid_h3_pika6_r2va` 都标 `broken: true` + `broken_reason`；
* 两者从所有下拉里消失（`_model_options()` 过滤），显式点名提交直接 400；
* 工作流文件与权重保留在盘上（`video_h3_pika6_ref2va.json` 顶部写了判废说明），**别重跑**；
* 想要"参考图 + 快"，现阶段只能接受 `vid_h3_ref2va` 的 ~940 s，或者走 `vid_h3_turbo`（无参考图，437 s）。

> 如果哪天升到 16G+ 显存，值得用官方 1344×768 复测一次——那时才谈得上"Pika 6 步能不能用"。
> 顺带记一条规律：**蒸馏档（步数 ≤8）对分辨率/画幅比极度敏感，抽帧验收必须做，跑通 ≠ 出片**。

### 顺手修掉的一个记账 bug

侧车 `*.json` 里 `steps` 对 `ManualSigmas` 档会写死 25（因为只读 `BasicScheduler` / pi-Flow Scheduler）。
改成：没有 scheduler 节点时按 sigma 断点数 - 1 记，并把 `scheduler` 记成 `manual-sigmas`，
否则日后"按原配方区间重拍"会走出完全不同的 sigma 链。

## 六、还没验证 / 已知边界

1. **`ltx_short_shot_*` 三个键只是修好了"能存"**，没有实跑验证对 LTX 短片分支的影响。
2. **`vid_h3_ref2va_w6a8` 已判定废片并禁用**（见「五」末尾），根因未定，暂时别花时间重跑。
3. **Pika Flex 6 步两档（fl2va / ref2va）已判废**（见「五点五」）：接线与加速都成立（303 s / 3.1×），
   但 544×960 下出糊块，需 1344×768 满分辨率才有机会，8G 不具备条件。
4. **`docs/img/h3_pika_broken_ab.png` 是这一判定的证据图**，四格对照同一镜同一 seed，可随时复看。

### 真 bug ①：侧车记的不是发出去的提示词

`video_prompt` 记的是 `prompt` 变量，而 r2v 的 `<Picture 1>…` 编号说明只拼在 `wf` override 里，
`clean_video_prompt` / embedding 注入又是另外两处改 `prompt`。结果：拿侧车反查"这一镜到底给模型看了什么"
会得出"参考图没生效"的错误结论（本轮就因此白查了一轮）。修法：单独留 `_sent_prompt`，
r2v 分支拼完编号后同步给它，侧车与 `AssetImage.prompt` 都用它；同时新增 `ref_images` 字段记录实际张数。

### 真 bug ②：`len(int)` — 90% 处把整条片子废掉

`"ref_images": len(_r2v_refs)` 里 `_r2v_refs` 早就存的是 `len(refs)`，于是写完视频、跑到
「后期处理（光影稳定）」90% 时抛 `TypeError: object of type 'int' has no len()`，
task 直接 `failed`，前面 16 分钟的采样全丢。两个任务（2530/2532）都栽在这。改成直接写 `_r2v_refs`。

> 这类"落库前最后一步才崩"的写法值得单独立个规矩：sidecar 字段只允许**已经算好的标量**，
> 不要在写盘语句里再套 `len()` / 索引 / 属性链。

### embedding 手动挂载（#378）

`models.h3_embeds` 从"只能 auto/off"扩成三态：

* `auto` —— 按镜头文本命中关键词（原逻辑）；
* `off` —— 不挂；
* **点名** —— 直接写母题名，如 `storm_magic` 或 `dark_magic,storm_magic`（最多 2 个，不看关键词）。
  容错写法 `minimaxh3_xxx` / `embedding:minimaxh3_xxx` 都认；拼错的名字在 `PUT /api/settings` 直接 400
  （否则写进去等于没挂，且查不出来）。

同镜 A/B（shot 192 / seed 1234567 / turbo 4 步 / 544×960，唯一变量是提示词尾部那 33 个字符）：
不挂 → 大全景、剑光只是一道细光；挂 `storm_magic` → **机位明显推近、剑身爆出放射光斑与体积光**。
`docs/img/h3_embed_ab.png` 是四格对比图。

> 代价写在明面上：embedding 带**运镜**，会改构图。景别一旦被"合成图锁死"（#367 的做法），
> 或这一镜的分镜明确要求大全景，就别挂——它会把小全景推成中近景。

## 六、还没验证 / 已知边界

1. **`ltx_short_shot_*` 三个键只是修好了"能存"**，没有实跑验证对 LTX 短片分支的影响。
2. **`vid_h3_ref2va_w6a8` 已判定废片并禁用**（见「五」末尾），根因未定，暂时别花时间重跑。
3. **Pika Flex 6 步两档（fl2va / ref2va）已判废**（见「五点五」）：接线与加速都成立（303 s / 3.1×），
   但 544×960 下出糊块，需 1344×768 满分辨率才有机会，8G 不具备条件。
4. **`docs/img/h3_pika_broken_ab.png` 是这一判定的证据图**，四格对照同一镜同一 seed，可随时复看。