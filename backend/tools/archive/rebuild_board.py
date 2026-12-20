"""调版式用：拿最新一组分图重拼设计板，不再重新出图（省 5 分钟/次）。

用法：python _rebuild_board.py <分图目录> <project_id> <entity_id> [seed] [角色名]

注意：三视图（front/side/back）现在由「三视图整图」`p*_board_turn_*.png` 等分裁出，
所以若目录里只有 turn 图、没有裁好的三格，这里会先调 `_cut_turnaround` 现裁一份。
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from app.services.asset_service import _compose_board_image, _cut_turnaround  # noqa: E402

KEYS = ("front", "side", "back", "main", "outfit", "heads", "detail", "props", "turn")


def latest_parts(folder: Path) -> dict:
    """每类各取**最新的那张**。

    注意 ComfyUI 的 SaveImage 按 filename_prefix 各自计数，所以序号不是"批次号"——
    front 可能还是 00001，detail 已经到 00007。只能按修改时间取最新。
    """
    parts: dict[str, Path] = {}
    for p in folder.glob("p*_board_*.png"):
        m = re.match(r"p\d+_board_(" + "|".join(KEYS) + r")_\d+_?\.png$", p.name)
        if not m:
            continue
        key = "front" if m.group(1) == "main" else m.group(1)
        if key not in parts or p.stat().st_mtime > parts[key].stat().st_mtime:
            parts[key] = p
    if not parts:
        raise SystemExit("没找到分图")
    return parts


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    pid, eid = sys.argv[2], sys.argv[3]
    seed = int(sys.argv[4]) if len(sys.argv) > 4 else 9999
    name = sys.argv[5] if len(sys.argv) > 5 else "陈默"
    parts = latest_parts(folder)

    need = [k for k in ("front", "side", "back") if k not in parts]
    if need and "turn" in parts:
        print(f"从整图裁三视图（缺 {need}）")
        parts.update(_cut_turnaround(parts["turn"], folder, pid, seed))
    parts.pop("turn", None)

    print("parts:", sorted(parts))
    b, f = _compose_board_image(parts, pid, eid, seed, name, "中国人")
    print("board:", b)
    print("face :", f)