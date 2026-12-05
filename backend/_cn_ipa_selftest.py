"""ControlNet 接入 `_ipa_gen` 的自测（2026-12-06）。

直接调用生产函数 `shot_service._ipa_gen`，不经过 API/队列，用来单独回答三件事：
1) 8G 显存下 SDXL + 双 IPAdapter + depth + openpose 两个 2.5GB ControlNet 能不能跑通；
2) 跑一帧要多久（决定要不要给用户加"慢"的预期）；
3) 构图到底有没有被 hint 钉住（出图与 hint 并排看）。

跑法：python _cn_ipa_selftest.py both|depth|pose|off [hint图]
产物：ComfyUI output/drama_studio/cnipa_*，本地落 data/projects/4/shots/
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.services import shot_service as S  # noqa: E402

MODEL = {"family": "sdxl", "weight": "RealVisXL_V5.0_fp16.safetensors", "vram_gb": 8}
SHOTS = Path(r"D:\WFMJ\drama-studio\backend\data\projects\4\shots")
TMP = SHOTS.parent / "tmp_ref"
HINT = r"D:\WFMJ\drama-studio\backend\data\projects\4\shots\p4_s10_first_00013_.png"
PROMPT = ("cinematic film still, medium shot, three people at a hospital ward doorway, "
          "a young nurse in white uniform seen from behind at the center, "
          "two men in dark suits stepping in from the left, hospital room interior, "
          "fluorescent ceiling light, teal and orange color grading, shallow depth of field")
NEG = ("lowres, blurry, bad anatomy, bad hands, text, watermark, nsfw, worst quality, "
       "deformed, plastic skin, airbrushed skin, cartoon, anime")


def _refs() -> list[str]:
    cand = sorted(TMP.glob("face_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    cand += sorted(TMP.glob("face3_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [str(p) for p in cand[:2]]


async def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "both").lower()
    hint = sys.argv[2] if len(sys.argv) > 2 else HINT
    refs = _refs()
    if len(refs) < 2:
        print("缺参考脸图：", TMP)
        return
    print(f"mode={mode} hint={Path(hint).name} refs={[Path(r).name for r in refs]}")
    comfy = ComfyUIAdapter()

    # 骨架预检：和设备上跑的完全同一段逻辑
    cn = {"mode": mode, "hint": hint, "hint_from": "测试",
          "depth_strength": S.CN_DEPTH_W, "pose_strength": S.CN_POSE_W,
          "depth_end": S.CN_DEPTH_END, "pose_end": S.CN_POSE_END}
    # 可选：python _cn_ipa_selftest.py depth <hint> <depth_strength> <depth_end> <tag>
    if len(sys.argv) > 3:
        cn["depth_strength"] = float(sys.argv[3])
    if len(sys.argv) > 4:
        cn["depth_end"] = float(sys.argv[4])
    tag = sys.argv[5] if len(sys.argv) > 5 else mode
    print("cn =", cn)
    if mode in ("both", "pose"):
        t0 = time.time()
        try:
            ratio = await S._pose_preflight(comfy, hint, SHOTS)
            print(f"骨架预检 {time.time()-t0:.1f}s → 占比 {ratio:.4f}"
                  f"{'（判定无骨架，关 pose）' if ratio < S.CN_POSE_MIN_RATIO else ''}")
            if ratio < S.CN_POSE_MIN_RATIO:
                cn["pose_skip"] = True
        except Exception as e:
            print("骨架预检失败：", e)
            cn["pose_skip"] = True

    t0 = time.time()
    W, H = 832, 464   # 项目 4 是 16:9（shot_dims 长边 832），测试必须与生产同画幅
    hint = S._cn_hint_fit(hint, W, H, SHOTS)
    out = await S._ipa_gen(comfy, MODEL, PROMPT, NEG, refs[0], W, H,
                           20261206, 26, 6.0, 0.5, SHOTS,
                           f"drama_studio/cnipa_{tag}", multi=True, real="photo",
                           ref_path2=refs[1], weight2=0.5, people=True, cn=cn)
    print(f"[{mode}] 完成 {time.time()-t0:.0f}s → {out}")


if __name__ == "__main__":
    asyncio.run(main())