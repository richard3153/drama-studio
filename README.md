# Drama Studio — 纯本地 AI 短剧生产流水线

> **100% 本地生成**：剧本推理走本地 Ollama，画面/视频走本地 ComfyUI，配音默认走 edge-tts 免费音色引擎、可在音色源里一键切到本机自建 TTS 服务 —— **全流程零云端 API、零按次付费、数据不出本机**。
> 为 **8GB 显存笔记本 GPU（RTX 4070 Laptop）** 量身调优：显存感知选档 + 串行调度 + 显存卸载，高端模型也能跑。
> 所有底模档位、参考链路模型、LoRA 目录、加速方法与服务地址都能在界面左侧 **「⚙️ 配置」后台面板**里改，不用动代码。

![Drama Studio](docs/screenshots/04_storyboard.png)

## 标签 / Tags

`local-first` `ai-video` `short-drama` `comfyui` `ollama` `fastapi` `qwen-image` `wan21` `minimax-h3` `infinitetalk` `image-to-video` `storyboard` `film-production` `low-vram` `rtx-4070` `prompt-engineering` `vertical-drama` `face-consistency` `scene-anchoring` `motion-control` `sdxl-refine` `edl-timeline` `audio-ducking` `stem-export`

---

## 用途

把**一句话创意**变成**成片 MP4** 的单机全流程工具：

```
一句话创意 → 分集大纲 → 标准格式剧本 → 导演级分镜拆解 → 角色定妆照（三视图）
→ 场景/道具资产 → 首帧/尾帧 → AI 视频（i2v） → 口型对齐说话镜头 → 配音混音 → 字幕烧录 → 成片
→ EDL 剪辑时间线（入出点 / 整速 / 叠化 / BGM 自动剪） → 四条分轨 + 混音成片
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
| 风格词库 | 58 个风格包：动漫 Danbooru 词系/仙侠/国风水墨/cyberpunk/VFX 特效四要素，负面链防风格串味 | style_vocab.py |
| 题材词库 | 14 个红果爆款题材包反向解析：战神/赘婿/霸总/宫斗…，setting/wardrobe/mood/hooks/negative 五类，光比公式+名场面钩子词 | style_vocab.py |
| 打斗词库 | 动作镜自动识别：打击=发力→接触→受击动量链编排词、追逐=动量+变向，负面挡假打/无重力/血腥 | action_vocab.py |
| 特效词库 | 14 类特效镜自动识别：慢镜/时间静止/金光/气浪/爆炸/闪电/暴雨/雾/花瓣/光柱/狂风/碎裂/水花/闪回，特效必写环境反应防贴纸感，每镜封顶 2 种 | vfx_vocab.py |
| 特效模型侧词库 | 光晕/粒子/接触/冲击四类"只有程序实现过"的效果改由模型绘制时所需的可见结果描述，按镜注入，封顶 2 条 | fx_prompt.py |
| 模型方言库 | 按下游模型组词：Qwen-Image（自然语言长描述/文字渲染/版式跟随）、MiniMax H3（I2V 运动+运镜+氛围音，cfg=1 无负面故全正向）、wan/infinitalk 备用档 | model_vocab.py |
| 自强化词库 | 种子词块 + kept/failed 权重学习：产物提示词反查命中计数，kept≥2 转正、failed≥3 且 kept=0 拉黑；`POST /api/prompt-bank/harvest` 从现存成功产物提炼（过滤画质尾巴/剧情UI词/跨族方言/光照词，视频库只收运镜-物理-氛围类） | prompt_bank.py |
| 导演/表演 Skill 层 | 十套能力：剧本节拍表、一致性四层栈、分镜节奏密度（动作 1.5–3s / 情绪 6–9s）、打斗受力因果链+冲击帧白名单、微表情（泛化情绪拆成眉/眼/嘴/呼吸+幅度）、情绪拆解表、ACTING 8 维、CINEDANCE/HIGGSFIELD 的 MCSLA 与"一镜一运镜"守卫、九宫格场景视角、漫剧打斗场景材质适配。进提示词的只有 ≤2 条 / ≤28 词，其余是流程约束 | director_skills.py |

> 双层叠加规则：画风层 × 题材层正交组合；角色三视图只取风格锚，防特效/题材词污染设定图。模型方言层（组装期按下游模型组词 + 生成期兜底）详见下方方法论。

### 三、资产生成与一致性

| 模块 | 功能 | 技术 |
|---|---|---|
| 角色资产 | **三视图 + 胸像特写**版式（#316，21:9 / 2520×1080，所有标注由 PIL 渲染）：面部特写（胸像）+ 正面 / 侧面 / 背面三格，四格**同一高度、同一比例**（三视格 589×884 正好 2:3，与 640×960 的生成图同比例 → 零拉伸），格下中文标签，标题带写角色名 + 国家形象 + 5 色卡。**为什么从设计板改回来**：1480×1250 的 board 版式把面部特写塞进 660×380 的大格，还是把正面图上部 42% 直接放大（头比整个人还大），而三视格只有 212×318 —— 用户看到的就是"三视图和正脸特写比例不一致、整张图被压缩失衡"。现在出图 **4 次**：三视图整图（一张画布出、`_cut_turnaround` 三等分裁，天然同脸真转身）+ 从正面整身裁出的胸像（`_bust_crop`：裁切高 = 整身高 / 1.7，`_bust_closeup` 走 Qwen img2img denoise 0.38），`paste_cover` 统一缩放居中裁切、**绝不拉伸**。**服装不上角色板**（迁到道具域的服饰版式，见下一行）、**表情不上板**（表情由分镜提示词 `facial state:` 逐镜注入，本来就在分镜侧）。`face_ref` 512² 从胸像裁，自动写 `face_lock_path`。旧 `board` 版式保留为可选档 | Qwen-Image 2.1 int8 / SDXL |
| 一致性锁 | IPAdapter 锁脸（单人/双人链式双 IPA）+ **锁脸治理**（meta 感知判定不再误拒裁脸图、特写/像素面积择优喂参考、角色级默认脸锁钉死参考版本） | ComfyUI |
| **角色颜值层**（美型 / 帅气，可回退） | 三档 `glow`（仙气美型，玄幻/古偶/甜宠默认）/ `fresh`（清透自然，都市默认）/ `raw`（粗粝写实，犯罪/战争/废土默认，**与引入前逐字一致**）。一整层同时管四件事：正向美型词块（`delicate refined facial features / luminous translucent skin / bright expressive eyes with clear catchlight`，男 `handsome, refined masculine features`）、皮肤质感、主光是否给亮面与眼神光、负向是否保留反美词。起因是 photo 族原本写死 `flawless doll face / poreless glass skin / dead glassy eyes / no studio rim light` + 每镜撒 `pores and blemishes` + 服装词 `tattered / grimy`，合起来等于明文禁止"好看的脸"。**特写镜另有两道守卫**：摘掉下半身服装词（否则 `close-up` 与 `白裙+白鞋` 打架，出一颗巨头 + 一个站地上的小人），并把裁切位写死（`head and shoulders, cropped at the chest`，负向挡 `full body / legs / feet / wide shot`）。详情见 `docs/beauty_layer.md` | beauty.py + Qwen-Image 2.1 |
| **服饰走道具域**（服装从角色板挪过来，恒为「一件衣服、没有人」） | 道具实体命中 `is_costume_prop()`（长袍/裙/制服/铠甲/冠/靴…，带"纹/招牌/图"等反例排除）时，道具设计板换成服饰版式：**整身平铺 / 正·背两面 / 面料与刺绣**三格（1024×1216、1216×832、1216×512）。三个真坑都在实测里撞出来的：① 提示词原本复用角色槽位的 `clothing` 字段，而道具实体根本没有这个槽位 → 提示词退化成「exactly one outfit: 」（衣服名是空的），主视格出成"五六个小人站一排贴在羊皮纸上"；现在 `_costume_text()` 双源取文（角色 `clothing` 或道具 `subject/material/details`），尾部虚词自动剪掉。② "隐形模特 / ghost mannequin" 这种电商写法在背面格**长出光头**——模型理解成"有身体没脸"；改成两张平铺（正/背各一张）彻底断掉画人的可能。③ 面料格没有任何颜色锚，模型按"刺绣 + 蕾丝"自己编出一套粉色内衣；现在把 `material`/`subject` 的颜色与材质钉进正向，并要求"布料填满画面、看不到整件衣服的轮廓"。负向统一走 `COSTUME_NEG`（人/模特头/裸肤色/内衣/重复套/衣架/文字），已实测三轮。**裙装不加裤**由 `_outfit_neg_extra()` 继续兜（否定词写进正向＝反向招引） | asset_service.py + design_board.py |
| 资产进分镜（**首帧参考链路**） | 首帧不再是"靠文字描述重新猜一个人"：走 Qwen 通道时把角色的 `face_lock_path`（= 设计板上的面部特写裁图）作为**参考图**喂进 `TextEncodeQwenImage21.images`（resolution=0，按原分辨率编码进序列）。参考图只定身份、不定构图——与"当 init 做 img2img"是两件事，后者会把构图一起锁死。多人镜**不传**（两张脸同时进编码器会互相污染，实测把白发的神秘人画成第二个黑发少年）；物件特写镜也不传（画面里本来没脸） | Qwen-Image 2.1 |
| 场景锚定 | 场景锚定图**三级回退**（手动锚→iso 布局图→最新场景图，一键批量补齐）+ 末帧接力，跨镜背景漂移压制 | ComfyUI |
| 场景资产（**场景设计板**：分格出图 + 程序拼版） | 版式（对齐 RunningHub 无限画布 RHTV 的环境设计板）由 **PIL 拼出来，不由模型画**：主视角·建立镜头 + 第二视角 + 平面布局（顶视）+ 材质与光影四格（「材质与光影」格按材质词优先取主体：座椅布/座套 → 扶手/立柱/金属 → 地板/地砖 → 玻璃 → 墙面；一个都没命中才退到「座椅软包 + 金属扶手」，不再拿 `elements` 首项去拍微距），左侧中文信息栏（空间/时代/要素/光线/氛围）、底部 5 色卡带 HEX，标题与所有标注都是真中文（模型一画版式必出伪字，这是被用户否决过两轮的事故）。开工顺序：**4 次单主题出图**（`generate_scene_board`，每次 40–50 秒）→ `compose_scene_board` 拼版 → 额外存一张主视角纯净图（`plain_view`）当分镜锚图。**槽位为空也照样走拼版**：`_fallback_slots()` 用「名字 + 去掉套话的描述」补最小槽位（场景填 `space`、道具填 `subject`），只有连名字都没有才拒绝——此前空槽位会静默回落到旧的「单张设计图」通道，那是"场景又变回单图 + 满屏伪字"的真凶 | Qwen-Image 2.1 + PIL |
| 场景一致性（**同空间分组**） | 一个空间被拆成多个机位（深夜公交 / 公交车过道 / 公交车前门）时，三张板子必须像同一个物理空间：`scenes.set_key` + `scenes.set_canon`（`POST /scenes/{sid}/set-group`，或 `POST /projects/{pid}/auto-scene-groups` 按场景名最长公共子串 ≥2 字自动分组）。组内**共用一句外观锚文本 + 同一个 seed（`md5(set_key)`）+ 同一张锚图**（非主场景的锚指向组内主场景的主视角纯净图），所以座椅布料、扶手管径、车窗比例、地板材质逐格一致，只有各自 `light` 槽位不同。资产卡用 `🔗 组名` 标出归属，`🔗 同组` 按钮改/退组 | Qwen-Image 2.1 + SQLite |
| **设计板比例校准**（场景/道具，`#317`） | 版式不再是手填像素框：`_grid_scene_boxes()` / `_grid_prop_boxes()` 按**原料图的真实宽高比**算每格高度（`_cell_h(w, src) = w / (iw/ih)`），画布高度也跟着内容走。旧框是手填的，`_paste_contain` 按 `min()` 缩放 → 材质格（1024×768 的图塞进 1.88 的框）**填充率只有 0.709**、左右各留 148px 白条，道具多视图格 0.742，四格的空边宽度与主体缩放比各不一样，读起来就是"比例不协调"。现在同宽格子的缩放比一致、填充率 0.999–1.000（1.000 = 铺满无白边）；场景四格原料统一 1216×688（16:9），道具 hero 1024²、多视图 1216×832、材质 1216×512 各按自己比例占格；服饰版主视 1024×1216 时自动变 620×736，不用再改版式。**设计图的形式一点没动**，只把格子比例钉死 | design_board.py |
| 道具资产（**道具设计板**：分格出图 + 程序拼版） | 立体道具：3/4 主视 + 正/侧/顶三视（一张横图切三格）+ 材质微距；扁平纸面道具换「俯视平铺 + 正面/背面 + 纸纹墨迹」，**背面内容由 `back_content`（缺省回退 `paper_spec.back`）单独给，绝不与正面重复**。信息栏（类别/材质/年代/细节/用途/互动）与色卡同样是程序渲染；纸类板底再挂「正面 / 背面 内容参照」两栏，写明该写哪些字，供人工核对与「📝 改字」局部重绘。道具三分类不变（核心叙事/角色连接/环境氛围——氛围道具并入场景不独立生成） | Qwen-Image 2.1 + PIL |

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
| **生成中实时预览**（#309，借鉴 tela 的 `--preview`） | 5–10 分钟的单镜渲染从"黑盒干等"变成"看得见在画什么"：ComfyUI 以 `--preview-method auto --preview-size 384` 启动（latent2rgb 纯数学近似，不加载模型、几乎不吃显存），采样途中把潜空间解码成 384px 小图经 `/ws` 推出 → 后端节流 1.2 秒/帧落 `data/_preview/last.png` → 前端任务条右下浮窗每 2.5 秒取一帧（`GET /api/preview/latest`，`no-store`，无帧 404 则显示"暂无预览帧"）。**两个硬约束**：① ws 必须**先建连再提交**（先 POST 再连 `/ws` 收不到任何 progress/预览）；② 预览帧头是**大端** `>I`（`00 00 00 01` + 4 字节图片类型 + 图字节）。预览只是构图/动作参考，颜色与细节不可信，不能当质检依据 | comfyui_adapter + api + App.jsx |
| **白模当几何硬条件**（#310，previz → H3 Fun-ControlNet Depth） | 把 `#123` 的 3D 白模从"给人看的参考图"变成"喂给模型的空间约束"，治反复出现的站位漂移 / 多人生成乱：Blender **CYCLES CPU** 渲 `Camera Data > View Distance`（逐像素精确值，零推理成本；EEVEE 里该值恒 0 会整张纯白），`MapRange` 归一 + 纯 emission + 0 反弹 + 4 采样，544×960×124 帧整条只要 **3.7–7.3 秒**；序列按几何指纹（人/道具/场景/机位/焦段/blocking/画幅 sha1[:10]）缓存，同名不重渲；喂 `VHS_LoadVideoPath(format=None)` → `MiniMaxH3FunControlNetApply`（`strength` 0.7 / `end_percent` 0.75）→ `BasicGuider.model`，全程在 `video_h3_funcontrol.json` 里，失败自动退回纯 i2v。**"只锁壳体"是更安全的默认**：分镜没写 `blocking` 就只渲场景（不带替身人、且关掉房间模板的默认桌子），写了才连人锁。实测 25 帧热态 **129s → 96s**（短片上近乎零成本），124 帧冷启动 **约 75 分钟**（8G 卡显存换页，超线性）——所以默认 `off`、按镜开 | `app/services/previz_depth.py` · `workflows/video_h3_funcontrol.json` · `blender_previz.py` · `shot_service.py` · 见 `docs/previz_depth_control.md` |
| **抠图 · 透明底 PNG**（#311，本地 BiRefNet） | 资产卡「✂️ 抠成透明底」：把主体抠成带 Alpha 的 PNG **新版本**（原图不动），拿去贴纸 / 合成 / 换背景。走本机 `BiRefNetRMBG` 节点（General 844 MB / Portrait 844 MB），**按资产类型自动选档**——角色与定妆照走 Portrait（发丝更细），道具场景走 General；`mask_blur` 羽化、`mask_offset` 扩/缩边可调。**两道自检**：透明像素占比为 0（没抠到）或 >99.5%（抠光）直接报错，不悄悄交废图；产物 meta 记 `op=cutout` + `parent_asset_id` + `alpha_ratio`，卡片版本历史可回退。**为什么不用 imgly/background-removal-js**：那是 AGPL-3.0 且默认从 CDN 拉 ONNX 模型，与"全本地离线"冲突；同族权重本机已有，走任务队列还不另开进程抢 8G 显存。实测一张 1520×1504 的人脸参考：首次含权重加载 57 s，`alpha_ratio 0.8434`，人脸/发髻/肩线保留 | `workflows/cutout_birefnet.json` · `app/services/cutout_service.py` · `POST /api/assets/{aid}/cutout` · 见 `docs/radar_landings_311.md` |
| **抠图 · 纯 CPU 通道（不占显卡）**（#315/#193） | 上面的 BiRefNet 准，但**必须等显卡空**——8G 卡跑 i2v 批出时抠一张图排队几十分钟，而它本身只是 1024² 单帧前向。并一条 `engine=cpu`：`briaai/RMBG-1.4`（ISNet）ONNX + backend 自带 venv 的 `onnxruntime`，**零新增依赖、不碰 torch、不吃显存**。`engine=auto`（#319 定档）：**显卡空闲就上 BiRefNet（边缘更细）**，显卡在忙才走 CPU 通道（不等队列）；CPU 出错自动退回 BiRefNet 并把原因记进 `cpu_error` 不吞任务。CPU 通道**并发上限可配**（后台「⚙️ 配置 → 任务队列」1–4，默认 1，改完下一条派出即生效、不用重启），排队态明写「CPU 通道占满（并发上限 N）」。**A/B 实测反直觉**：全量权重 476–506 ms，量化版反而 902–942 ms（多一层 quantize/dequantize），蒙版 IoU 0.998、差异像素 0.03–0.09% → **全量排第一、量化兜底**。实测产物透明 58.8% / 半透明边 4.8%，发丝与玻璃灯罩都保住 | `app/services/cutout_cpu.py` · `models/cutout/rmbg14.onnx` · `POST /api/assets/{aid}/cutout {"engine":"cpu"}` · 见 `docs/cpu_cutout_asr_318.md` |
| **已有音轨 → 逐句字幕对齐**（#315/#194） | 补的是旧缺口：字幕时间轴以前**只能**来自 TTS 合成时长，外录人声 / 换配音 / 改台词之后就没辙。本地 `whisper-large-v3`（HF 缓存已有全量权重，跑在 ComfyUI 的 torch venv，子进程常驻）→ **VAD 先切静音**（0.55 s 间隙；不做这一步整条喂进去前 25 s 吐"点赞订阅"幻觉）→ 语音段**压成 ≤20 s 的块**识别（whisper 每段固定吃 30 s 窗口，逐段调用 147 s 音频要 120 s；窗口 28 s 会被静默截断）→ packed 时间轴按标点分句、按字权重摊时间 → 逐句映射回原时间轴、边界吸附到静音、跨静音按语音时长切字。产物 `<音轨名>_asr.srt` 与原字幕并存，`offset` 可整体平移。**烧录字幕固定吃 TTS 时间戳**（`final_ep{eid}.srt`），识别结果只作外录/校对（#319 定档，`out_name` 抢占烧录源会被 400 拦下）。**实测 ep12（147.21 s 台词轨）**：20 句起点与真实能量起点 \|误差\| 均值 **0.05 s**、最大 0.29 s；RTF **0.29**（49.5 s 含加载）；与旧 TTS 时间戳那份比起点恒偏 +2.72 s，判定是旧 SRT 出自更早剪法而非对齐误差 | `app/services/_asr_worker.py` · `app/services/asr_service.py` · `POST /api/episodes/{eid}/align-srt` · `GET /api/episodes/{eid}/asr-srt-file` · 见 `docs/cpu_cutout_asr_318.md` |
| **全程序体检 · 7 处修复**（#318） | 一次 `compileall`+导入+199 路由去重+31 条 GET 冒烟+逐页控制台+DB 一致性（631 资产 / 67 镜零缺文件）全会之过后，定点修掉 7 个真缺陷：① `/api/tts/kitten/status` 不再拉起 1.7B 模型（25 s → **0.02 s**，`?warm=1` 才预热）；② 抠图产物名带 `_t{task.id}`，同源图抠两次不再互相覆盖（3 条实测文件名各异）；③ `align-srt` 加音频扩展名白名单 + `out_name` 只取文件名 + 自动补 `.srt`；④ `KITTEN_DEVICE` 默认值改回文档承诺的 `cpu`；⑤ 启动加**单实例闸门**（第二实例在导入副作用之前 exit=2）；⑥ ASR/Kitten 子进程 `watch_parent()` 父死自退（实测 **5.2 s** 退出）；⑦ **CPU 任务不再堵在 GPU 串行闸门后**——`engine=cpu` 的抠图与 `asr_align` 走轻量通道，`gpu_guard()` 保证真要用 GPU 的兜底路径仍回来排队。**实测**：`edit_render` 占锁跑 conform 时插一条 CPU 抠图 **1.2 s 完成**、render 仍在跑；两条 `engine=comfy` 仍严格排队且无死锁 | `backend/app/scheduler/queue.py` · `backend/app/main.py` · `backend/app/api.py` · `app/services/{cutout,kitten,asr}_service.py` · 见 `docs/healthcheck_318.md` |
| **人脸修复 · GFPGAN v1.4**（#313，全本地） | 资产卡「🙂 人脸修复」（带强度滑杆 0.3–1.0）+ 分镜卡「🙂 修脸」/「🙂 修脸(视频)」：SCRFD 找人脸转正 → GFPGAN 512 重建五官 → 羽化贴回，**只改脸，构图/光线/身份不变**。资产产物是**新版本**（原图不动，带 Alpha 的抠图资产会把 Alpha 搬回来）；镜头帧/视频是"换指针不删旧文件"——视频走抽帧→逐帧修→`h264_nvenc` 重编码 + 音轨 copy，产物 `<原名>_face.mp4` 接替 `shot.video_path`。**不装 gfpgan 包**（它拖的 basicsr 在 torchvision 0.17+ 已 import 不了），只用 vendored 网络结构 + `GFPGANv1.4.pth`，跑在 ComfyUI 自带的 torch 上。实测：资产图 2.9 s/张，视频 **0.18 s/帧**（106 帧 19.1 s）；小脸（<24px）主动跳过，收益在放大后的近景/特写 | `tools/face_restore_cli.py` · `app/services/face_restore_service.py` · `POST /api/assets/{aid}/face-restore` · `POST /api/shots/{sid}/face-restore` · 见 `docs/face_restore_313.md` |
| **Wan2.2-Fun-5B-Control-Camera 相机档（已出图）**（#313②/#315，全本地） | 让 ComfyUI 认得 `in_dim 100` 的 5B 相机权重（原本 `Could not detect model type`），自定义节点运行时追加 `WAN22_FunControl_Camera_5B` 一档，**不改 ComfyUI 源码**。补上 48 通道 `wan2.2_vae`（1.41 GB）后**真出片**：同一 seed 同 prompt，`Static` 首尾帧几乎不动、`Zoom In` 从第 1 帧到第 33 帧明显推近——**相机控制有效**。**两处旧错判已推翻**：相机入口是 **24 通道 + PixelUnshuffle(16)**（不是 96，官方 config 的 24 才对），`WanCameraEmbedding` 的 24 通道**直连即可、不需要 96 通道桥**（24 = 6 plücker × 4 帧时域打包）。三个坑：① 8 GB 卡**必须 `--lowvram`**（默认实例 fp8 也 ten 分钟不返回，lowvram 后 480×832/33 帧/20 步 **231–271 s**）；② fp8 会把相机适配器降精度，而 **6144 通道卷积在 cuDNN 无 fp8 内核**（单次 >7 分钟），插件挂钩子自动转回 bf16；③ 这版节点输入是 `ref_image` 不是 `start_image`，塞后者不报错但整片发黑。**定位：验证档 + 一次性运镜镜，不进主链路** | `tools/comfy_plugins/wan_fun_camera_profile/` · `tools/run_wan5b_camera.py` · `tools/probe_wan5b_camera.py` · 见 `docs/wan5b_camera_profile_313.md` |
| **Kitten-TTS-2 接入（默认关闭，中文档已收档）**（#313，全本地） | 1.74B 语音语言模型 + meanflow 声码器，115 个内置音色（含 `ChineseXianxiaMaster` 等四档中文），零样本克隆，`.kitten:<音色名>` 写法直连、中文台词+参考音时优先试它并失败自动退 IndexTTS-2。**实测英文正常（1.14 s 音频 / 17.5 s）；中文换过两种权重打包（packed / emb4）与参考音频 in-context 共四种组合，全部失败——要么塌成 0.16–0.20 s 气音，要么跑满上限不收敛（900 token 27 min、250 token 18.5 min 都没产出），故默认 `KITTEN_TTS=0` 不接管中文档，中文继续走 IndexTTS-2**；`KITTEN_WEIGHTS` 可切 `packed`/`emb4`/`full` 做 A/B；`GET /api/tts/kitten/status` 看状态与音色 | `app/services/kitten_service.py` · `_kitten_worker.py` · `GET /api/tts/kitten/status` · 见 `docs/kitten_tts_313.md` |
| **previz blocking 写实**（#312） | 白模里的人不再"左/右二选一 + 一律 ±0.55m + 全看镜头"，而是**按 blocking 文本算米数**：方位档（画面最左→最右 14 档）先归一化，再把跨度换成真实距离（贴身 0.30 / 并肩 0.45 / 拉扯 0.50 / 一臂 0.60 / 隔挡 1.25 / 对峙 0.90 / 几步 1.90 / 远端 2.80 m；没写就按景别给默认社交距离 0.75–1.50）；纵深按米推进并支持"挡在某人前 / 在其身后"±0.9m；朝向解出背身 180°、背影 165°、面向某人（按两人连线反解）、侧身 ±65°；**过肩镜单独收口**——"过肩"字样前最近的名字扛肩、前景者 165° 背身、机位退到其身后 2.0m 横向让 0.24m 瞄两人中点，不再渲成两人并排 | `app/services/blender_previz.py` · 见 `docs/blocking_realism_312.md` |
| 可视化 | 分镜时间轴（镜头卡：参考图/提示词/参数全溯源）、参考溯源窗口（可换角色/场景参考）、提示词模板编辑器、全局画幅设置（16:9/21:9/4:3/9:16/3:4/1:1）；生成设置区为两列自适应网格（标题→控件→说明三段式，开关做状态卡片，开启高亮） | React + Vite |
| 图片增强 | 单张超分放大（两种引擎：ESRGAN 4x 秒级 / SeedVR2 3B 修复式，后台「放大引擎」可选；`POST /api/upscale-image` 可逐次指定）、初图 10% 自动微调 | ComfyUI |
| RHTV 可视化控件 | 对齐 RunningHub 无限画布，把"靠提示词碰运气"的地方做成按钮：**导演台**（镜头卡 🎥 → 13 条运镜预设 + 7 组按钮：景别 / 机位 / 运镜 / 速度 / 焦段 / 焦点 / 转场，每个按钮带一行"画面后果"副行；点一下即写字段并**零 LLM 整集重算提示词**，机位词（low-angle / over-the-shoulder / dutch angle…）进首帧与关键帧，位移型运镜或人物轨迹自动挂尾帧）；**风格库**（**列表 40 种 / 收录 58 种，8 分类**——动漫卡通 15 / 国风东方 5 / 摄影写实 7 / 插画数字 13 / 复古未来 7 / 潮玩3D 6 / 暗黑废土 2 / 设计工程 3，其中**只显示 AI 短剧 / AI 漫剧用得上的 40 种**（参照 liblib.art 生图风格模型库扩充：日系厚涂 / 国漫新番 / 90 年代赛璐璐 / 彩铅 / 炭笔 / 马克笔 / 孔版印刷 / 木刻版画 / 剪纸 / 不透明水彩 / 盲盒潮玩 / 黏土定格 / 毛绒玩偶 / 体素 / 等距2.5D / 硬表面机甲 / Y2K 千禧 / 蒸汽波 / 暗黑哥特 / 废土末世 / 工程蓝图 / 科技线框 / 玻璃拟态霓虹）+ 搜索 + 缩略卡片网格，分类由 `/api/director/meta` 动态下发、前端零硬编码，点卡片整体切换项目风格锁并重组装全部资产提示词；每张卡片配**示例缩略图**（本地 Qwen-Image 批量生成，同一主体同一构图、只换风格锁，`GET /api/style-samples/{key}.jpg` 供图； 把风格名压在缩略图底部渐变条上、选中项右上角挂琥珀"当前"角标）+ 剧本页风格锁改为**只读信息条 +「🎨 打开风格库」单入口**；**人物调节**（面部 / 表情基调 / 发型 / 妆容 / 体型 / 姿态 / 服装质感 / 随身饰物 8 组 47 chips，点选替换槽位、再点取消，直接进设计图提示词） | `app/director.py` · `GET /api/director/meta` · `POST /api/shots/{id}/director-apply` |
| 图上的文字（**局部改字**，角色/场景/道具三类 · ） | 令牌铭文 / 符箓榜文 / 契约账册 / 票券告示这类"画面主体就是文字"的道具，以及**角色设计图上的手写标注、场景设计图里的牌匾 / 门额 / 招牌**，一律先用本地底模生成整张图（Qwen-Image 实测五字全对），**字不对时在原图上只重画文字那一块**，而不是整图重渲：资产卡「📝 改字」（`image_ids` 非空即出现，三类资产都有）→ 在图上拖框圈住文字区 → 填要写的字 → 提交。实现是 `VAEEncode(原图)` → `SetLatentNoiseMask(mask)` → `KSampler(denoise 0.88)`：框外 latent 原样透传，所以纸纹 / 折痕 / 朱印 / 边框 / 水墨 / 光影一点不动，只换字（羽化 mask 防接缝）。零 token、零云端。**默认框按资产类型取**（后端 `DEFAULT_BOX_BY_KIND` / 前端 `TEXT_BOX_BY_ETYPE`，前后端数值一致）：道具 `(0.335, 0.195, 0.30, 0.545)` 对准中上竖排大字段、场景 `(0.26, 0.22, 0.48, 0.26)` 对准门额 / 牌匾横块、角色 `(0.04, 0.86, 0.92, 0.11)` 对准底部标注通栏；可拖框微调、可调重绘强度 0.6–0.98。提示词按 `surface_kind` 换载体语境（物件表面随弧度 / 门额墙面随透视 / 设计图纸手写标注），`lang` 由 `text_prop.detect_lang` 自动判中英，英文改走 "clean printed capital letters, correct spelling, evenly spaced on one line"。产物沿用源图 kind 落库，直接追加到对应卡片版本历史。**注**：此前"带文字道具整图走 GPT-Image 2.5"的通道已彻底移除（配置面板、settings 段、云端 HTTP 调用全删）——该模型是闭源 API、没有可下载的本地权重，整图生成还会换构图/换纸纹，不满足"只改字" | `app/text_prop.py` · `app/services/text_edit_service.py` · `workflows/prop_text_inpaint.json` · `POST /api/assets/{aid}/text-edit` |
| 图上的文字 · **自动迭代判字** | 「📝 改字」默认开自动迭代：每轮画完用**本地 OCR**（RapidOCR / PP-OCRv4 ONNX，CPU 即可跑，零 token、零显存占用，不与 ComfyUI 抢 8G 卡）读一遍框内的字，与目标逐字比对；不达标就按生成情况**重新框选再画**，直到读对或用完轮次（默认 3 轮，可选 1–5）。判定口径：中文短句（≤4 字）要求全对、长句命中 ≥90%，英文单词 ≥85%，另看 OCR 置信度；尺寸标注（300 / 507.68 / 620×840）不算文字内容，判定前剔除。缩框**看情况而不是机械等比缩小**：目标字只占框的一部分（<55%）时收到"目标字最集中"的那一块、面积压到上一轮 85% 以内；目标字本来就占满框（竖排五字顶到框边）时**不缩**——实测缩到 26%×46% 会把第五个字切掉、出「券」+ 叠笔残影。短边到 56px 即停（再小模型写不出清晰字）。每轮换 seed、重绘强度 +0.05（上限 0.95）、第 2 轮起追加"蒙版内原有字形必须完全擦除，不得保留旧笔画或残影"，并且**每轮都回到原始图重画**（不在上一轮产物上再叠一遍，否则错字残笔会一层层堆着，越迭越糊）。能定位到"具体是第几个字写错了"时（整串 ≥3 字、OCR 读数与目标逐位对齐），**把框收窄到那一个字**、提示词也只写这一个字——整段重写经常"改对一个、又写坏另一个"。**落库取最好的一轮而不是最后一轮**（按命中率 + 置信度挑），中间轮文件物理删除；连续两轮读不出字、或命中率不再提升会自动停，不白烧时间。弹窗里可开/关、选轮次，任务进度与结果里能看到每轮命中率、框尺寸与 OCR 读数。**已知盲区**：旧字的下半截若落在框底之外，会以一小块"残笔"留在图上（OCR 不把它算作字，判定看不出来）——拖框时把下缘多留 5% 即可；发光红字 / 极小标注 OCR 读不出，会在两轮后判"读不出字"停止 | `app/services/text_ocr.py` · `app/services/text_judge.py` · `app/services/text_edit_service.py` · `POST /api/assets/{aid}/text-edit` |
| 带文字道具 · 双本地文字模型 | 带文字道具按**要写的字**自动分流，两条都是本地权重、零云端：**中文 → MOSS-Image SFT INT8 + 8 步 DMD 蒸馏**（`img_moss_text`，768×1344 约 36–40 秒；毛笔竖排五字逐字准，皱纸 / 朱印 / 水墨 / 边缘光保真）；**英文 → Ideogram 4 fp8 双模型 + Qwen3-VL 8B 编码器**（`img_ideogram4_text`，`Ideogram4Scheduler` 20 步、`CFGOverride` 3.0（0.7–1.0）、`DualModelGuider` cfg 7、mu 0.0 / std 1.5，约 85 秒；`QING YUN SECT TOKEN` 逐字母准确）。**Ideogram 4 必须吃结构化 JSON caption**：自然语言 prompt 一律回灰底「Image blocked by safety filter」（连 "a red apple on a wooden table" 都被拦，int8 与 bf16 编码器均复现），换成 caption 结构立刻正常 —— 英文档由 `text_caption.build_caption()` 用槽位现拼 caption；两条硬经验：obj 描述里必须剔掉要写的同一串字（否则模型把文字画两遍、重叠错位），文字块要给"宽块 + 每词一行"（窄高块会把 `SECT` 压成 `SEC` 并混入中文伪字）。中文档反向强调"画面中只出现这几个字"，压掉周边装饰小字。分流位置 `asset_service.generate_asset`：`role=prop` + 有 `surface_text` + 未显式指定 `model_key` → `text_prop.detect_lang` 判语言 → 点名 `img_moss_text` / `img_ideogram4_text`（两档 `auto: false`，不会被自动选档误选）；文字档画幅强制 16 倍数（`Ideogram4Scheduler` / `EmptyFlux2LatentImage` 的硬约束）。 | `app/text_prop.py` · `app/text_caption.py` · `app/services/asset_service.py` · `workflows/prop_text_moss.json` · `workflows/prop_text_ideogram4.json` · `data/models.yaml` |
| 光影 / 色彩滤镜预设 | 对齐 RHTV 图片/视频节点底部的"滤镜条"：18 条预设（**光线 12**：黄金时刻 / 蓝调时刻 / 阴天柔光 / 烛火暖光 / 月光冷调 / 霓虹夜 / 正午硬光 / 柔光棚拍 / 逆光剪影 / 底光诡异 / 窗棂光柱 / 薄雾漫射；**色彩 6**：青橙电影调 / 漂白高对比 / 胶片低饱和 / 国潮高饱和 / 黑白水墨 / 奶油柔粉），点选即把成套光影词塞进首帧提示词，一串镜头观感自动统一。**三级作用域**：单镜（导演台）> 全片（剧本页「全片光影 / 色彩」下拉）> 空（各镜自己的光位描述）。**纯提示词层，零 token、零云端调用**：写入即本地重算全项目提示词（不重跑 LLM），无后期 LUT、无额外模型；只进图片侧（首帧 / 尾帧 / 关键帧），不进 I2V 视频提示词（避免逐帧重新想象颜色导致闪烁）。分镜短模板只给 4 词短版词组，防止挤掉内容项 | `app/light_grades.py` · `GET /api/director/meta` · `POST /api/shots/{id}/director-apply` · `POST /api/projects/{pid}/light-grade` |
| 研究雷达（#300 / #314） | 「📡 雷达」页：每天从 GitHub / arXiv / hf-mirror 三处免费源头检索一轮，只留能本地落地的技能/方法论/程序。**每条先跟本程序已有实现对照**（重合度、撞上哪项已有能力、现有天花板、本机未解前置），再过**六关技术可行性**（运行面 / 显存 / 交付形态 / 许可 / 纯离线 / 前置依赖，逐关给 ✓△✗），写出优势/劣势，最后**按适配度从高到低排**（缺口 34% + 可行性 30% + 增量 22% + 质量 14%），并给「适用 / 部分适用 / 不适用」三档结论。云端与收费项硬剔除，强著佐/非商用/未标注许可一律标"只参考思路"。程序不改代码，采用/搁置/不采用由人拍板，记录跨轮保留。启动时距上次满 24h 自动跑，后台协程、不占 GPU | `app/services/radar.py` · `tools/radar_recheck.py` · `GET /api/radar` · `POST /api/radar/scan` · `POST /api/radar/decide` |
| 后台配置 | 顶部六个选项卡管全部参数：**模型档位**（6 个模型档：生图 / 生视频主链路 / 写实参考生图 / 动漫参考生图 / **参考生视频（H3 turbo / Wan2.2 首尾帧 Q4 两档可选）** / 口型）、**LoRA 与加速**（LoRA 根目录、4 步蒸馏 LoRA 开关、注意力后端 PyTorch / SageAttention、WAN 采样步数）、**任务队列**（CPU 通道并发上限 1–4，即时生效，面板同时显示运行时真实值）、**服务与路径**（ComfyUI / Ollama 地址与安装目录、extra_model_paths）、**音色源（本地）**（全局切 edge-tts / 本地 HTTP 服务、协议与超时、音色清单增删与逐条试听、连接探测，以及 **本地音色库：1248 款参考音频搜索/筛选/分页、原声试听、单条或整页批量加入清单**）。模型档即时生效；安装目录/extra_paths/注意力重启 ComfyUI（守护进程现读配置）；服务地址重启后端。保存时校验档位与 family，写错当场拒绝。**无任何云端出图 key 配置**——图片与语音链路全本地 | settings.py + voice_sources.py + voice_library.py + `/api/settings` + `/api/voice-sources` + `/api/voice-library` |

