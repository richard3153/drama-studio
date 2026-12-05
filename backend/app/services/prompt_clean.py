"""提示词去重与瘦身（2026-12-05）。

现场：ep1 s10 的 video_prompt 里同一段镜头语言出现两遍——
    "... cinematic film still, movie-grade lighting, ..., natural location lighting,
     cinematic film still, shallow depth of field, teal-orange color grading, ..."
前一段来自模板的 `{{ style_lock }}`，后一段来自 `{{ vocab }}` 里
`cinematic_film` 词库的 style 组（style_vocab.py:241）——两处词是同一套。
重复 token 在 CLIP/T5 里不是"加强"，是把注意力摊薄，画面反而更飘；
同时镜内还会出现 "same location"、"4s single continuous take" 之类的重复尾缀。

这里做的是纯文本层的清理，不改任何业务语义：
1. 精确重复段（忽略大小写/标点/空白）只留第一次；
2. 已被前文包含的段（如单独的 "shallow depth of field" 前面整句已有）直接丢弃；
3. 折叠多余空白、去掉空段与悬空逗号。
"""
from __future__ import annotations

import re

_SPACE = re.compile(r"\s+")
_NORM = re.compile(r"[^a-z0-9\u4e00-\u9fff ]+")

# 短语短于这个长度不做"被包含"判定——"fast"、"4s" 这类短词出现在长句里属正常，
# 拿它做子串匹配会把该留的词整段吃掉（例如 "fast" 在 "whip-fast" 里）。
_MIN_SUBSTR = 12


def _norm(seg: str) -> str:
    return _SPACE.sub(" ", _NORM.sub(" ", seg.lower())).strip()


def dedupe_prompt(text: str, *, min_substr: int = _MIN_SUBSTR) -> str:
    """按逗号切段去重：完全重复段丢弃，长段的重复前文子串丢弃，保留原顺序与原大小写。"""
    if not text:
        return ""
    segs = [s.strip() for s in str(text).split(",")]
    out: list[str] = []
    seen: set[str] = set()
    for seg in segs:
        seg = _SPACE.sub(" ", seg).strip()
        if not seg:
            continue
        key = _norm(seg)
        if not key:
            out.append(seg)
            continue
        if key in seen:
            continue
        # 已被前文包含（例如 vocab 的 style 组整组落在 style_lock 里）
        if len(key) >= min_substr and any(key in k for k in seen):
            continue
        seen.add(key)
        out.append(seg)
    return ", ".join(out)


def clean_video_prompt(text: str, *, max_len: int = 0) -> str:
    """视频提示词收口：去重 + 掐掉尾部空白；max_len>0 时按逗号边界截断（不切半句）。"""
    p = dedupe_prompt(text)
    if max_len and len(p) > max_len:
        cut = p[:max_len]
        idx = cut.rfind(",")
        p = (cut[:idx] if idx > max_len * 0.6 else cut).rstrip(" ,")
    return p


def clean_image_prompt(text: str) -> str:
    """图片提示词收口（SDXL 77 token 预算，重复词代价更高）。"""
    return dedupe_prompt(text)


def hook_policy(vfx_type: str) -> tuple[int, str]:
    """题材 hooks 注入策略（2026-12-05）：返回 (max_hooks, hint)。

    写实镜 / 无特效镜 → 一条钩子都不给，避免"病房进门"帧被塞进背包卡片、
    升级金光、倒计时全息这类跟剧情无关的元素；有特效的镜只留与特效类型同名的
    那一条（glow→升级金光，panel→系统面板…），对不上就一条不给。
    """
    v = (vfx_type or "").strip().lower()
    if v in ("", "none", "null", "无", "空"):
        return (0, "")
    return (1, v)