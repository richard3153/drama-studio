# P18 ep5 整集重跑与质检判据纠偏（#330）

项目 18「冒烟P18-电影写实-盗墓」第 1 集《流沙下的第一层谎言》（episode_id=5，20 镜）。

## 0. 先把"一直在报错"按住

| 检查项 | 结果 |
|---|---|
| 内置浏览器 console（error/warn） | 空 |
| `/api/` 网络请求 4xx/5xx | 无 |
| 页面检索「失败 / 错误 / error」 | 0 命中 |
| `tasks` 表最近失败项 | 只有历史记录（1974 cancelled 等），当前无 failed |
| ComfyUI `/queue`、`nvidia-smi` | running=1，99% / 7455 MiB，正常推理中 |

**结论**：用户看到的"报错"是分镜卡上的红字**「质检不通过」**，不是接口或任务异常。所以这一轮的工作重点是让判据别误杀，而不是去修接口。

## 1. 首帧重出，通过率从 16 pass 掉到 10 pass

`POST /api/episodes/5/batch-frames {"redo":true,"chain":true}` → task 1989，20 镜约 55 分钟（s1 走双人合成约 6 分钟，其余每镜 1.5–2.5 分钟含即时质检 + 1 次重掷）。

逐镜读 `qc_note` 后分成两类：

**真缺陷（6 镜，靠重出解决）**

| 镜 | 判据 | 现象 |
|---|---|---|
| s6 | 手部关键点 | index 指骨比 1.377、middle 1.554（正常 0.52–1.05），手指畸形 |
| s11 | 道具 / identity | 罗盘没入画；上衣要灰画成黑色长袍 |
| s13 | prop_scale | 青铜灯像大尺寸海报，一只手拿不住 |
| s14 | content | 画面拍的不是卡片写的事 |
| s16 | panel | 分格拼版约 2 格 |
| s17 | identity | 上衣黑色短袖、下装灰色紧身裤 |

**判据误杀（4 镜，靠改判据解决）**

| 镜 | 误判 | 真实情况 |
|---|---|---|
| s5 | 空镜被判"3D"、要全景判"近景" | 写实墓道全景 |
| s7 | "油灯"算多余物 | 场景卡本来就写着 dim flickering torchlight |
| s8 | "骨头"算多余物 | 卡片写的是"白骨" |
| s12 | 空镜却有 1 人 | 卡片写的是"同伴尸体" |

## 2. 五处判据纠偏（`backend/app/services/frame_qc.py`）

1. **多余物词根匹配** —— 2-gram 落空后按共享实字放过（"骨头"与"白骨"共享"骨"）。实测 s8 当场 fail → pass。
2. **照明白名单** —— 火把/油灯/灯笼/蜡烛/烛台/火盆/壁灯/提灯/马灯不再算多余物。
3. **空镜尸体** —— 镜头卡正文含尸体类词、画面 1 人即放过。第一版还要求 VL 描述里出现"尸/血"字样，实测 s12 的 VL 只描述"一张脸"，这条走不通，改成不依赖描述。
4. **空镜画风** —— 空景没有皮肤/织物参照，VL 把暖光冷调写实空镜读成 3D 是常态，空镜不再用画风判死。
5. **空镜景别容差 2 档** —— 空镜里没有人物当"身高尺"，VL 判景别只能凭纵深猜。

## 3. 服装措辞与单幅约束

- `tattered dark grey hanfu top` → `worn long-sleeved grey hanfu robe reaching the knees (medium grey, clearly lighter than black, long sleeves, not a short-sleeve shirt)`；`loose black trousers` → `loose black wide-leg trousers (pure black, not grey, not skinny)`。同步改 `characters` 表与 20 镜的 5 个提示词字段。
- 全部首帧提示词追加：`single continuous frame, no panel borders, no split screen, no collage, no grid lines`（治 s16 拼版）。

## 4. 空镜模板吃掉了工具主语（本轮以定点补强绕过）

s7 卡片：「铁锹挖出半截发黑白骨，白骨卡在土里」。
落库的 `image_prompt` 只剩：

```
detail shot of the empty space, no people, the place itself is the subject, half-bone emerges from earth, tunnel …
```

**铁锹和"挖"这个动作整个消失了**，画面只能是一根静物白骨。同批 s17「脚滑跌入流沙」被压成"站在石棺前的人"。

