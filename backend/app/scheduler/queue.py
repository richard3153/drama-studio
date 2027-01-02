"""串行任务队列 + SSE 事件总线（低显存调度约束 1/2/6）。"""
import asyncio
import contextlib
import json
import os
import time
import traceback
from datetime import datetime, timedelta
from typing import Awaitable, Callable

from sqlalchemy import event, select, text

from ..db import SessionLocal, TaskRecord, task_to_dict, now

# SSE 订阅者集合（每个元素一个 asyncio.Queue）
_subscribers: set[asyncio.Queue] = set()
# 重模型互斥：同一时刻仅一个重任务（TTS/ASR/拼接等走 parallel 通道）
_heavy_lock = asyncio.Lock()
# 后台任务强引用集合：asyncio 事件循环只对 Task 持弱引用，
# 无引用任务会被 GC 中途销毁（asyncio 文档明确警告）——表现为任务跑着跑着悄悄消失，
# 且与页面刷新/内存抖动时机相关。所有 fire-and-forget 任务必须经 spawn_bg 持引用。
_bg_tasks: set[asyncio.Task] = set()
# 任务 id → 运行中的 asyncio.Task（取消运行中任务用）
_run_map: dict[int, asyncio.Task] = {}
# 主事件循环（启动时登记）：工作线程的进度更新经它投递回 SSE
_main_loop: asyncio.AbstractEventLoop | None = None
# 任务 id → 最后一次落库刷新时间（monotonic）：watchdog 判"假运行"用
_ticks: dict[int, float] = {}
# 正在等 _heavy_lock 的任务 id：排队是"正常在等"，不算假运行
_waiting: set[int] = set()
# 已派发、正在等锁的任务 id（按到达顺序）。队列**串行**执行：同一时刻只有一条真正
# 上 GPU，其余都在这里等。之前这些任务也被标成 running，队列里于是同时出现十几条
# "运行中"，看起来像并行跑；现在只有持锁那条是 running，排队的是 pending。
_queued_ids: list[int] = []
# 当前持 GPU 锁的任务 id：asyncio.Lock 不可重入，服务内部要再抢锁时必须先看这里
_gpu_holder: int | None = None
# 【#319】轻量（纯 CPU）通道：抠图/ASR 不占显卡，但都吃 CPU 核，三条 ONNX 抠图
# 同时跑会互相抢核反而更慢。上限默认 1，改成**运行时配置**（后台配置「任务队列」页，
# settings.yaml: queue.light_concurrency，取值 1–4），改完下一条任务派出即生效——
# 已在跑的不动，所以这里用"计数 + Condition"而不是 Semaphore（Semaphore 的容量
# 不能热改，重建会让持旧的 release 打到新的上，计数直接错乱）。
_light_running = 0
_light_cond: asyncio.Condition | None = None

# 环境类错误：ComfyUI 失联/超时/断连，重跑一次通常就好，不该在队列里留红色失败。
# 这类标 interrupted（灰「已中断」+ 继续按钮）；提示词/参数/代码类真错仍走 failed。
_ENV_ERR_HINTS = (
    "执行超时", "轮询连续失败", "ComfyUI 无响应", "ComfyUI 执行出错",
    "连不上 ComfyUI", "ComfyUI 未就绪", "提交 ComfyUI 超时",
    "All connection attempts failed", "ConnectError", "ConnectTimeout",
    "ReadTimeout", "ServerDisconnected", "Connection reset", "WinError 10054",
    "离线",
)


def spawn_bg(coro) -> asyncio.Task:
    """fire-and-forget 派发：强引用防 GC 中途销毁，完成自动清引用。"""
    t = asyncio.create_task(coro)
    _bg_tasks.add(t)
    t.add_done_callback(_bg_tasks.discard)
    return t


def register_runner(task_id: int, at: asyncio.Task):
    """登记任务执行协程，供 cancel 按 task_id 定位；结束自动摘除。"""
    _run_map[task_id] = at
    at.add_done_callback(lambda _: _run_map.pop(task_id, None))


def cancel_running(task_id: int) -> bool:
    """取消运行中（含排队等锁）任务的执行协程；没有在跑的返回 False。"""
    at = _run_map.get(task_id)
    if at is not None and not at.done():
        at.cancel()
        return True
    return False


def is_waiting(task_id: int) -> bool:
    """任务是否在等 _heavy_lock（已派发但还没上 GPU）——排队态可暂停。"""
    return task_id in _waiting


def gpu_guard(task_id: int | None = None):
    """给"轻量任务里偶尔要用一下 GPU"的地方用（如 CPU 抠图失败退回 BiRefNet）。

    轻量任务（asr_align / engine=cpu 的 cutout）不拿这把锁就开跑，是为了不排在
    几十分钟的 i2v 后面；但真要用 GPU 时必须回来排队，否则 8G 卡会 OOM。

    asyncio.Lock 不可重入：重任务本体已经在 run_task 里持锁，服务内部再抢一次会
    永久自锁，所以传 task_id 时若发现锁就在该任务手里，直接放行（空守卫）。
    """
    return _gpu_guard_ctx(task_id)


