# -*- coding: utf-8 -*-
"""运镜建议器（camera suggest）—— 把 `camera_move2` 从死字段变成"点一下就能用"。

为什么换一条路
--------------
《剧本转分镜 AI 指令》允许"单镜运镜组合不超过 2 种"，程序为此开了 `camera_move2`。
但两轮实拆 26 镜、模型 0 填——规则在 prompt 里写了两遍，它就是不填。按既定口径
（经验 `new-schema-field-needs-derivation-not-prompt.md`）本该改"确定性派生"，
可这里**确实没有可信的派生源**：`camera_move` 是单值、`framing_*` 是景别、`blocking`
是站位，都推不出"第二段镜头该怎么动"，硬凑等于往提示词里塞臆造内容。

于是这条缺口不靠模型补，改成**人在镜头上点一下**：由纯规则给出"主运镜 + 第二段"，
附中文由头，点一下直接写回镜头卡。零 LLM 调用、零显存、毫秒级。

规则怎么来的
------------
1. 先把 35 种运镜按**运动轴**归类（Z 纵深 / X 横向 / Y 垂直 / R 绕轴 / A 转向）。
   "一镜两段"能不能成立，本质就是**两段必须走不同的轴**——
   `推+升` 成立（人在靠近的同时机位抬高），`推+拉` 是自我抵消（图里明令禁止的乱晃）。
2. 单独成一档、不与任何东西叠加的（轴 = `*`）：变焦眩晕、遮挡、穿梭、POV、
   分离到同框、多维运动，以及静止特写/由远到近/环绕升空这类"本身就是完整句"的值。
3. 越肩、对角站位是**机位关系**不是运动，可挂任意一段运动（越肩缓推是标准打法）。
4. 语境 → 主运镜沿用 `camera_library.recommend()` 的口径，另外补四类它没覆盖的：
   空镜（内/外景分开）、insert 物件、transition 转场、以及"整集分布纠偏"。

分布纠偏为什么在内
------------------
P47 三集与 P48 ep1 的运镜 100% 落在「基础」组（推/拉/固定），「关系」组 15 种一次没用。
建议器如果只按单镜语境选，会把这件事继续固化。所以它读整集已用分布：基础组占比过高时，
在同样合规的候选里优先给关系/氛围组的那个。这是"点一下"真正带来的增量。

对外只有两个函数：
  · `suggest(shot, ep_shots=...)` → 建议（含候选、由头、冲突诊断、可直接写回的字段）
  · `conflicts(move, move2)`      → 现有配置的硬冲突清单（提交时校验也用得上）
"""
from __future__ import annotations

import re

from . import camera_library as cam

# ---------------------------------------------------------------- 运动轴
# Z 纵深 / X 横向 / Y 垂直 / R 绕轴 / A 机身转向
AXIS: dict[str, str] = {
    "推": "Z", "拉": "Z", "仰拍推进": "Z", "低位前冲": "Z", "由远到近": "Z", "快速拉远": "Z",
    "背后跟拍": "Z",
    "移": "X", "侧向平移": "X", "追随平移": "X", "横向甩移": "X",
    "升": "Y", "降": "Y", "俯冲": "Y", "俯仰": "Y",
    "环绕": "R", "双人环绕": "R", "环绕升空": "R", "旋转": "R", "斜移": "R",
    "摇": "A", "甩镜": "A",
    # 关系镜：机位关系，不占运动轴，可挂一段运动
    "越肩": "", "对角站位": "",
    # 独占：本身是完整句，不与任何东西叠加
    "固定": "*", "手持": "*", "抖动": "*", "呼吸": "*", "静止特写": "*",
    "变焦眩晕": "*", "遮挡": "*", "穿梭": "*", "POV": "*", "分离到同框": "*",
    "多维运动": "*", "升降旋转": "*",
}

SOFT = {"越肩", "对角站位"}          # 可叠运动的关系镜
SOLO = {k for k, v in AXIS.items() if v == "*"}   # 独占值

