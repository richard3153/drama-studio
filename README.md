# Drama Studio — 纯本地 AI 短剧生产流水线

> **100% 本地生成**：剧本推理走本地 Ollama，画面/视频走本地 ComfyUI，配音默认走 edge-tts 免费音色引擎、可在音色源里一键切到本机自建 TTS 服务 —— **全流程零云端 API、零按次付费、数据不出本机**。
> 为 **8GB 显存笔记本 GPU（RTX 4070 Laptop）** 量身调优：显存感知选档 + 串行调度 + 显存卸载，高端模型也能跑。
> 所有底模档位、参考链路模型、LoRA 目录、加速方法与服务地址都能在界面左侧 **「⚙️ 配置」后台面板**里改，不用动代码。

![Drama Studio](docs/screenshots/03_script.png)

## 标签 / Tags

`local-first` `ai-video` `short-drama` `comfyui` `ollama` `fastapi` `sdxl` `wan21` `infinitetalk` `ipadapter` `image-to-video` `storyboard` `film-production` `low-vram` `rtx-4070` `prompt-engineering` `vertical-drama` `face-consistency` `scene-anchoring` `motion-control`

---

## 用途

把**一句话创意**变成**成片 MP4** 的单机全流程工具：

```
一句话创意 → 分集大纲 → 标准格式剧本 → 导演级分镜拆解 → 角色定妆照（三视图）
→ 场景/道具资产 → 首帧/尾帧 → AI 视频（i2v） → 口型对齐说话镜头 → 配音混音 → 字幕烧录 → 成片
```

适用于：竖屏短剧创作、AI 叙事视频实验、低成本动画/写实短剧生产、ComfyUI 工作流工程化实践。
支持导出 **剪映草稿 JSON** 与 **FCPXML**（Premiere / DaVinci / FCPX 可导入），AI 生成 + 人工精剪两开花。

## 核心功能

按生产链路分为六大类：**创作 → 词库 → 资产 → 视频 → 成片 → 工程**。

### 一、剧本与分镜创作

| 模块 | 功能 | 技术 |
|---|---|---|
| 剧本工坊 | 一句话 → 高概念 → 分集大纲 → 标准剧本（场号/△动作行/紧凑对白/音效字幕）；**集数硬保证**（分批生成+自动补齐，最高 60 集，LLM 偷懒也凑满）；**续写分集**（保留已有集接写后 10 集，逐集自动 AI 写剧本，单集失败可单独重试）；分集列表分页浏览；**大纲输入支持多行文本 + 全窗口弹层编辑（不设字数上限）+ 上传本地 txt/md 全文自动填入**（UTF-8 优先、乱码回落 GB18030，兼容国内 GBK 小说文本） | 本地 Ollama (qwen) |
| 导演拆解 | **大师级导演/编剧分镜**：12 条专业覆盖语法（定场镜/正反打+过肩/180° 轴线锁视线/反应镜/插入镜/cut-on-action）+ **竖屏留存波形节奏编排**（hook 开场钩子→压迫→激化→反转峰值→集尾 cliffhanger 五段情绪循环，拍点张力词直落提示词）+ 运镜多样性启发式兜底；角色**国家/地区形象**槽位（11 预设） | 规则解析 + LLM |

### 二、提示词词库引擎（双层正交叠加）

| 词库 | 功能 | 实现 |
|---|---|---|
| 风格词库 | 26 个风格包：动漫 Danbooru 词系/仙侠/国风水墨/cyberpunk/VFX 特效四要素，负面链防风格串味 | style_vocab.py |
| 题材词库 | 14 个红果爆款题材包反向解析：战神/赘婿/霸总/宫斗…，setting/wardrobe/mood/hooks/negative 五类，光比公式+名场面钩子词 | style_vocab.py |
| 打斗词库 | 动作镜自动识别：打击=发力→接触→受击动量链编排词、追逐=动量+变向，负面挡假打/无重力/血腥 | action_vocab.py |
| 特效词库 | 14 类特效镜自动识别：慢镜/时间静止/金光/气浪/爆炸/闪电/暴雨/雾/花瓣/光柱/狂风/碎裂/水花/闪回，特效必写环境反应防贴纸感，每镜封顶 2 种 | vfx_vocab.py |
| 模型方言库 | 按下游模型组词：Qwen-Image（自然语言长描述/文字渲染/版式跟随）、MiniMax H3（I2V 运动+运镜+氛围音，cfg=1 无负面故全正向）、wan/infinitalk 备用档 | model_vocab.py |
| 自强化词库 | 种子词块 + kept/failed 权重学习：产物提示词反查命中计数，kept≥2 转正、failed≥3 且 kept=0 拉黑；`POST /api/prompt-bank/harvest` 从现存成功产物提炼（过滤画质尾巴/剧情UI词/跨族方言/光照词，视频库只收运镜-物理-氛围类） | prompt_bank.py |

> 双层叠加规则：画风层 × 题材层正交组合；角色三视图只取风格锚，防特效/题材词污染设定图。模型方言层（组装期按下游模型组词 + 生成期兜底）详见下方方法论。

### 三、资产生成与一致性

| 模块 | 功能 | 技术 |
|---|---|---|
| 角色资产 | **人物设计图**版式（参照 RunningHub 概念设定稿，不再三视图/四视图）：中心全身立绘 + 左侧服装分层（上衣/内衫/裤/鞋各带标注）+ 右上同一张脸的多种情绪头 + 右侧材质特写/放大裁切 + 随身物件 + 手绘箭头与手写标注 + 米黄纸纹底；3:4 竖版 768x1024，默认 **Qwen-Image 2.1 整张一次成型**（中文标注、表情头、材质格唯一能出的底模），SDXL(RealVisXL) 作兼容通道；版式词压进单个提示词块（约 90 词，含 6 个人物调节槽位各 ≤6 词） | Qwen-Image 2.1 int8 / SDXL |
| 一致性锁 | IPAdapter 锁脸（单人/双人链式双 IPA）+ **锁脸治理**（meta 感知判定不再误拒裁脸图、特写/像素面积择优喂参考、角色级默认脸锁钉死参考版本） | ComfyUI |
| 场景锚定 | 场景锚定图**三级回退**（手动锚→iso 布局图→最新场景图，一键批量补齐）+ 末帧接力，跨镜背景漂移压制 | ComfyUI |
| 场景资产（**场景设计图**，**#100**） | 从"一张效果图"升级为**环境设计板**（对齐 RunningHub 无限画布 RHTV）：上半大幅主 establishing view 居中 + 左下第二角度 + 中部三块材质/符文/陈设特写 + 右侧手绘俯视平面草图（线稿）+ 箭头连接 + 手写标注 + 底部色卡 + 米黄纸纹底、无人物留白。版式常量 `SCENE_DESIGN_SPEC` 由 `assemble_scene_prompt(design_sheet=True)` 插在**主体词之后、风格锁之前**；`text_content` 写进牌匾/招牌。**防污染**：`POSITIVE_SUFFIX` 去掉 `clean plain background`（会顶掉纸纹底）、`auto_scene_anchors` 的 iso 布局图强制 `design_sheet=False`、`regenerate` 的 iso 分支先 `strip_design_spec()`、`shot_service._scene_anchor` 自动回退跳过设计图（防箭头/标注被当环境参考画进首帧） | Qwen-Image 2.1 |
| 道具资产（**道具设计图**，**#100**） | 中心 3/4 主图 + 正/侧/俯/背多视图 + 材质纹样特写 + 尺寸标注线（300 / 507.68 …）+ 中文手写标注 + 底部色卡 + 米黄纸底，一张板子交代体积与做法。白底单品版式（`PROP_SPEC`）与"背景虚化融进环境"只在 `design_sheet=False` 时保留；**带文字道具仍优先走 MOSS / Ideogram 文字档**（牌面文字准 > 设定板），`text_content` 同时写"牌面 + 面板旁标注"两处。道具三分类不变（核心叙事/角色连接/环境氛围——氛围道具并入场景不独立生成） | Qwen-Image 2.1 |

### 四、视频生成

| 模块 | 功能 | 技术 |
|---|---|---|
| 首帧/宫格 | 双帧 i2v 首帧（IPA 锁脸）/ 尾帧 / 九宫格候选构图（**仅动漫风格，写实禁用防糊**，裁单格作首帧） | ComfyUI |
| i2v 视频 | Wan2.1 双帧 i2v / 单帧续写 / 镜内延长（ffmpeg 无损拼接）；**六槽位身体部位级动作控制**（posture/gesture/expression/gaze/intensity/secondary）+ 运镜稳定性约束（no jitter/no morphing/feet not slide/单主力运镜） | Wan2.1 480P fp8 |
| 口型对齐 | 台词 → 逐句 TTS → 音频驱动说话视频，口型全程跟音频 | InfiniteTalk |
| 镜间转场 | **场景锁定默认开**（锚图 img2img 压同场景背景漂移）+ 同场景**末帧接力**（跨场景守卫：边界不接力改走场景锚图独立生成）+ **转场词双端注入**（match_cut/whip_pan/object_pass/light_flash）+ 可选**双帧转场镜**（场景边界上镜末帧→下镜首帧 i2v，幂等批量任务；**参考生视频档可切 H3 turbo（24fps 带原生音频）或 Wan2.2 首尾帧 Q4（16fps 双模型 4 步，9G 更省显存）**）+ 成片**三级插入**（转场镜 → 黑场/白闪兜底段 → 硬切） | ComfyUI + ffmpeg |

### 五、配音与成片导出

| 模块 | 功能 | 技术 |
|---|---|---|
| 配音成片 | 音色跨集锁定 + 角色性别强匹配 + 语气层（11 种情绪映射语速音调）+ 混音 + SRT 烧录（NVENC 硬编）；音色清单本地可配（`data/voice_sources.yaml`），可按条切本地 TTS 服务；配套 1248 款本地参考音频（积木音色库）可搜索试听并一键加入 | edge-tts（默认）/ 本地 HTTP TTS（GPT-SoVITS · OpenAI 兼容）+ ffmpeg |
| 批量编排 | 一键全流程（首帧→视频→配音→成片）/ 断点续跑 / 向后重链 / 断链即停 | FastAPI 编排 |
| 外部导出 | **剪映草稿 JSON** 与 **FCPXML**（Premiere / DaVinci / FCPX 可导入），AI 生成 + 人工精剪两开花 | pipeline_service |

### 六、工程与可视化

| 模块 | 功能 | 技术 |
|---|---|---|
| 任务系统 | 串行队列 + SSE 实时进度 + 页面重开任务回放（重连全量对账 + 15s 兜底轮询，防断线旧快照）+ 暂停/取消/继续；三态区分 `failed`（真实报错）与 `interrupted`（服务重启/离线/ComfyUI 不可达，参数保留可继续）；显存感知选档（8GB 友好） | FastAPI + SSE |
| 可视化 | 分镜时间轴（镜头卡：参考图/提示词/参数全溯源）、参考溯源窗口（可换角色/场景参考）、提示词模板编辑器、全局画幅设置（16:9/21:9/4:3/9:16/3:4/1:1）；生成设置区为两列自适应网格（标题→控件→说明三段式，开关做状态卡片，开启高亮） | React + Vite |
| 图片增强 | 单张超分放大（两种引擎：ESRGAN 4x 秒级 / SeedVR2 3B 修复式，后台「放大引擎」可选；`POST /api/upscale-image` 可逐次指定）、初图 10% 自动微调 | ComfyUI |
| RHTV 可视化控件 | 对齐 RunningHub 无限画布，把"靠提示词碰运气"的地方做成按钮：**导演台**（镜头卡 🎥 → 13 条运镜预设 + 7 组按钮：景别 / 机位 / 运镜 / 速度 / 焦段 / 焦点 / 转场，每个按钮带一行"画面后果"副行；点一下即写字段并**零 LLM 整集重算提示词**，机位词（low-angle / over-the-shoulder / dutch angle…）进首帧与关键帧，位移型运镜或人物轨迹自动挂尾帧）；**风格库**（**列表 39 种 / 收录 57 种，8 分类**——动漫卡通 14 / 国风东方 5 / 摄影写实 7 / 插画数字 13 / 复古未来 7 / 潮玩3D 6 / 暗黑废土 2 / 设计工程 3，其中**只显示 AI 短剧 / AI 漫剧用得上的 39 种**（#103：像素/体素/纸张肌理/设计示意类共 18 种保留文字说明与缩略图、暂不入列）（**#100**，参照 liblib.art 生图风格模型库扩充：日系厚涂 / 国漫新番 / 90 年代赛璐璐 / 彩铅 / 炭笔 / 马克笔 / 孔版印刷 / 木刻版画 / 剪纸 / 不透明水彩 / 盲盒潮玩 / 黏土定格 / 毛绒玩偶 / 体素 / 等距2.5D / 硬表面机甲 / Y2K 千禧 / 蒸汽波 / 暗黑哥特 / 废土末世 / 工程蓝图 / 科技线框 / 玻璃拟态霓虹）+ 搜索 + 缩略卡片网格，分类由 `/api/director/meta` 动态下发、前端零硬编码，点卡片整体切换项目风格锁并重组装全部资产提示词；每张卡片配**示例缩略图**（#103：本地 Qwen-Image 批量生成，同一主体同一构图、只换风格锁，`GET /api/style-samples/{key}.jpg` 供图；**#104** 把风格名压在缩略图底部渐变条上、选中项右上角挂琥珀"当前"角标）+ 剧本页风格锁改为**只读信息条 +「🎨 打开风格库」单入口**（**#104**：分组下拉框已删，切换只在弹窗内做，避免两处入口口径不一）；**人物调节**（面部 / 表情基调 / 发型 / 妆容 / 体型 / 姿态 / 服装质感 / 随身饰物 8 组 47 chips，点选替换槽位、再点取消，直接进设计图提示词） | `app/director.py` · `GET /api/director/meta` · `POST /api/shots/{id}/director-apply` |
| 图上的文字（**局部改字**，角色/场景/道具三类 · **#100**） | 令牌铭文 / 符箓榜文 / 契约账册 / 票券告示这类"画面主体就是文字"的道具，以及**角色设计图上的手写标注、场景设计图里的牌匾 / 门额 / 招牌**，一律先用本地底模生成整张图（Qwen-Image 实测五字全对），**字不对时在原图上只重画文字那一块**，而不是整图重渲：资产卡「📝 改字」（`image_ids` 非空即出现，三类资产都有）→ 在图上拖框圈住文字区 → 填要写的字 → 提交。实现是 `VAEEncode(原图)` → `SetLatentNoiseMask(mask)` → `KSampler(denoise 0.88)`：框外 latent 原样透传，所以纸纹 / 折痕 / 朱印 / 边框 / 水墨 / 光影一点不动，只换字（羽化 mask 防接缝）。零 token、零云端。**默认框按资产类型取**（后端 `DEFAULT_BOX_BY_KIND` / 前端 `TEXT_BOX_BY_ETYPE`，前后端数值一致）：道具 `(0.335, 0.195, 0.30, 0.545)` 对准中上竖排大字段、场景 `(0.26, 0.22, 0.48, 0.26)` 对准门额 / 牌匾横块、角色 `(0.04, 0.86, 0.92, 0.11)` 对准底部标注通栏；可拖框微调、可调重绘强度 0.6–0.98。提示词按 `surface_kind` 换载体语境（物件表面随弧度 / 门额墙面随透视 / 设计图纸手写标注），`lang` 由 `text_prop.detect_lang` 自动判中英，英文改走 "clean printed capital letters, correct spelling, evenly spaced on one line"。产物沿用源图 kind 落库，直接追加到对应卡片版本历史。**注**：此前"带文字道具整图走 GPT-Image 2.5"的通道已彻底移除（配置面板、settings 段、云端 HTTP 调用全删）——该模型是闭源 API、没有可下载的本地权重，整图生成还会换构图/换纸纹，不满足"只改字" | `app/text_prop.py` · `app/services/text_edit_service.py` · `workflows/prop_text_inpaint.json` · `POST /api/assets/{aid}/text-edit` |
| 图上的文字 · **自动迭代判字**（**#101**） | 「📝 改字」默认开自动迭代：每轮画完用**本地 OCR**（RapidOCR / PP-OCRv4 ONNX，CPU 即可跑，零 token、零显存占用，不与 ComfyUI 抢 8G 卡）读一遍框内的字，与目标逐字比对；不达标就按生成情况**重新框选再画**，直到读对或用完轮次（默认 3 轮，可选 1–5）。判定口径：中文短句（≤4 字）要求全对、长句命中 ≥90%，英文单词 ≥85%，另看 OCR 置信度；尺寸标注（300 / 507.68 / 620×840）不算文字内容，判定前剔除。缩框**看情况而不是机械等比缩小**：目标字只占框的一部分（<55%）时收到"目标字最集中"的那一块、面积压到上一轮 85% 以内；目标字本来就占满框（竖排五字顶到框边）时**不缩**——实测缩到 26%×46% 会把第五个字切掉、出「券」+ 叠笔残影。短边到 56px 即停（再小模型写不出清晰字）。每轮换 seed、重绘强度 +0.05（上限 0.95）、第 2 轮起追加"蒙版内原有字形必须完全擦除，不得保留旧笔画或残影"，并且**每轮都回到原始图重画**（不在上一轮产物上再叠一遍，否则错字残笔会一层层堆着，越迭越糊）。能定位到"具体是第几个字写错了"时（整串 ≥3 字、OCR 读数与目标逐位对齐），**把框收窄到那一个字**、提示词也只写这一个字——整段重写经常"改对一个、又写坏另一个"。**落库取最好的一轮而不是最后一轮**（按命中率 + 置信度挑），中间轮文件物理删除；连续两轮读不出字、或命中率不再提升会自动停，不白烧时间。弹窗里可开/关、选轮次，任务进度与结果里能看到每轮命中率、框尺寸与 OCR 读数。**已知盲区**：旧字的下半截若落在框底之外，会以一小块"残笔"留在图上（OCR 不把它算作字，判定看不出来）——拖框时把下缘多留 5% 即可；发光红字 / 极小标注 OCR 读不出，会在两轮后判"读不出字"停止 | `app/services/text_ocr.py` · `app/services/text_judge.py` · `app/services/text_edit_service.py` · `POST /api/assets/{aid}/text-edit` |
| 带文字道具 · 双本地文字模型（**#99**） | 带文字道具按**要写的字**自动分流，两条都是本地权重、零云端：**中文 → MOSS-Image SFT INT8 + 8 步 DMD 蒸馏**（`img_moss_text`，768×1344 约 36–40 秒；毛笔竖排五字逐字准，皱纸 / 朱印 / 水墨 / 边缘光保真）；**英文 → Ideogram 4 fp8 双模型 + Qwen3-VL 8B 编码器**（`img_ideogram4_text`，`Ideogram4Scheduler` 20 步、`CFGOverride` 3.0（0.7–1.0）、`DualModelGuider` cfg 7、mu 0.0 / std 1.5，约 85 秒；`QING YUN SECT TOKEN` 逐字母准确）。**Ideogram 4 必须吃结构化 JSON caption**：自然语言 prompt 一律回灰底「Image blocked by safety filter」（连 "a red apple on a wooden table" 都被拦，int8 与 bf16 编码器均复现），换成 caption 结构立刻正常 —— 英文档由 `text_caption.build_caption()` 用槽位现拼 caption；两条硬经验：obj 描述里必须剔掉要写的同一串字（否则模型把文字画两遍、重叠错位），文字块要给"宽块 + 每词一行"（窄高块会把 `SECT` 压成 `SEC` 并混入中文伪字）。中文档反向强调"画面中只出现这几个字"，压掉周边装饰小字。分流位置 `asset_service.generate_asset`：`role=prop` + 有 `surface_text` + 未显式指定 `model_key` → `text_prop.detect_lang` 判语言 → 点名 `img_moss_text` / `img_ideogram4_text`（两档 `auto: false`，不会被自动选档误选）；文字档画幅强制 16 倍数（`Ideogram4Scheduler` / `EmptyFlux2LatentImage` 的硬约束）。 | `app/text_prop.py` · `app/text_caption.py` · `app/services/asset_service.py` · `workflows/prop_text_moss.json` · `workflows/prop_text_ideogram4.json` · `data/models.yaml` |
| 光影 / 色彩滤镜预设 | 对齐 RHTV 图片/视频节点底部的"滤镜条"：18 条预设（**光线 12**：黄金时刻 / 蓝调时刻 / 阴天柔光 / 烛火暖光 / 月光冷调 / 霓虹夜 / 正午硬光 / 柔光棚拍 / 逆光剪影 / 底光诡异 / 窗棂光柱 / 薄雾漫射；**色彩 6**：青橙电影调 / 漂白高对比 / 胶片低饱和 / 国潮高饱和 / 黑白水墨 / 奶油柔粉），点选即把成套光影词塞进首帧提示词，一串镜头观感自动统一。**三级作用域**：单镜（导演台）> 全片（剧本页「全片光影 / 色彩」下拉）> 空（各镜自己的光位描述）。**纯提示词层，零 token、零云端调用**：写入即本地重算全项目提示词（不重跑 LLM），无后期 LUT、无额外模型；只进图片侧（首帧 / 尾帧 / 关键帧），不进 I2V 视频提示词（避免逐帧重新想象颜色导致闪烁）。分镜短模板只给 4 词短版词组，防止挤掉内容项 | `app/light_grades.py` · `GET /api/director/meta` · `POST /api/shots/{id}/director-apply` · `POST /api/projects/{pid}/light-grade` |
| 后台配置 | 顶部四个选项卡管全部参数：**模型档位**（6 个模型档：生图 / 生视频主链路 / 写实参考生图 / 动漫参考生图 / **参考生视频（H3 turbo / Wan2.2 首尾帧 Q4 两档可选）** / 口型）、**LoRA 与加速**（LoRA 根目录、4 步蒸馏 LoRA 开关、注意力后端 PyTorch / SageAttention、WAN 采样步数）、**服务与路径**（ComfyUI / Ollama 地址与安装目录、extra_model_paths）、**音色源（本地）**（全局切 edge-tts / 本地 HTTP 服务、协议与超时、音色清单增删与逐条试听、连接探测，以及 **本地音色库：1248 款参考音频搜索/筛选/分页、原声试听、单条或整页批量加入清单**）。模型档即时生效；安装目录/extra_paths/注意力重启 ComfyUI（守护进程现读配置）；服务地址重启后端。保存时校验档位与 family，写错当场拒绝。**无任何云端出图 key 配置**——图片与语音链路全本地 | settings.py + voice_sources.py + voice_library.py + `/api/settings` + `/api/voice-sources` + `/api/voice-library` |

