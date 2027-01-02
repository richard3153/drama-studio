# -*- coding: utf-8 -*-
"""#429m 跨进程显存锁自检（不跑模型、不占卡，秒级）。

判据（每条独立打 PASS/FAIL，最后汇总）：
  A 无人持锁时 peek() 为 None
  B 持锁后 peek() 能看到自己（pid/label/kind 对得上），退出后自动清掉
  C 心跳能刷新 hb（_beat 返回 True），锁被别人换掉后 _beat 返回 False
  D 锁被"活着的别的进程"占着时，hold 等到超时抛 GpuBusy（消息里带 pid 与可操作建议）
  E 残留锁（hb 超 STALE_S）能被后来者直接接管，不会把整机永久锁死
  F 锁文件内容坏掉（半写/非 JSON）按残留处理，不阻断
  G force_clear 能清掉残留
  H 同进程嵌套 hold 走重入，不重复建文件、不报错
  I 设置里有 gpu_lock_wait_s（默认 300）
  J 适配器 run() 确实接了整机锁（源码含 _xproc_gpu 调用）
  K gpu_queue_status() 暴露 external（面板要能看出"在等外面那个进程"）
  L 真起一个子进程持锁时，适配器 run() 必须在等待上限内抛错（不是去提交）
"""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]           # 子进程要 import app.*

from app.scheduler import gpu_lockfile as GL          # noqa: E402
from app.scheduler import queue as Q                 # noqa: E402
from app.adapters import comfyui_adapter as CA       # noqa: E402
from app import settings as S                        # noqa: E402

PASS = FAIL = 0


def ck(name: str, cond: bool, extra: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}" + (f" — {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" — {extra}" if extra else ""))


