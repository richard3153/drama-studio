# P21 日系厚涂动漫 冒烟问题清单（#342）

项目：project 21 / episode 9「雨夜倒计时与第一个灰人」，`genre=qihuan_naodong` +
`style_preset=anime_thick`（2.5D 厚涂动漫），16:9，`lifelike=0`，`auto_polish=1`，24 镜 / 88.0s。

> 本轮是**换画风族**的冒烟（前四轮都是写实/电影）：写实族的守卫、QC 判据、场景板口径
> 在"2D 动画 + 现代都市"这个组合上有没有效，是本轮要验的东西。
> 结论：**15 处缺陷**，其中 6 处是"只在动漫族/现代都市题材才暴露"的新问题。

## 一、题材与年代（现代都市 × 动漫族）

1. **年代守卫是单向的** — 原来只挡"现代器物进古代戏"（`_ERA_MODERN_BAN`），
   反方向没人管：现代都市剧本（外卖员 / 便利店 / 电动车）会被写作层补成古风。
   新增 `style_vocab.era_family()` 与 `script_service._era_world_ctx()`，双向硬约束；
   `storyboard_skill.constitution()` 同步补年代族条款。
   > 现场：场景 12「暴雨夜巷口」重出时，加了雨词就被拽成"石板路 + 瓦檐木窗"的古风老巷，
   > 与现代外卖员设定直接冲突（`p21_scene12_board_643311831.png`，弃用）。
2. **场景板的招牌会写伪汉字** — 巷口霓虹招牌出成"录怡公堂"。
   `design_board.scene_part_prompt` 的 main 分支补 `_no_text`。
3. **动漫族空镜会滑向写实照片** — P21 s3（泥点溅起·特写）画成写实巷景，
   QC 判"要 2D 动画、画面是写实"。
   `style_vocab.anime_thick` 负向从 `flat cel shading, photorealistic photograph` 扩到
   含 `live-action film still / DSLR photo / real human skin texture / visible pores /
   documentary footage / realistic asphalt photo texture / 3d render`
   （同 `guofeng_3d` 在 #320 踩过的坑）。

## 二、天气与道具状态

4. **室外雨夜镜没有雨** — 拆解 LLM 写不写降雨完全随机，s1–s4、s9 的提示词里只有场景锚的
   `puddles`，"暴雨夜巷口"出成"雨后夜巷口"。
   新增 `_RAIN_CUE` / `_RAIN_TOKEN_RE` / `_weather_guard(prompt, int_ext, rainy)`，
   在 `_assemble_shot_prompts`（拆解）与 `reassemble_episode_prompts`（重组装）各挂一次；
   `_rainy_episode` = 剧本文本含雨词 或 场景名含"雨"，只对 `int_ext="外"` 生效
   （室内由 `_gate_weather_on_save` 反向清，两边口径互斥）。
5. **QC 把撑开的雨伞判成"大尺寸海报"** — 伞面直径本就占身高六成，落 `rod` 档（上限 45cm）
   必死。`character_bible.prop_size_class` 新增 `umbrella` 档（0.62）与
   `prop_scale_clause` 的撑开/收拢两版文案；`frame_qc` 的失败措辞按档位分句
   （以前所有档位共用"看着像大尺寸海报"，一把伞被判海报，看报告的人只会以为判据坏了）。
6. **伞"没撑开"（三处叠加）** — 卡片写着「陈老撑开雨伞」，出图是一把折伞举在胸前。
   - 翻译把"撑开"丢了，动作句只剩 `holding an umbrella`；
   - 道具槽是折伞设定 `a compact black folding umbrella`；
   - 道具参考图也是**收拢状态**的伞板，Qwen 对参考图的跟随强于文字。
   修法：`_umbrella_guard` 从"追加一句"改成**就地改写**（`folding umbrella` → `an open
   black umbrella`，`holding an umbrella` → `holding an open umbrella up over the head`）；
   同时 `shot_service._prop_main_ref` 在动作含 `撑开|撑起|撑着|撑伞|打开伞|展开伞` 且道具名含"伞"时
   **剔除该道具参考图**。连出三版折伞（`00004/00005/00006`）之后，第四版才真的撑开。

## 三、QC 判据误杀（动漫族 + 现代道具才暴露）

