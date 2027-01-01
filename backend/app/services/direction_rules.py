"""导演思维 + 编剧思维的可执行判据（#428）。

来源：用户要求"从网上学习导演思维和编剧思维"。读完两类材料后只保留**能落成判据**的部分，
空泛的"要有张力""要抓人"一律不进代码：

① 导演侧——轴线 / 三镜头法 / 视线匹配（中文影视教材口径，`轴线规律 + 三角形原理`）
  · 关系轴线：两人对话时，机位只在轴线一侧 180° 内；越到另一侧就是越轴，
    画面里两人的朝向会"都朝同一边"，观众瞬间失去空间。
  · 三角形原理（三镜头法）：总角度（顶角/主机位，两人都在画面内，左侧始终是 A、右侧始终是 B）
    → 外反拍（过肩，一正一背）→ 内反拍（单人，各自与画外对手交流）→ 骑轴（主观）→ 平行（侧面）。
  · 视线匹配（eyeline match）：A 看画面右，切到 B 就必须看画面左；两人各自朝自己的对手看，
    不许看镜头。这条决定"两个人在不在同一个房间"。
  · 动作/景别顺接：相邻两镜**同景别 + 同机位角度**剪起来像跳格（画面几乎一样）；
    每换一镜要改景别或改角度，或切在动作上。

② 编剧侧——节拍与钩子（Save the Cat 的 beat 定义 + 竖屏短剧工艺）
  · beat = **变化瞬间**（一个决定、一个揭示、一次权力转移），不是"一场戏"。
    一场戏里没有 beat，这场就该删。
  · 单集三段（1 分钟集）：前 30 秒交代"为什么现在必须看"（冲突落地，不是介绍环境）；
    中段每一步都要加压（一句比一句狠，不许原地打转）；最后 30 秒把高潮**切开**，
    高潮前一刻收，给出"未完成感"。
  · 集末钩子五型：动作中断 / 信息差 / 选择 / 反转 / 证据。写不出类型 = 只是暂停，不是钩子。
  · 静音测试：关掉声音看前几秒，能不能说出"谁想要什么、卡在哪"。
    说不出来，说明钩子只挂在台词或音效上。

本模块只做**判定**，不改任何镜头数据；判据以 `warns` 为主（旧数据没有这些字段，
报错会把老集全部点亮）。真正硬的矛盾（同一人在同一场被要求看相反方向、又没声明越轴）才报 error。
"""
from __future__ import annotations

import json
import re

# ---------------------------------------------------------------- 常量

#: 场景内"建置镜"可用的景别：先让观众看清空间与站位的镜
ESTABLISH_SIZES = ("远景", "大全景", "全景", "中景")

#: 三镜头法的机位角色（写进提示词与账本，供人读）
ROLE_CLOSES = {
    "总角度": "两人都在画面内，左 A 右 B，交代空间与站位（顶角/主机位）",
    "外反拍": "过肩，一正一背，前景肩膀压边（外反拍）",
    "内反拍": "单人，与画外对手交流，视线朝画外（内反拍）",
    "骑轴": "机位在轴线上，代表对方的视点（主观镜头）",
    "平行": "两人侧身并列，各看各的画外（平行镜头）",
}

#: beat 的推进次序：只用来判"回退"，不做绝对对错
BEAT_ORDER = {
    "setup": 0, "establish": 0, "铺垫": 0, "建置": 0,
    "pressure": 1, "tension": 1, "加压": 1,
    "escalation": 2, "升级": 2, "conflict": 2, "冲突": 2,
    "turn": 3, "reversal": 3, "转折": 3, "反转": 3, "midpoint": 3,
    "hook": 4, "cliff": 4, "钩子": 4,
}

#: 集末钩子五型（写不出类型就是"暂停"，不是钩子）
HOOK_TYPES = {
    "action_cut": ("动作中断", r"手刚|刚要|刚碰|举到半空|推开门一半|刀刚|停在半空|伸出去|没说完|话没说完"),
    "info_gap": ("信息差", r"不知|并不知道|还不知道|瞒|只听到|欲言又止|欲说|藏着|没说出口"),
    "choice": ("选择", r"要么|还是|选|二选一|两个都|只能选"),
    "reversal": ("反转", r"竟是|原来是|不是.{0,6}而是|反而|转头|身份|真实身份|揭下"),
    "evidence": ("证据", r"证据|信|令牌|血迹|指纹|账本|名单|画像|玉佩|刀痕"),
}

