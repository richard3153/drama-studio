"""#323 导演思维执法（Director Pass）：运镜弧线 / 手性 / 落地 / 转场 / 光影。

为什么要有这一层：拆镜是"逐镜独立生成"，模型每镜各写一套运镜与光位，
合起来看就是"18 段互不相干的素材"——推镜推到更宽的景别（推近人脸又弹回正常）、
手在这一镜是左手下一镜是右手、人在画面里原地踏步、人物特写直接切到道具特写
没有任何桥接、一镜一个光位。这些都是**剪辑层**的问题，单镜提示词再准也治不了，
必须在镜与镜之间做一次结构性执法。

规则来源（公开的分镜/剪辑通行做法，归档见 docs/director_rules_323.md）：
1. 推镜只能越推越紧，落幅不得比起幅更宽；已在特写则改为"原地微推"（不写落幅）。
2. 拉镜只能越拉越开，落幅不得比起幅更紧。
3. 固定镜没有落幅景别（写了会输出 "framed as 近景" 的空运镜）。
4. 相邻景别跨两级以上、或主体从人切到物 → 必须有转场语（match_cut / insert_cut）。
5. 插入镜（人 → 道具细节）由上一镜的视线或动作带出，镜头本身不再运动。
6. 站定的人物不许有位移动作；行走的人物必须"每一跨步真的走过地面"。
7. 同一时空的镜头共用一条光位基线；只有画面内的光源（灯芯/火/掌心）能做局部加重。
8. 运镜动机必须是画面内的由头，英文进提示词（中文动机在英文模板里是噪音）。
"""

from __future__ import annotations

import re

# 景别由远到近。特写之后不再有"更紧"的可选值（大特写只在极少镜头用，且不可由
# 推镜自动生成——自动生成会把人脸推到只剩一只眼睛）。
SIZE_ORDER = ["远景", "全景", "中景", "近景", "特写"]

# 中文动作句里藏着的运镜指令：拆镜模型常把"快摇/升起/俯瞰"写进 subject_action，
# 而 camera_move 仍是固定 → 视频里既有固定机位又有摇镜描述，两条指令互相打架。
# 【#323】只认"整句就是运镜"的分句：早期版本按正则全局搜，结果雪粒"落下"被判成
# 镜头下摇（P17 s1 定场镜变成 crane down，观众看到镜头莫名其妙往下沉）。
_CAMERA_CLAUSE_PATTERNS = [
    (re.compile(r"^(快摇|甩镜|摇镜|横摇|摇至|摇向)"), "横摇", ""),
    (re.compile(r"^(缓缓?推|推近|推进|推向|镜头推)"), "推", "in"),
    (re.compile(r"^(缓缓?拉远|拉远|拉开|后拉|镜头拉)"), "拉", "out"),
    (re.compile(r"^(缓缓?升起|缓缓?上升|升镜|升到高处)"), "升降", "up"),
    (re.compile(r"^(下降|俯冲|下摇|镜头下沉)"), "升降", "down"),
    (re.compile(r"^(俯瞰|俯拍)"), "升降", "up"),
]


def _camera_from_action(act: str):
    """动作句里有没有真正的运镜指令。只认分句开头，不认句子中间的动词。"""
    for clause in re.split(r"[，,。；;、]", act or ""):
        c = clause.strip()
        if not c:
            continue
        for pat, move, direction in _CAMERA_CLAUSE_PATTERNS:
            if pat.search(c):
                return move, direction
    return "", ""

_MOVE_EN_MOTIVE = {
    "推": "the subject's attention locks onto what it is looking at, and the camera leans in with it",
    "拉": "the beat lands and the camera opens the space back up around the subject",
    "跟": "the camera keeps pace with the walking figure, matching its speed",
    "横摇": "the camera follows the direction of the look across the space",
    "竖摇": "the camera follows the vertical line of the subject's gaze",
    "升降": "the camera rises with the reveal of the street below",
    "环绕": "the camera circles the subject as the beat turns",
    "手持": "handheld camera keeps close to the moving subject",
}

