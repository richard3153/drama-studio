"""#426 零 LLM 预演：节奏档 / 开场钩子 / 片尾钩子句，全纯函数，不碰 GPU、不写库。

用法：python backend\data\_p47_pace426.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.services import post_pipeline            # noqa: E402
from app.services import edit_edl                 # noqa: E402
from app.services import episode_cards            # noqa: E402


class FakeShot:
    def __init__(self, idx, size, chars=2, dlg="", act="", card="", dur=3):
        self.idx, self.shot_size, self.card_kind = idx, size, card
        self.characters_json = "[]" if chars == 0 else (
            '["林霄"]' if chars == 1 else '["林霄","长老甲"]')
        self.dialogue, self.subject_action, self.duration = dlg, act, dur


def probe_pace():
    shots = [
        {"idx": 0, "shot_size": "全景", "duration": 3, "card_kind": "open"},
        {"idx": 1, "shot_size": "全景", "duration": 3, "subject_action": "他撑住岩壁站起"},
        {"idx": 2, "shot_size": "中景", "duration": 3, "subject_action": "他向前一步"},
        {"idx": 3, "shot_size": "近景", "duration": 3, "dialogue": "林霄：这片海不认我。"},
        {"idx": 4, "shot_size": "特写", "duration": 3, "subject_action": "令牌落地"},
        {"idx": 5, "shot_size": "", "duration": 3, "card_kind": "end"},
    ]
    for pace in ("", "std", "slow"):
        info = post_pipeline.apply_pace(shots, pace=pace)
        print(f"[pace={pace or '默认'}] {info}")
        print("   时长:", [s["duration"] for s in shots])
        print("   备注:", [s.get("qc_note", "") for s in shots][1:5])
    print("[check] 卡片时长仍为 3/3:", shots[0]["duration"], shots[5]["duration"])
    print("[check] 卡片未被写 qc_note:", shots[0].get("qc_note"), shots[5].get("qc_note"))


def probe_pace_target():
    """慢节奏档 + 目标集长：18 镜 × 6s = 108s 的实测形态，看兜底能压到多少。"""
    shots = [{"idx": 0, "shot_size": "", "duration": 1, "card_kind": "open"}]
    for i in range(1, 19):
        row = {"idx": i, "scene_no": f"{(i - 1) // 5 + 1}-1", "shot_size": "中景",
               "duration": 3,
               "task": "action" if i % 2 else "insert",
               "subject_action": f"动作{i}"}
        if i % 3 == 0:
            row["dialogue"] = f"林霄：第六集第{i}句台词。"
            row["task"] = "action"
        shots.append(row)
    shots.append({"idx": 99, "shot_size": "", "duration": 3, "card_kind": "end"})
    for pace, tgt in (("slow", 0), ("slow", 60)):
        rows = [dict(s) for s in shots]
        info = post_pipeline.apply_pace(rows, pace=pace, target_sec=tgt)
        body = [s for s in rows if not s.get("card_kind")]
        print(f"[target={tgt}] 正片 {len(body)} 镜 / 合计 "
              f"{sum(s['duration'] for s in body)}s → {info}")
        print("   报告:", post_pipeline.report(info))


def probe_hook_first():
    clips = [{"id": "s0", "card": "open"}, {"id": "s1", "xfade": 0.3},
             {"id": "s2", "xfade": 0.0}, {"id": "s3", "card": "end"}]
    out = edit_edl.hook_first([dict(c) for c in clips])
    print("[hook_first]", [c["id"] for c in out], "首镜xfade=", out[0].get("xfade"))
    print("[hook_first 幂等]", [c["id"] for c in edit_edl.hook_first(out)])
    print("[hook_first 无卡]", [c["id"] for c in edit_edl.hook_first(
        [{"id": "s1"}, {"id": "s2"}])])


def probe_hook_line():
    for sh in (FakeShot(9, "特写", 1, dlg="林霄：你也想来试试？"),
               FakeShot(9, "特写", 1, act="他把令牌攥进掌心，血从指缝里渗出来，身后巨浪拍下"),
               FakeShot(9, "全景", 0, act="")):
        print("[hook_line]", repr(episode_cards._hook_line(sh)))


class FakeProj:
    name = "游戏CG-古装仙侠"


class FakeEp:
    idx = 3
    title = "断魂崖"


class FakeNext:
    title = "仙门血战"


def probe_plan_text():
    t = episode_cards.plan_text(FakeProj, FakeEp, is_last=False, total_eps=60,
                                next_episode=FakeNext,
                                hook_line="他把令牌攥进掌心……")
    print("[plan_text] open:", t["open"])
    print("[plan_text] tail:", t["end"])
    print("[OPEN_SEC/END_SEC]", episode_cards.OPEN_SEC, episode_cards.END_SEC)


if __name__ == "__main__":
    probe_pace()
    probe_pace_target()
    probe_hook_first()
    probe_hook_line()
    probe_plan_text()
