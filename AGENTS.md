# AGENTS.md — 给本地编码 Agent 的仓库说明

本文件是 Codex CLI / Claude Code / 其它本地编码 Agent 进入本仓库时的第一手上下文。
只写"怎么在这个仓库里干活"的硬事实，不重复 README 的产品介绍。

## 这是什么

`Drama Studio` = 纯本地 AI 短剧生产流水线。后端 FastAPI（`backend/`，端口 8766）+ 前端静态托管
（`frontend/dist`）+ ComfyUI（`127.0.0.1:8188`）跑图生视频 + Ollama（`127.0.0.1:11434`）跑文本。
数据全部落本地 SQLite 与 `backend/data/`。

## 环境硬事实（踩过的坑，别再来一次）

- **本机是 Windows，只有 PowerShell 7（`pwsh`），没有 bash**。`&&` / `||` 可用（PS7），但不要用
  `export`、`[ -f ]`、heredoc 这类 bash 语法。
- **数据库真身是 `backend/data/drama_studio.sqlite3`**。`backend/data/app.db` 是 0 字节空壳，
  查它会 `no such table`。
- Python 用仓库自带虚拟环境：`backend/.venv/Scripts/python.exe`，不要用系统 python。
- **`_` 前缀脚本不入库**（`.gitignore` 里有 `_` 规则）。临时脚本命名 `_xxx.py` 放 `backend/`。
- **`git add` 按文件点名，禁止 `git add -A`**。`backend/data/*`、`frontend/dist/`、`_hf/`、
  `data/downloads/` 都在 `.gitignore` 里，属于本地产物，别硬加。
- push 前必须设：
  `$env:GIT_SSH_COMMAND = 'ssh -i "C:\Users\xuanc\.ssh\id_ed25519" -o BatchMode=yes'`
  远端 `ssh://git@ssh.github.com:443/richard3153/drama-studio.git`，分支 `master`。
- **pwsh 直接输出含中文的 `Invoke-RestMethod` / 扫大文件容易崩**。批量读写数据库或调 API 时，
  写成 python 内联脚本跑：`@'...'@ | & ".venv\Scripts\python.exe" -`。注意 python here-string 里
  **不要用全角引号**，极易 `unterminated string literal`。

## 常用命令

```powershell
# 起后端（约 26 秒可用）
cd D:\WFMJ\drama-studio\backend
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8766

# 健康检查
(Invoke-WebRequest http://127.0.0.1:8766/api/health -UseBasicParsing).StatusCode

# 重启（先杀再起，注意会打断在跑任务并留僵尸 running）
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -like '*port 8766*' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
```

## 生产链路的接口速查

| 目的 | 调用 |
|---|---|
| 单镜出首帧 | `POST /api/shots/{sid}/frame` `{"frame_type":"first","candidates":1,"qc":true}` |
| 单镜质检 | `POST /api/shots/{sid}/qc` |
| 整集质检（只复判不重出） | `POST /api/episodes/{eid}/qc` `{"retry":0}` |
| 重组装提示词 | `POST /api/episodes/{eid}/rebuild-prompts` |
| 重出资产 | `POST /api/regenerate` `{project_id, entity_type, character\|scene\|prop, entity_id}` |
| 任务状态 | `GET /api/tasks/{tid}` |

## 改提示词时必须知道的三件事

1. **首帧实际吃 `subject_action`**，不是 `image_prompt`。只改 `image_prompt` 会被旧动作句覆盖
   （P30 s4 连改三版都出"没有头的巨手"，同步改 `subject_action` 后一次过）。
2. **一张卡有几份字段能各自独立影响出图**：`subject_action` / `image_prompt` / `characters_json`
   / `props_json` / `framing_start`。改一张卡要同时改齐；`props_json` 里留着没拍的物件，
   质检会永远判"道具没入画"。
3. `rebuild-prompts` **只重组装存量槽位**，不会重跑 `_localize_props` / `_cast_layout`。
   代码改完还得改库里的 `image_prompt`，否则等于没改。

## 出图侧的硬边界（Qwen-Image）

- **负向在本通道是 `ConditioningZeroOut`（cfg 2.5），写"不要 X"等于不写**。所有"不许出现"必须
  改写成正向结构描述或正向计数句。唯一例外是 `object only, no person in frame` 这个老标记，
  代码依赖它走物件镜分支。
- **手被点名到"指尖/指节"粒度 → 手必然占满画幅**，人物头被裁掉。手部关系动作优先改成
  人物近景 + 手在画面下部小尺寸，或直接拆成道具定格特写镜。
- 正向写 `the foreground stays clear` 会**把人写没**（P30 s1 空镜事故）。
- 场景 light 槽里写 `oil lamp` 会画出金属玻璃罩马灯。灯只作为道具出现，别写进场景。
- **古装一律不许出现金属冲压件 / 现代工具**：桌面、墙面、灯具都要显式写"手工木/陶/布/锻铁"。

## 风格与判据

- 风格族表唯一权威是 `backend/app/style_presets.py` 的 `STYLE_FAMILY`（3d / photo / 2d）。
  质检判画风、出图选锚都必须查它，不要再各写一份启发式。
- 质检口径：**空镜 / 物件特写不做画风判死**（没有皮肤布纹可比对）。
- 用户审美判据 = 第一眼像不像 / 比例荒不荒唐 / 有没有多出东西，**不看 QC 分数**。
  分数只用来排序，最终以"能不能剪进成片"为准。

## 干活方式

- 先结论后依据。别写"我将会…"的过程说明，直接给结果。
- **反对整集重刷**：先定口径，再定点重出受影响的镜头。
- 可以长时间跑（用户明确接受），但每一步要能验证：日志、`qc_json`、帧文件三样对齐。
- 交付物放 `docs/`（图放 `docs/img/`），文档改动同步 README 的"本轮"小节 + CHANGELOG。