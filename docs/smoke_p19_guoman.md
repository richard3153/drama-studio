# P19 冒烟：国漫新番（guoman）风格锁 + 2D/3D 族锚修复

> 时间：2026-12-20 ｜ 项目：19「冒烟P19-国漫仙侠」 ｜ 机器：RTX 4070 Laptop 8GB / ComfyUI 8188 / 后端 8766
> 目的：按用户要求「新跑冒烟测试，尝试不同风格锁，检查问题并修复」——换一个**与已跑过的写实摄影（P18 `cinematic_film`）、3D 国风（P17 `blind_box` 族）不同族**的风格锁跑全链路。

## 1. 风格锁选型

| 项 | 值 |
|---|---|
| style_preset | `guoman`（label「国漫新番」，category 动漫卡通 → 期望画风族 `2d`） |
| style_lock | `chinese donghua animation style, semi-realistic cel shading, ornate chinese fantasy costume detail, glowing vfx particles, cinematic bloom` |
| genre | `xuanhuan_xianxia`（仙侠） |
| 画幅 / 开关 | 16:9、lifelike=1、lifelike_full=0、auto_polish=1、grid_storyboard=1 |

选它的理由：`guoman` 正好落在 **2D↔3D 边界**（风格锁里带 `semi-realistic` + `cinematic bloom`），最容易同时暴露「质检画风族误判」和「生成链路画风漂移」两类问题。

## 2. 全流程结果

| 环节 | 结果 |
|---|---|
| 建项目 / 设风格 | ✅ 项目 19，`beauty_effective=glow` |
| 大纲 | ✅ 1 集（episode 7）《雨夜半玉换剑意》 |
| 剧本 | ⚠️ outline 不写 `script_text`，需单独 `write-script`（90s）才拿到 9 场正文 |
| 拆解 | ⚠️ 首轮 32 镜有 4 类机械错误（主体越界 / 同拍重复 / 定帧 / 自噬特效），加三闸门后重拆 → **25 镜** |
| 资产 | ✅ 角色 41 林晚 / 42 苏清 / 43 少将 / 44 士兵，场景 9 锁妖井边，道具 9 碎玉 / 10 铁链 / 11 长剑；串行锁生效、逐条排队 |
| 首帧 | ✅ 25/25 出图（其中 16 镜在修完族锚后重出） |
| 质检 | **17 pass / 8 fail**（修族锚前是 9 pass / 16 fail） |
| 视频 | 🔄 `batch_videos` 进行中（`vid_wan21_480p`，实测 5–6 分钟/条） |

## 3. 本轮修掉的缺陷（都有画面实证）

### 3.1 2D 族双人合成镜漂成 3D（最严重）
- **现象**：s2 双人合成帧 = 3D 半写实 + 洞内火把，与同场单人镜的赛璐璐国漫完全不同一部片；质检判「要 2D 动画，画面是 3D」。
- **根因**：① 合成的底模 `img_qwen_image` 是半写实先验；② 风格锁只在提示词**第 1 段**（编辑/合成类模型对头部服从度低）；③ `_ANTI_NEG_BY_FAM` 里**动漫族故意不含** `cgi / 3d render`（当初是为了防"塑料感"误伤），于是 3D 渲染没有任何负向拦。
- **修法**（`shot_service.py`）：新增 `_fam_anchor(preset)` → 2D 族给「句尾族锚 `single flat cel-shaded 2D animation frame…` + 负向 `3d render, cgi, octane render, unreal engine, pixar style, disney 3d…`」；3D 族反向给。**合成路径**与**单镜路径**都接（单镜侧接在 `negative_for()` 与落库前的 prompt 收口处）。
- **验收**：s2 重出 = 2 行雨丝 + 悬崖井台 + 火把/油灯，赛璐璐上色，两人脸/衣不同 → 质检 100 分。见 `p19_s2_merge_before_after.png`。
- **量化**：修族锚前 25 镜里 **11 镜**被判「2D vs 3D」；修后 **0 镜**。

