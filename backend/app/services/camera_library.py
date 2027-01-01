# -*- coding: utf-8 -*-
"""运镜库（camera library）—— 把"30 种运镜"从名词变成可执行的选择。

为什么需要它
------------
原来 `camera_move` 只有 10 个值（固定/推/拉/横摇/竖摇/移/跟/升降/环绕/手持），
落到提示词里是一句 "dolly in"。用户给的 30 种运镜图（远蓝乐 AIGC《30 种运镜大全》
+ PixTV 六页实战：人物出场 / 动作戏 / 情绪 / 关系推进 / 高阶补充 / 操作流程）里，
真正决定"这场戏好不好看"的**甩镜、旋转、俯仰、斜移、遮挡、希区柯克变焦、POV、
穿梭、低位前冲、环绕升空、越肩、对角站位、分离到同框**这些，程序一个都没有，
拆解模型只能反复"推/拉/固定"，成片自然像 PPT。

这个模块把图里三类信息蒸馏成机器可用的零件：
  1. 每种运镜的**英文运动向量**（写进 video_prompt，扩散模型才认得）；
  2. 每种运镜的**适用场景**（拆解时按拍点/人数/有无台词选，而不是瞎挑）；
  3. 每种运镜的**禁区**（汇总成负向词，防止"全片乱晃""为炫技而炫技"）。

三层口径（与图一致）：
  · 基础运镜：推/拉/移/跟/升/降 —— 慢、稳、方向明确；
  · 氛围运镜：摇/环绕/旋转/甩镜 —— 快、准、有明确动机；
  · 情绪与特殊：抖动/呼吸/俯仰/斜移 —— 有目的、控幅度、匹配情绪；
  · 高级：遮挡/变焦眩晕/升降旋转/POV/穿梭/追随平移/多维 —— 服务叙事，不炫技。

全部是纯字符串与查表，零模型调用；供 `script_service._camera_motion_seg`（提示词）、
`_normalize_camera_values`（值域归一）、拆解 prompt（选镜指南）、整集审计三处共用。
"""
from __future__ import annotations

from collections import Counter

