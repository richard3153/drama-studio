"""打斗/动作提示词库（#76，#77 按社区方法论扩充）：

扩充来源（2026-11 搜索沉淀）：
- carat.im Fight Video Prompts：动作动词要具体（spinning back kick/upper-cut/grappling）、
  冲击物理（shockwaves on contact/distorted air/momentum shift）、环境互动
  （sparks flying/shattering glass/cracking concrete）
- faxianai Istanbul Noir Fight：因果链硬规则 wind-up → strike path → contact →
  body reaction → shift in center of gravity；禁假打（no fake hits/no reactions
  without contact/no weightless flying）
- awesomevideoprompts Parametric Fight：IMPACT=2-frame hold + brightness spike +
  micro shake；MOTION=hair/fabric 二级延迟；RHYTHM=快交换+micro pauses+1-2 个
  slow-motion beats；HERO MOMENT=慢入→狠击→短暂定格→强剪影
- 设计要点：
- 打击（strike）：重量感三要素——发力预判（weight shifted into the strike）→
  命中反馈（visible impact and recoil）→ 受击响应（staggers back）。
  I2V 只认"运动因果链"，单给"激烈打斗"只会出慢动作挥手。
- 追逐（chase）：动量词（momentum follow-through）+ 变向（direction changes）。
- 与 MOTION_STABILITY 兼容：no jitter 是全局约束，impact shake 是命中瞬间的
  具体事件词——具体词覆盖泛化词，实测不冲突。
- 平台安全：负面词挡 excessive gore / blood splatter（红果审核红线）+ 假打/无重力飞。
"""
from __future__ import annotations

# 关键词表：刻意不用单字（"打"会误中 打电话/打听），全部用动作短语级词
_STRIKE_WORDS = (
    "挥拳", "出拳", "一拳", "拳头", "打斗", "打架", "搏斗", "格斗", "扭打",
    "推搡", "耳光", "掌掴", "扇向", "踢向", "一脚踢", "踹", "肘击", "膝撞",
    "摔向", "摔倒", "撞飞", "撞向", "击中", "命中", "挡开", "格挡", "挥刀",
    "拔刀", "刀光", "刺向", "捅向", "开枪", "枪声", "枪口", "射击", "中弹",
    "瞄准", "上膛", "勒住", "掐住", "拽住衣", "扑向",
    "拔剑", "出鞘", "挥剑", "劈下", "劈向", "劈开", "斩下", "斩向", "挑开",
    "格开", "剑光", "横扫",
    "punch", "kicks", "kick ", "slap", "fight", "combat", "brawl", "wrestle",
    "slash", "stab", "shoot",
    "firearm", "struck", "strikes", "impact of the",
    # 【#339】`explode` / `explosion` 也删：P20 s11 的动作节拍是
    # 「石壁裂缝里绿光 outward 爆开」（"emerald green light explodes outward
    #  from crack center"），一个特效动词就把整镜判成打斗，视频里塞进
    # "weight shifted into the strike"，成片变成蹲马步出掌打闪电。
    # 真爆炸镜仍会命中 撞飞 / 冲击 / blasts / debris 等词。
    "elbow strike", "knee strike", "tackle", "chokes",
    # 【#339】裸 `sword` / `blade` / `knife` 从表里删掉。P20 实测：s1 的动作是
    # 「沈砚按住断剑剑柄」（"presses on the broken water ancient sword hilt"），
    # 一个道具名词 `sword` 就被判成打斗镜，于是视频提示词里塞进
    # "dynamic mid-strike action pose / weight shifted into the strike /
    #  clenched fists / cloth and hair whipping"，i2v 后 1.5 秒自己演了一段
    # 挥剑加剑光的打戏——首帧是"手捏残片"的近景，画面直接被换成别的内容。
    # 刀剑是玄幻题材的常见道具（几乎每镜都有 sword），必须只认"挥击/命中"的
    # 动作短语，不能认刀剑这个名词本身。同理删掉 `gun ` / `gun,`（长枪/枪械
    # 道具名一样会误中；真开枪会命中 shoot / gunshot）。
    "gunshot", "draws the sword", "draws his sword", "draws her sword",
    "unsheathes", "sword slash", "slashes", "slices", "hacks at",
    "thrusts the blade", "strikes with the blade", "sword swing",
    # 【#203b】泛动词收窄：原来这里写的是裸词 "grabs" / "swings" / "spin"。
    # 现场 P9 s3「陈默抓起登记簿撕下一页」的英文是 "Chen Mo grabs the death
    # registration book nearby"，一个 "grabs" 就让整镜被判成打斗，提示词里多出
    # "wind-up then strike path then contact" "debris kick up around the feet"；
    # 而接触动力学那句 "the pushed object swings on its hinge" 里的 "swings"
    # 也会重复触发。抓取类动词（grab/hold/grip）是"拿东西"不是"打人"，
    # 摆动类必须带受击对象才算挥击。
    "fist", "swings at", "swing at", "swung at", "swings a", "punches",
    "uppercut", "haymaker",
    "left hook", "right hook", "straight punch", "spinning back kick",
    "side kick", "low kick", "clinch",
    "wrist control", "jabs",
)
_CHASE_WORDS = (
    "追逐", "追赶", "奔逃", "逃跑", "逃向", "夺路", "闪避", "躲开", "扑倒",
    "追向", "猛冲", "冲向", "跃过", "翻越",
    "chase", "chasing", "flee", "runs from", "running from", "sprint",
    "dodge", "dives", "leaps over", "sprints", "rushes toward",
)