def gpu_busy() -> bool:
    """显卡现在是否被别人占着（锁被持或已有重任务在排队）。

    `engine=auto` 的抠图靠它二选一：空闲就上 BiRefNet（边缘更细），忙就走 CPU 通道。
    """
    return _heavy_lock.locked() or bool(_queued_ids)


def gpu_busy_for(task_id: int | None) -> bool:
    """同 gpu_busy，但"锁在我自己手里"不算忙（重任务本体要判该不该用 GPU）。"""
    if task_id is not None and _gpu_holder == task_id:
        return False
    return gpu_busy()


# ---------------------------------------------------------------- GPU 任务判定（#326）
# 【#326】"要不要拿显卡串行锁"从此集中在队列这一层判，不再由调用方各自传 heavy。
# 现场（P18 收尾）：手工逐镜派发 5 条 shot_video，3 条被判 interrupted——同一个
# 8G 卡上两条 i2v 同时提交，ComfyUI 在模型之间反复换页，两边一起超时。队列里
# 明明有 _heavy_lock，但它是**按调用方传的 heavy 决定要不要拿锁**的；任何新增
# 的派发点（预览、脚本修正、同步接口）忘了传，就成了"并行上卡"。
# 现在改成白名单 + 只升不降：白名单里的类型一律拿锁，调用方传 heavy=False 也无效。
_GPU_TYPES = frozenset({
    # 资产生图 / 修图 / 超分
    "portrait", "asset", "asset_compose", "asset_board", "ref_redraw",
    "character_wardrobe", "character_library",
    "upscale", "upscale_shot", "upscale_shots", "polish", "text_edit",
    # 剧本/拆解（Ollama 也在显卡上）
    "outline", "continue_outline", "script", "breakdown", "refine",
    "rebuild_slots", "scene_anchor",
    # 【#395】多图串分镜（视觉模型 + 文本模型，都在显卡上）
    "outline_images",
    # 【B1/B3】服装拆解卡只走 LLM（也算 GPU，Ollama 在显卡上）；环绕验收走 Qwen-Edit
    "costume_cards", "orbit_check",
    # 首帧 / 质检 / 3D 预演
    "shot_frame", "shot_qc", "episode_qc", "previz3d", "camera_rig",
    # 【#361】合成图（角色+场景+道具 → 一张基准图，首帧的 img2img 底图）
    "shot_plate", "batch_plates",
    # 【#364】三空景定标 / 局部精修（都要上卡）
    "scene_angles", "shot_retouch",
    "character_white_mesh", "character_layered_mesh", "character_blender_mesh",
    "character_mpfb_body",
    # 视频 / 配音
    "shot_video", "shot_talk", "shot_chain", "shot_extend", "grid9", "tts",
    # 批量编排（内部还要再派发上面这些）
    "batch_frames", "batch_transitions", "batch_videos", "rechain_from", "full_pipeline",
    # 【#424】资产批量生成后的顺带补齐（衣橱 + 锚点库，内部逐个调上卡函数）
    "asset_extras",
})


def is_gpu_task(type_: str, params: dict | None = None) -> bool:
    """这个任务要不要占显卡（=要不要拿全局串行锁）。"""
    tp = str(type_ or "")
    if tp in _GPU_TYPES:
        return True
    # 抠图是双通道：engine=cpu 不占卡；auto/其它按 GPU 算（要用 BiRefNet 兜底）
    if tp == "cutout":
        return str((params or {}).get("engine") or "auto").lower() != "cpu"
    return False


# 同一目标的同类型任务只跑一条：两条都跑完会互相覆盖产物，而且排队白等几十分钟。
_DEDUP_KEYS = ("shot_id", "episode_id", "character_id", "scene_id", "prop_id",
               "asset_id", "entity_id")
_active_targets: dict[tuple[str, int], int] = {}

# 【#346】本进程启动时刻（wall clock）：判"这条 running 是上个进程留下的骨头"的硬界。
# 比时间窗口靠谱——本进程启动前创建的任务不可能是本进程派的，无论它创建多久。
_BOOT_WALL = datetime.now()

# pending 却既不在队列里、也没有心跳：超过这么多分钟就当成派发流程中途崩掉的骨头。
# 给 15 分钟是因为正常派发是毫秒级的，批处理子任务也是立刻派发，等不到这么久。
_STALE_PENDING_MIN = 15


