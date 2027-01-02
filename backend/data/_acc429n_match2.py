# -*- coding: utf-8 -*-
"""第 5 项补证（受控版）：提示词与首帧同镜头 + 短片段，判断"换装/换景"是不是提示词写歪导致的。

上一轮四档 A/B 的提示词是"悬崖黄昏的白衣剑客"，而首帧是"室内青袍角色"，两者不是一个镜头。
上一版补跑把提示词写成一大段（还带 no cut / no scene change），结果 27 分钟没出片——长提示词
让条件序列变长、显存又只剩 0.5G，代价不可接受，已中止。这一版把变量压到最小：
同样是 turbo 4 步 / 768×1344 / seed 20270102，只把 length 降到 49 帧、提示词压到一句话。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app.scheduler import gpu_lockfile as GL          # noqa: E402
import _ab429k_video as P                            # noqa: E402

P.PROMPT = ("a young man in a teal hanfu robe standing still against a plain gray wall, "
            "subtle breathing, the robe hem stirring slightly")

TAG = "acc_match_short"

if __name__ == "__main__":
    try:
        with GL.hold_sync(f"probe:{TAG}", kind="probe", wait_s=900):
            r = P.run_once(TAG, wf="turbo", length=49)
        print("RESULT", r)
    except GL.GpuBusy as e:
        raise SystemExit(f"显卡被占：{e}")
