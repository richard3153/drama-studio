# #319 三条定档：auto 优选 BiRefNet / 烧录用 TTS 时间戳 / CPU 通道并发 1

日期：2026-12-19　　承接 `docs/healthcheck_318.md` 结尾的三个待拍板项，用户逐条定档。

## 一、`engine=auto` 改成"显卡空闲优先 BiRefNet（边缘更细）"

**旧语义**（#193 当时）：`auto` = 有 CPU 权重就走 CPU —— 等于质量更好的 BiRefNet 永远不上场。

**新语义**：按**显卡此刻忙闲**二选一，两条都是本地算：
- 显卡空闲 → BiRefNet（General/Portrait，GUP 844MB×2，边缘更细）；
- 显卡在跑别的任务（或已有重任务排队）→ CPU 通道（RMBG-1.4 ONNX，不等队列）。

**实现**（3 处）：
- `queue.gpu_busy()` / `gpu_busy_for(task_id)`：前者看"锁被持或已有重任务排队"；后者把"锁在我自己手里"排除，否则重任务本体会误判成显卡忙。
- `api._run_task()` 派发期：`auto` 且 CPU 权重在位且显卡在忙 → 走轻量通道；否则按重任务进 GPU 队。
- `cutout_service._pick_engine(params, task_id)` 执行期再判一次（派发到执行之间显卡可能刚空出来），原因串写进进度。
- 新增留档：auto 从 CPU 退回 BiRefNet 时，`meta_json.cpu_error` + 任务 `result.cpu_error` 记异常类型与消息（以前只能猜）。

**实测**：
- 显卡空闲（无重任务）提 `{"engine":"auto"}` → task 1823 `done`，stage「抠图完成（透明像素 55.4%，general）」，走 **BiRefNet**。
- `edit_render` 正在跑（`conform 2/36`）时提 `auto` → task 1838 **1.8 s 内 done**，走 **CPU**（`engine=cpu`），不进 GPU 队。

## 二、烧录字幕固定用 TTS 时间戳（`final_ep{eid}.srt`）

两条烧录路径（`voice_service.export_final` 成片拼接版、`edit_render.render` 剪辑工程版）本来就是**按台词轨自己算 `srt_rows`**，不读 `*_asr.srt`；本轮把这层关系钉死：

- 两处加了定档注释：烧录唯一来源是 TTS 时间戳，识别字幕只作外录/校对，混用会出现"字幕比声音早 2.7 秒"那类整体错位（#315 实测过）。
- `POST /api/episodes/{eid}/align-srt` 加占位保护：`out_name` 为 `final_ep{eid}.srt` 或 `final_ep{eid}_edit.srt` 直接 400——避免一次改名把烧录源覆盖掉。实测返回：`final_ep12.srt 是烧录用字幕（TTS 时间戳），识别结果请换个名字（如 xxx_asr.srt）`。
- 剪辑页文案同步：按钮 title 说明"烧录固定用 TTS 时间戳那份"，统计行加「**仅校对用，烧录仍用 TTS 时间戳**」。

## 三、CPU 通道并发上限 1

`queue._light_sem = asyncio.Semaphore(1)`：轻量通道（`asr_align` / `engine=cpu` 抠图、以及显卡忙时 auto 落的 CPU 抠图）串成一列，排队态显示「排队中：CPU 通道占满（并发上限 1）」。

**实测**（截图 `docs/screenshots/319_cpu_channel_sem1.png`）：ASR（#1844）跑着「载入 whisper-large-v3」时连提 2 条 CPU 抠图 → #1845 / #1846 均 `排队中：CPU 通道占满（并发上限 1）`，ASR 一结束两条依次 1 s 内完成。显卡任务与 CPU 通道仍互不阻塞（#318 已验）。

任务栏 tooltip 同步改口径：显卡任务串行、纯 CPU 任务另一条通道且并发 1。

## 四、端口 / UI 变更

- 资产卡「✂️ 抠图」说明：显式写明 auto 的择优顺序与"CPU 通道同时只跑 1 条"（截图 `docs/screenshots/319_engine_auto.png`）。
- 前端重构建：`dist/assets/index-Bx6PBCQT.js` 1,088 kB / gzip 313 kB；资产页控制台 error 0 条。

## 五、遗留

- 现场出现过一次 auto 走 CPU 后**退回 BiRefNet**（task 1836，透明 55.4%），当时未埋点所以没留下原因；本轮已加 `cpu_error` 留档，若复现可一眼看到异常类型。
- 轻量通道并发数仍是写死的 1，若以后上多核更强的机器，可改 env 配置。