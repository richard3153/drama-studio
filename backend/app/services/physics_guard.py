"""#263 物理与人体结构守卫（首帧 + 视频共用）。

用户看完 ep9 成片的四句话：风格没锁死、人物姿势怪异、动作不连贯违反物理、镜间衔接生硬。
前一轮（#250）只修了"风格词排在后面"，这一轮补的是另外三件：

1. **风格锁在视频阶段失守**。首帧虽然把 style_lock 顶到了最前，但 `video_prompt`
   走的是另一条路：`wrap_video_prompt` 只在末尾追加模型方言尾巴，`_vocab_positive`
   也是追加到尾部。i2v 模型读到的第 1 句是"action beats ..."，风格词在 400 字符之后
   ——和 #250 首帧踩的是同一个坑。这里把它顶回去。
2. **姿势怪异**。首帧提示词里只有"演什么"，没有任何一句约束"人是站在地上的"：
   重心的落点、脚与地面的接触、手臂在躯干自然延长线上，全没写。Qwen-Image 就按
   画册里最抢眼的姿势画，出来就是扭腰反折、浮空、手穿过道具。
3. **动作违反物理**。视频只有三拍时间轴，没有质量与接触：模型只能把"抬手→递出→放下"
   平均成缓慢漂移。补的是受力链（谁推谁、接触点在哪、动量怎么收），而不是再堆形容词。

设计口径：**只加短句，不加长句**。每句控制在 12 个词以内，按动作类型挑 1-2 句，
总增量压在 40 词以内，避免又把风格词挤出前段（那是 #198 的老坑）。
"""

from __future__ import annotations

import json
import re

# 【#339】主体锁定句：镜头里有人时，i2v 必须"人不动、只动次要元素"。
# 现场（P20 s11，近景沈砚站在裂开的石壁旁，3 秒）：action beats 写的是
# 「裂缝从画面上方裂开 → 绿光 outward 爆开 → 动作落定」，模型为了同时满足
# 这三拍，把站在原地的沈砚重画成"侧身伸手抓光"——脸、发型、服装全换，
# 还多出一条黑色飘带。s1（手捏断剑残片的近景）同病：后 1.5 秒变成挥剑打戏。
# 4 步 turbo 档吃不住"人物不动 + 环境在变"这种双层语义，必须显式锁死主体。
_CAST_LOCK = ("the same people stay exactly where they are and keep the same pose, face and "
              "costume throughout, only secondary motion such as breathing, cloth settling, "
              "drifting dust and light changes, no new character enters the frame, no cut")

# ---------------------------------------------------------------- 动作分类

_WALK = ("走", "跑", "迈", "冲", "奔", "追", "逃", "踏入", "进车", "出站", "踱",
         "walk", "run", "step", "stride", "dash", "approach", "enter")
_GRIP = ("拿", "抓", "握", "攥", "递", "举", "接", "扣", "拽", "拉", "扶", "按",
         "握紧", "塞", "抽", "掏", "接住", "交到", "递出",
         "hold", "grip", "grab", "hand", "pass", "raise", "lift", "pull", "push",
         "clutch", "take")
_STRIKE = ("打", "推", "撞", "砸", "踢", "抽打", "挥", "刺", "冲撞", "撞开",
           "strike", "punch", "hit", "kick", "shove", "slam", "swing", "stab")
_SIT = ("坐", "跪", "蹲", "躺", "靠坐", "sit", "kneel", "crouch", "lie", "squat")
_TURN = ("回头", "转身", "扭头", "看向", "转头", "转过来",
         "turn", "look back", "glance", "rotate")
_RISE = ("站起", "起身", "下车", "上车", "爬起", "起身",
         "stand up", "get up", "rise", "board", "alight")

# ---------------------------------------------------------------- 视频侧约束

_BASE_VIDEO = ("continuous weight-bearing motion, weight shifts through the hips, "
               "feet stay planted between steps, natural joint articulation, "
               "no floating, no sliding, no limb duplication")

