"""ComfyUI 进程守护：进程崩溃/被系统杀掉后，后端自己把它拉起来。

为什么要有这个（2026-11-26 现场）：ComfyUI 在 8G 卡上跑 H3 长采样时被
`access violation reading 0x…`（comfy_aimdo host_buffer.truncate）打死，
进程表里 python 数归零、8188 拒绝连接；后端所有后续任务（首帧/IPAdapter、
视频）全部报 "All connection attempts failed" 并中断，用户看到的只有
「已中断」，根因（ComfyUI 根本不在）没人知道。
原方案靠计划任务 ComfyUI-Watchdog 每 2 分钟跑 run_comfyui.vbs，但该 vbs 的
`sh.Run` 在本机起不来子进程（boot 日志 22:22 之后从未更新），等于形同虚设。

策略：
- 每 interval 秒看一次 8188 是否可连（秒级开销，不碰 GPU）；
- 不可连时先数 ComfyUI 进程：>0 说明正在启动（冷启动实测 7-14 分钟），等它；
- 进程也没有 → 查冷却时间（启动日志文件时间戳），冷却期内不重复拉起，
  冷却结束仍不在才 Popen 启动，并追加到 backend/_comfy_boot.log；
- 所有状态写 data/.comfy_supervisor.json，供 /api/health 与前端展示。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from ..config import (BASE_DIR, COMFYUI_DIR, COMFYUI_PYTHON,
                      COMFYUI_URL, DATA_DIR, EXTRA_MODEL_PATHS)

STATE_FILE = DATA_DIR / ".comfy_supervisor.json"
BOOT_COOLDOWN = 900.0          # 冷启动 7-14 分钟，冷却期内不重复拉起
HANG_LIMIT = 240.0             # 端口在监听但 HTTP 连续不回包超过这个时长 = 卡死
HANG_QUIET = 180.0             # 启动日志连续不写超过这个时长 = 主循环已经不在跑
# 【#121】冷启动卡死：进程在、8188 还没起来、启动日志长时间完全没有新行
# （实测卡在 ComfyUI-Manager 的 GitPython 阶段，一口气 14–16 分钟不动）
STALL_MIN_AGE = 90.0           # 距拉起至少 90 秒才允许判"启动卡死"，避开刚 fork 的空窗
STALL_QUIET = 210.0            # 启动日志连续 210 秒没有新输出 = 启动流程已经停住
# 【#121】进程崩了（8G 上 H3 采样被打死/OOM）不应该再等满 900 秒冷启动冷却：
# 那 15 分钟里任务一直挂着 running、GPU 空转，用户以为程序卡死。改成 120 秒就重拉，
# 只有连续崩溃（15 分钟内 ≥3 次）才回退到 900 秒长冷却，防崩溃循环把机器拖死。
RECOVER_DELAY = 120.0
MAX_CRASH_RESTARTS = 3
_PWSH = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
# PATH 常缺 System32（本机实测 netstat/taskkill 直接找不到），守护里一律用绝对路径
_SYS32 = Path(os.environ.get("WINDIR") or r"C:\Windows") / "System32"
_NETSTAT = str(_SYS32 / "netstat.exe")
_TASKKILL = str(_SYS32 / "taskkill.exe")
_CREATE_NO_WINDOW = 0x08000000
_CREATE_NEW_GROUP = 0x00000200
_BOOT_LOG = BASE_DIR / "_comfy_boot.log"
_BOOT_ERR = BASE_DIR / "_comfy_boot_err.log"

# 内存态：最近一次判定结果与时间，供 /api/health 快照
_state = {"comfy": "unknown", "checked_at": 0.0, "restarts": 0}
# 端口在监听、HTTP 却一直不回包的那段"疑似卡死"时间戳（2026-11-29 现场）
_hang_since = 0.0
# 连续多少次"启动卡死"自动重拉（见到 up 就清零；连爆 3 次停下来等人）
_stall_restarts = 0
MAX_STALL_RESTARTS = 3


def _host_port() -> tuple[str, int]:
    u = urlparse(COMFYUI_URL)
    return u.hostname or "127.0.0.1", u.port or 8188


def port_open(timeout: float = 8.0) -> bool:
    host, port = _host_port()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def listen_present() -> bool:
    """8188 是否仍处于 LISTEN（有进程占着端口）。

    意义：WAN 采样时 ComfyUI 主循环被占满，accept/HTTP 会暂时不回包，
    port_open 就会判"不通"；但只要端口还在 LISTEN，就说明进程活着、
    只是忙——绝不能当"进程不在"去重复拉起（会把采样打断、history 截断）。
    """
    _, port = _host_port()
    try:
        out = subprocess.run([_NETSTAT, "-ano", "-p", "TCP"],
                             capture_output=True, timeout=20,
                             creationflags=_CREATE_NO_WINDOW)
    except Exception:
        return False
    # 【#121】中文 Windows 的 netstat 表头是 GBK，text=True 按 UTF-8 解码会直接抛
    # UnicodeDecodeError（线程里炸掉、stdout 为空），于是"端口在监听"被误判成不在。
    # 直接按字节找：状态列 LISTENING 不随语言翻译，本地地址列是纯 ASCII。
    data = out.stdout or b""
    if isinstance(data, str):        # 少数环境返回 str 的兜底
        return any(f":{port} " in line and "LISTENING" in line.upper()
                   for line in data.splitlines())
    needle = f":{port} ".encode()
    return any(needle in line and b"LISTENING" in line.upper()
               for line in data.split(b"\r\n"))


def http_ok(timeout: float = 3.0) -> bool:
    """HTTP 层真的回包了（/system_stats 200）。

    只测 TCP 不够：2026-11-29 实测 ComfyUI 主循环卡死时 8188 仍在 LISTEN、
    连接能建（backlog 还没满），但一个 HTTP 请求也回不来——只测端口就会把它
    当成"还在忙，等它"，于是一等等了 1.5 小时，7 个资产任务全在等 900s 超时。
    """
    try:
        with urllib.request.urlopen(f"{COMFYUI_URL.rstrip('/')}/system_stats",
                                    timeout=timeout) as r:
            return int(getattr(r, "status", 200)) == 200
    except Exception:
        return False


def _log_quiet() -> float:
    """启动日志多久没写过（秒）。ComfyUI 是 -u 直出，采样/加载都会持续刷进度。"""
    try:
        return time.time() - _BOOT_LOG.stat().st_mtime
    except Exception:
        return 1e9


def proc_count() -> int:
    """数 ComfyUI 的 python 进程；-1 表示查不到（此时按"可能在启动"处理，不乱拉）。"""
    cmd = ("@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
           "Where-Object { $_.CommandLine -like '*ComfyUI*main.py*' }).Count")
    try:
        out = subprocess.run([_PWSH, "-NoProfile", "-NonInteractive", "-Command", cmd],
                             capture_output=True, text=True, timeout=30,
                             creationflags=_CREATE_NO_WINDOW)
        return int((out.stdout or "").strip() or 0)
    except Exception:
        return -1


def _read_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_state(**kv):
    st = _read_state()
    st.update(kv)
    try:
        STATE_FILE.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _boot_age() -> float:
    """距上一次启动尝试 / 日志最后写入的时间（秒）。"""
    last = max(float(_read_state().get("last_start") or 0),
               _BOOT_LOG.stat().st_mtime if _BOOT_LOG.exists() else 0.0)
    return time.time() - last if last else 1e9


def _launch_spec() -> tuple[Path, Path, list[str]]:
    """拉起前按后台配置现算启动参数（cwd, python, args）。

    为什么不在导入期算：config.COMPYUI_LAUNCH_ARGS 是进程启动时求值的常量，
    面板把注意力后端改成 sage 之后，旧实现即便点了「重启 ComfyUI」，
    新进程仍以旧参数（pytorch）起来——配置写着 sage 但没生效，还看不出原因。
    现在每次拉起都读 settings：改完注意力/安装目录/extra_paths，点重启即生效。
    """
    try:
        from .. import settings as _S
        srv = _S.load().get("server") or {}
        acc = _S.load().get("accel") or {}
    except Exception:
        srv, acc = {}, {}
    comfy_dir = Path(str(srv.get("comfyui_dir") or COMFYUI_DIR))
    python = Path(str(COMFYUI_PYTHON))
    if comfy_dir != Path(COMFYUI_DIR):      # 面板换了安装目录 → python 跟着换
        python = comfy_dir / "ComfyUI" / ".venv" / "Scripts" / "python.exe"
    extra = str(srv.get("extra_model_paths") or EXTRA_MODEL_PATHS)
    args = ["-u", "-s", r"ComfyUI\main.py", "--enable-manager",
            "--extra-model-paths-config", extra,
            "--user-directory", str(comfy_dir / "ComfyUI" / "user")]
    # 【#309 借鉴 tela 的 `--preview`】ComfyUI 默认 `--preview-method none`，一个预览帧
    # 都不推；打开 auto（latent2rgb，纯数学近似、几乎不吃显存）后，采样途中会把
    # 潜空间解码成 384px 小图经 /ws 推出来 → 后端落 data/_preview/last.png → 前端可看。
    # 这是"看得见在画什么"的体验层，不影响出图质量，也不额外加载模型。
    pm = str(srv.get("preview_method") or "auto").strip() or "auto"
    if pm.lower() != "none":
        args += ["--preview-method", pm.split(":")[0],
                 "--preview-size", str(int(srv.get("preview_size") or 384))]
    if str(acc.get("attention") or "").lower() == "sage":
        args.append("--use-sage-attention")
    # 【#429k】显存档位：低显存时让 ComfyUI 主动让路（见 adapters/comfy_vram_profile.py）。
    # 只认本机 cli_args.py 里真实存在的参数，不认识的跳过并写日志——
    # 网上流传的 `--gpu-memory-utilization` 在 ComfyUI 里不存在，传了会让 argparse 直接退出。
    try:
        from .comfy_vram_profile import args_for, format_notes
        _prof = str(srv.get("comfy_vram_profile") or "auto")
        _hr = srv.get("comfy_vram_headroom_gb")
        _va, _notes = args_for(_prof, _hr, comfy_dir)
        if _va:
            args += _va
        print(format_notes(_prof, _notes, _va), flush=True)
    except Exception as _e:
        print(f"[vram-profile] 档位参数计算失败，按 auto 拉起：{_e}", flush=True)
    return comfy_dir, python, args


def _start() -> bool:
    comfy_dir, python, args = _launch_spec()
    if not python.exists():
        print(f"[comfy-supervisor] 启动失败：找不到 {python}")
        return False
    _BOOT_LOG.parent.mkdir(parents=True, exist_ok=True)
    try:
        fout = open(_BOOT_LOG, "ab")
        ferr = open(_BOOT_ERR, "ab")
        # 【#315】必须给子进程强制 UTF-8。Windows 中文环境下 python 的 stdout/stderr 走 GBK，
        # 任何一个 custom node 在 import 期 print/log 一个 emoji（例如 `Comfyui-Index-TTS2`
        # 的 🎙）都会抛 UnicodeEncodeError；更坑的是 ComfyUI 打这条警告时自己又写 GBK stderr，
        # 二次抛错直接把进程打死——表现就是"点了重启，ComfyUI 再也起不来"，日志里看不到根因。
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        p = subprocess.Popen(
            [str(python), *args],
            cwd=str(comfy_dir), stdout=fout, stderr=ferr, stdin=subprocess.DEVNULL,
            env=env,
            creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_GROUP)
        _write_state(last_start=time.time(), pid=p.pid)
        # 记录拉起时间（进程崩溃后按"最近 15 分钟崩了几次"决定是 2 分钟重拉还是长冷却）
        try:
            st = _read_state()
            times = [float(x) for x in (st.get("restart_times") or [])]
        except Exception:
            times = []
        times = ([t for t in times if time.time() - t < 900] + [time.time()])[-10:]
        _write_state(restart_times=times)
        print(f"[comfy-supervisor] ComfyUI 进程不在，已拉起 pid={p.pid}（冷启动约 7-14 分钟）"
              f" args={' '.join(args)}")
        return True
    except Exception as e:
        print(f"[comfy-supervisor] 拉起失败：{e}")
        return False


def _is_managed(alive_pids: list[int]) -> bool:
    """当前这组 ComfyUI 进程是不是我们拉起的（防把用户手动开的实例当卡死杀掉）。

    判据两条任一成立：
    - state 里记的 pid 还活着（venv 启动器 + 主进程双 pid 时，启动器那个也在列表里）；
    - 最近 30 分钟内由本守护拉起过（进程 pid 对不上时的兜底）。
    """
    st = _read_state()
    pid = int(st.get("pid") or 0)
    if pid and pid in alive_pids:
        return True
    last = float(st.get("last_start") or 0)
    return bool(last) and (time.time() - last) < 1800


def ensure(force: bool = False) -> str:
    """一次巡检：up / starting / cooldown / started / restarting-hung / start-failed。"""
    global _hang_since, _stall_restarts
    if http_ok():
        _hang_since = 0.0
        _stall_restarts = 0
        _state.update(comfy="up", checked_at=time.time())
        return "up"
    if port_open(1.5) or listen_present():
        # 端口在监听但 HTTP 不回包：正常采样时 ComfyUI 主循环被占满也会这样，
        # 但如果"HTTP 不通 + 启动日志几分钟不写"，就是主循环已经卡死（不是忙）。
        # 只测端口的老实现会永远判 starting，守护形同虚设——这里把等待变成有上限的观察。
        if not _hang_since:
            _hang_since = time.time()
            _state.update(comfy="starting", checked_at=time.time())
            return "starting"
        hung_for = time.time() - _hang_since
        quiet = _log_quiet()
        if hung_for >= HANG_LIMIT and quiet >= HANG_QUIET:
            print(f"[comfy-supervisor] ComfyUI 端口在监听但 HTTP 已 {int(hung_for)}s 不回包、"
                  f"日志 {int(quiet)}s 无输出 → 判定卡死，重启")
            ok = restart()
            _hang_since = 0.0
            _state.update(comfy="starting" if ok else "down", checked_at=time.time(),
                          restarts=int(_state.get("restarts", 0)) + (1 if ok else 0),
                          note="端口假活，已强制重启")
            return "restarting-hung" if ok else "start-failed"
        _state.update(comfy="starting", checked_at=time.time())
        return "starting"
    _hang_since = 0.0
    n = proc_count()
    if n > 0:
        # 【#121】进程在、端口没监听、启动日志长时间一声不吭 = 冷启动卡死。
        # 实测卡在 ComfyUI-Manager 的 GitPython 阶段（14–16 分钟一行不出），
        # 旧逻辑只会一直报 starting，等用户自己发现 8188 永不就绪。
        alive = _comfy_pids()
        age = _boot_age()
        quiet = _log_quiet()
        if _is_managed(alive) and age >= STALL_MIN_AGE and quiet >= STALL_QUIET:
            if _stall_restarts >= MAX_STALL_RESTARTS:
                _state.update(comfy="stalled-giveup", checked_at=time.time(),
                              note=f"启动连续卡死 {_stall_restarts} 次，已停止自动重拉，请手动点「重启 ComfyUI」")
                print("[comfy-supervisor] 启动连续卡死，暂停自动重拉（请手动重启）")
                return "stalled-giveup"
            _stall_restarts += 1
            print(f"[comfy-supervisor] 启动日志已 {int(quiet)}s 无输出、8188 未监听 → "
                  f"判定冷启动卡死，第 {_stall_restarts} 次强杀重拉")
            ok = restart()
            _state.update(comfy="starting" if ok else "down", checked_at=time.time(),
                          restarts=int(_state.get("restarts", 0)) + (1 if ok else 0),
                          note="冷启动卡死（日志静默），已强杀重拉")
            return "restarting-stalled" if ok else "start-failed"
        _state.update(comfy="starting", checked_at=time.time())
        return "starting"
    if n < 0:
        _state.update(comfy="unknown", checked_at=time.time())
        return "unknown"
    age = _boot_age()
    if not force:
        # 进程已经没了：最近 15 分钟内崩了 ≥3 次才用长冷却，否则 120 秒就重拉
        times = [float(x) for x in (_read_state().get("restart_times") or [])]
        crashes = len([t for t in times if time.time() - t < 900])
        delay = BOOT_COOLDOWN if crashes >= MAX_CRASH_RESTARTS else RECOVER_DELAY
        if age < delay:
            _state.update(comfy="cooldown", checked_at=time.time(),
                          note=f"进程不在，{int(delay - age)}s 后自动重拉")
            return "cooldown"
    ok = _start()
    _state.update(comfy="starting" if ok else "down", checked_at=time.time(),
                  restarts=int(_state.get("restarts", 0)) + (1 if ok else 0))
    return "started" if ok else "start-failed"


def _comfy_pids() -> list[int]:
    cmd = ("@(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
           "Where-Object { $_.CommandLine -like '*ComfyUI*main.py*' } | "
           "Select-Object -ExpandProperty ProcessId) -join ','")
    try:
        out = subprocess.run([_PWSH, "-NoProfile", "-NonInteractive", "-Command", cmd],
                             capture_output=True, text=True, timeout=30,
                             creationflags=_CREATE_NO_WINDOW)
        return [int(x) for x in (out.stdout or "").strip().split(",") if x.strip().isdigit()]
    except Exception:
        return []


def restart() -> bool:
    """按最新启动参数重启 ComfyUI（改注意力后端/路径后面板用；调用方负责先判队列空闲）。"""
    pids = _comfy_pids()
    for pid in pids:
        try:
            subprocess.run([_TASKKILL, "/PID", str(pid), "/F"],
                           capture_output=True, timeout=15,
                           creationflags=_CREATE_NO_WINDOW)
        except Exception:
            pass
    time.sleep(3)
    _write_state(last_start=0)
    ok = _start()
    _state.update(comfy="starting" if ok else "down", checked_at=time.time())
    return ok


def snapshot() -> dict:
    # 只探 1.5s：/api/health 被前端 15s 轮询一次，ComfyUI 挂掉时若用默认 8s
    # 超时，健康请求会一直压在 8 秒上、和标看护的 socket 抢线程池。
    # 判"up"用 HTTP 而不是 TCP：端口假活（卡死）时 TCP 照样连得上，会骗出假的 up。
    up = http_ok(1.5)
    return {
        "state": "up" if up else _state["comfy"],
        "checked_at": _state["checked_at"],
        "restarts": _state["restarts"],
        "boot_age_s": 0 if up else round(_boot_age(), 1),
    }


async def supervisor_loop(interval: float = 60.0):
    """后端启动即挂载：ComfyUI 掉了就自己续上，不再依赖 (已失效的) vbs 计划任务。"""
    await asyncio.sleep(5)
    while True:
        try:
            r = await asyncio.to_thread(ensure)
            if r == "started":
                print("[comfy-supervisor] 已重启 ComfyUI，端口就绪前任务请稍后再点「继续」")
            elif r == "restarting-hung":
                print("[comfy-supervisor] ComfyUI 卡死已强制重启（端口假活），冷启动期间任务请稍后再点「继续」")
            elif r == "restarting-stalled":
                print("[comfy-supervisor] 冷启动卡死已强杀重拉（启动日志长时间静默），端口就绪前任务请稍后再点「继续」")
        except Exception as e:
            print(f"[comfy-supervisor] 巡检异常：{e}")
        await asyncio.sleep(interval)
