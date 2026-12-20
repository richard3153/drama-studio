"""离线重拼道具设计板：不重跑 GPU，直接用 _parts 里的分格原图重出一张板。

为什么需要：
道具板的分格出图已经完成（hero / ortho / detail 三张单主题图落在 `assets/_parts/`），
但拼版那一步用的是旧代码——标题直接印 `entity_name`，而库里道具名是英文 slug
（bus_ticket / system_list），于是板上出现英文大标题，违反「版面文字必须是中文」。
拼版是纯 PIL 操作，改完代码重拼一次只需几秒，没必要把三格图再烧一遍 GPU。

用法（在 backend/ 下，Windows PowerShell）：
    .venv/Scripts/python.exe _rebuild_prop_boards.py 1 2 3 4 5
加 --dry 只打印将要渲染的中文标题，不写盘。
"""
import asyncio
import json
import random
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, ".")

from app.services.design_board import cn_gloss, cn_name, compose_prop_board  # noqa: E402

DB = Path("data/drama_studio.sqlite3")
PARTS = Path("data/projects/6/assets/_parts")
OUT = Path("data/projects/6/assets")
PID = 6


def latest_parts(eid: int) -> dict:
    """取该道具每个分格的最新原图（ComfyUI 会在文件名后面自动加 _0000N_ 计数）。"""
    got = {}
    for part in ("hero", "ortho", "detail"):
        hits = sorted(PARTS.glob(f"p{PID}_prop{eid}_board_{part}_*.png"),
                      key=lambda p: p.stat().st_mtime)
        if hits:
            got[part] = str(hits[-1])
    return got


def load_prop(con, eid: int):
    row = con.execute("select name, prompt_json, base_prompt from props where id=?", (eid,)).fetchone()
    if not row:
        return None
    slots = json.loads(row[1] or "{}")
    return row[0], slots, row[2] or ""


async def rebuild(eid: int, dry: bool = False) -> str:
    con = sqlite3.connect(DB)
    info = load_prop(con, eid)
    if not info:
        return f"prop#{eid} 不存在"
    name, slots, base_prompt = info
    got = latest_parts(eid)
    if "hero" not in got:
        return f"prop#{eid} 缺分格原图，跳过"

    from app.style_presets import is_flat_prop
    flat = is_flat_prop(str(slots.get("subject") or ""), str(slots.get("details") or ""), name)

    disp = await cn_gloss(slots)
    disp_name = await cn_name(name, f"{slots.get('subject') or ''}；{slots.get('purpose') or ''}")
    seed = random.randint(0, 2 ** 31 - 1)
    if dry:
        return f"prop#{eid} 标题将渲染为「{disp_name}」，flat={flat}，parts={list(got)}"

    board_path, main_plain = compose_prop_board(got, PID, eid, seed, disp_name, disp, OUT,
                                                flat=flat)
    # 登记新板（旧的板保留为历史版本，前端按 id desc 取最新）
    con.execute(
        "insert into asset_images (project_id, character_id, kind, file_path, prompt, meta_json, created_at)"
        " values (?,?,?,?,?,?, datetime('now','localtime'))",
        (PID, None, "prop", str(board_path), base_prompt,
         json.dumps({"design_sheet": True, "design_kind": "prop", "compose": "board",
                     "flat": flat, "parts": list(got), "seed": seed,
                     "entity_type": "prop", "entity_id": eid,
                     "recomposed": True}, ensure_ascii=False)))
    if main_plain is not None:
        con.execute(
            "insert into asset_images (project_id, character_id, kind, file_path, prompt, meta_json, created_at)"
            " values (?,?,?,?,?,?, datetime('now','localtime'))",
            (PID, None, "prop", str(main_plain), base_prompt,
             json.dumps({"plain_view": True, "prop_main": True, "flat": flat, "seed": seed,
                         "entity_type": "prop", "entity_id": eid, "from_board": True},
                        ensure_ascii=False)))
    con.commit()
    con.close()
    return f"prop#{eid} -> {board_path.name}「{disp_name}」"


async def main():
    args = [a for a in sys.argv[1:] if a]
    dry = "--dry" in args
    ids = [int(a) for a in args if a.isdigit()] or [1, 2, 3, 4, 5]
    for eid in ids:
        print(await rebuild(eid, dry=dry))


if __name__ == "__main__":
    asyncio.run(main())