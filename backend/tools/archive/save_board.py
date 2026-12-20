"""把已有的拼版成品落库（不重新出图）：写 base_look + face_ref，并设角色的锁脸图。

用法：python _save_board.py <project_id> <entity_id> <board.png> <face.png>
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.db import AssetImage, Character, SessionLocal  # noqa: E402


def main(pid: int, eid: int, board: str, face: str) -> None:
    db = SessionLocal()
    try:
        made = []
        for path, kind in ((board, "base_look"), (face, "face_ref")):
            # 一律存绝对路径：face_lock_path 的下游是 `Path(lock).exists()`，
            # 相对路径只在 cwd=backend 时成立，换个启动目录就静默失效。
            p = Path(path).resolve()
            if not p.exists():
                raise SystemExit(f"缺文件: {p}")
            img = AssetImage(project_id=pid, kind=kind, character_id=eid,
                             file_path=str(p), prompt="",
                             meta_json=json.dumps({"compose": "board",
                                                   "entity_type": "character",
                                                   "entity_id": eid,
                                                   "turnaround": "one_canvas_cut",
                                                   "saved_by": "manual"},
                                                  ensure_ascii=False))
            db.add(img)
            db.commit()
            db.refresh(img)
            made.append((img.id, kind))
        ch = db.get(Character, eid)
        if ch:
            ch.face_lock_path = str(Path(face).resolve())
            ch.gen_mode = "board"
            db.commit()
        for i, k in made:
            print(f"asset_id={i} kind={k}")
        print(f"face_lock_path -> {face}")
    finally:
        db.close()


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4])