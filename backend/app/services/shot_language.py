"""#324 镜头语言层：按秒叙事 / 施法具体动作 / 动作分层 / 运动模糊 / 自发光分层。

用户的四条要求（2026-12-19，P17 ep3 验收后）：

1. **叙事按秒拆解** —— `continuity.beats_text()` 只把动作切成最多 4 拍、按文本长度
   分时长，5 秒以上的镜头会出现「一拍三秒」，模型拿到的是"一段话"而不是"每一秒干什么"。
   这里改成**逐秒时间轴**：每秒一条，长拍自动拆成"起势 / 续行 / 收势"，
   模型一眼能看到第 3 秒该画到什么程度。
2. **施法要写具体动作** —— 拆镜模型只会写 `casts a spell` / `施法`，i2v 拿到这种词
   只能拍成"抬手发光"。这里给一套真实可拍的手部/身体编排（掐诀、结印、翻掌、推掌、
   指节依次弹开），并且在缺省时按镜位补上"从胸口推到肩高"这类位移。
3. **动作不能只有一层** —— 只有主体动作时画面像"贴纸平移"。这里固定补一层
   **次级动作与跟随**（衣袖/下摆滞半拍、发丝迟落、灯火与粒子被同一次动作带起），
   并且要求"主次必须在同一秒内同时可见"。
4. **运动模糊 + 自发光分层（Massive 式）** —— 运动模糊只作用在**动的部件**上
   （手、袖、飞散粒子），脸与静止背景保持锐利；自发光分三层：核心过热白 →
   中层暖光 → 边缘弥散，bloom 收在光源内部，不许糊到皮肤细节上。
   这两条都做**门控**：没有快速动作/粒子就不加拖影词，没有发光体就不加自发光词，
   否则会给静止镜硬塞"拖影"，反而把画面拉花（#323 之前踩过 `fast` 导致整屏拖影）。

只提供纯函数，由 `script_service` 在两条链路（拆解 / rebuild）组装提示词时调用。
"""

from __future__ import annotations

import re

# ---------------------------------------------------------------- 1. 逐秒时间轴
_CJK = re.compile(r"[\u4e00-\u9fff]")
# 一秒以内的动作词，用来判断"这一拍是不是真的能在一秒内完成"
_FAST = re.compile(r"\b(flick|snap|jerk|fling|throw|dash|slam|whip|kick|spin|burst)\b|"
                   r"(猛地|一把|甩|抛|掷|扑|踹)", re.I)
# 会带出拖影的东西：快速肢体、飞散粒子、衣袂、雨雪、火星
_TRAIL = re.compile(r"\b(hand|hands|arm|sleeve|robe|hair|cloth|cloth hem|particles?|sparks?|"
                    r"embers?|snow|snowflakes?|rain|dust|petals?|smoke|mist|lantern tassels?)\b|"
                    r"(袖|袍|下摆|发|粒子|火星|雪|雨|尘|花瓣|烟雾|灯穗)", re.I)
_GLOW = re.compile(r"\b(glow|glowing|glows|flame|fire|ember|light|lantern|candle|moon|"
                   r"talisman|sigil|rune|spark|shine|shimmer)\b|"
                   r"(灯|火|焰|光|烛|月|符|咒|灵光|微光|亮)", re.I)


def _weights(beats: list[dict]) -> list[float]:
    return [max(4, len(re.sub(r"[^\u4e00-\u9fa5A-Za-z0-9 ]", "", b.get("text") or "")))
            for b in beats]


def _merge_to(beats: list[dict], dur: int) -> list[dict]:
    """拍数比秒数多时，**合并拍**（而不是改秒数）。

    踩坑（本模块首版）：这里是按"把后面拍的秒数并进前一拍"写的，
    可合并后总秒数守恒（1+1=2），`while sum > dur` 永远不成立 → 死循环，
    用 faulthandler 才定位到 `_alloc_seconds` 的 while 行。合并的对象必须是拍。
    """
    bs = [dict(b) for b in beats]
    while len(bs) > dur and len(bs) > 1:
        last = bs.pop()
        bs[-1]["text"] = f"{bs[-1].get('text') or ''}, {last.get('text') or ''}".strip(", ")
    return bs