## 方法论（内建于代码，非文档）

系统不是"提示词生成器"，而是把一套短剧生产方法论**源码级落地**：

- **第三章 · 高概念公式**：熟悉设定 + 颠覆性反差 = 高概念；三幕剧拆集，每集解决一个具体矛盾、结尾设强钩子。**集数硬保证**：小模型对"共 N 集"服从度差（实测 4B 模型要 3 集只给 2 集），大纲按 6 集/批循环补齐；续写分集与重建式生成分离，重建清空重走、续写只追加。
- **第一章 · 影视标准格式**：场号仅在场景/时间切换时新增（严禁每节拍开新场）、动作行只写可视化内容、心理描写强制转动作。
- **导演覆盖语法 + 留存波形**：切镜从"八原则"升级为 12 条专业覆盖语法（正反打锁 180° 轴线、反应镜给戏眼、插入镜给证据、cut on action），节奏按竖屏留存波形编排（0-3s 钩子截停→压迫→激化→反转峰值→集尾 cliffhanger 留扣），拍点张力词注入提示词；LLM 偷懒全"固定慢"时由启发式重排兜底。
- **双层提示词词库**：风格词库（画风层：动漫 Danbooru 词系配"禁摄影词"负面、仙侠三段式、VFX 特效=颜色+形状+粒子+动势）× 题材词库（题材层：红果爆款反向解析的光比公式——甜宠 1-2:1/悬疑 6:1/权谋伦勃朗 10:1——与名场面钩子词），负面链自动防风格/题材串味。
- **运动动作控制**：六槽位身体部位级公式（谁+身体部位+做什么+朝向），I2V 遵循 Wan 官方运动公式——图定义实体、文只管运动，稳定性词必备。
- **第二章 · 九段式角色公式**：identity → appearance → face → hair → clothing → makeup → accessories → expression → pose，抽象形容词一律转为可视觉化符号（"帅气"→"嘴角微翘、下颌线利落"）。
- **道具三分类**：核心叙事 / 角色连接 / 环境氛围——氛围道具不独立生成并入场景，出现 ≥2 次的引用道具才自动晋升。
- **活人感五机制**：质感瑕疵（皮肤毛孔/发丝凌乱/布料褶皱）+ 物理光源（单一主光源+色温混合）+ 非模板姿态 + 10% 自动微调 + 防过度渲染负面词——专治"AI 塑料感"。三视图/定妆照自动切换身份安全版瑕疵，保跨集五官稳定。
- **风格锁按资产类型适配**：人像摄影词禁入道具/场景（避免"勺子→人脸"事故）；写实风格禁开宫格；空镜禁皮肤词。#84 强化：非角色资产按词块剔除人像词（眼睛/皮肤/发丝/服饰），人形排除走负向词链（正向 "no people" 对 SDXL 无效反而引人物）。
- **风格→底模自动映射**：photo→RealVisXL（道具/场景自动档走 Flux2-Klein，实物理解更强）/ **anime·paint→AnimagineXL 3.1**（真 SDXL 动漫底模 6.5G，AnythingXL 降为回退）/ **3D 族（Pixar·国风3D·游戏CG）→ Qwen-Image**（cel 3D 动画质感，13.5GB 靠 offload 在 8G 卡可跑）；改全局风格锁时存量实体提示词自动按新锁重算。这四类默认档在后台配置面板可逐项改。
- **全局底模切换（#87，2026-11-26 按显存分层修正）**：图片四角色（portrait/scene/prop/image_edit）默认走 **Qwen-Image**；视频默认档改成 **WAN2.1 480P**（fp8 + 4 步蒸馏 LoRA，实测 108s/条）——**MiniMax H3**（原生 UNetLoader 加载 fl2va pruned int8 + qwen3vl-32b nvfp4 文本编码器，24fps 原生音频，帧数对齐 17k+5 网格，BasicGuider cfg=1 无负面）用的是同一份 20GB int8 底模，8G 卡全靠分页，冷启首条 >40 分钟、长采样还可能把进程打死，因此 H3 降为**高质量档**（`vid_h3_turbo` / `vid_h3_int8`，显存 ≥16G 或单镜要 H3 音视频 latent 时在面板切回去即可）。辅助链路保持专用模型：分镜首帧/宫格/polish 锁 SDXL（IPA 锁脸依赖）、InfiniteTalk 口型镜不受全局默认影响；显式 model_key / prefer_tier 仍优先于任何默认（含面板配置）。
- **H3 turbo 提速档（#88）**：`vid_h3_turbo` = 同款 int8 底模（缓存复用）+ fl2v_turbo_8step LoRA（官方配 4 步采样），实测 2s 视频 30 分钟 → **4 分钟**（约 7.5 倍），画质略降；API `POST /shots/{id}/video` 传 `model_key: "vid_h3_turbo"` 即用。转场镜已迁到 H3 turbo 双帧（首=A末帧、尾=B首帧，`video_h3_turbo.json` 模板双 LoadImage 默认连接 first/last frame），wan22 双帧链路保留作回退。
- **成片拼接参数自适应（#89）**：wan 旧片（480x832@16fps）与 H3 新片（768x1344@24fps）混合时 concat demuxer 必坏——导出前逐段 ffprobe 探测分辨率/帧率，全段一致走 `-c copy` 无损快路，混合参数走 concat filter（scale/pad 对齐首段 + fps 归一）NVENC 重编码一次；批量视频/重链/一键全流程均支持 `model_key` 直通（不传走全局默认，混拼成片依然稳）。注：视频原生音频在成片合成中按既有设计丢弃，音轨统一由 TTS 配音重建（InfiniteTalk 口型片音频与 TTS 同源，同步不受影响）。
- **双模型提示词库 + 自强化（#90）**：拆解期生图按 **Qwen-Image 习惯**组词（自然语言长描述分层、文字渲染/版式跟随只给角色板与道具、场景图剔除文字指令防乱码）、生视频按 **MiniMax H3 习惯**组词（连续镜/运镜短语/动作分解/氛围音，全正向表述）。新增 `prompt_bank.json` 学习层：种子词块随代码内置，生成成功 kept+1、失败 failed+1，权重 = kept - 1.5*failed，实战提炼块优先于内置种子；`POST /api/prompt-bank/harvest` 扫描现存产物提炼词块（拦截画质尾巴/剧情 UI 词/跨族方言/光照词定性，视频库只收运镜-物理-氛围类，防"室内荧光灯"词块粘到"正午阳光"镜头）；视频侧同步剔除图像画质尾词与活人感锁（含否定句，H3 cfg=1 无效），180° 轴线提示改正向表述。API：`GET /api/prompt-bank`（权重视图）、`POST /api/prompt-bank/chunk`（手动增删）。
- **首帧底模按风格族对齐（#91）**：分镜首帧必须走 SDXL IPAdapter 锁脸通道，但底模此前只传 `style_family` 不点名——3D 国风在 SDXL 池内没有任何模型带 `3d` 标签，匹配落空后按档位平局取字典首个 = AnythingXL 动漫底模，于是 3D 项目首帧出成 2D 动漫人物；H3/Wan 是 I2V，直接继承首帧像素 → 视频角色与 Qwen-Image 生成的角色板"换人换画风"。现按风格族点名底模（3d/photo → RealVisXL 写实、anime/paint → AnimagineXL 3.1 动漫），写实负面锁（different face / plastic skin / distorted face）同步扩展到 3D；三视图裁脸区域从 0.5×0.85 收到 0.36×0.72，只取头肩特写（原区域会把右侧全身像一起裁进参考图，IPAdapter 学成混合版式、锁脸信号被稀释），角色可另存纯脸 `face_lock_path` 钉死版本。实测：首帧与角色板同一张脸，视频第 0 帧与首帧逐像素级同源，1.2s 处无换脸无脸崩。注：IPA 权重 0.8 会把参考图构图（半身）带进首帧，要按分镜 wide shot 出建议降到 0.7。
- **队列噪声治理与 interrupted 语义（#92）**：服务启动时的僵尸收尸旧逻辑把遗留 `running/pending` 一律标 `failed`——H3 单条 15–30 分钟，碰上改代码重启就凭空多一条红色失败（线上 45 条 failed 有 24 条是这个来源，队列里"失败进程一直出现"）。现改标 `interrupted`（琥珀「已中断」，参数原样保留，点「继续」按原参数重派；真实报错仍走 `failed`），并给了历史迁移脚本 `scripts/migrate_failed_to_interrupted.py`（默认预览、`--apply` 写库）。ComfyUI 不在时任务以 `httpx.ConnectError: All connection attempts failed` 收场，为此补了 `ComfyUI-Backend`（登录后 30s 拉起）与 `ComfyUI-Watchdog`（每 2 分钟探活 8188）两个计划任务，共用幂等脚本 `run_comfyui.vbs`（8188 已应答或已有 ComfyUI 进程即退出，防加载期重复拉起抢端口）。前端补 SSE 重连全量对账 + 15 秒兜底轮询，修掉断线后页面停在旧快照的"running 100%"假状态。
- **人体基础网格：SAM3D Body 单图素体 + 多视角带衣白模质量门（#126，2026-12-01）**：接上一轮「单图只能重建正面」，同时验证两条路。**已交付：SAM3D Body 素体**。ComfyUI 新增 `backend/workflows/sam3d_body.json`（`LoadSAM3DBodyModel → LoadImage → SAM3DBodyProcess → SAM3DBodyExportMesh → PreviewAny/SaveImage`），权重 `apozz/sam-3d-body-safetensors`（约 2.8GB）走 hf-mirror 下载到 `models/sam3dbody`。**一个节点坑**：`SAM3DBodyExportMesh` 不是 output_node，单接它会被 ComfyUI 直接跳过、不产文件；必须再接 `PreviewAny` 才会执行，STL 落在 `ComfyUI/output/`，而 adapter 不下载 STL，服务按文件名回 output 找再 `trimesh` 转 GLB。**服务/API**：新增 `generate_character_body_base()`（设计板中列整身 → u2net 去底补方 → SAM3D → STL→GLB）、`latest_character_body_base()`；`latest_character_white_mesh()` 加 `body_base` 过滤，避免素体顶掉带衣白模；`POST/GET /api/characters/{cid}/body-mesh`、`GET /api/characters/{cid}/body-mesh-file`，任务类型 `character_body_base`，资产仍落 `AssetImage(kind="white_mesh")`、meta 记 `body_base=True` / `topology="SAM3D Body / MHR"`，角色资产项新增 `body_mesh_id`。**前端**：角色卡新增「🧍 人体基础网格 / 环绕人体网格」，`MeshViewer` 加 `meshKind='body'` 分支拉素体接口，并加一行说明区分「素体（无衣、供雕刻/绑定）」与「全身白模（带衣、查机位）」。**实测**（项目 5 / 角色 4 林小满）：任务 **#496 `done`**，约 44 秒，asset **108**，`p5_c4_body_84308_.glb`，**36,874 面 / 17,783 顶点 / 0.6MB**，Y-up 高约 1.67m；UI 点「环绕人体网格」直达视口，正面/背面拖动均正常，页面 0 pageerror；白模按钮仍读旧 asset 107，互不覆盖。实拍见 `34_body_base_viewer_front.png`（素体正面）、`35_body_base_viewer_back.png`（背面）、`36_body_base_asset_entry.png`（资产入口）。**局限**：这是裸体素体，不含衣服/头发/鞋，头部也没有五官细节；它的价值是干净的人体拓扑和完整手脚，适合当 Blender 雕刻/绑定底模，不是带妆造的成片资产。**未交付：多视角带衣白模**。Qwen-Image-Edit-2511 + 多角度 LoRA 已能稳定出前/左/后/右四张 1000×1000 全身图（统一裁切、u2net 去影、人物高 900px、补 1024 白底），但 Hunyuan3D 2mv 四版（5–12 步 / cfg 1.0–5.0 / threshold 0.6–0.8 / octree 256–320）最好也只有 104k–201k 面，主体表面密集针孔、裙侧仍有缺口；原始网格 **18,603 个连通块**，保留最大块能去垂条但去不掉主体针孔，`trimesh` 体素 `fill()` 补洞会变成橘皮，Open3D 泊松重建未装成。该链路判定未过质量门，不进 UI，避免交付带洞白模；带衣需求继续用现有「🗿 全身 3D 白模」。
- **人体素体 + 服装分层白模（#127，2026-12-01）**：用户拍板走「以 SAM3D 素体为底模、在其上生成可分离衣层」，不再修多视角 MV 针孔。**核心模块** `backend/app/services/garment_layers.py`：以素体当底模，程序化建 15 个独立节点——`body_skin / shirt / shirt_pocket / apron_waist / apron_skirt / apron_pocket_L/R / apron_bow_loop_l/r / apron_bow_knot / apron_bow_tail_l/r / shoe_l/r / hair`。**第一版“沿 vertex_normals 外扩”已废弃**：素体 17,783 顶点里有 **490 个零法线**、约 15% 躯干法线朝内，外扩后身体从衬衫/头发里穿出，加厚到 35mm 仍有胸口/肩部破洞。**第二版改为闭合体块**：衬衫用平滑椭圆截面重衣身 + 领口 + 短袖（短袖按肩到臂的斜度做 4 级截面，前/后包住手臂）；蓝围裙腰头 + A 字及膝裙身 + 两个参数化前口袋；蝴蝶结弃 torus，改两片压扁球 + 结球 + 布带盒；白鞋按实际脚部顶点做 3D 凸包（阈值跟脚底/身高走，不再写死 y<0.095），X/Z 放大 1.13/1.10；短发改 `icosphere(subdivisions=4)` 双层闭合壳（8mm 发缘、前脸/下颌裁切后封边），并对外层脸面做保边拉普拉斯平滑，压掉 SAM3D 碎面片的锯齿。衣层坐标不再写死给 1.662m 素体：`_body_frame()` 取实际身高/脚底/躯干锚点，`_fit_garments()` 只变换衣层、按身高缩放并跟到躯干中心；鞋层本身按实际脚型建、不二次变换。导出前 `_validate_layers()` 逐层检查边界边，任一衣层带洞直接报错；`build_layers()` 先写 `.tmp.glb` 再原子替换，避免半截 GLB。**服务/API**：`generate_character_layered_mesh()`（角色无素体时任务内自动先跑 SAM3D，再分层）、`latest_character_layered_mesh()`；`POST/GET /api/characters/{cid}/layered-mesh`、`GET /api/characters/{cid}/layered-mesh-file`，任务类型 `character_layered_mesh`，任务记录写 `project_id` 并对同角色同类型的 pending/running/paused 任务去重，资产仍落 `AssetImage(kind="white_mesh")`、meta 记 `layered_mesh=True / body_mesh_id / layer_names / layer_count`；角色资产项新增 `layered_mesh_id`，`white_mesh_id` 同时排除 `body_base` 与 `layered_mesh`。meta 端点会校验文件是否存在，丢失时返回 `has:false` 并给 `reason=asset_file_missing`，不再让前端拿着死链。**前端**：角色卡新增「👕 分层服装白模 / 环绕分层白模」，`MeshViewer` 加 `meshKind='layered'` 分支，按节点名给 PBR 染色（白衬衫 / 蓝围裙 / 白鞋 / 深棕短发 / 肤色素体），并加「只看衣层 / 显示素体」显隐切换；线框/素体状态存 `wireRef/skinRef`，GLB 加载完成后按 ref 重放，避免“加载中点按钮不生效”；SSE 完成刷新覆盖三类角色网格任务，资产卡自动重取 `layered_mesh_id`。**实测**（项目 5 / 角色 4 林小满）：任务 **#507 `done`**，asset **119**，**58,670 面 / 28,701 顶点 / 1.0MB / 15 层**；除 `body_skin` 外 14 个衣层全部 `watertight=True`，`hair` 7,424 面闭合壳；1.08 倍身高 + 0.1m 平移的模拟素体也能正常生成（15 层、58,788 面、鞋/发/衣随之贴合，不再因写死阈值空点崩溃）。UI 打开视口显示白衬衫、蓝及膝裙、两个口袋、蝴蝶结、白鞋、深棕短发，隐藏素体后衣层仍完整，页面 **0 pageerror / 0 个 ≥400**；慢加载 1.5s 时点击「只看衣层」，加载完成后素体仍保持隐藏。实拍见 `37_layered_asset_entry.png`、`38_layered_viewer_front.png`、`39_layered_viewer_layers.png`。**局限**：这是分层体块原型，不是布料解算——短袖已收窄但仍偏程序化筒袖、没有布料褶皱，围裙偏直筒，头发是闭合 bob 壳、脸部保留底模弱五官（碎面已平滑）但没有表情驱动；适合 Blender 里继续雕刻/绑定/拆层，不是可渲染成片资产。多视角带衣重建仍不接 UI，#126 的「全身 3D 白模」保留作兜底。
- **四肢可读性优化（#128，2026-12-02）**：用户反馈“白模人物四肢特征不明显”。先做纯素体三视图排查：素体本身肩/上臂/前臂/手/大腿/膝/小腿/脚都在，但手在 y≈0.84，前臂从 y≈1.23 垂下，手与胯在 y0.82–0.88、x0.12–0.20 连续分布（肩到手测地中位 0.548–0.551m、肩到胯 0.558–0.563m），从肩部做测地选臂无法避开胯；同时围裙半宽 0.234m，手 x≈0.20 被裙身挡住，短袖半径 0.078m 又偏泡泡袖，腿/鞋同色对比弱。**最终方案**：`_pose_arms()` 只做 X 向外平移，权重 `clamp((|x|-0.096h)/(0.021h))*clamp((ymin+0.596h-y)/(0.072h))`，最多外移 0.054h（1.662m 素体约 9cm），肩/上臂几乎不动、手落到裙外；短袖四截面半径从 `0.060/0.078/0.078/0.072` 收到 `0.048/0.053/0.053/0.049`，下摆提到 y1.245；`_pose_feet()` 在 y0.40→0.30 过渡、把左右脚各外移 2.2cm，鞋帮从 10.5cm 降到 7.8cm，露出脚踝；前端分层视口初始相机从 `(+2.6,+1.6,+3.4)` 改为近正面 `(+1.2,+1.6,+3.9)`，正面能同时看到两条手臂和两只鞋。**已否决并回退**：14° 整臂旋转会把胯/肘拧成鼓包、手变爪状；3° 双腿髋部外展会在大腿连接面撕出竖直薄片、脚交叉。**实测**：任务 **#507 `done`**，asset **119**，**58,670 面 / 28,701 顶点 / 1.0MB / 15 层**；除 `body_skin` 外 14 层 `watertight=True`；`body_skin` X 范围 `-0.305~0.291m`，手已在围裙轮廓外；UI 视口 `0 pageerror / 0 个 ≥400`。**局限**：手仍是 SAM3D 低模指形碎面，近看偏“爪状”，只保证全身视口可辨认；腿仍保持自然并拢站姿，膝部被及膝裙挡住，未做腿部外展；短袖是程序化筒袖，没有布料褶皱。
- **Blender 式 3D 白模：深灰 Solid 视口 + matcap 黏土 + 角色全身重建（#125，2026-12-01）**：用户一句「类似于 blender 的 3D 白模」，同时改观感和体块。**视口**从原来的深色游戏风/浅灰棚拍两版都不对——浅灰版白底白模、过曝把阴影洗掉；最终改成 **Blender Solid 观感**：`#2b2e34` 深灰背景 + 轻网格地面 + **程序生成 256×256 MatCap**（`MeshMatcapMaterial`，左上高光 `(86,70)`、右下冷灰阴影 `(188,196)`、底色 `#8e949d`），不看场景灯、只看法线，转到背面也读得出体块；曝光 1.05、环境强度 0.55，阴影/接触暗部保留。**几何**从「只有头」升级为**角色级全身白模**：新增 `POST/GET /api/characters/{cid}/white-mesh` 与 `GET /api/characters/{cid}/white-mesh-file`，任务类型 `character_white_mesh`。重建输入不是镜头近景，而是**角色设计板中间那一整身**：按设计板「左服装细节 / 中整身 / 右头部」版式裁中列（29%–74%），u2net 去掉羊皮纸底、刷纯白、按非白 bbox 补方形——这一步是关键，直接把纸纹/小图/标注挡在网格外。之后走同一条 `hunyuan3d_shape.json`（3072 / octree 256 / 20 步 / cfg 8），减面到 12 万面，落 `AssetImage(kind="white_mesh")`，meta 带 `entity_type=character/entity_id`，资产页角色卡读 `white_mesh_id`。**前端**：`MeshViewer` 增加 `characterId` 分支（拉角色接口、错误文案分开），资产编辑弹窗角色卡新增「🗿 全身 3D 白模 / 环绕全身白模」，生成入队后回任务栏，完成后一键开环绕视口；角色全身的初始相机距离缩到 0.84 倍，整身入画不切头。**实测**（项目 5 / 角色 4 林小满）：任务 **#495 `done`**，约 4 分钟，asset **107**，`p5_c4_mesh_00002_.glb`，**110,126 面 / 52,133 顶点 / 1.9MB**；资产页按钮显示「🗿 环绕全身白模」，视口 canvas **1118×726**，拖动前后画面不同（orbit 真生效），页面 **0 pageerror、0 个 ≥400**；原镜头级 s1 视口仍正常（头肩模型 12 万面 / 2.1MB）。**局限**：单图只有正面信息，背面/手部/鞋底是按轮廓推的，脸是平的、没有五官细节；适合机位/站位/体块 previz，不是可渲染资产；设计板必须是「中列整身」版式，单人立绘会走整图。实拍见 `docs/screenshots/32_fullbody_mesh_viewer.png`（全身正面）、`33_fullbody_mesh_side.png`（环绕到侧面）；镜头级新版视口见 `29/30/31`。
- **可环绕视口的真 3D 白模：单图重建 GLB + Three.js 轨道相机（#124，2026-12-01）**：用户验收 #123 后明确否掉"二维灰模图"，要**能转着看的真 3D**。链路：`2D 白模/首帧 → u2net 抠人刷纯白 → Hunyuan3D 2.0 单图重建 → 减面 → GLB → 浏览器 WebGL 视口`。**权重**：Hunyuan3D 2.0 DiT fp16（4.59GB）与 u2net（176MB）均从 hf-mirror 下载到本机，ComfyUI 直接识别、无需重启。**工作流** `backend/workflows/hunyuan3d_shape.json`（API 格式，按官方模板手写）：`ImageOnlyCheckpointLoader → LoadImage → CLIPVisionEncode → Hunyuan3Dv2Conditioning → EmptyLatentHunyuan3Dv2(3072) → ModelSamplingAuraFlow(shift 1) → KSampler(20 步 / cfg 8 / euler / normal) → VAEDecodeHunyuan3D(octree 256) → VoxelToMesh(surface net / 0.6) → SaveGLB`；`SaveGLB` 的 UI 输出键是 `3d`，adapter 的产物 key 同步补上，否则 GLB 下载不回来。**一处必须抠图的根因**：2D 白模底是 `#f3f4f6` 浅灰而不是纯白，Hunyuan3D 把整块背景当实体，重建出"头肩浮雕 + 一圈矩形噪点背板"，侧/后视是一块平板；改为 u2net（onnxruntime CPU，320×320 约百毫秒）输出 alpha、合成纯白底，背景不再进网格，绕到背面是完整的后脑/发体块，背板消失。**产物**：`AssetImage(kind="white_mesh")`，`file_path` 指向 GLB、meta 记面数/顶点/字节/输入图，无需新表；原始 65 万面约 11MB，`trimesh + fast-simplification` 迭代减到 **12 万面 / 2.1MB**（顺带修掉 `getattr(m,"faces",[]) or []` 对 numpy 数组做真值判断、异常被吞导致减面从未生效的旧 bug）。**API**：`POST/GET /api/shots/{sid}/white-mesh`、`GET /api/shots/{sid}/white-mesh-file`（`model/gltf-binary`）、`GET/POST /api/episodes/{eid}/white-meshes`（整集索引/批量补缺，串行派发）。**前端**：新增 `MeshViewer`（Three.js 0.170，`WebGLRenderer + OrbitControls`，主光/辅光/轮廓光 + 阴影地面 + 网格），左键环绕、滚轮缩放、右键平移，按钮「线框 / 自转 / 复位 / ⬇ GLB / 关闭」，默认不自转（避免一开窗把背面转到正面）；GLB 只有 `POSITION` 没有法线，遍历时 `computeVertexNormals()` 补算，否则 `MeshStandardMaterial` 全黑。分镜页镜头卡 `🌐 3D`（有网格直接开、没有则派任务并轮询 `GET /tasks/{id}`），画布页工具栏「🌐 补 3D」、侧栏每镜 `3D`、白模节点迷你按钮 `🌐`，双击白模节点有网格即开 3D 视口。**实测**（Playwright + 本机 Chrome + 8G RTX 4070 Laptop）：s1（shot 15/ep61/project 5）单镜裸跑 211s、任务约 3 分钟，产出 asset 105、**120,000 面 / 56,649 顶点 / 2.0MB**；分镜按钮显示 `🌐 3D ✓`、视口 canvas 1118×726、拖动前后画面不同（orbit 真生效）、线框/复位/Esc 正常；画布节点 33→34、双击开视口、Delete 恢复 33；页面 **0 pageerror、0 个 ≥400 响应**。局限：单图重建没有真实背面信息，背面是按正面轮廓推的体块，适合检机位/占位，不是可渲染资产；近景镜只重建到人物头部，不带肩部以下。实拍见 `docs/screenshots/29_3d_white_viewer.png`（侧后视角）、`30_3d_white_wireframe.png`（线框）、`31_3d_white_canvas.png`（画布入口）。
- **镜头级 3D 白模 previz：首帧→无贴图灰模，检机位/构图/站位（#123，2026-12-01）**：用户一句「增加3D白模」，按"镜头级 previz"落地——**不新建场景、不重画构图**，直接拿每镜已有首帧做 SDXL img2img，洗掉贴图/色彩/材质，只留体块、机位、构图和人物占位，用来检查场面调度，也给下游视频/美术一个结构参考。**生成口径**：`refine_img2img.json` img2img 链，底模强制 `img_realvisxl`（通用 `pick_model("scene","low")` 会被项目动漫风格锁选到 AnimagineXL，出图带线稿味），`ImageScale` 按首帧原始宽高、`crop=disabled`，`KSampler` 26 步 / cfg 5.5 / **denoise 默认 0.74**（API 可传 0.35–0.95 调）；正向锁 `3D previz white model render / untextured matte clay / uniform light grey surfaces / simplified blocky massing` + 本镜英文景别机位（复用 `_en_size`/`_en_angle`）+ 场景英文环境词（复用 `_scene_env_tokens`）+ 有人物时 `featureless grey mannequin stand-ins, keep blocking`；负向压 `color / painted texture / skin texture / hair strands / photorealistic / anime / cel shading / text / arrows / labels / design sheet / watermark`。出图后再做一道 `_whitewash()`：转灰度 + 冷灰双色映射，保证即便底模回色也一眼是白模。**产物落库不新增表**：沿用 `AssetImage`，`kind="white_model"`，`meta_json` 记 `{shot_id, shot_idx, episode_id, source_frame, denoise, model_key, white_model:true}`，文件写在 `data/projects/<pid>/shots/p<pid>_s<idx>_white_*.png`，**不覆盖首帧、不动镜头卡字段**。**接口**：`POST /api/shots/{sid}/white-model`（无首帧直接 400「先出首帧」）、`GET /api/shots/{sid}/white-model`（`has/asset_id`）、`GET /api/shots/{sid}/white-file`（`no-store`）、`GET /api/episodes/{eid}/white-models`（整集 shot→最新白模索引）、`POST /api/episodes/{eid}/white-models`（批量补缺：已有白模/没有首帧的跳过并回 `skipped` 原因）；任务类型 `white_model` 已进 `_run_bg` 分发与任务栏中文描述「镜头 sX 3D 白模（previz）」。**前端两处入口**：① 分镜页镜头卡「🖼首帧 / 尾帧」旁新增 `🧊 白模`——无白模时派任务，已有白模时点开看大图；顶部批量条新增 `🧊 补白模`（只补缺，不重复烧卡）。② 无限画布新增节点类型 `white`（标签「白模」、250×392，与首帧同尺寸），分镜侧栏每镜可加、工具条 `🧊 补白模` 整集补缺，节点 `↻` 在画布内重出白模；`✨铺满素材` 会把已有白模一起铺上，并自动连 `首帧 → 白模 → 视频` 三条线；双击节点走与首帧同一套图片预览，Esc 关闭。**实测（Playwright + 本机 Chrome，页面 `?stage=canvas&project=5`）**：任务 #489（s1，0.74，480×832）/ #490（s2，0.74）/ #491（0.82）/ #492（0.78）全部 `done`；s1 白模把头肩结构、发型体块、衣领走向完整保留（对照原首帧仅丢色彩与线稿），s2 在 0.82 更"黏土"但衣领细节会漂、0.74 更贴原设定，故默认取 0.74；画布侧栏点「白模」节点数 **33→34**、双击预览 `img.complete && naturalWidth=480`、Delete 删回 **33**，`GET /api/episodes/61/white-models` 返回 2 条，页面 **0 个 `pageerror`、0 个 ≥400 响应**；分镜页批量条出现「补白模」、s1 单镜按钮显示「🧊 白模 ✓」。**顺带修**：镜头卡 `{s.needs_end_frame && …}` 在 `needs_end_frame=0` 时会把数字 **0** 渲染到按钮行，改为 `!!s.needs_end_frame`。**注意**：本轮改后端路由 + 前端页面，需**重启 8766 + 重新 `npm run build`（硬刷新）**；批量白模是串行烧卡（SDXL 一次加载后每张约 40–60s），建议先补关键镜。实拍见 `docs/screenshots/25_white_model_canvas.png`（画布白模节点）、`26_white_model_preview.png`（双击大图）、`27_white_model_storyboard.png`（分镜按钮与批量化入口）。
- **无限画布：项目素材自由编排 + 连线 + 布局持久化（#122，2026-11-30）**：左侧导航「分镜」与「配音」之间新增 **画布** 页，一个项目一张可平移/缩放的无限画布，把资产图（角色/场景/道具最新一版）、分镜首帧、镜头视频、本集成片、便签都摆上去，节点可拖、可连线、可双击预览，布局随项目存盘。**后端**：`ASSETS_ROOT/<pid>/canvas.json` 与项目目录同生共死（删项目自动清），`GET/PUT/DELETE /api/projects/{pid}/canvas`；PUT 收 `{nodes,edges,view}`，闸门 `800 节点 / 1600 连线 / 4MB`，`json.dumps(ensure_ascii=False)` 写 `.json.tmp` 后 `replace` 原子落盘；GET 对缺失/坏 JSON 回空画布不报错。**前端**（`App.jsx` 的 `CanvasPage`，不引第三方画布库，bundle 只 +0.7KB gzip）：空白拖拽平移、滚轮以指针为中心缩放 12%–400%（`passive:false`）、拖动节点、点选、`🔗` 起点→点目标建边（禁自连/去重）、点连线删除、Delete/Backspace 删选中（输入框内不触发）、双击空白建便签、双击节点体放大预览（图/视频）、双击标题改名、Esc 取消连线/关预览；工具栏「适配视图 / 100% / ✨铺满素材 / 删除选中 / 清空画布（两次点击确认）/ ↻刷新缩略图」；右栏资产页签可逐个加节点，分镜页签按集切换、每镜首帧/视频直接加节点，节点条上 `↻`/`▶` 可在画布内派发重出首帧/视频任务（进全局任务栏）。`doc` 变化防抖 700ms 整图 PUT，右上角显示「保存中/已保存/保存失败」。**这轮实测修掉四个自己写出来的坑**：① 滚轮监听挂在 `[]` 依赖上，而 stage 要等 doc 载入才挂载，首次永远绑不上 —— 改依赖 `[doc === null]`；② 铺满用 `4列×360/320` 固定网格，392 高的首帧互相压住 —— 改货架式排布（列宽 372、列高上限 1480、间距 26），并按「类型+引用 id」去重，重复点只提示不叠加，同镜首帧→视频自动连一条线；③ 节点 `setPointerCapture` 把后续 click/dblclick 的 target 重定向到节点根，导致「双击标题改名 / 双击画面预览」分不出来 —— 去掉捕获改 window 级 pointermove/up，拖出画布照样跟手；④ 成片按钮读的是 `exStatus.final`，接口实际字段是 `final_ready`，成片节点一直加不上。**实测（Playwright + 本机 Chrome，页面 `?stage=canvas&project=5`）**：干净画布 → 点「铺满素材」得 **33 节点（资产 8 + 首帧 12 + 视频 12 + 成片 1）/ 12 条自动连线**，重复点提示「素材都已在画布上」；滚轮两档 **58% → 317%**；首帧/视频/成片双击分别开出图片预览与可播放视频预览，Esc 关闭；双击标题改名「s1 首帧（雨夜进门）」、Delete 删 1 个视频节点（33→32，对应连线同步消失 12→11）、双击空白建便签并写入正文，2 秒后 `GET` 回读 **33 节点 / 11 连线**、便签正文与改名全部落盘，页面 0 个 `pageerror`、0 个 ≥400 响应；接口层另跑 `PUT {2节点/1连线/0.9 缩放}` → `GET` 回读一致（431 bytes）、`DELETE` 清空正常。**注意**：后端新增了路由、前端新增了页面，必须**重启 8766 + 重新 `npm run build`**（或硬刷新）才看得到；画布只存排版态（节点类型 + 引用 id + 坐标 + 连线），不复制产物文件，重出图后缩略图靠 `↻` 或 `&t=` 刷新。页面实拍见 `docs/screenshots/24_infinite_canvas.png`。
- **守护自愈：冷启动静默卡死强杀重拉 + 崩溃 2 分钟回拉；全流程进度不再被内层任务覆盖（#121，2026-11-30）**：E2E 冒烟跑完后用户要求先修这两条。**① ComfyUI 冷启动卡死没有自愈**——实测冷启动会卡在 ComfyUI-Manager 的 GitPython 阶段，启动日志 14–16 分钟一行不出、8188 一直不监听，而 `ensure()` 只要看到进程在就永远返回 `starting`、900 秒冷却又压着不重拉，只能人工点重启。现在补一条判定：进程在 + 距拉起 ≥90s + 启动日志连续 210s 无输出 + 8188 未监听 → 判「启动卡死」，`taskkill /F` 后按最新参数重拉（`restarting-stalled`）；连爆 3 次自动停手（`stalled-giveup`）并提示手动重启，避免在同一个坏节点上无限循环。顺带修两个真 bug：`listen_present()` 原来用 `text=True` 读中文 Windows 的 netstat（GBK 表头按 UTF-8 解码直接抛 `UnicodeDecodeError`，读取线程炸掉、stdout 为空），于是「端口在监听」永远判 False，改为按字节匹配 `LISTENING` 后实测 True；`netstat`/`taskkill` 改走 `C:\Windows\System32\...` 绝对路径（本机 PATH 缺 System32，裸命令直接找不到）。另外把「进程已经没了」的恢复从 900 秒缩到 **120 秒**（8G 上 H3 采样 OOM 打死进程后，原逻辑要空等 15 分钟才重拉，任务一直挂 `running`、GPU 空转），15 分钟内崩 ≥3 次才退回 900 秒长冷却防崩溃循环。**② 全流程进度被内层覆盖**——`pipeline_service._run_step` 把编排进度按 1/N 推进，内层 `generate_shot_video` 却拿同一个 TaskRecord 刷自己的 0–1，于是视频阶段 UI 长期停在 30%（实测重跑前 10 分钟一动没动）。现在 `queue.update_progress` 支持**外层进度区间**：首帧/视频/TTS/合成/转场在 await 子协程前 `push_progress_scope(base, span, label)`、结束 `pop`，内层进度被映射成 `base + span * p`（支持多层嵌套、只增不减），stage 前缀拼外层标签变成「[全流程] 视频 s11（1/3） · vid_h3_turbo 采样 2/4」。另有两条配套：**步数按实际待办算**（原来固定 `len(shots)`，一集 12 镜只差 1 条视频时那条视频只占 1/14≈7%；现在按「缺首帧 + 缺视频 + 转场 + TTS + 合成」计，视频段独占 1/3），**接 ComfyUI `/ws` 采样步事件**（`comfy.run(on_progress=...)` 把 `progress.value/max` 从 0.30 递进到 0.85；`websockets` 随 `uvicorn[standard]` 已装，requirements 显式补一行）。**实测**：桩测覆盖 卡死判定（age 600s/quiet 300s → restart 恰好 1 次）、正常启动中（100s/60s → `starting` 不打断采样）、非我方进程（pid 不匹配 → 不杀）、连爆 3 次后 `stalled-giveup`、`up` 后计数清零；进度区间映射 0.25+1/12×0.5 = 29.2%、嵌套 0.5+0.2×(0.5×0.8) = 58%、内层回退不倒退。真机 E2E：清空第 11 镜视频后重跑 `POST /api/episodes/61/full-pipeline`（任务 **#488**），进度实测 **10.0% → 14.6%（采样 1/4）→ 19.2%（2/4）→ 23.8%（3/4）→ 28.3%（4/4）→ 70.0%（合成成片·拼接 12 段）→ 100% done**，`failed` 0 项、`tts.lines=2`、`export.segments=12/subtitles=2/duration=54.88`、`final_ep61.mp4` 8.51MB、镜头 25 重新落地 `p5_s11_video_00002_.mp4`；守护侧同时遇到一次真崩溃（06:12 采样中进程消失），自动拉起后 06:17 恢复 `state=up`、冷启动日志持续有输出。**注意**：改的是后端，要重启 8766 才生效；`on_progress` 只在单镜视频/批量/全流程挂，ComfyUI 版本过老没有 ws 时静默跳过，不影响出片。
- **ComfyUI 用户工作流清库 + 接入两个更强本地流程（#120，2026-11-29）**：用户工作流目录里堆了 833 个 JSON（含大量云端/Token 节点模板，误点就会偷偷调 API 花钱）。**清理**：脚本递归遍历每个 JSON 的任意层级（含 `.app.json` 的 subgraph/definitions）收集 `type`/`class_type`，命中品牌节点（Claude/OpenAI/Gemini/Kling/Runway/Minimax/Hailuo/Veo/Vidu/Tripo/Topaz/WaveSpeed/BFL/Seedream/Seedance/ElevenLabs/ComfyCloud…）或文件名 `api_*`/`*_api.json`、或节点入参含 `api_key`/`auth_token` 即判云端，另删同 stem 的预览 webp；**497 个云端/Token 工作流 + 573 张预览**先整份备份到 `backend/data/backups/comfy_user_workflows_cloud_20261129_204655/` 再删除，剩 336 个全本地工作流，二次复核残留 **0**（Hunyuan3D 这类本地模型节点曾被第一版正则误判，已按"节点名品牌命中"重写规则）。**接入**：从剩下的本地工作流里挑出两处真升级，全部自写 API 格式模板 + 注册表档位，不改默认链路：① **`img_qwen_2512`（Qwen-Image 2512 FP8 + Lightning 4 步蒸馏 LoRA，`workflows/char_portrait_qwen_2512.json`）**——底模 19.07G + Qwen2.5-VL 7B TE 8.74G + 专用 VAE，4 步出图（原 Qwen-Image 2.1 档 25 步），`auto: false` 只在面板显式点选时生效，避免 19G 底模被自动选档拖进批量任务；② **`up_seedvr2_3b`（SeedVR2 3B FP8 修复式放大，`workflows/upscale_seedvr2.json`）**——原放大是 ESRGAN 4x 纯像素插值（人脸/发丝一放大就糊），SeedVR2 走扩散修复，短边 2 倍（1024–2048，上限 4096）且 tiled 编码/解码，8G 卡可整载。后台配置面板新增 **「放大引擎」** 下拉（`models.upscale_model`：auto=ESRGAN 秒级 / up_seedvr2_3b=修复式分钟级；`POST /api/upscale-image` 也支持 `engine` 逐次覆盖），`_model_options` 新增 `upscale` 分组，放大档不再混进「生图」下拉。**顺带修一个静默降级 bug**：`pick_model` 的 `auto: false` 过滤原来排在面板 override 之前，导致"面板选了 auto:false 的档"被直接丢掉、静默退回旧默认档——现在过滤只作用于自动挑档，override / `defaults` 先匹配。**实测（静态校验 + 重启后端后接口复核）**：`compileall` 全绿、两个新模板 `class_type` 与入参逐字段对齐 `GET /object_info`（未知类 0、未知字段 0）、`apply_overrides` 覆盖链（`positive_text/negative_text/EmptyLatentImage/KSampler.seed/各 Loader`）全部命中，LoRA/SeedVR2 DiT/VAE 权重都在节点的可选列表里；`pick_model("portrait")` 在 override=img_qwen_2512 时返回新档、无 override 时仍是 img_qwen_image；`_model_options()["upscale"]` = [auto, up_seedvr2_3b]；`npm run build` 通过。重启 8766 后端后 `GET /api/settings` 实测返回 `options.upscale = [auto, up_seedvr2_3b]`、`options.image` 含 `img_qwen_2512`，`config.models.upscale_model = auto`（读写链路通，面板下拉可选项到位）。**重启的副作用已处理**：#466 被启动收尸标为 `interrupted`，随即 `POST /api/tasks/466/retry` 续跑成功（`running`，ComfyUI 队列 1 running + 1 pending）；重启前那条双帧镜的采样残留在 ComfyUI 队列里（日志 `2/4` 步、单步 1575s、还需约 52 分钟），后端已不认领、产物落不进镜头记录，先 `POST /interrupt` + `POST /queue{"clear":true}` 清掉再重派，GPU 不做无用功。视频侧本地新工作流（WAN2.2 5B TI2V、14B 双向 fp8）未接入——权重不在本机，且 8G 上跑不过现有 wan21 480p + 4 步 LoRA 的 108s/条。
- **全程序审查：任务轮询靠"猜"导致界面永久卡在"进行中"、拆解状态拿旧结果冒充新结果、缺尾帧请求直接 500（#119，2026-11-29）**：用户要求"检查整个程序，如发现 bug 则修复"，本轮把 41 个 py 文件全量编译、120 个后端路由与 88 个前端调用对账、46 个 GET 接口逐个冒烟、DB 里 shots/asset_images 的文件路径逐条验存在性，然后逐条修。**修复四条**：① **前端按 task_id 精准轮询**——旧代码用 `/tasks?limit=1/3/5` 列表去"找"自己刚提交的任务：批量镜头一开、新任务把老任务挤出前 N 条，列表里就查不到，界面永远停在"进行中"、按钮永久灰掉（`go()` 的 3 秒定时器也不会停）；服务重启把任务标 `interrupted` 时同理，因为只认 `done/failed`，会一直空转到超时。现新增 `GET /api/tasks/{tid}`（单条查询），`go()/waitTask()/pollTask()` 三处改为按 `task_id` 查，并把 `interrupted/cancelled/paused` 统一视为终态——该提示"被中断，可点继续"就提示，该解锁按钮就解锁；任务记录被清理（404）时也停止轮询而不是无限等。② **拆解状态不再用旧 done 冒充本次结果**——`GET /episodes/{eid}/breakdown` 旧逻辑"先找最近一条 done，找不到才看 failed"，重拆被服务重启标成 `interrupted` 后，接口会返回更早的 done，前端立刻显示旧候选、看起来像新拆解成功；最新失败也永远看不到原因。改为**以最新一条终态任务为准**：状态与 error 取最新任务，候选结果仍取最近 done（失败不清空已有成果），前端把 `running/pending/none` 之外一律按终止处理并弹出原因。③ **缺尾帧/缺视频的文件接口从 500 改回 404**——`/shots/{sid}/frame-file?which=end`、`/shots/{sid}/video-file` 原来写 `Path(s.end_frame_path or "")` 再 `if not p or not p.exists()`：`Path("")` 其实是当前目录 `.`，`exists()` 恒真，于是"本镜没有尾帧"时把目录交给 `FileResponse`，抛 `IsADirectoryError` → 500（实测改前 `?which=end` 返回 500）。改成先判原始字符串空、再用 `is_file()`，并补上 `Cache-Control: no-store`（与 #116 同一条口径，防镜头 id 复用后吃旧缓存）。④ **任务描述补漏 + 耗时文案纠正**：分发字典里 `text_edit` 一直能跑，但任务栏缺中文描述，显示裸类型名；另外把「约 2-4 分钟/条」这类文案改成「单条 30-60 分钟，低显存换页，无总时长上限」——#118 已取消墙钟超时，界面却还在暗示 2-4 分钟，用户只会以为卡死。**实测**：`GET /api/tasks/466` 200、`/api/tasks/999999` 404；改前 `/api/shots/1/frame-file?which=end` = 500，改后 404，`/api/shots/9/video-file` 未出片也 404；46 个 GET 冒烟 0 异常、路由对账无对不上的调用（只剩 3 处动态 `kind/action` 拼接属正常）、DB 首帧/尾帧/视频/资产图路径 0 缺失、`compileall` 全绿、`npm run build` 通过；重启后端后 `#466` 一键全流程继续按 s8→s14 续跑（ComfyUI 队列 1 running）。**注意**：改的是后端接口与前端轮询，必须**重启后端 + 硬刷新页面**才生效；`interrupted` 任务不会自己续跑，要在任务栏点「继续」。
- **视频生成取消墙钟超时：8G 卡跑 14B 双帧镜被 2400s 掐死（#118，2026-11-29）**：一键全流程跑到第 8 镜（首尾双帧、WAN2.1-I2V-14B fp8）时，ComfyUI 日志里第 1 步 5 分 22 秒（含 15.6GB 底模 staged）、第 2 步 **977 秒/步**，全程已 41 分钟——正好撞上 `comfy.run(..., timeout=2400)` 的 40 分钟硬上限，adapter 到点就 `_abort_prompt` 主动 `interrupt`（`/history` 里能看到 `execution_interrupted` 落在 node 113 KSampler），于是"最需要耐心的低显存镜"反而永远拿不到片，剩下的镜头也一条条跟着超时。**根因**：超时用的是墙钟时间，不区分"慢"和"死"；8G 显存 + 15.6GB 底模要靠 dynamic VRAM 每步换入换出，几百秒/步是正常速度，墙钟超时等于把它判成死。**修复**：① `ComfyUIAdapter.run` 的 `timeout<=0` 语义改为**不设总时长上限**（`deadline=None`），视频两处调用（单镜 i2v、转场双帧）改传 `timeout=0`；② 不吃总超时不等于放任卡死，补两层收场判定——「轮询连续失败 60 次」判 ComfyUI 失联（原有）、新增「队列里已经没有这个 prompt 且 history 也落空」连续 3 轮判任务丢失（进程重启 / 队列被清），命中直接报错并收尾，不占 GPU 空等；③ 界面上的「推理中（8G 显存约 2-4 分钟/条）」仍保留，但不再代表会不会被掐；④ 排障时另外挖出一个同源坑：双帧模板 `node111 LoadImage` 的默认值是 **`{{END_IMAGE}}` 字面量**，没有尾帧时旧代码只把 `WanFirstLastFrameToVideo.end_image` 断开、却没替换这个文件名，于是 ComfyUI 日志里出现 `WARNING: No such file or directory: ...\input\{{END_IMAGE}}`，整条镜拿着坏图白跑；现在无尾帧时把 `LoadImage@1.image` 指向首帧（`end_image` 已断开，不会真接尾帧）。**实测**：改前 s8 双帧镜 41 分钟被 interrupt、`shots.video_path` 空；改后重启后端重跑全流程（#465）直接进视频阶段、按 s8→s14 顺序续跑，队列 1 running + 1 pending、不再有 40 分钟倒计时。**注意**：不设上限后，一条极慢的镜会长时间占住 GPU（串行调度下后面镜头只能排队），需要中途停时用界面取消或清 ComfyUI 队列，别靠超时。
- **一键全流程只补首帧不出视频 + 首帧吃进角色设计图版式（#117，2026-11-29）**：点「一键全流程」后任务面板只剩 `tts`/`export` 两条失败，**没有任何视频失败项**，14 张首帧全部重出了、视频一条没出；而且首帧画面是「羊皮纸底 + 红色边框 + 大脸居中 + 左右两团不可读手写标注 + 指向箭头」——正是**角色定妆板的设计图版式**被搬进了镜头。**根因三条**：① `pipeline_service.full_pipeline` 一进函数就一次性算 `no_video = [s for s in shots if _ok(s.first_frame_path) and not _ok(s.video_path)]`，此刻镜头的 `first_frame_path` 还是拆解时写入的陈旧路径（文件早被删了），`_ok()` 全为假 → 视频待办当场清空；之后才逐镜补首帧，补出来的新图**永远进不了已冻结的列表** → 视频循环 0 次迭代，任务摘要里连 `videos` 键都没有，「没有视频生成进程」就是这么来的；② `shot_service._face_crop_path()` 的缓存 key 写成了 `abs(hash((...)))[:12]`——对 int 取切片抛 `TypeError`，被外层 `except Exception: return ref` 吞掉后**自 2026-11-27 起这个函数从未真正裁过脸**，IPAdapter 一直吃的是整张 307×277 定妆板裁图（自带羊皮纸底、相邻手写标注、指向箭头），脸是锁住了，可把版式一起锁进了首帧；③ 场景锚图 `_scene_anchor` 只认 `meta.design_sheet` 判设计图，而场景设计图的 refine 衍生图（`p4_refine9_00001_.png`，asset id 12）meta 只留了 `polish_strength/refined_from/...`、没继承 `design_sheet` → 被当成"普通成图"以 0.3 权重喂进场景 IPA 槽，版式再叠一层。**修复**：① 全流程改成分段统计——首帧阶段跑完 `db.expire_all()` 后重新 `_collect` 统计 `no_video`，有待办就打进度「开始出视频：N 镜（约 2-4 分钟/条）」，`steps_total` 同步按 `no_first+shots+bridge+2` 重算；② 新增 `_is_design_image(db, row, depth)` 三层判定（自身 meta 的 `design_sheet/design_kind/iso_layout` → prompt 文本含 `design sheet/isometric/concept board` → 顺 `refined_from/upscaled_from/from_reference` 追源图，深 4 层），`_scene_anchor` 一律跳过设计图、只收非设计图单张成图，全无则返回 None；③ `asset_service` 的 polish 衍生图 meta 继承 `design_sheet/design_kind/iso_layout`，从源头不再产出"伪装成成图的设计图"；④ `_face_crop_path` key 修正为 `"face_" + str(_h % 10 ** 12)`，裁框从整张收到只剩头肩的窄条 `(0.10,0,0.74,0.70)` 并把最外圈羽化模糊（残字直接糊掉；注意本机 cv2 5.1 已删掉 `CascadeClassifier`，想靠 Haar 找脸走不通）；⑤ 场景槽空着时提示词里只剩中文场景名「ICU 病房」，SDXL 读不懂 → 新增 `_scene_row()`/`_scene_env_tokens()` 取场景资产的英文描述，砍掉 `environment design sheet/design sheet/concept board/one large/warm beige parchment` 之后的部分，非 ASCII 或少于 3 词则空，在特效词之后注入；⑥ `_ipa_gen` 负面追加 `parchment, aged paper, paper texture, handwritten annotation labels, handwritten notes, pointing arrows, color swatches, palette row, layout board, border frame, text, gibberish lettering, watermark`；⑦ 全流程调 `generate_shot_frame` 时写死 `ipa_weight=0.7`（单镜接口默认 0.5），权重越高参考图的画风/纸底越往画面里灌，改成不传、交回 0.5 默认。**实测**：`_face_crop_path` 现在真出 512 缓存图（脸参考只剩头肩，边缘文字糊死）；`_scene_anchor` 对 s1/s2/s10 均返回 `None`、`_scene_env_tokens(s1)='hospital room with medical equipment and beds'`；改前 `p4_s1_first_00001_.png` = 羊皮纸+红框+乱码标注（即用户截图），改后首帧是病房实景 + 干净人脸、画面里没有任何文字（对照 `docs/screenshots/21_frame_before.png` / `22_frame_after.png`，第 3 镜同款 `23_frame_s3.png` 验证同一张脸）；清空本集首帧与视频后重跑全流程，首帧阶段 **6 分 4 秒出完 14/14 张**（每张 25–40s），阶段随即切成「开始出视频」，ComfyUI 队列出现 `vid_wan21_480p` 采样，`shots.video_path` 开始逐条写回——首条 `p4_s1_video_00002_.mp4` 落地为 **832×464 / 16fps / 3.06s（947KB）**，而原 #457 的 summary 里连 `videos` 键都没有（`failed` 只有 tts/export 两条）。**注意**：这只是把"不出视频"的调度漏洞和"版式泄漏"堵住，TTS 仍需要先在界面里给【旁白】/角色锁定音色，否则 `tts` 与 `export` 两步还会各报一次失败；场景设计图的 refine 衍生图现在不再当锚图，纯空镜的环境一致性只能靠英文环境词兜底。
- **资产图串项目：图片地址只有 id，删项目后 id 被复用 + 浏览器吃旧缓存（#116，2026-11-29）**：资产页「传票」卡片显示的是**前几个项目的一张女人镜头图**（图片和标题毫无关系），但库里查 `props#3` 的 `image_ids=[11,14,17]` 完全正常、直接把 `p4_refine14_00001_.png` 打开也是对的传票。**根因是两层叠加**：① `/api/assets/{aid}/file` 只用 `asset_images.id` 定位图片，而这张表的 id 是 SQLite `INTEGER PRIMARY KEY`（无 AUTOINCREMENT），删项目后会从 1 重新编号——项目 1「网络游戏」删掉前，`id=17` 是 `p1_s2_first_00001_.png`（镜头首帧，就是那张女人图），项目 4 建好后 `id=17` 变成了传票微调图，**同一个 URL 先后对应过两张完全不同的图**；② 接口返回 `FileResponse` 时没带 `Cache-Control`，浏览器按 Last-Modified 做启发式缓存、不回来协商，于是页面上一直显示旧字节（旧项目的图）。DB 和文件都没错，错的是「URL 不唯一 + 允许缓存」。**修复**：① 图片地址带项目号 `?p=<project_id>`，后端 `asset_file(aid, p)` 校验 `img.project_id == p`，不属于该项目直接 404（项目 id 自 #112 起用 `counters` 分配、永不复用，于是「同 URL 不同内容」被连根切断）；② 所有资产图响应加 `Cache-Control: no-store, max-age=0` + `Pragma: no-cache`，`/asset-file-by-path`（场景锚图缩略图）同样加；③ 前端三处拼 URL 的地方（资产页卡片、资产编辑弹窗、局部改字弹窗）统一补 `p`。**实测**：`/api/assets/17/file?p=4` 200 且响应 md5 与 `p4_refine14_00001_.png` 一致（`abe0d1ad…`），`?p=1` 返回 404「该图不属于此项目」；Playwright 打开资产页，7 张卡片 `src` 全部带 `?p=4`，传票卡渲染出 1344×768 的纸质传票文书（`docs/screenshots/20_prop_card_fixed.png`）。**注意**：改完后老页面需要**硬刷新一次**（Ctrl+F5）——地址变了，浏览器不会再去读之前那条脏缓存。
- **资产主体词补全：中文名词直接当 prompt，底模按字面瞎画（#115，2026-11-29）**：反馈「传票和黑衣人生成的图有问题，显示的内容不对」——「传票」出的是一口**青铜钟**（带雕花、尺寸标注，像件法器），「黑衣人 A」出成一个**斯文体面的律师/总裁**（西装领带公文包、还是平面漫画风），而剧本写的是「两个身穿黑衣的人影冲进来，手中拿着黑色文件夹」「这是法院的传票」。**根因**：①三个道具的槽位只有 `{"category":"core"}` 一个字段——`subject/details/material` 全空，`assemble_prop_prompt` 只能把**中文名字原样**塞进主体位，Qwen-Image 对「传票」没有强表征，又看到 `prop design sheet + carving + dimension lines` 这套版式词，就照着"一件带雕花的仪式性器物"画成了铜钟；②角色槽位是「设计补全」猜出来的：`identity=lawyer/enforcer、accessories=briefcase`，把剧本里上门逼债的黑衣打手补成了体面律师，配饰也没读剧本明写的「黑色文件夹」；③`rebuild_slots` 的 prompt 只带 `SLOT_GUIDE`，没带 `_PREFILL_RULES`（#111 那套"剧本明写的必须照写、按行为定身份"的规则），重铸时又猜一遍，还是猜错。**修复**：①新增 `_subject_weak()` 判据（空 / 等于名字 / 没有英文词 / 少于 3 个词即视为站不住）；②新增 `_fill_prop_visual()`：主体词站不住时**单独再问一次 LLM**「这件东西在画面里长什么样」，prompt 里带剧本出场片段 + 硬约束「剧本明写的必须照写（法院的传票=现代纸质传唤文书，不得改成木匣/铜钟/法器）、先判断时代、不要画成古代器物」，强制产出 `subject/details/material/purpose/era`；③`prefill_candidates_batch` 与 `rebuild_slots` 两条通道都接上这个兜底，`rebuild_slots` 的 prompt 补进 `_PREFILL_RULES`；④`SLOT_GUIDE["prop"]` 明确 subject 要写成可画描述、禁止把中文名当主体词；`_PREFILL_RULES` 增「角色身份按剧本行为定、配件照剧本写（黑衣人=上门逼债的打手+黑色文件夹）」。**实测**：传票槽位从 `{category}` → `a folded official legal document … red circular seal … slightly creased edges`（era=modern urban），重渲染出的是一张 A4 纸质传票（红章、装订孔、折痕、版式标注全对，`p4_prop3_00002_.png`）；黑衣人槽位改为 all-black 西装+黑衬衫+细黑领带+手拿黑色文件夹，重渲染后是黑西装持黑色文件夹的冷面壮汉（`p4_portrait3_00003_.png`），与剧本一致。修前修后对照见 `docs/screenshots/18_prop_wrong_bell.png` / `18_prop_fixed_summons.png`、`19_hei_yi_ren_wrong.png` / `19_hei_yi_ren_fixed.png`。注：中文小字标注仍是 Qwen 文字渲染的老毛病（正文乱码、标题「传票」可读），要逐字准确需走 MOSS/Ideogram 文字档或「📝 改字」局部重绘。
- **ComfyUI「端口假活」卡死治理：守护只测 TCP，害 6 个资产任务排队 90 分钟（#114，2026-11-29）**：反馈截图里 `#440 生成资产(prop) 推理中 5% 已跑 100 分钟`，`#435~#439` 全部「已中断 5%」，错误分别是「连不上 ComfyUI：等待 900s 仍未就绪」和「轮询连续失败（约 60 次），疑似 ComfyUI 无响应」。**根因**：ComfyUI 那个进程已经连续跑了 12 小时，主循环卡死——8188 端口**仍在 LISTEN、TCP 连接仍然建得起来**，但任何 HTTP 请求（`/system_stats`）都回不来；而`comfy_supervisor.ensure()` 的判活就是用 `port_open()`/`listen_present()` 两个 TCP 层检查，"连接能建"直接返回 `starting`（注释里明确写着「端口还在监听，说明进程活着，等它」），于是守护每 60 秒看一眼、每次都判"还在启动"，从 12:21 一直等到 14:05 都没重启过；`/api/health` 同样被 TCP 骗，前端一直显示 `starting`。连锁后果是 6 个资产任务由 `_heavy_lock` 串行执行，每个任务在 `_await_server` 里各等满 900 秒才判失败，6×15 分钟 ≈ 90 分钟全灭，第 7 个还在原地挂"推理中"。**修复**：①新增 `http_ok()`——真发一次 `GET /system_stats` 要 200，TCP 假活当场识破；②`ensure()` 增加"假活观察窗"：端口在监听但 HTTP 不回包时记 `_hang_since`，连续 **240 秒** HTTP 不通 **且** 启动日志 `_comfy_boot.log` **180 秒**没有任何新输出（ComfyUI 是 `-u` 直出、采样/加载都会刷进度，日志长时间静默就是主循环死了）→ 判定卡死，直接 `restart()`（taskkill + 按最新参数拉起）；忙但日志在写则只报 `starting`、绝不打断采样；③`snapshot()` 用 `http_ok` 判 `up`，健康状态不再被端口骗；④`supervisor_loop` 对 `restarting-hung` 单独打印说明。**实测**：杀掉卡死进程（pid 22388）重启后 `8188/system_stats` 200、队列为空；单跑 `#438 手机` 105 秒 `done`；其余 6 个 `#434~#440` 一起 requeue，**280 秒内全部 done**（每张 40~60 秒，不再有 900 秒空等）；资产库落地 3 角色设计图 + 1 场景设计板 + 3 道具设计板共 7 张（`p4_portrait1~3`、`p4_scene1`、`p4_prop1~3`），另 `#441~#443` 的三张 img2img 微调也 done；桩单测覆盖三种情形——端口假活+日志 999s 静默 → `restarting-hung` 且 restart 只调 1 次、采样中日志活跃 → 只报 `starting` 不重启、真实环境 `snapshot()` 返回 `state=up`。注：Qwen-Image 的中文标注仍有乱码（版式/人物/服装结构是对的，字是模型文字渲染的老毛病），属另一条战线。
- **分镜拆解 JSON 截断抢救 + 进度更新变量遮蔽修复（#113，2026-11-29）**：反馈「第1集分镜拆解」跑到 10% 就 `failed`，错误 `LLM 结构化输出失败: Unterminated string starting at: line 325 column 7 (char 10655)`。**根因两条**：①**输出被上下文上限切断**——拆解是「整集一次 LLM 出一份完整 JSON」，本地 4B 模型把镜头描述写得很长，`chat()` 从来没传 `num_predict`，Ollama 默认一直写到上下文塞满为止，写到 10655 字符处直接截断，JSON 的最后一个 `}` 永远等不到；而 `_extract_json()` 只做"截取最外层 `{...}` 后 `json.loads`"，一次 `JSONDecodeError` 就整集判死——前面已经写好的 9 个镜头全丢，进度条停在 10%。②**变量遮蔽（潜伏已久的既有 bug）**：`breakdown_episode(db, ep, task)` 的形参 `task` 是 TaskRecord，但镜头归一化循环里写了 `task = golden.normalize_task(shot.get("task") or "")`——每翻一个镜头就把 TaskRecord 覆盖成字符串，循环结束后 `update_progress(db, task, 0.95, ...)` 拿到的是 str，报 `'str' object has no attribute 'progress'`。这条只在"JSON 已经成功解析、走到 95% 组装阶段"时才触发，所以此前一直被 ①的失败挡在前面、从未暴露；①修好后第一次 E2E 立刻撞上（任务 #431）。**修复**：①`ollama_adapter.chat()` 新增 `num_predict` 透传（写进 `options.num_predict`），拆解场景改用 `num_ctx=11264 / num_predict=6144`，给长 JSON 留足输出预算；②新增 `_balance_json()` + `_salvage_json()`：扫描时跟踪括号栈/字符串/转义状态，先把未闭合的字符串补上引号、去掉悬空的 `key:` 与尾逗号、按栈补齐 `}` 和 `]`；直接 `json.loads` 仍失败就正向扫出"括号栈回到空"的每个完整对象收尾位置，从后往前逐处切割再平衡重试，能救回前 N 个完整镜头就保住前 N 个（半截的那一镜丢弃，不再整集归零）；③`_extract_json()` 只在文本里根本没有 `{` 时才抛错，其余先原样解析、失败走抢救；④`_chat_json()` 支持 `recover_hint`：解析失败重试时把"上次输出被截断，请重出完整闭合 JSON、每镜 subject_action/composition/light 各压到 15 词内、dialogue 只留台词、镜头数以 10~12 为限"追加进 prompt；⑤`task` 形参遮蔽改名为 `shot_task`，`all_shots` 里的 `"task": shot_task` 同步（全仓 grep 确认仅此一处）。**实测**：单测直接喂截断样本 4 例——半截对象保留 1 个完整镜头、半截字符串把值闭合后保住 3 镜、悬空 `"task":` 丢弃后保住前 1 镜、含转义引号 `他说\"走吧\"` 与截断并存时镜头保留且台词完整，完整 JSON 原样返回、无 JSON 文本仍按预期抛错；真实 E2E：重启后 `POST /api/episodes/1/breakdown` → 任务 **#432 done**，耗时 220s，产出 **10 镜**（含 8 个需尾帧镜），`episodes.id=1` 状态从 `script` → `broken_down`，每镜首帧/尾帧/视频提示词全部组装完成（首帧 101–182 字符、视频 1469–2066 字符），`shots` 表 project 4 由 0 → 10 条，候选资产正常产出（角色 林越/护士、场景 ICU 病房、道具 手机），前端分镜页 10 张镜头卡渲染正常（截图 `docs/screenshots/16_breakdown_done.png`）。注：`#430` 的 10655 字符截断样本与 `#431` 的 `'str' object has no attribute 'progress'` 均保留在库里作对照。
- **项目重名/删后重建的数据串流治理（#112，2026-11-29）**：反馈「新建项目与已删除项目重名，资产和分镜会混乱」。实测复现后确认**不是同名匹配的问题**——资产、分镜、图片在库里全部按 `project_id` 隔离，查重名不会命中数据；真正的四条链路是：①**SQLite 主键复用**：`projects.id` 是 `INTEGER PRIMARY KEY` 且没有 `AUTOINCREMENT`，删掉 id 最大的项目后再新建，SQLite 会把同一个 id 发出去，于是旧项目留下的磁盘目录、ComfyUI 输出前缀 `drama_studio/p{pid}_*`、外部缓存全都被新项目"继承"；②**创建/改名都不校验重名**：能真的并存两个同名项目（实测建出 id=2、id=3 都叫「重名测试」），用户无法区分，"两张卡看起来就是串了"；③**任务记录删不干净**：`tasks` 表没有 project_id 列，删除项目时只能拿 `params_json["project_id"]` 反查，实测 162 条任务里 139 条压根没写这个键，残留任务点「继续」后会按 episode/shot 主键写回——而主键同样会复用，等于直接写进新项目的同号镜头；④**磁盘目录删除静默失败**：`shutil.rmtree(ignore_errors=True)` 一次失败也报"已删除"，文件被播放器/ffmpeg 占用时残留文件就留在同 id 目录里。**修复**：①新增 `counters` 表 + `alloc_project_id()`，项目 id 取「历史高水位 + 1」，高水位同时参考 counters、`projects` 表最大 id、`data/projects` 下遗留的数字目录，从根上不再复用；②`create_project` / `update_project` 重名一律 409（名字做首尾空白与全角空格归一），前端把 detail 直接显示成可读提示；③`tasks` 加 `project_id` 列（新建任务自动从 params 或引用的 episode/shot/asset 推断），删除项目按"列 + 参数推断"双通道清理（实测删一个带 1 集+1 任务的项目会清掉 4 条任务）；④删磁盘目录改为最多重试 3 次并复查，仍删不掉就返回 `warning` 明确告知路径与风险，不再假报成功；⑤新增 `task_target_error()` 执行前闸门：任务引用的集/镜/角色/场景/道具/图片不存在、或属于别的项目，直接拒跑并给出人话原因（`/tasks/{tid}/retry` 也走同一闸门，实测 409「任务引用的镜头 #21 已不存在…」）。**实测**：重名创建 `409 已有同名项目「网络游戏」`、空白同名同样拦下；项目 1 创建 → 删除 → 同名重建拿到的是新 id（不是复用），改名撞名同样 409；项目 1 数据全过程无变化（角色 4 / 场景 1 / 道具 4 / 镜头 9 / 图片 31）。
- **资产批量生成失败治理：拆解候选的「设计补全」（#111，2026-11-29）**：用户点「✔ 确认并批量生成参考图」后，8 个任务里 4 个角色全部 `failed`，错误 `X 资产的主体提示词为空（拆解自动发现的候选，槽位尚未补全）`。**根因四条**：①拆解 `_promote_unknown` 对"镜头引用了但 LLM 没声明"的实体只兜底建占位（name + "剧本新角色（拆解自动发现，需补全槽位）"），没有任何槽位；②`confirm_candidates` 的角色分支写的是 `assemble_character_design_prompt(c.slots) if c.slots else c.base_prompt`，槽位空 → 提示词空 → `generate_asset` 的空提示词守卫生效直接 `RuntimeError`（场景/道具有 `fallback_subject=name` 所以能出图，只有角色会挂）；③同函数里给场景/道具补的 `rebuild_slots` 任务**只 `create_task` 没 `spawn_bg`**，从未执行过（死代码）；④场景名被剧本场号污染：`1-1-公司年会大厅` 与 `公司年会大厅` 同时建资产（一份有槽位有图、一份空占位），而 shots 引用的是不带场号的那个，角色名笔误（`李跃柱`/`李铁柱`）也会让同一个人变成两份候选。**修复**：①新增 `script_service.prefill_candidates_batch()`——建资产前先用**一次** LLM 调用批量做「设计补全」（不是复述描述：剧本没写外观时按身份与题材合理设计，**剧本已明确写出的服装/配饰/状态必须照写**，如「领带歪斜」→ 衬衫+歪领带，实测把之前"黑T恤工装裤"改成"白衬衫+松垮领带+灰西裤+疲惫浮肿脸"，与剧本一致）；②三条通道统一兜底：空槽位 → 补全 → 仍空则用名字作主体词（Qwen-Image 吃中文，宁可出一张可用图也不派必败任务），同名已存在但 `base_prompt` 为空 → **回填**（用户重试即可修好历史脏数据）；派发前最后一道闸：提示词仍为空就记 `skipped_empty` 不派任务，前端提示里回显 `filled_slots` / `skipped_empty`；③`_norm_scene_name()` 剥场号、`_near_char_name()` 同长度同首字仅差 1 字归一（≥3 字名才合并，避免"王强/王刚"误并）、`_dedup` 按归一名去重，`confirm` 建场景前也走同一归一；④`rebuild_slots` 的角色分支从九段式长串改成「人物设计图」短版（与 confirm 同一通道，避免长串被切块池化、版式词失效）。**实测**：4 角色槽位全部回填（589–646 字符的人物设计图提示词，含身份/服装/发型/表情/配饰），角色 #1 两次出图对照（旧版黑T恤工装裤 → 新版白衬衫歪领带灰西裤，瘫痪办公椅姿态与剧本一致）；场景 1 张、道具 4 张任务 `done`；重复空场景已删除、有图的那份改名为 shots 实际引用的名字（清理前备份 `backend/data/drama_studio.bak_113.sqlite3`）。
- **爆款结构库：秒级节拍 + 一镜一事 + 持久状态账本（#110，2026-11-29）**：反向拆了红果/腾讯在播的头部 AI 漫剧与短剧（《万妖图录传》十余季/超 1200 集/单集 1:27、《持械入宋》九季五人分工、《大唐憨婿》《发配边关》《一品布衣》，以及 HEIMASHOW 与 ScreenWeaver/腾讯云/阿里云的分镜与流水线教程），把"剧情怎么排"和"提示词怎么写才不漂"固化成 `golden_structure.py` 常量并接进四条链路。**① 单集秒级节拍表**（`EPISODE_BEATS`）：60s 五段、90s 六段，0-3s 钩子（禁止铺垫/空镜/独白开场）→ 3-20s 处境（前情≤1~2 镜）→ 20-45s 施压（每 3~5 秒一个新信息、反派必须做具体动作）→ 45-70s 反转（必须前置伏笔）→ 70-82s 二次升级（刚赢就付代价）→ 82-90s 卡点（停在更大问题刚露头的一帧）；口述原则"先写卡点，再写钩子"，钩子四型（冲突前置/极致反差/强悬念/情绪爆发）轮换防完播率掉。**② 五题材五幕模板**（`GENRE_TEMPLATES`：穿越·集体/系统·降妖/宅斗·朝堂/末世·种田/复仇·逆袭），每题材给核心机制、人物功能位、五幕弧线、**该题材专属漂移风险**（如群像同框必糊→只给远景、特效词每镜≤2）；`match_template(genre, idea)` 关键词命中，未命中不硬套。大纲期再注入 `outline_rules()`（幕末钩子逐幕加码 + 每集三件套〔新冲突/旧伏笔回收/情绪爆点〕）。**③ 一镜一事**（`SHOT_TASKS` 六类：establish 定场/reveal 揭示/action 动作/reaction 反应/insert 插入/transition 过渡）：拆解 SHOT_SCHEMA 新增 `task` 字段并强制填写（缺填按内容兜底：远景全景无动作→establish、有台词→reaction、余→action），同时给硬约束——90s≈12~18 镜、单镜 3~8s、连续 3 镜无新信息即失败拆解。**④ 任务词按构图强相关注入**：`task_tokens(task, "image")` 只给 establish/reveal/insert/transition 出短词（"wide view, full spatial layout readable" 等 7~8 词），action/reaction 一律返回空——这两类的强度已由 `subject_action` 与特写景别承担，重复加词等于稀释 77-token 块（#97 的教训）。**⑤ 跨镜持久状态账本**（这是"伤好了、衣服干了、手里的刀不见了"的根治）：`extract_states()` 用中英正则把"流血/湿透/泥/衣衫破损/跛行/跪地/倒地/攥着某物"等抽成英文短语写进 `shots.state`，`inherit_states()` 做**同场景相邻继承**（上限 3 条，跨场景不继承），组装期在 `apply_continuity` 前挂进 `carried_state`，最终落到首帧 `prev` 段的 `persistent state: ...`；`_HOLD_RE` 特判"攥着 the knife"→"still holding knife in hand"，防中文宾语漏进英文 token。数据侧 `db.Shot` 加 `task`/`state` 两列（`_migrate` 同步 ALTER TABLE）。**实测**（项目 1 ep1 九镜）：回填任务后重组装 `#4 action` 提示词 136→136 字符（零增长）、`#9 establish` 146→187（+8 token 精准落位）；状态抽取与继承单测全过（`soaked clothing…`/`visible wound…`/`still holding bloody knife in hand`，同场景第 2 镜继承、跨场景不继承）；`compileall` 通过。方法论全文与来源清单见 `docs/爆款结构拆解与提示词防漂移.md`。
- **台词闪避 + 混音版下载 + 128k 试听代理 + 人声专补（#109，2026-11-28）**：四项按用户拍板落地。①**BGM 台词闪避（ducking）**：成片页「音频分轨」加勾选框与 3~24dB 强度，默认关、`PUT /api/audio-mix/duck` 落配置；实现在 `export_final` 里按**已排布的台词区间**生成 BGM 的 `volume` 表达式（每段进出 100ms 线性斜坡），**不用 `sidechaincompress`**——实测侧链方案在这条 17 路输入的 filtergraph 上把 BGM 在 4.06~7.13s、10.17~14.25s 压成 -91dB 数字静音（最小 2 路用例却不复现，属组合缺陷），改成纯增益表达式后静音段只剩片尾 fade（44.34~44.99s），台词段实测 -12.1dB（4.2s: -58.0 vs 关时 -45.9）、台词间隙恢复原音量。②**分轨混音版下载**：`export-status` 增 `mix_ready/mix_file`，新增 `GET /api/episodes/{eid}/final-mix-file`，成片预览区挂「⬇ 下载分轨混音版（未烧字幕）」。③**原码 + 128k 代理**：原码保留在 `media/`（合成仍用原码），新增 `tools/make_sfx_proxies.py` 增量转 `media_proxy/<id>.mp3`（单条实测约为原码 50%：106800 4.74→2.37MB、499668 1.73→0.86MB；全量跑完 **4127/4127 条代理 6.7GB**，为原码 10.4GB 的 63%；其中 3 条源文件头异常——ffprobe 报 0 声道 / 时长 N/A、ffmpeg 直接拒绝解码，已按 index 里的 `mp3` 源 URL 重下覆盖并补做代理），`GET /api/sfx/{id}/audio` 默认返回代理、`?quality=orig` 取原码；临时文件必须保留 `.mp3` 后缀否则 ffmpeg 报 "Unable to choose an output format"，工具启动时会清理残留 `.tmp.mp3`。④**人声轨专补**：新增 `VOICE_KW`（40 词：人群/儿童/耳语/笑喊哭喘咳）与 `--preset voice`；同时修分轨判定——人声强词（talk/laugh/scream/whisper/applause…）排到 `amb` 之前，否则"人群底噪"全是 crowd 会被吞成环境音（最终库 4127 条 / 10.4GB，四轨分布 bgm 473 / amb 2751 / voice 493 / sfx 410；voice 专补批次跑前仅 175 条）。
- **风格库缩略图叠风格名 + 剧本页风格锁降级为只读信息条（#104，2026-11-28）**：风格库卡片原来是"图在上、名字在下"，图铺满整块（`img` 层级高于文字层）后只剩一排认不出是谁的剧照，用户实测 39 张全部没有标识。改成**名字直接压在图上**：`.style-thumb-name` 绝对定位贴底、`z-index:2` 盖在 `img`（`z-index:0`）之上，底部 18px 黑色渐变遮罩保证任何亮度的图上都读得清，选中项右上角再挂一枚琥珀色"当前"角标；卡片下方只留 `分类 · family` 一行，不再重复名字。同时修掉一个隐藏的版式 bug：`.style-grid` 的 `auto` 行在"容器高度确定 + 内容超长"时会被压扁（实测行高 79.95px、卡片 80px，而缩略图本身 124px），名字条与底部信息行整条被 `overflow:hidden` 裁掉——这才是旧截图里"只有图、没有字"的真正原因；显式 `grid-auto-rows: max-content` 让行高按内容撑开、超出交给滚动区。剧本页的**风格锁**按用户决定收敛为单一入口：删掉分组 `<select>`（连带删掉无错误处理的 `savePreset`），改成**只读信息条** `.style-lock-bar`——左侧加粗风格名、右侧灰字分类、当前用的正好是隐藏风格时挂"暂不适用"、最右「🎨 打开风格库」按钮，整条可点/可回车；切换只在弹窗里做（弹窗 apply 有 try/catch 失败提示）。弹窗套用后通过 `onApplied(key)` 回写 `curPresetKey`，信息条**立即刷新**（只 mutate `project` 对象不会触发 React 重渲染，这是原实现的隐性 bug）。E2E（项目 2 / `guofeng_3d`）：39 张卡片名字全部非空且在卡内可见（`z=2`、`nameBottom ≤ cardBottom`），点「二次元动漫」后弹窗提示"已套用…6 个资产的提示词按新风格重组装"、信息条同步变「二次元动漫 / 动漫卡通」，切回「3D国风动画」后端落库 `guofeng_3d` 一致。
- **风格库配示例缩略图 + 只显示短剧漫剧用得上的（#103，2026-11-28）**：风格库原来是"色块渐变 + 风格名"的占位卡片，看不出风格长什么样。这次给**每个风格生成一张真实示例图**：用本地 ComfyUI + `char_portrait_qwen.json`（Qwen-Image 2.1 int8）出 768×1024，22 步，**同一段主体描述、同一构图**（"年轻剑客，破旧深蓝长袍，烛光古宅庭院，半身中景，脸部细节，电影构图"），前面只拼各风格的 `style_lock`——这样一眼能看出差异全在画风而不在内容；出图后压成 384×512 JPEG（约 30KB/张，57 张共约 1.7MB），存 `backend/data/style_samples/<key>.jpg`，由 `GET /api/style-samples/{key}.jpg` 供图（白名单校验 key，非注册风格一律 404，挡 `../` 穿越）。批量脚本 `backend/tools/gen_style_samples.py` 支持断点续跑（已有则跳过）、`--force` 全重出、`--only a,b` 单补失败项，失败不中断整批并打印可重跑的 `--only` 清单。单张实测 22–29 秒，57 张约半小时，全程本地、不耗 token、不调云端。**可见性**：用户要求"只保留 AI 短剧和 AI 漫剧用得上的风格，其余保留文字说明和缩略图、只是暂不在列表显示"。落地为 `STYLE_HIDDEN`（18 个）——判断口径是"能不能当一集几分钟、连拍十几镜、角色要复用的片子底色"：插画里的纸张/笔触肌理类 6（扁平矢量 / 炭笔 / 马克笔 / 孔版印刷 / 木刻版画 / 剪纸，每镜重画纹理、接戏对不上）、复古未来里的封面语汇 5（蒸汽波 / 像素 / 低多边形 / Y2K 光面，单张成立、连成戏散架）、潮玩 3D 里的物件类 4（盲盒 / 毛绒 / 体素 / 机甲，主体不承接人物表演）、设计工程 3（蓝图 / 线框 / 玻璃拟态，是工程示意语汇）——**保留 39 种**（动漫 14 + 国风 5 + 写实 7 + 插画 7 + 复古 2 赛博/蒸汽 + 潮玩 2 黏土定格/等距2.5D + 暗黑 2）。数据与缩略图 57 张全部保留，要放出来只从这个集合删 key，前端不用改。**三处出口同步收口**：`visible_presets()` 供 `style_library()` 与 `GET /api/style-presets`（默认 39，`?include_hidden=true` 拿全量 57 且每项带 `hidden` 标记）；`/api/director/meta` 的 item 新增 `thumb` 字段、`total` 改可见数并附 `hidden_total` / `hidden_note`；剧本页风格下拉只列可见项，**但项目当前若正用着隐藏风格，会把它额外挂出来并标"（暂不适用）"**（否则下拉空白、看不出当前风格）。前端卡片改成真图 `<img>`（`object-fit: cover`、`object-position: center 26%` 横切保脸、懒加载、加载失败自动退回原渐变块），分类侧栏与标题计数全部跟可见集走。

