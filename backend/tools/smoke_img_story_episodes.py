"""#397 图片分镜「多集切分 + 画幅适配」端到端冒烟（真模型、真落库）。

不走 HTTP，直接调服务层跑完整条链路（读图 → 切集 → 逐集串联 → 落库），因为要验的是
服务层行为，不是 FastAPI 序列化。产物落一个**新建的**测试项目，不污染既有项目。

会真烧 GPU：8 张图 × 2 问（qwen3-vl:2b）+ 每集 1 次串联（shot 模型）。8 图 2 集 ≈ 3-5 分钟。

用法：
  python -m tools.smoke_img_story_episodes            # 8 图 / 自动切集 / auto 适配
  python -m tools.smoke_img_story_episodes --n 4 --episodes 1 --fit crop
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import AssetImage, Episode, Project, SessionLocal, TaskRecord   # noqa: E402

# 混合画幅：4 张竖图（与 9:16 基本一致）+ 2 张 16:10 横图 + 2 张 4:3 图（走 pad）
SRC = [
    r"D:\WFMJ\drama-studio\backend\data\projects\34\outline_imgs\ol_1798367870518820700.png",
    r"D:\WFMJ\drama-studio\backend\data\projects\34\outline_imgs\ol_1798367870545794700.png",
    r"D:\WFMJ\drama-studio\backend\data\projects\34\outline_imgs\ol_1798367870561090200.png",
    r"D:\WFMJ\drama-studio\backend\data\projects\34\outline_imgs\ol_1798367870576018400.png",
    r"D:\WFMJ\drama-studio\docs\img\cfg386_models.png",
    r"D:\WFMJ\drama-studio\docs\img\cfg386_queue.png",
    r"D:\WFMJ\drama-studio\docs\img\charlib_accessory_edit.png",
    r"D:\WFMJ\drama-studio\docs\img\p27_s24_versions.jpg",
]


def pick_sources(n: int) -> list[str]:
    out = [p for p in SRC if Path(p).is_file()]
    if len(out) < n:                     # 数量不够就循环复用（冒烟只看链路，不看重图）
        out = (out * ((n // max(1, len(out))) + 1))[:n]
    return out[:n]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--episodes", type=int, default=0)
    ap.add_argument("--fit", default="auto")
    ap.add_argument("--aspect", default="9:16")
    a = ap.parse_args()

    srcs = pick_sources(a.n)
    if len(srcs) < 2:
        print("找不到可用的源图，检查 SRC 路径")
        return
    db = SessionLocal()
    try:
        proj = Project(name=f"P397_imgstory_{a.n}img_{a.fit}", aspect_ratio=a.aspect,
                       style_preset="anime_2d")
        db.add(proj)
        db.commit()
        db.refresh(proj)
        pid = proj.id
        ids = []
        for p in srcs:
            ai = AssetImage(project_id=pid, kind="outline_ref", file_path=p,
                            prompt="", meta_json="{}")
            db.add(ai)
            db.commit()
            db.refresh(ai)
            ids.append(ai.id)
        task = TaskRecord(type="outline_images", status="running", progress=0.0,
                          stage="冒烟", project_id=pid, params_json=json.dumps(
                              {"project_id": pid, "asset_ids": ids,
                               "episodes": a.episodes, "fit": a.fit},
                              ensure_ascii=False))
        db.add(task)
        db.commit()
        db.refresh(task)
        print(f"项目 {pid}（{a.aspect}）{len(ids)} 图；episodes={a.episodes} fit={a.fit}")

        from app.services.image_story import outline_from_images
        res = await outline_from_images(db, task, {
            "project_id": pid, "asset_ids": ids,
            "episodes": a.episodes, "fit": a.fit,
            "genre": "悬疑", "idea": "同一栋老楼里，每张图是一个时间点",
        })
        print("\n== 返回体 ==")
        print(json.dumps({k: v for k, v in res.items()
                          if k in ("episode_count", "fit", "aspect", "shots_count")},
                         ensure_ascii=False))
        for ep in res.get("episodes", []):
            imgs = ep.get("images") or []
            print(f"\n第 {ep.get('episode_idx')} 集 ep_id={ep.get('episode_id')} "
                  f"标题={ep.get('title')} 覆盖图 {imgs[:1]}–{imgs[-1:]} "
                  f"镜数={len(ep.get('shots') or [])}")
            print("   logline:", (ep.get("logline") or "")[:80])
            print("   hook   :", (ep.get("hook") or "")[:80])
        # 落库校验：每条 shot 的 qc_note 是否带画幅适配说明（Episode 没有 qc_note，说明在镜头上）
        from app.db import Shot
        eps = db.query(Episode).filter(Episode.project_id == pid).order_by(Episode.idx).all()
        print(f"\n== 落库 {len(eps)} 集 ==")
        for e in eps:
            shots = db.query(Shot).filter(Shot.episode_id == e.id).order_by(Shot.idx).all()
            fitlines = [s.qc_note.split("；")[-1] for s in shots if "画幅" in (s.qc_note or "")]
            print(f"ep{e.idx} ep_id={e.id} 「{e.title}」 shots={len(shots)} "
                  f"带画幅说明 {len(fitlines)}/{len(shots)}")
            for x in fitlines[:2]:
                print("    ", x)
        print(f"\n项目 {pid} 可用前端打开：http://127.0.0.1:8766/?stage=script&project={pid}")
    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(main())
