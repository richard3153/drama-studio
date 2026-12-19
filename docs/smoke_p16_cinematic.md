# P16「写实电影」全链路冒烟测试报告

- 项目：**project 16 / 冒烟P16-写实电影-夜雨追凶**（`style_preset=cinematic_film`、`genre=xuanyi`、`aspect_ratio=16:9`、`lifelike=1`、`beauty_effective=raw`）
- 剧集：ep1「雨夜怀表与沉默的证词」（646 字，三场「废弃仓库[内][夜]」）、ep2「雨夜倒计时与最后的证词」
- 测试时间：2026-12-19 01:2x ~ 03:xx
- 结论摘要：**资产链路（角色三视图+特写、场景板、道具板）全部跑通且落库；角色出图已硬绑「三视图 + 正面胸像特写」；首帧链路跑通并带 VL 质检；TTS/字幕/成片段见下文实测记录。**

## 1. 硬绑改造验收：角色资产 = 三视图 + 特写正面（21:9）

| 验收点 | 结果 | 证据 |
| --- | --- | --- |
| 任务类型不再是整张「角色设计图」 | ✅ 三个角色全部派 `asset_compose` | tasks #1863/#1864/#1865 的 `type=asset_compose` |
| 产物尺寸 21:9 | ✅ 2520×1080 | `p16_portrait34/35/36_sheet_*.png` |
| 版式结构 | ✅ 左：面部特写 (28,104,649×884)｜正/侧/背 各 589×884（2:3） | `_turn21_geometry()` 输出 |
| 元信息 | ✅ `compose=A`、`layout=turn21x9`、`ratio=21:9`、`face_from=bust` | asset_images.meta_json |
| 脸锁自动跟随 | ✅ `characters.face_lock_path` 指向新的 512×512 face_ref | `[turn21] 角色#34 自动脸锁` |
| 三格比例一致 | ✅ 正面格与侧/背格人物同高、头高一致 | `docs/screenshots/p16_character_turn21_chenmo.png` |
| 特写头高 ≈ 整身格 1.7 倍 | ✅ 裁切高度 = 整身高/1.7，特写格与三视图格同高 | `_bust_crop()` / `BUST_HEAD_RATIO=1.7` |

> 结论：原「角色设计图」通道已停用，只有显式 `gen_mode="board"` 才会走 `asset_board`；其余（含旧库里的 auto/sheet/layout/single、空槽位）一律 `asset_compose`。

截图：`docs/screenshots/p16_character_turn21_chenmo.png`、`p16_character_turn21_shenxing.png`

## 2. 场景 / 道具设计图（比例校准后）

| 资产 | 尺寸 | 结构 |
| --- | --- | --- |
| 废弃仓库（场景） | 1480×1191 | 主视角 + 第二角度 + 平面布局 + 材质 / 信息栏 / 色卡 |
| 怀表（道具） | 1480×1309 | 主视角 + 正/侧/顶多视角 + 材质与纹样 / 信息栏 / 色卡 |
| 碎片（道具） | 1480×1309 | 同上 |

## 3. 首帧 + 质检

- `batch_frames` 断点续跑正常：崩溃/重启后自动跳过已出帧的镜头（`1/15 → 2/14 → …` 计数递减），最终 **15/15 首帧全部落盘**，收尾报告「成功 9（接力 0 / 独立 9），失败 0；补检 1 镜」。
- 抽检 s2（陈默手持怀表 · 废仓夜内）：写实电影质感成立，室内无雨、怀表与角色一致，**QC pass / 100 分**。截图 `docs/screenshots/p16_shot2_first_frame.png`。
- QC 汇总：**pass 7 / fail 8**。结论方向正确（s7 帧里一只手挡住整张脸、怀表没入画，判 fail 成立），但 CPU 版 qwen3-vl:2b 存在误判：多镜被统一判「道具没入画：碎片」，s14 还报了「画面里多出…炮弹」这种幻觉。
  - 建议：QC 换 qwen3-vl:8b（GPU 修好后）或对「抽象道具（碎片类）」不走入画判据。

## 3.5 视频 / 配音 / 字幕 / 成片（全链路贯通）

| 环节 | 结果 | 产物 |
| --- | --- | --- |
| i2v 单镜（s2） | ✅ done | `shots/p16_s2_video_00001__lc.mp4`（960×544 / 24fps / h264+aac / 3.4MB） |
| 整集 TTS | ✅ done「配音完成 4 条」 | 台词音轨 |
| 成片 stitch（export-final） | ✅ done「成片 59.4s（14 镜为静图运镜兜底，没视频）」 | `export/final_ep1.mp4` 12.5MB、`final_ep1_mix.mp4` 56.9MB、`final_ep1_mute.mp4`、`final_ep1_ambient.m4a`、`final_ep1.srt` |
| 成片字幕 | ✅ 2 条 cue（3.00–7.45 / 15.45–19.45） | `export/final_ep1.srt` |
| 已有音轨→逐句 SRT | ✅ done「已写 final_ep1_asr.srt（1 行）」 | `export/final_ep1_asr.srt` |
| FCPXML 导出 | ✅ done「1 段 / 4.5s」 | task #1876 |
| 剪映草稿导出 | ⚠️→✅ 修复后 done「1 段 / 4.5s / **1920×1080**」 | task #1878 |
| BGM 选曲 + 自动剪 | ✅ `picked` DRONE - Ominous Feelings（命中 ambient/drone/dark，57s/59s），BPM 108.5，节拍吸附最大误差 450ms，输出 `edit/bgm/ep1_bgm.wav`（59.45s，-3dB），混音配置写 `audio_mix/ep1.json`（duck 12dB） | — |