7. **电动车被判"一只手拿不住"** — s2 人站车边、车到腰、比例完全正确，QC 仍 fail：
   `hand_ok=no` + "占身高 70%（上限 16%）"。
   `prop_size_class` 新增 `vehicle` 档（电动车/摩托/自行车/三轮车，上限 0.95），
   `prop_scale_clause` 给 vehicle 版文案（"人站边上或骑在上面，绝不单手举起"）；
   `frame_qc` 对 vehicle 跳过 `hand_ok` / `covered` 两条判据，比例上限放到 1.30
   （车长本来就可以超过人体身高）。修完 s2 重跑 QC → pass 100。

## 四、空镜特写（三个层级连着错）

8. **空镜特写被写成"空场地的细节"** — 无道具的空镜特写只会拿到
   `detail shot of the empty space, the place itself is the subject`，
   模型交一张整条巷子的广角（s3：要特写、画面接近全景）。
   `_empty_shot_framing` 按"画面主体"分三支：
   ① 有道具 → macro close-up on the object surface（#340 已修）；
   ② 无道具但**物质在动**（泥点/水花/火星，`_SUBSTANCE_ACT_RE`）→ extreme close-up on
   the patch of ground where the motion happens，并明写 `no wide street view`；
   ③ 其余空镜特写 → extreme close-up on the detail that carries this beat。
   空镜"中景"另给一支 medium detail view（留一点空间，但不下全景）。
9. **场景锚把空镜特写拉回全景** — 提示词里 `unattended convenience store interior,
   neat rows of fully stocked shelves` 一条完整空间描述，`detail view` 压不过它
   （s24：电子屏数字跳变·特写，出成收银台 + 两排货架全景）。
   新增 `_closeup_scene()`：空镜 + 特写时把场景概念降级为
   `a dark blurred interior/street behind the detail, the location itself is out of focus`，
   地点交由前后镜交代；两条路径的 `scene` 与 `scene_short` 槽都接这个函数。
   > 踩坑：初版串里带 `close-up` 字样，被下游 `_scene_short` 二次改写后拼出
   > `an detail view detail of the place` 这种坏词，所以降级串里不能再出现景别词。
10. **场景弱锚锁死空镜特的构图（根因）** — 空镜（`_nchar_all <= 1`）兜底会拿场景板当 init、
    denoise 0.93。denoise 再高也压不住 init 图里的空间布局：s24 连出两版都是同一张收银台全景。
    `shot_service` 新增 `_soft_closeup_skip`：**空镜 + 特写/近景 不走场景弱锚**，
    构图完全交给提示词。

## 五、角色一致性

11. **多人镜第二个人的动作整条消失** — s1「林默前倾 / 陈老撑伞」出图只有林默在动。
    `_action_short` 加 `keep_multi`（按分号切段）；新增 `_split_by_names`（中文名对不上
    英文译名时退化为"连续两个首字母大写词"当人名）与 `_shot_action(best, beats, char_names,
    pronoun)`（双人各取 ≤12 词、总预算 28 词）；拆解与重组装两条路径都改调 `_shot_action`。
12. **非人角色吃了人类美颜词** — s18（怪物骨爪扣喉）的槽位里带 `male`，
    `beauty.subject_tokens` 于是给出 `handsome, sharp refined features, luminous skin`，
    提示词前半段是帅哥、后半段是骨爪，出图变成"俊美青年 + 机械手臂掐脖子"
    （QC：多出机械手臂 / 头大 2.6 头身）。
    `_beauty_short_for` 加非人判据（monster/creature/faceless/claw/bony/无脸/骨爪…）→ 返回空串。
13. **躺/跪/坐镜被追加"双脚落地"** — 体位守卫的接地版缺失。
    `prompt_optimizer` 新增 `_GROUNDED_RE` / `_grounded()` / `_GROUNDED_LEG` /
    `fix_grounded_stance()`；`proportion_guard / ensure_shot_guards / shot_guards`
    全部支持 `grounded` 参数，reassemble 里先就地改写已有脏文本（幂等段认领会跳过守卫）。

## 六、其它

14. **环境物质被晋升成道具** — 泥水/积水/血泊进了 `props_json`，于是镜里被当成"要摆在手上的道具"。
    `_AMBIENT_SUBSTANCE_WORDS` / `_is_ambient_substance()` 拦截。
