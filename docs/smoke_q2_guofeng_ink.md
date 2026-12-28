# Q2 冒烟报告 · 水墨国风（种田致富，3 集）

- 项目：`冒烟Q2-水墨国风-种田`（id=43，9:16，`style_preset=guofeng_ink`，`genre=zhongtian`）
- 驱动脚本：`backend/tools/smoke_newstyle.py`（`--stage text|assets|produce`）
- 日志：`backend/data/smoke_q2.json`、`backend/data/_smoke_newstyle_out.log`
- 本机：8G 显存；本地 LLM 走 Ollama（`gemma4:e4b` 写文/拆解、`qwen3-vl:2b` 质检）、出图走 ComfyUI（`img_qwen_image`）

## 为什么用 `guofeng_ink` 而不是 `paper_cut`

原本选的是剪纸拼贴（`paper_cut`，题材同是本剧），建了项目 42，大纲/剧本都跑完了才发现
`paper_cut` 在 `style_presets.STYLE_HIDDEN` 里，注释写得很直白：「纸张/笔触肌理每镜重画，
角色接戏对不上，暂不适用」。拿一个**按设计就不适合连拍叙事**的风格做冒烟，暴露出来的是
已知的设计取舍，不是新缺陷 —— 于是作废 42、改用同题材不同画法的 `guofeng_ink`（水墨国风，
`family=paint`，不在隐藏名单里）。

> 观察项（未判为 bug）：`POST /projects` 传 `STYLE_HIDDEN` 里的风格**会成功建项目**，没有任何告警。
> 前端下拉不显示，但 API 不拦，容易出现"UI 里选不到、脚本里建得出来"的两套口径。

## 一、三集文字三段（大纲 / 剧本 / 拆解）

| 阶段 | ep1《学校的命运剪纸》 | ep2《秤砣的裂痕》 | ep3《「百子图」的代价》 |
| --- | --- | --- | --- |
| 本集剧本 | 1298 字 / 84 s | 1296 字 / 88 s | 1298 字 / 90 s |
| 场次 | 4 场（小学门口 ×2、剪纸作坊 ×2） | **1 场**（村边小路，25 镜全塞一场） | 5 场（病榻 / 祈愿 / 百子图 / 贩子的阴影 / 抉择） |
| 结构化拆解 | 25 镜（23 内容 + 片头/片尾卡）/ 1714 s | 25 镜（23 内容 + 卡）/ 1279 s | 27 镜（25 内容 + 卡）/ 2305 s |
| 镜头时长合计 | 90 s | 90 s | 92 s |

大纲一次成型（3 集，48 s）。三集的叙事结构是清楚的三段式：**拆校 → 压价 → 替命**，每集一个"剪纸应验"的因果，
第三集把规矩说破（剪得出因果，替不了人的命），可以接着往下写。

一处结构性观察（未判 bug）：ep2 的剧本只写了 1 场，于是 25 个镜头全在「村边小路」。
不是拆解把场次合并了，是剧本本身只有一场 —— 单场整集在成片里会变成"同一机位反复切"，
本集靠景别/角度变化撑住了，但这是**剧本层的分场粒度**问题，不是拆解层。

修复后的 ep3 拆解（这是本轮第一份**全程跑在修复后代码上**的拆解）确认了三件事：

- 候选干净：`禾禾 / 老木匠 / 贩子`，没有集体名词，也没有代词；
- 同名归并生效：`破纸人→纸人`、`《百子图》→百子图`、`纸片→泛黄纸片`（`prop_notes.merged_props / prop_alias`）；
- 空道具镜不再带"道具尺寸锚"（`s9` 类残句未复现）。

跨集资产复用也验证了 `#359` 的别名归并：ep2 的候选 `何阿婆 / 贩子` 被并到 ep1 已建的
`阿婆 / 镇上贩子`（返回 `aliases: ["贩子→镇上贩子","何阿婆→阿婆"]`），只新建了 `老木匠`。
没有这一步，同一个阿婆会拿到两张不同的脸。

## 二、本轮发现并修复的缺陷（#402–#405，已 py_compile + 重启生效）

### #402 外观锚回填了，但首帧提示词是拆解那一刻的"快照"

现场（ep1 s9，中景，禾禾 + 阿婆对谈）：

```
girl, simple cotton tunic-style top, warm skin, long,     ← 头发只留 "long,"，鞋/年龄整段丢了
elderly woman, loose hemp top-simple dark trousers-worn cloth, short,
```

