# 写实玄幻冒烟（#306）问题清单与修复记录

> 项目：**冒烟P15-写实玄幻-九幽灯**（id=14，`cinematic_film` + `xuanhuan_xianxia`，9:16，lifelike=1）
> 分集：第 1 集「第一幕·残灯与断蛇」，剧本 1176 字，拆解 **31 镜 / 121s**
> 环境：RTX 4070 Laptop 8GB，ComfyUI 8188 + Ollama 11434，全本地离线
> 目的：换「电影写实」风格 + 玄幻仙侠题材，从零跑一遍全链路，抓出只在写实/非都市题材下才暴露的问题。

---

## 一、本轮修掉的 bug

| # | 现象（冒烟现场） | 根因 | 修法 | 文件 |
|---|---|---|---|---|
| 1 | 直接访问 `?stage=storyboard|canvas|voice|export|edit` 全报「还没有选中的项目」，只有点侧栏切页才正常 | 选中项目只活在 React 内存里，没写 URL 也没落 localStorage | `projectId` 初始化时先读 `?project=`，再读 `localStorage.ds_project`；选中/清空时双向写回；记着的项目被删则退回项目中心 | `frontend/src/App.jsx` |
| 2 | 前端改了代码、构建也成功，页面还是旧逻辑（实测 dist 已是 `index-CYd0vjmT.js`，浏览器里跑的是上一版 `index-DBTTKGW9.js`） | `index.html` 没有任何缓存头，浏览器按启发式缓存长期复用旧 HTML，里面钉死旧 JS 哈希 | 加中间件：HTML 一律 `no-cache, must-revalidate`；`/assets/*`（带内容哈希）`immutable` 长缓存 | `backend/app/main.py` |
| 3 | 道具资产卡描述是同一句话重复两遍：「剧本关键道具（全片出现4次，自动晋升）；剧本关键道具（全片出现2次，自动晋升）」 | 同名描述合并用 `d1 + "；" + d2`，靠 `d2 not in d1` 去重；两句只差计数，字面不同 → 都留下 | 新增 `_merge_desc()`：按"抹掉数字的骨架"判重，重复时保留计数更大的那句 | `backend/app/services/script_service.py` |
| 4 | 玄幻角色的「随身道具」格画的是**皮的现代钱包 + 金属钥匙串 + 圆珠笔 + 空白卡** | 道具格兜底四件写死为现代小物，`accessories` 槽位为空时照发 | 道具格只画 `accessories` 槽位里的东西；槽位为空时改画同期画通用小物（布囊 / 玉佩 / 铜钱），不再出现现代文具钥匙 | `backend/app/services/asset_service.py` |
| 5 | 「材质细节」格给穿粗布道袍的角色出的是**灰棉制服布/牛仔裤纹** | 提示词写死 `the grey cotton uniform cloth` | 改用 `clothing` 槽位原文，只保留织纹/缝线/扣子的构图约束 | `backend/app/services/asset_service.py` |
| 6 | 场景卡「时代」写着「**现代都市配古风元素**」、油灯道具「年代=现代」——设计板标题跟着打出来 | 槽位补全的提示词只给了题材名，没把"时代必须由题材硬推"写成约束 | 补全提示词加【时代硬约束】：玄幻/古装→架空古代、都市→当代、年代→对应年代，禁止「A 配 B」混搭 | `backend/app/services/script_service.py` |

### 第二轮：31 镜首帧出完、QC 汇总后修的 5 条

第一批 31 镜首帧跑完（**31/31**），VL 质检判 **16 镜 fail**。失败项按类汇总：`identity 7 / content 5 / props 4 / size 4 / style 4 / people 1 / pose+extra 1`。逐条查下去，四条都是同一个根因的连带症状：

