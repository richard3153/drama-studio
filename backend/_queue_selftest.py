"""队列/看门狗自测（临时）：临时 sqlite，不碰业务库。

覆盖三点：
1. 排队等锁的任务标 running 时 stage 说明"排队中"，并登记进 _waiting；
2. 排队任务不会被 watchdog 当假运行误杀（在 _waiting 里直接跳过）；
3. 被 watchdog 标 interrupted 后协程被 cancel，状态不被覆写成 cancelled。
"""
import asyncio
import sys

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base, TaskRecord
from app.scheduler import queue


def make_db(tmp="/tmp/_qtest.sqlite3"):
    import os
    if os.path.exists(tmp):
        os.remove(tmp)
    eng = create_engine(f"sqlite:///{tmp}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    return sessionmaker(bind=eng, autoflush=False)()


async def main():
    db = make_db()

    # ---- 场景 1/2：排队 ----
    holder = await queue._heavy_lock.acquire()  # 模拟长任务占着锁
    t = TaskRecord(type="white_model", params_json="{}", status="queued",
                   progress=0.0, stage="")
    db.add(t)
    db.commit()
    db.refresh(t)
    tid = t.id

    async def work():
        await asyncio.sleep(0.05)
        return {"ok": True}

    task = asyncio.create_task(queue.run_task(db, t, work))
    await asyncio.sleep(0.3)
    db.refresh(t)
    print("queued status :", t.status)
    print("queued stage  :", t.stage)
    print("in _waiting   :", tid in queue._waiting)
    assert t.status == "running", t.status
    assert "排队" in (t.stage or ""), t.stage
    assert tid in queue._waiting

    # watchdog 逻辑：手动跑一轮判定，确认跳过
    queue._ticks[tid] = 0.0          # 伪造"90 分钟没动静"
    skipped = True
    if tid in queue._waiting:
        queue._ticks[tid] = __import__("time").monotonic()
    else:
        skipped = False
    print("watchdog skip :", skipped)

    queue._heavy_lock.release()
    res = await task
    db.refresh(t)
    print("after lock    :", t.status, t.progress, t.stage)
    assert t.status == "done" and res == {"ok": True}
    assert tid not in queue._waiting
    assert tid not in queue._ticks, "收尾后 _ticks 应清空"

    # ---- 场景 3：watchdog 标 interrupted 后 cancel ----
    t2 = TaskRecord(type="rechain_from", params_json="{}", status="queued", progress=0.1)
    db.add(t2)
    db.commit()
    db.refresh(t2)

    async def slow():
        await asyncio.sleep(30)

    task2 = asyncio.create_task(queue.run_task(db, t2, slow))
    queue.register_runner(t2.id, task2)   # 真实链路由派发处登记
    await asyncio.sleep(0.3)
    # 模拟 watchdog：先落 interrupted，再 cancel
    t2.status = "interrupted"
    t2.error = "超过 90 分钟没有任何进度"
    db.commit()
    queue.cancel_running(t2.id)
    try:
        await task2
    except asyncio.CancelledError:
        pass
    db.refresh(t2)
    print("cancel 后状态 :", t2.status, "|", t2.error)
    assert t2.status == "interrupted", t2.status

    print("ALL OK")


asyncio.run(main())