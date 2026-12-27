# CLAUDE.md

本仓库的编码 Agent 说明统一写在 **`AGENTS.md`**，请先完整读那份，再动手。

Claude Code 专属补充（只有这几条是这边特有的）：

- **本机只有 PowerShell 7（`pwsh`），没有 bash**。工具调用请走 PowerShell；`&&` / `||` 在 PS7 可用，
  但 `export`、`[ -f ]`、heredoc 不可用。
- 如需在本机跑长任务（整集出图、批量质检），用 `Start-Process` / `Start-Job` 起后台并写日志，
  不要在一次工具调用里死等；单镜首帧 141–291 秒，双人合并镜 6–7 分钟。
- 读写数据库优先用 `backend/.venv/Scripts/python.exe` 内联脚本，**不要在 pwsh 里直接输出含中文的
  查询结果**（会崩）。
- 不要把密钥、绝对用户路径写进提交内容；`backend/data/*` 是本地产物，已在 `.gitignore`。