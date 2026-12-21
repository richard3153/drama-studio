# P20 玄幻·电影写实 冒烟问题清单（#339 首轮 / #340 返修 / #341 补镜）

项目：project 20 / episode 8，`genre=xuanhuan_xianxia` + `style_preset=cinematic_film`，16:9，`lifelike=1`，`auto_polish=1`，
`beauty_level=raw`，`transition_fx=fadeblack`，`grid_storyboard=1`。**#341 后 26 镜**，成片 `final_ep8_edit.mp4` **99.49s**。

> **#341 补镜结论（最新）**：韩铎三视图板已按布靴重出；s19 之后插入一镜**血字正面特写**（idx 20，原 20–25 顺移 21–26，
> 配音文件倒序重命名对齐）；成片重渲 99.49s。记录见文末「#341 返修」。
>
> **#340 返修结论**：9 镜 QC fail 已全部逐镜重出并 **pass 100**（s3/s5/s7/s8/s9/s10/s12/s18/s19），s4 也重出（耀斑/握柄/靴子）；
> s11 换 8 步档**实测更差**已回退 4 步；韩铎靴与 s4 耀斑用提示词守卫解决。下面第 17 条起是 #340 的记录。

## #340 返修（2026-12-21）

17. **承接串把上一镜的表情搬进物理镜** — `script_service._carry_state` 的 `_KEEP_V` 含 `blood`，
    于是 s5「拔剑对峙」的提示词里出现 `still blood on lips, eyes burning with determination`
    （来自 s4 的"嘴角溢血、眼神燃起决绝火光"）。新增 `_FACEY`（lips/mouth/eyes/gaze/brows/eyebrows/
    teeth/cheeks/eyelids/expression/stare/glare）与 `_PROPISH`（holding/grip/clutch/carrying/wearing/wet/
    torn/bandage/wrapped/draped/stained）：段内有面部词且无手持/衣物对象 → 丢弃。
18. **`_bind_subject` 不认人名** — `_PRONOUN_RE` 只认 he/she，`Shen Yan is enveloped in dark red qi`、
    `Shen Yan drops vertically` 被当成"无主语的环境事件"，硬塞 `he reacts with a visible startle,
    weight shifting back`（与血气裹身/垂直下坠反向）。加「句中已有角色名」判据；`_reaction_phrase`
    兜底改为返回空串（认不出环境事件就不写）；尾部拼接加 `.rstrip(" ,")`。
19. **`_trim_state` 截断留悬空连词** — s8 被截成 `still both hands grip the sword hilt while dark red`。
    加连词切断表（while/whereas/because/and/with/but/which/that/as，位置 ≥3 词才切）。
20. **体位短语与动作冲突** — s5 拔剑镜写 `running`、s8 半蹲写 `both standing`、s12 跃起抛剑写 `standing`。
    新增 `_posture_ok(phrase, action_en, action_cn)`：standing ↔ 蹲/跪/坠/浮/悬/跃/纵身/拔剑，
    running ↔ 拔剑/对峙/坠落，lying down ↔ stands/squat/hovers；冲突即丢弃。
21. **s19 空镜混人被出成"人抱大木板"** — 拆解给纯道具镜挂了沈砚。清空 `characters_json` /
    `char_looks_json` / `solo_prompts_json`；`_empty_shot_framing(framing, n_people, props)` 在有道具时
    返回 `macro close-up on the object surface, the object fills the frame edge to edge, shallow depth
    of field, the surroundings fall out of focus`。第 5 版 pass（断剑斜插、血字清晰）。
22. **s7 主体缩到画面最左 1/10 高度** — 景别写"全景"但叙事主体是人。改中景 +
    `composition_anchor`：`Shen Yan fills the middle of the frame from the knees up`。第 5 版 pass。
23. **s12「悬浮抛接」画不出来** — 模板的 `the weapon is gripped in the hand of the figure at left,
    the figure at right is empty-handed` 把它写成持械对峙；`hovers` 在单帧里落不了地。
    改 `a broken blade tumbles end over end in mid-air between the two figures, the figure at left has
    just released it with one arm still extended forward, the figure at right reaches up with both hands
    to catch it`；动作改"跃起掷出"；追加 `no green glowing cracks on the walls`。第 7 版 pass。