# 主运镜 → 第二段的优先序列（人工按运镜语义排，全部走不同轴）
COMBO_PREF: dict[str, list[str]] = {
    "推": ["环绕", "升", "俯仰"],
    "拉": ["升", "俯仰"],
    "移": ["推", "摇"],
    "跟": ["推", "摇"],
    "升": ["推", "环绕"],
    "降": ["推", "俯仰"],
    "摇": ["推", "降"],
    "环绕": ["升", "推"],
    "越肩": ["推"],
    "对角站位": ["推", "环绕"],
    "背后跟拍": ["推"],
    "侧向平移": ["推"],
    "仰拍推进": ["升"],
    "横向甩移": ["推"],
    "俯仰": ["推"],
}

# 两段合起来其实就是库里某个现成值 → 直接用那个值（英文向量现成、审计也不重复计数）
COLLAPSE: dict[tuple[str, str], str] = {
    ("环绕", "升"): "环绕升空",
    ("升", "环绕"): "环绕升空",
    ("升", "旋转"): "升降旋转",
    ("旋转", "升"): "升降旋转",
}

# 动作动词：决定"动作镜"该给冲击型运镜，而不是缓推
_ACTION_RE = re.compile(
    r"(打|踢|劈|砍|刺|撞|冲|扑|抓|扯|夺|推翻|掀|砸|挥|劈|拔剑|出掌|击中|踢飞|爆|炸|撞碎|拍击|厮杀|厮杀|交手)"
)
# 情绪顶点：崩溃/决绝/发现真相，适合变焦眩晕或静止特写
_EMO_RE = re.compile(r"(哭|泪|崩溃|颤|颤|愣|震|惊|怒|咬牙|决绝|嘶吼|绝望|发狠|冷笑)")


def axis_of(move: str) -> str:
    v = cam.resolve(move) or str(move or "").strip()
    return AXIS.get(v, "")


def _n(move: str) -> str:
    """归一成主表值；认不出返回空串。"""
    return cam.resolve(move) or ""


def compatible(a: str, b: str) -> bool:
    """两段能不能同镜共存。"""
    a, b = _n(a), _n(b)
    if not a or not b or a == b:
        return False
    if a in SOLO or b in SOLO:
        return False
    if a in SOFT or b in SOFT:
        return True                      # 关系镜不占轴
    ax, bx = AXIS.get(a, ""), AXIS.get(b, "")
    if not ax or not bx:
        return False
    return ax != bx


def conflicts(move: str, move2: str = "") -> list[str]:
    """现有配置的硬冲突（空列表=没毛病）。"""
    a, b = _n(move), _n(move2)
    out: list[str] = []
    if not b:
        return out
    if not a:
        out.append(f"主运镜「{move}」不在运镜库里，先归一再谈组合")
        return out
    if a == b:
        out.append(f"两段都是「{a}」，等于一段")
    elif a in SOLO:
        out.append(f"「{a}」本身是完整句，不能再叠第二段")
    elif b in SOLO:
        out.append(f"「{b}」本身是完整句，不能当第二段")
    elif not (a in SOFT or b in SOFT) and AXIS.get(a, "") == AXIS.get(b, ""):
        _ax = AXIS.get(a, "")
        _name = {"Z": "纵深", "X": "横向", "Y": "垂直", "R": "绕轴", "A": "机身转向"}.get(_ax, _ax)
        out.append(f"两段都在「{_name}」轴上（{a}+{b}），同轴叠加会互相抵消或抖成一片")
    if a in cam.PREMIUM and b in cam.PREMIUM:
        out.append(f"两段都是高档运镜（{a}+{b}），一镜两个特效＝炫技")
    return out


# ---------------------------------------------------------------- 语境判定
def _chars(shot: dict) -> list:
    v = shot.get("characters")
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    raw = shot.get("characters_json") or "[]"
    try:
        import json
        arr = json.loads(raw) if isinstance(raw, str) else raw
        return [str(x) for x in (arr or []) if str(x).strip()]
    except Exception:
        return []


def _has_line(shot: dict) -> bool:
    return bool(str(shot.get("dialogue") or "").strip())


def _text(shot: dict) -> str:
    return " ".join(str(shot.get(k) or "") for k in
                    ("subject_action", "dialogue", "beat", "scene_name", "composition"))


