"""M4/M5 批量编排服务：一键把本集所有镜头推到成片。

核心原则（闭环）：
- 幂等：单镜已有产物（文件存在）直接跳过 → 任务中断后重跑等于断点续跑；
- 不中断：单镜失败记录进 failed 列表继续下一镜，最后汇总；
- 复用：直接 await 单镜生成函数（generate_shot_frame / generate_shot_video），
  它们不持 heavy 锁，锁由编排任务本身持有，天然 GPU 串行。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from sqlalchemy import select

from ..db import Episode, Project, Shot, TaskRecord
from ..scheduler.queue import pop_progress_scope, push_progress_scope, update_progress
from . import shot_service, voice_service


def _collect(db, eid: int):
    """本集"待生成"的镜头（按 idx）。**排除集数卡**（#369）：片头/片尾卡是程序画的
    印刷体卡面，不参与首帧/视频/转场/重链——把它们混进来会让"第 1 镜的上一镜"
    变成一张片头卡，接力链直接从卡片开始重绘，等于拿字幕去当画面锚点。"""
    rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                      .order_by(Shot.idx)).all()
    return [s for s in rows if not (getattr(s, "card_kind", "") or "").strip()]


def _ok(p: str | None, pid: int | None = None) -> bool:
    """产物可用？#187 起同时校验归属：别项目目录里的文件不参与本项目编排。

    成片拼接是最要命的一环——它不看资产表、只按路径读文件，`video_path` 里若残留
    指向旧项目的视频（删项目没清引用 + id 复用），这条别家镜头就会被拼进成片。
    """
    if not p or not Path(p).exists():
        return False
    if pid is not None:
        from .project_scope import owns_path
        if owns_path(pid, p) is False:
            print(f"[#187] 跳过跨项目产物：{Path(p).name}")
            return False
    return True


async def _scoped(t: TaskRecord, base: float, span: float, label: str, coro):
    """在指定进度区间里 await 协程：内层自己刷的 progress/stage 被映射进 base..base+span。"""
    prev = push_progress_scope(t, base, span, label)
    try:
        return await coro
    finally:
        pop_progress_scope(t, prev)


async def _run_step(db, t: TaskRecord, label: str, done: int, total: int, coro):
    """单镜子步骤执行：进度条按全局比例推进，失败不中断只记录。

    【#121】这一段 `base..base+1/total` 是给内层用的：内层（单镜首帧/单镜视频）
    以前直接拿 0–1 的进度刷同一个 TaskRecord，把外层编排进度覆盖成"永远 30%"；
    现在内层进度被映射进本段区间，stage 前缀拼上"标签（n/total）"。
    """
    total = max(total, 1)
    base = done / total
    update_progress(db, t, base, f"{label}（{done + 1}/{total}）")
    try:
        await _scoped(t, base, 1.0 / total, f"{label}（{done + 1}/{total}）", coro)
        return None
    except Exception as e:
        return f"{label}: {str(e)[:200]}"


def _has_chainable_src(s: Shot) -> bool:
    """该镜可作为接力源：有视频（可抽真实末帧）或已有显式尾帧。"""
    return _ok(s.video_path, s.project_id) or (s.needs_end_frame and _ok(s.end_frame_path, s.project_id))


def _same_scene(a: Shot, b: Shot) -> bool:
    """方案一：接力只在同场景相邻镜之间进行——跨场景边界背景本该变化，
    接力会把上一个场景的画面带进新场景，反而制造断裂。""" 
    return (a.scene_name or "") == (b.scene_name or "")


_SIZE_FAMILY = (
    ("close", ("特写", "近景", "close", "detail", "macro")),
    ("wide", ("全景", "远景", "wide", "long", "establish", "aerial")),
    ("medium", ("中景", "medium", "full")),
)


def _size_family(size: str | None) -> str:
    s = (size or "").lower()
    for fam, keys in _SIZE_FAMILY:
        if any(k in s for k in keys):
            return fam
    return "unknown"


def _compat_chain(a: Shot, b: Shot) -> bool:
    """接力源与本镜的景别必须同族。

    【2026-12-08 现场（项目 7 s2）】s1 是"双手捧纸"特写、s2 是"车门弹开"全景，
    但 batch chain 不看景别，一律拿上一镜末帧做 img2img denoise 0.35，
    结果 s2 被画成了**同一张手部特写**——景别、机位、内容全被上一镜锁死。
    景别一换，接力就是毒药：同族才接力（保空间连续），换族必须独立生成。
    【#325 P18 实测续】还要看**画面里是同一批人**：s4 是小满特写、s5 是"墓道深处的空镜"，
    两者都算"近族"，接力后 img2img 把 s4 的小满和场景灯一起抄进 s5，出成一个穿现代
    冲锋衣的男人站在有 LED 顶灯的隧道里。cast 集合不同（含 空 vs 有人）就独立生成。
    """
    return (_size_family(a.shot_size) == _size_family(b.shot_size)
            and _cast_set(a) == _cast_set(b))


def _cast_set(s: Shot) -> set[str]:
    try:
        arr = json.loads(s.characters_json or "[]") \
            if isinstance(getattr(s, "characters_json", None), str) else (s.characters_json or [])
    except Exception:
        return set()
    return {str(c).strip() for c in arr if str(c).strip()}


async def batch_frames(db, t: TaskRecord, params: dict) -> dict:
    """批量首帧（链式）：跳过已有首帧；缺首帧的镜若上一镜已有视频/尾帧，
    自动接力上一镜末帧 img2img 重绘（衔接+人物外观继承），否则独立生成。
    params: episode_id, ipa_weight?, chain?=True"""
    eid = params["episode_id"]
    shots = _collect(db, eid)
    # _collect 已剔除集数卡（#369），这里的 body 只是给下面统计口径一个明确名字
    body = shots
    use_chain = params.get("chain", True)
    # 【#403】开了脸区锁脸就不走链式接力：接力走的是 `chain_shot_frame`（另一条路径，
    # 以本镜上一版为底图），不会经过锁脸那一步，等于"批量里一半镜头没锁"。
    # 宁可慢一点，也保证口径一致：锁脸批次全部走独立生成。
    # 【#429f】修手同理——`chain_shot_frame` 也不经过 hand_lock，开了修手还走接力
    # 就是"一半镜头修、一半没修"。同一条理由，一并关掉链式。
    if params.get("face_lock") or params.get("hand_lock"):
        use_chain = False
    # redo=True：不跳过已有首帧（换新管线/换模型后整集重出时用）
    redo = bool(params.get("redo"))
    n_cand = int(params.get("candidates") or 1)
    todo = [s for s in body if redo or not _ok(s.first_frame_path, s.project_id)]
    # 【#388-AB】redo 是"换提示词/换管线整集重出"，旧图的质检结论对不上新图：
    # 不清空的话分镜页继续标上一轮的绿/红，批次末尾 only_missing 补检也会把
    # 这些镜当成"已检过"全部跳过（2676 报 qc total 0 / skipped 27 就是这么来的）。
    if redo:
        for s in todo:
            s.qc_status, s.qc_note, s.qc_json = "", "", ""
        db.commit()
    update_progress(db, t, 0.02, f"批量首帧：待生成 {len(todo)}/{len(body)} 镜")
    # 【#426】同场景一次生成（附件步骤四）：同一场次的镜头连着出，模型的场景语感
    # 不用在场景之间来回切。只在**不走链式接力**时分组——接力本身依赖 idx 相邻，
    # 打散顺序会让"上一镜还没出"从而退化成独立生成，反而更差。
    scene_grouped = 0
    if not use_chain and len(todo) > 1:
        scenes = {str(s.scene_no or "") for s in todo}
        if len(scenes) > 1:
            todo.sort(key=lambda s: (str(s.scene_no or ""), int(s.idx or 0)))
            scene_grouped = len(scenes)
            print(f"[#426] 批量首帧按场景分组：{scene_grouped} 场", flush=True)
    # 【#426】场景基准样张门控（默认关）：每场只先出 1 张，人看过再放量。
    gate = bool(params.get("gate_per_scene"))
    if gate:
        seen, gate_todo = set(), []
        for s in todo:
            k = str(s.scene_no or "")
            if k in seen:
                continue
            seen.add(k)
            gate_todo.append(s)
        if 0 < len(gate_todo) < len(todo):
            print(f"[#426] 样张门控：本批只出 {len(gate_todo)} 张场景样张"
                  f"（{len(todo)} 镜里每场取首镜）", flush=True)
            update_progress(db, t, 0.03,
                            f"场景样张门控：先出 {len(gate_todo)} 张（每场首镜），验完再批量")
            todo = gate_todo
    failed, chained, standalone = [], 0, 0
    prev_by_idx = {s.idx: s for s in body}
    for i, sh in enumerate(todo):
        prev = prev_by_idx.get(sh.idx - 1)
        coro = None
        if (use_chain and prev is not None and _has_chainable_src(prev)
                and prev.idx == sh.idx - 1 and _same_scene(prev, sh)
                and _compat_chain(prev, sh)):
            coro = shot_service.chain_shot_frame(db, t, {"shot_id": prev.id})
            label = f"接力首帧 s{sh.idx}"
        if coro is not None:
            err = await _run_step(db, t, label, i, len(todo), coro)
            if err:
                # 接力失败退回独立生成（链断了不阻塞整体）
                err = await _run_step(db, t, f"首帧 s{sh.idx}", i, len(todo),
                                      shot_service.generate_shot_frame(
                                          db, t, {"shot_id": sh.id, "frame_type": "first",
                                                  "ipa_weight": params.get("ipa_weight"),
                                                  "face_lock": bool(params.get("face_lock")),
                                                  "face_lock_denoise": params.get("face_lock_denoise"),
                                                  "hand_lock": bool(params.get("hand_lock")),
                                                  "hand_lock_denoise": params.get("hand_lock_denoise"),
                                                  "hand_lock_max": params.get("hand_lock_max"),
                                                  "candidates": n_cand}))
            else:
                chained += 1
        else:
            standalone += 1
            err = await _run_step(db, t, f"首帧 s{sh.idx}", i, len(todo),
                                  shot_service.generate_shot_frame(
                                      db, t, {"shot_id": sh.id, "frame_type": "first",
                                              "ipa_weight": params.get("ipa_weight"),
                                              "face_lock": bool(params.get("face_lock")),
                                              "face_lock_denoise": params.get("face_lock_denoise"),
                                              # 【#429f】这三项以前在这里被丢掉了：
                                              # api 收下了 body.hand_lock、也写进了 task params，
                                              # 但逐镜调用只搬了 face_lock 那几项，于是**批量
                                              # 路径下修手开关是死的**（ep2 smoke 27.7 分钟
                                              # 一次"手部局部重绘"都没出现过，9 镜 meta 里连
                                              # hand_lock 键都没有）。单镜出图那条路是好的，
                                              # 所以 #429e 的端到端验收没暴露它。
                                              "hand_lock": bool(params.get("hand_lock")),
                                              "hand_lock_denoise": params.get("hand_lock_denoise"),
                                              "hand_lock_max": params.get("hand_lock_max"),
                                              "candidates": n_cand}))
        if err:
            failed.append({"shot_idx": sh.idx, "error": err})
    # 【#306】批次末尾补检：逐镜出图时的自动质检与 ComfyUI 抢显存（8G 卡上
    # ComfyUI 常驻 7.6/8.2GB），VL 被挤到 CPU 推理 → 预算内一句话都答不出来，
    # 整批 31 镜里 13 镜落成 error。这里在整批做完、GPU 空下来之后统一补检
    # （qc_episode_frames 第一镜会先让 ComfyUI 卸载模型，后面全能吃满显存）。
    qc_stat = {}
    if params.get("qc", True):
        try:
            update_progress(db, t, 0.99, "批次收尾：补检上轮竞显存失败的镜头")
            qc_stat = await shot_service.qc_episode_frames(
                db, t, {"episode_id": eid, "only_missing": True, "include_error": True})
        except Exception as _e:
            print(f"[#306] 批次补检失败：{_e}", flush=True)
    update_progress(db, t, 1.0,
                    f"批量首帧完成：成功 {len(todo) - len(failed)}（接力 {chained}/独立 {standalone}），"
                    f"失败 {len(failed)}"
                    + (f"；补检 {qc_stat.get('total', 0)} 镜"
                       f"（过 {qc_stat.get('pass', 0)}/不合格 {qc_stat.get('fail', 0)}）"
                       if qc_stat else ""))
    return {"total": len(body), "generated": len(todo) - len(failed),
            "chained": chained, "standalone": standalone,
            "skipped": len(body) - len(todo), "failed": failed, "qc": qc_stat}


async def batch_videos(db, t: TaskRecord, params: dict) -> dict:
    """批量视频：有首帧、缺视频的镜头逐个 i2v（needs_end_frame 缺尾帧的先补尾帧）。

    params.with_end_frame（默认 True）：关掉就不补尾帧、直接走单帧 i2v。
    8G 卡实测 H3 双帧约 5 分钟/条、单帧约 2 分钟/条；3 秒短镜单帧已经够稳，
    27 镜整集跑下来这一项能差一个小时。
    """
    eid = params["episode_id"]
    with_end = params.get("with_end_frame")
    with_end = True if with_end is None else bool(with_end)
    shots = _collect(db, eid)
    # 【#345】按镜头账本的 depends_on 做稳定拓扑：只保证"被依赖的镜先出视频"，
    # 没有任何依赖声明时**原样返回**（老项目行为完全不变）。
    # 为什么只排在视频这一层：batch_frames 有"接力上一镜末帧"的链式重绘，
    # 重排会破坏 prev.idx == sh.idx-1 的接续关系；而视频之间没有链路依赖。
    try:
        from . import shot_ledger as _ledger, shot_guard as _guard
        _ordered = _guard.order_shots(shots, _ledger.load(db, eid))
        if [s.idx for s in _ordered] != [s.idx for s in shots]:
            print(f"[#345] 视频排队按依赖重排：{[s.idx for s in shots]} → {[s.idx for s in _ordered]}",
                  flush=True)
        shots = _ordered
    except Exception as e:
        print(f"[#345] 依赖排序失败（保持 idx 序）：{type(e).__name__} {e}", flush=True)
    todo = []
    end_todo = []
    for s in shots:
        # 【#369】_collect 已剔除集数卡；这里再挡一次，防止将来有人改 _collect
        if (getattr(s, "card_kind", "") or "").strip():
            continue
        if _ok(s.video_path, s.project_id) or not _ok(s.first_frame_path, s.project_id):
            continue
        if with_end and s.needs_end_frame and not _ok(s.end_frame_path, s.project_id):
            end_todo.append(s)
        todo.append(s)
    total_steps = len(end_todo) + len(todo)
    update_progress(db, t, 0.02, f"批量视频：补尾帧 {len(end_todo)}，出视频 {len(todo)}")
    failed = []
    step = 0
    for sh in end_todo:
        err = await _run_step(db, t, f"尾帧 s{sh.idx}", step, total_steps,
                              shot_service.generate_shot_frame(
                                  db, t, {"shot_id": sh.id, "frame_type": "end",
                                          "ipa_weight": params.get("ipa_weight")}))
        step += 1
        if err:
            failed.append({"shot_idx": sh.idx, "error": err})
    for sh in todo:
        if not _ok(sh.first_frame_path, sh.project_id):   # 补尾帧失败不影响视频（单帧 i2v 也能跑）
            continue
        err = await _run_step(db, t, f"视频 s{sh.idx}", step, total_steps,
                              shot_service.generate_shot_video(
                                  db, t, {"shot_id": sh.id,
                                          "duration": params.get("duration"),
                                          "model_key": params.get("model_key")}))
        step += 1
        if err:
            failed.append({"shot_idx": sh.idx, "error": err})
    update_progress(db, t, 1.0, f"批量视频完成：成功 {len(todo) - len(failed)}，失败 {len(failed)}")
    return {"videos": len(todo) - len(failed), "failed": failed}


async def batch_transitions(db, t: TaskRecord, params: dict) -> dict:
    """批量转场镜（方案二，可选开关）：上镜末帧+下镜首帧双帧 i2v 生成 1-2s 过渡镜。

    scope=scenes（默认）：只做场景切换边界；
    scope=all：同场景里"尺度跳 ≥2 级且标了非硬切转场"的边界也补——一场戏内部
    也有一两个软衔接，不再是从头硬切到尾（#136 参考样本的平滑主要靠这个）。
    幂等：已有产物跳过；单边缺产物（A 无视频/尾帧、B 无首帧）跳过并记录。
    params: episode_id, scope?"""
    eid = params["episode_id"]
    shots = _collect(db, eid)
    if not shots:
        raise RuntimeError("本集没有镜头")
    pid = shots[0].project_id
    scope = (params.get("scope") or "scenes").strip().lower()

    def _bridge_wanted(a, b) -> bool:
        if (a.scene_name or "") != (b.scene_name or ""):
            return True
        if scope != "all":
            return False
        from .shot_grammar import scale_of
        trans = (b.transition_in or "").strip().lower()
        return (trans in ("match_cut", "object_pass", "whip_pan", "light_flash")
                and abs(scale_of({"shot_size": a.shot_size, "task": a.task})
                        - scale_of({"shot_size": b.shot_size, "task": b.task})) >= 2)

    boundaries = [(a, b) for a, b in zip(shots, shots[1:]) if _bridge_wanted(a, b)]
    update_progress(db, t, 0.02,
                    f"{'同场景+换场' if scope == 'all' else '场景切换'}边界 "
                    f"{len(boundaries)} 处，检查产物")
    todo, skipped = [], []
    for a, b in boundaries:
        out_path = shot_service.transition_clip_path(pid, a.idx, b.idx)
        if out_path.exists():
            skipped.append({"from": a.idx, "to": b.idx, "reason": "已有转场镜"})
        elif not _has_chainable_src(a):
            skipped.append({"from": a.idx, "to": b.idx, "reason": "上镜缺视频/尾帧"})
        elif not _ok(b.first_frame_path, b.project_id):
            skipped.append({"from": a.idx, "to": b.idx, "reason": "下镜缺首帧"})
        else:
            todo.append((a, b))
    done, failed = [], []
    for i, (a, b) in enumerate(todo):
        err = await _run_step(db, t, f"转场镜 s{a.idx}→s{b.idx}", i, len(todo),
                              shot_service.generate_transition_clip(
                                  db, t, {"from_shot_id": a.id, "to_shot_id": b.id,
                                          "mechanism": (b.transition_in or "")}))
        if err:
            failed.append({"from": a.idx, "to": b.idx, "error": err})
        else:
            done.append({"from": a.idx, "to": b.idx})
    update_progress(db, t, 1.0,
                    f"转场镜完成：生成 {len(done)}，跳过 {len(skipped)}，失败 {len(failed)}")
    return {"boundaries": len(boundaries), "generated": done,
            "skipped": skipped, "failed": failed}


def _mark_resume(db, t: TaskRecord, params: dict, idx: int) -> None:
    """把断点镜号落库（#237）：进程被杀、OOM、看门狗超时都不会走收尾，
    参数只活在内存里就丢了——「继续」只能从 from_idx 从头再来，前面几镜白做。
    每镜开跑前先写一次 resume_idx，重启后按它续跑。"""
    try:
        if params.get("resume_idx") == idx:
            return
        params["resume_idx"] = idx
        t.params_json = json.dumps(params, ensure_ascii=False)
        db.commit()
    except Exception:
        db.rollback()


async def rechain_from(db, t: TaskRecord, params: dict) -> dict:
    """向后重链（衔接一致性主入口）：从 from_idx 镜开始，以上一镜现有视频/尾帧为源，
    逐镜 末帧→接力首帧→（缺尾帧先补）→i2v 视频，向后连锁重生成。
    链式依赖：某镜失败即断链停止（后续镜依赖其产物），修复后可从断点再链（闭环）。
    params: episode_id, from_idx(从该镜起重链), duration?"""
    eid = params["episode_id"]
    shots = _collect(db, eid)
    start_idx = int(params.get("from_idx") or 1)
    todo = [s for s in shots if s.idx >= start_idx]
    if not todo:
        raise RuntimeError(f"第 {start_idx - 1} 镜已是最后一镜，没有后续镜头可重链"
                           f"（锚点镜本身保持不动）")
    # 续跑是从断点镜重来的：上一镜的锚点产物必须还在，否则接力没有源
    if start_idx > 1 and params.get("resume_idx"):
        anchor = {s.idx: s for s in shots}.get(start_idx - 1)
        if anchor is not None and not _has_chainable_src(anchor):
            # 锚点缺产物就退化成从头链：宁可多做几镜，也别对着空锚点报错
            start_idx = 1
            todo = [s for s in shots if s.idx >= start_idx]
    prev_by_idx = {s.idx: s for s in shots}
    prev = prev_by_idx.get(start_idx - 1)
    total_steps = len(todo) * 2
    step = 0
    failed, done = [], []
    for sh in todo:
        _mark_resume(db, t, params, sh.idx)
        # 1) 接力首帧
        if prev is None:
            err = await _run_step(db, t, f"[重链] 首帧 s{sh.idx}", step, total_steps,
                                  shot_service.generate_shot_frame(
                                      db, t, {"shot_id": sh.id, "frame_type": "first",
                                              "ipa_weight": params.get("ipa_weight")}))
        else:
            if not _has_chainable_src(prev):
                raise RuntimeError(f"上一镜 #{prev.idx} 没有视频也没有尾帧，无法接力；先补齐它再重链")
            if not _same_scene(prev, sh):
                # 跨场景边界：不接力（接力会把旧场景带进新场景），改独立生成走场景锚图
                err = await _run_step(db, t, f"[重链] 首帧 s{sh.idx}（跨场景独立）", step, total_steps,
                                      shot_service.generate_shot_frame(
                                          db, t, {"shot_id": sh.id, "frame_type": "first",
                                                  "ipa_weight": params.get("ipa_weight")}))
            else:
                err = await _run_step(db, t, f"[重链] 接力首帧 s{sh.idx}（承 #{prev.idx}）", step, total_steps,
                                      shot_service.chain_shot_frame(db, t, {"shot_id": prev.id}))
        step += 1
        if err:
            failed.append({"shot_idx": sh.idx, "stage": "first_frame", "error": err})
            break
        # 2) 视频（needs_end_frame 缺尾帧先补）
        if sh.needs_end_frame and not _ok(sh.end_frame_path, sh.project_id):
            err2 = await _run_step(db, t, f"[重链] 尾帧 s{sh.idx}", step, total_steps,
                                   shot_service.generate_shot_frame(
                                       db, t, {"shot_id": sh.id, "frame_type": "end",
                                               "ipa_weight": params.get("ipa_weight")}))
            if err2:
                failed.append({"shot_idx": sh.idx, "stage": "end_frame", "error": err2})
        step += 1
        err3 = await _run_step(db, t, f"[重链] 视频 s{sh.idx}", step, total_steps,
                               shot_service.generate_shot_video(
                                   db, t, {"shot_id": sh.id, "duration": params.get("duration"),
                                           "model_key": params.get("model_key")}))
        if err3:
            failed.append({"shot_idx": sh.idx, "stage": "video", "error": err3})
            break
        done.append(sh.idx)
        prev = sh   # 链推进：下一镜以本镜新视频为源
    if failed and not done:
        # 一镜都没产出：不能报"完成 100%"，否则前端显示绿色的"完成"却什么都没变。
        # 抛出去让 run_task 落 interrupted/failed，并带上首个失败点的原因。
        f0 = failed[0]
        raise RuntimeError(
            f"重链未产出任何新镜：s{f0['shot_idx']} 的{f0['stage']}失败 —— {str(f0['error'])[:300]}")
    update_progress(db, t, 1.0,
                    f"向后重链完成：重链 {len(done)} 镜{('，断链于 s' + str(failed[0]['shot_idx']) + '，修复后可从该镜再链') if failed else ''}")
    if not failed:
        # 全链跑通：清掉断点，否则以后点「继续」会莫名其妙从中间起跑
        params.pop("resume_idx", None)
        try:
            t.params_json = json.dumps(params, ensure_ascii=False)
            db.commit()
        except Exception:
            db.rollback()
    return {"rechained": done, "stopped_at": failed[0]["shot_idx"] if failed else None,
            "failed": failed}


async def full_pipeline(db, t: TaskRecord, params: dict) -> dict:
    """一键全流程：缺的首帧 → 缺的视频 → TTS 配音 → 剪辑渲染 → 成片（#331 剪辑移到成片之前）。"""
    eid = params["episode_id"]
    shots = _collect(db, eid)
    no_first = [s for s in shots if not _ok(s.first_frame_path, s.project_id)]
    # 【2026-11-29 修复】待出视频的镜必须在本轮首帧补完之后**重新统计**：
    # 之前在全流程开头一次性算好，那时这些镜的首帧还不存在 → 被判定"没首帧故不出视频"，
    # 首帧补完却没进视频队列，白跑一场只出一堆首帧（用户投诉的"一键全流程没有视频"）。
    proj = db.get(Project, shots[0].project_id) if shots else None
    want_bridge = bool(getattr(proj, "transition_bridge", 0)) if proj else False
    # 【#121】步数按**实际待办**算：以前用 len(shots)，一集 12 镜只差 1 条视频时，
    # 那条视频只占 1/14 ≈ 7% 的进度条（跑 7 分钟几乎不动），补完又跳。
    # 现在按"缺首帧 + 缺视频 + 转场 + TTS + 合成"计，视频段能吃掉它该有的那一大块。
    no_video_est = [s for s in shots if not _ok(s.video_path, s.project_id)]
    # 【#361】合成图：缺首帧的镜先补一张"角色+场景+道具"的基准图，首帧再以它为底图
    # img2img。只对缺首帧的镜做——已有首帧的镜重跑合成图没有意义（还白烧 40s/镜）。
    no_plate = [s for s in no_first
                if not _ok(s.composite_path, s.project_id)
                and len(shot_service._plate_names(s)) <= 1]
    # 步数：缺合成图 + 缺首帧 + 缺视频 + 转场 + 配音 + 剪辑 + 成片（#331 剪辑独立占一步）
    steps_total = (len(no_plate) + len(no_first) + len(no_video_est)
                   + (1 if want_bridge else 0) + 3)
    step = 0

    summary = {}
    prev_by_idx = {s.idx: s for s in shots}
    # ① 合成图（资产 → 图生图）：先出基准图，首帧才有稳定的构图与站位
    for sh in no_plate:
        err_p = await _run_step(db, t, f"[全流程] 合成图 s{sh.idx}", step, steps_total,
                                shot_service.generate_shot_plate(db, t, {"shot_id": sh.id}))
        step += 1
        if err_p:
            # 合成图失败不阻塞首帧：首帧会自动退回纯文生图（`_gen_frame` 的兜底）
            summary.setdefault("failed", []).append(
                {"shot_idx": sh.idx, "stage": "plate", "error": err_p})
    for sh in no_first:
        prev = prev_by_idx.get(sh.idx - 1)
        if (prev is not None and _has_chainable_src(prev) and _same_scene(prev, sh)):
            err = await _run_step(db, t, f"[全流程] 接力首帧 s{sh.idx}", step, steps_total,
                                  shot_service.chain_shot_frame(db, t, {"shot_id": prev.id}))
            if err:
                err = await _run_step(db, t, f"[全流程] 首帧 s{sh.idx}", step, steps_total,
                                      shot_service.generate_shot_frame(
                                          db, t, {"shot_id": sh.id, "frame_type": "first",
                                                  "ipa_weight": params.get("ipa_weight")}))
        else:
            err = await _run_step(db, t, f"[全流程] 首帧 s{sh.idx}", step, steps_total,
                                  shot_service.generate_shot_frame(
                                      db, t, {"shot_id": sh.id, "frame_type": "first",
                                              "ipa_weight": params.get("ipa_weight")}))
        step += 1
        if err:
            summary.setdefault("failed", []).append({"shot_idx": sh.idx, "error": err})

    # 首帧全部就位后再统计视频待办（新补出来的首帧必须立刻进入视频环节）
    db.expire_all()
    no_video = [s for s in _collect(db, eid)
                if _ok(s.first_frame_path, s.project_id) and not _ok(s.video_path, s.project_id)]
    if len(no_video) != len(no_video_est):
        # 首帧失败的镜会被排出视频队列，分母跟着实际待办收（只会变小，进度不会倒退）
        steps_total = (len(no_plate) + len(no_first) + len(no_video)
                       + (1 if want_bridge else 0) + 3)
    if no_video:
        update_progress(db, t, step / max(steps_total, 1),
                        f"[全流程] 开始出视频：{len(no_video)} 镜（低显存单条可能 30-60 分钟，无总时长上限）")
    for sh in no_video:
        if sh.needs_end_frame and not _ok(sh.end_frame_path, sh.project_id):
            # 补尾帧失败不中断全流程（与 batch_videos 一致：单帧 i2v 也能跑）
            err_ef = await _run_step(db, t, f"[全流程] 尾帧 s{sh.idx}", step, steps_total,
                                     shot_service.generate_shot_frame(
                                         db, t, {"shot_id": sh.id, "frame_type": "end",
                                                 "ipa_weight": params.get("ipa_weight")}))
            if err_ef:
                summary.setdefault("failed", []).append(
                    {"shot_idx": sh.idx, "stage": "end_frame", "error": err_ef})
        err = await _run_step(db, t, f"[全流程] 视频 s{sh.idx}", step, steps_total,
                              shot_service.generate_shot_video(
                                  db, t, {"shot_id": sh.id,
                                          "duration": params.get("duration"),
                                          "model_key": params.get("model_key")}))
        step += 1
        if err:
            summary.setdefault("failed", []).append({"shot_idx": sh.idx, "error": err})

    if want_bridge:
        update_progress(db, t, step / max(steps_total, 1), "[全流程] 生成转场镜（场景切换边界）")
        try:
            summary["transitions"] = await _scoped(
                t, step / max(steps_total, 1), 1.0 / max(steps_total, 1), "[全流程] 转场镜",
                batch_transitions(db, t, params))
        except Exception as e:
            summary.setdefault("failed", []).append({"stage": "transitions", "error": str(e)[:200]})
        step += 1

    update_progress(db, t, step / max(steps_total, 1), "[全流程] 台词配音（edge-tts）")
    try:
        summary["tts"] = await _scoped(
            t, step / max(steps_total, 1), 1.0 / max(steps_total, 1), "[全流程] 台词配音",
            voice_service.tts_episode(db, t, params))
    except Exception as e:
        summary.setdefault("failed", []).append({"stage": "tts", "error": str(e)[:200]})

    update_progress(db, t, (steps_total - 1) / steps_total, "[全流程] 剪辑（EDL 粗剪 + 渲染）")
    # 【#331】顺序纠正：配音之后先剪辑，最后才出成片。
    # 旧版 TTS 一完就直接 export_final（按 shots 顺序硬拼 + 台词 + 字幕），
    # 剪辑页（EDL 入出点/变速/叠化/调色/BGM/片头卡）在整个全流程里一次都没被调用过——
    # 用户看到的顺序因此是「配音 → 成片」，剪辑变成了成片之后的手工补救。
    # 现在按 配音 → 剪辑渲染 → 成片 走：剪辑产物落到 export/edit_ep{eid}.mp4，
    # 成片再在它的基础上叠台词与字幕（见 voice_service.export_final 的剪辑底片分支）。
    try:
        from . import edit_edl, edit_render
        _pid = params.get("project_id") or (shots[0].project_id if shots else None)
        _doc = edit_edl.build(db, _pid, eid)
        _doc = edit_edl.save(_pid, eid, _doc)
        _clips = len(_doc.get("clips") or [])
        update_progress(db, t, (steps_total - 1) / steps_total,
                        f"[全流程] 剪辑：EDL {_clips} 段，开始渲染")
        summary["edit"] = await _scoped(
            t, (steps_total - 1) / steps_total, 1.0 / max(steps_total, 1), "[全流程] 剪辑渲染",
            asyncio.to_thread(edit_render.render, db, t,
                              {"project_id": _pid, "episode_id": eid}))
    except Exception as e:
        # 剪辑失败不阻断成片：成片有自己按 shots 拼接的兜底路径
        summary.setdefault("failed", []).append({"stage": "edit", "error": str(e)[:200]})

    update_progress(db, t, (steps_total - 1) / steps_total, "[全流程] 合成成片")
    try:
        summary["export"] = await _scoped(
            t, (steps_total - 1) / steps_total, 1.0 / max(steps_total, 1), "[全流程] 合成成片",
            asyncio.to_thread(voice_service.export_final, db, t, params))
    except Exception as e:
        summary.setdefault("failed", []).append({"stage": "export", "error": str(e)[:200]})

    update_progress(db, t, 1.0, f"[全流程] 完成，失败 {len(summary.get('failed', []))} 项")
    return summary


