# P18 冒烟：电影写实 · 盗墓（#325 实测记录）

- 项目：**P18「冒烟P18-电影写实-盗墓」**（`style_preset=cinematic_film`、`genre=xuanyi`、16:9）
- 剧集：ep5《流沙下的第一层谎言》20 镜 / 3 场景（汉墓墓道 8、墓道转角 4、墓室核心 8）/ 2 角色 / 2 道具
- 机器：RTX 4070 Laptop 8GB、ComfyUI 本地、Ollama `qwen3-vl:2b` 做视觉质检
- 目的：电影写实 + 盗墓题材走全链路（大纲→剧本→拆解→资产→首帧→QC→视频→TTS/字幕→成片→导出），
  抓到的问题按"现象 → 根因 → 修法 → 验收"落库。

## 一、资产阶段

| 环节 | 结果 |
|---|---|
| 建项目 | `genre=xuanyi_suspect` 被 400 拒；`GENRE_VOCAB` 实际 key 是 `xuanyi` |
| 候选确认 | 2 角色 / 3 场景 / 2 道具，`prompts_rebuilt=20` |
| 角色板 | 陈九斤（40s 盗墓者）三视图 + 胸像合格；小满首版出成 20–25 岁成年女性、次版穿现代青绿 T 恤 |
| 场景板 | 汉墓墓道 = 石砌拱顶 + 火把 + 陶罐 + 骸骨，年代正确 |
| 道具板 | 青铜灯 = 铜错金银镂空灯体 + 绿玻璃灯芯，材质可信 |

小满两轮错的根因与修法见 CHANGELOG #325 第 5、9 条（`12s` → `12-year-old child` 归一 + 外观三件套补全）。
最终角色板 `p18_portrait40_sheet_1615485893.png`：12 岁、汉代麻布短褐 + 绳带 + 草鞋，背视图正确。

## 二、首帧阶段：空镜被"下单画人"

首帧批量 20 镜耗时约 70 分钟（空镜 1–2 分钟/镜、双人合成 4–6 分钟/镜），QC 15 pass / 5 fail。
失败镜里最刺眼的一类，是**本该没有人的空镜被画成了现代人**：

| 镜 | 首版画面 | 根因（按出现顺序逐条排除） |
|---|---|---|
| S5 墓道深处空镜 | 穿军绿衬衫 + 蓝牛仔裤的现代男人站在有 LED 顶灯的隧道里 | ① `real_scale.scene_clause()` 注入 `a standing adult is 1.7 m tall`；② `_compat_chain` 只比景别，S4 小满特写被接力进 S5；③ QC 把空镜判成"角色一致性不符"→ 修复参数带 `identity_boost`，`the person's face is copied from the reference image` 顶到最前并喂了小满的脸；④ 全景锚 `full body from head to feet` |
| S9 青铜灯亮起照亮鬼影 | 现代提灯（提环 + 菱形铜网罩）+ 石阶楼梯，鬼影未出现 | 特写分支对无人镜也写 `head and shoulders framing only, the face occupies most of the frame`，与同段的 `object only, no person in frame` 互斥 |
| S12 同伴尸体眼眶流血 | 一整面墙长出两只巨眼，血从墙面流下 | 特写 + "眼眶"这类人体部位词，被读成"巨脸"；`image_prompt` 改成"尸体横卧 + 机位贴地 + 血滴石面"后正常 |
| S13 推开尸体露出铜灯 | 手托空气 + 石棺背景，无尸体无灯 | 拆解把"推开尸体"写成手部揭示，模型只抓"手托"；`image_prompt` 改写成"蹲身推开尸体 + 灯在后方地面"后正常 |
| S6 手握铁锹挖掘 | 锹头与木柄接缝脱开、锹头像现代钢制锹；换版后仍是木柄 + 小铁勺 | 拆解本身幻觉（剧本里没有"挖土"），属于内容层问题，未根治 |

修法（代码）：
1. `real_scale.scene_clause(text, with_person=False)` —— 无人镜不给成人锚；
2. `shot_service` 空镜特写改器物句 + 负面 `person / human figure / face / standing figure`；
3. 空镜忽略 `identity_boost` 并打日志；
4. 空镜下 `full body from head to feet` → `whole space visible from floor to ceiling`；
5. `pipeline_service._cast_set()` —— 人物集合不同不接力；
6. 前现代场景追加年代负面（电器 / 射灯 / 电线 / LED / 沥青 / 现代提灯），正向写"只有火把与油灯"；
7. `qc_retry` 上限 3 → 1（S1 的 content 判红换种子重掷 4 轮仍 fail，白烧 20 分钟）。

重出验收：
- S5 → 空墓道 + 火把 + 油灯，无人物（残留一条管线状装饰，记入已知边界）；
- S12 → 尸体横卧石阶下、眼眶黑血滴成血泊；
- S13 → 手托铜灯 + 石棺 + 绿玻璃灯背景，年代与道具都对。

## 三、提示词层（#325 前九条，摘要）

汉字漏进英文提示词、紧景别带宽景词、人物镜按空镜组装、年代词错灌、12 岁变成年、
空镜写"腰以上"、双人特写自相矛盾、双人合成夜景先验写死"城市街道"、外观三件套缺失——
九条的成因与验收见 CHANGELOG #325 第 1–9 条，20 镜 `video_prompt` / `image_prompt` 汉字数已全为 0。

## 四、已知边界（照实写）

- S6 "铁锹"是拆解幻觉（剧本里没有挖掘动作），铲头与木柄的接缝仍不牢；
- S1 QC 判 fail 属"措辞近义改写"（VL 把 12 岁读成成年女性、把"拽住"读成"拉住"），画面本身可用；
- 空镜里偶尔残留管线/支架类装饰，年代负面只压住了"电器"，压不住"结构性杂物"；
- ComfyUI 崩溃期间（约 8 分钟）任务停在 progress 0.59 既不失败也不重试，靠 Comfy 自恢复才继续。