- **参考生视频加 Wan 首尾帧档（#102，2026-11-28）**：面板「参考生视频 · 转场/首尾帧」原来只有 H3 turbo 一项——不是口味问题，而是转场链路 `generate_transition_clip` 的 overrides 写死了 `MiniMaxH3ImageToVideo.*` / `RandomNoise.*`，换模板必抛 `ComfyUIError`，所以面板和保存校验都只放 H3。这次把链路改成**按档分派**：`REF_VIDEO_MODELS = (vid_h3_turbo, vid_wan22_flf_q4)`，H3 走 `video_h3_turbo.json`（24fps、`MiniMaxH3ImageToVideo` 首帧+可选尾帧、原生音频 latent）；Wan 走 `i2v_first_last.json`（16fps、`WanFirstLastFrameToVideo` 强制双帧 + High/LowNoise 两个 `KSamplerAdvanced` 各段 4 步 + `positive_text/negative_text` 走 `_walk_to_text` 间接解析）。两者参数体系完全不同，所以**帧率、帧数网格、画幅、种子字段名、负向词全部按 family 分支给**：Wan 帧数取 `4n+1`（1–2s → 17/33 帧）、画幅取分镜桶并对齐 16、两个 sampler 共用一个 seed、负向补 `static freeze / jump cut / inconsistent character`。`pick_model` 若因档位不可用回退到别的视频档，链路会整条退回 H3（不会拿 Wan 模板套 H3 节点）。面板 `options.ref_video` 改成按 `REF_VIDEO_MODELS` 列出，保存校验换成同一个白名单（非法档 400 且原因写清"单帧模板没有 end_image 约束"）。**实测**（任务 447，项目 2 ep21 边界 s5→s6，1s）：切到 Wan 档后 PUT 合法项立刻生效、`vid_wan21_480p` 被 400 拒绝；批量转场 2 分钟出片，产物 480×832 / 16fps / 1.06s（17 帧），首帧即上镜末帧、末帧即下镜首帧（人物同一张脸，双帧约束成立），成片拼接侧本来就按 `fps={base_fps}` 重编码，16fps 转场混进 24fps 主片不会坏。
- **改字自动迭代判字（#101，2026-11-28）**：用户要求"改字不要一次一锤子，要自动判断、多轮循环，每轮按生成情况重新框选、范围逐步减小，直到图上文字清晰无乱码"。落地分三块：**① 判定器选型**——本机 Ollama 只有纯文本权重（qwen3.5 / qwen3），拉 3B VL 会和 ComfyUI 抢显存且 10–30 秒/次，故选 RapidOCR（PP-OCRv4 ONNX，pip 装 `rapidocr_onnxruntime`，CPU 跑、整图 2–3 秒、零 token 零显存）。**② 一个关键实测教训**：不能"把框内裁出来单独 OCR"——竖排大字的边缘笔画被裁断、行文上下文丢失，识别率断崖下跌（「灵石兑换券」整图读对 0.696，裁框后只剩「石兑」0.61）；正确做法是**先整图 OCR，再按框（外扩 25%）过滤文本块**，判定只看框附近的字。**③ 判定与缩框**：`judge()` 按语言算字符/单词命中率（中文 ≤4 字要求 1.0、长句 0.9，英文 0.85）+ 置信度阈值（0.40/0.45），纯数字尺寸标注先剔除；`focus_box()` 只做"有依据的收缩"——目标字占框 <55% 时收到目标块并把面积压到 85%，目标字已占满框时不缩（keep 标记跳过面积上限，否则会切字）。`run_text_edit` 循环里每轮换 seed、denoise +0.05、第 2 轮起追加"擦除旧字形"提示，并**按 (命中率, 置信度) 记住最好的一轮**——因为实测第 3 轮常常比第 1 轮更糊（「券」越画越叠，出「券+丷」的残影），落最后一轮等于交付最差结果；中间轮文件 `all_outs` 里除最佳外全部物理删除，不会在 assets 目录堆废版本。提前停三条：达标、目标字占满框且命中率不再提升、连续两轮 OCR 读不出字（强光/极小字/笔迹太草）。**实测数据**（项目 2、Qwen-Image）：任务 439 单轮即达标（但当时阈值 0.75 把「青云宗令黎」这种错 1 字放过，据此把短句阈值收紧到 1.0）；任务 440 三轮船牌「青云宗令牌」→ 命中率始终 0.8（第五字被反复画成「券」系字形），框 30%×54.5% → 27.7%×50.3% → 25.5%×46.3%，第 3 轮因切字出现叠笔残影；任务 442 同框重试 2 轮（keep 生效、框不变）；任务 443 三轮均 0.8、取第 2 轮（置信度最高）落库并删掉另两张。**结论/局限**：机制能可靠地"判、缩、停、择优"，但改变不了模型能力——Qwen-Image 对与原图同位的字有强惯性，单字命中率不稳定。这里又踩出三个坑并各自改了做法：**① "越迭越糊"的根因不是轮数而是源图**——早先每轮都在上一轮产物上继续改，等于把上轮的错字残笔再叠一层，第 3 轮出「牌」+「券」底的叠字；改成**每轮都从原始图重画**后，同一张券、同一组参数立刻能出五个可读的字（任务 444：第 1 轮命中 60%、第 2 轮 80%、第 3 轮 100% 读作「青云宗令牌」）。**② 重绘强度上限从 0.98 收到 0.95**——0.98 会把框内纹理全推倒重来，字写对了但边缘留下旧笔画的半截。**③ 整段重写不如**逐字**重写**——五个字一次画，模型常"改对一个写坏另一个"（任务 445：第 1 轮「牌」对了、「青」却成「胃」，读数「暑云宗令牌」）；因此加 `locate_bad()`（difflib 对齐目标与 OCR 读数，取第一处错位）+ `char_box()`（把整段框按字数等分，收窄到那一个字，提示词也只给这一个字），一次只修一个字，框自然就越修越小。**判定器的盲区**：OCR 只认"读得出的字"，旧字下缘落在框外的半截残笔不会被计为字符，所以"命中率满分"不等于"画面绝对干净"——这也是框要略大于字串的原因（默认道具框 `h` 0.545 对五字竖排偏紧，尾字残笔容易露在框下 2–3% 处，手动拖框下缘即可）。另：发光红字与极小标注（道具「系统提示框」、场景手写小字）OCR 完全无信号，走"连续两轮读不出即停"路径，不空转。
- **资产统一"设计图" + 改字扩三类 + 风格库 57 种（#100，2026-11-28）**：参照 RunningHub 无限画布的 RHTV，「场景图 / 道具图」改名并重做为**场景设计图 / 道具设计图**（`SCENE_DESIGN_SPEC` / `PROP_DESIGN_SPEC` 各约 50 词的版式块：主视角居中 + 多角度面板 + 俯视平面草图 / 三视图 + 材质纹样特写 + 尺寸线 + 手绘箭头与手写标注 + 色卡 + 米黄纸纹底），由 `assemble_scene_prompt` / `assemble_prop_prompt` 的 `design_sheet: bool = True` 插在**主体词之后、风格锁之前**（保 token 权重序）。**四条防污染链必须同时改，否则设计图会反向污染分镜**：①`POSITIVE_SUFFIX` 场景/道具改中性并删掉 `clean plain background`（该词会把米黄纸底顶成白底），且不带 design sheet 字样（否则 iso 通道也长出面板）；②`auto_scene_anchors` 的 iso 布局图传 `design_sheet=False`；③`regenerate` 的 iso_layout 分支先 `strip_design_spec()` 剥版式再拼 isometric 前缀；④`shot_service._scene_anchor` 自动回退只收非 `design_sheet` 图、`script_service._scene_concept_for` 复用场景概念前同样剥离——否则箭头/标注会被 IPAdapter 当环境参考，把首帧画成一张设定板。改字（`#98` 的 mask inpaint）从"只有道具"扩到**角色设计图的手写标注 + 场景设计图的牌匾/门额/招牌**：`DEFAULT_BOX_BY_KIND` / `TEXT_BOX_BY_ETYPE` 给三类各自的默认框（prop `0.335,0.195,0.30,0.545` / scene `0.26,0.22,0.48,0.26` / character `0.04,0.86,0.92,0.11`），`build_prompt(text, extra, lang, kind)` 按 `surface_kind` 换载体语境（物件随弧度 / 门额墙面随透视 / 图纸手写标注）并新增英文分支（"clean printed capital letters, correct spelling, evenly spaced on one line"），`run_text_edit` 落库带 `lang` / `surface_kind`；前端「📝 改字」入口条件由 `prop` 改为 `image_ids.length > 0`，inpaint 产物沿用源图 kind 自动进对应卡片历史；场景槽位另开"牌匾/招牌文字（可选）"写入 `text_content`。实测（项目 2、guofeng_3d）：场景设计图约 40s 出图，主视角 + 第二角度 + 三块材质特写 + 手绘平面草图 + 箭头 + 手写标注 + 10 色卡全部成立；道具设计图约 45s，中心 3/4 主图 + 正/侧/俯/背视图 + 尺寸线（300 / 507.68 / 620 / 840）+ 12 色卡成立；对场景图与道具图各做一次真实 inpaint（`surface_kind` 分别为 scene / prop），**框外版式、尺寸线、色卡逐处保留，只有框内像素变化**，验证"只改字不换图"。风格库同步扩到 **57 种 / 8 分类**（参照 liblib.art 生图风格模型库，新增潮玩3D / 暗黑废土 / 设计工程三个分类），并**三处必须登记**：`STYLE_FAMILY`（漏登记会落 anime 兜底，3D/设计类串成动漫味）、`SHOT_STYLE_SHORT`（分镜短模板）、`PRESET_VOCAB`（差异大的 10 个建词包，含 negative），否则新风格只在资产图上生效、分镜还是旧画风；分类由 `/api/director/meta` 动态下发，前端风格库零硬编码。
- **带文字道具双本地文字模型（#99，2026-11-28）**：用户拍板"带文字的图全部走本地模型、不碰云端"，并指定分工：**英文文字 → `ideogram4_fp8_scaled`（Ideogram 4 FP8 双模型）**，**中文文字 → `moss_image_sft_int8_convrot`（MOSS-Image SFT INT8 + 8 步 DMD 蒸馏）**。落码：`text_prop.detect_lang()`（含 CJK → zh；含拉丁 → en）按 `surface_text` 判语言；`models.yaml` 新增 `img_moss_text`（weight `moss_image_sft_int8_convrot` / clip `qwen3.5_9b_int8_convrot` / lora `MOSS-Image-SFT-8-steps-dmd`，vram 15.5）与 `img_ideogram4_text`（`ideogram4_fp8_scaled` + `ideogram4_unconditional_fp8_scaled` + `qwen3vl_8b_int8_convrot`，vram 26.0），两档 **`auto: false`** 且 `vram.pick_model` 增加过滤，自动选档绝不会误选这两档；`FAMILY_TEMPLATE` 挂 `prop_text_moss.json`（UNETLoader → LoraLoaderModelOnly → CLIPLoader(moss_image) → 双 CLIPTextEncode → EmptyFlux2LatentImage → KSampler 8 步 cfg 1.1 euler/simple → flux2-vae）与 `prop_text_ideogram4.json`（双 UNETLoader + CLIPLoader(ideogram4) + ConditioningZeroOut + CFGOverride 3.0(0.7–1.0) + DualModelGuider cfg 7 + Ideogram4Scheduler 20 步/mu 0.0/std 1.5 + SamplerCustomAdvanced）。实测：中文「灵石兑换券」五字竖排逐字准、约 37 秒；英文「QING YUN SECT TOKEN」逐字母准、约 85 秒。**踩坑全记录**：①Ideogram 4 喂自然语言 prompt 一律回灰底「Image blocked by safety filter」（连 "a red apple on a wooden table" 都被拦，4 次复现，int8 与 bf16 编码器结果一致，源码层 `comfy/text_encoders/ideogram4.py`、`comfy/ldm/ideogram4/model.py`、custom_nodes 全无 safety 逻辑 —— 是权重把"非法输入"训成了这张拒绝占位图），必须喂官方 structured JSON caption（`{high_level_description, style_description{aesthetics,lighting,photo}, compositional_deconstruction{background, elements[{type,obj/text, bbox[ymin,xmin,ymax,xmax 0-1000], text?, desc?}]}}`，schema 取自 `custom_nodes/ComfyUI-KJNodes/nodes/ideogram4_nodes.py` 的 `Ideogram4PromptBuilderKJ`）；②caption 的 `obj.desc` 里若出现要写的同一串字（槽位 details 常带 "carved letters QING YUN SECT TOKEN"），模型会把文字画两遍叠在一起 —— `text_caption._strip_text()` 连带前缀词（carved/capital/letters/reading…）一起剔除；③文字 bbox 给"窄高块"时 `QING YUN SECT TOKEN` 会被理解成单列竖排长串，掉字母（`SECT`→`SEC`、`TOKEN`→`KEN`）并混入中文伪字，改成"宽块 + 每词一行"（竖版 `[300,230,620,770]`）后干净；④obj.desc 塞满风格套词（`smooth stylized skin / toon-shaded / cinematic bloom / story function …`）会把构图顶歪（木牌被画成 45° 侧立、文字被裁），英文档改用槽位（subject/era/material/details）现拼短描述；⑤中文档反向加强"画面中只出现「灵石兑换券」这几个字，禁止任何其他文字、小字、印章文字"，压掉了 MOSS 自带的周边装饰小字。⑥**后端在 Ideogram4 生成期两次被杀**（无 Python traceback、无 Windows Application Error 事件、内存还剩 39GB，怀疑 26GB 权重重 offload 的瞬态），队列停在 running 只能手工重启 —— 顺手把后端自愈补齐：`scripts/run_backend.vbs` 改为幂等（8766 已应答、或 45 秒内已有启动标记 `_backend_starting.lock` 就直接退出，避免两个实例抢端口变成僵尸），`DramaStudio-Backend` 计划任务加 `PT1M` 重复的 TimeTrigger 当看门狗；实测 kill 后端 → **31 秒自动拉起**、并发触发不产生重复实例。残留问题：Ideogram 4 无 inpaint 能力，英文道具「📝 改字」只能整图重出（构图会变），中文档仍可局部重绘；8G 卡跑这两档都靠 RAM offload，Ideogram 4 的 26GB 体量在 8G 卡上是"能出图但不稳"，显存 ≥16G 的机器更合适。
- **带文字道具改为"局部改字"（#98，回退云端整图通道）**：此前"牌面文字槽位 + GPT-Image 2.5 整图云端"双通道的问题在于——云端整图生成是**换一张图**（纸纹、折痕、朱印、构图、光影全变），满足不了"只把字改对"。现回退：道具一律走本地底模出整图（`asset_service` 里 prop 的云端分支删除，`regenerate` 的 `text_mode` 自动分流删除，字段保留仅作兼容）。改字改为在**已生成的这张图**上做局部重采样：`VAEEncode(原图)` → `SetLatentNoiseMask(mask)` → `KSampler(denoise 0.88, euler/simple, cfg1.0, steps25)` → `VAEDecode`，mask 白=重画、黑=保留、羽化=短边/85。实测走过的两条死路记在这里：Qwen-Image-Edit 指令编辑会整图重画且中文写错（出「清凭人顾」）；`VAEEncodeForInpaint` 对 Qwen-Image 的 16 通道 VAE 不成立（mask 区填成纯灰块）。正确路径实测：竖排「灵石兑换券」→ 框内改写「青云宗令牌」五字全对，框外皱纸/朱印/水墨/边缘光逐像素保留，单张约 80 秒。API `POST /api/assets/{aid}/text-edit {text, box, denoise}`，前端资产卡「📝 改字」拖框即用（默认框 `(0.335,0.195,0.30,0.545)`）。坑：`SetLatentNoiseMask` 只有 samples+mask 两输入、没有 strength，重绘程度全由 KSampler.denoise 决定；框压到朱印会把印章一起重画变淡。云端收尾：`text_image.py`（GPT-Image HTTP 调用）、`settings.yaml` 的 `text_image` 段、配置面板那一组、`/text_image/ping` 路由全部删除，`/text_image/status` 只剩一句"已下线"；判定词表搬到 `app/text_prop.py`（纯本地）。
- **大纲输入工程化（#93）**：单行 `input` 装不下整本设定——改多行 textarea（不设字数上限、可拖拽）、加全窗口弹层（Esc/点遮罩关闭、与主输入框实时双向同步）、加本地 txt/md 上传读取；编码先按 UTF-8 解码，替换符（\uFFFD）超 20 个即回落 `gb18030` 重解（国内 txt 多为 GBK，直读必整篇乱码，实测双编码均正确还原）。生成设置区由「7 个开关 + 2 个下拉」挤在一个 flex row（换行后 checkbox 与文案完全错位）改为两列自适应网格：每格标题→控件→说明三段式，开关做成带边框的状态卡片、开启琥珀高亮，长括号说明下沉为 hint 小字。
- **双层模型方言层**：提示词从出生就长在目标模型的"母语"里——组装期按预判的下游模型组词（SDXL 短标签链 / Flux2-Klein 物理常识 / Qwen-Image 文字渲染 / Wan 动作分解式短语 / InfiniteTalk 口型同步微动作，SDXL 图像方言不泄漏进视频模型）；生成期再兜底一层（Wan 收 5s、短标签负面；Seedance 吃 `[Xs]` 节拍前缀；措辞按模型惯用语替换）。
- **连续性三机制**：动作三拍（trigger/peak/aftermath 决定首帧/尾帧/关键帧取材）+ 180° 轴线警告 + 前后镜承接摘要。
- **音色治理**：音色跨集唯一锁定 + 角色性别强匹配（女角色禁配男声）+ 11 种语气映射到语速/音调参数。
- **分镜提示词压进 SDXL 单个 77-token 块（#97）**：用户反馈"分镜提示词乱七八糟"，实测线上 s1 一镜 1867 字 / 76 个逗号片段——ComfyUI `sd1_clip.SDTokenizer` 超过 `max_length=77` 时不是截断而是切成多批（`if len(t_group)+len(batch) > max_length - has_end_token` 处 `batch = []`），再 `encode_from_tokens_scheduled` 拼接+池化平均：1867 字≈380 token≈5 块，每个概念权重被稀释到 1/5，`tattered casual top` 这种弱词直接归零，衣服交给底模先验自由编（一集换 4 套的直接来源）。改法：①`shot_first_frame`/`shot_end_frame` 换成短模板，顺序按"谁、穿什么、在干什么 → 在哪 → 什么光"重排（`style_short → char_short → props_short → action → scene_short → framing_short → light_short`）；②新增 `SHOT_STYLE_SHORT`（14 个 preset 各 ≤2 块）+ `quality_suffix(compact=True)` 让画质词从 20 段瘦到 2-3 段；③`_preset_kinds_for(shot)` 让 fx/atmosphere 词库按镜头注入（内景特写只留 style，之前 `spiritual energy ribbons / glowing rune circles` 被硬塞进单人特写，模型只能在头顶糊成"头冒火"）；④`BEAT_TOKENS` 四条从抽象情绪（`charged opening tension, something visibly wrong in the frame`）改成可执行动作；⑤新增 `_char_short`/`_scene_short`/`_props_short`/`_action_short`/`_framing_short`/`_light_short`/`_clip_words`（带悬空虚词剃除）做词数预算，中文角色名替换成 `he` 并清残留中文。结果：第 1 集 13 镜从 1840-2401 字降到 339-414 字 / 50-61 词（全部落在一个 77 token 块内）。
- **IPAdapter 参考图污染治理（#97 同轮）**：同 seed / 同底模 / 同工作流做了 8 组对照，确认"换衣服 + 头冒火"的另一半原因在参考图而非提示词——`easy ipadapterApply` 的 `PLUS (high strength)` 是全图特征迁移，头肩定妆照把**旧服装、刺绣领、纯白背景**一起搬回画面（weight 0.75 时提示词里的服装词几乎失效；同一份提示词只把参考图换成"裁到只剩脸"，衣服立刻服从提示词）。落码：`_face_crop_path` 自动把角色参考裁成上 60% 的方形图（CLIPImageProcessor 本来就中心裁方）并按 mtime+size 缓存到 `tmp_ref`；`IPA_WEIGHT` 0.75 → 0.5；场景锚槽 weight 0.4 → 0.3。附带的真相：这条链路的背景基本无效（3 组纯提示词对照组里，只有完全关掉 IPA 的那组出了杂役房/矿洞环境），说明背景必须由场景锚图承担，不能指望提示词。已知残余：满构图场景锚图（如矿洞机关图）与"只剩脸"的人像参考同时挂在双 IPA 上时，两路语义相反会互相稀释，实测出现人物消失/变成空镜——下一步需要单独的 img2img 底图通道（场景锚做底图 + IPA 只锁脸），或换 face-only 适配器（PLUS FACE / FaceID，需从 hf-mirror 拉 `ip-adapter-faceid-plusv2_sdxl.bin`）。
- **全程序审查第二轮（#96）**：从"配置存得下"转到"配置跑得通"，又挖出 6 个真 bug：①`PUT /api/settings` 收到 `{"models":"abc"}` / `{"lora":[1,2]}` 直接 500（`.items()` 打在 str/list 上，日志只剩 traceback）——改为结构预校验、返回 400 中文原因。②服务地址传数字被 `str()` 存成 `"123"`，之后所有 ComfyUI/Ollama 请求全挂、还要重启后端才发现——加 URL 格式校验。③路径字段不校验存在性，`Z:/nope` 也能存进面板，真跑起来找不到 python / 权重 / LoRA——保存时校验目录/文件存在。④面板「参考生视频」列了 5 个视频档，但转场双帧链路的 overrides 写死 `MiniMaxH3ImageToVideo.*` 节点，只有 `video_h3_turbo.json` 能对上（原代码还是 `VIDEO_WF_BY_MODEL[model_key]` 直接索引，非 H3 档直接 KeyError）——下拉收成 H3 turbo 一项、保存时拒绝其他档、任务侧再兜一道回退。⑤`vid_wan_i2v_aio` 没有工作流模板却留在视频下拉里，选了会"拿 wan21 模板套 aio 权重"，跑到 ComfyUI 才报节点/权重错——`/api/models` 与面板只列真有模板的 4 个档。⑥点「取消」只 cancel 了后端协程，ComfyUI 侧那个 prompt 没人收尾、继续占 GPU（8G 上 WAN 一条 108s、H3 15-30 分钟）还堵住后面任务——`run()` 捕获 CancelledError 后用 shield 先删 pending + interrupt 收尾，再释放重锁。另修：ComfyUI 冷启动期（进程已起、8188 未开）点面板「重启 ComfyUI」会把正在加载权重的进程 taskkill、启动进度清零重来（改为 409 提示等就绪）；`/api/health` 在 ComfyUI 挂掉时每次探 8 秒 socket，前端 15 秒轮询会堆积（收到 1.5 秒）；SSE 遇前端刷新断连每次往 err 日志灌 40 行 `WinError 10054` traceback（历史累积 500+ 条，真错误全被埋），改为正常退出；AnythingXL 混在参考生图下拉里（SD1.5 权重配 SDXL IPAdapter 必崩），标 `ref_image: false` 后从下拉移除并拒绝写入；前端 localStorage 里已被下架的视频档会继续发旧 key，改为加载模型列表时自动清空回默认档。验证：配置接口 26 项断言全过（15 种非法值全部 400 且原因可读、合法写入与 `/api/models` 联动正常）、假 ComfyUI 抓到取消时的 `queue delete + interrupt`、真机 ComfyUI 超分 E2E 4.8s 出图 1.8MB、38 条 GET 路由冒烟只有 5 个"尚未生成"的正常 404、面板下拉项数与后端一致（生视频 4 / 参考生图 2 / 参考生视频 1）。
- **全程序审查（#95）**：对着配置面板逐项回查"面板有没有真接线"，挖出 5 个真 bug 并修：①注意力后端改成 sage 后点「重启 ComfyUI」仍以 pytorch 起（启动参数是 import 期常量）——改为守护进程每次拉起现读配置；②面板的「蒸馏 LoRA 文件」选择只存不读——现在只接管 wan2.1 480P 蒸馏族节点，双帧 wan2.2 高低噪与 H3 turbo 模板不受影响；③关闭蒸馏时的采样步数默认写成 4（等于关了还是 4 步必糊）——默认抬到 20、夹在 1-80；④Ollama 模型选择只存不读——`effective_model()` 统一兜底；⑤PUT 可写入非法档位（如把 Qwen 塞进参考生图），要等任务跑到 ComfyUI 才 400——保存时就校验 registry/role/family 并拒绝。另修：写实族触发九宫格时 RealVisXL 无 grid9 角色导致整条任务 failed（改为回退带 grid9 的 SDXL 档）、`"false"` 字符串被 `bool()` 判成 True、前端全量回传导致每次保存都提示"重启后端+重启 ComfyUI"（改为只提交变化键 + 后端按实际变化判 need_restart）。验证：38 条 GET 路由冒烟 0 异常、pyflakes 无未定义名、加速开关与 LoRA 替换用假 ComfyUI 客户端抓提交体逐条核对。
- **后台配置面板（#94）**：模型档散落在 `models.yaml` / 选档逻辑 / 工作流里，改一处要动代码——现在左侧导航底部「⚙️ 配置」一个入口全管：六个模型档（生图 / 生视频主链路 / 写实参考生图 / 动漫参考生图 / 参考生视频 / 口型）、LoRA 根目录（面板直接扫出全部 safetensors，当前 188 个）、4 步蒸馏 LoRA 选择与开关、WAN 采样步数、注意力后端（PyTorch / SageAttention）、ComfyUI 与 Ollama 服务地址。配置写 `backend/data/settings.yaml`（运行时生成、不进 git），`pick_model` 在 models.yaml 默认之前读它，显式 model_key / prefer_tier 仍优先；服务地址在进程最早期写进 `os.environ` 供 `config.py` 读取，注意力开关直接转译成 ComfyUI 的 `--use-sage-attention` 启动参数。模型档即时生效，服务地址与路径重启后端，注意力重启 ComfyUI（面板内置一键重启，队列忙时拒绝）。API：`GET/PUT /api/settings`、`GET /api/settings/loras`、`POST /api/settings/restart-comfy`。

