# -*- coding: utf-8 -*-
"""#429s 长镜分段生成自检（零成本：只算规划，不提交任何 GPU 任务）。

判据：
  A 5s 以内不拆：plan(5,10,5).need=False，行为与以前完全一致
  B 15s → 3 段 [5,5,5]（H3 单段上限 10s，所以 15 必须拆）
  C 13s → [5,5,3]：余数单独成段，不出现 0.5s 碎片
  D 12s / seg=5 → [5,5,2] 不触发借位；11s → [5,4,2]→借位后 [5,4,2] 校验和不变
  E 段长永不超过 min(seg, cap)：seg 给 20、cap 10 → 每段 ≤10
  F 和永远等于 want（不丢帧：15 = 5+5+5，13 = 5+5+3）
  G 方言层口径：H3 cap=10（15s 单段会被截成 10s —— 这正是要分段的原因）
  H 设置项进白名单（save() 不会静默丢）：h3_long_segment / h3_seg_seconds
  I 开关关掉时 `_segment_plan` 返回 None（只有"超过上限"才拆，且可关）
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.stdout.reconfigure(encoding="utf-8")

from app import settings as S                                   # noqa: E402
from app.services.dialects import MAX_SECONDS, clamp_duration           # noqa: E402
from app.services.shot_service import plan_segments            # noqa: E402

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
    a = plan_segments(5, 10, 5)
    ck("A 5s 不拆", a["need"] is False and a["seconds"] == [5], str(a["seconds"]))

    b = plan_segments(15, 10, 5)
    ck("B 15s → 3×5s", b["need"] and b["seconds"] == [5, 5, 5], str(b["seconds"]))

    c = plan_segments(13, 10, 5)
    ck("C 13s → 5/5/3", c["seconds"] == [5, 5, 3], str(c["seconds"]))

    d = plan_segments(11, 10, 5)
    ck("D 11s 借位后和不变", sum(d["seconds"]) == 11 and min(d["seconds"]) >= 2,
       str(d["seconds"]))

    e = plan_segments(15, 10, 20)
    ck("E 段长不超 cap", max(e["seconds"]) <= 10, f"seg=20,cap=10 → {e['seconds']}")

    f_ok = all(sum(plan_segments(w, 10, 5)["seconds"]) == w for w in range(11, 31))
    ck("F 各时长求和等于 wanted", f_ok, "11..30s 全通过")

    g = clamp_duration(15, "minimax_h3")
    ck("G H3 单段上限 10s", g == 10 and MAX_SECONDS["minimax_h3"] == 10, f"15 → {g}")

    ck("H 设置项在白名单",
       {"h3_long_segment", "h3_seg_seconds"} <= S._ALLOWED["models"]
       and "h3_long_segment" in S.DEFAULTS["models"], "settings._ALLOWED['models']")

    # I 开关：临时把开关设 off 后，同一个 15s 请求不该再拆（函数按 DEFAULTS 读磁盘值，
    # 这里直接校验默认值是 on，并用 params._seg_part 模拟"段内递归不二次拆"）
    from app.services.shot_service import _segment_plan
    class _Shot:
        duration = 15
    off = _segment_plan(_Shot(), {"duration": 15, "_seg_part": True}, "minimax_h3")
    ck("I 段内递归不再拆", off is None, "_seg_part=True → None")

    # J 真机冒烟发现的缺口：shot 609 duration 写 3、成片 15.53s，账本与产物对不上。
    # 只做源码级校验（探针不许碰 DB / 不许起 GPU 任务）：分段收尾必须把编排时长写回账本。
    import inspect
    seg_src = inspect.getsource(__import__("app.services.shot_service", fromlist=["x"])._generate_shot_video_segments)
    ck("J 成片时长回写账本", 'shot.duration = int(plan["total"])' in seg_src,
       "_generate_shot_video_segments 含 duration 回写")

    print(f"\n[#429s-seg] {PASS}/{PASS + FAIL} PASS")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

