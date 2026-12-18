# #314 研究雷达：先跟本程序自己比，再判可行性，最后按适配度排

> 目标（用户原话）：「研究雷达功能，扫到的内容先和本程序自己做个对比，分析哪些适用，哪些不适用，并增加技术可行性判定，优劣势说明，适配度越高的越靠前。」

## 1. 改之前的问题

老版本的排序是 `score = 40 + 缺口 + 热度 + 新鲜 + 本地证据 − 扣分`，它有三个视野盲区：

| 盲区 | 表现 | 实例 |
|---|---|---|
| 不知道我们**已经有了** | 一个 8 年前的 RIFE 复刻也拿 A 档 | `Austat/ComfyUI-RIFE-ONNX` 与本机 RIFE 4.9 重合 75%，老版本给 90 分 |
| 不知道我们**做不了** | 越界仓库照样排前面 | `carlo-/sepconv-ios`（CoreML + Metal 的 iOS 实现）曾拿 **87 分排第一** |
| 不知道我们**卡在哪** | 已经有前置没通，条目仍按"可立刻落"排 | Wan2.2-Fun-5B 相机档：权重能加载，但缺 48ch VAE，出不了图 |

根子是：雷达只和"主题锚词"比，从来没和**程序本体**比。

## 2. 三层新结构

```
扫描（GitHub / arXiv / hf-mirror）
  └─ 主题过滤（原有：锚词 / 硬云 / 跨域 / 小语种 / 别的宿主 / fork / 软云）
      └─ _self_compare   跟 CAPS 比：重合度、撞上了哪一项已有实现、我们的天花板、本机未解前置
          └─ _feasibility  六关判定：运行面 / 显存 / 交付形态 / 许可 / 纯离线 / 前置依赖
              └─ _fit      适配度 = 缺口 34% + 可行性 30% + 增量 22% + 质量 14%
                  └─ _verdict / _pros_cons   一句话结论 + 优势/劣势
```

### 2.1 CAPS：本程序能力表（对照基准）

写在 `backend/app/services/radar.py`，每个缺口主题一条，四项内容：

- `have`：**已有实现**，带实测数字（`RIFE 4.9 ONNX（20MB，纯 CPU）`、`Real-ESRGAN x4plus 逐帧 3533 帧约 2.7h`）
- `limit`：**现有做法的天花板**（`只有 CPU 推理，2s→4s 要几十秒`）
- `keys`：**具体实现名**，用于判"它是不是我们已经在做的事"
- `blockers`：**本机未解前置**（`5B 相机档缺 48ch VAE 与 96ch 相机嵌入桥`）

`keys` 只放专有实现名（`rife` / `esrgan` / `birefnet` / `infinitetalk`…），**不放 onnx、fp8、cuda 这类形态词**——放了就会把所有本地权重误判成"已有"。第一版把 `fp8` 放进 vram 主题的 keys，结果 SageAttention 3 被判"重合 95%，本程序已经这么做"，纯属胡说。

### 2.2 六关技术可行性

| 关 | 判据 | ok / cond / no |
|---|---|---|
| 运行面 | 语言、宿主平台 | Python/C++/Rust=ok；JS 但带 onnx=cond（只取权重）；纯浏览器、iOS/Android=no |
| 显存 | 文本里的 `\d+GB`，本机按 8G 算 | ≤8G 或带量化=ok；8–32G=cond；≥32G=no |
| 交付形态 | 有没有权重/代码 | 权重、artifact=ok；论文=cond；只有代码没权重=cond |
| 许可 | 复用现有 `_bucket` | permissive=ok；weak/strong/nc/unknown=cond |
| 纯离线 | `SOFT_CLOUD` 词表 | 无=ok；提到 cloud/api=cond |
| 前置依赖 | CAPS 的 `blockers` | 空=ok；有=cond（**这条最容易被忽略，往往才是真阻塞**） |

任一项 `no` → 整体不可行；任何 `cond` → 有条件。**显存单独再扣 6 分**（8G 是这台机器最硬的现实）。

### 2.3 适配度公式

```
适配度 = 34% × 缺口痛感(base−60 归一到 100)
       + 30% × 可行性(ok=100 / cond=55 / no=15)
       + 22% × 增量(100 − 重合度)
       + 14% × 质量(热度 60% + 新鲜 40%)
硬顶：不可行 ≤25；有前置未通 ≤82；两处都重合 ≤40；显存 cond −6
```

排序主键改成适配度，总分退为第二键。旧的 tier（A/B/C/D）保留展示，但不再决定顺序。

### 2.4 适用性三档

