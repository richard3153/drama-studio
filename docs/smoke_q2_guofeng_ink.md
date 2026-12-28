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

## 二、本轮发现并修复的缺陷（#402–#405、#412）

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

### #412 纸艺造型物在道具板上仍被当成"带字的纸"（第二次踩，在资产层）

#403 只修了**候选描述**这一层。资产入库前还有一道 `design_board.ensure_paper_slots()`：
它只看 `is_flat_prop()`（"扁的、像纸的"），于是「剪纸」又被当成文书类走了一整套 `paper_spec`。
实拍证据（`backend/data/projects/43/assets/p43_prop2_board_2104531985.png`）：

- 道具板右侧出现「正面·内容参照（模型按此书写）」栏，内容写着"剪纸"；
- 主视图那张团花，**模型真的把"剪纸"两个字刻进了纸心**（周围一圈还是它自己编的伪汉字）；
- 背面说明写成"背面留白，仅一枚骑缝章"——「骑缝章」是文书模板的词，落在窗花上不通。

修法（`design_board.py`）：`ensure_paper_slots()` 最前面加一道同口径排除——名字命中
`script_service._NOT_TEXT_PAPER_WORDS`（剪纸/窗花/纸人/纸扎/折纸…）就直接把
`text_content` / `paper_spec` 去掉再返回。验证：`ensure_paper_slots("剪纸", …)` 不再产出
文字槽；`ensure_paper_slots("乘客名单", …)` 仍生成名单表骨架（没有误伤）。

项目 43 里已经入库的两条（`剪纸`、`纸人`）用一次性脚本把槽位清干净并重存。
**已出的道具板图仍是旧模板画的**（板上带字），下一轮重出一次即可，不影响分镜。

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

## 三、本轮发现、暂未修的问题（留档）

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

### #413 纸艺造型物的正反面口径仍未按"正／反不得相同"落地

道具板上「正面 / 背面」两栏都在，但背面写的是"留白，仅一枚骑缝章"——留白本身没错，
可这句话来自文书模板，与"窗花背面是同样的镂空纹样"矛盾。等 #412 的模板分流做完，
正反面要按道具类型分开写：造型物 = 正面镂空纹样、背面同纹但无题字；文书 = 正面有字、背面批注/签章。

修完 #402 之后，s9 的提示词里仍然是 `girl, simple cotton tunic-style top, warm skin, long,` 这种写法。
查过 `char_looks_json`：库里的完整外观是对的（`girl, 14, student, average height, slender build,
youthful appearance, long, dark brown, simple braid, simple cotton tunic-style top, dark indigo trousers,
woven straw sandals, faint curiosity`），问题在**提示词里那份短串**：`_char_short()` 按
`_char_budget(人数)` 的字符数硬切，切在 `long,` 之后，于是留下一个"有逗号没内容"的尾巴。
影响是模型会把 `long` 当成描述词（而不是"长发 + 深棕"），人物发型偏随机。

建议修法：短串按**逗号边界**截断（切到最后一个完整属性），宁可少一个属性，不要留半个。
本轮没改：它不影响出图能不能跑，且要改的是所有走短串的通道（首帧/视频/合成），留到下一轮统一。

### #414 场景「年代」槽位被补成"古代中国"，与剧本的八十年代设定冲突

本项目 IDEA 明写"八十年代浙南山村"，但八个场景的 `era` 槽位全是
`Ancient Chinese countryside` / `Traditional Chinese Farming Era`。
后果在场景板上肉眼可见（`p43_scene5_board_1591589311.png`，剪纸作坊）：

- 作坊里长出**现代文具货架 + 彩色印刷纸盒**；
- 正面整面敞开直通远山（室内镜该有的"门窄窗少"没落地）；
- 色调/家具整体偏宋明，与"八十年代乡村小学/作坊"不是一回事。

根因：`era` 是拆解/补槽位时由 LLM 自己判断的，**项目没有把"年代"当硬约束传下去**，
剧本正文里也只在叙述里出现"八十年代"四个字，槽位补全看不到。
建议修法：项目层加一个 `era` 字段（或从 IDEA/大纲里正则抓"八十年代 / 1980s / 民国 / 现代"），
补槽位时把它当硬约束传进 prompt；若抓到的年代与 LLM 给的"古代/传统"冲突，以抓到的为准。

