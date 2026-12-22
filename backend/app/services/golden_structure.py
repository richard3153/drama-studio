"""爆款结构库（2026-11-29，反向解析红果 AI 漫剧/短剧头部作品）。

来源与结论（详见 docs/爆款结构拆解与提示词防漂移.md）：
  · 《万妖图录传》（改编番茄《那妖魔是姜大人!》，2026-03 上红果，已更十余季、千余集、播放百亿）
    —— 系统金手指 + 降妖升级 + 势力阴谋层层揭开，单集 60~90s，季末必抛更大天敌；
  · 《持械入宋》（现代五人特种小队集体穿越北宋末年）—— 集体穿越 + 分工协作 + 历史厚重感，
    爽点来自"专业能力降维打击"，情绪重锤来自队友战死（第六季秦红缨）；
  · 《大唐憨婿》《发配边关》—— 宅斗逻辑重写朝堂 / 末世种田，扮猪吃虎与产业经营交替供给爽点。

三块可工程化的东西：
  1. EPISODE_BEATS  单集秒级节拍表（时间预算，直接进剧本 prompt）；
  2. GENRE_TEMPLATES 题材五幕模板（季级弧线，直接进大纲 prompt）；
  3. SHOT_TASKS     镜头叙事任务（一镜一事）+ 每任务的提示词侧重词块（进拆解与组装）。

为什么能减少漂移：镜头任务写清楚"这一镜只干一件事"，提示词就不会把"交代空间+复杂动作+
情绪转折"挤在一个画面里（多任务镜头是构图崩坏、人物变脸的第一来源，见 HEIMASHOW 教程与
AnimateDiff 工业化流水线的踩坑记录）。
"""
from __future__ import annotations

import re

# ---------- 1. 单集秒级节拍表 ----------
# 两个口径：60s（信息密度最高，红果漫剧主流单集长度）与 90s（有前情回顾余量的版本）。
# 比例口径来自 ScreenWeaver 的"钩子 5% / 施压 25% / 冲突 30% / 揭露 25% / 卡点 15%"，按秒取整。
EPISODE_BEATS = {
    60: [
        {"name": "hook", "t": "0-3s", "pct": "5%", "fn": "钩子：一句话 + 视觉强刺激，直接把观众扔进冲突现场",
         "how": "开场即冲突，禁止背景铺垫/慢镜空镜/人物独白；钩子四型轮换（冲突前置/极致反差/强悬念/情绪爆发）",
         "cam": "特写或手持中景 + 强光比，第 1 镜就要有可读的信息物"},
        {"name": "situation", "t": "3-15s", "pct": "20%",
         "fn": "处境：交代人物关系与压力，用最短篇幅补前情",
         "how": "最多 1 个回顾镜（只给一个信息点），随即转入当下压力：有人要什么、现在就要",
         "cam": "中景/中近景 + 平视，稳定机位，信息靠台词与道具"},
        {"name": "pressure", "t": "15-35s", "pct": "33%",
         "fn": "升级：对手逼迫、证据出现、代价加码",
         "how": "每 3-5 秒一个新信息；反派必须做出具体动作（摔合同/撕单/亮刀），不能只放狠话",
         "cam": "正反打 + 过肩，切反应镜；压力镜可低角仰拍压人"},
        {"name": "turn", "t": "35-50s", "pct": "25%",
         "fn": "反转：主角拿回主动权（早已备份/隐藏底牌/第三方倒戈）",
         "how": "反转必须前置伏笔（前 30 秒至少埋过一个物件或一句轻描淡写的话）",
         "cam": "慢推特写 + 音乐点，反打镜给对手失衡表情"},
        {"name": "cliff", "t": "50-60s", "pct": "17%",
         "fn": "卡点：留一件未解释的事，把危机截断在半空",
         "how": "绝不给圆满收尾；停在「更大的问题刚露头」的一帧（门被推开/名字被念出/手机亮起）",
         "cam": "定格在脸上的特写，最后一帧最贵，允许停 1.5-2s"},
    ],
    90: [
        {"name": "hook", "t": "0-3s", "pct": "3%", "fn": "钩子：开场即最强冲突", "how": "同 60s 口径", "cam": "特写/手持中景"},
        {"name": "situation", "t": "3-20s", "pct": "19%", "fn": "处境 + 前情速览", "how": "回顾不超过 2 镜，只交代一个新变量", "cam": "中景平视"},
        {"name": "pressure", "t": "20-45s", "pct": "28%", "fn": "施压升级：矛盾指数连跳两级", "how": "对手动作具体化，旁观者反应镜插入", "cam": "正反打/过肩/低角"},
        {"name": "turn", "t": "45-70s", "pct": "28%", "fn": "反转：主动权易手", "how": "反转后立刻给对手失衡反应", "cam": "慢推特写"},
        {"name": "cliff", "t": "70-82s", "pct": "13%", "fn": "二次升级：反转带来的新麻烦", "how": "刚赢就付出代价（救的人反咬/赢来的东西是陷阱）", "cam": "手持 + fast"},
        {"name": "cut", "t": "82-90s", "pct": "9%", "fn": "卡点", "how": "停在未解释的一帧", "cam": "面部特写定格"},
    ],
}


