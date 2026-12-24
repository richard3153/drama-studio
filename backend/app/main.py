"""Drama Studio 后端入口：uvicorn app.main:app --port 8766"""
import asyncio
import json
import os
import socket
import sys
from pathlib import Path

# 必须最先执行：把 data/settings.yaml 的服务地址/路径写进环境变量，
# 之后的 config.py 及各模块 import 到的才是面板里配置的值。
from . import settings as _app_settings  # noqa: E402

_app_settings.bootstrap()


# ---- #318 单实例闸门：同一个端口只允许一个后端 ----
def _guard_single_instance() -> None:
    """端口已被占用就直接退出。

    实测（uvicorn 0.54，2026-12-19）：不做这道闸时，第二个实例会**完整导入本模块**
    ——也就是先执行下面的僵尸任务收尸（把 running 全标 interrupted）、重写系统提示词
    模板——直到 `bind` 那一步才报 WinError 10048 退出。一次"手滑重复启动"就能把正在
    跑的长任务（H3 一条 15–30 分钟）全部打断。
    """
    if os.environ.get("DRAMA_ALLOW_MULTI") == "1":
        return
    argv = sys.argv[1:]
    if "--reload" in argv:
        return                      # reload 模式：父进程持有监听，子进程会再导入本模块
    if "--workers" in argv or any(a.startswith("--workers=") for a in argv):
        return                      # 多 worker：父进程先 bind 再 fork，子进程探测必然命中
    if int(os.environ.get("WEB_CONCURRENCY") or 1) > 1:
        return
    port = int(os.environ.get("UVICORN_PORT") or 8766)
    for i, a in enumerate(argv):
        if a == "--port" and i + 1 < len(argv):
            port = int(argv[i + 1])
        elif a.startswith("--port="):
            port = int(a.split("=", 1)[1])
    s = socket.socket()
    s.settimeout(0.4)
    try:
        s.connect(("127.0.0.1", port))
    except OSError:
        return
    finally:
        s.close()
    print(f"[startup] 端口 {port} 已有实例在监听 → 拒绝启动第二个后端"
          f"（并行跑请换端口，或用 DRAMA_ALLOW_MULTI=1 强制）", flush=True)
    os._exit(2)


_guard_single_instance()

from fastapi import FastAPI  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

from .api import router  # noqa: E402
from .config import BASE_DIR  # noqa: E402
from .db import init_db  # noqa: E402

init_db()

# 启动快照 + 「库空但磁盘有项目」自检（2026-12-07 库被旧版本覆盖事故的兜底）
from .db import snapshot_and_selfcheck  # noqa: E402

snapshot_and_selfcheck()

# 系统预置提示词模板（幂等写入）：全局 scope + 逐项目 scope 都要同步——
# 项目创建时会复制一份 project 级系统模板，只同步全局的话旧项目永远用旧措辞。
from .db import SessionLocal, Project  # noqa: E402
from .services.prompt_templates import seed_templates  # noqa: E402
from sqlalchemy import select as _sa_select  # noqa: E402

with SessionLocal() as _s:
    seed_templates(_s, project_id=None)
    for _p in _s.scalars(_sa_select(Project)).all():
        seed_templates(_s, project_id=_p.id)

# 僵尸任务收尸：进程重启后遗留的 running/pending 任务不可能再被执行（asyncio 任务
# 随旧进程消失）。这里不再一刀切标 failed——长任务（H3 单条 15-30 分钟）每次重启都
# 变成一条红色失败记录，队列里"失败进程一直出现"，但其中大部分只是被重启打断、
# 重跑一次就好的任务。改标 interrupted（前端灰色「已中断」+ 继续按钮），
# 用「继续」按原 params 重新派发；真正执行报错的任务仍走 failed。
from sqlalchemy import select as _select  # noqa: E402
from .db import TaskRecord, now as _now  # noqa: E402
import time as _time  # noqa: E402

# 【#384】本进程"出生时刻"：只收出生前就在跑的任务。
# 现场：同端口起了两份后端（旧父子只杀了子进程、父进程还在跑图），
# 新进程一 import 就无条件把 DB 里所有 running 标成「服务重启导致中断」，
# 把**另一个还活着的进程正在跑的**任务判成孤儿——59 条表情跑到 40/55 被腰斩，
# 而 GPU 上那条任务其实还在出图。判尸必须带时间窗：任务开始时间晚于本进程
# 启动时间的，一定不是"上个进程的残留"，不碰。
_BOOT_TS = _time.time()

with SessionLocal() as _s:
    _stale = [t for t in _s.scalars(_select(TaskRecord).where(
        TaskRecord.status.in_(["running", "pending"]))).all()
        if t.started_at is None or t.started_at.timestamp() < _BOOT_TS]
    for _t in _stale:
        _t.status = "interrupted"
        # 【#346】必须落 finished_at：前端与队列视图靠它判"这条是不是已经收尾"。
        # 只改 status 不写结束时间，卡片会一直显示"进行中"、进度停在中断时的
        # 百分比（P21 现场是 0.94），看起来像还在跑却又没进度——就是
        # "任务卡在 running 0.94 不落状态"的那半个原因。
        _t.finished_at = _now()
        # 重链有断点就直说从哪镜续，别让人以为要整条重来（#237）
        try:
            _p = json.loads(_t.params_json or "{}")
        except Exception:
            _p = {}
        _resume = _p.get("resume_idx") if _t.type == "rechain_from" else None
        _t.error = (f"服务重启导致中断，点「继续」将从 s{_resume} 续跑" if _resume
                    else "服务重启导致中断，点「继续」按原参数重跑")
    _s.commit()
