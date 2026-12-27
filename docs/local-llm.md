# 本地 LLM 扩档与按角色选型（#394）

> 目标口径：**离线纯本地、无 token、无收费**。所有模型都从 Ollama registry 拉到本机，
> 不接任何云 API。本文只记这一轮真跑出来的数字与卡点，不写"理论上"。

## 一、先说清楚「本地 Gemini」这件事

用户要求接本地 `gemini` / `gemma4` / `deepseek` 三档。实测结论：

- **Gemini 没有开源权重**。`registry.ollama.ai` 里 `gemini`、`gemini3` 两个名字都是 404，
  Google 从未放出 Gemini 本体权重；能离线跑的 Google 系只有 **Gemma 家族**。
- 所以「本地 gemini」这一档落到 **`gemma4:e2b`**（Gemma 4 代，`ollama show` 显示
  architecture `gemma4`、4.6B、ctx 131072、`completion/vision/audio/tools/thinking`）。
  **它不是 Gemini**，文本能力属于 4B 级开源模型的水平，别按 Gemini 的预期去用。

现有可拉取的档位（探测 `HEAD /v2/library/<name>/manifests/<tag>`）：

| 模型 | 状态 | 体积 |
| --- | --- | --- |
| `gemma4:e2b` | ✅ 已装 | 4.59GB |
| `gemma4:latest` | 存在，未拉 | 6.58GB |
| `gemma4:12b` | 存在，未拉 | 8.02GB（8GB 卡必然分页） |
| `gemma4:2b / 4b / 27b` | 404 | — |
| `deepseek-r1:7b` | ✅ 已装 | 4.68GB |
| `deepseek-r1:8b` | ✅ 已装，**chat 通道不可用** | 5.23GB |
| `deepseek-r1:14b` | 存在，未拉 | 太大 |
| `gemini / gemini3 / deepseek-v3.2 / deepseek-v3.1:8b` | 404 | — |

## 二、为什么要「按角色选型」

程序里 LLM 只出现在五处，但每处需求完全不同，用一个 `ollama_model` 顶所有角色必然拧巴：

| 角色 | 干什么 | 真正的瓶颈 |
| --- | --- | --- |
| `script` | 大纲 / 剧本 / 续写 | **文笔**与长段连贯（qwen3.5:4b 写到第 3 场会整块复读） |
| `breakdown` | 剧本 → 12~25 镜长 JSON | 4k 字 prefill + 长 JSON **不漏镜** |
| `plan` | 切镜表短 JSON | 同上，量小 |
| `qc` | 首帧看图质检 | **视觉**，8GB 卡只有 2b 级 VL 能全上 GPU |
| `repair` | JSON 修补 / 字段回填 | 短、要稳 |

`backend/app/services/llm_router.py` 按四条口径选：①只认真装在 Ollama 里的（`/api/tags`）；
②显存优先（权重 + KV + 缓冲 vs 当前预算，塞不下先压 `num_ctx`）；③**本机实测分优先于家族先验**
（`backend/data/llm_bench.json`）；④面板可钉死（`settings.llm.<role>_model`，留空 = auto）。

### 显存预算为什么按「ComfyUI 卸完以后」算

适配器调 LLM 前会 `POST /free` 卸 ComfyUI 模型，所以选型不能用"此刻的 free"——
那样 8GB 卡上永远只有一个 2b 能"塞得下"。现口径：有其他进程占卡（used > 2GB）时按
`total - 1.6（桌面/驱动）- 1.2（保留）` 算，本机得 **5.2GB**。

### 两条被实测逼出来的修正

1. **带 vision 的模型要扣投影器**：`gemma4:e2b` 的 4.6GB 里有 0.9GB 是视觉投影器
   （clip 475M fp16），跑文本不加载。不扣会被判"塞不下"而降级；实测它在只剩 3.9GB
   空闲的卡上跑到 145+ tok/s。
2. **速度分上限不能写 40**：初版 `min(tps,40)` 把 gemma4（163~212 t/s）和
   qwen3.5:4b（17~55 t/s）拉平，"又快又准"的反而因体积大被让位。改成 `min(tps,160)*0.25`。

## 三、本机实测（`backend/tools/llm_bench.py`，RTX 4070 Laptop 8GB）

| 模型 | 3 镜 JSON | **12 镜长 JSON** | 生成 | prefill | 创意 prose | num_ctx |
| --- | --- | --- | --- | --- | --- | --- |
| `gemma4:e2b` | ✅ 0.92s | ✅ **给满 12 镜，4.25s** | **163 tok/s** | 4078 tok/s | 0.92（334 字 / 10.2s） | 7680 |
| `qwen3.5:4b` | ✅ | ❌ **只给 3 镜**（eval 112 token 就收工） | 17 tok/s | 2593 tok/s | 0.94 | 7680 |
| `deepseek-r1:7b` | ✅ 100~137s | ❌ 2048 ctx 下跑不完 | 4.17 tok/s | — | — | 2048 |
| `deepseek-r1:8b` | — | — | **chat 通道零输出** | — | — | — |

