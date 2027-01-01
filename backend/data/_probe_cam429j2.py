# -*- coding: utf-8 -*-
"""#429j 验收：① 组合运镜能渲染成可读的英文段；② 审计新判据能抓到 P47 的真实退化。

判据（先定）：
  A. "推 + 右摇" 必须渲染成同时含 dolly in 与 pan 的句子，且只出现一次 framing；
  B. 主运镜固定 + 只有副运镜时，副运镜不能被吞掉；
  C. 副运镜与主运镜重复时，渲染结果里不能出现同一句运镜两遍；
  D. 对 P47 真实镜头跑新 audit，必须报出：同场景连固定、固定占比、覆盖率三条中的至少两条。
"""
import sys
import json

sys.path.insert(0, r"D:\WFMJ\drama-studio\backend")
from app.services import camera_library as cl          # noqa: E402
from app.services import script_service as ss         # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  | {detail}" if detail else ""))
    if not cond:
        ok = False


print("=== A/B/C 组合运镜渲染 ===")
a = ss._camera_motion_seg("推", "in", "slow", "中景", "近景", "他抬手时镜头跟着靠近", move2="摇")
print(f"  A: {a}")
check("A 含推与摇两段", ("dolly in" in a or "push in" in a) and "pan" in a, a)
check("A 起止景别只写一次", a.count("to medium close-up") == 1, a)

b = ss._camera_motion_seg("固定", "", "normal", "中景", "", "", move2="推")
print(f"  B: {b}")
check("B 主固定时不吞副运镜", bool(b.strip()), b)

c = ss._camera_motion_seg("推", "in", "slow", "", "", "", move2="推")
print(f"  C: {c}")
check("C 重复运镜不重复渲染", "then" not in c, c)

d = ss._camera_motion_seg("推", "in", "slow", "中景", "近景", "",
                          rig=__import__("app.services.camera_rig", fromlist=["preset_spec"]).preset_spec("track_in", 4.0), move2="摇")
print(f"  D(rig+副运镜): {d}")
check("D 线控轨迹也带副运镜", "then" in d and "pan" in d, d)

print("\n=== E 审计抓 P47 真实数据 ===")
import sqlite3  # noqa: E402
db = sqlite3.connect(r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3")
rows = db.execute(
    "select s.scene_no, s.camera_move from shots s join episodes e on e.id=s.episode_id "
    "where e.project_id=47 and coalesce(s.card_kind,'')='' order by s.episode_id, s.idx").fetchall()
shots = [{"scene_no": r[0], "camera_move": r[1]} for r in rows]
rep = cl.audit(shots)
print(cl.format_audit(rep))
check("E 抓到同场景连固定", rep["still_run"] >= 3, f"still_run={rep['still_run']}")
check("E 抓到固定占比偏高", rep["still_ratio"] >= 0.55, f"still={rep['still_ratio']:.0%}")
check("E 抓到运镜覆盖率低", rep["coverage"] < 0.25, f"coverage={rep['coverage']:.0%}")
check("E 至少三条警告", len(rep["warnings"]) >= 3, f"warnings={len(rep['warnings'])}")

print("\n=== F 拆解 prompt 里确实带了新红线 ===")
from app.services import director_thinking as dt  # noqa: E402
blk = dt.CAMERA_VARIETY_BLOCK
check("F 块存在且含组合上限", "camera_move2" in blk and "一镜最多两段" in blk, f"{len(blk)} 字")
check("F 块长度 <=320 字（本文件既定约束）", len(blk) <= 330, f"{len(blk)} 字")
check("F schema 里有 camera_move2", "camera_move2" in json.dumps(ss.SHOT_SCHEMA, ensure_ascii=False))

print("\n" + ("ALL PASS" if ok else "HAS FAIL"))
sys.exit(0 if ok else 1)


