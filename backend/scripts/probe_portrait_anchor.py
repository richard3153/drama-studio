"""只读探针：查某镜为什么没走「角色定妆正脸锚」（近景却落到场景弱锚 0.93）。

    .venv\\Scripts\\python.exe scripts\\probe_portrait_anchor.py 65 2

不做任何写入，只把 `_portrait_anchor_image` 的每一道 return None 闸门逐条打印出来，
用来区分"闸门拦的"和"生成时抛异常被吞的"。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import SessionLocal, Shot, Character  # noqa: E402
from app.services import shot_service as S  # noqa: E402


def main() -> None:
    eid, idx = int(sys.argv[1]), int(sys.argv[2])
    db = SessionLocal()
    shot = db.query(Shot).filter(Shot.episode_id == eid, Shot.idx == idx).first()
    prompt = shot.image_prompt or ""
    print(f"s{idx} shot_size={shot.shot_size!r} angle={shot.camera_angle!r}")
    print("characters_json =", shot.characters_json, " props_json =", shot.props_json)

    names = [str(x).strip() for x in json.loads(shot.characters_json or "[]") if str(x).strip()]
    print("① names =", names, "→ len!=1 ?", len(names) != 1)

    sz = str(shot.shot_size or "")
    print("② 景别闸（要含 特写/近景/close/near）:",
          ("特写" in sz or "近景" in sz or "close" in sz.lower() or "near" in sz.lower()))

    subj = S._action_blob(shot) or ""
    print("③ _subj =", subj[:120])
    face_strong = bool(S._FACE_ZH_RE.search(subj))
    print("   face_strong =", face_strong, " PORTRAIT_PART =",
          bool(S._PORTRAIT_PART_RE.search(subj)))

    has_pr = bool(json.loads(shot.props_json or "[]"))
    print("④ has_props =", has_pr)
    print("⑤ _obj_only_shot =", S._obj_only_shot(shot, prompt))
    print("   _prop_part_mix =", S._prop_part_mix(shot) if hasattr(S, "_prop_part_mix") else "?")
    try:
        print("   _face_anchor_loose =", S._face_anchor_loose(shot, prompt))
    except Exception as e:
        print("   _face_anchor_loose 抛错:", e)

    c = db.query(Character).filter(Character.project_id == shot.project_id,
                                   Character.name == names[0]).first() if names else None
    src = str(getattr(c, "face_lock_path", "") or "") if c else ""
    print("⑥ 角色 =", c.name if c else None, " face_lock =", src,
          " exists =", bool(src) and Path(src).exists())

    root = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) / "data" / "projects" / str(shot.project_id) / "shots"
    try:
        out = S._portrait_anchor_image(db, shot, root, 832, 1216, prompt, bg=None)
        print("⑦ _portrait_anchor_image →", out)
    except Exception as e:
        print("⑦ 抛异常:", type(e).__name__, e)


if __name__ == "__main__":
    main()