「12 镜长 JSON」是这一轮最值钱的一项：3 镜小题所有模型都对，但真实拆解是 4k 字 + 12~25 镜，
qwen3.5:4b 在这题上只给 3 镜——这正是拆解阶段"漏镜"的根因，小题目测不出来。

### 当前路由结论

```
script    → qwen3.5:4b    （文笔不可自动评分，沿用全局档，只给推荐 gemma4）
breakdown → gemma4:e2b    （实测 163 tok/s + 长 JSON 给满）
plan      → gemma4:e2b
repair    → gemma4:e2b
qc        → qwen3-vl:2b   （锁死，见下）
```

`GET /api/llm/models` 会返回每角色的选型理由、候选表、实测分与显存估算；
`POST /api/llm/bench {"models":["gemma4:e2b"],"quick":true}` 会同步跑 `tools/llm_bench.py` 并写盘。

## 四、必须记住的坑（都是这一轮踩的）

1. **`deepseek-r1:8b` 的 chat 模板是坏的**。`/api/chat` 连 4 token 的 `你好` 都 180s 零输出，
   而同一模型 `/api/generate`（`raw:true`）86s 能出 24 token —— 权重与显存都没问题，
   坏在自带 GGUF 模板（ollama 日志 `go_template="[completion thinking]"`，llama-server 起来了
   但 slot 一直空转）。Ollama 0.40.26 下无解。已登记进 `llm_router.CHAT_BROKEN`，
   自动选型永久排除，`/api/llm/models` 的 `unusable` 字段能看到原因。
2. **`deepseek-r1:7b` 能用但太慢**：chat 正常，4.7GB 权重在 8GB 卡上几乎吃满（加载后 7.3GB），
   只能压到 ctx 2048、4.17 tok/s；4200 字 + 12 镜长 JSON 跑不完。所以只作离线备用，
   不入 breakdown/plan 候选（低速度分自然排后面）。
3. **bench 不卸 ComfyUI 会把自己测死**：桌面 3.3GB + ComfyUI 常驻 4~5GB 时只剩几百 MB，
   7b 在 ctx 2048 下预热 5 分钟没出第一个 token，看起来像"模型不行"。现 `bench_model()`
   开头就 `POST /free`（`_free_comfy()`）。
4. **`--quick` 会冲掉完整记录**：quick 只量结构化一项，直接覆盖会把 `long_json_ok / prefill_tps /
   prose_ok` 写成 None，路由随即丢掉"长 JSON 给满"这条关键分。现按"旧记录打底、新结果覆盖同名字段"合并。
5. **`think:false` 必须显式传**：gemma4 不传（默认 true）会烧 1208 字思考到 `done=length`、content 为空；
   deepseek-r1:7b 的 `think:false` 实际不生效（仍写 510 字思考），只是它收敛得还算快。
6. **`gemma4` 不能拿去跑 QC**：它文本结构化又好又快，但看图会**系统性误杀**——P30 ep18 三张
   人类判 PASS 的帧里判掉两张（s1、s19），理由都是"要 3D 渲染，画面是手绘插画"这种画风误读；
   对照组 qwen3-vl:2b 判 fail 的 s3/s5/s8 与人工一致。所以 `qc` 角色加 `vision_rank`，
   只看人工比对的 `qc_ok`、**不给文本速度加分**。
7. **`ollama pull` 会在 90%~98% 长挂**：partial 文件 20 秒零增长（gemma4 卡 3340MB、deepseek 卡 5.0GB）。
   处置：杀掉 pull 进程重跑同一条命令，会断点续传并恢复 1~7MB/s。校验阶段会安静几十秒，
   进程没退出前别判死。

## 五、配置项

`backend/app/settings.py` 新增 `llm` 组（全部默认空 = auto）：

| 键 | 作用 |
| --- | --- |
| `llm.script_model` | 剧本/大纲用哪个（留空 → 沿用 `server.ollama_model`） |
| `llm.breakdown_model` | 拆解用哪个 |
| `llm.plan_model` | 切镜表用哪个 |
| `llm.qc_model` | 质检用哪个（必须带 vision） |
| `llm.repair_model` | JSON 修补用哪个 |
| `llm.ban` | 逗号分隔的黑名单，自动选型永不选它们 |

## 六、遗留

- **前端还没有选型面板**：数据层与两个接口已通，UI 未做（需用户拍板要不要动 `frontend/dist`）。
- **没有跑过真正的 `/api/projects/{pid}/breakdown` 端到端**：拆解链路只在提示词层与函数层
  （`shot_pipeline.plan_model()/shot_model()` 已返回 `gemma4:e2b`）验证过，没拿真项目重跑一遍。
- `gemma4:latest`(6.58GB) / `gemma4:12b`(8.02GB) 未拉，未做对比。
- `llm_bench.json` 里的 `ts` 已记录但**没有时间衰减**，实测分会一直算数。
- `deepseek` 若要真正可用，得等 Ollama 修模板，或换第三方打包（`bartowski` 等 GGUF + 自建 `FROM`）。