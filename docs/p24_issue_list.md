# P24 冒烟问题清单（冒烟P24-都市悬疑 / cinematic_film / 9:16）

- 项目：`projects.id=24`「冒烟P24-都市悬疑」，`style_preset=cinematic_film`、`genre=xuanyi`、
  `beauty_level=fresh`、`auto_polish=1`、`lifelike=1`
- 剧集：`episodes.id=12`「第一集：红笔定生死」，1094 字 / 9 场 / 25 镜
- 目的：本轮除了常规冒烟，还要**首次实跑现代衣橱**（`WARDROBE_MODERN`）与电影写实风格锁
- 运行环境：本地 ComfyUI（RTX 4070 8GB）+ ollama 4B；全离线

## 一、已修（本轮，全部已落盘）

| 编号 | 级别 | 现象 | 根因 | 修法 |
|---|---|---|---|---|
| B1 | P0 | 拆解出的场次顺序被打乱：剧本「画室门口(2-1) → 中央 → 角落 → 地面 → 画室门口(7-1)」被压成 6 场，7-1 的台词跑进第 6 镜 | `script_service._merge_same_place` 把所有同名地点一律塞进第一次出现那场 | 只有**相邻**同名场才合并 blocks；非相邻同名场保留独立场次（顺序不动），只统一 name 并打 `_same_place_as`，场景资产仍按名字复用 |
| B2 | P0 | 同一句台词被挂到两镜（`警察B：把那个侧写图交出来` 挂 idx8/9，`陈野：那就别怪我不客气了` 挂 idx18/19），TTS 会念两遍 | 层2 两次生成同一句，只差括号全/半角 | `shot_consistency.dedupe_dialogue`：台词归一化（剥「（…）」+ 去标点）后同场同句 → 同景别同 props 且动作相似 ≥0.35 整镜删除，否则清空后一镜台词。实测 26→25 镜 |
| B3 | P1 | 职业化角色名被译成拼音：`警察 A` → `Jing Cha A`，同片另一个写 `police officer B` | `_en_name_map` 一律交给 LLM 转拼音 | 新增 `_ROLE_EN`（30+ 职业词）+ `_role_en()`，`_en_name_map` **先查职业表再查缓存**；`特警队`→`SWAT team` |
| B4 | P1 | 手部动作镜被判成「纯物件空镜」，画面里没人 | `_prop_closeup_vars` 判据是「零角色名 + 无解剖词」，`食指/拇指/手背/虎口` 不在表里 | 补 `_PART_ANATOMY_ZH` / `_BODY_CONTACT_ZH` 的指名词，改走「手 + 被触摸表面」分支 |
| B5 | P2 | 拆解进度条回退（29% → 23%） | `_onpipe` 两个 0→90% 段各自从 0 起算 | 一场内切「镜头表 0→25%、新实体 25%、单镜画面 25%→95%」，实测单调 |
| B6 | P1 | 重算提示词后 idx5 仍是 `Jing Cha A` | `_zh2en_cache` 缓存的是**整句译文**，旧拼音已烘进句子 | `_zh2en_key` 版本盐 `n1|`→`n2|`，强制整批重译 |
| B7 | P1 | idx23「手掌包裹红笔、手指关节扣死笔杆」被写成 `close-up on the upper arm only`，看不到笔也看不到手 | `_BODY_ANCHOR_ZH` 顺序把「手臂」排在前面 | 远端小部位优先（掌心/手掌/手背/指腹/指节/指尖/手指/手腕/拳头），`_BODY_ANCHOR_EN` 补 palm/fingers/fist。实测 → `close-up on the palm only` |
| B8 | P1 | 部位特写拍错人：`陈野持刀抵住林默肩膀`，cast 只有陈野，特写按「陈野的肩」组装 | `_body_detail_vars` 不知道锚点部位属于另一个角色 | 锚点前紧贴「X的」且 X 不在本镜 cast → 退回普通构图 |
| B9 | P1 | 说话人不在 cast、被动作点名的人不在 cast（idx7 说话人=警察B 但 cast=[警察A,陈野]；idx5 被推的林默不在画内；idx11/19 只有凶手没有受害者） | 层2 写 characters 时漏人 | 新增 `shot_consistency.fix_cast_mentions`：动作点名的全片卡司补进 cast（画外音/身后传来 除外）、说话人补进 cast、cast≥3 人时剔掉既没被提到也不是说话人的挂名成员 |
| B10 | P1 | 角色板自造配饰：林默被加 `silver pocket watch chain around neck`、陈野 `silver chain necklace`、警察B `tactical watch`，剧本一个字没提，会出现在每一帧 | 槽位补全 LLM 爱给角色「送」配饰 | `sanitize_asset_slots` 新增 `evidence` 参数：配饰词根在「人物描述 + 全剧剧本」里出现过才留（项链/手表/戒指/耳环/手链/眼镜/耳机/胸针/围巾），没给 evidence 时保持旧行为 |
| B11 | P0 | 分景被画成**别的**地方：`画室地面` 出图是深夜室外工地（砖柱、积水倒影、远景小树），`画室特写` 出现床头灯和笔记本电脑 | 补全模型不知道「画室地面/中央/角落/特写」是**同一间画室**的分景，各按独立地点写槽位 | 新增 `script_service.link_sub_scenes`：分景名以母场景名结尾部分开头（画室地面 ← 林默画室）时，space 前置「同一间屋、室内、同墙同窗同地面」，elements 追加「identical architecture」，并记 `_parent_scene` |
| B12 | P1 | 现代室内被底模一律画成工业废墟：画室里冒出裸露砖石柱、碎砖、水泥碴 | `modern studio / loft` 这类词在写实底模上的强先验 | `assemble_scene_prompt`：era 含 modern/contemporary/urban/当代/现代/都市时补「完成面约束」（plastered walls、intact floor、多负向：no exposed brickwork / no rubble / no construction debris / no outdoor pavement） |

