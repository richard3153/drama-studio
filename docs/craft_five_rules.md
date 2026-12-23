# 五条制作硬规矩（#364）

用户 2026-12-23 口径：**锁空间 / 稳走位 / 零色偏 / 省成本 / 声画合一**。
这一版把五条从"导演的经验"落成了代码里的**判据 + 通道 + 开关**，落在
`backend/app/services/craft_rules.py`，并接进资产、分镜、视频、剪辑四个环节。

| # | 规矩 | 一句话 | 代码入口 |
|---|---|---|---|
| ① | 锁空间 | 每个场景出三张**空景定标**（正面 / 左前 45° / 右反打），分镜按机位取对应那张当环境参考 | `craft_rules.pick_scene_angle` + `asset_service.generate_scene_angles` |
| ② | 稳走位 | 同场同人同景别带的相邻镜归成"长镜头组"，能一镜到底就不硬切 | `craft_rules.take_groups` / `TAKE_CLAUSE` |
| ③ | 零色偏 | 下一镜从上一镜末尾"最清晰的 3~5 帧"续写；成片段与段之间按参考帧做逐通道色差校正 | `tail_frames` / `relay_start_frame` / `color_lut_for_clips` |
| ④ | 省成本 | 只把瑕疵那一小块（默认 5% 面积）裁出来重画，羽化贴回，其余像素原样保留 | `craft_rules.retouch` + `POST /api/shots/{id}/retouch` |
| ⑤ | 声画合一 | 整集固定一套锚点措辞（风格/空间/人物/道具）+ 每镜前 5 秒原生音轨按母带电平保留 | `anchor_lexicon` / `anchor_clause` / `native_master_af` |

## ① 锁空间：三空景定标

**问题**：一个场景只产出一张主视角锚图，25 个镜头全拿它当环境参考。反打镜（机位在房间
对面往回拍）拿着"正面照"去参考，只能靠文字猜"门在哪面墙"——于是同一个房间每换一次机位
就换一次建筑（P24 画室连续两轮长出粗石柱就是这么来的）。

**做法**：
- `POST /api/scenes/{sid}/angles`：出三张干净空景（**绝对无人**，负向压掉 silhouette /
  mannequin），三张共用同一组 seed（同 group 场景同 seed），家具/墙色/灯具因此对得上。
- 索引落在 `data/projects/<pid>/assets/p<pid>_scene<eid>_angles.json`，记录角度→文件。
- 分镜端 `_scene_ref` 优先按镜头卡 `camera_angle` 取对应角度：
  `反打/过肩/reverse` → `reverse`；`侧/45°/three-quarter` → `left45`；其余 → `front`。
- `POST /api/episodes/{eid}/scene-angles` 可整集补齐（已齐的场景跳过）。

**角度提示词的三句硬约束**（`_ANGLE_CLAUSE`）：机位高度 1.55m 平视、24mm 广角、
"同一个房间、同一套家具、同一面墙色"，反打还额外要求"原本在正面的门和前景家具现在从背面看"。

## ② 稳走位：长镜头组

`take_groups(shots, max_take_sec=12)` 的合并条件（四条全中才并组）：
同 `scene_name`、人物集合**完全相同**、景别带相差 ≤1 档、累计时长 ≤12s，
且本镜不是"低位/地面姿态"（躺/蹲/跪/坐地 → 起身的转场最容易崩，这里宁可切）。

并组的意义不在"少几个镜头"，而在给 ③ 一个许可：**只有同组内的镜才允许续写接力**。
跨场、换人、景别跳档的镜仍走硬切——切本来就是剪辑语言，硬接会把 A 的脸拉到 B 身上。

## ③ 零色偏：尾段续拍接力

两条独立通道，互不依赖：

1. **续写（生成侧）**：`generate_shot_video` 里，若本镜属于上一镜的长镜头组
   （`relay_start_frame` 判定通过），起点图不是本镜首帧，而是**上一镜视频末尾抽出的
   3 张最清晰帧里的最后一张**。
   - 抽帧：`-sseof -0.45` 取结尾 0.45s 内的帧，拉普拉斯方差筛清晰度，
     同时踢掉"接近全黑/全白"的帧（淡出尾帧不能当起点）；
   - 达到最高分 70% 的都算清晰帧，取其中**最靠后**的几张（越靠后接缝越连续）。
   - 关掉：任务参数 `{"no_relay": true}`。