def episode_beat_plan(seconds: int = 90) -> str:
    """给剧本 prompt 的秒级节拍表文本（中文，编剧可直接照做）。"""
    key = 90 if int(seconds or 90) >= 80 else 60
    rows = EPISODE_BEATS[key]
    lines = [f"单集 {key}s 节拍表（按秒卡点，禁止超时或前松后紧）："]
    for r in rows:
        lines.append(f"- {r['t']}（{r['pct']}）{r['fn']}｜写法：{r['how']}｜镜头：{r['cam']}")
    return "\n".join(lines)


# ---------- 2. 题材五幕模板（季级弧线） ----------
# 每条模板 = 五个"季级阶段"的叙事任务。单集是节拍表，季是以下五幕；
# 每一幕对应 5~10 集，幕末必须有比上一幕更大的钩子（这是头部作品"越追越上头"的结构原因）。
GENRE_TEMPLATES = {
    "穿越·集体（持械入宋式）": {
        "core": "爽点来自专业能力降维打击（军工/医疗/情报/战术），不是武力碾压；代价必须真实（装备会打光、队友会战死）",
        "roles": "队长（决策）/ 武力担当 / 技术担当 / 情报官 / 医官——每人一个不可替代的专业位，缺一个剧情就断",
        "acts": [
            "第一幕 落点求生：穿越落点即绝境，用一次小规模战斗证明队伍价值（帮村子挡一次打草谷）",
            "第二幕 立足：借军功落户、组建乡勇、开作坊医馆，把「外来户」变成「官府盖过章的人」",
            "第三幕 首战扬名：一场以少胜多的保卫战，主角升一级官职（监官/校尉）",
            "第四幕 搅动局势：影响力从边地蔓延到朝堂，情报官走科举/官场线，技术线开始量产",
            "第五幕 重锤与裂痕：队友或爱人战死、前线流血后方割地——用一次不可挽回的损失把爽剧拔高",
        ],
        "drift": "五人同框极易糊成「一排人脸」：群像只用远景/全景交代站位，戏份一律拆成单人近景/特写；现代装备（枪械/车辆）必须绑定道具资产，否则每集会换型号",
    },
    "系统·降妖（万妖图录传式）": {
        "core": "金手指即成长曲线：杀妖得道行、画妖入谱、夺其神通——每一集都要「变强一点点」，观众为成长追更",
        "roles": "女主（成长载体）/ 随身妖（战力与情绪出口）/ 体制方（镇魔司等，给身份与任务）/ 幕后势力（佛门/魔族，季级反派）",
        "acts": [
            "第一幕 觉醒与首杀：穿越即遇妖，觉醒图谱，第一次以弱胜强（虎妖/狼妖）",
            "第二幕 被收编：官方机构破格录用，任务线开始（查案/守关），身份从流民变校尉",
            "第三幕 势力阴谋：朝堂与宗教势力勾结，主角被当成工具（借刀收割图谱）",
            "第四幕 真相断层：发现世界底层规则（仙佛献祭众生、人妖互杀的残局）",
            "第五幕 更大天敌：域外魔族/上界势力登场，克制金手指，逼主角创造新能力",
        ],
        "drift": "特效词最容易糊：每镜特效不超过 2 种；「灵光/符阵」只给外景或显式特效镜，内景特写禁止塞仙山云海；妖兽要有独立资产（体型/毛色/瞳孔），不能靠文字描述每集重生",
    },
    "宅斗·朝堂扮猪吃虎（大唐憨婿式）": {
        "core": "姐姐受委屈、弟弟杀回去——用宅斗逻辑重写朝堂，爽感来自「扮猪吃虎 + 降维打击」",
        "roles": "男主（隐藏全能）/ 被保护的至亲（太子妃/姐姐）/ 施压世家 / 靠山（皇帝/东宫）/ 见证者（朝臣、百姓）",
        "acts": [
            "第一幕 隐忍：主角被轻视、被夺利，先让观众憋一口气（不能立刻反击）",
            "第二幕 亮底牌：一次公开场合的技术/武力展示，身份被半揭开",
            "第三幕 连环反杀：逐个清理施压者，每集一个具体对手、一个具体打法",
            "第四幕 势力反扑：对手不再单打，而是借皇权/借他人之手，主角被迫越界",
            "第五幕 血洗与救急：至亲命悬一线 → 主角掀桌，随即更大的危机（皇后病危/皇权索命）",
        ],
        "drift": "朝堂群戏人物多、服饰相似，极易换脸：每场群戏必须先给一张「人物站位全景」，再切单人；官服颜色/补子要写进角色 slots 固定",
    },
    "末世·种田经营（发配边关式）": {
        "core": "异能 + 产业：开荒、育种、作坊、商路，一条产业链一条爽点线；战争线负责制造 deadline",
        "roles": "女主（生产力）/ 男主（军功线）/ 反派亲族（堂姐、地主）/ 贵人（权贵、军户）/ 灵宠",
        "acts": [
            "第一幕 绝境开局：流放/婚配/一无所有，第一次用异能解决温饱",
            "第二幕 第一桶金：卖发带/酱料/绒花，产业链雏形，收拢人心",
            "第三幕 打通商路：节庆/贵人赏识，产业上规模，反派开始抢夺造谣",
            "第四幕 内外夹击：外敌压境 + 内贼夺产，男女主双线作战",
            "第五幕 守边与扩张：产业支撑军功，军功反哺产业，抛出新领地/新敌人",
        ],
        "drift": "种田戏场景重复（院子/田/作坊），环境音与光线容易每集变：场景锚定图必须复用；作物与器物（辣椒/绒花/酱缸）建道具资产，否则第 8 集辣椒变番茄",
    },
    # 【#355】歌曲/年代/文艺向。此前模板库只有 5 套爽剧骨架，年代怀旧、音乐、告别类
    # 创意会被硬拽成「耳光 + 血人抬头笑」：P22 冒烟时用户给的是 1997 唱片行 + 一盘磁带 +
    # 阿珊/阿俊，大纲却产出「林晚 + 阿哲 + 旧木箱日记本」的悬疑怪谈，人名道具年代全被换掉。
    "年代·怀旧（物件与时间式）": {
        "core": "爽点不在打脸，在「等」与「认出」：一件旧物（磁带/唱片/照片/票根）承载一段被搁下的关系，"
                "每集只推进一小步（差一点说出口、差一点放下去），情绪靠留白和重复的日常动作累积，"
                "最后一集把话说完即可成立——不要为了钩子硬造反派或事故",
        "roles": "留下物件的人（叙述者/店主）/ 被等的人（迟到二十年）/ 当下闯入的年轻人（把旧事接上）/ "
                 "空间本身（店、走廊、雨、收音机——环境是第三个角色，负责重复出现）",
        "acts": [
            "第一幕 物件出现：日常被一件旧物打断，主角本能地想把它放回去（先不解释来历）",
            "第二幕 物件开口：旧物被播放/翻开/擦干净，一半的真相浮出来，另一半被主角自己摁住",
            "第三幕 有人认出：年轻人带来的信息与旧物对上，两条时间线在同一个空间重叠",
            "第四幕 差一步：主角走到门口又回头，或对方已经走了——把「没说出口」推到最满",
            "第五幕 说完：同一首歌/同一句话补完后半句，空间照旧（关门、熄灯、雨停）",
        ],
        "drift": "这类片最容易翻的错不是剧情而是「时代器物」与「情绪过载」：手机/二维码/现代包装一律不得入画；"
                 "打光要统一（钨丝暖调 + 窗外冷雨），不要每集换色温；旧物必须建独立道具资产并在多镜复用同一张图，"
                 "否则磁带每集会换型号；表演一律「克制」——禁止嚎哭、禁止甩头、禁止仰天大喊",
    },
    "复仇·逆袭（通用爽剧骨架）": {
        "core": "极限受辱 → 隐藏身份 → 步步紧逼 → 打脸爆发 → 更大势力浮现",
        "roles": "主角（受辱者/隐藏大佬）/ 施辱者（必须具体到人名与动作）/ 助推者（旧友、下属）/ 见证者（围观群众，负责「哇」）",
        "acts": [
            "第一幕 极限受辱：当众、具体、有围观者（三要素缺一不可）",
            "第二幕 身份裂缝：一个细节让对手开始怀疑（名片/旧照片/一个称呼）",
            "第三幕 步步紧逼：对手加码，主角继续演（观众替他憋）",
            "第四幕 打脸爆发：一次性清算，动作要具体（摘牌/签字/当场收购）",
            "第五幕 更大势力：打脸对象背后的老板/家族/组织浮出水面",
        ],
        "drift": "同一场景反复正反打容易「人物位置上飘」：每 3 镜必须给一次含环境参照的中景；围观群众用虚化背景板，不要给群众清晰正脸（会抢主体且每镜换脸）",
    },
}


