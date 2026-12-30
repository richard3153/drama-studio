"""导演级分镜词表与交付自检（2026-12-30，用户上传的四张《小说转分镜·导演级提示词》）。

为什么单独一层
--------------
项目里已经有 `director_pass`（#323，运镜弧线/轴线/光影/落地执法）和
`shot_guard`（#345，镜头依赖/景别限制/证据链）。这两层管的是**结构**：
"这一刀该不该存在、依赖谁、光线有没有换边"。它们都不管**文字层面的硬指标**：
一镜 3 秒却写了 14 个字的台词、一个没有台词也没有独白的 5 秒镜、
`subject_action` 写成"气氛紧张，大战一触即发"、`sfx` 整集一个都不写。
这些是导演级分镜的**交付红线**，而且全是零成本可判的——所以放在这里，
作为 `shot_guard` 的第 ⑧ 组校验 + 拆镜提示词的硬要求。

四张图的口径（照抄，不改写）
----------------------------
- 02 标准输出格式：场景描述/角色/道具/风格要求 + 【x-x 秒】段落；
  全段 5-6 镜、总时长严控 15 秒；每段开头写独立完整环境描述，**禁止"场景同前"**；
  双人对话正反打交替 + 特写/过肩/近景；高燃打斗 2-3 秒短镜、慢情绪 3-4 秒。
- 03 景别/拍摄/运镜 + 台词字数：2 秒镜 对话≤6 字 / 独白≤8 字；3 秒 ≤9 / ≤12；
  4 秒 ≤12 / ≤16 → 等价于**对话 3 字/秒、独白 4 字/秒**；
  超长台词拆多镜并景别切换；独白第一人称、画外音、嘴不得有开口动作；
  无台词且无独白的镜头不超过 3 秒；双人以上对话须写明对话双方。
- 04 动作表演：禁止笼统描述（"女主很生气""男主走过来"），
  要落到具体动作 + 微动作 + 表情 + 情绪；词表见 ACTIONS / FIGHT / WEAPON / ABILITY / LIGHTS；
  上一镜收尾须精准衔接下一镜起始。
- 05 特效音效：视觉特效直接嵌进画面描写，**音效写分镜末尾**，区分环境音效与动作音效；
  交付自检 9 条（剧情贴合/单段规范/独立场景/分镜要素齐全/长台词拆镜/台词独白格式/
  镜头术语具体/动作表情到细节/输出对齐模板）。

刻意没做的事
------------
"全段 5-6 镜、总时长 15 秒"这条**没有**做成硬校验：本项目的拆镜单位是
"场景"（一场 90 秒常拆 15-25 镜），没有 15 秒段这一层结构。把 15 秒当红线去
判只会把正常拆镜全判成违规。它只作为提示词里的**节奏建议**写进去。
"""
from __future__ import annotations

import re

# ── 一、镜头语言词表（图 03） ─────────────────────────────────────────────
SHOT_SIZES = ["特写", "近景", "中近景", "中景", "中全景", "全景", "远景",
              "航拍", "主观视角", "上帝视角"]

CAMERA_BASE = ["固定", "手持抖动", "延时", "慢动作", "高速", "定格", "微距"]
CAMERA_POS = ["平拍", "仰拍", "俯拍", "顶拍", "低角度", "高角度", "斜角", "鱼眼", "超广角"]
CAMERA_NARR = ["正反打", "过肩", "上帝视角", "跟拍", "环绕", "推轨", "甩镜"]

MOVES = ["推", "拉", "摇", "移", "跟", "环绕", "升降", "甩", "希区柯克变焦",
         "定格", "固定", "正反打", "过肩", "斜角镜头", "越轴", "穿棱",
         "子弹时间", "盗梦空间式空间变化"]

TRANSITIONS = ["淡入淡出", "叠化", "闪白", "黑场", "匹配转场", "甩镜转场",
               "模糊转场", "缩放转场"]

# ── 二、光影（图 04） ────────────────────────────────────────────────────
LIGHTS = ["轮廓光", "逆光", "侧逆光", "伦勃朗光", "赛博霓虹", "冷白光", "暖黄光",
          "丁达尔光束", "光斑散景", "光影渐变", "屏幕反光", "水面反光", "金属高光",
          "柔光漫射", "明暗对比", "体积光", "光影流动"]