# ---------------------------------------------------------------- 运镜主表
# v      : 写进 DB `camera_move` 的值（短、稳定，前端下拉同源）
# en     : 视频提示词的核心英文向量
# group  : 基础 / 氛围 / 情绪 / 高级 / 关系
# zh     : 一句话作用（中文，给日志/镜头卡）
# scenes : 常用场景（拆解选镜时按这个匹配）
# rig    : 对应 `camera_rig.PRESETS` 的 id（有就能落成可执行的机位轨迹）
# speed  : 推荐速度 slow / normal / fast / whip
MOVES: list[dict] = [
    # ---------- 01 基础运镜 ----------
    {"v": "推", "en": "dolly in / push in", "group": "基础", "rig": "track_in", "speed": "slow",
     "zh": "由远及近靠近主体，突出细节", "scenes": "揭示细节/情绪逼近/告白"},
    {"v": "拉", "en": "dolly out / pull back", "group": "基础", "rig": "track_out", "speed": "slow",
     "zh": "由近到远拉开，展示环境与关系", "scenes": "交代环境/收场/孤立感"},
    {"v": "移", "en": "truck / track sideways", "group": "基础", "rig": "lateral_right", "speed": "slow",
     "zh": "机位水平平移，展现空间", "scenes": "展示陈设/走过人群/横向打量"},
    {"v": "跟", "en": "follow the subject", "group": "基础", "rig": "handheld_follow", "speed": "normal",
     "zh": "镜头跟随运动主体，保持主体在画内", "scenes": "走位/追逃/带领观众入戏"},
    {"v": "升", "en": "crane up", "group": "基础", "rig": "crane_up", "speed": "slow",
     "zh": "机位向上抬起升高，气势展开", "scenes": "从人抬到空间/揭示体量"},
    {"v": "降", "en": "crane down", "group": "基础", "rig": "crane_down", "speed": "slow",
     "zh": "机位向下俯降，压迫回落", "scenes": "从空间压到人/逼视"},
    # ---------- 02 氛围运镜 ----------
    {"v": "摇", "en": "pan", "group": "氛围", "rig": "", "speed": "normal",
     "zh": "机位不动、镜头水平或垂直扫视，交代大场景", "scenes": "大场景交代/跟随主体转向"},
    {"v": "环绕", "en": "orbit around the subject (under 45 degrees)", "group": "氛围", "rig": "orbit_left",
     "speed": "slow", "zh": "绕主体做圆弧运动，突出人物、强化包围感",
     "scenes": "情绪对峙/关系升温/炫耀造型"},
    {"v": "旋转", "en": "roll / dutch spin of the camera", "group": "氛围", "rig": "", "speed": "normal",
     "zh": "镜头自身旋转，画面倾斜或颠倒，眩晕混乱", "scenes": "梦境/失控/天旋地转"},
    {"v": "甩镜", "en": "whip pan, strong motion blur", "group": "氛围", "rig": "whip_pan", "speed": "whip",
     "zh": "极快转向另一场景，画面短暂模糊，转场最有张力", "scenes": "打斗切换/时空跳转/情绪突变"},
    # ---------- 03 情绪与特殊运镜 ----------
    {"v": "抖动", "en": "handheld shaky cam, slight irregular jitter", "group": "情绪", "rig": "", "speed": "normal",
     "zh": "故意不规则抖动，模拟手持，增强真实与紧张", "scenes": "奔跑/混乱/惊恐"},
    {"v": "呼吸", "en": "subtle rhythmic rise and fall, like breathing", "group": "情绪", "rig": "", "speed": "slow",
     "zh": "轻微有节奏起伏，模拟主观呼吸，营造沉浸", "scenes": "主观凝视/屏息/等待"},
    {"v": "俯仰", "en": "tilt", "group": "情绪", "rig": "", "speed": "normal",
     "zh": "垂直方向抬高或压低角度，表达心理状态与压迫感", "scenes": "从脚到脸/高楼压迫/地位差"},
    {"v": "斜移", "en": "dutch angle with lateral move, tilted horizon", "group": "情绪", "rig": "", "speed": "slow",
     "zh": "镜头倾斜并横移，打破常规视线，传递不安失衡", "scenes": "精神失衡/阴谋/危险逼近"},
    # ---------- 04 高级运镜 ----------
    {"v": "遮挡", "en": "foreground object sweeps across the lens and reveals the next view", "group": "高级",
     "rig": "", "speed": "normal", "zh": "利用前景物体遮挡镜头完成转场，视觉连续",
     "scenes": "场景转换/时空切换/情节推进"},
    {"v": "变焦眩晕", "en": "dolly zoom, subject stays the same size while the background compresses",
     "group": "高级", "rig": "push_zoom", "speed": "normal",
     "zh": "推拉机位同时反向变焦，空间畸变、眩晕感（希区柯克变焦）", "scenes": "真相揭示/天旋地转/心理崩塌"},
    {"v": "升降旋转", "en": "crane up while orbiting, combined vertical and circular move", "group": "高级",
     "rig": "", "speed": "normal", "zh": "升降同时旋转，动态视觉奇观", "scenes": "力量觉醒/大场面/人物高光"},
    {"v": "POV", "en": "first-person POV, camera is the character's eyes", "group": "高级", "rig": "", "speed": "normal",
     "zh": "模拟角色第一人称视线，增强临场感", "scenes": "主观视角/被追/伸手触碰"},
    {"v": "穿梭", "en": "pass-through shot, camera glides through a narrow gap", "group": "高级", "rig": "", "speed": "normal",
     "zh": "镜头快速穿过狭窄空间或障碍物，流畅移动", "scenes": "穿门/穿林/穿越人群"},
    {"v": "追随平移", "en": "tracking pan, subject stays centered while the background streams past",
     "group": "高级", "rig": "lateral_left", "speed": "normal",
     "zh": "水平跟随运动主体，主体稳定、背景流动", "scenes": "策马/奔跑/车行"},
    # ---------- 05 关系与情绪专用（PixTV 六页） ----------
    {"v": "背后跟拍", "en": "follow from behind, camera trails the character into the scene", "group": "关系",
     "rig": "handheld_follow", "speed": "normal",
     "zh": "从人物身后稳定跟随前进，神秘出场、引导入戏", "scenes": "主角初登场/夜探/追查线索"},
    {"v": "侧向平移", "en": "lateral tracking from the side, full silhouette readable", "group": "关系",
     "rig": "lateral_right", "speed": "slow",
     "zh": "侧面平稳横移，完整展示造型、身份与服饰", "scenes": "亮相/宫门出场/盛装"},
    {"v": "由远到近", "en": "start wide then push in until the subject fills the frame", "group": "关系",
     "rig": "track_in", "speed": "slow",
     "zh": "先交代环境，再把人缓缓拉进视觉中心，命运感", "scenes": "山门/重逢/英雄入场"},
    {"v": "仰拍推进", "en": "low-angle push in, camera below eye level moving closer", "group": "关系",
     "rig": "track_in", "speed": "slow",
     "zh": "低角度仰视并前进，强化气场、权威、主角光环", "scenes": "反派出场/掌门现身/高位对峙"},
    {"v": "低位前冲", "en": "low-angle fast dash toward the subject", "group": "关系", "rig": "", "speed": "fast",
     "zh": "低角度快速前推，放大冲击力与压迫感", "scenes": "突进攻击/对决起手/力量爆发"},
    {"v": "横向甩移", "en": "fast lateral whip across the action", "group": "关系", "rig": "", "speed": "whip",
     "zh": "快速横移跟随打斗双方，呈现凌厉节奏", "scenes": "多人对打/招式交轰/兵器相撞"},
    {"v": "快速拉远", "en": "rapid pull out to a very wide shot", "group": "关系", "rig": "track_out", "speed": "fast",
     "zh": "从近景迅速拉远，展现宏大体量，突出渺小与壮阔", "scenes": "终极对决/大场面揭晓/气势收束"},
    {"v": "俯冲", "en": "high-angle dive down toward the subject", "group": "关系", "rig": "", "speed": "fast",
     "zh": "从高空快速向下俯冲拉近，强烈冲击与压迫", "scenes": "登场亮相/战场压境/场景揭示"},
    {"v": "环绕升空", "en": "orbit while rising, ending on a wide reveal", "group": "关系", "rig": "orbit_right",
     "speed": "normal", "zh": "以角色为中心环绕并逐渐上升，气势与氛围",
     "scenes": "力量觉醒/大场面/人物高光"},
    {"v": "静止特写", "en": "locked-off close-up, only micro expressions move", "group": "关系", "rig": "hold_push",
     "speed": "slow", "zh": "机位静止、聚焦面部细节，用微表情传情绪",
     "scenes": "哭泣/崩溃/决绝/复杂情感"},
    {"v": "越肩", "en": "over-the-shoulder shot, listener in foreground", "group": "关系", "rig": "", "speed": "slow",
     "zh": "从一方肩后拍，突出对话关系与戏剧性", "scenes": "对话/质问/劝解/情感拉扯"},
    {"v": "对角站位", "en": "diagonal two-shot, the two facing across the frame", "group": "关系", "rig": "", "speed": "slow",
     "zh": "两人处于画面对角线，形成视觉张力与心理距离", "scenes": "试探交锋/暗生情愫/权谋周旋"},
    {"v": "分离到同框", "en": "from separate frames the two converge into one shot", "group": "关系",
     "rig": "", "speed": "slow", "zh": "镜头运动把分离的两人逐步拉近同框，关系转变",
     "scenes": "误会化解/和好重逢/并肩同行"},
    {"v": "双人环绕", "en": "orbit around the two subjects together", "group": "关系", "rig": "orbit_left",
     "speed": "slow", "zh": "围绕两人环绕，展现互动与情感升温", "scenes": "深情告白/亲密瞬间"},
    {"v": "多维运动", "en": "multi-axis move: push, rise and orbit combined in one take",
     "group": "高级", "rig": "", "speed": "normal",
     "zh": "推、升、环绕等多轴叠加，一镜完成叙事升级", "scenes": "关键转折/大场面/长镜头炫技点"},
]