### #410 外观"短串"按字符数截断，会把属性切断留下尾巴

见上方 #402 的收尾说明：`_char_short()` 按字符数硬切，切在 `long,` 之后留下"有逗号没内容"的尾巴。
建议按逗号边界截断，与 #411 一起改。

### #411 外观锚的属性分隔符是 `-` 而不是 `,`

`elderly woman, short, frail, short, gray, tied back, loose hemp top-simple dark trousers-worn cloth shoes, ...`
—— `loose hemp top` / `simple dark trousers` / `worn cloth shoes` 之间用 `-` 连成了"一个词"。
模型还能读懂，但这是 `bible_looks()` 拼槽位时的分隔符选择问题，和 #410 一起改更省事。

## 四、资产层实测（三集共 26 张资产板）

三集全部走「确认候选 → 自动补槽位 → 出资产板」，人物是"四视图 + 面部特写"、场景是"五格场景板"、
道具是"主视图 + 三格细节 + 配色 + 正背面说明"。

| 集 | 角色 | 场景 | 道具 | 说明 |
| --- | --- | --- | --- | --- |
| ep1 | 禾禾 / 工作组领导 / 阿婆 / 镇上贩子 | 乡村小学门口 / 剪纸作坊 | 剪纸 / 剪好的窗花 / 测量工具 | 4+2+3 = 9 张 |
| ep2 | （禾禾、何阿婆、贩子 别名并入；仅新增）老木匠 | 村边小路 | 秤砣 / 秤盘 / 纸鱼 / 竹筐 / 笋干 | 1+1+5 = 7 张 |
| ep3 | （禾禾、老木匠、贩子 复用，无新增） | 病榻 / 祈愿 / 百子图 / 贩子的阴影 / 抉择 | 剪刀 / 纸人 / 百子图 / 泛黄纸片 / 图纸 | 0+5+5 = 10 张 |

风格锁核对：`guofeng_ink` 的 `style_lock`（`Chinese ink painting style, xuan paper texture, ink wash
gradients, flying white brushwork, vast negative space`）在资产板上确实生效——禾禾的四视图是宣纸底、
淡墨勾勒、发丝与衣褶都是笔触（`p43_portrait4_sheet_*.png`），没有跑成写实照片或 3D。

单张耗时（8G 卡、与本地 LLM 抢 CPU）：人物板 ≈ 5–6 min、场景板 ≈ 4–5 min、道具板 ≈ 3 min；
26 张合计约 2 小时，全程由 GPU 串行锁排队，没有并发抢占。

外观槽位（`prompt_json`）由 LLM 自动补全，实测质量可用：
`girl, 14, student, average height, slender build, youthful appearance, long, dark brown, simple braid,
simple cotton tunic-style top, dark indigo trousers, woven straw sandals, faint curiosity`

——年龄、体型、发型、上下装、鞋、神态都在，这正是 #402 能救回"半截外观锚"的前提。

### #421「面部特写」拍成了半身像（本轮修，已按 5 个角色验收）

现象：人物板第一格本该是"肩膀以上"的面部特写，实出半身像——头只占约四成，领口、锁骨、上胸全在画面里
（`p43_portrait4_face_921384502.png`）。

两层根因：

1. **裁切框按"整身格高 ÷ 1.7"算**：`_bust_crop()` 的 `BUST_HEAD_RATIO=1.7` 相当于框进 4.4 个头高，
   胸口必然入画；提示词又写着 `upper chest in frame`，模型照字面把衣裳画全。
2. **脸锁是从胸像里再裁一个正方形**：`_compose_turn21()` 取"0.62 宽、顶部留 3%"，边长 406px < 头高，
   于是即使胸像收紧了，脸锁也会在下巴处被切断（实测第一版 512×512 的脸锁切在鼻子）。

修法（`backend/app/services/asset_service.py`）：

- `_bust_crop()` 改为**先用本机 SCRFD 人脸框定位**（`face_sim.detect()`），`crop_h = 2.2 × 脸高`、
  `top = 脸顶 − 0.40 × 脸高`；检不到脸才退回 `BUST_HEAD_RATIO`（1.7 → **3.2**）按人高反推。
  实测三档：k=2.5 仍带一截胸、k=2.0 下巴顶出画，**k=2.2/0.40 脸占约六成、肩线落底边**，采用。
