# -*- coding: utf-8 -*-
"""#429t 自检：persona / usage 接进提示词（零成本，不提交任何 GPU 任务）。

判据：
  A 人设闭集映射：P48 林越的 persona → performance 段含 self-mocking / impatient
  B 体态词走另一层：端着架子/精瘦 → bearing 段，且**不**混进 performance
  C 表外中文一律丢弃：塞一句"宿命感"进去，只进 skipped，不进英文提示词
  D 现象类不进分镜：光影包裹主体 / 屏幕显示文字 → phenom，interaction 为空
  E 接触类才进分镜：紧握提柄 → `interaction: held firmly by its handle with both hands`
  F 空值零影响：persona="" / usage="" → 三段全返回空串
  G P47（已出成片）实测零影响：该项目的角色没有 persona、道具没有 usage
  H 只在本镜真出场的道具才挂：无 props_json 的镜头 → usage 段为空
  I 开关在白名单：accel.persona_usage 可读写（save() 不会静默丢）
  J 消费点已接线：rebuild-prompts 那条链里确实调用了 _ac.enabled()/performance:
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app import settings as S                                   # noqa: E402
from app.db import SessionLocal                                 # noqa: E402
from app.services import asset_consume as ac                   # noqa: E402

PASS = FAIL = 0


def ck(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}" + (f" — {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" — {extra}" if extra else ""))


def main() -> int:
    # A
    lin = "嘴硬嘲讽、爱自嘲、容易吃惊、急躁、内心戏多"
    perf = ac.performance_seg(lin)
    ck("A 人设进 performance",
       perf.startswith("performance:") and "self-mocking" in perf and "impatient" in perf,
       perf)

    # B
    pei = "端着架子、压场、一丝不苟、精瘦、沉稳"
    bear = ac.bearing_seg(pei)
    ck("B 体态词进 bearing 不进 performance",
       "stiff, formal bearing" in bear and "lean and wiry" in bear
       and "stiff, formal bearing" not in ac.performance_seg(pei),
       bear)

    # C
    c = ac.persona_clauses("宿命感、爱自嘲")
    ck("C 表外中文只进 skipped", c["skipped"] == ["宿命感"] and "宿命感" not in c["perf"],
       f"perf={c['perf']} skipped={c['skipped']}")

    # D
    d = ac.usage_clauses("光影包裹主体（2 镜）；屏幕显示文字")
    ck("D 现象类不进分镜", d["en"] == "" and len(d["phenom"]) == 2,
       f"phenom={d['phenom']}")

    # E
    e = ac.interaction_seg("紧握提柄（1 镜）")
    ck("E 接触类进 interaction",
       e == "interaction: held firmly by its handle with both hands", e)

    # F
    ck("F 空值零影响",
       ac.performance_seg("") == "" and ac.bearing_seg("") == ""
       and ac.interaction_seg("") == "", "三处都返回空串")

    # G/H 走真库
    with SessionLocal() as db:
        p48_perf = ac.personas_of(db, 48, ["林越"])
        p47_perf = ac.personas_of(db, 47, ["陈默"])
        p47_bear = ac.bearings_of(db, 47, ["陈默"])
        p47_use = ac.usages_of_shot(db, type("S", (), {
            "project_id": 47, "props_json": '["文件夹"]'})())
        from app.db import Shot
        s14 = db.get(Shot, 609)
        s14_use = ac.usages_of_shot(db, s14)
        no_prop = ac.usages_of_shot(db, type("S", (), {"project_id": 48, "props_json": "[]"})())
    ck("G P47 零影响", p47_perf == "" and p47_bear == "" and p47_use == "",
       "P47 persona/usage 全空")
    ck("H P48 s14 真挂上道具用途",
       s14_use.startswith("interaction:") and "handle" in s14_use, f"{s14_use[:60]}")
    ck("H2 无道具镜不挂", no_prop == "" and p48_perf.startswith("performance:"),
       "props_json=[] → 空")

    # I
    ck("I 开关在白名单",
       "persona_usage" in S._ALLOWED["accel"]
       and "persona_usage" in S.DEFAULTS["accel"], "accel.persona_usage")

    # J 源码级：消费点确实在 rebuild-prompts 链上
    src = Path(__file__).resolve().parents[1] / "app" / "services" / "script_service.py"
    txt = src.read_text(encoding="utf-8")
    ck("J 消费点已接线",
       "_ac.enabled()" in txt and "performance:" in txt and "_ac.usages_of_shot" in txt,
       "reassemble_episode_prompts 内")

    print(f"\n[#429t-consume] {PASS}/{PASS + FAIL} PASS")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
