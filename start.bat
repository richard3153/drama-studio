@echo off
chcp 65001 >nul
REM Drama Studio 一键启动：转交 start.ps1（已在运行则直接打开浏览器）
REM 用绝对路径找 Windows PowerShell，PATH 被裁剪的环境里也能起来；找不到就退回 pwsh
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS%" set "PS=pwsh"
"%PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1"
if errorlevel 1 pause