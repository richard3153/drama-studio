"""#335 后处理仲裁层：每个字段只有一个最终写入者。

**为什么需要这一层**：从 #199 到 #334 八层 skill 是一条条叠上来的，每层都会改
`camera_move` / `framing_*` / `light` / `prompt`，但没有任何一处声明"谁说了算"，
于是后执行的会推翻先执行的，日志里的计数变成虚的。实测到的三处：

1. **运镜被下游改回去**：`_enforce_motivated_camera`（先）把没由头的运镜降成固定，
   `director_pass._fix_camera_arc`（后）又从动作句里反推出"推近"，把机位改回推——
   同一镜被判两次，结论相反，观众最后还是看到无由头的运动。
2. **景别两套账**：出图读 `framing_start or shot_size`，统计（#333 QA）读 `shot_size`。
   director_pass 会写 framing_start 却不回写 shot_size，于是报告统计的是旧景别。
3. **"画面有没有人"三套判据**：`#334` 手部约束看 `characters` 非空，空镜清洗
   （`_empty_prompt_clean`）和视频层去人物词（`strip_human_tokens`）也各看各的，
   LLM 写了"画面只有一个人"却给了两个 characters 时，三条规则同时命中、方向相反。

**本层不做新创作**，只做三件收口的事，并且每次都把"改了几镜"报出来（可审计）。
"""
from __future__ import annotations

import re

# 字段所有权：写在这里是给后来的人看，也是给"想再加一层 skill"的人看——
# 要改这些字段，先确认自己是不是表里写的那个所有者。
OWNERS = {
    "camera_move": "motivate（终审：无由头即降固定）；director 只许补 framing_end，不许改回运动",
    "camera_motivation": "motivate（固定镜一律清空）",
    "framing_start": "align_framing（由 shot_size 派生，单一权威）",
    "framing_end": "director（运镜落幅；固定镜必须为空）",
    "shot_size": "llm 层2 声明 + align_framing 回写（统计与出图都读它）",
    "light": "enforce_light（本场基线统一）",
    "character_path": "llm 层2（不参与运镜决策的终审，只作为由头证据）",
    "image_prompt": "assemble_shot_prompts（唯一组装入口）+ prompt_optimizer.enforce（只补解剖约束）",
    "characters": "llm 层2 + demote_props_from_cast（道具误入时归位）",
}

# 动作句里"整句就是运镜"的分句（与 director_pass 同一套规则，收口时用于剥离）
_CAMERA_CLAUSE = [
    re.compile(r"^(快摇|甩镜|摇镜|横摇|摇至|摇向)"),
    re.compile(r"^(缓缓?推|推近|推进|推向|镜头推)"),
    re.compile(r"^(缓缓?拉远|拉远|拉开|后拉|镜头拉)"),
    re.compile(r"^(缓缓?升起|缓缓?上升|升镜|升到高处)"),
    re.compile(r"^(下降|俯冲|下摇|镜头下沉)"),
    re.compile(r"^(俯瞰|俯拍)"),
]
_MOVING = ("推", "拉", "跟", "横摇", "竖摇", "升降", "环绕", "手持")

# 景别由远到近（与 director_pass.SIZE_ORDER 同一套，重复声明是为了不引循环依赖）
_SIZE_ORDER = ["远景", "全景", "中景", "近景", "特写"]


def _size_idx(v) -> int:
    v = str(v or "").strip()
    return _SIZE_ORDER.index(v) if v in _SIZE_ORDER else -1