#: 开场"冲突落地"的可见/可听证据（前 30 秒至少命中一条）
CONFLICT_RE = re.compile(
    r"质问|怒|吼|喝|骂|冷笑|威胁|逼|摔|砸|推|拽|抢|夺|跪|血|伤|刀|剑|剑光|鞭|掌|耳光|"
    r"不许|滚|凭什么|你算|敢|杀了|死|逃|追|拦|拦下|夺门|对峙|盯|咬牙|攥|发抖|退后|"
    r"扑|撞|踢|掐|擒|锁喉|剑锋|杀意|拒|顶撞|斥")

#: 动作写成笼统词（静音看不出来）
VAGUE_ACTION_RE = re.compile(r"^(站着|站立|看着|望着|沉默|等待|待着|走动|行走|出现|在场|笑了笑|微笑)$")

_DEFAULT = object()


def _g(shot, name, default=""):
    """兼容 dict 与 ORM 对象取值。"""
    if isinstance(shot, dict):
        v = shot.get(name, default)
    else:
        v = getattr(shot, name, default)
    return default if v is None else v


def _chars(shot) -> list[str]:
    raw = _g(shot, "characters_json", "") or _g(shot, "characters", "") or "[]"
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    try:
        v = json.loads(raw)
    except Exception:
        return [x.strip() for x in re.split(r"[,，、;；]", str(raw)) if x.strip()]
    if isinstance(v, list):
        return [str(x).strip() for x in v if str(x).strip()]
    return []


def _is_card(shot) -> bool:
    return bool(str(_g(shot, "card_kind", "") or "").strip())


def _dur(shot) -> float:
    try:
        return float(_g(shot, "duration", 0) or 0)
    except Exception:
        return 0.0


def _dlg(shot) -> str:
    return str(_g(shot, "dialogue", "") or "").strip()


def _dir_of(shot) -> str:
    """银幕方向归一：facing_left / facing_right / both / ''。

    【#428b】`both_face_each_other` 里既没有 left 也没有 right，
    早先版本只认 left/right 两个词，于是"双人镜写对了 both"反而被判成**缺失**——
    ep136 回填后 5 个 both 镜全被报「没写视线」。这里必须先认 both 系列词。
    """
    raw = str(_g(shot, "screen_direction", "") or "").strip().lower()
    if not raw:
        return ""
    if "both" in raw or "each_other" in raw or "对视" in raw or "互看" in raw:
        return "both"
    has_l = "left" in raw or "左" in raw
    has_r = "right" in raw or "右" in raw
    if has_l and has_r:
        return "both"
    if has_l:
        return "left"
    if has_r:
        return "right"
    if "away" in raw or "back" in raw:
        # 背身也是"有视线声明"，只是不朝向画外对手：按 right 记（不算缺失）
        return "right"
    return ""


def derive_screen_direction(cast, axis_left: str = "", axis_right: str = "") -> str:
    """从轴位**派生**视线方向（确定性，零 LLM）。

    为什么需要它：`SHOT_SCHEMA` 里加了 `screen_direction` 键、拆解「要求」里也写成了必填，
    但本地模型仍然整集不填（P47 ep2 慢档重拆两次：9 个正片镜都只有 1 个有值，
    原始输出里连这个键都不出现）。轴位 `axis_left/axis_right` 却是稳定的（9/9 全填），
    而"谁在画面左、谁在画面右"本身就把视线方向定死了——所以这个字段不该靠模型写，该由轴位算出来。

    规则（与三镜头法一致）：
    - 两人及以上同框 → `both_face_each_other`（左看右、右看左）；
    - 单人镜、此人在轴上左侧 → 对手在右，他看 `facing_right`；
    - 单人镜、此人在轴上右侧 → 对手在左，他看 `facing_left`；
    - 单人镜、此人不在轴位上（群像场/被围观）→ 按"画外对手在右"兜底 `facing_right`，
      理由：这句在出图里的作用只是"别看镜头"，方向猜反比留空好（留空 = 直视镜头）；
    - 无人物（空镜/卡）→ 空字符串。
    """
    names = [str(x).strip() for x in (cast or []) if str(x).strip()]
    if not names:
        return ""
    if len(names) >= 2:
        return "both_face_each_other"
    me = names[0]
    l = (axis_left or "").strip()
    r = (axis_right or "").strip()
    if l == me and r and r != me:
        return "facing_right"
    if r == me and l and l != me:
        return "facing_left"
    return "facing_right"