- **音色源本地化 + 配置选项卡（#106）**：配音的唯一出口是 `_tts_one()` 里的 `edge_tts.Communicate`，14 条音色硬编码在 `voice_service.VOICE_MENU`——想加一条自己克隆的音色、或把配音从在线 edge 换成本机引擎，都得改代码。现在：①音色清单迁到 `backend/data/voice_sources.yaml`（首次启动从内置 14 条 edge 音色落盘；`builtin_keys` 受保护不可删，避免把下拉删空）；②`_tts_one` 按音色条目的 provider 分派——`edge` 走在线，`local` 走自建 HTTP 服务（支持 GPT-SoVITS `POST /tts`（`ref_audio_path` = voice）与 OpenAI 兼容 `POST /v1/audio/speech`，本地通道不传 rate/pitch：不同引擎参数不通用，强传会被拒）；③配音产物路径与文件名一处没动（`p{pid}_e{eid}_s{idx}_vo{seq}.mp3` 是混音与成片的硬约定），所以 `export_final` / `_collect_vo_audio` 零改动；本地服务返回 wav 时试听接口按文件头判 MIME（不硬写 `audio/mpeg`）；④后台配置从纵向分区改成顶部四选项卡（`cfg-body` 挂 `data-tab` + CSS 显隐，不动三大块既有 JSX），音色源页签含类型 / 地址 / 协议 / 超时、连接探测、分组清单（名称 / voice id / 性别 / 来源 / 试听 / 删除）与添加表单；⑤`GET /api/voice-presets` 改为读清单，配音页下拉、音色占用表与性别强校验自动跟随新音色，无需二次改前端；⑥删除做成 3 秒两段式（原生 `confirm()` 会阻塞页面 JS，实测把整个配置弹窗卡死，自动化也无从恢复）。API：`GET/PUT /api/voice-sources`、`POST /api/voice-sources/items`、`DELETE /api/voice-sources/items/{key}`、`POST /api/voice-sources/probe`。验证：接口层 8 项（添加→菜单出现→探测失败提示→本地试听 502 带原因→保存校验 400→删除清理）、edge 试听回归 29KB/1.3s、UI 层（4 选项卡切显、清单 14 行全可见、添加后 15 行并标"本地·未启用"、切 local_http 后变"本地·启用"、两段式删除回到 14 行）。

