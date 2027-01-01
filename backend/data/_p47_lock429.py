"""#429 实测：只跑「锁脸」这一环，比较 4 步快档与 25 步成片档的真实耗时。

用法：
    python backend/data/_p47_lock429.py fast        # 4 步 Lightning（20 秒级）
    python backend/data/_p47_lock429.py final       # 25 步（152 秒级）
    python backend/data/_p47_lock429.py both        # 先快后慢，两图并排对比

跑的是 P47 ep2 s4（shot 588，单人特写、已有一张首帧），同一张底图、同一份脸锁提示词，
只改步数/是否挂 LoRA，所以耗时差就是"步数 + 蒸馏 LoRA"的净效果。
"""
import asyncio
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.comfyui_adapter import ComfyUIAdapter      # noqa: E402
from app.db import SessionLocal, Shot                         # noqa: E402
from app.services.face_lock import lock_frame                # noqa: E402
from app.services.face_lock import FACE_LOCK_FAST, FACE_FAST_LORA  # noqa: E402


async def one(shot_id: int, fast: bool, tag: str):
    with SessionLocal() as db:
        shot = db.get(Shot, shot_id)
        src = Path(str(shot.first_frame_path or ""))
        if not src.is_file():
            raise SystemExit(f"shot {shot_id} 没有首帧文件：{src}")
        base = src.with_name(f"{src.stem}_base429{src.suffix}")
        shutil.copy2(src, base)          # 每轮都从同一张底图出发
        t0 = time.time()
        out, info = await lock_frame(db, ComfyUIAdapter(), shot, base,
                                     denoise=0.65, fast=fast,
                                     on_stage=lambda s: print("  ·", s, flush=True))
        sec = round(time.time() - t0, 1)
        dst = Path(f"docs/img/_probe429/lock_{tag}.png")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out, dst)
    print(f"[{tag}] {sec}s  fast={fast}  ->  {out.name}  (对比图 {dst})", flush=True)
    print("   meta:", info, flush=True)
    return dict(tag=tag, sec=sec, fast=fast, meta=info)


async def main(argv):
    mode = (argv[0] if argv else "both").lower()
    shot_id = 588
    print(f"FACE_LOCK_FAST 默认 = {FACE_LOCK_FAST}，快档 LoRA = {FACE_FAST_LORA}", flush=True)
    rows = []
    if mode in ("fast", "both"):
        rows.append(await one(shot_id, True, "fast"))
    if mode in ("final", "both"):
        rows.append(await one(shot_id, False, "final"))
    print("\n===== 锁脸实测 =====")
    for r in rows:
        print(f"  {r['tag']:<5} {r['sec']:>7.1f}s  fast={r['fast']}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
