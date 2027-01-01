# -*- coding: utf-8 -*-
"""#429j5 验收：运镜判据改分组口径（G1）+ 运镜检查前置到拆解（G2）。

改判据的原因（P47/P48 实测）：运镜库 35 种里「高级」7 种是特定特效镜、
「关系」14 种是大关系调度，正常叙事集本来就用不满。拿 3/35 = 9% 报"拆解在偷懒"
只会逼人往画面里凑运动（#172 治的就是这个病）。真问题是：
P47 三集与 P48 ep1 的运镜**全部落在「基础」组**，关系组一次没用过。

判据 A~F。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())
sys.path.insert(0, ROOT)

from app.services import camera_library as cam       # noqa: E402
from app.services import director_thinking as dt    # noqa: E402
from app.services import storyboard_skill as sb     # noqa: E402

fails, passes = [], []


def check(tag, ok, why):
    (passes if ok else fails).append(f"{tag} {why}")


def shot(i, mv, sc="1-1", ang="平视", size="近景", dlg="", mot="", card=""):
    return {"idx": i, "camera_move": mv, "scene_no": sc, "camera_angle": ang,
            "shot_size": size, "dialogue": dlg, "camera_motivation": mot,
            "card_kind": card, "duration": 4, "cut_reason": "她抬头，话到嘴边"}


# ---- A 只用基础组：应报"关系组缺失"，不再用 3/35 那套话术 ----
base_only = [shot(i, mv) for i, mv in enumerate(
    ["推", "固定", "拉", "推", "固定", "跟", "拉", "固定"], 1)]
rep = cam.audit(base_only)
_a = " ".join(rep["warnings"])
check("A1", "关系组" in _a, "只用基础组时报关系组缺失")
check("A2", "3/35" not in _a and "偷懒" not in _a, "不再用「3/35 种、拆解在偷懒」的旧话术")
check("A3", rep.get("group_cov", {}).get("基础") == 3 and "基础组" not in _a,
      f"基础组 3 种（推/拉/跟）已达标、不再被点名（实测 {rep.get('group_cov')}）")

# ---- B 用上关系组 + 氛围组：不该报这条 ----
rich = [
    shot(1, "推", ang="侧45", dlg="a：你来了"),
    shot(2, "越肩", ang="过肩", dlg="b：嗯"),
    shot(3, "对角站位", ang="斜角", dlg="a：坐吧"),
    shot(4, "摇", ang="平视", dlg="b：不用"),
    shot(5, "固定", ang="俯拍"),
    shot(6, "跟", ang="平视", dlg="a：随你"),
    shot(7, "拉", ang="平视"),
    shot(8, "双人环绕", ang="斜角", dlg="b：走了"),
]
rep2 = cam.audit(rich)
_b = " ".join(rep2["warnings"])
check("B", "关系组" not in _b, f"用上关系/氛围组后不再报（warnings={len(rep2['warnings'])} 条）")

# ---- C plan_lint 三条前置检查 ----
# C1 同场景连 3 刀固定且机位景别都不换
frozen = [shot(i, "固定", ang="平视", size="近景") for i in range(1, 7)]
l1 = dt.plan_lint(frozen)
check("C1", any("同一个画面" in w for w in l1.get("camera", [])),
      f"plan_lint 报「同一个画面」（{l1.get('camera')}）")
# C1b 机位在换 → 不报
varied = [shot(i, "固定", ang=a, size=s) for i, (a, s) in enumerate(
    [("过肩", "特写"), ("仰拍", "近景"), ("斜角", "近景"), ("平视", "中景"),
     ("俯拍", "近景"), ("侧45", "特写")], 1)]
l1b = dt.plan_lint(varied)
check("C1b", not any("同一个画面" in w for w in l1b.get("camera", [])),
      "机位/景别在换时不报（对话戏正常取舍）")
# C2 关系组缺失（对话戏要求 ≥2）
l2 = dt.plan_lint(base_only + [shot(i, "推", dlg="a：嗯") for i in range(9, 16)])
check("C2", any("关系组" in w for w in l2.get("camera", [])), "plan_lint 报关系组缺失")
# C3 动机同一句复用 ≥3
dup = [shot(i, "推", mot="the detail is the point of the shot") for i in range(1, 5)]
dup += [shot(i, "推", mot="她推门时镜头跟上去") for i in range(5, 7)]
l3 = dt.plan_lint(dup)
check("C3", any("运镜理由同一句" in w for w in l3.get("camera", [])), "plan_lint 报动机复用")
# C4 运镜检查不污染 ok（ok 只管切镜理由）
check("C4", dt.plan_lint(frozen).get("ok") is True,
      "运镜警告不改 ok（ok 只判「每刀有没有写切镜理由」）")

# ---- D 卡片镜不参与 plan_lint 的运镜统计 ----
with_cards = [shot(i, "固定", ang="平视", size="近景") for i in range(1, 4)]
with_cards.append(shot(99, "固定", card="end", ang="平视", size="全景"))
with_cards.append(shot(0, "固定", card="open", ang="平视", size="全景"))
l4 = dt.plan_lint(with_cards)
check("D", not any("同一个画面" in w for w in l4.get("camera", [])),
      "片头片尾卡片镜不计入「连着固定」")

# ---- E 红线块：字数合规 + 不再写不现实的 40% ----
_check_len = len(dt.CAMERA_VARIETY_BLOCK)
check("E1", _check_len <= 320, f"红线块 {_check_len} 字（本文件约束 ≤320）")
check("E2", "40%" not in dt.CAMERA_VARIETY_BLOCK, "去掉「固定全片不超过 40%」这条做不到的红线")
check("E3", "既不运动" in dt.CAMERA_VARIETY_BLOCK or "机位和景别也不换" in dt.CAMERA_VARIETY_BLOCK,
      "换成可执行口径：同场景不许连着 3 刀不动且机位景别也不换")

# ---- F storyboard_skill 透出 camera_warn 并打印 ----
r = sb.audit(rich, total_sec=32, name="t")
check("F1", "camera_warn" in r, "合并审计结果里带 camera_warn 键")
txt = sb.format_report(r, "t")
check("F2", r["ok"] in (True, False), "report 正常生成（不因运镜警告崩）")
check("F3", isinstance(txt, str) and ("运镜" in txt or "分镜审计" in txt), "报告文本可用")

print("=" * 70)
for p in passes:
    print("  PASS", p)
for f in fails:
    print("  FAIL", f)
print("=" * 70)
print(f"{len(passes)} passed, {len(fails)} failed ->",
      "ALL PASS" if not fails else "HAS FAILURES")
sys.exit(0 if not fails else 1)