def _as_text(v) -> str:
    """LLM 拆解出来的字段并不总是字符串：`sfx` 实测给过 ["雨声", "电流声"] 这样的
    list，直接 join 会抛 `TypeError: sequence item 3: expected str instance, list
    found`，整个拆解任务在 0.95 进度崩掉（前面 90% 的算力全废）。这里统一收口。"""
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple, set)):
        return " ".join(_as_text(x) for x in v if x is not None)
    if isinstance(v, dict):
        return " ".join(_as_text(x) for x in v.values() if x is not None)
    return str(v)


# 冲击瞬间词（#173 Impact Design 的触发判据）：只认"有物理接触的那一下"，
# 与打斗编排（strike）分开——急刹、撞座椅、刀锋抵喉都不是打斗，但都有冲击帧。
# 刻意避开泛词（"刹车"会中所有公交镜、"刀"会中"一刀纸"），一律用动作短语。
# 分两档：「撞/砸/刺」是硬冲击（闪白+震屏+拉伸）；「抵住/掐住」是持续压迫，
# 只有震屏——给"指尖抵住镜面"上闪白会把恐怖感闪没了。
_IMPACT_HARD = (
    "撞击", "撞上", "撞在", "撞到", "撞向", "猛地撞", "撞飞", "急刹", "踩下刹车",
    "一脚刹车", "颠簸", "摔在", "摔向", "砸向", "砸在", "重重砸",
    "刺向", "捅向", "重击", "击打", "击中", "命中", "一拳", "耳光", "掌掴",
    "扇向", "肘击", "膝撞", "撞破", "撞开", "拍在", "拍向",
    "匕首", "刀锋", "刀刃", "刀尖", "刀口", "尖刀", "挥刀",
    "crash", "crashes", "collide", "collision", "jolt", "jolts", "slam", "slams",
    "smash", "thud", "impact", "shudders", "buckles", "sparks fly",
)
_IMPACT_SOFT = (
    "抵住", "顶住", "抵着", "掐住", "勒住", "扼住", "按住", "抓住衣领",
)


def detect_impact(*texts) -> str:
    """这一镜有没有"物理冲击的那一下"。
    返回 '' / 'hard'（硬接触：闪白+震屏+拉伸）/ 'soft'（持续压迫：只震屏）。
    判据只吃画面描述（动作、走位），**不吃 sfx**——音效里的"车门撞击声"
    是环境声，画面里并没有那一下，实测会把普通说话镜误判成冲击镜。"""
    blob = " ".join(_as_text(t) for t in texts).lower()
    if not blob.strip():
        return ""
    if any(w in blob for w in _IMPACT_HARD):
        return "hard"
    if any(w in blob for w in _IMPACT_SOFT):
        return "soft"
    return ""


def detect_action(*texts) -> str:
    """动作镜识别：命中打击词返回 'strike'，命中追逐词返回 'chase'，否则 ''。
    打击优先（一个镜里既有打又有追，按打击编排更安全）。"""
    blob = " ".join(_as_text(t) for t in texts).lower()
    if not blob.strip():
        return ""
    if any(w in blob for w in _STRIKE_WORDS):
        return "strike"
    if any(w in blob for w in _CHASE_WORDS):
        return "chase"
    return ""


# ---------- 方言词（kind: image=静帧动态姿态 / video=动作编排 / negative=安全负面） ----------

ACTION_VOCAB = {
    "strike": {
        "image": ("dynamic mid-strike action pose, weight shifted into the strike, "
                  "clenched fists, tensed muscles, cloth and hair whipping with the motion, "
                  "rim light defining the silhouette"),
        # 动量链（因果链硬规则）：发力预判 → 运行路径 → 接触 → 受击反应 → 重心转移；
        # 冲击物理：2 帧定格+亮度尖峰+微震；环境互动：尘土/碎屑/玻璃/火花；
        # 节奏：快交换 + micro pauses + 1 个慢放重击节拍（不全程慢动作）
        "video": ("fast-paced fight choreography with clear cause and effect, "
                  "wind-up then strike path then contact, the strike lands with visible "
                  "compression at the point of contact and the opponent's body folding "
                  "around it, the opponent staggers back with weight shifting "
                  "to the trailing foot, dust and debris kick up around the feet, "
                  "cloth and hair react a beat behind the body, "
                  "one short slow-motion beat on the heaviest blow, "
                  "follow-through after each strike"),
        "negative": ("frozen static pose, sluggish slow motion, excessive gore, "
                     "blood splatter, weightless floating motion, fake no-contact swings"),
    },
    "chase": {
        "image": ("dynamic running action pose, body leaning into motion, "
                  "momentum clearly visible, cloth and hair trailing behind"),
        "video": ("fast-paced chase choreography, rapid direction changes, "
                  "obstacles vaulted mid-stride, momentum follow-through, "
                  "urgent breathless pacing, splashes and grit kicked up by each step"),
        "negative": ("frozen static pose, sluggish slow motion, excessive gore, "
                     "blood splatter, weightless floating motion"),
    },
}


def action_tokens(level: str, kind: str) -> str:
    return ACTION_VOCAB.get(level, {}).get(kind, "")
