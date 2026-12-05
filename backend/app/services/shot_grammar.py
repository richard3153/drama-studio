"""镜头语法硬约束（#136）：把"分镜衔接生硬"变成可计算的规则。

背景（实测）：ep1 拆出 14 镜里 8 个特写、9 个 hard_cut，同一场 ICU 病房全是
"固定机位人脸特写 + 硬切"，观众看到的就是一张脸切另一张脸——不是故事不好，
是**镜头序列没有语法**。LLM 拆镜的 prompt 里其实写了插入镜、视线匹配、
动作接戏、景别递进，但它只当"建议"，产出仍是特写套特写。

所以这里做三件确定性的事（不依赖 LLM，可单测）：
1. audit()              体检：尺度塌陷 / 硬切过载 / 缺插入镜 / 缺定场 / 节奏平；
2. enforce_transitions() 按"动作接戏 / 视线匹配 / 尺度跳变 / 换场"重标 transition_in，
   顺便把 hard_cut 占比压到 55% 以下——转场词会进视频提示词，标对就真的软下来；
3. plan_inserts()       列出该补的过渡件（环境空镜 / 手部道具插入），给分镜页"一键补"用。

参考样本：《持械入宋》S1E1（135s/37 个切点，平均 3.6s/镜，最短 0.27s 快切簇）——
它的平滑不是靠转场特效，而是靠 全景/中景/大特写/手部插入 反复跳尺度，
再用手部道具与主观镜做视线连接。本模块的规则就是按这个样本反推的。
"""
from __future__ import annotations

import re

# 景别 → 尺度级别（数字越大越近）。层级差 ≥2 才算"跳尺度"，≥3 是"大跳"。
SCALE_LEVEL: dict[str, float] = {
    "大远景": -1.0, "远景": 0.0, "大全景": 0.5, "全景": 1.0,
    "中全景": 1.5, "中景": 2.0, "中近景": 2.5, "近景": 3.0,
    "特写": 4.0, "大特写": 4.5, "细节": 4.5, "空镜": 0.0, "插入": 4.2,
}
# 任务默认尺度：定场靠后撤，插入靠贴近，过渡取中段
TASK_SCALE = {"establish": 1.0, "insert": 4.2, "transition": 1.5}

EYELINE_KW = ("看向", "望着", "盯着", "望向", "瞥", "扫视", "凝视", "注视",
              "look at", "looks at", "stare", "stares", "gaze", "glance")
ACTION_LINK_KW = ("递", "接", "推", "拉", "抓", "握", "举", "扔", "撕", "按", "扯",
                  "接过", "转身", "俯身", "伸手", "掏", "抽", "扣", "拉开", "合上",
                  "hand over", "grab", "reach", "pull", "push", "press", "lift")


def scale_of(shot: dict) -> float:
    """镜头尺度级别：shot_size 优先，缺/未知时按 task 兜底，再缺按中景。"""
    size = (shot.get("shot_size") or "").strip()
    if size in SCALE_LEVEL:
        return SCALE_LEVEL[size]
    task = (shot.get("task") or "").strip().lower()
    if task in TASK_SCALE:
        return TASK_SCALE[task]
    for k, v in SCALE_LEVEL.items():      # "中景（腰上）" 这类带修饰的写法
        if k and k in size:
            return v
    return 2.0


def _blob(shot: dict) -> str:
    return " ".join(str(shot.get(k) or "") for k in
                    ("action", "blocking", "character_path", "dialogue", "atmosphere"))


def _scene_key(shot: dict) -> tuple:
    return (shot.get("scene_name") or "", shot.get("tod") or "")


def _is_insert(shot: dict) -> bool:
    return (shot.get("task") or "").strip().lower() == "insert"


def _is_establish(shot: dict) -> bool:
    return (shot.get("task") or "").strip().lower() == "establish" or scale_of(shot) <= 1.0


# ---------------- 1. 体检 ----------------