| # | 现象（QC 原话） | 根因 | 修法 |
|---|---|---|---|
| 7 | **31 镜提示词里一个服装词都没有**。7 镜判「与资产不像：上衣要灰，画面是黑色长袍 / 下装要黑，画面是灰色紧身裤」；4 镜判「缺 长剑 / 缺 凡油灯」；场景短句也是空的 | 资产入库发生在**拆解之后**：拆解时 `chars/props/scenes` 三张字典还是空的，`image_prompt` 就按空字典组装并落库；`confirm-candidates` 只建资产、**从不回头重算分镜提示词**（只有手动点 rebuild 才会补） | `POST /projects/{pid}/confirm-candidates` 结尾自动对全项目剧集跑一次 `reassemble_episode_prompts`，回传 `prompts_rebuilt` |
| 8 | 上面这条即使手动 rebuild 也修不好：实测 `_char_short()` 输出只剩 `male, messy black hair…, light warm skin tone`，服装被裁光 | #302 把「痣/疤/肤色」插到发型之后、服装之前，最后再 `_clip_words(out, 24)` 硬裁 → 发型 + 五官 + 肤色已吃满 24 词，**服装整段被丢**；而服装正是跨镜身份唯一锚（代码注释自己也这么写） | 改成**按优先级配额填**：性别(3) > 服装(10) > marks(6) > 发型(3) > 五官(5) > 配件(3)，服装排第二，任何裁剪都不会先把衣服扔掉 |
| 9 | 远景镜（S1/S16）写着 `extreme wide shot` 却出中景 | 同一句提示词里还有 `framed from the waist up, the whole upper body and face stay inside the frame`（手部尺度守卫加的），模型只认后者 | 该守卫跳过远景/全景（和它已有的 `prop_out`、`_handish` 跳过同样口径）；另给远景/全景/特写各补一句**画幅占比锚**（`subject small in frame, environment fills most of the picture` 等） |
| 10 | 4 镜判「画风跑偏：要 写实摄影，画面读作 3D」 | `cinematic_film` 的分镜短画风只有 3 个词 `cinematic film still`，压不住 Qwen 的 CG 先验 | 短画风补摄影锚：`cinematic film still, 35mm film photography, natural skin texture` |
| 11 | 直接访问 `?stage=config` **整页空白**（只剩侧栏）：配置是弹窗不是阶段，不在 `STAGES` 里，switch 一个分支都不命中 | 深链没做合法性校验 | 未知/非法 stage 一律回落 `projects`（`config`/`settings` 同样回落），已实测不再白屏 |

修完重算 31 镜提示词，同一镜的变化（S1 远景）：

```
修前: cinematic film still, extreme wide shot, standing, Lin Jiu stands on the left, he reacts…,
      light warm skin tone, key object centered, sharp detail, night, cool blue key light…
修后: cinematic film still, 35mm film photography, natural skin texture, extreme wide shot,
      subject small in frame, environment fills most of the picture, standing, …, male,
      tattered grey linen shirt - ripped black trousers - worn leather sandals, light warm skin tone,
      messy black hair falling over forehead, …, ancient stone courtyard with broken monument and
      oil lamp stand, key object centered, sharp detail, night, cool blue key light…
```

道具镜（S4）也从「无道具」变成带 `a small brass oil lamp with a cracked ceramic base and a thin glass chimney`。

### 第三轮：重生帧回来后又修的 2 条（都属「判据比画面更糟」）

16 镜重生跑到第 2 镜时机器抖了一下：ComfyUI 桌面端整个退出，后端被一起重启，在跑的批次被判 `interrupted`。恢复后批次从剩下的 14 镜续跑，重生出来的前几镜（S1/S2/S31）先拿来验了一轮，发现两处判据问题：

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 12 | S1 重生后服装/道具/画风全对，仍被 QC 判 fail：`要 远景，画面是 中景` | 第一版远景锚只有一句 `subject small in frame`，模型按「小一点」理解成人占画高 40%；VL 也就照实读作中景 | 远景锚改成**可数的三连**：`the figure is tiny and far away in the distance, the character is less than one-fifth of the frame height, the empty environment fills most of the picture` |
| 13 | S2（手部近景）被判「角色没入画」：`角色没入画（画面里找不到人）` | 身份项问的是「发型/上衣/下装」，局部构图必然问不出来；①人数项早有「特写只拍局部」的豁免，身份项没有 | 身份项与人数项同口径：`size_is_closeup` 且本镜只 1 个角色时，判「局部构图，没露脸不判外形一致」 |
| 14 | 31 镜里 **13 镜质检结果是 error**：`质检模型在总预算内一句话都没答出来`，人工点「整集复查」也照样 error | 逐镜出图时的自动质检与 ComfyUI 抢显存（8G 卡上 ComfyUI 常驻 7.6/8.2GB），VL 被挤到 CPU；更关键的是二轮补检时 ollama 的 CUDA 后端整体失效（见第三节），每个请求都 500 | 两头都修：① `batch_frames` 收尾统一补检（`qc_episode_frames(include_error=True)`，第一镜先让 ComfyUI 卸模型）；② `frame_qc._ask` 撞到 `device kernel image is invalid` 就把本进程切 `num_gpu:0` 走 CPU，并把总预算放宽 4 倍（CPU 单问 15~40 秒，240s 不够 6 问） |
| 15 | `POST /episodes/{eid}/qc` 传 `include_error` 无效，补检瞬间「完成 0 镜」 | `QcBody` 没这个字段，Pydantic 直接丢掉，任务参数里没有它 | `QcBody` 加 `include_error: bool = False`，接进 `episode_qc` 的任务参数 |
| 16 | 补检跑到**第 15 镜整条任务 failed**：`TypeError: str.join() takes exactly one argument (2 given)` | `frame_qc.judge()` 里写成了 `" ".join(a, b)`（`str.join` 只收一个可迭代对象）。这条分支只在「空镜 + VL 报出了动作/姿势」时才会走，前 14 镜全躲过去了，等于**潜伏到第一次真正跑到空镜才炸** | 改成 `" ".join([a, b])`；全仓再扫一遍 `.join(` 的两个位置参数写法，无其它命中 |