def _write_raw(d: dict):
    GL.LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(GL.LOCK_PATH, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


def main():
    GL.force_clear()

    # A
    ck("A 空锁时 peek() 为 None", GL.peek() is None)

    # B
    with GL.hold_sync("probe:自检", kind="probe"):
        d = GL.peek() or {}
        ck("B1 持锁可见自己",
           d.get("pid") == os.getpid() and d.get("label") == "probe:自检"
           and d.get("kind") == "probe", f"pid={d.get('pid')} label={d.get('label')}")
    ck("B2 退出后锁自动清掉", GL.peek() is None)

    # C
    with GL.hold_sync("probe:心跳", kind="probe"):
        tok = (GL.peek() or {}).get("token")
        old = (GL.peek() or {}).get("hb")
        time.sleep(0.05)
        ok1 = GL._beat(tok)
        new = (GL.peek() or {}).get("hb")
        ck("C1 心跳刷新 hb", ok1 and new and new > old, f"{old} → {new}")
        _write_raw({"token": "别人的", "pid": 999999, "label": "x",
                    "kind": "probe", "since": time.time(), "hb": time.time()})
        ck("C2 锁被换掉后 _beat 返回 False", GL._beat(tok) is False)
        _write_raw({"token": tok, "pid": os.getpid(), "label": "probe:心跳",
                    "kind": "probe", "since": time.time(), "hb": time.time()})

    GL.force_clear()

    # D
    _write_raw({"token": "别人", "pid": 999999, "label": "后端批量出片",
                "kind": "comfy", "since": time.time(), "hb": time.time()})
    err = ""
    t0 = time.time()
    try:
        with GL.hold_sync("probe:等待", kind="probe", wait_s=2.0, poll_s=0.5):
            pass
        ck("D1 活锁时应当抛 GpuBusy", False, "没有抛")
    except GL.GpuBusy as e:
        err = str(e)
        ck("D1 活锁时抛 GpuBusy", True, f"等了 {round(time.time() - t0, 1)}s")
        ck("D2 报错里说清是谁占着", "999999" in err or "后端批量出片" in err, err[:80])
        ck("D3 报错给出可操作建议", "_gpu.lock" in err and "继续" in err)

    # E
    _write_raw({"token": "残留", "pid": 888888, "label": "已死的探针",
                "kind": "probe", "since": time.time() - 600,
                "hb": time.time() - GL.STALE_S - 10})
    try:
        with GL.hold_sync("probe:接管", kind="probe", wait_s=2.0, poll_s=0.5):
            d = GL.peek() or {}
            ck("E 残留锁被直接接管",
               d.get("pid") == os.getpid() and d.get("label") == "probe:接管")
    except GL.GpuBusy:
        ck("E 残留锁被直接接管", False, "仍判为被占")

    # F
    with open(GL.LOCK_PATH, "w", encoding="utf-8") as f:
        f.write('{"token": "半截')
    try:
        with GL.hold_sync("probe:坏文件", kind="probe", wait_s=2.0, poll_s=0.5):
            ck("F 坏锁文件按残留处理", (GL.peek() or {}).get("label") == "probe:坏文件")
    except GL.GpuBusy:
        ck("F 坏锁文件按残留处理", False, "坏文件把机器锁死了")

    # G
    _write_raw({"token": "残留2", "pid": 777, "label": "x", "kind": "probe",
                "since": time.time(), "hb": time.time()})
    ck("G force_clear 清掉残留", GL.force_clear() and GL.peek() is None)

    # H
    with GL.hold_sync("probe:外层", kind="probe"):
        try:
            with GL.hold_sync("probe:内层", kind="probe"):
                ck("H1 同进程嵌套不报错", True)
            ck("H2 内层退出不影响外层", (GL.peek() or {}).get("label") == "probe:外层")
        except GL.GpuBusy:
            ck("H1 同进程嵌套不报错", False, "自锁")

    # I
    ck("I1 设置含 gpu_lock_wait_s", "gpu_lock_wait_s" in (S.DEFAULTS.get("server") or {}),
       f"默认 {S.get('server', 'gpu_lock_wait_s', 300)}")
    # 【I2/I3】只查 DEFAULTS 是不够的：DEFAULTS 有、白名单没有时 save() 会**静默丢弃**，
    # PUT 照样返 200、面板显示"已保存"，yaml 里却一直是旧值——锁的等待时间改不动，
    # 排查时还会误判成"锁根本没生效"。这里直接验一次真实往返（写完立刻还原原值）。
    ck("I2 白名单放行 gpu_lock_wait_s",
       "gpu_lock_wait_s" in (S._ALLOWED.get("server") or set()),
       "在 _ALLOWED['server'] 里" if "gpu_lock_wait_s" in (S._ALLOWED.get("server") or set())
       else "漏在白名单外 → save() 静默丢弃")
    _orig = S.get("server", "gpu_lock_wait_s", 300)
    try:
        S.save({"server": {"gpu_lock_wait_s": 7}})
        _back = S.get("server", "gpu_lock_wait_s", 300)
        ck("I3 save 往返生效", str(_back) == "7", f"写 7 读回 {_back!r}")
    except Exception as e:  # noqa: BLE001
        ck("I3 save 往返生效", False, f"{type(e).__name__}: {e}")
    finally:
        try:
            S.save({"server": {"gpu_lock_wait_s": _orig}})
        except Exception:  # noqa: BLE001
            pass

    # J
    src = (Path(__file__).resolve().parents[1] / "app" / "adapters"
           / "comfyui_adapter.py").read_text(encoding="utf-8")
    ck("J1 adapter.run 接了 _xproc_gpu", "async with _xproc_gpu(" in src)
    ck("J2 锁等待上限来自设置", 'gpu_lock_wait_s' in src)

    # K
    st = Q.gpu_queue_status()
    ck("K1 队列快照含 external", "external" in st, str(st.get("external")))

    # L 真·外部进程持锁（本文件之前只验了"锁文件逻辑"，没验"适配器真被挡住"。
    #   之前手工试过三次都判"锁没生效"，其实全是测试写错：假持锁进程先退出、
    #   锁自然空出来，适配器随后合法拿到锁才去提交，于是看到的是 ComfyUI 的 400）。
    #   这里让子进程真的持锁 40s 且带心跳，适配器侧把 wait 临时压到 3s：
    #   必须在 ~3s 抛出 ComfyUIError（文案含持锁方 label），而不是去提交。
    _w0 = S.get("server", "gpu_lock_wait_s", 300)
    holder = None
    try:
        S.save({"server": {"gpu_lock_wait_s": 3}})
        holder = subprocess.Popen(
            [sys.executable, "-c",
             "import sys,time; sys.path.insert(0,r'%s');"
             "from app.scheduler import gpu_lockfile as G;"
             "h=G.hold_sync('外部探针:持锁',kind='probe',wait_s=0);h.__enter__();"
             "time.sleep(40);h.__exit__(None,None,None)" % str(ROOT)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2.5)
        ext = GL.peek() or {}
        t0 = time.time()
        try:
            asyncio.run(CA.ComfyUIAdapter().run({}, filename_prefix="probe_l"))
            ck("L1 外部占卡时 adapter 不放行", False, "居然提交了")
            ck("L2 等待上限生效", False, "未抛异常")
        except CA.ComfyUIError as e:
            dt = time.time() - t0
            msg = str(e)
            ck("L1 外部占卡时 adapter 不放行", True, f"抛 ComfyUIError（{dt:.1f}s）")
            ck("L2 等待上限生效（≈3s，不是 STALE 的 90s）", 1.5 <= dt <= 12,
               f"{dt:.1f}s，持锁方 {ext.get('label')}")
            ck("L3 报错里点明持锁方与处置办法",
               ("外部探针:持锁" in msg) and ("继续" in msg),
               msg.replace("\n", " ")[:80])
    except Exception as e:  # noqa: BLE001
        ck("L1 外部占卡时 adapter 不放行", False, f"{type(e).__name__}: {e}")
    finally:
        if holder is not None:
            try:
                holder.kill()
            except Exception:  # noqa: BLE001
                pass
        GL.force_clear()
        try:
            S.save({"server": {"gpu_lock_wait_s": _w0}})
        except Exception:  # noqa: BLE001
            pass

    print("=" * 70)
    print(f"{PASS} passed, {FAIL} failed -> "
          + ("ALL PASS" if FAIL == 0 else "HAS FAILURES"))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    code = main()
    os._exit(code)
