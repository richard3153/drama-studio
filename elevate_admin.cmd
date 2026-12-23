@echo off
setlocal
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Requesting administrator rights...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo [admin] Drama Studio boot-recovery setup. You will be asked for the Windows logon password.
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\WFMJ\drama-studio\_elevate.ps1"
echo.
echo Done. Log: D:\WFMJ\drama-studio\_elevate.log
timeout /t 8 >nul