_BY_CLASS_VIDEO = {
    "walk": ("footfalls alternate heel to toe, each step lands on solid floor, "
             "no gliding or treadmill drift"),
    "grip": ("hand closes on the object first, then the arm moves, "
             "the object keeps its shape and weight in the palm"),
    "strike": ("force travels from the back foot through the hip into the arm, "
               "impact stops at the contact point, body recoils with mass"),
    "sit": ("body lowers under control, contact with the seat or floor is stable, "
            "no sinking or hovering"),
    "turn": ("the turn is led by the shoulders and hips, the head turns a beat earlier, "
             "feet pivot instead of sliding"),
    "rise": ("push off the supporting leg to rise, spine stays stacked, "
             "no levitating upward"),
    "idle": ("subtle breathing and micro weight shift only, pose stays anchored, "
             "no drifting or morphing"),
}

# ---------------------------------------------------------------- 首帧侧约束

_BASE_FRAME = ("anatomically consistent figure, relaxed shoulders, both feet on the ground, "
               "arms in a natural line with the torso")

# 【#287b】特写/近景不能补"脚踩地、迈步"这类下肢词。
# P14 实测：s21 是"苏芮嘴角抽动"的特写，提示词尾巴上却挂着
# "both feet on the ground … mid-stride with one foot forward and the other pushing off"
# —— 模型照字面把画幅拉到脚上，出一张只有小腿和靴子的图；s21–s25 连着五镜同一个病。
# 全身约束对中景/全景是"防扭曲"，对特写是"改构图"，所以按景别换一套：
#   · 特写：只约束头颈肩（脸是主体，下半身根本不在画内）
#   · 近景：约束上半身（手臂到手，腿不在画内）
#   · 中景/全景：保留原来的全身版本
_BASE_FRAME_CLOSE = ("anatomically consistent head and neck, symmetric shoulders, "
                     "the head sits naturally on the shoulders")

# 【#292】部位特写专用：只约束手本身，不提头颈肩（提了 Qwen 就把画幅拉回上半身）
_BASE_PART = ("anatomically correct hand, exactly five digits, fingers curled and overlapping "
              "with fingertips hidden inside the palm, no extra or fused fingers, "
              "no head or face in the frame")


def _part_only(shot) -> bool:
    """画面主体是手/脚本身（而不是"人在说话"）。"""
    try:
        t = _blob(shot)
    except Exception:
        return False
    if not re.search(r"指节|指尖|手指|掌心|手掌|手腕|拳头|指甲|脚踝|脚趾", t or ""):
        return False
    if re.search(r"面部|脸部|脸上|表情|嘴角|五官|眼泪|脸颊|眼|目光|眼神|眉|喉|脖|颈", t or ""):
        return False
    return bool(re.search(r"手|掌|指|腕|拳|脚|踝", t or ""))
_BASE_FRAME_NEAR = ("anatomically consistent upper body, level shoulders, "
                    "arms in a natural line with the torso")

# 特写里这些"动作尾巴"会把画幅往下拉，一律不补；grip 例外（手在画内才需要判可读性）
_CLOSE_TAIL_SKIP = ("walk", "sit", "rise", "strike", "turn")


def _size_class(shot) -> str:
    sz = str(getattr(shot, "shot_size", "") or "")
    low = sz.lower()
    if "特写" in sz or "close" in low:
        return "close"
    if "近景" in sz or "near" in low:
        return "near"
    return "body"

_BY_CLASS_FRAME = {
    "walk": "mid-stride with one foot forward and the other pushing off",
    "grip": "the hand wraps the object from a plausible angle, fingers readable",
    "strike": "the motion reads in one clear direction, torso and limbs rotated together",
    "sit": "seated with the pelvis on the surface, knees and feet in believable places",
    "idle": "standing at rest with weight on both feet, no contorted pose",
}

