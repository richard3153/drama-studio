"""#327 拆解后处理三闸门：主体越界 / 近重复镜 / 定帧。

为什么要有这一层：拆解是 LLM 逐场写的，它会在"单镜画面"里犯三类机械错误，
而这三类错误每一类都被下游（首帧/视频/成片）成倍放大：

1. **主体越界**：镜头 `characters` 只写了林晚，动作却写成「苏清右手利爪扣住林晚手腕」。
   P19 ep7 s22/s23 现场：利爪是林晚手背青纹变的（同一集 s21 明写），却被安到苏清身上；
   s22 还让"爪"去扣林晚自己的手腕。这种句子会直接进首帧提示词，模型只能照画。
   规则可判的部分就地改：越界人名 → 本镜实到角色；再修"扣住自己"的自指宾语。
2. **近重复镜**：同一件事（青纹浮现）连写 4 镜（P19 s7/s9/s21/s26），
   成片就是同一格画面反复闪，且白烧 4 次显卡。同场同角色 + 动作文本高度重合 → 合掉后一镜。
3. **定帧**：动作里写「拉远至…全身定帧」（P19 s24）。i2v 拿到"定格"就真的不动，
   成片出现"视频却像图片"的静帧。这里把定格词改成环境微动句。

全部就地改 `shots`（list[dict]），返回统计 + 问题清单，由调用方 decide 是否 update_progress。
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

# 肢体类特效：这类词出现在"某人右手…"里时，归属是唯一的（谁的纹/爪就是谁的），
# 因此可以直接判定越界人名是写错了。
BODY_VFX = ("利爪", "青色利爪", "青纹", "剑纹", "血纹", "鳞片", "骨刺", "触手", "鬼手")

# 定格类词：i2v 拿到就会真的冻住画面
_FREEZE_RE = re.compile(r"[，,；;]?\s*(?:镜头)?(?:死死|猛地)?(?:定格|定帧|静帧|冻结)(?:一瞬|一帧|成定帧|至[^，。；]*)?")
_MICRO_MOTION = "雨丝持续斜落，衣角与发丝被风扯动，画面不冻结"

# 自指宾语：爪/手扣住"自己"。中间要原样保留（"右手利爪"），只换宾语那一个人名。
_SELF_OBJ_RE = r"({actor})([^，。；]{{0,6}}?)(扣住|抓住|掐住|勒住|按住|捏住)({actor})"

_PUNCT_RE = re.compile(r"[\s，,。.、；;：:「」“”\"'（）()！!？?~—\-]+")
# 台词里的「（冷硬/拍桌）」这类情绪+动作注记：比对重复台词时要先剥掉
_DLG_PAREN_RE = re.compile(r"[（(][^）)]{0,20}[）)]")

# 高信息量镜（点名、破碎、见血、爆发）：任何"合并"都不许删它们，
# 否则上限一压就把"抓碎令牌"这种全片 pay-off 删掉（P19 实测：s22/s23 被删）。
_KEEP_RE = re.compile(r"碎|裂|爆|撞|斩|刺穿|血|纹|爪|令牌|断玉|剑")

# 【#329】"有肢体、没人物"的动作：P18 ep5 s6 现场 —— characters=[]、props=[]，
# 动作却写「手握着铁锹疯狂挖掘」。这种镜头进提示词就是"无主的手"，
# 模型只能画一只凭空出现的手，前后完全接不上（用户原话：不知道发生了什么）。
_ORPHAN_BODY_RE = re.compile(
    r"(?:一只|一双)?(?:手|双手|手指|手掌|手腕|手臂|拳头|指尖)"
    r"|握着|抓住|攥着|捏着|提着|举着|拖着|按着")
# 空镜里允许的动作词（环境本身在动），这些不算"有肢体没人物"
_AMBIENT_OK_RE = re.compile(r"沙|尘|雾|雨|风|光|影|火|烟|水|滴|晃|摇|闪|飘|落|升|蔓|渗")


def fix_orphan_action(shots: list[dict]) -> list[tuple]:
    """「有手部/持物动作，却没有人物」的镜 → 补主体或改成空镜环境动作。

    P18 ep5 实测：20 镜里 s6 是"手握着铁锹疯狂挖掘"却 characters=[]、props=[]；
    s5 是"无角色动作"的空镜。用户看到的剪辑就是"黑漆漆一场 → 莫名其妙一只手挖土"。
    处理顺序：
      1. 上一镜同场有人 → 继承同一个人（谁在挖土一目了然）；
      2. 否则取全片首个出场角色（本集主角）；
      3. 一个角色都没有（真·空镜集）→ 把动作改写成环境动作，别画无主的手。
    """
    fixed: list[tuple] = []
    cast_seen: list[str] = []
    for sh in shots or []:
        for n in _as_list(sh.get("characters")):
            if n not in cast_seen:
                cast_seen.append(n)
    prev_chars: list[str] = []
    # 【#339】动作里点名了角色、characters 却是空的镜（P20 ep8 s22「沈砚死死攥住断剑…」）。
    # 下面两条判据只认"手/握着"这类无主写法，认不出带主语的句子；
    # 这种镜进首帧会按空镜出图，画面上只剩一把剑，人物整段消失（s19/s24 是真道具镜，
    # 动作里不点名，所以不会被误补）。
    for sh in shots or []:
        names = _as_list(sh.get("characters"))
        act = str(sh.get("action") or "")
        if names or not act:
            continue
        for cand in cast_seen:
            if cand and act.lstrip().startswith(cand):
                sh["characters"] = [cand]
                slots = sh.get("image_slots")
                if isinstance(slots, dict) and slots.get("subject_action"):
                    slots["subject_action"] = act
                fixed.append((sh.get("idx"), act, f"点名补主体 {cand}"))
                break
    for i, sh in enumerate(shots or []):
        names = _as_list(sh.get("characters"))
        act = str(sh.get("action") or "")
        if names or not act or _AMBIENT_OK_RE.search(act) and not _ORPHAN_BODY_RE.search(act):
            if names:
                prev_chars = names
            continue
        if not _ORPHAN_BODY_RE.search(act):
            prev_chars = names or prev_chars
            continue
        donor = [x for x in prev_chars if x] or ([cast_seen[0]] if cast_seen else [])
        if donor:
            sh["characters"] = list(donor)
            _d0 = donor[0]
            if not re.match(rf"^\s*{re.escape(_d0)}", act):
                if act.startswith("手"):
                    # "手握着铁锹" → "陈九斤双手握着铁锹"（去一个"手"字，避免"陈九斤的手握着"这种别扭句）
                    sh["action"] = f"{_d0}双手{act[1:]}" if act[1:2] in ("握", "抓", "攥", "按", "举", "提", "拖", "挖") \
                        else f"{_d0}的{act}"
                elif act[0] in "，。、；":
                    sh["action"] = f"{_d0}{act}"
                else:
                    sh["action"] = f"{_d0}的{act}" if act[:2] in ("双手", "手指", "手掌", "手臂", "拳头") else f"{_d0}{act}"
            slots = sh.get("image_slots")
            if isinstance(slots, dict) and slots.get("subject_action"):
                slots["subject_action"] = sh["action"]
            fixed.append((sh.get("idx"), act, f"补主体 {donor[0]}"))
            prev_chars = list(donor)
        else:
            # 没有任何角色可用：改成"环境里有什么在动"，不给模型画手的机会
            sh["action"] = f"沙尘与碎屑在黑暗中缓慢浮动，{act}留下的痕迹留在画面里"
            slots = sh.get("image_slots")
            if isinstance(slots, dict) and slots.get("subject_action"):
                slots["subject_action"] = sh["action"]
            fixed.append((sh.get("idx"), act, "改为空镜环境动作"))
        sh["_idx_keep"] = i
    return fixed


def _names(shots: list[dict]) -> list[str]:
    """全片出现过的角色名（按出现次数降序），用于识别"越界人名"。"""
    from collections import Counter
    c: Counter = Counter()
    for sh in shots or []:
        for n in (sh.get("characters") or []):
            n = str(n or "").strip()
            if n:
                c[n] += 1
    return [n for n, _ in c.most_common()]


def _as_list(v) -> list[str]:
    if isinstance(v, str):
        try:
            import json
            v = json.loads(v)
        except Exception:
            v = [v]
    return [str(x).strip() for x in (v or []) if str(x).strip()]


_DLG_SPEAKER_RE = re.compile(r"^\s*([^：:（(]{1,16})\s*(?:[（(][^）)]*[）)])?\s*[：:]")


def _speaker_of(sh: dict) -> str:
    """取本镜说话人。

    【#365 P25 现场】`dialogue` 在库里是**字符串**（`角色名（语气）：台词` 多行），
    早期曾短暂用 `{"speaker":..,"text":..}` 字典，`fix_cast_mentions` 只按字典取，
    玄幻集拆解到 93% 直接 `AttributeError: 'str' object has no attribute 'get'`
    把整集 66 镜的成果全废掉。这里两种形态都认：字典取 speaker，字符串从首行
    `名字：` / `名字（语气）：` 里剥出说话人。
    """
    d = sh.get("dialogue")
    if isinstance(d, dict):
        return str(d.get("speaker") or "").strip()
    text = str(d or "").strip()
    if not text:
        return ""
    for line in text.splitlines():
        m = _DLG_SPEAKER_RE.match(line)
        if m:
            return m.group(1).strip()
    return ""


def _fix_self_object(text: str, actor: str, other: str) -> str:
    rx = re.compile(_SELF_OBJ_RE.format(actor=re.escape(actor)))
    return rx.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{other}", text)


_VERB = ("扣住", "抓住", "掐住", "勒住", "按住", "捏住", "握紧", "捏碎", "抬手", "俯视",
         "踏", "踩", "后退", "抬头", "转身", "伸手", "挥", "劈", "刺", "弹", "举", "推")


def _is_subject(text: str, name: str) -> bool:
    """人名是不是这句的主语（句首，或逗号后紧跟动词/身体部位）。宾语位置不算越界。"""
    for m in re.finditer(re.escape(name), text or ""):
        before = text[:m.start()]
        head = bool(re.search(r"(^|[，,。；;：:])\s*$", before))
        tail = text[m.end():m.end() + 8]
        if head and (any(tail.startswith(v) for v in _VERB)
                     or re.match(r"(的)?(右|左)?(手|指|掌|腕|臂|身体|身影|脸)", tail)):
            return True
    return False


def fix_offcast_subjects(shots: list[dict]) -> dict:
    """主体越界：动作里出现本镜 cast 之外的角色名 → 归属肢体特效的改回本人，其余只报不擅改。"""
    episode_names = _names(shots)
    scene_cast: dict = {}
    for sh in shots or []:
        scene_cast.setdefault(sh.get("scene_no"), set()).update(_as_list(sh.get("characters")))
    fixed, warn = [], []
    for sh in shots or []:
        cast = _as_list(sh.get("characters"))
        act = str(sh.get("action") or "")
        if not cast or not act:
            continue
        present = set(cast)
        strangers = [n for n in episode_names if n not in present and n in act]
        if not strangers:
            continue
        # 只有"主语位置"才算越界：宾语位置（苏清俯视林晚里的林晚）是正常称呼。
        subjects = [n for n in strangers if _is_subject(act, n)]
        if not subjects:
            continue
        owner = cast[0]
        others = [n for n in sorted(scene_cast.get(sh.get("scene_no")) or set())
                  if n not in present]
        other = others[0] if others else "对手"
        new = act
        for s in subjects:
            new = new.replace(s, owner)
        new = _fix_self_object(new, owner, other)
        if new != act:
            sh["action"] = new
            slots = sh.get("image_slots")
            if isinstance(slots, dict) and slots.get("subject_action"):
                slots["subject_action"] = new
            note = f"主体越界：{'、'.join(subjects)}→{owner}"
            sh["state"] = (str(sh.get("state") or "") + f"｜{note}")[:80]
            fixed.append((sh.get("idx"), note))
    return {"fixed": fixed, "warn": warn}


def _norm_action(text: str) -> str:
    t = _PUNCT_RE.sub("", str(text or ""))
    for w in ("镜头", "画面", "特写", "近景", "中景", "全景", "远景", "拉远", "推向"):
        t = t.replace(w, "")
    return t


def _sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 0.95
    return SequenceMatcher(None, a, b).ratio()


def _beat_key(sh: dict) -> tuple:
    """同一拍的结构指纹：同场 + 同 cast + 同景别 + 同"关键物"。
    文本改写骗不过它——P19 s7/s9 换了说法（细纹/纹路）其实是同一格青纹特写。"""
    act = str(sh.get("action") or "")
    tokens = [t for t in BODY_VFX if t in act]
    tokens += [p for p in _as_list(sh.get("props")) if p and p in act]
    return (sh.get("scene_no"), "|".join(_as_list(sh.get("characters"))),
            str(sh.get("shot_size") or ""), tokens[0] if tokens else "")


def _dlg_key(text) -> str:
    """台词的归一化键：剥掉「（情绪/动作）」与全部标点空格，只留说话人和字。"""
    t = _DLG_PAREN_RE.sub("", str(text or ""))
    return _PUNCT_RE.sub("", t)


def dedupe_dialogue(shots: list[dict]) -> tuple[list[dict], list[tuple]]:
    """同一场里同一句台词只允许挂在一镜上。

    【#363 P24 现场】层 2 镜头表把「警察 B：把那个侧写图交出来」同时挂给了
    第 8、9 两镜（一版写 `（命令）`、一版写 `(命令/指画)`，只差括号全/半角），
    「陈野：那就别怪我不客气了」同时挂给第 18、19 两镜。成片里 TTS 会**把同一句
    台词念两遍**，观众听到的是复读；两镜画面又几乎一样，等于白烧两次显卡。
    处理：同台词 + 同景别 + 同道具且动作相近 → 后一镜整镜删掉；
    机位/景别确实不同的（正反打）→ 保留画面，只把后一镜的台词清空。
    """
    keep: dict[tuple, dict] = {}
    out: list[dict] = []
    dropped: list[tuple] = []
    for sh in shots or []:
        k = _dlg_key(sh.get("dialogue"))
        if not k:
            out.append(sh)
            continue
        key = (sh.get("scene_no"), k)
        prev = keep.get(key)
        if prev is None:
            keep[key] = sh
            out.append(sh)
            continue
        same_frame = (str(prev.get("shot_size") or "") == str(sh.get("shot_size") or "")
                      and "|".join(_as_list(prev.get("props"))) == "|".join(_as_list(sh.get("props"))))
        sim = _sim(_norm_action(prev.get("action") or ""), _norm_action(sh.get("action") or ""))
        if same_frame and sim >= 0.35:
            dropped.append((sh.get("idx"), prev.get("idx"), "同台词重复镜（台词只念一次）"))
            continue
        sh["dialogue"] = ""
        out.append(sh)
    return out, dropped


def dedupe_shots(shots: list[dict], cap: int = 24, thresh: float = 0.82) -> dict:
    """近重复镜合并 + 单集镜数上限（同场同 cast，动作文本高度重合即视为同一拍）。"""
    shots = shots or []
    keep: list[dict] = []
    dropped: list[tuple] = []
    seen_keys: set = set()
    for sh in shots:
        cast = "|".join(_as_list(sh.get("characters")))
        act = _norm_action(sh.get("action") or "")
        key = _beat_key(sh)
        if key[3] and key in seen_keys and not str(sh.get("dialogue") or "").strip():
            dropped.append((sh.get("idx"), "-", "同拍重复（关键物+景别一致）"))
            continue
        hit = None
        for k in reversed(keep[-4:]):
            if k.get("scene_no") != sh.get("scene_no"):
                continue
            if "|".join(_as_list(k.get("characters"))) != cast:
                continue
            if _sim(_norm_action(k.get("action") or ""), act) >= thresh:
                hit = k
                break
        if hit is not None:
            dropped.append((sh.get("idx"), hit.get("idx"), "近重复"))
        else:
            keep.append(sh)
            if key[3]:
                seen_keys.add(key)
    # 上限：仍然超，就把"和相邻镜最像"的冗余拍掉；高信息量镜（见 _KEEP_RE）不参与。
    while len(keep) > max(cap, 1):
        best, best_i = 0.0, None
        for i in range(1, len(keep)):
            a, b = keep[i - 1], keep[i]
            if a.get("scene_no") != b.get("scene_no"):
                continue
            if str(b.get("dialogue") or "").strip() or _KEEP_RE.search(str(b.get("action") or "")):
                continue
            s = _sim(_norm_action(a.get("action") or ""), _norm_action(b.get("action") or ""))
            if s >= best:
                best, best_i = s, i
        if best_i is None:
            break
        dropped.append((keep[best_i].get("idx"), keep[best_i - 1].get("idx"), "超上限合并"))
        keep.pop(best_i)
    if dropped:
        for i, sh in enumerate(keep, 1):
            sh["idx"] = i
    return {"shots": keep, "dropped": dropped}


def de_freeze(shots: list[dict]) -> list[tuple]:
    """定格/定帧 → 环境微动。i2v 里写"定格"必然出静帧。"""
    fixed = []
    for sh in shots or []:
        act = str(sh.get("action") or "")
        if not act or not _FREEZE_RE.search(act):
            continue
        new = _FREEZE_RE.sub("", act).strip(" ，,。；;")
        if new and not new.endswith(("动", "落", "晃")):
            new = f"{new}，{_MICRO_MOTION}"
        sh["action"] = new
        slots = sh.get("image_slots")
        if isinstance(slots, dict) and slots.get("subject_action"):
            slots["subject_action"] = new
        fixed.append((sh.get("idx"), act))
    return fixed


def fix_self_vfx(shots: list[dict]) -> list[tuple]:
    """肢体特效打自己： 「林晚的脖颈被青色利爪扣住」——爪是她自己的（同一集明写青纹变爪），
    这种句子进首帧就会被画成"自己被自己的爪子掐住"。改成可拍的自残/反噬写法：
    "{人}的{部位}被勒紧，{特效}在身侧暴涨张开"。"""
    fixed = []
    for sh in shots or []:
        act = str(sh.get("action") or "")
        cast = _as_list(sh.get("characters"))
        if not act or len(cast) != 1:
            continue
        owner = cast[0]
        vfx = next((t for t in BODY_VFX if t in act), "")
        if not vfx:
            continue
        rx = re.compile(rf"{re.escape(owner)}的(脖颈|咽喉|喉咙|手腕|肩|胸口)被[^，。；]{{0,8}}"
                        rf"({re.escape(vfx)})[^，。；]{{0,4}}(扣住|勒住|掐住|按住在?)")
        if not rx.search(act):
            continue
        part = rx.search(act).group(1)
        new = f"{owner}的{part}被勒紧，手背的{vfx}在身侧暴涨张开"
        sh["action"] = new
        slots = sh.get("image_slots")
        if isinstance(slots, dict) and slots.get("subject_action"):
            slots["subject_action"] = new
        fixed.append((sh.get("idx"), act))
    return fixed


def fix_cast_mentions(shots: list[dict]) -> dict:
    """**被动作点名的人必须在 cast 里，说话人必须在 cast 里**（P24 s5/s7/s11/s19）。

    【#363 P24 现场】层2 写 char 列表时经常漏人：
      · s7 动作「警察 B 站在右侧前景…」+ 台词「警察 B：把侧写图交出来」，
        但 characters 仍是 ['警察 A','陈野'] —— 说话人不在 cast，出图时没人说这句，
        参考图还喂了错的警察 A；
      · s5 动作「警察 A …左手推搡陈野的胸口」cast=['警察 A','陈野']，被推的
        **林默**（同场其它镜的主角）整个不在画内；
      · s11/s19「陈野…抵住林默肩膀」cast=['陈野'] —— 只有凶手，没有受害者，
        下文的人体局部特写因此把刀抵在凶手的肩上来拍。
    规则（只补不删，守住"画面里谁在场"这个事实）：
      1. 动作里点名 + 名字在全片卡司里 → 补进 cast（画外音/回忆里提到的除外）；
      2. 台词说话人不在 cast，但动作里点名 → 补进 cast；动作里也没提 → 只记 warn；
      3. cast 扩到 3 人以上时，把"既没被动作提到、也不是说话人"的挂名成员剔掉
        （否则参考图一路塞进去，多人镜越拍越乱）。
    """
    roster = _names(shots)
    for sh in shots or []:
        sp = _speaker_of(sh)
        if sp and sp not in roster:
            roster.append(sp)
    _OFFSCREEN = re.compile(r"(画外音|声音|喊声|哭声|笑声|回忆里|记忆里|电话里|对讲机里|身后传来)")
    fixed, warn = [], []
    for sh in shots or []:
        cast = _as_list(sh.get("characters"))
        act = str(sh.get("action") or "")
        if not act:
            continue
        sp = _speaker_of(sh)

        def _offscreen(n: str) -> bool:
            return any(_OFFSCREEN.search(act[max(0, m.start() - 6):m.start()])
                       for m in re.finditer(re.escape(n), act))

        add: list[str] = []
        for n in roster:
            if not n or n in cast or n in add or n not in act:
                continue
            # "画外音/身后传来"这类只是听见，不在画内
            if _offscreen(n):
                continue
            add.append(n)
        if sp and sp not in cast and sp not in add:
            if sp in act and not _offscreen(sp):
                add.append(sp)
            else:
                warn.append((sh.get("idx"), f"说话人 {sp} 不在本镜 cast 也不在动作里"))
        if not add:
            continue
        new_cast = cast + add
        if len(new_cast) >= 3:
            keep = [n for n in new_cast if n == sp or (n in act and not _offscreen(n))]
            new_cast = keep[:3] if keep else new_cast[:3]
        sh["characters"] = new_cast
        j = sh.get("characters_json")
        if isinstance(j, (str, list)):
            import json as _json
            try:
                sh["characters_json"] = _json.dumps(new_cast, ensure_ascii=False)
            except Exception:
                pass
        note = f"cast 补人：+{'、'.join([n for n in new_cast if n not in cast])}"
        sh["state"] = (str(sh.get("state") or "") + f"｜{note}")[:80]
        fixed.append((sh.get("idx"), note))
    return {"fixed": fixed, "warn": warn}


def apply(shots: list[dict], cap: int = 24) -> dict:
    off = fix_offcast_subjects(shots)
    orph = fix_orphan_action(shots)
    cm = fix_cast_mentions(shots)
    _dl, dlg_dropped = dedupe_dialogue(shots)
    shots = _dl
    dd = dedupe_shots(shots, cap=cap)
    shots = dd["shots"]
    fr = de_freeze(shots)
    sv = fix_self_vfx(shots)
    return {"offcast_fixed": off["fixed"], "offcast_warn": off["warn"],
            "orphan_action_fixed": orph,
            "cast_fixed": cm["fixed"], "cast_warn": cm["warn"],
            "dropped": dlg_dropped + dd["dropped"], "freeze_fixed": fr, "self_vfx_fixed": sv,
            "shots": shots}