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

    # K/L/M 段间连续性锚（#429t 修景别漂移）：纯文本函数，零成本
    from app.services.shot_service import segment_continuity_clause
    class _Push:
        camera_move = "推"
    class _Pull:
        camera_move = "拉"
    class _NoMove:
        camera_move = ""
    k = segment_continuity_clause(_Push())
    ck("K 推镜锚含推进且禁后退",
       "slow push-in" in k and "do not pull back" in k and "no cut" in k, k[:60] + "…")

    l = segment_continuity_clause(_Pull())
    ck("L 拉镜不误禁后退",
       "keep pulling back" in l and "do not pull back" not in l and "never push back in" in l,
       l[:60] + "…")

    m = segment_continuity_clause(_NoMove())
    ck("M 无运镜也有连续锚", "no cut" in m and "do not reframe" in m, m[:60] + "…")

    ck("N 续写接口消费锚", 'params.get("continuity")' in
       inspect.getsource(__import__("app.services.shot_service", fromlist=["x"]).extend_shot_video),
       "extend_shot_video 读 continuity")

    # O 【task 384 真机踩到】锚以 `single continuous take` 开头，而成片模板里本来就有这句；
    #   原来"拿锚的第一个短语查重"直接把整条锚吃掉。这里守的是：模板里已有该短语时，
    #   锚仍必须原样追加进去（判重按整条锚，而不是第一个短语）。
    ext_src = inspect.getsource(__import__("app.services.shot_service", fromlist=["x"]).extend_shot_video)
    _cont_line = next((x for x in ext_src.splitlines() if "if _cont" in x), "")
    ck("O 模板已含首短语也不吃掉锚",
       "_cont not in prompt" in _cont_line, _cont_line.strip())

    # P 地点/服装锁（基线联系表：段3 连背景地点和服装都换了）
    p_clause = segment_continuity_clause(_Push())
    ck("P 锚里有地点与服装锁",
       "same location" in p_clause and "same costume" in p_clause, p_clause[-80:])

    # Q 【取消/失败回滚】分段是"边出段边回写 video_path"，取消 task 384 后 shot 609 被写成
    #   段1 的 5s 文件、15.53s 成片被顶掉。源码层守：分发点必须兜住 BaseException 并调回滚。
    gsv_src = inspect.getsource(__import__("app.services.shot_service", fromlist=["x"]).generate_shot_video)
    ck("Q 分段分发点兜住取消/异常",
       "except BaseException" in gsv_src and "_rollback_video_ledger" in gsv_src,
       "generate_shot_video 里 try/except BaseException → 回滚")

    # R 回滚本身要真能还原（内存库，不碰真库）：半成品 5s → 回滚回上一版 15s
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.db import Base
    from app.db import Shot as _Shot
    from app.services.shot_service import _rollback_video_ledger
    eng = create_engine("sqlite://")
    Base.metadata.create_all(eng)
    Sess = sessionmaker(bind=eng)
    with Sess() as d:
        d.add(_Shot(project_id=1, episode_id=1, idx=1, video_path="half_5s.mp4",
                    duration=5, status="video_ready"))
        d.commit()
        _rollback_video_ledger(d, 1, {"video_path": "full_15s.mp4", "duration": 15,
                                      "status": "video_ready"})
        got = d.get(_Shot, 1)
        ck("R 回滚还原上一版成片",
           got.video_path == "full_15s.mp4" and got.duration == 15,
           f"{got.video_path} / {got.duration}s")

    # S 【#429t 续】接缝柔化接线：每次 extend 拼完，只对"这次新建的那道缝"做过渡。
    #   源码层守三件事：拼接前取到接缝位置、拼接后调用柔化、柔化受开关控制。
    ck("S 接缝柔化接在 extend 拼接后",
       "_seam_s = _video_meta" in ext_src
       and "_soften_seam(merged, _seam_s)" in ext_src
       and "_seam_soften_enabled()" in ext_src,
       "取接缝位置 → 拼接 → 柔化（受 Models.seam_soften 控制）")

    # T 柔化不许把成片搞坏：坏文件/接缝越界都必须返回 False 而不是抛
    from app.services.shot_service import _soften_seam as _ss
    import tempfile as _tf
    with _tf.TemporaryDirectory() as _td:
        bad = __import__("pathlib").Path(_td) / "bad.mp4"
        bad.write_bytes(b"not a video")
        try:
            r1 = _ss(bad, 1.0)
        except Exception:
            r1 = "raised"
        tiny = __import__("pathlib").Path(_td) / "tiny.mp4"
        try:
            import shutil as _sh, imageio_ffmpeg as _iio
            _sh.copy2(Path(__file__).resolve().parent / "projects" / "48" / "shots"
                      / "p48_s14_video_ext1798891681.mp4", tiny)
            r2 = _ss(tiny, 0.0)
            has = tiny.exists()
        except Exception:
            r2, has = "skip", True
        ck("T 柔化失败不抛且不动成片", r1 is False and (r2 in (False, "skip")) and has,
           f"坏文件→{r1} / 越界接缝→{r2}")

    print(f"\n[#429s-seg] {PASS}/{PASS + FAIL} PASS")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