BY_VALUE = {m["v"]: m for m in MOVES}

# 别名：图里的长名、英文名、口语写法 → 主表值。
# 没有这张表，`_normalize_camera_values` 会把"甩镜""跟拍""环绕升空"通通改成"固定"，
# 用户在图里学到的运镜一个都落不到成片上。
ALIASES: dict[str, str] = {
    "固定": "固定", "static": "固定", "fixed": "固定", "lock off": "固定", "locked": "固定",
    "推镜": "推", "推近": "推", "推进": "推", "push in": "推", "push": "推", "dolly in": "推",
    "zoom in": "推", "缓慢推进": "推", "由远到近": "由远到近",
    "拉镜": "拉", "拉远": "拉", "pull out": "拉", "pull back": "拉", "dolly out": "拉",
    "zoom out": "拉", "快速拉远": "快速拉远",
    "移镜": "移", "平移": "移", "横移": "移", "pan/track": "移", "truck": "移", "track": "移",
    "sideways": "移", "lateral": "移", "横向平移": "移",
    "侧向平移": "侧向平移", "横向甩移": "横向甩移", "追随平移": "追随平移", "tracking pan": "追随平移",
    "眼镜": "跟", "眼镜衔接": "跟",  # 图里误写的"眼镜"，实为"跟镜"
    "跟镜": "跟", "跟拍": "跟", "跟随": "跟", "follow": "跟", "follow shot": "跟",
    "背后跟拍": "背后跟拍", "跟随镜头": "跟",
    "升镜": "升", "上升": "升", "crane up": "升", "tilt up": "升",
    "降镜": "降", "下降": "降", "crane down": "降", "tilt down": "降",
    "摇镜": "摇", "横摇": "摇", "摇": "摇", "pan": "摇",
    "环绕镜头": "环绕", "orbit": "环绕", "arc": "环绕",
    "旋转": "旋转", "roll": "旋转", "spin": "旋转",
    "甩": "甩镜", "甩镜转场": "甩镜", "whip pan": "甩镜", "whip": "甩镜",
    "抖动": "抖动", "shaky": "抖动", "shaky cam": "抖动", "handheld": "抖动",
    "呼吸": "呼吸", "breathing": "呼吸",
    "俯仰": "俯仰", "pitch": "俯仰", "tilt": "俯仰", "仰拍推进": "仰拍推进",
    "斜移": "斜移", "斜角": "斜移", "dutch": "斜移", "dutch angle": "斜移", "cant": "斜移",
    "遮挡镜头": "遮挡", "遮挡转场": "遮挡", "block cut": "遮挡", "block": "遮挡",
    "希区柯克变焦": "变焦眩晕", "变焦": "变焦眩晕", "vertigo": "变焦眩晕", "dolly zoom": "变焦眩晕",
    "升降旋转": "升降旋转", "crane spin": "升降旋转",
    "主观视角": "POV", "第一人称": "POV", "pov": "POV",
    "穿梭镜头": "穿梭", "穿梭转场": "穿梭", "pass-through": "穿梭",
    "俯冲": "俯冲", "低位前冲": "低位前冲",
    "环绕升空": "环绕升空",
    "静止特写": "静止特写", "静镜": "静止特写",
    "过肩": "越肩", "越肩镜头": "越肩", "ots": "越肩", "over-the-shoulder": "越肩",
    "对角": "对角站位", "对角站位": "对角站位",
    "分离到同框": "分离到同框", "从分离到同框": "分离到同框",
    "双人环绕": "双人环绕",
    "多维运动": "多维运动", "multi-axis": "多维运动",
    "手持": "手持",
}

