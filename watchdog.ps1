# -*- coding: utf-8 -*-
# Drama Studio 守望进程：进程/机器重启后自动把服务拉起来并续跑被打断的任务
#
# 背景：这台机器在高负载（H3 视频 + 8G 显存换页）下会蓝屏重启（0x3B / 0x7E / 0x20001），
# 重启后后端、ComfyUI、任务全没了。这个脚本由「计划任务（系统启动时，SYSTEM 账户）」拉起，
# 不需要人登录桌面，就能把 8766 / 8188 和被打断的任务恢复起来。
#
# 做三件事：
#   1. 8766 没响应 → 启动后端
#   2. 8188 没响应 → 启动 ComfyUI（用 ComfyUI 自带 .venv，绕开桌面版自动更新）
#   3. 两边都健康 → 扫描中断任务（full_pipeline / rechain_from / batch_* / export 等），
#      按退避策略自动「继续」，最多 8 次，避免死循环刷屏烧 GPU
#
# 日志：D:\WFMJ\drama-studio\_watchdog.log

$ErrorActionPreference = "Continue"
$Root    = "D:\WFMJ\drama-studio"
$Backend = Join-Path $Root "backend"
$Py      = Join-Path $Backend ".venv\Scripts\python.exe"
$ComfyWin = "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI"
$ComfyPy  = Join-Path $ComfyWin "ComfyUI\.venv\Scripts\python.exe"
$Log     = Join-Path $Root "_watchdog.log"
$StateF  = Join-Path $Root "_watchdog_state.json"
$LockF   = Join-Path $Root "_watchdog.lock"

# 同一时间只允许一个实例（SYSTEM 任务 + 用户会话任务可能同时触发）
try {
    $lk = [System.IO.File]::Open($LockF, 'OpenOrCreate', 'ReadWrite', 'None')
} catch {
    exit 0
}

function Log([string]$msg) {
    $line = "{0}  {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $msg
    Add-Content -LiteralPath $Log -Value $line -Encoding UTF8
}

function Test-Http([string]$url) {
    # 【#339】3 秒太紧：i2v 跑着的时候整机（GPU 满 + CPU 忙）会让 uvicorn 的
    # 首字节拖到 4-8 秒，watchdog 连判 6 轮"后端死了"就强杀重启，把跑到 85%
    # 的视频任务标成「服务重启导致中断」——P20 实测 s1 因此连废两条、s13 刚
    # 提交就被杀。放宽到 10 秒，并把判死轮数提到 8 轮（见下）。
    try { $r = Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 10; return ($r.StatusCode -eq 200) }
    catch { return $false }
}

function Get-RunningTasks {
    # 队列里还有 running 的任务 = 后端只是"忙"不是"死"，此时绝不能强杀。
    try {
        $t = Invoke-RestMethod "http://127.0.0.1:8766/api/tasks?limit=10" -TimeoutSec 10
        return @($t | Where-Object { $_.status -eq "running" })
    } catch { return @() }
}

function Get-State {
    if (Test-Path $StateF) {
        try { return (Get-Content $StateF -Raw | ConvertFrom-Json) } catch {}
    }
    return [pscustomobject]@{ attempts = @{} }
}

function Save-State($s) {
    $s | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $StateF -Encoding UTF8
}

function Get-BackendProcs {
    # 只看**本项目的** uvicorn：机器上还跑着别的项目（bazi-paipan 也开
    # `-m uvicorn app.main:app`，端口 8001）。之前只匹配 "uvicorn app.main:app"
    # 会把它当成本项目的后端 → 永远"已有后端在启动"，8766 再也起不来（实测卡 16 分钟）。
    # 只认**本机 8766** 的 uvicorn：临时实例（--port 8767 等）也带 drama-studio 路径，
    # 放宽到路径会把它当成"后端在启动"，8766 反而永远起不来（实测切换账户后卡死）。
    $procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue
    return @($procs | Where-Object {
        $_.CommandLine -and $_.CommandLine -match 'uvicorn\s+app\.main:app' -and
        ($_.CommandLine -match '(--port\s+|port=)8766(\s|$)' -or
         ($_.CommandLine -match 'drama-studio' -and $_.CommandLine -notmatch '(--port|port=)\s*\d{4}'))
    })
}

