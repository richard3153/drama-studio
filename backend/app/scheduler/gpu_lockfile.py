"""跨进程显存锁（#429m）：把"同一时刻只有一个 ComfyUI 提交在飞"从进程内扩到整机。

为什么还要这一层
================
进程内已经有两道锁，都只在本后端进程里成立：

1. `scheduler.queue._heavy_lock`：按任务类型（`_GPU_TYPES` 白名单）串行；
2. `adapters.comfyui_adapter._GATES`：兜住绕过队列直调 adapter 的路径。

本机真实发生的打崩却都是**跨进程**的（#429k4 现场）：

- 手工跑的探针脚本（`_ab429k_video.py` / `_watch_pid.py`）与后端任务同时提交，
  8G 卡在主模型与 32B 文本编码器之间反复换页，直到 `CUDA error: out of memory`；
- 多个残留探针各自 `POST /queue {"clear": true}`，互相把对方正在跑的 prompt 清掉——
  现象是"任务跑着跑着消失、队列空、history 空、显存全程空闲"，非常像 OOM，
  实际是假失败（r2v 那次连查了三次才确认能跑）。

锁文件
======
`backend/data/_gpu.lock`，JSON：`{token, pid, label, kind, since, hb}`。
持锁方每 `HEARTBEAT_S` 秒刷一次 `hb`；`hb` 超过 `STALE_S` 视为持锁进程已死
（被强杀/崩溃），后来者直接接管——所以**不会**因为一次异常退出把整台机器永久锁死。

用法
====
    async with gpu_lockfile.hold("vid_h3_turbo 4 步", kind="comfy", wait_s=300):
        ...

`wait_s` 内等不到就抛 `GpuBusy`（调用方转成可「继续」的环境类失败），
不做"等不到也硬上"——硬上正是要防的那件事。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

# 锁文件位置：跟 settings.yaml / sqlite 放一起，方便排查时直接看
LOCK_PATH = Path(__file__).resolve().parents[2] / "data" / "_gpu.lock"

# 持锁方心跳间隔（秒）。太短会频繁写盘，太长会让"接管"变迟钝。
HEARTBEAT_S = 20.0
# 心跳超过这么久没更新 → 认定持锁进程已死，允许接管。
# 取 90s = 4~5 个心跳周期：偶发一次写盘失败不至于被抢锁，被强杀则 1.5 分钟内自愈。
STALE_S = 90.0

# 进程内重入计数（adapter 闸门已经保证同进程串行，这里只为嵌套调用不重复建文件）
_OWN: dict = {"depth": 0, "token": "", "label": ""}
# 同步版（hold_sync）自己的重入计数，理由同上
_OWN_S: dict = {"depth": 0, "token": "", "label": ""}


class GpuBusy(RuntimeError):
    """显卡被另一个进程占着，等满 wait_s 仍没让出来。

    单独一个异常类是为了让调用方能把它转成"可继续"的环境类失败，
    而不是混进真正的代码错误里（→ failed，用户点了也没用）。
    """

    def __init__(self, holder: dict, waited: float):
        self.holder = holder or {}
        self.waited = waited
        who = (f"pid {self.holder.get('pid')} · {self.holder.get('label') or '未命名任务'}"
               if self.holder else "未知进程")
        super().__init__(
            f"显卡被另一个进程占着（{who}），等了 {int(waited)} 秒仍没让出来。"
            "这是本机 8G 卡的硬约束：两个任务同时提交会互相换页直到把 ComfyUI 打崩。"
            "请等它跑完再点「继续」；确认它已经死了可以删掉 "
            f"{LOCK_PATH} 后重试")


def _now() -> float:
    return time.time()


def _read_raw() -> dict | None:
    try:
        with open(LOCK_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def peek() -> dict | None:
    """当前锁的持有者（已过期/残留的返回 None）。面板与探针用它判"显卡忙不忙"。"""
    d = _read_raw()
    if not d:
        return None
    try:
        hb = float(d.get("hb") or 0)
    except (TypeError, ValueError):
        hb = 0.0
    if _now() - hb > STALE_S:
        return None
    return d


def holder_age() -> float:
    """持锁已经多久（秒）；没人持锁返回 0。"""
    d = peek()
    if not d:
        return 0.0
    try:
        return max(0.0, _now() - float(d.get("since") or _now()))
    except (TypeError, ValueError):
        return 0.0


def _write(payload: dict) -> None:
    """整文件重写（同一时刻只有持锁方写，无需加锁）。"""
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCK_PATH.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, LOCK_PATH)


def _try_create(payload: dict) -> bool:
    """原子创建：锁文件不存在才成功（O_EXCL 在 Windows 上是原子的）。"""
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(LOCK_PATH), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    except OSError:
        return False
    try:
        os.write(fd, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    finally:
        os.close(fd)
    return True


def _beat(token: str) -> bool:
    """刷心跳；返回 False 表示锁已经不是我俩的了（被接管/被删）。"""
    d = _read_raw()
    if not d or d.get("token") != token:
        return False
    d["hb"] = _now()
    try:
        _write(d)
        return True
    except Exception:
        return False


def _release(token: str) -> None:
    d = _read_raw()
    if d and d.get("token") == token:
        with contextlib.suppress(Exception):
            LOCK_PATH.unlink()


async def _heartbeat_loop(token: str, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=HEARTBEAT_S)
            return
        except asyncio.TimeoutError:
            pass
        if not _beat(token):
            # 锁被别人接管了（我们的心跳曾经超过 STALE_S，比如整机睡眠）：
            # 继续跑但不再自称持锁，也不去删别人的锁文件。
            print("[gpu-lock] 锁已被接管，本次任务降级为不持锁继续跑", flush=True)
            return


@contextlib.asynccontextmanager
async def hold(label: str = "", *, kind: str = "comfy", wait_s: float = 300.0,
               poll_s: float = 2.0):
    """占住整机显卡；等不到就抛 `GpuBusy`。

    kind 只用于排查与展示（comfy=出图/出片、llm=文本、probe=手工脚本）。
    同进程嵌套调用会走重入计数，不重复建文件（adapter 闸门已保证串行）。
    """
    if _OWN["depth"] > 0:
        _OWN["depth"] += 1
        try:
            yield peek() or {}
        finally:
            _OWN["depth"] -= 1
        return

    token = f"{os.getpid()}:{uuid.uuid4().hex[:8]}"
    t0 = _now()
    claimed = False
    while True:
        payload = {"token": token, "pid": os.getpid(), "label": label,
                   "kind": kind, "since": _now(), "hb": _now()}
        if _try_create(payload):
            claimed = True
            break
        cur = _read_raw()
        # ① 残留/超时：直接接管（先删再抢，抢不到就下一轮）
        try:
            stale = bool(cur) and (_now() - float(cur.get("hb") or 0)) > STALE_S
        except (TypeError, ValueError):
            stale = True
        if cur is None:
            stale = True                    # 文件在但内容坏掉（半写）→ 当残留
        if stale or (cur and cur.get("pid") == os.getpid()):
            with contextlib.suppress(Exception):
                LOCK_PATH.unlink()
            continue
        if _now() - t0 >= wait_s:
            raise GpuBusy(cur or {}, _now() - t0)
        await asyncio.sleep(poll_s)

    assert claimed
    _OWN.update({"depth": 1, "token": token, "label": label})
    stop = asyncio.Event()
    hb_task = asyncio.create_task(_heartbeat_loop(token, stop))
    try:
        yield _read_raw() or {}
    finally:
        stop.set()
        hb_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await hb_task
        _release(token)
        _OWN.update({"depth": 0, "token": "", "label": ""})


def force_clear() -> bool:
    """强行删锁（排障/面板「强制接管」用）。返回是否删掉了东西。"""
    if not LOCK_PATH.exists():
        return False
    with contextlib.suppress(Exception):
        LOCK_PATH.unlink()
        return True
    return False


@contextlib.contextmanager
def hold_sync(label: str = "", *, kind: str = "probe", wait_s: float = 300.0,
              poll_s: float = 2.0):
    """同步版 `hold`：给手工脚本/探针用（它们没有 asyncio 事件循环）。

    典型用法是把整段实测包起来，这样后端要出图时会等它跑完，
    而不是两边同时提交把 ComfyUI 打崩（#429k4 的两次崩溃都是这么来的）。
    """
    token = f"{os.getpid()}:{uuid.uuid4().hex[:8]}"
    t0 = _now()
    # 同进程嵌套（脚本里先整体持锁、内部又包一层）：走重入，不重复建/删锁文件，
    # 否则内层退出会把外层的锁一起 release 掉（自检 H2 抓到的就是这个）。
    if _OWN_S["depth"] > 0:
        _OWN_S["depth"] += 1
        try:
            yield _read_raw() or {}
        finally:
            _OWN_S["depth"] -= 1
        return
    while True:
        payload = {"token": token, "pid": os.getpid(), "label": label,
                   "kind": kind, "since": _now(), "hb": _now()}
        if _try_create(payload):
            break
        cur = _read_raw()
        stale = cur is None
        if cur:
            try:
                stale = (_now() - float(cur.get("hb") or 0)) > STALE_S
            except (TypeError, ValueError):
                stale = True
        if stale or (cur and cur.get("pid") == os.getpid()):
            with contextlib.suppress(Exception):
                LOCK_PATH.unlink()
            continue
        if _now() - t0 >= wait_s:
            raise GpuBusy(cur or {}, _now() - t0)
        time.sleep(poll_s)
    # 心跳线程：主线程忙于跑推理时也要持续刷新 hb
    stop = {"v": False}

    def _beat_thread():
        while not stop["v"]:
            time.sleep(HEARTBEAT_S)
            if stop["v"]:
                return
            if not _beat(token):
                return

    th = threading.Thread(target=_beat_thread, daemon=True)
    th.start()
    _OWN_S.update({"depth": 1, "token": token, "label": label})
    try:
        yield _read_raw() or {}
    finally:
        stop["v"] = True
        _release(token)
        _OWN_S.update({"depth": 0, "token": "", "label": ""})