s12 更直接：`He He takes a cut paper window decoration from his bosom` —— 禾禾是 14 岁女孩，被写成 `his`。

根因链：本集拆解没有产出角色设定（`candidates.characters` 的 description 全是"剧本新角色（拆解自动发现，
需补全槽位）"、slots 全 `null`），`backfill_char_looks()` 用空槽位拼出残段；而 `shot.image_prompt`
是拆解时拼死的字符串，`generate_shot_frame` 读的就是它 —— 回填只写 `char_looks_json`，不重算提示词，
**回填等于白做**。P31 报告里把这件事记成"回填后手动再点一次重建提示词"，本轮判定为真缺陷。

修法（`shot_service.py`）：新增 `refresh_prompts_after_looks(db, episode_id)`，取项目的
`style_preset/lifelike/lifelike_full` 调 `script_service.reassemble_episode_prompts()`；`generate_shot_frame`
里回填成功后立刻重算并 `db.expire_all()` 重新取 shot。任何异常只打印，不阻断出图。

### #403 「剪纸」「剪好的窗花」被按"带字纸"处理

`_TEXT_PAPER_WORDS` 末尾有个兜底字 `"纸"`（注释：「名字里带纸就按带字纸处理」），于是
本剧的核心道具「剪纸」命中了它，描述变成"纸质文本道具……text_content 槽位给出 3-5 行可读文字"。
后果是给一朵窗花写满伪汉字 —— 正好撞上既有的"纸类道具正反面"口径（有字的正面才出特写）。

修法（`script_service.py`）：新增 `_NOT_TEXT_PAPER_WORDS`（剪纸/窗花/纸人/纸马/纸钱/纸扎/纸灯/
纸伞/纸花/折纸/纸鹤/纸船/纸飞机/纸片人/纸雕/纸牌/纸风车 + paper cut/origami/paper lantern 等），
在 `_is_text_paper_prop()` 里**最先**判排除，命中即返回 False。带字纸照旧认（名单/车票/合同/报纸）。

验证：

| 道具名 | 判据结果 |
| --- | --- |
| 剪纸 / 剪好的窗花 / 纸人 / 折纸鹤 / paper cut rabbit | 普通道具 |
| 名单 / 车票 / 合同书 / 报纸 / 信纸 / 病历纸 | 带字纸 |

### #404 集体名词「工作组」进了角色候选

ep1 的候选角色是：禾禾 / 工作组领导 / **工作组** / 阿婆 / 镇上贩子。前面几镜写的是
「禾禾的目光扫视着周围的工作组」，`_promote_unknown` 就把它当新角色报上来 —— 点「确认候选」
会凭空建一个叫「工作组」的角色资产（一张立绘 + 一组 IPA 参考图），而镜头要的只是"几名穿工装的成员"。
与 #397「代词进候选」同族。

修法：`script_service` 新增 `_GROUP_NOUN_NAMES`（工作组/工作队/村民/群众/学生们/衙役/族人…），
候选剔除并记入 `prop_notes.group_candidates_dropped`；`shot_service.CHAR_ROLE_LABELS`
同步补齐这批词，让 preflight 把它当"职能占位词"警告而不是缺角色阻断。**镜头侧名单保留**
（群像站位仍然要它），只断掉"变成角色资产"这条路。

### #405 空道具镜仍注入"道具尺寸锚"残句

s9 的 `props=[]`，提示词里却有：

```
The key object keeps its true real-world size in the scene, measured against the architecture
around it and the person standing beside it, occupying only a small part of the frame
```

没有道具名，模型只能自己发明一件东西摆在两人之间。根因：模板在无道具时也吐了
`key object centered, sharp detail`，`_prop_scale_guard` 又把它替换成这句"尺度锚"。

修法：`_prop_scale_guard(prompt, framing, n_cast, n_props=-1)` 增加 `n_props`；为 0 时把
`key object centered…` 与替换后的尺度锚整段删掉（并压掉留下的 `, ,` 双逗号），两条组装路径
（拆解组装 / 重组装）都传入本镜道具数。

### 顺带：旧结果修补工具

口径类修复落地时，已经拆完的集数不会自动变干净，而重拆一集要 20–28 分钟。新增
`backend/tools/patch_breakdown_candidates.py`：直接把 `tasks.result_json` 里的旧候选按新口径改干净
（剔代词/集体名词、把纸艺造型物的"带字纸"半句删掉并关掉 `looks_textual`），`--dry-run` 可先看。

本轮实跑（项目 43）：