def _dist(ep_shots: list[dict]) -> dict:
    """整集运镜分布（排除卡片镜，与 camera_library.audit 同口径）。"""
    body = [s for s in (ep_shots or []) if not str(s.get("card_kind") or "").strip()]
    if not body:
        return {"n": 0, "basic_ratio": 0.0, "groups": {}, "moves": {}}
    moves: dict[str, int] = {}
    groups: dict[str, int] = {}
    for s in body:
        v = str(s.get("camera_move") or "固定")
        moves[v] = moves.get(v, 0) + 1
        g = cam.group_of(v) or ("基础" if v in ("固定", "推", "拉", "移", "跟", "升", "降",
                                                "手持", "横摇", "竖摇") else "")
        if g:
            groups[g] = groups.get(g, 0) + 1
    n = len(body)
    basic = sum(v for k, v in moves.items()
                if k in ("固定", "推", "拉", "移", "跟", "升", "降", "手持", "横摇", "竖摇"))
    return {"n": n, "basic_ratio": round(basic / max(1, n), 3), "groups": groups, "moves": moves}


def _ctx(shot: dict, scene_first: bool) -> dict:
    chars = _chars(shot)
    txt = _text(shot)
    size = str(shot.get("shot_size") or "")
    task = str(shot.get("task") or "").strip().lower()
    beat = str(shot.get("beat") or "").strip().lower()
    dur = int(shot.get("duration") or 4)
    return {
        "chars": chars, "n": len(chars), "line": _has_line(shot),
        "size": size, "task": task, "beat": beat, "dur": dur,
        "first": bool(scene_first), "wide": size in ("远景", "全景", "大全景", "中全景"),
        "close": size in ("特写", "近景", "大特写"),
        "action": bool(_ACTION_RE.search(txt)) or task == "action",
        "emo": bool(_EMO_RE.search(txt)) or task == "reaction",
        "insert": task == "insert" or (len(chars) == 0 and size in ("特写", "大特写")),
        "trans": task == "transition",
        "establish": task == "establish" or (scene_first and size in ("远景", "全景", "大全景")),
        "est_explicit": task == "establish",
        "ext": str(shot.get("int_ext") or "").strip() in ("外", "EXT", "ext"),
        "card": bool(str(shot.get("card_kind") or "").strip()) or dur <= 1,
        "short": dur <= 2,
    }


# ---------------------------------------------------------------- 主逻辑
def _pick(c: dict, dist: dict) -> tuple[str, list[str]]:
    """语境 → 主运镜 + 由头（camera_library.recommend 的口径 + 四类补丁）。"""
    why: list[str] = []
    if c["card"]:
        return "固定", ["片头/片尾卡片镜按设计就是静止的，不给运镜"]
    if c["trans"]:
        if c["wide"]:
            return "甩镜", ["转场镜：甩过去接下一场，画面短暂模糊最省一个剪辑点"]
        return "遮挡", ["转场镜：让前景物件扫过镜头完成切换，视觉上是连续的"]
    if c["insert"]:
        return "推", ["物件/局部插入镜：缓慢推进让观众看清关键细节，别让物件自己动"]
    # 空镜必须排在 establish 之前：没有主体就没有"拉进视觉中心"这回事，
    # 空镜硬用「由远到近」等于往画里推空气（P47 现场的空镜推进就是这么来的）。
    if c["n"] == 0 and c["wide"]:
        return ("俯冲" if c["ext"] else "移"), [
            "空镜建置：外景用高位俯冲压出体量" if c["ext"] else "空镜建置：内景用横移扫过空间",
            "空镜不该用推进——没有主体可推，只会显得空转"]
    if c["establish"] and c["est_explicit"]:
        return "由远到近", ["场景建置：先交代空间，再把人缓缓拉进视觉中心（图里的'宿命感'打法）"]
    # 动作镜排在"推断出的建置"之前：一场戏第一镜就是打斗时，先交代环境会把冲击力拖没。
    # 但拆解显式标了 task=establish 的仍以建置为准（那是作者意图）。
    if c["action"]:
        if c["n"] >= 2:
            return "横向甩移", ["多人动作：快速横移跟着交手双方走，呈现凌厉节奏"]
        return "低位前冲", ["单人动作：低角度快速前推，放大冲击与压迫感"]
    if c["establish"]:
        return "由远到近", ["场景建置：先交代空间，再把人缓缓拉进视觉中心（图里的'宿命感'打法）"]
    if c["emo"] and c["close"]:
        return "静止特写", ["情绪特写：机位不动，让微表情承戏（这里动反而分散注意力）"]
    if c["line"] and c["n"] >= 2:
        return "越肩", ["双人对话：越肩建立说话人与聆听者的关系，比平视对切有戏"]
    if c["line"]:
        return ("推", ["单人台词：缓慢推近，把观众往情绪里带"]) if c["dur"] >= 4 else \
            ("静止特写", ["单人短台词：时长不够走运动，用静止特写保情绪密度"])
    if c["n"] >= 2:
        return "对角站位", ["双人无台词：对角线站位保持张力与心理距离"]
    if c["n"] == 0:
        return ("摇", ["空镜：用扫视交代空间"]) if c["dur"] >= 4 else ("固定", ["短空镜：先别动"])
    if c["dur"] <= 2:
        return "固定", ["时长 ≤2s：走不了完整运动，动起来只有一帧的残影"]
    return "跟", ["单人动作：跟随移动，代入感最强"]