# 旧 10 词里"手持/横摇/竖摇"的英文不由主表给（它们语义上是基础镜），
# 保留旧口径以免既有镜头卡的提示词整体变脸。
LEGACY_EN = {
    "手持": "handheld follow with subtle drift",
    "横摇": "pan",
    "竖摇": "tilt",
}

# 会移动机位的值（尾帧决策 / 需要 end frame 的依据）
MOVING = {m["v"] for m in MOVES if m["v"] != "静止特写"} | {"手持", "横摇", "竖摇"}

# 高档运镜：用多了就是"为炫技而炫技"，审计要盯住占比
PREMIUM = {"旋转", "甩镜", "变焦眩晕", "升降旋转", "多维运动", "俯冲", "穿梭", "横向甩移", "低位前冲"}

# 【#429j4】按组看运镜，比"用了几种 / 35"有意义。
# 35 种里「高级」7 种是特定特效镜（穿梭/变焦眩晕/俯冲），正经叙事集本来就不该全用；
# 拿 3/35 报"拆解在偷懒"会误导人去硬凑（#172 治的就是这种装饰性运动）。
# 真正该查的是"是不是只在基础组里打转"——实测 P47 三集与 P48 ep1 的运镜
# 全部落在「基础」（推/拉/固定），「关系」组 15 种一次没用过。
GROUPS = ("基础", "氛围", "情绪", "高级", "关系")