def open_first_size(shots: list[dict]) -> int:
    """开场镜不许用本场最紧的一级（#337）。

    实测同一套视觉宪法下，两次切镜一次给 `远→全→中→近`（合规）、一次给
    `特写→全→中→近`（开场跳级）——提示词里的"景别递进"是软约束，采样随机性就能顶翻。

    这里只治"开场就顶到本场最紧"这一种，判据刻意保守：
    - 本场镜数 ≥3（2 镜的场次没有可比较的铺陈空间）；
    - 开场镜 == 本场最紧一级；
    - 本场确实存在比它宽 ≥2 级的镜（说明这场有铺陈，开场镜头不是"全程特写"的特殊戏）。
    三条全中才放开一级，并写进 qc_note（改了什么要留痕，不能悄悄改）。
    """
    by_scene: dict = {}
    for s in shots:
        by_scene.setdefault(str(s.get("scene_no") or ""), []).append(s)
    opened = 0
    for group in by_scene.values():
        if len(group) < 3:
            continue
        group = sorted(group, key=lambda x: x.get("idx") or 0)
        first = group[0]
        fi = _size_idx(first.get("shot_size"))
        if fi <= 0:
            continue
        tightest = max((_size_idx(x.get("shot_size")) for x in group), default=-1)
        if fi != tightest:
            continue
        if not any(_size_idx(x.get("shot_size")) <= fi - 2 for x in group):
            continue
        first["shot_size"] = _SIZE_ORDER[fi - 1]
        first["framing_end"] = ""      # 开场镜放开后不保留原落幅
        _note = str(first.get("qc_note") or "").strip()
        _tag = f"景别:开场放开({_SIZE_ORDER[fi]}→{_SIZE_ORDER[fi - 1]})"
        if _tag not in _note:
            first["qc_note"] = (_note + " | " + _tag).strip(" |")
        opened += 1
    return opened


_BODY_WORDS = ("手", "指", "掌", "腕", "脸", "面", "眼", "眉", "唇", "嘴", "颈", "肩",
               "背", "腰", "膝", "脚", "发", "身体", "身影", "人")


def visual_has_people(shot: dict) -> bool:
    """统一判据：这一镜画面里到底有没有人。

    不只看 `characters` 非空——LLM 常把"画面只有一个人"的镜写成 2 个 characters，
    也常把道具名塞进 characters。判据：名单非空 **且** 满足任一条
    - 动作句里出现了名单上的某个人名；
    - 动作句里有身体部位/人像词（"手掌摊开""面孔扭曲"——这类镜不写名字但确实有人）；
    - 景别是近景/特写（贴着人拍，默认画面里有身体，手部特写正是畸形手高发区）。

    动作句为空时退回只看名单（不能因为没写动作就判空镜）。
    """
    names = [str(x).strip() for x in (shot.get("characters") or []) if str(x).strip()]
    if not names:
        return False
    act = str(shot.get("subject_action") or shot.get("action") or "")
    if not act.strip():
        return True
    if any(n in act for n in names):
        return True
    if any(w in act for w in _BODY_WORDS):
        return True
    return str(shot.get("shot_size") or "").strip() in ("近景", "特写")


def _strip_camera_clauses(act: str) -> str:
    """删掉动作句里"整句就是运镜"的分句，保留人物动作。

    固定机位 + 动作句写着"镜头推近"，等于给模型两条相反指令（画面推、机位不动）。
    既然终审权判了固定，就该让文字也一致，而不是反过来改机位。
    """
    parts = re.split(r"([，,。；;、])", act or "")
    out, dropped = [], 0
    for i, seg in enumerate(parts):
        if i % 2 == 1:          # 分隔符原样保留
            out.append(seg)
            continue
        c = seg.strip()
        if c and any(p.search(c) for p in _CAMERA_CLAUSE):
            dropped += 1
            out.append("")
        else:
            out.append(seg)
    if not dropped:
        return act
    cleaned = "".join(out)
    cleaned = re.sub(r"[，,；;]{2,}", "，", cleaned).strip(" ，,；;、")
    return cleaned or act


# 自由文本运镜 → 枚举：判"这句描述说的是哪种运动"，用于和 camera_move 对账。
# 顺序有讲究：先判"摇/跟/升降/环绕"这类强特征，再判推拉（"推近"里没有摇字）。
_TEXT_MOVE_HINTS = [
    ("环绕", ("环绕", "绕拍", "转圈")),
    ("手持", ("手持", "肩扛")),
    ("升降", ("升", "降", "俯冲", "吊臂", "摇臂")),
    ("跟", ("跟", "随人", "追着")),
    ("横摇", ("横摇", "摇镜", "摇向", "摇至", "甩镜", "甩")),
    ("竖摇", ("竖摇", "上摇", "下摇", "俯仰")),
    ("移", ("移动", "平移", "滑轨", "横移", "推轨")),
    ("推", ("推",)),
    ("拉", ("拉",)),
]

_MOVE_TEXT = {"固定": "固定", "推": "缓推", "拉": "缓拉", "跟": "跟拍",
              "横摇": "横摇", "竖摇": "竖摇", "移": "移镜",
              "升降": "升降", "环绕": "环绕", "手持": "手持"}