def _rebalance(primary: str, c: dict, dist: dict) -> tuple[str, list[str]]:
    """整集分布纠偏：基础组占太多时，在同样合规的候选里换一个关系/氛围组的。

    P47 三集「关系」组 15 种一次没用过——单镜语境选出来的永远是推/拉/固定，
    纠偏是让"点一下"能把整集往回拉。
    """
    if dist.get("n", 0) < 6:
        return primary, []
    g = cam.group_of(primary)
    basic_ratio = dist.get("basic_ratio", 0)
    if g != "基础" or basic_ratio < 0.55:
        return primary, []
    # 对话戏优先补「关系」组：越肩/对角/分离到同框，都是对话戏的正解
    if c["line"] and c["n"] >= 2 and c["dur"] >= 3:
        return "越肩", [f"整集基础运镜已占 {basic_ratio:.0%}（关系组一次没用），"
                        f"这一镜换越肩把对话戏的关系调度补上"]
    if c["line"] and c["dur"] >= 3:
        return "静止特写", [f"整集基础运镜已占 {basic_ratio:.0%}，这一镜用静止特写顶住情绪密度"]
    if c["n"] >= 2:
        return "对角站位", [f"整集基础运镜已占 {basic_ratio:.0%}，双人镜换对角站位补关系组"]
    return primary, []


def _combo(primary: str, c: dict, shot: dict) -> tuple[str, str]:
    """第二段 + 一句由头。返回 ("", "") = 这镜不该有第二段。"""
    p = _n(primary)
    if not p or p in SOLO:
        return "", ""
    if c["card"] or c["short"]:
        return "", ""
    if c["dur"] < 4:
        return "", ""                     # 3 秒里塞两段＝每段不到 1.5 秒，观众看不出来
    # 有明确起落幅差异（景别在变）时第二段才有立足点；机位关系镜例外（越肩缓推是常态）
    fs, fe = str(shot.get("framing_start") or "").strip(), str(shot.get("framing_end") or "").strip()
    if p not in SOFT and not (fs and fe and fs != fe) and c["dur"] < 5:
        return "", ""
    for cand in COMBO_PREF.get(p, []):
        if not compatible(p, cand):
            continue
        col = COLLAPSE.get((p, cand))
        if col:
            return "", f"「{p}」再叠「{cand}」,运镜库里有现成的一值「{col}」，用它更省事"
        return cand, f"{p}打底给主运动，第二段用「{cand}」走另一条轴，一镜里完成两件事（图里允许 ≤2 段）"
    return "", ""


