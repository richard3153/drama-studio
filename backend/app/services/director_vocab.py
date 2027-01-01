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


# ── 八、Seedance 2.0 四页（2026-12-30 第二批图）里 #408 没落的判据 ────────────
# 第二批图和第一批（导演级提示词 02–05）大面积重叠：景别/运镜/动作/特效/音效词表、
# 台词字数表、无台词镜 ≤3 秒、正反打、独白嘴闭——这些在 #408 已经落地。
# 这里只收**上一批没写死**的四类：拍摄方式禁写项、独白第一人称、对话双方署名、
# 道具在手/落地的跨镜连续性（图 04「上一镜收尾须精准衔接下一镜起始，道具在手不得无故改变」）。

#: 图 03 明令禁止写进分镜的拍摄方式词。真写进去，底模会把手机竖屏边框画进画面。
BANNED_CAMERA = ("横屏", "竖屏", "横屏拍摄", "竖屏拍摄",
                 "horizontal screen", "vertical screen", "vertical frame border")

#: 图 03：独白强制第一人称，禁止第三人称解说、禁止照搬原文叙述。
_FIRST_PERSON = re.compile(r"我|咱|俺|吾|余(?=[不未要曾心身])")
#: 图 03：双人以上对话必须写明对话双方——这些词等于没署名。
_PARTY = ("两人", "二人", "双方", "众人", "大家", "有人", "对方", "他们", "她们", "旁人")

#: 图 04：道具在手 / 道具落地。跨镜状态翻转而中间没有过渡动作，就是衔接断裂。
_IN_HAND = re.compile(r"握|抓|持|提|拎|攥|手中|手里|掌心|举|横在|端在")
_ON_GROUND = re.compile(r"插在|插着|斜插|钉在|戳在|落在|躺在地|横在地|嵌在|搁在|扔在|丢在|掷在")
_HANDOFF = re.compile(r"松手|脱手|放开|放下|插下|戳下|掷|抛|丢|扔|掉落|滑落|脱|塞进|递")
#: 「目光落在断剑上」不是"剑落在地上"——先剔掉这类看视句再判状态。
_GAZE_ON = re.compile(r"(目光|视线|眼神|眼光|眼睛|眸子)[^，。；、]{0,6}落在")
#: 「目光落在断剑上」不是"剑落在地上"——先剔掉这类看视句再判状态。
_POSTURE_LOW = re.compile(r"跪|蹲|坐|躺|伏|趴|伏地")
#: 姿态跳变（跪着/坐着 → 站着）必须有起身动作，否则是"人凭空站起来"。
_POSTURE_UP = re.compile(r"站起|起身|撑起|爬起|直起")
_STANDING = re.compile(r"站在|直立|站起身|立着")


def _prop_state(text: str, prop: str) -> str:
    """道具在该镜里的状态：hand / ground / ""（未提及或无法判断）。"""
    i = str(text or "").find(prop)
    if i < 0:
        return ""
    w = _GAZE_ON.sub("", text[max(0, i - 8): i + len(prop) + 8])
    if _IN_HAND.search(w):
        return "hand"
    if _ON_GROUND.search(w):
        return "ground"
    return ""


def audit_continuity(rows: list[dict]) -> dict:
    """跨镜衔接自检（零 LLM）。只比**同一场景内的相邻剧作镜**。

    `rows` 每项取 idx/scene_no/subject_action/props（道具名列表）。
    抓两类断裂：
      ① 同一道具「在手 → 落地」或反向翻转，中间镜没有松手/插下/掷出类过渡动作；
      ② 相邻镜从跪/坐/躺直接变站立，中间没有起身动作。
    """
    warns: list[str] = []
    seq = [r for r in rows or [] if str(r.get("props") or "").strip() != "" or r.get("subject_action")]
    n = 0
    #: 道具名 → (上一个镜 idx, 状态, 在 seq 里的位置)。中间允许隔 1–2 镜不提该道具
    #: （道具出画/被身体挡住是正常的），但状态一翻转就必须有过渡动作兜着。
    last: dict[str, tuple] = {}
    for pos, r in enumerate(seq):
        a = str(r.get("subject_action") or "")
        prev = seq[pos - 1] if pos else None
        # ① 姿态跳变（只看严格相邻，且同场景）
        if prev is not None and r.get("scene_no") == prev.get("scene_no"):
            pa = str(prev.get("subject_action") or "")
            if _POSTURE_LOW.search(pa) and _STANDING.search(a) and not _POSTURE_UP.search(a):
                n += 1
                warns.append(f"s{prev.get('idx')}→s{r.get('idx')} 从跪/坐/躺直接站起，"
                             f"缺「撑地起身」类过渡姿态")
        # ② 道具状态翻转（跨 1–2 镜，中间无过渡动作）
        for p in [str(x or "").strip() for x in (r.get("props") or [])]:
            if len(p) < 2:
                continue
            sb = _prop_state(a, p)
            if not sb:
                continue
            rec = last.get(p)
            if rec and rec[1] != sb and (pos - rec[2]) <= 6:
                mid = seq[rec[2] + 1: pos]
                handoff = _HANDOFF.search(a) or any(
                    _HANDOFF.search(str(m.get("subject_action") or "")) for m in mid)
                if not handoff:
                    n += 1
                    where = "在手→落地" if (rec[1], sb) == ("hand", "ground") else "落地→在手"
                    warns.append(f"s{seq[rec[2]].get('idx')}→s{r.get('idx')} 「{p}」{where}，"
                                 f"中间没有松手/插下/拾起类过渡动作（衔接断裂）")
            last[p] = (r.get("idx"), sb, pos)
    return {"warns": warns, "count": n}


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