### 七、剪辑与成片（分镜=粗剪 → 时间线成片）

| 模块 | 功能 | 实现 |
|---|---|---|
| EDL 时间线（**粗剪**） | 分镜页负责"把镜头生出来"，剪辑页负责"把镜头剪成片"：每镜可调**入点 / 出点**（滑块 + 数字，源时长不换就只能裁）、**整段变速**（0.5× / 0.75× / 1× / 1.5× / 2×，成片时长随动）、**与上一镜叠化**时长（0→1s，第一镜无）、**前移 / 后移 / 删除这段**；时间轴按时长等比排布（宽∝时长），括号里的紫标即叠化/变速。所有编辑只改 EDL，不动源视频 | `edit_edl.py` · `GET/POST /api/episodes/{eid}/edl` |
| 两遍渲染 | 第一遍按 EDL 算总时长、排 xfade 链（无叠化处硬切），第二遍才真编；`h264_nvenc` 硬编 + 字幕 SRT 烧录，产物落 `export/final_ep{eid}_edit.mp4` | `edit_render.py` · `POST /api/episodes/{eid}/edl/render` |
| BGM 自动剪 | 选曲 → **跳节拍检测**（自相关估 BPM，ep9 实测 99.9 BPM）→ 按场景边界 / 台词入口找**锚点吸附**（偏差实测 110ms）→ 循环铺满全片 → 台词处**自动闪避**（duck 8dB，可回调）；不用手工对拍子 | `edit_bgm.py` · `GET/POST /api/episodes/{eid}/bgm` |
| 台词落点与增益归一 | 8 句台词落在 8 个镜头的起播点（0.15s 起播 / 行间 0.35s / 越镜尾贴镜尾）：**20ms 帧只统计说话帧**的 RMS → 每条归一到 −19dBFS、峰值不越 −1.5dBFS、限幅 ±12dB；整轨再 **+2dB 软限幅**（拐点 −3dBFS 以上 tanh、天花板 −1dBFS，只吃峰值不动 RMS）；台词比镜尾长时 `atempo` 最多 **1.35×** 塞进镜头，塞不下才标 `truncated`（不再硬切） | `edit_render.line_plan()` · `_voice_gain()` · `_soft_limit()` |
| 四条分轨导出 | 台词 / BGM / 音效 / 环境音各出 16bit WAV（同长同采样率）+ `track_report.json`（逐句领先量、是否截断、削顶）+ 界面直接亮**「台词有 n/8 句被环境音盖住」**告警（判据 <6dB） | `edit_tracks.export_tracks()` · `POST /api/episodes/{eid}/tracks/export` · `GET /track-file?name=voice` |
| 混音档 | 环境音 `volume 0.55` / 闪避 `duck_db 8` / BGM `0.22`，写在 `audio_mix/ep{eid}.json` 里随项目走；可用界面上调，改完重渲即生效 | `audio_mix.py` |
| 成片特效层（#296） | 七项一次渲染里落完，逐镜生效、可单独关：**① 按场景 LUT**（夜雨青蓝 / 霓虹 / 室内暖调 / 日间中性，四档按"这一镜是什么空间、什么时段"判定，带 0–100% 强度）× **② 胶片颗粒 + 暗角** × **③ 高光 Bloom**（只吃高光，不是整片发雾）× **⑤ 分镜加速**（打斗 1.15–1.35×、长镜 1.08×、短特写 0.95×，有台词镜一律不动；速度**写回 EDL**，所以字幕/混音不会错位）× **⑧ 转场升级**（打斗→白闪入、离别/换场→黑场入、同场→叠化；只换形态不改时长）× **⑨ 环境音床**（雨 / 街道地铁 / 室内底噪按场景合成，有原生声时叠加；片头卡期间静音）× **⑬ 片头片尾卡**（剧名 + 第 N 集 + 下集预告，PIL 出帧 → NVENC 成 mp4 → 无损 concat，台词与字幕整体后移 offset） | `edit_fx.py` · `edit_render.py` · `GET/PUT /api/episodes/{eid}/fx` · `POST /fx/auto-speed` |

> **特效层的三条硬约束（#296）**：① **不改剪辑语义**——调色/颗粒/泛光是 conform 阶段每段自己的滤镜链，转场只换 `xfade` 的 transition 名与段首 `fade` 颜色，时长永远由剪辑工程说了算；唯一会动时间轴的是片头尾卡，所以把 offset 显式传给台词落点、字幕与两条环境音轨。② **参数夹在安全区间**（强度/颗粒/泛光/音量都夹取），界面拉满也不会把片子调成废图。③ **滤镜只能用这台机器真有的**：本机 ffmpeg 没有 `eq`，对比与饱和改用 `curves`（RGB 分通道）+ `colorchannelmixer` 饱和度矩阵；第一版写了 `eq=contrast…` 直接 `No such filter` 整段失败。

> **顺带修掉的两个静音/淹麦 bug**：① 34 段 AAC 用 `-c copy` concat 出来只有 ~7s（文件正常、时长悄悄截断），再被 `amix=duration=first` 连带截断，成片后半段没有环境音——现在拼完校验时长，不对就重编码，且两条环境音先 `apad` 再 `amix=duration=longest`；② 片头卡 2.6s 一出来就在下雨（原生环境音与合成床都从 0 起播）——两条轨都按 offset 做 `adelay`，卡上现在是真静音。

> **为什么不用 ffmpeg 的 `adelay` + `amix` 铺台词**：本机这版 ffmpeg（N-126386）在这两个滤镜组合上**偶发死锁**——同一条 8 输入命令有时 0.2 秒返回、有时永不返回（`-nostdin` 无效，中文文件名与文件占用都被排除）。现在 ffmpeg 只做单文件（`volume` + `atempo`）解码成 f32le 管道，**落点由 numpy 按样本数摆放**，再写一条 16bit WAV 给渲染器和分轨共用。顺带避掉了另两个坑：`adelay` 与 `atempo` 换顺序会让位置全错；末尾加 `asetpts=PTS-STARTPTS` 会丢掉延迟。环境音 m4a 带 PTS 断点，任何按时间戳的 `atrim`/`-t` 都会多出 0.1–0.2s，只能样本级截断。

![剪辑页：时间轴（宽∝时长，紫标=变速/叠化）+ 单镜入出点与台词 + BGM 自动剪入口](docs/screenshots/243_ui_edit.png)