24. **`detect_panels` 把石台台沿判成分格缝** — s9 双脚踩台沿，缝是贯通全幅的横向硬边
    （y=423/514，md=36.0，cons=0.96，上段亮度~105、下段~20）。`_seam` 加两条过滤：① 缝下 12 行均值 <45
    且缝在中线以下 → 前景遮挡；② 上下各 12 行的行亮度轮廓相关 ≥0.55 → 同一场景。
    本地实测 `detect_panels → {"panels": 1}`，后端重跑 QC pass。
25. **`VIDEO_WF_BY_MODEL` 缺 `vid_h3_turbo8`** — 静默回落 `i2v_wan21_480p.json`，报
    `模板中不存在节点 class_type=MiniMaxH3ImageToVideo`（`comfyui_adapter.py:323`）。补映射 +
    `REF_VIDEO_MODELS` 三元组；新增 `backend/workflows/video_h3_turbo8.json`（steps 8，17 节点同构）。
26. **`fix_era_wear` 把负向清单一起改了** — 第一版把 `no sneakers / no rubber soles / no zippers`
    改写成 `no cloth boots`，同句里既有 `cloth boots` 又有 `no cloth boots`（s7/s12 各 3 次），
    等于"既穿布靴又别穿布靴"。补 `_is_negated()`：命中位置前 18 字符内有 `no/not/without/avoid` 即原样保留。
27. **重组装路径不走 `enforce` 所以守卫补不上** — `rebuild-prompts` 走 `script_service` 另一条组装链，
    s9 出图前 `a foot in a shoe` 没被替换成布靴。在该路径按 `shot_size`/人数/是否有剑手工调
    `shot_guards`，并按 `_premodern` 调 `fix_era_wear`。
28. **韩铎靴子现代工装靴** — 角色 46 `prompt_json.clothing` 的 `black leather boots` 改
    `black cloth boots with wrapped puttees, layered cloth soles`，并逐镜 look_guard 兜底。s4 新版为深色布靴绑腿。
29. **s4 剑尖过曝耀斑 + 剑柄悬掌外** — 追加 `flare_guard`（soft highlight rolloff on metal /
    no clipped white specular hotspot on the blade / no lens flare blob）与握柄句
    （the hand wraps the hilt completely with all five fingers, the pommel sits inside the closed palm）。
    新图耀斑消失、五指控柄，pass 100。
30. **s4 视频接尾帧把半躺的人拉起来** — s4 近景 2 人接 s5 全景 2 人，景别只差一档，旧判据放行，
    i2v 用 4 秒把撑地的沈砚拉到韩铎对面站好、剑也没了。新增 `_GROUNDED_RE`：本镜主体在地面支撑
    （撑地/躺/跪/蹲/crouch/lying/slumped）一律不接尾帧，硬切。三版对比见
    `p20/p20_issue_s4_video_3ver.png`（上=旧有耀斑 / 中=接尾帧崩坏 / 下=新，构图守住且无耀斑）。
31. **s11 换 8 步档：更差，已回退** — 4 步版冷绿→暖橙偏色出现在第 3–4 帧；8 步版**第 2 帧就偏橙、
    末帧脸完全换成另一人**，耗时 28 分钟（4 步的 3.5 倍）。`video_path` 回退 `p20_s11_video_00003__lc.mp4`。
    对比图 `p20/p20_issue_s11_4s_vs_8s.png`（上=4 步 / 下=8 步）。结论：H3 turbo 8 步不做推荐档。

### 返修后验收数据

| 项 | 值 |
|---|---|
| 九镜首帧 | s3 `00003` / s5 `merge_00004` / s7 `00005` / s8 `00004` / s9 `00004` / s10 `00003` / s12 `00007` / s18 `00003` / s19 `00005` —— **9/9 pass 100** |
| s4 首帧 | `merge_00002`（耀斑消失、五指控柄、布靴）pass 100 |
| s4 视频 | `p20_s4_video_00003__lc.mp4`（不接尾帧，构图守住、无火光爆斑） |
| s11 视频 | 回退 `p20_s11_video_00003__lc.mp4`（4 步） |
| 出图次数 | 9 镜 3 轮共 11 次 + s4 1 次；QC 重排 2 次 |
| 成片 | 重渲 `final_ep8_edit.mp4` 97.45s / 2321 帧 / 960×544@24fps / 13.8MB |
| 截图 | 17 张重拍（10 页 + 配置 7 页签），首帧联系表与成片抽帧重拼，新增 3 张对比图 |

---

