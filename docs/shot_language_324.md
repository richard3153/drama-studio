# #324 逐秒叙事 / 施法编排 / 动作分层 / 运动模糊 / 自发光分层

用户要求（2026-12-19，P17 ep3 验收之后）：

1. 叙事逻辑一定按秒拆解，让 AI 知道每一秒干什么；
2. 人物动作明确写出施法具体动作；
3. 动作避免层次感单一；
4. 增加 Motion Blur 运动模糊，采样还原轨迹拖影与粒子扩散；
5. 增加 Massive 自发光分层渲染，精准管控核心与边缘弥散。

实现位置：`backend/app/services/shot_language.py`（新模块），由 `script_service` 在
**拆解**与 **rebuild** 两条链路的视频提示词组装处调用，图像提示词不动。

## 1. 逐秒时间轴（替代"最多 4 拍按字数分时长"）

旧行为：`continuity.beats_text()` 把动作切成最多 4 拍、按文本长度分时长，
5 秒以上的镜头会出现"一拍三秒"，模型拿到的是一段话而不是时间表。

新行为：`second_timeline(beats, duration)` 输出**每秒一条**：

```
[0s-1s] Xiao Man closes her palms;
[1s-2s] a warm white dot the size of rice grains floats in her center;
[2s-3s] the same motion keeps developing, no pause;
[3s-4s] the motion lands and settles on the new mark
```

规则：

- 一秒一拍是基线；拍数多于秒数时**合并拍**（不是改秒数）；
- 一拍占多秒时按分句铺开（一句一秒），分句不够才补"续行/落定"短句；
- 静势拍（trigger/aftermath 且无快速动作词）补的是「holds the pose, only breath,
  cloth and light keep moving」，动作拍补的是「keeps developing」——补秒不许写空话；
- 超过 10 段时尾部合并，避免挤占 token 预算。

**踩坑（记下来）**：首版把"秒数并进前一拍"来实现合并，可合并后总秒数守恒
（1+1=2），`while sum(alloc) > dur` 永远不成立 → 死循环，进程卡在
`_alloc_seconds` 的 while 行。用 `faulthandler.dump_traceback_later()` 才定位；
修法是合并**拍**、不是合并秒。

## 2. 施法具体动作（把"他施了个法"变成三秒三步）

`concretize_beats()` 检测施法词（casts a spell / spell / mudra / seal / talisman /
sigil / rune / 施法 / 掐诀 / 结印 / 画符 / 念咒 / 引气 / 催动 …），把那一拍**拆成步骤拍**：

| 秒 | 拍 |
|---|---|
| 1s | the finger seal forms: index and middle finger press together into a sword-seal, the thumb locks the little finger down |
| 2s | the wrist snaps outward and the palm turns to face the target at chest height |
| 3s | the arm pushes from the chest to shoulder height, elbow still soft, weight shifting onto the front foot, shoulders rotating a quarter turn with the palm |
| 4s | the gesture holds and the light answers at the point it aims at（+ 原拍文本） |

时长 4 秒左右时压成三步（掐诀 / 翻掌+推掌 / 落点），保证一秒一个具体动作。

## 3. 动作分层（主 + 次两路同时可见）

`secondary_seg()`：有人物的镜头固定追加一层**次级动作与跟随**——
衣袖/袍摆滞半拍甩回、碎发迟落、灯穗与垂布被同一次动作带起，
并要求"次级动作与主动作在同一秒内同时可见"。空镜不加（空镜的次级动作是风与粒子）。

## 4. Motion Blur（受控、只糊动的部件）

`motion_blur_seg()` 的文案：

> controlled motion blur only on the moving parts: a 180-degree shutter look, short trails
> drag behind hands, sleeves and flying particles, the face and the still
> background stay pin-sharp, no full-frame smear

**门控**：只有动作/音效/节拍里出现快速动作词（flick/snap/throw/burst、猛/甩/抛/掷）
或带拖影的东西（手、袖、发、粒子、火星、雪、雨、尘、烟雾）才加。
这是 #202 的教训：`fast` 一类词无门控地写会变成整屏拖影。

## 5. Massive 式自发光分层

`emissive_seg()` 的文案：

> self-illumination is layered like a Massive render pass: a blown-out white-hot core
> inside the light, an amber mid-glow around it, a soft haze falloff at the outer edge,
> bloom clipped to the light source itself, the glow never washes over skin pores or
> fabric weave

**门控**：光位/动作/道具/特效/氛围里出现灯、火、焰、光、烛、月、符、灵光这类词才加。
这条把"核心过热白 → 中层暖光 → 边缘弥散"三段写死，同时禁止 bloom 糊到皮肤与布纹上。

## 6. 实测（P17 ep3，18 镜，rebuild 后）

| 项 | 结果 |
|---|---|
| 逐秒段数 | 每镜 4–5 段（与 duration 对齐），不再出现"一拍三秒" |
| 次级动作 | 13 镜命中（5 个道具/空镜按门控跳过） |
| 运动模糊 | 4 镜命中（S1 雪、S5/S7/S8 有快速动作或粒子） |
| 自发光分层 | 18 镜全部命中（整场是夜灯长街，每镜都有发光体） |
| 施法编排 | 本集无施法镜（只有"合掌"），用单测验证：`casts a spell` → 三秒三步展开 |
| 提示词长度 | 2078 → 2347–3199 字符（新增 480–1100 字符） |

## 7. 与既有层的关系

```
golden_structure（结构/节拍）
   └─ _enforce_axis（轴线）→ _enforce_light（光位）
        └─ director_pass（运镜弧线/转场/落地/手性/空景词）
             └─ shot_language（逐秒叙事/施法编排/动作分层/模糊/自发光）  ← #324
                  └─ clean_video_prompt（去重/剥静帧词/软化快运镜）
```

`shot_language` 必须排在 `director_pass` **之后**：运镜与转场定下来之后，
"第 2 秒他的手在哪"才有意义；也要排在 `clean_video_prompt` **之前**，
否则"motion blur"这类词会被当作静帧词处理掉。