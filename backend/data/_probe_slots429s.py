# -*- coding: utf-8 -*-
"""#429s 道具用途 / 角色人设建议器自检（零成本：不调模型、不出图、不占卡）。

判据：
  A 有镜头的道具：水桶的建议取自 #14 动作原句，含"握"
  B 现象类 vs 接触类：灵枢AI 的第一条是接触动作（手指点按/滑动），不是"光影包裹"
  C 无镜头的道具：手机退到 purpose，且说明"无镜头支撑"
  D 角色人设：林越 命中"自嘲/嘴硬"这类台词表演提示，n_lines>0
  E 没有台词的角色：年轻弟子 只剩描述类线索，且 why 说明"没有台词语料"
  F 写回 usage：prompt_json 里有值、base_prompt 逐字不变（不污染外观提示词）
  G 清空：键从 prompt_json 里消失，其他槽位不受影响
  H 写回 persona：same，且 character 的其他槽位数量不变
  I 非法 key 抛 ValueError（不能拿它写别的字段）
  J P47 没被这轮写过 usage/persona
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app.db import SessionLocal, Character, Prop, Project        # noqa: E402
from app.services import asset_suggest as AS                     # noqa: E402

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
    with SessionLocal() as db:
        # ---- 真库只读检查（P48）
        prev = AS.preview(db, 48)
        props = {x["name"]: x for x in prev["props"]}
        chars = {x["name"]: x for x in prev["characters"]}

        bucket = props.get("水桶") or {}
        ck("A 水桶 usage 来自动作原句", "握" in (bucket.get("suggest", {}).get("text") or ""),
           bucket.get("suggest", {}).get("text"))

        ling = props.get("灵枢AI") or {}
        first = (ling.get("suggest", {}).get("text") or "").split("；")[0]
        ck("B 灵枢AI 首条是接触动作", ("手指" in first or "点按" in first or "滑动" in first), first)

        phone = props.get("手机") or {}
        ph = phone.get("suggest", {})
        ck("C 无镜头道具退到 purpose 且标注无支撑",
           bool(ph.get("text")) and "无镜头支撑" in (ph.get("why") or ""),
           (ph.get("text") or "")[:36])

        lin = chars.get("林越") or {}
        lp = lin.get("suggest", {})
        ck("D 林越人设命中台词表演提示",
           lp.get("n_lines", 0) > 0 and ("自嘲" in (lp.get("text") or "") or "嘴硬" in (lp.get("text") or "")),
           f'{lp.get("text")} | 台词 {lp.get("n_lines")}')

        you = chars.get("年轻弟子") or {}
        yp = you.get("suggest", {})
        ck("E 无台词角色只剩描述线索且说明原因",
           yp.get("n_lines", -1) == 0 and bool(yp.get("text")) and "台词" in (yp.get("why") or ""),
           f'{yp.get("text")} | {yp.get("why")[:30]}')

        # ---- 临时对象：写回 / 清空（跑完删）
        tmp = Prop(project_id=48, name="__probe429s_道具__", description="probe",
                   prompt_json=json.dumps({"category": "core", "subject": "a probe object",
                                           "purpose": "to probe write-back"}, ensure_ascii=False))
        tmp.base_prompt = "a probe object, flat lighting"
        db.add(tmp)
        db.commit()
        db.refresh(tmp)
        base_before = tmp.base_prompt

        r = AS.apply(db, tmp, "usage", "", use_suggest=False)
        r2 = AS.apply(db, tmp, "usage", "双手握持（1 镜）")
        db.commit()
        slots = json.loads(tmp.prompt_json)
        ck("F 写回 usage 且不动 base_prompt",
           slots.get("usage") == "双手握持（1 镜）" and r2["changed"]
           and (tmp.base_prompt or "") == (base_before or ""),
           f'usage={slots.get("usage")}')

        r3 = AS.apply(db, tmp, "usage", "")
        db.commit()
        slots2 = json.loads(tmp.prompt_json)
        ck("G 清空 usage 且保留其他槽位",
           "usage" not in slots2 and slots2.get("subject") == "a probe object",
           f'剩余键 {sorted(slots2.keys())}')

        tmpc = Character(project_id=48, name="__probe429s_角色__", description="female, 30s, cold look",
                         prompt_json=json.dumps({"identity": "probe", "expression": "cold"}, ensure_ascii=False))
        tmpc.base_prompt = "a probe character"
        db.add(tmpc)
        db.commit()
        db.refresh(tmpc)
        n_key = len(json.loads(tmpc.prompt_json))
        AS.apply(db, tmpc, "persona", "冷淡、克制")
        db.commit()
        cs = json.loads(tmpc.prompt_json)
        ck("H 写回 persona 且槽位数量只 +1",
           cs.get("persona") == "冷淡、克制" and len(cs) == n_key + 1
           and (tmpc.base_prompt or "") == "a probe character",
           f'{sorted(cs.keys())}')

        bad = False
        try:
            AS.apply(db, tmpc, "nickname", "x")
        except ValueError:
            bad = True
        ck("I 非法 key 被拒", bad)

        db.delete(tmp)
        db.delete(tmpc)
        db.commit()

        # ---- P47 未被写过
        p47 = AS.preview(db, 47)
        ck("J P47 没有 usage/persona",
           all(not x["current"] for x in p47["props"] + p47["characters"]),
           f'{len(p47["props"])} 道具 + {len(p47["characters"])} 角色')

    print(f"\n[#429s] {PASS}/{PASS + FAIL} PASS")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
