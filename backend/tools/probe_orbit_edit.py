"""探针：只测「斜角小步编辑」这一条腿的提示词，不碰服务层。

用途：orbit_check 里 45/135/225/315 四帧由 Qwen-Edit 从最近一侧转 45° 得到。
第一版提示词（"turn the same person by about 45 degrees…"）真跑后发现两类缺陷：

  1. 45°/315° 被重新构图：人物放大、头顶被切、头发变成灰白长发；
  2. 135°/225° 仍出重影（半透明第二个人）。

本脚本把新提示词单独跑一遍，先把单帧跑对，再改回服务层，避免"改一版、跑 15 分钟、
整条环绕带重来"。

用法（后端需在跑、ComfyUI 空闲）：
    python -m tools.probe_orbit_edit --pid 29 --cid 78 --angles 45,135
产物：backend/data/projects/{pid}/assets/orbit/probe_{angle}_v{n}.png
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import SessionLocal, Character  # noqa: E402
from app.services import asset_service as A  # noqa: E402
from app.services import orbit_check as OC  # noqa: E402
from app.adapters.comfyui_adapter import ComfyUIAdapter  # noqa: E402

# v2：把"转身"改成"换机位"，并钉死构图与头发，正面提示词里直接否掉第二个人
PROMPT_V2 = (
    "same character, same costume, same plain light grey studio backdrop; "
    "redraw this standing figure as seen from a camera moved about {step} degrees around "
    "{them} — {target} ({cn}); the figure keeps the SAME size and the SAME position in the "
    "frame as the input image: head fully inside with a small margin above, both feet fully "
    "visible at the bottom, no zoom in, no tighter crop; keeping exactly the same hair colour "
    "and hair length, the same face, the same garment cut, fabric, colours and props; "
    "exactly one person in the picture, one solid single figure"
)

NEG_V2 = (OC.NEG + ", zoom in, tighter framing, cut off head, missing feet, grey hair, "
                       "white hair, long hair, second person, extra figure in background, "
                       "duplicate body, transparent copy")


def targets(angle: int, plan: dict) -> tuple[str, str, str]:
    """(转多少度, 往角色哪一侧转, 目标机位英文) —— 只说镜头看到哪个机位，不说左右手。"""
    step = abs(int(plan.get("step") or 45))
    side = "the character's right" if angle in (45, 90, 135) else "the character's left"
    return str(step), side, OC.ANGLE_EN[angle]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pid", type=int, default=29)
    ap.add_argument("--cid", type=int, default=78)
    ap.add_argument("--angles", default="45,135")
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--tag", default="v2")
    args = ap.parse_args()

    db = SessionLocal()
    try:
        ch = db.get(Character, args.cid)
        if ch is None:
            print(f"角色 {args.cid} 不存在")
            return 2
        have = OC._resolve_views(db, ch)
        print("三视图:", json.dumps(have, ensure_ascii=False, indent=1))

        from app.scheduler.vram import pick_model
        model_key, model = await pick_model("image_edit", "high", model_key="img_qwen_edit_2511",
                                           allowed_families=frozenset(("qwen_image_edit",)))
        comfy = ComfyUIAdapter()
        out_dir = A.ASSETS_ROOT / str(args.pid) / "assets" / "orbit"
        out_dir.mkdir(parents=True, exist_ok=True)
        base = have.get("front") or OC.front_view_of(db, ch)

        rows = []
        for ang in [int(x) for x in args.angles.split(",") if x.strip()]:
            plan = OC.plan_angle(ang, have)
            src = have.get(plan["src"]) or base
            step, side, target = targets(ang, plan)
            prompt = PROMPT_V2.format(step=step, them=side, target=target, cn=OC.ANGLE_CN[ang])
            from PIL import Image
            with Image.open(src) as im0:
                w, h = im0.size
            t0 = time.time()
            print(f"[{ang}] 源={plan['src']} {w}x{h} 开始…", flush=True)
            p = await A._qwen_edit_two(comfy, model, prompt, NEG_V2, src, None, w, h,
                                       args.seed, out_dir,
                                       f"drama_studio/p{args.pid}_orbit_probe_{ang:03d}")
            m = OC.measure(base, str(p))
            rows.append({"angle": ang, "path": str(p), "cost_s": round(time.time() - t0),
                         "face_dhash": m.get("face_dhash"), "color_shift": m.get("color_shift"),
                         "aspect_drift": m.get("aspect_drift"), "prompt": prompt})
            print(f"[{ang}] 完成 {round(time.time() - t0)}s → {p}", flush=True)
            print(f"     dh={m.get('face_dhash')} col={m.get('color_shift')} "
                  f"asp={m.get('aspect_drift')}", flush=True)

        (__import__("app.config",fromlist=["DATA_DIR"]).DATA_DIR / f"orbit_probe_{args.tag}.json").write_text(
            json.dumps({"tag": args.tag, "pid": args.pid, "cid": args.cid,
                        "prompt": PROMPT_V2, "neg": NEG_V2, "rows": rows},
                       ensure_ascii=False, indent=1), encoding="utf-8")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
