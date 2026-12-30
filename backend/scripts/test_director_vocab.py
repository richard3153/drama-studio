"""导演级分镜词表 + 自检的体检脚本（零显卡、零 LLM）。

    .venv\\Scripts\\python.exe scripts\\test_director_vocab.py

覆盖：字数换算表与图 03 表格逐格一致、台词/独白/旁白解析、四条红线、
笼统动作词命中、"场景同前"、sfx 折叠成一条、词表完整性、rules_block 关键句。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import director_vocab as DV     # noqa: E402

fails: list[str] = []


def check(name: str, ok: bool, detail="") -> None:
    print(("  OK   " if ok else "  FAIL ") + name + (f"  [{detail}]" if (not ok and detail) else ""))
    if not ok:
        fails.append(name)


print("① 字数红线与图 03 表格逐格一致")
check("2 秒：对话 6 / 独白 8", (DV.dialogue_cap(2), DV.monologue_cap(2)) == (6, 8),
      (DV.dialogue_cap(2), DV.monologue_cap(2)))
check("3 秒：对话 9 / 独白 12", (DV.dialogue_cap(3), DV.monologue_cap(3)) == (9, 12))
check("4 秒：对话 12 / 独白 16", (DV.dialogue_cap(4), DV.monologue_cap(4)) == (12, 16))
check("无台词镜上限 3 秒", DV.SILENT_SHOT_MAX_SEC == 3)

print("② 台词解析")
lines = DV.split_dialogue("沈砚（喘息）：师父，风浪太大。\n沈砚内心独白：我不能退。")
check("两行拆成两条", len(lines) == 2, len(lines))
check("第一行是对话、6 字", lines[0]["chars"] == 6 and not lines[0]["mono"], lines[0])
check("第二行是独白、4 字", lines[1]["chars"] == 4 and lines[1]["mono"], lines[1])
check("旁白按画外独白算", DV.split_dialogue("旁白：风起了")[0]["mono"] is True)
check("标点不计字", DV.count_chars("你，好！?") == 2)

print("③ 红线判定")
rows = [
    {"idx": 1, "duration": 2, "dialogue": "沈砚：走。", "sfx": "风声",
     "subject_action": "他握住剑柄，指节发白"},
    {"idx": 2, "duration": 3, "dialogue": "沈砚（怒）：你竟然背叛我，我恨你恨到骨子里！",
     "sfx": "风声", "subject_action": "他抬手抚额，喉结滚动"},
    {"idx": 3, "duration": 4, "dialogue": "", "sfx": "海浪拍击声",
     "subject_action": "水鬼向前扑来，指尖颤抖"},
    {"idx": 4, "duration": 3, "dialogue": "", "sfx": "风声",
     "subject_action": "他非常愤怒地走过来"},
    {"idx": 5, "duration": 3, "dialogue": "", "sfx": "", "subject_action": "",
     "composition": "场景同前"},
]
res = DV.audit_shots(rows)
errs = " | ".join(res["errors"])
wns = " | ".join(res["warns"])
check("合规镜不报错", "s1 " not in errs, errs)
check("超字数判 error", "s2 台词" in errs, errs)
check("无台词 4 秒判 error（12-30 用户拍板：按 3 秒压）", "s3 没有台词也没有独白" in errs, errs)
check("笼统动作判 warn", "s4 " in wns and "非常" in wns, wns)
check("空动作判 warn", "s5 没写 subject_action" in wns, wns)
check("场景同前判 warn", "场景同前" in wns or "同前" in wns, wns)
check("缺音效折叠成一条", sum(1 for w in res["warns"] if "没写 sfx" in w) == 1)
st = res["stats"]
check("统计口径", st["dialogue_over"] == 1 and st["silent_over"] == 1
      and st["vague_action"] == 1 and st["same_as_before"] == 1, st)

print("④ 词表完整性（图 03/04/05 原词）")
for name, seq, must in (
        ("景别", DV.SHOT_SIZES, "特写"),
        ("基础拍摄", DV.CAMERA_BASE, "手持抖动"),
        ("机位拍摄", DV.CAMERA_POS, "鱼眼"),
        ("叙事拍摄", DV.CAMERA_NARR, "正反打"),
        ("运镜", DV.MOVES, "希区柯克变焦"),
        ("转场", DV.TRANSITIONS, "匹配转场"),
        ("光影", DV.LIGHTS, "伦勃朗光"),
        ("常用动作", DV.ACTIONS, "指尖摩挲"),
        ("近身搏斗", DV.FIGHT, "锁技擒制"),
        ("兵器打斗", DV.WEAPON, "挽剑花"),
        ("异能法术", DV.ABILITY, "剑气冲击波"),
        ("动作特效", DV.VFX_ACTION, "残影拖尾"),
        ("抒情特效", DV.VFX_LYRIC, "水墨晕染"),
        ("环境音效", DV.SFX_ENV, "雷声轰鸣"),
        ("动作音效", DV.SFX_ACTION, "剑刃破风")):
    check(f"{name}含「{must}」且 ≥6 项", must in seq and len(seq) >= 6, len(seq))

print("⑤ 提示词块")
rb = DV.rules_block()
for phrase in ("3 字/秒", "无台词且无独白的镜头不超过 3 秒", "正反打",
               "第一人称", "sfx", "场景同前"):
    check(f"rules_block 含「{phrase}」", phrase in rb)
check("rules_block 长度克制（<1400 字）", len(rb) < 1400, len(rb))

print("\n结果：" + ("全部通过" if not fails else f"{len(fails)} 项失败 → {fails}"))
sys.exit(1 if fails else 0)