# ---------- 导出：剪映草稿 / FCPXML ----------

def _seg_duration(p: Path, fallback: float) -> float:
    try:
        return voice_service._ffprobe_duration(p) or fallback
    except Exception:
        return fallback


def _jianying_canvas(db, project_id: int) -> tuple[int, int]:
    """按项目画幅定剪映画布（#246）：以前硬编码 1080×1920，16:9/1:1 项目导进去会变形。"""
    from ..db import Project          # 2026-12-19：原写 `from .db`（app.services.db 不存在），
    # 剪映导出必炸 ModuleNotFoundError；且该 import 落在 try 之外，连兜底都进不去。
    try:
        pj = db.get(Project, project_id)
        ratio = (getattr(pj, "aspect_ratio", "") or "9:16").strip()
    except Exception:
        ratio = "9:16"
    table = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080),
             "4:5": (1080, 1350), "3:4": (1080, 1440), "4:3": (1440, 1080),
             "2.35:1": (1920, 817), "21:9": (1920, 823)}
    return table.get(ratio, (1080, 1920))


def _jianying_draft_root() -> Path | None:
    """本机剪映草稿根目录（存在才用）。不存在就只落本项目的 export 目录。"""
    cands = [
        Path.home() / "AppData/Local/JianyingPro/User Data/Projects/com.lveditor.draft",
        Path("D:/JianyingPro Drafts"),
        Path("D:/剪映草稿"),
    ]
    for c in cands:
        try:
            if c.is_dir():
                return c
        except Exception:
            continue
    return None


