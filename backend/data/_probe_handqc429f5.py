"""#429f 验收：收严筛选口径后，591（s7）两只手能否被**自动**选中并修好。

#429e 时这两只手 issues 全空，只能手工 `only_bad=False` 硬修；本轮加了 suspect 档，
应当自动命中。顺带验证新文案：25px 那只（新 seed 构图更小）报的是"太小修不了"
而不是"没毛病"。
"""
import asyncio
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.services import hand_lock  # noqa: E402

BASE = Path(r"backend/data/projects/47/shots")


async def main():
    comfy = ComfyUIAdapter()
    # ① 端到端：00009（两只手 w0.081/0.054，minGap 0.157/0.142）
    src = BASE / "p47_s7_first_00009_.png"
    bak = BASE / "p47_s7_first_00009_manual429e.png"
    old = BASE / "p47_s7_first_00009_handlock.png"
    if old.exists() and not bak.exists():
        shutil.copy2(old, bak)          # 保住 #429e 手工修的那版做对照
    targets, rep = hand_lock.hand_targets(src)
    print("目标手:", [(t["box"], t["issues"], t["suspect"]) for t in targets])
    out, info = await hand_lock.lock_hands(comfy, src)
    print("产物:", out.name)
    for k in ("hands", "qc_before", "qc_after", "skipped", "boxes"):
        if k in info:
            print(f"  {k}: {info[k]}")

    # ② 文案：全新 seed 出的那张，只有一只 25px 小手报瑕疵
    src2 = BASE / "p47_s7_first_00010_.png"
    out2, info2 = await hand_lock.lock_hands(comfy, src2)
    print("\n小图:", out2.name, "->", info2.get("skipped") or info2)


asyncio.run(main())