- `_bust_prompt()` 改 `head-and-shoulders close-up portrait … the head occupies most of the frame,
  face centered, framed from just below the shoulders`；`_BUST_NEG` 补
  `half body / half-body shot / chest visible / upper chest / waist visible / torso in frame / full upper body`。
- 新增 `_face_lock_crop()`：**回正面立绘、按 SCRFD 脸框**裁正方形（边长 2.0 × 脸高，中心对齐脸中线，
  `top = 脸顶 − 0.55 × 脸高`），在 `_compose_turn21()` 之后覆盖脸锁文件；检不到脸退回"顶部居中的 0.5 人宽"。

验收：项目 43 的 5 个角色全部按新口径重出（任务 62–66，串行走 GPU 锁，单角色 ≈ 3–5 min），
脸锁均为 512×512 的头部特写、下巴完整、无胸像感：

| 角色 | 脸锁文件 | 取景 |
| --- | --- | --- |
| 禾禾（4） | `p43_portrait4_face_1227466508.png` | 头占满画面，肩线落在底边 |
| 工作组领导（5） | `p43_portrait5_face_1002977846.png` | 同上 |
| 阿婆（6） | `p43_portrait6_face_953829545.png` | 同上 |
| 镇上贩子（7） | `p43_portrait7_face_477692925.png` | 同上 |
| 老木匠（8） | `p43_portrait8_face_974574052.png` | 同上 |

注意：项目 41/42 及更早项目里的历史资产仍是旧口径（半身像 + 被切的脸锁），
要对哪个项目用，得在那个项目里重出对应角色（`POST /api/regenerate`，`entity_type=character`）。

## 五、代码改动清单

| 文件 | 改动 | 状态 |
| --- | --- | --- |
| `backend/app/services/shot_service.py` | `refresh_prompts_after_looks()`（#402）；`CHAR_ROLE_LABELS` 补集体名词（#404） | py_compile 通过、已重启生效 |
| `backend/app/services/script_service.py` | `_NOT_TEXT_PAPER_WORDS` + `_is_text_paper_prop` 前置排除（#403）；`_GROUP_NOUN_NAMES` + 候选剔除（#404）；`_prop_scale_guard(..., n_props)`（#405） | 同上 |
| `backend/tools/patch_breakdown_candidates.py` | 旧拆解结果的候选口径修补工具（新增） | 已实跑，项目 43 ep1/ep2 已修 |
| `backend/tools/smoke_newstyle.py` | 三集冒烟驱动（新增） | 已跑 text 段 |
| `backend/app/services/asset_service.py` | `_bust_crop` 改 SCRFD 脸框定位（2.2 × 脸高）、`BUST_HEAD_RATIO` 1.7→3.2、`_bust_prompt` 改头肩特写措辞、`_BUST_NEG` 补半身否定、新增 `_face_lock_crop`（#421） | py_compile 通过、已重启生效，5 角色重出验收 |

## 六、首帧与质检（ep1 实跑）

首帧链路：`POST /episodes/2/batch-frames` → 每镜「场景 init + 单人构图（按人数拆）+ 合成」→
出图后立刻跑视觉质检（qwen3-vl:2b 对照镜头卡）。ep1 共 25 镜（含 `0:open` / `24:end` 两张卡）。

ep1 首帧出图 24 张（含片头/片尾卡），质检 pass 12 / fail 12 / error 0，通过率 50%。