## #341 返修（2026-12-21）第四轮：角色板重出 + 血字正面特写补镜

32. **韩铎三视图板仍是旧靴（#340 只改了 DB 与逐镜 look_guard，板没重出）** — task 2109 `asset_compose`
    重出角色板，新板 `p20_portrait46_sheet_1978683041.png` 为**深色布靴 + 布绑腿 + 布底**，
    胸像 `p20_portrait46_face_1978683041.png` 同步更新并接管 `face_lock_path`。
33. **s19 断剑血字近看偏笔画化** — 按「纸面文字须单独出正面特写镜」口径，在 s19 之后插入 idx 20 新镜
    （`平视` / `固定` / 2s / `insert_cut` / `task=reveal`），只拍剑身平面，人物三列留空。
    原 s20–s25 顺移为 s21–s26，共计 **26 镜**。
34. **插镜会打乱配音映射** — `shots` 表无音频列，vo 按 idx 拼名。倒序重命名 3 个 mp3
    （21→22、22→23、23→24）后再 `update idx = idx + 1`；EDL 逐条核对 s22/s23/s24 的台词与 vo 文件名一致。
35. **极近特写第二版退步** — 删掉环境、只留剑面的强约束版出成剑横在地上、环境占比更大，
    并带出 `green glowing cracks`（s12 已禁）→ 回退第 1 版 `p20_s20_first_00003_.png`（正面平视、血字满铺、QC pass）。

### #341 后验收数据

| 项 | 值 |
|---|---|
| 镜数 | 26（s1–s26，6 真视频 + 20 静图推镜） |
| 新镜 | s20 血字正面特写 `p20_s20_first_00003_.png`，QC pass |
| 角色板 | 韩铎 `p20_portrait46_sheet_1978683041.png`（布靴绑腿布底） |
| 成片 | `final_ep8_edit.mp4` **99.49s / 2369 帧 / 960×544@24fps / 14.0MB**（+2.04s） |
| 联系表 | 首帧 26 格（1280×1260，全 pass 无红标）、成片 12 格（1600×675，4.15→95.34s） |
| 截图 | assets / storyboard / edit / export 4 张重拍替换 |

### #341 后仍存在的边界

- SDXL 极近特写有构图惯性：写 `fills the frame edge to edge` 仍会把道具"放在地上"并带出环境，做不到满幅微距。
- 血字为拟古字形而非可读汉字句：笔画完整度达标，语义不可读，属模型能力上限。
- 成片时长从 97.45s 变为 99.49s，凡以旧时长写死的脚本（抽帧 `DUR`、对比图时间点）须同步改。

---

## 已修复（代码，#339 首轮）

1. **剧本尾部整块复读** — `script_service._trim_degenerate_tail`：按场次题头 + 24 字归一化指纹从尾部删重复场；
   ep8 剧本 2347 字 → 1476 字，结尾停在 3-3。
2. **剧本题头缺方括号解析 0 场景** — 新增 `_SCENE_RE_LOOSE`（`·内·夜` 变体）+ `_SCENE_HDR_RE`；
   `parse_script` 恢复 2 场。
3. **动作点名角色但 characters 为空** — `shot_consistency.fix_orphan_action` 加「动作以角色名开头 → 补主体」；
   s22 补上沈砚。
4. **槽位重铸缺题材上下文** — `rebuild_slots` 加 `world_ctx`（题材 + 画风 + 「不得写现代器物」）；
   道具年代由「现代都市配历史文物」纠正为 `ancient chinese fantasy`。
5. **道具 category 一律 core** — 槽位说明改为三选一枚举 + 判定口径（核心叙事/角色连接/环境陈设）。
6. **双人镜「谁持武器」反转** — 新增 `_weapon_owner_clause`：中文动作句里武器词向左 30 字取最近人名，
   按 characters 顺序翻成站位词，拼进 layout（`the weapon is gripped in the hand of the figure at right,
   the figure at left is empty-handed`）。P20 s5 原本出现「沈砚举剑指韩铎」（剧情应为韩铎夺剑）。
7. **手部微观词导致构图退化为手部特写** — `_action_short` 新增 `_MICRO_HAND_RE`：
   `index finger tip / fingertips / knuckles / finger joints` → `hand`。
   P20 s1「右手食指指尖按在剑柄上」→ `Shen Yan's right hand presses on the ancient sword hilt`；
   s3 成图只拍手和下巴、头部出画。
