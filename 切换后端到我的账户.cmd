@echo off
chcp 65001 >nul
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo 需要管理员权限，正在请求提权（会弹一次 UAC，请点是）...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo [admin] 正在把 Drama Studio 后端切换到当前用户账户启动...
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\WFMJ\drama-studio\switch_backend_to_user.ps1"
echo.
echo 日志：D:\WFMJ\drama-studio\_switch_user.log
timeout /t 10 >nul