"""TI2V-5B 4 步档冒烟：直接打模板出片，验证「节点签名 / 别名 / 帧率 / 耗时」。

为什么单独一个脚本：这条档位与 14B wan21 的差别不在参数，而在 **latent 节点签名**
（`Wan22ImageToVideoLatent` 只有一个输出、没有 end_image），接线对不对只有真跑一次
才能证明。跑通的价值是拿到三个数字：能不能出片、成片多少帧/什么 fps、8G 卡上多久。

用法：
    .venv\\Scripts\\python.exe -m tools.smoke_ti2v5b
    .venv\\Scripts\\python.exe -m tools.smoke_ti2v5b --image <首帧.png> --length 49 --w 480 --h 832
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.comfyui_adapter import ComfyUIAdapter          # noqa: E402
from app.services.shot_service import VIDEO_WF_BY_MODEL, _video_fps  # noqa: E402

MODEL_KEY = "vid_wan22_ti2v5b_4s"
DEFAULT_IMG = "data/projects/27/shots/p27_s3_first_00003_.png"
PROMPT = ("a young man in a dark blue long-sleeve shirt under a grey jacket, "
          "stands still and slowly turns his head toward the camera, "
          "soft grey studio background, subtle breathing motion")


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", default=DEFAULT_IMG)
    ap.add_argument("--length", type=int, default=49, help="帧数，4n+1；49 ≈ 2s@24fps")
    ap.add_argument("--w", type=int, default=480)
    ap.add_argument("--h", type=int, default=832)
    ap.add_argument("--timeout", type=float, default=3600.0)
    args = ap.parse_args()

    img = Path(args.image)
    if not img.exists():
        print(f"首帧不存在：{img}")
        return 2
    wf_name = VIDEO_WF_BY_MODEL[MODEL_KEY]
    fps = _video_fps(MODEL_KEY, "wan22")
    print(f"模板 {wf_name}  fps={fps}  {args.w}x{args.h}  {args.length} 帧")

    comfy = ComfyUIAdapter()
    wf = comfy.load_template(wf_name)
    name = await comfy.upload_image(str(img))
    wf = comfy.apply_overrides(wf, {
        "positive_text": PROMPT,
        "negative_text": "blurry, extra fingers, deformed face, jitter, watermark, text",
        "LoadImage@0.image": name,
        "KSampler.seed": 20261227,
        "WanFirstLastFrameToVideo.length": args.length,
        "WanFirstLastFrameToVideo.width": args.w,
        "WanFirstLastFrameToVideo.height": args.h,
        "WanFirstLastFrameToVideo.end_image": None,   # 5B latent 没这个字段，应被静默跳过
        "CreateVideo.fps": fps,
    })
    t0 = time.time()
    stages: list[str] = []

    def on_stage(s: str):
        stages.append(s)
        print(f"  [{time.time() - t0:6.1f}s] {s}", flush=True)

    try:
        out = await comfy.run(wf, filename_prefix="drama_studio/ti2v5b_smoke",
                              save_root="data/downloads", timeout=args.timeout,
                              on_stage=on_stage)
    except Exception as e:
        print(f"FAIL {type(e).__name__}: {e}")
        return 1
    dt = time.time() - t0

    res = {"model_key": MODEL_KEY, "workflow": wf_name, "image": str(img),
           "size": [args.w, args.h], "length": args.length, "fps": fps,
           "seconds": round(dt, 1), "out": [str(p) for p in (out or [])]}
    if out:
        p = Path(out[0])
        res["bytes"] = p.stat().st_size
        print(f"OK {dt:.0f}s -> {p}  {p.stat().st_size / 1e6:.1f} MB")
        # 用 ffprobe 复核真实帧数与 fps（ComfyUI 的 CreateVideo 有时按帧数删帧）
        import subprocess
        ffp = Path("D:/WFMJ/tools/ffmpeg/bin/ffprobe.exe")
        if ffp.exists():
            r = subprocess.run([str(ffp), "-v", "error", "-select_streams", "v:0",
                                "-show_entries", "stream=nb_frames,r_frame_rate,width,height,duration",
                                "-of", "json", str(p)], capture_output=True, text=True)
            if r.returncode == 0:
                res["probe"] = json.loads(r.stdout)
                print("  probe:", json.dumps(res["probe"].get("streams", [{}])[0]))
    else:
        print("FAIL 没有返回文件")
        res["error"] = "no output"
    Path("data/ti2v5b_smoke.json").write_text(json.dumps(res, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
    return 0 if out else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))