15. **同一段提示词在库里重复两遍** — `persist_shots` 四字段与 reassemble 写回前都过一次
    `_dedupe_saved()`。

## 六点五、第六轮补的三条（收口层）

16. **非人角色的骨爪被画成机械臂** — 提示词里只有 `long bony silver-grey claws`，
    "bony claws"在动漫语料里大量对应赛博义肢，模型于是画出一条带关节的金属手臂；
    s18 更离谱——"机械手臂在脖子上"。这类否定只能正向写（Qwen 负向节点是
    ConditioningZeroOut，写进负向等于没写）。
    解法：`_NONHUMAN_RE` + `_nonhuman_clause()`，并在 reassemble 的**最终提示词收口处**
    再兜一次——`char_looks` 有可能是库里旧串，`_look_of` 改不到它，只有落到
    `image_prompt` 上才算数。
17. **s24 空镜特写仍被拖成全景的第二层根因** — `shot_service` 在 3262 行附近有
    "场景词补注入"：`_scene_env_split()` 把完整场景词（`unattended convenience store
    interior, neat rows of fully stocked shelves`）插到第 3 段，正好覆盖掉上游
    `_closeup_scene()` 的降级。已加 `_scene_skip`：空镜（`characters_json` 为空）
    且景别含"特写/近景" → 不注入。
18. **双时刻动作被画成"并排两个数字"** — 镜头卡写的是
    `numbers on electronic screen change from 00:45 to 00:44`，单帧出图交了一张
    "一块牌子上并排 00:45 / 00:44"的怪图。单帧只能是一刻，变化归 i2v：
    `_TWOMOMENT_RE` + `_freeze_moment()` 统一改写成 `reads 00:44`；
    同时 `_empty_shot_framing` 增加"电子屏"分支，把主体从泛化的
    "the detail that carries this beat" 改成"一块屏本身、只有一块屏在画面里"。

## 六点七、工程侧三条（#346 已修，待重启生效）

19. **同镜去重会把新任务并到"死"任务上** — s20 第七轮整条被吞，前端只看到
    「已合并：同一目标的任务 #X 在跑/排队中」。根因不在去重键（#327 已把
    `entity_type` 放进键），而在**判活判据**：`_dedup_conflict` 只看
    `other.status in ("running","pending")`，而上一个进程被杀后 DB 里留下的
    `running` 永远不会自己消失（`asyncio` 任务随进程消失，状态没人改），
    于是那条死任务成了永久门神。
    修法：判活改用**本进程运行时痕迹**——持卡 / 在排队 / 等锁 / `_ticks` 心跳，
    任一存在才算活；都没有且 `created_at` 早于本进程启动时刻（`_BOOT_WALL`）
    就是上个进程的骨头，**就地纠偏成 `interrupted` 再放行新任务**。
    `paused` 单独算"占位"（用户主动暂停，点「继续」能接着跑），
    合并文案改成"任务 #X 处于暂停状态，请先继续或取消它"，不再是含糊的「已合并」。
20. **重启后任务卡在 `running 0.94` 不落状态** — 启动收尸（`main.py`）只改了
    `status` 和 `error`，**没写 `finished_at`**；前端与队列视图靠它判"这条是不是
    已经收尾"，于是卡片一直显示"进行中"、进度停在中断那一刻的百分比。
    修法：收尸时补 `finished_at = now()`。
21. **重启必然打断长任务** — 8G 卡上 H3 单条 15–40 分钟，一集 i2v 要几小时，
    重启 = 把在跑的变 `interrupted`。这条不改行为（打断是物理事实），
    只确认**「继续」等于续跑**：`batch_videos` 按 `_ok(video_path)` 跳过已完成的镜，
    重派不会从 s1 重来。所以操作口径就是"跑完再重启，被打断了点继续"。

## 七、验收（本轮）