def eyeline_note(left: str, right: str) -> str:
    """给一句出图用的视线约束（两人对话镜）。

    画面左的人看画面右，画面右的人看画面左；两人都不看镜头。这是轴线规律在提示词里的最短落法。
    """
    a = left or "the figure on frame left"
    b = right or "the figure on frame right"
    return (f"{a} looks toward frame right, {b} looks toward frame left, "
            f"neither of them looks at the camera, both eyes level")


# ---------------------------------------------------------------- 导演侧审计

def audit_direction(shots, *, ref_warn: int = 6) -> dict:
    """轴线 / 三镜头法 / 顺接三条的审计。

    返回 {"errors": [...], "warns": [...], "stats": {...}}。
    """
    rows = [s for s in (shots or []) if not _is_card(s)]
    rows.sort(key=lambda s: int(_g(s, "idx", 0) or 0))
    errors: list[str] = []
    warns: list[str] = []
    no_mot: list[int] = []
    no_sd: list[int] = []

    # 按场分组
    scenes: dict[str, list] = {}
    for s in rows:
        scenes.setdefault(str(_g(s, "scene_no", "") or "-"), []).append(s)

    jumpcut = 0          # 同场相邻两镜 同景别 + 同角度
    dir_conflict = 0     # 同一人在同一场被要求看相反方向
    no_establish = 0     # 本场第一镜不是建置镜
    two_person_single = 0  # 双人镜被写成单一方向

    for sc, group in scenes.items():
        # D5 建置镜：本场第一镜必须能交代空间
        head = group[0]
        if str(_g(head, "shot_size", "") or "") not in ESTABLISH_SIZES:
            no_establish += 1
            warns.append(f"场 {sc} 第一镜是「{_g(head, 'shot_size', '')}」，不是建置镜："
                         f"观众还没看清空间就开始对话，后面每一镜都像悬空")
        # D1 跳格感
        for a, b in zip(group, group[1:]):
            sa, sb = str(_g(a, "shot_size", "")), str(_g(b, "shot_size", ""))
            aa, ab = str(_g(a, "camera_angle", "")), str(_g(b, "camera_angle", ""))
            if sa and sa == sb and aa and aa == ab and set(_chars(a)) & set(_chars(b)):
                jumpcut += 1
                warns.append(f"s{_g(a, 'idx')}→s{_g(b, 'idx')} 同景别同机位（{sa}/{aa}），"
                             f"剪起来像跳格：改角度或改景别，或切在动作上")
        # D3 视线方向冲突（按角色）
        seen: dict[str, tuple[int, str]] = {}
        cross = any(str(_g(s, "axis_cross", "") or "").strip() for s in group)
        for s in group:
            d = _dir_of(s)
            if not d or d == "both":
                continue
            cs = _chars(s)
            # 双人镜不参与"单人视线冲突"判定：它的方向由 D2 单独查（应是 both-facing）
            if len(cs) >= 2:
                continue
            who = cs[0] if cs else ""
            if not who:
                continue
            if who in seen:
                pidx, pd = seen[who]
                if pd != d and not cross:
                    dir_conflict += 1
                    errors.append(
                        f"{who} 在场 {sc} 被要求 s{pidx} 看{_zh(pd)}、s{_g(s, 'idx')} 看{_zh(d)}，"
                        f"中间没有 axis_cross 声明越轴：剪出来两人会朝同一边说话")

            else:
                seen[who] = (int(_g(s, "idx", 0) or 0), d)
        # D2 双人镜写单一方向
        for s in group:
            if len(_chars(s)) >= 2 and _dir_of(s) not in ("", "both"):
                two_person_single += 1
                warns.append(f"s{_g(s, 'idx')} 是双人镜，screen_direction 却是单方向"
                             f"「{_g(s, 'screen_direction', '')}」：两人对视应记 both-facing")

    # D4 动机缺失（只统计 + 抽样提示，不然老集会刷屏）
    for s in rows:
        if not str(_g(s, "camera_motivation", "") or "").strip():
            no_mot.append(int(_g(s, "idx", 0) or 0))
        if not _dir_of(s):
            no_sd.append(int(_g(s, "idx", 0) or 0))
    if no_mot:
        warns.append(f"{len(no_mot)} 镜没写 camera_motivation（这一刀为什么存在）："
                     f"s{','.join(str(x) for x in no_mot[:ref_warn])}"
                     + ("…" if len(no_mot) > ref_warn else ""))
    if no_sd:
        warns.append(f"{len(no_sd)} 镜没写 screen_direction（人物朝画面哪边看）："
                     f"s{','.join(str(x) for x in no_sd[:ref_warn])}"
                     + ("…" if len(no_sd) > ref_warn else ""))

    # D6 三镜头法覆盖：对话场是否只有"中景对中景"
    flat_dialog = 0
    for sc, group in scenes.items():
        dlg = [s for s in group if _dlg(s)]
        if len(dlg) < 2:
            continue
        sizes = {str(_g(s, "shot_size", "") or "") for s in dlg}
        if len(sizes) <= 1:
            flat_dialog += 1
            warns.append(f"场 {sc} 的 {len(dlg)} 个台词镜景别全一样（{next(iter(sizes))}）："
                         f"没有外反拍/内反拍的交替，对话像两个人各自念稿")

    stats = {
        "shots": len(rows),
        "scenes": len(scenes),
        "no_motivation": len(no_mot),
        "no_screen_direction": len(no_sd),
        "jumpcut": jumpcut,
        "dir_conflict": dir_conflict,
        "no_establish": no_establish,
        "two_person_single_dir": two_person_single,
        "flat_dialog": flat_dialog,
    }
    return {"errors": errors, "warns": warns, "stats": stats}


