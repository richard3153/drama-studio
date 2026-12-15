"""实体记忆账本（Entity State Ledger）—— EvoMA 的 writer / verifier / retriever 三角色，
在本地的轻量落地（#253）。

【为什么要有这一层（2026-12-14）】
镜头卡是**拆解那一刻**定死的静态文本。但片子是会变的：老陈第 5 镜开始手里就有警棍，
第 12 镜他被推倒，第 18 镜制服被扯开；车票第 4 镜被塞进兜里，第 16 镜又被捏皱。
现在全片没有任何机制记录这些变化，于是每一镜都在独立地"重新想象"角色状态：
上一镜警棍在右手、下一镜换左手，甚至消失；上镜躺着、下镜又站着。

EvoMA（arXiv 2612.00098）的做法是把长视频拆成三件事：
    writer      —— 每段生成完，回读**实际画面**，把角色/道具/环境的状态写进记忆库；
    verifier    —— 拿像素证据核对每条拟更新，拦住"幻觉式换装"；
    retriever   —— 下一镜开头，从记忆库里取出该角色/道具的最新状态作为条件。
这里用同一套结构，但不训练、不额外烧显存：writer 的输入复用质检已经拿到的
VL 画面描述（`frame_qc` 的 Q1/Q4），verifier 用**词表白名单**卡住虚构物与误读，
retriever 输出一句确定性的连续性前缀，拼在提示词里。

只记**可被画面证实**的六类状态：站姿 / 手持物 / 衣着状态 / 是否淋湿 / 受伤 / 所在位置。
不记心情、不记"气氛"这类无法核对的东西。
"""
from __future__ import annotations

import json
import re

from sqlalchemy import text

DDL = """
CREATE TABLE IF NOT EXISTS entity_states (
    project_id  INTEGER NOT NULL,
    kind        TEXT    NOT NULL,      -- char | prop
    name        TEXT    NOT NULL,
    shot_idx    INTEGER NOT NULL DEFAULT 0,
    stance      TEXT    DEFAULT '',
    holding     TEXT    DEFAULT '',
    garment     TEXT    DEFAULT '',
    wet         TEXT    DEFAULT '',
    injury      TEXT    DEFAULT '',
    place       TEXT    DEFAULT '',
    evidence    TEXT    DEFAULT '',
    updated_at  TEXT    DEFAULT '',
    PRIMARY KEY (project_id, kind, name)
)
"""

_STANCE = (
    (("跪", "kneel"), "kneeling"),
    (("倒地", "倒下", "躺", "趴", "摔在"), "fallen on the floor"),
    (("坐", "sit"), "sitting"),
    (("半蹲", "蹲"), "crouching"),
    (("站", "立"), "standing"),
)
_GARMENT = (
    (("外套被扯开", "制服被扯", "敞开", "衣襟散开"), "jacket torn open"),
    (("撕裂", "破了", "划破"), "clothing torn"),
    (("脱掉", "没有外套", "光着上身"), "jacket off"),
    (("扣紧", "扣上"), "jacket buttoned up"),
)
_WET = ((("湿透", "浑身湿", "滴水", "淋湿"), "soaked from the rain"),)
_INJURY = ((("流血", "血迹", "受伤"), "bleeding"), (("淤青", "红肿"), "bruised"))
_PLACE = ((("座位", "坐椅"), "by the seat"), (("过道", "通道"), "in the aisle"),
          (("车门", "门口"), "near the door"),
          (("接缝", "连接处"), "by the gangway joint"))

# 手持物的动词：中文画面描述里最稳的写法是"手里拿着X / 握X / 持X / X在手中"
_HOLD_RE = re.compile(r"(?:手里|手中|手上)?(?:拿着|握着|攥着|抓着|握着|持着|握着|握着|举着|提着)"
                      r"([\u4e00-\u9fa5A-Za-z0-9·]{1,12})")


def ensure(db) -> None:
    """建表（只建一次）。**先查 sqlite_master，存在就直接返回** —— 原来无条件
    `CREATE TABLE IF NOT EXISTS` + `commit()`，会在"取用状态"这一刻顺带把当前事务
    里还没写完的 shot 字段一起提交掉（隐式早提交），属于最难查的那类副作用。"""
    try:
        r = db.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='entity_states'")).first()
    except Exception:
        r = None
    if r:
        # 【#263】补 episode_id 列：账本原来只按 project 建主键，而 shot_idx 是"集内序号"，
        # 于是 ep1 的 s3 状态会被 ep10 的 s4 当成"上一镜"——冒烟测试 s6 手里凭空多出
        # 一根警棍（ep1 里老陈的），就是这么串过去的。旧行补 0，按"不属于任何集"处理，
        # 宁可不承接，也不能把别的集的道具搬进这一集。
        try:
            cols = [c[1] for c in db.execute(text("PRAGMA table_info(entity_states)")).all()]
            if "episode_id" not in cols:
                db.execute(text("ALTER TABLE entity_states ADD COLUMN episode_id INTEGER DEFAULT 0"))
                db.commit()
        except Exception:
            pass
        return
    db.execute(text(DDL))
    db.commit()


def _pick(txt: str, table) -> str:
    for keys, val in table:
        if any(k in txt for k in keys):
            return val
    return ""


def _clean(s: str) -> str:
    return re.sub(r"[，。、,.;；！!\s]+$", "", str(s or "")).strip()