| 镜 | 景别 | 内外 | QC | 备注 |
|---|---|---|---|---|
| s1 | 全景 | 外 | pass | 全部判据通过（100 分） |
| s2 | 全景 | 外 | pass | 全部判据通过（100 分） |
| s3 | 特写 | 外 | pass | 全部判据通过（100 分） |
| s4 | 全景 | 外 | pass | 全部判据通过（100 分） |
| s5 | 近景 | 外 | pass | 全部判据通过（100 分） |
| s6 | 中景 | 外 | pass | 全部判据通过（100 分） |
| s7 | 特写 | 外 | pass | 全部判据通过（100 分） |
| s8 | 近景 | 外 | pass | 全部判据通过（100 分） |
| s9 | 特写 | 外 | pass | 全部判据通过（100 分） |
| s10 | 全景 | 外 | pass | 全部判据通过（100 分） |
| s11 | 全景 | 外 | pass | 全部判据通过（100 分） |
| s12 | 近景 | 外 | pass | 全部判据通过（100 分） |
| s13 | 远景 | 内 | pass | 全部判据通过（100 分） |
| s14 | 全景 | 内 | pass | 全部判据通过（100 分） |
| s15 | 特写 | 内 | pass | 全部判据通过（100 分） |
| s16 | 特写 | 内 | pass | 全部判据通过（100 分） |
| s17 | 全景 | 内 | **fail** | 人数不对：期望 1 人，画面有 0 人（主角没入画或被遮挡）；角色没入画：这一镜要的人没有出现在画面里；画风与项目风格锁不一致（要2D 动画，画面是写实），剪进 |
| s18 | 近景 | 内 | **fail** | 画面里多出镜头卡没写的东西：机械手臂；姿势与人体结构不对（手部异常），这种帧一动起来就是橡皮人 |
| s19 | 全景 | 内 | pass | 全部判据通过（100 分） |
| s20 | 特写 | 内 | **fail** | 画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外） |
| s21 | 特写 | 内 | pass | 全部判据通过（100 分） |
| s22 | 中景 | 内 | pass | 全部判据通过（100 分） |
| s23 | 特写 | 内 | pass | 全部判据通过（100 分） |
| s24 | 特写 | 内 | pass | 全部判据通过（100 分） |

合计 **21 / 24** pass；fail 三镜 s17 / s18 / s20 均为「怪物」镜，根因是 `image_prompt` 的角色段与库里的 `char_looks_json` 脱节（详见「八、遗留」）。

## 八、遗留

- **伞这类"参考图状态 ≠ 动作状态"的道具**目前只特判了"伞"。可开合/可变形的道具
  （箱、门、笔记本、折叠椅）都会撞同一堵墙，泛化方案是把"状态"从参考图里剥离、
  只在文字里表达——尚未实现。
- **双时刻动作**目前只在收口层"取终值"，本质是妥协：真要拍出"数字跳动"，
  应当在拆解期就拆成 before/after 两镜，或交给 i2v 的 motion 描述。
- **小体型非人角色（2.6 头身）**：骨爪约束能挡住机械臂，但"头大得离谱"仍靠
  `proportion_guard` 的词面约束，怪物类角色的头身比没有量化判据。
- **s17 / s18 / s20 三镜的角色段在 `image_prompt` 里仍是"人类帅哥"串**。根因已定位到
  `_char_short()`：它无条件给每个角色配"性别 + 发型 + `light warm skin tone` + 五官"，
  怪物槽位里带 `male` 就照这套搓，于是画出来是人。已加非人分支（走 `_flatten_slots`
  整串 + `_nonhuman_clause`，不再加人类肤色/五官），**待重启 + rebuild 后重出这三镜验证**。

## 九、本轮进度与阻塞（2026-12-21）

| 阶段 | 状态 |
|---|---|
| 建项目 / 大纲 / 剧本 / 拆解（24 镜 / 88.0s） | 完成 |
| 资产：5 角色 + 3 场景 + 4 道具（含 3 次槽位重出） | 完成 |
| 首帧 + QC | **21 / 24 pass**（s17/s18/s20 见上） |
| 视频（i2v 24 镜） | 进行中——task 2243，13/36 步 |
| 配音 TTS | 已入队（task 2244），排在 GPU 队列后 |
| EDL / 成片 / 导出 | 未开始 |

**i2v 实测速度**：`vid_h3_turbo` 4 步档在 RTX 4070 Laptop 8GB 上单条 **20–30 分钟**，
24 镜合计 **8–12 小时**。这不是参数没调好，是这张卡的物理上限（P20 的 26 镜也是分批跑的）。

三条可选路径（需拍板）：