def audit_shots(rows: list[dict], *, silent_max: float = 0.0) -> dict:
    """零 LLM 的导演级自检。`rows` 里每项取 idx/duration/dialogue/sfx/
    subject_action/composition/atmosphere/shot_size/camera_move。

    返回 errors（硬红线：台词超字数、无台词镜超 3 秒）与 warns（应该改但不阻断）。
    只报告，不改写——和 `shot_guard` 同一个原则：替模型改一句台词，
    会把"这一刀本来就没位置"掩盖成"看起来合规"。

    【#428】`silent_max`：无台词镜时长上限。默认 0 = 用 `SILENT_SHOT_MAX_SEC`（3 秒，std 档红线）。
    **慢节奏档（#426，用户拍板的 6-8 秒/镜）必须传 8**：那一档里 6 秒静场镜是合规形态，
    再按 3 秒判就是假缺陷（P47 ep2 十镜里会稳定刷出 4 条假错误，把真问题淹掉）。
    传了大于 3 的值时这条降级为 warn——它是档位口径，不是缺陷。
    """
    smax = float(silent_max or SILENT_SHOT_MAX_SEC)
    errors: list[str] = []
    warns: list[str] = []
    st = {"shots": 0, "silent_over": 0, "dialogue_over": 0, "monologue_over": 0,
          "vague_action": 0, "same_as_before": 0, "no_sfx": 0, "no_action": 0,
          "mono_not_fp": 0, "no_party": 0, "light_unbased": 0, "banned_cam": 0,
          "continuity": 0}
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
        # 【2026-12-30 用户拍板】本项目单镜 3~6 秒与图 03"无台词镜 ≤3 秒"原本打架，
        # 用户在 P45 ep1 上选了**按 3 秒压**（27 镜里 11 镜重排、全片 100s→91s），
        # 所以这条从"警告"升为**红线**，往后拆镜再写出 4 秒静场镜就是缺陷。
        if not lines and dur > smax:
            st["silent_over"] += 1
            _msg = (f"s{idx} 没有台词也没有独白，却给了 {dur:g} 秒"
                    f"（红线：无台词镜 ≤{smax:g} 秒）")
            # 慢档（smax > 3）下这是"档位口径"而非缺陷：报 warn 不报 error
            (warns if smax > SILENT_SHOT_MAX_SEC else errors).append(_msg)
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
        # ⑥ 独白必须是第一人称（图 03：禁止第三人称解说、禁止照搬原文叙述）
        for x in lines:
            if x["mono"] and not _FIRST_PERSON.search(x["line"]):
                st["mono_not_fp"] += 1
                warns.append(f"s{idx} 独白写成第三人称「{x['line'][:18]}」："
                             f"独白强制第一人称（我/我听见…），并标「内心独白·画外音」")
        # ⑦ 对话/独白必须写明归属（图 03：双人以上对话须写明对话双方）
        for x in lines:
            who = str(x.get("who") or "").strip()
            if (not who) or (who in _PARTY):
                st["no_party"] += 1
                warns.append(f"s{idx} 台词没写清是谁说的（「{who or '无署名'}」）："
                             f"格式「角色名（语气）：台词」，对话双方都要写明")
                break
        # ⑧ 光只写有依据的类型（图 04）：无因果的粒子/光斑会把画面写成特效堆砌
        light = str(r.get("light") or "")
        if light and re.search(r"粒子|光斑|星尘|光点|光雾|光尘|霓虹粒子", light) \
                and not re.search(r"法术|施法|剑|刀|火|雷|冰|符|阵|气", act):
            st["light_unbased"] += 1
            warns.append(f"s{idx} 的 light 写了「{light[:20]}」这类无依据光效："
                         f"光只写轮廓光/侧逆光/冷白光/暖黄光/体积光/反射光/明暗变化")
        # ⑨ 禁写横屏/竖屏拍摄（图 03）——写进去底模会把手机边框画进画面
        _cam = " ".join(str(r.get(k) or "") for k in
                        ("composition", "camera_move", "shot_size", "light", "atmosphere"))
        for w in BANNED_CAMERA:
            if w in _cam:
                st["banned_cam"] += 1
                warns.append(f"s{idx} 写了「{w}」：拍摄方式禁用横屏/竖屏，"
                             f"画幅由项目设置决定")
                break
    if st["no_sfx"]:
        warns.append(f"本集 {st['no_sfx']}/{st['shots']} 镜没写 sfx"
                     f"（音效写在分镜末尾，分环境音效与动作音效）")
    # ⑩ 跨镜衔接（图 04：上一镜收尾须精准衔接下一镜起手，道具在手不得无故改变）
    #    这一组必须看"相邻两镜"，不能逐镜独立判，所以放在循环外。
    try:
        cc = audit_continuity(rows)
        st["continuity"] = cc["count"]
        warns.extend(cc["warns"])
    except Exception as _e:      # 判据本身出错不能静默成"0 条"——那会把真缺陷藏起来
        st["continuity"] = -1
        warns.append(f"跨镜衔接自检失败（{type(_e).__name__}: {_e}），本项未生效")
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
        "- **道具在手/落地不得无故改变**：同场景相邻镜里，某道具从「握在手里」变成"
        "「插在地上」（或反向）必须有一镜写清松手/插下/拾起这个动作，否则就是衔接断裂。\n"
        "- **每镜只承担一个主要动作或一次信息变化**，复杂动作继续拆镜；"
        "每镜的时间区间要连续、无重叠、无缺口。\n"
        "- **拍摄方式禁写「横屏/竖屏」**：画幅由项目设置决定，"
        "写进提示词会让底模把手机边框画进画面。\n"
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
        "banned_camera": BANNED_CAMERA,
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
