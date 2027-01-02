# -*- coding: utf-8 -*-
r"""#429t 接缝柔化：生产函数 `_soften_seam` 的离线验收（零 GPU）。

判据（全过才算 PASS）：
  1) 柔化返回 True；
  2) 帧数不变（柔化前后一致，差 0）；
  3) 时长不变（±0.1s）；
  4) 接缝处单帧差下降（生产函数同一位置：柔化前 vs 柔化后）；
  5) 非接缝区几乎不动（远端帧差 < 1.0，证明只动了那 3 帧）；
  6) 音频轨仍在（无音轨的样品跳过该项）。
跑法：& ".\.venv\Scripts\python.exe" -u ".\data\_probe_seam429t.py" [视频路径]
"""
import sys, shutil, subprocess, tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import imageio_ffmpeg
from app.services import shot_service as ss

FF = imageio_ffmpeg.get_ffmpeg_exe()
DEFAULT = (Path(__file__).resolve().parent / "projects" / "48" / "shots"
           / "p48_s14_video_ext1798891681.mp4")
SEAM = 5.18
results = []


def check(name, ok, note=""):
    results.append((name, bool(ok), note))
    print(("PASS " if ok else "FAIL ") + name + (f" | {note}" if note else ""))


def frames(p, w, h):
    """只取 yuv420p 的亮度平面：和 _seam429t.py 的灰度平均绝对差同一口径，
    也避开 rgb↔yuv 来回带来的色域放大（纯重编码在 yuv 上是 0.68，换算到 rgb 会显成 2.2）。"""
    r = subprocess.run([FF, "-v", "error", "-i", str(p), "-f", "rawvideo",
                        "-pix_fmt", "yuv420p", "-"], capture_output=True, timeout=300)
    fsz = (w * h * 3) // 2
    a = np.frombuffer(r.stdout, np.uint8)
    return a.reshape(-1, fsz)[:, : w * h].astype(np.float32)


def has_audio(p):
    r = subprocess.run([FF, "-hide_banner", "-i", str(p)], capture_output=True, text=True)
    return "Audio:" in ((r.stderr or "") + (r.stdout or ""))


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT
    if not src.exists():
        print(f"样品不存在：{src}")
        return 1
    dur, fps, W, H = ss._video_meta(src)
    check("0 读元信息", bool(dur and fps and W and H), f"{dur:.2f}s {fps}fps {W}x{H}")

    tmpdir = Path(tempfile.mkdtemp(prefix="seam429t_"))
    work = tmpdir / "clip.mp4"
    shutil.copy2(src, work)
    before = frames(work, W, H)
    audio_before = has_audio(work)

    ok = ss._soften_seam(work, SEAM)
    check("1 柔化返回 True", ok)
    if not ok:
        shutil.rmtree(tmpdir, ignore_errors=True)
        return 1

    after = frames(work, W, H)
    check("2 帧数不变", len(before) == len(after), f"{len(before)} → {len(after)}")
    dur2 = ss._video_meta(work)[0]
    check("3 时长不变", abs(dur2 - dur) <= 0.1, f"{dur:.2f} → {dur2:.2f}")
    check("6 音频轨保留", (not audio_before) or has_audio(work),
          "原片无音轨，跳过" if not audio_before else "aac 仍在")

    n = min(len(before), len(after))
    k = int(round(SEAM * fps))
    if 0 < k < n - 1:
        diffs_b = [float(np.abs(before[i] - before[i - 1]).mean()) for i in (k - 1, k, k + 1)]
        diffs_a = [float(np.abs(after[i] - after[i - 1]).mean()) for i in (k - 1, k, k + 1)]
        check("4 接缝窗口最大帧差下降", max(diffs_a) < max(diffs_b),
              "前 " + "/".join(f"{d:.2f}" for d in diffs_b)
              + " → 后 " + "/".join(f"{d:.2f}" for d in diffs_a))
        far = max(0, k - 40)
        d_far = float(np.abs(before[far] - after[far]).mean())
        check("5 非接缝区几乎不动（仅重编码损耗）", d_far < 1.0, f"帧{far} 差 {d_far:.3f}")
        mid = min(n - 1, k + 60)
        d_mid = float(np.abs(before[mid] - after[mid]).mean())
        check("5b 后段帧也几乎不动", d_mid < 1.0, f"帧{mid} 差 {d_mid:.3f}")
    else:
        check("4 接缝窗口最大帧差下降", False, "接缝帧号越界")

    # 边界：接缝太靠头/尾、或文件坏掉时必须原样返回 False，不许抛
    tiny = tmpdir / "tiny.mp4"
    subprocess.run([FF, "-y", "-v", "error", "-i", str(src), "-t", "0.3",
                    "-c:v", "mpeg4", str(tiny)], timeout=120)
    try:
        r = ss._soften_seam(tiny, 0.0)
        check("7 越界接缝安全返回", r is False, "返回 False 未抛异常")
    except Exception as e:
        check("7 越界接缝安全返回", False, repr(e))
    bad = tmpdir / "bad.mp4"
    bad.write_bytes(b"not a video")
    try:
        r = ss._soften_seam(bad, 1.0)
        check("8 坏文件安全返回", r is False)
    except Exception as e:
        check("8 坏文件安全返回", False, repr(e))

    shutil.rmtree(tmpdir, ignore_errors=True)
    p = sum(1 for _n, o, _ in results if o)
    print(f"\n{p}/{len(results)} PASS")
    return 0 if p == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