def export_jianying(db, t: TaskRecord, params: dict) -> dict:
    """剪映草稿（#246 升级）：draft_content.json + draft_meta_info.json 双文件，
    画布按项目画幅、视频轨按镜序、台词文本轨；若找到本机剪映草稿根目录则同时投一份进去。"""
    import shutil
    import time as _time
    eid = params["episode_id"]
    shots = _collect(db, eid)
    segs = [s for s in shots if _ok(s.video_path, s.project_id)]
    if not segs:
        raise RuntimeError("没有可用镜头视频，先去分镜页生成")

    videos, texts, v_segs, t_segs = [], [], [], []
    cursor_us = 0
    for s in segs:
        dur = _seg_duration(Path(s.video_path), float(s.duration or 5))
        dur_us = int(dur * 1_000_000)
        vid = {"id": f"vid_{s.id}", "path": Path(s.video_path).as_posix(),
               "duration": dur_us, "type": "video"}
        videos.append(vid)
        v_segs.append({
            "id": f"seg_v_{s.id}", "material_id": vid["id"],
            "target_timerange": {"start": cursor_us, "duration": dur_us},
            "source_timerange": {"start": 0, "duration": dur_us},
        })
        # 文本轨：按镜内台词平分（带说话人名）
        lines = voice_service._parse_lines(s.dialogue or "")
        if lines:
            slot = dur / len(lines)
            for j, (who, _tone, line) in enumerate(lines):
                start = cursor_us + int(j * slot * 1_000_000)
                # slot 极短（0.2s 以下）时 span 会被减成负数 → 剪映导入报错，钳到 0.1s
                span = int(max(0.1, min(slot - 0.2, 4.0)) * 1_000_000)
                # 字幕只放台词本身，不带说话人名（与烧录字幕口径一致）
                text = line
                texts.append({"id": f"txt_{s.id}_{j}", "text": text,
                              "duration": span})
                t_segs.append({"id": f"seg_t_{s.id}_{j}", "material_id": f"txt_{s.id}_{j}",
                               "target_timerange": {"start": start, "duration": span}})
        cursor_us += dur_us

    cw, ch = _jianying_canvas(db, params["project_id"])
    draft_name = f"DramaStudio_ep{eid}"
    draft = {
        "draft_id": f"drama_ep{eid}",
        "duration": cursor_us,
        "fps": 30,
        "canvas": {"width": cw, "height": ch},
        "canvas_config": {"width": cw, "height": ch, "ratio": "original"},
        "materials": {"videos": videos, "texts": texts},
        "tracks": [
            {"type": "video", "segments": v_segs},
            {"type": "text", "segments": t_segs},
        ],
    }
    out_dir = voice_service._proj_dir(params["project_id"]) / "export" / f"jianying_ep{eid}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / "draft_content.json"
    out.write_text(json.dumps(draft, ensure_ascii=False, indent=1), encoding="utf-8")

    now_us = int(_time.time() * 1_000_000)
    meta = {
        "draft_id": draft["draft_id"],
        "draft_name": draft_name,
        "draft_fold_path": out_dir.as_posix(),
        "draft_root_path": out_dir.parent.as_posix(),
        "draft_timeline_materials_size": sum(
            Path(x["path"]).stat().st_size for x in videos if Path(x["path"]).is_file()),
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_duration": cursor_us,
    }
    (out_dir / "draft_meta_info.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")

    # 若本机有剪映草稿根目录，同步投一份（打开剪映即能看到）
    jy_copy = ""
    root = _jianying_draft_root()
    if root:
        try:
            dst = root / draft_name
            dst.mkdir(parents=True, exist_ok=True)
            for fn in ("draft_content.json", "draft_meta_info.json"):
                shutil.copy2(out_dir / fn, dst / fn)
            jy_copy = str(dst)
        except Exception as e:
            print(f"[#246] 投递剪映草稿目录失败（仅保留 export 副本）：{e}")

    update_progress(db, t, 1.0,
                    f"剪映草稿导出：{len(segs)} 段 / {cursor_us / 1e6:.1f}s / {cw}×{ch}")
    return {"file": str(out), "meta": str(out_dir / "draft_meta_info.json"),
            "jianying_dir": jy_copy, "canvas": f"{cw}x{ch}",
            "segments": len(segs), "duration_s": round(cursor_us / 1e6, 1)}