# 只在正向里点名、负向里兜底的结构性错误
BAD_STRUCT_NEG = ("twisted torso", "broken joints", "extra limbs", "floating body",
                  "hand through object", "rubber limbs", "backwards knee")


def _blob(shot) -> str:
    parts = []
    for k in ("subject_action", "action", "blocking", "state", "posture",
              "video_prompt", "image_prompt", "description"):
        v = getattr(shot, k, "")
        if isinstance(v, str) and v.strip():
            parts.append(v.strip())
    return " ".join(parts).lower()


def action_class(shot) -> str:
    """把镜头卡的动作归到一个受力量级。顺序即优先级：打 > 位移 > 起身 > 坐 > 持物 > 转身。"""
    t = _blob(shot)
    if not t:
        return "idle"
    if any(w in t for w in _STRIKE):
        return "strike"
    if any(w in t for w in _WALK):
        return "walk"
    if any(w in t for w in _RISE):
        return "rise"
    if any(w in t for w in _SIT):
        return "sit"
    if any(w in t for w in _GRIP):
        return "grip"
    if any(w in t for w in _TURN):
        return "turn"
    return "idle"


def video_tokens(shot) -> str:
    """视频提示词要补的那 1-2 句（英文，短）。无人物镜返回空。"""
    if _no_person(shot):
        return ""
    cls = action_class(shot)
    tail = _BY_CLASS_VIDEO.get(cls, "")
    return ", ".join(x for x in (_BASE_VIDEO, tail) if x)


def frame_tokens(shot) -> str:
    """首帧提示词要补的那 1 句（英文，短）。无人物镜返回空。

    【#287b】按景别换约束集：特写/近景不补下肢词，否则"脸的特写"会被画成
    "小腿和靴子"（P14 s21–s25 五连击的机制）。
    """
    if _no_person(shot):
        return ""
    cls = action_class(shot)
    sz = _size_class(shot)
    # 【#292】部位特写：别补"头颈肩自然"——那句话会把画幅拉回上半身，P14 s32
    # 手部特写末尾挂着 "the head sits naturally on the shoulders"，出图必然是大头照。
    if _part_only(shot):
        return _BASE_PART
    if sz == "close":
        base = _BASE_FRAME_CLOSE
        tail = _BY_CLASS_FRAME.get(cls, "") if cls in ("grip",) else ""
    elif sz == "near":
        base = _BASE_FRAME_NEAR
        tail = _BY_CLASS_FRAME.get(cls, "") if cls in ("grip", "idle") else ""
    else:
        base = _BASE_FRAME
        tail = _BY_CLASS_FRAME.get(cls, "")
    return ", ".join(x for x in (base, tail) if x)


def _no_person(shot) -> bool:
    """空镜/纯道具镜不补人体约束（会把"两只手"画成人）。"""
    try:
        chars = getattr(shot, "characters_json", "") or "[]"
        if isinstance(chars, str):
            import json
            chars = json.loads(chars or "[]")
        if not [x for x in chars if str(x).strip()]:
            return True
    except Exception:
        pass
    t = _blob(shot)
    return bool(re.fullmatch(r"\s*", t))


_STYLE_WORDS = ("anime", "cel shading", "cel-shading", "lineart", "line art",
                "flat color", "animation style", "style,",
                "photorealistic", "photoreal", "cinematic photo", " 3d ")


def _is_style_seg(seg: str) -> bool:
    s = (" " + seg.strip().lower() + " ")
    return any(w in s for w in _STYLE_WORDS)


def _dedupe(p: str) -> str:
    """逗号分段去重（保序）。风格锁顶回去之后，头部常和原有风格词重复，
    重复 token 会摊薄注意力（#250 的同一结论）。"""
    seen: set[str] = set()
    out: list[str] = []
    for seg in p.split(","):
        k = seg.strip().lower()
        if not k:
            continue
        if k in seen:
            continue
        seen.add(k)
        out.append(seg.strip())
    return ", ".join(out)


