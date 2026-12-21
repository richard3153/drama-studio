# 镜头账本与结构守卫（#345）

一句话：**把"这一镜该在什么条件成立时才算拆对"写成结构数据，交给一个零 LLM 的校验器判，
而不是等出图之后靠人眼找。**

对应代码：

| 文件 | 职责 |
| --- | --- |
| `backend/app/services/shot_ledger.py` | 旁挂表 `shot_ledger` 的读写（`save / load / parse_deps / from_shot_dict`） |
| `backend/app/services/shot_guard.py` | 九项零 LLM 校验（`check`）、稳定拓扑（`order_shots`）、生成前置闸（`gate`）、人读报告（`report`） |
| `backend/app/services/script_service.py` | 拆镜落库时写账本 + 立刻校验一次（失败只打日志，不阻塞拆解） |
| `backend/app/services/pipeline_service.py` | `batch_videos` 按依赖重排；`batch_frames` 刻意不排 |
| `backend/app/api.py` | `GET /api/episodes/{eid}/shot-guard` |

---

## 一、为什么是旁挂表，而不是给 `Shot` 加三列

`persist_shots` 是**删光重建**：每次重拆先 `db.delete` 掉整集旧行再 insert，
所以 `shot.id` 每次重拆都变。而 `idx`（集内镜号）是稳定的——EDL、剪辑时间线、
前端定位全靠它。账本按 `(episode_id, idx)` 做主键旁挂，重拆后天然重新对上，
不需要迁移脚本，也不需要改动任何已有查询。

建表方式与 `entity_state.py` 一致：先查 `sqlite_master` 再决定建不建。
无条件 `CREATE TABLE` 在 SQLite 里会隐式提交当前事务，拆镜中途建表可能把
上面没写完的镜头字段一起提交掉。

```sql
CREATE TABLE IF NOT EXISTS shot_ledger (
    episode_id       INTEGER NOT NULL,
    idx              INTEGER NOT NULL,
    project_id       INTEGER DEFAULT 0,
    depends_on       TEXT    DEFAULT '',   -- "3,5"（集内镜号）
    visible_evidence TEXT    DEFAULT '',   -- 这一镜要让观众看见的具体东西
    size_limit       TEXT    DEFAULT '',   -- 导演/用户对景别的硬限制（自然语言）
    updated_at       TEXT    DEFAULT '',
    PRIMARY KEY (episode_id, idx)
)
```

`save()` 是**整集覆盖**，且只写"三项至少一项非空"的镜：全空的镜不占行，
`load()` 读不到就等于没有约束。这样老项目重拆前不会平白多出 24 行空账。

## 二、三个字段怎么填

拆镜提示词（`shot_pipeline.PLAN_SCHEMA`）里加了这三项，要求模型自己填：

- `depends_on`：这一镜的画面**依赖哪些更早的镜先成立**（比如 s9 手里那把伞来自 s5）。
  只写镜号，不写理由。场内拆解时模型给的是**场内号**，落库时由
  `script_service._deps_global()` 映射成集内全局号（`base + n`）。
  超出本场范围的原样保留，交给 guard 报"本集没有 sN"——**不猜**。
- `visible_evidence`：如果这一镜的任务是 `reveal`（揭示）或 `insert`（插入），
  必须写明"观众这一帧要看见什么"（`刀柄上的血`，不是`紧张的气氛`）。
- `size_limit`：这一镜的景别硬限制，自然语言即可（`禁全景`、`只准中景/近景`）。
  来源是两个：导演层自动下的限制（比如空镜禁全景），以及用户点名要求的
  "只放开 s1/s9/s13 三镜"这类定点指令。

## 三、九项校验

`check(db, eid, shots=None, strict=None)` 全部是纯结构判断，不调模型、不读图：

| # | 项 | 级别 | 判据 |
| --- | --- | --- | --- |
| 1 | 自己依赖自己 | error | `s.idx in deps[s.idx]` |
| 2 | 依赖不存在的镜 | error | 依赖号不在本集 idx 集合里 |
| 3 | 依赖成环 | error | DFS 染色找到回边，报出环上的镜号 |
| 4 | 被依赖者排在本镜之后 | warn | 只影响"先拍谁"，`order_shots()` 能修 |
| 5 | 景别限制被违反 | error | `parse_size_limit()` 解析出禁止集/允许集，与 `shot_size` 比对 |
| 6 | 目的镜没写可见证据 | warn | `task in (reveal, insert)` 且 `visible_evidence` 为空 |
| 7 | 承接断链 | warn | 同场内上一镜有 `exit_state`，本镜 `entry_state` 为空 |
| 8 | 道具凭空出现 | warn | 本镜 props 比上一镜多，且既无可见证据也无依赖声明 |
| 9 | 生成前置闸 `gate()` | warn | 依赖的镜还没出首帧（此时出图只会拿到错参考） |

第 2/3 项是 error 是因为那种账本**根本排不出拍摄顺序**，必须先修数据；
第 4 项只是 warn，因为拓扑排序能绕过，不影响这一集成不成。

