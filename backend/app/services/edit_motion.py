"""定格兜底镜的"真运镜"（#297）。

问题：没有 i2v 视频的镜头，渲染器一直是 `-loop 1` 冻结帧 —— 34 镜里 33 镜没有视频，
成片就是"33 张幻灯片 + 1 段动态"。用户看到的就是"图片根本没动"。

这条路径不碰模型、不加时长，只是把一张静图按镜头序号分配四种缓动：
    in 缓推 / out 缓拉 / left 左移 / right 右移
外加极轻的呼吸（亮度 1–2% 起伏），让画面在动，而不是定格。

口径：
- 只用 zoompan（缩放带亚像素平滑），不用 crop+位移（会抖）；
- 幅度默认 10%（`fx.motion.zoom`），再大就不是"呼吸"而是"推镜"；
- **有真视频时这条完全不生效**，所以不会两套运动打架。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

MODES = ("in", "out", "left", "right")

# ffmpeg / 编码器走 config 里的同一份完整版，避免又出现"换台机器没 eq"的问题
_NV = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p"]


def _ff(args: list[str], what: str = "") -> None:
    """跑 ffmpeg（自动补全 ffmpeg.exe 路径）。"""
    from ..config import FFMPEG  # 延迟导入：模块被单独 import 时也能用
    _run([str(FFMPEG)] + [str(a) for a in args], what)


def _run(argv: list[str], what: str = "") -> None:
    r = subprocess.run(argv, capture_output=True)
    if r.returncode != 0:
        tail = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()[-2:]
        raise RuntimeError(f"{what or 'subprocess'} 失败: " + " | ".join(tail))


def pick_mode(shot_idx: int) -> str:
    """按镜头序号轮换运镜，避免整集同一个方向推——连续四镜同向推会像在放大。"""
    try:
        return MODES[int(shot_idx) % len(MODES)]
    except Exception:
        return "in"


def still_filter(w: int, h: int, fps: float, dur: float, *, zoom: float = 0.10,
                 pan: float = 0.4, mode: str = "in") -> str:
    """静图 → 带缓动的视频滤镜（输出 w×h、fps、时长 dur）。

    zoompan 的 `on` 是输出帧号，所以整条运动是"帧号线性映射"，不会因为编码器
    丢帧而变速；输入先放大 2 倍，让 1.0–1.1 的缩放在原分辨率下是亚像素级的。
    """
    dur = max(0.2, float(dur))
    n = max(2, int(round(dur * fps)))
    zmax = 1.0 + max(0.0, min(0.30, float(zoom)))
    amp = max(0.0, min(1.0, float(pan)))
    w2, h2 = int(w * 2), int(h * 2)
    cx = "iw/2-(iw/zoom/2)"
    cy = "ih/2-(ih/zoom/2)"
    if mode == "out":
        z = f"max({zmax:.4f}-{(zmax - 1.0):.4f}*on/{n},1.0)"
        x, y = cx, cy
    elif mode == "left":
        z = f"{1.0 + (zmax - 1.0) * 0.55:.4f}"
        x = f"(iw-iw/zoom)*(1-on/{n})*{amp:.3f}"
        y = cy
    elif mode == "right":
        z = f"{1.0 + (zmax - 1.0) * 0.55:.4f}"
        x = f"(iw-iw/zoom)*on/{n}*{amp:.3f}"
        y = cy
    else:
        z = f"min(1.0+{(zmax - 1.0):.4f}*on/{n},{zmax:.4f})"
        x, y = cx, cy
    return (f"scale={w2}:{h2}:force_original_aspect_ratio=increase,"
            f"crop={w2}:{h2},"
            f"zoompan=z='{z}':x='{x}':y='{y}':d=1:s={w}x{h}:fps={fps:.4f}")


def interp_clause(fps: float, speed: float) -> str:
    """慢放镜的光学插帧：先按 fps/speed 的频率插出足够多的帧，再把 PTS 拉长。

    顺序很关键（踩过）：先 setpts 拉长再插帧，等于在**重复帧**之间插帧，插出来的
    还是重复帧（1/2 是静止的）；必须先插帧、后拉长，运动才是连续的。

    这是**兜底滤镜**（ffmpeg 自带 minterpolate）。有 RIFE 权重时 `model_interp()`
    会先把素材真插到 2 倍帧数，这条就不用再叠了——两套一起上反而糊。
    """
    if speed >= 0.995 or speed <= 0.0:
        return ""
    tgt = max(8.0, min(120.0, fps / speed))
    return (f"minterpolate=fps={tgt:.3f}:mi_mode=mci:mc_mode=aobmc:"
            f"me_mode=bidir:vsbmc=1")


# ---------------------------------------------------------------- RIFE 本体（#299）
#
# 为什么是 ONNX 而不是 rife-ncnn-vulkan：那个 45MB 的 ncnn 发行包在本机网络上一直
# 拿不到（GitHub release 直连与 gh-proxy 镜像都只有 ~1MB/3min）。作者 hzwer 的
# RIFE 4.9 有权重，社区导出成 20.5MB 的 ONNX，走 hf-mirror 12 秒下完，onnxruntime
# 直接跑——同一个 IFNet + 光流 + 遮挡 mask，不需要 Vulkan、不需要编译。
# 代价：CPU 推理约 0.42s/帧对（416×704），一条 2 秒慢放镜 ≈ 20 秒。

_RIFE_WEIGHTS = [
    Path(r"D:\WFMJ\drama-studio\tools\rife\rife49_sim.onnx"),
    Path(__file__).resolve().parents[3] / "tools" / "rife" / "rife49_sim.onnx",
]
_RIFE_CLI = [
    Path(r"D:\WFMJ\drama-studio\tools\rife_cli.py"),
    Path(__file__).resolve().parents[3] / "tools" / "rife_cli.py",
]


def rife_weight() -> Path | None:
    env = os.environ.get("DRAMA_RIFE")
    if env and Path(env).is_file():
        return Path(env)
    for p in _RIFE_WEIGHTS:
        if p.is_file():
            return p
    return None


def rife_cli() -> Path | None:
    for p in _RIFE_CLI:
        if p.is_file():
            return p
    return None


def rife_available() -> bool:
    """权重 + CLI + onnxruntime 三者齐了才算可用。"""
    if not (rife_weight() and rife_cli()):
        return False
    try:
        import onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def model_interp(src: Path, dst: Path, cin: float, cout: float,
                 factor: int = 2) -> bool:
    """把 src 的 [cin,cout) 用 RIFE 插到 factor 倍帧数，输出 dst（同长、同尺寸）。

    返回是否成功。失败一律返回 False，由调用方回落到 minterpolate——插帧是锦上
    添花，不能因为插帧把整条渲染搞崩。
    """
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        return False
    cli, wgt = rife_cli(), rife_weight()
    if not (cli and wgt):
        return False
    seg = dst.with_name(dst.stem + "_trim.mp4")
    try:
        _ff(["-y", "-v", "error", "-ss", f"{cin:.3f}", "-i", str(src),
             "-t", f"{max(0.2, cout - cin):.3f}", "-an", *_NV, str(seg)],
            "rife 预切")
        _run([str(sys.executable), str(cli), "--in", str(seg), "--out", str(dst),
              "--factor", str(factor), "--model", str(wgt), "--no-audio"],
             "rife 插帧")
        return dst.is_file() and dst.stat().st_size > 1024
    except Exception as e:
        print(f"[#299] RIFE 插帧失败，回落 minterpolate：{e}", flush=True)
        return False
    finally:
        try:
            seg.unlink(missing_ok=True)
        except Exception:
            pass