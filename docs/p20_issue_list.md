# P20 玄幻·电影写实 冒烟问题清单（#339）

项目：project 20 / episode 8，`genre=xuanhuan_xianxia` + `style_preset=cinematic_film`，16:9，`lifelike=1`，`auto_polish=1`，
`beauty_level=raw`，`transition_fx=fadeblack`，`grid_storyboard=1`。25 镜 / 90s，成片 `final_ep8_edit.mp4` 97.45s。

## 已修复（代码）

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

- **4 步 turbo + 4 秒 i2v 吃不住「人物静止 + 环境在动」的双层语义**：s11 带 `_CAST_LOCK` 重出后构图与人物保住，
  但脸型仍漂、光色由冷绿转为暖橙。结论：这类镜只能走静图推镜，或换全步数档重采样。
- 断剑残片与掌心接触处「刃口穿掌」：`hand_qc` 只数指头，不判握持通透性。
- 韩铎靴子呈现代工装靴轮廓（古装穿帮），来自角色 clothing 槽的 `black leather boots`。
- 双人镜第二人外观未写进 `image_prompt`（合成路线走 solo_prompts，画面正确但文本记录不完整）。
- 场景「废墟室内」先验必补家具：场景 10 三次重出后仍有椅背残留（已把 `no furniture` 前置到 base_prompt 开头）。
- s4 视频剑尖处过曝耀斑。
- **9 镜 QC fail 未返修**：s3 / s5 / s7 / s8 / s9 / s10 / s12 / s18 / s19，问题集中在头部被裁、
  主体反转、头身比失衡（腿过长）、现代灯具残留。
- s25 双人仰视推镜脸型轻微漂移。

## 本轮验收数据

| 项 | 值 |
|---|---|
| 拆解 | 25 镜 / 90s（场景 10 废弃剑冢 10 镜 + 场景 11 剑冢禁地 15 镜） |
| 首帧 | 25 张，QC **16 pass / 9 fail**（pass：s1 s2 s4 s6 s11 s13 s14 s15 s16 s17 s20 s21 s22 s23 s24 s25） |
| TTS | 11 句台词 → `p20_e8_sN_voM.mp3` |
| 视频 | 6 镜：s1 `__fx` 静图推镜、s13 `__fx`、s4 / s11 / s17 / s25 `__lc`；960×544@24fps |
| EDL | canvas 960×540，25 clips（6 video + 19 still） |
| 成片 | `final_ep8_edit.mp4` 97.45s / 2321 帧 / 960×544@24fps / 13.8MB，11 条字幕，另出 `_mix.mp4` 与 `.srt` |
| 耗时 | 单镜首帧 3–5 分钟（双人 merge 8–10），i2v 单条 5–8 分钟，拆解 20 分钟，静图推镜秒级 |

证据图（`docs/screenshots/`）：`p20_firstframes_sheet.png`（25 镜首帧联系表）、
`p20/p20_final_sheet.png`（成片 12 格抽帧）、`p20/p20_issue_s1_video_drift1.png`（尾帧接续崩坏）、
`p20/p20_issue_s1_video_drift2.png`（strike 误判 → 挥剑打戏）、`p20/p20_issue_s11_video_drift.png`（无人锁定 → 蹲马步出掌）。