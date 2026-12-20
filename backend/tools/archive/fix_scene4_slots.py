"""#323 修 P17「青铜灯·灯芯特写」场景槽位：中文槽位 → 英文（翻译缓存当时没跑到）。

只改这一个场景的 prompt_json 与 base_prompt（设计图提示词），不动其它资产。
"""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import SessionLocal, Scene, Project
from app.style_presets import assemble_scene_prompt

SLOTS = {
    "space": "extreme close-up of the bronze lantern body and its wick, the lamp fills the frame",
    "era": "ancient Chinese bronze ritual vessel, traditional lost-wax casting craft",
    "elements": ("foreground: the burning wick and its small flame; midground: hexagonal "
                 "bronze lamp body with cut-out lattice panels; background: none, the lamp "
                 "occupies the whole frame"),
    "light": "the wick flame is the only light source, warm amber, deep shadows in the lattice",
    "mood": "still, sacred, mysterious",
}

with SessionLocal() as db:
    sc = db.query(Scene).filter(Scene.project_id == 17, Scene.name == "青铜灯·灯芯特写").first()
    if not sc:
        print("scene not found")
        raise SystemExit(1)
    p = db.get(Project, 17)
    preset = p.style_preset or "anime_2d"
    sc.prompt_json = json.dumps(SLOTS, ensure_ascii=False)
    sc.base_prompt = assemble_scene_prompt(SLOTS, preset, fallback_subject="青铜灯 灯芯 特写")
    db.commit()
    print("preset:", preset)
    print(sc.base_prompt[:400])