第三轮还实测到一条**队列行为**（记录，未改）：服务重启后，已被标 `interrupted` 的旧批次会被重新捡起来续跑（1751 就是被这样救回来的，从 s3 续到 14 镜），但同一批 `已完成` 的任务（1750）也会被重跑一次，把结果文案覆盖成「成功 0（接力 0/独立 0）」——实际 31 镜都在。这条就是第二节 #3 那个「resume 不检查后续成功结果」的老账，本轮再确认一次现象。

## 二、发现但本轮未修（记录在案）

| # | 现象 | 初步定位 | 建议 |
|---|---|---|---|
| 1 | 角色板「表情·8 种」在林九 / 墨瞳 上退化成 8 张同一张脸（沈离女角正常出差异） | `EXPR_DENOISE=0.82` 的 img2img：Qwen-Image 走 `cfg=1` 蒸馏采样，提示词对"皱眉/愤怒"的引导极弱，图像基本跟着 init 走 | 表情格改「逐格独立 txt2img + 面部 IPAdapter」，或按脸型判定失败后单格重掷 |
| 2 | 资产卡「描述」一栏是英文（`male, late 20s, mortal cultivator, 175cm…`） | `_sync_desc()` 把英文槽位（identity/appearance/hair…）直接拼成 description | 补一个中文摘要槽位（`summary_zh`）或让补全 LLM 同时回中文一句话 |
| 3 | 中断的拆解任务在服务重启后被队列重新捡起，与已完成的新任务**并行重跑一遍**（缓存命中所以快，但仍是白跑） | 队列 resume 不检查"同一集已有更晚的成功结果" | resume 前查同 type/target 的后续成功任务，命中即置 `superseded` |
| 4 | 非人形角色（黑蛇妖 / 影体）的设计板仍套人形模板：服装分层拆解出「假发 + 西裤 + 皮鞋」 | 设计板版式对 `form != human` 没有分支 | 非人形角色换「形态分层 / 鳞甲细节 / 变形状态」三格 |
| 5 | 鞋履出现人字拖（写实玄幻角色的粗布装束配现代凉拖） | 角色板的鞋由 `clothing` 槽位推出的 "one pair of shoes" 决定，槽位没写鞋 | 时代硬约束里补鞋履词（布鞋 / 草履 / 皂靴） |

## 三、环境事实（本轮实测）

- 拆解 31 镜、8 段镜头表，全程带断点缓存重跑：首轮 1741 被重启打断后，1742 重跑命中缓存，**每段秒级跳过**。
- 资产 7 个设计板串行：每个角色板 4 格（服装/三视图/表情/材质）+ 合成，实测 **20–25 分钟/角色**；场景、道具板各 **5–8 分钟**。
- 首帧：写实风格 9:16（768×1365）单镜 **约 5 分钟**（含 2 张候选与链路串联）。
- 本机在首帧批量跑的过程中**蓝屏 5 次**（22:10 / 22:19 / 22:21 / 22:31 / 22:45 前后），全部发生在 ComfyUI 采样满载时；每次重启后批次都被队列自动捡回、从断点续跑，31 镜最终跑满。事件日志：

