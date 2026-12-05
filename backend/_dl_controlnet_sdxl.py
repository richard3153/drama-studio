"""下载 SDXL 版 ControlNet（openpose / depth）到本机 ComfyUI（2026-12-06）。

为什么需要：多人镜"锁脸 + 自由构图"两全靠 IPA 做不到（PLUS 锁脸但搬版式、FACEID 出构图但换脸），
要解耦得用 ControlNet 把构图钉死、IPA 只管身份。本机 models/controlnet 里只有 SD1.5 的
control_v11p_* 三个，SDXL 链路（RealVisXL / Animagine）加载不上。

镜像：一律 hf-mirror.com（不走 huggingface.co 直连）。
仓库：xinsir/controlnet-{openpose,depth}-sdxl-1.0，单文件 diffusers 版 diffusion_pytorch_model.safetensors（2.5GB），
ComfyUI 的 ControlNetLoader 可直接读。

跑法：
    python _dl_controlnet_sdxl.py            # 两个都下
    python _dl_controlnet_sdxl.py openpose    # 只下一个
支持断点续传（.part 文件 + Range）。
"""
from __future__ import annotations

import os
import sys
import time
import urllib.request
from pathlib import Path

MIRROR = "https://hf-mirror.com"
DEST = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\models\controlnet")

JOBS = {
    "openpose": ("xinsir/controlnet-openpose-sdxl-1.0",
                 "diffusion_pytorch_model.safetensors",
                 "controlnet-openpose-sdxl.safetensors"),
    "depth": ("xinsir/controlnet-depth-sdxl-1.0",
              "diffusion_pytorch_model.safetensors",
              "controlnet-depth-sdxl.safetensors"),
}


def download(repo: str, remote: str, local: str) -> Path:
    DEST.mkdir(parents=True, exist_ok=True)
    out = DEST / local
    part = DEST / (local + ".part")
    url = f"{MIRROR}/{repo}/resolve/main/{remote}"
    # 已下完（大小对得上）直接跳过
    try:
        head = urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=30)
        total = int(head.headers.get("Content-Length") or 0)
    except Exception as e:
        print(f"[{local}] HEAD 失败：{e}")
        total = 0
    if out.exists() and total and out.stat().st_size == total:
        print(f"[{local}] 已存在且大小一致（{total/1e9:.2f} GB），跳过")
        return out

    done = part.stat().st_size if part.exists() else 0
    if done and total and done >= total:
        os.replace(part, out)
        print(f"[{local}] .part 已满，直接改名完成")
        return out
    req = urllib.request.Request(url)
    if done:
        req.add_header("Range", f"bytes={done}-")
        print(f"[{local}] 续传，从 {done/1e9:.2f} GB 继续")
    else:
        print(f"[{local}] 开始下载，共 {total/1e9:.2f} GB")

    t0 = time.time()
    last = 0.0
    with urllib.request.urlopen(req, timeout=120) as r, open(part, "ab") as f:
        got = done
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            now = time.time()
            if now - last > 5:                     # 每 5 秒报一次，日志不刷屏
                last = now
                sp = (got - done) / max(now - t0, 1e-6) / 1e6
                pct = (got / total * 100) if total else 0
                print(f"[{local}] {got/1e9:.2f}/{total/1e9:.2f} GB  {pct:.1f}%  {sp:.1f} MB/s",
                      flush=True)
    if total and part.stat().st_size != total:
        raise RuntimeError(f"[{local}] 大小不符：{part.stat().st_size} != {total}")
    os.replace(part, out)
    print(f"[{local}] 完成 → {out}  {out.stat().st_size/1e9:.2f} GB")
    return out


if __name__ == "__main__":
    keys = sys.argv[1:] or list(JOBS)
    for k in keys:
        if k not in JOBS:
            print(f"未知目标 {k}，可选：{list(JOBS)}")
            continue
        download(*JOBS[k])
    print("\n目录现状：")
    for p in sorted(DEST.glob("*.safetensors")):
        print(f"  {p.stat().st_size/1e9:5.2f} GB  {p.name}")