## 二、第二轮追加（资产重出与合成图阶段新发现）

| 编号 | 级别 | 现象 | 根因 | 修法 |
|---|---|---|---|---|
| B13 | P0 | 按 B10 清洗过 `base_prompt` 后重出，林默三视图**项链和戒指又画回来了**（`p24_portrait60_sheet_866912952.png`） | 清洗只做到 `confirm-candidates`；`/regenerate` 直接拿 `characters.prompt_json` 重组装，槽位里的 `accessories` 原样进提示词 | `api.regenerate` 出图前统一过一遍：角色走 `sanitize_asset_slots(evidence=描述+全剧剧本)`、场景走 `link_sub_scenes`，并把清洗结果回写 `prompt_json`。实测重出后 `accessories=None`，项链/戒指消失（`p24_portrait60_sheet_1497340732.png`） |
| B14 | P1 | 「室内」被画成**露天屋顶平台**：画室三张分景头顶一片夜空 + 月亮 + 断墙，室内没有天花板 | `modern studio` 的强先验 + 提示词里没有任何「封闭空间/天花板」约束 | `assemble_scene_prompt` 对室内场景补「fully enclosed interior + solid ceiling + 镜头在室内平视」，否向词（open sky / moon / rooftop / roofless）走 `negative_text`。实测 idx21/22/23/24 全变室内 |
| B15 | P1 | 否向词写进**正向**提示词，反而把东西画出来：`no exposed brickwork / no rough stone masonry columns` → 画室里长出 2–3 根粗石柱、地面上长出石墩 | 与 #357「卡带」同类病灶：正向文本里的否定从句被底模当名词渲染 | 新增 `style_presets.scene_negative_extra(slots)`，把室内/现代的否向词集中到 `negative_text`（`asset_service` 场景拼版接入）；正向只写「要什么」，并补「地面陈设正向枚举」（set dressing 都在画架/架子/桌上，地面干净） |
| B16 | P2 | `assemble_scene_prompt` 里「是否现代场景」的判据永远拿不到 era：`_take(slots,"era")` 在上一段循环里已经 pop 掉，第二次取到空串，B12 的完成面约束实际只靠 space 命中 | 槽位取值函数有副作用 | 循环里留存 `era_v` 副本供后面判定使用 |
| B17 | P0 | 合成图（`p24_s9_comp_00001_.png`）把林默放进一间**民国木梁房**：深色木梁、雕花檐板、油灯、蕾丝桌布，完全没有画室的落地窗/画架 | `shot_service._scene_env_split` 用 `txt.isascii()` **一票否决**：P24 场景描述里混了一个中文逗号（`…canvases，foreground…`），整段空间词被清空，提示词只剩光位词，模型自由发挥 | 改成「槽位 `space`+`elements` 优先 → 退到 description」，并**逐字符去非 ASCII**（不是整段否决）；另修分景锚句去中文名后留下的 `of the same room as,` 断句 |
| B18 | P1 | 合成图里角色与资产立绘**不是同一张脸**（年轻十余岁、五官不同），场景也不照场景锚 | `_PLATE_CLAUSE` 只写"the referenced character stands inside the referenced location"，没有"必须是参考图里的那张脸/那间屋" | 补身份与场景一致性约束：`keeps exactly the same face, facial features, hairstyle and age as the character reference images`、`same body type and same outfit`、`the location keeps exactly the same architecture, wall colour, windows and furniture as the location reference image` |
| B19 | P1 | 合成图人物被"减龄"到 20 出头（林默设定 32 岁、气质冷硬） | 颜值层词块（`handsome / clear skin / bright eyes`）权重高于年龄词 | `_plate_prompt` 在风格锁之后注入每个出场角色的年龄锚（`_age_clause_of`），前段权重最高；实测 32 岁设定仍偏年轻，见 K7 |
| B20 | P2 | 整集合成图任务的进度条一直停在 20%、文案只显示单镜那句 | `batch_shot_plates` 只更新外层 `i/len(todo)`，`compose_shot_plate` 内部又写 0.2/0.9，把外层盖回去 | 待修：批量循环里传 `p0/p1` 区间给单镜，或批量时禁用内层 `update_progress`。本轮先记录（不影响出图） |
| B21 | P1 | 首帧通道**完全没有年代负向**：现代画室的首帧又长出煤油灯、雕花木檐、蕾丝桌布（`p24_s3_first_00002_.png`） | 首帧只有 `_PREMODERN_CUES` 那一段（管"前现代禁电灯"），没有反向的"现代禁年代道具"；合成图侧我加的 `_scene_era_mod` 当时只接进了 `_plate_prompt` | `_gen_frame` 里补：现代场景 → 正向 `modern electric light fixtures, contemporary fittings` + 负向 `antique oil lamp, kerosene lamp, carved wooden ceiling beams, chinese antique furniture, lace tablecloth, period drama set`。**状态：已写码，待重启生效**（改的时候整集首帧批次正在队列里跑，为避免杀掉批次没有立刻重启） |

