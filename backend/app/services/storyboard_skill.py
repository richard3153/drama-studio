"""结构化分镜 Skill 层（#333）：把"从故事到镜头"的专业流程补成可执行的几块。

用户口径（2026-12-20）把分镜 Skill 拆成九项能力，其中程序里**已经有**的是：
剧本结构化（层1 规则解析 + 层2 切镜）、镜头规划（3~6s/镜、cutting rules）、
构图设计（景别/机位/构图三层/运镜）、声音与转场（sfx/transition_in）、
连续性（#329 entry/exit state、#327 三闸门）、提示词组装（style_presets 六模块）。

**真正缺的是三块**，本模块补的正是这三块：
1. 视觉锚定 / 视觉宪法：项目级"色调 + 光比 + 风格 token + 画幅 + 镜头语言基线"，
   以前散在 Project 的几个字段里，从没以一段**可注入的文本**进过拆解提示词。
2. 镜头规划与时间预算：整集该有多少镜、每场分多少秒、总时长是否超标——
   以前只有"每镜 3~6s"的下限约束，没有集合层面的预算。
3. QA：景别/运镜分布是否失衡、提示词是否重复、时长总和是否离谱、每刀是否写了理由。

设计原则（沿用 director_skills 的教训）：这些都**只报告不改写**。
程序替 LLM 编一个理由/替它补一个景别，只会把"这刀没必要"掩盖掉。
"""
from __future__ import annotations

# 三层提示词范式（用户的第 7 项能力）。现有 assemble_shot_prompt 的六模块其实同构，
# 只是分组不同；这里把它命名清楚，让层 3 的 LLM 按"三层"思考，而不是九项平铺。
THREE_LAYER_HINT = (
    "画面描述按三层想：①**基础设定**（谁、在哪、什么时代与材质，跨镜必须一致）；"
    "②**氛围画质**（光从哪来、色温、反差、空气感，同场共用一套）；"
    "③**画面内容**（这一镜的一瞬间动作 + 景别 + 构图）。"
    "三层不许互相串：内容层不重新定义人物长相，画质层不为单镜单独换色调。"
)

# 景别/运镜分布的健康区间（整集口径）。超出只提示，不改镜。
_SIZE_BALANCE = {"远景": (0.03, 0.30), "全景": (0.05, 0.35), "中景": (0.15, 0.55),
                 "近景": (0.10, 0.40), "特写": (0.05, 0.35)}
_MOVE_CAP = 0.62        # 运镜镜占比上限：全片都在动 = 没有一处动是重要的


def constitution(db, project) -> str:
    """项目级视觉宪法（≤300 字），注入切镜与单镜两个 system。"""
    if project is None:
        return ""
    parts: list[str] = []
    ratio = (getattr(project, "aspect_ratio", "") or "9:16").strip()
    parts.append(f"画幅 {ratio}")
    # 风格 token：直接借风格锁，保证宪法与出图用的词是同一套（两处不一致等于没锁）
    try:
        from ..style_presets import get_style
        lock = str((get_style(getattr(project, "style_preset", "") or "anime_2d") or {})
                   .get("style_lock") or "")
        if lock:
            parts.append(f"风格 token：{lock[:120]}")
    except Exception:
        pass
    grade = (getattr(project, "light_grade", "") or "").strip()
    if grade:
        parts.append(f"全片色调/光影预设：{grade}")
    else:
        parts.append("色调：同一场次共用一套主光方向与色温，跨场才允许换调")
    parts.append("镜头语言基线：景别按 远→全→中→近→特 递进，跳级要有理由；"
                 "运镜必须有画面内的由头，写不出由头就是固定镜")
    parts.append("剪辑基线：每刀回答「为什么现在切」，理由写进 why；"
                 "写不出理由的镜头合并或删除")
    # 【#342】年代族硬约束：现代戏不许混古装器物，古装戏不许混现代器物。
    # 过去这条只写在槽位重铸里且只有单向（防玄幻出手机），
    # 于是现代都市戏里 LLM 自由发挥出油纸伞、铜器、古鞋。
    try:
        from ..style_vocab import era_family as _ef
        _fam = _ef(getattr(project, "genre", "") or "")
        if _fam == "modern":
            parts.append("年代族：当代现实（现代都市）——人物、道具、陈设一律是当下真实器物；"
                         "严禁油纸伞/铜器/竹简/灯笼/汉服/布靴/油灯等前现代物件")
        elif _fam == "period":
            parts.append("年代族：前现代（古装/玄幻/年代）——严禁手机/电脑/汽车/霓虹/电器"
                         "等现代器物与现代服装")
    except Exception:
        pass
    return "【视觉宪法·本片】" + "｜".join(parts)


