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