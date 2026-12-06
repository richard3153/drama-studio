"""调版式用：拿最新一组分图重拼设计板，不再重新出图（省 5 分钟/次）。

用法：python _rebuild_board.py <分图目录> <project_id> <entity_id> [seed] [角色名]
"""
import sys
import re
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.services.asset_service import _compose_board_image  # noqa: E402


def latest_parts(folder: Path) -> dict:
    """按 `p6_board_<key>_000NN_.png` 的后缀序号，每组取最新一批。"""
    batches: dict[int, dict[str, Path]] = {}
    for p in folder.glob("p*_board_*_*.png"):
        m = re.match(r"p\d+_board_(main|outfit|heads|detail|props)_(\d+)_?\.png$", p.name)
        if not m:
            continue
        batches.setdefault(int(m.group(2)), {})[m.group(1)] = p
    if not batches:
        raise SystemExit("没找到分图")
    idx = max(batches)
    return batches[idx]


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    pid, eid = sys.argv[2], sys.argv[3]
    seed = sys.argv[4] if len(sys.argv) > 4 else "9999"
    name = sys.argv[5] if len(sys.argv) > 5 else "陈默"
    parts = latest_parts(folder)
    print("parts:", sorted(parts))
    b, f = _compose_board_image(parts, pid, eid, int(seed), name, "中国人")
    print("board:", b)
    print("face :", f)