# 画面内光源：只有这些能作为本镜的局部光，其余一律回到基线。
_INFRAME_LIGHT = re.compile(r"灯芯|火苗|火焰|烛|灯焰|灯笼|掌心|窗|月|雪光|更鼓|炉")

_CJK = re.compile(r"[\u4e00-\u9fff]")

# 站定 / 位移 / 视线 三类动作词
_STAND = re.compile(r"站|立|停|伫|蹲|跪|坐|凝望|仰望|抬头|低头|看着|盯")
_WALK = re.compile(r"走|跑|奔|穿行|追|赶|迈步|跑动|行走|掠过")
_GAZE = re.compile(r"看|望|盯|凝视|视线|目光|注视")


def size_idx(size: str) -> int:
    s = (size or "").replace("大", "").strip()
    for i, name in enumerate(SIZE_ORDER):
        if name == s:
            return i
    # "中近景/中全景"这类合成词取靠后（更紧）的那个
    for i in range(len(SIZE_ORDER) - 1, -1, -1):
        if SIZE_ORDER[i] in s:
            return i
    return -1


def _tighter(size: str) -> str:
    i = size_idx(size)
    if i < 0:
        return ""
    return SIZE_ORDER[min(i + 1, len(SIZE_ORDER) - 1)]


def _wider(size: str) -> str:
    i = size_idx(size)
    if i <= 0:
        return SIZE_ORDER[0]
    return SIZE_ORDER[max(i - 1, 0)]


def _act(s: dict) -> str:
    return (s.get("subject_action") or s.get("action") or "").strip()


def _chars(s: dict) -> list:
    c = s.get("characters") or []
    if not isinstance(c, list):
        c = [c]
    # 拆镜偶发写出 characters=[""]（道具被挪走后留的空位），空串不算人
    return [x for x in c if str(x).strip()]


# ---------------------------------------------------------------- 1. 运镜弧线
# 中文动机 → 英文"由头"：拆镜给的理由是"揭出关键信息/收尾把人物留在环境里"这类
# 中文短语，翻译缓存里又常常串成别的项目的人名（现场出现过 Chen Mo）。
# 这里按"由头类型"归一，保证同一类运镜在任何一集里说同一句话。
_MOTIVE_BY_CAUSE = [
    (re.compile(r"开场|交代|建立|定场"), "the shot opens on the space and sets the geography before anything moves"),
    (re.compile(r"揭出|关键|细节|信息|注意|看清"), "the detail is the point of the shot, so the lens leans in until the eye has nowhere else to go"),
    (re.compile(r"收尾|收场|拉远|留下|环境|退"), "the beat lands and the camera opens the space back up, leaving the figures inside it"),
    (re.compile(r"跟随|跟着|跟上|追"), "the camera keeps pace with the moving figure instead of letting it walk through the frame"),
    (re.compile(r"压|紧|逼|情绪|心跳|呼吸"), "the pressure of the beat builds and the lens tightens with it"),
]

_CJK_ANY = re.compile(r"[\u4e00-\u9fff]")


def _motive_en(mot: str, move: str, idx: int) -> str:
    """中文动机归一成英文由头；已经是英文且不含中文就原样返回。"""
    mot = (mot or "").strip()
    if not mot:
        return ""
    for pat, en in _MOTIVE_BY_CAUSE:
        if pat.search(mot):
            # "开场先交代空间"出现在第 2 镜之后＝张冠李戴，一律换成该运镜的通用由头
            if pat.pattern.startswith("开场") and idx and int(idx) > 1:
                return _MOVE_EN_MOTIVE.get(move, en)
            return en
    if _CJK_ANY.search(mot):
        return _MOVE_EN_MOTIVE.get(move, "")
    return mot


