@echo off
chcp 65001 >nul
REM 停止 Drama Studio 后端（释放 8766；不动 ComfyUI / Ollama）
echo 正在查找占用 8766 的进程...
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 8766 -State Listen -ErrorAction SilentlyContinue; if (-not $c) { Write-Host '服务未在运行。'; exit 0 }; $c | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { Write-Host ('停止 PID ' + $_); Stop-Process -Id $_ -Force }; Start-Sleep -Seconds 2; Write-Host '已停止。' -ForegroundColor Green"
pause