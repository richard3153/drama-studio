# 合成图阶段（composition plate）：资产 → 合成图 → 首帧 → 视频

> #361 · 2026-12-23

## 为什么加这一步

原来的首帧是「一轮 Qwen 文生图 + 三类资产当参考图」。参考图只是**条件**，构图、站位、
道具在不在手里，全靠提示词一次到位。出错了没有中间态可审，只能整张重掷（单镜 40s 起，
多人合成更久），而且每次重掷的站位都不一样，接戏很难。

现在拆成两级：

| 级 | 产物 | 干什么 | 落库字段 |
|---|---|---|---|
| ① 合成图 | `p{pid}_s{idx}_comp_*.png` | 把本镜的**角色脸锁/立绘 + 场景锚图 + 道具主图**一起喂进去，先出一张「这个人站在这个场景里、手里拿着这个道具」的基准图 | `shots.composite_path` |
| ② 首帧 | `p{pid}_s{idx}_first_*.png` | 以合成图为 init 做 img2img（**denoise 0.32**），只补细节/修手/统一画风 | `shots.first_frame_path` |

合成图不只是中间缓存：它**可看、可重跑、可审**。一张合成图不满意，重出成本 ~40s，
比重掷首帧便宜得多；首帧不满意也只需在这个已定构图里再精修一轮。

## 调用链

```
资产（角色/场景/道具）
   └─ 合成图  POST /api/shots/{sid}/plate          单镜，body {seed?}
              POST /api/episodes/{eid}/batch-plates 整集，body {redo:false}
   └─ 首帧    POST /api/shots/{sid}/frame {frame_type:"first"}
              → _gen_frame 检测到 composite_path → _qwen_plate_refine(denoise 0.32)
   └─ 视频    i2v（不变）
```

- 前端：分镜页镜头卡「🧩 合成图」（有图后显示 ✓）、批量条「🧩 补合成图」。
- 一键全流程：`full_pipeline` 在首帧之前插入合成图步（只对**缺首帧且 ≤1 个角色**的镜），
  失败不阻塞——首帧会自动退回纯文生图。
- 双人镜**不进**合成图精修：它们走 `_qwen_multi_compose`（先出单人再合成），那条路在
  多人镜上实测更稳，不能被一张合成图顶掉；批量合成图也会跳过这些镜，免得白烧算力。
- 完全向后兼容：`composite_path` 为空的镜，首帧仍走原来的纯文生图。

## 踩到的坑（重要）：正向提示词里的 "no ..." 会被当成名词画出来

第一版合成图（P23 s3 荒野废墟）左右两边长出一整套**货架 + 柜台 + 成排商品**，把废墟
拍成了杂货店。查下来不是参考图串味，而是镜头卡提示词本身带着一串补丁句：

```
..., no shop shelves, no product displays, no store counter, ..., no moon, no bare feet, ...
```

Qwen 只认名词、不认否定。`no shop shelves` 进去，`shop shelves` 出来。同一镜的旧首帧
（`p23_s3_first_00006`）也有同样的桌、椅、门楼，是同一个病。

修法（`_strip_negations`）：合成图与合成图精修这两条路上，先把正向文本里
`no / not / never / without / avoid / excluding` 开头的逗号从句整段删掉，否定的活交给
neg 文本（`_PLATE_NEG` 里已补齐 `shop shelves / store shelves / product display /
shop counter / market stall / furniture in the foreground`）。`_PLATE_CLAUSE` 也改成纯正向
描述，不再写 `no collage, no text` 之类。

实测同一镜同 seed 区间重出：新合成图干净，废墟归废墟、剑在手里、人站在环境里，
首帧精修后构图完全一致，只多了火盆与手部细节。

## 参数与判据

- `denoise 0.32`：0.55（模板默认）会重画构图，等于白做合成图；0.25 以下只降噪、
  手和边缘修不动。0.32 只让模型在已定构图里补细节。
- 合成图分辨率跟首帧一致（`_frame_res` → `_qwen_hires`，短边 1344 档）。
- 参考图上限 4 张，顺序固定 **角色 → 场景 → 道具**（`_look_tokens` 里写死
  "the same … as image_1 and image_2"，角色必须排最前）。
- sidecar `*.meta.json` 的 `kind="shot_composite"`，记录 refs / seed / model_key；
  `AssetImage.kind="shot_composite"` 进资产库。
- 想临时关掉精修：任务参数 `plate_refine: false`。

## 已知限制

- 景别服从度仍靠提示词：s3 要全景，合成图给的是"人偏大"的构图（QC 量测占高 71%），
  精修会把这个构图**继承下去**。这是合成图的本质（锁构图），要改景别得先改合成图。