def budget(total_sec: float, n_shots: int) -> dict:
    """整集时间预算：给出镜数合理区间与"当前是否超/欠"。只报告不改镜。"""
    total_sec = max(float(total_sec or 0), 1.0)
    lo = max(1, int(total_sec / 6.0))      # 上限 6s/镜
    hi = max(lo, int(total_sec / 3.0))     # 下限 3s/镜
    return {"total_sec": round(total_sec, 1), "shots": n_shots,
            "expect": [lo, hi], "over": n_shots > hi, "under": n_shots < lo,
            "avg": round(total_sec / max(n_shots, 1), 1)}


def qa(shots: list[dict], total_sec: float = 0.0) -> dict:
    """整集 QA（零 LLM）：分布、重复、理由、时长。返回结构化报告，供日志与前端。"""
    n = len(shots or [])
    if not n:
        return {"ok": False, "reason": "0 镜"}
    sizes: dict[str, int] = {}
    moves = 0
    no_why: list[int] = []
    dur = 0.0
    briefs: dict[str, int] = {}
    for i, s in enumerate(shots, 1):
        sz = str((s or {}).get("shot_size") or "").strip()
        if sz:
            sizes[sz] = sizes.get(sz, 0) + 1
        mv = str((s or {}).get("camera_move") or "固定").strip()
        if mv and mv != "固定":
            moves += 1
        if not str((s or {}).get("why") or (s or {}).get("cut_reason") or "").strip():
            no_why.append(i)
        try:
            dur += float((s or {}).get("duration") or 0)
        except (TypeError, ValueError):
            pass
        b = str((s or {}).get("brief") or "").strip()
        if b:
            briefs[b] = briefs.get(b, 0) + 1

    skew = []
    for sz, (lo, hi) in _SIZE_BALANCE.items():
        r = sizes.get(sz, 0) / n
        if r and (r < lo or r > hi):
            skew.append(f"{sz}{r:.0%}")
    dup = [b for b, c in briefs.items() if c >= 2]
    bud = budget(total_sec or dur, n)
    return {
        "shots": n,
        "sizes": sizes,
        "size_skew": skew,
        "move_ratio": round(moves / n, 2),
        "move_over": (moves / n) > _MOVE_CAP,
        "no_why": no_why,
        "dup_briefs": dup[:5],
        "duration_sum": round(dur, 1),
        "budget": bud,
        "ok": not (no_why or dup or skew or (moves / n) > _MOVE_CAP),
    }


def audit(shots: list[dict], total_sec: float = 0.0, name: str = "") -> dict:
    """合并审计（#335）：分布 / 预算 / 缺理由 / 套话理由 / 重复 brief，一次说完。

    #332 的 `plan_lint` 与 #333 的 `qa` 都在查"这刀有没有写理由"，口径还不同；
    合成一处后日志只出一条，前端也只需读一个结构。
    """
    r = qa(shots, total_sec)
    empty, weak = [], []
    cam_warn: list[str] = []
    try:
        from .director_thinking import plan_lint
        _l = plan_lint(shots)
        empty, weak = list(_l.get("empty") or []), list(_l.get("weak") or [])
        cam_warn = list(_l.get("camera") or [])
    except Exception:
        pass
    no_why = sorted(set(r.get("no_why") or []) | set(empty))
    r["no_why"] = no_why
    r["weak_why"] = weak
    # 【#429j4】运镜检查只报告，不进 ok：ok 现在是"这刀有没有写理由/景别是否失衡"，
    # 把运镜偏好并进去会让 ok 常 False，反而没人认真看。
    r["camera_warn"] = cam_warn
    r["name"] = name
    r["ok"] = not (no_why or weak or r["dup_briefs"] or r["size_skew"] or r["move_over"])
    return r


def format_report(r: dict, name: str = "") -> str:
    if not r or r.get("shots") is None:
        return ""
    lines = [f"[#335] 分镜审计{('·' + name) if name else ''}：{r['shots']} 镜，"
             f"时长合计 {r['duration_sum']}s（预算 {r['budget']['expect']} 镜，"
             f"均 {r['budget']['avg']}s/镜）"]
    if r["no_why"]:
        lines.append(f"  · 缺切镜理由 {len(r['no_why'])} 镜：{r['no_why'][:10]}")
    if r.get("weak_why"):
        lines.append(f"  · 理由像套话（好看/氛围/过渡）{len(r['weak_why'])} 镜："
                     f"{r['weak_why'][:8]}")
    if r["dup_briefs"]:
        lines.append(f"  · 重复 brief：{r['dup_briefs']}")
    if r["size_skew"]:
        lines.append(f"  · 景别分布异常：{r['size_skew']}")
    if r["move_over"]:
        lines.append(f"  · 运镜占比 {r['move_ratio']:.0%} 过高（上限 {_MOVE_CAP:.0%}）："
                     "全片都在动 = 没有一处动是重要的")
    for w in (r.get("camera_warn") or []):
        lines.append(f"  · {w}")
    if r["budget"]["over"]:
        lines.append(f"  · 镜数超出预算上限 {r['budget']['expect'][1]}（实际 {r['shots']}）")
    return "\n".join(lines)