function Test-BackendStarting {
    return ((Get-BackendProcs).Count -gt 0)
}

function Start-Backend {
    if (-not (Test-Path $Py)) { Log "[err] 后端 python 不存在：$Py"; return }
    if (Test-BackendStarting) { Log "[wait] 已有后端进程在启动，等它就绪"; return }
    Log "[run] 启动后端 8766"
    Start-Process -FilePath $Py `
        -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8766" `
        -WorkingDirectory $Backend `
        -RedirectStandardOutput (Join-Path $Root "_server.out.log") `
        -RedirectStandardError (Join-Path $Root "_server.err.log") `
        -WindowStyle Hidden
}

function Start-Comfy {
    if (-not (Test-Path $ComfyPy)) { Log "[err] ComfyUI python 不存在：$ComfyPy"; return }
    Log "[run] 启动 ComfyUI 8188"
    Start-Process -FilePath $ComfyPy `
        -ArgumentList "-u", "-s", "ComfyUI\main.py", "--enable-manager",
                      "--extra-model-paths-config", "D:\Comfy-Desktop\extra_paths.yaml",
                      "--user-directory", (Join-Path $ComfyWin "ComfyUI\user") `
        -WorkingDirectory $ComfyWin `
        -RedirectStandardOutput (Join-Path $ComfyWin "_comfy_manual.out.log") `
        -RedirectStandardError (Join-Path $ComfyWin "_comfy_manual.err.log") `
        -WindowStyle Hidden
}

# 【#283】原来只续跑"整集/整链"级任务，单件资产生成（asset / asset_board / shot_frame /
# shot_video）被打断后永远停在 interrupted：P14 冒烟实测 9 条资产任务在 37% 处全灭，
# 守望把后端拉起来了却一条都没续，流程表面"没报错"实际停摆，只能人工逐条点继续。
# 这几类都是幂等的（产物文件 + DB 字段各自覆盖写），续跑安全。
$RESUMABLE = @("full_pipeline", "rechain_from", "batch_frames", "batch_videos",
               "batch_transitions", "bake", "export_final", "tts", "breakdown", "script",
               "outline", "asset", "asset_board", "shot_frame", "shot_video",
               "episode_qc", "stitch", "edit_render",
               # 【#365】合成图/空景这两类也是幂等的（只补缺的镜头/角度），P25 实测
               # 后端一崩（0xc0000005）batch_plates 就停在 interrupted，守望不认这两个
               # 类型，33 镜合成图只能人工一条条点「继续」。
               "batch_plates", "shot_plate", "scene_angles",
               # 【#384】角色锚点库（8 动作 / 8 表情 / 8 配饰 / 表情公式库 59 条）也是幂等的：
               # 产物按 (角色, 槽位) 编号落盘，重跑只覆盖同名文件。本轮实测后端在
               # `ssl.create_default_context()` 上随机 access violation 崩溃，一条 8 张的
               # 动作任务跑到 3/8 就断，而守望不认这个类型 → 只能人工点「继续」。
               # 注意：续跑走 redo=false，只补缺项，已经出好的不会被重画。
               "character_library")

Log "watchdog 启动（pid=$PID）"
$script:beWait = 0

