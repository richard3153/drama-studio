"""#334 探针：对一个真实提示词跑体检，证明它抓得到问题（只读）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from app.db import SessionLocal, Shot  # noqa: E402
from app.services import prompt_optimizer as PO  # noqa: E402

db = SessionLocal()
rows = (db.query(Shot).filter(Shot.episode_id == 5)
        .order_by(Shot.idx).limit(20).all())
bad = 0
for r in rows:
    res = PO.lint(r.image_prompt or "", kind="image",
                  n_people=len(__import__("json").loads(r.characters_json or "[]")))
    if not res["ok"]:
        bad += 1
        print(PO.format_report(res, name=f"s{r.idx}")[:300])
print(f"\n体检 {len(rows)} 镜，{bad} 镜有问题")

# 反向验证：故意造一条坏提示词，四个闸门应全部命中
evil = ("{style} 室内车厢里，雨丝斜落，陈九斤陈九斤陈九斤站着，湿透的地面反光，" +
        "x" * 1300)
res = PO.lint(evil, kind="image", n_people=1, style_lock="cinematic film still")
print("\n合成坏样本命中：", [c for c, _ in res["issues"]])
print(PO.format_report(res, name="evil"))
print("\n优化器输出：\n" + PO.optimize_draft("帮我写一镜小满发现青铜灯熄灭的画面"))
db.close()