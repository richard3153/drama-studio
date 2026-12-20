"""#331 一次性：把补登记的道具回填到对应镜头的 props_json（不入库，_ 前缀）。

props_json 是"这一镜有哪些道具"的唯一来源，资产库补了道具但镜头卡没引用，
分镜页的道具行仍是空的，出图也不会带道具参考。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.db import Prop, SessionLocal, Shot  # noqa: E402

WANT = {6: ["铁锹"], 7: ["铁锹", "白骨"], 8: ["白骨"], 11: ["短刀"]}

with SessionLocal() as db:
    have = {p.name for p in db.query(Prop).filter(Prop.project_id == 18).all()}
    for idx, names in WANT.items():
        sh = db.query(Shot).filter(Shot.episode_id == 5, Shot.idx == idx).first()
        if not sh:
            print(f"s{idx} 不存在")
            continue
        cur = json.loads(sh.props_json or "[]")
        add = [n for n in names if n in have and n not in cur]
        if add:
            sh.props_json = json.dumps(cur + add, ensure_ascii=False)
            print(f"s{idx}: {cur} -> {cur + add}")
        else:
            print(f"s{idx}: 无需改动 {cur}")
    db.commit()
    print("done")