import asyncio, json, sys
sys.path.insert(0, ".")
from app.services.design_board import cn_gloss, compose_scene_board, compose_prop_board
from pathlib import Path

scene_slots = {"space":"bus interior with seats, rearview mirror, and windows","era":"modern night",
 "elements":"seats, handrails, rearview mirror, bus ticket",
 "light":"dim interior light with flickering overhead bulb, cold blue moonlight outside",
 "mood":"tense, eerie, chaotic"}
prop_slots = {"category":"core","subject":"a sleek black ballpoint pen with a silver clip",
 "era":"modern","details":"matte finish, engraved initials near the cap, slight scuff marks",
 "material":"plastic body with metal ferrule and ink cartridge",
 "purpose":"used by the driver to mark the final passenger's name",
 "interaction":"driver grips it firmly to write the name",
 "text_content":"末班车乘客登记表"}

async def main():
    s2 = await cn_gloss(scene_slots)
    p2 = await cn_gloss(prop_slots)
    print("scene_cn:", json.dumps(s2, ensure_ascii=False))
    print("prop_cn:", json.dumps(p2, ensure_ascii=False))
    a = Path(r"data/projects/6/assets")
    got_s = {"main": a/"p6_scene1_main_273785589.png", "angle2": a/"p6_scene1_board_273785589.png",
             "plan": a/"p6_scene1_board_273785589.png", "detail": a/"p6_scene1_board_273785589.png"}
    bp, mp = compose_scene_board(got_s, 6, 1, 7777, "末班 47 路公交", s2, a)
    print("scene board:", bp)
    got_p = {"hero": a/"p6_prop4_board_hero_00001_.png" if (a/"_parts/p6_prop4_board_hero_00001_.png").exists() else a/"p6_prop4_board_1328891660.png",
             "ortho": a/"p6_prop4_board_1328891660.png", "detail": a/"p6_prop4_board_1328891660.png"}
    bp2, _ = compose_prop_board(got_p, 6, 4, 7777, "圆珠笔", p2, a, flat=False)
    print("prop board:", bp2)

asyncio.run(main())