def audit(shots: list[dict]) -> dict:
    """返回 {ok, issues[], stats{}}。issues 每条都能落到具体镜号，方便前端点进去改。"""
    issues: list[dict] = []
    if not shots:
        return {"ok": True, "issues": [], "stats": {}}

    scales = [scale_of(s) for s in shots]
    cuts = [(s.get("transition_in") or "").strip().lower() or "hard_cut" for s in shots]
    durs = [int(s.get("duration") or 4) for s in shots]

    # a) 尺度塌陷：连续 3 镜以上同一景别
    run_start, run_len = 0, 1
    for i in range(1, len(scales) + 1):
        same = i < len(scales) and abs(scales[i] - scales[run_start]) < 0.01 \
            and _scene_key(shots[i]) == _scene_key(shots[run_start])
        if same:
            run_len += 1
            continue
        if run_len >= 3:
            issues.append({
                "code": "flat_scale", "severity": "high",
                "shots": [shots[j]["idx"] for j in range(run_start, run_start + run_len)],
                "detail": f"连续 {run_len} 镜都是 {shots[run_start].get('shot_size')}，"
                          f"同尺度硬切看着像同一张图在抖",
                "fix": "中间那镜改成插入镜（手部/道具特写）或换机位，把尺度拉开",
            })
        run_start, run_len = i, 1

    # b) 硬切过载
    hard = sum(1 for c in cuts[1:] if c in ("hard_cut", ""))
    ratio = hard / max(len(shots) - 1, 1)
    if ratio > 0.55:
        issues.append({
            "code": "hard_cut_heavy", "severity": "high",
            "shots": [s["idx"] for s, c in zip(shots, cuts) if c in ("hard_cut", "")],
            "detail": f"硬切 {hard}/{len(shots) - 1} = {ratio:.0%}，参考样本的平滑度"
                      f"靠的是动作接戏与视线匹配，不是全部直切",
            "fix": "点「应用转场修正」，按动作/视线自动重标 match_cut / object_pass",
        })

    # c) 全片没有插入镜
    if not any(_is_insert(s) for s in shots):
        issues.append({
            "code": "no_insert", "severity": "mid", "shots": [],
            "detail": "全片没有一个插入镜（手部/道具/屏幕特写）——"
                      "参考样本几乎每 3-5 镜就有一个，用来换气并连接视线",
            "fix": "用「补过渡画面」插 1-2 个 1-2s 插入镜",
        })

    # d) 场景首镜没有定场
    seen_scene: set = set()
    for s in shots:
        key = _scene_key(s)
        if key in seen_scene:
            continue
        seen_scene.add(key)
        if not _is_establish(s) and len(shots) > 3:
            issues.append({
                "code": "no_establish", "severity": "mid", "shots": [s["idx"]],
                "detail": f"场景「{s.get('scene_name')}」开场是 {s.get('shot_size')}，没有定场镜",
                "fix": "场景首镜用全景/远景交代空间，或在该镜前插一个环境空镜",
            })
            break

    # e) 大跳尺度却硬切
    for i in range(1, len(shots)):
        jump = abs(scales[i] - scales[i - 1])
        if jump >= 3 and cuts[i] in ("hard_cut", ""):
            issues.append({
                "code": "big_jump", "severity": "high", "shots": [shots[i - 1]["idx"], shots[i]["idx"]],
                "detail": f"s{shots[i-1]['idx']}→s{shots[i]['idx']} 尺度跳 {jump:g} 级还硬切，"
                          f"眼睛会顿一下",
                "fix": "标 match_cut（构图匹配）或插一个 0.8s 过渡镜",
            })

    # f) 节奏平：时长没起伏
    if len(durs) >= 6:
        mean = sum(durs) / len(durs)
        var = sum((d - mean) ** 2 for d in durs) / len(durs)
        if var ** 0.5 < 0.8 and min(durs) >= 3:
            issues.append({
                "code": "flat_rhythm", "severity": "mid", "shots": [],
                "detail": f"镜长 {min(durs)}-{max(durs)}s 几乎没有起伏（参考样本有 0.3s 快切簇）",
                "fix": "爆点段压到 1-2s 连切，情绪段放 4-6s 长镜",
            })

    stats = {
        "shots": len(shots),
        "avg_duration": round(sum(durs) / len(durs), 2),
        "hard_cut_ratio": round(ratio, 3),
        "scales": {str(s): scales.count(s) for s in sorted(set(scales))},
        "inserts": sum(1 for s in shots if _is_insert(s)),
    }
    return {"ok": not any(i["severity"] == "high" for i in issues),
            "issues": issues, "stats": stats}


# ---------------- 2. 转场重标 ----------------

def _pick_transition(prev: dict, cur: dict) -> tuple[str, str]:
    """返回 (transition, 理由)。只产出 TRANSITIONS 里真能注入提示词的值。"""
    if _scene_key(prev) != _scene_key(cur):
        if (prev.get("tod") or "") != (cur.get("tod") or ""):
            return "light_flash", "换景+跨时段：光闪过场最省事也最不假"
        if abs(scale_of(prev) - scale_of(cur)) >= 2:
            return "object_pass", "换景且尺度差大：用前景遮挡物带过去"
        return "whip_pan", "换景：甩镜把两个空间缝上"

    # 同场景
    if _is_insert(cur) and any(k in _blob(prev).lower() for k in EYELINE_KW):
        return "match_cut", "上镜有视线指向，本镜是插入镜：视线匹配"
    if _is_insert(cur) or _is_insert(prev):
        return "match_cut", "插入镜进出：构图对齐接戏"
    shared = [k for k in ACTION_LINK_KW if k in _blob(prev) or k in _blob(cur)]
    same_cast = set(prev.get("characters") or []) & set(cur.get("characters") or [])
    if shared and same_cast:
        return "match_cut", f"同一动作延续（{shared[0]}）：动作接戏"
    if abs(scale_of(prev) - scale_of(cur)) >= 2:
        return "match_cut", "尺度跳变：构图匹配接住"
    return "hard_cut", "同场景平尺度：直切最干净"