def _fix_camera_arc(shots: list[dict], stats: dict) -> None:
    for s in shots:
        act = _act(s)
        mv = (s.get("camera_move") or "固定").strip()
        # 【#335】运镜终审权在 _enforce_motivated_camera：它已经把"没由头"的运镜降成固定。
        # 这里再按动作句把机位改回推/拉，等于同一镜被判两次、结论相反（旧行为）。
        # 正确的收口是让文字与机位一致：剥掉动作句里"整句就是运镜"的分句，保留人物动作。
        if mv == "固定" and act:
            move, _direction = _camera_from_action(act)
            if move:
                from .post_pipeline import _strip_camera_clauses
                s["subject_action"] = _strip_camera_clauses(act)
                stats["camera_clause_stripped"] = stats.get("camera_clause_stripped", 0) + 1
                act = s["subject_action"]
        if mv == "固定":
            if (s.get("framing_end") or "").strip():
                s["framing_end"] = ""
                stats["end_cleared"] += 1
            # 固定机位没有运镜，就不能留着"缓推/开场交代空间"这类运镜动机：
            # 前端会把它当运镜理由展示，重渲时也会被翻译层带进提示词（P17 s11/s16 现场）。
            if (s.get("camera_motivation") or "").strip():
                s["camera_motivation"] = ""
                stats["motive_cleared"] = stats.get("motive_cleared", 0) + 1
            continue

        fs = (s.get("framing_start") or s.get("shot_size") or "").strip()
        fe = (s.get("framing_end") or s.get("shot_size") or "").strip()
        s["framing_start"] = fs
        if mv == "推":
            if size_idx(fe) <= size_idx(fs):
                if size_idx(fs) >= size_idx("特写"):
                    # 已经是特写：再"推"只能是原地微推。写落幅就会输出
                    # "from close-up to medium close-up"——推近却落到更宽的景别，
                    # 观众看到的就是"推上去又弹回来"（P17 s13/s16 现场）。
                    s["framing_end"] = ""
                    stats["push_hold"] += 1
                else:
                    s["framing_end"] = _tighter(fs)
                    stats["arc_fixed"] += 1
        elif mv == "拉":
            if size_idx(fe) >= size_idx(fs):
                s["framing_end"] = _wider(fs)
                stats["arc_fixed"] += 1

        # 动机：中段镜头不许复用"开场"文案；中文动机按"由头类型"换成固定英文句。
        mot = (s.get("camera_motivation") or "").strip()
        idx = s.get("idx") or s.get("shot_no") or 0
        if isinstance(idx, str):
            idx = int(idx) if idx.isdigit() else 0
        en_mot = _motive_en(mot, mv, idx)
        if not en_mot and mv and mv != "固定":
            # 会动的镜头必须说清"为什么动"，否则模型按模板惯性乱走（s15/s18 曾无由头升降）
            en_mot = _MOVE_EN_MOTIVE.get(mv, "")
        # 【#429j2】只补空，不改写已有文本。
        # 旧行为把 LLM 写的中文由头换成 5 个桶里的固定英文句并**落库**。P48 ep1 实测：
        # 26 镜里只有 4 句不同的话，其中一句重复 6 次。后果三个：
        #   ① 分镜表里人看到的全是英文套话，看不出这一刀为什么动；
        #   ② 拆解 SHOT_SCHEMA 明确要求「**中文**」，库里存的却是英文，前后矛盾；
        #   ③ 运镜审计把这种重复判成"模型在套模板"，其实是程序自己写的噪音。
        # 渲染层 _camera_motion_seg 本来就会把中文动机换成英文由头（#323），
        # 所以保留原文不影响视频提示词，只是把"可读性"还给分镜表。
        if en_mot and not mot:
            s["camera_motivation"] = en_mot
            stats["motive_fixed"] = stats.get("motive_fixed", 0) + 1