def export_fcpxml(db, t: TaskRecord, params: dict) -> dict:
    """FCPXML 1.8：**直接由剪辑工程（EDL）导出**，Premiere / DaVinci / FCPX 可导入。

    【#393 为什么重写】旧版按「分镜顺序 + 每镜整段」拼，完全不读 EDL。后果是：
    用户在剪辑页做了入出点、变速、叠化，导进 Premiere 一看——入出点没了、变速没了、
    叠化没了、画幅还写死 1080×1920（横屏项目也导成竖屏）。剪辑工程和交付工程对不上，
    等于"给 PR 的工程不是我看到的那条时间线"。

    现在的口径（与 `edit_edl.timeline()` 同一份算法，不另算一套）：
    - 顺序、入出点、时长、叠化重叠全部按 EDL；
    - 变速用 `<timeMap>` 表达（时间线上的时长 → 源片段的时长），不再静默丢速；
    - 画幅取 EDL 的 `canvas`（由项目 aspect_ratio + 长边算出来），格式串跟着改；
    - **叠化只留标记不留滤镜**：FCPXML 的 `<transition>` 要引用滤镜资源，导坏一次 PR 直接
      拒绝整份工程；所以在该点打一个 marker 写清"此处叠化 Ns"，落地由人在 PR 里加；
    - **QC 未过的镜头打红标**：审片时一眼看到哪几镜要重出，不用再翻表格。
    """
    from . import edit_edl as ed

    pid = int(params["project_id"])
    eid = int(params["episode_id"])
    doc = ed.load(db, pid, eid)
    rows = ed.timeline(doc)

    shots = {s.idx: s for s in db.scalars(
        select(Shot).where(Shot.episode_id == eid)).all()}

    def ts(sec: float) -> str:
        return f"{int(round(float(sec) * 100_000_000))}/100000000s"

    canvas = doc.get("canvas") or {}
    try:
        cw, ch = int(canvas.get("w") or 1080), int(canvas.get("h") or 1920)
    except (TypeError, ValueError):
        cw, ch = 1080, 1920

    assets, spine, markers = [], [], []
    cursor = 0.0
    kept = skipped = 0
    for i, c in enumerate(rows):
        idx = c.get("shot_idx")
        src = str(c.get("src") or "")
        s = shots.get(idx)
        if not src or not Path(src).is_file():
            skipped += 1
            continue
        cin = float(c.get("in") or 0)
        cout = float(c.get("out") or 0)
        span = max(0.05, cout - cin)          # 源片段用量
        dur = max(0.05, float(c.get("dur") or span))   # 时间线上的时长（已含变速）
        speed = float(c.get("speed") or 1.0)
        aid = f"a{idx if idx not in (None, '') else i}"
        # 【#396】hasAudio：源视频自己有原生音轨就标 1——PR 里能直接听到现场声，
        # 以前一律写 0，导进去每条 clip 都是静音，"画面有了、声音要另找"。
        has_a = "1" if (Path(src).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp")
                        and voice_service._has_audio(Path(src))) else "0"
        # 素材时长按「源文件总长」，不按 out——PR 里还能往后拉
        assets.append(
            f'  <asset id="{aid}" name="s{idx}" '
            f'src="file://{Path(src).as_posix()}" start="0s" '
            f'duration="{ts(max(float(c.get("src_dur") or span), span))}" '
            f'hasVideo="1" hasAudio="{has_a}" format="fmt"/>')
        tm = ""
        if abs(speed - 1.0) > 1e-3:
            tm = (f'\n      <timeMap>'
                  f'<timept time="0s" value="0s"/>'
                  f'<timept time="{ts(dur)}" value="{ts(span)}"/>'
                  f'</timeMap>')
        note = ((s.dialogue or "").strip()[:120] if s else "") or ""
        spine.append(
            f'    <asset-clip ref="{aid}" name="s{idx}" offset="{ts(cursor)}" '
            f'start="{ts(cin)}" duration="{ts(dur)}">'
            + tm + (f'\n      <note>{_xml_escape(note)}</note>' if note else "")
            + f'\n    </asset-clip>')
        # 叠化：只在第二镜起、且真的设了重叠时打标
        xf = float(c.get("xfade") or 0) if i else 0.0
        if xf > 0.01:
            markers.append((cursor, f"叠化 {xf:.2f}s（EDL 指定，PR 里手动加 Cross Dissolve）"))
        # QC 未过：红标，写清失败原因
        if s is not None and (s.qc_status or "") in ("fail", "failed"):
            why = (s.qc_note or "").strip().split("；")[0][:80]
            markers.append((cursor, f"QC 未过 s{idx}：{why}"))
        cursor += dur
        kept += 1
    if not kept:
        raise RuntimeError("剪辑工程里没有可用素材（视频/首帧都不在），先回分镜页生成")

    # EDL 里人手打的标记（#393）：直接按绝对秒落到时间线上
    for m in (doc.get("markers") or []):
        try:
            mt = float(m.get("t") or 0)
        except (TypeError, ValueError):
            continue
        if 0.0 <= mt <= cursor:
            markers.append((mt, str(m.get("label") or "").strip() or "标记"))

    # 【#396】配音随工程导出：每句台词一条 audio 素材，落在 lane -1。
    # 落点算法与渲染器同一份（edit_render.line_plan），所以 PR 里听到的台词位置
    # 和成片里一模一样，不是"按镜长均分"的估算。
    audio_assets, audio_clips = [], []
    note_audio = ""
    try:
        from . import edit_render as _er
        from . import voice_service as _vs
        vo_dir = _vs._proj_dir(pid) / "audio"
        plan = []
        missing_vo = 0
        # 逐镜算，而不是整集一次算：`line_plan` 碰到缺配音会抛（渲染端就该抛），
        # 但导出工程不该因为**某一镜**还没配音就整条音轨都没有——生成到一半也要能导。
        for _it in rows:
            if not (_it.get("lines") or []):
                continue
            try:
                plan.extend(_er.line_plan([_it], vo_dir))
            except Exception:
                missing_vo += 1
        if missing_vo:
            note_audio = f"（{missing_vo} 镜缺配音，这几句未写音轨）"
        for k, ln in enumerate(plan):
            p = Path(ln["path"])
            if not p.is_file():
                continue
            vid = f"vo{k}"
            adur = float(ln.get("adur") or 0) or voice_service._ffprobe_duration(p)
            audio_assets.append(
                f'  <asset id="{vid}" name="{_xml_escape(p.stem)}" '
                f'src="file://{p.as_posix()}" start="0s" duration="{ts(max(0.1, adur))}" '
                f'hasVideo="0" hasAudio="1" audioSources="1" audioChannels="1" '
                f'audioRate="44100"/>')
            # 变速用 timeMap 表达，与画面同一套（语速修正在成片里是 atempo，这里等价成时间映射）
            tm = ""
            tempo = float(ln.get("tempo") or 1.0)
            play = float(ln.get("play") or adur)
            if abs(tempo - 1.0) > 1e-3:
                tm = (f'\n        <timeMap><timept time="0s" value="0s"/>'
                      f'<timept time="{ts(play)}" value="{ts(min(adur, play * tempo))}"/>'
                      f'</timeMap>')
            audio_clips.append(
                f'    <asset-clip ref="{vid}" lane="-1" name="{_xml_escape(p.stem)}" '
                f'offset="{ts(float(ln["start"]))}" start="0s" '
                f'duration="{ts(play)}">'
                + tm
                + f'\n      <note>{_xml_escape(str(ln.get("text") or "")[:120])}</note>'
                + f'\n    </asset-clip>')
        if plan and not audio_clips:
            note_audio = "（配音文件缺失，音轨未写入）"
    except Exception as e:
        # 缺配音不该让整个工程导不出来：画面先给，音轨缺了在进度里说清
        note_audio = f"（配音未写入：{str(e)[:80]}）"
        print(f"[#396] FCPXML 音轨跳过：{e}", flush=True)

    marker_xml = "".join(
        f'\n          <marker start="{ts(pos)}" duration="1/30s" '
        f'value="{_xml_escape(txt)}"/>' for pos, txt in sorted(markers))

    xml = f'''<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE fcpxml>
<fcpxml version="1.8">
  <resources>
    <format id="fmt" frameDuration="1/30s" width="{cw}" height="{ch}"/>
{chr(10).join(assets)}
{chr(10).join(audio_assets)}
  </resources>
  <library>
    <event name="Drama Studio">
      <project name="ep{eid}">
        <sequence format="fmt" duration="{ts(cursor)}" tcStart="0s" tcFormat="NDF">
          <spine>{marker_xml}
{chr(10).join(spine)}
{chr(10).join(audio_clips)}
          </spine>
        </sequence>
      </project>
    </event>
  </library>
</fcpxml>
'''
    out = voice_service._proj_dir(pid) / "export" / f"ep{eid}.fcpxml"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml, encoding="utf-8")
    # 自检：良构 + 段数 + 总时长与 EDL 对得上（导坏一份工程比没导更糟）
    _verify_fcpxml(out, kept, cursor, want_audio=len(audio_clips))
    update_progress(db, t, 1.0,
                    f"FCPXML 导出（按 EDL）：{kept} 段 / {cursor:.1f}s / "
                    f"{cw}×{ch} / 标记 {len(markers)} 个 / 配音 {len(audio_clips)} 句"
                    + note_audio
                    + (f" / 跳过 {skipped}" if skipped else ""))
    return {"file": str(out), "segments": kept, "skipped": skipped,
            "duration_s": round(cursor, 1), "canvas": f"{cw}x{ch}",
            "markers": len(markers), "audio_clips": len(audio_clips),
            "audio_note": note_audio}


