# P17 冒烟：3D 国风动画风全链路（#320，2026-12-19）

**目的**：换一个与 P16（写实电影）完全不同的风格族，从头新建项目跑全链路，检验
「风格锁 / 资产出图 / 首帧 / 质检 / 视频 / 配音 / 成片」在 3D 国风上的表现，顺手把抓到的 bug 修掉。

---

## 1. 建项目

| 项 | 值 |
|---|---|
| 项目 | **P17「冒烟P17-3D国风-灯市奇谭」**（`project_id=17`） |
| 风格锁 | `guofeng_3d`（3D 国风动画） |
| 题材 | `xuanhuan_xianxia`（玄幻仙侠） |
| 画幅 | 16:9 |
| 颜值层 | `lifelike=0` → `beauty_effective=glow` |
| 剧集 | `eid=3`「命火点灯·上元夜」（idx1）、`eid=4`（idx2，未用） |

一句话创意：`3D 国风动画风格全链路冒烟：上元灯市、守灯人与少女，夜戏为主`。

## 2. 剧本

大纲任务 `1881` 出的分集偏血腥（灯吞妖骨、人祭灯魂），剧本由助手改写成 862 字、**4 场**：

1. 上元灯市长街
2. 灯架下·青铜灯旁
3. 青铜灯·灯芯特写
4. 长街尽头·城楼前

其中一处刻意贴合「纸类道具正反面」偏好：红纸剪纸**正面写上元二字、背面空白**，
读字时单独出正面特写镜。

落地方式：`PUT /api/episodes/3` 直接写正文，改名「命火点灯·上元夜」。

## 3. 拆解

`POST /api/episodes/3/breakdown`（task `1882`）→ **18 镜**，4 场分别 4/4/4/6。

候选实体：角色 阿昭 / 小满；场景 4 个；道具 青铜灯 / 纱灯 / 小兔子灯 / 红纸剪纸。

## 4. 候选确认（这一步抓到两个真 bug）

`POST /api/projects/17/confirm-candidates` 首次 60 秒客户端超时，服务端仍在跑；重试返回
`skipped_dup` + `slots_missing`。两条根因都是真的：

1. **CPU 模式批 6 个槽位补全 + 90 秒超时** → 本机纯 CPU 推理（`ollama_num_gpu: "0"`）整批必然超时，整批丢弃。
   修：CPU 模式批 **3**、超时 **240 秒**。
2. **同名行已存在时按 `base_prompt` 判空** → 占位行走名字兜底后 `base_prompt` 永不为空，补到的槽位被当"重复"丢掉。
   修：新增 `_row_slots_empty(row)`（解析 `prompt_json` 真判空），替换三处判断。

附带两处改进：

- `script_service.rebuild_slots` 补全后按 keymap 拼 90 字摘要回写 `description`，资产卡不再永远显示「需补全槽位」；
- 新实体槽位仍为空时自动入队 `rebuild_slots`，且**本轮不派出图任务**（不出废图、不烧 GPU）。

## 5. 资产出图（10 实体 / 20 张）

| 实体 | 形式 | 产物 |
|---|---|---|
| char 37 阿昭 | 21:9 三视图 + 胸像 | `p17_portrait37_sheet_773664477.png`（2.29 MB）+ `_face_` |
| char 38 小满 | 21:9 三视图 + 胸像 | `p17_portrait38_sheet_1459870415.png`（1.89 MB） |
| scene 2–5 | 设计板（主视图 / 多角度 / 材质光影 / 平面布局 / 信息栏） | `p17_scene{2..5}_board_*.png` |
| prop 3–6 | 设计板（正面 / 背面 / 细节 / 色卡） | `p17_prop{3..6}_board_*.png` |

肉眼验收（照实记）：

- 阿昭板四格（面部特写 / 正面 / 侧面 / 背面）比例基本一致，可用。
- 小满板：**侧面脸与正面不是同一人**（鼻额比例变了），**三视鞋子不一致**（正面白平底 / 侧面黄球鞋 / 背面米色）。
- 场景 2「上元灯市长街」：主视出现**现代沥青路面 + 白色虚线**；「材质与光影」格画成**沙发坐垫**；平面布局格过淡。
- 道具 3「青铜灯」：出成带灯泡的现代黄铜灯，信息栏「年代」写「现代都市」。
- 槽位遗留：小兔子灯被反推成 `plush rabbit lamp … bedside table`；红纸剪纸写成 `white cut-out patterns`；场景 3/4 退化成道具特写式提示词。

对应修复见第 8 节（第 3/4 条）。

## 6. 首帧与质检

`GET /episodes/3/preflight` → `ok:true`；warnings：「已从站位文案回填 2 镜角色名单」「已从角色圣经回填 13 镜外观锚词」；
`looks_filled=13`，`characters=[小满, 阿昭]`。