def _alts(primary: str, combo: str, c: dict, dist: dict) -> list[dict]:
    """2~3 个备选（同语境、不同组、彼此不重复），供"再点一下换一个"。"""
    pool: list[str] = []
    if c["line"] and c["n"] >= 2:
        pool += ["越肩", "对角站位", "分离到同框", "双人环绕"]
    elif c["line"]:
        pool += ["静止特写", "推", "呼吸", "俯仰"]
    elif c["action"]:
        pool += ["横向甩移", "低位前冲", "跟", "抖动"]
    elif c["emo"]:
        pool += ["静止特写", "推", "变焦眩晕", "呼吸"]
    elif c["n"] == 0:
        pool += ["摇", "移", "俯冲", "固定"]
    elif c["n"] >= 2:
        pool += ["对角站位", "双人环绕", "环绕", "越肩"]
    else:
        pool += ["跟", "背后跟拍", "仰拍推进", "侧向平移", "推"]
    out: list[dict] = []
    seen = {_n(primary)}
    for cand in pool:
        v = _n(cand)
        if not v or v in seen:
            continue
        if not compatible(v, combo) and combo:
            continue
        seen.add(v)
        out.append({"v": v, "group": cam.group_of(v) or "基础",
                    "why": cam.hint_zh(v), "speed": (cam.BY_VALUE.get(v) or {}).get("speed", "normal")})
        if len(out) >= 3:
            break
    return out


def suggest(shot: dict, ep_shots: list[dict] | None = None,
            prev_shot: dict | None = None) -> dict:
    """给一镜出运镜建议。

    shot      : 镜头字典（`_shot_dict` 的输出或等价结构）
    ep_shots  : 本集全部镜头（算分布纠偏用；不给就跳过纠偏）
    prev_shot : 上一镜（判断"连续同款"用）
    """
    scene_first = True
    if prev_shot:
        scene_first = str(prev_shot.get("scene_no") or "") != str(shot.get("scene_no") or "")
    c = _ctx(shot, scene_first)
    dist = _dist(ep_shots or [])

    primary, why = _pick(c, dist)
    primary2, why2 = _rebalance(primary, c, dist)
    if primary2 != primary:
        primary, why = primary2, why + why2
    combo, why_combo = _combo(primary, c, shot)
    if why_combo and not combo:
        why.append(why_combo)

    cur_move, cur_move2 = str(shot.get("camera_move") or ""), str(shot.get("camera_move2") or "")
    bad = conflicts(cur_move, cur_move2)
    speed = (cam.BY_VALUE.get(_n(primary)) or {}).get("speed") or str(shot.get("camera_speed") or "normal")

    # 连续同款：上一镜就是这个运镜，且本镜不是"续接同一动作"的意图 → 提醒换
    if prev_shot and _n(prev_shot.get("camera_move") or "") == _n(primary) and primary != "固定":
        why.append(f"上一镜已经是「{primary}」，连着两刀同款会显出模板感；"
                   f"要么这镜换备选，要么把两镜合成一刀")

    applied = {"camera_move": primary, "camera_move2": combo, "camera_speed": speed}
    return {
        "shot_id": shot.get("id"),
        "primary": primary, "combo": combo, "speed": speed,
        "primary_zh": cam.hint_zh(primary), "combo_zh": cam.hint_zh(combo) if combo else "",
        "group": cam.group_of(primary) or "基础",
        "axis": axis_of(primary), "combo_axis": axis_of(combo) if combo else "",
        "why": why, "alts": _alts(primary, combo, c, dist),
        "current": {"camera_move": cur_move, "camera_move2": cur_move2, "conflicts": bad},
        "applied": applied,
        "noop": (_n(cur_move) == _n(primary) and _n(cur_move2) == _n(combo)),
        "ctx": {"n_chars": c["n"], "has_line": c["line"], "dur": c["dur"],
                "first_in_scene": c["first"], "dist_n": dist.get("n", 0),
                "basic_ratio": dist.get("basic_ratio", 0)},
    }


def format_suggest(rep: dict) -> str:
    """一行日志版（后台任务/审计用）。"""
    if not rep:
        return ""
    s = f"[#429l] 建议运镜：{rep['primary']}"
    if rep.get("combo"):
        s += f"+{rep['combo']}"
    s += f"（{rep.get('speed')}）"
    if rep.get("why"):
        s += "｜" + "；".join(rep["why"][:2])
    if (rep.get("current") or {}).get("conflicts"):
        s += "\n  ⚠ " + "；".join(rep["current"]["conflicts"])
    return s
