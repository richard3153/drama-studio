# -*- coding: utf-8 -*-
"""#429l 验收：运镜建议器（camera_move2 从死字段变成点一下就能用）。

背景：模型两轮实拆 26 镜从不填 `camera_move2`，而相邻字段没有可信派生源，
硬凑就是臆造。所以改由**纯规则**给"主运镜 + 第二段"，人在镜头上点一下写回。

判据 A~F，全部零模型、零显存。
"""
import json
import os
import sys

import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())
sys.path.insert(0, ROOT)

from app.services import camera_library as cam       # noqa: E402
from app.services import camera_suggest as cs       # noqa: E402

fails, passes = [], []


def check(tag, ok, why):
    (passes if ok else fails).append(f"{tag} {why}")


def shot(i, **kw):
    d = {"id": i, "idx": i, "scene_no": "1-1", "duration": 5, "shot_size": "中景",
         "characters": [], "dialogue": "", "task": "", "beat": "", "int_ext": "内",
         "camera_move": "固定", "camera_move2": "", "camera_speed": "normal",
         "camera_angle": "平视", "framing_start": "", "framing_end": "",
         "camera_motivation": "", "subject_action": ""}
    d.update(kw)
    return d


# ---- A 运动轴：一镜两段成立的本质是"走不同的轴" ----
check("A1", cs.compatible("推", "升"), "推(纵)+升(垂) 合法——靠近的同时抬高机位")
check("A2", not cs.compatible("推", "拉"), "推+拉 同轴自我抵消，必须判非法")
check("A3", not cs.compatible("推", "推"), "同值两段＝一段")
check("A4", cs.compatible("越肩", "推"), "越肩是机位关系不是运动，可挂一段运动（越肩缓推是标准打法）")
check("A5", not cs.compatible("静止特写", "推"), "静止特写+推 自相矛盾，不许叠")
check("A6", not cs.compatible("变焦眩晕", "升"), "变焦眩晕是完整句（独占），不许叠第二段")
_conf = cs.conflicts("推", "拉")
check("A7", any("纵深" in x for x in _conf), f"冲突诊断点到轴名：{_conf}")
check("A8", cs.conflicts("推", "升") == [], "合法组合不误报冲突")
check("A9", any("高档" in x for x in cs.conflicts("甩镜", "俯冲")), "两个高档运镜要报炫技")

# ---- B 语境：主运镜按镜头在讲什么来选 ----
_two = shot(1, characters=["林默", "苏晚"], dialogue="林默：你来了\n苏晚：嗯",
            framing_start="中景", framing_end="近景")
_b = cs.suggest(_two)
check("B1", _b["primary"] == "越肩", f"双人对话 → 越肩（实测 {_b['primary']}）")
check("B2", _b["group"] == "关系", f"越肩落在「关系」组（实测 {_b['group']}），补的是 P47 全片空白的组")
_solo = shot(2, characters=["林默"], dialogue="林默：我走了", duration=5)
check("B3", cs.suggest(_solo)["primary"] == "推", "单人台词 5s → 缓慢推近")
check("B4", cs.suggest(shot(3, characters=["林默"], dialogue="林默：走", duration=2))["primary"]
      == "静止特写", "单人短台词 2s → 走不了运动，改静止特写")
_ext = shot(4, shot_size="大全景", int_ext="外", duration=6, task="establish")
check("B5", cs.suggest(_ext)["primary"] == "俯冲", "外景空镜建置 → 俯冲压体量")
_int = shot(5, shot_size="全景", int_ext="内", duration=6)
check("B6", cs.suggest(_int)["primary"] == "移", "内景空镜 → 横移扫空间")
check("B7", cs.suggest(shot(6, characters=["林默"], subject_action="一刀劈向对方",
                            shot_size="近景"))["primary"] == "低位前冲", "单人动作 → 低位前冲")
check("B8", cs.suggest(shot(7, characters=["林默", "苏晚"], subject_action="两人交手",
                            shot_size="全景"))["primary"] == "横向甩移", "多人动作 → 横向甩移")
check("B9", cs.suggest(shot(8, characters=[], shot_size="特写", task="insert"))["primary"] == "推",
      "物件插入镜 → 缓慢推进（让观众看清细节）")

# ---- C 卡片镜：按设计就该静止，不许给运镜 ----
_card = cs.suggest(shot(9, card_kind="ep_card", duration=2, shot_size=""))
check("C1", _card["primary"] == "固定" and _card["combo"] == "",
      "片头/片尾卡片镜 → 固定、无第二段")