> 方法论源自对 10+ 开源 AI 视频工具（Jellyfish / ArcReel / Toonflow / moyin-creator 等）的源码级拆解与实战迭代，每条规则都标注了触发它的真实事故。

## 使用方法

### 环境要求

- Windows + NVIDIA GPU ≥ 8GB 显存（4GB 可跑低档，越高越好）
- [ComfyUI](https://github.com/comfyanonymous/ComfyUI)（Desktop 版或手动部署）运行在 `127.0.0.1:8188`
- [Ollama](https://ollama.com) 运行在 `127.0.0.1:11434`，拉取 `qwen3.5:4b`（或任意本地 LLM —— 在「⚙️ 配置」的「Ollama 模型」下拉里换，或改 `script_service.py` 默认模型）
- Python 3.11+、Node.js 18+

### 安装

```bash
# 后端
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 前端
cd ../frontend
npm install
npm run build          # 产物由后端静态托管，构建一次即可

# 一键启动（首次自动建环境装依赖）
start.bat              # 浏览器打开 http://127.0.0.1:8766
```

### 开机自启（Windows 登录后后台静默拉起）

`scripts/run_backend.vbs` 用 WScript 隐藏窗口方式启动 uvicorn（无黑窗、日志落 `backend/uvicorn_out.log` / `uvicorn_err.log`）。计划任务已在系统里注册：

| 项 | 值 |
|---|---|
| 任务名 | `DramaStudio-Backend`（任务计划程序 → 任务计划程序库） |
| 触发 | 当前用户登录后延迟 20 秒（`AtLogOn`，`Interactive`，普通权限） |
| 动作 | `wscript.exe "D:\WFMJ\drama-studio\scripts\run_backend.vbs"` |
| 行为 | 端口被占用时新实例绑定失败即自行退出；`MultipleInstances=IgnoreNew` 防重复 |

重新注册（换路径/换用户时）：

```powershell
$root = "D:\WFMJ\drama-studio"; $vbs = "$root\scripts\run_backend.vbs"
Unregister-ScheduledTask -TaskName "DramaStudio-Backend" -Confirm:$false -ErrorAction SilentlyContinue
$a = New-ScheduledTaskAction -Execute "C:\Windows\System32\wscript.exe" -Argument "`"$vbs`"" -WorkingDirectory "$root\backend"
$t = New-ScheduledTaskTrigger -AtLogOn -User ("$env:USERDOMAIN\$env:USERNAME"); $t.Delay = "PT20S"
$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName "DramaStudio-Backend" -Action $a -Trigger $t -Settings $s -RunLevel Limited
```

关闭自启：`Unregister-ScheduledTask -TaskName "DramaStudio-Backend" -Confirm:$false`。
**注意**：不能用 `pythonw.exe` 直接当任务动作——pythonw 下 `sys.stdout/stderr` 为 None，uvicorn 日志初始化即崩，必须走 VBS 隐藏 cmd 窗口。

### ComfyUI 自启与看门狗

生成链路全部走 `127.0.0.1:8188`；ComfyUI 不在时任务会以 `httpx.ConnectError: All connection attempts failed` 收场（线上出现过的 #357）。`scripts/run_comfyui.vbs` 负责幂等拉起：8188 已应答、或已有 ComfyUI python 进程（可能还在加载节点、端口未起）时直接退出，避免加载期重复拉起抢端口；日志落 `backend/_comfy_boot.log`。

| 任务名 | 触发 | 作用 |
|---|---|---|
| `ComfyUI-Backend` | 当前用户登录后 30 秒 | 开机隐藏窗口拉起 ComfyUI |
| `ComfyUI-Watchdog` | 每 2 分钟 | 探活 8188，进程不在了自动重启 |

```powershell
$vbs = "D:\WFMJ\drama-studio\scripts\run_comfyui.vbs"
$a = New-ScheduledTaskAction -Execute "C:\Windows\System32\wscript.exe" -Argument "`"$vbs`""
$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
$t1 = New-ScheduledTaskTrigger -AtLogOn -User ("$env:USERDOMAIN\$env:USERNAME"); $t1.Delay = "PT30S"
Register-ScheduledTask -TaskName "ComfyUI-Backend" -Action $a -Trigger $t1 -Settings $s -RunLevel Limited
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 2) -RepetitionDuration (New-TimeSpan -Days 3650)
Register-ScheduledTask -TaskName "ComfyUI-Watchdog" -Action $a -Trigger $t2 -Settings $s -RunLevel Limited
```

### 任务状态语义（failed / interrupted 的区别）

| 状态 | 含义 | UI |
|---|---|---|
| `running` / `pending` / `paused` | 推理中 / 排队中 / 用户暂停 | 蓝 / 灰 / 黄 |
| `done` | 成功 | 绿 |
| `failed` | 真实失败：提示词为空、ComfyUI 400 校验失败、Workflow 执行出错、代码异常 | 红 |
| `interrupted` | 环境原因被打断：服务重启收尸、机器离线、ComfyUI 不可达、轮询挂起。参数原样保留，点「继续」按原参数重跑 | 琥珀 |
| `cancelled` | 用户主动取消 | 灰 |

服务启动时的僵尸收尸把遗留 `running/pending` 标 `interrupted`（**不是** `failed`）——长任务（H3 单条 15-30 分钟）碰上重启不该变成一条红色失败。历史数据清理：`python scripts/migrate_failed_to_interrupted.py`（默认预览）、`--apply` 实际写库。

前端任务栏只展示「进行中全量 + 最近 5 条终态」，并在 SSE 重连与每 15 秒做一次全量对账，避免断线后页面停在旧快照（线上出现过的 #360「running 100%」）。


### 配置

1. **后台配置面板（推荐）**：左侧导航底部的「⚙️ 配置」。模型档、参考链路的底模、LoRA 根目录、加速方法、服务地址都在这里改，写入 `backend/data/settings.yaml`（运行时生成，不进 git）。生效粒度三种：
   - **模型档即时生效**——下一个任务就按新档跑（单镜显式指定模型或显存不足降档时仍以任务参数优先）；Ollama 模型（写剧本/拆解/续写的本地 LLM）同样即时生效，下一次调用即换；
   - **ComfyUI 安装目录 / extra_model_paths / 注意力后端**——重启 ComfyUI 生效（守护进程每次拉起都现读配置，面板底部「重启 ComfyUI」即按新参数拉起，队列忙时会拒绝）；
   - **服务地址（ComfyUI / Ollama URL）**——重启后端生效（进程启动时写入环境变量）。
   
   保存时会做值校验，写错当场拒绝、不会等任务跑到一半才报错：参考生图只接受 SDXL 族档位（首帧/九宫格模板绑死 SDXL；AnythingXL 这类实为 SD1.5 的档标了 `ref_image: false`，会被挡）；视频位必须真有工作流模板（`vid_wan_i2v_aio` 没有模板，不出现在下拉里）；参考生视频只接受真带首尾帧约束的两档（`vid_h3_turbo` 24fps 带原生音频、`vid_wan22_flf_q4` 16fps 双模型 4 步更省显存；单帧 i2v 模板没有 end_image，选了会 400）；蒸馏 LoRA 必须能在 LoRA 目录里找到；服务地址必须是 `http://主机:端口`；安装目录 / extra_model_paths / LoRA 目录必须真实存在；采样步数必须是整数，注意力只接受 pytorch / sage。请求体结构不对（如 `"models": "abc"`）同样返回 400 而不是 500。
   
   加速项还可关闭 WAN 的 4 步蒸馏 LoRA 并把采样步数抬到 16-24（默认 20），画质更实、耗时更久。

   **音色源（本地）**是同一面板的第四个选项卡：全局可在 `edge-tts 在线` / `本地 HTTP 服务` 之间切换（本地服务支持 GPT-SoVITS `POST /tts` 与 OpenAI 兼容 `POST /v1/audio/speech`，可填地址 / 协议 / 超时并「测试连接」）。音色清单存在 `backend/data/voice_sources.yaml`（运行时生成、不进 git），内置 14 个 edge 音色受保护不可删；自定义音色按「分组 / 显示名 / voice id / 性别」添加，加完配音页下拉立即出现，每条都能单独试听。内置音色固定走 edge，只有 `provider: local` 的条目才走本地服务——切过去不会把现有 14 个音色弄坏。

   **本地音色库**同在第四页签：1248 款真实录音参考音频来自公开音色库 voice.jimu.chat，用 `backend/tools/fetch_jimu_library.py` 一次抓完（571MB、约 1.5 分钟、断点续传，落在 `backend/data/voice_library/`，不进 git）。面板里按名称/编号/分类/标签搜索，按性别（女 336 / 男 803 / 长者 76 / 孩童 33）与 7 大分类筛选，20 条一页浏览；「试听」播原声样本（不经过 TTS，接引擎前也能先挑），「加入」把该条写进 `voice_sources.yaml`（voice = 参考音频绝对路径、provider = local），「批量加入本页」一次 20 条。库与清单分两层，配音下拉不会被 1248 条淹没；接上 GPT-SoVITS / CosyVoice 后这些条目就是 zero-shot 配音的参考音频。

2. **模型注册表**：复制 `backend/data/models.example.yaml` 为 `backend/data/models.yaml`，把 `weight` 改成你 ComfyUI `models` 目录里实际存在的权重文件名（面板里的下拉项就从这份注册表来）。
3. **本机路径**（可选）：`backend/app/config.py` 支持环境变量覆盖——
   - `DRAMA_COMFYUI_INPUT_DIR`：ComfyUI input 共享目录
   - `DRAMA_COMFYUI_URL` / `DRAMA_OLLAMA_URL`：服务地址（面板保存时自动写入）
   - `DRAMA_FFMPEG`：ffmpeg 路径（默认自动探测 PATH，回退 ComfyUI Desktop 自带版）
4. **工作流**：`backend/workflows/*.json` 均为 ComfyUI **API 格式**模板，节点名与你的 custom_node 版本不一致时可在 ComfyUI 里「导出(API)」后同名替换。
5. **本地音色库**（可选）：`backend/.venv/Scripts/python.exe backend/tools/fetch_jimu_library.py` 一次抓取 1248 款参考音频到 `backend/data/voice_library/`（571MB，断点续传，中断后重跑只补缺）；不抓也能用，面板里只会显示一份空库。抓完在「音色源」页签的分类按钮上一键整批写入清单。
6. **本地音效库**（可选）：`backend/.venv/Scripts/python.exe backend/tools/fetch_pixabay_sfx.py --preset core --pages 4 --limit 260` 抓 Pixabay 免版税音效到 `backend/data/sfx_library/`（断点续传，可反复追加；`--preset voice` 专补人声轨）；再跑 `tools/make_sfx_proxies.py` 生成 128k 试听代理（原码保留）。成片页「音频分轨」里挂 BGM 与逐镜贴片音（可开台词闪避），合成时自动与台词轨混合，成品另出「分轨混音版」可直接下载。

### 生产流程（UI 引导式）

1. **新建项目**：填一句话描述（自动带入剧本页）+ 选风格（30+ 预设）+ 全局画幅
2. **剧本页**：生成分集大纲（集数硬保证）→ 写剧本 → 一键拆解（产出镜头卡 + 候选角色/场景/道具）；集数不够点「续写后 10 集」自动接写并逐集出剧本。大纲输入框支持多行粘贴 / 全窗口编辑（Esc 关闭）/ 上传 txt-md 全文，贴着现有设定写更省事
3. **资产页**：确认候选 → 生成**角色 / 场景 / 道具统一设计图**（Qwen-Image 整张版式；角色可给国家形象、场景可填牌匾/招牌文字；角色音色自动分配，试听后锁定）→ 图上字不对就点「📝 改字」框选局部重写
4. **分镜页**：逐镜或批量出首帧（IPA 锁脸）→ 尾帧 → i2v 视频；说话镜自动走 InfiniteTalk 口型对齐
5. **成片**：一键全流程 → TTS 配音 → 混音烧字幕 → 导出剪映草稿 / FCPXML

## 架构

```
backend/
  app/
    api.py               # FastAPI 全部路由
    db.py                # SQLAlchemy 模型 + 轻量迁移
    style_presets.py     # 57 种风格预设（列表显示 39 种）/ 设计图版式 / 方法论提示词组装 / 活人感词库
    settings.py          # 后台配置：运行时读写 settings.yaml + 进程早期注入环境变量（选档覆盖 / 加速开关）
    voice_sources.py     # 音色源：读写 data/voice_sources.yaml（音色清单 + edge/本地 provider 分派 + 服务探测）
    style_vocab.py       # 双层词库：26 风格包 × 14 红果爆款题材包（风格/题材/负面词）
    aspect.py            # 全局画幅桶（SDXL 分辨率桶 + IPA 压长边策略）
    adapters/            # ComfyUI（D 范式结构化覆盖）/ Ollama 适配器
    scheduler/           # 串行任务队列 + SSE + 显存感知选档
    services/
      script_service.py  # 剧本/拆解/提示词组装/模板引擎接入
      golden_structure.py# 爆款结构库：单集秒级节拍表 / 5 题材五幕模板 / 6 类镜头叙事任务 / 跨镜持久状态账本
      shot_service.py    # 首尾帧/i2v/宫格/接力/续写/InfiniteTalk
      asset_service.py   # 定妆照/三视图/超分/img2img 重绘
      text_edit_service.py # 局部改字：框内重采样（框外原样保留）
      text_caption.py    # Ideogram 4 结构化 JSON caption 规则构建（英文文字档）
      voice_service.py   # TTS/语气层/音色治理/成片合成
      pipeline_service.py# 批量编排/剪映&FCPXML 导出
      continuity.py      # 动作节拍/轴线/承接
      dialects.py        # 模型方言层（生成期兜底：时长/负面/收尾约束）
      model_vocab.py     # 模型提示词库（组装期预判下游模型并按模型习惯组词）
      action_vocab.py    # 打斗词库（动作镜自动识别：打击/追逐动量链编排词）
      vfx_vocab.py       # 特效词库（14 类特效镜识别：慢镜/金光/气浪/爆炸…）
  workflows/             # 16 个 ComfyUI API 工作流模板（含 prop_text_inpaint 局部改字、
                         #   prop_text_moss 中文文字、prop_text_ideogram4 英文文字）
    voice_library.py     # 本地音色库：索引 data/voice_library/index.json（1248 款参考音频）分页/筛选/试听/加入清单
                         #   + 分类整批写入（add_category：一次 load/一次 write，1248 条约 1.6 秒）
    sfx_library.py       # 本地音效库：索引 data/sfx_library/index.json + media/，按元数据自动分四轨（BGM/环境/人声/动作）
    audio_mix.py         # 音频分轨编排：data/projects/<pid>/audio_mix/ep<eid>.json（原子写），BGM + 每镜贴片音
  tools/
    gen_style_samples.py # 风格库示例缩略图批量生成（Qwen-Image，同一主体同一构图，断点续跑）
    fetch_jimu_library.py# 抓取积木音色库 1248 款参考音频到 data/voice_library/（断点续传，571MB/约 1.5 分钟）
    fetch_pixabay_sfx.py # 抓 Pixabay 免版税音效到 data/sfx_library/（curl_cffi 过 CF + 全局限速 + 断点续传）
make_sfx_proxies.py  # 为音效库生成 128k 试听代理（原码保留，media_proxy/，增量可重跑）
  data/
    style_samples/       # 57 张风格示例缩略图（384×512 jpg，GET /api/style-samples/{key}.jpg 供图）
frontend/
  src/App.jsx            # 单文件 React 应用（项目/剧本/资产/分镜/配音/成片六页面）
```

## 本地音效库与四轨混音（BGM / 环境 / 人声 / 动作）

成片的声音不是"台词轨独奏"：`voice_service.export_final` 现在按四轨合成——**台词轨**（逐镜 TTS，原有逻辑不动）+ **BGM 铺底**（整集循环、首尾淡入淡出）+ **每镜贴片音**（动作打击 / 场景环境 / 人声反应，按镜头起点用 `adelay` 贴上）。

音效素材来自 **Pixabay 免版税音效库**（约 13 万条，商用免署名），抓取器 `backend/tools/fetch_pixabay_sfx.py`：

```powershell
# 1) 骨架：core 词包（rain/thunder/wind/ocean/whoosh/hit/… 等 65 词）
backend\.venv\Scripts\python.exe backend\tools\fetch_pixabay_sfx.py --preset core --pages 8 --limit 700 --workers 2 --delay 1.2

# 2) 精选扩库：extended 词包（夜间/医院/地铁/电梯/枪械/魔法/钢琴/二胡/情绪 等 132 词）
backend\.venv\Scripts\python.exe backend\tools\fetch_pixabay_sfx.py --preset extended --pages 20 --limit 2600 --workers 2 --delay 1.2

# 3) 人声专补：voice 词包（人群/儿童/耳语/笑喊哭喘咳 等 40 词；Pixabay 人声素材少，单独一轮补 voice 轨）
backend\.venv\Scripts\python.exe backend\tools\fetch_pixabay_sfx.py --preset voice --pages 8 --limit 350 --workers 2 --delay 1.2

# 4) 三组叠加（耗时更长）
backend\.venv\Scripts\python.exe backend\tools\fetch_pixabay_sfx.py --preset all --pages 20 --limit 5000
```

- 断点续传：索引里已有的 id 跳过、已下载且 >1KB 的文件跳过，随时中断随时重跑（分批串行跑，避免两个进程同时写 index）。
- 落地：`backend/data/sfx_library/index.json`（id → 名称/描述/时长/作者/标签/mp3 直链）+ `media/<id>.mp3`，不进 git。
- 抓取靠 `curl_cffi`（impersonate=chrome）+ 线程局部 Session + 预热首页绕过 Cloudflare；突发会触发挑战页，停下来等 1~2 分钟即恢复。
- **规模口径（本机实测）**：实测 298 条约 793MB（长环境音可达 7~8MB/条）；13 万条全量约 **350GB / 20~50 小时**，不做全量镜像。本项目按**精选建库**跑：core + extended + voice 三批共 **4127 条 / 10.4GB**（bgm 473 / amb 2751 / voice 493 / sfx 410），128k 试听代理另占 6.7GB（约原码 63%）；需要更多再按词补跑（断点续传）。
- **原码 + 代理（省带宽）**：原码一律保留在 `media/`（合成混音只用原码，音质不打折）；另生成 128k 代理到 `media_proxy/<id>.mp3`（实测约为原码 50%），`GET /api/sfx/{id}/audio` 默认返回代理、`?quality=orig` 取原码，浏览器试听与下拉预览都走代理。代理可反复增量生成：

```powershell
backend\.venv\Scripts\python.exe backend\tools\make_sfx_proxies.py --workers 2          # 全量增量（源更新/代理缺失才重转）
backend\.venv\Scripts\python.exe backend\tools\make_sfx_proxies.py --limit 500 --bitrate 96k
```

元数据自动分轨（`sfx_library.track_of()`，关键词启发式）：**人声强词优先**（talk/laugh/scream/whisper/applause…，否则"人群底噪"会把全部人群素材吞成环境音）→ `amb`（rain/wind/ocean/forest…）→ `sfx`（hit/whoosh/explosion…）→ `bgm`（music/loop/theme…）→ 兜底 `sfx`。`index.json` 里的 `track` 字段是人工纠正值，优先级最高（UI 上点用途胶囊即可改，空值恢复自动归类）。

**BGM 台词闪避（ducking，可选、默认关）**：「说话时自动压低 BGM」。实现方式不是侧链压缩，而是**按已排布的台词时间区间生成 BGM 的 `volume` 增益表达式**（进出各 100ms 线性斜坡）——因为 `export_final` 本来就知道每句台词的绝对起止时间，这样不引第二路信号、不会把长 filtergraph 里的 BGM 压成数字静音（侧链方案实测在 4~14s 段落直接把 BGM 变成 -91dB 静音）。强度 `amount_db`（默认 12dB，可 3~24 调）换算成剩余增益 `10^(-dB/20)`。

编排与接口：

| 接口 | 作用 |
|---|---|
| `GET /api/sfx?q=&track=&page=&size=&max_dur=` | 库浏览（带 stats：条数 / 已下载 / 体积 / 四轨分布） |
| `GET /api/sfx/{id}/audio?quality=proxy\|orig` | 试听：默认 128k 代理，`orig` 取原码 |
| `PUT /api/sfx/{id}/track` | 人工改轨 `{"track":"bgm\|amb\|voice\|sfx"}`，空串恢复自动 |
| `GET /api/audio-mix?project_id=&episode_id=` | 读该集分轨编排（带解析后的 ok/name + `duck`） |
| `PUT /api/audio-mix/bgm` | 挂 BGM `{ref, volume, fade_in, fade_out}`（未传字段沿用旧值） |
| `PUT /api/audio-mix/shot` | 挂某镜贴片音 `{idx, ref, volume, offset}`（`ref=""` 即清除） |
| `PUT /api/audio-mix/duck` | 台词闪避 `{enabled, amount_db, attack, release, threshold}` |
| `GET /api/episodes/{eid}/final-mix-file` | 分轨混音版（BGM+贴片音+台词，未烧字幕）下载 |
| `GET /api/episodes/{eid}/export-status` | 成片/混音版/字幕就绪状态（`mix_ready` / `mix_file`） |

编排存 `data/projects/<pid>/audio_mix/ep<eid>.json`（**原子写**：tmp + fsync + replace，避免重启时留下 0 字节坏文件）。成片页「音频分轨」面板：BGM 下拉 + 音量滑杆 + **台词闪避开关与强度**、逐镜一行（镜号 / 音效 / 试听 / 音量）、跨轨检索；成片预览区除 SRT 外还提供**「下载分轨混音版（未烧字幕）」**，方便自己再剪一版或换字幕。

## 已验证的低显存实测数据（RTX 4070 Laptop 8GB）

| 任务 | 配置 | 耗时 |
|---|---|---|
| SDXL 出图 | RealVisXL V5 fp16, 480x832 | ~30s |
| **Qwen-Image 2.1 三视图整张版式** | int8 convrot + offload, 1344x768（左特写+正/侧/背+信息栏一次成型） | ~8 min |
| **Qwen-Image 2.1 人物设计图** | int8 convrot + offload, 768x1024 + 67 词短 prompt（中心立绘+服装分层+表情头+材质格+手写标注一次成型） | **~40s** |
| RealVisXL 人物设计图 | fp16, 768x1024 + 67 词短 prompt（同为设计稿版式，无中文标注） | ~25-78s |
| SDXL 三视角拼版三视图 | 正/侧/背 3 次出图 + 背面 img2img + PIL 拼版 | ~5 min |
| Wan2.1 i2v 33 帧 | 480P fp8 + 4 步蒸馏 LoRA | ~108s |
| InfiniteTalk 说话镜 49 帧窗口 | fp8 + BlockSwap 30 块 | ~85 min/窗口 |
| Flux2-Klein 4B 出图 | fp8 offload | ~3-4 min |
| 续写 10 集大纲 + 逐集剧本 | qwen3.5:4b 分批（2 批大纲 + 10 集剧本） | ~9 min |

## 许可与声明

- 代码随取随用；**模型权重不在本仓库**，请遵循各底模（SDXL/Flux/Wan/Qwen）自身的许可协议。
- edge-tts 音色为微软免费接口，纯本地调用无密钥；商用前请自行确认合规边界。

## 演示截图

> 截图均来自本机真实生产会话（演示项目《高武》：3D 国风风格锁、60 集、第 1 集已出 13 镜成片），按后台配置 → 项目 → 剧本 → 资产 → 分镜 → 配音 → 成片的实际使用顺序排列，全部为当前版本界面（含 #104 风格库叠名与风格锁信息条、#106 后台配置选项卡 + 音色源 + 1248 款本地音色库）。

| 步骤 | 模块 | 截图 |
|---|---|---|
| 0 | **后台配置**（顶部分四个选项卡：模型档位 / LoRA 与加速 / 服务与路径 / 音色源（本地），前四类写回 `data/settings.yaml`） | ![配置](docs/screenshots/01_settings.png) |
| 0b | **音色源（本地）**（音色清单从硬编码迁到 `data/voice_sources.yaml`：14 个内置 edge 音色 + 可增删的本地音色；全局切 edge-tts / 本地 HTTP 服务，带连接探测与逐条试听） | ![音色源](docs/screenshots/09_voice_source.png) |
| 0c | **本地音色库**（1248 款真实录音参考音频（公开音色库 voice.jimu.chat，571MB）落到本机，按名称/编号/分类/标签搜索 + 性别与分类筛选 + 分页；试听直接播原声，"加入"或"批量加入本页"写进配音清单；分页条下方一排**分类整批写入**按钮（7 大分类一次进清单，约 1.6 秒）+「清空积木分组」撤销） | ![音色库](docs/screenshots/10_voice_library.png) |
| 1 | **项目中心**（新建项目：名称 + 一句话描述；卡片直达工作台） | ![项目](docs/screenshots/02_projects.png) |
| 2 | **剧本工坊**（全局风格锁只读信息条 + 锁词 / 光影滤镜 / 题材词库 / 画幅与转场开关；大纲、分集列表、本集剧本同屏） | ![剧本](docs/screenshots/03_script.png) |
| 2b | **风格库**（39 种可见风格 / 8 分类，卡片缩略图底部叠风格名，选中项右上角「当前」；点卡片整体切换风格锁） | ![风格库](docs/screenshots/04_style_library.png) |
| 3 | **资产工坊**（角色设计图（三视图 + 表情 + 服装拆解）/ 场景设计图 / 道具设计图，图上「📝 改字」只重画框内文字） | ![资产](docs/screenshots/05_assets.png) |
| 3b | **角色分层白模**（素体 + 15 个独立衣层节点：白衬衫 / 蓝围裙 / 白鞋 / 短发，按层染色、可隐藏素体，GLB 直出 Blender） | ![分层白模](docs/screenshots/38_layered_viewer_front.png) |
| 4 | **分镜时间轴**（逐镜镜头卡：首帧 / 尾帧 / 视频 / 说话镜、参考·动作·摄像、接力与向后重链、续写；顶部分镜进度条） | ![分镜](docs/screenshots/06_storyboard.png) |
| 5 | **配音**（按角色锁定音色 + 语气层，逐句 edge-tts，零显存） | ![配音](docs/screenshots/07_voice.png) |
| 6 | **成片**（时间线粗剪：绿=有视频 / 黄=仅首帧；台词配音 → 混音 → SRT 字幕 → 剪映草稿 & FCPXML） | ![成片](docs/screenshots/08_export.png) |
| 6b | **音频分轨**（成片页四轨编排：BGM 铺底 + 逐镜贴片音（动作/环境/人声），音效来自本地 Pixabay 音效库，支持跨轨检索；合成时 `amix` 与台词轨混合、BGM 循环铺满并首尾淡入淡出） | ![分轨](docs/screenshots/12_audio_mix_search.png) |
| 6c | **本地音效库**（设置页第 4 组：条数/体积 badge、逐条用途胶囊（环境·动作·人声·BGM 一键改轨）、试听） | ![音效库](docs/screenshots/12_sfx_library.png) |
| 附 | **光影滤镜效果**（同镜头只换滤镜词块：左 黄金时刻 / 右 青橙电影调） | ![滤镜](docs/light_grade_compare.png) |

## License

本项目基于 [MIT License](LICENSE) 开源。