8. **玄幻负向词漏现代灯具** — `style_vocab.py` 的 `xuanhuan_xianxia.negative` 追加现代灯具与玻璃碎片词；
   s9 首帧里两盏**玻璃煤油灯**是这条漏网造成的穿帮。
9. **接续尾帧把下一镜的人拉进本镜** — `shot_service._continuation_end_frame` 旧判据「人数差 ≤1」放行了
   单人近景（s1 手捏残片）→ 双人中景（s2），i2v 1.5 秒后整幅重画成双人对峙。改为
   **人数必须完全相等** + **特写不接非特写**。修后全 25 镜只剩 s21→s22（mid→close 推进）会接尾帧。
10. **动作词库把道具名词判成打斗** — `action_vocab._STRIKE_WORDS` 删掉裸 `sword` / `blade` / `knife` / `gun ` 与
    `explode` / `explosion`，只认挥击/命中短语；补中文「拔剑 / 出鞘 / 挥剑 / 劈下 / 斩下 / 挑开」。
    单测 `_t339_test_act.py` 7 例全过。原因：s1 动作「按住断剑剑柄」含 `sword` → 判 strike →
    视频提示词被塞进 "dynamic mid-strike action pose"，i2v 自编了一场挥剑打戏。
11. **hook 拍点强制"身体在运动"** — `script_service.BEAT_TOKENS["hook"]` 的 `body caught mid-motion, eyes locked…`
    改为 `eyes locked on the trigger object, shoulders tight, breath held`，不再预设运动方向。
12. **视频提示词缺主体锁定** — 新增 `physics_guard._CAST_LOCK`，在 `apply_video` 里紧跟 action beats 插入：
    `the same people stay exactly where they are and keep the same pose, face and costume throughout,
    only secondary motion …; no new character enters the frame, no cut`。
13. **局部特写镜不该走 i2v** — `shot_service` 新增 `_LOCAL_CLOSEUP_RE` + `_local_closeup_spec` +
    `generate_shot_video` 早退分支：提示词里出现 `extreme close-up on … hand / cropped at the wrist /
    face and head out of frame`，或 `motion_json` 里 `{"local_closeup": true, "zoom": 0.03}`（人工标记通道）
    → 直接复用 `_still_prop_video` 走 ffmpeg 静图推镜，产物 `__fx.mp4`。P20 命中 s9、s13，s1 手工打标。
14. **EDL canvas 硬编码竖屏** — `edit_edl.build` 原写死 `{"w":544,"h":960}`，剪辑页预览是竖条而成片是横幕。
    改为按 `Project.aspect_ratio` + `h3_long_side` 反算（P20 → 960×540）。
15. **watchdog 误杀后端** — `watchdog.ps1`：`Test-Http` 超时 3s→10s；判死轮数 6→8；强杀前新增
    `Get-RunningTasks`，队列里有 running 就 hold。原因：i2v 跑着时后端首字节拖到 4–8 秒，
    watchdog 连判 6 轮就强杀重启，把跑到 85% 的视频任务标「服务重启导致中断」（s1 因此连废 3 条）。
16. **渲染完成后成片页仍是空态** — `export-status` 只认 `final_ep{eid}.mp4`，而 EDL 渲染写的是
    `final_ep{eid}_edit.mp4`；下载端点却已指向 `_edit`，状态与产物两套口径 → 没有预览、没有下载。
    新增 `_episode_export_paths()` 统一回退解析（`_edit` 优先），状态/成片/混音/SRT 四个端点共用。
    修后 `final_ready / mix_ready / srt_ready` 全 true，成片页出现播放器与 SRT 下载。

## 运维踩坑（非代码，已解决）

- watchdog 由计划任务常驻：每次手动杀后端，它自动拉起新实例 → 启动收尸逻辑把在跑任务标 `interrupted`
  → watchdog 再一条条续跑 → 视频反复中断。解法：放宽 watchdog 判据 + 把重复的 `interrupted` `shot_video`
  任务在 DB 里标 `cancelled`（`_t339_clean_tasks.py`）。
- 资产重出每次新增不同 hash 后缀文件、**旧文件不自动删**，读图前必须确认最新文件名。

## 已记录、本轮未改（能力/素材边界）

> #340 后仍成立的边界已整理到下面「#340 后仍存在的边界」，本节保留 #339 首轮的原始记录。