2. **色差校正（成片侧）**：`edit_render` 逐段 conform 时，同场相邻段拿上一段末帧当参考，
   算一条逐通道 `lutrgb`（均值/方差对齐的线性近似，强度 0.7，增益夹在 0.85~1.18、
   偏置夹在 ±26），挂在**调色档位之前**——先校素材偏色，再上风格色，顺序反过来会把
   风格色当素材偏差抹掉。

## ④ 省成本：局部精修

旧路是"整图重出"：80s/张，而且画面里没问题的 95% 也会被重画（换脸、换家具、换光位）。
新路只改框内：

```
POST /api/shots/{id}/retouch
{"target":"frame", "box":[0.40,0.62,0.60,0.74], "prompt":"a slim black pen ...", "denoise":0.32}
```

- 框按**归一化**给，默认画面中下 5% 面积；
- 裁框时留 35% 边距（只给框本身，模型不知道自己画的是什么），缩到 16 倍数、长边 ≤1024；
- Qwen `char_qwen_img2img` 跑 denoise 0.32（0.15~0.45 之间夹住）；
- 贴回时只在**框内**用羽化遮罩，框外像素一个都不动；
- 产物 `p<pid>_s<idx>_<frame|comp>_rt_NN_.png` 版本自增，`apply=true` 时直接写回
  `shots.first_frame_path` / `composite_path`，旧图仍在磁盘上可回退。
- 侧车 `.meta.json` 记了 box、crop、面积比、denoise、prompt，便于复现。

## ⑤ 声画合一：锚点词库 + 5 秒原声母带

**锚点词库**（`data/projects/<pid>/anchor_lexicon.json`）：
`build_anchor_lexicon` 从资产库抽一套**整集固定**的英文措辞——
风格锁（`style_lock_for("shot", preset)`）、每个空间的固定陈设句（space/elements/material/light）、
每个角色的外观句（base_prompt/description）、每个道具的外观句（subject/description）。
合成图组装时（`_plate_prompt`）按本镜的场/人/道具取对应条目注入前三段。

为什么必须"同一句"：模型是按措辞理解空间的。同一间画室一会儿写"studio"一会儿写"画室"，
它两次理解的空间不是同一个；措辞固定下来，漂移面就少一大块。改了资产描述之后
`POST /api/projects/{pid}/anchor-lexicon` 重建一次即可。

**5 秒原声母带**：`_conform_audio` 里在 loudnorm 之后挂音量包络——
每镜前 5 秒原生音轨保持 0dB（脚步、衣料、呼吸、环境底噪都在这一段里），
第 5 秒后降到 -5dB（`0.5623` 线性），把中后段让给 BGM/配音/音效。
不做这条时，混音把整条 env 轨与 BGM 拉平，动作声全被音乐盖掉，"声画两张皮"。

## 开关与回退

| 想关掉 | 怎么关 |
|---|---|
| 续写接力 | 视频任务参数 `no_relay: true`（或 `relay: false`） |
| 三空景 | 不调 `/scenes/{id}/angles`，`_scene_ref` 自动回落到原锚图 |
| 色差校正 | 删除 `edit_render` 里 `color_lut_for_clips` 那段（只影响同场相邻段） |
| 5 秒母带 | 注释 `_conform_audio` 里 `native_master_af()` 那一行 |
| 锚点注入 | 删 `anchor_lexicon.json` 或注释 `_plate_prompt` 末尾的注入块 |

## 验证记录（2026-12-23）

- 模块编译 + 导入通过；`angle_of('右反打 over the shoulder')` → `reverse`，
  `angle_of('左前45度')` → `left45`（中文/英文写法都能认）。
