"""#333 真机实测：层 2 注入视觉宪法后跑一次切镜，看风格/画幅/景别是否落到宪法上。

只读：不落库、不改剧本。取项目 19 第一场前 4 块。用法：python _t333_plan_probe.py [pid]
"""
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.db import Episode, Project, SessionLocal  # noqa: E402
from app.services import script_service as S  # noqa: E402
from app.services import shot_pipeline as P  # noqa: E402
from app.services import storyboard_skill as SB  # noqa: E402


async def main():
    with SessionLocal() as db:
        pid = int(sys.argv[1]) if len(sys.argv) > 1 else 19
        ep = db.query(Episode).filter(Episode.project_id == pid).order_by(Episode.idx).first()
        proj = db.get(Project, pid)
        scenes = S.parse_script(ep.script_text or "")
        if not scenes:
            print("剧本解析不到场景")
            return
        scene = scenes[0]
        assets = S._load_asset_lists(db, pid)
        blocks = scene.get("blocks") or []
        chunk = blocks[:4]
        const = SB.constitution(db, proj)
        print(f"项目 {proj.name} / ep{ep.idx} {ep.title} / 场景「{scene.get('name')}」块 {len(blocks)}")
        print(f"宪法长度 {len(const)} 字")
        head = ("【实测】按视觉宪法与导演思维切镜：每刀写 why，第 1 镜填 scene_intent；"
                f"本场剧本约 {sum(len(str(b.get('text') or '')) for b in blocks) / 4:.0f}s。\n")
        t0 = time.time()
        data = await P._plan_chunk(scene, assets, proj.name or "", P.plan_model(),
                                   chunk, head, num_predict=900, constitution=const)
        cost = time.time() - t0
        shots = data.get("shots") or []
        print(f"\n耗时 {cost:.1f}s，出 {len(shots)} 镜\n")
        for i, sh in enumerate(shots, 1):
            print(f"s{i} [{sh.get('shot_size')}/{sh.get('camera_move')}] {sh.get('brief')}")
            print(f"    why={sh.get('why')!r}  intent={sh.get('scene_intent')!r}")
        rep = SB.qa(shots, total_sec=sum(float(x.get("duration") or 0) for x in shots))
        print("\n" + (SB.format_report(rep, name=scene.get("name") or "")))


asyncio.run(main())