# ---------------------------------------------------------------- 2. 落地（防原地踏步）
def _ground_clause(act: str, chars: list) -> str:
    if not chars:
        return ""
    walk = bool(_WALK.search(act))
    stand = bool(_STAND.search(act))
    if walk and not stand:
        return ("each stride covers real ground, the body travels across the frame from "
                "one mark to another, the ground slides beneath the feet, no treadmill stepping")
    if stand:
        return ("feet planted on the ground, weight settled on both feet, the body stays on "
                "its mark and does not drift, only the upper body and head move")
    return ""


def _attach_ground(shots: list[dict], stats: dict) -> None:
    for s in shots:
        act = _act(s)
        g = _ground_clause(act, _chars(s))
        if g:
            s["motion_ground"] = g
            stats["ground"] += 1
        # 动作里已经"停住/站定"，姿态却还留着 walking → 首帧必然画出半走半停，
        # 视频接着就原地蹭（P17 s1："one standing, one walking" + 人群穿行）。
        if _STAND.search(act) and not _WALK.search(act):
            post = s.get("posture") or {}
            if isinstance(post, dict):
                fixed = {k: ("stand" if str(v).strip().lower() in ("walk", "run", "行走", "走", "跑")
                             else v) for k, v in post.items()}
                if fixed != post:
                    s["posture"] = fixed
                    stats["posture_fix"] = stats.get("posture_fix", 0) + 1


# ---------------------------------------------------------------- 3. 转场
def _fill_transitions(shots: list[dict], stats: dict) -> None:
    for i, s in enumerate(shots):
        prev = shots[i - 1] if i else None
        if not prev:
            s["transition_in"] = ""
            continue
        cur_t = (s.get("transition_in") or "").strip()
        p_chars, c_chars = _chars(prev), _chars(s)
        # 同一时间段 = 同一时空的连续镜头。旧版拿 scene_name 比，同一个长街被拆成
        # 四个场名（长街/灯架下/灯芯特写/城楼前），于是场内连镜被塞了 object_pass /
        # whip_pan 这种"换场地"转场——用户看到的正是"镜头莫名甩一下"（P17 s5/s9/s13）。
        same_place = (s.get("tod") or "夜") == (prev.get("tod") or "夜")
        jump = abs(size_idx(s.get("shot_size") or "") - size_idx(prev.get("shot_size") or ""))

        # ① 人 → 物件细节：必须走插入镜。这一条不看拆镜写了什么，因为 LLM 在这里
        #    默认写 hard_cut（"从人直接切到手"就是它写出来的）。
        if p_chars and not c_chars and size_idx(s.get("shot_size") or "") >= size_idx("特写"):
            if cur_t != "insert_cut":
                s["transition_in"] = "insert_cut"
                s["_insert_of_prev"] = True
                stats["trans_insert"] += 1
            continue

        if same_place:
            # ② 场内连镜不许用"换场地"转场（遮挡/甩镜/光闪过场）
            if cur_t in ("object_pass", "whip_pan", "light_flash"):
                s["transition_in"] = "match_cut" if jump >= 2 else "hard_cut"
                stats["trans_match"] += 1
            # ③ 景别跨两级以上必须给匹配剪辑（否则观众看到的是位置乱跳）
            elif jump >= 2 and cur_t in ("", "hard_cut"):
                s["transition_in"] = "match_cut"
                stats["trans_match"] += 1
            elif not cur_t:
                s["transition_in"] = "hard_cut"
                stats["trans_filled"] += 1
        elif not cur_t:
            s["transition_in"] = ("light_flash" if (s.get("tod") or "") != (prev.get("tod") or "")
                                  else "object_pass")
            stats["trans_filled"] += 1


def _insert_guidance(shots: list[dict]) -> None:
    """插入镜的运镜：镜头已经在细节上，不再推拉（推 = 观众看到画面在爬）。"""
    for s in shots:
        if s.get("transition_in") == "insert_cut":
            if (s.get("camera_move") or "") in ("推", "拉", "跟"):
                s["camera_move"] = "固定"
                s["camera_dir"] = ""
                s["framing_start"] = s.get("shot_size") or s.get("framing_start") or ""
                s["framing_end"] = ""
                s["camera_motivation"] = ""


