"""镜头连续性服务（源码级借鉴 Jellyfish action_beats.py / shot_video_prompt_pack.py）。

三件事：
1. 动作节拍推断：把 subject_action 拆成 trigger / peak / aftermath 三拍，首帧取 trigger，
   尾帧取 aftermath，视频按三拍写时间分段——这是压住 i2v 随机性的核心；
2. 屏幕朝向（180° 轴线）：同一场景连续镜头的左右朝向要一致，翻轴要显式提示；
3. 前后镜头承接：上一镜动作结果 / 下一镜目标，避免"每个镜头都重新开始"。
"""
from __future__ import annotations

import re

BEAT_SPLIT = re.compile(r"[，,。；;、]|然后|接着|随即|之后|随后"
                        r"|\band then\b|\bthen\b|\bafter that\b|\bwhile\b|\bas\b|\band\b")
TRIGGER_KW = ("听到", "看到", "看见", "发现", "察觉", "突然", "骤然", "刚", "开始",
              "推门", "转头", "回头", "响起", "打开", "拿起")
PEAK_KW = ("脱手", "下坠", "落地", "捂住", "蹲下", "扑", "冲", "举起", "挥", "对峙",
           "爆发", "僵住", "抓", "撞", "喊", "跑", "扔", "撕", "砸")
AFTERMATH_KW = ("呼吸急促", "喘", "停留", "停住", "站定", "蹲着", "倒在", "保持",
                "恢复", "看向", "余韵", "收束", "沉默", "转身离开")

PHASES = ("trigger", "peak", "aftermath")


def _hits(text: str, kws: tuple[str, ...]) -> int:
    return sum(1 for k in kws if k in text)


def infer_phase(text: str, index: int, total: int) -> str:
    """关键词优先，位置兜底（Jellyfish infer_action_beat_phase 同序）。"""
    t = (text or "").strip()
    if not t:
        return "peak"
    if _hits(t, AFTERMATH_KW):
        return "aftermath"
    if _hits(t, TRIGGER_KW):
        return "trigger"
    if _hits(t, PEAK_KW):
        return "peak"
    if index == 0:
        return "trigger"
    if total >= 3 and index == total - 1:
        return "aftermath"
    return "peak"


def split_beats(action: str) -> list[dict]:
    """动作串 → 节拍列表 [{text, phase}]，最多 4 拍，短句合并。"""
    parts = [p.strip() for p in BEAT_SPLIT.split(action or "") if p and p.strip()]
    # 太碎的合并（单拍短于 4 字）
    merged: list[str] = []
    for p in parts:
        if merged and len(p) < 4:
            merged[-1] += "，" + p
        else:
            merged.append(p)
    # 悬空结尾（介词/连词/冠词/形容词）与下一拍合并，避免 "with stiff" 这类断句
    dangling = ("with", "and", "of", "to", "in", "into", "at", "from", "on", "for",
                "the", "a", "an", "his", "her", "their", "its", "stiff", "slowly", "suddenly")
    fixed: list[str] = []
    for p in merged:
        if fixed and (fixed[-1].rstrip().split(" ")[-1].lower().strip(",.") in dangling):
            fixed[-1] += ", " + p
        else:
            fixed.append(p)
    merged = fixed[:4]
    total = len(merged)
    return [{"text": t, "phase": infer_phase(t, i, total)} for i, t in enumerate(merged)]


def pick_beat(beats: list[dict], phase: str) -> str:
    for b in beats:
        if b["phase"] == phase:
            return b["text"]
    return beats[-1]["text"] if beats else ""