def template_block(name: str = "") -> str:
    """大纲 prompt 用的题材模板文本；name 为空则给"通用选择指引"。"""
    if name and name in GENRE_TEMPLATES:
        t = GENRE_TEMPLATES[name]
        acts = "\n".join(f"  {a}" for a in t["acts"])
        return (f"题材模板《{name}》\n核心机制：{t['core']}\n人物功能位：{t['roles']}\n"
                f"五幕弧线（每幕 5~10 集，幕末钩子必须比上一幕更大）：\n{acts}\n"
                f"漂移风险（拆解时优先规避）：{t['drift']}")
    return ("题材模板（按题材择优套用，幕末钩子必须逐幕加码）：\n"
            + "\n".join(f"- {k}：{v['core']}" for k, v in GENRE_TEMPLATES.items()))


def match_template(genre: str, idea: str = "") -> str:
    """按题材/创意关键词猜模板名（猜不到返回空串，prompt 里给选择指引）。"""
    blob = f"{genre} {idea}"
    rules = [
        ("穿越·集体（持械入宋式）", ("特种", "小队", "集体穿越", "军工", "北宋", "战争", "军事")),
        ("系统·降妖（万妖图录传式）", ("系统", "妖", "降妖", "修仙", "道行", "玄幻", "图谱")),
        ("宅斗·朝堂扮猪吃虎（大唐憨婿式）", ("宅斗", "朝堂", "太子", "世家", "扮猪", "权谋", "宫斗")),
        ("末世·种田经营（发配边关式）", ("种田", "开荒", "末世", "边关", "经营", "商", "异能")),
        ("年代·怀旧（物件与时间式）", ("年代", "怀旧", "唱片", "磁带", "卡带", "老歌", "粤语",
                                      "电台", "结业", "告别", "旧物", "1980", "1990", "九零",
                                      "七十", "八十")),
        ("复仇·逆袭（通用爽剧骨架）", ("复仇", "逆袭", "重生", "霸总", "打脸", "豪门")),
    ]
    for name, kws in rules:
        if any(k in blob for k in kws):
            return name
    return ""