def implied_move(text: str) -> str:
    """从自由文本运镜里认出枚举值；认不出返回空串。"""
    t = str(text or "").strip()
    if not t:
        return ""
    if t in ("固定", "定镜", "静止"):
        return "固定"
    for mv, kws in _TEXT_MOVE_HINTS:
        if any(k in t for k in kws):
            return mv
    return ""


# ===================== #425 动作↔景别契约 + 尺度阶梯 =====================
# 现场（P47 ep1，用户反馈"每一镜都像脱节独立存在"）：抽样 8 镜里 6 个中景，
# 动作写的是「胸部起伏 / 瞳孔收缩 / 嘴唇微张 / 咬牙」——全是亚秒级微表情。
# 中景里拍微表情，i2v 画不出来，模型只能让人物"站定摆姿势"，于是每一镜都成了
# 定妆照定格；再接起来就是幻灯片。反过来，位移动作写成特写也一样废（身体不在画内）。
#
# 所以这里立一条**双向契约**（确定性、可单测，不靠 LLM 自觉）：
#   位移/全身动作 → 景别必须 ≥ 中景（否则看不到身体怎么动）；
#   纯面部/呼吸级微表情 → 景别必须 ≤ 近景（否则看不到表情）。
# 叠一层尺度阶梯：同场景相邻两镜不许同景别，按动作类型定向拉一档
# （面部镜往近拉、肢体镜往远拉），一次只动一档，改动全部写进 qc_note。

# 位移 / 大肢体：这些动作只有在中景及更松的景别里才成立
_BODY_MOVE_KW = (
    "走", "跑", "奔", "冲进", "冲出", "退后", "退出", "转身", "回身", "侧身", "离开",
    "走进", "走出", "踏入", "迈进", "跨步", "跨过", "越过", "跳", "跃", "纵身",
    "跪", "跪地", "站起", "起身", "坐下", "落座", "扑", "跌", "倒地", "爬", "攀", "登",
    "追", "逃", "飞", "掠过", "窜", "逼近", "退开", "俯身", "弯腰", "躬身", "低头", "抬头",
    "伸手", "抬手", "举手", "挥手", "摆手", "挥剑", "挥袖", "拂袖", "拔剑", "出剑", "收剑",
    "劈", "斩", "刺", "推门", "推开", "拉开", "掀开", "揭开", "扛", "背起", "抱起",
    "搀", "扶住", "拖", "拽", "扯", "扔", "掷", "抛", "接住", "递", "按在", "按向",
    "踹", "踢", "抱拳", "拱手", "作揖", "打坐", "盘坐", "翻身", "翻滚", "拍", "击", "掌掴",
    "抽出", "取出", "放下", "举起", "挂上", "塞进", "插进", "拔出", "收好",
)
# 只有局部部位在动（手/指/掌……）：既不算位移，也不该被强行收成特写
_PART_KW = ("手指", "指尖", "指节", "掌心", "手掌", "手腕", "拳", "拇指", "食指", "手背")
# 纯面部 / 呼吸级：这些动作必须贴着拍，中景里等于没有
_FACE_ONLY_KW = (
    "瞳孔", "眼神", "目光", "眼睛", "眼眶", "眼皮", "睫毛", "嘴唇", "嘴角", "唇角",
    "眉头", "眉心", "眉梢", "表情", "脸色", "神情", "面色", "呼吸", "胸部起伏",
    "胸口起伏", "胸膛起伏", "颤抖", "发抖", "冷汗", "屏息", "喘息", "咬牙", "牙关",
    "咬紧", "僵住", "愣住", "沉默", "哽咽", "吞了口", "喉咙", "喉结",
    "注视", "凝视", "盯着", "望去", "垂眼", "闭眼",
)

_SIZE_LADDER = ["远景", "全景", "中景", "近景", "特写"]      # 由远到近，只排这五级


def action_kind(shot: dict) -> str:
    """这一镜的动作是"能看见身体"的还是"只有脸能动"的。

    返回 `body`（位移/大肢体，需要中景及更松）、`part`（只有局部部位，不受契约约束）、
    `face`（面部/呼吸级，必须近景或特写）、``（无动作可判，不动）。
    """
    act = str(shot.get("subject_action") or shot.get("action") or "")
    if not act.strip():
        return ""
    # 位移/大肢体优先：一句里同时有"瞳孔收缩"和"转身离开"，动作是后者
    if any(k in act for k in _BODY_MOVE_KW):
        return "body"
    if any(k in act for k in _PART_KW) and not any(k in act for k in _FACE_ONLY_KW):
        return "part"
    if any(k in act for k in _FACE_ONLY_KW):
        return "face"
    return ""