### 3.2 合成路径把「暴雨夜外景」写成「洞窟 + 火把」
- **现象**：`_merge_tail` 只判「前现代 + 夜」就无条件追加 `the scene is a dark enclosed ancient interior lit only by warm torch flame… no daylight`，于是 `[外][夜]` 的锁妖井边被合成成室内洞窟、雨也没了。
- **修法**：内外景分开写——室内走原句；室外走「暴雨夜 + 火把/油灯是唯一光源 + 湿石反光 + 雨丝，no electric light / no modern buildings」。
- **二修（重要坑）**：首版用 `k in _sc_hint` 判室内，被**子串**骗：镜头卡的 `with headroom above` 命中 `room`、`grey streaks at temples` 命中 `temple`，`int_ext=外` 却仍走室内分支（s21 实测：悬崖井边变砖墙洞窟）。改成 **`int_ext` 为权威**（含"内"/"外"直接定档），只有它为空时才退回关键词，且一律 `\b` 词边界匹配。

### 3.3 道具/角色资产跨表 id 撞号，任务被误合并
- `queue._target_key()` 原来只用 `(type, id)`，`scene 9` 与 `prop 9` 撞号 → prop 9（碎玉）的 `asset` 任务被判成 scene 9 的重复直接 `cancelled`。
- 修法：键里并入 `entity_type / role`。验收：`POST /api/regenerate` 单资产重出可正常落 `p19_prop9_main_*.png`。

### 3.4 拆解的四类机械错误（三闸门）
新增 `backend/app/services/shot_consistency.py`，拆解收口处串起来：
1. `fix_offcast_subjects()`：主语不在 cast 表里就按"谁有对应肢体"改写（s19/s20 的 苏清→林晚；利爪本是林晚手背青纹变的）。
2. `dedupe_shots()`：同拍指纹（场/卡司/景别/关键物）+ 文本相似度 0.82 去重，`_KEEP_RE` 保护「碎/裂/爆/纹/爪/令牌」等高信息镜；上限 24。
3. `de_freeze()`：`定帧` 改写成环境微动（i2v 会真的冻住）。
4. `fix_self_vfx()`：自己的肢体特效掐自己 → 可拍的反噬写法。
- 验收：32 镜 → 25 镜，主体越界 2 处修正、去重 5 镜、定帧 0、自噬 0；`prop_alias` 记录可见（`断玉→碎玉` 合并、`青纹/青色利爪` 归 `body_vfx` 不再当道具）。

### 3.5 ComfyUI 卡死（环境层，非代码）
- 现象：一次 3 参考合成任务在 8188 队列里 `running` 超过 30 分钟不动，后面所有任务全堵住；`/interrupt` 与删队列都无效（卡在节点内部），GPU 占用 100%、显存 7.3/8.2GB。
- 处置：确认 8188 只有一套 ComfyUI（PID 29932，父 19936）→ 结束该进程树 → 用原命令行重启（启动日志里 `Initial CUDA memory: 3.78GB free / 8.00GB total`，即启动前已有约 4.2GB 被其它程序占住，8G 卡上 3 参考合成极易换页到系统内存）。
- 后果：重启瞬间在跑的那批 6 镜（s2–s7）判失败，是**环境原因**不是代码错误；已重跑补齐。

## 4. 仍未解决（诚实清单）

| # | 问题 | 说明 / 下一步 |
|---|---|---|
| 1 | 少将造型「现代军装感」 | 角色 43 的 clothing 被补成 `dark green general's uniform + polished brogues`，仙侠题材里读作民国军装。属**角色资产设计**问题，需给 `sanitize_asset_slots` 加年代服装修档（下一步） |
| 2 | 令牌没进资产库 | 少将手中的令牌在 s10/s11/s20/s23 是关键物，但拆解没把它识别成道具，画面只能现编 |
| 3 | 8 镜内容级 fail | s3 碎玉没入画、s4 多出铁链、s6 长剑比例像海报 + 发色偏白、s7/s16 上衣颜色偏灰、s13/s16 动作不符、s15 多出绿手镯、s23 空镜里出现 2 人 + 发光十字架 |
| 4 | 首帧速度 | 8G 卡单镜 2–2.5 分钟、双人合成 4–6 分钟；比 P18 慢不到，但 25 镜整批仍要 50+ 分钟 |
| 5 | 视频 | 已完成：25 镜全部出片，单条 1–2 分钟（8G 换页波动大），整批约 50 分钟；尾段两次因 ComfyUI 退出/卡死中断，靠幂等补跑补齐 |

