"""拉手部 ONNX 权重到仓库外目录（#344）。

为什么单独一个脚本
----------------
权重放 D:/WFMJ/tools/hand_landmark/（**仓库外**），换机器/重装时 git 拉不回来，
而 `hand_qc.available()` 只在权重就位时才让质检第 12 项生效。所以下载步骤要能一键重放。

下载通道（2026-12-21 本机实测，见 docs/hand_integration.md 第六节）
-------------------------------------------------------------
  raw.githubusercontent.com / github.com/...          SSL 被重置
  ghfast.top / raw.gitmirror.com / github.moeyy.xyz   DNS 不通
  cdn.jsdelivr.net                                   能连但吞吐不稳
  **gcore.jsdelivr.net**                             一次拉通（首选）
  hf-mirror.com                                       HF 系模型专用（本项目硬约束，禁直连）

用法：
    python tools/fetch_hand_weights.py             # 缺什么下什么
    python tools/fetch_hand_weights.py --force     # 全部重下
    python tools/fetch_hand_weights.py --no-yolo   # 只要 MediaPipe 那两个

许可：
  palm/hand  = Apache-2.0（Google MediaPipe 权重，经 yakhyo 导出）
  yolo       = AGPL-3.0（Ultralytics 导出，仅本机对照用，禁止随产物分发）
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

DEST = Path(r"D:\WFMJ\tools\hand_landmark")

# (目标文件名, 期望字节数, [候选 URL...])
# 注意：yakhyo 的权重**不在仓库里**（`weights/` 只有 .gitkeep），只在 GitHub Releases，
# jsDelivr 镜像不了 release 资产；国外/代理环境走直链，国内失败就用 --from-dir 从备份目录拷。
# ngc23333 的权重在仓库内，jsDelivr 能镜像（本机实测可用）。
ITEMS = [
    ("palm_detection_full.onnx", 4602493, [
        "https://github.com/yakhyo/mediapipe-hand-landmark-onnx/releases/download/weights/palm_detection_full_Nx3x192x192.onnx",
        "https://ghproxy.net/https://github.com/yakhyo/mediapipe-hand-landmark-onnx/releases/download/weights/palm_detection_full_Nx3x192x192.onnx",
    ]),
    ("hand_landmark_full.onnx", 10914166, [
        "https://github.com/yakhyo/mediapipe-hand-landmark-onnx/releases/download/weights/hand_landmark_full_Nx3x224x224.onnx",
        "https://ghproxy.net/https://github.com/yakhyo/mediapipe-hand-landmark-onnx/releases/download/weights/hand_landmark_full_Nx3x224x224.onnx",
    ]),
    ("hand_yolo11n_pose.onnx", 12211751, [
        "https://gcore.jsdelivr.net/gh/ngc23333/handkeypointsyolov11@main/checkpoint/test2/weights/best.onnx",
        "https://cdn.jsdelivr.net/gh/ngc23333/handkeypointsyolov11@main/checkpoint/test2/weights/best.onnx",
    ]),
]


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def _get(url: str, out: Path, timeout: int = 240) -> bool:
    req = urllib.request.Request(url, headers={"User-Agent": "drama-studio/0.2 fetch-hand-weights"})
    tmp = out.with_suffix(out.suffix + ".part")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r, tmp.open("wb") as f:
            total = 0
            while True:
                buf = r.read(1 << 20)
                if not buf:
                    break
                f.write(buf)
                total += len(buf)
                if total > 200 * 1024 * 1024:
                    raise RuntimeError("超过 200MB，疑似下错文件")
        tmp.replace(out)
        return True
    except Exception as e:
        print(f"    ✗ {url}\n      {type(e).__name__}: {e}")
        if tmp.exists():
            tmp.unlink()
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="已存在也重下")
    ap.add_argument("--no-yolo", action="store_true", help="跳过 AGPL 的 YOLO 权重")
    ap.add_argument("--from-dir", default=None, help="先从该目录拷同名文件（离线/内网换机用）")
    a = ap.parse_args()

    DEST.mkdir(parents=True, exist_ok=True)
    src_dir = Path(a.from_dir) if a.from_dir else None
    bad = 0
    for name, size, urls in ITEMS:
        if a.no_yolo and "yolo" in name:
            continue
        p = DEST / name
        if p.exists() and p.stat().st_size > 1024 and not a.force:
            print(f"[skip] {name}  {p.stat().st_size} bytes  sha256:{_sha(p)}")
            continue
        if src_dir and (src_dir / name).exists():
            import shutil
            shutil.copy2(src_dir / name, p)
            print(f"[copy] {name} ← {src_dir}  {p.stat().st_size} bytes  sha256:{_sha(p)}")
            continue
        print(f"[fetch] {name}  (期望 ≈{size} bytes)")
        ok = False
        for u in urls:
            if _get(u, p):
                got = p.stat().st_size
                flag = "" if abs(got - size) < 4096 else "  ← 大小与期望不一致，复核一下"
                print(f"    ✓ {u}\n      {got} bytes  sha256:{_sha(p)}{flag}")
                ok = True
                break
        if not ok:
            bad += 1
            print(f"    × {name} 全部通道失败；国内网络可用 --from-dir 从已有副本拷")
    print("\n目录：", DEST)
    for p in sorted(DEST.glob("*.onnx")):
        print(f"  {p.name:28s} {p.stat().st_size:>10d}  sha256:{_sha(p)}")
    print("\n提醒：hand_yolo11n_pose.onnx 为 AGPL-3.0（Ultralytics 导出），仅本机对照用，禁止随产物分发。")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())