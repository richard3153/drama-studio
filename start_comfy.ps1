# 稳定启动 ComfyUI（绕开桌面版的自动更新）
#
# 为什么不用 ComfyUI Desktop 启动：#236 那次中断的根因就是桌面版在渲染过程中自动更新
# （装 comfy-agent 22.23，耗时 32 分钟），更新完 standalone-env 里 torch 没了，
# 8188 直接退出，正在跑的 42 镜重链被判"服务重启导致中断"。
#
# 这里直接用 ComfyUI 自带的那套 venv（ComfyUI\.venv，torch 2.12.1+cu130 就在里面），
# 参数与桌面版启动时一致（--enable-manager / extra_paths.yaml / user-directory），
# 桌面版更新不碰这个 venv，所以渲染不会被打断。

$ErrorActionPreference = "Continue"

$Win = "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI"
$Py  = Join-Path $Win "ComfyUI\.venv\Scripts\python.exe"
$Log = Join-Path $Win "_comfy_manual.out.log"
$Err = Join-Path $Win "_comfy_manual.err.log"

function Test-Comfy {
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:8188/system_stats" -UseBasicParsing -TimeoutSec 2
        return ($r.StatusCode -eq 200)
    } catch { return $false }
}

if (Test-Comfy) {
    Write-Host "[ok] ComfyUI 已在 8188 运行" -ForegroundColor Green
    exit 0
}

if (-not (Test-Path $Py)) {
    Write-Host "[err] 找不到 ComfyUI 的 python：$Py" -ForegroundColor Red
    exit 1
}

Write-Host "[run] 启动 ComfyUI（冷启动 2-3 分钟，节点多）..." -ForegroundColor Cyan
Start-Process -FilePath $Py `
    -ArgumentList "-u", "-s", "ComfyUI\main.py", "--enable-manager",
                  "--extra-model-paths-config", "D:\Comfy-Desktop\extra_paths.yaml",
                  "--user-directory", (Join-Path $Win "ComfyUI\user") `
    -WorkingDirectory $Win `
    -RedirectStandardOutput $Log -RedirectStandardError $Err `
    -WindowStyle Hidden

for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 3
    if (Test-Comfy) {
        Write-Host "[ok] ComfyUI 就绪：http://127.0.0.1:8188" -ForegroundColor Green
        exit 0
    }
}

Write-Host "[err] 3 分钟没起来，日志尾部：" -ForegroundColor Red
Get-Content $Err -Tail 20
exit 1