1. **继续跑**：不动参数，约 8–12 小时出全 24 条 i2v，画质最好。
2. **降分辨率**：`models.h3_long_side` 960 → 768/544，速度约 ×2，代价是成片清晰度下降（可后期超分补）。
3. **静图推镜**：`motion_json` 打 `{"local_closeup": true, "zoom": 0.03}` 走 `__fx.mp4`，
   30 分钟能出全片，但只有推拉没有真实运动。

## 九点七、逐镜验收报出的两处画质缺陷（#347，2026-12-21）

### 22. s15 多手指 + 凭空出现一只手（判据 + 模板双因）

画面是一只没有身体、没有玻璃的巨拳冲向镜头，指节约 6 个。三个问题叠在一起：

- **判据放水**：`action` 记 `ok=True why="未取证"`——VL 一个字没答，等于这一项根本没查；
  `prop_scale` 因 `props_json=[]` 整段跳过，而 q5 明明报了
  `item=拳头 / covers=整个上身及以上 / height_ratio=1.0`（问了、答了、答案被扔掉）。
  于是这张图拿 **100 分 pass**。
- **模板制造**：`extreme close-up on the hand only` + `the hand and fingers fill most of the
  frame` + `hand only` 三件套——手没有承载物只能悬空，尺幅又写明占满整幅；
  `exactly four fingers and one thumb, five digits total` 还会让模型真去数（#295 已踩过）。
- **模型上限（不改）**：MediaPipe 21 点永远输出 21 个点，画 6 根也只映射 5 根，
  **多指在手部关键点数据表示里原则上不可见**——靠 `hand_qc` 判不出来，只能靠
  构图降尺度 + 负向词 + 特写里的 VL 手型问句。

已改：#347 A③（无道具卡也读 q5、特写里 hand_ok=false 判死）、A②（空答进 unknown 不再记
100 分）、B⑦（模板重写）、B⑧（负向补多手/多臂/多指节）。
实测 **100 pass → 64 fail**。

### 23. s14 / s17 人与场景比例不协调（判据把"人小"当免死理由）

- s14（全景·林默坐地）：人占画高约 38%，QC 记的却是
  `size ok=True 要全景画面是中景（相差1档，容差内通过）` +
  `anatomy ok=True 比例未取证（人物没占满画高…头身比不判）`——
  **把需要判的信号（人小）当成了免除判定的理由**。
- s17（全景·怪物）：头顶高过 1.8m 货架（被画成 2m+），躯干四肢仍按 1.7m 人算，
  纵向拉成"拉长条的瘦人"；第 13 版还退化成空镜（QC `people 0 人`）。
  该镜从 15:55 到 21:59 出了 **13 版**、提示词一字未改，等于在同一失败分布里重掷骰子。

已改：#347 A④（全景要 body_h ≥ 0.50、远景 ≥ 0.18，先做可信性校验）、
A⑤（全景 ↔ 中景 一档不再互容）、B⑨（全景/远景写量化占位）、
B⑩（非人角色摘人类美颜词，s17 提示词里的 `male / light warm skin tone / narrow almond eyes`
是"怪物被画成帅哥"的直接原因）。
实测 s14 **100 pass → 84 fail**（`size` 全景判成中景 + `anatomy` 未取证）。

**流程层建议（未实施）**：QC fail 后先比对提示词有没有变，没变就报"重掷无意义"，
而不是自动重跑——s17 的 13 版就是这么烧掉的。

## 九点八、三镜重出后的四处误伤 + 画风传染链（#348，2026-12-21）

三镜（s14/s15/s17）重出后的画面本身都对上了，但 QC 报的结论有一半与画面不符。
逐条记在这里，前四条是判据误伤，第五条是真正的生成链缺陷。

**① s17 单幅全景被判成 2 格拼版。** `hbars=[[133,133]]` 只有一行宽，来自接缝判据，
位置在天花板与后墙交界。真拼版跨缝逐像素差分中位数 20+，材质交界只有 5 上下（实测 5.7），
均值被局部高光抬高了。已加锐度门槛。

**② 卡上 1 人、画里 2 人被判人数不对。** 卡写"怪物"，画里是林默 + 灰人同框——两人都在便利店。
单人镜的全景里多 1 人现在记 unknown（不判死、也不记满分）。