# ---------------------------------------------------------------- 4. 光影基线
def _light_dir_key(text: str) -> str:
    t = text or ""
    if re.search(r"逆光|背光|轮廓光", t):
        return "back"
    if re.search(r"顶光|上方", t):
        return "top"
    if re.search(r"侧光|侧逆|左前|右前|左上方|右上方", t):
        return "side"
    if re.search(r"正面光|平光", t):
        return "front"
    return ""


def _unify_light(shots: list[dict], stats: dict) -> None:
    """同一时空一条基线：取本段最宽镜头的光位当基线，其余镜头服从。

    拆镜给每镜写的"掌心暖白主光"这类局部光，只有画面里真的有那盏灯/那团火
    才留作加重，否则它就是上一镜的残留（P17 s10-s12 整条街都在"掌心暖白"）。
    """
    if not shots:
        return
    # 按 (场次时间段) 分组：同 tod 视为同一段连续时间
    groups: dict = {}
    for s in shots:
        groups.setdefault((s.get("tod") or "夜"), []).append(s)
    for _key, group in groups.items():
        base = ""
        widest = min(group, key=lambda x: size_idx(x.get("shot_size") or "中景") if size_idx(x.get("shot_size") or "") >= 0 else 9)
        cand = (widest.get("light") or widest.get("light_baseline") or "").strip()
        for s in group:
            if (s.get("light_baseline") or "").strip():
                base = s["light_baseline"].strip()
                break
        base = base or cand
        if not base:
            continue
        base_key = _light_dir_key(base)
        for s in group:
            cur = (s.get("light") or "").strip()
            act = _act(s)
            # 画面内光源只能"加重"，不能替代基线；而且必须三样都对得上：
            # ① 本镜是近景/特写（光斑才看得见）② 光描述里的光源词在本镜动作里真出现
            # ③ 本镜不是全景（全景里写"掌心暖白主光"=上一镜的残留，P17 s12 现场）。
            accent_ok = (bool(_INFRAME_LIGHT.search(cur))
                         and size_idx(s.get("shot_size") or "") >= size_idx("近景")
                         and any(w in act for w in _INFRAME_LIGHT.findall(cur)))
            if not cur:
                s["light"] = base
                stats["light_inherited"] += 1
            elif accent_ok and base not in cur:
                s["light"] = f"{base}，{cur}"
                stats["light_accent"] += 1
            elif cur != base:
                s["light"] = base
                stats["light_reset"] += 1
            s["light_baseline"] = base


# ---------------------------------------------------------------- 5. 空景词清理
_EMPTY_PHRASE = re.compile(
    r"unoccupied interior space|empty set|environment concept art|wide establishing shot")


def strip_empty_set(text: str) -> str:
    """含人物的镜头不许带"空场/无人"词：这类词与人物互相抵消，
    实测是本项目"人物锁不住"的一个稳定来源。"""
    t = _EMPTY_PHRASE.sub("", text or "")
    return ", ".join(x.strip() for x in t.split(",") if x.strip())


# ---------------------------------------------------------------- 5b. 景别 ↔ 取景词对齐
# 【#325 P18 现场】5 个 3-4s 的**空镜特写/近景**（青铜灯、骨头、滴血、灯芯）提示词里
# 同时写着 "wide establishing view, spatial layout fully readable"——来源是
# `style_lock_for("scene", preset)`：场景资产锁的尾巴按"环境摄影"写死了一句
# "environmental photography, wide establishing view, natural location lighting"。
# 于是同一句提示词既要求贴近拍细节、又要求交代整个空间，模型只能折中：
# 出来的是"远远一张脸/远远一盏灯"，细节全糊。
# 规则：中景及更紧的镜头不许出现宽景词；全景/远景不动（定场镜正需要它们）。
_WIDE_ONLY = re.compile(
    r"\b(?:wide establishing (?:view|shot)|establishing wide shot|"
    r"wide establishing composition|spatial layout fully readable|"
    r"full spatial layout readable)\b", re.I)