def beats_text(beats: list[dict], duration: int) -> str:
    """视频用：带秒区间的分拍描述，按文本长度分配时长（给 i2v 明确时间轴）。"""
    if not beats:
        return ""
    dur = max(2, int(duration or 4))
    weights = [max(4, len(re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9 ]", "", b["text"]))) for b in beats]
    total_w = sum(weights) or 1
    out, cursor = [], 0.0
    for i, b in enumerate(beats):
        seg = dur * weights[i] / total_w
        start, end = cursor, min(dur, cursor + seg)
        cursor = end
        s_show = f"{round(start, 1):g}"
        e_show = f"{round(end, 1):g}"
        out.append(f"[{s_show}s-{e_show}s] {b['text']}")
    return "; ".join(out)


_LR_EN = re.compile(r"(frame left|screen left|on the left|at the left|left edge|"
                    r"frame right|screen right|on the right|at the right|right edge)", re.I)
_TOWARD_EN = re.compile(r"(walks?|runs?|moves?|steps?|crosses?|toward|towards|approaches)", re.I)


def infer_screen_direction(*texts: str) -> str:
    """从 blocking / 轨迹 / 动作推断屏幕朝向（中英混排都能认），供跨镜头轴线连续性使用。"""
    blob = " ".join(t or "" for t in texts)
    left = blob.count("左") + len(re.findall(r"\bleft\b", blob, re.I))
    right = blob.count("右") + len(re.findall(r"\bright\b", blob, re.I))
    toward = any(k in blob for k in ("走向", "冲", "跑", "推门")) or bool(_TOWARD_EN.search(blob))
    if left and not right:
        return "left_to_right" if toward else "facing_left"
    if right and not left:
        return "right_to_left" if toward else "facing_right"
    return ""


DIR_EN = {"left_to_right": "moves from frame left toward frame right",
          "right_to_left": "moves from frame right toward frame left",
          "facing_left": "body and gaze toward frame left",
          "facing_right": "body and gaze toward frame right"}


def _clip_chars(text: str, n: int) -> str:
    """按字符预算截断，但必须收在词边界（2026-12-05）。

    原来直接 `en_act[:60]`，实测把上一镜动作切成
    "eyes glow faintly with unnatural li" —— 半个词会变成噪声 token 进 i2v 提示词。
    """
    text = (text or "").strip()
    if len(text) <= n:
        return text
    cut = text[:n]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    cut = cut.rstrip(" ,;:-—'’\"")
    # 收尾别留下悬空虚词/未闭合括号
    while cut and cut.split()[-1].strip(",;:").lower() in _CLIP_TAIL_STOP:
        cut = cut.rsplit(" ", 1)[0] if " " in cut else ""
    if cut.count("(") > cut.count(")"):
        cut = cut.rsplit("(", 1)[0].rstrip(" ,;:-")
    return cut.strip()


_CLIP_TAIL_STOP = {"with", "and", "of", "in", "on", "at", "under", "over", "for", "to",
                   "a", "an", "the", "from", "by", "into", "onto", "is", "are", "his",
                   "her", "their", "its"}

# 【#329】拆解里表示"这镜没动作"的占位词。它们不该被当成"上一镜结尾在做什么"
# 写进承接句（P18 ep5 s5「无角色动作」→ 承接成了"ended with: as dark dampness fills
# scene; dark and damp"，等于把空镜头当动作镜接下文）。
_PLACEHOLDER_ACT = {"无角色动作", "无动作", "静止", "静态", "无", "-", "—", "none", "n/a"}


def _real_act(txt: str) -> str:
    t = str(txt or "").strip()
    return "" if t.lower() in _PLACEHOLDER_ACT else t


def apply_continuity(shots: list[dict]) -> None:
    """就地补全 continuity_guidance / prev_summary / next_goal / screen_direction。

    轴线这部分（#174）只输出"保持同一侧"的正向站位句，**不在这里判定越轴**——
    越轴的判定与纠正交给 script_service._enforce_axis（按场取基线、越轴要有由头）。
    这里原来那句 `pd != cd → axis warning` 已删：正反打本来就方向相反，那是正确
    结果，不是跳轴。文案用英文（i2v 模型只认英文，中文会变成噪声 token）。
    """
    prev = None
    for i, sh in enumerate(shots):
        sh["screen_direction"] = sh.get("screen_direction") or infer_screen_direction(
            sh.get("blocking", ""), sh.get("action", ""), sh.get("character_path", ""))
        prev_summary = ""
        guidance = ""
        # 跨镜持久状态账本（2026-11-29）：上一镜的"流血/湿透/攥着刀"必须在本镜维持，
        # 否则模型会把伤好、衣服干、手里换东西——这是除脸以外最高发的漂移。
        carried = list(sh.get("carried_state") or [])
        state_tail = (", persistent state: " + ", ".join(carried)) if carried else ""
        if prev is not None and prev.get("scene_name") == sh.get("scene_name"):
            # 【#329】承接必须说"接着上一镜结束时的什么状态"，不能只写机位。
            # 原实现：`en_act` 只认纯 ASCII 的 action（拆解写的是中文）→ 永远为空，
            # 于是 prev_summary 退化成 "continuous scene from the previous shot, same
            # location…" 这种通用句，等于没承接。P18 实测 20 镜里有动作承接的 0 镜，
            # 用户看到的就是"每镜各演各的"。现在优先取翻译层产出的 `_en.action`。
            act = _real_act(prev.get("action") or "")
            en_act = ((prev.get("_en") or {}).get("action") or "").strip()
            if not en_act and act and all(ord(c) < 128 for c in act):
                en_act = act
            _prev_state_en = ((prev.get("_en") or {}).get("state") or "").strip()
            _carry_bits = [x for x in (en_act, _prev_state_en) if x]
            prev_summary = ("continues directly from the previous shot"
                            + (f", which ended with: {_clip_chars('; '.join(_carry_bits), 90)}"
                               if _carry_bits else "")
                            + "; pick up the same pose, same hand position, same props, "
                              "same light and same character look"
                            + state_tail)
            # 结构化承接（供分镜页展示 + 提示词入口/出口句）：上游出口 = 本镜入口
            sh["entry_state"] = prev_summary
            # 分镜页是中文界面：同一句承接也给一份中文版，否则卡片上会突然冒出英文
            _zh_bits = [x for x in (_real_act(prev.get("state")), _real_act(prev.get("action"))) if x]
            sh["entry_state_cn"] = ("承接上一镜结尾：" + "；".join(_zh_bits)[:60]
                                    if _zh_bits else "承接上一镜的同一空间与同一批人")
            pd, cd = prev.get("screen_direction", ""), sh.get("screen_direction", "")
            # 2026-12-09 修：原来这里是 `pd != cd → 警告越轴`，判据是反的。
            # 正反打里 A 看右、B 看左本来就是对的（两人对视），方向相反是**正确结果**，
            # 反而被当成跳轴警告，而那些真正写反了左右的镜头因为压根没写方向词，
            # 一个都没被逮到。现在轴线的判定交给 script_service._enforce_axis 做
            # （按场取基线 + 越轴要有由头），这里只输出正向站位，不再自己判轴。
            _al = (sh.get("axis_left") or "").strip()
            _ar = (sh.get("axis_right") or "").strip()
            _axis_en = ((sh.get("_en") or {}).get("axis_left") or "").strip() if _al else ""
            # 【#203】单人镜不许出现 "the other subject"。
            # 现场 P9 s20「特写 陈默握方向盘」只有 1 人，continuity 却写
            # "keep Chen Mo on frame left and the other subject on frame right" —— 这句把
            # "另一个人"当既定事实写进提示词，模型就真在右边补一个模糊人影，人物计数/构图全乱。
            # 站位句只在**本镜确实有 ≥2 人**时才提右侧那位；单人镜改成单人取景表述。
            _n_chars = len([c for c in (sh.get("characters") or []) if str(c).strip()])
            if _axis_en:
                # 正向表述（H3 cfg=1 无负面通道，"do not cross" 这类否定句不生效）
                if _n_chars >= 2:
                    guidance = ("same staging as the previous shot; "
                                f"keep {_axis_en} on frame left and the other subject on frame right, "
                                "camera stays on one side of the 180-degree line")
                else:
                    # 【#203b】单人镜不能照抄 axis_left：轴线是按场次定的，可能记的是
                    # 另一个角色。P9 s19 本镜只有林晚，axis_left 却是「陈默」，于是提示词
                    # 同时出现 "Chen Mo stays on frame left" 和 "Lin Wan on frame right"，
                    # 模型只好画两个人。改成先确认本镜主角是不是轴线上的那位，再决定左右。
                    _solo = next((str(c).strip() for c in (sh.get("characters") or [])
                                  if str(c).strip()), "")
                    _enm = sh.get("_en") or {}
                    _al_en = (_enm.get("axis_left") or "").strip()
                    _ar_en = (_enm.get("axis_right") or "").strip()
                    _side, _who_en = "", ""
                    if _solo and _al and _solo == _al and _al_en:
                        _side, _who_en = "left", _al_en
                    elif _solo and _ar and _solo == _ar and _ar_en:
                        _side, _who_en = "right", _ar_en
                    if _who_en:
                        guidance = ("same staging as the previous shot; "
                                    f"{_who_en} stays on frame {_side}, single-subject framing, "
                                    "camera stays on one side of the 180-degree line")
                    else:
                        # 本镜主角不在这条轴线上（或拿不到英文名）→ 只锁单人取景，不点人名
                        guidance = ("same staging as the previous shot; "
                                    "single-subject framing, only one person in frame, "
                                    "camera stays on one side of the 180-degree line")
            elif cd:
                guidance = (f"same staging and lighting as previous shot; "
                            f"subject {DIR_EN.get(cd, '')}")
        sh["prev_summary"] = prev_summary if prev_summary else ""
        # 【#329】出口状态：本镜结束时的可见状态（英文，直接进尾帧/视频提示词）。
        # 同场下一镜的 entry_state 就是它——两头对上，"接着演"才有依据。
        _cur_en = _real_act((sh.get("_en") or {}).get("action") or "")
        _cur_state_en = ((sh.get("_en") or {}).get("state") or "").strip()
        _exit_bits = [x for x in (_cur_state_en, _cur_en) if x]
        sh["exit_state"] = (f"ends with: {_clip_chars('; '.join(_exit_bits), 90)}"
                            if _exit_bits else "")
        _exit_zh = [x for x in (_real_act(sh.get("state")), _real_act(sh.get("action"))) if x]
        sh["exit_state_cn"] = (f"本镜结束于：{'；'.join(_exit_zh)[:60]}" if _exit_zh else "")
        if not sh.get("entry_state"):
            sh["entry_state"] = ("new scene setup: open on a fresh establishing framing, "
                                 "characters enter the new space" if prev is None
                                 or prev.get("scene_name") != sh.get("scene_name") else "")
            sh["entry_state_cn"] = sh.get("entry_state_cn") or "新场景：以建立镜开场，人物进入新空间"
        sh["next_goal"] = (f"sets up next shot: {_clip_chars(shots[i+1].get('action', ''), 60)}"
                           if i + 1 < len(shots) and shots[i+1].get("scene_name") == sh.get("scene_name")
                           else "")
        sh["continuity_guidance"] = guidance
        sh["composition_anchor"] = sh.get("composition_anchor") or (
            "rule of thirds, leave negative space in the gaze direction"
            if sh.get("screen_direction") else "")
        prev = sh
