"""从 ComfyUI 输出目录回填被删除的项目素材。

2026-12-06 14:51 前后，`data/projects/4` 与 `data/projects/5` 连同数据库记录一起被删除
（DELETE /projects/{pid} 会连目录一起删）。ComfyUI 每次生成都在 output/drama_studio 落盘，
所以图/视频都还在那儿 —— 按 `p{pid}_s{idx}_` / `p{pid}_c{n}_` 等前缀归位即可。

用法：
  python _restore_files.py           只统计
  python _restore_files.py apply     真正复制
"""
import re
import shutil
import sys
from pathlib import Path

OUT = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\output\drama_studio")
DATA = Path("data/projects")
PIDS = (4, 5)
SHOT_RE = re.compile(r"^p(\d+)_s\d")
ASSET_RE = re.compile(r"^p(\d+)_(?:c\d+|scene\d+|prop\d+|portrait\d+)")

apply = "apply" in sys.argv
plan = {}
for f in OUT.iterdir():
    if not f.is_file():
        continue
    m = SHOT_RE.match(f.name)
    if m:
        pid = int(m.group(1))
        if pid in PIDS:
            plan.setdefault((pid, "shots"), []).append(f)
        continue
    m = ASSET_RE.match(f.name)
    if m:
        pid = int(m.group(1))
        if pid in PIDS:
            plan.setdefault((pid, "assets"), []).append(f)

total = 0
for (pid, sub), files in sorted(plan.items()):
    size = sum(f.stat().st_size for f in files)
    dest = DATA / str(pid) / sub
    have = {p.name for p in dest.iterdir()} if dest.exists() else set()
    todo = [f for f in files if f.name not in have]
    print(f"project {pid}/{sub:6s} 输出 {len(files):3d} 个 ({size/1048576:.1f}MB)，"
          f"已存在 {len(have):3d}，待复制 {len(todo):3d}")
    total += len(todo)
    if apply:
        dest.mkdir(parents=True, exist_ok=True)
        for f in todo:
            shutil.copy2(f, dest / f.name)

print(f"\n{'已复制' if apply else '待复制'} {total} 个文件")
if not apply:
    print("加 apply 参数执行：python _restore_files.py apply")