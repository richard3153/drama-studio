# Drama Studio — 纯本地 AI 短剧生产流水线

> 一句话 → 大纲 → 剧本 → 分镜 → 资产设计图 → 首帧 → 质检 → 视频 → 配音 → 成片 → 剪辑工程。
> 全流程跑在本机：ComfyUI 出图出片、Ollama 出文、edge-tts 出声，**不调云端、不传素材、不按次计费**。

- 当前版本：`0.2.0`（`GET /api/health` 可见）
- 路由：**234** 条 · service 模块 **86** 个 · 内置能力目录 **47** 项
- 前台：React + Vite（单页，左侧十个工作阶段）· 后台：FastAPI + SQLite(WAL)
- 实机：Windows 11 + RTX 4070 Laptop **8GB**（所有显存数据都按这张卡实测）

---

## 本轮（#411，2026-12-30）第二批图：Seedance 2.0 四页 + 导演级总览的增量，与四处提示词根因收口

用户第二批交来 9 张图：**《Seedance 2.0 小说转分镜导演提示词》1/4–4/4**（角色定位 / 五项硬性约束 / 拆分原则 / 场景与镜头写法 / 动作可视化 / 对话正反打 / 台词独白字数 / 特效与声音 / 节奏分配 / 标准输出模板 / 生成前静默检查）+ **《小说转分镜·导演级提示词》**总览与 01/03/04 分页。指令同样是"学习图里的内容，并集成进本程序"。

### 一、先比对：哪些是旧的、哪些是新的

第二批和 #408 那批（02–05）**大面积重叠**：景别/运镜/动作/特效/音效词表、台词字数表、无台词镜 ≤3 秒、双人正反打、独白嘴闭——这些上一轮已经落地。所以这一轮**不重建词表**，只收四类上一批没写死的判据：

| 新判据 | 图上的原话 | 落地 |
|---|---|---|
| 拍摄方式禁写项 | 「禁止写『横屏/竖屏拍摄』」 | `BANNED_CAMERA` + audit 「写了横屏/竖屏」判 warn（写进去底模会把手机边框画进画面） |
| 独白强制第一人称 | 「独白强制第一人称，禁止第三人称解说或照搬原文叙述」 | audit ⑥：`_FIRST_PERSON` 不命中就报「独白写成第三人称」 |
| 对话必须写明双方 | 「双人以上对话须写明对话双方」 | audit ⑦：署名空 / 写成「两人·双方·众人·对方」一律报 `台词没写清是谁说的` |
| 道具在手不得无故改变 | 「上一镜收尾须精准衔接下一镜起始，道具在手不得无故改变」 | 新函数 `audit_continuity()`，见第二节 |
| 一镜一主动作 / 时间区间连续 | 「一镜只承担一个主要动作或一次信息变化」 | 写进 `rules_block()`（不硬校验：本项目拆镜单位是场景） |

`rules_block()` 从 913 字扩到约 1100 字，新增「道具在手/落地不得无故改变」「每镜只承担一个主要动作、时间区间连续无重叠无缺口」「拍摄方式禁写横竖屏」三条；`GET /api/director-vocab` 同步多返回 `banned_camera`。

### 二、`audit_continuity()`：跨镜衔接自检（零 LLM）

上一镜「断剑举在手里」、下一镜「断剑斜插在礁石上」，中间没有任何松手/脱手动作——观众看到的是剑凭空落地，视频模型也会按矛盾的两段各画一半。这类断裂**逐镜独立判不出来**，必须看相邻两镜。

- 判据：把 `props_json` 里的道具名拿到 `subject_action` 里定位，取前后 8 字窗口判 `hand`（握/抓/持/举/手中…）还是 `ground`（插在/钉在/嵌在/落在…）；
- 同一道具状态翻转、且中间 1–2 镜内没有 `松手|脱手|放下|插下|掷|抛|丢|掉落` 类过渡动作 → 报「衔接断裂」；
- 附加一条姿态跳变：上一镜跪/坐/躺，下一镜直接「站在」，中间没有起身动作 → 报「缺撑地起身过渡」。
- 踩到的坑：`_ON_GROUND` 里的「落在」会把「目光落在断剑上」误判成"剑在地上"，专门加了 `_GAZE_ON` 先把看视句剔掉；判据自身抛异常时返回 `-1` 并在报告里写明"本项未生效"，**不再静默成 0 条**（第一版就是被 `except` 吞掉，跑了三遍全 0）。

### 三、四处提示词根因（P45 ep1 五个 QC fail 镜的直接原因）

`ep65` 27 剧作镜里 5 镜 QC 判 fail（s2/s16/s18/s21/s23），逐张看失败首帧后定位到的都不在"生图模型不行"，而在**装配层**：

| # | 现场 | 根因 | 修法 |
|---|---|---|---|
| ① | s16/s21/s23 三个双人镜全画成"两人对称站立、视线在中间交汇"，而动作分别是「俯身看剑」「一人跪一人站俯视」「向前倾倒」 | `staging.pick()` 双人默认落 `face_to_face`，模板硬写 `both turned inward… eyes meeting in the gap`，压掉了真实体位 | `clause()` 加体位守卫：动作含跪/俯身/蹲/躺/倾倒/踉跄时，站位只给"谁在哪侧、隔多远、两人高度不同"，不再替模型决定站姿 |
| ② | s23 断剑被握在手里，而不是斜插礁石 | `script_service._weapon_owner_clause()` 只要动作里出现武器词就硬写 `the weapon is gripped in the hand of the figure at left` | 加 `_NOT_HELD`（插在/斜插/嵌在/脱手/放在…）：命中就改写成 `the weapon is not in anyone's hand in this frame`，保留 #339「不许让模型自己分配持械者」的原意 |
| ③ | s16/s23 要求中景，出图是全身对峙 | `_multi_layout_hint()` 尾部无条件加 `the two figures fill the frame, hands at chest height`——两人 1.2 米分开还要"填满画幅"，几何上不成立，模型只能退后拉全身 | 收口词改由景别决定：近景级「framed from the chest up，脚和腰都不在画面里」+ 不再写 `hands at chest height`（手在画面里却没动作要求，正是 s18「指缝粘连」的来源）；中景「framed from the waist up」；只有全景/远景才"填满画幅"。`clause()` 里近景级双人间距同时 1.2 m → 0.6 m |
| ④ | s2 要「眉头骤紧、眼睛睁大、嘴唇微张」，出图是平静闭唇 | `beauty.PLAIN_SHORT` 给"普通脸"角色盖了 `plain honest expression`，位置在提示词尾部、权重更高，把动作里的表情对冲掉了 | 从 `PLAIN_SHORT` 删掉表情词（只留 `clear readable facial features, matte natural skin`）——表情只能由镜头动作提供，基线档不许盖章情绪 |

改完用 `rebuild-prompts` 零成本重组装，`probe_shot_fields` 复核：s16/s21/s23 的提示词里出现 `their bodies held at clearly different heights`，s23 出现 `the weapon is not in anyone's hand`，四个镜的 `plain honest` 全部消失。

### 四、实测数字

- `probe_director_audit.py 65`：27 镜，五项旧判据仍全 0；新判据抓到 **1 条真缺陷** —— `s19→s23「断剑」在手→落地，中间没有松手/插下/拾起类过渡动作（衔接断裂）`，正是 s23「道具没入画/动作不符」的根子上。
- `test_director_vocab.py` 扩到 6 组，新增 7 条断言（第三人称独白、台词无署名、无依据光效、写竖屏、道具翻转、有过渡不误报、看视句不误判落地），全部通过。
- 分镜页「🎬 导演自检」面板加三项计数（衔接断裂 / 独白非第一人称 / 台词无署名）。

**边界**：仍然没做「每段 15 秒 / 5–6 镜」的硬校验（本项目按场景拆镜，一场常 15–25 镜）；「高燃 2–3 秒」与本项目 3 秒红线并存时，仍以"无台词镜 3 秒"为红线，节奏只作建议。

## 本轮（#408，2026-12-30）导演级分镜规范：四条文字红线进代码 + 分镜页「🎬 导演自检」

用户把四张《小说转分镜·导演级提示词》截图（02 输出格式 / 03 景别·拍摄·运镜·台词字数 / 04 动作表演·台词独白 / 05 特效音效·交付自检）交过来，要求"学习 4 张图里的内容，并集成进本程序中"。
那套讲法是**文字层面**的硬指标，和既有两层不重叠：`director_pass`（#323）管运镜弧线/轴线/光影/落地，`shot_guard`（#345）管依赖/景别限制/证据链，都不管"这台词塞不进这 3 秒""这一镜根本没写音效"。所以新开独立一层，**零 LLM**。

### 一、新模块 `backend/app/services/director_vocab.py`

| 内容 | 说明 |
|---|---|
| 15 组词表 | 景别 / 机位 / 机位叙事 / 运镜 / 转场 / 光影 / 动作 / 打斗 / 兵器 / 异能 + 三组特效（动作类/抒情类）+ 两组音效（环境/动作），逐条对齐图 03-05 的写法 |
| 字数换算 | 台词 **3 字/秒**、内心独白 **4 字/秒**（图 03 的表：2 秒 → 6/8 字，3 秒 → 9/12 字，4 秒 → 12/16 字，逐格一致）；`SILENT_SHOT_MAX_SEC=3` |
| `count_chars()` | 只数汉字与字母数字，标点/省略号/换行不计（否则"……"会被算进字数） |
| `split_dialogue()` | 解析「角色名（语气）：台词」；`内心/独白/心声/旁白/画外/OS/V.O.` 判为独白（4 字/秒），裸行按旁白 |
| `audit_shots(rows)` | 返回 errors / warns / stats：台词超字数、独白超字数、无台词无独白却超 3 秒、动作写成笼统词（"很生气/气氛紧张/大战一触即发"）、"场景同前"式偷懒、sfx 整集空缺 |
| `rules_block()` | 913 字，接进拆镜 system prompt（台词字数、正反打、独白第一人称画外音不开口、无台词镜 ≤3 秒、打斗 2-3 秒短镜、音效写末尾、禁"场景同前"、只出纯文本） |
| `vocab_block()` | 给前端/接口的词表 |

**刻意没做**「15 秒 / 5-6 镜」的硬校验：那是图里按"一段 15 秒"写的模型，本项目拆镜单位是**场景**（一场 90 秒常 15-25 镜），硬判会把每一集全判违规。这条只写进提示词，不当断言。

### 二、口径冲突与最终裁决（12-30 用户拍板：按 3 秒压）

图 03 要求"无台词和独白的镜头不超过 3 秒"，本项目既有硬规则是**单镜 3~6 秒**（12-09 定的）。两条在 4 秒这一格正面打架。

第一版**只报警告、不当红线**，把决定权留给用户。用户在 P45 ep1 上选择了"压到 3 秒"（见下节第七小节），于是这条已升为**红线**：往后拆镜再写出 4 秒静场镜就算缺陷，`director-audit` 直接判 error。

### 三、接入四处

| 位置 | 改动 |
|---|---|
| `script_service` 拆镜 `system` | `TRANSITION_GUIDE` + `golden.tasks_guide()` 之后追加 `director_vocab.rules_block()` |
| `shot_guard.check()` 第 ⑧ 组 | 逐镜取 idx/duration/dialogue/sfx/subject_action 等交给 `audit_shots`，errors 全量并入、warns 只放前 12 条并折叠；`stats["director"]`；`report()` 加一行"导演级：台词超字数 X 镜 / … / 缺音效 Y 镜" |
| `GET /api/director-vocab` | 词表 + 字数表 |
| `GET /api/episodes/{eid}/director-audit` | 整集**完整清单**（不截断），供自检面板用 |
| 分镜页「🎬 导演自检」 | 一键出六项计数 + 红线/提示明细（`docs/screenshots/p46/06_director_audit_ui.png`） |

与 `shot_guard` 同口径：`card_kind` 非空的片头/片尾集数卡不是剧作镜头，本轮把它从自检里剔掉——否则会稳定报出"片头卡没写 subject_action / 无台词 4 秒"这类假缺陷（第一版就踩到了，29 镜 vs 27 镜的差就是它）。

### 四、真实数据首验（P45 ep1，episode 65）

```
27 镜（含 2 张集数卡，自检已剔除）
台词超字数 0 / 独白超字数 0 / 无台词镜超 3 秒 8 / 动作笼统 0 / 场景同前 0 / 缺音效 27
```

- 8 镜落在 4~5 秒（s4/s7/s11/s12/s16/s19/s22/s23），全是无台词的静场镜 —— 正是上面那条冲突，按警告报。
- **sfx 27/27 全空**：整集没有一镜写了音效，就是图 05"音效写分镜末尾，分环境音效与动作音效"缺位的直接证据。注意成片侧另有 `edit_sfx` 按台词/动作自己认音效点，所以空 sfx 不会让成片静音，但**分镜卡本身丢失了导演意图**。
- 台词/独白超字数 0、动作笼统 0：这两项本项目的提示词本来就在管，数字干净。

### 五、边界

- 新提示词只对**下一轮拆镜**生效；ep65 的 27 镜 sfx 已用 `backfill_sfx.py` 补齐（见下节），
  不再需要重拆。
- 自检是文本层，不看画面；画面问题仍归 `frame_qc` / `hand_qc`。
- 词表是中文口径，英文 prompt 侧不读它。

### 六、ep65 补 sfx 实跑（`backend/scripts/backfill_sfx.py`）

重拆整集会打乱已有首帧/视频的对应关系，所以走**逐镜补字段**：只改 `shots.sfx` 一列，`card_kind` 卡跳过，**只补空、不覆盖**（`--idx N --overwrite` 仅用于定向重写）。

| 项 | 结果 |
|---|---|
| 输入 | ep65 27 个剧作镜，补前 sfx 全空 |
| 模型 | `gemma4:e4b`（`effective_model("script")`），**一镜一问**、`json_mode`、`num_predict=160` |
| 输出 | 26 镜模型生成 + 1 镜兜底（s27 模型输出不合格式） |
| 形态 | 统一两段式 `环境音效：…；动作音效：…`，全片 27/27 合规 |
| 补后自检 | 缺音效 **27 → 0**；时长、镜头数、其他字段零改动（合计仍 100s / 27 镜） |

两条实现上的取舍，写下来免得下次踩：

1. **一镜一问**比一次问 6 镜稳。小模型批量时会漏项、把 `idx` 写成 `"s1"` 字符串、只给半段。
   `normalize()` 因此改成"缺哪段补哪段"：模型给的半段留着，缺的那半按关键词表补，格式永远合规。
2. **模型爱写「动作音效：无」**（s18/s24 就这么空出来的）。但这两镜明明写了动作，于是加判据：
   `subject_action` 非空而动作段是"无"→ 按动作关键词补一条。

**照实说的短板**：环境音效 27 镜全是同一句"海浪拍岸、潮水退涌"——这集只有一场戏（归墟海畔），
模型按场景给环境声，逐镜不会变。要更有层次得先补 `atmosphere`（下一节已补）。

### 七、ep65 补 atmosphere + 按 3 秒重排时长

**① 补 `atmosphere`**（`backend/scripts/backfill_atmosphere.py`，27/27 由模型生成、0 兜底）

这一列原本 27 镜全空，是环境声只能硬猜的根因。口径：`地点 + 色温 + 空气质感` 三段、≤28 字。写脚本时踩到两个坑，都固化成判据：

| 坑 | 现象 | 修法 |
|---|---|---|
| 编天气 | 模型给"狂风暴雨"，但画面里没有雨——这类词会被吃进画面提示词，凭空下一场雨 | 提示词第 4 条：雨/雪/雷/风/雾只有出现在「已有光影」或「动作」里才准写 |
| 把动作当氛围 | 写出"归墟海畔、水鬼扑击方向、冷色高对比" | 结构锁成"地点/色温/空气质感"，并加 `sanitize()`：含角色名、道具名或动作词的段直接剔掉 |

产出抽样：`归墟海畔、冷蓝高对比、水汽凝重` / `海畔礁石、冷光锐白、寒气凝重` / `灯塔阴影处、冷硬高对比、水汽凝重`。

**② 重排时长**（`backend/scripts/retime_shots.py`，零 LLM）

| 规则 | 取值 |
|---|---|
| 台词 | `ceil(字数 / 3)` 秒 |
| 内心独白 | `ceil(字数 / 4)` 秒 |
| 念完后的表演停顿 | +1 秒 |
| 收口 | `clamp(3, 6)` 秒（下限仍守项目 3 秒，图里"打斗 2-3 秒"的 2 秒不采用） |
| 无台词无独白 | 3 秒（红线） |
| 片头/片尾集数卡 | 不动 |

结果：**改动 11 镜**（9 镜静场压到 3 秒；s18 台词 11 字 → 4→5 秒；s24 台词 8 字 → 3→4 秒）。
全片 **100s → 91s**（剧作镜 94s → 85s + 集数卡 6s），仍在"每集 1-3 分钟"区间内。
旧时长快照在 `backend/data/ep65_durations_before.json`，`--restore` 可一键回滚。

**③ 补完后的自检（全绿）**

```
27 镜：台词超字数 0 / 独白超字数 0 / 无台词镜超 3 秒 0 / 动作笼统 0
       场景同前 0 / 缺音效 0   →  红线 0 条，提示 0 条
```

截图：`docs/screenshots/p46/08_all_clean_after_retime.png`。

**边界**：时长只影响后续首帧视频与剪辑时间线；ep65 目前没有已生成视频，所以重排不产生"已有产物时长对不上"的问题。若某集已经出过视频，重排前必须连视频一起重出。

## 本轮（#327，2026-12-30）角色"太普通"：短剧角色原型库（18 原型 + 结构基线）

用户现场：**「帮我找一些短剧常用角色的提示词模板，整合进程序的角色模板库里。现在生成的角色都太普通了，不符合人类审美。」**

### 一、先定位：不是底模的问题，是喂进去的词的问题

翻了落库的槽位，典型的角色卡长这样：

```text
face : oval face, black eyes, straight nose
hair : black hair, tied back
makeup : （空）
```

底模拿到这种词只能按先验画一张**平均脸**——它没有"错"，是信息量为零。
人类觉得好看，靠的是**具体结构**：颧骨有没有支撑、下颌线走向、鼻梁高度、眼型开合、
唇峰形状，再加 1 个记忆点（痣/疤/耳洞/卧蚕）。`handsome` / `beautiful` 这类形容词
只会把脸继续往平均值拉，所以本模块**一个形容词都不写**。

### 二、调研：两条线交叉出词表

- **短剧角色原型**（中国作家网 / 上游新闻 / 红网文艺 / 澎湃 / 腾讯新闻的题材盘点）：
  男频赘婿、战神、异能、重生；女频霸总、甜宠、马甲、后妈、萌宝；迭代出"大女主+马甲""清醒淡漠女主"
  "腹黑冷骚太子爷""桀骜深情西装暴徒"；女性原型四类：报恩仙女、贤妻良母、薄命红颜、女性英雄。
- **写实人像提示词套路**（ronasai / imagebaker / pixocto / bananapro 等公开教程）：
  窄长鹅蛋脸、颧骨有支撑不过度外扩、下颌线清晰柔和、中庭饱满、直鼻/窄鼻梁/小巧鼻头、
  杏眼/凤眼（内眼角略尖、外眼角微上挑）、清晰卧蚕与窗户状眼神光、瓷感底妆+眼尾加深+豆沙/玫瑰唇、
  发丝层次与碎发、明确"非幼态、非西化、非网红脸"。

### 三、落地：一个新模块 `cast_templates.py`

18 个原型，覆盖 现代男 4 / 现代女 6 / 古装男 4 / 古装女 4：

| 年代 | 原型（key · 中文） |
| --- | --- |
| 现代 · 男 | `ba_zong` 霸总 · `jie_ao_tai_zi` 桀骜太子爷 · `zhui_xu` 赘婿 · `zhan_shen` 战神 |
| 现代 · 女 | `bai_yue_guang` 白月光 · `da_nv_zhu` 清醒大女主 · `e_du_nv_pei` 恶毒女配 · `hou_ma` 后妈 · `hui_gu_niang` 灰姑娘 · `meng_bao` 萌宝 |
| 古装 · 男 | `xian_zun` 仙尊 · `mo_zun` 魔尊 · `di_jun` 帝君 · `jiang_jun` 少年将军 |
| 古装 · 女 | `xian_zi` 仙子 · `xiao_shi_mei` 小师妹 · `mo_nv` 魔女 · `tai_hou` 太后 |

每个原型给的是**可直接进提示词的英文短语**，例：

```text
ba_zong.face      = long narrow face, high cheekbones with subtle support, straight nose bridge,
                    deep-set phoenix eyes, thin firm lips, defined jawline, faint shave shadow
bai_yue_guang.face= narrow oval face, soft high cheekbones, phoenix eyes with upturned outer corners,
                    straight slender nose, small rounded chin, faint dimple on left cheek
```

### 四、四种情况，四种处理（合并策略是这里的关键）

`harmonize(slots, text)` 的口径是**只补空缺、只升级空洞、不覆盖已有具体设定**：

| 情况 | 处理 |
| --- | --- |
| 槽位为空 | 直接用原型词补 |
| `face` 是平均脸（**一个骨相锚词都没有**） | 换成原型的结构脸，**原有痣/疤/酒窝/年龄痕迹接回去** |
| `face` 已经很长但没骨相 | 不推翻，只把原型的脸型/颧骨/鼻梁/眼型四段插到最前面 |
| 非人角色（水鬼/妖/灵体） | `beauty.is_nonhuman` 命中 → 整块跳过，不套人类原型 |

判"平均脸"的判据这轮改过一次，值得记：旧判据是「段数 ≤2 且无骨相词」，
**`oval face, black eyes, straight nose` 正好三段，完美跳过判据**，于是原型库对它什么都不做——
这就是用户说"还是太普通"的直接原因。现在改成：**只要一个骨相锚词都没有就算平均脸**。

### 五、没有别名可命中的角色，另一条兜底：结构基线

实测项目 45 三个角色，一个原型都命中不了（沈砚是"修剑人"、沈鹤年是"老船夫"、水鬼是非人），
而沈砚的脸写的是 `oval face, sharp features, faint scar on cheek` —— 照样是平均脸。
所以加了 男/女 × 古装/现代 四条**只讲结构**的基线（脸型走向、颧骨、鼻梁、眼型、唇形、下颌线），
另外只补 `makeup` 与 `hair` 的层次；判不出性别就**不动**（宁可不改）。基线命中的 key 形如
`baseline_male_ancient`。

### 六、接进链路（四处，一次全接）

| 位置 | 作用 |
| --- | --- |
| `script_service.sanitize_asset_slots(character)` 收尾 | 所有角色槽位**唯一的收口**（拆解确认/重铸/补全都过这里），原型在这里合并 |
| `script_service.rebuild_slots` | 反推槽位后按名字+描述命中原型，再走一次 `sanitize_asset_slots` 收敛 |
| `SLOT_GUIDE["character"]` + 重铸提示词尾部 | 直接告诉本地 LLM「必须写 cheekbones/jawline/nose bridge/眼型/唇形，禁止 oval face 平均脸」 |
| `negative_lib.pack`（`kind` 为 face/closeup 时） | 负向补 `generic influencer face, plastic surgery look, infantile child face, no bone structure` |

API：`GET /api/cast-templates`（只读列表）、`POST /api/characters/{cid}/cast-template`
（`{key, force, rebuild_prompt}`，`force=false` 是保底模式，`true` 才覆盖重写）。

前端：角色卡底部新增 **🎭 角色原型库（短剧高频人设）** 面板——下拉选原型 + 「✨ 套用（保底）」/「⚡ 覆盖套用」，
套完直接在槽位表单里看到改了什么，点保存或重新渲染即可出图。

![角色原型库面板](docs/screenshots/p46/01_cast_template_panel.png)

### 七、验证（都是本机实跑，零显卡成本）

`backend/scripts/test_cast_templates.py`（纯函数体检，62 项断言全过）：

```text
① 18 个原型 key 唯一、face/hair/makeup/clothing 非空
② 每个原型 face 都带骨相锚词、≤14 段
③ 别名命中：顾总→霸总、贺庭洲→桀骜太子爷、苏晚→白月光、林薇薇→恶毒女配、
   沈砚→仙尊、小师妹、五岁萌宝、太后娘娘  8/8
④ 只补空：已写的棕麻袍/剃度疤不被原型覆盖
⑤ 平均脸被升级；已设计过的脸原样保留
⑥ 记忆点（scar on chin）保留
⑦ 水鬼不套人类原型
⑧ 无别名角色走基线：baseline_male_ancient，骨相补齐、服装不动、疤保留、
   长辈的 lines of age 保留、判不出性别不动、allow_baseline=False 时不兜底
⑨ guide 含骨相要求 + 负向挡网红脸
```

`backend/scripts/probe_cast_on_db.py 45`（对真实库只读）：

```text
#12 沈砚   → baseline_male_ancient   face 前: oval face, sharp features, faint scar on cheek
                                     face 后: long narrow face, high cheekbones..., faint scar on cheek
#13 沈鹤年 → baseline_male_ancient   变动槽位: face, makeup（服装/发型/配色不动）
#14 水鬼   → （无）                   非人，跳过
```

`backend/scripts/probe_cast_api.py 13`（打真接口，改库前快照、跑完还原）：`HTTP 200`，
返回 `key=baseline_male_ancient`，`makeup` 由空补成 `clean matte base, straight brows...`，
`base_prompt` 正常重算。

### 八、实拍 A/B：沈砚（P45，真出图，不是估算）

把结构基线套到 P45 的沈砚身上，用同一套角色板模板重渲染一张（旧版本保留在历史版本里），
改前/改后同格位对比：

![沈砚脸区 A/B](docs/screenshots/p46/03_face_ab.png)

| 维度 | 改前（`oval face, sharp features, faint scar on cheek`） | 改后（结构基线） |
| --- | --- | --- |
| 脸型 | 偏圆偏宽，下颌角方、下颌线糊 | 长窄脸，下颌线清晰收向尖下巴 |
| 颧骨 | 平，面中塌 | 有支撑、不过度外扩，面中有立体 |
| 眼睛 | 内眼角圆、上眼睑厚 | 内眼角略尖、外眼角微上挑（凤眼走向），眼窝更深 |
| 唇 | 偏厚、嘴角下垂 | 上唇变薄、唇峰成形 |
| 胡子/发丝 | 无明显胡渣，发丝成团 | 下颌淡胡渣，发丝有层次与碎发 |
| 记忆点 | 左颊刀疤 | **左颊刀疤保留**（换脸时逐段接回） |
| 服装/道具/配色 | 破旧黑袍、腰间断剑、炭黑+褪蓝 | **完全一致**（原型库不碰服装） |
| 设计板版式 | 面部特写 + 正/侧/背四格 | **一致**，色卡与标题未变 |

结论：确实是"从平均脸变成有设计感的脸"，但**是中等幅度、不是换头**——底模仍是同一个，
换的只是喂进去的结构词。代价也记一下：表情比改前温和一点（`grim determination` 被拉平了些），
发丝比改前更顺。若更看重"狠"，把 `expression` 里加回 `brow lowered, jaw clenched` 即可。

### 九、顺手修掉的一个坑：`face_visual` 会和新脸打架

`face_visual` 是 qwen3-vl **从旧角色板上反读出来的五官描述**（`shot_service._vl_face_visual`），
旧板是平均脸，它写的是 `square jaw face` 这类与旧板匹配的词。脸换了却留着它，
提示词里就会出现"长窄脸 + 方下颌"自相矛盾。现在 `harmonize` 一旦判定换了脸，
就把 `face_visual` 一起清掉，等下次出图/出镜由 VL 按新板重新反读。

### 十、实拍 A/B：沈鹤年（第二个验证对象，顺带挖出两个真 bug）

沈砚验证完，把同一条基线套到沈鹤年（P45 的老船夫 / 沈砚的师父，槽位 `angular face, deep-set eyes,
subtle lines of age`，9 个键、`makeup` 与 `accessories` 都空）：

![沈鹤年三视图 A/B](docs/screenshots/p46/05_shen_henian_sheet_ab.png)

![沈鹤年脸区 A/B](docs/screenshots/p46/04_shen_henian_face_ab.png)

| 维度 | 改前 | 改后 |
| --- | --- | --- |
| 脸型 | `angular face`（宽、下颌角方、面中平） | 窄长脸，下颌线清晰 |
| 颧骨 | 平 | 有支撑、不过度外扩 |
| 眼 | 圆、上睑厚 | 窄长（凤眼走向），眼窝更深 |
| 唇 | 偏厚 | 上唇变薄 |
| 年龄痕迹 | `subtle lines of age` | **保留**（换脸时按"记忆点"逐段接回） |
| 服装/发型/三视图版式 | 深靛长袍、长发束起、四格 | **完全一致**（配色 `#949C94/#041C2C/#CCD4CC/#040404/#60675E` 只有极轻微偏移） |

### 十一、这一轮踩的两个坑（都已修，带回归测试）

**坑①：`sanitize_asset_slots` 的 evidence 是"描述 + 全部剧本正文"，别名匹配被剧本带偏。**
沈鹤年第一次重渲出来多了一顶玉冠 —— 槽位里凭空出现
`accessories: white jade crown, silver hairpin`。查下去不是原型库乱写，是别名匹配：
`sanitize` 把「描述 + 整集剧本」当匹配文本喂给 `harmonize`，正文里有一句
"沈砚的目光从剑上移开，转向师父沈鹤年" —— 「师父」正是 `xian_zun` 的别名，
于是老船夫被判成仙尊，缺的 `accessories` 被原型的玉冠银簪补上。
修法：`_match_scope()` 只取文本第一行、且不超过 100 字（本项目描述落库实测 90 字，
名字+描述装得下，剧本正文进不来）。**基线判年代仍看全文**（剧本里的仙/宗/宫是有效证据）。

**坑②：装扮类槽位不能"只补空"。**
判对了人设词也可能判错造型：一个已经有深靛长袍 + 束发的长辈，`accessories` 空着是
"他不戴东西"，不是"他没写完"。修法：按**进来时**的槽位算 `_dressed`（identity/clothing/hair
填了几样），≥2 就不再让原型填身份/发型/服装/配饰/姿态/配色，只有 `face`/`makeup`
（结构类）照常补。空白角色仍吃整套原型（`{}` + "修仙门派的长老" → 仍是 `xian_zun` + 玉冠）。

两条都进了 `scripts/test_cast_templates.py` 的第 ⑩ 组，现 72 项断言全过。

### 十二、边界（照实写）

- 原型库只解决"脸/妆/发"的结构问题，**不替代服装设定**：服装是剧本的事，已写死的一律不动；
- 生成脸好不好看最终仍由底模决定，本模块只是把"信息量"补够；老设备上仍可能出平均脸，
  但至少提示词不再自相矛盾；
- 演示时在 UI 上对沈鹤年套用过一次「仙尊」（保底模式，验证按钮链路），已按原槽位字节数（405）还原，
  P45 现有资产未被改动；
- 沈鹤年改前槽位快照在 `backend/data/p45_c13_snapshot.json`（未跟踪），要回退直接写回即可。

---

## 上轮（#P44-续四，2026-12-29）三条拍板落地：0.65 档 / 锁脸默认开 / 多人镜归属 + 服装色

用户看完 d0.70 的前后对照后一次性拍了三条：**① 默认档换 0.65；②「顺带锁脸」批量默认勾选；
③ 多人镜的人脸↔角色归属要做**；顺带指出 **s1 上衣偏米白、不是棕麻色**，这条也要改。

### 一、默认档 0.65、“顺带锁脸”默认开

- `face_lock.FACE_LOCK_DENOISE = 0.65`（原 0.70）。0.65 的改动更小、更保底，
  眉形/脸宽仍能拉回资产板，但磨皮感与"脸被换掉"的风险都低一档；
- 前端 `App.jsx`：`const [faceLock, setFaceLock] = useState(true)` —— 批量条勾选**默认开**。
  这一条是用户主动覆盖了"成本类功能默认关"的旧口径（锁脸批量会把耗时拉长，两人镜约翻倍），
  所以勾选项与「🔒 锁脸」chip 的 title 都写明了档位与多人镜行为。

### 二、多人镜「人脸↔角色归属」（`face_lock.py` 重写）

v1 只做单人镜；这轮把多人的归属补齐，做法是**人脸嵌入 + 左右顺序**双保险：

| 步骤 | 实现 |
|---|---|
| 检测 | `detect_faces_raw()` 返回 `box/score/5 点 lms`，按面积去误检（≥ 最大脸 40%）、按 x 排序 |
| 嵌入 | `_arcface()` 读机上 `buffalo_l/w600k_r50.onnx`（零下载）→ `_align_112()` 按 ArcFace 五点模板 `estimateAffinePartial2D` 对齐 → `_embed()` L2 归一 |
| 归属 | `_assign_faces()` 余弦相似度贪心匹配，阈值 `FACE_ID_MIN_SIM = 0.28`，一个角色只认一张脸 |
| 重绘 | `_lock_one()` 抽出单脸流程，`lock_frame()` 单人走老路径、多人"归属→逐张锁" |
| 产物 meta | `mode: multi` + `faces[]`（含 `character`、`sim`、`face_box`、`crop`）、`detected`、`locked`、`note` |

**新增一道侧脸闸**：正脸资产板去重绘一张近侧脸，模型会把脸"掰正"——实测 s11 陆小满
`yaw = -0.711`（鼻尖相对两眼中点偏移 / 眼距），锁完眉毛更浓、脸颊更平，比不锁更不像板。
现在 `face_yaw()` 超 `FACE_MAX_YAW = 0.35` 的脸直接跳过，并在 meta 写 `跳过 N 张侧脸（yaw …）`。

实跑（s11 = shot 116，苏见月 + 陆小满，768×1344）：

- yuNet 检出 2 张脸 `(216,272,74,104) 0.93` / `(485,299,72,102) 0.92`；
- 归属：左侧 → **苏见月 sim 0.517**，右侧 → 陆小满 sim 0.302（过阈值但临界）；
- 侧脸闸：陆小满 yaw −0.71 → 跳过；最终 `locked 1/2`，`note: 跳过 1 张侧脸（yaw -0.71）`；
- 对照 `docs/screenshots/p44/24_multi_lock_ab.png`（两张板 + 锁前/锁后整帧）、
  `25_multi_lock_zoom.png`（每人 4× 头部：苏见月眼形收紧、陆小满保持原侧脸不动）。

### 三、服装颜色漂移：米白麻衣 → 棕麻短衫

不是"颜色词没写"，是**写了没用**。四档措辞探针（同 seed、同工作流，只改文本，
对照 `docs/screenshots/p44/23_color_probe.png`）：

| 档 | 措辞 | 结果 |
|---|---|---|
| A | 原样 `brown coarse-hemp tunic` | 米白/浅灰（错，就是用户看到的那版） |
| E | 只换具体色名 `chestnut-brown` | 仍米黄 |
| D | 只加 `dyed` 一词 | 略深，不够 |
| C | 提示词最前面加 `costume colour locked: …` | 基本无效（前置句被画风词稀释） |
| **G** | 服装段内加一句 `the tunic is dyed deep earthy brown all over` | **棕麻到位，人物尺寸不变** |
| B | 全改成长句 + 长锚句 | 颜色最准，但人被画小（词太长挤掉景别） |

结论：Qwen 把 `hemp / coarse` 当"原色粗麻"（= 米白/浅灰）先验，**只有明确的染色动词能覆盖它**。
落地成三个可复用函数（`character_bible.py`），两条出图通道都走：

- `dye_name()` / `upgrade_colors()`：笼统色名 → 染料色名（`brown → chestnut-brown`、
  `grey → slate grey`、`blue → indigo`…），上衣再补一个 `dyed`；白系（white/cream/ivory/beige）不动；
- `dye_clause()`：整件染色陈述句，褐色沿用探针 G 逐字验证的那句；
- `bible_neg()`：补 `undyed natural linen / unbleached hemp colour / raw beige cotton /
  white undershirt` + 原来的白袍白衫一组；
- `shot_service._look_tokens`（主帧通道）与 `bible_prompt`（锁脸/单人/合成通道）都调用——
  按"一次覆盖所有出图通道"的旧口径；
- 染色句只看**上衣**：拿下装颜色去说"袍衫染色"会把裴照的深蓝袍说成裤子的炭灰（踩过）。

实跑（s1，任务 131）：上衣 = 棕麻短衫、腰束棕带、下装棕裤、草鞋，脸部锁脸 0.65（脸框 63×83）。
仍存差异（照实记）：这一版人物在画面里偏左、景别比镜头卡写的"中景"略近，
属于构图/景别权重，不是颜色或身份问题，下一步单独收。

---

## 上轮（#P44-续三，2026-12-29）脸区锁脸：不改主链路，只重绘脸（方案 A）

「返修后，人物细节还是有差异」之后追加的问题是**"IPA 锁脸能不能独立做"**。
答复与落地都按方案 A 走：首帧照旧出 → **只把脸区抠出来做一次同源重绘 → 羽化贴回**，
构图、服装、背景一个像素都不动，所以它天然可以"独立做"，也不影响任何现有模板。

### 一、为什么不是 IPAdapter FaceID（先做了探针，四组全废）

本机 `ip-adapter-faceid-plusv2_sdxl` / CLIP vision / insightface / SDXL 底模全在，
零下载就能跑，所以先拿它试：底图 s1 首帧、参考图取资产板面部特写，
`{国漫V3, 3D电商} × denoise {0.35, 0.50}` 四组。

结果**全是"换画风"而不是"换回这张脸"**：脸变胖、唇变红、两颊泥点被画成刺青，
denoise 越高越像另一个人。两个死因：① FaceID 的 embedding 是真人脸训的，
3D 卡通风脸对它是分布外；② SDXL 与 Qwen 不是同一个渲染器，"同源"这一条根本满足不了。
对照条见 `docs/screenshots/p44/20_faceid_probe.png`（六格：资产板 / 原帧 / 四组结果）。

同源那侧也探了两档：Qwen img2img `denoise 0.30 / 0.40` **几乎不动**（等于没做），
`0.65 / 0.80` 才真的把脸宽、下颌、眉位拉向资产板——当轮默认取 **0.70**，
用户看完对照后改定 **0.65**（见上节「续四」）。

### 二、落地：一个新模板 + 一个服务 + 两个开关

| 位置 | 内容 |
|---|---|
| `backend/workflows/face_lock_qwen.json` | Qwen-Image img2img（`LoadImage(init)` → `ImageScale 848` → `VAEEncode` → `KSampler denoise 0.7`），`TextEncodeQwenImage21` 带一张参考图，节点 id 由服务直接改写 |
| `backend/app/services/face_lock.py` | `detect_faces()`（`cv2.FaceDetectorYN` + 机上 yuNet，零下载）、`_square_crop()` 1.7×、`_paste_back()`（median 去点噪声 → 轻锐化 → 混 12% 原脸 → 椭圆羽化贴回）、`face_prompt()`（复用 `character_bible.bible_prompt/bible_neg`，再用 `_strip_dirt()` 摘掉脏污从句）、`lock_frame()` |
| `shot_service.generate_shot_frame` | 首帧出完、写卡之前插一段：`face_lock` 打开才跑，失败只写 meta 不报错；产物另存 `*_lock.png`，**原图不动** |
| `api.py` | `POST /api/shots/{id}/frame` 加 `face_lock` / `face_lock_denoise`；`POST /api/episodes/{id}/batch-frames` 同名两个字段 |
| `pipeline_service.batch_frames` | 勾了锁脸就**强制关链式接力**（链式走 `chain_shot_frame`，不经过锁脸，否则一半镜头没锁） |
| 前端 | 首帧节点多一个「🔒 锁脸」chip；批量条多一个「顺带锁脸」勾选（当轮默认关，续四改为**默认开**） |

### 三、三条跳过条件（v1 刻意保守；多人镜已在「续四」补齐）

- ~~只处理单人镜~~ → 「续四」已支持多人镜：先做 ArcFace 归属再逐张锁；侧脸（yaw > 0.35）跳过；
- 脸框短边 < 40px 跳过（上采样也补不回信息）；
- 角色没有脸锁参考图、或本镜是片头/片尾集数卡，跳过。

### 四、实跑（P44 ep1 s1，768×1344）

最终版 s1 首帧（任务 129）检出人脸框 `(338, 763, 58, 76)`，裁片 131px → 848 重绘 → 贴回，
对照 `docs/screenshots/p44/21_facelock_ab.png`（资产板 / 锁脸前 / 锁脸后 d0.70）：

- **眉形钉回去了**：细上扬眉 → 资产板那版粗平眉；
- **脸型变宽、下颌更方、眼形收窄**，正是文字层怎么调都调不动的那部分骨相；
- 贴回无可见方框（蒙版按**脸框**画椭圆 + 羽化，只盖头，不碰衣领肩线），
  两颊泥点与颧骨阴影保留（贴回时混了 12% 原脸）。

调参过程中修掉的四处（都在 `_paste_back()` / `face_prompt()` 里）：

1. **纹理麻点**：脸区只有一两百像素，重绘在 848 上做，缩回去等于把放大里"编"出来的
   高频皮纹压成一片密集小点（4× 放大最明显）。缩之前先过一次 median(7)，再轻锐化。
2. **泥点被画成黑斑**：正向里的 `dirt/smudge` 从句与 init 里的泥点叠加，会变成两颊一块深斑。
   `_strip_dirt()` 摘掉正向脏污从句，负面补 `heavy dirt / soot patch / freckles / mottled skin`。
3. **原脸信息被洗掉**：全替换会把上一轮刚补回的泥点、颧骨阴影一起抹平，改成混 12% 原脸。
4. **肩膀被磨平**：蒙版原来取"整张裁片的内切椭圆"，裁片是 1.7× 脸框，椭圆会一路铺到胸口，
   把衣领和肩线明暗抹成一片，4× 放大能直接看到。改成按脸框画椭圆（横向 ±0.42w、
   纵向眉上 0.55h 到下巴下 0.42h）后消失。

另外 `detect_faces()` 加了假脸过滤：yuNet 会在书页/卷轴/扫帚上给假框，把单人镜判成"多人镜"
直接跳过（s1 `00024` 就中过一次）。现在按 `score ≥ 0.55` + 面积不小于最大脸 40% 两道筛。

仍不完美（照实记）：脸小于 ~60px 的远景镜里，重绘的脸比原帧略"平"（磨皮感，4× 放大可见）；
近景/特写镜没有这个问题，收益也最大。

---

## 本轮（#P44-续二，2026-12-29）"返修后细节还是有差异"：槽位尾段被词数预算整段丢弃

用户看完第一轮身份返修的三联对照（`docs/screenshots/p44/18_identity_fix.png`）后说
「返修后，人物细节还是有差异」。查下来差的不是脸，是**每个槽位的最后一段**——
而它们恰好是这个角色最好认的三样：两颊泥点（`face` 末段）、额角碎发（`hair` 末段）、
草鞋（`clothing` 末段）。旧口径"每槽取前 4 段 / 最多 12 词"，这三段全部被整段砍掉，
所以不是模型不听话，是那三句话**根本没发出去**（12 词是 77-token 的 SDXL 时代定的）。

| 项目 | 旧 | 新 |
|---|---|---|
| 单人的每槽预算 | 4 段 / 12 词 | 5 段 / 18 词（多人仍 4 / 14） |
| 关键标记段（泥点/痣/疤/碎发/草鞋） | 参与预算，超了就丢 | 绕过预算强制补回，每条 2–6 词 |
| `face_marks` 固定标记 | 只认痣和疤 | 加泥点/雀斑/污渍，带 `clearly visible` |
| 单人身份句 | `same face and same hair, detailed expressive eyes` | `identical person, copied from the reference images without redesign: identical facial proportions, identical eye shape and size, identical eyebrows, identical jawline, identical skin tone, identical hairline`（删掉"美化眼"那句） |
| 年龄锚 | 只认数字年龄 | 文字年龄（`young adult`）也进 `who` |
| 负面 | 无肤色/鞋/面料/脸型 | 新 `bible_neg()` 按六层反推：瓷白脸、布鞋、绸缎、披发、尖下巴、上扬怒眉、儿童比例 |
| 首帧景别 | 只有镜头卡的 `medium shot` 一个词，9:16 下被拉成全景 | 与合成图同口径的景别硬约束（头尾各一次 + 负向压全景），中景句**位置中性**：居中占满竖向、膝上裁切 |

实跑（P44 s1 同镜）：`00009` → `00012`（尾段补回，行头全对但仍是全景）→ `00013`（景别成立）
→ `00014`（"头顶靠上边缘"把人挤到左下角，比不写更差）→ `00016` → `00018`（加脸型/眉型负面）：
**发髻 + 额角碎发 + 粗平眉 + 圆方脸 + 麦色 + 两颊泥点 + 褐色粗麻交领短衫 + 褐灯笼裤 + 草鞋**，
与资产板同一套行头、同一张脸。对照图 `docs/screenshots/p44/19_identity_fix2.png`。

残留（据实）：泥点偏"大块脏斑"而非细碎泥点；脸仍比资产板年轻一点点；眼睛略细长。
这三项是同一角色的渲染差，不是换人；再压需要 IPA/锁脸，Qwen 首帧通道没有这条路。

---

## 界面一览（当前版本实拍，2026-12-25 · 十页 + 配置七页全部重截）

截图取自冒烟项目 **P25 玄幻仙侠**（当日唯一跑满资产/首帧/视频/配音/剪辑的项目，页面内容最全）；
同日新建的 **P26 民国悬疑**只跑到资产阶段，页面多为空态，不适合作界面图，它的冒烟过程写在本文件后面的「本轮 #386」章节。

十个阶段一屏一岗，左侧竖排导航即流水线顺序，点哪步改哪步，任何一步都可重跑。

> 截图口径：1600×1000 视口、1.5× 设备像素（成图 2400×1500），本机 Chrome 无头渲染，不经缩放，可直接看清单行文字。

| 阶段 | 界面 | 这一页干什么 |
|---|---|---|
| 🎬 项目 | ![项目中心](docs/screenshots/p25/p25_01_projects.png) | 建项目、选风格，项目卡带题材与一句话描述 |
| 📝 剧本 | ![剧本工作台](docs/screenshots/p25/p25_02_script.png) | 全局风格锁 / 题材词库 / 画幅 / 光影与颜值层；大纲→分集→剧本→结构化拆解，每步可改可重跑 |
| 🎭 资产 | ![资产库](docs/screenshots/p25/p25_03_assets.png) | 角色走「三视图+胸像」21:9 长条设计图；场景/道具走设计板。改提示词、换档位、重新渲染都在这 |
| 🎞️ 分镜 | ![分镜](docs/screenshots/p25/p25_04_storyboard.png) | 镜头卡＝视频的"运动说明书"：首帧/尾帧/视频/质检/超分/转场/重链逐镜可动；顶栏「🎬 集数卡」管片头「第 N 集」与片尾「未完待续/全剧终」（程序画卡面，可一键重画） |
| 🖼️ 画布 | ![无限画布](docs/screenshots/p25/p25_05_canvas.png) | 节点式工作台：拖素材、连线即关系、改参考图不必回分镜页 |
| 🎙️ 配音 | ![配音](docs/screenshots/p25/p25_06_voice.png) | 按角色锁音色、逐句配 TTS，时间轴按镜显示有没有视频 |
| 📤 成片 | ![成片](docs/screenshots/p25/p25_08_export.png) | 拼接 + 混音 + 字幕烧录 + BGM 闪避；一键出 mp4 与 SRT |
| ✂️ 剪辑 | ![剪辑](docs/screenshots/p25/p25_07_edit.png) | 时间线粗剪（入出点/变速/叠化/打点）→ 镜头内关键帧 → 特效层 → 示波器读数 → 覆盖轨（动效贴上画面）→ 代理剪辑 → 预设队列 / 字幕独立导出 / 多序列 → 按工程渲染 |
| 🧠 技能 | ![技能总览](docs/screenshots/p25/p25_09_skills.png) | 47 项内置能力的状态账本：实装 / 边界 / 需依赖 / 默认关，一眼看清哪些在跑 |
| 📡 雷达 | ![研究雷达](docs/screenshots/p25/p25_10_radar.png) | 每天自动抓 GitHub / arXiv / hf-mirror，先跟本程序比，再判可行性，按适配度排序 |

---

## 后台配置（⚙️ 左下角，七个页签各一页）

前四项写 `backend/data/settings.yaml`，音色源写 `backend/data/voice_sources.yaml`，比例锚写 `backend/data/scale_anchors.json`。

### 1. 模型档位
![配置-模型档位](docs/screenshots/p21/p21_settings_1_models.png)

生图 `img_qwen_image`（qwen_image 13.5G/high）· 普通分镜视频 `MiniMax H3 Turbo`（20G，热态 2–4 分钟/条）·
**带参考图 `MiniMax H3 ref2va`**（参考图专用底模，22G，见 [#385](#本轮3852026-12-25分镜默认档定死带参考图一律-ref2va其余一律-turbo)）·
采样模式「标准 flow」+ 位移 8 · 参考生图写实 `img_realvisxl` / 动漫 `img_animaginexl` ·
口型 `vid_talk_infinitetalk` · 放大「自动 ESRGAN 4x」· H3 长边 960 · LTX 长边 768 · 短镜头优先档 3s。
两个视频档的分工：**镜头带参考图 → ref2va；不带参考图 → turbo**，转场镜一律 turbo（参考档没有首尾帧输入）。
配图 `docs/img/ui_h3_ref2va_setting.png` 就是这两个字段当前的样子。

### 2. LoRA 与加速
![配置-LoRA](docs/screenshots/p21/p21_settings_2_lora.png)

LoRA 根目录扫到 **189** 个；步数蒸馏挂 `lightx2v_I2V_14B_480p … rank64`（4 步）；
关闭蒸馏时的采样步数 20；注意力后端 PyTorch SD attention（sage 未装，选了会报错）。

### 3. 任务队列
![配置-任务队列](docs/screenshots/p21/p21_settings_3_queue.png)

显卡任务**串行**（同一时刻只跑一条）；纯 CPU 任务（CPU 抠图 / 音轨识别）走**另一条通道**，
并发上限可调，当前 **1**（本机实测：3 条并发并不比 1 条快，还抢核让进度乱跳）。

### 4. 实物比例锚
![配置-实物比例锚](docs/screenshots/p21/p21_settings_4_scale.png)

**1043** 条常用物品/建筑/人体的真实尺寸区间（ISO 216、GB 458-2013、GB 50096、邮政纸箱规格，
外加从 dimensions.com 逐页抓取的 243 件实物尺寸），
带搜索、类型筛选、每页 100 条；分页口径与「音色源（本地）」同一套：`上一页 / 当前 10 页页码组 / 下一页`
＋右侧「第 X / Y 页 · 共 N 条 · 每页 100 条（已筛选）」，页码组随页码跨段自动推进。
改完回车即落盘，脚本拿它压"道具是不是画大了"。
生成道具板、场景板、角色三视图和全景首帧时，命中条目会把 **cm 边界**直接写进提示词。

**口径：`lo/hi` 一律是"整体最大外形"**（长/宽/高里最大的那条边，不是名字里写的那条边）。
历史条目有一批按宽/深/座高填过（60cm书架填 60、冰箱填宽 55~75、停车位填宽 250），
拿它们跟人比大小会把**正确的画法判成画大了**；#322 已按 src 里写明的规格统一换成最大外形：

![配置-实物比例锚（冰箱按整体高度）](docs/screenshots/p21/p21_settings_4_scale.png)

- 书架 60/80/90/120×30×200 → 198~202（高 200）；冰箱 → 170~190（高）；衣柜 → 180~240
- 鞋柜 60/80×35×100 → 98~102；讲台 → 108~112；文件柜 → 175~185；办公椅 → 107~113
- 洗衣机/洗碗机 60×60×85 → 82~88；60cm 书桌（桌面 60×60、高 75）→ 72.8~77.2；快递袋 32×45 → 43.7~46.4
- 吧凳 → 65~75（座高）；停车位 2.5×5.0m → 485~515（长 5m）；2400 宽双开门 → 233~247
- 单件规格给 ±3% 带宽（不让 QC 把完全正确的尺寸判越界）；本来就是多型号区间的取最大那条轴的上下限；
  场景条目不动（场景量的就是层高/净高）

审计脚本 `backend/tools/audit_overall_max.py` 会把"src 里写了更大那条边、库里却没覆盖"的条目列出来
（明细 `docs/overall_max_audit.csv`），当前 **0 条冲突**；540 条 src 里没写规格的仍在观察名单。

**批量导入**：`+ 新增` 旁边是 `导入 / 导出`——导出 `csv` 可整表改完再导回来（首行表头
`id,kind,zh,en,lo,hi,typ,hint,src`，单位 cm），也可以只喂增量行（不给 id 时按 `en` 首词生成）；
`重建索引` 用于手改过 `scale_anchors.json` 后刷新内存索引。
第 2 批 **112 条**真实规格表（国标件 / 建筑构件 / 电商 SKU / 国风道具）的来源清单见
`docs/scale_anchors_batch2.csv`，生成脚本 `backend/tools/build_anchor_batch2.py`，覆盖：

- **建筑构件**（GB 50096-2011）：楼梯踏步 260/175、扶手 900、阳台栏杆 1050、窗台 900、台面高 850、
  吊柜底沿 1500、油烟机底沿 700、过道净宽 900~1200、室内净高 2400~2900、井盖 600/700、盲道砖 300
- **紧固件**（GB/T 5782-2016 / 6170 / 97.1 / 70.1）：M6~M20 六角螺栓（对边 10/13/16/18/24/30）、
  配套螺母与平垫、ST4 自攻钉、M6 内六角
- **轴承**（GB/T 276）：6200/6202/6204/6206/6208 外径 30~80
- **瓶罐包装**（厂商规格表）：550ml 水瓶 227/64、500ml 罐 168/66、250ml 短罐 92/66、
  250ml 细罐 134/54、500ml/1.5L/2L PET、640ml 啤酒瓶、500/700ml 奶茶杯、500ml 外卖盒
- **家电 SKU**（厂商公开参数）：20L/23L 微波炉、1.7L 电水壶、4.5L 空气炸锅、
  10kg 滚筒 / 8kg 波轮、双门/三门/对开门冰箱、1.5 匹挂机 / 3 匹柜机、16L 燃气热水器、
  嵌入式洗碗机、侧吸烟机
- **国风道具**（宣纸国标 / 工艺行规）：四尺 138、六尺 180、八尺 248 宣纸、9/10 寸折扇、
  团扇、铜钱 24、铜镜、香炉、算盘 330、杆秤、毛笔、砚台、卷轴、竹简、酒坛、油纸伞、斗笠、
  蒲团、木鱼、供桌、博古架、铜壶、火盆
- **城市道路**（GB 5768 / CJJ 37 / GB 50016）：斑马线条纹 450、车道 3500、人行道 3000、
  路灯/电杆 10m、站牌 2.6m、候车亭 5m、邮筒 1.3m、石墩 350、减速带 350、车位 2500、消防车道 4000
- **文具**：中性笔 145、三角板 300、量角器 120、墨水瓶 60（铅笔已在库内，自动跳过重复行）

**第 3 批 12 条：dimensions.com 实测尺寸自建**（`docs/scale_anchors_dimcom.csv`，id 前缀 `dimc_`）

![配置-实物比例锚（dimensions.com 新条目）](docs/screenshots/p21/p21_settings_4_scale.png)

抓 `https://www.dimensions.com/sitemap.xml`（11,495 个 URL，`/element/` 10,304），按关键词白名单
筛出 700 页，解析每页 `meta description` 里成对出现的英寸/cm 整体尺寸，得 515 页可用、**243 件逐件明细**
（`docs/dimensions_com_elements.csv`），再按"≥2 个方向有数 + 落在该类型尺寸带内"过滤、同类型需 ≥2 件、
中位数 2.5 倍去极值，聚成 12 条类型锚（`docs/scale_anchors_dimcom.csv`）：
斗柜 113~167（7 件）、吊灯 54~170.8（5）、搁架 112.1~147（5）、双盆梳妆台 64.1~102.9（4）、
小便器 51.8~97.2（4）、扶手椅 66~90（4）、脚凳 59.2~66（4）、厨房洗手盆 44~56（3）、
户外沙发 210~291.8（3）、单人梳妆台 64.1~122.9（2）、吧台洗碗机 81.4~86.5（2）、户外脚凳 59~77（2）。
脚本：`backend/tools/scrape_dimensions_com.py`（抓页面）+ `backend/tools/build_anchors_from_dimcom.py`
（聚合 / 与现库同名比对）；同类型"实测 vs 出厂"的 Δ 对账在 `docs/dimensions_com_vs_library.csv`。
**口径提醒**：这批取的是"整体最大外形"，出厂老条目多取宽或深，所以冰箱、衣柜、洗碗机、书桌这类
Δ>30% 的行是口径差，不是数据错。

### 5. 服务与路径
![配置-服务与路径](docs/screenshots/p21/p21_settings_5_server.png)

ComfyUI `127.0.0.1:8188` · Ollama `127.0.0.1:11434`（模型 `qwen3.5:4b`，走 CPU）· ComfyUI 安装目录与 `extra_model_paths.yaml`。

### 6. 工作流体检
![配置-工作流体检](docs/screenshots/p21/p21_settings_6_workflow.png)

把 ComfyUI「导出(API)」的 JSON 粘进来或选文件，列出引用的模型 / 采样参数 / 与本机文件逐个核对——
模型改名或换目录导致的"任务莫名失败"基本都能在这里提前发现。

### 7. 音色源（本地）
![配置-音色源](docs/screenshots/p21/p21_settings_7_voice.png)

edge-tts 在线（零显存零费用），**1262 个 · 11 组**（普通话男女、方言、港台、外语…）；
也可切到自建 GPT-SoVITS / OpenAI 兼容 TTS，地址与协议在本页填。
**音色清单**（含积木音色库整批写入的 1248 条本地参考音频）同样分页显示：每页 100 条、
当前 10 页成段、上一页/下一页推进，翻页只重渲染当页，不再一次性铺 1200+ 行。

---

## 流水线总览

| 步 | 页面 | 关键动作 | 主要接口 |
|---|---|---|---|
| 1 | 项目 | 建项目、锁风格与题材 | `POST /api/projects`、`PUT /api/projects/{pid}` |
| 2 | 剧本 | 大纲 → 分集 → 剧本 → 拆解；也可**给一组图直接串成分镜**（每图一镜、图作首帧） | `POST /api/projects/{pid}/outline`、`POST /api/projects/{pid}/outline/from-images`、`POST /api/episodes/{eid}/breakdown` |
| 3 | 资产 | 候选确认 → 实体入库 → 设计图 | `POST /api/projects/{pid}/confirm-candidates`、`POST /api/regenerate` |
| 4 | 分镜 | 首帧 / 尾帧 / 视频 / 质检 + 集数卡 | `POST /api/episodes/{eid}/batch-frames`、`POST /api/shots/{sid}/frame`、`POST /api/episodes/{eid}/cards` |
| 5 | 配音 | 锁音色 → 逐句 TTS → SRT | `POST /api/episodes/{eid}/tts` |
| 6 | 成片 | 拼接 + 混音 + 烧字幕 | `POST /api/episodes/{eid}/export-final` |
| 7 | 剪辑 | 时间线 / 特效层 / 分轨 / 成片 | `POST /api/episodes/{eid}/edl/render`、`POST /api/episodes/{eid}/tracks/export` |
| 8 | 交付 | 剪映草稿 / FCPXML / 分轨 | `POST /api/episodes/{eid}/export-jianying`、`/export-fcxpml` |

每一步都是**幂等**的：已完成的产物不会重做，断了从断点续跑。

工程侧的两份索引（改代码/换机器前先看这两份）：

- **[ComfyUI 工作流清单](backend/workflows/README.md)** —— 35 个工作流模板（资产 / 首帧 / 视频 / 三维 / 口播），
  逐条列出用途、节点数、**依赖的权重文件**、被哪段代码调用。由 `python scripts/gen_workflow_index.py` 从 JSON 里读出，不靠手抄。
- **[Skill 文档索引](docs/skills_index.md)** —— 本程序内置的专业口径落在哪个模块：漫剧专家团队 14 个角色与合规四层依据、
  导演思维/导演执法层、分镜语言、制作五条硬规矩、物理与比例守卫、镜头账本。

---

## 核心能力（按阶段）

**剧本与结构。** 一句话→高概念→分集大纲→标准剧本；内建爆款结构模板（0–300s 八节拍、每 15–20s 必须给新信息）、
实体状态账本（人物手里拿什么、身上几道血，跨镜继承）、十套导演/表演方法论（按镜注入，不堆词）。

**也可以从一堆图开始。** 剧本页 ① 卡片底部「🖼 上传图片」多选一组图（草稿/参考图/自拍照着/上一轮出的图），
点「按图生成分镜」即出**真分镜**：本地视觉模型逐图取证（景别/主体/道具/光影/可拍运动）→ 本地文本模型
把 N 张图串成一集的因果分镜（一图一镜、图号升序）→ 每镜首帧直接用你那张图，`status=first_ready`，
接着批量视频/配音/剪辑/成片全都接得上。全程 Ollama 本地，零 token；4 张图端到端约 75s。
细节与口径见 `docs/image-to-storyboard.md`。

**资产与一致性。** 角色按「角色圣经」六层固化（脸型/发型/肤色/服装/配饰/体态）。
定妆照走 **21:9 三视图 + 胸像特写**（同一块版里四种角度比例统一，修掉了"三视图和特写比例不一致"的老毛病）；
场景/道具仍走设计板（主视图 + 多角度 + 材质与光影 + 平面布局 + 信息栏），并在提示词侧强制比例一致。
服装改到道具板/分镜提示词里控制，表情交给分镜卡，资产板不再兼任表情表。

**角色一致性验收（六帧表）。** 角色卡上「🎞 一致性六帧表」按钮（零显卡、秒级）把
**三视图立绘（0°/90°/180°，补了左视时 +270°）+ 项目里已出的 3 张斜角实拍帧**拼成一排，
每格带 `脸指纹 / 配色距 / 侧脸程度` 读数：全部是现成图、**一次合成都不做**，所以不可能出现
Qwen-Edit 转视角那种半透明重影。缺 270° 时点「◀ 补左视立绘」单独出一张真左视
（交领/右衽不会像镜像那样翻反）。口径、v1/v2 实测与边界见 `docs/costume_and_orbit.md` 的 B3 节。

**角色锚点库。** 每个角色另挂三组各 8 项：**习惯动作 / 常用表情 / 随身配饰**（古今各一套词表，品类互不重复）。
资产页角色卡点「🎭 锚点」即时生成，分镜页「参考溯源」里点一下就挂到本镜——动作→姿态与手部词、表情→面部肌肉词、
配饰→多喂一张参考图。三项可任意交叉（"负手缓行 + 讥诮 + 折扇"），用一句话把同一个角色演成不同状态，
不必为每种状态重做资产。出图通道：表情走 img2img（**init=面部特写，denoise 0.45**），动作/配饰走 edit（image1=立绘、**image2=面部特写**）。

**锁脸口径（衣橱 / 动作 / 配饰锁死面部特写，表情在脸特写上微调）。** 四条链路都先经 `_face_ref_of` 取同一张脸：
优先 `characters.face_lock_path`，没有就从正面立绘用 SCRFD 量脸框现抠一张"头 + 颈肩"4:5 特写（现抠图与既有脸锁
`sim=0.989/0.991`，老项目不重出三视图也能吃到）。口径落到三处：衣橱 edit 通道把脸特写当 image2；动作/配饰 edit
一律带脸特写当 image2（`_lib_prompt` 的 keep 句也从写死沈砚改成只锁五官不变量）；表情直接以脸特写为 init、denoise 0.45。
**代价必须知道**：衣橱 t2i 快档约 1 分钟/张但锁不住脸（禾禾实测 14 岁被画成 20 岁盘发成年人，`sim=0.67`），edit 约 4~5 分钟/套、
8 套 35~45 分钟/角色（冷启动首张另加 4~6 分钟，客户端超时已提到 1800 s）——所以衣橱弹窗给了通道下拉，默认锁脸档。
另修了 edit 通道两类假影：**双层衣服**（正向"旧衣整件消失、只剩一层不透明布"，负向 `two layers of clothing / see-through skirt` 等）
和**参考图泄漏成大头**（image2 是近景脸特写、和全身图不同尺度，2511 会把它拓印成一大团半透明头像——正向明写
"image 2 只作脸部参考、不许画进画面"，负向 `large face in the background / ghost face / collage`）。
修后禾禾 8 套全量重出：**8/8 同一张脸**（同尺度 `sim` 0.49~0.80），假影从"一大团人头"降到"淡灰水痕"，
宗门/寝衣/厚裘三张边缘仍有淡影。逐张见 `docs/img/_wardrobe_lock8.png`。
已知未解：动作通道仍有左侧雾状重影人形；衣橱词表 `daily` 写的是长袍，与立绘「斜襟短衫 + 长裤」不同形制，锁脸后形制按词表走。

**手动上传 + 手动锚点（#422）。** 三类资产都能自己上传设计图（png/jpg/webp，多选，单张 ≤24MB），
落进 `projects/<pid>/uploads/` 并登记成该实体名下的资产图；上传完点缩略图即可 **⚓ 设为锚点**，
之后分镜首帧优先引用它——角色锚点写在 `characters.face_lock_path`（脸参考第一优先档）、
场景写在 `scenes.anchor_path`（首帧 img2img 的环境底）、道具写在 `props.anchor_path`（`_prop_anchor` /
`_prop_main_ref` / `_prop_init_image` 都先读它）。角色锚点若被检出多张脸会给出提示：多人的图会把版式一起带进首帧。
入口在资产卡左下「⚓ 锚点/上传」，面板里可看全部可选图、切换锚点、解除锚点、删错图（删到锚点会自动解链）。

两条使用口径就写在伸手可及的地方（#423）：资产卡按钮的悬停提示按类型分三句（角色"建议单人正脸/半身"、
场景"建议整张环境图、带标注栏的设计板会把版式带进首帧"、道具"建议干净主视图"）；锚点面板里
「⬆ 上传设计图」正下方固定一行「💡 取图建议」，标题下方一行写"设成锚点后到底影响哪些镜头"
（角色=统一这张脸 / 场景=首帧环境底 / 道具=参考图+物件镜 init）；角色锚点被 SCRFD 数出多张脸时，
面板上方弹出橙色「⚠ 这张图里检测到 N 张脸……」并**留在面板里**直到换图或解除，不再只是一闪而过的状态文案。

**服装拆解卡（B1，前端入口 #423-①）。** 把角色的「服装」从一句自由文本（`clothing: 浅灰长衫`）拆成
**11 个必满足部件**：形制 / 领型 / 袖型 / 下装 / 鞋 / 材质 / 主色 / 辅色 / 纹样 / 配饰 / 禁止（时代错位清单），
存在 `characters.prompt_json.costume_card`。有卡之后，提示词取"部件拼接句"而不是一句概述、负面词自动带上这张卡的
错位清单、验收能写成"袖型=窄袖，卡面要求宽袖 → 不符"——这是"形制漂移"的地基：没有卡，领型和鞋每镜都会被重新设计。
入口在资产页「角色（N）」右侧 `🧵 服装拆解卡`：每角色一行折叠卡（`已建卡` / `无卡·走老口径` / `缺 N 项` /
`已读立绘校正` / 模型名），展开是 11 行部件表；卡面与立绘不一致时给橙色条逐项写「设定 X → 图中 Y」。
只调本地 LLM、**不进出图队列**，实测约 10–40 秒/角色（有正面立绘时会多读一次图，可见项以画面为准）。
改完卡面要对已写镜头生效，去分镜页点「重算提示词」；下次拆解新集会自动带上。老项目没卡时一切照旧。

**顺带补齐衣橱 / 锚点库（#424，默认关）。** 衣橱 8 套、锚点库三类各 8 项都是**手动**才跑，容易忘。
剧本页「⑤ 拆解候选确认」多一行 `☐ 顺带补齐 衣橱 8 套 + 锚点库`，勾了才烧那约 3 小时/角色
（**实测 8G 卡：衣橱 edit 8 套约 35 分钟；习惯动作 / 道具配饰每类约 45 分钟；常用表情约 15 分钟**，
所以三个子勾分别标「≈45 分 / ≈15 分 / ≈45 分」，选习惯动作 / 常用表情 / 道具配饰，一个都不勾就只补衣橱）。
实现上是**追加一条排在资产任务之后的队列任务**
（`asset_extras`）：衣橱与锚点库都要读角色刚出好的正面全身立绘 + 脸锁，而确认候选那一刻资产图还在 ComfyUI
排队里——任务按入队顺序抢 GPU 串行锁，"后入队"天然等于"资产出完再补"。缺什么补什么（衣橱/锚点库都先求差集），
没有正面立绘的角色会被跳过并写明原因（"资产图没出成，先修资产再补"），任务取消即刻中断。

**表情公式库（#382）。** 另备一份《AI 人物表情提示词公式》59 条（七类，每条中文原文 + 英文肌肉串）
+ 11 条通用光影词，**手动点名**用：分镜「🎬 动作」面板的表情字段下可直接挑一条填进去，
资产页锚点弹窗里可「按条出图」（存成独立一类，不占那 8 项）。它与自动注入的 10 档微表情分工明确——
自动档管"每镜都塞一点"，公式库管"这一镜要演清楚"。

**提示词引擎。** 风格词库（40 种预设）× 题材词库 × 阶段负面基线，双层正交叠加；按模型家族换方言（Qwen / H3 / WAN）；
去重瘦身按 token 预算裁切；风格锁前置，物理守卫（雨、火、接触、光照）后置注入。

**首帧。** 主链路 Qwen（文生图 / 首帧编辑档 2511）。多人镜先出单人再合成；
有场景资产图时走 img2img（denoise 0.92）承接构图；一致性靠「脸锁 + 立绘 + 场景 + 道具」多参考分工，而不是一句"要像"。

**镜头账本（结构校验）。** 拆镜时模型同时声明三件事：**依赖哪几镜先成立**、
这一镜要让观众**看见什么证据**、这一镜的**景别硬限制**。三者落在旁挂表 `shot_ledger`
（主键 `(episode_id, idx)`，重拆后自动对上，不动 `Shot` 表结构），由一个**零 LLM** 的
`shot_guard` 做九项结构判定：依赖自环 / 依赖不存在 / 依赖成环 / 顺序违规 / 景别限制被违反 /
目的镜没写证据 / 承接断链 / 道具凭空出现 / 生成前置闸。它只报告不改写——程序替模型补一个
依赖，只会把"这一刀本来就没理由"掩盖成"看起来合规"。视频队列按账本做**稳定拓扑**排序
（无依赖声明时行为完全不变，剪辑顺序永远是镜号序）。

**质检（QC）。** 视觉模型（`qwen3-vl:2b`）按镜头卡逐项打分：人数 / 景别 / 道具 / 伪字与载体 / 多余物 / 动作 /
道具比例 / 身份 / 画风 / 姿势解剖 / 分格 / 手部关键点。失败项翻成**定点修复动作**（`prop_boost` / `neg_boost` /
`frames_boost` / `reseed` …），而不是一律换种子重掷。

**集数卡（片头 / 片尾）。** 每集自动带两条**真分镜**：`idx=0` 的「剧名 / 第 N 集 / 集名 / 共 M 集」，以及 `idx=max+1` 的
「未完待续 + 下集提示」或「全剧终」。卡面用 PIL 画（不经过扩散模型——模型写中文必糊成伪字），文案改完点分镜页顶栏
「重画卡面」即换新；因为是分镜而不是贴片特效，时间轴、字幕、混音天然对齐。非末集/末集按"本集 idx 是否为项目内最大 idx"
自动判定，补新集后旧卡会自动从「全剧终」改回「未完待续」。

**视频。** H3 Turbo（20G，带原生音频）/ WAN2.1 480P / WAN2.2 首尾帧 Q4 / LTX-2.3 distilled / 无限时长口型；
镜头间"向后重链"用上一镜尾帧接下一镜首帧；H3 Fun-ControlNet 可用 Previz 深度序列做相机控制。

**配音与成片。** edge-tts 逐句合成并落 `final_ep{eid}.srt`（时间戳），旁白与角色分轨；成片拼接 + 四轨混音
（台词 / BGM / 音效 / 环境音）+ BGM 节拍对齐 + 台词闪避 + 字幕烧录；GFPGAN 人脸修复可在首帧与成片两处开启。

**剪辑与交付。** 时间线粗剪（入出点 / 整镜变速 / 镜间叠化 / 手打标记）→ 镜头内关键帧（推拉 / 位移 / 压暗，`kf[]` 翻成
`zoompan` + `geq`）→ 特效层（LUT、颗粒、暗角、Bloom、转场、音床、片头尾卡、RIFE 插帧、音效点、Real-ESRGAN ×2）
→ 示波器读数（直方图 / 波形 / 矢量图，单镜或整集体检）→ 覆盖轨（动效贴纸压到画面上，落点改了只重跑这一段）
→ 分轨导出（整体 / 按镜批量两种口径）→ 剪映草稿与 FCPXML（**FCPXML 按剪辑工程导**：入出点、变速、画幅随 EDL，
**配音逐句进 `lane="-1"` 音轨**，叠化与 QC 未过镜头落成标记）→ 交付侧（代理剪辑 540p / 七档预设队列 /
字幕独立导 SRT·ASS / 多序列拼跨集预告）。

**研究雷达。** 每 24h 抓 GitHub / arXiv / hf-mirror，三源去云去收费后，**先跟本程序现有实现逐条对照**，
再写技术可行性判定与优劣势，最后按**适配度**排序（旧总分降为第二键）。程序不改自己的代码，只出建议，采用/搁置由人拍板。

---

## 安装与启动

### 环境要求

- Windows 10/11（本机实测 Win11；Linux 亦可，脚本需换成等价命令）
- Python **3.13**（`backend/.venv`）、Node 18+（`frontend`）
- **ComfyUI**（出图出片，默认 `127.0.0.1:8188`）——见下方「ComfyUI 安装与关联」
- **Ollama**（出文：大纲/剧本/拆解/质检，默认 `127.0.0.1:11434`）——见下方「Ollama 安装与关联」
- ffmpeg 完整版（需带 libx264 与 eq 滤镜）：`DRAMA_FFMPEG` 指定，否则依次找 `D:\WFMJ\tools\ffmpeg\bin\ffmpeg.exe` → PATH → ComfyUI 自带那份（裁剪版，缺 libx264/eq，成片会失败）

### ComfyUI 安装与关联

**程序不内嵌 ComfyUI**，只当客户端：把 `backend/workflows/*.json` 里的 API 格式工作流改好节点参数，
POST 到 `/prompt`，再轮询 `/history` 取产物。所以「装好它 + 让它看得到权重」两件事必须手动做一次。

**1. 地址与目录（都能用环境变量覆盖）**

| 配置 | 环境变量 | 默认值 |
|---|---|---|
| 服务地址 | `DRAMA_COMFYUI_URL` | `http://127.0.0.1:8188` |
| ComfyUI 根目录 | `DRAMA_COMFYUI_DIR` | `D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI` |
| ComfyUI 的 python | `DRAMA_COMFYUI_PYTHON` | `<根目录>\ComfyUI\.venv\Scripts\python.exe` |
| 额外模型路径 | `DRAMA_EXTRA_MODEL_PATHS` | `D:\Comfy-Desktop\extra_paths.yaml` |
| input 共享目录 | `DRAMA_COMFYUI_INPUT_DIR` | `D:\Comfy-Desktop\ComfyUI-Shared\input` |

也可以在界面里改：**⚙️ 配置 → 服务**（`comfyui_url` / `comfyui_dir` / `extra_model_paths`）。
程序会用它拉起 ComfyUI（`adapters/comfy_supervisor.py`，`watchdog.ps1` 也每轮探活），
启动参数固定为：`ComfyUI\main.py --enable-manager --extra-model-paths-config <extra_paths> --user-directory <根目录>\ComfyUI\user`。
配置里把 `accel.attention` 改成 `sage` 会追加 `--use-sage-attention`——**前提是已装 `sageattention` 包，否则 ComfyUI 起不来**。

**2. 权重放哪**

- `backend/data/models.yaml`（从 `models.example.yaml` 复制一份）记录**文件名 + 预估显存 + 档位**，程序只传文件名不传绝对路径；
- 权重文件本身不入库，放在 ComfyUI 能看到的目录（本机是 `D:\Comfy-Desktop\ComfyUI-Shared\models`），
  再用 `extra_paths.yaml` 挂给 ComfyUI——照抄 [docs/extra_paths.example.yaml](docs/extra_paths.example.yaml) 追加即可；
- 文件名必须和 `models.yaml` 的 `weight` 完全一致，否则出图报 `Value not in list: unet_name: 'xxx'`；
- 换机器时先看 [工作流清单](backend/workflows/README.md)：每个工作流用得着哪些权重文件都列在「权重文件」那一列。

**3. 必需的自定义节点**

下面这些不是 ComfyUI 核心，缺了对应工作流直接红：

| 节点包 | 提供的关键节点 | 用在哪 |
|---|---|---|
| ComfyUI-Manager | —（启动参数 `--enable-manager`） | 缺失节点一键补装 |
| ComfyUI-GGUF | `UnetLoaderGGUF` | Qwen-Image 的 `Q5_K_M.gguf` 档 |
| ComfyUI-WanVideoWrapper | `WanVideoModelLoader` / `WanVideoSampler` / `WanVideoImageToVideoMultiTalk` / `MultiTalkWav2VecEmbeds` | Wan 2.1/2.2 图生视频、口播 |
| ComfyUI-piFlow | `pi-Flow Scheduler` / `WanFlowVelocity` / `Load LakonLab Adapter` | pi-H3 的 `pi2` / `pi4` / `r2v` / `retake` 四档 |
| MiniMax H3 节点（本机用的是 `ComfyUI-MiniMaxH3-Easy` 一族） | `MiniMaxH3ImageToVideo` / `MiniMaxH3ReferenceToVideo` / `MiniMaxH3FunControlNetApply` / `MiniMaxH3SigmaShift` / `H3Retake` / `DWD Decode` | H3 主力视频档、Retake、r2v |
| ComfyUI-RMBG | `BiRefNetRMBG` | 抠图 / 去背景 |
| comfyui_controlnet_aux | `DepthAnythingV2Preprocessor` / `OpenposePreprocessor` | 深度与姿态约束 |
| ComfyUI-VideoHelperSuite | `VHS_LoadVideoPath` | 视频抽帧、尾帧续写 |
| ComfyUI-Easy-Use + comfyui_ipadapter_plus | `easy ipadapterApply` | 场景/首帧的参考锁风格 |
| ComfyUI-SeedVR2_VideoUpscaler | `SeedVR2*` | 成片超分 |
| ComfyUI-Hunyuan3DWrapper | `Hunyuan3Dv2Conditioning` / `VoxelToMesh` | 图生 3D 白模（比例校准） |
| ComfyUI-SAM3DBody | `SAM3DBodyProcess` / `LoadSAM3DBodyModel` | 人体 3D 参考 |
| ComfyUI-LTXVideo | `LTXVImgToVideoInplace` / `LTXAV*` | LTX-2.3 备选视频路线 |
| RES4LYF | `CFGOverride` / `ManualSigmas` | 采样参数覆盖 |
| **本仓库自带** `backend/workflows/custom_nodes/drama_flow_sampling` | `drama_flow_sampling` | 复制到 `ComfyUI/custom_nodes/` 后重启 |

其余节点（`KSampler` / `VAE*` / `SaveImage` / `SaveVideo` / `CreateVideo` / `LoadAudio` / `Flux2*` …）都是 ComfyUI 自带；
版本太旧会缺 Flux.2 / LTX 的新节点，建议跟着 ComfyUI 主线更新。
一次装齐之后用 **⚙️ 配置 → ComfyUI →「工作流导入与体检」** 自检：把导出的 API JSON 粘进去，
它会列出引用的模型与节点、并和本机文件逐个核对（`workflow_import.py`）。

### Ollama 安装与关联

**1. 装完拉模型**

```powershell
# 装好后默认就在 127.0.0.1:11434；确认活着
curl http://127.0.0.1:11434/api/tags

ollama pull gemma4:e4b    # 唯一文本档：大纲 / 本集剧本 / 结构化拆解 / 切镜 / 短翻译（30~87 tok/s）
ollama pull qwen3-vl:2b   # 首帧质检的视觉模型（对照镜头卡看画面）
# qwen4:35b-a3b-iq2xs 不在这里 pull——它是 GGUF 手动导入的可选档，见 docs/qwen4_35b_a3b_eval.md
```

**当前只留 3 个（2026-12-28 第二次收敛，从 7 个砍到 3 个）**——程序只认 `/api/tags` 里真实存在的模型，
`prior` 链里写了但没装的会被自动跳过，所以清单保持"少而够用"：

| 模型 | 体积 | 谁在用 |
|---|---|---|
| `gemma4:e4b` | 6.6GB | **唯一文本档**：script / breakdown / plan 三角色 + repair（JSON 修补、中文动作句→英文合成指令） |
| `qwen3-vl:2b` | 1.9GB | 首帧质检 + 图片分镜取证（唯一视觉档） |
| `qwen4:35b-a3b-iq2xs` | 24GB | **script 第二档**（手动钉才用，见下） |

`qwen4:35b-a3b-iq2xs` 只在「分集大纲 / 本集剧本」这条链的尾巴上，
默认仍走 `gemma4:e4b`；要"写得像人一点"就在配置页「剧本模型」下拉里钉死它，写完再切回默认。
代价（纯 CPU 档实测）：剧本 1400 字约 98s（gemma 10s 级）、大纲 6 集约 120s。
**拆解 / 切镜故意不加它**——同一套题它要 3306s，gemma 832s（3.97 倍）。详见 `docs/qwen4_35b_a3b_eval.md`。

已清掉的 8 个：

| 删掉 | 体积 | 依据 |
|---|---|---|
| `qwen3-vl:8b` | 6.2GB | 8G 卡上一张图 10 分钟，`qc_model` 已钉 2b |
| `deepseek-r1:8b` | 5.2GB | chat 模板坏、180s 零输出，代码里已标 `CHAT_BROKEN` |
| `qwen3:8b` | 5.2GB | 只出现在"16G 卡再试"的注释里 |
| `qwen35-8k` | 3.3GB | 评测用的 8k ctx 变体，代码零引用 |
| `deepseek-r1:7b` | 4.7GB | 4.17 tok/s、12 镜长 JSON 跑不完，任何链路都不会选它 |
| `qwen3.5:2b` | 2.7GB | repair 第三顺位，前面已装就永远轮不到 |
| `gemma4:e2b` | 4.6GB | 唯一职责是 repair 档（**这个角色从来没有调用点**）；qc 换它会系统性误杀，已在 2026-12-28 收敛时移除 |
| `qwen3.5:4b` | 3.3GB | 只剩 `_zh_to_en` 一处硬编码依赖，实测 gemma4:e4b 翻译更好（热态 0.3~0.4s/条），改走 repair 档后移除 |

> 关于「本地跑 Gemini」：Gemini **没有开源权重**，本地能跑的 Google 系只有 Gemma，
> `gemma4` 就是它的新一代（见 `docs/local-llm.md`）。DeepSeek 系在 8G 卡上不划算——
> `deepseek-r1:8b` 的 chat 模板在本机 Ollama 下直接挂死，`7b` 能跑但只有 4 tok/s，两档都已删除。

**2. 怎么和程序关联**

| 配置 | 环境变量 | 界面位置 | 默认值 |
|---|---|---|---|
| 服务地址 | `DRAMA_OLLAMA_URL` | 配置 → 服务 `ollama_url` | `http://127.0.0.1:11434` |
| 文本模型 | — | `ollama_model` | `qwen3.5:4b` |
| 质检视觉模型 | — | `qc_model` | `qwen3-vl:2b` |
| 上卡层数 | — | `ollama_num_gpu` | 留空（Ollama 自动分层）；填 `0` = 纯 CPU |
| 分角色模型 | — | `llm.script_model` / `breakdown_model` / `plan_model` / `qc_model` / `repair_model` | 留空 = 自动按显存与实测分选（见 `docs/local-llm.md`） |
| 选型黑名单 | — | `llm.ban` | 留空；逗号分隔的模型名，自动选型永不选 |

`ollama_model` 改了**立即生效**（每次调用都读后台配置），不用重启后端；`ollama_url` 改完要重启后端。

**3. 程序内部对 Ollama 的用法（决定了你该怎么调它）**

- 走 `/api/chat`，`stream=false`、`keep_alive=2m`（不长期占显存）、`num_ctx=8192`、`think=false`
  （qwen3 的思考通道整段吞掉输出预算，老版本 Ollama 不认 `think` 会自动降级重试）；
- 输出预算按任务给（拆解要出 12–25 镜 JSON，给 `num_predict=12288`），超时按预算自适应（600–3600 s）；
- 首 token 卡死时踢掉僵尸 runner 重试一次，并给 system 挂 `/no_think` 软开关；
- **它和 ComfyUI 抢同一张卡**：提交前会先让 GPU（`_comfy_yield`），长视频排队时也会暂停文本任务。
  8G 卡上要跑视频，建议先 `ollama stop qwen3.5:4b` 把显存让出来；
- 现场踩过的坑：Ollama 0.40 在部分驱动上拉 `llama-server` 直接崩（`CUDA error: device kernel image is invalid`），
  把 `ollama_num_gpu` 填 `0` 走纯 CPU 就能让剧本/拆解这些文本环节先跑通。

### 首次安装

```bat
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

cd ..\frontend
npm install
npm run build
```

### 启动

```powershell
# 一键：起后端 + 起 ComfyUI + 打开浏览器
.\start.ps1

# 或分别起
cd backend; .venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8766
```

前端开发模式：`cd frontend; npm run dev`（生产用 `npm run build` 后的静态产物，后端直接托管）。

### 本地编码 Agent（Codex CLI / Claude Code）

评估过、**未采用**：两家都要付费额度（订阅或 API 计费），按本项目"要额度就卸载"的口径已全部卸载、
PATH 已还原。实测数据与卡点（包括"为什么接不了本机 Ollama"）留档在 `docs/local-agents.md`。
仓库里的 `AGENTS.md`（环境硬事实 / 接口速查 / 改卡三铁律）与 `CLAUDE.md` 保留——对任何编码 Agent
都是有用的上下文。

### 常驻与自启

- `watchdog.ps1`：后端进程被杀死/崩溃后自动拉起（约 10–50 秒），状态写 `_watchdog.log`
- `scripts\run_backend.vbs` / `run_comfyui.vbs`：Windows 登录后静默后台启动
- `start_comfy.ps1`：单独起 ComfyUI（含端口与显存参数）
- `stop.bat`：两头一起停

### 任务状态语义

| 状态 | 含义 | 该做什么 |
|---|---|---|
| `running` | 正在跑 | 等，或看进度文案 |
| `pending` | 排队（显卡串行，前面还有几条） | 等；待办里的"前面还有 N 条"是**创建时**快照 |
| `paused` | 手动暂停 | 「继续」从断点跑 |
| `interrupted` | 服务重启/断电打断 | 「继续」直接续跑（不是失败） |
| `failed` | 真失败，带错误 | 「重试」；同一参数重试仍失败就查 `_server.err.log` |

---

## 本轮（#P44-续，2026-12-29）文本上限自动续写：三处上限，三种接法

用户口径原话：「增加如遇到模型提示词文本上限，在新的里面自动续写功能」。追问后确认指"全部"，
于是三处上限都做了 —— 它们长得完全不一样，接法也必须不一样。三处都是**撞上限才动**，
没撞上限的请求行为与改前一致。

| 上限 | 表现 | 接法 | 开关 |
| --- | --- | --- | --- |
| LLM 输出被截断 | 输出断在半句，`done_reason=length` | 尾部 1500 字当 assistant 前缀，在新请求里接着写，重叠剪裁拼接 | `llm.auto_continue` / `continue_rounds` |
| LLM 输入装不下 | Ollama 直接 400，或尾部被静默截 | 切最长段落成 2–8 段分别处理，再合并成一份 | `llm.auto_chunk` / `input_budget_ratio` |
| 生图提示词超编码器上限 | 后半段静默丢弃，图里表现为"要求的细节没出现" | 前段进编码器 1、续段进复制出的编码器 2，`ConditioningConcat` 拼正向 | `img.prompt_token_budget` / `prompt_tail_concat` |

新模块 `backend/app/prompt_budget.py` 负责估算与切段（中文 0.95 token/字、英文 1.35/词、
数字 1.0/位），切段口径跟着提示词写作顺序走：**画风→景别→主体→场景留在前段**，
站位 / 手部 / 光线 / 质感这些"补充说明"进续段。

### 实测数字（都是本机真跑，不是估算）

- **输出续写**：gemma4:e4b，`num_predict=120` 强制撞上限，同一提示词
  关 146 字 / 16s → 开 545 字 / 39s（`[续写] 第 1~3 轮 +136/+127/+137 字`）。
- **输入分段**：5321 字名册 + `num_ctx=4096` → 切 3 段 + 合并，43s 出结果。
- **生图续段**：P44 s11（多人合成镜）提示词 878 token → 前段 388 / 续段 490，
  `节点 24→25，改接 2 处正向引用`（KSampler 与 NAGuidance 的正向）；单人镜前段仅 200–380 token，
  不触发 —— 这解释了为什么这条功能"平时看不见"。

### 三个踩过的坑（都写进 CHANGELOG 了，这里只留结论）

1. **估算低估 30% 会让分段完全不触发**：首版 0.75 token/字 + 数字按"词"算，5321 字估成 2646
   （实际 ~4200），请求被 Ollama 400 打回。改 0.95/字 + 数字 1.0/位后才是 4577。
   估算宁可高估 —— 高估只是多切一段，低估是整条请求失败。
2. **生图续段必须在"正向拼装完成之后"切**：`shots.image_prompt` 落库 2280 字符，
   运行时注入风格锁 / 场景词 / 站位 / 人体约束 / 族尾锚之后实际发给编码器 4068 字符。
   第一版写在 dedupe 之后，等于拿半截字符串判断要不要切，`[续写]` 一次都没打出来。
3. **`ConditioningConcat` 会把自己改接成自引用**：拼完那轮"把引用 `[enc,0]` 的节点改接 `[cat,0]`"，
   把新节点的 `conditioning_to` 也改了 → ComfyUI 400
   （`ConditioningConcat：25 (ConditioningConcat) -> 25 (ConditioningConcat)`），整镜回退成左右拼接。
   改接时跳过新加的两个节点即可。

### 口径边界（照实写）

分段是 map-reduce，**"逐段提取 / 概述 / 改写"没问题，"全量统计"会漏**：同一份 200 人名册问
"扫地 / 看火各多少次"，真实各 40，分段合并答 36 / 30。长清单类任务要么调大 `num_ctx`，
要么把统计口径写进每一段的指令里。

配置入口：配置页 → 「模型」→「文本上限自动续写」，6 个开关都即时生效。

## 本轮（#P44，2026-12-29）3D 国风 · 玄幻仙侠喜剧 60 集立项与冒烟：把"性别"从模型手里夺回来

用户要求：跑一个 **3D 国风 + 玄幻仙侠 + 搞笑** 的项目，**60 集 × 每集 1 分钟**，剧情原创、无版权风险；
跑链路查问题并修，逐页截图（含后台配置），更新文档后推 GitHub。

项目 **44**（`3D国风-玄幻仙侠搞笑-60集`，`guofeng_3d` + `xuanhuan_xianxia`，9:16）已落地，
60/60 集大纲、ep1–ep3 剧本、ep1 拆解（24 镜）与 8 个资产全部生成完毕。这一轮真正值得记的是**三条缺陷**，
按"越往下越贵"排：

### 一、最贵的一条：主角被写成女性 —— 而"改提示词"根本不生效

剧本里陆小满是十九岁男杂役，台词里明确写"他"。拆解尾段的槽位补全给出的却是
`identity: female, young adult, outer disciple servant` / `hair: simple braid`。
三视图、首帧、视频全跟着变成女弟子 —— 而且这错**不可局部修补**，只能整集重出。

第一次修：在 `_PREFILL_RULES["character"]` 前面加"性别必须先判后写，禁止默认 female"，给出人称判据；
`generate_outline` 的角色 brief 也硬性要求"男，XX岁，"开头。改完重启、重跑拆解（task 92），
**只用了 5 分钟就 done，而结果仍是 female** —— 这一步很值：它说明"命中缓存"不是唯一解释，
本地 4B 级模型面对中性名字（陆小满 / 林安 / 小满）就是稳定猜女性，提示词写得再狠也只当建议。

真正的修法：**性别由剧本原文判定，不由模型猜**（`script_service._gender_evidence`）：

| 步骤 | 做法 |
| --- | --- |
| 取证据 | 扫全项目 `episodes.script_text`，只取**包含该角色名的那一行**，数男向词（他/少年/师兄/汉子…）与女向词（她/少女/师姐/女子…） |
| 判定 | 男向 > 女向 → `male`；反之 `female`；平手返回空串，交回模型 |
| 落盘 | `_force_gender()` 把 identity 首词改写、清掉与性别冲突的发型词（male 遇 `braid/bun/hairpin` → `short black hair, roughly tied back`） |

实测：`陆小满 male / 裴照 male / 苏见月 female`，重跑 ep1 拆解后 `identity`、`hair`、`_char_looks` 三处同步为 male，
出图终于是十九岁男杂役。这条口径对所有题材都成立，不是国风专用补丁。

### 二、第二贵：性别对了，脸还是小生的 —— 3D 底模的"默认脸"

性别改对后，苏见月（`female, senior disciple`，正向已有 `beautiful woman, delicate refined facial features`）
出图仍是与男主几乎同款的小生脸：同眉骨、同下颌、同肩宽。原因是槽位里的
`oval face, sharp features, stern expression` 加上"senior disciple"，把整张脸推向中性，
而**正向没有任何"女性骨相"的硬词，负向也没有"男性特征"** —— 只写 `female` 等于没写。

修法（`style_presets`，双向钉）：

- `GENDER_CUES`：female → `female face, soft rounded jawline, delicate cheekbones, slender feminine figure, narrow shoulders, female body proportions`；male → 镜像一套（方下颌 / 平胸 / 宽肩 / 男性体型）。
- `GENDER_NEG`：female 的负向点名 `male, boyish face, masculine jaw, beard, adam's apple, flat chest, broad shoulders`；male 反向点名 `feminine face, breasts, makeup, long eyelashes`。
- 接线三处：`character_view_prompt`（紧跟 identity，权重够高）、`assemble_character_design_prompt`（人物设计图）、
  角色视角生成的负向（`asset_service` 视图循环里叠加）。

复核：用新口令重出苏见月（task 102），面色、眉形、下颌、肩宽全部转向女性，与男主不再是同一张脸。

### 三、顺手一条：`wearing ledger book` —— 配饰槽被当成衣服穿

配饰在提示词里的固定前缀是 `wearing `，遇到"账簿 / 玉碟 / 扫帚"这类手持物就成了"穿着账簿"。
改成中性前缀 `accessory: `，正向下手物不再被当成衣物。

### 四、首帧质检把"扫地"判成"拍错事" —— 道具被使用≠动作不符

ep1 s1 卡写"陆小满的双手握住扫帚柄，扫帚的刷毛接触石板地面"，出图是对的（蹲着握帚扫地），
但质检判 `content` fail：VL 复述成"女孩蹲着扫地，朝向远处山峦"。原因在判据实现——
"握"（抓组）与"扫"（不在近义动词表）不同组，2-gram 也不命中（"扫地"与"扫帚"不共享二连），
于是"一个二元片段都不重合"成立，直接判死。而判死会触发 `qc_retry=1` 的**重出**，
单镜从 8–10 分钟涨到 20 分钟以上 —— 假 fail 在这条链上是"按分钟计价"的。

修法：`frame_qc._prop_use_hit()` —— 卡里点了某件道具（道具名出现在动作句里），
画面描述里出现该道具名或它的使用动词（扫/擦/拖/掸/挥/捧/托/握/提/背/推/读…），即认作同一件事，
记 pass 并写明"画面在正确地使用道具（扫帚）"。

### 五、60 集大纲：四次迭代才收满，代价记在这里

| 轮次 | 参数 | 结果 | 结论 |
| --- | --- | --- | --- |
| 1 | 原始 prompt | 60/60，但 ep23 起从"抢灵果 / 御剑科目三"漂成"维度坍塌 / 共振频率 / 熵增"；标题重复（ep37 与 ep60 同名）；人物表断在"佩剑名"半句 | 缺**喜剧基调锁**与长度硬指标 |
| 2 | 加基调锁 + `num_predict=4096` | 抽象科幻词清零，60/60，但 31–60 集标题全是「膳堂的X与灵田的Y」模板 | 缺标题查重 |
| 3 | 加 150–300 字硬指标 + 标题查重（LCS≥5 + 去场景词比对） | **只收到 29 集**（7 轮） | 查重过严，主动取消 |
| 4 | 查重放宽到 LCS≥7 / 核心词≥6，轮次上限 `max(12, (n//6)*3)` | **60/60，约 30 分钟**（约 2 分钟/批 6 集），summary 499–691 字 | 可用 |

遗留（未解）：11–56 集标题仍是"地点 + 物件"变体（「山门阵法的失控」「灵田的青砖陷阱」换词），
再改一轮要重跑 30 分钟大纲，等用户拍板。

### 六、成本实测（8G 卡，Qwen-Image 13.5G + 自动质检）

| 环节 | 实测 |
| --- | --- |
| 60 集大纲 | 约 30 分钟（4 轮合计约 2 小时） |
| ep1 拆解 | 首轮约 23 分钟；改 prompt 后重跑 5 分钟（命中 `data/llm_cache`，**改 prompt 不会重算**，这是判断"修没生效"的关键） |
| 角色三视图 + 面部特写 | 约 9 分钟/角色（3 视角 + 裁胸像重绘 + 拼版） |
| 场景设计图 | 约 5 分钟（主视角 + 第二角度 + 顶视布局 + 材质） |
| 道具设计图 | 约 2.5 分钟/件（主视 + 多视图 + 材质） |
| 单镜首帧（含质检） | 约 8–10 分钟/镜 → **一集 24 镜约 3.5–4 小时** |

### 七、版权合规

创意里写明全剧人名 / 门派 / 法宝 / 地名全部原创；对 60 集标题 + 梗概做关键词扫描
（诛仙 / 斗罗 / 斗破 / 凡人修仙 / 仙剑 / 花千骨 / 三生三世 / 陈情令 / 庆余年 / 原神 / 阴阳师 / 狐妖 /
哪吒 / 西游记 / 封神 / 蜀山 / 青云 / 唐门 / 鬼吹灯 / 盗墓 / 金庸 / 古龙 / 霸道 / 总裁 等）**0 命中**。
逐集人工审读还没做。

### 八、界面截图

本轮十页 + 后台配置七页全部重截，落在 `docs/screenshots/p44/`（`01_projects` … `10_radar`、`11_cfg_models` … `17_cfg_voicesrc`）。

### 九、第五处缺陷：卡写「低头看地面」，出图是「回头看向镜头」

s2 的镜头卡是「陆小满的头部向下倾斜，目光朝地面」，出图却是男孩侧身回头、直视镜头——
近景 / 中景只要画面里有一张正脸，底模就把视线默认交给观众（证件照惯性），
卡里的视线指令被当成氛围词吞掉。质检把这条判成 `content` fail 是对的（这一帧确实没拍镜头卡写的事）。

修法在 `backend/app/services/shot_service.py`：

- 新增 `_gaze_down(shot, prompt)`：只认**明确的向下视线**（低头 / 垂下眼 / 目光朝地面 / 盯着手 / 俯视 / looking down / eyes down …），
  并且遇到「抬头 / 望向天空 / 眺望 / looking up」之类直接返回 False——那一族本来就要看别处，不该被压。
- 在首帧负向组装处（`_action_tokens` 之后）补一支：命中则叠加
  `looking at the camera, eye contact with the camera, facing the camera, head raised, chin up, looking up, posing for the camera, portrait pose, staring at viewer`。
- 单测三条：低头卡 → True；抬头卡 → False；进门卡 → False。

同一批里 s2 还带一个手部尺度问题（左手比头还大，`hand_qc` 已判出），属于已知的手部老账，不在本轮修。

### 十、还没解决的（留给下一轮，不装作已经好了）

- ~~**服装颜色漂移**：角色板是褐色麻袍，s1 首帧出成米白上衣。~~ **已修，见第十二节**
  （`palette` 主色参与提示词 + 槽位按资产板回填）。
- ~~**发型漂移**：角色板是束发，首帧是散落的短碎发。~~ **已修，见第十二节**
  （hair 段缺形制词时补 `tied back`，槽位改为 `small topknot bun`）。
- 60 集标题仍偏「地点 + 物件」模板（11–56 集）；逐集人工审读版权未做。
- 9:16 竖画幅里"中景"仍常被画成接近全景（质检会判 `景别偏了`），景别判据待调。

### 十一、多人站位法：把「站成一排」换成「谁在前、谁看谁、谁占多大」

用户给的 7 张《AI 短剧站位指南》被蒸馏成程序零件，落在新模块
`backend/app/services/staging.py`（纯字符串，零模型调用、零显存）。

**学到的口径**（原文摘要）

| 组别 | 站位 | 间距 | 适用 |
| --- | --- | --- | --- |
| 双人 | 并排 / 一前一后 / 一左一右 / 前景+后景 | 0.6 / 纵 1.2·横 0.5 / 1.2–1.8 / 近大远小 | 聊天同行 / 主从跟随 / 对峙谈判 / 观察悬念 |
| 双人 | 面对面 / 背靠背 / 斜侧护卫 | 1.2–1.8 / 0.2–0.3 / 约 1 | 张力 / 警戒 / 保护 |
| 三人 | 三角错落（一人前、两人后偏左右）/ 半圆围合 | 0.8–1 / 0.6–0.8 | 交谈围观 / 围坐讨论 |
| 4–6 人 | 横向并排错肩 / 前坐后站 / 中轴群像 | 0.9 / 同列 0.9·前后 1 / 纵横 1.2–1.5 + 通道 | 集体闲聊 / 家宴 / 典礼会场 |
| 视线 | 对话面向彼此、视线在中间交汇；别都看同一侧、别都看镜头；思考看下、质问直视、惊诧看上、悲伤低垂 | — | — |

写作顺序照原文照抄进代码注释：**数量 → 左右 → 前后 → 面朝 → 动作 → 视线 → 占比**。

**接进流水线的两个点**

1. `script_service._multi_layout_hint`（正向，拆解与「重组装提示词」共用）：
   原来只会输出 `male at left, female at right`——正是图里点名的「站成一条线」。
   现在按 `staging.pick()` 从文本挑站位（关键词：对峙/质问/跟随/并肩/围坐/背靠背/典礼…），
   产出带纵深、带朝向、带间距、带视线的整句；三人及以上默认三角，不允许平排。
   视线与情绪冲突时自动让路：卡里写「低头/目光朝地面」，就不再写「eyes meeting in the gap」。
2. `shot_service` 首帧负向（≥2 人才加）：`characters lined up in a flat row, line-up photo,
   class photo composition, all characters on the same depth plane, identical standing poses,
   figures overlapping, all characters looking at the camera`。

**实跑验证**（项目 44 ep1，25 个镜头）

`POST /api/episodes/5/rebuild-prompts` 走零 LLM 重组装，10 个多人镜全部换装：
面对面 6（对峙/施压）· 一前一后 1（跟随）· 前景+后景 2（暗中注视），其余单人镜/空镜不加（加了反而伤构图）。
例：s3 从 `male at left, female at right` 变成
`the male on frame left and the female on frame right, open space between them about 1.2 metres,
both turned inward in three-quarter view facing each other, eyes meeting in the gap, neither looking at the camera`。

**边界（明说）**：判站位只看镜头卡文本关键词，不做 3D 遮挡推理；真要「谁挡住谁」仍走 Blender previz。
ep2/ep3 的镜头卡还是旧口径，点一次「重组装提示词」即可整集换装。

### 十二、返修：资产板与分镜首帧「不是同一个人」

用户指着 s1 首帧说的原话。核过之后成立：资产板是**束顶小发髻 + 粗直眉 + 方脸 + 褐色粗麻短衫 + 绑腿草鞋 + 脸颊泥点**，
首帧是**散发 + 细眉 + 脸更小白净 + 米白上衣 + 凉鞋**。

**查到的结构原因**（不是参考图选错）

- `shot_service._qwen_frame` 的 docstring 自己写着：Qwen 首帧通道**没有 IPAdapter、没有锁脸**，
  身份只靠 `_look_tokens` 的 hair / face / clothing 锚词。所以"像不像"完全由**文字**决定。
- 锚词其实进了提示词，但被三处文字自己拆掉了：
  1. **颜值档对冲**。`beauty.SHORT[("glow","male")]` = `handsome, sharp refined features, luminous skin,
     catchlight in eyes`，而同一句里锚词是 `round face, simple features, dirt smudges`。
     两句相反的指令同时在场，且美型词在尾部（权重更高）→ 模型按"美男"重画。
  2. **槽位不带颜色/形制**。clothing = `simple hemp tunic-loose trousers-worn sandals`（没颜色），
     hair = `short black hair, roughly tied back`（没发髻）；`palette`（earth tones/brown）从来没进过提示词。
  3. **肤色一刀切**。`script_service._char_short` 里写死 `light warm skin tone`（除非 porcelain），
     晒成麦色的杂役被写成白皮。
  4. 顺带发现苏见月的 `face_visual` 是 VL 残句：`narrow almond (since the eyes are narrow eyes, brown (since...`，
     整段会被当噪音灌进提示词。

**改法（全部是文字层，零显存）**

| 落点 | 改动 |
| --- | --- |
| `beauty.py` | 新增 `_PLAIN_KW` / `is_plain()` / `PLAIN_SHORT`：槽位写了普通脸/圆方脸/泥点/晒黑/疤，`subject_tokens()` 一律不给美型词，改给 `clear readable facial features, matte natural skin, plain honest expression` |
| `script_service._char_short` | 肤色按槽位判（sun-tanned / bronze / olive / weathered / dark），只有完全没写才用浅暖色 |
| `shot_service._look_tokens` | ① clothing 段无颜色词 → 用 `palette` 主色打头（新增 `_palette_color`）；② hair 段无形制词（bun/tied/short…）→ 补 `tied back`；两处都打 `[P44]` 日志 |
| 资产数据（P44 三角色） | 按**已出的资产板**逐项回填槽位：陆小满 = 束顶小发髻 / 粗直眉 / 方脸 / 褐色粗麻短衫 + 布腰带 + 褐色灯笼裤 + 草鞋 / sun-tanned；裴照 = 墨蓝交领长袍 + 黑靴 + 小发髻；苏见月 = 深蓝交领宗袍 + 白内领 + 发髻parted bangs，并重写 `face_visual` |

**实跑验证**（同一镜 s1，只改文字、不重出资产）

| 版本 | 结果 | 质检 |
| --- | --- | --- |
| 00005（旧口径） | 散发、细眉、米白上衣、凉鞋 | pass 94（分数没抓到身份问题） |
| 00007（槽位对齐 + 素颜档） | 束顶小发髻、粗直眉、粗麻短衫 + 布腰带、麻质宽裤、草鞋全部到位 | fail：下装要棕、画面浅灰 |
| 00009（服装段补棕色） | 褐色短衫 + 褐色灯笼裤 + 草鞋 + 发髻，与资产板同一套行头 | fail：景别偏了（要中景，出了接近全景） |

结论：**身份漂移的根子在"美型词 + 无颜色词 + 一刀切肤色"，不在参考图**。修完之后 s1 与资产板是人；
但 9:16 竖画幅里"中景"仍容易被画成接近全景（这条是老的景别判据问题，另记）。

对照图：`docs/screenshots/p44/18_identity_fix.png`（资产板面部特写 / 旧口径 s1 / 返修后 s1）。

### 十三、顺手查出的另一处：ep2 / ep3 的拆解**从来没跑成**

`episodes` 表里 ep2/ep3 的状态一直是 `script`，`shots` 表里只有 ep1（26 镜）。
查任务 92/93：`params.episode_id` 都是 **5**、desc 都写「第1集分镜拆解」，
`result` 与任务 91 完全一致——也就是那两次"ep2/ep3 拆解"实际是 ep1 的重跑，任务都报 `done`。
落库判据要看 `episodes.status == 'broken_down'` 且 `shots` 有行，**不能只看任务状态**。
ep2/ep3 的拆解排到 ep1 首帧批次跑完之后（同一张 8G 卡，出图与 LLM 并行会互抢显存）。

---

## 本轮（#396，2026-12-27）剪辑侧 9 项补齐：从 PR / AE 借来的最后一段

上一轮（#393）只补了「导出不是那条时间线」。这一轮把差距表剩下的 9 项**全部落地**，
逐条细节与实测见 [`docs/pr-ae-borrowed.md`](docs/pr-ae-borrowed.md)，这里只讲结论和踩到的坑。

| 档 | 能力 | 落点 | 实测 |
| --- | --- | --- | --- |
| P0 | 配音轨随工程导出 | `export_fcpxml` 写 `<asset hasVideo="0">` + `lane="-1"`，变速用 `<timeMap>` | p25 ep13：补齐配音后 `audio_clips 2`、XML 自检通过 |
| P0 | 标记 UI | 剪辑页时间线下方打点行（数据层早就通了，只缺入口） | 打点 → 落盘 → 删点均 200 |
| P1 | 示波器 | `edit_scopes.py` 抽帧算 RGB/Y 直方图、波形、矢量图 + 人话判据 | p34 ep20 单镜 `lum 46.2 / 黑 22.3%`；整集体检正确挑出两张黑底卡 |
| P1 | 镜头内关键帧 | `edit_kf.py`：`kf[]` → `zoompan` + `geq` | s1 `z 1.0→1.12 / o 1.0→0.85`，整集渲染 `keyframed 1`，画面可见推近 |
| P1 | 动效进覆盖轨 | EDL `overlays[]`，渲染最后一步合成 | 修两个真 bug 后，10s 抽帧贴纸卡清晰压在画面上 |
| P2 | 多序列 | `edit/seq/{sid}.json`，按「集号 + 成片区间」引用 | 0–2s 序列 → `sequence_1.mp4` 2.02s |
| P2 | 代理剪辑 | 540p 代理按「源体积+时间戳」命名缓存，EDL `proxy.on` | ep13 `proxy {on, clips 1}`，时长仍 34.17s |
| P2 | 导出预设队列 | 七档预设一次出多条 | `[preview, vertical_720, audio]` 3s 全 `made` |
| P3 | 字幕独立导 SRT/ASS | `GET /episodes/{eid}/subtitles?fmt=srt\|ass`，不必先渲染 | ep13 SRT 两行、ASS `PlayRes 540×960` |

### 一、覆盖轨的两个坑：光有 `enable` 是不够的

**① 贴片流没平移。** `overlay` 的 `enable='between(t,9,13)'` 只决定"什么时候可见"，
两路输入却**都从 0 秒取帧**。贴片本身 3.7s，落到 9s 时它已经 EOF —— 于是出现了最坏的一种情况：
任务返回 `overlays: 1`（代码确实走进了这一支）、成片里什么都没有。修法是在贴片链最前面加
`setpts=PTS-STARTPTS+{t0}/TB`，先把它整体推到落点。

**② 动效 mp4 没有 alpha。** HyperFrames 产物是黑底 + 亮内容的普通 mp4，直接压上去是**一块黑板**。
加 `key`（`colorkey=0x000000:0.16:0.04`，等价 AE 的"去黑底"），接口不传时按后缀自动判定：
`.mp4` 默认抠黑，`.mov`（prores4444）保留 alpha；剪辑页每条也能手动勾。

### 二、示波器的坑：静图不吃 `-ss`

片头尾卡、单图镜是 PNG。`ffmpeg -ss 2.0 -i card.png` **空输出**——image2 单帧没有可 seek 的时间轴，
于是"示波器对整集用不了"。现在先带 seek 跑一次，空了立刻退回不带 seek 再跑一次，
一条铁律覆盖两种源，不按扩展名分支，也不用维护两份代码。

### 三、不为了"像 PR"而放松门禁

借功能时守住三条底线：`Shot` 仍是唯一真相（覆盖轨、序列都只引用，不复制素材）；
QC 门禁不动（FCPXML 里 QC 未过照样打红标）；**音床不由剪辑侧重造**——
配音轨只导 `line_plan` 已经算好的那几句，剪辑页不合成新音。

### 四、顺手挖出的存量 bug：拖一下进度条就把标记抹了

剪辑页改入出点走 450ms 防抖保存，PUT body 里**只有 `clips`**，而接口是整份覆盖——
于是"打点 → 调一下出点 → 标记不见了"。现在 `PUT /edl` 先读旧 doc 再合并，
显式传的键仍以传入值为准。这类 bug 只有真在界面上按一遍才会露头，纯接口测试看不出来。

![剪辑页新增工具：代理开关 / 标记 / 示波器 / 关键帧 / 覆盖轨 / 预设 / 字幕 / 多序列](docs/screenshots/p34_edit_tools.png)

细节与失败形状全部写在 [`docs/pr-ae-borrowed.md`](docs/pr-ae-borrowed.md)。

## 本轮（#394，2026-12-27）本地 LLM 扩档：Gemma4 / DeepSeek 进 Ollama，选型改成按角色自适应

口径是硬要求：**离线纯本地、无 token、无收费**，所以只走 Ollama 本地权重，任何云 API 都不碰。

**先把一件事说清**：Gemini **没有开源权重**（Ollama registry 里 `gemini`/`gemini3` 都是 404），
「本地 gemini」这一档只能落到 Google 的 **Gemma 家族**——本轮装的是 `gemma4:e2b`（4.6B）。
它不是 Gemini，文本就是 4B 级开源模型的水平。

**装了三档**：`gemma4:e2b` 4.59GB、`deepseek-r1:7b` 4.68GB、`deepseek-r1:8b` 5.23GB。

**选型从"一个写死档位"改成"按角色 + 显存 + 本机实测"**。程序里 LLM 出现五处，需求各不相同：
剧本要文笔、拆解要长 JSON 不漏镜、质检要能看图——用一个 `ollama_model` 顶所有角色必然拧巴。
新模块 `services/llm_router.py`：先看显存能不能塞下（权重 + KV + 缓冲，塞不下先压 `num_ctx`），
再用 `backend/data/llm_bench.json` 里**本机实测分**排序，没实测的退回家族先验，面板里可钉死。
新增 `GET /api/llm/models`（各角色选型 + 候选表 + 显存估算）与 `POST /api/llm/bench`（跑实测）。

实测（RTX 4070 Laptop 8GB）：

| 模型 | 3 镜 JSON | **12 镜长 JSON** | 生成 | 结论 |
| --- | --- | --- | --- | --- |
| `gemma4:e2b` | ✅ 0.92s | ✅ **给满 12 镜 4.25s** | **163 tok/s** | 拆解/切镜/修补定档 |
| `qwen3.5:4b` | ✅ | ❌ **只给 3 镜** | 17 tok/s | 剧本沿用（文笔分不出自动高低） |
| `deepseek-r1:7b` | ✅ 100s+ | ❌ ctx 2048 跑不完 | 4.17 tok/s | chat 正常但卡装不下，离线备用 |
| `deepseek-r1:8b` | — | — | **chat 零输出** | GGUF 模板坏，永久排除 |

「12 镜长 JSON」是这轮最值钱的一项：3 镜小题所有模型都对，但真实拆解是 4k 字 + 12~25 镜，
**qwen3.5:4b 在这题上只给 3 镜**——拆解"漏镜"的根因就在这里，小题目测不出来。

三条硬教训：`deepseek-r1:8b` 的 chat 模板是坏的（`/api/chat` 180s 零 token，同模型 `/api/generate`
86s 能出) —— 已登记 `CHAT_BROKEN` 永久排除，接口的 `unusable` 字段给原因；**`gemma4` 不能拿去跑
QC**（三张人工 PASS 的帧判掉两张，理由是"要 3D 渲染，画面是手绘插画"这种画风误读）；**带 vision
的模型要扣视觉投影器**（gemma4 4.6GB 里 0.9GB 是投影器，跑文本不加载，不扣会被判"塞不下"而降级）。

细节与全部实测数据在 `docs/local-llm.md`。遗留：前端选型面板未做；没跑过真项目的
`/api/projects/{pid}/breakdown` 端到端；`gemma4:latest/12b` 未拉未比。

---

## 本轮（#393，2026-12-27）从 PR / AE 借功能：先把「导出不是那条时间线」补掉

拿 Premiere Pro / After Effects 的功能面逐条对照了剪辑到交付这一环，只挑**出片真会用到**的，
分三档写在 `docs/pr-ae-borrowed.md`（已补 / 建议补 / 明确不借）。本轮落地两件事：

**① FCPXML 改由剪辑工程（EDL）导出。** 旧版按分镜顺序 + 每镜整段拼，不读 EDL，于是剪辑页里做的
入出点、整镜变速、镜间叠化**导进 PR 全丢**，画幅还写死 `1080×1920`（横屏项目也导成竖屏）。
现在顺序 / 时长 / 入出点 / 叠化重叠一律走 `edit_edl.timeline()` 同一套算法，画幅取 EDL `canvas`，
变速写成 `<timeMap>`。两个刻意的取舍：**叠化只打标记不生成 `<transition>`**（转场要引用滤镜资源，
导坏一次整份工程被 PR 拒收，手动加一次 Cross Dissolve 更便宜）；**QC 未过的镜头打红标**
（`QC 未过 s3：人体比例失真…`），审片一眼看到哪几镜要重出。导出后自检良构 / 段数 / 总时长，
不对就让任务失败——导坏一份工程比没导更糟。

实测三份真工程，EDL 与 FCPXML 同源：p25 ep13 9 段 34.2s / p24 ep12 6 段 21.0s / p27 ep15 2 段 6.0s，
画幅全部 `540×960`（旧版一律 1080×1920）。

**② 时间线标记升为一等公民。** 借 PR 的 marker：`edit_edl.normalize()` 新增 `markers[]`
（`{t, label, kind}`，≤200 条，脏数据不炸），存进 EDL 落盘、导出时落成 PR 标记。没另开表——
标记是"这条时间线的批注"，和入出点、速度同源。**UI 打点入口还没做**，数据层已通。

> 没借的也写清了理由：多机位、代理协作、AE 表达式引擎、完整二级调色、混音台。
> 反过来提醒一句：分镜→首帧→视频→剪辑的**单一数据源**和 **QC 门禁**是这套程序的护城河，
> 补功能时不要为了"像 PR"把门禁放松。

---

## 本轮（#391，2026-12-27）新风格冒烟：黏土定格 `clay_stopmotion` 全链路，12 处修复

换了从没跑过的**黏土定格**做冒烟（P30《冒烟P30-黏土定格》，童话寓言，9:16，25 实镜），
从大纲一路跑到 25 镜首帧 + 质检。这条风格一进来就把链路里几条**长期潜伏**的问题照出来了——
它们不是黏土专属，只是前五种风格恰好没踩到。

### 一、最要命的一条：质检的画风族表根本没用上

`frame_qc.expect_style_family()` 原来只做两件事：key 里有 `3d` 就算 3D，label 里有 `3D` 也算 3D，
**其余一律当成"要 2D 动画"**。`clay_stopmotion` 的 key 里没有 `3d`、label 写的是"黏土定格"，
于是质检一直拿"要 2D 动画"去比一张 3D 渲染图，s1/s2 连判两轮「画风跑偏」，每轮白烧 9 分钟。

改成**先查 `style_presets.STYLE_FAMILY`**——那是出图侧唯一权威的族表（谁 3D、谁 photo、谁 2D 都写在
那里），查不到才退回旧启发式。判据和出图用同一张表，这类"两边各有一份口径"的分叉以后不会再长出来。

### 二、道具尺寸档位：18cm 以上不等于"双手捧"

`character_bible.prop_size_class()` 原来是「尺寸 ≥ 18cm 就按 sheet 档（双手捧着的纸）处理」。煤油灯按
实物锚取到 10–25cm，正向句直接写成 `held in two hands at chest height, 占身高三分之一`，模型照字面
画了一盏**得两只手抱的灯**，质检再以"一只手拿不住"判死。

新增 `carry` 档：**18–45cm 且不是纸/板/册**（report/document/letter/photo/book/paper/card…）走 carry，
比例上限 0.26，正向句改成 `no taller than the character's head, gripped in one hand, never needs both arms`。
只有纸类才继续走 sheet。

### 三、道具名：内置短名表会把造型带跑

`shot_service._localize_props()` 原来优先查内置短名表（煤油灯 → `kerosene lamp`）。这个底模对
`kerosene lamp` 的先验是**金属玻璃罩马灯**，和道具板上那只陶土灯碗完全不是一件东西，还违反
「古装一律不许出现金属冲压件」。改成**优先用道具 `prompt_json.subject` 的前 7 个词**，短名表只兜底。

### 四、多人镜：负向在 Qwen 通道是空的，多出来的手只能靠正向拦

s1 首版右下角多了一只比头还大的前景手（一共三只手）。Qwen 通道的负向是 `ConditioningZeroOut`
（cfg 2.5，等于不做负向），写 `giant hand` 完全无效。补正向构图句时第一版写
`the foreground stays clear`——**直接把两个人从画面里写没了**，s1 出成空阁楼全景、质检判 0 人。
定稿写法是 `the {num} figures fill the frame, hands at chest height`：既锁人数，又把手的高度压住。

### 五、定格语汇自带"三头身"先验

黏土定格的人形会被底模按 Aardman 漫画比例画成大头娃（s2 首版三个头身）。在
`_QUALITY_OVERRIDE["clay_stopmotion"]` 的 human/shot 两态补
`adult human proportions, head about one seventh of the figure height`。

### 六、物件特写不做画风判死

s7 是一只陶油盏占满画面的道具特写，VL 读成"写实"、判「要 3D 渲染」。原来只对 `live_action` 空镜
开豁免，现在放宽成**所有空镜/物件镜一律不做画风判死**——没有皮肤、没有布纹，画风本来就无从比对。
单跑该镜复检 100 分通过。

### 七、口径补丁：景别锚已自带裁剪，就别再灌一遍"腰以上"

`SHOT_SIZE_EN` 里每个景别都写了裁剪锚（中景 `framed from the waist up`、中近景
`framed from the chest up`、中全景 `from mid-thigh up`）。但"手部尺度守卫"那段只在
特写/大特写/远景/全景时跳过，于是中景/中近景/中全景被**重复灌一遍**腰以上：P30 s4 的提示词里同时
写着 `medium close-up` 与 `framed from the waist up`，中近景被拉回半身；s15 更是两句完全同义。
改成景别已知就一律不再补，只有景别缺字段时才兜底。

### 八、这一轮还踩到的一条硬边界：**首帧实际吃的是 `subject_action`，不是手写的 `image_prompt`**

s4 想把「老陈捧着木偶头、惊恐」改成人物近景，手写 `image_prompt` 连改三版都没用——出图侧仍按
`subject_action` 里的「双手扣住发条」组装，得到的是**没有头的一只巨手**。必须在同一时刻把
`subject_action` 也改掉（连同 `props_json`：这一镜既然不拍木偶，就要把木偶从道具期望里撤掉，
否则质检永远判"道具没入画"）。改完 s4 一次过。这条和 `rebuild-prompts` 不重跑 `_localize_props`
是同一类坑：**库里有几份能各自独立影响出图的字段，改一张卡要同时改齐。**

### 九、结果与遗留

- 25 镜首帧：**14 镜 pass**（s1 s2 s4 s6 s7 s9 s11 s16 s17 s19 s22 s23 s24 s25），11 镜 fail。
- 失败分布：画面内容/动作不符 8 镜（s3 s10 s12 s13 s14 s15 s20 s21）、景别 2 镜（s5 s8）、
  比例 1 镜（s18 人占画高 51%）、道具 1 镜（s14 木偶未入画）、衣柜 1 镜（s3 要米色裙出成灰裙）。
- 单镜耗时从 9 分钟降到 **141–291 秒**（每镜最多 2 个候选）；合并镜（双人）约 6–7 分钟。
- 对照图：`docs/img/p30_ep18_frames.png`（25 格，绿 pass / 红 fail）。
- 视频 / TTS / 字幕 / 成片未开始。老陈三视图背视图仍会把脸转向镜头，负向已加但未重出验证。

## 本轮（#388-AG，2026-12-27）P27 ep15 s3 定拍法 A：这一镜就是一块水面

s3 原来写的是「急速推进至浑浊水面 + 水中一团模糊黑影 + 沈砚雨衣轮廓照亮」，出成的是「沈砚压在
排水沟沿上的半身大像、格栅缩成脚边一小块碎铁」——用户第一眼就是「巨人出下水道」。上一轮试过把正向
改写成「水面微距 + 铁格栅 60cm + 雨衣角」，**更糟**：人反而被 100% 画进水里。根因不是词写得不够，
而是这一镜还挂着角色，脸锁/立绘参考图被照旧喂进编辑通道。

定案走 A：**这一镜就是一块水面**，人彻底撤出画面，水下那团东西只以影子形式出现，s4 才是「四肢划水
游向右上」的结果镜。

![s3 水面插入镜四版](docs/img/p27_s3_water_insert.jpg)

### 落地（沿用 s24 已经验过的那套物件镜链路）

1. 卡面：`shot_size=大特写`、`task=insert`、`characters_json=[]`、`props=["排水沟格栅"]`，
   动作句改成「雨点砸在水面，一团模糊黑影从水面下缓缓游过，半沉的锈铁沟格栅定住尺度」；
2. 提示词写死（不重算）：正向带 `object only, no person in frame` 标记 → 走物件镜分支，
   外形锚词不注入、NAG 7.0、场景空间词不注入（#390c），画面 100% 由提示词决定；
3. `video_prompt` 一并重写：模板串里原本还挂着「Shen Yan stands above illuminated by
   rain-soaked dark blue raincoat」「Shen Yan on frame left」以及承接上一镜的姿势句，
   不重写的话首帧干净、一动起来人又回来了。

### 三次失败的形状（都记下来了）

- **A-1**：纯水面成立，但「闪电在水面的一道反光」被画成水面上一条白色裂纹（像划痕）；
- **A-2**：加沟沿与远景闪电后成立，黑影却成了横躺的一大团（像块漂浮物）；
- **A-3（定稿）**：黑影写成长条、两端渐隐、从画面左往右游，格栅 60cm 半沉在右下角，
  雨点整片起圈 —— 一眼就是「水里有东西过去了」。

## 本轮（#390b/#390c，2026-12-27）P27 ep15 s24 定稿：屏幕读数镜「黑玻璃 + 一行 00:00」

用户看过四版对照后拍板**走 B**：s24 保留「**纯屏幕特写**」（不画人、不画手），s25 那句 100 分的
「屏幕亮起被红光吞没」不动，s24 与它的差别就是**屏已暗下去、只剩读数** = 归零后的静默，递进成立。

![s24 三版对照](docs/img/p27_s24_readout_3ver.jpg)

### 一、B 版前两次为什么不成

| 版本 | 画面 | 病灶 |
|---|---|---|
| 一版 `00012` | 屏内是**整间染厂**，`00:00` 缩在机身顶端当了个钟 | 场景弱锚 + 场景空间词 |
| 二版 `00014` | 读数已居中且清晰，屏内仍见大缸、红灯、陶盆 | 场景空间词还在 |
| 三版 `00016` | **黑玻璃占满 + 正中一行红色七段 00:00**，无手无人 | 定稿 |

两个病灶都不是"提示词写得不够狠"，而是**链路往这一镜里塞了场景**：

1. **场景弱锚**（拿场景板当 init、denoise 0.93）只在"画面零角色"时才跳过。这一镜原来挂着
   `未知调度员`，于是又把厂房铺回来了 —— 一版整张图的构图就是那张场景板；
2. **场景空间词**（`Abandoned dye vat area: massive concrete tanks…`）在装配末尾无条件追加，
   落到"手机屏占满画面"的镜头上，模型只能把它理解成**屏幕里的内容**。

### 二、落地的三条口径（代码）

- **屏幕读数镜不压空白**（#390b）：先判这一镜是不是读数镜（`\b\d{1,2}[:：]\d{2}\b`），是的话
  通用负向里摘掉 `numbers`，屏幕分支改成正向写"玻璃是黑的、正中一行七段红色数码"，负向只压
  UI / 图标 / 伪字；否则原来那句"屏幕要空白"会把 `00:00` 一起否掉，模型改画墙上红牌。
- **读数镜的负向要压"屏里是什么"**（#390b 补）：`reflection of the room` / `factory visible in
  the screen` / `photo on screen` / `split screen` —— 不写这几条，模型的默认先验是"手机上放了
  张照片"。
- **物件特写不注入场景空间词**（#390c）：`_scene_env_tokens` 对 `object only, no person in frame`
  这类镜头一律置空，只保留光位尾句。这条是 s24 从二版到三版唯一的变量。

### 三、这一镜的卡面（终态）

`characters_json` 清空（**并且不再重算提示词** —— 已定稿的文本保持不动；一旦重算，闸门会按
`axis_left/axis_right` 把人补回来，还会带进古装环境句），`shot_size=特写`、`props=["手机"]`、
`qc_status=pass`、`first_frame_path=p27_s24_first_00016_.png`。

## 本轮（#390，2026-12-26）动效工具：HyperFrames 做包装动效，贴纸卡 / 等轴流程 / 标题卡三套模板进剪辑页

用户点名要「动效工具、HyperFrames 动效、贴纸卡片出场、等轴 3D 流程动画」。落地方式是：
**合成写成网页（HTML + GSAP + CSS 3D），HyperFrames 逐帧渲成片**，模板在剪辑页里选、字段填、点一下出片。

![三套动效模板](docs/img/p27_motion_hf.png)

### 一、为什么是 HyperFrames，而不是拿 ffmpeg 画

贴纸卡片、等轴流程这类"包装动效"本质是**排版 + 缓动**。用 `drawtext` / `overlay` 手写只会写出 2010 年的
电视包装：字号靠试、缓动没有、遮罩露半行这种问题会一直复发。HyperFrames（HeyGen 开源，Apache 2.0，
本机 0.10.75）把合成当网页写，渲染机制是**逐帧 seek 暂停时间线 → headless Chrome 截图 → ffmpeg 编码**，
因此三件事直接白拿：

| 要的 | 它给的 |
|---|---|
| 帧确定性 | 不是录屏，同输入同输出；慢机器也不掉帧。改一个字重渲不会整段飘 |
| 透明通道 | `--format mov` 出 ProRes 4444 + alpha，`webm` 出透明 VP9，可直接叠在镜头上 |
| 中文 / 字体 | 跑在本机 Chrome 里，Source Han Serif / 楷体 / 宋体都在，不用塞字库 |

实测墙钟（32 核 / RTX 4070 Laptop）：1080×1920 三到四秒的片子 **11–15 秒**渲完（`--workers 4`），
1920×1080 的等轴流程 12 秒。三套模板各跑一遍合计不到 40 秒 —— 这个量级才值得"改文案就重渲"。

### 二、三套模板长什么样

| 模板 | 尺寸档 | 干什么 | 关键做法 |
|---|---|---|---|
| **贴纸卡片出场** | 竖 / 横 / 方 | 设定卡、道具卡、名词解释 | 米白模切卡 + 封箱胶带 + 红章砸下；正文逐行从 `clip-path` 遮罩里推上来 |
| **等轴 3D 流程** | 横 / 竖 / 方 | 讲机制、讲工序、讲因果链 | 斜置平板沿等轴阶梯逐个亮起，虚线依次接通；3–5 个节点自适应 |
| **标题冲出** | 竖 / 横 | 集数卡、章节过渡 | 逐行遮罩揭示 + 细线拉开，重宋大字一行不折 |

### 三、迭代里修掉的四类缺陷（都是"第一眼不像"那种）

1. **遮罩露半行**：`translateY` 遮罩遇到折行会露半行字。改成 `clip-path: inset(0 0 105% 0) → inset(0 0 -5% 0)`，
   换行也不露。
2. **字号自适应的量法错了**：块级元素换行后 `scrollWidth` 永远等于容器宽，量不出"超了"，于是标题卡把
   「试剑台血祭」折成「试剑台血/祭」。修法是**先临时 `white-space:nowrap` 再量**，量完再放开；
   顺便留 4% 余量，末字不顶安全边。
3. **等轴节点的字被压扁**：父层已经 `rotateX(55deg)` 压平过一次，字再做 `rotateX(-55deg)` 反向旋转
   只会把字纵向挤扁。改成**不做反向旋转**，把字放在节点中心的屏幕空间"广告牌"上（编号 / 主名 / 副标竖排三层）。
4. **连线像多出来的一根电线**：菱形两个尖角正对连线方向，按"板宽 × 常数"取半径时算出了**反向线段**（中间一截
   浮着的小金条）。改成按"中心距 / 2 减常数"取半径 —— 线段恒定长，两端塞进板下（`.iso` 层在 `.links` 之上，
   自动被盖住），看起来才是"接通"。

### 四、接进程序的三段

- **服务** `backend/app/services/motion_graphics.py`：模板元数据（字段/尺寸/默认值，界面按它自动出表单）、
  能力探测 `status()`（node / 引擎 / ffmpeg / ffprobe / Chrome 缺哪件直接列出来）、`spec_for()` 并默认值算时长、
  `_write_project()` 生成自包含合成、`_run_render()` 解析 `@hf-progress` 回调进度、`_cover()` 抽封面。
- **模板** `backend/app/motion/templates.py` + `assets/gsap.min.js`（73 KB，vendor 进仓库，不依赖 `_hf/` 存在）。
  文字全部经 `const SPEC = {...}` 注入（`json.dumps` 后再替换占位符，不拼 HTML 字符串），避免转义炸掉。
- **接口**：`GET /api/motion/templates`、`POST /api/projects/{pid}/motion`（建 `motion_graphics` 任务）、
  `GET /api/projects/{pid}/motion`、`GET /api/motion/{pid}/{job}/cover|file`、`DELETE /api/projects/{pid}/motion/{job}`。
  任务走既有队列（`_run_task` 分发表加一行），因此暂停 / 取消 / 重试 / 进度条全部免费复用。

### 五、界面

剪辑页最下面新增「动效工具」：模板按钮切模板 → 字段表单按模板自动生成（正文行一行一条、流程节点
`主名|副标|角标` 一行一个）→ 点「生成动效」，底部状态条实时报进度；渲完的作业以卡片墙列出，
封面取"停住那一刻"（贴纸 0.5 / 等轴 0.9 / 标题 0.72，按模板给，不是统一 0.62），可看片、可删。

![动效面板](docs/img/p27_motion_panel.png)

![已渲作业](docs/img/p27_motion_jobs.png)

### 六、自检与遗留

- 三条端到端都走**任务队列**跑通（不是直调函数）：`sticker_card` 15.1 s / 1.11 MB、
  `iso_flow` 12.1 s / 0.60 MB、`title_card` 12.1 s / 0.46 MB，`GET /tasks/{id}` 的进度从 5% 一路到 100%。
- **透明通道已验证**：同一个标题卡再渲一遍 `format=mov` → `prores / yuva444p12le`（4:4:4 + alpha）/
  82 帧 / **33.2 s**（比 mp4 的 12 s 贵 2.7 倍，ProRes 4444 12bit 就这么重）。所以「叠在镜头上」这条路是通的，
  剩下的只是把它排进覆盖轨。
- **遗留一**：动效目前是**独立产物**，还没有"作为覆盖轨自动进 EDL"的编排（`edit_edl` 现在只串主轨）。
- 模板只覆盖"包装"三件套；转场贴纸、数据图、手写字这类没做，先看这三个够不够用。

---

## 本轮（#389，2026-12-26）剪辑能不能接 OpenFilm：能拼、帧级一致，但不该拿它当拼接器

拿 P25 ep13 的 9 段真成片（544×960 / 24fps / 各 3–5.167s / 总 34.167s）走两条链路重拼同一集，
比时长、比帧、比体积、比墙钟，也比它到底能补什么。

![ep13 拼接 A/B](docs/img/p25_openfilm_ab.png)

### 一、它是什么

OpenFilm 的项目就是**一个 `film.html`**：`<section>` 是一条轨道，里面 `<video>` / `<img>` / `<audio>`
用 `at="秒"` 排位置，画幅写在 `<meta name="viewport" content="width=1080, height=1920">`。
CLI 只有 `open` / `cut add` / `film render` / `film look` / `media get` / `canvas` 六组动作；
`film render` 起 headless Chromium 逐帧截图，再用 h264_nvenc 编码并自己调度多 worker。
另外带一个本机 4747 端口的 **Studio** 图形编辑器，人和程序看的是同一份 `film.html`。

### 二、实测：同 9 段、同时间线

| | 我们现有（ffmpeg concat 流拷贝） | OpenFilm `film render` |
|---|---|---|
| 时长 / 帧数 | 34.166s / 820 帧 | 34.167s / 820 帧 |
| 分辨率 | 544×960（不升） | 1080×1920（重绘升采样） |
| 体积 / 码率 | **4.27 MB** / 1.0 Mbps | **23.49 MB** / 5.5 Mbps |
| 墙钟 | 秒级（拷贝为主） | **16 s**（2 workers） |
| 画面 | — | 6s / 24s 处平均像素差 2.7，帧级一致 |

12s 那格差 5.1 略大，但拿它前/后一帧比也还是 4.7 / 4.66，说明不是帧偏移 —— 只是那一镜在缓推、
布料细节密，缩放噪声被放大。日志也直说 820 帧里 "676 of them read straight from the footage"。

**所以：它把我们 4.27 MB 的成片升到 1080p 重编码成 23.49 MB，多花 16 s，画面没有任何增益。**
默认成片链路继续用流拷贝拼接，这一条不进流程。

### 三、它确实多出来的三样

1. **多轨混音 + 响度归一**：同一条 `film.html` 里挂环境床 + 一段配音两层音轨，
   `film render --loudness=-14` 混成 1 条 AAC：-17.6 LUFS / -4.5 dBTP → **-14.1 LUFS / -1.9 dBTP**，
   达到平台交付口径。我们现在的拼接只在末尾挂一条混合好的 bed，没有逐层管理与归一。
2. **字幕按同名 `.vtt` 自动成轨**：视频旁边放 `x.mp4` + `x.vtt`，Studio 就加一条 caption 轨，
   `--subtitles` 直接烧进画面（此前用 3 段样片验证过中文字幕落在安全区内）。逐句时间轴不用再手写 SRT 拼接。
3. **人能接手的时间线**：Studio 打开就是可拖的画面轨道，`film look 2 6 12` 还能出抽帧表并自证
   "同 t 同画面，两次随机顺序重绘一致"——这条可以当交付前的客观校验用。

### 四、两处明确不通

- **FCPXML「Editing project」导出只在 Studio 图形界面里**，CLI 的 action 表里没有对应动作。
  也就是说"程序自动导一份给 Premiere / Resolve 的剪辑工程"这条路，目前得人工开 4747 那页点导出。
- `openfilm davinci-resolve` 插件要求 **Resolve Studio**（免费版没有外部脚本）+ Preferences 里
  External scripting 设 Local。

### 五、装通过程踩的四个坑（本机）

1. `ffmpeg` 不在 PATH → 从 venv 里 `imageio_ffmpeg` 的 `ffmpeg-win-x86_64-v9.0.2.exe` 复制过来；
2. `cut add` 报 `its length could not be read` → **不能拿 ffmpeg 二进制冒充 ffprobe**，要装真
   `ffprobe-static`；3. Chromium 从 `storage.googleapis.com` 拉会 30s 超时 → 用
   `PLAYWRIGHT_DOWNLOAD_HOST=https://cdn.npmmirror.com/binaries/playwright` 走镜像；
4. `openfilm open .`（相对点路径）会把 node 进程搞崩（exit -1073740791），**必须传绝对路径**；
   不想弹浏览器就 `OPENFILM_NO_BROWSER=1`。

### 六、现在的定位

**不当拼接器，当"需要字幕/混音/人手接手时才启用的第二个渲染器"。**
下一步如果要真接进流程，最省事的一条是：成片阶段仍走流拷贝出母版，需要带字幕和多轨混音的版本时，
生成一份 `film.html`（9 段 + 音轨 + 同名 `.vtt`）再 `film render --subtitles --loudness=-14` 出交付版。
雷达记一条 `todo389openfilm`，把上面的数字都挂上了。

---

## 本轮（#388，2026-12-25）三种风格各跑一轮冒烟：14 处修复，其中一条是"改了但根本没生效"

三种风格各建一个项目、从大纲一路跑到资产出图（P27 电影写实 13 张 / P28 游戏CG 8 张 / P29 3D国风 7 张），
每轮出图后逐张肉眼核对，发现问题就改代码再重渲验证。**换风格才会暴露的问题**几乎每轮都有：

| 轮次 | 风格 | 发现 | 修法 |
|---|---|---|---|
| A · P27 | 电影写实 | 运镜两套账（`camera` 文本 vs `camera_move` 枚举相反） | finalize 以枚举为准回写文本 |
| A | | `image_slots` 景别快照不回写 | finalize 同步 `shot_size` / `framing_end` |
| A | | 25 镜切镜理由全空 | 按结构事实补 ≤12 字理由 |
| A | | 排班表出成黑亮塑料板 | 纸类道具判定扩词 + 纸面规格约束 |
| B · P28 | 游戏CG | 道具槽位永不补（`category` 恒 `core`） | 白名单跳过该字段 |
| B | | 单侧机械义肢四视角翻边 | 明写"正面在画面右、背面在画面左" |
| B | | 兽人多出"第三条腿" | 肢体数锁定（四足 / 人形两档） |
| B | | 同片两套人种（林婉出成欧美脸） | 族裔兜底默认东亚 |
| B | | 工业场景糊满高亮瓷砖 | 场景瓷砖负向 |
| C · P29 | 3D国风 | 场景题头 `-1-镇口广场` 解析 0 场 | 题头规范化（只动带内外景+日夜的行） |
| C | | 主角被并进配角（25 镜全指向少年） | 同镜共现即否决合并 |
| C | | 同片两种造型寄存器（一个真人脸一个卡通脸） | 3D 族注入统一造型寄存器 |
| C | | 竖版场景锚图 2/3 是蓝天 | 主视角补"置景占满三分之二、地平线压低" |
| C | | 古装剧里出现加油站铁皮桶 | 道具时代化改写（陶罐+木盖+锻铁箍） |

### 最该记的一条：约束挂错了通道

前两轮把「单侧义肢 / 肢体数 / 造型寄存器」三条约束挂进了 `character_view_prompt`（640×960 单视角通道），
但角色板实际走的是 `generate_character_board()` 里**"一张画布三个人"**的 `_board_turnaround_prompt` 通道 ——
**约束压根没进生产提示词**，那两次"重渲好像好了"是抽样运气。补挂之后同一张卡才稳定：
赵铁柱的机械臂在正/侧/背四格里是同一条左臂（此前正反面各长一只手），
并顺手压掉了槽位里没写的"凭空多出的肩甲"（`char_view_neg_extra`）。
同一个通道里还把写死的 `adult person / adult body proportions` 改成按未成年切换 —— 否则「12 岁」会被成人模板盖掉。

![#388 修前修后对照](docs/img/smoke388_fixes.png)

### 没修完 / 等你拍板的

- **兽形角色口径**：黑煞槽位写 `four-legged beast body`，三视图仍出人形站立（肢体数已一致、第三腿已消失）。
  三视图是"站姿三格"版式，四足体型表达不出来：①改槽位为人形兽人（与三视图/分镜一致，推荐）②单独做四足侧视版式。
- **`game_cg` 与 `cinematic_film` 区分度低**：`game_cg` 的 style_lock 带 `photorealistic materials, ray tracing`，
  出图观感接近写实电影。加不加"非照片的媒材锚"是产品取向，未擅自改。
- A 轮遗留：排班表人名仍全空（拆解没给名单，需从剧本回填 `text_content`）、`uncovered_beats` 12 条、
  「桌子」被当核心道具、警徽质感偏通用别针；C 轮孩童 A 的草鞋出成现代皮质凉鞋。

---

## 本轮（#397–#401，2026-12-28）P31 3D国风冒烟：五个真缺陷、全界面截图

新跑一集 3D国风仙侠（`guofeng_3d`，9:16，24 镜：22 内容镜 + 片头/片尾卡），从建项目一路走到成片。
完整报告：[`docs/smoke_p31_guofeng3d.md`](docs/smoke_p31_guofeng3d.md)；驱动脚本 `backend/tools/smoke_guofeng3d.py`（`--resume` 可复用）。

| 编号 | 现场症状 | 根因 | 修法 |
|---|---|---|---|
| #397 | s13/s15 的 `characters` 里是「她」 | 拆解把代词当人名落库 | `_resolve_character_pronouns()` 三条确定性规则归名；候选里也剔除代词名 |
| #398 | 后端日志被 404 刷屏（整集 400+ 条） | ComfyUI 没带 `--preview-method`，前端仍每 2.5 秒取一次 | 连续 3 次拿不到就停轮询 |
| #399 | 「崖洞深处」出成带木窗、宫灯的殿内 | 分景锚句写死 `same walls, same window, same floor`，替露天岩洞"承诺"了窗和地板 | 锚句只承诺结构/材质/光线连续；幂等判据同时认新旧两种写法 |
| #400 | 首帧在纸上写了 `null`；铜镜提示词只剩 `a round` | 模型把空值写成 JSON `null` 落成字符串；`a round, ancient bronze mirror` 被按逗号段截断 | 槽位空值词统一清空；冠词后的逗号并成空格，保住名词 |
| #401 | 空镜特写里长出一只巨手 | 模板句 `fills most of the frame at arm's length` 被读成"有人举着它" | 改成"这块表面自己占满画面 + no hands/arms/fingers/person" |

### 最该记的一条：同一个 bug 有三个出口

代词「她」不只污染了镜头字段：它同时进了资产清单匹配、preflight 门禁、以及**拆解候选**
（`candidates.characters` 里真有一个叫「她」的角色，点「确认候选」会凭空多出第 4 个角色资产）。
修 `characters_json` 只堵住一个出口——凡是"LLM 产出的实体名"，镜头表、候选表、资产表三处都要过同一道闸。

### 三张图看懂修了什么

- 崖洞深处：`docs/img/p41_scene3_before_after.png`（左：木窗宫灯地砖；右：岩壁苔痕灵光）
- 首帧 `null`：`docs/img/p41_s14_null_bug.png`
- 首帧风格与角色板：`docs/img/p31_01_assets.png`（师兄/阿沅/师姐三视图）

### 界面截图（全部 11 张在 `docs/img/p31_*.png`）

| 界面 | 文件 |
|---|---|
| 项目中心 | `p31_08_projects.png` |
| 剧本 | `p31_03_script.png` |
| 资产库（角色/场景/道具设计图） | `p31_01_assets.png` |
| 分镜镜头卡（24 镜时间轴） | `p31_02_storyboard.png` |
| 画布 | `p31_04_canvas.png` |
| 配音 | `p31_05_voice.png` |
| 剪辑 | `p31_06_edit.png` |
| 成片 | `p31_07_final.png` |
| 配置 · 模型档位 | `p31_09_cfg_models.png` |
| 配置 · 服务与路径 | `p31_10_cfg_services.png` |
| 配置 · 任务队列 | `p31_11_cfg_queue.png` |

![资产库](docs/img/p31_01_assets.png)
![分镜镜头卡](docs/img/p31_02_storyboard.png)

### 没修完 / 等你拍板的（P31 现场捞出来的）

- **服装与年龄漂移**：师兄立绘是朴素绿袍+黑布靴，首帧变成青绿纱袍+玉坠+青靴；阿沅立绘 12–13 岁，首帧被画成 8 岁大眼萌娃。
  根因是首帧外观注入被 `_clip_words` 预算截断（下装与鞋整段丢掉），加上阿沅 `identity` 写成 `woman / large round eyes`。
- **char_looks 16 镜为空**，靠 preflight 从角色圣经回填；回填后必须再点一次「重建提示词」，否则首帧拿不到外观锚。
- **跨场光线串味**：3-1 崖洞深处的 9 镜仍是 `Faint stove fire light`（第 1 场灶房火塘光）。
- **9 连镜同拍一件铜镜**：一个 beat 被拆成 9 个镜面特写，观众看到的是同一张图重复 9 次（拆解判据问题，不是出图问题）。
- **资产页 `base_prompt` 与槽位不同步**：改过 `prompt_json` 后卡片仍显示旧锚句（`base_prompt` 是建行时的快照）。

---

## 本轮（#388-R…AA，2026-12-25→26）遗留七条全部落地：兽形改人形兽人、`game_cg` 加媒材锚、古装禁冲压件

上一轮列出的"没修完 / 等你拍板的"逐条拍板后一次性做完，编号 #388-R 至 #388-X；复跑中又发现四处新问题，
补成 #388-Y（裸身兽人不吃布料尾）、#388-Z（`_nm` 未定义）、#388-AA（软覆盖分布与不可演行）。

| 编号 | 拍板口径 | 落点 |
|---|---|---|
| R | `game_cg` 与写实电影区分度低 → 加"非照片的媒材锚" | `STYLE_NEG_EXTRA` + `style_neg_extra()`，角色板/场景板/道具板三处负面都接上 |
| S | 兽形角色 → 人形兽人（与三视图/分镜一致） | `humanize_beast_slots()` 在确认候选、重渲、出图三个入口改写并回写库 |
| T | 孩童 A 草鞋出成现代皮质凉鞋 | `footwear_clause()` 写死"手编稻草+麻绳系带"，并按风格档挂现代鞋负向 |
| U | 古装一律不许出现金属冲压件 | `eraize_prop_slots()` 收紧：古装只换工艺不换器物，民国不再误改铁皮箱 |
| V | 警徽质感偏通用别针 | `badge_spec_text()`：压铸黄铜+珐琅+高光磨损+别针背扣 |
| W | 排班表人名全空 / 「桌子」被当核心道具 | 名单按项目角色名排版；家具/陈设件不再晋升道具；`uncovered_beats` 加第三道"软覆盖" |
| X | `guofeng_3d` 正向里的否定句 | 清出正向，改走 `style_neg_extra` |
| Y | 复核中：裸身兽人长机械肩甲（新增） | `is_bare_body()` 跳过布料尾；裸身无护具时机械件入负向 |
| Z | 复核中：流水线一失败就 `NameError`（新增） | `_nm` 只是内层函数默认参数，`except` 里引用它把"LLM 连不上"变成"流水线失败" |
| AA | 复核中：软覆盖把 8 条动作全倒给同一镜（新增） | 改按动作行顺序等比铺开；音效/镜头说明/物件自显行不并入，单独记 `soft_skipped_beats` |

### 三条值得单独说

- **兽形改人形兽人不是换一个词就完**：黑煞的 `identity` 改了，`appearance` 里仍写着 `four legs`，
  提示词同时出现"直立兽人"和"四条腿"，底模照样多画一条腿。现在 `_QUAD_REPL` 覆盖 identity /
  appearance / body / build / face 五个槽位，并且改在**确认候选与重渲两个入库口** —— 只改出图函数
  的话，库里和前端提示词框仍是 `four-legged beast body`，资产和设定各说一套。
- **约束挂在出图函数里等于没挂**：这一轮又是同一个坑的另一面。`humanize` 最初只写在
  `generate_character_board()`，重渲出来的图是对的，但 `base_prompt` 没变 —— 界面上还是"四足"。
- **排班表"有人名"要有人给**：拆解层没给 `text_content` 时，纸面名单只能排一列「—」，
  用户看到的就是一张空表。现在 `ensure_paper_slots(cast=...)` 收本项目角色名，按班次排 6 行；
  老资产里那份"表头齐、人名全 —"的空壳 `paper_spec` 也会被识别并整份替换。
- **多视角一致性靠"减词"而不是"加词"**（#388-Y）：肩甲反复长出来，不是负向不够狠，而是正向尾部
  无条件挂着 `coarse cloth texture, fabric folds visible` —— 一个裸身鳞甲兽人收到"布料褶皱"的指令，
  模型就给你补一件布/甲。现在 `is_bare_body()` 判定裸身（`bare`/`scaled body`/`fur covering`/鳞甲/兽身）
  就跳过布料尾，并在"裸身且槽位无护具/义肢"时把机械肩甲、外骨骼一并写进负向。
  **先删正向里的错误指令，再补负向**，比堆负向有效。
- **"改了"和"跑过一遍"是两件事**（#388-Z / #388-AA）：`uncovered_beats` 的第三道闸和"家具不当道具"在
  函数级单测里都是对的，真跑一整集才露出真问题——
  ① 流水线一旦抛错，`except` 里引用了一个只存在于内层函数默认参数里的变量 `_nm`，直接 `NameError`，
  把"LLM 连不上"伪装成"流水线失败"；
  ② 软覆盖"并到最近的镜头"在 pipeline 通道没有 `covers` 时，8 条动作行全落进同一镜，3 秒镜头背了 5 个分句。
  现在改成按动作行顺序等比铺开，并且只并"人在做"的行——音效（"电话那头传来…"）、镜头说明
  （"镜头急速拉近…"）、物件自显（"红色标记点疯狂闪烁，那是沈砚的公寓坐标"）一律不进动作句，
  单独记 `soft_skipped_beats`，不再算漏拍。

### 复跑验证（含"整集重跑"这一档）

- 黑煞（P28 char75，任务 2668 → **2669**）：四条视图两臂两腿一尾、直立人形兽，无第三腿。
  2668 版仍长出一块机械肩甲 —— 根因是组装尾无条件追加 `coarse cloth texture, fabric folds visible`，
  裸身鳞甲兽人吃了布料词（任务 2669 已去掉该尾，见 #388-Y）。
- 孩童 A（P29 char79，任务 2665 → **2670**）：`flat sandals` 在 `guofeng_3d` 下按草鞋处理，
  正向写编织做法、负向压皮质凉鞋；2665 仍是棕色皮凉鞋，2670 已出草编草鞋。
- 排班表（P27 prop51，任务 2667）：表头「序号/姓名/班次/备注」，行内是沈砚、程小雨、调度员。
- **整集拆解重跑（P27 ep15，任务 2671 → 2672 → 2673 → 2674 → 2675）**：`uncovered_beats` 从 12 条降到 **0**，
  `beat_gaps` 0；软覆盖 3 条并入、5 条判为"非动作行"单独记账。这一档才暴露了三处只有跑全片才看得见的问题
  （#388-Z / #388-AA，详见下节）。
- 家具不当道具（#388-W）：拿 ep15 真实动作行跑 `_finalize_props`，桌子/文件柜进 `ambient_furniture` 并从
  镜头 `props` 里剔除，"抄起凳子砸人"的凳子仍然晋升——原来的实现会在第二道门槛把凳子丢掉，已修。

修前/修后对照：[`docs/img/smoke388r_after.png`](docs/img/smoke388r_after.png)（2472×1300）

| 资产 | 修前 | 修后 |
|---|---|---|
| 黑煞（P28 char75） | 机械肩甲 + 布料尾词污染正向（2668） | 裸身鳞甲、尾词按 `is_bare_body()` 跳过（2669） |
| 孩童 A（P29 char79） | 棕色皮质凉鞋（2665） | 草编草鞋，现代鞋入负向（2670） |

**整集首帧重出（P27 ep15，任务 2676 → 2677 → 2678）**：拆解按新逻辑重算后用新提示词重出 25 镜首帧，
2676 成功 22、3 镜（s2/s3/s4）因本机 ComfyUI/LLM 瞬时断连失败，2677 幂等补跑 3/3 成功 → **25/25 齐**。
帧尺寸 768×1344（9:16），沈砚深蓝西装、程小雨蓝色工装在 25 镜里服装/发型一致，染缸车间夜景 +
红色应急灯板按 `cinematic_film` 走；10 镜 `needs_end_frame` 的尾帧留给 `batch-videos`（`with_end_frame` 默认 true）。
质检用 `only_missing:false` 整集重跑（2678，顺带修掉 #388-AB：redo 后 QC 结论仍挂上一轮），
首轮 **9 过 / 16 不合格**。

**「染缸」口径（#388-AC）**：拆解把染缸写进每一镜 `props`，于是 QC 每镜都要求画面里辨出一口染缸——
中近景只露一截缸沿或干脆在画外，VL 从来报不出来，s7/s9/s20/s22 连判「道具没入画」，重出还是同一条判词。
定案：**大件固定陈设（缸/槽/池/罐/炉/管道/传送带/机床）属于场景板置景，不作为逐镜道具硬判**；
只有本镜动作**直接操作它**（同句里点名 + 伸进/塞进/捞出/舀/倒进…）时才硬判。落地在
`frame_qc._is_set_dressing / _set_dressing_in_action`，写法与 #388-W 的家具一档。

**定点重出 6 镜（任务 2679–2684，每镜 2 候选）**：手畸 s5/s6/s15 + 景别偏 s11/s14/s25，复检（2685）
后整集 **15 过 / 10 不合格**（原 9 过）：s5 转 pass（88 分）；s9/s20/s22 靠新口径转 pass；
s7 仍 fail 但换成真问题「排班表没入画」；s6/s15 指缝粘连仍在（指尖距/掌长 0.063–0.071 < 0.1）；
s11 重出后多出一口「大水槽」（画面里多出镜头卡没写的东西）；s14/s25 特写仍偏成中景。

[`docs/img/p27_ep15_frames.png`](docs/img/p27_ep15_frames.png)（2200×3950，25 格首帧对照，9:16 原比例）

**屏幕/道具特写只留动作与屏幕内容（#388-AD）**：用户口径——屏幕、道具特写不注入角色服装与配饰句，
只保留动作与屏幕内容。四处落点同改（拆解路径的 `char_looks` 与短串 `_cs`、重组装路径的同两处）：
新增 `_is_extreme_close`（只认特写/大特写）+ `_closeup_face_only`（按 `_FACE_KEEP_RE` 逐 token 只留头面部锚）；
`_PART_FACE_ZH` 去掉裸单字 `眼`（"刺眼的红光"曾被当成拍脸，害得纯屏幕镜塞进全套 bible 外观）；
新增 `_SCREEN_PROP_RE` 给屏幕类特写单独一条后缀。

**同一处踩出来的三个自我投毒（#388-AE / #388-AF）**：

| 症状 | 根因 | 修法 |
| --- | --- | --- |
| s14 人类调度员长出"骨爪" + `no metal / no cybernetic parts` | `_nonhuman_clause(x, {"_self": x})` 拿外观串本身当判据，输出写回 `char_looks_json` 后下一轮命中自己；`_strip_human_words` 又把人味词吃掉 | `_NONHUMAN_CLAUSE_MARK` 幂等闸 + `_HUMAN_LOOK_RE` 人类闸 |
| s25（纯屏幕镜）画出一双骨爪 + 穿制服的人 | 屏幕后缀原文里写着 `no face`，命中 `_NONHUMAN_RE`，末尾被当成非人镜追加爪约束 | 后缀改肯定式；新增 `_NO_PERSON_FRAME_RE`，纯物件帧整段跳过非人分支 |
| s25 一律出成"人举着手机"的中景 | ① 人体守卫 `five fingers on each hand` 被追加到纯屏幕镜；② 脸锁/立绘参考图照旧喂进编辑通道 | 物件帧跳过 `ensure_shot_guards` 并清理存量人体守卫串（`_strip_person_guards`）；`_obj_only_shot` 认屏幕标记 → 不喂人像参考 |

另外补一条景别锁：`negative_lib.KIND["closeup"]`（中景/半身/全景/远景等），`_neg_add_kind` 在特写/大特写镜
把这条挂进负向——正向里的"景别"最容易被服装与环境词稀释，只靠负向才钉得住。

**s6/s15 改构图（同一轮）**：s6 改为"左手手背朝镜头、四指并拢、指节点红圈、指尖不入画"，
s15 改为"面部特写、双手垂在画外"。英文动作缓存在 `key_frame_prompt`，改中文 `subject_action` 不生效，
所以两镜按英文从句直接追加进 DB 的 `image_prompt` 与 `key_frame_prompt`。

**本轮定点结果**：s6 手畸判词消失（只剩「排班表没入画」，实际上是入了画，VL 漏读）；
s15 手畸判词消失；s11 转 pass（94）；s25 转 **100 分全过**（纯屏幕特写：整帧一块手机玻璃 + 红色 00:00）；
s14 仍判「特写偏成中景」，画面已到胸上，属 9:16 竖构图下模型对极特写的固有回弹，留待下一轮（可用拆成道具定格特写镜解决）。

整集复检（任务 2703，25 镜）：**15 过 / 10 不合格**，与上一轮的"15 过"数量相同但**内容全换了**——
**手部畸形类判词归零**（s6/s15/s14 三镜的指缝粘连、指序错位全部消失），
剩下 10 镜里 5 镜是「内容与动作不符」（VL 措辞严格，肉眼逐镜检查动作都在），
2 镜是「排班表没入画」（纸在画内，VL 漏读），s12「染缸外形畸形（局部特写放大了它）」是这轮新暴露的真问题。

**镜头卡点名道具、props 却是空的（#388-AH）**：s24 的卡是"手指悬在屏幕上方两毫米"，
但拆解没把手机登记进道具表，于是提示词里屏幕一次都没出现——出图是一只没有前臂的干裂老手
悬在缸口上方（用户问"这是什么"）。三处真空叠加：`props` 为空、动作里的"屏幕"被
`_PART_OFF_ZH` 从部位特写里拦掉、最后落到"只留头面部锚"的分支，剥出一句跟画面无关的
`male, 40 years old, messy black hair`。
修法：`_prop_closeup_vars` 开头加屏幕分支，**先于"没有道具就退货"**——动作含屏幕词 +
含手部词 + 无面部词，就走屏幕微距后缀（屏幕填满画面、单根指尖从上缘入画、指尖连着留在
画外的前臂），末尾保留 `object only, no person in frame` 让参考图与期望人数一起归零。
判据侧：`hands` 原来"未检出手"一律跳过，现在"真特写 + 动作点名了手 + 非纯物件帧"却一只都
检不到，判 fail「手没成形」——s24 旧帧就是这样被 82 分放过的。

**前景巨手（#388-AG）**：s10 出图后右下角横着一只约三倍大的手、没有前臂接进画面（剪影读作"巨人伸手"），
而整镜 82 分 pass——手部关键点只抓到她自己那只（前景手被边缘裁切 + 暗红光，palm 0 命中，
YOLO 档训练域是 X 光片、默认关），VL 只数到 1 人，比例判据只管头/身比。
修法：提示词补"双手与头同宽、各自连前臂、缸沿 1.2 m"的真实尺度锚（重出后 94 分 pass），
质检新增第 14 项 `hand_scale`（挂在 Q7 同一问，不多花一次调用）。
**实测局限**：qwen3-vl 2b 对旧巨手帧答 `mismatch: false`，8b 本机 8G 显存跑不完 ——
这条判据对新帧有效、对真巨手不可靠，要真抓得住得让 `hand_qc` 的裁片档在"边缘有大色块"时也触发。

[`docs/img/p27_s10_handfix.jpg`](docs/img/p27_s10_handfix.jpg)（s10 修前/修后）

---

## 本轮（#386，2026-12-25）17 张界面全部重截，并新开一轮民国悬疑冒烟

### 一、截图：换掉 535 px 的内置面板

README 顶部十页界面停在 2026-12-24（P25），配置七页更早（12-21 的 P21）。这期间 UI 动了不少地方
（#381 锚点库徽标、#369 集数卡、表情公式库入口、画布「铺满素材」），旧图已经对不上现在的界面。

**旧办法的问题**：内置浏览器面板视口只有 **535×449**，字糊成一片；右下角「生成中预览」浮层
（`position: fixed; bottom: 58px`）还常把正文压掉一块。

**新办法**：Playwright 驱动本机 Chrome 无头渲染 —— `viewport 1600×1000` + `device_scale_factor 1.5`，
成图 **2400×1500**；深链 `?stage=xxx&project=25` 逐页直达，每页等 3.2 s 让缩略图/首帧加载完；
截图前注入一条 CSS 收掉预览浮层；画布页先点「✨ 铺满素材」（铺出 48 节点 / 115 连线）再「适配视图」；
配置七页点左下 ⚙️ 开模态后逐个 tab 点过去，每个 tab 等 2.6 s。

脚本 `backend/_shots386.py`（`_` 前缀，按仓库惯例不入库）。

| 产出 | 路径 | 张数 |
|---|---|---|
| 十个工作阶段 | `docs/screenshots/p25/p25_01..10` | 10 |
| 后台配置七个页签 | `docs/screenshots/p21/p21_settings_1..7` | 7 |

### 二、冒烟：P26 民国悬疑，一句话到成片

题材选民国悬疑探案（室内场景多、8 GB 显存友好，且与此前玄幻 / 都市 / 盗墓 / 3D 国风 / 动漫 / 歌曲题材都不重复）。
走的是纯 API 路径：`POST /projects` → `/outline` → `/write-script` → `/breakdown` → `/confirm-candidates`
→ `/full-pipeline`，每一步都把 task_id 记在 `backend/_smoke386.json` 里，可断点续跑。

| 阶段 | 结果 | 耗时 |
|---|---|---|
| 建项目 + 大纲 | 1 集 / 3 角色（顾长风、阿七、师父陆远山） | 48 秒 |
| 剧本 | 影视标准格式正文 | 2 分 00 秒 |
| 拆解 | 6 场景、**26 实镜**（总时长 97 秒），逐镜三字段 + 镜头账本 | 34 分 |
| 集数卡 | 拆完自动补 **idx 0「第 1 集」+ idx 27「全剧终」**（单集剧走 finale 分支，不是「未完待续」） | 秒级 |
| 确认候选 | 3 角色 / 6 场景 / 8 道具 = **17 张**资产图，全部落地 | 约 1 小时（串行队列） |
| 首帧 → 视频 → TTS → 成片 | `full-pipeline`（任务 2610），共 70 步 | 跑动中 |

冒烟现场的资产页（这张就是本轮 P26，风格锁写着 `anime_2d`）：

![P26 资产页（本轮冒烟现场）](docs/img/p26_assets_smoke.png)

### 三、这轮冒烟暴露的五个问题

1. **道具抽取把时代错的东西也当关键道具**：8 个道具里有「手机（全片出现 7 次）」——故事设定民国二十三年，
   不该有手机；「枪口」还被当成独立道具与「枪」并列。抽取只按词频排序，没有时代一致性与整体性判定。
   上面那张资产图里，道具第一位就是一台**翻盖手机**，配的是民国当铺的场景板。
2. **`POST /projects` 不带风格 → 落到默认 `anime_2d`**：API 建出来的 P26 被锁成 2D 动漫，拆解与出图全按动漫走；
   于是民国探长穿的是现代西装衬衫、师父像现代老人。要写实得再 `PUT /projects/26 {"style_preset":"film_noir"}`
   并重刷提示词。UI 建项目时是先选风格，所以这条只在走 API 时踩到。
3. **`confirm-candidates` 是长同步接口**：17 个资产要逐个补槽位（本地 LLM）+ 建任务，实测 **60 秒以上**才返回，
   客户端 60 s 超时会报 `ReadTimeout`，但服务端其实已经把任务全排上了。脚本侧要么把超时放到 300 s，要么事后按任务列表核对。
4. **拆解返回值的口径容易踩**：`GET /episodes/{eid}/breakdown` 返回的是**任务记录**（`status` / `result`），
   候选在 `result.candidates` 里；按 `bd["characters"]` 取会恒为空 —— 第一版脚本就是这么把 3 角色 8 道具全"确认"成 0 个的。
5. **拆解漏填 `char_looks`（外观锚词）**，靠 preflight 兜底：`full-pipeline` 开跑前的体检返回
   `已从角色圣经回填 26 镜的外观锚词（char_looks 原本为空）`，`looks_filled: 26`。
   角色一致性最终没崩，但这一步本该在拆解里做完，现在等于每次都要靠入口体检救一次。
   **（#387 已修）**：查库发现拆解返回的角色候选只有 `name` + `description`，外观槽位全空；
   现在拆解尾段会先对空槽位角色做一次批量设计补全，再装配提示词，`char_looks` 随拆解直接落库
   （实测三个角色补出「服装 + 痣/疤 + 肤色 + 发型 + 标志配饰」五项齐全的锚点）。

## 本轮（#385c，2026-12-25）ref2va 架 4 步蒸馏 LoRA：兼容成立，13 分钟压到 3 分 20 秒，但运镜收敛变弱

一句话：**兼容性成立**，但**只在有尾帧的镜头上划算**。ref2va 底模 + 官方 ref2v 同族
4 步 LoRA（`minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16`）配 #385b 的 guide 拓扑，
生产链路 **13 分 06 秒 → 3 分 20 秒（3.9×）**，首帧仍锁住、无 pika6 式糊块；
代价是无尾帧镜头的运镜收敛更弱，末帧被推成手部大特写。已落成 `vid_h3_ref2va_lora4` 档，
**默认档未动**（仍 `vid_h3_ref2va` 25 步）。

![4 步 LoRA 对照](docs/img/h3_ref2v_lora4_ab.png)

### 一、先确认有没有"同族"的现成 LoRA

`models/loras` 里其实早有 ref2v 专用蒸馏 LoRA（此前从未接过）：

| LoRA | 体积 | 用途 |
| --- | --- | --- |
| `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16` | 1.82G | ref2v 官方同族 4 步 ← **采用** |
| `minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16` | 1.82G | ref2v 官方同族 8 步（对照） |
| `minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16` | 1.82G | turbo 生产档那只，跨底模硬套（对照） |
| `minimax_h3_turbo_v4_step600_ema_DasiwaREF2VAHybridV1_0_...` | 0.74G | 社区混血，未测 |

所以这一项不必赌"跨底模兼容"，官方本来就有 ref2v 专用的 4 步。跨底模（fl2v 那只）也顺手测了，
用来确认"LoRA 通路本身与底模无关"这个前提。

### 二、三组探针（同镜 shot192 / 544×960 / 124 帧 / seed 0）

探针直接打 ComfyUI HTTP，绕开生产代码；拓扑一律是 guide 版，只加一个 `LoraLoaderModelOnly`
并把 `BasicScheduler.steps` 从 25 改掉。

| 变体 | LoRA | 步数 | 第 0 帧差 | 第 123 帧差 | 帧锐度 | 耗时 |
| --- | --- | --- | --- | --- | --- | --- |
| ref4 | ref2v 官方 4 步 | 4 | 6.27 | 54.0 | 2.55–3.00 | **2 分 40 秒** |
| ref8 | ref2v 官方 8 步 | 8 | 6.74 | 59.4 | 2.58–2.93 | 4 分 40 秒 |
| fl4 | fl2v 4/8 步（跨底模） | 4 | 5.73 | 85.8 | 2.74–3.69 | 2 分 40 秒 |

参照线：25 步 ref2va 的帧锐度是 2.09–3.16，turbo 4 步 2.21 —— 三组都在同档，**没有糊块**。
首帧差 5–7/255 与 #385b 的 5.85 同量级。fl4 的动作幅度最大，但末帧把剑画成"插进金色托座"，
道具造型跑偏，只作对照不采用。

### 三、生产链路实跑（task 2589，seed 1234567）

探针不能代表接线，还是走 `POST /api/shots/192/video`：

| 做法 | task | 耗时 | 第 0 帧差 | 第 60 帧 | 第 123 帧 | 末帧景别 |
| --- | --- | --- | --- | --- | --- | --- |
| 25 步（#385b 生产档） | 2588 | 13 分 06 秒 | 13.65 | 103.6（f110） | 104.8 | 中近景，半身 |
| 4 步 + LoRA | 2589 | **3 分 20 秒** | 22.79 | 30.4 | 59.4 | **推成手部大特写** |

第 0 帧 22.79 不是重画：视觉核对与已审首帧同构图（跪地 + 悬浮断剑 + 雾山 + 右侧石龛），
差异集中在细节锐度与整体曝光；84.1 那次是整幅重画成"白衣束发正中特写"，两者不同性质。
（同 seed 0 下 4 步 6.27 vs 25 步 5.85，说明 4 步的锁帧能力本身不比 25 步差，
22.79 与 13.65 的差落在 seed 噪声范围里。）

### 四、真代价：无尾帧时运镜会推过头

25 步末帧还在中近景（半身、脸清楚），4 步末帧直接推到手部大特写，而且推得快
（f060→f090 差 30→59），伴随手指解剖变糊。属蒸馏轨迹偏离：4 步没有足够步数把
"推镜幅度"收敛回提示词约束的景别。

**适用范围因此有条件**：

- 有真尾帧的镜（`needs_end_frame` 且 `end_frame_path` 有值）→ `AddGuide@-1` 把末帧钉住，
  运镜漂不出去，4 步档优先用这类镜；
- 无尾帧的镜 → 运镜自由度全在模型手上，仍建议 25 步或 turbo；
- 该镜（shot 192）恰好是 `needs_end_frame=1` 但 `end_frame_path` 为空 —— 实际按无尾帧走，
  也就是 4 步的最差场景。

### 五、落地清单

| # | 文件 | 改动 |
| --- | --- | --- |
| 1 | `backend/workflows/video_h3_ref2va_guide_lora4.json` | **新增**：guide 拓扑 + `LoraLoaderModelOnly`(116) + `steps=4`，其余节点不动 |
| 2 | `backend/app/services/shot_service.py` | `VIDEO_WF_BY_MODEL` / `_R2V_FAMILY` / `_R2V_TPL` 各加一档；`_EST` 加耗时文案 |
| 3 | `backend/data/models.yaml`（不入库） | 新增 `vid_h3_ref2va_lora4` 档，`auto: false` |
| 4 | `docs/img/h3_ref2v_lora4_ab.png` | 5 行 × 3 列实测表（上两行生产、下三行探针） |

**默认档没动**：`vid_h3_ref2va`（25 步）仍是「带参考图」的默认，`vid_h3_ref2va_lora4` 是可选快档。
整集默认开 4 步前，建议先在一集里挑 3–5 个**有尾帧**的镜实跑验收。

### 六、遗留

- 无尾帧镜的运镜约束还没解：可试 ① 提示词里显式写景别不变（当前已有"景别锁定"约束但 4 步压不住）；
  ② 给这类镜补尾帧（沿用同构图尾帧，等于把运镜钉死）；③ 6 步中间档（成本约 5 分钟）。
- 8 步档（4 分 40 秒）质量与 4 步无显著差，性价比低于 4 步，不单独接档。

## 本轮（#385b，2026-12-25）ref2va 也能锁首帧：参考图与 keyframe 共用一条 conditioning

一句话：**「既吃参考图又锁首帧」做成了**。ref2va 底模先出参考图条件（`MiniMaxH3ReferenceToVideo`），
再用 `MiniMaxH3AddGuide` 把第 0 帧写进**同一条 conditioning** 的 `minimax_keyframes`，两条通路并存。
`vid_h3_ref2va` 已改走新模板 `video_h3_ref2va_guide.json`：同镜同 seed 下第 0 帧与已审首帧差
**13.6/255**（#385 的纯参考档是 84.1/255），耗时 **13 分 06 秒/条**。

![首帧锁定对照](docs/img/h3_ref2va_firstframe_lock.png)

### 一、先证一个前提：ref2va 权重到底认不认 keyframe

#385 的结论是"参考档不锁首帧"，但那条链走的是 `MiniMaxH3ReferenceToVideo` —— schema 里
**根本没有** first_frame / last_frame。到底是"权重不吃 keyframe"还是"模板缺这条输入"，两者后果完全不同。
于是先搭一份纯 i2v 模板（`video_h3_ref2va_i2v.json` = ref2va 权重 + `MiniMaxH3ImageToVideo` 首尾帧）跑同镜：

| 做法 | 模板 | 第 0 帧与已审首帧差 | 耗时 |
| --- | --- | --- | --- |
| turbo 4 步（既有基准） | `video_h3_turbo.json` | 4.5/255 | 4 分 03 秒 |
| ref2va + 纯参考图（#385） | `video_h3_ref2va.json` | 84.1/255 → 重画 | 15 分 38 秒 |
| **ref2va + ImageToVideo 首尾帧** | `video_h3_ref2va_i2v.json` | **5.5/255 → 锁住** | 14 分 17 秒 |

结论：**ref2va 权重认 keyframe 通路**，#385 那个"不锁首帧"是模板缺输入，不是权重缺能力。
（差值的算法：把该片第 0 帧缩放到首帧尺寸后逐像素平均绝对差，0–255 制；turbo 与已审首帧同源
所以只有 4–5 的 VAE 重建噪声，重画则直接 80+。）

### 二、真正要的形状：参考图 + 首帧锚挂在一条 conditioning 上

读 `comfy_extras/nodes_minimax_h3.py` L182–256：`MiniMaxH3AddGuide` 取
`positive[0][1].get("minimax_keyframes", [])` **append** 一条 keyframe 后
`conditioning_set_values` 写回 —— 它作用在**已有**的 conditioning 上，不会清掉参考图 block。
所以接线是这样：

```
104 MiniMaxH3ReferenceToVideo   <Picture 1..N> → positive + AV latent
 └ 120 MiniMaxH3AddGuide(frame_idx=0,   image=110 首帧)
    └ 121 MiniMaxH3AddGuide(frame_idx=-1, image=111 尾帧)
       └ 108 BasicGuider → 109 SamplerCustomAdvanced(latent_image=104:1)
```

同镜实测：第 0 帧差 **5.9/255**、13 分 32 秒/条，参考图 3 张（首帧 / 沈砚三视图 / 场景主图）。

### 三、接进生产链路时踩到的坑：无尾帧时末帧会被拉回首帧

没有真尾帧的镜，`LoadImage@1` 会退回首帧"防空跑"（既有口径）。如果 `121` 还挂在图上，
等于**末帧也被钉在首帧上**。task 2587 就是这么跑的：

| 帧 | 121 在链（2587） | 摘掉 121（2588） |
| --- | --- | --- |
| 第 0 帧 | 7.3 | 13.4 |
| 第 110 帧 | 126.7（已跑飞成灯笼特写） | 103.6 |
| 第 123 帧 | **28.2（弹回起手构图）** | **104.7（动作推进到位）** |

![末帧回位对照](docs/img/h3_ref2va_lastframe_ab.png)

修法：无尾帧时把 `121` 从图里摘掉、`BasicGuider.conditioning` 直接吃 `120`。改完重跑一镜（2588），
末帧不再回位，首帧仍锁住。**这是本轮唯一的真缺陷，只有真跑生产链路才暴露**——探针那两条是手写
workflow，尾帧一律喂首帧，同样有回位，只是当时没抽末帧看。

### 四、改了哪几处

| # | 位置 | 改动 |
| --- | --- | --- |
| 1 | `backend/workflows/video_h3_ref2va_guide.json` | **新增**：ReferenceToVideo + AddGuide@0/@-1，不预置参考图 LoadImage（交给 `video_refs.attach` 注入 200+ 号节点） |
| 2 | `backend/workflows/video_h3_ref2va_i2v.json` | **新增**：ref2va 权重 + ImageToVideo 首尾帧（对照组，也是"参考图凑不出来"时的退路） |
| 3 | `shot_service._R2V_TPL` | `vid_h3_ref2va` → `video_h3_ref2va_guide.json`（原来是 `video_h3_ref2va.json`） |
| 4 | `shot_service.generate_shot_video()` r2v 分支 | 模板里有 `MiniMaxH3AddGuide` 才注入 `LoadImage@0/@1`（其余 r2v 模板没有 LoadImage，硬塞会抛"模板中不存在节点 class_type=LoadImage"）；无尾帧时摘 `121` 并改 Guider 输入 |
| 5 | `backend/data/models.yaml`（不入库） | ref2va 的 `workflow` / `label` / `weight` 文案对齐到 guide 模板 |
| 6 | `shot_service._EST` | 进度条文案改成"ref2va 专用底模 + AddGuide 锁首帧" |

### 五、口径、代价与遗留

- **默认档不变**：普通镜仍 `turbo`（4 分钟/条），只有明确要参考图的镜才走 `ref2va`。
  区别是现在走 ref2va **不再牺牲开场**，硬切点不会因为"开场被重画"而跳。
- **代价**：13 分钟/条 ≈ turbo 的 3.2 倍。一集 24 镜全开要 5 小时以上，所以"按镜分派"仍然是必要的。
- **遗留**：ref2va + turbo 4 步 LoRA 是否兼容还没验（雷达待办第 ③ 条）。若兼容，13 分钟可望压到 5 分钟量级，
  那时"参考档整集默认开"才真正划算。
- 观察项：2588 这条中后段自己把镜头推成了近景（本镜标注是"推"），推的幅度比 turbo 明显 ——
  运镜幅度是否需要额外约束，等下一批 3 镜 A/B 再看。

### 六、自检

`backend/_selfcheck385b.py` **25 项全绿**：guide 模板节点拓扑（两只 AddGuide 的 frame_idx / positive /
latent 引用、Guider 默认吃 121、LoadImage 只有 110/111）、i2v 对照模板、`_R2V_TPL` 映射、
无尾帧摘 121 的两处代码、`models.yaml` 档位、两份实测产物与两张对照图。

---

## 本轮（#384b，2026-12-25）动作 8 格按新配方补出，以及"续跑＝整批重画"这个真 bug

一句话：**沈砚的习惯动作 8 格已经全部按 #384 的配方（胸像/立绘 init + 固定 seed + edit 带脸特写）
出齐**；补跑过程中撞上一次整机蓝屏，暴露出"看门狗续跑不是补缺、而是把整批重画一遍"的 bug，已修。

![沈砚习惯动作 8 格](docs/img/charlib_action8_locked.png)

### 一、8 格落盘明细

补跑前只有 `整袖拢手 / 背手而立 / 抱臂而立` 三格是按新配方出的，其余 5 格还是 #381 的旧图
（脸型、肤色、发际线都不是同一个人）。这一轮把 6 格补齐：

| # | 槽位 | 项 | 最终落盘 | seed | 出图时间 |
| --- | --- | --- | --- | --- | --- |
| 1 | 01 | 整袖拢手 | `..._01_00004_.png` | 6408111 | 00:15（上一轮） |
| 2 | 02 | 背手而立 | `..._02_00006_.png` | 6416030 | 00:19（上一轮） |
| 3 | 03 | 抱臂而立 | `..._03_00007_.png` | 6423949 | 01:32 |
| 4 | 04 | 拂袖转身 | `..._04_00004_.png` | 6431868 | 01:37 |
| 5 | 05 | 举壶仰饮 | `..._05_00003_.png` | 6439787 | 01:41 |
| 6 | 06 | 单膝点地 | `..._06_00005_.png` | 6447706 | 01:45 |
| 7 | 07 | 单掌竖胸 | `..._07_00005_.png` | 6455625 | 01:56 |
| 8 | 08 | 拱手作揖 | `..._08_00008_.png` | 6463544 | 02:10 |

单格耗时实测 **252 秒 / 241 秒**（空载 8G 卡，832×1216，edit 通道），和"约 4 分钟/张"的口径一致。
seed 是 `(角色 ID × 100003 + 槽位 × 7919) % 2^31-1` 派生的：同角色同槽位永远同一个 seed，
所以"改 denoise 再比一次"才是可控的对比，而不是每次重新抽卡。

### 二、中途撞上一次整机蓝屏（不是代码崩）

| 时间 | 事件 |
| --- | --- |
| 01:28 – 01:45 | 续跑 6 格，前 4 格正常出图（`抱臂 / 拂袖 / 举壶 / 单膝`） |
| **01:46:48** | 整机蓝屏 `0x0000003B`（`c0000005`），任务停在第 5 格 |
| 01:47:20 | 看门狗（计划任务，SYSTEM）自启，01:47:37 后端就绪、01:49:54 ComfyUI 就绪 |
| 01:49:54 | 看门狗自动"继续"任务 —— **从第 1 格开始重画**（见下一节） |
| 01:52 – 02:00 | 人工取消、只按缺的 2 个 key 重提，`单掌竖胸` + `拱手作揖` 493 秒出完 |

蓝屏是这台机器已知的老毛病（8G 显存 + 大模型换页，历史上就 `0x3B / 0x7E / 0x20001`），
属于内核态，`app/__init__.py` 里那两道守卫（PyYAML C 加速器、httpx SSL 上下文）挡不住 ——
**用户态崩溃能挡，内核态蓝屏只能靠看门狗自愈**。这条边界值得写进脑子：
看到一个任务"突然 interrupted 且日志干净"，先看系统日志有没有 `BugCheck`，别急着翻代码。

### 三、真 bug：看门狗的"继续"是整批重画，不是补缺

看门狗对 `character_library` 的续跑方式是 `POST /api/tasks/{id}/retry`，而 `retry` 沿用原
`params_json` —— 里面的 `redo=true`。但生成侧 `generate_character_library()` **从来不读 `redo`**，
它只按传进来的 `keys` 逐项重画。两个事实一叠加：

- 任务本来跑 6 格里已出好 4 格，看门狗一"继续"，6 格从头再来；
- slot 固定 + seed 固定 → 新产物和旧产物**同名**，覆盖前没有任何提示。

实测这一晚看门狗连着触发两次（01:49:54 与 02:00:25），两次都想重画 6 张：
一次被我取消，一次被我发现后取消。按 4 分钟/张算，白烧约 48 分钟 GPU。

### 四、修法（两处，十来行）

1. `backend/app/api.py` — `retry_task()`：`character_library` 的续跑一律把 `redo` 落成 `false`
   并写回 `params_json`（"继续"的语义是补缺，不是重来）。
2. `backend/app/services/asset_service.py` — `generate_character_library()` 里加了补缺分支：
   `redo=false` 时，若该槽位已有产物文件，直接计入结果并 `continue`，不碰 GPU。

实测（拿一条打断在 2/8 的老任务验证）：`retry` 后 `redo` 自动变 `false`，
8 格 **8/8 全部跳过，耗时 0 秒**，产物一个字节没动。改之前这条要跑 32 分钟。

### 五、遗留：`拱手作揖` 的雾化重影不是参数问题

第 8 格出来是"整幅半透明 + 双手合十重影"，和其它 7 格明显不同档。同 seed 把 denoise
从 0.62 降到 0.55 重跑一次（即 `_08_00008_.png`），**结果几乎一模一样**：

![拱手作揖 denoise 对照](docs/img/charlib_salute_dn_ab.png)

结论：缺陷来自**立绘本身的袖口/下摆就是半透明雾化**，edit 通道原样继承，负向词
（`ghost / afterimage / semi-transparent figure`）压不住。要么接受它当"角色特征"，
要么回到底层把立绘那件袍子的雾化重画一遍——不属于锚点配方能解决的范围。

---

## 本轮（#385，2026-12-25）分镜默认档定死：带参考图一律 ref2va，其余一律 turbo

一句话：**镜头要参考图就走 `ref2va`（参考图专用底模），不要参考图就走 `turbo`（4 步 LoRA），
转场镜一律 turbo**。同时把"这档到底值不值"的实测数记进研究雷达，挂成一条待办。

![配置-两个视频档](docs/img/ui_h3_ref2va_setting.png)

### 一、改了哪五处

| # | 位置 | 改动 |
| --- | --- | --- |
| 1 | `settings.DEFAULTS` + `backend/data/settings.yaml` | `models.ref_video` = `vid_h3_ref2va`；`models.default_video` 从 `vid_wan21_480p` 改 `vid_h3_turbo` |
| 2 | `shot_service.REF_VIDEO_MODELS` | 收进 `vid_h3_ref2va` 并**放首位** —— 之前它不在白名单，配置页下拉收不到、单镜接口还会直接拦 |
| 3 | `api._model_options()` | `ref_video` 组按白名单顺序排序，默认档 ref2va 显示在第一位 |
| 4 | `shot_service.generate_shot_video()` | 本镜被显式要参考图（`video_refs / r2v`）而档位还停在 turbo 时，**自动升格**到 ref2va |
| 5 | `shot_service.generate_transition_clip()` | 转场遇到 ref2va/r2v 家族**改派 turbo 模板**（这几个档没有首尾帧输入） |

第 5 条是个存量坑：`VIDEO_WF_BY_MODEL["vid_h3_ref2va"]` 指向 `video_h3_i2v.json`，而那份模板的
`UNETLoader` 是 **fl2va** 权重 —— 也就是说以前"转场选 ref2va"从来没真跑过 ref2va 底模，跑的是
25 步 fl2va 全量，比 turbo 慢得多。现在改成明确改派 turbo，并在日志里写明。

### 二、实测：慢 3.9 倍，而且不锁首帧

同一镜（P25 s1）、同一 seed（1234567）、同参数（5 s / 124 帧 / 544×960），只换档位：

| 档位 | task | 耗时 | 起始帧 |
| --- | --- | --- | --- |
| `turbo`（纯 i2v，锁首帧） | 2533 | **4 分 03 秒** | 与已审首帧一致：小人跪坐在画面下 1/3 |
| `ref2va`（参考档） | 2534 | 15 分 38 秒 | 重画成"白衣束发·正中大特写" |
| `r2v`（fl2va 参考档） | 2531 | 15 分 55 秒 | 同形态，另加一盏灯笼 |

![同镜同 seed 三档对照](docs/img/h3_ref_vs_turbo_s1.png)

原因在架构：ref2va/r2v 走的是 `MiniMaxH3ReferenceToVideo`，schema 里只有 `<Picture i>` 参考图，
**没有 first_frame / last_frame 输入**。首帧只能当第 1 张参考图，25 步下压不住，构图和服装会被
重新设计。所以"整集默认开参考档"会直接让开场与已审首帧对不上、硬切点跳。

**当前口径**：默认档位已按你的决定定死（ref2va），但链路只在"这一镜确实要参考图"时才走它；
按镜分派的细则（多角色同框 / 换装 / 道具锚点镜才用）留在雷达待办里跟踪。

### 三、研究雷达里那条待办

![研究雷达-待办](docs/img/ui_radar_todo385.png)

`backend/data/research/radar.json` 新增 `todo385ref2va`（status `deferred`，适配度 88，列表第一），
内容是这组实测数 + 三条后续：①按镜类型分派的规则；②给 ref2va 底模另搭一份 ImageToVideo 模板实测
（ref2va 是否保留 i2v 条件通路未知）；③ref2va + turbo 4 步 LoRA 是否兼容（若兼容，938 s 可望压到约 300 s）。
`deferred` 条目在下一轮扫描里不会被清掉，正好当"待验证清单"用。
前端 `source` 映射补了 `todo → 自建待办`，未知 source 也不再显示空白。

### 四、自检

`backend/_selfcheck385.py` 12 项全绿：默认档口径（ref2va / turbo 各就各位）、ref2va 归入 r2v 家族、
转场改派路径、模板节点（ref2va 无 `LoadImage`、turbo 有两只）、权重名（`minimax_h3_ref2va_pruned_int8_convrot`）。

---

## 本轮（#384，2026-12-24）表情锚点"锁人"修复：胸像 init + 0.58 去噪 + 稳定 seed；公式库改名、一键出整套 59 条

用户拿 #381 的 8 格表情图投诉：**同一角色的表情图，脸型和肤色都不一样，"像换了三个人"**。本轮把这条链
拆开重做，并顺手把公式库改名、加了一个"整套出图"按钮。

### 一、为什么会"换人"：四个原因叠在一起

| 原因 | 旧做法 | 后果 |
|---|---|---|
| init 太小 | 拿「脸锁小裁图」（只带五官，几百像素）放大到 832×1024 当 img2img 底 | 底图信息不足，模型只能自己编 |
| 去噪太重 | `LIB_EXPR_DENOISE = 0.82` | 重绘 82%，脸型/发际/衣领全被覆盖 |
| 提示词缺肤色 | 表情分支只拼 `identity/face/hair`，**没拼 `costume`** | 肤色、发色、年纪词没进文本，只靠像素，一重绘就飘（第 1/2 张偏冷白、3/4 偏黄、7 偏红） |
| seed 随机 | 每张 `random.randint` | 同一张脸无法复现，返修只能靠运气 |

### 二、四处改动（`backend/app/services/asset_service.py`）

1. **init 换成「立绘裁胸像」**：新函数 `_bust_init()` 从正面全身立绘上按"人高 ÷ 7.5 = 头高"量出取景，
   裁「头 + 颈肩 + 上胸」放大到 832×1024。胸像自带肤色、颈肩、衣领、发际线和原图光影，像素底子给足。
2. **去噪 0.82 → 0.58**：只重绘眉眼嘴角，骨相和肤色从像素继承。
3. **肤色进提示词**：表达式分支把 `costume`（含肤色/发色/年纪词）拼进正向串，像素和文本双保险。
4. **seed 稳定派生**：`(cid × 100003 + slot × 7919) % (2³¹−1)`，同角色同条目的 seed 固定，可以钉住一张脸反复调参对比。

实测（沈砚，P25 角色 64，3 条样本：愤怒瞪眼 / 温柔浅笑 / 愠怒皱眉）——三张同一张脸、同一发际、同一灰麻交领，
不再出现旧图那种"三种脸型三种肤色"。

![旧 8 格 vs 新 3 条一致性对比](docs/img/charlib_expr_consistency.png)

### 三、59 条全量跑完：同一张脸，但"表情强度"是跷跷板

按「🎬 全套出图」把这套图跑满：59 条全部落库（`kind='expr_lib'`，沈砚 P25 角色 64），总览见下。
一致性达标——59 张是同一张脸、同一发际、同一灰麻交领，不再是"59 个相似的人"。

![表情公式库 59 条总览](docs/img/charlib_expr_lib_59.png)

但低 denoise 的代价是**表情幅度被压住**：0.58 下"暴躁怒吼""放声大哭"与"平静"差别很小，
当成生图锚点注入时分不出情绪。做了同条目同 seed 的 A/B（只改重绘幅度）：

![表情强度 A/B](docs/img/charlib_expr_denoise_ab.png)

结论是**不能一刀切**：0.66 对"怒/惊"类收益明显（怒吼那张嘴真开了、眉压下去了），
但对"大笑"这类反而跑偏（笑没收住，变成龇牙），脸也会略瘦。所以默认仍取 0.58，
把强度做成可选档（面板上「稳（最像立绘）/ 标准 / 夸张」三档 = 0.52 / 0.58 / 0.66），
`POST /characters/{cid}/library` 新增 `denoise` 字段，逐条觉得不够再单条调重出。

### 四、四个真 bug（都是这轮跑出来才暴露的）

- **同名函数互相覆盖**：新写的 `_bust_crop(front_path, qw, qh, prefix)` 与文件后部出三视图胸像格的老函数
  `_bust_crop(im, aspect)` 重名，后定义的把先定义的整个覆盖，运行时直接
  `takes 2 positional arguments but 4 were given`。现改名 `_bust_init`、并在注释里留档。
- **全组失败仍报"完成"**：`generate_character_library` 把每条异常 `except` 掉后继续，最后照样
  `update_progress("完成 0/3")`、任务状态 `done`，界面上看不出来。现在 0 成功会抛错，任务变 `failed` 并给原因。
- **槽位号撞车**：`slot = _LIB_SLOT.get(lib, {}).get(key, 90 + i)` 里 expr_lib 不在槽位表，
  `i` 又是**本次任务内**的循环下标，于是每条都落在 90 / 91 / 92……，文件名同为 `..._64_90_0000X_.png`，
  按 `(cid, slot)` 派生的"固定 seed"也跟着撞。新增 `expression_lib.slot_of()`，按库内固定序号（1–59）取槽位。
- **启动清尸误杀别的进程**：同端口起了两份后端（旧父子只杀了子进程、父进程还在跑图）时，
  新进程一 import `main.py` 就无条件把所有 `running` 标成「服务重启导致中断」——正在跑的那条 59 张任务
  被腰斩在 40/55。现在收尸带时间窗：`started_at` 晚于本进程启动时刻的任务不碰。

### 五、改名 + 一键整套

- 「公式库」→「**表情公式库**」（`LIB_LABELS` + 前端 tab / 取词器 label 一并改）。
- 锚点弹窗新增「🎬 全套出图（59 条）」：一次把 59 条塞进同一个任务，串行跑完（GPU 本来就是串行锁）。
  后端 `redo=false` 只补缺项——已出过的会跳过，所以文案写的是"补出未出的 N 条"，不是"全部重出"。

![表情公式库面板：59 条 + 强度三档 + 全套出图](docs/img/ui_expr_lib_sheet.png)

---

## 本轮（#383，2026-12-24）Pika Flex 6 步 × ref2va：接线成功、快 3.1×，但出糊块，两版一并判废

「参考生视频能不能也压到 6 步」这条线接通了：盘上那两份 Pika 蒸馏 LoRA 里，ref2va 那只
（`pika_h3_flex_ref2va_v1_bf16`）从来没用过，本轮照官方模板 `video_pika_h3_flex_ref2va.json`
落成新档 `vid_h3_pika6_r2va`（`ref2va_pruned_int8_convrot` 底模 + LoRA 1.0 + `lcm` +
七断点 `ManualSigmas`，参考图装配与 `vid_h3_ref2va` 共用）。实跑 task 2560：
**303.0 s 出片，比 int8 的 937.9 s 快 3.1×**，日志「采样 1/6」正常推进。

**但抽帧一看是糊块**：整片只有蓝紫色块与几个深色斑团，没有人形、没有试剑台、没有剑。
回头抽同镜同 seed 的 `vid_h3_pika6`（fl2va 6 步）——**同样糊，形态一模一样**；而
`vid_h3_ref2va`（25 步）与 `vid_h3_turbo`（8 步 LoRA / 4 步）在同一台机器、同一只 VAE 上画面正常。

| 假设 | 做法 | 结果 |
|---|---|---|
| VAE 不配 | 换官方同款 `minimax_h3_video_vae_int8_convrot` | 3 GB int8 VAE 与 20 GB 底模抢显存，17 分 45 秒没跑完一轮，中断回滚 |
| 采样器不对 | 换 `res_multistep` | 每步约 7 分钟，6 步要 40+ 分钟，取消 |

结论：Pika Flex 是**满分辨率蒸馏**（官方 1344×768 + `ResolutionSelector`），8G 只能跑 544×960
（面积约 1/2.4），6 步没有容错空间，直接塌成色块。两档都标 `broken: true`
（下拉隐藏、点名提交 400），工作流留盘并写了判废说明。想要「参考图 + 快」现阶段只能吃
`vid_h3_ref2va` 的 ~940 s，或退回无参考图的 `vid_h3_turbo`（437 s）。

![Pika Flex 6 步与正常档的四格对照](docs/img/h3_pika_broken_ab.png)

顺手修了侧车记账：`ManualSigmas` 档原本会把 `steps` 写死 25，改成按 sigma 断点数 - 1 记、
`scheduler` 记 `manual-sigmas`，否则按原配方区间重拍会走出另一条 sigma 链。

---

## 本轮（#382，2026-12-24）表情提示词公式库：59 条中文公式进库，可取词、可按条出图

把一份《AI 人物表情提示词公式》图表（七大情绪类共 59 条 + 末尾 11 个通用光影词）做成程序里的第三套表情资产：
**手动点名用**。前两套是 `director_skills.MICRO_EXPRESSION`（自动注入的 10 档微表情，每档压到 22 词）
和角色锚点库的 8 项常用表情（#381）；这两套都要求"短"，装不下"苹果肌饱满 + 露 6–8 颗牙齿 + 眼尾弯成月牙"这种细度，
所以公式库单独一份，条目自带中文原文（给人读、对剧本）与英文串（给 CLIP/Qwen 读）。

| 组 | 条数 | 例 |
|---|---|---|
| 一 · 愉悦笑意类 | 18 | 元气微笑 · 大笑 · 偷笑 · 傲娇冷笑 · 心动羞涩 · 腹黑笑 · 狡黠坏笑 |
| 二 · 悲伤情绪类 | 8 | 苦笑 · 委屈瘪嘴 · 隐忍落泪 · 放声大哭 · 怅然叹气 |
| 三 · 愤怒鄙夷类 | 8 | 假笑 · 愤怒瞪眼 · 暴躁怒吼 · 冷笑嘲讽 · 轻蔑斜睨 |
| 四 · 惊讶茫然类 | 5 | 惊讶瞪眼 · 错愕失神 · 震惊捂嘴 · 茫然发呆 |
| 五 · 冷淡疲惫类 | 8 | 高冷面无表情 · 慵懒淡漠 · 困倦打哈欠 · 困倦眯眼 · 慵懒犯困 |
| 六 · 坚定决绝类 | 3 | 坚定眼神 · 决绝皱眉 · 倔强不服输 |
| 七 · 复杂细腻情绪类 | 9 | 心虚躲闪 · 忐忑不安 · 怀念怅然 · 警惕戒备 · 故作镇定 · 尴尬抠手 |

英文串照三条硬规矩写：只写**可观测的肌肉与光影**（眉/眼睑/瞳孔/嘴角/颊/下颌 + 光位），不写"他很开心"；
正向串里**不出现 no / not**（会被当名词画出来，"没有笑意"写成 `warmth absent from the eyes`）；
头/颈/手位移单独成句（`chin raised` / `head turned to one side`），否则改不动姿势。
11 个光影词（暖黄漫射光 / 柔光逆光 / 窗边落日柔光 / 冷蓝侧光 / 冷硬顶光 / 分割明暗冷光 / 低饱和灰调 …）
可整条替换掉公式自带的光影段，主光情绪不变、只换打光。

**三个入口**

1. **分镜「🎬 动作」面板**：表情状态字段下面多一个「📚 从表情公式库挑一条填进来」，
   按七类筛选或搜中文/英文，点「用这条」就把英文写进 `expression`，保存时随提示词一起重组装。
2. **资产页「🎭 锚点」→「📚 公式库（59 条）」**：每条右边「✨ 出图」用这个角色的脸单独出一张表情锚点图；
   出的图存成独立一类（`expr_lib`），**不占** 动作/表情/配饰 那 8 项的名额，已出的条目左侧直接显缩略图、可「🔁 重出」。
3. **`GET /api/expression-lib?q=`**：整库或关键词过滤（中文标签 / 中文公式 / 英文串都能搜），条目里带 key、分组、中英全文。

出图复用 #381 定下的表情通道（img2img，init=脸锁裁图，denoise 0.82）。实跑一条「苦笑」验证身份与画风都稳：
同一张脸、同一件灰麻交领，嘴角下撇、眉间收紧、眼神无措——"僵硬弧度"没完全读出来，落在"无奈/委屈"一带，
其余 58 条尚未逐条实跑，英文串是按肌肉写法改的、不是调过的。

![公式库 · 资产页 59 条可筛可出图](docs/img/ui_expr_lib_sheet.png)

![公式库 · 分镜动作面板取词](docs/img/ui_expr_lib_picker.png)

![实跑：沈砚 · 苦笑](docs/img/charlib_expr_lib_bitter_smile.png)

顺手修的三处：队列去重键把"同是 expr_lib 但 custom 条目不同"的两批判成重复（把条目 key 拼进键）、
`_LIB_SLOT` 对公式条目无槽位（改用 90+ 号段，不挤占 8 项的 01–08）、
取词面板一开始做成绝对定位浮层被 modal 的 `overflow` 裁掉（改回行内推入、列表限高 170px）。

---

## 本轮（#381，2026-12-24）角色锚点库：一个角色 8 动作 / 8 表情 / 8 配饰，生图时自由搭配

「角色衣橱」（8 套衣服）之后，角色资产上再挂三组各 8 项：**习惯动作 / 常用表情 / 随身配饰**。
每一项都是"同一个人的另一种状态"——同一张脸、同一套行头、同一个画风，只换姿势 / 换表情 / 多一件随身物。

| 组 | 古代（仙侠/古装） | 现代 |
|---|---|---|
| 习惯动作 8 | 整袖拢手 · 背手而立 · 抱臂而立 · 拂袖转身 · 举壶仰饮 · 单膝点地 · 单掌竖胸 · 拱手作揖 | 双手插兜 · 低头看手机 · 拎领口散热 · 靠墙斜倚 · 抬手伸腰 · 夹烟侧头 · 翘腿而坐 · 回头疾走 |
| 常用表情 8 | 沉静凝视 · 浅笑 · 压抑怒意 · 震惊 · 悲恸 · 讥诮 · 忍痛 · 柔和（古今共用） | 同左 |
| 随身配饰 8 | 佩剑 · 折扇 · 酒葫芦 · 玉佩 · 斗笠 · 念珠 · 判官笔 · 铜铃 | 腕表 · 墨镜 · 打火机 · 手机 · 工牌挂绳 · 工具包 · 烟盒 · 耳机 |

同类里品类互不重复，就是为了能交叉搭配：**「负手缓行 + 讥诮 + 折扇」** 这一句就能把角色换成另一个状态去演一场戏。

**怎么用**：资产页角色卡点「🎭 锚点」→ 三标签页、补齐 / 单组重出 / 点图预览；分镜页「参考溯源」里点一下即挂到本镜
（动作 → 姿态与手部词、表情 → 面部肌肉词、配饰 → 多喂一张参考图），只影响这一镜，点第二下取消。
面板底部把选中的三项拼成一句英文锚点句，可复制到任意生图提示词里。

**出图通道是这轮最贵的一课**：表情 t2i 怎么喂都换人、动作 img2img 到 0.62 姿势仍纹丝不动、
双图 edit 会把姿势参考图整张抄走（灰棉袍黑袜皮鞋全带过来）。最后定成两条：**表情 img2img（init=脸裁图）、
动作/配饰单图 edit（init=立绘，指令要求"原站姿必须完全消失"，负向压掉 ghost/afterimage）**，
验证表与踩坑写在 [CHANGELOG #381](CHANGELOG.md)。

顺手修掉三个真 bug：队列去重键把动作/表情/配饰三批判成"同一目标"直接取消、锚点面板拼出 `p=undefined`
导致整排图 422、以及 `EXPR_DENOISE` 与设定卡表情格撞名（以为在跑 0.5、实际一直 0.82）。

![角色锚点库 · 习惯动作](docs/img/ui_library_action.png)

![角色锚点库 · 常用表情](docs/img/ui_library_expression.png)

![角色锚点库 · 随身配饰](docs/img/ui_library_accessory.png)

选三项拼一句（动作 + 表情 + 配饰），一键复制或直接挂到分镜：一次挂载只对本镜生效，点第二下取消。

![锚点组合](docs/img/ui_library_pick.png)

分镜页「参考溯源」里同一个角色的三组图平铺在下面，点一项就挂到本镜（动作那行会显示"本镜已挂：抱臂而立"）：

![分镜页挂锚点](docs/img/ui_shot_anchor_on.png)

下面是实跑的 8 格结果图（同一角色「沈砚」，P25 玄幻仙侠）：

![动作 8 项](docs/img/charlib_action_final.png)

![表情 8 项](docs/img/charlib_expression_final.png)

![配饰 8 项](docs/img/charlib_accessory_final.png)

**照实说的遗留**：动作里的「背手而立」正面看不见手，只能靠肩线辨别；「单掌竖胸」的手举到了齐肩偏侧，
「拂袖转身」读作单臂横扫；配饰里的「斗笠」仍是双手端着的圆盘形、「判官笔」与「铜铃」形态偏小偏糊。
8 项之间已能明确区分，但这几项与词条的严格描述仍有落差。

---

## 本轮（#395–#402，2026-12-29）电影写实 × 古装玄幻仙侠 60 集冒烟：九处缺陷，含一次"自己人杀自己人"

新开 **P45《归墟灯》**（`cinematic_film` + `xuanhuan_xianxia`，9:16，60 集 × 每集 1–3 分钟），
从建项目一路跑到首帧批量，按"问题驱动"逐个定位并修掉 9 处。剧本与设定为**原创**（守灯人替亡魂点灯、
师父以命封镇蚀月），不改编任何现存作品——这条写进了 `projects.description`，也是本项目版权合规的落点：
流水线里没有"仿某片"的入口，风格只走 `style_preset` 的摄影语言，世界观只走原创大纲。

| 阶段 | 实跑结果 |
|---|---|
| 建项目 | `POST /api/projects` → id **45**，`style_preset=cinematic_film`、`genre=xuanhuan_xianxia` |
| 60 集大纲 | 任务 #133，`60/60`，集 id 65…124 |
| ep1 剧本 | 任务 #134，**1458 字**（标准影视格式，结尾落在断剑浮现陌生纹路） |
| ep1 拆解 | 任务 #135，**29 镜 / 100 秒**（含 idx 0 片头卡、idx 28 片尾卡） |
| 候选 → 实体 | `POST /api/projects/45/confirm-candidates` → Character 12/13/14、Scene 13、Prop 19，任务 #136–#140 |
| 资产板 | 角色 3 张（含脸锁副图）+ 场景 1 + 道具 1，任务 #141/#142 补跑后全 done |
| 首帧批量 | `POST /api/episodes/65/batch-frames`（`face_lock=true`、`denoise=0.65`、`candidates=1`）→ 任务 #144 |
| 整集质检 | `POST /api/episodes/65/qc`（`only_missing=false`，判据两次收紧后全量重判）→ 任务 #146 / #149 |
| 首帧结果 | 29 张（27 镜 + 2 张程序绘制的卡面）→ **13 pass / 16 fail**；扣分项 `content` 11、`props` 3、`prop_scale` 3、`size` 3、`style` 2、`hand_scale` 2、`anatomy` 2 |

**① 非人角色被喂了一整套"人形美型词"（`beauty.py`）。** 水鬼是 `non-human / sea spirit`，
但 `subject_tokens()` 只看"是不是 plain"，于是提示词里出现 `refined elegant form, luminous detail,
clear highlights, handsome`，镜头侧再补一句 `light warm skin tone`。修法：新增 `_NONHUMAN_KW` 与
`is_nonhuman(slots)`，在 `is_plain` 之前先判非人 → 换成 `clear readable silhouette, consistent surface detail`。
实测同一镜提示词：

```
改前  … clear highlights, light warm skin tone …
改后  … clear readable silhouette, consistent surface detail, non-human, ageless,
        sea spirit, amorphous, fluid form, constantly shifting …
```

**② 肤色词是无条件注入的（`shot_service._face_marks`）。** 原写法 `out.append(skin or "light warm skin tone")`
——取不到肤色也必须给一句。非人镜里这就等于硬塞人类肤色。改成"取到才 append"，取不到且 `is_nonhuman`
成立时闭嘴。

**③ 拆解的非人识别只认中文（`script_service._NONHUMAN_RE`）。** 认 `monster|creature|非人`，
但设定里写的是英文 `non-human`，于是水鬼走人类模板，被配上五官和肤色。补 `non-human / spirit / ghost /
wraith / apparition / phantom / elemental / demon / beast / skeleton / 妖 / 鬼 / 灵体 / 魂魄`。

**④ 时长口径写死"每集 1–2 分钟"（`script_service`）。** 大纲 prompt 与 `SCRIPT_FORMAT_SYSTEM`
里都是 `每集 1-2 分钟` / `2 分钟约 800-1200 字`，与本轮"1–3 分钟"直接冲突。改成 `1-3 分钟`，
并补一句"长集把 pressure/turn 各加一拍、cliff 后移到 150s"。ep1 实测落 100 秒 / 1458 字，在口径内。

**⑤ 外景的"平面布局格"被画成室内户型图（`design_board.scene_part_prompt`）。** 归墟海畔是外景，
平面格却画出隔墙、家具脚印、卫生间地砖——模型把 `top-down plan` 一律理解成 floor plan。按 `_interior`
分流：外景改画 `simple top-down site plan` + `coastline, cliff edge, rock outcrops, footpath and the
footprint of the main structure` + `no interior room partitions, no furniture footprints, no floor tiles`。
重出后（任务 #143）平面格变成海岸线 + 礁石 + 建筑基座轮廓。

**⑥ 质检把氛围光点当"多出来的东西"（`frame_qc` extra）。** s1 场景卡写着 `distant spectral lights
drifting over the water`，VL 报的多余物是「远处绿色光点」——镜头卡正文是英文，中英 2-gram 兜不住，
于是每一镜都要为"画面里有盏灯/一点幽光"judged 死一次。口径按 #330 的火把先例扩到发光物：
`光点|光斑|光晕|灯火|磷光|幽光|鬼火|微光|亮光|流光|光`，一律不算多余物。

**⑦ 纯声音动作被当成"拍错事"（`frame_qc` content），且第一版修法本身没过关。** 镜头卡写「水鬼发出尖锐的、
如同水流摩擦的嘶鸣」——这是**声音**指令，画面上合理做法就是走向镜头张着嘴，于是内容判据必判"拍的不是卡写的事"。
第一版按 #203（音效不驱动画面）口径实现：把声音片段剔掉，剩下的视觉核不足 6 字就记 `unknown`。**重判 s1 仍然 fail**，
查下去是两个叠加的漏：

- 按标点切段时，"发出尖锐的、如同水流摩擦的嘶鸣声"被切在**逗号**上，前半段「水鬼发出尖锐的」不含任何声音字，
  被当成视觉内容留下 → 长度够，门限形同虚设。改成先按 `发出……(声|响|鸣|吼|啸)` 整段剔除再切段
  （结尾必须落在声音字上，不能连"发出幽蓝微光"一起剔——那是画面）。
- 门限单位错了：中文按**字**、英文按**词**，且 6 字对"某物在哪儿"这种视觉核太紧。改为中文 10 字 / 英文 6 词。

修完 s1 从 `fail`（70 分）→ `pass`（82 分），`content` 那一项改记 `unknown` 进待复核，不再判死。

**⑧ 守望脚本把自己人一分钟杀一次（`scripts/run_backend.vbs`）。** 本轮最贵的一个坑：
出图时 uvicorn 事件循环被同步任务占住，`/api/system` 几秒不答 → watchdog 判"后端死了" → 每分钟起一个
新实例；新实例绑 8766 必然失败退出，**但它在启动阶段会做"把遗留 running 任务标 interrupted"** ——
于是正在跑的首帧批量被自家人连杀三次（每次都停在 s2/s3 合成）。修法：`netstat` 看到 8766 处于
`LISTENING` 就直接退出——**端口在听 = 有人活着**，活着但忙不是死。`uvicorn_err.log` 里那串
`[Errno 10048]` 就是这些"抢输的僵尸实例"留下的证据。

**⑨ 多人镜的外观词块没有归属标记，两个人被画成一个人（`shot_service._look_tokens`）。**
ep1 s2/s3 的首帧提示词实际长这样：

```
… Shen Yan 's lips move, refined elegant form, luminous detail, clear highlights, male,
simple dark robe, warm skin, short, non-human, ageless, sea spirit, amorphous, fluid form …
```

前半截是沈砚（人类男性），后半截是水鬼（非人海绵体），中间**没有任何归属标记**，
于是 `male / warm skin / short` 被模型读成水鬼的外观——非人角色被画成人类男子。
修法：多人镜给每个角色的词块加一句序数标签（`the first figure: …` / `the second figure: …`），
不动既有的 `person N is … in image_N` 身份句，也不吃单人镜的预算。
注意：提示词是**落库**的，这条要等下次 `rebuild-prompts` 才会落到已拆解的镜头上。

界面截图（`docs/screenshots/p45/`）：`01_projects.png` 项目中心、`05_script.png` 剧本工作台
（风格锁 / 颜值层 / 题材词库 / 60 集分页）、`02_assets.png` 资产库（3 角色 + 1 场景 + 1 道具，
含锚点与"生成中预览"实时窗）、`03_storyboard.png` 分镜页（29 镜时间轴 + 片头集数卡 + 队列状态）、
`04_config.png` 后台配置（模型档位 / 参考链路 / H3 参数）。

**照实写的剩余问题**：多人镜 `image_prompt` 有拼接语病（动作句末尾名词被外观词块劈开，如
`… shifts his gaze from the broken sword towards, Shen Henian, refined elegant form …`，模型仍能解析）；
水鬼资产板画成了人形女子，与镜头侧已改的非人外形词继续漂；60 集大纲约 ep40 之后从"具体灯下奇案"
退化成抽象哲学叙述，缺可拍事件与对白（重写成本高，待定）；首帧 QC 全量重判后仍是 13/29，
`content`（11 次）依旧是最大扣分项——判据两次收紧只捞回了 s1 一镜（70 → 82 分），
剩下的多是**真错**：s5/s9 画风跑偏成 3D、s13/s20/s26 景别不符、s15/s23 头身比 2.3、s21 坐姿占高 50%、
s2/s18 局部特写把水草/道袍放大成畸形，这些该走定点重出而不是继续放宽判据。


## 本轮（#370–#376，2026-12-24）MiniMax-H3 模型包补齐：五项落地，一项实测后默认关

`Comfy-Org/MiniMax-H3` 官方 40 个文件 **535.4 GB**，D 盘只剩 523 GB ——「全量下载」这个前提本身不成立。
改成按流水线真正缺的环节补 **7 个文件（39.3 GiB）**，逐个接到生成链路上（详见
[`docs/h3_model_pack.md`](docs/h3_model_pack.md)）。用户口径「7 不要」的三份大权重（union bf16 ×2 +
`ref2va_pruned_bf16`）已从下载队列摘除。

**① Sol-H3-VAE 解码器 —— 官方说快 2.5×，8G 实测一点也不快，默认关。**
新增 `services/h3_extras.py`：只找 `VAEDecode` → 顺 `vae` 输入找到那只 `VAELoader` → 换 `vae_name`；
音频 VAE 与条件编码路径不动，pi-H3 档走 DWD Decode 自动跳过。能「只换一只 VAE」是因为本地这份
`sol_vae_int8_convrot` 表头里同时含 encoder 116 个 key + `latents_mean/std`。

| 解码器（544×960 / 73 帧 / 只解码） | 耗时 |
|---|---|
| 模板自带 `minimax_h3_video_vae_fp16` | **140.8 s** |
| `minimax_h3_sol_vae_int8_convrot` | **140.9 s**（持平） |
| `minimax_h3_sol_vae_fp16` | 355.8 s（慢 2.5×） |

瓶颈不在解码层数：8G 上整片非因果解码是权重换页 + PNG 落盘在拖时间。两版解码器输出帧的帧间 PSNR
只有 28.9 dB（画面确有差异），所以「速度没赚到、画面变了」没有理由默认开 → `models.h3_vae` 默认 **off**。

**② latent 域 3D 放大（`models.h3_upscale`，默认 0=关）**：解码**前**插
`LatentUpscaleModelLoader` + `MiniMaxH3LatentUpscaleWithModel`，目标尺寸按画幅×倍数向上对齐 32
（544×960 ×1.5 → 832×1440）。相对「出片后逐帧 Real-ESRGAN」的好处是时序一致（一个 clip 一起算，不逐帧猜细节）。
**8G 实测不实用**：`1.5` + turbo 4 步同镜跑到 **50 分钟才过「采样 3/4」**（未放大的同镜整条 437 s），
显存没炸但权重换页在更大激活上反复搬 → 已取消并复位成 `0`，留给 16G 以上或静帧出图。

**③ 官方 10 个镜头语言 embedding（`models.h3_embeds`，默认 auto）**：`MiniMaxH3Tokenizer` 继承
`SD1Tokenizer`，`clip.tokenize()` 会解析 `embedding:<文件名>`，所以提示词写
`embedding:minimaxh3_storm_magic` 就等于挂上「雷劫」整套母题（运镜 + 特效 + 光照）。
`services/h3_embeds.py` 是中英关键词表 → 按优先级命中、最多 2 个；必须挂在提示词清洗**之后**
（否则被 `clean_video_prompt` 当普通词扔掉），命中写进日志。关键词刻意收紧过：「咒」→「诅咒/咒术/咒印」，
「定格」→「时间定格/画面定格」——母题挂错等于给模型一条假指令。

**④ 四个新档位**：`vid_h3_pika6`（Pika 6 步蒸馏：int8 底模 + fl2va LoRA 1.0 + `lcm` + `ManualSigmas`
七断点，**后经抽帧判废**，见下）、`vid_h3_w6a8`（14.89 GB 6bit 底模，`quant_ops` 里注册为 `w6a8_int8`）、
`vid_h3_r2v` / `vid_h3_ref2va`（参考生视频：前者拿 fl2va 主模型硬吃参考图，后者用本地一直没接的
`minimax_h3_ref2va_pruned_int8_convrot` 专用底模）。后两档在 `VIDEO_WF_BY_MODEL` 里**登记成
`video_h3_i2v.json`**：r2v 模板没有 `MiniMaxH3ImageToVideo` 节点，参考图凑不出来时必须能退回纯 i2v，
否则 `apply_overrides` 找不到节点直接 400。

**⑤ 顺手修掉两处「面板存了等于没存」**：`models.h3_upscale` 是小数，`settings.save()` 只认
`bool/int/str`，`1.5` 会被截成 `1` 或被「models 只收字符串」丢弃；`ltx_long_side` /
`ltx_short_shot_max` / `ltx_short_shot_enabled` 在 settings.yaml 与 UI 里都有却不在白名单，保存静默丢弃，
补进白名单后又因 `DEFAULTS` 缺键 `KeyError`。两处都补齐，`PUT /api/settings` 越界直接 400。

**未验证（照实写）**：`h3_embeds` 的画面效果只做过一次四格对比（`docs/img/h3_embed_ab.png`），
未做多镜确认；`ref2va_pruned_w6a8`（14.89 GB）下到 2.3 GB 中断、档位未建；
`ltx_short_shot_*` 只修好了「能存」。（`vid_h3_ref2va` 后来已出片，见 #378；Pika 6 步两档已判废，见 #383。）

### 一镜 A/B 结果（#377，shot 192 / seed 1234567 / 5 s / 124 帧 / 544×960）

| 档位 | 耗时 | 口径 |
|---|---|---|
| `vid_h3_turbo` 冷启 | 655.3 s | 含 20 GB int8 底模 staged 的 4 分钟，不能算模型速度 |
| `vid_h3_pika6` | **413.6 s** | 复用缓存（**该档出的是糊块，见 #383**） |
| `vid_h3_turbo` 热态 | **437 s** | 公平基线 |
| `vid_h3_w6a8` | 552.7 s | 含 14.89 GB 权重冷加载；staged 15240 MB（int8 是 19995 MB） |

**结论：Pika 6 步不转默认档**，后来抽帧还发现它出的是糊块、两版都已标 `broken`（见 #383）。
之前那个「1.58× 加速」是拿 turbo 冷启算出来的，热态一比只有 5%（413.6 vs 437 s）。`vid_h3_w6a8`
能跑、不更快，价值在省 5 GB 磁盘与 24% 显存。顺带把 `_EST` 耗时文案改成按档位查表 —— 之前
pika6 / w6a8 / ref2va 全被写成「int8 全量 25 步」，与实际步数不符。

**embedding 解析已查实**：用 ComfyUI 自带 python 调 `load_embed(..., 5120, embed_key="qwen3vl_32b")`，
10 个文件全部返回 `[N, 5120] bf16`；反向对照（故意写错名字）在最小工作流里**同样 success** ——
说明「不报错」不能当验证依据，只能靠维度与加载检查。真实出片里提示词无母题词时 `embedding:` 出现 0 次，
属正确不挂。

## 本轮（#378–#379，2026-12-24）③参考生视频实跑 + 母题手动挂载 + 两个真 bug

**参考图装配本来就通，是侧车骗了我。** `video_refs.collect`(shot 192) 返回 3 张：首帧 → 沈砚三视图 →
试剑台场景主图；ComfyUI history 里 `ref2v` 模板 + `ref_images` 3~4 张、底模分档正确。
`vid_h3_r2v` 实测 **954.8 s**（5 s / 124 帧 / 544×960，25 步全量）。

**bug①侧车记错提示词**：`video_prompt` 记的是 `prompt` 变量，而 `<Picture 1>…` 编号说明只拼在
workflow override 里 —— 拿侧车反查会得出"参考图没生效"的错误结论（本轮就白查一轮）。
修法：单独留 `_sent_prompt`，r2v 拼完编号后同步，侧车与 `AssetImage.prompt` 都用它；新增 `ref_images`
字段记录实际张数。

**bug②`len(int)` 在 90% 处废片**：`"ref_images": len(_r2v_refs)` 里 `_r2v_refs` 本来就是 `len(refs)`，
于是视频已经写完、跑到「后期处理（光影稳定）」90% 时抛 `TypeError`，task 直接 failed，
两次 16 分钟采样白跑（2530 / 2532）。规矩：写盘语句里只放已算好的标量。

**母题手动挂载（`models.h3_embeds` 三态）**：`auto` / `off` / 点名（`storm_magic`、
`dark_magic,storm_magic`，最多 2 个，拼错直接 400）。同镜 A/B（同 seed、唯一变量是提示词尾部 33 字符）：
不挂 → 大全景、剑光一道细光；挂 `storm_magic` → 机位明显推近、剑身爆放射光斑与体积光，
对比图见 `docs/img/h3_embed_ab.png`。

> 副作用要记住：embedding 自带运镜，会改构图。景别被合成图锁死、或分镜要求大全景的镜头别挂。

## 本轮（#380，2026-12-24）ref2va 的 6bit 版判死：跑得最快，出的是整屏块噪

参考生视频最后一块 `vid_h3_ref2va_w6a8` 实跑（task 2535 / shot 192 / seed 1234567 / 5 s / 124 帧 / 544×960）：
702 s 走完 25 步、**828.9 s 出片，比 int8 的 937.9 s 还快 12%，显存省 24%** —— 日志、进度、侧车全都正常。
**但片子是废的**：整屏 8×8 块状彩噪，抽检帧 0/5/30/90/120 全是噪声。

这个坑的可怕之处是「统计看不出来」：噪声帧的相邻像素差只有 6.4–7.2，跟正常帧同量级，程序判不出异常。
对照三组：int8 ref2va（00010）正常、fl2va w6a8（00006）正常、两个 w6a8 文件采样哈希不同（不是镜像重复发同一个
文件）→ 问题只在这份 `ref2va_w6a8` 权重与 `MiniMaxH3ReferenceToVideo` 的组合上，根因两说（权重与官方 ref2va
条件化不匹配 / 该节点没做 w6a8 解量化）未定。

处置做成三层，缺一层下一个人就白等 14 分钟：`models.yaml` 标 `broken: true`（权重留盘不删）→
前端下拉不再列出（13 档回 12 档）→ 提交接口直接 **400**、`pick_model()` 对老脚本点名抛错。
证据帧 `docs/img/h3_ref2va_w6a8_broken.png`，**参考生视频一律走 `vid_h3_ref2va`（int8）**。

> 顺带立规矩：视频档验收必须抽帧看图。status=done + 耗时不异常，完全可能是坏片。

## 本轮（#367，2026-12-24）P25 续跑：三道闸拦住"坏图"，一处锁解开"死任务"

玄幻冒烟从「合成图 + 首帧」往「视频 + 配音 + 字幕 + 成片」推进时，卡住的三件事都不是模型不行，
而是**上一轮机器崩溃在库里留下的假象**。三条修好之后 s2 首帧第一次真正跑起来。

**1. 截断 PNG 混过了魔数校验。** 4 张图（镇魔司使的立绘与脸锁、s4/s7 各一版旧合成图）长度正常、PNG 头正常，
`PIL` 真解码却报 broken data stream。界面上是「角色卡片黑块」，出图时是 ComfyUI 丢回一句
`LoadImage 节点失败 av.error.ExternalError … avcodec_receive_frame()`——完全看不出是哪张图坏了。
现在三道闸：下载回来先真解码（不合格重取）、合成图落盘验收从 `verify()` 换成 `load()`、
上传参考图前再解一次并把坏文件名直接写进错误（「参考图损坏，需重出该资产：xxx.png」）。

**2. 死任务当门神，同目标新任务发不出去。** s2 首帧连派两轮都被「已合并：同一目标的任务 #2505 在跑」吞掉，
而 #2505 是崩溃前进程留下的。根因是 watchdog 每 60 秒会给库里所有陌生 running 任务补一笔"心跳"（怕误杀刚派发的），
等于把尸体判成活人。现在：上个进程创建的 running 一律直接收尸为 `interrupted`（写明原因、可点继续），
去重判活也先看启动时间、再看心跳。实测重启后 #2505 自动转中断，s2 立刻派出 #2513。

**3. 别名当角色名，preflight 永远红。** 唯一 blocker 是「角色「反派」不在资产库里」——s26 的镜头里写着职能词。
现在 `resolve_role_aliases()` 会按 `characters.prompt_json.aliases` 把职能词并回真名并回写镜头，
只有全项目唯一匹配时才自动认领，兜不住的职能词只告警不拦路。

## 本轮（#365，2026-12-23）玄幻冒烟与修复

新建 **P25「冒烟P25-玄幻仙侠」**（`style_preset=xianxia`、`genre=xuanhuan_xianxia`、9:16），
一句话 → 大纲 → 剧本 → 拆解（33 镜 / 1 场景 / 4 角色 / 4 道具）→ 资产 9 张 → 三空景 → 合成图 14 镜 → 首帧 3 镜 → 视频 1 镜。
这轮的重点不是"又跑通一部"，而是**挖出一条从设定卡一路污染到每一帧画面的提示词污染链**，八处全部修在写提示词的源头。

**1. 每个分镜都在要求画四格拼版（最要命的一条）。** 锚点词库把 `characters.base_prompt`（那是**角色设定板**的出图提示词，
开头就是 `character design sheet … blank panels`）和 `scenes.elements`（含剧情道具）原样收进整集固定措辞，
于是每一镜都在要"设计板"，还把 `no text` 当名词画出来。修：角色只取 `identity/ethnicity/appearance/face/hair/clothing` 五个槽，
空间取 `space + 摘掉道具的 elements + material + light`，并新增 `_seg_join()`（按逗号分句去重，不再切出 `wind blowing dust ac` 这种半截词）。

**2. 三张空景每张地面躺一把两米长剑。** 场景设定里写着 `a floating broken sword in the center`，空景和每镜都直接继承。
修：`strip_prop_segments()` 按中英道具词表摘掉整句，`_EMPTY_CLAUSE` 补 `bare swept ground plane, uncluttered floor`；
**同一个清洗函数也接进每镜的环境分句**，这才是"每镜凭空一把巨剑"的真正出口。

**3. 拆解 93% 崩栈。** `fix_cast_mentions` 把 `dialogue` 当字典取说话人，人一多必炸。修：`_speaker_of()` 正则抽「名字：台词」。

**4. 风格锁正向里带否定从句。** xianxia 档写着 `not anime, not cel shading`——正向里的 `no X` 会被画出来。改纯正向，
负向改走 `PRESET_EXTRA_NEG`（`anime cel shading / flat colors / cel-shaded outline`）。

**5. 角色设计板正反向自相矛盾。** 版式正文明写 `no text, no labels`，于是板面被画满假字。改纯正向（`empty clean panels`），
板面文字交给已含 `text/letters` 的 `CHAR_SHEET_NEG` 兜。

**6. 道具比例护栏只认"柜台/货架"。** 玄幻场景完全不适用。改中性措辞：按周围建筑与身旁真人量尺寸、只占画面一小部分。

**7. 零字节文件被当成成功落库（隐性但致命）。** 一张合成图 **1539748 字节全为 0x00**，ComfyUI 侧的源文件却是好的——
是后端写盘中途崩溃留下的空壳，还被记成 `composite_path`。修：下载即校验（非空/非全零/魔数），重取 3 次，先写 `.part` 再原子替换；
写库前再用 PIL `verify()` 复核，坏了删文件抛错。

**8. watchdog 不认新任务类型。** 合成图批量任务一崩就永久停在 interrupted。修：`$RESUMABLE` 补 `batch_plates` / `shot_plate` / `scene_angles`。

**实测**：三空景修后重出，三张地面干净、院墙牌楼松树齐全；锚点词库重建后无拼版词；合成图重跑落库 14 镜，抽查人物/服装/画风正确；
首帧 s1/s4/s5 出图；s1 视频经 watchdog 续跑 3 次后落盘。**残余缺陷**：手部爪状畸形、角色跪坐在一块无来由的绿色石板上、
石碑满布伪汉字——属底模能力问题，记在下轮。

**环境侧（这轮的真凶）**：机器进入 `0xc0000005` 崩溃循环，后端崩在 `libcrypto-3-x64.dll`，连 PowerShell 也以 `-1073741819` 退出，
批量任务反复被标"服务重启中断"、ComfyUI 每次冷启 2~3 分钟。对策：批量改**幂等驱动脚本反复补缺**（不押一条大 batch）+ watchdog 自动 resume；
截图改 Playwright 驱动 Edge（`--headless=old --screenshot` 会在 XHR 回来前定格，只能截到空态）。

## 本轮（#320，2026-12-19）冒烟与修复

新建 **P17「冒烟P17-3D国风-灯市奇谭」**（`style_preset=guofeng_3d`、`genre=xuanhuan_xianxia`、16:9），
从大纲一路跑到资产，逐页截图核对，抓出并修掉下面这些真问题。

**1. 前端"假空态"竞态（真 bug）。** 成片页显示「本项目还没有剧集」、配音页「本集镜头 0 个」、剪辑页同款，
而接口里明明有 2 集、18 镜。根因是接口没回来就先渲染了空态文案。修：`ExportPage` / `StoryboardPage` / `EditPage`
各自加 `epLoaded`，加载中显示「正在读取剧集…」。

**2. `GET /api/preview/latest` 生成期崩栈。** 直接把 ComfyUI 正在覆写的预览图交给 `FileResponse`，
uvicorn 抛 `RuntimeError: Response content longer than Content-Length`，前端裂图、后端每次轮询刷堆栈。
修：先 `read_bytes()` 再 `Response(media_type="image/png")`。

**3. 场景板「材质与光影」格画成沙发坐垫。** `_material_focus()` 无材质词命中时的兜底写死成上一部片的
"车厢软包"。修：兜底改为该空间的代表性表面（旧石板/旧木/老石），并给材质词库补"古建与户外铺装"一组（瓦/木/梁/檐/窗棂/青石/石板/纸/绢…）。

**4. 时代槽被污染。** LLM 把道具的"年代"填成「节庆之夜」「现代都市」，于是青铜灯出成带灯泡的现代黄铜灯、
灯市长街出现沥青路面和白色虚线。修：新增 `_era_ok()` / `_period_anchor()`，国风族（`guofeng_3d`/`guofeng_ink`/`gongbi`/`xianxia`/`guochao`）
era 为空时补锚 `period China setting, stone-paved ground, timber-and-tile architecture, no asphalt road, no road markings`。

**5. 槽位补全静默丢失（真 bug）。** `confirm-candidates` 超时重试后返回 `skipped_dup` + `slots_missing`：
CPU 模式下批 6 个 90 秒必然整批超时；补到的槽又被"同名行已存在"逻辑按 `base_prompt` 判空而丢弃。
修：CPU 模式批 3 / 超时 240s；占位判定改成 `_row_slots_empty()`（解析 `prompt_json` 真判空）；
补全后按槽位拼 90 字摘要回写 `description`，资产卡不再永远显示「需补全槽位」；新实体槽位为空时自动入队 `rebuild_slots`，本轮不派出图。

**6. 任务栏「GPU 空闲」与实际相反。** 0.5/8GB 且有任务在跑时仍写「GPU 空闲」。修：按"有显卡任务在跑 或 显存余量 <15%"
显示 `GPU 占用`。

**7. QC 对全景镜道具误杀。** 全景/远景里道具是背景陈设，2b 视觉模型在 560 分辨率下认不出小灯，s1 被判「缺青铜灯、纱灯」→ fail → 白烧一次重掷。
修：全景/远景的道具缺失改**软判**（记进 issues，不判 fail），中景以内照旧硬判。

**8. 3D 国风首帧出成真人剧照。** 只写 `photorealistic photograph` 挡不住 Qwen 编辑通道（init=场景图、denoise 0.92 会把写实材质一起抄来）。
修：风格锁正文明写 `clearly a stylized 3D render, not a photograph, no real skin pores`；负面补 `live-action film still / DSLR photo /
real human skin texture / visible pores / documentary footage` 一族。

**9. 首帧提示词重复段。** 出现 `warm skin, warm skin`（颜值层与面部锚各写一次肤色），白占 77 token 预算。
修：图像正向词在选模板前统一过 `dedupe_prompt()`（此前只有负向去重）。

**10. 比例锚数值浮点噪声。** 配置页出现 `24.383999999999997–25.4 cm`。修：落盘与展示各做一次一位小数取整。

**11. QC 三合一提问把 3 人 3D 画面读成「0 人 / 手绘插画」。** 一条问题里同时问人数、景别、画风、角色一致性，
2B 模型答不准，s5 明明 3 人 3D 渲染却四项全判 fail。修：可疑时**各补一个单选题**（`Q1B_PEOPLE` 只问人数、
`Q1B_STYLE` 只回 photo/cg3d/drawing 三个布尔），成本极低。修后 s8/s9/s10/s12 判 pass（100 分），画风不再误报手绘。

**12. 多人镜把同一个角色复制两份。** 负面块补 `duplicate character, two copies of the same person, cloned face,
identical twins, repeated person, extra person with the same look`。

**13. 空镜首帧里长出主角。** 场景 5「长街尽头」的主视图自带一个比例参照小人，空镜镜卡（`characters_json=[]`）
拿它当 `init` 重绘，模型把那个小人放大成主角，s16/s17/s18 三镜全部中招。
修：场景板主视图 / 第二角度提示词前置写死 `an empty unpopulated location, absolutely nobody in the frame` +
`no people, no human figure, no silhouette, no standing crowd`，从底图上断掉人形先验。

**14. 排队文案一入队就定格。** 「前面还有 N 条」是创建时快照，队首让位后不再刷新。修：拿到 GPU 时重算并推送（`_refresh_queue_stages`）。

> P17 实测记录（2026-12-19 收盘）：资产 10 实体 / 20 图、18 镜首帧全部出图（4 镜 pass、其余 fail 各有明确原因）、
> 配音 4 条台词全部出声、视频按 8GB 单条约 13 分钟续跑中（已出 4 镜，其余排队）、
> 成片 `final_ep3.mp4` 86.7s（缺视频的镜用静图运镜兜底）、SRT / FCPXML / 剪映草稿 / 4 轨分轨 / EDL 渲染全部跑通。
> 逐镜结果与根因写在 `docs/smoke_p17_guofeng3d.md`。

---

## 本轮（#325，2026-12-19）电影写实·盗墓冒烟：9 处缺陷

新建 **P18「冒烟P18-电影写实-盗墓」**（`style_preset=cinematic_film`、`genre=xuanyi`、16:9），
大纲→剧本→拆解→资产→首帧整条链路跑下来，抓到的问题与修法：

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 20 镜英文视频提示词里混着 5–36 个汉字，图像提示词出现 `night, 冷蓝主光 + 低反差` | `_translate_shot_slots_sync` 用 `asyncio.get_running_loop()` 探测，在 async 路由里探测成功就 `return` 跳过翻译（静默） | 有事件循环就另起线程 `asyncio.run` 跑完再返回；失败打 `[#325] 重组装翻译失败` |
| 2 | 特写镜里写着 `wide establishing view` | `style_lock_for("scene")` 尾巴对空镜写死宽景词 | `director_pass.fit_framing(text, size)`：中景以内摘宽景词，全景/远近不动；5 个收口处各调一次 |
| 3 | 20 个人物镜被当空镜组装（`empty set`、`environment concept art` 全进来了） | 用"角色外观槽非空"判有没有人，拆解时资产未确认 → 槽全空 | 两条路径改用 `_has_cast = bool(characters)` |
| 4 | 汉代墓道里挂日光灯（`flickering fluorescent lamp`） | `genre=xuanyi` 的 hooks 按都市刑侦写 | 新增 `_era_guard()`：命中前现代线索（墓/汉/墓道/油灯…）就摘掉现代电气/办公/刑侦词（故意不含"民国"） |
| 5 | 12 岁小满出图变 20–25 岁成年女性 | 槽位 `female, 12s, apprentice`，底模把 `12s` 当成年复数 | ①`sanitize_asset_slots` 把 <18 的 `Ns` 归一成 `12-year-old child` 并补比例锚；②`style_presets.character_view_prompt` 尾部加 `_minor_clause()` |
| 6 | 空墓道镜头被要求"上半身留在画内" | "腰以上"只判景别和有没有道具，不判有没有人 | 两条路径都加 `_has_cast` 条件 |
| 7 | 双人特写写 `the subject fills the frame edge to edge`（自相矛盾） | 单人锚套到双人镜 | `fit_framing(..., n_cast=N)`：≥2 人时换成"两张脸都在画内、可读" |
| 8 | 汉代墓道双人特写合成出"雨夜城市街道 + 路灯 + 湿沥青" | 合成指令里夜景先验写死成城市街道 | 按场景年代分档：前现代/封闭室内 → 只给火把+油灯、明写 no street lamps；特写分支先收画幅（heads/shoulders/chests only），负向补 `full body shot, feet, legs, wide shot` |
| 9 | 角色外观三件套（脸/发/衣）缺失 | 候选补全只回 `identity + appearance` | `_fill_char_look()` 缺字段单独再问，去表情词、去随身物（守"定妆照双手空着"） |

> 验收：三次 `rebuild-prompts` 后 20 镜 `video_prompt`/`image_prompt` 汉字数全 0、`fluorescent` 0 处；
> 全景 S2/S5/S10 保留宽景词、其余紧景别已清；S6 无"腰以上"；小满角色板重出为 12 岁汉代麻布短褐；
> S1 首帧从"雨夜街道"变成"汉代墓道 + 火把 + 油灯"。
> 另：QC 不合格重掷上限从 3 降到 1——S1 因 `content` 类判红（VL 把 12 岁读成"成年女性"）连跑 4 轮、
> 白烧 20 分钟仍 fail，这类措辞差异换种子修不好，留给人看更快。

跑通的产物（ep5，20 镜 80s，`style_preset=cinematic_film`）：

| 环节 | 实测 |
|---|---|
| 首帧 20 镜 | 约 70 分钟（空镜 1–2 分钟、双人合成 4–6 分钟）；QC 15 pass / 5 fail |
| 视频 20 镜（`vid_wan21_480p` 提速档） | 约 55 分钟（热态 2–3 分钟/条）；H3 Turbo 档同一批实测 4 分钟才出第 1 条，整批估 100 分钟以上，冒烟改用 480P |
| TTS + 字幕 | 3 句台词，`export/final_ep5.srt` 时长与镜头卡对得上 |
| 成片 `export/final_ep5.mp4` | 80s、9.9MB，台词混音 + 字幕烧录完成 |

联系表与前后对比：`docs/screenshots/p18_firstframes_sheet.png`、`p18_s5_before_after.png`、`p18_s12_before_after.png`；
逐镜问题清单：`docs/smoke_p18_cinematic_tomb.md`。

---

## 本轮（#330，2026-12-20）P18 ep5 整集重跑：质检判据五处纠偏，首帧 20/20

「全部重跑一遍」之后用户又说「一直在报错」。先定位"报错"是什么：浏览器 console 无 error、`/api/` 无 4xx/5xx、`tasks` 表无 failed、ComfyUI 正在正常占卡 —— **用户看到的是分镜卡上的红字「质检不通过」**。

首帧重出后通过率从 16 pass 掉到 10 pass，逐镜读 `qc_note` 拆成两类：

| 类别 | 镜 | 处置 |
|---|---|---|
| 真缺陷（6） | s6 手指畸形、s11 罗盘没入画+服装漂移、s13 灯像海报、s14 内容不符、s16 分格拼版、s17 服装漂移 | 改措辞后逐镜重出 |
| 判据误杀（4） | s5 空镜被判 3D + 景别、s7/s8 灯与骨头算多余物、s12 尸体当活人 | 改判据 |

判据纠偏（`frame_qc.py` 五处）：

- **多余物词根匹配**：2-gram 落空后按共享实字放过（"骨头"↔"白骨"）→ s8 当场 pass。
- **照明白名单**：火把/油灯/灯笼/蜡烛/烛台/灯台/火盆/壁灯/提灯/马灯不算多余物（场景卡本就写着 dim flickering torchlight）。
- **空镜尸体**：卡片正文含尸体类词 + 画面 1 人 → 放过（VL 对死人常只描述"一张脸"）。
- **空镜不做画风判死**：空景没有皮肤/织物参照，暖光冷调的写实空镜被判 3D 是常态。
- **空镜景别容差 2 档**：空镜没有人物当身高尺，VL 判景别只能凭纵深猜。

另外把服装措辞改成显式正向（`medium grey, clearly lighter than black, long sleeves` / `pure black, not grey, not skinny`），并给全部首帧提示词加 `single continuous frame, no panel borders, no split screen, no collage` 治拼版。

还发现一个真 bug：**空镜模板会吃掉工具主语**。s7 卡片「铁锹挖出半截发黑白骨」落到提示词只剩 `half-bone emerges from earth`，铁锹和"挖"整个消失，画面自然是一根静物白骨。本轮用定点文案补强绕过，模板层通用修法记入待办。

结果：首帧 **20/20 pass**（`docs/screenshots/p18_ep5_firstframes_sheet.png`），随后清空 `video_path` 跑 `batch-videos {"with_end_frame":true}`（task 2007）→ `export-final` 出成片。

**首帧 cfg 1.0 → 2.5**：用户指出 s2「图多了一只手」。查证发现负向词（`extra fingers, fused fingers, malformed hands…`）虽已写进 `negative_for()`，但首帧模板 `KSampler.cfg = 1.0` —— ComfyUI 在 cfg==1 时不算 unconditional 分支，**正负条件不做差，负向词一个都没进采样**，唯一渠道是 `NAGuidance`（治质感不治手指）。改 `cfg=2.5` 后 `/history` 证实 `KSampler.cfg = 2.5`；s4 从"四指挤成一坨"变成五指结构清楚，s2 畸形手消失，代价是 s2 构图从半身退成全景。耗时 124–162 s/镜（cfg=1 时约 85–90 s）。

另记一个判据盲区：`hand_qc.py` 的 MediaPipe 21 点只测指骨比与指序，测不出"指缝粘连/多指融合"（s2 被拟合成正常骨架），手掌正对镜头时还会直接检不出（s4）。

完整过程：`docs/smoke_p18_ep5_rerun.md`。

---

## 本轮（#345，2026-12-21）镜头账本：把"拆得对不对"变成可判定的结构

起因是评估 GitHub 上的 `cinema-dna-21x9x3`（1.8k star 的"电影分镜 DNA"）。
**结论：约 80% 与现有实现重叠，且该仓库未附加许可证（保留所有权利）**，
所以只吸收它的**方法论**——"镜头账本 + 声明式不变量 + 只校验声明过的结构"，
代码与文案全部按本项目结构重新实现（clean-room）。

不采用的两块：**九栏中文视频提示词模板**（我们走 Wan H3 turbo 英文 i2v）、
**HTML 分镜预演台**（已有 `blender_previz.py` 真 3D 机位 + 联系表）。
调研全文 `docs/cinema_dna_eval.md`，设计记录 `docs/shot_ledger.md`。

**五个真实缺口（本地 grep 验证，不是照抄清单）**：`depends_on/依赖镜` 零命中、
无远距离因果回查、无零 LLM 结构校验、QC 无失败归因分类、景别硬限制没有"写卡→校验→复核"闭环。
本轮补掉其中四个。

### 一、为什么不给 `Shot` 加三列

`persist_shots` 是删光重建，`shot.id` 每次重拆都变，而 `idx` 是集内稳定序号
（EDL、剪辑、前端全靠它）。所以账本按 `(episode_id, idx)` 旁挂，
重拆后天然对上，零迁移、零改动既有查询。建表沿用 `entity_state` 的"先查 `sqlite_master` 再建"
——无条件 `CREATE TABLE` 会隐式提交当前事务，拆镜中途建表可能把没写完的镜头字段一起提交掉。

### 二、三字段进拆镜提示词

`PLAN_SCHEMA` 加 `depends_on / visible_evidence / size_limit`，`_PLAN_PREDICT` 900 → 1024。
层 2 是**逐场**拆的，模型给的 `depends_on` 是场内号，落库时 `_deps_global()` 映射成集内全局号
（`base + n`）；超出本场范围的原样保留，交给校验器报"本集没有 sN"——**不猜**。

### 三、九项校验与降噪

依赖自环 / 依赖不存在 / 依赖成环 / 顺序违规 / 景别限制被违反 / 目的镜没写证据 /
承接断链 / 道具凭空出现 / 生成前置闸。

真库一跑就暴露出降噪问题：P21 的 24 镜里 14 个 `reveal/insert` 都没 `visible_evidence`
（这字段本轮才有，不是模型漏填），"道具凭空出现"也会把"定场镜之后正常登场"全报出来。
于是加 `strict`：`strict=None` 时**按"本集账本有没有数据"自动判定**——
重拆过的集才开这两项，老项目零噪音。报告头会显示"（未启用：本集还没按账本重拆）"。

实测（P21 / ep9 / 24 镜）：空账本 0 error / 0 warn；注入「s2 禁全景」「s1 依赖 2,99」→
正确报出 `s2 限制「禁全景」，实际给了 全景` 与 `s1 依赖 s99，但本集没有 s99`，
拓扑把 s2 提到 s1 前，`gate()` 报「依赖 s99 不在本集」；清空后完全复原。

### 四、拓扑只改"先拍谁"

`order_shots()` 是**稳定**拓扑：没有任何依赖声明时**原样返回**（老项目行为 100% 不变），
有依赖时只保证被依赖者先出，其余保持 idx 升序；成环则剩余按 idx 追加（校验器已报过环）。

接入只在 `batch_videos`。**`batch_frames` 刻意不排**——它是链式接力
（`prev.idx == sh.idx - 1` 才用上一镜尾帧接本镜首帧），重排会打断接力。
剪辑顺序永远是 idx 序，EDL 与成片结构不受影响。

### 五、顺带修掉队列三条（#346）

- **死任务不再当门神**：`_dedup_conflict` 原来只看 `status in (running, pending)`，
  而上个进程被杀后 DB 里留下的 `running` 永远不会自己消失——同一镜头的新任务被
  `cancelled` 成「已合并」，P21 s20 第七轮就是这么被吞的。现在判活改用**本进程运行时痕迹**
  （持卡 / 在排队 / 等锁 / `_ticks` 心跳），都没有且 `created_at` 早于本进程启动时刻
  就是上个进程的骨头，就地纠偏成 `interrupted` 再放行；
- **残留运行态落定**：启动收尸补写 `finished_at`，卡片不会永远钉在"进行中 0.94"；
- **`paused` 占位的提示语**：「已合并」→「任务 #X 处于暂停状态，请先继续或取消它」。

重启仍会打断长任务（物理事实，不改行为），但「继续」**等于续跑**：
`batch_videos` 按 `_ok(video_path)` 跳过已完成的镜，不会从 s1 重来。

### 六、遗留

- ~~新代码（含 #346）要重启 8766 才生效~~ → **已于 22:02 / 22:31 / 22:35 三次重启生效**，
  `GET /api/episodes/9/shot-guard` 从 404 变 200。

### 七、判据层与提示词层的两处系统性放水（#347）

用户逐镜验收 P21 时报了两类错，追下去发现它们共用同一套口径：**判据"查不到就放过"、
模板自己制造缺陷**。

**判据层（A）——"没查"不许再当"通过"：**

| 现场 | 旧记录 | 新记录 |
|---|---|---|
| s15 多手指 / 凭空出现手 | `action ok=True 未取证`、`prop_scale 本镜无道具` → **pass 100** | `prop_scale fail 拳头外形畸形` + 3 项 unknown → **fail 64** |
| s14 人与场景比例不协调 | `size 相差1档容差内通过`、`anatomy 比例未取证不判` → **pass 100** | `size fail 全景判成中景` + `anatomy unknown` → **fail 84** |

四条改法：**①** 该查没查到（VL 空答 / 返回 -1）打 `st=unknown`、每项扣 6 分、写进
`unknown_cats`，结论里明说"这几项等于没查"——但不能直接判死（`ok=None` 会被
`not it["ok"]` 当成 fail，2b 偶尔空答就白烧 8 分钟）；**②** `action` 删掉"描述不足 12 字
就放行"的后门——越短的描述越可能是"只看到一样东西"，s15 的"一只拳头朝镜头砸来"正是
10 字被放过；**③** 镜头卡没道具、q5 却报了"遮住整个上身"的东西，照样判比例失真；
特写里"占满画面"不判尺幅，但特写里手型异常照判；**④** 全景要 `body_h ≥ 0.50`、远景
`≥ 0.18`，人小不再是"所以不用判比例"的理由，且先用 head/body 比筛掉模型编的数。

**提示词层（B）——模板不再自己制造缺陷：**

- 手部大特写：`hand only` + `fill most of the frame` + 数指头三件套删掉，改成"手连同
  它按着的表面一起入画、占画幅约三分之一"——没有承载物的手只能画成悬空巨拳；
- 负向补 `duplicate hand / second hand / extra arm / six knuckles`（原来只防"手本身畸形"，
  不防"多出一只手闯进画面"）；
- 全景/远景写量化占位（`about three quarters of the frame height` / `less than one-fifth`）；
- 非人角色按整项摘掉 `male`、`light warm skin tone`、`narrow almond eyes` 这类人类美颜词
  ——#342 只加了爪的有机约束没摘词，等于提示词前半是帅哥、后半是骨爪。

回归：`_t347_qc_unit.py` 19 条 + `_t347_prompt_unit.py` 23 条全绿，`_t345` / `_t346`
未受影响。顺带修掉两个现场真 bug：`prop_scale` 判 fail 后又追加一条 ok（同一项一假一真）、
`negative_for(no_hands=True)` 输出里仍带 `bad hands`（破了 #305 的规则）。

**第三轮（#348）——改完之后新图明显变好，判据却报出四类与画面不符的结论。**
三张重出的首帧都对了（s15 五指正常的手按在裂开的玻璃上、s17 灰人咆哮对峙、s14 全身入画），
但 QC 分别报"画面被切成 2 格""人数不对""与资产不像""画面内容与镜头卡无关"。逐条查下来：

| 误伤 | 真因 | 现在的判法 |
|---|---|---|
| s17 单幅全景被判 2 格拼版 | 接缝判据把"天花板与后墙的交界"当硬切；真拼版跨缝逐像素差分中位数 20+，材质交界只有 5 上下 | 加锐度门槛 `median(diff) ≥ 12` |
| 全景里多出 1 人被判人数错 | 卡上只登记主体，同场景另一个角色在场是合理的 | 单人镜 + 全景/远景 + 只多 1 人 → unknown（不判死，也不记满分） |
| identity 说"发色要灰、画面是棕" | 画面有两个人，`q6` 报的是多出来那个的外观 | 画面人数 > 卡上人数时 identity 不下结论 |
| "撞碎玻璃门"首帧是两人对峙被判内容无关 | 撞击/砸/爆不是一帧能装的事，首帧只能拍冲击前一瞬 | 冲击类动作记 unknown，交给 i2v 补（"划出裂痕"这种结果名词不算） |

另外把 #347 里"全景↔中景一律判死"改回**用占高仲裁**：人占画高 25%~78% 就是正常全景
（全景是"人在环境里而且看得清"，不是"人必须很小"），小于 25% 才判死，拿不到占高证据记 unknown。
"人比景别该有的小"仍由 anatomy 的 `body_h < 0.50` 拦。

**还有一条画风传染链**——s14/s17 都被判"要 2D、画面是写实"，而 s15 干净。三层叠加：
① `anime_thick` 的风格锁原文含 `semi-realistic anime rendering`，SDXL 直接读成照片级；
② 场景主图（首帧的底图）没有反写实约束，出成写实便利店；
③ 首帧拿这张写实图当 init、denoise 0.85，留着六成结构也留着六成质感。
改法：风格锁改成"可见笔触 + 平面底 + 赛璐璐阴影 + not photorealistic"、场景主图补反写实句、
**非写实族把场景锚降级为弱锚（denoise 0.85 → 0.92）**，写实族维持 0.85。改完三镜全部 pass
（s14 88 / s15 88 / s17 76，零 fail 项）。

**第四轮（#349）——QC 给了 pass 88，人却比整条收银台还长。**
s14 里林默滑坐在地、腿被拉成一条，长度超过整条收银台。这次判据没报错（`size` 判人占画高 52% 合格），
错在生成侧提示词，两条都出在自己手里：

| 病根 | 原文 | 现在的写法 |
|---|---|---|
| 全景锚写成站姿专属 | `the body spans about three quarters of the frame height, head near the top edge and feet near the bottom edge` | 整个人在画内、上下留白、真实体长、**不为够边而拉伸**（蜷着只占四成高也合法） |
| 接地判据漏了"滑坐在地" | `_GROUNDED_RE` 只有"坐地"，匹配不到"坐**在**地" → 判成站姿 → 追加 `both feet planted with real weight` | 补 `蜷/弓着/坐在地上/倒在…/瘫坐/滑坐/靠墙坐/席地`；两处同源词表一起补 |
| 追加型守卫改不动存量串 | `ensure_shot_guards` 幂等追加，库里已有旧句 → `_ratio_claimed` 为真 → rebuild 三次一字不变 | 收口新增 `_grounded_anchor_fix`，就地升降档/还原误伤，任意方向幂等 |

守卫现在**分两档**：坐/靠/蜷一族才拿"人不比所坐的家具长"，躺/跪/蹲只拿"地面承重 + 真实体长"
（s4 躺泥水坑、s11 撞垃圾桶、s19 撞墙这些镜里家具句只是噪声）；站姿版另加"与柜台/货架的真实身高关系"。
实测 s14 重出 `00005`：**pass 94**、零 fail，人蜷腿坐地、长度不到收银台一半。

**第五轮（#350）——腿不长了，人却还高过货架。**
s14 第 5 版头顶仍高过身后海报与整排货架顶边。这轮病根更单纯：接地句全是**相对**约束
（体长对、大小腿比例对、腿不拉长、不比家具长），没有一个字说"这东西真实多高"；
全景锚又要求"整个人在画内、上下留白"，模型于是按画幅把人填满。补的是**绝对参照**：
坐地只到站立成人的腰、头明显低于周围货架/柜台/海报顶边、货架高耸于人。
旧串由 `migrate_grounded_tail()` 升级（追加型守卫不会自己更新，且旧串是新串前缀，
用 `in` 判断会越替越长）。实测 `00007` **pass 88**，坐长 405px < 货架高 510px。

**第六轮（#351）——换参照物挑同一件事：坐着头顶还压过收银台。**
实测人占画高 62%、收银台台面 27%，2.3 倍差距用景深解释不通。根子是**没有任何一条限制
"人在画幅里能占多大"**——写的全是相对描述（腰高、低于货架顶）。补两句：头低于身边
柜台/收银台**台面**、整人**最多占画幅约三分之一**。顺带发现林默的设定卡从来没写鞋
（第 9 版画成赤脚），新增 `_footwear_fix`：全景/远景无鞋词时补"穿配套鞋、不赤脚"。
实测 `00010` **pass 88**：人占 45%、近处货架高是人坐高 1.6 倍、脚上黑鞋。

**第六轮续（#351 第四轮）——要求"缩到 1/3 以下"，并从位置上找回真因。**
第 10 版把"最多占三分之一"写在提示词**末尾**，模型直接忽略。挪进景别锚、紧跟"全景"之后
（`_SIZE_ANCHOR` 与 `SHOT_SIZE_EN` 同口径）后 45% → 39%；再对**坐/躺/靠一族**的全景镜
换更狠的指令值（`_grounded_scale()`：约四分之一 + 前景空地板，给模型"把人推远"的理由）。
三次重出实测 50% / 36% / 44%——**这条杠杆在 36% 饱和**，要稳定跌破 1/3 得靠"pose 量测
占比 + 超阈值重投"，已列待办。同时把"先定尺度"写进 `director_thinking`：先定人占画幅多少，
再对最近参照物；**占比句必须跟着景别词写在最前面**。s14 采 `00015`（pass 88，人占 36%）。

**第七轮（#352）——量测 + 重投：把"人占画高"变成像素判据。**
提示词在 36% 见底、同一套词能掷出 36%~50%，所以这轮补量测：新增 `body_qc.py`
（`yolov8n-pose.onnx`，COCO 17 点，纯 onnxruntime 手写解码，CPU 40~120 ms，不占显存），
`frame_qc` 加第 12 条 `size_occ`——**只对坐/躺/靠的全景/远景设 42% 门槛**，超限即
`repair=["reseed"]` 自动换种子重掷；站姿全景只记录（双人对峙占六成本来正常）。
`SIZE_OCC_GATE=0` 一行可关。实测 s14 量到 39.7% 通过；压测把阈值压到 30% 时
首帧 60% 被判死并自动重掷一次，闭环成立（那一轮两版都 60%，说明重投是必要条件、不是充分条件）。

**第八轮（#353）——赤脚进负向；手部取景守卫按景别收口。**
正向写"穿配套鞋、不赤脚"压不住底模（`00009`/`00017`/`00018` 三版全光脚），改走负向：
`_barefoot_neg(shot)` 在**全景/远景 + 有角色 + 剧情没写赤脚**时追加 `barefoot, bare feet, …`。
更关键的是顺手挖出真因：为 P14 s32 加的**手部特写守卫**只要动作里有"手/指/掌"就往正向塞
`extreme close-up on the hand only … face out of frame`，s14 的"双手抓住大腿"因此让一个全景镜头
里同时写着"人只占四分之一"和"手占满画面"，模型各听一半 → 中景、人占 46~53%。
新增 `_part_guard_size_ok()` 把守卫限制在**特写/近景**。修完重投得 `00026`：
**occ 41.7% / pass 94 / 黑鞋**，s14 换帧；赤脚命中 4/5 版（负向比正向稳，但仍会被种子吃掉）。

**第九轮（#354）——复刻导演台 ①：自建 r2v 多参考 + H3 区间重拍。**
不装第三方 Director 节点，用本机官方节点自建两条链路：
**r2v**（`video_h3_r2v.json` + `video_refs.py`）把「首帧 → 角色三视图 → 场景主图」按
`<Picture N>` 顺序喂进 `MiniMaxH3ReferenceToVideo`，编号顺序就是锚定优先级（r2v 没有
first_frame 输入，第一张图必须当构图锚）；**Retake**（`video_h3_retake(.turbo).json` +
`video_retake.py` + `POST /api/shots/{id}/retake`）用 `LoadVideo → GetVideoComponents →
H3Retake` 只重做 start..end 那几秒，输出仍是整条片、原位回写，原片自动备份成
`*_pre_retake01.mp4`。出片时把采样配方写进片旁 `.json` sidecar，重拍读它选模板与步数
（带 turbo LoRA 的片必须走 turbo 模板），否则窗口内外质感会跳。
两个只靠实测才抓得到的坑：autogrow 参考图在 API 里必须是**嵌套** `{"ref_images":{"ref_image_0":…}}`
（扁平写法能过图校验、跑起来才报 `unexpected keyword argument`）；`start/end` 会吸附到约 0.14 s
的 latent 网格。`_t354_unit.py` 41 条全绿，s17 已用 r2v 真跑进采样。

---

按研究雷达的口径把两个点名项目过了一遍——**可行性 / 适配度 / 许可证**三档分开判，而不是"能跑就接"。

| 项目 | 可行性 | 适配度 | 许可证 | 结论 |
|---|---|---|---|---|
| `yakhyo/mediapipe-hand-landmark-onnx` | 高（纯 ONNX，CPU 40–150 ms/帧） | 高（MediaPipe 官方权重导出，点序有定义） | Apache-2.0 | **已采用**（#315 起 `hand_qc.py` 就是它，本轮核对 + 补报告字段） |
| `ngc23333/handkeypointsyolov11` | 高（YOLO11n-Pose 静态 ONNX，纯 numpy 解码） | **低**（训练集是 300 张手部 **X 光片**） | 仓库 MIT，**权重内嵌 AGPL-3.0** | **装上但默认关**，权重不入库 |

### 一、真正补掉盲区的是"四象限裁片"，不是换模型

`PalmDetection.detect` 把整帧 letterbox 进 192×192，宽画幅里手只占一小块时等效像素掉到 10 以下，
直接掉出检测分辨率。修法：全图检出 0 只手时，切 4 块 60% 重叠裁片各再跑一次 BlazePalm，
坐标贴回原图，后续 landmark 与几何判据**完全不变**。

P20+P21 共 **191 帧**首帧实测：

| 档位 | 检出帧数 | 单帧耗时 | 由过转败 |
|---|---|---|---|
| 全图 BlazePalm（原行为） | 66 | 75 ms | — |
| **+ 四象限裁片** | **93（+27 / +41%）** | 144 ms | **0** |
| + 裁片 + YOLO | 93（YOLO 再补 **0**） | 265 ms | 0 |

补回来的都是真手：握剑大特写（手掌正对镜头，`p20_s3`）、两人对峙各出一只手、动漫脸旁托腮手、雨夜远景小人物的手，
presence 0.97–0.99，指骨比全在正常区间、无一条畸形判据触发。
对照图：`docs/screenshots/p21/p21_hand_tile_qc.jpg`（左＝全图 0 只手，右＝裁片补检骨架）。

### 二、YOLO 那个：解码是对的，但它只认 X 光

- 训练域内（仓库自带 X 光示例图）：**score 0.936**，框正好框住手、21 点落在指骨关节上 → 解码没问题；
- 域外：MediaPipe 官方 3 张真实手照 IoU 最高 **0.12**；P20+P21 共 **31 只真手 0 命中**；112 帧 0 补检；
- 放开到 conf 0.05 后，框喂给 `hand_landmark` 的 presence 只有 **0.001–0.44**，全被 landmark 否掉（低分框是噪声，多个贴在画面四角）。

所以这一档 `use_yolo=False` 默认关（`HAND_QC_YOLO=1` 才跑），开了只多 120 ms、召回不增。
它的价值在方法论：labelme 标 21 点 → 静态 ONNX → 纯 numpy 后处理，将来训自己的手部小模型可以照抄。

### 三、落点与开关

`hand_qc._detect` 三档召回（每档只在上一档一只都没检出时才跑）：全图 palm → 四象限裁片（默认开）→ YOLO（默认关）。
结果新增 `per_hand[i].src`（palm / tile / yolo）、`tile_hands`、`yolo_hands`，`why` 末尾追加「［裁片补检 N 只］」，
`engines()` 暴露 `palm / tiled / yolo / yolo_on / yolo_note / yolo_license`，QC 报告里直接可读。

雷达已回写：`yakhyo` → **accepted**，`ngc23333` → **deferred**（附实测数字与 AGPL 风险）。
完整立项记录（含下载通道实测：`raw.githubusercontent.com` SSL 重置，`gcore.jsdelivr.net` 可用）：`docs/hand_integration.md`。
换机器补权重：`python tools\fetch_hand_weights.py`（权重 15 MB / 12 MB 落在仓库外 `D:\WFMJ\tools\hand_landmark\`，脚本入库、权重不入库）。
坑：yakhyo 的两个权重只挂 GitHub Releases（仓库 `weights/` 只有 `.gitkeep`），jsDelivr 镜像不了 → 国内用 `--from-dir <已有副本>` 拷。

> 注意：本轮的 `hand_qc` 改动要**重启后端**才在服务里生效；重启时正在跑的 P21 视频队列会被打断（`interrupted`，可续跑）。

---

## 本轮（#355，2026-12-22）歌曲题材冒烟：P22《最后一盘磁带》——设定守恒 / 年龄纠偏 / 题头容错 / 非人降级

前几轮都是"爽剧骨架"的题材（玄幻、盗墓、复仇、悬疑），这轮用户点名**以歌曲为题材**，等于把"文艺向"这条没人走过的路试一遍。新建 P22（1997 深水埗「永声唱片行」· 一盘没送出去的磁带 · 老板娘阿珊 38 岁 + 少年阿俊 17 岁，`hk_retro` / `niandai` / 16:9），结果第一屏就翻车：**大纲把用户给的人、道具、年代全换掉了**。

| # | 现象 | 根因 | 做法 |
|---|---|---|---|
| 1 | 创意写「阿珊 / 阿俊 / 磁带 / 双卡收录机 / 1997 唱片行」，大纲产出「林晚 / 阿哲 / 旧木箱 / 日记本」的悬疑怪谈，钩子写成"瞳孔剧烈收缩、脸在雨幕中模糊" | ① `golden.match_template` 只认 5 套爽剧关键词，年代/音乐一个都不命中 → 回落成爽剧菜单；② `outline_rules()` 是全局硬约束（耳光/血人抬头笑/DNA 报告）；③ 创意原文放在 prompt 最后一句，被当成灵感 | `GENRE_TEMPLATES` 增补第 6 套「年代·怀旧（物件与时间式）」；`match_template` 加年代/唱片/磁带/老歌/结业/1990 关键词；新增 `outline_rules(restrained=True)` 克制式钩子；system 加「设定守恒（最高优先级，违反即废稿）」；创意原文提到 prompt 最前面并标「设定基线」 |
| 2 | 提示词里写着 `题材/风格：niandai` | 前端传的是题材 key，直接拼进中文提示词 | `GENRE_LABELS` 映射成「年代逆袭（niandai）」 |
| 3 | 剧本把「38 岁老板娘」写成「阿珊（50 岁）佝偻着背、呼吸急促、眼神死死盯着」 | `characters_brief` 只回前端不落库，写剧本时模型看不到年龄；`SCRIPT_FORMAT_SYSTEM` 又是爽剧那套"3 秒冲突 + 留存波形" | 人物表写进 `Episode.outline`；写剧本时前置人物表；新增 `_cast_ages()` / `_age_repair()` 做确定性纠偏（返回 `age_fixed`）；新增 `SCRIPT_FORMAT_RESTRAINED`（情绪累积 + 克制表演 + 台词 ≤6 句） |
| 4 | 剧本首行写成 `场号 1-1 永声唱片行 [内][夜]` → `scenes_found=0`，拆解拿不到场 | 题头两条正则都不容忍「场号/场次/场景/第」前缀 | 两个正则都加可选前缀（不参与分组），提示词补"不要写「场号」两个字" |
| 5 | 候选角色里多出「收录机」 | `_demote_props_from_cast` 只按名字精确命中道具候选，剧本写「收录机」、道具候选写「双卡收录机」 | 新增 `_nonhuman_name()` 器物词尾判据（机/器/柜/桌/簿/纸/卡带/唱片…），命中即降级成道具；实测 收录机/双卡收录机/死亡登记簿 True，阿珊/灰人 False |
| 6 | 新建任务一直"排队中：前面还有 1 条在等 GPU"，连纯文本大纲也堵住 | #354 那次扁平 `ref_images` 的图过了校验、执行时炸，ComfyUI 把它留在 `queue_running` 且不再推进，`_heavy_lock` 被占 | 本轮人工 `POST /tasks/{id}/cancel` + ComfyUI `/interrupt` 清掉；零进度分级超时列入下一轮（默认 stall 45 分钟太长） |

**实测**：修完重跑，大纲人名/道具/年代/基调全保住（钩子变成"手指悬在播放键上方"），剧本 `scenes_found=1`、年龄 38 未漂，拆解 13 镜 / 1 场，候选 `cast_prop_demoted=["s11·收录机"]`，资产 7 张出齐（2 角色三视图 + 1 场景板 + 4 道具板），场景主图年代感（雨窗霓虹 + 黑胶货架 + 钨丝暖光）对得上 `hk_retro`。r2v 真跑同轮收尾：任务 2275（P21 s17，`video_refs:true`）**done / 124 帧**。

> 边界：① 歌曲题材目前**没有本地"生成一首歌"的链路**——ComfyUI 装了 ACE-Step 节点但没权重，成片只能靠现成曲库 + TTS 念白；② 克制的副作用是本集台词 0 句（限 6 句、模型给了 0），后续要把"至少 2 句"写成下限。

### #355-b 首帧收口：从 10 pass / 3 fail 到 13 镜全 pass

同一天继续往下跑首帧，又挖出 5 个真缺陷——两类在生成侧（模板），三类在判据侧（QC 误杀）。

| # | 现象 | 根因 | 做法 |
|---|---|---|---|
| 1 | s7「背带勒肩」一直出成"阿俊伸手冲镜头、五指糊成一片"，部位特写模板像没生效 | `_body_detail_vars()` 与 `_part_shot_vars()` 都拿 `slots_en["shot_size"]`（英文）比中文 "特写"，判据永远不成立 → 模板长期空转 | 三处调用统一改传中文景别（`_sz_cn` / `r.shot_size`），rebuild 路径补上 `_body_detail_vars → _part_shot_vars → _prop_closeup_vars` 的优先级 |
| 2 | 部位特写把衣服一起脱掉：灰校服 → 黑背心 → 裸肩（连改两版） | 模板写 `the {part} occupies the greater part of the frame`；服装只靠参考图 | 改 `tight on the {part} while the collar and the garment edge stay visible`；新增 `_outfit_of(looks)` 从 `char_looks` 抽衣物写进 prompt（`wardrobe: grey school blazer, …`） |
| 3 | `prop_scale` 把"背带压肩"判成道具过大（58 分，连两版复现） | 穿戴类道具本来就不是"一只手拿得住"的，斜挎还天然横跨半躯干 | `character_bible` 新增 `is_wearable()`（背带/腰带/围巾/绳…），命中时 `hand_ok` 不参与、`covered` 只认"整个上身/全身" |
| 4 | 全景里卡带占身高 5%，VL 仍答 `hand_ok=false`（看着像货架上排着的），s1 被判 64 fail | `hand_ok` 单独就能定死 | 新增 `_ratio_ok`：量化占高已证明拿得住时，`hand_ok` 不再单独判 fail |
| 5 | 「吉他背带」明明压在肩上，判"道具没入画" | `_prop_hit` 汉字重合匹配，VL 报的是英文 `brown leather strap`；`q2` 还会整题空答（`raw_q4=null`）而 `q5.item` 已报出"肩带" | 新增 `_PROP_EN_WORDS`（17 组中英别名 + 中文同义组）+ `q5.item` 兜底 |
| 6 | s6 纸上写的是「陈默：磁带已备好，地址在…」——片内根本没这个人物，QC 还 82 分 pass | 纸面文字只在"纯物件纸类特写"分支注入，凡有人的镜提示词里只有 `a single sheet of aged yellowed paper` | 新增 `_paper_text_seg()`，在拆解组装与 rebuild 两条路径落定 `image_prompt` 后统一追加 `the paper reads "断章的夏天" …` |

**实测**：s7 第 6 版 `p22_s7_first_00014_.png` **pass 82**（灰西装 + 深蓝长裤 + 背带压肩 + 红痕 + 一只手扶背 + 脸出画 + 唱片行背景）；13 镜重判 s1 82 / s2 94 / s3 94 / s4 94 / s5 82 / s7 82 / s8 94 / s9 94 / s10 94 / s11 100 / s12 82 / s13 94；`_t355_unit.py` 49 条全绿，后端已带新代码重启。

> 边界：s6 纸面字改对了但人头出画（要"举纸给对面看"，画面只到胸口），s12 阿俊那把吉他琴体被手挡掉一半——两处已记 issue_list，不阻塞出片。

---

## 本轮（#342，2026-12-21）P21 换画风族冒烟：日系厚涂动漫 × 现代都市，19 处缺陷

P20 是「玄幻 × 电影写实」，本轮把画风族整个换掉——**日系 2.5D 厚涂动漫 + 现代都市雨夜**（project 21 / ep9「雨夜倒计时与第一个灰人」，24 镜 / 88.0 秒），验证既有的守卫、QC 判据、模板在新族上还成不成立。结论：**流程能跑通，但写实族攒下的判据在动漫族上大量误杀，时代/道具/非人三块集中翻车**。

首帧：**21 / 24 pass**（s17 / s18 / s20 三镜为「怪物」镜，仍 fail，见末尾遗留）。视频 / 配音 / 成片在本轮继续跑。

### 一、题材与时代（换族第一堵墙）

| # | 缺陷 | 修法 |
|---|---|---|
| 1 | 年代守卫是**单向**的：只挡"现代词进古装戏"，现代都市戏里照样能塞进"古风石板路瓦檐老巷" | `style_vocab.era_family()` + `script_service._era_world_ctx()` **双向**硬约束，新增 `_ERA_MODERN_BAN`；`storyboard_skill.constitution()` 补年代族条款 |
| 2 | 场景 12「暴雨夜巷口」加"雨"后被整体拽向古风石板路 | 现代城市后街词必须与雨词同时钉；场景板 `design_board.scene_part_prompt` main 分支加 `_no_text`（招牌伪汉字） |
| 3 | 环境物质（泥水 / 积水 / 血泊）被晋升成**道具**，于是镜里被当成"要摆在手上的东西" | `_AMBIENT_SUBSTANCE_WORDS` / `_is_ambient_substance()` 拦截 |

### 二、天气与道具状态

| # | 缺陷 | 修法 |
|---|---|---|
| 4 | 室外雨夜**缺降雨词**（场景名带"雨"但提示词里没有 rain） | `_RAIN_CUE` / `_RAIN_TOKEN_RE` / `_weather_guard()`，拆解与 rebuild 两路径各挂一次；只对 `int_ext='外'` 生效，室内反向清 |
| 5 | 伞**没撑开**（参考图是收拢状态，动作是"撑伞"，两者互相抵消） | `_umbrella_guard` 从"追加"改为**就地改写**（`folding umbrella` → `an open black umbrella`，`holding an umbrella` → `holding an open umbrella up over the head`）；同时 `_prop_main_ref` 在动作含"撑"且道具名含伞时**剔除该参考图** |
| 6 | QC 把**雨伞**判成"像大尺寸海报" | `prop_size_class` 加 `_UMBRELLA_WORDS` + umbrella 档（0.62），`prop_scale_clause` 撑开/收拢两版 |
| 7 | QC 把**电动车**判成"单手举不起来" | vehicle 档（0.95）+ vehicle 版比例句 + `frame_qc` 对 vehicle 跳过 `hand_ok`/`covered`，`_limit` 提到 1.30 → s2 重判 pass |

### 三、构图与景别

| # | 缺陷 | 修法 |
|---|---|---|
| 8 | 躺/跪/坐镜被追加"双脚落地" | `prompt_optimizer._GROUNDED_RE` / `_grounded()` / `fix_grounded_stance()`；各 guard 全支持 `grounded`，rebuild 里先就地改写脏文本（幂等段认领会跳过守卫） |
| 9 | 多人镜**第二人动作丢失**（陈老撑伞整条消失） | `_action_short(keep_multi=)` 按分号切段 + `_split_by_names()` + `_shot_action()`（双人各 ≤12 词、总预算 28 词） |
| 10 | 空镜特写永远出**全景**（三级叠加） | ①`_empty_shot_framing` 三分支（有道具→macro；物质在动→extreme close-up on the patch of ground；其余→the detail that carries this beat）；②`_closeup_scene()` 把场景概念降级为 `a dark blurred interior behind the detail`；③`shot_service._soft_closeup_skip` 空镜特写跳过场景弱锚；④`shot_service._scene_skip` 空镜特写**不注入完整场景词**（这是 s24 连出四轮全景的真根因——前三级都被这一层覆盖回去了） |
| 11 | 空镜特写主体是**电子屏**时仍写"the detail that carries this beat" | `_empty_shot_framing` 加 screen 分支：点名"一块屏本身、只有一块屏在画面里、禁止可读货架" |
| 12 | 双时刻动作被画成**并排两个数字** | `_TWOMOMENT_RE` + `_freeze_moment()` 统一压成 `reads 00:44`（变化归 i2v，单帧只取一刻） |

### 四、角色与画风

| # | 缺陷 | 修法 |
|---|---|---|
| 13 | 非人角色吃**人类美颜词**（"俊美青年 + 机械手臂掐脖子"） | `_beauty_short_for` 加非人判据（monster/creature/faceless/claw/bony/无脸/骨爪…）→ 返回空串 |
| 14 | 骨爪被画成**机械臂**（"bony claws"在动漫语料里大量对应赛博义肢） | `_NONHUMAN_RE` + `_nonhuman_clause()`，并在 rebuild 的**最终提示词收口处**再兜一次（`char_looks` 可能是库里旧串，`_look_of` 改不到它） |
| 15 | QC 把**有机骨爪**判成"机械手 / 机械手是人工的"，连判两轮 | `frame_qc` 对非人镜整体放过"手/臂/爪/指/机械/金属"类多余物；pose 判据只在"四肢数量异常"时才判死 |
| 16 | 同色系被当成**换衣**（期望"米"，VL 读作"卡其"→"认不出是同一个人"） | `frame_qc` 加同色系豁免（米/卡其/浅棕/驼/沙 一族，灰/银/白一族，棕/褐/咖啡一族） |
| 17 | 动漫族空镜滑向写实 | `style_vocab.anime_thick` 负向扩到含 `live-action film still / DSLR photo / real human skin texture / visible pores / documentary footage / 3d render / octane render` |

### 五、工程侧

| # | 缺陷 | 修法 |
|---|---|---|
| 18 | 同一段提示词在库里**重复两遍** | `persist_shots` 四字段与 rebuild 写回前都过 `_dedupe_saved()` |
| 19 | **重启后端会打断队列**：在跑的任务变 `interrupted`，且"同镜去重"会把新任务合并到一条已 `interrupted` 的旧任务上（s20 的第七轮就这样被吞掉），另外重启后偶发任务卡在 `running 0.94` 不落状态 | 本轮先记入 `docs/p21_issue_list.md` 第 19 条；去重判据需从"30 分钟内 pending 也算活着"收紧为"只认真正 running/pending"，与状态落库一并下一轮改 |

### 六、界面

十个阶段 + 配置七页签全部重拍（`docs/screenshots/p21/`），首帧联系表 `p21_firstframes_sheet.png`。

完整缺陷清单与逐镜验收：`docs/p21_issue_list.md`。

**遗留（需拍板）**：s17 / s18 / s20 三镜的角色段在 `image_prompt` 里仍是"人类帅哥"串，与库里的 `char_looks_json`（正确的无脸灰皮怪物串）**脱节**——`characters` / `char_short` 槽的渲染路径还有一处绕过了 `char_looks`，首帧照帅哥画、QC 靠参考图勉强判过。定位到 `reassemble_episode_prompts` 的槽位装配区，尚未收口。

---

## 本轮（#341，2026-12-21）P20 第四轮：韩铎角色板重出 + 血字正面特写补镜（25 → 26 镜）

#340 交付时留的三条边界（板上旧靴、s19 血字偏笔画化、s10 单帧画不出下坠）里，前两条本轮落地，第三条按既定口径只记录。

| # | 事项 | 做法 | 结果 |
|---|---|---|---|
| 1 | 韩铎三视图板仍是现代工装靴（#340 只改了 DB `clothing` + 逐镜 look_guard，板是旧图） | task **2109** `asset_compose` 重出角色板（`img_qwen_image`，compose A，21:9 三视图 + 胸像） | 新板 `p20_portrait46_sheet_1978683041.png`：**深色布靴 + 布绑腿 + 布底**，背面/侧面同样成立；`p20_03_assets.png` 已重拍 |
| 2 | s19 断剑血字近看偏笔画化，读不出字形 | 按「纸面文字须单独出正面特写镜」口径，**在 s19 之后插入一镜**（idx 20，`平视`/`固定`/2s/`insert_cut`），只拍剑身平面 | 26 镜；新镜 `p20_s20_first_00003_.png` 为正面平视、血字满铺剑面、笔画完整，QC pass |
| 3 | 插镜会打乱配音（`shots` 表**没有音频列**，vo 按 idx 拼名 `p20_e8_sN_voM.mp3`） | 倒序重命名 3 个文件（21→22、22→23、23→24），再 `update idx = idx+1 where idx>=20` | EDL 逐条核对：s22「怎么办……」→ `s22_vo0.mp3`、s23「血祭开锋」→ `s23_vo0.mp3`、s24（沈砚）→ `s24_vo0.mp3`，全部对齐 |
| 4 | 极近特写第二版反而退步 | 试了「彻底去掉环境、只留剑面」的强约束版 | 出成剑横在地上、环境占比更大，还带出 `green glowing cracks`（s12 已明令禁止）→ **回退第一版** |

**实测数据**：角色板 3–5 分钟（task 2109）；s20 首帧每版 ≈4 分钟，共 2 版；EDL reset 26 clips → 渲染
**99.49s / 2369 帧 / 960×544@24fps / 14.0MB**（原 97.45s，+2.04s 即新镜时长）；26 格首帧表 `p20_firstframes_sheet.png`（全 pass，无红标）、
成片 12 格 `p20/p20_final_sheet.png`（抽帧点 4.15 / 12.44 / … / 95.34s）均已按新成片重拼；4 张界面图（assets / storyboard / edit / export）重拍替换。

> 边界（照实记）：① SDXL 的极近特写有构图惯性——即使写 `the blade fills the frame edge to edge`，仍倾向把道具"放在地上"并带出环境，
> 做不到真正的满幅微距；② 血字是**拟古字形**而非可读汉字句，笔画完整度达标、语义不可读，属生成模型能力上限；③ 新镜让成片时长从 97.45s 变 99.49s，
> 任何以旧时长写死的脚本（抽帧表 `DUR`、对比图）都要同步改。

---

## 本轮（#340，2026-12-21）P20 第三轮返修：9 镜逐镜重出 + 8 步档实测 + 时代感守卫

#339 交付时留了三条边界（9 镜 QC fail、s11 换脸偏色、韩铎现代靴 / s4 剑尖耀斑）。本轮把这 12 条逐条打掉，
**9 镜 × 3 轮 + s4 = 10 张首帧全部 QC pass 100**，s11 的 8 步档实测结论是"更差"，已回退。

| # | 现象 | 根因 | 做法 | 实测 |
|---|---|---|---|---|
| 1 | s5「拔剑对峙」承接串被写成 `still blood on lips, eyes burning with determination` | `_carry_state` 的 `_KEEP_V` 收了 `blood`，把上一镜的**表情**整段搬进物理镜 | 新增 `_FACEY`（lips/mouth/eyes/gaze/brows/teeth/expression/stare…）与 `_PROPISH`（holding/grip/wet/bandage…），段内带面部词又无手持物 → 丢弃 | s5 pass 100 |
| 2 | s7/s10 明明是「沈砚血气裹身」「沈砚垂直下坠」，却被硬塞 `he reacts with a visible startle` | `_bind_subject` 只认代词，`Shen Yan is …` 被当成"无主语的环境事件" | 加「句中已有角色名」判据；`_reaction_phrase` 兜底改返回空串（认不出就不写） | s7/s10 pass 100 |
| 3 | s8 承接被截成 `still both hands grip the sword hilt while dark red` | `_trim_state` 按字符硬截，留下悬空连词 | 连词切断表（while/whereas/because/and/with/but/which/that/as，位置 ≥3 词才切） | s8 pass 100 |
| 4 | s5 拔剑镜写 `running`、s8 半蹲写 `both standing`、s12 跃起抛剑写 `standing` | 体位是拆解模型随手给的，与动作反向 | 新增 `_posture_ok(phrase, action_en, action_cn)`：standing ↔ 蹲/跪/坠/浮/悬/跃/纵身/拔剑，running ↔ 拔剑/对峙/坠落，冲突即丢 | s5/s8/s12 体位串全清 |
| 5 | s19 空镜要「断剑表面血字特写」，出成全景 + **一个人抱着巨大木板/石碑** | 拆解给纯道具镜挂了沈砚；空镜模板只按"有人/没人"分叉 | `characters_json` 等三列清空 + `_empty_shot_framing` 在有道具时给 `macro close-up on the object surface, object fills the frame edge to edge` | s19 第 5 版 pass 100（断剑斜插、血字清晰） |
| 6 | s7 全景里人被画到最左、只占 1/10 高度，古剑独占前景 | 景别写"全景"但叙事主体是人 | 改中景 + `composition_anchor` 写「Shen Yan fills the middle of the frame from the knees up」 | 第 5 版 pass 100，人为主体、双手扣柄、血气裹肩 |
| 7 | s12「悬浮抛接断剑」两版都画成两人站着举剑 + 右壁绿发光裂纹 | 模板的"谁持械/谁空手"句把它写成持械对峙；`hovers` 在 SDXL 单帧里落不了地 | 持械句改 `a broken blade tumbles end over end in mid-air between them`，动作改"跃起掷出"，追加 `no green glowing cracks on the walls` | 第 7 版 pass 100：剑在空中翻滚、左人一臂前伸、右人双手接 |
| 8 | s9「双脚踩石台边缘」被判"约 2 格拼版" | 台沿是一条贯穿全幅的横向硬边（y=423/514，cons=0.96），`detect_panels` 当成缝 | `_seam` 加两条：缝下 12 行均值 <45 且缝在中线以下 → 前景遮挡；上下 12 行行亮度轮廓相关 ≥0.55 → 同一场景 | `detect_panels` 返回 `panels=1`，QC 重跑 pass 100 |
| 9 | 韩铎靴子一直是**现代工装靴** | 角色 `prompt_json.clothing` 写的是 `black leather boots` | 改 `black cloth boots with wrapped puttees, layered cloth soles` + `look_guard()` 逐镜兜底 | s4 新版为深色布靴绑腿 |
| 10 | s4 剑尖有纯白过曝耀斑、剑柄悬在掌外 | 提示词里没有任何高光/握持约束 | `flare_guard()`（soft highlight rolloff, no clipped white specular hotspot）+ 握柄句（all five fingers wrap the hilt, pommel inside the palm） | s4 新版耀斑消失、五指控柄、pass 100 |
| 11 | s11 换成 8 步档想修"换脸 + 冷绿转暖橙" | —— | 新建 `video_h3_turbo8.json`（steps 8，其余 17 节点同构），`VIDEO_WF_BY_MODEL` 登记 `vid_h3_turbo8` | **实测更差**：偏色提前到第 2 帧、暖橙更重、末帧脸完全换成另一人。已回退 4 步版 |
| 12 | 首次提交 8 步任务直接 failed：`模板中不存在节点 class_type=MiniMaxH3ImageToVideo` | `VIDEO_WF_BY_MODEL` 没有 `vid_h3_turbo8` 键，静默回落 Wan 模板 | 补映射 + `REF_VIDEO_MODELS` 三元组 | 任务正常跑完 |
| 13 | s4 换了新首帧后重出视频，**半躺的沈砚被 4 秒拉起来站好，剑也没了** | 接续尾帧判据只看人数/景别：s4 近景 2 人、s5 全景 2 人，差一档 → 放行，于是 i2v 被要求"走到下一构图" | `_continuation_end_frame` 加 `_GROUNDED_RE`：本镜主体在地面支撑（撑地/躺/跪/蹲/crouch/lying）一律不接尾帧，硬切 | 重出后构图守住 |

**另一个自己踩的坑（值得记）**：`fix_era_wear` 的第一版把负向清单里的 `no sneakers / no rubber soles / no zippers`
一并改写成 `no cloth boots`，于是同一句里既有正向 `cloth boots` 又有 `no cloth boots`（s7/s12 各出现 3 次），
等于让模型"既穿布靴又别穿布靴"。补 `_is_negated()`：命中位置前 18 字符内有 `no/not/without/avoid` 就原样保留，只换演员描述。

**实测数据（本机 8G 卡）**：单镜首帧 3–5 分钟（双人 merge 8–10），8 步 i2v ≈ 4 步的 3.5 倍（本次 28 分钟 vs 8 分钟）；
9 镜共 3 轮、11 次出图、2 次重排 QC，s4 首帧与视频各 1 次；EDL reset 后重渲成片 97.45s / 2321 帧 / 960×544@24fps / 13.8MB；
`docs/screenshots/p20_firstframes_sheet.png` 25 格已重拼（全 pass，无红标），`docs/screenshots/p20/p20_final_sheet.png` 按新成片重拼，
17 张界面图重拍，新增三张对比：`p20_issue_s4_video_3ver.png`（旧耀斑 / 接尾帧崩坏 / 新）、`p20_issue_s11_4s_vs_8s.png`、`p20_issue_s12_first_2ver.png`。

> 边界（照实记）：① **8 步不是解药**——H3 turbo 在 steps 8 下身份漂移更快、偏色更早，往后不再提供该档作推荐；② s10「垂直下坠」在单帧里仍表现为"站在石台上举剑"，语义只能靠 i2v 补；③ 韩铎角色三视图板仍是旧靴，只有逐镜首帧受 look_guard 保护；④ 局部特写进 i2v 的崩坏只能靠静图推镜绕开；⑤ 血字类道具的字形近看仍偏笔画化，须单独出正面特写镜。

---

## 本轮（#339，2026-12-21）P20 玄幻仙侠 × 电影写实：从建项目到成片的 16 处硬缺陷

新建 P20（`genre=xuanhuan_xianxia` + `style_preset=cinematic_film`，16:9，`lifelike=1`，`auto_polish=1`，`beauty_level=raw`），
一句话 → 大纲（task 2035）→ 剧本（2036）→ 拆解（2037，**25 镜 / 90s**，场景 10「废弃剑冢」10 镜 + 场景 11「剑冢禁地」15 镜）
→ 资产（角色 45 沈砚 / 46 韩铎 / 47 剑无咎，场景 10/11，道具 15/16/17）→ 25 镜首帧 → TTS（11 句）→ 6 镜视频 → EDL → 成片 **97.45s**。
全程逐字段读库 + 逐帧看画面，修掉下面 16 条——前 9 条是"生成链路写错"，后 7 条是"判据写错导致自己把画面带歪"：

| # | 现象 | 根因 | 做法 | 实测 |
|---|---|---|---|---|
| 1 | ep8 剧本 2347 字，尾部整段复读 | 生成收尾无限重复同一句 | `script_service._trim_degenerate_tail` | 2347 → **1476 字**，场景完整 |
| 2 | 剧本解析出 **0 场景** | 剧本题头没写方括号，`[场景 N]` 正则不命中 | 新增 `_SCENE_RE_LOOSE` / `_SCENE_HDR_RE` 宽容匹配 | 解析回 2 场景 25 镜 |
| 3 | s22 动作点名了角色，`characters` 却是空 | 拆解漏填主体 | `shot_consistency.fix_orphan_action` 兜底补主体 | s22 → `["沈砚"]` |
| 4 | 重铸槽位后道具年代写成"现代都市"，画面出现现代器物 | `rebuild_slots` 不带题材上下文 | 传入 `world_ctx`，年代口径随题材走 | 道具 15 年代纠正为 `ancient chinese fantasy` |
| 5 | 所有道具 `category` 一律 `core` | 槽位说明没给枚举 | 改成三选一枚举（core / hero / background） | 新板不再一律 core |
| 6 | 双人镜"谁持武器"反转（韩铎剑指沈砚 → 画面变成沈砚持剑） | 合成提示词按出场顺序塞武器 | `_weapon_owner_clause` + `_slots_for` + `_multi_layout_hint(action=…)` 按动作归属 | s4 恢复「韩铎剑指沈砚下颌」 |
| 7 | 中景镜被写成"手部特写"（构图退化） | 动作原文里的手部微观词（指尖/指缝）被当成景别 | `_action_short` 加 `_MICRO_HAND_RE` 剥离 | 中景镜不再退化成手特写 |
| 8 | 剑冢里出现**现代玻璃煤油灯** | 玄幻负向词不含现代灯具 | `style_vocab.xuanhuan_xianxia.negative` 追加 modern lamp / glass shard | 重出场景不再带玻璃灯 |
| 9 | **接续尾帧把下一镜的人拉进本镜**：s1 单人近景接 s2 双人中景首帧做 end_image，i2v 1.5s 后整幅重画成双人对峙 | 旧判据「人数差 ≤1」放行了单人→双人 | `_continuation_end_frame` 改**人数必须完全相等** + **特写不接非特写** | 全 25 镜只剩 s21→s22（mid→close 推进）会接尾帧 |
| 10 | s1 手捏残片被 i2v 演成挥剑打戏 | `_STRIKE_WORDS` 里有裸 `sword`/`blade`/`knife`/`explode`，道具名词被当打斗 | 移除裸道具名与 explode，只认挥击/命中短语；补中文拔剑/出鞘/劈下/挑开 | 单测 `_t339_test_act.py` 7 例全过 |
| 11 | s1 视频仍有侧脸转动 | `BEAT_TOKENS["hook"]` 写死 `body caught mid-motion`，逼模型给全身动作 | 改为 `eyes locked on the trigger object, shoulders tight, breath held`（不预设运动方向） | 不再自编转身 |
| 12 | 人物在 i2v 里换脸 / 走位 / 凭空进人 | 视频提示词只有动作，没有"人别动"的硬约束 | `physics_guard._CAST_LOCK`：`the same people stay exactly where they are and keep the same pose, face and costume throughout … no new character enters the frame, no cut` | s11 构图与人物保住（脸型仍有漂移，见边界） |
| 13 | 局部特写（s13 拳头握剑柄 / s9 双脚）一进 i2v 就崩成"白衣人张开双臂站在发光洞穴" | 特写镜没有空间信息，i2v 只能自由发挥 | `shot_service` 新增 `_LOCAL_CLOSEUP_RE` + `_local_closeup_spec`，命中即走 ffmpeg **静图推镜**（`__fx.mp4`）；也可在 `motion_json` 打 `{"local_closeup":true,"zoom":0.03}` 人工标记 | s1/s13 走推镜后四帧验证零漂移 |
| 14 | 剪辑页预览是竖条，成片却是横幕 | `edit_edl.build` 里 canvas 写死 `{w:544,h:960}` | 按 `Project.aspect_ratio` + `h3_long_side` 反算 | P20 → `960×540`，EDL 25 条（6 video + 19 still） |
| 15 | 视频跑到 85% 被判"服务重启导致中断"，s1 连废 3 条 | `watchdog.ps1` 探活超时 3s、连判 6 轮就强杀；i2v 忙时后端首字节要 4–8s | 超时 10s、判死 8 轮、强杀前查队列有无 running（有则 hold） | 长任务期间不再自杀 |
| 16 | 渲染完成后**成片页仍是空态**：没有预览、没有下载 | `export-status` 只认 `final_epN.mp4`，而 EDL 渲染写的是 `final_epN_edit.mp4`；下载端点却指向 `_edit`，状态与产物两套口径 | 新增 `_episode_export_paths()` 统一回退解析（`_edit` 优先），状态/成片/混音/SRT 四个端点共用 | `final_ready/mix_ready/srt_ready` 全 true，成片页出现播放器与 SRT 下载 |

**实测数据（全部本机 8G 卡）**：单镜首帧 3–5 分钟（双人 merge 8–10），i2v 单条 5–8 分钟，拆解 20 分钟，静图推镜秒级；
EDL 渲染 25 段 → `final_ep8_edit.mp4` 97.45s / 2321 帧 / 960×544@24fps / 13.8MB，烧入 11 条字幕，另有 `_mix.mp4` 与 `.srt`。
首帧联系表 `docs/screenshots/p20_firstframes_sheet.png`（25 格），成片抽帧 `docs/screenshots/p20/p20_final_sheet.png`（12 格）。

> 本轮能力边界（照实记）：① **4 步 turbo + 4 秒 i2v 吃不住"人物静止 + 环境在动"的双层语义**，s11 带主体锁定重出后构图保住但脸型仍漂、光色由冷绿转暖橙——局部特写这类镜只能走静图推镜；② s4 剑尖处过曝耀斑、韩铎靴子仍是现代工装靴；③ 9 镜 QC fail（s3/s5/s7/s8/s9/s10/s12/s18/s19）是内容级构图问题（头被裁、主体反转、头身比），未在本轮返修；④ 场景 10 边缘仍有椅背残留。
> 明细与逐镜证据：`docs/p20_issue_list.md`。

---

## 本轮（#329，2026-12-20）分镜"各演各的"：承接 / 因果 / 像素约束三层修复

P18 成片被用户判为「**所有的分镜完全没有关联性，各自演各自的，没有承接，完全不知道发生了什么**」。逐字段读库后确认是三层同时缺失：

| 层 | 实证（修前） | 做法 | 修后实测 |
|---|---|---|---|
| 承接文案 | 20 镜 `continuity_guidance` 全是机位模板句，`prev_summary` 里中文 `action` 取不到 → 动作承接 **0/20** | `continuity.py`：取翻译层 `_en.action`，`prev_summary` 写成"上一镜 ended with: state;action，接着同一姿势/同一只手/同一道具/同一光"；新增 `entry_state`/`exit_state`（+中文版）并落库 | 动作承接 **17/20**（另 3 镜是跨场首镜），`entry/exit` **20/20** |
| 拆解因果 | s6 `characters=[]`、`props=[]`，动作却是「手握着铁锹疯狂挖掘」——无主的手；s8 白骨凭空出现 | 三闸门升为四道：`fix_orphan_action()`（空 cast + 肢体动作 → 继承上一镜的人 → 全片首个出场角色 → 改环境动作）；拆解 prompt 加"叙事链自检"（不许重复起手 / 新道具要有铺垫 / 空镜不许写手部动作）；**rebuild 路径同跑** | s6 → `["小满"]` + 「小满双手握着铁锹疯狂挖掘」 |
| 像素约束 | `needs_end_frame` 几乎全 0、`end_frame_path` **全空** → 每镜单帧 i2v 自由演化，镜间没有一帧相连 | `_continuation_end_frame()`：同场 + 紧邻 + 人有交集（人数差 ≤1）+ 景别跨度 ≤1 档 + **下镜首帧自身 QC 不为 fail** → **下镜首帧当本镜尾帧**走双帧 i2v；纳入 `has_end`（解除 49 帧封顶），H3/Wan 两分支都接 | 可接续镜 **0 → 5/20**（s2/s7/s10/s18/s19）；s13 因下镜首帧被判"分格拼版"而退回单帧，其余 14 镜是不同主体正反打/空镜/跨场，主动不接 |

分镜页同步把承接摊开：卡片在 #323 承接条下新增一行 **`切入：… / 转出：…`**（hover 看英文原文），单看一张卡就能读出"从哪接上、交到哪去"。证据 `docs/screenshots/p18_cont_bridge.png`。

**端到端验证（不只查库）**：真跑 s13 一镜视频（task 1988，`vid_h3_turbo`，`p18_s13_video_00002__lc.mp4`，960×544@24fps / 107 帧 / 4.46s，meta `end_frame: true`）。ComfyUI `/history` 里该 prompt 的原始输入确认 `first_frame = p18_s13_first_00006_.png`、`last_frame = p18_s14_first_00002_.png`、`length = 107`——首尾帧确实进了采样图。但 `docs/screenshots/p18_s13_cont_endframe.png` 三联对比显示：**turbo 4 步 LoRA 对 last_frame 收敛力弱**，末帧仍停在"人举灯"而没被拉到 s14 的静物特写。即双帧接续在 turbo 档只能保"同人同场同光"，像素级接缝要换全步数档或末帧 anchor 重采样（本轮未做，已记入文档边界）。

完整诊断与实测：`docs/smoke_p18_continuity.md`。

---

## 本轮（#328，2026-12-20）视频→成片：两处静默截断（时长 + 音轨）

P19 的 25 镜视频跑完后走成片，发现"片子比剧本短 20 秒、而且几乎没声音"。两处都是**不报错但吃内容**的截断，已在链路里修掉：

| # | 现象 | 根因 | 做法 | 实测 |
|---|---|---|---|---|
| 1 | 拆解 4–5s 的镜，出片一律 **3.06s**（49 帧 @16fps），`export_final` 按真实长度拼 → 103s 的戏拼成 ~80s | 单帧 i2v 为防末帧跑飞封顶 49 帧，下游没人把时长补回来 | `generate_shot_video` 出片后做**时长对齐**：实测与 `shot.duration` 差 >0.25s 且 ≤1.75 倍时 `setpts` 等比重定时（动作节奏还原、不补静帧），落 `*_rt.mp4` 写回 `video_path`，meta 记 `retime`；失败只告警 | 21 镜需要对齐，全部落在 4.00s / 4.94s；逐镜 `实际/目标` **25/25 OK**，成片 **102.81s**（拆解总长 103s） |
| 2 | **103s 成片音轨只有 4.79s / 2 kbps**，后半段完全无声，字幕时间轴却是对的 | `export_final` 台词轨 `adelay=开始时间, atrim=0:remain`：先延迟再"从 0 截 remain 秒"，截掉的正好是延迟后的台词本身 | 改 `atrim=0:{start+adur}` + `asetpts` 复位；`amix` 后再 `atrim=0:total` 掐到成片总长 | 音轨 **101.53s / 60 kbps**；ASR 复核 19 行覆盖 07s→100s |

另记两次环境故障（非代码）：批量末尾 ComfyUI 自行退出，s22–s25 报 `All connection attempts failed` → 重启后 `batch-videos` 幂等补齐；s23 卡在采样 4/4 超 40 分钟且 `/interrupt` 无效（8G 卡解码换页卡死）→ 结束进程树重启、单镜补跑。**这类推理中卡死只能重启进程。**

报告：`docs/smoke_p19_guoman.md` 第 4.1 节；成片抽帧联系表 `docs/screenshots/p19_video_frames_sheet.png`（25 格，标实际/目标时长）。

---

## 本轮（#327，2026-12-20）换风格锁冒烟：国漫（2D 族）漂成 3D 的五处修复

前两轮跑的是写实摄影（P18 `cinematic_film`）与 3D 族（P17）。这轮换到 **2D 族的 `guoman`（国漫新番）**，因为它的风格锁自带 `semi-realistic cel shading`，正好卡在 2D↔3D 边界上。新建 P19（仙侠、16:9、25 镜）全链路实测，修掉 5 条：

| # | 问题 | 做法 | 实测 |
|---|---|---|---|
| 1 | **2D 族双人合成镜漂成 3D**：单人镜是赛璐璐国漫，同场合成帧却是 3D 半写实；质检判「要 2D 动画，画面是 3D」 | 新增 `_fam_anchor(preset)`：2D 族给「句尾族锚（`single flat cel-shaded 2D animation frame, clean ink lineart…`）+ 反族负向（`3d render, cgi, octane render, unreal engine, pixar style…`）」，3D 族反向给；**合成路径与单镜路径都接**（动漫族的 `_ANTI_NEG_BY_FAM` 当初为防塑料感故意不含 3d 词，等于 3D 无人拦） | 修前 25 镜 **11 镜**被判 2D/3D 不符；修后 **0 镜**，整批 9 pass/16 fail → **17 pass/8 fail**（剩余全是内容级） |
| 2 | **「暴雨夜外景」被写成「洞窟+火把」**：`_merge_tail` 只判"前现代+夜"就无条件写 `dark enclosed ancient interior … no daylight` | 内外景分档：室内走火把油灯原句；室外走「暴雨夜 + 火把/油灯唯一光源 + 湿石反光 + 雨丝，no electric light / no modern buildings」 | s2 合成帧：修前洞内无雨 → 修后雨丝+悬崖井台+火把油灯 |
| 2b | 上一条首版用子串判室内，被镜头卡自身的英文骗了：`headroom` 命中 `room`、`temples` 命中 `temple`，`int_ext=外` 仍走室内 | 改成 **`int_ext` 含"内/外"时作权威**，为空才退回关键词，且用 `\b` 词边界 | s21 悬崖井边不再变砖墙洞窟 |
| 3 | **跨表 id 撞号**：`scene 9` 与 `prop 9` 同号，道具的 `asset` 任务被去重逻辑判成场景任务的重复，直接 `cancelled`（0 秒、无产物） | `queue._target_key()` 并入 `entity_type / role` | 单资产 `POST /api/regenerate` 正常落 `p19_prop9_main_*.png` |
| 4 | 拆解四类机械错误：主体越界、同拍重复、`定帧`（i2v 会真冻住）、自己的特效掐自己 | 新增 `services/shot_consistency.py` 三闸门（`fix_offcast_subjects / dedupe_shots / de_freeze / fix_self_vfx`）串在道具收口之后；道具侧补别名合并、body-vfx 不当道具、手持单次出现即晋升 | 首轮 32 镜 → 25 镜；主体越界修 2 处、去重 5 镜、定帧 0、自噬 0 |
| 5 | ComfyUI 单任务卡死 30+ 分钟，后续全部积压（`/interrupt` 与删队列均无效） | 确认 8188 只有一套 ComfyUI → 结束进程树 → 原命令行重启；启动日志显示 `3.78GB free / 8.00GB total`（启动前已被其它程序占约 4.2GB），8G 卡上 3 参考合成极易换页 | 重启后在跑的那批 6 镜判失败（环境原因），已重跑补齐 |

报告：`docs/smoke_p19_guoman.md`；首帧联系表 `docs/screenshots/p19_firstframes_sheet.png`（25 格，绿 pass / 橙 fail）；修前修后 `docs/screenshots/p19_s2_merge_before_after.png`。

> 本轮未解决（照实记）：少将造型"现代军装感"（角色服装需年代档）、令牌没进资产库、8 镜内容级 fail（碎玉没入画/多出铁链/长剑比例/服色偏差/空镜里出现 2 人）。

---

## 本轮（#326，2026-12-20）QC 内容判据接年龄表 + GPU 任务串行锁

P18 收尾留下的两条尾巴，这轮都从根上改掉：

| # | 问题 | 做法 | 实测 |
|---|---|---|---|
| 1 | QC 把"措辞/年龄的取证偏差"当画面错误：卡写「陈九斤拽住小满」，VL 复述「成年男性拉住成年女性」，裸文本 2-gram 零重合 → 连判 4 轮 fail、白烧 20 分钟 | 新增角色年龄表（`_cast_age_table`：名字→年龄/性别/未成年，存进 `evidence.cast_age`）；动作描述先归一（角色名/30 余种人称 →「人」，17 组近义动词 → 同一动作词）再比；归一后仍零重合但同动作组 → 过；表里是儿童而画面描述全用成年称谓 → 记取证偏差，不判内容无关 | S1 重检 `pass / 100`，理由「近义改写成同一动作（抓）」；真无关的内容仍 fail（「举刀劈颈骨」vs「女孩数铜钱」） |
| 2 | 手工逐镜并发 5 条视频，3 条被判 `interrupted`：同一张 8G 卡上两条 i2v 撞车（`heavy` 由调用方传，新派发点忘传就并行上卡） | 队列层集中判定 37 类 GPU 任务并**只升不降**（传 `heavy=False` 也强制持锁）；同一镜头同类任务重复派发自动合并为一条；适配器再加进程级闸门（`run()` 拆成外壳 + `_run_locked()`），保证进程内同时只有一个 ComfyUI prompt 在飞 | 4 任务并发自测 `max 并发=1`、重复条 `cancelled`；HTTP 真跑两条质检：`#1958 running` / `#1959 pending「排队中：前面还有 1 条在等 GPU」`，前者完成后后者才转 running |

队列快照现在直接在 `GET /api/settings.effective.queue` 里（`gpu.holder / queued_count / busy` 与 `comfy_gate`），
配置面板「任务队列」页会显示"显卡被 #1958 占着 / 排队 2 条"。

> 已知边界：串行锁是**进程内**的（单 uvicorn worker 前提）。多 worker 部署要换跨进程锁。

---

## 本轮（#324，2026-12-19）逐秒叙事 / 施法编排 / 动作分层 / 运动模糊 / 自发光分层

新模块 `backend/app/services/shot_language.py`，两条链路在视频提示词组装处调用：

| 要求 | 做法 |
|---|---|
| 按秒拆解 | `second_timeline()` 每秒一条 `[0s-1s] …`，长拍按分句铺开，拍数多于秒数时合并拍；静势拍补"只呼吸/布料在动"，动作拍补"继续推进" |
| 施法具体动作 | `concretize_beats()` 把"他施法"拆成掐诀（剑诀+拇指压小指）→ 翻掌（腕外翻、掌心朝目标）→ 推掌（胸口到肩高、重心上前脚、肩随掌转），一秒一步 |
| 动作别只有一层 | 有人物镜固定追加次级动作：袖/袍摆滞半拍、碎发迟落、灯穗与垂布被同一次动作带起，且要求与主动作同秒可见 |
| Motion Blur | 180° 快门观感，拖影只跟手/袖/粒子，脸与静止背景保持锐利；有快速动作或粒子才加（防整屏拖花） |
| Massive 自发光 | 白热核心 → 琥珀中层 → 边缘雾化弥散三段写死，bloom 收在光源内，不许糊到皮肤与布纹；画面里有发光体才加 |

实测 P17 ep3：18 镜逐秒 4–5 段；次级动作 13 镜、运动模糊 4 镜、自发光 18 镜（门控生效）；
提示词 2078 → 2347–3199 字符。规则与踩坑（首版合并拍写成合并秒导致死循环，faulthandler 定位）
写在 `docs/shot_language_324.md`。

---

## 本轮（#323，2026-12-19）导演执法层：运镜弧线 / 手性 / 落地 / 转场 / 光影

用户逐镜验收 P17 ep3 的 18 镜，指出九类"不像导演拍的"问题。新增 `backend/app/services/director_pass.py`
做统一执法，拆解与 rebuild 两条链路都在**翻译之前**跑一次，18 镜一起改，不靠逐镜手调。

| 现象（用户原话） | 根因 | 修法 |
|---|---|---|
| 分镜 3/6 手的左右正反反了，大拇指位置不对 | `_part_shot_vars` 把"双手握纱灯"压成 `a single clenched fist`，且无任何手性约束 | 双手分支 + `_hand_seg()` 写死手背朝镜头、左右手各在哪一侧、拇指朝哪条边、五指、腕部裁切 |
| 分镜 1 人物原地踏步 | 首帧人物站定，但 beats 是"人群提灯穿行"，且 i2v 无落地约束；姿态还留着 `one walking` | `_attach_ground`：站定→双脚落地不移位；行走→每跨步真走过地面；`_posture_by_name()` 逐人按动作句改体位 |
| 人物角色没锁住 | 含人物的提示词里混着 `unoccupied interior space / empty set / environment concept art` | `strip_empty_set()` 只对含人物的镜头剥离；无人镜改剥人脸词（`strip_human_tokens`） |
| 分镜之间像独立存在、没连贯性 | 转场清一色 `hard_cut`，卡片上也看不到前后镜关系 | `_fill_transitions()` 按"人→物 / 同时空 / 景别跳级"分派 insert_cut / match_cut；分镜卡新增**承接条** |
| 分镜 11 从人直接切到手，运镜逻辑不对 | 人→物特写硬切且无桥接句 | 强制 `insert_cut`（`the subject's eyes drop to the detail…` / 起幅已在细节上、不运镜） |
| 分镜 13/16 拉近人脸又弹回正常 | `framing_end` 被硬编码"近景"，特写推镜写成 `from close-up to medium close-up` | 推必须更紧、拉必须更宽；**特写起手的推只做原地微推、不写落幅** |
| 光影没控制好 | 同一段夜戏三套光，"掌心暖白主光"铺满整条街 | `_unify_light()` 同 tod 一条基线，局部光只在近景/特写且光源真出现在动作里才作加重 |
| 要"导演思维 Skill" | — | `docs/director_rules_323.md`：14 条可执行规则 + 5 条网络来源，与 `golden_structure` / `_enforce_axis` / `_enforce_light` / `continuity` 的分层关系表 |
| 分镜拆分排版与前后关联 | 分镜卡只有本镜信息 | 卡片头下加承接条：上一镜景别·主体 → 本镜转场 → 下一镜转场 → 下一镜，配 `TRANS_LABEL` 中英对照 |

顺带修掉一处静默 bug：`reassemble_episode_prompts` 重建镜头字典时没带 `camera_move / framing_start /
framing_end / shot_size`，于是 rebuild 出的视频提示词里 `camera:` 整段消失（"写了推、视频里没有运镜"），
执法层也拿不到景别、所有跳级判断都退化成 0。补齐后 18 镜里 11 镜恢复运镜段。

> 验收：`backend/tools/_test_director.py` 离线跑 18 镜（camera_from_action 3 / end_cleared 5 / push_hold 6 /
> motive_fixed 3 / ground 5 / trans_insert 2 / trans_match 3 / light_reset 13 / light_accent 1）；
> rebuild 三轮后库内运镜表 S1 固定、S2/S5/S6/S9/S13 推、S4/S8 拉、S15/S18 升降、S17 横摇，`framing_end` 全清为 hold；
> s6 提示词含手性四句，s11/s16 无人像词，s1 首帧 `both standing` + 视频 `feet planted`。
> **尚未重出这 6 镜的画面**（GPU 单镜约 13 分钟），代码与提示词侧已就绪。

---

## 本轮（#409，2026-12-30）景别一致性收口：宽景不许带近景约束、举械不许出画、物件镜不许拉成人像

P45 ep1 重出 16 张 `qc=fail` 首帧前，先把"提示词自相矛盾"这一类根因修掉——它们不改代码
就永远重出成同一个错。四处都在**两条组装路径**（拆解 `_assemble…` 与重组装
`reassemble_episode_prompts`）上同时接，缺一处就白改。

| 缺陷 | 现场 | 修法 |
|---|---|---|
| 宽景被近景约束拉近 | s20 卡是「全景 establish，人不足画高 1/3」，提示词里同时有 `the figure is small…` 和 `clear readable facial features / catchlight in eyes`，出图被判近景；s21 同因占画高 45–51% | `director_pass.fit_framing()` **双向收口**：全景/远景摘掉这三条面部级要求，换成 `the face stays small in the frame… performance carried by body posture` |
| 双人占满画幅落在全景 | 双人站位模板自带 `the two figures fill the frame`（本是近景用语） | 同上函数里改成 `the two figures read at true size inside a wide frame` |
| 举械被裁出画 | s4「举起断剑过头顶」只有"头肩必入画"，模型贴近上半身 → 剑没了（QC 判"缺断剑"），s12/s16 同因 | 新增 `director_pass.lift_guard()`：中景/近景 + 动作含举/挥/抡/劈 + 提示词里有兵器 → 头肩句升级成"上半身 + 兵器都入画"，并补 `tall vertical framing … blade never cropped` |
| 物件特写被拉成人像中景 | s13 特写 insert「剑尖刺入水柱」，后半整段塞着水鬼外观 → 出图中景 | 新增 `director_pass.object_focus_guard()`（特写 + insert/reveal + 有道具 → "物体是唯一清晰主体、身体部件只在边缘"）；同镜把镜头卡的 `characters` 撤成 `[]`、动作只写剑尖与水花（**拍法问题按拍法改**） |

另外两处一眼可见的语汇污染（都不是本轮引入的，但都在 ep1 提示词里）：

- `prompt_optimizer` 接地镜尾巴里的 `wherever shelves, counters or wall posters are visible
  … the shelving towers over the figure` 是便利店语汇，古装海崖镜里等于要求画一排货架 +
  海报墙（s21 `content=false`）。换成"矮墙/巨石/树干"的场景无关锚，旧串进迁移表
  （新增 `GROUNDED_TAIL_V3_LEGACY`，`migrate_grounded_tail` 逐个验过）。
- `_frame_fill_clause()` 非零售场景原来还带负向 `no shop shelves, no product displays,
  no store counter`——负向词同样是"货架"的强先验，改成 `no indoor furnishings visible`；
  物件特写的场景槽 `nothing of the room appears on the glass`（屏幕镜语汇）改成
  `_OBJ_SCENE_EN = the set falls away into darkness behind the object`。

工程侧：`POST /api/shots/{sid}/frame` 补 `multi_compose` 开关（多人镜"先出单人再合成"
会把全景拼成近景）；新增 `backend/scripts/regenerate_frames.py`（按 idx 逐张重出、
等每张跑完再下一张、`--param k=v` 透传、`--fail-only` 只挑判失败的镜）；
`probe_prompt_flags.py` 修掉两条假判据（全景认 `wide establishing shot` 不连续写法；
道具按中文名→英文词表映射，不再整集误报"道具没点名"）。

> 实测（本机 4070 8G，face_lock 0.65 全开）：s4 203s → `qc=pass 94 分`（原"缺断剑"）；
> s13 123s → `pass 100`（原"特写→中景"）；s20 244s → `pass 82`（原"全景→近景 + 巨型手"）；
> s21 仍是 `content=false`，根因是**一张卡里写了两人的连续动作**（合成单帧画不出），
> 已把该镜动作收成单拍后重出。

---

## 实测数据（RTX 4070 Laptop 8GB）

| 任务 | 档位 | 实测 |
|---|---|---|
| 单镜首帧（单人） | qwen_image | 约 1–2 分钟 |
| 单镜首帧（多人合成 4 参考） | qwen_image | 约 10–15 分钟 |
| 视频（5s 上下） | H3 Turbo 20G | 热态 2–4 分钟/条；冷态换页时实测 **13 分钟/条**（P17 s1–s4） |
| 视频（5s 上下） | WAN2.1 480P | 约 108 秒/条 |
| 视频（短镜） | LTX-2.3 768 | 约 2 分钟/条 |
| 资产设计图 | Qwen / SDXL | 20–60 秒/张（含拼版） |
| 质检 | qwen3-vl:2b | 30–70 秒/镜 |
| 放大 | ESRGAN 4x | 秒级 |

显存红线：H3 长边 960 是这张卡的稳态上限，1344 会让 32B 文本编码器与主模型反复换页（实测卡在采样 2/4 达 70 分钟）。

---

## 目录结构

```
drama-studio/
├─ backend/
│  ├─ app/
│  │  ├─ api.py                # 234 条路由
│  │  ├─ services/             # 86 个业务模块（拆解/出图/出片/QC/成片/剪辑/雷达…）
│  │  ├─ style_presets.py      # 40 种风格预设 + 风格锁 + 方言
│  │  ├─ style_vocab.py        # 双层正交词库
│  │  ├─ beauty.py             # 颜值层（glow / fresh / raw）
│  │  └─ adapters/             # ComfyUI / Ollama / ffmpeg 适配
│  └─ data/                    # sqlite、settings.yaml、projects/<id>/ 产物
├─ frontend/                   # React + Vite（App.jsx / EditPage.jsx / index.css）
├─ docs/                       # 技术文档与全界面截图（docs/screenshots/）
├─ scripts/                    # 自启 vbs、迁移脚本
├─ watchdog.ps1                # 后端看门狗
├─ start.ps1 / stop.bat        # 一键起停
└─ models/                     # 本地权重（不进 git）
```

---

## 文档索引（选读）

| 文档 | 内容 |
|---|---|
| `docs/smoke_p16_cinematic.md` | 写实电影风冒烟全记录 |
| `docs/real_world_scale_anchors.md` | 实物比例锚库设计与来源 |
| `docs/dimensions_com_elements.csv` | dimensions.com 抓取的 243 件实物尺寸明细（含是否进锚） |
| `docs/dimensions_com_vs_library.csv` | 同类型"实测 vs 出厂"对账（Δ% + 偏离标记） |
| `docs/overall_max_audit.csv` | 995 条物品的"最大外形"口径审计（逐条 src 规格 vs 库值） |
| `docs/character_sheet_turn21_316.md` | 角色资产改 21:9 三视图+胸像 |
| `docs/design_board_ratio_317.md` | 场景/道具板比例校准 |
| `docs/radar_self_compare_314.md` | 雷达"先跟本程序比"的判据 |
| `docs/cpu_cutout_asr_318.md` | CPU 抠图通道 / 音轨→SRT 对齐 |
| `docs/face_restore_313.md` | GFPGAN 接入 |
| `docs/wan5b_camera_profile_313.md` | Wan 5B 相机档与 48ch VAE |
| `docs/kitten_tts_313.md` | kitten 多语 TTS 替换中文档 |
| `docs/shot_language_324.md` | 逐秒叙事 / 施法编排 / 动作分层 / 运动模糊 / 自发光分层 |
| `docs/director_rules_323.md` | 导演执法 14 条规则 + 5 条网络来源 + 分层关系表 |
| `docs/queue_concurrency_cfg_320.md` | 轻量通道并发与后台配置 |
| `docs/healthcheck_318.md` | 全程序自查清单 |
| `docs/h3_model_pack.md` | MiniMax-H3 模型包：补了哪 7 个文件、五个开关/档位、8G 实测数据与未验证项 |
| `CHANGELOG.md` | 逐条变更流水（体量大，按需检索） |

---

## 已知边界（照实写）

- Ollama 在本机走 CPU（`server.ollama_num_gpu: "0"`）：4B 模型单次拆解 40–90 秒，拆 18 镜要 8–12 分钟，属正常。
- 多人合成镜最慢，一个镜头可能吃 15 分钟；批量任务里它就是瓶颈。
- 2b 视觉模型的 QC 有盲区：远景小物、纸面小字、"像不像同一个人"这三类会误判，已用软判/人工复核兜住，但不可能全对。
- 风格锁在 init=场景图的高 denoise 出图里仍可能漂移（本轮补强了负面与正向双保险，长prompt 被裁时优先保风格头）。
- 任务待办里的"前面还有 N 条"是创建时快照，不随后续执行刷新（措辞问题，不影响排队）。
- H3 长采样在 8GB 上仍可能崩（20G 底模换页），长镜建议落 960 或改 WAN/LTX 档。
- `minimax_h3_sol_vae_*` 在 8G 上**不解码提速**（int8 与原 fp16 持平、fp16 慢 2.5×），默认 `off`；16G 以上可试 `auto`。
- `models.h3_upscale`（latent 域放大）在 8G 上**不实用**（同镜跑到 50 分钟才过 3/4 步，未放大只要 437 s），默认 `0`。
- `vid_h3_pika6` / `vid_h3_pika6_r2va`（Pika Flex 6 步蒸馏）**已判废**：544×960 竖屏出糊块，需官方 1344×768 满分辨率（#383）。
- `vid_h3_ref2va` / `vid_h3_r2v` 已整镜实跑（937.9 s / 954.8 s）；`vid_h3_w6a8` 已实测能跑不更快。
- `vid_h3_ref2va_w6a8` 出 8×8 块噪，已禁用（#380）。
- 研究雷达只给建议，不会自己改代码；"采用"只是记账。

---

## 许可

MIT，见 `LICENSE`。