def _alloc_seconds(beats: list[dict], dur: int) -> list[int]:
    """整秒分配：每拍至少 1 秒，多出来的秒按文本长度补给最"挤"的拍。"""
    n = len(beats)
    if n == 0:
        return []
    weights = _weights(beats)
    alloc = [1] * n
    left = max(0, dur - n)
    guard = 0
    while left > 0 and guard < 1000:
        i = max(range(n), key=lambda k: weights[k] / alloc[k])
        alloc[i] += 1
        left -= 1
        guard += 1
    return alloc


def _pieces(text: str) -> list[str]:
    return [p.strip() for p in re.split(r",\s*|，", text or "") if p.strip()]


def _group(pieces: list[str], k: int) -> list[str]:
    """把 k 个分句尽量均匀地装进 n 组（n<=k）。"""
    k = max(1, min(k, len(pieces)))
    out: list[str] = []
    cursor = 0
    for i in range(k):
        take = (len(pieces) - cursor) // (k - i)
        out.append(", ".join(pieces[cursor: cursor + take]))
        cursor += take
    return out


def second_timeline(beats: list[dict], duration: int, max_seg: int = 10) -> str:
    """逐秒节拍串：`[0s-1s] ...; [1s-2s] ...`。

    一拍占多秒时**按分句铺开**（而不是把同一句复制三遍）：
    分句够就一句一秒；不够就补"同一动作续行/落定"的短句，保证每秒都有明确任务。
    """
    if not beats:
        return ""
    dur = max(2, min(int(duration or 4), 30))
    beats = _merge_to(beats, dur)
    alloc = _alloc_seconds(beats, dur)
    texts = [b.get("text") or "" for b in beats]
    if len(alloc) != len(texts):
        pack: list[str] = []
        cursor = 0
        for a in alloc:
            group = texts[cursor: cursor + max(1, a)]
            pack.append(", ".join(x for x in group if x))
            cursor += max(1, a)
        texts = pack
    segs: list[str] = []
    t = 0
    for b, text, sec in zip(beats, texts, alloc):
        if not text:
            t += sec
            continue
        phase = (b or {}).get("phase") or "peak"
        if sec == 1:
            segs.append(f"[{t}s-{t + 1}s] {text}")
        else:
            pieces = _pieces(text)
            if len(pieces) >= sec:
                groups = _group(pieces, sec)
            else:
                groups = list(pieces)
                # 补秒不能写成空话：静势拍补"只呼吸与布料在动"，
                # 动作拍补"继续推进"，末秒统一落在"定型/落位"上
                still = phase in ("aftermath", "trigger") and not _FAST.search(text)
                while len(groups) < sec - 1:
                    groups.append("holds the pose, only breath, cloth and light keep moving"
                                  if still else "the same motion keeps developing, no pause")
                groups.append("holds still as the shape settles on the new mark"
                              if still else "the motion lands and settles on the new mark")
            for k, g in enumerate(groups[:sec]):
                segs.append(f"[{t + k}s-{t + k + 1}s] {g}")
        t += sec
    if len(segs) > max_seg:
        head, tail = segs[: max_seg - 1], segs[max_seg - 1:]
        segs = head + ["; ".join(tail)]
    return "; ".join(segs)


# ---------------------------------------------------------------- 2. 施法具体动作
_SPELL = re.compile(
    r"\b(casts? a spell|spell|incantation|chant|mudra|seal|talisman|sigil|rune|"
    r"channel(s|ing)? (qi|energy|spirit)|conjure|summon|hex|curse|blessing)\b|"
    r"(施法|掐诀|捏诀|结印|画符|念咒|引气|催动|祭出|驱符|法力|灵力)", re.I)

# 一套能拍得出来的手部编排，按"每秒一步"拆好：时间轴会把这三步各给一秒，
# 而不是把同一段话复制三遍（那是 token 浪费，模型也读不出先后）。
SPELL_STAGES = [
    "the finger seal forms: index and middle finger press together into a sword-seal, "
    "the thumb locks the little finger down",
    "the wrist snaps outward and the palm turns to face the target at chest height",
    "the arm pushes from the chest to shoulder height, elbow still soft, weight shifting "
    "onto the front foot, shoulders rotating a quarter turn with the palm",
]
SPELL_LAND = "the gesture holds and the light answers at the point it aims at"


