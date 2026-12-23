@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Requesting administrator rights...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo [admin] Restarting Drama Studio backend on 8766 ...
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\WFMJ\drama-studio\_restart_admin.ps1"
echo.
echo Done. Log: D:\WFMJ\drama-studio\_restart_admin.log
timeout /t 6 >nul