| 时间 | BugCheck | 参数 1 | 说明 |
|---|---|---|---|
| 22:21 | `0x00000001` | — | `APC_INDEX_MISMATCH`（驱动/内核态 APC 计数错乱，典型指向文件系统过滤驱动） |
| 22:31 | `0x0000003B` | `0xC000001D` | `SYSTEM_SERVICE_EXCEPTION` + `STATUS_ILLEGAL_INSTRUCTION`（内核态执行非法指令） |
| — | 无 WHEA 事件、NTFS 卷自检「运行状况良好」 | | 不像内存/磁盘硬件报错，且与用户历史 0x3B 故障同一类 |

  这台机器蓝屏的连带影响比蓝屏本身更麻烦：**ollama 的 CUDA 后端被一起打坏**。表现为任何模型（含纯文本 `qwen3.5:4b`）请求都返回
  `500 CUDA error: device kernel image is invalid` + `0xc0000409`，而同一时刻 ComfyUI 的 torch CUDA 完全正常（还在出图）。
  重启 ollama、重装服务端都没恢复；最后是 `num_gpu: 0`（CPU 推理）救回来的——2b 视觉模型单问 **15 秒**（GPU 只要 3 秒）。
  这就是上面第 14 条那个「CUDA 失效自动降级 CPU」改成固定行为的直接原因：不能指望机器稳定。
- QC 单镜耗时（GPU 正常时）：7 问串行 **20~40 秒**；CPU 档 **90~150 秒**。
- 批次收尾补检实测：8 镜 CPU 档约 **16 分钟**（≈2 分钟/镜），期间 GPU 空闲。

## 四、逐页实拍（同一项目、同一轮状态）

| 图 | 页面 | 这一页在这一轮里暴露了什么 |
|---|---|---|
| `331_ui_p15_projects.png` | 项目中心 | P15 卡片与新建表单；底部队列能看到 7 个资产板串行 |
| `332_ui_p15_script.png` | 剧本 | 风格锁=电影写实、题材=玄幻仙侠、9:16 都写进 header，剧本正文里模型自拆的 9 个场号已被并成 1 个地点 |
| `340_ui_p15_assets.png` | 资产 | 4 角色板 / 1 场景板 / 2 道具板，全部带中文信息栏 |
| `342_ui_p15_storyboard.png` | 分镜 | 31 镜时间轴 + 每镜质检红标与失败原因（第 1 / 2 / 3 镜三条都是 2b 判据误判的典型） |
| `335_ui_p15_canvas.png` | 画布 | 左侧资产栏 4 角色 / 1 场景 / 2 道具可直接拖入 |
| `336_ui_p15_voice.png` | 配音 | 音色分配表；本集没配嗓音，所以成片页会亮「1 个角色未锁定音色」 |
| `337_ui_p15_export.png` | 成片 | 31 镜时间线 + BGM 22% + 合成入口 |
| `338_ui_p15_edit.png` | 剪辑 | 特效十项面板，全部可按剧情自动匹配、逐项可关 |
| `333_ui_p15_skills.png` | 技能 | 47 项技能总览，六类筛选 |
| `334_ui_p15_radar.png` | 雷达 | 33 条入选方案，A/B/C/D 分级 |
| `341_ui_p15_config.png` | 配置弹窗 | 模型档位（qwen_image / MiniMax H3 Turbo / RealVisXL / ESRGAN…）、H3 长边、五个 tab |
| `339_p15_frames_31.png` | 31 镜首帧总览 | 6 列 × 6 行，每格带镜号 / 景别 / 时长 |

## 五、结论

写实玄幻这条赛道没有出现「换题材就崩」的结构性问题：剧本 1176 字、31 镜 / 121s、7 张设计板、31 张首帧全部产出，
人物外观（破灰衫 / 黑裤 / 草鞋 / 腰间玉佩）、场景（断碑石院 + 长明灯）、道具（黄铜陶座油灯 / 长剑）在整集里是连贯的。
本轮 16 个 bug 里，真正值钱的是第 10 条（资产入库不回头重算提示词）——它解释了「为什么换题材之后人物和道具全飘」，
而且任何题材都会踩，只是都市题材那几轮被「现代衣服本来就灰黑」糊过去了。

遗留的三类问题都写在第二节：角色的表情格退化、资产卡描述混英文、非人形角色仍在用人形板。