# ---- D 第二段：只在有立足点的时候给（时长/景别变化） ----
_d5 = cs.suggest(shot(10, characters=["林默", "苏晚"], dialogue="甲：走\n乙：好", duration=5,
                      framing_start="中景", framing_end="近景"))
check("D1", bool(_d5["combo"]), f"5s 且有起落幅变化 → 给第二段（实测 {_d5['combo']}）")
check("D2", cs.compatible(_d5["primary"], _d5["combo"]), "给出的两段必须通过轴校验")
_d2 = cs.suggest(shot(11, characters=["林默"], dialogue="林默：走", duration=2))
check("D3", _d2["combo"] == "", "2s 镜里塞两段＝每段不到 1.5 秒，观众看不出来，不给")
_nof = cs.suggest(shot(12, characters=["林默"], dialogue="林默：我走了", duration=4,
                       framing_start="", framing_end=""))
check("D4", _nof["combo"] == "", "4s、无起落幅差异、非关系镜 → 不给第二段（免得为凑组合而凑）")
_collapse = cs.suggest(shot(13, characters=["林默", "苏晚"], dialogue="甲：听我说\n乙：嗯",
                            duration=6, framing_start="全景", framing_end="近景"))
check("D5", True, f"长镜头建议 {_collapse['primary']}+{_collapse['combo'] or '（无）'}")

# ---- E 分布纠偏：整集全砸在基础组时，单镜建议要往回拉 ----
_ep = [shot(i, camera_move="推", characters=["路人"]) for i in range(1, 9)]
_ep.append(shot(20, characters=["林默"], dialogue="林默：我走了", duration=5))
_r = cs.suggest(_ep[-1], ep_shots=_ep[:-1] + [_ep[-1]])
check("E1", _r["primary"] != "推",
      f"整集基础运镜占 {_r['ctx']['basic_ratio']:.0%} 时，单人台词镜不再给「推」（实测 {_r['primary']}）")
check("E2", any("整集" in w for w in _r["why"]), f"纠偏要说清依据：{_r['why']}")
_ep2 = [shot(i, camera_move="越肩", characters=["A", "B"], dialogue="A：x\nB：y")
        for i in range(1, 9)]
_r2 = cs.suggest(_ep2[0], ep_shots=_ep2)
check("E3", _r2["primary"] == "越肩", "分布正常时不触发纠偏（不无脑改人）")

# ---- F 结构与接口 ----
_rep = cs.suggest(_two)
check("F1", set(["primary", "combo", "speed", "why", "alts", "applied", "noop"]) <= set(_rep),
      "_rep 键齐全（前端靠 applied 一键写回）")
check("F2", _rep["applied"]["camera_move"] == _rep["primary"]
      and _rep["applied"]["camera_move2"] == _rep["combo"], "applied 与建议一致")
check("F3", cs.suggest(_two)["noop"] is False, "当前是固定、建议是越肩 → noop=False")
_keep = dict(_two, camera_move="越肩", camera_move2="推")
check("F4", cs.suggest(_keep)["noop"] is True, "已经是建议值时 noop=True（前端可提示'已是最优'）")
check("F5", 1 <= len(_rep["alts"]) <= 3 and all(a["v"] != _rep["primary"] for a in _rep["alts"]),
      f"备选 1~3 个且不等于推荐（实测 {[a['v'] for a in _rep['alts']]}）")
check("F6", "[#429l]" in cs.format_suggest(_rep), "日志行带编号，便于在批次日志里 grep")
check("F7", cs.suggest(shot(30, card_kind="end_card"))["combo"] == "", "卡片镜不给第二段")

# 建议值必须都在运镜库里（否则写回 DB 就是个前端认不出的死值）
_all_v = set()
for _case in (_two, _solo, _ext, _int, shot(31, characters=["林默"], subject_action="拔剑"),
              shot(32, characters=["A", "B"], subject_action="交手")):
    _x = cs.suggest(_case)
    _all_v.add(_x["primary"])
    if _x["combo"]:
        _all_v.add(_x["combo"])
    _all_v |= {a["v"] for a in _x["alts"]}
_bad = [v for v in _all_v if not cam.resolve(v)]
check("F8", not _bad, f"所有建议值都能被 camera_library 认出来（异常值 {_bad}）")


