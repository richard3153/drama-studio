"""ep5 整集重跑辅助：备份并清空 video_path / end_frame_path，让 batch-videos 重新出片。

不清 end_frame_path 的话，generate_shot_video 会把旧的 AI 尾帧当 has_end；
但 P18 ep5 的 end_frame_path 本来就全空，这里只做"清视频 + 备份"。
备份写 data/projects/18/_video_paths_backup_<ts>.json，出事能照原样写回。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, r"D:\WFMJ\drama-studio\backend")

from sqlalchemy import select  # noqa: E402

from app.db import SessionLocal, Shot  # noqa: E402

EID = 5


def main() -> None:
    db = SessionLocal()
    try:
        shots = list(db.scalars(select(Shot).where(Shot.episode_id == EID).order_by(Shot.idx)))
        bak = [{"idx": s.idx, "video_path": s.video_path, "end_frame_path": s.end_frame_path}
               for s in shots]
        dst = Path(rf"D:\WFMJ\drama-studio\backend\data\projects\18\_video_paths_backup_{int(time.time())}.json")
        dst.write_text(json.dumps(bak, ensure_ascii=False, indent=1), encoding="utf-8")
        for s in shots:
            s.video_path = ""
            s.end_frame_path = ""
        db.commit()
        print("backup ->", dst)
        print("cleared", len(shots), "shots")
    finally:
        db.close()


if __name__ == "__main__":
    main()