while ($true) {
    try {
        $beUp = Test-Http "http://127.0.0.1:8766/api/projects"
        if (-not $beUp) {
            $bp = Get-BackendProcs
            if ($bp.Count -gt 0) {
                # 进程在、端口不在：可能是冷启动，也可能是僵死的 uvicorn。
                # 连续 6 轮（≈4.5 分钟）都不响应就强杀重来，否则会永久卡住。
                $script:beWait = $script:beWait + 1
                $runNow = Get-RunningTasks
                if ($runNow.Count -gt 0) {
                    # 有任务正在跑：后端只是慢，重启等于把几十分钟的视频白扔
                    Log "[hold] 后端响应慢但队列里有 $($runNow.Count) 条 running（#$($runNow[0].id) $($runNow[0].type)），不强杀"
                    $script:beWait = 0
                } elseif ($script:beWait -ge 8) {
                    Log "[kill] 后端进程存在但 8766 不响应，强杀重启"
                    $bp | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
                    $script:beWait = 0
                    Start-Sleep -Seconds 2
                } else {
                    Log "[wait] 后端进程在启动（第 $script:beWait 轮等待）"
                }
            } else {
                $script:beWait = 0
            }
            if ((Get-BackendProcs).Count -eq 0) { Start-Backend }
            # 给冷启动留足时间，别在 30 秒内又判死
            for ($i = 0; $i -lt 12; $i++) {
                Start-Sleep -Seconds 5
                if (Test-Http "http://127.0.0.1:8766/api/projects") { $beUp = $true; $script:beWait = 0; Log "[ok] 后端就绪"; break }
            }
        } else {
            $script:beWait = 0
        }

        $cfUp = Test-Http "http://127.0.0.1:8188/system_stats"
        if (-not $cfUp) {
            Start-Comfy
            # ComfyUI 冷启动要 2-3 分钟，别在这期间反复拉起
            for ($i = 0; $i -lt 40; $i++) {
                Start-Sleep -Seconds 6
                if (Test-Http "http://127.0.0.1:8188/system_stats") { Log "[ok] ComfyUI 就绪"; break }
            }
            $cfUp = Test-Http "http://127.0.0.1:8188/system_stats"
        }

        if ($beUp -and $cfUp) {
            $tasks = $null
            try { $tasks = Invoke-RestMethod "http://127.0.0.1:8766/api/tasks?limit=25" -TimeoutSec 8 } catch {}
            $running = @($tasks | Where-Object { $_.status -in @("running", "pending") })
            if ($running.Count -eq 0 -and $tasks) {
                $state = Get-State
                foreach ($t in ($tasks | Where-Object { $_.status -eq "interrupted" -and $RESUMABLE -contains $_.type })) {
                    $key = [string]$t.id
                    # 进度回执：任务只要真的往前走了（比如整条流水线又完成了两镜），
                    # 就把重试次数清零——否则蓝屏几次就把 8 次额度耗光，
                    # 明明每次都在稳步推进，守望却不敢再续跑。
                    $pNow = [double]$t.progress
                    $prev = $state.attempts.$key
                    $n = 0
                    $pPrev = -1.0
                    if ($prev -ne $null) {
                        if ($prev -is [int] -or $prev -is [long] -or $prev -is [double]) {
                            $n = [int]$prev
                        } else {
                            $n = [int]$prev.n
                            $pPrev = [double]$prev.p
                        }
                    }
                    if ($pNow -gt $pPrev + 0.005 -and $pPrev -ge 0) { $n = 0 }
                    if ($n -ge 40) { Log "[skip] 任务 #$($t.id) 已续跑 $n 次，停止自动重试"; continue }
                    # 退避：第 n 次重试要等 n*3 分钟，避免一崩就立刻再崩
                    if ($t.finished_at) {
                        try {
                            $ft = [datetime]::Parse($t.finished_at)
                            if (((Get-Date) - $ft).TotalMinutes -lt ($n * 3)) { continue }
                        } catch {}
                    }
                    try {
                        Invoke-RestMethod "http://127.0.0.1:8766/api/tasks/$($t.id)/retry" -Method Post `
                            -ContentType "application/json" -Body "{}" -TimeoutSec 15 | Out-Null
                        $state.attempts | Add-Member -NotePropertyName $key -NotePropertyValue @{ n = ($n + 1); p = $pNow } -Force
                        Save-State $state
                        Log "[resume] 任务 #$($t.id) $($t.type) 第 $($n+1) 次继续（进度 $([math]::Round($pNow*100,1))%）"
                    } catch {
                        Log "[warn] 任务 #$($t.id) 继续失败：$($_.ErrorDetails.Message)"
                    }
                    break   # 一次只拉一条，避免并发抢 GPU
                }
            }
        }
    } catch {
        Log "[err] $($_.Exception.Message)"
    }
    Start-Sleep -Seconds 45
}