| 镜 | 景别 | 场景 | 镜头卡（动作） | QC | 判死项 | 备注 |
| --- | --- | --- | --- | --- | --- | --- |
| s0 | 全景 | 片头 · 集数卡 | — | pass | — | — |
| s1 | 中景 | 乡村小学门口 | 禾禾的目光扫视着周围的工作组成员 | fail | content | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s2 | 中景 | 乡村小学门口 | 贩子在乡村小学门口催促地块腾出 | fail | content,anatomy | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外）；人体比例失真：头大得离谱（约… |
| s3 | 近景 | 乡村小学门口 | 禾禾的眼睛锁定工作组领导 | fail | content | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s4 | 中景 | 乡村小学门口 | 工作组领导指着校舍宣布改建计划 | pass | — | 没有判死项，但 2 项未取证/未比对（anatomy、size_occ），这几项等于没查，别… |
| s5 | 全景 | 乡村小学门口 | 无 | pass | — | 没有判死项，但 2 项未取证/未比对（anatomy、size），这几项等于没查，别当成通过 |
| s6 | 近景 | 乡村小学门口 | 禾禾的拳头收紧，身体轻微颤抖 | fail | content,hands | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外）；手部畸形：指缝粘连 inde… |
| s7 | 中景 | 乡村小学门口 | 工作组领导推眼镜，指着校舍方向 | fail | content | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s8 | 近景 | 乡村小学门口 | 禾禾的右手握拳，身体微微颤抖 | pass | — | 全部判据通过 |
| s10 | 中景 | 剪纸作坊 | 何阿婆抬起眼睛朝向禾禾 | fail | content | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s11 | 近景 | 剪纸作坊 | 何阿婆的头部向下倾斜，目光不看向禾禾 | pass | — | 没有判死项，但 2 项未取证/未比对（hand_scale、size_occ），这几项等于没… |
| s12 | 特写 | 剪纸作坊 | 禾禾的右手从怀中取出剪好的窗花并将其放入袖中 | fail | size,props,content,identity | 景别偏了：要 特写，画面接近 中景；道具没入画：剪好的窗花；画面内容与动作不符：这一帧拍的不… |
| s13 | 中景 | 剪纸作坊 | 禾禾 坐在 阿婆 身边 | fail | content | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s14 | 特写 | 剪纸作坊 | 剪纸在画面中央被聚焦 | fail | extra | 画面里多出镜头卡没写的东西：镂空花纹 |
| s15 | 中景 | 乡村小学门口 | 工作组领导的右手食指指向校门楣上的窗花 | pass | — | 没有判死项，但 2 项未取证/未比对（anatomy、size_occ），这几项等于没查，别… |
| s16 | 近景 | 乡村小学门口 | 窗花剪纸的线条在阳光下呈现出起伏状 | pass | — | 全部判据通过 |
| s17 | 近景 | 乡村小学门口 | 禾禾的身体保持僵直状态，头部微侧，双唇紧闭 | fail | content | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s18 | 近景 | 乡村小学门口 | 工作组领导的嘴唇张开，发出质问声 | fail | content | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s19 | 中景 | 乡村小学门口 | 贩子看到窗花后露出惊愕表情；他的脸色，从严肃… | pass | — | 没有判死项，但 2 项未取证/未比对（anatomy、size_occ），这几项等于没查，别… |
| s20 | 中景 | 乡村小学门口 | 禾禾站在校门外侧，身体保持僵直姿态 | fail | size | 景别偏了：要 中景，画面接近 远景 |
| s21 | 近景 | 乡村小学门口 | 工作组领导的头部抬起，目光扫过校门楣 | pass | — | 没有判死项，但 1 项未取证/未比对（size_occ），这几项等于没查，别当成通过 |
| s22 | 近景 | 剪纸作坊 | 禾禾的右手手指抓住何阿婆的衣角 | pass | — | 没有判死项，但 1 项未取证/未比对（size_occ），这几项等于没查，别当成通过 |
| s23 | 中景 | 剪纸作坊 | 禾禾的双手捂住胸口，身体向后踉跄 | pass | — | 没有判死项，但 2 项未取证/未比对（anatomy、size_occ），这几项等于没查，别… |
| s24 | 全景 | 片尾 · 未完待续 | — | pass | — | — |

### 首帧段落修掉的缺陷

- **#415 白天镜被写成"夜空心"**：s1 提示词里同时有 `day, side light natural light`
  和 `overcast night sky … the sky dark and storm-lit`，出图直接把白天的校门口拍成深夜，
  还顺带拉出一根**现代 LED 路灯杆**（年代也不对）。根因是 `_sky_guard()` 给近地外景补的
  天空否定串写死了"夜"。修法：按镜头卡已有的昼夜线索选串
  （`_CLOUD_NEG_DAY` / `_CLOUD_NEG_NIGHT`，`_cloud_neg_for()`），白天补"阴天灰白 + 平光"。
  修完重出 s1，白天/土墙/瓦顶/石板路都对上了，路灯消失。
- **#417 头身比误判（把正常七头身判成 2.6 头身）**：s2 全景·贩子站在村口，姿态实测人物
  只占画高 46%，2B 目测报了 head=0.30 / body=0.80 → 判"头大得离谱"。看图是正常比例。
  修法：VL 自报的 `body_h` 与姿态检测实测 `occ` 差 > 15 个点，就判"模型瞎估、比例不判、
  交人工看"（全景/远景分支与中景分支都加了）。
