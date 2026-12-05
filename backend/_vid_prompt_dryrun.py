"""视频提示词 dry-run（2026-12-05）：不提交 ComfyUI，只验证提交前的最终 prompt。

做法：monkeypatch ComfyUIAdapter.run，在真正提交那一刻把 prompt 抓下来并中断，
这样能核对"去重后的最终串"而不烧 GPU。

跑法：cd backend; .venv\\Scripts\\python.exe _vid_prompt_dryrun.py [shot_id]
"""
import asyncio
import json
import re
import sys

from app.adapters import comfyui_adapter as CA
from app.db import SessionLocal, Shot, TaskRecord
from app.services import shot_service

SHOT_ID = int(sys.argv[1]) if len(sys.argv) > 1 else 10
CAPTURED = {}


async def _fake_run(self, wf, **kw):
    # 抓 prompt：H3 模板 prompt 挂在 MiniMaxH3ImageToVideo 节点上；wan 系看 positive_text
    for nid, node in wf.items():
        ct = node.get("class_type", "")
        if ct == "MiniMaxH3ImageToVideo":
            CAPTURED["prompt"] = node["inputs"].get("prompt", "")
            CAPTURED["length"] = node["inputs"].get("length")
            CAPTURED["size"] = (node["inputs"].get("width"), node["inputs"].get("height"))
    if "prompt" not in CAPTURED:
        CAPTURED["positive_text"] = wf.get("positive_text", "")
    raise CA.ComfyUIError("dry-run：已截获提示词，未提交")


async def main():
    CA.ComfyUIAdapter.run = _fake_run
    with SessionLocal() as db:
        shot = db.get(Shot, SHOT_ID)
        if not shot:
            raise SystemExit(f"shot {SHOT_ID} 不存在")
        t = TaskRecord(type="shot_video", status="running", project_id=shot.project_id,
                       params_json=json.dumps({"shot_id": SHOT_ID}))
        db.add(t)
        db.commit()
        tid = t.id
        try:
            await shot_service.generate_shot_video(db, t, {"shot_id": SHOT_ID})
        except Exception as e:
            print("中断原因：", str(e)[:120])
        finally:
            db.delete(db.get(TaskRecord, tid))
            db.commit()

    p = CAPTURED.get("prompt") or CAPTURED.get("positive_text") or ""
    db_prompt = None
    with SessionLocal() as db:
        db_prompt = db.get(Shot, SHOT_ID).video_prompt
    print(f"总长 {len(p)}（库内原文 {len(db_prompt)}）  length={CAPTURED.get('length')} size={CAPTURED.get('size')}")
    print("--- 重复检查 ---")
    for tok in ["cinematic film still", "shallow depth of field", "teal-orange color grading",
                "same location", "body language readable", "single continuous take"]:
        n = p.lower().count(tok)
        print(f"  {tok!r}: {n}" + ("" if n <= 1 else "  ⚠️ 仍重复"))
    # 粗检：同一 6 词片段出现两次
    words = re.findall(r"[a-z]+", p.lower())
    grams = [" ".join(words[i:i + 6]) for i in range(0, max(0, len(words) - 6))]
    seen, dup = set(), []
    for g in grams:
        if g in seen and g not in dup:
            dup.append(g)
        seen.add(g)
    print("--- 6-gram 重复片段 ---")
    print("  " + ("无" if not dup else "; ".join(dup[:6])))
    print("--- 前 420 字 ---")
    print(p[:420])


asyncio.run(main())