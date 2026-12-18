# 全程序体检与 7 处修复（#318）

日期：2026-12-19　　范围：`backend/app`（199 个路由、25 个任务类型、631 条资产记录）＋ `frontend` 全部页面

用户要求：**检查整个程序，修复漏洞和错误**。做法是先体检、后定点修，每修一条都留可复现的数字。

---

## 一、体检结论（先证明"没坏"）

| 检查项 | 方法 | 结果 |
|---|---|---|
| 语法 | `compileall app` | PASS（0 error） |
| 导入 | `import app.main` | ok（注意：导入有副作用——写 DB 快照、seed 模板、给残留任务收尸） |
| 路由 | 扫 `api.py` 装饰器 | 199 个，按 `(method,path)` 分组**无重复** |
| 无参 GET 冒烟 | 25 条 + 6 条带参 | 5xx **0 条**；`/asset-file-by-path?path=__nope__` → 400「路径越界」守卫有效 |
| 前端控制台 | 浏览器逐页 `dev.logs({levels:['error']})` | projects/script/assets/shots/canvas/voice/export/edit/skills/radar **全 0 条** |
| 数据一致性 | sqlite 只读审计 | asset_images 631 / characters 12 / scenes 2 / shots 67：缺文件 **0**；`data/projects` 0 字节文件 **0**；任务无 running/queued 残留 |
| 静态可疑点 | grep | 裸 `except:` 0、`except Exception: pass` 0、`async def` 内同步阻塞 0 |

## 二、修掉的缺陷

### V1 `/api/tts/kitten/status` 会拉起 1.7B 模型
原实现直接 `await warmup()` + `list_voices()`：一个"查状态"的 GET **25 s 不返回**，还会白占内存。
改：`warm: int = 0` 默认只读本地事实（`available()`/`loaded()`/`cached_voices()`），`?warm=1` 才预热（180 s / 60 s 超时）。
**实测**：0.02 s 返回 `ok=True loaded=False device=cpu voices=0`。

### V2 抠图产物文件名不唯一
`p{pid}_cut{asset_id}_{stem[-8:]}.png` —— 同一源图抠两次写到**同一个文件**，库里两条 asset（2113/2114）指向同一路径，版本历史失真。
改：文件名追加 `_t{task.id}`。
**实测**：连提 3 条 `engine=cpu`（task 1813/1814/1815）→ `p15_cut2100_83287241_t1813.png` / `_t1814.png` / `_t1815.png`，三个文件互不相同。

### V3 `align-srt` 入参不安全
`out_name` 直接进 `Path.with_name()`（带目录抛 ValueError → 500），`audio_path` 任意路径进 whisper。
改：`AUDIO_EXTS` 白名单 + 只取 `Path(out_name).name` + 无 `.srt` 自动补。
**实测**：非音频 → 400「audio_path 必须是音频文件…」；`out_name="..\..\evil"` → 落 `edit_ep12/tracks/evil.srt`（未越界）。

### V4 `KITTEN_DEVICE` 默认值与文档矛盾
文档写"默认 cpu：不占显存"，代码是 `"cuda"`。改回 `"cpu"`，实测 status 返回 `device=cpu`。

### V5 缺少单实例闸门
uvicorn 0.54 下第二个实例会**完整导入模块并跑完 startup**（把 running 全标 interrupted、重写模板）才在 bind 报 `WinError 10048`。
改：`_guard_single_instance()` 在 `settings.bootstrap()` 之后、`init_db()` 之前探端口（`--port` 解析，默认 8766），命中 `os._exit(2)`；`DRAMA_ALLOW_MULTI=1` / `--reload` / `--workers` 跳过。
**实测**：第二实例 exit=2 并打印「端口 8766 已有实例在监听 → 拒绝启动第二个后端」。

### V6 孤儿 worker 不回收
现场 2 个 `_asr_worker`（12 min）+ 2 个 `_kitten_worker`（4 min）在父进程被强杀后仍存活占内存。
改：两个 worker 加 `watch_parent()`（读 `DS_PARENT_PID`，Windows `OpenProcess` 每 5 s 探活，父死即 `os._exit(0)`），service 侧 `_spawn` 写入该 env。
**实测**：`tools/_watch_test.py`（父 PID 设 999999）**5.2 s 退出**，exit=0。

### V7 CPU 任务也堵在 GPU 串行闸门后（本轮最有价值的一条）
`scheduler/queue.py` 只有一把 `_heavy_lock`，`_run_task()` 调 `run_task()` 时**不传 heavy → 默认 True**，于是 `engine=cpu` 的抠图、`asr_align` 照样排进"排队中：前面还有 N 条在等 GPU"——把 #193/#194 的立意（不占卡、不等卡）抵消掉了。
改：
- `api.py::_run_task()` 按类型判定 `light`：`asr_align` 恒轻；`cutout` 的 `engine=cpu` 轻、`engine=auto` 时看 `cutout_cpu.available()`（有 CPU 权重即轻）；其余仍是重任务。
- `queue.py` 新增 `gpu_guard(task_id)`：轻量任务里**真要用 GPU**（CPU 抠图失败退回 BiRefNet）时必须回来排队，否则 8G 卡会 OOM。`asyncio.Lock` 不可重入，故用 `_gpu_holder` 记录持锁者，重任务本体在服务内部再抢锁时直接放行（空守卫），避免自锁。

**实测（关键一组）**：
- 提交 `edit_render`（重任务，占锁跑 conform 36 镜），同时提交 `engine=cpu` 抠图 → 抠图 **1.2 s 完成**，render 仍在 `running | conform 10/36`。修改前这条抠图会显示"排队中：前面还有 1 条在等 GPU"。
- 连提 3 条 `engine=cpu` → 全部 2 s 内 `done`，无一进入排队态。
- 连提 2 条 `engine=comfy` → 1816 `running` / 1817 `pending 排队中：前面还有 1 条在等 GPU`，两条依次 `done`，**无死锁**（验证 `gpu_guard` 重入保护）。

## 三、遗留与待拍板

1. `engine=auto` 仍是"有 CPU 权重就走 CPU"；是否改成"GPU 空闲时优先 BiRefNet（边缘更好）"待定。
2. 识别字幕（`*_asr.srt`）与 TTS 时间戳（`final_ep{eid}.srt`）并存，烧录吃哪一份待定。
3. 轻量任务现在是并发的（3 条 CPU 抠图会同时跑），CPU 会互相抢核；若体感变慢，可给轻量通道加并发上限（当前按"CPU 有时间片"处理，未加）。