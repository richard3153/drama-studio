@echo off
setlocal
net session >nul 2>&1
if not "%errorlevel%"=="0" (
  echo Requesting administrator rights, please click YES on the UAC dialog...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo [admin] switching Drama Studio backend to the current user account...
powershell -NoProfile -ExecutionPolicy Bypass -File "D:\WFMJ\drama-studio\switch_backend_to_user.ps1"
echo.
echo Done. Log: D:\WFMJ\drama-studio\_switch_user.log
pause