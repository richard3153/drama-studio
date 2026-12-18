# #320 CPU 通道并发上限搬进后台配置（热改，不重启）

承接 #319 的「CPU 通道并发上限 1」。那条当时是写死的 `asyncio.Semaphore(1)`，用户要求改成**能在后台配置界面里改**的运行时配置。

## 1. 为什么不能用 Semaphore 改容量

`asyncio.Semaphore` 的容量是构造参数，运行期不能改。想"改上限"只能重建对象，但重建之后：

- 已在跑的任务手里握着**旧对象**，结束时的 `release()` 打到旧对象上；
- 新任务 `acquire()` 的是**新对象**，计数从 0 开始 → 实际并发 = 旧对象剩余 + 新对象满额，上限直接失真。

所以换成**全局计数 + `asyncio.Condition`** 的闸门（`queue.py`）：

```python
_light_running = 0                     # 当前在跑的 CPU 任务数
_light_cond: asyncio.Condition | None = None

def light_limit() -> int:              # 每次派发现读 settings.yaml
    ...
def light_running() -> int:            # 给前端/API 显示真实值
```

## 2. 热改怎么立刻生效

两个方向都要考虑：

- **调高**：等着的协程睡在 `cond.wait()` 上，而 `PUT /settings` 是同步函数（跑在线程池里，没有事件循环可 `notify`）——没人会叫醒它们。因此等待用**超时轮询**：

```python
while _light_running >= light_limit():
    try:
        await asyncio.wait_for(cond.wait(), timeout=2.0)
    except asyncio.TimeoutError:
        pass
```

调高上限后**最多 2 s** 就有空位被用上；正常释放时 `notify_all()` 立即唤醒，不用等满 2 s。

- **调低**：已在跑的不动（不中断任务），新派出的按新上限判断，自然收敛。
- `light_limit()` 每次派发都 `settings.load()` 现读（几 KB yaml，开销可忽略），所以**不用重启后端**。

## 3. 配置落点与校验

- `settings.py`：新增组 `"queue": {"light_concurrency": 1}`，进 `_ALLOWED["queue"]`，`save()` 里夹到 1–4。
- `GET /api/settings` 的 `effective` 新增：

```json
"queue": {"light_concurrency": 1, "light_running": 0}
```

  `effect_hint["queue.light_concurrency"] = "即时生效（下一条 CPU 任务派出时按新上限排队；已在跑的不受影响）"`。
- `PUT /api/settings`：1–4 之外的整数、非整数一律 **400**（错误串写清取值范围），不做静默夹紧——否则会出现"提示已保存、实际是 4"。
- `run_task` 轻量分支：`light_cap = light_limit()`，排队文案带具体值 `排队中：CPU 通道占满（并发上限 N）`。

## 4. 前端

「⚙️ 配置」tabs 加 `任务队列`（第 3 个），组内一个数字输入 1–4 + 「恢复 1」+ 说明（显卡任务始终串行 / CPU 通道是另一条队列 / 不用等显卡），底部实时显示 `effective.queue.light_concurrency` 与 `light_running`。

底部任务栏的 tooltip 原来写死"同时只跑 1 条"，上限可配之后会骗人；改成读 `effective.queue.light_concurrency`（挂载时取一次 + 每 60 s 刷），实测设 1 显示「同时跑 1 条」、设 2 刷新后显示「同时跑 2 条」。

**踩坑**：`index.css` 里 tab 显隐是一条白名单规则

```css
.cfg-body[data-tab="models"] .cfg-group[data-tab="models"],
... [data-tab="tts"] ...
```

新加的 `queue` 组不在名单里 → 内容 `display:none`，tab 能点、面板是空的（DevTools 里 DOM 存在，AX 里看不到）。补一行 `[data-tab="queue"]` 后正常。

## 5. 实测

| 项目 | 结果 |
| --- | --- |
| `PUT {"queue":{"light_concurrency":9}}` | **400**，75 字节错误串 |
| `PUT {"queue":{"light_concurrency":0}}` | **400** |
| `PUT {"queue":{"light_concurrency":"abc"}}` | **400**，79 字节 |
| `PUT {"queue":{"light_concurrency":2}}` | 200，`need_restart` 为空；`settings.yaml` 写 `light_concurrency: 2` |
| 上限 2 时同时提 2 条 `align-srt` | 两条都 `running`（#1847 / #1848），`light_running=2` |
| 热改回 1 后再提第 3 条 | #1849 `pending`「排队中：CPU 通道占满（并发上限 1）」，前两条继续跑不受影响 |
| 前端点保存 | 提示「已保存到 data/settings.yaml，即时生效」；yaml 与 `effective` 同步变化；配置弹窗控制台 **0 warn / 0 error** |

截图：`docs/screenshots/320_queue_concurrency_cfg.png`（配置 → 任务队列 tab，显示上限 1、正在跑 0）。

## 6. 默认值为什么还是 1

纯 CPU 任务的瓶颈是核数与内存带宽，不是并行度。实测 3 条并发并不比 1 条快，还抢核让其它页面卡顿、进度条乱跳；8 核机器上 1 条最稳。只有核多（16 核以上）或任务极短时才值得调 2。