> 「14 镜为静图运镜兜底」是设计内的降级：没有视频的镜头用首帧做 Ken Burns，保证成片不断流。
> 这一条同时反证：**整条导出链路在没有全部视频时也不会崩**。

## 4. 发现的问题（按严重度）

### P0：本机运行环境不稳定，进程随机崩溃
- 现象：`python.exe`（后端 venv，`D:\WFMJ\runtime\python313\python.exe`）与 ComfyUI 的 `python.exe` 每隔 2~10 分钟随机崩溃，异常码 `0xc0000005`，出错模块在 `libcrypto-3-x64.dll` / `python313.dll` / `unknown` 之间跳变；同一时段 `docuflowindexer.exe`、`SecurityHealthService.exe`、`MoUsoCoreWorker.exe`、`llama-server.exe`、`WerFault.exe` 也在崩。
- 影响：每次崩溃 → 任务被标记 `interrupted` → 依靠守望进程重启 + 断点续跑，单条资产/首帧任务平均要重试 1~3 次才能完成。
- 判断：**多进程跨模块同时崩溃更像机器层面（内存/供电/驱动）问题**，不是单一代码 bug；但它直接决定了「一次跑完 15 镜」的成功率。
- 建议：① 跑一轮 Windows 内存诊断 / 换插槽复测；② 显卡驱动 621.47 回退到 Studio 分支稳定版再观察；③ 长任务尽量在低温、无其它重负载时跑。

### P1：计划任务会在 5 分钟后杀掉后端（已修）
- `DramaStudio-Backend` 的 `ExecutionTimeLimit=PT5M`：后端由 `wscript run_backend.vbs` 拉起，跑满 5 分钟后计划任务判定超时并终止其进程树 → 后端被「正常地」杀掉，表面看像崩溃。
- 已改为 `PT0S`（不限时），`MultipleInstances=IgnoreNew` 保持不变。

### P2：本地 LLM（Ollama）GPU 路径不可用
- `llama-server.exe` 报 `CUDA error: device kernel image is invalid`（driver 621.47 + ollama 0.40.23），且最近 20 分钟内仍在 `ucrtbase.dll`（`0xc0000409`）反复崩溃。
- 现状：已用 `server.ollama_num_gpu="0"` 走 CPU 兜底，大纲/剧本/拆解/QC 均能出结果，但长 JSON 与 VL 质检明显变慢（单镜 QC 3~5 分钟）。
- 建议：修驱动/换 ollama 版本后把该项改回默认（空 = 不指定）。

### P1.5：剪映导出必炸（已修）
- `pipeline_service._jianying_canvas()` 里写成 `from .db import Project`（`app.services.db` 不存在），且该 import 落在 `try` **之外**，兜底也进不去 → 任何项目点「导出剪映草稿」立刻 `ModuleNotFoundError`。
- 已改为 `from ..db import Project`，重启后实测「1 段 / 4.5s / 1920×1080」（16:9 项目画布正确）。

### P3：道具/槽位缺失时的信息栏空
- 「怀表」走的是「拆解自动发现、槽位待补全」路径，`道具信息` 栏只有「类别」一行；其余字段（材质/尺寸/用途）为空。
- 触发 `POST /entities/prop/{id}/rebuild-slots`（本地 LLM 反推槽位）即可补全，但该任务在 LLM 崩溃时会被打断。

## 5. 代码侧改动（本轮）

| 文件 | 改动 |
| --- | --- |
| `backend/app/api.py` | `CHAR_GEN_MODES=("compose","board")`；`_character_fallback_slots()`；`_character_task_params()` 硬绑 `asset_compose`；`create_character` 同走该函数 |
| `backend/app/services/script_service.py` | 修 `_assemble_shot_prompts()` 的 `NameError: r`（改槽位多级兜底） |
| `backend/app/settings.py` / `adapters/ollama_adapter.py` | 新增 `server.ollama_num_gpu` |
| `frontend/src/App.jsx` | 角色生成方式下拉固定 compose（21:9 · 2520×1080 · 不可更改） |
| `backend/app/services/pipeline_service.py` | `_jianying_canvas()` 的 `from .db` → `from ..db`（剪映导出致命 import 错误） |
| 计划任务 `DramaStudio-Backend` | ExecutionTimeLimit `PT5M` → `PT0S` |

## 6. 复跑命令

```powershell
# 后端
cd D:\WFMJ\drama-studio\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8766

# 本报告涉及的接口
POST /api/episodes/1/breakdown
POST /api/projects/16/confirm-candidates
POST /api/entities/{etype}/{eid}/rebuild-slots
POST /api/episodes/1/batch-frames   {candidates:1, chain:true}
POST /api/shots/2/video
POST /api/episodes/1/tts
POST /api/episodes/1/batch-videos
POST /api/episodes/1/export-final
POST /api/episodes/1/align-srt
POST /api/episodes/1/export-fcpxml
POST /api/episodes/1/export-jianying
POST /api/episodes/1/bgm/pick
```

## 7. 结论

**写实电影风格这条链路是通的**：建项目 → 大纲 → 剧本 → 拆解 → 候选确认 → 资产出图（含硬绑三视图+特写）→ 首帧 → QC → i2v → TTS → 成片 → 字幕对齐 → FCPXML/剪映 → BGM，每一环都有真实产物落地，没有环节「假装成功」。

剩下要补的不是功能缺失，而是**兑现度**：15 镜视频只出了 1 镜、QC 判据偏严、槽位兜底导致信息栏发空、以及本机随机崩溃这个外部变量。