def group_of(name: str) -> str:
    """运镜 → 所属组；认不出返回 ""（"固定"不在表里，也算 ""）。"""
    return str(meta(name).get("group") or "")


def groups_used(shots: list[dict]) -> dict[str, list[str]]:
    """每个组被用到了哪些运镜（排好序，便于日志直接读）。"""
    out: dict[str, list[str]] = {}
    for s in shots or []:
        v = resolve((s or {}).get("camera_move") or "")
        g = group_of(v) if v else ""
        if g:
            out.setdefault(g, [])
            if v not in out[g]:
                out[g].append(v)
    return out


def resolve(name: str) -> str:
    """任意写法 → 主表值；认不出返回 ""（调用方自行决定兜底）。"""
    raw = str(name or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low in ALIASES:
        return ALIASES[low]
    if raw in BY_VALUE:
        return raw
    # 去掉"镜/镜头"再试一次："甩镜"→"甩"、"环绕镜头"→"环绕"
    for suf in ("镜头", "镜"):
        if raw.endswith(suf):
            s = raw[: -len(suf)]
            if s in BY_VALUE:
                return s
            if s.lower() in ALIASES:
                return ALIASES[s.lower()]
    return ""


def meta(name: str) -> dict:
    v = resolve(name)
    return BY_VALUE.get(v, {})


def motion_en(name: str, speed: str = "", direction: str = "") -> str:
    """运镜 + 速度 + 方向 → 视频提示词英文段（不含动机与景别，那两句由调用方拼）。"""
    v = resolve(name)
    if not v or v == "固定":
        return ""
    base = LEGACY_EN.get(v) or (BY_VALUE.get(v) or {}).get("en") or v
    if v == "手持":     # 手持≠乱晃：图里"抖动"是另一个更烈的档
        base = LEGACY_EN["手持"]
    d = {"left": "to the left", "right": "to the right", "up": "upward", "down": "downward",
         "in": "closer", "out": "wider"}.get(str(direction or "").lower(), "")
    sp = {"slow": "slow and steady", "normal": "normal pace", "fast": "fast",
          "whip": "whip-fast"}.get(str(speed or "").lower(), "")
    seg = " ".join(x for x in (base, d, sp) if x).strip()
    return seg


def hint_zh(name: str) -> str:
    m = meta(name)
    if not m:
        return ""
    return f"{m['v']}：{m['zh']}（常用：{m['scenes']}）"


def rig_preset(name: str) -> str:
    return (meta(name) or {}).get("rig") or ""


# 「快」是这些运镜的定义，不是需要被软化的修饰词。
# prompt_clean._soften_camera 会把 camera 段里的 fast/whip 一律换成 steady（历史上为了
# 防 4 步蒸馏模型整屏拖影），结果 "whip pan" 被改写成 "steady pan" —— 语义正好相反，
# 用户图里最讲究的甩镜/俯冲/快速拉远在成片里变成稳如三脚架。这里给出例外锚点。
FAST_ANCHORS = ("whip pan", "lateral whip", "fast dash", "dive down", "rapid pull out",
                "multi-axis", "whip-fast", "strong motion blur")


def is_fast_seg(seg: str) -> bool:
    """这段运镜文字本身就以「快」为语义（不该被速度词软化）。"""
    s = str(seg or "").lower()
    return any(a in s for a in FAST_ANCHORS)


def table_zh(groups: tuple[str, ...] = ("基础", "氛围", "情绪", "高级", "关系"),
             with_en: bool = False) -> str:
    """给拆解 prompt 的选镜表（按组列出「值｜作用｜常用场景」）。"""
    out: list[str] = []
    for g in groups:
        rows = [m for m in MOVES if m["group"] == g]
        if not rows:
            continue
        lines = []
        for m in rows:
            en = f"({m['en']})" if with_en else ""
            lines.append(f"  · {m['v']}{en}＝{m['zh']}｜常用：{m['scenes']}")
        out.append(f"[{g}运镜]\n" + "\n".join(lines))
    return "\n".join(out)


# ---------------------------------------------------------------- 选镜建议
def recommend(beat: str = "", dialogue: str = "", shot_size: str = "",
              n_chars: int = 0, first_in_scene: bool = False,
              is_action: bool = False) -> tuple[str, str]:
    """按叙事条件给一个运镜 + 理由（拆解模型没写或写成"固定"时的兜底）。"""
    b = str(beat or "").lower()
    has_line = bool(str(dialogue or "").strip())
    size = str(shot_size or "")
    if first_in_scene and size in ("远景", "全景"):
        return "由远到近", "场景建置：先交代环境再把人拉进视觉中心"
    if b in ("cliffhanger", "hook"):
        return "推", "钩子/卡点：推向主体收紧情绪"
    if b in ("peak", "turn"):
        if is_action:
            return "低位前冲", "转折/爆发：低角度前推放大冲击"
        return "变焦眩晕" if n_chars <= 2 else "环绕升空", "转折：用非常规运镜把心理落差拍出来"
    if has_line and n_chars >= 2:
        return "越肩", "对话：越肩建立说话与聆听的关系"
    if has_line:
        return "静止特写", "单人台词：机位不动，让微表情承戏"
    if n_chars >= 2:
        return "对角站位", "双人无台词：对角线保持张力与距离"
    if n_chars == 0:
        return "摇", "空镜：用扫视交代空间"
    return "跟", "单人动作：跟随移动，代入感最强"


# ---------------------------------------------------------------- 审计
def audit(shots: list[dict]) -> dict:
    """运镜分布审计：单调、扎堆、炫技、全静止，一次说清。

    【#429j】三条判据按实测重定（原来太松，P47 现场全部漏报）：
      · 固定占比原阈值 0.75 —— P47 实测 61% 一声不响。真实成片里 61% 的固定镜
        已经是"镜头几乎不动"，所以把预警线压到 0.55，0.75 那档保留为更重的话术；
      · `longest_run` 原来**排除固定**，于是"同场景连着 6 刀固定"完全查不到——
        而实测 P47 最长就是 6 连固定（scene 1-1），正是图里批的"缺少运动过程"。
        新增 `still_run`：按场景统计连续固定，≥3 就报；
      · 新增 `coverage`（用到几种 / 库里共几种）。运镜库 35 种、P47 实跑只用 3 种
        = 9%，这不是"风格统一"，是拆解模型在偷懒。
    """
    vals = [str((s or {}).get("camera_move") or "固定") for s in (shots or [])]
    if not vals:
        return {}
    # 【#429j2】卡片镜（片头集数卡 / 片尾「未完待续」）不是叙事镜头：时长 1–3 秒、
    # 必然固定、而且按设计就不该有运镜理由。把它们算进分布只会让"固定占比"虚高
    # （P48 ep1 实测 2/26 = 8%），真正该报警的叙事镜反而被稀释。
    _all = list(shots or [])
    body = [s for s in _all if not str((s or {}).get("card_kind") or "").strip()]
    skipped_cards = len(_all) - len(body)
    if body:
        vals = [str((s or {}).get("camera_move") or "固定") for s in body]
        shots_used = body
    else:                      # 整集都是卡片（异常数据）→ 退回全量，别把审计弄成空
        shots_used, skipped_cards = _all, 0
    n = len(vals)
    cnt = Counter(vals)
    # 最长连续同款（除固定外）：连着 4 刀同一个运镜，观众会看出"模板感"
    longest, cur_v, cur_n = (0, "", 0)
    for v in vals:
        if v == cur_v:
            cur_n += 1
        else:
            cur_v, cur_n = v, 1
        if v != "固定" and cur_n > longest:
            longest = cur_n
    # 【#429j】同场景连续固定：固定镜本身不是错（静止特写是合法手段），
    # 错的是"一场戏里连着好几刀都不动"。
    scenes = [str((s or {}).get("scene_no") or "") for s in shots_used]
    # 上游若没带 scene_no（某些旧链路只给 camera_move），连续判断会跨场景连算，
    # 那种情况把阈值抬到 4，宁可少报也不误报。
    _still_thr = 3 if any(scenes) else 4
    still_run, _sr, _sv, _sc = (0, 0, "", "")
    for i, v in enumerate(vals):
        sc = scenes[i]
        if v == "固定" and sc == _sc and _sv == "固定":
            _sr += 1
        elif v == "固定":
            _sr, _sv, _sc = 1, "固定", sc
        else:
            _sv, _sr, _sc = v, 0, sc
        still_run = max(still_run, _sr)
    # 【#429j2】"固定"≠"画面不动"。对话戏的标准打法是越肩→内反拍→正打，镜头都不运动，
    # 但机位和景别在换，观众看到的是三个不同的画面。真正该抓的是"连着几刀既不运动、
    # 机位和景别也没变"——那才是 P47 现场那种"画面几乎不动"。
    # P48 ep1 实测：同场景连 4 刀固定，但四刀分别是 过肩/仰拍/侧45/平视 → 不该报警。
    _key = lambda s: (str((s or {}).get("camera_angle") or "").strip(),
                      str((s or {}).get("shot_size") or "").strip())
    angle_run, _ar, _ak, _asc = (0, 0, None, "")
    for i, v in enumerate(vals):
        sc = scenes[i]
        k = _key(shots_used[i])
        if v == "固定" and sc == _asc and k == _ak:
            _ar += 1
        elif v == "固定":
            _ar, _ak, _asc = 1, k, sc
        else:
            _ar, _ak, _asc = 0, None, sc
        angle_run = max(angle_run, _ar)
    # 【#429j2】运镜理由模板化：同一句动机在整集重复多次，等于没写理由。
    # P48 ep1 实测 11 个有动机的镜里只有 4 句不同的话，其中一句用了 6 次。
    _mots = Counter(str((s or {}).get("camera_motivation") or "").strip() for s in shots_used)
    _mots.pop("", None)
    motif_repeat = max(_mots.values()) if _mots else 0
    still = cnt.get("固定", 0) / n
    premium = sum(cnt.get(k, 0) for k in PREMIUM) / n
    coverage = len(cnt) / max(1, len(MOVES))
    # 【#429j4】覆盖率改分组口径（旧口径是 len(cnt)/35 < 25%）。
    # 35 种里「高级」7 种是特定特效镜，「关系」14 种是大关系调度——正经叙事集
    # 本来就不该全用，拿 3/35 报"偷懒"会把人逼去向画面里凑运动（#172 的病）。
    # 按组查才有可执行含义：基础组撑住"能动"、关系组撑住"对话戏有调度"、
    # 氛围组撑住"不要一路直线推"。
    _gu = groups_used(shots_used)
    _dial = sum(1 for s in shots_used if str((s or {}).get("dialogue") or "").strip())
    _is_dialog_ep = _dial >= max(3, round(n * 0.3))     # 三成以上是说话镜＝对话戏
    _need = {"基础": 3, "关系": 2 if _is_dialog_ep else 1, "氛围": 1}
    group_cov = {g: len(_gu.get(g, [])) for g in GROUPS}
    _lack = [(g, need, group_cov.get(g, 0)) for g, need in _need.items()
             if group_cov.get(g, 0) < need]
    msg: list[str] = []
    if longest >= 4:
        msg.append(f"连续 {longest} 刀同一运镜，建议中间换一刀或改固定")
    if still_run >= _still_thr:
        if angle_run >= 3:
            msg.append(f"同场景连着 {still_run} 刀固定，其中 {angle_run} 刀连机位/景别都没换，"
                       f"这几刀在观众眼里是同一个画面（图里要求：所有画面描述必须含完整运动过程）")
        else:
            msg.append(f"同场景连着 {still_run} 刀固定机位；机位/景别有变化，属对话戏正常取舍，"
                       f"但动作段和情绪转折处至少给一刀推或跟")
    if motif_repeat >= 3:
        msg.append(f"运镜理由同一句重复了 {motif_repeat} 次（模板填充），"
                   f"等于没写动机；每刀的由头要落在本镜具体画面上")
    if still >= 0.75 and n >= 8:
        msg.append(f"固定机位占 {still:.0%}，镜头几乎不动（图里的口诀：镜头动起来才有故事感）")
    elif still >= 0.55 and n >= 8:
        msg.append(f"固定机位占 {still:.0%}，以静止为主、运动感不足；"
                   f"对话戏可用越肩/内反拍轮换，动作处至少给一刀推或跟")
    if _lack and n >= 8:
        _used = "、".join(f"{g}:{'/'.join(_gu.get(g, [])) or '—'}" for g in GROUPS)
        _lack_s = "；".join(f"{g}组 {got} 种（要 {need} 种）" for g, need, got in _lack)
        msg.append(f"运镜只在这些组里打转（{_used}），{_lack_s}。"
                   f"对话戏用越肩/双人对角/分离到同框，情绪转折处给一刀推或跟，别一路固定平视对切")
    if premium >= 0.25 and n >= 8:
        msg.append(f"高档运镜占 {premium:.0%}，有炫技风险（图里：服务叙事，不为炫技而炫技）")
    if len(cnt) == 1 and n >= 6:
        msg.append("全片只用一种运镜，镜头语言没有层次")
    return {"shots": n, "dist": dict(cnt.most_common()),
            "longest_run": longest, "still_run": still_run,
            "still_frozen_run": angle_run,          # 连固定且机位/景别也没换
            "motif_repeat": motif_repeat,           # 运镜理由同一句重复次数
            "skipped_cards": skipped_cards,         # 被排除的片头/片尾卡片镜
            "still_ratio": round(still, 3), "coverage": round(coverage, 3),
            "group_cov": group_cov,                 # 每组各用了几种（分组口径，见上）
            "dialog_ep": bool(_is_dialog_ep),       # 是否按对话戏要求关系组 ≥2
            "premium_ratio": round(premium, 3), "warnings": msg}


def format_audit(rep: dict) -> str:
    if not rep:
        return ""
    top = "、".join(f"{k}×{v}" for k, v in list(rep["dist"].items())[:6])
    _gc = rep.get("group_cov") or {}
    _gcs = "/".join(f"{g}{_gc.get(g, 0)}" for g in GROUPS) if _gc else ""
    line = (f"[#418] 运镜分布：{top}（固定 {rep['still_ratio']:.0%}，"
            f"高档 {rep['premium_ratio']:.0%}，最长连用 {rep['longest_run']}，"
            f"同场景连固定 {rep.get('still_run', 0)}"
            + (f"，分组覆盖 {_gcs}" if _gcs else f"，覆盖 {rep.get('coverage', 0):.0%}")
            + ")")
    if rep.get("skipped_cards"):
        line += f"｜已排除卡片镜 {rep['skipped_cards']} 个"
    for w in rep.get("warnings") or []:
        line += f"\n  ⚠ {w}"
    return line


# ---------------------------------------------------------------- 负向词
NEG_ZH = (
    "不要为炫技而运镜（无动机的推拉摇移、每镜都缓推）、不要连续多镜重复同一运镜、"
    "不要无叙事理由的倾斜画面与甩镜、不要剧烈抖动到看不清主体"
)
NEG_EN = (
    "no unmotivated camera drift, no identical camera move on every shot, "
    "no dutch angle without narrative reason, no aimless whip pan, "
    "no violent shake that blurs the subject"
)