# ── 三、动作与情绪必须具象（图 04） ──────────────────────────────────────
ACTIONS = ["指尖摩挲", "攥拳蓄力", "侧身倚靠", "弓步前倾", "垂眸敛目", "牙关紧咬",
           "脚步踉跄", "身形顿住", "抬手抚额", "旋步转身", "缓步逼近", "后退撤步",
           "弯腰俯身", "耸肩摊手", "抱臂环胸", "指尖颤抖", "喉结滚动", "鼻翼扇动"]

FIGHT = ["直拳冲击", "勾拳摆拳", "侧踢横扫", "正蹬踢击", "格挡卸力", "翻滚闪避",
         "后跳撤步", "肘击反击", "膝撞顶撞", "锁技擒制", "闪身躲避", "振臂格挡",
         "俯身冲拳", "跳步闪避"]

WEAPON = ["挥剑劈砍", "长剑突刺", "横斩横扫", "振刀格挡", "刀刃碰撞", "闪身格挡",
          "旋身劈砍", "挽剑花", "收剑回鞘", "枪术横扫", "匕首突刺", "肩胛格挡",
          "箭雨破空", "刀刃擦身"]

ABILITY = ["掌心能量汇聚", "指尖电光缠绕", "法阵成型", "火焰喷涌", "寒冰凝结",
           "风刃破空", "护盾撑起", "能量波冲击", "雷电劈落", "光波炸裂",
           "粒子汇聚", "剑气冲击波"]

# ── 四、特效（图 05） ────────────────────────────────────────────────────
VFX_ACTION = ["刀光剑影", "剑气冲击波", "拳风残影", "电光火花", "子弹轨迹",
              "破碎飞溅", "粉尘扬起", "碎石飞溅", "能量光波", "火焰灼烧",
              "寒冰凝结", "风刃切割", "残影拖尾", "速度线", "冲击波纹",
              "打桩机冲击感", "粒子特效", "雾气", "水流", "荧光质感缠绕"]
VFX_LYRIC = ["粒子飘散", "花瓣飘落", "雨滴滑落", "雪花飞舞", "水墨晕染",
             "破片颗粒", "回忆柔光", "心跳频闪", "呼吸模糊", "雾气氤氲",
             "蒸汽升腾", "萤火微光", "星光闪烁"]

# ── 五、音效（图 05：写在分镜末尾，区分环境 / 动作） ─────────────────────
SFX_ENV = ["玻璃杯破碎声", "脚步声", "雷声轰鸣", "心跳声", "风声", "水滴声",
           "衣料摩擦声", "木门吱呀声", "海浪拍击声", "火把噼啪声"]
SFX_ACTION = ["剑刃破风", "金属撞击", "拳肉相击", "重物落地", "衣袂破空",
              "弓弦震颤", "骨骼错位声"]

# ── 六、字数红线（图 03 的表格，等价换算） ───────────────────────────────
# 2s→6/8、3s→9/12、4s→12/16，正好是「对话 3 字/秒、独白 4 字/秒」。
DIALOGUE_CHARS_PER_SEC = 3
MONOLOGUE_CHARS_PER_SEC = 4
SILENT_SHOT_MAX_SEC = 3          # 无台词且无独白的镜头不超过 3 秒

# 笼统描述（图 04 明令禁止的写法）。命中即判"不具象"。
_VAGUE = ("很生气", "非常生气", "十分", "非常", "激烈", "激烈地", "气氛", "氛围",
          "张力", "气势", "充满力量", "大战一触即发", "情绪激动", "情难自禁",
          "开心地", "悲伤地", "愤怒地", "气势磅礴", "震撼", "压迫感十足",
          "走过来", "打起精神", "若有所思")

# "场景同前"类偷懒写法（图 02 明令禁止）
_SAME_AS_BEFORE = re.compile(r"同前|同上|同上一?场|场景不变|与上一?镜相同|同上一镜")
# 独白 / 画外 / 旁白的标记
_MONO = re.compile(r"内心|独白|心声|旁白|画外|OS|os|V\.?O\.?", re.I)
# 台词行前缀：「角色名（语气）：台词」/「角色名：台词」
_TALK = re.compile(r"^([^：:]{1,12})[：:]\s*(.*)$")


def dialogue_cap(sec: float) -> int:
    """该镜头时长允许的**对话**字数上限。"""
    try:
        s = float(sec or 0)
    except Exception:
        s = 0.0
    return max(1, int(round(s * DIALOGUE_CHARS_PER_SEC)))


def monologue_cap(sec: float) -> int:
    """该镜头时长允许的**独白**字数上限。"""
    try:
        s = float(sec or 0)
    except Exception:
        s = 0.0
    return max(1, int(round(s * MONOLOGUE_CHARS_PER_SEC)))