def _shift_size(size: str, step: int) -> str:
    """在五级阶梯上移 step 级（+1 更近，-1 更松）；不在阶梯上的景别原样返回。"""
    if size not in _SIZE_LADDER:
        return size
    i = _SIZE_LADDER.index(size) + step
    return _SIZE_LADDER[max(0, min(len(_SIZE_LADDER) - 1, i))]


def _tag_size(shot: dict, new: str, why: str) -> None:
    old = str(shot.get("shot_size") or "").strip()
    if not new or new == old:
        return
    shot["shot_size"] = new
    note = str(shot.get("qc_note") or "").strip()
    tag = f"景别:{why}({old}→{new})"
    if tag not in note:
        shot["qc_note"] = (note + " | " + tag).strip(" |")


def enforce_scale_contract(shots: list[dict]) -> dict:
    """动作↔景别契约 + 同场景尺度阶梯，就地改 shot_size。

    只在"确实对不上"时动手：
    - 面部级动作（瞳孔/嘴唇/咬牙/呼吸…）给了中景及更松 → 收到 **近景**（一步到位，
      慢吞吞一档一档挪只会让这一集依旧废掉）；
    - 位移/大肢体动作（走/转身/跪下/拔剑…）给了特写 → 放到 **中景**（身体必须进画）。
    卡片镜、插入镜、换场镜、场景定场镜不参与（它们的景别是设定，不是表演）。
    总改动量设上限（≤ 半集），防止某类动作扎堆时把整集重排掉。
    """
    by_scene: dict = {}
    for s in shots:
        by_scene.setdefault(str(s.get("scene_no") or s.get("scene_name") or ""), []).append(s)

    budget = max(int(len(shots) * 0.5), 2)
    fixed_face = fixed_body = ladder = 0
    for group in by_scene.values():
        group = sorted(group, key=lambda x: x.get("idx") or 0)
        # ① 契约：动作类型与景别对不上
        for i, s in enumerate(group):
            if fixed_face + fixed_body >= budget:
                break
            if str(s.get("card_kind") or "").strip():
                continue
            task = str(s.get("task") or "").strip().lower()
            if task in ("insert", "transition"):
                continue
            size = str(s.get("shot_size") or "").strip()
            if size not in _SIZE_LADDER:
                continue
            # 定场镜的景别是"空间交代"，不是表演：只有它真的用着全景/远景时才豁免。
            # P47 s5（全景·崖上颤抖）豁免保留；s15 标着 establish 却是「中景+嘴唇张开说话」，
            # 那根本不是定场，是标错了任务——照查，别让标签挡下真缺陷。
            if task == "establish" and _SIZE_LADDER.index(size) <= _SIZE_LADDER.index("全景"):
                continue
            kind = action_kind(s)
            if kind == "face" and bool(visual_has_people(s)) and \
                    _SIZE_LADDER.index(size) < _SIZE_LADDER.index("近景"):
                _tag_size(s, "近景", "面部动作贴身")
                fixed_face += 1
            elif kind == "body" and _SIZE_LADDER.index(size) > _SIZE_LADDER.index("中景"):
                _tag_size(s, "中景", "位移动作放远")
                fixed_body += 1
        # ② 阶梯：同场景相邻两镜同景别 → 按动作类型定向拉一档。
        # 用"上一镜的最终景别"作游标：三连中景不会把第 2、3 镜一起拉成同一档。
        prev = ""
        for b in group:
            if str(b.get("card_kind") or "").strip():
                prev = ""
                continue
            sb = str(b.get("shot_size") or "")
            if sb not in _SIZE_LADDER:
                prev = ""
                continue
            if sb != prev:
                prev = sb
                continue
            kind = action_kind(b)
            step = +1 if kind in ("face", "part") else (-1 if kind == "body" else 0)
            new = _shift_size(sb, step) if step else sb
            if step and new != sb and ladder < budget:
                _tag_size(b, new, "同场景同景别")
                ladder += 1
                prev = new
            else:
                prev = sb
    return {"size_action_fixed": fixed_face + fixed_body,
            "size_face_fixed": fixed_face, "size_body_fixed": fixed_body,
            "size_ladder": ladder}


