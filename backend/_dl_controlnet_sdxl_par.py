"""多线程分段下载 SDXL ControlNet（hf-mirror）。

背景：单连接走 hf-mirror 只有 0.3–0.5 MB/s（2.5GB 要 2 小时），而镜像对 Range 支持良好，
拆成 N 段并发通常能把总带宽拉满。每段写独立 .seg 文件，全部完成后按序拼接，支持断点续传
（已下完的段跳过）。

跑法：python _dl_controlnet_sdxl_par.py [openpose|depth] [线程数]
"""
from __future__ import annotations

import os
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MIRROR = "https://hf-mirror.com"
DEST = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models\controlnet")
JOBS = {
    "openpose": ("xinsir/controlnet-openpose-sdxl-1.0", "controlnet-openpose-sdxl.safetensors"),
    "depth": ("xinsir/controlnet-depth-sdxl-1.0", "controlnet-depth-sdxl.safetensors"),
}
REMOTE = "diffusion_pytorch_model.safetensors"
CHUNK = 8 << 20          # 每段 8MB，便于失败重试只重下小段


def url_of(repo: str) -> str:
    return f"{MIRROR}/{repo}/resolve/main/{REMOTE}"


def total_size(url: str) -> int:
    r = urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30)
    return int(r.headers.get("Content-Length") or 0)


def fetch_range(url: str, start: int, end: int, path: Path, tries: int = 5) -> int:
    """下载 [start, end]，返回字节数；已存在且大小正确则跳过。

    坑（实测踩到）：hf-mirror 的 CDN 有时忽略 Range 直接回 200 全量，
    这时如果仍按 append 写，段文件会膨胀成 3~4 倍（实测 8MB 的段涨到 27MB），
    拼接时整条链就错了。所以必须看响应码：206 才 append，200 就清空重写并跳过前 done 字节。
    """
    want = end - start + 1
    if path.exists() and path.stat().st_size == want:
        return want
    if path.exists() and path.stat().st_size > want:      # 上一版脚本留下的膨胀段
        path.unlink()
    for i in range(tries):
        try:
            done = path.stat().st_size if path.exists() else 0
            if done >= want:
                return want
            req = urllib.request.Request(url, headers={"Range": f"bytes={start + done}-{end}"})
            with urllib.request.urlopen(req, timeout=90) as r:
                if getattr(r, "status", 206) == 200:
                    # 服务器无视 Range：全量流里跳过前 start+done 字节，再从 0 重写本段
                    skip = start + done
                    with open(path, "wb") as f:
                        while skip > 0:
                            b = r.read(min(1 << 18, skip))
                            if not b:
                                break
                            skip -= len(b)
                        while True:
                            b = r.read(1 << 18)
                            if not b:
                                break
                            f.write(b)
                else:
                    with open(path, "ab") as f:
                        while True:
                            b = r.read(1 << 18)
                            if not b:
                                break
                            f.write(b)
            if path.stat().st_size == want:
                return want
        except Exception as e:
            print(f"  段 {start//CHUNK} 第 {i+1} 次失败：{repr(e)[:90]}", flush=True)
            time.sleep(2 * (i + 1))
    return 0


def download(key: str, threads: int = 12) -> Path:
    repo, local = JOBS[key]
    DEST.mkdir(parents=True, exist_ok=True)
    out = DEST / local
    url = url_of(repo)
    total = total_size(url)
    if out.exists() and out.stat().st_size == total:
        print(f"[{local}] 已完整，跳过")
        return out
    print(f"[{local}] 共 {total/1e9:.2f} GB，{threads} 线程分段下载", flush=True)

    seg_dir = DEST / (local + ".segs")
    seg_dir.mkdir(exist_ok=True)
    ranges = [(i, s, min(s + CHUNK - 1, total - 1))
              for i, s in enumerate(range(0, total, CHUNK))]
    t0 = time.time()
    got = [0]

    def work(item):
        i, s, e = item
        n = fetch_range(url, s, e, seg_dir / f"{i:05d}.seg")
        got[0] += n
        return n

    # 小规模起步（别把镜像打崩），按段粒度并发
    with ThreadPoolExecutor(max_workers=threads) as ex:
        futs = [ex.submit(work, r) for r in ranges]
        while not all(f.done() for f in futs):
            time.sleep(5)
            el = max(time.time() - t0, 1e-6)
            print(f"  {got[0]/1e9:.2f}/{total/1e9:.2f} GB "
                  f"{got[0]/total*100:.1f}%  {got[0]/el/1e6:.1f} MB/s", flush=True)
        ok = sum(1 for f in futs if f.result() > 0)
    if ok != len(ranges):
        raise RuntimeError(f"有 {len(ranges)-ok}/{len(ranges)} 段没下完，重跑本脚本会续传")

    # 拼接
    tmp = DEST / (local + ".concat")
    with open(tmp, "wb") as w:
        for i, _, _ in ranges:
            with open(seg_dir / f"{i:05d}.seg", "rb") as r:
                while True:
                    b = r.read(1 << 22)
                    if not b:
                        break
                    w.write(b)
    if tmp.stat().st_size != total:
        raise RuntimeError(f"拼接后大小不符 {tmp.stat().st_size} != {total}")
    os.replace(tmp, out)
    for p in seg_dir.glob("*.seg"):
        p.unlink()
    seg_dir.rmdir()
    print(f"[{local}] 完成 → {out}  {out.stat().st_size/1e9:.2f} GB  "
          f"用时 {(time.time()-t0)/60:.1f} 分钟")
    return out


if __name__ == "__main__":
    args = sys.argv[1:]
    threads = 12
    keys = []
    for a in args:
        if a.isdigit():
            threads = int(a)
        elif a in JOBS:
            keys.append(a)
        else:
            print(f"未知参数 {a}，可选：{list(JOBS)}")
    for k in (keys or list(JOBS)):
        download(k, threads)