`POST /episodes/3/batch-frames`（`{chain:true,candidates:1}`）→ task **1904**（含批次末尾统一 VL 补检）。

- s1 单人/双人全景：**约 13 分钟**（多人合成 4 参考图是最重的一步）。
- s1 首帧 QC：`fail`，score 64 —— 两条 problem：
  1. `props` 缺青铜灯、纱灯（全景背景小物，2b 认不出）；
  2. `style` 画面是**写实**，与 3D 国风风格锁不一致。
- s2 首帧 QC：`fail` —— 除道具/动作外，判「画面是手绘插画」，同样风格漂移。

→ 修 QC 软判 + 风格锁双保险（第 7/8 条），重启后端，批次从 s4 续跑，s1–s3 待定点重出。

### 6.1 18 镜首帧结果（重启后端、QC 单问复核生效后）

批次 1904 中途重启后端 → 任务自动续跑（1905，从 s9 起 10 镜），18 镜全部出图：

| 判定 | 镜号 | 说明 |
|---|---|---|
| pass | s8 / s9 / s10 / s12 | 100 分。**s8–s10 是修完风格锁与复核探针之后出的**，画风判 3D 通过，说明修复有效 |
| fail（真缺陷） | s5 / s11 | 前景巨型糊手 + 两个同款小满（s5）；s11 空镜却有人 + 巨手 |
| fail（空镜带人） | s16 / s17 / s18 | 镜卡 `characters_json=[]`（更鼓特写 / 摇长街 / 俯瞰长街），画面却长出一个人 |
| fail（角色/道具） | s1 / s2 / s4 / s6 / s7 | s1/s2 是修复前的历史图（写实、手绘插画）；s6 上衣要黄画成白袍；s4/s7 动作与镜卡不符 |

**空镜带人的根因**（本轮新发现，已修代码、未重出图）：场景 5「长街尽头·城楼前」的
**主视图自带一个比例参照小人**（`p17_scene5_main_*.png` 街心站着一个背影），空镜首帧以它
当 `init=场景弱锚 denoise 0.93` 重绘，模型把那个小人放大成主角。修法写进
`design_board.scene_part_prompt`：主视图/第二角度前置写死
`an empty unpopulated location, absolutely nobody in the frame` +
`no people, no human figure, no silhouette, no standing crowd`，从底图上断掉人形先验。

**QC 单问复核实测**（`Q1B_PEOPLE` / `Q1B_STYLE`，本轮新增）：s5 这类多人 3D 画面，旧的
三合一提问会读成「0 人 / 手绘插画」；改成数人、判画风各问一句后，s8/s9/s10/s12 全部判
pass 且分数 100，画风不再误报手绘。

### 6.2 配音（TTS）

阿昭 → `zh-CN-YunxiNeural`、小满 → `zh-CN-XiaoyiNeural`、旁白 → `zh-CN-YunyangNeural`（新建项目时自动锁）。
`POST /episodes/3/tts` → task **1907**：**4 条台词全部出声**（s4 小满、s7 阿昭、s14 小满+阿昭）。

### 6.3 视频 / 成片 / 导出

| 环节 | 接口 | 结果 |
|---|---|---|
| 视频（含尾帧） | `POST /episodes/3/batch-videos`（task 1908） | 8GB 单条约 **13 分钟**（H3 Turbo 4 步，长边 960）；本轮出口 4 镜（s1–s4），其余续跑中 |
| 成片 | `POST /episodes/3/export-final`（task 1909） | `final_ep3.mp4` **86.7s**（14 镜无视频 → 静图运镜兜底）＋ `final_ep3_mix.mp4`（带轨混音） |
| 剪辑工程版 | `POST /episodes/3/edl/render`（task 1914） | `final_ep3_edit.mp4` 86.7s，逐镜 seg001–seg018 |
| 字幕 | `POST /episodes/3/align-srt`（task 1910） | `final_ep3_asr.srt` 6 行；TTS 侧的 `final_ep3.srt` / `final_ep3_edit.srt` 同时存在 |
| FCPXML | `POST /episodes/3/export-fcpxml`（task 1912） | `export/ep3.fcpxml` |
| 剪映草稿 | `POST /episodes/3/export-jianying`（task 1911） | `export/jianying_ep3/draft_content.json` |
| BGM 自动选曲 | `POST /episodes/3/bgm/pick` | 从 249 条里挑中 `Cinematic Piano`（119 BPM，按小节对齐到 4s 后总长被成片拉长） |
| 4 轨分轨 | `POST /episodes/3/tracks/export` | 台词 / BGM / 音效 / 环境音各一条 + `track_report.json`、`tracks_shots/` 按镜切片 |

实测发现的两个链路口径问题（未改代码，登记如下）：