def _target_key(t: TaskRecord) -> tuple[str, int] | None:
    """同目标判定键。

    #327 修正：`asset` / `asset_compose` 这类任务的主键参数只是 **表内 id**，
    而 scene 9 / prop 9 / character 9 是三张表各自的 9。旧实现只用 (type, id)，
    P19 实测把「道具·碎玉(prop_id=9)」判成「场景·锁妖井边(scene_id=9)」的重复，
    直接 cancelled —— 结果那个道具永远没有设计图，首帧只能凭空捏一块玉。
    实体类型必须进键。
    """
    try:
        p = json.loads(t.params_json or "{}")
    except Exception:
        return None
    kind = str(p.get("entity_type") or p.get("role") or "").strip()
    # 【#381】锚点库一条任务只出一类（lib=action/expression/accessory），三类共用
    # 同一个 character_id。不把 lib 拼进键，连派三类会被判成"同一目标重复"，
    # 后两条直接 cancelled —— 实测 2543/2544 就是这么被吞的。
    sub = str(p.get("lib") or "").strip()
    # 【#382】公式表情（lib=expr_lib）同类不同批：一条任务出 1–N 条公式，两批 custom 不同
    # 却共用 lib，只按 lib 去重会把第二批当重复吞掉。把条目 key 一起拼进键。
    if sub == "expr_lib":
        try:
            _cs = p.get("custom") or []
            sub += ":" + ",".join(sorted(str(c.get("key") or "") for c in _cs
                                         if isinstance(c, dict)))
        except Exception:
            pass
    for k in _DEDUP_KEYS:
        if p.get(k):
            try:
                key = f"{t.type}:{kind}" if kind else str(t.type)
                if sub:
                    key = f"{key}:{sub}"
                return (key, int(p[k]))
            except (TypeError, ValueError):
                return None
    return None


def _is_alive(other: TaskRecord) -> bool:
    """【#346】这条任务在本进程里**真的还在跑**吗（而不是 DB 里挂着一个死状态）。

    旧实现（#326）只看 `other.status in ("running", "pending")`，于是：
    上个进程被杀 → DB 里留下一条 `running` → 重启后它不可能再被执行，
    但去重照样把它当"还活着"，同一目标的新任务被 `cancelled` 成
    「已合并：同一目标的任务 #A 在跑/排队中」——P21 s20 第七轮就是这么被吞的
    （前端只看到"已合并"，而那条 A 其实早死了）。

    判活的依据必须是**本进程的运行时痕迹**，不是 DB 里的 status：

    - 持卡 `_gpu_holder` / 在排 `_queued_ids` / 等锁 `_waiting` → 真活着；
    - `_ticks` 有心跳（每次 `_set` 刷新）→ 本进程碰过它，status 可信；
    - `paused` → 用户主动暂停，进度在 DB 里、点「继续」能接着跑，仍算占位；
    - 以上都没有，且 `created_at` 早于本进程启动 → **一定是上个进程的骨头**；
    - 都没有但就是本进程刚创建的（派发窗口期，毫秒级）→ 给个短窗口容忍。
    """
    if other.status == "paused":
        return True
    if other.id == _gpu_holder or other.id in _queued_ids or other.id in _waiting:
        return True
    # 【#367】先把"上个进程留下的骨头"判死，再看心跳：
    # 旧顺序是先看 `_ticks`，而 watchdog 会给库里所有 running 的陌生任务补一笔心跳
    # （它以为那是"本进程刚派发"），于是上个进程的死任务被盖上"活着"的章，
    # 同目标新任务永远被判「已合并」——P25 s2 就是这样一条也发不出去。
    try:
        created = other.created_at or datetime.now()
        if created < _BOOT_WALL:
            return False                      # 上个进程创建的：不可能还在跑
    except Exception:
        pass
    if other.id in _ticks:
        return True
    try:
        created = other.created_at or datetime.now()
        return (datetime.now() - created) < timedelta(minutes=_STALE_PENDING_MIN)
    except Exception:
        return True                           # 判不了就别误杀，宁可挡一次


def _dedup_conflict(db, t: TaskRecord, key: tuple[str, int]) -> TaskRecord | None:
    """同一目标已有**真活着**的同类型任务 → 返回那条（本条不重复执行）。

    登记表是进程内内存表：进程重启后为空；登记项对应任务若已结束
    （done/failed/cancelled/interrupted）视为过期，直接清掉。
    【#346】DB 里挂着 running/pending 但本进程没有运行时痕迹的（重启残留），
    就地纠偏成 interrupted 再放行——否则死任务会把新任务永久关在门外。
    """
    other_id = _active_targets.get(key)
    if not other_id or other_id == t.id:
        return None
    other = db.get(TaskRecord, int(other_id))
    if other is not None and other.status in ("running", "pending", "paused"):
        if _is_alive(other):
            return other
        # 假活：DB 挂着运行态，本进程却没有任何痕迹 → 就地纠正，别让它当门神
        if other.status in ("running", "pending"):
            try:
                other.status = "interrupted"
                other.error = ("上个进程留下的残留任务（库里挂着运行态，本进程已无心跳），"
                               "已自动标为中断；如需继续请点「继续」")
                other.finished_at = now()
                db.commit()
                print(f"[dedup] 任务 #{other.id} 是上个进程的残留（running→interrupted），"
                      f"不阻挡同目标新任务 #{t.id}")
            except Exception:
                db.rollback()
    _active_targets.pop(key, None)
    return None