def outline_rules(restrained: bool = False) -> str:
    """分集大纲生成的结构硬约束（季级弧线 + 单集三件套 + 钩子轮换）。

    restrained=True 用于年代怀旧/文艺/音乐类：这类片子的钩子是「留白 + 一个没做完的动作」，
    套用爽剧的耳光/血人抬头那一套会直接把题材写崩（P22 实测：怀旧片被写成悬疑怪谈）。
    """
    if restrained:
        return (
            "结构硬约束（情感/年代向，不套爽剧骨架）：\n"
            "1. 全剧按「同一空间 + 同一物件」的重复推进，每一集只让这段关系往前走一小步"
            "（差一点说出口、差一点放下去、差一点认出来）；\n"
            "2. 冲突来自时间与错过，不来自反派：不要凭空加恶人、加事故、加绝症、加黑帮；\n"
            "3. 集尾钩子用「克制式」——停在一个动作的中途（磁带按下播放键的手停在半空 / "
            "门口的风铃响了但人没进来 / 歌词唱到一半断了），禁止耳光、血人、撕合同这类爆点；\n"
            "4. hook 字段写成「停在半空的那一帧」（谁做了什么/看见了什么），不要写概括；\n"
            "5. 关键道具（磁带/唱片/歌）必须在每一集都出现或被提到，最后一次出现要承担结局；\n"
            "6. 台词总量控制在每集 6 句以内，其余交给画面、环境音与那首歌。"
        )
    return (
        "结构硬约束（爆款短剧反向解析）：\n"
        "1. 全剧按题材五幕弧线拆分集，每幕 5~10 集；幕末那一集的钩子必须比上一幕更大"
        "（新势力/新真相/新代价），否则观众会在幕间流失；\n"
        "2. 每一集只解决一个具体矛盾（有明确对手、明确诉求、明确代价），"
        "同时完成三件套：至少一个新冲突 + 一处旧伏笔回收 + 一个情绪爆点；\n"
        "3. 集尾钩子四型轮换，连续两集不得同型：冲突前置（耳光/摔合同/撕单）｜"
        "极致反差（血人抬头笑/婚纱蹲菜市场）｜强悬念（DNA 报告落地/手机亮着倒计时）｜"
        "情绪爆发（最险，下一集第 4 秒必须接具体事件）；\n"
        "4. hook 字段写成「停在半空的那一帧」（谁做了什么/看见了什么），不要写「新的危机出现」这类概括；\n"
        "5. 关键道具与关键台词要在前 3 集埋下、后文回收——回收点是留存最高的位置。"
    )