- 锚点词库实建（P24）：1 条风格锁、6 个空间、4 个角色、8 个道具，落盘 `anchor_lexicon.json`。
- `tail_frames` 对 `p23_s1_video_00001__lc.mp4` 抽出末尾 3 张清晰帧（f_04/f_05/f_06）。
- `color_lut` 产出可执行式子 `lutrgb=r='clip(val*0.8553-17.53,0,255)'…`，ffmpeg 实跑通过。
- `native_master_af()` 包络 + loudnorm 组合在 6 秒音频上实跑通过。
- `take_groups`（P24 ep12，25 镜）：归成 **18 个长镜头组**，可折叠的连续段例如
  `[1,2,3]`（画室）、`[6,7]`（画室门口）、`[9,10]`、`[12,13]`（画室中央/角落）。
- `relay_start_frame`：P24 ep12 尚无成片视频，按设计返回不可接力（0 条）——
  判据顺序正确（缺"上一镜视频"就先退出），等视频跑起来才会命中。

## 实跑结果（2026-12-23 23:0x，显卡恢复后补跑）

**④ 局部精修 —— 通过。** `POST /api/shots/175/retouch`（框 0.34/0.46/0.66/0.72，denoise 0.32）：
产物 `p24_s9_first_rt_02_.png`（768×1344）。逐像素对比原合成图 `p24_s9_comp_00006_.png`：
差集 bbox `(261,618,507,968)` = **8.34% 画幅**，**框外不同像素 0**（全量 768×1344 扫描）。
> 第一版（`_rt_01_`）没过：差集 15.4%、框外还有零星像素被改——原因是羽化直接模糊矩形，
> alpha 洇到框外。改成「模糊后乘一张硬框」，alpha 在边界从 0 起坡、框外恒 0，才真正做到"只改 5%~8%"。

**① 三空景 —— 通过（反打返工两次）。** `POST /api/scenes/21/angles` 出三张
`p24_scene21_angle_{front,left45,reverse}_0000N_.png`：三张都是干净空景（无人、现代画室、
混凝土顶、轨道灯、画架/梯子/调色盘仍在原位），左前 45° 明显换了机位。**反打前两版不合格**：
和正面几乎同一版（落地窗仍在背景、门在左侧）。两次修正后才对：
1. 反打正向改写成 180° 转身句（"镜头背对窗、窗在镜头背后、正前方是进门那面墙"）；
2. 反打**不共用 seed**（`seed+9176`，`_run_board_parts` 的 job 支持第 6 项单独 seed）——
   同 seed 会把同一版潜空间布局复用到反打；
3. 反打**把设定里窗/夜景的分句整段摘掉**（`craft_rules.strip_window_segments`）+ 补
   `REVERSE_WALL_CLAUSE`（正前方是素墙 + 门 + 挂衣钩、无玻璃），负向再压
   `big window wall / floor-to-ceiling window / city skyline through glass`。
   第三版 `_00004_`：正前方是带门的素墙、门窗都在侧墙，家具/色调与正面同源 —— 是同一间屋的反打。

**人工验收口径**：空景里不能有人；反打的背景墙必须是**没有窗的那面**；家具位置随角度变化。

## 环境侧踩坑（会导致任务假死，已在队列层见过）

- ComfyUI 每次提交 Qwen 就整体重启时，日志是 `任务已从 ComfyUI 队列消失`，
  `_comfy_boot.log` 记 `Initial CUDA memory: 2.54GB free / 8.00GB total`（提交瞬间只剩 2.5G）；
- 这台 8G 卡上同时挂着 30 个带 GPU 上下文的进程（浏览器/客户端都算），空载只剩 1~2G，
  Qwen（unet int8 + qwen3vl-8b clip）一加载就崩；
- **假死**：ComfyUI 中途重启时，卡在「首帧质检（视觉模型对照镜头卡）」的整集批次
  会一直停在 5%、ComfyUI 队列却已空 —— 这种任务要手动 cancel，否则一直占着 GPU 串行锁
  （本轮 task 2456 就是这样，cancel 之后 retouch 立刻跑通）。
- ComfyUI 冷启动 7~14 分钟，起来前提交都会报 `All connection attempts failed`（任务记为 interrupted，可 retry）。

## 待验证项

1. 整集跑一轮后：同场相邻镜的色差（首帧平均 LAB 差）应显著低于上一版；
2. ③ 续写接力要有真实相邻视频才命中（P24 ep12 目前 0 条视频）。