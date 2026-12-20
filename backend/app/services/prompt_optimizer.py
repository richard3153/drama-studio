"""#334 提示词优化层：让提示词"结构化、可检查、可复用"。

用户口径（2026-12-20）给的六条原则——明确任务 / 设定角色 / 补充上下文 / 明确限制 /
固定输出格式 / 变量化——拆开看，程序里其实已经吃了大半：
- LLM 侧：每个 system 都是"你是<角色>… + 铁律（限制） + 输出 JSON（格式）"，
  本来就是结构化写法，09 之后没再退化。
- 出图侧：`style_presets.assemble_shot_prompt` 的六模块公式 = 风格锁 / 场景 / 人物 /
  动作光 / 景别运镜 / 品质，顺序即优先级。

**真正没做的是"可检查"这一半**：提示词组装完就直接进 workflow，没有人回头看一眼
它是否自相矛盾（室内写了雨）、是否漏了风格锁、是否同一个词堆了三遍、是否还有
`{变量}` 没被替换掉。这些错在出图阶段表现为"画风漂了/画面乱飞"，但根因在提示词，
事后从图反推代价极高。

所以本模块只做两件事，都不花 GPU：
1. `lint()`：零成本体检，组装完立刻跑，问题进日志与 qc_note（**只报告不改**，
   自动改写提示词会让"为什么这镜一直画不对"失去线索）。
2. `build_system()` / `optimize_draft()`：把"角色+上下文+任务+限制+输出格式"五段式
   固化成一个构造器，新环节不用再手写长 prompt；草稿也能本地重写成锋利版本。
"""
from __future__ import annotations

import re

# 室内不得出现的天气 token（与 script_service._gate_vfx_indoor 同源，这里只做兜底体检）
_RAIN = ("雨丝", "雨点", "雨幕", "暴雨如注", "rain streaks", "rain drops", "pouring rain",
         "闪电", "雷光", "lightning", "湿透的地面", "puddles")
_INDOOR = ("室内", "屋内", "车厢", "电梯", "地下", "洞窟", "墓室", "石室", "走廊", "interior")
_VAR = re.compile(r"\{+[A-Za-z_][A-Za-z0-9_]*\}+|【[a-z_]+】")
_CN_WORD = re.compile(r"[\u4e00-\u9fa5]{3,8}")
_EN_WORD = re.compile(r"[A-Za-z][A-Za-z\-]{4,}")
_LEN_CAP = 1200          # 字符；超过这个量级 CLIP 有效段基本吃满，后半段等于白写
_STYLE_HEAD = 40         # 风格锁应出现在前 40% 位置

# 英文停用词：功能词 + 摄影/画质模板词。
# 不做这层过滤的话，`the/with/frame/skin` 会让每一条提示词都被判"重复"，
# 真问题（人名/道具名堆三遍）会被噪音埋掉——首版实测 20 镜报 19 镜就是这个坑。
_EN_STOP = set("""the with and of in on at to from for a an one two three no not is are be by or as
its his her their this that these those into onto over under after before while where when
frame shot image photo picture scene view angle camera lens composition style light lighting
skin texture quality detail details sharp clear high low level side left right both only full
single continuous other others same very more most than then also but such each per own
black white grey gray dark bright warm cold soft hard deep wide close medium long short
pixel render photographic photorealistic cinematic film still movie grade graded""".split())


def hand_guard(style_lock: str = "") -> str:
    """手部结构正向约束。

    **为什么必须写进正向**：`char_portrait_qwen.json` 的负向词在 `KSampler.cfg == 1.0` 时
    完全不生效（ComfyUI cfg==1 不走 unconditional 分支），NAGuidance 也治不了"几根手指"。
    抬 cfg 到 2.5 只是让负向能说话，正向从来没要求过"手是几只手指"。
    这条是纯解剖约束、不含叙事，因此由程序自动补是安全的（不改变画面意图）。
    """
    return ("anatomically correct hands, five fingers on each hand, "
            "hands consistent with body pose, no extra limbs")


def build_system(role: str, context: str, task: str,
                 constraints: list[str] | None = None, fmt: str = "") -> str:
    """五段式 system 构造器（角色 / 上下文 / 任务 / 限制 / 输出格式）。

    限制写成列表而不是散文：模型对编号条的遵守率明显高于段落里的"请注意…"。
    """
    out = [f"角色：{role.strip()}", f"上下文：{context.strip()}", f"任务：{task.strip()}"]
    if constraints:
        out.append("限制条件：\n" + "\n".join(f"{i}. {c.strip()}"
                                          for i, c in enumerate(constraints, 1)))
    if fmt.strip():
        out.append(f"输出格式：{fmt.strip()}")
    return "\n".join(out)


def _dup_terms(text: str) -> list[str]:
    """真重复：中文专名（≥3 字）或英文实词（≥5 字符、非停用词）出现 ≥3 次。

    功能词与摄影模板词不算——它们本来就该反复出现（filter 见 `_EN_STOP`）。
    """
    cnt: dict[str, int] = {}
    for w in _CN_WORD.findall(text):
        cnt[w] = cnt.get(w, 0) + 1
    for w in _EN_WORD.findall(text):
        if w.lower() in _EN_STOP:
            continue
        cnt[w] = cnt.get(w, 0) + 1
    return sorted([w for w, c in cnt.items() if c >= 3], key=len, reverse=True)[:5]