# ---------- 3. 镜头叙事任务（一镜一事） ----------
# 与 SHOT_SCHEMA.beat 互补：beat 管"这一镜在整集节奏里的位置"，
# task 管"这一镜要完成哪个具体叙事动作"——两者都不填的镜头等于凑数。
SHOT_TASKS = {
    "establish": {
        "zh": "定场", "en": "wide establishing view, spatial layout fully readable",
        "compact": "wide view, full spatial layout readable",
        "hint": "交代空间与人物站位；景别后撤，构图必须能被下一镜复用",
    },
    "reveal": {
        "zh": "揭示", "en": "the key object centered and sharply resolved, shallow depth of field",
        "compact": "key object centered, sharp detail",
        "hint": "让观众「看见」一个信息（证据/伤痕/信物），主体占画面 1/3 以上",
    },
    "action": {
        "zh": "动作", "en": "mid-action body mechanics readable, follow-through visible",
        "compact": "",   # 动作已由 subject_action 承担，不重复加词（短版 77 token 不允许注水）
        "hint": "一个完整动作回合，剪接点落在动作中段",
    },
    "reaction": {
        "zh": "反应", "en": "face fills frame, micro-expression at the instant of hearing",
        "compact": "",   # 反应已由特写 + 微表情动作承担
        "hint": "戏眼在听者脸上；关键台词后必给，微表情写到眼/眉/口角",
    },
    "insert": {
        "zh": "插入", "en": "tight insert on hands and object, texture and print legible",
        "compact": "tight insert, object detail legible",
        "hint": "手部/物件特写，前后留衔接帧，独占 1.5-3s",
    },
    "transition": {
        "zh": "过渡", "en": "movement blur carries across frame, continuous motion",
        "compact": "motion blur across frame",
        "hint": "换场专用，1-2s，别把剧情塞进过渡镜",
    },
}
TASK_SET = set(SHOT_TASKS) | {"", "none"}


def normalize_task(v: str) -> str:
    """中文/英文/空值 → 标准 task key。"""
    t = (v or "").strip().lower()
    if t in SHOT_TASKS:
        return t
    zh_map = {v["zh"]: k for k, v in SHOT_TASKS.items()}
    for zh, k in zh_map.items():
        if t == zh or zh in t:
            return k
    alias = {"定场镜": "establish", "establishing": "establish", "反应镜": "reaction",
             "reaction shot": "reaction", "insert shot": "insert", "细节": "insert",
             "动作镜": "action", "过渡镜": "transition"}
    return alias.get(t, "")


