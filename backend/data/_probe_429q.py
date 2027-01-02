# -*- coding: utf-8 -*-
"""#429q pika6 摘除 + 余量告警自检（不跑模型、不占卡，秒级）。

判据（每条独立打 PASS/FAIL）：
  A models.yaml 不再登记 vid_h3_pika6 / vid_h3_pika6_r2va
  B VIDEO_WF_BY_MODEL 里没有这两档（摘了登记就必须摘模板映射）
  C REF_VIDEO_MODELS 原样存在（4 档，首项 ref2va）—— 上一轮差点被新代码块整行吃掉
  D _R2V_FAMILY 不再含 vid_h3_pika6_r2va
  E _R2V_TPL 不再把 pika6_r2va 映射到它的模板（源码级）
  F resolve_video_model：空 / 已摘除 / 正常 三态
  G vram_cost_warning：None 静默、0.49 告警且写"50%"、0.5 及以上静默
  H default_video_model() == vid_h3_turbo（摘除后的默认档不能变）
  I _model_options 的 video / ref_video 两组都不含两档
  J 源码里 _EST 不再给两档写耗时文案（留着会让人以为还能选）
  K api 模块能正常 import（新增常量块曾把 REF_VIDEO_MODELS 覆盖掉，import 即 NameError）
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PASS = FAIL = 0


def ck(name: str, cond: bool, extra: str = ""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}" + (f" — {extra}" if extra else ""))
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f" — {extra}" if extra else ""))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    from app import api
    from app.services import shot_service as S

    print("[#429q] pika6 摘除 + 余量告警自检")

    reg = api.registry().get("models", {})
    ck("A models.yaml 无 pika6 两档",
       "vid_h3_pika6" not in reg and "vid_h3_pika6_r2va" not in reg,
       f"共 {len(reg)} 档")

    ck("B VIDEO_WF_BY_MODEL 无 pika6 两档",
       "vid_h3_pika6" not in S.VIDEO_WF_BY_MODEL
       and "vid_h3_pika6_r2va" not in S.VIDEO_WF_BY_MODEL)

    ck("C REF_VIDEO_MODELS 完好",
       S.REF_VIDEO_MODELS == ("vid_h3_ref2va", "vid_h3_turbo", "vid_h3_turbo8",
                              "vid_wan22_flf_q4"),
       str(S.REF_VIDEO_MODELS))

    ck("D _R2V_FAMILY 无 pika6_r2va",
       "vid_h3_pika6_r2va" not in S._R2V_FAMILY, str(S._R2V_FAMILY))

    src = (ROOT / "app" / "services" / "shot_service.py").read_text(encoding="utf-8")
    ck("E _R2V_TPL 不再映射 pika6 模板",
       '"vid_h3_pika6_r2va": "video_h3_pika6_ref2va.json"' not in src)

    k1, n1 = S.resolve_video_model("")
    k2, n2 = S.resolve_video_model("vid_h3_pika6")
    k3, n3 = S.resolve_video_model("vid_h3_turbo")
    k4, n4 = S.resolve_video_model(None)
    ck("F resolve_video_model 三态",
       k1 == "" and n1 == "" and k2 == S.default_video_model()
       and "已从候选里摘除" in n2 and "改用" in n2
       and k3 == "vid_h3_turbo" and n3 == ""
       and k4 == "" and n4 == "",
       f"pika→{k2}｜note={n2[:28]}…")

    w_none = S.vram_cost_warning(None)
    w_tight = S.vram_cost_warning(0.49, "vid_h3_turbo")
    w_edge = S.vram_cost_warning(0.5, "vid_h3_turbo")
    w_ok = S.vram_cost_warning(2.0, "vid_h3_turbo")
    ck("G vram_cost_warning 边界",
       w_none == "" and w_edge == "" and w_ok == ""
       and "0.49G" in w_tight and "50%" in w_tight,
       w_tight[:40] + "…")

    ck("H 默认档仍是 turbo", S.default_video_model() == "vid_h3_turbo",
       S.default_video_model())

    opts = api._model_options()
    bad = [k for k in ("vid_h3_pika6", "vid_h3_pika6_r2va")
           if any(it["key"] == k for g in ("video", "ref_video") for it in opts[g])]
    ck("I 面板下拉不含两档", not bad,
       f"video={len(opts['video'])} 档 / ref_video={len(opts['ref_video'])} 档")

    # 只看 _EST 字典本体（REMOVED_VIDEO_MODELS 里当然还写着这两档，那是回落表，不算漏删）
    _est_txt = ""
    _i = src.find("_EST = {")
    if _i >= 0:
        _j = src.find("\n        }", _i)
        _est_txt = src[_i:_j if _j > 0 else _i + 1200]
    ck("J _EST 无两档耗时文案",
       _est_txt != "" and "pika" not in _est_txt.lower(), _est_txt[:0] or "已扫 _EST 段")

    ck("K app.api import 正常（REF_VIDEO_MODELS 存在）",
       isinstance(S.REF_VIDEO_MODELS, tuple)
       and re.search(r"^REF_VIDEO_MODELS", src, re.M) is not None)

    # L：回落分支里用了 logger，而 api.py 原本一行 logging 都没有——
    # 这个 NameError 只在"真的提交一个已摘除档"的请求时才炸（import 阶段发现不了）。
    ck("L api 回落分支有 logger（不是裸名）",
       api.logger is not None and hasattr(api, "logger"))

    print(f"\n[#429q] {PASS}/{PASS + FAIL} PASS")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