def _xml_escape(s: str) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _verify_fcpxml(path: Path, want_clips: int, want_dur: float,
                   want_audio: int = 0) -> None:
    """导完立刻自检三件事，任何一条不对就抛——宁可任务失败，也别让人拿到坏工程。

    【#396】音轨也算 asset-clip，但它在 lane 上、不参与总时长：段数按「画面+音轨」
    一起核，时长只累加没有 lane 属性的那些。
    """
    import xml.etree.ElementTree as ET

    try:
        root = ET.parse(str(path)).getroot()
    except ET.ParseError as e:
        raise RuntimeError(f"FCPXML 不是良构 XML：{e}") from e
    clips = [e for e in root.iter() if e.tag in ("asset-clip", "clip")]
    if len(clips) != want_clips + want_audio:
        raise RuntimeError(
            f"FCPXML 段数对不上：写进 {len(clips)}（画面 {want_clips} + 音轨 {want_audio}）")

    def _secs(v: str | None) -> float:
        if not v:
            return 0.0
        v = v.strip()
        if v.endswith("s") and "/" in v:
            n, d = v[:-1].split("/")
            return float(n) / float(d or 1)
        if v.endswith("s"):
            return float(v[:-1])
        return float(v)

    total = sum(_secs(c.get("duration")) for c in clips if c.get("lane") is None)
    if abs(total - want_dur) > 0.5:
        raise RuntimeError(
            f"FCPXML 总时长与剪辑工程不一致：{total:.2f}s vs {want_dur:.2f}s")