def apply_video(prompt: str, shot, style_lock: str = "") -> str:
    """视频提示词收口：物理句插到动作段之后，风格锁顶到最前（并吃掉头部旧风格词）。

    物理句插在 "action beats" 之后而不是末尾——尾部是 T5 注意力最弱的位置，
    而 "action beats" 恰恰是视频模型真正照着演的那一段，紧跟着写才生效。
    """
    p = (prompt or "").strip()
    tok = video_tokens(shot)
    # 【#339】有人物的镜追加"主体锁定"（见 _CAST_LOCK 注释）。和物理句插在同一处：
    # 紧跟 action beats，那是视频模型真正照着演的一段。
    try:
        _cast = json.loads(getattr(shot, "characters_json", "") or "[]")
    except Exception:
        _cast = []
    lock = _CAST_LOCK if _cast else ""
    add = ", ".join(x for x in (tok, lock) if x)
    if add and "weight-bearing" not in p.lower() and "keep the same pose" not in p.lower():
        m = re.search(r"action beats\s*:", p, re.IGNORECASE)
        if m:
            # 找到 beats 段的结尾（下一个分句段落，通常是镜头/光线指令）
            seg_end = len(p)
            for stop in ("camera", "lens", "light", "color", "single continuous shot"):
                i = p.lower().find(stop, m.end())
                if i > 0:
                    seg_end = min(seg_end, i)
            p = p[:seg_end].rstrip(" ,") + ", " + add + ", " + p[seg_end:].lstrip(" ,")
        else:
            p = p + ", " + add
    if style_lock:
        from .shot_service import _force_style_head  # 复用 #250 的同一把尺子
        _first = style_lock.split(",")[0].strip().lower()
        if _first and _first not in p.lower()[:140]:
            # 头部已有一段别的风格词（"2D anime style, cel shading, clean lineart"）：
            # 直接顶上去会变成两套风格词并存，先把它摘掉再锁。
            segs = [s.strip() for s in p.split(",") if s.strip()]
            while segs and _is_style_seg(segs[0]):
                segs.pop(0)
            p = ", ".join(segs)
        p = _force_style_head(p, style_lock)
    return _dedupe(p)


def apply_frame(prompt: str, shot) -> str:
    """首帧提示词收口：补一句人体结构约束（已有时不重复）。"""
    p = (prompt or "").strip()
    tok = frame_tokens(shot)
    if tok and "anatomically consistent" not in p.lower() and "feet on the ground" not in p.lower():
        p = p.rstrip(" ,") + ", " + tok
    return p


def neg_extra(shot) -> str:
    """有人的镜头才加结构类负面词（约 8 个 tag，不挤占画面语义）。"""
    if _no_person(shot):
        return ""
    return ", ".join(BAD_STRUCT_NEG)


_HANDOFF = ("motion direction and gaze carry over from the previous shot, "
            "the body keeps travelling the way it was already moving")


def handoff_clause(prev, cur) -> str:
    """同场景相邻镜的接力句（#263）。

    用户说的"衔接生硬"有一半来自这里：每一条 i2v 都是独立采样，虽然后一镜首帧是
    从上镜落幅接过来的，但**运动方向**没有继承——上镜人物向右走出画，下镜却从
    静止开始朝左演。动作方向断了，观众就觉得"跳了一下"。
    只在同场景、且上镜确实有人物时补，跨场景（转场）不补，那是导演要的切。
    """
    if prev is None or cur is None:
        return ""
    sn_prev = (getattr(prev, "scene_name", "") or "").strip()
    sn_cur = (getattr(cur, "scene_name", "") or "").strip()
    if not sn_prev or sn_prev != sn_cur:
        return ""
    if _no_person(cur):
        return ""
    return _HANDOFF