**③ identity 拿错了人比。** 判"发色要灰、画面是棕"——灰是怪物、棕是林默。画面人数多于卡上人数时，
`q6` 报的可能是多出来那个，已改成不下结论。

**④ "撞碎玻璃门"首帧是两人对峙，被判画面内容无关。** 撞击/砸/爆/崩这类动作不是一帧能装的事，
首帧只能拍冲击前一瞬，语义交给 i2v（与 s10"垂直下坠"同口径）。结果名词（"划出裂痕"的裂）
不在冲击词表里，s15 那条反向用例仍判死。

**⑤ 画风：s14/s17 判"要 2D、画面是写实"，s15 干净。** 三层叠加——`anime_thick` 风格锁里的
`semi-realistic anime rendering` 被 SDXL 读成照片级；场景主图没有反写实约束，出成写实便利店；
首帧拿它当 init（denoise 0.85）把质感继承下来。已改风格锁词、给场景主图补反写实句、
**非写实族的场景锚降级为弱锚（0.85 → 0.92）**，写实族不动。

**实测（重启后真库三镜）**：s14 `00004` **pass 88**、s15 `00004` **pass 88**、s17 `00017` **pass 76**，
三镜零 fail 项。旧版本对照：s14 fail 70 / s15 fail 76 / s17 fail 30。

**另一处待观察**：`q7`（头/身占画高）在 P21 这三张图上连续返回 `-1/-1`，导致 anatomy 与 size
的占高仲裁经常只能记 unknown。这是 2B 取证模型的能力边界，不影响 verdict，但让"人是不是太小"
这一项长期落空——后续考虑改用像素级人体检测（已有 `hand_qc` 的引擎可复用）。

## 九点九、人比整条收银台还长（#349，2026-12-21）

s14 第 4 版（`00004`，QC 还给了 pass 88）里林默滑坐在地，腿被拉成一条、长度超过整条收银台。
用户点的是"尺寸比例差异"，病根却在提示词里，而且第一条是自己上一轮加的：

**① 全景锚是站姿专属指令。** `_SIZE_ANCHOR["全景"]` 原文 `the body spans about three quarters of
the frame height, head near the top edge and feet near the bottom edge`。蜷着的人只占画高四成多，
要同时满足"占四分之三 + 头贴上边 + 脚贴下边"，模型唯一的解法是把腿拉长摊到画幅边。
已改为"整个人在画内、上下留白、真实体长、**不为够边而拉伸**"。

**② 接地判据漏了"滑坐在地"。** `_GROUNDED_RE` 只有"坐地"两字，"背靠墙壁**滑坐在地**"（词里是
"坐在"）匹配不到，于是被当站姿，追加 `both feet planted with real weight`——和画面直接对抗。
已补 `坐在地上/坐在地板/坐在.{0,4}地/瘫坐/滑坐/靠墙坐/倚坐/盘腿坐/席地/蜷/弓着/…`，
`prompt_optimizer` 与 `shot_service` 两处同源词表一起补。

**③ 守卫分两档，别把"家具句"洒到所有接地镜上。** 坐/靠/蜷一族才加
`the figure is not longer than the furniture it sits on or beside`；躺/跪/蹲只加地面承重与真实体长
（s4 躺泥水坑、s11 撞垃圾桶、s19 撞墙这些镜里"不比家具长"只是噪声）。实测分档：
s4 → 短版、s11/s19 → 站姿、s14 → 长版。站姿版另加"与柜台/货架保持真实身高关系"。

**④ 追加型守卫改不动存量串。** `ensure_shot_guards` 按段幂等追加，库里 s14 的 image_prompt 早就带着
上一版追加的"双脚落地"，`_ratio_claimed` 因此为真、新句再也不追加（rebuild 三次一字不变）。
`reassemble_episode_prompts` 收口新增 `_grounded_anchor_fix(p, shot)`，就地替换/升降档/还原误伤，幂等。

**实测**：重启 + rebuild 后 s14 重出 `00005`，**pass 94**、零 fail；画面里人坐在地上蜷腿、长度不到
收银台一半，与货架高度关系正确。24 镜提示词扫描无 `three quarters` 残留。

## 九点十、坐着的人都比货架高（#350，2026-12-22）

#349 修完"腿被拉成一条"，s14 第 5 版里人坐在地上、**头顶仍高过身后海报与右侧整排货架的顶边**。
这次的问题不是拉伸，是**整体放大**。