- P23 这个项目的风格锁是 2D 动画，而镜头卡提示词自带 "semi-realistic / thick painterly
  brushwork"，QC 判 `style` 不一致——这是项目级风格冲突，与合成图无关，另案处理。

## 景别硬约束：合成图是"锁构图"的，所以景别必须在合成图这一层定死

**问题**：s3 的卡写「全景」，但合成图给的是"人占画高 71%"的构图，首帧 img2img（denoise 0.32）
原样继承——改首帧提示词没用，因为构图已经被合成图锁死。用户口径：「景别是合成图锁死的」。

**修法**：`_plate_size_clause(shot) -> (正向句, 附加 neg)`，按 `shot_size` 分四档：

| 档 | 正向要写死的 | 附加 neg |
|---|---|---|
| 远景/全景 | `wide establishing shot / extreme long shot / camera pulled far back / horizon at middle / ground plane takes bottom half / figure about one quarter of frame height / stands in lower third / small lone figure dwarfed by the location` | `close-up, portrait, large face, figure filling the frame, cropped legs, tight framing, medium shot, half body, upper body only, zoomed in` |
| 中景 | knees up、约半幅 | 同上裁剪类 |
| 近景 | chest up、约 2/3 幅 | 全身类 |
| 特写 | subject fills frame、浅景深 | 全景类 |

`_plate_prompt` 先 `_split_negations` 抠否定，再过 `_force_style_head`，然后把景别句
**插到第 3 段 + 尾部再重复一次**（头尾双钉），最后接 `_PLATE_CLAUSE`。

**实测（P23 s3，同一镜连出 4 版）**：仅清洗 71% → 景别句只放尾部 62% → 头尾双钉 + 强 neg
**49%**（画面最干净，采用）→ 再加 "extreme long shot/wide-angle lens" 53% 且云海回涌（弃）。

**结论**：纯文本对 Qwen 的景别控制大约在 50% 附近到平台期，压不到「人占高 ≤1/3」。剩余拉力
来自 `image_1` 那张胸像特写（`*portrait55*face*`）；`_outfit_ref_for` 想按
`*front*{版本hash}*.png` 反查全身立绘，但 P23 的立绘命名是 `p23_view_front_00001..4.png`
（无版本 hash），反查不到，未强行改映射。要更小的比例，下一步得换成"全景优先喂全身立绘"或
把构图交给 previz 深度控制，不是再加形容词。

## 旧合成图不丢：进候选区，并且可以和底图互换

`compose_shot_plate` 覆盖 `composite_path` 之前，把旧路径以
`{kind:"plate", verdict:"plate", score:0, note:"旧合成图（上一版，无景别硬约束）"}`
插到 `candidates_json` 首位。前端候选条对 `kind==='plate'` 显示「合成底图」，
`POST /api/shots/{sid}/select-candidate` 命中 plate 候选时不是换首帧、而是**换底图**：
把该路径写成 `composite_path`，新底图移出候选、旧底图放回候选（互换语义），
返回 `{"composite": path}`。这样"重出一版更好/更差"可以来回对照，不再是一次性覆盖。

## 否定从句搬移（#361②）不只在合成图，已扩到普通首帧主通道

`_strip_negations`（只删）升级为 `_split_negations(text) -> (干净正文, 待否名词列表)`：
删掉会把真判据一起丢掉（`no sea of clouds` / `no moon` / `not anime cel shading`），
所以改成**搬进 neg**。接入四处：

1. `_qwen_frame`（主通道，用户点名）：`key object→main subject` 清洗之后立即搬，
   日志 `[#361] sN 正向剔除 N 条否定从句 → neg`。该函数后续所有 `neg = …` 都是追加式，
   不会被覆盖。
2. `_qwen_multi_compose`（双人镜单人图）：出单人前对 `p` 同样搬。
3. `_qwen_plate_refine`：搬 + 追加景别句 + `_PLATE_CLAUSE`。
4. `_plate_prompt`：搬 + 景别双钉。

**两个必须留的闸**：

- **含人物词的从句，在有人物的镜头里直接丢弃**（`people_present=True`）。P23 s5 的卡明明是
  人物特写，提示词里却带着 `no person in frame`（空镜守卫误伤）：留着→画出多余的人，搬进 neg
  →把主角一起否掉。两头都不能去，只能丢。日志 `[#361] 丢弃误伤从句：no person in frame`。
- 短于 3 字符、或只剩 `person/people` 的空壳从句不入 neg。

**实测**：s5（特写）搬走 14 条、s3（全景）搬走 14 条，全部是 `no shelves / no moon /
no extra limbs` 这类真否定，没有一条正向要求被误搬；`_qwen_frame` 内后续 `neg` 赋值逐条核对
均为追加（`_empty_neg` / `_PANEL_NEG` 分支），不会被覆盖。