- **适用**：可行性 ok + 无前置阻塞 + 重合 <60%
- **部分适用**：其余（重合 60–90 = 同源，只抽工程写法；重合 ≥90 = 模型别搬，只拿外壳/批处理）
- **不适用**：可行性有一关 `no`

## 3. 前端

`RadarPage()` 卡片改了三处：

1. 头部徽章从「tier · 分」换成「**适配 {fit}**」，下面一行紧跟 `适用/部分适用/不适用` + 原 tier 分
2. 正文第一行直接给一句 `verdict`（"不适用 —— iOS/CoreML 端实现，与本机 Windows + CUDA 链路不通用"）
3. 展开后新增三块：**跟本程序比**（重合度、本机缺什么、撞上了哪项已有实现、现有天花板、未解前置）→ **技术可行性**（六关逐条 ✓/△/✗ 带理由）→ **优势 / 劣势** 两列

筛选条新增一排「适用 / 部分适用 / 不适用」；底部说明改写为新排序口径。

老存档（无 fit 字段）在 `state()` 里补占位并置 `meta.stale_items`，前端顶部提示"重新检索一轮才有判定"，不假装算过。

## 4. 实测（三轮扫描中发现并修掉的真误判）

| 现象 | 根因 | 修法 |
|---|---|---|
| `sepconv-ios`（CoreML+Metal）87 分排第一 | 运行面只在命中词表时才写，没命中就**一条 check 都没有**，被当"六关全过" | 运行面永远给结论 + 新增 `MOBILE_ONLY` |
| `yolo26-training` 被判"iOS 应用" | `_hit` 是 `re.search`，`ios` 命中了 `scenarios` | 移动端词全部加 `\b` |
| SageAttention 3「重合 95%」 | vram 的 keys 里混进了 `fp8`/`gguf`/`offload` 形态词 | keys 只留专有实现名 |
| `nextgenUp`（Real-ESRGAN + GFPGAN）被判"不适用" | 重合 90% 直接归零 | 重合 ≥90% 改为"部分适用：模型别搬，只抽外壳/批处理" |
| `imgly/background-removal-js` 提示"要整段重写" | 没区分"JS 壳 + onnx 权重"与"纯浏览器实现" | 带 artifact 的 JS 项目 → cond，注"只取权重" |

## 5. 实测（2026-12-18 三轮真实扫描）

| 轮次 | 耗时 | 原始 | 入选 | 剔除 | 结果 |
|---|---|---|---|---|---|
| 改造前 | 285 s | 112 | 25 | — | 按 score 排，iOS 版插帧库排第一 |
| 第二轮（CAPS + 六关） | 182 s | 112 | 33 | 31 | iOS 库消失，`nextgenUp` 从"不适用"改判"部分适用" |
| 第三轮 + 离线重判 | 198 s | 112 | 33 | 31 | 30 条部分适用、3 条适用、0 条误判为适用 |

第三轮名单头部（适配度）：`mediapipe-hand-landmark-onnx` 82 适用（给 QC 补手部关键点，我们只有语义判断）→ `rust-background-removal` 81 适用 → `audio-srt-aligner` 76 适用（我们没有独立 ASR，字幕靠 TTS 时间戳）→ 三条 arXiv 论文 73–75 部分适用（要自己写）→ `Kolors-IP-Adapter-FaceID-Plus` 72 重合 75%（撞上现有 IPAdapter 双路）→ **`Wan2.2-Fun-5B-Control-Camera` 59 部分适用**，结论直指本机阻塞："5B 相机档缺 48 通道 Wan2.2 VAE 与 96ch 相机嵌入桥，先补前置才出得了图"。

截图：`docs/screenshots/352_radar_self_compare.png`（运镜缺口 + DualCamCtrl 展开态，三块判定全在）。

## 6. 维护方式

- **改 CAPS 后不想重扫**：`backend` 目录下跑 `python -X utf8 ..\tools\radar_recheck.py`（离线重判，读存档的 `what`/`lang`，`--only-missing` 只补缺字段）。注意它按存档文本重判，比真扫略粗。
- **新增缺口主题**：在 `TOPICS` 里加一条，同时在 `CAPS` 里补 `have/limit/keys/blockers`——只加 TOPICS 不加 CAPS，那条的判定会退化成"本程序是空白、无前置"，仍然能用但没对照价值。
- **落盘**：`backend/data/research/radar.json`，新字段 `fit / fit_parts / apply / apply_cn / verdict / self_cmp / feas / pros / cons / lang`；拍板记录 `status / decided_at / note` 不变，跨轮保留。