"""提示词长度预算：估算 token、按优先级切成「第一段 + 续段」。

【为什么要这个东西】2026-12-29 用户口径：**遇到模型提示词文本上限，要在新的里面自动续写**。
三处上限各有各的表现，这里只解决"生图提示词"这一处：

- Qwen-Image 的文本编码器（`TextEncodeQwenImage21` / `...EditPlus`）对 `prompt` 有内部截断，
  超出的后半段**静默丢掉**，日志里没有任何痕迹。首帧提示词现在动辄 700–900 字符
  （画风锁 + 景别 + 动作 + 场景 + 站位 + 手部 + 光线 + 质感 + 否定清理），
  断在半句上时模型读到的是残词，等于没写。
- 光靠"压缩"是丢信息。这里的做法是**切段续写**：前段照常进第 1 个编码器，
  超出部分进第 2 个编码器，两个条件在 `ConditioningConcat` 里拼起来
  （本机 ComfyUI 有该节点，2026-12-29 `/object_info/ConditioningConcat` 实测存在）。

口径（与提示词写作顺序一致）：**画风 → 景别 → 主体动作 → 场景**必须留在前段；
站位 / 手部 / 光线 / 质感 / 兜底约束这些"补充说明"放续段——它们丢在半句上影响最小。
"""
from __future__ import annotations

import re

from . import settings as app_settings

_CJK = re.compile(r"[\u4e00-\u9fff]")
_WORD = re.compile(r"[A-Za-z][A-Za-z0-9'\-]*")
_DIGIT = re.compile(r"[0-9]")
_PUNCT = re.compile(r"[,.;:!?()\[\]{}\"'/，。；：！？、]")


def est_tokens(text: str) -> int:
    """粗估 token 数（Qwen2.5 系 BPE 的经验值，误差约 ±15%）。

    中文 0.75 token/字、英文 1.35 token/词、标点 0.4——够用来判"有没有超"，
    不需要精确（精确要跑 tokenizer，那会把 numpy/tokenizers 拖进热路径）。

    【2026-12-29 首次实测后调高】原口径中文 0.75 + 数字按 1.35/词，在"编号+短句"
    这种混排材料上**低估了约 30%**：5321 字的名册估 2646，实际 ~4200，结果
    分段没触发、请求被 Ollama 直接 400 打回（`input length exceeds context length`）。
    现在：中文 0.95/字（逐字基本一个 token）、数字 1.0/位（数字串分得很碎）、
    中英文标点一起算 0.4。宁可高估一点——高估只是多切一段，低估是整条请求失败。
    """
    t = text or ""
    if not t:
        return 0
    cjk = len(_CJK.findall(t))
    words = len(_WORD.findall(t))
    digits = len(_DIGIT.findall(t))
    punct = len(_PUNCT.findall(t))
    return int(cjk * 0.95 + words * 1.35 + digits * 1.0 + punct * 0.4) + 1


def budget(group: str = "img", key: str = "prompt_token_budget", default: int = 512) -> int:
    try:
        v = app_settings.get(group, key, default)
        return max(64, int(v))
    except Exception:
        return default


def _clauses(text: str) -> list[str]:
    """按逗号切子句；括号里的逗号不切（`(a, b)` 这种模型参数写法要保住）。"""
    out, buf, depth = [], [], 0
    for ch in text:
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            out.append("".join(buf).strip())
            buf = []
            continue
        buf.append(ch)
    if buf:
        out.append("".join(buf).strip())
    return [c for c in out if c]


def split_prompt(text: str, limit: int | None = None,
                 head_ratio: float = 0.78) -> tuple[str, str]:
    """把超预算的提示词切成 (前段, 续段)。没超预算时续段为空串。

    `head_ratio`：前段最多用到预算的这个比例就切——留一点余量给编码器自己的
    BOS/模板 token（实测留 20% 左右最稳，切太满还是会被截）。
    """
    t = (text or "").strip()
    if not t:
        return "", ""
    lim = limit if limit is not None else budget()
    total = est_tokens(t)
    if total <= lim:
        return t, ""
    head_budget = max(32, int(lim * head_ratio))
    head: list[str] = []
    used = 0
    tail: list[str] = []
    for cl in _clauses(t):
        w = est_tokens(cl)
        if not tail and used + w <= head_budget:
            head.append(cl)
            used += w
        else:
            tail.append(cl)
    # 极端情况：第一句就超预算 —— 至少留一句，不然前段是空的
    if not head and tail:
        head = [tail.pop(0)]
    return ", ".join(head), ", ".join(tail)


def note(text_head: str, text_tail: str, limit: int | None = None) -> str:
    lim = limit if limit is not None else budget()
    return (f"预算 {lim} token / 前段 {est_tokens(text_head)}"
            f" / 续段 {est_tokens(text_tail)}")