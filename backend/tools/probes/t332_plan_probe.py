"""#332 真机实测：只用层 2（切镜）跑一次，看 LLM 是否产出 why / scene_intent。

只读：不落库、不改剧本。取项目 19 的第一场前 4 块剧本文本。
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.db import Episode, Project, SessionLocal  # noqa: E402
from app.services import script_service as S  # noqa: E402
from app.services import shot_pipeline as P  # noqa: E402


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
        chunk = blocks[:_PLAN_CHUNK] if (_PLAN_CHUNK := 4) else blocks
        print(f"项目 {proj.name} / ep{ep.idx} {ep.title} / 场景「{scene.get('name')}」"
              f"块数 {len(blocks)}（送 {len(chunk)} 块）")
        head = ("【实测】这是本集第 1 场，请按导演思维给每刀写 why，第 1 镜另填 scene_intent。\n")
        t0 = __import__("time").time()
        data = await P._plan_chunk(scene, assets, proj.name or "", P.plan_model(),
                                  chunk, head, num_predict=900)
        cost = __import__("time").time() - t0
        shots = data.get("shots") or []
        print(f"\n耗时 {cost:.1f}s，出 {len(shots)} 镜\n")
        for i, sh in enumerate(shots, 1):
            print(f"s{i} [{sh.get('shot_size')}/{sh.get('camera_move')}] {sh.get('brief')}")
            print(f"    why={sh.get('why')!r}  intent={sh.get('scene_intent')!r}")
        lint = __import__("app.services.director_thinking", fromlist=["x"]).plan_lint(shots)
        print("\nplan_lint:", json.dumps(lint, ensure_ascii=False))


asyncio.run(main())