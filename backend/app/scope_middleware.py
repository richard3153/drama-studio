"""请求级项目边界校验（#188，2026-12-10）。

#187 解决的是"库里不该有跨项目引用"（数据层）；这一层解决"请求不该跨项目拿东西"。

前端的每个请求都带 `?p=<当前项目>`（`api()` 统一注入）。中间件据此做**第一重边界**：

    /api/shots/56/frame?p=9   但 shot 56 属于项目 8   → 404

为什么不在每个端点里加判断：按单 id 操作的端点有 60 多个（`/shots/{sid}/*`、
`/characters/{cid}/*`、`/episodes/{eid}/*`…），逐个改既容易漏也容易改坏。
这里按路径前缀统一把 id 映射到表，一处生效。

第二重边界在 `api.py` 的文件出口（`/assets/{aid}/file`、`/asset-file-by-path`）：
即使 id 对上了，路径也必须落在本项目目录里，否则一样拒绝。

两条边界都只"拒绝"，不改任何业务逻辑；判定不出来（没有 p、路径不在
`data/projects/` 下）时一律放行——宁可少拦，不要误伤共享素材与外部路径。
"""
from __future__ import annotations

import re

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .config import ASSETS_ROOT

# 单资源前缀 → 表名（与 db.py 的模型一一对应）
_RESOURCE_TABLES = {
    "shots": "Shot",
    "characters": "Character",
    "scenes": "Scene",
    "props": "Prop",
    "assets": "AssetImage",
    "asset-images": "AssetImage",
    "episodes": "Episode",
    # tasks 故意不在这里：#189 之后任务都有 project_id 了，但任务**不是项目私产，是全局队列**——
    # GPU 单机共享、任务全局串行，`/tasks` 列表本身就故意放行跨项目的 running/pending
    # （不显示的话，切到别的项目就成了"GPU 明明在跑却看不到任务"）。
    # 列表能看见、点「取消」却被 404 拦掉，是自相矛盾的。任务 id 全局唯一，
    # 端点只吐状态/进度/产物路径，不含别的项目的资产内容，放行即可。
    # 项目隔离靠的是 list_tasks 的过滤，不是这层。
}

# /api/<prefix>/<数字>
_ID_PATH = re.compile(r"^/api/([a-z-]+)/(\d+)(?:/|$)")
# /api/projects/<数字>/… —— 项目号已经在路径里，不需要再校验
_PROJECT_PATH = re.compile(r"^/api/projects/(\d+)(?:/|$)")
# /api/entities/<etype>/<数字>
_ENTITY_PATH = re.compile(r"^/api/entities/([a-z]+)/(\d+)(?:/|$)")
_ENTITY_TYPE_TABLE = {
    "character": "Character", "characters": "Character",
    "scene": "Scene", "scenes": "Scene",
    "prop": "Prop", "props": "Prop",
}


def _db_get_project_id(db, table: str, oid: int):
    """返回该实体所属 project_id；实体不存在或表无 project_id 返回 None。"""
    from . import db as _db
    model = getattr(_db, table, None)
    if model is None:
        return None
    row = db.get(model, oid)
    if row is None:
        return None
    return getattr(row, "project_id", None)


def _check(pid: int, table: str, oid: int) -> tuple[bool, str]:
    from .db import SessionLocal
    with SessionLocal() as db:
        owner = _db_get_project_id(db, table, oid)
    if owner is None:
        return True, ""                     # 实体不存在：交给端点自己报 404
    if owner != pid:
        return False, f"{table}#{oid} 属于项目 {owner}，不属于项目 {pid}"
    return True, ""


class ProjectScopeMiddleware(BaseHTTPMiddleware):
    """按 `?p=` / `X-Project-Id` 校验单资源请求的归属。"""

    async def dispatch(self, request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)

        # 项目号优先取路径里的（/api/projects/{pid}/…），其次 query / header
        m_proj = _PROJECT_PATH.match(path)
        pid = None
        if m_proj:
            pid = int(m_proj.group(1))
            # 路径已声明项目：同一请求若又带了别的 p，说明前端状态错乱，按路径为准
        else:
            raw = request.query_params.get("p") or request.headers.get("x-project-id")
            if raw and str(raw).isdigit():
                pid = int(raw)

        if pid is None:
            return await call_next(request)

        table = oid = None
        m = _ID_PATH.match(path)
        if m and m.group(1) in _RESOURCE_TABLES:
            table, oid = _RESOURCE_TABLES[m.group(1)], int(m.group(2))
        else:
            me = _ENTITY_PATH.match(path)
            if me and me.group(1) in _ENTITY_TYPE_TABLE:
                table, oid = _ENTITY_TYPE_TABLE[me.group(1)], int(me.group(2))

        if table is None:
            return await call_next(request)

        import asyncio
        ok, why = await asyncio.to_thread(_check, pid, table, oid)
        if not ok:
            print(f"[#188] 拦下跨项目请求：{request.method} {path} — {why}")
            return JSONResponse({"detail": f"该资源不属于当前项目（{why}）"}, status_code=404)
        return await call_next(request)


# ---------- 文件出口的第二重边界 ----------

def path_allowed(pid: int | None, path: str) -> tuple[bool, str]:
    """任意文件路径是否允许在用 pid 的请求里读。

    第二重边界只认一件事：路径若落在 `data/projects/<n>/` 下，n 必须等于 pid。
    不在 projects 根下的路径（风格样图、音效库、ComfyUI 输出）一律放行。
    """
    if pid is None:
        return True, ""
    p = (path or "").strip()
    if not p:
        return False, "缺少路径"
    try:
        from pathlib import Path
        rp = Path(p).resolve()
    except Exception:
        return False, "路径非法"
    try:
        rel = rp.relative_to(ASSETS_ROOT.resolve())
    except ValueError:
        return True, ""                      # 共享素材/外部路径：不归项目管
    head = rel.parts[0] if rel.parts else ""
    if not head.isdigit():
        return True, ""
    if int(head) != pid:
        return False, f"路径属于项目 {head}，不属于项目 {pid}"
    return True, ""