def gpu_queue_status() -> dict:
    """队列快照（面板/排查用）：谁在持卡、排了几条、排的是哪些任务。

    `external` 是【#429m】的跨进程锁：别的进程（手工探针/回填脚本）正在占卡时，
    这里能看到它是谁、占了多久——本进程的任务会被它挡在提交之前，
    面板上必须说清"不是卡死，是在等外面那个进程"。
    """
    try:
        from . import gpu_lockfile as _GL
        ext = _GL.peek()
        if ext and ext.get("pid") == os.getpid():
            ext = None                      # 自己持的锁在 adapter 闸门那边已经体现
        elif ext:
            ext = {**ext, "age_s": round(_GL.holder_age(), 1)}
    except Exception:
        ext = None
    return {"holder": _gpu_holder, "queued": list(_queued_ids),
            "queued_count": len(_queued_ids), "busy": gpu_busy() or bool(ext),
            "light_running": _light_running, "light_limit": light_limit(),
            "external": ext}


def _set_holder(task_id: int | None):
    """登记/清空 GPU 锁持有者（run_task 持锁期间用，供 gpu_guard 判重入）。"""
    global _gpu_holder
    _gpu_holder = task_id


# ---------- 轻量（CPU）通道闸门 ----------
LIGHT_MIN, LIGHT_MAX = 1, 4


def light_limit() -> int:
    """CPU 通道并发上限（后台配置可改，1–4；读不到就用 1）。

    每次派发读一次 settings（几 KB yaml，单次任务开销可忽略），所以改完不用重启。
    """
    try:
        from .. import settings as S
        n = int((S.load().get("queue") or {}).get("light_concurrency") or 1)
    except Exception:
        n = 1
    return max(LIGHT_MIN, min(LIGHT_MAX, n))


def light_running() -> int:
    """当前真在跑的轻量任务数（面板展示用）。"""
    return _light_running


def _light_gate() -> asyncio.Condition:
    global _light_cond
    if _light_cond is None:
        _light_cond = asyncio.Condition()
    return _light_cond


@contextlib.asynccontextmanager
async def light_slot():
    """占一个 CPU 通道位；满了就等。

    上限是热改的（后台配置），而调高上限时没人会 notify 在等的协程——所以这里用
    2 s 超时轮询复查，改完最多 2 s 就有空位被用上，不用重启后端。
    """
    global _light_running
    cond = _light_gate()
    async with cond:
        while _light_running >= light_limit():
            try:
                await asyncio.wait_for(cond.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
        _light_running += 1
    try:
        yield
    finally:
        async with cond:
            _light_running -= 1
            cond.notify_all()


@contextlib.asynccontextmanager
async def _gpu_guard_ctx(task_id: int | None):
    global _gpu_holder
    if task_id is not None and _gpu_holder == task_id:
        yield
        return
    async with _heavy_lock:
        prev = _gpu_holder
        _gpu_holder = task_id
        try:
            yield
        finally:
            _gpu_holder = prev


async def publish(event: str, data: dict):
    msg = json.dumps({"event": event, **data}, ensure_ascii=False)
    for q in list(_subscribers):
        try:
            q.put_nowait(msg)
        except Exception:
            _subscribers.discard(q)


def subscribe() -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=1000)
    _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue):
    _subscribers.discard(q)


def infer_project_id(db, params: dict) -> int | None:
    """从任务参数推断所属项目（老任务只写 episode_id/shot_id/asset_id，没写 project_id）。

    删项目要按"项目实际拥有哪些实体"清任务，光看 params["project_id"] 会漏掉一大片
    （实测 162 条任务里 139 条没有 project_id），漏掉的"继续"一跑就会把数据写进已删项目。
    """
    p = params or {}
    if p.get("project_id"):
        try:
            return int(p["project_id"])
        except (TypeError, ValueError):
            return None
    try:
        from ..db import AssetImage, Character, Episode, Prop, Scene, Shot
        for key, model in (("episode_id", Episode), ("shot_id", Shot),
                           ("character_id", Character), ("scene_id", Scene),
                           ("prop_id", Prop), ("asset_id", AssetImage)):
            if p.get(key):
                row = db.get(model, int(p[key]))
                if row is not None and getattr(row, "project_id", None):
                    return int(row.project_id)
            # 批量任务写的是复数列表（episode_ids/asset_ids…），取第一个能解析的
            lst = p.get(key.replace("_id", "_ids"))
            if isinstance(lst, list):
                for one in lst[:5]:
                    try:
                        row = db.get(model, int(one))
                    except (TypeError, ValueError):
                        continue
                    if row is not None and getattr(row, "project_id", None):
                        return int(row.project_id)
    except Exception:
        return None
    return None


def task_target_error(db, params: dict, project_id: int | None) -> str:
    """执行前的"引用对象还在不在/是不是本项目"闸门。

    主键会复用（SQLite 删掉最大行后插入拿到同一个 id）：一条指向旧项目镜头的任务
    如果残留下来再点「继续」，会把图/视频写进**另一个项目**同号的新镜头里。
    这里按任务所属项目校验，引用对象不属于它就直接拒跑，宁可报错也不串数据。
    """
    p = params or {}
    try:
        from ..db import AssetImage, Character, Episode, Prop, Scene, Shot
        for key, model, label in (("episode_id", Episode, "集"),
                                  ("shot_id", Shot, "镜头"),
                                  ("character_id", Character, "角色"),
                                  ("scene_id", Scene, "场景"),
                                  ("prop_id", Prop, "道具"),
                                  ("asset_id", AssetImage, "图片")):
            if not p.get(key):
                continue
            try:
                row = db.get(model, int(p[key]))
            except (TypeError, ValueError):
                continue
            if row is None:
                return (f"任务引用的{label} #{p[key]} 已不存在（它所属的项目可能已被删除），"
                        "请回到页面上重新发起")
            owner = getattr(row, "project_id", None)
            if project_id and owner is not None and int(owner) != int(project_id):
                return (f"任务引用的{label} #{p[key]} 属于另一个项目（id={owner}），"
                        "已拒绝执行，避免把产物写到别的项目里")
    except Exception:
        return ""
    return ""


