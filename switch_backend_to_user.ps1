# -*- coding: utf-8 -*-
# 一次性切换：把 Drama Studio 后端从「SYSTEM 账户的计划任务」改成「当前登录用户的计划任务」。
#
# 为什么需要管理员：SYSTEM 的那个计划任务（DramaStudioWatchdog）只有管理员能停用/删除，
# 它拉起来的 python 进程（SYSTEM 权限）也只有管理员能结束。
#
# 这个脚本做四件事（可重复执行，幂等）：
#   1. 结束 SYSTEM 看门狗任务（DramaStudioWatchdog）并禁用它（保留，不删除，随时能改回来）
#   2. 结束当前占着 8766 的进程
#   3. 注册用户级任务 DramaStudioUser：登录时以当前用户身份跑 watchdog.ps1
#   4. 立即启动它（8766 / 8188 会被它拉起来，之后重启后端不再需要管理员）
#
# 日志：D:\WFMJ\drama-studio\_switch_user.log

$ErrorActionPreference = "Continue"
$Root = "D:\WFMJ\drama-studio"
$Log = Join-Path $Root "_switch_user.log"
$OldTask = "DramaStudioWatchdog"
$NewTask = "DramaStudioUser"

function L([string]$m) {
    $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $m
    Add-Content -LiteralPath $Log -Value $line -Encoding UTF8
    Write-Host $line
}

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
L "=== 开始切换（admin=$isAdmin，user=$env:USERDOMAIN\$env:USERNAME）==="
if (-not $isAdmin) {
    L "[x] 没有管理员权限，什么都做不了。请用「右键 → 以管理员身份运行」再跑一次。"
    Write-Host ""
    Write-Host "没有管理员权限：请右键本文件 →「以管理员身份运行」。" -ForegroundColor Red
    Start-Sleep -Seconds 10
    exit 1
}

# 1) 停 + 禁用 SYSTEM 看门狗
$out = schtasks /End /TN $OldTask 2>&1
L "结束 $OldTask：$out"
$out = schtasks /Change /TN $OldTask /DISABLE 2>&1
L "禁用 $OldTask：$out"

# 2) 结束占着 8766 的进程（连同它拉起的 uvicorn 子进程）
$conns = @(Get-NetTCPConnection -LocalPort 8766 -State Listen -ErrorAction SilentlyContinue)
foreach ($c in $conns) {
    $procId = $c.OwningProcess
    try {
        $p = Get-Process -Id $procId -ErrorAction Stop
        L "结束 8766 监听进程 pid=$procId ($($p.ProcessName))"
        Stop-Process -Id $procId -Force -ErrorAction Stop
    } catch {
        L "[!] 结束 pid=$procId 失败：$($_.Exception.Message)"
    }
}
Start-Sleep -Seconds 3

# 3) 注册用户级任务
$ps = (Get-Command powershell.exe).Source
$action = New-ScheduledTaskAction -Execute $ps `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$Root\watchdog.ps1`"" `
    -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
try {
    Register-ScheduledTask -TaskName $NewTask -Action $action -Trigger $trigger `
        -Principal $principal -Settings $settings -Force -ErrorAction Stop | Out-Null
    L "已注册用户级任务：$NewTask（$env:USERDOMAIN\$env:USERNAME，Limited）"
} catch {
    L "[x] 注册任务失败：$($_.Exception.Message)"
}

# 4) 立刻跑起来，并等 8766 就绪
try {
    Start-ScheduledTask -TaskName $NewTask -ErrorAction Stop
    L "已启动 $NewTask"
} catch {
    L "[x] 启动任务失败：$($_.Exception.Message)"
}

$ok = $false
for ($i = 0; $i -lt 24; $i++) {
    Start-Sleep -Seconds 5
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:8766/api/projects" -UseBasicParsing -TimeoutSec 3
        if ($r.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
}
if ($ok) {
    $conn = @(Get-NetTCPConnection -LocalPort 8766 -State Listen -ErrorAction SilentlyContinue)[0]
    $procId = if ($conn) { $conn.OwningProcess } else { 0 }
    L "[ok] 8766 已就绪（pid=$procId）。以后重启后端不再需要管理员权限。"
    Write-Host ""
    Write-Host "完成：后端已由你的账户启动，8766 可用。" -ForegroundColor Green
    Write-Host "以后我（豆包）可以直接重启它，不用再找你。"
} else {
    L "[!] 8766 在两分钟内没起来，看 _watchdog.log 和 _server.err.log"
    Write-Host ""
    Write-Host "8766 没起来，请把 _switch_user.log 发给我。" -ForegroundColor Yellow
}
Start-Sleep -Seconds 6