## 4.1 视频 → 成片（#328，本轮续跑）

25 镜 i2v 全部出齐（`vid_wan21_480p`，单帧 49 帧封顶），过程里连撞两次环境问题、查出两个真实链路缺陷：

| 现象 | 定位 | 修复 |
|---|---|---|
| 尾段 s22–s25 全失败，报 `All connection attempts failed` | ComfyUI 8188 进程在批量末尾自行退出（不是代码错误） | 用原命令行重启 ComfyUI，`batch-videos` 幂等补跑 |
| s23 卡在「采样 4/4」40 分钟以上，`/interrupt` 无响应，GPU 100%/7.3GB | 8G 卡在 832×468×49 帧解码阶段换页卡死，进程已不处理队列 | 结束进程树 → 重启 → 单镜补跑成功；`/interrupt` 对这类**推理中**卡死无效，只能重启 |
| **每镜 4–5s 的镜头出片只有 3.06s** | 单帧 i2v 为防末帧跑飞封顶 49 帧（16fps≈3.06s），`export_final` 按视频真实长度拼 → 整集从 103s 缩到 ~80s，台词整体前移 | `generate_shot_video` 出片后加**时长对齐**：`setpts` 等比拉到声明 duration（只做变短方向，上限 1.75 倍），写回 `video_path` 并在 meta 记 `retime` |
| **103s 成片音轨只有 4.79s** | `export_final` 台词轨滤镜 `adelay=…,atrim=0:remain`：先延迟再按"镜内可用时长"从 0 截，截掉的正好是延迟后的台词本身，只剩前几秒有声 | 改为 `atrim=0:{start+adur}` + `asetpts` 复位；混音结果再掐到成片总长 |

验收（全部实测）：

- 其余环节一轮过：`/tts` 13 条（13/13）、`/align-srt` 19 行、`/tracks/export` 4 条 WAV（台词 RMS −28.7dB 有内容；BGM/环境音是空轨并给出原因）、`/export-jianying` 25 段 / 102.8s / 1920×1080 草稿落到 `JianyingPro\...\DramaStudio_ep7`
- 已知小瑕疵（未修，记在案）：`tracks/export` 的 `balance.worst_delta` 拿"空环境音轨（−180dB）"参与差值，13 行全是 ~160dB 的假告警（`buried` 仍为 0，不影响判断）

- 25 条镜头视频时长与拆解 duration 逐镜对齐：25/25 `OK`（见 `docs/screenshots/p19_video_frames_sheet.png`，每格标 `实际/目标`）
- 成片 `backend/data/projects/19/export/final_ep7.mp4`：**102.81s**，832×464 @16fps，h264+aac，16.6 MB
- 音轨 **101.53s / 60 kbps**（修前 4.79s）：ASR 复核 19 行字幕覆盖 07s→100s，台词确实铺满全片
- 烧字幕 SRT 954 B，`final_ep7_asr.srt` 19 行（外录/校对用，不参与烧录）

## 5. 归档

- 成片抽帧联系表：`docs/screenshots/p19_video_frames_sheet.png`（25 格，标实际/目标时长）
- 首帧联系表：`docs/screenshots/p19_firstframes_sheet.png`（25 格，绿=pass / 橙=fail）
- s2 修复前后：`docs/screenshots/p19_s2_merge_before_after.png`
- 资产：`backend/data/projects/19/assets/p19_portrait{41..44}_sheet_*.png`（21:9 三视图 + 面部特写四格，硬绑生效）、`p19_scene9_*`、`p19_prop{9,10,11}_*`
- 首帧：`backend/data/projects/19/shots/p19_s{1..25}_first_*.png`（多人镜带 `_solo1/_solo2/_merge`）