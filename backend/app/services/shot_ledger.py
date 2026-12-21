"""镜头账本（Shot Ledger）—— 声明式镜头约束的载体（#345）。

为什么要有这一层
----------------
拆镜是 LLM 一次写完 20+ 镜的 JSON，程序拿到的是"一堆平铺的镜头卡"：
没有镜与镜之间的**依赖**，没有"这一镜要让观众看见什么证据"，
也没有"导演/用户对景别的硬限制"。于是三类事故只能等出图后靠人眼发现：

1. 第 5 镜把伞交给 B，第 9 镜 B 手里却没有伞——`entity_state` 记了状态，
   但没有任何东西检查"第 9 镜是否还该有伞"；
2. 某一镜的目的是 `reveal`（要让观众看见某个东西），但提示词里根本没写那个东西，
   生成的画面自然什么也没揭示；
3. 用户说"这场不要特写"，拆镜模型照样给特写，因为限制从来没进过镜头卡。

账本把这三件事变成**结构数据**，交给 `shot_guard` 做零 LLM 校验。

为什么不加在 `Shot` 表上
------------------------
`persist_shots` 是"删光重建"（`db.delete` 全部旧行再 insert），`shot.id` 每次重拆都变；
而 `idx` 是集内稳定序号，EDL、剪辑、前端全靠它定位。所以账本按
`(episode_id, idx)` 做主键旁挂，重拆后按 idx 自动重新对上，不需要迁移脚本。

与 `entity_state.py` 同一种落地方式：`sqlite_master` 先查后建，
避免无条件 `CREATE TABLE` 顺带把当前事务里没写完的字段隐式提交。
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from sqlalchemy import text

DDL = """
CREATE TABLE IF NOT EXISTS shot_ledger (
    episode_id       INTEGER NOT NULL,
    idx              INTEGER NOT NULL,
    project_id       INTEGER DEFAULT 0,
    depends_on       TEXT    DEFAULT '',
    visible_evidence TEXT    DEFAULT '',
    size_limit       TEXT    DEFAULT '',
    updated_at       TEXT    DEFAULT '',
    PRIMARY KEY (episode_id, idx)
)
"""

_COLS = ("depends_on", "visible_evidence", "size_limit")


def ensure(db) -> None:
    """建表（只建一次，存在即返回）。"""
    try:
        r = db.execute(text("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='shot_ledger'")).first()
    except Exception:
        r = None
    if r:
        return
    db.execute(text(DDL))
    db.commit()


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_deps(v) -> list[int]:
    """`"3,5"` / `[3, 5]` / `"s3,s5"` / `"第3镜,第5镜"` → [3, 5]（去重保序，剔除自己由调用方做）。"""
    if v is None or v == "":
        return []
    if isinstance(v, (list, tuple, set)):
        raw = list(v)
    else:
        raw = re.split(r"[,，;；\s、/]+", str(v))
    out: list[int] = []
    for item in raw:
        m = re.search(r"\d+", str(item))
        if not m:
            continue
        n = int(m.group())
        if n > 0 and n not in out:
            out.append(n)
    return out


def save(db, episode_id: int, project_id: int, rows: list[dict]) -> int:
    """整集覆盖写入。`rows` 里每项取 `idx / depends_on / visible_evidence / size_limit`。

    只写"至少有一项非空"的镜——全空的镜不占行，`load()` 读不到就等于没有约束，
    这样老项目（重拆前没有这三字段）不会平白多出 24 行空账。
    """
    ensure(db)
    db.execute(text("DELETE FROM shot_ledger WHERE episode_id = :e"), {"e": episode_id})
    n = 0
    for r in rows or []:
        try:
            idx = int(r.get("idx") or 0)
        except Exception:
            continue
        if idx <= 0:
            continue
        deps = parse_deps(r.get("depends_on"))
        dep_s = ",".join(str(d) for d in deps)
        ev = str(r.get("visible_evidence") or "").strip()[:120]
        lim = str(r.get("size_limit") or "").strip()[:60]
        if not (dep_s or ev or lim):
            continue
        db.execute(
            text("INSERT OR REPLACE INTO shot_ledger "
                 "(episode_id, idx, project_id, depends_on, visible_evidence, size_limit, updated_at) "
                 "VALUES (:e, :i, :p, :d, :v, :l, :t)"),
            {"e": episode_id, "i": idx, "p": project_id or 0,
             "d": dep_s, "v": ev, "l": lim, "t": _now()})
        n += 1
    db.commit()
    return n


def load(db, episode_id: int) -> dict[int, dict]:
    """读整集账本：`{idx: {"depends_on": [..], "visible_evidence": str, "size_limit": str}}`。"""
    ensure(db)
    rows = db.execute(
        text("SELECT idx, depends_on, visible_evidence, size_limit "
             "FROM shot_ledger WHERE episode_id = :e"), {"e": episode_id}).all()
    out: dict[int, dict] = {}
    for r in rows:
        out[int(r[0])] = {
            "depends_on": parse_deps(r[1]),
            "visible_evidence": str(r[2] or ""),
            "size_limit": str(r[3] or ""),
        }
    return out


def from_shot_dict(sh: dict) -> dict:
    """拆镜结果里的三字段 → 账本行（兼容 LLM 写成字符串/数组两种）。"""
    return {
        "idx": sh.get("idx") or sh.get("no") or 0,
        "depends_on": sh.get("depends_on"),
        "visible_evidence": sh.get("visible_evidence") or "",
        "size_limit": sh.get("size_limit") or "",
    }


def dump(db, episode_id: int) -> str:
    """调试用：账本 JSON 字符串。"""
    return json.dumps({str(k): v for k, v in load(db, episode_id).items()},
                      ensure_ascii=False, indent=2)