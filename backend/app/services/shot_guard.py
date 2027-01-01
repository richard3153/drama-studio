"""镜头账本守卫（Shot Guard）—— 零 LLM 的声明式不变量校验（#345）。

设计原则（沿用 `storyboard_skill` / `director_skills` 的教训）：
**只报告，不改写**。程序替 LLM 补一个依赖、替它改一个景别，只会把
"这一刀本来就没理由"掩盖成"看起来合规"。所以这里全部输出
`errors` / `warns` 两类文本，修不修由上层决定。

九项校验
--------
1. 自己依赖自己；
2. 依赖指向不存在的镜号；
3. 依赖成环（Kahn 跑不完即环，报出环上的镜号）；
4. 被依赖的镜排在本镜之后（顺序违规；`order_shots()` 能修，因此只记 warn）；
5. `size_limit` 与 `shot_size` 冲突（"禁特写"却给了特写 / "只准中景近景"却给了全景）；
6. `task` 是 `reveal` / `insert` 却没写 `visible_evidence`（这一镜的目的是"让观众看见"，
   不写看见什么，模型只会给一个气氛镜）；
7. 承接断链：上一镜写了 `exit_state`，本镜 `entry_state` 是空的（#329 的机制要求有值）；
8. 道具凭空出现：本镜 `props` 里有上一镜没有的东西，且本镜既无 `visible_evidence`
   也没声明依赖（P21 的"雨伞凭空出现"就是这一类）；
9. 生成前置闸（`gate()`）：本镜依赖的镜还没出首帧 —— 此时生成下游只会拿错的参考。

第 6、8 项跟 `strict` 开关走：这两个字段都是 #345 新增的，老项目重拆之前
账本一行都没有，硬报就是纯噪音（P21 24 镜会报 14 条）。`strict=None` 时
按"本集账本有没有数据"自动判定，重拆过的集才开。

第 4 项为什么只是 warn：依赖顺序错不影响"这集能不能拍"，只影响"先拍谁"；
第 2/3 项是 error：那种依赖图根本排不出顺序，必须先修账本。

与 cinema-dna 的关系
--------------------
校验维度的**思路**参考了公开的 `cinema-dna-21x9x3`（镜头账本 + 声明式不变量 +
"只校验声明的结构，不评判画面语义"）。该仓库无许可证，因此这里没有复制它的代码
或文案，只按本项目的数据结构重新实现。详见 `docs/shot_ledger.md`。
"""
from __future__ import annotations

import json
import re

from . import shot_ledger as L

# 由远到近。与 director_pass.SIZE_ORDER 同序，两处必须一致。
SIZES = ["远景", "全景", "中景", "近景", "特写"]

# "禁特写" / "不许特写" / "不要特写"
_RE_BAN = [(re.compile(rf"(?:禁|不许|不要|不得|避免|别给)[^，,。；;]{{0,6}}{s}"), s) for s in SIZES]
# "只准中景" / "只能近景" / "只拍中景" / "仅中景"
_RE_ALLOW = [(re.compile(rf"(?:只准|只能|只拍|只许|仅限|仅)[^，,。；;]{{0,6}}{s}"), s) for s in SIZES]


def parse_size_limit(text: str) -> tuple[set[str], set[str]]:
    """景别限制文本 → (允许集合, 禁止集合)。两个集合都可能为空 = 没有可判定的限制。"""
    t = str(text or "")
    allow: set[str] = set()
    ban: set[str] = set()
    for pat, s in _RE_BAN:
        if pat.search(t):
            ban.add(s)
    for pat, s in _RE_ALLOW:
        if pat.search(t):
            allow.add(s)
    # "只准中景/近景" 这种用斜杠并列的，后半段不带"只准"，补一次
    if allow:
        for s in SIZES:
            if s in t and s not in ban:
                # 只把出现在 allow 首项之后的景别算进来，避免把"不许特写"里的特写也算成允许
                first = min(t.find(a) for a in allow)
                if t.find(s) > first:
                    allow.add(s)
    return allow, ban


def _props(s) -> list[str]:
    try:
        v = json.loads(getattr(s, "props_json", "") or "[]")
        return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []
    except Exception:
        return []


