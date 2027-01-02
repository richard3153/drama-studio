# -*- coding: utf-8 -*-
"""G4 槽位派生 dry-run（只读，不改库、不出图、不占卡）。

对 P48 / P47 的每个场景打印：派生值、支撑样本、冲突、与关键词猜测是否一致，
以及"如果点采用"会往提示词里加什么。用真库数据，秒级。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app.db import SessionLocal, Scene, Project          # noqa: E402
from app.services import asset_slots as AS               # noqa: E402
from app.style_presets import assemble_scene_prompt      # noqa: E402


def run(pid: int):
    with SessionLocal() as db:
        p = db.get(Project, pid)
        if not p:
            print(f"P{pid} 不存在")
            return
        print(f"\n===== P{pid} {p.name}（preset={p.style_preset}）")
        for r in AS.preview(db, pid):
            sc = db.get(Scene, r["scene_id"])
            slots = json.loads(sc.prompt_json or "{}")
            base = assemble_scene_prompt(dict(slots), p.style_preset, bool(p.lifelike),
                                         fallback_subject=sc.name)
            # 模拟"点采用"：写入 lock 后重算，看看加了什么
            s2 = dict(slots)
            if r["space_type"] in ("interior", "exterior"):
                s2["space_lock"] = r["space_type"]
            if r["light_dir"]:
                s2["light_lock"] = r["light_dir"]
            adopted = assemble_scene_prompt(s2, p.style_preset, bool(p.lifelike),
                                            fallback_subject=sc.name)
            print(f"\n  [{r['scene_id']}] {r['name']}")
            print(f"    space_type={r['space_type'] or '—'}  tod={r['tod'] or '—'}  "
                  f"light_dir={r['light_dir'] or '—'}  support={r['support']}")
            print(f"    sources={r['sources']}")
            if r["conflicts"]:
                print(f"    ⚠ conflicts={r['conflicts']}")
            if "space_type" in r["agree"]:
                print(f"    与关键词猜测一致: {r['agree']['space_type']}"
                      f"{'  ← 关键词猜错，采用会改画面' if not r['agree']['space_type'] else ''}")
            if base.strip() == adopted.strip():
                print("    采用后提示词：无变化（结构值与原判断等价）")
            else:
                add = AS._added_fragments(base, adopted)
                print(f"    采用后提示词：{len(base)} → {len(adopted)} 字符，新增段 {len(add)}")
                for a in add:
                    print(f"      + {a[:110]}")


if __name__ == "__main__":
    for pid in (48, 47):
        run(pid)