# 上次进程有没有留下 running：有则 ComfyUI 队列里那些 prompt 一定没人认领，
# 启动后清一次（否则它们继续占 GPU，重启后的新任务排队等到超时）。
_had_stale = bool(_stale)

app = FastAPI(title="Drama Studio", version="0.2.0")
# #188 第一重边界：按 ?p= 校验单资源请求的归属（详见 scope_middleware 模块头）。
# 先注册它、后注册 CORS，CORS 才能在最外层给 404 也补上跨域头。
from .scope_middleware import ProjectScopeMiddleware  # noqa: E402
app.add_middleware(ProjectScopeMiddleware)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])
app.include_router(router)


async def _purge_comfy_orphans():
    """清掉上次进程留在 ComfyUI 队列里的孤儿 prompt（中断当前 + 删 pending）。"""
    from .adapters.comfyui_adapter import ComfyUIAdapter
    n = await ComfyUIAdapter().purge_queue()
    if n:
        print(f"[startup] 已清理 ComfyUI 孤儿 prompt {n} 条（上次进程崩溃/重启残留）")


@app.on_event("startup")
async def _capture_main_loop():
    # 登记主事件循环：export/stitch 等工作线程里的进度更新要经它投递 SSE
    from .scheduler import queue as _q
    loop = asyncio.get_running_loop()
    _q.set_main_loop(loop)

    # Windows 上客户端（浏览器刷新 / SSE 断开 / ComfyUI 断连）强关 socket 时，
    # proactor 的 _call_connection_lost 会抛 ConnectionResetError(WinError 10054)，
    # 落在 asyncio 默认异常处理器里 → 每断一次连接就在 err 日志刷 10 行 traceback，
    # 真正的报错全被埋掉。这类断连不是故障，直接吞掉，其余异常照旧走默认处理。
    def _quiet_disconnect(loop_, ctx):
        exc = ctx.get("exception")
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        loop_.default_exception_handler(ctx)

    loop.set_exception_handler(_quiet_disconnect)
    # 长任务兜底：running 但长时间无进度 → interrupted（防"假运行"堵住 GPU 锁）
    _q.spawn_bg(_q.watchdog())
    # ComfyUI 进程守护：H3 长采样把进程打崩后自动拉起（原 vbs 计划任务在本机起不来）
    from .adapters.comfy_supervisor import supervisor_loop
    _q.spawn_bg(supervisor_loop())
    # #300 研究雷达：启动后按需（距上次检索 ≥24h）自动检索一轮，之后每半小时看一次。
    # 纯 HTTP 拉取、不碰 GPU，失败只写日志，绝不阻塞启动。
    from .services import radar as _radar
    _q.spawn_bg(_radar.auto_loop())
    if _had_stale:
        _q.spawn_bg(_purge_comfy_orphans())
    # 【#369】集数卡补齐：老项目（这版之前拆解的集）没有片头/片尾卡，
    # 启动时静默补一遍（纯 PIL 绘制、单集 <0.2s、不动任何已生成产物）。
    def _seed_episode_cards():
        try:
            from .services import episode_cards
            with SessionLocal() as _db:
                n = episode_cards.ensure_all(_db)
            if n:
                print(f"[#369] 启动补卡：{n} 集已补片头/片尾集数卡", flush=True)
        except Exception as e:
            print(f"[#369] 启动补卡失败（不影响启动）：{type(e).__name__} {e}", flush=True)
    _q.spawn_bg(asyncio.to_thread(_seed_episode_cards))


@app.on_event("shutdown")
async def _stop_speech_workers():
    """收掉常驻语音子进程（ASR / Kitten），别让 python.exe 留在后台吃内存。"""
    from .services import asr_service, kitten_service
    for svc in (asr_service, kitten_service):
        try:
            await svc.shutdown()
        except Exception as e:                      # 关不掉不影响退出
            print(f"[shutdown] {svc.__name__} 关闭失败：{e}")


@app.get("/api/health")
def health():
    from .adapters.comfy_supervisor import snapshot
    return {"name": "Drama Studio API", "version": "0.2.0", "comfy": snapshot()}


# 【#306】前端发版后浏览器拿旧页面：
# `index.html` 没有任何缓存头，浏览器按启发式缓存一直用旧 HTML，里面写着旧的
# `index-<hash>.js`，于是"代码改了、页面没变"（实测：dist 已是 CYd0vjmT，
# 页面里跑的还是上一版 DBTTKGW9）。
# 规则：HTML 一律 no-cache 走协商；带内容哈希的 /assets/* 长缓存 immutable。
@app.middleware("http")
async def _static_cache_headers(request, call_next):
    resp = await call_next(request)
    ctype = resp.headers.get("content-type", "")
    if ctype.startswith("text/html"):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    elif request.url.path.startswith("/assets/"):
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp


# 前端构建产物（frontend/dist）静态托管；必须放在 /api 路由之后挂载，
# 且不能挡住后注册的 /api/health（根前缀 mount 会按注册顺序先匹配）。
_dist = BASE_DIR.parent / "frontend" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