```
ep2(task 27): dropped_characters=["工作组"], text_paper_unflagged=["剪纸"], applied=true
ep3(task 29): 本来就没有要修的候选
ep4: 没有 done 状态的拆解任务
```

## 三、本轮发现但**未修**的问题（留档）

### #406 人物代词性别与角色不符

s9（禾禾 + 阿婆，两人都是女性）：`He He leans towards HeA Po and opens his mouth to speak`。
s12（禾禾单独）：`...takes ... from his bosom`。

来源不是中译英（`_zh_to_en` 只处理中文句），而是拆解 LLM 直接用英文写 `subject_action`，
默认拿 `his/him`。合成图路径有 `_restage_action()` 会把名字换成 `the woman on the left`
（那里能拿到 `genders` 表），**拆解组装路径没有这一步**，所以拼音名 + 默认男性代词原样进了首帧提示词。

建议修法（下一轮）：拆解组装时也做一次"名字 → 角色描述"替换，代词按角色性别表纠正；
名字里含 `He`（禾禾 → `He He`）时不能做无脑 ` He `→` She ` 替换，必须先换名再改代词。

### #407 角色名被拆解模型自行拼音化

`何阿婆 → HeA Po`、`禾禾 → He He`。英文提示词里这些拼音对模型没有语义，等于丢掉了"这是位七十岁老人"这层信息
（年龄还由外观锚补，但名字本身是噪声）。与 #406 同一处修：统一换成 `the elderly woman on the left` 这类说法。

### #408 空镜特写模板残留玻璃物模板的词

s14（剪纸特写，`props=[剪纸]`）：`nothing of the room appears on the glass` —— "glass" 是玻璃器皿模板的词，
落在纸艺道具上不通。属模板串味，影响很小（模型基本忽略），留档待清。

### #409 「剪纸」与「剪好的窗花」是同一物的两种叫法，被拆成两个道具

`s14` 用「剪纸」、`s12` 用「剪好的窗花」，于是候选里两条、各自一张道具卡。**是否合并需要拍板**：
合成一条会失去"未剪的纸 vs 已剪好的窗花"的阶段区分，保留两条则两张锚图必须长得像同一门手艺。
本轮先保留两条，出图后按"第一眼像不像"再定。

### #410 外观"短串"按字符数截断，会把属性切断留下尾巴

修完 #402 之后，s9 的提示词里仍然是 `girl, simple cotton tunic-style top, warm skin, long,` 这种写法。
查过 `char_looks_json`：库里的完整外观是对的（`girl, 14, student, average height, slender build,
youthful appearance, long, dark brown, simple braid, simple cotton tunic-style top, dark indigo trousers,
woven straw sandals, faint curiosity`），问题在**提示词里那份短串**：`_char_short()` 按
`_char_budget(人数)` 的字符数硬切，切在 `long,` 之后，于是留下一个"有逗号没内容"的尾巴。
影响是模型会把 `long` 当成描述词（而不是"长发 + 深棕"），人物发型偏随机。

建议修法：短串按**逗号边界**截断（切到最后一个完整属性），宁可少一个属性，不要留半个。
本轮没改：它不影响出图能不能跑，且要改的是所有走短串的通道（首帧/视频/合成），留到下一轮统一。

### #411 外观锚的属性分隔符是 `-` 而不是 `,`

`elderly woman, short, frail, short, gray, tied back, loose hemp top-simple dark trousers-worn cloth shoes, ...`
—— `loose hemp top` / `simple dark trousers` / `worn cloth shoes` 之间用 `-` 连成了"一个词"。
模型还能读懂，但这是 `bible_looks()` 拼槽位时的分隔符选择问题，和 #410 一起改更省事。

## 四、代码改动清单

| 文件 | 改动 | 状态 |
| --- | --- | --- |
| `backend/app/services/shot_service.py` | `refresh_prompts_after_looks()`（#402）；`CHAR_ROLE_LABELS` 补集体名词（#404） | py_compile 通过、已重启生效 |
| `backend/app/services/script_service.py` | `_NOT_TEXT_PAPER_WORDS` + `_is_text_paper_prop` 前置排除（#403）；`_GROUP_NOUN_NAMES` + 候选剔除（#404）；`_prop_scale_guard(..., n_props)`（#405） | 同上 |
| `backend/tools/patch_breakdown_candidates.py` | 旧拆解结果的候选口径修补工具（新增） | 已实跑，项目 43 ep1/ep2 已修 |
| `backend/tools/smoke_newstyle.py` | 三集冒烟驱动（新增） | 已跑 text 段 |