# 单人特写的"占满画幅"锚（#306 为保证特写不被画成中景而加）。两人同框时它不成立。
_SOLO_CLOSE = re.compile(
    r"(?:the subject fills the frame edge to edge, no empty room around it|"
    r"face fills the frame|chest and face fill most of the frame)", re.I)

#: 【#411】单人近景级的硬收口。只写 "medium close-up" 不够——同一句提示词里还有
#: 「整头双肩入画 / 头顶留白」，模型会折中成"中景偏全身"（P45 s2 连出三版）。
_TIGHT_CUT = "the frame cuts at the chest, no waist and no legs inside the frame"


def fit_framing(text: str, size: str, n_cast: int = 1) -> str:
    """按景别摘掉与取景矛盾的取景词（双向收口）。

    `n_cast`（#325 P18 现场）：两人以上还写特写的「画幅占满 / 四周不留空」，
    等于让模型把两个人塞进一个人大小的框——P18 S1「师徒特写」实测出来的提示词是
    `close-up two-shot, the subject fills the frame edge to edge`，两句直接打架。
    双人特写要的是「两张脸同框」而不是「一个人占满画幅」，这里换成可执行的写法。

    【#409 P45 ep1 现场】反向也成立：全景/远景里如果写着"面部清楚可读 / 眼中有眼神光"，
    模型会**为了凑这两条把景别拉近**。s20 的卡是「全景 establish，人不足画高 1/3」，
    提示词里同时有 `the figure is small and takes up less than one third of the frame
    height` 和 `clear readable facial features … catchlight in eyes`，出图被 QC 判成近景；
    s21 同因被画成中景、人占画高 50%（上限 42%）。宽景里这两条必须换成"远看"的写法。
    """
    t = text or ""
    if not t:
        return t
    if n_cast >= 2:
        t = _SOLO_CLOSE.sub("heads and shoulders of both figures share the frame, "
                            "both faces readable", t)
    idx = size_idx(size)
    if idx < 0:
        return t
    # 全景/远景：摘"面部特写级"要求，换成靠形体演
    if idx <= size_idx("全景"):
        if n_cast >= 1 and _FACE_TIGHT.search(t):
            # 三条各命中一次 → 逐个换成空会留下三份同一句，所以先全摘再补一句
            t = _FACE_TIGHT.sub("", t)
            t = ", ".join(x.strip() for x in t.split(",") if x.strip())
            t = f"{t}, {_FACE_FAR}" if t else _FACE_FAR
        # 【#409】双人站位段里的"两个人占满画幅"在中/全景里也是反向锚
        if n_cast >= 2 and _TWO_FILL.search(t):
            t = _TWO_FILL.sub("the two figures read at true size inside a wide frame", t)
        # 【#409】有人 + 抬手类动作 → 手部尺度句（宽景里最容易出巨手）
        if n_cast >= 1 and _HAND_RAISE.search(t) and _HAND_FAR not in t:
            t = f"{t}, {_HAND_FAR}"
        return t
    # idx>=2 即中景/近景/特写
    out = _WIDE_ONLY.sub("", t)
    out = ", ".join(x.strip() for x in out.split(",") if x.strip())
    # 【#411 二修】单人近景仍被画成"中景偏全身"（P45 s2 连出三版都是同一形态）。
    # 卡里只写 `medium close-up`，但同一条提示词还带着「整头双肩入画 + 头顶留白」
    # 和全身姿势，模型只能折中拉远。这里给单人近景补一句硬收口：画幅切在胸口，
    # 腰和腿都不在画面里。多人镜的收口由 `_multi_layout_hint` 按景别给。
    if n_cast == 1 and 0 <= idx <= size_idx("近景") and _TIGHT_CUT not in out:
        out = f"{out}, {_TIGHT_CUT}" if out else _TIGHT_CUT
    return out