def has_spell(text: str) -> bool:
    return bool(_SPELL.search(text or ""))


def concretize_beats(beats: list[dict], duration: int | None = None) -> list[dict]:
    """把"施法/结印"这类笼统拍**拆成逐秒可拍的步骤拍**。

    duration 够就给三步（掐诀→翻掌→推掌）+ 原拍的落点；不够就压缩成两步，
    保证每一秒都有具体的手在做具体的事，而不是"他施了个法"。
    """
    if not beats:
        return beats
    blob = " ".join((b.get("text") or "") for b in beats)
    if not has_spell(blob):
        return beats
    out = [dict(b) for b in beats]
    idx = next((i for i, b in enumerate(out) if has_spell(b.get("text") or "")), None)
    if idx is None:
        idx = next((i for i, b in enumerate(out) if b.get("phase") == "peak"), 0)
    original = out[idx].get("text") or ""
    stages = list(SPELL_STAGES)
    dur = int(duration or 0)
    if dur and dur < 5:
        # 4 秒左右：掐诀 → 翻掌+推掌 → 落点，三步刚好一秒一个
        stages = [stages[0], f"{stages[1]}, {stages[2]}"]
    new = [{"text": s, "phase": "trigger" if i == 0 else "peak"}
           for i, s in enumerate(stages)]
    new.append({"text": f"{SPELL_LAND}, {original}" if original else SPELL_LAND,
                "phase": "aftermath"})
    out[idx: idx + 1] = new
    return out


# ---------------------------------------------------------------- 3. 动作分层
_SECONDARY_EN = (
    "secondary action rides along with every move in the same second: sleeves and robe hem "
    "lag half a beat and swing back after the body stops, loose hair lifts and settles late, "
    "the lantern tassels and hanging cloth answer the same motion"
)


def secondary_seg(shot: dict) -> str:
    """有人物时补"次级动作/跟随"层；空镜不加（空镜的次级动作是风与粒子，另有处理）。"""
    if not (shot.get("characters") or []):
        return ""
    return _SECONDARY_EN


# ---------------------------------------------------------------- 4. 运动模糊
_BLUR_EN = (
    "controlled motion blur only on the moving parts: a 180-degree shutter look, short "
    "trails drag behind hands, sleeves and flying particles, the face and the still "
    "background stay pin-sharp, no full-frame smear"
)


def motion_blur_seg(shot: dict) -> str:
    """有快速动作或飞散粒子才加拖影词；静止镜加了只会把画面拉花。"""
    if not (shot.get("characters") or []):
        return ""
    blob = " ".join(str(shot.get(k) or "") for k in ("action", "subject_action", "sfx"))
    blob += " " + " ".join((b.get("text") or "") for b in (shot.get("action_beats") or []))
    if not (_FAST.search(blob) or _TRAIL.search(blob)):
        return ""
    return _BLUR_EN


# ---------------------------------------------------------------- 5. 自发光分层
_EMISSIVE_EN = (
    "self-illumination is layered like a Massive render pass: a blown-out white-hot core "
    "inside the light, an amber mid-glow around it, a soft haze falloff at the outer edge, "
    "bloom clipped to the light source itself, the glow never washes over skin pores or "
    "fabric weave"
)


def emissive_seg(shot: dict) -> str:
    """画面里真有发光体才加；判据是光位/动作/道具/特效里出现灯、火、符、月这类词。"""
    blob = " ".join(str(shot.get(k) or "") for k in
                    ("light", "light_baseline", "action", "subject_action", "props",
                     "vfx_note", "atmosphere"))
    blob += " " + " ".join((b.get("text") or "") for b in (shot.get("action_beats") or []))
    if not _GLOW.search(blob):
        return ""
    return _EMISSIVE_EN


# ---------------------------------------------------------------- 6. 汇总
def video_layers(shot: dict) -> str:
    """视频提示词尾部追加的四段（空的自动跳过），顺序即模型读取顺序。"""
    return ", ".join(x for x in (secondary_seg(shot),
                                 motion_blur_seg(shot),
                                 emissive_seg(shot)) if x)