def has_hand_guard(text: str) -> bool:
    low = (text or "").lower()
    return any(t in low for t in ("anatomically correct", "five fingers",
                                  "correct hands", "well-formed hands", "no extra limbs"))


def lint(prompt: str, *, kind: str = "image", n_people: int = 0,
         style_lock: str = "") -> dict:
    """提示词体检。返回 {ok, issues[], chars}；issues 每条是 (code, 说明)。"""
    p = (prompt or "").strip()
    issues: list[tuple[str, str]] = []
    if not p:
        return {"ok": False, "chars": 0, "issues": [("empty", "提示词为空")]}

    left = _VAR.findall(p)
    if left:
        issues.append(("var", f"未替换的变量占位符：{left[:4]}"))

    if len(p) > _LEN_CAP:
        issues.append(("long", f"长度 {len(p)} 字符超 {_LEN_CAP}，后半段会被模型忽略"))

    if style_lock:
        # 风格锁必须在前面：写到尾部时它的影响力已被场景/动作词盖过，画风开始漂
        head = p[: max(int(len(p) * _STYLE_HEAD / 100), 30)]
        key = style_lock.split(",")[0].strip()[:14]
        if key and key.lower() not in head.lower():
            issues.append(("style_back", f"风格锁「{key}」不在前 40% 位置，画风容易漂"))

    if any(k in p for k in _INDOOR) and any(k in p for k in _RAIN):
        issues.append(("indoor_weather", "室内镜里出现雨/雷/积水类 token，模型会照画"))

    dup = _dup_terms(p)
    if dup:
        issues.append(("dup", f"同一实词重复 ≥3 次：{dup}"))

    if n_people and kind == "image" and not has_hand_guard(p):
        issues.append(("hands", "有人的画面缺手部结构约束（畸形手高发）"))

    return {"ok": not issues, "chars": len(p), "issues": issues}


def enforce(shots: list[dict], preset: str = "") -> dict:
    """整集提示词体检 + 手部约束补齐（两处组装链路共用）。

    会改写的只有一处：有人的镜缺手部结构约束时追加 `hand_guard()`。
    其余问题只写进 `qc_note` 与日志——自动改写创作内容会让"这镜为什么一直画不对"失去线索。
    """
    lock = ""
    try:
        from ..style_presets import get_style
        lock = str((get_style(preset) or {}).get("style_lock") or "")
    except Exception:
        pass
    # 【#335】"画面有没有人"统一走 post_pipeline：名单里挂着人、动作句里却没人 = 空镜，
    # 这种镜补手部约束会和空镜清词规则互相抹掉。
    try:
        from .post_pipeline import visual_has_people
    except Exception:
        visual_has_people = lambda s: bool((s or {}).get("characters"))  # noqa: E731
    guard, bad = 0, []
    for sh in shots or []:
        n_people = 1 if visual_has_people(sh) else 0
        for field, kind in (("image_prompt", "image"), ("video_prompt", "video")):
            txt = str(sh.get(field) or "")
            if not txt:
                continue
            r = lint(txt, kind=kind, n_people=n_people,
                     style_lock=lock if kind == "image" else "")
            codes = [c for c, _ in r["issues"]]
            if "hands" in codes:
                sh[field] = f"{txt}, {hand_guard()}"
                guard += 1
                codes = [c for c in codes if c != "hands"]
            if codes:
                note = (sh.get("qc_note") or "").strip()
                tag = f"提示词:{field.split('_')[0]}:{','.join(codes)}"
                if tag not in note:
                    sh["qc_note"] = (note + " | " + tag).strip(" |")
                bad.append((sh.get("idx"), field.split("_")[0], ",".join(codes)))
    return {"guard": guard, "bad": bad}


def format_report(res: dict, name: str = "") -> str:
    if not res or res.get("ok"):
        return ""
    head = f"[#334] 提示词体检{('·' + name) if name else ''}（{res['chars']} 字符）："
    return head + "；".join(f"{c}={m}" for c, m in res["issues"])


def optimize_draft(text: str, kind: str = "image", audience: str = "") -> str:
    """把一句模糊需求整理成五段式（零 LLM）。思路：不替用户编内容，只补结构。"""
    t = (text or "").strip()
    if not t:
        return ""
    if kind == "image":
        role, task = "你是资深分镜美术，负责写单帧出图提示词", "把下面这句画面意图写成可出图的提示词"
        cons = ["主体 + 动作写到身体部位级，不写心理活动",
                "光只写局部光源与方向，不重新定义主光",
                "风格锁前置，品质词后置",
                "同一实词不重复三次以上"]
        fmt = "一段英文提示词：<风格锁> <场景> <人物外观> <动作与光> <景别/运镜> <品质后缀>"
    else:
        role, task = "你是短剧分镜师，负责写图生视频提示词", "把下面这句画面意图写成视频提示词"
        cons = ["一镜一件事，只写这一镜的动作过程",
                "写清运动方向与幅度，禁止定格",
                "不引入本镜之外的人物或道具"]
        fmt = "一段中文动作描述 + 英文运动向量"
    if audience:
        cons = cons + [f"目标观众：{audience}"]
    return build_system(role, f"原始意图：{t}", task, cons, fmt)