# 【#409】双人站位模板自带的"占满画幅"（原本是给近景写的），落在全景里等于把人放大。
_TWO_FILL = re.compile(
    r"(?:the two figures fill the frame|both figures fill the frame|"
    r"the two figures share the frame)", re.I)
# 抬手类动作（宽景巨手的触发条件）
_HAND_RAISE = re.compile(
    r"(?:one hand raised|hand raised|raises? (?:his |her |a )?hand|arm raised|"
    r"hand lifted|reaching out with one hand)", re.I)


# 【#409】宽景（全景/远景）里不许出现的"面部特写级"要求：它们会把镜头往近景拉。
_FACE_TIGHT = re.compile(
    r"(?:clear readable facial features|catchlight in eyes|"
    r"plain honest expression|expressive facial performance)", re.I)
_FACE_FAR = ("the face stays small in the frame at this distance, "
             "performance carried by body posture and silhouette")
# 【#409】全景里"一只手抬起"这类动作，模型会把那只手画成巨手（P45 ep1 s20 重出后
# 唯一剩下的判词就是"左手比正常手大两倍"）。远景尺度下补一句手部按真实尺寸。
_HAND_FAR = "hands read at true scale against the body at this distance, no oversized hand"


# 【#409】举械/挥砍镜：中近景里如果只写"头肩必入画"，模型会把镜头贴到上半身，
# 举过头顶的兵器直接被裁出画外（P45 ep1 s4「举起断剑过头顶」→ QC 判"缺断剑"，
# s12/s16 同因）。这类镜要把"头肩入画"升级成"上半身 + 兵器都入画"。
_LIFT_CN = re.compile(r"举|挥|抡|劈|扬刀|横刀|抬起.{0,3}(剑|刀|枪|棍)|亮出")
_WEAPON_EN = re.compile(r"\b(sword|blade|saber|spear|staff|halberd|dagger|hilt)\b", re.I)
_HEAD_SHOULDER = re.compile(
    r"the whole head and both shoulders stay inside the frame", re.I)
_LIFT_TAIL = ("tall vertical framing, the raised weapon stays entirely inside the frame, "
              "the blade and its tip are never cropped at the top or side edges, "
              "clear air above the raised arm")


# 【#409】道具特写（特写 + 揭示/插入镜 + 有道具）里，角色整段外观会把镜头拽成"人像中景"。
# P45 ep1 s13 的卡是「特写 insert：剑尖触水柱」，提示词前半是
# `close-up, the subject fills the frame edge to edge` + `tight insert, object detail legible`，
# 后半却整段塞着水鬼的外观（`non-human, ageless, sea spirit, amorphous … Flowing tendrils`），
# 出图被 QC 判成"特写→中景"。物件镜要撤人（P 系列反复验证过的口径），这里只加"人只在边缘"的正向约束。
_OBJECT_TASKS = ("insert", "reveal", "detail")
_OBJECT_TAIL = ("the object and the action on it are the only sharp subject, "
                "any body part entering the frame stays at the edge and out of focus, "
                "no full figure inside the frame")


def object_focus_guard(text: str, size: str, task: str = "", n_props: int = 0) -> str:
    """道具特写镜的"人在画外"约束（幂等）。"""
    t = text or ""
    if not t or n_props <= 0:
        return t
    if str(task or "").strip().lower() not in _OBJECT_TASKS:
        return t
    if size_idx(size) != size_idx("特写"):
        return t
    if "the only sharp subject" in t:
        return t
    return f"{t}, {_OBJECT_TAIL}"


