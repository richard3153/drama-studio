"""跨项目隔离闸门（#187，2026-12-10）。

用户口径："各项目之间的资产、分镜、画布应该是独立分开的，不应该存在 A 项目的内容
出现在 B 项目里这种情况。"

数据层本来就是按 `project_id` 分表的，问题不在表结构，在**引用**上：
- `shots.first_frame_path` / `scenes.anchor_path` / `characters.face_lock_path` /
  `asset_images.file_path` 存的是**绝对路径**，路径里带着项目目录名；
- 这些字段可以被"手动指定参考图""历史 overrides""删库不删目录"带进别的项目的图；
- `asset_images.id` 在 SQLite 上会复用（`#116` 现场：旧项目 17 号图 = 新项目另一张图），
  所以"按 id 取图"和"按 kind 全库扫"这两类写法在 id 复用后会直接串。

三层防御：
1. `owns_path` / `foreign_pid`：判定一个路径属于哪个项目（不在 `data/projects/` 下的
   外部路径一律"不判"，不算跨项目——风格样图、音色库、素材库本来就该共享）。
2. `scrub_row` / `scrub_records`：**读时净化**。展示层拿到的记录里，指向别项目的路径
   直接置空，前端就不会去请求、也就不会把别人的画面渲染到自己项目里。
3. `audit`：**全库体检**。扫出所有跨项目引用，报告 + 可选修复，用于存量数据。

一条原则：这里只处理"路径落在别的项目目录里"这一种确定的事，不猜业务意图。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..config import ASSETS_ROOT

# 带路径的表 → 字段
PATH_FIELDS: dict[str, tuple[str, ...]] = {
    "shots": ("first_frame_path", "end_frame_path", "video_path"),
    "scenes": ("anchor_path",),
    "characters": ("face_lock_path",),
    "asset_images": ("file_path",),
}

# 可能内嵌路径的 JSON 列（递归扫字符串值）
JSON_FIELDS: tuple[str, ...] = (
    "ref_overrides_json", "char_looks_json", "solo_prompts_json", "meta_json",
)

_PROJECTS_ROOT = ASSETS_ROOT.resolve()
_PID_DIR = re.compile(r"^(\d+)$")


def project_root(pid: int) -> Path:
    return _PROJECTS_ROOT / str(pid)


def foreign_pid(path: str) -> int | None:
    """路径落在 `data/projects/<n>/` 且 n != 本项目时返回 n；否则 None。

    返回 None 的三种情况都算"不判"：空值、不在 projects 根下（外部/共享素材）、
    相对路径（无法判断，交给调用方按 BASE_DIR 解析后再判）。
    """
    if not path or not isinstance(path, str):
        return None
    try:
        p = Path(path)
        if not p.is_absolute():
            return None
        p = p.resolve()
    except Exception:
        return None
    try:
        rel = p.relative_to(_PROJECTS_ROOT)
    except ValueError:
        return None
    parts = rel.parts
    if not parts or not _PID_DIR.match(parts[0]):
        return None
    try:
        return int(parts[0])
    except Exception:
        return None


def owns_path(pid: int, path: str) -> bool | None:
    """True=属于本项目 / False=属于别的项目 / None=判不出（不当错）。"""
    other = foreign_pid(path)
    if other is None:
        return None
    return other == pid


_PATHY_KEYS = ("_path", "path", "_src", "src", "_url", "url", "_file", "file")


def _is_pathy(key: str) -> bool:
    k = key.lower()
    return k.endswith(_PATHY_KEYS) or k in ("image", "preview", "thumb", "thumbnail")


def scrub_row(pid: int, row: dict) -> dict:
    """把一条记录（dict 形态，允许嵌套 list/dict）里指向别项目的路径置空。

    只动"看着像路径的字段"里的字符串值 + 所有嵌套结构；提示词等长文本里的路径
    不会被当成字段路径处理（`owns_path` 对非绝对路径返回 None，天然跳过）。
    """
    out = dict(row)
    for key, val in list(out.items()):
        if isinstance(val, (dict, list)):
            new, hit = _scrub_json(pid, val)
            if hit:
                out[key] = new
        elif isinstance(val, str) and _is_pathy(key) and owns_path(pid, val) is False:
            out[key] = ""
            out[f"_{key}_foreign"] = True
        elif isinstance(val, str) and key.endswith("_json") and val.strip().startswith(("{", "[")):
            try:
                doc = json.loads(val)
            except Exception:
                continue
            cleaned, hit = _scrub_json(pid, doc)
            if hit:
                out[key] = json.dumps(cleaned, ensure_ascii=False)
    return out


def _scrub_json(pid: int, node):
    """递归净化 JSON 里的路径字符串。返回 (新节点, 是否改动)。"""
    hit = False
    if isinstance(node, dict):
        new = {}
        for k, v in node.items():
            nv, h = _scrub_json(pid, v)
            hit = hit or h
            new[k] = nv
        return new, hit
    if isinstance(node, list):
        items = []
        for v in node:
            nv, h = _scrub_json(pid, v)
            hit = hit or h
            items.append(nv)
        return items, hit
    if isinstance(node, str) and owns_path(pid, node) is False:
        return "", True
    return node, hit


@dataclass
class Issue:
    table: str
    row_id: int
    pid: int                    # 这条记录所属项目
    target_pid: int             # 路径实际属于哪个项目
    fld: str
    path: str
    detail: str = ""

    def __str__(self) -> str:
        name = Path(self.path).name
        return (f"[跨项目] {self.table}#{self.row_id}(项目 {self.pid}) "
                f"{self.fld} → 项目 {self.target_pid} 的 {name}")


def _iter_tables():
    from ..db import AssetImage, Character, Scene, Shot
    return {
        "shots": Shot, "scenes": Scene,
        "characters": Character, "asset_images": AssetImage,
    }


def audit(db, pids: list[int] | None = None) -> list[Issue]:
    """全库体检：找出所有字段指向别的项目目录的记录。"""
    out: list[Issue] = []
    for tname, model in _iter_tables().items():
        rows = db.query(model).all()
        for r in rows:
            pid = getattr(r, "project_id", None)
            if pid is None:
                continue
            if pids is not None and pid not in pids:
                continue
            for fld in PATH_FIELDS.get(tname, ()):
                val = getattr(r, fld, "") or ""
                other = foreign_pid(val)
                if other is not None and other != pid:
                    out.append(Issue(tname, r.id, pid, other, fld, val))
            for fld in JSON_FIELDS:
                raw = getattr(r, fld, "") or ""
                if not raw or not raw.strip().startswith(("{", "[")):
                    continue
                try:
                    doc = json.loads(raw)
                except Exception:
                    continue
                for hit in _walk_json_paths(doc):
                    other = foreign_pid(hit)
                    if other is not None and other != pid:
                        out.append(Issue(tname, r.id, pid, other, fld, hit, "内嵌 JSON"))
    return out


def _walk_json_paths(node):
    if isinstance(node, dict):
        for v in node.values():
            yield from _walk_json_paths(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk_json_paths(v)
    elif isinstance(node, str):
        if _PROJECTS_ROOT.as_posix() in node.replace("\\", "/"):
            yield node


def fix(db, pids: list[int] | None = None) -> tuple[list[Issue], int]:
    """把跨项目引用清掉（路径置空 / JSON 里的字符串置空）。返回 (命中项, 改动数)。"""
    issues = audit(db, pids)
    if not issues:
        return issues, 0
    tables = _iter_tables()
    changed = 0
    for it in issues:
        model = tables.get(it.table)
        if model is None:
            continue
        r = db.get(model, it.row_id)
        if r is None:
            continue
        if it.fld in PATH_FIELDS.get(it.table, ()):
            if getattr(r, it.fld, "") == it.path:
                setattr(r, it.fld, "")
                changed += 1
        elif it.fld in JSON_FIELDS:
            raw = getattr(r, it.fld, "") or ""
            try:
                doc = json.loads(raw)
            except Exception:
                continue
            new, hit = _scrub_json(it.pid, doc)
            if hit:
                setattr(r, it.fld, json.dumps(new, ensure_ascii=False))
                changed += 1
    db.commit()
    return issues, changed


def purge_foreign_references(db, dead_pid: int) -> int:
    """删除项目前调用：把别项目记录里"指向即将消失的 dead_pid 目录"的引用清掉。

    不清的话，项目 id 被 SQLite 复用后，这些路径会正好指向新项目的同名文件——
    典型的"删了旧项目、新建项目，结果新项目里冒出旧画面"。
    """
    tables = _iter_tables()
    changed = 0
    for tname, model in tables.items():
        pids = PATH_FIELDS.get(tname, ())
        for r in db.query(model).all():
            pid = getattr(r, "project_id", None)
            if pid is None or pid == dead_pid:
                continue
            touched = False
            for fld in pids:
                val = getattr(r, fld, "") or ""
                if foreign_pid(val) == dead_pid:
                    setattr(r, fld, "")
                    touched = True
            for fld in JSON_FIELDS:
                raw = getattr(r, fld, "") or ""
                if not raw or not raw.strip().startswith(("{", "[")):
                    continue
                try:
                    doc = json.loads(raw)
                except Exception:
                    continue
                new, hit = _scrub_json(pid, doc)
                if hit:
                    setattr(r, fld, json.dumps(new, ensure_ascii=False))
                    touched = True
            if touched:
                changed += 1
    return changed          # 不 commit：由调用方（删项目事务）统一提交


# ---------- 画布 ----------


def canvas_foreign_nodes(pid: int) -> list[dict]:
    """读本项目 canvas.json，返回引用了别项目资源/文件的节点。

    只报告不自动删：画布是用户手排的排版态，删节点是不可逆的破坏。
    """
    p = project_root(pid) / "canvas.json"
    if not p.exists():
        return []
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for n in (doc.get("nodes") or []):
        if not isinstance(n, dict):
            continue
        for k in ("src", "url", "path", "file", "image", "preview"):
            v = n.get(k)
            if isinstance(v, str) and owns_path(pid, v) is False:
                out.append({"node": n.get("id") or n.get("key") or "?", "field": k, "value": v})
                break
    return out


def format_report(issues: list[Issue], canvas_hits: list[dict] | None = None) -> str:
    if not issues and not canvas_hits:
        return "跨项目隔离体检：干净（0 处引用别项目）"
    lines = [f"跨项目隔离体检：{len(issues)} 处引用别项目"]
    for it in issues[:40]:
        lines.append(f"  {it}")
    if len(issues) > 40:
        lines.append(f"  ... 另有 {len(issues) - 40} 处")
    if canvas_hits:
        lines.append(f"  画布：{len(canvas_hits)} 个节点引用了别项目文件（不自动删）")
        for h in canvas_hits[:10]:
            lines.append(f"    node {h['node']} · {h['field']} → {Path(h['value']).name}")
    return "\n".join(lines)