def count_chars(text: str) -> int:
    """只数"要念出来的字"：汉字 + 字母数字，标点/空白不算。"""
    return len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", str(text or "")))


def split_dialogue(dialogue: str) -> list[dict]:
    """把 `dialogue` 拆成 [{who, line, chars, mono}]。

    支持「角色名（语气）：台词」/「角色名：台词」/「旁白：…」/「角色名内心独白：…」，
    多行各算一条。没有冒号的裸行按旁白处理（`who=""`）。
    """
    out: list[dict] = []
    for raw in str(dialogue or "").split("\n"):
        t = raw.strip()
        if not t:
            continue
        who, line = "", t
        m = _TALK.match(t)
        if m:
            who, line = m.group(1).strip(), m.group(2).strip()
        mono = bool(_MONO.search(who)) or who in ("", "旁白")
        out.append({"who": who, "line": line, "chars": count_chars(line), "mono": mono})
    return out


def audit_shots(rows: list[dict]) -> dict:
    """零 LLM 的导演级自检。`rows` 里每项取 idx/duration/dialogue/sfx/
    subject_action/composition/atmosphere/shot_size/camera_move。

    返回 errors（硬红线：台词超字数、无台词镜超 3 秒）与 warns（应该改但不阻断）。
    只报告，不改写——和 `shot_guard` 同一个原则：替模型改一句台词，
    会把"这一刀本来就没位置"掩盖成"看起来合规"。
    """
    errors: list[str] = []
    warns: list[str] = []
    st = {"shots": 0, "silent_over": 0, "dialogue_over": 0, "monologue_over": 0,
          "vague_action": 0, "same_as_before": 0, "no_sfx": 0, "no_action": 0}
    for r in rows or []:
        st["shots"] += 1
        idx = r.get("idx")
        try:
            dur = float(r.get("duration") or 0)
        except Exception:
            dur = 0.0
        dlg = r.get("dialogue") or ""
        lines = split_dialogue(dlg)
        talk = sum(x["chars"] for x in lines if not x["mono"])
        mono = sum(x["chars"] for x in lines if x["mono"])
        # ① 无台词无独白却超过 3 秒
        # 【口径冲突，照实记】图 03 要求"无台词和独白的镜头不超过 3 秒"，
        # 但本项目既有硬规则是"单镜 3~6 秒"（2026-12-09 用户口径）。两条在
        # 4 秒这一格正面打架，所以这条**只报警告、不当红线**：压不压到 3 秒
        # 由剪辑节奏决定，程序不替用户拍板（P45 ep1 现有 8 镜落在 4~5 秒）。
        if not lines and dur > SILENT_SHOT_MAX_SEC:
            st["silent_over"] += 1
            warns.append(f"s{idx} 无台词无独白给了 {dur:g} 秒"
                         f"（导演口径 ≤{SILENT_SHOT_MAX_SEC} 秒；本项目单镜 3~6 秒，"
                         f"要严格对齐就压到 {SILENT_SHOT_MAX_SEC} 秒）")
        # ② 台词字数超该镜时长
        cap_t, cap_m = dialogue_cap(dur), monologue_cap(dur)
        if talk > cap_t:
            st["dialogue_over"] += 1
            errors.append(f"s{idx} 台词 {talk} 字 / {dur:g} 秒（上限 {cap_t} 字），"
                          f"超 {talk - cap_t} 字：拆成多镜并换景别")
        if mono > cap_m:
            st["monologue_over"] += 1
            errors.append(f"s{idx} 独白 {mono} 字 / {dur:g} 秒（上限 {cap_m} 字），"
                          f"超 {mono - cap_m} 字：拆镜或压句")
        # ③ 动作写空（笼统词 / 干脆没写）
        act = str(r.get("subject_action") or "").strip()
        if not act:
            st["no_action"] += 1
            warns.append(f"s{idx} 没写 subject_action（动作必须落到身体部位级）")
        else:
            hit = [w for w in _VAGUE if w in act]
            if hit:
                st["vague_action"] += 1
                warns.append(f"s{idx} 动作写成笼统词「{'/'.join(hit[:3])}」："
                             f"落到具体动作+微动作+表情（见 director_vocab.ACTIONS）")
        # ④ "场景同前"式偷懒
        for field in ("composition", "light", "atmosphere", "subject_action"):
            v = str(r.get(field) or "")
            if v and _SAME_AS_BEFORE.search(v):
                st["same_as_before"] += 1
                warns.append(f"s{idx} 的 {field} 写了「{_SAME_AS_BEFORE.search(v).group()}」："
                             f"每段开头必须是独立完整的环境描述")
                break
        # ⑤ 音效空缺（图 05：音效写在分镜末尾）—— 逐镜记数，最后合成一条，避免刷屏
        if not str(r.get("sfx") or "").strip():
            st["no_sfx"] += 1
    if st["no_sfx"]:
        warns.append(f"本集 {st['no_sfx']}/{st['shots']} 镜没写 sfx"
                     f"（音效写在分镜末尾，分环境音效与动作音效）")
    st["errors"] = len(errors)
    st["warns"] = len(warns)
    return {"errors": errors, "warns": warns, "stats": st}


