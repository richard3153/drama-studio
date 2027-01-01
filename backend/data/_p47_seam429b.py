"""#429b 验证：贴回接缝修复效果。

底图用**未锁脸的** p47_s4_first_00010_.png（上一张 _lock.png 里已经烘焙了旧版接缝，
拿它当底图看不出修复效果）。跑两档，输出到 docs/img/_probe429/seam_*.png。
"""
import asyncio
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.comfyui_adapter import ComfyUIAdapter   # noqa: E402
from app.db import SessionLocal, Shot                      # noqa: E402
from app.services.face_lock import lock_frame              # noqa: E402

SRC = Path(r"backend/data/projects/47/shots/p47_s4_first_00010_.png")


async def main():
    with SessionLocal() as db:
        shot = db.get(Shot, 588)
        base = SRC.with_name("p47_s4_first_00010_base429b.png")
        shutil.copy2(SRC, base)
        out, info = await lock_frame(db, ComfyUIAdapter(), shot, base,
                                     denoise=0.65, fast=True,
                                     on_stage=lambda s: print("  ·", s, flush=True))
    dst = Path("docs/img/_probe429/seam_fixed.png")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out, dst)
    print("face_box", info.get("face_box"), "crop", info.get("crop"), "->", dst, flush=True)


asyncio.run(main())