# ---------- 任务落库兜底：自动补 project_id 与 idx 快照（#189） ----------
# 现场：库里 82 条任务有 72 条 `project_id` 为 NULL。原因是创建任务有两个入口——
# `create_task()`（会 infer project_id + 补 episode_idx/shot_idx 快照）和
# `api.py` 里 12 处直接 `TaskRecord(type=..., params_json=...)` 构造（什么都不填）。
# 直接构造那批把三件事一起漏了：
#   1) 删项目时清不掉残留任务，任务被点「继续」就往已删项目（id 复用后的新项目）写产物；
#   2) `/tasks` 列表没法按项目过滤，项目隔离在任务层是漏的；
#   3) 前端任务标题的"第N集 / 第N镜"全靠快照，没快照就退回按主键猜（出现过标题第21集
#      实跑 id=21 的第1集）。
# 与其逐个补 12 个构造点（以后新加的还会漏），在 ORM 层兜一次：插入前若 project_id 为空，
# 按 params 里的实体 id 反查归属，顺手补齐 idx 快照。用 mapper 级 before_insert +
# connection 直发 SQL，不走 session，因此不会触发 autoflush 递归。
# (params 里的键, 表名, 要补的快照键, 快照取值用的列)
_TASK_LOOKUPS = (
    ("shot_id", "shots", "shot_idx", "idx"),
    ("episode_id", "episodes", "episode_idx", "idx"),
    ("character_id", "characters", None, None),
    ("scene_id", "scenes", None, None),
    ("prop_id", "props", None, None),
    ("asset_id", "asset_images", None, None),
    # 别名：连贯性/转场类任务用 from_/to_ 前缀；泛型实体写在 entity_type + entity_id 里
    ("from_shot_id", "shots", None, None),
    ("to_shot_id", "shots", None, None),
)
_TASK_ENTITY_TABLES = {
    "character": "characters", "characters": "characters",
    "scene": "scenes", "scenes": "scenes",
    "prop": "props", "props": "props",
    "shot": "shots", "shots": "shots",
    "episode": "episodes", "episodes": "episodes",
}


@event.listens_for(TaskRecord, "before_insert")
def _fill_task_scope(mapper, connection, target):
    try:
        params = json.loads(target.params_json or "{}")
        if not isinstance(params, dict):
            return
    except Exception:
        return
    dirty = False
    for key, table, snap, srccol in _TASK_LOOKUPS:
        raw = params.get(key)
        if not raw:
            continue
        try:
            oid = int(raw)
        except (TypeError, ValueError):
            continue
        row = connection.execute(
            text(f"SELECT project_id, {srccol or 'project_id'} FROM {table} WHERE id = :i"),
            {"i": oid}).first()
        if row is None:
            continue
        if target.project_id is None and row[0]:
            target.project_id = int(row[0])
        if snap and params.get(snap) is None and row[1] is not None:
            params[snap] = row[1]
            dirty = True
        if target.project_id is not None and (snap is None or params.get(snap) is not None):
            break                           # 归属已定、快照也不用补，不必再看后面
    # 泛型实体：{"entity_type": "prop", "entity_id": 9}（rebuild_slots 等用这种写法）
    if target.project_id is None and params.get("entity_id") and params.get("entity_type"):
        tbl = _TASK_ENTITY_TABLES.get(str(params["entity_type"]).lower())
        if tbl:
            try:
                row = connection.execute(
                    text(f"SELECT project_id FROM {tbl} WHERE id = :i"),
                    {"i": int(params["entity_id"])}).first()
            except (TypeError, ValueError):
                row = None
            if row is not None and row[0]:
                target.project_id = int(row[0])
    if dirty:
        target.params_json = json.dumps(params, ensure_ascii=False)


def create_task(db, type_: str, params: dict, model_key: str = "", vram_gb: float = 0.0) -> TaskRecord:
    params = dict(params or {})
    # 任务标题要显示「第N集 / 第N镜」，但 params 里存的是 DB 主键 id，两者差得很远
    # （出现过标题「第21集向后重链」其实跑的是 id=21 的第1集）。这里统一补一份 idx 快照。
    if params.get("episode_id") and "episode_idx" not in params:
        try:
            from ..db import Episode
            ep = db.get(Episode, int(params["episode_id"]))
            if ep is not None:
                params["episode_idx"] = ep.idx
        except Exception:
            pass
    if params.get("shot_id") and "shot_idx" not in params:
        try:
            from ..db import Shot
            sh = db.get(Shot, int(params["shot_id"]))
            if sh is not None:
                params["shot_idx"] = sh.idx
        except Exception:
            pass
    t = TaskRecord(type=type_, params_json=json.dumps(params, ensure_ascii=False),
                   model_key=model_key, vram_gb=vram_gb,
                   project_id=infer_project_id(db, params))
    db.add(t)
    db.commit()
    db.refresh(t)
    return t