**① 只写了相对约束，没写绝对高度。** 接地句里全是"折叠姿态保持真实体长 / 大小腿真实比例 /
腿不拉长 / 不比所坐的家具长"——都在保证"人体内部比例对"，但模型不知道"这个人真实多高"。
全景锚又要求"整个人在画内、头上有留白、脚下有留白"，两头一夹，人就被填满画幅（QC 读到占画高 70%）。

**② 补的三句绝对参照**：坐地只到站立成人的腰高、凡是有货架/柜台/海报的地方头顶都要明显低于它们的顶边、
货架高耸于人。用 `wherever … are visible` 限定，接地特写镜里不会凭空要求货架出现。

**③ 旧串要靠迁移、不能靠追加。** `ensure_shot_guards` 是追加型且以 `seven-and-a-half-head-tall`
幂等认领，库里已有旧句就永不更新。新增 `migrate_grounded_tail()`；正则只认完整旧串——
旧 BODY 是新 BODY 的前缀，用 `in` 判断会越替越长，幂等直接失效（第一版就是这么错的）。

**实测**：s14 重出 `00007`，**pass 88 / 零 fail**；人坐在地上、头顶远低于两侧货架顶边，
坐长约 405px、货架高约 510px，比例回到真实关系。旧版 `00005`/`00006` 已删。

## 九点十一、坐着还比收银台高 + 赤脚（#351，2026-12-22）

#350 之后人不再高过整排货架，但 s14 第 7 版里坐着头顶仍压过左侧收银台台面。
实测：人占画高 **62%**、收银台台面只占 **27%**，2.3 倍差距用景深解释不通。

**① 缺"画幅占比"这一层。** 接地句里有腰高、有"低于货架顶边"，全是相对描述；
没有一条说"这个人最多占画幅多少"。全景锚只写"上下留白"，模型在近景里照样把人画大。

**② 补两句**：头低于身边柜台/收银台**台面**（不只是货架顶）、整人**最多占画幅高度约三分之一**。

**③ 迁移到三版本**：`GROUNDED_HEAD` 提为稳定前缀，V2/V3 做版本尾巴；迁移正则一次交替匹配
V1/V2/**V3 自身**、长的分支在前。把当前版本也放进表里（映射到自己）是为了"整体认领"——
否则 V1 的 body 会把当前串开头当成旧串，越替越长（#350 踩过一次，这次直接按整段认领）。

**④ 顺手修掉赤脚**：林默的设定卡只写"湿透的黑色雨衣 + 蓝工装裤"，**从来没写鞋**，
第 9 版就画成光脚坐地。新增 `_footwear_fix`：全景/远景、提示词无鞋词、剧情也没写赤脚时，
补"穿与服装配套的鞋、不赤脚"。24 镜里 9 镜命中。

**实测**：s14 重出 `00010`，**pass 88 / 零 fail**；脚上黑鞋、人占画高 45%（旧 62%）、
近处货架高约 570px 是人坐高 350px 的 1.6 倍。旧版 `00005`–`00009` 已删。

## 十、界面截图清单（`docs/screenshots/p21/`）

| 文件 | 内容 |
|---|---|
| `p21_01_projects.png` | 项目中心（P21 卡片） |
| `p21_02_script.png` | 剧本工作台：风格锁「日系厚涂2.5D」+ 题材「奇幻脑洞/系统流」 |
| `p21_03_assets.png` | 资产库：5 角色板 + 3 场景板 + 4 道具板 |
| `p21_04_storyboard.png` | 分镜页 24 镜，逐镜质检状态与「有首帧，可生成视频」 |
| `p21_05_canvas.png` | 无限画布（一键铺满，39 节点） |
| `p21_06_voice.png` | 配音页 |
| `p21_09_skills.png` | 技能总览 |
| `p21_10_radar.png` | 研究雷达 |
| `p21_settings_1..7.png` | 配置七页签（模型档位 / LoRA / 任务队列 / 实物比例锚 / 服务与路径 / 工作流体检 / 音色源） |
| `p21_firstframes_sheet.png` | 24 镜首帧联系表 6×4，带镜号与 QC 状态 |

剪辑页（`p21_07_edit.png`）与成片页（`p21_08_export.png`）待成片后补拍。