1. **剪辑页 EDL 不会跟着视频自动重建。** 视频只出了 1 镜时建的 EDL 是「1 段 4.0s」，
   之后 4 镜视频 + 成片 86.7s，剪辑页仍显示 4s、分轨导出也按 4s 算（且这次直接 500）。
   `POST /episodes/3/edl/reset` 重建后变成 18 段、86.7s，分轨导出恢复 200。→ 成片后应先重建时间轴。
2. **分轨导出在"时间轴与成片不一致"时会 500 而不是给可读报错。** 端点里已经 `try/except` 包了
   `HTTPException(400, "分轨导出失败：…")`，实际返回的却是裸 500，错误信息没落到响应里。

## 7. 本轮修掉的 bug（逐条附根因）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 成片页「本项目还没有剧集」/配音页「镜头 0 个」/剪辑页同款 | 接口未回先渲染空态 | `epLoaded` 门控 + 「正在读取剧集…」 |
| 2 | 生成中预览裂图，后端刷 `Content-Length` 堆栈 | `FileResponse` 指向 ComfyUI 正在覆写的文件 | `read_bytes()` + `Response` |
| 3 | 场景板「材质与光影」画成沙发坐垫 | 兜底文案写死上一部片的车厢软包 | 兜底改为该空间代表表面 + 补古建材质组 |
| 4 | 场景出沥青路、道具写「现代都市」 | LLM 把 era 填成「节庆之夜 / 现代都市」 | `_era_ok()` / `_period_anchor()`，国风族补"无沥青无道路标线"锚 |
| 5 | 槽位补全超时丢失 / 补到也被 `skipped_dup` 丢 | 见第 4 节 | CPU 模式批 3 + `_row_slots_empty()` |
| 6 | 任务栏写「GPU 空闲」而实际 0.5/8GB 在跑 | 文案写死 | 按任务与显存余量显示「占用 / 空闲」 |
| 7 | 全景镜道具缺失判 fail，白烧重掷 | 2b 认不出远景小物 | 全景/远景道具改软判 |
| 8 | 3D 国风首帧出成真人剧照 | 负面只有 `photorealistic photograph`，Qwen 编辑通道照抄 init 材质 | 正向写 `not a photograph`，负面补实拍一族 |
| 9 | 首帧提示词 `warm skin, warm skin` | 正向词从不去重 | 选模板前过 `dedupe_prompt()` |
| 10 | 比例锚显示 `24.383999999999997` | 浮点直出 | 落盘与展示各取一位小数 |
| 11 | 3 人 3D 画面被 QC 判成「0 人 / 手绘插画」四项齐 fail | 一条提问同时问人数/景别/画风/一致性，2b 答不准 | 可疑时各补一个单选题（`Q1B_PEOPLE` / `Q1B_STYLE`）；修后 s8–s10/s12 判 pass 100 分 |
| 12 | 多人镜把同一角色画两份 | 负面块没有"复制人"词 | 补 `duplicate character / cloned face / identical twins / extra person with the same look` |
| 13 | 空镜首帧里长出主角（s16/s17/s18） | 场景 5 主视图自带比例参照小人，空镜拿它当 init | 场景板提示词前置「绝对没人」+ `no people / no human figure / no silhouette` |
| 14 | 排队文案「前面还有 N 条」不刷新 | 创建时快照 | 拿到 GPU 时重算并推送（`_refresh_queue_stages`） |

## 8. 界面截图

10 个阶段页 + 7 个配置页签，见 `docs/screenshots/p17_*.png`、`docs/screenshots/settings_*.png`，
README「界面一览」「后台配置」两节按页签逐张引用。

## 9. 结论与遗留

- 3D 国风这条链**端到端跑通**：大纲→剧本→拆解→候选→资产→首帧→质检→配音→视频→成片→剪辑工程→字幕→FCPXML/剪映→分轨，每一步都有产物落盘。
- 风格漂移是这条链最脆的一环：**风格锁必须在正向与负向两侧同时写死**，只靠正向词会被 init 图带跑。
- 空镜最脆的是**底图**：只要场景图里有一个比例小人，空镜就一定长出活人 —— 场景设计图必须是"绝对没人"的空场。
- 8GB 显存下真正的瓶颈是 H3 视频（13 分钟/条），首帧 1–2 分钟、多人合成 10–15 分钟都还能接受；
  18 镜视频 ≈ 4 小时，冒烟时按"先出口 4 镜验证链路，其余后台续跑"处理。
- 遗留：① 小满侧脸走形与三视鞋子不一致（角色板层面，需在拼版提示词里锁"同一双鞋"）；
  ② 场景 2 历史图未重出（生成逻辑已修）；③ s11 巨手、s5 复制人属模型缺陷，需重掷或多候选择优；
  ④ 剪辑 EDL 不随视频自动重建（见 6.3），成片后应先 `edl/reset`；
  ⑤ 剩余 14 镜视频仍在后台批量（task 1908，已恢复运行）。