def enforce_transitions(shots: list[dict]) -> list[dict]:
    """就地重标 transition_in，返回改动明细 [{idx, from, to, why}]。

    两阶段：先按镜头语义算出目标值，再对目标值做硬切配额填充，最后统一写回。
    不能边算边写——那样第二次调用会把自己上一轮填的 match_cut 判回 hard_cut 再填一次，
    返回值永远不幂等（状态一样但每次都报"改了 N 处"）。
    """
    olds = [(s.get("transition_in") or "").strip().lower() for s in shots]
    news: list[str] = []
    whys: list[str] = []
    for i, sh in enumerate(shots):
        if i == 0:
            news.append("")
            whys.append("首镜无前置镜")
        else:
            val, why = _pick_transition(shots[i - 1], sh)
            news.append(val)
            whys.append(why)

    # 配额兜底：硬切仍超 55% 时，从后往前把"平尺度直切"改成 match_cut（构图匹配是安全牌）
    n = max(len(shots) - 1, 1)
    k = len(shots) - 1
    while sum(1 for v in news[1:] if v in ("", "hard_cut")) / n > 0.55 and k >= 1:
        if news[k] in ("", "hard_cut"):
            news[k] = "match_cut"
            whys[k] = "硬切配额超 55%，改构图匹配"
        k -= 1

    changes: list[dict] = []
    for i, sh in enumerate(shots):
        if news[i] != olds[i]:
            changes.append({"idx": sh.get("idx"), "from": olds[i] or "(空)",
                            "to": news[i] or "(空)", "why": whys[i]})
        sh["transition_in"] = news[i]
    return changes


# ---------------- 3. 该补哪些过渡画面 ----------------

def plan_inserts(shots: list[dict], max_items: int = 8) -> list[dict]:
    """列出建议补的过渡件：换场未交代环境的、以及连续人物特写里缺的换气镜。"""
    plan: list[dict] = []
    if len(shots) < 3:
        return plan

    # a) 换场边界：上文没给环境，补一个环境空镜
    for a, b in zip(shots, shots[1:]):
        if _scene_key(a) == _scene_key(b):
            continue
        if _is_establish(b) or (plan and plan[-1]["after_idx"] == a.get("idx")):
            continue
        plan.append({
            "after_idx": a.get("idx"), "task": "transition", "shot_size": "全景",
            "duration": 1, "scene_name": b.get("scene_name"), "tod": b.get("tod"),
            "title": f"环境空镜（{b.get('scene_name')}）",
            "prompt_zh": f"{b.get('scene_name')} 的环境空镜，无人物，交代空间与光线，"
                         f"缓慢横移，与下一镜同一光位",
            "reason": f"s{a.get('idx')}→s{b.get('idx')} 换场缺少空间交代",
        })
        if len(plan) >= max_items:
            return plan

    # b) 连续人物镜里补手部/道具插入镜（每次补完隔 4 镜再看，避免每镜一条建议）
    i = 3
    while i < len(shots) - 1:
        if len(plan) >= max_items:
            break
        window = shots[i - 3:i + 1]
        if any(_is_insert(s) for s in window):
            i += 1
            continue
        prop = ""
        for s in window:
            if s.get("props"):
                prop = s["props"][0]
                break
        if not prop and not any(s.get("props") for s in shots):
            i += 1
            continue
        plan.append({
            "after_idx": shots[i - 1].get("idx"), "task": "insert", "shot_size": "特写",
            "duration": 1, "scene_name": shots[i].get("scene_name"), "tod": shots[i].get("tod"),
            "title": f"插入镜（{prop or '手部动作'}）",
            "prompt_zh": f"{prop or '主角的手'} 的局部特写，手指动作清晰，"
                         f"{shots[i].get('scene_name')} 的环境光，浅景深，"
                         f"画面里没有整张脸，只用细节交代动作",
            "reason": f"s{shots[i-3].get('idx')}-s{shots[i].get('idx')} 连续 4 镜无换气镜",
        })
        i += 4
    return plan


def apply(shots: list[dict]) -> dict:
    """拆解后统一调用：重标转场 + 出体检 + 出补镜清单。"""
    changes = enforce_transitions(shots)
    return {"transition_changes": changes,
            "audit": audit(shots),
            "insert_plan": plan_inserts(shots)}


# ---------------- 4. 参考样本的节奏指纹（供剧本 prompt 与前端解释引用） ----------------
REFERENCE_PROFILE = {
    "source": "《持械入宋》S1E1（AI 真人版）",
    "duration_s": 135,
    "cuts": 37,
    "avg_shot_s": 3.58,
    "shortest_s": 0.27,
    "longest_s": 14.53,
    "notes": "平均 3.6s/镜；每 2-4 镜换一次尺度；手部/道具插入镜承担换气与视线连接；"
             "密集快切簇（0.3-1s）只出现在爆点段，其余用 4-6s 长镜压住",
}


def profile_text() -> str:
    p = REFERENCE_PROFILE
    return (f"- 参考样本节奏（{p['source']}）：{p['duration_s']}s / {p['cuts']} 个切点，"
            f"平均 {p['avg_shot_s']}s/镜，最短 {p['shortest_s']}s、最长 {p['longest_s']}s。"
            f"{p['notes']}")