# ── 七、给拆镜模型的硬要求（图 02/03/04/05 的合成版） ────────────────────
def rules_block() -> str:
    """拆镜 system prompt 里追加的一段。刻意写短：长 prompt 会挤掉 JSON 结构。"""
    return (
        "【导演级分镜交付规范（2026-12-30 用户口径，硬要求）】\n"
        "- **台词字数红线**：对话 3 字/秒、独白 4 字/秒（2 秒镜对话≤6 字、独白≤8 字；"
        "3 秒镜≤9/≤12；4 秒镜≤12/≤16）。超了就**拆成多镜并换景别**，不许压进一镜。\n"
        "- **无台词且无独白的镜头不超过 3 秒**；这种镜是换气用的，给 3 秒足够。\n"
        "- **双人对话必须正反打交替**，穿插特写/过肩/近景，禁止一镜到底；"
        "对话双方都要在 characters 里写明。\n"
        "- **独白**：第一人称、画外音、人物嘴部不得有开口动作，"
        "格式「角色名内心独白：XXX」；台词格式「角色名（语气）：台词」。\n"
        "- **动作必须具象**：不写「她很难过」「他很愤怒」，要写具体动作 + 微动作 + 表情"
        "（如「指尖攥住衣角，喉结滚动，眼眶泛红」）。可用动作："
        + "、".join(ACTIONS[:10]) + "；打斗：" + "、".join(FIGHT[:8])
        + "；兵器：" + "、".join(WEAPON[:8]) + "；法术：" + "、".join(ABILITY[:6]) + "。\n"
        "- **上一镜的收尾必须精准衔接下一镜的起手**（手的位置、手里拿的东西、朝向都不能跳）。\n"
        "- **视觉特效写进画面描写**（如「他挥剑瞬间，刀光剑影闪过，剑气冲击波向前扩散」），"
        "可用：" + "、".join(VFX_ACTION[:8]) + "；抒情段：" + "、".join(VFX_LYRIC[:6]) + "。\n"
        "- **sfx 必填**（写在分镜末尾）：环境音效 + 动作音效各至少一项，"
        "如「海浪拍击声、剑刃破风、金属撞击」；不许写「同上」「无声」糊过去。\n"
        "- **节奏**：高燃打斗/快节奏用 2-3 秒短镜、慢情绪/重对话用 3-4 秒；"
        "每约 15 秒可视为一小段（5-6 镜），段内不要连续同景别。\n"
        "- 场景描述每段开头写完整独立的环境（时间/地点/空间/光线/天气/道具/氛围），"
        "**禁止写「场景同前」**。\n"
    )


def vocab_block() -> str:
    """完整词表（给 UI / API / 文档用，不进拆镜 prompt）。"""
    return {
        "shot_sizes": SHOT_SIZES,
        "camera_base": CAMERA_BASE,
        "camera_pos": CAMERA_POS,
        "camera_narr": CAMERA_NARR,
        "moves": MOVES,
        "transitions": TRANSITIONS,
        "lights": LIGHTS,
        "actions": ACTIONS,
        "fight": FIGHT,
        "weapon": WEAPON,
        "ability": ABILITY,
        "vfx_action": VFX_ACTION,
        "vfx_lyric": VFX_LYRIC,
        "sfx_env": SFX_ENV,
        "sfx_action": SFX_ACTION,
        "caps": {
            "dialogue_chars_per_sec": DIALOGUE_CHARS_PER_SEC,
            "monologue_chars_per_sec": MONOLOGUE_CHARS_PER_SEC,
            "silent_shot_max_sec": SILENT_SHOT_MAX_SEC,
            "table": [{"sec": 2, "dialogue": dialogue_cap(2), "monologue": monologue_cap(2)},
                      {"sec": 3, "dialogue": dialogue_cap(3), "monologue": monologue_cap(3)},
                      {"sec": 4, "dialogue": dialogue_cap(4), "monologue": monologue_cap(4)}],
        },
    }
