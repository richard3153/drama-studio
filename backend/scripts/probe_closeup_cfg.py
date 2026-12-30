"""近景空镜锚的 cfg / denoise 对照探针（#413）。

背景：s2 用无人空镜当 init，denoise 0.62 与 0.85 两次都**完全没长出人**，出图和底板
几乎一样。而 t2i（denoise 0.97 场景弱锚）能画出人，只是永远是"海边站着的全身"。
两者放在一起指向同一个嫌疑：img2img 那条链路里 `KSampler.cfg` 被固定成 1.0
（`QWEN_CFG`，注释说 qwen_image_2.1_int8 是蒸馏档），cfg=1 时正向提示词只有 1 倍
引导，构图完全由 init 决定 —— init 是空镜就出空镜，init 是全景就出全景。

本探针不碰后端、不写库、不改默认值，只对同一张底板跑几组 (cfg, denoise)，
用**小尺寸**先看"人有没有长出来、景别对不对"，再决定要不要改代码。

用法：
    python scripts/probe_closeup_cfg.py 45 2 [--height 896] [--width 512]

输出：data/_probe_closeup_cfg/s2_cfg1.0_dn0.75.png 之类，逐张打印耗时。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402
from app.config import DATA_DIR, DB_PATH  # noqa: E402
from app.services.shot_service import _face_ref_paths, _inject_ref_nodes  # noqa: E402

MODEL = "qwen_image_2.1_int8_convrot.safetensors"
OUT = DATA_DIR / "_probe_closeup_cfg"

#: 对照格子：(cfg, denoise)。cfg 1.0 是现在的默认，2.5 / 3.5 看会不会把提示词叫醒。
GRID = [(1.0, 0.75), (2.5, 0.75), (3.5, 0.75), (3.5, 0.90)]


def _load(pid: int, idx: int) -> dict:
    c = sqlite3.connect(str(DB_PATH))
    c.row_factory = sqlite3.Row
    r = c.execute("select * from shots where episode_id=? and idx=?", (pid, idx)).fetchone()
    if not r:
        raise SystemExit(f"没有 s{idx}")
    return dict(r)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("episode_id", type=int)
    ap.add_argument("idx", type=int)
    ap.add_argument("--width", type=int, default=512)
    ap.add_argument("--height", type=int, default=896)
    ap.add_argument("--plate", default="")
    ap.add_argument("--refs", type=int, default=1, help="参考图张数（1=只脸锁，2=脸锁+立绘）")
    ap.add_argument("--grid", default="", help="自定义格子，形如 3.5:0.9,3.5:0.8")
    a = ap.parse_args()

    row = _load(a.episode_id, a.idx)
    plate = Path(a.plate) if a.plate else \
        DATA_DIR / f"projects/{row['project_id']}/assets/p{row['project_id']}_closeup_plate.png"
    if not plate.exists():
        raise SystemExit(f"底板不存在: {plate}")

    prompt = str(row["image_prompt"] or "")
    neg = str(row.get("negative_prompt") or "") or "extra people, text, watermark, deformed limbs"
    print(f"镜 s{row['idx']} {row['shot_size']}/{row['characters_json']}")
    print(f"底板 {plate.name}")
    print(f"正向前 160 字：{prompt[:160]}...")

    comfy = ComfyUIAdapter()
    await comfy.start() if hasattr(comfy, "start") else None
    uploaded = await comfy.upload_image(str(plate))

    refs = _face_ref_paths_local(row, limit=a.refs)
    print(f"参考图 {len(refs)} 张：" + " | ".join(Path(x).name for x in refs))

    grid = GRID
    if a.grid:
        grid = []
        for kv in a.grid.split(","):
            c, _, d = kv.partition(":")
            grid.append((float(c), float(d)))

    OUT.mkdir(parents=True, exist_ok=True)
    for cfg, dn in grid:
        wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
            "positive_text": prompt, "negative_text": neg,
            "LoadImage.image": uploaded,
            "ImageScale.width": a.width, "ImageScale.height": a.height,
            "KSampler.denoise": dn, "KSampler.seed": 20261230,
            "KSampler.cfg": cfg,
            "UNETLoader.unet_name": MODEL,
        })
        if refs:
            await _inject_ref_nodes(wf, comfy, refs)
        tag = f"s{row['idx']}_cfg{cfg}_dn{dn}"
        t0 = time.time()
        try:
            outs = await comfy.run(wf, filename_prefix=f"probe_{tag}",
                                   save_root=OUT, timeout=900)
        except Exception as e:  # noqa: BLE001
            print(f"  {tag}: 失败 {e}")
            continue
        p = Path(outs[0])
        if p.suffix != ".png":
            p = p.with_suffix(".png")
        dst = OUT / f"{tag}{p.suffix}"
        if p.exists() and p.resolve() != dst.resolve():
            p.replace(dst)
        print(f"  {tag}: {int(time.time() - t0)}s → {dst.name}")


def _face_ref_paths_local(row: dict, limit: int = 1) -> list[str]:
    """按本镜角色取脸锁特写；limit=2 时再补一张正面立绘（与首帧链路一致）。

    首帧链路对单人镜发的是"脸锁 + 正面立绘"两张（`_face_ref_paths(limit=2)`），
    而多图 edit 的语义会随张数变化 —— 探针必须能复现这个张数差异。
    """
    try:
        names = [str(x).strip() for x in json.loads(row.get("characters_json") or "[]") if str(x).strip()]
    except Exception:
        return []
    if not names:
        return []
    pid = row["project_id"]
    d = DATA_DIR / f"projects/{pid}/assets"
    out: list[str] = []
    hit = sorted(d.glob(f"p{pid}_portrait*_face_*.png"))
    if hit:
        out.append(str(hit[0]))
    if limit >= 2:
        view = sorted(d.glob(f"p{pid}_view_front_*.png"))
        if view:
            out.append(str(view[-1]))
    return out


if __name__ == "__main__":
    asyncio.run(main())
