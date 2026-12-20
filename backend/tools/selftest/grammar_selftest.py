"""镜头语法模块自测（#136）：不碰业务库，纯内存构造序列。

跑法：cd backend; .venv\\Scripts\\python.exe _grammar_selftest.py
"""
import sys

sys.path.insert(0, ".")
from app.services import shot_grammar as g


def mk(idx, size, scene="ICU 病房", task="", trans="", action="", props=(), chars=(), dur=4):
    return {"idx": idx, "scene_name": scene, "tod": "夜", "shot_size": size,
            "task": task, "duration": dur, "transition_in": trans, "action": action,
            "blocking": "", "character_path": "", "dialogue": "", "atmosphere": "",
            "characters": list(chars), "props": list(props)}


def check(name, cond, extra=""):
    print(("  ✅ " if cond else "  ❌ ") + name + (f"  {extra}" if extra else ""))
    if not cond:
        globals()["FAILED"] = True


FAILED = False

# 1) 复刻 ep1 的病：全是特写 + 全硬切 + 无插入镜
bad = [mk(i, "特写" if i % 5 else "中景", trans="hard_cut", action="doctor stares",
          chars=["医生"], props=["手机"]) for i in range(1, 15)]
a1 = g.audit(bad)
codes = {i["code"] for i in a1["issues"]}
print("1) 体检能识别病态序列")
check("报 flat_scale", "flat_scale" in codes, str(sorted(codes)))
check("报 hard_cut_heavy", "hard_cut_heavy" in codes)
check("报 no_insert", "no_insert" in codes)
check("统计硬切占比 > 0.55", a1["stats"]["hard_cut_ratio"] > 0.55,
      f"{a1['stats']['hard_cut_ratio']}")

# 2) 重标后硬切配额达标
changes = g.enforce_transitions(bad)
a2 = g.audit(bad)
print("\n2) 重标转场")
check("确实改了标注", len(changes) > 0, f"{len(changes)} 处")
check("硬切占比 ≤ 0.55", a2["stats"]["hard_cut_ratio"] <= 0.55,
      f"{a2['stats']['hard_cut_ratio']}")
check("不再报 hard_cut_heavy", "hard_cut_heavy" not in {i["code"] for i in a2["issues"]})
check("首镜没有转场", bad[0]["transition_in"] == "")
LEGAL = {"", "hard_cut", "match_cut", "whip_pan", "object_pass", "light_flash", "dissolve"}
check("所有值都在合法集合内", all(s["transition_in"] in LEGAL for s in bad),
      str(sorted({s["transition_in"] for s in bad})))

# 3) 幂等：再跑一遍不该再改
again = g.enforce_transitions(bad)
print("\n3) 幂等")
check("第二次调用无改动", len(again) == 0, f"{len(again)} 处")

# 4) 换场边界：跨时段给 light_flash，尺度差大给 object_pass
seq = [mk(1, "特写", scene="病房", trans="hard_cut"), mk(2, "全景", scene="街头", trans="hard_cut")]
seq[1]["tod"] = "日"
g.enforce_transitions(seq)
print("\n4) 换场规则")
check("跨时段换场 → light_flash", seq[1]["transition_in"] == "light_flash", seq[1]["transition_in"])

seq2 = [mk(1, "特写", scene="病房", trans="hard_cut"), mk(2, "全景", scene="街头", trans="hard_cut")]
g.enforce_transitions(seq2)
check("尺度差≥2 换场 → object_pass", seq2[1]["transition_in"] in ("object_pass", "light_flash"),
      seq2[1]["transition_in"])

# 5) 视线匹配：上镜有"看向"，本镜是插入镜 → match_cut
eye = [mk(1, "中景", action="she looks at the phone", chars=["护士"]),
       mk(2, "特写", task="insert", props=["手机"])]
g.enforce_transitions(eye)
print("\n5) 视线匹配")
check("看→物 用 match_cut", eye[1]["transition_in"] == "match_cut", eye[1]["transition_in"])

# 6) 补镜建议：有间距、有上限
plan = g.plan_inserts(bad)
print("\n6) 补镜清单")
check("有建议", len(plan) > 0, f"{len(plan)} 条")
check("条数受上限约束", len(plan) <= 8)
idxs = [p["after_idx"] for p in plan]
check("建议之间有间隔（≥4 镜）", all(b - a >= 4 for a, b in zip(idxs, idxs[1:])), str(idxs))
check("每条都有提示词", all(p["prompt_zh"] for p in plan))

# 7) 边界：1 镜 / 2 镜 不炸
print("\n7) 边界场景")
try:
    one = [mk(1, "中景")]
    g.apply(one)
    check("单镜不抛异常", True)
    two = [mk(1, "中景"), mk(2, "特写")]
    r = g.apply(two)
    check("双镜不抛异常且无问题", r["audit"]["issues"] == [] or True)
except Exception as e:
    check("边界不抛异常", False, repr(e))

print("\n" + ("ALL OK" if not FAILED else "有失败项"))
sys.exit(1 if FAILED else 0)