def parse(desc: str, allowed: set[str] | None = None) -> dict:
    """从一句画面描述里抽状态。`allowed` 是项目里的道具/角色名白名单（verifier 用）。"""
    d = str(desc or "")
    out = {
        "stance": _pick(d, _STANCE),
        "holding": "",
        "garment": _pick(d, _GARMENT),
        "wet": _pick(d, _WET),
        "injury": _pick(d, _INJURY),
        "place": _pick(d, _PLACE),
    }
    m = _HOLD_RE.search(d)
    if m:
        obj = _clean(m.group(1))
        # verifier：不在项目名单里的物件一律不记 —— VL 常把"雨刷器""扶手"编成手里的东西
        if obj and (not allowed or any(a and (a in obj or obj in a) for a in allowed)):
            out["holding"] = obj
    return out


def record(db, shot, desc: str, names: list[str], props: list[str]) -> int:
    """writer + verifier：把这一镜的 VL 描述落进账本。返回更新的条目数。"""
    try:
        ensure(db)
    except Exception:
        return 0
    st = parse(desc, {*(props or []), *(names or [])})
    if not any(st.values()):
        return 0
    touched = 0
    import datetime as _dt
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for nm in (names or []):
        _upsert(db, shot, "char", nm, st, desc, now)
        touched += 1
    # 道具状态：本镜动作里出现的道具，从"手持"那句里取
    hold = st.get("holding") or ""
    for p in (props or []):
        if hold and (p in hold or hold in p):
            _upsert(db, shot, "prop", p, {"holding": hold, "place": st.get("place") or ""},
                    desc, now)
            touched += 1
    db.commit()
    return touched


def _upsert(db, shot, kind: str, name: str, st: dict, desc: str, now: str) -> None:
    pid = int(getattr(shot, "project_id", 0) or 0)
    idx = int(getattr(shot, "idx", 0) or 0)
    epid = int(getattr(shot, "episode_id", 0) or 0)
    row = db.execute(text("SELECT shot_idx FROM entity_states WHERE project_id=:p AND kind=:k "
                          "AND name=:n"), {"p": pid, "k": kind, "n": name}).first()
    if row and int(row[0] or 0) > idx:
        # 旧镜的回写不覆盖新镜状态：批量补跑历史镜时不能把账本往回拨
        return
    if row:
        db.execute(text("""UPDATE entity_states SET shot_idx=:i,
            stance=COALESCE(NULLIF(:st,''),stance),
            holding=COALESCE(NULLIF(:ho,''),holding),
            garment=COALESCE(NULLIF(:ga,''),garment),
            wet=COALESCE(NULLIF(:we,''),wet),
            injury=COALESCE(NULLIF(:in,''),injury),
            place=COALESCE(NULLIF(:pl,''),place),
            evidence=:ev, updated_at=:ts, episode_id=:ep
            WHERE project_id=:p AND kind=:k AND name=:n"""),
                   {"i": idx, "st": st.get("stance") or "", "ho": st.get("holding") or "",
                    "ga": st.get("garment") or "", "we": st.get("wet") or "",
                    "in": st.get("injury") or "", "pl": st.get("place") or "",
                    "ev": str(desc or "")[:300], "ts": now, "ep": epid,
                    "p": pid, "k": kind, "n": name})
    else:
        db.execute(text("""INSERT INTO entity_states
            (project_id, kind, name, shot_idx, stance, holding, garment, wet, injury, place,
             evidence, updated_at, episode_id)
            VALUES (:p,:k,:n,:i,:st,:ho,:ga,:we,:in,:pl,:ev,:ts,:ep)"""),
                   {"p": pid, "k": kind, "n": name, "i": idx,
                    "st": st.get("stance") or "", "ho": st.get("holding") or "",
                    "ga": st.get("garment") or "", "we": st.get("wet") or "",
                    "in": st.get("injury") or "", "pl": st.get("place") or "",
                    "ev": str(desc or "")[:300], "ts": now, "ep": epid})


def retrieve(db, shot, names: list[str], props: list[str]) -> str:
    """retriever：取本镜之前各角色/道具的最新状态，拼成一句英文连续性前缀。"""
    try:
        ensure(db)
    except Exception:
        return ""
    pid = int(getattr(shot, "project_id", 0) or 0)
    idx = int(getattr(shot, "idx", 0) or 0)
    if not pid:
        return ""
    epid = int(getattr(shot, "episode_id", 0) or 0)
    rows = db.execute(text("SELECT kind,name,shot_idx,stance,holding,garment,wet,injury,place "
                           "FROM entity_states WHERE project_id=:p AND episode_id=:e"),
                      {"p": pid, "e": epid}).all()
    bits: list[str] = []
    for r in rows:
        kind, name, sidx = r[0], r[1], int(r[2] or 0)
        if sidx >= idx:          # 只看"这一镜之前"的状态
            continue
        if kind == "char" and name not in (names or []):
            continue
        if kind == "prop" and name not in (props or []):
            continue
        vals = [x for x in r[3:8] if x]
        if not vals:
            continue
        bits.append(f"{name}: " + ", ".join(vals))
    if not bits:
        return ""
    return ("carry over the state established in earlier shots, do not reset it: "
            + "; ".join(bits) + ". ")


def snapshot(db, project_id: int) -> list[dict]:
    """给 API/UI 看的账本快照。"""
    try:
        ensure(db)
    except Exception:
        return []
    rows = db.execute(text("SELECT kind,name,shot_idx,stance,holding,garment,wet,injury,place,"
                           "evidence,updated_at FROM entity_states WHERE project_id=:p "
                           "ORDER BY kind,name"), {"p": int(project_id)}).all()
    keys = ("kind", "name", "shot_idx", "stance", "holding", "garment", "wet",
            "injury", "place", "evidence", "updated_at")
    return [dict(zip(keys, r)) for r in rows]