def _set(db, t: TaskRecord, **fields):
    for k, v in fields.items():
        setattr(t, k, v)
    db.commit()
    db.refresh(t)
    _ticks[t.id] = time.monotonic()


async def _refresh_queue_stages(db):
    """【#320】排位文案刷新：`前面还有 N 条` 原来是入队那一刻算的，跑着不更新——
    P17 实测：1900 跑完时待办里仍写「前面还有 3 条」，看着像卡住。队首让位时重算一遍并发推送。"""
    ids = list(_queued_ids)
    for i, tid in enumerate(ids):
        try:
            t = db.get(TaskRecord, int(tid))
        except Exception:
            t = None
        if not t or t.status != "pending":
            continue
        stage = f"排队中：前面还有 {i + 1} 条在等 GPU"
        if (t.stage or "") == stage:
            continue
        _set(db, t, status="pending", stage=stage)
        try:
            await publish("task_update", {"task": task_to_dict(t)})
        except Exception:
            pass


async def run_task(db, t: TaskRecord, fn: Callable[[], Awaitable[dict]],
                   *, heavy: bool = True):
    """执行任务并全程推送 SSE 进度；heavy 任务持互斥锁保证 GPU 串行。

    暂停语义：排队期间（等锁前/等锁中）状态被标 paused → 拿到锁后直接让位不执行，
    等待「继续」重新派发；已进入 GPU 推理的任务不支持暂停（只能取消）。
    """
    if t.status in ("paused", "cancelled"):   # 派发前已被暂停/取消：不启动
        await publish("task_update", {"task": task_to_dict(t)})
        return
    # 【#326】只升不降：白名单里的 GPU 类型必须持串行锁，调用方传 heavy=False 不作数。
    # 这样"逐镜手工并发"与"新加的派发点忘传 heavy"都不会再在 8G 卡上撞车。
    _tkey: tuple[str, int] | None = None
    if not heavy:
        try:
            _p = json.loads(t.params_json or "{}")
        except Exception:
            _p = {}
        if is_gpu_task(t.type, _p):
            heavy = True
    # 【#326】同目标去重：同一镜头的同类型任务已有在跑/排队的，本条直接收掉，
    # 否则两条都会跑完、先后覆盖同一份产物，前面那条的等待纯属白烧。
    _tkey = _target_key(t)
    if _tkey is not None:
        _other = _dedup_conflict(db, t, _tkey)
        if _other is not None:
            # 【#346】paused 的占位要说清"你得先去处理那条"，否则用户只看到
            # 「已合并」却找不到是谁在占位（暂停的任务在列表里是灰的，很容易漏）。
            if _other.status == "paused":
                _why = f"同一目标的任务 #{_other.id} 处于暂停状态，请先「继续」或取消它"
            else:
                _why = f"已合并：同一目标的任务 #{_other.id} 在跑/排队中"
            _set(db, t, status="cancelled", finished_at=now(),
                 stage=_why,
                 error=(f"同一目标已有任务 #{_other.id}（{_other.status}），"
                        "本条不重复执行，避免两条同时写同一个产物"))
            await publish("task_update", {"task": task_to_dict(t)})
            return
        _active_targets[_tkey] = t.id
    # 【串行闸门】同一时刻只允许一条任务真正执行，其余全是"排队中"。
    # 判断与登记之间没有 await，单线程事件循环下是原子的（不会被另一条抢进来）。
    queued_behind = bool(heavy and (_heavy_lock.locked() or _queued_ids))
    if queued_behind:
        _queued_ids.append(t.id)
        # 排队不写 started_at（它还没开始），状态用 pending——前端已有「排队中」文案，
        # 队列视图因此只会看到一条 running，其余都是 pending，不再像并行跑。
        _set(db, t, status="pending",
             stage=f"排队中：前面还有 {len(_queued_ids)} 条在等 GPU")
    else:
        _set(db, t, status="running", started_at=now())
    await publish("task_update", {"task": task_to_dict(t)})
    try:
        if heavy:
            # 【#134】等锁期间登记到 _waiting：watchdog 只杀"没有任何进度刷新的假运行"，
            # 排队中的任务本来就该一动不动，不能被当成假运行标 interrupted 再 cancel
            # （现场：#518 重链跑 1-2 小时占着锁，#519 全程零进度排队 → 90 分钟后被误杀）。
            _waiting.add(t.id)
            try:
                async with _heavy_lock:
                    _set_holder(t.id)
                    if t.id in _queued_ids:
                        _queued_ids.remove(t.id)
                    if t.status == "paused":      # 排队期间被暂停：持锁即让位
                        await publish("task_update", {"task": task_to_dict(t)})
                        return
                    if queued_behind:
                        # 真正拿到 GPU：这一刻才转 running、写 started_at。
                        _set(db, t, status="running", started_at=now())
                        update_progress(db, t, t.progress or 0.0, "开始执行（已拿到 GPU）")
                    await _refresh_queue_stages(db)
                    result = await fn()
            finally:
                _waiting.discard(t.id)
                _set_holder(None)
                if t.id in _queued_ids:
                    _queued_ids.remove(t.id)
        else:
            # 【#319】轻量（纯 CPU）通道：并发上限来自后台配置（默认 1）。满了就
            # 排一列，状态用 pending + 说清"CPU 通道占满"，避免多枚 ONNX 抢同一批核。
            light_cap = light_limit()
            light_wait = _light_running >= light_cap
            if light_wait:
                _set(db, t, status="pending",
                     stage=f"排队中：CPU 通道占满（并发上限 {light_cap}）")
                await publish("task_update", {"task": task_to_dict(t)})
            async with light_slot():
                if t.status in ("paused", "cancelled"):
                    await publish("task_update", {"task": task_to_dict(t)})
                    return
                if light_wait:
                    _set(db, t, status="running", started_at=now())
                    update_progress(db, t, t.progress or 0.0, "开始执行（CPU 通道）")
                result = await fn()
        # 【#360】成功收尾要清掉 error：任务失败/中断后点「继续」重跑成功时，
        # 旧错误串会一直挂在记录上（列表显示「已完成」+ 一段报错），误导排查。
        _set(db, t, status="done", progress=1.0, error="",
             result_json=json.dumps(result, ensure_ascii=False),
             finished_at=now())
        await publish("task_update", {"task": task_to_dict(t)})
        return result
    except asyncio.CancelledError:
        db.rollback()  # 丢弃 fn() 留下的半截事务，防止标状态时把未完成的删除/写入一并提交
        db.refresh(t)
        if t.status not in ("paused", "interrupted"):
            # 排队等锁的任务被「暂停」时走 cancel 协程收尾——此时保留 paused，
            # 不被覆写成 cancelled（否则「继续」按钮消失，暂停语义失效）。
            # 被 watchdog 判「假运行」时它已写好 interrupted（带原因、可继续），
            # 这里也不能覆写成 cancelled，否则用户拿不到原因也点不了「继续」。
            _set(db, t, status="cancelled", finished_at=now())
        await publish("task_update", {"task": task_to_dict(t)})
        raise
    except Exception as e:
        db.rollback()  # 闭环保护：任务失败必须回滚半截事务，否则异常前的删除会被下面 commit 提交掉
        msg = str(e)
        # 环境类（ComfyUI 超时/失联/断连）标 interrupted：可「继续」按原参数重跑，
        # 不在队列里留一堆红色失败；真错（提示词/参数/代码）仍标 failed。
        env_like = any(h in msg for h in _ENV_ERR_HINTS)
        if env_like:
            _set(db, t, status="interrupted",
                 error=f"环境中断：{msg}（点「继续」按原参数重跑）",
                 finished_at=now())
        else:
            _set(db, t, status="failed", error=f"{msg}\n{traceback.format_exc()[-1500:]}",
                 finished_at=now())
        await publish("task_update", {"task": task_to_dict(t)})
    finally:
        # 任务收尾：摘掉心跳记录与等锁登记，避免 _ticks 无限增长（任务 id 复用后
        # 残留的旧时间戳还会让下一轮 watchdog 误判）
        _waiting.discard(t.id)
        _ticks.pop(t.id, None)
        # 【#367】任务非正常收尾时，ComfyUI 那边可能还在画这条任务提交的 prompt
        # （取消/中断只撤了本进程的协程，ComfyUI 不认）。孤儿 prompt 会继续占 5-10
        # 分钟 GPU，排在后面的任务全被它堵着，而 /queue 里只看到"running=1"、
        # output 目录却一直没有新文件——很容易被误判成"卡死"。
        # GPU 锁是串行的（同一时刻只有一条任务持卡），所以这里整队清一次是安全的。
        if t.status != "done" and heavy:
            try:
                from ..adapters.comfyui_adapter import ComfyUIAdapter
                _n = await ComfyUIAdapter().purge_queue()
                if _n:
                    print(f"[#367] 任务 #{t.id} 异常收尾，已清 ComfyUI 孤儿 prompt {_n} 条")
            except Exception:
                pass
        # 【#326】同目标登记同样要清，否则镜头重跑会永远被判"已有一条在跑"
        if _tkey is not None and _active_targets.get(_tkey) == t.id:
            _active_targets.pop(_tkey, None)


