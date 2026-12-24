"""#372 官方 H3 镜头语言 embeddings（minimaxh3_*）注入。

ComfyUI 侧原理：`MiniMaxH3Tokenizer` 继承 `SD1Tokenizer/SDTTokenizer`，
`clip.tokenize()` 里会解析 `embedding:<文件名>`（sd1_clip.py 的 embedding_identifier），
所以提示词里写 `embedding:minimaxh3_dark_magic` 就能触发那一整套母题
（运镜 + 特效 + 光照），不需要在提示词里堆几十个形容词。

官方仓库随权重发了 10 个（已全部在本机 models/embeddings）：

    art_is_explosion / blooming_flowers / bullet_time / dark_magic / fire_breath /
    four_seasons / kiss_camera / spiral_ascent / storm_magic / truman_show

设计取舍
--------
* **按镜头内容命中才挂**：embedding 是"母题"，不是风格锁。挂在没有对应内容的
  镜头上等于给模型一条错误指令（用户口径：正向提示词不能写"不存在的东西"）。
* 最多 2 个：两个以上的母题会互相抢注意力，实测容易两头都不像。
* 只在 H3 系生效：Wan / LTX 的文本编码器不认这个语法，写进去就是一堆脏 token。
* 挂错的代价只有"没效果"，不会把画面画错 —— 所以默认 auto 打开。
"""

from __future__ import annotations

import logging

from .. import settings as app_settings

logger = logging.getLogger(__name__)

# 顺序 = 优先级（同一个镜头命中多个时取前面的）
PRESETS: list[tuple[str, tuple[str, ...]]] = [
    ("art_is_explosion", ("explosion", "explode", "blast", "detonat", "shatter",
                          "冲击波", "爆炸", "炸裂", "崩碎", "气浪")),
    ("storm_magic", ("lightning", "thunder", "thunderbolt", "storm", "hurricane",
                     "雷劫", "天雷", "闪电", "雷电", "风暴", "飓风")),
    ("dark_magic", ("dark magic", "black magic", "curse", "demonic", "black mist",
                    "黑魔法", "魔气", "邪术", "诅咒", "咒术", "咒印", "阴煞", "鬼气", "魔雾")),
    ("fire_breath", ("fireball", "flame", "blazing", "burning", "on fire", "inferno",
                     "火焰", "火球", "火舌", "烈焰", "焚", "燃烧")),
    ("spiral_ascent", ("spiral", "ascending", "soaring", "levitat",
                       "螺旋", "升空", "腾空", "冲天", "盘旋上升")),
    ("bullet_time", ("bullet time", "time freeze", "frozen in time", "slow motion",
                     "子弹时间", "时间凝滞", "时间定格", "画面定格", "凝滞")),
    ("blooming_flowers", ("petal", "blossom", "blooming flower", "flower rain",
                          "花瓣", "花开", "花雨", "落花", "飘落")),
    ("four_seasons", ("four seasons", "season", "spring to winter",
                      "四季", "春夏秋冬", "时光流转")),
    ("truman_show", ("look up at the sky", "sky dome", "heavens above", "canopy of sky",
                     "仰望", "天幕", "苍穹", "望天")),
    ("kiss_camera", ("kiss", "embrace", "hug", "亲吻", "拥抱", "相拥")),
]

ENABLED = "embedding:"


def enabled() -> bool:
    return (app_settings.get("models", "h3_embeds") or "auto").strip().lower() not in (
        "off", "0", "false", "no")


def match(text: str, limit: int = 2) -> list[str]:
    """从镜头文本里挑出命中的母题（按优先级，最多 limit 个）。"""
    low = (text or "").lower()
    if not low:
        return []
    hits: list[str] = []
    for name, keys in PRESETS:
        if len(hits) >= limit:
            break
        if any(k.lower() in low for k in keys):
            hits.append(name)
    return hits


def inject(prompt: str, text: str, limit: int = 2) -> tuple[str, list[str]]:
    """把命中的 embedding 追加到提示词尾部；返回 (新提示词, 命中列表)。

    幂等：提示词里已经有同名 token 就不再重复挂。
    """
    if not enabled() or not prompt:
        return prompt, []
    hits = [h for h in match(f"{text}\n{prompt}", limit) if ENABLED + "minimaxh3_" + h not in prompt]
    if not hits:
        return prompt, []
    tokens = ", ".join(f"{ENABLED}minimaxh3_{h}" for h in hits)
    return f"{prompt.rstrip().rstrip(',')}, {tokens}", hits