def finalize(shots: list[dict]) -> dict:
    """运镜终审 + 景别单一权威 + 开场景别闸。在所有"改字段"的层之后、组装提示词之前调用一次。"""
    # 先做开场镜放开：它改的是 shot_size，必须在下方"framing_start 由 shot_size 派生"之前跑，
    # 否则派生出来的还是旧景别。
    opened = open_first_size(shots)
    # 【#425】动作↔景别契约 + 尺度阶梯：必须在 ③ 派生 framing_start、⑤ 同步槽位之前，
    # 否则提示词与落库读到的还是旧景别，执法等于没发生。
    scale = enforce_scale_contract(shots)
    cam_stripped, frame_fixed, end_cleared = 0, 0, 0
    slot_synced, cam_text_synced = 0, 0
    for s in shots:
        mv = str(s.get("camera_move") or "固定").strip()
        act = str(s.get("subject_action") or s.get("action") or "")
        if mv == "固定":
            # ① 固定机位不许在动作句里藏运镜
            if act:
                new_act = _strip_camera_clauses(act)
                if new_act != act:
                    s["subject_action"] = new_act
                    cam_stripped += 1
            # ② 固定镜没有落幅
            if str(s.get("framing_end") or "").strip():
                s["framing_end"] = ""
                end_cleared += 1
        # ③ 景别单一权威：framing_start 由 shot_size 派生
        size = str(s.get("shot_size") or "").strip()
        fs = str(s.get("framing_start") or "").strip()
        if size and fs != size:
            s["framing_start"] = size
            frame_fixed += 1
        elif size and not fs:
            s["framing_start"] = size
            frame_fixed += 1
        # ④ 运镜两套账：`camera`（自由文本，前端展示）与 `camera_move`（枚举，出片依据）
        #    P27 实测 25 镜里 20 镜口径相反（camera=推 / camera_move=固定）：
        #    程序把无由头运镜降成固定、把固定镜补成推，都只改枚举不回写文本，
        #    于是分镜卡上写着"推"，实际渲染是固定。这里以枚举为准回写文本。
        cam_txt = str(s.get("camera") or "").strip()
        if mv and implied_move(cam_txt) != mv:
            s["camera"] = _MOVE_TEXT.get(mv, mv)
            cam_text_synced += 1
        # ⑤ 槽位快照回写：`image_slots` 是拆解早期拍下的快照，上面 ③ 改景别、
        #    清落幅之后它还留着旧值（P27 s1/s10 槽位写特写、正文写近景），
        #    而提示词与落库读的都是槽位——不同步就等于执法结果没生效。
        slots = s.get("image_slots")
        if isinstance(slots, dict) and slots:
            before = (slots.get("shot_size"), slots.get("framing_end"))
            if size:
                slots["shot_size"] = size
            slots["framing_end"] = s.get("framing_end") or ""
            if (slots.get("shot_size"), slots.get("framing_end")) != before:
                slot_synced += 1
    return {"cam_clause_stripped": cam_stripped, "frame_aligned": frame_fixed,
            "end_cleared": end_cleared, "size_opened": opened,
            "slot_synced": slot_synced, "cam_text_synced": cam_text_synced,
            **(scale or {})}


def report(r: dict) -> str:
    if not r:
        return ""
    bits = []
    if r.get("size_opened"):
        bits.append(f"开场景别放开 {r['size_opened']} 镜")
    if r.get("cam_clause_stripped"):
        bits.append(f"固定镜动作句剥离运镜 {r['cam_clause_stripped']} 镜")
    if r.get("frame_aligned"):
        bits.append(f"景别回写 shot_size {r['frame_aligned']} 镜")
    if r.get("end_cleared"):
        bits.append(f"固定镜清空落幅 {r['end_cleared']} 镜")
    if r.get("cam_text_synced"):
        bits.append(f"运镜文本回写 {r['cam_text_synced']} 镜")
    if r.get("slot_synced"):
        bits.append(f"槽位同步 {r['slot_synced']} 镜")
    if r.get("size_face_fixed"):
        bits.append(f"面部动作收近 {r['size_face_fixed']} 镜")
    if r.get("size_body_fixed"):
        bits.append(f"位移动作放远 {r['size_body_fixed']} 镜")
    if r.get("size_ladder"):
        bits.append(f"同景别拉档 {r['size_ladder']} 镜")
    return "后处理仲裁：" + " / ".join(bits) if bits else ""