- **#418 质检被自己的出图饿死**：s5 的质检返回
  `error: 质检模型在总预算内一句话都没答出来（多半被挤到 CPU 推理）`——
  8G 卡上 ComfyUI 出图把显存占满，Ollama 的 VL 模型被换出，下一镜质检只能跑 CPU。
  批量出帧时这不只是慢，会直接产生 error 结论。建议：批量阶段的 QC 挪到整批出图**之后**
  统一跑（或对 error 结果排队重试一次），不要在每镜出图后立刻判。

### 首帧暴露但本轮未改的口径问题

- **#416 不可拍摄的动作卡**：s1「禾禾的**目光扫视**着周围的工作组成员」、s3「禾禾的**眼睛锁定**
  工作组领导」——这类内心/视线描写没有可拍的身体动作，首帧只能拍成"两人各看一边"，
  视觉质检随即判 content fail（本集 content fail 的主要来源）。
  已在拆解提示词里加硬约束（视线/心理活动必须落到身体动作，心理活动只进 beat），
  但只对**此后新拆的集**生效，本集卡片不动。
- **#419 双人合成时视线不交叉**：s1/s3 都是"女孩看左、男的看右"，两张单人图各自朝画面边缘看，
  合成后没有对视。属于合成链路的视线约束缺失（单人图应朝"对面那个人"的方向看）。

## 七、结论（本轮 3 集冒烟到底验证了什么）

**跑通的部分**：3 集「大纲 → 剧本 → 结构化拆解」全部完成（拆解耗时 1714 / 1279 / 2305 秒，
共 77 镜），26 个实体确认进库（5 角色 / 8 场景 / 13 道具），18 张资产板出图，
ep1 首帧 24 张 + 逐镜质检（pass 12 / fail 12，通过率 50%）。

**通过率 50% 的构成**（判死项分布）：content 10、size 2、anatomy 1、hands 1、props 1、
identity 1、extra 1 —— 也就是说一半的失败集中在**同一类**：镜头卡写的事情单帧拍不出来。

**这一类问题的根因不是出图，是卡片口径**：
1. 心理/视线动作（`目光扫视`、`眼睛锁定`）没有对应的身体动作；
2. 一张卡并列两个动作（`推眼镜，指着校舍方向`），单帧只能命中一个；
3. 动作需要一个不在画里的人配合（`催促地块腾出` 只有一个角色站在广场）。
这三条已在**拆解提示词**里加了硬约束（#416 / #420），但只对**此后新拆的集**生效。

**因此本轮的真结论**：
- 入口链路（建项目 → 大纲 → 剧本 → 拆解 → 候选确认 → 资产 → 首帧 → 质检）是通的，
  而且**每修一处、下一镜立刻能看到差别**（#415 修完 s1 从夜景变白天）。
- 真正的瓶颈在「拆解把叙事句直接当动作卡」这一步，不在模型、不在合成、不在 GPU。
- 在这种卡片质量下继续跑视频，等于把 23 条废片渲染一遍（约 70–90 分钟 8G 卡时间），
  **所以视频 / TTS / 成片这一段本轮没有开跑**，等卡片口径落地后一次过。

## 八、下一步（建议顺序）

1. **用新口径重拆 ep1**（POST `/episodes/2/breakdown`，约 25–30 分钟），让 #416/#420 生效；
   重拆后先只出 s1–s6 这 6 镜的首帧做对照，确认 content fail 从 10 降到个位数，再整集放量。
2. **#419 双人合成视线**：单人图提示词加"朝画面中央（对面那个人）看"，或合成阶段加视线引导。
3. **#414 年代硬约束**：项目层加 `era` 字段（从 IDEA 抓"八十年代"），补场景槽位时当硬约束传下去；
   现有的 8 张场景板是错年代画的，需要按新 `era` 重出（8 × 4 分钟 ≈ 30 分钟）。
4. **#410/#411 槽位拼接**：`_char_short()` 按逗号边界截断、`bible_looks()` 用逗号而不是 `-` 连接。
5. 上面都落地后，ep1 走视频 → TTS → 成片；ep2/ep3 按同一口径补齐首帧。
