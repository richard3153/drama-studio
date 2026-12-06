"""场景/道具设计板拼版离线自测：不跑模型，用已有资产图当各格，只看版式与真字。

用法：.venv\\Scripts\\python.exe _test_design_board.py
产物：data/projects/6/assets/_boardtest_scene.png / _boardtest_prop.png
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.services.design_board import compose_prop_board, compose_scene_board  # noqa: E402

ASSETS = Path(r"D:\WFMJ\drama-studio\backend\data\projects\6\assets")
OUT = ASSETS

SCENE_SLOTS = {
    "space": "bus interior with seats, rearview mirror, and windows",
    "era": "modern night",
    "elements": "seats, handrails, rearview mirror, bus ticket",
    "light": "dim interior light with flickering overhead bulb, cold blue moonlight outside",
    "mood": "tense, eerie, chaotic",
}
PROP_SLOTS = {
    "category": "core",
    "subject": "a sleek black ballpoint pen with a silver clip and textured grip, capped tightly",
    "purpose": "used by the driver to mark the final passenger's name on the manifest before they vanish",
    "era": "modern",
    "details": "matte finish, engraved initials near the cap, slight scuff marks from frequent use",
    "material": "plastic body with metal ferrule and ink cartridge",
    "interaction": "driver grips it firmly to write the name that will never appear on the bus",
}
FLAT_SLOTS = {
    "category": "core",
    "subject": "blank system list with red pen circle",
    "purpose": "揭示陈默的特殊身份和即将发生的危险",
    "era": "modern",
    "details": "white paper with handwritten names, red pen ink",
    "material": "paper and ink",
    "interaction": "chen mo writes his name on it with a trembling hand",
}

scene_got = {
    "main": ASSETS / "p6_scene1_00001_.png",
    "angle2": ASSETS / "p6_scene2_00001_.png",
    "plan": ASSETS / "p6_scene2_00001_.png",
    "detail": ASSETS / "p6_scene1_00001_.png",
}
prop_got = {
    "hero": ASSETS / "p6_prop4_00004_.png",
    "ortho": ASSETS / "p6_prop4_00003_.png",
    "detail": ASSETS / "p6_prop2_00003_.png",
}

b, m = compose_scene_board(scene_got, 6, 1, 9999, "末班 47 路公交", SCENE_SLOTS, OUT)
print("scene board:", b, "main:", m)
(PATH_SCENE := OUT / "_boardtest_scene.png").write_bytes(Path(b).read_bytes())

p, _ = compose_prop_board(prop_got, 6, 4, 9999, "圆珠笔", PROP_SLOTS, OUT, flat=False)
(PATH_PROP := OUT / "_boardtest_prop.png").write_bytes(Path(p).read_bytes())
print("prop board:", p)

p2, _ = compose_prop_board(prop_got, 6, 1, 9998, "乘客名单", FLAT_SLOTS, OUT, flat=True)
(PATH_FLAT := OUT / "_boardtest_prop_flat.png").write_bytes(Path(p2).read_bytes())
print("flat prop board:", p2)