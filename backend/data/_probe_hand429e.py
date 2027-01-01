"""#429e 手部局部重绘探针：拿 #429d 验手时崩掉的几张首帧直接修，验证效果与耗时。

用法：
    python _probe_hand429e.py            # 修 s1（585）4 步档产物
    python _probe_hand429e.py <图路径>   # 修指定图
    python _probe_hand429e.py <图路径> 0.55 0.70   # 指定多个 denoise 各出一版

产物落在同目录 `*_handlock.png`（denoise 多档时带后缀），并打印修改前后的 hand_qc 结论。
"""
import asyncio
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.services import hand_lock  # noqa: E402

DEFAULT = Path(r"backend/data/projects/47/shots/p47_s1_first_00007_.png")


async def run(path: Path, denoises: list[float]) -> None:
    comfy = ComfyUIAdapter()
    for dn in denoises:
        t0 = time.time()
        dst, meta = await hand_lock.lock_hands(comfy, path, denoise=dn,
                                               on_stage=lambda s: print("  ·", s, flush=True))
        sec = round(time.time() - t0, 1)
        print(f"denoise={dn}  {sec}s  -> {dst}", flush=True)
        print(f"  meta: { {k: v for k, v in meta.items() if k != 'path'} }", flush=True)
        if denoises.index(dn) > 0:
            alt = dst.with_name(f"{dst.stem}_d{str(dn).replace('.', '')}.png")
            shutil.move(str(dst), str(alt))
            print(f"  另存 {alt.name}", flush=True)


def main() -> None:
    args = sys.argv[1:]
    path = Path(args[0]) if args else DEFAULT
    dns = [float(x) for x in args[1:]] or [hand_lock.HAND_LOCK_DENOISE]
    print(f"处理 {path}（{len(dns)} 档 denoise）", flush=True)
    asyncio.run(run(path, dns))


if __name__ == "__main__":
    main()
