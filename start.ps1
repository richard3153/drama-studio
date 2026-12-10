# Drama Studio 一键启动（#191，借鉴 Tela-H3-Studio 的 bootstrap 思路）
#
# 为什么要有这个脚本：原来 start.bat 每次启动都跑一遍 pip install，端口被占时
# 只在黑窗里甩一句 "address already in use"；服务起来之后还得手动开浏览器。
# 这里把「已在运行 / 建环境 / 装依赖 / 构前端 / 起服务 / 等健康 / 开浏览器」串起来，
# 每一步都给中文结论，失败时直接把日志尾部打出来。
#
# 依赖安装按 requirements.txt 的 MD5 指纹判断要不要重装：文件没改就跳过，
# 改过才装（避免每次启动都花几十秒在 pip 上）。

$ErrorActionPreference = "Continue"
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
} catch {}

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Backend = Join-Path $Root "backend"
$Py = Join-Path $Backend ".venv\Scripts\python.exe"
$Url = "http://127.0.0.1:8766"

function Test-Up {
    try {
        $r = Invoke-WebRequest "$Url/api/projects" -UseBasicParsing -TimeoutSec 2
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}

Write-Host "============================================" -ForegroundColor Cyan
Write-Host "  Drama Studio 本地创作台" -ForegroundColor Cyan
Write-Host "============================================" -ForegroundColor Cyan

if (Test-Up) {
    Write-Host "[ok] 服务已经在运行，直接打开：$Url" -ForegroundColor Green
    Start-Process $Url
    Start-Sleep -Seconds 1
    exit 0
}

# ---- 1. Python 环境 ----
if (-not (Test-Path $Py)) {
    Write-Host "[init] 没找到虚拟环境，正在创建（首次约 1 分钟）..." -ForegroundColor Yellow
    $sysPy = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $sysPy) {
        Write-Host "[err] 找不到 python。请先安装 Python 3.10+ 并勾选 Add to PATH。" -ForegroundColor Red
        Read-Host "按回车退出"
        exit 1
    }
    & $sysPy -m venv (Join-Path $Backend ".venv")
    if (-not (Test-Path $Py)) {
        Write-Host "[err] 虚拟环境创建失败，请检查 Python 安装。" -ForegroundColor Red
        Read-Host "按回车退出"
        exit 1
    }
}

# ---- 2. 依赖（指纹不变就跳过） ----
$Req = Join-Path $Backend "requirements.txt"
$Stamp = Join-Path $Backend ".venv\.req.stamp"
$needInstall = $true
if ((Test-Path $Req) -and (Test-Path $Stamp)) {
    $cur = (Get-FileHash $Req -Algorithm MD5).Hash
    if ((Get-Content $Stamp -Raw -ErrorAction SilentlyContinue).Trim() -eq $cur) { $needInstall = $false }
}
if ($needInstall) {
    Write-Host "[deps] 安装/更新依赖（清华镜像，首次约 1~3 分钟）..." -ForegroundColor Yellow
    & $Py -m pip install -q -r $Req -i https://pypi.tuna.tsinghua.edu.cn/simple --no-warn-script-location
    if ($LASTEXITCODE -eq 0 -and (Test-Path $Req)) {
        (Get-FileHash $Req -Algorithm MD5).Hash | Set-Content $Stamp -Encoding ASCII
    } else {
        Write-Host "[warn] 依赖安装有报错，继续尝试启动（缺包会在日志里体现）。" -ForegroundColor DarkYellow
    }
} else {
    Write-Host "[deps] 依赖未变化，跳过安装" -ForegroundColor DarkGray
}

# ---- 3. 前端 dist ----
$Dist = Join-Path $Root "frontend\dist\index.html"
if (-not (Test-Path $Dist)) {
    $npm = (Get-Command npm -ErrorAction SilentlyContinue).Source
    if ($npm) {
        Write-Host "[web] 没找到 dist，正在构建前端（约 5~30 秒）..." -ForegroundColor Yellow
        Push-Location (Join-Path $Root "frontend")
        if (-not (Test-Path "node_modules")) { & $npm install --silent }
        & $npm run build
        Pop-Location
    } else {
        Write-Host "[warn] 没有 dist 且找不到 npm：界面打不开，只能访问 $Url/docs" -ForegroundColor DarkYellow
    }
}

# ---- 4. 起服务 ----
Write-Host "[run] 启动后端（冷启动约 30 秒）..." -ForegroundColor Cyan
$outLog = Join-Path $Root "_server.out.log"
$errLog = Join-Path $Root "_server.err.log"
$proc = Start-Process -FilePath $Py `
    -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8766" `
    -WorkingDirectory $Backend `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog `
    -PassThru -WindowStyle Hidden

# ---- 5. 等健康检查 ----
$ok = $false
for ($i = 0; $i -lt 45; $i++) {
    Start-Sleep -Seconds 2
    if ($proc.HasExited) { break }
    if (Test-Up) { $ok = $true; break }
}

if ($ok) {
    Write-Host ""
    Write-Host "[ok] 服务就绪：$Url" -ForegroundColor Green
    Write-Host "     进程 PID $($proc.Id)；关闭本窗口不影响服务。" -ForegroundColor DarkGray
    Write-Host "     停止服务：运行 stop.bat，或 Stop-Process -Id $($proc.Id)" -ForegroundColor DarkGray
    Start-Process $Url
} else {
    Write-Host ""
    Write-Host "[err] 启动失败（进程$(if ($proc.HasExited) { '已退出' } else { '仍在跑但没响应健康检查' })），日志尾部：" -ForegroundColor Red
    if (Test-Path $errLog) { Get-Content $errLog -Tail 25 }
    if ((Test-Path $outLog) -and -not (Get-Content $errLog -Tail 1 -ErrorAction SilentlyContinue)) {
        Get-Content $outLog -Tail 25
    }
    Write-Host ""
    Write-Host "常见原因：端口 8766 被别的进程占用 / ComfyUI 未启动 / 依赖缺失。" -ForegroundColor Yellow
    Read-Host "按回车退出"
    exit 1
}