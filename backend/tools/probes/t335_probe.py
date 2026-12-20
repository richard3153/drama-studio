"""#335 验收探针：仲裁层三个收口 + 合并审计，全部用真实数据（只读或内存改）。

用法：python _t335_probe.py [pid] [eid]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.db import SessionLocal, Shot  # noqa: E402
from app.services import post_pipeline as PP  # noqa: E402
from app.services import storyboard_skill as SB  # noqa: E402

pid = int(sys.argv[1]) if len(sys.argv) > 1 else 18
eid = int(sys.argv[2]) if len(sys.argv) > 2 else 5

db = SessionLocal()
rows = db.query(Shot).filter(Shot.project_id == pid, Shot.episode_id == eid).order_by(Shot.idx).all()
shots = [{"idx": r.idx, "camera_move": r.camera_move, "shot_size": r.shot_size,
          "framing_start": r.framing_start, "framing_end": r.framing_end,
          "scene_no": r.scene_no,
          "subject_action": r.subject_action, "characters": __import__("json").loads(r.characters_json or "[]"),
          "duration": r.duration, "cut_reason": r.cut_reason, "brief": r.subject_action or ""}
         for r in rows]

print(f"P{pid} ep{eid}：{len(shots)} 镜")
print("\n— 收口前 —")
mis_fs = [s["idx"] for s in shots
          if (s["framing_start"] or "").strip() and s["framing_start"] != s["shot_size"]]
hidden = [s["idx"] for s in shots
          if (s["camera_move"] or "固定") == "固定" and PP._strip_camera_clauses(s["subject_action"] or "") != (s["subject_action"] or "")]
print(f"framing_start≠shot_size：{mis_fs}")
print(f"固定镜动作句藏运镜：{hidden}")
print(f"画面有人判据：{[s['idx'] for s in shots if PP.visual_has_people(s)]}")

r = PP.finalize(shots)
print("\n— finalize —")
print(PP.report(r), r)

print("\n— 合成脏样本（验证三个收口确实生效）—")
dirty = [
    {"idx": 901, "camera_move": "固定", "shot_size": "中景", "framing_start": "近景",
     "framing_end": "特写", "subject_action": "陈九斤猛地回头，镜头推近他颤抖的手掌",
     "characters": ["陈九斤"]},
    {"idx": 902, "camera_move": "推", "shot_size": "中景", "framing_start": "",
     "framing_end": "近景", "subject_action": "小满后退半步", "characters": ["小满"]},
]
r2 = PP.finalize(dirty)
print(PP.report(r2), r2)
print("901 动作句 →", dirty[0]["subject_action"])
print("901 framing_start →", dirty[0]["framing_start"], "| framing_end →", repr(dirty[0]["framing_end"]))
print("902 framing_start（由 shot_size 派生）→", dirty[1]["framing_start"])

print("\n— 开场景别闸（#337）—")
gate = [
    # A：正常铺陈，开场顶到最紧 → 应放开一档（特写→近景）
    {"idx": 1, "scene_no": "1-1", "shot_size": "特写"},
    {"idx": 2, "scene_no": "1-1", "shot_size": "中景"},
    {"idx": 3, "scene_no": "1-1", "shot_size": "近景"},
    # B：整场都是特写/近景（特殊戏）→ 不动
    {"idx": 4, "scene_no": "1-2", "shot_size": "特写"},
    {"idx": 5, "scene_no": "1-2", "shot_size": "近景"},
    {"idx": 6, "scene_no": "1-2", "shot_size": "特写"},
    # C：只有 2 镜 → 不动
    {"idx": 7, "scene_no": "1-3", "shot_size": "特写"},
    {"idx": 8, "scene_no": "1-3", "shot_size": "全景"},
    # D：开场本来就是远景 → 不动
    {"idx": 9, "scene_no": "1-4", "shot_size": "远景"},
    {"idx": 10, "scene_no": "1-4", "shot_size": "中景"},
    {"idx": 11, "scene_no": "1-4", "shot_size": "特写"},
]
g = PP.finalize(gate)
print("size_opened =", g["size_opened"])
for s in gate:
    if s["idx"] in (1, 4, 7, 9):
        print(f"  场景 {s['scene_no']} 开场 → {s['shot_size']}  qc={s.get('qc_note') or '-'}")

print("\n— 合并审计 —")
total = sum(float(s["duration"] or 0) for s in shots)
a = SB.audit(shots, total_sec=total, name=f"P{pid}ep{eid}")
print(SB.format_report(a) or "(无问题)")
print("\n结构键：", sorted(a.keys()))
db.close()