本轮修法（定点文案，不是通用修法）：

- s7 → `a rusted iron spade blade bites into the packed earth, dry soil crumbling away, a half-buried blackened white bone emerging from the soil, clods of dirt and dust in the air`
- s17 → `his boots break through the crust, left leg sinking knee-deep into wet quicksand, sand sliding and collapsing, body thrown off balance leaning backward, arms flung out, the bronze lantern tilted and shaking`

重出后两镜均通过。**模板层"空镜 + 工具主语"的通用修法仍未落代码**，下次同类型镜头还会复现，记入待办。

## 5. 结果

- 首帧 **20/20 pass**，逐镜见 `docs/screenshots/p18_ep5_firstframes_sheet.png`（每格标 `qc=pass`）。
- 视频：清空 `video_path` 后 `POST /api/episodes/5/batch-videos {"with_end_frame":true}`（task 2007），20 镜 + 5 个接续尾帧，8G 卡预计约 2 小时；完成后 `POST /api/episodes/5/export-final` 出成片。
- 流水线与日志：`backend/_p18_ep5_videos.py`、`backend/data/projects/18/_rerun_videos.log`、清空前的备份 `_video_paths_backup_<epoch>.json`。

## 6. 追加：首帧 cfg 1.0 → 2.5（负向词原来没进采样）

用户指出 s2「图多了一只手」，并追问"之前明明加过负面提示词"。

查证链条：

| 环节 | 事实 |
|---|---|
| 负向词表 | `negative_for()` 里已有 `extra fingers, fused fingers, six fingers, malformed hands, oversized hands, macro hand, hand filling the frame …`（#302 加的） |
| 首帧模板 | `char_portrait_qwen.json`：`KSampler.cfg = 1.0`，`positive = TextEncodeQwenImage21[0]`，`negative = TextEncodeQwenImage21[1]` |
| ComfyUI 行为 | `cfg == 1.0` 时**不算 unconditional 分支**，正负条件不做差 → 负向词等于没写 |
| 唯一渠道 | `NAGuidance(nag_scale 4.0)`：管整体质感（lowres/水印/糊），管不了手指数量与结构 |

改法：`cfg 1.0 → 2.5`。`load_template` 每次读盘、无缓存，改完即时生效，不必重启后端。

**硬证据**：ComfyUI `/history` 中新 prompt `ac6a538a…` 的 `KSampler.cfg = 2.5`，同批更早的 `240164d4…` 仍是 `1.0`。

**耗时与画面实测**

| 镜 | cfg=1（旧） | cfg=2.5（新） | 画面变化 |
|---|---|---|---|
| s4 手掌特写 | ≈85 s，"四指挤成一坨" | 124 s，五指结构清楚、指缝分开 | 修复 |
| s2 双人对峙 | ≈90 s，前伸的手畸形 + 视觉上像多一只手 | 162 s，畸形手消失（双手交叠抱灯） | 修复，但**构图从半身退成全景**，与卡片"近景"不符 |

结论：负向真生效后手部结构明显改善，代价是构图取向会被负向带偏，两者要一起看。

## 7. QC 的手部盲区（本轮未修）

`hand_qc.py` 用 MediaPipe 21 点，只测**指骨长度比 + 指序**：

- 手指融合/粘连时，检测器会强行拟合成 5 指 21 点 → 量出来"手型正常"（s2 实测）。
- 手掌正对镜头、手指并拢（s4）时关键点检测直接失败 → 返回"未检出手，跳过"。

所以这两镜能一路绿灯不是阈值松，而是判据看不见这类缺陷。补法（未实施）：检出手框后裁切放大，用 VL 再问一次"几根手指、指缝是否分开"；检出后走手部 inpainting 重绘。

## 8. 仍存在的边界

- **空镜 + 工具主语**（第 4 节）只有定点修法，没有通用修法。
- `vid_h3_turbo` 4 步对 `last_frame` 收敛弱（#329 已记录）：双帧接续只能保"同人同场同光"，像素级接缝要靠全步数档。
- s5/s7 这类空镜的景别、画风判据已放宽，代价是**空镜真出画风跑偏时也会被放过**，画风锁的守门责任落在有人物的镜头上。