_SCOPE_ATTR = "_progress_scope"


def push_progress_scope(t: TaskRecord, base: float, span: float, label: str = ""):
    """【#121】给任务挂一个"外层进度区间"，压住内层子任务的 0–1 进度。

    问题现场：一键全流程的编排进度（如 12 个镜头各占 1/12）被内层
    `generate_shot_video` 的 `update_progress(db, t, 0.3, "vid_h3_turbo 推理中…")`
    直接覆盖——外层进度条永远停在 30%，一路到成片都看不出推进。
    现在外层在 await 子步骤前推入 `(base, span, label)`，`update_progress`
    检测到区间就把内层进度映射成 `base + span * p`，stage 前缀拼外层标签；
    只增不减，避免子步骤之间来回跳。多层嵌套时按栈串（内层 span 乘在外层上）。
    """
    prev = getattr(t, _SCOPE_ATTR, None)
    setattr(t, _SCOPE_ATTR, (float(base), float(span), label or "", prev))
    return prev


def pop_progress_scope(t: TaskRecord, prev):
    """撤掉外层进度区间，恢复上一层（无外层则直接删属性）。"""
    if prev is None:
        try:
            delattr(t, _SCOPE_ATTR)
        except AttributeError:
            pass
    else:
        setattr(t, _SCOPE_ATTR, prev)


