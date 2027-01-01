# -*- coding: utf-8 -*-
"""#429j2 验收：动机原文不再被英文化覆盖 + 运镜审计口径修正。

背景（P48 ep1 实拆 26 镜取证）：
  · 11 个有动机的镜，库里全是英文，且只有 4 句不同的话、一句重复 6 次；
  · 根因不是模型套模板，是 director_pass._fix_camera_arc 把中文由头按 5 个正则桶
    换成固定英文句并落库；
  · 顺带发现审计把片头/片尾卡片镜算进运镜分布（2/26 = 8% 虚高），
    以及"连着几刀固定"里机位其实在换（P48 连 4 刀固定 = 过肩/仰拍/侧45/平视）。

判据 A~F。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.services import director_pass as dp          # noqa: E402
from app.services import camera_library as cam       # noqa: E402

fails, passes = [], []


def check(tag, ok, why):
    (passes if ok else fails).append(f"{tag} {why}")


# ---- A 中文动机不被改写 ----
shots_cn = [
    {"idx": 2, "camera_move": "推", "camera_motivation": "信封被抽出的瞬间推近看清落款",
     "shot_size": "近景", "framing_start": "近景"},
    {"idx": 5, "camera_move": "拉", "camera_motivation": "收尾把人物留在环境里",
     "shot_size": "中景", "framing_start": "中景", "framing_end": "全景"},
]
_st1 = {'arc_fixed': 0, 'motive_fixed': 0}
dp._fix_camera_arc(shots_cn, _st1)
a_ok = shots_cn[0]["camera_motivation"] == "信封被抽出的瞬间推近看清落款"
check("A", a_ok, f"中文动机原样保留（实测得 {shots_cn[0]['camera_motivation']!r}）")

# ---- B 空动机 + 会动的镜头 → 仍补英文由头（不能因为 A 的改动把兜底弄丢） ----
shots_empty = [{"idx": 3, "camera_move": "推", "camera_motivation": "",
                "shot_size": "近景", "framing_start": "近景"}]
_st2 = {'arc_fixed': 0, 'motive_fixed': 0}
dp._fix_camera_arc(shots_empty, _st2)
b_ok = bool(shots_empty[0]["camera_motivation"].strip())
check("B", b_ok, f"空动机时仍补由头（得 {shots_empty[0]['camera_motivation'][:36]!r}…）")

# ---- C 审计排除卡片镜 ----
body = [{"scene_no": 1, "shot_size": "近景", "camera_angle": "平视", "camera_move": "推"}
        for _ in range(8)]
cards = [{"scene_no": 0, "card_kind": "open", "shot_size": "全景", "camera_move": "固定"},
         {"scene_no": 99, "card_kind": "end", "shot_size": "全景", "camera_move": "固定"}]
rep = cam.audit(body + cards)
check("C", rep.get("skipped_cards") == 2 and rep.get("shots") == 8,
      f"卡片镜不参与运镜分布（skipped={rep.get('skipped_cards')} shots={rep.get('shots')}）")

# ---- D 连固定但机位在变 → 不判"画面不动" ----
move_shots = [
    {"scene_no": 1, "shot_size": s, "camera_angle": a, "camera_move": "固定"}
    for s, a in [("特写", "过肩"), ("近景", "仰拍"), ("近景", "斜角"), ("中景", "平视")]
]
rep2 = cam.audit(move_shots)
d_ok = rep2.get("still_run") == 4 and rep2.get("still_frozen_run") == 1
d_msg = " ".join(rep2.get("warnings") or [])
d_ok2 = "画面不动" not in d_msg
check("D", d_ok and d_ok2,
      f"连 4 刀固定但机位全换 → still_run={rep2.get('still_run')} "
      f"frozen={rep2.get('still_frozen_run')}，不报'画面不动'")

# ---- D2 连固定且机位景别全同 → 才报真冻结 ----
frozen = [{"scene_no": 1, "shot_size": "特写", "camera_angle": "平视", "camera_move": "固定"}
          for _ in range(4)]
rep3 = cam.audit(frozen)
check("D2", rep3.get("still_frozen_run") == 4 and
      any("同一个画面" in w for w in (rep3.get("warnings") or [])),
      f"机位景别都不变时才报（frozen={rep3.get('still_frozen_run')}）")

# ---- E 动机重复计次 ----
dup = [{"scene_no": 1, "shot_size": "近景", "camera_angle": "平视", "camera_move": "推",
        "camera_motivation": "the detail is the point of the shot"} for _ in range(5)]
dup.append({"scene_no": 1, "shot_size": "近景", "camera_angle": "平视",
            "camera_move": "推", "camera_motivation": "她自己把碗推回去的那一下"})
rep4 = cam.audit(dup)
check("E", rep4.get("motif_repeat") == 5 and
      any("模板填充" in w for w in (rep4.get("warnings") or [])),
      f"同一句动机重复 {rep4.get('motif_repeat')} 次会被报出来")

# ---- G 兜底动机按本镜内容具体化（旧版只有 4 条固定句，26 镜里同句重复 6 次） ----
from app.services import script_service as S  # noqa: E402
_g = [
    {"idx": 1, "scene_no": "1-1", "scene_name": "病房", "shot_size": "特写",
     "camera_move": "固定", "characters": ["赵明"], "state": "虚弱", "task": "reveal",
     "beat": "pressure", "dialogue": "赵明（低语）：我这命，还能救吗"},
    {"idx": 2, "scene_no": "1-1", "scene_name": "病房", "shot_size": "近景",
     "camera_move": "固定", "characters": ["赵明", "系统"], "state": "", "task": "reveal",
     "beat": "peak", "dialogue": ""},
    {"idx": 3, "scene_no": "1-1", "scene_name": "病房", "shot_size": "中景",
     "camera_move": "固定", "characters": ["系统"], "state": "", "task": "action",
     "beat": "", "dialogue": "", "character_path": "from bed to window"},
    {"idx": 4, "scene_no": "1-1", "scene_name": "病房", "shot_size": "近景",
     "camera_move": "固定", "characters": [], "state": "", "task": "action", "beat": "",
     "framing_start": "中景", "framing_end": "近景"},
]
S._diversify_cameras(_g)
_mots = [s["camera_motivation"] for s in _g]
check("G1", all(_mots) and len(set(_mots)) == 4,
      f"同场 4 刀兜底文案互不相同（实测 {len(set(_mots))}/4 种）")
check("G2", any("病房" in m for m in _mots) and any("压" in m or "推" in m for m in _mots),
      "兜底文案带本场/本镜具体锚点，不是通用套话")

# ---- F 审计行带出被排除的卡片镜 ----
line = cam.format_audit(rep)
check("F", "已排除卡片镜 2 个" in line, "审计行明说排除了几个卡片镜（可核对口径）")

print("=" * 68)
for p in passes:
    print("  PASS", p)
for f in fails:
    print("  FAIL", f)
print("=" * 68)
print(f"{len(passes)} passed, {len(fails)} failed ->",
      "ALL PASS" if not fails else "HAS FAILURES")
sys.exit(0 if not fails else 1)
