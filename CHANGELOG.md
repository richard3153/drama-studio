## 2027-01-02 长镜景别漂移 + persona/usage 接进提示词（#429t）

接 `#429s` 收尾。上一轮真机冒烟暴露两件事：分段拼接的第 3 段"自己把镜头重新构图了"，
以及 `props.usage` / `characters.persona` 写回库里之后**只是躺着给人看**，没进提示词。

### 一、景别漂移：不是加形容词，是"明确这是一条不许切、不许往后退的长镜"

先厘清"谁漂了"：shot 609 账本 `shot_size=中景`、`camera_move=推`、`camera_dir=in`，
`camera_motivation` 写的是「开场先把这场戏的空间立住，再从中景推到近景带进人物」——
所以段1/段2 推进到特写是**符合意图**的，**段3 拉回"全身抱桶"才是漂移**：
模型每段只拿到"同一句提示词 + 上一段末帧"，读到"中景/推"就重新构图了一次。

修法 `segment_continuity_clause(shot)`（`shot_service.py`，接在 `_previz_control_on` 之前）：

| 要素 | 措辞 | 理由 |
|---|---|---|
| 不切 | `single continuous take, no cut, no scene change, same camera and same lens` | 段与段之间是同一镜 |
| 继速 | `continue the {move} with the same slow speed as the opening of this shot` | 推/摇/移/跟/升/降/环绕/甩 全部映射（`_MOVE_EN`） |
| 禁回退 | `do not pull back, do not zoom out, do not reframe` | 段3 拉回全身的直接原因 |
| 尺寸锚 | `the subject stays the same size or slightly larger than at the start of this segment` | 段内不许缩，段间只许微增 |
| 同景同装 | `stay in the same location, same background and same costume as the first frame of this segment` | 基线里段3 连背景地点和服装都换了 |

**拉镜要特例**：往后退本来就是要求，"禁止后退"会和它打架。`拉` 改成
`keep pulling back in the same direction, never push back in` + "保持同尺寸或略小"。

**看基线联系表才知道还漏了地点和服装**。把 #429s 那条成片按 0.5s 抽帧拼成时间线
（`docs/img/_seg429s/timeline_baseline_noanchor.png`）：0.1–5.1s 是"全身抱桶 → 中景推进"，
5.6–10.1s 是脸部特写（符合"从中景推到近景"的动机），但 **11.8s 之后不只景别拉回全身，
背景从宗门土路换成山景宫门，12.6s 起衣服从灰褐粗布变成浅黄袍**。
所以一句 `no scene change` 压不住，锚里再补一条
`stay in the same location, same background and same costume as the first frame of this segment`。

**真机抓到的坑（这轮最值钱的一条）**：锚写好了、探针也过了，真机却没生效——
task 384 的段2 推给 ComfyUI 的 prompt 里一句连续性都没有。原因在 `extend_shot_video` 的查重写法：

```python
if _cont and _cont.split(",")[0].strip().lower() not in prompt.lower():
```

它是照抄 `vtok` 的"拿第一个短语查重"，而锚恰好以 `single continuous take` 开头，
**成片模板里本来就有这句** → 查重永远命中 → 整条锚被静默吃掉。改成整段包含判断
（`if _cont and _cont not in prompt:`），并加探针 O 专门守这条：模板已含首短语时锚仍必须原样追加。
探针因此从 14 条扩到 **16/16 PASS**（O 查重口径、P 地点与服装锁）。

这条只有真机能发现：探针 N 只校验"代码里读了 `continuity`"——**读到 ≠ 用上**。
task 384 因此作废（它跑的是没有锚的版本），取消后按修复版重提 task 385。

消费点只有一处：`extend_shot_video` 读 `params["continuity"]`，命中才追加；
`_generate_shot_video_segments` 在 `n > 1` 时算一次锚、循环里传进去。
**手动点「续写」不带这个参数，行为逐字不变**。

自检 `_probe_seg429s.py` 扩到 **16/16 PASS**（新增 K 推镜锚 / L 拉镜不误禁后退 / M 无运镜也有锚 /
N 续写接口真的消费锚 / O 查重不吃掉锚 / P 地点与服装锁）。

### 二、persona / usage 接进表演与分镜提示词

新增模块 `backend/app/services/asset_consume.py`，三条设计判断：

1. **闭集映射**。建议器出的词本来就在 `asset_suggest` 的 `TIP_TRAITS`/`DESC_TRAITS` 闭集里，
   所以中英表能一一对上（`PERSONA_EN` 34 条、`USAGE_EN` 22 条）；对不上的中文**宁可丢掉**
   也不塞进英文提示词——中英混排会让 SDXL/H3 把中文当纹理画。
2. **现象类不进分镜**。`光影包裹主体/屏幕显示文字/在画面中浮现/投影成像/文字闪烁` 是外观不是"被使用"。
3. **空值零影响**。字段为空返回空串，调用方不追加；P47 两字段全空，实测零影响。

落点分工（都在 `reassemble_episode_prompts` 里）：

| 来源 | 去向 | 追加点 | 理由 |
|---|---|---|---|
| persona 表演类 | 视频层 `performance: …`（含 `subtle micro-expressions, no exaggerated pantomime`） | `director_pass.fit_framing(...)` **之后** | 免得被景别收口改写 |
| persona 姿态/气场类 | 首帧层 `bearing: …`（端着架子/精瘦/一丝不苟/干惯力气活/压场…） | `_grounded_anchor_fix(...)` **之后** | 是"人物怎么站着"的外观 |
| props.usage | 首帧层 `interaction: …`，且**只在本镜账本 `props_json` 真有该道具时**才挂 | 同上 | 没出现的道具写"怎么被拿"是幻觉 |

开关 `accel.persona_usage`（默认 True，已进 `settings.save()` 白名单）。

#### 端到端取证：单变量 A/B（关 vs 开，翻译跳过，只隔离这一项）

| 镜头 | 角色/道具 | 图像提示词 | 视频提示词 | 追加内容 |
|---|---|---|---|---|
| 610 | 裴无咎 | 1589 → 1715 | 2063 → 2173 | `bearing: stiff, formal bearing, never slouches, immaculate…` / `performance: commands the room without raising his voice…` |
| 616 | 林越 + 灵枢AI | 994 → 1032 | 2172 → 2380 | `interaction: tapped with a fingertip` / `performance: sardonic, talks tough even when cornered…` |
| 609 | 年轻弟子 + 水桶 | 1008 → 1133 | 3194 → 3194 | `bearing: moves like someone used to heavy manual labor…` + `interaction: held firmly by its handle with both hands`；**视频层 0 变化**（该人设只有体态词、没有表演词） |

第三行是这次最想要的一条证据：**该加的地方加、不该加的层一个字都不多**。

自检 `_probe_consume429t.py` **11/11 PASS**（含"表外中文只进 skipped"、"现象类不进分镜"、
"无道具镜不挂 interaction"、"P47 零影响"、"开关在白名单"、"消费点确实在 reassemble 里"）。

#### 一个现场坑：整集 rebuild 撞上"显卡被视频任务占着"

`POST /api/episodes/195/rebuild-prompts`（26 镜）在 task 384 正出片时**超时未返回、也没有落库**
（库里 26 镜提示词逐字未变）；而单镜重组装在翻译缓存命中时 **0.2s** 就回来了。
差别在链路：重组装的翻译环节缓存未命中时会调本地 LLM，此时 GPU 被 ComfyUI 占满就去排队。
这条是**间接证据**——同一时刻关/开对照里，616（缓存命中）瞬间返回，610（命中不到、要真翻译）
同样卡住不返回。**结论：改提示词类的批量操作挑 GPU 空闲时做**；
单镜入口（`only_shot_id`）在缓存命中时不受影响。本轮取证因此改用单镜 + 关/开对照，不花一次采样。

### 三、已知缺口（记档，不在本轮）

- **persona 进 `bearing:` 会改首帧提示词**。当前只有 P48 有 persona，P47 全空所以零影响；
  将来给 P47 补 persona 再重建，会改动它已出成片那批首帧的提示词，**需要单独拍板**。
- **15s 长镜只证链路、未证剧本合理性**。shot 609 是靠 `duration=15` 强制的，P48 没有真实的 15s 编排镜。
- 景别锚在"拉镜"上的措辞只有探针级验证，真机未跑过拉镜长镜。
- **取消分段任务会把账本写成半成品（本轮已补）**。分段是"每段出片就回写 `shots.video_path`"，
  所以取消 task 384 之后 shot 609 的 `video_path` 指向段1 的 5s 文件（`p48_s14_video_00002__lc.mp4`），
  原来那条 15.53s 成片被顶掉——本轮先手工还原，再把机制补上：
  `generate_shot_video` 的分发点在进分段前快照 `video_path`/`duration`/`status`，
  用 `except BaseException`（含 `asyncio.CancelledError`）兜住，调 `_rollback_video_ledger`
  先 `rollback()` 丢掉未提交的半成品写，再把三个字段还原并 `commit`。
  **半成品文件不删**（还能人工翻看），只是不再被账本指向；回滚失败只记日志，绝不掩盖原始异常。
  探针 Q（分发点真的兜住取消）+ R（内存库真跑一遍：5s 半成品 → 回滚回 15s）已加，`_probe_seg429s.py` **18/18 PASS**。
  注意：这条要**重启后端**才生效，本轮为了不打断在跑的 task 385，重启留到它跑完。

### 四、真机验收（task 388）：段3 不再拉回，同景同装守住

前两次真机都死在环境上，先记档，否则会被误当成"锚没用"：

| 任务 | 死法 |
|---|---|
| 384 | 段2 的 prompt 里锚被"第一短语查重"整条吃掉（已修，见上） |
| 385 | 段1 推理 **100 分钟没有任何进度事件**，被 stall watchdog 判死 |
| 387 | 重提后再来一次：采样器 28 分钟停在 `0/4 [Model Initializing ...]`，一步没推进 |

同一时刻量到的宿主机状态就是答案：ComfyUI 常驻 **27 G**、系统可用只剩 **3.4–4.0 G**，
而 H3 这条链路按日志要 staged TE 14.96 G + VAE 4.97 G + patch 19.99 G ≈ **40 G**；
空闲时显卡已被 MuMu 三个模拟器实例占掉 **2.87 G**、直播伴侣的 MediaSDK 占 **0.62 G**
（`Get-Counter '\GPU Process Memory(*)\Dedicated Usage'` 量的），8 G 卡只剩约 4.6 G，
再叠 `--vram-headroom 0.5` 就只剩 4.7 G。**权重换页永远初始化不完 = "GPU 100% 但一步不动"**。
关掉直播伴侣（15:20 起才有，与"第一次崩"的时间点吻合）后一次跑通：

| 项 | 数值 |
|---|---|
| 三段总耗时 | 19:39:14 → 20:08:01，**28.8 分钟**（段1 约 14 min，段2/3 各约 7 min） |
| 成片 | `p48_s14_video_ext1798891681.mp4`，15.53 s / 373 帧 / 544×960 |
| 账本 | `shots.609` duration=15、status=video_ready、video_path 指向新成片 |

**锚在真机上确认落地**（段2 `queue_running` 里逐字核）：`single continuous take` ×2（模板 1 + 锚 1）、
`do not pull back` ×1、`same camera and same lens` ×1、`same location/background/costume` 各 ×1。

**画面对比**（`docs/img/_seg429t/timeline_after388.png`，0.5 s 一格 / 31 格）：

| 时间段 | 基线（#429s 无锚） | 本次（#429t 带锚） |
|---|---|---|
| 0.1–3.1 s | 全身抱桶中景，宗门土路 | 同左 |
| 3.6–11.8 s | 推到脸部特写 | 推到脸部特写 |
| 11.8 s 之后 | **拉回全身 + 背景换山景宫门 + 12.6 s 起换浅黄袍** | 一直特写/近景 + 手提桶，背景与服装不变 |

接缝量化（`_seam429t.py`，5 s 分段边界，单帧差）：

| 边界 | 基线 diff | 本次 diff | 说明 |
|---|---|---|---|
| 5.18 s | 12.72 | **15.36**（p90 的 1.04 倍） | 同一张脸、同一背景，差在机位/受光微跳 |
| ~9.9 s | 4.47 | 7.13（0.48） | 手部入画，属动作而非跳切 |
| 尾部 | 5.65 | 3.07（0.21） | 明显更稳 |

median 5.26 / p90 14.73（基线 5.84 / 14.5）。**结论：内容层（景别、地点、服装）已经守住；
第一处接缝仍是全场最跳的一帧**，下一轮可考虑"段2 起始帧先做一次轻量色彩/曝光对齐"再拼。

**另外两条现场教训**：
- `/interrupt` 对已经开始执行的节点依旧无效（18:30 点过两次，GPU 又跑了 12 分钟），只能杀进程。
- Comfy Desktop 有守护进程：被外部杀掉会在几秒内自己拉起一个新的（19:33:54 就是这样），
  所以"手工重启 ComfyUI"之前必须先确认守护进程没在，否则两个实例抢 8188。

**仍未验的**：拉镜（`keep pulling back…`）这条特例只有探针级验证，本次 shot 609 是推镜，没跑到。

### 五、接缝柔化落进生产链路：只动那 3 帧，失败就退回无损版

上一节留的"下一轮可考虑配色/曝光对齐"被归因脚本否掉了：接缝 15.36 的构成里，两侧整体亮度差
只有 -4.44 灰阶（只补亮度 → 13.36，逐通道均值/方差对齐 → 13.69），**跳变主体是构图/姿态变化，
不是颜色**。真正有效的是时间上的过渡：接缝处 3 帧线性过渡（`span=1`）把 15.36 压到 8.03，
5 帧（`span=2`）7.82 —— 后者只多赚 0.2，却更容易糊脸，所以生产用 `span=1`。

落地位置在 `extend_shot_video` 拼接尾段之后（`shot_service.py`）：每次续写只对**自己新建的那道缝**
做一次过渡（段2 出 5s 缝、段3 出 10s 缝，各管各的），接缝位置就是拼接前那条累计视频的时长，
不需要知道分段计划。

**与离线实验的三处差异（都是真机才会踩到的）**：

| 问题 | 离线实验 | 生产实现 | 处理 |
|---|---|---|---|
| 色域来回 | 直接读 RGB 帧 | rawvideo 直通 `yuv420p` | 省掉 rgb↔yuv，避免整体偏色；代价是 rgb 口径下 0.68 的编码损耗会被放大成 2.2，量化一律按亮度平面看 |
| 帧率 | 输出恒定 24fps | 源片是 VFR（ffmpeg 报 24.13、实际 373 帧/15.53s=24.02） | rawvideo 输入默认按 25fps 解释，再给 `-r 24.13` 会触发一次丢/补帧重采样：帧数不变但内容错位，远端帧差从 0.7 涨到 2.8。改为先数出真实帧数、`-framerate` 与 `-r` 写同一个值，重采样退化成恒等 |
| 编码器 | imageio 自带 ffmpeg | ComfyUI 的 ffmpeg 无 libx264 | 优先用 imageio-ffmpeg（libx264 crf16），取不到才退回 mpeg4 |

**验收（零 GPU，全部跑在 task 388 成片上）**：`_probe_seam429t.py` 10/10 PASS —— 帧数 373→373、
时长 15.53→15.57、音频轨保留、接缝窗口最大帧差 13.22→6.60（亮度口径）、非接缝帧损耗 0.78/0.88、
坏文件与越界接缝都返回 False 不抛异常。`_probe_seg429s.py` 补 S/T 两条（接线 + 失败不动成片），
18→20/20。同一脚本 `_seam429t.py` 前后对照：

| 边界 | 原片 | 柔化后 |
|---|---|---|
| 第一处接缝 | 15.36（p90 的 1.04 倍） | **7.76**（0.53） |
| 第二处接缝 | 7.13（0.48） | 7.03（0.48） |
| 尾部 | 3.07 | 2.88 |
| median / p90 | 5.26 / 14.73 | 5.20 / 14.54 |

段内运动峰（3.42s 39.11、8.97s 25.57）柔化前后一字不变——证明只动了接缝那 3 帧，没有把动作揉平。

**口径与代价**：开关 `models.seam_soften`（默认 `on`，写 `off` 完全不碰编码）。代价是每条长镜的
每一次续写多一遍完整重编码（544×960 约 2–4 s，1080p 约 15–30 s），换来接缝帧差减半；柔化任一环
失败（解码/编码/帧数不符）都只 `logger.warning` 并保留未柔化的无损拼接版，绝不因此让出片失败。
面板能改这个开关（已进 `settings._ALLOWED["models"]`，漏进去就会"PUT 返 200 但 yaml 不动"）。
顺带补了 `api.py` 的档位校验：`models` 组里 `h3_long_segment` / `seam_soften` 这类 **on/off 字符串开关**
以前不在这两套白名单里，会被当成档位名去 `registry` 查、直接 400 报"models.yaml 里没有这个档"——
也就是说 `h3_long_segment` 之前**面板也改不动**（只是默认 on 所以没人发现）。现在两个键都放行，
且只收 `on` / `off`，写别的当场 400。

**仍未做的**：真机端到端还没跑（要再烧 ~30 分钟显卡，本轮只做零成本验收）；第二处接缝 7.13→7.03
几乎没动，因为那里本来就是"手部入画"的正常动作差，不是拼接跳变。

## 2027-01-02 用途 / 人设建议器 + 长镜分段生成（#429s）

这一轮三件事，按用户拍板的顺序：① 补 `props.usage` / `characters.persona`（走"规则建议器 + 人工一键写回"）；
② 还原 `ollama_num_gpu`；③ 开第 2 项（15s / 362 帧长镜）。

### 一、G4 剩下两个字段：不是模型的事，是"人能点一下"的事

上一轮判定 `props.usage` / `characters.persona` 没有可信派生源。这轮补法按经验
`new-schema-field-needs-derivation-not-prompt.md` 的第 2 档来：**纯规则建议器 + 人工一键写回**，
零 LLM、零显存。但"没有派生源"这个结论只对了一半——真正缺的是**结构化落点**，不是"线索"：

| 字段 | 建议来源 | 实证 |
|---|---|---|
| `props.usage` | 镜头账本：`shots.props_json` 精确记着道具出现在哪些镜头，这些镜头的 `subject_action` 里就有"怎么被拿/怎么被按"的原句 | P48 水桶 #14「年轻弟子双手紧握水桶提柄」→ **紧握提柄**；灵枢AI #21/#24「右手食指按下…按钮 / 手指在虚拟界面上快速滑动」→ **手指点按 / 手指滑动** |
| `characters.persona` | 台词里的表演提示（拆解把每句写成 `林越（自嘲）：…`，括号里就是导演注脚）+ 人物描述里的外形词 | 林越 12 条台词 → **嘴硬嘲讽、爱自嘲、容易吃惊、急躁、内心戏多**；裴无咎 → **端着架子、压场、一丝不苟** |

三个设计判断：

1. **现象类不算"被使用"**。灵枢AI 的动作原句里既有「手指点按」也有「光影包裹主体」——后者是外观现象，
   写进 usage 会变成一句外观描述。加了 `PHENOM` 词表 + 权重（接触动作 ×3、现象 ×1），保证接触类排前面。
2. **没有出现镜头的道具退到 `purpose`，并明说"无镜头支撑"**。P48 手机在账本里 0 镜，
   `purpose` 原文是"To display a debt notification…"，直接当建议但要标注来源，不能冒充实拍证据。
3. **写回只动 `prompt_json`，不动 `base_prompt`**。persona 是表演口径、usage 是操作口径，
   塞进外观提示词只会污染设计图（外形/颜色那类槽位才管画面）。自检 F/H 两条专门盯这一条。

接口与面板（形态对齐 `camera-suggest`）：`GET /api/projects/{pid}/slot-suggest`（只读预览）、
`POST /api/assets/{etype}/{id}/extra-slot`（`key=usage|persona`，`text` 空=清空，`use_suggest=true` 取建议）；
资产库页新增「🧩 用途 / 人设建议」，两个页签、每行可直接改字再写、也能清空。
P48 六个槽位已按建议写回（3 道具 + 3 角色）。

自检 `backend/data/_probe_slots429s.py` **10/10 PASS**（含"无镜头退 purpose 且标注"、
"写回不动 base_prompt"、"清空保留其他槽位"、"非法 key 被拒"、"P47 没被写过"）。

### 二、`ollama_num_gpu` 还原

`settings.yaml` 里那条 `'0'`（测 qwen4 并行时钉的纯 CPU）已通过 `PUT /api/settings` 改回空串
（空 = 不指定，Ollama 自己决定），`gemma4:e4b` 回 GPU。走接口而不是直接改 yaml，是因为
`settings.save()` 有白名单，直接改文件会绕过校验；接口返回 `changed.server=["ollama_num_gpu"]` 是证据。

### 三、15s / 362 帧长镜：不是提上限，是分段

**先说清现状**：方言层 `MAX_SECONDS["minimax_h3"] = 10`，所以 15s 请求今天会被**悄悄截成 10s（241 帧）**；
而硬把上限提到 362 帧单条提交，8G 卡实测 OOM / 20 分钟不出片（#429 那批记录的 362 帧 OOM 就是它）。

做法：**同一镜拆 N 段 ≤5s，段间末帧接力，最后 ffmpeg 无损拼接**。关键在于不新写采样器——
首段复用 `generate_shot_video`（首帧/尾帧/档位/sidecar 全套），后续段复用既有 `extend_shot_video`
（取末帧 → i2v → concat demuxer 无损拼，参数不一致自动回退 mpeg4 重编码）。所以分段只是"编排"，
显存、档位回落、进度文案与单段完全一致。

- `plan_segments(want, cap, seg)` 纯函数：`want ≤ cap` 不拆（**5s 以内一条路都不变**）；
  15s → `[5,5,5]`；13s → `[5,5,3]`；末段 <2s 时从上段借位，避免两帧碎片。
- 触发条件：`settings.models.h3_long_segment`（默认 **on**）+ `h3_seg_seconds`（默认 5），
  只有"想要时长 > 单段上限"才进分段。**关掉它不会更快，只会把 15s 变 10s 且不告诉你**——这是默认开的理由。
- 代价写明：**总耗时 ≈ 段数 × 单段耗时**（15s = 三次采样）。

自检 `backend/data/_probe_seg429s.py` **10/10 PASS**（不拆/15→3×5/13→5+5+3/借位后和不变/
段长不超 cap/11..30s 求和恒等/H3 上限确为 10s/设置在白名单/段内递归不再拆/时长回写账本）。

#### 真机冒烟（task 383，P48 s14 / shot 609，`vid_h3_turbo`）

**成了**，而且和估算对得上大半：

| 指标 | 实测 |
|---|---|
| 请求 | `duration=15` → `[5,5,5]` |
| 成片 | `p48_s14_video_ext1798865254.mp4`，**15.53s / 373 帧 / 24fps / 544×960 / 带 aac 音轨** |
| ComfyUI 执行 | 段1 **1227.3s**（冷启）+ 段2 **229.1s** + 段3 **346.5s** = 1802.9s（30.1 min） |
| 端到端 | 提交 12:16 → 成片 12:47，31.5 min（含一次 5s 首帧前置） |
| 估算口径 | "3 × 单段 7 min ≈ 21 min"在**热态**成立：段2/段3 只有 229s/347s，比基线 427.6s 还快；**首条要多算约 15 分钟冷加载**，实际 30 min |

段边界的量化（`docs/img/_seg429s/boundary_sheet.png`，全片帧差中位数 5.34、p90 14.1）：
接缝1（5.17s）帧差 **1.5**——肉眼看不出；接缝2（10.37s）帧差 **10.4**——单帧亮度/构图轻跳一下。

**真机暴露的两个缺口（一个已修、一个记档）**：
1. **账本与产物不一致（已修）**：`shots.duration` 还是 3，成片 15.53s；靠 EDL 按源文件时长兜底才没被切短。
   现在分段收尾会把 `duration` 回写成本次 `plan.total`（探针 J 盯住）。
2. **各段会自己"重演动作"，景别会漂（记档，未修）**：s14 的段1/段2 是脸部特写，段3 回到"全身抱桶"的
   原始动作镜。末帧接力只保证"从上一段的末帧接着画"，不保证"接着这个景别和机位"；想约束得靠
   `camera_rig` / 景别锁在每段都显式重述，属于下一轮的事。


## 2027-01-02 场景结构槽位：从镜头账本派生 + 一键采用（G4 / #429r）

第 1 项（G4）。原口径：`scenes` 缺 `tod` / `light_dir` / `space_type`，`props` 缺 `usage`，
`characters` 缺 `persona`。约束：**只在 P48 验证，不动 P47**（P47 已有出好的首帧/成片，动资产 prompt 组装等于让已出的片子失联）。

### 一、先判"有没有可信派生源"，这一轮只做有源的三个

| 字段 | 结论 | 依据 |
|---|---|---|
| `scenes.space_type` | **有源** → 从镜头账本派生 | `shots.int_ext`（内/外）同场景内高度一致（P48：9/9、6/6、5/5、4/4） |
| `scenes.tod` | **有源** → 从镜头账本派生 | `shots.tod`（日/夜）同上 |
| `scenes.light_dir` | **有源但需护栏** → 派生 + 采用时挡一道 | `shots.light` 短语里能词表命中"侧光/逆光/顶光…" |
| `props.usage` | **无源，本轮不做** | `props.prompt_json.interaction` 在所有实例上都等于 `category`（都是 "core"），是复制品；"怎么被使用"只存在于镜头 `image_prompt` 自由文本 |
| `characters.persona` | **无源，本轮不做** | 只在 `characters.description` 自由文本里，拆解阶段没有结构化落点 |

派生的三条规矩：

1. **不调模型**，纯统计（众数 + 样本数），拆解 prompt 一个字没改——避免"模型又不填"的老问题重复一遍。
2. **冲突就不给值**：内与外混（`{interior:2, exterior:1}`）、日夜混、光向混 → 该键留空并把冲突原因带出来。
   硬凑的值会直接进提示词，等于往资产图里塞错的光和空间。
3. **默认只记录、不改画面**：派生值写进 `scene.prompt_json` 但不参与组装；只有人点「采用」才写
   `space_lock` / `light_lock`，`assemble_scene_prompt` 只认这两个 lock。无 lock 时行为与以前逐字一致。

### 二、为什么不干脆全自动（P48 自己的反例）

「虚空界面」的镜头 `int_ext=内`（9/9），但它是"Abstract Data Void Interface"——按室内补
"fully enclosed interior space + 天花板 + 清空地板"6 段，等于毁画面（提示词 1434 → 1904 字符）。
派生值本身会错，所以"派生"只能当建议，"要不要用"必须有人看一眼。

### 三、真机验收抓到的第二个反例：光向锁跟场景自带照明抢主光

P48 病房（interior / night / 侧光，4 镜支撑）采用后 2001 → 2140 字符，多出 3 段侧光描述
（`single dominant key light from the side` / `falloff across the space` / `shadows falling away from the camera`），
重出资产图对比（旧 = v1，新 = 采用后）：

- 旧图：左近景病床 + 走廊向纵深，画面整体均匀，看不出主光。
- 新图：构图翻成正对（机器重排，属正常随机性），天花板灯盘**亮且抢眼**，床/柜下方是软阴影，
  画面读起来是"顶灯盘照明"，不是"单一侧向主光"——加的 3 段被内置光源压住了。

结论：`shots.light` 描述的是**镜头光位**，不一定是**场景设计图里的环境光**。房间里自带
顶灯盘/吊灯/灯管时，补"侧光"是互相打架的两句话。所以新增 `_FIXTURE_WORDS` 词表
（ceiling panel / panel light / light fixture / fluorescent / chandelier / 顶灯 / 吊灯 / 灯盘 / 日光灯…）：
命中则**采用时只写 `space_lock`，不写 `light_lock`**，并在返回里回 `notes` 说明原因；
面板判定列显示「⚠ 自带照明」，顶部统计写"自带照明 N（采用时不写光向锁）"。

这条守卫是在看到图之后才补的，所以 P48 病房的采用已**撤销**（提示词逐字回到 2001 字符），
改成只记录；那张"采用后"的图留在版本历史里当证据（资产页可切回 v1，未删除任何版本）。

### 四、代码落点

| 文件 | 改动 |
|---|---|
| `backend/app/services/asset_slots.py`（新） | `SCENE_DERIVED_KEYS`、`parse_light()`（方向/色温/对比度词表）、`guess_space_type()`、`derive_scene()`（众数/冲突/一致性/自带照明）、`preview()`（只读）、`apply_scene(adopt=, revert=)`（写回 + 重算 `base_prompt` + 回 `changed`/`added`/`notes`） |
| `backend/app/style_presets.py` | `assemble_scene_prompt()` 新增 `space_lock` / `light_lock` 两处分支；`_IN_DOOR` 关键词猜测原位保留当兜底 |
| `backend/app/api.py` | `GET /api/projects/{pid}/asset-slots`、`POST /api/scenes/{sid}/asset-slots`（`SceneSlotsBody(adopt, revert)`） |
| `frontend/src/App.jsx` | 资产库页新增「🧭 场景结构槽位」按钮 + `SceneSlotsModal`（场景/室内外/时段/光向/支撑/判定/操作[采用·只记录·撤销]，操作后回显新增段） |

### 五、自检与 P48 实测

`backend/data/_probe_slots429r.py` **13/13 PASS**：

| 条 | 断言 | 结果 |
|---|---|---|
| A | 内 2 外 1、日夜混、光向混 → 三键全空、conflicts ≥2（冲突不硬凑） | PASS |
| B | 全内全夜逆光 → interior/night/逆光，support=3，sources 写来源 | PASS |
| C | 只记录：写派生值、无 lock、`base_prompt` 不变 | PASS |
| D | 采用：写 lock、提示词变化、`added` 非空 | PASS |
| E | 撤销：派生键与 lock 全摘、提示词逐字回原样 | PASS |
| F | 无 lock 不补天花板 / 有 lock 才补（1301 → 1632 字符） | PASS |
| G | 真库 P48：病房 interior/night/侧光(support 4)、宗门外院 exterior/day | PASS |
| H | 真库 P47：3 个场景全未写 lock（本轮不动 P47） | PASS |
| I | 外景采用不制造噪音（added=[]，结构值与原关键词判断等价） | PASS |
| J | 自带照明：采用只写 `space_lock`、不写 `light_lock`、回 notes | PASS |

P48 四个场景现状（全部只记录）：病房 interior/night/侧光（⚠自带照明）、虚空界面 interior/night/侧光
（关键词猜错：space 是 "Abstract Data Void Interface"，采用会补天花板 → 应人工否决）、
宗门外院与宗门训练场边缘 exterior/day（采用后提示词零变化）。

**两次探针自身的假失败留档**：① 临时场景是直接 `insert` 的，`base_prompt` 为空串，拿空串当基线会把
"第一次组装"误判成"提示词被改" → 改成先按现状真组一遍再快照；② 临时场景插了 `light` 槽之后
`assemble_scene_prompt` 会把 `ceiling panel lights` 写进 `base_prompt`，于是自带照明判定为真——
这是设计如此（画面上真有灯），不是 bug。

### 六、已知缺口

- `props.usage` / `characters.persona` **没有可信派生源**，本轮不做。可选路线：改"规则建议器 + 人工一键写回"
  （与场景同款），但建议源得先有——现在连自由文本里的"怎么用"都要靠猜，先记为缺口不动。
- 采用后没有做"整集重出"验证（只重出了一张病房场景图）：P48 目前 2 张首帧、0 条视频，重出成本低但没必要在文本层还没定稿时烧卡。

## 2027-01-02 pika6 两档从候选摘掉 + 余量不足先说清"会慢 50%+"（#429q）

第 4 项收尾。口径在 #429p 之后由用户改写为两句：**① pika 两档从候选里摘掉；② 余量不足时警告慢 50%+**。
（原计划的"把 pika6 三档接进 `shot_service` 正式选档"随 #429p 的判废结论作废。）

### 一、摘档：五张表一起摘，权重一个不删

`vid_h3_pika6` / `vid_h3_pika6_r2va` 从以下五处摘除：

| 位置 | 原来 | 现在 |
|---|---|---|
| `models.yaml` | 两条档位登记 | 注释块（判废依据 + "权重/工作流仍在盘上"） |
| `VIDEO_WF_BY_MODEL` | `video_h3_pika6.json` / `video_h3_i2v.json` | 注释说明 |
| `_R2V_FAMILY` | 含 `vid_h3_pika6_r2va` | 只剩 r2v / ref2va / lora4 / w6a8 |
| `_R2V_TPL` | 映射 `video_h3_pika6_ref2va.json` | 注释说明 |
| `_EST`（耗时文案） | 两条 pika 说明 | 删除 |

**不删的东西**：`video_h3_pika6.json`、`video_h3_pika6_ref2va.json`、`pika_h3_flex_fl2va_v1_bf16.safetensors`
全部留在盘上——#429p 只证明了"768×1344 正式参数下坏"，没做单变量拆解（换回 res_multistep / 换 turbo LoRA /
去 ManualSigmas 各一条），将来满分辨率或换 sigma 链还有复用可能。`ManualSigmas` 的步数记账分支同理保留
（现在没档位走它，但 sidecar 记账与区间重拍复现依赖它）。

### 二、老请求回落，不报 400

判废档有两种历史来源：前端缓存的下拉值、手工脚本 / 摘除前提交的旧任务参数。这两种都可能带着
`vid_h3_pika6*`，而键已经不在任何映射表里——`pick_model` 会抛"档位不存在"，`VIDEO_WF_BY_MODEL.get(...)`
会悄悄回落到 `VIDEO_WF`（Wan2.1 模板），两种都是难查的现场。

新增 `REMOVED_VIDEO_MODELS` / `REMOVED_VIDEO_REASON` / `resolve_video_model(key) -> (key, note)`，三处消费：

1. `api.py` 的 `gen_shot_video_api`：命中 → 换 `default_video_model()`，任务参数里记 `model_note`，
   响应体回 `note`；前端 `regenVideo` 优先显示这条 note。
2. `shot_service.generate_shot_video`：队列里躺着的旧任务（`params.model_key` 还是 pika6）在选档后统一换默认档，日志留痕。
3. `shot_service.extend_shot_video`：续写路径同一处兜底。

**为什么不对这两档报 400**：`broken: true` 的 400 是给"档还在注册表、只是实测坏了"（`vid_h3_ref2va_w6a8`）
用的，用户能在下拉里看到它、需要知道为什么不能用；而 pika6 两档已从注册表消失，用户根本没得选，
400 只会变成一句看不懂的报错。两者语义不同，行为也就该不同。

### 三、余量告警：标称耗时只在空载时成立

#429p 的代价重估：同档 turbo，凌晨 124 帧 427.6s（采样期最低 `vram_free` 0.86G）vs 上午 56 帧 290.1s
（最低 0.37G），**按帧算慢 53%**。所以"2–4 分钟/条"这种标称值在余量被桌面/后台吃掉后直接失真。

新增 `VRAM_TIGHT_GB = 0.5` / `VRAM_TIGHT_RATIO = 1.5` / `vram_cost_warning(free_gb, label)`，两处消费：

- **任务进度文案**：出片前读一次 `/system_stats`，余量 <0.5G 时把告警挂到"推理中/采样 n/N"后面
  （读失败只记 info、不影响出片）。
- **`GET /api/system`**：`comfyui.vram_tight` / `comfyui.vram_warn`（口径只在 shot_service 一处，
  前端不抄阈值），顶栏显示"⚠ 余量不足，会慢 50%+"，hover 给出完整说明（含当前余量与"关掉占显存的程序能明显提速"）。

实测当前机器 `vram_free 0.84G` → `vram_tight: false`、`vram_warn: ""`（正确不告警）；真正触发要到出片阶段
（#429p 实测采样期会掉到 0.37G），这条是"按设计会亮"而非"已看到亮"，记录在此不算已验证。

### 四、一次自己造的破坏（值得留档）

插入新常量块时，`Edit` 的替换目标把
`REF_VIDEO_MODELS = ("vid_h3_ref2va", "vid_h3_turbo", "vid_h3_turbo8", "vid_wan22_flf_q4")` **整行覆盖掉了**——
新块末尾是两个空行，常量凭空消失。全文件有 6 处引用它（`api.py` 4 处、`shot_service` 2 处），后端 import
即 `NameError`，而且这种错误**不会**被"只跑单个函数"的自检发现。

修法：补回常量，并把"常量还在"写成自检的一条（C 条查元组内容、K 条查 `app.api` 能否 import）。

### 五、第二个坑：只在"真提交一个已摘除档"时才炸的 `NameError`

回落分支里写了 `logger.warning(...)`，而 `api.py` **原本一行 logging 都没有**（整个文件没有
`import logging`、没有模块级 logger）。语法检查过、`import app.api` 过、11 条自检全过——
因为 Python 的名字解析发生在运行时，只有真的走这条分支才 `NameError: name 'logger' is not defined`。

是端到端 POST 抓到的：`POST /api/shots/558/video {"model_key":"vid_h3_pika6_r2va"}` → 500。
修法是给 `api.py` 补 `import logging` + `logger = logging.getLogger("drama.api")`，
并把"`api.logger` 存在"加成自检 L 条（**12/12 PASS**）。

**端到端证据**（同一个请求，修好后）：响应 `note` 原样带回
「Pika Flex 6 步 × ref2va 已从候选里摘除（实测出片损坏…），本次改用 vid_h3_turbo」；
任务 380 的 `params_json` 里 `model_key` 已是 `vid_h3_turbo`、`model_note` 记着换档原因；
后端日志一行 `[#429p] 视频档 vid_h3_pika6_r2va 已摘除，回落 vid_h3_turbo`。
故意挑 s558（片头集数卡）做这条测试——它在选档后立刻以"集数卡不做视频生成"快速失败，
**不占卡、不烧显存**，跑完把这条测试任务删掉，不留脏记录。

### 六、自检清单（`backend/data/_probe_429q.py`，12 条）

| 条 | 断言 | 结果 |
|---|---|---|
| A | `models.yaml` 无 pika6 两档（26 档） | PASS |
| B | `VIDEO_WF_BY_MODEL` 无两档 | PASS |
| C | `REF_VIDEO_MODELS` 原样 4 档、首项 ref2va | PASS |
| D | `_R2V_FAMILY` 无 pika6_r2va | PASS |
| E | `_R2V_TPL` 不再映射 pika6 模板 | PASS |
| F | `resolve_video_model` 空/已摘除/正常 三态 | PASS |
| G | `vram_cost_warning`：None 静默、0.49 告警含"50%"、0.5 静默 | PASS |
| H | 默认档仍是 `vid_h3_turbo` | PASS |
| I | 面板下拉 video 13 档 / ref_video 4 档，都不含两档 | PASS |
| J | `_EST` 段内无 pika 文案 | PASS |
| K | `app.api` 可 import（`REF_VIDEO_MODELS` 存在） | PASS |
| L | `api.logger` 存在（回落分支不是裸名） | PASS |

（J 条第一次跑是 FAIL，原因是我把删档说明写进了 `_EST` 字典内部、注释里有 "pika6" 三个字——
注释挪到字典上方即过。这类"自检比代码更严"的假失败留着，说明断言是真在扫文本。）

## 2027-01-02 整机显卡锁：把"GPU 串行"从结论变成跨进程的硬约束（#429m）

### 一、先纠正上一轮的一个说法

上一轮写的是"GPU 串行锁只是结论、没实现"。这不准确：进程内**本来就有两道锁**——

- `scheduler/queue.py` 的 `_heavy_lock` + `_GPU_TYPES` 白名单（`run_task` 里"只升不降"，覆盖逐镜并发漏传 heavy 的情况）；
- `adapters/comfyui_adapter.py` 的 `_GATES`/`run()` 进程级闸门（兜住"绕过队列直接调 adapter"的路径）。

真正没盖住的是**跨进程**那一层，而本轮三次把 ComfyUI 打崩/造成假失败的事故恰好全在后端进程之外：
手工探针与后端任务同时提交（362 帧 OOM 那次）、qwen4 并行、以及多个残留探针互相
`POST /queue {"clear": true}` 把对方任务清掉（"任务跑着跑着消失"）。

### 二、锁文件怎么设计（`backend/app/scheduler/gpu_lockfile.py`）

- 锁文件 `backend/data/_gpu.lock`，内容 `{token, pid, label, kind, since, hb}`——出问题时人能直接看懂是谁占着。
- `os.O_CREAT|O_EXCL` 原子建，抢不到就等；`HEARTBEAT_S=20` 刷 `hb`，`STALE_S=90` 未刷新即认为持锁方已死、**允许接管**（不会把整机永久锁死）。
- 坏文件（半写/非 JSON/字段缺失）一律按残留处理，不阻断后续。
- 两套入口：异步 `hold()`（后端用）+ 同步 `hold_sync()`（带线程心跳，手工脚本用），各自有重入计数 `_OWN`/`_OWN_S`——**内层退出不能把外层的锁一起放掉**（自检 H2 正好抓住过这个 bug）。
- `GpuBusy` 文案带 pid、label、已等秒数，并直接给出处置办法（等它跑完点「继续」/ 确认死了就删 `_gpu.lock`）。

### 三、接进去的五个位置

1. `ComfyUIAdapter.run()`：在进程内闸门**之内**再包 `async with _xproc_gpu(...)`，`GpuBusy → ComfyUIError`（队列会标 interrupted、可「继续」）。
2. `queue.gpu_queue_status()`：新增 `external`（别的进程持锁时面板可见，`busy` 也为真）。
3. `settings.DEFAULTS["server"]["gpu_lock_wait_s"] = 300`。
4. 前端：队列一行优先显示"被外部进程占着（pid · label · 已 N 秒）"；队列说明补一段整机锁解释；任务队列 tab 新增「外部进程占卡时等多久（秒）」输入框（0–7200，0 = 不等直接失败）。
5. 探针 `backend/data/_ab429k_video.py` 的 `run` 分支包进 `hold_sync(..., wait_s=600)`，抢不到就 `SystemExit("显卡被占：…")`。

### 四、自检 22 条，以及两个比代码更值钱的坑

`backend/data/_probe_lock429m.py`：A~L 共 22 条断言，**22/22 PASS**。

**坑 1：白名单漏一个键，面板会静默说谎。** `settings.save()` 对 `_ALLOWED` 之外的键是**静默丢弃**，
`PUT /api/settings` 照样返 200 —— 我在面板上填 6，接口回 `{"ok":true}`，yaml 里却一直是 300，
锁的等待时间根本改不动。补进 `_ALLOWED["server"]` 后正常，并在 `api.py` 加了 0–7200 的范围校验
（负值会让 `now-t0 >= wait_s` 立刻成立，表现成"一提交就报显卡被占"）。自检也因此从"只查 DEFAULTS
有没有这个键"升级为"查白名单 + 真做一次 save 往返"（I2/I3）。

**坑 2：测试写错会反过来冤枉代码。** 我先后三次手工验证"外部进程持锁时 adapter 必须被挡住"，
三次都"失败"（90.7s / 108.6s / 58.4s 后一路提交到 ComfyUI，拿到 `400 Prompt has no outputs`），
一度判定"锁没生效"。真实原因是**假持锁进程先退出了**：锁自然空出来，适配器随后合法拿到锁、
继续去提交，于是看到的是 ComfyUI 的报错而不是锁的报错。把持锁时间拉长到远超等待上限后一次就过：
`wait=6 → 6.0s 抛错`，文案含 pid 与 label。这条已经固化成自检 L1–L3（起真子进程持锁 40s，
适配器侧把 wait 临时压到 3s，要求 1.5~12s 内抛 `ComfyUIError`）。

## 2027-01-02 视频三档抽样画质/一致性验收：pika6 两档判废、"换装"是提示词写歪（#429p）

第 5 项。把 #429k4 那五条成片逐条抽帧（5%/25%/50%/75%/95% + 每 10 帧阶梯），先看"能不能用"。

**结论**：turbo 4 步画质最好（清晰度 236.6）、ref2va 可用但更软（94.4）、**pika6（30.2）与
pika6_ref2va（11.1，47% 冻帧）判废**——整段颜色反转 + 高频噪点，第 90 帧后退化成色块，
与 #383 当时的"抽帧判废"一致；纯 r2v 25 步画面稳但几乎不动（帧间差 1.67）、参考图不贴人
（青袍参考→白衣背影），只适合极少量关键镜。

**一致性要改判据**：上一轮提示词写的是"悬崖黄昏的白衣剑客"，首帧却是"室内青袍角色"，两者不是一个镜头；
成片第 30~40 帧的溶解式硬切就是模型**照提示词走**的结果。受控补证（同首帧、turbo 4 步、49 帧、
提示词改成同镜头）56 帧里人/衣/靴/背景全程一致，首末帧差异 5.88、躯干色 R 114.1→111.1。
所以 H3 fl2va 的一致性不是"守住首帧"，是"服从提示词"——以后评一致性必须用同镜头提示词。

**代价重估**：同档 turbo，凌晨 124 帧 427.6s（每帧 3.4s），今天上午 56 帧 290.1s（每帧 5.2s，慢 53%），
差别来自显存余量（`free_min` 0.86G → 0.37G）。按帧估时的公式应带上余量，否则排期会低估。

**对第 4 项的表态**：pika 两档不进 `shot_service` 正式选档（维持 broken），默认档固定 turbo；
第 4 项真正的增量是"把 pika 摘掉 + 余量不足时警告慢 50%+"，而不是"接三档"。
详见 `docs/acc429p_video_tiers_acceptance.md`，对照图 `docs/img/_acc429n/`。

## 2027-01-02 qwen4 自动分层≈不干活：qwen4 并行的真因（#429n）

补的是第 9 项：上一轮只记了"turbo + qwen4 并行把 ComfyUI 打崩"，没有 qwen4 自己的吞吐数字。
这一轮把基线和病理都测了出来，结论要改判。

| 形态 | 首 token | 吞吐 | 卡上驻留 |
|---|---|---|---|
| `qwen4:35b-a3b-iq2xs` 默认**自动分层** | **6 分钟以上不出** | 基本 0 | `size_vram=5.70G` / `size=22.62G` |
| 同上，`num_gpu=0` 纯 CPU | 7.0s（含 load 5.7s） | **12.49 tok/s** | 0.0G |
| 历史（2026-12-28，`num_gpu=0 / num_ctx=8192`） | — | **14.39 tok/s**（长 JSON 540 token / 51.74s）、散文 14.78、prefill 66.25 | 0.0G |

读法：

- **自动分层把 5.7G 放上 8G 卡、其余 16.9G 留内存，结果几乎不出字**，同时 `llama-server` 单核跑满
  （28 分钟吃掉 1128s CPU）。所以上次"qwen4 并行把 ComfyUI 打崩"不该归因为"它太贪显存"，
  而是"**它把显存占了却不干活**"——对 ComfyUI 来说是最坏的一种邻居。
- **装不下的模型钉 `num_gpu=0` 是正确的**：12~14 tok/s 虽然慢，但显存占用为 0，可以和出图完全错开，
  也不会把 ComfyUI 挤崩。`server.ollama_num_gpu` 这个设置本来就是干这个的，**但目前仍需手工填**
  （"体积超过显存就自动钉 0"是代码改动，尚未实现）。
- **Ollama 会留下"僵尸生成"**：kill 掉客户端不会停止 `llama-server` 里的生成，后续请求全排在它后面，
  表现为"永远没有首 token"。`POST /api/generate {"model":M,"keep_alive":0}` 可强制卸载清槽
  （与 adapter 里的 `_reset_runner` 同一手法）。测吞吐前必须先做这一步，否则数字全是假的。
- 注意当前 `settings.yaml` 里 `ollama_num_gpu: '0'` 是测 qwen4 时钉下的；日常用 `gemma4:e4b`
  想让 LLM 回 GPU 就把它清空。

## 2027-01-02 默认档位改 headroom 0.5 + 四条没测过的场景实测（#429k4）


上一轮（#429k3）的结论是"视频链路留 0.5G 是净收益"（ref2va −7%、余量 2.9 倍、并行 LLM +55%），
但落地时默认档位还停在 `auto`，因为单图要多付 9%。这一轮把默认改成 `headroom 0.5`，并把当时
写进"未测"的四条场景真跑了一遍：362 帧长镜、纯 r2v（25 步）、pika6 家族、22.8G 的 qwen4 并行。

### 一、默认档位：auto → headroom 0.5

三处必须同改（少一处就会"面板显示 headroom、进程还是 auto"）：
`adapters/comfy_vram_profile.py:DEFAULT_PROFILE`、`settings.py:DEFAULTS["server"]["comfy_vram_profile"]`、
前端 `App.jsx` 两处 `|| 'auto'` 兜底。探针新增 **G6** 把"模块默认值 = 设置默认值 = headroom"钉住，
并把 C1/E1 从写死 `auto` 改成跟随默认档（未知档位回落到默认档，不是写死 auto）。

依据是本机产出结构：主要产出是视频（turbo 持平、ref2va 快 7%），代价只有单图约 +9%，而"留出
0.5G"是这张 8G 卡唯一能和本地 LLM 共存的姿势。

### 二、四条场景实测（768×1344 / 124 帧 / seed 20270102，headroom 0.5）

| 场景 | 结果 | 耗时 | 采样期最低空闲 |
|---|---|---|---|
| H3 turbo 4 步（上一轮基准） | ✅ | 427.6s | 0.86G |
| H3 ref2va 4 步（上一轮基准） | ✅ | 408.1s | 0.89G |
| pika6（i2v + pika LoRA，6 步 lcm） | ✅ | **558.4s** | **1.28G** |
| pika6_ref2va（ref2va + pika LoRA，6 步 lcm） | ✅ | **516.0s** | **0.63G** |
| H3 turbo **362 帧（15s）** | ❌ `CUDA error: out of memory`，ComfyUI 被杀 | 崩在采样早期 | 崩前 0.52G |
| `vid_h3_r2v` **纯 r2v 25 步** | ✅ | **1841.7s（30.7 分钟）** | **0.90G** |
| turbo + **qwen4:35b-a3b-iq2xs** 并行 | ❌ ComfyUI 被打崩重拉 | 视频未跑完 | — |

读法（这几条比数字本身重要）：

- **"6 步"不等于"更快"**：pika6 家族 6 步比 turbo 4 步慢 20~30%（558/516s vs 428/408s）。
  LoRA 要在 int8 底模上做在线融合，每步开销更大——省下的是步数，不是时间。
- **纯 r2v 25 步能跑，但一镜 30.7 分钟**（1841.7s，4 步 turbo 的 4.3 倍）。它不靠 4 步蒸馏
  LoRA，每步都要走满，代价是按步数线性涨。**这条档适合"参考图定人、不锁首帧"的少量关键镜，
  不适合整集铺量**——一集 20 镜就是 10 小时。
- **pika6_ref2va 的余量最薄（0.63G）**：参考图编码 + 参考生视频把峰值再往下压了约 0.65G，
  离这条链路的 OOM 线只剩 0.6G。要在这条路上加任何东西（更高分辨率、更长帧数、后台并行
  LLM），先看这个数字。
- **362 帧长镜在本机不成立**：latent 按帧数线性涨，8G 卡装不下，直接 OOM 把 ComfyUI 打崩
  （supervisor 重拉，期间所有出图任务停摆）。要做 15s 长镜只有"分段生成再拼"一条路，
  那是功能改动，不在这一轮范围。
- **22.8G 的 qwen4 是走 CPU 层的**：`/api/ps` 显示它只把 6.12G 放上卡、其余 16.7G 留内存，
  所以它不是"温柔地少抢一点显存"，而是"把显存抢光、还要吃 CPU"——并行期间 ComfyUI 同样被
  打崩重拉（与上一轮 gemma4 同现象）。结论不变：**GPU 串行锁是前提，不是优化**。

### 三、探针踩到的三个坑（都修了，否则这些数字根本拿不到）

1. **`_note` 键会让提交 500**：`video_h3_pika6_ref2va.json` 顶部带一个说明字符串，ComfyUI 的
   `on_prompt_handler` 会对每个 value 调 `.get()`，撞上 str 就 `AttributeError` →
   `500 Server got itself in trouble`。提交前 `g.pop("_note", None)`。
2. **冷启动期的"假跑"**：`/system_stats` 在自定义节点还没加载完时就应答，这时提交的 prompt
   会被吞掉——队列空、history 空、显存全程空闲，看起来像"跑完了但没数字"。就绪判据改成
   `/object_info` 里能查到 H3 两个核心节点，提交后再确认 **60s 内进了队列**。
3. **探针会静默消失**：20 分钟以上的任务里，采样循环每 0.4s 新建一个 httpx Client（一次
   2000~4000 次握手），进程会以 `-1073741819`（访问冲突）退出，一行输出都不留。改成全程复用
   一条连接、采样放宽到 1s，并且**边跑边落盘**（`.part.json`）、native 崩溃栈写
   `_ab429k_video_crash.log`。另新增 `_watch_pid.py`：直接盯一个已提交的 `prompt_id`
   采样落盘，比整条重跑的代价低一个数量级。
4. 另外清掉了残留探针进程：多个探针同时在跑时会互相 `POST /queue {"clear": true}`，
   把对方正在跑的任务清掉——"任务跑着跑着消失"的那几次就是这么来的。

### 四、回归

`_probe_vram429k.py` **34/34 PASS**（含新增 G6）。

## 2027-01-02 运镜建议器：`camera_move2` 从死字段变成点一下就能用（#429l）

`camera_move2`（组合运镜第二段）是 #429j 开的位：用户给的《剧本转分镜 AI 指令》允许
"单镜运镜组合 ≤2 种"，而 `camera_move` 是单值，程序原先没有表达两段的能力。位开好了、
校验通了、渲染通了，**但模型两轮实拆 26 镜一次都没填**，规则在 prompt 里写了两遍也没用。

### 一、为什么不用模型，也不硬派生

按既定口径（新增字段模型不填就别继续加 prompt 要求），本该改"从稳定字段确定性派生"。
这里逐条查过，**没有可信派生源**：

| 候选派生源 | 为什么不行 |
|---|---|
| `camera_move` | 单值本身，推不出"第二段该往哪走" |
| `framing_start/end` | 只说明景别在变，不说明第二段是升还是摇 |
| `blocking`/`character_path` | 空间位置与轨迹，与镜头运动不是一一对应 |
| `shot_size` + `beat` | 只能定"要不要动"，定不了"动几次、动哪个轴" |

硬凑的产物会直接进 `video_prompt`，等于往成片里塞臆造的运动。所以这条缺口改成
**人在镜头上点一下**——`⚡建议` 按钮，纯规则、零 LLM、毫秒级。

### 二、规则的核心：一镜两段能不能成立，看的是"轴"

把 35 种运镜按运动轴归类，两段必须走**不同的轴**：

- Z 纵深：推/拉/仰拍推进/低位前冲/由远到近/快速拉远/背后跟拍
- X 横向：移/侧向平移/追随平移/横向甩移
- Y 垂直：升/降/俯冲/俯仰
- R 绕轴：环绕/双人环绕/环绕升空/旋转/斜移
- A 机身转向：摇/甩镜
- 独占（`*`，不与任何东西叠加）：变焦眩晕/遮挡/穿梭/POV/分离到同框/多维运动/静止特写/固定/手持/抖动/呼吸
- 不占轴（机位关系，可挂一段运动）：越肩/对角站位

于是 `推+升` 合法（靠近的同时抬高机位），`推+拉` 判非法（同轴自我抵消，正是图里禁止的
"乱晃"），`静止特写+推` 判非法（自相矛盾），`越肩+推` 合法（越肩缓推是标准打法）。
这条判据同时给 `conflicts()` 用：用户在界面上手选了两段相克的，保存时会被告知原因。

### 三、语境 → 主运镜（在 `camera_library.recommend` 之上补四类）

沿用原口径（对话/人数/拍点/景别），补上它没覆盖的：

1. **空镜必须排在"建置"之前**：没有主体就没有"拉进视觉中心"，空镜硬用「由远到近」
   等于往画里推空气——P47 现场的空镜推进就是这么来的。外景给俯冲、内景给横移。
2. **动作镜排在"推断出的建置"之前**：一场戏第一镜就是打斗时，先交代环境会把冲击力拖没。
   但拆解显式标了 `task=establish` 的仍以建置为准（那是作者意图）。
3. **卡片镜**（片头集数卡/片尾「未完待续」）：按设计就是静止的，不给运镜、不给第二段。
4. **时长闸门**：≤2s 只给固定/静止特写；第二段要求 ≥4s，且要么景别有变化（起落幅不同）、
   要么 ≥5s、要么是关系镜——否则"为凑组合而凑"，每段不到 1.5 秒观众根本看不出来。

### 四、第二段的三个硬规矩

- 只在 `COMBO_PREF`（人工按运镜语义排的优先序列）里挑，且必须过轴校验；
- 若两段合起来正好是库里现成的值（`环绕+升 → 环绕升空`、`升+旋转 → 升降旋转`），
  直接建议那个单值——英文向量现成、审计也不会重复计数；
- 主运镜是独占值时一律不给第二段。

### 五、分布纠偏：让"点一下"能把整集拉回来

P47 三集与 P48 ep1 的运镜 **100% 落在「基础」组**，「关系」组 15 种一次没用过。
建议器如果只按单镜语境选，会把这个病继续固化。所以它读整集已用分布：
基础组占比 ≥55% 时，在同样合规的候选里优先换关系组——双人台词换越肩、单人台词换静止特写、
双人无台词换对角站位，并在由头里写明"整集基础运镜已占 X%"。

### 六、接口、耗时与验收

- 后端：`backend/app/services/camera_suggest.py`（新增，纯规则）
- 接口：`GET /api/shots/{sid}/camera-suggest?alt=N&apply=1`
  - `alt=0` 出推荐，`1..n` 换备选；`apply=1` 直接写回 `camera_move`/`camera_move2`/`camera_speed`，
    按位移型运镜重算 `needs_end_frame`，再零 LLM 重算提示词
- 前端：镜头卡运镜行加 `⚡建议` 按钮（连点=换备选），旁边灰字显示建议值与备选进度，
  hover 看完整由头

**"点一下"必须是秒级，所以顺手砍了重算范围**：`apply` 原本调整集重算，
P48（26 镜）实测 **33.1s** —— 一个按钮转半分钟，等于没人会用。两处改动：

1. `reassemble_episode_prompts()` 新增 `only_shot_id`：只重算本镜，走同一套 render。
   实测单镜 **7.8s** vs 整集 24.1s，且该镜 `video_prompt` 与整集重算**逐字一致**（2431 字符，探针 H1）；
2. `noop`（当前值就是建议值）时直接跳过重算：片头集数卡这种"建议固定、本来就是固定"的情况
   从 33s 变成 **0.0s** 返回。

实测 HTTP 写回一次 **9.4s**（含单镜重算），比原来的 33s 快 3.5 倍。

- 探针：`backend/data/_probe_cam429l.py` —— A（运动轴 9 条）/ B（语境 9 条）/ C（卡片镜）/
  D（第二段 5 条）/ E（分布纠偏 3 条）/ F（结构 8 条）/ G（HTTP 端到端：noop 秒回、真写回、
  耗时、还原不污染）/ H（单镜与整集逐字一致 + 耗时对比），**42/42 PASS**
- 回归：`_probe_cam429j2/j3/j4/j5.py` 与 `_probe_vram429k.py` 全绿；前端 `npm run build` 通过


## 2027-01-02 视频链路与真并行实测：headroom 在 H3/ref2va 上是净收益（#429k3）

上一轮（#429k2）只量了 SDXL 单图，结论是"0.5G 有效、1.5G 过头"。结论不能直接搬到视频：
H3 要同时驻留 int8 底模 + 32B 文本编码器 + 视频 VAE + 音频 VAE，latent 还按帧数线性涨。
所以这一轮补两块：**视频链路（H3 turbo / ref2va）** 和 **与 Ollama 真并行**。

### 一、先看清差别有多大：视频链路本来就没余量

同一台 8G 卡、同口径热态（warm）：

| 链路 | 平均空闲显存 | 最低空闲显存 |
|---|---|---|
| SDXL 单图 832×1216 / 20 步 | 2.70G | 0.67G |
| H3 turbo 768×1344 / 124 帧 / 4 步 | **0.74G** | **0.41G** |

单图跑完还剩 2.7G，视频全程只剩 0.74G——**视频链路本来就在换页**。这决定了 headroom 的
性质完全不同：单图留余量是把"本来能整体驻留"的模型挤出去（所以 1.5G 变慢 35%）；视频
已经回不去了，多留 0.5G 只改变换页的深度，不改变"要换页"这个事实。

### 二、视频 A/B 结果（`backend/data/_ab429k_video.py`）

模板用仓库里真实在跑的两套：`video_h3_turbo.json`（i2v + 4 步蒸馏）与
`video_h3_ref2va_guide_lora4.json`（参考图 + AddGuide 锁首帧 + 4 步 LoRA）。首帧用 P47 已审的
`p47_s9_first_00014_handlock.png`（768×1344，正好匹配档位尺寸），124 帧、seed 固定，
每 0.4s 采一次 `/system_stats`。

| 链路 | 档位 | 耗时 | 采样期最低空闲 | 采样期平均空闲 |
|---|---|---|---|---|
| turbo | auto（冷） | 421.8s | 0.52G | 0.92G |
| turbo | auto（热） | 418.8s | 0.41G | 0.74G |
| turbo | headroom 0.5（冷） | 420.6s | 1.10G | 1.32G |
| turbo | headroom 0.5（热） | 427.6s | 0.86G | 1.32G |
| ref2va | auto | 440.3s | 0.31G | 0.64G |
| ref2va | headroom 0.5 | **408.1s（−7%）** | **0.89G（+0.58G）** | 1.19G |

两条结论：

1. **turbo 上基本免费**：420.6/427.6 对 421.8/418.8，落在冷热噪声里（±2%），但余量
   0.41→0.86G、平均 0.74→1.32G。
2. **ref2va 上不只是免费，是更快**：440.3→408.1s（−7%），最低空闲 0.31→0.89G（2.9 倍）。
   原因不玄：auto 档下只剩 0.31G 缓冲，ComfyUI 要和驱动/系统抢那点空间，换页更碎；
   给它 0.5G 台阶后换页更整块。**视频链路上"留余量"和"更快"不冲突，这是与单图相反的结论。**

### 三、与 Ollama 真并行：两档都被踩到 0.1G，但 headroom 明显更好

并行是**违规场景**——程序正常靠 GPU 串行锁 + `_comfy_yield` 躲开它。测它是因为它能把
"余量到底够不够给 LLM"量成数字：视频开跑后 1.5s 强起一个 `gemma4:e4b` 请求（400 token）。

| 场景 | 视频耗时 | 最低空闲 | LLM 吞吐 |
|---|---|---|---|
| auto 单独 | 418.8s | 0.41G | — |
| **auto + LLM 并行** | 583.0s（+39%） | **0.14G** | 9.82 tok/s |
| headroom 0.5 单独 | 427.6s | 0.86G | — |
| **headroom 0.5 + LLM 并行** | 571.2s（+34%） | **0.11G** | **15.22 tok/s（+55%）** |

LLM 基线（同 prompt / 同 num_predict / 客户端同口径）：空载首次 14.97 tok/s，**模型驻留后
54.96 tok/s**。也就是说并行时 LLM 只能以"每次都冷载"的速度跑——显存被 ComfyUI 占着，
它永远驻不进去，吞吐掉到 1/3.6。

**并行期间还真的崩过一次**：`_comfy_boot_err.log` 里
`[ERROR] !!! Exception during processing !!! CUDA error: out of memory`，ComfyUI 进程被
supervisor 重新拉起（冷启动 7~14 分钟，期间所有出图任务全停）。所以 GPU 串行锁 +
`_comfy_yield` 不是"锦上添花的优化"，是这台机器上能出片的前提。

### 四、结论与落地

- **默认档位仍是 `auto`**：单图上 headroom 0.5 要多花 9%，日常单跑图没有理由付。
- **主要跑视频、或要和 LLM 并行时，切 `headroom 0.5`**：turbo 持平、ref2va 快 7%，余量翻倍，
  并行时 LLM 吞吐高 55%。headroom 档的 `cost` 文案补上这组视频数字，别再只写"会更慢"。
- 数值仍是 0.5，不是 1.5：视频链路和单图都验证了"填得越大越糟"。

**没测的**：更长帧数（362 帧 / 15s）没测，只测了 124 帧；`vid_h3_r2v`（纯 r2v，无 AddGuide）
与 pika6 家族没测；并行只用了 `gemma4:e4b`，没试 22.8G 的 qwen4（它必然走 CPU 层，形态不同）。

## 2027-01-02 显存替代清单落地：ComfyUI 显存档位 + 选档前先腾显存（#429k）

来源是另一条对话给的《Drama Studio 本地链路显存不足｜量化 + Offload 配置清单》。
用户要求"分析与本程序的集成方法，将适用部分运用进来"。所以这一轮先做**逐条现状核查**，
只落真正缺的，并且把清单里照抄会出问题的两处改掉。

### 一、核查结果：清单里六成是程序早就做过的

| 清单条目 | 程序里的现状 | 结论 |
|---|---|---|
| 阶段卸载（每阶段清显存） | `comfy.free_memory()` 在 asset_service / shot_service / frame_qc 等 **25 处**调用 | 已有 |
| LLM 让出显存 | `ollama_adapter._comfy_yield()`：调 LLM 前先 `/free`，队列忙就等 | 已有 |
| 模型驻留时长 | `keep_alive="2m"`（原 30 分钟改成 2 分钟，正是为了不挤 ComfyUI） | 已有 |
| Ollama 上卡层数 | `server.ollama_num_gpu`（可填 0 走纯 CPU 兜底） | 已有 |
| 显存预检 + 自动降档 | `scheduler/vram.pick_model()`：读 registry 的 `vram_gb` 与 `/system_stats` 挑能放下的最高档 | 已有 |
| 串行排队，禁止 LLM 与出图并行 | GPU 串行锁 + `/queue` 忙闲判断 + `free_budget_gb()` | 已有 |
| vLLM KV cache offload / `--swap-space` | 本机没上 vLLM，Ollama 也没有这个开关 | 不适用 |
| Windows 页面文件调到 0.5~1 倍物理内存 | 这是系统设置，不该由程序改；且本机 64G 曾只剩 3.2G 可用，症结在占用不在分页 | 不做 |

### 二、清单里两处照抄会出问题（这是本轮最重要的发现）

清单给的 ComfyUI 三档是 `--gpu-memory-utilization 0.85` / `--lowvram` / `--novram --fast-disk`。
按本机 `D:\Comfy-Desktop\...\comfy\cli_args.py` 逐条核：

1. **`--gpu-memory-utilization` 在 ComfyUI 里根本不存在**（那是 vLLM / PyTorch 的参数）。
   追加它会让 ComfyUI 的 argparse 直接 `unrecognized arguments` 退出——**ComfyUI 再也起不来**。
2. **`--lowvram` 在本机是空操作**。本版本 ComfyUI 自带 DynamicVRAM 且默认开启，官方 help 原文：
   `--lowvram`: *"Doesn't do anything if dynamic vram is enabled."*
   `enables_dynamic_vram()` 也写死了 `not args.disable_dynamic_vram and not args.highvram
   and not args.gpu_only and not args.novram and not args.cpu`。
   照抄的结果是：面板显示"已开低显存档"，实际一个行为都不会变。

真正对 DynamicVRAM 有控制力的是 `--vram-headroom N`（额外保持 N GB 完全空闲，**且会把其他进程
的占用算进来**）、`--fast-disk`（权重走 NVMe）、以及 `--disable-dynamic-vram --lowvram`
这一组合（关掉 DynamicVRAM 之后 `--lowvram` 才生效）。

### 三、落地一：ComfyUI 显存档位（新文件 `adapters/comfy_vram_profile.py`）

四档，全部基于本机真实存在的参数：

| 档位 | 追加参数 | 什么时候用 | 代价 |
|---|---|---|---|
| `auto`（默认） | 无 | 交给 DynamicVRAM，本机现状 | 无 |
| `headroom` | `--vram-headroom N`（默认 1.5） | 出图时 Ollama/系统被挤卡死 | 留得越多，换页越多、单条越慢 |
| `disk` | `--fast-disk` | 系统内存也见底 | 全部换页走 NVMe，明显更慢 |
| `nodynamic` | `--disable-dynamic-vram --lowvram` | 怀疑 DynamicVRAM 调度异常时的对照档 | 回到老式估算加载，通常更慢 |

**参数自检**：`args_for()` 会读本机 `cli_args.py` 抽真实 flag 集合，不认识的跳过并写日志。
ComfyUI 升级改名/删参数时不会静默失效，也不会让 argparse 把进程打死——上面那两个坑正是这么防的。

接入点：`comfy_supervisor._launch_spec()`（它本来就是"每次拉起按 settings 现算参数"的唯一入口，
所以改档后点「重启 ComfyUI」即生效，不用重启后端）。

### 四、落地二：选档前先腾显存（修一个真实缺陷）

`pick_model()` 原来直接用 `comfy_free_vram_gb()` 的**当前**值判断装不装得下。问题是上一镜的模型
往往还驻留着，`vram_free` 偏小 → 系统替这一镜选了个更小/更差的模型降档跑，而实际上它放得下。

现在"装不下"时先调一次 `ensure_room()`：
1. 查 free，够就返回（**不乱动**，不打扰上一条）；
2. 不够且队列**空闲**才 `POST /free` 卸载，然后轮询到 `vram_free` 真的涨上来（最多 12s）；
3. 腾出来了 → 保住默认档，画质不掉；腾不出来 → 照旧降档，日志写明原因。

队列忙时**绝不卸载**（卸载会打断正在跑的工作流，收益是负的）。

`ensure_room()` 只腾空间、只报数字，**不判定任务该不该跑**。这是照用户 2026-11-29 的口径
——"低显存卡跑得久是正常的，不要按时间掐"——所以清单第五节那个"预估超了就拒绝任务"没有采纳，
改成"决定降不降档"。

### 五、落地三：让档位看得见

- `/api/settings` 新增 `comfy_vram` 快照：当前档、**实际会追加的参数**、本机支不支持
  `--vram-headroom`（`dynamic_vram` 字段）、四档的适用场景与代价。
- `effect_hint` 补两条：档位与 headroom 数值都是「需重启 ComfyUI 生效」。
- 前端「后台配置 → 服务与路径」加下拉 + 一行"当前档位实际会加的参数"。
  选项和说明**来自后端快照**，前端不写死——否则又会出现"面板说开了、实际参数本机没有"。

### 六、验收

- 探针 `backend/data/_probe_vram429k.py`：**23/23 PASS**。含两个反向断言——
  `--gpu-memory-utilization` 不在本机支持列表里（证明清单那条会炸）、
  `ensure_room` 在队列忙时 `unloads == 0`（证明不会抢在跑的活）。
- 真实环境：`/api/settings` 已返回 `comfy_vram` 快照，`dynamic_vram=true`，
  ComfyUI 实测 8.0GB 总 / 6.8GB 空闲。

### 七、A/B 实测：1.5G 是过头值，0.5G 才是那个点

用户要求"现在做这个 A/B"，把 `--vram-headroom` 的真实收益量出来。脚本
`backend/data/_ab429k_vram.py`（`run <label>` / `compare`）：最简 SDXL 文生图
（`CheckpointLoaderSimple` + 双 `CLIPTextEncode` + `EmptyLatentImage` + `KSampler` +
`VAEDecode` + `SaveImage`，无自定义节点），832×1216 / 20 步 / seed 20270102，
提交前后与采样期间每 0.4s 采一次 `/system_stats` 的 `vram_free`。

**先踩到一个必须说清的坑：cold 和 warm 差一倍。** auto 档在进程重启后的第一次执行是
**39.4s**，同一进程第二次只 **19.0s**——差的不是档位，是 CUDA 上下文、cuDNN 算法选择、
权重首次落盘这些一次性开销。所以每档都跑两次，只用 warm 下结论。

**warm 实测（8.0G 总显存）**

| 档位 | 单图耗时 | 采样期最低空闲 | 采样期平均空闲 |
|---|---|---|---|
| auto（不加参数） | 19.0s | 0.67G | 2.70G |
| `--vram-headroom 0.5` | 20.8s（+1.8s / +9%） | **1.07G（+0.40G / +60%）** | 2.80G |
| `--vram-headroom 1.5` | 25.6s（+6.6s / +35%） | 0.60G（**−0.07G**） | 2.97G |

三条结论：

1. **0.5G 真的在让路**：最低空闲从 0.67G 抬到 1.07G，代价只有 1.8s。这 1G 余量正是
   "Ollama 起来时不必把 ComfyUI 踩成 0.6G"的那点空间。
2. **1.5G 是净负收益**：单图慢 35%，而且最低空闲**反而更低**（0.60G）。原因不是噪声
   ——冷态（27.9s / 0.64G）和热态（25.6s / 0.60G）两次同向。8G 卡上留 1.5G 等于砍掉近
   20% 可用显存，SDXL 权重被挤出"能整体驻留"的临界点，只能靠频繁换页来回腾，
   换页过程中反而出现更深的低谷。**"留得越多越安全"是错的。**
3. **所以默认值从 1.5 改成 0.5**（`comfy_vram_profile.DEFAULT_HEADROOM_GB`、
   `settings.DEFAULTS["server"]["comfy_vram_headroom_gb"]`、前端输入框兜底值），
   headroom 档的 `cost` 文案直接写实测数字，不再写"留得越多越慢"这种模糊话。

档位本身仍默认 `auto`：0.5G 的 +9% 只在"要和 Ollama 并行、系统被挤卡死"时才值得付，
日常单跑没有理由付。A/B 结束后已把设置与 ComfyUI 进程都还原成 `auto`。

**没测的部分**（不写进结论）：视频链路（H3 / ref2va）峰值远高于 SDXL 单图，headroom
在那条链路上的收益未测；与 Ollama 真并行的实测也没做（这轮只隔离了档位变量）。

## 2027-01-02 覆盖率判据改分组口径 + 运镜检查前置到拆解（#429j4）

这一轮只做两件事：把「运镜覆盖率」从 35 种的分母里救出来（G1），把运镜检查从「拆完才报」
提前到拆解当场就能看见（G2）。

### 一、为什么旧的覆盖率判据必须换掉

旧判据是 `len(cnt) / 35 < 25%` 就报「拆解在偷懒」。它有两个毛病：

1. **分母不可达**。35 种里「高级」7 种是特定特效镜（变焦眩晕、穿梭、多维运动），
   「关系」14 种是大关系调度（越肩、双人对角、环绕升空），一集 20 来个叙事镜本来就用不满。
   按 25% 算要摸到 9 种，等于逼着人往画面里硬凑运动——而 #172 治的正是这个病。
2. **只报一个数字，不指方向**。9% 这个数字告诉不了你"该补什么"，只会让人在推/拉之间再挪一遍。

真实病灶在分组结构上：探针 `_probe_cam429j5.py` 对 P47 三集 + P48 ep1 跑新口径，四集的运镜
**全部落在「基础」组**（推/拉/固定/跟），关系组一次没用过、氛围组一次没用过。

### 二、分组口径（G1）

`camera_library` 新增 `GROUPS = ("基础","氛围","情绪","高级","关系")` + `group_of()` + `groups_used()`：

| 组 | 成员数 | 撑什么 | 要求 |
|---|---|---|---|
| 基础 | 6（推/拉/移/跟/升/降） | "镜头能动" | ≥3 种 |
| 氛围 | 4（摇/环绕/旋转/甩镜） | "不是一路直线推" | ≥1 种 |
| 情绪 | 4（抖动/呼吸/俯仰/斜移） | 情绪转折处的手感 | 不强制 |
| 高级 | 7（遮挡/变焦眩晕/POV/穿梭…） | 特定特效镜，不为炫技堆 | 不强制 |
| 关系 | 14（越肩/双人对角/分离到同框/双人环绕…） | 对话戏的调度感 | 对话戏 ≥2，非对话戏 ≥1 |

「对话戏」按 ≥30% 的镜有台词判定（`dialog_ep`）。`audit()` 返回新增 `group_cov`（每组各用几种）
与 `dialog_ep`，`format_audit()` 行内输出「分组覆盖 基础3/氛围0/情绪0/高级0/关系0」。

告警文案改成能照着改的：`运镜只在这些组里打转（基础:推/拉、氛围:—…），基础组 2 种（要 3 种）；
关系组 0 种（要 2 种）。对话戏用越肩/双人对角/分离到同框，情绪转折处给一刀推或跟`。

### 三、运镜检查前置（G2）

原来只能等拆完跑 `storyboard_skill.audit()` 才看到运镜问题，要改就得重拆（P48 单集约 25 分钟）。
现在 `director_thinking.plan_lint()` 里加了三段，拆解当场就报：

1. 同场景连着 ≥3 刀固定、且机位和景别都没换（"观众看到的是同一个画面"）；
2. 关系组缺失（对话戏 <2 种）；
3. 运镜理由同一句出现 ≥3 次（模板填充＝等于没写动机）。

结果放在返回值的 `camera` 键，**不参与 `ok`**——`ok` 的语义是"每刀有没有写切镜理由"，
把运镜偏好并进去会让 `ok` 常 False，反而没人认真看。`storyboard_skill.audit()` 把它透出成
`camera_warn`，`format_report()` 逐条打印。

### 四、拆解 prompt 红线块重写（361 → 302 字）

`director_thinking.CAMERA_VARIETY_BLOCK` 是本文件硬约束 ≤320 字的块（超了后段会被本地模型忽略），
旧版 361 字已经超限，且写着「固定镜全片不超过 40%」——这条做不到（对话戏本来就静，P48 实测 54%
仍然是对的）。改后三条红线：① 同场景不许连着 3 刀既不运动、机位景别也不换；
② 基础/关系/氛围三组至少用到两组；③ 组合运镜一镜最多两段、须同一动机的延续。

### 五、四集实测（旧口径 vs 新口径）

| 集 | 叙事镜 | 旧覆盖率 | 新分组覆盖 | plan_lint 报了什么 |
|---|---|---|---|---|
| P47 ep1 | 23 | 9% | 基础2/氛围0/情绪0/高级0/关系0 | 关系组 0 种；动机同一句 5 次 |
| P47 ep2 | 9 | 6% | 基础1/…/关系0 | 关系组 0 种 |
| P47 ep3 | 17 | 9% | 基础2/…/关系0 | 关系组 0 种 |
| P48 ep1 | 24 | 9% | 基础2/…/关系0 | 关系组 0 种 |

旧口径四集都只吐一句"9%"，新口径四集都指向同一件事：**关系组一次没用过**——这才是要补的地方。

### 六、验收

`backend/data/_probe_cam429j5.py`：A 只用基础组 → 报关系组缺失且不再出现旧话术 / B 用上关系+
氛围组 → 不报 / C1 真冻结才报 / C1b 机位在换不报 / C2 关系组缺失 / C3 动机复用 / C4 运镜警告不改
`ok` / D 卡片镜不计入 / E 红线块 302 字且不含"40%" / F `camera_warn` 透出与打印 —— **16/16 PASS**。
回归 `_probe_cam429j2/j3/j4` 全 PASS。

## 2027-01-01 运镜退化成三种：组合运镜表达位 + 审计按真病灶重定（#429j）

起因是用户上传的三张《剧本转分镜 AI 指令》教学图，要求"学习并优化程序"。
逐条比完的结论写在最前：**图里绝大多数硬性要求，程序早就做到而且更细**——

| 图里的要求 | 程序里已有的实现 |
|---|---|
| 动态描述优先（起始→过程→结束） | `entry_state`/`exit_state` + `second_timeline()` 逐秒叙事（一拍一秒，施法拆成掐诀→翻掌→推掌） |
| 三要素齐全 | `camera_move`+`speed`+`dir` + `framing_start/end` + `light_grade/light_baseline` |
| 强制切镜时机 | `director_thinking.CUT_BLOCK` 五问 + `cut_reason`，比图的 5 条更严 |
| 3 字/秒 | `script_service` 合镜与时长计算处 |
| 对白镜头口型同步 | 说话镜叠 infinitalk 词 + 拆解 QC 判据 |
| 100% 复用资产 | `refresh_prompts_after_looks()` / `backfill_char_looks()` |
| 静音镜可读 | #428「第 1 镜关声音也要看得懂」 |
| 轴线/视线/反打 | #428 `axis_left/right/cross` + `screen_direction` |

**唯一硬缺口是运镜退化**，用探针 `backend/data/_probe_cam429j.py` 量出来的：

```
运镜库可用种类：35
P47 三集 49 个叙事镜：运镜 3 种 [固定 30、推 16、拉 3]
  固定占比 61% | 同场景最长连着 6 刀固定 | 高档运镜 0% | 覆盖率 3/35 = 9%
```

根因不是提示词没写——35 种枚举 #418 起就写在 `SHOT_SCHEMA` 里，模型只是永远挑最熟的三个。
（图里那句"纯静态描述、缺少运动过程"说的就是这件事。）

### 一、给组合运镜一个表达位：`camera_move2`（结构上锁死 ≤2 段）

图里允许"单镜运镜组合，但不超过 2 种"。原来 `camera_move` 是单值，**程序里根本没有"推+右摇"
这个表达位**，拆解只能退成固定。

- `db.py`：`Shot.camera_move2` + `_migrate()` 加列（自动 ALTER，重启后端生效）
- `_camera_motion_seg()` 新增 `move2` 形参，四处拼装成 `dolly in / push in, then pan right`；
  **主运镜是「固定」但配了副运镜时，副运镜当唯一运动来源单独成段**（旧逻辑会一起 `return ""` 吞掉）
- 守卫三层：`_normalize_camera_values`（认不出/为固定/与主重复 → 清空）、
  `_enforce_motivated_camera`（主运镜降级成固定时清副，否则渲染出"不动又摇一下"）、
  `_diversify_cameras`（"固定+副运镜"提升主运镜，避免两个运动来源打架）
- 链路六处透传（探针 G1–G7 逐个卡）：拆解构造 / 落库 / rebuild 读回 / `ShotUpdate` 入参 /
  `_shot_dict` 返回 / 审计键

### 二、审计按真实病灶重定（原三条判据全部漏报）

`camera_library.audit()` 原来三条都报不出来：阈值 0.75（P47 是 0.61）、`longest_run` **主动排除固定**、
没有覆盖率判据。重定后：

- `still_run`：按场景统计连续固定，≥3 报
- `coverage`：`< 25% 且 n≥8` 报"只用到 3/35 种，不是风格统一而是拆解在偷懒"
- 固定占比分档：`≥0.75` 保留原文案，新增 `≥0.55` 档

### 三、实拆一集之后，发现上面两条判据都判错了

用 P48 ep1（26 镜，无任何既有资产可被破坏）真拆两轮取证：

**① 卡片镜在污染运镜分布。** 片头集数卡和片尾卡时长 1–3 秒、按设计必然固定、也不该有运镜理由。
算进去把固定占比从 54% 抬到 58%（每集 2 个）。→ 审计先排除 `card_kind` 非空的镜，并在审计行写明
"已排除卡片镜 2 个"，口径可核对。

**② "连着几刀固定"不等于"画面不动"。** P48 那 4 连固定分别是 过肩/仰拍/侧45/平视——机位和景别
一直在换，观众看到的是四个不同画面，这是对话戏的正确打法。真正该抓的是"既不运动、机位景别也不换"：
→ 新增 `still_frozen_run`，只有 ≥3 才报"这几刀在观众眼里是同一个画面"；否则降级为
"机位/景别有变化，属对话戏正常取舍，但动作段至少给一刀推或跟"。

**③ 运镜理由 100% 是程序自己写的。** 11 条非空动机逐字等于 `_diversify_cameras` 兜底那几句，
且整集只有 4 句不同的话、一句重复 6 次。追下去是两个原因叠加：

- `director_pass._fix_camera_arc` 会把中文动机按 5 个正则桶换成**固定英文句并落库**
  （注释里的意图是防翻译串人名）。后果：分镜表里人看到的是英文套话；而 `SHOT_SCHEMA` 明确要求
  这一格写**中文**，库里存的却是英文。渲染层 `_camera_motion_seg` 本来就会把中文换成英文由头
  （#323），所以改写是纯多余 → **改为只补空、不改写已有文本**。
- 模型对 `camera_motivation` 的填充率实测为 **0**，整层由兜底代笔，而兜底只有 4 条固定句。
  → 新增 `_motive_anchor()`：从本镜**已经填好的**相邻字段挑一个看得见的东西当锚点
  （台词里的动作点 > 人物+状态 > 画面里的人物 > 景别关系），四点兜底文案全部改成带锚点的具体句。

改完第三轮实拆对比（同一集、同样输入）：

| | 动机条数 | 不同句 | 最多重复 | 固定占比 |
|---|---|---|---|---|
| 改前 | 11 | 3 | **6 次** | 58%（含卡片镜） |
| 改后 | 11 | **10** | 2 次 | 54%（已排除卡片镜） |

同时审计不再对"机位在换的 4 连固定"误报，`motif_repeat` 这条警告也随之消失。

### 四、前端运镜表与后端对齐（10 → 35 种）

`App.jsx` 的 `CAMERA_MOVES` 还是 #418 之前的 10 个旧值，而库里存着「越肩/甩镜/低位前冲」这些新值。
`<select>` 的 value 不在 options 里时浏览器显示第一项，**页面显示的运镜和库里的真实值不是一回事**。
现在：35 项与后端 `MOVES` 逐一对齐（探针 H5 卡住），并对老项目里可能残留的「横摇/竖摇/升降/手持」
做动态补足（当前值不在表里就临时插进选项）；新增"+运镜"第二下拉，摘要行显示成 `推+摇`。

### 五、验收

| 探针 | 判据 | 结果 |
|---|---|---|
| `_probe_cam429j2.py` | A 组合运镜两段 / B 主固定不吞副 / C 不重复渲染 / D 线控 rig / E 审计抓 P47 / F prompt 块 ≤320 字 | **ALL PASS** |
| `_probe_cam429j3.py` | G1–G7 链路六处透传 / H1–H5 前端与后端一致 / I1–I3 守卫 | **15/15 PASS** |
| `_probe_cam429j4.py` | A 中文动机不改写 / B 空动机仍补 / C 卡片镜排除 / D 机位在变不误报 / D2 真冻结才报 / E 重复计次 / F 口径可核对 / G1–G2 兜底具体化 | **9/9 PASS** |

端到端（真实 HTTP）：`PATCH /api/shots/{id}` 写 `camera_move2="摇"` → 读回 `推/摇` → 传空串清空 →
还原成功。数据库 `PRAGMA table_info(shots)` 84 列（含 `camera_move2`）。

### 六、已知缺口（明说，不含糊过去）

- **模型不填 `camera_move2`**：两轮实拆 26 镜均 0 填。按既定口径"新增字段模型不填就别继续加 prompt
  要求"，这里进一步查了可派生源——`blocking`/`character_path`/`entry_state`/`exit_state` 的填充率
  在这两轮里都是 **0**，`camera_dir` 又和 `camera_move` 一一对应（推→in、拉→out、固定→空），没有独立信息。
  **没有可信的派生源，就不硬凑**：`camera_move2` 定位为"表达位已通、渲染已通、人工可配"的手动位。
- **运镜覆盖率仍是 9%**：模型只在 固定/推/拉 里挑。这条现在会被审计如实报出来，但还没有确定性纠正手段
  （此前试过的"轮换凑指标"正是 #172 治掉的病，不能走回头路）。

### 七、口径辨析：图的"禁止多动作合并"与 #427 的"合镜"不冲突

图里"禁止把多个独立动作、多个信息点合并在同一个镜头"，指的是**一镜里塞两件事**；
#427 的合镜限定在「同场景同轴线连续对话」——两句台词共用一个机位，属于同一个信息点，
与"多动作合并"不是一回事。两者不矛盾，故不因此改动合镜逻辑。

---



#429g 留了两条尾巴，这轮一起收掉。

### 一、候选制（candidates > 1）终于也上锁了

候选制是「一镜出 N 张、逐张质检、最高分当选」。问题在于候选 2..N 走的是
`_produce_frame` + `_record_frame`，**没经过 `_apply_frame_locks`**——
开候选时最终落库的那张可能是一张没修手的图，等于把 #429g 修掉的病换个地方复发。

**没有给每张候选都上锁**，那是 N 倍成本（N=3 每镜多 3 分钟起）。做法是：
候选照旧裸图出图、裸图打分排名，**只对当选的那一张补一次锁脸 + 修手**，然后重新质检一次、用新分数覆盖。

```python
if not best.get("_locked"):          # 候选 1 走主路径，本来就已上锁
    _bp, _fm4 = await _apply_frame_locks(...)   # 只补这一张
    best["path"] = str(_bp)
    _record_frame(db, shot, frame_type, _bp, extra_meta=_fm4)
    _r4 = await _qc_again(db, shot, str(_bp))   # 补锁后画面变了，分数要重打
    best["score_bare"] = best["score"]          # 保留裸图分数，便于看锁脸/修手的影响
```

`candidates_json` 里 `_locked` 不外露（序列化时和 `_res` 一起过滤）；新增
`score_bare`（补锁前分数）与 `qc_after_lock`（是否补锁后复检）两个字段。

### 二、验收（两轮实跑）

| 镜 | candidates | 结果 |
|---|---|---|
| s5 (589) | 2 | 候选 1（已上锁 `_lock.png`）58 分胜出 → **不补锁**，符合预期 |
| s7 (591) | 3 | 候选 1 58 分 fail、候选 2 70 分 fail、**候选 3 裸图胜出 → 补锁成 `00022_handlock.png`，复检 88 分 pass，落库** |

s7 那条就是本轮要验的路径：`score_bare=88`、`qc_after_lock=True`，
文件名带 `_handlock` 说明手确实重画过。

### 三、代价口径改按手数算（前端文案同步改）

原来文案写「6~10 镜 ≈ +4~7 分钟（约 37%）」，是按**镜数**估的。两轮整集实测：

- ep2 第一轮：6/9 镜触发，8 只手
- ep2 第二轮：5/9 镜触发，**12 只手**

**每个触发镜平均 2 只手**。所以口径应该是 `2 只/镜 × 25s = +50s/镜`，
而不是「一集 6~10 镜就多 4~7 分钟」——后者在 24 镜的集上会把上限算少一半。

改了三处文案：
- `frontend/src/App.jsx` 开关行：「约 2 只/镜 × 25s ≈ +50s/镜，含可疑手」
- `frontend/src/App.jsx` CfgField hint：按手数算 + 写明「这笔开销会被质检重出的波动掩盖
  （ep2 带修手 21.2 分钟 / 不带 27.7 分钟），别指望关掉它就能省下固定时长」
- `backend/app/settings.py` 同段注释

另外提醒一句：**命中率也远高于原估**。原估约 37%，实测 56%~67%。
命中率高的原因是 #429f 的「可疑档」把 `suspect` 也纳进来了——
这批手在肉眼上确实是坏的（3 指手），只是几何判据抓不到。所以 56% 不是误报变多，是漏报被补上了。
### 六、修复后整集复验（task 360）

同一集 ep2，`{"redo":true,"hand_lock":true,"candidates":1}`：

| 指标 | 修复前（task 355） | 修复后（task 360） |
|---|---|---|
| 整集耗时 | 26.8 分钟 | **21.2 分钟**（21:53:03 → 22:14:16） |
| 出现 handlock 产物的镜 | 6/9 | 5/9（s1 s2 s5 s7 s9） |
| 实际重绘手数 | 8 只 | **12 只**（含 QC 重出后的二次修手） |
| 最终落库是修手版 | 2/9（s1 s2） | **4/9**（s1 s2 s5 s9） |
| 修手被覆盖丢失 | s3 s5 s6 s7 s9 五镜 | **0 镜** |

两条关键轨迹：

```
s5  00014_handlock(n=2) → 00015_handlock(n=2)   两条都修，qc 重出后补修生效
s9  00013_handlock(n=2) → 00014_handlock(n=2)   修复前这里是 00010_（裸图）
```

s7 落库的是 `00017_`（不带 handlock），这是**正当的**：`00016_handlock` 修了 1 只手后
QC 判 fail 重出，新图 `00017_` 的 `hand_qc` 本身没报瑕疵（`hand_lock.skipped`
="手型正常，疑似重复指 长差 0.037"），无需再修。所以判据应该是
"最终图的手型有没有问题"，而不是"文件名有没有 handlock"。

**耗时没涨反而降了**：上一轮 26.8 分钟、本轮 21.2 分钟。差别主要来自 QC 重出次数
（上一轮多镜重出两三次），修手本身 12 只 × ~25s ≈ 5 分钟，落在 QC 波动里看不见。

### 七、命中率要改口径

前端文案写的是「6~10 镜 ≈ +4~7 分钟」。实测两轮：6/9 镜（67%）、5/9 镜（56%），
**每个触发镜平均修 2 只手**（5 镜修了 12 只）。所以真正的成本口径应该按**手数**算：
`2 只/镜 × 25s = 50s/镜`，9 镜全中最多 +7.5 分钟。文案本轮未改，等确认后再动。
## 2027-01-01 QC 换种子重出后不再丢修手（#429g）

ep2 整集 smoke（task 355）跑完才发现：**修手白做了**。9 镜里 6 镜触发了 hand_lock、
共修 8 只手，但最后只有 s1、s2 的修手产物留在 `shots.first_frame_path` 上，
s3/s5/s6/s7/s9 这五镜的 `*_handlock.png` 生成完又被一张**未修手的新图**覆盖。

### 一、两个 bug，不是三个

第一个 bug（`a6f7fb2` 已修）：`api.py` 的 `BatchIn` 收了 hand_lock 三项、也写进了 task params，
但 `pipeline_service.batch_frames` 逐镜调 `generate_shot_frame` 时只搬了 `face_lock` 那几项，
hand_lock 全丢——所以 task 351 那一轮整集连"手部局部重绘"阶段都没出现过。

第二个 bug（本轮）：批量参数通了，但 **QC 不合格换种子重出的分支绕过了上锁**。
`meta` 里能直接看出来——同一镜有两条记录、间隔约 1 分钟：

```
s3  21:23:56 (handlock)  →  21:26:33 (无 hl)
s5/s6/s7/s9  同样形态
```

结构上的原因：hand_lock 段在 `shot_service.py` 9316 行，QC 在 9354 行之后；
QC 判 fail 后走 `_produce_frame` + `_record_frame` 重出一张，这条路**不经过 9316 行**，
于是新图裸着就落库了。锁脸从 #403 起有同样的病，只是之前没人注意。

### 二、把"锁脸 + 修手"抽成一个函数

新增模块级：

```python
async def _apply_frame_locks(db, task, shot, path, params, frame_type, *,
                             prog_face=0.86, prog_hand=0.89,
                             prog_face_sub=0.88, prog_hand_sub=0.89) -> tuple
```

返回 `(path, meta或None)`。三处调用点：

1. 主路径（原 9284–9337 那段整段搬进来，行为完全不变）
2. `prop_scale_fixed` 分支（重出后补锁）
3. **QC 换种子重出分支**（本轮的主修，传 0.951~0.958 的进度值）

好处不只是修 bug：锁脸和修手的顺序、进度文案、meta 组装只剩一份实现，
下次再动这块不会再出现"某条分支忘了上锁"。

### 三、验收（三镜单镜实跑，含 QC 重试分支）

选 s7/s3/s9 三镜，`{"hand_lock":true,"qc":true,"qc_retry":1}` 单镜出图：

| 镜 | 修复前落库 | 修复后落库 | asset 轨迹 |
|---|---|---|---|
| s7 (591) | `p47_s7_first_00014_.png`（未修手） | **`p47_s7_first_00015_handlock.png`** | 00013_handlock(主) → 00014_(qc重出,裸) → **00015_handlock(qc重出后补修)** |
| s3 (587) | `p47_s3_first_00022_.png` | `p47_s3_first_00023_.png` | 手型本就正常，`hand_lock.skipped`，符合预期 |
| s9 (593) | `p47_s9_first_00010_.png`（未修手） | **`p47_s9_first_00012_handlock.png`** | 00011_handlock(主) → **00012_handlock(qc重出后补修)** |

s7 那条轨迹最能说明问题：**修复后多出来的就是 `00015_handlock`**——
如果只修了第一个 bug，这轮它会停在 `00014_`。

### 四、代价

QC 重出后要再锁一次脸、再修一次手，等于重出那一镜的成本翻倍。
ep2 整集实测：有修手一轮 26.8 分钟 vs 无修手一轮 27.7 分钟——
修手本身（8 只 × ~25s ≈ 3.3 分钟）被 QC 重试的波动掩盖，**没有观察到额外耗时**。
真正贵的是"重出后修手"这条路，只在 QC fail 的镜上多花 20~30s/手。

### 五、已知缺口（本轮没做）

**候选制（`candidates > 1`）仍不上锁**（`shot_service.py` 9510–9519）。
循环里也是 `_produce_frame` + `_record_frame`，给每张候选都上锁是 N 倍成本，
而且候选的质检分数是在**未上锁**的图上打的，上锁后分数可能变、排名要重算。
默认 `candidates=1` 走不到，先记着。
## 2027-01-01 收严 hand_qc：新增「可疑」档，让漏报的手也进重绘（#429f）

#429e 交付时留了个缺口：**`hand_qc` 漏报的手修不到**。镜 591 肉眼明摆着是 3 指手，
`issues` 却是空的，于是那两只手永远轮不到 hand_lock。本轮补这一层。

### 一、先证明"判死线榨不出东西了"

把 `ok` 收严是最直觉的做法，但**不能动**：`hand_qc.ok` 是 `frame_qc` 判 fail 的依据
（`frame_qc.py:1977`），一旦收紧，每张不合格帧都要重出，一次 4–8 分钟。

所以先量化"到底还能不能收到"。在 **P47 全量 113 只手**上跑分位数：

| 判据 | 全量分布 | 结论 |
|---|---|---|
| `min(gaps)` | p10 0.068 · p50 0.195 | 收到 0.15 → **39 只（34%）命中**，大面积误报，不能当判死线 |
| `index/middle` | p95 1.016 · p99 1.052 · max 1.073 | 收到 1.03 → 命中 p99 以上，同样误报 |

再试**像素级**判据（想绕开"21 点本身就是编的"这个问题）：沿每对相邻指尖连线取亮度剖面，
量暗谷深度（v1）/ 剖面总变差 TV + Canny 穿越数（v2）。在 10 只标注手上**完全不可分**——
肉眼好的手里有 TV=298 的，肉眼崩的手里有 TV=13 的。原因是分辨率不够：手框 40~90px 时
指缝只有 2~4 像素宽。**这条路当场否掉，没有写进代码。**

### 二、两级判据：判死线不动，另开一条"值不值得花 25 秒"

关键认识：**判死和修手是两种代价，不该共用一条线。**

- 判死错了 → 重出 4–8 分钟，必须保守；
- 修手错了 → 多花 25 秒，且 #429e 已实测"好手重绘后肉眼完全一致"，几乎无副作用。

所以在 `hand_qc` 里新加 `suspect` 字段（**不参与 `ok`、不进 `issues`、不改 `why`**）：

```
_SUSPECT_GAP = 0.16   # 指缝窄于此 → 进 suspect，只触发局部重绘
```

阈值来源是 P47 上肉眼逐只标注的 10 只手：

| 肉眼 | min(gaps) |
|---|---|
| 好（4 只，来自 20 步基线与合十镜） | 0.163 · 0.175 · 0.247 · 0.268 |
| 崩（6 只：3 指手 / 鳍手 / 拇指错位 / 远景） | 0.157 · 0.142 · 0.113 · 0.110 · 0.096 · 0.064 |

**0.16 正落在分界上**：6 只崩手全部命中、4 只好手全部放过。

### 三、验收

筛选口径改在 `hand_lock.hand_targets()`：`issues` **或** `suspect` 非空 → 修。

`_probe_handqc429f4.py` 逐只核对 10 只标注手：**坏手命中 5 / 漏 1 / 好手误标 0**。
漏的那只（镜 587 远景 20px 手）是被 `HAND_MIN_PX=30` 正确拒绝的——#429e 已实测 30px
以下重绘只能把"三指厚手套"变成"四指但偏细"，不值得跑。

端到端（镜 591，`lock_hands` 全程）：两只手**自动入选**（`narrow-0.157` / `narrow-0.142`），
各 20 步 d0.55 修完，产物 `p47_s7_first_00009_handlock.png`。此前这两只只能手工
`only_bad=False` 硬修。

### 四、顺带修掉一句假话

`lock_hands()` 在没选中任何手时原来一律报「没有需要修的手（检出 N 只，均未报瑕疵）」。
端到端换 seed 跑（镜 591 新 seed 429911）当场撞上：`qc` 明确报了 `gap-index-middle`，
文案却说"没毛病"——实际是那只手只有 25px、被 `HAND_MIN_PX` 静默丢掉了。
现在按真实原因分开报：「有 1 只回报瑕疵但太小（短边 25px < 30px），关键点不可信、
重绘只会编指节，已跳过」。

### 五、接线与代价

- `hand_qc.analyze()` 返回值新增 `suspect: ["#1:narrow-0.095", ...]`（顶层汇总）与
  每只手的 `per_hand[i].suspect`；`ok` / `issues` / `why` 三个字段语义**完全没变**，
  所以 `frame_qc` 的判死行为、重出次数、`#429e` 的实测结论都不受影响。
- `hand_lock.hand_targets()` 筛选口径改为 `issues or suspect`，`out` 里每项多带 `suspect`。
- 前端「加速方法 → 首帧修手」文案改成"含可疑手"，代价从"3~6 镜 ≈ +3~5 分钟"更正为
  "6~10 镜 ≈ +4~7 分钟"（0.16 这个口径下每集命中率约 37%）。
- 探针：`backend/data/_probe_handqc429f.py`（暗谷深度，失败留档）、
  `_probe_handqc429f2.py`（剖面 TV/Canny，失败留档）、
  `_probe_handqc429f3.py`（全量 113 只手分位数）、
  `_probe_handqc429f4.py`（10 只标注手逐只核对）、
  `_probe_handqc429f5.py`（端到端 + 文案验证）。
- 对比图 `docs/img/_probe429c/handqc429f.png`。

### 六、本轮没做的

- **`ok` 语义没动**（`ok = not bad`，`issues` 仍混装 bad 与 warn）。要动就得同时改
  `frame_qc` 的消费方式，属于另一个量级的改动。
- 多 seed 择优（同一只手出多版挑复判最好的）——用户上一轮已明确"先不做"。
- 像素级判据没做成（原因见第一、二节），没有引入新模型/新权重。

---

## 2027-01-01 手部局部重绘：只重画手框，20 步，25 秒（#429e）

#429d 的结论是"整张重出 20 步能救手，但要 728s"。用户当场拍了方案：**只重绘手那一小块**。

### 一、为什么这条路成立

手在画面里只占 4%~9% 宽度（`hand_qc` 的 `w_frac`）。一张 832×1216 是 1.01M 像素，
手区裁片只有 178~240px 见方（0.03~0.06M）——按面积算就是整张的 3%~6%。实测整张 20 步
282s（ComfyUI 侧），那手区裁片 512×512 只该 20~30 秒。**事实也是**：单只手 20.9~28.2s。

另外底模也不一样：脸锁/手锁走的是 `char_qwen_img2img` 系的 `qwen_image_2.1` int8（13.5GB），
不是首帧主力的 2511 fp8（19.1GB），同一分辨率下本身就便宜。

### 二、四个参数是量出来的，不是拍的

**① denoise 四档扫描**（镜 585 s1 垂手，手框 30×81，512 上采样）：

| denoise | 耗时 | hand_qc 复判 |
|---|---|---|
| **0.55** | 24.1s | **issues 清零**（只剩 middle 指骨比轻微出界，属 warn） |
| 0.62 | 23.8s | 留 `dup-index-middle` |
| 0.72 | 20.9s | 留 `dup-index-middle` |
| 0.85 | 23.3s | **middle 指骨比 0.448（正常 0.74–1.22）**，肉眼是半透明鬼影 |

取 0.55。低于 0.5 改不动结构（三指还是三指），高于 0.6 开始"重画整只手"而不是"修指缝"。

**② 蒙版三档对比**：1.28w×1.38h / 1.20w×1.30h / 1.10w×1.18h。
直觉是"蒙版越小越不露补丁"，实测**反了**：收小之后复判立刻留 `gap-index-middle`——因为
重绘出来的指头会伸到手框外侧，蒙版太小就把新画的指头裁掉。最后用 1.28/1.38，把"手腕断裂"
那个观感问题交给下一条解决。

**③ 色调对齐（`_match_tone`）**：手区裁片小、羽化半径也小，重绘是在 512 上做的，模型顺手
把整套明暗也重画一遍 → 贴回后蒙版内外差几级，肉眼就是"手上贴了一块补丁"。所以在 LAB 空间
把重绘区的均值与方差对齐到原图同一块（只对齐，不动结构，方差比限幅 0.75~1.35）。
首轮 d0.55/d0.72 的补丁感就是这么压下去的。

**④ 手框门槛 30px**：门槛不是为了省时间，是因为 30px 以下 landmark 本身就不可信。
但实测质量分界比门槛更高——**45px 以上**（镜 591 的 67px/45px 两只）修完四指分明、有指甲、
贴回几乎无痕；**30px 左右**那只只能从"三指厚手套"变成"四指但偏细"，手腕处留一条淡边。

### 三、端到端验收（任务 348，真跑）

`POST /api/shots/585/frame {frame_type:"first", seed:429901, hand_lock:true, qc:false}`

- 出首帧 → 检手 → 只挑 `issues` 非空的那只（三只手里只有 1 只被选中）→ 重绘 → 贴回。
- 日志：`[handlock] 完成 p47_s1_first_00012_handlock.png 修了 1 只手；前：手型正常（疑似重复指
  index-middle（长差 0.028 / 夹角 8.8° / 指尖距 0.241）） / 后：手型正常`
- `shots.first_frame_path` 落成 `..._00012_handlock.png`（新图直接当首帧，原图保留）。
- **好手没被动**：另外两只（w_frac 0.086 / 0.088）修前后肉眼完全一致——`only_bad=True`
  按 `issues` 筛，不按 `ok` 筛，这一点很关键（`ok` 全是 True，见 #429d）。

对比图 `docs/img/_probe429c/handlock585.png`（三只手 × 前后）、
`docs/img/_probe429c/handlock591.png`（45/67px 两只好手的完整修法）、
`docs/img/_probe429c/handlock429e.png`（30px 那只 + 四档 denoise 的早期对照）。

### 四、接线（默认关，写明代价）

- `backend/app/services/hand_lock.py`：新模块。`hand_targets()` 找要修的手、`_lock_one()`
  单只重绘、`_paste_hand()` 贴回（含 `_match_tone`）、`lock_hands()` 对外入口（带复判）。
  工作流复用 `face_lock_qwen.json`，**自参考**：同一张手区裁片既当 init 又当 image2
  （手没有"手部资产图"，自参考的语义就是"就这张，把结构改对"）。
- `backend/app/services/shot_service.py`：首帧出完、锁脸之后插一段（`frame_type=="first"`）；
  `params["hand_lock"]` 缺省时读后台 `accel.hand_lock`；失败只写 meta 不报错；结果进
  `_record_frame(extra_meta={"hand_lock": ...})`。
- `backend/app/api.py`：`ShotGenBody` 加 `hand_lock / hand_lock_denoise / hand_lock_max`，
  `BatchIn` 加同名三个（批量首帧可整集修手）。
- `backend/app/settings.py`：`accel.hand_lock` 默认 **False**，白名单放行。
- `frontend/src/App.jsx`：后台「加速方法」里加「首帧修手（局部重绘）」，勾选项上直接写
  代价「已启用（每手 +20~30s）」和门槛「只修手框短边 ≥36px」（前端文案，后端门槛 30px）。

### 五、本轮没做的

- **`hand_qc` 漏报的手修不到**：`only_bad=True` 依赖 `issues`，而 #429d 已证明 `issues`
  漏报很严重（镜 591 肉眼 3 指手、`issues` 是空的）。要么收严判据，要么给个
  「无差别修所有 ≥36px 的手」的开关，两条都没做。
- **没有择优**：同一只手只出一版。要做"多 seed 出 2~3 版、按 `hand_qc` 复判挑最好的"，
  成本 ×2~3，得单独开关。
- **合成图通道（`_qwen_plate_refine`）仍没接蒸馏**，那条 106s/镜的账还挂着（#429d 已记）。

## 2027-01-01 多人镜验手：4 步蒸馏的代价确实在手上，而 hand_qc 判不出来（#429d）

#429c 交付时留了一句"4 步档没验过多人镜/手部入画"。这轮补上：抽 5 个多人镜，
同镜同 seed 做 4 / 8 / 20 步三档对照。

### 一、抽了哪 5 镜

| 镜 | 集/镜 | 景别 | 在画的人 | 手在做什么 |
|---|---|---|---|---|
| 574 | ep1 s15 | 近景 | 长老甲 + 林霄 | 双手垂在身侧入画 |
| 585 | ep2 s1 | 中景 | 林霄 + 弟子 | 弟子**双手合十**、林霄垂手 |
| 587 | ep2 s3 | 全景 | 执事 + 林霄 | 前景人垂手 |
| 591 | ep2 s7 | 中景 | 林霄 + 黑影 | 两人手都入画 |
| 576 | ep1 s17 | 中景 | 长老甲 + 长老乙 | 垂手 |

前三镜重跑（任务 342/343/344），574 重跑（任务 341）。ComfyUI 侧耗时：
585/587/591 走 2511 编辑通道、`720 patches attached`、**58.75s / 57.50s / 53.43s**；
574 走"合成图"通道、`0 patches attached`、**106.21s**（这条通道没接蒸馏，见第四节）。

### 二、肉眼判定：5 张里 5 张的手都有缺陷

放大裁图 `docs/img/_probe429c/hand_qc429d.png`（按 `hand_qc` 检出手框自动裁切放大）：

- **s1 林霄垂手**：只剩 3 根手指，食指与中指根部融成一团，拇指被吞。
- **s3 执事垂手**：指缝过宽、小指缺失，指头长度不齐。
- **s7 黑影手**：3 根，拇指与食指粘连成一根粗的。
- **s15 长老手**：拇指从食指侧面长出来，指节方向不对。
- **s1 合十双手**：这组反而尚可，两只手各 4 指能数清，只有指尖略糊。

而同一次 `hand_qc.analyze()` 给的结论是：

| 镜 | hand_qc | 肉眼 |
|---|---|---|
| s15 新旧两版 | ok=True, 1 手, score 0.984/0.988, issues=[] | 有缺陷 |
| s1 | ok=True, 3 手, issues 只在第 3 只上报 `gap-index-middle, dup-index-middle` | 有缺陷 |
| s3 | ok=True, 1 手, score 0.692, issues=`gap-index-middle, gap-ring-pinky` | 有缺陷 |
| s7 | ok=True, 2 手, issues=[] | 有缺陷 |

**`ok=True` 不能当验收闸门**：`hand_qc` 的 `issues` 报了也仍算 ok，只有更严重的形态
才置 False；而 score 只反映"这是一只手"的置信度，跟"手对不对"无关（s1 崩得最厉害
那只 score 0.972）。这一条比手指本身更值得记住——过去几轮"QC pass"里应该混着不少这种。

### 三、干净三档 A/B：4 步和 8 步一样崩，20 步才回来

同一镜（585，林霄+弟子）、同一 seed（429785）、同一提示词与参考图，只换采样档：

| 档 | 墙钟 | 手（肉眼） |
|---|---|---|
| 4 步 + Lightning | 54.5s | 垂手 3 指、指根粘连；合十手指尖糊 |
| 8 步 + Lightning | 56.7s | 与 4 步几乎同级，合十手略清一点 |
| **20 步 cfg2.5（去 LoRA）** | **728s** | **垂手五指可分、有指甲、拇指位置正确；合十手两只各 4 指清晰；连护腕都画出来了** |

对比图 `docs/img/_probe429c/hand_ab429d.png`（三行 × 三只手）。

结论有两层：

1. **蒸馏档对手部的代价是真的**，而且 4 步→8 步几乎不改善（Lightning 这版 LoRA 就是
   按 4 步训的，加到 8 步只是把同一张脸多采样两遍）。要救手只能去掉 LoRA 走满 20 步，
   代价 13.4 倍（54.5s → 728s）。
2. 所以"出图快"和"手对"在**手入画的镜**上是直接冲突的，不能靠调步数折中，得换手段
   （局部重绘或换拍法，见第五节）。

### 四、顺手坐实一个坑：删 `lora_weight` 求不到 20 步

第一次想跑 20 步基线，做法是把 `models.yaml` 里 `img_qwen_edit_2511` 的 `lora_weight`
删掉 + `steps: 20` / `cfg: 2.5`。跑出来 **91s**，和 4 步一个量级。原因是
`_distill_of()` 在 `lora_weight` 缺失时会落到 `_DISTILL_DEFAULTS` 内置默认
（`qwen_image_edit` → Lightning + 4 步），LoRA 又被挂回去了——这个兜底本来是给
"换了机器 yaml 丢了也不掉速"用的，副作用是**没有从 yaml 关掉蒸馏的路径**。

真正的开关是后台 `accel.image_distill_lora`（`PUT /api/settings`）。关掉它 + yaml 写
20/2.5 才是干净基线，实测 728s。探针脚本 `backend/data/_probe_multi429d20.py` 里
把这条写进了注释，免得下次再踩。

另一条：574 走的"合成图精修"（`_qwen_plate_refine`，以合成图为 init、denoise 0.32）
**整条没接 `_apply_distill_lora`**，日志 `0 patches attached`、106.21s/镜。低 denoise
的 img2img 上套 4 步蒸馏等于只剩约 1.3 个有效步，不能照搬 txt2img 的结论，得单独实测。

### 五、下一轮的两个方向（本轮没做）

- **手部局部重绘**：手在画面里占比只有 4%~9%（`hand_qc` 的 `w_frac`），照
  `face_lock.py` 那套"裁片 → 局部 img2img → 贴回"做一遍，只重绘手框，20 步也只花
  几十秒，比整张 728s 便宜一个数量级。代价是要新增一条链路 + 贴回接缝要再验（#429b
  那个椭圆越界的老坑会复现）。
- **换拍法**：把"手入画"从中景/近景里拿掉，或把手写进画外（袖中、背后、持物遮挡），
  走空镜/物件镜分支。零成本，但会改分镜文本层。

### 六、`hand_qc` 待收严（本轮只记录，未改判据）

现在的 `issues` 是"参考级"，不参与 `ok`。要把它变成闸门，得先把 `gap-*`/`dup-*`
这几条在真片上标一遍，否则一收严就是大面积误报（s3 全景那只 24px 的手本来就看不清）。

## 2027-01-01 首帧主通道提速：真凶是 2511 编辑档 271 秒/张（#429c）

#429 只治了"锁脸"这一环，首帧本身没动。这轮把首帧的两条通道都量了一遍，结论比上一轮
更刺眼：**首帧真正走的不是 65 秒那条，是 271 秒那条**。

### 一、两条通道分开量，别混着算

首帧按"参考图里有没有脸"分两条路（`shot_service._qwen_frame`）：

| 通道 | 什么时候走 | 模板 | 原步数 |
|---|---|---|---|
| `char_qwen_edit_multi.json` | 参考图**含脸**（生产绝大多数镜） | Qwen-Image-Edit **2511** fp8 19.1GB | 20 步 / cfg 2.5 |
| `char_portrait_qwen.json` | 无脸参考图（纯文生图/空镜） | qwen_image_2.1 int8 13.5GB | 25 步 / cfg 2.5 |

探针 `backend/data/_probe_edit429c.py` / `_probe_first429c.py`，只改步数/LoRA/cfg，
底模、CLIP、VAE、分辨率（832×1216）、参考图、提示词全锁死，每档换 seed 跑两张：

| 通道 | 档 | 实测 |
|---|---|---|
| 2511 编辑（**主力**） | 20 步 cfg2.5 | **271s / 273s** |
| | 8 步 + Lightning | 58.8s / 59.0s |
| | **4 步 + Lightning** | **36.7s / 40.5s** |
| 文生图 | 25 步 + NAG | 64.6s |
| | 8 步 + 2.1 turbo | 21.0s / 21.5s |
| | 4 步 + 2.1 turbo | 11.5s / 13.6s |

按 60 集 × 25 镜估：主力通道 271s → 37s，首帧总耗时从约 **113 小时压到 15 小时**。

两批 LoRA 本机早就有，只是从没接到首帧链路上：
`Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16`（锁脸已用它验过 4 步与 25 步像素均差
0.72/255）、`qwen_image_2.1_turbo_lora_avg_rank_178_bf16`。

### 二、改法：档位上写 `lora_weight`，接线一处收口

- `models.yaml`：`img_qwen_edit_2511` 加 `lora_weight` + `steps: 4` + `cfg: 1.0`；
  `img_qwen_image` 加 `lora_weight` + `steps: 8` + `cfg: 1.0`（文生图档 8 步的发丝与刺绣
  细节与 25 步基本同级，4 步的发丝略简，取 8 步）。
- `shot_service._apply_distill_lora(wf, model)`：**一个函数管两条模板**。档位里有
  `lora_weight` 就把 `UNETLoader` 直连改成经 `LoraLoaderModelOnly`，改写 `steps/cfg`，
  并把 `NAGuidance` 摘掉（cfg 1.0 下负向分支本就被绕过，NAG 只是白算一遍模型）。
  没写 `lora_weight` 的档位原样返回；模型来源不是 `UNETLoader`/`NAGuidance` 的模板不硬改。
- 后台「加速方法」里加「首帧走少步蒸馏」开关（`accel.image_distill_lora`，默认开）。

### 三、端到端验收（任务是真跑的）

| 任务 | 镜头 | 结果 |
|---|---|---|
| 338 | s4 特写（含脸 → 2511 通道） | done，全任务 228s（含冷启 stage + 质检），ComfyUI 侧 `Prompt executed in 61.80s`，日志 `19483MB Staged` + **`720 patches attached`**（LoRA 确实挂上） |
| 339 | s6 中景（同上通道） | done，全任务 160s，ComfyUI 侧热态 `34.00s` / 前一单 `45.70s` |

对比：同一通道同一分辨率，本轮前是 271s 采样。画质对比图
`docs/img/_probe429c/edit429c_ab.png`（左 20 步 / 中 4 步 / 右 8 步）、
`docs/img/_probe429c/first429c_ab.png`（文生图三档），肉眼同级；
4 步档皮肤高光略硬、头发对比略强，这是蒸馏档固有特征。

### 四、顺手把 900 秒墙钟抬到 1800

原来首帧 `timeout=900`，对 8G 卡是**会把正确结果掐掉**的：271s/张 + 冷启动 stage
330~450s 一次就顶到 700s 以上，再叠一次排队就被标 `interrupted`，而 ComfyUI 侧刚算完的
图被 `_abort_prompt` 丢掉——用户看到的是"又慢又白跑"。改成 `_FRAME_TIMEOUT = 1800`
（`DS_FRAME_TIMEOUT` 可覆盖），三处帧图调用统一走它。真正的卡死仍由 adapter 里的
无进度看门狗（`video_stall_minutes` + ws 心跳）判死，墙钟不再是唯一裁判。

### 五、本轮没做的

- 4 步档在**多人镜/手部入画**时没有专项验收（本轮两镜都是单人半身），多人镜值得再抽 3~5 镜看手指。
- 2511 的 8 步档（59s）保留作为"质量优先"的备选，但没有做成前端单选，只能改 `models.yaml`。
- GGUF Q4_K_M（约 6~7GB，才可能整模驻留 8G 显存）仍未下载、未验画质。

## 2027-01-01 出图提速：先量再改，冷启动才是"二十分钟"的真凶（#429）

### 一、用户的判断和实测对不上，先量

用户口径：**"单张脸锁图画二十多分钟，慢过一切环节"**。先不猜，直接在同一台机器
（RTX 4070 Laptop 8G / 65154MB RAM / ComfyUI 0.45.2）上把同一条链路拆成四档跑：

`backend/data/_probe_qwen_speed.py`（脸参考 + 同一提示词，只改步数 / NAG / LoRA / 分辨率）

| 档 | 步数 | NAG | Lightning LoRA | 分辨率 | 首次（冷） | 第二次起（热） |
|---|---|---|---|---|---|---|
| A 生产现状 | 25 | on | — | 848 | 152.3s | — |
| E | 25 | on | — | 768 | 132.4s | — |
| B | 4 | on | ✓ | 848 | **378.3s** | **32.1s** |
| C | 4 | off | ✓ | 848 | **450.3s** | **20.1s** |
| D | 4 | off | ✓ | 768 | 40.4s | — |
| F | 4 | on | ✓ | 768 | 32.1s | — |
| G | 4 | off | ✓ | 704 | 16.1s | — |

两个反直觉的数字，直接改写了结论：

1. **B/C 第一次 378/450 秒、第二次 32/20 秒** —— 差 14 倍，**同参数、同模型**。
   差别只是"这一进程里第一张图"。ComfyUI 日志给出了原因：
   `Model QwenImage prepared for dynamic VRAM loading. 19483MB Staged`
   —— 19.5GB 的 fp8 底模要塞进 8GB 显存，首次出图要把权重从磁盘读进内存再逐层换页。
2. **A（25 步 848）只要 152 秒**，不是二十分钟。

所以"单张脸锁二十分钟"是**三笔开销叠加**，不是采样本身慢：

| 开销 | 量级 | 触发条件 |
|---|---|---|
| 冷启动 stage 19.5GB | **330~450s** | ComfyUI 刚起 / 崩溃被守护拉起 / 换模型档 |
| 单张锁脸（旧的 25 步） | 152s/脸 | 两人镜 ×2 |
| 后端 900s 保护与 GPU 脱钩 | 整单重来 | 任务被标 `interrupted`，ComfyUI 却还在算，再点一次就叠在队尾 |

### 二、改动一：锁脸改走 4 步蒸馏档（默认开）

本机早就有 `loras/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors`，
只是从没接到锁脸这条链路上。改动在 `backend/app/services/face_lock.py`：

- 新增常量 `FACE_LOCK_STEPS=25`、`FACE_FAST_STEPS=4`、`FACE_FAST_LORA=…Lightning-4steps…`、
  `FACE_LOCK_FAST=True`；
- `_lock_one(..., fast=)` 按档位动态挂一个 `LoraLoaderModelOnly`（节点号 `30`，模板里没有这条），
  把 `KSampler.model` 从 NAG 节点改指到 LoRA 节点，`steps=4`、`cfg=1.0`、摘掉 `NAG` 节点；
- 成片档（`fast=False`）完全维持旧行为，随时可回退；
- meta 里多记 `quality=fast|final`、`steps`、`lora`，方便日后回溯某张图是哪档出来的。

**真实链路实测**（`backend/data/_p47_lock429.py`，P47 ep2 s4 = shot 588，
脸框 340×587、裁片 768、denoise 0.65，同一张底图先后跑两档）：

| 档 | 耗时 | 与成片档的整图像素均差 |
|---|---|---|
| 4 步快档 | **27.5s** | **0.72 / 255** |
| 25 步成片档 | 43.6s | — |

0.72 的均差意味着**肉眼看不出这是两张不同的图**（对比图 `docs/img/_probe429/lock_ab.png`：
底图 / 快档 / 成片档三格，连额头那道反光瑕疵两档都一起修掉了）。
所以快档不是"降级凑数"，而是同画质的更短路径。

> 为什么探针 5 倍、真实链路只有 1.6 倍：探针裁片是 848×848，真实链路的脸框经
> `_square_crop`（1.7 倍脸框）后被原图宽度卡在 768。分辨率越高，8G 卡上的换页惩罚越陡，
> 848 那档的 5 倍差正好是"显存阈值"的副作用。

### 三、改动二：把冷启动挪到"人不看图的时候"

新增预热能力（只在权重层面付一次钱，不产出成品图）：

- `face_lock.warmup(comfy, side=384)`：上传一张灰图 → 挂 4 步 LoRA 跑一张 384 的小图，
  让 19.5GB 底模 + TE + VAE + LoRA 全部进显存/内存缓存；
- `POST /api/comfy/warmup`：派一条 `comfy_warmup` 任务，进度走任务栏；
- 后台配置弹窗「重启 ComfyUI」旁边加了 **🔥 预热快档** 按钮（`frontend/src/App.jsx`），
  title 写明"冷启后第一张 330~450 秒、之后 20~30 秒"。

### 四、改动三：别让"视频加速治理"把图像蒸馏 LoRA 一起关掉

`backend/app/adapters/comfyui_adapter.py` 里有一段"加速方法"治理：面板上关掉
`enable_video_step_lora` 时，会把工作流里所有 `LoraLoaderModelOnly` 的强度置 0 并把
`KSampler.steps` 抬回 20。它原来只豁免文件名带 `moss` 的文字渲染档——于是图像档的
Lightning LoRA（Qwen-Image / Qwen-Image-Edit）会被这条治理**静默旁路**，
刚好把刚做好的提速抹掉。现在按文件名豁免 `moss` / `lightning` / `qwen-image` 三类。

### 五、顺手治掉快档带来的新缺陷：贴回方块接缝（#429b）

快档跑通后端到端验证后，产物 `p47_s4_first_00010_lock.png` 出现一块**明显的矩形贴块**：
脸和锁骨之间的下半部分整体亮度不同，腰侧一道直角边，像把一张脸"贴"上去。

定位（读 `_paste_back`）：蒙版是按脸框算的椭圆，纵向 `by-0.55h ~ by+1.42h`。
s4 的脸框 412×522 → 椭圆高约 1029px，而重绘裁片只有 768px（`_square_crop` 取 1.7× 脸框、
还要被原图宽高钳制）。**椭圆上下沿都跑出裁片，被裁片边界切成直线**，直线两侧一边是
"重绘后"、一边是"原帧"，于是接缝是方块而不是弧线。25 步档一直用同一段代码，只是
s4 这种机位（脸大、机位低）第一次把它暴露出来。

第一次修（`_edge_fade()`：给蒙版四边乘 12% 线性斜坡）**没治好**——重跑后仍能看到硬边，
因为淡出带压在裁片边界上，边界处是被"裁"出来的直边，不是渐变能盖住的。

真正的修法（`face_lock.py` 的 `_paste_back`）：**让椭圆整个装进裁片**，而不是靠事后淡出。

- 椭圆宽高先按 `side - 2*pad`（pad = 6% 边长）夹一次；
- 椭圆中心从脸框中心算出来后再夹进安全区，保证 `cx±w/2`、`cy±h/2` 都在 `[pad, side-pad]` 内。
- 脸本来就在裁片中央（`_square_crop` 以脸为中心裁），缩一点仍完整盖住五官。

像素级验收（干净底图 `p47_s4_first_00010_.png`，脸框 412×522、裁片 `[0,331,768]`、4 步 17.1s）：

| 检查项 | 结果 |
|---|---|
| 裁片上边界 y=331 行平均绝对差 | **0.00/255** |
| 裁片下边界 y=1099 行平均绝对差 | **0.00/255** |
| 全图最大行平均差（出现在眼鼻区，正常重绘区） | 13.4/255 |

即裁片边界处**一个像素都没变**，只改了脸区。对比图 `docs/img/_probe429/seam_ab.png`
（左＝底图，中＝旧版 337 产物，可见腰侧方块与上下亮度差，右＝修复后无痕）。

顺带把 s4（shot 588）的 `first_frame_path` 换成修复后的
`p47_s4_first_00010_lock_fix.png`——**必须换干净底图重跑**，已烘焙旧接缝的 `_lock.png`
再锁一次只会把缺陷叠加。

### 六、本轮没做的（说清楚，别当已解决）

- **首帧主通道（`img_qwen_image` int8 13.5GB / Edit-2511 fp8）本身没提速**：本轮只治了
  "锁脸"这一环。要在首帧也上 4 步档，需要先验 `qwen_image_2.1` 系列的 Lightning LoRA
  在 9:16 竖图上会不会糊字/糊手。
- **后端 900 秒保护与 ComfyUI 实际状态仍然脱钩**：任务超时被标 `interrupted` 后
  ComfyUI 可能还在算，这条"幽灵任务"会拖慢下一单。属既有问题（adapter 里已有
  `_abort_prompt` 兜底），本轮只记录，未改判定逻辑。
- **GGUF 量化档没试**：`qwen-image-edit-2511-Q8_0.gguf` 仍在 10GB 级、8G 显存照样换页，
  真正能"整模驻留"的是 Q4_K_M（约 6~7GB），要下载（走 hf-mirror）并验画质，未做。


### 一、问题：给 schema 加了键，模型两次重拆都不填

#428 给 `SHOT_SCHEMA` 补了 `screen_direction`，还在拆解「要求」里写成了硬性必填。
用户同意后重拆 ep2（`pace=slow&target_seconds=60`）验证，结果是：

| 轮次 | 9 个正片镜里 `screen_direction` 有值 |
|---|---|
| 重拆 ①（只加 schema 键） | **1/9** |
| 重拆 ②（再加"每镜必填 + 正例 + 反例"要求） | **1/9** |

抓任务的 `result_json` 看 LLM 原始输出，**连这个键都不出现**——不是后处理清空的，
是模型直接忽略了它。对照：`axis_left/axis_right` 稳定 9/9 全填。

结论（这条比任何机制都重要）：**对 40+ 字段的 JSON，本地模型只会输出它"认得"的子集；
新增低频键，光加 schema 和必填要求都推不动。** 能推得动的只有两种：
① 已有稳定字段派生出新字段；② 事后确定性计算。

### 二、解法：由轴位派生

"谁在画面左边、谁在画面右边"本身就把视线方向定死了（三镜头法：左看右、右看左），
所以 `direction_rules.derive_screen_direction(cast, axis_left, axis_right)` 直接算：

- 两人及以上同框 → `both_face_each_other`；
- 单人镜、此人在轴上左侧 → 对手在右 → `facing_right`；
- 单人镜、此人在轴上右侧 → 对手在左 → `facing_left`；
- 单人镜、此人不在轴位上（群像场/被围观）→ 兜底 `facing_right`
  （这句在出图里的作用只是"别看镜头"，方向猜反好过留空）；
- 空镜/卡 → 空。

接三个入口：拆解落库（`screen_direction=` 表达式）、重组装字典（老数据兜底）、
一次性回填脚本 `backend/data/_p47_backfill428.py`。

### 三、顺手修掉一个反向 bug：写对 `both` 反而被判缺失

`direction_rules._dir_of()` 只认 `left` / `right` 两个词，而 `both_face_each_other`
里两个词都没有 → 返回空 → 审计把"双人镜写对了 both"报成"没写视线"。
回填后 ep2 有 5 个 both 镜全被误报。现在先认 `both` / `each_other` / `对视` / `互看`，
`away` 也算"有声明"。

### 四、ep2 三次对比（同一集，逐轮验证）

| 指标 | #427 老数据 | 重拆①（加 schema） | 重拆②（加必填） | 重拆②+回填 |
|---|---|---|---|---|
| 正片镜 / 时长 | 10 / 59s | 9 / 54s | 9 / 54s | 9 / 54s |
| 缺视线 | 8 | 8 | 8 | **0** |
| 双人镜单方向 | 1 | 1 | 1 | **0** |
| 跳格 | 2 | **0** | 1 | 1 |
| 无建置镜场 | 1 | **0** | **0** | **0** |
| 缺动机 | 6 | 5 | 4 | 4 |
| beat 回退 | 0 | 2 | 1 | 1 |
| 开场 30 秒冲突 | 无 | s1 命中 | s1 命中 | s1 命中 |
| `shot_guard` errors | 0（含 4 条假错误） | 0 | 0 | 0 |

读法：

- **提示词层的改动是真生效的**：跳格 2→0、无建置镜场 1→0、开场冲突从"没有"变成 s1 命中——这三条都是 `CUT_BLOCK` / `RHYTHM_RULES` / `_cut_rules` 直接管出来的；
- **只有"新增字段"这一个是推不动的**，所以走派生；
- **beat 回退是新暴露的问题**（s7 标 hook，s8 又回 pressure）：已加"hook 只许给本集最后一镜"的硬要求，但模型仍未完全遵守，留作下一轮；
- `camera_motivation` 4/9 仍是缺陷，同一类问题（靠模型自觉），下一轮考虑同样从 `camera_move + framing_start/end` 派生。

### 五、出图验证：本机 Qwen edit 单张 >15 分钟，被 900 秒任务超时打断

按"出图对比一镜就能看出视线"的计划给 ep2 s4（单人镜、`facing_left`、林霄自语"三年了"）
出首帧，ComfyUI 侧 GPU 100%、7.5/8GB 占用，**15 分钟仍在采样**，后端 900 秒保护把它标成了
`interrupted`。这是 8GB 卡跑 Qwen-Image-Edit 脸锁档的既有性能问题（不是本轮引入），
视线句是否真被画进图里，**本轮未取到图证**，列为下一步。

## 2027-01-01 学导演/编剧思维：轴线与视线审计 + beat 只许前进（#428）

### 一、问题

用户原话："从网上学习导演思维和编剧思维"。前几轮已经把方法论写进了提示词
（`director_thinking` 五问、`RHYTHM_RULES` 的 beat 序列与钩子四型），但成片仍然"每一镜都是脱节的"。
本轮判断：**缺口不在提示词，在没人校验 LLM 有没有照做**——提示词写得再全，模型漏填也没人拦。

只读取证（P47 共 56 镜，字段填充率）印证了这个判断：

| 字段 | 填充 | 说明 |
|---|---|---|
| `beat` / `cut_reason` / `light_baseline` | 50/56 | 提示词里要求的都填了 |
| `camera_motivation` | **18/56** | "这一刀为什么存在"大半没写 |
| `axis_left` / `axis_right` | 38/56 | 双人镜才写，正常 |
| `axis_cross` | **0/56** | 从没声明过越轴 |
| `screen_direction` | **2/56** | 见下，是硬缺口 |
| `composition_anchor` | 2/56 | |
| `contact_kind` / `scene_intent` / `blocking` | 0/56 | |

根因找到了：`SHOT_SCHEMA` 里**根本没有 `screen_direction` 这个键**，模型无处可写；
而写库处 `script_service.py:10150` 早就写了 `screen_direction=sh.get(...,"")`。
属于"字段有、schema 没、永远为空"——提示词里再怎么强调"要写视线"都不会生效。

### 二、学到什么（详见 `docs/craft-notes-direction-writing.md`）

**导演侧**

- **轴线规律**：关系轴线 = 两人连线，机位只能在连线一侧 180° 内；越到另一侧就是越轴，画面里两人会"都朝同一边"，观众瞬间失去方位。
- **三角形原理 / 三镜头法**：总角度（顶角主机位，两人同框，A 在左 B 在右）→ 外反拍（过肩，一正一背）→ 内反拍（单人，对画外对手）→ 骑轴（主观）→ 平行（侧面）。对话戏就在这几个机位里轮换。
- **视线匹配**：A 看右，切到 B 必须看左；两人都不许看镜头（看镜头 = 打破第四面墙）。
- **顺接**：相邻两镜同景别同角度，剪起来像跳格；每换一镜至少改景别或改角度，或切在动作上。

**编剧侧**

- **beat = 变化瞬间**（决定 / 揭示 / 权力转移），不是"一场戏"。一场戏里没有 beat 就该删。
- **竖屏短剧工艺**：单集三段——前 30 秒冲突落地（不许交代环境）、中段一句比一句狠（不许原地打转）、末 30 秒把高潮**切开**。
- **集末钩子五型**：动作中断 / 信息差 / 选择 / 反转 / 证据。归不进任何一型的，只是"暂停"，不是钩子。
- **静音测试**：关掉声音看前几秒，能不能说出"谁想要什么、卡在哪"。说不出来，这一集靠台词硬撑。

### 三、落成什么

新建 `backend/app/services/direction_rules.py`（约 330 行），把上面每条变成可算的判据：

| 编号 | 判据 | 级别 |
|---|---|---|
| D1 | 相邻两镜同景别 + 同机位（跳格） | warn |
| D2 | 双人镜 `screen_direction` 写成单方向 | warn |
| D3 | 同场同人反向视线且没写 `axis_cross`（越过轴线） | **error** |
| D4 | 缺 `camera_motivation` / 缺 `screen_direction` | 汇总 warn |
| D5 | 场次首镜不是建置镜（远景/大全景/全景/中景） | warn |
| D6 | 对话场所有镜都是同一景别 | warn |
| S1 | 前 30 秒没有可见冲突 | warn |
| S2 | 集末钩子落不进五型 | warn |
| S3/S4 | beat 缺失 / beat 回退 | warn |
| S5 | 静音测试（第 1 镜无台词且动作笼统） | warn |

配套改动：

1. `SHOT_SCHEMA` 新增 `screen_direction`（`facing_left|facing_right|both_face_each_other|away`）。
2. `director_thinking.CUT_BLOCK` 追加【#428 轴线与视线】①–⑤。
3. `RHYTHM_RULES` 追加【#428 beat 只许前进】【#428 集末钩子必须落一型】【#428 静音测试】。
4. `_staging_seg`：单人镜仍**不**写轴位（#411 的结论保留），但按 `screen_direction` 注入
   `looking toward frame right, the person he is talking to is off-frame on the …`，
   否则模型默认画成直视镜头。
5. 重组装字典补 `screen_direction`（否则从库里重组装时拿不到视线）。
6. `shot_guard.check()` 新增第 ⑨ 段，`stats["direction"]` + `report()` 增一行汇总。

### 四、实测基线（改前，`backend/data/_p47_direct428.py`）

| 集 | 镜数 | 缺动机 | 缺视线 | 跳格 | 无建置镜场 | 平景别对话场 | beat 回退 |
|---|---|---|---|---|---|---|---|
| ep1 (135) | 23 | 15 | 23 | 0 | 1 | 1 | **8** |
| ep2 (136) | 10 | 6 | 8 | **2** | 1 | 0 | 0 |
| ep3 (137) | 17 | 11 | 17 | 0 | 1 | 0 | 1 |

- **ep1 的 8 次 beat 回退**就是"原地打转"的机制证据：beat 被当气氛标签在填。
- **ep2 两处跳格**（s5→s6、s9→s10 都是中景/平视）是合镜前的产物，剪起来像跳帧。
- 每集都有 1 个场次用近景开场，跳过建置镜——观众还没看清空间就开始对话，后面每一镜都像悬空。

### 五、顺手修的假缺陷：慢档被 3 秒红线误杀

`director_vocab` 的"无台词镜 ≤3 秒"红线是 std 档的拍板结论，但 #426 放开 slow 档（6-8 秒/镜）后没同步，
导致 ep2 十镜里稳定刷出 **4 条假错误**，把真问题淹掉。

改法：`audit_shots(rows, *, silent_max=0)`，`shot_guard` 用**本集非卡镜的中位镜长 ≥5.5 秒**判为慢档，
红线放到 8 秒并**降级为提示**（慢档的 6 秒静场镜是档位口径，不是缺陷）；std 档仍守 3 秒。

实测：ep2 errors **4 → 0**；ep1/ep3（中位 3 秒）不受影响，仍报 8 / 4 条。

## 2027-01-01 慢节奏档的合镜：台词密集集 18 镜 → 10 镜（#427）

### 一、问题

#426 上了慢节奏档（6-8 秒/镜）之后，P47 ep2 这类**台词密集集**还是收不进 60 秒：
9 句台词 + 9 个无台词镜 → 抬长后 18 镜 **108 秒**，给了 `target_seconds=60` 也只能到
**14 镜 / 60 秒**，而且这 14 镜是靠"删过场镜 + 把台词镜压到 4 秒"换来的，等于把慢节奏又压回了碎切。

两处代码卡死了镜数：`shot_pipeline._trim_to_budget` 遇到台词镜就停手（`if best_s >= 100: break`）；
`shot_pipeline._merge_to_budget` 只合并"相邻且**都没有台词**"的两镜。台词镜一个都动不了。

### 二、为什么合镜是唯一不丢内容的解法

用户拍板："如果合镜有用的话，就采用合镜的方式"。核对下游链路后发现**本来就支持一镜多句**，
不用改配音/字幕：

| 环节 | 依据 |
|---|---|
| 台词解析 | `voice_service._parse_lines` 按 `[\n；;]+` 切分 → 一镜写两行 = 两句词 |
| 配音文件 | `edit_edl._lines_of` 用行号生成 `p{pid}_e{eid}_s{idx}_vo{j}.mp3` → 一镜两条 vo |
| TTS 生成 | `tts_episode` 按 `enumerate(_dialogue_jobs(...))` 逐行编号，与上表同口径 |
| 字幕 | `line_plan` 按段内 lines 顺序累加起播时间 → 两句词在同一镜里先后上屏 |

所以合镜只是"少切一刀"，声音、字幕、时长都对得上。

### 三、实现（`post_pipeline`，slow 档 + 给了 `target_sec` 时生效）

收口顺序改为 **① 合镜 → ② 删无台词过场镜 → ③ 压时长**：合镜不丢内容，压时长会把节奏压回碎切。

- `_merge_for_pace(shots, target_sec, target_shots)`：停止条件是**时长和镜数都装得下**
  （镜数上限 = `target_shots × 1.15`，60 秒 slow 档 ≈ 9 → 上限 10）。只压时长的话会出现
  "59 秒却有 12 镜、每镜 5 秒"的假收敛。
- `_pick_merge_pair` 挑选规则（代价小者优先）：
  - 两镜都无台词（0）< 一有一无（1）< 两镜都有台词（2）——先合零风险的，台词镜最后才动；
  - **宿主永远是有台词的那一镜**：台词必须落在看得见说话人的景别上；
  - **一镜最多两句台词**（`_MERGE_MAX_LINES=2`）：合到四句就成"一镜到底"，画面十几秒不动、
    声音一直说，比碎切更难看（预演时踩过：一镜 4 行台词 12 秒）；
  - 合并后时长上限 12 秒；**不跨场**；**本场首镜不许被吃掉**（吃了建置镜，场与场之间变硬跳），
    本场末镜可以并入（动作留着，时间点不丢）；
  - 两句词**不是同一人**说的 → 景别退到中景（越肩双人），否则一镜里"执事说完林霄接话"
    全落在一张近景脸上，另一个说话的人根本没入画。
- `_merged_sec`：正文 3 字/秒 + 1 秒起拍 + 每多一句 1 秒呼吸，夹 6~12 秒。
- `_shrink_to_target` 的台词镜下限从**写死 4 秒**改成 `_dlg_min_sec()`（4 字/秒 + 起拍 + 呼吸）：
  合镜后一镜两句词 30 字以上，压到 4 秒就是 7 字/秒，配音必然溢出画面。
- `_renumber`：合镜/删镜后重排镜号，**正片从 1 起、片头卡固定 0**（`episode_cards` 的约定）。
  第一版写成 0 起，重拆后 open 卡和 s1 撞了同一个 idx=0，落库两条同号记录。
- `apply_pace` / `finalize` 新增 `target_shots` 透传，`script_service` 拆解时传已算好的 `_tsh`。
- 提示词层（`_cut_rules`，slow 档）：新增第 16 条「慢节奏·一镜两句」——同一场景的连续对话
  可并进一镜，`dialogue` 写两行，不同角色时用中景。让 LLM 一开始就别拆那么碎。

### 四、实测

| 场景 | 改前 | 改后 |
|---|---|---|
| ep2 老分镜（18 镜 / 9 句台词），零 LLM 预演 | 14 镜 / 60s（压了 8 镜） | **10 镜 / 60s**，合镜 8 刀，压 4 镜 |
| ep2 真重拆（`pace=slow&target_seconds=60`） | 18 镜 / 63s | **10 镜 / 59s**（LLM 侧直接产出 3 处一镜两句） |
| 极端合成集（12 句台词 + 6 空镜） | 18 镜 / 72s | **6 镜 / 66s**，并如实报 `pace_over_sec=6` |

极端集的 6 秒欠账是**物理上限**：12 句 × 20 字 = 240 字，3 字/秒就要 80 秒，60 秒装不进去。
程序不硬压，只在报告里写明超了多少——压下去配音就会溢出到下一镜。

### 五、顺手修的既有缺口

`edit_edl._lines_of` 原本用 `_parse_lines` 的**原始行号**去要 `vo{j}.mp3`，而 TTS 是按
`_dialogue_jobs`（滤掉「（无）」和纯标点行）编号的。P47 ep2 s9 台词是「执事（审视）：...」，
TTS 跳过不生成 vo0，成片却来要 `s9#vo0` → 直接报"缺少配音文件"。改成同用 `_dialogue_jobs`。

### 六、真链路验收（P47 ep2，重拆 → 首帧 → 配音 → 成片）

| 环节 | 结果 |
|---|---|
| 重拆（task 325） | **10 正片镜 + 片头/片尾卡**，6/6/6/6/6/6/5/6/6/6 = **59 秒**；LLM 自己写出 3 处一镜两句（s2 林霄+弟子、s5 执事+林霄、s10 林霄+黑影） |
| 首帧（task 326/329–332） | 10 镜全部出齐；s2/s5/s6 三处双人镜因缺立绘先失败，补 `_mc_ok` 前置判定后降级整镜单图通过 |
| 配音（task 327） | 8 条 vo：s2/s5/s10 各 `vo0`+`vo1`（**一镜两句 → 两条音轨**），s6 的「...」按新口径跳过 |
| EDL（`_p47_apply426.py 136`） | **12 段**：s1 在前、片头卡（1s）其后、片尾卡（3s）收尾 |
| 成片（task 333） | **60.67 秒**，12 段静图运镜兜底（本集没有视频） |

成片抽帧（5×5）：`docs/screens/427_ep136_overview.jpg`；
一镜两句在成片里的样子（s2 逐秒 6 格，字幕「无事」→「对不起！」先后上屏、画面不切）：
`docs/screens/427_one_shot_two_lines.jpg`。

### 七、本轮发现、尚未修的两条

1. **全景单人镜会画出"实体人 + 同人巨大半透明叠影"**：ep2 s3（`p47_s3_first_00017_.png`）
   白底、场景词（封闭内景 / 火把 / 体积雾）整段失效。提示词里
   `the figure is small and takes up less than one third of the frame height, the whole figure
   from head to feet entirely inside the frame` 与"资产板/立绘"式构图同构，模型按立绘结算。
   下一轮单独做 A/B（打印 ComfyUI 实参 + 关掉这句与改成中景两条对照）再定口径。
2. **合镜必然造出双人镜，而双人合成通道要求双方都有立绘**：弟子 / 执事 / 黑影三人没有立绘，
   `_mc_ok` 会跳过合成、降级整镜单图（日志 `[#427] sN 跳过双人合成`）。画面可用，
   但不是设计要求里的"越肩双人"。补齐立绘后重出即可。

## 2027-01-01 借鉴《AI 漫剧 28 天流程》：慢节奏档 / 钩子镜先行 / 片尾钩子句（#426）

### 一、来源与对比

用户给了 8 张《AI 漫剧 28 天流程》（28 天排期 + 步骤一写剧本 / 二设人设 / 三画分镜 / 四做画面 / 五剪视频），
要求"对比现有流程，看哪些集成进来"。逐条比对后落到 `docs/process-borrow-plan.md`，用户拍板六项：

1. 加「慢节奏 6-8 秒/镜」档；
2. 片头改「钩子镜 3 秒 → 卡 1 秒 → 正片」；
3. 片尾加钩子句；
4. 出图按场景分组；
5. 场景基准样张门控（默认关）；
6. 角色随身物锚。

三处**方向相反**，且都指向"每镜脱节"：单镜 6-10 秒 vs 3-6 秒；前 3 秒抓人 vs 剧名卡；
结尾留钩子 vs 只有"未完待续"。

### 二、慢节奏档（`POST /episodes/{eid}/breakdown?pace=slow`）

- `post_pipeline`：新增 `PACE_STD/PACE_SLOW`、`_PACE_SEC`（远景 8 / 全景 7 / 中景 7 / 近景 6 / 特写 6）、
  `apply_pace(shots, pace, target_sec)`；`finalize(shots, pace, target_sec)` 透传；`report()` 增三行披露。
- 台词镜时长 `ceil(正文字数/3)+1`，夹在 6~10 秒；`card_kind` 非空的卡镜整体跳过。
- `_cut_rules`：slow 档把 `CUTTING_RULES` 第 10 条"每镜头3-6秒"整条替换为"每镜头6-8秒（每分钟 6-10 镜）"，
  `_tsh` 换算均长 3.3 → 7.0（60 秒 ≈ 9 镜）。
- 收口阶梯（`_slim_for_pace` / `_shrink_to_target`）：删无台词过场镜（insert/transition/atmosphere、
  非本场首末）→ 压无台词镜到 3s → 最后才压台词镜到 4s。台词镜永远排最后压，因为删一句词配音就对不上。

| 实测 | ep2 慢节奏档 |
|---|---|
| 抬长后 | 18 镜 / 108s（一集两分钟） |
| 给 `target_seconds=60` 后 | 14 镜 / **60s** |
| 落库时长形态 | 无台词 3s、台词 4s，`qc_note` 带 `节奏:慢节奏(3→7)` |

### 三、钩子镜先行 + 片尾钩子句

- `episode_cards.OPEN_SEC` 3 → **1**。
- `edit_edl.hook_first(clips)`：片头卡从第 1 位挪到第 1 个正片段之后；`build()` 与 `edit_render` 都过一遍，
  已存 EDL 也生效。配音/字幕按段序累加，自动跟随，无需 offset。
- `export_final`（直拼路径）同样重排 `segs`（ep1 重导才发现：无 `final_ep{eid}_edit.mp4` 时导出走老路径）。
- `_hook_line()`：片尾卡底部加"末镜原句"当钩子（优先台词，没有则取可见动作，截 18 字），
  只从本集已有文字里取，不编新剧情。

**验收**：`final_ep135.mp4` 76.00s；前 6 秒逐秒帧 = `s1` 画面 ×3 → 集数卡 ×1 → 正片；
片尾卡显示「林霄的眼睛聚焦在前方，眼部肌肉收缩……」。
截图：`docs/screens/426_head_hook_order.jpg`（开场顺序）、`docs/screens/426_full_overview.jpg`（全片 5×5）。

### 四、另外三条

- `pipeline_service.batch_frames`：不走链式接力时按 `scene_no` 分组出图；`gate_per_scene` 每场只出 1 张样张（默认关）。
- `_breakdown_scene` 新增 `carry_accessory` 必填规则（随身物锚），复用 #420 的"固定识别点每镜必带"通道。
- `CUTTING_RULES` 第 15 条「开场钩子·硬约束」：第 1 镜必须是"人物已处在麻烦里"的瞬间，3 秒。

### 五、已知缺口（未在本轮修）

镜数预算在"台词密集"的集上收不住：`_trim_to_budget` 遇到台词镜就停手（删词会毁配音），
`_merge_to_budget` 只合并"相邻且都无台词"的镜。ep2 因此从 18 镜只降到 14 镜。
要真正做到 60 秒 / 8-10 镜，下一条路是**合镜**（把两句台词并进一镜，6-8 秒装得下），
或从剧本层压台词密度。已写进 `docs/process-borrow-plan.md` 的"下一步"。

---

## 2027-01-01 把"灰底正面胸像"换回场景：改拍法而不是改提示词（#425g）

### 一、现象与四次无效尝试

#425c 贴脸镜换机位后，ep1 的 9 镜已出侧脸带环境，但 s3 / s7 始终是灰底正面胸像：

| # | 尝试 | 结果 |
|---|---|---|
| 1 | 往 image_prompt 追加 45 度变体句 | 下一次出图重组装把追加句覆盖掉，无变化 |
| 2 | `camera_angle=侧45` | 出图后字段被写回「平视」，仍是正面 |
| 3 | 改 `_SIZE_ANCHOR["特写"]` 近景脸锚句（shot_service 4182 行） | 无变化 |
| 4 | `camera_angle=斜角` | 仍正面，字段又写回「平视」 |

### 二、根因

两镜卡面动作分别是「脸部特写，瞳孔闪过血色」「身体前倾，头部朝下」，都判为单人贴脸镜：

```
_face_anchor_loose() 不带过肩/侧/背/仰/斜 → init = 角色定妆照（正脸棚拍）
portrait_anchor_denoise = 0.80 → 30° 内偏转与定妆照几乎重合 → 模型原样保住灰底
```

而 #412 明确记录「平视正面镜必须用定妆锚，否则会出人站海边全景」，所以这条链本身无法靠调参解决。

### 三、改法：换拍法，撤掉"贴脸"

| 镜 | 旧卡 | 新卡 |
|---|---|---|
| s3 | 近景/平视/「脸部特写，瞳孔闪过血色」 | 中景/侧45/「撑起半个身子，抬头望向崖顶，眼中血色一闪，身后翻涌黑色海浪」 |
| s7 | 近景/低位/「身体前倾，头部朝下」 | 中景/斜角/「单膝跪地向前倾身，一手撑住岩壁，云雾从崖下翻上来裹住他」 |

出图日志确认分支已切换：`init=场景资产图，denoise 0.92，构图承接`。
两镜一次出对：s3 蹲起半身 + 断魂崖全景 + 巨浪 + 岩壁符文；s7 中景跪姿 + 符文石柱 + 海雾。
脚本 `_p47_fix37.py`（预演/`--apply` 两态）留档。

情绪没丢：s4 本来就是红瞳特写，中景抬头 → 眼睛特写比"两张脸切脸"更顺。

### 四、附带两条硬坑（写进 issues）

- **新说话人必须先有音色**：重拆后 ep1 多出「长老乙」，无 characters 记录 → `tts` 整集失败 →
  `export-final` 报「缺少配音文件 s5#vo0、s8#vo0…」。edge 侧可用中文男声仅 yunjian/yunxi/yunyang/yunxia
  （`zh-CN-YunyeNeural`、`zh-CN-YunfengNeural` 返回空音频，连试 3 次后任务失败）。
- **静图 kenburns 兜底会掩盖缺口**：`export-final` 返回里 `motion.video` 才是真视频数，
  本次为 6 视频 + 18 静图运镜（78.1s / 24 段 / 7 条字幕 / s17 跳过）。

### 五、显存账（未解，留给下一轮）

4 秒 / 107 帧的 i2v 镜在 8G 卡上 25 分钟才到采样 1/4（显存 7449/8188MB 持续换页），
已把 `shots.duration` 全改 3 后重发，仍按 4s/107 帧发出 —— 视频帧数不由 `shots.duration` 决定，
取值点未定位。当前成片里 18 镜仍是静图运镜。

## 2026-12-31 分镜层根治"每镜脱节"：动作↔景别契约 + 尺度阶梯执法（#425）

#424 修的是成片链路（转场分档 / J-cut / 音画同源），但看片仍会觉得"每一镜是独立的"。
把 ep1 的 8 个镜摊开数：**6 个中景**，动作写的是「胸部起伏 / 瞳孔收缩 / 嘴唇微张 / 咬牙」。
中景拍微表情，i2v 画不出来，模型只能让人物站定摆姿势——每镜一张定妆照，接起来必然是幻灯片。
这是生成层的病，剪辑救不回来。

### 一、外部口径（这次查证的三条，直接落进规则）

| 口径 | 来源要点 | 落点 |
|---|---|---|
| 景别递进 | 同场景按 远→中→近→特 推进，**禁止横向反复**（远—近—远），连续同景别是"AI 味"头号来源 | `enforce_scale_contract` 的阶梯层 |
| 动作接戏 > 转场特效 | 参考样片的平滑靠"动作中途切 + 视线匹配 + 尺度跳变"，不靠叠化 | #424 的 transition 分档 + 本节的尺度跳变 |
| match cut 量化 | 切点至少保住 3 个共享视觉变量（中心位置/轮廓尺度/光向/视线），最多改 2 个 | 尺度阶梯就是"轮廓尺度"这一项的强制 |

### 二、代码（确定性，不靠 LLM 自觉）

`post_pipeline.py` 新增 `action_kind()` + `enforce_scale_contract()`，在 `finalize()` 里紧跟
`open_first_size()` 之后跑（必须在 framing_start 派生、槽位同步之前，否则执法结果进不了提示词）：

1. **动作分类**：`body`（位移/大肢体：走/转身/跪下/拔剑/推门…）、`part`（只有手/指/掌在动）、
   `face`（瞳孔/嘴唇/咬牙/呼吸/颤抖…）、空（判不出，不动）。
2. **双向契约**：`face` 却给了中景及更松 → 一步收到 **近景**；`body` 却给了特写 → 放到 **中景**。
   一次到位（慢吞吞一档一档挪，这一集照样废）；总改动量封顶半集，防某类动作扎堆时全片重排。
3. **尺度阶梯**：同场景相邻两镜同景别 → 按动作类型定向拉一档（面部往近、肢体往远），
   用"上一镜最终值"当游标，三连中景不会把后两镜拉成同一档。
4. **豁免**：卡片镜、插入镜、换场镜；`establish` 只在真用着全景/远景时豁免——
   P47 s15 标着 establish 却是「中景 + 嘴唇张开说话」，那根本不是定场，是任务标错，照查。
5. **转场重标**：景别改了，`match_cut / 硬切` 的判定依据（尺度差）也跟着变，
   所以 `finalize` 之后重跑一遍 `shot_grammar.apply()`（幂等，按当前语义重算不在旧值上累加）。

`CUTTING_RULES` 补 **第 14 条·动作可见性硬约束**：每镜必须有拍得出来的可见动作
（位移 / 大肢体 / 可读物件变化）；"瞳孔收缩、嘴唇微张"这类亚秒微表情**不算动作**，
只能作为可见动作的伴随出现，且这类镜必须是近景/特写、不许中景以上。

### 三、零成本取证（先算账再动手）

`backend/data/_p47_scale_probe.py` 拿 ep1 现成 18 镜跑一遍执法，**改 6 镜（33%）**：

```
前: 全景 中景 特写 全景 近景 全景 远景 全景 中景 中景 近景 中景 中景 近景 近景 中景 中景 全景
后: 全景 近景 特写 全景 近景 全景 远景 全景 中景 中景 近景 近景 特写 近景 特写 近景 特写 全景
```

s1（胸部起伏·中景）、s11（瞳孔收缩·中景）、s12（嘴唇微张·中景）、s15（说话·中景）、
s16（眼睛聚焦·中景）全部收成近景/特写；s5（全景·崖上颤抖·狂风）保留全景——它是环境镜，不是表演镜。

### 四、重拆 ep1（task 281，25 镜 / 86 秒素材）

| | 旧（18 镜） | 新（25 镜） |
|---|---|---|
| 中景占比 | 6/18 = 33% | 5/25 = 20% |
| 中景拍微表情 | s11/s12/s15/s16 | 0 镜（全部近景/特写） |
| 尺度节奏 | 全景-中景-特写-全景-近景-全景-远景…（横向反复） | 中景-中景-近景-特写-近景-特写-近景…（单向递进） |
| 动作可拍性 | 「瞳孔收缩」「嘴唇微张」占多数 | 「身体蜷缩在悬崖边」「脚迈出雾气」「抬手，指尖轻触灵气」 |

### 五、顺手抓到的真缺陷（#425b）

重拆后**旧画面资产按 idx 被继承到新分镜上**：旧 s3（全景·林霄站立）的立绘视频挂到新 s3
（近景·脸部特写），16 条旧片全错配，成片里人人对错镜。修法：`persist_shots` 的继承加
**动作签名**（去标点前 12 字）+ 景别双条件，内容变了就当新镜重出，并在日志里列出丢弃了哪几镜。

### 六、验收第一轮：把"脱节"换成了"脸切脸"（#425c）

ep1 重拆成 25 镜、23 张首帧重出后摊开验收：**7 张是同一个人正面平视的胸像，背景还是灰的**。
景别对了，构图却成了证件照连排——观众看到的仍然是"一张脸接一张脸"。两个根因：

1. **机位全是平视**。这 7 镜有 6 镜 `camera_angle=平视`，整场没有任何角度变化。
2. **贴脸镜的 init 是"角色定妆照"**（`portrait_anchor_denoise 0.8`）。定妆照是正脸棚拍图，
   30 度以内的偏转与它几乎重合，模型原样保留那张灰底。

修法 `_vary_face_framing()`（`script_service`，跑在提示词组装之后、落库之前）：

| 同场景第几个贴脸镜 | 机位 | 效果 |
|---|---|---|
| 1 | `侧45` | 转 45 度，颧骨/下颌线可见，头后保留环境 |
| 2 | `斜角` + profile 句 | 纯侧脸，视线离开镜头 |
| 3 | `过肩` + 过肩句 | 从肩后拍，近肩虚化 |
| 4 | `仰拍` + 低机位句 | 机位略低于视平线，环境仍虚着 |

- 只动 `camera_angle` 为空/平视的镜；导演已写俯拍/仰拍/过肩的不覆盖。
- 计数按场景累计，空镜与非贴脸镜**不重置**（否则每插一个环境镜就退回正面）。
- 改动写进 `qc_note`：`机位:防证件照(侧45)`。

**关键坑**：往 `image_prompt` 里追加句子是无效修法——单镜出图时后端会按镜头卡重新组装
提示词，追加的句子下一次出图就被覆盖（s3 实测：改完库再出图，变体句整段消失）。
所以变体只落在**结构化字段** `camera_angle` 上，并在 `ANGLE_EN` / `ANGLE_SHORT` 新增 `侧45` 档；
改了词表**必须重启后端**，否则旧进程内存里没有这一档，`侧45` 会被当成中文过滤掉
（s3 第二版仍是灰底正面，就是这个原因）。

实跑对照（ep1）：s4 由"灰底正脸胸像"→"3/4 侧脸 + 断魂崖海浪/符文/火盆在焦外"；
s5 由"正脸中近景"→"侧脸仰望 + 全身带环境"。同一张脸仍然认得出，但不再是同一张证件照。

### 七、附带修掉的中文污染（#425c）

空镜特写兜底句「把本镜动作原文当主体」有个前提没检查：动作槽必须是英文。
P47 s6/s9/s22 的动作槽是中文原文，于是英文提示词里长出
`namely 中景/居中 巨浪拍击断魂崖岩壁`、`namely 中景居中 无主体动作`，Qwen 照抄中文。
现在含 CJK 一律不注入，退回通用兜底句（宁可没有具体主体，也不让中文进提示词）。

## 2026-12-31 成片衔接重构：转场分档 + J-cut + 音画同源（#424）

用户反馈：「成片的画面衔接不是很好，感觉每一镜都是脱节独立存在的」。查下来不是玄学，
是**拆解产出的 transition_in 从来没被成片链路读过**，加上配音/字幕按原时长累加，
一旦插入叠化就会整体错位——所以这条链路以前只能硬切。

### 一、根因三层（每层都能单独造成"像翻幻灯片"）

| 层 | 事实 | 后果 |
|---|---|---|
| 剪辑层 | 每镜 `transition_in` 明明写了 `match_cut / light_flash / dissolve / hard_cut`（ep1 里 s2–s5 match_cut、s9 light_flash、s17 dissolve），`export_final` 只读项目级 `transition_fx`，其余一律 `concat` | 整集 17 处边界全是硬切，设计了个寂寞 |
| 时间轴 | 叠化会吃掉时长，但配音 `adelay`、字幕区间、SRT 全按 `Σdur` 累加 | 不敢叠化的真正原因：一叠化字幕就偏 2–4 秒 |
| 生成层 | 8 个抽样镜里 6 个是「中景 + 固定/推」，动作写的是「胸部起伏、身体颤抖、瞳孔收缩」这类亚秒级微表情 | i2v 画不出微表情，只能摆姿势 → 每镜都像定妆照定格，机位又平，接起来必然跳 |

### 二、修法（voice_service，四件）

1. `_plan_transitions()`：按「同场景 / 跨场景 + transition_in」给每个边界定 `ov`（叠化秒数）与 xfade 曲线。
   `dissolve/crossfade` 0.45s、`light_flash` 0.28s（fadewhite 闪白）、`fadeblack` 0.40s、
   `match_cut` 0.18s、同场景没写 0.16s、跨场景 0.26s、卡片段 0.24s。
   上限取两段较短者的 35% 且 ≤0.60s，任何边界至少 40ms（消爆音，肉眼仍是硬切）。
2. `_xfade_concat()`：一条 xfade 链重编码（`settb=AVTB` 必须，否则 offset 按各自的
   1/24 与 1/12288 解释，18 段会错成一锅）。失败自动退回原 concat 路径，保证有产物。
3. **音画同源**：`cursor += dur - ov`、`shot_end` 同步缩；`_build_ambient()` 从 concat 改
   `acrossfade=d=ov`，d 与视频 xfade 完全同源——否则 18 段音频能漂 2–4 秒，海浪会和画面错开。
4. **J-cut（声音先行）**：除首段外台词起点提前 0.22s，上一镜画面还在、下一镜声音先到，
   观众被声音带着跨过切点。这是"切换不突兀"最便宜的一招，比单纯加长叠化更有效
   （叠化滥用会让短剧变得黏）。

### 三、实跑验证（P47 ep1）

- 成片 66.42s → **63.46s**（17 处叠化共吃掉 2.96s，节奏反而更紧）
- 视频/音频/母版三条时长对齐到 0.02s 内：`video 63.4667 / audio 63.4664 / ambient 63.45`
- SRT 第一条 `6.192` → `5.802`（J-cut 0.22s + 时间轴缩短），5 条台词全部与画面对齐
- 抽帧取证：s8→s9（断魂崖→仙门山脉外围）原本是硬跳，现在是 fadewhite 白闪（28–29s 处可见
  过渡帧人物半白）；跨场景边界全部带 0.26s 交叉

### 四、外部方法笔记（这次查到的、可以直接引用的口径）

- **切点要写进分镜**：「衔接方式」当必填项（动作接 / 视线接 / 遮挡接 / 声音接），五种手法里
  声音先行（J-cut）成本最低、收益最高；同一场戏运镜方向要统一。
- **景别递进**：同场景按远—中—近推进，或中—特写小幅跳，**禁止远—近—远横向反复**。
  本集 8 个抽样镜里 6 个中景，属于典型的"没有递进"，这是下一轮红线要管的。
- **match cut 的量化口径**：切点处至少保住 3 个共享变量（中心位置/轮廓尺度/光向/视线方向），
  最多只改 2 个主要视觉信息；两边提示词别堆装饰，每个多动的东西都是一次跑偏机会。

## 2026-12-31 P47 游戏CG·古装仙侠 60 集复跑：剧本/拆解/翻译六处 + 成片链路一处修复（#423）

按用户口径重跑一轮「游戏CG · 古装仙侠 · 60 集 × 1 分钟」冒烟（项目 47）。
复跑过程中挖出的缺陷：前六处是**古装题材才会暴露**的类型，第七处是**成片链路上的环境坑**，
一并在本轮修掉；拍摄阶段的四类能力边界取证后记录。

### 一、剧本层：只有表演提示的角色行变成假台词

ep1「林霄:(虚弱地喘息)」、ep2「林霄:(呼吸一滞)」——这类行没有台词正文，只有括号里的表演提示。
它落进拆解就变成一句"没有内容的台词"，分镜里出现一个张着嘴却无话的镜。

新增 `_EMPTY_DLG_RE` + `fix_empty_dialogue_lines()`，改写成动作行 `△林霄（虚弱地喘息）`。
判空必须看**下一非空行**：下一行是空行/△/【音效】/题头/另一角色行才算空台词，否则会把合法的
两行式台词误改成动作。接入 `write_episode_script` 落库前（result 增 `empty_dialogue_fixed`），
存量用 `backend/data/_p47_fix_script.py` 回填，ep1–3 各 1 行。ep1 重拆后该镜消失（19→18 镜）。

### 二、拆解层：细节镜兜底句没有主体

`_empty_shot_framing` 的最后兜底是 "the detail that carries this beat"——一句没有主语的空话，
出图等于让模型自由发挥。P47 ep1 s2/s8/s9（无 props 的细节镜）全部落到这条分支。

在 extreme close-up 之前插入一档"把 action 原文补成主体"：
`extreme close-up on the subject of this beat, namely <action>, ...`（action ≤140 字才用，
无 action 时保留旧串）。ep1 重拆后占位词命中从 3 镜降到 1 镜（剩下那镜走另一条带 action 的分支）。

### 三、古装身份词不入词表 → 两个长老同名同脸

`长老甲` / `长老乙` 走 LLM 拼音，**双双译成 "Zhang Lao"**：同一集里两个人一个名字、一张脸。

- `_ROLE_EN` 增补 37 个古装/仙侠身份词（长老/掌门/宗主/师尊/弟子/护法/执事/侍卫/家丁/宫人/
  师兄师姐师弟师妹/外门弟子/内门弟子/修士/散修/剑修/丹师/魔修/刺客/黑衣人/黑影/蒙面人/
  掌柜/小二/镖师/将军/王爷/公主/太子/御医/太监/信使）。
- 新增 `_CN_ORD`（甲→A 乙→B 丙→C 丁→D 一→1…），身份词 + 序号拼成 `Elder A` / `Elder B`。
  实测 `长老甲→Elder A`、`长老→Elder`、`林霄→""`（姓名仍走拼音，不译）。

### 四、翻译缓存把旧人名烘死 + 所有格多一个空格

改完词表仍不生效：`_zh2en_key` 的缓存盐是 `"n2|"`，整句译文里早就烘进了 "Zhang Lao"。
**没有整体升盐**——那会把 3000+ 条无关译文作废，纯 CPU 重翻一集半小时。

改为 `_name_sig(text, name_en)`：把句中出现的名字拼成 `中文=英文` 指纹，只给**含人名**的句子
追加指纹，其他句子照旧命中老缓存。两个调用点（读缓存、写缓存）都已传参。

另修 `_unmask_names`：右侧字符是 `'` 时不再补空格（原逻辑把它当"粘连字母"），
否则拼出 `Elder A 's lips`。

真链路验收：`POST /api/episodes/135/rebuild-prompts` → `{"ok":true,"shots":16}`，
s12 `Lin Xiao's lips part`、s13/s15 `Elder A opens his mouth`，全库再无 "Zhang Lao"。

### 五、同名变量覆盖：`_ROLE_EN` 定义两次

`_ROLE_EN` 在 6426 行与 8390 行各定义一次，后者静默覆盖前者 —— `_chars_in_text` 拿到的是
`str` 而不是 `tuple`，`"司机"` 被当序列迭代成单字、`"陈默"` 查不到。前者改名 `_ROLE_ALIAS`，
改 6547 行引用。这类"同一份词表抄两份"的坑与 #422 是同一个类型。

### 六、成片链路：aac 默认 coder 死循环 → 导出卡在「混入台词配音」永不返回

ep1 出完视频后导出成片，task 276 的 stage 停在「混入台词配音」0.35 **二十分钟不动**，
`final_ep135_mix.mp4` 一直是 0/44 字节，而 ffmpeg 进程还在烧 CPU（累计 1174 s）。这是
"看起来在跑、其实在死循环"的最坏形态：没有报错、没有进度、也没有超时。

逐层排除（下次遇到"成片卡住"照抄这条链）：

| 探针 | 结果 | 结论 |
|---|---|---|
| `-i 母版.mp4 -c:v copy -f null -` | 0.05 s 读完 1594 帧 | 视频/容器没问题 |
| `-i 环境轨.m4a -c:a copy -f null -` | 正常结束 | demux 没问题 |
| `-i 环境轨.m4a -c:a pcm_s16le out.wav` | 正常出完 | aac **解码**没问题 |
| `-i 环境轨.m4a -c:a aac -f null -` | 卡在 `time=00:00:02.97`，fps 从 5.5 一路掉到 2.8 | 卡在 aac **编码** |
| `-c:a aac -threads 1` / `-threads 2` | 同样卡 | 与线程数无关 |
| `-c:a aac -aac_coder fast` | 30 s 出 1.4 MB 正常文件 | 是 `twoloop` 实现的死循环 |

修法两件：

1. `voice_service._norm_ff_args()`：遍历参数，凡 `-c:a aac` 就近补 `-aac_coder fast`
   （已有 `-aac_coder` 就跳过）。`edit_render / edit_tracks / edit_export / edit_fx` 的
   `_run` 全都转调 `vs._run_ff`，所以剪辑、代理、交付预设、贴片音这些路径一并覆盖。
2. `voice_service._run_ff()` 加 `timeout=1800`，超时把 stderr 尾部塞进异常——
   "挂死"和"真失败"必须能一眼分开，这次的症状是 stderr 停在某一帧的进度行上。

修复后同一导出 15 s 完成：`final_ep135.mp4` 66.4 s / 18 段（16 条视频 + 2 段静图运镜兜底）/
31 MB / 768×1344@24fps / AAC 192k / 5 条烧入字幕，SRT 同步落盘。

### 七、拍摄阶段取证（未修，如实记录）

| 现象 | 取证 | 结论 |
|---|---|---|
| 空镜仍出人（提示词已写 "no person in frame"、负向已有 person/people/human/face） | ep1 s6/s7/s9 三镜 | Qwen 对"环境+人"的先验压倒否定词；与 #412"近景+场景不能兼得"同类，属容量问题 |
| 细微身体表演画不出（"胸部起伏、身体颤抖、瞳孔闪过血色光"） | ep1 s1 | 出图只能摆姿势，写不出"颤/闪"这类亚秒级动作 |
| 质检模型把单幅画面误判成"分格拼版" | ep1 s11 第 1 版（人眼确认是单幅） | qwen3-vl:2b 误报；第 2 版不再报 |
| 质检在出图高峰抢不到 GPU，4 镜判 "error（模型没答出来）" | ep1 s1/s3/s4/s8 | 环境竞争，非代码缺陷；GPU 空闲后重跑可解 |

## 2026-12-31 资产卡描述摘要收口：新槽不再被五项白名单吃掉（#422）

#419 把形象卡拆成 14 段后，`skin / face_detail / headdress / aura` 已经进了提示词组装、
镜头注入、look_library、character_bible——**只有资产卡上那句话没跟上**。确认候选（或重铸槽位）
之后，卡片仍显示「剧本新角色（拆解自动发现，需补全槽位）」或被写成只有身份+身材+发的摘要，
用户看到的现象就是"补全没生效"，实际提示词早就有。

排查发现这份逻辑被**抄了两份**，都还是 #419 之前的五项名单：

| 位置 | 路径 |
| --- | --- |
| `api.py` `confirm_candidates._sync_desc` | 资产 → 确认候选 |
| `script_service.py` 槽位重铸结尾 | `refill` / 重铸单卡 |

这与 #421 的"两条提示词组装路径"是同一类坑：同一个规则写在两处，改一处必然漏一处。

### 改动

- `script_service.asset_desc_from_slots(etype, slots, limit=90)`：纯函数，名单收进模块级
  `_DESC_SLOT_KEYS`。角色槽序按 #419 的形象卡顺序：身份→身材→肤→六项五官→发型→发冠→
  服装→饰品→灵光；场景/道具名单不变；支持 list 值（配饰/道具常是数组）；超长仍从尾部截 90 字。
- `api.py` 的 `_sync_desc` 与槽位重铸处都改为调用它，删掉两份内联 keymap。
- 只改"占位描述"的既有前提不变：用户手写过的描述一个字都不动。

### 验收（零 LLM，`backend/data/_verify_desc.py` → `_verify_desc.txt`）

- A 段向后兼容：只用旧槽的 5 组输入（角色/场景/道具/空槽），新旧实现输出**逐字一致**，
  老项目卡面不会被这次改动改写。
- B 段：全槽输入时 `cold pale skin…` / `oval face…` / `silver hair crown` / `faint blue spirit wisps`
  四段全部进入描述，且九段槽序与形象卡一致。
- C 段：默认 90 字上限仍生效（长度 90）。
- D 段：只有新槽（skin+face_detail）时能出描述，旧实现返回空串——这正是原先"卡面空白"的成因。
- E 段：`None` / 空 dict / 全空格 / 空 list / 未知类型一律返回空串，不会写出空描述。
- F 段：list 里的空项被跳过。

未改的部分（如实说明）：原型库 `cast_templates._FILL_KEYS` 仍只填 `face` 槽，不填 `face_detail`
（两边格式不同：原型库是逗号串，`face_detail` 要"脸型→眉→眼→鼻→唇→下颌"六项顺序串，
硬映射会生成不合格式的锚，反而干扰 `_face_anchor_segs` 取前三段）；`_dressed` 判据仍看
identity/clothing/hair（把 headdress 算进去会误判"已有造型"，导致服装反被原型覆盖）。

## 2026-12-31 姿态三轴接进生成链路 + 四视图口径核对（#421）

#420 收尾时留下两处"零件有了但没接线"，本轮补完。

### 一、姿态三轴（图 48 头部角度 3 档 / 手势 3 档 / 全身动作 3 档）

三轴复用每镜已有的 `motion_json`（键 `head_angle` / `gesture_tier` / `body_stance`），
不新增 DB 列；值非法即丢弃，自由文本键（`posture` 等）照旧保留。

| 层 | 改动 |
| --- | --- |
| 词表/纯函数 | `consistency_lib`：`POSE_KEYS`、`POSE_TABLES`、`POSE_CN`、`POSE_HEAD_LOCK`、`pose_resolve` / `pose_of` / `pose_clause(with_lock)` / `pose_miss` / `pose_axis_options` / `pose_norm` |
| 拆解 schema | `SHOT_SCHEMA` 增 `pose_axis`（短名 `head/gesture/body`，可空对象），`all_shots` 透传，落库写 `motion_json` |
| 提示词组装 | **两条路都要改**（见下），三轴并进首帧 `action` 段——`shot_first_frame` 模板没有 `{motion}` 槽，写 `vars_ff["motion"]` 会被直接丢掉 |
| 视频 | `shot_service._motion_static_tokens` 末尾追加 `pose_clause`，视频提示词同口径 |
| API | `PATCH /shots/{sid}` 的 motion 白名单增三轴枚举校验；`GET /api/pose-axes` 供 UI 取档位（前端不自己抄档位名）；`consistency-audit` 增 `pose{filled,landed,miss}` 与 `pose_axes` |
| 前端 | 分镜面板「🎬 运动动作控制」弹窗增「姿态三轴」三个下拉（空选项 = 不指定），保存后照旧 `rebuild-prompts` |

**本轮最关键的一条教训：这个程序有两条提示词组装路径。**
`_assemble_shot_prompts`（拆解后落库前）和 `reassemble_episode_prompts`（点「重组装提示词」/rebuild 走这条）。
第一版只在前者注入，结果真实链路实测：给 ep125 s1 挂上三轴后过 rebuild，提示词**一字不变**，
`pose_miss` 仍报三轴全缺、新增词数 0。补在重组装路径（`v["action"]` 的 join 里、`_posture_ok(...)` 之后）
之后同一镜重跑：新增 39 词，四个特征串全部命中，`pose_miss` 返回 `[]`。改任何"进提示词"的东西都得同时看这两处。

另一处细节：非正脸档位自动补一句 `same hairstyle and facial proportions, only the head direction changes`
（图 48 的"头部只改转向，发型与面部比例不动"），正脸档不补，避免无意义token。

### 二、四视图口径核对（图 49 正面 / 3-4 侧 / 侧面 / 背面）

结论是"核对并声明"，**不新增出图通道**：

- 现有 `orbit_check` 六帧表 = 三视图立绘（front / left / right）+ 斜角实拍帧 + 环绕帧，
  已覆盖正面、侧面、背面；3/4 侧由六帧表的**斜角实拍帧**承担。
- 2026-12-28 已拍板「斜角立绘彻底不合成」（Qwen-Edit 逐帧转视角必留半透明叠影），
  所以这里再开一个 3/4 侧合成通道等于推翻那条决定。
- 落成可查口径：`FOUR_VIEW`（四格定义，3/4 格注明由实拍帧覆盖）+
  `four_view_audit(views, oblique_shots)`，每格返回 `ready / covered_by_shot / missing`，
  写进 `consistency_sheet()` 的返回与 note，界面打开「导演自检」就能看到哪一格还缺。

### 三、验收（全部零 LLM，写库前后逐字节比对）

- `backend/data/_verify_pose.py`（A–G 段，纯函数）：7 种档位入参解析、三轴拼接、锁句只在非正脸出现、
  中文混填归一（`转头/抬手/侧身` → 三个枚举 key）、`pose_miss` 三轴齐返回空、
  `pose_axis_options` 三轴各 3 档、`four_view_audit` 四种情形判定正确。
- `backend/data/_verify_pose2.py`（真实链路，本地同步调 `reassemble_episode_prompts`，不走 HTTP）：
  ep125 33 镜（跳过 2 张卡片镜 → 31 镜），耗时 70~97s；目标镜新增 39 词、
  `head turned to one side` / `raised to the chin` / `angled to one side` /
  `same hairstyle and facial proportions` 全部命中；**还原后与备份完全一致（33 镜 × 4 字段）**。
- `backend/data/_verify_pose3.py`（HTTP）：`/pose-axes` 返回 3 轴 × 3 档；
  PATCH 合法三轴全收下且自由文本 `posture` 保留；`head_angle: NOT_A_TIER` 被丢弃而 `gesture_tier` 保留；
  `consistency-audit` 的 `pose` 段在"motion 有三轴、提示词是旧版"的镜上正确报出 `miss`。
- 前端 `npm run build` 通过（dist 已更新，界面可见三个下拉）。

顺带说明两个已知现象，不是本轮引入的：reassemble 返回 31 而库里 33 镜（`card_kind` 非空的片头/片尾卡
不参与重算）；ep125 里有一镜（idx 13）在 rebuild 时提示词会自己变一次，与该镜 `motion` 无关，
属既有非幂等行为，未在本轮修。

## 2026-12-31 人物一致性锁定 + 合规检查：三锚点 / 六项矩阵 / 四类偏差做成可执行闸门（#420）

用户给的 5 张方法论图读完后蒸馏成四类零件：**锁什么**（三锚点 + 「固定识别点」配饰每镜必带）、
**怎么查**（出图前四项 + 出图后四项 + 六项矩阵）、**怎么修**（四类偏差各带
why / fix / touch / keep / neg）、**怎么写**（人物固定→镜头变化→场景变化三段式 + 顺序闸门）。

- 图 45「男主角色一致性检查清单」：脸型/发型/肤色三锚点 → 六项矩阵（脸、发、肤、服装、配饰、氛围）
  → 出图前查（提示词、参考图、动作、变量）→ 出图后查（同脸、同发、同衣、同配饰）
  → 快速修正原则「定位 → 对照定妆 → 重出 → 核验，**一次只改一项**」。
- 图 46「角色变样怎么修」：脸型变化 / 服装跑色 / 发型变化 / 换景变脸四类，各有一条修法。
- 图 47「换场景时提示词怎么写」：三段式；**角色描述放最前、场景词放后半段**；
  公式「固定男主描述 + 动作情绪 + 景别 + 场景 + 时间光线氛围」。
- 图 48「建立表情动作库」：固定机位与光线、每次只换一种；表情 6 档 / 头部角度 3 档
  （正视·转头·侧面，只改转向不改发型与面部比例）/ 手势 3 档 / 全身动作 3 档。
- 图 49「同一角色如何保持一致」：标准四视图；**配饰是固定识别点，每镜必带**；镜头气质、配色、
  动作参考、细节特写；底下一句「统一角色档案卡，在每一段分镜生成时直接调用」。

对照代码查到的三个真缺口，都不是"缺文档"而是"缺执行"：

1. **固定识别点在程序里等于零**。`_char_short` 的配额把 `accessories` 排在最后一位
   （cap = budget + 6 = 28 词，前面 head 3 + clothing 10 + marks 5 + face_detail 8 + hair 3 +
   headdress 3 早已超额），真配饰每次都被整套裁掉；而 P45 沈砚的 `accessories` 写的是
   `broken sword hilt`（断剑剑柄 = 道具），被当成随身配饰逐镜带上。QC 侧
   `frame_qc._look_expect` 也把 `accessory` 塞进 `layers` 后**无人读取**——写了没人查。
2. **发型锚只有一个词**。`_char_short` 取的是 `_clean(hair).split(",")[0]`，沈砚
   `short, dark hair` → 提示词里只剩 `short`（29 镜里 14 镜如此），图 45 说的
   「发缝 / 发长 / 蓬松度」根本判不动。
3. **冷白肤色被当成非人**。`_NONHUMAN_RE` 里含裸 `pale skin` → 图 49 男主的「冷白肤色」
   一旦建卡，整段外观会被换成 `the claws and hands are bare bone…`。

### 一、新增 `backend/app/services/consistency_lib.py`（535 行，纯函数、不碰 DB 与 LLM）

| 分组 | 符号 |
| --- | --- |
| 锁什么 | `ANCHORS`（三锚点，carry 栏=硬约束）、`CHECK_ITEMS`（六矩阵）、`PRE_ITEMS` / `POST_ITEMS`（出图前后各四项） |
| 怎么写 | `THREE_PART`、`ORDER_RULES`、`order_gate(prompt, figure_seg, scene_seg)`、`three_part()` |
| 姿态三轴 | `HEAD_ANGLES` / `GESTURES` / `BODY_POSES` / `POSE_RULES` / `pose_tokens(head, gesture, body)`（中英文标签入参都认） |
| 怎么修 | `DEVIATIONS`（face_shape / costume_color / hair_change / scene_face_drift，各带 why·fix·touch·keep·neg）、`DEV_BY_KEY`、`diagnose()`、`SELF_CHECK`、`diff_slots()`、`single_variable()` |
| 怎么查 | `coverage()`、`preflight(changed=None)`、`post_audit()`、`vl_text_of()`、`report_line()` |
| 配饰子系统 | `carry_of()` / `carry_en()` / `carry_clause()` / `carry_rest()` / `_carry_hit()`，词表 `_CARRY_BAD` / `_CARRY_GOOD` / `_CARRY_EN` / `_CARRY_MODS` / `_NONHUMAN_HINT` |

关键设计取舍：

- **配饰必须先分类再使用**。`_CARRY_BAD`（sword / blade / hilt / dagger / 剑 / 刀 / 匕首 / 令牌…）
  判为道具、不算识别点；`_CARRY_GOOD`（necklace / pendant / choker / earring / bracelet / ring /
  项链 / 吊坠 / 璎珞 / 玉佩 / 腰佩 / 腰牌 / 香囊 / 扳指 / 步摇…）才算；两者共现按配饰处理。
- 中文→英文走 `_CARRY_EN`，颜色**前置**（"金色吊坠项链"→`gold pendant necklace`），
  表里已带颜色的不叠加（修掉过 `jade jade pendant`）。
- `carry_of` 支持 `carry_accessory` 显式覆盖（空串 = 该角色不锁配饰），并有
  `costume_card["配饰"]` / `["accessory"]` 回退。
- `coverage()` 严格区分「缺」与「不适用」：配饰槽为空 = 不锁配饰，不算缺；写了但被
  `_CARRY_BAD` 拦下 = 真缺（报"配饰槽写的是道具/武器"）；非人角色缺妆容 = 不适用。
  这一条把 P45 ep1 的 `pre_fails` 从 13 条噪声降到 0。
- `post_audit()` 的配饰判据用 VL 描述文本做关键词比对（绕过 `frame_qc` 没有配饰判据），
  `_carry_hit` 三级回退：整串 → 去颜色与冠词 → 名词核心（末两词）；**没有 VL 文本时记
  `unknown` 而不是 fail**（守 2026-12-29「没查 ≠ 没问题」口径）。
- `preflight(changed=None)`：没有上一版可比时，变量控制项记 unknown 而非 pass——不让
  "没查过"冒充"查过没问题"。
- `order_gate` 按**传入的两段原文比位置**，不猜词性（否则动作句顺嘴提到场景就会被误判）。

### 二、五处接线

| 位置 | 改动 |
| --- | --- |
| `script_service._hair_short(v, max_words)` | 取到含 hair / 发 的那一段，用**空格**连接而非逗号——`_clip_segs` 逐段裁，`short, dark hair` 会被裁成 `short` |
| `script_service._carry_short` / `_rest_accessories` | 固定识别点单独成段、单独吃配额：大预算插 `(_carry_short, 4)` 在 clothing 之后 marks 之前，末尾 `(_rest_accessories, 3)`；小预算（budget < 22 的多人镜）也保证 3 词 |
| `script_service._NONHUMAN_RE` | `pale skin` 收窄为 `pale (?:grey\|gray\|blue\|green\|dead) skin` 或 灰白/灰皮肤——冷白肤色不再被判非人 |
| `script_service._assemble_shot_prompts` | 加顺序闸门：`order_gate(prompt, char_short, scene_short)`，违序**只告警不重排**（重排会推翻 2026-12-05「景别前移」的 77 token 验收结论） |
| `script_service` 拆解 prompt | `CANDIDATE_SCHEMA.characters.accessories` 改写成「固定识别点」口径并**明确禁填武器道具**；新增 `_consistency_block()`（三段式 / 配饰只填那一件 / 跨镜只变表情动作、修也一次只改一项），注入在「六项必填」之后、`new_props` 之前 |
| `asset_service._look_audit` | 追加六项缺项日志（`六项一致性缺：…`）与 `固定识别点：X → en（每镜必带）` |
| `api.py` | 新增 `GET /api/episodes/{eid}/consistency-audit`：`summary{pre_ok,pre_bad,post_ok,post_bad,no_qc,no_cast}` / `chars{carry,carry_en,missing,coverage,locked}` / `pre_fails` / `post_fails` / `deviations`（同类只留一条修法示例 + shots）/ `checklist` / `rules`。生成侧核验用"识别点英文串是否出现在 image_prompt"（比看图便宜），出图后走 `post_audit` |

### 三、验收（三轮，全部零 LLM / 可复现）

- `backend/data/_verify_consistency.py`：配饰 7 例（`金色吊坠项链`→`gold pendant necklace`、
  `broken sword hilt`→空、`a silver necklace` 原样、空→空、`carry_accessory=""` 显式关闭生效、
  `costume_card.配饰=黑玉扳指`→`jade thumb ring`）；同一份"图 49 男主"槽位 budget=22 出 22 词
  含 `gold pendant necklace`，budget=12（多人镜）也带；发型锚 `short dark hair` /
  `long dark hair tied back`；顺序闸门正序 ok、违序 False；六项齐备全 True；出图前四项
  prompt/ref/action 过、vars 记 unknown；出图后四项在 VL 文本提到项链时 `accessory` 命中；
  四类诊断各自落到 face_shape / costume_color / hair_change / scene_face_drift 并给出 touch/keep；
  单变量 1 项通过、3 项报"同时改了 3 项"；姿态三轴中英文入参都能拼。
- `backend/data/_verify_consist2.py`（真实链路）：备份 29 镜 → `POST /api/episodes/65/rebuild-prompts`
  → **21/29 镜 image_prompt 变化**，全部是发型锚修复；含 `short` 残缺的镜头 **14 → 0**；
  水鬼镜挂 `bare bone` 的仍 4 镜（非人角色正确保留）；还原后 29/29 镜三字段**逐字节一致**。
- `backend/data/_verify_consist3.py`（拆解注入）：`_consistency_block()` 五条判据全 PASS
  （三段式 / 人物在前 / 武器禁填 / 一次只改一项 / 四项不动），注入位置在「六项必填」之后、
  `new_props` 之前，新增 310 字符。
- API 实测 `GET /api/episodes/65/consistency-audit`：`pre_ok 22 / pre_bad 0`，
  `post_ok 19 / post_bad 3`（s2/s16/s18 判 identity fail，全部归入"脸型变化"），`no_cast 7`；
  chars 里沈砚 / 沈鹤年 / 水鬼三张卡六项 coverage 全 True、`locked=true`、carry 均为空
  （P45 确实没有真配饰，此时"不锁配饰"是正确结论而不是漏填）。

### 四、未做 / 边界

- 图 48 的头部角度 / 手势 / 全身动作三轴，目前只提供 `pose_tokens()` 等纯函数，
  **未接进拆解 schema、分镜面板与提示词组装**（没有 `pose_axis` 字段），要接需先定"谁来选轴"。
- 图 49 的「标准四视图」程序侧已有 `orbit_check` / 六帧表链路，本轮未核对两者口径是否一致。
- #419 遗留：`api.py` 资产候选确认的 slot 白名单仍只有
  identity / appearance / hair / clothing / accessories，新槽 skin / face_detail / headdress /
  aura 在"确认候选"时不会被采纳，需单独一轮补齐。
- 既有项目的角色槽位是旧口径：要吃到新库需重跑拆解或点一次整集重组装
  （P45 ep1 实测 rebuild 会让 21/29 镜变好，但验证后已还原，生产数据未被改写）。

## 2026-12-31 形象/服饰提示词库：把"人物卡 13 槽 + 服饰卡 15 键"做成有顺序的卡面（#419）

用户给了 14 张参考图：9 张「AI漫剧古风女子服饰」（云鹤仙袍 / 游方郎中 / 药谷仙子 / 雪域贵女 /
书院才女 / 女帝冕服 / 魔道圣女 / 皇商女少主 / 边关女将）+ 5 张「AI漫剧仙侠玄幻男主形象提示词」
（沧海鲛人 / 青丘妖仙 / 太虚星神 / 九霄剑仙 / 百花灵医）。读完蒸馏出两套**顺序固定**的模板：

**人物形象卡（13 段）**：年龄性别+颜值档 → 体型 → 肤色肤质 → 脸型 → 眉 → 眼(眼型+瞳色+瞳孔纹理)
→ 鼻 → 唇 → 下颌 → 发(色+长度+**发尾渐变**+质感+束法+刘海) → 发冠 → 妆 → 服装 →
氛围灵光 → 约束句(不持物/无武器/无伤) → 风格 → 构图 → 白底。

**服饰卡（15 项）**：形制 → 领型 → 袖型 → **层次** → **腰束** → 下装 → **裙型** → 鞋 → 材质 →
主色 → 辅色 → 纹样(带载体) → 配饰 → **气质** → 禁止。

对照代码找到三个真问题，这就是本轮的修复对象：

1. 人物只有一句 `face`，图里是 脸型/眉/眼/鼻/唇/下颌**六项**——一句话里没有"哪几处不能改"，
   这正是"脸每镜都漂"的根源；`makeup` 槽早就有，但 `character_bible.bible_of` 从来不收它；
   肤色也没有独立槽，程序只能靠 `_char_short` 里"五选一"猜（默认 `light warm skin tone`，
   冷白角色被画成暖皮）。
2. 服饰卡 11 键缺 **层次 / 腰束 / 裙型 / 气质**——这四项正是"同一套衣服漂成另一套"的高发点
   （外披当内搭、腰封漂成布带、塔裙漂成直筒）。
3. 图里把「双手不持物 / 无伤 / 不出实体武器」写在**正向**提示词里，程序全靠负向词；
   负向只在与正向打架时生效，正向句每次都生效。

### 一、新增 `backend/app/services/look_library.py`（零模型调用的纯函数库）

- `FIGURE_SEQ`（13 段，每段带中文名/英文前缀/是否必填）、`FIGURE_TAIL_ZH/EN`、
  `CONSTRAINT_BITS/ZH`（no_props / no_weapon / no_injury / no_crowd / white_bg）、
  `figure_clause()` / `figure_fields()` / `figure_template()`。
- `OUTFIT_SEQ`（15 项）/ `OUTFIT_KEYS` / `OUTFIT_REQUIRED` / `OUTFIT_TAIL_ZH/EN`、
  `outfit_clause()` / `outfit_template()`。
- `KEY_ALIASES` + `card_val()`：图里标题写「腰封/外罩/裙摆型」，模型也自造同义键，
  首轮验证里 `腰封` 整条丢失导致卡面缺"腰束"——现在标准键取不到就按别名回退。
- `OUTFIT_EN`（61 条）+ `en_plain()` / `en_of()`：整值命中直接英文；否则扫关键词，
  英文锚点在前、中文原句在后（Qwen-Image 认中文服装词，原句保住颜色层数材质）。
  命中做**区间抑制**（"塔形轻纱裙"里不再多冒一个 skirt）。
  「形制/下装/主色」走 `en_plain`（只整值翻译）：首轮验证里"外罩**无袖**长褂"扫出
  `sleeveless`，与独立键「袖型=羽状长袖」直接打架。
- `audit_figure()` / `audit_outfit()` / `format_audit()`：缺项、人设里混进剧情脏污/武器、
  卡面混进"人物/人脸"、主色写成渐变、裙无裙型——命中就进日志。

### 二、六处接线

| 位置 | 改动 |
| --- | --- |
| `script_service.CANDIDATE_SCHEMA["characters"]` | 新增 `skin` / `face_detail`（六项固定顺序）/ `headdress` / `aura`；`identity` 要带数字年龄；`face` 降级为"痣/疤等记忆点" |
| 拆解 prompt | 注入 `figure_template()`（13 段顺序），六项必填，举例改成形象卡原文 |
| `script_service._char_short` | **镜头提示词这一层**：肤色改读 `skin`（`_skin_short` 截到 skin/complexion 为止，最多 4 词）；五官改读 `face_detail` 并**把"眼"提到第二位**（`_face_anchor_segs`，28 词预算下按原顺序取三段正好在眼上被裁）；新增发冠；配额截断改按**逗号段**裁（`_clip_segs`），不再留半句残词 |
| `character_bible` | `bible_of` 收 skin/face_detail/headdress/makeup/aura；`bible_prompt` 输出 `skin:` / `facial features in fixed order (…)` / `headpiece on the head` / `makeup:`；`bible_neg` 的肤色/脸型/眉型判据改读 skin+face_detail（原来只读 face） |
| `style_presets.assemble_character_prompt` | 槽序改为 身份→身材→**肤**→五官→**六项**→发→**发冠**→服装→妆→饰品 |
| `asset_service._wardrobe_prompt` | 两通道都补正向约束句（不持物/无武器/无伤）+ 肤/发冠/妆三段；`generate_character_wardrobe`、`generate_character_library` 出图前打体检日志 |
| `costume_card` | `CARD_KEYS` 11→15、`CARD_PROMPT` 15 键并写明"层次写清外穿在什么上面、腰束写清什么束的+挂了什么"、`clause_of` 改走 `outfit_clause`、`_EN` 改为引用 `OUTFIT_EN`（单一来源）、`_norm_card` 别名归一、`LOOK_PROMPT`/`LOOK_WINS` 补层次/腰束/裙型（读图读数补上这三项） |

### 三、零 LLM 验收（`backend/data/_verify_look.py` / `_verify_look2.py`）

- 纯函数：旧 11 键卡 `clause_of` 输出与旧版**逐词一致**（不含 outer/waist/tiered/temperament），
  新卡多出 `outer layer / wide waist sash / tiered gauze skirt / … overall temperament`；
  5 张男主卡喂进 `assemble_character_prompt` / `bible_prompt`，skin、六项顺序声明、发冠、
  妆造四段全部命中；体检对缺项卡/带血带剑人设各自报警、对合规卡静默。
- 真实链路（P45 ep1 s2 近景，角色 id=12）：注入四槽 → `POST /api/episodes/65/rebuild-prompts`
  → `image_prompt` 出现
  `pearl-white skin, soft oval face, clear sea-blue peach-blossom eyes with watery iris texture,
  straight dark-blue eyebrows, short, silver-white shell coronet`；
  沈鹤年单独出镜的 s10 不含沈砚任何一个词；还原后 29 镜三字段与备份**逐字节一致**。
- 期间修掉两个"验证才暴露"的真 bug：`en_of` 扫关键词把「无袖」当袖型（已改 `en_plain`）、
  `_clip_words` 对无逗号长串不生效导致肤色吃满预算（已改 `_skin_short`）。

### 四、未做 / 边界

- 服饰图里「仅服饰本体、无人头无手」的**人台展示卡**是另一种用途（不是"人穿着衣服锁脸"），
  本轮按"不新增造图通道"处理：只把层次/腰束/裙型/气质并进既有卡面，`OUTFIT_TAIL_*` 先留库未接。
- 既有项目（P44/P45/P46）的角色槽位是旧口径，要吃新库需重跑拆解与建卡；本轮未重跑。
- `card_ok` 判据保持"形制/领型/袖型/鞋"四项（老卡继续有效），新四项只在体检里提示。



用户给的 12 张运镜方法论图（远蓝乐 AIGC《30 种运镜大全》6 页 + PixTV 六页实战：
人物出场 / 动作戏 / 情绪 / 关系推进 / 高阶补充 / 操作流程）读完后，对照代码发现一个
**结构性缺口**：`camera_move` 只有 10 个值，`_normalize_camera_values` 会把表里没有的
写法一律降级成「固定」——图里最讲究的甩镜 / 旋转 / 俯仰 / 斜移 / 遮挡 / 希区柯克变焦 /
POV / 穿梭 / 低位前冲 / 环绕升空 / 越肩 / 对角站位，**一个都落不到成片**，拆解模型只能
反复"推/拉/固定"，成片自然像 PPT。

### 一、新增 `backend/app/services/camera_library.py`（运镜主表）

| 分组 | 运镜 |
| --- | --- |
| 基础（慢稳、方向明确） | 推 拉 移 跟 升 降 |
| 氛围（快准、有动机） | 摇 环绕 旋转 甩镜 |
| 情绪与特殊（控幅度、匹配情绪） | 抖动 呼吸 俯仰 斜移 |
| 高级（服务叙事不炫技） | 遮挡 变焦眩晕 升降旋转 POV 穿梭 追随平移 多维运动 |
| 关系（PixTV 实战） | 背后跟拍 侧向平移 由远到近 仰拍推进 低位前冲 横向甩移 快速拉远 俯冲 环绕升空 静止特写 越肩 对角站位 分离到同框 双人环绕 |

每条带 5 个字段：`v`（落库值）/ `en`（视频提示词英文向量）/ `group` / `rig`（对应
`camera_rig.PRESETS` 的机位轨迹）/ `speed`（推荐速度）/ `scenes`（常用场景）。
另含 ~90 条别名（`whip pan` / `dolly zoom` / `over-the-shoulder` / 图里误写成「眼镜」的
跟镜……）、`LEGACY_EN`（手持/横摇/竖摇旧口径原样保留，既有镜头卡提示词不变脸）、
`MOVING` / `PREMIUM` 集合、`recommend()`（按拍点/台词/人数/是否动作给选镜）、
`audit()` + `format_audit()`（连用同款 / 全片静止 / 炫技超标三条判据）、`NEG_ZH`/`NEG_EN`。

### 二、五处接线（原来只有注释、没有代码）

- `script_service._normalize_camera_values` → 走 `camera_library.resolve`：**不再把新运镜
  降级成固定**（这是本轮的核心修复）。
- `script_service._camera_motion_seg` → 运镜段由 `motion_en()` 出英文向量，动机/景别拼接逻辑保留。
- `script_service.MOVING_CAMERA` / `shot_pipeline` 同源派生：从 9 个旧值扩到 **38 项**，
  甩镜 / 俯冲 / 穿梭 / 环绕升空这些位移镜终于会出尾帧。
- `_plan_system`（层 2 切镜）注入「运镜按戏选」六条映射 + 高档运镜 ≤20%、不许连续 4 刀；
  `SHOT_SCHEMA` / `PLAN_SCHEMA` 的 `camera_move` 值域 10 → 35 个值。
- `director.MOVES` 由运镜库派生：导演台运镜按钮 **10 → 40 项**，`director/meta` 另给
  `move_table` 速查表与 `move_groups` 分组。

### 三、顺手修掉一个"语义反转"

`prompt_clean._soften_camera` 为了防 4 步蒸馏模型整屏拖影，会把 camera 段里的
`fast/rapid/whip` 一律换成 `steady` —— 于是 `whip pan` 被写成 **`steady pan`**（正好相反）。
用户图里最讲究的"快速切换、短暂运动模糊"整段作废。现按 `camera_library.FAST_ANCHORS`
（whip pan / lateral whip / fast dash / dive down / rapid pull out / multi-axis）放行：
这些运镜的语义就是快，不参与软化。

### 四、验收（零 LLM，P46 ep5 = episode 129）

- 别名 48 条全部命中主表，无一条落「固定」；35 条主表 `resolve` 自洽。
- `motion_en` 抽样：甩镜/whip/right → `whip pan, strong motion blur to the right whip-fast`；
  希区柯克变焦 → `dolly zoom, subject stays the same size while the background compresses`。
- 真实链路（`POST /api/episodes/129/rebuild-prompts`，改 1 镜再还原）：
  `甩镜` → video_prompt 出现 `camera: whip pan, strong motion blur to the right whip-fast` ✅
  `希区柯克变焦` → 落库归一为 `变焦眩晕`，prompt 出现 `dolly zoom` ✅
  还原后该镜回到 `固定`、`whip pan` 消失 ✅
- `director/meta` 返回 40 项运镜 + 速查表；后端重启后 `/api/health` 200。

### 五、仍未做（用户已知）

- P46 十集的镜头数据是旧 10 词口径，要用新库得重跑拆解（本轮不重跑）。
- `recommend()` 目前只在库内可用，还没接进"拆解模型写了固定但戏里明显该动"的兜底位。

## 2026-12-31 冒烟收口：单场超长剧本归零 → 子场切分与失败可见化（#417）

P46 游戏CG 10 集冒烟的第二轮：ep1~ep4、ep6~ep8、ep10 都正常出镜（25~37 镜），
ep5、ep9 两集**落 0 镜，任务却仍标 done**。查下去是同一个根因的两个层次。

### 一、根因：模型把整集写成"一场 100 行"

| 集 | 剧本 | 场数 | 动作行 | 拆解 | 结果 |
| --- | --- | --- | --- | --- | --- |
| ep1 | 1886 字 | 13 | 124 | 13 场各 1~2 段 | 33 镜 107s ✅ |
| ep5 | 1588 字 | **1** | 100 | 一场切成 20 段 | **0 镜** ❌ |
| ep9 | 1495 字 | **1** | 53 | 一场切成 14 段 | **0 镜** ❌ |

单场时一场就是整集，`_scene_chunks` 只能硬切 20/14 段，每段都发一次「拆整场」的
长 system + 长上下文。日志里 `[#193] 第 N/20 段拆解失败：HTTPStatusError: 400 Bad
Request`，从第 1 段挂到最后一段；层 2 先挂、回落分段拆解再挂，两集各 0 镜。

第二层是**静默**：`_breakdown_scene` 段全失败时 `continue`，最后 `return` 一个空
`merged`，上层照常落库 0 条、任务标 done。界面上和"这集本来就没镜"完全一样。

### 二、#417 三项改动

- `_split_oversized_scenes()`：拆解前把 `blocks > 24` 的单场按 10 行切成虚拟子场
  （场号加 `-k`，**场景名不加后缀**——带后缀会新建出 5~9 份同名场景资产）。
  每个子场独立走 pipeline/chunk，一段失败只丢一小块。ep5 100 行 → 9 个子场。
- 段失败退避重试：`_breakdown_scene` 单段失败 → `sleep(4)` 再问一次（`400` 多是
  ollama 换档/显存不足时的瞬时拒绝），仍失败才记 `_chunk_failed`。
- 失败可见化：① 整场全段失败 → `raise`；② 子场失败 → 记 `skipped_scenes` 跳过、
  其余照跑；③ 整集一镜未出 → `raise`（不再 done + 0 镜）。

### 三、重跑结果（10 集全齐）

| 集 | 镜数 | 时长 | 与 180s 差 | 台词镜 | 剧本字数 |
| --- | --- | --- | --- | --- | --- |
| ep1 | 33 | 107s | -73 | 15 | 1886 |
| ep2 | 26 | 85s | -95 | 2 | 867 |
| ep3 | 28 | 92s | -88 | 1 | 1124 |
| ep4 | 37 | 129s | -51 | 20 | 2164 |
| ep5 | 25 | 84s | -96 | 11 | 1588 |
| ep6 | 26 | 86s | -94 | 6 | 1049 |
| ep7 | 37 | 126s | -54 | 16 | 2175 |
| ep8 | 25 | 83s | -97 | 1 | 1066 |
| ep9 | 27 | 95s | -85 | 3 | 1495 |
| ep10 | 25 | 84s | -96 | 1 | 1103 |

合计 **289 镜 / 971s，均 97.1s/集**，均镜长 3.24~3.52s。ep9 一轮过（27 镜 95s，
07:05→09:02），ep5 重启后一轮过（25 镜 84s，09:16→10:02）。

### 四、两个仍然没解决的问题

1. **3 分钟卡不住，是欠产而非超产**：要 55 镜（180/3.3），实得 25~37 镜。删减收口
   只治超产；合并收口会吃时长。真正缺的是"按时长补镜"的硬约束（`target_shots`
   目前只是 prompt 里的软预算）。用户已明确「不需要补，按原计划推进」，故本轮不做。
2. **对白量塌陷**：ep3/ep8/ep10 只有 1 个台词镜，等于纯动作集。配额里写了
   「对白不少于 max(5, 镜数//8) 句」，模型没执行。短剧没有对白等于没有戏，下一轮
   要么把台词数做成程序侧校验，要么在剧本阶段就对"台词行占比"下硬指标。

---

## 2026-12-30 游戏CG 10 集 × 3 分钟冒烟：时长配额与镜数收口（#416）

用户要求「重新跑游戏CG风格的冒烟测试，10 集，每集 3 分钟」。新建 P46
（`game_cg` / `xuanhuan_xianxia` / 10 集），10 集大纲与剧本全部生成，ep1 拆解跑通。
冒烟暴露的真问题不在画风，而在**时长**：同样"3 分钟档"的剧本，拆出来的镜数在
26~220 镜之间跳（86s ~ 12 分钟），靠一句"写 3 分钟的量"根本卡不住。

### 一、ep1 四版实测（同一集、同一拆解链路）

| 版本 | 剧本 | 动作行 | 场数 | 拆解结果 | 倍率 |
| --- | --- | --- | --- | --- | --- |
| A | 1244 字 | 43 | 5 | 26 镜 86.0s | 0.60 镜/行 |
| B | 2893 字 | 86 | 9 | 38 镜 125.0s | 0.44 镜/行 |
| C | 4119 字 | 117 | 13 | 220 镜（未收口，约 12 分钟） | 1.9 镜/行 |
| D | 1886 字 | 124 | 13 | 31 镜 101.0s（删减收口后） | 0.25 镜/行 |

结论：**镜数倍率随行文写法在 0.25~1.9 之间跳（7 倍）**，与字数不相关。C 版每行
写了两个动作（"握紧残柄，指关节泛白"）就被拆成两镜；D 版一行一动作又合并成半镜。
本机 8B 拆解模型对"一行是否等于一镜"没有稳定口径。

真值口径：均镜长 3.24~3.45s，**3 分钟 = 55 镜**（180 / 3.3）。

### 二、`target_seconds` / `target_shots`

- `POST /episodes/{eid}/write-script?target_seconds=180`：把目标时长翻译成模型能
  执行的量化配额（场数 / `△` 动作行数 / 正文字数 / num_predict），并声明"优先于
  system 里任何场景数建议"（旧 system 写死"2-4 个场景"，是按 90 秒集写的）。
  缺省不传 = 完全沿用旧行为。
- `POST /episodes/{eid}/breakdown?target_seconds=180`（或 `target_shots=55`）：按
  各场动作行占比把目标镜数分配到每一场，作为层 2 的**镜数预算**下发。

### 三、两种收口，默认走删减

- `_trim_to_budget()`（默认）：超产时删"信息量最低"的镜。保留优先级：有台词 >
  hook/turn/cliffhanger/peak > establish/action > reveal/reaction > insert/transition；
  每场首镜（建置）与末镜（卡点）不删，每场至少 2 镜；只剩台词镜可删时停手
  （删一句台词，配音和字幕立刻对不上）。
- `_merge_to_budget()`（`DS_MERGE_TO_BUDGET=1` 才开）：相邻两镜合并。**实测会把
  时长一起吃掉**——17 镜 × 3s = 51s，压成 3 镜 × 6s = 18s，整集 220 镜掉到
  26 镜 134s，看着接近 3 分钟其实是把戏砍了，所以默认关。

### 四、现状与下一步

P46 ep1 现为 31 剧作镜 / 101s / 15 个台词镜（+1 集数卡 +1 片尾卡 = 33 镜 107s），
离 180s 还差 79s——差的是"欠产"，不是"超产"，删减收口帮不上。下一步要么按
`covers` 缺口逐条补镜（现有 `_fallback_shots` 只在有未覆盖动作行时触发，D 版模型
把 124 行报成"已覆盖"就绕过了），要么把 target_shots 做成硬约束（不足则按动作行
均分补镜）。

---

## 2026-12-30 阶段交付契约：把「AI 漫剧工作流」12 阶段变成可跑的判据（#414）

用户提供的 6 页工作流图（01–12）每张都是同一套三段式：**给它什么 / 它负责什么 /
最后拿到**。以前程序只有"阶段按钮"，点哪算哪——剧本没写完也能直接拆镜、资产没立绘也能出
首帧，出错只能回看图猜是哪一步缺料。

### 一、`app/services/stage_contract.py`

12 个阶段逐条落成判据函数，三档结论：

- `ok` 入口材料齐、产物到位
- `warn` 能往下走但有缺（列出缺什么，最多 6 条）
- `block` 入口材料根本没有，不该进这一阶段

判据只看数据、不改数据。片头集数卡 / 片尾卡（`card_kind` 非空）自动排除——它们没有景别
运镜与视频提示词，算进去会让整张表常年刷 warn。

### 二、11/12 号的量化审查

图上的 11「测量镜长、对白密度」与 12「核对前后状态、引用与时长」在程序里原来只有定性
（AI 质检一句评语）。新增 `measure()`：

- 镜数、总时长、均镜长、中位镜长、最短/最长、镜长分档直方图
- 对白字数、**对白密度（字/秒）**、无台词镜数量
- **无台词镜 3 秒红线**核对（用户 2026-12-30 裁决），逐条列出违规镜

### 三、两个入口

- `python scripts/check_contract.py 45 --ep 65`（`--json` 出机器可读，block 时退出码 2）
- `GET /api/projects/{pid}/contract?ep=<eid>`

### 四、P45 实跑（ep1）

`✓6 !5 ✗1`。真实拦下来的事：60 集大纲里只有 9 集写了集间钩子；剧本只写了 1/60 集；
27 个剧作镜首帧全有、**视频 0/27**，所以 10 号剪辑直接 block（"没有可用视频，剪不了"）；
12 号 25/27 过质检、2 镜缺起止状态。量化：29 镜 / 91.0s / 均镜长 3.14s / 中位 3.0s /
对白密度 0.93 字每秒 / 无台词镜 20 个 / 3 秒红线零违规。

---

## 2026-12-30 近景空镜锚：cfg=1.0 才是"近景拍不成"的总根因（#413）

A 方案（先拍无人空镜，再把人画进去）落地后连出四版空镜，逐层挖到根因。

### 一、真正的总根因：img2img 的 `KSampler.cfg` 被钉在 1.0

`_qwen_frame` 的 init 分支一直沿用 `QWEN_CFG = 1.0`（注释理由是 qwen_image_2.1_int8 是
CFG 蒸馏档，抬高会炸对比度）。cfg=1 时正向提示词只有 1 倍引导，**构图 100% 由 init 决定**：
init 是空镜就出空镜，init 是全景观角就只能出全景里的小全身，init 是证件照就只能出灰棚大头。
"近景拍不成 / 怎么看都是平均脸"这一整类现象，是被它一次性解释掉的。

对照实测（`scripts/probe_closeup_cfg.py`，同一张无人海畔底板、同一条提示词）：

| cfg | denoise | 出图 |
| --- | --- | --- |
| 1.0 | 0.75 | 纯空镜，一个人都不长 |
| 2.5 | 0.75 | 仍无人 |
| 3.5 | 0.75 | 右侧长出持剑的人（贴边被裁） |
| 3.5 | 0.90 | 近景人像 + 海景，构图成立 |

新增 `I2I_CFG_CLOSEUP`（env `DS_I2I_CFG_CLOSEUP`，默认 3.5），**只给近景空镜锚这一档**抬
cfg，其他通道（场景弱锚/定妆锚/物件镜）保持 1.0 不动 —— 它们的现有形态用户已经接受。

### 二、抬高 cfg 后暴露的三个新坑（都已修）

- **正负向打架**：负面词表里有 `perfectly centered portrait`（防证件照），正向再写人物
  "居中"会正面撞车，cfg 3.5 时直接退回纯空镜。→ closeup 档禁止追加居中句。
- **双参考被当素材拼贴**：cfg 3.5 下喂"脸锁 + 正面立绘"两张，Qwen 把立绘当第二个人抄进
  画面，s2 出成"左右各一个半脸"（QC 报 2 人）。→ closeup 档只喂 1 张脸锁。
- **提示词越长越糟**：运行时装配版把过肩/侧脸/俯仰等互斥镜头词全叠在一起，cfg 真参与后
  自相矛盾。→ closeup 档回到镜头卡原文 `shots.image_prompt`。

### 三、空镜对"人"的引导太弱 → 人形占位

纯空镜当 init 时，画不画人是 seed 抽奖：同一套参数一次出人、一次出纯空镜，而 **QC 对纯空镜
给了 pass 88**（"人数不对"根本没触发）。现在 `_scene_closeup_image()` 在裁好的底板上叠一个
"头 + 肩"的中性灰剪影（头径 0.14 画高、肩宽 0.32 画宽、高斯 0.011 画高），denoise 0.90 会
把它重绘成真人，同时把人物位置钉住。顺带修掉 init 缓存不认底板内容的问题（缓存 key 改带
底板 mtime + size）。

### 四、结果

`p45_s2_first_00031_.png`：近景、平视、单人、惊愕表情（皱眉/睁眼/嘴微张）、黑窄袖袍、握
断剑柄，背景是夜色海崖浪花 —— 第一次同时拿到"近景 + 海边"。QC 记 fail（content 项把
"眉头骤紧/眼睛睁大"读成"看向远方"），人眼复核改判 pass 并留了注记。

---

## 2026-12-30 改拍法重出 + init 通道三处根因（#412）

用户批准"按改拍法改并在本轮内重出"。

### 一、改拍法落地

`scripts/recast_shots_411.py`：s2 单人近景收口 / s16 过肩 / s21 俯拍单人 / s23 物件特写，
只动 5 个字段，剧情台词时长镜号不动；快照 `data/ep65_recast_before.json` + `--restore`。

### 二、init 通道三处根因

- `_face_anchor_loose()` 无条件 return True → 单人近景全被判成"机位变体"，定妆正脸锚被跳过。
  已加平视/正面豁免（`camera_angle` 不含 过肩/侧/背/荷兰/俯/仰/斜 时保留定妆锚）。
- "改纯文生图"这一档随后被场景弱锚兜底接管（0.93），近景仍被画成全景里的小全身。
  新增 `_loose_face`，该档抬到 `scene_denoise_loose`（默认 0.97）。
- 定妆照换底死守 `min>120`（只认白底），暗灰影棚底（99,105,100）整段跳过。
  改判"min>60 且四边 std<18"，缓存 key 升 `v5`。

### 三、实测（8G 卡，Qwen 首帧）

s21 俯拍单人 pass 82（构图成立）、s23 断剑特写 pass 100、s2 近景 pass 88 但**灰底影棚不可用**、
s16 未重出。结论：该容量下"近景 + 场景"单通道不可兼得，需场景 inpaint / 合成图双路。

---

## 2026-12-30 第二批图：Seedance 2.0 四页增量 + 跨镜衔接自检 + 四处提示词根因（#411）

用户交来第二批 9 张图（《Seedance 2.0 小说转分镜导演提示词》1/4–4/4 + 导演级总览/01/03/04），
指令「学习图里的内容，并集成进本程序」。与 #408 那批大面积重叠，故只收增量。

### 一、新增判据（`director_vocab`）

- `BANNED_CAMERA`：图 03「禁止写横屏/竖屏拍摄」→ audit 判 warn；
- 独白第一人称：`_FIRST_PERSON` 不命中报「独白写成第三人称」；
- 对话署名：署名空或写成「两人/双方/众人/对方」报「台词没写清是谁说的」；
- 无依据光效：light 写粒子/光斑且动作里没有受力/法术词，报「光只写有依据的类型」；
- `audit_continuity()`：同场景相邻镜「道具在手 → 落地」翻转且中间没有松手/插下/掷出过渡 → 报衔接断裂；
  跪/坐/躺直接变站立且没有起身动作 → 报姿态跳变。判据自身异常返回 `-1` 并在报告里写明，不再静默成 0。
- `rules_block()` 追加三条（道具在手不得无故改变 / 一镜一主动作+时间区间连续 / 禁写横竖屏）。
- `test_director_vocab.py` 扩到 6 组、新增 7 条断言。

### 二、四处提示词根因（P45 ep1 五个 fail 镜）

- `staging.clause()` 体位守卫：动作含跪/俯身/倾倒时不再套「对称站立对视」，只给位置与间距；近景级双人间距 1.2→0.6 m。
- `script_service._weapon_owner_clause()`：动作写「斜插/嵌在/脱手」时改写成「武器不在任何人手里」，不再硬写 gripped。
- `script_service._multi_layout_hint()`：收口词由景别决定（近景胸上 / 中景腰上 / 全景才填满画幅），近景不再写 `hands at chest height`。
- `beauty.PLAIN_SHORT`：删掉 `plain honest expression` —— 基线档不许盖章情绪，表情只能由镜头动作提供。

### 三、实测

`probe_director_audit.py 65` 抓到 1 条真缺陷：`s19→s23「断剑」在手→落地，中间没有松手/插下/拾起类过渡动作`，
即 s23「道具没入画/动作不符」的根子。`rebuild-prompts` 后 s16/s21/s23 提示词出现
`their bodies held at clearly different heights`、s23 出现 `the weapon is not in anyone's hand`，
四镜 `plain honest` 全部消失。

## 2026-12-30 首帧残差收口：站位句重复方位 / 非人镜实拍口径 / 双人合成关闸（#410）

用户指令：「接着处理」（= 把 16 镜首帧重出跑完并修干净）。

### 一、`staging.clause()` 站位句重复方位（提示词级）
`_names()` 在标签重复时返回 `the figure on frame left`，而 `face_to_face` 模板自己又会
拼 `… on frame left and … on frame right`，两段叠加后提示词里出现
`the figure on frame left on frame left`（P45 s15/s16/s23 实测）——一句里两个方位，
模型按两个方位各画一半。

- `_names()` 改返回 `the left-hand figure / the right-hand figure`（不带方位）；
- `clause()` 末尾加兜底正则，把任何 `on frame X on frame X` 压回一句。

### 二、非人镜补"实拍特效"口径（`script_service._nonhuman_anchor_fix` 之后）
`水鬼` 这类非人角色连续被判"画风是 3D"。补三句：
`practical creature effects built as a physical prop on set, real wet organic surface,
photographed under practical set lighting`。s2/s9 提示词已实测吃到这条。

### 三、双人合成通道实测结论（`shot_service._qwen_multi_compose`）
中景/全景双人镜走"先出单人再合成"，两批实测：

| 镜 | 结果 | 耗时 |
|---|---|---|
| s15 | 2.0 头身（头大得离谱） | 1151s |
| s16 | 合成→回退 img2img，仍 content=false | **1973s+（33 分钟）** |
| s21（合成版） | 占画高 51%，与全景不符 | 866s |

关掉 `multi_compose`（走"Qwen 首帧参考图 3 张，每人一张脸"单次多参考）后，
同样的镜头 163–406s 出图、头身比正常。本轮对全部残镜用
`--param multi_compose=false` 重出，**默认策略未改**（这是用户 2026-12-08 拍板的高成本
路线，改默认需拍板）。

### 四、七张镜头卡"单拍化 / 撤人"（`backend/scripts/fix_cards_410.py`）
QC 判词绝大多数是**镜头卡本身单帧画不出**，不是提示词问题。改动逐条留档在脚本里：

| 镜 | 原卡问题 | 改法 |
|---|---|---|
| s2 | 近景只写"嘴唇翕动"，却把水鬼放进画面 → 退化成双人全身镜，且非人爪口径串到沈砚手上 | 撤水鬼，动作补成可见的单拍 |
| s9 | 水鬼资产板是人形女子，带进近景必然画成"绿色人形女子"（QC 判 3D） | 改纯物件镜：剑尖刺入水柱 + 蓝光 |
| s15 | 三拍动作（唤师父 / 眼睑颤动 / 目光移开） | 只留"转头唤师父" |
| s16 | 两拍（前倾探向 / 攥住） | 只留"五指扣紧断剑" |
| s18 | "恢复平静、语气淡漠地否认"是过程 + 听觉 | 改成可见的脸部单拍 |
| s21 | "走出 + 目光投向跪倒的沈砚"两拍，站位模板又把两人画成并排站立对望 | 改静态画面：一人跪坐、一人立其侧俯视 |
| s23 | 倾倒 + 沈鹤年触碰纹路两拍 | 只留"倾倒、断剑滑落砸礁石" |

### 五、重出结果（`face_lock=true, denoise=0.65, multi_compose=false`）
16 张 `qc=fail` → **11 张过检、5 张残留**（ep65 22/27 剧作镜 pass）。

| 批次 | 过检 | 残留 |
|---|---|---|
| 第一批（合成通道） | s4 94 / s5 88 / s12 94 / s13 100 / s14 82 / s20 82 | s2 s6 s9 s11 s15 s16 s18 s21 s23 s26 |
| 第二批（关合成，未改卡） | s6 94 / s11 94 / s26 88 | s2 s9 s15 s16 s18 s21 s23 |
| 第三批（改卡后） | s9 88 / s15 82 | s2 s16 s18 s21 s23 |

残留五镜的真实原因（都不是提示词，也不是参数）：
- **s2**：`嘴唇翕动` 这类微表情在单帧里读不出来，且出图落在中景（不是近景）；
- **s16**：双人中景两人抢握同一把断剑 → `右手差两倍以上`（巨手）；
- **s18**：`摇头否认` 同样是过程/听觉，帧里只剩中性脸；
- **s21**：全景双人仍被站位模板拉成"并排站立对望"，跪姿没落；
- **s23**：`断剑没入画`（滑落瞬间道具飞出画外）。

这三类要动的是**资产与判据**，不是再刷一遍：
1. 水鬼（角色 14）资产板是人形女子 → 任何带它的镜都会画成"绿色人形/3D"（s9 已用纯物件镜绕开，其余镜同理或重建资产板）；
2. 双人抢同一道具的镜缺 `hand_scale_guard`（手在两具身体之间被抓握动作放大成巨手）；
3. QC 的 `content=false` 只给一句"拍的不是镜头卡写的事"，没有"缺哪个元素"——定点重修只能靠人眼看帧，建议让视觉判定输出缺失项。

---

## 2026-12-30 景别一致性收口：宽景 / 举械 / 物件镜三类提示词自相矛盾（#409）

用户指令：「按失败清单逐张重出」。重出前先把"不改代码就永远重出成同一个错"的提示词
矛盾修掉——16 张 `qc=fail` 里有 4 张（s4/s12/s16/s13/s20/s21）是提示词自相矛盾造成的。

### 一、`director_pass.fit_framing()` 双向收口
- 全景/远景：摘掉 `clear readable facial features / catchlight in eyes / plain honest
  expression`，换成 `the face stays small in the frame … performance carried by body
  posture and silhouette`（原函数只处理"中景及更紧去宽景词"，反向没管）。
- 全景/远景：双人站位段的 `the two figures fill the frame` → `read at true size inside
  a wide frame`；有抬手动作时补 `hands read at true scale … no oversized hand`（s20 的
  唯一剩余判词是"左手比正常手大两倍"）。

### 二、新增 `director_pass.lift_guard()`
中景/近景 + 动作含举/挥/抡/劈 + 提示词含兵器 → 把 `the whole head and both shoulders stay
inside the frame` 升级成 `the whole upper body and the raised weapon stay inside the frame`，
并补 `tall vertical framing … the blade and its tip are never cropped`。
现场：s4「举起断剑过头顶」→ 剑被裁出画外，QC 判"缺断剑"。

### 三、新增 `director_pass.object_focus_guard()`
特写 + `task ∈ {insert, reveal, detail}` + 有道具 → 追加"物体是唯一清晰主体、身体部件只在
边缘虚化"。现场：s13「剑尖刺入水柱」被整段水鬼外观拉成人像中景。同镜按拍法改镜卡
（`characters` 撤成 `[]`、动作只写剑尖与水花），s13 重出后 `qc=pass 100 分`。

### 四、两处零售语汇污染
- `prompt_optimizer` 接地镜尾巴 `wherever shelves, counters or wall posters … the shelving
  towers over the figure` → 换成"矮墙/巨石/树干"，旧串进迁移表（`GROUNDED_TAIL_V3_LEGACY`）。
- `_frame_fill_clause()` 非零售场景的负向 `no shop shelves, no product displays, no store
  counter` → `no indoor furnishings visible`；物件特写场景槽 `nothing of the room appears on
  the glass` → `_OBJ_SCENE_EN = the set falls away into darkness behind the object`。

### 五、工具
- `POST /api/shots/{sid}/frame` 新增 `multi_compose`（多人镜"先出单人再合成"会把全景拼成
  近景，s21 合成后占画高 51%）。
- 新增 `backend/scripts/regenerate_frames.py`：按 idx 逐张重出、一张跑完再下一张、
  `--fail-only`（只挑 `qc_status=fail`）、`--param k=v` 透传、`--dry` 空跑。
- `probe_prompt_flags.py` 修两条假判据：全景认 `wide establishing shot`（不连续写法）；
  道具按中文名→英文词表映射（断剑→sword/blade/hilt），不再整集误报"道具没点名"。

实测：s4 203s `pass 94`、s13 123s `pass 100`、s20 244s `pass 82`；`probe_prompt_flags.py 65`
27 镜全 OK。s21 仍是 `content=false`（一张卡里两个人的连续动作，单帧画不出），已把动作
收成单拍后重出。

---

## 2026-12-30 ep65 补 atmosphere + 按 3 秒重排时长（#408c）

用户指令：「先把 atmosphere 补满，把它们压到 3 秒、重新排一遍时长」。

### 一、补 atmosphere（`backend/scripts/backfill_atmosphere.py`）

`atmosphere` 原本 27/27 全空 —— 这是上一轮"环境音只能靠场景名硬猜"的根因。口径
`地点 + 色温 + 空气质感` 三段、≤28 字，一镜一问（`gemma4:e4b`），27/27 模型生成、0 兜底。

两个坑都固化成判据：

| 坑 | 现象 | 修法 |
|---|---|---|
| 编天气 | 写出"狂风暴雨"，画面里其实没雨；这类词会被吃进画面提示词，凭空下一场雨 | 提示词：雨/雪/雷/风/雾只在「已有光影」或「动作」里出现才准写 |
| 动作当氛围 | "归墟海畔、水鬼扑击方向、冷色高对比" | 结构锁成三段 + `sanitize()` 剔掉含角色名/道具名/动作词的段 |

### 二、重排时长（`backend/scripts/retime_shots.py`，零 LLM）

台词 `ceil(字数/3)`、独白 `ceil(字数/4)`、念完 +1 秒表演停顿、`clamp(3,6)`；
无台词无独白 3 秒；集数卡不动。改 11 镜（9 镜静场压到 3 秒、s18 4→5、s24 3→4），
全片 **100s → 91s**（剧作镜 94→85 + 卡 6s）。旧时长快照 `data/ep65_durations_before.json`，
`--restore` 可回滚。

### 三、3 秒这条从"警告"升为红线

12-30 早些时候这一条还是警告：图 03 的"无台词镜 ≤3 秒"与项目"单镜 3~6 秒"在 4 秒这点打架，
程序不替用户拍板。用户这次选了压到 3 秒，于是 `director_vocab.audit_shots` 改判 **error**，
`test_director_vocab.py` 对应断言同步从 warn 改 err。

### 四、补完自检（全绿）

```
27 镜：台词超字数 0 / 独白超字数 0 / 无台词镜超 3 秒 0 / 动作笼统 0
       场景同前 0 / 缺音效 0   →  红线 0 条、提示 0 条
```

### 五、边界

时长只影响后续视频生成与剪辑时间线；ep65 目前无已生成视频，重排不产生"产物时长对不上"。
若某集已出过视频，重排必须连视频一起重出。
## 2026-12-30 ep65 补 sfx：只改一列，27/27 合规（附 #408）

### 一、为什么不重拆

重拆整集会重新分配镜号，已有首帧/视频/配音文件名全按 idx 拼，一动就错位。所以写
`backend/scripts/backfill_sfx.py`：**只改 `shots.sfx` 一列**，`card_kind` 卡跳过，只补空不覆盖。

### 二、三种来源写进同一个字段

| 来源 | 触发 |
|---|---|
| 模型生成 | `gemma4:e4b` 一镜一问、`json_mode`、`num_predict=160`（26 镜） |
| 半兜底 | 模型只给出一半 → 缺的那半按关键词表补（格式永远两段式） |
| 全兜底 | 输出不可解析 / LLM 不可用（1 镜，s27） |

### 三、两处踩到的坑

1. 一次问 6 镜会漏项，`idx` 还会写成 `"s1"` 字符串 → 改一镜一问 + `normalize()` 容错。
2. 模型爱写「动作音效：无」而该镜明明有动作（s18/s24）→ 加判据：`subject_action` 非空
   且动作段是"无"时按动作关键词补一条，`--idx 18,24 --overwrite` 定向重写。

### 四、结果

补前：27 镜 sfx 全空，`director-audit` 缺音效 27。
补后：**缺音效 0**，27/27 均含「环境音效 + 动作音效」两段；时长合计仍 100s、镜号未动、其他字段零改动。

**短板照实写**：环境段 27 镜同一句（本集只有归墟海畔一场戏），且这 27 镜的 `atmosphere`
原本也是空的——环境声只能靠场景名推，层次不够。要更细得先补 `atmosphere`。
## 2026-12-30 导演级分镜规范：四条文字红线进代码（#408）

用户交来四张《小说转分镜·导演级提示词》截图（02 输出格式 / 03 景别·拍摄·运镜·台词字数 /
04 动作表演·台词独白 / 05 特效音效·交付自检），要"学习 4 张图里的内容，并集成进本程序中"。

### 一、为什么新开一层

`director_pass`（#323）管运镜弧线/轴线/光影/落地，`shot_guard`（#345）管依赖/景别限制/证据链，
两者都不管**文字层面硬指标**。新模块 `backend/app/services/director_vocab.py`，零 LLM。

### 二、判据与词表

- 15 组词表：景别 / 机位 / 机位叙事 / 运镜 / 转场 / 光影 / 动作 / 打斗 / 兵器 / 异能 /
  特效（动作类 + 抒情类）/ 音效（环境 + 动作）。
- 字数：台词 3 字/秒、独白 4 字/秒（2s→6/8、3s→9/12、4s→12/16，与图 03 逐格对齐）；无台词镜红线 3 秒。
- `audit_shots()` 六项：台词超字数 / 独白超字数 / 无台词镜超 3 秒 / 动作笼统 / "场景同前" / sfx 空缺。
- `rules_block()`（913 字）接进拆镜 system prompt；`vocab_block()` 给接口。

### 三、接入

| 位置 | 改动 |
|---|---|
| `script_service` 拆镜 system | 追加 `rules_block()` |
| `shot_guard` 第 ⑧ 组 | errors 全量并入、warns 前 12 条折叠，`stats["director"]`，`report()` 加一行 |
| `GET /api/director-vocab` | 词表 + 字数表 |
| `GET /api/episodes/{eid}/director-audit` | 整集完整清单 |
| 分镜页「🎬 导演自检」 | 六项计数 + 明细面板 |

### 四、两处踩到的坑

1. **片头/片尾集数卡混进自检**：`card_kind` 非空的卡不是剧作镜头，第一版报出"片头卡没写
   subject_action / 无台词 4 秒"两条假缺陷（29 镜 vs 27 镜的差）。三处（shot_guard / API / 探针）
   统一按 `shot_guard` 既有口径剔除。
2. **口径冲突**：图 03 要"无台词镜 ≤3 秒"，本项目既有规则是"单镜 3~6 秒"（12-09），4 秒这一格正面打架。
   改判**警告而非红线**，文案写明冲突，由剪辑节奏决定。

### 五、首验（P45 ep1 = episode 65）

`27 镜：台词超字数 0 / 独白超字数 0 / 无台词镜超 3 秒 8 / 动作笼统 0 / 场景同前 0 / 缺音效 27`。
8 镜为 4~5 秒静场镜（按警告报）；**sfx 27/27 全空**，是图 05 那条缺位的直接证据。

### 六、测试与脚本

- `backend/scripts/test_director_vocab.py`：5 组断言（字数表逐格、台词解析、红线判定、词表完整性、
  rules_block 关键句与长度），全过。
- `backend/scripts/probe_director_audit.py <eid> [--all]`：只读探针，改判据时秒验。
- 截图：`docs/screenshots/p46/06_director_audit_ui.png`。

### 七、边界

- 新提示词只对下一轮拆镜生效，ep65 的 sfx 仍是空的（本轮不改数据）。
- 文本层不看画面；画面缺陷仍归 `frame_qc` / `hand_qc`。
- 中文口径，英文 prompt 侧不读。
## 2026-12-30 角色"太普通"：短剧角色原型库（18 原型 + 结构基线）

用户现场：「帮我找一些短剧常用角色的提示词模板，整合进程序的角色模板库里。现在生成的角色都太普通了，
不符合人类审美。」

### 一、根因（不是底模）

落库槽位典型是 `face: oval face, black eyes, straight nose` + `makeup: 空`。
形容词（handsome/beautiful）只会把脸往平均值拉；人类觉得好看靠**骨相 + 五官 + 妆造 + 发丝层次 + 1 个记忆点**。

### 二、新增模块 `backend/app/services/cast_templates.py`

| 内容 | 说明 |
|---|---|
| `TEMPLATES` | 18 个短剧高频原型：现代男 4（霸总/桀骜太子爷/赘婿/战神）、现代女 6（白月光/清醒大女主/恶毒女配/后妈/灰姑娘/萌宝）、古装男 4（仙尊/魔尊/帝君/少年将军）、古装女 4（仙子/小师妹/魔女/太后） |
| `_BASELINE` | 男/女 × 古装/现代 四条**只讲结构**的兜底基线（没有别名可命中的角色，如"修剑人""老船夫"） |
| `harmonize()` | 显式 key → 别名命中 → 基线；**只补空、只升级空洞、不覆盖已有具体设定**；非人角色整体跳过 |
| `is_plain_face()` | 判据改为「**一个骨相锚词都没有**」。旧判据（段数≤2 且无锚词）会放过 `oval face, black eyes, straight nose` 这种三段平均脸——这正是"还是太普通"的直接原因 |
| `guide_line()` / `negative_extra()` | 给 LLM 的硬要求 / 给负向的挡词（网红脸、塑料感、幼态、无骨相） |

记忆点与年龄痕迹（痣/疤/雀斑/酒窝/耳洞/wrinkle/lines of age/beard/grey）在换脸时**逐段接回**。

### 三、接入四处

| 位置 | 改动 |
|---|---|
| `script_service.sanitize_asset_slots`（character 收尾） | 角色槽位唯一收口，原型在此合并（异常只打日志不中断） |
| `script_service.rebuild_slots` | 反推后按名字+描述命中，再走一次 `sanitize_asset_slots` 收敛；进度文案显示命中原型 |
| `SLOT_GUIDE["character"]` / 重铸提示词 | 要求写 cheekbones/jawline/nose bridge/眼型/唇形 + 记忆点；`makeup` 不许留空；禁止平均脸 |
| `negative_lib.pack`（kind=face/closeup） | 追加上文负向（object/scene 镜不加，省预算） |

API：`GET /api/cast-templates`、`POST /api/characters/{cid}/cast-template`（`force=false` 保底 / `true` 覆盖）。
前端：角色卡底部「🎭 角色原型库（短剧高频人设）」面板，下拉 + 套用/覆盖套用，回执写清改了什么。

### 四、验证（本机实跑，零显卡）

- `scripts/test_cast_templates.py`：62 项断言全过（完整性 / 骨相锚词 / 8 组别名 / 只补空 / 平均脸升级 /
  记忆点保留 / 非人不套 / 基线兜底 7 例 / guide 与负向）。
- `scripts/probe_cast_on_db.py 45`（只读）：沈砚、沈鹤年均落 `baseline_male_ancient`，face 前→后可见骨相补齐，
  服装/发型/配色不动，水鬼跳过。
- `scripts/probe_cast_api.py 13`：真接口 200，`makeup` 由空补齐，`base_prompt` 正常重算；改库前快照、跑完还原。
- 负向接线抽查：`pack(kind="face")` 36 词含 influencer，`pack(kind="object")` 28 词不含。

### 五、P45 沈砚真出图 A/B

对沈砚套结构基线后重渲染角色板（任务 150，768×1024，约 3 分钟，旧版本保留）：

| 维度 | 改前 | 改后 |
|---|---|---|
| 脸型 | 偏圆偏宽、下颌角方、下颌线糊 | 长窄脸、下颌线清晰收向尖下巴 |
| 颧骨 | 平、面中塌 | 有支撑、面中有立体 |
| 眼 | 内眼角圆、上睑厚 | 内眼角略尖、外眼角微挑（凤眼），眼窝更深 |
| 唇 | 偏厚、嘴角下垂 | 上唇薄、唇峰成形 |
| 记忆点 | 左颊刀疤 | 刀疤保留 |
| 服装/道具/配色/版式 | 破旧黑袍 + 腰间断剑 | 完全一致（原型库不碰服装） |

`docs/screenshots/p46/03_face_ab.png`（脸区对比）、`02_waist_compare.png`（断剑仍在）。
结论：中等幅度的"去平均脸"，不是换头；代价是表情比改前温和、发丝更顺。

### 六、顺手修掉：`face_visual` 与新脸打架

`face_visual` 是 qwen3-vl 从**旧板**反读的五官描述（`shot_service._vl_face_visual`），
旧板是平均脸 → 写的是 `square jaw face`；脸换成"长窄脸"后它仍留在槽位里，提示词自相矛盾。
`harmonize` 现在一旦换脸就清掉 `face_visual`，交给下次出图时 VL 按新板重新反读。

### 七、第二个验证对象：沈鹤年（含两个真 bug）

沈鹤年（P45 老船夫 / 沈砚的师父，9 键、`makeup` 与 `accessories` 都空）套同一条基线重渲，
`docs/screenshots/p46/05_shen_henian_sheet_ab.png`（整张三视图）、`04_shen_henian_face_ab.png`（脸区）：

| 维度 | 改前 `angular face, deep-set eyes, subtle lines of age` | 改后 |
|---|---|---|
| 脸型 | 宽、下颌角方、面中平 | 窄长脸、下颌线清晰 |
| 颧骨 | 平 | 有支撑、不过度外扩 |
| 眼 | 圆、上睑厚 | 窄长（凤眼走向）、眼窝更深 |
| 唇 | 偏厚 | 上唇变薄 |
| 年龄痕迹 | `subtle lines of age` | **保留**（按记忆点逐段接回） |
| 服装/发型/版式 | 深靛长袍、长发束起、四格 | 完全一致 |

**坑①：剧本正文污染别名匹配。** 第一次重渲凭空多出
`accessories: white jade crown, silver hairpin`。不是原型乱写：`sanitize_asset_slots` 把
「描述 + 整集剧本」当匹配文本喂给 `harmonize`，正文里"转向师父沈鹤年"的「师父」是 `xian_zun`
的别名 → 老船夫被判成仙尊，空的 `accessories` 被玉冠银簪补上。
修：`_match_scope()` 只取第一行且 ≤100 字（描述落库实测 90 字，剧本正文进不来）；
**基线判年代仍看全文**，剧本里的仙/宗/宫仍是有效证据。

**坑②：装扮类槽位不能"只补空"。** 已有深靛长袍 + 束发的长辈，`accessories` 空是"他不戴东西"，
不是"没写完"。修：按**进来时**的槽位算 `_dressed`（identity/clothing/hair 填了几样），≥2 就
不让原型填身份/发型/服装/配饰/姿态/配色，只补 `face`/`makeup`；空白角色仍吃整套原型。

两条都进了 `scripts/test_cast_templates.py` 第 ⑩ 组，现 **72 项断言全过**。

### 八、边界

原型库只补"脸/妆/发"的结构，不替代服装设定；出图质量最终仍取决于底模。
UI 演示时对沈鹤年套用过一次「仙尊」（保底模式），已按原 `prompt_json` 字节数（405）还原，P45 资产未改动。
沈鹤年改前槽位快照 `backend/data/p45_c13_snapshot.json`（未跟踪）；新版角色板
`p45_portrait13_sheet_901239475.png` / `..._face_901239475.png`，旧版 `..._2004364170.png` 保留。

---

## 2026-12-29 三条拍板落地：默认 0.65 /「顺带锁脸」默认开 / 多人镜归属 + 服装色

用户看完 d0.70 对照后拍三条：默认档换 **0.65**、「顺带锁脸」批量**默认勾选**、
多人镜「人脸↔角色归属」**要做**；并指出 s1 上衣偏米白、不是棕麻色。

### 一、默认档与勾选

| 位置 | 改动 |
|---|---|
| `face_lock.py` | `FACE_LOCK_DENOISE = 0.70 → 0.65`（更保底、改动更小） |
| `frontend/src/App.jsx` | `faceLock` 初值 `false → true`；勾选与「🔒 锁脸」chip 的 title 写明 0.65 档与多人镜行为 |

### 二、多人镜归属（`face_lock.py` 重写）

- `detect_faces_raw()`：`box/score/5 点 lms`，面积过滤（≥ 最大脸 40%）+ 按 x 排序；
- `_arcface()` / `_align_112()` / `_embed()` / `ref_embedding()`：机上 `buffalo_l/w600k_r50.onnx`，
  ArcFace 五点对齐 + L2 归一，带嵌入缓存；
- `_assign_faces()`：余弦贪心匹配，`FACE_ID_MIN_SIM = 0.28`，一人只认一张脸；
- `_lock_one()` 抽出单脸流程；`lock_frame()` 单人走老路，多人"归属 → 逐张锁"，meta 写
  `mode: multi` + `faces[]`（`character`/`sim`/`face_box`/`crop`）；
- **新增侧脸闸** `face_yaw()` + `FACE_MAX_YAW = 0.35`：正脸板重绘近侧脸会把脸"掰正"
  （s11 陆小满 yaw −0.711，锁完眉更浓、颊更平），越界跳过并在 `note` 写明。

实跑 s11（shot 116，苏见月 + 陆小满）：检出 2 张脸 → 苏见月 sim 0.517、陆小满 sim 0.302 →
侧脸闸跳过陆小满 → `locked 1/2`。对照 `docs/screenshots/p44/24_multi_lock_ab.png`、
`25_multi_lock_zoom.png`。

### 三、服装颜色漂移（米白 → 棕麻）

四档措辞探针（同 seed / 同工作流，只改文本，`docs/screenshots/p44/23_color_probe.png`）：
原样 / 只换色名 / 只加 `dyed` / 前置 `costume colour locked` 全部仍是米黄；
**只有服装段内加一句 `the tunic is dyed deep earthy brown all over` 才变回棕麻**（尺寸不变）。
全改长句那版颜色也准，但词太长把景别挤掉、人被画小。

落地（`character_bible.py`）：`_COLOR_TO_DYE` + `dye_name()` + `upgrade_colors()`（色名→染料色名，
上衣补 `dyed`，白系不动）+ `dye_clause()`（整件染色陈述，褐色沿用探针逐字验证的措辞）；
`bible_neg()` 补 `undyed natural linen / unbleached hemp colour / raw beige cotton / white undershirt`。
主帧通道 `shot_service._look_tokens` 与 `bible_prompt`（锁脸/单人/合成）都调用。
染色句只看上衣：拿下装颜色去说"袍衫染色"会把裴照的深蓝袍说成裤子的炭灰（踩过）。

实跑 s1（任务 131）：棕麻短衫 + 棕带 + 棕裤 + 草鞋，锁脸 0.65（脸框 63×83）。
残留：这一版人物偏左、景别比镜头卡略近，属构图/景别权重，另行处理。

---

## 2026-12-29 脸区锁脸（方案 A）：只重绘脸，不动构图

承接「返修后，人物细节还是有差异」和随后的「IPA 锁脸，是否能独立做？」。答案是能，
而且不该往 IPAdapter 那条路走——先做了探针再落地。

### 一、探针：SDXL + IPAdapter FaceID 四组全废

本机有 `ip-adapter-faceid-plusv2_sdxl`、CLIP vision、insightface、SDXL 底模，零下载即可跑。
底图 s1 首帧 + 参考图资产板面部特写，`{国漫V3, 3D电商} × denoise {0.35, 0.50}`：

| 组 | 结果 |
|---|---|
| 国漫V3 d0.35 / d0.50 | 脸变胖、唇变红、泥点被画成"刺青"；d0.50 更像另一个角色 |
| 3D电商 d0.35 / d0.50 | 同上，且画风从 Qwen 的 3D 国风滑向 SDXL 味 |

死因两条：① FaceID 的 identity embedding 是真人脸分布，3D 卡通风脸属于分布外；
② SDXL 与 Qwen 不同源，"重绘回来"这个动作本身就不成立。
对照条 `docs/screenshots/p44/20_faceid_probe.png`。

同源通道另探：Qwen img2img `denoise 0.30 / 0.40` 几乎不动（等于没做），`0.65 / 0.80` 才把
脸宽 / 下颌 / 眉位拉向资产板；0.80 更贴但略显老 → 当轮默认 0.70，随后按用户拍板改 **0.65**。

### 二、落地物

| 文件 | 改动 |
|---|---|
| `backend/workflows/face_lock_qwen.json` | 新增。Qwen-Image img2img 模板（init → `ImageScale 848` → `VAEEncode` → `KSampler denoise 0.7`），`TextEncodeQwenImage21` 带参考图 |
| `backend/app/services/face_lock.py` | 新增。`detect_faces()`（yuNet，零下载）、`_square_crop()` 1.7×、`_paste_back()` 椭圆羽化 + 轻锐化、`face_prompt()`、`lock_frame()` |
| `backend/app/services/shot_service.py` | 首帧出完、写卡前插入锁脸；`_record_frame` 增 `extra_meta` 把 `face_lock` 写进 `.meta.json` |
| `backend/app/api.py` | `POST /api/shots/{id}/frame` 与 `POST /api/episodes/{id}/batch-frames` 各加 `face_lock` / `face_lock_denoise` |
| `backend/app/services/pipeline_service.py` | 勾锁脸 → 强制 `use_chain=False`（链式接力不经过锁脸，否则一半镜头没锁） |
| `frontend/src/App.jsx` / `index.css` | 首帧节点「🔒 锁脸」chip + 批量条「顺带锁脸 (+20~28 分钟)」勾选（默认关） |
| `backend/app/adapters/comfyui_adapter.py` | `index_by_class` 跳过非 dict 项（模板里的 `_comment` 备注曾让整个模板一提交就 `AttributeError`） |

### 三、跳过条件

单人镜 + 只检出一张脸；脸框短边 ≥ 40px；有脸锁参考图；非片头/片尾集数卡。
多人镜 v1 直接跳过并在 meta 写明原因；此限制已在上面「三条拍板落地」里补齐（ArcFace 归属 + 侧脸闸）。

### 四、实跑（P44 ep1 s1，768×1344，任务 129：脸框 58×76，裁片 131px）

`docs/screenshots/p44/21_facelock_ab.png`（资产板 / 锁脸前 / 锁脸后 d0.70）：
眉形从细上扬眉修回粗平眉、脸型变宽下颌更方、眼形收窄；贴回无可见方框。

调试中修掉的四处：

1. **模板 `_comment` 让整条链路静默失败**：`wf` 里混进一个字符串，`index_by_class` 直接
   `AttributeError: 'str' object has no attribute 'get'`，被 `generate_shot_frame` 的兜底
   except 吞成 `{"error": ...}`，界面上只看到"跳过"。已删注释项 + 适配器加类型判断。
2. **泥点被重绘成大块黑斑**：正向里的 `dirt/smudge` 从句与 init 像素里的泥点叠加，d0.55/0.60/0.70
   三档都犯。加 `_strip_dirt()` 摘掉正向脏污从句，负面补 `heavy dirt / soot patch / freckles / mottled skin`。
3. **纹理麻点**：脸区只有一两百像素，重绘在 848 上做，缩回目标尺寸时把放大里"编"出来的高频皮纹
   压成一片密集小点。缩之前过一次 `MedianFilter(7)`，再 `UnsharpMask(1.0, 100%)` 找回五官。
4. **原脸信息被洗掉**：全替换会把上一轮刚补回的泥点、颧骨阴影抹平 → 贴回时混 12% 原脸。
5. **肩膀被磨平**：蒙版原来取"1.7× 脸框裁片的内切椭圆"，等于一路铺到胸口，衣领/肩线的明暗被抹平。
   改成按**脸框**画椭圆（横向 ±0.42w、纵向眉上 0.55h → 下巴下 0.42h，按 0.16h 羽化）。
6. **假脸把单人镜判成多人镜**：yuNet 在书页/卷轴/扫帚这类强纹理上会给假框，`00024` 就被判成
   "检出 2 张脸"直接跳过（画面里只有一个人）。`detect_faces()` 现在取 `score` 过滤 < 0.55，
   再按面积把比最大脸小 60% 以上的框丢掉。

顺带发现：`face_lock_qwen.json` 的 seed 固定为 0，同一张 init 第二次跑会命中 ComfyUI 的节点缓存
（几秒返回、不重新采样），调后处理参数时正好省时间；换 init 图则一定重跑。

残留（照实记）：脸小于 ~60px 的远景镜里，重绘的脸比原帧略"平"（磨皮感，4× 放大可见）；
近景/特写不受影响，收益也最大。

---

## 2026-12-29 P44 身份返修第二轮：槽位尾段被词数预算整段丢弃（"返修后细节还是有差异"）

用户看过第一轮返修（`18_identity_fix.png`：资产板 / 旧 s1 / 返修 s1 三联）后说
「返修后，人物细节还是有差异」。逐段对完资产板，差的不是脸，是**每个槽位的最后一段**，
而它们恰好是这个角色最好认的三样东西：

| 槽位 | 末段（设定原文） | 旧口径 4 段 / 12 词 | 结果 |
|---|---|---|---|
| `face` | `dirt smudges on both cheeks` | `square rounded face`(3) + `thick straight eyebrows`(3) + `plain honest features`(3) = 9，第 4 段 **6 词超预算** | 两颊泥点整段丢弃 → 白净脸 |
| `hair` | `a few loose strands at the temples` | `black hair tied into a small topknot bun`(7) + `short sides`(2) + 末段(7) = 16 | 额角碎发丢弃 → 油头 |
| `clothing` | `straw sandals` | `brown coarse-hemp …tunic`(5) + `brown cloth sash`(3) + `…trousers`(4) + 末段(2) = 14 | 草鞋丢弃 → 深色布鞋 |

三段**全部**被整段砍掉。所以这不是"模型不听话"，是那三句话根本没发出去——
`_look_tokens` 的历史注释里写着"取前 3 段、最多 12 词"，那个 12 是为了 77 token 的 SDXL
时代定的，Qwen 通道早就用不上了。

**改动（都在提示词层，不碰模型、不碰显存）**

1. `shot_service._look_tokens`：预算改按人数——**单人 5 段 / 18 词**，多人 4 段 / 14 词；
   另外加一条"关键标记段绕过预算"规则（`_MARK_SEG_RE` + `_SHOE_SEG_WORDS`）：
   泥点/痣/疤/雀斑/碎发/刘海/草鞋这类**认人用**的词，即使超出预算也补回来（每条 2–6 词）。
   `max_chars` 700 → 860（新身份句更长，700 会在半句处截断）。
2. `shot_service._face_marks`：把 `dirt/mud/smudge/grime` 与 `freckles/pockmarks` 提成
   固定标记（原来只认痣和疤），输出带 `clearly visible`——只写 "dirt smudges" 时出图是
   "几乎看不见的一点脏"，加这两个词才变成一条可见的画面事实。
3. `_look_tokens` 单人身份句升级：`same face and same hair, detailed expressive eyes`
   → `identical person, the face is copied from the reference images without any redesign:
   identical facial proportions, identical eye shape and size, identical eyebrows,
   identical jawline, identical skin tone, identical hairline`。原句里
   **`detailed expressive eyes` 是美化指令**，正是"眼睛比资产板大一圈"的来源，已删。
4. `character_bible.bible_of`：`identity` 只写文字年龄（`male, young adult, outer disciple
   servant`）时 `who` 只剩 `chinese man`，年龄锚整段丢失 → 文字年龄也进 `who`；
   `face` 取 `face_visual` 前 4 段（肤色常写在第 4 段）。
5. 新增 `character_bible.bible_neg()`：按六层反推负面——麦色↔`pale porcelain skin, airbrushed
   flawless face`；草鞋↔`closed leather shoes, cloth slippers, sneakers`；粗麻↔`silk brocade,
   glossy satin`；束发↔`loose hair over the eyes`；方宽脸↔`sharp pointed chin, V-shaped
   jawline`；平直粗眉↔`slanted angry eyebrows`；年轻角色↔`child proportions, oversized head`。
   接线 `shot_service._bible_neg_for_shot()`，进 `_qwen_frame` 的 neg（多人镜的 neg 同源传递）。
6. **首帧也上景别硬约束**（此前只有合成图走 `_plate_size_clause`）：中景在 9:16 竖幅里
   被场景空间词拉成"整间藏经阁 + 三成画高的小人"，脸只有几十像素，身份返修根本没法验收。
   现在头尾各钉一次，并把「wide shot / full body in frame / distant tiny figure」压进负向。
   中景句改成**位置中性**（`centred in the frame and fills most of the vertical frame,
   cropped between the waist and the knees`）——写 "head close to the top edge" 会把人物
   挤到画幅下角（00014 实测，人占高不到 1/4，比不写还差）。

**实跑（P44 s1，同一镜连续多版）**

`00009`（第一轮返修，QC 仅判景别）→ `00012`（补尾段后：发髻/碎发/麻衫/褐裤/草鞋全到位，
但景别仍是全景）→ `00013`（加景别硬约束：中景成立）→ `00014`（景别句写"头顶靠上边缘"
反而把人挤到左下角）→ `00016`（位置中性句，居中占满）→ `00018`（再加脸型/眉型负面）：
**发髻 + 额角碎发 + 粗平眉 + 圆方脸 + 麦色 + 两颊泥点 + 褐色粗麻交领短衫 + 褐灯笼裤 +
草鞋**，与资产板同一套行头、同一张脸。对照图 `docs/screenshots/p44/19_identity_fix2.png`。

**残留（据实说）**：泥点在放大图里偏"大块脏斑"，板上是细碎泥点；脸仍比资产板年轻一点点；
眼睛比板上略细长。这三项属于"同一角色的可接受渲染差"，不是换人；再压需要换更强的
脸型约束（IPA/锁脸），当前 Qwen 通道没有这条路。

## 2026-12-29 文本上限自动续写：输出续写 / 输入分段 / 生图提示词续段（三处一起）

用户口径原话：「增加如遇到模型提示词文本上限，在新的里面自动续写功能」。追问后确认指"全部"，
即三处上限都要在新请求里接得上：**LLM 输出被截断**、**LLM 输入超上下文**、**生图提示词超编码器上限**。
三处都是"撞上限才动"，没撞上限的请求完全不受影响。

**新模块 `backend/app/prompt_budget.py`**

- `est_tokens()`：中文 0.95 token/字、英文 1.35/词、数字 1.0/位、标点 0.4。
- `split_prompt(text, limit)`：按子句（尊重括号内逗号）顺序累加，切「前段 / 续段」；
  口径与提示词写作顺序一致——画风→景别→主体→场景留前段，站位/手部/光线/质感进续段。
- `budget()/note()`：读配置、出人话日志。

**A. LLM 输出被截断 → 续写（`ollama_adapter`）**

- `_post_chat()` 改为返回 `(text, done_reason)`；`chat()` 见到 `done_reason == "length"` 且
  `llm.auto_continue=on` 时进 `_continue_tail()`。
- `_continue_tail()`：把已写内容**尾部 1500 字**当 assistant 消息塞回去 + 一句"紧接着断点继续、
  不要重复"，重新请求，拿到增量后按"后缀==前缀最长重合"剪裁拼上，最多 `continue_rounds` 轮。
  JSON 任务的续写请求**不带** `format: json`（强制 JSON 外壳会让模型从 `{` 重新开头）。
  另判"整篇重写"：新内容与旧内容前 200 字重合度极高时取更长的那份，不再拼接。
- 实测（`data/_probe_autocont.py a`，gemma4:e4b，`num_predict=120` 强制撞上限）：
  关 146 字 / 16s → 开 545 字 / 39s，日志 `[续写] 第 1~3 轮 +136/+127/+137 字`。

**B. LLM 输入装不下 → 分段处理再合并（`ollama_adapter`）**

- 进 `chat()` 前先估长度，超过 `num_ctx × llm.input_budget_ratio`(0.78) 就进 `_chunked()`：
  只切**最长的那一段材料**（`\n\n` 分隔），其余指令原样保留；按行累加到
  每段 ≤ `num_ctx×0.45` 字符，最多 8 段；每段带 `【材料第 i/k 段】` 标记跑同一个任务，
  最后再要一次"合并成一份、保持原格式"。
- 兜底：真被 Ollama `400` 打回（估算低于实际）时，就地补一次 `_chunked()`；
  切不动就按原样发并把"尾部可能被截"写进日志。
- **实跑踩到的坑**：首版估算把 5321 字的名册估成 2646 token（实际 ~4200），分段没触发，
  请求被 Ollama 直接 400（`input length exceeds context length`）。原因有两个：
  ①中文按 0.75/字偏低；②"第N条：…"这种编号短句里的数字按"词"算，漏了整串数字位。
  改 0.95/字 + 数字 1.0/位后 4577 token，正常触发。
- 实测（`_probe_autocont.py b`）：5321 字名册、`num_ctx=4096` → 切 3 段 + 合并，43s 出结果。
- **口径边界（照实写）**：分段是 map-reduce，"逐段提取/概述/改写"没问题；
  "全量统计"会漏（同一份名册问"扫地/看火各多少次"，真实 40/40，分段合并答 36/30）。

**C. 生图提示词超编码器上限 → 切段续写（`shot_service` + ComfyUI）**

- Qwen 的文本编码器对 `prompt` 内部截断，超出的后半段**静默丢弃**（日志无痕迹）。
  现在超 `img.prompt_token_budget`(512) 时：前段照旧进第 1 个编码器，续段复制一个
  `TextEncodeQwenImage21` 节点写进去，两个条件用 `ConditioningConcat` 拼起来重接正向。
- 两个必要位置（少一个就有一半镜不生效）：
  ①`_qwen_frame` 的单人首帧；②`_qwen_t2i`——多人镜的"单人图 ×2 + 合成图"都走它。
- **必须在正向拼装完成之后切**：`shots.image_prompt` 落库 2280 字符，运行时注入风格锁 /
  场景词 / 站位 / 人体约束 / 族尾锚之后实际发给编码器是 4068 字符（P44 s11 实测）。
  第一版把切段写在 dedupe 之后，等于拿半截字符串判断，`[续写]` 一次都没打。
- **真 bug（ComfyUI 400）**：拼完后那轮"把所有引用 `[enc,0]` 的节点改接 `[cat,0]`"，
  把新拼的 `ConditioningConcat` 自己的 `conditioning_to` 也改了 → 自引用，
  `ConditioningConcat：25 (ConditioningConcat) -> 25 (ConditioningConcat)`，
  整镜回退成左右拼接。修法：改接时跳过新加的两个节点。
- 实测（P44 s11，多人合成镜）：`[续写] … 生图提示词 878 token 超预算：预算 512 / 前段 388 /
  续段 490 → 续段走第 2 编码器`，`节点 24→25，改接 2 处正向引用`（KSampler.positive 与
  NAGuidance.positive）。单人镜（P44 s1 一类）前段 200–380 token，不触发，行为与改前完全一致。

**配置与界面**

- `settings.py`：`llm.auto_continue / continue_rounds / auto_chunk / input_budget_ratio`，
  新增 `img` 组 `prompt_token_budget / prompt_tail_concat`，并加 `as_bool(group,key,default)`。
- 配置页「模型」标签新增一组「文本上限自动续写」6 个开关（都即时生效），
  写明代价：续写每轮要重跑一次生成、分段会把一次请求变成 3–8 次。

## 2026-12-29 身份漂移返修：资产板与首帧「不是同一个人」的真因在文字层

用户现场：项目 44 的陆小满，资产板是束顶发髻 + 粗直眉 + 方脸 + 褐色麻衣 + 草鞋，s1 首帧是散发 +
细眉 + 白净小脸 + 米白上衣。确认成立后逐层倒查，结论不是参考图选错——Qwen 首帧通道本来就没有
IPAdapter / 锁脸（`_qwen_frame` docstring 已写明），身份全由锚词决定，而锚词被三处文字自己拆掉。

**① `beauty.py`：普通脸不许套颜值词**

- 新增 `_PLAIN_KW`（simple/plain features、round/square face、dirt smudges、sun-tanned、scar…）、
  `is_plain(slots)`、`PLAIN_SHORT`。
- `subject_tokens()` 命中普通脸时返回 `clear readable facial features, matte natural skin,
  plain honest expression`，不再给 `handsome, sharp refined features, luminous skin`——
  这句原来和锚词 `round face, simple features` 直接对冲，且在尾部权重更高，把方脸重画成通用帅哥。

**② `script_service._char_short`：肤色按槽位，不再一刀切**

- 原逻辑只区分 `porcelain` 与 `light warm skin tone`；现在识别 sun-tanned / tanned / bronze /
  olive / weathered / dark skin，晒黑的杂役不再被写成白皮。

**③ `shot_service._look_tokens`：缺颜色、缺形制时补最低限度**

- 新增 `_palette_color(slots)`：服装段没有颜色词时用 `palette` 主色打头（earth tones/brown → brown）。
- hair 段没有形制词（bun/topknot/tied/short…）时补 `tied back`。
- 两处都打 `[P44]` 日志，便于实跑核对。

**④ 资产数据按已出的板子回填（P44 三角色）**

- 陆小满：small topknot bun / thick straight eyebrows / square rounded face / 褐色粗麻交领短衫 +
  布腰带 + 褐色灯笼裤 + 草鞋 / sun-tanned；脸描述重写。
- 裴照：墨蓝交领长袍 + 黑靴 + 小发髻 + 粗眉长脸。
- 苏见月：深蓝交领宗袍 + 白内领 + 发髻 parted bangs；`face_visual` 原是 VL 残句
  （`narrow almond (since the eyes are...`），整段重写。

**⑤ 实跑（同镜 s1，只改文字不重出资产）**

- 00005 旧口径：散发/细眉/米白上衣 → QC pass 94（分数没抓到身份问题）。
- 00007：发髻、粗眉、粗麻短衫 + 布腰带、麻质宽裤、草鞋到位 → fail「下装要棕，画面浅灰」。
- 00009（服装段补棕色）：褐色短衫 + 褐色灯笼裤 + 草鞋 + 发髻，与资产板同一套行头 →
  fail「景别偏了：要中景，接近全景」。

**⑥ 顺带查出：ep2/ep3 的拆解从未跑成**

- 任务 92/93 的 `params.episode_id` 都是 5、desc 都写「第1集」，`result` 与 91 一致，
  任务却都报 `done`；`episodes` 表 ep2/ep3 仍是 `script`、`shots` 只有 ep1。
- 判据改为看 `episodes.status == 'broken_down'` 且 `shots` 有行，不能只看任务状态。

## 2026-12-29 多人站位法落地：从「站成一排」到「安排观众的眼睛」

用户口径：学习 7 张《AI 短剧站位指南》的站位方法与提示词，并集成进程序。

**① 新模块 `backend/app/services/staging.py`（纯字符串，零模型调用）**

- `PATTERNS`：11 种站位——并排 / 面对面 / 一前一后 / 前景+后景 / 背靠背 / 斜侧护卫 /
  三角错落 / 半圆围合 / 前坐后站 / 横向并排错肩 / 中轴群像，各自带间距与适用场景。
- `_RULES`：镜头卡关键词 → 站位（对峙质问→面对面、跟随带路→一前一后、观望注视→前景+后景、
  围坐围炉→半圆、家宴→前坐后站、典礼会场→中轴、背靠背→警戒…），并做人数兜底：
  两人不许落进多人位、三人不许落进二人关系位。
- `GAZE_CUES`：视线跟情绪走（低头/看远/仰视/逼视），与「对望」互斥时自动让路。
- `clause()` 出正向整句、`neg_for()` 出负向、`note_zh()` 出一行中文说明（日志用）。

**② 接线：`script_service._multi_layout_hint`（拆解 + 重组装提示词共用）**

- 病灶：只会输出 `male at left, female at right`，同一平面左右排——正是指南点名的
  「三个人挤成一排 / 班级合影」。
- 现在先按人数与文本挑站位，再按「数量→左右→前后→面朝→动作→视线→占比」拼句；
  三人及以上默认三角错落，禁止平排；保留原有的 `only N people in frame` 人数硬约束、
  影子配角分支、武器归属、`hands at chest height` 防巨手那几句。

**③ 接线：首帧负向（`shot_service`，≥2 人才加）**

- `characters lined up in a flat row, line-up photo, class photo composition,
  all characters on the same depth plane, identical standing poses, figures overlapping,
  all characters looking at the camera`。

**④ 实跑**：项目 44 ep1 用 `POST /api/episodes/5/rebuild-prompts`（零 LLM）重组装 24 镜，
10 个多人镜全部换装：面对面 6 / 一前一后 1 / 前景+后景 2；单人镜与空镜不动。
已知边界：判站位只读文本关键词，不做遮挡推理，遮挡仍走 Blender previz。

## 2026-12-29 P44 3D国风玄幻喜剧 60 集冒烟：性别判定从模型手里夺回归剧本

用户口径：3D 国风 + 玄幻仙侠 + 搞笑，60 集 × 1 分钟，原创无版权风险，跑链路查问题并修。

**① 主角性别错判：提示词改了不等于生效，改成用剧本人称硬判**（`script_service`）

- 现场：ep1 拆解把十九岁男杂役陆小满写成 `identity: female, outer disciple servant` / `hair: simple braid`，
  三视图与首帧全变女弟子，只能整集重出。
- 第一次修（提示词）：`_PREFILL_RULES["character"]` 前置"性别必须先判后写"+ 人称判据；outline 的角色 brief 要求"男/女，XX岁，"开头。
  重跑拆解 5 分钟 done（命中 `data/llm_cache`），**结果仍是 female** —— 本地 4B 模型对中性名字稳定猜女性。
- 真修法：新增 `_gender_evidence()`（扫剧本中"含该名字的行"，数男向词/女向词定性别）+ `_force_gender()`
  （改写 identity 首词、male 遇 `braid/bun/hairpin` 换短发）。实测 `陆小满 male / 裴照 male / 苏见月 female`，
  重跑后 identity / hair / `_char_looks` 三处同步为 male。

**② 性别对了脸还是小生脸：3D 底模缺"骨相锚"**（`style_presets`）

- 现场：苏见月正向已有 `beautiful woman`，出图仍与男主同款脸（同眉骨/下颌/肩宽）。
- 修法：`GENDER_CUES`（female：soft rounded jawline / delicate cheekbones / slender feminine figure / female body proportions；
  male 镜像）+ `GENDER_NEG`（female 负向点名 male / boyish face / adam's apple / flat chest / broad shoulders），
  接入 `character_view_prompt`、`assemble_character_design_prompt` 与角色视图负向。重出 task 102 复核通过。

**③ 配饰被当衣服穿**：提示词固定前缀 `wearing ` 遇到账簿/玉碟/扫帚成了"穿着账簿"，改中性前缀 `accessory: `。

**④ 首帧质检把"扫地"判成拍错事**（`frame_qc._prop_use_hit`）

- 现场：ep1 s1 卡写"双手握住扫帚柄、刷毛接触地面"，出图正确，VL 复述"蹲着扫地" → 判 `content` fail。
  根因："握"（抓组）与"扫"（不在近义动词表）不同组，2-gram 也零命中（扫地/扫帚 不共享二连）。
- 代价：判 fail 会触发 `qc_retry=1` 重出，单镜从 8–10 分钟涨到 20 分钟以上。
- 修法：卡里点了道具 + 画面出现该道具名或其使用动词（扫/擦/拖/掸/挥/捧/托/握/提/背/推/读…）→ 判 pass，
  记"画面在正确地使用道具（扫帚）"。反向用例（卡里没这件道具）仍判 fail。

**⑤ 60 集大纲四轮迭代**：基调锁（禁维度/频率/熵增）→ 150-300 字硬指标 → 标题查重（过严时 60 集只收 29 集，
放宽到原名 LCS≥7 / 去场景词后≥6）→ 60/60，约 30 分钟。遗留：11–56 集标题仍偏"地点+物件"模板。

**⑥ 首帧视线被"证件照惯性"接管**（`shot_service._gaze_down`）

- 现场：ep1 s2 卡写「头部向下倾斜，目光朝地面」，出图是男孩侧身回头、直视镜头；质检判 `content` fail 正确。
- 根因：近景/中景只要画面里有正脸，底模默认把视线交给观众，卡里的视线指令被当氛围词吞掉。
- 修法：`_gaze_down()` 只认明确向下视线（低头/垂下眼/目光朝地面/盯着手/俯视/looking down/eyes down…），
  遇「抬头/望向天空/眺望/looking up」直接 False；命中则在首帧负向叠加
  `looking at the camera, eye contact with the camera, facing the camera, head raised, chin up, looking up, posing for the camera…`。

**⑦ 截图与文档**：十页 + 后台配置七页重截至 `docs/screenshots/p44/`；README 增补本轮章节（含未解项：服装颜色漂移 / 发型漂移）。
## 2026-12-29 口径：衣橱 / 习惯动作 / 道具配饰 锁死面部特写，常用表情在脸特写基础上微调

用户口径原文：「服装、习惯动作、道具配饰应该锁死人物面部特写；常用表情应该在人物面部特写的基础上进行微调。」

**① 四条链路统一拿到同一张脸**（`asset_service._face_ref_of`）

优先 `characters.face_lock_path`；没有脸锁（老项目 / 手动上传图 / 文件被删）就从正面全身立绘现抠一张：
SCRFD 量脸框 → 按 4:5 外扩到"头 + 颈肩"（`pad=0.9`）→ 宽 >900 缩到 900、<640 拉到 640 并锐化 →
落 `%TEMP%\drama_studio_face\c{cid}_{tag}.png`（不污染资产库）。实测现抠图与既有脸锁 `sim=0.989`（禾禾）/`0.991`（阿婆），
确认抠的是同一个人 —— 所以老项目不必重出三视图也能吃到锁脸口径。

**② 衣橱默认通道从 t2i 改成 edit**（`generate_character_wardrobe` / `_wardrobe_prompt`）

- `t2i`（旧默认）：Qwen-Image 2.1 int8 文生图 + 脸/立绘两路参考，约 80 s/张，**锁不住脸** ——
  项目 43 禾禾实测 14 岁麻花辫女孩被画成 20 岁盘发成年女性，与旧 8 张同尺度互比 `sim=0.67/0.58`。
- `edit`（新默认）：Edit-2511 双图，image1=正面全身立绘（体型/发型/画风/站姿），image2=面部特写（钉五官），
  指令只换衣服；约 250~350 s/张，**同一张脸**（麻花辫、13~14 岁、五官一致）。
- 代价写进代码注释与 UI：8 套从约 7 分钟涨到 **约 35~45 分钟/角色**，冷启动首张再多 4~6 分钟；
  客户端超时从 900 s 提到 1800 s（900 s 曾把冷启动后的首张 KSampler 直接打断，任务结果 `衣橱完成 0/1`）。
- 前端 `WardrobeModal` 加通道下拉，默认 `🔒 锁脸通道（edit · 约 4~5 分钟/套）`，备选 `⚡ 快档（t2i · 约 1 分钟/套，脸会漂）`，
  并在弹窗里写明"锁脸通道把角色面部特写当硬参考"。

**③ 动作 / 配饰：脸特写一律当 image2**（`generate_character_library`）

`face_ref` 条件从「只有 action/accessory」放宽为「edit 通道且有脸就带」，表情在 edit 时也带。
`_lib_prompt` 的 edit keep 句原来写死成沈砚（`short messy black hair / tattered grey robe / thin scar on his left cheek`），
套到禾禾（14 岁学生）、阿婆（老妇）身上等于每张都往另一个角色拽 —— 改成只锁五官不变量（眼型/虹膜色/鼻嘴/下颌/颧骨/肤色/表观年龄 + 不美颜不改比例），
发型/服装/体型/鞋/画风交 image 1。

**④ 表情：直接以脸特写为 init 低幅重绘**

原来是「立绘裁胸像 + `LIB_EXPR_DENOISE=0.58`」，暖机后肉眼可见"每个表情像同父异母的兄弟"。
现在 `init = 面部特写`、`EXPR_FACE_DENOISE = 0.45`（可用接口 `denoise` 覆盖 0.30–0.95），
像素底子就是这张脸，重绘只落在眉/眼/嘴的肌肉变化上。实测单张 108 s、与脸锁同尺度 `sim=0.647`。

**⑤ 修 edit 通道"双层衣服"残影**

「只换衣服」被 2511 理解成"在新衣服上再叠一层"：禾禾日常常服重出时，长袍裙摆和原裤装同时出现，
下半身成了一片半透明叠加层。正向补「旧衣整件消失、只有一层不透明布、不许半透明叠影」，
负向补 `two layers of clothing / translucent garment / see-through skirt / overlapping hem / double outfit`。
重出后下半身干净（单层、不透视）。

**⑤ 修 edit 通道"双层衣服"残影 + "参考图泄漏成大头"**

两个不同的假影，都在 `char_qwen_edit_multi.json` 这条链路上出现（模板是 `EmptyLatentImage` + `denoise 1.0`，
即"按两张参考重新画"，不是拿立绘当 init 的真编辑）：

- **双层衣服**：长袍裙摆和原裤装同时出现，下半身一片半透明叠加。正向补「旧衣整件消失、只有一层不透明布」，
  负向补 `two layers of clothing / translucent garment / see-through skirt / overlapping hem / double outfit`。
- **参考图泄漏**：image2 是近景脸特写、和全身图不同尺度，2511 会把它当"画面里的第二个对象"拓印成
  一大团半透明头像（宗门制服 / 战斗劲装实测，左后整片淡影就是 image2 的脸）。正向加
  「image 2 只作脸部参考，不许把 image 2 画进画面，不许大头/半透明头/第二颗头，背景只有单人」，
  负向加 `large face in the background / ghost face / faded head / portrait of the reference image / collage`。

实测（禾禾 8 套全量重出 + 定点重出 4 槽）：**8/8 同一张脸**，脸部与脸锁同尺度 `sim` 0.49~0.80
（偏低的是身上还带淡灰晕、SCRFD 抠到两处所致）；假影从"一大团人头"降到"淡灰水痕"，宗门/寝衣/厚裘
三张仍能看到边缘淡影。逐张见 `docs/img/_wardrobe_lock8.png`。

**实测汇总（项目 43 / 禾禾 / RTX 4070 Laptop 8G / guofeng_ink）**
衣橱 edit 单套 252~345 s（暖机），8 套全量 8/8 锁脸；动作 edit 337 s 锁脸成功（仍有左侧雾状人形重影）；
配饰与动作同一条 edit 路线，本轮未单测；表情 i2i 108 s 锁脸成功。
未解：衣橱词表 `daily` 写的是 `a simple everyday long robe`，与立绘的「斜襟短衫 + 长裤」不是同一形制，
锁脸后形制按词表走 —— 要改形制得改 `WARDROBE_ANCIENT` 词条或服装拆解卡。

## 2026-12-29 修：角色衣橱弹窗整排裂图（p=undefined）

用户报「服装图显示问题」：`👗 禾禾 · 角色衣橱` 里 8 张服装图全是裂图，标签（日常常服/战斗劲装/…）正常。

**根因**：`WardrobeModal` 用 `character.project_id` 拼图片地址，而 `GET /api/characters?project_id=` 只回
`id/name/voice` 等字段，**没有 `project_id`** → 拼成 `p=undefined` → `/api/asset-file-by-path` 返回 422 → 全部裂图。
（同一坑在 `LibraryModal` 早前已绕过：注释写着「pid 由调用方传 project.id」，衣橱弹窗漏改。）

修法（两端都补，防再犯）：

- 后端 `GET /api/characters/{cid}/wardrobe` 返回体加 `project_id`（`ch.project_id`）。
- 前端 `WardrobeModal` 改为由调用方传 `pid={project.id}`，并用 `effPid = pid || pidRemote` 兜底（pid 缺失时不发请求，避免再拼出 `p=undefined`）。

实测：项目 43 禾禾 8/8、阿婆 7/8 均可正常显示（页面内 `img` `naturalWidth` 全部 > 0）。
## 2026-12-29 服装拆解卡前端入口 + 资产批量生成处「顺带补齐衣橱/锚点库」（#423-① / #424）

用户口径：「① 给服装拆解卡补一个前端入口（只调本地 LLM、不占显卡，先把"形制漂移"的地基补上）；
② 在资产批量生成那里加一个「顺带补齐衣橱 / 锚点库」的勾选项，默认关、勾了才烧那 5–12 分钟。按这个顺序做。」

**① 服装拆解卡（B1）补前端入口** —— 后端 `costume_card.ensure_cards` 与 `POST|GET /api/projects/{pid}/characters/costume-cards`
早就存在，但前端零入口、资产批量生成也不自动跑，所有项目实际都在走「clothing: 浅灰长衫」这一句话老口径，
领型/袖型/鞋子每镜重画，正是"形制漂移"的根。

- 资产页「角色（N）」section-head 新增 `🧵 服装拆解卡` → `CostumeCardsModal`：每角色一行折叠卡，
  状态徽标为 `已建卡` / `无卡·走老口径` / `缺 N 项` / `已读立绘校正` / 模型名；展开是 11 行部件表
  （形制/领型/袖型/下装/鞋/材质/主色/辅色/纹样/配饰/禁止），缺项橙字「— 缺（补齐时会重问）」。
- 有 `_conflict` 时显示橙色警告条（"卡面按文本写，图上是另一套 —— 先改描述再重写这张卡"），
  逐项写出「设定 X → 图中 Y」。
- 按钮：`✨ 补齐缺卡（n/N 已有）` / `🔁 全部重写`（带 confirm）/ `↻ 刷新`；tip 条说明只调本地 LLM、
  不进出图队列、改完要对已写镜头生效需去分镜页点「重算提示词」。
- 实测（项目 43，5 角色，`gemma4:e4b`）：0 卡 → 5 卡；首次 104.2 s（4 个角色读立绘），
  冷启动批量重写 190.3 s，暖机后同一批量 45.6 s —— tip 文案从"几秒/角色"改成"约 10–40 秒/角色"。
- 质量修复：视觉读数把鞋写进配饰（禾禾 配饰 `麻绳鞋` + 鞋 `草编凉鞋`），`clause_of` 会把重复词拼进正向提示词。
  `costume_card.merge_look()` 加去重：配饰与 鞋/下装/形制 互为子串即丢弃，且配饰以 鞋/靴/履/屐 结尾而「鞋」非空亦视为重复；
  丢弃后回落文本原值并记一条 `_conflict`。重写后禾禾 配饰 = `木簪`，其余 4 人（眼镜 / 粗绳束发 / 廉价怀表链 / 磨损皮带）不受影响。

**② 资产批量生成处「顺带补齐衣橱 8 套 + 锚点库」勾选（默认关）**

- 不改资产链路，只**追加一条排在其后的队列任务**：衣橱/锚点库都要读角色刚出好的正面全身立绘 + 脸锁，
  而确认候选那一刻它们还在 ComfyUI 排队；任务按入队顺序抢 GPU 串行锁，"后入队"天然等于"资产出完再补"。
- 后端 `asset_service.run_asset_extras(db, task, params)`：逐角色 `db.refresh(task)` 查 cancelled/failed 可中断；
  取 `_latest_front_board`，没有正面立绘记 `skipped`（"资产图没出成，先修资产再补"）；衣橱只补缺
  （`wardrobe_of` 与 `WARDROBE_ANCIENT` 求差），锚点库对每个 lib 取古今两表 key 并集求差，再复用同一 task 跑
   `generate_character_wardrobe` / `generate_character_library`。
- `api.py`：`ConfirmIn` 加 `fill_extras / extras_wardrobe / extras_libs`；`confirm_candidates` 在"全部入队后统一 spawn"
  之后再 `create_task("asset_extras", …)`，返回体加 `extras_task_id`；新增 `AssetExtrasIn` +
  `POST /api/projects/{pid}/assets/extras`（手动补/重试用，character_ids 缺省=全项目）。
- `scheduler/queue.py` 的 `_GPU_TYPES` 把 `asset_extras` 放进"批量编排"组（内层要调上卡函数，外层必须持锁）。
- 前端剧本页「⑤ 拆解候选确认」在镜头表与按钮行之间加一行：
  `☐ 顺带补齐 衣橱 8 套 + 锚点库（默认关：每角色约 5–12 分钟，走同一条出图队列）`，勾上后展开三个子勾
  （习惯动作 / 常用表情 / 道具配饰），全不勾时橙字提示"（一个都没勾，只补衣橱）"；确认成功消息尾部追加
  "｜顺带补齐已排队（任务 #N）：资产图出完后按角色补衣橱/锚点库，排队里能看到进度"。
- 修复：`asset_service` 漏 `Character` 导入导致 `asset_extras` 首次运行 `NameError`（任务 67 failed）——
  补 `from ..db import ... Character`，任务 68 复跑通过。
- **实测成本（8G 卡）与文案修正**：衣橱 8 套 5 分 15 秒（44 s/张，Qwen-Image 2.1 快档）；
  锚点库每项 240–246 s（Qwen-Edit 通道，比衣橱慢 5 倍）→ 单角色三类全补约 1.5 小时，
  原 tip 写的"5–12 分钟/角色"只对得上衣橱。文案改成"衣橱约 6 分钟/角色、锚点库每项约 4 分钟，
  三类全补约 1.5 小时/角色"，三个子勾各标「≈30 分」。
- **三处实测缺陷（本轮修）**：
  ① `libs` 用 `or [三类]` 取值 —— 前端"一个都不勾（只补衣橱）"传的是 `[]`，被当成没传 → 三类全补，白烧 9–12 分钟/角色；
  改成"键存在就用它"，`api.py` 与 `asset_service.py` 两处都修。
  ② 报告写死 `r.get("saved")`，而衣橱返回键是 `outfits`、锚点库是 `items` → 恒显示"补 0/8 套"，
  与图已落盘的事实相反；改成依次取 `outfits/items/saved`。
  ③ 取消验证：`POST /api/tasks/68/cancel` → 状态 `cancelled`，停在「习惯动作 3/8」，没有孤儿作业续跑。
- 实测（项目 43）：禾禾 衣橱 8/8 落库（`daily/battle/formal/night/sect/worn/cloak/inner`）；
  阿婆 7/8（`daily` 那张生成失败被跳过，其余 7 张正常）；`libs=[]` 的任务只跑衣橱、报告里 `library` 为空。

## 2026-12-28 锚点提醒落到操作点（#423）

用户口径：「角色锚点建议单人正脸/半身、多脸会提示；场景锚点当环境底所以要用整张环境图（道具同理用干净主视图）——把提醒放在相关位置附近」。

- 资产卡「⚓ 锚点/上传」的 `title` 按类型拆成三句（角色/场景/道具各一句，含"多人的图会把版式带进首帧""带标注栏的设计板会把版式带进首帧"）。
- `AnchorModal` 顶部一行改成"设成锚点后的实际影响"（角色=该角色所有镜头统一用这张脸；场景=首帧环境底，全景/中景 img2img denoise 0.85–0.92；道具=参考图 + 物件镜 init）。
- 「⬆ 上传设计图」正下方固定「💡 取图建议」条（`.anchor-tip`），三类各一句取图口径——提醒就贴在选择动作上，不是面板外的一句说明。
- 多脸警告从"一闪而过的状态文案"改成面板内常驻橙色条（`.anchor-warn`）：`set-anchor` 返回 `warning` 时写入 `warn` state，换图/解除锚点才清。
- 实测（项目 43）：角色面板选三视图 sheet → 弹出「⚠ 这张图里检测到 3 张脸……」；改回 `p43_portrait4_face_1227466508.png` 后警告消失、卡面锚点复原。场景面板对带标注栏的 `p43_scene4_board_*` 正对应提示条的警告场景。
- 前端 `dist` 已重建（`index-wvJHRt9f.js` / `index-DGajF9uw.css`）。

## 2026-12-28 资产页：手动上传设计图 + 手动锚点（#422）

用户口径：「三类资产要能自己上传角色/场景/道具设计图，并把这些上传的图手动设成锚点，作为后面分镜生成的参考」。

新增能力（不新造参考机制，接的都是分镜链路已经在读的字段）：

- `POST /api/projects/{pid}/assets/upload`（multipart，多图 + `entity_type`/`entity_id`）：
  落到 `projects/<pid>/uploads/`，登记成 `char_upload / scene_upload / prop_upload`，
  带 `meta.entity_type/entity_id/manual_upload`（**不烧 GPU**）。
- `GET /api/entities/{etype}/{eid}/anchor`：当前锚点 + 该实体名下全部可选图（生成图 + 上传图）。
- `POST /api/entities/{etype}/{eid}/set-anchor`（`asset_image_id` 或 `path`）：
  角色 → `characters.face_lock_path`；场景 → `scenes.anchor_path`；道具 → **新增** `props.anchor_path`。
  角色设锚点时用 SCRFD 数脸，检出 >1 张脸会回 `warning`（多人图会把版式带进首帧）。
- `POST /api/entities/{etype}/{eid}/clear-anchor`、`DELETE /api/assets/{aid}`（删图若被锚点引用会自动解链）。
- `props.anchor_path` 接入三处生成侧：`_prop_main_ref` / `_prop_anchor` / `_prop_init_image` 一律先读锚点，
  没设才回落到 `p{pid}_prop{eid}_main_*.png` 的命名约定。
- `GET /projects/{pid}/assets` 三类都补 `anchor_path` / `anchor_image_id` / `upload_ids`；
  场景的 `anchor_image_id` 以前只在 `kind=scene` 里找，锚到上传图时会丢，改成全量比对。
- 前端资产卡左下「⚓ 锚点/上传」→ `AnchorModal`：上传（多选）、缩略图区（标出「生成/上传」与「⚓ 锚点」）、
  一键设为锚点 / 解除 / 删错图；卡面加「⚓ 锚点」「⬆ 上传 N」标签。

实测（项目 43，2026-12-28）：三类各上传一张 → 设锚点 → 库里字段正确落点；
`_prop_main_ref` / `_prop_anchor` 对「剪好的窗花」返回锚点图而非最新 main 图（对照组清锚后回落 main）；
UI 上传链路（FormData → 入库 → 卡面「⬆ 上传 1」）跑通，测试数据已全部删除、原有锚点已还原。

## 2026-12-28 冒烟 Q2（水墨国风 · 种田 · 3 集）

风格：`guofeng_ink`（paint）+ `zhongtian`，9:16，项目 43。
本轮把 3 集文字三段（大纲 / 剧本 / 拆解）全部走完，资产板 18 张出图，边跑边修入口缺陷。

### 修掉的缺陷
- **#402 外观锚回填后提示词不重算**：`shot_service.refresh_prompts_after_looks()` 新增，
  `generate_shot_frame` 回填后重拼整集提示词（原来只写 `char_looks_json`，`image_prompt` 是旧快照）。
- **#403「剪纸」被当带字纸**：`script_service._NOT_TEXT_PAPER_WORDS` + `_is_text_paper_prop` **最先**判排除；
  剪纸/窗花/纸人/纸马/折纸…不再被要求"写 3-5 行可读文字"。
- **#404 集体名词进角色候选**：`_GROUP_NOUN_NAMES` 在拆解收口剔除（工作组/工作队/村民/众人…），
  写 `prop_notes.group_candidates_dropped`；`shot_service.CHAR_ROLE_LABELS` 同步补词，preflight 只警告不阻断。
- **#405 空道具镜残留"尺寸锚"**：`_prop_scale_guard(..., n_props)`，`props=[]` 时整句删掉并压掉 `, ,`。
- **#412 纸艺造型物又被资产层当文书**：`design_board.ensure_paper_slots()` 同口径排除，pop `text_content`/`paper_spec`。
- 新工具 `backend/tools/patch_breakdown_candidates.py`：修补已拆完的旧候选（剔代词/集体名词、清纸艺文字槽）。
- 新驱动 `backend/tools/smoke_newstyle.py`：三段式（text/assets/produce）冒烟脚本。

### 留档未修
- #406 英文 `subject_action` 默认 `his`（`_restage_action` 的 genders 表没覆盖拆解组装路径）。
- #407 角色名被拼音化（`何阿婆→HeA Po`）。
- #408 空镜特写模板残留 `nothing of the room appears on the glass`。
- #409「剪纸」与「剪好的窗花」是否同一道具需拍板。
- #410 `_char_short()` 按字符数硬切，留下 `long,` 这种半截槽位（应按逗号边界截）。
- #411 `bible_looks()` 用 `-` 连槽位（`loose hemp top-simple dark trousers`）。
- #413 纸艺造型物正反面口径未按"正反不得相同"落地（背面写成"仅一枚骑缝章"）。
- #414 场景 `era` 槽位被补成"古代中国"，与 IDEA 的八十年代冲突（作坊长出彩色纸盒货架）。

### 首帧段落（ep1 实跑，接上条）
- **#415 白天镜被写成"夜空心"**：`_sky_guard()` 给近地外景补的天空串写死了夜
  （`overcast night sky … storm-lit`），与镜头卡的 `day` 自相矛盾；s1 白天的校门口被拍成深夜，
  还拉出一根现代 LED 路灯杆。修法：`_cloud_neg_for()` 按卡片昼夜线索选串（白天补阴天亮平光）。
- **#417 头身比误判**：2B 目测 `body_h` 与姿态实测 `occ` 差 >15 点时判为编数、比例不判
  （s2 正常七头身被报成 2.6 头身）。
- **#418 质检被出图饿死**：8G 卡上 ComfyUI 占满显存，Ollama VL 被换出，逐镜质检返回
  `error: 一句话都没答出来`；建议批量 QC 挪到整批出图之后统一跑。
- **#416/#420 拆解卡片口径（改提示词，对新拆的集生效）**：禁止把内心活动/视线写成 subject_action；
  同一句不许并列两个动作（'推眼镜，指着校舍' 只能命中一个 → content fail）。
- **#419 双人合成视线不交叉**（留档）：两张单人图各朝画面边缘看，合成后没有对视。

### 资产层：#421「面部特写」出成半身像

人物板第一格本该是肩膀以上的头部特写，实出头只占四成、领口上胸全在画里。两层原因：
`_bust_crop()` 按 `整身格高 ÷ 1.7` 框（≈4.4 个头高必然带胸）+ 提示词写 `upper chest in frame`；
且脸锁是「从胸像再裁 0.62 宽正方形」（边长 406px < 头高 → 下巴被切）。

- `_bust_crop()` 改**先量脸**：`face_sim.detect()` 取脸框，`crop_h = 2.2 × 脸高`、`top = 脸顶 − 0.40 × 脸高`；
  检不到脸才退回 `BUST_HEAD_RATIO`（1.7 → **3.2**）。实测 k=2.5 带胸、k=2.0 切下巴，2.2 正好。
- `_bust_prompt()` 改 `head-and-shoulders close-up … head occupies most of the frame … framed from
  just below the shoulders`；`_BUST_NEG` 补 `half body / chest visible / upper chest / torso in frame` 等。
- 新增 `_face_lock_crop()`：**回正面立绘按脸框**裁 512 正方形（2.0 × 脸高，`top = 脸顶 − 0.55 × 脸高`），
  在 `_compose_turn21()` 之后覆盖脸锁，不再从胸像里二次裁。
- 项目 43 五角色（任务 62–66）全部重出验收：脸锁 512×512、下巴完整、无胸像感。
  更早项目的历史资产仍是旧口径，要用需在该项目里重出角色。

详见 `docs/smoke_q2_guofeng_ink.md`。

- **Q2 冒烟（水墨国风 · 3 集）：候选口径三修 + 提示词快照重算（2026-12-28）**

  换了此前没冒烟过的画法：`guofeng_ink`（水墨国风，family=paint，不在 STYLE_HIDDEN），
  题材沿用种田致富，项目 43，3 集，9:16，全程只走本地 LLM + ComfyUI。
  原计划用同题材的 `paper_cut` 剪纸拼贴，跑到一半发现它在 `STYLE_HIDDEN` 里（「纸张/笔触肌理
  每镜重画，角色接戏对不上」）——拿一个按设计就不适合连拍叙事的风格做冒烟，暴露的是已知取舍，
  于是作废项目 42 改用 `guofeng_ink`。

  文字三段实测（本机 8G 显存、纯 CPU 跑本地 LLM）：

  | 阶段 | ep1 | ep2 | ep3 |
  |---|---|---|---|
  | 本集剧本 | 1298 字 / 84 s | 1296 字 / 88 s | 见 docs |
  | 结构化拆解 | 25 镜 4 场 / 1714 s | 25 镜 **1 场** / 1279 s | 27 镜 5 场 / 见 docs |

  四处修复（#402–#405）：

  - **#402 外观锚回填了但提示词没重算**：`shot.image_prompt` 是拆解那一刻拼死的快照，
    `backfill_char_looks()` 只写 `char_looks_json`，出图读的还是旧串 → 回填等于白做
    （ep1 s9 提示词里 `warm skin, long,` 这种半截外观锚，s12 把 14 岁女孩写成 `his bosom`）。
    新增 `shot_service.refresh_prompts_after_looks()`，`generate_shot_frame` 回填成功后立即
    调 `reassemble_episode_prompts()` 重算并 `expire_all()` 取新 shot。
  - **#403 剪纸被按"带字纸"处理**：`_TEXT_PAPER_WORDS` 末尾的兜底字 `"纸"` 把「剪纸」「剪好的窗花」
    也吞了，描述要求"text_content 给出 3-5 行可读文字"→ 出图会在窗花上写满伪汉字。
    新增 `_NOT_TEXT_PAPER_WORDS`（剪纸/窗花/纸人/纸扎/折纸/paper cut/origami…）并让
    `_is_text_paper_prop()` 最先判排除。带字纸照旧认（名单/车票/合同/报纸/病历纸实测仍 True）。
  - **#404 集体名词进角色候选**：候选里出现「工作组」，点确认会凭空建一个角色资产 + 进 IPA 参考池。
    新增 `_GROUP_NOUN_NAMES` 在候选侧剔除（写 `prop_notes.group_candidates_dropped`），
    `CHAR_ROLE_LABELS` 同步补词让 preflight 按"职能占位词"警告而不阻断；镜头侧名单保留（群像站位要它）。
  - **#405 空道具镜仍带"道具尺寸锚"残句**：`props=[]` 的 s9 提示词里出现
    `The key object keeps its true real-world size…`，模型只能自己发明一件东西。给
    `_prop_scale_guard()` 加 `n_props`，为 0 时整段删掉并压掉 `, ,` 双逗号，两条组装路径都传。

  新增 `backend/tools/patch_breakdown_candidates.py`：口径修复后，已拆完的集数不必重拆
  （一集 20–28 分钟），直接把 `tasks.result_json` 里的旧候选改干净。项目 43 实跑：
  ep1 剔掉「工作组」、把「剪纸」的带字纸半句删掉；ep2 无命中。

  留档未修（#406–#409）：拆解 LLM 自己写英文动作时默认男性代词（`his bosom`）、
  角色名被自行拼音化（`何阿婆 → HeA Po`）、空镜特写模板残留 `nothing of the room appears on the glass`、
  「剪纸」与「剪好的窗花」是否合并为一个道具。

  报告：`docs/smoke_q2_guofeng_ink.md`

- **#384b 动作 8 格按新配方补齐；修「看门狗续跑＝整批重画」（2026-12-25）**

  **补跑结果**：沈砚（char 64，P25）的习惯动作 8 格全部按 #384 配方出齐（立绘/胸像 init +
  `(cid,slot)` 固定 seed + edit 通道带 image2 脸特写），本轮补出 6 格：
  `03_00007 抱臂(01:32)`、`04_00004 拂袖(01:37)`、`05_00003 举壶(01:41)`、`06_00005 单膝(01:45)`
  在蓝屏前；`07_00005 单掌(01:56)`、`08_00008 拱手(02:10)` 在蓝屏后。单格实测 **252 s / 241 s**。
  8 格总览 `docs/img/charlib_action8_locked.png`。

  **中途整机蓝屏**：01:46:48 `0x0000003B (c0000005)`，任务停在第 5 格；看门狗 01:47:20 自启，
  01:47:37 后端就绪、01:49:54 ComfyUI 就绪。**这是内核态问题，`app/__init__.py` 的两道守卫
  （PyYAML C 加速器、httpx SSL）挡不住**——用户态能挡，蓝屏只能靠看门狗自愈。

  **真 bug（本轮发现并修）**：看门狗续跑走 `POST /tasks/{id}/retry`，沿用原 `params_json`
  里的 `redo=true`；而 `generate_character_library()` 根本不读 `redo`，只按 `keys` 逐项重画。
  两个事实叠加 → 一条 6 格里已出 4 格的任务，一"继续"就从头再来；又因 slot+seed 固定，新产物
  与旧产物**同名**，覆盖前无任何提示。当晚看门狗连触发两次（01:49:54 / 02:00:25），按 4 分钟/张
  算白烧约 48 分钟 GPU。

  **修法**：
  1. `api.retry_task()`：`character_library` 续跑一律 `params["redo"] = False` 并写回 `params_json`。
  2. `asset_service.generate_character_library()`：`redo=false` 时若该槽位已有产物文件，
     计入结果并 `continue`，不碰 GPU。
  实测：拿打断在 2/8 的老任务（#2579）`retry` → `redo` 自动变 `false`，**8/8 全跳过、0 秒完成**。

  **遗留**：`拱手作揖` 出来整幅半透明 + 重影；同 seed 把 denoise 0.62→0.55 重跑（`08_00008`）
  结果几乎相同（`docs/img/charlib_salute_dn_ab.png`）→ 缺陷源自立绘袖口/下摆本身的雾化，
  负向 `ghost/afterimage` 压不住，锚点配方解决不了。

- **#385 分镜默认档定死：带参考图一律 ref2va、其余一律 turbo；研究雷达挂一条 ref2va 验收待办**（2026-12-25）

  **拍板**：分镜「带参考图」这一档就定在 `vid_h3_ref2va`（参考图专用底模），其余链路
  （普通 i2v 分镜、镜内续写、批量）一律 `vid_h3_turbo`；顺带在研究雷达里挂一条待办跟踪代价。

  **落地五处**：
  1. `settings.DEFAULTS` 与运行时 `backend/data/settings.yaml`：`models.ref_video` =
     `vid_h3_ref2va`；`models.default_video` 同时从 `vid_wan21_480p` 改 `vid_h3_turbo`
     （"其余一律 turbo"的口径，老兜底是 Wan2.1 480P，画质与音画同步都低一档）。
  2. `shot_service.REF_VIDEO_MODELS` 收进 `vid_h3_ref2va` 并**放到首位** —— 之前它不在这个
     白名单里，`api.py` 的下拉分组收不到它、`POST /shots/{id}/video` 的档位校验还会直接拦掉。
  3. `api._model_options()` 给 `ref_video` 组按 `REF_VIDEO_MODELS` 顺序排序：`models.yaml` 是无序
     dict，不排的话默认档 ref2va 会被挤到列表中间，界面上看不出它是默认。
  4. `generate_shot_video()` 新增**升格**：本镜被显式要求带参考图（`params.video_refs / r2v`）
     而档位还停在 turbo 时，自动切到 `ref_video_model()`。不改的话 r2v 分支会退回
     `video_h3_r2v.json`（fl2va 主模型硬吃参考图），专用底模摆着没用上。
  5. `generate_transition_clip()` 遇到 ref2va/r2v 家族**改派 turbo 模板**：这几个档的模板是
     `MiniMaxH3ReferenceToVideo`，输入只有 `<Picture N>` 参考图、**没有 first_frame / last_frame**
     （`comfy_extras/nodes_minimax_h3.py:259-303` 的 schema 里确实没有），拿它做转场等于主动丢掉
     "两端锁帧"，还比 turbo 慢 6 倍（25 步无 LoRA vs 4 步 LoRA）。转场是纯过渡件，速度优先。

  **踩到的坑**：`VIDEO_WF_BY_MODEL["vid_h3_ref2va"]` 指的还是 `video_h3_i2v.json`（#374 为了
  "参考图凑不出来时能退回 i2v"故意这么登记），那份模板的 `UNETLoader` 是
  `minimax_h3_fl2va_pruned_int8_convrot` —— 也就是说**转场链路选 ref2va 从来就没跑过 ref2va 权重**，
  而是 25 步的 fl2va 全量。档位名与实际权重不符，这次一并纠正。

  **实测（同镜 P25 s1 / seed 1234567 / 5 s 124 帧 / 544×960，只有档位不同）**：

  | 档位 | task | 耗时 | 起始帧构图 |
  | --- | --- | --- | --- |
  | `vid_h3_turbo`（i2v，锁首帧） | 2533 | **4 分 03 秒** | 与已审首帧一致：小人跪坐画面下 1/3 |
  | `vid_h3_ref2va`（参考档） | 2534 | **15 分 38 秒** | 重画成「白衣束发·正中大特写」 |
  | `vid_h3_r2v`（fl2va 参考档） | 2531 | 15 分 55 秒 | 同上，另加一盏灯笼 |

  三档对照图 `docs/img/h3_ref_vs_turbo_s1.png`。**结论：参考档慢 3.9 倍，而且不锁首帧** ——
  首帧只当 `<Picture 1>`，25 步下压不住，构图/服装会被重新设计。所以"整集默认开参考档"
  会直接导致开场与已审首帧不符、硬切点跳，先按"多角色同框 / 换装 / 道具锚点镜才用 ref2va"分派。

  **研究雷达待办**（`backend/data/research/radar.json`，id `todo385ref2va`，status `deferred`，
  适配度 88，排列表第一）：记下这组实测数，挂三条后续——①按镜类型分派的规则；②给 ref2va 底模
  另搭一份 ImageToVideo 模板实测（ref2va 是否保留 i2v 条件通路未知）；③ref2va + turbo 4 步 LoRA
  是否兼容（若兼容，938 s 可望压到约 300 s）。`deferred` 条目在下一轮扫描里不会被清掉，
  正好当"待验证清单"。前端 `source` 映射补了 `todo: '自建待办'`，未识别的 source 直接显示原值。

  **截图**：`docs/img/ui_h3_ref2va_setting.png`（配置页两个档位字段，ref2va 已选中）、
  `docs/img/ui_radar_todo385.png`（雷达列表第一张就是这条待办）。

  **自检**：`backend/_selfcheck385.py` 12 项全绿（默认档口径、家族归属、模板节点、权重名、
  turbo 双 LoadImage、ref2va 模板无 LoadImage）。

- **#384 表情锚点"锁人"修复：胸像 init + 0.58 去噪 + 稳定 seed；公式库改名"表情公式库"、一键出整套 59 条**（2026-12-24）

  **投诉**：#381 出的 8 格常用表情（`docs/img/charlib_expression_final.png`），同一角色出现三种脸型、
  三种肤色（1/2 偏冷白、3/4 偏黄、7 偏红且脸变形），习惯动作也有同样漂移——"锁不住人物一致性"。

  **四个原因**：① init 是「脸锁小裁图」（只带五官、几百像素），放大到 832×1024 后信息不足；
  ② `LIB_EXPR_DENOISE = 0.82`，重绘 82% 把脸型/发际/衣领全覆盖；③ `_lib_prompt` 的 expression 分支
  **没拼 `costume`**，肤色/发色/年纪词根本没进正向文本；④ seed 每张 `random.randint`，无法复现。

  **改动**（`asset_service.py`）：新增 `_bust_init()` 从正面全身立绘按「人高÷7.5=头高」裁胸像
  （头+颈肩+上胸，832×1024）；`LIB_EXPR_DENOISE` 0.82→**0.58**；表达式提示词拼 `costume`；
  seed 改 `(cid×100003 + slot×7919) % (2³¹−1)` 稳定派生；`use_i2i` 放宽为"表情只要有正面立绘就走 i2i"。
  实测 3 条样本（愤怒瞪眼/温柔浅笑/愠怒皱眉）同一张脸、同一发际、同一灰麻交领，对比图存
  `docs/img/charlib_expr_consistency.png`。

  **两个 bug**：① 新函数与文件后部老函数 `_bust_crop(im, aspect)` **同名互相覆盖**，首跑
  `takes 2 positional arguments but 4 were given`，3/3 全废 → 改名 `_bust_init`；
  ② 整组失败仍报"完成 0/3"、任务 `done`，界面看不出失败 → 0 成功改为抛错，任务标 `failed`。

  **全量 59 条**：按「🎬 全套出图」跑满（含 4 条早期条目补跑、bitter_smile 按新配方重出），
  59 条全部落库，总览图 `docs/img/charlib_expr_lib_59.png`。一致性达标（同一张脸/发际/领口），
  但 0.58 下面部动作被压住——"暴躁怒吼""放声大哭"与平静差别小。同条目同 seed 的 A/B
  （`docs/img/charlib_expr_denoise_ab.png`）显示：0.66 对怒/惊类收益明显，对"大笑"反而跑偏成龇牙、
  脸略瘦。故默认仍 0.58，新增 `denoise` 入参与面板三档（0.52 / 0.58 / 0.66）。

  **另两个 bug**：③ 槽位号 `slot = _LIB_SLOT.get(lib, {}).get(key, 90 + i)` 对 expr_lib 恒落 90+i，
  文件名与 seed 派生全撞车 → 新增 `expression_lib.slot_of()` 按库内序号 1–59 取；
  ④ `main.py` 启动清尸无条件把 running 标「服务重启导致中断」，同端口存在第二份后端时把
  正在跑的任务判成孤儿（59 条跑到 40/55 被腰斩）→ 收尸加时间窗（`started_at` 晚于本进程启动的不碰）。

  **改名与批量**：`LIB_LABELS["expr_lib"]` = 「表情公式库」，前端锚点弹窗 tab、分镜取词器 label 同步；
  `ExprSheet` 加「🎬 全套出图（59 条）」，一次入队串行跑完。后端 `redo=false` 只补缺，
  实测 59 条里去重掉已出的、只跑缺的——前端确认弹窗文案改成"补出未出的 N 条"，不再谎称"全部重出"。

  **动作/配饰也换脸**：三修后动作走单图 edit（image1=立绘，指令改姿势），姿势和衣服都对，
  但脸被重绘——「背手而立」出来眼白发光、下颌变尖、左颊那道疤消失。现在 edit 多喂一张
  **脸部特写当 image2**（`face_ref`，只有动作/配饰启用），`keep` 改成"脸以 image2 为准：
  同样的眼型、同样的深褐虹膜、同样的鼻嘴下颌颧骨、同样的浅肤与左颊细疤"，负向补
  `beautified face / sharpened chin / elongated neck / white eyes / blank eyes / milky irises`。
  实测 8 张里脸回到立绘那一张（疤回来了、瞳孔回来了），服装/布袜/木屐仍在。
  **残留**：立绘自带的法术光点（右侧那几颗光球）和袖口雾化会被 edit 继承下来，
  负向写得再硬也压不住（2511 的负向是 `ConditioningZeroOut` 接线过去的，权重很低）。

- **#384b 后端被两个原生崩溃反复打死：PyYAML C 扩展 `Illegal instruction` + httpx 每 2 秒新建 client 撞 `ssl` access violation**（2026-12-24）

  跑「习惯动作整套 8 张」时后端在**第 2–3 张**无声消失，前端只看到任务变 `interrupted`、
  `error="服务重启导致中断"`；`_server.out.log` 被 watchdog 覆盖，查不到真因。用
  `python -X faulthandler -u -m uvicorn ...` 单独起一个诊断实例（先停 watchdog，否则它会把
  手动实例再拉起一份、互相判尸），两次崩溃都拿到了 C 栈：

  1. `Fatal Python error: Illegal instruction` @ `yaml/_yaml` 的
     `scanner.py: next_possible_simple_key`，调用链 `settings.get()` → `yaml.safe_load()`
     ← `ComfyUIAdapter._run_locked`（每出一张图都读一次配置）。本机是自建
     `D:\WFMJ\runtime\python313`（3.13.18）+ PyYAML 6.0.3，C 加速器在这个 runtime 上不稳定。
     修法：`backend/app/__init__.py` 里 `sys.modules.setdefault("yaml._yaml", None)`，
     让 `yaml/cyaml.py` 的 `from yaml._yaml import ...` 抛 ImportError、PyYAML 自动回退纯 Python。
     配置只有几百行，纯 Python 解析毫秒级；再给 `settings.load()` 加 `(mtime, size)` 缓存，
     实测 2000 次 `load()` 共 0.05 s（原来每次都读盘 + 解析）。
  2. `Windows fatal exception: access violation` @ `ssl.create_default_context`
     ← `httpx._config.create_ssl_context` ← `comfyui_adapter.py` 轮询循环里
     `async with httpx.AsyncClient(...)`——**每 2 秒建一个新 client**，一张 4 分钟的图要建 120 次
     TLS 上下文。修法：新增 `_poll_client()` 复用长连 `AsyncClient`（按事件循环绑定，
     逐请求传 timeout），SSL 上下文全进程只建一次。
  3. 顺手把 `character_library` 加进 `watchdog.ps1` 的 `$RESUMABLE`：这个类型是幂等的
     （产物按「角色+槽位」编号覆盖写），崩了守望能自动续跑；续跑走 `redo=false` 只补缺项。

  **教训**：`_server.out.log` / `_server.err.log` 是 `Start-Process -RedirectStandardOutput`
  覆盖写的，崩溃现场一重启就没了。要查原生崩溃必须：停 watchdog → 手动带 `-X faulthandler`
  起实例并把 stdout/stderr 指到自己命名的文件 → 复现 → 读 C 栈。

- **#383 Pika Flex 6 步 × ref2va：接线成功、加速 3.1×，但抽帧判废，两个 Pika 档一并标 broken**（2026-12-24）

  **接线**：ComfyUI 的 `models/loras/` 里原本有两份 Pika 蒸馏 LoRA，ref2va 那只
  （`pika_h3_flex_ref2va_v1_bf16`，1.82 GB）一直没接。照官方模板
  `video_pika_h3_flex_ref2va.json` 落成 `backend/workflows/video_h3_pika6_ref2va.json`：
  `ref2va_pruned_int8_convrot` 底模 + `LoraLoaderModelOnly`(116, strength 1.0)（`BasicGuider.model`
  接 LoRA 输出而非底模，接错等于没上蒸馏）+ `lcm` + `ManualSigmas` 七断点
  `1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0` + `MiniMaxH3ReferenceToVideo`
  留在 104 号节点（`video_refs.attach()` 硬编码该 id）。`models.yaml` 加 `vid_h3_pika6_r2va`，
  `shot_service.py` 四处登记（`VIDEO_WF_BY_MODEL` / r2v 触发元组 / `_R2V_TPL` / `_EST`）。

  **跑通且快**：task 2560（shot 192 / seed 1234567 / 5 s / 544×960）**303.0 s 出片**，
  比 `vid_h3_ref2va` 的 937.9 s 快 **3.1×**，日志「采样 1/6」正常推进。

  **但画面是废的**：抽 0/1/2/3/4/4.9 s 六帧，整片只有蓝紫色块与几个深色斑团，
  没有人形、没有试剑台、没有剑；邻像素差 0.67–1.48（正常帧 2–4），是"被抹平"不是"带噪点"。
  回头抽同镜同 seed 的 `vid_h3_pika6`（fl2va 6 步）——**同样糊块，形态一模一样**；
  而 `vid_h3_ref2va`（25 步）与 `vid_h3_turbo`（8 步 LoRA / 4 步）在同一台机器、同一只 VAE 上画面正常。
  四格对照存 `docs/img/h3_pika_broken_ab.png`。

  **两轮排除**：① 换官方同款 `minimax_h3_video_vae_int8_convrot`（task 2561）——画面没机会验证，
  3 GB int8 VAE 与 20 GB staged 底模抢显存，加载 8 分钟、**17 分 45 秒仍未跑完一轮**，中断回滚；
  ② 换 `res_multistep`（turbo 档验证可用的那只，task 2562）——**每步约 7 分钟**，
  15 分钟才到「采样 2/6」，6 步需 40+ 分钟，已取消。

  **结论**：Pika Flex 是**满分辨率蒸馏**（官方 1344×768 + `ResolutionSelector` 0.98 / 32 对齐），
  本机 8G 只能跑 544×960（面积约 1/2.4），6 步没容错空间，直接塌成色块。
  `vid_h3_pika6` 与 `vid_h3_pika6_r2va` 都标 `broken: true` + `broken_reason`，从下拉消失、
  显式点名提交直接 400；工作流留盘并在文件顶部写判废说明。想要"参考图 + 快"现阶段只能吃
  `vid_h3_ref2va` 的 ~940 s，或退回无参考图的 `vid_h3_turbo`（437 s）。

  **顺手修**：侧车 `steps` 对 `ManualSigmas` 档会写死 25（只读 `BasicScheduler` / pi-Flow Scheduler）——
  改成无 scheduler 节点时按 sigma 断点数 - 1 记，`scheduler` 记 `manual-sigmas`，
  否则日后"按原配方区间重拍"会走出完全不同的 sigma 链。

  **规律**：蒸馏档（步数 ≤8）对分辨率与画幅比极度敏感；`status=done` + 耗时正常 ≠ 出片，
  视频档验收必须抽帧看图（#380 立过，这次又验证一遍）。

- **#382 表情提示词公式库：59 条中文公式 + 英文肌肉串，进库 / 可取词 / 可按条出图**（2026-12-24）

  新增 `backend/app/services/expression_lib.py`：`ITEMS` 59 条（key 全英文短键 + 中文标签 + 中文公式原文 +
  英文提示词）、`GROUPS` 七类、`LIGHT_STYLES` 11 条通用光影词；函数 `groups() / item_dict() / catalog(q) /
  en_of(key, light) / cn_of() / formula_of()`。计数：愉悦 18 / 悲伤 8 / 愤怒鄙夷 8 / 惊讶茫然 5 /
  冷淡疲惫 8 / 坚定决绝 3 / 复杂细腻 9 = 59。

  **为什么不并进 `MICRO_EXPRESSION`**：那套是自动注入的 10 档微表情，每档压到 22 词（打斗还有 9 词短版），
  预算放不下"苹果肌饱满 + 露 6–8 颗牙齿 + 眼尾弯成月牙"这种细度；公式库是手动点名的第三套，只在用户主动挑时才进提示词。
  第三条路（`asset_service.CHAR_EXPRESSIONS` 8 项）保留不动，8 项仍是"每镜都能塞"的粗档。

  **英文写法**：只写可观测肌肉与光影、正向不出现 no/not（"没有笑意" → `warmth absent from the eyes`）、
  头颈手位移单独成句。三条都是 #381 与更早几轮踩出来的，照抄进文件头注释。

  **接入**：① `GET /api/expression-lib?q=`（中文标签/中文公式/英文串都能搜）；② 分镜「🎬 动作」面板表情字段下的
  `ExprLibPicker`，选中即写入 `motionDraft.expression`（实测断言：点「大笑」后 input 值变成该条英文）；
  ③ 资产页「🎭 锚点」→「📚 公式库（59 条）」的 `ExprSheet`，每条可「✨ 出图 / 🔁 重出 / 📋 复制」，
  出图走 `POST /api/characters/{cid}/library` 的 `lib="expr_lib" + custom=[{key,label,en}]`。

  **`expr_lib` 是独立一类，不挤占 8 项**：`AssetImage.kind="expr_lib"`、`meta.item_key` 带 `x_` 前缀、
  文件名槽位落 90+ 号段（`_LIB_SLOT.get(lib, {}).get(key, 90+i)`），`library_of` 白名单放行 `expr_lib`。
  出图口径按"表达什么"算不按"存哪栏"算：`sub = "expression" if lib=="expr_lib" else lib`，尺寸 832×1024、
  负面词 `_LIB_NEG_FACE`、通道 img2img + `LIB_EXPR_DENOISE=0.82` 全部沿用表情档。

  **这条路上修的三个 bug**：
  1. 队列 `_target_key` 对 `expr_lib` 只看 `lib`，两批不同条目会被判"同一目标重复"直接 cancelled →
     把 custom 的条目 key 排序拼进键；
  2. `_LIB_SLOT[lib]` 对 `expr_lib` 是 KeyError（该表只有三类）→ 全模块改成 `.get(lib, {})`，
     并在 `generate_character_library` 里加 90+ 兜底槽位；
  3. `ExprLibPicker` 初版做成 `position:absolute` 浮层，被 `.modal` 的 `overflow:auto` 裁掉半截（截图可见）→
     改回行内推入 + 列表 `maxHeight:170px`。

  **实跑**：沈砚（角色 64，P25 玄幻）跑「苦笑」一条，task 2559，约 100 s，产出
  `p25_charlib_expr_lib_64_90_00001_.png`。身份/画风/服装全稳（灰麻交领、乱发），表情落在"嘴角下撇 + 眉间收紧 +
  眼神无措"——"扯出僵硬弧度"没读出来，偏"无奈/委屈"。其余 58 条未逐条出图，英文串是按肌肉写法改的、未调过。

- **#381 角色锚点库：动作 / 表情 / 随身配饰各 8 项，生图时当锚点互相搭配**（2026-12-24）

  仿「角色衣橱」（#362，8 套服装）的形态挂在角色资产上：三组各 8 项、固定槽位号（文件名不跟循环下标走，
  沿用 keys 子集时下标撞名的教训）、古今两套词表按时代选。动作古代 8 项（整袖拢手 / 背手而立 / 抱臂而立 /
  拂袖转身 / 举壶仰饮 / 单膝点地 / 单掌竖胸 / 拱手作揖）、现代 8 项（双手插兜 / 低头看手机 / 拎领口散热 /
  靠墙斜倚 / 抬手伸腰 / 夹烟侧头 / 翘腿而坐 / 回头疾走）；表情 8 项（沉静凝视 / 浅笑 / 压抑怒意 / 震惊 /
  悲恸 / 讥诮 / 忍痛 / 柔和）；配饰古代 8 项（佩剑 / 折扇 / 酒葫芦 / 玉佩 / 斗笠 / 念珠 / 判官笔 / 铜铃）、
  现代 8 项（腕表 / 墨镜 / 打火机 / 手机 / 工牌挂绳 / 工具包 / 烟盒 / 耳机）——同类里品类互不重复，
  是为了能与动作、表情任意交叉搭配。

  **两个动作是被实跑否掉换掉的**（不是灵光一现）：原第 3 项「按剑而立」——单图 edit 不会凭空补出剑
  （立绘本来没剑），出成双手垂站，且「剑」这个物件已经归配饰组 → 换「抱臂而立」；原第 8 项「负手缓行」——
  edit 只改站姿不搬腿，出成正面站着 → 换「拱手作揖」（手与上身的位移大，古装又常用）。
  换 key 要连旧记录一起清（`_clean_keys.py`），否则 `library_of` 会按 DB 把废弃 key 排到末尾、显示成 9 项。

  第三项是「双指掐诀」→「单掌竖胸」：Qwen edit 画不准"中指食指并拢、其余收进掌心"，两版出来都只是举手；
  整只手掌做单位、五指并拢朝上，是它唯一稳定能画对的手型。同时「拂袖转身」的 `mid-turn` 写法会出成
  侧身 45° + 一大团半透明重影（原站姿没消干净），改成"身体朝前、只让一侧袖子外扫"后重影没了。

  **配饰从"挂腰上"改成"手托举示"**：全身立绘腰间的物件只有几十像素，第一版直接丢掉两件——
  念珠根本没画出来、玉佩变成胸口一块大圆牌；斗笠抱在怀里像圆簸箕、铜铃糊成胸前挂件。
  词条改成"手托 / 手拎 / 两指提起"后重出，8 件形状全部可辨。作为生图参考图，手托的形态也比挂腰有用。

  **出图通道是这轮最贵的一课，每条弯路都有实跑证据（别再走）**：

  | 试法 | 结果 |
  |---|---|
  | 表情纯 t2i，喂脸裁图 | 8 张 = 8 个不同的男人（影棚头像） |
  | 表情 t2i，喂「脸 + 立绘」双参考 | 仍换人（calm 圆脸、anger 眉更粗） |
  | 表情 img2img，init=脸裁图，denoise 0.42 | 身份终于稳，但 calm/anger 几乎一模一样 |
  | 同上去噪提到 0.5/0.82 | 压眉抿嘴、瞪眼张嘴都出来了，身份仍成立 → **定为表情档** |
  | 动作/配饰 t2i（脸+立绘双参考） | 8 张全是高马尾仙侠戏服黑靴、脸也换了，"按剑"那张还没剑 |
  | 动作/配饰 img2img，denoise 0.55→0.62 | 人、麻袍、草履、画风全对，但**姿势改不动**（单膝出成站立） |
  | 双图 edit（立绘 + 姿势图） | 2511 把 image2 整张当素材抄（灰棉袍黑袜皮鞋影棚光），指令写几遍都没用 |

  **正解 = 单图 edit**：只喂立绘（image1），指令写「Replace the pose…原站姿必须完全消失」，
  负向加 `ghost, afterimage, double exposure` → 姿势真变了、麻袍草履画风保住、重影基本消除。
  `mode` 默认随库而定：表情 `i2i`、动作/配饰 `edit`（`pick_model("image_edit", …, allowed_families={"qwen_image_edit"})`）。

- **#381 修掉三个真 bug（都不是"看起来能跑"级别的）**（2026-12-24）

  * **队列去重键会吞任务**：`queue._target_key` 只用 `(type, id)`，连派动作/表情/配饰三批会被判成
    "同一目标重复"，后两批直接 `cancelled`（实测 2543/2544 就这么没的）→ 键里拼上 `params["lib"]`。
  * **前端锚点面板整排破图（422）**：`/api/characters` 只回 `id/name/voice`，`character.project_id`
    是 `undefined`，拼出 `asset-file-by-path?path=…&p=undefined` → 图片全部 422。
    改成由调用方传 `project.id`。
  * **缩略图点不中（window.open 抢走点击）**：`img` 上的 `onClick` 直接 `window.open` 看大图，
    冒泡被 `stopPropagation` 掐掉，外层"点一下选入组合"永远收不到事件——实测点 8 张图 8 次全在开新标签页。
    改成单击选入、双击看大图。
  * **常量撞名把 0.5 悄悄换成了 0.82**：`asset_service` 里设定卡「表情格」用的 `EXPR_DENOISE=0.82`
    写在 2900 行之后，模块级覆盖了前面 #381 定的 `EXPR_DENOISE=0.5`。改名 `LIB_EXPR_DENOISE`
    并在注释里钉住，值按实跑定为 0.82。

- **#381 人脸相似度不能当门禁（实测否掉，代码留作旁证）**（2026-12-24）

  新增 `services/face_sim.py`（SCRFD det_10g + ArcFace w600k_r50，onnxruntime CPU，模型走 hf-mirror）。
  拿「柔和」那张崩图（短发灰衬衫另一个人）当基准测：它的 ArcFace 相似度 **0.551 是全组最高**，
  而肉眼明显同一人的「悲恸」只有 **0.217**；构图 IoU 全在 0.74–0.81 也分不开；发顶深色比例、
  衣领边缘密度同样不可分。结论：**这个指标不能用来卡图**，未接入生成流程，只留作人工复核的参考。

- **#381 接口**（2026-12-24）

  * `GET /api/characters/{cid}/library` → `{groups:{action:[8],expression:[8],accessory:[8]}}`，
    `?lib=expression` 返回单组明细（`path/key/label/anchor_en/asset_id/era`）。
  * `POST /api/characters/{cid}/library` `{lib, redo, keys?, mode?, seed?}`：`redo=false` 只补缺、
    `true` 整组重出；`keys` 支持只重出指定项。
  * `POST /api/shots/{sid}/char-anchor` `{action, expression, accessory}`：动作→`posture/gesture`、
    表情→`expression` 写进本镜 `motion_json`，配饰→多喂一张图（参考位在脸锁之后）。
    传空串即还原；键不存在 400（"还没有「道具配饰」里的 sword 图，先去资产页生成"）。
  * `GET /api/shots/{sid}/refs` 每角色追加 `library`（各组张数）+ `anchor_picks`（本镜已挂的键）。

- **#380 ref2va 的 6bit 版被判死：828.9 s 跑完、出整条 8×8 块噪（档位禁用 + 三层拦截）**（2026-12-24）

  ③参考生视频最后一块 `vid_h3_ref2va_w6a8` 实跑（task 2535 / shot 192 / seed 1234567 / 5 s / 124 帧 / 544×960）：
  702 s 走完 25 步、828.9 s 出片，比 int8 的 937.9 s 快 12%，显存还省 24% —— 日志上一切正常。
  **但片子是废的**：整屏 8×8 块状彩噪，抽检帧 0/5/30/90/120 全是噪声。

  难点在于"统计看不出来"：这些噪声帧的相邻像素差只有 6.4–7.2，跟正常帧同量级，只有看图才发现。
  对照：同参数 int8 ref2va（00010）正常，fl2va w6a8（00006）正常，两个 w6a8 文件的采样哈希不同
  （不是镜像把同一个文件发了两遍）→ 问题只在这份 ref2va_w6a8 权重与节点的组合上，根因未定
  （①镜像给的权重与官方 ref2va 条件化不匹配；②`MiniMaxH3ReferenceToVideo` 没做 w6a8 解量化）。

  **处置（三层，缺一层都会让下一个人白等 14 分钟）**：
  * `models.yaml` 该档标 `broken: true` + `broken_reason`，权重留在盘上不删（排查用）；
  * `_model_options()` 跳过 `broken` 档 → 前端下拉从 13 档回到 12 档，不再给入口；
  * `shot_service`/提交接口两层都拦：`POST /api/shots/{sid}/video` 直接 **400**
    （"出片 8×8 块噪声，请改用 vid_h3_ref2va"），`pick_model()` 对老脚本显式点名抛错。

  证据帧存 `docs/img/h3_ref2va_w6a8_broken.png`。**参考生视频一律走 `vid_h3_ref2va`（int8）。**

- **#378 镜头语言 embedding 支持手动点名（auto / off / 指定母题）**（2026-12-24）

  `models.h3_embeds` 以前只有 `auto` / `off`：想给某个镜头强行挂「雷劫运镜」没有任何入口。
  现在第三态 = 直接写母题名，逗号分隔、最多 2 个：`storm_magic`、`dark_magic,storm_magic`；
  容错认 `minimaxh3_xxx` 与 `embedding:minimaxh3_xxx` 两种写法。

  * `h3_embeds.py`：新增 `mode()` / `manual()`，`inject()` 改成"点名优先、否则按文本命中"；
    不认识的名字 `logger.warning` 后丢弃（宁可不挂，也不给模型一条无意义 token）。
  * `api.py`：`PUT /api/settings` 校验放宽到"认识的名字"，拼错或超过 2 个直接 400 —— 写错等于没挂，
    而且画面不报错、事后查不出来，所以必须在这层拦。
  * 前端配置页：`H3 镜头语言 embedding` 从下拉改成文本框（自动补 `auto` / `关闭` 两个快捷按钮）。

  同镜验证（shot 192 / seed 1234567 / turbo 4 步 / 544×960，唯一变量是提示词尾部 33 字符）：不挂 →
  大全景、剑光是一道细光；挂 `storm_magic` → 机位推近、剑身爆放射光斑与体积光。
  对比图 `docs/img/h3_embed_ab.png`。副作用：embedding 自带运镜会改构图，景别被锁死的镜头慎挂。

- **#379 ③参考生视频实跑 + 修掉两个真 bug（侧车提示词记错 / `len(int)` 在 90% 废片）**（2026-12-24）

  **实跑结论**：`video_refs.collect`(shot 192) = 3 张（首帧 → 沈砚三视图 → 试剑台场景主图），
  ComfyUI history 确认 `ref2v` 模板、`ref_images` 3~4 张、底模按档位正确切换。
  `vid_h3_r2v` 实测 **954.8 s**（5 s / 124 帧 / 544×960）——参考生视频走的是全量 **25 步**，比 turbo 4 步慢一个量级。
  想"参考图 + 快"得接 Pika 的 `pika_h3_flex_ref2va_v1_bf16`（已下完，未接）。

  **bug① 侧车记的不是发出去的提示词**：`<Picture 1>…` 编号说明只拼在 workflow override 里，
  `video_prompt` 记的是拼之前的 `prompt`。于是拿侧车反查"这一镜给模型看了什么"会得出
  "参考图没生效"的错误结论（本轮为此白查一轮）。修：新增 `_sent_prompt`，r2v 拼完编号同步给它，
  侧车 + `AssetImage.prompt` 都用它；侧车再加 `ref_images` 字段（0 = 退回纯 i2v）。

  **bug② `len(int)` 把整条片子废在 90%**：`"ref_images": len(_r2v_refs)` —— `_r2v_refs` 存的已经是
  `len(refs)`，于是在视频写完、进入「后期处理（光影稳定）」时抛
  `TypeError: object of type 'int' has no len()`，task failed，前 16 分钟采样全丢（2530、2532 各栽一次）。
  改成直接写标量。教训记进文档：写盘语句里只允许已算好的标量。

  **下载补齐**：`minimax_h3_ref2va_pruned_w6a8.safetensors` 已下完（15.98 GB），7 个补包文件全部按官方
  size 逐字节校验通过；对应档位 `vid_h3_ref2va_w6a8` + 模板 `video_h3_ref2va_w6a8.json` 就位。

- **#377 H3 五项落地实跑收口：Pika 6 步不转默认档 / latent 放大 8G 判死 / w6a8 可用 / embedding 解析查实**（2026-12-24）

  同一镜同 seed（shot 192 / 1234567 / 5 s / 124 帧 / 544×960）把 #370–#376 接的档位挨个真跑：

  | 档位 | 耗时 | 口径 |
  | --- | --- | --- |
  | `vid_h3_turbo` 冷启 | 655.3 s | 含 20 GB int8 staged 的约 4 分钟，不该算进模型速度 |
  | `vid_h3_pika6` | **413.6 s** | 复用缓存 |
  | `vid_h3_turbo` 热态（task 2523） | **437 s** | 公平基线 |
  | `vid_h3_w6a8`（task 2525） | 552.7 s | 含 14.89 GB 权重冷加载；staged **15240 MB** vs int8 **19995 MB** |

  **②Pika 6 步：不转默认档。** 之前报的 1.58× 是「turbo 冷启 vs pika 缓存」造出来的假加速；热态一比
  只快 5%（413.6 vs 437 s）。省不下时间就不动默认，`vid_h3_pika6` 保留可选（画质风格需人眼另比）。

  **④latent 1.5× 放大：8G 判死。** `h3_upscale=1.5` + turbo 同镜跑到 **50 分钟才过「采样 3/4」**，
  同镜未放大整条 437 s。显存没 OOM（7.3/8.2 GB 贴墙、GPU 100%），是权重换页在更大激活张量上来回搬，
  单步被拖到 40 分钟量级 → task 2524 已 `cancel`、开关复位 `0.0`。文档写明只适合 16G 以上或静帧。

  **⑤w6a8：可用、不更快。** ComfyUI 日志确认 `Model storage policy ... w6a8.safetensors` + `w6a8_int8`
  量化路径正常加载，速度落在 int8 同量级，价值是省 5 GB 磁盘与 24% 显存。

  **⑥embedding：把「怎么算验证过」这件事查实了。** 用 ComfyUI 自带 python 调
  `comfy.sd1_clip.load_embed(name, dirs, 5120, embed_key="qwen3vl_32b")`，10 个文件全部返回
  `[N, 5120] bf16`（N=50/123/94/59/118/142/97/131/137/90），维度正对 32B 编码器；继承链
  `MiniMaxH3Tokenizer → SD1Tokenizer → Qwen3VLSDTokenizer → SDTokenizer`（`embedding_identifier="embedding:"`）
  确认语法会被真正替换。**反向对照推翻了常规验证法**：故意写错名字的最小工作流
  （`CLIPLoader → CLIPTextEncode → PreviewAny`）也返回 `success`，所以「跑通不报错」不能证明 embedding 生效。
  真实出片（3777 字符提示词）里无母题词、`embedding:` 计数 0，属正确不挂；画面效果仍待人眼对比。

  **顺手修：** `shot_service.py` 的 H3 耗时提示 `_EST` 从「turbo / 其它」两档改成按 `model_key` 查表 ——
  之前 pika6（6 步）、w6a8、ref2va 都被写成「int8 全量 25 步」，用户在进度条上看到的是错的档位说明。

  文档同步：`docs/h3_model_pack.md` 重写「A/B 实测数据」「还没验证」两节；README #370–#376 段补实测结论。

- **#370–#376 MiniMax-H3 模型包补齐并接进链路（Sol-VAE / latent 放大 / 10 个镜头语言 embedding / Pika 6 步 / w6a8 / ref2va）**（2026-12-24，用户口径「从 hf-mirror 官库下载所有模型到 ComfyUI 对应目录，之后与本程序集成，分析后查缺补漏」+「1+4+6 先做，之后 2 做一镜 A/B 再决定要不要转默认档，再之后 3 单独立项，最后 5，7 不要」）

  **「全量下载」这个前提本身不成立**：官方仓库 40 个文件合计 **535.4 GB**，D 盘只剩 **523 GB**。所以这一轮改成
  「按流水线真正缺的环节补 7 个 = 39.3 GiB」，逐个接线；用户点名不要的三份（union bf16 ×2 + `ref2va_pruned_bf16`）
  已从队列摘掉。下载只走 `resolve/...?download=true` 直链 + Range 续传（`snapshot_download` 会被 hf-mirror 的
  10000 req/5min 配额打成 429 整体退出，第一次尝试已作废 7.7 GB）。

  **①Sol-H3-VAE 解码器（`models.h3_vae`）—— 实测没提速，默认关**
  新增 `services/h3_extras.py`：只找 `VAEDecode` → 顺 `vae` 输入找到那只 `VAELoader` → 换 `vae_name`。
  音频 VAE、条件编码路径不动；pi-H3 档走 DWD Decode（无 `VAEDecode`）自动跳过。之所以能只换一只 VAE，
  是因为本地这份 `sol_vae_int8_convrot` 表头里**同时含 encoder 116 个 key + latents_mean/std**，换上去连
  条件编码一起是 Sol 的编码器（省一只 2GB VAE）。
  **8G 实测（544×960 / 73 帧 / 同一空 latent / 只解码不采样，含 PNG 落盘）**：原 fp16 解码器 **140.8s**，
  Sol int8 **140.9s（持平，官方口径的提速在 8G 上没出现）**，Sol fp16 **355.8s（慢 2.5×）**；
  两种解码器输出帧间 PSNR 只有 28.9 dB（画面确有差异）。结论：**默认 `off`**，开关留着给 16G 以上的卡。
  坑：8G 上解码瓶颈是权重换页 + PNG 编码，不是解码层数——这也解释了为什么"少 12 层"一点都不快。

  **②latent 域 3D 放大（`models.h3_upscale`，0=关）**：解码**前**插 `LatentUpscaleModelLoader` +
  `MiniMaxH3LatentUpscaleWithModel`，目标尺寸按画幅×倍数向上对齐 32（544×960 ×1.5 → 832×1440）。
  与"出片后 Real-ESRGAN 逐帧超分"的区别是时序一致。8G 上 1.5 已吃满，2.0 未测（大概率 OOM）。

  **③官方 10 个镜头语言 embedding（`models.h3_embeds`，默认 auto）**：`MiniMaxH3Tokenizer` 继承
  `SD1Tokenizer`，`clip.tokenize()` 会解析 `embedding:<文件名>`，所以提示词里写 `embedding:minimaxh3_storm_magic`
  就等于挂上"雷劫"整套母题。`services/h3_embeds.py` 做中英关键词表 → 按优先级命中、**最多 2 个**，
  幂等追加，且必须挂在提示词清洗**之后**（`clean_video_prompt` 会把 `embedding:xxx` 当普通词扔掉）。
  命中进日志，便于成片不对时回溯。关键词刻意收紧过：「咒」→「诅咒/咒术/咒印」，「定格」→「时间定格/画面定格」，
  避免把没有该母题的镜头也挂上（等于给模型一条假指令）。

  **④新档位四处**：`vid_h3_pika6`（官方口径：int8 底模 + Pika fl2va LoRA 1.0 + `lcm` + `ManualSigmas`
  七断点 `1.0,0.972973,0.923077,0.8,0.571429,0.333333,0.0`）、`vid_h3_w6a8`（14.89 GB 6bit 底模，
  ComfyUI `quant_ops` 里注册为 `w6a8_int8`）、`vid_h3_r2v` 与 `vid_h3_ref2va`（参考生视频：
  前者用 fl2va 主模型硬吃参考图，后者用本地**一直没接**的 `minimax_h3_ref2va_pruned_int8_convrot` 专用底模）。
  后两档的模板在 `VIDEO_WF_BY_MODEL` 里**登记成 `video_h3_i2v.json`**：r2v 模板里没有 `MiniMaxH3ImageToVideo`
  节点，参考图凑不出来时必须能退回纯 i2v，否则 `apply_overrides` 找不到节点直接 400。参考图装配顺序仍是
  首帧 → 出场角色三视图 → 场景主图，上限 8 张（`video_refs.collect`）。

  **⑤顺手修掉两处"面板存了等于没存"**：`models.h3_upscale` 是小数（1.5），`settings.save()` 的类型分派只认
  `bool/int/str`，`1.5` 会被 int 分支截成 `1` 或直接被「models 只收字符串」丢弃 → 增加 float 分支并夹到
  0 或 1.01–2.0；`ltx_long_side` / `ltx_short_shot_max` / `ltx_short_shot_enabled` 三个键在 settings.yaml 与 UI
  里都有，却不在 `_ALLOWED` 白名单 → 保存静默丢弃；补进白名单后又因 `DEFAULTS` 缺键 `KeyError`
  （取类型那步直接下标），三个键同时补进两处。`PUT /api/settings` 校验也补齐（越界 400，不静默夹值）。

  **未验证（照实记）**：`vid_h3_pika6` 只落了工作流与档位，没做同首帧同 seed 的一镜 A/B（转默认档要看这个）；
  `h3_upscale` 只过了离线改写自检，没整镜实跑；`h3_embeds` 没在真实出片里确认画面变化；`w6a8` 文件已落盘、
  `UNETLoader` 选项里能看到，但显存/速度/画质都没跑；`vid_h3_ref2va` 是新接线，未出片。

- **#369 每集自动加「集数开头卡 + 未完待续/全剧终」片尾卡（做成真分镜，不是贴片特效）**（2026-12-24，用户口径「每个项目的每一集的开头和结尾，增加集数开头分镜和结尾未完待续或完结类分镜」）

  结论先说：卡不是渲染时贴上去的，而是**落成分镜**（片头 `idx=0`、片尾 `idx=max+1`，`shots.card_kind` 标记）。
  理由三条，都踩过：
  1. `edit_fx.build_cards` 早就能在拼接前后贴卡，但那张卡**只在渲染时存在**——时间轴上看不到、字幕算不进、配音对位只能靠"整体后移 offset"，
     而 offset 一旦被别的手改（调长度、换转场）就漂；P18 那次片头卡把首镜台词吞了半句就是这么来的。
  2. 判不出"是不是最后一集"，特效层那张永远写「本集完」，改了集数也不会变。
  3. 落成分镜后，时间轴/字幕/混音**自动对齐**，因为卡就是一条普通 clip。

  **不走 T2I**：卡面是确定的中文（剧名 / 第 N 集 / 集名 / 共 M 集 / 未完待续），扩散模型写中文必糊成伪汉字（本项目 §伪字 判据即为此设），
  所以卡面用 PIL 画（`episode_cards.render_png`）：纵向渐变深墨底 + 中心柔光 + 椭圆暗角 + 中英混排字距，奶白主字 + 金色细线，≈1MP，按项目画幅出。

  **文案口径**：片头＝剧名 / `第 N 集` / 集名 / `共 M 集`（M>1 才显示）；片尾＝非末集 `未完待续` + `下集 · 第 N+1 集（标题）`，
  末集 `全剧终` + `共 M 集 · 感谢观看`。「是否末集」的判据只能是**本集 idx 是否等于项目内最大 idx**（Project 表没有"计划集数"字段）。
  后续集补进来时 `ensure` 会把旧的 finale 行删掉重建为 end——`generate_outline` / `continue_outline` 末尾都接了 `ensure_project`，重启时 `ensure_all` 再兜一次。

  **文件命名带指纹**：`p{pid}_e{eid}_{open|end|finale}_card_{md5前10}.png`，指纹含文案/画幅/尺寸，改集名或改画幅自动出新文件，不会拿旧卡。

  **守卫（每条都有原因）**：卡镜混进 `pipeline_service._collect` → 接力链把"上一镜"认成卡面，从卡片开始重绘；混进 `shot_guard` → 稳定报"片尾卡没写 entry_state"假缺陷；
  混进 `reassemble_episode_prompts` → 卡面说明被一串风味词覆盖；混进 `generate_shot_frame/video/compose_plate/batch/preflight/qc` → 对纯图形跑模型和质检，白烧算力还报错。
  全部按 `card_kind` 挡掉。渲染侧：`_conform_video(card=True)` 关掉静帧缓推（对着一行"第 1 集"做缩放，字先糊再抖），
  并对卡镜强制 `look="day"`（不套夜雨青蓝 LUT，否则奶白字泛蓝变灰）；有分镜级卡时自动关掉特效层 `cards.on`，避免一集出现两张"第 1 集"。

  **实测（真实库，P24 e12 / P25 e13）**：`ensure_all` 两集各补 2 条卡镜（idx 0 与末位，3s，`qc_status=pass`，卡面 PNG 已落盘）；
  `POST /episodes/13/cards` 幂等；`/episodes/13/edl/reset` → 9 段 clip，首段 `shot_idx=0 card=open`、末段 `shot_idx=34 card=finale`；
  渲染出的 `ep13_novoice.mp4` 34.17s，抽首帧/尾帧确认为「第 1 集」与「全剧终」，卡面在时间轴上的 0.2s 与 2.7s 两帧**文字包围盒完全一致**（无缓推，仅颗粒差）。

  **成片页的老路径也接了**：`voice_service._make_still_seg` 加 `card` 参数（卡面不做缓推——和剪辑页同口径），
  卡镜静图段单独命名 `still_ep{eid}_s{idx}_card.mp4`，否则按 mtime 幂等会把旧的无缓推规则产物直接复用。
  实测 P25 ep13 走 `export-final` 兜底路径生成了 `still_ep13_s0_card.mp4` / `s34_card.mp4`，抽 0.2s 与 2.6s 两帧文字包围盒完全一致。

  **本段修掉的两个真 bug**：
  1. `edit_edl.normalize` 里 `int(c.get("shot_idx") or i+1)`——片头卡 idx=0 被当成"没给"，回落成 1，卡镜顶着第 1 镜的镜号，
     渲染端 `shots.get(1)` 拿到的是真第 1 镜（没有 card_kind），卡就认不出来、缓推照样加上去。改成按 `is None` 判。
  2. 同一处 `card` 字段被 normalize 丢掉：渲染端读不到标记 → 静帧缓推照做。补进 white-list 并写注释。

  前端：分镜页顶栏加「🎬 集数卡」条（片头/片尾各一行 + `重画卡面`），卡镜卡片显示「🎬 片头集数卡 / 片尾·未完待续 / 片尾·全剧终」徽章，
  卡面单独放大显示（200px 宽），**隐藏全部生成按钮**（留着力点就报错），承接条与切入/转出也一并隐藏（卡镜没有表演承接）。
  外观上第一版暗角是 26 圈同色矩形描边叠出来的，缩略图和全屏看都像给卡面套了个"画框"——像 bug 而不是深色底，改成椭圆蒙版 + 高斯模糊。

- **#368 文档：README 补「ComfyUI / Ollama 安装配置与如何关联本程序」**（2026-12-24，用户口径「Readme中是否包含…如没有需要补充」）

  查证结论：原 README 只有四处零散提及（首段总述、第 123 行环境行、安装章节一行、一键启动脚本），
  **没有任何一处说清"装哪个版本、权重放哪、自定义节点缺哪些、地址在哪改、改了哪些立即生效"**——
  换机器的人按原文档装完，第一张图必然栽在 `Value not in list: unet_name` 或某个 `WanVideo*` 节点缺失上。

  补两节（README「安装与启动」下，位于「首次安装」之前）：

  **① ComfyUI 安装与关联**：五个可覆盖项列成表（`DRAMA_COMFYUI_URL` / `_DIR` / `_PYTHON` / `_EXTRA_MODEL_PATHS` / `_INPUT_DIR`）+
  程序实际用的启动参数（`--enable-manager --extra-model-paths-config … --user-directory …`，`accel.attention=sage` 会追加 `--use-sage-attention`，
  未装 sageattention 则起不来）；权重只传文件名、由 `models.yaml` 登记、靠 extra_paths 挂载的机制；15 行自定义节点清单
  （GGUF / WanVideoWrapper / piFlow / MiniMax H3 族 / RMBG / controlnet_aux / VHS / Easy-Use+ipadapter / SeedVR2 / Hunyuan3D / SAM3DBody / LTXVideo / RES4LYF / Manager / 仓库自带 `drama_flow_sampling`），
  每行都标了「提供的关键节点」和「用在哪」，与 `backend/workflows/README.md` 的 35 个模板对得上。

  **② Ollama 安装与关联**：`ollama pull qwen3.5:4b` + `qwen3-vl:2b`；四项配置（url / 文本模型 / 质检模型 / 上卡层数，
  其中只有 url 需重启后端，模型名每调用即读）；程序侧调用约定（`stream=false`、`keep_alive=2m`、`num_ctx=8192`、`think=false` 及老版本降级、
  `num_predict` 按任务给 12288、超时 600–3600s 自适应、首 token 卡死踢 runner + `/no_think` 重试、与 ComfyUI 抢卡时 `_comfy_yield` 让路）；
  并写明现场那个坑：Ollama 0.40 拉 `llama-server` 报 `CUDA error: device kernel image is invalid` 时把 `ollama_num_gpu` 填 0 走纯 CPU。

  另修正一处过期事实：环境要求里的 ffmpeg 路径原写 `D:\AI分镜\ffmpeg\ffmpeg.exe`，实际找的是 `D:\WFMJ\tools\ffmpeg\bin\ffmpeg.exe`，
  并注明必须带 libx264 与 eq（ComfyUI 自带那份是裁剪版，成片会失败）。
  新增 `docs/extra_paths.example.yaml`（仓库此前完全没有示例）：说明它解决的是"权重在默认 models 之外就看不到"，
  给出 ComfyUI Desktop 公共库与自定义目录两套写法，并强调文件名必须与 `models.yaml.weight` 一致、改完要重启。

- **#367 冒烟续跑：截断图三道闸 + 角色别名归并 + 死任务占位锁**（2026-12-24，用户口径「继续」）

  P25 往「首帧 → 视频 → 配音 → 字幕 → 成片」推进时，卡住的三个都不是"模型不行"，而是**上一轮崩溃在库里留下的假象**。

  **① 别名当角色名，preflight 永远红**：`GET /episodes/13/preflight` 唯一 blocker 是 `角色「反派」不在资产库里`。
  查库：只有 s26 的 `characters_json` 写成 `["反派","沈砚","镇魔司使"]`——候选确认那一步「反派」被判成与「堕仙」重名跳过，镜头里却留着一个职能词。
  `shot_service` 新增 `CHAR_ROLE_LABELS`（反派/主角/配角/群演/众人/旁白/画外音/面具人…）、`_char_aliases`（读 `prompt_json.aliases`）、`resolve_role_aliases(db, episode_id)`：
  别名→真名回写 `characters_json`；未登记的职能词若全项目只有一个角色描述含该词则自动认领。`preflight_episode` 开头调用，把「旧→新」记进 warnings；职能词只告警不拦。
  实测：`ok True`、`blockers []`、`warnings` 含 `角色别名归并：s26 「反派」→「堕仙」`。

  **② 截断 PNG 混过魔数校验**（#365 只挡住"全零壳"，没挡住"写到一半"）。
  P25 资产里 4 张图 `PIL.open().load()` 直接报 broken data stream / cannot identify：`p25_portrait65_sheet|face`、`p25_s4_comp_00005_`、`p25_s7_comp_00003_`。
  界面表现是镇魔司使卡片黑块；出图时表现是 **s2 首帧 LoadImage 失败 `av.error.ExternalError … avcodec_receive_frame()`**（ComfyUI 只说解码错，不说是哪张图）。
  三道闸：
  - `comfyui_adapter._bytes_look_valid`：魔数通过后还要 `Image.open(BytesIO()).load()` 真解码，失败即重取；
  - `shot_service.compose_shot_plate` 落盘验收：`verify()` → `load()`（`verify()` 只查结构与 CRC，截断图照样过）；
  - `comfyui_adapter.upload_image`：上传前先自己解码，坏图直接抛「参考图损坏，需重出该资产：<文件名>」，不再把天书式 avcodec 错误丢给用户。
  数据侧：删 4 张坏图 + 清 `characters.face_lock_path` / `asset_images.file_path` / `shots.candidates_json` 里的指针，角色 65 走 `/regenerate` 重出（`p25_portrait65_sheet|face_1466814144.png`，2520×1080 / 512×512，均解码通过），s4/s7 指向的是更新版本（00006/00004），无需重出。

  **③ 死任务当门神，同目标新任务一条也发不出去**（最隐蔽）。s2 首帧连派两轮都被 `cancelled`：`同一目标已有任务 #2505（running）`。
  #2505 是崩溃前那个进程留下的（`created_at 06:15`），而 `queue._is_alive()` 先看 `_ticks` 心跳、后看启动时间——**watchdog 每 60s 会给库里所有陌生 running 任务补一笔心跳**（它以为"刚派发、先别误杀"），于是尸体被盖上"活着"的章，`_dedup_conflict` 认为真的在跑。
  修：`_is_alive` 把「`created_at < _BOOT_WALL`（上个进程）→ 一定不在跑」提到心跳判断之前；watchdog 遇到上个进程的 running 直接收尸（`interrupted` + 写明原因 + 推 SSE），不再给它补心跳。
  实测：重启后 #2505 自动变 `interrupted`，s2 立刻派出 #2513 正常开跑。

  **④ 取消/中断后 ComfyUI 仍在画**（同族漏网）：取消只撤了本进程的协程，ComfyUI 那边照样把那条 prompt 画完，
  孤儿 prompt 继续占 GPU 5–10 分钟，后面排队的任务全被堵着；而 `/queue` 只显示 `running=1`、
  `output/` 目录又一直没有新文件（ComfyUI 是跑完才落盘），非常容易被误判成"卡死"。
  现在 `run_task` 收尾时若状态不是 `done` 且走的是 GPU 通道，就整队清一次（GPU 锁是串行的，安全）。

  **⑤ 现场环境（非代码问题，但决定这一轮能跑多远）**：本机在 06:14–06:53 连续蓝屏，
  代码 `0x50 PAGE_FAULT_IN_NONPAGED_AREA` / `0x3b SYSTEM_SERVICE_EXCEPTION` / `0xf7`，
  同时 `taskhostw.exe`、`mpengine.dll`（Defender 引擎）、后端 python 都在 `0xc0000005`。
  表现是后端每 1–4 分钟被系统杀掉一次、watchdog 反复拉起并 resume 同一条首帧任务，
  首帧单次要 5 分钟，于是采样反复从 0/20 重来，一张也落不了盘。
  硬件/驱动层面的问题，代码侧只能做到"每次重来都不留脏数据"。

- **#365 玄幻冒烟 P25：提示词污染链根除（八处）+ 零字节落盘守卫 + watchdog 认新任务**（2026-12-23，用户口径「新跑一个玄幻题材的冒烟测试，发现问题并修复，之后截图新的每个界面截图，更新替换Readme并同步到Github」）

  新项目 **P25「试剑台血祭：记忆换首杀」**（`style_preset=xianxia`、`genre=xuanhuan_xianxia`、`beauty_level=glow`、9:16）：
  大纲 → 剧本 → 拆解出 **33 镜 / 1 场景（试剑台·外·日）/ 5 角色候选 / 4 道具**；资产 9 张全出（角色 64 沈砚、65 镇魔司使、66 堕仙、67 古青；场景 25 试剑台；道具 36 旧照片 / 37 长剑 / 38 断剑 / 39 玉简）。
  本轮价值不在"跑通"，在于**把一条从设定卡一路污染到每帧画面的提示词污染链挖干净**，全部改动都在写提示词的源头。

  **① 拆解 93% 崩溃**：`shot_consistency.fix_cast_mentions` 把 `dialogue` 当字典 `.get()`，说话人一多必炸。
  改 `_DLG_SPEAKER_RE` 抽 `「名字：台词」` + `_speaker_of(shot)`，两处调用点统一走它。

  **② 风格锁里带否定从句**：xianxia 档正向尾巴写着 `not anime, not cel shading`——正向里的 `no X` 会被底模当名词画出来（用户老规矩）。
  `style_presets._CARRIER_TAIL["xianxia"]` 改纯正向；新增 `shot_service.PRESET_EXTRA_NEG = {"xianxia": "anime cel shading, flat colors, flat vector fill, cel-shaded outline"}` 在 `negative_for` 末尾追加。

  **③ 道具比例护栏写死行业**：`script_service._prop_scale_guard` 只会说"柜台/货架"，玄幻场景完全失效。改中性措辞（按周围建筑与身旁真人量尺寸、只占画面一小部分）。

  **④ 角色设计板正向自相矛盾**：`CHAR_DESIGN_SPEC_SHORT` / `CHAR_SHEET_SPEC_PHOTO` 里写着 `no text, no labels`，于是板面上被画出一堆假字。
  改纯正向（`empty clean panels` / `clean empty backdrop` / `one person only, plain studio grey`），板面文字交给已含 `text/letters` 的 `CHAR_SHEET_NEG` 兜。

  **⑤ 空景/每镜把剧情道具当陈设**（P25 最直观的病灶：三张空景每张地面躺一把两米长剑、每镜凭空出现巨剑）。
  根因是 `scenes.prompt_json.elements` 写着 `a floating broken sword in the center`，而空景与每镜都直接继承。
  `craft_rules` 新增 `_PROP_SEG_RE`（中英武器/纸类/佩饰词表）+ `strip_prop_segments()`，接进 `empty_plate_prompt()`、`_EMPTY_CLAUSE` 补 `bare swept ground plane, uncluttered floor`，**同一个清洗函数也接进 `shot_service._scene_env_split`**（`elements` 直接进每镜提示词那条路径）。

  **⑥ 锚点词库污染整集提示词**（最关键）。`build_anchor_lexicon` 原先原样收录 `characters.base_prompt`（那是**角色设定板**的出图提示词，开头就是 `character design sheet … blank panels, no text, no labels`）与 `scenes.elements`（含剧情道具）。
  结果：**每个分镜提示词都在要求画四格拼版，并把 `no text` 当名词画**——这就是"合成图里有拼版感 + 满屏伪汉字"的总根。
  改为：角色只取槽位 `identity/ethnicity/appearance/face/hair/clothing`；空间取 `space + strip_prop_segments(elements) + material + light`；
  新增 `_seg_join()`（按逗号分句去重、不切半个单词，修掉 `wind blowing dust ac` 这种截断）、`strip_board_layout()`、`_strip_neg_sentences()`。重建后词库实测干净。

  **⑦ 零字节落盘被当成功**（隐性、但会让整批废掉）。`p25_s1_comp_00003_.png` **1539748 字节全为 0x00**，而 ComfyUI `output/` 里同名文件是完好 PNG、`/view` 取回也完好——是后端在写盘中途崩溃留下的空壳，却被记成 `composite_path` 成功。
  两处加固：`comfyui_adapter._download_outputs` 写入前校验字节（非空、非全零、png/jpg/webp 魔数），不合格重取 3 次，先写 `.part` 再原子替换；
  `shot_service.compose_shot_plate` 写库前用 PIL `verify()` 复核，坏了删文件抛错。

  **⑧ watchdog 不认新任务类型**：`$RESUMABLE` 只列了老类型，合成图批量任务一崩就永久停在 interrupted。补 `batch_plates` / `shot_plate` / `scene_angles`。实测日志出现 `[resume] 任务 #2492 batch_plates 第 1 次继续`。

  **实测**：三空景修复后重出（task 2490）三张地面干净、院墙牌楼松树齐全；锚点词库重建后（`POST /projects/25/anchor-lexicon`，**没有** `/anchor-lexicon/rebuild` 这个路由）实建 1 风格 + 1 空间 + 4 角色 + 4 道具且无拼版词；合成图重跑落库 **14 镜**（s1,4,5,6,7,8,9,10,11,12,13,14,16,19），抽查新 s1 设计板语汇消失、人物/服装/画风正确；首帧 s1/s4/s5 出图并过 VL 质检。**残余缺陷**：Qwen 手部爪状畸形仍在、角色跪坐在一块无来由的绿色石板上、右侧石碑满布伪汉字、空间仍偏云海山峦——属底模能力问题，不在本轮修复范围。

  **环境侧（重要）**：本轮机器进入 **0xc0000005（access violation）崩溃循环**，后端 python 崩在 `libcrypto-3-x64.dll`（事件日志 APPCRASH + WER 1001），连 PowerShell 进程也以 `-1073741819` 退出——**是机器级内存/驱动不稳，不是单一模块逻辑错**。
  后果：批量任务反复被标「服务重启导致中断」，ComfyUI 每次都冷启 2~3 分钟，起来前提交一律连不上；8G 显存（RTX 4070 Laptop）同时挂约 30 个带 GPU 上下文的进程，Qwen 档 `vram_gb=13.5` 大幅换页是崩溃高发场景。
  对策：批量改用**幂等驱动脚本反复补缺**（不跑一条大 batch，避免一条崩全废）+ watchdog 自动 resume；本轮因此视频段未能跑完，链路上限完成到「合成图 + 首帧」。
  截图侧：内置浏览器（`omni_device_use`）在过载时返回 `BrowserUse sending window binding timed out`，改本机 Chrome 无头——`--headless=new` 会因页面长连接挂死，**`--headless=old` + `--virtual-time-budget` 可用**，产物落 `docs/screenshots/p25/`。

- **#364 五条制作硬规矩落地：锁空间 / 稳走位 / 零色偏 / 省成本 / 声画合一**（2026-12-23，用户口径「锁空间：场景增加多角度三空景定标(正面+左45°+右反打)；稳走位：能一镜到底，绝对不硬切；零色偏：尾段续拍接力(续写或倒数3-5清晰帧)；省成本：局部编辑精修（只改5%瑕疵）；声画合一：固定锚点词库+5秒原声母带」）

  新增 `services/craft_rules.py` 承载全部五条，接进资产/分镜/视频/剪辑四处；文档 `docs/craft_five_rules.md`。

  **① 锁空间**：`asset_service.generate_scene_angles` 每个场景出三张**干净空景**（正面 / 左前 45° / 右反打），
  共用 group seed，索引落 `assets/p<pid>_scene<eid>_angles.json`；`shot_service._scene_ref` 改为**优先按镜头卡
  `camera_angle` 取对应角度**（反打/过肩→reverse、侧/45°→left45、其余→front），取不到才回落主锚图。
  API：`POST /scenes/{sid}/angles`、`GET /scenes/{sid}/angles`、`POST /episodes/{eid}/scene-angles`（整集补齐、已齐跳过）；
  队列类型 `scene_angles`（进 `_GPU_TYPES`）。

  **② 稳走位**：`craft_rules.take_groups(shots, max_take_sec=12)`——同场 + 人物集合完全相同 + 景别带差 ≤1 +
  累计 ≤12s + 非低位姿态（躺/蹲/跪/坐地起身最容易崩）才并组。P24 ep12 实测 25 镜归成 **18 组**
  （`[1,2,3]`/`[6,7]`/`[9,10]`/`[12,13]` 等可折叠）。并组只用于给"续写"发许可，跨场/换人照旧硬切。

  **③ 零色偏**：两条独立通道。生成侧 `relay_start_frame`：同组镜的起点图不用本镜首帧，改用**上一镜末尾抽出的
  3 张最清晰帧里的最后一张**（`tail_frames`：`-sseof -0.45` 取尾帧、拉普拉斯方差筛清晰度、踢掉近全黑/全白、
  取最高分 70% 以上里最靠后的几张）；`generate_shot_video` 已接入，参数 `no_relay: true` 可关。成片侧
  `edit_render` 逐段 conform 前，同场相邻段用 `color_lut_for_clips` 按上一段末帧算逐通道 `lutrgb`
  （均值/方差对齐线性近似，强度 0.7，增益 0.85~1.18、偏置 ±26），**挂在调色档位之前**（先校素材偏色再上风格色）。

  **④ 省成本**：`craft_rules.retouch` + `POST /shots/{sid}/retouch`（队列 `shot_retouch`）——框按归一化给
  （默认画面中下 5% 面积），裁框留 35% 上下文边距、缩到 16 倍数且长边 ≤1024，Qwen `char_qwen_img2img`
  denoise 0.32（夹在 0.15~0.45），贴回时**只在框内用羽化遮罩**，框外像素一个不动；产物
  `p<pid>_s<idx>_<frame|comp>_rt_NN_.png` 版本自增，`apply=true` 写回 `first_frame_path`/`composite_path`，旧图保留可回退。

  **⑤ 声画合一**：`anchor_lexicon` 整集固定措辞（风格锁 + 每空间固定陈设 + 每角色外观 + 每道具外观），
  落 `data/projects/<pid>/anchor_lexicon.json`；`_plate_prompt` 按本镜的场/人/道具取对应条目注入前三段
  （同一间画室不再一会儿 `studio` 一会儿 `画室`）。P24 实建：1 风格 + 6 空间 + 4 角色 + 8 道具。
  API `GET/POST /projects/{pid}/anchor-lexicon`。音频侧 `_conform_audio` 在 loudnorm 后挂
  `native_master_af()` 包络：每镜**前 5 秒原生音轨 0dB（母带）**，5 秒后降到 -5dB 让位 BGM/配音/音效。

  **实测**：模块编译 + 导入；`angle_of` 中英写法都认；锚点词库实建；`tail_frames` 从
  `p23_s1_video_00001__lc.mp4` 末尾抽到 3 张清晰帧；`color_lut` 产出的 `lutrgb` 式子 ffmpeg 实跑通过；
  5 秒包络 + loudnorm 组合在 6 秒音轨上实跑通过；`take_groups` 在 P24 ep12 上归成 18 组。

  **①④ GPU 实跑（补齐）**：④ 局部精修 `p24_s9_first_rt_02_` 逐像素比原合成图，差集 8.34%、
  **框外不同像素 0**（全量扫描；第一版因羽化外洩差集 15.4%、框外有零星改动 → `_feather_mask`
  改「模糊后乘硬框」，alpha 只往框内起坡）。① 三空景 front/left45/reverse 三张齐出，全无人；
  **反打返工两次**：和正面同一版（落地窗仍在背景）→ ①机位句改写成 180° 转身（窗在镜头背后、
  正前方是进门那面墙）②反打**换 seed**（`_run_board_parts` job 支持第 6 项单独 seed，同 seed 会
  复用同一版布局）③反打**把设定里窗/夜景分句整段摘掉**（`strip_window_segments` + `REVERSE_WALL_CLAUSE`）
  + 负向压窗景，第三版才是真的反打（背景是带门的素墙、窗在侧墙）。

  **环境侧**：ComfyUI 提交即重启时任务报 `任务已从 ComfyUI 队列消失`；卡在「首帧质检」的整集批次
  （task 2456）会**假死**在 5% 却已不在 ComfyUI 队列里、还占着 GPU 串行锁——要手动 cancel；
  冷启动 7~14 分钟，起来前提交一律 `All connection attempts failed`（记 interrupted，可 retry）。
  本轮还顺手修掉 `generate_scene_angles` 里 `Scene` 未导入的 `NameError`（scene_angles 任务 0% 即 failed）。

- **#363 P24 冒烟（都市悬疑 / 电影写实）：拆解层 5 个 P0/P1 + 资产层 3 类串味**（2026-12-23，用户原话「新跑冒烟测试，查找问题和BUG并修复」）

  **拆解层（已复测生效）**：① `_merge_same_place` 原把所有同名地点一律并入首次出现那场，P24 剧本「画室门口 → 中央 → 角落 → 地面 → 画室门口」被压成 6 场、7-1 的台词跑进第 6 镜；改为**只合并相邻同名场**，非相邻保留独立场次并打 `_same_place_as`（场景资产仍按名复用），实测 9 场全序正确。② 新增 `shot_consistency.dedupe_dialogue`：台词归一化（剥「（…）」+ 去标点）后同场同句，同景别+同 props 且动作相似 ≥0.35 整镜删，否则清空后一镜台词，实测 26→25 镜、TTS 不再念两遍。③ 新增 `fix_cast_mentions`：动作里点名的全片卡司补进 cast（`画外音/身后传来` 除外）、说话人补进 cast、cast≥3 人时剔掉既没被提到也不是说话人的挂名成员——修掉「说话人不在 cast」「被推/被抵住的人不在画内」两类串场。④ 职业化角色名走新增的 `_ROLE_EN`（30+ 词，`警察 A`→`police officer A`、`特警队`→`SWAT team`），`_en_name_map` 先查角色表再查缓存；`_zh2en_key` 盐 `n1|`→`n2|`（旧拼音烘在**整句译文**缓存里，光改人名表不生效）。⑤ `_BODY_ANCHOR_ZH` 改远端小部位优先并补 手掌/手指/拳头/掌心，`_BODY_ANCHOR_EN` 补 palm/fingers/fist——idx23「手掌包裹红笔、指节扣死笔杆」从 `upper arm only` 变 `close-up on the palm only`。⑥ `_body_detail_vars`：锚点前紧贴「X的」且 X 不在本镜 cast → 退回普通构图（陈野持刀抵住**林默**肩膀时不再拍凶手的肩）。⑦ `_PART_ANATOMY_ZH`/`_BODY_CONTACT_ZH` 补 食指/拇指/中指/无名指/小指/手背/虎口，手部动作镜不再被判成纯物件空镜。⑧ `_onpipe` 进度分段（镜头表 0→25%、新实体 25%、单镜画面 25%→95%），修掉 29%→23% 的回退。

  **资产层**：① `sanitize_asset_slots` 新增 `evidence` 参数——配饰词根（项链/手表/戒指/耳环/手链/眼镜/耳机/胸针/围巾）必须在「人物描述 + 全剧剧本」里出现过才留；现场是补全模型给林默加了 `silver pocket watch chain around neck`、陈野 `silver chain necklace`、警察B `tactical watch`，剧本一个字没提，却会出现在每一帧。② 新增 `script_service.link_sub_scenes`：分景名以母场景名结尾部分开头（`画室地面` ← `林默画室`）时，space 前置「同一间屋、室内、同墙同窗同地面」、elements 追加 `identical architecture` 并记 `_parent_scene`；修掉「画室地面出图是深夜室外工地」「画室特写出现床头灯+笔记本」。③ `assemble_scene_prompt`：era 含 modern/contemporary/urban/当代/现代/都市时补完成面约束（plastered walls / intact floor / furniture in real human scale）与四条负向（no exposed brickwork / rubble / construction debris / outdoor pavement），修掉现代画室里长出的裸露砖石柱与碎砖。

  **实测**：P24 25 镜中文残留 0、拼音残留 0、上臂误判 0；资产 4 角色 / 6 场景 / 8 道具全出（「衣领」按服装件剔除不建卡）。问题清单 `docs/p24_issue_list.md`（含 5 条挂账：牌面中文被模型截断、道具主图出现手、`one crouching` 体位噪声、「特写」被当动作译、角色年龄偏大）。

  **第二轮（资产重出 + 合成图阶段）**：⑨【P0】**重出通道绕过清洗**：`/regenerate` 直接拿 `prompt_json` 重组装，confirm 阶段剔掉的配饰又回到提示词（林默项链+戒指复现）；`api.regenerate` 现在出图前统一过 `sanitize_asset_slots(evidence)` / `link_sub_scenes` 并回写。⑩【P1】**室内被画成露天屋顶**：`modern studio` 三张分景头顶夜空+月亮+断墙；`assemble_scene_prompt` 补「封闭空间 + 完整天花板 + 镜头在室内平视」，否向词走 `negative_text`。⑪【P1】**否向词写在正向里反而画出来**：`no exposed brickwork / no rough stone masonry columns` 让画室长出粗石柱与地面石墩（与 #357 卡带同病）；新增 `style_presets.scene_negative_extra(slots)` 把室内/现代否向词集中进 `negative_text`，正向只写「要什么」并用「地面陈设正向枚举」挤掉凭空道具。⑫【P2】`assemble_scene_prompt` 的 era 判据永远拿到空串（`_take` 有副作用，第二次取已被 pop）→ 循环里留 `era_v` 副本。⑬【P0】**合成图把角色放进民国木梁房**：`_scene_env_split` 用 `txt.isascii()` 一票否决，场景描述混一个中文逗号就把整段空间词清空；改成「槽位 space+elements 优先 → 退 description」+ 逐字符去非 ASCII，并修掉分景锚句去中文名后留下的 `of the same room as,` 断句。⑭【P1】`_PLATE_CLAUSE` 补「同一个人的脸/同样身材同一套衣服」「同一间屋的建筑、墙色、窗、家具」。⑮【P1】合成图人物被颜值词减龄 → `_plate_prompt` 注入 `_age_clause_of` 年龄锚到前段。⑯【P1】**分镜通道完全不接 era**：合成图里整间现代画室冒出煤油灯、雕花木檐、蕾丝桌布；新增 `_scene_era_mod(db, shot)`，把 `scene_negative_extra` + `modern electric light fixtures` 接到合成图/首帧的正负向。实测 `p24_s9_comp_00005_.png`：现代轨道灯 + 混凝土顶 + 落地窗城市夜景，煤油灯基本清掉（残留 1 盏，已挂 K7）。

- **#362 角色衣橱（8 套服装）+ 全景优先喂全身立绘**（2026-12-23，用户两条原话：「全景优先喂全身立绘而不是胸像特写（`_outfit_ref_for` 想按版本 hash 反查，但 P23 立绘命名 `p23_view_front_00001..4.png` 没 hash，反查不到）」「像场景设计图组合一样，在角色『三视图+特写』图这边再加一组关联角色人物的 8 个服装图，用于不同场景换装」）

  **① 立绘反查**：`_outfit_ref_for` 三级重写——① 三视图生成时落 `_view_index.json`（eid→front/side/back/sheet/face，唯一精确关系，P21/P22/P23 回填 13 条）；② 旧同版 hash（兼容老项目）；③ mtime 兜底（同目录 `*view_front*.png` 取生成时间最接近且不晚于脸图的那张，20 分钟窗口）。关键判据修：`_is_single_standing` 原为 `w < 600`，而三视图单视角出图是 **640×960**，正好被自己排除——「全身立绘」这条支路在 640 档项目里从没生效过；新判据 `w <= 900 and h > w*1.1`。`_refs_for_name` 改成按景别排序（全景/远景 `[立绘, 脸]`，其余 `[脸, 立绘]`），优先吃本镜手动换装 `_outfit_choice`；`_prefer_outfit_first` 兜底换序并打日志 `[#362] 全景优先：立绘 X 提到 image_1`。

  **实测**（P23 s3 / shot 144 / 全景单人，以合成图为底图精修）：人占画高 **47% → 45%**。**没到「≤1/3」**——纯文本 + 参考图换序对 Qwen 的景别控制 ~45% 到平台期，再往下得改合成图阶段或走 previz 深度控制，别指望换序单独解决。

  **② 8 套服装（衣橱）**：不做平铺衣物图（分镜要的是「这个人穿着这套衣服」），每张是同一张脸、同一体型、同一画风、立姿正面全身、纯浅灰影棚底，可直接当首帧/合成图换装参考。`WARDROBE_ANCIENT` / `WARDROBE_MODERN` 两张 8 条词表，key 固定 `daily/battle/formal/night/sect/worn/cloak/inner`；`_era_of`（`prompt_optimizer._premodern` → 中英服装词 → `style_preset`）判时代，`_palette_of` 抽角色原设定颜色保证同色系。落 `AssetImage(kind="wardrobe")`，文件名 `p{pid}_wardrobe_{cid}_{slot:02d}`（slot 走固定 `_WARDROBE_SLOT`，**不能拿循环下标**——`keys=["night"]` 时曾把夜行衣写成 `_01` 撞名日常常服）。API `GET/POST /characters/{cid}/wardrobe`、`POST /shots/{sid}/outfit`（写本镜 `ref_overrides_json`，空串取消，复用既有手动参考通道）；`/shots/{sid}/refs` 每条角色新增 `outfits`；前端资产页角色卡「👗 服装」→ `WardrobeModal`（补齐/全部重出 + 轮询进度），分镜页参考溯源「👗 换装」缩略图行（点一套即生效，在用的一套描金边）。队列 `character_wardrobe`；端点是 `async def`（同步 `def` 里 `spawn_bg()` 抛 `no running event loop`，踩过两次）。

  **生成通道踩了三轮**：v1 Edit-2511 FP8（staged 19.5GB）在 8G 卡 **18~30 s/it**、第二张起 RAM/VRAM 换页卡死 → v2 Qwen-Image 2.1 int8 + img2img（denoise 0.6，~75s/张）虽然快，但**把立绘底子里的仙山、云雾、背后长剑整片带了过来**、衣服基本没换 → v3（采用）`_qwen_t2i` 纯文生图 + 2 张参考图，背景/构图/服装全部由文字重建。参考图顺序 `[脸裁图, 立绘]`——脸放 image_1，Qwen 对第一张权重明显更重（反过来时夜行黑衣重出直接把脸换成另一个人）。

  **负向词两条硬教训**：① **不要在负向里堆「脸」相关词**——`different face` + `face covered / veil over the face` 同时出现会让模型把脸画成**没有五官的白椭圆**（asset 3230）；现在负向只留「换人/多余人/画幅/排版」，服装问题靠正向词条解决。② **时代感必须靠负向硬压**：古代夜行衣词条写「胸前一对手工布带」，模型照样画成现代战术背带 + 钉扣皮带 + 军靴，`_era_neg("ancient")` 补 `modern tactical gear / nylon webbing / plastic buckles / combat boots / tactical vest`。另加「取消要真停」：任务置 `cancelled` 后旧协程曾继续把剩 7 套全排进 ComfyUI 队列，循环顶部加 `db.refresh(task)` 判状态即 return。

  **实测产物**：林尘（cid=55）8 套齐，单张 75~115s，合计约 13 分钟；被替换掉的 4 张次品行与文件已清。文档 `docs/wardrobe_8outfits.md`。

- **#361b 景别硬约束 + 否定从句搬移扩到首帧主通道**（2026-12-23，用户两条验收原话：「景别是合成图锁死的 ——补一张，原合成图放候选图里」「这个同款『no X 被当名词画』的病在普通首帧 T2I（`_qwen_frame`）里仍然存在，把清洗扩到主通道」）

  **① 景别**：新增 `_plate_size_clause(shot)`，按 `shot_size` 四档给正向句 + 附加 neg（全景写死 `extreme long shot / camera pulled far back / figure about one quarter of frame height / stands in lower third`，neg 压 `close-up / portrait / figure filling the frame / cropped legs / medium shot / upper body only`）；`_plate_prompt` 改成头尾双钉（第 3 段 + 尾部各钉一次）。**旧合成图不丢**：覆盖 `composite_path` 前把旧路径以 `kind:"plate"` 插进候选，`select-candidate` 命中 plate 时换的是底图不是首帧，且新旧互换。

  **实测**（P23 s3 / shot 144 / 全景单人）：71% → 62%（只钉尾）→ **49%（头尾双钉，采用）** → 53% 且云海回涌（弃）。**纯文本对 Qwen 的景别控制在 ~50% 到平台期**，压不到「≤1/3」；剩余拉力来自 `image_1` 那张胸像特写，下一步要么改喂全身立绘、要么走 previz 深度控制。以 00004 为底图精修出的新首帧 `p23_s3_first_00012_.png`：人占高 47%、废墟干净、剑在手、墨袍正确。

  **② 清洗**：`_strip_negations`（只删）升级为 `_split_negations(text, people_present) -> (净正文, 否定词列表)`——删掉会连真判据一起丢（`no sea of clouds / no moon / not anime cel shading`），所以改成搬进 neg。四处接入：`_qwen_frame`（主通道，用户点名）、`_qwen_multi_compose`（双人单人图）、`_qwen_plate_refine`、`_plate_prompt`。

  **新踩的坑**：s5 的卡是人物特写，提示词里却带 `no person in frame`（空镜守卫误伤）。留着→画出多余的人；搬进 neg→把主角一起否掉。两头都不能去，只能**丢弃**（`people_present=True` + `_NEG_PEOPLE_RE` 命中即丢，日志 `[#361] 丢弃误伤从句`）。实跑验证：s5 搬走 14 条（`no moon / no extra limbs / ...`）、s3 搬走 14 条，全是真否定，无正向要求被误搬。

  **顺带定位（未修）**：s5 首帧仍是**白袍**，根因不是串味也不是清洗——该镜提示词里**一条服装描述都没有**（只有 `blinding white light`），服装全靠参考图，于是模型按"白光"先验给了白袍。特写镜需要补服装锚（`wearing the same ink-black layered hanfu as image_1`），待定后另案。
- **#361 新增「合成图」阶段：资产 → 合成图 → 首帧 → 视频**（2026-12-23，用户口径「资产后、分镜生视频前，增加一步图生图，将角色资产、场景资产、道具资产，根据分镜需求先结合生图」）

  **定位**：原首帧是"一轮 Qwen 文生图 + 三类资产当参考图"，参考图只是条件，构图/站位/道具全靠提示词一次到位；错了没有中间态可审，只能整张重掷，且每版站位都不一样。现在拆两级：① **合成图**（`shots.composite_path`）把角色脸锁/立绘 + 场景锚图 + 道具主图一起喂，先出"这个人站在这个场景里、手里拿着这个道具"的基准图，落库可看可重跑；② **首帧**以合成图为 init 做 img2img（denoise 0.32），只补细节/修手/统一画风，构图被锁住。

  **落地**：`db.Shot.composite_path` + `_migrate()`；`shot_service` 新增 `_PLATE_CLAUSE/_PLATE_NEG/_plate_names/_plate_refs/_plate_prompt/_qwen_plate_refine/compose_shot_plate/generate_shot_plate/batch_shot_plates`，`_gen_frame` 末尾插精修钩子（`frame_type=="first"` + 有合成图 + 文件在 + `params.plate_refine` 未关 + 角色数 ≤1）；`api` 新增 `POST /shots/{sid}/plate`、`POST /episodes/{eid}/batch-plates` 与派发表两条；`queue._GPU_TYPES` 与 `_EXCLUSIVE_TASK_TYPES` 补 `shot_plate`/`batch_plates`；`full_pipeline` 在首帧前插合成图步（只对缺首帧且 ≤1 角色的镜，失败不阻塞、首帧自动退回纯文生图）；前端分镜页加「🧩 合成图」单镜按钮与「🧩 补合成图」批量按钮。参考图顺序固定 **角色 → 场景 → 道具**（`_look_tokens` 写死 "the same … as image_1 and image_2"），上限 4 张。双人镜不进精修（继续走 `_qwen_multi_compose`），批量也跳过，免得白烧 40s/镜。

  **踩坑（大）**：第一版合成图在荒野废墟两侧长出**整套货架 + 柜台 + 成排商品**。不是参考图串味，是镜头卡提示词自带的补丁句 `no shop shelves, no product displays, no store counter` —— Qwen 只认名词不认否定，`no shop shelves` 进去、`shop shelves` 出来（同一镜旧首帧 `p23_s3_first_00006` 的桌椅门楼是同一个病）。新增 `_strip_negations()`：在合成图与合成图精修两条路上，先把正向文本里 `no/not/never/without/avoid/excluding` 开头的逗号从句整段删掉，否定交给 neg 文本（`_PLATE_NEG` 补 `shop shelves / store shelves / product display / shop counter / market stall / furniture in the foreground`）；`_PLATE_CLAUSE` 改纯正向描述，不再写 `no collage, no text`。

  **实测（P23 ep11 s3 / shot 144 / 单角色全景）**：合成图 40s（Qwen img_qwen_image，1344 档），首帧精修后与合成图构图完全一致，剑在手里、废墟干净、火盆与手部细节由精修补上；批量任务 2398 可入队可取消；`composite_path` 为空的镜仍走原纯文生图（向后兼容）。**已知限制**：景别靠提示词，合成图给"人偏大"的构图会原样被精修继承，要改景别得先改合成图；P23 项目风格锁（2D 动画）与镜头卡自带的 semi-realistic 打架，QC 判 `style` 不一致，属项目级冲突另案处理。

  **文档**：`docs/shot_plate_stage.md`。

- **#359f–#359i 部位特写/性别漂移/云海三处（同轮续修，2026-12-23）**：首帧第 7 批逐张看片后发现三类"提示词自己打架"的缺陷。

  **f 部位特写把两个人一起塞进"只有手"的画面**：s2 的卡是「墨瞳的利爪扣住林尘的手腕」（特写），组装时先按 `_grip` 走了"一只攥紧的拳头"，还把 `only two people in frame, male 20s at left, fanged serpent at right, clear gaps between them` 与轴线句一起注进去——两句互相抵消，出图是**画面正中一只占 45% 的巨拳 + 两个被裁掉半身的人**。三处同修：①`_wrist_grab` 动词表补 `扣/钳/箍/锁/擒/扼/拽`（剧本写"扣住"，旧表只有攥/抓/握/掐，于是掉进了单拳分支）；②手腕档的构图从 "the two hands fill the frame" 改成"抓着的那只占约四分之一、两条前臂与袖口从画缘对向入画"；③部位特写判定 `_part_shot_vars` 的每个分支都带 `part_only`，`characters`/`layout` 两个槽在**组装前**（不是组装后）就判出来并置空——旧的写法是 `_pv` 算完才塞 flag，那时槽已经拼好了，实测 s2 仍带着 `only two people ... at right`。

  **g 非人角色的性别跨镜漂移**：墨瞳在 s1 是女形、s2 是男形（胸腹肌肉 + 腰布）。根因是三级丢失：剧本全篇没叫她"她/女"，`_HUMAN_WORDS` 又会把 female/male 从 identity 剃掉（为了压 succubus），站位 tag 只取 looks 前两词（`fanged serpent`）。口径：**形态可以非人，性别必须恒定**——`_nonhuman_slots_fix` 末尾在剥离之后补一条性别锚，剧本明写雌/母/女或雄/公时以剧本为准，否则取资产板已确立的默认；`_multi_layout_hint._tag` 的取词优先级提到"性别词 > 物种词 > 前两实词"。

  **i 同一场戏的天空不连续**：s1 是夜雨泥地，s2 变成云海 + 明月 + 远山。仙侠风格锁里早就剔了 `sea of clouds`（"不说"），但模型按题材先验自己补上了。新增 `_sky_guard(prompt, scene_text, int_ext)`：**废墟/荒野/山道/村镇**这类近地外景补 `no sea of clouds, no floating peaks in the distance, no misty mountain ridges`，把天空压回夜色。

  **验证**：25 镜提示词重组装后，s2 = `close-up on two hands, one gripping the other's wrist ... 双手只占四分之一 + 两前臂对向入画`，`only two people`/`at left`/`at right` 全部消失；服务重启后批次 task 2387 从 s1 起重跑（新代码 + 新提示词）。

- **#359 冒烟第 23 轮（玄幻仙侠）：从"能出图"往"能看"修 15 类缺陷**（2026-12-23）：新开「冒烟P23-玄幻仙侠」写 1037 字 9 场 25 镜 91 s，跑到首帧逐张看片，把每一处"看着不对"都追到代码里的判定/组装点。共 12 类已修并复验、3 类挂账（见 `docs/p23_issue_list.md`）。

  **① 剧本太短，拆解丢叙事**：`script_service` 的格式约束加字数硬下限（650/600 字、场景 ≥5、必须有对白），首调用后 <560 字自动再要一版取更长者（实测 529 → 1037 字）。`shot_pipeline` 上两道闸——`covers` 账（动作行全局编号〔n〕、`_cover_gaps()` 找无人认领行、`_sort_by_cover()` 插回叙事位置）+ 内容对账（`_beat_tokens()` 2 字词元比对，虚报 covers 即判"事实未拍"，`_fallback_shots()` 零 LLM 造镜）。漏拍账落 `prop_notes.uncovered_beats`。

  **② 非人角色被"人形化"，且被否定式描述喂出衣服**：`_NONHUMAN_FORMS` 判定改为按标点切小句、形态词紧跟介词（从/被/向/朝/对…）时跳过；新增确定性收口 `_nonhuman_slots_fix()`（本地 4B 怎么劝都不肯丢 `succubus`）——按判定把人称词从 identity/appearance/face 剃掉、物种锚词置前、人形站姿换掉、人形衣物删除。`_NONHUMAN_EN` 整表改写为**纯肯定式**：原来写 `no limbs` / `not humanoid` / `no clothing`，等于把 limbs/humanoid/clothing 三个概念直接喂给模型，于是"鳞尾蛇妖"反复穿白衣。实测墨瞳 → 带鳞、长尾、毒牙、无衣的爬行类妖物。

  **③ 角色卡赤脚 / 同一角色两张脸 / 外观冻住**：`_slot_footwear_fix()`（剧本明写赤脚才保留，否则补 `dark cloth boots`）；`api.confirm_candidates` 加 `_alias_map()` 别名归并并改写全项目 `Shot.characters_json`（「少将」与「镇魔司少将」不再各建一行）；`shot_service.backfill_char_looks()` 去掉"缺人才重算"的门槛，改为每次按当前资产重算，并在 `generate_shot_frame` 出图前调用 —— 否则资产改了，首帧照旧外观出。

  **④ 场景：户外长家具、军帐没有墙**：`design_board._is_interior()` 判内/外景；外景改写 `unoccupied open-air location ... no indoor furniture, no bookshelves, no armchairs`；零售专用两句（`signage and shelf labels` / `flat color blocks for shelves`）改为仅当场景是店/市/货架时注入。`style_presets.env_scrub(text, interior)` 剔服装词与"云海"，内景再剔远山/仙宫词并追加 `fully enclosed by walls and a roof, the sky is not visible`。`real_scale.scene_clause(..., interior=False)` 给露天参照（石块 0.4–0.6 m / 断墙 2–3 m / 成人 1.7 m）。实测场景 17 从"废墟里长书架圈椅"变干净夜色废墟，场景 18 从"四面通透见云海"变封闭穹庐。

  **⑤ 接地比例句把店面写死进所有镜**：`prompt_optimizer` 新增 `_TAIL_V5`（`the head stays below the top of any counter, table or rock ... the surrounding environment dominates the frame`），`GROUNDED_TAIL_V4/GROUNDED_BODY_V4` 保留进迁移表（旧串能整体认领、升级而不是叠字），`GROUNDED_BODY = GROUNDED_HEAD + _TAIL_V5`；`_SIZE_ANCHOR["全景"]` 改 `{fill}` 占位 + `_frame_fill_clause(ctx)` / `_floor_word(ctx)` 按场景给词，`_framing_angle_short(size, angle, ctx)` 全链路补 `ctx`。用户对"人 vs 家具/建筑比例"的敏感（"人比收银台还长""坐地上比收银台高"）从此是构图关系而不是一个可四舍五入的数：**不到三分之一 + 环境主导画面**。

  **⑥ 画风跑偏日式二次元**：`SHOT_STYLE_SHORT["xianxia"]` 补 `thick painterly brushwork, semi-realistic proportions, painted shadows, not anime cel shading, not flat colors`（首帧原来出成赛璐璐平涂，与厚涂资产板断裂）。

  **踩坑**：常量定义顺序——`GROUNDED_TAIL_V4 = GROUNDED_BODY_V4 + GROUNDED_FURNITURE` 被写在 `GROUNDED_FURNITURE` 之前，`py_compile` 单文件通过、一 import 就 `NameError`，整个后端起不来。教训：**单文件 py_compile 绿 ≠ import 链绿**，改完必须 `python -c "from app.services import script_service"` 实测。

  **验证**：25 镜提示词重组装后 `store` 只剩 `no store counter` 一类否定残句；服务重启正常；首帧 task 2387 按终版提示词全量重出。

- **#358 漫剧专家团队（14 角色 / 7 段门禁 / 合规口径落成代码）**（2026-12-23 凌晨）：用户要求"按 S 级头部标准加一支专家团队"，点名 11 个角色并授权补足。落法沿用 `director_skills.py` 的老范式——**方法论数据块 + 纯函数 + 不碰数据库**，避免又造一堆只写在文档里的头衔。

  **① 名册：11 个点名角色 + 补 3 个**：`backend/app/services/manhua_team.py` 里每个角色写 `mission / owns（交付物）/ rules（硬约束）/ checklist（验收）/ kpi / reports`。补的三个都有明确缺口理由：`合规审校官`（广电把"总编辑内容负责制"压给播出侧，制作侧必须有对位的人）、`成片质检员`（比例/手部/人数这类缺陷目前散在 frame_qc 里，没有"谁签字"）、`角色资产管家`（跨镜一致性是本程序最大返工源）。

  **② 7 段门禁**：剧本→资产→分镜→视频→配音→成片→上线，每段写 `owner + support + 出口判据 + 失败代价`。用意是把"先审后播"前移：资产错=全集重出、分镜错只废首帧、视频错只废单镜，**越早拦越便宜**。

  **③ 合规不是口号，是可执行条款**：`_COMPLIANCE` 11 条逐条带条号——《微短剧发展管理办法》（广电总局令第 16 号，2026-09-01 施行）第 5/12–14/17/25/26/27/28/31 条、《2025-02-05 通知》三类分层额度与片头号段格式（`网微剧审字`/`网微剧备字`/`平台简称+网微剧备字`）、`T/CEAP 1—2025` 的 15 min / 15 s / 9:16 / 5500 kbps，以及平台《漫剧内容创作建议》的 3 秒钩子与单句 15 字口径。`classify()` 按额度+特殊题材+首页主推给一类/二类/三类，并回 `license / pre / label / review / reasons`。

  **④ 文本门禁 `check_text()`**：显性红线词给类别+行号+改法，超 15 字句单列，结论 `block/warn/pass`；**刻意不列涉政词表**——涉政涉军涉外涉国安涉民族宗教涉司法公安一律转人工 + 一类协审，关键词既不可靠也不合适。接口 `POST /api/team/check-text`，技能总览页可直接贴台词跑。

  **⑤ 接进生成链路**：`script_service` 生成剧本时 system 末尾追加 `compliance_block()`（第 25/26 条 + 台词 ≤15 字），只加"不许写什么"，不加题材偏好。前端在 `SkillsPage` 新增 `ManhuaTeam` 组件（角色卡/门禁/条款/门禁输入框/S 级指标/交接协议），数据走 `GET /api/skills` 的 `team` 字段，单文件 8k 行只加一个组件、不动既有逻辑。

  **验证**：`_t358_unit.py` 83 条全绿（名册完整/点名角色逐一在册/阶段 owner 在册/定级四条分界/红线命中与干净文本/长句抓取/涉政词表为空/S 级指标与字幕声音镜头常量/11 条条款来源齐全）；`npm run build` 通过（1.11 MB，含新字符串）；重启后 `/api/team` 返回 14 角色 7 阶段 11 条款，`/api/team/classify` 对「12 万 + 司法题材」判一类并回发行许可证，`/api/team/check-text` 对「割腕」判 block。文档 `docs/manhua_team.md`。

- **#357 冒烟第四轮：载体类被当纸写字 / 服装被裁光 / 道具漏件（2026-12-22 深夜）**：13 镜首帧按新提示词重出一遍，逐张看片后确认"卡带贴纸印着「卡带」""阿俊仍是西装""s3 的收录机画成 CRT 电视"三个现象各有独立根因，全部从判定/组装层修，并在重出后复验。

  **① 载体类实物被当成"带字纸"**：`text_prop.looks_textual()` 只看描述里的英文词，`white paper label` 里的 `label` 就把「卡带」判成文字道具，`api.py` 随后"没牌面文字就用道具名兜底"，把 `text_content` 填成「卡带」——模型照字面把道具名印在卡带贴纸上，s1 里甚至变成阿珊手里一张印「卡带」+表格的白纸牌（QC：`prop_scale`，占身高 50%）。修法是三层：`TEXT_PROP_EXCLUDE` 扩了 30 余个载体/服饰/日用品词；`looks_textual()` 开头加"名字本身是实物 → 直接判否"（名字同时含「纸/单/票/簿/册/证」不触发，避免误伤真纸面）；`TEXT_PROP_WORDS` 补 `纸片/纸条/字条/便条/纸页/纸笺/信纸`，让"泛黄纸片"这类只有材质没有用途的纸仍然必须写字。

  **② 修判定 ≠ 回滚脏数据**（本轮最容易漏的一条）：`prompt_json` 里早就躺着 `text_content="卡带"` 和一份 `paper_spec`（标题「卡带」、表格行「道具｜卡带」），改判定不会清它，重出时 `surface_text` 取显式槽位，卡带贴纸上照样印字——实测 task 2334 出的新主图仍然写着「卡带」。新增 `text_prop.strip_carrier_text()`：名字不是带字纸时，剔掉"等于道具名的 text_content"与"title 等于道具名的 paper_spec"，并挂在 `/api/regenerate` 的 prop 分支上（出图入口清一次并写回）。实测 task 2335 出的卡带主图贴纸已完全留白。

  **③ 多人镜的服装被裁到一丝不剩**：`_char_short()` 在 budget<22 时按 `head, hair, marks, clothing` 拼装再整体裁剪，衣服排最后 → 双人镜（budget=12）里服装**永远**被裁掉，函数自己的 docstring 却写着"服装优先"。顺序改为 `head, clothing, marks, hair`；同时新增 `_costume_short()`：只取第一个逗号段，把 `X uniform: Y blazer over Z` 重组成 `<颜色> school <garment>`，去掉与颜色词重复的尾部词，按词边界裁剪、绝不插逗号。实测阿俊那条长槽 → `dark navy school blazer`，阿珊 → `white button-down shirt`。顺手修 `_head_shot_clothes()` 的分隔正则（旧 `\s*-\s*|\s*,\s*` 把 `white button-down shirt` 切成了 `white button, down shirt`）。

  **④ 道具漏件 → 模型自己发明一台机器**：s3 卡写「拇指食指捏住卡带边缘，推进双卡收录机卡座」，而 `props_json` 只声明了「卡带」——收录机没进参考图，出图是一台银灰 CRT 电视。根因是只有 `props_json` **为空**时才走 `_match_prop_names` 兜底，非空就完全信任镜头卡。改为并集：`_shot_props_for()` = 声明 ∪ 动作原文强命中（点名的排前，其余不丢），组装后把并集**落库**（`shot_service` 按 `props_json` 取参考图，只写进提示词等于没给参考）。并集又把老坑翻了出来——「卡带」与「双卡收录机」的 subject 都带 cassette，s2（只是捏着卡带）也会被注进一台机器，于是同步收紧了指纹提取：括号内容不算本体、附加短语按**最早**出现的位置截断、取本体全部名词而不是尾部 3 个、跨道具共有的词（df>1）不算判别依据、`recorder↔deck` 做一格近义互认。实测 s1/s3/s4 命中收录机、s2 不命中（s4 的镜头卡本身漏了收录机，按动作"悬在播放键上方"由数据侧补齐）。

  **⑤ 空镜道具特写被误判"手型异常"**：s11 是纯物件特写（画面里一个人都没有），VL 对"这台机器一只手拿得住吗"必然答 no，`_bad_shape` 于是连判两版"外形畸形"。`hand_ok` 只在画面里有人时才有判别力，判据加上 `seen_people != 0`。

  **⑥ 单人镜凭空多出第三人**：s5（阿俊一人在店里）出图时柜台后站着一个戴耳机的陌生男生。`_nchar_all > 1` 早有"第三人/人群"负向词，**单人镜一条都没有**，补上 `second person, background person, passerby, stranger, silhouette of another person, shop assistant, duplicate figure, crowd, two people`。

  **验证**：`_t357b_unit.py` 10 条全绿（指纹不吃括号/早断句/纯卡带镜不注收录机/recorder→deck 同义/并集不丢声明/无命中保持原样/载体清字/真纸面不清）；`_t357_unit.py` 31 条、`_t356` 39 条、`_t355` 49 条回归全绿。卡带主图重出后贴纸留白；13 镜重出后阿俊 7 镜全部 `dark navy school blazer`、`white button, down shirt` 归零。

- **#356 冒烟第三轮：串项目的纸面文案 / 服装槽位放羊 / 道具异写不归一（2026-12-22 同日续）**：接着 #355-b 往下看片，这一轮抓到的都不是"某一镜画坏了"，而是**跨镜、跨项目复用的模板缝**，所以四条都从源头改。

  **① 便条纸面在没文本时塞的是别的剧集的情节**（最严重）：`design_board._paper_content_spec_raw()` 的 `note` 分支，在拆解层没给 `text_content` 时写死了一组样例文案——「事由：三年前那趟车 / 日期：11 月 30 日 / 落款：别回头」，那是 P9 末班公交的故事。结果 P22 港风歌曲项目的「泛黄纸片」主图、甚至连「双卡收录机」「吉他背带」底下那张衬纸都印着这段字，s10 纸面特写里还出现了"断章的夏天"（把剧集名「雨夜与断章」串成了歌名）。口径改为：**没有拆解文本就留白**（`blank=True`、`rows=[]`），宁可是张干净纸，也不许编另一部戏的内容；名单/车票/报告三种纸型同样把写死的人名（陈默/林月/周启明/张宁）、线路（47 路）、日期全部换成占位，只保留表单骨架。P22 的纸片改由数据侧给真文本：`text_content = "迟来的夏天 / 1997 年 8 月 30 日 / — 阿俊"`，重算后 s5/s6/s8/s10 四镜的 `image_prompt` 都能看到「迟来的夏天」。

  **② 角色没有服装槽位时=把衣服交给模型**：阿俊 `description` 只有 `male, 17, music student`，槽位 `clothing` 是 `grey school blazer, dark blue pleated trousers, sneakers`——"灰色西装外套 + 西裤"被底模按商务西装理解，再加一条深色领带，**17 岁校服少年长成 27 岁中介**；三视图一定稿，13 个镜头全跟着错。新增 `_ensure_costume()`：① 有 `clothing/outfit/wardrobe` 就用；② 否则从 description 找服装词；③ 都没有就按「年龄档 × 身份词」给一套克制的年代日常装（学生→校服、青少年→白衬衫+深色长裤+帆布鞋、成年→衬衫+裙/裤）；`age < 20` 再补 `teenage build / youthful unlined face / no stubble`，并新增 `_teen_neg_extra()` 把 `business suit, blazer, necktie, waistcoat, middle-aged face, stubble` 写进负向。校服类描述额外兜一层：出现 blazer/uniform 但没写内搭，就补 `plain white shirt underneath` + `no necktie`。P22 侧同步把阿俊槽位改成深蓝校服（白衬衫、无领带）+ 少年脸锚。

  **③ 道具同名异写不归一 → 同一台机器跨镜三种形状**：库里的道具叫「双卡收录机」，s11 的 `props_json` 写的是「收录机」，`by_name` 精确匹配直接落空——这一镜既拿不到道具参考图、也拿不到外观描述，模型只能重新发明：s3 银白卧式机 / s11 绿黄机 / s13 电子秤状白盒。两处修：新增 `shot_service._find_prop()`（精确 → 别名表 → 包含关系，长名优先）替换 `by_name.get()` 的单点查询；`reassemble_episode_prompts()` 开头加**道具名归一扫描**，把镜头卡里的 props 一次性改写成库内主名（重算后 s5–s13 全部落到「双卡收录机」）。`prop_lexicon` 同时补了年代实物词条（双卡收录机/卡带/黑胶唱片/吉他背带/泛黄纸片）与别名（收录机、录音机→双卡收录机；磁带、录音带→卡带；唱片、黑胶→黑胶唱片；便条、字条、纸片→泛黄纸片），道具晋升时把外观一起写进 `description`（原来只有"全片出现 N 次"这句元数据）。

  **④ 单人镜里凭空多出第三人**：s7（阿俊肩部特写）出现一只陌生女性的手搭在肩上，s13 右下角多出一条别人的牛仔裤大腿。`negative_lib.KIND` 新增 `"solo"`（`second person / another person / additional figure / unrelated person / disembodied arm / hand from off-screen / third leg / extra torso`），`_neg_add_kind()` 在"单人镜且非纯物件"时统一追加。

  **⑤ 1997 香港的招牌写成了简体**：s6/s10 背景霓虹是"音像器材""综艺录像带"（简体）。`hk_retro` 的 `style_lock` 补一句 `any visible signage in traditional Chinese characters`——只锁文字体系，不锁内容。

  **验证**：`_t356_unit.py` 39 条全绿（纸面留白/不串名人名/校服判定/青少年负向/别名归一/`_find_prop` 六种匹配）；#355 的 49 条、#354 的 41 条、#353 的 25 条、#352 的 22 条回归全绿。P22 s12/s13 两条视频在批处理里补齐（`batch_videos` 2309：成功 8 失败 0，全片 13/13 有片）。

  **踩到的坑（本轮新增）**：重投资产时撞上"整栈被外部重启"——8766 与 8188 同时在 20:12:54 重启，服务启动会把 running 任务标成 `interrupted`，于是 2310–2313 四条资产任务全废、ComfyUI 还得重新加载模型（约 2 分钟才重新监听 8188）。经验：**批处理刚跑完不要立刻投新任务**，先确认 8188 在听、且队列里没有 `running`，再投；同目标重复投会被"已合并"（2319 → 2314）而不是报错。

- **#355-b 首帧收口：局部特写模板 + QC 四处误杀 + 纸面文字漏注入（2026-12-22 同日续）**：接着 ⑦ 往下走，把 P22 13 镜首帧从"10 pass / 3 fail"推到 13 镜全 pass，顺手挖出 5 个真缺陷。

  **① 局部特写模板长期空转**：`_body_detail_vars()`（背带勒肩这类"物件贴身的部位特写"）与 `_part_shot_vars()` 都拿 `slots_en["shot_size"]`（英文 "close-up…"）去比中文 "特写"，永远不成立——s7 因此一路走通用模板，出成"阿俊伸手冲镜头、五指糊成一片"。两处组装点（拆解 ~L7290 / rebuild ~L8060）统一改传中文景别 `_sz_cn` / `r.shot_size`。

  **② "部位占满画面"会把衣服一起脱掉**：模板原句 `the {part} occupies the greater part of the frame` 让模型把肩拍成裸肩（灰校服西装 → 黑背心 → 裸肩，连改两版）。改成 `the frame is tight on the {part} while the collar and the garment edge stay visible`，并新增 `_outfit_of(looks)`——从 `char_looks` 里只抽衣物分段（blazer/trousers/sneakers…）写进 prompt（`wardrobe: grey school blazer, dark blue pleated trousers, sneakers`）。只靠参考图锁服装不够：第三版被画成蓝衬衫，QC 判 identity fail。

  **③ 允许"一只手压在道具上"**：s7 的动作是"背带勒肩 + 指腹磨出红痕"，两个部位。原 suffix 写死 `no extra hands`，模型干脆不画手；改成"明确只允许那一只手（掌+指尖），其余手不许出现"。

  **④ QC 四处误杀（都是判据侧的真 bug）**：
  - `prop_scale` 对**穿戴类**误判：背带/腰带/围巾本来就不是"一只手拿得住"的东西，斜挎还天然横跨半个躯干。`character_bible` 新增 `_WEARABLE_WORDS` + `is_wearable()`；命中时 `hand_ok` 不参与、`covered` 只认"整个上身/全身"，上限放到 0.95。一张完全正确的"背带压肩特写"曾因此被判 58 分死掉（连两版复现）。
  - `hand_ok` 单独不足以定死：s1 是全景，卡带占身高 5%（远在上限内），VL 仍答 `hand_ok=false`（它看到的是货架上排着的卡带）。新增 `_ratio_ok`——量化占高已经证明拿得住时，`hand_ok` 不再单独判 fail。修前 s1 被判 64 fail。
  - `_prop_hit` 中英不通：VL 报 `brown leather strap`，期望名是中文"吉他背带"，汉字重合为 0 → 判"道具没入画"。新增 `_PROP_EN_WORDS`（17 组中英别名）+ 中文同义组（"吉他背带" ≈ "肩带"）。
  - `q5.item` 兜底：Q2（道具列表）会整题空答（`raw_q4=null`），而 Q5 明确报出 `item="肩带"`。列表取不到时用 Q5 的 item 补一条，否则正确的图被反复判缺件。

  **⑤ 纸面文字只挂在"纯物件纸类特写"分支**：s6（阿俊举着泛黄纸片，近景）的提示词里只有 `a single sheet of aged yellowed paper`，一个字都没指定，模型自由发挥成 **"陈默：磁带已备好，地址在…"**——"陈默"这个人在 P22 剧本里根本不存在，而 QC 只校验"有字/字像中文"，一路 82 分 pass。真因：`paper_spec`/`text_content` 只在纯物件特写那条路用，凡有人的镜全漏。新增 `_paper_text_seg(prop_names, props_db)`，在拆解组装与 rebuild 两条路径的 `image_prompt` 落定后统一追加 `the paper reads "断章的夏天" written in neat handwriting, only these words, no other writing anywhere on it`。重出后纸面即正确。

  **实测数据**：s7 第 6 版 `p22_s7_first_00014_.png` → **pass 82**（灰西装 + 深蓝长裤 + 背带压肩 + 肩上红痕 + 一只手扶在背上 + 脸出画 + 背景唱片行）；整集 13 镜重判：s1 82 / s2 94 / s3 94 / s4 94 / s5 82 / s6 待重出 / s7 82 / s8 94 / s9 94 / s10 94 / s11 100 / s12 82 / s13 94。`_t355_unit.py` 49 条仍全绿。

  **已知未解**：s6 第二版纸面字对了，但人物头出画（镜头卡要"举纸给对面看"，画面只到胸口），QC 判 content fail；s12 阿俊手里那把吉他的琴体被手挡掉一半，看着像断琴——两处记进 issue_list，不阻塞出片。

- **#355 歌曲题材冒烟（P22）：把「用户给的设定」当设定，而不是当灵感（2026-12-22）**：用户要求"新跑冒烟测试，以歌曲为题材"。新建 P22《最后一盘磁带》（1997 深水埗·永声唱片行·一盘没送出去的磁带，hk_retro / niandai / 16:9），跑一遍全链路，四类缺陷当场修掉。

  **① 大纲把设定全换了（最严重）**：创意里写的是「1997 唱片行 / 老板娘阿珊 38 岁 / 少年阿俊 17 岁 / 一盘磁带 / 双卡收录机」，大纲产出却是「林晚 + 阿哲 + 旧木箱 + 日记本」的悬疑怪谈——人名、核心道具、年代、情绪基调全被改写。真因两条：`golden.match_template` 只认 5 套爽剧关键词（年代/音乐一个都不命中 → 回落成"按题材择优"的爽剧菜单），而 `outline_rules()` 是全局硬约束（"耳光/血人抬头笑/DNA 报告"），年代文艺向必然被拉成爽剧。修法：`golden_structure.GENRE_TEMPLATES` 增补第 6 套「年代·怀旧（物件与时间式）」（核心=等与认出，钩子=手悬在播放键上，drift=时代器物/色温/克制表演），`match_template` 加年代/唱片/磁带/老歌/结业/1990 等关键词；`outline_rules(restrained=True)` 给一版「克制式钩子」约束（停在一个没做完的动作上，禁止耳光/血人/绝症/黑帮）；`generate_outline` 的 system 加「设定守恒（最高优先级，违反即废稿）」——人名/年龄/物件名/年代/地点逐字沿用、不得新增主要人物、不得篡改结局与基调；同时把创意原文提到 prompt 最前面并标注「设定基线」。修完重跑，人名道具年代全保住，钩子变成"手指悬在播放键上方"。

  **② 题材键直接进了中文提示词**：「题材/风格：niandai」——模型读不懂。改成 `GENRE_LABELS` 映射的「年代逆袭（niandai）」。

  **③ 人物小传不落库 → 年龄漂移**：`characters_brief` 以前只回给前端，写剧本时模型看不到年龄，实测把「38 岁老板娘」写成「阿珊（50 岁）佝偻着背、呼吸急促、眼神死死盯着」，下游角色资产（年龄→皮肤皱纹）与 `frame_qc` 的 cast_age 会一路继承这个错。修法三件：大纲落库时把人物表写进 `Episode.outline` 末尾（`【人物表】阿珊（38 岁…） / 阿俊（17 岁…）`）；`write_episode_script` 把人物表前置成"年龄/身份/服装以这里为准"；新增 `_cast_ages()` / `_age_repair()` 做**确定性纠偏**——剧本里「名字（N 岁）」与人物表对不上直接改回，返回 `age_fixed` 计数。

  **④ 剧本写成了「场号 1-1 …」→ 拆解 0 场**：`_SCRIPT_RULES` 要求 `1-1 场景名[内][夜]`，模型多写「场号」两个字，`_SCENE_RE` / `_SCENE_RE_LOOSE` 双双重放，`scenes_found=0`，拆解拿不到场就等于整集 0 镜。修法：两个正则都容忍 `场号|场次|场景|第` 前缀（不参与分组），提示词补一句"不要写「场号」「场景」这些字"。实测 `场号 1-1 永声唱片行 [内][夜]` 能正常解析。

  **⑤ 「收录机」被当成一个角色**：候选角色里出现「收录机（剧本新角色）」，而道具候选里写的是「双卡收录机」——`_demote_props_from_cast` 只按"名字精确命中道具候选"判定，名字对不上就漏过去。后果：按人物设计图渲染出一台机器、白占一个配音音色、首帧还给它做脸锁。修法：新增 `_nonhuman_name()`（器物/载体词尾表：机/器/柜/桌/椅/门/窗/灯/车/伞/箱/盒/簿/册/纸/照片/票/钟/表/镜/刀/枪/绳/带/袋/瓶/杯/碟/盘/磁带/卡带/唱片…），名字本身是器物就直接降级成道具；实测 收录机/双卡收录机/死亡登记簿 = True，阿珊/灰人 = False（不误杀真人名）。重跑拆解后 `prop_notes.cast_prop_demoted = ["s11·收录机"]`，角色表干净只剩阿珊/阿俊。

  **⑥ 顺带发现的队列坑（未修，已记录）**：一个在 ComfyUI 侧挂死的 prompt（#354 那次扁平 ref_images 的图，过了校验、执行时炸）会一直留在 `queue_running`，把 `_heavy_lock` 占住，后面所有任务（包括纯文本大纲）都在"排队中：前面还有 1 条在等 GPU"。本次是用 `POST /tasks/2274/cancel` + ComfyUI `/interrupt` 人工清掉的。stall 阈值默认 45 分钟（`video_stall_minutes`），意味着一条坏图最长能堵 45 分钟——后面要加"零进度超时"分级。

  **⑦ 已验证跑通的部分**：P22 出到 13 镜 / 1 场 / 2 角色 / 4 道具（双卡收录机、卡带、吉他背带、泛黄纸片），资产 7 张全出（角色 21:9 三视图 + 场景板 + 道具板），场景主图（雨窗霓虹 + 老货架 + 黑胶）年代感对得上。r2v 真跑也在此轮收尾：任务 2275（P21 s17，带 `video_refs:true`）**done，124 帧**，`p21_s17_video_00002__lc.mp4` 落盘——说明嵌套 `ref_images` 的写法在生产路径上可用。

- **#354 复刻导演台 ①：自建 r2v 多参考 + H3 区间重拍（2026-12-22）**：用户决策"复刻导演台能力；先做 ① 只接 r2v + Retake"，明确**不装**第三方 `ComfyUI_MiniMaxH3_Director`，用本机已有的官方节点自建等价链路。

  **① r2v（参考素材生视频）**：新增 `backend/workflows/video_h3_r2v.json`（官方 `MiniMaxH3ReferenceToVideo`，UNET/CLIP/双 VAE 与 i2v 同源，`SamplerCustomAdvanced` + `res_multistep` + `simple/25`）。工作流里**不预置 LoadImage**——占位文件名过不了 COMBO 校验，改成运行时按需注入。

  **⚠ 第一个真坑（实测抓到的）**：autogrow 输入在 API 里必须是**嵌套 dict** `"ref_images": {"ref_image_0": [节点, 0]}`。写成扁平 `"ref_image_0": [...]` **能过图校验**（动态路径认它），但真正执行时变成 `MiniMaxH3ReferenceToVideo.execute() got an unexpected keyword argument 'ref_image_0'`——**校验过了、跑起来才炸**。所以"摘掉 SaveVideo 只做图校验、看 `Prompt has no outputs`"这个探针**只能证明键名不报未知输入，证明不了它能执行**；必须真跑一条才算验证。踩在 s17 上（任务 2274），修完重投（2275）正常进入采样。

  **② 谁来准备参考图**：新增 `backend/app/services/video_refs.py`。顺序即 `<Picture N>` 编号：**本镜首帧 → 出场角色三视图（无则脸锁图）→ 场景主图**，封顶 8 张。首帧排第一是因为 r2v 没有 first_frame 输入，只能拿第一张图当构图锚；角色图锁脸/发/服色，场景图锁货架柜台光源位置。提示词前缀用 `<Picture i> ...` 逐张说明，与 H3 要求的同名标签对齐。

  **③ Retake（区间重拍）**：新增 `backend/workflows/video_h3_retake.json` 与 `video_h3_retake_turbo.json`（后者多一个 `LoraLoaderModelOnly`，#116 串在 model 链上）：`LoadVideo → GetVideoComponents → H3Retake → CreateVideo → SaveVideo`，**输出是整条片原位回写**，窗口外逐帧原样接回，不需要自己拼。服务 `backend/app/services/video_retake.py` + `POST /api/shots/{id}/retake`（`start/end/mode/prompt/seed/steps/sampler`，任务类型 `shot_retake`）。三种 mode 原样透传 H3 的枚举：`video + audio (redo the moment)` / `video only (keep the performance)` / `audio only (keep the picture)`。

  **④ 配方 sidecar（关键坑）**：H3Retake 的 sampler/sigmas 必须和出原片时一致，否则窗口内外质感会跳。`generate_shot_video` 出片成功后把 `{model_key, steps, sampler, scheduler, lora, seed, length, fps}` 写到片旁同名 `.json`；重拍时读它决定**用哪个模板 + 几步**（带 LoRA 的片走 turbo 模板，否则底模 4 步出糊片）。失败不换片：`shot.video_path` 不动，原片先备份成 `*_pre_retake01.mp4`。

  **⑤ 实测边界**：`start/end` 会被 H3 latent 网格吸附（17k+5 帧、约 0.14s/槽），别指望逐帧精确；源片按 /32 对齐会一次重采样；12 秒内的窗口最稳（官方训练区间 124–362 帧）。三张模板图均通过 ComfyUI 图校验 + r2v 真跑进采样（s17），`_t354_unit.py` **41 条全绿**；后端已带新代码重启，`/api/health` 正常，`/retake` 区间非法返回 400。

  **⑥ 另一个现场发现**：s15（特写·手按玻璃）被判成「定格镜」，走 ffmpeg 推镜、根本没进 H3 —— 所以拿它测 r2v 测不出东西，要挑真·运动镜（s17 双人对峙）才验得到。

  **⑥ 还没做的**：前端按钮（当前只能走 API/我代跑）、r2v 的真实出片 A/B（要 15–40 分钟/条）、多镜合并 ② 未启动。

- **#353 赤脚进负向 + 手部取景守卫按景别收口（2026-12-22）**：#352 收尾时留的"赤脚"口子，用户点名"接着做这条"。

  **① 赤脚为什么只能靠负向**：正向 `_footwear_fix` 早写了 `the feet are covered by shoes that match the outfit, no bare feet`，但 `00009`/`00017`/`00018` 连着三版光脚——脚在整幅里只占极小面积，正向句的注意力权重压不过底模先验。新增 `shot_service._barefoot_neg(shot)`：**全景/远景 + 有角色 + 剧情文字没写赤脚/光脚/赤足/裸足/袜** 三条同时成立时，往首帧负向追加 `barefoot, bare feet, bare foot, naked feet, bare toes, toes without shoes, missing shoes`。剧情本来要光脚（踩泥水）时不注入。负向注入点在 `_gen_frame` 的 `neg = _shot_neg("shot_first_frame", ...)` 之后（#353 起）。

  **② 真因：手部取景守卫把"手占满画面"塞进了全景**。`#291` 为 P14 s32 加的手部特写守卫，只要动作里有"手/指/掌"且无脸词就追加 `extreme close-up on the hand only, the hand and fingers fill most of the frame, face out of frame, cropped at the wrist`，还把 `symmetric shoulders` 等人体锚点删掉。s14 动作是"**双手**死死抓住大腿两侧"→ 一个全景镜头里同时存在"全景、人占四分之一"和"手占满画面、脸出画"，模型各听一半，出成中景、人占 46%~53%（`00021`/`00022` 实测）。新增 `_part_guard_size_ok(shot)`：守卫**只在特写/近景生效**，全景/远景里"手在干什么"交给动作句与景别锚。

  **③ 实测**：修完 `00024` 提示词里已无手部从句；再投一轮得 `00026`：**occ 41.7%（<42% 门槛）、QC pass 94、黑鞋、靠柜台坐地、货架压住他**。赤脚命中 4/5 版（`00022`/`00023`/`00024`/`00026` 有鞋，`00021` 仍光脚）——负向比正向稳，但不是 100%，同一条负向也会被种子吃掉。

  **④ 单测** `_t353_unit.py` 25 条全绿（全景挡赤脚 / 远景挡 / 剧情赤脚不挡 / 光脚·赤足·裸足·袜同族不挡 / 中近特写不挡 / 空镜不挡 / blocking·task 里的赤脚也认 / None 安全 / 守卫景别开关 6 条 / 两处调用点接线自证）。回归 `_t347_prompt_unit.py` 34 条仍全绿。

  **⑤ 收尾**：s14 `first_frame_path` 回写 `00026`、`qc_status="pass"`，`00021`~`00025` 已删，`00015` 留作回退。

- **#352 量测 + 重投闭环：把"人占画高"从提示词祈祷改成像素级判据（2026-12-22）**：#351 四轮都卡在"提示词在 36% 见底、同一套词能掷出 36%~50%"。这轮补上**量测**，让它可判死、可自动重掷。

  **① 新增 `backend/app/services/body_qc.py`**：COCO 人体姿态 ONNX（`yolov8n-pose.onnx`，13.5 MB，取自镜像 `hf-mirror.com/Xenova/yolov8n-pose`，符合"模型只走 hf-mirror"约束），纯 onnxruntime + numpy + cv2 手写解码（letterbox / 置信度 / NMS / 反变换），**不 import ultralytics、不 import torch**、不占显存、单帧 40~120 ms。权重放 `D:\WFMJ\tools\body_pose\`，与 `hand_yolo11n_pose.onnx` 同一策略（AGPL 导出权重不入 git）。

  **② `frame_qc` 新增第 12 条判据 `size_occ`**：量出"人占画高"，**只对坐/躺/靠一族的全景/远景设硬门槛 42%**；站姿全景只记录不判死——站着的人在全景里占 60% 本来就正常（P21 s17 双人对峙实测 65%，套门槛会大面积误伤）。超限 → `repair=["reseed"]` → 走既有的"换种子重掷"通道，形成量测→重投的闭环。

  **③ 两条安全阀**：缺权重/缺依赖/读不到图 → 记 `ok=False`，判据只当"没取证"，**绝不判死**；`$env:SIZE_OCC_GATE="0"` 一行就能整体关掉，`$env:SIZE_OCC_MAX_GATE` 可临时改阈值（压测用）。

  **④ 实测**：默认阈值下 s14 重出 `00018` 量到 **39.7%** → `size_occ ok=True`，不再误判、也不再靠 VL 的 `q7`（它长期返回 -1）。把阈值压到 30% 做压测：首帧 60% 被判死 → 自动换种子重掷一次（`qc_retry=1`，进度条打出"不合格 → 定点修复"），**闭环确认可用**；那一轮两版分别是 60%/60%，说明"重投"只是必要条件，能不能掷进 42% 仍取决于种子——所以最终 s14 仍用 `00015`（39.7%、黑鞋）。

  **⑤ 单测**：新增 `_t352_unit.py` 22 条全绿（39.7% 放行 / 50% 与 44% 判死 / 42% 边界放行 / 站姿不判 / 中景不判 / 无证据不出项 / 空镜不出项 / 文案带百分比 / 真图量测 count=1）。

- **#351 第四轮 人还占画高 45%~50%：占比句必须跟景别词、接地镜再降一档（2026-12-22）**：用户要求"把人再缩到 1/3 以下"，并要求把"先定尺度"写进生成侧思考逻辑。

  **① 病根是位置，不是措辞**：第 10 版把 `fills at most about one third of the frame height` 写在**提示词末尾**，模型直接忽略（长提示词后段被吃掉的老问题，P9 s20 已踩过）。改成跟景别词一起出现在**最前面**（`_SIZE_ANCHOR["全景"]` 与 `SHOT_SIZE_EN["全景"]` 同口径），实测从 45% 掉到 39%（第 14 版）。

  **② 只降"上界"没用，要降"指令值"**：模型把 `less than one third` 当软建议，画面里还有大货架时稳定落在 40% 上下。新增 `_grounded_scale()`（收口在 `_grounded_anchor_fix` 里，只对**接地镜 + 全景/远景**生效）：把前段占比句就地换成 `the figure sits small and low in the frame, about a quarter of the frame height, empty shop floor stretching between the camera and the figure`——既降指令值，又给模型一个"把人推远"的理由（前景空地板）。**这一条只作用于坐/躺/靠一族**，站姿全景不受影响。

  **③ 负向/正向都试过，极限在 36%**：中段实测同一套提示词反复重出，人占画高在 36%~50% 之间抖（第 12 版 50%、第 15 版 36%、第 17 版 44%）。**提示词这条杠杆在 36% 附近饱和**，继续加码只会抖动，不会稳定跌破 1/3。要真正锁死得上"量测 + 重投"（用 pose 出人体框算占比，超阈值自动重投），单列待办。

  **④ 思考逻辑落库（`director_thinking.DETAIL_BLOCK`）**：把"先定尺度"改成可执行顺序——先写人占画幅多少（全景不该撑满），再对最近的参照物（身高对门框、坐高对柜台台面、长对货架），坐着/躺着的人不许高过站着的家具；并明确"**占比句必须跟着景别词写在最前面，写在结尾等于没写**"。四块长度 287/302/335/315（CUT 略超设计值 320）。

  **⑤ 实测**：s14 采 `00015`（**pass 88 / 零 fail**）：人占画高 **36%**（#351 首轮 45%、#350 时 62%）、坐地对墙、头顶远低于货架顶边、脚上黑鞋。旧版 `00010`–`00014`/`00016`/`00017` 已删，`00015` 回写为 s14 首帧。

  **⑥ 单测**：`_t351_unit.py` 40 条、`_t347_prompt_unit.py` 34 条全绿（新增 `_grounded_scale` 只吃接地全景、幂等、与通用锚不互相污染）。

- **#351 坐着的人还高过收银台 + 赤脚：补台面线与画幅占比上限（2026-12-22）**：#350 之后人不再高过整排货架，但 s14 第 7 版里坐着头顶仍压过左侧收银台台面。实测人占画高 **62%**、收银台台面只占 **27%**——近景放大解释不了 2.3 倍差距。

  **① 病根：全是"相对"描述，没有"画幅占比"上限。** 接地句写了腰高、写了"低于货架顶边"，但没一条限制"这个人能在画幅里占多大"；全景锚只写"上下留白"。模型在近景里倾向于把人画大，两头都拦不住。

  **② 改法**：接地句补两句——`the head also stays below the top of any counter or checkout desk beside it`（台面线，不只是货架顶）和 `the whole figure fills at most about one third of the frame height`（占比上限）。

  **③ 迁移升到三版本**：`GROUNDED_HEAD` 提为稳定前缀，`_TAIL_V2`/`_TAIL_V3` 做版本尾巴；`_LEGACY_TAIL_RE` 一次交替匹配 V1/V2/**V3 自身**，长的分支在前。当前版本也在表里（映射到自己）是为了"整体认领"——否则 `V1_BODY` 会把当前串开头当成旧串，越替越长。

  **④ 顺带修掉赤脚**：林默的设定卡只写"湿透的黑色雨衣 + 蓝工装裤"，**从来没写鞋**，第 9 版就画成光脚坐地。新增 `_footwear_fix`：全景/远景且提示词无鞋词、剧情也没写赤脚时，补 `the feet are covered by shoes that match the outfit, no bare feet`。24 镜里 9 镜命中。

  **⑤ 实测**：s14 重出 `00010`：**pass 88 / 零 fail**，脚上黑鞋、人占画高 45%（旧 62%）、近处货架高约 570px 是人坐高 350px 的 1.6 倍。旧版 `00005`–`00009` 已删。

  **⑥ 单测**：新增 `_t351_unit.py` 34 条全绿（台面线/占比句、三版本迁移与幂等、V1/V2 是 V3 前缀的"整体认领"、鞋守卫七种情形）；`_t350` 21 条、`_t349` 37 条、`_t347_prompt` 34 条全绿。

- **#350 坐在地上的人不该高过货架：接地句缺"绝对高度参照"（2026-12-22）**：#349 把"腿被拉成一条"修掉了，但 s14 第 5 版里人坐在地上，**头顶仍高过身后海报与右侧整排货架的顶边**——人整体被放大了，等于换了种方式失真。

  **病根是"只有相对约束、没有绝对参照"**：`GROUNDED_BODY` 原文全是 `keeps real adult body length / thighs and shins stay at true proportion / no elongated legs / not longer than the furniture`——都在说"人体内部比例对"，没有一个字说"这个东西在真实世界里到底多高"。而全景锚又要求"整个人在画内、上下留白"，两头一夹，模型就按画幅把人填满（QC 也读到"人占画高 70%"）。

  **改法（生成侧，`prompt_optimizer.GROUNDED_BODY`）**：补三句可核对的绝对参照——`seated or lying on the floor the body rises only to about the waist height of a standing adult`、`wherever shelves, counters or wall posters are visible the head stays clearly below their top edge`、`the shelving towers over the figure`。用 `wherever … are visible` 限定，接地特写镜里不会凭空要求货架出现。

  **旧串迁移**：`ensure_shot_guards` 追加型 + `seven-and-a-half-head-tall` 幂等认领，库里已有 V1 串就永不更新。新增 `prompt_optimizer.migrate_grounded_tail()`，正则只认**完整旧串**并在 `, seated or lying on the floor` 前加负向断言——因为旧 BODY 是新 BODY 的**前缀**，用 `in` 判断会越替越长（幂等直接废掉，这坑第一版就踩了，单测 `_t350` 第 2 组锁住）。

  **同源收敛**：`script_service` 不再自己抄一份文本，改为 `_po0.GROUNDED_BODY / GROUNDED_FURNITURE / GROUNDED_TAIL` 引用，单测断言 `is` 同一对象（两处各写一份正是 #349 差点又漂移的地方）。

  **实测**：重启 + rebuild 后 s14 重出 `00007`：**pass 88 / 零 fail**（`size`、`anatomy` 因 q7 取不到占高记 unknown）；画面里人坐地、头顶远低于左右两侧货架顶边，坐长（~405px）小于货架高（~510px）。旧版 `00005` 已删。

  **单测**：新增 `_t350_unit.py` 21 条全绿（绝对参照三句、V1→V2 短/长版迁移、句中迁移、幂等不膨胀、新旧混排、收口函数在迁移之后、两处对象同一）；`_t349_unit.py` 37 条 / `_t347_prompt_unit.py` 34 条仍全绿。

- **#349 人比整条收银台还长：两个提示词病根 + 守卫分档（2026-12-21）**：s14 第 4 版（`00004`，QC 给了 pass 88）里林默滑坐在地、腿被拉成一条，长度超过整条收银台。用户点的是"尺寸比例差异"，查下去病根全在提示词，第一条还是 #347 自己加的。

  **① 全景锚写成了站姿专属指令（`script_service._SIZE_ANCHOR / SHOT_SIZE_EN`）**：原文 `the body spans about three quarters of the frame height, head near the top edge and feet near the bottom edge`。蜷缩姿态只占画高四成多，想同时满足"占四分之三 + 头贴上边 + 脚贴下边"，模型只能把腿拉长摊到画幅边——人就这么比收银台长了。改为 `the whole figure from head to feet entirely inside the frame, with margin above the head and below the feet, natural life-size body length in real proportion, never stretched or elongated to reach the frame edges`。

  **② 接地判据漏了"滑坐在地"（`_GROUNDED_RE` 两处同源）**：只有"坐地"两字，`背靠墙壁滑坐在地` 里是"坐**在**"，正则匹配不到 → 判成站姿 → 追加 `both feet planted with real weight`，与画面直接对抗。补 `蜷|弓着|坐在地上|坐在地板|坐在.{0,4}地|瘫坐|滑坐|靠墙坐|倚坐|盘腿坐|席地|slumps? (down|against)|curled up`。

  **③ 比例守卫分两档（`prompt_optimizer.proportion_guard`）**：接地版加"折叠/蜷缩姿态保持真实成人体长、大腿小腿真实比例、腿不拉长"；**"人不比所坐的家具长"只给坐/靠一族**——躺/跪/蹲镜里那句是噪声。站姿版加"与柜台/货架保持真实身高关系、不高于站在旁边的人"。

  **④ 追加型守卫改不动存量串（根因，`script_service`）**：`ensure_shot_guards` 按段幂等追加，库里 s14 的 `image_prompt` 已带上一版追加的"双脚落地"，`_ratio_claimed` 为真、新句永不追加（"改了生成函数、rebuild 三次一字不变"就是这么来的）。`reassemble_episode_prompts` 收口新增 `_grounded_anchor_fix(p, shot)`：按中文动作判档，长版↔短版升降、误伤还原站姿、任意方向幂等。

  **⑤ 误伤还原**：`_GROUNDED_RE` 还认提示词里的 `kneeling/crouching`，s11（撞垃圾桶）、s19（撞墙）真实动作是站立前冲，却被上一轮写进接地尾巴。新函数在中文动作不含接地语义时把尾巴还原成 `both feet planted`，避免"不比所坐的家具长"落到撞墙镜上。

  **⑥ 实测**：24 镜提示词扫描——4 镜接地命中，分档 s4 短版 / s11·s19 站姿 / s14 长版，无 `three quarters` 残留。s14 重出 `00005`：**pass 94**、零 fail（旧版 pass 88 但人比收银台长）；画面人蜷腿坐地、长度不到收银台一半、与货架高度关系正确。

  **⑦ 单测**：`_t349_unit.py` 25 → **37 条**全绿（新增两档分档、幂等、长版降级、短版升级、撞墙镜还原六组）；`_t347_prompt_unit.py` 34 条全绿（两条旧断言改成新口径，并断言**不含** `three quarters` 防回退）。

- **#348 三镜重出后的四处误伤 + 一条画风传染链（2026-12-21）**：#347 落地重启后跑 s14/s15/s17 三镜首帧，新图本身明显变好（s15 从"巨拳"变成"五指正常的手按在裂开的玻璃上、手占画幅三分之一"；s17 从"纵向拉伸的怪物"变成"2.2m 灰人咆哮对峙、四肢比例自洽"），但 QC 报出四类与画面不符的结论，逐条查证后修掉。

  **① 分格判据误报（真 bug，`frame_qc.detect_panels`）**：s17 第 15 版是单幅全景，却被判"检测到 1 条横分隔带、画面被切成约 2 格"，好图进了 reseed。命中点是 `hbars=[[133,133]]`——只有一行宽，来自**接缝判据** `_seam`，位置正是天花板与后墙的交界。差别在跨缝的**锐度**：真拼版是两张图硬贴，缝上几乎每个像素都跳变（逐像素差分中位数 20+）；真实材质交界有 1~3 像素过渡，中位数只有 5 上下（s17 实测 5.7）。均值够大只是局部高光拉高了尾巴。加一条 `np.median(d) >= 12` 的锐度门槛，三张图复测全部回到 1 格。

  **② 人数判据误伤"同场景角色在场"**：s17 卡上 `characters=["怪物"]`，画面是林默 + 灰人同框——两人都在便利店，是合理的场面。旧判据一律 `seen != expect` → fail。新增分支：**单人镜 + 全景/远景 + 只多 1 人** → 记 unknown（"若是同场景其他角色在场属正常，需人工确认是不是模型自加"），不计满分也不判死；中景及更近仍 fail（那里多一个人就是构图错）。

  **③ 同人比对拿错了人**：s17 的 `identity` 判"与资产不像：发型发色要灰，画面是棕色短发"——灰是怪物的，棕是林默的。`q6` 只报一套外观，画面人数多于卡上人数时，它报的很可能是"多出来的那个"。新增：`seen_people > expect_people` 时 identity 记 unknown、不判死（"取证外观可能取自另一个角色，同人比对不成立"）；单人镜照旧判死。

  **④ 瞬时冲击动作拿单帧判死**：s17 卡写"怪物张开嘴咆哮，身体撞向玻璃门并使其破碎"，首帧出成两人对峙就被判"画面内容与镜头卡无关"。撞击、砸、爆这类动作**不是一帧能装的事**，首帧合理的画法就是冲击前一瞬，真语义交给 i2v（这与 s10"垂直下坠"的口径一致）。新增分支：镜头卡动作含 `撞|砸|爆|炸|崩|刺穿|穿透|掀翻|击碎|打碎|踹|轰` → 记 unknown 并写明"该语义靠 i2v 补"。**结果名词不在其列**：「划出裂痕」的"裂"不算冲击，s15 那条反向用例仍判死（`_t348_unit.py` 第 7 组锁住）。

  **⑤ 全景 ↔ 中景的一档容差改回"用占高仲裁"**：#347 里把这一档改成一律判死，实测误伤——s14 第 4 版人物从头到脚完整入画、占画高 52%、纵深也够，VL 读成"中景"就判 fail 84，可这正是标准全景构图（全景是"人在环境里而且看得清"，不是"人必须很小"）。改成：全景的人占画高 **25%~78%** 算正常、放行；人明显小于 25% 才判死；拿不到占高证据时记 unknown 不下结论。真正"人比景别该有的小"仍由 anatomy 的 `body_h < 0.50` 拦，那条是量出来的。

  **⑥ 画风传染链（根因，`style_presets` + `design_board` + `shot_service`）**：s14/s17 两镜都被判"画风跑偏：要 2D 动画，画面是 写实"，而 s15（纯文生、场景弱锚）是"手绘插画"合格。追下去是三层叠加：

  - **风格词自己带毒**：`anime_thick.style_lock` 原文含 `semi-realistic anime rendering`，SDXL 把"半写实"直接读成照片级。改为 `painterly brushwork clearly visible, flat-color underpainting with cel-shaded shadow blocks, deliberate hand-painted illustration, not photorealistic, no camera lens`。
  - **场景板没有反写实约束**：场景主图是首帧的底图，画风会一路传染。主图提示词补 `painted background surfaces with visible brush strokes, flat color blocks for shelves and packaging, no photographic shelf goods, no lens bokeh, no photorealistic tile reflections`。
  - **首帧把写实场景图当强锚**：全景镜拿场景资产图当 init、denoise 0.85，留着六成结构也留着六成质感。新增按风格族分档：**非写实族（anime/paint/3d）+ 场景锚 → denoise 抬到 0.92**（空间骨架不变，质感交回提示词重画），写实族维持 0.85（那张图的质感正是要继承的）。实测日志已见 `init=场景资产图，denoise 0.92`。

  **⑦ 实测（真库，三镜各重出到合格版）**：

  | 镜 | 版次 | 旧结论 | 新结论 | 画面实际 |
  |---|---|---|---|---|
  | s14 | `00004` | fail 70（style 写实 + size 中景） | **pass 88**，0 fail / 2 unknown | 动漫厚涂、人全身入画占 52%、鞋与透视正常 |
  | s15 | `00004` | fail 76（content"无主要人物"） | **pass 88**，0 fail / 2 unknown | 五指正常的手按在裂开的玻璃上、手占 1/3、袖口连线 |
  | s17 | `00017` | fail 30（5 项 fail） | **pass 76**，0 fail / 4 unknown | 2.2m 灰人咆哮对峙、四肢比例自洽、2D 厚涂 |

  **⑧ 单测**：新增 `_t348_unit.py` 13 条（三张真图判单幅、全景多 1 人放行/中景仍判死、多人时 identity 不下结论/单人仍判死、冲击镜放行/划痕镜仍判死）；`_t347_qc_unit.py` 从 21 条扩到 22 条（把"全景判成中景 → fail"改成"占高 72% 放行 / 占高 20% 判死"两向对照）。全部绿。

- **#347 判据层不再"查不到就放过"，提示词层不再自己制造缺陷（2026-12-21）**：用户逐镜验收 P21 连报两处画质缺陷——s15「多手指 + 凭空出现一只手」、s14/s17「人和场景比例不协调」——要求"A（判据层）B（提示词层）一起改，改完自动带着新代码重启"。

  **A 档 · 判据层（`services/frame_qc.py`，六处）**

  **① 新增"未取证"清单，不再记假通过**：`judge()` 开头加 `_unverified`，凡是"该查却没查到"的判据（VL 空答、返回 -1）在 item 上打 `st="unknown"` 并进 `_unverified`。**不能直接置 `ok=None`**——`verdict` 是按 `not it["ok"]` 算的，`None` 会被当成 fail，2b 偶尔空答就会白烧一次 8 分钟显卡。改为：不判死、不进 repair，但①每项扣 6 分（满分 100 不再是"什么都没查"的奖章）②返回体新增 `unknown_cats / unknown_why`，`note` 在无 fail 时改写成"没有判死项，但 N 项未取证（…），这几项等于没查，别当成通过"。覆盖 action / pose / identity / anatomy / prop_scale 五处。

  **② action：删掉"描述短就放行"的后门（核心）**：旧实现 `elif not _hit and len(want)>=6 and len(_s_raw)>=12 and not _generic:` 才判 fail，于是**越短的错误描述越安全**——s15 画面是"一只拳头朝镜头砸来"（10 字），卡写"食指按玻璃划出裂痕"，零重合、却因不足 12 字被记成「取证描述过于笼统，内容判据放行」，100 分过。现在门槛降到"有内容就判"；`_generic`（短 + 含静止词）的豁免也收紧成"只有本镜动作本身就是静止/看向时才准用"，否则静止词不再是免死金牌。另加一条：镜头卡有动作、本镜有角色、VL 却一个字没答 → unknown（"无法确认拍的是不是「…」，需人工复核"），不再是 `ok=True why="未取证"`。

  **③ prop_scale：镜头卡没道具，画面里却有"大到盖住人"的东西，照样判死**：旧逻辑只在 `props_json` 非空时读 q5，s15 的 `props_json=[]` 于是整段跳过——而 q5 明明报了 `item=拳头 / covers=整个上身及以上 / height_ratio=1.0`，问了、答了、答案被扔掉。现在 q5 的 `hand_ok / covers` **无条件**先读出来；镜头卡无道具但 `covers` 含「整个上身/全身」或 `height_ratio>=0.8` 且非载具 → fail。特写镜的"占满画面"是常态、尺幅不判，但**特写里 hand_ok=false 照判**（特写会把畸形放大，恰恰最该拦）——s15 就是靠这条从 pass 翻成 fail。

  **④ anatomy：全景/远景"人太小"不再是免死理由**：旧代码 `_bh < 0.78` 直接"比例未取证，头身比不判"，等于把人小本身当成"所以不用判"的借口（s14 人占画高 38% 照样 100 分）。新增 `_is_wide` 分支：全景要 `body_h ≥ 0.50`、远景要 `≥ 0.18`，不足即 fail「人比景别该有的小」。**先用 head/body 比做可信性校验**（0.055–0.30 之外视为 2B 瞎估，跳过并记 unknown），挡住 #305 那类"head 0.5 / body 0.7"的编数。q7 未取到（-1/-1）→ unknown（"全景该拍到全身，但头/身占画高没取到证，人是否太小无法核对"）。

  **⑤ size：全景 ↔ 中景 一档不再互相容差**：s14 记的是"要全景，画面是中景（相差1档，容差内通过）"。全/中/近三档差一档就换了叙事功能（交代空间 vs 演动作），且实测这一档漂移正是"人和场景比例不协调"的同一处病根。特写↔近景、近景↔中景仍给 1 档（VL 对这两档最不可靠）；空镜豁免（没有人物当身高尺）。

  **⑥ 修两个现场真 bug**：其一，`prop_scale` 的 `items.append(ok=True)` 原来写在 if 链**外面**，判了一次 fail 之后又追加一条"本镜没有可判的道具"，同一项在报告里出现两次、一假一真（s15 首跑实测）；其二，`negative_for(no_hands=True)` 输出里仍带 `bad hands`——`anti_over_render_neg` 的尾巴把 #305"不写手的正向 + 不写手的负向"这条规则破了，现在按 `hand|finger|wrist|palm|knuckle` 过滤掉。

  **B 档 · 提示词层**

  **⑦ 手部大特写模板重写（`script_service`）**：`extreme close-up on the hand only` + `the hand and fingers fill most of the frame` + `hand only` 三件套是 s15 那只巨拳的直接来由，三处病根各拆一条——没有承载物（手只能悬空）→ 改成"手连同它按着/握着的表面一起入画，接触点合焦"；"fill most of the frame" → 固定成 `about a third of the frame`；`exactly four fingers and one thumb, five digits total` → 删掉（#295 已经踩过：数指头会让模型真去数，s1/s3/s5 全出三指）。抓握类分支的 `knuckles … fill most of the frame` 同口径改掉。

  **⑧ 负向补两族（`shot_service`）**：`duplicate hand, second hand, extra arm, another arm entering the frame, six knuckles, extra knuckle, hand without forearm`——原表只有"手本身畸形"，缺"多出一只手/一条手臂闯进画面"与"指节数量"。

  **⑨ 全景/远景写量化占位（`SHOT_SIZE_EN`）**：原来只写 `full body visible with breathing room`，模型无从判断"多大算全景"。改为全景 `the character's full body spans about three quarters of the frame height, head near the top edge and feet near the bottom edge`、远景 `less than one-fifth of the frame height`——s13 那条是唯一从没出过比例错的写法。

  **⑩ 非人角色摘人类美颜词（`_strip_human_words`）**：#342 只给爪加了有机约束，没摘掉上游拼进来的 `male, …, light warm skin tone, narrow almond eyes, gray irises`，于是怪物那镜提示词前半是帅哥、后半是骨爪，模型按前半画了个人。按**整项**过滤（不做子串替换，避免误删 `grey-white skin` 这类真实设定），并追加"整只怪物解剖一致"。

  **⑪ 实测与回归**：本地单测两组——`_t347_qc_unit.py` 19 条（把 P21 四个现场缺陷做成可复现输入：s15 巨拳/空答、s14 人小/未取证、s17 瞎估、正常中景不误伤、空镜不误伤、景别两向）、`_t347_prompt_unit.py` 23 条（模板、量化占位、摘词、负向、no_hands 不含 hand 词）。真库重判（重启后对同两张图重跑 QC）：**s15 100 → 64 fail**（`prop_scale` 拳头畸形 + 3 项 unknown）、**s14 100 → 84 fail**（`size` 全景判成中景 + `anatomy` 未取证）。两组既有单测 `_t345_guard_unit.py` / `_t346_dedup_unit.py` 未受影响。

- **#346 队列三条纠偏：死任务不再当门神、残留运行态落定、重启打断说清口径（2026-12-21）**：P21 s20 第七轮"整条被吞"追到队列层，根因跟去重键无关（#327 已把 `entity_type` 放进键），而在**判活**。

  **① `_dedup_conflict` 判活改用运行时痕迹（`scheduler/queue.py`）**：旧实现只看 `other.status in ("running","pending")`，而上个进程被杀后 DB 里留下的 `running` 永远不会自己消失（asyncio 任务随进程消失，没人改状态）——那条死任务于是成了永久门神，同一镜头的新任务被 `cancelled` 成「已合并：同一目标的任务 #X 在跑/排队中」。新增 `_is_alive()`：持卡 `_gpu_holder` / 在排 `_queued_ids` / 等锁 `_waiting` / `_ticks` 心跳，任一存在才算活；`paused` 单独算"占位"（用户主动暂停，进度在库里，点「继续」能接着跑）。都没有痕迹时用 `_BOOT_WALL`（模块加载时刻的 wall clock）做硬界：`created_at` 早于本进程启动就是上个进程的骨头，**就地纠偏成 `interrupted` 并打日志再放行**，不用等 30 分钟窗口。单测 `_t346_dedup_unit.py` 12 条断言全绿（骨头 running/pending 放行、持卡/心跳/排队/等锁/paused/窗口内挡、四类已结束摘登记）。

  **② 启动收尸补 `finished_at`（`main.py`）**：僵尸任务收尸只改 `status` 与 `error`，没写结束时间，而前端与队列视图靠它判"这条是不是已经收尾"——于是卡片一直显示"进行中"、进度钉在中断那一刻的 0.94，看起来还在跑却又不动。

  **③ `paused` 占位的提示语**：「已合并」改成「任务 #X 处于暂停状态，请先继续或取消它」——paused 任务在列表里是灰的，写"在跑/排队中"会让人找不到是谁在挡。

  **④ 不动的那条**：重启打断长任务是物理事实，不改行为。只确认口径——`batch_videos` 按 `_ok(video_path)` 跳过已完成镜，重派**等于续跑**，不会从 s1 重来。三条记入 `docs/p21_issue_list.md` 第 19/20/21 条。

- **#345 镜头账本 + 零 LLM 结构守卫：把"拆得对不对"变成可判定的结构（2026-12-21）**：评估 GitHub 上的 `cinema-dna-21x9x3`（1.8k star）后选"方案 B"——只内化方法论，不碰它的代码与文案（该仓库**未附加许可证** = 保留所有权利，只能 clean-room 重写）。调研 `docs/cinema_dna_eval.md`，设计 `docs/shot_ledger.md`。

  **① 旁挂表 `shot_ledger`（新 `services/shot_ledger.py`）**：主键 `(episode_id, idx)`。为什么不动 `Shot` 表：`persist_shots` 是删光重建、`shot.id` 每次重拆都变，而 `idx` 是集内稳定序号（EDL / 剪辑 / 前端定位全靠它），旁挂后重拆自动对上、零迁移。建表沿用 `entity_state` 的"先查 `sqlite_master` 再建"——无条件 `CREATE TABLE` 会隐式提交当前事务。`save()` 整集覆盖且**只写三项至少一项非空的镜**，老项目不会平白多出 24 行空账；`parse_deps()` 兼容 `"3,5"` / `[3,5]` / `"s3,s5"` / `"第3镜,第5镜"`。

  **② 九项零 LLM 校验（新 `services/shot_guard.py`）**：依赖自环 / 依赖不存在 / 依赖成环（DFS 回边，报出环上镜号）/ 顺序违规（warn，拓扑能修）/ `size_limit` 与 `shot_size` 冲突 / `reveal·insert` 没写 `visible_evidence` / 承接断链（同场内上一镜有 `exit_state` 本镜 `entry_state` 空）/ 道具凭空出现 / `gate()` 生成前置闸（依赖镜没出首帧）。原则沿用 `storyboard_skill`：**只报告不改写**。`parse_size_limit()` 支持 `禁/不许/不要/不得/避免/别给` 与 `只准/只能/只拍/只许/仅限/仅`，斜杠并列（"只准中景/近景"）的后半段补进允许集，但只补"出现在允许首项之后"的，避免把"不许特写"里的特写误算成允许。

  **③ 降噪（本轮最花时间的一处）**：真库一跑，P21 的 24 镜里 **14 个** `reveal/insert` 都报"没写可见证据"——这字段本轮才有，不是模型漏填，纯噪音。加 `strict: bool | None = None`，`None` 时按"**本集账本有没有数据**"自动判定（重拆过的集才开这两项）。"道具凭空出现"同样归到 strict，并加"上一镜 props 非空"前提（定场空镜之后新道具登场是正常剧情引入）。报告头追加"（未启用：本集还没按账本重拆）"，`stats` 增 `ledger_active / evidence_check`。

  **④ 拆镜侧接入（`shot_pipeline` / `script_service`）**：`PLAN_SCHEMA` 加 `depends_on / visible_evidence / size_limit`，`_PLAN_PREDICT` 900 → 1024，`_PLAN_CTX` 保持 6144。层 2 是逐场拆的，模型的 `depends_on` 是**场内号**，`_deps_global(raw, base, n_local, self_local)` 映射成集内全局号 `base + n`；**超出本场范围的原样保留**，交给 guard 报"本集没有 sN"，不猜。全局拼接循环从手搓 `len(all_shots)+1` 改 `enumerate(data["shots"], 1)`。`persist_shots` 末尾写账本 + 立刻跑一次 guard 打日志（**失败不阻塞拆解**，否则一条依赖号写错就废掉几分钟的 LLM 时间）。

  **⑤ 队列拓扑（`pipeline_service.batch_videos`）**：`order_shots()` 是**稳定**拓扑——没有任何依赖声明时**原样返回**（老项目行为 100% 不变），有依赖时只保证被依赖者先出、其余保持 idx 升序，成环则剩余按 idx 追加。**`batch_frames` 刻意不重排**：它是链式接力（`prev.idx == sh.idx - 1` 才用上一镜尾帧接本镜首帧），重排会打断接力。剪辑顺序永远是 idx 序，EDL 与成片结构不受影响。

  **⑥ API**：`GET /api/episodes/{eid}/shot-guard`（`?strict=0/1` 可强制开关），返回 `errors / warns / stats / report`。

  **⑦ 实测**：单测 `_t345_guard_unit.py` 16 组断言全绿（含景别解析 4 例、拓扑只验约束不验固定序列、strict 两向）；真库 `_t345_live.py`（P21/ep9/24 镜）空账本 0 error 0 warn → 注入「s2 禁全景」「s1 依赖 2,99」正确报错 + 拓扑提序 + `gate()` 报缺失 → 清空完全复原。**踩坑**：用 `| Select-Object -First N` 截断 Python 输出会提前关管道并**杀掉进程**，脚本后半段的清理没跑到，注入的测试账本残留在真库——跑会改数据的脚本一律重定向到文件再读。

- **#344 手部检测集成：一个已在用、一个不适用，盲区由"四象限裁片"补掉（2026-12-21）**：按研究雷达口径（可行性 / 适配度 / 许可证三档分开判）过两个点名项目。

  **① `yakhyo/mediapipe-hand-landmark-onnx`（Apache-2.0）→ 已采用**：`hand_qc.py` 从 #315 起就是它（`vendor/hand_landmark_onnx.py`，权重 `palm_detection_full.onnx` 4.6MB + `hand_landmark_full.onnx` 10.9MB 在 `tools/hand_landmark/`），本轮核对实现与上游一致，新增 `engines()` 把「哪一档在跑 / 权重在不在 / 许可证是什么」暴露成接口数据。

  **② 真正的盲区补强是"四象限裁片"，不是换模型**：`PalmDetection.detect` 把整帧 letterbox 进 192×192，宽画幅里手只占一小块时等效像素掉到 10 以下直接掉出检测分辨率。新增 `_detect_tiled()`：全图 0 只手时切 4 块 60% 重叠裁片各再跑一次 BlazePalm，坐标贴回原图，landmark 与几何判据完全不变。P20+P21 共 **191 帧**实测：检出 **66 → 93 帧（+27 / +41%）**，单帧 75 → 144 ms（只在零检出帧付），**由过转败 0 帧**；补回来的都是真手（握剑大特写/两人对峙/动漫托腮手/远景小人物的手，presence 0.97–0.99，指骨比全在区间内）。对照图 `docs/screenshots/p21/p21_hand_tile_qc.jpg`。

  **③ `ngc23333/handkeypointsyolov11`（仓库 MIT，权重内嵌 AGPL-3.0）→ 装上但默认关**：写了纯 numpy+cv2+ort 的解码器 `vendor/yolo_hand_pose.py`（letterbox 640 → `output0 [1,68,8400]` → 置信度 → 硬 NMS → 反变换），**训练域内验证正确**（自带 X 光示例图 score 0.936、框点都准）；但**域外彻底失效**：MediaPipe 官方 3 张真实手照 IoU 最高 0.12、P20+P21 共 31 只真手 0 命中、112 帧 0 补检、放开 conf 0.05 后框喂 landmark 的 presence 仅 0.001–0.44（低分框是噪声，多个贴在画面四角）。→ `use_yolo=False` 默认关（`HAND_QC_YOLO=1` 才跑），开了只多 120ms。21 点点序无官方语义，只借框、不参与任何判据。价值在方法论（labelme→静态 ONNX→纯 numpy 后处理）。

  **④ 合规与下载通道**：AGPL 权重**不入库、不随产物分发**（要真用 YOLO 系列须换非 Ultralytics 导出器）；`raw.githubusercontent.com` / `github.com` SSL 被重置，`ghfast.top` / `raw.gitmirror.com` / `github.moeyy.xyz` DNS 不通，**`gcore.jsdelivr.net/gh/<repo>@main/<path>` 一次拉通 12.2MB**；HF 系仍走 `hf-mirror.com`。补 `tools/fetch_hand_weights.py`（幂等：已存在就 skip 并打 sha256；`--from-dir` 支持离线从已有副本拷；`--no-yolo` 跳过 AGPL 那个）。踩坑：yakhyo 两个权重只挂 **GitHub Releases**，仓库 `weights/` 里只有 `.gitkeep`，所以 jsDelivr 路径 404，国内换机只能走 `--from-dir`。

  **⑤ 雷达回写**：`yakhyo` → accepted、`ngc23333` → deferred（附实测数字与 AGPL 风险）。立项记录 `docs/hand_integration.md`。改动需重启后端生效（重启会打断在跑的 P21 视频队列，`interrupted` 可续跑）。

- **#342 P21 换画风族冒烟：日系厚涂动漫 × 现代都市，19 处缺陷（2026-12-21）**：P20 是「玄幻 × 电影写实」，本轮整个换族（`style_preset=anime_thick` / 现代便利店雨夜），project 21 / ep9「雨夜倒计时与第一个灰人」，24 镜 / 88.0 秒，首帧 **21 / 24 pass**。

  **① 题材与时代（换族第一堵墙）**：年代守卫原本只挡"现代词进古装戏"，现代都市戏里照样塞进"古风石板路瓦檐老巷"——`style_vocab.era_family()` + `_era_world_ctx()` 改**双向**硬约束 + `_ERA_MODERN_BAN`；`storyboard_skill.constitution()` 补年代族条款；场景 12 加"雨"会把画面拽向古风，必须同时钉现代城市后街词；场景板招牌伪汉字靠 `_no_text` 压掉。环境物质（泥水/积水/血泊）不再晋升道具（`_AMBIENT_SUBSTANCE_WORDS` / `_is_ambient_substance`）。

  **② 天气与道具状态**：室外雨夜缺降雨词 → `_RAIN_CUE` / `_RAIN_TOKEN_RE` / `_weather_guard()` 双路径挂载，只对 `int_ext='外'` 生效，室内反向清；"伞"的参考图是收拢状态而动作是撑伞，两者互相抵消 → `_umbrella_guard` 改**就地改写**（`folding umbrella` → `an open black umbrella`），并在动作含"撑"时**剔除伞的参考图**；QC 把雨伞判成"大尺寸海报"、把电动车判成"单手举不动" → `prop_size_class` 新增 umbrella(0.62) / vehicle(0.95) 两档 + 对应比例句 + vehicle 跳过 `hand_ok`。

  **③ 构图与景别（空镜特写四层叠加）**：`_empty_shot_framing` 三分支（道具→macro；物质在动→地面微距；其余→承载 beat 的细节）+ 新增 screen 分支（点名"一块屏"，禁止可读货架）；`_closeup_scene()` 把场景降级为 `a dark blurred interior behind the detail`；`shot_service._soft_closeup_skip` 空镜特写跳过场景弱锚；**`shot_service._scene_skip`** 空镜特写不注入完整场景词——这一层才是 s24 连出四轮全景的真根因，前三层都被它覆盖回去了。双时刻动作（`00:45 变 00:44`）被画成并排两个数字 → `_TWOMOMENT_RE` + `_freeze_moment()` 压成 `reads 00:44`。

  **④ 角色与画风**：非人角色吃人类美颜词（"俊美青年 + 机械手臂掐脖子"）→ `_beauty_short_for` 加非人判据返回空串；骨爪被画成机械臂（"bony claws"在动漫语料里大量对应赛博义肢）→ `_NONHUMAN_RE` + `_nonhuman_clause()`，并在 rebuild 的**最终提示词收口处**再兜一次；QC 把**有机骨爪**判成"机械手是人工的"连判两轮 → 非人镜整体放过"手/臂/爪/指/机械/金属"类多余物，pose 只在"四肢数量异常"时判死；同色系（米/卡其/浅棕）被当成换衣 → 三族同色系豁免；`anime_thick` 负向扩到 `live-action film still / DSLR photo / visible pores / 3d render` 等。

  **⑤ 工程侧**：`_dedupe_saved()` 治提示词重复段；本轮实测两个队列缺陷记入 issue 第 19 条——重启后端会打断在跑任务（变 `interrupted`），"同镜去重"仍会把新任务合并到已 `interrupted` 的旧任务上（s20 第七轮被吞），重启后偶发任务卡在 `running 0.94` 不落状态，去重判据需从"30 分钟内 pending 也算活着"收紧为只认真正 running/pending。

  **⑥ 遗留**：s17 / s18 / s20 三镜（怪物镜）的角色段在 `image_prompt` 里仍是"人类帅哥"串，与库里正确的 `char_looks_json` 脱节——`characters` / `char_short` 槽还有一处渲染路径绕过 `char_looks`，首帧照帅哥画、QC 靠参考图勉强判过。

- **#341 P20 第四轮：韩铎角色板重出 + 血字正面特写补镜（25 → 26 镜，2026-12-21）**：#340 留的三条边界里前两条落地，成片 97.45s → **99.49s**。

  **① 韩铎三视图板重出（#340 只改了 DB，没重出板）**
  `POST /api/regenerate`（`entity_type=character`、`entity_id=46`）→ task 2109 `asset_compose`，`img_qwen_image` / compose A / `turn21x9`，3–5 分钟出图：`p20_portrait46_sheet_1978683041.png`（三视图 + 胸像）与 `p20_portrait46_face_1978683041.png`。板上已是**深色布靴 + 布绑腿 + 布底**，正面/侧面/背面一致，`face_lock_path` 自动指向新胸像；`p20_03_assets.png` 重拍（显示"渲染 2 次 · 2 图"）。

  **② s19 血字偏笔画化 → 在 s19 之后插一镜正面特写（idx 20）**
  按用户「纸面文字须单独出正面特写镜」口径，新镜 `平视` / `固定` / 2s / `insert_cut` / `task=reveal`，`characters_json` 等人物三列留空，只拍剑身平面。
  **配音错位风险与规避**：`shots` 表没有音频列，vo 按 idx 拼名 `p20_e8_sN_voM.mp3`；先把 3 个文件**倒序**重命名（21→22、22→23、23→24），再 `update idx = idx + 1 where idx >= 20`。EDL 逐条核对：s22「怎么办……」→`s22_vo0.mp3`、s23「血祭开锋，引狼入室」→`s23_vo0.mp3`、s24（沈砚）「怎么办……」→`s24_vo0.mp3`，全部对上。
  两个版本实测：第 1 版（保留 cave 环境 + `blade surface fills the frame edge to edge`）字满铺剑面、笔画完整、QC pass；第 2 版（删环境、只留剑面、加 `no ground/no oil lamp`）反而把剑横在地上、环境占比更大并带出 `green glowing cracks`（s12 已明令禁止）→ **回退第 1 版** `p20_s20_first_00003_.png`。

  **③ 重渲与产出**：EDL reset 后 26 clips（6 video + 20 still），`/edl/render` task 2112 → `final_ep8_edit.mp4` **99.49s / 2369 帧 / 960×544@24fps / 14.0MB**（+2.04s 即新镜时长）；
  26 格首帧联系表 `docs/screenshots/p20_firstframes_sheet.png` 重拼（1280×1260，全 pass 无红标）；成片 12 格 `p20/p20_final_sheet.png` 重拼（1600×675，抽帧点 4.15/12.44/…/95.34s）；assets / storyboard / edit / export 4 张界面图重拍替换。

  **④ 边界**：SDXL 极近特写有构图惯性，即使写 `fills the frame edge to edge` 仍会把道具"放在地上"并带出环境，做不到真正满幅微距；血字是拟古字形非可读汉字句（笔画完整度达标、语义不可读）；成片时长变化后，凡以旧时长写死的脚本（`_t340_final_sheet.py` 的 `DUR`、对比图抽帧点）都要同步改。

- **#340 P20 第三轮返修：9 镜逐镜重出 + 8 步档实测 + 时代感守卫（2026-12-21）**：#339 留的三条边界逐条打掉，**9 镜 × 3 轮 + s4 = 10 张首帧全部 QC pass 100**，成片重渲 97.45s。

  **① 9 镜失败的根因在"模板拼装层"，不在出图模型（6 条）**
  `_carry_state` 的 `_KEEP_V` 收了 `blood`，把上一镜的表情句（`still blood on lips, eyes burning with determination`）整段搬进 s5 的拔剑物理镜 → 新增 `_FACEY`（lips/mouth/eyes/gaze/brows/teeth/expression/stare）与 `_PROPISH`（holding/grip/wet/bandage/wrapped），段内含面部词又无手持物即丢弃；
  `_bind_subject` 只认代词不认人名，`Shen Yan is enveloped…` 被当成"无主语的环境事件"硬塞 `he reacts with a visible startle`（与血气裹身反向）→ 加「句中已有角色名」判据，`_reaction_phrase` 兜底改返回空串；
  `_trim_state` 按字符硬截留下 `still both hands grip the sword hilt while dark red` → 加连词切断表（while/whereas/because/and/with/but/which/that/as，位置 ≥3 词才切）；
  体位串与动作反向（s5 拔剑写 `running`、s8 半蹲写 `both standing`、s12 跃起写 `standing`）→ 新增 `_posture_ok(phrase, action_en, action_cn)` 冲突即丢，clash 表覆盖 蹲/跪/坠/浮/悬/跃/纵身/拔剑；
  **s19 空镜出成"一个人抱着巨大木板/石碑"**：拆解给纯道具镜挂了沈砚，模板又按"有人"分支走 → `characters_json`/`char_looks_json`/`solo_prompts_json` 清空 + `_empty_shot_framing` 在有道具时给 `macro close-up on the object surface, the object fills the frame edge to edge`；
  s7 全景里人被画到最左只占 1/10 高度 → 改中景 + `composition_anchor` 写「Shen Yan fills the middle of the frame from the knees up」。
  另外 s12「悬浮抛接断剑」两版都画成两人站着举剑：模板的"谁持械/谁空手"句把它写成持械对峙 → 改 `a broken blade tumbles end over end in mid-air between them`，动作改"跃起掷出"，追加 `no green glowing cracks on the walls`，第 7 版 pass。

  **② 时代感与高光守卫（代码层新增，`prompt_optimizer`）**
  `look_guard()`（period-accurate ancient Chinese wardrobe and props, hand-forged iron, hemp rope, aged leather, cloth boots / no modern shoes, no sneakers, no rubber soles, no zippers, no wristwatch, no backpack, no plastic buckles）、`frame_guard()`（整个头 + 双肩在画内、头上有留白）、`proportion_guard()`（7.5 头身、双脚落地）、`flare_guard()`（soft highlight rolloff on metal, no clipped white specular hotspot on the blade, no lens flare blob）、`shot_guards(shot_size, n_cast, has_blade)` 选择器、`_premodern(shot)` 前现代题材判定与 `fix_era_wear(txt)` 鞋型清洗；`enforce()` 内幂等补齐。
  **自己踩的坑**：`fix_era_wear` 第一版把负向清单里的 `no sneakers / no rubber soles / no zippers` 一并改写成 `no cloth boots`，同一句里既有正向 `cloth boots` 又有 `no cloth boots`（s7/s12 各 3 次），等于让模型"既穿布靴又别穿布靴" → 补 `_is_negated()`，命中位置前 18 字符内有 `no/not/without/avoid` 就原样保留。
  角色 46 韩铎 `prompt_json.clothing` 的 `black leather boots` 改 `black cloth boots with wrapped puttees, layered cloth soles`；s4 追加 flare_guard + 握柄句（`the hand wraps the hilt completely with all five fingers, the pommel sits inside the closed palm`）→ 新图耀斑消失、五指控柄、深色布靴。

  **③ 两条"判据/映射写错"（2 条）**
  `detect_panels` 把 s9 石台台沿（贯通全幅的横向硬边，y=423/514，cons=0.96，上段亮度~105、下段~20）判成"约 2 格拼版" → `_seam` 加两条过滤：缝下 12 行均值 <45 且缝在中线以下 → 前景遮挡；上下 12 行行亮度轮廓相关 ≥0.55 → 同一场景。改后 `detect_panels` 返回 `panels=1`，QC 重跑 pass。
  `VIDEO_WF_BY_MODEL` 缺 `vid_h3_turbo8` 键 → 静默回落 Wan 模板，报 `模板中不存在节点 class_type=MiniMaxH3ImageToVideo`；补映射 + `REF_VIDEO_MODELS` 三元组。
  新增 `_GROUNDED_RE` 接续守卫：s4 近景 2 人接 s5 全景 2 人（景别只差一档，旧判据放行），i2v 用 4 秒把半躺撑地的沈砚拉起来站好、剑也没了 → 本镜主体在地面支撑（撑地/躺/跪/蹲/crouch/lying）一律不接尾帧，硬切。

  **④ s11 换 8 步档：实测更差，已回退**
  新建 `video_h3_turbo8.json`（steps 8，其余 17 节点同构）实测 28 分钟：**偏色提前到第 2 帧、暖橙更重、末帧脸完全换成另一人**，比 4 步版更差。已把 `video_path` 回退到 `p20_s11_video_00003__lc.mp4`（4 步），8 步档保留但不作为推荐档。

  **⑤ 实测与产出**：9 镜共 3 轮、11 次出图、2 次重排 QC；首帧单镜 3–5 分钟（双人 merge 8–10）、8 步 i2v 28 分钟、4 步 8 分钟；EDL reset 后重渲 `final_ep8_edit.mp4` 97.45s / 2321 帧 / 960×544@24fps / 13.8MB。截图 17 张重拍（`docs/screenshots/p20/p20_01…p20_10` + `p20_settings_1…7`），新增三张问题对比 `p20_issue_s4_video_3ver.png`（旧/flf/新）、`p20_issue_s11_4s_vs_8s.png`、`p20_issue_s12_first_2ver.png`；25 格首帧联系表重拼（无红标）。

  **⑥ 边界**：8 步不是解药（身份漂移更快）；s10「垂直下坠」单帧仍表现为"站在石台举剑"，语义只能靠 i2v 补；韩铎角色三视图板仍是旧靴，只有逐镜首帧受 look_guard 保护；局部特写进 i2v 仍只能靠静图推镜绕开。

- **#339 P20 玄幻仙侠 × 电影写实全链路冒烟：16 处硬缺陷（2026-12-21）**：新建 P20（`xuanhuan_xianxia` + `cinematic_film`，16:9，`lifelike=1`）从建项目跑到成片，25 镜 / 90s，成片 `final_ep8_edit.mp4` 97.45s。逐字段读库 + 逐帧看画面，修掉 16 条：

  **① 生成链路写错（9 条）**：剧本尾部整块复读 → `_trim_degenerate_tail`（2347→1476 字）；剧本题头缺方括号导致解析 0 场景 → `_SCENE_RE_LOOSE`/`_SCENE_HDR_RE`；动作点名角色但 `characters` 为空 → `fix_orphan_action`（s22）；槽位重铸不带题材 → `rebuild_slots` 加 `world_ctx`，道具年代纠正为 `ancient chinese fantasy`；道具 `category` 一律 core → 三选一枚举；双人镜"谁持武器"反转 → `_weapon_owner_clause`；手部微观词把中景退化成手特写 → `_MICRO_HAND_RE`；玄幻负向词漏现代灯具 → `style_vocab` 追加（s9 的玻璃煤油灯）；接续尾帧把人拉进下一镜 → `_continuation_end_frame` 改「人数必须完全相等 + 特写不接非特写」。

  **② 判据写错、自己把画面带歪（7 条）**：`_STRIKE_WORDS` 里裸 `sword`/`blade`/`knife`/`explode` 把「按住断剑剑柄」判成打斗 → i2v 自编挥剑打戏，删裸道具名只认挥击短语；`BEAT_TOKENS["hook"]` 写死 `body caught mid-motion` 逼模型给全身动作 → 改「眼神锁定 + 屏息」；视频提示词缺主体锁定 → 新增 `physics_guard._CAST_LOCK`；局部特写镜进 i2v 必崩 → `shot_service` 新增 `_LOCAL_CLOSEUP_RE` + `_local_closeup_spec`，命中走 ffmpeg 静图推镜（`__fx.mp4`，也可 `motion_json` 人工打标）；`edit_edl.build` canvas 写死 544×960 → 按项目画幅算（P20 → 960×540）；`watchdog.ps1` 探活 3s/判死 6 轮把跑到 85% 的 i2v 强杀 → 10s/8 轮/强杀前查 running；**`export-status` 只认 `final_epN.mp4` 而 EDL 写 `final_epN_edit.mp4`** → 渲染完成后成片页空态、无预览无下载，新增 `_episode_export_paths()` 统一回退解析（状态/成片/混音/SRT 四端点共用）。

  **③ 实测数据**：25 镜首帧 QC **16 pass / 9 fail**；11 句台词 TTS；6 镜视频（s1/s13 静图推镜、s4/s11/s17/s25 `__lc`），960×544@24fps；EDL 25 clips（6 video + 19 still）；成片 97.45s / 2321 帧 / 11 条字幕 / 13.8MB。耗时：首帧 3–5 分钟（双人 merge 8–10）、i2v 5–8 分钟、拆解 20 分钟、静图推镜秒级。

  **④ 能力边界（照实记）**：4 步 turbo + 4 秒 i2v 吃不住「人物静止 + 环境在动」，s11 带主体锁重出后构图保住但脸型仍漂、冷绿转暖橙；s4 剑尖过曝耀斑；韩铎靴子仍是现代工装靴；9 镜 QC fail 属内容级构图（头被裁/主体反转/头身比），本轮未返修。明细 `docs/p20_issue_list.md`，界面图全部重拍至 `docs/screenshots/p20/`（旧 `p17_*`、`settings_*`、`236–245_ui_*` 29 张已删）。

- **#338b 三镜首帧/视频真出 + 两个"提示词与判据打架"的口子（2026-12-21）**：#338 落完代码后按用户要求把 ep5 s1/s9/s13 的首帧和视频真跑了一遍，出的都是新问题，逐个修掉。

  **① 近景锚会锁死新构图 → 加可关开关**（`api.ShotGenBody`）
  s13「推开尸体露出青铜灯」重出后 QC fail（"道具没入画：青铜灯；画面内容与动作不符"），图里只有陈九斤蹲在墓道。stage 显示 `init=同角色同景别锚，denoise 0.60`——`shot_service` L3678 那一档拿上一张 QC-pass 首帧当底图，0.6 的 denoise 把旧构图整段带过来，新动作根本没被画。这一档对"同机位只换动作"很好用，对"要新构图"的镜就是毒药。加 `near_anchor` / `near_anchor_denoise` 两个入参写进 `params_json`，脚本和接口重出这类镜时显式 `near_anchor: false`（退回场景弱锚 0.93 或纯文生图）。关掉后 s13 一次过。

  **② 近景/特写不该判下装**（`frame_qc` ⑧ identity）
  关掉锚之后 s13 又判"下装要黑，画面是灰色长裤"——但装配层 `_head_shot_clothes` 对近景/特写本来就把下半身词摘掉了（#307，防"一颗巨头 + 一个站地上的小人"），提示词里根本没写过裤子。质检拿资产的下装去比，是自相矛盾。改法：`size_is_closeup` 时跳过 `bottom_color` 判据，与 #307 同口径——没让画的不判。改完 s13 第四次出图 `p18_s13_first_00016_.png` **pass 100 分**（手按青铜灯、左侧木乃伊头露出、土堆与火光都在）。

  **③ 场景氛围词把现实镜写成闹鬼**（s13 视频）
  旧成片 s13 视频里出现绿色鬼火光斑 + 青铜灯凭空挂了红黄流苏。查 `video_prompt`：场景 concept 带了 `occasional flashes of ghostly green light ... supernatural presence`，模板固定句式里还有 `the lantern tassels and hanging cloth`（s1 无灯也照样写）。这条镜是"土里挖出灯"的现实戏，绿光与流苏都是氛围词硬塞的。改法：删绿光句、`supernatural presence` 换成 `the tomb feels sealed and airless`、`lantern tassels` 换 `loose earth and torn burial cloth`，动作 beat 与首帧统一成"shoves a decayed cloth-wrapped corpse aside, uncovering the bronze lantern"。

  **④ 空镜模板的"鬼影"会被画成真人**（s9 视频）
  s9 空镜视频末帧出现一个**金发白袍女子**，与 ep5（陈九斤 + 小满，汉墓）完全无关。原因是 `ghostly figure` 没有任何形态约束，模型按先验补了个人。改法：视频 beat 改成纯环境（`flame flares and steadies, dust motes drift`），守卫句写死 `strictly no people, no human figure, no face anywhere in frame`。重出 `p18_s9_video_00006__lc.mp4` 干净了；**代价是"照亮鬼影"这个叙事点没有落地**（首帧 `p18_s9_first_00008_.png` 同样只有灯与台阶），要补得单独给鬼影一版形态描述。

  **⑤ 8G 卡跑 960 长边会崩在解码段**（s1 视频）
  s1 视频连续三次（#2023 / #2026 / #2029）都跑到"采样 4/4"后 ComfyUI 进程直接消失，任务报"已从 ComfyUI 队列消失"。s9/s13 同一档 960 都成功——差别是 s1 是双人 + 4.45s。临时把 `models.h3_long_side` 从 960 降到 704 跑通（`p18_s1_video_00005__lc.mp4`，704×384），跑完已恢复 960。代价是 s1 比其它镜低一档分辨率，成片里会被放大到 832 宽，开场略糊。

  **本轮产出**：三镜首帧 s1 `00007` / s9 `00008` / s13 `00016`（全 pass 100 分）；三镜视频 s1 `00005` / s9 `00006` / s13 `00005`；`export/final_ep5_edit.mp4` 85.81s / 832×464 / 16fps / 20 段（剪辑工程版，含片头片尾卡、LUT、颗粒、转场、烧字幕）。

- **#338 三件收口修 + 一次真实重出（2026-12-21）**：用户拍板"只放开 ep5 三镜、顺手把两处判据修掉、脚本归档"。

  **① ep5 s1/s9/s13 定点放开景别（特写 → 近景）**
  三镜是三个场景的开场镜，`open_first_size` 的判据本该命中，但历史数据在 #337 之前就已落库，闸门不会回头改。手工改：`shot_size`/`framing_start` 写近景、清 `framing_end`、`qc_note` 追加 `景别:开场放开(特写→近景)#338`，并把 `image_prompt` 里对应的景别短语逐句替换（不整体 rebuild——20 镜视频素材都已出了，重建会让文本和素材对不上）。
  | 镜 | 原短语 | 改成 |
  |---|---|---|
  | s1 | `close-up two-shot, heads and shoulders` | `medium close-up two-shot, chest-up framing` |
  | s9 | `detail shot of the empty space` / `macro product shot` | `close shot of the empty space` / `tight product shot with surrounding context visible` |
  | s13 | `close-up, the subject fills the frame edge to edge` | `medium close-up, the subject occupies most of the frame with a little surrounding space` |

  **② 重出首帧时暴露的两个真 bug（都已修）**

  - **角色服装拆槽把裤子丢了**（`character_bible._seg_clothing`）：`_BOTTOM_WORDS` 里有裸 `short`，于是小满的 `coarse grey hemp short robe ..., faded blue cloth trousers, straw sandals` 被拆成 `top=patched sleeves` / `bottom=短袍`，**蓝裤整段被丢弃**。QC 拿"灰短袍"当她的下装去对，看到蓝裤就判"人物与资产不一致"，s1 连判两轮 fail（图其实是对的）。改法：下装词表去掉裸 `short`（只留 `shorts`），`robe/gown/tunic/袍` 归上装；下装槽允许后到的强下装词顶掉先前"归不进去"的段落。
  - **暗部深色被判成"换了衣服"**（`frame_qc` ⑧）：`#247` 早已为**发色**开了"读作黑不硬判"的口子，衣服没有。暖光洞窟里深灰汉服被 VL 报成"黑色衬衫"，s1 第三轮又 fail。改法：同一条口径管到上衣/下装——期望色是灰/蓝/褐/棕/深时，"画面读作黑"只记提示级，不扣分；期望是白/红这类亮色时照旧判死。

  **③ 空镜动作句的道具主语还原**（`script_service._restore_tool_subject`）
  中文「铁锹挖出半截发黑白骨」译成 `half-bone emerges from earth`，施动者整个消失，画面成了"白骨自己浮出来"（s7 的现场）。两层修：翻译 `sys_p` 明确要求"动作句必须保留施动者，不许改被动/无主语句"并给正例；组装层加程序兜底——中文动作以道具名打头、译文里又没有该道具的英文名时，把 `"<道具短名> in action, "` 补到句首（只对无角色镜生效，有人时主语是人）。道具短名取资产串首段的头 4 个词（`a rust-pitted spade with ...` → `a rust-pitted spade`）。

  **④ hand_qc 换判据**（`hand_qc`）
  旧的指骨比/指序量不出"两根手指粘成一根"（21 点仍落在原位、比值照常过），也量不出"多长一根"。新增三条，阈值全部来自本机 14 只**已验收正常手**的实测分布：
  | 判据 | 阈值 | 依据 | 级别 |
  |---|---|---|---|
  | 指缝粘连（相邻指尖距/掌长） | < 0.10 | 正常手 min 0.143 / p50 0.372，留 30% 余量 | fail |
  | 疑似重复指（长差 + 夹角 + 指尖距同时满足） | < 0.04 / < 10° / < 0.25 | 正常 p50 长差 0.169、夹角 16.8°；小指与无名指长差可小到 0.004，故只 warn | warn |
  | 巨手（手占画面宽度） | > 0.55 | 判据不知道景别，只提示不判死 | warn |

  **回归**：ep5 + ep7 共 45 帧跑新判据 → 12 帧检出手、33 帧无手（远景/道具镜）、**判畸形 0**，没有误杀任何已验收帧。

  **⑤ 模板 cfg 对齐**：`char_qwen_img2img.json` 的 `KSampler.cfg` 从 1.0 抬到 2.5，与首帧模板一致（cfg==1 时 ComfyUI 不走 unconditional 分支，负向词完全不生效）。

  **⑥ 临时脚本归档**：`backend/` 根目录 90+ 个 `_*.py` 与 `backend/tools/_*.py` 20 个，按"能不能重跑"分三档入库，索引见 `backend/tools/README.md`：`selftest/`（7 个纯内存自检，随时可跑）· `probes/`（19 个连真实数据的探针，只读为主）· `archive/`（86 个一次性补丁/数据修补，**禁止重跑**——`patch_*` 是改源码的字符串替换，`p18*/p19_*` 会覆盖已验收数据）。

- **#337 开场景别硬闸：开场镜不许顶到本场最紧一级（2026-12-21）**：#336 实测发现同一套视觉宪法下，两次切镜一次给 `远→全→中→近`（合规）、一次给 `特写→全→中→近`（开场跳级）——提示词里的"景别递进"只是软约束，采样随机性就能顶翻。

  **落点** `post_pipeline.open_first_size()`，在 `finalize()` 里**最先**执行（它改 `shot_size`，必须早于"`framing_start` 由 `shot_size` 派生"）。判据刻意保守，三条全中才动：
  1. 本场镜数 ≥3（2 镜的场次没有铺陈空间可比）；
  2. 开场镜 == 本场最紧一级；
  3. 本场存在比它宽 ≥2 级的镜（说明这场有铺陈，不是"全程特写"的特殊戏）。

  命中则放开一级（特写→近景），清空该镜落幅，并写 `qc_note`：`景别:开场放开(特写→近景)`——**改了什么必须留痕**，不能悄悄改。

  **验收**（四种情形全部按预期）：
  | 场景 | 构成 | 结果 |
  |---|---|---|
  | 1-1 | 特写/中景/近景 | 开场 特写 → **近景**（放开 1 镜，qc 留痕） |
  | 1-2 | 特写/近景/特写（全场都紧） | 不动（无宽 ≥2 级） |
  | 1-3 | 特写/全景（只有 2 镜） | 不动 |
  | 1-4 | 远景/中景/特写（开场本就宽） | 不动 |

  **真实数据 P18 ep5**：放开 3 镜（3 个场景各一次），景别分布告警从 `['中景5%', '特写50%']` 降到 `['中景5%']`——特写占比落回健康区间。

  闸在 `finalize` 里，**下一次重拆或 `rebuild-prompts` 才落库**；本轮只验证，没有覆盖 ep5 现有 20 镜的提示词（那批视频已出完）。

- **#336 `_PLAN_CTX` 5120 → 6144（2026-12-21）**：`#335` 复盘时量到 `_plan_system` 已 4165 字符（≈2600 token），叠上剧本块与资产清单后留给输出的只剩几百 token，而 Ollama 从**尾部**截断，被砍掉的正是末尾的输出格式要求。

  **真机实测**（P19 ep1「锁妖井边」前 4 块，同模型 qwen3.5:4b）：**76.1s 出 4 镜**，对比 5120 时的 75.3s 几乎无差别，8GB 卡上未见掉页；JSON 完整闭合、`why` 四镜齐全、`scene_intent` 落在第 1 镜，审计正常输出。

  **顺带观察（未处理）**：同一条宪法下两次跑，景别序列一次是 `远→全→中→近`（合规），一次是 `特写→全→中→近`（开场跳级到特写）。说明"景别递进"目前只是提示词里的软约束，采样随机性就能把它顶翻。要真正咬住，得在 `post_pipeline` 里加一道"开场不许用全片最紧一级"的硬闸。

  `_DETAIL_CTX` 保持 4608（层 3 的 system 仅 822 字符，无压力）。

- **#335 后处理仲裁层：三处 skill 冲突消解 + 审计合并（2026-12-21）**：从 #199 到 #334 八层 skill 是一条条叠上来的，每层都改 `camera_move` / `framing_*` / `light` / `prompt`，但**没有任何一处声明"谁说了算"**，于是后执行的推翻先执行的、日志计数变成虚的。本轮不新增创作规则，只立仲裁并合并重复检查。

  **冲突一：运镜被下游改回去**（真 bug）——`_enforce_motivated_camera`（先，5229）把没由头的运镜降成固定；`director_pass._fix_camera_arc`（后，5371）里有一段"动作句藏着运镜但机位写固定 → 认动作句"，又把 `camera_move` 改回推/拉。同一镜被判两次、结论相反，观众最后还是看到无由头的运动。**改法**：终审权归 `_enforce_motivated_camera`；`_fix_camera_arc` 不再改 `camera_move`，改为**剥掉动作句里"整句就是运镜"的分句**（固定机位 + 文字里写"镜头推近"等于给模型两条相反指令，本就该让文字服从机位）。新增 stats `camera_clause_stripped`。

  **冲突二：景别两套账**——出图读 `framing_start or shot_size`，统计（#333 QA）读 `shot_size`；`director_pass` 会写 `framing_start` 却不回写 `shot_size`，于是报告统计的是旧景别。**改法**：`shot_size` 是单一权威，`framing_start` 一律由它派生；固定镜不许留 `framing_end`（没有运镜就没有落幅）。

  **冲突三："画面有没有人"三套判据**——#334 手部约束看 `characters` 非空、空镜清洗与视频层去人物词各看各的；LLM 写"画面只有一个人"却给两个 characters 时，补手部约束和剥人物词会互相抹掉。**改法**：`post_pipeline.visual_has_people()` 一个判据——名单非空 **且**（动作句出现人名 / 出现身体部位词 / 景别是近景特写）。实测 P18 ep5 判出 14 个有人镜，与 #334 报的 14 个手部缺失镜完全一致（之前 s14 因动作句没写人名被漏判）。

  **新增 `backend/app/services/post_pipeline.py`**：
  - `OWNERS`：字段所有权表（`camera_move`=motivate 终审、`framing_start`=align_framing 派生、`light`=enforce_light、`image_prompt`=assemble 唯一入口……）。写给"想再加一层 skill"的人看：要改字段先确认自己是不是表里的所有者。
  - `finalize(shots)`：三件收口，每次返回"改了几镜"（可审计，不再是黑箱）。
  - 接入两条链路：拆解在 `shot_grammar.apply` 之后、组装提示词之前；`rebuild-prompts` 在 `director_pass.apply` 之后（否则重建出来的是收口前的状态）。

  **审计合并**（用户要的方向二）：`storyboard_skill.audit()` 把 #332 `plan_lint`（缺理由/套话）与 #333 `qa`（景别分布/运镜占比/重复 brief/预算）合成一份，`no_why` 取两者并集、只报一次。`shot_pipeline` 每场一次、`script_service` 整集一次；整集结果单独放进 `breakdown_episode` 返回值的 `audit` 键（**不塞 `prop_notes`**——那里会被 `sorted(set(...))` 压成 key 列表）。

  **验收**：
  - 合成脏样本：`固定 + "陈九斤猛地回头，镜头推近他颤抖的手掌"` → 动作句剥成「陈九斤猛地回头」；`shot_size=中景 / framing_start=近景 / framing_end=特写` → 对齐成中景、落幅清空。三项计数 `{cam_clause_stripped:1, frame_aligned:2, end_cleared:1}`。
  - 真实数据 P18 ep5：20 镜收口零改动（说明历史数据本就一致），审计报出真问题——`缺切镜理由 20 镜`（该集是 #332 之前拆的）、`景别分布异常 中景5% / 特写50%`（新规则抓到的老毛病）。
  - 端到端：重启后 `POST /episodes/5/rebuild-prompts` 20 镜全过，s2/s4 重建后仍带手部约束且不重复追加（`has_hand_guard` 幂等），s9（青铜灯空镜）不加，`framing_start == shot_size` 全对齐。

- **#334 提示词优化层：体检 / 手部约束补齐 / 五段式构造器（2026-12-20）**：用户给出提示词优化方法论（明确任务 / 设定角色 / 补充上下文 / 明确限制 / 固定输出格式 / 变量化）与几个在线优化工具，要求应用于提示词生成。

  **先说已经有的**：LLM 侧每个 system 本来就是"你是<角色> + 铁律（限制）+ 输出 JSON（格式）"；出图侧的 `assemble_shot_prompt` 六模块公式顺序即优先级。**缺的是"可检查"这一半**——提示词组装完直接进 workflow，没人回头看一眼它是否自相矛盾。

  新增 `backend/app/services/prompt_optimizer.py`：
  | 函数 | 作用 |
  |---|---|
  | `lint(text, kind, n_people, style_lock)` | 六道体检：`var` 未替换的 `{变量}`、`long` 超 1200 字符、`style_back` 风格锁不在前 40%、`indoor_weather` 室内写雨雪雷、`dup` 同一实词 ≥3 次、`hands` 有人却无手部结构约束 |
  | `enforce(shots, preset)` | 整集跑一遍；**只改一处**——缺手部约束时追加 `hand_guard()`，其余写 `qc_note` + 日志 |
  | `build_system(role, context, task, constraints, fmt)` | 五段式 system 构造器，新环节不必再手写长 prompt |
  | `optimize_draft(text, kind)` | 草稿 → 五段式（零 LLM，只补结构不编内容） |
  | `hand_guard()` | `anatomically correct hands, five fingers on each hand, hands consistent with body pose, no extra limbs` |

  **两条接入路径都要过**（这是本轮最容易漏的地方）：`_assemble_shot_prompts`（拆解时）尾部调 `enforce`；`reassemble_episode_prompts`（重建提示词）走的是独立组装代码，**不经过**前者——首版只在拆解路径加了体检，结果 `rebuild-prompts` 重建完 s2 提示词末尾依旧没有手部约束，等于白改。现已在 `fit_framing` 之后单点补上。

  **为什么 `dup` 第一版全是误报**：按"任意词 ≥3 次"统计，`the / with / frame / skin` 这类功能词与摄影模板词必然超标——ep5 20 镜报 19 镜有问题，真问题被噪音埋掉。现加 `_EN_STOP`（约 60 个功能词 + 摄影模板词）并只统计中文 ≥3 字、英文 ≥5 字符的实词，重跑降到 14 镜、全部是真问题（手部约束缺失 + `compass` / `bronze` 各一处真重复）。

  **手部约束为什么必须写正向**：`char_portrait_qwen.json` 的负向词在 `KSampler.cfg == 1.0` 时完全不生效（ComfyUI cfg==1 不走 unconditional 分支），NAGuidance 也治不了"几根手指"。抬 cfg 到 2.5 只是让负向能说话，**正向从来没要求过"手是五只手指"**——ep5 全部 14 个有人镜头实测都没有任何手部约束，正是 s2/s4 反复畸形手的直接原因。手部结构是纯解剖补丁、不含叙事意图，所以由程序自动补是安全的（不改变画面内容）。

  **真机验收（P18 ep5，提示词重建 + 重出首帧）**：
  - `POST /episodes/5/rebuild-prompts` → 20 镜全过；s2 / s4 的 `image_prompt` 末尾已带手部约束，s7（道具空镜）不加（正确）。
  - s2（陈九斤 + 小满双人对峙全景）重出：两人双手均自然垂在体侧，**无多手、无融合**，QC `pass`（100 分）。
  - s4（手掌特写）重出：五指分开、指节结构正确、无多余指，QC `pass`。
  - 反向验证：人为构造一条坏提示词，五个闸门（`var/long/style_back/indoor_weather/hands`）全部命中。

  API：`POST /api/prompts/lint`、`POST /api/prompts/optimize`（零 LLM，都不落库）。

- **#333 分镜 Skill 体系接进结构化分镜（视觉宪法 / 时间预算 / 三层范式 / QA）（2026-12-20）**：用户给出分镜 Skill 的九项能力（剧本结构化、视觉锚定、全局视觉策略、镜头规划与时间预算、构图设计、声音转场动作、提示词三层范式、连续性检查、QA）与四个开源框架（ai-director-skill / storyboard-prompt-skill / video-storyboard-gen-skill / storyboard-skills-v3），要求作用于结构化分镜。

  **先盘点，只补真缺口**——九项里程序**已经有的**：剧本结构化（`parse_script` 规则解析 + 层 2 切镜）、镜头规划（`CUTTING_RULES` 3~6s/镜）、构图设计（景别/机位/构图/运镜）、声音与转场（`sfx` / `transition_in` / `TRANSITION_GUIDE`）、连续性（`#329` entry/exit state + `#327` 三闸门）、提示词组装（`style_presets.assemble_shot_prompt` 六模块）。真缺三块，全落在新模块 `backend/app/services/storyboard_skill.py`：

  | 能力 | 实现 | 注入位置 |
  |---|---|---|
  | 视觉锚定 + 视觉宪法 | `constitution(db, project)`：画幅 + 风格 token + 色调/光比 + 镜头语言基线 + 剪辑基线，**≤300 字** | `_plan_system` / `_breakdown_scene` 的 system 开头 |
  | 镜头规划与时间预算 | `budget(total_sec, n)`：3~6s/镜反推镜数区间，报"超/欠" | 场级与整集 QA 报告 |
  | 提示词三层范式 | `THREE_LAYER_HINT`：基础设定 / 氛围画质 / 画面内容，三层不许互串 | `_detail_system`（层 3 单镜） |
  | 连续性 + QA | `qa(shots)`：景别分布、运镜占比、重复 brief、缺 why、时长合计；`format_report` 出人类可读日志 | 每场末尾 + 整集末尾 |

  **视觉宪法为什么必须从 Project 字段长出来**：`style_preset` / `aspect_ratio` / `light_grade` / `genre` 早就存在，但从来没以"一段可注入的文本"进过拆解提示词——于是每场各自决定色调和镜头语言，整集看不出是一套视觉策略。宪法里的风格 token 直接借 `get_style(...)["style_lock"]`，与出图用的是同一串词（两处不一致等于没锁）。实测生成 268 字（16:9 / 国漫仙侠 P19）。

  **三条护栏（沿用 director_skills 的教训）**：QA 全部**只报告不改写**。程序替 LLM 编一个切镜理由，正好掩盖"这刀没必要"；替它补一个景别，会把"全片都在动"这种失衡抹平。运镜占比上限 62%——全片都在动等于没有一处动是重要的。

  **真机实测（P19 ep1「锁妖井边」前 4 块，注入宪法后）**：`_plan_chunk` **75.3s 出 4 镜**，景别变成 `远景 → 全景 → 中景 → 近景` 严格递进（`#332` 那次同场景是 `特写 → 全景 → 中景 → 近景`，开场就跳特写，正是宪法要压掉的"无理由跳级"），四镜全带 why，第 1 镜带 `scene_intent`。宪法 268 字没有拖慢调用（对比 #332 的 78.7s）。同一套 `qa()` 回扫 P19 旧数据（ep7 25 镜）报出"缺切镜理由 25 镜"——那批是 #332 之前生成的，正好证明检测有效。

  上下文：宪法约 270 字 + 三层范式约 130 字，`_PLAN_CTX` 5120 / `_DETAIL_CTX` 4608 仍有余量，本轮未再抬（抬到 8192 会在 8GB 卡上往 CPU 换页）。

- **#332 导演思维注进三个 LLM 环节（2026-12-20）**：用户给出完整"导演思维"方法论（创作意图 + 视听决策 + 人物调度 + 观众心理 + 现场统筹），要求在「AI 写本集剧本」「结构化拆解」「分镜拆解」三个环节都生效。

  **落点**：新增 `backend/app/services/director_thinking.py`，四块独立 prompt 文本，字数分别是 287 / 243 / 335 / 223 字符（刻意压短——提示词一长，后段会被模型忽略，P9 s20 提示词 716 字符时场景词被顶到第 20 段就是前车之鉴）：
  | 块 | 注入位置 | 核心内容 |
  |---|---|---|
  | `SCRIPT_BLOCK` | `SCRIPT_FORMAT_SYSTEM`（AI 写本集剧本） | 落笔前三问（核心信息/观众情绪/站谁立场）；欲望与阻碍必须可见；动作只写拍得到的东西；关系用空间写；每场留信息差 |
  | `BREAKDOWN_BLOCK` | `_breakdown_scene` / `_plan_system`（结构化拆解） | 先给这场戏一句意图；场景写"怎么限制人物"，角色写"这场想要什么 + 可重复的身体习惯"，道具只登记真被用上的 |
  | `CUT_BLOCK` | `_plan_system`（切镜层 2）+ chunk 模式 | 五问必须能答；写不出理由的镜头砍掉或合并；形式服务叙事；关系用构图/站位表达 |
  | `DETAIL_BLOCK` | `_detail_system`（单镜层 3） | 用手段写不用形容词写（"手指悬在门把上方两寸" 而不是 "他很犹豫"）；空间信息优先；光只写局部光源与方向 |

  **新增两个字段（让"理由"可见、可复核）**：
  - `why` / `cut_reason`：这一刀为什么切（≤12 字，禁"好看/氛围/电影感"）。与 `camera_motivation` **刻意分开**——后者是"镜头为什么动"、被 `_enforce_motivated_camera` 用来降级无由头运镜；两者混用会让"没有运镜由头的推镜"借切镜理由逃过执法。
  - `scene_intent`：本场意图（≤30 字，只落每场第 1 镜）。
  - 落库：`shots` 表新增 `cut_reason` / `scene_intent` 两列（`db.py` 已有自动 `ALTER TABLE ADD COLUMN` 迁移，老库启动即补）；`persist_shots` 同时兼容 `cut_reason` 与 `why` 两种键（chunk 路径给的是 `why`）。

  **切镜自检** `plan_lint()`：零 LLM，报告"没写理由"和"理由像套话"的镜号，只打印不改——理由缺失时由程序替它编一个，正好掩盖了"这刀没必要"。

  **上下文预算**：注入后 `_plan_system` 从约 3.8k 涨到 4.2k 字符，`_PLAN_CTX` 4096 → **5120**、`_DETAIL_CTX` 4096 → **4608**。不改的话 Ollama 从尾部截断，被砍掉的正好是末尾的输出格式要求。两档都仍低于 8192 的掉页阈值（8GB 卡上 8k 会往 CPU 换页，单次调用 5 分钟起）。

  **验证状态（已真机实测）**：
  - **切镜层 2**：取 P19 ep1《雨夜半玉换剑意》场景「锁妖井边」前 4 块剧本，`_plan_chunk` 单次调用 **78.7s 出 4 镜**，四镜全带理由且都不是套话——`why` 依次为「极致反差制造开场钩子」「确立空间关系与权力高低」「视线连接，强调关键证据」「情绪转折，展示主角牺牲意愿」，第 1 镜带 `scene_intent`「绝境求生，让观众感受压迫与恐惧」，`plan_lint` 返回 `{"empty":[],"weak":[],"ok":true}`。旧 prompt 下这个字段根本不存在。
  - **剧本环节**：用 `SCRIPT_FORMAT_SYSTEM` 单独生成前 40 秒，输出落在"可拍的动作 + 空间关系"上（「跪在泥泞中，手中攥着半块断玉，指节发白」「立于井口高台，目光冷冽俯视」），而不是心理描写。
  - **实体环节**（pipeline 模式的结构化拆解）：`BREAKDOWN_BLOCK` 挂在 `_fill_candidates` 上——pipeline 模式下"登记实体"就是这一次调用，挂在切镜 prompt 上会白占上下文。chunk 模式则挂在 `_breakdown_scene` 的 system 上（`BREAKDOWN_BLOCK` + `CUT_BLOCK` 都进）。
  - 实测环境：ComfyUI 先 `POST /free {"unload_models":true}` 释放显存（6.3G → 1.1G），否则 Ollama 加载 qwen3.5:4b 会和采样抢卡。

- **#331 流程顺序纠正（配音→剪辑→成片）+ 道具设计图补全（2026-12-20）**：用户看 `?stage=export` 时提出两点——"配音之后应该是剪辑流程，最后才是成片，现在顺序好像是反的"、"场景里涉及的道具最好也有专门的道具设计图，避免分镜时道具形象不一致"。

  **① 前端阶段顺序**：`frontend/src/App.jsx` 的 `STAGES` 原为 `… → voice → export → edit`（剪辑排在成片之后），侧栏与 `WizardBar` 的 prev/next 全按这个数组走，于是向导会催"先出成片、再去剪辑"。现改为 `voice → edit → export`，并 `npm run build`。校验方式不靠肉眼：读 `dist/assets/index-*.js`，按字节偏移确认 `key:"voice"` < `key:"edit"` < `key:"export"`（实测 770854 < 770897 < 770939）。

  **② 后端全流程插进剪辑**：`pipeline_service.full_pipeline` 原顺序是 首帧 → 视频 → 转场 → TTS → `export_final`，**剪辑（EDL/`edit_render`）在全流程里一次都没被调用**，剪辑页只是成片之后的手工补救。现在 TTS 之后插入 `edit_edl.build + save` 与 `edit_render.render`（独立占一步，`steps_total` +1，两处重算分支同步改），失败不阻断成片（进 failed 列表继续）。`db.py` 的任务文案同步改为"首帧→视频→配音→剪辑→成片"。

  **③ 成片环节改吃剪辑版**：`edit_render` 产出的 `final_ep{eid}_edit.mp4` 本身已含调色/转场/变速/入点效果/BGM/片头卡 + 台词轨 + 烧录字幕，比 `export_final` 从 shots 硬拼的那条更完整。`voice_service.export_final` 现在开头先查这条剪辑版，存在就直接采用为 `final_ep{eid}.mp4` 并返回 `{"source":"edit"}`；不存在才落回老路径（保留兜底，不破坏无剪辑工程的集）。

  **④ 道具设计图（为什么之前几乎没有）**：拆解的道具晋升只看 LLM 写进 `props` 字段的名字，而 LLM 对"环境里的东西"很吝啬——会写"小满双手握着铁锹疯狂挖掘"，但不会把「铁锹」列进 props。P18 全片因此只登记了青铜灯、罗盘两件，画面上反复出现的铁锹/白骨/短刀全部没有设计图，每出一镜底模就重新发明一次它们的形状，跨镜形象必然不一致。
  - 新增 `backend/app/services/prop_lexicon.py`：40 件"可搬动实物"词表（照明/工具/容器/钱币/纸质/遗骸），每件带一条**稳定的英文外观描述**（形状/材质/颜色/磨损/相对尺寸），以及动作别名（"拔刀/持刀/刀身"→短刀）。石门、石棺、石壁这类长在场景上的结构件一律不收（收进去会多出一堆诡异设计图，项目 9 的 s17/s18/s21 就是这么坏的）。
  - `_finalize_props` 接入词表扫描：名字归一之后，把"镜头里真的出现、却不在 props 字段里"的实物并入 `ref_counts` 走原有晋升闸门，日志 `[#331] 词表扫到 N 件实物`。
  - 新接口 `POST /api/episodes/{eid}/props/sync?dry_run=`（补登记，写 `props` 表并落 `base_prompt` = 词表外观）与 `GET /api/props/lexicon`（词表浏览）。
  - 项目 18 实测：ep5 扫描命中 铁锹×2、白骨×2、短刀×1（别名命中 s11"拔刀"），已登记为 prop 12/13/14，并回填到 s6/s7、s7/s8、s11 的 `props_json`（props_json 是"这一镜有哪些道具"的唯一来源，库里有但镜头没引用等于没用）。

- **#330 P18 ep5 整集重跑 + 质检判据五处纠偏（2026-12-20）**：用户在 #329 后要求「全部重跑一遍」，跑起来又说「一直在报错」。先查"报错"是什么：内置浏览器 `tab.dev.logs` 无 error、`/api/` 无 4xx/5xx、`tasks` 表无 failed、ComfyUI `/queue` 正常占用 GPU —— **用户看到的"报错"是分镜卡上的红字「质检不通过」**，不是接口或任务异常。

  **① 首帧重出把通过率打回 10/20**
  - `POST /api/episodes/5/batch-frames {"redo":true,"chain":true}`（task 1989，约 55 分钟），旧首帧 16 pass/4 fail → 新首帧 **10 pass/10 fail**。
  - 逐镜读 `qc_note` 分类：**6 镜真缺陷**（s6 指骨比 1.377/1.554 手指畸形、s11 罗盘没入画+服装漂移、s13 青铜灯像海报、s14 内容与动作不符、s16 分格拼版、s17 服装漂移），**4 镜判据误杀**（s5 空镜被判"3D"、s5/s7 景别、s7/s8 灯与骨头算多余、s12 尸体当活人）。

  **② 质检判据五处纠偏（`frame_qc.py`）**
  - **多余物词根匹配**：2-gram 落空后按共享实字放过（"骨头"vs 卡片"白骨"），s8 当场由 fail 转 pass。
  - **照明白名单**：火把/油灯/灯笼/蜡烛/烛台/火盆/壁灯/提灯/马灯 → 不算多余物。场景卡写着 dim flickering torchlight，镜头卡不必逐镜点名灯。
  - **空镜尸体**：镜头卡正文含尸体类词且画面 1 人 → 放过。VL 对死人的描述常常只有"一张脸/闭着眼"，要求描述含"尸/血"这条路走不通（s12 实测两项都失败）。
  - **空镜画风**：空景没有皮肤/织物参照，VL 把暖光冷调的写实空镜判成 3D 是常态 → 空镜不做画风判死，画风锁交给有人物的镜头守。
  - **空镜景别容差 2 档**：空镜没有人物当"身高尺"，15 度仰角墓道全景被判"近景"、白骨前景被判"全景"都是实测误判。

  **③ 服装措辞统一（20 镜提示词 + 角色定义）**
  - 原措辞 `tattered dark grey hanfu top, loose black trousers` 在模型侧被画成黑长袍/黑短袖和灰色紧身裤。改成显式正向：`worn long-sleeved grey hanfu robe reaching the knees (medium grey, clearly lighter than black…)` + `loose black wide-leg trousers (pure black, not grey, not skinny)`。
  - 全部首帧提示词追加单幅负向 `single continuous frame, no panel borders, no split screen, no collage, no grid lines`（治 s16 拼版）。

  **④ 空镜模板吃掉了工具主语（s7）**
  - 实证：s7 卡片是「铁锹挖出半截发黑白骨」，落到 `image_prompt` 只剩 `detail shot of the empty space, no people, the place itself is the subject, half-bone emerges from earth` —— **铁锹和"挖"这个动作整个消失**，画面自然成了一根静物白骨。同批 s17「脚滑跌入流沙」也被压成"站在石棺前的人"。
  - 本轮先以定点补强文案修复（铁锹切入土、土块崩落、骨半露；靴子踩破硬壳、左腿陷进流沙、身体后仰失衡、青铜灯倾倒），重出后两镜通过；**模板层"空镜 + 工具主语"的通用修法仍未落代码，已记入待办**。

  **⑤ 结果**
  - 首帧 **20/20 pass**（`docs/screenshots/p18_ep5_firstframes_sheet.png` 逐格标 qc）；s7 拿到铁锹+白骨+飞土、s17 拿到跌入流沙+倾倒的灯。
  - 视频链路：清空 `video_path` 后 `POST /api/episodes/5/batch-videos {"with_end_frame":true}`（task 2007，20 镜 + 5 个尾帧，8G 卡约 2 小时）→ `POST /api/episodes/5/export-final` 出成片；日志 `backend/data/projects/18/_rerun_videos.log`。

  **⑥ 首帧 cfg 1.0 → 2.5：负向词从"写了但没生效"变成"真生效"**
  - 用户看 s2 原话说「图多了一只手」，并指出之前明明加过负面提示词。查证结果：`negative_for()` 里那串 `extra fingers, fused fingers, six fingers, malformed hands, oversized hands, macro hand…` 确实齐，但首帧模板 `char_portrait_qwen.json` 的 `KSampler.cfg = 1.0` —— **ComfyUI 在 cfg==1 时不算 unconditional 分支，正负条件不做差，负向词一个都没进采样**。负向唯一渠道是 `NAGuidance(nag_scale 4.0)`，NAG 管整体质感（lowres/水印/糊），管不了"几根手指"。
  - 改法：`cfg 1.0 → 2.5`（`workflows/char_portrait_qwen.json`）。`load_template` 每次读盘无缓存，改完即时生效，不用重启后端。
  - **硬证据**：ComfyUI `/history` 里新提交的 prompt `ac6a538a…` 的 `KSampler.cfg = 2.5`，同批更早的 `240164d4…` 仍是 1.0。
  - **耗时实测**：s2 162 s、s4 124 s（cfg 2.5），同镜 cfg=1 时约 85–90 s —— 慢 40–80%，不是理论上的"翻倍"（NAG 本来就在算注意力引导）。
  - **画面实测**：s4 从"四指挤成一坨"变成五指结构清楚、指缝分开；s2 的畸形前伸手消失（双手改成交叠抱灯）。**代价**：s2 构图从半身退成全景，与卡片"近景"不符 —— 负向生效会连带改变构图取向，已在文档记边界。
  - 另一个独立缺口：`hand_qc.py` 用 MediaPipe 21 点，只测**指骨比与指序**，测不出"指缝粘连/多指融合"（s2 被强行拟合成正常骨架 → "手型正常"），手掌正对镜头时关键点直接检测失败（s4 → "未检出手，跳过"）。所以这两镜是整个 QC 判据的盲区，不是阈值问题。

- **#329 P18 分镜"各演各的"：承接、因果、像素约束三层修复（2026-12-20）**：用户看完成片原话是「所有的分镜完全没有关联性，各自演各自的，没有叙事逻辑，没有承接，完全不知道发生了什么」。逐字段读 `shots` 表后确认这不是"某一镜画错了"，是**三层同时缺失**，任何一层单独修都看不出效果。

  **① 承接文案是空的（`continuity.py`）**
  - 实证：修前 20 镜的 `continuity_guidance` 全是机位模板句（`same staging as the previous shot … 180-degree line`），`prev_summary` 里 `en_act` 只接受纯 ASCII 的 `action`，而拆解写的是中文 → 一律为空 → 退化成 `continuous scene from the previous shot`。**20 镜里有动作承接的 0 镜。**
  - 修法：`en_act` 优先取翻译层 `_en.action`；`prev_summary` 改成 `continues directly from the previous shot, which ended with: <上一镜 state;action>; pick up the same pose, same hand position, same props, same light and same character look`；新增 **`entry_state` / `exit_state`**（本镜入口 = 上一镜出口，出口写 `ends with: …`）与中文版 `*_cn`；占位词（`无角色动作/静止`）不再被当成"上一镜在做什么"。
  - 落库：`shots` 加 4 列（`db.py` 迁移 + 模型 + `api.py` 序列化 + `script_service` 写回）；`shot_service` 拆分镜时清空，避免新镜挂着上一镜的承接句。
  - 实测：动作承接 **0 → 17/20 镜**（另 3 镜是跨场首镜），`entry/exit` **20/20 全部有值**。

  **② 拆解缺因果 + 无主的手（`shot_consistency.fix_orphan_action`，三闸门升为四道）**
  - 实证：s6 `characters=[]`、`props=[]`，动作却写「手握着铁锹疯狂挖掘」；s7「铁锹挖出白骨」同样没有主体；s8「白骨悬浮旋转」凭空出现。落到首帧提示词就是"一只凭空出现的手"。
  - 修法：`characters` 为空但动作含肢体词（手/手指/握/抓/提/拖…）→ ① 继承上一镜的人 → ② 退到全片首个出场角色 → ③ 都没有就改成环境动作；文案同步打理（`手握着铁锹…` → `陈九斤双手握着铁锹…`）。
  - 拆解 prompt 加"叙事链自检"硬约束：同场不许重复起手 / 新道具新人物首次入画必须有上一镜铺垫 / **空镜不许写手部动作** / 连续动作才用 `match_cut`。
  - **rebuild 路径同跑**（只跑不删镜的越界/孤儿/定帧三项）——否则老项目点「重组装提示词」会把错误原样保留（本轮实测就是这个坑：第一遍重算后 s6 仍未修）。
  - 实测：s6 → `characters=["小满"]` + `小满双手握着铁锹疯狂挖掘`。

  **③ 生成侧没有任何像素约束（`shot_service._continuation_end_frame`）**
  - 实证：修前 `needs_end_frame` 几乎全 0、`end_frame_path` **全空**，每镜都是单帧 i2v 自由演化，镜与镜之间没有一帧是相连的——"各演各的"在物理上就成立。
  - 修法：同 episode、idx 紧邻、同场、人物有交集且人数差 ≤1、景别跨度 ≤1 档（wide/mid/close）、下镜首帧存在 → **把下一镜首帧当本镜尾帧**，走双帧 i2v。同时把接续纳入 `has_end`（提示词改"首尾帧"措辞、解除单帧 49 帧封顶），H3 / Wan 两条模板分支都接。
  - **判据调整过两轮**：首版要"景别同族 + cast 完全相同"，只命中 1/20——正常剪辑语言（全景→近景→特写）几乎永远接不上；放宽到"跨度 ≤1 档 + 人有交集"命中 6/20；跑完端到端后再补一条 **下镜首帧自身 QC 不得为 fail**（s13 接的 s14 首帧质检结论是"分格拼版"，废帧当尾帧会把格线拉进本镜末段），最终 **5/20**（s2/s7/s10/s18/s19），其余 15 镜是不同主体的正反打/空镜/跨场/废帧，主动不接（硬接会把 A 的脸拉到 B 身上）。
  - 实测：可双帧接续镜 **0 → 5/20**，判定结果逐镜打印核对。

  **③b 视频端到端验证（不是只看数据库）**
  - s13（shot 46）真跑一镜：task 1988，`vid_h3_turbo`，产物 `p18_s13_video_00002__lc.mp4`（4,193,305 B，960×544@24fps，107 帧，4.46 s，meta `end_frame: true`）。
  - **接线层有硬证据**：ComfyUI `/history` 里该 prompt 的原始输入是 `LoadImage 110 = p18_s13_first_00006_.png → first_frame`、`LoadImage 111 = p18_s14_first_00002_.png → last_frame`、`length=107`——首/尾帧确实进了采样图。
  - **画面层偏弱**：`docs/screenshots/p18_s13_cont_endframe.png` 三联对比显示，turbo 4 步 LoRA 对 `last_frame` 收敛力弱，末帧仍是"人举灯"而没被拉到 s14 的静物特写。结论：双帧接续在 turbo 档只能保"同人同场同光"，像素级接缝要靠全步数档或末帧 anchor 重采样（本轮未做，已记入文档边界）。

  **④ 分镜页把承接摊开（`App.jsx`）**
  - 卡片在 #323 承接条下新增一行 **`切入：… / 转出：…`**（中文，hover 看英文原文）。证据：`docs/screenshots/p18_cont_bridge.png`。

  **完整诊断与实测**：`docs/smoke_p18_continuity.md`。

- **#328 视频→成片两个静默截断缺陷（2026-12-20，P19 续跑查出）**：P19 的 25 镜 i2v 跑完、走成片时发现"片子比剧本短、而且几乎没声音"，顺链查出两处**不报错但吃掉内容**的截断。

  **① 镜头时长被 49 帧封顶，整集越拼越短**
  - 现象：拆解里 4–5s 的镜，出片一律 3.06s（49 帧 @16fps）；`export_final` 按视频**真实长度**拼接，103s 的戏拼出 ~80s，台词字幕随之前移。
  - 根因：单帧 i2v 为防末帧跑飞封顶 49 帧（`length = min(length, 49)`），但下游没人把时长补回来。
  - 修法（`shot_service.generate_shot_video`）：出片后做**时长对齐**——`_ffprobe` 实测时长与 `shot.duration` 差 >0.25s 且目标 ≤1.75 倍时，用 `setpts=PTS×(want/got)` 等比重定时（动作节奏还原，不补静止帧；上限 1.75 倍避免 2s 撑成 5s 的慢动作），产物落 `*_rt.mp4` 并写回 `video_path`，meta 里记 `retime:{from,to}`；失败只告警不毁片。
  - 实测：P19 25 镜 21 镜需要对齐，全部落在 4.00s / 4.94s，逐镜 `实际/目标` 25/25 `OK`（`docs/screenshots/p19_video_frames_sheet.png`）；成片 102.81s ≈ 拆解总时长 103s。

  **② 103s 成片音轨只有 4.79s（台词被自己截掉）**
  - 现象：`final_ep7_mix.mp4` 的 audio 流 4.79s / 2 kbps，片子后半段完全无声，但 SRT 时间轴是对的——画面对、声音没了。
  - 根因（`voice_service.export_final`）：台词轨滤镜链是 `adelay=开始时间, atrim=0:remain`。先延迟 N 秒再"从 0 开始截 remain 秒"，截掉的正好是延迟后那段台词本身；只有开场 0.15s 起、remain 又够长的头几句能活下来。`remain` 本意是"镜内可用时长"，被当成截取终点用了。
  - 修法：`atrim=0:{start+adur}` + `asetpts=PTS-STARTPTS`（截到本行结束，而不是截到镜内时长）；并在 `amix` 之后补 `atrim=0:{total_dur}`，把混音结果掐到成片总长，避免容器时长被音频撑长。
  - 实测：音轨 101.53s / 60 kbps；ASR 复核 19 行覆盖 07s→100s，台词确实铺满全片。

  **③ 顺带记录的两次环境故障（非代码）**：批量末尾 ComfyUI 进程自行退出（s22–s25 报 `All connection attempts failed`）→ 重启后 `batch-videos` 幂等补跑；s23 卡在采样 4/4 超 40 分钟、`/interrupt` 无效（8G 卡解码换页卡死）→ 结束进程树重启、单镜补跑。结论写进文档：**这类推理中卡死只能重启进程，interrupt 不生效**。

- **#327 国漫风格锁冒烟（P19）暴露的 5 处缺陷（2026-12-20）**：用户要求「新跑冒烟测试，尝试不同风格锁，检查问题并修复」。换了与 P18（写实摄影 `cinematic_film`）、P17（3D 族）都不同族的 `guoman`（国漫新番，2D 族，风格锁里带 `semi-realistic cel shading`）新建 P19（`genre=xuanhuan_xianxia`、16:9、25 镜），全链路实测后修掉下面 5 条，每条都有"修前/修后"画面。

  **① 2D 族双人合成镜漂成 3D（最严重，11/25 镜）**
  - 现象：单人镜是赛璐璐国漫，同一场的双人合成帧却是 3D 半写实 + 洞内火把，质检判「要 2D 动画，画面是 3D」。
  - 根因三层：合成底模 `img_qwen_image` 是半写实先验；风格锁只写在提示词第 1 段（编辑/合成类模型对头部服从度低）；`_ANTI_NEG_BY_FAM` 里动漫族**故意不含** `cgi / 3d render`（防塑料感误伤），导致 3D 渲染没有任何负向拦截。
  - 修法（`shot_service.py`）：新增 `_fam_anchor(preset)`——2D 族返回「句尾族锚 + 反族负向」（`single flat cel-shaded 2D animation frame, clean ink lineart…` / `3d render, cgi, octane render, unreal engine, pixar style, disney 3d…`），3D 族反向给；**合成路径与单镜路径都接**（单镜侧接在 `negative_for()` 与落库前 prompt 收口处）。
  - 实测：修前 25 镜 11 镜被判 2D/3D 不符；修后 **0 镜**，整批质检从 9 pass/16 fail 变 **17 pass/8 fail**，剩余 fail 全是内容级（道具没入画、多出物件、服色偏差）。

  **② 合成路径把「暴雨夜外景」写成「洞窟 + 火把」**
  - `_merge_tail` 原来只判"前现代 + 夜"就无条件追加 `dark enclosed ancient interior … no daylight`，`[外][夜]` 的井边被合成成室内、雨也没了。改为内外景分档：室内原句；室外 `outdoors at night in heavy rain, torch flame and oil lanterns are the only light sources, wet stone reflecting flames, rain streaks visible, no electric light / no modern buildings`。
  - **二修（值得记的坑）**：首版用子串判室内，被镜头卡自身的英文骗了——`with headroom above` 命中 `room`、`streaks at temples` 命中 `temple`，`int_ext=外` 仍走室内分支（s21 实测变砖墙洞窟）。改成 **`int_ext` 含"内/外"时作权威**，为空才退回关键词，且用 `\b` 词边界。

  **③ 道具/场景跨表 id 撞号，资产任务被误合并**
  - `queue._target_key()` 原来只取 `(type, id)`：`scene 9` 与 `prop 9` 撞号，prop 9（碎玉）的 `asset` 任务被判成 scene 9 的重复，直接 `cancelled`（0 秒完成、无产物）。
  - 修法：去重键并入 `entity_type / role`。验收：`POST /api/regenerate` 单资产重出可正常落 `p19_prop9_main_*.png`。

  **④ 拆解四类机械错误 → 新增三闸门模块**
  - 新增 `backend/app/services/shot_consistency.py`：`fix_offcast_subjects()`（主语不在 cast 表里按"谁有对应肢体"改写）、`dedupe_shots()`（同拍指纹 + 文本相似度 0.82 去重，`_KEEP_RE` 保护碎/裂/爆/纹/爪/令牌等高信息镜）、`de_freeze()`（`定帧` → 环境微动，否则 i2v 真冻住）、`fix_self_vfx()`（自己的特效掐自己 → 可拍的反噬写法）。
  - 在 `script_service` 的 `_finalize_props` 之后、轴线执法之前串起来；道具侧补别名合并（`断玉→碎玉`）、body-vfx 词（`青纹/青色利爪`）不再当道具、手持单次出现即晋升道具。
  - 实测：首轮 32 镜 → 重拆 25 镜，主体越界修正 2 处（s19/s20 苏清→林晚）、去重 5 镜、定帧 0、自噬 0。

  **⑤ 环境层：ComfyUI 单任务卡死 30+ 分钟**
  - 一次 3 参考合成任务在 8188 `running` 超过 30 分钟不动，后面积压全部堵死；`/interrupt`、删队列均无效（卡在节点内部），GPU 100%、显存 7.3/8.2GB。
  - 处置：确认 8188 只有一套 ComfyUI（父子两进程）→ 结束进程树 → 按原命令行重启；重启日志 `Initial CUDA memory: 3.78GB free / 8.00GB total` 说明启动前约 4.2GB 已被其它程序占用，8G 卡上 3 参考合成极易换页。
  - 代价：重启瞬间在跑的 s2–s7 判失败（环境原因，非代码），已重跑补齐。

  - 相关文件：`backend/app/services/shot_service.py`、`backend/app/services/shot_consistency.py`（新增）、`backend/app/services/script_service.py`、`backend/app/scheduler/queue.py`、`docs/smoke_p19_guoman.md`（本轮报告）、`docs/screenshots/p19_firstframes_sheet.png`、`docs/screenshots/p19_s2_merge_before_after.png`。
  - 未解决（已写入报告）：少将造型"现代军装感"（角色资产服装需年代档）、令牌没进资产库、8 镜内容级 fail（道具没入画/多物件/服色偏差）、首帧 2–2.5 分钟/镜、视频 5–6 分钟/条。

- **#326 QC 内容判据接角色年龄表 + GPU 任务串行锁（2026-12-20）**：P18 收尾留了两条尾巴——① QC 把"措辞/年龄的取证偏差"当成画面错误，S1 连判 4 轮 fail、白烧 20 分钟；② 手工逐镜并发 5 条视频时有 3 条被判 `interrupted`，同一张 8G 卡上两条 i2v 撞在一起。这轮把两条都从根上改掉。

  **① 内容判据接年龄表（`frame_qc.py`）**
  - 新增 `_cast_age_table(db, shot)`：从 `characters.prompt_json` 经 `character_bible.bible_of()` 解析出「名字 → 年龄 / 性别 / 是否未成年」，随 QC 结论一起存进 `evidence.cast_age`（S1 实测 `[('陈九斤', 0), ('小满', 12)]`）。
  - 新增 `_norm_action(text, names)`：角色名先换成人称符号，再把 30 余种人称说法（成年男性 / 中年男人 / 女孩 / 少女 / 人影…）归一到「人」，最后把 17 组近义动词归一（拽住|拉住|抓住 → 抓；蹲下|蹲伏 → 蹲；举起|托起|端起 → 举…）。归一后两边只留"谁做了什么"，2-gram 比对才有意义。
  - 判定顺序：2-gram 有重合 → 过；归一后零重合但落在同一动作组 → 过（理由写明"近义改写成同一动作（抓）"）；零重合但年龄表说"表里是 12 岁儿童、画面描述全用成年称谓" → 过，记取证偏差，**不判内容无关**；三条都不成立才按老口径判 fail（仍要求原句 ≥6/≥12 字、非"纯站立"笼统句）。
  - 实测（P18 S1 重检 #1958）：`verdict=pass / score=100`，理由「近义改写成同一动作（抓）：成年男性拉住成年女性…」——同一帧此前连续判 fail。反例仍 fail：卡写「举刀劈向尸体颈骨」、画面「女孩坐在石阶上数铜钱」→ 无重合、年龄表无冲突 → 判死。

  **② GPU 任务串行锁（`scheduler/queue.py` + `adapters/comfyui_adapter.py`）**
  - 队列层新增 `_GPU_TYPES`（37 类）+ `is_gpu_task()`：**要不要拿显卡串行锁由队列自己判**，白名单类型一律持全局锁，调用方传 `heavy=False` 也不作数（"只升不降"）。此前这条判定散在 `api._run_task` 里，任何新派发点忘传 `heavy` 就成了并行上卡。
  - 同目标去重：`_target_key()` 取 `shot_id/episode_id/...`，同一镜头的同类型任务已有在跑/排队时，新任务直接标 `cancelled`（文案「已合并：同一目标的任务 #x 在跑/排队中」），避免两条都跑完、先后覆盖同一份产物。登记表带 30 分钟过期判定，进程中途崩溃留下的骨头不会永久挡路。
  - 适配器再加一层进程级闸门：`run()` 拆成"闸门外壳 + `_run_locked()`"，按事件循环建 `asyncio.Lock`。队列锁只管经过任务队列的调用，预览/脚本修正/同步接口绕过队列时，这层保证**进程内同时只有一个 ComfyUI prompt 在飞**。
  - 可观测：`GET /api/settings.effective.queue` 新增 `gpu{holder,queued,queued_count,busy}` 与 `comfy_gate{busy,holder,waits}`；配置面板「任务队列」页文案直接显示"显卡被 #1958 占着 / 排队 2 条"。
  - 实测 A（单元并发，4 任务同目标一条重复、全部 `heavy=False`）：`max 并发=1`，执行顺序 1958→1959→1960，重复那条 `cancelled`，登记表无残留。
  - 实测 B（HTTP 真跑，S1/S5 两条首帧质检同时派发）：`#1958 running / #1959 pending「排队中：前面还有 1 条在等 GPU」`；1958 完成后 1959 才转 running，两条各自 done。
  - 已知边界：串行锁是**进程内**的（单 uvicorn worker 前提）；多 worker 部署需要换跨进程文件锁/Redis 锁，当前架构不涉及。


- **#325 P18 冒烟（电影写实·盗墓）暴露的 9 处缺陷（2026-12-19）**：用户要求「新跑冒烟测试，电影写实风格，盗墓类，检查问题并修复问题」。新建 P18（`style_preset=cinematic_film` / `genre=xuanyi` / 16:9，ep5《流沙下的第一层谎言》20 镜、2 角色 3 场景 2 道具），逐环实测定位并修掉下面 9 条，全部经"库内数据 + 出图"双层验收。
  1. **中文漏进英文提示词（最严重，静默）**：`reassemble_episode_prompts` 里 `_translate_shot_slots_sync` 用 `asyncio.get_running_loop()` 探测"能不能直接跑"——在 **async 路由**（`confirm-candidates`）里探测成功就 `return` 跳过翻译，于是 rebuild 后 20 镜每条视频提示词带 5–36 个汉字（`[0s-1s] 陈九斤满脸血污死死拽住…`）、图像提示词带 `night, 冷蓝主光 + 低反差`。改成"有事件循环就另起线程 `asyncio.run` 跑完再返回"，失败打 `[#325] 重组装翻译失败`。**验收：20 镜 `video_prompt`/`image_prompt` 汉字数全为 0。**
  2. **紧景别带宽景词**：空镜用 `style_lock_for("scene", preset)`，其尾巴写死 `environmental photography, wide establishing view, natural location lighting`；`golden_structure.SHOT_TASKS["establish"]` 另有 `spatial layout fully readable`。于是 3–4s 的灯/骨/血特写里同时写着"交代整个空间"。新增 `director_pass.fit_framing(text, size)`（`size_idx>=中景` 时摘宽景词，全景/远景不动），在拆解与 rebuild 两条路径的 `image_prompt`/`end_frame_prompt`/`video_prompt` 收口处各调用一次。
  3. **有人物的镜头被当空镜组装**：`"style_lock": ... if char_looks else style_lock_for("scene")`、`strip_empty_set(...) if char_looks` 全用**角色外观槽**判"有没有人"；拆解时资产还没确认、`char_looks` 全空 → 20 个人物镜整段按空镜写（无外观词、`unoccupied interior space` 不被清）。两条路径各引入 `_has_cast = bool(characters)` 统一判定。
  4. **年代词错灌（汉代墓里挂日光灯）**：`genre=xuanyi` 的 hooks 按都市刑侦写，`flickering fluorescent lamp` 直接进 20 镜视频提示词。`script_service` 新增 `_era_guard()`：命中古代/墓/宫殿/客栈等前现代线索时整段摘掉现代电气/办公/刑侦词（**故意不含"民国"**，它有自己的年代包）。**验收：20 镜 0 处 `fluorescent`。**
  5. **12 岁角色出图变成年女性**：槽位是 `female, 12s, apprentice`（补全模型照 `40s` 的模子写），底模把 `12s` 当成年复数，三视图出成 20–25 岁。三处修：`sanitize_asset_slots` 把 `<18` 的 `Ns` 归一成 `N-year-old child` 并补比例锚；`style_presets.character_view_prompt` 新增 `_minor_clause()` 在尾部压一次（`clearly a child, narrow shoulders, roughly six heads tall, no adult physique`）。**验收：重出小满三视图 = 12 岁女孩、汉代麻布短褐 + 草鞋、背视图正确。**
  6. **空镜写"腰以上"**：`framed from the waist up, the whole upper body and face stay inside the frame` 只判景别与"有道具"，不看有没有人——P18 S6「空墓道里铲子挖土」被要求"上半身留在画内"，模型只能硬塞半个人。两条路径都补 `_has_cast`。
  7. **双人特写自相矛盾**：`close-up two-shot, the subject fills the frame edge to edge, no empty room around it`——两个人在"一个人占满画幅"的框里。`fit_framing` 新增 `n_cast` 参数：≥2 人时换成 `heads and shoulders of both figures share the frame, both faces readable`（4 处调用点全部传人数）。
  8. **双人合成的夜景先验写死成"城市街道"**：合并指令里 `cool blue street-lamp key light, wet pavement mirroring the lamps` 对任何夜景生效——汉代墓室的师徒特写被合成成"雨夜城市街道 + 路灯 + 电线杆"。改成按场景年代分档：前现代/封闭室内 → `lit only by warm torch flame and a dim oil lamp … no electric light, no street lamps, no wet asphalt`；现代都市沿用原句。同时把"同地平线全身站立"那串全身语言从特写分支里拿掉（原来先要求全身站姿、末尾才补 `close-up`，模型按先出现的先验落笔）。
  9. **角色外观三件套缺失**：候选补全对「小满」只回 `identity + appearance`，没有 `face / hair / clothing` → 三视图的衣服是模型现编（首版出了现代青绿 T 恤），分镜里这个角色只剩 `female, warm skin` 两个词，跨镜锁不住。`prefill_candidates_batch` 新增 `_fill_char_look()`：缺 `face/hair/clothing` 时单独再问一次造型（去表情词、去"手里拿着…"这类随身物，遵守定妆照"双手空着"的规矩）。
  - 相关文件：`backend/app/services/script_service.py`、`backend/app/services/director_pass.py`、`backend/app/services/shot_service.py`、`backend/app/style_presets.py`。
  - **（续）跑首帧时又暴露 7 处"空镜下单画人/画现代物件"的缺陷**，全部有画面实证：
  10. **空镜被注入"成人 1.7m"尺度锚**：`real_scale.scene_clause()` 对任何场景都补 `a standing adult is 1.7 m tall`，S5「墓道深处空镜」因此画出一个穿军绿衬衫 + 蓝牛仔裤的现代男人。改成 `scene_clause(text, with_person=False)`：无人镜只给建筑尺度（`stone blocks about 0.4 m across`），不给成人锚。
  11. **空镜套用人像特写句**：`shot_service` 里 `if framing_start in (特写,近景): prompt = head and shoulders framing only, the face occupies most of the frame…` 不看有没有人——S9「青铜灯亮起照亮鬼影」的提示词里同时写着"脸占满画幅"和"no person in frame"两句互斥的话，灯被画成现代提灯、鬼影没出现。无人镜改器物特写句（`the object fills most of the frame, surface texture and edges readable`）+ 负面 `person, human figure, face, standing figure`。
  12. **空镜吃到 identity_boost**：QC 把空镜判成"角色一致性不符"（画面里本来就不该有人）→ 修复参数带 `identity_boost` → `the person's face is copied from the reference image` 顶在提示词最前，还配小满的脸做参考，于是空镜稳定画出"一个成年男人"。无人镜现在直接忽略 `identity_boost`，并打 `[#325] s5 空镜忽略 identity_boost`。
  13. **全景"全身从头到脚"套到空镜**：`_SIZE_ANCHOR["全景"] = full body from head to feet with headroom above` 同样是"画一个人"的下单句。生成期对无人镜替换成 `the whole empty space visible from floor to ceiling, nothing cropped`，并摘掉 `consistent lighting and character appearance`。
  14. **接力（chain）只看景别不看人**：`_compat_chain` 仅比较 `_size_family`，S4（小满特写）→ S5（空镜全景）都被当同族接力，img2img 把小满和上一镜的灯一起抄进空镜。新增 `_cast_set()`：**人物集合不同（含空 vs 有人）不接力**。
  15. **前现代场景里的现代照明**：模型对"黑暗 + motivated practical lighting"的默认先验是装灯——S5 空墓道画出一排**带电线的小射灯**，S9 的汉代铜灯被画成现代提灯。生成期新增年代负面：命中 `ancient/tomb/dynasty/han/墓…` 时追加 `electric lamp, ceiling light, light bulb, wall-mounted spotlight, light fixture with cable, power cable, fluorescent tube, LED strip, modern lantern, gas lamp, asphalt`，正向补 `the only light sources are open torch flame and a small oil lamp`。**验收：重出 S5 = 空墓道 + 火把 + 油灯，无电器。**
  16. **QC 不合格重掷上限 3 → 1**：S1 的 QC 判 `fail` 理由是"画面被描述为成年男性拉住成年女性"（VL 把 12 岁小满读成成年女性、把"拽住"读成"拉住"），换种子重掷**修不好措辞差**，实测连跑 4 轮、白烧 20 分钟仍 fail。`qc_retry` 上限改 1，content 类判红留给人看。
  - **P18 首帧实测（20 镜，RTX 4070 Laptop 8GB）**：整批耗时约 70 分钟（空镜 1–2 分钟/镜、双人合成 4–6 分钟/镜）；QC 15 pass / 5 fail；按上述修法重出 S5（现代人→空墓道火把油灯）、S12（墙面巨眼→尸体横卧 + 眼眶流血 + 地面血泊）、S13（手托空气→手托铜灯 + 石棺背景），S6 残留"铲头与木柄接缝脱开"仍肉眼可见（记入已知边界）。

- **#324 逐秒叙事 + 施法编排 + 动作分层 + 运动模糊 + 自发光分层（2026-12-19）**：用户要求「叙事按秒拆、每一秒都写清干什么；施法要写出具体动作；动作不能只有一层；加 Motion Blur 拖影与粒子扩散；加 Massive 式自发光分层（核心与边缘弥散分开管）」。新模块 `backend/app/services/shot_language.py`，两条链路都在视频提示词组装处调用，图像提示词不动。
  - **逐秒时间轴**：旧 `continuity.beats_text()` 最多 4 拍、按字数分时长，5 秒镜会出现"一拍三秒"；改成 `second_timeline()` 每秒一条（`[0s-1s] …; [1s-2s] …`）。拍数多于秒数时**合并拍**；一拍占多秒时按分句铺开，分句不够才补"续行/落定"短句，静势拍补的是「holds the pose, only breath, cloth and light keep moving」，动作拍补「keeps developing」；超 10 段合并尾部控 token。
  - **踩坑（重要）**：首版用"把后面拍的秒数并进前一拍"实现合并，可合并后总秒数守恒（1+1=2），`while sum(alloc) > dur` 永远不成立 → **死循环**，两次 `python -c` 都卡在 120s 被转后台；用 `faulthandler.dump_traceback_later(6)` 才定位到 `_alloc_seconds` 的 while 行。修法：合并的对象是**拍**，不是秒。
  - **施法编排**：`concretize_beats()` 认 spells/spell/mudra/seal/talisman/sigil/rune/施法/掐诀/结印/画符/念咒/引气/催动，把那一拍拆成"掐诀（食指中指并成剑诀、拇指压小指）→ 翻掌（腕子外翻、掌心在胸口高度朝目标）→ 推掌（胸口推到肩高、重心上前脚、肩随掌转 1/4 圈）→ 落点（手势定住、光在指向的位置应答）"。4 秒镜压成三步，保证一秒一个具体动作，而不是"他施了个法"。
  - **动作分层**：有人物的镜头固定追加 `secondary action rides along with every move in the same second`——袖/袍摆滞半拍甩回、碎发迟落、灯穗与垂布被同一次动作带起，并要求主次在同一秒内同时可见（空镜不加，空镜的次级动作是风与粒子）。
  - **Motion Blur（受控）**：`controlled motion blur only on the moving parts: 180-degree shutter look, trails behind hands/sleeves/particles, face and still background pin-sharp, no full-frame smear`。**门控**：动作/音效/节拍里有快速动作词或带拖影物（手/袖/发/粒子/火星/雪/雨/尘/烟）才加——#202 的教训是"fast 无门控地写会变整屏拖影"。
  - **自发光分层（Massive 式）**：`white-hot core → amber mid-glow → soft haze falloff at the outer edge, bloom clipped to the light source, glow never washes over skin pores or fabric weave`，把"核心过热 / 中层暖光 / 边缘弥散"三段写死并禁止 bloom 糊到皮肤布纹。门控：光位/动作/道具/特效里有灯/火/焰/光/烛/月/符/灵光才加。
  - **实测（P17 ep3 18 镜 rebuild 后）**：逐秒段数 4–5 段/镜，不再有"一拍三秒"；次级动作 13 镜（5 个道具/空镜按门控跳过）；运动模糊 4 镜（S1 雪、S5/S7/S8 有快速动作或粒子）；自发光 18 镜全命中（整场夜灯长街）；提示词长度 2078 → 2347–3199 字符。施法编排本集无镜可测（只有"合掌"），用单测验证 `casts a spell` → 三秒三步展开。
  - 文档：`docs/shot_language_324.md`（规则 + 踩坑 + 与 golden_structure/director_pass/clean 的分层顺序）。

- **#323 导演执法层：按"导演思维"补运镜弧线 / 手性 / 落地 / 转场 / 光影（2026-12-19）**：用户逐镜验收 P17 ep3 的 18 镜，提了九条：分镜 3/6 手的左右正反反了（大拇指位置不对）、分镜 1 原地踏步、人物锁不住、分镜之间像各自独立没连贯性、分镜 11 从人直切到手运镜不合理、分镜 13/16 推近人脸又弹回正常、光影没控制住、要"从网上找导演思维 Skill"、分镜拆分排版与前后关联要重做。全流程用 API + 源码实证定位，逐条落地。
  - **新模块 `backend/app/services/director_pass.py`**（约 390 行，两条链路都挂：拆解 0.946 进度处 + rebuild 组装前、翻译之前）。七件事：① `_fix_camera_arc` 推必须更紧、拉必须更宽，**特写起手的推只能原地微推、不写落幅**（旧逻辑把 reveal/peak/开场镜的 `framing_end` 硬编码"近景"，于是特写镜写成 `from close-up to medium close-up`——推近却落到更宽景别，观众看到的就是"推上去又弹回来"，s13/s16 现场）；② 固定镜清落幅与动机，动镜头必须有"由头"；③ `_camera_from_action` 只认**分句开头**的运镜词（旧正则全局搜，s1 的"雪粒在灯光里落下"被判成 crane down，定场镜莫名其妙下沉）；④ `_fill_transitions`：人→物件特写强制 `insert_cut`、同 tod 视为同一时空（场内禁 object_pass/whip_pan/light_flash）、景别跨两级强制 `match_cut`；⑤ `_attach_ground`：站定→"双脚落地不移位"，行走→"每跨步真走过地面"；⑥ `_unify_light`：同 tod 一条光位基线，局部光只有近景/特写且光源词真出现在动作里才作加重（s10-s12 整条街曾被写成"掌心暖白主光"）；⑦ `strip_empty_set` / `strip_human_tokens`：含人物的镜头剥掉 `empty set / unoccupied interior space`（这种词与人形互相抵消，是"人物锁不住"的稳定来源），无人镜头剥掉"脸/眉/下颌"这类人像词。
  - **手性写死**：`_part_shot_vars` 新增双手分支，`_hand_seg()` 给首帧与视频各追加一段手性锚——`the backs of both hands turned toward the camera, exactly five fingers on each hand, left hand on the left of frame with its thumb along the upper right edge, right hand on the right of frame with its thumb along the upper left edge, cropped at both wrists`。`_PART_PROP_ZH` 同时扩到灯/灯笼/纱灯/兔子灯/剪纸/红纸/纸/鼓/伞/扇/簪/符/镜/碗/盏/杯/卷轴（s6 曾把"双手握住纱灯"压成 `a single clenched fist`）。
  - **rebuild 一直"看不见"运镜字段（本轮最大的一处静默 bug）**：`reassemble_episode_prompts` 重建镜头字典时只放了 action/blocking/light，**没有 camera_move / framing_start / framing_end / shot_size**，于是渲染期 `d.get("camera_move")` 恒空 → 视频提示词里 `camera:` 整段消失（"写了推、视频里没有运镜"），执法层也拿不到景别、所有跳级判断都变成 0。补进字典后 18 镜里 11 镜恢复运镜段，转场也从清一色 hard_cut 变成 match_cut/insert_cut 有节奏。
  - **动机归一**：中文动机（"揭出关键信息的瞬间缓推"/"收尾把人物留在环境里"）原来走 `_en_of` 翻译缓存，缓存里是**别的项目**的译文（出现过 `triggered by as the camera pushes in from space toward Chen Mo`，人名都是错的主角）。新增 `_motive_en()` 按由头类型归一成固定英文句，中段镜头不许复用"开场先交代空间"。
  - **升降方向**：无方向时旧写法 `crane up-down` 让模型两头晃，改 `crane up`（`direction=down` 才 `crane down`）；会动的镜头若没动机，按运镜类型补默认由头。
  - **逐人体位**：`_norm_posture` 新增 `_posture_by_name()`，多人物镜按"名字 + 紧随其后的体位动词"逐人判（s1 的"阿昭站在灯架下…小满停在灯架前…"），修掉 `one standing, one walking` 这种"一个人半走半停"的首帧写法（配合落地约束，s1 不再原地蹭）。
  - **前端**：`TRANS_LABEL`（匹配剪辑/插入镜/甩镜/遮挡转场/光闪过场/直切）+ 分镜卡新增**承接条**（`↑ 上一镜 #idx 景别·主体 — 动作前 16 字 ⇢ 本镜转场 ⇢ 下一镜转场 下一镜 #idx 景别·主体`），一屏能看出前后镜怎么接。
  - **文档**：`docs/director_rules_323.md` 14 条可执行规则 + 5 条网络来源（Oklahoma State 开放教材分镜章、Whistling Woods 分镜十则 PDF、Adobe 180° 规则文章、Wikipedia continuity editing、UC Berkeley CNM190 讲义）+ 与 `golden_structure`/`_enforce_axis`/`_enforce_light`/`continuity` 的分层关系表。
  - **数据修复**：场景 4「青铜灯·灯芯特写」的 `prompt_json` 全是中文槽位（翻译缓存当时没跑到，中文与"特写镜头/"这种拆镜术语被糊进英文提示词），换成英文槽位并重算 `base_prompt`；s1 被旧正则误判成升降，改固定/全景。
  - **验收（离线 + 库内双证）**：`tools/_test_director.py` 离线跑 18 镜 → camera_from_action 3 / end_cleared 5 / push_hold 6 / motive_fixed 3 / ground 5 / trans_insert 2 / trans_match 3 / light_reset 13 / light_accent 1；rebuild 三轮后库内 18 镜运镜表 S1 固定、S2/S5/S6/S9/S13/S16 推（S11/S16 因插入镜改固定）、S4/S8 拉、S15/S18 升降、S17 横摇；`framing_end` 全清为 hold；s6 提示词含双手手性四句、s11/s16 无人像词、s1 首帧 `both standing` + 视频 `feet planted`。

- **#322 比例锚口径统一：lo/hi = 整体最大外形（2026-12-19）**：用户拍板「统一改成最大外形」。库的约定一直是"量最长边"，但历史条目有一批填的是"名字里写的那条边"，跟画面里的实际大小对不上，也是 dimensions.com 实测对不上的根因。
  - **先建审计再改数**：`backend/tools/audit_overall_max.py` 把每条 `src` 里写明的规格解析出来（`120×40×200cm` 三联、`宽 55~70cm / 高 170~190cm` 带标签单值），取最大那条边跟库值比。**踩坑两轮**：① 先按"去掉空格再正则"跑，`21700 70×21mm` 被粘成 `2170070×21mm`、客机 `77.7 64m` 粘成 `77764m`，Δ 报到百万级；② 再用"裸数字"兜底，又把"麻绳直径 16mm""螺母厚 6.5mm"当成整体长度，误判 20 条 lo-too-big。终版只认带形状/带标签的数，且**只有三联规格才能反推"库值偏大"**（单标注只能说明"至少这么大"）。995 条里 455 条有规格可比对，540 条 src 没写规格 → 进观察名单。
  - **改法**：手写表（`real_scale.OBJECTS`）里的冰箱/洗衣机/衣柜直接改；批量表（`real_scale_families`）里 19 条走新增的 `OVERALL_MAX` 映射，在 `generate()` 末尾统一覆盖，并把"整体最大外形 X~Ycm"写回 `src` 留痕（前端"来源"列能直接看到）；自定义条目（停车位）走 `PUT /api/scale-anchors` 改库。单件规格给 **±3% 带宽**（否则 QC 会把完全正确的尺寸判越界），多型号区间取最大那条轴自己的上下限，场景条目不动。
  - **改了什么**：书架 60/80/90/120 → 198~202（60×30×200 的高）；冰箱 55~75 → 170~190；衣柜 90~210 → 180~240，2/3/4 门 → 200~240；鞋柜 60/80 → 98~102；讲台 → 108~112；文件柜 → 175~185；办公椅 → 107~113；洗衣机/洗碗机 60×60×85 → 82~88；60cm 书桌 58~62 → 72.8~77.2（桌面 60×60 但高 75）；快递袋 25~40 → 43.7~46.4；吧凳 35~45 → 65~75（座高）；停车位宽 220~260 → 停车位 485~515（长 5m，顺手把 zh 从"停车位宽"改成"停车位"）；2400 宽双开门 205~215 → 233~247。
  - **验收**：审计从 38 条冲突（含误报）到 **0 条**；新进程读到 `冰箱 170~190 / 衣柜 180~240 / 书架 198~202 / 停车位 485~515`；提示词注入 `她站在冰箱前 → a refrigerator is 170-190 cm across, taller than a person`、`车停进停车位 → a parking space is 485-515 cm across, one car long`；`character_bible` 拿 `hi` 当"最大尺寸"分档的假设现在成立。
  - **dimensions.com 对账收敛**：重跑 `build_anchors_from_dimcom.py`，洗碗机从 +30.8% 变 **-0.7%/-0.5%**、衣柜 149.9~300 vs 180~240 判"基本一致"、冰箱上限 -7.9%；仍标"偏离>30%"的镜子/打印机/书桌/音箱是"库里是全集区间、dimcom 样本只覆盖子类型"的样本差，不是口径错。
  - 截图 `docs/screenshots/p20/p20_settings_4_scale.png`（筛"冰箱"，来源列写着"整体最大外形取高"）；审计表 `docs/overall_max_audit.csv`。
  - **部署注意**：改的是模块常量，必须重启后端才生效。重启会按 `main.py` 的僵尸任务收尸把在跑的 `batch_videos`（#1908）标 `interrupted`，守望脚本随即用原参数「继续」，靠"已有视频跳过"的逻辑从缺的那几镜续跑——实测重启后 1908 自己起来了（`视频 s8（1/5）`），没丢已出的镜头。

- **#321 dimensions.com 实测尺寸自建第 3 批 12 条锚（2026-12-19）**：用户要求「从 dimensions.com 取物品真实规格做成自己的数据」，全程按"抓得到—洗得干净—灌得进—命中提示词"四步验收。
  - **可抓性**：`robots.txt` 只给 `Sitemap:`、无 Disallow；sitemap 是单个 urlset（1.8 MB / 11,495 URL，`/element/` 10,304）。`web_fetch` 抓 sitemap 报 `Link crawl failed`，改 `Invoke-WebRequest` + 浏览器 UA 成功（落 `%TEMP%\dimcom_sitemap.xml`）。
  - **抽取源选 meta description**：element 页正文里的图注杂乱，但 `<meta name="description">` 是标准句式「overall height of 17.75” (45 cm), width of …, total depth of …」，英寸与 cm 成对出现，正则一次拿全（不下载图片、不抄正文）。抓 700 页（关键词白名单约 190 词 + 整词/复数匹配 + 同款 large/small 后缀去重，`--sleep 0.8`）→ **515 页可用 / 185 失败**（失败多为 informational 页：停车场布局、球场、人物/动植物）。
  - **清洗三次收敛**（这步最容易产出垃圾，记下来）：① 按逐件中文名组合 → 出「壁挂 41~199cm」「船 8~22cm」「靴子玻璃杯」这类拼接名，且 `coffee` 当限定词生成「茶几桌子」，会污染守卫 → 弃；② 类型级聚合并加 38 类白名单 + 尺寸带 → 258 件/38 组，但 25 组与现库重名只剩 13 条，且单维度页把高度当整体尺寸，出「窗 7.6~12.7cm」→ 也不够；③ 终版：类型名 = slug 内最后一个可识别名词 + 固定搭配限定词，**只有「≥2 个方向有数 + 落在该类型尺寸带内」的样本才进锚**，同类型需 ≥2 件、中位数 2.5 倍去极值、typ 取中位数 → **243 件明细 / 22 组 / 12 条新锚**。
  - **重复条目事故**：前两版用 `abs(hash(zh))` 生成 id，Python 进程间 hash 加盐 → 带后缀的 id 每次重跑都变，库一度涨到 1049。改用 `md5(zh)[:4]` 后先删光 `dimc_` 前缀条目（-18）回到 1031，重导 → **1043**，再跑一次仍 1043（幂等）。另修「库内已有 dimc_ 条目时被重名逻辑误判跳过」。
  - **结果与注入实测**：斗柜 113~167（7 件）、吊灯 54~170.8（5）、搁架 112.1~147（5）、双盆梳妆台 64.1~102.9（4）、小便器 51.8~97.2（4）、扶手椅 66~90（4）、脚凳 59.2~66（4）、厨房洗手盆 44~56（3）、户外沙发 210~291.8（3）、单人梳妆台 64.1~122.9（2）、吧台洗碗机 81.4~86.5（2）、户外脚凳 59~77（2）；`imported 12 / failed 0 / total 1043`。提示词探针：「她坐在扶手椅上」→ 66-90 cm + `waist-high`、「头顶的吊灯」→ 54-170.8、「墙角立着一只斗柜」→ 113-167、「洗手间的小便器」→ 51.8-97.2。
  - **口径对账**：顺带输出 `docs/dimensions_com_vs_library.csv`（同名 10 类，实测 vs 出厂 + Δ%）。冰箱（84.7~174.9 vs 55~75）、衣柜（149.9~300 vs 90~210）、洗碗机、打印机、书桌的 Δ>30% 属**口径差**（本批取整体最大外形，老条目多取宽/深），非数据错，已在 README 注明。
  - 产物：`backend/tools/scrape_dimensions_com.py`、`backend/tools/build_anchors_from_dimcom.py`、`docs/dimensions_com_raw.json`（515 条原文）、`docs/dimensions_com_elements.csv`（243 件明细）、`docs/scale_anchors_dimcom.csv`（12 条可再导入）、`docs/dimensions_com_vs_library.csv`；截图 `docs/screenshots/p20/p20_settings_4_scale.png`（1043 条；dimcom 来源列在同页可筛）。

- **#320 CPU 通道并发上限搬进后台配置（热改，2026-12-19）**：承接 #319 的「CPU 通道并发 1」——写死的 `asyncio.Semaphore(1)` 改成后台可配的运行时闸门。
  - **为什么不用 Semaphore**：容量不能热改，重建对象会让持旧句柄的 `release()` 打到旧对象、`acquire()` 打到新对象，计数直接失真。改成 `_light_running` 计数 + `asyncio.Condition`，`light_limit()` 每次派发现读 `settings.yaml`。
  - **热改双向生效**：调高时等着的协程睡在 `cond.wait()` 上，而 `PUT /settings` 是同步函数（线程池里，没有事件循环可 notify）→ 等待改 `asyncio.wait_for(cond.wait(), 2.0)` 超时轮询，**最多 2 s** 用上新上限；正常释放 `notify_all()` 立即唤醒。调低不动已在跑的，新派出的按新值判断。
  - **配置与校验**：`settings.py` 新增 `queue.light_concurrency`（默认 1，`save()` 夹 1–4）；`GET /settings.effective.queue` 返回 `light_concurrency` + `light_running`；`PUT` 对越界/非整数**直接 400**（不静默夹紧，避免"提示已保存、实际是 4"）；`effect_hint` 标注即时生效。
  - **前端**：配置面板新增第 3 个 tab「任务队列」（数字 1–4 + 恢复 1 + 说明 + 运行时真实值）。**踩坑**：`index.css` 的 tab 显隐是白名单规则，新 `data-tab="queue"` 不在名单里 → tab 可点、内容是 `display:none`（DOM 存在但 AX 不可见），补一行 CSS 才正常。
  - **实测**：`9`/`0`/`"abc"` 均 **400**；设 2 → yaml 落盘且 `need_restart` 为空；上限 2 时同提两条 `align-srt` **都 running**（#1847/#1848，`light_running=2`）；热改回 1 后第 3 条 #1849 排队「并发上限 1」而前两条不受影响；前端保存提示正常、配置弹窗控制台 **0 warn / 0 error**。截图 `docs/screenshots/320_queue_concurrency_cfg.png`，说明 `docs/queue_concurrency_cfg_320.md`。

- **#319 三条定档落地：auto 优选 BiRefNet / 烧录锁 TTS 时间戳 / CPU 通道并发 1（2026-12-19）**：承接 #318 结尾的三项待拍板。
  - **`engine=auto` 改语义**：以前是"有 CPU 权重就走 CPU"，等于质量更好的 BiRefNet 永不上场；现在按**显卡忙闲**二选一——空闲上 BiRefNet（边缘更细），忙则走 CPU 通道不等队列。实现：`queue.gpu_busy()` / `gpu_busy_for(task_id)`（后者排除"锁在我自己手里"，否则重任务本体会误判显卡忙）+ 派发期判一次 + `_pick_engine(params, task_id)` 执行期再判一次（派发到执行之间显卡可能刚空出来）。实测：显卡空闲提 auto → task 1823 走 BiRefNet（透明 55.4%，general）；`edit_render` 跑 conform 时提 auto → task 1838 **1.8 s** 走 CPU，不进 GPU 队。
  - **退回原因不再靠猜**：auto 从 CPU 退回 BiRefNet 时把异常写进 `meta_json.cpu_error` 与 `result.cpu_error`（现场 1836 曾静默退回，当时无埋点，无法回溯）。
  - **烧录字幕锁死 TTS 时间戳**：两条烧录路径本来就按台词轨算 SRT、不读 `*_asr.srt`，本轮把关系钉死——两处加定档注释；`align-srt` 的 `out_name` 若为 `final_ep{eid}.srt` / `final_ep{eid}_edit.srt` 直接 400（实测拦截文案正常），防止改名把烧录源覆盖；剪辑页文案改为「仅校对用，烧录仍用 TTS 时间戳」。
  - **CPU 通道并发上限 1**：`_light_sem = asyncio.Semaphore(1)`，轻量任务（`asr_align` / `engine=cpu` 抠图 / 显卡忙时 auto 落的 CPU 抠图）串成一列，排队态显示「排队中：CPU 通道占满（并发上限 1）」。实测（`docs/screenshots/319_cpu_channel_sem1.png`）：ASR #1844 载模型时提的 #1845/#1846 均显示该文案，ASR 结束后两条依次 1 s 内完成。任务栏 tooltip 同步改口径（显卡串行 + CPU 另一条通道并发 1）。
  - 资产卡抠图说明重写（auto 择优顺序 + CPU 通道只跑 1 条，截图 `docs/screenshots/319_engine_auto.png`）；前端重建 1,088 kB / gzip 313 kB，资产页控制台 0 错。说明 `docs/engine_auto_sem_319.md`。

- **#318 全程序体检 + 7 处修复（含队列按"吃不吃 GPU"分流，2026-12-19）**：用户要求"检查整个程序，修复漏洞和错误"。先证没坏（语法/导入/199 路由去重/31 条 GET 冒烟 5xx=0/10 个页面控制台 0 错/DB 631 资产·67 镜·12 角色零缺文件/静态可疑点 0），再定点修。
  - **V1 状态查询反而拉起 1.7B 模型**：`/api/tts/kitten/status` 原实现直接 `await warmup()` + `list_voices()`，一个 GET **25 s 不返回**。改 `warm: int = 0` 只读本地事实（`available()`/`loaded()`/`cached_voices()`），`?warm=1` 才预热；实测 **0.02 s** 返回 `ok=True loaded=False device=cpu`。
  - **V2 抠图产物同名**：`p{pid}_cut{asset_id}_{stem[-8:]}.png` 不含任务 id，同源图抠两次写同一文件，库里两条 asset 指向同一路径（2113/2114 现场）。追加 `_t{task.id}` 后连提 3 条，产物 `_t1813/_t1814/_t1815` 三份互不相同。
  - **V3 `align-srt` 入参**：`out_name` 直接进 `Path.with_name()`（带目录抛 ValueError → 500）、`audio_path` 任意路径进 whisper。加音频扩展名白名单、只取文件名、缺 `.srt` 自动补；实测 `out_name="..\..\evil"` 安全落 `edit_ep12/tracks/evil.srt`，非音频 400。
  - **V4 `KITTEN_DEVICE`**：代码默认 `cuda` 与文档"默认 cpu 不占显存"矛盾，改回 `cpu`。
  - **V5 单实例闸门**：uvicorn 0.54 下第二个实例会**先跑完 startup**（把 running 全标 interrupted、重写模板）才在 bind 报 `WinError 10048`。`_guard_single_instance()` 放在 `settings.bootstrap()` 之后、`init_db()` 之前探 `--port`，命中 `os._exit(2)`；实测第二实例 exit=2。
  - **V6 孤儿 worker**：父进程被强杀后 `_asr_worker`/`_kitten_worker` 仍存活占内存（现场 4 个）。两 worker 加 `watch_parent()`（读 `DS_PARENT_PID` + `OpenProcess` 5 s 探活），实测父 PID 不存在时 **5.2 s 退出**。
  - **V7 CPU 任务仍被 GPU 闸门堵住（最重要）**：`_run_task()` 调 `run_task()` 不传 `heavy` → 默认 True，`engine=cpu` 抠图与 `asr_align` 照样"排队中：前面还有 N 条在等 GPU"，#193/#194 的"不等卡"被自身队列抵消。改：`asr_align` 恒轻、`cutout` 的 `cpu`/`auto`（有 CPU 权重）走轻量，其余仍重；新增 `queue.gpu_guard(task_id)` 供轻量任务在**真要 GPU 时**（CPU 抠图失败退回 BiRefNet）回来排队，并用 `_gpu_holder` 解决 `asyncio.Lock` 不可重入的自锁风险。**实测**：`edit_render` 占锁跑 `conform 10/36` 时插一条 CPU 抠图 **1.2 s 完成**、render 仍在 running；两条 `engine=comfy` 仍严格串行（1817 显示排队）且均成功，无死锁。
  - 说明文档 `docs/healthcheck_318.md`。遗留：`auto` 是否"显卡空闲时优先 BiRefNet"、识别字幕与 TTS 字幕谁进烧录、轻量通道是否要并发上限，三项待拍板。

- **#315 集成：CPU 独立抠图通道 + 已有音轨 → 逐句字幕（#193 / #194，2026-12-18）**：雷达上挂着的这两条 pending 的共同点是**不该占显卡**——抠图是 1024² 单帧前向，字幕对齐是语音识别，8G 卡在跑 i2v 批出时它们排队几十分钟，而它们的算力需求 CPU 就够。
  - **#193 选型**：雷达建议 u2net/ISNet ONNX。本机 `models/` 里没有任何 `.onnx`，但 backend venv（Py3.13）已自带 `onnxruntime 1.32.0` + `numpy 2.5.5`，于是能**零新增依赖**跑 ORT。取 `briaai/RMBG-1.4`（ISNet 架构）走 hf-mirror 下 `onnx/model.onnx`（168 MB）与 `onnx/model_quantized.onnx`（42.3 MB）。
  - **第一个坑**：首版 `cutout_cpu.py` 把 MODEL 硬编码成全量 `rmbg14.onnx`，而那时 curl 还在写这个文件 → ORT 报 `1: FAIL ... system error number 13`（写锁），task 1805 失败。修法：改成候选链 `model_choices()`（env `CUTOUT_ONNX` → `rmbg14.onnx` → `rmbg14_q.onnx` → 目录内其它 `.onnx`），`_session()` 逐个试加载、失败的记错误串继续下一个。
  - **A/B 实测推翻了"量化必快"的直觉**（`tools/_cut_ab.py`）：全量 512² 人像 **506 ms** / 1024² 道具 **476 ms**；量化版 **902 ms** / **942 ms**。蒙版 阈值 0.5 IoU **0.9980–0.9981**、差异像素 **0.03–0.09%**、平均绝对差 0.0003–0.0009。量化在 CPU 上要多走一层 quantize/dequantize，质量却没换来，于是 `CANDIDATES` 改成**全量第一、量化兜底**，并把这组数字写进模块注释。
  - **实现**：`app/services/cutout_cpu.py`（`available`/`mask_of`/`apply_offset`/`cut`；1024² 输入、`MEAN=STD=0.5`、输出 min-max 拉伸、回原尺寸后 `GaussianBlur` 羽化；`refine` 用 `GaussianBlur(2)` 底图 composite 估前景色；返回 `alpha_ratio/foreground_ratio/edge_ratio`）。`cutout_service.py` 加 `_pick_engine(params)`（`auto` 有 CPU 权重就走 CPU，CPU 异常自动退回 BiRefNet；显式 `cpu`/`comfy` 照办），GPU 段 `pick_model` 不变。`api.py` 的 `CutoutIn` 加 `engine`，响应加 `cpu_channel: {ready, why}`。
  - **实测**：task 1806（量化）与 1808（全量）均成功，产物 asset 2113/2114，stage「抠图完成（CPU，透明 58.8%，半透明边 4.8%）」，512² 玄翎脸锁发丝/羽饰边缘干净，1024² 凡油灯玻璃灯罩本体保住。全量权重文件 168 MB 能正常建 session，说明当时的体积估算（176 MB）偏大，下载其实早就完整。
  - **#194 依赖现实（一个死路）**：主 venv Py3.13 **无任何可用 ctranslate2 版本** → faster-whisper 路线直接死。ComfyUI 的 `.venv`（torch 2.12.1+cu130）+ `.tts_deps`（transformers 4.49.0）可用，且本机 HF 缓存已有**完整** `openai/whisper-large-v3`（2944 MB）——注意 `whisper-large-v3-turbo` 缓存只有 config.json，权重没下，不可用。于是仿 kitten 做常驻子进程：`_asr_worker.py`（stdin/stdout 一行一 JSON：ping/transcribe/quit）+ `asr_service.py`（`available`/`_spawn`/`transcribe`/`to_srt`/`run_align`/`shutdown`，`ASR_PYTHON`/`ASR_DEPS`/`ASR_MODEL`，`HF_HUB_OFFLINE=1`）。
  - **算法四轮迭代，每轮都有数字**：① 整条 60 s 直接 `return_timestamps=True` → 前 25 s 是纯数字静音，whisper 吐经典幻觉「请不吝点赞 订阅 转发 打赏支持明镜与点点栏目」→ **必须 VAD 前置**。② VAD 逐段 + 词级时间戳：文本好，但每段固定约 8 s 开销（固定吃 30 s 窗口），147 s 音频 15 段要 120 s（RTF 1.3），且 transformers 4.49 的中文词级时间戳并不真的细到词，`_decode_asr` 还要 `time_precision`。③ **压缩打包**（最终方案）：`_pack()` 把 VAD 语音段按 ≤window 压成块、段间塞 0.5 s 静音，记 `offsets`（packed↔orig）与 `seps`；首版 window=28 整块超 30 s 被 whisper **静默截断**（末尾多句时间戳全挤到 135.35），改 **window=20**（3 块）后正常。④ 句级还原：`split_pack()` 在 packed 时间轴按标点分句、按字权重（`_cw`：汉字 1、标点/空格 0.3、ASCII 0.6）摊时间，`_packed_to_orig` 映射回原时间轴；`_snap()` 把落在静音区的边界吸附到静音两侧；跨静音句子按两段**语音时长**切字（`hard_gap=0.80` 才算真断句，否则合成一句）。VAD `gap` 0.35 → **0.55**（TTS 逗号处停 0.3–0.5 s，0.35 会把一句台词切碎成"别碰我 / 我有急事…"）。`merge_segments()` 收尾：排序、去空、≥0.25 s、相邻不重叠；`_JUNK` 黑名单滤幻觉套话。
  - **验收（ep12 台词轨 147.21 s / 24.5% 语音 / 3 packs / 20 段 VAD）**：与音轨**真实能量起点**比，20 句 \|误差\| 均值 **0.05 s**、最大 0.29 s、中位 −0.05 s；与 TTS 时间戳 `final_ep12.srt`（19 行）比，配对 17/19、相似度均值 0.95、起点偏移**恒为 +2.72 s**（σ 0.43）、终点 +1.82 s → 判定那份 SRT 与这条音轨整体错位（出自更早剪法），不是对齐误差，故 API 留 `offset` 整体平移。速度：43 s 生成 / 49.5 s 含 8.5 s 加载，**RTF 0.29**。
  - **接口与前端**：`api.py` 注册任务类型 `asr_align`，新增 `GET /api/asr/status`、`POST /api/episodes/{eid}/align-srt`（`AlignSrtIn`：audio_path/language（默认 zh）/max_line（18）/offset/out_name；默认音轨 `edit_ep{eid}/tracks/01_台词.wav` → `final_ep{eid}.mp4` → `final_ep{eid}_edit.mp4`，默认输出同目录 `<stem>_asr.srt`）、`GET /api/episodes/{eid}/asr-srt-file`（下载识别那份，与 TTS 那份并存）。`main.py` 的 `on_event("shutdown")` 收 asr/kitten 子进程。剪辑页「分轨导出」之后新增「音轨 → 字幕」区块：按钮 + 整体平移输入 + 下载链接 + 统计 + 220 px 逐句表，前端 2 s 轮询 `/api/tasks/{id}`。
  - **端到端实拍（不是只调 API）**：8766 重启 → `npm run build`（1,088 kB / gzip 313 kB）→ 浏览器里点按钮 → 状态「载入 whisper-large-v3（01_台词.wav）…」→ **49.5 s 后**显示「识别完成：20 句 / 147s 音频，已写 01_台词_asr.srt」+「⬇ 下载识别字幕（20 行）」；`GET /api/episodes/12/asr-srt-file` 头两行 `00:00:28,150 --> 00:00:31,410` 正常。截图 `docs/screenshots/318_asr_align.png`，说明 `docs/cpu_cutout_asr_318.md`。
  - **两条待拍板**：① `auto` 现在是"有 CPU 权重就走 CPU、不等显卡"，若希望"GPU 空闲时仍优先 BiRefNet（边缘更好）"，改成探 ComfyUI 队列空闲即可；② 识别结果与 TTS 时间戳那份目前并存，烧录该吃哪一份需要决定。

- **#317 场景 / 道具设计板比例校准：格子比例 = 原料图比例，设计图形式不动（2026-12-18）**：用户原话「场景设计图、道具设计图的比例也是同问题，比例不协调，但是这两个资产，还是保留原设计图的形式，只是需要控制比例维持一致」。
  - **"不协调"是可以算的**：拼版用 `_paste_contain`，按 `min(bw/iw, bh/ih)` 缩放后居中——框比图宽就左右留白、比图高就上下留白。旧框全是手填像素：场景 `main 900×506 / angle2·plan·detail 508×270`，而原料是 `1216×688 / 1024×768`；道具 `hero 620×600 / ortho 788×400 / detail 788×300`，原料是 `1024×1024 / 1216×832 / 1216×512`。逐格算**填充率**（图实际占格面积 / 格面积，1.000 = 铺满）：

    | 板 | 格 | 旧框填充率 | 新框填充率 |
    |---|---|---|---|
    | 场景 | main 900×506 → 900×509 | 0.994 | 1.000 |
    | 场景 | angle2 / plan 508×270 → 508×287 | 0.939 | 0.999 |
    | 场景 | detail 508×270（塞 1024×768）→ 508×287 | **0.709** | 1.000 |
    | 道具 | hero 620×600 → 620×620 | 0.968 | 1.000 |
    | 道具 | ortho 788×400 → 788×539 | **0.742** | 1.000 |
    | 道具 | detail 788×300 → 788×332 | 0.904 | 0.999 |

    0.709 那格就是"左右各空 148px 白条"的直接来源；四格白边宽度、主体缩放比各不相同，于是整张板读成"几块大小不一的贴纸"。
  - **修法（不换形式，只钉比例）**：删掉全部手填框，改 `_src_ratio(src)` 读原料图真实比例、`_cell_h(w, src) = round(w / ratio)` 算格高；`_grid_scene_boxes()` / `_grid_prop_boxes()` 排框并**由内容反推画布高度**（场景 1180→1191，道具 1200→1309，服饰版主视 1024×1216 时 620×736、板高 1326）。同宽格子的缩放比因此完全一致（场景右列 508/900 与主视同步），`contain` 的 `min()` 两侧相等 = 铺满。扁平纸类样张条的 `PROP_BOARD_H` 也换成 `board.height`，否则新板高下样张条会叠到色卡上。
  - **顺带统一场景四格原料比例**：材质格原来单独用 1024×768（唯一不是 16:9 的一格），改成 1216×688；四格全 16:9 后右列三格等高（508×287），板面从"两高一矮"变成对齐的三格。
  - **实测（真出图，不是只拼版）**：P14 场景 13「九幽长明灯前」task 1804 → 板 1480×1191、四格原料均 1216×688、填充率 0.999–1.000；P14 道具 27「凡油灯」task 1803 → 板 1480×1309、三格 620×620 / 788×539 / 788×332 全铺满。另用 P13/P14/P15 既有 `_parts` 离线重拼三张板（场景/立体道具/服饰）验证自适应：混比例原料（旧 1024×768 材质格）也能各自铺满，不用重出图。
  - **一个过程教训**：改完代码先跑 `/api/regenerate` 就以为验完，其实新加的 `asset_service` 改动没生效（8766 进程启动早于文件 mtime，`design_board` 因为函数内 import 反而拿到了新代码）——于是第一版场景板是"新拼版 + 旧尺寸原料"的混合体。**重启后端再重出一遍**才有资格记数字。对照图 `docs/screenshots/317_scene_board_ratio.png` / `317_prop_board_ratio.png`，说明 `docs/design_board_ratio_317.md`。

- **#316 角色资产改回「三视图 + 胸像特写」并换 21:9 宽屏；服装挪进道具域、表情交回分镜（2026-12-18）**：用户原话「现在生成的图感觉都有比例压缩失衡的状况，比如三视图和正脸特写比例不一致……角色资产尝试改回三视图+特写的生成版本，比例改为 21:9 的宽屏。服装部分改到道具设计图里，表情控制改到分镜提示词里」。
  - **先把"失衡"量出来，而不是感觉**：当前默认走 board 通道（`_compose_board_image`，1480×1250），三视格只有 **212×318**、面部特写格 **660×380**——**特写格比三视格宽 3.1 倍**；更关键的是特写根本不是特写，是把正面图 **0..0.42 上部直接放大贴进大格**，头被放大约 **2.4 倍**，于是"头比整个人还大"。加上底部 8 格表情条（同一张脸 img2img 出来、几乎同图），整张板读起来就是"几个比例互不相干的东西拼在一起"。
  - **新版式几何（硬约束，不是感觉）**：`TURN21_W/H = 2520×1080`（严格 21:9 = 2.3333）；四格 `face (28,104,649,884) / front (693,104,589,884) / side (1298,104,589,884) / back (1903,104,589,884)`，body_h=884 —— 三视格 **589×884 正好 2:3**，与 640×960 的生成图同比例，**零拉伸**；`paste_cover()` 统一走"等比缩放 + 居中裁切"（支持 Path 与 PIL 两种入参），任何一张图进格都不许拉伸。
  - **胸像特写怎么做才不糊脸**：`_bust_crop()` 从正面整身图上裁「高 = 整身高 / 1.7」的一段（`BUST_HEAD_RATIO=1.7`），水平按剪影中心（`_subject_bbox` 与上下边中位色做通道差）对齐、垂直从剪影顶 -6% 起；裁出来 656×896 再 Qwen `char_qwen_img2img` 重绘，`BUST_DENOISE=0.38`（低到脸不变形、高到格纹不糊）。**实测头部放大倍率正好 1.70×**（特写格头高 217px / 三视格头高 128px），不是靠"看起来差不多"。SDXL 家族没有对应模板时直接返回放大版 init，不报错。
  - **实测（P15 角色 33 玄翎，guofeng_3d）**：task 1801 成功，`base_look` = 2520×1080（asset 2099）、`face_ref` = 512×512（asset 2100，从胸像裁 0.62 宽、顶部 3%），肉眼验收：四格同一个人、特写是胸像、无拉伸、标题带与 5 色卡正常、背面是真转身。**默认通道同步切换**：`api.py` 的 `_character_task_params()` 在 `gm == "auto"` 时由 `board if slots else sheet` 改为 **`compose if slots else sheet`**（`/api/regenerate` 实测返回 `task_type: "asset_compose"`），`board` 保留为老版式可选档。
  - **两个真 bug（都是 Path/PIL 混用）**：① `_bust_closeup` 返回 Path，`_compose_turn21` 当 PIL 图用 → `'WindowsPath' object has no attribute 'convert'`（task 1799）；② 修完仍在 `paste_cover()` 上炸，因为三视图 `files[:3]` 也是 Path（task 1800）；③ 统一成"`_bust_closeup` 全路径返回 Path + `_compose_turn21` 开头 `Image.open().convert('RGB')` + `paste_cover` 认 Path"之后 task 1801 通过。
  - **服装迁到道具域，撞了三个坑（三轮真实出图）**：新增 `is_costume_prop()`（长袍/裙/制服/铠甲/冠/靴…，含"纹/招牌/图"反例排除；自测：玄色道袍 ✓、礼裙 ✓、工牌 ✗、系统名单 ✗、佩剑 ✗）与 `_costume_part_prompt()` 三格（整身平铺 1024×1216 / 正·背两面 1216×832 / 面料与刺绣 1216×512）。
    - **坑 1**：第一版直接复用 `_board_part_prompt(..., "outfit")`，那套取的是**角色槽位**的 `clothing`，道具实体根本没有 → 提示词退化成 `flat lay product shot of exactly 1 item of clothing: , laid out ...`（衣服名是空的），模型自由发挥，主视格出成「五六个小人站成一排贴在羊皮纸上」。修法：`_costume_text()` 双源取文（角色 `clothing` 首段 + 鞋，或道具 `subject` + `details`），`_trim_tail()` 顺带剪掉"…embroidery at the"这类残句尾巴。
    - **坑 2**：第二版把正/背两面写成 "styled on an invisible body / ghost mannequin"——电商术语，模型理解成"有身体没脸"，背面格**长出一颗光头**。改成**两张平铺**（正、背各一张，俯视、袖裙摊开），彻底没有人体可画。
    - **坑 3**：面料格没有任何颜色锚，模型按"刺绣 + 蕾丝"自己编出一套**粉色内衣特写**；第二版仍是"整条裙子缩在画面里"。现在把 `material`/`subject` 的颜色与材质钉进正向 + 要求"布料表面越过画面四边、看不到整件衣服的轮廓"。
    - **负向**统一走新的 `COSTUME_NEG`（人/人群/模特头/裸肤色/内衣/重复套/衣架/文字）+ `_outfit_neg_extra()`（裙装不加裤——否定词写进正向等于反向招引，这是 #308 的老结论）。第三版实测：三格全是"一件衣服、没有人"、白紫羽毛一致、面料格真是羽毛与刺绣微距。
    - **冒烟不污染库**：临时造 prop 29 → 跑板 → 删掉 prop/task/asset 三行，只留产物 PNG 在 `data/projects/15/assets` 作证据。
  - **表情不再需要新代码**：核对 `shot_service.py`，单人镜由拆解字段 `m["expression"]` 注入 `facial state: …`，`_FACE_EXPR_EN` 管中文表情→英文视觉词，多人合成路径也有微表情注入（只给 `names[0]`），`#294b` 单人正脸特写另补表情——表情本来就在分镜侧，角色板撤掉表情条不造成能力回退。21:9 版式因此也不再出服装格 / 表情条 / 材质格 / 随身道具格，只留「四格 + 标题带（角色名 · 国家形象 · 5 色卡）」。
  - **白模/素体跟着兼容 21:9**：`_design_front_fullbody(im, band, split_third)` 新增 `split_third`（False 时按整段裁，不做三格等分）；`_design_body_source()` 用**宽高比 ≥2.0** 判定新版式（老资产 1480×1250 / 1152×992 都远低于 2.0，不会被误判），走 `TURN21_FRONT_BAND = (0.275, 0.0963, 0.5087, 0.9148)`。**离线实测**：新 sheet 裁出 **589×880 完整全身**（正面格整格），旧 board 仍走原路径（裁出 110×162 的躯干，是 #123 以来的既有行为，本轮未改）。
  - 文档见 `docs/character_sheet_turn21_316.md`，对照图 `docs/screenshots/316_character_turn21_before_after.png`、`docs/screenshots/316_costume_board_before_after.png`。

- **#313 ③b Kitten-TTS-2 中文档收档：换 emb4 打包与参考音频 in-context 都不行（2026-12-18）**：上一轮列的"三条路"里第 1 条跑完了，结论明确——**这颗模型在本机没有中文能力，不再投入**。
  - **换权重**：`lm/model-tl2-emb4.safetensors` 492,114,403 B（与 HF API 字节数一致）经 8 连接分段下完（hf-mirror 单流只有 0.06 MB/s，`_pdl.py` 0.4–0.6 MB/s，约 20 min）；`_kitten_worker.py` 新增 `KITTEN_WEIGHTS`（`packed`/`emb4`/`full`）。emb4 加载 42–53.9 s、115 音色，英文 `Bruno` 1.26 s / 27 s 正常，**中文三档音色仍塌成 7724 B（0.16 s）**；扫 `(音色 × ref_prompt × preset)` 最好一次 `Chinese + ref_prompt=0 + stable` 得 9644 B（0.20 s）但生成耗时 **308.6 s** —— 说明是采到上限才被截断，不是"话短"。
  - **参考音频 in-context（唯一没试过的路）**：拿模型自带 `voices/zh_chinese.wav` / `192_news_cctv_zh.wav` 当参考、`use_reference_prompt=True`，900 token 上限**跑满 27 分钟不返回**、无输出文件；把上限压到 250 再跑，加载 34.3 s 后单条任务 **18.5 分钟仍不返回**。上下文里塞中文音频不会把分布拉回来，只让每步更慢。
  - **顺带定位到中文文本前端的真实缺陷（与模型无关）**：`kittentts2/text.py` 的 `_SENT_END` 只认 ASCII `.!?`，中文 `。！？` 不参与切句；超预算长句的 `rfind(", ")` 也找不到中文 `，` → 一段 600 字中文会在 380 字处**硬切**；`_capitalize_and_terminate` 的 `_ALREADY_TERMINATED` 不含中文标点，以 `。` 结尾会被再补一个 `.`。就算将来模型侧支持中文，这三处也得先改。
  - **现状**：`KITTEN_TTS=0` 不变（中文继续 IndexTTS-2，零回归）；英文档可用但比 IndexTTS-2 更慢更重，暂不切。文档 `docs/kitten_tts_313.md` 新增"第二轮"整节（含 4 组对照表与复现脚本 `_kitten_zh_test.py` / `_kitten_zh_sweep.py` / `_kitten_zh_bounded.py`）。

- **#315 集成①：手部 21 点关键点数值判据进 QC 第 ⑬ 项（2026-12-18）**：落地雷达 #314 判「适用」的头号条目 `yakhyo/mediapipe-hand-landmark-onnx`（fit 82，Apache-2.0），补的是"手指畸形 / 六指 / 巨手只能靠人眼"这个缺口——VL 看不见指骨比例，也数不清手指。
  - **不装 torch、不占显存**：官方 `models/onnx_model.py` 原样内置成 `backend/app/services/vendor/hand_landmark_onnx.py`（LICENSE 一并拷入 vendor），自写 `services/hand_qc.py` 做判据层，只用后端 venv 现成的 onnxruntime 1.32 + cv2 5.1 + numpy 2.5，**CPU provider**，不跟 ComfyUI 抢显存、不排它的队列。权重 `tools/hand_landmark/palm_detection_full.onnx`（4,602,493 B）+ `hand_landmark_full.onnx`（10,914,166 B）。
  - **第一版判据全崩（教训）**：用"指骨总长 / 腕到指尖直线距离"+"2D 指骨交叉数"，官方四张**正常手**全被判死（victory 报"交叉 3 处"、thumb_up 报"交叉 4 处"）。根因：握拳时腕到指尖很短、比值天然飙高；2D 投影下拇指横穿食指是正常姿势。改成**与姿势无关**的量：`每指三关节骨长之和 / 3D 掌长（world[9]→world[0]）`，伸直度与交叉数降级为只报数。
  - **阈值在 661 帧真实 AI 首帧上标定，不是拍脑袋**：P13/P14/P15 共量到 320 只手，`palm_ratio` p10/50/90 = 0.278/0.47/0.628（真人 0.63–0.77）→ **掌宽/掌长比只报数不判死**（侧握、透视都会压扁；P13 s10 双手抱文书那种正常帧会被误杀）；指骨比按"真人 4 张 ∪ AI 320 只手"的并集取区间。
  - **判死方向不对称**：短于下限给 45% 区宽余量（几乎都是被道具挡住/透视压缩，或关键点没落准），长于上限只给 30%（骨头不会凭空变长，长了就是巨手）。再叠两道门槛：手部置信 <0.75 或手宽 <画面 6% 只报数不判定。
  - **两个真 bug**：① BlazePalm 对同一只手出两个锚点，歪的那次解码把指骨比量得离谱（P13 s11 拿纸那只手 index 0.387）→ 加 bbox IoU>0.5 去重，取高置信那份；② `draw()` 画的是**未过滤**的全部手掌，图上有骨架、结果里却没这只手，验收时看不出问题出在哪 → 统一走 `_detect()`。
  - **实测**：真人 4 张验收图**全部 `ok=True`**（16.8–503.7 ms，首调含建 session）；661 帧 AI 首帧里**只判死 1 帧 = P14 s12 那只巨手**（middle 1.542 / ring 1.293），另 6 帧降到 warn 级（如 P14 s8 跪姿手 0.888 置信但肉眼看正常），误杀率 0.2%。单帧 15–280 ms。
  - **接线**：`frame_qc.py` 新增 ⑬ `hands` 项（扣 18 分，修复动作 `reseed`），`_hand_check()` 走 `asyncio.to_thread` 每帧都跑（相对 VL 的分钟级开销可忽略，按景别筛反而会漏掉"远景里伸过来一只巨手"）；**不依赖 VL**——模型一句话没答出来时，分格与手部两条像素判据照样能定案 fail，不再落成 error 把坏帧留在盘上。证据进 `res.evidence.hands`。
  - 验收图 `docs/screenshots/357_hand_qc_rule.png`（上排真人正常手 pass，下排 P14 s12 巨手 fail）。

EADME 迁出以保持主文档可读。

- **#315 Wan2.2-Fun-5B 相机档补 48ch VAE 打通出图：相机控制是真的，但 8 GB 卡上只能当验证档（2026-12-18）**：用户原话「补 48 通道 VAE 把 ② 出图打通（约 1.3 GB，路径已清楚，出了图才能验相机控制到底值不值）」。
  - **两个旧结论被推翻**（上一轮文档写错了，`docs/wan5b_camera_profile_313.md` 已整篇重写）：① 相机适配器入口是 **24 通道 + `PixelUnshuffle(16)`**，不是 96——`config.json` 的 `in_dim_control_adapter: 24` 本来就是对的，`6144 = 24×16²`；上一轮把 ComfyUI 硬编码的 `PixelUnshuffle(8)` 当成唯一解才反推出 96。② **不需要 24→96 的相机嵌入桥**：官方 pipeline 的 24 通道就是 6 条 plücker × 4 帧时域打包（`repeat_interleave`→`view(b,f//4,4,c,h,w)`→`permute`→`view(...,c*4,...)`），与 ComfyUI `WanCameraEmbedding` 的输出逐位一致，直连即可。
  - **怎么核实的**：`raw.githubusercontent.com` 本机稳定 `WinError 10054` 连不上，改走 `https://cdn.jsdelivr.net/gh/aigc-apps/VideoX-Fun@main/<path>` 读官方源码（`videox_fun/models/wan_camera_adapter.py` 的 `SimpleAdapter`、`pipeline_wan2_2_fun_control.py` 的打包段、`comfyui/camera_utils.py` 只有预设表不含打包逻辑）；HF `config.json` 走 hf-mirror 直读。
  - **48ch VAE**：`models/vae/wan2.2_vae.safetensors`，1,409,400,960 B（`Comfy-Org/Wan_2.2_ComfyUI_Repackaged`，2 MB/s 约 12 分钟）。补齐后 `Wan22FunControlToVideo` 走 `latent_channels==48` 分支：`Wan22().process_out` + `repeat(1,2,...)` → `48+48+4 = 100` 正好对上 `patch_embedding`。
  - **几何自检两条都过**：480×832/33 帧 → latent `48×9×30×52`，`patch_embedding` 与 `control_adapter` 输出同为 `(1,3072,9,15,26)`；256²/9 帧同为 `(1,3072,3,8,8)`。
  - **"卡死"的真因是 8 GB 显存被撑爆，不是代码死锁**：默认实例上 fp16 加载 10.67 GB、单次 forward **1150 s**；fp8 只占 5.2 GB 但贴着上限，forward 十分钟不返回。**另起 `--lowvram` 实例（8189）后同参数 231 s 出满 33 帧**。`--lowvram` 是硬前提。
  - **fp8 的暗坑**：fp8 会把相机适配器一起降精度，而 **6144 通道卷积在 cuDNN 没有 fp8 内核**，单次 `control_adapter.forward` **>7 分钟**（bf16 首调 6.78 s）。插件在 `load_model_weights` 挂钩子把 adapter 转回 bf16 并打日志。
  - **A/B 实测**（480×832 / 33 帧 / 20 步 / cfg 4.0 / seed 42 / euler+simple / fp8）：`Static` **231 s**，首尾帧构图几乎不动；`Zoom In` **271 s**，第 33 帧主体明显推近、剑出画、构图收紧 → **相机控制生效**。产物 `354_wan5b_static.png/.mp4`、`355_wan5b_zoomin.png/.mp4`、四格对比 `356_wan5b_cam_ab.png`。首轮 10 步 / cfg 1.0 的图灰雾只见轮廓，属欠拟合，**不能拿来评价运镜**。
  - **又一个坑**：这版 ComfyUI 的 `Wan22FunControlToVideo` schema 输入是 **`ref_image`**（`start_image` 只在 execute 里作旧参数）。硬塞 `start_image` 不报错，但 `mask[:, :, :4] = 0` 把前四帧钉住，实测整片发黑、只剩一道蓝光——真要做 i2v 得用 `ref_image`。
  - **附带修的真故障**：ComfyUI 重启后彻底起不来，`_comfy_manual.err.log` 里 `Comfyui-Index-TTS2/__init__.py` import 时打印 emoji，Windows GBK 抛 `UnicodeEncodeError`，ComfyUI 打这条 warning 时自己再写 GBK stderr 二次抛错 → 进程直接死。`backend/app/adapters/comfy_supervisor.py` 的 `_start()` 已给子进程加 `PYTHONUTF8=1` / `PYTHONIOENCODING=utf-8`。
  - **结论（值不值）**：值，但**只当验证档与一次性运镜镜**。一镜 4–5 分钟 / 33 帧≈2 s，等价"一镜一跑"可以接受；常规对白镜走 i2v 更省，长镜（81 帧）在 8 GB 上时间线性涨，5B + fp8 的脸偏塑料、不适合特写。
  - 新增 `tools/run_wan5b_camera.py`（含 `--comfy` 指端口、`--weight-dtype`、产物自动拷回 `docs/screenshots`）与 `tools/probe_wan5b_camera.py`（分段计时出硬数字）。

- **#314 研究雷达：先跟本程序自己比，再判可行性，按适配度排序（2026-12-18）**：用户原话「扫到的内容先和本程序自己做个对比，分析哪些适用、哪些不适用，并增加技术可行性判定、优劣势说明，适配度越高的越靠前」。
  - **病灶**：老雷达只跟"主题锚词"比，从不跟程序本体比。三轮扫描实测出三个盲区——① iOS/CoreML 的 `sepconv-ios` 拿 **87 分排第一**（运行面只在命中词表时才写 check，没命中就一条都没有，被当"六关全过"）；② `Austat/ComfyUI-RIFE-ONNX` 与本机 RIFE 4.9 重合 75% 仍给 90 分（不知道我们已经有了）；③ Wan2.2-Fun-5B 相机档按"可立刻落"排，实际缺 48ch VAE 出不了图（不知道我们卡在哪）。
  - **CAPS 能力表**：`radar.py` 里给 14 个缺口主题各写一条对照基准——`have`（已有实现 + 实测数字，如 `Real-ESRGAN x4plus 逐帧 3533 帧约 2.7h`）、`limit`（现有天花板）、`keys`（专有实现名，用于判重合）、`blockers`（本机未解前置）。**keys 只放 `rife`/`esrgan`/`birefnet` 这类专有名词，不放 onnx/fp8 这种形态词**——第一版把 `fp8` 放进 vram 的 keys，SageAttention 3 立刻被判"重合 95%，本程序已经这么做"，纯属胡说。
  - **六关可行性**：运行面（语言/宿主平台）/ 显存（文本 `\d+GB`，本机 8G 为门槛，≥32G 才算 no）/ 交付形态（权重·代码·论文）/ 许可 / 纯离线 / **前置依赖（CAPS 的 blockers，最容易被忽略，往往才是真阻塞）**。逐条给 ✓/△/✗ 和理由，不是一句话"可行"。
  - **适配度**：`34% 缺口痛感 + 30% 可行性 + 22% 增量(1−重合) + 14% 质量`；硬顶：不可行 ≤25、有前置未通 ≤82、重合 ≥90% ≤40、显存 cond 再 −6。排序主键换成 fit，旧总分退为第二键。**口径补齐（12-18 追加）**：以前只在扫描末尾排一次，`state()` 读存档时原样返回——老存档按旧总分存的，会把"适配度高但总分低"的条目压在后面，而界面明写"列表已按适配度从高到低排"。现在 `state()` 读出来也按 `(-fit, -score, topic, title)` 重排，口径只有一份。实测（造一个故意乱序的老存档）：`b 88/50 → d 80/80 → c 70/70 → a 40/90`，缺 `fit` 的项按占位计并计入 `stale_items`；线上 `/api/radar` 33 条前 10 为 `82/63, 81/64, 76/54, 75/60, 74/59, 73/59, 73/58, 72/77, 72/68, 71/57` —— `72/77` 排在 `73/58` 之后，正是"适配度优先、总分只做同分裁决"。
  - **适用三档**：适用（六关全过 + 无前置 + 重合 <60%）/ 部分适用 / 不适用（有一关 no）。**重合 ≥90% 不当"不适用"**：说明与我们同源（`nextgenUp` = Real-ESRGAN + GFPGAN，正是 #313 ① 做的那套），模型别搬、只抽外壳/批处理——这条改完，`nextgenUp` 从"不适用 40"变成"部分适用（模型别搬，抽它的 8K 批处理外壳）"。
  - **两个真 bug**：`_hit` 是 `re.search`，`ios` 命中了 `scenarios` → yolo26 被判成 iOS 应用，移动端词全部加 `\b`；`imgly/background-removal-js` 提示"要整段重写"——区分开"JS 壳 + onnx 权重"（cond，只取权重）和纯浏览器实现（no）。
  - **前端**：卡片头徽章改「适配 N」，正文第一行直接给 verdict，展开后新增「跟本程序比（重合度 / 本机缺什么 / 撞上了哪项已有实现 / 现有天花板 / 未解前置）→ 技术可行性（六关）→ 优势 / 劣势」三块；筛选条加一排适用性；老存档在 `state()` 补占位 + 顶部提示"重扫才有判定"，不假装算过。
  - **实测**：第三轮 198 s / 原始 112 条 / 入选 33 条 / 剔除 31 条；头部 `mediapipe-hand-landmark-onnx` 82 适用（QC 缺手部数值判据）、`audio-srt-aligner` 76 适用（我们没有独立 ASR）、`Kolors-IP-Adapter-FaceID-Plus` 72 重合 75%（撞现成 IPAdapter 双路）、`Wan2.2-Fun-5B-Control-Camera` 59 直指"缺 48ch VAE"。截图 `docs/screenshots/352_radar_self_compare.png`，文档 `docs/radar_self_compare_314.md`。
  - **配套**：`tools/radar_recheck.py` 改 CAPS/规则后离线重判（读存档 `what`+`lang`，不必再等两分钟联网），条目落盘新增 `lang` 字段专供它用。

- **#313 GFPGAN 人脸修复全链路落地：资产图 / 镜头首尾帧 / 成片视频（2026-12-18）**：`#311` 判定"Warlock-Studio 唯一值得抄的是人脸修复"，这轮把它接进程序。
  - **不装包、只借结构**：`pip install gfpgan` 会拖 `basicsr`，而 basicsr 仍在 `from torchvision.transforms.functional_tensor import rgb_to_grayscale`（torchvision 0.17 就删了这个模块），在 torch 2.12 环境里 import 必炸；`comfy_mtb` 的 `MTB_RestoreFace` 同样依赖 gfpgan 包且模型路径找 `models/face_restore`（不存在）。所以新写 `tools/face_restore_cli.py`：**打桩 basicsr**（造 4 个假模块 + registry 装饰器透传）、**包伪装**（`types.ModuleType` 造 `gfpgan`/`gfpgan.archs`，`__path__` 指向 `comfy_mtb/extern/GFPGAN`），只加载 `GFPGANv1Clean` 网络结构与 `GFPGANv1.4.pth` 权重；人脸检测对齐用本机已有的 insightface SCRFD `det_10g.onnx`（640 输入，CPU provider 就够）+ arcface 112 五点模板仿射。
  - **SCRFD 解码是真坑**：输出 9 个张量（3 stride × score/bbox/kps），bbox/kps 是**到锚点中心的距离**不是坐标，且每格有 2 个锚点要 replicate。第一版把距离当坐标 + 没处理锚点数 → 1344 高的首帧检出 **0 张脸**、布尔索引长度不匹配。另 `forward` 返回的是 `(image, out_rgbs)` 元组，不接元组会报 `can't multiply sequence by non-int`。
  - **贴回**：512 人脸 → `rectangle(10,10)-(501,501)` 掩膜 → 高斯 31 羽化 → 逆仿射 warp 回全图 → `out = img*(1-m·w) + back*(m·w)`。阈值 0.45 + NMS 0.4 + 最多 8 张脸，**边长 <24px 的脸跳过**（GFPGAN 只会糊出塑料感）。
  - **三个入口**：`services/face_restore_service.py`（`restore_image` / `restore_video` / `run_face_restore`）+ `POST /api/assets/{aid}/face-restore` + `POST /api/shots/{sid}/face-restore`（`which=first/end/video`）。帧走**新资产版本**并把镜头 `first_frame_path` 指过去；视频是 `edit_upscale` 同款范式（`_video_probe` 取 fps → 抽帧 → CLI `--dir` → `h264_nvenc -cq 20` 重编码 + 音轨 `-c:a copy`），产物 `<原名>_face.mp4` 接替 `shot.video_path`，原片保留可回退。**带 Alpha 的抠图资产会把 Alpha 原样搬回来**（GFPGAN 只改 RGB，不搬的话透明底会变黑底）。
  - **实测**：`--selftest` 3.4 s 加载完；资产 2082（P14 角色板）1 张脸 2.9 s、输出仍 RGBA（alpha 0–255 保留）；镜头 164 首帧 0 张脸（空镜不报错，如实记 `faces=0`）；**视频 106 帧 / 106 张脸 / 19.1 s（0.18 s/帧）**，输出 416×704@24fps + AAC、`shot.video_path` 已指到 `p13_s1_video_00001__lc_face.mp4`。
  - **效果要说实话**：416×704 的中远景帧脸只有 ~90px，weight 0.7/0.9/1.0 三档肉眼差别很小，主要是皮肤更匀、五官边缘更实（对比图 `docs/screenshots/351_face_restore_video.png`），**不是"换脸级"提升**；它的价值在**放大后的高分辨率近景/特写帧**（脸够大才有重建空间）。UI 默认 weight 0.7，可 0.3–1.0 调。
  - 文档 `docs/face_restore_313.md`。

- **#313 ② Wan2.2-Fun-5B-Control-Camera 配置档：让 ComfyUI 认得出 `in_dim 100`（2026-12-18）**：权重 10.5 GB 早就下完了，但一加载就 `Could not detect model type`。
  - **根因**：`model_detection.py` 见 `control_adapter.conv.weight` 就判 `camera_2.2`，而 `supported_models.py` 的 `WAN22_Camera` 档写死 `in_dim 36`，`matches()` 要求逐键相等 → `in_dim 100` 无档可中。**不是权重坏，是缺档**。
  - **不改源码**：写自定义节点 `custom_nodes/wan_fun_camera_profile/`（仓库副本 `tools/comfy_plugins/`），运行时向 `comfy.supported_models.models` append 一档 `WAN22_FunControl_Camera_5B`（`in_dim 100`），`get_model` 直接调 `BaseModel.__init__` 指定 `FunCameraWanModel` 且 **`image_to_video=True`**——只有这个分支才把 96 通道 concat 裁到 48、把 4 通道 mask 插到 index 48，拼出 `48+48+4 = 100`。
  - **相机入口是 96 不是 24**：官方 `config.json` 写 `in_dim_control_adapter: 24`，但权重 `control_adapter.conv.weight` 是 `[3072, 6144, 2, 2]`，ComfyUI 按 `in_dim × 64` 算入口 → `6144/64 = 96`。曾按 `downscale 16` 改 `PixelUnshuffle(16)`，实测 64×64 输入出 5×5（应 4×4）差一格，反证 96 才对；结构一行不改。
  - **实测**：注册后 111 档；`load_diffusion_model` 2.5–4.4 s、**831 张量 strict 全对**；`concat_cond` 出 `(1,52,2,32,32)` ✓；相机适配器 `(1,3072,2,4,4)` ✓。自检 `tools/check_wan5b_profile.py`（退出码 0）。
  - **出图还缺**：本机无 48 通道 Wan2.2 VAE（只有 16ch 的 2.1），`WanCameraEmbedding` 现产 24 通道需 96 通道桥，BF16 10.5 GB > 8 GB 要 offload。文档 `docs/wan5b_camera_profile_313.md`。

- **#313 ③ Kitten-TTS-2 接入：链路通了，但中文在这台机器上不可用（2026-12-18）**：目标是替换 IndexTTS-2 的中文档。
  - **装到位**：`.kitten_deps`（646 MB，`pip --target` 隔离）+ 954 MB 语言模型 + 1016 MB 声码器（`ResembleAI/chatterbox-turbo/s3gen_meanflow`，走 `_hfdl.py` Range 续传）；全部本地目录加载，运行期零联网（进程内把 `hf_hub_download` 打桩成本地路径）。
  - **三个坑**：① `.kitten_deps` 里的 torch 2.16 会盖住 ComfyUI 的 2.12，而 torchvision 是给 2.12 编的 → `operator torchvision::nms does not exist`，把 torch/torchaudio/torchgen 移走后复用 ComfyUI 的 torch；② HF 缓存 243 个文件全下完但那条 1 GB blob 的 `.incomplete` 恒 0 MB，其实文件已完整（与 Content-Length 一致），改成拿快照目录当本地仓库；③ `available_voices` / `available_decoders` 是 **property 不是方法**，按方法调静默返回 0 条。
  - **接入**：`services/kitten_service.py` + `_kitten_worker.py`（常驻子进程、JSON 行协议、单 asyncio 锁）+ `voice_service` 两条路由（`kitten:<音色名>` 直连；中文台词+参考音先试 Kitten、失败自动退 IndexTTS-2）+ `GET /api/tts/kitten/status`。115 个内置音色，中文四档：`Chinese` / `ChineseNewsCctv` / `ChineseLivestreamSeller` / `ChineseXianxiaMaster`。
  - **实测（4070 Laptop 8 GB）**：加载 10.7–16.8 s；英文 `"The gate is open."` 1.14 s 音频 / 17.5 s 生成；**中文全部塌成 0.16–0.24 s 气音**（封顶 300 token）；CPU 路径 212 s/句不可用。
  - **两个模型侧的坑**：`use_reference_prompt: true`（默认）会塞进近 300 token 参考上下文，模型先吐文本再进音频、40 来个 token 就收尾 —— 关掉它英文才正常，worker 已默认关；`max_new_tokens` 不封顶会一直采到 1000 token（300 s+），现在上限 300。
  - **中文塌的归因**：中文文本 + 英文音色也塌（不是音色库问题），英文文本 + 中文音色正常（不是声码器/采样问题）→ 这颗 `packed` 权重对中文只吐 4–6 个音频 token 就 `<speech_end>`。**默认不接管中文档**（`KITTEN_TTS=0`），下一轮三条路：换 `lm_emb4` 打包 / 走官方 C++ GGUF（`model-tq2_1.gguf` + torchscript decoder）/ 等上游修。文档 `docs/kitten_tts_313.md`。

- **#312 previz blocking 写实化：从"左/右二选一"到按文本算米数（2026-12-18）**：用户四个字"先把 blocking 写实"。旧 `_people()` 只认「左/右」，所有人一律 `x=±0.55`（相距 1.1m）、纵深只有"前景/背景"两档、朝向全由 `BODY_YAW` 决定（全部正对镜头）——贴着耳语的人隔一米、背身离去的人还看镜头，渲出来就是"塑料人偶合影"。
  - **五段流水**：① 方位档 `_SIDE_GRADES`（画面最左/最左/左侧/左前方/左中/偏左/居中/偏右/右中/右侧/右前方/最右，长词优先，否则「左侧」会先命中「侧身」）→ 屏幕归一化，没写方位的仍按人数均分；② **比例尺**：归一化跨度换成**真实米数**，"最左到最右"正好等于 blocking 写的那个距离（`_GAP_WORDS`：贴身 0.30 / 并肩 0.45 / 拉扯 0.50 / 一臂 0.60 / 隔挡 1.25 / 对峙 0.90 / 几步 1.90 / 远端 2.80），单句取不到就**回查整段**（「…两人距离极近」常写在无名词里），再不行按景别给默认社交距离（特写 0.75→远景 1.50）；③ 纵深按米推进 + `挡在某人前 +0.9` / `在其身后 −0.9`；④ 朝向 `_yaw_for`：背身 180 → 背影 165 → 面向某人（按两人连线 `atan2(-dx,dy)`）→ 正对镜头 0 → 只写"侧身"时由调用方给 ±65；⑤ **过肩镜单独收口**：两人镜含 `过肩/肩后/肩头/越肩` 时，"过肩"字样**前最近的那个名字扛肩**（`_ots_pair`，站位与机位共用同一判据），前景者 165°、对手 0°。
  - **两处顺手修的旧坑**：小句选取原来"取第一句含名字的"，会把「陈默与林晚并肩站在柜台前，林晚侧身面向陈默」选成宾语那句、丢掉"并肩 0.45"——改成先排除"名字处于宾语位"的句子再按信息量打分；`build_params()` 里前端 override 未给 `yaw` 时不再把自动推断的朝向清零。
  - **过肩机位是一半工作量**：按两人均值架机位正好落在前景者脊背上（实测 P13 s8 渲出两根柱子），改成**退到前景者身后 2.0 m、横向朝对手让 0.24 m、瞄两人中点**，前景者吃画幅一侧约四成、对手在 3.2 m 处正对镜头；取景高度按景别（特写 1.25 / 近景 1.80 / 中景 2.60 m），并跳过"横向装下所有人"的压焦距逻辑（否则焦距被压成广角，前景又退回一根柱子）。
  - **验证**：12 条用例（P13 真实镜头 + 人造）数值全对——s16「两人距离极近」0.30 m、s12/s27 争抢 0.50 m、"隔着柜台"1.25 m（压在"对峙"之前）、「背对镜头 + 站在她身后」−180°/退 0.9 m、"并肩 + 侧身面向"0.45 m/−90°。真渲任务 1793–1795 done，对比图 `docs/screenshots/349_blocking_realism_312.png`，文档 `docs/blocking_realism_312.md`。
  - **限制**（写进文档不打算这轮解决）：竖屏 9:16 在 40mm 上横向只有 ~19°，0.34 m 宽的身体贴到 0.9 m 就占 22°——过肩只能退到 2 m 拍；P13 两角色没有 GLB 人体，画面里是"圆柱+球"，`yaw` 只能看坐标不能看朝向；2D 通道（`blocking_layout.parse_blocking` / `build_depth_map`）仍是旧的两档左右语义，未同源化。

- **#311 雷达七项落地点评 + 抠图（BiRefNet）落地（2026-12-18）**：用户点名七条要"结合程序落地"。逐条对照后四条已在程序里、两条判定不落地、一条权重下载中，**新落地的只有抠图**——但那正是最缺的一块。
  - **抠图（nextgenUp 的 BiRefNet / imgly 的诉求）**：新增 `workflows/cutout_birefnet.json`（LoadImage→`BiRefNetRMBG`→SaveImage）+ `services/cutout_service.py` + `POST /api/assets/{aid}/cutout` + 资产卡「✂️ 抠成透明底」。**不引入 imgly**：AGPL-3.0 且默认从 CDN 拉 ONNX，与"全本地离线"冲突；本机已有 BiRefNet General/Portrait（844MB×2），同族权重、边缘更准，走任务队列还不另开进程抢 8G 显存。按资产类型自动选档（角色→portrait）、`mask_blur`/`mask_offset` 可调、产物落成**新资产版本**（`op=cutout`，原图不动）。**两道自检**：透明像素占比 0（没抠到）或 >99.5%（抠光）直接报错，不交废图。实测 asset 2049 → `alpha_ratio 0.8434`，人脸/发髻/肩线保留、背景干净，task 1788 done。
  - **Warlock-Studio：已有且更省**。`edit_upscale.upscale_video()`（抽帧→RRDBNet→重编码→音轨 copy，带断点续跑）与 `edit_motion.model_interp()`（**独立 ONNX RIFE 4.9，20MB，onnxruntime 1.32，不占 ComfyUI 不抢显存**）分别覆盖它的放大与插帧；它唯一值得我们抄的是 **GFPGAN 人脸修复**，列为下一轮。顺手把 `sisniha/frame_interpolation` 的权重下到位（rife 4.25/4.26 + FILM，加 Fannovel16 认的 `rife47/49.pth`，全走 hf-mirror），ComfyUI 侧长片批量插帧的备用通路打通。
  - **Kolors-IP-Adapter-FaceID-Plus：判定不落地**。Kolors UNet（fp16≈5.2GB）+ ChatGLM3-6B（fp16≈12GB）叠起来 17GB 起，8G 卡必须整段 offload，收益只是"更像本人"，而角色圣经六层 + 双路 IPAdapter + `face_ref` 已经把相似度做到够用。`ip-adapter-faceid-plusv2_sdxl_lora`（355MB）本机已有，换 24G 卡时是现成的。
  - **Wan2.2-Fun-5B-Control-Camera：权重下完并校验，但本机 loader 认不出这个 5B 变体**。价值是把导演台 13 条运镜从"写进提示词"升级成"相机位姿几何约束"。文件 10,491,690,400 B 与 HF Content-Length 一致，头解析为 831 个张量全 BF16、`dim 3072 / 30 层 / in_dim 100 / out_dim 48`，与仓库 `config.json` 完全对得上。**实测 17 帧冒烟在加载阶段就挂**：`Could not detect model type`——根因是 `model_detection.py` 见到 `control_adapter.conv` 就判成 `camera_2.2`（配置档写死 `in_dim 36`），而这颗 5B 权重是 `in_dim 100`（48 latent×2+4 mask），`supported_models.py` 里**没有 in_dim 100 的档**，全字段匹配不中即报错。所以不是显存问题，是缺配置档；三条路（等上游 / 自建 SupportedModel 或重打包 / 转 WanVideoWrapper loader）已写进文档，BF16 10.5GB > 8GB 这条约束在任何一条路上都成立。
  - **kitten-tts-nano：不落地，理由是硬的**。`pip install kittentts` 后卡在 `espeak not installed`（phonemizer 依赖 espeak-ng 系统库），且 espeak-ng 1.52.0 release 没有 Windows 资产；更关键是**只有英文**，仙侠中文台词用不上。更好的替代是同门 `kittenml`（Kitten-TTS-2，20 语种含中文、115 音色、可克隆，954MB），单排一轮验证。
  - **踩的坑（值得记）**：重启后端会连带 `comfy_supervisor` 重启 ComfyUI，5976 个节点加载约 **2 分钟**；这期间发往 8188 的任务全部 `All connection attempts failed` → 队列判 `interrupted`。不是新功能的问题，但让"改完就试"变成一次假失败，验证前要先等 8188 起来。
  - 文档 `docs/radar_landings_311.md`（七项判定表 + 实测 + 复现口径）。

- **#310 previz → H3 Fun-ControlNet Depth：把白模从"参考图"变成"几何硬条件"（2026-12-18）**：`#309` 对照里排第一的 tela 能力（ControlNet-Union Depth）落地。核心是**不用估深器**：白模本来就是实心体块，`DepthAnything` 会把相邻物体糊成一片，而 Blender 的 `Camera Data > View Distance` 是逐像素精确距离、零推理成本。
  - **深度源**：CYCLES **CPU**（EEVEE 里 View Distance 恒 0，整张纯白）、纯 emission 材质 + `MapRange` 归一、`max_bounces=0`、4 采样，544×960 每帧 <0.1 s，124 帧整条 **3.7–7.3 秒**（三轮实测）。序列按几何指纹（人/道具/场景/机位/焦段/blocking/画幅 sha1[:10]）命名缓存，改站位自动换新文件。
  - **挂链**：新 workflow `video_h3_funcontrol.json` = turbo 图 + `ModelPatchLoader`（v1 int8, 2.14 GB）→ `MiniMaxH3FunControlNetApply`（strength 0.7 / start 0 / end 0.75）→ `BasicGuider.model`，控制片走 `VHS_LoadVideoPath`（**`format` 必须 `None`**，默认 `AnimateDiff` 会重采样成 8 fps 加黑边）。`shot_service` 在 H3 分支按开关挂链，异常一律 `warning` 后退回纯 i2v；`.meta.json` 新增 `seed` / `control_depth`（复现靠 `seed`）。
  - **顺带修掉一个 #123 就存在的老缺陷**：`room` 后墙在 y=4.0，静帧相机 `cy = ty + dist` 会站到墙外，白模静帧本身是一整张纯灰（实测 s6 全 `#8c8c8c`）。修法 `cy = min(cy, 3.85)`，被吃掉的距离用广角补。
  - **两种锁法**：`with_people=True` 连人锁；分镜`blocking` 为空时**只锁壳体**（同时 `no_table` 关掉房间模板硬编码的 1.6 m 桌）。实测 A（连人）75 min 冷启动、人物落点全程稳但对手被压掉；B（无控制）6 min、末段凭空多一个蓝衣男贴镜头、整场换成月下巨石门；**C（只锁场景）34 min 31 s，殿/柱/长明灯/地面石板三帧全对得上**，但人从右侧漂到中央、尾段拉远、并带出黄色虚线方框伪影（推断是 scene 深度图里孤立的剑体块被当成画面结构）。
  - **结论**：默认 `off`、按镜开；只锁壳体是更安全的默认形态——它治"环境漂移"，治不了"人在画面里乱走"，后者得先把 `blocking` 写实。25 帧热态 **129 s → 96 s**（几乎零成本），124 帧 **2071 s**（8 G 卡显存换页，超线性 5.7×）。
  - **文档**：`docs/previz_depth_control.md`（链路 / 7 个坑 / 节点语义 / 三组实测表 / 用法 / 未做项）；对比图 `docs/screenshots/348_previz_control_B_vs_C.png`，成片 `docs/media/310_s6_C_scene.mp4`、`310_s6_with_depth.mp4`、`310_s6_depth_input.mp4`、`310_s6_ab_compare.mp4`。

- **#309 借鉴 tela：生成中实时预览（+ 12 项功能对照与路线）（2026-12-18）**：tela（sfumato-ai 的 C++/CUDA 本地 H3 引擎）12/12–12/16 连发 v0.5.20→v0.5.23，一批能力正是我们要自己做的（`--extend` 无缝延长、`--dub` 只重算音轨、`--guidance`/`--slg` 叠 CFG、ControlNet-Union v2 Depth/Pose、`--preview` 生成中出画、`--vram-budget` 预算前置、OpenAI 兼容 serve、W4A8 文本编码器、Spectral Tracing 0.65× 起步）。逐条对照后**先抄最便宜的一项**：`--preview`。
  - **改动 4 处**：① `comfy_supervisor._launch_spec` 拉 ComfyUI 时补 `--preview-method auto --preview-size 384`（ComfyUI 默认 `none`，一个预览帧都不推；`auto` = latent2rgb 纯数学近似，不加载模型、几乎不吃显存）；② `comfyui_adapter` 把 ws 二进制预览帧落 `data/_preview/last.png`（节流 1.2s，原子替换），新增 `latest_preview()` 按**文件 mtime** 判新旧（后端重启后不会把昨天那单的残帧当成"正在画"）；③ `GET /api/preview/latest`（`no-store`，无帧 404）；④ 前端任务条右下 `LivePreview` 浮窗，有 running 任务时每 2.5 秒取一帧，拿不到就显示"暂无预览帧"，不打扰。
  - **两个踩出来的坑**：① **帧头是大端**——ComfyUI 用 `struct.pack(">I", event)`，预览是 `00 00 00 01` + 4 字节图片类型 + 图字节；第一版按小端判 `01 00 00 00`，条件永不成立，帧全丢且无任何报错。② **必须先连 ws 再提交**——先 `POST /prompt` 再连 `/ws`，45 秒内只收到 1 条 status（`bin=0`）、progress 也没有；改成"先建连→等 ready→再提交→回填 prompt_id"，并把 ws 订阅从"有进度回调才挂"改成**无条件挂**（否则不传 `on_progress` 的调用永远没有预览）。
  - **实测**：最小 SD1.5 图（384²，12 步，`dreamshaper_8`）走程序自己的 `ComfyUIAdapter.run()`，采样途中收到预览帧并落盘 27.9 KB；1.2s 节流下 12 步只留 1 帧（H3 几十步/几分钟的采样会持续刷新）。接口无帧 404、有帧 200 `image/png`（头 `\x89PNG`）。ComfyUI 重启后命令行确认带 `--preview-method auto`，8188 正常。
  - **对照结论与后续**（详见 `docs/tela_borrowings.md`）：`--dub` 我们其实已经是这个结构（`edit_render` 先出 `novoice.mp4` 再 `-c:v copy` 混音），缺的是"只重配一条台词"；`--extend` 可用"末帧当首帧 + concat"在不换模型的前提下等价实现；**最有价值的下一项是 previz→Depth ControlNet**（把 `#123` 的白模从"给人看"变成"给 H3 当几何条件"，治站位漂移）；其余 CFG/SLG 质量档、W4A8 文本编码器、两段式超分、premerge 门禁列为 P2/P3。

- **#308 仙侠设定卡对齐验收：服装平铺格的"裤子"根因 + 「气质靠槽位」实证（2026-12-18）**：`#307` 只在写实赛道验证过，用户要求另开一个仙侠项目照 6 张设定卡（昭雪/沈璃月/琉璃/宋玉/星魔/玄翎）逐张对一遍（P15，`guofeng_3d` + `xuanhuan_xianxia` + `glow` + 9:16，无剧本，13 槽手写）。
  - **服装平铺格四轮才干净**：第一轮 6 张板的「服装（分层拆解）」格统统多出一条米色长裤 + 平底鞋，而这 6 个角色的 `clothing` 槽位根本没有裤子。根因是 `_board_part_prompt(part="outfit")` 正向里写死了 `one shirt, one pair of trousers, one pair of shoes` —— **裤子是提示词点名要的**。① 按 ` - ` 切 clothing 取件：仙侠槽位用逗号分隔，切完只剩 1 件，生成"exactly 1 item + 一串逗号描述"的矛盾串；② 改「主衣 = 首段 / 鞋 = 命中 heel|boot|shoe|sandal 的那段」+ 件数写死 2：5/6 干净，玄翎仍出米色长裤 + 牛仔短裤 + 两双鞋；③ 再把整段 clothing 原文从正向摘掉只留枚举：玄翎照旧有裤子 —— 定位为**否定词写在正向等于反向招引**；④ 最终把正向改成纯肯定描述，裤类禁加词移到负向 `_outfit_neg_extra(slots)`（**只在 `clothing` 含 skirt/gown/dress/robe/hanfu 且不含 trouser|pants|jeans 时生效**，否则会误伤写实角色的衬衫长裤），玄翎重出（task 1782）服装格只剩「羽衣 + 羽披 + 水晶高跟」，**6/6 干净**。
  - **星魔"甜妹脸"实证**：第一版 6 人脸部通透度/眼神光都达标（比 P14 好一个档），但 `glow` 的正向美型词（`delicate refined facial features`）默认把脸往幼态推，浓颜冷艳的星魔、琉璃掉味。**不动模型、不动风格、不动档位**，只改 `face`/`face_visual`/`makeup` 三个槽位补骨相词（`refined bony facial structure` / `sharp jawline, high defined cheekbones` / `cool detached gaze` / 冷调唇色），重出（task 1783）后脸型由圆变长、下颌线出来、眼神转冷、8 张表情格不再是同一个甜妹 —— **`glow` 给的是底子，气质由槽位决定**。
  - **产物**：`docs/xianxia_settingcard_alignment.md`（配置表 + 四轮修复表 + 6 人对齐逐项 + 星魔实验 + 复现命令 + 遗留）；对照图 `docs/screenshots/345_xianxia_cards_vs_boards.png`（3×2 左设定卡右生成板）、`346_xuanling_outfit_before_after.png`、`347_xingmo_face_before_after.png`。
  - **已知边界**：未跑 `xianxia` / `guoman` / `game_cg` 风格对照（每种 6 张 ≈ 1 小时）；`glow` 提亮使设定卡的深底冷调变浅一档；星魔最终版服装格变成 5 件同款裙并排（读作"分层"也通，但与其它 5 人不一致），未再追。

- **#307 角色颜值层：把「美 / 帅」做成一层可回退的开关 + 特写镜两道守卫（2026-12-18）**：用户拿着 6 张仙侠设定卡（昭雪/宋玉/琉璃/沈璃月/星魔/玄翎）指出「新冒烟生成的人物太阴暗，会降低观众期待」，要求提示词往「美」「帅」靠。排查发现这**不是模型不行**，而是三处写死的压暗机制叠在一起：
  - **根因三层**：① `ANTI_OVER_RENDER_NEG`（photo 族）负向里写着 `beauty filter / flawless doll face / poreless glass skin / airbrushed / dead glassy eyes`——本意防塑料感，实际等于明文禁止"好看的脸"；② `IMPERFECTION["photo"]` 每镜正向撒 `subtle pores and fine blemishes / slight uneven makeup / stray hairs`；③ `PHYSICAL_LIGHT["photo"]` 写死 `no studio rim light`，而"人好看"靠的就是轮廓光 + 眼神光；再叠角色槽位的 `tattered / grimy` 与夜雨冷蓝，人就被压成灰的。
  - **做法（不做孤立赞美词）**：新建 `beauty.py`，三档 `glow`（仙气美型，玄幻/古偶/甜宠默认）/ `fresh`（清透自然，都市默认）/ `raw`（粗粝写实，犯罪/战争/废土默认，**与 #306 前逐字一致**，不动负向/瑕疵/`no rim light`）。一整层同时管四件事：正向美型词块、皮肤质感、主光是否给亮面与眼神光、负向是否保留反美词。`level_for(style, genre, explicit)` 按题材自动选档，也可在项目上显式指定。
  - **贯通范围**：`projects.beauty_level` 列 + `_migrate()` 自动 ALTER；`GET /api/beauty-levels`（catalog 含中文标签与"改的是啥/影响什么"提示）；`POST /api/projects/{id}/beauty-level` 一键切档并**重算 7 条资产 base_prompt + 全片 31 镜提示词**；`style_presets`（`quality_suffix` / `anti_over_render_neg` / `lifelike_tokens` / `assemble_character_design_prompt`）；`asset_service`（负向、五种设计板分格提示词、`_beauty_block`）；`script_service`（拆解与 reassemble 两条链路都注入美型短词 + 光词，并 `soften()` 把 `tattered→simple`、`grimy/filthy→删除`）；`shot_service`（首帧负向 + 特写守卫）；`light_grades`（新增「美颜」组：`beauty_soft` 柔光美颜 / `fairy_glow` 仙光通透）；前端脚本页配置区「角色颜值层」下拉（选项带悬停说明，切档后回显重算条数）。
  - **特写镜两道守卫（本轮最费劲的部分）**：① **巨头 + 小人**——S9 特写第一次重出成"一颗占半幅的头 + 一个站在地上的小身体"，原因是外观串 `white silk robe - flowing white skirt - white cloth shoes` 与正向 `close-up, the subject fills the frame edge to edge` 打架，模型画了全身又把头放大；修 `_head_shot_clothes()` 在特写/近景摘掉下半身词 + 负向补 `detached head / oversized head / tiny body / mismatched head and body scale`。② **景别跑偏**——只挡"巨头"之后 S9 变成一张站着的全身中景；修正向写死裁切位 `head and shoulders framing only, cropped at the chest, no legs, no feet`，负向挡 `full body / legs / feet / standing figure / wide shot`，第三版才落到正确特写。**教训：变好看和景别正确会互相拉扯，特写的美型必须同时管住"裁切位"和"下半身服装词"。**
  - **踩坑**：`reassemble_episode_prompts` 的循环里没有 `slots_en`（那是另一条链路的局部变量），误写导致 `POST /projects/14/beauty-level` 直接 500 `NameError`；改 `r.framing_start / r.shot_size` 才对。另一处负向补丁引用了尚未赋值的 `_no_hands`（`_gen_frame` 里它定义在后面），`batch_frames` 报 `cannot access local variable '_no_hands'`——去掉该条件后正常。
  - **实测（P14 / ep13 / 31 镜）**：`POST /projects/14/beauty-level {"level":"glow"}` → `{"assets":7,"episodes":1,"shots":31}`；沈离 `base_prompt` 现含 `beautiful woman, delicate refined facial features, luminous translucent skin, bright expressive eyes with clear catchlight, glossy healthy long hair` + 光词块，负向已无 `flawless doll face / poreless glass skin / dead glassy eyes / airbrushed`，`tattered→simple`；31 镜 `image_prompt` 全部带美型短词。**S6**（女中景持剑）从「人在暗处、脸发灰、右下一只占画幅 1/3 的巨手」变成「人物占画更大、脸明亮精致、有眼神光」，**前景巨手顺带消失**；**S9**（瞳孔收缩特写）第三版才拿到正确景别 + 通透皮肤 + 眼神光。对比图 `docs/screenshots/343_beauty_before_after.png`，说明文档 `docs/beauty_layer.md`。
  - **已知边界**：角色设计板单张 20–25 分钟，本轮只用 `glow` 重出了沈离一张做验证，其余 3 张仍是旧档（同项目新旧混排属预期）；`raw` 档完全保持原行为。

- **#306 换赛道验收：电影写实 + 玄幻仙侠冒烟，31 镜全链路 + 16 个真 bug（2026-12-17）**：前几轮冒烟都在「现代 + 悬疑」赛道，这轮故意换成 `cinematic_film` + `xuanhuan_xianxia` + 9:16，从空项目跑到 31 镜首帧与质检，看换题材会不会塌。结果主链路一次跑通，但沿途绊出 16 个 bug（前 11 条 + 重出后补 5 条），其中 5 个只在「资产比提示词晚出现」这个时序上才暴露。
  - **新建与创作**：`POST /api/projects` → `PUT /api/projects/14` 设风格锁/题材/lifelike；大纲 task 1738 → 剧本 task 1740（**1176 字**，模型自己拆出 9 个同地点场号 1-1…9-1，被 `parse_script` 的连场合并收回 1 个地点）→ 拆解 task 1742（**31 镜 / 121s**，8 段镜头表）。
  - **bug 1：写剧本 600s 超时，只报「本地 LLM 超时」。** `write_episode_script` 不给 `num_predict`、不挂 `/no_think`，qwen3.5 的思考通道吃光预算。修：system 尾部挂 `" /no_think"` + `num_predict=1800`，<200 字时换档重试（temp+0.15、2200）。
  - **bug 2：非流式 `_post_chat` 在「连接开着但零 token」时无法定性，白等 600s。** 改**流式 + 首 token 看门狗**：`asyncio.wait_for(anext(it), 15.0)` 卡首 token，`_first_token_budget()` 按 3 t/s 估（下限 120s / 上限 480s），首 token 超时则 `_reset_runner(model)`（`POST /api/generate` `keep_alive:0` 踹掉僵尸 runner）后重挂一次。
  - **bug 3：重启后重跑拆解从第 1 段重算。** `script_service._chat_json` 加 `cache_tag` + 磁盘缓存 `data/llm_cache/<sha1:20>.json`；`_plan_chunk` 传 `plan:{场景名}:{head[:40]}`、单镜 detail 传 `detail:{场景名}:{j}:{brief}`。实测 1742 重跑每段秒级命中。
  - **bug 4：深链 `?stage=storyboard|canvas|voice|export|edit` 全报「还没有选中的项目」。** `projectId` 只活在内存。修 App.jsx：`_pidFromUrl` 读 `?project=`、`_pidFromLS` 读 `localStorage.ds_project`，`setProjectId` 双向写回，项目已删则退回项目中心。
  - **bug 5：前端构建成功、页面仍跑旧 bundle。** `index.html` 无缓存头，浏览器启发式长期复用旧 HTML（里面钉死旧 JS 哈希）。修 `main.py` 加 HTTP 中间件：`text/html` → `no-cache, must-revalidate`，`/assets/*`（带内容哈希）→ `immutable`。
  - **bug 6：道具描述重复两遍**「剧本关键道具（全片出现4次…）；剧本关键道具（全片出现2次…）」。`d1+"；"+d2` 靠字面去重，两句只差数字。修：`_desc_skeleton()`（抹数字）+ `_desc_count()` + `_merge_desc()`（骨架相同留计数大的）。
  - **bug 7：角色板「随身道具」格画现代钱包 + 钥匙串 + 圆珠笔。** `_board_part_prompt(part="props")` 写死四件现代小物。修：只画 `accessories` 槽位（≤4 件），空则画布囊/玉佩/铜钱。
  - **bug 8：「材质细节」格给粗布道袍出灰棉制服布 / 牛仔纹。** 提示词写死 `the grey cotton uniform cloth`。修：改用 `clothing` 槽位原文，只留织纹/缝线/扣子的构图约束。
  - **bug 9：场景卡时代写成「现代都市配古风元素」、油灯年代标「现代」。** `prefill_candidates_batch` 没给时代约束。修：加【时代硬约束】（玄幻/古装→架空古代；都市→当代；禁「A 配 B」）。
  - **bug 10（本轮最严重）：31 镜提示词里一个服装词都没有。** 资产入库发生在拆解**之后**——拆解时 `chars/props/scenes` 三张字典还是空的，`image_prompt` 按空字典组装并落库；`confirm-candidates` 只建资产、**从不回头重算提示词**（只有手点 rebuild 才补）。QC 原话直接反映后果：「上衣要灰，画面是黑色长袍」「下装要黑，画面是灰色紧身裤」「缺 长剑 / 缺 凡油灯」。修：`confirm-candidates` 结尾自动对全项目剧集跑 `reassemble_episode_prompts`，回传 `prompts_rebuilt`。
  - **bug 11：`_char_short` 把服装整段裁掉。** #302 把「痣/疤/肤色」插在发型之后、服装之前，最后 `_clip_words(out, 24)` 硬裁 → 发型+五官+肤色吃满 24 词，服装被丢（而注释自己写着服装是跨镜唯一身份锚）。修：改**按优先级配额填** 性别(3) > 服装(10) > marks(6) > 发型(3) > 五官(5) > 配件(3)，cap=budget+6，超预算时截断塞入而非跳过。修后林九 = `male, tattered grey linen shirt - ripped black trousers - worn leather sandals, light warm skin tone, messy black hair…`。
  - **附带修：① 远景被「腰以上」句压成中景**（S1/S16）——手部尺度守卫的 `framed from the waist up…` 与 `extreme wide shot` 同句冲突，模型只认后者；该守卫现在跳过远景/全景，并给远/全/特写各补一句**画幅占比锚**（`_SIZE_ANCHOR`）。② **4 镜判「读作 3D」**——`SHOT_STYLE_SHORT["cinematic_film"]` 只有 `cinematic film still`，补成 `cinematic film still, 35mm film photography, natural skin texture`。③ **`?stage=config` 整页空白**——配置是弹窗不是阶段，不在 `STAGES` 里，switch 无分支命中；未知 stage 一律回落 `projects`。
  - **实测（P14 / ep13）**：首帧 31/31（写实 9:16，单镜约 5 分钟）；QC 判 **16 镜 fail**（`identity 7 / content 5 / props 4 / size 4 / style 4 / people 1`）。重算提示词后 `rebuilt 31`，抽样 S1 从「无服装无场景」变成 `…, male, tattered grey linen shirt - ripped black trousers - worn leather sandals, …, ancient stone courtyard with broken monument and oil lamp stand, night, cool blue key light…`；S4 拿到 `a small brass oil lamp with a cracked ceramic base and a thin glass chimney`。清掉 16 镜首帧后 `batch_frames` 重跑（task 1751），重生 S1 实测：远景占比正确、灰布衫黑裤草鞋对齐资产、油灯在石阶上点燃，QC 由 fail 转 pass。
  - **踩坑**：`first_frame_path`/`qc_status`/`qc` 列是 NOT NULL，清空重跑必须置**空串**而不是 `None`（None 直接 `IntegrityError`）。另：`_SIZE_ANCHOR` 第一版被缩进进了上一个函数体，`rebuild-prompts` 报 500 `NameError`，dedent 后正常。
  - **重出帧回来后补的 5 条**：**bug 12 远景锚还是压不住**（S1 重出后仍判「要远景、是中景」）——`_SIZE_ANCHOR` 从「subject small in frame」改成三连可数描述（`the figure is tiny and far away in the distance` / `less than one-fifth of the frame height` / `the empty environment fills most of the picture`），重算 31 镜后 S1 一次过。**bug 13 手部近景被判「角色没入画」**——身份项问的是「发型/上衣/下装」，局部构图必然问不出来；身份项与人数项改成同口径（`size_is_closeup` 且本镜只 1 角色 → 豁免）。**bug 14 13 镜 QC 落 error**（`总预算内一句话都没答出来`，人工点整集复查也照样 error）——逐镜出图时的自动质检与 ComfyUI 抢显存（8G 卡上 ComfyUI 常驻 7.6/8.2GB），VL 被挤到 CPU 撞总预算；修两头：① `batch_frames` 收尾统一补检（`qc_episode_frames(include_error=True)`，第一镜先让 ComfyUI 卸模型）；② `frame_qc._ask` 撞到 `device kernel image is invalid` 就把本进程切 `num_gpu:0` 走 CPU，并把总预算放宽 4 倍。**bug 15 `include_error` 被 Pydantic 丢掉**——`QcBody` 没这个字段，补检瞬间「完成 0 镜」；补字段并接进任务参数。**bug 16 `str.join(a, b)` 崩掉整条补检**——`frame_qc.judge()` 里写成 `" ".join(a, b)`，只在「空镜 + VL 报出动作」时才会走，跑到第 15 镜才炸（`TypeError: str.join() takes exactly one argument`），改成 `" ".join([a, b])` 并全仓扫过无其它命中。
  - **实测（补检后）**：`pass 13 / fail 18 / error 0`；fail 项分布 `size 6 / content 6 / extra 5 / identity 4 / style 4 / prop_scale 2 / props 2 / pose 1 / people 1`。18 条里相当一部分是 2b 判据误判（写实夜景的柔和边缘被读成「3D 渲染」、油灯特写被读成「像海报占身高 50%」），没有为了报表好看去放宽判据，逐条列在 `docs/smoke_p15_realistic_xianxia.md` 第二节。
  - **环境事实**：批量出帧期间本机蓝屏 5 次（22:10 / 22:19 / 22:21 / 22:31 / 22:45 前后），全部在 ComfyUI 采样满载时；`0x00000001 APC_INDEX_MISMATCH` 与 `0x0000003B SYSTEM_SERVICE_EXCEPTION (0xC000001D 非法指令)` 两种，无 WHEA 记录、NTFS 卷正常。队列每次都能把中断的批次捡回来续跑（1751 从 s3 一路续到 14 镜），但同一批已 done 的 1750 也被重跑一次、结果文案被覆盖成「成功 0」（实际 31 镜都在）——就是 #281 那个「resume 不检查后续成功结果」的老账，本轮再确认一次现象，仍未修。**蓝屏顺带打坏 ollama 的 CUDA 后端**：任何模型（含纯文本 4b）都 500 `CUDA error: device kernel image is invalid` + `0xc0000409`，而同一时刻 ComfyUI 的 torch CUDA 正常；重启 ollama、手动 `serve` 均无效，只有 `num_gpu:0`（CPU）可用，2b 视觉模型单问 15 秒（GPU 3 秒）。
  - **产物**：`docs/smoke_p15_realistic_xianxia.md`（16 条根因 + 5 条未修 + 环境事实 + 逐页实拍）、31 镜总览 `339_p15_frames_31.png`、页面实拍 `330–338 / 340 / 341 / 342`（含分镜页 31 镜时间轴与逐镜质检红标）。

- **#305 「拆成两镜」把巨手从根上消掉：新增 `split_prop_shot()` + 3 个真 bug（2026-12-17）**：用户拍板「拆成两镜 —— 人物中景（手在身侧 / 插兜，道具不入画）+ 单条道具特写，用已有 #185 的道具正面定格镜能力」。P14 的 S5（工牌）与 S22（金属芯片）都是「手 + 小道具」动作镜，#304 七轮提示词机制无效，这轮换机制。
  - **`shot_service.split_prop_shot(db, shot, prop_name, main_ratio=0.6)` + `POST /api/shots/{sid}/split-prop`**（body `{"prop":"工牌","main_ratio":0.6}`）：后续镜号**倒序 +1**（避免 `(episode_id, idx)` 撞车）→ `db.flush()` → 原镜改写为中全景 / `props_json=[]` / `contact_kind="prop_out"`（拆分标记）/ 清首帧与 QC 字段 / `status="prompted"`；新镜 `characters_json=[]` + `props_json=[道具]` + `motion_json={"still_prop":道具,"fill":…,"zoom":0.03,"hold":true}`。时长按 `main_ratio` 拆且**总时长守恒**（`main_d=max(1,min(total-1,round(total*ratio)))`）。
  - **配套修的 4 处组装缺陷**（任一不修，拆分等于白拆）：① `SHOT_SIZE_EN["中全景"]="cowboy shot, …"`——先前用 `medium full shot` 实测出极远全景，且 `_framing_short()` 只取第一个逗号段，真正进提示词的就是 `cowboy shot`；② `reassemble_episode_prompts` 跳过 `still_prop` 镜，否则被空镜模板组装成 `detail shot of the empty space, no people`，道具消失；③ `_carry_state._FRAMEY` 扩词 `close-?ups?|medium shot|wide shot|extreme wide|two-shot|framed from|in frame|at center|centered`——S4 的 blocking「Close-up of Zhou Cheng's lowered hand at center」原样被承接进 S5，模型照着继续画巨手；④ `contact_kind=="prop_out"` 时强制清空 `_props` 槽（`_match_prop_names` 会从动作文本里把「工牌」重新匹配回来，道具外观串又进提示词）。
  - **bug 1：负向里的 15 个 hand 词在反向招手。** 正向一个 hand 词都没有的拆分镜，右下角照样补一只占半幅的前景手（`p13_s5_first_00028_`）。`negative_for(preset_key, genre="", no_hands=False)` 新增开关：prop_out 镜与无人物镜改用完全不含 hand/finger 词的负向，同时跳过 `_ext_neg` 与 `_psc` 里的手部补充词。S5 00029 一次就干净，QC pass 100。
  - **bug 2：`_paper_bbox` 在「浅灰底白卡」上整图误判。** 定格镜上下两条灰带。补 `_plate_bbox()`（四角取底色、逐像素差 >54 记主体、行列投影取包围盒、外扩 1.2%）；再补 `_plate_alpha()`（底色差分 >8 → 最大连通块 → 闭运算 9×9 → 填洞 → 羽化 1.2px），实测工牌覆盖率 20.6%，卡片圆角、挂绳孔、自带投影全保住；抠不出（<3% 或 >97%）回落圆角矩形蒙版。`_compose_still_frame` 的贴图从「矩形 paste」改成「alpha 蒙版 paste + 同蒙版投影」，`bg:"scene"` 时贴到场景虚化底上。
  - **bug 3：头身比判据在远景上瞎估。** 人物只占画高四成的中景，2B 视觉模型报 `head 0.5 / body 0.7` → 判「2.4 头身」并触发换种子重跑，白烧 8 分钟。`frame_qc` 把「完整人体」门槛从 `body_h ≥ 0.45` 抬到 `≥ 0.78`（真全身才判）。
  - **实测（P14 ep12）**：34 镜 → **36 镜 / 141s**；S5（3.0s）与 S23（2.3s）人物镜无前景手、比例正常；S6（2.0s）与 S24（2.0s）道具定格镜文字原样、卡片浮在雨夜前景；成片 `final_ep12_edit.mp4` **158.83s / 36 段 / motion={video:36, still:0}**（全片无静图段）。截图 `327_p14_split_before_after.png`、`328_p14_frames_v3_36.png`、`320/321_s5/s23_video_mid.png`。
  - **踩坑**：`EDL reset` 重建 36 个 clip 后按新镜号取配音，`p13_e12_s9_vo0.mp3` 不存在 → 渲染直接报错退出；先 `POST /episodes/{eid}/tts`（32s）再渲染。另：拆分只走 API，前端暂无入口。

- **#298 全程序技能收进「技能」页：46 项能力 + 状态四档 + 目录自校验（2026-12-17）**：用户一句「将整个程序相关的技能，总结后整理进技能栏里」。原来那页只有十套导演/表演 Skill（方法论），而程序里真正干活的能力散在 60 个服务模块里，页面上根本看不见。
  - **新增 `backend/app/services/capability_catalog.py`**：手写 46 条能力（`id/stage/name/does/detail/where/status/tags`），按 7 个生产阶段分组——`script` 剧本与结构 4 / `prompt` 提示词与词库 8 / `asset` 资产与一致性 8 / `shot` 分镜与画面 10 / `video` 视频与配音 3 / `finish` 成片与剪辑 9 / `eng` 工程与治理 4。`where` 指向真实服务文件，`integrity()` 在导入时逐个 `Path.is_file()` 校验，缺失进 `missing` 列表。
  - **状态四档照实写**：`on` 实装 35 / `soft` 实装有边界 3（十套 Skill 的九宫格只有词库、物理守卫靠规则不是模型、插帧用 ffmpeg `minterpolate` 不是 RIFE）/ `dep` 需依赖 7（Blender previz、白模绑骨、MPFB、ComfyUI i2v、口型、本地 TTS 克隆、VL-QC）/ `off` 默认关 1（成片超分 2.7s/帧）。不把「能跑但有前提」写成「已完成」。
  - **`GET /api/skills` 新增 `catalog` 字段**（`total/stages[]/by_status/status_label/integrity/note`），原有 `count/budget/beats/emotions/acting_dims/layers/impact_fx_whitelist/mcsla` 全部保留——前端旧代码不受影响，新字段纯增量。
  - **前端 `SkillsPage()` 改造**：顶部「技能总览」46 项按阶段成组；搜索框对名称/一句话/边界/标签全字段命中（搜「调色」命中 1 项：成片特效层）；阶段 chip 单选筛选；点卡片展开边界细节 + 真实模块路径（`backend/app/services/edit_fx.py` 这种可直接对照代码）；底部状态图例解释四档。原「导演 / 表演能力库（十套细则）」整段保留在下方作为展开。
  - **样式**：`index.css` 新增 `.skill-tools / .skill-search / .skill-chip / .skill-grid / .skill-card / .skill-badge / .skill-detail / .skill-where / .skill-tag`（自适应列宽 300px 起，卡片按状态给徽标配色：实装绿 / 有边界橙 / 需依赖蓝 / 默认关灰）。
  - **踩坑**：第一版把中文引号直接写进 `"…"` 字符串里，`import` 报 `SyntaxError: invalid character '、'`（7 处 `desc` + 多条 `detail`）；全部内层引号改用「」后通过。另试过按文件 docstring 自动生成目录，60 条里一半重复、一半只是工具函数，遂定「人工口径 + 机器校验文件存在」。
  - **实测**：`catalog()['total']=46`、`by_status={on:35,soft:3,dep:7,off:1}`、`integrity={checked:46, missing:[]}`、阶段分布 `4/8/8/10/3/9/4`；`npm run build` 通过（`index-D3vXLCip.js`）；浏览器实测搜索/筛选/展开三态正常，截图 `306_p14_skills_catalog.png`、`307_p14_skills_stage.png`。：用户四件事——① 很多分镜是静态图、图片没真的动起来；② 装 ffmpeg 的 `eq` 滤镜；③ 特效参数自动按剧情匹配、人工项鼠标悬停要说明"改什么/影响什么"；④ 上一轮押后的 6 插帧 / 11 音效点 / 14 成片超分一起做掉。
  - **"静态图"根因不在渲染器，在素材层**：`shots` 表 ep12 34 镜只有 s1 `status=video_ready`，其余 33 镜 `video_path=NULL`；`tasks` 里 `batch_videos` 跑过 4 次（1470/1471/1474/1495）**全部 cancelled**，卡在"视频 s2（1/33）"——8G 卡单条 i2v 15–60 分钟（`vid_h3_turbo` 15–40min、`vid_wan21_480p` 30–60min），34 镜等于跑一整天，每次手动取消。而旧渲染器对没视频的镜**静默换成首帧定格**、进度文案还只写"成片完成 141.4s"，于是成片就是"33 张幻灯片 + 1 段动态"。
  - **定格兜底也必须有运动**（新增 `services/edit_motion.py`）：`pick_mode()` 按镜号轮换 in/out/left/right 四种缓动，`still_filter()` 先 `scale=2w:2h→crop` 再 `zoompan`（1.0→1.1 缓推、亚像素级不抖），默认幅度 `fx.motion.zoom=10%`。渲染器 `_segment_filters` 增 `still_motion` / `interp` 两个 kwargs，`_conform_video` 对静图段改用 `-loop 1 -framerate fps -i` + zoompan；分镜页成片那条路（`voice_service._make_still_seg`）接同一套，失败自动退回纯定格。**有真视频的镜完全不走这条**，不会两套运动打架。
  - **短素材慢放铺满镜位**（`edit_edl._clip_from_shot`）：视频比镜位短时不再把镜截短，而是 `speed = max(0.35, src_dur/slot)` 慢放铺满，配插帧就是顺滑慢镜。
  - **插帧顺序的坑**：必须**先 minterpolate、后 setpts 拉长**。反过来等于在重复帧之间插帧，插出来仍是重复帧（1/2 静止）。另外插帧后**不能立刻 `fps=24`** 降回去——等于把刚补的中间帧丢掉一半；顺序是 `插帧到 fps/speed → setpts 拉长 → 末尾 fps 归一`（`_segment_filters` 里 `if not interp: head += fps` 就是这一行的由来）。
  - **禁止静默定格**：`render()` 返回值新增 `motion:{video,still,still_motion,slow_interp}` / `sfx` / `upscale`；`export_final` 进度文案追加"（N 镜为静图运镜兜底，没视频）"并回传 `motion`。本轮实测返回 `motion={video:1, still:33, still_motion:true}`——**33 镜是静图这件事从此显形**，而不是被悄悄抹平。
  - **完整 ffmpeg + eq**：原用的 `D:\Comfy-Desktop\...\video2dlssnr\bin\ffmpeg.exe`（N-126386）是裁剪版，`--disable-libx264` 且**没有 eq**（`-filters` 只匹配到 equalizer 的描述文字），只有 NVENC。gyan.dev / BtbN 直连与 gh-proxy 镜像实测都只有 ~1–3MB/几分钟（太慢，已停）。最终在磁盘上找到现成的完整版 `D:\AI分镜\ffmpeg\ffmpeg.exe`（N-128273，162MB），逐项验证 `subtitles/ass/curves/noise/vignette/blend/gblur/split/fade/xfade/anoisesrc/tremolo/minterpolate/eq/zoompan/apad/adelay/amix/atempo/loudnorm/drawtext` 全部 OK，含 `libx264`+`h264_nvenc`；复制到 `tools/ffmpeg/bin/`，`config.py` 优先取它。`edit_fx` 增能力探测 `caps()/has()`，`_LOOKS` 每档加 contrast/gamma，`grade_chain()` 有 eq 时走 `eq=contrast:gamma:saturation:eval=init`（`eval=init` 省每帧重算），缺 eq 回落 `colorchannelmixer` 饱和度矩阵。
  - **踩坑：新版 ffmpeg 删了 `-vsync`**：`edit_upscale` 抽帧用 `-vsync 0`，在 N-128273 上直接 `Unrecognized option 'vsync'`、`Error splitting the argument list`。改成 `-fps_mode passthrough`（等价"每帧都留"）。
  - **参数按剧情自动匹配**（`edit_fx.auto_fx`）：统计逐镜调色档分布、夜镜比/雨镜比/打斗比/特写比/均长，推导 LUT 强度、颗粒与暗角、泛光、变速开关、白闪/黑场时长、环境音音量、头尾卡文案、sfx 与超分默认值，返回 `(cfg, report)`，report 带 `looks/main_look/night_ratio/rain_ratio/impact_ratio/closeup_ratio/avg_dur/notes[]`。API：`GET /episodes/{eid}/fx` 返回 `{fx, help, ready}`；新增 `POST /episodes/{eid}/fx/auto`。
    - **判档只信结构化字段**（`int_ext`/`tod`/`scene_name`/`light`/`atmosphere`），不信 `video_prompt`：第一版把 prompt 拼进判档文本，`_INDOOR` 里的"车厢/室内"这类通用词把整集 31/34 镜误判成 `warm_indoor`（夜雨站台被判成室内暖调）。prompt 现在只在结构化字段全空时兜底。
  - **悬停说明**：`edit_fx.HELP` 约 20 条（lut/grain/bloom/speed/transition/ambient/cards/interp/sfx/upscale/motion 及其子项），文案固定三段式"改的是啥 / 影响什么 / 建议区间"；前端 `Tip` 组件（`<span class="fx-tip" data-tip>` + `<i>?</i>`）用 CSS `::after` 弹气泡，11 处标签全部挂上，滑杆各自保留原生 `title` 兜底。
  - **6 插帧（RIFE → minterpolate）**：rife-ncnn-vulkan 的 GitHub release 直连**失败**、gh-proxy 镜像 45MB 级下载也只有 ~1MB/3min，遂改用 ffmpeg 自带 `minterpolate(mi_mode=mci, mc_mode=aobmc, me_mode=bidir, vsbmc=1)`，只作用于 `speed<0.995` 的慢放镜。**这是等价替代，不是 RIFE 本体**，如实写在 README 的边界里。
  - **11 音效点（库优先 + 合成兜底）**：项目本来就有 `sfx_library`（索引 4127 条 + 4127 个 mp3），但库里以环境氛围为主：`脚步` 265、`开门` 4、`关门` 4、`撞击` 34，而 `手机震动/翻纸/信封/耳光` **命中 0**。所以 `edit_sfx` 用"库优先、命中不到就合成"：`library_for()` 按关键词命中数与时长（>6s 排除）打分，`_read_wav()` 用项目 ffmpeg 解码成 44.1k 单声道并剪掉前 40ms 静音；取不到走 numpy 合成（foot_wet/foot_wood/foot/door_open/door_close/phone/paper/fabric/impact 九种，FFT 带通 + 指数包络 + 低频正弦）。`cues_for()` 把"手机 0.40 / 开门 0.18 / 关门 0.42 / 脚步 0.12 / 纸 0.45 / 衣物 0.30 / 撞击 0.55"折算成镜内相对位置；`build_track()` 纯 numpy 铺轨（不靠 ffmpeg 拼几十条 adelay），峰值 >0.98 归一。渲染器 `_mix_extra()` 与环境音床同口径（`apad→atrim→amix=longest`）叠成 `ambient_sfx.m4a`。
  - **14 成片超分（用现成 torch，不下载）**：不动 GitHub，改用 ComfyUI 的 python（实测 `torch 2.12.1+cu130, cuda True`）跑 `tools/realesrgan_cli.py`——自实现 RRDBNet（23×RRDB、nf64、gc32）+ 256 块、16 重叠分块推理防 8G 爆显存。权重只用 `4x-ESRGAN.pth`（64MB）：实测 `RealESRGAN_x2plus.pth` 的 `conv_first` 是 **12 通道**（不是 RGB 超分，载入即 `size mismatch`），`RealESRGAN_x4plus.pth` 只有 5MB 且是 `body.*` 另一套结构。**踩坑：权重是 Sequential 索引命名**（`model.0` / `model.1.sub.{i}.RDB{k}.conv{j}.0` / `model.3|6|8|10`），与 BasicSR 的 `conv_first/body.*` 完全不同，因此 `load()` 加了 `_remap()` 并改成缺失/多余任意一个键就报错（旧版只查"缺 >8"会把结构错位放过去）。目标 2 倍时也用 4x 模型推理再 LANCZOS 降到目标尺寸。
  - **实测（P14 ep12 / 34 段 / 9:16 / 416×704）**：
    - 自动匹配报告：`looks={night_rain:31, neon:3}`、夜 100%、雨 74%、打斗 15%、特写 85%、均长 4.15s → LUT 0.62 / 颗粒 12 / 暗角 0.48 / 泛光 0.40 / 变速开 / 白闪 0.13 / 黑场 0.24 / 环境音 0.58。
    - 成片 `final_ep12_edit.mp4` **148.52s**（计划 141.45s + 片头 2.58 + 片尾 3.21），`segments=34`、`subtitles=19`、`fx=[lut,grain,bloom,speed,transition,ambient,cards,interp,sfx,motion]`、`sfx=true`、转场 flash 11 / over 20 / black 3。
    - **静图真的在动**：在 20s / 60s / 110s 三个静图镜窗口各取相隔 0.6s 的两帧，帧差均值 **2.9–4.0**（旧版定格是 0.0），肉眼可见缓推；三帧对比图 `304_p14_still_motion.png`。
    - 音效轨 `sfx.wav` 150.3s、峰值 0.445、**非零窗口只占 6.2%**（是短促贴点不是底噪）；`ambient_sfx` 与纯 sfx 轨平均差 0.0094 → 确实混进去了。
    - 超分实测 1.2s 片段（29 帧）：416×704 → **832×1408**、24fps 保持、耗时 **78.7s**（≈2.7s/帧）；A/B 见 `305_p14_upscale_ab.png`。按整片 148s 折算约 2.7 小时，因此默认关、只在自己定了分辨率后再开。
    - 面板截图 `303_p14_fx_auto_help.png`（自动匹配报告 + 悬停气泡定格）。
  - **仍在的边界**：34 镜里 33 镜没有 i2v 视频这件事本身没解决——本轮只把"没视频"的表现从死定格改成运镜+插帧、并让计数显形；真要 33 段视频得先启动 ComfyUI 并接受 ≈一整天 的串行生成。`batch_videos` 的分帧/降本参数未动。

- **#296 成片特效层（1+2+3+5+8+9+13，2026-12-16，用户圈号）**：14 项清单里先落七项"不加新模型、不改剪辑语义"的；6 RIFE 插帧 / 11 音效点 / 14 Real-ESRGAN 超分进下一批。
  - **① 按场景 LUT**：四档（`night_rain` / `neon` / `warm_indoor` / `day`）按"这一镜是什么空间、什么时段"从场景名 + 镜头提示词判定，不与"情绪"绑定；强度 0–1 用 `blend=all_opacity` 与原图混，默认 0.55。
  - **② 颗粒 + 暗角**：`noise=alls=N:allf=t+u` + `vignette`，暗角强度换算成角度，0 = 关。
  - **③ Bloom**：`split → gblur(sigma≈w/38) → curves 只留高光 → blend=screen`，默认 0.34；只对路灯/霓虹/湿地面泛光，不会整片起雾。
  - **⑤ 分镜加速**：打斗 1.15–1.35×、≥4s 长镜 1.08×、≤2s 短特写 0.95×、其余 1.0，**有台词镜一律不动速**。速度**写回 EDL**（`POST /fx/auto-speed`），字幕/混音/时间轴自动重算——渲染期偷偷变速会让三者错位。
    - 第一版把"特写/近景"一律 0.92，34 镜里 24 镜被放慢，整集反而长了 8%：减速必须是少数派。
  - **⑧ 转场升级**：打斗/掐/夺 → `fade color=white`（白闪入）；离别/沉默/换场 → `fade color=black`（黑场入）；已有重叠的衔接换 `fadewhite` / `slideleft`。**只在硬切上加"入点效果"，绝不自己加时长**；有重叠的镜不再叠 fade，否则画面被压黑两层。
  - **⑨ 环境音床**：雨（粉噪 + 高通 + tremolo）/ 街道地铁（棕噪低压）/ 室内（轻粉噪）按场景逐段生成，跨场景交叉淡化；有原生环境音时 `amix` 叠加而非替换。片头卡期间静音（整轨 `adelay` offset）。
  - **⑬ 片头尾卡**：PIL 出 1080 比例帧（剧名 / 第 N 集·标题 / 下集预告 或「本集完」）→ NVENC 成 mp4 → 与正片无损 concat；台词落点、字幕、环境音两条轨全部按 `offset` 后移。
  - **踩坑 1（滤镜不存在）**：本机 ffmpeg 没编 `eq`，`No such filter: 'eq'` 让整段 conform 直接失败。对比/饱和改用 `curves`（gbrp 上真 RGB 曲线）+ `colorchannelmixer` 饱和度矩阵。
  - **踩坑 2（调色过暗）**：第一版把夜雨档中间调压到 0.45，实测整张脸暗 25%、皮肤发灰。现只推阴影（0.5→0.49），中间调几乎不动，饱和压到 0.95——要的是"雨夜冷光"，不是"欠曝"。
  - **踩坑 3（环境音被截断）**：34 段 AAC `-c copy` concat 只有 ~7s，`amix=duration=first` 又把整条截到 7s，成片后半段没有环境音。现在拼完**校验时长**（容差 5%），不对就重编码；混音改为两条先 `apad` 再 `duration=longest`。
  - **踩坑 4（片头卡在下雨）**：原生环境音与合成床都从 0 起播。两条轨都按 offset `adelay`，卡上实测 −180dB（真静音），正片 2.5s 起才有声。
  - **踩坑 5（`fade` 的白色）**：白闪走 `fade=t=in:color=white`，需新版 ffmpeg（本机 N-126386 支持）；老版本会把 color 当非法参数。
  - **实测**：P14 ep12（34 段 / 141.45s 计划 / 9:16）渲染 56s 完成，成片 148.52s（含片头 2.58s + 片尾 3.21s），19 行字幕烧录，音轨峰值 −3.7dBFS 无削顶；转场分布 flash 11 / over 20 / black 3。截图：`299_p14_fx_panel.png`（面板）、`300_p14_fx_grade_ab.png`（调色前后）、`301_p14_fx_final_sheet.png`（成片抽帧）、`302_p14_fx_transitions.png`（白闪/黑场逐帧）。

- **#295 P14 逐镜十一类缺陷收口（2026-12-16，用户逐镜点名）**：用户按 s3–s32 点出 11 类问题。查清 16 处根因，逐条落改，重出 12 镜（task 1642–1661），验收表 `docs/screenshots/298_p14_all34_fix295.png`。
  - **空镜出人（s9）**：`_contact_seg` 在 `characters` 为空时仍写"苏芮右手捏纸角"→ 站台长出巨脸。空人物直接返回空串。
  - **场景串光（s7/s30 白天灰）**：`_light_visible_hint` 把"车厢顶灯 + 车窗冷光"硬编码成所有夜景的可见光斑。改为按场景文本分三档（户外街道/车厢/室内）；另在多人合并指令里补夜景先验（`no daylight, no overcast grey, no flat white ambient`）——合成器会把两张夜景"中和"成灰白天光，只写 `consistent lighting` 管不住。
  - **衣领被截半（s9/s24 衣物词泄漏）**：`_char_looks` 把 clothing+identity 拼接后取前 6 词，断在 "worn"。改为按 `+ / ,` 切单品取前两件 + 性别词前置。
  - **痣/肤色漂移（s18/20/21/28/29）**：短版模板的 `char_short` 里 face 槽被 `split()[:12]` 硬切，断在 `small mole under left`；s20/s21 该段干脆被预算挤掉。新增 `_face_marks()` 把痣/疤/肤色单列成句，`_look_tokens` 改为按整条逗号短语累加到预算，绝不切半句。
  - **多人脸被当道具画（s13/s16/s17/s30 出现 "id badge in dark grey hoodie + worn"）**：`blocking_tokens` 拿道具 label 当人物指代。命中 badge/card/phone/document… 时改用 `the man` / `the woman` / `person i`。
  - **部位特写自造畸形手（s3/s5/s22/s26/s32）**：① "only the thumb, two or three fingers" 这类"数字指"写法会被模型当事实执行，必出三指手——删除；② "fill most of the frame" 在 9:16 等于"画巨手"——改为 arm's length + 占画幅约 1/3；③ 手指不再全数露在镜头前，允许被物件遮挡，只要求指节读得出正常人手。
  - **脸特写退化成全身照（s18/20/21/28/29，本轮回滚后修复）**：`_closeup_no_face` 补中文脸词回查（脸/面部/表情/嘴角/目光/眼神…）后，"有脸"被正确识别，立绘参考跟着回来了 → Qwen 照着全身立绘画站姿。修法：单人脸特写（机位变体已撤锚）**只喂脸裁图**，并把提示词里的 `as image_1 and image_2` 改成 `as image_1`（少一张图却写着 image_2，模型会补第二个人——s29 出过"前景大脸+背景同一人全身像"的复制人）。
  - **部位特写误吃脸特写**：`_hand_part_shot` 的标记里含过于宽泛的 `extreme close-up on`，把"脸特写"也判成手部特写，于是脸与机位句被当"表演段"剜掉 → 出全身。改为只认带 hand/fist/hands-only 的完整标记，并对 `close-up on the face/head/eyes` 直接否决。
  - **手上道具凭空长出来（s11「礼物」/s22 芯片+工牌糊成一张卡）**：道具库里 `文件` 的 subject 原文含 `red ribbon`，s11 因此像礼物——subject 改为 manila folder 版并重出资产图；s22 属另一类：动作只"抽出半截芯片"，工牌是贯穿道具却仍进外观短句、还被 previz 投影贴字糊到手上。修法两道：`_prop_brief` 与部位特写道具收窄只保留动作里点到的道具（多道具镜生效），`paper_target` 对"动作没提到"的道具不做纸面合成。
  - **短版模板脸必漂**：`_char_short` 在 budget>=22 时补 `face_visual`（≤9 词）+ 痣疤 + 肤色。
  - **已接受的结构性限制（勿再靠提示词硬碰）**：多人合成镜（s15/s16/s17/s30/s33）由 Qwen edit 继承单人构图，景别仍偏全身；s14 单人近景脸仍偏通用动漫脸（短版模板 + t2i，脸锁只有一张脸裁图可喂）。
  - **方法论**：①"数字指"必出畸形手；②"占满画面"在 9:16 = 巨手；③空镜出人几乎都是 contact/light/承接句还在提人；④短版模板 char_short 不含五官与痣/肤色，脸一定漂；⑤场景色温硬编码到某空间会跨场景串光；⑥参考图数量与提示词里的 `image_1/image_2` 指代必须一致。

- **#294b 收尾：多人合成链路两处硬伤（2026-12-16）**：
  - `_side_by_side` 用 ComfyUI 风格的 `prefix`（含 `drama_studio/` 子目录）直接拼本地路径，生成 `...\shots\drama_studio\p13_s7_first_sbs.png` → 整镜 `FileNotFoundError`。改为取 `prefix` 最后一段做叶子名 + `mkdir(parents=True)`。
  - 双人特写走合成链路时，合并指令默认"同地平线全身站立"，s7（镜头卡=特写）合成出来是双人全身照。`_merge_tail` 现按 `shot_size` 追加 `close-up framing, upper bodies only, cropped at the chest, both faces large in the frame, no full body, no feet, no legs`。
  - **实测限制（勿再靠提示词修）**：Qwen edit 合成器会继承两张单人 init 的构图，`upper bodies only` 只能弱约束，s7 收画幅后仍偏全身。要真正拿到"双人特写"画幅，只能让单人图本身以特写画幅出（牺牲身份稳定性），或改用局部重绘/裁切。当前取舍：**优先两人齐、身份对、站位与反应对**，景别偏差记为已知限制。
  - 多人合成在 8G 卡上跑 19GB edit 模型会把 ComfyUI 拖到无响应（回退 img2img 亦 ConnectError，需等其自恢复）。合成属重链路，批量重出时须串行、且不与首帧批量并行。

- **#294b 残留四问题（s24 物件镜出人 / 脸特写同图 / 场景色温跑偏 / 多人特写丢人）（2026-12-16，P14 逐镜验收）**：
  - **s24「芯片悬浮」为什么一直出人**——四条独立绳子，砍一条都复现：
    1. `_look_tokens` 给单人镜写 `the same chinese man as image_1 and image_2, same face and same hair, … hoodie + jeans + boots`，并且**插在第 3 位**（画风、场景之后）。正向里一旦出现一个完整的人，后面再写多少遍 `object only, no person in frame` 都拉不回来。物件镜现在整段跳过外形锚词。
    2. `physics_guard.apply_frame` 补的是 `anatomically consistent head and neck, symmetric shoulders, the head sits naturally on the shoulders` —— 对物件镜等于明说"画一个人"。物件镜跳过物理守卫。
    3. img2img 分支的 `#204i` 会补脸锁/立绘参考图（`p13_portrait22_face_*` / `p13_board_front_*`）。物件镜不再注入这两类参考图。
    4. 句尾残留 `wet hair and soaked shoulders`（天气/特效词带来的）与 `consistent lighting and character appearance`（承接句）。新增 `_OBJ_PERSON_RE`：物件镜按逗号段过滤，命中 hair / face / shoulder / skin / eyes / head / body / person / character / hand / finger / arm / chin / lips 等人物器官或人物指代的段整段删掉，唯一保留 `no person in frame` 这类否定句本身。
    另外 `_facey`（脸特写构图档）原来会把 `extreme close-up on the face, the face fills most of the frame` 写进**物件镜**的正向——给物件镜单开构图档：`extreme close-up on the object, the object fills most of the frame, macro product shot, … background heavily out of focus`，并同时在负向压 person/face/portrait/bust shot。
    **结果**：s24 从「周城大脸 + 芯片挂在下巴前」→「夜雨站台，芯片悬浮在雨里、水珠滑落」纯物件微距，画面里没有人也没有手。
  - **脸特写四张同图**（s20/s21/s28/s29 都是苏芮「嘴角/眼神」特写）：根因是**定妆正脸 init 把构图锁成正面对称平光**——把 denoise 从 0.80 抬到 0.88 实测无效（s21/s28 照旧正面胸像）。改成：单人近景/特写且命中机位变体时**连锚一起跳过**（`_face_anchor_loose` → 复用 `_part_anchor_skip` 通路），构图交给提示词、身份交给脸锁参考图。`_FACE_CAM_BY_IDX` 六个变体全部改成带**明确转头**的描述（原来的 `eye-level but off-center framing` 只挪构图不转头，s29 因此一直是正面）。变体句**不能追加在句尾**（靠后权重极低），现在插在 `close-up` 景别词的**下一位**。中文表情换成干净英文视觉词（`_EXPR_ZH_EN`），不再走机翻长句。
    **结果**：s20 过肩 3/4、s21 侧profile、s28 荷兰角侧身、s29 转头 3/4 带笑，四镜肉眼可区分，五官仍是同一个人。
  - **s2 白天灰调 / s7 整片霓虹紫**：`negative_lib.KIND["night"]` 增加 `daylight, bright sun, blue sky, overcast grey haze, neon purple glow, magenta neon light, pink neon haze, cyberpunk neon signage`，提示词含 `night` 时无条件追加。s2 已回到夜雨站台色温（可辩识的路灯、湿地面反光）。
  - **多人特写丢人（s7）**：`_local_shot`（特写/近景不做「先出单人再合成」）的条件把两人特写也排除了，而 Qwen 单人 t2i 在两人特写里经常只画一个人。改为 `特写 且 角色数 < 2` 才排除——两人特写回到合成链路。
- **#294 负面提示词真正生效（2026-12-16，P14 全量重出验证）**：
  - **先查清楚"写了却没有用"**：Qwen 图像通道（`char_portrait_qwen.json` / `char_qwen_img2img.json`）的负向接线是**对的**——`TextEncodeQwenImage21` 有 `negative_prompt` 输入，输出 `[4,1]` 接到 `KSampler.negative`，`comfyui_adapter.apply_overrides` 的 `negative_text` 也一路能写进去。问题在 `KSampler.cfg = 1.0`：**cfg=1 时负向分支不参与计算**，所以半年来堆的那几千字负向词（`prompt_templates.NEG_BASE` 六 stage、`style_presets.ANTI_OVER_RENDER_NEG`、`shot_service._shot_neg`、`asset_service._negative_for`）全部在空转。
  - **不能简单抬 cfg**：`qwen_image_2.1_int8` 是 CFG 蒸馏档（README #40 与本文 #292 都记着"cfg=1 蒸馏"），抬到 2.5 会二次引导、炸对比度并让画风漂移。
  - **改用注意力层**：模板里插 `NAGuidance`（Normalized Attention Guidance，ComfyUI 官方描述就是 "enabling negative prompts on distilled/schnell models"）——`UNETLoader → NAGuidance(model) → KSampler.model`，`nag_scale 4.0 / nag_alpha 0.5 / nag_tau 2.0`，**cfg 仍是 1.0**。负向由 KSampler.negative 那条条件喂进去，在注意力层做归一化抑制，蒸馏模型也能吃到。
  - **负向词分三层重建**（新模块 `backend/app/services/negative_lib.py`，按用户给的《负面提示词完全指南》四条规矩）：① 通用底板（lowres / blurry / jpeg artifacts / bad anatomy / bad hands / extra·missing·fused fingers / mutated hands / poorly drawn face / watermark / signature / logo / oversaturated / duplicate）；② 风格族（anime 禁 photorealistic·real photo·3d render；photo 禁 plastic skin·waxy skin·doll-like·airbrushed；3d 禁 photographic realism；paint 禁 airbrushed gloss）；③ 镜型（hand / face / object / scene / wide / video 各补那几项特有坏法）。带 `allow_text`（纸面要出中文时摘掉 text/letters/logo/watermark）与 `allow_people`（场景里本来就有人时摘掉 people/person）两个开关，避免正负打架；总词量压在 40 以内。
  - **shot_service 接入**：`_shot_neg` 之后新增 `_neg_add_kind()`，按景别 + "no person in frame" 标记 + 手部解剖词判 hand/object/face/wide，再补对应小段；`QWEN_CFG`（env `DS_QWEN_CFG`，默认 1.0）留作对照实验入口。
  - **装备板也一起吃**：资产板每格走 `char_portrait_qwen.json`，插了 NAG 后资产负向（`_negative_for` + 人形排除 `NEGATIVE_ENV_SUFFIX`）同步生效，无需改资产代码。
  - **顺带修 s24 的"物件镜必出人"**：`script_service._staging_seg` 会给每镜补「X on frame left, camera holds the 180-degree line」，而纯物件特写的正向里写着 `object only, no person in frame` —— 两句直接打架，模型听更具体的站位句，于是 s24 每次都是「一张大脸 + 悬浮芯片」。现在 `_prop_closeup_vars` 命中时给 shot 打 `_obj_only`，`_staging_seg` 见到就不写站位（组装 `_assemble_shot_prompts` 与重组装 `_rebuild_shot_prompts` 两处都接）。
  - **视频侧的限制写明**：`video_h3_i2v.json` / `video_h3_turbo.json` 走 `BasicGuider`（无 CFG、无 negative 输入），H3 在结构上**没有负向通道**，只能靠首帧正负向与 i2v 的物理词约束；这是模型节点决定的，不是配置问题。
  - **实测（P14）**：同镜同提示词下 s10（双手攥文件 + 工牌）= cfg1 旧版 00008 双手糊成两个大拳头、纸面字糊；NAG 版 00009 **十指分明、双手正确合握、纸面「茶芮公司·内部清洗计划」清晰、无水印**，耗时 74s（旧版约 60s，+20%）。s1（工牌手特写）NAG 版五指令位正确、"工牌"二字清晰。s32（掐掌心）NAG 版仍是「拳」，指节结构比旧版更清楚但极端手部大特写偶发指序错乱——768 竖幅下手指占画幅太大，属模型上限。
- **#293 局部镜四条漏（2026-12-16，P14 34 镜重出后逐张比对得出）**：
  - **s13 攥住手腕被拍成单拳**：`_part_shot_vars` 的抓握档只会出「一只手」，而「苏芮攥住周城手腕」要两只手。新增 `_wrist_grab` 分支（攥/抓/握/掐 + 手腕）：两只手都在画内，一只手扣在另一只腕上、手指绕腕一圈。
  - **s22 掏芯片出成工牌**：`_prop_anchor` 按英文外观串给道具打分，而提示词里永远挂着角色的 `metal ID badge clipped to pocket`，工牌因此抢了参考图位；`_prop_init_image` 也是拿 `image_prompt` 判「道具用没用上」。两处都改成**中文道具名命中中文动作句优先**，英文只作兜底。
  - **s10 文件特写把人吃掉 / s24 芯片悬浮出成周城大脸**：`_prop_subject_shot` 只看 blocking 冒号前缀，脸词不进判据；`_obj_only_shot` 只认中英文物件词，读不懂落库的 `object only, no person in frame`。修法：前者加脸词否决；后者认这个标记，并对部位/物件特写**撤脸锁参考图**（物件镜连立绘也撤），不再喂"一张正脸"。
  - **s10 反过来又被定妆正脸锚成大头**：新增 `_prop_part_mix`（特写 + 解剖词 + 道具 + 脸词）——跳过人像锚，但保留脸锁/立绘参考图，让「双手攥着文件」由提示词驱动。
  - **顺带**：卡证类拍背面时补 `back side faces the camera, no logo on this side`；握持取景收紧到「拇指 + 两三指 + 物件」，Qwen 在 768 竖幅上整手入画爱多画一根指头（s1/s5 两版 6 指）。
  - **结果**：s1/s3/s4/s5/s10/s13/s32 语义与主体正确；s22 仍带工牌（道具并集 + 参考图选择）、s24 仍有半身人物、s11 合成镜道具被换成「礼物盒」——记录待下一轮。
- **#292b/#292c 部位特写补两道（2026-12-16）**：
  - **#292b 有道具的部位特写走「手 + 物件」**：`#292` 的握拳口径对「攥工牌/掏芯片」这类镜是错的——空拳里没有物件，观众只看到一只攥紧的手。`script_service` 新增 `_PART_PROP_ZH`（工牌|文件|芯片|手机|信封|钥匙|书|册|票|卡|药|刀|绳），命中时 `_part_shot_vars` 改出「hand holding the object, the object clearly visible inside the grip」，物件仍是画面主体。
  - **#292b 脸词表统一**：`shot_service` 里 6 处行内 `r"面部|脸部|脸上|…"` 各写各的，最全的也只有「面部/脸/表情/嘴」，**「眼神」「目光」「眉头」全漏**——s10「双手攥着文件，指节发白，眼神扫过」因此被判成纯手部特写，人被剔出画。统一为单一 `_FACE_ZH_RE = 脸|面部|眼|目光|眼神|表情|嘴|嘴角|眉|五官|泪|脸颊|下巴|头发|喉|脖|颈`，`physics_guard._part_only` 的脸词同步补齐。
  - **#292c 参考图全挂时别让整镜失败**：ComfyUI 重启窗口里 `upload_image` 全部抛异常 → `imgs` 为空 → 模板里的 `placeholder_a/b.png` 没被摘 → ComfyUI 校验 400（P14 批量批次 s1–s6 报 "All connection attempts failed"、s7 报 "Invalid image file: placeholder_a.png"）。现在 `_edit` 通道在 `imgs` 为空时也摘掉三个槽与占位 LoadImage 节点，退化成纯文生图并打日志，不再整镜失败。
- **#292 部位特写（手/脚）在拆解层改口径 + 运行时撤锚（2026-12-16）**：#291 的三道运行时守卫（撤脸参考图、不插外形锚词、正向写死取景）全部触发，s32「手指掐进掌心」**仍然连续三版是苏芮大头照**。逐层排查后是四根绳子一起把画幅拽回脸上：
  1. **拆解层落库的串里就写着这个人**：`image_prompt` 由 `_assemble_shot_prompts` 在拆解/`rebuild-prompts` 时生成，模板槽位顺序是 `style_short, framing_short, state_short, action, char_short, …`，`char_short`（= `_look_tokens` 同源）把 `female, long dark brown hair tied in a messy low bun` 直接写在动作后面。**运行时守卫改不动已落库的串**。
  2. **init 还是脸**：`#287`（定妆正脸）与 `#204j`（同角色同景别锚）两条分支都在近景/特写触发，denoise 0.60–0.80 压不掉构图——两张锚图里主体就是一张脸。
  3. **风格锁第一个词在要求画脸**：`_force_style_head` 把 `2D anime style, … expressive detailed eyes` 钉在句首，#250 的本意是锁画风，但「expressive detailed eyes」是画脸指令。
  4. **物理守卫把画幅往下拉**：`frame_tokens` 给特写补 `anatomically consistent head and neck, symmetric shoulders, the head sits naturally on the shoulders`。

  修法（四处一起改，缺一条都复现）：
  - **拆解层**：`script_service` 新增 `_part_shot_vars()`——只看**中文动作原文**（英文/模板词里永远有 hands/wrist，拿拼好的提示词去判会把每张近景都判成手部特写，`#287d` 踩过），命中「特写/近景 + 手部解剖词（指节/指尖/手指/掌心/手掌/手腕/拳头/指甲/踝）+ 无脸/喉/手机/屏幕词」时：`char_short` 置空（服装交给立绘参考图）、`framing_short` 改写成 `extreme close-up on the hand only`、动作句前补「单只手/攥紧的拳头占满画面」、动作句后补「脸和头出画、腕部切掉」，并清空 `task`（避免景别词重复）。抓握类（掐/攥/握/捏/抓/扣/拳）改用**握拳**取景：「手指收进掌心、指头藏在掌内」——张开的巴掌必然被数手指，Qwen 在 768 竖幅上几乎每次都多数一根（s32 两版 6 指）。组装处（`_assemble_shot_prompts`）与重组装处（`_rebuild_shot_prompts`）都接同一套。
  - **顺带修物件特写**：新增 `_prop_closeup_vars()`——特写/近景、有道具、动作句里**没有任何角色名**、无面部/解剖词时（P14 s24「半截金属芯片在雨中静止悬浮」却挂着周城），`char_short` 置空并补 `object only, no person in frame, macro product shot`。实测 s24 从「周城的脸 + 芯片不在画内」变成芯片微距。
  - **运行时撤锚**：`_qwen_frame` 里 `_part_anchor_skip`（动作命中解剖词且无脸/喉词）**同时跳过 `#287` 定妆正脸与 `#204j` 近景锚**，改纯文生图 + 立绘参考图；`_force_style_head` 对部位特写用剔掉 `expressive detailed eyes` 的风格锁；`_gen_frame` 里清掉 `wet hair and soaked shoulders` / `head and neck` / `symmetric shoulders` / `environment visible behind the head` 这类往头上拽的词。
  - **物理守卫**：`physics_guard` 新增 `_part_only()` 与 `_BASE_PART`——部位特写改补「五指、手指收拢重叠、无多余手指、画面里没有头脸」，不再补头颈肩。

  **实测（P14 s32，七版）**：00008（只改动作句）→ 大头照；00009（撤脸锚但 `#204j` 还在）→ 大头照；00010（清词）→ 大头照；00011（风格锁去眼）→ **手占满画面**但 6 指；00012（换握拳）→ 6 指；00014/00015 → 握拳、五指令位正确、脸部完全出画、背景是夜雨站台。结论：**拆解层口径是主因**，运行时守卫单独用无效。
- **#288–#291 分辨率链路：资产图与分镜对不上、风格锁/人物锁持续漂移（2026-12-16）**：用户反馈「资产图和实际分镜的角色/场景/道具还是不一致，质检判别风格也不一致，为什么锁一直漂移」。逐层取证后确认**不是提示词问题，是分辨率在三个环节被白白丢掉**（首帧 0.4MP、脸锁 160px 真实像素、场景锚横图裁竖条）。
  - **#288 首帧落盘不再降采样**：Qwen 首帧本来是在长边 1344（9:16 → 768×1344，约 1MP）出图，保存时却被 `resize((w,h))` 压回 `SHOT_BUCKETS` 的 **480×832（0.4MP）**，两个保存点（`shot_service` L3695/L4963）。旧注释的理由是「IPA 通道压长边 ≤832」，而 SDXL/IPAdapter 分支早已删除，这条限制对首帧已无依据。与此同时这张低清帧还会被当作下一镜的锚（接力/换锚/场景 init），**二次放大 → 漂移**。修法：`aspect.py` 新增 `FRAME_BUCKETS`（= `ASSET_BUCKETS`，约 1MP）与 `frame_dims()`，`shot_service` 新增 `_frame_res()`，首尾帧生成/落盘/纸面合成改用它；`_res()` 只留给视频与宫格（H3/Wan 的像素成本按它算，8G 卡上不动）。**出图成本为零**——生成尺寸本来就是 768×1344，只是不再压小。实测重出 s9/s18/s21/s32 全部 768×1344。
  - **#289 场景锚图按项目画幅出竖版**：场景板主视觉固定 1216×688 横图，9:16 项目里 `_scene_init_image` 只能 cover 裁中间一条竖条，左右各 2/3 的空间信息全丢——「同一个站台每镜都不一样」的一半来源。修法：`generate_scene_board` 在竖屏项目里额外出一格 `main_v`（`asset_dims(项目画幅)`，9:16 → 768×1344），`compose_scene_board(plain_src=...)` 用它当入库的纯净主视图（版面里的横版主视觉保留）。实测重出场景 12 得 768×1344 竖版站台，锚图与首帧画幅一致。
  - **#290 脸锁源从 160px 重绘到 768**：三视图是「一张 1216×832 画布上排三个人」，每格约 405px 宽，切出的头肩带再裁正方形，**脸部真实像素只有约 160×160**；旧流程把它 contain 到 620×370 存成 `face_ref`，等于拿马赛克当全片身份参考。修法：新增 `_face_closeup()`（`char_qwen_img2img` + `_board_part_prompt(part="face")`，denoise 0.42，768 见方），产出同时用于①入库的 `face_ref`（全片脸锁）②版面「面部特写」格③表情格的 img2img init。顺带修版面：这一格只占 660×380，高清源必须**等比缩进框内**再贴（首版直接 paste 768 溢出到三视图和表情条上，已改 contain）。实测苏芮的重出板：`face_ref` 400×370 → **768×768**，8 个表情仍各不相同，版面不再溢出。
  - **#291 手部特写不再吃脸锚/外形锚**（部分修好，未闭合）：s32「左手手指掐进掌心、指节泛白」连续三版都是苏芮大头照。已加三道守卫：手/指/腕类特写撤掉脸参考图（只留立绘）、不插 `_look_tokens`（发型/五官锚词会把"这个人"顶成画面主体）、正向补「手占满画面、脸出画、腕部切掉」。**仍未闭合的原因**：`image_prompt` 在**拆解阶段**就已把 `female, long dark brown hair tied in a messy low bun` 写在动作后面，运行时守卫改不动已落库的串。要彻底解决需在拆解/`rebuild-prompts` 层对「部位特写」把主体短语提到句首并去掉发型/五官锚词。
- **#287 特写镜改锚「角色定妆正脸」（用户 2026-12-16 拍板）（2026-12-16）**：P14 里 s21–s25 连续五镜退化成「小腿和靴子」、苏芮连着五镜「弯腰撑膝」，上一轮只加了提示词守卫，没动锚。
  - **换锚**：近景/特写原先用「同角色同景别、上一张 QC 过的首帧」当 init（`_near_anchor_image`）。机制上是「拿上一镜的构图，只改内容」——denoise 0.6 下构图几乎不动，于是**第一张歪的镜会被后面一路继承，错误复利**。新增 `_portrait_anchor_image()`：单人 + 近景/特写 → 取该角色的 `face_lock_path`（没有就取最新 `face_ref`），cover 裁成目标画幅当 init，denoise 0.80。锚图是「只含这一个人」的干净标准图，不带别人的错误姿势。
  - **#287b 物理守卫不该给特写下肢词**（这是「腿和靴子」的第二根因，比锚更直接）：`physics_guard.frame_tokens` 对每个有人镜都补 `anatomically consistent figure, relaxed shoulders, both feet on the ground …`，动作类是 walk 时再加 `mid-stride with one foot forward`。s21 的画面是「苏芮嘴角抽动」的特写，提示词尾巴上却挂着「脚踩地、迈步中」——模型照字面把画幅拉到脚上。改为按景别分档：特写只约束头颈肩（`HEAD_NECK`，且 walk/sit/rise/strike/turn 这些「动作尾巴」一律不补），近景约束上半身，中景/全景维持原来的全身版。
  - **#287c 定妆照的白底必须物理删掉**：只把脸图当 init，denoise 0.80 也没用——s21/s28 第一版就是「脸对了、背景全白」，正向写「脸后面是车站」也顶不动整块白色。做法是套一层廉价抠像：以四边中位色当背景色，容差内的像素换成**场景板**（`_scene_init_image` 已按画幅裁好，先模糊成景深）；再用 `MinFilter(5)` 腐蚀 2px 把那圈「人脸+白底」的抗锯齿混色推给背景，最后羽化 4px。实测「白描边」消失、背景变成夜雨站台。
  - **#287d 判定要看动作，不要看整条提示词**：第一版守卫拿 `image_prompt` 匹配手/腕词，结果每张近景都被挡——服装槽永远写着 `metal ID badge clipped to pocket` / `watch on his wrist` / `black leather ankle boots`。改为只看动作字段（`_action_blob`：subject_action/action/beat/description）。另外「有道具 + 动作没提脸」直接不接正脸锚（s24 是芯片特写，接上正脸后芯片变成帽衫抽绳上的吊坠）；中文「面部/表情/嘴角」算强脸部信号，所以 s12「被攥住手腕…面部表情从震惊转为冷峻」仍然吃正脸锚，而 s10「双手攥文件…眼神从怀疑转为惊骇」不吃。`\bface\b` 必须带词边界——裸 `face` 会命中 `surface`。
  - **实测**（P14，34 镜）：命中正脸锚 6 镜（s12 周城 / s18、s20、s21、s28、s29 苏芮）。s21/s28/s29 从「靴子特写」变成「脸部特写 + 夜雨站台背景」，同一角色跨镜是同一张脸；成片按新首帧重导，141.4s。**顺带解决**：s24 那三次「卡在 init 18% 不动」在本轮换锚后不再复现——卡死的触发条件里就包含那张腿部锚图。
- **#285 硬质卡片道具被当成"纸样张"出图（P14 s5/s10 画面里出现"条目/内容"表格）（2026-12-16）**：工牌的特写首帧里，画面**不是工牌，而是一张印着"条目 / 内容 / 道具 工牌 / 用途 identifies protago"表格的卡片**。
  - 真因不在镜头层，在资产层：`工牌` 的 subject 是 "rectangular plastic card"，命中 `is_flat_prop` 的 `card` 词，于是按"扁平纸面"出图——`prop_part_prompt` 的 hero 格写着 "the sheet is printed with Chinese text … arranged in aligned rows"，模型就把 `paper_spec` 的表格行原样排到了卡面上；接着 `_ensure_paper_slot` 又给它编了一套 `paper_spec`（表头+行），等于前后各写一遍"请在卡上画表格"。
  - 修法：新增 `style_presets.is_card_prop()`（工牌/门禁卡/工作证/身份证/通行证/银行卡/名片/驾照…，`卡纸/paper/sheet` 反例除外）与 `prop_part_prompt(card=True)` 分支——卡片走**证件版式**："product photograph of one rigid plastic badge, 85.6×54mm, rounded corners, glossy laminate, punched lanyard hole, printed photo box / name line / number line"，并要求"no table, no list rows, no annotation labels, no swatch row, no parchment"；`_ensure_paper_slot` 对卡片直接跳过 `paper_spec`。`asset_service.generate_prop_board` 把 `card` 传进 `kw`。
  - 实测：工牌重出（task #1457）后主视单图从"信息表卡片"变成**立在灰底上的塑料卡，卡面只有"工牌"二字 + 挂绳孔**，s5 重出首帧里人物手里拿的是卡而不是表格。文件特写（s10）仍是表单式——它是**真纸**，按纸类走是正确行为，只是"表头排版"很像设计稿，属于提示词可继续优化的部分。
- **#286 首帧提示词"没有主语"，特写镜被画成腿/靴（P14 s21–s25 连出 5 张只剩小腿）（2026-12-16）**：P14 首帧联系表里 s21/s25 是"两条腿站在站台上"，s23/s24 是靴子和灰色布面。
  - **#286a 真 bug（空动作）**：`_assemble_shot_prompts` 里动作来自 `_action_short(_best_action(pick_beat(trigger), 英文动作))`，当**翻译层没给出英文 action、拍点里也没有 trigger** 时这一步返回空串，整条首帧提示词只剩 `close-up, key object centered, sharp detail, night, …`——**一个主语都没有**。模型于是把承接锚（上一镜同角色同景别的图，denoise 0.6）里最显眼的局部（腿）放大成画面。修法：组装末尾加兜底——有人物但动作为空时写成 `"<角色> is in frame, upper body in view, facing the other party"`，宁可粗定位也不能无主语。
  - **#286b 特写取景守卫**：`特写/近景` + 有角色，但提示词里没有 face/eyes/mouth 任一部位词时，追加 `"framing sits on the face and shoulders, the whole head stays inside the frame, eyes and expression are the subject"`；手/手指/掌心/腿脚类特写（s22 袖口掏芯片、s32 掐掌心）用 `hands|fingers|palm|wrist|thumb|foot|feet|boots|legs|knee` 反向排除，避免把"手部特写"改成大头照。
  - 实测：`rebuild-prompts` 后 s29/s32 的动作回来了（"extreme close up on Su Rui's face with a twisted smile" / "Su Rui pinches her palm"）；重出 s2/s5/s10/s25/s29/s32 六镜通过，s21/s23/s24 仍有残余（见下）。
  - **未闭合**：s21/s22/s23/s24 仍出成腿部/地面特写。已排除提示词因素（重建后 s21 提示词是 `close-up, Su Rui's corner of mouth … curls into a cold smile …`），剩下的是**承接锚的姿势继承**：同一角色同景别锚取的是"上一张该角色的帧"，前一张若是低机位/半身，denoise 0.6 只改内容不改构图，姿势与机位就被一路带下去（苏芮连续 5 镜"弯腰撑膝"同源）。下一步要么给 `特写` 换锚（角色定妆正面图 > 上一帧），要么把这类镜的 denoise 提到 0.75 以上，属结构调整，未在本轮动。
- **#286c 单镜首帧的确定性卡死（P14 s24，task #1465/#1466 各卡在 18% 十分钟以上，取消后重试仍卡）**：两次都在 `init=同角色同景别锚，denoise 0.6` 这一阶段停住，ComfyUI `/queue` 有 running、GPU 100%、显存 7.5/8G。与 #1444（37% 崩）不同，这次是**不报错地耗在换页**。同批其它镜 1–2 分钟一张，说明触发条件与这一镜的参考图组合有关（该镜 props=金属芯片、chars=周城，锚图+道具+脸三路参考同时进出）。本轮先按"已知边界"记下，冒烟未被它阻塞（改用取消+跳过）。
- **本轮视频档实测（8G 卡）**：`vid_h3_turbo` + `h3_long_side=704` 单条 **约 22 分钟**（09:45 起，10:07 才到采样 4/4），`vid_wan21_480p` 单条 **≥15 分钟**，与 `models.yaml` 里"108s/条"的旧实测相差一个量级——原因既是显存换页（7.5/8G），也是这轮机器反复蓝屏后 ComfyUI 冷启。34 镜视频 = 6–8 小时量级，所以本轮冒烟**没有等视频跑完**：先用"首帧定格兜底"（`export_final` 里 `video_path` 缺失的镜头会走 `still_ep{eid}_s{idx}.mp4`）把整条链跑通，成片 141.4s 出片，视频批量（task #1474）在后台继续补。

- **#282 同地点两名、同物两名：资产重复的源头（2026-12-16）**：P14（项目 13 / ep1）新建后第一次拆解，一集只在一个公交站台拍，却拆出 **2 个场景候选**、**7 个道具候选**。
  - **#282a 场景**：剧本场头写成「1-1 末班公交站台」「2-1 公交站台」，`parse_script` 只合并「名字+内外景+时段**完全相同**」的相邻场，于是同一地点建了两份场景资产、出两张场景板。两张板的空间结构/景深对不上，空镜首帧各以其中一张为底图 → 成片里"同一地点两套空间"，与 P13 便利店画风断裂同源。修法：`_merge_same_place()` + `_place_key()`——剥掉**时间/天气**类修饰语（末班/深夜/凌晨/雨夜/雪夜/黄昏/破晓/清晨/白天/夜晚/午夜/雨中的）后同名且内外景时段一致就并成一场，场号/名字沿用第一条（"末班公交站台"），叙事行合并。**只剥时间词**，`旧仓库/新仓库` 这类实质限定不剥，避免把两个地点并成一场。实测：34 镜从 2 场归到 1 场。
  - **#282b 道具**：同一件东西在动作行写「半截金属芯片」、在台词/候选里写「金属芯片」，两个名字各建一份资产、各出一套设计图，同一件道具在相邻镜头里比例纹理对不上。修法：`_merge_prop_aliases()`——按「名字互为子串且短名 ≥2 字」建并查集，规范名取**引用次数多**的那个（平票取更长、信息量大），同步改写镜头 `props_json` 与候选表。互不包含的名字（「加密密钥」vs「金属芯片」）一律不猜，宁可多一件也不张冠李戴（实测 P14 只合并 1 组，`加密密钥` 按独立道具保留）。
- **#283 单件资产生成任务不会自动续跑（真 bug，流程表面"没报错"实际停摆）**：`watchdog.ps1` 的 `$RESUMABLE` 只含整集/整链级任务（full_pipeline / batch_* / export / tts / breakdown…），`asset` / `asset_board` / `shot_frame` / `shot_video` 被打断后永远停在 `interrupted`。P14 实测：9 条资产任务在同一时刻全灭（后端进程崩溃），守望把后端拉起来了却一条都没续，用户看到的是"任务列表里一堆灰色已中断"，只能人工逐条点继续。修法：把这几类幂等任务（产物文件 + DB 字段各自覆盖写）加进 `$RESUMABLE`，沿用已有的「进度回执清零 + n*3 分钟退避 + 上限 40 次」策略。实测重启守望后 `[resume] 任务 #1452 asset 第 1 次继续` 正常接上。
  - **同批实测到的崩溃真因（环境层，非代码）**：Windows 事件日志 `Application Error 05:37:55`——`python.exe` 在 **`libcrypto-3-x64.dll` 里 0xc0000005 访问违例**，进程直接消失、无 traceback；同一分钟内还记录了 BlueScreen 事件。即这台机器在高负载（H3/Qwen + 8G 显存换页）下会同时带走后端与 ComfyUI，属于长期存在的蓝屏问题（0x3B/0x7E）的延续，代码层只能靠续跑兜住。
- **#284 场景资产的"媒材锁"：正向风格锁压不住写实（2026-12-16）**：`#280c` 把风格锁提到句首后，P14 场景主图**仍然**出成 UE5 写实质感，而同一项目的角色板是干净的动漫风。
  - **关键发现（这条最重要）**：Qwen 模板的负向接的是 `ConditioningZeroOut`——**cfg 2.5 下等于完全不做负向**。所以凡是靠"加负向词"来治理画风/道具/姿态的方案（`#280a` 合成负向、`#280b` 耳机负向、`#184` 人像负向）在 **Qwen 出图通道上全部是空转**，只有正向词真的生效；负向只在 SDXL 族模板里起作用。
  - **修法**：`style_presets` 新增 `medium_pos()` / `medium_neg()`（按风格族给"媒材"锚与压制词）；`scene_part_prompt` 的 `main`/`angle2` 格在风格锁后紧跟一句媒材正锚（"2D anime background art, japanese animation background painting, cel-shaded with visible ink lineart outlines…, not a photograph, not a 3d render"）；`_board_part_negative` 给场景非 `plan` 格追加媒材负向（留给 SDXL 族与将来接真负向时用）。实测：P14 场景主图从"UE5 写实走廊"变成"偏动画背景的水彩感"/"夜色站台插画"，画风与角色板的关系从"断裂"变成"同族"，但仍未做到严格的赛璐璐线稿——**这是 Qwen-Image 对『雨夜街道+湿地反光』写实先验的剩余偏差，需要换 SDXL 动漫底模或加 LoRA 才能彻底解决**，已在冒烟报告里列为未闭合项。

- **#279d/#279e 出图链路三个真 bug（空镜画进人、参考图静默丢失、负向节点被顶掉）（2026-12-16）**：修完 #278/#279 后重跑 P13（ep11）首帧，暴露三条更底层的问题。
  - **#279d 空镜画进人**：`_gen_frame` 里 `characters` 为空的"空镜"卡（P13 s1/s18）出图仍有一个人。第一层是负向没压人（新增 `person/people/human figure/silhouette/face/shopper/crowd`）；第二层更关键——**动漫底模把 `close-up` 直接理解成"人物脸部特写"**，s18 加了负向人像词后反而出成"半张脸怼镜头"。所以空镜命中 `空镜/无人/没有人/空无一人/空场` 且名单为空时，把提示词里的 `close-up` 改写成 `tight framing on the empty shelving, shallow depth of field`。实测 s1（全景空通道+地上牛奶瓶）、s18（空货架）都干净了。
  - **#279e 参考图静默丢失（真 bug，影响所有 Qwen 编辑通道）**：`_qwen_frame` 里插参考图时 `nid = 20` 起步，**和模板里 20 号 CLIPTextEncode（负向）撞号**——LoadImage 把负向节点顶掉，于是 `ConditioningZeroOut` 收到 IMAGE，ComfyUI 直接 400（P13 s19 实测 `received_type(IMAGE) mismatch input_type(CONDITIONING)`）。改为从模板现有最大节点号往后排，并按模板真实节点号给 `ConditioningZeroOut` 接线。
  - **#279e 二修/三修**：改完节点号后 s19 换了个错——`TextEncodeQwenImageEditPlus.execute() got an unexpected keyword argument 'image_1'`：节点槽名是 `image1/image2/image3`（无下划线），代码按 `image_1` 写。更要命的是相邻的"摘掉占位槽"循环用 `if k in imgs` 判断，而 `imgs` 的键是 `image_1`，**永远不成立** → `image1..3` 被无条件全弹掉，**参考图一直静默丢失**（脸锁等于没喂）。两处一起改成用 `image{n}` 归一化后的键做比对。
- **#279f 「男人」别名回填复活（真 bug）**：`backfill_shot_characters()` 会拿**项目角色表里的名字**去 `subject_action/blocking` 里匹配回填，而项目 12 的角色表里确实还留着一条独立的「男人」资产（id 21，自带脸锁）。于是每次调 `GET /preflight`，「男人」就被写回 `characters_json`，多人镜又按 3 个人合成（P13 s21 第一版"三人并排站"）。修法：把 ep11 所有文本里的"男人"统一改写为"西装男子"，`characters_json` 归并为 `["林默","西装男"]`；文本里不再有"男人"，回填也就无处可补。

- **#278 道具幻觉真因定位：兜底匹配吃到摄影术语 + 一镜只许一件手持物（2026-12-16）**：用户看完 P12 成片说「手机被画成货架照片、多人镜三人并排站」，上一轮记的"模型能力层边界"其实是代码 bug。
  - **#278b（真 bug，两类幻觉的总开关）**：`_match_prop_names()` 是 `props_json` 为空时的兜底——它拿道具 `subject` 槽位的**全部英文词**去动作/走位文本里匹配。而 `subject` 里写着 "photograph ... encased in a simple wooden **frame**"、"film **camera** with a boxy metal **body**"，这些词在影视语言里到处都是：`centered in frame`、`camera holds the 180-degree line`、`arms clasped across chest **body** leans`、`exits slowly **from** right side`。于是**每一句带 frame 的镜头都被注进「泛黄照片」**（s6–s16 的手机镜全中，模型就把手里那张纸画成了货架照片），**每一句带 body/from/camera 的镜头都被注进「老式照相机」**（s17–s25 凭空出相机、s21 三个人并排站的直接来源）。判据实测：空 props 的 11 镜里 11 镜都有误命中，命中词全部是 `frame / from / body / camera`。
  - **#278b 修法**：新增 `_PROP_CRAFT`（frame/camera/shot/angle/body/from/focus/lens/shadow/surface/texture/background…共 30 个摄影与形体词整词剔除）与 `_prop_head_nouns()`——只取 `subject` **本体短语**的尾部名词做指纹（"a rectangular vintage photograph encased in…" → `photograph`；"a bulky vintage film camera with…" → `camera` 但 camera 已被 CRAFT 剔除，靠中文名回填）。修后同一批 11 镜误命中 **0**，s1/s12/s17/s18/s19/s20–s25 的提示词里不再出现 photograph / film camera token。
  - **#278a（补漏）**：`_prop_hit_strict()` 原来只做"道具名整体命中"，`泛黄照片` 在动作句里永远写成"照片"，于是 s2–s4「手指伸向照片」这三镜 `props_json` 一直是 `[]`（照片凭空进画面）。新增 `_zh_core()` 最多剥两层形容词前缀（泛黄/过期/老式/染血…约 40 个）保留 ≥2 字本体，`_prop_hit_strict` 加本体兜底命中。P12 实测 s2/s3/s4 补上 `泛黄照片`，s1 因只在 `state` 里提"照片显现"、画面是牛奶瓶特写，人工排除不补。
  - **#278c 一镜只许一件手持物**：`_separate_handheld_props()`——一镜 ≥2 件手持道具就只留 focus，其余从 `props` 移除并在 `blocking` 写明"XX放在货架上（不在手里，也不在画面中心）"；上一镜手持纸类、本镜换手机或空手时，追加"上一镜手里的照片已放下（本镜不在手里）"，避免 i2v 照着首帧继续把那张纸举一路（P12 s5 命中）。判定用 `_held_in_shot()`：有手部动词邻域算在手里；没有手部动词时（"手机屏幕突然亮起"），只要本体词邻域里没有货架/柜台/地上这类平面词也算在手里。两处追加都做了**幂等**（重复跑不叠句子，实测第二遍 `changed=[]`）。
- **#279 重互动多人镜拆成「发起 + 结果」两镜（2026-12-16）**：`_split_heavy_interaction_shots()`——`len(set(characters))>=2` + 命中重互动词（包围/抱住/扑/掐/扭打/抓住/拽/推倒/扇/拉进/张开双臂/一把/锁喉/按在/压在/撞进/同时）+ `duration<=4.5` 就按逗号把动作切成两段：A 保留起势（"男人突然张开双臂"）、B 接结果（"瞬间将林默完全包围在货架通道中央"，含包围/笼罩/围住/合围时取全景否则近景），时长各半、`needs_end_frame=False`、`transition_in=承接`，然后整体重排 idx。
  - **两次踩坑**：① B 镜 `dict(sh)` 把持久化句柄 `_row` 一起复制过去，落库时 A/B 写成同一行、25 镜变 24 镜且 idx 断在 21——改为拆出时清掉所有 `_row*` 键；② B 镜原样继承 A 的 `blocking`（写的是"已被包围"的终态），A 的构图词又把终态写进起手帧——改为 B 追加"承接上一镜的姿态与站位，不再重新走位"，A 追加"本镜为起势，两人尚未贴身合围"；B 的 `characters` 也不再按"名字是否出现在尾段"裁（尾段常写称谓"男人"而不是"西装男"），保留全部在场角色。
  - **P12 ep11 实测**：24 镜 → 25 镜，s21 = 全景 2s「男人突然张开双臂」、s22 = 全景 2s「瞬间将林默完全包围在货架通道中央」，后续 idx 顺延；`rebuild-prompts` 25 镜秒级重算。
  - **另修一条脏数据**：s17 `characters_json` 是 `["林默","西装男","男人"]`（同一人的两个称谓，#272 上线前的旧数据），首帧按 3 个角色合成 → 三人并排站。归并成 `["林默","西装男"]` 后 s17/s19/s20/s21/s22 全部只按两人出图。

- **P12 冒烟全链路跑通 + #277 特效产物完整性校验（2026-12-15～16）**：从空项目到成片，剧本→拆解→资产板→首帧 24/24→视频 24/24→配音 6 句→成片 98.6s→EDL 渲染→BGM 自动剪辑→四轨导出，全链路跑完。中途抓到一个会**废掉整集成片**的真 bug。
  - **#277（真 bug）**：`fx_engine.composite_video()` 写 `_lc.mp4` 后不校验产物。P12 s3 的 ffmpeg 收尾阶段写残（2.5MB 但**没有 moov atom**，ffprobe 报 `Invalid data found`），而 `subprocess.run` 的 rc 是 0，残片被写回镜头卡 `video_path`；成片拼接走到这一镜直接 `rc=3199971767 / moov atom not found`，整条 `export-final` 失败（一镜坏片废一集）。修法：编码后用 `_probe_fps()` 复验 dst，尺寸 <4KB 或读不出 fps 就删掉残片并 `raise`，让这一镜退回原片。s3 已从原片重编 `_lc`（106 帧）修复。
  - **实测数据**：`h3_long_side=704` 后单条 H3 Turbo 双帧 **2–3.5 分钟**（21 镜连跑 75 分钟；s22 因显存换页拖到 8 分钟），比 960 时的 15–40 分钟快一个量级；成片 544×960 / 24fps / 98.738s / 22.7MB；BGM 用「压抑低鸣阴暗电影级音效」（58s）按 4 小节循环铺满，接缝落在 56.0s（xfade 0.08），场景边界最大吸附误差 1390ms（置信度 0.24，`beat_ok=false`，界面如实标了）；四轨导出 98.738s，台词领先环境音 **最差 10.9dB、buried=0**；音效轨为空（本集没配贴片音效），报告里标 `silent=true` 而不是伪造。
  - **已知边界**：#275 的屏幕类道具词表没解决「手机画成照片」（s6–s16 仍举着一张货架照片），也解决不了 s21 那种「三人并排站、姿势僵硬」的多人镜——这两类属于模型能力层，不是提示词能兜住的。

- **P12 冒烟：#275 屏幕类道具形态守卫 + #276 settings 数值档位可写（2026-12-15）**
  - **#275（未奏效，如实记录）**：s7/s9/s10 首帧把「手机」画成一张举着的货架**照片**（同形制贯穿 s6–s16），s14 相机也没入画。`shot_service.apply_boost` 的 `prop_boost` 分支对屏幕类道具（手机/电话/平板/屏幕/监视器/显示器）加正向「thin flat handheld smartphone with a glowing vertical screen, no printed picture on it」+ 负向「framed photograph / paper print / printed photo / poster / picture frame / clipboard / tablet computer / book cover / mirror / photo inside screen / collage」。重出 s7/s9/s10（task 1405–1407，90–100s/张）**仍判 fail**，说明根因不在词表：怀疑点在 0.93 denoise 的「场景弱锚」init（弱锚把货架结构留在画面上，模型就把手里那张纸画成货架图）与道具 IPA 参考图被当成屏幕内容绘制。未继续投入调参，记为已知边界。
  - **#276（真 bug，已修）**：`PUT /api/settings` 想把 `models.h3_long_side` 从 960 降到 704 时被 400 挡回「必须是档位名字符串 / models.yaml 里没有这个档」——校验循环把所有 `models.*` 的值都当档位名去 registry 查。新增 `_NUM_MODEL_KEYS`（`h3_long_side / ltx_long_side / ltx_short_shot_max / video_stall_minutes / video_shift`）白名单，这些键只校验「正数」，不再查档位名。**实测收益**：704 写入生效后，H3 Turbo 双帧单条视频从 **15–40 分钟降到约 2 分钟**（s2 实测 110 秒，含尾帧）；此前 24 镜全量跑不完导致 task 1408 被取消。

- **P12 冒烟：#272 角色同指归并（LLM 判称谓）+ #273 角色国家形象统一 + #274 QC 误杀收口（2026-12-15）**
  - **#272**：`_merge_character_aliases` 只认"短名是长名后缀"（能并「隐形乘客→乘客」），P12 撞到反例——同一个人先写成「男人」、后写成「西装男」，两名字互不包含，于是被建成两个角色资产、各出一张脸。新增 `_merge_character_aliases_llm()`，在拆解 `update_progress 0.935` 处调用：把每个候选名的**最多 3 条镜头用法**（含"同镜人物"名单）交给本地 LLM 判同指，只接受"别名与规范名都在候选/已知角色里"的映射，解链防环后改写 `characters` 并合并候选描述。**4B 实测**：只给一条用法时它答 `{"same":[]}`，给三条 + 明确两条判据（同场景相邻镜/同镜同框则不许并）后正确输出「男人→西装男」；规范名挑信息量大的那个（generic 角色词不当名字）。任何异常（超时/JSON 不合法/映射成环）都原样返回，不阻断拆解。
  - **#273**：`prefill_candidates_batch` 逐实体填槽，LLM 会各填各的国家形象（P12 同剧 林默=chinese、西装男=japanese，同一场戏一半像中国人一半像日本人）。新增 `_harmonize_ethnicity()`：同批角色按多数票统一，剧本明写外国身份（财阀/印度程序员）保留原值。
  - **#274**：首帧质检两处误杀。① 头身比：2B 视觉模型不会老实填 `-1`，特写帧给瞎估的 `body_h`（P12 s1/s2 判 2.4/2.0 头身），把正确的裁切帧判死并触发换种子重跑白烧显卡——现在**近景/特写一律不判头身比**，中景以上还要求 `body_h ≥ 0.45` 才信。② 多余物：镜头卡正文点到的东西不算多余（P12 s1 动作就是"牛奶瓶滑落"，`props` 为空却被判"多出倒牛奶瓶"），现在 `subject_action/blocking/composition/state/sfx` 里出现过的词直接放过。

- **台词整轨 +2dB 软限幅（#271，2026-12-15）**：用户拍板采用「台词 bank 加 +2dB 软限幅」，替掉此前 64.31s「谁动我的票？」只领先环境音 5.5dB（<6dB 判据、界面亮 1/8 告警）的边界。
  - **实现**：`edit_render._soft_limit(bank)` —— 整轨先 ×10^(2/20)，再把 **−3dBFS 拐点以上**按 `knee + span·tanh((x−knee)/span)` 软膝压到 **−1dBFS 天花板**，最后按原符号还原。拐点以下**逐样本线性**，所以只吃峰值那几个 dB、RMS 基本原样，不会削出方波也不会压小音量。`voice_bank()` 末尾统一套用，渲染器与分轨导出吃同一条 bank，两边电平永远一致。
  - **为什么不逐句加**：`_voice_gain()` 已经按说话帧把每句归一到 −19dBFS、峰值顶到 −1.5dBFS；逐句再加 2dB 会让峰值集体越界、只能靠硬 clip。整轨软限幅是「先抬后收」，峰值被 tanh 收进天花板内，听感上是"人声更靠前"而不是"更响更破"。
  - **实测（0.55 / −8dB 档）**：分轨对账 `buried=0`、`worst_delta` 从 **5.5dB → 7.5dB**，8 句领先量 7.5 / 8.2 / 8.3 / 8.9 / 16.2 / 18.9 / 19.4 / 22.9dB；台词轨峰值 −5.1dBFS（未被削顶）；重渲成片 task 1389 **21 秒**完成，90.686s，四条分轨相加 vs 成片音轨 **相关 0.9997、差 RMS −53.6dB**。

- **临时脚本清理（#271，2026-12-15）**：仓库根目录与 `backend/` 下 **820 个 `_` 前缀调试脚本/中间产物**（`_t_*.py`、`_q_*.py`、`_chk_*.py`、`_regen*.py`、`_probe_res/`、多份 66MB `_t_*.glb`、录音/截图等）全部清掉，`.gitignore` 补两条规则（`/_*`、`/backend/_*`），以后这类文件不会再出现在 `git status` 里。
  - **刻意保留**：`_watchdog.log` / `_watchdog.lock` / `_watchdog_state.json`（看门狗正在写）、`backend/_backend_starting.lock`（后端启动锁）、`backend/_server.out.log`（当前运行日志）、`backend/app/*.bak_white`（源码备份）、`backend/checkpoints/`、`backups/`（数据目录）。
  - **保留的 26 个已入库验证脚本**（`backend/_test_*.py` / `_*_selftest.py`）：它们在 CHANGELOG 各条里被当作验证入口引用，删掉会让历史记录失去可复现的落点；不属于"临时产物"，故未动。

- **全程序自查 + 全界面截图 + 文档补齐（#270，2026-12-15）**：用户要求「检查全部程序，截图每个界面，上传 GitHub 并更新 Readme」。自查全绿，抓到一个**从来没生效过**的真 bug。
  - **自查口径**：`python -m compileall app` 退出码 0；`app` 与 `app.services` 共 66 个模块逐个 import 成功；`npm run build` 通过（33 modules / 1.60s，dist 1.04MB js + 51.7KB css）；后端 156 条路由 vs 前端 22 处 `/api` 字面量对账，未匹配 0；9 个核心 GET + 分轨 Range 下载（`206 bytes 0-1023/15997124`）全通。
  - **pyflakes 抓到的真 bug**：`shot_service.py` 的 QC 分支（约 L5722）引用 `blender_previz`，而那个 `from . import blender_previz` 只写在 `generate_previz3d` 函数体内，于是 `NameError` 被外层 `except` 吞成一行「[qc] 比例回退失败」——也就是说「道具比例失真 → 缩体块重渲 previz」这条定点修复**一直静默失效**。修法：在该分支就地 import。修后 `undefined name` 复查为空，已重启 8766 生效。
  - **截图**：内置浏览器逐页点左栏导航，1680×1050 实拍 10 张 → `docs/screenshots/p20/p20_01_projects.png` … `p20_10_radar.png` + `p20_settings_1_models.png` … `p20_settings_7_voice.png`（画布页为「铺满素材」后 54 节点 / 116 连线状态，拍完已清空复原）。
  - **文档**：README 新增「七、剪辑与成片（分镜=粗剪 → 时间线成片）」「最新实测（#264–#269）」「全界面一览」三节，并把 EDL 时间线补进用途流程图与 tags。

- **环境音默认档回调（#269b，2026-12-15）**：用户回「把 duck_db 从 12 回调到 8、ambient.volume 从 0.45 回调到 0.55」。
  - 三处默认值同步改（`edit_render._plan_and_mix`、`edit_tracks.export_tracks`、`voice_service.export_final`），并把 `ambient: {volume: 0.55, duck_db: 8, enabled: true}` 显式写进 ep9 的 `audio_mix.json`（此前这一档只靠代码默认值，配置里没有）。
  - 重渲重导实测：8 句全部领先环境音 5.5–20.9dB，**7 句 ≥6.2dB，仅 64.31s「谁动我的票？」落在 5.5dB**（短句 + 该镜底噪 −27.5dB 是全片最响），界面如实亮「台词有 1/8 句被环境音盖住（最差 5.5dB）」。四条分轨相加 vs 成片音轨相关 0.9998、差 RMS −54.7dB。
  - 两个候选修法（台词 bank 加 +2dB 软限幅 / `duck_db` 回调到 10）**待用户拍板**，未擅自改。

- **修「台词被环境音压过」+「台词超镜被硬切」（#269，2026-12-15）**：用户看完第 3 轮验收说「现在修」——8 句台词 4 句被环境音盖住（最差 −5.3dB），两句因比镜头长被硬切。
  - **增益归一**：`_voice_gain()` 按 20ms 帧只统计说话帧（能量 >15% 最大帧）的 RMS，每条归一到 −19dBFS、峰值不越 −1.5dBFS、限幅 ±12dB，按 mtime 缓存（不重复解码）。
  - **落点与语速**：`line_plan()` 提成公开函数，渲染器与分轨导出共用同一份 plan——0.15s 起播、行间 0.35s、越镜尾贴镜尾；超镜台词先 `atempo` 最多 1.35× 塞进镜内，塞不下才标 `truncated`。
  - **最关键的坑：`adelay` + `amix` 在这台机器的 ffmpeg 上偶发死锁**。同一条 8 输入命令有时 0.2 秒返回、有时永不返回；`-nostdin` 无效，中文文件名、文件占用、独占打开都排除了（同目录写 `zz_ascii.wav` / `测试.wav` 都是 0.5s 成功）。最终方案：**ffmpeg 只处理单文件（`volume` + `atempo`）**，落点改由 **numpy 按样本数**铺（`_decode_stereo` / `voice_bank` / `write_wav` / `srt_rows_for`），再写一条 16bit WAV 给渲染与分轨共用。顺带避掉：`adelay`→`atempo` 顺序会让位置全错；`atempo`→`adelay` 外加末尾 `asetpts=PTS-STARTPTS` 会丢掉延迟；`asetpts=PTS-STARTPTS+start/TB` 单链有效但被 `amix` 忽略。环境音 m4a 带 PTS 断点，任何按时间戳的 `atrim`/`-t` 都会多出 0.1–0.2s，只能样本级截断。
  - **实测（0.45/−12dB 档）**：8 句全部领先 11.2–26.6dB、`truncated=[]`；分轨 3.3s 出齐 4 条 90.686s / 15,997,124 字节。

- **第 3 轮：四条分轨导出（#268，2026-12-15）**：`edit_tracks.export_tracks(pid, eid, db)` 出 台词 / BGM / 音效 / 环境音四条 16bit WAV（同长同采样率）+ `track_report.json`（逐句领先量、`truncated_lines`、削顶）；`_fix_len` 做样本级对齐并用峰值/RMS 复核，`_balance` 台词按说话帧、环境音整窗统计，判据 <6dB 即报警并在界面亮出。接口 `POST /api/episodes/{eid}/tracks/export` / `GET /track-file?name=voice`（支持 Range）。

- **第 2 轮：BGM 自动剪辑引擎（#267，2026-12-15）**：`edit_bgm.py` 自相关估 BPM（ep9 实测 99.9）→ 按场景边界与台词入口找锚点吸附（最大偏差 110ms）→ 循环铺满全片 → 台词处自动闪避（duck）。曲源只走本地音效库，零云端。接口 `GET/POST /api/episodes/{eid}/bgm`，剪辑页 BGM 卡展示 BPM / 锚点数 / 偏差。

- **第 0/1 轮：EDL + 两遍渲染 + 剪辑时间线 UI（#264，2026-12-15）**：`edit_edl.py` 成为剪辑唯一事实来源（每镜入点/出点/整速/叠化/台词），渲染器按 EDL 先算总时长与 xfade 链、再真编（`h264_nvenc` 硬编 + SRT 烧录）；剪辑页给时间轴（宽∝时长、紫标=变速/叠化）、单镜入出点滑块、0.5×–2× 变速、叠化 0–1s、前移/后移/删除，改动只写 EDL 不动源视频。ep9 实测：EDL 计划 91.044s，成片 90.686s（差 0.36s 来自叠化补偿）。

- **新项目冒烟 P11：修「场景/道具自动派生资产图全失败」+ 进程守夜（#238，2026-12-13）**：用户要求「从头新建一个项目跑一遍冒烟测试，最终拿到成片；显存爆了就重启后自动登录继续」。新建 `冒烟测试-P11`（ep9「末班地铁与未完成的票根」，23 镜）跑到确认候选这步，**8 个资产任务里 5 个角色成、3 个场景/道具全红**。
  - **现象**：`#1269 scene #9 / #1270 prop #16 / #1271 prop #17` 全部 `failed`，报「scene #9 连名字都没有，无法补槽位出设计板」；但库里 `scenes.id=9 name=末班地铁车厢`、`props.id=16 name=车票` 明明有名字。
  - **真因**：`confirm-candidates` 派发资产任务时（`api.py` 约 L1601）只塞了 `base_prompt`，**没带 `slots` / `entity_name` / `description`**。而场景/道具设计图早已改成「分格出图 + 程序拼版」，`generate_asset` 要靠 `slots.space` / `slots.subject` 拼每一格；空槽位时它会用 `entity_name` + `description` 补一份最小槽位——这两个字段也没传，于是补出来仍是空，兜底报「连名字都没有」。角色之所以没事，是角色通道自己从 `_character_task_params` 里带了名字。
  - **改法**：任务参数补齐 `slots`（从 `entity.prompt_json` 反序列化）、`entity_name`、`description`、`design_sheet=True`；道具额外补 `prop_slots` 与 `surface_text`（带字纸面的内容照旧由 `text_prop.surface_text` 定死）。与 `/regenerate` 通道（约 L2490）统一成同一份参数契约。
  - **验证**：重启后端后走 `/regenerate` 重派三条任务 → `#1272 scene_board 4/4` 完成（主视角 / 第二视角 / 平面布局 / 材质与光影 + 中文信息栏 + 色卡）、`#1273 prop16 main/ortho/detail` 完成（正面内容参照「47 路·夜班 11月30日 23:47」、背面「乘车须知」同屏，正反面不重复）、`#1274 prop17` 完成。
  - **进程守夜 `watchdog.ps1`（新增）**：这台机器 8 小时内 3 次 Kernel-Power 41 + WER 1001 蓝屏重启（0x3B / 0x7E / 0x20001，约 02:09 / 02:38 / 03:26），重启后后端和 ComfyUI 一起消失。脚本每 45 秒探 `8766/api/projects` 与 `8188/system_stats`，掉线就按固定命令拉起（后端用 `.venv`、ComfyUI 用嵌套 `.venv`），两边都健康且队列空闲时扫描 `interrupted` 任务按「第 n 次退避 n×3 分钟、最多 8 次」自动 `retry`。日志 `_watchdog.log`。已放进「启动」文件夹（`DramaStudio-Watchdog.lnk`）；`schtasks /RU SYSTEM /SC ONSTART` 因当前账户不是管理员被拒，**开机免登录自恢复还差管理员权限/自动登录口令**。

- **重链断点续跑 + 关掉 ComfyUI 桌面版自动更新（#237，2026-12-13）**：一天内同一个 42 镜重链被打断三次，每次「继续」都从 s1 重来——前面几镜的采样白做，用户要求「从断点镜头继续」。
  - **断点为什么会丢**：`rechain_from` 只在内存里推进 `prev`，`from_idx` 一直是最初的值。进程被 OOM / 看门狗超时 / 服务重启杀掉时不会走收尾，参数没落库 → 重试只能按老的 `from_idx` 从头来。
  - **改法**：新增 `_mark_resume(db, t, params, idx)`，**每镜开跑前**把 `resume_idx` 写进 `tasks.params_json`；`POST /tasks/{tid}/retry` 遇到 `type == rechain_from` 且有 `resume_idx` 时把它提升为 `from_idx`（`api.py` retry 分支），于是「继续」直接从断在的那一镜起跑。全链跑通后清掉 `resume_idx`，避免以后点「继续」莫名从中间起。
  - **锚点保护**：续跑起点前一镜若没有可用视频/尾帧（`_has_chainable_src`），自动退化成从 s1 链，宁可多做几镜也不对着空锚点报错。
  - **文案**：`main.py` 的僵尸任务收尸对重链改说「服务重启导致中断，点「继续」将从 sN 续跑」。
  - **验证（不烧 GPU 的探针）**：造一条 `rechain_from` + `from_idx=1, resume_idx=22` 的 interrupted 任务（ep8 空集），点 retry 后 `params_json` 变成 `from_idx=22`，并立刻以「第 21 镜已是最后一镜」收尾——证明续跑确实从断点起算；随后 cancel + 删行清理。
  - **关自动更新**：这次中断的根因是 ComfyUI Desktop 在渲染中自动更新（装 `comfy-agent 0.2.0` / `comfy-agent-node 22.23.2`，日志 `Prepared 2 packages in 32m 12s`），更新后 `standalone-env` 里 **torch 被清掉**，8188 直接退出（`ModuleNotFoundError: No module named 'torch'`）。处理：① `Comfy Desktop\settings.json` 加 `"autoUpdate": false`、删 `autoLaunchOnStartup` 与三条 `pending*Update*`（已备份 `.bak-时间戳`）；② 新增 `start_comfy.ps1`，直接用 ComfyUI 自带的 `ComfyUI\.venv`（torch 在里面）启动，参数与桌面版一致（`--enable-manager` / `extra_paths.yaml` / `--user-directory`），桌面版更新碰不到这个 venv；③ 顺手用阿里云镜像补装了被清掉的 torch：`torch==2.12.1+cu130 / torchvision==0.27.1+cu130 / torchaudio==2.11.0+cu130`（1.8GB，2 分 14 秒），验证 `cuda True / RTX 4070 Laptop`。
  - **实测**：重链已重启并越过首帧（`视频 s1（3/42）· vid_h3_turbo 推理中`，ComfyUI 队列 running=1），`params_json` 里 `resume_idx=1` 随进度推进。

- **后端进程级崩溃修复：解释器 fatal + 基座 Python 解耦（#236，2026-12-13）**：前端表现为「程序断了」，实际是后端进程整体消失（8766 无监听），ComfyUI 8188 仍在线。
  - **取证**：`_server.err.log` 头部为 `Fatal Python error: _PyEval_EvalFrameDefault: Executing a cache`，当前线程停在 `yaml/reader.py:102 forward`，调用链 `GET /api/system → vram.registry() → yaml.safe_load`。这是解释器层致命错误（不是可捕获异常），进程直接退出；发生时正在跑 42 镜重链任务 #1260 的 s1 采样，任务被置为 `interrupted`（提示「服务重启导致中断，点继续按原参数重跑」），ComfyUI 队列随之清空。
  - **诱因**：`registry()` 原来每次调用都现读现解析 `models.yaml`，而 `/api/system` 是前端每 2 秒轮询的接口——把一个纯文本解析压到了每秒多次的高频路径上。
  - **修 1 · 按 mtime 缓存**：`vram.registry()` 改为 `_registry_cached(mtime)`（lru_cache）+ `_LAST_GOOD` 兜底；yaml 被写坏、文件读不到、解析异常一律退回上次成功结果，返回 `{"models":{}, "defaults":{}}` 而不是抛。
  - **修 2 · 接口兜底**：`/api/system` 外层 try/except，注册表问题不再让这个轮询接口 500。
  - **修 3 · 基座解耦（根因治理）**：venv 的 `home` 原本指向 Doubao 沙箱运行时 `sandbox_runtime\bases\fa694f517e...\python`，该目录会被客户端更新/回收，等于把生产环境挂在随时会变的路径上。已把基座复制到 `D:\WFMJ\runtime\python313`（1441 文件 / 47.9MB），`backend\.venv\pyvenv.cfg` 的 `home`/`executable` 改指该副本；`start.ps1` 仍走 `.venv\Scripts\python.exe`，无需改动。验证：`sys.base_prefix` = `D:\WFMJ\runtime\python313`，fastapi/uvicorn/yaml/sqlalchemy/httpx/PIL/numpy 全部可导入。
  - **复测**：重启后 `/api/system` 连打 40 次 + 60 次均 0 失败，工作集 120.7MB、err.log 零增量；`/api/episodes/7/shots` 返回 21 镜，页面正常，GPU 1.18/8GB、任务队列空闲。

- **一键超分：把「成片清晰度」做成低摩擦入口（#235，2026-12-12）**：用户确认「资产图改 8K 对分镜一致性零收益」（同 seed 逐像素 diff=0）后，把 8K 的诉求改成产品功能——「如果目标是成片清晰度，可单独做成片超分」，用户回「做个一键超分」。
  - **仓库里早有超分，但只在版本弹窗里对 AssetImage 可用**（`POST /api/upscale-image` + `workflows/upscale_image.json`）；镜头首帧没有入口，而且首帧并不必然有 AssetImage 记录。新增按**镜头**维度的两条路径：`POST /api/upscale-shot`（单镜，`{shot_id, which, scale, model}`）与 `POST /api/episodes/{eid}/upscale-shots`（整集），分别落到 `upscale_shot_frame` / `upscale_episode_frames`。
  - **只走 ESRGAN 像素放大，不走扩散**：`_pixel_upscale_to` 复用 `LoadImage → UpscaleModelLoader → ImageUpscaleWithModel → SaveImage` 四节点，产物写同目录 `<原名>_x{scale}.png`，并把 `shots.first_frame_path` **直接指到高清版**（后续视频/质检/接力自动用高清帧，不加开关），同时登记一条 `kind=shot_first` 的 AssetImage 保留历史（meta 带 `upscaled_from_path`/`upscale_model`/`shot_id`）。历史教训：面部精修 denoise 0.55 都拉不回身份，超分一旦重绘就会改五官与道具。
  - **倍数改自动**：`_auto_scale(w,h)` = 4x 若 `max*4 ≤ 4096` 否则 2x（`UPSCALE_MAX_SIDE`）。首帧落盘实际只有 480×832，2x 到 960×1664 偏软，4x 到 1920×3328 才有意义；`scale=0` 即 auto，显式传 2/4 仍可覆盖。幂等靠 `_already_upscaled()`（文件名含 `_x2/_x4/_up2x/_up4x` 即跳过），整集可反复点。
  - **前端两个入口**：镜头卡 ops 行在「🔍 质检」后加 **`⚡ 超分`**（`upscaleFrame(s, 0)`，2 秒轮询，完成提示带产物尺寸与模型名并 `load()` 刷新）；批量条「批量补缺」里加 **`⚡ 超分本集`**（`upscaleAll()`，3 秒轮询，完成文案「N 镜（跳过 S，失败 F）」）。
  - **实测**：单镜 shot 89 → task 1258 done，`p10_s1_first_00003__x4.png` 1920×3328 / 5.4MB / 4x-ESRGAN；整集 → task 1259 done，`upscaled=3 / skipped=18 / failed=0`（现有 4 个首帧镜里 s1 已单超跳过）；s2/s3/s4 产物 5.1–5.4MB，尺寸同。UI 截图 `docs/screenshots/235_upscale_ui.png`（批量条 + 镜头卡按钮 + 底部「超分完成：3 镜（跳过 18，失败 0）」同屏）；100% 局部对比 `docs/screenshots/234_upscale_cmp.png`（左 Lanczos 2x / 右 ESRGAN 4x）线条、睫毛、发丝明显更锐。
  - **踩坑**：① 首次实跑 task 1257 报 `interrupted / All connection attempts failed`——不是代码 bug，是当时 ComfyUI（8188）正在重启，等它恢复后 `POST /api/tasks/1257/retry` 即 done；以后跑超分前先探 `/system_stats`。② PowerShell 双引号内联脚本处理含 `${episodeId}` 的 JSX 会被 PS 插值，批量 replace 静默失效——改用 Edit 逐处精确替换。③ 改后端代码必须重启 8766，模块级模型常量会被进程缓存。

- **同脸锚：从"看图读五官"到"带性别年龄的身份句"（#234，2026-12-12）**：用户第二次投诉「角色资产图和分镜的人物还是一点都不像」。查下来不是参考图错了（喂进去的确实是 `p10_portrait11_face`），而是**提示词里没有任何"这张脸长什么样"的具体形状词**——`face` 槽只有 "oval face, pale skin, small mole under left eye"，一个眼睛都没有，Qwen 只能按动漫底模先验画一张通用脸；加上 Qwen-Image 通道没有 IPAdapter，参考图只是弱条件，单靠它压不住。
  - **A/B 实测**（同 shot 89、同 seed 12345、同 refs `[face_ref, board_front]`）：A 原提示词＝细长怒目、尖下巴；B 手写身份句（"the same woman as image_1 and image_2, identical face…, large round eyes, thick upper lashes, blunt straight bangs, soft oval face"）＝**明显贴回资产板**；C 用槽位自动拼＝眼睛变大但下巴仍尖。结论：**文字形状词是主杠杆，参考图只在有文字指向时才生效**；而"round / soft / blunt"这类形容词槽位里根本没有。
  - **改法**：新增 `_vl_face_visual(path)`——让本地 `qwen3-vl:2b` 看**脸锁图**，用 `format=json` 要 6 个字段（eye/iris/brow/bangs/face/mouth），按 `"key": "value"` 正则抠（这个 2b 模型即使 `think=false` 也会把推理写进 content，还会因 `done_reason=length` 把 JSON 截成半句，所以 content 优先、thinking 兜底、失败再发一次），结果写入 `characters.prompt_json["face_visual"]` 缓存。
  - **身份句注入**（仅在有脸锁、且不是全景/无脸特写时）：单人 `the same 24-year-old chinese woman as image_1 and image_2, same face and same hair, …`；双人 `person 1 is the 24-year-old chinese woman in image_1, same face and same hair, …`，并在最前面加 `two distinct people, a woman and a man`。性别/年龄/国籍取自 `identity` + `ethnicity` 槽。
  - **踩到的两个坑（都已修）**：① 双人镜原来只写 "identical face"，**林晚被画成男的**（`p10_s3_first_00005_.png` 两个男的、脸还几乎一样）——男性先验在两人镜里占上风，身份句必须带性别；② 逐条 `insert(0)` 让后处理的角色跑到最前、先处理的角色被 `max_chars` 整段截掉，改成按 person 序号排好后统一前置，截断也改为**退到最后一个完整逗号短语**（原来会切出 "straight black bob c" 这种半截词）。
  - **预算**：`max_chars` 150 → 700（Qwen2.5-VL 文本编码器，非 77 token CLIP）；双人镜不再重复取 `face` 槽（五官已由 VL 描述覆盖），省下的额度留给第二个人的头发/衣服——否则老陈的"灰白乱发"整段进不了提示词，四十岁的人画成二十几岁。
  - **实测**：s1（task 1253，特写）`p10_s1_first_00003_.png`＝大圆眼、齐刘海、软鹅蛋脸、左眼下小痣，QC 七项 100；s3（task 1256，双人近景）`p10_s3_first_00007_.png`＝林晚女性侧站（风衣/铅笔裙/短靴与资产一致）、老陈右侧就座（白衬衫/黑裤），QC 100。跨景别回归：全景 s20 仍只注入 clothing（72 字）、空镜 s13/s21 返回空串、无脸特写不注入五官锚。

- **手持动作通用化：从"只会拿纸"到"任何手持物都贴在手心"（#233，2026-12-12）**：用户指出「增加手拿物品的动作而不是拿纸的动作，不是所有的分镜都会有纸张」——杯、手机、伞、包同样是手持物，用设计板站姿渲出来体块就悬在身前，扩散模型照实画成浮空物。
  - **姿态按体量分三档**（后端 `POSE_PRESETS` 与前端 `MPFB_POSE_PRESETS` 逐字一致）：纸＝`hold`（两手胸前）；杯/手机＝`hold_one`／`hold_one_l`（单臂抬胸前，小臂 70°、手略内旋）；伞/包＝`carry`／`carry_l`（手垂体侧、略前送）。`_hand_pose(kind, x)` 按"物体在画面哪一侧"选左右镜像档；`build_params` 里姿态由**最主要的那个手持物**决定，不再写死 paper。前端补 `POSE_LABELS`：「📄 双手端纸 / ☕ 单手持物 / 👜 提物」。
  - **顺带修掉一个误判**：`held` 原来只按"没放在桌面/地面"推，于是 `手机在左侧前景`（shot 105）这种**前景陈设**也会被塞进手里。现在要么 blocking 里有持物词（拿着/端着/握着/拎着…），要么是纸；`_SURFACE_WORDS` 补了 `前景/置于/放在/摆在/立在/挂在墙上` 一类"摆放"口径。修完复验：shot 89（杯子在画面中央偏下）、104、105（手机前景）、109（背包置于身前）全部保持非手持、pose 不动；shot 92 的纸仍是 `hold`。
  - **体块从"常量估值"改成"贴骨架"**：手写常量（杯 z=1.20）跟姿势对不上——`hold_one` 抬起的那只手实际在 z≈1.32、离身 0.1m，杯子直接埋进小臂袖子里（试渲 `_t_holdcup.png` 只见胳膊不见杯）。改法：`_props()` 给每件手持物带 `hand: "R"/"L"`，Blender 端 `_SCRIPT_PROPS` 用 `hand.R/L`（回退 `wrist.*`/`forearm.*`）的 **pose bone 尾端世界坐标**放物体：小件托在手心前 5.5cm、上 3cm；提物再往外 14cm、前 10cm（只前推 6cm 会整根埋进外套，实测"伞不见了"）。道具特写镜的瞄准点与相机高度也跟到贴手后的真实位置。
  - **实测**：`_t_holdcup6.png`（中景、右手端杯）杯体正落在抬起的手心里，不在袖内、不悬空；`_t_plate.png`（手机特写、`prop_focus`）机身贴在指前、手指从上方压住上沿；`_t_carry2.png`（拎伞）伞杆从手心垂下（细杆与车厢扶手杆同灰，容易看混，属可接受）；`_t_regress_s4b.png` 与采用的 `p10_s4_previz_00014_.png` **逐像素 diff = 0**，纸镜零回归。真实接口复跑 shot 105（task 1252）`held=false / pose=sheet`，45 秒 done。
  - **坑记**：① 手感能不能对上，取决于"物体放在手骨尾端"这件事，而不是调常量——姿势档一改，常量立刻失效；② `held` 判据放宽会污染前景陈设，宁可多要求一个持物词；③ 纸镜保留 #231 的口径（有纸就只留纸一块体块），否则"纸搭在杯口"那类镜会把杯子重新摆回画面里变成浮空物。

- **清掉"没捏住纸边 + 纸外那条带字窄边"：参考图屏蔽链路才是真凶（#232，2026-12-12）**：用户看 `p10_s4_first_00025_.png` 说「把这两处也清一下」——右手（画面左侧）没真正捏住纸边、纸左侧还残留一条很淡的纸片影子。
  - **取证**：把 00025 的 `_plain`（合成前）整幅放大 —— 里面根本没有合成纸，但**有一条半透明、带"陈默车祸现…"的窄纸带**横在两手之间。所以那条"影子"不是合成纸的残边，是模型自己画的一条细纸带。
  - **根因**：`_qwen_frame` 只在 `getattr(shot, "_prop_blank")` 为真时屏蔽道具参考图，而这个瞬态属性在真实链路里**丢掉了**（`_produce_frame` 挂在对象上，等 `_qwen_frame` 读时已经不是同一个实例），参考图照喂 → 主图上印的「陈默车祸现场 2014」被画成纸带/小卡片。00026（胸口一块带字小方纸）、00029（一条带字横幅）、00030（右侧浮一张卡片）全是这一条。
  - **改法**：① `_qwen_frame(..., prop_blank=False)` 显式收参数，判据同时兜 `paper_target(db, shot)`；`_gen_frame` 调用处把 `params["prop_blank"]` 直接传下去；② `compose_paper_for_shot` 改成**永远从 `_plain` 起算**再写到成片路径 —— 重试/回退时不会把同一张图按另一版四边形再贴一遍；③ `POSE_PRESETS["hold"]` 手间距按"A4 短边"收窄（上臂外展 34°→18°、小臂 86°→78°），两只手落到纸的左右边线；④ 空手描述从"指节微曲像捏薄边"改成"拇指与食指轻捏、其余手指微曲、手里什么都没有"，负面词补 `thin paper strip / paper ribbon / narrow band / banner / string between hands`。
  - **实测**：1224 previz（双手停在纸上角）→ 1248/1249/1250 三版首帧对比：00027 干净（无纸带、双手贴纸左右边、三行字清晰、QC 七项 100 分，采用）；00029 捏边手型最像，但模型又画了条带字横幅，弃；00030 构图飘成全身、纸落到腹部、右侧多一张卡，弃。
  - **坑记**：① 提示词侧把"捏薄边"写细，会直接诱发模型画那条纸带 —— 想让它捏，就必须同时把参考图屏蔽链打通；② 同一个镜头换种子，落点会整体漂（00030 从胸上景漂成全身景），合成能补位置但补不回景别，选片不能只看一处毛病。

- **四只手 / 悬空咖啡杯：previz 的姿态与体块是"悬浮道具"的源头（#231，2026-12-12）**：用户看 `p10_s4_first_00022_.png` 追问「为什么多出来的一双手？杯子为什么是悬浮的？」
  - **四只手的成因**：previz 里人用的是 `sheet` 档 = 设计板站姿（上臂收到体侧、手垂在胯边），而提示词写的是「双手举在胸前」→ 模型按提示词**又画了一双**举纸的手，画面上就是两双手。外加 #230 的自动收紧把画面裁到胸口，胯边那双手被放大成前景巨手。
  - **悬空杯的成因**：`_props()` 把所有道具一律摆在"人前 0.32m、z=1.12 的空中"，没有任何托举物（没有手、没有桌面）。previz 里就是一只浮在空中的圆柱，扩散模型老老实实画成悬空咖啡杯；`prop_occluders` 还照它的矩形在合成纸上挖洞，留下那块暗影。
  - **改法**：① 新增 `hold` 姿态档（上臂 10°/内收 34°、小臂 86°、手略内旋），带字纸的镜头强制用这一档 —— previz 里人真的举着纸，模型不再补手；② `_props()` 对有纸且没有桌/地面词的镜头，**只保留纸这一块体块**，其余小道具（咖啡杯/手机）不渲染，免得画成悬浮物；③ 纸面合成镜**不再把道具主图当参考图喂给模型**（主图上印着"陈默车祸现场 2014"，喂进去模型必画第二张纸）；④ `_strip_paper_words` 再加 `coffee/cup/tucked/printed/letters/headline/blank` 等词，把「杯沿托着纸下沿」这类从提示词里清掉；空白指令改「双手在胸前、指节微曲、手里没有纸」。
  - **实测**：previz 00010→00012 三版校准手的落点（最终停在纸的上角两侧），1244 → `p10_s4_first_00025_.png`：一双手、纸只有一层、三行字清晰、没有杯子、没有悬空物，QC 七项 100 分。
  - **坑记**：① "previz 里有什么，模型就会画什么"——包括悬空体块和垂着的手；姿态/摆位不写对，提示词再干净也救不回来；② 道具参考图是双刃剑：保字形靠它，但它会让模型自己画一张带字的纸，纸面合成镜必须二选一（合成优先，参考图退场）。

- **道具比例：从「按检出定位置」改成「头尺换算 + 自动收紧成特写」，并让质检真的拦（#230，2026-12-12）**：用户看 00008/00009 后说「这个实物应该一只手就能拿的东西，为什么做的像海报大小…这种不合理的地方，为什么没有被体检检出来回退修复？」
  - **两条根因**：① previz 道具体块按对折 A3（0.30×0.42）建模、`_PROP_COVER=0.40` 是「证件翻拍/整版报纸」口径，渲出来纸比上半身还大，扩散模型照着画；② 质检六项（人数/景别/道具/伪字/多余元素/动作）**没有任何一项看尺寸**，纸像海报也能 100 分 pass。
  - **物理尺寸改口**：`_PROP_SIZE["paper"]=(0.21, 0.010, 0.30)`（对折 A4、可单手持），`_PROP_COVER=0.26`（剧情镜里一张 A4 约占胸上景 1/3），新增 `prop_cover()/set_prop_cover(v)` 供回退时临时收小。
  - **质检第 ⑦ 项 `prop_scale`**：`Q5_TMPL` 问「一只手能拿住吗 / 遮住多少上身」，`hand_ok=false` 或 `covers` 命中「整个上身|全身|一半|多半」即 fail（扣 18 分），`qc_summary` 改「七项通过」，前端 tooltip 同步；失败时 `_produce_frame` 自动 `set_prop_cover(old*0.72)` → 重渲 previz → 重出首帧（`prop_scale_fixed` 防循环）。**修掉一个漏判**：`seen_people=None`（VL 没回人数）时老写法整项跳过判 ok，现在只要本镜有道具且 q5 取到证就照 q5 判。
  - **「两层纸」根治**：模型自己画的那张纸永远跟合成纸对不上（大 20~30%、往上偏，标题栏从合成纸上沿露出来）。改成**从源头不让它画纸**：① `paper_target()` 判本镜要不要合成；② 要合成时提示词里带纸/报纸/通报/数字的短句整段摘掉（`_strip_paper_words`，否则它会把「陈默车祸现场 2014」写到手心上）；③ 补「双手在胸前作捧物状、手里没有纸」并加纸类负面词；④ **previz 当 init 前先把纸体块 inpaint 掉**（`blank_prop()` → `xxx_noprop.png`），模型没有白板可描。
  - **落点算法换成「头尺」**：`head_box()` 在两张图里各找一次深色头发块，用两次头高之比把 previz 的纸四边形换算到成片的像素系（previz 是道具特写机位、成片常被拉成中景，两边像素/米不同一个比例）。找不到头发块就退回按 previz 原样铺。
  - **纸太小就自动收紧成真特写**：`fit_of_frame=0.30`——纸高不足 0.30 画幅时按 `p_h/0.30H` 裁紧画面（顶边至少留出头发），再把四边形换到裁剪坐标，纸于是是**按最终尺寸**从道具主图渲出来的（三行字都实），人也跟着变大，「一只手拿得住的 A4」和「看得清的字」同时成立。
  - **实测**：1219–1222 逐版迭代后，1222 → `p10_s4_first_00022_.png`：纸高 250px（≈0.30 画幅）、三行汉字清晰（陈默车祸现场 2014. / 05.20 肇事逃逸 警 / 方通报）、双手从纸两侧伸出、无第二层纸、QC 七项 pass 100 分；`align=head+crop`。
  - **坑记**：① previz 的像素只能当「同一台相机」的尺子，跨到扩散出来的画必须换尺（头高比最稳）；② 只加负面词压不住模型画纸，必须把提示词里描述纸的短句摘掉 + init 里把体块糊掉，两条都做才干净；③ denoise 0.62 会保住灰模质感（出来是黏土人），0.82 才像画，所以构图对齐不能靠降 denoise，只能靠「头尺 + 收紧」。

- **道具与人物比例修正：纸面合成不再「跟着模型画大」（#228，2026-12-12）**：用户看 `p10_s4_first_00008_.png` 后指出「物品尺寸和人的比例不正常」。查下来是 #227 的**合成尺寸口径错了**，不是 previz 的物理尺寸错。
  - **数量级对照**：previz 的纸块是 0.30×0.42 米，投在侧车里是 304px 高（≈人物肩宽的 0.4，物理正确）；#227 的合成却把「检出的模型纸」当对齐目标、再 4% 放大、外扩 25% 夹取，最终纸高 **428px ≈ 0.58 米**，一张报纸快顶到她上半身，跟画面里那颗 110px 的头完全不成比例。
  - **口径改成三层**：① **落点与尺度取画面里那张纸**（它和画里的手、头是同一套透视，按 previz 绝对像素铺会跑到腰上）；② **previz 高度当上下限夹子**（0.62–1.15 倍），检出离谱时拉回来；③ **长宽比取道具主图自身**（0.70），不再把方形四边形硬套纸面（早期版本会把字形横向拉扁）；④ 按检出轮廓收 5%（检出比纸面本身大一圈，纸边投影和描边都算进去了），否则纸会吃掉两只手。
  - **擦除重做（这是本轮最费时的部分）**：原来「整块 inpaint 掉模型纸 → 贴 previz 纸」在尺寸差 1.4 倍时会留下几十像素宽的大洞，TELEA 在大块区域拉出竖条纹，画面上是一圈白雾 / 一块模糊的灰玻璃。现在改成 ① **只擦合成纸盖不住的那一圈**（保留区用 `erode` 收进纸面里侧，残留的模型纸边会被合成纸压住）；② 再叠一条**紧贴合成纸 14px 的擦除环**，模型写在纸沿的字（`2014.` 那一行）就不会从边上露出来；③ 检出阈值吃进外套高光和车窗亮面时会把擦除区撑到 1.7 倍宽，所以检出蒙版一律夹在 previz 四边形外扩 30% 之内，并把检出的四边形本身也填进蒙版（阈值会漏掉纸最上沿的浅色描边）。
  - **另外两处配套**：① 首帧重新用 `previz_init=true` 出图（Qwen，denoise 0.82），构图跟 previz 对齐后漂移从 ~40% 降到 ~10%，纸落在胸口、不再跑到腰线；② `compose_paper_to_frame` 的 `align` 语义改成 `det+previz-scale` / `previz` 两种，返回值多带 `height_px`，方便直接量比例；纸边加一圈 `0.20` 强度的软阴影，把擦除区的过渡压实。
  - **实测（1228）**：`p10_s4_first_00009_.png` 纸高 **279px**（模型自己画的是 275px，previz 是 304px），三行汉字全来自资产图、无伪字、无重影、纸沿干净、两只手在纸下角露出来；对照旧版 `00008` 的 428px 明显正常。`_plain.png` 留档，调参不必重跑扩散。
  - **坑记**：① 「按物理尺寸铺」这句话只在**同一台相机**下成立——previz 的景别和扩散出来的首帧不是一台机器，跨机器只能借「画面里那张纸」当尺子，previz 只配当夹子；② 检出的纸常常把手臂、领口一起圈进来（阈值 v>115、s<45 对浅灰外套不敏感度不够），所以检出结果必须夹回 previz 邻域，不能全信；③ 擦除环要压在纸沿**里侧**，压在外侧会留一条灰边，看起来像隔了块玻璃。

- **previz 给道具留几何 + 纸面合成保字形（#227，2026-12-12）**：第 4 镜（shot 92，4s 特写·推/slow，旧报纸揭字）回归时暴露两件事——previz 里**没有任何道具几何**，机位只能瞄人头，首帧继承头肩构图、推镜终点落在脸上；纸面汉字交给扩散模型必糊（首帧伪字、i2v 阶段连干净首帧都会被重画成「陈政车 0 0 8 0 6 2014」）。两条一起修：**previz 管机位，纸面合成管字形**。
  - **道具体块（`blender_previz`）**：新增 `_props()` 从 `props_json` + blocking 推道具替身（纸=薄板 0.30×0.42、杯=圆柱、手机=薄砖），blocking 里提到但没拆成实体的「咖啡杯」也会补进来；纸搭在杯口这类组合让杯子往镜头侧挪 3cm，否则整只杯子被纸挡住、看不出这层关系。`prop_focus`（景别含特写/微距，或 blocking 写「画面中央」）时 **aim 从人脸挪到道具**、机位距离按道具尺寸定（`_PROP_DIST`）、焦距按「道具占画幅 `_PROP_COVER`=0.40」反算，并跳过「按人数往后拉」和「按人站位压焦距」两处补偿。
  - **投影四边形（对齐依据）**：渲完在 `_SCRIPT_STILL` 里用 `world_to_camera_view` 把纸面四角投成屏幕坐标写进侧车 `prop_quads`，杯子等非纸道具投成 `prop_occluders` 矩形（合成时挖掉，杯子才还压得住纸）。踩坑：取「朝镜头那面」必须用**局部坐标 +Y**——纸为了接光绕 X 转了 7°，世界 Y 最大的 4 个角落在同一条**边**上，第一次投出来是一条 2px 的横线。
  - **纸面合成（新增 `services/paper_compose.py`）**：把道具 `plain_view` 主图的纸面按四边形透视贴回首帧，带三件事——① **检出对齐**：先在首帧里把模型自己画的那张纸找出来（亮+低饱和阈值 + `approxPolyDP` 四角，夹到 previz 四边形外扩 25% 内），否则会出现「模型纸（带伪字）+ 合成纸」两层；② **色调贴合**：把纸面中位色拉到首帧同一块纸的中位色，暖米色棚拍纸才会变成这块夜色车厢里的冷灰白；③ **遮挡挖洞**：杯子矩形从纸面里挖掉（检出位置离 previz 超过 12% 宽度时自动放弃挖洞，免得在字上开黑洞）。
  - **挂钩**：`_produce_frame` 在「出图 → 场景调色」之后做合成（`params.paper_compose` 默认开，仅首帧、仅道具特写镜），合成前留一份 `<名>_plain.png` 原图，方便反复调参数而不必重跑 40 秒扩散。
  - **实测（P10 s4）**：previz 1207（`p10_s4_previz_00007_.png`）纸面占 40%、人物在纸后方、杯子压在纸下沿，侧车导出 `prop_quads` + `prop_occluders`；首帧 1223 → `p10_s4_first_00008_.png` 纸面汉字全部来自资产图（`陈默车祸现场 2014.` / `05.20 肇事逃逸 警` / `方通报`），无伪字、无双层纸，纸面亮度跟着顶灯走。
  - **③ 视频实测的遗留问题（1226，18:44 → 19:13 done，29 分 44 秒，`p10_s4_video_00002__lc.mp4`）**：i2v 把**纸整块改成了一个杯子**（提示词里同时写了"握着咖啡杯"和"报纸搭在杯口"，模型在纸所在的位置画了杯），推镜终点也仍然落在脸上（H3 只认首帧构图，不认 previz 的道具瞄准点）。已把提示词改成"两手举着报纸、杯子藏在纸后只露杯沿"，下一版重跑应能保住纸；**纸面文字在视频阶段仍会被重画**，要彻底保住字形得加"逐帧纸面合成"（用第 0 帧的四边形做模板跟踪），本轮未做。
  - **坑记**：① 改 `blender_previz` 后**必须重启后端**（模块级常量在进程里缓存，不重启会拿旧参数渲）；② `_lens_fit` 那条「按人站位横向跨度压焦距」对道具镜是反作用，会把 37mm 压成 24mm；③ 首帧提示词写 "blank newsprint, no text"，Qwen 照样往纸上写字——所以合成必须能自动对齐到模型画的纸，而不是只信 previz 四边形；④ 道具特写镜的提示词里**不要把道具和被遮住的物体并列写成"手拿 A 搭在 B 上"**，i2v 会把被遮住的那个画到前面来。

- **第 3 镜回归：多人镜 previz 左右镜像 + 姿态缺字段 + 「空气凝固」误触定格（#226，2026-12-12）**：第 1/2 镜跑完后把第 3 镜（shot 91，5s 近景·固定/slow，老陈「我是陈默」，blocking「左侧林晚（右肩入画），右侧老陈（左肩入画，过肩构图）」）按同一条链补成出片，并借它回归多人镜。
  - **成片**：1205 previz → 1206/1207 修正后重出 → 1208 首帧（QC `pass`，六项 100 分）→ 1209 视频 17:14 → **17:48 done（约 33 分钟）**，`p10_s3_video_00001__lc.mp4` 1.79MB / 544×960 / 124 帧 / 5.17s / `vid_h3_turbo`，`status=video_ready`。抽第 20 / 70 帧核对：两人位置正确、林晚缓慢前移，无穿模无切镜。
  - **坑 1：previz 的左右是镜像的**。`_people()` 把 blocking 的「左」摆到 -X，但相机永远架在 +Y 朝 -Y 看（`cy = ty + dist`），屏幕右 = **-X**——于是卡上写「左林晚/右老陈」，渲出来是林晚在右、老陈在左，整条 180 度轴线翻面（单人镜像看不出来，这是第一次两人同框才暴露）。改法：左 → +0.55、右 → -0.55，`驾驶位` 与「两人默认铺开」两处同向修。
  - **坑 2：姿态硬字段缺人**。shot 91 的 `posture_json` 是 `{"林晚":"sit","老陈":""}`——老陈落到默认站姿，可画面里他是**坐在空座位上**说这句台词（首帧与 blocking 都是坐）。补成 `{"林晚":"站姿","老陈":"坐姿"}`：林晚前景站立（右肩入画）、老陈右侧落座，previz 与已出首帧的表演一致。
  - **坑 3：「空气凝固」被当成时间定格**。`vfx_vocab._VFX_WORDS["time_freeze"]` 收了「凝固」，而 shot 91 的 `atmosphere` 是「车厢内空气凝固」（气氛比喻），于是固定机位的对话镜被塞进 `the world freezes … camera slowly orbits the frozen moment`。从词表去掉「凝固」（保留 时间静止 / 时间冻结 / 定格 / 瞬间静止 / freeze frame / stands still），并加注释说明来意；`vfx` 探测复验：「空气凝固」不再命中，「时间静止」「定格」照旧命中。
  - **排期口径**：5s 镜实测 **33 分钟**（4s 只要 3.7 分钟）。H3 进度是跳变的（30→44→57→71→85 每档停 5–8 分钟），长镜按「时长的平方级」预估，别拿 4s 的 3.7 分钟线性推。
  - **截帧口径**：`ffmpeg -vf select=eq(n\,N)` 抽帧要落在实际帧数内（本片 124 帧），抽 130 帧会静默出 0 字节。

- **第 1 镜同链复跑：多镜连续出片实测 + 特写机位 bug + 蓝屏中断（#225，2026-12-12）**：用户要求把第 1 镜（shot 89，4s 特写→近景，林晚攥咖啡杯，接触=grip，无台词）也按「✅ 应用 → ①previz → ②首帧 → ③视频」走一遍，验证多镜连续出片时看门狗与显存换页稳不稳。**结论：链路稳，两条都出了片；中途一次蓝屏是机器问题（0x7E），任务被正确标 `interrupted`，重启后重发即 done。**
  - **第一轮**：1198 previz → 1199 首帧（Qwen，init=previz，denoise 0.82）+ QC pass → 1200 视频 15:06:26 跑到 30% 时**系统蓝屏（`0x7E`，dump `121226-18781-01.dmp`）**，15:06:59 被打断。近 18 小时内本机共 5 次蓝屏（0x7E / 0x3B 交替），属既有硬件问题，与链路无关。
  - **重启后重发**：`POST /api/shots/89/video` → 1201，15:14:04 → 15:17:46 **done（211 秒）**，ComfyUI 日志 `Prompt executed in 211.12 seconds`。与 #224 里"一条 20 分钟"的结论对照：那次 20 分钟很可能是**蓝屏前 RAM/分页压力下**跑出来的，不是常态。
  - **特写机位 bug（真因）**：`blender_previz._SIZE_CAM["特写"]` 的 `+0.48` 抬升与后来统一抬到 1.5 的 `aim_z` **重复叠加**，相机落到 1.98m 水平前看，1.72m 的人整颗头被压到画幅下沿（`p10_s1_previz_00003_` 上方 2/3 全是顶棚）。改法：`"特写": (3.40, 70.0, 0.0)`、`"近景": (2.40, 50.0, 0.06)`，抬升只留给全景/远景。重出 previz 1202 → `p10_s1_previz_00004_.png` 头肩居中；首帧 1203 → `p10_s1_first_00002_.png` 取景正确（手握咖啡杯在胸前）。
  - **③ 用新首帧重跑**：1204，15:23:45 → 15:27:27 **done（222 秒）**，`p10_s1_video_00002__lc.mp4` 3.33MB / 544×960 / 24fps / 4.45s，`shots.video_path` 写回、`status=video_ready`、`qc_status=pass`。抽第 40 帧核对（`docs/screenshots/130_s1_video_frame40.png`）真画面、人物与首帧一致。
  - **前端两处修正**：① `waitTaskDone(tid,onTick,maxMin=15)`，③ 传 90，进度带「已等 n 分钟」，超时只说「仍在后台跑」，并**新增 `interrupted` 分支立刻抛错**（原先 interrupted 不属 done/failed/cancelled，会陪等满 90 分钟——蓝屏后正是这个状态）；② 分镜卡视频的 `poster` 与 `video src` 改成 **`?t=<产物路径>` 做版本号**：原来 `/api/shots/{id}/frame-file` 无缓存参数，重出首帧后卡片仍显示旧首帧当封面（实测截到了"旧废构图"当封面的场景）。
  - **本机 H3 排期口径修正**：4 秒 / 544×960 一条在**干净内存**下 **3.5 分钟**（211s / 222s 两次实测），在**RAM/分页压力**下 20 分钟级别；README 已按两档写。
  - **坑记**：① 蓝屏后任务状态是 `interrupted`，不是 `failed`，UI 判断要单独认；② 页面刷新会丢项目选择，得走「项目中心 → 进入工作台 → 侧栏分镜」，`?project=10` 直接落页不带项目；③ previz 的 `camera/aim/lens_mm` 都写在同名 `.json` 里，构图怪先读它再动代码，比反复重渲快得多。

- **真跑一次「✅ 应用 → ③ 重出视频」：链路走通，但暴露出 3 个计时/预算问题（#224，2026-12-12）**：用户要求在第 2 镜上真点一次「应用到视频」，确认第 ③ 步在 UI 里能从头走完。结论：**链路能走完，视频真出了**，沿途三个"时间阈值"设错的坑都已修。
  - **成片**：task 1196 `shot_video` 于 14:22:24 结束、14:42:24 `done 100%`（**约 20 分钟**，不是用户预估的 2–4 分钟）：`p10_s2_video_00001__lc.mp4` 0.6MB / `544×960` / 107 帧 / 4.46s / `vid_h3_turbo`（H3 int8 底模 + `fl2v_turbo_8step_v1.0` LoRA，4 步）。`shots.video_path` 已写回、`status=video_ready`，分镜卡自动变「● 已出片」。抽第 40 帧核对（`docs/screenshots/129_s2_video_frame40.png`）：赛璐璐画面、林晚半掩在座椅后、惊恐表情正常，不是黑片。
  - **坑 1：看门狗 45 分钟误杀过一条**。第一次（task 1193）跑到 45:25 被 `推理连续 45 分钟没有任何进度事件` 判死，但本机 H3 的进度是**跳变**的（30% → 19 分钟时直接 85%），长时间停在 30% 属正常。`comfyui_adapter._stall_minutes` 默认值 45 → **100**，运行时 `data/settings.yaml` 的 `video_stall_minutes` 同步改 100。
  - **坑 2：首帧质检 361 秒 ReadTimeout**。`frame_qc.py` 四个问题串行问、`QC_TIMEOUT=180` 是"每次读"超时（两次 180 叠加成 361），且 `_free_comfy()` 发完 `/free` 立刻请求 ollama，撞在"模型已卸、显存没还"的窗口里，2b 被挤到 CPU 上跑。改法：`QC_TIMEOUT=150`、`QC_NUM_PREDICT=300`、新增 `QC_TOTAL_BUDGET=120`、`QC_VRAM_WAIT=15`、`QC_VRAM_NEED_GB=3.2`；`_free_comfy(wait=True)` 轮询 `/system_stats` 等 `vram_free≥3.2GB`；`qc_frame` 改成**「拿多少算多少」**——逐问在剩余预算内 `asyncio.wait_for`，超预算就用已有证据判、缺项按跳过、note 里标「（超 120s 预算，只取到 n/4 项）」，只有 `answered<=1` 才回落 `error`。**重启后复验（task 1197）：37.1 秒出 `verdict=pass`，六项全答（1 人 / 中景 / 无道具 / 无文字 / 无多余物 / 动作），不再超时。**
  - **坑 3：前端 8 分钟硬截断，把成功报成失败**。`waitTaskDone` 原来固定 320×1.5s≈8 分钟，超时就抛「任务 #1196 超过 8 分钟还没结束」→ 面板显示「应用失败」，而实际后端 20 分钟后 done、成片已经落盘。改成 `waitTaskDone(tid, onTick, maxMin)`：①② 各 15 分钟、③ **90 分钟**（和看门狗 100 分钟对齐），③ 的进度文案加「（已等 n 分钟）」；超时文案改成「**仍在后台跑**：…它跑完后镜头卡会自己更新成成片」，`catch` 里对这类消息不再加"应用失败"前缀。另给分镜卡视频加了 `poster`（本镜首帧）+ `preload="metadata"`，卡片不再是一片黑。
  - **坑 4（记录，不改代码）**：`scheduler/vram.pick_model()` 里 `models.default_video` 作为 override 会**无条件 return**，绕过"按显存挑能整块进卡"的逻辑。曾改成"装不下就降档"，实测会让 8G 机静默换成 wan2.1 480p（画风与本项目 anime 不符，且 480p 在 8G 上也曾 40 分钟只走 3/4 步），**最终只加一行中文日志**：`[vram] {role} 面板指定 {model} ({n}GB) 超过可用显存（x.xGB）：走动态换页，单条会更慢`。
  - **本机 H3 实测定档**：4 秒 / 544×960 一条 **20 分钟左右**（8G 卡、20GB int8 权重全走动态换页，跑时 7.3GB 显存 / 100% util / 仅 40W）；`vid_h3_turbo` 的 label 写着"默认"但实测远快于 2–4 分钟预期，批量出片要按 20 分钟/条排期。
  - **坑记**：① `_00001_.mp4` 与 `_00001__lc.mp4` 是同一条的两个封装（`_lc` 是实际挂到镜头卡的那个），只看前者会以为成片丢了；② 重启后端正赶上 UI 里那个 8 分钟计时器，**先看后端任务状态再看 UI 文案**，别被"应用失败"带偏；③ 同一台机器上第一次跑 H3（权重冷载 + 显存碎片）明显比第二次慢，判断"卡死"要留 100 分钟余量。

- **「材质与光影」格改按材质关键词取主体 + 重渲不覆盖上一版（#223，2026-12-12）**：上一轮场景 6 的这一格画成了整块挡风玻璃，原因是 `scene_part_prompt(detail)` 直接取 `elements` 的第一项，而它恰好是 "front windshield showing rain streaks"。
  - **取词规则**：新增 `_material_focus()` —— 按 `,，、；/` 切开 `elements`，逐项打分：座椅布/座套/织物/皮革/地毯（3）> 扶手/立柱/拉杆/金属/钢（3）> 地板/地砖/台阶/水泥/木（3）> 玻璃/车窗/镜面（2）> 墙面/涂装（2）；带「灯 / 光斑 / 路牌 / 窗外 / 天空 / 雨 / 雾」这类非材质词扣 2 分；同分取靠前的（槽位顺序≈导演心里最重要的那件）。**一个材质词都没命中时**（P10 场景 6 就是）退到「座椅软包 + 旁边那根金属扶手」，不再拿挡风玻璃去拍微距。负面词也从 `no rows of seats` 改成 `no wide view of the whole room`（主体本身就是座椅时，原来的负面会跟主体打架）。
  - **重渲不再覆盖上一版**：场景组用 `md5(set_key)` 当 seed 之后，同组每次重渲都落在同一个文件名上，资产库「历史版本」会出现两条指向同一文件、旧版直接蒸发。新增 `_uniq_path()`，同名已存在就加 `_v2` / `_v3`；场景/道具的 board 与 main 四处都改用它。顺手清掉被覆盖的重复记录 `asset_images` 892/893（内容已由 902/903 承接）。
  - **实测（P10 三个公交机位重渲）**：场景 6 → `p10_scene6_board_927918123.png`（素材格变成扶手 + 座椅软包），场景 7 → `…_v2.png`（素材格变成地板通道 + 扶手，elements 首发命中「抛光灰地」），场景 8 → `…_v2.png`（素材格变成金属门把手特写，命中「金属门把手」）。三张仍是同一组藏青座椅、同一套黄/银扶手、同一比例车窗，只有灯光不同。

- **场景/道具设计图「又变回单图 + 伪字」+ 同一辆车三张图不像一辆车（#222，2026-12-12）**：用户附件对比了两件事——资产库里场景/道具卡又是单张斜视图，拼版上的标注又成了伪字；同一辆公交的「深夜公交 / 公交车过道 / 公交车前门」三张图看不出是同一辆车。
  - **单图回归的真因是分支回落，不是版式**：`asset_service.generate_asset` 只要 `slots` 里没有 `space`（场景）/ `subject`（道具）就直接拒绝或落到旧的「单张设计图」通道（meta = `design_sheet:true, design_kind:scene`），而**拆解自动发现的新场景/道具槽位常为空**。修法：守卫只拦「连名字都没有」，新增 `_fallback_slots()` 用「名字 + 去掉套话的描述」补最小槽位（场景填 `space`、道具填 `subject` 且 `category=core`），然后**一律**进 `generate_scene_board` / `generate_prop_board`——"单张设计板"这条路在代码里彻底关掉。离线脚本 `_t_branch.py` / `_t_branch2.py` monkeypatch 两个 board 函数验证过：补槽后必定命中拼版分支。
  - **卡封面被 iso 剖面图顶掉**：`auto_scene_anchors` 出的 45° iso 图是「最新一张」，而资产卡取 `image_ids[last]` → 卡片显示成单张斜视图，锚图也指向它。修法：① `regenerate` 的 params 增 `iso_layout`，`generate_asset` 落库写 `meta["iso_layout"]=true`（`auto_scene_anchors` 内部调用也带）；② API 下发 `cover_image_id`（`_cover_image_id()`：`board/design_sheet`=3、`plain_view`=2、普通=1、`refine/upscale`=0.5、iso 排除，同分取最新），前端 `a.cover_image_id || 最后一张`；③ `auto_scene_anchors` 新增 `_latest_scene_main()`，优先把设计板主视角纯净图设为锚，`generate_scene_board` 的锚同步条件也加「当前锚是 iso 就让位」。
  - **一格失败整张板报废**：`_run_board_parts` 每格失败重试一次（先 `comfy.free_memory()` 再等 3 秒）。场景 8 第一次 `RuntimeError: 场景设计板主视角生成失败` 实为显存被上一轮占满（nvidia-smi 只剩 905MB），`POST :8188/free` 后从 7283MiB 降到 4358MiB，重发 task 1185 成功。
  - **同车一致性：场景组**。`scenes` 加 `set_key` / `set_canon`（`_migrate()` 自动 ALTER），`_canon_from_slots()` 把主场景的 `space/elements/material/light` 压成一句「identical physical set … exactly the same vehicle body, livery, seat colour, floor and handrail materials…」，`_scene_group()` 给组算 `seed = md5(set_key)`、定主场景（最小 id）与 `master_main`。`generate_scene_board` 用组 seed 代替随机 seed、把 canon 追加到 main/angle2/detail 三格（plan 线稿不加）、meta 记 `set_key/group_seed/canon_len`，非主场景的锚指向 `master_main`。新端点：`POST /scenes/{sid}/set-group`（空 `set_key` = 退组，自动回填 canon 与主场景锚图）、`POST /projects/{pid}/auto-scene-groups`（按场景名最长公共子串 ≥2 字分组，`_scene_group_token`）。前端场景卡 `name-row` 出 `🔗 组名`、card-media 左上「🔗 同组」改/退组、区块标题栏「🔗 自动分组（同一空间）」。
  - **实测（P10 全量重渲）**：`auto-scene-groups` → 一组 `set_key="公交"`（三个机位，canon 取场景 6 的槽位）。场景 6（task 1182）/7（1183）/8（1185）全部走「4 格单主题出图 → 程序拼版」，产物 `p10_scene{6,7,8}_board_927918123.png` + `_main_` 同名纯净图（asset 892–897），同一个 seed，拼版上的标题/信息栏/色卡「深夜公交 场景设计图」「主视角·建立镜头」「材质与光影」「#44443C」全是 PIL 真字。道具 14 旧报纸（1186）、15 手机（1187）走 `generate_prop_board`（asset 898–901）：报纸正/反面分别是「陈默车祸现场 2014…」与「背面批注」，板底另挂「正面/背面 内容参照」两栏。
  - **坑记**：① 排查前先分清 `_00001_`（旧 legacy 单图）与 `_00002_`（iso 剖面）——两者合起来才是用户看到的"单图 + 伪字"，只看卡片最新图会误判成版式问题；② `data/*.db` 是 0 字节空壳，真库在 `backend/data/drama_studio.sqlite3`；③ `_server.out.log` 收不到 `print`，`[scene_board] xxx failed` 这类日志只能从任务 `error` 字段或 ComfyUI 日志看；④ 8GB 卡连渲 4 格有累积占用，每个实体开渲前打一次 `/free` 最稳。

- **Previz 加「🧭 整体转向」+「✅ 应用」：3D 里调好的朝向要能落进画面（#221，2026-12-12）**：用户要求「转向前要有顺时针/逆时针两个方向、90°/180° 两个预设、一个角度输入框和一个转向键；调整后的姿态要有应用按钮，作用于原图或原视频做生成微调」，随后定「默认值改成视频」。
  - **口径先定死**：整体转向 = 绕竖轴转**人物节点**（`node.rotation.y`）。站姿、关节把手、脚下站位环全是 `node` 的子物体，所以「先拖关节再转向」不会把骨拧错；只改朝向，不动姿势与站位。
  - **面板（视口右下）**：`↺ 逆时针` / `↻ 顺时针` 按输入框角度走一格方向（方向记在 `yawDir`）；`90°` / `180°` 是预设步进（点一下把 `yawStep` 设成该值并高亮，再点方向键或「转向」= 一次转这么多）；数字框可填任意角（负号=逆时针）；`转向` 按 `|yawStep|*yawDir` 转一次；`归零` 反向抵消累计角。累计角按人记在 `yawRef`（Map）、显示用 `yawMap`，切人时显示「名字 · 角度」，人物 chip 上也拼了 ` · 90°`。
  - **「应用」三步串行**：① `POST /shots/{sid}/previz3d {overrides}` 重渲 previz（PNG + GLB 都把朝向/站位烘进去），完成后重拉 `/previz-mesh` 换 GLB 并**清空 `yawRef`**（否则重载后会把烘进文件的转角再叠一次）；② `POST /shots/{sid}/frame {previz_init:true}` 以最新 previz 图当 img2img 底图重出首帧；③ 默认再 `POST /shots/{sid}/video` 重跑本镜视频（下拉可切「只作用于原图（首帧）」）。前端 `waitTaskDone` 1.5s 轮询、上限 8 分钟、failed/cancelled 即抛，`applyMsg` 分步写「① previz …% / ② 首帧 …% / ③ 视频 …%」。
  - **后端 overrides**：`blender_previz.build_params(..., overrides=None)` 支持 list/dict，按姓名覆盖 yaw（夹 ±360）与 dx/dy（夹 ±6 米，加到自动推断的 x/y 上）；`place_human(..., yaw=0.0)` 里 `root.rotation_euler=(0,0,BODY_YAW+radians(yaw))`——`BODY_YAW` 是 GLB 自带朝向偏差，少加会一转就背过去。坐标换算按 glTF（Y 上、-Z 前）↔ Blender（Z 上、+Y 前）走 `dy=-dz`；站位偏移取 `node.position` 相对初次加载位置 `pos0` 的差，用 `parent.matrixWorld` 变换成世界米数，避开父节点归一化缩放带来的几米误差。
  - **顺手补的健壮性**：`generate_previz3d` 按「GLB 存在且 >1024B」判成败，最多重试 3 次（每次换新版本号重渲），`require_mesh` 为真时仍失败就抛错。动机是 task 1176 那次 Blender 只出 PNG 不出 GLB、任务却报 done（`mesh_asset_id` 空）——静默交半成品比失败更坑。
  - **previz→首帧的 denoise 实测定档**：0.55 出来仍是灰黏土模（`p10_s3_first_00001_`），**0.82** 才是正式赛璐璐画面（`p10_s3_first_00002_`），故默认 0.82，`previz_denoise` 留可调（0.6–0.7 能保住灰模影子）。
  - **真机复验（P10 第 3 镜）**：预设 90° + 顺时针 → chip「林晚 坐姿 · 90°」、toast「整体顺时针 90°（累计 90°）」、人绕竖轴转向且姿势未变形；`归零` → 回 0° 并反向抵消；`✅ 应用` → 自动跑出 `p10_s3_previz_00010_.png/.glb` 与 `p10_s3_first_00003_.png` 并写回本镜首帧，视口重挂 GLB、角度清零。
  - **坑记**：用坐标点右下小面板时 `90°/180°` 那排 chip 只有 21px 高，归一化换算偏 12px 就会点到旁边的「归零」并报 `[Element BUTTON class="small ghost"]`；先用 `evaluate` 读 `getBoundingClientRect()` 拿真坐标再点，别凭截图目测。

- **MPFB 官方资产包全量装齐：衣库从 37 件到 210 件（#220b，2026-12-12）**：用户「衣服按照生成的角色设计图，服饰样式生成一样的嵌入 MPFB 中」「装 MPFB 官方资产包」。
  - **装了什么**：按 `static.makehumancommunity.org/assets/assetpacks.html` 的包页，直接从 `files.makehumancommunity.org/asset_packs/<包>/<包>_<cc0|cc-by|ccby>.zip` 下 zip，解压进 MPFB 用户资产库根 `…\Blender\4.2\extensions\.user\user_default\mpfb\data`（结构 `clothes/<资产名>/<资产名>.mhclo`、`hair/`、`poses/`、`packs/<包>.json`）。本次新增 16 包：`pants01/02/03`、`shoes01/02/03`、`shirts01/03`、`skirts01`、`suits01/03`、`dress01/02`、`poses01/02`、`hair01`，累计 20 包、衣 210 件 / 发 60 款 / 姿势 41 套、约 1.66GB；原始 zip 留在 `D:\WFMJ\tools\mpfb_packs`。
  - **多根扫描不能少**：随扩展自带的系统资产在 `extensions/user_default/mpfb/data`（平铺 37 个 mhclo），官方包解到 `extensions/.user/user_default/mpfb/data`（按资产名分目录）。`_mpfb_data_dirs()` 两处都扫、`_assets_under()` 递归找 mhclo；少扫一处就会出现"衣库明明有裙、程序化补件又硬塞一条"的重叠穿模。
  - **选件靠词表+打分**：`GARMENT_WORDS` / `HAIR_WORDS` / `_score()` 重写（衬衫档、heroine 靴、maxwell 发等），支持逗号多关键字与 `alias=keys[0]`；外套沿法线外推 30mm、裙 8mm，并先 `normals_make_consistent(inside=False)`，解决叠穿斑马纹。
  - **复验（P10 林晚 / 老陈）**：林晚 5 层 59,458 面（白衬衫+深灰长开襟+铅笔裙+及膝靴+波波头），老陈 4 层 67,440 面（系扣旧衬衫+工装裤+厚底靴+短碎发），分色图干净，仅林晚开襟交界处白衬衫有少量锯齿露边。官方包**确实没有真正的 trench coat**，长风衣用长开襟 cardigan 顶替。
  - **踩坑**：Blender 偶发 `0xC0000005`（stderr 只有 `TBBmalloc: skip allocation functions replacement in ucrtbase.dll`），崩在导出 GLB 之前会只留 PNG；重试 1–3 次通常成功，现在已内建自动重试。

- **第二个人的关节把手为什么一个都没有：GLTFLoader 给重名骨加了 `_1` 后缀（#220，2026-12-12）**：用户「补一版；测一遍」——给 P10 的老陈补一版 MPFB 人体后重跑第 3 镜 previz，实测多人交互时发现他只人物模式下身上一颗关节球都没有。
  - **补人体**：老陈此前只有 `base_look` / `face_ref` 两张资产，没有任何骨架网格，previz 里一直是圆柱+球体块替身。调 `POST /api/characters/12/mpfb-body` 出了一版素体（13,378 面 / 137 骨 / 1.72m，8 档姿势预览齐全），重跑 `POST /api/shots/91/previz3d` 后 `previz-mesh` 的 `meta.people` 两人都带上了 `glb`，离线渲图确认两人都是人形。
  - **症状**：林晚只人物时满身黄球，切到老陈只剩脚下那个青色站位环，躯干四肢一颗都没有；关节材质是 `depthTest:false`，只要建出来就不可能被挡住 → 说明**根本没建**。同时「姿势档」对他也静默失效（切坐姿纹丝不动）。
  - **真凶**：多人 GLB 里两套 137 骨骨架骨名完全相同（`head`/`hips`/`thigh.L` 各出现两次，分属两人子树）。GLB 文件里名字是干净的，但 three.js 的 `GLTFLoader` 会用 `PropertyBinding.sanitizeNodeName` + 去重把第二套改成 `head_1` / `thigh.L_1`。而 `boneKey()` 只做了「去掉非字母数字」，于是老陈的骨全被算成 `head1`、`thighl1`，`DRAG_JOINTS` 里写的是 `head`、`thigh.L` → 一棵都对不上，`if (!Object.keys(g.bones).length) return` 直接把这人跳过。
  - **修法**：`boneKey` 在归一化**之前**先剥掉尾部的 `_\d+`（`head_1 → head`），两个前缀的人各查各的组内表，不串。
  - **真机复验**：老陈只人物 19 颗关节球全部长出、拖左肘能把小臂折起来；姿势下拉 `站姿 → 坐姿` 对他生效。截图 `docs/screenshots/122_previz_chen_joints_solo.png` / `123_previz_chen_joints_both.png`。
  - **只人物看不到脸，也顺手修了**：原来取景用角色空物体的本地 +Z 当朝向，两个人面对面站着时一个 +Z 朝前、一个朝后，切到老陈就是从背后看。改成用「脚尖 − 脚跟」（`toe1-1.L` − `foot.L`）求人体正面，判不出来才退回 +Z。复验：老陈只人物是正面（五官、胸骨都对着镜头），林晚坐姿正面双手落膝，从侧面环绕对照可确认鼻尖朝镜头。

- **站位环：12 像素的细环根本命中不了，加了一块隐形命中盘（#220，2026-12-12）**：多人 previz 实测「拖脚下青环移人」两次全部漏到画布上，变成了相机环绕（判据：两个人的名字标签一起漂移）。
  - **原因**：可视环半径按 `jrWorld*3.2` 算，而 `jrWorld` 被 clamp 到 0.02 → 环约 0.064m，在远景里只有 12×7 像素；`hitMove` 只对这条环做 raycast，等于没有可点的面积。
  - **修法**：可视环放大到 `RingGeometry(rad*0.5, rad*1.45)`；另加一块**隐形命中盘** `CircleGeometry(max(rad*2.8, 0.075))`，`opacity 0` + `depthTest:false` + `renderOrder 18`，同样带 `userData.moveKey`（另加 `isMovePad`），并 `moves.push(pad)` 以便跟着「关节开关 / 只场景」一起隐藏。
  - **复验**：按新环中心拖 50px，林晚名字标签 x 678 → 755（人右移），老陈标签纹丝不动、相机不环绕，toast 报「林晚 站位 · 拖动中（关节角度不动）」。
  - **坑记**：`tab.drag` 若起点没命中任何 handle，会**静默**退化成相机环绕，不看标签坐标很容易误判成"功能正常"。

- **多人 previz：一个场景几个角色，各自带名字标签、各自摆姿势（#219，2026-12-11 深夜）**：用户要求「考虑到一个场景多人的情况，需要对场景中的所有角色生成带名字标签的 Previz，实现多人位置、姿势的调整，同时考虑调整单个人物时其他人虚化/不影响该人物调整的办法」，并把流程定死为**摆姿势用「只人物」→ 摆完切「人+景」看站位 → 「只场景」单独核对机位**；后端还要求 previz 读默认姿势档 + blocking 决定站位偏移。
  - **姿势从哪来：读镜头表的硬字段，不猜**。镜头表本来就有 `posture_json`（P10 第 90/91 镜林晚 = `sit`），比从 blocking 文字里反推可靠。`blender_previz._pose_for(name, posture, seg)` 的优先级定为**姿势字段 → blocking 短语 → `rest`**。短语判据要写成词组（`坐在/坐着/坐姿/落座→sit`、`靠在/扶着→lean`、`低头/看手机→look`、`说话→talk`、`后退/走向→step`），单字「坐/靠」会被「空座椅」「靠窗」误伤——这是第一版把老陈判成坐姿的原因。
  - **站位：按人切句，不按字窗口**。原来的做法是"取名字后面 12 个字判断左右"，多人的说明里"左侧林晚（右肩入画），右侧老陈"会让林晚那一小句的窗口串到下一个人的「右」，把林晚摆到右边。改成先按 `，；、` 切句、只取包含该名字的那一小句、再按"左/右谁先出现"判。公交场景里 `pose=="sit"` 的 x 归到 ±0.86（靠窗侧），y 吸附最近一排座位（`BUS_SEAT_YS = -2.6 + i*1.05`，6 排）。
  - **姿势档位在后端也有一份**。`POSE_PRESETS`（Python）与前端 `MPFB_POSE_PRESETS` 逐字对齐（rest/turn/step/wave/sit/lean/look/talk，sit 带 `__drop: 0.42`），经 `build_params` 的 `poses` 传给 Blender。Blender 侧新增 `apply_pose / clear_poses`，`place_human(pose)` 先摆骨、再按 `__drop` 下压根物体。
  - **GLB 必须导出 bind 站姿**：`_SCRIPT_STILL` 在渲染之后、`export_scene` 之前调 `clear_poses()`。否则前端一点「站姿」档，模型还是那个坐姿（GLB 里烤死的就是最后一帧）。
  - **座椅高度改了**：原来按吧凳做（0.75m），MPFB 坐姿髋高只有 0.49 → 人坐进椅子里一半。座面改 `(0.50,0.50,0.46)@z0.23`、靠背 `(0.50,0.11,0.55)@z0.735`，座面顶 0.46 与髋高对齐。
  - **构图：竖屏下"一个人都没有"是焦距问题，不是姿势问题**。按人数拉远 + 焦距补偿之后又压了一次横向焦距（`_lens_fit`：`_sw = 24*(w/h)`、`_half_w = max|x-tx|+0.32`），否则 s3 渲出来是空镜——排查时一度误判成"人沉到地面以下"。坐姿过半时 `aim_z` 也压到 `min(aim_z, 1.05)`。
  - **meta 里带上名单**：`shot_service.generate_previz3d` 把 `side["people"]`（name/pose/x/y/glb）写进 `previz_mesh` 的 `meta_json["people"]`，前端据此挂名字标签、决定谁是真人谁是体块替身。
  - **前端 MeshViewer 才是大头：原来所有骨共享一张 `bones` 表**。多人镜头里同名的 `head / hips / thigh.L` 后导入覆盖先导入，拖一个关节两个人一起动。改造：
    - **按蒙皮网格往上爬到 `root` 的直接子节点归类**（Blender 端每人一个 `human_<名字>` 空物体，key = `n:<节点名>`）；体块替身（`body_老陈 / head_老陈 / shoulder_老陈`）按 `/^(?:body|head|shoulder)_(.+)$/` 归堆，key = `p:<名字>`。没有共同父节点的体块组用 `THREE.Group` + `attach` 包一层。名字优先取 `meta.people[].name`，其次剥 `human_` 前缀。
    - **关节把手每人一套**（`userData.charKey`），`hitAt` 只命中当前角色的把手；站位环（青 `0x4fc3f7` 的 `RingGeometry`，`depthTest:false`）挂在每人脚下，命中即进 `drag.mode='move'`，水平面求交再反算回局部。
    - **名字标签用纯 DOM**：`labelHostRef` 覆盖层 + 每帧把世界坐标投影成 `transform`，人物被隐藏时同步 `display:none`。不放进 three.js 里做 sprite，是因为中文标签要走系统字体、还要能点。
    - **选中即隔离**：`setActive(key)` 当前人不透明、其余 `opacity 0.22 + depthWrite:false`（0.14 在深色底上看不出"别人在哪"）；`只人物` 模式下直接把其他人 `visible=false` 连标签一起收；把手与站位环只留当前人。
    - **画布左上第二行加 chips**：`林晚 坐姿` / `老陈 站姿`，点一下切人并重新取景；旁边配 `站位 ← → ↑ ↓`（±0.05）做微调。
    - **逐人姿势**：`setPoseOf(key, name)` 先把该人的骨全部回到 `restQ` 再叠预设（`__drop` 走 `root` 骨而不是 `hips`——这套骨架的 `hips` 其实是上段脊柱），顶栏姿势下拉通过 `activeKey` 同步成当前人的档位，否则改下拉会把此人改成上一个人的姿势。
    - **`setPart` 收尾要补一次 `setActive`**，不然「只场景 → 人+景」回来虚化会丢。
  - **取景被推翻三次，最后按模式分开**：①沿用当前方向 → 老陈贴右壁时相机退到车厢外，隔着一层车皮看人；②固定 +Z 前方 → 同样出墙；③"从车厢中轴往人看" → 侧壁挡半屏。终版：**人+景用加载时记下的 `homeDir`（开局过道机位方向）**，**只人物用角色空物体的本地 +Z（`getWorldQuaternion` 求朝向）+ 0.22 抬角**——只人物是用来"对姿势"的，从背后看根本判不出头和手的相位。
  - **真机验证（P10 第 91 镜，林晚坐姿 + 老陈，6.7MB GLB）**：两人同框、名字标签跟随、chips 切换、其余人 0.22 虚化、`只人物` 隔离、站位箭头微调、`focus` 机位、体块替身黄字提示均正常；`只人物 + 坐姿` 下是正面视角，双手落膝、大腿水平、脚平放。截图 `docs/screenshots/120_previz_multi_both.png` / `121_previz_multi_solo.png` / `122_previz_multi_proxy.png`。
  - **坑记**：后端 uvicorn 没带 `--reload`，改完代码必须重启进程，否则重跑 previz 出来的 meta 里压根没有 `people`（第一次就是这样，白查了一轮前端）。

- **人物/场景分离：一个 GLB 里"人被车厢挡住"时怎么调关节（#218，2026-12-11 深夜）**：用户要求「在人物和场景结合的 MPFB 图上，建立人物场景分离按钮，方便关节节点调整，比如只显示人物、只显示场景、同时显示」。
  - **分类依据不是名字，是蒙皮**：previz 的 GLB 里角色是绑定在 137 骨骨架上的 `SkinnedMesh`，车厢/座椅/车门是普通网格。加载时给每个 mesh 打 `userData.isPerson = !!o.isSkinnedMesh`（名字里带 `body_skin/clothes_/hair_` 的做兜底），同时统计 `hasScenePart`——只有"两种都存在"时才显示这组按钮，纯角色视口不会冒出一个没用的开关。
  - **三态开关放在画布左上角，不放顶栏**：顶栏已经有 线框/关节/姿势/关节复位/对照/自转/复位/正视/侧视/线控运镜/GLB/关闭 十来个按钮，加进去直接被挤进横向滚动区（实测截图里只剩一条缝）。改成画布左上角的胶囊按钮组：`人+景 / 👤 只人物 / 🏙 只场景`，选中态蓝底加粗。
  - **切主体顺便换取景**：`只场景` 用整条车厢的取景（`sceneRef`，加载时按归一化后的整体包围盒记下中心与半径）；`只人物` 用身体包围盒（`_bodyFrame`，蒙皮逐顶点过骨算）；`人+景` 回默认三分之四。换景时保持当前环绕方向，只改目标点和距离。
  - **人+景为什么还要"X 光"**：默认机位在车厢外侧，墙是实心的，人的网格整块被挡——只剩几个 `depthTest:false` 的橙球浮在墙上，看得见关节看不见形体，拖完也不知道拽成什么样。所以人+景模式下把**角色材质单独 clone 一份**（共用 `mat` 会把车厢也改成穿透），设 `depthTest=false` + `renderOrder=8`，人就画在墙前面；`只人物/只场景` 两个模式恢复 `depthTest=true`，不影响正常遮挡关系判断。线框开关也同时改这份 clone，不会把角色材质丢掉。
  - **`只场景` 时把手一起收**：橙球挂在骨头上，只留场景时它们会浮在车厢里毫无意义，按 `keepPerson && jointsOnRef.current` 隐藏；切回来按用户原来的开关还原。
  - **真机实测（P10 第 2 镜 previz，GLB 1.0MB）**：三态切换正常——`只人物` 全身入画、19 个橙球落在身上；`只场景` 只剩车厢体块、人和把手全隐；`人+景` 人物半透明浮在墙前、关节可辨。截图 `117_part_person_only.png` / `118_part_scene_only.png` / `119_part_both_xray.png`。

- **坐姿「头 180° 朝后」不是头转了，是相机没跟着人下沉（#217，2026-12-11 深夜）**：用户截图指出「设置 MPFB 人物坐姿的时候，人物的头是 180° 朝后的，与正常人坐姿完全违背」，要求认真校准人体姿势常态。
  - **先证伪，不猜**：写 `_t_head_dir.py` 直接解 GLB 的节点树在 Python 里跑 FK，打印 rest / sit 两套姿态下 root→head 各骨的世界坐标与「本地 +Z（glTF 正面）在世界里的方向」。结果：**sit 相对 rest 的 head 四元数完全没动**，`head 与 chest 的夹角 rest 12.5° / sit 12.5°`（这 12.5° 是这套骨架自己的自然微前倾），坐姿关节世界坐标 `髋 0.48 / 膝 (0.024,0.478,0.397) / 踝 (0.042,0.060,0.376)`——大腿水平、小腿垂直、双脚落地。**几何是对的**。
  - **再用 Blender 自渲四方位把"是不是导出坏了"也排除**：`_t_glb_views.py` 用 Workbench 在正前/正侧/正后/头部特写四个机位渲同一份 GLB，正前与特写里五官左右对称、鼻梁正对镜头——**rest 姿态的头部本来就是正的**（顺带修掉两处脚本坑：`bpy.types.RenderEngine.__subclasses__()` 里 `HydraRenderEngine` 没有 `bl_idname`；EEVEE 在 `-b` 下渲染直接 0xC0000005 崩，改 Workbench）。
  - **真凶是取景**：坐姿档 `__drop 0.42` 把整身压下去，但 `controls.target` / 相机还在「站姿的中心高度」，于是变成从斜上方俯视一个沉到画面下沿的人——看到的全是头顶和一点眉毛，光头又没有头发做前后参照，看起来就像"头转到背后去了"。真机复现：切 `🪑 坐姿` 后只截得到一颗头，躯干整片掉出画框。
  - **修法一：相机跟着姿势走**。`setPose` 结束处算「髋-头中点」的世界位移，把它整体加到 `controls.target` 与 `camera.position` 上（不动用户的环绕角度），新增 `frameRef` 记录上一次的中点；`⟲ 复位` 也改成按这个中点复位，不再回绑定时那个固定点。
  - **修法二：给两个能核对姿势的机位**。顶栏新增「👁 正视」「◧ 侧视」：按**当前姿势的真实包围盒**（`SkinnedMesh.computeBoundingBox()` 逐顶点过骨骼）算中心与机距，竖屏按高度、横屏按宽度取更远的那个，×1.25 留边。这样站姿/坐姿切换后都能一眼看全身，正面平视时头有没有歪是直接可比对的。
  - **修法三：后端补上缺的四档**。`blender_mpfb_body.MPFB_POSE_PRESETS` 原来只有 `rest/turn/step/wave`，前端 8 档里的 `sit/lean/look/talk` 既没有离线对照图、也导不出来。补齐到 8 档并逐字对齐前端角度；Blender 脚本新增 `__drop` 支持（按 `root` 骨骼局部轴把整身 -0.42m，`__` 开头的控制键不再当骨头名去查），坐姿预览的相机与 aim 也按 drop 跟随下沉并退远（原来渲出来头被切在框外）。实测 `_t_sitprev.py` 单渲 sit：`previews:["sit"]`、7.9 秒出图，四分之三视角下是完整落座。
  - **坐姿口径写进注释**：`spine/chest/neck/head` 显式归零并注明「落座只动下半身+整体下沉，头相对胸腔应≈0（rest 自带 12.5° 自然前倾属正常）」，防止以后又往 sit 里塞转头角度。
  - **截图归档**：`docs/screenshots/114_sit_pose_side.png`（坐姿正侧：髋膝踝成直角、脚掌平放、手搭大腿）、`115_sit_pose_front.png`（坐姿正前：头正对镜头、左右对称）、`116_sit_pose_blender.png`（后端 Blender 离线渲的 sit）。

- **关节把手悬停显示部位名（#217 一并）**：`MeshViewer` 加 `JOINT_LABELS` + `hoverJoint`，鼠标移到橙球上球体放大 1.35 倍、变亮、光标 `grab`，并在旁边浮层显示两行（中文部位名 + `bone · 拖=小幅度修形 · 双击=复位`）；按下即清悬停，`pointerleave` 与关把手时一起撤。真机逐点扫过 7 个关节核对标签：`头 head / 右上臂根 upper_arm.R / 右肘 forearm.R / 左肘 forearm.L / 右膝 shin.R / 左膝 shin.L / 左踝 foot.L`。截图 `111_joint_hover_label.png`、`112_joint_hover_knee.png`。

- **全程序检查 + 冒烟 P10 中揪出的两个真 bug（#217 一并）**：`compileall` + `import app.main` + `pyflakes` 全过，24 条 GET 接口全 200（`/api/projects/{id}` 无 GET 路由，404 属预期），任务队列无 running 残留，删掉 `voice_service._missing_voices()` 死函数并修 docstring 引用。
  - **旁白音色被角色抢占**：`taken_voices()` 只在 `project.narrator_voice` 非空时才占位，新项目该字段为空 → 第一个同性别角色顺手拿走默认旁白音色（P10 林晚抢到 `zh-CN-XiaoxiaoNeural`）。修法：未锁旁白时也把 `NARRATOR_DEFAULT`（云扬）预留，`create_project` 直接写入该值。
  - **资产卡永远显示「需补全槽位」**：槽位已补满但 `description` 没更新。新增 `_sync_desc()`，在 `confirm_candidates` 的角色/场景/道具入库与回填分支各调一次，用 identity/appearance/hair/clothing 等拼摘要，**用户手写描述不动**。

- **摆姿势：默认档 + 小幅度关节微调 + 复位 + 调整球面（#216，2026-12-11 夜）**：用户要求「人物姿势设立几个默认方便切换，关节节点只用于小幅度调整（大幅度容易把人搞畸形），要有关节复位，拖动时别只显示一个点，要张开一个透明的调整球面」。
  - **姿势档从 4 个扩到 8 个**：`rest / turn / step / wave` 之外新增 `sit（🪑 坐姿）/ lean（🚏 扶杆）/ look（📱 低头看）/ talk（💬 说话）`，加 `POSE_LABELS` 统一文案；顶栏 8 个按钮会挤爆，改成一个 `<select>` 下拉（选中即 `setPose`，并清掉对照图与拖动提示）。
  - **关节只给小幅**：`MAX_DRAG` 70°→**45°**，新增 `WARN_DRAG=32°`；拖动提示分三档（`head 12°` / `… 38° · 接近上限` / `… 45° · 已到小幅度上限（再大交给姿势档）`）。口径就是"手拖只修形，大动作换档"。
  - **拖动时张开调整球面**：按下关节手柄时在被抓那颗球上生成半透明玻璃球（`SphereGeometry(1,24,16)`，`0x5aa9ff` / opacity 0.10 / `depthWrite:false` / `depthTest:false` / `DoubleSide`）+ 三个正交环（`TorusGeometry(1,0.008,6,64)`，opacity 0.42），尺寸按该手柄世界半径 ×5，`lookAt(camera)` 让环面朝相机，被抓手柄同时 `scale 1.9` 高亮；松手复位并隐藏。这样拖角度时能看清"现在是绕哪个轴在转"。
  - **复位两条路径**：①双击任意关节 = 单骨回 `restQ`（提示「xxx 已复位（双击）」）；②顶栏「↺ 关节复位」= 全部骨回 `restQ/restP` 再重放当前姿势档（只撤手调、不动预设）。
  - **坐姿档第一版是错的，而且是两处错**（截图归档 `docs/screenshots/110_pose_sit_calibrated.png`）：
    - **下沉压错了骨**。这套 MPFB 骨架的节点命名是"反的"——`hips` 实际是脊柱链尾（`root→spine05→chest→spine03→spine→hips→neck→head`），真正的髋关节在 `pelvis.L/R`（`root` 的子节点）。第一版对 `hips` 做 `__drop`，等于只把上半身塞进骨盆：实测头 1.567→1.148、腿一步没动，画面看着像"人塌了/深蹲"。改为压**骨架根 `root`**（找不到再退 `hips`），世界坐标下压再用父矩阵反算回局部。
    - **大腿旋转方向写反了**。实测 `thigh +62°` 是**向后踢**（膝从 z=-0.008 跑到 -0.363）。正解：大腿 **-90°（水平前伸）**、小腿 **+90°（垂直向下）**、整体下沉 **0.42m**。
    - **校准方式不再靠肉眼**：临时脚本读 GLB 的 node 树在 Python 里跑一遍 FK，输出关节世界坐标——修正后 **髋 0.48 / 膝 0.494 / 踝 0.074**（站姿踝高 0.07），即大腿水平、小腿垂直、双脚正好落地，是标准落座；手臂角度也是 FK 搜出来的（`upper_arm ±40°` 内收 + 肘 0°，手落到 `(0.19,0.56,0.29)` 的大腿上）。脚本 `_t_pose_check.py / _t_pose_sit.py` 是临时件，未入库。
  - **真机验证**：内置浏览器进「资产 → 陈默 → 🧬 环绕 MPFB 人体」，姿势下拉切 `🪑 坐姿`，视口里是躯干直立、大腿水平、小腿垂直、双手搭腿的落座；同一视口里 45° 上限提示、调整球面、双击复位、`↺ 关节复位` 均可用（上一轮已在第 14 镜 previz 实测过球面与上限文案）。

- **女角色被锁男声：音色自动分配的「性别兜底」错了（#215，2026-12-11）**：用户贴配音页截图——林晚是 25 岁女性（资产图 + identity 槽位都写着 `female`），配音却分配了「云希 · 阳光青年（男主常用）」。
  - **根因**：`pick_free_voice()` 在 `guess_gender()` 判不出性别时走的是 else 分支（**男组优先**）。而拆解自动发现角色的描述永远是占位文案「剧本新角色（拆解自动发现，需补全槽位）」，一个性别词都没有——于是 P9 两个角色按顺序落进男声组：陈默拿走云健，林晚拿走云希。
  - **为什么没被拦住**：这条分配发生在「拆解建占位角色」那一步，`set_character_voice` 的性别强校验只管手动改音色；占位行的 `description` 后来补了 identity，但 `prompt_json` 更新并不复核音色（`同名已存在` 分支只回填提示词），错锁一路留到配音页。
  - **修法一：判不出性别就不分配**。`pick_free_voice()` 遇到 `guess_gender()` 返回 None 时直接返回 `""`，不再「默认男声」——空着会被配音前的说话人校验拦下来提醒选；错锁则会一路念进成片。新增 `exclude_character_id` 参数，纠偏时不会把自己的旧音色当成占用。
  - **修法二：拿到 identity 时反向纠偏**。新增 `voice_service.reconcile_voice()`：只在「明确判出性别 且 与现锁音色相反」时换同性别空闲音色，同性别/判不出/换不到都一律不动，绝不覆盖用户手动锁过的值。挂在 `资产确认/槽位回填` 的「同名占位行回填」分支，结果记进 `created["voice_fixed"]`。
  - **修法三：出配音前再拦一道**。`generate_episode_voices()` 在缺失音色校验之后加性别冲突检查：台词角色的锁定音色与其 `description + prompt_json` 判出的性别相反时，直接抛错并列出「XX（当前音色，应为女声/男声）」，不让它静默进入成片。
  - **P9 数据修复**：林晚 `zh-CN-YunxiNeural` → `zh-CN-XiaoyiNeural`（晓伊 · 年轻少女感），走 `POST /characters/10/voice` 的正规校验路径；配音页实测三行变为「晓晚(旁白) / 云健(陈默) / 晓伊(林晚)」。
  - **旁注**：`_missing_voices()` 目前没有任何调用点（历史遗留死函数），真正的拦截在前端「未全部锁定不能生成配音」+ 上面新增的后端校验。

- **previz 换成角色真身 + 视口内直接摆关节（#214，2026-12-11 深夜）**：用户先问"之前给我看的人物模型都是第一张图，为什么实际的变成了第二张"，随后拍板"previz 里换人（推荐）"，并要求**在 previz 的 3D 视口窗口里就能看到关节拖拽把手和线控运镜入口**，不用回导演台。
  - **两套子系统的区别要讲清**：第一张是**角色资产**（MPFB 素体 / 着衣 GLB，P9 陈默 = 素体 794 `p9_c9_mpfb_60696_.glb` / 着衣 796 `p9_c9_dressed_06177_.glb` 7.98MB）；第二张是**镜头级 previz**里的体块替身（`primitive_cylinder_add` 圆柱身 + 方肩 + 球头）。上一轮按用户要求"用 Blender previz 替换白模"后，分镜页 3D 视口读的是 previz 场景 GLB，所以看到的是替身——此前拿 MPFB 产品图当"对比图"却没说明两者不是同一物件，表述有问题。
  - **后端塞真人**：`build_params(..., bodies=None)` 新增 `bodies`（角色名→GLB 路径，Blender 端不查库）；新增 `aim_z` 按景别给（特写/近景 1.50、中景 1.20、全景/远景 1.05）——真人 1.72m，特写还瞄 1.05 整颗头出框。`_SCRIPT_PEOPLE` 重写：`place_human()` 走 `bpy.ops.import_scene.gltf`，只认骨架下的网格、缩放到 1.72m、脚底落地、统一 `TONE["body"]`，导入失败自动退回圆柱+球体替身（previz 绝不因缺资产渲不出来）；`BODY_YAW=math.pi` 才是正脸（0 是后脑勺）。新函数 `shot_service.previz_bodies()`：从 `characters_json` 取名 → 优先着衣 GLB 再退 MPFB 素体，只接受真实存在的文件。
  - **GLB 导出必须 `export_apply=False`**：打开"应用修改器"会把骨架形变烘进网格，视口的关节把手整根消失。
  - **站位从 ±0.75 收窄到 ±0.55**：座椅块占 |x| 0.68~1.18，原来人是埋在座椅里的（块状替身时代被圆柱形状掩盖，换真人后 0.45m 肩宽就整块被挡）。
  - **两个真机坑**：①着衣 GLB 里混着一个遗留 `Icosphere`（半径 1m），按全部网格算包围盒 → 高度 2.0 → 人缩到 0.86 倍且被拉偏；改成只认 armature 底下的网格，杂物体 `hide_render/hide_viewport=True` 且不进包围盒，修后实测 `H=1.737 / S=0.99`。②`tgt.location = (tx, ty, P.get("aim_z") or 1.05) + P["cam_dz"]` 元组加浮点 → `TypeError`，把 `+ cam_dz` 括进去。
  - **前端视口内摆姿势**：`MeshViewer` 新增 `onOpenRig`、`bonesFound`；把手与姿势按钮的开关从"看是不是角色视口"改成 `rigged = isBlender || isMpfb || bonesFound`，previz 里只要 GLB 带骨就自动出现，`POSE_TABLE` 对 previz 复用 `MPFB_POSE_PRESETS`（同一套 137 骨）；头部最右多一个「🎛 线控运镜」，点一下关 previz 视口直接打开该镜导演台。底部提示按"有人在/没人在"分三档。
  - **视口取景改成按人取景（不这么改等于白换人）**：previz 场景要把 11m 车厢归一化到长边 2 个单位，真人只剩约 0.31 个单位；原来按"整个场景"取景，人就是中间一小撮，19 个固定 0.02 世界半径的橙球叠成一坨把真人整颗盖住。改为有骨架时中心取髋-头中点、机位距离按髋头距 ×3.0 反算，把手半径也按髋头距给（×0.09）而不是写死——改完四镜（s11~s14）在真机上都是"全身入画 + 关节球可辨"。
  - **机位方向是试出来的**：`+z` 是车厢内走道侧，`+x` 一大就穿到外墙外（此时 body 被墙挡住、只有 `depthTest:false` 的把手还亮着，看着像"人没了"）。定版偏移 `(0.45R, 0.42R, 1.0R)`。
  - **真机**：API 重出 s11~s14（任务 1102~1105 全 done），`p9_s14_previz_00004_.png` 为正脸特写、`p9_s14_previz_00004_.glb` 8,102,416 B（meshes 47 / skins 1 / joints 137）；内置浏览器实测第 14 镜视口「GLB 网格 · 7.7MB」+「🖐 关节 / 🧍 站姿 / ↩ 转头 / 🚶 迈步 / 🙋 抬手 / ▶ 自转 / ⟲ 复位 / 🎛 线控运镜 / ⬇ GLB / 关闭」全套按钮，橙色关节球落在真人身上。
  - **遗留**：s11 的角色「林晚」没有任何 MPFB 人体/着衣资产，`previz_bodies` 返回空，该镜仍走块状替身。

- **线控运镜：运镜从形容词升级成可执行机位轨迹（#213，2026-12-11 夜）**：用户「增加线控运镜模块」——原来 `camera_move=推` 只是个词，模型自己发挥；现在每镜可以挂一份数值化 spec（起/落距离、机位高度、横移、环绕角、焦距、时长、缓动、手持抖动），先在 Blender 里渲一条逐帧机位预览片验走位，确认后再把精确数值写进提示词。
  - **新模块 `camera_rig.py`**：12 个预设（`track_in` / `track_out` / `lateral_left` / `lateral_right` / `crane_up` / `crane_down` / `orbit_left` / `orbit_right` / `push_zoom` / `hold_push` / `handheld_follow` / `whip_pan`），数值按车厢 2.55m 宽标定、横移只给 ±1.2m（再多就穿墙）。`normalize()` 做夹取，`duration=0` 表示跟随镜头卡时长（1–8s）。
  - **预览片不是"大概很像"，是逐帧算的**：`render_preview()` 拼 `HEAD+SCENE+PEOPLE+_ANIM` 跑 Blender headless，位置在 Python 里按帧算再写关键帧——不交给 F 曲线，保证片子里的缓动和提示词里写的是同一套数学。5 种缓动（含 `hold_then_move` 前 45% 静止），手持抖动用双频正弦，AA 降到 `'5'` 提速。
  - **前置重构（关键，别把老 previz 改坏）**：`blender_previz._SCRIPT` 拆成 `_SCRIPT_HEAD` / `_SCRIPT_SCENE` / `_SCRIPT_PEOPLE` / `_SCRIPT_STILL` 四段再拼接。用 AST 比对 `git show HEAD:` 的原文，确认拼接结果与拆分前**逐字节相等**（中途差一个空行，补上才放过）。
  - **提示词侧整段让位**：`script_service._camera_motion_seg(..., rig=)` 有 spec 时整段替换成 `camera_rig.prompt_en()`，避免 "dolly in" 和精确数值重复；动机句仍追加。拆解与重组装两个入口都接了。
  - **字段回写要条件化**（真机踩出来的）：把 spec 套到镜头上时，**只有距离真变才回写 framing、只有变焦才回写 focal_length**。第一版无条件回写，一条纯环绕（距离 3.2m 不动）把 s2 原本的「特写」改成「中景」、把写死的 50mm 覆盖掉。
  - **另外两个真机 bug**：①Blender FFMPEG 把 filepath 当基名并**追加帧范围**（`..._00001_0001-0096.mp4`），按 `.mp4` 精确名 glob 找不到，改成 `glob(base + "*.mp4")` 再改名，错误信息改 stdout+stderr 合并（原先前置 TBBmalloc 警告会把真堆栈挤掉）；②`_rig_response` 把中文景别直接塞进英文提示词，出现 "start framed as 特写"，模块内加 `_FRAMING_EN` 自行归一。
  - **DB / API**：`shots.camera_rig_json` / `camera_rig_video` 两列；`GET/PUT /shots/{sid}/camera-rig`、`POST …/preview`（建 `camera_rig` 任务）、`POST …/apply`（写字段 + `needs_end_frame` + 整集 reassemble，重算失败只回 warning 不回滚字段）、`GET …/camera-rig-file`；任务类型 `camera_rig`，产物落 `data/projects/{pid}/rigs/`。
  - **前端**：导演台「运镜」下面挂 `CameraRigPanel`——12 个预设 chips、俯视路径图、12 个滑块、缓动下拉、保存 / 预览走位 / 写入运镜三个按钮、任务轮询与 `<video>` 回放；镜头卡 header 多一个「· 🎛 线控」标记。俯视图改成**按轨迹最大半径自适应缩放**并采样 24 点画弧线，原来固定 6.2px/米时 3.2m 环绕的两个点几乎叠在一起看不清。
  - **真机**：s1 `track_in` 4s（261,898 B）、s2 `orbit_right` 55° 4s（184,442 B）各跑通一条；内置浏览器实测导演台面板渲染、s2 header 出现 🎛 标记、俯视图起/落分明（1 米 ≈ 9.0px）。冒烟对 s1 的字段改动已还原并重算 22 镜提示词。：用户四条口径一次落地——①胸肌再压一层；②206 骨值不值得；③服装走 MPFB 自带衣库；④SAM3D 素体彻底下线。
  - **胸肌压平（1b 段）**：`create_human` 之后、`add_builtin_rig` 之前，用 `TargetService.target_full_path` + `load_target(human, tp, weight=w, name=tname)` 叠负向 target，最后 `bake_targets(human)` 烘进网格。**必须先 bake**：留 shape key 导出会变成 GLTF morph target，权重和姿势都不稳。
    - 第一版（0.7，四条约 target 含 `nipple-point-decr` / `nipple-size-decr`）胸是平了，但乳晕周围留一圈明显的"圆盘 / 垫圈"边；缩乳头那两条就是元凶，**不要用**。
    - 对比后定版：`breast-volume-vert-down`×1.0 + `breast-dist-decr`×0.6（体积 + 收外扩，不缩乳头），胸廓平、乳头自然凸起、没有垫圈边。`DEFAULT_PARAMS.chest_flatten = 0.8`。
    - **副作用（意外收获）**：bake 掉 shape key 后 GLB 从 **4.86MB 降到 0.94MB（-80%）**，面数顶点数不变（13,378 面 / 13,380 顶点），姿势预览依旧干净——旧那份体积里一大块是 `create_human` 遗留的 morph targets。137 骨本身不占体积，不用裁。
  - **206 骨？没必要**：137 骨是 MakeHuman 的**变形骨**（手指三段、下颌、眼睛、表情肌），206 是**解剖骨**（肋骨、颅骨缝、听小骨这类对动画毫无意义的骨）。GLB / 游戏管线惯例 40–80 变形骨就够，往上加只增加体积和权重成本，动作不会更好看。
  - **着衣改走 MPFB 衣库（2b 段）**：`garments` 参数 + `HumanService.add_mhclo_asset`。**顺序是硬约束**：必须在**删 helper 顶点之前**套衣服，mhclo 的顶点索引对着"带 helper 的原始 basemesh"，先删顶点再 fit 会整体错位（与绑骨那个坑同源）。`set_up_rigging=True, import_weights=True` 让衣服跟着同一副骨架蒙皮；每件独立对象，命名 `clothes_<键>` / `hair_<键>`，前端按关键字上色、按 `body_skin` 区分素体与衣层。
  - **选款要打分，不能取"最短文件名"**：shirts01 里带 shirt 的有 T 恤、polo、老头衫。"crude" 是低模占位款（-40），反性别款直接排除（男身套女装会顶破胸口），`polo` 略加分（更像衬衫），最后才用名字长度兜底。陈默这身命中 `namuhekam_male_polo_shirt`——衣领、短袖、下摆全部贴合，2189 顶点。
  - **衣库包的 URL 形态（上一轮全 404 的真因）**：不是 `/asset_packs/<pack>_cc0.zip`，而是 `/asset_packs/<pack>/<pack>_cc0.zip`。另外两个源速度差 10 倍：`files2.` 约 10–12 KB/s（探速 2MB 就要 200 秒，足以把整条队列堵死），`files.` 约 100–230 KB/s。现在探速只取 300KB，主源优先。
  - **SAM3D 彻底下线**：删 `generate_character_body_base`（留抛错 stub 认人）、删 `POST/GET /characters/{cid}/body-mesh` 三个端点、删任务分发表里的 `character_body_base`、`latest_character_body_base` 恒返回 None（给历史 `body_base: true` 老资产和旧前端书签一个干净空态，而不是 404）、`body_mesh_id` 恒 None；`generate_character_blender_mesh` 的 `source` 去掉 `body`（默认改 `white`），要干净人体直接走 MPFB（自带 137 骨与权重，不需要再后处理绑骨一遍）；`garment_layers.py`（程序化衬衫/围裙/鞋/发的 572 行）**整个删除**——它的坐标是按 SAM3D 1.662m / Y-up 素的调的，换 MPFB 1.72m 后每层都要重标定，而衣库已经能给出带领带袖的真衣服。需要考古从 git 历史取。
  - **「分层服装白模」改名「着衣白模」**：后端 `generate_character_layered_mesh` 改成"复用角色 MPFB 人体的 body_params 重新生成人体 + 套衣库"，前置条件从"有素体"改成"有 MPFB 人体"；前端按钮、空态文案、重算提示、`MeshViewer` 文案一并对齐，`body_mesh_id` / `🧍 人体基础网格` / `meshKind='body'` 分支全部移除。

- **角色白模从 SAM3D 换 MPFB：参数化基座 + 137 骨标准骨架（#211，2026-12-11 夜）**：用户"换成 MPFB"，指的就是 Blender 里的 MakeHuman 参数化人体生成器——不再拿设计板图去拟合体块，而是按性别/年龄/肌肉/体重/身高直接参数化生成，代价是通用脸、服装要另做（用户已接受）。
  - **环境**：MPFB 2.0.18 装进 Blender 4.2.23（`bl_ext.user_default.mpfb`），新服务 `blender_mpfb_body.py` 内嵌脚本调 `HumanService.create_human` / `add_builtin_rig`，只用 Blender 自带能力，不加模型、不占显存。
  - **四个坑（每个都表现为"看着像没生效"）**：
    1. **性别反了**：原实现写 `.mhm` 再 `human_from_mhm`，那条路只认 MakeHuman 的文本行（`macrodetails/Gender male-0.500`），不认简单 JSON，于是永远拿到默认中性体型。改成 `create_human(macro_detail_dict=macro)` 才真正落参数。**gender 语义：0.5 中性，>0.5 偏男，<0.5 偏女**。
    2. **摆姿落到错误骨架**：`human_from_mhm` 会自带一副 163 骨骨架，我们又 `add_standard_rig` 建了第二副 137 骨的，`next(o for o in bpy.data.objects if o.type=='ARMATURE')` 拿到的是错的那副，改名和摆姿全落空（四张预览字节数几乎相同）。改成用 `add_builtin_rig(...)` 的**返回值**当骨架，其余 armature 全删；rig 名必须用 UI 默认档 `default_no_toes`。
    3. **手臂撕成膜 / 多出一条胳膊**：真凶是**先删顶点再导权重**——MPFB 按**顶点索引**对齐权重文件，先删 5,778 个 helper 顶点（`HelperGeometry` / `JointCubes` 组）导致索引整体错位，权重绑到邻居身上。改成**先绑骨 → 再删 helper 顶点 → 再删非最大连通块 → 再删 MASK 修改器**。
    4. **姿势角度方向**：`pb.matrix` 直接左乘世界旋转会把骨头甩到远处（拉成龙），绕世界轴四元数大概率变成绕骨轴扭转（手臂压成带子）。回到**骨骼局部 XYZ 欧拉角**：X 正角 = 抬肢向前，Z 正角 = 左右转；第二段骨（`upperarm02` 等）自动跟随，不要叠角度。
  - **高度归一**：`arm.scale` 后再按实测高度补一次（bound_box 有缓存，1.72 会落到 1.7144），最后 `location.z -= zmin` 落地；人体是骨架子物体时**只缩骨架**，两边都缩会变 k²。
  - **产物**（陈默，任务 1094 → 资产 793）：13,380 顶点 / 13,378 面 / 137 骨 / 1.72m，`rig: mpfb_standard`，GLB 4.86MB + 四张 Workbench 姿势图（站姿 / 转头 / 迈步 / 抬手，抬手是右臂抬起屈肘、手到耳侧，解剖正确无撕裂）。**遗留小瑕**：胸肌处仍有轻微隆起（cupsize 0 的残余）、脸是通用脸。
  - **接口**：任务类型 `character_mpfb_body`，`POST/GET /characters/{cid}/mpfb-body`（body 可带 gender/muscle/weight/age/target_height）、`GET /characters/{cid}/mpfb-body-file`、`GET /characters/{cid}/mpfb-pose/{pose}`；资产列表多一个 `mpfb_mesh_id`，`latest_character_blender_mesh` 加 `not mpfb_body` 防两版串号。
  - **前端**：角色卡加「🧬 MPFB 人体」（有资产时显示「环绕 MPFB 人体」），`MeshViewer` 支持 `meshKind='mpfb'`——四档姿势改走 `MPFB_POSE_PRESETS`（X 轴抬肢、Z 轴转身），关节把手与「🖐 关节」「🖼 对照」一并放开给 MPFB，header 显示「137 骨（MakeHuman 标准骨架）」。
  - 真机验证（内置浏览器 1383×1243）：视口正常出人体、19 个橙色把手挂在骨骼上；点「🙋 抬手」右臂抬到位；拖关节命中 `neck` 显示 `neck 70°`、网格连续无撕裂。

- **摆姿从"四档预设"改成"鼠标直接拖关节"（#210，2026-12-11 傍晚）**：用户口径"动作能不能直接拖动关节节点调整，而不是以几个姿态来决定"，答案是能，且不做 IK 也能相当好用。
  - 实现：给 `DRAG_JOINTS` 里的 19 个关节各挂一个橙色小球（球体挂在骨骼原点，模型一动球跟着动，`depthTest:false` 保证不被身体挡住）。按下时记住该骨的世界朝向、父骨世界朝向、骨头当前指向和一块正对相机的平面；拖动时把"骨头指向 → 指针指向"的旋转乘到起始朝向上，再换算回父骨局部空间。**每次都从起始态重算**，不逐帧累乘，所以拖多久都不会积漂移。
  - 为什么不用 IK：这套网格是 voxel 重采样 + 自动权重的素体，没有手/脚的控制骨，IK 链要先改骨架（加 pole、加末端控制器），改完还得重新验权重。FK 单关节旋转在这个用途（摆一个姿势给首帧当构图参考）上够用，且不会出现"腿拉直的中间态把网格扯坏"。
  - 硬限 70°：和预设同一套口径（自动权重过 60° 开始拉丝），超了自动夹到 70°，右上角实时显示当前骨名与角度（`upper_arm.R 70°`）。
  - 与 OrbitControls 的冲突：`pointerdown` 命中关节后立刻 `controls.enabled = false`——OrbitControls 的 `onPointerMove` 首行就检查 `enabled`，等于取消这次环绕；松手恢复。没命中关节时 `pointermove` 只做悬停判定（cursor 变 `grab`），不影响正常环绕。
  - 预设保留但降级为"快捷起手"：站姿/转头/迈步/抬手四档还在，点完可以继续拖。命中判定只认关节球，所以"点在空白处"仍然是转视角。
  - 顺带修 header 换行：按钮多到把「关闭」挤到第二行，改成 `flexWrap:nowrap` + 横向滚动。
  - 真机验证（内置浏览器，1383×1243）：把鼠标贴到关节上 cursor 变 `grab`、网格扫描命中 16 个把手；模拟 pointerdown→move→up 拖动 `upper_arm.R`，模型手臂抬到接近水平、右上角显示 `upper_arm.R 70°`，肩部过渡干净。

- **角色白模接 Blender 第二步：后处理参数固化 + 绑骨 + 前端摆姿（#209，2026-12-11 傍晚）**：用户"现在做"之后的第二步三项，全部真机跑通。
  - **新服务 `blender_character_mesh.py`**：内嵌脚本走「导入 → 归一 1.72m → Voxel Remesh → Smooth → Decimate → shade smooth → 建 19 骨 → `ARMATURE_AUTO` 自动权重 → 权重和检测（不足则 ENVELOPE 兜底）→ 导 skin GLB → 渲四张姿势图」。`DEFAULT_PARAMS` 就是第一步选出来的保守档（体素 4mm / 平滑 3 次 0.30 / 目标 15 万面）。
  - **为什么素体也要 voxel remesh**：跳过重采样直接绑，Blender 报 `Bone Heat Weighting: failed to find solution for one or more bones`，手臂骨权重接近 0，摆姿势纹丝不动。重采样后抬臂 55° 干净、无拉丝。
  - **为什么只绑素体不绑外壳**：Hunyuan3D 的衣服体块双臂贴躯干、腋下与袖子连成一片，自动权重分不开——抬臂 62° 直接变面条、肩袖缺口；换"素体绑骨 + 外壳 DataTransfer 继承顶点组权重"（19 组权重成功转移、9.6 秒）同样崩。结论写进文件头注释：外壳只做 previz 体块与外观参考，不做可动角色。
  - **旋转轴口径**：绕骨骼局部 Z 是"摆动"、绕 Y 是"扭转"；`.R` 在 -X 侧，**外展要用正角度**，负角度是内收、手会插进躯干（第一版 wave 用 -45°/-62° 全是内收，误读成"抬起来了"）。幅度压 60° 内。
  - **任务/接口**：任务类型 `character_blender_mesh`，`POST/GET /characters/{cid}/blender-mesh`（`mesh_source` 三选 white/body/layered，默认 body）、`GET /characters/{cid}/blender-mesh-file`、`GET /characters/{cid}/blender-pose/{pose}`。产物登记为 `white_mesh` 资产并打 `blender_post` / `blender_rigged` / `mesh_source` / `pose_previews` / `bones` / `rig`，`latest_character_white_mesh` 加排除 `blender_rigged` 防两版串号。资产列表四个 mesh id 一并改成按 id 倒序——之前取最早版本，白模 id 停在错误版的 786。
  - **真机**：任务 1091 done，资产 791，299,998 面 / 149,996 顶点 / 19 骨 / `rig: auto_weights`，GLB 5.3MB，四张姿势图落 `data/projects/9/shots/p9_c9_body_pose_89130_*.png`。
  - **前端**：角色卡加「🦴 Blender 绑骨」（有资产时显示「环绕绑骨网格」），`MeshViewer` 支持 `meshKind='blender'`——四档姿势（🧍站姿 / ↩转头 / 🚶迈步 / 🙋抬手）、「🖼 对照」叠加 Blender 离线渲图、header 显示「19 骨」。
  - **踩的三个前端坑**（都是"看着像没生效"）：①`setPose` 在 GLB 还没加载时动 `root`，白屏；②GLTFLoader 的 `PropertyBinding.sanitizeNodeName` 不是把点换下划线，而是**直接把点删掉**（`upper_arm.R` → `upper_armR`），按 `_` 归一还是查不到，最后统一用"去符号转小写"的 `boneKey()` 建索引；③GLB 就绪前选过的姿势不会补，加 `poseRef` 在加载完成时补放一次。
  - 另外修「转头」预设：原先绕 Z 转，渲染出来是整个脖子往肩上折，改成绕 Y 扭转（头 32° / 颈 10°）才像回头；迈步幅度从 18° 提到 26°/20° 才在 3/4 机位看得出来。

- **修「全身 3D 白模」其实只出了半身：设计板裁切坐标还停在旧版式（#208，2026-12-11 下午）**：用户让拿陈默跑一次 Blender 后处理对比，结果一跑就露馅——所谓"全身白模"打开是**头肩**，没有腿。
  - 根因：`generate_character_white_mesh` / `generate_character_body_base` 里的裁切写死成中列 `(0.29..0.74) × (0.005..0.985)`，那是给旧版「左面部特写 + 右三视图」横幅算的。版式 2026-11-27 改成人物设计板之后，整条中列从上到下是三视图侧面、面部特写、一个表情头，**Hunyuan3D 拿到的根本不是一个人的全身**，只能重建出一颗头肩。坐标换了、用的人没跟着换。
  - 修法：新增 `_design_front_fullbody()`——在固定版式带 `(0.275, 0.045, 0.685, 0.395)` 内按三格等分，第一格取正面；格内只认 `灰度 < 170` 的描边与深色服装（浅灰底和米色纸底都不算），行投影按 `gap ≤ 25` 合并后取**最高的一整段**作为人物本体，「正面」那行标签刚好被隔开落在段外；列投影在该行范围内收紧左右边界。`_design_body_source()` 包一层兜底：检测失败就退回旧中列裁切，版式万一换回去也不会崩。
  - 实测（P9 陈默，设计板 1480×1250）：裁出 `480,191 → 586,417`，落盘 285×768 的正面整身，无标签无外框；重建 res 2048 / octree 256，产物从 1.78 MB（头肩）变成 2.15 MB（整身，12 万面 / 5.9 万顶点），Blender 渲图确认头、衬衫、西裤、皮鞋齐全，比例正常。
  - 同一个 bug 也影响「🧍 人体基础网格」——它走同一段裁切，之前 SAM3D 拟合的也是半身图。两处一起换成 `_design_body_source()`。

- **用 previz 顶掉白模：删掉两条假 3D 通道，3D 视口改读 previz 场景 GLB（#206，2026-12-11 午）**：用户口径"用 Blender previz 替换白模，然后把白模去掉，有影响告知由我决定"，看过影响面后选了「previz 直接导 GLB 顶替」。
  - 影响面先盘清楚：`asset_images` 里 `white_model` 0 张、`white_mesh`（镜头级）0 张、相关任务 0 条、磁盘 0 MB——这条通道写了三周，**从来没被真正用过**，所以删它没有存量数据迁移，也没有画布死链。
  - **previz 顺带导 GLB**：`blender_previz.py` 的 `_SCRIPT` 末尾加 `bpy.ops.export_scene.gltf`，包在 try/except 里（失败只 `print("GLB_EXPORT_FAILED", e)`，不连带丢 2D 图）。产物除了 `p9_sNN_previz_0000n_.png` 还多一个同名 `.glb`，`render_previz(..., glb=)` 缺省就取 `out.with_suffix('.glb')`。GLB 单独登记成 `AssetImage(kind='previz_mesh')`：图片资产要继续给"看大图"用，GLB 是给 3D 视口和下载用的，两者解耦。
  - **删掉的东西**（`shot_service.py` 摘 10 个函数，共约 340 行）：`generate_white_model` / `white_model_prompt` / `_whitewash` / `white_model_index` / `latest_white_model` / `_shot_white_assets` / `generate_white_mesh`（Hunyuan3D 单图重建）/ `_mesh_input_image` / `white_mesh_index` / `_white_mesh_assets` / `latest_white_mesh`，以及 `WHITE_DENOISE_DEFAULT` / `WHITE_POS_BASE` / `WHITE_NEG` 常量区。**保留** `_u2net_mask` / `_decimate_glb` / `_glb_stats`——角色的全身白模还在用。
  - **API 删 10 个端点**：`/shots/{sid}/white-model`(POST/GET)、`/shots/{sid}/white-file`、`/episodes/{eid}/white-models`(GET/POST)、`/shots/{sid}/white-mesh`(POST/GET)、`/shots/{sid}/white-mesh-file`、`/episodes/{eid}/white-meshes`(GET/POST)，以及 `_run_task` 里 `white_model` / `white_mesh` 两条分发、`db.py` 两条任务中文描述。
  - **新增 API**：`GET /shots/{sid}/previz-mesh`（meta：bytes / url / created_at）、`GET /shots/{sid}/previz-mesh-file`（`model/gltf-binary`，`Cache-Control: no-store`）。`previz3d_index` 每项多带 `glb` 和 `has_mesh`，前端一次拉索引就知道哪些镜能开 3D 视口。
  - **批量端点加两档筛选**：`POST /episodes/{eid}/previz3d?only_missing=1&need_mesh_only=1`。`only_missing` 只排没有 previz 的镜（原来是无脑全量重跑）；`need_mesh_only` 把"有 previz 图但没有 GLB"的旧镜也算进来——GLB 是后加的能力，存量老图必须重跑一次才带 3D 场景。返回值补 `skipped` 列表（带原因）。
  - **前端**（画布 `white` 节点保留 kind 名，语义整体转成 previz，避免历史画布文档失联）：`whiteSrc` 指向 `previz3d-file`、节点标签「白模」→「Previz」、连线标签「转白模」→「previz 体块」、节点内 ↻ 按钮改为派 `previz3d`、「✨ 铺满素材 / 🔗 自动连线 / 🧹 整理布局」的列序与文案全部改 previz、顶部「🧊 补白模」→「🧱 补 Previz」、分镜页与画布侧栏的「🧊 白模」按钮删除、「🌐 3D」变成"打开本镜 previz 场景 GLB"（没有就提示先跑 previz，不再入队重建）。
  - `MeshViewer` 镜头分支请求 `/shots/{sid}/previz-mesh`，GLB 下载名改 `shot_N_previz_*.glb`。角色的「🗿 全身白模」「👕 分层服装白模」「🧍 人体基础网格」三条**完全不动**（它们走 SAM3D / 角色设计板，与镜头白模不是一条链）。
  - 迁移实测：给 P9 跑一次 `need_mesh_only=1`，21 条任务串行约 1 分 40 秒跑完（s22 因昨天已重跑带 GLB 被 skip），**22/22 镜都有 previz 图 + 场景 GLB**，`/previz-mesh-file` 下载 196 KB、`Content-Type: model/gltf-binary`，旧 `white-file` 正确 404。
  - 中途踩的坑：一次性摘除脚本按"顶层 def 块"切，把 `latest_white_mesh` 的函数体尾巴和 `_previz_assets` 定义一起吞了，`pyflakes` 报 `undefined name '_previz_assets'`、`undefined name 'sid'`；改成按函数名 + 向上只吃紧邻 decorator 的方式重跑（先回滚 `.bak_white`）才干净。

- **Blender 真 3D previz 接入（#205，2026-12-11 上午）**：装本机 Blender 4.2.23 LTS 便携版，写成第三个 previz 通道，跑通端到端。
  - 与老「白模」的本质区别：`white-model` 是首帧洗灰的**假 3D**（几何照旧是画里的），`previz3d` 是**真几何**——Blender 里按镜头卡（景别 / 机位角 / blocking / 场景名）凭空搭一个粗略车厢、摆灰模人形、用真相机渲一张，**不需要先有首帧**。所以它能在开跑首帧之前就回答"这个机位装不装得下这两个人"。
  - 为什么选 Blender 不选 UE5：写实粒子和 `anime_2d` 画风不搭，8G 卡跑 Lumen 吃力，而 previz 只要体块、遮挡和站位。Workbench 引擎 + studio 光 + cavity，单张 1.2 秒，不跟 ComfyUI 抢显存。
  - 一路踩的四个坑，都记在代码注释里：①相机放在人物 -Y 侧，正好嵌进驾驶台内部，渲出整张纯灰；②Workbench 渲朝下的天花板面是纯黑，占掉半张画，改用两条灯槽暗示车顶；③`world.color` 和节点树 Background 是两个东西，只改节点会让顶部留一片近黑；④特写按 1.15 米贴脸拍，85mm 视野只有 32cm，整张就是"一板竖条纹"。
  - 构图规则：双人/三人镜机位按人数往后拉（`×1.5 / ×2.0`），竖屏水平视角窄，两人隔 1.5 米贴在 3.8 米处会各自顶到画框边；车厢只有 11 米退不开时按实际距离反算焦距（广角补距离），避免"全景一进车厢就变半身"。
  - 站位解析按**名字附近的方位词**判，不按出场序号：s9 的 blocking 是「陈默位于右侧前景，林晚位于左侧背景」，按序号硬分会把两人摆反。
  - 接口：`POST/GET /api/shots/{sid}/previz3d`、`GET /api/shots/{sid}/previz3d-file`、`GET/POST /api/episodes/{eid}/previz3d`（整集批量，全量入队——因为没有首帧门槛）；任务类型 `previz3d`，产物登记为 `asset_images.kind='previz3d'`，版本号自增不覆盖。分镜页加「🧱 Previz」按钮。
  - P9 实测：22/22 镜全部出图，队列串行约 40 秒跑完一整集。
- **没有资产图才用文生图：末档补「场景弱锚」（#204k，2026-12-11 深夜）**：口径再收一格——"没有资产图的才用文生图"。
  - 上一版（#204j）盘完还剩 12 镜走纯文生图，全是"纯物件特写"和"首镜无前序"。它们其实都有场景资产图，只是景别对不上、没被用上。
  - 新增第三档 **场景弱锚**：`denoise 0.93`，把场景资产图当 init。这个力度只借"同一个车厢的材质、光源方向、冷暖关系"，构图基本完全交给提示词——不锁构图，但能保证特写里的座椅纹路、车窗冷光、顶灯暖调跟全景是同一套。
  - 道具 init 放宽到"物件主体镜"：原来只给"画面里零角色"的镜，于是 s20（画面里只有一只握方向盘的手）又落回文生图。新增 `_prop_subject_shot()` 用 blocking 的**冒号前缀**判主体（`画面中央：半张被撕下的死亡登记簿` → 纸是主体；`陈默位于画面左侧，登记簿在右侧前景` → 人是主体），并加一道 `props_json` 非空校验，避免把登记簿的资产图锚到方向盘上。
  - 两个判定函数方向相反，故意的：`_obj_only_shot` 宽（含 hand/paper/screen 等物件词且无 face/eyes 就判物件，宁可牺牲人脸锚也不能拿脸帧去锚一只手）；`_prop_subject_shot` 紧（宁可不用道具图，也不能拿纸去锚人物特写）。
  - P9 实测：**22/22 全部有 init，零文生图**。4 镜近景锚（s2/s5/s12/s17/s21 → 实为 5 镜）、4 镜场景强锚（s6/s9/s18/s19/s22）、1 镜道具主图（s4）、其余 12 镜场景弱锚 0.93。
- **只要有构图锚就走 img2img，不再每次重掷（#204j，2026-12-11 深夜）**：用户口径"有参考图或首尾帧的情况下，应该用 img2img 的方式，而不是文生图"。
  - 现状盘了一遍：末帧生成、`chain_from_prev` 接力、`keep_composition` 重刷、全景场景锚、器物镜道具锚本来就走 img2img；真正漏的是**中景**和**近景/特写**——它们即使有资产也走纯文生图，空间关系和脸每次重掷。
  - **中景纳入场景锚**：`scene_init` 的景别白名单从「全景/远景」扩到「全景/远景/中景」，中景用 `scene_denoise_mid`（默认 0.92）——环境只当空间骨架，人物占比更大需要更强的重画力度。
  - **近景/特写用"同角色同景别锚"**：场景主图那种大视角喂进特写会锁成"空镜 + 一颗头"（2026-12-07 老坑），所以换成取**同片、同角色、同景别档、`qc_status=pass`、序号更早**的那张首帧当 init，denoise 0.60。脸/发型/服装/画风都是既定值，模型只要按本镜提示词改动作、光位、景别。
  - 三重限制压风险：单人镜才用（多人走合成通道）、同景别档（特写只找特写、近景只找近景）、只往前找不让后面的镜倒灌。
  - 排除"纯物件镜"（`_obj_only_shot`：命中 hand/paper/screen/steering wheel 等物件词且没有 face/eyes 表情词）——否则"手按方向盘"会锚成一张脸。判定**故意偏保守**：误判成物件镜只是降级回文生图，误判成人物镜会直接出脸。
  - P9 实测分档：4 镜走场景锚（s6/s9/s18/s19/s22），5 镜走近景锚（s2/s5/s12/s17/s21），其余 13 镜是纯物件特写或首镜无前序，回退"文生图 + 角色参考"（#204i 已保证这条路一定带参考图）。
- **首帧换脸根因：img2img 分支从来没喂过角色参考图（#204i，2026-12-11 深夜）**：用户反馈"P9 的角色资产和分镜里的人脸完全不像"。
  - 排查方法：三张图并排看——角色设计板的「面部特写」（国字脸、粗眉、方下颌）、s1 首帧（近景单人，脸基本对得上）、s22 首帧（全景，眉毛变细、下颌收窄、是另一张脸）。
  - 结论：**问题不在脸锁图本身，而在"哪条分支用了它"**。`generate_shot_frame` 有两条出图通道：
    1. 文生图（`char_portrait_qwen.json`）：参考图通过 `TextEncodeQwenImage21.images` 编码进序列，单人喂 [脸 + 立绘]、多人喂每人一张脸 —— s1 这类近景走这条，脸是对的。
    2. img2img（`char_qwen_img2img.json`）：全景/远景镜用场景资产图当 init（`scene_denoise` 0.85）锁死车厢空间，**但这条分支里一行参考图代码都没有**，人物纯靠提示词自由发挥。s22 是全景，于是场景/隧道/车灯全对，人却是模型自己编的脸。
  - 这是 #75「场景锁定分支抢跑绕过 IPAdapter」的复发，只是实现从 SDXL IPA 换成了 Qwen 参考图。
  - 修法：参考图注入抽成 `_inject_ref_nodes(wf, comfy, refs)`（动态追加 `LoadImage` 节点 + 写 `images` / `resolution=0`），`_qwen_t2i` 与 img2img 分支共用。img2img 分支按出场人数取参考：单人 [脸, 立绘]，多人每人一张脸，再过 `_keep_project_refs` 做项目归属校验。
  - 单测：注入 3 张后 `images` 为 `image_1..3 → 节点 20/21/22`、`resolution=0`、init 的 `LoadImage(9)` 未被覆盖、引用完整。
- **顺带修掉一个隐患：全景多人镜被场景 init 抢跑（#204i，同日）**。`scene_init` 的触发条件只看"镜头景别是全景/远景"，不看人数。多人全景一旦走了 img2img，就绕开了「先出单人再合成」那条唯一能保证两人各自脸的通道（合成路径的参考序列是 单人A + 单人B + 场景 + 道具）。现在条件里加 `_nchar_all < 2`：**单人全景照旧锁场景，多人全景交给合成通道**。
- **混拼改裁切填满 + 基准画幅取最大段（#204h，2026-12-11 夜）**：短镜头落到 LTX 后，成片里会同时存在 448×768（LTX）和 544×960（H3）两种画幅。
  - 原来走 `scale=decrease + pad`，1% 的画幅差会在左右各留约 9px 黑边，竖屏成片里很显眼。改成 `scale=increase + crop` 裁切填满：先把画面放大到两个方向都覆盖基准画幅，再居中裁掉多出来的部分，边缘各让出 3.7%，没有黑边。
  - 基准画幅也从"取首段"改成"取面积最大的段"——否则 LTX 短镜要是排在第一镜，整片会被压到 448 宽，H3 的 544×960 全白瞎。
  - 实测：544×960 的 s1 + 448×768 的 s20 混拼，输出 544×960、6.33 秒、满屏无黑边（抽帧确认主体完整）。
- **室内天气闸门改成「按位置判」，不再一刀切（#204g，2026-12-11 夜）**：用户给了明确口径——车窗外/后视镜里的雨、车门被撞开灌进来的风、隧道尽头红灯前的雨幕，都是正常叙事，不该被清洗。
  - 原来 `weather_gate` 的规则是"室内镜一律摘掉降水与湿身词，包括窗外雨"，理由是模型分不清窗内窗外。这条对 P9 误伤了：s22 的 `rain curtain`（隧道口）、s6 的车门灌风全被当成"车厢里下雨"。
  - 现在改成**分句粒度判位置**：一句里只要点了车窗/窗外/玻璃上/后视镜/镜中/车门/车外/车顶/隧道口/隧道尽头/远处，或英文里出现 window/windshield/mirror/door/outside/beyond/glass/tunnel/exit/distance，整句原样保留。
  - 没有遮蔽物的室内降水照旧摘（`rain falling through the whole shot`、`soaked shoulders`、`车厢里飘着雨丝`），那才是"客厅里下雨"的真问题。
  - 英文词一律带词边界：`indoor` 里的 door、`outdoor` 里的 door 不能被当成"门"。
  - 副作用修正：`scene_logic` 的 R1 体检复用同一个函数，自动继承新口径；全片审计从 2 镜告警降到 0（s6/s22 不再误报）。
- **LTX 设为「短镜头优先档」（#204f，2026-12-11 夜）**：用户拍板短镜头交给 LTX。
  - 规则：没有显式 `model_key`、没有 `prefer_tier` 的视频任务，时长 ≤ `models.ltx_short_shot_max`（默认 3 秒）且 `vfx_type` 为空/none 且已有首帧 → 走 `vid_ltx23_distilled`；其余仍走 `default_video`（H3）。
  - 为什么排除特效镜：LTX 是 distilled `cfg=1`，模板里没有负向通道，粒子/光爆这类容易糊成一片，交 H3 更稳。
  - 为什么不碰 `prefer_tier`：那是"我要低/中/高档"的语义，代表用户主动点名档位，自动分流不该抢。
  - 实测依据：同一个 s20 首帧，LTX 90–120 秒；H3 330 秒起，5 秒全景镜 45 分钟（`_t_204_wait` 全程记录）。省的是换页时间，不是画质降级换速度。
  - 落地：`shot_service._auto_video_model()` + `shot_generate_video` 选档处改调用；`data/settings.yaml` 加 `ltx_short_shot_enabled: true` / `ltx_short_shot_max: 3.0`；后台配置「模型」页补「LTX 视频长边」「短镜头优先档（秒）」两个可调项（填 0 即关闭）。
  - 分流自测 7 例全对：3 秒普通镜→ltx、5 秒→h3、3 秒特效镜→h3、显式点名 H3→h3、指定 prefer_tier→None（交档位语义）、params 覆盖 duration=2→ltx、无首帧→h3。
- **成片丢掉整条环境音 + 三处台词解析错位（#204e，2026-12-11 傍晚）**：
  - **bug：成片是"画面在下雨、声音是干的"。** `export_final` 拼接三路（`-c copy` / concat demuxer / concat filter）全都 `-an`，把视频母版做成无声，混音阶段只混台词、BGM、贴片音——H3 和 LTX 原生出的雨声、雷声、引擎声一次都没进过成片。修法：新增 `_build_ambient()`，按镜头顺序逐段取 `a:0`，统一 44100/stereo，`apad`+`atrim` 掐到该段时长后 `concat` 成一条与成片等长的音轨；静图段/转场段没有音轨就用 `anullsrc` 补等长静音（不补会让后面的音轨整体前移，台词全错位）。这条音轨作为一路进 `amix`，音量默认 0.6、台词区间轻闪避 -6dB（比 BGM 的 -12dB 轻，环境音是氛围不是干扰）。全段都没音轨时直接返回 None，老 wan21 无声片行为不变。
  - **闪避表达式抽成 `_duck_gain_expr()`**：BGM 和环境音共用同一套 volume 表达式（区间内压增益、进出各 100ms 斜坡），不再复制粘贴。实测三路 amix（台词 + BGM + 环境音）能过 ffmpeg。
  - **台词解析三处错位**（跑 TTS 时才暴露，8 条台词先报了"【旁白】音色未锁"）：
    1. `【字幕】（林晚）：上车了，陈司机。` —— 前置标注 `【字幕】` 里是汉字，旧正则的前缀位只吃非汉字，整行掉进旁白分支，林晚的台词被旁白音色念掉。现在解析前先剥 `【…】`。
    2. `（林晚）：…` 这种"括号包名字"的写法，旧正则要求名字后紧跟冒号，被右括号卡住也掉旁白。正则改成允许 `（名）：`。
    3. `广播（女声）：…` 逼着用户去建一个叫"广播"的角色资产才能配音。新增 `VOICE_ALIAS`（广播/电视/收音机/系统/画外音/字幕/对讲机…）统一走 `project.narrator_voice`；真人物名缺音色仍然硬报错（音色必须锁死这条不变）。
    4. `（画外音）欢迎回家，陈默。` 无冒号归旁白，但括号标注被当成台词念出来。无冒号行现在先剥开头的 `（…）` 标注。
  - **语气表补词**：拆解实际产出的"惊恐/震惊/恐惧/慌乱/绝望/嘲讽/虚弱"之前全落默认档，念出来像平静陈述；补进 `TONE_MAP`。
  - P9 实测：8 条台词全部出片（`p9_e6_s*_vo0.mp3`），"【字幕】（林晚）"归到林晚、"广播（女声）"归旁白、画外音标注不再被念。
- **s22 体位与动作互相矛盾 / LTX 768 定档 / 22 镜音轨补齐（#204d，2026-12-11 下午）**：
  - **bug：体位字段和动作描述打架。** s22 的 `posture_json` 是 `{"陈默": "sit"}`，`subject_action` 写的是「陈默静止站立在驾驶座上」，组装后首帧提示词里 `wide shot, sitting, Chen Mo stands still in driver seat` 并列出现，模型只能折中——出图既不像坐也不像站。根因是 `posture_json` 来自拆解阶段的硬字段，`subject_action` 是后续细化改的，两者从来没做过对账。修法：`script_service.py` 加 `_POS_STRONG` 明确动词短语表（起身/站起/坐下/落座…）与 `_detect_strong_posture()`，在 `_norm_posture()` 末尾用动作里的**明确**动词短语覆盖字段标注，且只覆盖主角（多人镜各角色体位不同，同一段文字套全员会串味）。单测 `_norm_posture({'陈默':'sit'}, ['陈默'], '…站在驾驶位…', '…静止站立在驾驶座上…')` → `{'陈默': 'stand'}`。修复后 s22 提示词只剩 `standing`，重跑首帧（`p9_s22_first_00002_.png`）人物站在驾驶位，QC pass 100。
  - **QC 景别文案自相矛盾（体验问题）。** 判据是 `abs(期望档位 - 实测档位) <= 1`（VL 判景别本身有漂移，差两档才算错），但界面只显示「要 全景，画面是 中景」配绿勾，读起来像 bug。差一档时文案补「（相差一档，容差内通过）」。
  - **LTX 768 对比结论**：同一个 s20 首帧，512 长边（288×512）90 秒、768 长边（448×768）120 秒——**瓶颈是 39G 权重换页而不是像素数，调 768 只多 30 秒**。画质排序 H3（544×960 / 330 秒）> LTX768 > LTX512；LTX512 明显偏软，LTX768 的衬衫褶皱、方向盘纹理、手指结构都回来了。`settings.yaml` 的 `ltx_long_side` 定 768。
  - **22 镜音轨补齐**：`fx_engine.composite_video` 丢音轨的 bug（#204 已修）当时只验证了 s20 一条，全片扫描后发现 22 条里 21 条无声。用 H3 重跑 s1–s19、s21、s22（21 条，队列串行约 1.5 小时），逐条校验 h264+aac 双流；s20 保留 LTX768 版（已带音轨）。
- **接入本机 LTX-2.3 22B 为第五个视频档 + 后期重建丢音轨（#204，2026-12-11 上午）**：用户问"我的 ComfyUI 还有 LTX 工作流和模型，能不能也加进程序"。能，而且 8G 卡上实测比预期快得多。
  - **先摸清权重在哪。** ComfyUI 在 `D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI`，模型根由 `extra_paths.yaml` 另指 `ComfyUI-Shared\models`（LTX 不在那儿）。LTX 全在安装目录的 `models\diffusion_models`：transformer_only fp8 23.49G、bf16 39.13G、全包 42.98G、text_projection 2.15G、LTX23 video VAE 1.35G / audio VAE 0.34G、Gemma 3 12B 文本编码器 11.90G、两个 Licon-VBVR I2V LoRA（各 0.52G）。**缺** `ltx-2.3-spatial-upscaler-x2` 与 `distilled-lora-384`，所以官方 blueprint 的两阶段（含 x2 上采样）跑不了，只能做单阶段 distilled i2v。
  - **坑 1：VAE / 编码器 / 投影放错目录。** 它们全躺在 `diffusion_models` 里，而 `VAELoader` 只枚举 `models\vae`、`LTXAVTextEncoderLoader` 只枚举 `text_encoders`+`checkpoints`。用 NTFS 硬链接补齐（不占额外空间、不动原文件）：video/audio VAE → `vae\`，gemma → `text_encoders\`，text_projection → `checkpoints\`。ComfyUI 不需要重启，`/object_info` 立刻能看到。
  - **坑 2：`LTXVAudioVAELoader` 的 `ckpt_name` 枚举的是 `checkpoints` 目录，不是 `vae`。** 第一次派单直接被 400 打回：`找不到 LTX23_audio_vae_bf16.safetensors`。补一条硬链接进 `checkpoints\` 才通过。这个坑很隐蔽——节点名字里带 VAE，参数名却叫 ckpt。
  - **模板。** 新建 `backend/workflows/video_ltx23_i2v.json`（API 格式，22 节点）：UNETLoader(distilled fp8) → LTXAVTextEncoderLoader → CLIPTextEncode ×2 → LTXVConditioning；EmptyLTXVLatentVideo + LTXVEmptyLatentAudio → LTXVImgToVideoInplace(首帧) → LTXVConcatAVLatent → SamplerCustomAdvanced(RandomNoise + KSamplerSelect(euler_cfg_pp) + ManualSigmas 8 步 + CFGGuider cfg=1) → LTXVSeparateAVLatent → VAEDecodeTiled + LTXVAudioVAEDecode → CreateVideo(25fps) → SaveVideo。蒸馏步表沿用 blueprint 的 9 个 sigma。专门写了 `_t_204_ltxcheck.py`：逐节点拉 `/object_info` 对拍字段名、必填项、枚举值（要兼容 `["COMBO", {"options":[…]}]` 新格式，否则枚举形同虚设——第一版就漏检了 audio VAE，22 节点"0 异常"是假绿）。
  - **代码接入**：`dialects.py` 加 `ltx` 方言（时长上限 5s、运镜措辞、收尾句、负向只留基础画质词，不叠长句——Gemma 会把中文语义当正向读进去）；`model_vocab.py` 的 `predict_video_family` 认 `ltx` + 一套自然语言物理/运镜词；`shot_service.py` 加 `VIDEO_WF_BY_MODEL["vid_ltx23_distilled"]`、`_ltx_length`（8k+1 帧 @25fps，上限 121）、`_ltx_dims`（长边按 `models.ltx_long_side`，默认 512，双向对齐 32）、`shot_video` 的 `is_ltx` 帧数/尺寸/overrides 分支。`models.yaml` 加档（`family: ltx`、`vram_gb: 24.0`、`tier: high`、`auto: false`——39G 权重在 8G 卡上全程分页，不该被自动选档选中）。
  - **两个顺手修的隐患**：① `_ltx_dims` 的短边下限原来写 320，会把 9:16 的 288 顶成 320（画幅 0.5625→0.625，首帧被拉伸），改成 256；② `extend_shot_video`（镜内续写）对 ltx 没有守卫，会拿 `KSampler.seed` 去改一个没有该节点的模板、直接报"模板中不存在节点"，现在检测到 ltx 就回退 `vid_wan21_480p` 并写日志。
  - **实测（P9 s20 首帧，288×512，49 帧 / 1.96s，8 步）**：**90 秒出片**，画面干净、人物一致、构图跟着首帧走。同一条镜 H3 turbo 是 330 秒 / 107 帧，LTX 在 8G 上是真的能用。`models.ltx_long_side` 调到 768 会明显更清楚，代价是换页次数上升，按需改配置。
  - **实测揪出一个全片级 bug：后期重建把音轨整条丢了。** ComfyUI 原始产物有 aac 音轨（LTX 和 H3 都出原生音频），但落到镜头卡的 `_lc.mp4` 只剩 h264——`fx_engine.composite_video()` 是"解码成 PNG 序列 → 逐帧叠特效 → 从 PNG 重新编码"，而重新编码那一步只有 `-framerate N -i %05d.png`，ffmpeg 对 PNG 序列必然无音轨。P9 s20 的 H3 产物（`_bk_s20_h3_979.mp4`）同样无声。修法：编码时若源片有音轨就双输入 `-map 0:v:0 -map 1:a:0 -c:a copy`，新增 `_probe_audio()` 判定。复跑验证：`p9_s20_video_00005__lc.mp4` 现在 h264 + aac 双流齐全（1.92s / 1.93s）。
  - **配置备忘**：`models.yaml` 不在 git 里（`.gitignore` 的 `backend/data/*`），换机器复现要手工加档；与本条对应的档位键是 `vid_ltx23_distilled`。

- **同一批污染源清尾：颜色词、抓取词、单人镜点名、重组装幂等（#203b，2026-12-11）**：全片 22 镜体检后继续追查，#203 修的是"音效驱动画面"这一类，本轮把同源的另外三处挖干净。
  - **道具兜底被颜色词击穿。** s19、s22 两镜没有道具，提示词里却一直挂着一张 `a torn official death registration ledger page`。复现 `_match_prop_names` 返回空，说明不是拆解写进去的；加临时落盘日志才发现：**三件道具的 subject 里都带 `red`**（红色圆形印章 / 红色小戳 / 红色油墨），而 s19 的动作写着「隧道尽头的**红灯**」——英文就是 `red light`。一个 `red` 就把「死亡登记簿」「乘客名单」「纸条」全注进画面，模型于是画出飘在空中的纸，质检反复报「道具没入画」。修法两手：① `_PROP_STOPWORDS` 补齐颜色/光感词（red/green/yellow/golden/amber/crimson/brown/gray/dark/bright…），颜色永远不可能是道具指纹；② 新增 `_PROP_WEAK` 弱词闸——`ink/seal/stamp/official/torn` 这类纸类通用属性单独命中**不算**，必须另有具名强词（ledger/roster/knife…）才判"这件道具在本镜"。改完 s19/s22 道具槽清空，s3/s4 的登记簿照旧保留。
  - **打斗词库把"抓东西"当成"打人"。** s3 是「陈默抓起登记簿撕下一页」，一个人坐着撕纸，视频提示词里却有 `wind-up then strike path then contact`、`debris kick up around the feet`、`one short slow-motion beat on the heaviest blow`。两层原因：① `_act_level` 同样把 `sfx` 喂给 `detect_action`，s3 的音效是「纸张撕裂声、急促翻动声」；② 词表里有裸词 `grabs` / `swings` / `spin`，动作句 `Chen Mo grabs the death registration book` 直接命中，接触动力学那句 `the pushed object swings on its hinge` 也会二次命中。修法：`_act_level`（`script_service`）与 `_action_level`（`shot_service`）都不再传 sfx；词表把 `grabs` 删掉、`swings`→`swings at/swung at/swings a`、`spin`→`spinning back kick`、去掉 `wind-up`。抓住、拿起、翻页、摆动物件都不再被判成打斗。
  - **单人镜照抄轴线点错了人。** s19 本镜只有林晚，轴线是按场次定的、左位记的是「陈默」，于是 continuity 写出 `Chen Mo stays on frame left, single-subject framing`，而同一句提示词末尾又有 `Lin Wan on frame right` —— 模型只能画两个人。改成先确认本镜主角是否就是轴线上的那位：是左位写 left、是右位写 right；都不是（或拿不到英文名）就只写 `single-subject framing, only one person in frame`，不点人名。
  - **实测**：`POST /api/episodes/6/rebuild-prompts` → 22 镜全部重组装，s19/s22 的幽灵道具消失、s3 打斗编排消失；体检从 4 镜可疑降到 2 镜，且剩下两镜都是**误报**——s6 的 `wet cold wind rushes into car interior` 是分镜原文（车门被撞开、湿冷的风灌进来），s22 的 `rain curtain` 是窗外隧道口的雨幕（blocking 原文），两者都不是特效词库注入，按剧情保留。
- **s20 首帧五天修不掉的那屏碎玻璃：音效被当成画面特效（#203，2026-12-11）**：P9 s20 的镜头卡是「车内特写，陈默右手死死扣住方向盘，指节泛白」，但无论怎么重跑，出图都是**满屏飞散的玻璃碎片**，VL 质检每次判 `extra`「多出：破碎玻璃碎片」。前后换了五种方案才找到根因，过程值得记下来。
  - **不是提示词污染。** 库里的 `image_prompt` 一度带着 `a torn official death registration ledger page`（死亡登记簿被塞进一个没有道具的镜头），那是**道具兜底匹配**的锅：`_match_prop_names` 拿道具 subject 里所有 ≥3 字母的词去动作文本里做词边界匹配，s20 的动作写着 `with **right** hand`，正好命中登记簿 subject 里的 `large rectangular tear on the upper **right** corner`。修法是给 `_PROP_STOPWORDS` 补了方位/形状/材质/状态一大类"描写词"（right/left/center/upper/edge/margin/corner/visible/slight/aged/rectangular/crease…）——这类词几乎每件道具都有，判别力为零。改完 s20 匹配结果为空，纸页消失。
  - **负向通道对 Qwen 基本无效。** 加了一整串 `broken glass, shattered glass, flying glass shards…` 到 negative，出图碎玻璃一个没少（Qwen-Image 这条链路 cfg 很低，负向几乎不参与）。反向还试过在正向写 `intact clean interior, unbroken window glass`——**更糟**：模型只读到了 "glass"。两个补丁都已撤除。
  - **"是不是脸特写"不能看拼好的提示词。** 后端会往提示词里注入表演词（`gaze fixed and slightly wide`），`_facey` 判定被 "gaze" 命中，于是 s20 这个纯手部镜被当成脸特写处理：不瘦身、不紧构图 → 半身+大脸，空出来的半个画面全被底模用碎玻璃填满。改成看内容源 `subject_action`：新增 `_HAND_LEAD_RE`，动作开头 6 字内是"手/指节/掌心/腕/拳"且不含脸眼词 → 判手部特写。
  - **顺带踩到瘦身的反效果。** 手部特写原来走 `_tighten_closeup`（真删内容），把方向盘、车厢全删干净后，模型面对"一只手 + 空背景"直接改画成"人站在飞散的碎玻璃里"（`00016`）。**提示词越空，Qwen 越爱用碎片/光斑填画面**。改成不瘦身、只前置一句 `extreme close-up on the hand, the hand and the wheel fill the whole frame…`。
  - **真凶：`sfx` 被当成画面特效来源。** s20 的音效写的是「轰隆——雷声炸响，伴随**玻璃碎裂**的细微声响」——一句纯**声音**描写。`detect_vfx` 把 sfx 一起做关键词兜底，读出 `shatter_debris`，于是首帧提示词末尾被追加 `glass shattering mid-air, sharp shards and glittering fragments suspended around the subject`。**"听到玻璃碎"和"看见玻璃碎"是两件事**：两处 `_vfx_tokens` 都不再把 sfx 喂给画面特效判定（`shot_service` 运行时兜底 + `script_service` 组装层），音频层该有的雷声/碎裂声一个没动。
  - **同一处还有室内兜底。** `_vfx_tokens` 原来对室内镜也做正文兜底，atmosphere 里的"雷声"被判成 `lightning_storm`，视频提示词里塞进 `a lightning bolt splitting the dark sky…`。现在室内镜只认显式 `vfx_type`（天气类已由 `_gate_vfx_indoor` 清成 none）。
  - **连带修的三处**：① 单人镜不再写 "keep X on frame left and **the other subject** on frame right"（continuity，s20 单人镜却给个"另一个主体"，模型真会在右边补一个模糊人影）；② 词库里 `diegetic ambient audio: wind, footsteps, room tone` 与 `subtle wind…` 这两条种子不分场景注入，车内也被逼出风声——改成"按场景本身给声场"，已落盘的 `prompt_bank.json` 用一次性迁移换文本（kept/failed 权重保留）；③ 重组装的镜头 dict 缺 `int_ext` 字段，导致室内判定在 rebuild 路径上永远失效，已补。
  - **全片影响面扫描**：P9 22 镜里只有 s1、s20、s21 的特效是"仅靠 sfx 触发"的，且三镜全是室内——s1/s21 是「暴雨声」被判成 `rain_storm`（本来就会被室内闸门清掉），s20 是「玻璃碎裂声」判成 `shatter_debris`。零副作用。
  - **实测**：s20 重跑首帧 `p9_s20_first_00019_.png` —— 车内、陈默右手扣住方向盘、指节泛白、车窗完整、没有一片碎玻璃，VL 判 **pass / 100 分 / 六项通过**（景别「要 特写，画面是 特写」）。重跑前五版留存为 `00009/00011/00013/00015/00016/00018`，对照可见碎片逐版减少、构图逐版收拢。

- **首帧景别取错字段 + 动作句混运镜 + 代词写死 he（#202，2026-12-11）**：起因是 P9 s19 反复被判「要远景，画面接近中景」。查下去发现不是出图的问题，是**三处语义错位**，画面其实一直是对的。
  - **错位 1：首帧景别取的是 `shot_size`（整镜代表景别），不是 `framing_start`（起幅）。** s19 的镜头卡是「中景起 → 拉远到远景」，`shot_size` 记的是落幅"远景"，于是首帧提示词第 3 段写 `extreme wide shot`，而构图、人物站位、道具全都按中景写的——提示词自相矛盾，模型只能折中。`script_service.py` 两处组装（拆解 ~4140 / 重组装 ~4654）都改取 `framing_start`，并同步 `_strip_dup_size` 的去重基准（原来拿 shot_size 的"远景"去和任务词去重，对象都不是同一回事）。
  - **错位 2：质检判据同样取 `shot_size`。** `frame_qc.judge()` 里 `shot_size = shot.shot_size or "中景"`，容差只有 1 档，中景 vs 远景差 2 档 → 无论重跑多少次都 fail。改成 `framing_start or shot_size`（三个调用点都是**首帧**质检，判据必须跟首帧的时刻走）。`size_is_closeup` 一并跟上，否则特写豁免也会误判。
  - **错位 3：动作句里混进运镜。** 拆解层把 `subject_action` 写成「镜头拉远展现林晚站在车窗边…」，译成英文进首帧就是 `the camera pulls back to show Lin Wan standing…`。首帧是**静态帧**，模型要么画运动模糊，要么干脆按"拉远之后"的景别构图（实测是后者）。新增 `_strip_camera_cue()`：只剥句首、只剥明确运镜动词（the camera pulls back to show / 镜头拉远展现…），整句都是运镜时返回空。同一个函数也用在 `character_path` 上——s19 那一格填的是「镜头从人物面部向外拉远」，进视频模板会变成 `character movement: the camera pulls back`，与 camera 段撞车且语义相反（人物没动，镜头在动）。
  - **顺带揪出：代词写死 `he`。** `_action_short` 把角色名换成 "he"、`_ENV_REACTIONS` 整张表都是 "he …"、`_bind_subject` 的兜底也是 he。P9 s19 领衔的是林晚（female），提示词里因此是 `he glances up at the flickering light`，出来就是一张短发男人的脸——用户看到的是"画错人"，本质是代词没跟性别走。新增 `_gender_of` / `_pronoun_en`（性别从角色卡 `prompt_json.identity` 读，角色表没有 gender 列），三处调用点统一传本镜主角代词。
  - **另一处兜底：翻译失败会产出 `he，` 这种残句。** 动作句翻译失败会回退中文，`_action_short` 删完中文只剩 "he，" —— 比没有动作更糟。现在删完若不足 2 个词直接返回空串。
  - **实测**：s19 提示词首段景别 `extreme wide shot` → `medium shot`，动作句 `the camera pulls back to show Lin Wan standing…` → `Lin Wan standing by the window against the eerie red light at the tunnel's end`，反应句 `he glances up…` → `she glances up…`。重跑首帧（`p9_s19_first_00005_.png`）：人物变成长发女性林晚、站在车窗边、隧道尽头红灯，景别项 VL 判「要 中景，画面是 中景」通过。旧图备份 `_bk_s19_202.png`。
  - **环境贴纸口径（用户确认"接受环境贴纸"）**：这张新图里车厢左侧窗上出现一张带字的告示贴纸，字是伪字，原来 QC 的 text 项判 fail。现在的判据是**看本镜有没有指定道具**：
    - 本镜**没有任何指定道具** → 画面里的字只能来自模型自发的环境装饰（车厢告示、站牌、海报），`text` 项通过，`why` 写明「环境装饰文字（载体），本镜无文字道具，按口径接受」，载体名留进 evidence 便于回查是哪一版开始出现；
    - 本镜**有指定道具** → 字不规范照旧 fail（那是道具上的字写错了，必须修），纸类仍走原有的"VL 读不清小字不算错"分支。
    - 实测两条分支都对：无道具镜 pass，非纸道具镜仍 fail。s19 复检 **pass / 100 分 / 六项通过**（景别项「要 中景，画面是 中景」）。

- **任务队列串行语义修正：排队的不再算"运行中"（#201，2026-12-11）**：用户反馈"所有任务队列应该串行跑，每次只跑一个，而不是并行"。
  - **先确认事实**：执行侧本来就是串行的——`run_task` 里所有任务都持同一把 `_heavy_lock`（asyncio.Lock），同一时刻只有一条真正上 GPU，其余在 `async with` 处等锁。真正的毛病在**状态语义**：等锁前就把 `status` 写成 `running`，于是 12 条一起派出去，队列里 12 条全是"运行中"，只有 1 条有进度、其余卡在 0%——看起来就是并行跑还全都卡死。
  - **改法**：新增 `_queued_ids`（按到达顺序登记等锁者）。判断与登记之间没有 await，单线程事件循环下是原子的。排队任务标 `pending`（前端本来就有「排队中」文案），stage 写「排队中：前面还有 N 条在等 GPU」，**不写 started_at**（它还没开始）；真正 `async with` 拿到锁的那一刻才转 `running`、补 started_at。获得顺序由 asyncio.Lock 的 FIFO 保证，即"派出顺序 = 执行顺序"。
  - **连带好处**：排队任务不再是 `running`，watchdog（只扫 `status=="running"`）天然不会把它当"假运行"误杀，#134 那套 `_waiting` 豁免从"主要手段"降级为"双保险"。
  - **前端同步**：底部状态栏不再把十几条 active 全铺开（原来会把状态栏撑爆），只显示正在跑的那一条，右侧报「执行 1 · 排队 11」；队列详情标题也从"进行中 N 条"改成"执行 N · 排队 N"。
  - **验证**：重启后端后连派 3 条质检（s1/s2/s19），实测 #961 `running` + #962 `pending（前面还有 1 条）` + #963 `pending（前面还有 2 条）`，串行跑完三条全 done。顺带补齐了 s1、s2 的质检（都 pass），s19 复检仍 fail：**要远景、画面画成中景**——景别控制是下一个要修的语义锁。

- **P9 剩余 12 镜视频重跑完成（#200，2026-12-11 凌晨）**：把首帧已更新的 12 镜（s3/s4/s9/s10/s11/s13/s14/s15/s16/s20/s21/s22）批量重派，串行跑完，22/22 镜全部有视频。
  - **实测单条 4–6 分钟**（vid_h3_turbo，4 步采样，107 帧），12 条约 1 小时。此前记的"15–40 分钟/条"是 8G 单卡换页的最坏情况，正常区间没这么慢——**排期别按最坏值估**，否则会把一小时的事排成整夜。
  - **踩坑：ComfyUI 刚随系统启动时不要派单。** 机器 0:27 重启后，后端 0:28 被自启脚本拉起，ComfyUI 0:29 才开始加载但尚未就绪。此时派出的 10 条任务全部在 0:33 被标 `interrupted`（error 写"服务重启导致中断"）——启动阶段 `purge_comfy_orphans` 与新任务抢 ComfyUI，任务刚进"上传首帧"就被冲掉。等 `comfy.state=up` 稳定后再派，重派的 12 条一条没断。
  - **抽检结论**：s9（双人镜）两张不同脸、陈默眉头压低嘴唇紧闭，符合预期；s22（车内驾驶位）空间正确；s11 表头「序号 姓名 座位 备注」保住，但**表体在 i2v 阶段退化成竖条纹伪字**——首帧是干净的，是视频重建把中景小字糊掉了。带字纸镜要走"正面特写定格"而不是交给 i2v 去重建文字。
  - s20 仍是雨夜街道 + 闪电（首帧就错，视频跟着错），已知问题，待拆解层修"车内握方向盘"的语义锁。

- **十套导演/表演 Skill 融入程序（#199，2026-12-10）**：用户点名十套能力（剧本创作 / 保持人物一致 / 专业级分镜 / 打斗特效 / AI 微表情+配音 / 情绪表达导演 / ACTING 表演系统 / CINEDANCE-HIGGSFIELD 连续视频 / 九宫格场景 / 漫剧多场景打斗），要求"通过网络搜索的方式"融进程序。落地方式是**先检索方法论，再把方法论变成约束**，而不是再堆一堆形容词。
  - **新模块 `services/director_skills.py`**：十套各一个数据块 + 取词函数。核心几条口径：
    - **CINEDANCE / Higgsfield**：MCSLA 四层次序（camera → subject → action → look）；**一镜一个主运镜**，且文本不许与预设运镜冲突（"选了 Crash Zoom 又写 slow orbit"是最常见废片成因）；速度与起止景别必须写死——留白就是随机性。
    - **ACTING 8 维**：时间点 / 人物目的 / 情绪变化 / 台词触发词 / 面部 FACS + 强度 / 视线与身体 / 声音与呼吸 / **结束状态与禁止反应**（防"提前开哭"）。
    - **微表情**：绝不留泛化情绪词，"生气"至少有 3–4 种物理实现，只写"她很生气"每次重生都是另一张脸。所以 `EMOTION_VARIANTS` 给拆解层做选择题，提示词侧只吃拆细后的肌肉动作（眉/眼/嘴/呼吸 + 幅度）。
    - **打斗五维**（主体 20 / 受力 30 / 环境 15 / 运镜 20 / 渲染 15）+ 受力因果链 `wind-up → strike path → contact → body reaction → weight shift`；冲击帧只允许 `speed lines / smear frame / impact burst / shockwave ring`，且**只给决定性那一下**。
    - **分镜节奏**：动作镜 1.5–3 秒/镜（战斗里超 3 秒就读成慢动作），情绪镜 6–9 秒。
    - **人物一致性四层栈**：参考图融合 > 种子与采样固定 > 提示词锚词 > 后处理。上层能解就不动下层——`consistency_advice()` 只报"缺哪层"，不往提示词加词。
  - **三个接入点**：首帧提示词（`_gen_frame`）与视频提示词（`generate_shot_video`）各插一次 `skill_tokens`，位置是**前段第 3–4 段**（画风+景别之后）；视频侧另加 `one_action_guard`，在 `clean_video_prompt` 之后跑。
  - **限额是硬指标，且分档**：普通镜单镜最多 2 条、**合计 ≤28 词**；打斗镜 3 条、**≤38 词**（短表情 + 受力链 + 场景交互各一条）。P9 22 镜实测最长 25 词。这个上限不是拍脑袋——上一轮 s20 就是因为兜底词堆到 716 字符、场景词被顶到第 20 段，模型只认前几句。
  - **踩坑 1：`state` 是中文短状态词，不是英文表演描述。** 拆解落库的是"紧张 / 惊恐 / 风雨欲来"，直接拼进英文提示词等于往英文串里塞中文。第一版就是这么写的，自测 22 镜**全部 0 词**——因为 `acting_tokens` 收了个中文进去。补 `_STATE_MAP` 做中文→表情档映射后才通。
  - **踩坑 2：条数限制不等于词数限制。** 第一版只限"2 条"，结果 s6 微表情 22 词 + 受力链 18 词 + 场景 14 词 = 54 词。改成词数预算累加后压到 25 词以内。
  - **踩坑 3：打斗镜先给了完整版微表情，太满。** 打斗镜里脸占不到画面主体，17–25 词的完整表情会把注意力从受力抢走，出来的是"摆姿势瞪眼"。但用户随后明确"打斗里也要有表情"，所以不是删掉而是改**短版**：新增 `MICRO_SHORT` 10 档（6–9 词，只留眉/眼/嘴），`expression_tokens(text, short=True)` 走短版，`fight_tokens` 的受力链同步从 25 词压到 16 词，腾出的预算给表情。实测 s6=34 词、s7=30 词，都在 38 词以内。
  - **踩坑 4：场景交互物一开始所有镜都给。** 结果静坐说话的镜头也被加了"车体在悬挂上晃动"——场景材质本身不制造运动，只有真打起来才有环境反馈。改成只在打斗镜给。
  - **`one_action_guard` 的两次修正**：① 冲突运镜最早是删单词，`orbit, static camera` 被删成 `orbit, camera`，比原文更费解——改成整词删 + 清双空格与悬空逗号；② 动作超量（一镜 3 个以上动词）**只提示不硬删**，硬删会留下 `turns and` 这种残句，进编码器比原文更糟，改成记日志建议拆镜。
  - **新增只读端点 `GET /api/skills`**：返回十套清单、预算、节拍表、一致性栈、节奏密度、8 维、九宫格、情绪拆解表、冲击帧白名单、MCSLA 口径。返回的是**方法论落地位置**，不是提示词全文。
  - **前端「技能」页（只读）**：左侧导航新增一项，不依赖项目即可进入（`StageNav` 里与「项目」一起走 `free` 分支，`needProject` 同步排除）。页面包含限额条、十套卡片网格、分镜节奏四档、剧本节拍表 + 5 条钩子、情绪拆解表、ACTING 8 维、一致性四层栈、冲击帧白名单、九宫格九视角、MCSLA 口径。导航项宽度只放得下两个字，所以标签写「技能」，页内标题才是「导演 / 表演能力库」。
  - **九宫格只做词库，不接场景设计板**（用户确认）：`NINE_GRID` + `scene_grid_hint()` 保留，页面上明确标注「仅词库，未接场景设计板」。真接意味着场景出图从 2–3 格变 9 格，耗时与显存翻几倍，这一轮不做。
  - **多人镜表情只给主角**：`_compose_prompt` 末尾追加 `f"{a}'s face: {_expr}"`，只写左前景那一位，避免两个人同步同表情变成"两个蜡像"。
  - **顺手修掉的 #198 遗留**：多人镜合成路径从来不写 `shot._sent_prompt`，`_record_frame` 一直记拆解原值，双人镜"实际发了什么"查不到。现在两处调用（`_qwen_t2i` 与 img2img 回退）统一用 `_mp` 变量并写回。
  - **实测**：s9（双人 + 压抑怒火）重跑首帧，提示词前段出现 `brows press down with a faint vertical crease…`，出图正常（原帧备份在 `_bk_s9_199`）。

- **首帧证据链两处失真（#198，2026-12-10）**：查"车内为什么画成雨夜街道"时顺带揪出的两个真 bug，与特效改造同批修。
  - **落库的 prompt 不是发给模型的 prompt**：`_record_frame` 记的是 `shot.image_prompt`（拆解落库的原始值），而运行时兜底（场景词/外形锚词/打斗词/特效词/站位词/室内天气摘除/承接词）全是在它之后现拼的。于是资产库里那句话从头到尾不是模型看到的那句话——排查时最关键的一条证据一直是错的。现在 `_qwen_frame` 把最终串挂到 `shot._sent_prompt`，`_record_frame` 优先取它。
  - **场景词被顶到提示词尾部，等于没写**：各类兜底都往末尾追加，一圈下来 P9 s20 的提示词涨到 716 字符、18 段，"interior bus cabin" 排在第 20 段。文本编码器对尾部服从度最低，模型只认前几句（画风 + 景别 + 动作）——"车厢"这个前提整段失效，背景就由模型自由发挥。现在在 `_qwen_frame` 里做一次**前移**：场景空间词若不在前 3 段，就从原位摘出来插到画风两段之后（实测第 20 段 → 第 3 段）。缺失时补注入。
  - **新增最终提示词日志**：`[#198] s20 最终正向 716 字符 | 前段: … | 尾段: …`，出图有问题时先看这一行，不用再猜"到底发了什么"。
- **特效改由模型生成，程序特效层停用（#197，2026-12-10）**：用户口径"特效部分也通过模型直接生成，不再使用程序代码生成"。
  - **停用范围**：`fx_engine` 的元素层（雨/雾/雪/浮尘/灰烬/闪电/火光/玻璃雨痕）、`lens_flare`（ghost/拉丝/雾化）、`impact_fx`（顿帧/闪白/震屏/径向拉伸）、`contact_fx`（下沉/回弹/抓握卡感/横向位移）全部不再执行。开关是 `settings.fx.model_only`，默认 `True`；改回 `False` 就整条恢复（代码一行没删，用于对比与回滚）。
  - **唯一的例外是 `light_lock`**：逐帧去闪烁 + 色偏回正。它不制造画面上不存在的效果，只是压掉 i2v 每帧重新猜曝光的抖动，属于画质稳定而非特效，所以留着。若也要关，改 `fx.light_lock`。
  - **关键连带修复——提示词方向反转**：`_vfx_tokens` 原本有一条配套逻辑「程序层已经叠了雨，就把视频提示词里的 `heavy rain` 剥掉，免得两套雨打架」（#171）。程序层停用后这条逻辑会让特效**彻底消失**：既没有程序画的雨，提示词里也没有。现在只在 `model_only=False` 时才剥。
  - **补一层模型侧词库 `services/fx_prompt.py`**：光晕/粒子/接触/冲击这四类此前**只有**程序实现，提示词里根本没有对应说法（`lens_flare.py` 的注释甚至写着"模型画不出来，只能程序叠"）。新模块把它们翻成 Wan/H3 能画的可见结果描述，按检测结果注入视频提示词，单镜最多 2 条（预算紧，堆多了糊）。
  - **误判坑**：`impact` 词表里原本有单字 `震`，把 s12–s16 一串"看纸条后震惊抬头"的静态镜全判成了冲击镜，每条提示词都被塞进 `frame kicks / debris blasts away`——读纸条的镜开始抖。改成词组（重击/命中/撞上/撞击/击飞…），并在匹配前剪掉 `震惊 / 震撼 / 震住 / 震慑` 这类看着像动作其实不是的词。收紧后 P9 只剩 s7（车门被猛推撞上扶手）命中 impact、s6/s8（推门、坐下）命中 contact，其余 15 镜干净。
  - **保留不动**：室内/车内天气闸门（`_INDOOR_BANNED_VFX` + `_gate_indoor_weather`）。它不是"生成特效"，而是**拦住不该出现的特效**——程序层不画雨了，提示词里也不能让模型在车厢里下雨，这道闸门反而更关键。
  - **P9 实测命中**：s1/s21 检测出 rain/lightning 但 `int_ext=内`，在 `_vfx_tokens` 里被室内规则剔除，不会进提示词。

- **删除程序贴字整条链路（#196，2026-12-10）**：用户确认"文字既然可以通过模型直接生成，之前的程序生成可以删除"，要求删完再做一次全程序 bug 排查。
  - **删掉的**（`design_board.py`，共 567 行）：`_paper_face_layer` / `_order_quad` / `paper_quad` / `blank_paper_ink` / `paper_text_overlay` / `is_book_prop` / `book_cover_quad` / `_cover_tilt` / `blank_book_ink` / `book_title_overlay`，以及 `compose_prop_board` 里两个贴字块；`shot_service.py` 删 `apply_paper_text` / `_blank_paper_text` 与两处调用、删书册"封面禁字"块；`shot_service._PAPER_NEG`（压 `printed text / handwriting / typography`）整条删除——**它正是纸面伪字的源头**，只保留 `_PAPER_FAKE_NEG`（只压 `gibberish characters / garbled text`）。
  - **提示词口径反转成"写字"**：道具板 hero 格 `the sheet is plain paper with no lettering` → `the sheet bears legible Chinese characters "{原文}"…following the paper surface`；ortho 格左面写 `text_content`、右面写 `back_content`，两面不得相同；**非平铺道具（书册/牌子）的 hero 也从 `plain and unmarked, no engraved lettering` 改成把书名交给模型、透视由它自己算**（用户原话："贴上去的字没按照书本实际角度平行，横在那里其实是不对的"）。
  - **带字格的 negative 单列一条** `NO_LAYOUT_NEG_PLAIN`：原 `NO_LAYOUT_NEG` 含 `watermark`，实测这类词会连带压掉"写字"本身——这是首帧伪字的第二个成因。
  - **背面回退**：拆解层常不给 `back_content`，但现在会从 `paper_spec.back.title` 取（名单=内部调度批注、票=乘车须知、报告=复检记录），仍没有才用"背面留白，仅一枚骑缝章"，保证"正反面内容不得相同"不会退化成两面粉白纸。
  - **合成/单人阶段同步**：原来这两处把纸道具洗成"空白纸"，多人镜里那张名单就成了白纸、合成阶段无字可继承；现在只有**屏幕类**（后期字幕层）继续压空白，纸类一律带原文。
  - **排查结果**：56 个模块全部 import 正常；7 个已删符号 `hasattr` 全为 False；新链路 `_paper_texts / _text_props / _text_clause / neg_allow_text / _paper_blank` 齐备；三个道具（死亡登记簿 / 乘客名单 / 纸条）的 hero、ortho 提示词实测均带中文原文、negative 已无禁字词。
  - **踩坑**：用 `rindex("\\n# ---", 0, i)` 找切割起点时，把 `def ensure_paper_slots` 整行吞进了注释——`py_compile` 依然通过（注释合法），但函数消失、导入时才炸。教训：删函数后必须跑一次**全模块 import**，不能只看语法。
  - **排查中揪出的连带 bug（真机跑出来的，不是静态看出来的）**：
    - `hero_src is not defined`：`compose_prop_board` 的主视图变量原本定义在贴字块里，贴字删掉就连带消失，**道具板 100% 拼版失败**。主视图与贴字无关，挪回外面。
    - `_PROP_STOP` / `_PROP_SYN` 被同一次删除带走，`_prop_in_action` 直接 NameError，**首帧 8 镜连挂 8 次**（都停在 15%）。两个常量已原样补回；此后用 `pyflakes` 全量扫了一遍 `app/`，`undefined name` 归零。
    - `_compose_prompt` 里我加了 `_paper_texts(db, shot)`，但这个函数拿不到 session（`db` 未定义）。改成显式参数 `papers`，由调用方传入。
    - `cn_gloss` 无条件 `str(v)`：`paper_spec` 这个嵌套 dict 被压成 Python repr 字符串，拼版 `spec.get()` 报 `'str' object has no attribute 'get'`。改成非文本值原样透传，另在 `compose_prop_board` 里加一层 `_spec` 归一化兜底。
    - **口径自相矛盾**：纸类分支前面刚写了"纸上有字"，后面又追加 `the surface is clean and unprinted`——模型只能折中成"一行标题 + 一屏伪字"（s11 实测写出「乘客沾单」错字，表头下全是假笔画）。已改成"有字那面朝上、字正不镜像"。
    - `_text_clause` 原文是 `the {道具名} bears …`，模型把道具名当成纸上大标题（于是有了「乘客沾单」）。改成只说"纸面上这一行字"，并明确"不许加标题、不许补小字行"。
    - 纸面模板原来把一切都往名单/票/报告三个壳里塞，「死亡登记簿」的内容参照面板因此排出「末班车 · 乘客名单」，与道具名直接打架。新增 `_kv_rows` 键值解析（`死者姓名：林晚；…` → 两列表），标题取道具名；`text_content` 首行若是表头（序号/姓名/座位）不再当标题。
    - 便条的表头 `("字条","内容")` 会被模型当正文排上去，纸面凭空多两行；正文行的 `正文` 标签同理。表头置空、行键留空。
    - 纸纹格原本写"整张纸铺满画面 + 不许有字"，模型反而排一屏伪英文（`WOWHIE IOTLIIIES…`）。改成只拍撕口纤维剖面，没有大面积纸面就没地方写字。
  - **实测结果（P9）**：三个纸道具设计板重出——「死亡登记簿」hero 格模型自己排出「项目 / 内容 + 死者姓名 林晚 + 死亡时间 2024 年 11 月 15 日 03:42 + 登记编号 D-8976」四行中文表格；「乘客名单」排出表头 + 3 行数据；「纸条」两行正文全对；三张的撕边格都没有伪字。8 个带字镜首帧重跑全部 qc=pass（100 分），s4 是纸页上「死者姓名：林晚；死亡时间」随纸面透视倾斜，s11 只写表头「序号 姓名 座位 备注」、干净无伪字。
- **文字交给模型自己写 + 双人镜同脸根因（#195，2026-12-10）**：用户问"为什么网上 AI 短剧的文字生成很正常"，并指出"第二人 B 也该有资产、也要和 A/场景/道具一起当参考"。
  - **伪字的真根因是我们自己在反向词里禁了文字**：`shot_service.NEGATIVE` 与 `negative_for()` 都写着 `text, watermark, gibberish letters, printed words, typography, logo, badge text, signage, signature`——模型被明令"不许出现文字"，而道具上又必须读出内容，它就只能"假装写字"。这不是模型能力问题，是提示词自锁。
  - **决定性实验**（`_t_194_textprobe.py`，768×768，seed 194001）：同一套 Qwen-Image 2.1，只做两件事——反向词去掉文字类、正向用中文引号写明 `Chinese characters "死亡登记簿"`——**一次就把五个中文字全写对**，烫金质感、字随封面倾斜角自然贴合（产物 `t194_textprobe_00001_.png`）。
  - **落地成三层**：① 主力＝模型直出：新增 `neg_allow_text()` / `_text_props()` / `_text_clause()`，镜内有带字道具时自动摘掉反向里的禁字词，并把 `text_content` 首行（截 12 字）用中文引号写进正向（`the 死亡登记簿 bears legible Chinese characters "死者姓名：林晚；死亡时间"…must follow the surface perspective`）；② 兜底＝`text_edit_service` 局部重绘（已有能力，框内重画不动其余画面）；③ 最后＝正面特写定格镜。**程序贴字从主力降为可选**。
  - **实测质变**：s4 首帧从"封面一排金色伪字"变成纸页上清晰可读的「死者姓名：林晚；死亡时间」，质检由 fail 转 pass（100 分）；s3/s10/s13/s14/s15/s16 全部重跑后 pass。
  - **双人镜"两个人共用一张脸"根因有三层**：① `_compose_prompt` 整段硬编码 `the man on the left / the second man`，只要一方是女性就被写成男人；② 单人图落库的 `solo_prompts_json` 带着"过肩机位"，单人版画出**纯背影**，合成时拿不到这张脸、只能复制另一个人的脸，而 `_solo_prompt` 的剥离只对"回剥兜底"生效、对落库 prompt 不生效；③ 性别字段读错了——正式槽位在 `identity`（`female, 25 years old`），不在 `gender`。
  - **修法**：`_compose_prompt` 增加 `genders` 参数，全篇按 `male/female/person` 说话，并显式要求"一个是 female、另一个是 male，差异必须一眼看出"；`_SOLO_DROP` 补 `over-the-shoulder / from behind / rear view`；落库单人 prompt 也强制过一遍剥离；solo 词强化为 `solo shot, exactly one single character, no foreground shoulder or head` 并**提到句首**（T5 类编码器对句首权重最高，原来插在第 3 位压不住）；新增 `_gender_word()` 从 `identity` 取性别（不再依赖不存在的 `gender` 键）。
  - **实测**：s9 从"两个同款西装短发男"变成"陈默（西装领带、发怒、手拍座椅）× 林晚（黑长发、白衬衫、抬头看）"，同帧、无拼贴、两张脸明确不同，质检 pass。
  - **质检误判修正**：s11 的名单明明在画面正中（手挡了半边），Q2 仍返回空数组判"道具没入画"。改判据：纸类道具在"Q3 有字 + 载体是纸张/单据/表格"时视为已入画（Q2 只说"有哪些道具"，带字纸几乎必然漏报）。
- **冒烟 P9 四条决策落地（#194，2026-12-10）**：用户就 P9 冒烟中暴露的四个问题逐条拍板，本轮全部落地。
  - **① 多人镜换合成方案**：原来"先出单人 + `Qwen-Image-Edit(2511)` 合成"在 8GB 卡上**每次都卡死在 55%**——fp8 的 Edit 模型要 offload 大半，20 分钟都不返回（P9 s9 连跑两次都是 20 分钟超时，一次被超时判死、一次长时间无响应）。改成两步都便宜的路子：**单人A 当 init 的普通 img2img（denoise 0.62，一次采样约 50s）**，A 的脸与构图由 init 直接继承、第二人靠 `_compose_prompt`（含各人 looks / 站位 / 道具）落位；**仍失败则 PIL 左右羽化拼接兜底**（`_side_by_side`，左右各占半幅互叠 40px，接缝不再是硬切）。兜底的意义是把 `failed` 变成"可返修"，保证这一镜一定有画面。
  - **② 道具名与内容不一致 → 改名对齐内容**：P9 的「折叠纸」里装的是一份名单（`序号 姓名 座位 备注 / 1 林晚 12A …`），名字与内容对不上，VL 质检顺着名字去认，反复判 s4/s11「道具没入画」。改名脚本按**内容要素**判断后再改（`text_content` 里要有 姓名/序号/座位 才允许改），并同步改写 `props_json` 与五个提示词字段里的引用；「折叠纸」→「乘客名单」。
  - **③ VL 的道具匹配纳入书册类**：`frame_qc` 的纸类宽容（`_PAPER_RE` / `_PAPER_HIT_RE`）原来只认 名单/车票/文件/纸…，「死亡登记簿」不在其中——VL 在 560 分辨率下只会说"一本深色小册子"，判据却要求它说出"登记簿"三个字，于是 s4/s11 永远 fail（其实册子就在手里）。补 `簿 / 册 / 卷宗 / 台账 / 名录`，让"册子 / 簿册 / 本子"这类粗粒度描述也能命中。
  - **④ 书册封面标题由程序贴（含透视形变）**：`design_board` 新增 `is_book_prop` / `book_cover_quad` / `book_title_overlay` / `blank_book_ink` 四个函数。
    - `book_cover_quad` 三路从严到宽找封面四角：**暖深色块**（封面典型色，`V<142 且 r>b`，夜街暗部是冷色 `r<b` 被排除，实测 s4 首帧的深棕簿册正是这一路找到的）→ Canny 最大四边形 → 中心偏上横条的默认框（带 3% 上宽下窄微透视）。
    - `book_title_overlay` 把标题按这个四边形 `warpPerspective`，**字体跟着封面角度变形**；颜色按封面亮度自动选（深封面烫金 + 深描边、浅封面深墨 + 浅描边），alpha 0.94；红色印章/贴纸区域同样避让。
    - `blank_book_ink` 解决"两层字打架"：`blank_paper_ink` 认的是亮纸（`paper_quad` 找白底），深色封面一个像素都找不到，程序标题只能叠在模型自绘的伪字上。这里反过来找**封面内比底色亮 26 以上的细笔画**再 inpaint；用 15×15 开运算先提取"大块高光"并从 mask 里减掉，否则会在封面上糊出一块灰雾（第一版实测右上角就有一块发白痕迹）。
    - **首测修正**：字号最初取 `lh*0.44`，五个字把整本册子吃满、还横溢到背景；改成宽度 55%、落在封面上部 30% 处，才像"印上去的"。
    - 实测（`_t_194_booktest2.png`）：s4 首帧 `p9_s4_first_00007_.png` → 伪字抹净、封面高光保留、标题烫金贴合封面透视。
  - **⑤ 8GB 卡自动降档**：`pick_model` 里"直取 defaults.default_models"那个分支**直接 return，完全绕过 `vram_gb <= free - margin` 检查**——8GB 卡上无脑取 13.5GB 的 Qwen-Image，每次靠 ComfyUI 逐层 offload 硬撑（出图 50s 起、偶发 OOM），而 registry 里明明有 6~8GB 档能整块进显存。现在直取前补一次显存核对：放得下走默认档（行为不变），放不下自动降到"能放下的最高档"并打中文日志（`[vram] image 默认档 img_qwen_image (13.5GB) 装不下（可用 6.9GB），自动降档 → xxx`）；`/system_stats` 查不到（ComfyUI 没起）时不判断，保持原行为。
- **冒烟 P9 全链路跑通到首帧：查出的真 bug 与闸门（#193，2026-12-10）**：用户要求"从头到尾重新新建一个冒烟测试，发现问题并修复，修完继续跑"。P9（pid=9）已跑到首帧 22/22、VL 质检 21 镜。
  - **本轮最重要的发现：8GB 卡上 Ollama 与 ComfyUI 不能共存**。实测证据链：ComfyUI 空闲时 `qwen3.5:4b` 跑 80 token 只要 **4.8s（17.23 tok/s）**、模型加载 3s；**ComfyUI 出图中**，同样 80 token 的 `/api/generate` 请求 **300 秒不返回**（不是慢，是卡死）。这一条解释了此前所有"LLM 神秘超时"：拆解跑 21 分钟、`confirm-candidates` 300s 超时、槽位补全 90s 超时。修法：`ollama_adapter` 新增 `_comfy_yield(max_wait=60)`，ComfyUI 队列非空时先让路再发请求；`keep_alive` 从 `30m` 收到 `2m`（加载只要 3s，长期占 3.4GB 会挤爆出图）。修后实测 6 个资产槽位重铸从"90s 超时"变成 **6~15 秒**全部成功。
  - **QueuePool 打满**：首帧第一批 22 镜从 s16 起全部 500，根因 `sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 10 reached`。扩到 `pool_size=20 / max_overflow=40 / pool_timeout=20`，加 `pool_pre_ping` 与 `pool_recycle=1800`。
  - **`confirm-candidates` 的 prefill 加 90s 兜底**：服务端其实还在跑、客户端先断开，重试只会越堆越多；超时/异常一律打日志走 `_fb` 兜底，先把实体建出来（槽位可后补）。
  - **`scene_logic` 三道新闸门**（延续"拆解层真实场景逻辑判断机制"）：`R1` 清洗字段补齐 `subject_action` / `blocking`（原来只洗三个提示词字段，所以 s19 的"雨幕"原封不动进了提示词）；`R10 floating_prop`（静物写成"悬浮/凌空"→"被{角色}捏在手中"或"平放在近处座椅上"，英文 `suspended mid-air` → `held in one hand close to the chest`）；`R11 vehicle_furniture`（车厢/机舱里出现"桌面/办公桌/会议桌"→"座椅靠背"）。另加 `R1b broken_clause`（无条件执行）：天气词删完留下的残句收口，处理"在…中闪烁/滴落"这类半个谓语 + 以介词开头的残段。
  - **回放修正 4 条脏数据**：s4「半张…悬在半空」→「被陈默捏在手中」、s8「优雅坐下, 雨水顺着发梢滴落」→「强行挤进车厢并优雅坐下」、s9「拍击桌面」→「拍击前方座椅靠背」、s19「红灯在雨幕中闪烁」→「背景是隧道尽头诡异的红灯」。
  - **纸面文字分行**：`design_board` 新增 `_split_cn_lines(text, per=12, max_lines=4)`，剥掉"…真相/线索/备注："旁白前缀后按标点断行；`note` 分支改用它（原来把整段剧情旁白当纸面字，一行挤不完）。
  - **道具设计板质变**：补完槽位后重出 6 张，`p9_prop11_board_845027322.png` 有完整中文信息栏、红笔圈出名单第 04 行、背面"内部调度批注"与正面不同——正是用户反复强调的"纸上必须有真实内容、背面不得与正面相同"。
- **无限画布关系连线补齐（#192，2026-12-10）**：用户反馈"无限画布中还是有很多没有连线关系上"。截图实测项目 8 的画布是 **10 节点只有 2 连线**——除了同一镜的首帧↔视频，其余全是孤岛。
  - **根因**：`autoFill`（铺满素材）只连"同一镜 首帧→白模→视频"，跨镜承接和资产参考全在另一个需要手动点的 `autoLink` 里；而 `autoLink` 本身也有两处漏：角色匹配要求 `s.characters` 里**完全等于**资产名（拆解写「陈默」、资产叫「陈默 」或带后缀就不匹配），**场景和道具压根没实现**。
  - **把"谁和谁有关系"收成一张规则表** `cvSemanticLinks(nodes, shots, assets)`：① 同镜链 首帧→白模→视频（无白模则首帧直连视频）；② 跨镜承接：上一镜视频（没视频用首帧）→ 下一镜首帧；③ 参考源：角色/场景/道具资产 → 用到它的那一镜首帧（角色查 `characters`、场景查 `scene_name`、道具查 `props`）。
  - **名字匹配不能只用相等**：拆解里镜头写「末班公交-车内」、资产叫「末班公交车」，是同一个东西的两种叫法。`cvNameLike` 先做归一化包含匹配，再按"字符覆盖率 ≥60% 且至少命中 2 字"兜底，否则场景参考会被整体漏掉（这正是之前"没连上"的一半原因）。
  - **三处共用**：`autoFill` 铺完就地按语义连好（不用再点一次按钮）；`autoLink` 复用同一规则只补差；**载入后静默补一次**——用户预期是"打开画布就该看到关系"，而不是每次都手动点。每个项目只自动补一轮（`autoLinkedRef`），避免用户手动删线后被反复补回。
  - **`mergeLinks` 只追加不覆盖**：画布上的线可能是用户表达的特殊关联，重建式覆盖会把它抹掉。另加 `pruneByWhite`：有白模的镜去掉冗余的「首帧↔视频」直连，否则三条线并存会把节点之间的空隙糊死。
  - **按钮报数**：「自动连线」在还有未连关系时显示「还差 N 条」并转成黄色高亮，依赖刻意取节点/边/镜头的**长度**而不是 `doc` 本身——拖节点时每帧都变，重算这一堆名字匹配会拖慢拖动。参考线（一个场景会连到所有镜）描边降细一档、透明度降一档，避免十几条橙线把镜头链糊住。
  - **实测**（`_t_192_links.mjs` 复刻同一套函数跑项目 8 真数据）：语义关系 15 条、未连 13 条，逐条列出为 跨镜 3 条（s1视频→s2首帧 / s2视频→s3首帧 / s3首帧→s5首帧）、角色 6 条、场景 4 条、道具 2 条，补完**孤岛清零**。
- **借鉴 Tela 的四项基础设施全部落地（#191，2026-12-10）**：上一条里评估为"未动，留作后续"的四项，用户回复"1,2,3,4 都做"，本轮全部做完并逐项实测。
  - **① 显存自适应建议 `h3_long_side`**：`api.py` 新增 `_h3_side_advice()`，读 ComfyUI `/system_stats` 的 `vram_total`，按 `<10GB → 960`、`10~15.5GB → 1088`、`≥16GB → 1344` 分档，返回 `{vram_total_gb, vram_free_gb, current, suggested, reason, match}`，挂在 `GET /api/settings` 的 `vram_advice` 里。**按总显存而不是空闲显存分档**是刻意的：空闲值随工作流和上次任务浮动，会让设置面板两次打开给出不同建议，反而不可信。实测 8GB 卡返回 `{"vram_total_gb":8.0,"vram_free_gb":6.9,"current":960,"suggested":960,"match":true}`。前端在「模型档位」里「放大引擎」之后新增「H3 视频长边」字段，带「应用建议 N」按钮与绿/黄提示条——当前值等于建议时不显示按钮，不相等时按钮才出现，避免点了个没变化的按钮。
  - **② 视频产物 `.meta.json` 侧车**：`shot_service` 新增 `_write_meta_sidecar(media_path, payload)`，写同名 `.meta.json`（`with_suffix(".meta.json")`），自动补 `generated_at` 与 `file`。**失败一律 `logger.warning` 静默**——侧车是便利功能，不能因为盘符不存在就把整条生成流程带崩（实测空路径 `WindowsPath('.') has an empty name`、不存在盘 `Z:\` 均不抛）。接入四处：主视频（含 shot_id/episode_id/shot_idx/model_key/weight/family/fps/frames/duration/画幅/首尾帧/提示词/采样）、定点镜 `_still_prop_video`（`model_key="still_plate"`）、首尾帧 `_record_frame`（kind/prompt）。另加 `GET /api/shots/{sid}/artifact-meta`，三级回退：磁盘侧车 → 库里 `AssetImage.meta_json` → 只报文件名加一句「旧产物，没有侧车」，老镜头的参数回看不会 404。前端镜头卡「参数与提示词」里挂 `ArtifactMeta` 组件，**点开才发请求**——不然一页十几个镜头卡会同时打十几个请求。
  - **③ ComfyUI 工作流体检**：新建 `backend/app/services/workflow_import.py`，纯解析不落库：`LOADER_FIELDS`（13 类 loader → 模型字段）、`FIELD_DIR`（字段 → 装机目录中文指引）、`_iter_nodes()`（同时兼容 API 格式与 UI 格式）、`parse_workflow()`（模型引用/采样参数/画幅/输出前缀/节点类统计/UI 格式告警）、`inspect_workflow()`（解析 + 读 ComfyUI `/object_info` 逐个核对，给出 `exists`/`known`/`suggest` 三态，允许 subfolder 前缀差异）。`POST /api/workflows/inspect` 接受 `{workflow:{...}}` 或 `{json:"..."}`；`/object_info` 的枚举带 300 秒 TTL 缓存，免得点一次体检打十几个请求。前端设置页新增第五个 tab「工作流体检」：粘 json 或选文件 → 逐条列出 `✓ 就位 / ✕ 缺失 / ? 未知`，缺失时附相近文件名。实测内置 `video_h3_turbo.json`：17 节点、5 条模型引用**全部就位**、`comfyui_ok=true`；把 `unet_name` 改成 `typo_model.safetensors` 后 `missing=1` 并精准点名；喂 `"not a json"` 返回 400 + 中文原因。
  - **④ 一键启动**：`start.ps1` 流程为「已在运行→直接开浏览器 / 无 venv→建 / `requirements.txt` 的 MD5 指纹没变→跳过 pip / 无 dist→npm build / 起 uvicorn（`Start-Process -WindowStyle Hidden`，日志写根目录 `_server.out.log`·`_server.err.log`）/ 每 2 秒轮询 `/api/projects` 最多 90 秒 / 成功开浏览器并打印 PID 与停止方法 / 失败打日志尾部」。`start.bat` 用绝对路径 `%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe` 调它（回退 `pwsh`）——**踩坑**：本机 PATH 被裁剪，直接写 `powershell` 会报 not recognized。另加 `stop.bat` 杀 8766。`start.ps1` 存为 **UTF-8 with BOM**，Windows PowerShell 5.1 不带 BOM 会把脚本里的中文注释读成乱码直接报语法错。端到端实测：停服务 → 跑脚本 → `[ok] 服务就绪：http://127.0.0.1:8766`、PID 712、指纹 stamp 写入。
- **死代码清理 + 借鉴 Tela 的错误分层（#191，2026-12-10）**：用户拍板"WAL 暂不开 / pose_service 删 / 9 个死函数清掉"，并要求学习 `D:\AIMJ\Tela-H3-Studio`。
  - **删 `pose_service` 整模块**（91 行）：SDXL ControlNet 通道退场后的残留，全库 0 引用。接线体检从"孤儿模块 1"降到 **0**。
  - **删 9 个无调用顶层函数**（188 行）：`golden_structure.episode_beat_block / template_names`、`light_fx.flicker_score / color_drift`、`model_vocab.predict_image_family`、`pipeline_service.batch_end_frames`、`voice_service.voice_key`、`sfx_library.proxy_stats`、`voice_library.voice_sources_public`。用 AST 精确定位（含装饰器与尾随空行）后整段删除，全量 `py_compile` + pyflakes "undefined name" 0 处，42 项回归全绿。
  - **借鉴点一落地：ComfyUI 提交 400 的错误中文化**。原来模型名对不上时直接甩 `"/prompt 失败 400: {原始 JSON 前 500 字}"`，用户看到的是 `value_not_in_list` 加一长串候选文件名。新增 `_brief_prompt_error()` 解析 `node_errors`，按「节点类型 → 字段 → 想要的值 → 该去哪个目录装」输出，例如：`UNETLoader 的 unet_name 找不到 “xxx.safetensors”：ComfyUI 的 models/diffusion_models 或 models/unet 里没有这个文件（可能改名/未下载/换了子目录）`。这是**只在真失败时转化**的写法，不引入误判风险（不做前置阻断式预检——object_info 的模型名与实际模板写法偶有子目录差异，硬拦会把正常生成堵死）。5 个用例覆盖：模型缺失 / LoRA 缺失 / 缺必填输入 / 非 JSON 响应 / 无节点错误。
  - **Tela 的其余可借鉴项（评估后列入待办，同日已全部落地，详见上一条）**：① 按 ComfyUI `/system_stats` 实测显存自动建议 `h3_long_side`（现在 960/1344 要手改，8G 上跑 1344 会卡在采样 2/4）；② 视频产物旁挂 `.meta.json` 侧车（Tela 的 `outputs/xxx.meta.json`，参数可回看复用，Drama Studio 目前参数只在 shots 表里）；③ ComfyUI workflow JSON 导入器（Tela 的 `_parse_comfy_workflow_json`，用户自己改工作流后能同步参数）；④ 一键启动脚本（Tela 的 `bootstrap.ps1` 会自找 Python / 装依赖 / 起服务，Drama Studio 目前要手动 `Start-Process`）。帧网格这块**不用搬**：Drama Studio 的 `_h3_length()` 早已按 17k+5 对齐，且用向上取整（比 Tela 的最近取整更保守，保证覆盖旁白时长；成片拼接用 ffprobe 真实时长，不会漂移）。
- **任务端点自相矛盾修复 + 接线/ORM 双体检（#191，2026-12-10）**：用户第三次要求"检查整个程序，发现 bug 直接修复，需确认的列出来"。
  - **真 bug：`/tasks/{tid}` 的跨项目拦截和列表豁免互相打架**。`list_tasks` 故意放行跨项目的 `running / pending` 任务——GPU 单机共享、任务全局串行，切到别的项目时如果藏起来，用户会看到"GPU 在跑却找不到任务也不知道为什么排队"。但 `scope_middleware._RESOURCE_TABLES` 里挂着 `"tasks": "TaskRecord"`，点「取消」时中间件按 id 校验项目归属，直接 404 拦掉——于是"看得见、点不动"。修法是把 tasks 从 `_RESOURCE_TABLES` 整条移除并写明理由：任务 id 全局唯一、它属于全局队列而不是项目私产，端点只返回值/进度/产物路径，项目隔离交给 `list_tasks` 的查询过滤，不该在这一层再判一次。实测 `/api/tasks?p=999` 200 空数组、`/api/tasks/999999` 404（任务真不存在）、`/api/tasks?p=8` 正常。
  - **接线体检**（`_t_191_wiring.py`，扫模块与顶层函数谁被 import / 谁被调用）：唯一孤儿模块是 `pose_service`（91 行、整模块 0 引用，是 SDXL ControlNet 通道删除后的残留，`pose_path_for_shot` 也在无人调用列表里）。另有 9 个无调用顶层函数：`golden_structure.episode_beat_block/template_names`、`light_fx.flicker_score/color_drift`、`model_vocab.predict_image_family`、`pipeline_service.batch_end_frames`（`batch_videos` 里内联了尾帧逻辑）、`voice_service.voice_key`、`sfx_library.proxy_stats`、`voice_library.voice_sources_public`。这些都是**死代码不是 bug**，删不删进确认清单。特效链路确认是接上的：`shot_service`（847、4772 行）→ `fx_engine` → 内部再调 `lens_flare.layer_flare / light_fx.apply_light+build_plan / contact_fx.apply_contact / impact_fx.apply_impact`。
  - **ORM 字段体检**（`_t_191_orm.py`，从 `db.py` 的 AST 抽出 12 个模型的列，再扫全库"实例.属性 = 值"）：报出 39 处可疑赋值，逐个核实**全部是变量名推断的误报**（脚本把 `Project` 的变量 `p` 猜成 `Prop`、把 `Scene` 的 `s` 猜成 `Shot`、把 `CharacterAppearance` 的 `a` 猜成 `AssetImage`）。用 `hasattr` 直接验：`Shot.qc_status/qc_note/qc_json` 存在、`PromptTemplate.name/content/variables_json/is_default` 存在、`Project` 的 `style_preset/lifelike/genre/light_grade/narrator_voice` 等 11 个全存在、`CharacterAppearance.face_ref_path` 存在、`Scene.anchor_path` 存在。**没有一处给不存在的列赋值**。
  - **GET 全扫的 12 个 404 逐个复核**：`characters/7/{body,layered,white}-mesh-file`、`episodes/5/{fcpxml,final,final-mix,jianying,srt}-file`、`sfx/56/audio`、`shots/56/{cell,white,white-mesh}-file`——全是**产物尚未生成**的正常 404（成片没导、SRT 没做、九宫格没出、白模随 SDXL 通道一起退了），不是端点故障。
  - **SQLite 并发配置进确认清单（没改）**：`create_engine(connect_args={"check_same_thread": False})`，实测 `journal_mode=delete`、`busy_timeout=5000`、`synchronous=2`。理论上后台任务工作线程写库（`update_progress` 每 0.5s commit）+ 前端 15s/5s 轮询会有 "database is locked" 风险，但 `_server.out.log` / `_server.err.log` 里 **0 次** locked 记录，属潜在隐患而非现行 bug。开 WAL 会把 sqlite 变成 3 个文件（`-wal` / `-shm`），破坏"直接复制 .sqlite3 备份"的现有习惯，所以不擅自改。
  - **单测/回归**：`_t_188.py` 25 项、`_t_189.py` 8 项、`_t_188b.py` 9 项全绿（42/42）。
- **#189 五项待确认的落地（#190，2026-12-10）**：用户逐条拍板后的收尾。
  - **① 清掉 59 条孤儿任务**：`_t_189_purge.py`（默认 dry-run，`--apply` 前自动备份）。判定口径是"`project_id` 为空 + params 里引用的实体在库里已经不存在"，两边都满足才算孤儿——分类结果 59 条全部命中、0 条误伤（引用还在的 0 条）。顺手补上两类原先没认出来的引用键：`from_shot_id / to_shot_id`（连贯性/转场类）和 `entity_type + entity_id`（`rebuild_slots` 这种泛型写法），否则这 6 条会被当成"判不出来"漏掉。清理后任务表 82 → 23 条，`project_id` 为 NULL 的从 59 降到 **0**，任务层隔离这才真正闭环。
  - **② 词库不分池**：`prompt-bank` 保持全局共享（跨项目提炼），不做项目分池。
  - **③ #92「首帧双路 IPAdapter 互相稀释」结案**：首帧 2026-12-09 已全量迁到 Qwen-Image，不再走 SDXL + 双路 IPA，稀释这条链路已经不存在了；SDXL/IPAdapter 现在只剩九宫格拼版（`_ipa_gen`）在用，它自己显式传 `ipa_weight`（默认 0.65），不属于这个 bug 的范围。
  - **④ 镜 56 不重跑**：`video_prompt` 尾段的 `dolly in / push closer` 保留现状。
  - **⑤ 跨项目被拦时前端给可读提示**：`api()` 里识别 404 + 文案含"不属于当前项目/本项目/项目"，`window.dispatchEvent('scope-blocked')`；`App` 监听后弹一条顶部提示条（`「该内容不属于当前项目」+「已自动拦下…刷新页面即可」+「知道了」`，8 秒自动消失）。样式落在 `index.css` 的 `.scope-warn`，固定顶部居中、`z-index: 9999`。
    - 为什么用全局事件而不是在每个页面各自 catch：拦截可能发生在任何一个页面的任何一个请求上（切项目后的残留请求、浏览器后退留下的旧地址），端点上做提示必然漏；事件源放在 `api()` 这一个出口最全。
    - 顺带把 `before_insert` 钩子的引用键也扩到 `from_shot_id / to_shot_id / entity_type+entity_id`，以后新建的转场、重铸任务也能自动定归属，不再往 NULL 里堆。
  - **验证**：任务表 23 条 / NULL 0；`/tasks?limit=50&p=8` 200、跨项目 `/shots/56/refs?p=9` 404 且响应体含「该资源不属于当前项目」（前端正则据此触发提示）；`_t_189.py` 8 项、`_t_188.py` 25 项全绿；`npm run build` 通过，产物里 `scope-blocked` / `scope-warn` 均已打进 bundle。
- **全程序体检 + 任务归属治理：72/82 条任务的 `project_id` 是空的（#189，2026-12-10）**：用户要求"检查整个程序，发现 bug 直接修复，需确认的列出来"。这轮是全覆盖扫描，修掉两处真 bug，其余进确认清单。
  - **怎么扫的**：① `pyflakes` 全量静态检查（0 处未定义名，只有 42 条 unused，说明没有 NameError 类地雷）；② 把 openapi 里 63 条 GET 全打一遍真实 HTTP（44 个 2xx、16 个 4xx 全是缺参数、**0 个 5xx**）；③ 全库数据体检（镜头/资产/脸锁/场景锚/override 的文件是否存在、孤儿实体、时长越界、僵尸任务）；④ 前后端接口契约比对（151 个前端调用点 vs 128 条后端路径，动态拼接的 5 处逐个核对 kind 取值，全部对得上）。
  - **真 bug 一：任务表 `project_id` 大面积为空**。实测 82 条任务里 72 条 `project_id = NULL`。根因是创建任务有两个入口——`scheduler/queue.py:create_task()` 会 `infer_project_id()` 并补 `episode_idx/shot_idx` 快照，而 `api.py` 里 **12 处是直接 `TaskRecord(type=..., params_json=...)` 构造**的（`gen_shot_frame` / `shot_video` / `grid9` / `white_model` / `shot_talk` / `chain_next` / `extend_video` …），什么都不填。这批把这四件事一起漏了：
    - 删项目时清不掉残留任务 → 任务被点「继续」就往已删项目（id 复用后的新项目）写产物；
    - `/tasks` 没法按项目过滤，队列页把 A 项目的任务列到 B 项目里；
    - 前端任务标题的"第N集 / 第N镜"全靠快照，没快照就退回按主键猜（历史现场：标题写第 21 集，实跑 id=21 的第 1 集）；
    - #188 的请求级边界对 `/tasks/{tid}` 形同失效（`owner is None` 一律放行）。
    - **修法不是补 12 个构造点**（以后新加的还会漏），在 ORM 层兜一次：`@event.listens_for(TaskRecord, "before_insert")`，插入前若 `project_id` 为空，按 `params` 里的 `shot_id / episode_id / character_id / scene_id / prop_id / asset_id` 反查归属，顺手补齐 `shot_idx` / `episode_idx` 快照。用 mapper 级钩子 + `connection` 直发 SQL（不走 session），所以不会触发 autoflush 递归；显式给了 `project_id` 的不覆盖，引用 id 不存在时保持 NULL 不抛错。
    - **存量回填**：`_t_189_backfill.py`（默认 dry-run，`--apply` 写库并自动备份）把能反推的 13 条写回，剩 59 条反推不出——它们引用的镜头/集在项目清理时已经删了，是纯孤儿（点「继续」会被告知"引用的镜头已不存在"）。这 59 条后来按用户拍板清掉了，见 #190。
  - **真 bug 二：切项目后首屏 404 空白**。`setCurrentProject()` 原先写在 `App` 的 `useEffect` 里。React 的 effect **由内向外**执行——子页面（分镜/资产/画布）的 fetch 比父组件的 effect 先跑，所以切项目的第一屏请求带的是**旧项目号**，正好撞上 #188 的边界判定，被判成跨项目访问直接 404。改成在**渲染期**赋值（只是给模块级变量赋值，幂等，严格模式双渲染也无害），任何子组件的 effect 之前就已生效。
  - **`/tasks` 加项目过滤，但留两类豁免**：`project_id = p` 之外，还返回 `project_id IS NULL`（判不出归属，按 #188 老规矩放行）与 `running / pending`（GPU 单机共享、任务全局串行，若按项目藏起来，切到别的项目就变成"GPU 明明在跑却看不到任务、也不知道为什么排队"）。
  - **体检结论（没修的，写清楚为什么）**：数据层只有"9 个镜头 `needs_end_frame=1` 但还没出尾帧"，这是正常未完成状态不是脏数据；`prompt-bank/harvest` 会全库扫提示词提炼词库——词库本身是跨项目的共享机制，是否要按项目分池需要产品决策，进确认清单；`asset_service` / `continuity` / `script_service` 里几处 unused 局部变量是删代码后的残留，不影响行为，没动。
  - **单测**：新增 `_t_189.py` 8 项（补齐归属 / 按 episode 反推 / 不覆盖显式值 / 空 params 不炸 / id 不存在不炸 / 清理）；回归 `_t_188.py` 25、`_t_188b.py` 9、`_t_187_scan.py`（0 处跨项目引用）全绿；前端 `npm run build` 通过。
- **双重边界校验：请求级查 id 归属 + 文件级查路径归属（#188，2026-12-10）**：用户原话——"增加双重边界校验，确保跨项目不会串用"。#187 解决的是"数据层怎么串、存量怎么清"，这一版补的是**运行时的两道闸**：谁也不许拿自己的 id 去读别人的东西。
  - **第一重（请求级，新增 `app/scope_middleware.py`）**：`ProjectScopeMiddleware` 是一个 ASGI 中间件，在任何路由之前解析"当前项目号"，取值优先级 **路径 `/api/projects/<n>/` > 查询串 `?p=` > 请求头 `X-Project-Id`**。拿到 pid 后看 URL 形状：`/api/<资源>/<id>` 用正则 `_ID_PATH` 映射到表（`shots→Shot`、`characters→Character`、`scenes→Scene`、`props→Prop`、`assets/asset-images→AssetImage`、`episodes→Episode`、`tasks→TaskRecord`），`/api/entities/<类型>/<id>` 走 `_ENTITY_TYPE_TABLE`。查出该行的 `project_id` 与 pid 不等就 **404「该资源不属于当前项目」** 并打印 `[#188] 拦下跨项目请求`。同步查库用 `asyncio.to_thread` 包住，不阻塞事件循环。
    - 刻意的取舍：**实体不存在时放行**，交端点自己 404。中间件不该把"你查了个不存在的 id"和"你越界了"混成一件事，否则排查时看不出区别。
    - `main.py` 里**先 add 这个中间件、后 add CORS**。Starlette 的中间件是后加的先执行，这样 CORS 在最外层，404 也带跨域头，前端 `fetch` 才拿得到状态码而不是 network error。
  - **第二重（文件级，`path_allowed(pid, path)`）**：中间件只管 id 对不对，管不了"id 是对的、但行里存的路径指向别项目"。这层判路径：落在 `data/projects/<n>/` 下则 `n` 必须等于 pid；**不在 projects 根下的一律放行**（风格样图、音效库、ComfyUI 输出本来就跨项目共享，与 #187 的 `owns_path` 同一口径）；pid 为 None 时放行，兼容旧链接。
  - **接入的出口（8 处）**：
    - `/assets/{aid}/file`、`/asset-file-by-path`——后者新增可选参数 `p`，失败打 `[#188] 拦下跨项目文件`。
    - `/shots/{sid}/frame-file`、`/shots/{sid}/video-file`——**这俩是最险的**：`first_frame_path` / `video_path` 是绝对路径，id 校验完全看不出来，一旦脏了前端就会把别项目的画面直接渲染到本镜卡片上（`_t_188b.py` 用真实 API 验证：把镜 56 的首帧路径指向临时项目 99，请求照样 404）。
    - `/shots/{sid}/grid`、`/shots/{sid}/cell-file`——顺手修掉两处**按 `kind=="grid9"` 全库扫**的写法（与 #187 修的那 5 处同类问题），全部加 `AssetImage.project_id == shot.project_id`；格子文件再叠一层 `path_allowed`。原来靠 `meta.shot_id` 匹配，`asset_images.id` 一复用就会把别人家的九宫格当成本镜的历史宫格。
  - **前端配套**：`App.jsx` 里加模块级 `CURRENT_PID` + `setCurrentProject()` + `withProject(path)`，`api()` 统一 `fetch(API + withProject(path))`——只给**没有** `p=` 且路径不匹配 `^/projects/\d+` 的请求补 `?p=`，已带的不重复加。`App` 里 `useEffect(() => setCurrentProject(projectId), [projectId])` 保持同步。另外 6 处直接拼 `asset-file-by-path` 的 `<img src>`（参考缩略图、场景锚缩略图两处、画布三处）手工补了 `&p=`——这些不走 `api()`，是纯 img 请求，最容易漏。
  - **单测**：`_t_188.py` 25 项全绿（`path_allowed` 7 / 路径解析 7 / 真实 HTTP 9 / 兼容性 2）；`_t_188b.py` 9 项全绿（污染首帧、污染视频、回滚、库与目录还原）。回归 `_t_187.py` 43、`_t_186.py` 35、`_t_184.py` 25、`_t_183.py` 30 全绿。
  - **与 #187 的边界措辞修正**：#187 里写的"`/asset-file-by-path` 不校验项目号、`/shots/{sid}/*` 不做项目校验"两条，**本版已全部补上**，作废。
- **跨项目隔离闸门：资产/分镜/画布的引用一律不许指向别的项目（#187，2026-12-10）**：用户原话——"各项目之间的资产、分镜、画布应该是独立分开的，不应该存在 A 项目的内容出现在 B 项目里这种情况"。
  - **先摸清"到底哪一层会串"**：数据层是干净的，`characters/scenes/props/asset_images/shots/episodes` 全部有 `project_id`，列表接口也都带过滤；画布更是按文件存的（`data/projects/<pid>/canvas.json`，删项目整目录一起走）。真正会串的是**引用**：`shots.first_frame_path / scenes.anchor_path / characters.face_lock_path / asset_images.file_path` 存的是绝对路径，路径里带着项目目录名，一旦被"手动指定参考图""历史 ref_overrides""删库不删目录"带进别的项目，就再也回不来了。
  - **绕不开的根因是 id 复用**：`asset_images.id` 在 SQLite 上会复用（`#116` 现场：旧项目 17 号图 = 新项目另一张图）。所以"按 id 取图"和"按 kind 全库扫"这两类写法，在删过项目之后就有概率取到别人家的图——实测库里的 `asset_images.id` 已经涨到 507，正是反复建删项目留下的。
  - **新增 `services/project_scope.py`**，三层防御：
    - `foreign_pid / owns_path`：判一个路径属于哪个项目。只认 `data/projects/<n>/` 下的路径，**外部路径（风格样图、音色库、素材库）一律"不判"**——那些本来就该跨项目共享，不能一刀切。
    - `scrub_row`：**读时净化**。记录里指向别项目的路径在出口就置空（顶层字段 + 嵌套 list/dict + `*_json` 字符串列都递归扫）。前端拿不到别人的地址，也就不会把别人的画面渲染到自己项目里。
    - `audit / fix / purge_foreign_references`：全库体检、批量修复、删项目前清引用。
  - **接在四处**：① `GET /episodes/{eid}/shots`（分镜列表）、② `GET /projects/{pid}/assets`（资产总览的 `anchor_path`）、③ `GET /shots/{sid}/refs`（参考溯源面板——生成链路 #184 早就拦了，但面板会把手动 override 里的别项目图当成本镜在用的图显示出来）、④ `GET /projects/{pid}/canvas`（节点里引用了别项目文件只报不删：排版态是用户手排的，删节点不可逆，回一个 `_foreign` 让前端提示）。
  - **删项目前先清引用**：`DELETE /projects/{pid}` 在 `db.delete(p)` 之前跑 `purge_foreign_references(db, pid)`，把别项目里指着这个目录的引用清掉。不清的话，项目 id 被复用后这些路径正好指向新项目的同名文件——就是"删了旧项目、新建项目，新项目里冒出旧画面"的来源之一。
  - **成片编排也收口**：`pipeline_service._ok(p, pid)` 加项目校验并接到全部 13 个调用点。这一环最要命——成片拼接不看资产表、只按路径读文件，`video_path` 里残留一条别家镜头就会被直接拼进成片。
  - **顺手修了 5 处"按 kind 全库扫"**：`_shot_white_assets` / `_white_mesh_assets` / `latest_character_white_mesh / _body_base / _layered_mesh` / `_face_candidates` 全部加 `project_id` 收口。它们靠 `meta.shot_id` / `meta.entity_id` 匹配，id 一复用就串到别人家的白模、网格、脸。
  - **真机端到端验证**：临时造一个「项目 99」+ 一张图，把项目 8 的镜 1 的 `ref_overrides` 同时指向它（角色 + 场景两个槽），再打真实 API — `GET /episodes/5/shots` 里 0 处泄漏、`GET /shots/56/refs` 里 0 次出现该图名（陈默回落本项目脸锁 `p8_portrait7_face_811269121.png`、场景回落本项目锚图 `p8_scene4_main_1964136923.png`）、脸候选里没有它、`GET /projects/8/assets` 里 0 次。验证后 `shots.ref_overrides_json` 与临时项目/图片全部回滚，复查库内仍只有项目 8、`data/projects` 下只有 `8`。
  - **存量体检**：`_t_187_scan.py`（`--fix` 可写库）跑当前库 = 干净 0 处。之前的脏数据已在 #184 的生成侧拦截 + 项目清理中消化掉；这套闸门保证以后不再进得来。
  - **单测**：`_t_187.py` 43 项全绿（路径归属 10 / 顶层净化 6 / 嵌套 6 / JSON 列 3 / 体检+修复 7 / 删项目清引用 5 / 画布 3 / 成片 `_ok` 4）；`_t_186.py` 35、`_t_184.py` 25、`_t_183.py` 30 仍全绿。
  - **边界（明确不做）**：`/asset-file-by-path` 仍只校验"在 data/projects 之内"、不校验项目号——画布节点是按路径存的，加项目号会破坏现有画布；`/shots/{sid}/*` 这类按单 id 操作的端点不做强制项目校验，交给前端与上面的读时净化兜住。这两处若出现实际串台，再按具体路径收紧。
- **真实场景逻辑闸门：给拆解层加一套"常识体检"，并清了一遍存量镜头卡（#186，2026-12-10）**：用户原话——"拆解层里增加一个真实场景逻辑判断机制，避免不符合认知的状态出现，作为脏数据清理修复"。
  - **为什么不能只靠提示词**：#183 已经在 system prompt 里写了"室内不许下雨"，但库里照样躺着 10 个镜头卡写着 `blurred city lights through rain-streaked windows`（那是 #183 之前拆的）。**提示词只管得住"下一次拆解"，管不住"已经落库的脏数据"**，所以这一版做成可复用的纯函数闸门：新拆解落库前跑一次，存量读出来也能再跑一次。
  - **新增 `services/scene_logic.py`**，9 条规则，刻意分两级——**只自动改有唯一正确答案的，判不出的一律只报不改**：
    | 规则 | 级别 | 做什么 |
    |---|---|---|
    | `indoor_weather` | fix | 室内镜剔除降水/湿身（复用 `weather_gate.strip_indoor_weather`） |
    | `indoor_open_sky` | fix | 室内删 `open sky` / 露天 / 天光直射 |
    | `night_sun` | fix | 夜戏把"正午烈日"换成 `cool night ambient light` |
    | `day_moon` | fix | 日戏删 moonlight / 月光 |
    | `headcount_conflict` | fix | 文案说"只有一个人"而 characters 有两人 → 按实际人数改写 |
    | `duration_range` | fix | 单镜收进 3~6 秒（用户口径） |
    | `wet_without_water` | warn | 全镜没有任何水源却写"湿透" |
    | `paper_in_rain` | warn | 室外雨中拿纸（建议另拆定格镜） |
    | `axis_conflict` | warn | 同一角色同镜既在左又在右 |
  - **两条护栏**：① 判不出内外景（`_int_ext` 返回 None，空值或 INT-EXT 双值）时**全部跳过**——宁可漏报一镜，也不要给室外镜误删雨（室外下雨是剧情本身）；② `warn` 只进报告，永远不动文本。
  - **接入点**：`script_service.persist_shots()` 开头 `audit_shots()` + `format_report()`，try 包住（闸门自己出异常不挡落库）；拆解 system prompt 在 #183 那段后加"真实场景逻辑（硬性要求，2026-12-10 用户口径）"段落，把 6 条 fix 规则写成硬约束。
  - **顺手修了 #183 闸门的两处误伤**（清理存量时暴露，只改有唯一答案的那部分）：
    - `\bon (?:the )?(?:wet )?ground\b` 把 `body center of gravity sinks into kneeling position on ground`（跪地）当成降水删掉 → 收窄为只匹配 `on the wet ground`。
    - `\blightning\b` 一刀切把 `screen torn into black and white by lightning flash`（窗外闪电映在屏幕上）删成 `... by flash` → 拆出 `_LIGHTNING_PATTERNS`，只删 `lightning bolt` / `lightning in the sky` / 全屏闪，保留 `lightning flash` 这种室内真实会看到的光。
  - **存量清理实测**（项目 8 ep5，11 镜 + 1 定格镜）：dry-run 报 10 项、全部 `fix` 级、`warn` 0 项 — 镜 1 剔 7 段（雨丝/湿发/湿肩/地上雨点/雨痕车窗）、镜 3~10 各剔 1 段（`through rain-streaked windows`）、镜 11 剔 3 段（劈天闪电/雷云/雨痕车窗）。写库前先备份 `data/drama_studio.bak_186.sqlite3`，`--apply` 写回 10 镜，复查镜 1/3/4/11 的 `video_prompt` 均为 `through windows`，无碎片残留、无语法断裂。
  - **单测**：`_t_186.py` 35 项全绿（内外景 5 / 室内降水 3 / 室外不动 2 / 露天 3 / 夜戏烈日 3 / 日戏月光 2 / 人数冲突 4 / 时长 3 / 湿透无水 2 / 雨中纸 1 / 越轴 1 / 汇总 3 / 不误伤 2）；`_t_183.py` 30 项、`_t_184.py` 25 项仍全绿。`wet_without_water` 首跑不触发的原因记一笔：`_WATER` 里塞了 `wet/damp/湿`（**结果词当来源词用，自己说服自己**），已改为只列水源词（rain/water/splash/sweat/tear/blood/puddle/河/水/雨/汗/泪/血）。
  - **存量清理脚本**：`backend/_t_186_clean.py`（默认 dry-run，`--apply` 写库），日后重拆或换项目可直接复用。
- **纸面文字只给"定格镜"：拆一镜静态道具图呈现名单，全程不过模型（#185，2026-12-10）**：接 #182/#183，用户选了"拆一个独立的正面特写镜、用静态道具图定格呈现文字"。
  - **为什么不能再让模型画**：中景手持纸只有 ~160px 宽，程序贴的中文落到 6~8px；模型自己画的字必然是伪字，而且**每帧字形都在变**——镜 56 的视频尾段模型自己把镜头推到纸上，5 秒里 4 秒是乱码。让 i2v 把纸面拍清楚，本质上是要它"逐帧复现同一段文字"，做不到。
  - **新增"道具定格镜"**（`motion_json` 里带 `still_prop` 即触发，不改表结构）：
    - 首帧走 `_still_prop_frame()`：取道具的 `plain_view` 纯净主视图（纸上本来就是程序绘制的真中文），**不调模型、不调色、不贴字**，直接合成进项目画幅，并记 `qc_status=pass`（固定版没有生成误差，质检无意义）。
    - 视频走 `_still_prop_video()`：ffmpeg 由首帧出片，默认 3% 缓推（`{"zoom": 0}` 可改纯静止），**一次模型都不碰**，纸面文字帧帧一致。
  - **构图上的三个坑（都已实测修掉）**：① cover 裁切会把「序号」「备注」两列切出画——9:16 套一张近方形的纸必然如此，所以改"宽度优先 + 纸面完整"；② 纸外那圈拍摄底色不裁，纸在画幅里只能占 80% 宽，白让字号小一圈——新增 `_paper_bbox()` 按饱和度投影找纸张包围盒自动裁掉；③ 背景第一版用场景图模糊压暗，夜景场景压到 0.52 后上下 20% 就是一块纯黑，像图没铺满——默认改成纸色延展（米色桌面感），要实景感时在 `motion_json` 写 `{"bg": "scene"}`。
  - **ffmpeg 编码器踩坑**：这台机的 ffmpeg 是 ComfyUI 自带版，编译时 `--disable-libx264`，`-c:v libx264` 直接 `Unknown encoder`；改用 `libopenh264`（和 `fx_engine` 成片编码一致）后通过。
  - **真机结果**：项目 8 镜 1 之后插入新镜（id=66, idx=2，原镜 57~65 整体 +1），断点续跑 task 729~735。首帧 `p8_s2_first_00006_.png`：纸占满画幅宽度、6 行名单全部可读（标题 30px / 正文 15px @480 宽）、红圈第 04 行「孙倩 已上车」清晰；视频 `p8_s2_video_00001__fx.mp4`（4s / 24fps / 480×832 / libopenh264 1.4Mbps），抽帧 t=0.2s 与 t=3.6s **文字完全一致、无伪字**，只多了 3% 的缓推。
  - **顺带记录一个已知残留**：镜 56 的 `video_prompt` 仍是"dolly in / push in closer"，模型尾段仍会推近纸面（伪字）。这一镜的成片（task 727）没有重跑，要彻底干净需要把它的运镜改成"停在面部"，由用户决定。

- **资产库的图真正进到分镜里：多人镜每人一张脸 + 参考图归属校验（#184，2026-12-10）**：用户原话——"新建的冒烟测试 P8 模型，生成的新资产库没有被使用，反而用了之前项目的资产库，资产库在分镜的参考图应用匹配需要优化修复"。
  - **数据层其实没有跨项目串**：只读诊断 10 镜，库里只有项目 8 的 2 角色 / 1 场景 / 1 道具，`assets` 目录全是 `p8_` 前缀，`_face_ref_paths` / `_scene_anchor` / `_prop_anchor` 的 SQL 全都带 `project_id`。真正的病在**参数与回退**这一层，查出三个。
  - **① 多人镜只喂第一个角色（用户感受的直接来源）**：`_face_ref_paths(limit=2)` 里"单人 = 脸 + 立绘"两张，第一个角色吃满额度就 `break` → 镜 4/5/6/8/9/10（陈默 + 林晚）拿到的全是陈默的两张，**林晚一张参考都没有**，只能靠文字锚词自由生成 —— 换脸、换衣服、画风漂移。新增 `_multi_face_refs(db, shot, max_people=3)`：每角色一张脸裁图，无脸锁回落 `_latest_front_board`，**不喂立绘**（历史踩过：两张全身立绘会让 Qwen 出 2×3 宫格）。
  - **② `_latest_front_board()` 恒为 None（两层）**：一是写了 `getattr(r, "path", "")`，而 `AssetImage` 的列名是 `file_path`；二是**改完列名仍为 None** —— compose 拼角色板时拆出来的立绘 `p8_board_front_<ver>.png` 根本不写 `asset_images` 表，表里只有整板（1480 宽）和脸裁图，两条都过不了"含 front + 竖版单人"的筛子。改为先按版本号从脸锁反查同版正面立绘（复用 `_outfit_ref_for`），再走表里旧命名兜底。
  - **③ 参考图路径没有任何归属校验**：`ref_overrides_json` 的历史值、`Scene.anchor_path` 的遗留指向、手动指定过的路径，只要文件还在就直接喂编码器 —— 清库只清数据不清目录时，旧项目的图就是"幽灵参考图"。新增 `_in_project(project_id, path)`（相对路径按 `BASE_DIR` 解析后 `relative_to(data/projects/<pid>)`，避免换个启动目录就把本项目图全拦掉）+ `_keep_project_refs()`（丢弃并打印 `[#184] 拦下跨项目参考图`），接在 `_face_ref_paths` 末行、`_multi_face_refs`、`_qwen_frame` 参考序列末、`_scene_anchor` 的 overrides 与 `anchor_path` 两个直返口、`_prop_anchor` 的资产行筛选。
  - **提示词也逐张点名**：多人镜每张脸后面追加 `(that is the character on the left/right; a different person from the other reference images — keep both faces distinct, do NOT merge them)`，否则模型把两张脸平均成一个"既不像 A 也不像 B"的人。进度条文案从写死的"资产脸锁 + 正面立绘"改成按实际来源显示（每人一张脸 / 脸锁+立绘 / 场景图 / 道具图）。
  - **真机验证**：镜 4（特写、陈默 + 林晚）重跑首帧 task 728，日志 `[#184] s4 首帧参考图 2 张: p8_portrait7_face_811269121.png | p8_portrait8_face_1005351404.png`；出图 `p8_s4_first_00002_.png` 双人同框、**无宫格拼贴**，陈默的深蓝夹克 + 胸袋纽扣 + 工装裤与资产板 `p8_board_front_811269121.png` 一致（修前 00001 穿的是带臂章的制服款）。VL 质检仍判 `景别偏中景`（特写 + 双人本来难，与本次修复无关，留给拆解/提示词层）。
  - **单测**：`_t_184.py` 25 项全绿（`_in_project` 8 / 过滤 2 / 立绘回退 5 / 多人脸 6 / 单人镜 2 / 场景跨项目 4），`_t_182.py` 44 项与 `_t_183.py` 30 项仍全绿。

- **室内场景不许出现降水：把闸门从"图层"补到"提示词"（#183，2026-12-10）**：用户看片后的原话——"车内、室内这种场景有下雨特效不符合事实，需要把控住"。
  - **上一轮 #182 只关了图层，雨其实还在**：镜 1 的 `vfx_type=none`，程序层确实没叠雨（室内判据已经摘掉了 `rain` 图层），但成片里雨丝、湿发、湿肩、地上雨点一样不少——因为 `video_prompt` 里本来就写着 `heavy rain streaks visible against the light, wet hair and soaked shoulders, raindrops bouncing on the ground, steady heavy rain falls through the whole shot`。模型一丝不苟照着画。**关图层却留着提示词，等于两套闸门互相抵消。**
  - **新增 `services/weather_gate.py`**：纯文本闸门，`strip_indoor_weather(text) -> (新文本, 命中段)`。英文按多词短语整段删（`heavy rain` / `rain-streaked` / `raindrops` / `wet·soaked·damp` / `puddles` / `snow` / `lightning` / `thunder` / `splash on` / `bouncing off the ground` 等 22 条），刻意不写裸 `\brain\b`——那会误伤 `brain`、`rainbow`、`train`、`grain`、`drainpipe`，实测这五个都保住了。中文按词替换，`雨夜→夜` 保住夜景不把整句抹黑。段级判定：英文段删完实词不足原来的 40% 就整段丢，不留 `visible against the light` 这种碎片。
  - **接进三个入口**：① `shot_service._gate_indoor_weather()` 在首帧提示词组装完之后、`_shot_neg` 之前过一遍；② 视频在 `wrap_video_prompt()` **之前**过一遍（先摘再包模板）；③ `script_service._gate_weather_on_save()` 在拆解落库前清洗 `image_prompt / end_frame_prompt / video_prompt`，新拆出来的镜头不再继承室内暴雨。
  - **负面也挡一道**：室内镜首帧负面追加 `rain, raindrops, rain streaks, wet hair, wet clothes, puddles, wet ground, snow, snowfall, lightning`（模型很爱补"湿润氛围"）。
  - **特效 key 收口**：`_INDOOR_BANNED_VFX = ("rain_storm", "lightning_storm")`，室内镜两个 key 一起剔（车厢里打闪比下雨更离谱）；fx 合成段补一条"室内去掉 lightning 层"。`fog_smoke` 刻意**不**禁——着火冒烟、干冰是室内真实事件，留给拆解自己判断。
  - **拆解层加硬规则**：`int_ext=内` 的镜头不许写雨丝/雨点/雨幕/积水/puddles/wet ground/soaked clothes；室外正在下雨而本镜在室内时，只写「玻璃上有水痕／窗外雨声」，不写雨落在人物身上与地上。下雪、雷电、狂风同理只在室外镜写。
  - **真机验证**：镜 56 重跑视频（task 727）。闸门日志 `[#183] 室内镜 56 视频提示词剔除天气词 7 段`，提示词 1983→1732 字符；成片抽帧 t=1.0s/2.6s 车厢内**雨丝、湿发、湿肩、地面雨点全部消失**，只剩地板金属反光与一颗汗珠。镜 57/58 各剔 1 段（`background:blurred city lights through rain-streaked windows`），首帧提示词本来干净（闸门返回原对象，零改动）。
  - **单测**：`_t_183.py` 30 项全绿（真实 video_prompt / 干净首帧不动 / 中文 / 五个边界词 / 空输入 / 碎片清理 / 负面词），`_t_182.py` 44 项仍全绿。

- **带字纸进道具库 + 室内镜不再下雨（#182，2026-12-09）**：接 #181 冒烟暴露的两个真问题。
  - **修 1 · 带字的纸被当环境陈设丢掉**：根因双份。① `script_service._finalize_props` 只让「全片引用 ≥2 次」的库外道具晋升，名单/票券往往只出现 1 次 → 直接丢；② `text_prop.TEXT_PROP_WORDS` 词表里**有「名录」却没有「名单」**，`surface_text("乘客名单")` 返回空串，纸面自然没字。改法：词表补齐现代都市题材全部带字纸（名单/清单/名册/登记表/签到表/座位表/排班表/价目表/表格/申请单/台账/病历/处方/车票/公交票/门票/机票/月票/乘车证/小票/收据/发票/账单/汇款单/通行证/工作证/学生证/出入证/工牌/名片/报纸/通知/启事…），`TEXT_PROP_EXCLUDE` 追加「表格软件/票据夹/名单夹」；`_finalize_props` 晋升条件改成 `cnt>=2 or _is_text_paper_prop(name)`（英文按整词去复数匹配，避免 `playlist` 命中 `list`），带字纸的 description 写死「牌面必须有真实内容，text_content 给出 3-5 行可读文字，禁止画成空白纸」；拆解 schema 新增 `text_content` 槽位，system prompt 加硬规则。
  - **补全阶段两处会反悔的地方也堵了**：`_PREFILL_RULES["prop"]` 原文有「纸上/屏幕上不许写可读文字或数字」，会把 LLM 吓到不敢填 `text_content` —— 已注明这是唯一例外、这串字不进底模提示词而由程序画，所以不会产生伪字；`api.py._slots_for` 加 category 保护，候选自带 `core/bond` 时不许被补全降级成 `ambient`（实测补全把「纸质名单」判成了环境陈设）。
  - **修 2 · 室内镜也在下雨**：`fx_engine._FX_MAP["rain_storm"]` 返回全屏 `rain` 层，`shot_service` 没有内外景判据。新增 `layer_rain_glass()`：90×density 颗水珠（半径 1.5~4.5px）缓慢下滑 + sin 横向摆动，珠体 + 沿下滑方向拖尾，alpha 封顶 0.5，并带中心淡出（中心权重 0.28 / 边缘 1.0，避免水珠落脸被读成汗）。`shot_service` 新增 `_indoor_shot()`（`INT/EXT`、「内/外」双值、空值 → 一律返回 None 不动，宁可不改也不瞎猜）+ 三段治理：室外原样、室内且文本提到「窗」→ 换 `rain_glass`、室内没提窗 → 雨层直接去掉，三条都落日志。
  - **真机验证**：重拆 ep5 两次（task 722/723）→ `prop_notes.skipped` 里「纸质名单」消失、走 `_finalize_props` 自动晋升（props id=10，`text_content` 5 行）；道具图 task 725 出图，**主视角平铺图上真印着中文名单**（序号/姓名/座位/备注 6 行，红笔圈出第 04 行「孙倩 已上车」），板面下方「正面/背面」两张样张内容互不相同（背面是「内部调度批注」），符合「背面不得与正面相同」；`main_plain` 单图也带字，分镜当参考/init 不会是白纸。镜 56 重跑视频（task 726）成片抽帧 t=1.0s/2.5s：车厢内干净，无全屏雨丝（`vfx_type=none`）。
  - **顺带修掉本轮自己引入的崩溃**：道具板拼版在 `can't measure length of multiline text` 上失败（task 724 failed）——`_text_strip()` 直接拿多行 `text_content` 喂 `draw.textlength()`。改成先按 `\n` 拆行、按「行数 + 最长行」一起定字号、逐行左对齐画、溢出裁尾。
  - **又挖出一个老 bug**：`is_flat_prop()` 的反例表用子串匹配，`standard A5 paper` 里的 `standard` 命中 `stand` → 一张标准纸被判成非扁平，正反面样张不出、退回单行 strip（多行即崩）。反例改成整词（容复数）。回归自检：`paper sheet/ticket/bus ticket/notebook` → True，`ballpoint pen/pistol/bookend/photo frame stand` → False。
  - **单测**：`_t_182.py` 44 项全绿（带字纸识别 18 / `_finalize_props` 7 / 回归 1 / `text_prop` 4 / 室内判定 7 / 玻璃雨痕层 5 / `render_frame` 2）。：SDXL 首帧退役（#178~#180）之后的回归验证。历史项目与历史产物清掉，新建 `冒烟测试 P8`（9:16 / `anime_2d`），**全程只用 HTTP API 驱动，一次界面都没点**——前端 SPA 没有路由（全靠 stage state），脚本化点按容易假阳性，走 API 反而能确定"每一环真的跑了"。
  - **链路与耗时（真机 RTX 4070 Laptop 8GB 实测）**：大纲 task 713 → 剧本 714（~1 分钟）→ 拆解 715（9 镜）→ `confirm-candidates` 槽位重铸（`base_prompt` 669/701/1474 字符，非空）→ 资产 716/717/718（角色板 5 步 + 场景板 4 步，**6 分钟**）→ 首帧 719/720（**40-50 秒/镜**）→ 视频 721（H3 turbo + rain/fog 后期 + 光影稳定，**90 秒**）。
  - **首帧迁 Qwen 后的实际效果**：镜 1 特写一次过，VL 质检 `pass`「六项通过（100 分）」；人物与资产板同脸，**手里的乘客名单是带表格和字迹的纸**，不是白纸——这一直是用户反复提的点，这次在无人干预的默认链路里自然成立了。镜 2 中景同批出图也正常。
  - **`confirm-candidates` 的派单口子还在**：它只给**本次新建**的实体派 asset 任务，同名 dup 不再派；要重出图必须走 `POST /api/regenerate`。本轮属性资产出图就是走 `/regenerate`，三个任务串行跑完。
  - **两个真问题记在案（本轮没修）**：① 拆解把「纸质名单」判进 `prop_notes.skipped`，导致本项目道具库为空——与"带字的纸必须进道具、且要写牌面文字"的口径直接冲突，需要把"带字的纸/票据/名单"从 skip 名单里摘出来；② 雨层是全局叠加，**车内镜也在下雨**（`int_ext=INT` 没有关雨判据），这是"背景凭空加元素"的典型，应按内外景关掉室内雨。
  - **截图 11 张**（Playwright + 系统 Chrome，1680×1050，`0 pageerror`）：项目中心 / 剧本 / 资产 / 分镜 / 画布 / 配音 / 成片 / 配置四页签（模型档位、LoRA 与加速、服务与路径、音色源），落 `docs/screenshots/`，README 新增「最新一轮冒烟（#181）」小节引用。
  - **README 同步**：hero 图换成分镜页（能看到首帧 + 质检绿标 + 逐镜特效 chip）；标签 `sdxl` → `qwen-image` + `minimax-h3` + `sdxl-refine`；配置章节那句"首帧/九宫格模板绑死 SDXL"改成"只剩九宫格拼版与 3D 白模 refine 两条用途"；实测数据表补 Qwen 首帧 ~40-50s 与 H3 turbo 单镜 ~90s。

- **清掉 SDXL 首帧的死代码尾巴（#180，2026-12-09）**：接 #179，用户一句"一起清"。
  - **删了 7 个函数，260 行**：`_img2img`(21) / `_cn_plan`(100) / `_pose_preflight`(30) / `_pose_ratio`(12) / `_trim_hint_cache`(15) / `_cn_hint_fit`(44) / `_face_crop_path`(38)。后四个是"连带死"：`_cn_hint_fit` 调 `_trim_hint_cache`、`_pose_preflight` 调 `_pose_ratio`。删前用 AST + `backend/app` 全目录逐文件扫过，**除定义处外零引用**。
  - **删法用 ast，不数行号**：`tree.body` 里按名字取 `lineno..end_lineno`，从后往前删（否则前面删完后面行号全错），顺带往上吞掉紧贴函数的那段注释块（那段注释讲的就是这个函数，留着会变成孤儿）。删完把 3 个以上连续空行压回 2 个。
  - **常量一起清**：`CN_POSE_MIN_RATIO`、`CN_MODE_DEFAULT`（只被 `_cn_plan` 用）、`IPA_WEIGHT=0.5`、`IPA_WEIGHT_LEGACY=0.75`（首帧通道退役后零引用）、`QWEN_FRAME_SIZES`（引擎分流时代的景别白名单）、`FRAME_WF="scene_sdxl.json"`（首帧模板，随 `_gen_frame` 的 SDXL 段落一起失效）。
  - **有四个常量刻意留着**：`CN_DEPTH_W` / `CN_POSE_W` / `CN_POSE_END` / `CN_DEPTH_END` 与两条 `IPA_WF*_CN` 模板 —— 它们被 `_ipa_gen` 内部引用，而 `_ipa_gen` **还活着**（九宫格拼版用它）。`_ipa_gen` 的 `cn` 参数现在恒为 None（规划器没了），但分支保留成通用能力，删了将来要给宫格加 depth 就得整段重写。docstring 已改写说明这一点。
  - **`ref_image_key` 的注释也改了**：原文写"参考生图（首帧锁脸通道）底模"，容易让人以为首帧还在用它；实际只剩九宫格。
  - **验证**：`ast.parse` 通过；全目录扫描"已删函数名 + `(`"残留 = 0；`import app.services.shot_service` 成功；起后端跑镜 44 首帧（任务 711，Qwen 正常出图）；**跑了一次九宫格**（镜 45，任务 712，`宫格与 9 格候选写入资产库`）确认 `_ipa_gen` 与那批 CN 常量没被删坏——这是本轮唯一有真实回归风险的地方。
  - **顺手补一个漏提交**：`fx_engine.py` 里 `build_plan(..., segment=bool(light.get("segment", True)))` 这行是 #178 的改动但当时没进 commit（当时只 add 了六个文件）。它控制"光影分段"能否从 `shot_service` 一路传到 `build_plan`，漏了就等于 #178 的④只生效一半（`build_plan` 默认 `segment=True`，所以行为恰好一致，属于侥幸）。本次一并提交。

- **SDXL 退出首帧链路（#179，2026-12-09）**：用户看完 #178 的 A/B 对比后拍板"退掉 SDXL 首帧通道，保留 refine 和 grid 两条轻量用途"。执行的是**删代码**，不是加开关。
  - **删了什么**：`_gen_frame` 里 171 行 SDXL 首帧实现——双路/单路 IPAdapter 锁脸、槽位分配（脸/场景锚/道具主体）、ControlNet depth+openpose 规划、骨架预检、尾帧 img2img 续接、纯文生图兜底。现在函数从提示词组装直接 `return await _qwen_frame(...)`，中间没有第二次判断。
  - **顺带作废的还有一段"假选型"**：`_gen_frame` 开头原本按风格族从 SDXL 池点名底模（3d/photo→RealVisXL、anime/paint→AnimagineXL）并写进 `task.model_key`，但真正通道是 Qwen —— 于是任务列表里显示的是 SDXL 底模名，实际出图是 Qwen。这段一起删了，`task.model_key` 现在由 `_qwen_frame` 的 `pick_model(..., model_key="img_qwen_image")` 写，实测任务 709/710 落库都是 `img_qwen_image`。
  - **`frame_engine=sdxl` 怎么处理**：不报错、**降级成 qwen**，并在任务进度里写一句 + 落一行日志 `[frame] s6 请求 frame_engine=sdxl → 已停用，降级 Qwen-Image`。理由是进度条这条活不过半秒（紧接着被 Qwen 的 0.18/0.22 覆盖），而 `_server.out.log` 事后可查。不抛错是为了旧前端、旧脚本、任务重放不至于把整镜打成 failed。API `ShotGenBody.frame_engine` 保留（兼容），注释改成"sdxl 已停用，降级 qwen"。
  - **留给 SDXL 的两条用途，确认仍在**：① `refine_img2img`（3D 白模，锁 `img_realvisxl`，`allowed_families={"sdxl"}`）；② `grid_storyboard`（九宫格拼版，`ref_image_key(fam)` + sdxl 池 + `_ipa_gen(ipa_weight)`）。两条都实测读代码确认没被这次删除波及。
  - **前端同步清掉两个骗人的旋钮**：分镜页原有一排「锁脸 0.55/0.70/0.85」+「构图 depth/both/off」+「深度强度」——首帧不再走 IPA/ControlNet 后，这三个传到后端只会被忽略，界面却看起来还在控制构图。现在删掉「构图」「深度强度」两个下拉与对应 state；「锁脸」保留并改名为「九宫格锁脸」（只有拼版还在用），`gen()` 里 `ipa_weight` 只在 `kind==='grid'` 时才带。设置页两条 SDXL 档的 hint 也从"首帧 IPAdapter 锁脸底模"改成"九宫格拼版/3D 白模底图用"。`npm run build` 通过（946.78 kB）。
  - **死代码留了清单**：`_img2img` / `_cn_plan` / `_pose_preflight` / `_cn_hint_fit` / `_face_crop_path` 现在零调用点，没删（删要连带清 `CN_*` 常量与 hint 缓存目录，属独立清理），已在文件头注释标成"原 SDXL 首帧专用、别再往里加东西"。`_ipa_gen` 不算死代码：九宫格在用。
  - **真机验证**：镜 45（中景）带 `frame_engine=sdxl` 提交 → 任务 709 出图，`model_key=img_qwen_image`，画面与资产板同族；镜 46（特写）同样带 sdxl → 任务 710 + 日志确认降级。两张都进了镜头卡（`p6_s5_first_00016_.png`、`p6_s6_first_*.png`）。

- **接触增幅 / 光影分段 / 逐镜特效开关 / 首帧通道可强制（#178，2026-12-09）**：四条来自同一轮拍板（用户逐条过完十项决策）。
  - **接触"再重点"**：`contact_sag` 2.6→**4.6**（≈短边 0.96%）、`contact_rebound` 0.9→**1.5**、`contact_settle` 0.45→**0.60**（落得更慢更沉）、`contact_grip_hold` 0.06→**0.10**（≈2.4 帧@24fps，卡帧才看得见）、`contact_push` 1.4→**2.4**。原值确实偏保守——2.6px 在 960 高度的片上不到 0.3%，肉眼看是"信号抖了一下"而不是重量。
  - **光影分段（用户选"分段取基准"而不是全片统一）**：`light_fx.build_plan(..., segment=True)` 先用 `_smooth`（边缘复制的移动平均，避免把片头片尾拉出假边）压掉高频，再用 `_segments` 做**最小残差分段**（`thr=0.10`、`min_len=10`、`depth=2` → 最多 3 段），每段取自己的中值当曝光基准，`tint` 也按段算，返回值多一个 `segments`。全片中值的问题：一集里"夜戏→开灯→白天"会被压成同一个亮度，关灯那一下等于没拍。
  - **分段判据踩了两版**：中值滤波对"周期 2 交替"无效（窗口 5 帧时 3:2 分裂，仍然隔帧翻）；拿"两半中值之差"当判据会把刀口选在片头（k=10 与 k=60 算出同样的 0.21）。最后用最小残差：把每段压成自己的均值后的残差平方和最小化，才是"这里真的换了一段"。
  - **单测** `_t_light4.py` **11/11**：稳定片不切、交替闪烁不切、开灯切在 60、闪白单帧不切、短片不切、台阶保留 0.259 vs 0.475、段内 std 0.0103→0.0000、全片基准版会把后段压到 0.426。
  - **逐镜特效开关（用户要前端开关）**：`shots.fx_off`（逗号串，值 `all` / `vfx` / `rain` / `fog` / `lightning` / `flare` / `light` / `impact` / `contact`）。`shot_service` 在 fx 段开头解析成 `_foff` / `_alloff`，`fx_layers` 按 kind 过滤，`flare` / `impact` / `light` / `contact` 四个显式追加的分支各自加 `not _alloff and "x" not in _foff`。分镜页参数区加一排 chip（雨/雾/闪电/光晕/光影/冲击/接触），关掉的显示 `✕xx`，写回走原有 PATCH。**新版列必须重启后端**（`_ADDITIONS` 只在启动时跑迁移），否则 `no such column: shots.fx_off`。
  - **首帧通道可强制**：`POST /api/shots/{sid}/frame` 之前**没有暴露** `frame_engine`（只有 `_gen_frame` 内部支持），于是想 A/B 对比也切不到 SDXL——这次请求被 auto 静默吞成 Qwen（任务 707 的 stage 写着"Qwen 首帧参考图 2 张"）。`ShotGenBody` 补 `frame_engine`（`qwen`/`sdxl`/`auto`）并写进 `params_json`。
  - **A/B 实证（镜 42，同 `fixed_seed` 同提示词）**：SDXL 版（双 IPA + ControlNet）**结构崩**——腿劈叉、躯干比例错、碎玻璃贴在脸前当图层、斜白光条纹像渲染故障；Qwen 版坐姿/方向盘/夜色碎玻璃全部成立，脸也与资产板一致。结论落成一句话：**SDXL 的问题不是"画风不同"，是"结构站不住"**，精确站位的收益抵不过结构崩坏的代价。产物 `_test/cmp_sdxl_vs_qwen.png`（972×878，左右并置）、`cmp_s42_sdxl.png` / `cmp_s42_qwen.png`，脚本 `_t_cmp.py`。
  - **对比完的收尾**：镜头卡 `first_frame_path` 指回 Qwen 版（`p6_s2_first_00022_.png`），SDXL 那张只留在 `_test`，不污染镜头卡。

- **镜头光晕：位置由镜头几何决定，不是画面内容（#177，2026-12-09）**：要求是"生成视频时加上 Lens Flare"。这条和雨雾不同——光晕不是"画面里有什么"，而是**镜头这个光学器件对强光的反应**：鬼影（ghost）、横向拉丝（anamorphic streak）、整幅雾化（veil）。位置由镜片组几何决定，和场景内容无关。模型不知道镜头在哪，让它"画光晕"只会得到随机光斑，而且会把光晕糊在物体表面上（车灯的光晕铺在车漆上），一眼假。所以：**提示词只写光源本身，光晕由程序叠**。
  - **三条真实性约束**写进了模块 docstring，也是踩出来的：① ghost 必须沿"光源—画面中心"连线出现在**另一侧**；② 强度必须呼吸（`0.86+0.14*sin(5.1t)`，每个 ghost 相位错开），恒定亮度像贴图；③ 颜色要分光（冷白→青紫 ghost/蓝 streak，烛火花灯→琥珀），纯白鬼影最像"加了个滤镜"。
  - **第一个坑（几何）**：ghost 坐标按 `0.5+(0.5-px)*f*2.0` 算，`*2` 直接把一组鬼影推到 x>1 出画，画面上只剩"一团雾"，还以为强度不够。改成 `f=0.85~1.55` 且不乘 2，鬼影才稳稳落在对侧。
  - **第二个坑（形态）**：拉丝第一版 y 半径 0.9% 高度 + 1.2 次方衰减，出来是一条**1px 硬边的白划痕**。改成 2% 高度 + 2.6 次方衰减才柔。
  - **第三个坑（混合方式）**：一开始走 over（`out*(1-a)+rgb*a`，雨雾用的通道），结果暗部被洗成灰雾——over 是"用这个颜色覆盖掉"。光晕是光叠加，必须走**加法**（`out+rgb*a`），暗部得到"发光"而不是"变灰"。
  - **第四个坑（分光）**：整幅一个 rgb 在**亮背景上等于没做**（雾、白墙、雪地），叠加后与背景同色。改成按各分量强度加权配色：core/halo 近白 `(1,.98,.94)`、ghost 用光源冷色、streak 用更饱和的蓝、veil 用光源色，`rgb = Σ(C_i*a_i)/Σa_i`。
  - **第三个镜头为什么看不见**：拿镜 43（全片最亮、雾最重的镜）验证，肉眼看几乎无差——不是没生效，是光晕本身在亮背景上就该弱。量测才客观。
  - **不走 vfx key 通道**：`_FX_MAP` 里加过 `lens_flare` 又删掉——vfx key 只说明"有没有这类效果"，而光晕需要"光源在哪"。由 `shot_service` 显式追加 `{"kind":"flare","plan":...}`。
  - **触发用文本认词**：`flare` 拆解字段优先，其次 `light`/`atmosphere`/`vfx_note`/`vfx_type`（#173 的教训：判据太窄会永久不触发，ep1 15 镜零命中）。七种光源色表 `FLARE_KINDS`（headlight/streetlight/screen/flame/lightning/moon/sunlight），每个带强度系数；方位 `_POS_WORDS` 九例取不到默认左上偏中 (0.26,0.24)，逆光最常见构图。
  - **拆解层**：`SHOT_SCHEMA` 新增 `flare`，措辞刻意写成"只写光源在哪、什么色，**不要写加光晕**"——写指令只会让模型把光斑画在物体表面。指令条款同时封掉"加 flare / 镜头里有光斑"。
  - **实测**：`_t_fl1.py` 26 组全过（七种光源认词、方位九例落象限、无光源/关闭返回 None、gain 与 kind 系数相乘、alpha 上限 0.92、veil 并入 alpha 且四角 >0、cache 不重复增长）。`_t_fl2.py` 在 #170 的 33 帧底片（480×832）上叠三种光源出 `_test/flare_compare.png`：车灯左上→右侧斜向蓝带+鬼影、烛火右侧→左下柔光带、闪电正前→中央亮核+横贯拉丝。`_t_fl3.py` 拿镜 43 原片走真实合成 `shots/fl177_manual_fx.mp4`（4.87MB，544×960/24fps），编码链路正常。
  - **真机端到端**：镜 42（"闪电划过车窗"）PATCH 光晕描述后重生成视频，任务 705。
  - **第五个坑（顺序，本轮最要命）**：光晕一开始和雨雾一起进 `render_frame`，然后才跑 `light` 矫正。light 的目标是"全片中值"，光晕先把画面提亮，light 又把整幅拉回去——**正好把它抹掉**。量测能看出差别（右上角比周围高 15），肉眼完全看不见。改成在 `composite_video` 里把 kind=="flare" 的图层**分离出来，在 light 矫正之后单独叠**；顿帧要复制的 `held` 取"light + flare 之后、闪白之前"。物理上也对：光晕是镜片在成像前发生的，属于最后一道。
  - **摊在台面上的老 bug（比本条严重）**：`shot_service` 在 fx 合成**之前**就写了 `shot.video_path = out[0]`（原片），合成完 `out=[dst]` 却没写回 → **镜头卡指的永远是没特效的原片**，磁盘上多一个 `_fx.mp4` 没人看。#173/#175/#176 和本条全部白做，而且不报错。已补 `shot.video_path = str(dst)`，并把镜 42/43 已有的 fx 版手工写回库里。
  - **参数**：`flare_gain` 从 0.42 提到 0.55（0.42 在暗场景里也只是"一点点雾"）。**亮背景上光晕本来就弱**，这不是 bug：雾、雪、白墙、大片反光会让加法叠加无从发挥。要更显眼，给暗场景，或单独抬 `flare_gain`。
  - **可调**：`settings.fx` 新增 `flare_enabled`(true) / `flare_gain`(0.55) / `flare_ghosts`(5) / `flare_streak`(0.55) / `flare_veil`(0.035)；分镜页在「接触」三输入后加「镜头光晕」输入框，卡片头显示 `· 光晕：xxx`。

- **接触动力学：抓握的卡、承重的沉、开合的甩，交给时间轴（#176，2026-12-09）**：要求是"生成视频时加上 Contact Dynamics"。这条和 #173 冲击力是**同一件事的两面，必须分开**：#173 管"表达的强度"（打中那一下的闪白/震屏/拉伸/顿帧），这条管"接触是否成立"（重量落下去、抓住那一下被带走）。所以两者**互斥**——`plan_contact` 第一件事就是看这镜有没有冲击，有就直接让位。一镜里既闪白又下沉，互相抵消，什么都看不出。
  - **为什么不能只写提示词**：接触形变本身（皮肤被攥出凹陷、布料绷紧）模型能画一部分，写进提示词；但"重量落下来"是**时间轴上的事**——整幅沉一下再回弹，抓的那一下卡住一帧。扩散模型逐帧独立生成，画不出"相对上一帧的位移"，#170 速度矢量、#173 顿帧、#175 闪烁是同一个结论。
  - **三档，而不是一套参数**：`grip`（抓/攥/掐/拽/按住）→ 卡一帧 + 横向微推；`weight`（落地/坐下/跪下/摔倒/砸下/踩实）→ 接触后 100ms 内下沉到 2.6px 峰值，随后阻尼余弦回弹（过冲约 -0.9px），settle 0.45s；`open`（推门/掀盖/拔刀/拉抽屉）→ **纯提示词，程序层不动画面**（门的开合是物件自己的运动，整幅位移表达不了）。
  - **幅度刻意做小**：2.6px / 卡 1 帧 / 1.4px 微推。再大就像信号不稳而不是重量。代价是"可能看不出"，所以真机验证不靠肉眼，靠逐帧位移量测。
  - **`_shift_y` / `_shift_x` 边缘复制填充**：整幅平移必然露出边，黑边比"没动"更伤。做法是复制最外一行/列。
  - **回弹曲线踩了一版**：第一版 `sag*cos(pi*d*1.15) - rebound*sin(pi*d)*0.5`，d=1 时残留 `-0.86*sag`（约 2.2px 向上），到 0.8s 才突然跳回 0——画面会"挂着"再"跳一下"。改成 `(sag+rebound)*(1-d)²*cos(2π*0.8d) - rebound*(1-d)`：d=0 从 sag 接上、d=1 正好归 0、中间一次过冲，三点同时满足。
  - **grip 卡帧的第一个坑**：卡帧那一帧被 skip，`apply_contact` 也一起被跳过，于是"横向被带走"只发生在被跳过的帧上，等于整条 grip 只剩静帧。改成卡帧复制的是 **`prev_o` 再过一次 `apply_contact(at 时刻)`**——既卡住，又带着位移。
  - **第二个坑**：卡帧索引用了 `impact` 的 at（`hold_i`）而不是 `contact` 的 at。而且 `i` 是 0-based，`round(at*fps)+1` 会晚一帧。两处都修了。
  - **渲染顺序**：render → contact 位移（画面内容）→ light 矫正（曝光）。反了会让下沉的那几帧被当成亮度突变去纠。
  - **实测**：`_t_ct1.py` 20 组全过（impact 让位/三类 kind 解析/open 不动画面/时刻兜底与 clamp/画幅等比/下沉峰值=2.6px/有过冲/末尾归零/0.8s 后不动/grip 只横向不纵向/卡帧后一帧仍有痕迹）。`_t_ct2.py` 拿 #170 的 33 帧底片跑真机：weight 在 f18/f19 相对原片整体下沉 2px，f20 归位；grip 的 f17 与 f16 像素差 0.0086（原片 6.02，说明卡帧成立），f18/f19 横向偏 1px，f20 归 0。对比拼图 `_test/contact_compare.png`（960×1248，上=原片 中=weight 下=grip，f16~f19）。
  - **真机端到端（镜 43，grip @1.6s）暴露了两个和本条无关但一直在伤全链路的 bug**，顺手修掉：
    - **`composite_video` 用调用方传的 w/h 建图层，而 ComfyUI 实际出片尺寸不同**（960×544 的片撞 480×832 的参数）→ 广播 `ValueError`，整条 shot_video 任务 failed。改成**以第一帧的真实尺寸为准**。
    - **fps 同理**：ComfyUI 出片是 **24fps**，调用方按项目设置传 **16fps**。时间轴一错，`impact_at`、`contact_at`、卡帧位置全部错位——1.6s 的接触被算到第 27 帧，真片里该在第 41 帧，**等于这三个功能在成片里都不生效**（#173/#175 也中）。新增 `_probe_fps()` 从 ffmpeg banner 抓真实 fps，拿不到才回落到入参。
    - **第三个坑是 except 分支自己炸**：`shot_service` 里 `logger` 从未定义，fx 合成失败想吞掉保留原片，结果 `NameError` 把整个任务判 failed。补 `logging.getLogger(__name__)`。
  - **端到端复验**：重生成镜 43 后，`_fx` 版在 f38→f39 出现 位移(+0,+1)、对齐后残差 0.63（邻帧 4~14），即"卡住一帧 + 横向被带走 1px"，成片里确实生效。注意**量测方法也要对**：卡帧那一帧带了 1px 推位，直接看"相邻帧差≈0"会误判成没做，必须看"位移对齐后的残差"。
  - **拆解层**：`SHOT_SCHEMA` 新增 `contact_kind` / `contact` / `contact_at`，指令新增「接触动力学（硬性要求）」条款——要求写清**力的链条**（谁施力→碰哪个部位→力往哪去→受力方身体怎么跟着动），封杀"有重量感"这类空话，并明确"打击/撞击走 impact_at，不写 contact"。
  - **提示词层** `_contact_seg()`：按 kind 补一句"物理后果"的英文（`the grip deforms skin and cloth, the pulled body follows the force...`）。只写"他抓住她的手腕"，模型会画成两只手贴在一起，补一句后果才有力的痕迹。首帧和 i2v 两侧都注入，且必须在 `clean_video_prompt` **之后**（同 #174/#175 的坑）。
  - **可调**：`settings.fx` 新增 `contact_enabled`(true) / `contact_sag`(2.6) / `contact_rebound`(0.9) / `contact_settle`(0.45) / `contact_grip_hold`(0.06) / `contact_push`(1.4)；分镜页加「接触类型下拉 + 接触点 + 接触描述」三输入，卡片头显示 `· 接触：抓握 @1.6s`。

- **光影连续性：主光是场景级常量，帧间闪烁交给 numpy（#175，2026-12-09）**：要求是"生成视频时加上 Lighting Continuity"。这条要拆成两个完全不同的问题，落在两个不同的层：
  - **跨镜漂移（数据层）**：同一场戏里主光方向/色温是常量。逐镜自由写光位，观众看到的就是"光从左来，切一镜又从右来"——观众看不出镜号，只看得出这屋里的光从哪来，光位一换就等于告诉他换了地方。而且这会经首帧传导进视频：首帧光位一变，整镜阴影方向、色温、氛围全部换一套。
  - **帧间闪烁（程序层）**：i2v 每帧独立重新"猜"曝光，同一镜里亮度忽明忽暗、色温缓慢漂移。这个写提示词没用——`light_grades.py` 早就确认过视频提示词塞调色词会让模型每帧重新想颜色、反而更闪，所以文字侧只放"保持首帧"的**约束句**，不做光照**描述**。
  - **拆解 schema 新增 `light_baseline`**（只在场次首镜填，其余留空自动继承），措辞与轴线同一套路。拆解指令新增「光影连续性」条款，并明确：本镜自己的 light 只写这一镜特有的局部光源（闪电扫过车窗、手机屏从下方照亮脸、警灯交替），不要重新指定主光；唯一允许换光的是剧情给出的光源变化（关灯、进另一间屋、闪回）。
  - **`_enforce_light(shots)` 执法**（三档）：① 本镜 light 为空 → 直接继承基线；② 与基线主光**方向互斥**（左/右、顶/底、逆/正 三对轴）→ 用基线替换，但保留本镜的局域光源；③ **本镜只写了局部光源、没提主光 → 基线打底 + 局部光补在后**。第 ③ 条最容易漏，也最要命：不补底的话这一镜的 light 就只剩"闪电扫过"，主光整个丢掉，Qwen 会把车厢按自己的理解重画一遍。
  - **新建 `app/services/light_fx.py`**：两遍处理（先扫全片统计，再逐帧应用）。**目标值踩了一版**：第一版用滚动中值，想着"不受闪电拖累"，但交替闪烁（亮-暗-亮-暗）的滚动窗口里多数派来回翻转、中值跟着跳，矫正量也跳，实测闪烁 0.092 → 0.083，等于没做；改成**全片中值**才干净（0.092 → 0.0071，降 92%）。slew 也从 0.04 提到 0.15——限幅必须大于交替抖动幅度，否则把刚好反相的那一下削掉，白算。代价是镜头内部真有大幅明暗变化会被削一部分，但 max_gain 只有 10%，2 倍的变化压完还是 1.8 倍。
  - **`composite_video` 新增 `light` 参数**，矫正放在特效之后（雨/雾/闪电本身改亮度，先叠再稳才对得上，否则闪电帧被当闪烁抹平）；顿帧复制的画面改在"闪白之前、光影矫正之后"取——`#173` 复制过闪白帧（连白三帧像闪屏），取未矫正帧则会让定格那几帧曝光和前后不一致，正好抵消本轮效果。
  - **实测**：`_t_light1.py` 18 组全过（继承/跑偏拉回/补底保闪电/同向不改/两场隔离/无基线不硬填/方向六例/保持句不描述光/闪烁压降/增益限幅/意图亮度不变）；`_t_light2.py` 真机 ep1 重组装后 15 镜全部统一到 `车内顶灯忽明忽暗的冷蓝光`，各镜局部光（闪电/应急灯/湿透反光）保留在基线之后；图尾 15/15 带 `cool blue flickering ceiling light`，视频尾 15/15 带 `keep the exact lighting, exposure and color temperature of the first frame`。拿 #170 的 33 帧底片跑程序层：逐帧闪烁 0.00157 → 0.00014，色偏强度 0.0691。
  - **可调**：`settings.fx` 新增 `light_lock`(true) / `light_max_gain`(0.10) / `light_slew`(0.15) / `light_tint`(0.5)；分镜页参数区加「本场主光基线」输入框，卡片头显示 `· 光：xxx`。

- **180 度轴线：谁站左/谁站右是场景级常量，跨镜不变，越轴要有由头（#174，2026-12-09）**：要求是"生成视频时加上 180 度轴线原则"。这条和前面几条不一样——**它不是画面内容，而是跨镜的空间关系一致性**。扩散模型逐镜独立生成，根本不知道上一镜谁在左谁在右，所以这是数据/程序层的活：一场一条基线，全镜服从。
  - **为什么存在镜头上而不是场景上**：拆解是逐场出 JSON，场景表没有稳定的轴线归属；写到镜头上、程序按 `scene_no` 分组取基线再回填，等于每镜自带答案。
  - **拆解 schema 写"每场第 1 镜必填，其余留空，程序自动继承"**，这一句是刻意的：如果让每镜都写，LLM 会逐镜自由发挥，那正是跳轴的来源。
  - **`_enforce_axis(shots)` 执法**：按场景分组 → 取本场第一个非空 `(axis_left, axis_right)` 作基线 → 推不出的走 `_guess_axis`。某镜自己写的与基线冲突时，`_axis_cross_valid()` 通过则放行并标越轴，否则改回基线并清空 `axis_cross`。
  - **越轴由头的判据复用了 #172 的思路**：剥掉「为了更有张力/营造氛围/电影感/节奏感/冲击力/换个角度/避免单调/视觉上」这类空话后再去标点，剩 ≥4 字才算有效。「切进他的主观视角」「两人互换位置」通过，「换个角度避免单调」驳回。
  - **正反打不是越轴**，这条写进了拆解指令：A 的过肩镜 A 在左前景、B 在右；B 的过肩镜 B 在右前景、A 在左——「谁在左」始终没变，变的只是谁在前景。所以 `continuity.py` 里原来那条 `pd != cd → axis warning` 判据是**反的**（正反打方向相反本来就对），已改成输出正向站位句。
  - **`_guess_axis` 两级兜底**：先从 blocking 的左右方位词推；推不出时退回"出场最多的两个人"。第 2 级看似粗暴，但 180 度法则的要害不是"谁必须在左"，而是"谁必须一直在同一边"，从哪边起都成立。红线：纯单人场不造轴。
  - **为什么必须有第 2 级**：真机跑 ep1 的 15 镜 blocking **一个左右方位词都没有**（"陈默的手紧握钢笔，面前是空白的系统名单"），只有第 1 级会整集 undefined、功能等于没接。
  - **`_side_of` 踩到两个假阳性**：① "陈默缓缓抬头**看向右**前方"里的"右"是视线不是站位 → 方位词前一个字是「向/朝/往」就跳过；② 英文 "Chen on the left" 距离 12 字符，中文阈值 10 会漏 → 按 token 是否 ASCII 给不同阈值（英文 18 / 中文 10）。
  - **两个接线顺序坑（都是实测才发现的）**：
    - `reassemble_episode_prompts` 里 `_enforce_axis` 必须排在 `_translate_shot_slots_sync` **之前**。反过来时翻译阶段 `axis_*` 还是空、拿不到译文，重组装后的提示词尾部会冒出 `陈默 on frame left`，中文进英文提示词就是噪声 token。
    - 视频侧的 staging 段必须追加在 `clean_video_prompt` **之后**。`_VID_BLOCKING` 那条 `.*?(?=...|$)` 的非贪婪正则会一路吃到结尾，把追加在末尾的站位段当 blocking 残余剥掉（图侧有、视频侧没有，就是这个原因）。
  - **实测**：`_t_axis1.py` 9 组单测全过（继承/推断/纠正/放行/空话驳回/多场隔离/推不出留空/`_side_of` 五例/空话六例）；`_t_axis2.py` 对 ep1 15 镜跑出 `{'inherited': 15, 'fixed': 0, 'crossed': 0}`，全片统一 `左=陈默 / 右=神秘人`；重组装后 15 镜的图、视频提示词尾部都带 `Chen Mo stays on frame left, Mie Shen Ren stays on frame right, camera holds one side of the 180-degree line`。
  - **可调**：分镜页参数区新增「轴线·左 / 轴线·右 / 越轴由头」三个输入框，卡片头显示 `· 轴线：左X / 右Y`；`ShotUpdate`、`_shot_dict`、`_DIRECTOR_FIELDS` 都已透出三字段，PATCH 可写可读。

- **冲击力设计：命中瞬间的顿帧/闪白/震屏交给后期程序（#173，2026-12-09）**：要求是"生成视频时加 Impact Design"。和前两条（Niagara、Element Effects）同一个判断——**帧间节奏不是模型能画的东西**。查 `action_vocab.py` 发现 `strike.video` 的词串里本来就写着 `brief impact shake and a flicker of brightness on the hit`，那是让扩散模型自己画震屏和闪白；i2v 逐帧独立生成，画出来必然是随机抖。所以这轮**把提示词里的"冲击表达"删掉，只留模型真能画的接触形变**，冲击的"表达"改由 numpy 逐帧做。
  - **新建 `app/services/impact_fx.py`**（约 90 行）：`_shake`（整幅平移，sin/cos 合成偏移，16px 峰值）、`_flash`（往白里压）、`_smear`（5 层 resize 缩放平均近似径向模糊），入口 `apply_impact(img, t, hit_t, cfg, fps)`。
  - **时间轴（踩了两轮才定下来）**：`dt<0` 不动 → **命中第一帧 flash 拉满 + 少量拉伸** → hold 段内其余帧 flash 掉到 10%（"顶住"靠重复帧本身表达）→ `hold~0.5s` 阶段震屏与拉伸按 `(1-d)^2` 衰减。
  - **顿帧在 `fx_engine.composite_video` 的帧循环里实现**：命中帧之后的 hold 段**复制"未闪白"的命中画面**，不再重新渲染（省算力，也是顿帧的定义）。这里有一个必须记住的坑：**第一版复制的是已经闪白的输出帧**，结果 f24/f25/f26 连白三帧，看起来像闪屏故障而不是"力量顶住"。闪白只属于命中那 1 帧，定格的必须是干净画面。
  - **第一版参数全失败，原因清楚**：flash 0.55 在 hold 区两帧上全段拉平 → 画面变成一片灰白"雾面"；smear 0.7 把人物和纸糊成一团。改成"只有命中第一帧拉满 flash 0.78，其余帧不加"，smear 降到 0.35，震屏峰值 9px→16px，第二版干净（第一帧近白带剪影、下一帧立刻回黑、震屏可见）。这条经验写进了 `apply_impact` 的 docstring：**冲击闪的关键是一帧极亮、下一帧立刻掉下去，中间态只会像蒙了脏玻璃**。
  - **触发判据推倒重做（这是这轮最有价值的发现）**：第一版拿 `detect_action(...) == "strike"` 当开关，实测项目 6 ep1 的 15 镜**一个都不命中**——那集没有打斗，但有急刹撞座椅、有刀锋抵喉、有指尖抵住镜面，全是冲击瞬间。意味着冲击层接上去也永远不会触发，等于没接。于是新增独立的 `detect_impact()`，与打斗编排（strike）彻底分开，并分两档：
    - `hard`（撞击/急刹/砸/摔/刺向/匕首/刀锋/耳光/一拳/肘击…）→ 闪白 + 震屏 + 径向拉伸，这是"真有那一下"的镜。
    - `soft`（抵住/顶住/掐住/勒住/按住）→ **不闪白不拉伸，只轻震**。"指尖死死抵住镜面"是持续压迫，上闪白会把恐怖感闪没了。
    - 判据**只吃画面描述（动作、走位），不吃 sfx**：第一版把 `sfx` 也传进去了，结果「司机举起对讲机宣读名单」因为音效写了"车门撞击声"被误判成冲击镜——音效里的撞击是环境声，画面里并没有那一下。剔掉 sfx 后 ep1 命中 5/15（idx 2/9/12/13 hard，idx 4 soft）。
  - **拆解层加 `impact_at`**：字段 + `shots.impact_at`(Float) + `_to_impact_at()`（能解析 "1.8"/"1.8s"/"第2秒"，解析不出或超时长一律返回 0=自动），拆解指令新增"冲击点（打斗/碰撞镜必填）"条款，并明确写"不要在 subject_action 里写'画面剧烈震动''闪白''有冲击力'——这些帧间效果由后期程序做"。自动值取 `duration*0.55`，clamp 到 `[0.3, duration-0.25]`。
  - **提示词层**：`ACTION_VOCAB["strike"]["video"]` 里 `brief impact shake and a flicker of brightness on the hit` → `visible compression at the point of contact and the opponent's body folding around it`。模型画接触形变，程序做冲击表达，各干各的。
  - **落库/可调**：`impact_plan(shot, fx_cfg)` 抽成纯函数便于单测；`settings.fx` 新增 `impact_enabled`(true) / `impact_hold`(0.10) / `impact_flash`(0.78) / `impact_shake`(1.0) / `impact_smear`(0.35)；`api.py` 的 `_shot_dict` / `ShotUpdate` / `_DIRECTOR_FIELDS` 全部透出 `impact_at`，分镜页参数区加「冲击点」数字框（0=自动）。
  - **实测**：拿 #170 轮留下的 33 帧片当底片做三档对比（冲击闪 / 震屏 / 全效），拼图取 f23/24/25/27；再按真机 `impact_plan` 出的参数跑了 hard（idx2）与 soft（idx4）两版。hard 命中帧近白带剪影 → 下一帧干净定格 → 随后位移拉伸；soft 只有可见位移，没有闪白。全程 2 秒出片。
  - **能力边界**：冲击只在"低头写字"这类技术验证底片上跑过，真正的打斗镜（idx 12/13 刀锋抵喉）还没有真片——那两镜首帧都还没生成，等跑了才有得看。

- **动机性运镜：镜头动必须有画面里的由头，没由头就固定（#172，2026-12-09）**：要求是"生成视频时加上动机性运镜"。这不是加一个运镜花样，而是**把原来那套"为了动而动"的机制拆掉**——查代码时发现两个系统性病灶，它们产出的正是无动机运镜。
  - **病灶一：拆解指令里写着"每场至少 2 个移动镜头"**。这是硬指标，LLM 为了达标会随便给一镜配上"横摇"，画面里没有任何东西值得摇。
  - **病灶二：`_diversify_cameras()` 的兜底逻辑是"固定镜按序轮换 推/横摇/竖摇"**。这条更直接——LLM 老实全填固定，程序反而硬塞一堆装饰性运镜。
  - **四条改造**：
    - **拆解层新增硬字段 `camera_motivation`（中文）**：写"这一镜镜头为什么动"，只接受画面内的由头（人物移动/视线转移/道具揭示/画外声光/空间交代）。同时把"每场至少 2 个移动镜"整条删掉，换成"写不出由头就填固定——固定不丢人，为了好看乱推乱摇才毁片"，并点名封杀「更有张力/营造氛围/电影感/节奏感/冲击力」这类空话。
    - **`_enforce_motivated_camera()` 执法**：`_motivation_valid()` 不判"有没有出现空话词"，而是**剥掉空话词之后还剩多少**——「她被门响惊到，镜头跟着摇过去」里也有"惊"，但剥完还剩一串具体描述，算合格；「为了营造紧张氛围」剥完只剩空壳，判不合格。不合格的运镜**当场降级成固定**，连同 `camera_dir`/`framing_end` 一起清掉（否则固定镜还会写出 "framed as 近景" 的空运镜）。
    - **`_diversify_cameras()` 重写**：删掉轮换逻辑，只补四种**真有由头**的——人物有位移→跟、开场→缓推（从空间进人物）、收场→拉、信息揭示/情绪转折→缓推。每一条都连动机一起写。其余一律留固定。**宁可整场安静，也不给无由头的运动。**
    - **提示词层**：`_camera_motion_seg()` 多收一个 `motivation`，输出成 `..., the move is triggered by as she stands up and walks toward the door`。动机放在运镜段**最后**——先给"怎么动"、再给"为什么动"，动机成了这次运动的因果尾巴，不会被前面的速度词吃掉。中文动机照旧走 `_translate_shot_slots` 后台翻译（`camera_motivation` 已进 `_EN_SLOT_FIELDS`），前端与数据库里永远中文。
  - **翻译 prompt 单独立了两条规矩**：`camera_motivation` 的项必须译成「as / when / after + 具体动作事件」的从句，不许译成 shot type、不许出现 camera 这个词。第一版没约束时，「他低头看清乘客名单的瞬间，镜头缓推过去」被译成 `Close up on passenger list as he looks down`——对了意思但混进了景别词；加约束后「她从座位站起来往车门走，镜头跟着她」→ `as she stands up from the seat and walks toward the car door`，干净。
  - **落库与前端**：`shots.camera_motivation`（TEXT，`init_db()` 自动 ALTER）、`_shot_dict` 透出、`ShotUpdate`/`_DIRECTOR_FIELDS` 可写；分镜页参数区多一个「运镜动机」输入框，卡片头显示「· 动机：xxx」。
  - **实测（项目 6 ep1，15 镜）**：`_motivation_valid` 七个用例全对（空串/为了营造紧张氛围/增强电影感/为了张力/情绪渲染判不合格；两条真实由头判合格）；三镜样本降级 2 镜、保留 1 镜；五镜全固定样本按"开场推 / 位移跟 / 揭示推"补出三条并自带动机，第 4、5 镜保持固定。真机链路：写入动机 → `rebuild-prompts`（5.5 秒，含翻译）→ 视频提示词出现 `the move is triggered by as she stands up...`。
  - **能力边界**：程序只能保证"提示词里写清了由头"，管不了模型执行得多准。H3/Wan 对 `the move is triggered by ...` 的服从度还没做 A/B（要同一首帧出两条对比），这是下一步。

- **元素特效改由程序逐帧渲染，不再让模型"画"（#171，2026-12-09）**：要求是"生成视频时加 Niagara 实时粒子 / Element Effects"。**先说结论：Niagara 接不进来**——它是 UE 渲染器的一部分，实测本机 ComfyUI 的 5989 个节点里 `niagara/particle/emitter/vfx/unreal` 关键字全部零命中，`C:\Program Files\Epic Games`、`D:\Epic Games` 也不存在。真要用得装 UE5（~100GB）+ 建工程与粒子资产 + Movie Render Queue 渲序列，"一镜 90 秒"会变成"几分钟 + 一套 UE 资产维护"。Element Effects 的素材包（Video Copilot Element 3D、FX Elements 等）本地也没有。于是改走**程序化生成元素层**——和 Niagara 是同一个思路（粒子模拟 + 逐帧合成），只是渲染器换成 numpy。
  - **`app/services/fx_engine.py` 新增（约 380 行）**，四类图层 + `composite_video()` 合成入口（ffmpeg 解码成 PNG 序列 → 逐帧叠层 → 重新编码）。
  - **核心设计：特效必须区分有没有锚点**。这是这轮最重要的判断，写进了模块 docstring：
    - **环境层（无锚点、全屏）**：雨 / 雾 / 雪 / 浮尘 / 灰烬 —— 不需要知道主体在哪，铺满画面，永不穿帮。
    - **元素层（全屏氛围）**：闪电频闪 / 火光热浪 —— 靠"整场照明变化 + 热扰动"表达，同样不需要锚点。
    - **刻意不做**：局部火焰、局部爆炸、角色手上的特效。这些必须先知道"在哪、多大"，本工程没有人物分割/深度链路，硬放必然穿帮。这类只能走素材叠加，或仍让模型自己画。
  - **各图层实现要点**：
    - `layer_rain`：340 条，速度 760~1500 px/s 分层，斜向 `vx=0.20*v`，位置按 `(初值+v*t) % (画幅+溢出)` 循环重生，拉丝长度按 `ln/|v|` 近似快门运动模糊，`sigma = 0.55+1.15*depth`（近处更粗更虚）。
    - `layer_fog`：两层 `value_noise`（scale 64/24）反向滚动，`clip((a-0.52)*2.4)` 只保留高值区，做成"飘过的薄雾团"。第一版用 `(a-0.35)*1.6`、band 0.55 起，实测整幅发灰像脏玻璃，已改。
    - `layer_lightning`：`_midpoint` 递归中点置换（depth 6, rough 0.20）出主雷 + 2~4 条分叉（depth 4, rough 0.26），`at` 是放电时刻列表，窗口 0.30s，`decay=exp(-dt*9)`，另返"全场补光"（rgb 150,178,230，`fill_a=0.30*decay`）。
    - `layer_fire`：噪声平流火焰（有状态）——每帧在上一帧结果上向上平流 2 行、底部注热、按行冷却（`0.990 - 0.135*行位置`，越靠顶冷得越快，火才长得出尖），最后色带映射成黑→暗红→橙→黄白。
    - `layer_fire_glow`：底部橙红烘光（`clip((y-0.55)/0.45)^2.0`，系数 0.20）+ 逐行亚像素热扰动 `_apply_heat_warp`。
  - **踩到的坑：闪电逐帧抖**。第一版用 `key = id(at)` 做缓存键，而 `at` 每帧都是新建 tuple，`id` 每次都变 → 每帧重新采样 → 闪电形状帧帧不同，正是要消灭的闪烁。改成按放电序号索引 `shots[hit]` + 独立确定性随机源 `np.random.default_rng(seed + hit)`（seed=913），一次定型、后续复用。
  - **火焰的坑：roll 是循环的**。buffer 一开始只开"火焰区高度"（54 行），每帧上移 2 行，27 帧就绕回去从底部重新长出来。改成 buffer 用整幅高度（208 行），`height` 只控制最后裁切的渲染区。
  - **接进 `generate_shot_video`**：出片后按 `vfx_type/vfx_note/正文` 走 `detect_vfx()` → `layers_for_keys()` → 有层就合成到 `*_fx.mp4` 并写回 `shot.video_path`。**特效层是增强，整段包在 try 里，合成失败只 warn、保留原片**，不能毁掉刚跑出来的几分钟成果。
  - **"两套雨打架"的处理**：程序层叠了雨，视频提示词里再写 `heavy rain`，模型会自己画一场，一个歪一个直。`_vfx_tokens(shot, "video")` 现在会用 `fx_engine.covered_keys()` 把已被程序层接管的特效词**从视频提示词里剔除**（`fx.strip_video_prompt`，默认开）。**首帧提示词不动**——首帧得有雨的氛围，i2v 承接才自然。
  - **配置项 `fx`**：`enabled`（默认 true）、`allow_fire`（**默认 false**，见下）、`rain_density 0.90`、`fog_density 0.35`、`strip_video_prompt`。
  - **实测（项目 6 / s2 首帧出的 33 帧 480x832 16fps 片，三版逐轮调参）**：
    - 雨 density 0.85 + 雾 0.45：雨丝清晰、帧间连续，可用。
    - 雷暴 雨 1.0 + 雾 0.35 + 闪电 at `[0.55,1.35,1.95]`：闪电形态漂亮，出现在 f9/f21/f25 附近，形状帧间固定。**最成功的一层。**
    - 火光 `warm 0.6 / flicker 0.10`：第一版 0.34/0.9 会把纸和人物下半身拉歪、整幅染黄，已降到 0.20 系数 / 0.42px 位移。
    - 整段 33 帧渲染 + 编码约 2 秒，比扩散出图快两个数量级。
  - **质量分级（别夸大）**：
    - **可用**：雨、雷暴（闪电）、火光烘光。
    - **凑合**：雾（偏"发灰薄雾团"，做烟尘可以，做浓雾不够）。
    - **不够**：`fire` 图层只到"贴地火 / 熔岩光"的质感，做不出火舌腾起——因为 buffer 分辨率是 1/4 画幅、又经过上采样，细节被抹平。所以 `allow_fire` 默认 **false**，要火光烘光请用 `fire_glow`。
  - **仍待办**：分镜页 UI 开关（现在只能改 `settings.yaml` 的 `fx` 段或走 `/api/settings`）；雪 / 灰烬 / 水幕 等图层没做。

- **视频采样接入速度矢量（velocity）模式：接口通了，但实拍证明 i2v 用不了（#170，2026-12-09）**：要求是"生成视频时加上 Velocity 速度矢量采样"。做完之后的结论是**功能保留、默认不开**，因为真机跑出来是废片。
  - **新增 ComfyUI 自定义节点 `WanFlowVelocity`**（`custom_nodes/drama_flow_sampling/`，源码副本在 `backend/workflows/custom_nodes/`）。为什么不用内置的 `ModelSamplingAuraFlow`：它的 `patch_aura()` 把 `multiplier` 写死成 **1.0**（AuraFlow 的 timestep 是 0~1），而 Wan 的 `timestep = sigma * multiplier`、默认 1000。直接把 AuraFlow 节点接上 Wan，模型收到的时间步会被压到 0~1，conditioning 全废。新节点固定 `multiplier=1000`，只把 `sampling` 暴露成输入。
  - **接进三个视频入口**：`i2v_wan21_480p.json` 加节点（`KSampler.model` 改指它），`generate_shot_video` / `generate_transition_video` / `extend_shot_video` 统一走 `video_sampling_overrides(wf)` —— 模板里没有该节点（H3 音视频模板、Wan2.2 首尾帧模板）就返回空字典，链路零影响。配置项 `models.video_sampling`（flow / img_to_img_velocity）+ `models.video_shift`（默认 8.0），前端「模型档位」页可改，非法值自动回落 flow。
  - **实测（项目 6 / s2 首帧 / 33 帧 480x832 / 4 步 / seed 777001，每次 90 秒左右）**：
    - `flow` shift 8.0：逐帧标准差 35.9 → 43.3 → 31.2，人物动作连贯，正常。
    - `flow` shift 5.0：27.8 ~ 43.6，也正常，动作幅度略大。两档差异温和，8.0 保留。
    - `img_to_img_velocity`：42.0（首帧）→ 18.1 → **5.5 → 4.x 一路到底**，第 3 帧起整片塌成纯色。
  - **根因（要记住）**：`WanFirstLastFrameToVideo` 造的主 latent 是 `torch.zeros` —— 首尾帧走的是 `concat_latent_image` 通道，不在主 latent 里。`IMG_TO_IMG_VELOCITY.noise_scaling` 原样返回 latent（不叠噪），起点于是变成"零场"，不再是合法的 sigma=1 样本，模型当场失效。它真正适用的场景是"参考 latent 是真实图编码"（img2img，或将来换成用真实首帧 latent 起跑的 i2v 模板）。
  - **顺手留下的东西**：`shift` 现在从配置读，不再焊死在模板里 —— 想调 flow matching 的时间重分配，改 `models.video_shift` 即可（8 → 5 的对比数据在上面）。
  - **配置默认值**：`video_sampling = "flow"`、`video_shift = 8.0`，与改动前行为完全一致（Wan2.1 内置就是 8.0）。前端下拉里 velocity 那条标注了"试验档，i2v 会崩"，别误开。

- **首帧自动视觉质检：出完图立刻用 VL 对照镜头卡，不合格标红重跑（#169，2026-12-09）**：承接上一轮模型测评的落地——提示词调到收益见底后，剩下的错（多一个人、道具没入画、纸上糊伪字、凭空多一块发光屏幕）只有"看图"才发现。分镜页现在每出一张首帧就自动体检一次。
  - **`app/services/frame_qc.py` 新增**，核心思路是**VL 只取证、程序做判定**：
    - 一开始让模型一次输出"六项检查 + 每项 ok"，实测走不通。qwen3-vl 的 ollama 模板是 thinking 模板，`think:false` 关不掉思考通道（日志 `renderer=qwen3-vl-thinking`），问题越复杂思考越长，500~1600 的 `num_predict` 会被思考整段吃光，JSON 一个字都出不来。
    - 改成**四个极短问题**：①几个人+什么景别 ②候选道具里哪些在画面中 ③有没有字/载体是什么/字规范吗 ④在做什么+有没有多余物。问题短→思考短（每次 0.5~2 秒），结论稳定。
    - 判定规则（人数对不对、景别是否偏一档以上、道具缺没缺、载体是否错误、有没有多余物）全部写在 `judge()` 里：确定、可解释、可随现场调。
  - **模型降到 qwen3-vl:2b**（新增 `server/qc_model` 配置项，默认 2b）。硬数据：ollama 启动参数写死 `--image-min-tokens 1024`，任何一张图至少 1024 视觉 token，把图缩到 128×128 也不减（实测 `n_tokens=1046`）。8B 权重 6.2GB + 视觉塔 1.5GB 塞不进 8GB 卡（ComfyUI 即使释放仍占 1.8GB），只能 34/37 层上 GPU → **prefill 0.56 t/s、生成 1.6 t/s，一张图要 10 分钟以上**。2b（1.9GB）全上 GPU，一镜四项约 6~20 秒。
  - **载体错误是本轮最重要的判据**：s1 现场图是"陈默蹲着在一**块发光玻璃**上写字"，而镜头卡要的是纸质乘客名单。程序贴字会把纸面文字盖住，所以"纸上有字但 VL 读不清"不能判错（否则全片误杀）；真正该判错的是**载体换了**——新增 `carrier` 取证（纸张/单据/标牌/屏幕/手机平板/其他），命中"该纸却是屏幕"直接 fail，并说明"带着模型自造的伪字"。
  - **三项接入点**：
    - `generate_shot_frame()` 出图→调色→贴字→写库之后自动质检，`params.qc`（默认 True）/`params.qc_retry`（默认 1，上限 3）；不合格**换种子整条重跑**（重跑必须重走调色与贴字，否则新图是空白纸），仍不合格就停下标红等人。为此把出图三步抽成 `_produce_frame()`、写库抽成 `_record_frame()`。
    - `POST /api/shots/{sid}/qc`（单镜复查，`retry>0` 可重跑）、`POST /api/episodes/{eid}/qc`（整集体检）。
    - 结果落 `shots.qc_status / qc_note / qc_json` 三列（`init_db()` 自动 ALTER），`_shot_dict` 透出，分镜页据此标红。
  - **分镜页 UI**：卡片头绿「质检通过」/红「质检不通过」徽标（hover 看全文）、不合格卡片左侧红条 + 卡片内红字原因行、操作区「🔍 质检」「♻ 重跑」按钮、页头「🔍 整集体检」。
  - **显存必须还回去**：质检完 `POST /api/generate {keep_alive: 0}` 把 VL 卸掉。2b 常驻也占 ~3GB，而 Qwen Image 出图要 7GB+，留着它下一次出图就 OOM。实测质检完显存回到 2370MiB、ComfyUI 侧空出 6.8GB。
  - **实测（项目 6 ep1）**：s1 判 fail「道具载体错了：本镜要纸质的乘客名单，画面里却是「屏幕」（带着模型自造的伪字）」，8.5 秒 —— 与人工看图结论一致；s2（图里手持纸、镜头卡要后视镜）判 fail「多出：纸」。首帧生成链路 + 单镜 API + 整集 API 三条都跑通。
  - **能力边界（写清楚免得误信）**：2b 是粗筛，稳定抓"载体错/人数差很多/明显缺道具/整块伪字"；对"多出一张小纸片""动作细微不符"这类会时对时错（同图两次可能一次 pass 一次 fail）。它的价值是把 15 镜里 80% 的明显废帧挡在人眼之前，不是替代人工终审。

- **提示词输入全中文，英文只做后台转换（#168，2026-12-09）**：用户口径「整个程序所有的提示词输入应该都是中文，如果为了方便计算机理解才转成英文，这个英文转换应该在后台，而不是在前端显示为英文」。**先改镜头层**（资产 slots 的同类改造挂在下一版）。
  - **schema 中文化**：`SHOT_SCHEMA` 里 `subject_action / light / composition / blocking / character_path / end_action / atmosphere / vfx_note` 的填写要求全部从「英文填写」改成「**中文**」，示例一并换成中文（`她死死攥住钢笔，指节发白`）。枚举字段（`camera_move / posture / vfx_type / transition_in` …）仍是英文值，因为它们是**值域不是文案**，前端另有中文映射。`_breakdown_scene` 的 system prompt 同步改口：「subject_action/light/composition 一律用中文（英文由后台统一转换，不需要你写）」。
  - **新增后台翻译层 `_translate_shot_slots()`**：组装英文提示词前，把每镜的中文内容字段批量喂给 qwen3.5:4b，产出 `shot["_en"]` 副本（**不落库**，前端与数据库里永远是中文）。译文按「中文原文 sha1」写进 `data/zh2en_cache.json`，同一句话第二次出现时零 LLM。
  - **`_en_of(shot, field, fallback)` 统一取值**：`_assemble_shot_prompts` 与 `reassemble_episode_prompts` 里所有进模板的取值点（action / blocking / light / composition / end_action / state / atmosphere / character_path / vfx_note）改为读英文副本；翻译失败或未命中时回退中文原值，链路不断。
  - **词库层必须一起改**：`_act_level()`（打斗词库）与 `_vfx_tokens()`（特效词库）原来直接读 `shot["action"]`，action 变中文后英文词表一条都命中不了，打斗/特效编排词会集体失效——现在同样读 `_en`。
  - **缓存让 rebuild-prompts 仍是"零 LLM"**：`_translate_shot_slots_sync()` 在同步路由里跑（`asyncio.run` + 缓存命中即返回），点「重组装提示词」不会因为多一层翻译而卡住。
  - **顺带修两个真 bug（都是这轮真机挖出来的）**：
    - **单镜 2 秒**：`_spawn_shot` 的承接镜按"时长减半"生成，12s 镜头会掉到 2s。新增 `_clamp_durations()` 把单镜硬钳进 3~6 秒，`prop_notes.duration_clamped` 记账。
    - **纸在提示词里整个消失（真因）**：`_props_short()` 原来"只留第一个道具"，而 s1 的 props 是 `["钢笔","乘客名单"]` —— 第一个是钢笔，名单被整件丢掉，首帧只剩一只握笔的手。改成**保留 2 件且纸类/信物优先占位**（`paper/list/ticket/letter/photo/document/...`），并压到 12 词以内。这条直接对应「纸不见了 / 资产图用不上」。
  - **实测（项目 6 ep1）**：task 696 → 16 镜 64 秒，中文内容 + 英文提示词都正确，但 s13 只有 2 秒；task 697（加时长钳）→ 19 镜 66 秒，单镜 3~4 秒全部合规；task 698（加道具短槽修复）→ 15 镜 58 秒，s1 提示词同时出现 `trembles left hand gripping pen rapidly writing names on blank system list` 与道具槽 `blank system list with red pen circle`。三份结果的 `image_prompt / end_frame_prompt / video_prompt / key_frame_prompt` **中文残留数均为 0**。
  - **真机教训**：改中文前一定要先确认"下游是谁在吃这串字"。这次只要漏改 `_act_level` / `_vfx_tokens` / `_props_short` 任一处，表面上提示词还是英文、能出图，但打斗词、特效词、纸类道具会静默消失——最难查的那种坏。

- **分镜口径改回"不限镜数、单镜 3~6 秒"（#167b，2026-12-09）**：用户口径「不做分镜数量限制，单镜 3-6 秒」。
  - prompt 里"单场 8~10 镜"的预算约束整段删掉，改成「镜数不设上下限，该拆几镜拆几镜；单镜 3~6 秒；一个 90 秒的场正常 15~25 镜」，并明确「不许为了凑数注水，也不许把两件事压进一镜省镜头」。
  - **必须同时抬输出预算**，否则不限镜数立刻回到截断：`num_ctx 11264 → 16384`、`num_predict 6144 → 12288`（约装 25 镜）。原来的 6144 上限在 14 镜就撞死（input 2255 + output 6144）。
  - `recover_hint` 去掉"只出 6~8 镜"，只保留"每镜 ≤10 词 + 可选字段留空 + 必须闭合 JSON"。
  - 承接镜动作句前面会带 `and` / `then`（`and a figure steps out holding a bloody knife`），升格时统一剥掉。
  - **实测 task 694**：22 镜、总时长 77 秒、单镜 2~5 秒；多事件拆镜（s16 车滑入 → s17 持刀走出）生效、承接镜自动补上「染血匕首」、s3/s6/s7/s10 等无道具镜全部清空、s4/s5/s11/s14/s20 后视镜保留。跑一次 2m40s。

- **拆解层"一镜一事"硬闸：道具必须真在本镜动作里，多事件拆成独立镜（#167，2026-12-09）**：用户口径「现在就动拆解层这条」——纸被摆到半空 / 画风断裂 / 资产图用不上，根子都在拆解把多件事塞进了一镜。落 `script_service.py` 的四段式 `_enforce_one_beat()`，挂在 `breakdown_episode` 的 `_finalize_props` 之后。
  - **① 裁事件**：同镜出现 ≥2 个入场/离场事件（`黑色轿车滑入` + `神秘人持刀走向陈默`）只留第一个。英文走 `_ENTRANCE_RE`，中文走 `_ENTRANCE_ZH`（走进/滑入/驶入/走向/扑向/逼近 …，按长词优先吃掉，"走向"不会被"走"重复计）。
  - **② 补承接镜（关键）**：只裁不补会把剧情丢掉——裁下来的第二段直接 `_spawn_shot()` 升格成下一镜（中景/固定机位/`transition_in=承接`/时长减半/角色只留在这段里真出现的），`prop_notes.multi_event_spawned` 记录。倒序插入，插完统一重排 `idx/no`（`persist_shots` 按 idx 落库）。
  - **③ 道具双向对齐**：挂在镜上但动作里没有 → 剔除（`prop_not_in_action`）；动作里明确写了但 props 没列 → 补回（`prop_refilled`）。先裁事件再校验道具，否则匕首会挂在只剩"轿车滑入"的空镜上。
  - **四个真坑（全是真机实测挖的）**：
    - **中文 action 匹配全灭**：真实拆解出的 `subject_action` 是**中文**（`手握着钢笔在纸上快速书写`），而第一版硬闸整段按英文词写的，一条都命中不了——s1 的「乘客名单」被自己剔掉了（动作里明明写着"在纸上书写"）。新增 `_prop_zh_words()` + `_ZH_PROP_HINTS`（名单→纸/单子/书写/念/读，刀→刀/匕首/刀刃，笔→笔/钢笔/笔尖，镜→镜/后视镜/镜面）做中文优先匹配，英文兜底。
    - **字段名 `action` vs `subject_action`**：中间结构里主体动作叫 `action`，落库才改名。只读后者时 `_shot_action_text()` 恒为空，10 镜 props 被清一空。
    - **子串匹配 `pen` 命中 `open`**：`door bursts open` 把「钢笔」补进了空镜。英文词一律改词边界 `\b…\b`。
    - **补漏不能用宽松词表**：`公交票` 的类别词含「纸」、`后视镜` 含「镜」，"在纸上书写"会补车票、"抵住镜面"会补后视镜。补漏改 `_prop_hit_strict()`：只认中文名整体 + 英文词边界本体词。
  - **输出预算另一条硬约束**：qwen3.5:4b 在 `num_ctx=11264 / num_predict=6144` 下，12~18 镜 × 20 字段必被截断（input 2255 + output 6144 = 8399 顶死，task 682 报 `LLM 结构化输出失败`）。system prompt 末尾加「输出预算硬约束」：单场 8~10 镜、`subject_action/composition/light` 各 ≤12 词、可选字段留空；`recover_hint` 改"只出 6~8 镜、只填必需字段"。改后 task 683 用 1m20s 跑通。
  - **离线验证（`_t_onebeat4.py` 中文 / `_t_onebeat5.py` 英文）**：中文样例 s5「轿车滑入，神秘人持刀走向陈默」→ 裁成「黑色轿车无声滑入车厢」+ 新镜「神秘人手持染血匕首走向陈默（props=染血匕首）」；s1 保「钢笔+乘客名单」；s2/s3/s4 空；零误补。英文样例 `door bursts open` 不再补钢笔。
  - **真机重拆（task 685→687，项目 6 ep1）**：task 685 暴露中文匹配全灭（props 被剃 5 条、s5 未拆）；修完后 task 686 出 14 镜英文版，s2/s6/s8/s9 的去留全部正确，唯一缺陷是 `door bursts open → 补钢笔`；修词边界后 task 687 复核。

- **首帧全量迁 Qwen：SDXL 只留 refine + grid（#166，2026-12-09）**：用户口径「先备份 SDXL，然后保留 refine + grid 两条轻量用途，只把首帧全景彻底迁到 Qwen 试一轮」。
  - **备份先行**：`backups/sdxl_20261209/`（连同 `sdxl_20261209_0715.zip`）收齐 8 个 SDXL 工作流模板（`scene_sdxl / scene_ipadapter / _cn / _dual / _dual_cn / grid_storyboard / refine_img2img / prop_sdxl`）、`data/models.yaml`、`CHANGELOG.md`，以及 10 个含 sdxl 分支的 py（`shot_service / asset_service / design_board / api / model_vocab / aspect / settings / blocking_layout / pose_service / vram`）。
  - **引擎分流从"按景别挑"改成"首帧一律 Qwen"**：原来 `engine = qwen if _qwen_frame_ok(...) else sdxl`，全景/多人/空镜会落回 SDXL 家族；同一集里两套底模轮换，画风必然断裂（项目 7 s1 特写 vs s2 全景就是现场证据）。现在 `frame_engine="auto"` 直接返回 `qwen`，只有显式传 `frame_engine="sdxl"` 才回退；SDXL 只剩 `refine_img2img`（细化）与 `grid_storyboard`（九宫格）两条轻量用途。空镜/全景的空间一致性改由"场景资产图当 init + denoise 0.85"承担，不再依赖 SDXL ControlNet。
  - **空镜必须换构图词**：`_wide` 分支原来固定写 `the character stands small within a large space`，空镜（`characters_json` 为空）走这支会被硬塞一个远小人。现在按人数分叉：空镜给 `empty space, no people anywhere, static and still, unoccupied`，负面追加 `person, people, human, figure, silhouette, crowd, passenger, driver, face`。
  - **实跑（项目 6，`fixed_seed`）**：s5 全景·司机（task 680）→ `p6_s5_first_00015_.png`，车厢纵深、驾驶位、暖顶灯与冷暖对照全部承接场景资产图，画风与资产板同族；s10 全景·陈默（task 681）→ `p6_s10_first_00004_.png`，环境同样稳定，但**纸脱手飘在半空**——查证是提示词自身把一镜塞了四件事（`black car slides silently into bus` + `driver enters with bloody knife` + `handheld tablet` + `blank system list`），远景里模型只能把纸摆在空中。属拆解层"一镜一事"问题，不是引擎问题，留待重写该镜提示词。
  - **纸面贴字复核**：对 `p6_s2_first_00021_.png` 跑真实链路函数（`apply_paper_text`）确认两步都生效——`blank_paper_ink` 把纸内伪字与红笔一起 inpaint 掉（放大看纸面干净），`paper_text_overlay` 再按四角透视贴「末班车 · 乘客名单」+ 01–06 行 + 红圈；480 宽画幅下纸只有 ~135px，字落到 6–8px，**用户已明确接受**（要看清就单出正面特写镜）。

- **纸类道具区分正反面 + 中景纸字口径确认（#165b，2026-12-09）**：用户口径「人看纸看到的是有字那面；背面内容不得与正面相同；要看清纸上的字就单独出正面特写镜」，并确认「中景手持纸 6–8px 的字够用」。
  - **设计板**：`_paper_content_spec_raw()` 每个 kind 加 `back`（名单→内部调度批注、车票→乘车须知、报告→复检记录、赠予/通用→`None` 留白）；`paper_face(spec, face)` 取面；`compose_prop_board()` 扁平纸类加**背面样张带**（背面为 None 时画白框写「背面：留白，不印任何文字」）；拼版前先把 hero 复制成 `..._hero_clean_{seed}.png` 再抹字，避免 regenerate 复用已贴字图产生双重影。
  - **分镜**：`_paper_face_of(shot)` 扫 `subject_action / blocking / beat / dialogue / image_prompt` 判朝向（`turn over / flip over / reverse side / back side / other side / 背面 / 反面 / 翻面`），`_papers` 分支注入朝向句，`apply_paper_text` 按同一面选文本并先 `blank_paper_ink(min_frac=0.035)` 预抹。
  - **拆解层**：`SLOT_GUIDE["prop"]` 加「正反面铁律（2026-12-09）」+ `back_content` 槽 + 「需要观众读清纸面文字时，单独出一个正面特写镜（俯拍或平视正对、纸占画面 1/3 以上）」。
  - 坑：提示词里**不能出现 `printed` / `printed side`**——实测加了 `the printed side of the sheet faces up` 后，首帧纸上立刻冒出一排模糊伪中文（`p6_s2_first_00019`），全部改回 `clean and unprinted`。

- **道具资产图当 init：物件镜终于不再"纸的占比靠掷骰子"（#165，2026-12-09）**：用户一句话「道具资产图当 init」。之前同一镜重绘三次，纸从 12% 面积变 3% 再变换站位，程序贴字只能"纸够大就贴"，画面永远不稳定。
  - **新增 `_prop_init_image()`**：遍历本镜 `props_json`，只认带 `paper_spec` 且 `_prop_in_action()` 命中的道具 → 在 `asset_images`（kind='prop'）里挑 **`meta.prop_main / plain_view = True` 的主视角纯净单图**（早期设计板带「设计图/俯视平铺/配色」标注，误取会让首帧学版式，实测出一整张拼版）→ cover 中心裁到目标画幅 → 落 `p{pid}_s{idx}_propinit.png`。
  - **init 选择链插在场景 init 之前**：`frame_type=="first" and prop_init is not False and 本镜无人物` → init = 道具主图、`prop_denoise` 默认 0.62、`init_from="道具资产图"`。只给物件镜用：道具主图是棚拍俯视，拿去当中景手持镜的整幅 init 会把画面变成"放在米黄桌面上的纸"。
  - **`seed` / `fixed_seed`**：传具体 `seed` 即复现；`fixed_seed=true` 用 `10007*shot.id + idx` 派生定值；默认仍随机。人物镜的稳定解就是这一条（固定 seed + 生成后程序贴字）。
  - **三个真缺陷，逐个实测挖出来的**：
    ① `ShotGenBody` 是白名单，新参数漏写会被静默丢弃 —— 补 `prop_init / prop_denoise / seed / fixed_seed` 并透传进 task `params_json`。
    ② **无人镜默认走 SDXL，而 SDXL 通道不消费 init** —— "道具资产图当 init"形同没接（s2 物件化后出的是空车厢全景 `00014/00015`，与 init 毫无关系）。新增 `_paper_object_shot()`（无人物 + 纸类道具在本镜动作里），引擎分流改为 `qwen if (_qwen_frame_ok(...) or (无人物 and _paper_object_shot(...))) else sdxl`。
    ③ **init 自己带着字**：道具主图是设计板拼出来的"纸 + 程序贴的中文名单"，denoise 0.62 出的首帧上会复刻出一排**长得像中文的伪字**（`末亊车 · 蘸鬃奢亰`、`鸨脆 0> 礽闪`、`斜文 25`）。新增 `_blank_paper_text()`：init 落盘后对纸内的**墨迹与红笔**做 inpaint（纸的折痕/光照/投影全保留），把 init 变成干净纸——纸面内容一律由生成后的程序贴。
  - **满幅纸贴字**：`paper_text_overlay()` 原来 `frac > max_area(0.92)` 直接跳过，而物件镜的纸铺满整幅（`area=1.00 ar=1.73`），贴字整镜落空。改为 `frac >= max_area` 时按整幅矩形贴、不做四边与长宽比校验。
  - **暗场纸检测**：`paper_quad()` 加第三路判据——夜景里的纸被压到 `V≈100`（s2 实测纸面 BGR(73,83,97)），原来的"亮纸"两路全不中。按"低饱和 + 比画面中位亮度亮 1.18 倍"再找一次，白墙/座椅靠面积与四边守卫挡。
  - **真实链路实测（task 672→673）**：s2 物件化后走 `img_qwen_image` + 道具 init，首帧 `p6_s2_first_00017_.png` —— 干净纸面 + 程序贴的「末班车 · 乘客名单」+ 表头「序号 姓名 座位 备注」+ 6 行中文人名 + 第 4 行「孙倩 19 已上车」红圈，字按纸面透视、避让原红笔，画风与资产库一致。
  - 边界（已实测，别重复踩）：人物中景镜的手持纸在 480 宽画幅里只有 ~81px 宽（`w<100`），贴字主动跳过——宁可不贴，也不把字糊上去；这类镜要上字得改成物件特写镜。Qwen 侧仍无 openpose 控制网，多人镜一次喂 4 张会拼成宫格，只喂一人两件套安全。

- **纸面内容进分镜：纸不再被画成平板，字由程序贴上纸（#164，2026-12-09）**：用户口径是「乘客名单不该是一张空白的纸，纸上应该有乘客名单，公交票同理，要在**拆解层**和**后续程序文字拼接**上一起优化」。设计板一侧上一轮已通，本轮把同一条能力接到分镜，并顺手挖出两个"纸被画坏"的真凶。
  - **真凶一：拆解层把纸写成了电子设备**。项目 6 s2 的动作句原文是 `handheld tablet with glitching interface`——所以首帧出来是一块**发蓝光、满屏乱码的平板**，纸上贴字整条链路直接落空（检测不到白纸）。两处同时治：① `SLOT_GUIDE["prop"]` 加"纸类铁律"：名单/车票/协议/报告一律是 paper sheet，严禁写 tablet/ipad/screen/display/interface/hud；② `sanitize_asset_slots()` 代码兜底——当道具带 `text_content`（纸/牌面类）或 subject 含纸类词时，把设备词换成 `paper sheet` 并删掉 `with ... interface` 从句。
  - **真凶二：分镜提示词的纸类词表漏了 list/ticket**。`_PAPER_EN_RE` 只有 paper/report/document…，`blank system list` 不命中 → 整条"空白纸"净化与纸类负面都没挂上。补齐 list/ticket/slip/manifest/roster/memo/note/folio/dossier/logbook。同时 `_PAPER_BLANK_EN` 从"淡黄纸"改成"off-white 纸质纸面 + not a screen / not a tablet / not a backlit panel / no glow"，`_PAPER_NEG` 补 tablet / touch screen / display panel / glowing panel / backlit lcd / blue screen glow / hologram。新增 `_paper_not_screen()`：在纸类镜里把 `tablet|ipad|touchscreen|display panel` 换成 `a plain paper sheet`、把 `with ... interface` 整段删掉，并在 `_papers` 分支里最先执行。
  - **纸面检测判据重写**：`paper_quad()` 原来只认"打印纸白"（`b>232 且 r-b<12`），而分镜里的纸是**米黄 + 被夜灯压暗**的（s2 实测纸面 RGB≈(235,224,198)，B=198 被直接排除，日志一直刷"找不到纸面四角"）。改成 HSV 判据 `V>=145 且 S<=72 且 r-b<=55`，与旧判据取并集；面积阈值参数化 `min_frac`（设计板 0.15、分镜 0.035）；尺寸门槛 160→100（s2 的手持纸只有 141x178）。
  - **小纸排版**：`_paper_face_layer()` 加字号补偿 `_k = clamp(210/min(w,h), 1.0, 1.6)`；纸宽 <230px 走 **compact 单列**（只留"序号 姓名"两段，4 列在 140px 宽上必然互相压成一团），行距下限抬到 0.070H、上限 0.100H，每行再按纸宽逐行缩字号（不低于 0.020H）。
  - **实测**：s2 首帧 `p6_s2_first_00011_.png` 从"发光平板"变成**一张空白米色纸**（纸类净化生效）；离线对同一张图跑 `paper_text_overlay` 成功把「末班车 · 乘客名单」+ 6 行序号姓名 + 第 4 行手绘红圈按透视贴上（`_test/s2_papertext3.png`）；真实链路 `00012` 那版纸只有 ~85px 宽，`w<100` 主动跳过贴字（宁可不贴，也不把字糊上去）。
  - 残留：Qwen 同一镜每次重绘构图都不同（00011 纸大、00012 纸小、人还换了站位），贴字只能"纸够大就贴"。要彻底稳定得走"场景/道具资产图当 init"那条路，未在本轮处理。

- **道具资产"英文名 + 白纸"收口：名字在入库前中文化、纸面内容由代码排版（#163，2026-12-08）**：用户贴项目 6「夜班公交」资产库截图，两个问题——五个道具名又回到英文（`system_list` / `bus_ticket` / `bloody_knife` / `pen` / `rearview_mirror`），前两张设计图是**空白纸**，"内容不见了"。
  - **英文名的根因不在设计板，在拆解层**：`design_board.cn_name()` 只给设计板标题做翻译，`props.name` 一路原样走完拆解 → 候选 → 入库。而这条链路是环环相扣的：拆镜模型输出英文 slug → 前端卡片显示英文 → 更糟的是 `_finalize_props` 按名字比对"库内道具"，英文名一个都对不上，于是**库内已有的道具被判成库外幽灵道具**：引用 1 次的直接删掉、引用 ≥2 次的又新建一个英文资产。分镜从此拿不到资产库的图（用户反复说的"一到分镜画风就完全变了"就是这么来的），库里还会多出一条重复道具。
  - **两道闸一起加**：① 拆解阶段 `await _localize_prop_names()`，在 finalize 之前把所有英文 slug 译成中文，并**对齐库内已有中文名**——多词短语走 `subject` 槽位 slug 匹配（`system_list` 命中 `blank_system_list_with_red_pen_circle` → 乘客名单），单词名只走中文名对齐（`pen` 若也走 slug 会撞进 `...red pen circle` 被错判成"乘客名单"，实测踩过）；同名合并计数。② `confirm_candidates()` 入库前再 `await cn_name()` 兜一遍，并 `_rename_prop_in_shots()` 同步该项目所有镜头的 `props_json`（name 是直连键，不同步就断链）。
  - **白纸是两个独立原因**：`system_list` 的 `prompt_json` 根本没有 `text_content` 槽（样张分支整段不进）；`bus_ticket` 的 `text_content` 是字面量 `bus_ticket`（LLM 把 slug 填进去了）。新增 `paper_content_spec()` + `_paper_content_panel()`：扁平纸类道具**一律**加 470px 纸面内容面板，按类型（名单/车票/报告）自动排中文——名单给「末班车 · 乘客名单」+ 表头 + 6 行虚构姓名 + 红笔圈第 4 行，车票给线路/日期/票价/票号/检票五行；`text_content` 只有在类型认不出时才当权威（否则中文化的道具名会让面板退化回一行标题，又变成白纸）。
  - **实测（真实链路，非离线脚本）**：`p6_prop1_board_978620253.png` 标题「乘客名单」、纸面 6 行完整、红圈贴合；`p6_prop2_board_2092453762.png` 标题「公交票」、五行票面中文；画面内依旧零伪字（提示词仍写 *left mostly blank, no letters or numbers*）。
  - **重拆验证**：项目 6 第 1 集重拆后 12 镜的道具全是中文（`["钢笔","乘客名单"]` / `["后视镜"]` / `["染血匕首"]` …），5 条资产全部命中库内既有行，**没有新增英文幽灵道具**（此前每次重拆都会多一堆）。
  - 边界：`is_flat_prop()` 对名单/车票为 True，匕首/钢笔/后视镜为 False（只有 flat 才加纸面面板，非 flat 道具不会被误加）。


- **接着治两条残留：屏幕伪字的指令来源 + 暖黄顶灯的四层压制 + 全景改用场景资产图 init（#162，2026-12-08）**：上一轮留下的两项（s2 顶灯不亮、s21 屏幕伪字且构图偏半身）都已定位并修完，s21 彻底解决，s2 靠"资产图当 init"拿到了稳定解。
  - **屏幕伪字的真凶不是负面词，是动作句本身**：s21 的提示词原文是 `walkie-talkie screen displays rapidly scrolling green numbers counting down` —— 模型忠实执行了这句话，屏幕上就是一串绿色乱码。纸面治理那套（空白纸 + 印刷体负面）对屏幕无效，因为伪字来源是"数字/UI"而不是"印刷体"。新增 `_screen_show_blank()`：把 `screen/display/panel + displays/shows/reads/flashes + numbers|digits|text|code|countdown…` 整段改写成 *"screen glows with a plain bright green backlight, the panel stays blank with no characters"*，**保留设备与光色**（绿色背光就是这一镜的信息点），只把"内容"拿掉。配套 `_SCREEN_NEG`（数字/UI 类负面）与纸类负面分开挂，按道具 brief 是否命中设备词二选一。
  - **`_paper_blank()` 曾把整个对讲机换成一张黄纸**：`_PAPER_EN_RE` 含 `screen|phone|tablet|panel`，命中就返回 `_PAPER_BLANK_EN`——设备类道具的机身、天线、旋钮全部丢失。改成三分支：设备类 → 保留原 brief + 追加"屏幕是纯黑玻璃、不显示任何字符"；纸类 → 整段换空白纸；其余 → 原样。
  - **暖黄顶灯被四层东西一起压着**：① 负面词里的泛 `orange glow`（#159 为治火光加的）把"暖黄灯光"这个语义一并杀掉了——暖黄就是 orange/yellow glow；已收窄为 `burning orange sky, orange fire glow, wall of fire, blurred orange background`，火色仍由 fire/flames/sparks 兜。② 场景 `light` 槽里写的 `dim yellow overhead fluorescent lights` 自带 `dim`，等于命令模型"把灯画暗"，而这与资产图本身不符（图上灯带是亮着的）——运行时摘掉 `dim/dimly/faint/faintly/barely lit`。③ 只有灯位描述、没有"光落在哪"，广角里模型根本不画灯带——新增 `_light_visible_hint()`，把色温翻译成可见受光面（`warm ceiling light strips glowing along the car roof, warm pools of light on the floor and seats` / `cool blue light spilling in from the windows`）。④ 光词原来一律追加在提示词末尾，服从度最低——改为 `_scene_env_split()` 拆出 `(空间词, 光词)`，把光词**插回场景槽原位**。
  - **s2 的"突然的冷暖对比"不是光位**：`shots.light` 是 `sudden contrast between warm interior and dark exterior`，"sudden" 是时间副词、"contrast between A and B" 是修辞结构，模型读不出"灯什么颜色、光从哪来"。新增 `_LIGHT_VAGUE_RE` + `_light_detemporal()`，改写成 `warm interior against dark exterior`（保留冷暖对照、去掉叙事外壳）。**坑**：首版用 `search` + 重建字符串，拿整条长提示词调用时会把这一小段以外的内容全丢掉（实测把 `wide shot, sitting, subway door swings open violently` 整段吃没了），必须用 `sub`。
  - **全景改用场景资产图当 init（本轮的关键一步）**：前四版 s2（纯文生图，参考图从"立绘+场景"到"只有场景"）全部失败在同一个点——空间关系每次重掷，顶灯亮不亮全看运气。新增 `_scene_init_image()`：把 16:9 资产图 **cover 中心裁切**成 9:16（等比缩放 + 裁左右，不拉伸；裁完正好是中央过道 + 顶部灯带），作为 `char_qwen_img2img` 的 init。与"拿脸锁图当 init 会锁死大头构图"不同，这里锁死的正是我们要的环境。
  - **踩到的两个坑**：① init 与参考图同喂场景图 = 空镜强化，出成空车厢——init 为场景图时参考图改喂立绘。② API 的 `ShotGenBody` 是白名单结构，`scene_denoise` 不写进去就静默丢弃，denoise 0.95 和 0.62 出图一模一样（连跑三版才发现）——已把 `scene_init` / `scene_denoise` 加入 body 与 task params。
  - **实测**：s21 `00008` 屏幕是**纯绿发光方块，零数字零乱码**，画面出现金色轮廓光（`orange glow` 负面放开后的效果）；s2 `00023`（场景图 init + denoise 0.85）—— 座椅、灯带、车窗海报、车门、纵深全部与资产图一致，**顶部灯带亮着**，窗外冷蓝雨雾 + 远处人影，人物站在画面右侧、人小环境大。对比 `00015`~`00022`（顶灯黑、空间每次重掷、人物占满画幅），环境一致性从"看运气"变成"确定"。
  - **残留**：s2 `00023` 里那张空白协议落在座椅上（应为手持），是道具归属句在全景里权重不足，未治；Qwen 侧 openpose 硬约束仍缺控制网（#160 结论不变）。：用户原话"资产库里的图在分镜中没有完全使用，不然一到分镜画风就完全变掉了"。逐镜 dry run 查出两个硬伤，都是"整条链路没接上"而不是模型不行。
  - **多人镜与物件特写镜的参考图被整段清空**：`_qwen_frame` 原来写 `if _closeup_no_face(...) or _nchar > 1: refs = []`。项目 7 的 27 镜里，`_closeup_no_face` 命中 15 镜（判定是"特写/近景 + 无面部词"），加上多人镜，等于**大部分镜头一张资产图都没喂**，全靠文字锚词自由发挥。改成三段：物件镜喂道具图、多人镜喂主角两件套、其余喂人物两件套，实测 **27/27 镜有参考，0 空**。
  - **不能按 `_closeup_no_face` 直接喂道具**：同一条判定会把掐喉特写 s22/s26/s27 算成"物件镜"，喂"协议/报告单"等于把 `_drop_unused_props` 刚摘掉的纸反向塞回画面。正确口径是复用 `_prop_in_action`——**道具只在本镜动作里真被用到时才是主体**，否则回落到人物两件套。另加 `_person_at_center`：blocking 里"画面中心"的主语是人（`passenger at frame center`）时一律不算物件镜，s16 因此从"一张纸的特写"回到"乘客举着协议"。
  - **主角按 blocking 判定，不按数组顺序**：`_lead_by_blocking` 只认"整个人在画面中心"，明确排除 `passenger's hand at frame center` 这类局部（掐喉镜若按此判会画错人）。需要中文名→英文名映射，新增 `_name_en_map`（读 `characters.prompt_json.name_en`），项目 7 已补 `林默=lin mo`、`乘客=passenger`。
  - **没有脸锁的角色不再裸奔**：`_face_ref_paths` 原来 `face_lock_path` 为空就 `continue`，该角色在分镜里零参考。现在回退到最新一版正面立绘 `_latest_front_board`。
  - **场景光源槽从来没进过分镜**（这条最直接）：`_scene_env_tokens` 只取了场景资产的 `space` 槽——"subway car interior with metal seats and handrails"，而定义这个空间光线的 `light` 槽（"dim yellow overhead fluorescent lights, cool blue tones from outside rain"）**完全被丢弃**。所以资产设计图上那对"暖黄顶灯对撞冷蓝车窗"在分镜里一处都打不出来，全片灰暗。现在 `space + light` 一起带出（light 取前 12 词，9 词会截断成 "cool blue tones from"）。
  - **全景/远景把场景锚图当参考图喂进 Qwen**：原来场景图只被 `grade_to_scene_anchor` 事后调色，而 16:9 锚图与 9:16 首帧的 LAB 均值本来就不是一回事，迁移只会把首帧压暗。现在 `_wide` 分支 `refs = [立绘, 场景图]`，参考图说明改为按顺序逐张点名（`kinds` 驱动：face / body / scene / prop），不再靠 `len(refs)` 猜——三张图不点名会被平均成一张"平均值脸"。
  - **实测（项目 7）**：s16 从"林默举纸"改成乘客举纸（reference 换人成功）；s3 双人镜喂主角两件套后**没有出宫格**，前景林默与后景风衣乘客区分清楚；**s26 掐喉不再是自掐**——一只带怀表的手从左侧扣住林默咽喉、林默仰头，手明确属于乘客（这条是"补齐 characters + 参考图 + 关系句"三者合力的结果，没用 openpose）；s2 全景加了场景图参考后纵深结构明显更像资产图（过道向远处延伸 + 远处人影），但**暖黄顶灯仍未打亮**，属残留。
  - **数据层发现的根因**：s26/s27 的 `characters_json` 只有 `["乘客"]`，而 blocking 明写 `Lin Mo's body in background`——角色表丢了被掐者，模型只能画"一个人掐自己"。已改为 `["林默","乘客"]`（被掐者在前，因为画面里露脸的是他）；s22 同。拆解层"blocking 提到但 characters 漏记"这个口径问题**尚未从生成侧治理**，只修了这三镜数据。
  - 残留：s21（对讲机屏幕特写）道具图生效、对讲机外观对，但构图是半身而非屏幕特写，且屏幕上有绿色乱码数字（纸面伪字治理只覆盖纸质，未覆盖屏幕）。

- **双人镜姿态硬约束：代码绘制 openpose 骨架 + 四条通道实测（#160，2026-12-08）**：掐喉特写（项目 7 s22/s26/s27）反复出成"自己掐自己/自己托下巴"。根因是**局部特写里 Qwen 没有"第二具身体"的概念**，提示词里写 `another man's hand` 也没用——它只会把手接到画里唯一的那个脖子上。所以必须给结构硬约束，而不是继续调词。
  - **骨架图由代码画，不从图里提**：新增 `app/services/pose_service.py`，PIL 直接按 0~1 归一化关键点画 COCO-18 骨架，OpenPose 官方 18 色 + 官方 limbs（这套颜色是关键点类型的编码，自己配色模型读不懂）。画布外的点允许越界，用来表达"人在画外，只有手臂进来"。`POSE_LIB` 现有 `throat_grip` / `throat_grip_xl` 两套配方：掐人者只给肩肘腕三点（不给腿——给了腿必画全身，特写就废），被掐者只给鼻颈双肩双眼双耳。`pose_path_for_shot()` 按镜号落 `s{idx}_pose_{recipe}.png`。不用 `OpenposePreprocessor` 是因为它需要一张"已经画对的源图"，是个死循环。
  - **四条通道实测**：① SDXL（`animagine-xl-3.1` + `controlnet-openpose-sdxl`，strength 0.9 / end 0.85 / 28 steps / cfg 6.0）**有效**——仰头下颌 + 张开手掌从前景罩住喉部，姿态读得通是别人的手；但输出是平涂厚描边的线稿族，且极易压成近乎全黑蓝，不能直接当首帧。② 同一骨架塞进 `TextEncodeQwenImage21` 的 `images` **无效**，出图仍是自掐，证明该通道是弱条件、不认结构。③ `QwenImageControlNetLoader` 挂 `control_v11p_sd15_openpose` **架构不兼容**，报 `expected input[1,64,160,90] to have 4 channels, but got 64 instead`（SD1.5 控制网 4 通道 vs Qwen 64 通道 latent）。④ Qwen img2img denoise 0.5 / 0.72 **换不了画风族**，init 是平涂出来还是平涂。
  - **结论与未决**：本机缺 Qwen 侧可用的 openpose / union 控制网，`Qwen 画风 + 姿态硬约束`这条路目前走不通。要继续只能二选一：补一个 Qwen-Image-ControlNet-Union 类模型（GB 级，按既定偏好走 hf-mirror.com），或接受"SDXL 出结构图 → 再转画风"的两段式。**该选择待用户拍板**，代码里尚未接这条链路（`_gen_frame` 还不认识骨架图，无 DB 列、无 API 参数）。
  - 踩坑：`pose_service` 的坐标千万不要凭感觉微调，腕点往左挪 0.1 手臂就够不到脖子、往右挪就变成掐自己。现存的 `throat_grip` 数值是等价过 720×1280 像素坐标 (150,900)/(330,760)/(505,600) 的那一组，实测可用。

- **"背景凭空加元素"治理：光位槽去叙事化 + 落单道具摘除 + 特写服装降噪（#159，2026-12-08）**：用户点名 s22（掐喉特写）背景"莫名一片火光、色调偏橙"。查下来**不是模型幻觉，是提示词自己写的**：`shots.light` 存着 `red glow from earlier scene still lingering in the background` —— 拆解层 LLM 把"上一镜的红光还没散去"这种**承接叙事**写进了光位槽，模型逐字照画。顺带发现同一镜还挂着本集道具并集里的"DNA 报告单"，特写里凭空多一张纸，模型为了装下它把镜头拉开、又补了一组持纸场景。三处一起修。
  - **光位槽只认物理光**：`_light_short_grade()` 新增 `_LIGHT_STORY_RE`（`from (the )?(earlier|previous|last|prior) (scene|shot|frame|moment)` / `still lingering` / `leftover` / `remains from` / `carried over` / `from before`），命中即把整句换成 `dim interior lighting`。坑：`gs`（光影预设）为空时那个分支用的是 `_light_short(light)` 回读原句，过滤等于白做——改为 `_clip_words(base, 7)`，`base` 才带过滤结果。验证：`cold blue light from the window on his left` 不受影响（"from the window" 不命中），`red glow from earlier scene…` → `night, dim interior lighting`。全片只有 s22/s26/s27 三镜命中，都属掐喉戏。
  - **落单道具按镜摘除**：新增 `_drop_unused_props(db, shot, prompt)`，对特写/近景遍历 `_prop_brief()`，用 `_prop_in_action()` 判该道具是否出现在 this 镜的 blocking/subject_action/beat 里，没出现就按逗号段整段删（段与 brief 的实词重合 ≥2 且含 paper/sheet/report/radio 等实物词才删，避免误伤）。**必须放在 `_paper_prop()` 之前**，并把删掉的道具从 `_papers` 里剔除，否则伪字治理会把纸又"补"回句尾。实测 s22 删掉 `a yellowed medical report sheet with a crumpled texture and water stains`，s16（blocking 含 `holding yellow report`）保留 ✓。
  - **特写服装段内部降噪**：`_CLOSE_APPAREL` 命中 "shirt" 时整段保留，下装跟着漏进去（`dark blue button-down shirt+white tie+khaki trousers`）。新增 `_strip_lower()` 按 `+` 拆段剔掉 trousers/pants/skirt/shoe/boot/sock，特写里只留袖口领口。
  - **火光负向做第三道保险**：`_qwen_frame` 里若场景与提示词都不含 fire/flame/burn/spark/smoke/explosion/ember/torch/candle，就往 negative 补 `fire, flames, sparks, explosion, smoke, embers, orange glow`，防模型自己脑补"上一镜烧起来了"。
  - **掐喉特写不能只剩一个身体**：瘦身把"两个人"的锚点删干净后，s26 出成"他自己托着下巴"（`00007`）——画面里只有一个脖子，模型只能让手摸自己。在 close 分支补一句 `one man's hand clamped around another man's throat, two different men, the throat belongs to the man being held`（仅当原文含 throat/neck 且提及两人时）。
  - **实测（三镜，均 40~60 秒/镜）**：s22 `00008` 手掐林默咽喉、仰头闭眼、背景只余模糊暗蓝；s26 `00008` 手扣在喉侧、仰头；s27 `00007` 拇指与四指扣喉。三镜**零火光、零伪字、零凭空道具**，暗调与本集一致。对比旧版 s26 `00006`（背景大片红光 + 右手边一张写满乱码汉字的黄纸 + 手在捏下巴）三项问题全消。
  - **仍未解**：局部特写里 Qwen 没有"第二具身体"的概念，掐喉仍读得成"自掐"（手与被掐者同属一人）；要真解决得走双人 pose 参考或局部重绘，属另一条链路。

- **多人镜"先出单人再合成"落地 + 单人提示词改到组装层生成（#158，2026-12-08）**：s3 的 40 岁乘客一直被画成年轻帅哥（他只占提示词 ~12 个词，底模按"青年男性"先验补人）。用户拍板走高成本路线：每人先出一张单人图，再用 Qwen-Image-Edit 合成。这轮把链路从"运行时回剥"改成"组装层生成"，并跑了 9 个多人镜验证。
  - **单人提示词必须在组装层生成，不能运行时回剥**：`_gen_frame` 里的 `_look_tokens` 会把 `characters_json` 里**所有**角色的外观锚词再插一遍，运行时想从拼好的整句里按段删掉"别人"必然删错——实测 solo1 图里照样出现第二个人，solo2 被画成了主角。改为在 `_assemble_shot_prompts` / `reassemble_episode_prompts` 里循环每人复制一份变量字典，覆盖 `char_short`（本人完整外观 30 词）、`layout`（`, only one person in frame, no other characters`，**带前导逗号**，模板是 `{props_short}{layout}` 直连）、`state_short`（只给主角）、`props_short`（配角清空）、`action`，同一套模板渲染第二遍，落库到新列 `solo_prompts_json`（`char_looks_json` 同步回写）。`_qwen_multi_compose` 优先读该列，`_solo_prompt` 只做老数据兜底。
  - **配角动作按名字匹配，不按段落序号**：第一版按"第几段"切 blocking，8 个多人镜里有 4 个顺序对不上——s16 的 blocking 是 `passenger at frame center, holding yellow report`（乘客排第一却是主体），s20 是 `Lin Mo at frame center holding walkie-talkie`（布局词一过滤整段就没了），s5/s22/s24 的 `characters_json` 还是乘客在前。改为 `_SOLO_ALIAS`（林默→lin mo / 乘客→passenger / 司机→driver）按名字命中，命中不到就只留体位、不猜。布局短语（at frame center 等）改为**段内剔除**而非整段丢弃。
  - **特写/close-up 镜跳过合成**：s5（伸出的手）、s22（掐喉）主体是局部，两张单人全身图没有身份意义，合成器也摆不出这个机位；分流条件加 `_local_shot`（只在 `shot_size` 含"特写/close/detail"时跳过，近景仍走合成）。
  - **合成指令三次试错（都已记档，别再走回头路）**：① `keep the first image / add the second` → s18 出**三个人**（"add"让模型以为还能加人，两张单图的背景人物也保留）；② 把否定词写成文本塞进 negative（新增 CLIPTextEncode 节点）→ s18 直接掉成一片黑糊只剩剪影，这条 edit 链路 cfg 只有 2.5，**吃不消强 negative，必须继续用 ConditioningZeroOut**；③ 只写 `same clothes as image 2` → s18 两人**都**变成黑风衣乘客，主角的蓝衬衫白领带消失，s20 前景被混成"蓝衬衫+灰风衣"。最终版：把每人的服装串（`_garment()` 抽 shirt/tie/trousers/coat/boots 这类段）直接写进指令点名，加 `exactly two people, no third person` + `do not swap/dress both the same way/blend their clothing`，并按 `posture_json` 给第二人加体位（s24 由此拿到 `lying on the floor on the right side`）。
  - **实测结果（9 镜）**：s3 / s18 / s20 / s24 合成可用——s24 最成功（乘客站左侧低头、林默躺过道，蓝衬衫白领带与黑风衣区分清楚）；s7 两人一跑一跟；s5 / s16 / s22 走原链路（特写）；**s17 两人同框但黄报告没画出来**、**s18 乘客内搭与主角串成蓝衬衫**、**s22 背景莫名出现火光、色调偏橙**。耗时：单人 2×35s + 合成约 5~6 分钟，一镜 7~8 分钟。
  - **伪字治理（已修，实测通过）**：s16（黄报告特写）原来纸张上被模型画满乱码汉字。两层负向（`text/letters/words/gibberish writing` 由 `_gen_frame` 全局加、纸类再加 `_PAPER_NEG`：printed characters / handwriting / ink strokes / dense text blocks / fake chinese characters）压不住，真正生效的是**逐字替换道具槽**：`_paper_prop()` 判定纸类道具是本镜主体后，`prompt.replace(_ptxt, _paper_blank(_ptxt))` 把 "a folded A4 legal document" 这类名词整体换成一整串物理描述（`_PAPER_BLANK_EN`：single blank pale yellow sheet / one flat unfolded sheet only / soft fiber / light creases / empty unprinted surface / not a form and not a document / no ruled lines, no grid, no border, no header / no characters, no writing），而不是在句尾追加"blank surface"。踩坑：早前用句尾追加，模型照样把纸画满字；纯写 "blank paper" 又退化成一块纯黄方块（`00010`）。合成链路（`_qwen_multi_compose` 的 solo 段）用同一个 `_paper_blank`，两端口径一致。实测 s16 `p7_s16_first_00011_.png` 整张纸纯空白、有纸纤维与不规则边缘。
  - **道具进合成（已修，实测通过）**：`_prop_brief(db, shot, limit=2)` 从 `props.prompt_json.subject` 取外观短句（兼容 `PROP_SHORT_EN`），`_prop_in_action(brief, low)` 用 `_PROP_STOP` + `_PROP_SYN`（radio↔walkie/talkie）判断该道具是否真出现在本镜 blocking/action 里——**只点名这一镜真正用到的道具**（s24 的 props_json 也挂着 DNA 报告单，但剧情是林默躺地，硬塞会造出错误道具）。归属按 hand / floor / between 三类分别写 "held by the man on the left in his hands" / "lying on the floor between them" / 过肩专用句，并补 `only one single sheet is in the frame, the prop is small and never covers or replaces either man`。实测：s17 `00016` 过肩两人 + 手持黄纸；s20 `00010` 前景林默手持对讲机贴到嘴边 + 后方风衣乘客，道具都点出来了。
  - **仍未解**：① 合成器对"服装区分"只有部分服从（s18 内搭仍串色）；② s17 的空白纸偶尔被画成"折成两片"（`only one single sheet` 压不住）；③ `_qwen_multi_compose` 里 solo 阶段的 `neg` 仍沿用整镜负面词，与单人图并不完全匹配。

- **承接槽断链修复 + 全片时间锚 + 多人人数约束 + 场景调色（#157，2026-12-08）**：用户追一句"同分镜 1 和分镜 2，查后续分镜同样问题并修复"。查下去发现上一轮的 `state_short` 承接机制**根本没生效**——模板补丁只改了 DB，而后端每次启动 `seed_templates()` 都用代码里的 `SYSTEM_TEMPLATES` 覆盖 `is_system=1` 的模板，重启一次补丁就没了。这轮把补丁落到源码，并连带修掉三个同源问题。
  - **模板补丁必须进代码，不能只改 DB**：`prompt_templates.py` 的 `shot_first_frame` / `shot_end_frame` 在 `framing_short` / `framing_end_short` 之后插入 `{% if state_short %}, {{ state_short }}{% endif %}`。项目 6/7 的覆盖模板（id 7/8/13/14）同样是 `is_system=1`，随代码统一同步，不必再手工 patch 数据库。
  - **承接句被截成残句**：s3 拼出 `still sitting, still holding the paper, looking up as the` —— 按词数硬截断把一个逗号段切成半句。新增 `_trim_state()`：按逗号段贪心累加、段内重复的 `still ` 去掉、单段超长时截词后剔除介词/冠词收尾（`as/the/at/of/to` 等），并替换 `_carry_state` 里的 `" ".join(words[:9])`。
  - **"有人却写空镜"的矛盾数据**（拆解层兜底）：项目 7 全片 27 镜里 s2/s9 都是 `characters=["林默"]` 但 `blocking="empty subway car, rain hitting windows"`（恰好都是全景）→ 这一镜完全没有"人在哪、什么姿态"的信息，wide 镜只能自己编姿势。新增 `_fix_empty_blocking(shots)` 挂到 `apply_continuity` 之后，命中空镜词就用 `action` 派生 `"{谁} in frame, {动作}"`；s2/s9 两条存量数据也手工回写。
  - **全片"雨夜"却没一个字说夜**：`shots.tod` 27 镜全是"夜"，但 tod 从来不进提示词，而 `light` 槽写的是 `shadows elongate across the floor` 这种不带时间的描述——底模看到"中景+两个人+车厢+灯"就画白天车厢（s3 是全片唯一"开灯日戏"，前后两镜全是雨夜，这正是用户说的"画面风格完全不一致"）。`_light_short_grade()` 新增 `tod` 参数与 `_TOD_EN` 映射（夜→night / 黄昏→dusk / 凌晨→late night…），`light` 首段不含时间词时前置一个时间锚；预算从"光位 6 词"让到"时间 1 + 光位 5 + 预设 5"。两条组装链路都接上了 `tod`。
  - **多人镜人数失控（s3 出三个人）**：`_multi_layout_hint()` 原写 `two people in frame, male 30s left, male 40s right, clear gaps between them`，Qwen 不买账还自己补了个背景路人。改 `only N people in frame, no other characters, ...`；`shot_service._qwen_frame()` 对 `_nchar>1` 追加负向 `three people, four people, extra person, background person, crowd, bystander, group photo`；`_CLOSE_SCENE` 同步新文案，避免特写瘦身时漏删。
  - **"影子入场"类配角不该和主角并列**：s3 的 blocking 是 `shadowy figure enters from left`（还没看清的人影），但 layout 把配角升成并列主体才画出三个清晰帅哥。`_multi_layout_hint()` 新增 `blocking` 参数，命中 `shadowy/silhouette/figure/stranger/unknown` 时改为"前景清晰主体 + 后方虚影"：`{A} in sharp focus in the foreground, {B} blurred and shadowed further back in the aisle`。实测 s3 从三个人并排 → 两人（前景林默持纸 + 后方风衣乘客）。
  - **多人参考图：试过，不可行，已回退并记档**：曾把多人镜从"不传参考"改成"每人一张立绘"，结果 Qwen 把两张立绘当成多图对照任务，s3 直接输出 **2×3 宫格拼贴**（同一对人重复六次），`_PANEL_NEG` 也压不住。已回退为 `_nchar>1 → refs=[]`，`_outfit_refs_multi()` 一并删除。
  - **场景调色接入生成后处理**：新增 `grade_to_scene_anchor()`（LAB 均值方差迁移，alpha 0.7，L 通道限幅 ±22，原图另存 `*_raw.png` 便于回退），在 `generate_shot_frame` 里紧跟 `_gen_frame` 执行，`params.grade=false` 可关闭。全片亮度从 19~76 收窄到 18.8~69.2，s3 的"开灯日戏"被拉回雨夜区间。
  - **27 镜重跑**：清空首帧后 `batch-frames {"chain": false}`，**27/27 成功、约 14 分钟**。联系表 `docs/screenshots/103_ep4_all27_contact.png`；s1→s2→s3 序列对比 `105/106_ep4_s1s2s3_*.png`。人数、服装、暗调三项已稳定；**仍未解**：① Qwen 在 wide 镜里压不住体位（s2 该"坐着"却画成站立/扭身，数据层根本没有 sit/stand 字段）；② s9（18.8）与 s16（69.2）仍是亮度两端的极值；③ 多人镜第二角色外观仍不锚。

- **分镜风格断裂三修 + 拆解层主体绑定/景别去重 + 27 镜首帧整体重跑（#156，2026-12-08）**：用户传分镜页截图，指出"分镜 1/2 完全接不起来、风格完全不一致、资产没锚定，只锚在单图上"。逐条查证后修三类根因，并按新链路重跑项目 7 第四集 27 镜首帧（27/27 成功）。
  - **风格断裂的真凶是"底模按景别分流"**：特写/近景/中景走 Qwen（与资产板同族 2.5D 厚涂），全景/远景落回 SDXL AnimagineXL（明亮 Q 版粗描边）——同一集换了底模家族，s1 暗调厚涂、s2 Q 版大头就是这么来的。`_qwen_frame_ok()` 改为"凡有角色的镜头一律 Qwen"，空镜仍走场景锚图 img2img；旧的多人镜/尺寸白名单分支删除，只留注释记录历史依据（SDXL 双 IPA 连跑 9 版全崩 vs Qwen 一次出对 `probe_multi_00001`）。
  - **"一图两构图 / 生成成大头"三个叠加因**：① 外形锚词把整套五官塞进提示词，模型必须把脸放大到能看清五官，`wide shot` 被丢掉；② 全景镜仍把 390×370 的面部特写当参考图喂进 Qwen 文本编码器，景别被一起带进来；③ SDXL 双 IPA 串味。修：`_look_tokens()` 全景/远景只取 `clothing`；`_qwen_frame()` 新增 `_wide` 分支（构图句 + 负压 close-up/full body/face fills the frame/portrait）；统一 `_PANEL_NEG`（multiple panels / split screen / two panels / collage / contact sheet / inset image / picture in picture / duplicate character / two heads / mirrored image）压到 wide、物件特写、脸特写三条分支。
  - **"没锚定资产、只锚定单张图"**：原来每人只传一张 `face_lock` 裁脸图，衣服全靠文字猜。`_face_ref_paths()` 改为每人两张 `[脸, 同版正面立绘]`（新增 `_outfit_ref_for()` 按版本号反查 `*front*<ver>*.png`，只收竖版单人立绘，宽<600 且高>600，排除整板），提示词按顺序说明"第一张定脸、第二张定衣服"；全景镜 `_outfit_only=True` 只喂立绘不喂脸，免得参考图把景别拽成特写。
  - **拆解层：动作句没有主语**（s2 姿势瞎编的根因）：s2 的 `image_prompt` 是 "wide shot, subway door swings open violently, wide view, full spatial layout readable…"，通篇没有"人"，模型只从锚词知道"有个黑发男"，姿势全靠自己编（出成双手握拳、双腿大开的迎战站姿）。新增 `_bind_subject(action, char_names, size)`：特写/近景不绑、动作已含 he/she/they/man/people 等指代不绑、**多人镜不绑**（layout 槽已给 "two people in frame, male 30s left…" 站位，再加 "they reacting" 只是重复），其余中景/全景补 `, he reacting in frame`。踩坑：第一版用 `_clip_words(..., 15)` 收尾，而 `_clip_words` 是按逗号段累加、超预算整段丢弃，动作句已占 11 词 → 刚补的主语被整段丢掉（实测 s2 拼完仍是原句）；改为直接拼接、不过 `_clip_words`。
  - **拆解层：景别词重复**。s2 同时有 `wide shot`（framing_short）与 `wide view, full spatial layout readable`（task 槽）。新增 `_strip_dup_size(tokens, framing)`：景别词出现在 framing 里即从 token 串删掉。踩坑两次：① 第一版写成"同时出现在 framing 字符串里才删"，`wide view` 与 `wide shot` 字符串不同 → 一个也删不掉；② 第二版挂在 `composition` 槽上，而**短版模板根本没有 composition 变量**（变量只有 style_short / framing_short / action / char_short / layout / scene_short / props_short / task / light_short），重复真正来自 `task` 槽（`establish` 任务词自带 "wide view"）。最终落在 `task` 槽，拆解组装与重组装两条链路各一处。
  - **接力通道是链路外的"野路子"（新发现）**：`chain_shot_frame()` 自己 `pick_model("scene", allowed_families=sdxl)` 再 `_img2img denoise 0.35`，既不是 `img_qwen_image`、也不喂角色参考图，且不看景别——用 s1 的双手捧纸特写接力出 s2 全景，s2 被画成了同一张手部特写（这一版 27 镜里 24 镜走接力、13 镜跨族，几乎全废）。现在整函数委托 `generate_shot_frame(chain_from_prev=True)`（Qwen 通道 + 资产参考图 + `QWEN_CHAIN_DENOISE`）；`pipeline_service` 新增 `_size_family()` / `_compat_chain()`，**跨景别族一律不接力**。
  - **尾帧回落**：`_gen_frame()` 原来"尾帧提示词为空就抛错、整镜失败"，改为回落首帧提示词 + `subject_action` + `slight motion progression, same framing and lighting`（s1 尾帧一直缺失、成片硬切的问题解决）。
  - **27 镜重跑结果**：清空首帧后 `batch-frames {"chain": false}` 全独立生成（新链路＝统一 Qwen + 资产参考图 + 构图句，不靠上一镜继承构图），27/27 成功、约 14 分钟（32 秒/镜）。抽查 s1/s2/s9/s15/s24：画风同族（2.5D 厚涂暗调）、单一画面、景别正确、服装与资产板一致。
  - **仍未解**：① 多人镜第二角色外观不锚（两张脸同进编码器互相污染，实测出两个一模一样的黑发少年，所以多人镜不传脸参考）——s3 的"40 岁神秘乘客"被画成年轻中性脸；② 各镜曝光/明暗仍不统一（s3/s24 明显比 s9 亮），根治要靠生成后的统一调色（按场景锚图做 color transfer），未做。


- **项目 7「冒烟测试-末班地铁」全流程冒烟 + 六类 bug 群修复（#155，2026-12-07）**：用户要求"重新起一个项目跑冒烟测试"，从建项目一路跑到首帧。结论是**流水线主干通**（大纲→剧本 1420 字→27 镜→候选项→8 个资产板→27 张首帧全部 `first_ready`），但暴露的坑集中在"LLM 返回值形态"和"提示词取字段太抠"两类，全部已修。
  - **拆解 0.95 处崩 `TypeError: sequence item 3: expected str instance, list found`**：LLM 把 `sfx` 返成 list。修 `action_vocab.detect_action` 加 `_as_text()` 递归归一（list 取 join、dict 取 values），`script_service._s()` 对全字段归一，`duration` 支持 "3s"/"3秒"/数字。
  - **同一角色被拆成两个名字**（「乘客」/「隐形乘客」）：新增 `_merge_character_aliases()`——短名是长名后缀、长度差 ≤4、至少出现 2 次、库内已有名权重 +100；归并结果写 `prop_notes["merged_characters"]` 留痕。
  - **LLM 臆造无人引用的场景**（「末班 47 路公交」，27 镜里没有任何一镜用它）：新增 `_finalize_scenes()` 丢弃并记录 `skipped_scenes`，避免资产库凭空多一个要出图的场景。
  - **候选项槽位被剧情态污染**：林默的 expression 写成 "eyes wide with terror"、pose 写成 "fingers white from gripping"、accessories 写成 "paper in hand"；乘客 face 写成 "pale skin, deadly calm eyes, no visible mouth features"。这些描述进设计板后，三视图和特写就被画成"演戏中"的样子。重写 `_PREFILL_RULES`（角色 expression/pose/accessories 只允许中性常态，道具禁止可读文字），并新增 `script_service.sanitize_asset_slots()` 做代码侧兜底，接入 `prefill_candidates_batch` 两处与 `api._slots_for()`——不依赖 LLM 听话。
  - **扁平纸面道具版式常量自身带伪字指令**：`PROP_FLAT_DESIGN_SPEC` 里写着 "clearly legible / handwritten annotation labels"，模型照做导致纸面全是乱码。整段改写为"纸面基本留白、只有淡墨痕/折痕/一枚红章、no letters or numbers"，`_clip_n()` 同时由按词截断改为按逗号分句截断（修 `"wide eyes with"` 这类残句）。
  - **角色板三视图画成 12 岁少年**：三视图格没有注入 identity，模型只看到"黑色短发、深色衬衫"。`_board_turnaround_prompt` 补 `clip('identity',8)` + "SAME adult person" + "adult body proportions"，`BOARD_CLEAN_NEG` 追加 child/teenager/chibi/bobblehead/huge eyes/doll eyes/oversized irises/cartoon baby face，`_board_face_prompt` 与 heads 正向提示补 "adult facial proportions, normal realistic eye size"。
  - **heads 格硬编码 "mature adult man, narrow sharp eyes"**，与 init 打架（角色本是圆脸大眼），改为只写性别与年龄带；**props 格硬编码「公交司机工牌+钥匙+笔+纸票」**，改为按 `accessories` 派生 + 通用小物（钱包/钥匙/圆珠笔/空白卡片）。
  - **道具板「对讲机」每格一只假手 + 屏幕写出 `[-3306`**：subject 原文含 `held in a trembling grip by a pale hand`，details 写"绿滚动数字"。`sanitize_asset_slots` 的 prop 分支新增 `hand_re`（held/holding/gripped/in hand/by a pale hand）与 `scr_re`（digit/number/readout/countdown/数显/数字/读数/倒计时），命中即整句丢弃并补 `the display panel is dark and unlit, no digits, no numbers, no readout`；注入短语做**幂等剥离后重加**（`unmarked surface / faint fibre texture / no readable letters / the display panel is dark…`），实测连跑两遍输出完全一致。另修 `_PREFILL_RULES["prop"]` 与 `_prop_subject_fill` 里教坏模型的示例（"dense printed legal text" → "blank surface"）。
  - **角色板色卡四块几乎同色、无 HEX**：旧实现取"服装区平均色 ±40 明度"4 块。改为复用 `design_board._palette(got["front"], 5)` 直方图取主体 5 色并在块下写 HEX；首次字号 16 时 5 个色号挤成一行重叠（`#C49464#1C2C4G…`），改 `_cw=62, _gap=6, _f_hex=_cjk_font(12)`。
  - **脸锁不随重跑刷新（隐蔽且致命）**：`generate_portrait_board` 原来只在 `face_lock_path` 为空时写一次，于是角色重画成成年版后，`characters.face_lock_path` 仍指向第一版"少年脸"，首帧参考全部白改。改为：锁指向本角色自动生成的 face（文件名含 `_portrait{id}_face_`）时随新板刷新，指向其它文件（用户手动钉死）才保留，日志区分"自动脸锁 / 保留手动脸锁"。
  - **8 个表情出成 8 张一样的平静脸**：`EXPR_DENOISE=0.68` 在 Qwen（cfg=1 蒸馏）下几乎等于不生效。提到 **0.82** 后皱眉/惊讶张口/愤怒咬紧/悲伤垂眼/思考侧目/疲惫明显区分，脸型仍守 init。
  - **首帧与资产"完全不是一个脸"的代码级根因**：`shot_service._char_bits()` 原来 `str(slots.get(key)).split(",")[0]`——**每个槽位只取第一个逗号前的片段**，于是 face 只剩 "round youthful face"、hair 只剩 "black hair"，模型根本不知道长相，只能出"通用美漫帅哥"。改为取前 3 段 / 最多 12 词；脸参考提示语补 "take ONLY the identity from the reference, ignore its background, its framing and its crop"；`NEGATIVE` 追加 `gibberish letters, printed words, typography, logo, badge text, signage`。改完单镜验证方向正确后清空 27 镜首帧整体重跑，**27/27 `first_ready`**。
  - **实测耗时（8G 显存 + 本机）**：角色板 5~6 分钟/个、场景板 5~6 分钟、道具板 6~7 分钟、拆解 3~5 分钟（27 镜）、写剧本 ~1 分钟、大纲 ~30 秒、Qwen 首帧 32~48 秒/镜（27 镜约 22 分钟）。
  - **H3 视频：768×1344 跑不完，降到 544×960 后 2 分钟出片（本轮最大的性能问题）**：按 H3 训练分辨率（长边 1344 ≈ 1MP）出第一条视频，8G 显存上 32B 文本编码器 + int8 主模型持续换页，**70 分钟仍停在"采样 2/4"**，期间 `/interrupt` 两次均无效，最后只能杀掉 ComfyUI 进程。新增 `models.h3_long_side`（默认 **960**，即约 0.5MP，16G 以上可调回 1344）后同一条 3 秒镜头 **2 分 02 秒**出片（544×960 / 24fps / 73 帧 / 带 AAC 音轨 / 1.15MB）。结论：8G 卡上 H3 的瓶颈是像素预算而不是步数（turbo 只有 4 步），先把长边砍到 960 再谈"要不要加步数"。
  - **ws 掉线后无进度看门狗彻底失效（隐患，会永久占卡）**：`_stall_exceeded()` 只在 `ws_alive=True` 时判 hang，理由是"ws 断开靠轮询失败兜底"——但 ComfyUI 进程活着，轮询一直 200、永不失败，于是长采样一旦 ws 掉线，任务就无限等下去（上面那条 70 分钟的现场就是它）。现在按"有没有过事件"分层：**曾经收到过进度事件**（`_beat["ever"]`）→ 不管 ws 现在是否还连着，停满 `models.video_stall_minutes`（默认 45）即判定卡死、主动 interrupt 并报错可重试；**一条事件都没收到过** → 不按 stall 判死，改用 `max(120, stall×3)` 分钟的墙钟上限兜底，避免老版本 ComfyUI 没有 ws 时把健康任务误杀。
  - **成片导出被 0 字节转场文件炸掉（两个 bug 叠在一起）**：`export-final` 报 `ffmpeg 拼接失败 rc=3199971767 … transition_fade_fadeblack_s10_s11.mp4: moov atom not found`。查下去是两件事：① `_make_fade_seg()` 抽了 A 的末帧、也抽了 B 的首帧，但**没有统一尺寸**——A 是旧档 480×832、B 是项目画幅 544×960，`concat` 直接报 "Input link parameters do not match"，ffmpeg 已建好输出文件却一个包都没写，留下 **0 字节 mp4**；② 幂等判断只写了 `if out.exists(): return out`，于是这个 0 字节坏文件被当成"已生成"反复复用。修法三处：转场两路统一 `scale+pad` 到 A 的尺寸（偶数对齐）、转场幂等改为"存在且 >1KB"否则删掉重做、拼接前对所有段做一次空文件体检（镜头视频只认 `is_file() and size>1024`，坏段剔除并进 `skipped`）。修完同一集导出 **83.9 秒完成**（544×960 / 24fps / 17.8MB / 含 4 条字幕与 2 处淡出转场）。
  - **批量视频新增 `with_end_frame` 开关**：`POST /episodes/{eid}/batch-videos` 现在可以只出单帧 i2v（`with_end_frame=false`），不补尾帧。8G 卡实测 H3 双帧约 5 分钟/条、单帧约 2 分钟/条，27 镜整集差一小时；3 秒短镜单帧已经够稳。默认仍为 `true`，保持旧行为。
  - **本轮 27 镜视频总账**：尾部三条（duration 4/5/4 秒 → 97/121/97 帧）明显更慢，单条约 8~10 分钟；其余 3 秒镜 2~2.5 分钟。全部 **27/27 `video_ready`**，批量任务报"成功 18，失败 0"（另 9 条在上一轮已生成、幂等跳过）。


- **资产全面标准化 + ep1 分镜重建 + 首帧参考链路（#154，2026-12-07）**：用户指出"除了陈默的资产外，其他资产并没有按照新的标准生成设计图，需要修复下，分镜需要重新建立"。这轮把"资产达标 → 进分镜 → 分镜重建"整条链一起收口。
  **① 资产重做**：先核对分流（`asset_service.generate_asset()` 对 `role in ("scene","prop")` 且 `design_sheet` 直接转 `generate_scene_board` / `generate_prop_board`，角色走 `_character_task_params` 且 `gen_mode=auto` + slots 非空自动升 `asset_board`），确认**代码本来就对，是这三张角色从来没重跑过**。逐批重跑：场景 1（`p6_scene1_board_1996647340.png`）、道具 1~5、角色 2/3/4（乘客 / 司机 / 神秘人，各含 8 表情条与面部特写裁图）。道具板首跑出来的标题是英文 slug（`bus_ticket`），补 `cn_name()` 后为省 GPU 改用离线重拼：新增 `backend/_rebuild_prop_boards.py` 从 `assets/_parts/` 取每格最新原图 → `cn_gloss()` / `cn_name()` → `compose_prop_board()` → 覆盖 `asset_images`（含 `plain_view` 条），产出「系统名单 / 公交票 / 染血匕首 / 钢笔 / 后视镜」五张中文标题板。
  **② 三处"资产登记不完整"的补丁**：角色板保存后**自动写 `face_lock_path`**（仅当为空，避免覆盖人工指定的脸）；场景板保存后**自动同步 `scenes.anchor_path`**（仅当锚图为空 / 文件丢失 / 原锚图本身是 board 产物）；`compose_prop_board` 改为返回 `(board_path, main_plain_path)`，额外登记一张**主视纯净单图**（meta `plain_view/prop_main/from_board`），`_prop_anchor` 优先用它、整张板只兜底——原来直接把三视拼版当参考，分镜里会看到"三个笔头"。
  **③ 道具口径**：新增 `_finalize_props()`，按**全片**引用次数拍板（≥2 次晋升核心候选，只出现 1 次的从 `shot.props` 里彻底剔除）；`_promote_unknown(..., shared_counts=)` 改为只累计不拍板。重拆后 ep1 的 props 只剩库内 5 个，`bus_seats / handrails / wet_glove / walkie_talkie / black_car` 等幽灵道具全部消失。
  **④ 分镜重建**：`POST /api/episodes/1/breakdown` 重拆为 **13 镜**，清空全部首尾帧与视频引用后批量重跑首帧，13/13 `done`、0 failed。
  **⑤ 首帧引擎四处修复**（都是这一轮真跑出来的）：**多人镜一律走 Qwen**（原来还有一道"只放行全景/远景/中景"的白名单，于是"双人近景"被挡回 SDXL 双 IPA，崩成胶囊人偶 + 过曝，`p6_s3_first_00018`）；**物件特写先瘦身再加紧构图**（只加 `extreme close-up` 完全无效，把人物/下装/环境大词整串删掉才出对，见 README 踩坑 30）；**脸部特写补紧构图**（`p6_s2_first_00007` 的"瞳孔放大·特写"被画成"整条车厢 + 坐着刷平板的全身"）；**首帧接入资产脸锁参考图**（`TextEncodeQwenImage21.images`，resolution=0；多人镜与物件特写镜不传，见踩坑 31）。
  **⑥ 画面零伪字**：首帧负面统一追加 `text, letters, words, numbers, subtitles, ui labels, watermark, gibberish writing, logo`，平板上那屏绿色伪英文基本消失。
  **实测数据**：Qwen 2.1 int8 832×1216 / 25 步 ≈ **32~48s/镜**（13 镜约 9 分钟）；角色板 6~8 分钟/个、场景板约 6 分钟、道具板 6~7 分钟；离线重拼道具板 5 个共 <10 秒（不烧 GPU）。
  **同脸精度的边界（已验证，别重复试）**：① `qwen_image_2.1` 的参考图是**弱条件**，喂了脸锁图之后构图、发型、服装、配色都跟资产一致，但五官（眼型/脸型）仍会被底模先验拉向"标准少年脸"；② 换了 `qwen_image_edit_2511_fp8` + `TextEncodeQwenImageEditPlus`（必须配 `qwen_2.5_vl_7b_fp8_scaled` 文本编码器，配 `qwen3vl_8b` 会报 `expected input with shape [*3584], but got [1,83,4096]`）后构图与表情 100% 听话（惊恐张嘴、雨窗特写一次到位），但**单张 327s**，且眼型同样偏大偏圆——性价比不足以进生产；③ 真正的严格同脸需要换更强的身份保持模型（如带 ID 注入的编辑模型）或做人脸后处理替换，属独立立项。：用户要求“更精细”。先确认 SAM3D 原始手是开口薄壳（35,705 面主连通块 + 421 个 <5 面碎片），局部平滑/程序椭球手/BFS 裁手都会留下断腕或悬浮，已全部回退。**最终方案改走离线体素重建 + 实体手融合**：`backend/_sculpt_hand_body.py` 在 Blender 里按 `|x|>0.155、0.72<z<0.96` 切掉两只原始低模手，`fill_holes` 把腕口和素体开孔封成闭合体，再用掌/腕/拇指三颗椭球拼出握拳手，整体 3.2mm 体素 Remesh 融合成一个实体，最后 Smooth×2 + Decimate 到 8 万四边面。`garment_layers.build_layers()` 新增同目录 `*_preposed.glb` 自动优先加载（本项目为 `p5_c4_body_84308__preposed.glb`），命中后跳过运行时 `_pose_arms/_pose_feet`，避免平移把已融合的腕部拉裂；围裙裙身中段收窄约 2cm（rx 0.205/0.208/0.218），让拳头露到裙外。**实测**：任务 **#509 `done`**、asset **121**，**183,602 面 / 91,821 顶点 / 3.1MB / 15 层**，除 `body_skin` 外 14 层仍 `watertight=True`；UI 层数/面数条正确，`0 pageerror / 0 个 ≥400`，实拍更新 `38_layered_viewer_front.png`、`39_layered_viewer_layers.png`。**局限**：手是“实体握拳 + 拇指”，不是五根独立手指——3.2mm 体素能保住手掌/拇指体积，但指缝和指节还达不到解剖级；要真正五指需要换 SMPL-X/MakeHuman 一类带手指拓扑的人体源，而不是继续在 SAM3D 的 3.6 万面壳体上修。
- **分层白模精修（#129，2026-12-02）**：用户要求“更精细”。先确认 SAM3D 原始手是开口薄壳（35,705 面主连通块 + 421 个 <5 面碎片），局部平滑/程序椭球手/BFS 裁手都会留下断腕或悬浮，已全部回退。**最终方案改走离线体素重建 + 实体手融合**：`backend/_sculpt_hand_body.py` 在 Blender 里按 `|x|>0.155、0.72<z<0.96` 切掉两只原始低模手，`fill_holes` 把腕口和素体开孔封成闭合体，再用掌/腕/拇指三颗椭球拼出握拳手，整体 3.2mm 体素 Remesh 融合成一个实体，最后 Smooth×2 + Decimate 到 8 万四边面。`garment_layers.build_layers()` 新增同目录 `*_preposed.glb` 自动优先加载（本项目为 `p5_c4_body_84308__preposed.glb`），命中后跳过运行时 `_pose_arms/_pose_feet`，避免平移把已融合的腕部拉裂；围裙裙身中段收窄约 2cm（rx 0.205/0.208/0.218），让拳头露到裙外。**实测**：任务 **#509 `done`**、asset **121**，**183,602 面 / 91,821 顶点 / 3.1MB / 15 层**，除 `body_skin` 外 14 层仍 `watertight=True`；UI 层数/面数条正确，`0 pageerror / 0 个 ≥400`，实拍更新 `38_layered_viewer_front.png`、`39_layered_viewer_layers.png`。**局限**：手是“实体握拳 + 拇指”，不是五根独立手指——3.2mm 体素能保住手掌/拇指体积，但指缝和指节还达不到解剖级；要真正五指需要换 SMPL-X/MakeHuman 一类带手指拓扑的人体源，而不是继续在 SAM3D 的 3.6 万面壳体上修。
- **换人体源：MakeHuman CC0 底模（#130，2026-12-04）**：#129 的局限是“SAM3D 壳体上没有手指拓扑”，本轮直接换源。`backend/data/sources/makehuman_base.obj`（MakeHuman hm08 basemesh，CC0，1.75MB，文件头带许可声明）从 `https://fastly.jsdelivr.net/gh/makehumancommunity/makehuman@master/makehuman/data/3dobjs/base.obj` 取回（`huggingface.co` 超时、`github.com` clone 403，jsDelivr 镜像可用；SMPL-X 需注册权重、本机无模型文件，本轮不走）。只取 `g body` 一个组（其余 helper-tights/-hair/-genital/-skirt/-eye 与约 420 个 `g joint-*` 立方体全丢），面是 `f v/vt` 四边面、Y 朝上 +Z 朝前、单位分米。**摆臂**：初版用“肩-肘-手折线最短距离 + 弧长”权重，`joint-*-hand` 标记在身前 1.76 单位，只命中 581 顶点，渲染成腋下到手掌一张“融化的帘幕”；改为从网格自身取下端顶点做 肩→手 向量 + 罗德里格斯旋转，权重用 `w = smoothstep((t-a·L)/((b-a)·L)) × smoothstep((m2·gp-gd)/((m2-m1)·gp))`（手臂 a=0.10/b=0.26/m1=0.86/m2=1.02，腿 a=0.06/b=0.20）——轴向斜坡保证腕/掌/指整圈满权重，测地遮罩只负责切掉躯干，纯测地衰减会把腕口拧成锯齿；过渡带 166 个顶点再做 3 次拉普拉斯松弛。**并腿**：绕髋内收 4.9°（踝 x 从 ±22cm 收到 3°）。**女性化**：按高度做 X 缩放（肩 -8.5% / 腰 -4.5% / 胯 +7%），必须乘 `torso_only = 1 - smoothstep((|x|-0.115)/0.045)` 遮蔽，否则手会被剪出 177 个折痕顶点。**细分**：闭合流形上一级 Loop 细分（26,756 → 107,024 面），细分后必须 `fix_normals()` 且**不能**再 `merge_vertices()`，否则共享顶点被焊出法线断裂、渲染成斜条纹。**衣层重算**：衬衫 16 级截面 / 领口 / 短袖 / 口袋 / 围裙腰头 / 裙身 8 级 / 蝴蝶结 `zfront` 全按新素体实测截面 + 8~12mm 余量重写（旧参数下身体肩头戳出短袖、衬衫前后过深、围裙腰 0.20 悬空）；裙身中段放宽到 rx 0.198~0.234，否则大腿在该高度会从裙侧戳出来；`_hair_cap` 改为按 `_head_metrics()` 实测头型自动贴合，开脸窗改成按方位角切（`arctan2(|x-cx|, z-cz) < 0.95`）。**实测**：任务 **#511 `done`**、asset **123** → `p5_c4_layered_69291_.glb`，**150,204 面 / 75,124 顶点 / 2.6MB / 15 层**，素体 107,024 面 `watertight=True`（五指 + 脚趾齐全），除 `body_skin` 外 14 层 `watertight=True`；UI `0 pageerror / 0 个 ≥400`，实拍更新 `38_layered_viewer_front.png`、`39_layered_viewer_layers.png`。**排错备忘**：Blender Workbench 的 `show_cavity` 在 10 万面细网格上会渲染出斜向条纹，`render_layers.py` 已关掉 cavity —— 那是渲染假象，不是几何问题。
- **分层白模链路缺陷排查与修复（#131，2026-12-05）**：用户要求“检查程序bug，并修复”。静态巡检 `python -m compileall -q app` 无输出、`pyflakes` 只剩 unused-import 级告警（无未定义名），真正的缺陷靠逐段读代码 + 渲染对照定位，共修 6 处：① **缓存失效**：`build_layers()` 原来“`*_preposed.glb` 存在即优先”，素体重建后旧精修件会静默盖住新素体；抽成 `_pick_body()`，按 `mtime` 判新旧（旧于原素体则回退 raw）+ `DRAMA_BODY_PREPOSED=0` 强制关闭，并把来源写进 `stats["body_source"]`，四个分支（过期/新鲜/关闭/不存在）均实测通过。② **脸被磨平**：`_smooth_face()` 的窗口 `y 1.440~1.700 & z>0.120 & |x|<0.095` 是按 SAM3D 头写死的，MakeHuman 细分后的脸正好落在同一区间，3 次 λ=0.55 拉普拉斯把鼻梁/唇线糊掉；现在只对 raw 素体平滑，精修素体跳过（对照图 `docs/screenshots/41_face_smooth_fix.png`）。③ **元信息撒谎**：`meta["topology"]` 与 `prompt` 硬编码 “SAM3D Body”，换源后仍在对外宣称 SAM3D；改为按 `body_source` 输出（精修素体 → “精修素体（离线摆姿/细分）+ 程序化衣层”）并附 `body_source` 字段。④ **除零**：`_mh_build_body.pose()/rodrigues()` 在 `u≈v` 时 `np.cross` 模长为 0，归一化出 NaN 并静默污染整张网格；加零向量/零角守位，退化时返回单位阵或直接跳过并打印。⑤ **发缘梳齿**：`_hair_cap()` 逐面裁窗，边界顶点落在三角形中间，封边条带呈“梳齿”；新增 `_snap_hair_boundary()`，把边界顶点在单位球上投影到窗框曲线（方位角 × 高度矩形），并把脸窗下缘与下颌裁切统一到 `-0.80ry` 消除前颈残留细条。⑥ **假告警**：`stats["layers"][].watertight` 对 `body_skin` 写死 `None`，用 `not l["watertight"]` 过滤会误报“素体未闭合”；改为每层报真实布尔值。**实测**：任务 **#513 `done`** → asset **125**（`p5_c4_layered_13140_.glb`），**150,204 面 / 75,124 顶点 / 2.6MB / 15 层**，15 层全部 `watertight=True`；UI 标题栏正确，`0 pageerror / 0 个 ≥400`，`38/39` 截图已用新版覆盖。**死路备忘**：`_hair_cap` 吸附后不能再用 `Trimesh(process=True)` —— 相邻边界点会被按容差焊在一起，焊出多重边（`is_watertight=False`），必须 `process=False`。
- **分层白模链路第二轮修复（#132，2026-12-05）**：接着 #131 继续巡检，这轮抓到 5 个更要紧的：① **删除资产版本不删文件**（`DELETE /asset-images/{id}`）：先 `db.delete(img); db.commit()` 再读 `img.file_path`，此时实例已过期，读属性抛 `ObjectDeletedError`，被外层 `except: pass` 吞掉 —— 记录删了、文件永久留在磁盘。改为提交前缓存路径，且先查同路径是否还有别的记录引用（多版本共用一文件时不误删），失败打印告警。实测：造两条同路径记录，删第一条文件保留、删第二条文件消失。② **建网格把事件循环堵死**：`build_layers()` 是纯 CPU（约 10 秒），原来在 `async def` 里直接调用，10 秒内 SSE 进度、其它接口、前端轮询全部停摆；改 `await asyncio.to_thread(build_layers, ...)`。实测同一个「重算」按钮：修复前点完要等任务跑完（约 10 秒）才看到任何反馈，修复后 2 秒内就弹出「已入队 #515」而任务仍在 running。③ **已有白模没有重算入口**：角色卡上已有 `layered_mesh_id` 时按钮只开视口，换了生成逻辑也没法刷新，只能删历史版本。视口工具栏加「↻ 重算」，直接 POST 并回显任务号（含 dedup 提示）。④ **素体降级静默发生**：同目录 `*_preposed.glb` 缺失或过期时，分层白模会静默退化成 SAM3D 开口壳（手没有手指）。现在 `meta["warning"]` 写明降级原因与恢复办法，接口透出 `warning`，视口顶部显示黄色提示条。⑤ **素体文件丢失直接报错**：记录在、文件被删（清盘/迁移）时原来抛「人体素体缺失」，现在先检测并自动重跑一次素体。另外 `_tube()` 入口加 `list(levels)`（签名收 Iterable，内部既要 `len()` 又多次遍历，传生成器会炸）。**实测**：任务 **#515 `done`** → asset **127**（`p5_c4_layered_15256_.glb`，150,204 面 / 75,124 顶点 / 2.6MB / 15 层，`body_source=preposed`、`warning=""`），UI `0 pageerror / 0 个 ≥400`，`compileall` 通过。
- **发壳下颌台阶 + 死代码清理（#133，2026-12-05）**：用户指出“下颌处发壳与衣领相接还有一小段台阶（藏在领口里）”，并要求清掉 `garment_layers.py` 里 `_region_shell` / `_torus` / `_outline_prism` / `_front_patch` 约 150 行死代码。① **台阶真身**：不是衣领遮挡的错觉，单独渲染发壳也有一圈齿。`_hair_cap()` 原来是“椭球 + 下颌以下逐面裁断 + 两层壳 + 封边条带”，裁断边界落在三角形中间，一圈高低差 3~5mm；同时封边条带沿椭球法线内收，内侧点比外侧高 6~7mm 斜挂在脸上，正面就是一排锯齿。② **两次试错（已否决）**：把裁切压低到 `-0.94ry`（缩进领口）确实遮住了齿，但发壳变成包住脖子的“头盔”，下颌下方露出一条厚黑带——用户看的是正视图，遮挡不是解法。③ **正解：取消下颌裁断**，整壳一路收到脖子以下（椭球在 `y≈-0.85ry` 处半径已小于颈围 56mm，自然被脖子挡住），只在正面挖脸窗（`win_lo=0.93` 的下缘也已缩进颈内）；发壳因此是完整闭合椭球，脖颈以上是连续曲面，那条接缝在几何上不存在。封边条带改沿水平方向内收（内外同高），避免斜面。④ **发缘锯齿**：新增 `_smooth_hair_boundary()`，沿边界环做 16 次 λ=0.55 拉普拉斯平均并归一回单位球，抹掉逐面裁切的高低跳（旧的 `_snap_hair_boundary()` 投影到矩形窗框反而在拐角甩出更长的齿，已删除）。⑤ **死代码清理**：删 `_region_shell()`（58 行）、`_torus()`（19 行）、`_outline_prism()`（20 行）、`_front_patch()`（17 行）、`_snap_hair_boundary()`（34 行），文件 742 → 572 行；`_grid_patch()` 被 `build_layers` 直接使用，保留。**实测**：`pyflakes` 对 `garment_layers.py` 无告警、`compileall` 通过；任务 **#517 `done`** → asset **129**（`p5_c4_layered_94529_.glb`，**152,836 面 / 76,442 顶点 / 2.6MB / 15 层，15 层 watertight=True**）；UI 视口 `0 pageerror / 0 个 ≥400`。对照图 `docs/screenshots/42_jaw_step_fix.png`（左 asset128 锯齿 + 两处漏底灰洞，右 asset129 干净）。
- **全程序缺陷巡检：排队任务被看门狗误杀（#134，2026-12-05）**：用户要求“检查整个程序并修复bug”。这轮先做静态与数据层体检（`compileall` 无输出；`pyflakes app` 35 条全是 unused 级、无未定义名；AST 扫 async 内阻塞调用只剩 `shot_service.py` 的 `trimesh.load`，已在线程里；sqlite 与 ORM 表结构零漂移；126 条 `asset_images`、全部镜头 `first_frame_path/end_frame_path/video_path` 缺失文件 0；62 个无参 GET + 62 个坏参数 GET（`abc` / `999999`）零 5xx），然后逐段读流水线代码，修了 7 处：① **排队任务被 90 分钟看门狗误杀（最要紧）**：`run_task()` 抢 `_heavy_lock` **之前**就把状态写成 `running`，而心跳 `_ticks` 只在 `_set/update_progress` 时刷新——一条排在长任务后面的短任务（现场 #519 `white_model` 排在 #518 28 镜重链后面，重链 1–2 小时）全程零进度，90 分钟后被 `watchdog()` 判“假运行”标 `interrupted` 并 `cancel_running()`。现在等锁的任务登记进 `_waiting`，watchdog 见到直接刷新心跳跳过；派发时若锁被占，stage 明写“排队中：等待 GPU 空闲”，不再让用户对着 0% 的“推理中”以为卡死。② **interrupted 被覆写成 cancelled**：watchdog 标完 `interrupted` 紧接着 cancel 协程，`run_task` 的 `CancelledError` 分支（只放过 `paused`）把它改写成 `cancelled`——用户拿不到中断原因、也点不出「继续」。现在 `paused` / `interrupted` 两种状态都保留。③ **排队态没法暂停**：`pause_task` 原来靠 `stage == ''` 判断“还没上 GPU”，①里给排队任务写了 stage 文案后这个判断就失效，改按 `task_queue.is_waiting(tid)` 判定。④ **心跳表泄漏**：`_ticks` 任务结束后不清理，条目随任务数无限增长，且任务 id 复用后残留时间戳会干扰下一轮判定；`run_task` 加 `finally` 统一摘除 `_ticks` / `_waiting`。⑤ **前端批量条轮询泄漏**：分镜页批量操作条 `go()` 里的 3 秒 `setInterval` 没有清理，切页/切集后定时器继续跑，切几次就叠几个并发 `/tasks/:id` 轮询；改为 `useRef` 持有句柄 + 卸载时 `clearInterval` + 每次操作前先掐上一轮。⑥ **切项目看到上一个项目的资产**：资产页 `load()` 无先后保护，`data` 也不清空——快速切项目时旧请求后到会把 A 项目的角色/场景盖到 B 项目页上；加请求序号 + 切项目先 `setData(null)`，故事板/画布/成片页统一加 `key={project.id}` 强制重置。⑦ **音色源每次请求全量解析**：`voice_sources.load()` 每次 `yaml.safe_load` + DEFAULTS 深合并，1262 条音色实测 **275ms/次**（首屏 `/api/sfx` 783ms、`/api/voice-library` 224ms 都是它）；按文件 `(mtime_ns, size)` 加缓存并返回 `deepcopy`，**275ms → 4ms**，写路径 `os.replace` 落盘后戳变自动失效、调用方就地改也污染不到缓存。顺手：`task_to_dict()` 同一串 `params_json` 解析两遍改为一次（SSE 每条进度都调它）、`delete_entity()` 里每镜重建 `del_paths` 列表改为一次归一化集合、`reset_canvas` 用 `unlink(missing_ok=True)` 消除竞态 500、`index.html` 补内联 SVG favicon（没有它每次开页面都请求 `/favicon.ico` 吃一条 404，UI 冒烟那条唯一的 console error 就是它）。**验证**：新增 `backend/_queue_selftest.py`（临时 sqlite，不碰业务库）实测“排队标 running + 进 `_waiting` + watchdog 跳过 + 拿锁后正常 done + 收尾清空 `_ticks` + interrupted 不被覆写”全部通过；`backend/_ui_smoke_all.py` 六页回归 `0 pageerror / 0 个 ≥400`（favicon 404 已消失）；`compileall` 通过、`pyflakes` 对改动文件零告警。**注意**：后端改动需重启 8766 才生效，本轮巡检时 #518 重链正在跑，未重启打断它。
- **第二轮：独占任务互斥 + 断连日志降噪（#135，2026-12-05）**：重启加载 #134 之后继续巡检，又补 4 处。① **旧「继续」会和新链互撞**：`rechain_from` / `batch_transitions` 的重复发起去重只看 `running/pending`，`paused` 不算——把一条重链暂停后重新发起，就同时存在两条链，之后再「继续」旧的，两条一起改同一批镜头。去重状态补上 `paused`（3 处）。② **「继续」缺独占闸门**：发起接口有去重，但 `/tasks/{tid}/retry` 没有——几周前的旧重链晾成 `interrupted`，用户点它的「继续」，会直接把正在跑的新链冲掉。新增 `_EXCLUSIVE_TASK_TYPES`（`rechain_from` / `batch_frames` / `batch_videos` / `batch_transitions` / `full_pipeline`），retry 前按「同类型 + 同 episode」查一遍在跑/排队/暂停的同类任务，命中就 400 并报出冲突任务号。实测：造一条 `paused` 占位重链 → retry 返回 `400 该集已有同类任务 #521 在跑/排队（paused）`；删掉占位后 retry 走到引用闸门返回 `409 任务引用的集 #99 已不存在`（两条路径都不会误跑 GPU）。③ **8 分钟静默退出**：`pollTask` 循环 240×2s 到期什么都不说，长剧本/多镜拆解超时后用户以为按钮没反应；到期补一条 `任务 #N 已跑超过 8 分钟，仍在后台进行` 提示。④ **WinError 10054 刷屏**：客户端刷新/SSE 断开/ComfyUI 断连时 proactor 的 `_call_connection_lost` 抛 `ConnectionResetError`，落在 asyncio 默认异常处理器里，每次断连刷 10 行 traceback（历史 err 日志里几百条）；startup 里 `loop.set_exception_handler` 只吞 `ConnectionResetError/ConnectionAbortedError/BrokenPipeError`，其余照旧走默认处理，err 日志重启后只剩 4 行启动信息。**现场验证**：巡检期间 #518 重链在第 3 镜挂了 90 分钟，被旧看门狗杀掉并**误标成 `cancelled`**（正是 #134 修的第二个 bug，现场实证）；#519 白模 900s 超时标 `interrupted`。趁队列空闲重启 8766 加载全部修复，并把这行被误标的数据改回 `interrupted`（「继续」按钮恢复，重跑会跳过已完成镜）。重启后 `/api/sfx` 214ms → **3.7ms**、`/api/voice-presets` 278ms → **12.6ms**（缓存生效）；六页 UI 冒烟 `0 pageerror / 0 个 ≥400`。
- **分镜衔接优化 + 画布撑满（#136，2026-12-05）**：用户反馈「分镜之间的衔接太生硬，想办法优化和补足转场画面」，并指定以 `D:\迅雷下载\持械入宋11季全系列` 的 AI 短剧为参照；同时指出「无限画布可视范围太小，应该撑满窗口」。① **先量参考样本**：用 ffmpeg `select='gt(scene,0.28)'` 跑 S1E1，135s 里 **37 个切点 → 平均 3.58s/镜**（最短 0.27s 的密集快切簇、最长 14.53s 的长镜），按切点抽帧拼接触表后看清它的平滑靠什么：**每 2-4 镜换一次尺度**（全景↔大特写）、**手部/道具插入镜承担换气与视线连接**（扣扳机、缠止血带、清点枪械、GPS 屏幕、放大镜主观镜），而不是靠转场特效。② **对照诊断**：本项目 ep1 拆出 14 镜里 **10 个特写、9 个 hard_cut（69%）**、0 个插入镜、0 个定场镜，同一场 ICU 病房就是「一张脸硬切另一张脸」——`CUTTING_RULES` 里其实写了插入镜与视线匹配，但 LLM 只当建议。③ **新增 `app/services/shot_grammar.py`**（确定性、可单测）：`audit()` 体检五类病（连续同景别 / 硬切过载 / 无插入镜 / 无定场 / 节奏过平，每条带镜号与修法）；`enforce_transitions()` 按「动作接戏 → 视线匹配 → 尺度跳变 → 换场（跨时段 light_flash、尺度大跳 object_pass、其余 whip_pan）」重标 `transition_in`，并把 hard_cut 压到 55% 以内；`plan_inserts()` 给出该补的过渡件（环境空镜 / 手部道具插入镜，含中文提示词与理由，补完隔 4 镜再看）。拆解完后自动跑一遍（`breakdown_episode` 0.94 进度），结果随响应返回 `grammar`。④ **拆解 prompt 加硬配额**：`CUTTING_RULES` 增 11-13 条（尺度阶梯硬约束、每 4-6 镜一个 insert、视线即连接），`TRANSITION_GUIDE` 重写并按语义分配转场 + hard_cut ≤55% 配额，system 里注入参考样本的节奏指纹（`profile_text()`）。⑤ **补足转场画面**：`batch-transitions` 新增 `scope=all`——同场景里「尺度跳 ≥2 级且标了非硬切」的边界也补 1-2s 双帧过渡镜；`export_final` 的拼接循环原来只在场景切换处插转场段，现在**只要转场镜产物存在就插**（同场景也能软衔接）。⑥ **API 与前端**：`GET /episodes/{id}/shot-grammar`（体检 + 补镜清单 + 参考指纹）、`POST …/shot-grammar/apply`（重标并落库）；分镜页批量条新增「🪢 同场景过渡」「🔍 衔接体检」「🩹 应用转场修正」，体检结果直接把每条问题与修法列在条下面。⑦ **画布撑满**：`.main` 是块级滚动容器（`overflow-y:auto`），画布页的 `flex:1` 拿不到高度，实测画布只占窗口上半截；加 `.main:has(> .canvas-page){display:flex;flex-direction:column;overflow:hidden}`，实测 stage 从约 400px 高变成 **1316×818**（占满主区 1592×960），截图 `43_canvas_fullscreen.png`。**实测**：新增 `backend/_grammar_selftest.py` 13 项断言全绿——其中**抓到一个真 bug**：`enforce_transitions` 原来边算边写，第二轮会把自己上一轮配额填充的 `match_cut` 判回 `hard_cut` 再填一次，返回值永不幂等（状态对、每次都报“改了 N 处”）；改两阶段（先算目标值、再统一写回）后第二次调用 **0 处改动**。对 ep1 应用：硬切 **69% → 38.5%**（9 处标注更新，`transition_in` 原值备份在 `backend/data/ep1_transition_backup.json`），体检剩 4 项待补（连续 4 镜特写 / 无插入镜 / 无定场 / 节奏平 + 3 条补镜建议 s3、s7、s11）。UI 实测 `0 pageerror`，截图 `44_shot_grammar_audit.png`。**说明**：`transition_in` 是进视频提示词的，已经出过的镜头要重新生成才带新衔接词；新拆解的集会从一开始就按新规则走。
- **无限画布改造成节点式工作台（#137，2026-12-05）**：用户反馈「完全看不出图与图、图与视频的关系，也没有连线，缺提示词输入框 / 参考上传 / 角色选择」，要求按 RunningHub 的无限画布重做。**诊断**：原实现只有「一键铺满」顺带连的几条线，而且是从节点**中心**到中心画一条弧——没有端口、没有箭头、没有标签，线头还埋在卡片底下；手动加的节点是孤岛；节点本身只是缩略图，任何生成动作都得回分镜页。**改造**：① **端口 + 拖拽连线**：每个节点左右各一个圆点（资产只出不进、成片只进不出），从右圆点拖到目标节点松手即连，拖动时有虚线草稿跟随；连线改水平三次贝塞尔，带箭头 marker。② **关系标签**：按两端类型推导并画成胶囊——`锁脸参考 / 场景参考 / 道具参考`（琥珀）、`首帧驱动 / previz 驱动 / 转白模`（蓝）、`接力 / 承接 / 续接`（绿）、`关联`（灰虚线），一眼看出这条线代表什么；点标签或线即删。③ **选中聚焦**：选中一个节点，邻居与相关连线保留加粗，其余节点淡到 30%，解决"满屏卡片看不出从哪到哪"。④ **🔗 自动连线**：按镜头链（首帧→白模→视频、上一镜视频→下一镜首帧）和角色出场（角色资产→该角色出现的首帧）补齐，实测补了 11 条。⑤ **🧹 整理布局**：节点加了控件后比以前高，旧坐标会互相压住；一键按 `资产 → 首帧 → 白模 → 视频 → 成片` 分列重排（列宽 420），视图 50% 起步而不是 fit 全图（几十个节点 fit 会缩成蚂蚁）。⑥ **节点自带操作区**（RunningHub 式）：首帧节点 = 提示词 textarea（失焦 `PATCH /shots/{sid}` 写回 `image_prompt`）+「🎭 参考」+「↻ 首帧」+「🧊 白模」+「⊞ 九宫」；视频节点 = `video_prompt` textarea + 转场下拉（`transition_in`：硬切/动作接戏/甩镜/遮挡/闪光/叠化）+「▶ 生成」+「＋3s 续写」。⑦ **参考图面板**：`GET /shots/{sid}/refs` 拉出本镜实际引用的角色/场景候选，点候选即换（写 `ref_overrides`），「自动」恢复脸锁或自动择优；面板里可直接**上传**自己的图。后端新增 `POST /projects/{pid}/canvas/upload`（落成 `AssetImage(kind=canvas_ref)`，只存盘不烧 GPU），上传后选「挂给角色·X」或「挂给场景」写进 `ref_overrides`——与角色定妆照走同一条双 IPA 参考链路。**实测**：36 节点 / 26 连线 / 61 个端口；从首帧端口拖到视频节点连线计数 26→27（验证后清掉测试线）；上次传 `45_canvas_nodes.png` 得 asset 152、落盘 `data/projects/5/canvas_refs/ref_*.png`，`DELETE /asset-images/152` 后文件同步消失；`0 pageerror / 0 个 ≥400`，六页冒烟全 ok，截图 `45_canvas_nodes.png`（分列布局 + 语义连线）、`46_canvas_selected.png`（选中聚焦）、`47_canvas_refs.png`（参考面板）。**说明**：连线是**关系标注**，真正影响生成的仍是镜头卡上的 `image_prompt / video_prompt / ref_overrides`——改参考要走「🎭 参考」面板，避免随手连线误改脸参考。**依赖变更**：`python-multipart`（上传端点必需）从阿里云镜像装上，清华源当时回 `No matching distribution`。
- **提示词重复 / 题材钩子错戏 / 视频卡死无自愈（#138，2026-12-05）**：接着 #137 继续巡检，这轮从"两条重链都卡在第 10 镜"往下挖，修了 6 处。① **视频卡死只能人工取消**：`ComfyUIAdapter.run(timeout=0)` 原来是"只要 prompt 还在队列里就永远等"，H3 采样彻底不动时（#518 视频 s10、#521 s10 两次现场）ws 一条事件都不发、进程也不报错，整条链只能靠外部监控去 cancel。新增**无进度看门狗**：ws 连接正常却连续 `video.stall_minutes`（默认 45）分钟没有任何执行事件 → 主动 `interrupt` 释放显存并报错（可重试）；ws 断线时**不**判定，避免把健康任务误杀（`_stall_exceeded()` 可单测）。② **提示词里同一段镜头语言写两遍**：`{{ style_lock }}`（style_presets）与 `{{ vocab }}` 里 `cinematic_film` 的 style 组（style_vocab）是同一套词，s10 实际串里 `cinematic film still / shallow depth of field / teal-orange color grading` 各出现 2 次，另有 `same location`、`single continuous take`、`body language readable` 重复——重复 token 不加强权重，反而摊薄注意力。新增 `app/services/prompt_clean.py`（`dedupe_prompt` / `clean_video_prompt` / `clean_image_prompt`），按逗号切段做"精确重复 + 被前文包含的长段"双规则去重，短词（<12 字符）不参与子串规则以免吃掉 `fast`；接在三处：拆解组装落库、重组装落库、**运行时提交 ComfyUI 前**（旧镜头书也一并收口）。s10 实测 1844 → 1492 字符，六类重复全部清零。③ **同景别写成"从 X 推到 X"**：`_camera_motion_seg` 在 `framing_start == framing_end` 时仍写 `from medium shot ... to medium shot`，同一段景别描述出现两遍且自相矛盾；同景别改写成 `framed as {size}`，只有真的换景别才写 `from … to …`。④ **题材钩子四件套塞进一个镜头**：`GENRE_VOCAB` 的 `hooks` 原来每镜全量注入，ICU 病房的"两黑衣人进门"镜被要求同时出现"浮空系统面板 + 升级金光 + 空中背包卡片 + 倒计时全息"。新增 `hook_policy(vfx_type)`：**写实镜（vfx=none）题材层整层不注入**，特效镜只留与特效同名的那 1 条（glow→升级金光，panel→系统面板，对不上就一条不给），并按镜号轮换；存量 16 个镜头跑 `_clean_prompt_migration.py` 洗过（原值备份 `backend/data/prompt_clean_backup_*.json`）。⑤ **同一个角色被写进两次**：s10 的 `characters_json` 是 `["林越","护士","黑衣人 A","黑衣人 A"]`——重复项会让 IPA 参考图占两个槽、双人布局词把人数算错；新增 `_uniq_names()` 在拆解、重组装、落库三处收口，存量 1 镜已清。⑥ **「继续」文案与行为不符**：`rechain_from` 是从锚点镜起**重跑后续每一镜**，上一轮写进 `error` 的"已完成的镜头会跳过"是错误承诺，已改。**现场验证**：修完直接跑 `POST /api/shots/10/video` → 任务 **#522 `done`**，`vid_h3_turbo` 4 步采样全程 9 分钟、ws 进度 43.8%→71.2%→100% 连续刷新（看门狗不误杀），产物 `p4_s10_video_00001_.mp4` **4.46s / 3.08MB**，`shot.status=video_ready`；新增 `backend/_prompt_clean_selftest.py`（9 组 20 条断言全绿，含幂等与"ws 断开不判死"）与 `backend/_vid_prompt_dryrun.py`（monkeypatch `run()` 截获提交串、不烧 GPU）。**未解决（已定位，待定方向）**：s10 出的视频是一团模糊色块，原因不在视频层——它的 `image_prompt` / `end_frame_prompt` 是早期数据（只有 `"two men in black walk briskly into room, ICU 病房, medium shot"` 之类，**没有人物外观**），首帧靠 chain 继承上一镜（林越躺床）、尾帧在没有人物描述的情况下被两张 IPA 脸推成"两个女人并排"，双帧 i2v 从病床插值到双人特写只能糊掉。当前代码的 `_char_short()` 已能正确产出外观串（实测三位角色都有值），所以**把这类旧镜重新组装提示词 + 重生成首尾帧**即可恢复；本轮只清污不改写镜头内容，等确认后再动。
- **s10 视频"糊成色块"根因定位与修复（#139，2026-12-05）**：接着 #138 的"未解决"项往下挖。先按最直觉的方向试——把两人并排的 IPA 参考图、椭圆羽化参考图逐个拆掉（`_dual_ref_composite` 已删、`_face_crop_path` 去羽化并收紧裁框到 0.14–0.64 宽 / 0.02–0.64 高、缓存前缀升到 `face3_`），五人镜的 IPA 预设从"两路 `PLUS (high strength)`"改成"槽0 PLUS 0.35/end_at 0.55 + 槽1 `FACEID PLUS V2` 1.0/end_at 0.75"，跑出 12 张 A/B 首帧——**构图终于对了**（病房门口两西装男 + 护士背身），但**这些都不是"糊"的原因**。真正的三层根因：① **尾帧与首帧根本不同源**：`_gen_frame` 里 `frame_type=end` 是"另一次独立文生图"，只靠提示词里同样的外观词对齐，s10 首帧落在走廊门口（三人中景）、尾帧落在病房内（四人平视、还多了两个医生），H3 双帧 i2v 拿到这对首尾帧，要在 4 秒里把 A 形变成 B——0.3s 暗糊、1.5s 两医生叠影、3.0s 直接 fade to black，用户看到的"色块"就是这段形变。改为**尾帧以首帧为底图 img2img 续接**（`END_FRAME_DENOISE=0.42`，`_img2img` + `refine_img2img.json`，可用 `end_from_first/end_denoise` 关掉），实测同一镜尾帧从"病房 4 人"变成"门口三人，护士头微偏"——A → A′ 而不是 A → B。② **视频提示词混进别镜内容**：s10 的 `video_prompt` 里有 `continuous scene from the previous shot (doctor forces wide grin, eyes glow faintly with unnatural)`——上一镜 s9 的摘要被拼进本镜，H3 真照着演了"两个医生咧嘴笑 + 眼睛发光"（1.5s 抽帧实拍）。同一段还有 `blocking: doctor standing, nurse looking angry, door opening slowly`（blocking 是首帧构图用的静态调度，与本镜 action beats 冲突，且 doctor 根本不在 `characters_json`）。`clean_video_prompt` 新增三条剥离：**跨逗号的整段括号摘要**（必须在切段前整串清，否则只删左半边留下 `eyes glow faintly with unnatural)`）、**`blocking:` 段**（吃到下一个 `key:` 标记）、**`cinematic film still` → `cinematic shot`**（静帧词会把手持跟拍按成定格），并补正向兜底 `no cut / no scene change / no fade to black / fully lit throughout`（H3 走 BasicGuider、cfg=1 没有负面输入，淡黑只能靠正向词压）。③ **快运镜 + 静态构图把中段推飞**：第一版修完（#535）首尾帧已同源，但 1.5s/2.6s 是"两个西装男手持文件夹冲刺而来 + 红蓝霓虹整屏横拖"，护士和病房全消失——`camera: handheld follow with subtle drift to the left fast` 的 `fast` 被 H3 理解成镜头高速横移（`anamorphic lens flare` 再加一把拉丝）。新增 `_soften_camera()` 只改 `camera:` 段内的速度词（`fast/rapid/quick/whip/snap` → `steady`，动作 beats 里的 `briskly` 不动，那是角色动作），并在视频侧删 `anamorphic lens flare`。第二版（#536）拖影消失但中段变成"夜景病房"——因为提示词里还写着 `foreground:bed with monitors;midground:nurse standing;background:window showing city lights` + `urban night`，而首帧是白天走廊；再新增 `has_first_frame=True` 分支，**剥掉三层构图与时段词**（i2v 的画面已经由首帧给定，文字再描述一次只会把背景重画成另一套），只留 风格 / 氛围 / 动作 beats / 运镜。**实测**：任务 **#534/#535/#536/#537** 四轮真实生成，最终 `p4_s10_video_00005_.mp4` **3.31MB / 4.46s**，0.5s 门口护士转身惊愕 + 黑衣人进门、1.5s/2.5s 推近护士面部特写、3.5s 护士中近景 + 黑衣人后景，全程清晰、场景一致、无拖影/无黑场/无镜外角色（对照图 `docs/screenshots/51-53_s10_video_fix_*.png`，旧的糊帧 `50_s10_video_frame.png` 保留）。自测 `_prompt_clean_selftest.py` 扩到 **14 组 30 条**全绿（新增"别镜摘要/blocking/静帧词剥离"与"i2v 静态层剥离 + 运镜软化"两组，含幂等）。**残留**：① 景别仍会从中景推成特写（`breath held / eyes wide at the brink` 这类氛围词 + H3 turbo 4 步 107 帧的固有漂移），最后没能完全收回尾帧的三人构图；② 多人镜"锁脸 + 自由构图"两全在当前 SDXL+IPA 组合下做不到——`PLUS (high strength)` 锁得住脸但会把"脸占满画面"的版式一起搬过来（出贴脸特写），`FACEID PLUS V2` 能出正确多人中景但锁不住身份（对半写实插画风定妆图的人脸 embedding 质量差，weight 0.5/1.0 都换脸）；要两全得上 SDXL ControlNet（openpose/depth，本机只有 SD1.5 的 controlnet 模型，未下载）或区域提示。
- **接入 SDXL ControlNet：openpose / depth（#140，2026-12-06）**：#139 的结论里留了一句"多人镜要两全得上 SDXL ControlNet（本机只有 SD1.5 那套）"，本轮把两个权重补上。**下载**：`xinsir/controlnet-openpose-sdxl-1.0` 与 `xinsir/controlnet-depth-sdxl-1.0` 的 `diffusion_pytorch_model.safetensors`，各 2.33GB，落 `models/controlnet/` 并重命名为 `controlnet-openpose-sdxl.safetensors` / `controlnet-depth-sdxl.safetensors`；全程走 `hf-mirror.com`（未碰 huggingface.co）。文件是 **diffusers 单文件**格式（`controlnet_cond_embedding.*` / `down_blocks.*` / `controlnet_mid_block.*`，844 个张量），ComfyUI 的 `load_controlnet` 第 741 行正是按 `controlnet_cond_embedding.conv_in.weight` 判定 diffusers 分支并自动转 LDM 命名，无需转换脚本；下载完成后 `/object_info/ControlNetLoader` 立刻列出新文件。**下载器踩的两个坑**（新增 `backend/_dl_controlnet_sdxl_par.py`）：① hf-mirror 单连接只有 **0.3–0.5 MB/s**（2.5GB 要 2 小时），改 8MB 粒度分段 + 多线程并发后到 **5–8 MB/s**（openpose 补完 0.5GB 只用 1.3 分钟，depth 全量 2.5GB 用 9.6 分钟）；② 镜像 CDN 有时**无视 Range 直接回 200 全量**，若仍按 append 写，8MB 的段会膨胀到 27MB，拼接后整条链全错——`fetch_range()` 现在按响应码分流（206 才 append，200 就清空重写并跳过前 `done` 字节），并在入口删掉上轮遗留的膨胀段；③ 排错时发现上一轮被 `TaskStop` 掉的进程其实还活着（只停了 PowerShell 管道），两个残留进程持有 `.seg` 句柄导致 `PermissionError: [WinError 32]`，改用 `Get-CimInstance Win32_Process` 按命令行精确清理。**验证**：新增 `_cn_selftest.py`（只验加载）与 `_cn_selftest_e2e.py`（预处理 → ControlNet → 出图）。实测 832×468 / RealVisXL_V5 / 8G 显存：**depth 28s 跑通**，出图把 s10 首帧的三个人站位、门框、病床、走廊纵深全钉住了（只是按提示词换了服装）——这正是多人镜缺的那一层控制；**openpose 16s 跑通**，`OpenposePreprocessor` 正确提取三人上半身骨架（`body_pose_model.pth` / `hand_pose_model.pth` / `depth_anything_v2_vitl.pth` 本机已齐，无需再下），但成图会把人物推成大特写：骨架只给肢体位置、不给景别与空间，三人腿在画面外时模型会理解成"贴近镜头的半身"。**结论**：多人镜/环境一致性优先 **depth**（且本项目已有 3D 白模，白模渲染图可直接当 depth hint，比从成片反推深度更干净）；**openpose** 留给"肢体动作要精确"的镜头（打斗、开门、持械）。对照 `docs/screenshots/54_cn_depth_sdxl_smoke.png`、`55_cn_openpose_skeleton.png`、`56_cn_openpose_sdxl_smoke.png`。**未做**：`_ipa_gen` 还没接 ControlNet 通道（SDXL 双 IPA + ControlNet 需要新工作流模板与显存实测），等确认多人镜要按 depth 还是 openpose 驱动后再改。
- **ControlNet 接进生成链路（#141，2026-12-06）**：#140 备好的两个权重这轮正式接进 `_ipa_gen`，所有走 SDXL IPAdapter 的镜头（多人镜与单人镜）默认都带构图控制。**改法**：新增两个模板 `workflows/scene_ipadapter_cn.json`（单 IPA）与 `scene_ipadapter_dual_cn.json`（链式双 IPA），在原模板后追加 `LoadImage(hint) → DepthAnythingV2Preprocessor / OpenposePreprocessor → ControlNetLoader ×2 → ControlNetApplyAdvanced ×2 → KSampler`。关键点：ControlNet 是 **conditioning 层**（`ControlNetApplyAdvanced` 输出 positive/negative），不改 model 链，所以 IPA 的 model patch 照旧生效——两者能同时挂在一次采样里。`shot_service` 侧新增 `_cn_plan()`（决定开关与 hint 来源）、`_cn_hint_fit()`（把 hint 裁成出图同比例）、`_pose_preflight()`（骨架预检）、`_pose_ratio()`；`_ipa_gen` 增加 `cn=` 参数，`api.ShotGenBody` 增加 `cn_mode / cn_depth / cn_pose / cn_hint / cn_from_first`。hint 优先级：显式 `cn_hint` > 本镜上一版首帧 > 3D 白模图 > 场景锚图，**没有 hint 就不开**（凭空开等于给模型一张随机地图）。**四个实测坑**：① `DepthAnything_V2` 节点在本机版本要 `da_model`(DAMODEL) + `images` 两个输入（不是 `ckpt_name`/`image`），改用 controlnet_aux 的 `DepthAnythingV2Preprocessor`（`ckpt_name` 指向本地已有的 `depth_anything_v2_vitl.pth`）；② hint 与出图**比例不一致会毁图**——拿 16:9 首帧当 hint 去出 3:5 竖图，ControlNet 直接拉伸，三个人被纵向压扁、两张脸叠成一团；`_cn_hint_fit` 只做中心裁切不缩放，按 mtime+size+目标尺寸缓存；③ **openpose 是负资产**：单独用（strength 0.55）出图会把三人中景推成大特写（骨架只给肢体位置、不给景别），叠在 depth 后面又会引入灰色几何块伪影与描边；④ 骨架预检：hint 里没人时 `OpenposePreprocessor` 出全黑图，ControlNet 会把它当"画面里没有人"强推、直接把人物抹掉，所以先花 2–7 秒单独跑一次骨架提取，非零像素占比低于 0.25% 就只开 depth。**参数结论（A/B 实测）**：depth strength 0.55 太弱（构图被 IPA 版式抢走、回到贴脸特写）、0.65 与 0.75 都能钉住三人站位，取 **0.68 / end 0.75**；`CN_MODE_DEFAULT = "depth"`——openpose 保留为 `cn_mode=both` 的可选辅助层（strength 0.4 / end 0.45），留给"肢体位置必须精确"的动作镜。**顺手修的一个致命环境 bug**：ComfyUI-Easy-Use 的 `easy ipadapterApply` 会向 `IPAdapterAdvanced.apply_ipadapter()` 传 `weight_kolors`，而本机 `comfyui_ipadapter_plus` 是旧版没有这个参数 → `TypeError`，**所有走 IPA 的首帧生成全部 500**（与 ControlNet 无关，是环境里两个插件版本错位）。已在 `IPAdapterPlus.py:698` 给签名补 `weight_kolors=1.0`（接收并忽略，本项目不用 Kolors 底模），重启 ComfyUI 后恢复——重装/升级插件后需要重新打这个补丁。**效果**：s10（三人中景）从"两西装男背影 + 护士背身"变成"护士正面惊愕 + 医生背影 + 门口来人"，三人位次与门框/病床全部落在 hint 的位置上；s11（单人特写）质量不受影响，皮肤纹理/胡茬/眼神光都在。对照 `docs/screenshots/57_cn_depth_three_shot.png`、`58_cn_pose_closeup.png`、`59_cn_both_depth_pose.png`、`60_s10_first_cn_depth.png`、`61_s11_first_cn_depth_single.png`。**遗留**：多人镜的画面风格跟随角色资产图（半写实插画），不是 ControlNet 引入的——`tmp_ref/face_*.png` 本身就是大眼睛平涂脸，双 IPA 把它放大到全图；要根治得重做角色定妆图的画风，属资产层。
- **ControlNet 链路 bug 巡检与修复（#142，2026-12-06）**：#141 接完就上线了，这轮顺着新链路逐段核对，修 5 处（4 处是代码缺陷，1 处是资源浪费）。
  ① **`cn_depth=0` 关不掉**：`_ipa_gen` 里原来是 `float(params.get(k) or DEFAULT)`——Python 的 `0.0` 是假值，显式传 0 会被 `or` 吞掉换成默认 0.68，等于"用户想关 depth 却开得更足"。新增 `_fnum(params, key, default)`（只在 `None`/空串时回落默认），四个参数（`cn_depth / cn_pose / cn_depth_end / cn_pose_end`）全部改走它。
  ② **关掉的那一层仍在烧显存**：原来"未启用"只把 `ControlNetApplyAdvanced.strength` 压到 0，节点依旧躺在图里——ComfyUI 按 `strength=0` 照跑、两个 `ControlNetLoader` 各把 2.3GB 权重读进显存。改成**直接断连线**：模板默认 `KSampler` 就接 `@0`(depth)，只有要 openpose 时才把 `KSampler.positive/negative` 改到 `["45",0]/["45",1]`；再补一条 `pose_on and not depth_on` 时让 45 直接吃提示词 `["2",0]/["3",0]`，depth 支路整条不被依赖、不执行、不加载。
  ③ **`_cn_hint_fit` 缓存名每进程变一次**：缓存 key 用了内置 `hash()`，Python 的字符串哈希按进程随机加盐，重启后同一张 hint 会算出新名字，`tmp_ref/` 里堆一份又一份同图不同名的副本。改 `hashlib.md5(...)[:16]`，跨重启稳定。
  ④ **模板默认层错**：两个 `*_cn.json` 的 `KSampler` 原本默认接 `@1`(openpose)，而 `CN_MODE_DEFAULT="depth"`——既然 openpose 实测是负资产，默认连线改回接 `@0`(depth)，语义与代码一致。
  ⑤ **非数字参数直接 500**：`_cn_plan` 收到的 `cn_depth` 若是字符串垃圾（前端旧 localStorage / 手搓请求），`float()` 抛 `ValueError` 会让整个首帧任务失败；`_fnum` 内部 `try/except (TypeError, ValueError)` 回落默认值。
  ⑥ **负面串没走去重**：`dedupe_prompt` 之前只接了正面（#138 的 `clean_image_prompt`），负面是一路拼出来的（基础负面 + 动漫抑制 + 多人抑制 + 方言层），实测生产任务提交给 ComfyUI 的 `node3` 里 `text, watermark` 与 `anime` 各出现 **2 次**——负面同样吃 77 token 预算，重复段不加强权重只摊薄注意力。`_ipa_gen` 两个分支（单 IPA / 链式双 IPA）在写 `negative_text` 前统一 `dedupe_prompt`，**781 → 757 字符**，`anime` 与 `text, watermark` 各归 1。
  **实测三条分支全绿**（`_cn_ipa_selftest.py` 直连 `_ipa_gen`，832×464 / RealVisXL_V5 / 双 IPA）：
  - `depth`（65s）→ `/history` 里 `KSampler.positive=["42",0]`、`45.strength=0.0`，openpose 链（43/44/45）不在依赖链上；出图三人中景，位次与门框/病床按 hint 落位，画质与 #141 一致（`62_cn_depth_unlinked_fix.png`）。
  - `both`（104s）→ `KSampler.positive=["45",0]`、`45.positive=["42",0]`、depth 0.68/0.75 + pose 0.4/0.45，两层串起来生效；出图三人位次正确、这次没有 #141 那批灰色几何块伪影，但右侧男被 pose 层改穿白大褂，姿态偏僵（`63_cn_both_unlinked_fix.png`）。
  - `pose` 单独（73s）→ `KSampler.positive=["45",0]`、`45.positive=["2",0]`，depth 支路确实被跳过；但成图仍是**贴脸大特写 + 画面中央一块矩形拼版痕迹**，再次证明 openpose 单独用不可用。
  **结论**：`CN_MODE_DEFAULT` 保持 `depth`；`both` 只在"肢体位置必须精确"的动作镜手动开；`pose` 单独留作诊断档，生产不用。**生产链路复检**（重启 8766 后 `POST /api/shots/10/frame` 不传 cn 参数）：任务 #542 → #543 均 `done`，`/history` 里 `KSampler.positive=["42",0]`、`45.strength=0.0`；`comfyui.log` 显示本镜**只加载了 `controlnet-depth-sdxl`（4896MB staged），没有 openpose 的 2.3GB 读入记录**——断连线对显存是真实有效的，不只是"强度置零"。首帧 `p4_s10_first_00018_.png` 三人位次与门框/病床仍按 hint 落位（`64_s10_first_after_neg_dedupe.png`）。**画风仍是半写实插画**：动漫负面确实进了 workflow（`node3` 尾部 `anime, cartoon, cel shading…`），压不住说明画风来自两张 IPA 参考脸本身，属资产层，与本次修复无关。`py_compile` 通过。顺手把 `cnipa_v2*.png`、`cnipa_off_00001_.png` 等临时产物从 `shots/` 清掉，两张有对照价值的归档为 `docs/screenshots/62_*`、`63_*`；新增 `backend/_prod_cn_check.py`（走 HTTP + sqlite 核验生产链路，含任务轮询与前后首帧路径对比）。
- **数据库被清空后的完整恢复（#143，2026-12-06）**：继续巡检时撞上 **P0 数据事故**——活动库 `data/drama_studio.sqlite3` 里 `projects/episodes/shots/characters/scenes/props/asset_images` 全被清空，`data/projects/4`、`data/projects/5` 两个目录连同素材消失；残留的 `tasks` 全是 `project_id=NULL` 的行，特征与 `DELETE /projects/{pid}` 的级联删除完全吻合（删除发生在我跑尾帧任务的同一分钟内，判定为误触）。恢复分五步，每步都可复跑：
  ① **先冻结现场**：停后端，把损坏库复制成 `_recover_src.sqlite3` / `_emergency_1451.sqlite3`。体检发现 `freelist_count=835 / page_count=874` —— **96% 的页是空闲页，数据没被覆写**，可以抢救。
  ② **直接解析 SQLite b-tree 页**（`backend/_recover_db.py`）：自己实现 varint 解码、record 头解析、overflow 链跟随（带越界保护与 `seen` 防环），把 freelist 里的空闲页一并扫。**踩的坑**：cell pointer array 在页头 offset 8 起，第一版按 `content start` 起读只捞到 644 个 cell，改正后 **1136 个 cell、0 解析失败**。
  ③ **按列数 + 列语义归类**（`_recover_classify.py`）：`shots` 55 列唯一、`tasks` 14、`characters` 11、`props` 7 唯一；8 列的 `asset_images / episodes / scenes` 靠 `file_path` / `anchor_path` / `script_text` 指纹区分。注意 `INTEGER PRIMARY KEY` 是 rowid 别名，恢复行的第 0 列本就是 `None`，重建时用 rowid 填 `id`。
  ④ **素材从 ComfyUI output 回填**（`_restore_files.py`）：`output/drama_studio` 里还有 441 个文件 492.8MB，按 `p{项目}_s{镜}_` 前缀匹配回填 **184 个文件 212MB**（project 4: 123 镜素材 + 10 资产；project 5: 36 + 15）。
  ⑤ **建恢复库再替换**（`_restore_db.py`）：复制空库 schema 后重灌，绕开 NOT NULL 约束时对缺省列按类型补值——**这里踩了一次坑**：`DateTime` 列补成 `''` 会让 SQLAlchemy 在加载时抛 `ValueError: Invalid isoformat string: ''`，镜头列表接口直接 500；改成补 `2026-11-30 12:00:00` 后正常。原空库留在 `drama_studio.pre_restore.sqlite3` 可回退。
  **恢复完成后做的二次补全**（`_restore_fixup.py`）：恢复集里混进了已不存在项目的行（`李铁柱/王强/赵总/林越@p2`），项目 4/5 的真实角色反而丢了；素材目录里 24 个文件只有 2 条索引。逐条按证据重建——`p4_portrait1/2/3` 开图核对为**病号服青年 / 医护帽护士 / 40 多岁黑衣讨债人**，与镜头的 `characters_json`（林越、护士、黑衣人 A）顺序严格一致；`p5_portrait4` 是蓝围裙店员，与 `p5_c4_*` 白模命名一致（character 4 = 林小满）；道具按 `p4_prop2` 的 image prompt「椅子」、`p5_prop4..7` 的 milk crate / coin / receipt / glass door 定名；`asset_images` 补 16 条索引（资产页靠 `meta_json.entity_type/entity_id` 关联，必须写进 meta）；`character_appearances` 按镜头 `characters_json` 重建；指向已删目录的 `face_lock_path` 清空。
  **丢失的第 9 镜**：`shots` 里没有 idx=9，但 `p4_s9_first_00001..00004_`、`p4_s9_first_chain_00001_`、`p4_s9_video_00001_.mp4`（4.2MB）全在。剧情位置由邻居锁定——s8 的 `next_goal` 与 s10 的 `prev_summary` 都写着 "doctor forces wide grin, eyes glow faintly with unnatural light"，与首帧（护士惊骇特写 + 左侧医生半脸）一致。`_restore_s9.py` 整行复制 s8（55 列全量，避免漏填 NOT NULL）再覆盖差异字段，project 4 恢复成 **idx 1–14 完整 14 镜**。
  **顺带修的一处体验缺陷**：状态栏在没有进行中任务时会回显最近两条终态，而服务重启把任务收尸成 `interrupted` 后会一直占位——11-19 的 `rebuild_slots` 到 12-06 还挂在底部，看起来像队列卡死。`TaskBar` 改为终态只回显 **10 分钟内**结束的（`finished_at` 截到毫秒再 `Date.parse`），更早的留在「队列详情」翻，空态显示「空闲」。
  **验证**：`/api/projects` 返回 2 个项目；`/api/episodes/1/shots` **14 镜**（8 镜 video_ready + 6 镜 first_ready），首帧/视频文件存在性 13/13 全中；资产总览 project 4 = 3 角色 + 1 场景 + 3 道具 / 38 图，project 5 = 2 角色 + 2 场景 + 4 道具 / 27 图；`/api/shots/{id}/refs` 14 镜零失败（林越→`p4_portrait1`、护士→`p4_portrait2`、场景→ICU 锚图全部解析到位）；项目/剧本/资产/分镜/画布/成片七页 UI 冒烟 `0 pageerror / 0 个 ≥400`；端到端跑了一镜真实生成（任务 #428，99s `done`，`tmp_ref` 自动裁出 `face3_*.png` 锁脸），因 controlnet depth 在特写镜带出白色描线，已把该镜首帧指针回滚到原图（新图保留为历史版本）。截图 `70_restore_projects.png`…`78_storyboard_14_shots.png`。**遗留**：项目 4 的剧本正文、分镜提示词以外的画布节点、`tmp_ref` 历史缓存、`character_appearances` 的服装妆造字段都没能恢复（页被覆盖），需要时得重新拆解或重新出图；项目 5 的真实名称与描述未找回，暂用「便利店（恢复）」占位。

### #144 角色资产：设计板乱码 → 程序拼版（compose 默认） + 三视图真转身
**问题**：角色资产图上的文字说明永远是伪字（"展龘戴对""十俊水柏苞伯"）。根因是 `CHAR_SHEET_SPEC` 里写着 `small handwritten annotation labels beside every element`，等于要求扩散模型画它不会写的字；删掉这句、加 `no text` 并扩负面之后伪字反而更多（`design sheet + outfit pieces` 与"带标注设定板"语义强绑）。
**解法**：`_character_task_params` 的 `auto` 分支改走 `compose`。三次单视角出图 + PIL 拼版：左列脸特写、右侧正/侧/背三视图、128px 底栏。所有文字（`角色名 · 国家形象`、`正面/侧面/背面`、三色块）由 `_cjk_font` 渲染真字，画面内不再要求模型写字，乱码率归零。
**连带的坑**：三视图最初是假的——侧/背用正面图 img2img 续接，`denoise` 一个旋钮同时管"转身"和"守衣服"：0.5 三张一模一样，0.65 转身了但制服漂成灰 T 恤、裤子发蓝。最终 Qwen-Image 走**独立采样**（不从正面图续接），视角交给 `side profile view` / `back view` 提示词，服装靠九段式槽位文字。实测零漂移、脸型一致。
**代价**：丢掉原设计板的服装分层、表情头、材质特写、随身道具（用户已知情拍板）。

### #145 角色资产回到「设计板」形态：分格出图 + 程序拼版
**背景**：#144 用 compose（三视图）解决了乱码，但用户否决版式——「从根本上回到了三视图+特写的原图上，这不是我想要的」。设计板整体（服装分层、表情头、材质、道具）必须保留。
**改法**：新增 `board` 通道并设为 `auto` 默认。5 次单主题出图（全身立绘 / 服装平铺 / 三表情头 / 布料材质 / 随身物件）+ `_compose_board_image()` 拼成 1400×1360 竖版设计板：左列服装·材质·配色，中列立绘·面部特写，右列表情·道具。框线、中文标签、色卡、标题、国家形象全部 PIL 渲染。
**伪字根治**：提示词里不再出现 `design sheet` / `annotation` / `blank panels`，每格只描述一件具体的事，模型不会被诱导去做"带标注的设定板"。
**踩坑**：① `clothing material` 会让 Qwen 补一个穿衣的人，出成皮靴特写 → 镜头钉死布料；② 正向里写 `no eyes` / `no person` 反而把眼睛画出来，否定词只能放负面。
**工具**：`_rebuild_board.py` 可直接用最新一组分图重打版，调版式不必重新出图。
### #146 设计板收敛：三视图一次出图等分裁切 + 面部特写同源 + 道具格去伪字
**问题**：`board` 通道的七格版式齐了，但"三视图 / 面部特写"与"表情格"是两张脸——纯文生图每次采样重新掷骰子（实测 task 503：特写圆脸少年 vs 表情格浓眉长脸）。
**试过的死路**（勿重试）：
- Qwen img2img 锁脸转身：`denoise 0.55` 根本不转身、`0.45` 脸被磨成熟，与 SDXL 同病——转身幅度与守脸共用一个旋钮，没有中间档。
- 单独出"面部特写"再和三视图拼：两张脸必然不同。
**正解**：三视图**一次出图**（1216×832，画布上左正面 / 中侧脸朝左 / 右背面），同一画布内三个角度天然同脸、真转身、同服装；`_cut_turnaround()` 按三等分裁三格（两侧留 3% 余量防邻格串入）。面部特写改为从正面格裁，`_subject_bbox()` 按像素找主体再居中（人物不落在格正中，固定比例裁会一半白底一半截耳朵），LANCZOS + UnsharpMask 补回放大损失。整板作业数 5（原 8→7→5）。
**道具格伪字**：写 `corporate ID badge` 时模型一定往卡面排小字，事后加负面压不住（`text/letters` 本就在负面里），因为语义自带文字 → 正向改成 `blank unprinted card surface`，并补 `soft cast shadow / material sheen` 保住画风（第一版只写 blank 会退化成扁平图标）。实测零伪字。
**诚实标注**：表情格仍独立采样，标签从「同一张脸」改「表情参考」，不再自相矛盾。
**验证**：`p6_portrait1_board_20261209.png` + `face_20261209.png` 落库（asset 85/86），`face_lock_path` 指向它；`GET /api/shots/1/refs` 返回 `used_kind: face_lock, source: locked` → 分镜确实吃这张同源脸。重出镜头 1 首帧（任务 #507，`p6_s1_first_00012_.png`）确认五官特征（黑乱发、左眉疤、灰衬衫）承接，但**画风仍偏**——首帧走 `img_animaginexl`（SDXL 动漫），资产板走 `qwen_image`，两个底模家族本身画风不同，这是待拍板的下一项，不是锁脸失效。
**工具**：`_rebuild_board.py` 支持"只有整图、没有裁好三格"时先调 `_cut_turnaround` 现裁再拼；新增 `_save_board.py`（把拼版成品落库 + 设 face_lock，路径一律 `resolve()` 存绝对，`Path(lock).exists()` 在换 cwd 时才不会静默失效）、`_test_props.py`（单格验证道具伪字与画风）。

### #147 设计板加「8 种常用表情」+ 服装拆解格乱加件数修复
**需求**：用户要求角色设计板的表情必须是 **8 个不同的常用表情**；同时重申随身道具与表情不得出现在三视图与面部特写里。
**改法**：表情从右列窄条（3 格）改为**板底横条 8 格**，独立一格一次出 4 列 × 2 行（1216×832），程序按格切开横排，标签 `平静 / 微笑 / 皱眉 / 惊讶 / 愤怒 / 悲伤 / 思考 / 疲惫` 由 PIL 渲染。右列让位给道具 + 配色（配色从左列挪到右列）。整板改为 **1480×1250**。
**8 表情的三个坑**：
- 正向写 `hand nowhere near face` 无效（扩散模型读不懂否定），「思考」格照样伸手扶下巴 → `hands / fingers / hand on chin` 只能进负面 `BOARD_HEAD_NEG`，同时把 `pensive thoughtful` 改成 `pensive eyes glancing sideways`。
- 只写 `clothing collar visible` 时模型自加白内衬 + 深色外套领 → 用 `clip('clothing', 8)` 把槽位原文钉死在句子里。
- 只写脸/发会出成圆脸少年，与 30 岁设定不符 → 注入 `clip('identity', 5)`（`male, 30s, bus driver`）后脸转成熟。
**服装拆解格的隐藏 bug（本轮巡检发现）**：原提示词写死 `outer garment, inner shirt, trousers, belt, footwear` 这套清单，模型照着清单**编造件数**——只穿一件短袖制服的角色被补出深色外套 + 白衬衫、两条裤子、三双鞋。改法两步：① 删除固定清单，衣物完全由 `clothing` 槽位决定；② 正向点名 `exactly three items: one shirt, one pair of trousers, one pair of shoes`，并新增 `BOARD_OUTFIT_NEG` 压 `duplicate, two shirts, extra shoes, repeated items, two columns`（注意：`BOARD_OBJ_NEG` 里有 `shoes, boots, feet`，套在服装格上会把鞋压掉，所以必须独立一份负面）。实测 `p6_board_outfit_00011_.png` 一衬衫一裤一鞋、零重复零伪字。
**负面提级**：`BOARD_CLEAN_NEG / BOARD_OBJ_NEG / BOARD_HEAD_NEG / BOARD_OUTFIT_NEG` 从函数内提到模块级（约 1220 行），`_test_part.py` 复用同一份，生产与测试不再漂移。
**验证**：完整 `POST /api/regenerate`（task 508，5 次出图，约 4 分钟 `done`，asset 90/91）跑通版式；修完服装格后用 `_rebuild_board.py` 重拼 → `p6_portrait1_board_20261213.png` + `face_20261213.png` 落库（asset 92/93），`face_lock_path` 指向新脸，全部为 `resolve()` 绝对路径。
**诚实边界**：表情格是独立采样，与三视图不是同一张脸（纯文生图跨图锁不住），标签写作「表情 · 8 种常用」而非「同一张脸」；严格同脸以「面部特写」为准，它同时作为 `face_lock_path` 喂分镜 IPAdapter。
**工具**：新增 `_test_part.py <part> [seed]`，可单独重出 outfit / detail / props / heads 任意一格（提示词与负面直接 import 生产代码），产物前缀 `p6_board_<part>` 可被 `_rebuild_board.py` 直接取用。

### #148 表情格严格同脸：以面部特写为 init 的 img2img（并解决服装串味）
**需求**：用户要求「严格同脸，以面部特写为准；服装要与三视图保持一致」。#147 的 8 表情是第 5 次独立采样，纯文生图每次重新掷骰子，8 格必然不是特写那张脸（同一版面上三视图瘦长脸、表情格圆脸）。
**为什么不用 IPAdapter**：项目里 SDXL IPAdapter 链路是现成的，但它要换底模家族——资产板其余 4 格走 `img_qwen_image`，SDXL 的设定稿质感会明显掉档，等于用一个新问题换掉旧问题。
**正解：img2img，init 就是那张脸**。`_face_from_front()` 把三视图正面格上部 22% 头肩带按像素找主体、裁正方形（唯一同脸源，同时是 `face_lock_path`）；`_expr_init_grid()` 把它复制成 4 列 × 2 行 1216×832 网格当 init；`_heads_from_face()` 跑 `char_qwen_img2img.json`，`denoise 0.68`。脸型、眉线、发际线、领口衬衫全是**继承**来的，不是提示词描述出来的 —— 8 格之间同脸，与三视图/特写也同脸（`p6_portrait1_board_525596813.png`）。
**denoise 实测曲线**（同 seed、同 init，各跑一次）：
- `0.52` → 8 格表情几乎一样，只有嘴角微小偏移，全部是「微皱眉」同一个表情。
- `0.60` → 只有微笑格和轻微张口格有变化，其余仍雷同。
- `0.68` → 平静 / 微笑 / 皱眉 / 惊讶（瞪眼张口）/ 愤怒（怒眉）/ 悲伤（泪眼）/ 思考（侧目）/ 疲惫（眼皮下垂）八种全部可辨，且脸没有脱离 init。
- 结论：0.68 起表情才"活"，0.72 以上开始发型与领口漂移，所以取 0.68。
**init 的两个细节**：① 源脸只有 ~183px 见方，放大到 296×408 会糊成雾，给 init 做一次温和 UnsharpMask（radius 1.6 / percent 60）让模型看清眼缘眉线；② cover 裁切时纵向取 `(h-ch)//3` 而不是居中，保住头顶发梢和眉毛，居中会切掉额头。
**服装一致性不再靠提示词**：init 里就是三视图那件灰衬衫的领口，串味被结构消掉；`BOARD_OUTFIT_NEG`（去重件数）只管服装平铺格。此前 outfit 格硬写 `outer garment, inner shirt, belt, footwear` 会照清单编出外套 + 白衬衫 + 两条裤子 + 三双鞋，已改为「正好三件」+ 独立负面，实测一衬衫一裤一鞋。
**链路顺序调整**：`generate_portrait_board` 的 jobs 变成 4 项（turn / outfit / detail / props），heads 从 jobs 移出——必须等三视图裁出特写后才能跑，进度 0.60 单独报「设计板 5/5：表情（基于面部特写 img2img，严格同脸）」。SDXL 家族没有对应 Qwen img2img 模板，保留一条纯文生图回退分支（并在注释里标明它会掉同脸保证）。
**验证**：完整 `POST /api/regenerate`（task 509，约 4.5 分钟 `done`）→ `p6_portrait1_board_525596813.png` + `face_525596813.png` 落库（asset 96/97），`face_lock_path` 指向新特写；`GET /api/shots/1/refs` 返回 `used_path=.../p6_portrait1_face_525596813.png, used_kind=face_lock, source=locked`，分镜吃的是同一张脸。
**工具**：新增 `_test_expr.py [denoise] [front图]`，可单独跑"裁脸 → 拼 init → img2img"整条表情链，产物前缀 `p6_board_heads` 能被 `_rebuild_board.py` 直接取用。

- **竖屏首帧被画成"上下三格"：三层真因 + 首帧改回纯文生图（#149，2026-12-07）**：用户反馈折中方案（中近景/特写切 `img_qwen_image`、全景/多人留 SDXL）改完后，s5 转头特写仍然出上下三格分镜条。**先纠正一个误判**：前三次判断都以为这是 Qwen 的退化，实际查任务表 `tasks.model_key` 才发现 512~516 **全部落在 `img_animaginexl`**——分流判定用「中文角色名 in 英文提示词」永远 False，折中方案从未生效；三格在 Qwen 与 SDXL 两个家族都会出现，所以不是底模的问题。
  - **证据链**：① `_diag_qwen.py` 短提示词在 768×1344 正常（`qdiag_768x1344`），在 480×832 分格 → 曾据此把 `_qwen_hires` 长边提到 1344（约 1MP），无效；② 新增 `_diag_prompt.py A|B|C|D|E` 做单变量对照（同尺寸 784×1344，A 完整生产提示词 / B 去外形锚词 / C 去风格词 / D 只剩核心句 / E 同步 `TextEncode.resolution`），**A 也正常** → 嫌疑从提示词转向 init 链。
  - **诱因 1（风格词）**：`_vocab_positive` 一直用默认三件套 `style/atmosphere/fx`，`anime_2d` 的 `fx` 含 `speed lines on fast motion`，于是零动作的转头特写也被要求画速度线；竖长画幅 + 速度线 → 模型输出漫画分镜页。新增 `_vocab_kinds(shot)`：只有真有动作镜（`_action_level`）或有特效（`_vfx_tokens`）才给 `fx`，`_vocab_positive` 新增 `preset_kinds` 参数，3 处调用（首帧/尾帧/重组装）全部按镜传入。
  - **诱因 2（重复注入）**：判重只比"第一段整体子串"，词库 `modern TV anime style` vs 模板 `modern TV anime` 差一个 `style` 就判成未注入，整串再追加一次（同句里 `3-tone cel shading` 出现两遍）。新增 `_vocab_already_in()`（按词覆盖率 ≥0.6 判重）与 `_append_vocab_unique()`（逐段去重追加）。
  - **主因（init 继承）**：`_qwen_frame` 原来无条件做"上一镜帧 → 本镜上一版"两级回退，首帧几乎从不走纯文生图；第一版成三格后，后面每版都拿上一版三格当 init（denoise 0.5），构图被锁死——`p6_s5_first_00007/00008/00009` 三版几乎逐像素一致。改为**首帧默认纯文生图**，只有 `params.keep_composition` / `params.chain_from_prev` 显式开启才用 init。曾尝试用 `_is_panel_strip()` 自动识别分格图再拒，实测边框是深灰不是纯黑，阈值网格下正常图反而被误判（`qdiagp_D` 判 True、三格图判 False），已删除该方案。另把承接短语从 `continuous scene from the previous shot` 改为 `same location as the previous shot`——`continuous` 在 Qwen 里有"连续多帧"歧义。
  - **分流判定修正**：`_qwen_frame_ok` 原来要求"提示词里确实有这张脸"，中文名永远不命中。中途用 `head` 做特征词又被 s1 的 `overhead bulb` 误伤（`overhead` 含 `head`），改词边界后仍被服装槽位的 `shoulders` 命中。最终收紧为两个硬条件：**单人 + 中景/近景/特写**——因为首帧已是纯文生图，不再有"被脸锁 init 顶成大头照"的风险，而 s1 的 SDXL 版实测更差（`p6_s1_first_00017`：手部畸形、白衬衫跑装、画面脏）。手部特写构图偏差改由 `_qwen_frame` 补 `extreme close-up on the hand, hand fills most of the frame`。
  - **实测**（重启 8766 后连跑三镜）：s5 → `p6_s5_first_00011_.png`（task 528，`img_qwen_image`，单幅竖构图、公交内饰、转头侧脸）；s1 → `p6_s1_first_00018_.png`（task 527，手握笔特写、脸在上方、装束一致）；s2 → `p6_s2_first_00005_.png`（task 523，中景、碎玻璃、同脸）。三镜同画风、无分格、无边框。README 新增踩坑第 19、20 条。

- **多人镜整改：站位解析 + 程序化深度 previz + 分流改 Qwen（#150，2026-12-07）**：按用户指定，参考 bbs.monster T8 的《Qwen Image 2.1 多人控制：站位、深度引导与 3D 重建》与项目已有的白模 previz 结合，根治"全景双人镜崩成米色底大头立绘"。**先说结论**：T8 的第三步（triposplat 从原图重建真 3D 调机位）本项目没有对应能力，用**程序化站位深度图**替代它的结构作用；而真正让画面出对的一步，是**多人镜改走 Qwen**。① **新增 `backend/app/services/blocking_layout.py`**：`parse_blocking()` 把 `Shot.blocking` 解析成每人一个归一化人体框（方位/纵深/景别词表 + 缺项时均匀铺开 + 同层防重叠 + 未写方位者抢占最空位置）；`build_depth_map()` 画灰度深度图（近亮远暗、胶囊体块 + 接触阴影 + 高斯糊），支持 `bg_image=` 把场景主视图压成灰阶当底图；`blocking_tokens()` 输出**一句连贯英文**而非逗号碎片。② **别名自动学习**：角色表无英文名列（`description` 全是"需补全槽位"、`base_prompt` 是设计板提示词），`learn_aliases()` 从同项目单角色镜反推英文指代——实测学出 `陈默 → chen mo`，`modern tv / tv anime` 这类跨角色公共词按"2 倍领先"规则丢弃；未学到别名时用 `person N` 占位，避免中文名进英文提示词变噪声。③ **修的 6 个 bug**：`ImageDraw` 绑在被 `Image.composite` 丢弃的旧图上（深度图里**没有人**，这是最深的一层）；多人空间词追加在末尾被 77 token 截掉（改插第一段画风之后）；`_cn_plan` 里"本镜上一版首帧"抢先占住 hint，把崩坏构图原地锁死（站位图提到它之前）；`depth_end` 键重复定义后值被覆盖；`if not multi` 追加 `multiple people` 负面会压掉第二个人（加 `wide_multi` 豁免）；`_char_look_brief` 返回括号串被底模当注释忽略（改自然短语并限 6 词）。④ **分流策略变更**：`_qwen_frame_ok()` 原来硬性"单人"，现将多人镜（全景/远景/中景）也交给 Qwen；依据是实测 9 版 SDXL 全崩（`p6_s3_first_00007`~`00015`：大头 / 两团色块 / 人偶 / 座椅状物），而 Qwen 一次出对。⑤ **验证**：先写 `_probe_multi.py` 做**单句提示词探针**（绕开组装链路直接跑 Qwen T2I），确认"这个场景底模能画"之后才改组装；修完整链重跑——s3 → `p6_s3_first_00017_.png`（task 541，车窗纵深、陈默右前近机位灰衬衫、乘客左后黑西装）、s13 → `p6_s13_first_00001_.png`（task 542，雨中车灯 + 陈默左 / 神秘人右深色破风衣），两镜均为真全景、画风与角色板同族。⑥ **遗留**：多人镜不再锁脸（全景里人脸只有几十像素，锁脸本就无收益），若某镜必须同脸可用 `frame_engine=sdxl` 手动切回 SDXL + 双路 IPA + 站位 depth；`frame_engine=qwen` 与 `cn_mode` 的交互、以及 `_probe_multi.py` 作为常备探针保留。

- **场景/道具设计图改程序拼版：模型只画格，文字全交给 PIL（#151，2026-12-07）**：用户要求"场景设计图和道具设计图也仿照角色设计图，把文字部分完全托给代码渲染拼接"。**根因**：`SCENE_DESIGN_SPEC` / `PROP_DESIGN_SPEC` 把 `handwritten annotation labels + dimension lines + color swatches` 写进正向提示词，等于逼底模在画面上排中文标注——事后在负面加 `text/letters` 永远压不住。**做法**：新增 `backend/app/services/design_board.py`，模型按格出单主题画面，框线/标签/信息栏/色卡全部 PIL 画。① **拆格**：场景 4 格（main 建立镜头 / angle2 反向机位 / plan 顶视线稿 / detail 材质微距），立体道具 3 格（hero 主视 / ortho 正侧顶 / detail 材质），扁平纸面道具 3 格（hero 俯视平铺 / ortho 正反两面 / detail 纸纹墨迹，沿用 `is_flat_prop` 判定）。② **负面按格分级**：`NO_LAYOUT_NEG` 只压版式标配（annotation / arrows / dimension lines / swatches / design sheet / panels），`NO_ANNOTATION_NEG` 额外压 text/letters——场景与 ortho 格用后者；道具 hero/detail 不能压 handwriting，因为券面上的字是画面内容，压掉得到白纸。③ **`generate_asset` 分流**：`role in (scene, prop) and design_sheet and slots 非空` → `generate_scene_board` / `generate_prop_board`，否则保留旧单图通道（iso 布局图等）。④ **场景板额外落一张主视角纯净单图**（`plain_view/scene_main/from_board`，不带 `design_sheet`），因为整张板会被 `_is_design_image` 跳过，而旧 `_scene_main_crop()` 的固定裁切坐标与新版式不匹配。
**实测修复的 7 个问题**：① `prop_part_prompt` 用了未声明的 `lifelike` → `NameError`（task 544/545 全失败）；② `design_board._font()` 写成 `from ..asset_service import` → `ModuleNotFoundError`；③ 信息栏只塞下 3 行（改自适应字号 24→22→20 + 值折行 + `max_lines=3`）；④ `平面布局（顶视）`标签与"配色"标题重叠、`第二视角`标签被下一格压掉半截（按"标签在框下 12px、字高 30px、到下一格留 44px"重排 BOX_* 常量）；⑤ 材质格画成第三视角中景（提示词加 `extreme close-up / the detail fills the entire frame / macro lens / no wide view`，并且**只取第一个元素**做主体，四件并列会让模型画回一排座椅）；⑥ 道具三视格是三支一样的笔 → 提示词改成"左/中/右各看到什么 + 不要三个一样"，但**等分切格把内容裁掉了**（第一格只剩笔中段）→ 改为整图 contain 不切格；⑦ 扁平纸面道具满页伪英文名 → hero 格**不注入 details**（`white paper with handwritten names` 就是元凶），改"大面积留白 + 一个红圈 + 两道红下划线"，ortho 格改"两张完全空白纸"。
**其它修复**：① 分格原图命名不带实体 id，所有道具的主视格都叫 `p6_prop_board_hero_*`（靠 ComfyUI 自增后缀勉强不覆盖，人工完全分不清）→ `fname_tag=f"prop{eid}_board"`，并统一落到 `assets/_parts/`，已把历史 30 张挪进去；② 配色卡在"黑笔 + 米白背景"的板上五块全是背景米色 → 改成**直方图取色 + 剔除四角背景色（阈值 46）+ 相邻色差 ≥40 + 最后一格固定留给画面底色**；③ 模型给的纯白摄影棚底 contain 进米色板出现"贴片接缝" → `_norm_bg()` 仅在四角同色且平均亮度 >205 时把近似白像素替换成板底色（numpy 向量化），实景图四角不同色原样不动；④ 删掉已无调用的 `_cut_strip()`。
**验证**：`_test_design_board.py` 离线验版式（不烧 GPU）→ 真实出图 task 551~559。最终成品 `p6_scene1_board_273785589.png`（主视角纵深 / 反向机位 / 干净线稿平面图 / 座椅材质近景，零伪字，色卡出暖灰+深灰蓝+饱和蓝+米+深蓝）、`p6_prop4_board_1328891660.png`（竖笔主视 / 侧视+俯视小圆+竖立三视角不裁切 / 笔尖笔身近景，色卡近黑+深灰+卡其+灰+浅米）、`p6_prop1_board_49709660.png`（空白纸+红圈+红笔 / 正反两面空白 / 满页不可辨墨迹，色卡红系+纸白）。README 新增踩坑 23~25 与三张设计板截图（`80_scene_design_board.png` / `81_prop_design_board.png` / `82_prop_flat_board.png`）。

- **设计板文字全中文化 + 删掉 `_scene_main_crop()`（#152，2026-12-07）**：用户指出「文字都由代码渲染，但渲染的应该是中文，而不是英文」，并要求删掉旧的主视图裁剪函数。
**中文渲染层**：槽位（`space`/`material`/`details`/`purpose`）存的是英文，那是喂底模用的，不能改；设计板是给人看的，信息栏写 `plastic body with metal ferrule and ink cartridge` 等于排版失败。新增 `design_board.cn_gloss()`：已是中文直接通过 → 查缓存 → 批量问本地 LLM 翻一份**只给渲染用**的中文，提示词那份原样不动；缓存落 `data/cache/cn_gloss.json`，失败一律退回原文。`generate_scene_board` / `generate_prop_board` 在拼版前 `disp = await cn_gloss(slots)`，把 `disp` 传给 `compose_*`。实测译文："车内座椅、后视镜与车窗 / 现代夜晚 / 座椅、扶手、后视镜、车票 / 昏暗室内光与闪烁顶灯，冷蓝月光 / 紧张、诡异、混乱"，道具："塑料机身配金属箍与墨盒 / 哑光质感，帽旁刻首字母，频繁使用磨损痕 / 司机在乘客消失前于名单标记姓名"。
**牌面文字改程序渲染**：以前 `surface_text` 塞进 hero 提示词让底模写，必然伪字。现在模型侧改成 `blank and unprinted: no brand name, no logo, no printed words, no engraved lettering`；新增 `_text_strip()` 在板底渲染中文样张（标题左 / 说明右 / 大字居中自适应），有 `text_content` 时板子自动加高 130px。
**四个实现层面的坑**：① `category` 的 `core/bond/ambient` 不能送去翻译（会得到"核心/纽带/氛围"），在 `cn_gloss` 里按 skip 集跳过，仍走 `CATEGORY_CN` 映射；② 只说"不加句号"时模型会把多要点粘成"哑光质感近盖刻首字母有磨损痕"，补"多条之间用中文逗号或顿号分开"才正常；③ 加高板子不能用 `crop((0,0,W,H+130))` —— 超出原图范围会填黑，整条样张变黑底，必须新建画布再 paste；④ 样张第一版 46px 大字压到脚注上并长出框外，改为标题与脚注同一行、正文区自适应居中。
**压掉新出现的中文伪字**：扁平道具的纸纹格原来写 `loose unreadable handwriting strokes`，模型直接排了一屏**中文**伪字（"拿手哥是…"），比英文伪字更刺眼；改成"纤维纹理 + 墨渗 + 不要任何字形"，并把 `details` 从这一格撤掉，出图变成干净的纸面 + 一个红圈。
**删掉 `_scene_main_crop()`（shot_service.py）**：它按 x 6%~80%、y 1%~48% 从旧版场景设计图裁主视图，新版场景板主图是 `24,112,900,506` 通栏，固定比例裁出来是拼缝和标签条。现在拼版时另存的 `plain_view/scene_main` 单图直接命中 `_scene_anchor` 第 3 级回退；只剩旧设计图、没有 plain 单图时**放弃回退 + 打日志**，让首帧走纯文生图，比喂一张裁歪的拼版图安全。同时清掉 `_scene_anchor` docstring 与无人镜深度通道里对该函数的引用注释。
**验证**：`_test_cn_board.py`（新，离线验中文拼版与样张，不烧 GPU）→ 真实出图 task 560/561/562/563/564。成品 `p6_scene1_board_214655110.png`（信息栏五栏全中文、右上"现代夜晚 紧张、诡异、混乱"、零伪字）、`p6_prop4_board_331591179.png`（六行信息全中文、笔身干净）、`p6_prop1_board_1236052324.png`（空白纸+红圈+红笔、纸纹格零字形）。README 踩坑新增 26、27 两条并换掉三张设计板截图。

- **冒烟测试：数据事故恢复 + 手部特写乱出脸（#153，2026-12-07）**：用户要求"重新冒烟测试一轮，检查问题并修复"。静态层先过（`compileall` 全通过、`app.services` / `app.adapters` / `app.scheduler` 逐模块 import 零失败），API 层一上手就撞到一个**不是代码 bug 的事故**：`GET /api/projects` 返回 `[]`、`/api/projects/6/assets` 全空、`/projects/6/episodes` 返回 `[]`，而 `data/projects/6` 目录干脆不存在了。
  **事故还原**：`data/projects/6` 的 333 个文件（assets 223 / _parts 65 / tmp_ref 77 / shots 62 / layout 4 / export 6 / audio 2）被整体移进回收站，同一时刻 `drama_studio.sqlite3` 被换成了 11-29 的旧库（`projects` 0 行、tasks 最大 id 427、`asset_images` 0 行）——但服务照常启动、health 200、日志一行错都没有，只有前端项目列表是空的。
  **恢复**：① 回收站按 `System.Recycle.DeletedFrom` 属性还原到原路径，**439 个文件零失败**；② 库用 `drama_studio.pre_prop_rename.sqlite3`（12-06 17:22，含 4 角色 / 1 场景 / 5 道具 / 3 集 / 16 镜 / 34 资产图）覆盖，旧的 11-29 库先另存 `drama_studio.stranded_1129.sqlite3` 不删；③ 补回只存在于后期状态的字段：陈默 `face_lock_path` → `p6_portrait1_face_525596813.png`（不补回，分镜锁脸会直接退化成随机脸）、场景 `anchor_path` → `p6_scene1_main_214655110.png`（纯净主视单图），并把本轮的中文设计板（`p6_portrait1_board_525596813` / `p6_scene1_board_214655110` / `p6_prop4_board_331591179` / `p6_prop1_board_1236052324` / `p6_scene1_main_214655110`）补登记进 `asset_images`（39 条），资产库才是最新那版图而不是 12-06 的旧图。
  **防复发**：`db.snapshot_and_selfcheck()`（main.py 启动时调用）每次启动落一份 `data/backups/db_*.sqlite3`（保留 6 份，半小时内同尺寸不重复落盘），并在"projects 表为空但 `data/projects/` 还有项目目录"时打 `[startup][ERROR]` —— 这类事故以前**完全静默**，只能靠人眼看列表变空。
  **顺手修的真 bug（同脸问题的一次复发）**：恢复后跑 `POST /api/shots/1/frame` 验证全链路（task 467 `done`，`p6_s1_first_00019_.png`），图是公交内景 + 雨夜 + 黑发少年举着笔——**脸和资产陈默完全不是一个人**。根因不是参考图：s1 是「手握圆珠笔特写」，`_look_tokens()` 却照旧注入 `hair / face / clothing` 三组五官锚词，Qwen 把 `messy black short cut, pale skin` 读成"要画这个人"，于是给了一张陌生正脸，而画面本来不该有脸。改为先判镜头：提示词含 `hand` / `key object` 且不含 `face / eyes / expression / portrait` 时**只注入 clothing**。同一镜重跑（task 468 → `p6_s1_first_00020_.png`）：纯手部特写 + 笔 + 灰衬衫，右侧只露一点发梢，不再冒陌生脸。
  **验证**：`compileall` 通过；`/api/projects`、`/api/projects/6/assets`（15.8KB）、`/api/projects/6/episodes`、`/api/episodes/1/shots`（16 镜）、`/api/shots/1/refs`（角色 `face_lock` 命中 525596813、场景 `anchor` 命中 scene1_main）、`/api/projects/6/canvas|stash|voice-availability`、`/api/tasks`、`/api/settings`、`/api/models`、`/` 全部 200；启动日志出现 `[startup] 数据库快照 -> db_20261207_102045.sqlite3`。README 踩坑新增 28、29 两条。**残留**：12-07 那半天产生的 tasks 467+ 之前的记录（含 560~564）随旧库丢失，任务历史只能从 466 起；中间产物图（`p6_board_*` 各格原图）已全部回到 `assets/_parts/`，但没有逐条登记进 `asset_images`（不影响资产库显示成品）。


- **接入 pi-H3：MiniMax H3 的 2/4 步 DWD 加速档（#360，2026-12-23）**：用户要求「增加 pi-H3」。实锤它指的是 Stanford/Luma 的 **pi-H3**——把 MiniMax H3 蒸馏成 2 步 / 4 步，并用 **DWD（Decoding Without a Decoder）** 在最后一步直接出像素、跳过视频 VAE 解码；ComfyUI 侧靠 `Lakonik/ComfyUI-piFlow`（`Load LakonLab Adapter` / `pi-Flow Scheduler` / `DWD Decode`）。
  **落地**：GitHub 直连 clone 不通（Connection reset，无代理），改用 `codeload.github.com` zip 解压成 `custom_nodes\ComfyUI-piFlow`；适配器走 **hf-mirror**（`pi_h3_1_5_{2,4}step_dwd_adapter_int8_convrot.safetensors`，各 2,192,176,240 字节）落 `models\loras\`；底模/文本编码器/双 VAE 本机已有。工作流按官方 UI 模板转成 API 格式 `video_h3_pi2.json` / `video_h3_pi4.json`（节点号 100–117 与 turbo 模板同构，`LoadImage@0/@1`、`MiniMaxH3ImageToVideo.*`、`RandomNoise.noise_seed`、`CreateVideo.fps` 这些既有 override key 全部复用）；`models.yaml` 增 `vid_h3_pi2` / `vid_h3_pi4`（`auto: false`，必须显式点名）；`shot_service.py` 的 `VIDEO_WF_BY_MODEL` 增加两条映射，视频配方 sidecar 改为同时认 `pi-Flow Scheduler` 的 steps，并落 `scheduler: "pi-flow"` 与 `adapter` 字段（原来只读 `BasicScheduler`，会把 pi 档写成 25 步）。
  **踩坑（本轮最关键）**：第一次实跑 task 2389 崩在 `SamplerCustomAdvanced: 'Tensor' object has no attribute 'signature'`。根因是 `fxai_toolkit` 启动时无条件 monkeypatch 了 `MiniMaxH3Model._run_blocks`，其第 4 参是 **rope_freqs 表**，而 ComfyUI 0.45.2 原生契约第 4 参是 **layout 布局对象**（rope 由内部自算）；piFlow 的 DWD 包装器按原生契约读 `layout.signature` 就拿到 Tensor。turbo 没事是因为它不经过这个包装器。修法：`_run_blocks` 改收 `layout` 并在内部算 rope 表，`_patched_forward` 两处调用改传 `layout`（内层 block 的 `rope_freqs` 仍从 dict 里给），不禁用整包。
  **实测（P23 · ep11 · shot 142 · 3s · seed 12345 · 960×544 · 73 帧）**：`vid_h3_turbo` 90.8s（4 步 + VAE 解码）/ `vid_h3_pi2` **53.8s（1.69×）** / `vid_h3_pi4` 76.0s（1.19×）。注意本仓库 turbo 本来就是 4 步，所以官方口径「25→2」的倍率不成立，省下的主要是一次全片 VAE 解码加一半步数；4 步 DWD 反而不比 turbo 划算。画质（`docs/pi_h3_compare.png`）：三档都会把首帧雨夜往「大月亮 + 更亮天光」推（提示词本就含 moonlight，是 H3 通病），但 pi2/pi4 额外把袍色变浅、断剑拉成细长尖刺、pi4 还凭空加了发光球；**turbo 仍最贴首帧**。结论：pi 档定位「快稿/预演」，默认档保持 `vid_h3_turbo`。
  **顺手修的两处状态脏数据**：① `POST /api/tasks/{id}/cancel` 对 `pending` 任务只改 DB 状态，但「已派发在等 GPU 锁」的任务状态也是 pending，协程拿到锁照跑，跑完把 status 覆写成 done 而 error 还留着「手动取消」（实测 task 2390「已完成 + 手动取消」自相矛盾）→ 现在 pending/paused 分支也调 `cancel_running()`；② `run_task` 成功收尾时清空 `error`，失败后点「继续」重跑成功不再挂着旧报错。
  **文档**：新增 `docs/pi_h3_pi_flow.md`（含义、安装、fxai 根因、实测表、限制），对比图 `docs/pi_h3_compare.png`。