def _zh(d: str) -> str:
    return {"left": "左", "right": "右", "both": "对视"}.get(d, d or "?")


# ---------------------------------------------------------------- 编剧侧审计

def _hook_type(text: str) -> str:
    """按钩子五型识别一段文本（台词/动作）落在哪一型；识别不出返回空。"""
    t = text or ""
    for key, (_zh_name, pat) in HOOK_TYPES.items():
        if re.search(pat, t):
            return key
    return ""


def audit_story(shots, target_sec: float = 60.0, *, opening_sec: float = 30.0) -> dict:
    """节拍推进 / 单集三段 / 集末钩子五型 / 静音测试。

    `target_sec` 用来切"前 30 秒 / 最后 30 秒"两段（1 分钟集就是 30/30）。
    """
    rows = [s for s in (shots or []) if not _is_card(s)]
    rows.sort(key=lambda s: int(_g(s, "idx", 0) or 0))
    errors: list[str] = []
    warns: list[str] = []
    if not rows:
        return {"errors": [], "warns": [], "stats": {}}

    # —— 时间轴累加（按 duration 逐镜推进） ——
    t = 0.0
    marks = []
    for s in rows:
        d = _dur(s)
        marks.append((t, t + d, s))
        t += d
    total = t or float(target_sec or 60.0)
    op_end = min(opening_sec, total * 0.6) if total > 0 else opening_sec
    cl_start = max(0.0, total - min(opening_sec, total * 0.6))

    # S1 前 30 秒：冲突必须落地（画面或台词能看出"杠上了"）
    opening = [s for (a, b, s) in marks if a < op_end]
    hit = None
    for s in opening:
        blob = " ".join([_dlg(s), str(_g(s, "subject_action", "") or ""),
                         str(_g(s, "atmosphere", "") or "")])
        if CONFLICT_RE.search(blob) or str(_g(s, "beat", "") or "").lower() == "hook":
            hit = s
            break
    if opening and hit is None:
        warns.append(f"前 {int(op_end)} 秒（s{_g(opening[0], 'idx')}–s{_g(opening[-1], 'idx')}）"
                     f"没有能看出来的冲突：开场在交代环境/人情，不是在抛矛盾")

    # S5 静音测试：第 1 镜全靠声音才能读懂 → 竖屏留不住
    first = rows[0]
    act = str(_g(first, "subject_action", "") or "").strip()
    if not _dlg(first) and (not act or VAGUE_ACTION_RE.match(act)):
        warns.append(f"s{_g(first, 'idx')} 静音看不懂：既没台词也没具体动作"
                     f"（现在是「{act or '空'}」），关掉声音观众不知道谁想要什么")

    # S2 末 30 秒：必须有钩子（beat==hook 或 五型能识别）
    tail = [s for (a, b, s) in marks if b > cl_start]
    hook_hit, hook_kind = None, ""
    for s in reversed(tail):
        blob = " ".join([_dlg(s), str(_g(s, "subject_action", "") or ""),
                         str(_g(s, "beat", "") or "")])
        k = _hook_type(blob)
        if k or str(_g(s, "beat", "") or "").lower() in ("hook", "cliff"):
            hook_hit, hook_kind = s, (k or "beat_hook")
            break
    if tail and hook_hit is None:
        warns.append(f"最后 {int(min(opening_sec, total * 0.6))} 秒（s{_g(tail[0], 'idx')}–"
                     f"s{_g(tail[-1], 'idx')}）没有钩子：集末只是停下来，不是「未完成」")
    elif hook_hit is not None and hook_kind in HOOK_TYPES:
        pass

    # S3/S4：每场至少一个 beat，且 beat 不许回退
    scenes: dict[str, list] = {}
    for s in rows:
        scenes.setdefault(str(_g(s, "scene_no", "") or "-"), []).append(s)
    no_beat_scenes, back_steps = [], 0
    for sc, group in scenes.items():
        beats = [str(_g(s, "beat", "") or "").strip().lower() for s in group]
        if not any(beats):
            no_beat_scenes.append(sc)
            continue
        last, last_idx = -1, None
        for s, b in zip(group, beats):
            if b not in BEAT_ORDER:
                continue
            cur = BEAT_ORDER[b]
            if last >= 0 and cur < last:
                back_steps += 1
                warns.append(f"场 {sc} 的 beat 回退：s{last_idx}（{last}）→ s{_g(s, 'idx')}（{cur}）"
                             f"——加压之后又回到铺垫，观众会觉得在原地打转")
            if cur > last:
                last, last_idx = cur, _g(s, "idx")
    if no_beat_scenes:
        warns.append(f"场 {'/'.join(no_beat_scenes)} 一个 beat 都没写：没有变化瞬间的场次，"
                     f"删掉也不影响后面的故事")

    # beat 分布：全场只有一种 beat = 没有推进
    kinds = {str(_g(s, "beat", "") or "").strip().lower() for s in rows} - {""}
    if len(kinds) == 1 and len(rows) >= 6:
        warns.append(f"整集只用了 {len(rows)} 个「{next(iter(kinds))}」beat：没有任何推进或转折")

    # 台词密度（与 #426/#427 的时长口径互补：这里只看"说不说得完"）
    words = sum(len(re.sub(r"[（(].*?[)）]", "", _dlg(s))) for s in rows)
    stats = {
        "shots": len(rows),
        "total_sec": round(total, 1),
        "opening_hit": f"s{_g(hit, 'idx')}" if hit is not None else "",
        "hook_shot": f"s{_g(hook_hit, 'idx')}" if hook_hit is not None else "",
        "hook_type": hook_kind,
        "beat_kinds": sorted(kinds),
        "beat_backsteps": back_steps,
        "scenes_without_beat": len(no_beat_scenes),
        "dialogue_chars": words,
        "silent_first": not _dlg(first) and (not act or bool(VAGUE_ACTION_RE.match(act))),
    }
    return {"errors": errors, "warns": warns, "stats": stats}


