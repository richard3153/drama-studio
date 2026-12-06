# -*- coding: utf-8 -*-
"""补回 project 4 丢失的第 9 镜。

freelist 里没捞到 idx=9 的行，但素材完好：
  data/projects/4/shots/p4_s9_first_00001..00004_.png
  data/projects/4/shots/p4_s9_first_chain_00001_.png   ← 接力版，作首帧
  data/projects/4/shots/p4_s9_video_00001_.mp4         ← 4.2MB，status=video_ready
剧情位置由邻居锁定：s8.next_goal 与 s10.prev_summary 都写着
"doctor forces wide grin, eyes glow faintly with unnatural light"，
与本镜首帧（护士惊骇特写 + 左侧医生半脸）一致。

做法：整行复制 s8（55 列全量，避免 NOT NULL 漏填），再覆盖差异字段。

用法：python _restore_s9.py [apply]
"""
import sqlite3
import sys
from pathlib import Path

DB = Path("data/drama_studio.sqlite3")
APPLY = "apply" in sys.argv

FIRST = Path("data/projects/4/shots/p4_s9_first_chain_00001_.png").resolve()
VIDEO = Path("data/projects/4/shots/p4_s9_video_00001_.mp4").resolve()
OLD = "doctor collapses onto mattress"
NEW = "doctor forces wide grin, eyes glow faintly with unnatural light"


def swap(text: str) -> str:
    if not text:
        return ""
    t = text.replace(OLD, NEW)
    t = t.replace("medium shot", "close-up")
    t = t.replace("nurse grabs his arm to stop fall", "nurse freezes, mouth open in horror")
    return t


def main():
    if not FIRST.exists() or not VIDEO.exists():
        print("素材缺失，放弃补建：", FIRST.exists(), VIDEO.exists())
        return 1
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    if con.execute("select 1 from shots where project_id=4 and idx=9").fetchone():
        print("idx=9 已存在，无需补建")
        return 0

    src = dict(con.execute("select * from shots where project_id=4 and idx=8").fetchone())
    s10 = con.execute("select prev_summary,next_goal,subject_action from shots where project_id=4 and idx=10").fetchone()
    src.pop("id")

    src.update({
        "idx": 9,
        "shot_size": "特写",
        "framing_start": "特写",
        "framing_end": "特写",
        "camera_move": "推镜",
        "camera_speed": "slow",
        "camera_dir": "in",
        "focal_length": "85mm",
        "duration": 4,
        "subject_action": NEW + "; nurse freezes, mouth open in horror",
        "dialogue": "护士（惊骇）：林医生……你、你在笑什么？",
        "sfx": "eerie low hum + nurse sharp gasp",
        "props_json": "[]",
        "characters_json": '["林越", "护士"]',
        "action_beats_json": '[{"text": "doctor forces wide grin", "phase": "trigger"}, '
                             '{"text": "eyes glow faintly with unnatural light", "phase": "peak"}]',
        "atmosphere": "uncanny dread",
        "beat": "reveal",
        "transition_in": "cut_on_action",
        "state": "doctor grinning unnaturally",
        "task": "reaction",
        "needs_end_frame": 0,
        "prev_summary": "continuous scene from the previous shot (doctor collapses onto mattress, "
                        "nurse grabs his arm to stop fall), same location, continuous time",
        "next_goal": "sets up next shot: two men in black walk briskly into room, hold folders tightly",
        "image_prompt": swap(src["image_prompt"]),
        "end_frame_prompt": "",
        "key_frame_prompt": swap(src["key_frame_prompt"]),
        "video_prompt": swap(src["video_prompt"]),
        "first_frame_path": str(FIRST),
        "end_frame_path": "",
        "video_path": str(VIDEO),
        "status": "video_ready",
    })

    cols = list(src.keys())
    print("=== 待写入行 ===")
    for k in ("idx", "shot_size", "camera_move", "duration", "subject_action", "dialogue",
              "characters_json", "status", "first_frame_path", "video_path"):
        print(f"  {k}: {src[k]}")
    print("  image_prompt:", src["image_prompt"][:260], "...")

    if not APPLY:
        print("\n（预演，加 apply 执行）")
        return 0

    con.execute(f"insert into shots ({','.join(cols)}) values ({','.join('?' * len(cols))})",
                [src[c] for c in cols])
    con.commit()
    n = con.execute("select count(*) from shots where project_id=4").fetchone()[0]
    idxs = [r[0] for r in con.execute("select idx from shots where project_id=4 order by idx")]
    print(f"\n写入完成：project4 镜头 {n} 个，idx = {idxs}")
    return 0


if __name__ == "__main__":
    sys.exit(main())