def update_progress(db, t: TaskRecord, progress: float, stage: str = ""):
    p = max(0.0, min(1.0, progress))
    scope = getattr(t, _SCOPE_ATTR, None)
    if scope is not None:
        base, span, label, _prev = scope
        # 嵌套：从最内层往外逐层映射（每层的 base/span 都用外一层的 0–1 坐标）
        layers = []
        node = scope
        while node is not None:
            layers.append(node)
            node = node[3]
        for b, s, _lb, _ in layers:   # layers 顺序即内→外
            p = b + s * p
        # 外层标签（最外层优先，多个拼起来）+ 内层文案
        labels = [lb for _b, _s, lb, _ in reversed(layers) if lb]
        if labels and stage:
            stage = " · ".join(labels + [stage])
        elif labels:
            stage = " · ".join(labels)
        # 区间内只增不减（子步骤 start/finish 会各推一次，不能倒退）
        p = max(p, float(getattr(t, "progress", 0.0) or 0.0))
    _set(db, t, progress=max(0.0, min(1.0, p)), stage=stage)
    # 进度实时推送：任务开始/结束之外，中途 stage/百分比也推给 SSE 订阅者。
    # 大部分调用方在 async 上下文（直接 create_task 投递）；stitch/export 等在
    # 工作线程里跑（无 running loop），投递回启动时登记的主循环。
    d = task_to_dict(t)
    try:
        loop = asyncio.get_running_loop()
        loop.create_task(publish("task_update", {"task": d}))
    except RuntimeError:
        if _main_loop is not None and _main_loop.is_running():
            asyncio.run_coroutine_threadsafe(publish("task_update", {"task": d}),
                                             _main_loop)


def set_main_loop(loop: asyncio.AbstractEventLoop):
    """启动时登记主事件循环（供工作线程里的进度更新投递 SSE）。"""
    global _main_loop
    _main_loop = loop


async def watchdog(interval: float = 60.0, idle_limit: float = 5400.0):
    """长任务兜底：状态还挂在 running、但长时间没有任何进度刷新的任务 → interrupted。

    8G 上 H3 单条视频 15-30 分钟、一集重链一两个小时，所以阈值给 90 分钟。
    真正要收的是"假运行"：adapter 已经超时放弃、DB 状态却还是 running，占着
    _heavy_lock 让后面所有任务排队等锁 —— 前端看到的就是进度一动不动、一直"推理中"。
    """
    while True:
        await asyncio.sleep(interval)
        try:
            with SessionLocal() as db:
                rows = db.scalars(
                    select(TaskRecord).where(TaskRecord.status == "running")).all()
                for t in rows:
                    if t.id in _waiting:
                        # 在等 _heavy_lock：队列串行执行，等一两个小时是正常的
                        # （前面那条长任务自己会被 _ticks 盯着）。不算假运行。
                        _ticks[t.id] = time.monotonic()
                        continue
                    # 【#367】上个进程留下的 running：本进程根本没有这条任务的执行体，
                    # 必须立刻收尸。以前这里会先给它补一笔心跳，等于把尸体判成活人，
                    # 同目标的新任务被去重挡在门外（P25 s2 卡了两轮）。
                    try:
                        _born = t.created_at
                        if _born is not None and _born < _BOOT_WALL:
                            t.status = "interrupted"
                            t.error = ("上个进程遗留的运行态（本进程无执行体），已自动标为中断；"
                                       "点「继续」按原参数重跑")
                            t.finished_at = now()
                            db.commit()
                            _ticks.pop(t.id, None)
                            await publish("task_update", {"task": task_to_dict(t)})
                            continue
                    except Exception:
                        pass
                    last = _ticks.get(t.id)
                    if last is None:          # 刚启动/刚派发，先记一笔不误杀
                        _ticks[t.id] = time.monotonic()
                        continue
                    if time.monotonic() - last <= idle_limit:
                        continue
                    t.status = "interrupted"
                    t.error = (f"超过 {int(idle_limit // 60)} 分钟没有任何进度"
                               f"（最后的阶段：{t.stage or '无'}），点「继续」按原参数重跑")
                    t.finished_at = now()
                    db.commit()
                    _ticks.pop(t.id, None)
                    await publish("task_update", {"task": task_to_dict(t)})
                    cancel_running(t.id)
        except Exception:
            pass