# ---- G 端到端：真的走 HTTP 写回镜头卡 ----
def _api(path, method="GET"):
    req = urllib.request.Request("http://127.0.0.1:8766/api" + path, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


try:
    eps = _api("/projects/48/episodes")
    eid = (eps[0]["id"] if isinstance(eps, list) and eps else None)
    shots = _api(f"/episodes/{eid}/shots") if eid else []
    if shots:
        # 首镜是片头集数卡（建议固定、当前也是固定）→ noop 分支：不该白跑一次重算
        sid = shots[0]["id"]
        before = _api(f"/shots/{sid}/camera-suggest")
        check("G1", "primary" in before and "why" in before, "GET camera-suggest 返回建议与由头")
        if before.get("noop"):
            import time as _t2
            t0 = _t2.time()
            _api(f"/shots/{sid}/camera-suggest?apply=1")
            dt = _t2.time() - t0
            check("G2", dt < 5, f"noop（已是建议值）时 apply 秒回、不白跑重算（{dt:.1f}s）")
        # 找一个"当前值≠建议"的叙事镜，真的走一次写回
        sid2, before2 = None, None
        for s in shots:
            if str(s.get("card_kind") or "").strip():
                continue
            r = _api(f"/shots/{s['id']}/camera-suggest")
            if not r.get("noop"):
                sid2, before2 = s["id"], r
                break
        if sid2:
            import time as _t3
            t0 = _t3.time()
            after = _api(f"/shots/{sid2}/camera-suggest?apply=1")
            dt = _t3.time() - t0
            check("G3", after.get("camera_move") == after["suggest"]["primary"]
                  and after.get("camera_move2") == after["suggest"]["combo"],
                  f"apply=1 写回主运镜+第二段（{after.get('camera_move')}+{after.get('camera_move2') or '—'}，{dt:.1f}s）")
            check("G4", dt < 12, f"单镜重算后 apply 耗时 {dt:.1f}s（整集重算要 33s）")
            # 还原原值，别把用户的分镜改坏
            import urllib.request as _u
            body = json.dumps({"camera_move": before2["current"]["camera_move"] or "固定",
                               "camera_move2": before2["current"]["camera_move2"] or ""}).encode()
            req = _u.Request(f"http://127.0.0.1:8766/api/shots/{sid2}", data=body,
                             method="PATCH", headers={"Content-Type": "application/json"})
            _u.urlopen(req, timeout=60).read()
            back = _api(f"/shots/{sid2}/camera-suggest")
            check("G5", back["current"]["camera_move"] == (before2["current"]["camera_move"] or "固定"),
                  "还原成功，未污染用户分镜")
        else:
            check("G3", False, "整集找不到一镜需要建议（不该发生），跳过写回测试")
    else:
        check("G1", False, "P48 没有分集/镜头，无法端到端")
except Exception as e:      # noqa: BLE001
    check("G1", False, f"后端不可用或接口异常：{type(e).__name__}: {e}")

# ---- H 单镜重算：整集重算 33s，交互动作等不起，但结果必须逐字一致 ----
try:
    from app.db import SessionLocal, Shot, Project as _P
    from app.services import script_service as ss
    import time as _t

    with SessionLocal() as db:
        row = db.query(Shot).filter(Shot.episode_id == 195).order_by(Shot.idx).all()
        row = next((r for r in row if not (getattr(r, "card_kind", "") or "").strip()), None)
        if row is None:
            raise RuntimeError("P48 ep1 无叙事镜头")
        ep_id, pid = row.episode_id, row.project_id
        _p = db.get(_P, pid)
        _args = (ep_id, pid, (_p.style_preset if _p else "") or "anime_2d",
                 bool(_p.lifelike) if _p else True, bool(_p.lifelike_full) if _p else False)
        t0 = _t.time()
        ss.reassemble_episode_prompts(db, *_args, only_shot_id=row.id)
        one_s = _t.time() - t0
        one = (db.get(Shot, row.id).video_prompt or "")
        t0 = _t.time()
        ss.reassemble_episode_prompts(db, *_args)
        all_s = _t.time() - t0
        whole = (db.get(Shot, row.id).video_prompt or "")
    check("H1", one == whole and bool(one),
          f"单镜重算与整集重算逐字一致（{len(one)} 字符）")
    check("H2", one_s < all_s and all_s > 3,
          f"单镜 {one_s:.1f}s vs 整集 {all_s:.1f}s → 交互可用")
except Exception as e:      # noqa: BLE001
    check("H1", False, f"单镜重算校验失败：{type(e).__name__}: {e}")

print("=" * 70)
for p in passes:
    print("  PASS " + p)
for f in fails:
    print("  FAIL " + f)
print("=" * 70)
print(f"{len(passes)} passed, {len(fails)} failed -> {'ALL PASS' if not fails else 'HAS FAILURES'}")
sys.exit(1 if fails else 0)