![成片特效层面板（#296）：调色 / 颗粒暗角 / 泛光 / 转场 / 环境音床 / 片头尾卡 / 自动变速，逐项可关、参数有安全区间](docs/screenshots/299_p14_fx_panel.png)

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
- **风格锁按资产类型适配**：人像摄影词禁入道具/场景（避免"勺子→人脸"事故）；写实风格禁开宫格；空镜禁皮肤词。非角色资产按词块剔除人像词（眼睛/皮肤/发丝/服饰），人形排除走负向词链（正向 "no people" 对 SDXL 无效反而引人物）。
- **负向三层词库 + 蒸馏模型也能吃到（#294）**：`negative_lib.py` 分三层组词——通用底板（lowres / jpeg artifacts / bad anatomy / bad hands / extra·missing·fused fingers / mutated hands / poorly drawn face / watermark / signature / logo / oversaturated / duplicate）× 风格族（动漫禁 photorealistic·real photo·3d render；写实禁 plastic skin·waxy skin·doll-like·airbrushed；3D / 绘画各一套）× 镜型（hand / face / object / scene / wide / video 各补该类特有坏法），带 `allow_text`（纸面要出中文时摘掉 text/letters/logo）与 `allow_people` 开关防正负打架，总词量压 40 以内。**关键坑**：Qwen 通道 `KSampler.cfg=1.0`（CFG 蒸馏档）时负向分支根本不参与计算，写了也白写——现在模板里插 `NAGuidance`（Normalized Attention Guidance，官方定位就是"让蒸馏模型支持负向"），`UNETLoader → NAGuidance → KSampler`，cfg 仍 1.0，负向由注意力层生效。H3 视频侧走 `BasicGuider`，结构上没有负向通道，只靠首帧与正向物理词约束。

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

生成链路全部走 `127.0.0.1:8188`；ComfyUI 不在时任务会以 `httpx.ConnectError: All connection attempts failed` 收场。`scripts/run_comfyui.vbs` 负责幂等拉起：8188 已应答、或已有 ComfyUI python 进程（可能还在加载节点、端口未起）时直接退出，避免加载期重复拉起抢端口；日志落 `backend/_comfy_boot.log`。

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

前端任务栏只展示「进行中全量 + 最近 5 条终态」，并在 SSE 重连与每 15 秒做一次全量对账，避免断线后页面停在旧快照（曾出现「running 100%」的假状态）。


### 配置

1. **后台配置面板（推荐）**：左侧导航底部的「⚙️ 配置」。模型档、参考链路的底模、LoRA 根目录、加速方法、服务地址都在这里改，写入 `backend/data/settings.yaml`（运行时生成，不进 git）。生效粒度三种：
   - **模型档即时生效**——下一个任务就按新档跑（单镜显式指定模型或显存不足降档时仍以任务参数优先）；Ollama 模型（写剧本/拆解/续写的本地 LLM）同样即时生效，下一次调用即换；
   - **ComfyUI 安装目录 / extra_model_paths / 注意力后端**——重启 ComfyUI 生效（守护进程每次拉起都现读配置，面板底部「重启 ComfyUI」即按新参数拉起，队列忙时会拒绝）；
   - **服务地址（ComfyUI / Ollama URL）**——重启后端生效（进程启动时写入环境变量）。
   
   保存时会做值校验，写错当场拒绝、不会等任务跑到一半才报错：参考生图只接受 SDXL 族档位（首帧已全量迁到 Qwen-Image，SDXL 只剩**九宫格拼版**与 **3D 白模 refine** 两条轻量用途；AnythingXL 这类实为 SD1.5 的档标了 `ref_image: false`，会被挡）；视频位必须真有工作流模板（`vid_wan_i2v_aio` 没有模板，不出现在下拉里）；参考生视频只接受真带首尾帧约束的两档（`vid_h3_turbo` 24fps 带原生音频、`vid_wan22_flf_q4` 16fps 双模型 4 步更省显存；单帧 i2v 模板没有 end_image，选了会 400）；蒸馏 LoRA 必须能在 LoRA 目录里找到；服务地址必须是 `http://主机:端口`；安装目录 / extra_model_paths / LoRA 目录必须真实存在；采样步数必须是整数，注意力只接受 pytorch / sage。请求体结构不对（如 `"models": "abc"`）同样返回 400 而不是 500。
   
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
    style_presets.py     # 58 种风格预设（列表显示 40 种）/ 设计图版式 / 方法论提示词组装 / 活人感词库
    settings.py          # 后台配置：运行时读写 settings.yaml + 进程早期注入环境变量（选档覆盖 / 加速开关）
    voice_sources.py     # 音色源：读写 data/voice_sources.yaml（音色清单 + edge/本地 provider 分派 + 服务探测）
    style_vocab.py       # 双层词库：58 风格包 × 14 红果爆款题材包（风格/题材/负面词）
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
    style_samples/       # 58 张风格示例缩略图（384×512 jpg，GET /api/style-samples/{key}.jpg 供图）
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
| **Qwen-Image 2.1 分镜首帧** | int8 + 2 路参考（角色脸锁 + 立绘），544×960 | **~40-50s** |
| **MiniMax H3 turbo 单镜 i2v** | 4 步，含 rain/fog 后期与光影稳定 | **~90s** |
| SDXL 出图（仅 refine / 九宫格） | RealVisXL V5 fp16, 480x832 | ~30s |
| **Qwen-Image 2.1 三视图整张版式** | int8 convrot + offload, 1344x768（左特写+正/侧/背+信息栏一次成型） | ~8 min |
| **Qwen-Image 2.1 人物设计图** | int8 convrot + offload, 768x1024 + 67 词短 prompt（中心立绘+服装分层+表情头+材质格+手写标注一次成型） | **~40s** |
| RealVisXL 人物设计图 | fp16, 768x1024 + 67 词短 prompt（同为设计稿版式，无中文标注） | ~25-78s |
| SDXL 三视角拼版三视图 | 正/侧/背 3 次出图 + 背面 img2img + PIL 拼版 | ~5 min |
| Wan2.1 i2v 33 帧 | 480P fp8 + 4 步蒸馏 LoRA | ~108s |
| InfiniteTalk 说话镜 49 帧窗口 | fp8 + BlockSwap 30 块 | ~85 min/窗口 |
| Flux2-Klein 4B 出图 | fp8 offload | ~3-4 min |
| 续写 10 集大纲 + 逐集剧本 | qwen3.5:4b 分批（2 批大纲 + 10 集剧本） | ~9 min |

## 无限画布（节点式工作台）

> 位置：左侧导航「画布」（分镜与配音之间）。一个项目一张可平移缩放的无限画布，把资产、首帧、previz、视频、成片全摆在一张图上，用**带语义的连线**表达它们之间的依赖关系。

### 节点与端口

| 节点 | 内容 | 左右端口 | 节点内可做的事 |
|---|---|---|---|
| 资产 | 角色 / 场景 / 道具设计图最新一版 | 只出不进 | 双击预览 |
| 首帧 | 该镜 `first_frame_path` | 左右都有 | 提示词 textarea（失焦写回 `image_prompt`）、🎭 参考、↻ 重出、🧱 Previz、⊞ 九宫格 |
| Previz | Blender 真机位体块图（同镜顺带导出场景 GLB） | 左右都有 | 双击看大图 / 开 WebGL 视口（读 GLB）、↻ 重出 |
| 视频 | 该镜 `video_path` | 左右都有 | `video_prompt` textarea、转场下拉（硬切/动作接戏/甩镜/遮挡/闪光/叠化）、▶ 生成、＋3s 续写 |
| 成片 | 本集 `final.mp4` | 只进不出 | 播放 |
| 便签 | 自由文本 | 无 | 双击标题改名、双击正文编辑 |

### 连线即关系

从右圆点拖到目标节点松手成线，拖动时有虚线草稿跟随，落线是水平三次贝塞尔 + 箭头。线中间的胶囊标签由两端类型自动推导：

- **锁脸参考 / 场景参考 / 道具参考**（琥珀）——资产 → 首帧，说明这张脸/这个场景/这件道具参与了本镜
- **首帧驱动 / previz 驱动 / previz 体块**（蓝）——首帧或 previz → 视频
- **接力 / 承接 / 续接**（绿）——上一镜视频 → 下一镜首帧
- **关联**（灰虚线）——其余组合

点标签或线本身即删除该连线。选中任一节点时，邻居与相关连线保留加粗、其余淡到 30%，用来在几十个节点里快速看清"这一镜从哪来、到哪去"。

### 三个一键动作

- **✨ 一键铺满项目素材**：把全部资产 + 每镜首帧 + previz + 视频 + 成片按货架式排布铺上画布（列宽 372、列高上限 1480，超出自动折列），同镜首帧→previz→视频自动连一条线
- **🔗 自动连线**：按镜头链（首帧→previz→视频、上一镜视频→下一镜首帧）和角色出场（角色资产→该角色出现的首帧）补齐关系
- **🧹 整理布局**：按 `资产 → 首帧 → previz → 视频 → 成片` 分列重排（列宽 420），**单列纵向超过 1240px 就向右折行**，并按实际包围盒自动选缩放比（15%–60%）—— 11 个资产节点不再是 2900px 的一条长龙

### 改参考图不必回分镜页

点首帧节点的「🎭 参考」拉出本镜实际引用的角色 / 场景候选（`GET /api/shots/{sid}/refs`），点候选即写 `ref_overrides`；「自动」恢复脸锁或自动择优。面板里可以直接**上传**自己的参考图——`POST /api/projects/{pid}/canvas/upload` 落成 `AssetImage(kind=canvas_ref)`（只存盘、不烧 GPU），上传后选「挂给角色·X」或「挂给场景」即写进 `ref_overrides`，与角色定妆照走同一条双 IPA 参考链路。

**边界说明**：画布上的连线是**关系标注**，真正影响生成的仍是镜头卡上的 `image_prompt / video_prompt / ref_overrides`——要改脸必须走「🎭 参考」面板，避免随手连线误改参考。

### 持久化

布局存 `data/projects/<pid>/canvas.json`（与项目目录同生共死，删项目自动清理），`GET/PUT/DELETE /api/projects/{pid}/canvas`，闸门 800 节点 / 1600 连线 / 4MB，`json.dumps(ensure_ascii=False)` 写 `.json.tmp` 后 `os.replace` 原子落盘；`doc` 变化防抖 700ms 整图 PUT，右上角实时显示「保存中 / 已保存 / 保存失败」。画布只存排版态（节点类型 + 引用 id + 坐标 + 连线），不复制产物文件。

![无限画布节点工作台](docs/screenshots/e2e/17_画布_节点工作台.png)

选中节点后，邻居与相关连线加粗、其余淡到 30%：

![选中聚焦](docs/screenshots/e2e/18_画布_选中聚焦.png)

## 镜头级 3D Previz（Blender + MPFB）

分镜卡片的 `🌐 3D` 把这一镜的机位、场景体块与角色真人替身渲成一个 GLB，直接在分镜页的视口里转、切、摆姿势——不用回导演台，也不用开 Blender。后端只有一条链：`shot → 取景别/机位/blocking/姿势 → 生成 Blender 脚本 → Workbench 出 PNG + 导出 GLB`，全都跑本地 Blender，零云端。

- **角色用 MPFB 真人素体/着衣 GLB，不是白模**：白模（圆柱+方肩+球头）现在是**没有人体资产时的替身**，视口里会明确标注「体块替身 · 只能调站位」，不会让人以为关节坏了。
- **姿势读镜头表的硬字段**：`posture_json` 优先，blocking 文字里的词组兜底（坐在/靠在/低头/说话/后退…），默认站姿。8 档预设 `站姿 / 转身 / 迈步 / 挥手 / 坐姿 / 扶杆 / 低头看 / 说话`，前后端角度逐字一致；坐姿会按场景是公交的时候**自动吸到最近一排座位、贴靠窗侧**。
- **站位由 blocking 决定**：按逗号/顿号切句、只取含该角色名的那一小句判左右，再落到 x/y 偏移——多人的「左侧林晚（右肩入画），右侧老陈」不会互相串位。
- **一个场景多个人**：GLB 里每人一个 `human_<名字>` 节点，视口顶部给出角色 chips，**头顶挂名字标签**；点 chip 切人，当前人正常显示、其余人 **0.22 半透明虚化**并退出把手命中，`只人物` 模式下直接隐藏其他人，互不干扰。每人有自己的一套关节把手与脚下站位环（可直接拖，也有 `站位 ← → ↑ ↓` 微调 ±5cm）。
- **关节只做小幅度修形**：拖动上限 45°、32° 起提示；按下即张开半透明调整球面（三轴环），双击单个关节复位，`↺ 关节复位` 整人回预设；悬停显示部位名（`右肘 forearm.R · 拖=小幅度修形 · 双击=复位`）。
- **重名骨骼不再串台**：多人 GLB 里两套 137 骨的骨名完全一样，GLTFLoader 会给第二套加 `_1` 后缀（`head_1`）。骨名归一化会先剥掉这个后缀，所以第二个人的关节把手、姿势档、单骨复位都跟第一个人一样可用（此前只有第一个人身上有把手，第二个人的姿势下拉点了没反应）。
- **人物 / 场景分离三态**：`人+景`（角色单独 clone 材质做 X 光，不被车厢挡住）/ `只人物` / `只场景`。工作流口径：**摆姿势用「只人物」（自动从角色正面取景，方便核对头和手的相位）→ 切「人+景」看站位 → 只场景单独核对机位**。正面判定用「脚尖 − 脚跟」而不是节点本地 +Z——两个人面对面站时 +Z 一正一反，用 +Z 只会有一个人被拍到后脑勺。
- **站位环要拖得动**：脚下青环外圈另有一块透明命中盘（环本身在远景里只有十几像素，光靠它点不中）。拖环是**平移站位**，拖身上的黄球才是**转关节**；如果两个人的名字标签一起飘，说明点击没命中把手、退化成了相机环绕。
- **线控运镜**：视口右上与导演台都能进 `🎛 线控运镜`——把"缓推""环绕"这类形容词换成数值化机位轨迹（起点/落点距离、机位高度、横移、环绕角、俯仰），先在 Blender 里渲一条灰模预览片验走位，确认后再写进本镜提示词。零云端算力。
- **🧭 整体转向**：只转人物朝向、不动姿势与站位（关节和站位环都是人物节点的子物体，跟着一起转）。`↺ 逆时针 / ↻ 顺时针` 按输入框角度转，`90° / 180°` 是预设步进，输入框可填任意角（负号=逆时针），`转向` 走一步，`归零` 反向抵消累计角；角度按人记，chip 上实时显示「林晚 坐姿 · 90°」。
- **✅ 应用**：把视口里调好的朝向/站位真正落到画面，三步串行——① 按 `overrides` 重渲 previz 并把转角烘进 PNG+GLB（视口重新加载后不会转两次）；② 拿这张 previz 当 img2img 底图重出首帧（`previz_denoise` 默认 0.82，实测 0.55 只会上色成灰黏土）；③ 默认接着按新首帧重跑本镜视频，也可切「只作用于原图（首帧）」。每步带进度文案，失败就地停。GLB 缺失会自动换版本号重试最多 3 次，仍失败则报错而不是交半成品。
- **衣库走 MPFB 官方资产包**：装了 20 个官方包（裙/裤/衬衫/外套/西装/礼服/鞋靴/头发/姿势），本地衣库 210 件、发型 60 款、姿势 41 套（约 1.66GB）。选件按角色文字描述打分（风衣/铅笔裙/衬衫/工装裤/靴/波波头…），外套沿法线外推 30mm、裙 8mm 防叠穿斑马纹；官方包**没有真正的 trench coat**，长风衣用长开襟 cardigan 顶替。

![多人 previz：林晚坐姿 + 老陈虚化](docs/screenshots/120_previz_multi_both.png)

![只人物：正面核对坐姿](docs/screenshots/121_previz_multi_solo.png)

![体块替身：没有人体资产时只能调站位](docs/screenshots/122_previz_multi_proxy.png)

![补完人体后：老陈只人物也有全部关节把手](docs/screenshots/122_previz_chen_joints_solo.png)

![切到老陈：他身上的关节可拖，林晚 0.22 虚化](docs/screenshots/123_previz_chen_joints_both.png)

## 最新实测（#314：雷达先跟本程序比，再判可行性，按适配度排）

> 用户这轮的原话：「研究雷达功能，扫到的内容先和本程序自己做个对比，分析哪些适用，哪些不适用，并增加技术可行性判定，优劣势说明，适配度越高的越靠前。」

老雷达只跟"主题锚词"比、从不跟程序本体比，实测三个盲区：CoreML 版 iOS 插帧库拿 87 分排第一（运行面没命中词表就一条 check 都没写，被当"六关全过"）、与本机 RIFE 重合 75% 的仓库给 90 分、出不了图的 Wan2.2 相机档按"可立刻落"排。

现在每条要过三层：**CAPS 对照**（14 个缺口各写明已有实现 + 实测数字 + 现有天花板 + 本机未解前置）→ **六关可行性**（运行面 / 显存 / 交付形态 / 许可 / 纯离线 / 前置依赖，逐关 ✓△✗ 带理由）→ **适配度**（缺口 34% + 可行性 30% + 增量 22% + 质量 14%），并给「适用 / 部分适用 / 不适用」结论。第三轮真实扫描 198 s、112 条原始 → 33 条入选，头部是 `mediapipe-hand-landmark-onnx` 82 适用（补 QC 缺的手部数值判据）、`audio-srt-aligner` 76 适用（我们没有独立 ASR），Wan2.2-Fun-5B 59 直指"缺 48ch VAE 出不了图"。细节 `docs/radar_self_compare_314.md`。

![研究雷达：适配度徽章 + 六关可行性 + 优势劣势，三块判定都在展开区](docs/screenshots/352_radar_self_compare.png)

## 最新实测（#315 ①：手部关键点数值判据进 QC）

> 雷达排在头号的那条（`mediapipe-hand-landmark-onnx`，fit 82）已经接进程序了：QC 多了第 ⑬ 项**手部畸形**，补的是"手指畸形 / 六指 / 巨手只能靠人眼"这个缺口——视觉模型看不见指骨比例，也数不清手指。

跑在 CPU 上（ONNX，不装 torch、不占显存、不排 ComfyUI 队列），单帧 15–280 ms。判据只量**与姿势无关**的几何：每指三关节骨长之和 / 3D 掌长，配上"中指该最长、小指该最短"的指序检查；掌宽/掌长比与 2D 指骨交叉只报数不判定。阈值是在 661 帧真实 AI 首帧（量到 320 只手）上标定的，不是拍脑袋。

实测：**真人 4 张标准手图全部放行**，661 帧里**只判死 1 帧 = P14 s12 那只巨手**（middle 1.542 / ring 1.293），误杀率 0.2%。这一项不依赖视觉模型——模型一句话没答出来时，分格与手部两条像素判据照样能定案 fail。

![手部判据：上排真人正常手 pass，下排 P14 s12 巨手 fail](docs/screenshots/357_hand_qc_rule.png)

## 最新实测（#300：每日研究雷达，只推能本地落地的方案）

> 用户这轮的原话：「写个每天从网络搜索对本程序有利的技能、方法论、程序等检索程序，该程序每次启动时，自动列出可行的本地优化方案，并按优先级排序，分析优化的内容，改进点、出处、解决什么问题」。硬约束三条：不涉及云端/收费、必须本地可落地、注意合规不侵权。

新增「📡 雷达」页（`backend/app/services/radar.py` + `GET/POST /api/radar*`）。后端启动时挂一个后台协程，距上次检索满 24 小时就自动跑一轮，之后每 30 分钟看一次；页面顶部直接列出结果，**程序不动任何代码**，采不采用由人拍板（采用 / 搁置 / 不采用，记录跟着条目走，下一轮检索不丢）。

**三个源头，都免费、无账号、国内直连**（2026-12-17 实测连通）：

| 源头 | 拿什么 | 调用 |
|---|---|---|
| GitHub REST 搜索 | 工具 / 程序 / 现成实现 | `api.github.com/search/repositories`（未登录 10 次/分，靠 10.5s 间隔 + 撞限流等窗口重置） |
| arXiv Atom API | 方法论论文 | `export.arxiv.org/api/query`（只取思路，实现自己写） |
| hf-mirror 元数据 | 本地权重（体积/下载量/许可） | `hf-mirror.com/api/models`（**禁止直连 huggingface.co**） |

**缺口表是手写的，不是关键词碰运气**：14 个主题各自写死「现在缺什么 / 要改哪个文件 / 怎么改 / 三步验证」，例如帧插值指向 `edit_motion.py`、超分指向 `edit_upscale.py`、身份保持指向 `character_bible.py`。评分 = 缺口痛感 + 热度 + 新鲜度 + 本地证据 − 扣分；扣分项：云端疑点 25、整包 GUI 14、浏览器端 10、许可证不清 10、强著佐 6、非商用 8、两年未更新 8、无人问津 12。分档 A≥80 / B≥66 / C≥50 / D 仅存档。

**合规姿态写死在代码里，不是文档口号**：命中 OpenAI / Replicate / fal.ai / Runway / ElevenLabs / `api key` / pricing / subscription / billing 一类词直接剔除并计数（这轮剔除 31 条）；`cloud / hosted` 这种会误伤的宽词只降分 + 挂风险提示；许可证分五档，强著佐 / 非商用 / 未标注一律标「只参考思路」，步骤第一步就写「先按许可证确认是引用还是重写」。论文永远不进 A 档。

![研究雷达：按缺口排的 33 条候选，A 档只有超分一条](docs/screenshots/312_radar_page.png)

实测（2026-12-17，本机）：一轮 178.7s，原始 64 条 → 入选 33 条、剔除 31 条；A 档 1 条（`riponcm/nextgenUp`，本地 8K/4K 超分，MIT）、B 档 10 条（含 Kolors IP-Adapter-FaceID-Plus、Comfy-Org/Frame-Interpolation、Wan2.2-Fun Control-Camera GGUF）、C 档 17 条、D 档 5 条。

### 这一轮的踩坑（照实写）

- **GitHub 未登录搜索真的会 403**：第一版间隔 6.6s（≈9 次/分）连跑两轮就撞限流，整片 GitHub 结果作废。改成 10.5s + 读 `X-RateLimit-Reset` 等窗口重置重试一次。
- **评分第一版是自欺**：直接拿缺口分当底（90 起），结果 1 星的野仓库也排 A。改成中性 40 起算、缺口最多 +31，星数/下载量最多 +14，野仓库自然掉到 C。
- **`_running` 标志必须在 `finally` 里复位**：中途抛异常会把标志留在 True，之后手动和定时都再也起不来（本轮自查时发现，已改）。
- **「启动自动检索」一开始是死代码**：`due()` 里把"月"换算成"天"就直接跟 24 比（等于要求 24 天），同时把本地时间写的 `last_scan` 当 UTC 解析（刚扫完的记录变成"8 小时后"）。两处叠在一起，重启永远不会自动检索。改成以 epoch 秒 `last_scan_ts` 为准、显示字符串只给人看，实测重启 20 秒后自动开跑、138.3s 完成（33 入选 / 31 剔除）。
- **主题锚词太宽会串领域**：`interpolation` 搜出脑部 MRI 插值、`hand` 搜出写作模型。加了跨领域/小语种/别的平台插件三类剔除词表。

### 已知边界（照实写）

- 只做「推荐 + 记录」，不自动改代码、不自动下载权重——按用户要求，采用与否人拍板。
- arXiv 只给标题摘要和思路，具体实现要自己写；hf-mirror 的许可字段有一半在 `tags` 里，已从 `license:` 前缀取，取不到就记「未标注」。
- 一轮约 2–3 分钟（限流所致），不会更快；放在后台跑，不占 GPU。

> 用户这轮一句话：「将整个程序相关的技能，总结后整理进技能栏里」。原来的「技能」页只有十套导演/表演 Skill（那是**方法论**），程序里真正能干活的还有拆解、闸门、质检、previz、渲染、特效层、运镜、插帧、音效、BGM、分轨、超分……这些散在 60 个服务模块里，页面上看不见。这轮把它们收成一份目录。

**做法：人工口径 + 机器校验**，不靠扫代码猜语义。新建 `backend/app/services/capability_catalog.py`，手写条目（`id / stage / name / does / detail / where / status / tags`），`where` 指向真实服务文件，导入时逐个 `Path.is_file()`，缺了就写进 `integrity.missing` 并在页面上报警——目录不会像 README 那样悄悄过期。

| 阶段 | 项数 | 都装了什么 |
|---|---|---|
| 📝 剧本与结构 | 4 | 剧本链（场号/△动作行/集数硬保证）、留存波形节拍表、爆款结构库、实体状态账本 |
| 🧩 提示词与词库 | 8 | 十套 Skill、模型方言层、自强化词库、负面底板、动作/特效词库、模板、去重瘦身 |
| 🎭 资产与一致性 | 8 | 角色圣经六层、场景/道具设计板、纸面字形、改字迭代、3D previz、白模绑骨、MPFB、多人站位 |
| 🎞️ 分镜与画面 | 10 | 语法硬约束、导演级拆解、场景逻辑、天气闸门、物理守卫、VL-QC、程序化特效、冲击力、线控机位、连续性 |
| 🎙️ 视频与配音 | 3 | i2v、口型对齐、TTS（edge-tts + 本地克隆） |
| ✂️ 成片与剪辑 | 9 | EDL、两遍渲染、特效层、定格运镜、插帧、音效点、BGM、四轨分轨、超分 |
| 🛠️ 工程与治理 | 4 | 跨项目隔离、工作流导入体检、批量编排、能力自省（本页） |

状态四档**照实写**，不美化：`实装` 35 项 / `实装·有边界` 3 项（十套 Skill、物理守卫、插帧 minterpolate）/ `需依赖` 7 项（Blender、MPFB、ComfyUI i2v、口型、本地 TTS、VL-QC）/ `默认关` 1 项（成片超分 2.7s/帧）。

页面能力：关键词搜索（名称/一句话/边界/标签全字段命中）、按阶段筛选、点卡片展开「边界细节 + 真实模块路径」、底部状态图例。

![技能总览：46 项按生产链路分组](docs/screenshots/306_p14_skills_catalog.png)

按阶段筛选 + 展开单卡（`backend/app/services/edit_fx.py` 是这一条的事实源）：

![按阶段筛选并展开细则](docs/screenshots/307_p14_skills_stage.png)

接口：`GET /api/skills` 在原返回体上**新增 `catalog` 字段**（`total / stages[] / by_status / status_label / integrity / note`），原有 `count / budget / beats / emotions / acting_dims / layers / impact_fx_whitelist / mcsla` 全部保留，前端旧代码不受影响。

### 这一轮的踩坑（照实写）

- **中文引号把 Python 字符串截断了**：第一版把 `"讲什么、按什么节拍讲"` 这类中文引号直接写进 `"…"` 双引号字符串内部，`import` 直接 `SyntaxError: invalid character '、'`。全部内层引号改成「」，并顺手确立规则：**这个文件里只用「」做强调**。
- **口径不能交给机器自动生成**：试过按 `services/*.py` 的文件名 + docstring 自动出目录，结果是 60 条一半重复、一半是「工具函数」而非「技能」。最终保留人工口径——人来判断「哪些算能力、边界在哪」，机器只负责校验文件是否存在。

### 已知边界（照实写）

- **技能页是只读的**：进提示词的只有 ≤28 词修饰语（打斗 38 词），改口径要改 `director_skills.py` / `capability_catalog.py`，页面上不提供编辑框。
- **`需依赖` 那 7 项本轮没装**：本轮只做「把已有能力讲清楚」，不新装 Blender/权重/ComfyUI。

## 最新实测（#302：分轨导出拆成「整体」与「按分镜批量」两个口径）

> 用户这轮的原话：「分轨导出方式，看看有没有可能变成'按分镜单分镜批量导出'和'整体导出'两个选项」。

做成了两个按钮，共用同一批全长轨：

| 口径 | 产物 | 给谁用 |
|---|---|---|
| 📤 整体导出 | `export/edit_epNN/tracks/` 下 4 条与成片等长的 WAV（含片头卡前垫的静音） | 整体重混、混音对账、丢进别的剪辑器 |
| 🎬 按分镜批量导出 | `export/edit_epNN/tracks_shots/s01…sNN/` 每镜 4 条同长 WAV + `shots_manifest.json` | 只改某一镜的台词/音效；一镜一包交给别人返工 |

**为什么是「切全长」而不是「每镜单独混一遍」**：每镜单独铺轨要重算 `line_plan`、闪避区间、BGM 循环接缝，任何一处口径差一点，逐镜和整体就对不上，拼回去会有跳变。现在逐镜是从全长 stems 上按样本切下来的，**实测 34 镜逐字节等于全长轨在对应位置的片段（34/34 一致）**，两种导出的听感完全同源。

**踩到的坑（照实写）**：

- **片头卡偏移**：`items` 的起点是时间轴口径（不含 2.583s 片头卡），四条 stem 是成片口径。第一版忘了加，每镜都提前一整个片头卡——现在切片坐标统一 `start + card_off`，manifest 里也写明 `card_offset`。
- **manifest 只留 3 位小数会切偏 1 帧**：44.1kHz 下 0.0005s 就跨帧，校验时有 27 条对不上，改成 6 位小数后 34/34 逐字节一致（顺带发现是我的校验脚本把「样本下标」当「字节下标」用，错在脚本不在切片）。
- **7 列挤进 5 列网格**：逐镜表和全长轨表共用 `.edit-track-row`，5 列 CSS 直接把「起点/时长」挤到下一行。补了 `.edit-shots` 的 7 列模板。

**接口**：`POST /api/episodes/{eid}/tracks/export` 收 `{"mode": "full"|"shots"|"both"}`，默认 `full`（旧调用不受影响）；新增 `GET /api/episodes/{eid}/tracks-zip?scope=shots|full` 直接打包下载（本集 34 镜 × 4 条 ≈ 22MB）。

实测（ep12）：整体 4.0s / 按分镜 4.6s（全长 stems 本来就生成，切片本身只占 0.5s 出头）；页面同时给逐镜电平表（台词/音效/环境/BGM 各列峰值），静音列显示 `—`，不必逐条试听才发现是空的。

![分轨导出双口径：整体 / 按分镜批量 + 逐镜电平表](docs/screenshots/313_p14_tracks_dual.png)

### 后续（#302b 已补齐，见下一节）

- ~~逐镜包只含音频，不含画面~~ → 已加「同时出逐镜 mp4」勾选（见下节）。
- ~~本集 BGM 与贴片音效整列为空~~ → 已加「按剧情一键选曲」，并把特效层的音效点合进 03 音效轨（见下节）。

## 最新实测（#305：巨手从根上消失——「拆成两镜」落地为可复用能力）

> 用户拍板：「拆成两镜 —— 人物中景（手在身侧 / 插兜，道具不入画）+ 单条道具特写，用已有 #185 的道具正面定格镜能力，巨手从根上消失」。S5（工牌）与 S22（金属芯片）都是「手 + 小道具」动作镜，#304 里七轮提示词机制试完仍出巨手，这轮换机制不改措辞。

### 一、新增能力：`split_prop_shot()` + `POST /api/shots/{sid}/split-prop`

一条镜拆成两条，**总时长守恒**（按 `main_ratio` 分，默认 0.6）：

- **人物镜**：景别退回中全景，`props_json=[]`，动作改成「角色站在雨里，低头看向地面」，`contact_kind="prop_out"` 作拆分标记；
- **道具镜**：`characters_json=[]` + `motion_json={"still_prop":"工牌"}`，走 #185 的道具定格镜（模型不重画文字，ffmpeg 轻推镜）。

配套修的 4 处组装缺陷（都会让拆分失效）：

| 缺陷 | 症状 | 修法 |
|---|---|---|
| `SHOT_SIZE_EN` 缺「中全景」 | 拆分后的人物镜要么极远全景、要么仍是近景巨手 | 加 `"中全景": "cowboy shot, …"`；注意 `_framing_short()` 只取第一个逗号段，真正进提示词的是 `cowboy shot` |
| `reassemble` 把定格镜当空镜组装 | 道具镜被写成 `detail shot of the empty space, no people`，道具没了 | 循环里跳过 `still_prop` 镜，单独给 `props only, no people, no hands, {prop} centered` |
| `_carry_state` 承接上一镜 blocking | S4 的手部特写 blocking「Close-up of … lowered hand at center」被原样搬进 S5，模型继续出巨手 | `_FRAMEY` 正则扩到 `close-?ups?|medium shot|wide shot|framed from|in frame|at center|centered` |
| `_props` 槽被动作文本反匹配 | 动作里出现「工牌」三个字，`_match_prop_names` 又把道具外观串塞回提示词 | `contact_kind=="prop_out"` 时强制清空 `_props`（两条组装路径都加） |

### 二、这轮又找到的 3 个真 bug

- **负向里的 15 个 hand 词在反向招手。** 正向提示词里一个 hand 都没有的拆分镜，右下角照样补一只大前景手（00028）。修法：`negative_for(preset, no_hands=True)` —— prop_out 镜与无人物镜改用**完全不含 hand/finger 词**的负向。S5 00029 一次就干净。
- **`_paper_bbox` 对「浅灰底白卡」失效。** 定格镜上下两条灰带；补 `_plate_bbox()`（四角底色 + 逐像素差 >54）裁紧，再补 `_plate_alpha()`（底色差分 >8、最大连通块、闭运算填洞、羽化 1.2px）抠出卡片轮廓 —— 贴图不再是「一块产品图糊在夜景上」。实测工牌覆盖率 20.6%，圆角、挂绳孔、自带投影全保住。
- **头身比判据在远景上瞎估。** 人物只占画高四成的中景，2B 视觉模型报 `head 0.5 / body 0.7` → 判「2.4 头身」、白烧 8 分钟重跑。判据收紧到 `body_h ≥ 0.78`（真全身才判），修前修后各有一例误杀。

### 三、实测（P14 ep12）

| 项 | 结果 |
|---|---|
| 分镜结构 | 34 镜 → **36 镜 / 141s**（S5 工牌、S22 金属芯片各拆成一人物镜 + 一道具镜） |
| S5 / S23 人物镜 | `cowboy shot` 全人物、无前景手、比例正常（QC pass 100），i2v 3.0s / 2.3s |
| S6 / S24 道具镜 | 轮廓抠图后是「卡片浮在雨夜前景」的姿态，文字原样（不过模型），ffmpeg 推镜 2s |
| 成片 | `final_ep12_edit.mp4` **158.83s / 36 段 / motion={video:36, still:0}** —— 全片没有静图段 |
| 踩坑 | EDL reset 后 clip 按新镜号取配音，`s9` 对不上旧 mp3 → 渲染直接失败；先跑 `POST /episodes/{eid}/tts` 再渲染 |

![拆分前后对照：巨手/畸形手 → 人物镜 + 道具定格特写](docs/screenshots/327_p14_split_before_after.png)

![拆分后 36 镜首帧总览](docs/screenshots/328_p14_frames_v3_36.png)

## 最新实测（#304：18 条画面缺陷第二轮返修，巨手剩一项）

> 用户这轮的原话：「从之前的图来看，S3、S4 的脸和手比例有问题……s7、s30 夜间光照场景不一致。以上问题都需要重新查问题并修复」。上一轮（#302b）只做到「查因 + 改组装」，这一轮逐镜重出验证，**改到第 6 轮机制才把 S9 和双人特写修干净，S5/S22 的巨手仍是硬骨头**。

### 一、这轮新找到的 4 个真 bug

| bug | 现场 | 修法 |
|---|---|---|
| **拼版接缝判据把立柱当格线**（自己上一轮引入的） | 新加的「跨行/列差分」判据在竖向过于宽松：公交站台的立杆、玻璃边、站牌边都是「一条贯穿整幅的竖直硬边」，整列一起变暗 → S5 00021、S9 00015、S30 这些**好图被判成 2 格拼版**，然后被重出掉 | 竖向只用更严的「几乎单色窄条」（1.2% 而非 2.5%）**且**要求沿带方向够平（`std ≤ 8`）：拼版的分隔带是填色画的一条线，整条亮度几乎不变；棚下暗部、玻璃边沿长度方向有明暗起伏（s30 实测 std 12~17）。接缝判据只保留横向（真实拼版都是上下切） |
| **`common["framing_short"]` 是第二条路径** | 景别重写只接了 `_fr`/`_fr2`（模板 `{{ framing }}` 槽），但短版模板吃的是 `common["framing_short"]`，第一条改动等于白改（重装后 S5 仍是 `medium close-up`） | 抽出 `_apply_hand_safe()`，两处 `common["framing_short"]` 就地包一层 |
| **「腰以上」守卫和「中全景」打架** | 手部动作镜退回中全景后，守卫句 `framed from the waist up` 还在，两句自相矛盾 | 守卫加 `not _handish` 条件 |
| **中性手部锚同样招巨手** | 非特写镜的 contact 段原本写 `hands at chest level, both hands at natural size`，本意是「把手放回正常尺寸」，实测**只要出现 hands 这个词**，底部就再补一只手（S5 第 5 次重出：人物已正确按腰以上入画，前景仍多一只占半幅的手） | 非特写镜的 contact 段**整段返回空串**，接触信息全交动作句 |

### 二、新增的两条机制

- **`_hand_safe_framing()`：手部动作镜景别退回中全景。** 前 5 轮一直在「删手」——构图槽去手部、动作主语降级、contact 段删空、负向堆到 6 个 hand 词组，全都没用。真因是**「近景 + 手上动作」本身就把手推到镜头前**，手进近景必然被放大。改成退景别（`medium full shot, framed from mid-thigh up`），真·特写镜（S12/S13 的双腕特写）不动。
- **空镜 close-up 全文清洗**（`_empty_prompt_clean`）：上一轮只改了景别槽，动作句里还留着 `Empty shot at the last bus station, close-up`，重出依旧是人脸侧脸。改成对整条提示词做 `close-up → detail view`。

### 三、实测（`POST /api/shots/{sid}/frame`，`qc:true, qc_retry:2`，三轮共 18 镜）

| 镜 | 用户点名 | 本轮结论 |
|---|---|---|
| S9 | 空镜里冒出人脸 | **修好**：真正的空站台（长椅、站牌、雨），无脸 |
| S16 | 双人「特写」自相矛盾 | **修好**：`close-up two-shot`，两人全身、信封+文件自然比例 |
| S7 / S30 | 夜间光照不一致 | **修好**：全 34 镜统一 `night_rain`；重渲染成片抽帧验证，S7/S30 都是冷蓝夜景 |
| S26 / S32 / S3 / S14 / S18 / S20 / S28 / S29 | 痣/肤色/手 | pass（S26 手偏大但解剖正确、疤在） |
| S22 | 道具奇怪 + 拼版 | 拼版判据修好（00020 两格能被识别），**但新图仍是「一只大拳头握着芯片」** |
| S5 | 巨手 | **没修好**：`medium full shot` 后变成「人物 + 前景 POV 手举工牌」，仍是巨手 |
| S13 | 手畸形 | 提示词里「双腕极特写」与「腰以上」两句本来就矛盾，QC 判 content fail |

![被点名的 21 镜最新首帧总览（左边第一张是 S3）](docs/screenshots/315_p14_frames_v2.png)

![两项修好的前后对照：S9 空镜与 S16 双人特写](docs/screenshots/316_p14_before_after.png)

![成片重渲染后 S7：冷蓝夜雨，不再是室内暖调](docs/screenshots/317_s7_night.png)

![成片重渲染后 S30：与 S7 同一套调色](docs/screenshots/318_s30_night.png)

### 四、没修好的那一项，照实写

S5（工牌掖回口袋）和 S22（抽出芯片）都是**「手 + 小道具」的动作镜**。七轮机制试完，Qwen Image 的稳定行为是：只要画面里要「讲清楚手上的小物件」，就交一张手持道具凑近镜头的 POV 构图，人手必然巨大。这不是提示词措辞问题——负向已经写了 `disembodied hand / floating hand in foreground / hand larger than head / hand detached from body / two hands at different scales`，构图槽、动作主语、contact 段、景别全都动过。

**两个可行方向（都要改镜头卡，属于导演决策，这轮没动）**：

1. 把这镜拆成「人物中景（手在身侧/插兜，道具不入画）」+ 单独一条「道具特写」（#185 已有道具正面定格镜能力），巨手问题从根上消失；
2. 换个动作：工牌已经掉在湿地面上，人弯腰去捡（手不举到镜头前）。

## 最新实测（#302b：分轨两条边界补齐 + 18 条分镜画面缺陷查因）

> 用户这轮的原话：「两批都做，先分轨后画面」。分轨剩下的两条边界先补，再逐条查画面。

### 一、分轨两条边界

**① 逐镜包补画面**：按分镜导出加勾选「同时出逐镜 mp4」，每镜多出 `sNN_clip.mp4`——画面从**成片**里按 `start + card_off` 切，音轨用该镜四轨现混。

- 为什么从成片切而不是从镜头原片重拼：原片有变速、有叠化、有定格兜底、有调色颗粒和烧录字幕，重拼等于再实现一遍渲染器，且很难和成片一模一样。从成片切是「所见即所得」，切点与 stems 完全同源（同一次 `_slice_shots` 的 `start/dur`）。
- 实测：34 镜 21.3s（复用了已在盘上的四轨），逐镜 mp4 时长与 manifest 偏差 >0.12s 的 **0 个**，总体积 24.4MB。

**② 03 音效 / 02 BGM 整列为空，是真的漏了层**：

| 现象 | 真因 | 修法 |
|---|---|---|
| `03_音效.wav` 整条静音 | 旧版只贴 `audio_mix.shots`（成片页的贴片音），而观众在成片里真听到的**音效点**（脚步/门/手机/纸张/撞击）是特效层 `edit_sfx.build_track` 合成的，在渲染时并入 `ambient_sfx.m4a`，**从来没进过 stems** | 分轨时按同一套规则重算音效点，单独合进 03；`report.sources` 写明本条内容（`音效点` / `贴片音`） |
| `04_环境音.wav` 比成片安静一大截 | 旧版拿 `ambient_delay.m4a`——只有镜头原生底噪，漏了「按场景生成的环境音床」 | 改用 `ambient_bed.m4a`（native + bed，已经是渲染时的合成结果、且已按片头卡后移） |
| `02_BGM.wav` 整列为空 | 本集混音配置里根本没选曲（BGM 不是没渲染，是没选） | 新增「🎵 按剧情一键选曲」 |
| 四轨相加对不上成片 | 上面三条叠加 | 实测相关系数从 0.771 → **0.968**，幅度比 0.933（AAC + 闪避差的这点是编码与包络误差） |

**一键选曲的口径**（`edit_bgm.pick`）：只在本机已下载的 BGM 里选；读剧本/场景/台词的情绪（雨夜/离别/悬疑…），拿这套词去比曲名与描述；**硬排除**卡通、惊悚/恐怖、热血、战斗、试听版（`preview`）；时长按成片比——本地库 249 首候选里最长 57s，所以短曲要循环，能少循环一次就少一次（≥50s +6 / ≥40s +4 / ≥30s +2）。

本集实测选中 `DRONE - Ominous Feelings - Ambient Background Sound Effect`（57s，命中 ambient/drone/dark），自动铺满 141.45s 并开台词闪避（19 段 / -12dB）。第一版选曲被「夜」这种泛词主导，挑出「蟋蟀夜间氛围」「侏儒行走卡通」，已按上面口径改掉。

### 二、18 条画面缺陷：逐条查到的是**同一批提示词组装缺陷**

| 用户点名 | 查到的真因 | 修法 |
|---|---|---|
| S3/S4/S5/S11/S13/S22/S26/S32 手畸形、巨手、脸手比例崩 | `_part_shot_vars` 把「动作里有手 + 解剖词 + 景别是特写**或近景**」一律改写成「只有手和物件、脸和头出画」。近景里手只是动作的一部分，被裁成人造手部特写后模型只能靠一只手撑满竖幅 → 巨手、多指、比例崩 | **只有真特写**（`特写`）才允许裁脸；近景/中景保留人体与脸 |
| S16/S22/S23 道具奇怪 | 道具尺寸锚按 `props_json` 顺序取第一个命中项：S16 动作是「抽出信封夹层露出文件」，`props=[工牌, 文件]`，被锚成「工牌=一张卡」，于是文件画成卡片大小、手相对巨大 | 尺寸锚**优先取动作原文里点名的道具**，没点名才退回列表顺序 |
| S18/S20/S21/S28/S29 痣与肤色不一致 | `_char_short` 的识别锚（痣/疤/肤色）排在五官与服装之后，被 `_clip_words(..., 22)` 截尾，**有的镜有、有的镜没有**；多人镜（预算 12 词）更是整段不写 | 识别锚提前并加保底：截尾后校验「痣/疤 + 肤色」是否都在，缺一项就退回精简版；多人镜用短形（`mole under left eye` / `warm skin`） |
| S14–S17 人物没锁 | 同源：多人镜根本没有面部锚，单人镜又被裁掉肤色 | 同上，实测两人镜现在同时带 `mole under left eye, warm skin` 与 `scar on left cheekbone, warm skin` |
| S9 衣服像两层 / S22–S23 道具重复 | 负向里只有笼统的 `bad hands / bad anatomy`，没有「双层衣物 / 同一物件出现两次 / 悬空道具」 | 负向扩成三组具体词：手与解剖（extra/fused/six fingers、oversized hands、deformed wrists）、皮肤材质（plastic/waxy/doll-like skin）、衣物与道具（double-layer clothing、duplicated objects、floating props） |
| S7/S30 夜间光照不一致 | 渲染时 `look_of()` 逐镜喂了各自的 `image_prompt`，同一场夜戏因为台词/道具词不同，判定在「夜雨青蓝」和「室内暖调」之间跳 | 调色**按场次**判定一次，整场共用同一个 look（`look_cache`） |

**重装与验证**：改完用 `POST /api/episodes/12/rebuild-prompts`（不跑 LLM，8.1s 重装 34 镜）落库，提示词实测：

- S5（近景）不再被改写成「手和物件、脸出画」，恢复成带人形的 `medium close-up` + 周城面部锚。
- S7（双人特写）现在两个人都带识别锚：`female … mole under left eye, warm skin` / `male … scar on left cheekbone, warm skin`。
- S16 的道具锚从「卡」换成文件：`a stack of A4 printed documents held in a plain manila folder`。
- S3/S4/S13/S32 仍是正当的手部/双腕特写（这四镜本来就该拍手）。

![分轨双口径补齐后：四轨都有电平、闪避已开、逐镜 mp4 勾选、一键选曲入口](docs/screenshots/314_p14_tracks_fixed.png)

## 最新实测（#301：拆解改成两层流水线，单任务提示词更细且更快）

> 用户这轮的原话：「结构化拆解剧情作为一个任务，先出大框架，然后每个角色资产、场景资产、道具资产、镜头拆解等都作为单个任务来跑……通过现有 Ollama 模型，是否能更详细更具体更准确的提供单任务的提示词描述」。先做的是**层 2 场景镜头表 + 层 3 单镜画面**，资产层押后（它要先解决"资产证据汇总"的取数）。

**先量了才知道该拆哪一层**（本机 8GB / qwen3.5:4b / qwen3:8b，都关思考模式）：

| 测法 | 模型 | 单次耗时 | 输入 token | 输出 | 结果 |
|---|---|---|---|---|---|
| 老链路：整段规则 + 4 行剧本出 3~6 镜（30+ 字段） | 4b | 22.5s | **3925** | 1200（被截断） | JSON 不闭合 |
| 老链路同上 | 8b | 35.8s | 4143 | 1200（截断） | JSON 不闭合 |
| 单镜任务（瘦 system，12 字段） | 4b | **5.8s** | 427 | 131 | 完整 |
| 单镜任务 | 8b | 7.0s | 453 | 139 | 完整 |
| 三镜塞一次 | 4b | 1.7s | 435 | 104 | **只回 1 镜，漏 2 镜** |
| 三镜塞一次 | 8b | 8.6s | 462 | 372 | 完整 3 镜 |

根因是**上下文被规则吃满**：老的 `<system>` 光规则+字段表就 6559 字（≈3900 token），8k 窗口只剩 2k 给正文和输出，所以必须每 4 行切段、每段只敢出 3~6 镜，还常被写断。

**新链路（`backend/app/services/shot_pipeline.py`）**

| 层 | 粒度 | 只产出 | 预算 |
|---|---|---|---|
| 层 2 镜头表 | 每 4 行剧本一次 | 16 个瘦字段：景别/运镜/拍点/任务/入镜人/道具/台词/状态/转场/`brief`（≤25 字一句）/体位/轴线/主光基线 | ctx 4096、输出 900 |
| 层 3 单镜画面 | **每镜一次** | `subject_action`（身体部位级）/构图/站位/局部光/氛围/接触/特效/光晕/音效 | ctx 4096、输出 420 |
| 新实体补槽 | 本场真有新角色/新道具时一次 | 完整 `CANDIDATE_SCHEMA` 槽位（不进切镜提示词） | ctx 4096、输出 1400 |

分工边界写死在代码注释里：**切几刀要跨镜看阶梯，归层 2；这一镜画成什么样，归层 3；最终英文提示词仍然由模板+词库组装**，层 3 不产英文，避免和风格锁/负面词库/物理守卫两套体系打架（#90~#96 踩过的坑）。

**接线与回落**：`breakdown_episode` 增加 `mode`（pipeline / chunk），默认跟后台 `server.breakdown_mode`；层 2 抛错或没出镜头就**自动回落老的分段拆解**，单镜失败只把 `brief` 当动作兜底并记进 `prop_notes.detail_fallback`，绝不让一镜拖死整集。

**实测（ep12：1 场 57 行剧本）**：层 2 12 段（首次调用含模型冷加载 ≈80–160s，之后 13–30s/段）+ 层 3 44~50 镜（**1.6s/镜**，因为 prompt 只有 ~500 token）→ 整场 **385s**；老链路同场 346s / 34 镜。换算下来每镜 8.8s vs 10.2s，镜数更细（44 vs 34）、每镜多了构图/站位/局部光。

副本库端到端（`breakdown_episode` 全链路，含语法体检、轴线/光影执法、提示词组装）落库 50 镜，`image_prompt` 里风格锁、角色六层描述、体位、站位都在：

```
s03 中景/固定 task=action  comp=中景，居中 | light=局部顶光 | posture={"周城":"crouch"}
    action=周城低头看手中金属芯片
    image_prompt=modern TV anime, 3-tone cel shading, medium shot, crouching,
                 Zhou Cheng looks down at the metal chip in his hand, male, short black hair …
```

### 这一轮的踩坑（照实写）

- **8b 在这台 8GB 卡上不可用**：`qwen3:8b` + 8k 上下文会往 CPU 掉页，一次 1600 token 的镜头表 GPU 打满 5 分钟还没收尾。原计划"切镜用 8b 防漏镜"当场作废，改成 4b + 更小的单次任务；`breakdown_plan_model` 留成可配，16G 以上的卡可以自己试。
- **`think` 不关，输出预算会被思考吃光**：同样的提示，4b 内容全空、8b 700 token 全是思考过程。`OllamaAdapter` 的 `disable_think=True` 是这套拆法的前提，任何新任务都必须沿用。
- **单镜任务会稳定犯两类错**：把摄影机写进动作（"镜头下焦对准……随后向上摇动"）、用「+」罗列部位代替动词（"苏芮的脸 + 手部 + 被雨水打湿"）。加了 `_clean_action` 兜底：命中摄影机措辞或「+」就退回 `brief`，并剥掉"特写镜头："这类前缀；但「朝向画面右侧」这种有效站位不能误杀。
- **`subject_action` 有 1/6 概率返回数组/对象**（`[{"character":"周城","body_part":"全身",...}]`），直接 `str()` 会把引号花括号灌进提示词。统一走 `_as_text` 压成一句。
- **`composition` 第一版整场全空**：模型写完动作就收尾。改成"必填 + 给画位"，仍空时用「角度+景别+主体居中」兜底，不再让 `image_slots.composition` 空着。
- **老链路把 `posture` 丢了**：拆解结果里有体位表，但拼 `all_shots` 时没带，组装阶段只能靠 `_norm_posture` 猜。这轮补进落库字段。

### 已知边界（照实写）

- **资产层还是老做法**：角色/场景/道具槽位仍由拆解顺带发现（这轮只把它从切镜提示词里拆出来单独一次调用），"每个资产一个任务 + 证据汇总"是第二批。
- **提示词组装阶段仍是耗时大头**：50 镜首次要跑一遍中→英槽位翻译（约 8–10 分钟），结果落 `data/zh2en_cache.json`，同句复跑命中缓存。
- **首次调用慢**：4b 冷加载一次 60–80s，属机器 IO，不是逻辑问题；拆解中途 ComfyUI 若在出图，`_comfy_yield` 会先让显存，会额外等。

## 最新实测（#297：分镜真动起来 + 完整 ffmpeg + 参数自动匹配 + 插帧/音效点/超分）

> 用户这轮四件事：① 很多分镜是静态图、图片没真的动起来；② 装 ffmpeg 的 `eq` 滤镜；③ 特效参数自动按剧情匹配、人工项鼠标悬停要说明"改什么 / 影响什么"；④ 把上一轮押后的 6 插帧 / 11 音效点 / 14 成片超分一起做掉。回归片仍是 P14 第 1 集（34 镜 / 1 场景 / 19 句台词 / 9:16）。

**静态图的根因不在渲染器，在素材层**：ep12 的 34 镜里只有 s1 有 `video_path`，其余 33 镜是 `first_ready`；`batch_videos` 跑过 4 次全部 `cancelled`，都卡在"视频 s2（1/33）"——8G 卡单条 i2v 15–60 分钟，34 镜等于一整天。而旧渲染器对没视频的镜**静默换成首帧定格**，所以成片是"33 张幻灯片 + 1 段动态"。

| 这轮改了什么 | 做法 | 实测 |
|---|---|---|
| 定格兜底也要动 | `edit_motion.still_filter()`：先放大 2 倍再 `zoompan`，1.0→1.1 缓推，按镜号轮换 in/out/left/right | 三个静图窗口的 0.6s 帧差 **2.9–4.0**（旧版定格 = 0.0） |
| 短素材铺满镜位 | EDL 不再截短镜，改 `speed = max(0.35, src_dur/slot)` 慢放 | `speed_clips` 由 EDL 计算，字幕/混音跟着重算 |
| 慢放插帧 | ffmpeg `minterpolate(mci/aobmc/bidir)`，**先插帧后 setpts** | 2s 素材 → 48 帧 @24fps，一帧不重复；无 RIFE 本体（见边界） |
| 音效点 | 本地音效库优先（4127 条），命中不到就 numpy 合成 9 种；纯 numpy 铺轨 | `sfx.wav` 150.3s，非零窗口 6.2%，峰值 0.445；`ambient_sfx` 与 sfx 轨差 0.0094 |
| 成片超分 | ComfyUI 的 torch 跑自实现 RRDBNet + 分块推理，只对最终 mp4 跑一次 | 416×704 → **832×1408**，1.2s/29 帧耗时 78.7s（≈2.7s/帧） |
| ffmpeg eq | 磁盘上找到完整版 N-128273（含 eq/libx264/minterpolate/zoompan）接进 `config.py`，`grade_chain` 有 eq 就走 `eq=contrast:gamma:saturation` | 面板里 `ready.eq=true`，整套调色链改走 eq，缺 eq 自动回落曲线 |
| 参数自动匹配 | `POST /episodes/{eid}/fx/auto`：读场景/时段/动作密度/特写比/均长，推 11 层参数并回一份推导报告 | 本集：夜 100%/雨 74%/打斗 15%/特写 85%/均长 4.15s → LUT 0.62·颗粒 12·暗角 0.48·泛光 0.40·白闪 0.13·环境音 0.58 |
| 悬停说明 | `edit_fx.HELP`（约 20 条，"改的是啥 / 影响什么 / 建议区间"）+ 前端 `Tip` 组件气泡 | 11 处标签全部可悬停；气泡见下图 |

![按本集剧情自动匹配 + 悬停说明](docs/screenshots/303_p14_fx_auto_help.png)

静图运镜的三帧连拍（同一镜 0 / 0.6 / 1.2s，构图在缓慢收紧）：

![静图缓推三帧](docs/screenshots/304_p14_still_motion.png)

成片超分 A/B（左：416×704 直接放大；右：Real-ESRGAN 出 832×1408 再对齐裁切）：

![超分 A/B](docs/screenshots/305_p14_upscale_ab.png)

### 这一轮的踩坑（照实写）

- **判档不能读 `video_prompt`**：`_INDOOR` 里的"车厢/室内"是提示词通用词，第一版把 31/34 镜判成 `warm_indoor`（夜雨站台被判成室内暖调）。现在只信 `int_ext` / `tod` / `scene_name` / `light`，prompt 仅在结构化字段全空时兜底。
- **插帧后不能立刻 `fps=24`**：那等于把刚补的中间帧丢掉一半；正确顺序是 `插帧到 fps/speed → setpts 拉长 → 末尾 fps 归一`。
- **新版 ffmpeg 删了 `-vsync`**：`-vsync 0` 在 N-128273 上直接 `Unrecognized option`，改 `-fps_mode passthrough`。
- **超分权重命名不是 BasicSR 那套**：`4x-ESRGAN.pth` 是 Sequential 索引（`model.0` / `model.1.sub.N.RDBk.convj.0`），直接 `load_state_dict` 会全错位；`RealESRGAN_x2plus.pth` 的 `conv_first` 是 12 通道（不是 RGB 超分）、`RealESRGAN_x4plus.pth` 只有 5MB 且是另一套 `body.*`。现在只认 `4x-ESRGAN.pth`，键名 remap 后严格校验。

### 已知边界（照实写）

- **33 镜没有 i2v 视频这件事本身没解决**：本轮只把"没视频"的表现从死定格改成运镜 + 插帧，并让 `motion:{video:1, still:33}` 显形。真要 33 段视频得先启动 ComfyUI 并接受 ≈一整天 的串行生成。
- **插帧用的是 ffmpeg `minterpolate`，不是 RIFE**：rife-ncnn-vulkan 的 release 直连失败、gh-proxy 镜像 45MB 级也只有 ~1MB/3min。这是等价替代，慢镜足够顺，但不如 RIFE 干净。
- **超分默认关**：整片 148s 按 2.7s/帧折算 ≈2.7 小时，先定分辨率再开。

## 最新实测（#299：33 镜真出 i2v + RIFE 本体 + 整片超分独立跑）

> 用户这轮四个决定：「33 镜要不要真出视频：**要**」「整片超分：**要**」「RIFE 本体：**要**」「看下 ComfyUI 能不能生成缺失音效」。

| 环节 | 实测结果 | 证据 |
|---|---|---|
| 33 镜 i2v | 批任务 `1669` 01:03→02:54，**成功 28 / 失败 0**，≈3.4 min/条；连已有 4 条共 **34/34 镜都有视频**（115MB） | `POST /api/episodes/12/batch-videos`，`shots/*_video_00001__lc.mp4` |
| 成片重渲 | `final_ep12_edit.mp4` **147.21s / 32.8MB**，`motion:{video:34, still:0}`，`native_audio:34` | `GET /api/tasks/1671` |
| RIFE 4.9 | `rife49_sim.onnx`（20.5MB，hf-mirror 12.6s 下完）+ `tools/rife_cli.py`；单镜 2s→4s 慢放实测 **95 帧全是新帧**（mpdecimate 一帧不丢），51.9s/镜 | `tools/rife/rife49_sim.onnx`、`tools/rife_cli.py` |
| 整片超分 | 拆成独立任务 `edit_upscale_film`（`POST /api/episodes/12/edl/upscale`），不绑在渲染里；3533 帧实测 **3.4s/帧 ≈3.3 小时**，产物 `final_ep12_edit_x2.mp4` **1088×1920 / 147.21s / 141MB** | `GET /api/tasks/1673` |
| 音效 | i2v 每镜自带 `VAEDecodeAudio` 音轨，34/34 镜有原生环境声/动作声，逐段 `loudnorm=I=-21` 拉齐电平（成片 mean −24.6dB / max −3.7dB） | `native_audio: 34` |

成片抽帧（片头卡 / 雨夜站台 / 近景 / 双人 / 跌落道具 / 收尾）：

![成片抽帧](docs/screenshots/308_p14_film_allvideo.png)

剪辑页：34 段全部是 `视频`（没有一段静图），2:21；底部任务栏正在跑整片超分：

![剪辑页 34 段全视频](docs/screenshots/309_p14_edit_allvideo.png)

光学插帧引擎已切成 RIFE 4.9 本体，界面直报「RIFE 本体已就位（ONNX，CPU 推理）」：

![RIFE 引擎就位](docs/screenshots/310_p14_fx_rife.png)

整片超分 A/B（左 544×960 原片，右 1088×1920 超分后，同尺寸对照）：

![整片超分 A/B](docs/screenshots/311_p14_film_upscale_ab.png)

### 这一轮抓到的真 bug（为什么"视频白生成了"）

**EDL 不认「静图段 → 视频段」的升级。** `upgrade_report()` 按 clip 自己的 `kind` 去比文件：still 段只跟首帧比，所以 33 镜补出 i2v 之后升级报告**一条都不报**，渲染照旧拿静图铺满——先渲出来的那版就是 `motion:{video:1, still:33}`，看着"图片没动"。现在：

- `upgrade_report()` 只要镜头已有视频，就把静图段标成 `to_kind: "video"` 提议升级（仍是"点确认才动"，不自动替换）；
- `apply-upgrade` 升级时守住原镜位时长：视频比镜位短就按 `speed` 慢放铺满（渲染端有 RIFE 预插，慢放是顺的），不再把整集节奏改短；
- 实测 `33 处升级 → applied=33, left=0`，34 个 clip 全部 `kind=video`。

成片抽帧（片头卡 / 雨夜站台 / 近景 / 双人 / 跌落道具 / 收尾）：

![成片抽帧](docs/screenshots/308_p14_film_allvideo.png)

### ComfyUI 能生成"缺失音效"吗（照实回答）

分三类，别混：

- **能，而且已经在用**：H3 turbo / LTX 2.3 的 i2v workflow 本身就带 `VAEDecodeAudio → CreateVideo`，出片即带同步环境音与动作声（实测 s2 音轨 mean −16.7dB / max −0.8dB）。这条覆盖了绝大多数"脚步声/雨声/翻纸/震动"。
- **能，但要额外接线**：MiniMax Music 3 权重齐全（dit int8 2.4GB / fp16 4.7GB + text encoder 17.6GB），可本地出 BGM/氛围铺底。
- **不能（本机没有）**：foley 专用模型（MMAudio / AudioX / AceStep / StableAudio 权重全无）；Mirelo SFX、PikaSFX、ElevenLabs SFX 都是云 API 节点，要 key。所以"点名要某个具体音效"目前仍走本地音效库（4127 条）+ numpy 合成兜底。

**超分跑一半被打断，改成断点续跑。** 第一次整片超分跑到 **3500/3533 帧**时服务重启，任务被标成 `interrupted`、三小时的帧全在临时目录里但没有任何续跑入口——原实现一进来就 `unlink` 所有抽帧与已超分帧。现在：

- `realesrgan_cli.py` 加 `--skip-existing`（输出已存在就跳）；
- `upscale_video(..., resume=True)` 不再清工作目录，工作目录按倍数分开（`up_film_2x` / `up_film_4x`，避免 2x 的帧被 4x 复用）；
- CLI 输出改成流式读取，`i/N` 直接喂任务进度（以前只在结束时吐一行，界面永远卡在 50%）；
- 实测续跑：跳过 3500 帧、只补 33 帧 + 重编码，150 秒收尾。

### 已知边界（照实写）

- **整片超分是"过夜级"任务**：3.4s/帧 × 3533 帧 ≈3.3 小时，8G 卡上跑的时候 ComfyUI 不能再出片。
- **RIFE 只吃慢放镜**：speed=1.0 的镜不做插帧（没意义），所以本轮 34 镜 `slow_interp: 0`；慢放镜才会走 RIFE 预插，拿不到权重回落 `minterpolate`。
- **原生音频不可控内容**：i2v 的环境声是模型自己想象的，不保证跟剧本音效表一致；要点名的音效仍由音效库那轨负责。

## 最新实测（#264–#269：分镜 → 时间线 → 四轨成片全链路）

> 用户拍板「分镜=粗剪、无限画布=精修、配音按分镜、类剪映时间线成片」，MVP 先做第 0–3 轮（EDL + 两遍渲染 / 剪辑时间线 UI / BGM 自动剪 / 四条分轨导出），特效层延后。回归片用「冒烟测试-P11」第 9 集《末班地铁与未完成的票根》：23 镜 / 1 场景 / 8 句台词。

| 环节 | 实测结果 | 证据 |
|---|---|---|
| 成片 | `final_ep9_edit.mp4` **90.686s**（EDL 计划 91.044s，差 0.36s 来自叠化补偿），NVENC 硬编 + SRT 烧录 | `backend/data/projects/11/export/final_ep9_edit.mp4` |
| BGM 自动剪 | **99.9 BPM**，锚点 9 处，最大偏差 **110ms**，BGM 轨电平 −17.2 / −31.2 dBFS | `export/edit/ep9_bgm.wav` |
| 台词增益 | 8 句全部领先环境音 **7.5–22.9dB**（最差 64.31s 那句 7.5dB，0 句被盖），`truncated` 为空 | `tracks/track_report.json` |
| 四条分轨 | 每条 **90.686s / 15,997,124 字节**；四条相加 vs 成片音轨 **相关 0.9998、差 RMS −54.7dB** | `export/edit_ep9/tracks/` |

### 已知边界（照实写）

- 64.31s 那句「谁动我的票？」一度只领先环境音 5.5dB（短句 + 该镜底噪 −27.5dB 是全片最响），界面会亮「1/8 句被环境音盖住」。已按「台词整轨 +2dB + 软限幅」修掉（`_soft_limit()`：拐点 −3dBFS 以下逐样本线性、以上 tanh 压到 −1dBFS 天花板，只吃峰值不动 RMS），修后最差 1 句从 5.5dB 抬到 **7.5dB**，8 句全部 ≥7.5dB、告警消失。
- 音效轨目前是**占位静音轨**：ep9 没有可用音效素材，导出结构与对账已跑通，素材一进库即有声。
- 特效层（特效镜 + 视频音频再细调）按计划延后，未开工。

### 本轮全程序自查（全绿 / 一处真 bug 已修）

- 后端 `python -m compileall app` 退出码 0；`app` + `app.services` 共 **66 个模块**逐个 import 成功。
- 前端 `npm run build` 通过（33 modules / 1.60s，dist 1.04MB js + 51.7KB css）。
- 路由对账：后端 **156 条**路由 vs 前端 22 处 `/api` 字面量，未匹配 **0**。
- 接口冒烟：`/api/projects`、`/edl`、`/audio-mix`、`/director/meta`、`/settings`、`/voice-sources`、`/voice-library`、`/tasks`、`/skills` 全 200；分轨下载带 Range 返回 `206 bytes 0-1023/15997124`。
- **pyflakes 抓到一个真 bug**：`shot_service.py` 的 QC 分支引用了未定义的 `blender_previz`（那个 import 只写在 `generate_previz3d` 函数体内），`NameError` 被外层 `except` 吞成一行「[qc] 比例回退失败」——也就是说「道具比例失真 → 缩体块重渲 previz」这个定点修复**一直没生效过**。已在该分支就地 import 修好。

## 全界面一览（当前版本实拍）

> 九个工作台页 + 后台配置，1680×1050 逐页点左栏导航实拍，用于核对版式与入口位置。

| 页 | 实际内容 | 截图 |
|---|---|---|
| 项目中心 | 新建项目表单 + 项目卡（进入工作台 / 删除） | ![项目中心](docs/screenshots/236_ui_projects.png) |
| 剧本工坊 | 风格锁只读条 + 光影滤镜 + 大纲输入 + 分集列表 | ![剧本](docs/screenshots/237_ui_script.png) |
| 资产库 | 角色 / 场景 / 道具三类设计板卡 | ![资产](docs/screenshots/238_ui_assets.png) |
| 分镜页 | 23 镜头卡：首帧、提示词、参数溯源、质检角标 | ![分镜](docs/screenshots/239_ui_storyboard.png) |
| 无限画布 | 左侧素材栏（5 角色 / 1 场景 / 2 道具）+ 节点与连线；「铺满素材」一键 54 节点 116 连线 | ![画布](docs/screenshots/240_ui_canvas.png) |
| 配音页 | 角色音色分配、逐句试听、本地音色库（分类 + 搜索 + 分页） | ![配音](docs/screenshots/241_ui_voice.png) |
| 成片页 | 时间线、混音、字幕烧录、导出入口 | ![成片](docs/screenshots/242_ui_export.png) |
| 剪辑页 | EDL 时间轴 + 单镜入出点/变速/叠化 + BGM 自动剪 + 分轨导出 | ![剪辑](docs/screenshots/243_ui_edit.png) |
| 技能页 | 内置导演/表演 Skill 清单 | ![技能](docs/screenshots/244_ui_skills.png) |
| 后台配置 | 模型档位 / LoRA 与加速 / 服务与路径 / 工作流体检 / 音色源 | ![配置](docs/screenshots/245_ui_settings.png) |

## 最新一轮冒烟（#222，P10 设计板回归修复 + 同车一致性）

> 用户报了两条回归：「场景设计图、道具设计图又变回单图，且拼版上的字又变成伪字」和「同一辆公交车生成的 3 张场景图完全不关联」。这一轮先把根因钉死，再把 P10 的 5 个实体（3 场景 + 2 道具）逐条重渲验收。

| 界面 | 实际结果 | 截图 |
|---|---|---|
| 资产页 | 5 张卡封面全部是**拼版设计板**（此前最新图其实是 iso 剖面图 / 旧单图，把拼版顶掉了）；场景卡带 `🔗 公交` 组标 | ![资产页](docs/screenshots/126_assets_boards_p10.png) |
| 场景卡编辑 | 历史版本里能区分「拼版 / 主视角纯净图 / iso 剖面」，锚点锁定的是主视角纯净图 | ![场景卡](docs/screenshots/127_scene_board_viewer.png) |
| 道具区 | 旧报纸（正/反面 + 纸纹 + 内容参照）、手机（主视 + 三视 + 材质）都是拼版 | ![道具区](docs/screenshots/128_prop_boards_p10.png) |

三个机位同一辆车的验收点（`p10_scene{6,7,8}_board_927918123.png`）：同一组藏青座椅（同款靠背弧线与头枕高度）、同一套黄色扶手与立柱、同一比例的车窗与窗框、同一块灰蓝地板，只有灯光按各自 `light` 槽位偏暖/偏冷。

### 这一轮修掉的问题

1. **「又变回单图」的真因不是版式，是分支**：`generate_asset` 在 `slots` 里没有 `space`/`subject` 时**静默回落到旧的单张设计图通道**（meta 带 `design_sheet:true`），而拆解自动发现的场景/道具恰恰槽位常空。修法：守卫放宽 + `_fallback_slots()` 补最小槽位 + **一律走 `generate_scene_board` / `generate_prop_board`**，代码里不再存在"单张设计板"这条路。
2. **卡封面被 iso 剖面图顶掉**：`auto_scene_anchors` 生成 45° iso 图后它是"最新一张"，资产卡取最后一张就显示成单张斜视图。修法：后端下发 `cover_image_id`（`board/design_sheet` 3 分 > `plain_view` 2 分 > 普通 1 分，iso 直接排除、同分取最新），前端改用它；iso 图同时在 meta 打 `iso_layout:true`，锚图同步时主动让位给设计板主视角。
3. **一格失败整张板报废**：`_run_board_parts` 每格失败重试一次（先 `free_memory()` 再等 3 秒）。场景 8 第一次就是这么挂的（`RuntimeError: 场景设计板主视角生成失败`），实际是显存被上一次渲染占满，`POST :8188/free` 后重发即成功。
4. **同车不一致**：新增场景组机制（`set_key` / `set_canon` / 组内共用 seed 与锚图），见上表「场景一致性」。P10 三个公交机位自动分成 `公交` 组，渲出来的座椅、扶手、车窗、地板逐格对得上。
5. **伪字**：拼版上的标题、信息栏、色卡、内容参照全部走 PIL 真字；画面内的字仍由模型写（`text_content` / `back_content`），写不对时用资产卡「📝 改字」框选局部重绘，不动纸纹与版式。

## 最近一次实测：Previz「✅ 应用 → ③ 重出视频」真跑（#224）

> 用户要求在第 2 镜真点一次「应用到视频」，确认第 ③ 步在 UI 里能从头走完。**结论：链路能走完、视频真出了**；沿途三个"时间阈值"设错的坑都修了。

| 环节 | 实际结果 | 证据 |
|---|---|---|
| ③ 成片 | task 1196，14:22 → 14:42 **done 100%（约 20 分钟）**，`p10_s2_video_00001__lc.mp4` 0.6MB / 544×960 / 107 帧 / 4.46s / `vid_h3_turbo` | 抽第 40 帧：赛璐璐画面正常，不是黑片 |
| 镜头卡 | `video_path` 写回、`status=video_ready`，卡片角标变「● 已出片」，视频位显示首帧海报 | `docs/screenshots/129_s2_video_ready.png` |
| 首帧质检 | 重启后单跑 task 1197：**37.1 秒** 出 `verdict=pass`，六项全答（此前 361 秒 ReadTimeout） | — |

![第 2 镜成片后：质检通过 + 已出片](docs/screenshots/129_s2_video_ready.png)

![视频第 40 帧](docs/screenshots/129_s2_video_frame40.png)

三个坑（细节见 CHANGELOG #224）：

1. **看门狗把正常慢跑判成卡死**：H3 的进度是跳变的（30% 一直不动，19 分钟时直接 85%），45 分钟无事件不等于卡死。`video_stall_minutes` 45 → **100**。
2. **首帧质检 361 秒 ReadTimeout**：四个问题串行、`QC_TIMEOUT` 是"每次读"超时，叠加起来 361 秒；`/free` 后立刻请求 ollama 又撞在显存还没还的窗口里。改成**总预算 120 秒 + 逐问取到多少算多少**（缺项标"跳过"，只有答出 ≤1 项才判 error），并按 `/system_stats` 等显存真还回来。
3. **前端 8 分钟硬截断把成功报成失败**：`waitTaskDone` 原来固定 8 分钟上限，于是面板写着「应用失败」，后端其实 20 分钟后 done、成片已落盘。改成 ①②15 分钟、**③ 90 分钟**，文案「（已等 n 分钟）」，超时只说「仍在后台跑，完成后镜头卡会自己更新」，不再加"失败"字样。

**本机 H3 排期口径（#225 修正）**：4 秒 / 544×960 一条，**干净内存下 ≈ 3.5 分钟**（实测 211s、222s 两条），**RAM/分页压力下 20 分钟级别**（#224 那次正是蓝屏前跑出来的）。判断"卡死"仍按 100 分钟看门狗余量；正常排期按 4 分钟/条，先看 GPU 空闲与任务栏再决定要不要连跑。

## 多镜连续出片实测：第 1 镜走同一条链（#225）

> 第 2 镜跑通后，把第 1 镜（4s 特写→近景、林晚攥咖啡杯、接触=grip）也按「✅ 应用 → ① previz → ② 首帧 → ③ 视频」重跑，看多镜连续出片稳不稳。

| 环节 | 实际结果 | 证据 |
|---|---|---|
| ① previz | task 1202 done，`p10_s1_previz_00004_.png`（改机位后头肩居中） | 旧版 `_00003_` 人只剩头顶 |
| ② 首帧 | task 1203 done，`p10_s1_first_00002_.png`，QC pass | 手握咖啡杯、顶棚不再占 2/3 |
| ③ 视频 | task 1204，15:23:45 → 15:27:27 **done（222 秒）**，`p10_s1_video_00002__lc.mp4` 3.33MB / 544×960 / 4.45s | 抽第 40 帧画面正常 |

![第 1 镜重新出片后：质检通过 + 已出片，封面已是新首帧](docs/screenshots/130_s1_video_ready.png)

![第 1 镜视频第 40 帧](docs/screenshots/130_s1_video_frame40.png)

这一轮抓到并修掉的三个问题（细节见 CHANGELOG #225）：

1. **特写机位重复抬升**：`_SIZE_CAM["特写"]` 的 +0.48 与 `aim_z=1.5` 叠加成 1.98m 平视，人像被压到画幅下沿；改成「抬升只给全景/远景」后取景正常。
2. **`interrupted` 状态没人认**：蓝屏把任务标成 `interrupted`，前端既不认完成也不认失败，会空等到 90 分钟上限；现在立刻抛「被中断，点本镜🎥 视频再跑一次即可」。
3. **分镜卡封面拿旧缓存**：`/frame-file` 请求没有版本参数，重出首帧后卡片仍挂旧首帧当封面；改成用产物路径当 `?t=` 版本号。

蓝屏本身是机器问题（近 18 小时 5 次，0x7E / 0x3B 交替），不是链路 bug：重启后任务队列如实标 `interrupted`，重发即正常出片。

## 第 3 镜回归：多人镜（#226）

第 3 镜（5s 近景、固定/slow、老陈「我是陈默」）原来只有首帧，这次补齐成片，同时拿它回归「两人同框」这条最容易出错的路：

| 环节 | 结果 |
|---|---|
| ① previz | 1207，`p10_s3_previz_00013_.png`：林晚立左前景、老陈坐右（修镜像前是反的） |
| ② 首帧 | 1208，`p10_s3_first_00004_.png`，QC pass（六项 100 分） |
| ③ 视频 | 1209，17:14 → 17:48 **done（约 33 分钟）**，1.79MB / 544×960 / 124 帧 / 5.17s |

![第 3 镜：两侧站位与 180 度轴线一致](docs/screenshots/131_s3_previz_axis.png)

![分镜卡：质检通过 + 已出片](docs/screenshots/131_s3_video_ready.png)

![视频第 70 帧](docs/screenshots/131_s3_video_f70.png)

三个人才暴露出来的问题：

1. **previz 左右是镜像的**：相机固定在 +Y 朝 -Y 看，屏幕右其实是 -X，而代码把 blocking 的「左」摆到 -X。单人镜看不出来，两人同框立刻翻面。已改成「左 → +X」。
2. **姿态字段缺人**：老陈的 `posture_json` 是空串，previz 就当站姿渲——可这一镜他是坐在座位上说话。已补成「林晚站、老陈坐」。
3. **「空气凝固」被当成时间定格**：`atmosphere` 本意是气氛紧张，却命中了 `time_freeze` 关键词「凝固」，把 `camera slowly orbits the frozen moment` 塞进一个固定机位对话镜。词表已去掉「凝固」。

**长镜排期**：5s 镜实测 33 分钟（4s 只要 3.7 分钟），H3 进度是 30→44→57→71→85 这种跳变，每档能停 5–8 分钟，别拿 4s 的耗时线性外推。

## 最新一轮冒烟（#193 / #194，从头新建 P9 跑全链路）

> 用户要求"从头到尾重新新建一个冒烟测试，发现问题并修复，修完继续跑，直到结束"。新建 `冒烟测试 P9`（9:16 / `anime_2d` / 22 镜），全程 HTTP API 驱动 + Playwright 截图。**这一轮抓出的最有价值的 bug 不在代码里，在环境**：8GB 卡上 Ollama 与 ComfyUI 不能共存（详见下方）。

| 步 | 界面 | 实际结果 | 截图 |
|---|---|---|---|
| 1 | 项目中心 | 新建「冒烟测试 P9」，22 镜短片 | ![项目中心](docs/screenshots/smoke_p9/01_projects.png) |
| 2 | 剧本页 | 大纲 → 剧本 → 拆解 22 镜（单镜 3-6 秒，不做数量限制） | ![剧本页](docs/screenshots/smoke_p9/02_script.png) |
| 3 | 资产页 | 6 个实体（陈默 / 林晚 / 末班公交 / 死亡登记簿 / 乘客名单 / 纸条），设计板文字全中文、背面与正面内容不同 | ![资产页](docs/screenshots/smoke_p9/03_assets.png) |
| 4 | 分镜页 | **22/22 首帧出图**，21 镜 VL 质检；4 条脏数据按新闸门回放修正 | ![分镜页](docs/screenshots/smoke_p9/04_storyboard.png) |
| 5 | 无限画布 | 语义连线与孤岛补充 | ![画布页](docs/screenshots/smoke_p9/05_canvas.png) |
| 6 | 配音页 | 音色自动分配就位 | ![配音页](docs/screenshots/smoke_p9/06_voice.png) |
| 7 | 成片页 | 时间线 / 混音 / 字幕 / 导出入口 | ![成片页](docs/screenshots/smoke_p9/07_export.png) |
| 8 | 后台配置 · 模型档位 | 生图 Qwen-Image / 生视频 H3 turbo / SDXL 仅剩九宫格拼版与 3D 白模两条轻量用途；H3 长边 960 + 显存建议 | ![配置模型档](docs/screenshots/smoke_p9/08_cfg_models.png) |
| 9 | 后台配置 · LoRA 与加速 | 蒸馏 LoRA 与注意力后端 | ![配置LoRA](docs/screenshots/smoke_p9/09_cfg_lora.png) |
| 10 | 后台配置 · 服务与路径 | ComfyUI / Ollama 地址与安装目录 | ![配置服务](docs/screenshots/smoke_p9/10_cfg_server.png) |
| 11 | 后台配置 · 音色源 | edge / 本地服务切换 | ![配置音色](docs/screenshots/smoke_p9/11_cfg_tts.png) |
| 12 | 后台配置 · 工作流体检 | 粘 ComfyUI workflow JSON 逐条核对模型是否就位 | ![配置工作流](docs/screenshots/smoke_p9/12_cfg_workflow.png) |

### 这一轮修掉的问题

1. **8GB 卡上 Ollama 与 ComfyUI 不能共存（本轮最大发现）**。实测：ComfyUI 空闲时 `qwen3.5:4b` 跑 80 token 只要 **4.8s（17.23 tok/s）**、加载 3s；**ComfyUI 出图中**，同样请求 **300 秒不返回**（不是慢，是卡死）。这一条解释了此前所有"LLM 神秘超时"：拆解跑 21 分钟、`confirm-candidates` 300s、槽位补全 90s 超时。修法：ComfyUI 队列非空时 LLM 请求先让路（`_comfy_yield`，最多等 60s），`keep_alive` 从 30 分钟收到 2 分钟。修后 6 个资产槽位重铸从"90s 超时"变成 **6~15 秒**全部成功。
2. **连接池打满导致首帧后半段全 500**：`QueuePool limit of size 5 overflow 10 reached`，22 镜并发时从 s16 起全挂。扩到 `pool_size=20 / max_overflow=40 / pool_timeout=20` + `pool_pre_ping` + `pool_recycle=1800`。
3. **多人镜合成在 8GB 卡上卡死**：`Qwen-Image-Edit(2511)` fp8 要 offload 大半，20 分钟不返回（连跑两次都超时）。换成「单人A 当 init 的普通 img2img（denoise 0.62，约 50s）+ PIL 羽化拼接兜底」，A 的脸与构图由 init 继承，第二人靠提示词落位。
4. **道具名与内容不一致导致质检误判**：「折叠纸」里装的是一份名单，VL 顺着名字去认，反复判 s4/s11「道具没入画」。改名对齐内容（→「乘客名单」），并把质检的纸类宽容扩展到书册类（簿 / 册 / 卷宗 / 台账 / 名录）—— VL 在 560 分辨率下只会说"一本深色小册子"。
5. **深色书册封面上的字是伪字**：程序贴字原来只接管平铺纸。新增 `book_cover_quad`（暖深色块 → Canny → 默认框三路找封面四角）+ `book_title_overlay`（按封面四边形 `warpPerspective`，**字体跟着封面角度变形**，深封面烫金/浅封面深墨）+ `blank_book_ink`（先抹掉模型自绘的伪字，`15×15` 开运算剔除大块高光只在细笔画上 inpaint，否则封面糊一块灰雾）。
6. **8GB 卡默认直取 13.5GB 图片模型**：`pick_model` 的"直取 defaults"分支绕过了显存检查。补一次核对：放得下走默认档，放不下自动降到"能放下的最高档"并打中文日志。
7. **拆解层的真实逻辑闸门**（延续"不符合认知的状态不该出现"）：`R10 floating_prop`（静物写成"悬浮/凌空"→ 被角色捏在手中）、`R11 vehicle_furniture`（车厢里出现"桌面"→"座椅靠背"）、`R1b broken_clause`（天气词删干净后留下的半个句子收口），并把 `R1` 的清洗字段补上 `subject_action` / `blocking`（原来只洗三个提示词字段，所以"雨幕"会漏进提示词）。

## 最新一轮冒烟（#181，清库后从零建项目跑通全链路）

> SDXL 首帧通道退役（#179/#180）之后的回归验证：清掉历史项目与历史产物，新建 `冒烟测试 P8`（9:16 / `anime_2d`），全程只走 HTTP API 驱动，不点界面。除配音与合成外每一环都真跑，截图同机抓取（1680×1050）。

| 步 | 界面 | 实际结果 | 截图 |
|---|---|---|---|
| 1 | 项目中心 | 清库后新建「冒烟测试 P8」，一句话设定「全链路冒烟：验证首帧全量迁 Qwen 后的完整链路」 | ![项目中心](docs/screenshots/01_projects.png) |
| 2 | 剧本页 | 大纲（task 713）→ 剧本（714）→ 结构化拆解（715），产出 9 镜（特写偏多、单镜 3-5 秒），候选自动收集 2 角色 1 场景 | ![剧本页](docs/screenshots/02_script.png) |
| 3 | 资产页 | 陈默 / 林晚 / 末班公交车三张设计板（任务 716/717/718，角色 5 步 + 场景 4 步，合计约 6 分钟），文字全中文渲染 | ![资产页](docs/screenshots/03_assets.png) |
| 4 | 分镜页 | 镜 1 特写（带 VL 质检：**六项通过 100 分**）与镜 2 中景（不跑质检）各一次出图，**40-50 秒/镜**；手写名单在首帧里就有表格与字迹，不是白纸 | ![分镜页](docs/screenshots/04_storyboard.png) |
| 5 | 无限画布 | 资产 / 首帧 / 视频节点自动铺开，语义连线 | ![画布页](docs/screenshots/05_canvas.png) |
| 6 | 配音页 | 角色音色已自动分配（本次未跑合成） | ![配音页](docs/screenshots/06_voice.png) |
| 7 | 成片页 | 时间线显示「已出视频 0 个 / 有台词 5」，轨道与导出入口就位 | ![成片页](docs/screenshots/07_export.png) |
| 8 | 后台配置 · 模型档位 | 生图 Qwen-Image / 生视频 H3 turbo / 参考生图两条 SDXL 档的 hint 已改为「九宫格拼版 + 3D 白模用（首帧已迁 Qwen）」 | ![配置模型档](docs/screenshots/08_cfg_models.png) |
| 9 | 后台配置 · LoRA 与加速 | 蒸馏 LoRA 开关与注意力后端 | ![配置LoRA](docs/screenshots/09_cfg_lora.png) |
| 10 | 后台配置 · 服务与路径 | ComfyUI / Ollama 地址、安装目录、extra_model_paths | ![配置服务](docs/screenshots/10_cfg_server.png) |
| 11 | 后台配置 · 音色源 | edge / 本地服务切换 + 本地音色库检索 | ![配置音色](docs/screenshots/11_cfg_tts.png) |

镜 1 视频（H3 turbo + rain/fog 后期 + 光影稳定，**90 秒**出片）实测画面：人物与资产板同脸、纸面表格保留、雨丝叠加正常。两条待办记在这次冒烟里：① 拆解把「纸质名单」判进 `prop_notes.skipped`，于是本项目道具库为空——与"纸上必须有内容"的口径冲突，需要在拆解条里把"带字的纸"列为道具候选；② 雨层是全局叠加，**车内镜也在下雨**，属于"背景凭空加元素"，需要按 `int_ext` 关掉室内雨。

## 端到端走查（真实跑一遍，逐步截图）

> 下面这一组截图不是摆拍：清空数据库后从**零**建了一个演示项目《夜班公交》（一句话设定「末班公交上，司机发现每晚最后一个乘客都不在下车名单里」），用默认 4B 本地模型 + `anime_2d` 风格锁一路点到出图，每一步都是当前版本界面的真实状态（1600×1000，Playwright + 系统 Chrome 抓取，`0 pageerror`）。跑这一遍同时抓出并修掉了 8 个真 bug，见下方「本轮修掉的问题」。

| 步 | 界面 | 发生了什么 | 截图 |
|---|---|---|---|
| 1 | 项目中心 | 空库首屏，左侧八页导航 + 新建项目表单 | ![项目中心](docs/screenshots/e2e/01_项目中心.png) |
| 2 | 新建项目 | 填名称「夜班公交」+ 一句话描述（描述会自动带进剧本页大纲输入） | ![新建项目](docs/screenshots/e2e/02_新建项目表单.png) |
| 3 | 项目卡片 | 创建完成，卡片可「进入工作台」或「永久删除」 | ![创建完成](docs/screenshots/e2e/03_创建完成.png) |
| 4 | 剧本工坊 | 顶部只有风格锁只读信息条（不允许随手改）+ 光影滤镜下拉 + 大纲输入框 | ![剧本页](docs/screenshots/e2e/04_剧本页.png) |
| 5 | 分集大纲输入 | 换成本集真实设定（都市悬疑、末班公交），多行文本直接写 | ![填大纲](docs/screenshots/e2e/05_剧本页_填大纲.png) |
| 6 | 生成大纲中 | 4B 模型分批生成，任务条实时进度 | ![生成大纲](docs/screenshots/e2e/06_生成大纲_进行中.png) |
| 7 | 大纲完成 | 3 集大纲落库，分集列表可直接切集 | ![大纲完成](docs/screenshots/e2e/07_大纲生成完成.png) |
| 8 | AI 写本集剧本 | 按大纲写第 1 集，标准影视格式（场号 / △动作行 / 对白） | ![剧本生成中](docs/screenshots/e2e/08_剧本生成中.png) |
| 9 | 剧本正文 | 秒级出稿，正文可全文手改 | ![剧本完成](docs/screenshots/e2e/09_剧本生成完成.png) |
| 10 | 结构化拆解 | 剧本 → 16 个镜头（景别 / 运镜 / 拍点 / 台词 / 道具 / 角色），约 3 分钟 | ![拆解中](docs/screenshots/e2e/10_拆解进行中.png) |
| 11 | 拆解完成 | 分集状态转 `broken_down`，底部任务条留痕 | ![拆解完成](docs/screenshots/e2e/11_拆解完成_候选确认.png) |
| 12 | 候选确认面板 | 剧本页最底部：拆解发现 4 角色 / 1 场景 / 5 道具，逐条确认后一键批量出图 | ![候选确认](docs/screenshots/e2e/12_候选确认面板.png) |
| 13 | 批量出图 | 11 个 `asset` 任务 + 12 个 `polish`（初图 10% 微调）串行进队列 | ![批量出图](docs/screenshots/e2e/13_资产批量生成中.png) |
| 14 | 资产库 | 角色 / 场景 / 道具全部出成**设计图版式**（立绘 + 服装分层 + 表情头 + 材质格 + 手写标注，米黄纸纹底） | ![资产库](docs/screenshots/e2e/14_资产库_设计图.png) |
| 15 | 分镜时间轴 | 16 镜镜头卡：首帧 / 尾帧 / 视频 / 说话镜 + 参考·动作·摄像 + 接力重链 + 衔接体检 | ![分镜页](docs/screenshots/e2e/15_分镜页.png) |
| 16 | 无限画布 | 节点式工作台，一键铺满 → 自动连线 → 分列重排，语义连线带标签 | ![画布](docs/screenshots/e2e/17_画布_节点工作台.png) |
| 17 | 画布选中聚焦 | 选中一个节点，邻居与相关连线加粗，其余淡到 30% | ![画布选中](docs/screenshots/e2e/18_画布_选中聚焦.png) |
| 18 | 配音 | 按角色锁音色 + 语气层，逐句 edge-tts，零显存 | ![配音](docs/screenshots/e2e/19_配音页.png) |
| 19 | 成片 | 时间线粗剪（绿=有视频 / 黄=仅首帧）→ 混音 → SRT 字幕 → 剪映草稿 / FCPXML | ![成片](docs/screenshots/e2e/20_成片页.png) |
| 20 | 后台配置 | 四个选项卡：模型档位 / LoRA 与加速 / 服务与路径 / 音色源（本地） | ![配置](docs/screenshots/e2e/21_配置弹层.png) |

### 本轮修掉的问题

1. **道具槽位"空壳"被当成已填**：`prompt_json` 只有 `{"category":"core"}` 时，旧判据（字典非空即算有槽位）会跳过设计补全，出图拿英文 key 当主体词 —— 实测 `rearview_mirror` 出成整车 3D 模型、`system_list` 出成金色盔甲。现在去掉 `category/etype/kind/role` 这些元数据键后为空即视为空壳，且补全改成每批 6 个循环调用（原来一次 `max_items=8` 会静默漏项），未补全的实体回写进 `created.slots_missing`。
2. **场景名尾部 `[内][夜]` 未归一**：剧本题头 `1-1 末班 47 路公交 [内][夜]` 被剥成带标注的名字，和 LLM 声明的候选 `末班 47 路公交` 对不上，同一场建了两份资产、镜头还绑在另一份上。现在循环剥掉尾部只含 内/外/日/夜/晨/昏/int/ext 这类语义的括号标注，`医院（旧楼）`、`天台 深夜` 这类实质限定保留。
3. **拆解产出的实体名是英文 key**：中文剧本却给出 `pen` / `rearview_mirror` / `system_list`，画到设计图上就是一行英文大字。现在 schema 明确要求角色/场景/道具名用简体中文并给了反例；存量数据也一并改成中文（`乘客名单`/`皱褶车票`/`沾血匕首`/`圆珠笔`/`车内后视镜`），镜头的 `props_json` 引用同步替换，出图不再拿英文 key 当主体词。
4. **「整理布局」把同类节点排成一条长龙**：11 个资产节点全堆在一列，总高 2900px+，要缩到 28% 才看全 —— 等于又回到"看不出关系"。现在单列纵向超过 1240px 就向右折行，并按实际包围盒自动选缩放比例（15%–60%）。
5. **台词里带半角括号就解析不出说话人**（配音被彻底阻断）：拆解产出的是 `司机 (惊恐): 系统显示今晚最后一位下车的是……`，旧正则只认全角 `（惊恐）` 且不容空格，整行掉进 else 归成旁白，配音于是卡在「旁白未选音色」。现在括号全/半角、括号内外空格、`(OS：画外音)` 这类嵌套都吃得下。
6. **成片把"只出了首帧"的镜头整段丢掉**：导出只收 `video_path` 存在的镜头，16 镜里只有 1 条视频时成片只剩 3.06 秒，而时间线明明把"仅首帧"标成黄色。现在缺少视频但有首帧的镜头会补一段 3 秒静图段（`-loop 1` + NVENC，按 mtime 幂等），返回值多一个 `stills` 计数；实测 `segments 3 / stills 2 / 11.08s`。
7. **首帧出成"上下两格漫画分镜"**：连续三次首帧都是同一张脸画两遍、带白边框 —— 换 seed、把 `comic panel / split screen / frame border` 写进负面都没用。根因不在提示词：`_cn_plan` 的 depth ControlNet hint 会依次回退到「本镜上一版首帧」和「场景锚图」，而场景设计图本身就是 `主视图 + 第二角度 + 材质特写 + 平面草图` 的多格拼版，depth 把这套版面结构原样灌进了镜头。现在去掉场景锚图这一层兜底（场景一致性交给双路 IPA 的参考图，不需要结构图再兜一次底），重出三镜首帧全部回到单幅画面。
8. **扁平纸面道具被套上了"立体器物"设计板**：`PROP_DESIGN_SPEC` 全套语汇都在描述一件有体积、有雕花、要量尺寸的东西 —— `three-quarter view`、`surface ornament, carving`、`dimension lines with measurement ticks`、`color swatches`。对一张 0.1mm 厚的名单纸，"雕花 + 四分之三视角"直接把底模带进了陶瓷器皿的语义空间：实测「乘客名单」出成一只带尺寸标注和色卡的古董花瓶，改名字、加负面都无效，因为模板本身在描述花瓶。现在按 `subject/details/name` 判定是不是扁平纸面类（paper/sheet/list/ticket/photo/map…），命中则换成 `top-down front view + 纸边厚度特写 + 只量宽高` 的扁平版式；同时修掉「圆珠笔」因 purpose 里提到 `manifest` 就被判成文字道具、把 `"pen"` 写在笔杆上的问题（笔杆上真的印出了 `pebn`），文字渲染现在只由 `text_content` 槽位明确决定。
9. **资产库的设计图根本没进分镜**（"图躺在库里，首帧还是白底"）：`_scene_anchor` 只认 `scenes.anchor_path`，而本项目 4 张场景资产全是 `design_sheet=True` 的设计图、`anchor_path` 是空的 → 返回 `None` → `_gen_frame` 拿到的 `scene_ref` 恒为 `None`，首帧零场景参考，背景永远一片浅色。改法：新增 `_scene_main_crop()`，把设计图**上部的主 establishing view** 裁成单幅（`0.06w,0.01h → 0.80w,0.48h`，长宽比越界则回退中心窗），缓存在 `projects/<id>/tmp_ref/scenemain_*.png`；`_scene_anchor` 增加 `save_root` 形参，普通成图优先、没有则回退这张裁切图。同时给双路 IPA 的**场景路**补 `end_at: 0.5`：两路都作用到采样结束等于拿"室内大光比场景图"反复重绘人脸，实测接场景后 s1 人物眼睛从深棕变亮蓝、脸型也漂了，50% 步数后交棒给角色路即恢复正常。
10. **多格设计图当 depth hint 会把人压没**：修完第 9 条后顺手给全景镜也挂上场景 depth，结果 s3 出成**纯空车厢**——两张脸被空景结构完全压掉。现在这条通道只开给**无人镜/空镜**（`not has_chars`），人物镜的景只走「双路 IPA 场景槽 + 提示词环境词」。同时确认了角色定妆图是**米色背景板**，PLUS 预设会把这层底色一起迁移进分镜：双人镜（s3）无论怎么调权重（0.245 → 0.19、`end_at` 0.55 → 0.4、负面压 `plain/beige background`）背景仍是米色——这是"两张单人定妆图拼一个双人镜"的能力边界，已在文档里标注，下一步要给角色参考图做去背景再喂 IPA。
11. **道具改名把中文灌进了英文提示词**：把 `pen` 改成中文「圆珠笔」时，镜头卡里的 `image_prompt` / `subject_action` 同步替换，于是出现 `the hand grips the 圆珠笔 tightly` —— SDXL 读不懂中文，这半句直接作废，主体词等于没了。现在新增 `_localize_props()`：提示词里出现中文道具名，就按 `props` 表映射回**短名词**（`圆珠笔 → ballpoint pen`，不用 subject 全句，否则 77 token 预算会被挤爆），并清掉替换后残留的双冠词（`the a xxx`）；存量 4 处提示词同步清洗。
12. **分镜里的角色"不是资产库那个人"**（用户拿着资产库陈默和首帧陈默对比，判定"完全不是一个脸"）：查下来 IPA 参考图没错（`face3_*` 裁出来的确实是陈默的脸），真因是**镜头提示词里一个角色外貌词都没有**——镜头卡只写 `medium shot, chen mo slams the bar down` 这类动作，长相全靠 IPA 和底模先验，而动漫底模的先验就是"标准帅脸"，0.5 权重压不住。两处修：新增 `_look_tokens()`，从角色九段式槽位取 `hair` / `clothing` 第一段当锚词、**插进提示词前段**（提示词吃 77 token，CLIP 超长直接截尾，追加到末尾等于没写）；动漫/绘画族的 IPA 权重从 0.5 提到 **0.72**（0.5 是在 RealVisXL 写实上对照调出来的，动漫底模下不够）。
   - 同轮试过、**已回退**的两条：①「`close-up` 且无 face 词 → 负面压 face」（对手部特写无效，还会误伤 `close-up, chen mo stares` 这类正常人物特写镜）；②「手/物件特写镜不吃人脸参考」（出成纯空车厢；连场景锚图也不吃则出成雨窗空镜，都丢了主体动作）。要真正出"手"，得给这类镜头单独喂**手部裁切参考**，属于后续工作。
13. **道具资产图从来没进过分镜**（"资产库的图到底用没用上"）：`shot_service` 里从头到尾只引用过 `props` 的**名字**，一张图都没读 —— 道具只靠 `_prop_tokens_for()` 往提示词里塞英文串。现在新增 `_prop_anchor()` + `_prop_main_crop()`：按「提示词命中的道具优先」挑一张资产图（`props_json` 第一个往往只是"场景里有的东西"，真正的主体写在提示词里），裁出中心主体方形，喂给 IPA 的**槽1**；场景图此时让位给提示词里的环境词。触发条件是**特写/近景镜**——因为画面中心就是那个物件，中景/全景仍保持「脸 + 场景」，空间关系更重要。
    - 同时把角色锚词从 `hair + clothing` 扩到 `hair + face + clothing`（陈默的「left eyebrow 上的疤」这类辨识细节终于进提示词了）。
    - 三个槽位的真实上限：SDXL 链式 IPA 目前只有两槽，单角色镜的槽0 被脸占死，所以「脸 + 场景 + 道具」三者不可能同时喂图；要三路并存，得再造一份三链模板。
14. **角色资产图上的文字说明永远是乱码**（"展龘戴对 / 十俊水柏苞伯"）：根因不是负面词不够，而是提示词里写着 `small handwritten annotation labels beside every element` —— 等于逼底模画它根本不会写的字。扩散模型的画内文字只能碰运气，中文必崩。**这一条没有任何提示词层面的解法**（删掉 `handwritten labels`、加 `no text` 并强化负面之后，伪字反而更多，因为 `design sheet + outfit pieces` 这套语汇和"带标注设定板"绑得太死）。
    - **改为程序拼版**：角色资产默认走 `compose` 通道——三次单视角出图（正面 / 侧面 / 背面），再用 PIL 拼成一张横版：左列脸特写、右侧三视图、底部信息栏。所有文字（角色名 · 国家形象、三视图标签、色块）由 `_cjk_font` 渲染**真字**，画面内一个字母都不要求模型画，乱码率归零。
    - 代价（用户已知情并拍板）：丢掉原设计板的服装分层、表情头、材质特写、随身道具，只剩「脸 + 三视图 + 信息栏」。
15. **程序拼版的"三视图"是假的**（本轮最花时间的坑）：compose 的侧/背用正面图做 img2img 续接，`denoise` 是唯一旋钮，而它同时控制"转身幅度"和"服装保持"——0.5 时三张图**一模一样**（完全不转身，标签写"侧面"其实是第二个正面，比乱码更露馅）；0.55→0.65 之间转身生效，但制服会漂成灰 T 恤、裤子发蓝、手里的方向盘变形。
    - **最终解**：Qwen-Image 不走 img2img，侧/背改成**独立采样**（`family not in ("qwen_image")` 才走续接分支）。Qwen 本身对 `side profile view` / `back view` 这类视角词服从度很高，服装一致性交给九段式槽位的文字描述，比硬调 denoise 稳。实测（`p6_portrait1_sheet_2038186559.png`）：侧面侧脸朝左、背面背对镜头，三张全程灰衬衫 + 黑裤零漂移，脸型一致。
    - 顺带把底栏加高到 128px，并补上「正面 / 侧面 / 背面」三个标签 —— 之前只有角色名，三张图没有对应说明。
16. **「三视图」不是我要的「设计板」**（用户第二次纠正，方向性返工）：compose 虽然解决了乱码，但把资产做成了「脸特写 + 正/侧/背」——服装分层、表情头、材质特写、随身道具全部消失。用户原话："从根本上回到了三视图+特写的原图上，这不是我想要的"。
    - **正解**：新增 `board` 通道（现在是 `auto` 的默认）。把设计板拆成 **5 次单主题出图**——三视图整图 / 服装平铺 / 8 表情 4×2 / 布料材质 / 随身物件——再用 `_compose_board_image()` 拼成一张 1480×1250 的横向设计板：左列服装·材质，中列三视图·面部特写，右列道具·配色，底部 8 格表情条。框线、中文标签、色卡、标题、国家形象全部由 PIL 渲染。
    - **为什么这次不会再有伪字**：提示词里彻底不提 `design sheet` / `annotation` / `blank panels`。每格只描述一件具体的事（"把衣服平铺在羊皮纸上" / "三张同一个人的脸" / "织物微距"），模型没有被诱导去"做一块设定板"，也就不会往里塞手写标注。
    - 两个实测坑：① 材质格写 `clothing material` 时 Qwen 会自动补一个穿这身衣服的人，最后出成皮靴特写 → 镜头必须钉死在布料本身；② **正向提示词里写 `no eyes` / `no person` 反而会把眼睛画出来**，扩散模型读不懂否定、只会强化那个名词，所有排除项只能放负面。
    - 版式可脱离出图单独重拼：`_rebuild_board.py <分图目录> <pid> <eid> [seed] [角色名]` 直接拿最新一组分图重打版，调间距不用再等 5 分钟。
17. **设计板上的三视图是三个不同的人**：三视图与面部特写各自独立出图，纯文生图每次采样都重新掷骰子 → 板上自相矛盾（实测 task 503：特写是圆脸少年，表情格是另一个人）。
    - 试过的两条死路：① Qwen img2img 锁脸转身 —— `denoise 0.55` 根本不转身、`0.45` 脸被磨成熟，与 SDXL 同病（转身与守脸共用一个旋钮）；② 单独出"面部特写"再和三视图拼 —— 两张脸必然不同。
    - **正解：三视图一次出图、程序等分裁切**。一张 1216×832 的画布上排三个人（左正面 / 中侧脸朝左 / 右背面），同一画布内的三个角度天然同脸、真转身、同服装；`_cut_turnaround()` 按三等分（两侧留 3% 余量防邻格串入）裁成 front / side / back 三格。面部特写直接从正面格裁，`_subject_bbox()` 按实际像素找主体再居中（人物不会精确落在格正中，固定比例裁会一半白底一半截耳朵）。
    - **道具格的伪字**：写 `corporate ID badge` 时模型一定往卡面上排小字。事后加负面压不住（`text/letters` 本来就在负面里），因为"工牌"这个语义自带文字 → 改在**正向**里把卡面描述成 `blank unprinted surface`，并补回 `soft cast shadow / material sheen` 保住画风。实测伪字归零且不再退化成扁平图标。
    - **表情格严格同脸（#148）**：表情格原来是第 5 次独立采样，必然与三视图不是同一张脸。用户要求「严格同脸，以面部特写为准；服装与三视图一致」→ 改成**以面部特写为 init 的 img2img**：把特写复制成 4 列×2 行 1216×832 的网格当初始图，`denoise 0.68` 只在该结构上改表情。脸型、眉线、发际线、领口衬衫全部继承，8 格之间也是同一张脸。denoise 实测：0.52 表情几乎不动（8 张一样的脸）、0.60 仍偏弱、0.68 起眉眼嘴才有明确区分，再往上开始脱离 init。
  - 服装一致性不再靠提示词描述：init 里就是三视图那件灰衬衫的领口，串味风险被结构本身消掉；`BOARD_OUTFIT_NEG` 那套只用于服装平铺格。
    - `_rebuild_board.py` 支持只有整图、没有裁好三格的情况：会先调 `_cut_turnaround` 现裁一份再拼。
18. **服装拆解格自己加件数**：outfit 提示词原本写死 `outer garment, inner shirt, trousers, belt, footwear` 这份清单，模型照着清单编——只穿一件短袖制服的角色，被补出深色外套 + 白衬衫、两条裤子、三双鞋。改法：① 删掉固定清单，衣物只由 `clothing` 槽位决定；② 正向点名 `exactly three items: one shirt, one pair of trousers, one pair of shoes`，新增独立负面 `BOARD_OUTFIT_NEG` 压 `duplicate / two shirts / extra shoes / two columns`（不能复用 `BOARD_OBJ_NEG`，那里面的 `shoes, boots, feet` 会把鞋压掉）。实测一衬衫一裤一鞋、零重复。
    - 单格验证工具：`_test_part.py <outfit|detail|props|heads> [seed]`，提示词与负面直接 import 生产代码，产物前缀 `p6_board_<part>` 可被 `_rebuild_board.py` 直接取用，改一格不用跑整板 5 次出图。
19. **首帧被画成"上下三格漫画分镜"（本轮的坑，查了三层才见底）**：竖屏首帧连续多个版本是上下三格、每格一个构图，Qwen 和 SDXL（animaginexl）**两个家族都中招**，所以一开始以为是底模问题。真实原因有三层，逐层修：
    - **诱因 1：风格词库无条件注入 fx**。`anime_2d` 风格包的 `fx` 里有 `speed lines on fast motion`，`_vocab_positive` 一直用默认三件套（`style/atmosphere/fx`），于是**零动作的转头特写**也被要求画速度线 —— 竖长画幅 + 速度线，模型直接理解成「漫画分镜页」。#105 早就写过"调用方应按镜头只传 style"，但那条收敛从没生效。现在 `_vocab_kinds()` 按镜头决定：只有真有动作镜或特效镜才给 `fx`。
    - **诱因 2：风格词重复注入**。判重只看「第一段整体子串」，词库给的是 `modern TV anime style`、模板写的是 `modern TV anime`，差一个 `style` 就判成"未注入"，整串又追加一遍（同一句里 `3-tone cel shading` 出现两次）。重复的风格词会把 Qwen 推向"角色设定卡 / 多格展示"。现在 `_vocab_already_in()` 按**词覆盖率**判断、`_append_vocab_unique()` 逐段去重。
    - **主因：坏图被当 init 反复继承**。`_qwen_frame` 原来无条件做"上一镜帧 → 本镜上一版"两级回退，首帧基本从不走纯文生图。第一版出成三格之后，后面每一版都拿上一版三格当 init（denoise 0.5）→ 构图被锁死，越修越像（实测 `p6_s5_first_00007/00008/00009` 三版几乎逐像素一致）。**改成首帧默认纯文生图**，只有 `params.keep_composition`（保持构图微调）或 `params.chain_from_prev`（承接上一镜）显式开启才用 init。同一提示词纯文生图一次就正常。
    - **定位手法**（可复用）：先把最终提示词落盘，再用 `_diag_prompt.py A|B|C|D|E` 在**同一尺寸 784×1344** 下逐个剥块做单变量对照——A 完整、B 去外形锚词、C 去风格词、D 只剩核心句、E 同步 `TextEncode.resolution`。结论是 A 也正常，于是嫌疑从提示词转到 init 链，才挖出主因。**教训**：`task.model_key` 一定要核，本轮前三次判断全错，就是因为没先看任务表——512~516 其实全落在 `img_animaginexl`，不是 Qwen。
20. **`overhead` 被当成 `head`**：分流判定里用 `"head" in blob` 判断"画面主体是人脸"，而 s1 提示词含 `overhead bulb`，把纯手部特写误判成人物镜。改按词边界匹配后仍被服装槽位里的 `shoulders` 命中，最终判定收紧为「单人 + 中景/近景/特写」两个硬条件 —— 因为首帧已改纯文生图，不再有"被脸锁 init 顶成大头照"的风险，而 SDXL 版实测更差（手部畸形、白衬衫跑装）。手部特写的构图偏差改由 `_qwen_frame` 里的紧构图补词处理。
21. **多人镜"站位不可控"（参考 T8 的 Qwen 多人控制方案整改）**：全景双人镜反复出成"米色底大头立绘 / 两个人偶 / 座椅状物体"。查下来是**四层原因叠在一起**，每层单独修都不够：
    - **中文名对不上英文 blocking**：`Shot.blocking` 写的是 `chen mo center right`、`passengers scattered`，角色表只有中文名，匹配永远失败，站位按出现顺序硬分配（乘客的动作词被安到陈默头上）。新增 `blocking_layout.learn_aliases()`：从**同项目单角色镜**的英文文本里反推每个角色的英文指代（`chen mo` 在 4 个单镜里出现 4 次，而 `modern tv` 这类风格词在多人镜里均衡出现 → 按"第一名领先第二名 2 倍"才认领，公共词整条丢弃）。
    - **深度图里根本没有人**：`build_depth_map()` 先做暗角合成（`Image.composite` 返回**新对象**），而 `ImageDraw` 还绑在旧图上，人物全画进了被丢弃的那张 —— hint 里只剩背景渐变，ControlNet 拿到"空场景"，模型只能靠 IPAdapter 画一张脸。修复后 hint 才真的有两个人体块。
    - **多人空间词被 77 token 截掉**：`2 people in one frame / chen mo frame right ...` 明明拼进了提示词，落到 ComfyUI 的 `node2` 上却没有——因为追加在末尾，长提示词直接截尾。改为**插在第一段画风之后**，并把碎片式逗号堆叠改成**一句连贯英文**（`two people in the scene: chen mo in dark grey uniform shirt stands frame right closer to camera, ...`）。
    - **两路 IPAdapter 在内耗**：SDXL 双路 IPA（PLUS 0.396 + FACEID 0.9/end 0.65）把"脸占满画面"的版式搬两遍，全景里人只有画面高度 1/4，脸却要抢结构。**改成多人镜默认走 Qwen 文生图**（依据不是猜测：SDXL + 站位 depth 连跑 9 版 `00007`~`00015` 全崩；换 Qwen 后 `00017`/`00001` 一次出对——车厢纵深、司机右前近机位、乘客左后），`frame_engine=sdxl` 仍可手动切回带锁脸的通道。
    - **验证手法**：`backend/_probe_multi.py` 绕过整条组装链，用一句手写提示词直接跑单次 Qwen T2I，把"提示词污染"和"底模能力"分开——这一步才确认问题在组装而不是模型。
22. **场景图不能同时当 IPA 参考和结构来源**：试过"槽1 给场景锚图"来补环境，结果场景图的版式跟 depth hint 抢构图，人变成"座椅状物体"。改成**把场景主视图压成灰阶直接合成进 depth hint**（`build_depth_map(bg_image=...)`：场景只保留"哪里远哪里近"，细节全糊掉再叠人物块），结构只剩一个来源。

23. **场景/道具设计图的伪字根因在提示词，不在负面词**：`SCENE_DESIGN_SPEC` / `PROP_DESIGN_SPEC` 里写着 `handwritten annotation labels + dimension lines + color swatches`，等于命令底模在画面上排中文标注。事后往负面里加 `text/letters` 没用——正面写着要标注，负面写着不要标注，模型只会给你一屏伪字。**正解是把"版面"整个从模型手里拿走**：模型只按格画单主题画面（建立镜头 / 反向机位 / 顶视平面 / 材质微距），框线、标签、信息栏、色卡全部由 `design_board.py` 用 PIL 画。实测场景 4 格 + 道具 3 格全部零伪字。
    - **平面图必须脱掉画风锁**：`plan` 格套上 `anime_2d` / 3D 词库会变成"插画版俯视图"，家具比例全丢；改用中性制图语言（`thin clean pencil line drawing / orthographic top view / no perspective`）才出得来干净线稿。
    - **材质格不写"填满画面"就还是中景**：只说 `close-up detail of the space` 时模型给的是"换个机位的中景"，看不到材质。必须写 `extreme close-up / the detail fills the entire frame / macro lens / no wide view`，并且**只取第一个元素**做主体——把 `seats, handrails, mirror, ticket` 四件并列丢进去，模型会画回一排座椅。
24. **道具三视格：切格会切掉内容，只能整图贴**：一开始把一张 1216×832 的"正/侧/顶"横排图按三等分切开再并排贴，想靠同一张画布保证形状一致。但模型并不严格在三分线上排布，实测第一格只剩笔的中段。**改成整张图 contain 进框、不切**，标签交给程序写；同时把提示词从 `front view, then side view, then top view`（模型会摆三支一模一样的笔）改成"左边看到什么、中间看到什么、右边看到什么 + 不要三个一样"，视角才真的换。
25. **扁平纸面道具：伪字只能靠"不给素材"解决**：名单/车票这类道具，`details` 槽位里写着 `white paper with handwritten names, red pen ink`，注入到提示词后模型必然画满页伪英文名（三版都压不住）。最终做法是**这一格不注入 details**，正向改成"大面积留白 + 一个红圈 + 两道红下划线，不要成行文字"，宁可像一张还没填写的名单；姓名是叙事层的事，要露真字走资产卡的「📝 改字」局部重绘。
    - **色卡不能只做"区域平均"**：主体是黑色小物件、画面大面积米白背景时（圆珠笔、名单纸），五个区域全取到背景色，色卡变成一片米色。改成**直方图取色 + 剔除四角背景色 + 相邻色差 ≥ 40**，并且**最后一格固定留给画面底色**，这样"白纸 + 红笔"的板才会给出红系 + 纸白，而不是五块红。
    - **拼版接缝**：模型给的摄影棚底常是纯白，contain 进米色板就出现一块更白的"贴片"，看着像贴错图。`_norm_bg()` 只在**四角同色且平均亮度 > 205** 时把近似白的像素替换成板底色（实景图四角不同色，原样不动）。
    - **分格原图不要留在 `assets/` 顶层**：它们叫 `p6_prop_board_hero_*` 时所有道具同名，只能靠 ComfyUI 自增后缀区分，人工和脚本都会误当"第 N 版资产图"。现在统一落 `assets/_parts/`，文件名带实体 id（`p6_prop4_board_hero_*`）。

26. **版面必须是中文，但槽位值是英文——要两份**：槽位（`space` / `material` / `details` / `purpose`）存的是英文，那是喂底模用的，不能改；可设计板是给人看的，信息栏写 `plastic body with metal ferrule and ink cartridge` 等于排版失败。做法是拼版前跑一次 `cn_gloss()`：已是中文直接通过，否则批量问本地 LLM 翻一份**只给渲染用**的中文，提示词那份原样不动。缓存落 `data/cache/cn_gloss.json`，同一份槽位重跑不重复翻；翻译失败一律退回原文（宁可中英混排，也不能因为翻译挂掉整张板）。
    - **枚举槽位不要送去翻译**：`category` 的 `core / bond / ambient` 有专门中文表，交给 LLM 只会得到"核心 / 纽带 / 氛围"，信息栏读起来像残句。这类键在 `cn_gloss` 里直接跳过。
    - **译文的标点要在提示词里点名**：只说"不加句号"时模型会把多个要点也合并成"哑光质感近盖刻首字母有磨损痕"这种粘连串；补一条"多条之间用中文逗号或顿号分开"才正常。
    - **牌面文字不再交给模型**：车票/牌匾/名单上的字以前塞进 hero 提示词让底模写，必然伪字。现在 `_text_strip()` 在板子底部程序渲染一张中文样张（含"生成时按此样张贴到票面 / 牌面"说明），模型那边改成 `blank and unprinted`，一个字都不写。板子按需加高 130px。
    - **加高不能 `crop`**：`board.crop((0, 0, W, H + 130))` 超出原图范围会填黑，样张条直接变一块黑底。必须新建画布再 paste。
    - **纸纹格连"handwriting"这个词都不能留**：写 `loose unreadable handwriting strokes` 时模型排了一屏**中文伪字**（"拿手哥是…"），比英文伪字更刺眼。改成"纤维纹理 + 墨渗 + 不要任何字形"才干净。
27. **`_scene_main_crop()` 已删（按固定坐标裁新版设计板必错）**：它按 x 6%~80%、y 1%~48% 从旧版场景设计图上裁主视图，而新版场景板的主图是 `24,112,900,506` 通栏，固定比例裁出来是拼缝和标签条。现在拼版时**另外落一张主视角纯净单图**（meta `plain_view/scene_main/from_board`，不带 `design_sheet`），`_scene_anchor` 的第 3 级回退直接命中它；只有旧版设计图、没有 plain 单图时**放弃回退**（打一行日志），让首帧走纯文生图，比喂一张裁歪的拼版图安全。
28. **手部特写不要注入五官锚词**：`_look_tokens()` 一律把 `hair / face / clothing` 三段塞进提示词，本意是治"分镜里的陈默和资产不是一个人"。但 s1 是「手握圆珠笔特写」，画面里根本不该有脸——塞进 `messy black short cut, pale skin` 之后 Qwen 直接画成「半身举笔的少年」，脸还和资产对不上，等于把"不同脸"这个毛病又制造了一遍。现在先看镜头提示词：含 `hand` / `key object` 且不含 `face / eyes / expression / portrait` 时**只注入 clothing**（手和袖口颜色仍与资产一致）。实测同一镜重跑：画面回到纯手部特写 + 笔 + 灰衬衫，右边只露一点发梢，不再冒出陌生正脸。
29. **数据库被旧版本覆盖 / 项目目录被移进回收站（2026-12-07 现场）**：某次外部清理把 `data/projects/6` 整个（333 个文件）移进回收站，同时 `drama_studio.sqlite3` 变成一份 11-29 的旧库（`projects` 表 0 行、tasks 最大 id 427）。后端照常启动、所有接口 200，只有 `/api/projects` 返回 `[]`、资产页全空——磁盘上角色/场景/道具图其实都还在。**恢复路径**：① 回收站的 `$R*` 文件按 `System.Recycle.DeletedFrom` 属性还原到原路径（本次 439 个文件零失败）；② 库用同一时期最完整的一份备份覆盖（`pre_prop_rename`，含 4 角色 / 1 场景 / 5 道具 / 3 集 / 16 镜 / 34 资产图）；③ 补回只存在内存态或后期才写的字段：`characters.face_lock_path`（不补回，分镜锁脸会退化成随机脸）、`scenes.anchor_path`、以及后来才生成的成品图登记（`asset_images`）。**防复发**：`db.snapshot_and_selfcheck()` 在每次启动时落一份 `data/backups/db_*.sqlite3`（保留 6 份，半小时内同尺寸不重复落盘），并在「projects 表为空但 `data/projects/` 还有项目目录」时打 `[startup][ERROR]` 日志——这类事故以前是完全静默的。
30. **"特写"靠加形容词压不出来，只能删掉画全身的理由**：s1 是「笔尖压纸·特写」，实测三版——① 句尾追加 `extreme close-up …` → 完全无效，还是坐姿全身；② 把紧构图句插到风格词之后（更靠前）→ 仍是全身，还多画了一支巨型钢笔；③ 把 `male, messy black short cut, … black trousers, non-slip driving shoes, bus interior with seats, rearview mirror` 这些**人物/环境大词整串删掉**，只留"手 + 笔 + 纸 + 布光" → 一次就对。**顺带**：下装也必须一起删（留了 `black trousers, driving shoes`，模型为了把裤子和鞋画出来，老老实实又画了个蹲着的全身）。负面里再压 `head/face/portrait` 也没用——那一版更崩（人坐在地上、平板悬胸前、屏幕糊满伪字），物件特写的天花板就是"上半身 + 手占画面下半部"。
31. **两张参考脸同时进 Qwen 会串脸**：s11（刀抵喉·双人特写）传了两张脸锁图，出来是"两个一模一样的黑发少年"，白发的神秘人整个消失。多人镜不要传参考；同时镜头卡也要跟画面一致——把 `characters_json` 里出场但画面中不该有正脸的人去掉（s11 改成"只有陈默 + 持刀的手"），锚词才不会替模型把第二个人补回来。
32. **画面里的屏幕/纸面必然被塞满伪字，只能在负面里压**：陈默手里永远有平板，`blank system list` 明明写着 blank，模型照样排一屏绿色伪英文。首帧负面统一追加 `text, letters, words, numbers, subtitles, ui labels, watermark, gibberish writing, logo` 之后，屏幕只剩红圈和色块——可读字符基本消失（纸面道具仍可能残留细密小字，属当前底模的上限）。

33. **拆解在 0.95 处崩 `TypeError: sequence item 3: expected str instance, list found`**：本地 LLM 把镜头的 `sfx` 返回成数组。这类"字段形态不听话"不能只补一个字段——现在 `_as_text()` 递归归一（list 取 join、dict 取 values），`_s()` 覆盖全部字段，`duration` 同时吃 `3` / `"3s"` / `"3秒"`。
34. **同一角色被拆成两个名字 / LLM 臆造没人用的场景**：一次拆解里「乘客」和「隐形乘客」并行出现，另一个场景「末班 47 路公交」在 27 镜中零引用。前者走 `_merge_character_aliases()`（短名是长名后缀 + 长度差 ≤4 + 出现 ≥2 次 + 库内已有名加权），后者走 `_finalize_scenes()` 直接丢弃并记 `skipped_scenes` —— 资产库不该为幽灵实体付一次出图时间。
35. **候选槽位带剧情态，设计图就画成"演戏中"**：`expression` 写成 "eyes wide with terror"、`pose` 写成 "fingers white from gripping"、`accessories` 写成 "paper in hand"、患者 `face` 写成 "no visible mouth features"。这些是分镜层的信息，进了设计板就把三视图和特写污染成定格剧照。重写 `_PREFILL_RULES`（角色三槽只许中性常态、道具禁止可读文字），并加 `sanitize_asset_slots()` 在代码侧兜底——**不指望提示词比 LLM 更听话**。
36. **三视图画成 12 岁少年 / 头部格硬编码"窄长眼中年男" / 口袋格硬编码工牌**：三视图格原来没注入 identity，只剩"黑短发深色衬衫"；heads 格写死了 `mature adult man, narrow sharp eyes`，与圆脸大眼的角色 init 打架；props 格写死"公交司机工牌+钥匙+笔+纸票"，换个角色也照画。现在三视图补 `identity` + "SAME adult person / adult body proportions"、负面追加 child/teenager/chibi/bobblehead/huge eyes/doll eyes，heads 只保留性别与年龄带，props 按 `accessories` 派生 + 通用小物兜底。
37. **道具板每格配一只手 + 屏幕写 `[-3306`**：subject 原文里带 `held in a trembling grip by a pale hand`，模型就老实画三只手。`sanitize_asset_slots` 的 prop 分支新增 `hand_re`（held / holding / gripped / in hand）与 `scr_re`（digit / readout / countdown / 数显 / 读数 / 倒计时）两类整句丢弃，并补 `the display panel is dark and unlit, no digits, no numbers, no readout`；注入短语做**幂等剥离后重加**，连跑两遍输出逐字一致。
38. **角色板色卡四块几乎同色、没有 HEX**：旧实现取"服装区平均色 ±40 明度"。改为复用场景/道具板的 `design_board._palette()` 直方图取 5 色写 HEX。改完第一版 5 个色号挤成一行（`#C49464#1C2C4G…`），把块宽与字号一起收紧（`_cw=62`、HEX 字号 12）才排开。
39. **脸锁只在字段为空时写一次（隐蔽且致命）**：角色重画成成年版之后，`face_lock_path` 仍指向第一版"少年脸"，首帧参考白改，肉眼只看得出"分镜又不像了"。改为按文件名前缀 `_portrait{id}_face_` 判定"这是本角色自动生成的脸"则随板刷新，用户手动钉死的其它文件保留，日志分别打印"自动脸锁/保留手动脸锁"。
40. **8 个表情是 8 张一样的平静脸**：`EXPR_DENOISE=0.68` 在 Qwen（cfg=1 蒸馏）上几乎不生效——提示词被忽略、只剩 init 结构。提到 **0.82** 后皱眉、惊讶张口、愤怒咬紧、悲伤垂眼、思考侧目、疲惫才真的分开，代价是发型轮廓会小幅漂移。
41. **首帧"完全不是一个脸"的真根因：每个槽位只取了第一个逗号前的那一小段**。`_char_bits()` 里 `str(slots.get(key)).split(",")[0]`，于是 face 只剩 `round youthful face`、hair 只剩 `black hair`——模型不是不肯听话，是**从来没收到长相信息**，只能按底模先验画"通用帅哥"。改为取前 3 段、最多 12 词；脸参考提示语补 "take ONLY the identity from the reference, ignore its background, its framing and its crop"；负面补 `gibberish letters, printed words, typography, logo, badge text, signage`。改完清空整集首帧重跑，27/27 一次通过。
    - **教训**：遇到"参考图没生效"先查**提示词里到底有没有外貌词**，再怀疑权重和参考图。这次权重从 0.5 调到 0.72、换了三份参考图裁法都没用，改一行字符串拼接就好了。

42. **8G 显存上 H3 视频"跑不完"，以及卡住之后根本停不下来**（两个独立问题叠在一起）：
    - **像素预算过高**：H3 按训练分辨率把长边放到 1344（约 1MP），8G 卡上 32B 文本编码器 + int8 主模型持续换页，一条 3 秒镜头跑了 **70 分钟仍停在"采样 2/4"**。新增 `models.h3_long_side`（默认 **960**，约 0.5MP）后同一条镜头 **2 分 02 秒**出片（544×960 / 24fps / 73 帧 / 带音轨）。**8G 上 H3 的瓶颈是像素预算，不是步数**（turbo 本来只有 4 步），要提速先降分辨率。
    - **看门狗有盲区**：`_stall_exceeded()` 只在 `ws_alive=True` 时判卡死，理由是"ws 断了靠轮询失败兜底"——可 ComfyUI 进程活着，轮询一直是 200、永不失败，于是 ws 一掉线任务就无限等，`/interrupt` 也不生效。现在按"有没有过事件"分层：收到过进度后停满 `models.video_stall_minutes`（默认 45）就判卡死并主动中断；一条事件都没收到过则改用 `max(120, stall×3)` 分钟的墙钟上限，避免老版本 ComfyUI 无 ws 时误杀健康任务。

43. **成片导出被 0 字节的转场文件整条炸掉**：报错是 `ffmpeg 拼接失败 … transition_fade_*.mp4: moov atom not found`，看着像拼接环节的锅，实际发生在生成环节——`_make_fade_seg()` 把 A 的末帧和 B 的首帧直接 `concat`，**没统一尺寸**（A 是 480×832 旧档、B 是 544×960 项目画幅），ffmpeg 报 "Input link parameters do not match" 却已经把输出文件建出来了，于是留下一个 0 字节 mp4；而幂等判断只写了 `if out.exists(): return out`，把这个坏文件当"已生成"反复复用。三处修法：转场两路 `scale+pad` 到同一画布、转场幂等改成"存在且 >1KB 否则删了重做"、拼接前对每一段做空文件体检（坏段剔除并记录）。修完同一集成片 **83.9 秒**导出完成（544×960 / 24fps / 17.8MB / 4 条字幕 / 2 处淡出转场）。

### 当前设计板成品（1480×1250，全部文字程序渲染）

![角色设计板](docs/screenshots/79_character_board_8expressions.png)

左列服装拆解 + 材质微距，中列三视图（正/侧/背，同画布一次出图）+ 面部特写（从正面格裁，同源锁脸），右列随身道具 + 配色色卡，底部 **8 格表情条**（平静 / 微笑 / 皱眉 / 惊讶 / 愤怒 / 悲伤 / 思考 / 疲惫）——表情格以这张面部特写为 init 走 img2img，所以版面上的三视图、特写、8 个表情是**同一张脸，服装也一致**。画面内零伪字——所有中文标签、框线、色块由 PIL 画，模型只负责画画。

全项目资产（4 个角色 / 1 个场景 / 5 个道具）都走这一套版式，配角同样是完整设计板，不是"一张立绘凑数"——下面这张是配角「乘客」：

![配角角色设计板](docs/screenshots/83_character_board_passenger.png)

分镜首帧会用角色板裁出的**面部特写**当参考图（不是抓整张板），所以镜头里的人和资产板上是同一张脸：

![分镜首帧与资产同脸](docs/screenshots/84_s3_two_shot_with_asset_face.png)

项目 7「冒烟测试-末班地铁」是从零跑通的对照组：新建项目 → 大纲 → 剧本 → 拆 27 镜 → 8 个资产 → 27 张首帧，一套标准走到底，两个角色板的 8 表情、五色 HEX 色卡、中文信息栏都是同一版程序拼版出来的。

![冒烟测试主角角色板](docs/screenshots/85_character_board_linmo.png)

![冒烟测试配角角色板](docs/screenshots/86_character_board_passenger.png)

首帧的锁脸效果——单人中近景按「面部特写」的骨相出，双人镜仍是同一个人的脸（背景角色只保服装与环境，脸不喂参考，避免两张脸互相污染）：

![首帧锁脸-单人](docs/screenshots/90_shot_first_face_locked.png)

![首帧锁脸-双人镜](docs/screenshots/91_shot_two_shot_locked.png)

### 端到端一遍：项目 7 的成片（27 镜 / 1 分 24 秒）

从空项目跑到成片，环节顺序就是 UI 里的按钮顺序。成片是 544×960 / 24fps，27 个 H3 音视频镜头 + 2 处黑场淡出转场，字幕由 SRT 烧入、配音走 edge-tts（零显存）：

![成片-雨夜车厢](docs/screenshots/92_final_ep4_shot_rain.png)

![成片-字幕烧入](docs/screenshots/93_final_ep4_subtitle.png)

字幕是程序渲染的真中文（白字黑边、按画幅自适应字号与底距），不是让模型在画面里写字：

![成片-驾驶室](docs/screenshots/94_final_ep4_shot_mid.png)

![成片-尾段](docs/screenshots/95_final_ep4_shot_end.png)

### 场景 / 道具设计板（同一套分工：模型画格，程序写版面）

场景板 1480×1180：主视角建立镜头 + 第二视角（反向机位）+ 平面布局（顶视线稿）+ 材质与光影，左下信息栏（空间 / 时代 / 要素 / 光线 / 氛围），底部五档配色色卡。同时会另存一张**主视角纯净单图**（无框线无文字），给分镜当环境参考——整张板带 `design_sheet` 标记，分镜会主动跳过。

**版面上的每个字都是中文、都由 PIL 写**：槽位值本身是英文（`bus interior with seats, rearview mirror, and windows`），它必须保持英文喂底模，所以拼版前会另翻一份中文只用于渲染（`cn_gloss()`，带落盘缓存，失败退回原文）。画面里模型一个字都不写。

![场景设计板](docs/screenshots/80_scene_design_board.png)

立体道具板 1480×1200：主视角 + 正/侧/顶多视角 + 材质与纹样，信息栏含类别 / 材质 / 年代 / 细节 / 用途 / 互动。带牌面文字的道具（车票、牌匾）会在底部多一条 **中文文字样张**（板子自动加高 130px），生成时照着贴——模型侧改成"表面空白无字"，避免它自由发挥写出一屏伪字。

![道具设计板](docs/screenshots/81_prop_design_board.png)

扁平纸面道具（名单 / 车票 / 照片，由 `is_flat_prop` 判定）换一套格：俯视平铺 + 正面/背面 + 纸纹与墨迹。纸面刻意留白、只给一个红圈和两道红下划线，纸上不出现任何可读文字——连"handwriting"这个词都从提示词里删掉了，因为一写它模型就排中文伪字。

![扁平道具设计板](docs/screenshots/82_prop_flat_board.png)

## 一次换题材的验收：电影写实 + 玄幻仙侠

前几轮冒烟都是都市悬疑、夜雨公交车这种「现代 + 悬疑」题材。这一轮故意换到完全不搭的赛道：风格锁选**电影写实**（`cinematic_film`）、题材选**玄幻仙侠**（`xuanhuan_xianxia`）、画幅 9:16，创意是「守灯人林九在九幽长明灯前守住最后一缕阳气，与夺灯的女修沈离对峙」。

目的不是加功能，是看程序换个题材会不会自己塌。结论：主链路一次跑通，但沿途绊了 **16 个 bug**，其中 5 个只在「资产比提示词晚出现」这个时序上才暴露 —— 属于换任何题材都会踩、只是都市题材那几轮被光鲜的构图盖住的类型。

| 环节 | 实测 |
|---|---|
| 大纲 → 剧本 | 1 集 / 1176 字（模型自己拆出 9 个同地点场号，`parse_script` 的连场合并把它们收回 1 个地点） |
| 拆解 | 8 段镜头表 → **31 镜 / 121s**，候选：4 角色 + 1 场景 + 2 道具（凡油灯 / 长剑） |
| 资产设计板 | 7 张：角色板 20–25 分钟/张（4 格 + 合成），场景板与道具板 5–8 分钟/张 |
| 首帧 | 31/31，写实 9:16 单镜约 5 分钟（2 候选 + 多人镜单人合成） |
| 首帧质检 | 第一轮 VL 质检 16 镜 fail（`identity 7 / content 5 / props 4 / size 4 / style 4 / people 1`）；修完重出后 **pass 13 / fail 18 / error 0**（8 条 error 全部补检成功，补出来的多数判 fail） |
| 稳定性 | 本机在批量出帧期间蓝屏 5 次，队列每次都能把批次捡回来续跑；蓝屏顺带打坏了 ollama 的 CUDA 后端，质检因此改成「GPU 报 kernel 错就整进程降 CPU」 |

修掉的 16 条里，最值得记住的是这一条：**资产比提示词晚出现**。拆解阶段就组装并落库了 31 镜的提示词，而角色/道具/场景三张表是拆解之后才被确认入库的 —— 于是整集提示词里没有服装、没有道具外观、没有场景短句，只有动作 + 肤色 + 画风。人靠 IPAdapter 认脸，衣服靠模型自由发挥，这才出现「上衣要灰、画面是黑长袍」「要长剑、画面没剑」。修法不是补一句提示词，而是把「资产入库」和「提示词重算」绑成一步（`confirm-candidates` 结尾自动重建全项目剧集提示词）。

修完之后同一条 S1 的提示词：

```
修前: cinematic film still, extreme wide shot, standing, Lin Jiu stands on the left, he reacts…,
      light warm skin tone, key object centered, sharp detail, night, cool blue key light…
修后: cinematic film still, 35mm film photography, natural skin texture, extreme wide shot,
      subject small in frame, environment fills most of the picture, …, male,
      tattered grey linen shirt - ripped black trousers - worn leather sandals, light warm skin tone,
      …, ancient stone courtyard with broken monument and oil lamp stand, night, cool blue key light…
```

**质检这件事要诚实说**：补检把 error 清零之后，18 条 fail 里有相当一部分是 2b 视觉模型的判据误判——它把写实夜景的柔和边缘读成「3D 渲染」，把油灯特写读成「像海报、占身高 50%」。这些不是画面缺陷，是判据在小模型上过粗。逐条列在文档第二节，没有为了让报表好看去放宽判据。

逐条的根因、修法与实测数字在 [docs/smoke_p15_realistic_xianxia.md](docs/smoke_p15_realistic_xianxia.md)，31 镜总览见下（每格带镜号 / 景别 / 时长）：

![写实玄幻 31 镜首帧总览](docs/screenshots/339_p15_frames_31.png)

资产库（4 角色 / 1 场景 / 2 道具，全部设计板 + 中文信息栏）：

![写实玄幻资产库](docs/screenshots/340_ui_p15_assets.png)

后台配置（模型档位 / LoRA 与加速 / 服务与路径 / 音色源，全部本地文件，不联网）：

![后台配置](docs/screenshots/341_ui_p15_config.png)

## 许可与声明

- 代码随取随用；**模型权重不在本仓库**，请遵循各底模（SDXL / Flux / Wan / Qwen / MiniMax）自身的许可协议。
- edge-tts 音色为微软免费接口，纯本地调用无密钥；商用前请自行确认合规边界。
- 角色底模用的是 **MakeHuman hm08 basemesh（CC0）**，见 `backend/data/sources/makehuman_base.obj` 文件头的许可声明。

## License

本项目基于 [MIT License](LICENSE) 开源。

逐版本的开发日志（含每次事故的根因、试错与实测数据）已从本文件迁到 [CHANGELOG.md](CHANGELOG.md)，README 只留当前能力与用法。
