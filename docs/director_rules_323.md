# #323 导演思维规则库（分镜连贯性执法依据）

> 2026-12-19 整理。来源是公开的分镜/剪辑通行做法（美国电影院校教材式清单、Adobe 与
> 维基的 180° 规则条目、Whistling Woods 分镜十则），只取**能落到程序判据**的部分，
> 落地实现见 `backend/app/services/director_pass.py`。
>
> 为什么需要这一层：拆镜是"逐镜独立生成"，单镜提示词再准，镜与镜之间仍然是 18 段
> 互不相干的素材。P17 第 3 集暴露的五类现场问题（推镜落幅反了、左右手翻转、原地踏步、
> 人→手硬切、一镜一个光位）全部属于剪辑层，必须靠跨镜执法解决。

## 一、空间连贯（180° / 30° / 45°）

1. **180° 规则**：一场戏的轴线（人物连线）只能在一侧机位拍。越轴必须给由头
   （中性头镜、主观镜头或重定场），否则人物左右互换。
   → 已有 `_enforce_axis`（#174），本层不重复。
2. **30°/45° 规则**：相邻两镜的机位夹角不得小于 30°（否则是跳切），
   对话反打建议 ≥45°。
   → 本层判据：同景别 + 同主体 + 相邻 → 强制 `match_cut` 或提示运镜变化。
3. **定场镜**：先给空间再进人物。定场镜的运镜只能是"缓推进入"或固定，
   且落幅必须比开始更紧（见规则 6）。

## 二、动作与视线（match on action / eyeline）

4. **动作匹配**：跨镜延续同一个动作（递灯/接灯/转身），剪在动作中段，
   不要剪在动作完成后（否则两次动作=两次表演）。
   → 判据：相邻镜动作句主语相同且动作词重叠 → `match_cut`。
5. **视线匹配 ↔ 插入镜**：上一镜人物"看向"某物，下一镜就该是那件东西的细节，
   这叫插入镜（insert / cutaway），是"人 → 物"唯一正确的接法；
   直接硬切（hard cut）会让观众以为换了场景。
   → 判据：上一镜有人 + 本镜无人 + 本镜 ≥ 特写 → 强制 `insert_cut`，
   并把本镜运镜改成固定（镜头已经在细节上，再推就是画面在爬）。
6. **插入镜不许再运动**：观众已经在看细节，机位再动等于抖。
7. **剪辑不写"无由头的运动"**：镜头动必须有画面内的由头（人物走动、视线转移、
   信息揭示）；没有就固定。宁可整场安静，也不让机器瞎晃。
   → 已有 `_enforce_motivated_camera` + 本层的中文动机→英文由头替换。

## 三、景别与运镜（shot scale / camera arc）

8. **推只能越推越紧**：起幅全景 → 落幅近景成立；起幅特写 → 落幅近景**不成立**
   （推近却落到更宽的景别，观众看到"推上去又弹回来"）。已是特写时改为"原地微推"，
   不写落幅。
9. **拉只能越拉越开**：起幅特写 → 落幅全景成立；反向不成立。
10. **固定镜没有落幅**：写了就会输出 "framed as 近景" 这种空运镜。
11. **避免景别骤变**：跨两级以上必须给匹配剪辑语，否则位置感丢失。

## 四、光与物理

12. **一场一基线**：同一时空的镜头共用一条主光基线（方向+色温+反差）。
    只有画面内真的有那盏灯/那团火（灯芯/火苗/掌心/窗/月），才允许把局部光
    作为"加重"叠在基线后面；否则它就是上一镜的残留。
13. **站定的人物不许原地踏步**：i2v 只看首帧+运动指令，没有"脚踩地面"这句，
    它会把"人群穿行"演成两脚原地打滑。站定 → 写死双脚落地、重心在两脚；
    行走 → 写死每一跨步真的走过地面、背景从身边划过。
14. **手性写死**：右手手背朝镜头时拇指在画面左缘，左手手背朝镜头时拇指在右缘。
    双手持物必须写明"左手在画面左、右手在画面右，拇指朝外"，
    否则模型每镜自己挑手，跨镜就出现左右手与正反面翻转。

## 来源

- *Editing – Introduction to Film & TV*（Oklahoma State, Open Textbook）：continuity editing、
  180° 规则、eye-line match、match on action、30° 规则
  <https://open.library.okstate.edu/introfilmtv/part/editing/>
- Whistling Woods International《Storyboarding tips》：定场→渐近景别、match on action、
  shot-reverse-shot、45° 规则、避免景别骤变、cutaway 提供上下文、运镜必须服务叙事
  <https://warp.whistlingwoods.net/docs/coursenotes/Tips%20for%20Storyboarding-1695740874-2094573065Storyboarding%20tips.pdf>
- Adobe《What is the 180-degree rule in filmmaking》：轴线与反打机位
  <https://www.adobe.com/ph_fil/creativecloud/video/discover/what-is-the-180-degree-rule.html>
- Wikipedia《Continuity editing》：establishing shot、eye-line match、30° 规则、jump cut
  <http://www.shturl.cc/6831976f76130cb941faed228ec8fa2d>
- UC Berkeley CNM 190《Cinematography & Editing Techniques》：30° 规则、越轴由头
  <https://www-inst.eecs.berkeley.edu/~cs194-8/Fa06Sp07/lectures/08/L08-ddg-ProceduralCinematography-6up.pdf>

## 与本项目其它执法层的关系

| 层 | 管什么 | 位置 |
|---|---|---|
| `golden_structure` | 单集节拍表、镜头任务、状态账本 | 拆解前 |
| `_enforce_axis`（#174） | 180° 轴线与站位 | 拆解/重组装，翻译前 |
| `_enforce_light`（#175） | 场级光位基线继承 | 同上 |
| **`director_pass`（#323）** | 运镜弧线、转场、插入镜、光位统一、落地、手性 | 紧接 `_enforce_light` 之后 |
| `continuity.apply_continuity` | 承接摘要、朝向、构图锚 | 提示词渲染前 |