- **4 步 turbo + 4 秒 i2v 吃不住「人物静止 + 环境在动」的双层语义**：s11 带 `_CAST_LOCK` 重出后构图与人物保住，
  但脸型仍漂、光色由冷绿转为暖橙。结论：这类镜只能走静图推镜，或换全步数档重采样。
  *（#340 实测：换 8 步更差，见第 31 条。）*
- 断剑残片与掌心接触处「刃口穿掌」：`hand_qc` 只数指头，不判握持通透性。
- 韩铎靴子呈现代工装靴轮廓（古装穿帮），来自角色 clothing 槽的 `black leather boots`。
- 双人镜第二人外观未写进 `image_prompt`（合成路线走 solo_prompts，画面正确但文本记录不完整）。
- 场景「废墟室内」先验必补家具：场景 10 三次重出后仍有椅背残留（已把 `no furniture` 前置到 base_prompt 开头）。
- s4 视频剑尖处过曝耀斑。
- **9 镜 QC fail 未返修**：s3 / s5 / s7 / s8 / s9 / s10 / s12 / s18 / s19，问题集中在头部被裁、
  主体反转、头身比失衡（腿过长）、现代灯具残留。 → **#340 已全部返修，9/9 pass**（见第 17–23 条）。
- s25 双人仰视推镜脸型轻微漂移。

### #340 后仍存在的边界

- **8 步档不是解药**：H3 turbo steps 8 的身份漂移比 4 步更快、偏色更早，已从推荐档移除。
- **s10「垂直下坠」单帧画不出来**：首帧只能是"站在石台上双手举剑"，下坠语义靠 i2v 补；
  QC 判据也无法从单帧区分"站"与"正在坠落"。
- **韩铎角色三视图板未重出**：`p20_portrait46_sheet_1682240233.png` 仍是现代工装靴，只有逐镜首帧受
  `look_guard` 保护；后续做角色板一致性对比时会看到这个落差。**（#341 已解决：新板 `p20_portrait46_sheet_1978683041.png` 为布靴绑腿布底）**
- **局部特写进 i2v 仍只能走静图推镜**（`__fx.mp4`），这是模型能力边界，非提示词可解。
- **纸面/血字类道具的字形**仍不稳定：s19 的"血字"近看是笔画化乱码，需正面特写单出一镜才可控。
  **（#341 已补 idx 20 正面特写镜，笔画完整度达标，但仍是拟古字形、语义不可读）**

## 本轮验收数据

| 项 | 值 |
|---|---|
| 拆解 | 25 镜 / 90s（场景 10 废弃剑冢 10 镜 + 场景 11 剑冢禁地 15 镜）；**#341 补镜后 26 镜** |
| 首帧 | 25 张，QC **16 pass / 9 fail**（pass：s1 s2 s4 s6 s11 s13 s14 s15 s16 s17 s20 s21 s22 s23 s24 s25） |
| TTS | 11 句台词 → `p20_e8_sN_voM.mp3` |
| 视频 | 6 镜：s1 `__fx` 静图推镜、s13 `__fx`、s4 / s11 / s17 / s26（原 s25）`__lc`；960×544@24fps |
| EDL | canvas 960×540，**26 clips（6 video + 20 still）** |
| 成片 | `final_ep8_edit.mp4` **99.49s / 2369 帧 / 960×544@24fps / 14.0MB**，11 条字幕，另出 `_mix.mp4` 与 `.srt` |
| 耗时 | 单镜首帧 3–5 分钟（双人 merge 8–10），i2v 单条 5–8 分钟，拆解 20 分钟，静图推镜秒级 |

证据图（`docs/screenshots/`）：`p20_firstframes_sheet.png`（**26 镜**首帧联系表，**#341 已重拼，全 pass 无红标**）、
`p20/p20_final_sheet.png`（成片 12 格抽帧，**#341 已按 99.49s 新成片重拼**）、`p20/p20_issue_s1_video_drift1.png`（尾帧接续崩坏）、
`p20/p20_issue_s1_video_drift2.png`（strike 误判 → 挥剑打戏）、`p20/p20_issue_s11_video_drift.png`（无人锁定 → 蹲马步出掌）、
`p20/p20_issue_s4_video_3ver.png`（s4 视频三版：旧 / 接尾帧崩坏 / 新）、
`p20/p20_issue_s11_4s_vs_8s.png`（s11 四步 vs 八步）、`p20/p20_issue_s12_first_2ver.png`（s12 首帧抛接前后）。