## 三、挂账（已定位，本轮未改）

| 编号 | 级别 | 现象 | 位置/根因 |
|---|---|---|---|
| K1 | P2 | 道具「侧写图」主图上的中文被模型写到一半就断（`嫌疑人特征：左耳后痣，身`） | 底板写字的通道：提示词给了完整 text_content，模型按纸面空间自行截断。建议把「喂给底模的牌面文字」压到 ≤14 字/行 × ≤2 行，长文只留在样张面板 |
| K2 | P2 | 道具主图（非设计板）上出现「两只手举着纸」 | 道具通道仍允许「手持状态」进主图；`sanitize_asset_slots` 只清 subject 里的手持从句 |
| K3 | P2 | idx8 `one standing, one crouching`（陈野逼近质问林默被写成一人蹲）、idx17 中文「特写」被当动作译出 | 层2 语义噪声 + `_translate_shot_slots` 对「特写」缺词性判断 |
| K4 | P2 | 剧本层 `prop_notes.skipped` 含核心道具「沾血的画像」；`lexicon` 把「折叠刀」记成「短刀」；`uncovered_beats: 画室地面#b3 / 画室门口#b7` | 剧本层道具抽取与 beat 覆盖 |
| K5 | P2 | 角色年龄偏大：林默设定 32 岁，三视图看像 40+ | 写实底模 + `aging slightly past his` 槽位；可考虑 age 词块前置权重 |
| K6 | P2 | 母场景「林默画室」重出三次，墙面仍是**粗石砌块柱**（其它 5 张分景已干净）；`画室地面/特写/角落/中央` 均无此问题 | 写实底模对 `modern studio / loft` 的工业废墟先验极强：正向枚举地面陈设 + 否向词（exposed brickwork / rough stone masonry）都没压住，属于**底模先验**而非提示词缺陷。建议路线：① 该场景改走「参考图重绘」通道（`/ref-redraw`，用干净的 21 号分景当参考）；② 或在槽位 `space` 里把 `modern studio` 改写成 `white-wall art studio, plastered walls` 再重出 |
| K7 | P1 | 合成图层**身份漂移**：同一角色在不同镜的合成图/首帧里年龄与五官不一致（32 岁画成 22 岁），且会掺入时代错位道具（煤油灯、雕花木檐） | 8GB 卡上 `qwen_image` 走多参考图通道，参考图权重不足以锁脸；`img_qwen_edit_2511`（19.5GB staged）在 8G 卡会卡死，已禁用，导致没有"编辑式换脸"通道。**建议路线（需拍板）**：① 接 InstantID / IPAdapter-FaceID 到 SDXL 档专出人脸，再用 `qwen_image` 只做环境；② 或加一道后处理换脸（insightface + inswapper，纯 CPU/低显存），把首帧的脸换成资产立绘的脸；③ 或把合成图降到"只锁构图"，首帧改回纯文生图 + IPA 脸锁（现在是反过来的） |
| K8 | P1（合规） | 血腥尺度超线：idx18（特写·沾血画像砸向陈野的脸）合成图是**满脸淋淋血迹**的正面胸像，按广电《网络视听节目内容审核通则》与平台《漫剧内容创作建议》属"血腥、恐怖"需弱化项 | 拆解把 `bloodied` 直接写成 `blood on face`，提示词无血量上限。建议：① 动作层把「血」限制为 `dark red stain on collar / smeared dry blood at temple`，禁止 `fresh blood dripping on face`；② 加一条**血量负向词**（`dripping blood, blood on whole face, gore, wound close-up`）；③ 成片侧对含血镜做降饱和 + 暗部遮挡 |
| K9 | P2 | 动作被静态化：idx18「沾血画像砸向陈野的脸」出图是静止站立，画面里**没有画像**；同类 idx1「拍打比对表」也没拍到桌面道具 | `_PLATE_CLAUSE` 强调"人物站在场景里"，动作与道具都被构图约束挤掉；建议对 `contact_kind` 为击打/投掷的镜强制 `prop in hand at moment of impact` + 动作帧（impact_at） |

## 三、本轮复测结论

- 25 镜中文残留 = 0；拼音人名残留 = 0；「上臂误判」= 0
- 场次顺序与剧本 9 场逐一对应
- 同一句台词重复 = 0
- 资产：4 角色 / 6 场景 / 8 道具全部产出（道具「衣领」按服装件剔除，不当道具建卡）