# ---------------------------------------------------------------- 合并入口

def audit(shots, target_sec: float = 60.0) -> dict:
    """导演 + 编剧一起审，stats 合并，warns 加前缀便于阅读。"""
    d = audit_direction(shots)
    s = audit_story(shots, target_sec=target_sec)
    return {
        "errors": d["errors"] + s["errors"],
        "warns": [f"[导演] {x}" for x in d["warns"]] + [f"[编剧] {x}" for x in s["warns"]],
        "stats": {**d["stats"], **{f"story_{k}": v for k, v in s["stats"].items()}},
    }


def report(res: dict, limit: int = 6) -> str:
    """人读文本：给日志/前端复用。"""
    st = res.get("stats") or {}
    if not st:
        return "导演/编剧审计：无镜头"
    head = (f"导演/编剧审计 {st.get('shots', 0)} 镜"
            f"（{st.get('story_total_sec') or st.get('total_sec') or '?'}s）："
            f"缺动机 {st.get('no_motivation', 0)} / 缺视线 {st.get('no_screen_direction', 0)} / "
            f"跳格 {st.get('jumpcut', 0)} / 视线冲突 {st.get('dir_conflict', 0)} / "
            f"无建置镜场 {st.get('no_establish', 0)} / 平景别对话场 {st.get('flat_dialog', 0)}")
    hook = st.get("story_hook_type") or ""
    head += (f"｜开场 {st.get('story_opening_hit') or '—'} / "
             f"钩子 {st.get('story_hook_shot') or '—'}{('·' + hook) if hook else ''} / "
             f"beat 回退 {st.get('story_beat_backsteps', 0)}")
    lines = [head]
    for e in (res.get("errors") or [])[:limit]:
        lines.append(f"  ❌ {e}")
    for w in (res.get("warns") or [])[:limit]:
        lines.append(f"  ⚠ {w}")
    n = len(res.get("errors") or []) + len(res.get("warns") or [])
    if n > limit:
        lines.append(f"  …另有 {n - limit} 条")
    return "\n".join(lines)
