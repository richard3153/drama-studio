"""把第 1 集所有镜头的首帧按当前代码重跑一遍（串行，避免抢 GPU）。

本次重跑的关键变化：
1. 首帧 Qwen 通道接入**资产脸锁图作参考图**（TextEncodeQwenImage21.images），
   解决"分镜里的角色和资产不是一个脸"；
2. 多人镜一律走 Qwen（原来只有全景/远景/中景放行，"双人近景"会被挡回
   SDXL 双 IPA 然后崩成卡通人偶）；
3. 物件特写镜先做提示词瘦身（摘掉人物/场景大词），再前置紧构图。
"""
import asyncio
import json
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:8766"


def get(path):
    return json.loads(urllib.request.urlopen(BASE + path, timeout=30).read())


def post(path, body=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body or {}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=120).read())


async def main(only: list[int] | None = None):
    shots = get("/api/episodes/1/shots")
    rows = shots if isinstance(shots, list) else (shots.get("shots") or shots.get("items"))
    for s in rows:
        idx = s.get("idx")
        sid = s.get("id")
        if only and idx not in only:
            continue
        t0 = time.time()
        try:
            tid = post(f"/api/shots/{sid}/frame", {"frame_type": "first"})["task_id"]
        except Exception as e:
            print(f"s{idx} 提交失败: {e}")
            continue
        while True:
            d = get(f"/api/tasks/{tid}")
            if d.get("status") in ("done", "failed", "interrupted"):
                print(f"s{idx} (id={sid}) {d['status']} {time.time() - t0:.0f}s "
                      f"{(d.get('error') or '')[:120]}")
                break
            await asyncio.sleep(4)


if __name__ == "__main__":
    args = [int(x) for x in sys.argv[1:]] or None
    asyncio.run(main(args))