def lift_guard(text: str, size: str, action: str = "") -> str:
    """举械镜的取景守卫（幂等）。只在 prompt 里真有兵器、且镜位是中景/近景时生效。"""
    t = text or ""
    if not t or not _LIFT_CN.search(action or ""):
        return t
    if not _WEAPON_EN.search(t):
        return t
    i = size_idx(size)
    if i not in (size_idx("中景"), size_idx("近景")):
        return t
    if "the raised weapon stays entirely inside the frame" in t:
        return t
    t = _HEAD_SHOULDER.sub(
        "the whole upper body and the raised weapon stay inside the frame", t)
    return f"{t}, {_LIFT_TAIL}"


# 人物专用词：空镜/道具特写里出现这些，等于让模型往空景里塞一张脸。
# P17 s11（灯芯特写）实测视频提示词里带着 "jaw clenched, brow furrowed,
# raw emotion breaking through / face fills the frame / eyes locked on the trigger
# object"——一整串人脸词，而这一镜一个人都没有。
_HUMAN_TOKENS = (
    "body caught mid-motion", "eyes locked on the trigger object", "jaw clenched",
    "brow furrowed", "raw emotion breaking through", "expressive facial performance",
    "natural body movement", "camera movement motivated by subject action",
    "face fills the frame", "subtle micro-expression visible",
    "chest and face fill most of the frame", "facial expression prominent",
    "body language readable", "mouth shapes", "mid-action body mechanics readable",
    "follow-through visible", "shoulders and head taking the strain",
    "full body visible with breathing room", "full body from head to feet",
)


def strip_human_tokens(text: str) -> str:
    """空镜/道具镜去人物词（视频层用）。"""
    t = text or ""
    out = []
    for seg in t.split(","):
        s = seg.strip()
        if not s:
            continue
        low = s.lower()
        if any(tok in low for tok in _HUMAN_TOKENS):
            continue
        out.append(s)
    return ", ".join(out)


# 物件景别：SHOT_SIZE_EN 里的特写/近景写的是人脸（face fills the frame），
# 空镜用它就会把道具镜写成"一张脸"。物件镜用这套。
OBJECT_SIZE_EN = {
    "远景": "extreme wide shot, the location dominates the frame",
    "全景": "wide shot of the empty location, spatial layout readable",
    "中景": "medium shot of the object within its setting",
    "近景": "detail shot, the object occupies most of the frame",
    "特写": "tight detail shot, the object fills the frame, material and edges sharp",
    "大特写": "extreme macro detail, surface texture and wear visible",
}


def en_size_obj(size: str) -> str:
    s = (size or "").strip()
    return OBJECT_SIZE_EN.get(s, "")


# ---------------------------------------------------------------- 入口
def apply(shots: list[dict]) -> dict:
    """对整集镜头做一次结构性执法（就地修改）。

    调用点：拆解组装与 rebuild-prompts 两条链路，都要在**提示词渲染之前**跑，
    且要在 _enforce_light 之后（基线统一优先于单镜自己的光位）。
    """
    stats = {"camera_from_action": 0, "camera_clause_stripped": 0, "end_cleared": 0,
             "push_hold": 0, "arc_fixed": 0,
             "motive_fixed": 0, "ground": 0, "trans_insert": 0, "trans_match": 0,
             "trans_filled": 0, "light_inherited": 0, "light_reset": 0, "light_accent": 0,
             "empty_stripped": 0}
    _fix_camera_arc(shots, stats)
    _fill_transitions(shots, stats)
    _insert_guidance(shots)
    _unify_light(shots, stats)
    _attach_ground(shots, stats)
    for s in shots:
        if not _chars(s):
            continue
        for key in ("image_prompt", "video_prompt", "key_frame_prompt", "end_frame_prompt"):
            v = s.get(key)
            if isinstance(v, str) and _EMPTY_PHRASE.search(v):
                s[key] = strip_empty_set(v)
                stats["empty_stripped"] += 1
    return stats