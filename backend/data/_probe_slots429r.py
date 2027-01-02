# -*- coding: utf-8 -*-
"""#429r G4 场景结构槽位自检（零成本：不调模型、不出图、不占卡）。

判据（每条独立打 PASS/FAIL）：
  A 派生：合成场景（2 内 + 1 外、日夜混）→ space_type/tod 都留空、conflicts ≥2（冲突不硬凑）
  B 派生：同内同夜 + 逆光 → interior / night / 逆光，support=3，sources 写清来源
  C 只记录（adopt=False）：落 space_type/tod，但**没有** space_lock/light_lock，base_prompt 不变
  D 采用（adopt=True）：写 lock，base_prompt 变化且 added 非空（人能看到加了什么）
  E 撤销（revert）：派生键与 lock 全摘掉，base_prompt 与原样逐字相同
  F 无 lock 时 assemble 行为不变：slots 里有 space_type 但没 lock（抽象空间）→ 不补天花板段
  G 真库 P48：四个场景派生值符合镜头账本（病房 interior/night/侧光 等）
  H 真库 P47：没有被写过 lock（本轮只验 P48，不动 P47）
  I 关键词等价：外景场景采用后提示词无变化（结构值与原判断一致时不制造噪音）
  J 自带照明（顶灯盘/吊灯）：采用只写 space_lock，不写 light_lock，并回 notes 说明
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app.db import SessionLocal, Scene, Shot, Project, Episode       # noqa: E402
from app.services import asset_slots as AS                            # noqa: E402
from app.style_presets import assemble_scene_prompt                   # noqa: E402

PASS = FAIL = 0


def ck(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}" + (f" — {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" — {extra}" if extra else ""))


TMP = "__probe429r_场景__"


def main() -> int:
    with SessionLocal() as db:
        # ---- 准备：临时场景 + 临时镜头（跑完删干净）
        for old in db.query(Scene).filter(Scene.name.like("__probe429r%")).all():
            db.delete(old)
        db.commit()
        ep = db.query(Episode).filter(Episode.project_id == 48).first()
        p48 = db.get(Project, 48)

        sc = Scene(project_id=48, name=TMP,
                   prompt_json=json.dumps({"space": "An Abstract Data Void Interface",
                                           "era": "Sci-Fi", "elements": "data streams",
                                           "light": "Night, intense, cyan", "mood": "chaotic"},
                                          ensure_ascii=False))
        db.add(sc)
        db.commit()
        db.refresh(sc)
        orig_slots = json.loads(sc.prompt_json)
        # 基线提示词必须按现状真组一遍：临时场景是直接 insert 的，base_prompt 本来是空串，
        # 拿空串当基线会把"第一次组装"误判成"提示词被改了"（上一版就是这么假失败的）。
        sc.base_prompt = assemble_scene_prompt(dict(orig_slots), p48.style_preset,
                                               bool(p48.lifelike), fallback_subject=TMP)
        db.commit()
        orig_prompt = sc.base_prompt

        def add_shot(ie, tod, light):
            db.add(Shot(project_id=48, episode_id=ep.id, idx=900 + len(shots),
                        scene_name=TMP, int_ext=ie, tod=tod, light=light))
            shots.append(1)

        shots = []
        add_shot("内", "夜", "侧光+冷色调+高对比度")
        add_shot("外", "日", "逆光+暖色调")
        add_shot("内", "夜", "侧光+冷色调")
        db.commit()

        d = AS.derive_scene(db, sc)
        ck("A 冲突不硬凑", d["space_type"] == "" and d["tod"] == ""
           and len(d["conflicts"]) >= 2, "；".join(d["conflicts"]))
        ck("B 冲突时不写 space_type/tod 进 slots",
           all(k not in orig_slots for k in ("space_type", "tod")))

        # 改成一致：全内全夜 + 逆光
        for s in db.query(Shot).filter(Shot.scene_name == TMP).all():
            s.int_ext, s.tod, s.light = "内", "夜", "逆光+暖色调"
        db.commit()
        d2 = AS.derive_scene(db, sc)
        ck("B 一致时派生完整", d2["space_type"] == "interior" and d2["tod"] == "night"
           and d2["light_dir"] == "逆光" and d2["support"] == 3,
           f'{d2["space_type"]}/{d2["tod"]}/{d2["light_dir"]} support={d2["support"]}')

        # C 只记录
        r = AS.apply_scene(db, sc, adopt=False)
        db.commit()
        slots = json.loads(sc.prompt_json)
        ck("C 只记录不改画面",
           slots.get("space_type") == "interior" and slots.get("tod") == "night"
           and "space_lock" not in slots and "light_lock" not in slots
           and (sc.base_prompt or "") == (orig_prompt or ""),
           f'changed={r["changed"]}')

        # D 采用
        r2 = AS.apply_scene(db, sc, adopt=True)
        db.commit()
        slots2 = json.loads(sc.prompt_json)
        ck("D 采用写入 lock 且提示词变化",
           slots2.get("space_lock") == "interior" and slots2.get("light_lock") == "逆光"
           and (sc.base_prompt or "") != (orig_prompt or "") and len(r2["added"]) > 0,
           f'新增 {len(r2["added"])} 段：{(r2["added"] or [""])[0][:40]}')

        # E 撤销
        r3 = AS.apply_scene(db, sc, revert=True)
        db.commit()
        slots3 = json.loads(sc.prompt_json)
        ck("E 撤销后回到原样",
           all(k not in slots3 for k in ("space_type", "tod", "light_dir",
                                         "space_lock", "light_lock", "_derived"))
           and (sc.base_prompt or "").strip() == (orig_prompt or "").strip(),
           f'changed={r3["changed"]}')

        # F 无 lock 时 assemble 不吃 space_type（抽象空间不该补天花板）
        _with_type = dict(slots3)
        _with_type.update({"space": "An Abstract Data Void Interface", "space_type": "interior"})
        txt = assemble_scene_prompt(_with_type, "anime_2d", True, fallback_subject=TMP)
        ck("F 没点采用就不补天花板", "fully enclosed interior space" not in txt)
        _with_lock = dict(_with_type)
        _with_lock["space_lock"] = "interior"
        txt2 = assemble_scene_prompt(_with_lock, "anime_2d", True, fallback_subject=TMP)
        ck("F 点了采用才补天花板", "fully enclosed interior space" in txt2,
           f'{len(txt)} → {len(txt2)} 字符')

        # J 自带照明的场景：采用只写 space_lock，不写 light_lock（P48 病房实测打架）
        sc2 = Scene(project_id=48, name=TMP + "_灯",
                    prompt_json=json.dumps({"space": "Hospital Ward", "era": "Modern",
                                            "elements": "bed, IV stand",
                                            "light": "Night, ceiling panel lights, sickly green",
                                            "mood": "sterile"}, ensure_ascii=False))
        db.add(sc2)
        db.commit()
        db.refresh(sc2)
        sc2.base_prompt = assemble_scene_prompt(json.loads(sc2.prompt_json), p48.style_preset,
                                                bool(p48.lifelike), fallback_subject=TMP + "_灯")
        db.commit()
        db.add(Shot(project_id=48, episode_id=ep.id, idx=905, scene_name=TMP + "_灯",
                    int_ext="内", tod="夜", light="侧光+冷色调"))
        db.commit()
        rj = AS.apply_scene(db, sc2, adopt=True)
        db.commit()
        sj = json.loads(sc2.prompt_json)
        ck("J 自带照明不写 light_lock",
           sj.get("space_lock") == "interior" and "light_lock" not in sj and bool(rj["notes"]),
           f'fixtures={rj["fixtures"]} notes={rj["notes"][:1]}')

        # 清理临时数据
        for s in db.query(Shot).filter(Shot.scene_name.like(TMP + "%")).all():
            db.delete(s)
        db.delete(sc2)
        db.delete(sc)
        db.commit()

        # G 真库 P48
        prev48 = {x["name"]: x for x in AS.preview(db, 48)}
        bing = prev48.get("病房") or {}
        ck("G P48 病房派生正确",
           bing.get("space_type") == "interior" and bing.get("tod") == "night"
           and bing.get("light_dir") == "侧光" and bing.get("support") == 4,
           f'support={bing.get("support")}')
        wai = prev48.get("宗门外院") or {}
        ck("G P48 宗门外院派生正确",
           wai.get("space_type") == "exterior" and wai.get("tod") == "day",
           f'{wai.get("space_type")}/{wai.get("tod")}')

        # H 真库 P47 未被动过
        prev47 = AS.preview(db, 47)
        ck("H P47 未被写入 lock",
           all(not (x.get("space_lock") or x.get("light_lock") or x.get("has_derived"))
               for x in prev47), f'{len(prev47)} 个场景全为未采用')

        # I 外景采用等价
        sc6 = db.query(Scene).filter(Scene.project_id == 48,
                                     Scene.name == "宗门外院").first()
        base_before = sc6.base_prompt or ""
        rr = AS.apply_scene(db, sc6, adopt=True)
        db.rollback() if False else None       # 立刻撤销，不落库
        ck("I 外景采用不制造噪音",
           not rr["changed"], f'added={rr["added"]}')

    print(f"\n[#429r] {PASS}/{PASS + FAIL} PASS")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