def _is_ok(path, project_id=None) -> bool:
    """产物是否存在（复用 shot_service 的判定口径之外的轻量版：只管文件在不在）。"""
    try:
        from pathlib import Path
        if not path:
            return False
        return Path(str(path)).exists()
    except Exception:
        return False


def check(db, episode_id: int, shots=None, strict: bool | None = None) -> dict:
    """整集校验。`shots` 不传就自己查（按 idx 排序）。

    `strict`：是否把"目的镜没写可见证据"当提示报出来。
    默认 `None` = 自动：**该集账本一行数据都没有就跳过这一项**。
    为什么要这个开关：`visible_evidence` 是 #345 才有的字段，老项目重拆之前
    24 镜里 14 个 reveal/insert 都会报"没写证据"，那是噪音不是缺陷
    （字段本来就不存在）；重拆过、账本有行的集才说明这套机制在跑。
    """
    if shots is None:
        from sqlalchemy import select
        from ..db import Shot
        shots = db.scalars(select(Shot).where(Shot.episode_id == episode_id)
                           .order_by(Shot.idx)).all()
    shots = sorted(list(shots or []), key=lambda s: s.idx)
    # 【#369】片头/片尾集数卡不是剧作镜头（没有依赖/景别/承接语义），
    # 混进校验会稳定报出"片尾卡没写 entry_state"这种假缺陷。
    shots = [s for s in shots if not (getattr(s, "card_kind", "") or "").strip()]
    ledger = L.load(db, episode_id)
    if strict is None:
        strict = bool(ledger)
    errors: list[str] = []
    warns: list[str] = []
    by_idx = {s.idx: s for s in shots}
    idxs = set(by_idx)

    # ① 依赖图基本合法性
    deps: dict[int, list[int]] = {}
    for s in shots:
        raw = ledger.get(s.idx, {}).get("depends_on") or []
        if s.idx in raw:
            errors.append(f"s{s.idx} 依赖自己")
        deps[s.idx] = [x for x in raw if x != s.idx]
    for s in shots:
        for d in deps[s.idx]:
            if d not in idxs:
                errors.append(f"s{s.idx} 依赖 s{d}，但本集没有 s{d}")
    deps = {k: [d for d in v if d in idxs] for k, v in deps.items()}

    # ② 成环
    cyc = _find_cycle(deps)
    if cyc:
        errors.append("依赖成环：" + " → ".join(f"s{x}" for x in cyc))

    # ③ 顺序违规
    for s in shots:
        for d in deps[s.idx]:
            if d > s.idx:
                warns.append(f"s{s.idx} 依赖 s{d}（在本镜之后）；用拓扑顺序出图可解，剪辑顺序不变")

    # ④ 景别硬限制
    for s in shots:
        lim = (ledger.get(s.idx, {}).get("size_limit") or "").strip()
        if not lim:
            continue
        allow, ban = parse_size_limit(lim)
        size = (s.shot_size or "").strip()
        if not size:
            continue
        if size in ban:
            errors.append(f"s{s.idx} 限制「{lim}」，实际给了 {size}")
        elif allow and size not in allow:
            errors.append(f"s{s.idx} 限制「{lim}」（只允许 {'/'.join(sorted(allow))}），实际给了 {size}")

    # ⑤ 目的镜必须有可见证据（老项目没有这个字段，strict 关掉时跳过）
    if strict:
        for s in shots:
            ev = (ledger.get(s.idx, {}).get("visible_evidence") or "").strip()
            task = (getattr(s, "task", "") or "").strip()
            if task in ("reveal", "insert") and not ev:
                warns.append(f"s{s.idx} 是 {task} 镜但没写 visible_evidence（观众该看见什么没写）")

    # ⑥ 承接断链（只查"上一镜写了、这一镜没写"，不猜语义）
    prev = None
    for s in shots:
        if prev is not None and (prev.scene_no or "") == (s.scene_no or ""):
            pe = (getattr(prev, "exit_state_cn", "") or getattr(prev, "exit_state", "") or "").strip()
            ce = (getattr(s, "entry_state_cn", "") or getattr(s, "entry_state", "") or "").strip()
            if pe and not ce:
                warns.append(f"s{s.idx} 没写 entry_state，而 s{prev.idx} 的 exit_state 是「{pe[:20]}」")
        prev = s

    # ⑦ 道具凭空出现（只在"上一镜手里有东西"的前提下判：上镜是空镜时
    #   新道具登场是正常的剧情引入，不是复用错了）。跟着 strict 一起开关：
    #   老项目的 props 是"场景里有什么"的混合清单，不区分持有与布景，
    #   重拆前拿它判"凭空出现"会一路误报。
    if strict:
        prev = None
        for s in shots:
            cur = set(_props(s))
            old = set(_props(prev)) if prev is not None else set()
            new = cur - old
            if new and old:
                ev = (ledger.get(s.idx, {}).get("visible_evidence") or "").strip()
                if not ev and not deps[s.idx]:
                    warns.append(f"s{s.idx} 新出现道具 {'/'.join(sorted(new))}，"
                                 f"既没 visible_evidence 也没声明依赖（来源不明）")
            prev = s

    # ⑧ 导演级交付自检（2026-12-30 用户口径，见 `director_vocab`）：
    #    台词字数超该镜时长、无台词无独白却超 3 秒、动作写成笼统词、
    #    "场景同前"式偷懒、sfx 整集空缺。这一组看的是**文字红线**，
    #    和上面 ①-⑦ 的结构校验互补：那组问"这一刀该不该存在"，这组问"这张卡写得对不对"。
    dv_stats: dict = {}
    try:
        from . import director_vocab as DV
        import json as _json
        import re as _re

        # 【#428】档位自适应：无台词镜红线随节奏档走。
        # 慢节奏档（#426，用户拍板 6-8 秒/镜）里 6 秒静场镜是合规的，按 std 的 3 秒判会刷出假错误。
        # 判据只用数据本身：本集非卡镜的**中位镜长 ≥5.5 秒**即视为慢档，红线放到 8 秒且降级为提示。
        _durs = sorted(float(getattr(s, "duration", 0) or 0) for s in shots
                       if not (getattr(s, "card_kind", "") or "").strip())
        _med = _durs[len(_durs) // 2] if _durs else 0.0
        _silent_max: float = 8.0 if _med >= 5.5 else 0.0

        def _props_of(s) -> list[str]:
            """道具名列表（跨镜衔接自检用）：props_json 可能是 dict 列表或纯文本。"""
            raw = getattr(s, "props_json", "") or ""
            if not raw:
                return []
            try:
                v = _json.loads(raw)
            except Exception:
                return [x.strip() for x in _re.split(r"[,，、;；]", str(raw)) if x.strip()]
            out: list[str] = []
            if isinstance(v, list):
                for it in v:
                    if isinstance(it, str):
                        out.append(it)
                    elif isinstance(it, dict):
                        for k in ("name", "名称", "prop", "item", "title", "label"):
                            if it.get(k):
                                out.append(str(it[k]))
                                break
            return out

        dv = DV.audit_shots([{
            "idx": s.idx,
            "scene_no": getattr(s, "scene_no", None),
            "props": _props_of(s),
            "duration": getattr(s, "duration", 0),
            "dialogue": getattr(s, "dialogue", "") or "",
            "sfx": getattr(s, "sfx", "") or "",
            "subject_action": getattr(s, "subject_action", "") or "",
            "composition": getattr(s, "composition", "") or "",
            "light": getattr(s, "light", "") or "",
            "atmosphere": getattr(s, "atmosphere", "") or "",
            "shot_size": getattr(s, "shot_size", "") or "",
            "camera_move": getattr(s, "camera_move", "") or "",
        } for s in shots], silent_max=_silent_max)
        errors.extend(dv["errors"])
        # 提示类会很多（老集几乎每镜都没写 sfx）：只放前 12 条，其余折叠成一行，
        # 完整清单走 /api/episodes/{eid}/director-audit
        _w = dv["warns"]
        warns.extend(_w[:12])
        if len(_w) > 12:
            warns.append(f"…另有 {len(_w) - 12} 条导演级提示（台词字数/动作/音效），"
                         f"完整清单见 /api/episodes/{episode_id}/director-audit")
        dv_stats = dv["stats"]
    except Exception as _e:      # 自检失败不能把整集结构校验一起带崩
        print(f"[director_vocab] 导演级自检跳过：{_e}", flush=True)

    # ⑨ 导演 / 编剧判据（#428）：轴线与视线、三镜头法覆盖、跳格感、beat 推进、
    #    集末钩子五型、静音测试。和 ⑧ 的分工：⑧ 查"这张卡写得对不对"（台词字数等红线），
    #    这里查"这一刀剪出来连不连"——两镜之间观众会不会突然不知道自己在看哪儿。
    dr_stats: dict = {}
    try:
        from . import direction_rules as DR
        dr = DR.audit([{
            "idx": s.idx,
            "scene_no": getattr(s, "scene_no", None),
            "shot_size": getattr(s, "shot_size", "") or "",
            "camera_angle": getattr(s, "camera_angle", "") or "",
            "camera_motivation": getattr(s, "camera_motivation", "") or "",
            "screen_direction": getattr(s, "screen_direction", "") or "",
            "axis_cross": getattr(s, "axis_cross", "") or "",
            "characters_json": getattr(s, "characters_json", "") or "[]",
            "dialogue": getattr(s, "dialogue", "") or "",
            "subject_action": getattr(s, "subject_action", "") or "",
            "atmosphere": getattr(s, "atmosphere", "") or "",
            "beat": getattr(s, "beat", "") or "",
            "duration": getattr(s, "duration", 0) or 0,
        } for s in shots], target_sec=0)
        errors.extend(dr["errors"])
        _dw = dr["warns"]
        warns.extend(_dw[:10])
        if len(_dw) > 10:
            warns.append(f"…另有 {len(_dw) - 10} 条导演/编剧提示（轴线/动机/beat/钩子），"
                         f"完整清单见 /api/episodes/{episode_id}/director-audit")
        dr_stats = dr["stats"]
    except Exception as _e:
        print(f"[direction_rules] 导演/编剧审计跳过：{_e}", flush=True)

    stats = {
        "episode_id": episode_id,
        "shots": len(shots),
        "ledger_rows": len(ledger),
        "ledger_active": bool(ledger),
        "evidence_check": bool(strict),
        "deps": sum(1 for v in deps.values() if v),
        "size_limited": sum(1 for s in shots if (ledger.get(s.idx, {}).get("size_limit") or "").strip()),
        "evidence": sum(1 for s in shots if (ledger.get(s.idx, {}).get("visible_evidence") or "").strip()),
        "director": dv_stats,
        "direction": dr_stats,
    }
    return {"errors": errors, "warns": warns, "stats": stats}


def _find_cycle(deps: dict[int, list[int]]) -> list[int]:
    """返回一条环（含首尾同点），无环返回 []。"""
    color: dict[int, int] = {}
    stack: list[int] = []

    def dfs(u: int) -> list[int]:
        color[u] = 1
        stack.append(u)
        for v in deps.get(u, []):
            if color.get(v, 0) == 0:
                got = dfs(v)
                if got:
                    return got
            elif color.get(v) == 1:
                i = stack.index(v)
                return stack[i:] + [v]
        stack.pop()
        color[u] = 2
        return []

    for u in deps:
        if color.get(u, 0) == 0:
            got = dfs(u)
            if got:
                return got
    return []


def order_shots(shots, ledger: dict[int, dict]):
    """稳定拓扑排序：**没有任何依赖时原样返回**，有依赖时只保证"被依赖者在前"，
    其余镜的相对次序保持 idx 升序（即老行为完全不变）。

    为什么只在这里做：`batch_videos` / `batch_frames` 的遍历顺序就是 GPU 排队顺序，
    改顺序会改视频编号与日志，但对"剪辑顺序"没有任何影响（EDL 按 idx 排）。
    """
    shots = list(shots or [])
    if not shots:
        return shots
    deps: dict[int, list[int]] = {}
    idxs = {s.idx for s in shots}
    for s in shots:
        d = [x for x in (ledger.get(s.idx, {}).get("depends_on") or []) if x in idxs and x != s.idx]
        deps[s.idx] = d
    if not any(deps.values()):
        return shots
    by_idx = {s.idx: s for s in shots}
    done: set[int] = set()
    out = []
    remaining = sorted(idxs)
    # 环会让 remaining 卡住：剩下的按 idx 直接追加（校验器已经报过环）
    guard = 0
    while remaining and guard <= len(idxs) + 1:
        guard += 1
        progressed = False
        for i in list(remaining):
            if all(d in done for d in deps.get(i, [])):
                out.append(by_idx[i])
                done.add(i)
                remaining.remove(i)
                progressed = True
        if not progressed:
            break
    out.extend(by_idx[i] for i in remaining)
    return out


def gate(db, shot_id: int) -> list[str]:
    """单镜生成前置闸：依赖的镜还没出首帧 → 返回警告（**不阻塞**，由调用方决定）。"""
    from sqlalchemy import select
    from ..db import Shot
    s = db.get(Shot, shot_id)
    if s is None:
        return []
    ledger = L.load(db, s.episode_id)
    deps = [d for d in (ledger.get(s.idx, {}).get("depends_on") or []) if d != s.idx]
    if not deps:
        return []
    rows = db.scalars(select(Shot).where(Shot.episode_id == s.episode_id,
                                         Shot.idx.in_(deps))).all()
    by_idx = {r.idx: r for r in rows}
    out = []
    for d in deps:
        r = by_idx.get(d)
        if r is None:
            out.append(f"依赖 s{d} 不在本集")
        elif not _is_ok(getattr(r, "first_frame_path", "")):
            out.append(f"依赖 s{d} 还没出首帧，现在生成 s{s.idx} 会拿不到它作为参考")
    return out


def report(res: dict, limit: int = 8) -> str:
    """校验结果 → 人读文本（日志/前端共用）。"""
    st = res.get("stats") or {}
    errs = res.get("errors") or []
    wns = res.get("warns") or []
    head = (f"镜头账本 s{st.get('shots', '?')} 镜："
            f"依赖 {st.get('deps', 0)} 处 / 景别限制 {st.get('size_limited', 0)} 镜 / "
            f"可见证据 {st.get('evidence', 0)} 镜"
            + ("" if st.get("evidence_check") else "（未启用：本集还没按账本重拆）"))
    lines = [head]
    dv = st.get("director") or {}
    if dv.get("shots"):
        lines.append(
            f"  导演级：台词超字数 {dv.get('dialogue_over', 0)} 镜 / "
            f"独白超字数 {dv.get('monologue_over', 0)} 镜 / "
            f"无台词镜超 3 秒 {dv.get('silent_over', 0)} 镜 / "
            f"动作笼统 {dv.get('vague_action', 0)} 镜 / 缺音效 {dv.get('no_sfx', 0)} 镜")
    dr = st.get("direction") or {}
    if dr.get("shots"):
        lines.append(
            f"  导演/编剧：缺动机 {dr.get('no_motivation', 0)} 镜 / 缺视线 {dr.get('no_screen_direction', 0)} 镜 / "
            f"跳格 {dr.get('jumpcut', 0)} 处 / 视线冲突 {dr.get('dir_conflict', 0)} 处 / "
            f"无建置镜场 {dr.get('no_establish', 0)} / 平景别对话场 {dr.get('flat_dialog', 0)}"
            f"｜开场 {dr.get('story_opening_hit') or '—'} / "
            f"钩子 {dr.get('story_hook_shot') or '—'}")
    if not errs and not wns:
        lines.append("  ✅ 无结构性错误")
        return "\n".join(lines)
    for e in errs[:limit]:
        lines.append(f"  ❌ {e}")
    if len(errs) > limit:
        lines.append(f"  ❌ …另有 {len(errs) - limit} 条错误")
    for w in wns[:limit]:
        lines.append(f"  ⚠ {w}")
    if len(wns) > limit:
        lines.append(f"  ⚠ …另有 {len(wns) - limit} 条提示")
    return "\n".join(lines)