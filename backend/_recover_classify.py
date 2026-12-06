"""按列名规则把 freelist 里捞回的行归类，输出可直接核对/导入的数据。

_scan 阶段（见 _recover_db.py）已能 100% 解析所有 cell（1136 行，0 失败）；
这里按"列数 + 列语义"消歧：列数唯一的表直接认，列数撞车的用字段指纹区分
（asset_images 有 .png 路径、scenes 有 anchor_path、episodes 有 script_text…）。
"""
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, ".")
from _recover_db import PAGE, SRC, iter_cells, schema_cols  # noqa: E402


def col(cols, name):
    try:
        return cols.index(name)
    except ValueError:
        return None


def get(vals, cols, name):
    i = col(cols, name)
    return vals[i] if i is not None and i < len(vals) else None


def is_text(v):
    return isinstance(v, str)


def classify(vals, cols_map):
    """返回表名或 None。cols_map: {表名: [列名]}"""
    n = len(vals)

    def s(name, table):
        v = get(vals, cols_map[table], name)
        return v if isinstance(v, str) else ""

    # 列数唯一的表
    if n == 55:
        return "shots"
    if n == 15:
        return "projects"
    if n == 14:
        return "tasks"
    if n == 13:
        return "character_appearances"
    if n == 11:
        return "characters"
    if n == 7:
        return "props"
    if n == 2:
        return "counters"
    # 8 列：asset_images / episodes / scenes
    if n == 8:
        fp = s("file_path", "asset_images")
        if "/shots/" in fp or fp.endswith((".png", ".jpg", ".webp", ".glb")):
            return "asset_images"
        if s("anchor_path", "scenes"):
            return "scenes"
        if s("script_text", "episodes") or s("title", "episodes") or s("outline", "episodes"):
            return "episodes"
        if s("name", "scenes") and s("base_prompt", "scenes"):
            return "scenes"
        return None
    # 9 列：prompt_templates / stash_candidates
    if n == 9:
        if s("entity_type", "stash_candidates") or s("slots_json", "stash_candidates"):
            return "stash_candidates"
        if s("stage", "prompt_templates") and s("content", "prompt_templates"):
            return "prompt_templates"
        return None
    return None


def main():
    buf = SRC.read_bytes()
    npages = len(buf) // PAGE
    cols = schema_cols()
    best = {}          # (table, rowid) -> vals
    for page, rowid, vals, ok in iter_cells(buf, npages):
        if not ok:
            continue
        t = classify(vals, cols)
        if not t:
            continue
        key = (t, rowid)
        # 同一 rowid 可能在旧页/新页各有一份，保留页号更大（更新）的那份
        if key not in best or page > best[key][0]:
            best[key] = (page, vals)

    out = {}
    for (t, rowid), (page, vals) in sorted(best.items()):
        out.setdefault(t, []).append({"rowid": rowid, "page": page, "vals": vals})

    for t, rows in out.items():
        print(f"{t:24s} {len(rows):4d} 行")
    Path("data/_recovered.json").write_text(
        json.dumps(out, ensure_ascii=False, default=str), encoding="utf-8")
    print("→ data/_recovered.json")

    sh = out.get("shots", [])
    if sh:
        c = cols["shots"]
        print("\n=== shots 概览 ===")
        for r in sorted(sh, key=lambda x: (str(get(x["vals"], c, "project_id")),
                                           get(x["vals"], c, "idx") or 0)):
            v = r["vals"]
            print(f"rowid={r['rowid']:3d} page={r['page']:3d} "
                  f"p={get(v, c, 'project_id')} idx={get(v, c, 'idx')} "
                  f"ep={get(v, c, 'episode_id')} size={get(v, c, 'shot_size')} "
                  f"first={str(get(v, c, 'first_frame_path'))[:34]} "
                  f"end={str(get(v, c, 'end_frame_path'))[:26]} "
                  f"vid={str(get(v, c, 'video_path'))[:26]}")


if __name__ == "__main__":
    main()