def task_tokens(task: str, mode: str = "image") -> str:
    """任务侧重词。mode=image 用 compact（短版模板 77 token 预算，action/reaction 返回空，
    因为这两类的强度由 subject_action / 特写景别本身承担）；mode=video 用完整句。"""
    k = normalize_task(task)
    if not k:
        return ""
    return SHOT_TASKS[k]["compact" if mode == "image" else "en"]


def tasks_guide() -> str:
    return "镜头叙事任务 task（每个镜头必填其一，一镜一事）：\n" + "\n".join(
        f"- {k}（{v['zh']}）：{v['hint']}" for k, v in SHOT_TASKS.items())


# ---------- 4. 跨镜持久状态账本（防漂移） ----------
# 上一镜"流血/湿透/断了胳膊/手里还攥着刀"这类状态，下一镜模型经常忘掉或画反。
# 这里把状态抽成英文短语，同场景相邻镜头自动继承，写进 continuity_guidance。
STATE_RULES = [
    (r"(流血|血迹|血污|鲜血|吐血|bleed|blood)", "blood stains on clothing and skin"),
    (r"(伤口|受伤|划伤|割伤|枪伤|箭伤|wound|injured)", "visible wound, torn clothing at the injury"),
    (r"(绷带|包扎|bandage)", "bandaged limb, white cloth wrapping"),
    (r"(湿透|淋湿|浑身是水|落汤|soaked|drenched|wet hair)", "soaked clothing, wet hair clinging to face"),
    (r"(泥|泥浆|满身土|mud)", "mud on boots and hem of clothing"),
    (r"(灰头土脸|烟尘|满脸灰|soot|ash)", "soot smudges on cheeks and collar"),
    (r"(破|撕裂|衣衫不整|torn|ripped)", "torn fabric at shoulder and hem"),
    (r"(跛|一瘸一拐|limping|hobbl)", "limping stance, weight shifted to one leg"),
    (r"(跪|跪倒|kneel)", "kneeling on the ground, torso low"),
    (r"(倒地|倒在地上|瘫|collapsed|on the floor)", "lying on the floor, body slack"),
    (r"(手持|紧握|攥着|握着|holding|clutching|grip)", ""),  # 持物需带宾语，见 _holding_state
    (r"(哭|泪|泪流|tears|weeping)", "tear tracks on cheeks, reddened eyes"),
]
_HOLD_RE = re.compile(r"(?:紧握|攥着|握着|手持|holding|clutching|gripping)\s*"
                      r"(?:着|the|a|an)?\s*([A-Za-z][A-Za-z \-]{2,24}|[\u4e00-\u9fa5]{2,6})")


def _holding_state(text: str) -> str:
    m = _HOLD_RE.search(text or "")
    if not m:
        return ""
    obj = m.group(1).strip()
    if not re.search(r"[A-Za-z]", obj):
        return ""  # 中文宾语不直接进英文 token（会变噪声），交给道具槽位处理
    return f"still holding {obj} in hand"


def _flat(v) -> str:
    """把 str / list / dict / None 统一压成一段文本（拆解期 props 是 list，重组装期是 str）。"""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return " ".join(_flat(i) for i in v)
    if isinstance(v, dict):
        return " ".join(_flat(i) for i in v.values())
    return str(v)


def extract_states(*texts) -> list[str]:
    """从动作/道具描述里抽持久状态（英文短语），去重保序。"""
    blob = " ".join(_flat(t) for t in texts)
    out: list[str] = []
    for pat, phrase in STATE_RULES:
        if phrase and re.search(pat, blob, re.I) and phrase not in out:
            out.append(phrase)
    hold = _holding_state(blob)
    if hold and hold not in out:
        out.append(hold)
    return out[:4]


def inherit_states(shots: list[dict]) -> None:
    """就地给每个镜头写 state_out / carried_state（同场景相邻继承）。"""
    prev = None
    for sh in shots:
        own = extract_states(sh.get("action", ""), sh.get("props", ""),
                             sh.get("blocking", ""), sh.get("state", ""))
        sh["state_out"] = own
        carried: list[str] = []
        if prev is not None and prev.get("scene_name") == sh.get("scene_name") and prev.get("state_out"):
            for st in prev["state_out"]:
                if st not in own:  # 本镜没显式改掉，就继承
                    carried.append(st)
        sh["carried_state"] = carried[:3]
        prev = sh
