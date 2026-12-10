"""特效的**模型侧**词库（#197）。

背景：本工程的特效原本走两条腿——
  ① 程序层（fx_engine 逐帧合成雨雾雷火光、impact 顿帧闪白震屏、contact 下沉回弹、
     lens_flare 叠 ghost、light_fx 去闪烁）；
  ② 提示词层（vfx_vocab 的 image/video 编排词）。
用户 2026-12-10 的口径是「特效部分也通过模型直接生成，不再使用程序代码生成」，
于是 ① 里"造一个画面上不存在的效果"的那部分全部停用（`fx.model_only=True`），
特效改由扩散模型按提示词画。

停用后暴露一个缺口：lens_flare / 粒子 / 接触动力学 / 冲击这几类，此前**只有**
程序实现，提示词里根本没有对应说法（lens_flare.py 的注释甚至写着"模型画不出来，
只能程序叠"）。这个模块就是补上那一层——把用户点名的影视特效能力翻成 Wan/H3
能听懂、能画出来的可见结果描述。

写作口径（沿用 vfx_vocab 的原则）：
- 只说"镜头里看得见什么"，不写"系统/图层/参数"这种引擎话术；
- 特效必须与画面里的实体发生关系（光照到脸上、灰落在肩上），否则出来是贴纸感；
- 每条都短，因为视频提示词预算紧（短线版要压进 77 token），检测不到就不加。

注意：这里**只影响提示词**。停用程序层不会让画面变差——因为它本来就不该在
室内下雨（见 weather_gate），也不该替模型编造光源。
"""
from __future__ import annotations

# 每类特效的触发词（短语级，防误中）。中文为主，兼容拆解可能给出的英文。
_FX_WORDS: dict[str, tuple[str, ...]] = {
    "flare": (
        "光晕", "炫光", "耀斑", "逆光", "强光直射", "镜头光", "光斑", "光剑",
        "lens flare", "flare", "anamorphic", "backlit", "backlight", "glare",
        "sunburst", "light streak",
    ),
    "particles": (
        "粒子", "浮尘", "尘埃", "飞灰", "余烬", "火星", "萤火", "光尘", "飘絮",
        "particle", "particles", "dust motes", "embers", "sparks", "ash drifting",
        "fireflies", "floating dust",
    ),
    "contact": (
        "抓握", "抓住", "握住", "攥", "按上", "推开", "推门", "掀开", "掀盖",
        "落座", "坐下", "踩下", "踏", "拍上", "拍在", "扶住", "撞上", "靠上",
        "grab", "grabs", "grips", "grasps", "pushes open", "lifts the lid",
        "sits down", "steps on", "presses his hand", "leans against",
    ),
    "impact": (
        "重击", "命中", "砸中", "砸向", "撞上", "撞在", "撞击", "击飞", "倒地",
        "一拳", "一脚", "爆开", "轰然", "震屏", "震动",
        "punches", "strikes him", "slams into", "impact", "the blow lands",
        "knocked back", "crashes into",
    ),
}

# 匹配前先剪掉的"看着像动作其实不是"的词。踩过的坑：
# `震惊` 里含 `震`，把 s12-s16 一串"看纸条后震惊抬头"的静态镜全判成了冲击镜，
# 于是每条提示词都被塞进"frame kicks / debris blasts away"，读纸条的镜开始抖。
_DECOY = ("震惊", "震撼", "震住", "震慑", "雷震", "震动人心", "巨响震动")

# 模型侧表达。顺序即优先级（预算只够一条时给最显眼的那个）。
# 长度刻意压在 12–16 词：视频提示词主线要讲故事，特效词只是修饰，
# 一镜塞 30 词的话叙事会被挤掉（实测 clean_video_prompt 会把超长段整段砍）。
FX_PROMPT: dict[str, str] = {
    "flare": (
        "a hot light blooms on the lens: thin anamorphic streak, faint diagonal "
        "ghost reflections, soft veiling glare"
    ),
    "particles": (
        "fine dust and sparks drift through the light at different depths, settling slowly"
    ),
    "contact": (
        "weight sinks into the surface at the touch, cloth compresses, a small recoil "
        "settles after"
    ),
    "impact": (
        "the hit lands: one held beat on impact, frame kicks, dust blasts outward and settles"
    ),
}

# 全局约束：光影连续性。不属于"某个镜的特效"，而是每一镜都该有的稳定性要求。
LIGHT_CONTINUITY = (
    "lighting stays continuous through the shot: same key direction, same exposure, "
    "same white balance, no flicker and no brightness pumping"
)

# 一次最多注入几条（视频提示词预算紧张，堆多了模型只会糊）
_MAX = 2


def _blob(shot) -> str:
    keys = ("vfx_type", "vfx_note", "flare", "light", "atmosphere", "sfx",
            "subject_action", "blocking", "state", "action")
    txt = " ".join(str(getattr(shot, k, "") or "") for k in keys).lower()
    for d in _DECOY:
        txt = txt.replace(d, "　")
    return txt


def detect_fx(shot) -> list[str]:
    """这一镜需要哪些模型侧特效（按优先级排序，已封顶）。"""
    txt = _blob(shot)
    if not txt.strip():
        return []
    hits = [k for k in ("impact", "flare", "particles", "contact")
            if any(w in txt for w in _FX_WORDS[k])]
    # 冲击镜天然带接触，别两条都塞（会互相稀释，和 contact_fx 让位 impact 同因）
    if "impact" in hits and "contact" in hits:
        hits.remove("contact")
    return hits[:_MAX]


def fx_model_tokens(shot) -> str:
    """拼成可直接塞进视频提示词的一串（无命中返回空串）。"""
    hits = detect_fx(shot)
    return ", ".join(FX_PROMPT[k] for k in hits if k in FX_PROMPT)