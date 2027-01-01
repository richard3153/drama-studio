# -*- coding: utf-8 -*-
"""#429j 链路透传 / 前端一致性验收探针（静态断言，零 LLM 零出图）。

#429j 前两版探针只验了「渲染函数能不能拼出两段运镜」，没验「字段在整条链路上
会不会中途被丢掉」。这一版补的就是这一段：
  G. 后端六处链路透传（拆解构造 / 落库 / 重建 / API 入参 / API 返回 / 审计键）
  H. 前端运镜表与后端一致（35 项）+ 下拉不会把未知值显示成「固定」
  I. 归一化守卫（副运镜与主运镜重复/为固定/认不出 → 清空）

判据先定，再看数。任何一条不过就 FAIL。
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # backend/
APP = os.path.join(ROOT, "app")
FE = os.path.join(os.path.dirname(ROOT), "frontend", "src", "App.jsx")


def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()


def section(src, start_marker, length=1400):
    i = src.find(start_marker)
    return "" if i < 0 else src[i:i + length]


fails, passes = [], []


def check(tag, ok, why):
    (passes if ok else fails).append(f"{tag} {why}")


ss = read(os.path.join(APP, "services", "script_service.py"))
api = read(os.path.join(APP, "api.py"))
db = read(os.path.join(APP, "db.py"))
cam = read(os.path.join(APP, "services", "camera_library.py"))
fe = read(FE)

# ---- G 后端链路六处透传 ----
# G1 拆解主链：LLM 原始 shot → all_shots 归一构造处
g1 = section(ss, '"camera_move": move,', 400)
check("G1", '"camera_move2"' in g1, "拆解主链 all_shots 透传 camera_move2（否则归一/去重/落库全拿不到）")

# G2 落库
g2 = section(ss, "row = Shot(", 1200)
check("G2", "camera_move2=sh.get" in g2, "persist_shots 落库写 camera_move2")

# G3 重建链（DB 行 → dict）
g3 = section(ss, '"camera_move": (getattr(r, "camera_move"', 300)
check("G3", '"camera_move2"' in g3, "rebuild 从 DB 读出的 dict 带 camera_move2（否则重建丢第二段）")

# G4 API 入参：前端改运镜能存住
g4 = section(api, "class ShotUpdate(BaseModel):", 900)
check("G4", "camera_move2" in g4, "ShotUpdate 收 camera_move2（pydantic 默认丢未知字段→不存库）")

# G5 API 返回：刷新后下拉能显示
g5 = section(api, '"shot_size": s.shot_size', 300)
check("G5", '"camera_move2"' in g5, "_shot_dict 返回 camera_move2（否则前端刷新后第二段消失）")

# G6 审计键
g6 = section(ss, '_audit_res["camera"] = {k:', 300)
check("G6", '"still_run"' in g6 and '"coverage"' in g6, "审计结果透出 still_run / coverage")

# G7 DB 模型 + 迁移
check("G7", "camera_move2" in section(db, "class Shot(Base)", 4000) and
      '("camera_move2", "VARCHAR' in db, "db.py 有字段且 _migrate 有加列语句")

# ---- H 前端一致性 ----
m = re.search(r"const CAMERA_MOVES = \[(.*?)\]", fe, re.S)
n_fe = len(re.findall(r"'[^']+'", m.group(1))) if m else 0
h1 = n_fe >= 30
check("H1", h1, f"前端 CAMERA_MOVES {n_fe} 项（旧版 10 项 → 库里「越肩」这类值显示成第一项）")
check("H2", "越肩" in (m.group(1) if m else ""), "前端表含「越肩」等 #418 新增值")
# 未知值动态补足：CAMERA_MOVES.includes(...) ? ... : [值, ...表]
h3 = "CAMERA_MOVES.includes(s.camera_move)" in fe
check("H3", h3, "下拉对表外旧值做动态补足（横摇/竖摇/升降/手持 仍在老项目里）")
check("H4", "camera_move2" in fe and "onChange(s.id, { camera_move2" in fe, "前端有第二运镜下拉且可保存")

# 后端表 vs 前端表：MOVES 元素的运镜名是 "v"（"zh" 是描述，别拿错）
_mv_block = section(cam, "MOVES: list[dict] = [", 20000)
_mv_block = _mv_block.split("\n]")[0] if "\n]" in _mv_block else _mv_block
back_v = [v for v in re.findall(r'"v":\s*"([^"]+)"', _mv_block)]
fe_set = set(re.findall(r"'([^']+)'", m.group(1))) if m else set()
missing = [v for v in back_v if v not in fe_set]
check("H5", len(back_v) >= 30 and not missing,
      f"后端 MOVES {len(back_v)} 值 / 前端 {len(fe_set)} 值，前端缺失 {len(missing)} 项 {missing[:6]}")

# ---- I 归一化守卫 ----
i1 = section(ss, "def _normalize_camera_values", 1600)
check("I1", "camera_move2" in i1, "归一化处理副运镜（认不出/固定/重复→清空）")
i2 = section(ss, "def _enforce_motivated_camera", 1800)
check("I2", i2.count("camera_move2") >= 2, "主运镜被降级成固定时清空副运镜（否则「不动又摇一下」）")
i3 = section(ss, "def _diversify_cameras", 1200)
check("I3", "camera_move2" in i3, "去重时把「固定+副运镜」提升为主运镜，避免两个运动来源打架")

print("=" * 68)
for p in passes:
    print("  PASS", p)
for f in fails:
    print("  FAIL", f)
print("=" * 68)
print(f"{len(passes)} passed, {len(fails)} failed ->", "ALL PASS" if not fails else "HAS FAILURES")
sys.exit(0 if not fails else 1)
