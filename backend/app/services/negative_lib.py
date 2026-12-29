# -*- coding: utf-8 -*-
"""负面提示词库（#294）。

依据用户给的《Stable Diffusion 负面提示词完全指南》四条硬规矩落地：
1. 通用底板固定，按题材追加，不每次从零拼；
2. 宁准勿多——日常 15–35 个有效词，难题材（手部/多人）可到 40+，分组迭代；
3. 正负不许打架：正向写「动漫/赛璐璐」就不许在负向里压 "cartoon"，反之亦然；
   纸面/牌面要显示中文的镜头不许压 "text/letters"（由调用方 allow_text 决定）；
4. 固定 seed/模型/步数/CFG，每次只动一小段——所以这里把词表拆成
   底板 / 风格族 / 镜型三层，改哪层一目了然。

**注意（本项目的硬约束）**：Qwen 图像通道的负向节点是同一节点上的
`negative_prompt` 输入，但模板 KSampler 的 cfg 原来是 1.0 —— cfg=1 时负向不参与
计算，等于写什么都没用。所以本模块只在 `cfg > 1` 时才有意义（见 shot_service
里 `QWEN_CFG`，默认 2.5）。
"""
from __future__ import annotations

# ── 第一层：通用底板（文章里那份可长期复用模板的精简版，~19 词）──────────────
BASE = (
    "lowres, blurry, jpeg artifacts, worst quality, deformed, bad anatomy, "
    "bad hands, extra fingers, missing fingers, fused fingers, mutated hands, "
    "poorly drawn face, watermark, signature, logo, oversaturated, duplicate"
)

# ── 第二层：风格族（每族只压"串味"那几项，禁正负冲突）──────────────────────
FAMILY = {
    "anime": "photorealistic, real photo, 3d render, sketchy lines, muddy colors",
    "photo": "plastic skin, waxy skin, doll-like, airbrushed, cgi look",
    "3d": "photographic realism, live-action photo, flat 2d shading, cel banding",
    "paint": "photographic realism, muddy colors, airbrushed gloss",
}

# ── 第三层：镜型（哪类画面容易坏在哪，就只补那几项）────────────────────────
KIND = {
    # 手/指/掌/腕/拳特写
    "hand": ("extra limb, sixth finger, two thumbs, distorted knuckles, "
             "floating hand, hand growing out of the wrist at a wrong angle"),
    # 脸部特写：压"证件照化"（P14 s20/s21/s28/s29 四张脸几乎同图，都是
    # 定妆照式正面平光 + 纯色底）
    "face": ("passport photo, id photo, symmetrical frontal headshot, flat frontal face, "
             "plain flat background, studio backdrop, waxy face, melting features"),
    # 物件/道具特写（无人）
    "object": "person, people, face, hands, cluttered background, warped object, bent product",
    # 场景/空镜
    "scene": "people, person, silhouette, warped perspective, duplicate objects, "
             "melted structures, flat lighting",
    # 全景/远景
    "wide": "duplicate figures, clone crowd, warped horizon, tilted verticals",
    # 【#356】单人镜：不许凭空多出第二个人/一条不相干的胳膊
    # P22 现场：s7 特写（阿俊的肩膀 + 吉他背带）里冒出一只女性细手搭在肩上，
    # s13 画面右下凭空多出一条陌生人的牛仔裤大腿 —— 都是"单人镜被塞进第三人"。
    "solo": ("second person, another person, additional figure, unrelated person, "
             "disembodied arm, somebody else's hand, hand from off-screen, "
             "third leg, extra leg, extra torso at the frame edge, stranger in the shot"),
    # 【#388-AF】景别锁：特写/大特写镜必须压住"模型自作主张拉成中景"。
    # P27 ep15 s14/s25 连续两轮被判"要 特写，画面接近 中景"：正向里已经写了
    # `the subject fills the frame edge to edge` 与 `close-up`，Qwen 仍按半身给，
    # 因为正向里"景别"是最容易被服装/环境词稀释的一项。景别只能靠负向钉。
    "closeup": ("medium shot, waist-up framing, half body, full body, wide shot, "
                "establishing view, distant subject, small subject in frame, "
                "environmental portrait, surroundings in focus"),
    # 夜戏：压"白天灰调"与"霓虹紫跑偏"（P14 s2 灰调、s7 整片霓虹紫）
    "night": ("daylight, bright sun, blue sky, overcast grey haze, neon purple glow, "
              "magenta neon light, pink neon haze, cyberpunk neon signage"),
    # 视频
    "video": ("identity change, costume color change, location change, limb distortion, "
              "camera jump cut, flickering, morphing, warping faces, sliding feet, "
              "duplicated limbs, jittery motion"),
}

# stage → 默认镜型
STAGE_KIND = {
    "shot_first_frame": "shot",
    "shot_end_frame": "shot",
    "shot_video": "video",
    "asset_character": "face",
    "asset_scene": "scene",
    "asset_prop": "object",
}

# 与"要不要显示文字"有关的词：纸面/牌面要写字时由调用方摘掉
TEXT_WORDS = ("text", "letters", "words", "printed words", "gibberish letters",
              "signature", "logo", "caption", "subtitle", "watermark")


def _split(s: str) -> list[str]:
    return [w.strip() for w in str(s or "").split(",") if w.strip()]


def _dedup(words: list[str]) -> list[str]:
    seen, out = set(), []
    for w in words:
        k = w.lower()
        if k in seen:
            continue
        seen.add(k)
        out.append(w)
    return out


def pack(kind: str = "", family: str = "anime", extra: str = "",
         allow_text: bool = False, allow_people: bool = False,
         budget: int = 40) -> str:
    """拼一条负向：底板 + 族 + 镜型 + 额外词，去重后按预算截断。

    allow_text=True  纸面/牌面要出中文时不压 text/letters/logo
    allow_people=True 场景镜里本来就有人时不压 people/person
    """
    words = _split(BASE)
    if family in FAMILY:
        words += _split(FAMILY[family])
    if kind in KIND:
        words += _split(KIND[kind])
    if extra:
        words += _split(extra)
    # 【2026-12-30】角色原型库配套负向：把脸往"平均值"拉的词（网红脸/塑料脸/幼态）。
    # 只在会出人脸的镜型上加，物件/空景镜加这些词纯属浪费预算。
    if kind in ("face", "closeup"):
        try:
            from .cast_templates import negative_extra as _ct_neg
            words += _split(_ct_neg())
        except Exception:
            pass
    words = _dedup(words)
    if allow_text:
        low = {w.lower() for w in TEXT_WORDS}
        words = [w for w in words if w.lower() not in low]
    if allow_people:
        drop = {"people", "person", "silhouette", "face", "hands"}
        words = [w for w in words if w.lower() not in drop]
    return ", ".join(words[:budget])