**第 6、8 项跟 `strict` 走。** 这两个字段是 #345 才有的，老项目重拆之前账本一行都没有：
P21 的 24 镜里有 14 个 `reveal/insert`，硬报就是 14 条噪音（字段本来不存在，
不是模型漏填）。所以 `strict=None` 时的语义是"**本集账本有数据才检查**"。
`GET /api/episodes/{eid}/shot-guard?strict=1` 可强制打开，`?strict=0` 强制关闭。

### 景别限制的解析口径

`parse_size_limit("不要远景，可以近景") → (允许={近景}, 禁止={远景})`
支持的前缀：`禁/不许/不要/不得/避免/别给`（禁止）、`只准/只能/只拍/只许/仅限/仅`（允许）。
"只准中景/近景"这种斜杠并列的，后半段没有前缀也补进允许集——
但只补"出现在允许首项之后"的景别，避免把"不许特写"里的特写误算成允许。
两集合都为空 = 这段文字没有可判定的限制，直接跳过（不做语义猜测）。

## 四、拓扑排序：只改"先拍谁"，不改"怎么剪"

`order_shots(shots, ledger)` 是稳定拓扑：

- **没有任何依赖声明时，原样返回**（老项目行为 100% 不变）；
- 有依赖时只保证"被依赖者先出"，其余镜保持 idx 升序；
- 环会让 Kahn 卡住，剩余部分按 idx 直接追加（校验器已经报过环了）。

接入位置只有一处：`pipeline_service.batch_videos`。**`batch_frames` 刻意不重排**——
它是链式接力（`prev.idx == sh.idx - 1` 才用上一镜尾帧接本镜首帧），重排会把接力打断。

剪辑顺序永远是 idx 序，EDL 不受影响。所以"为了 s9 先出 s5"不会改变成片结构。

## 五、API

```http
GET /api/episodes/{eid}/shot-guard          # 自动判定 strict
GET /api/episodes/{eid}/shot-guard?strict=1 # 强制开
```

返回：

```json
{
  "errors": ["s2 限制「禁全景」，实际给了 全景"],
  "warns":  ["s1 依赖 s2（在本镜之后）；用拓扑顺序出图可解，剪辑顺序不变"],
  "stats":  {"episode_id": 9, "shots": 24, "ledger_rows": 2, "ledger_active": true,
             "evidence_check": true, "deps": 1, "size_limited": 1, "evidence": 1},
  "report": "镜头账本 s24 镜：依赖 1 处 / 景别限制 1 镜 / 可见证据 1 镜\n  ❌ …"
}
```

`persist_shots` 末尾也会跑一次并把 `report()` 打进日志——拆完就能看到结构问题，
但**失败不阻塞拆解**（拆镜本身要花几分钟的 LLM 时间，不该因为一条依赖号写错就全废）。

## 六、实测

单测 `backend/_t345_guard_unit.py`（假对象，不连库）：16 组断言全绿，
覆盖九项判据 + 景别解析 4 例 + 拓扑只验约束不验固定序列 + strict 开关两向。

真库端到端 `backend/_t345_live.py`（P21 / ep9 / 24 镜）：

- 空账本（未重拆）→ **0 error / 0 warn**，报告头显示"（未启用：本集还没按账本重拆）"；
- 注入「s2 禁全景」「s1 依赖 2,99」→ 正确报出
  `s2 限制「禁全景」，实际给了 全景`、`s1 依赖 s99，但本集没有 s99`，
  并 warn「依赖 s2 在本镜之后」；拓扑把 s2 提到 s1 之前；`gate()` 报「依赖 s99 不在本集」；
- 清空账本 → 完全复原。

> 踩坑记录：用 `| Select-Object -First N` 截断 Python 脚本输出会**提前关闭管道并杀掉进程**，
> 脚本后半段的清理步骤没跑到，注入的测试账本残留在真库里。
> 跑会改数据的测试脚本时，输出重定向到文件再读，不要用 `Select-Object -First`。

## 七、已知边界（刻意不查的）

- **不查画面语义**：脸像不像、光对不对、手有几根手指，那是视觉 QC（12 项）的事；
- **不查时间轴 gap/overlap**：我们是标量 `duration` + EDL 自动排，不存在手写时间码；
- **不自动修**：`check()` 只返回文本。程序替模型补一个依赖、改一个景别，
  只会把"这一刀本来就没理由"掩盖成"看起来合规"。
- **不猜跨场依赖**：模型没声明的因果关系，程序不推断。

## 八、与 cinema-dna 的关系

校验维度的**思路**参考了公开仓库 `dacnay816y62-hub/cinema-dna-21x9x3`
（镜头账本 + 声明式不变量 + "只校验声明过的结构，不评判画面语义"）。

该仓库**未附加任何许可证**（`api.github.com` 的 license 接口返回 404 = 保留所有权利），
因此这里的代码是按本项目数据结构**重新实现**的，没有复制它的代码或文案。

明确不采用它的两块：

1. **九栏中文视频提示词模板** —— 我们走的是 Wan H3 turbo 英文 i2v（`_MOVE_EN_MOTIVE`），
   中文九栏塞不进去；
2. **HTML 分镜预演台** —— 我们已有 `blender_previz.py`（真 3D 机位）+ 联系表拼版。

调研全文见 `docs/cinema_dna_eval.md`。