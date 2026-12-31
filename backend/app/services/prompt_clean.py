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


# 【2026-12-05】视频提示词专用剥离规则（图像侧不适用，故不放进 dedupe_prompt）。
# 现场：ep1 s10（两黑衣人进病房）的 video_prompt 里混进了三段"别镜/别用途"的文本，
# H3 全部照做，4 秒里演成了完全不同的画面：
#   1. `continuous scene from the previous shot (doctor forces wide grin, eyes glow
#      faintly with unnatural)` —— 这是上一镜 s9 的摘要，被拼进本镜视频提示词，
#      结果本镜真长出"两个医生咧嘴笑 + 眼睛发光"（1.5s 抽帧实拍如此）；
#   2. `blocking: doctor standing, nurse looking angry, door opening slowly` ——
#      blocking 是首帧构图用的静态调度，与本镜 action beats 冲突，且点名的 doctor
#      根本不在 characters_json（["林越","护士","黑衣人 A"]）里，等于凭空生成角色；
#   3. `cinematic film still` —— 静帧词，会把手持跟拍按成定格。
# 另加一条正向兜底：H3 走 BasicGuider（cfg=1 无负面输入），"淡黑/切场景"只能靠
# 正向词压住——实测 s10 末段整段 fade to black（3.0s 抽帧全黑）。
_VID_STRIP = (
    re.compile(r"^\s*continuous scene from the previous shot\b.*$", re.I | re.S),
    re.compile(r"^\s*match cut from previous shot\s*$", re.I),
    re.compile(r"^\s*same composition geometry and subject scale\s*$", re.I),
    re.compile(r"^\s*composition settles on the match point\s*$", re.I),
    re.compile(r"^\s*subject scale and position locked\s*$", re.I),
    # 括号摘要被逗号切断后的残段（"eyes glow faintly with unnatural)"），
    # 只认"短段 + 无冒号 + 以右括号收尾"，避免误伤 "framed from the waist up)"
    re.compile(r"^(?![^:]*:)[^(]{0,60}\)\s*$", re.I),
)
# 跨逗号的整段括号摘要：必须在切段之前整串清掉，否则只会删掉左半边
_VID_PREV_PAREN = re.compile(
    r"continuous scene from the previous shot\s*\([^)]*\)?", re.I | re.S)
# `blocking: ...` 一直吃到下一个 `key:` 标记（character movement / camera / action beats …）
_VID_BLOCKING = re.compile(
    r"blocking\s*:\s*.*?(?=,\s*(?:character movement|camera|action beats|light|composition|"
    r"screen direction|continuity)\s*:|$)", re.I | re.S)
_VID_TAIL = ("one continuous take, no cut, no scene change, no fade to black, "
             "fully lit throughout, consistent character identity and costume")
# 【2026-12-05 第二轮】`camera:` 段里的"快"词会把 4 步蒸馏视频模型推成整屏拖影。
# 现场：s10 首尾帧已经同源（门口三人 → 门口三人），但 1.5s/2.6s 两帧是
# "两个西装男手持文件夹以冲刺速度冲向镜头 + 红蓝霓虹横拖"，护士和病房整段消失。
# 原因在 camera 段 `handheld follow with subtle drift to the left fast` + 场景里的
# axial 夜景词：H3 把 "fast" 直接理解成镜头高速横移，于是整屏双向拉伸。
# 处理：只改 `camera:` 段内的速度词（动作 beats 里的 briskly 不动——那是角色动作），
# 并把 "anamorphic lens flare" 这类光效拉丝词在视频侧去掉（图像侧保留）。
_VID_CAMERA = re.compile(
    r"^(\s*camera\s*:\s*)(.*?)(?=,\s*(?:framed as|framed from|framing|body language|single|"
    r"action beats|character movement|light|composition|screen direction|continuity)\s*:|$)",
    re.I | re.S)
_SPEED_SOFT = re.compile(r"\b(fast|rapid|quick|quickly|whip|snap|sharp|sudden|extreme)\b", re.I)
_VID_LENS = re.compile(r"\banamorphic lens flare\b,?\s*", re.I)


def _soften_camera(seg: str) -> str:
    """"camera: handheld follow ... fast" → "... steadily"，并压掉重复的 drift 修饰。"""
    m = _VID_CAMERA.match(seg)
    if not m:
        return seg
    body = m.group(2)
    if not _SPEED_SOFT.search(body):
        return seg
    # 【#418】甩镜 / 横向甩移 / 低位前冲 / 俯冲 / 快速拉远 这些运镜的语义**就是快**：
    # 软化会把 "whip pan" 改写成 "steady pan"（正好相反），用户在运镜图里学到的
    # "快速切换、短暂运动模糊"整段作废。这些锚点跳过软化。
    from . import camera_library as _camlib
    if _camlib.is_fast_seg(body):
        return seg
    body = _SPEED_SOFT.sub("steady", body)
    body = re.sub(r"\bsteady\s+steady\b", "steady", body, flags=re.I)
    return f"{m.group(1)}{body.strip().rstrip(',')}"


# 【2026-12-05 第三轮】有首帧时，i2v 不需要再"描述画面"——画面已经有了。
# 实测（s10）：把上一镜摘要/blocking/快运镜都剥干净后，中段仍然跑成"夜景病房"，
# 因为提示词里还写着 `foreground:bed with monitors;midground:nurse standing;
# background:window showing city lights` + `urban night`，而首帧是白天的走廊门口。
# H3 只能按文字重画背景，于是 1.5s 起窗景/病床/夜色全被"补"进画面，护士被挤掉。
# 处理：有首帧时剥掉"三层构图"与"时段"这两类**静态且与首帧强冲突**的描述，
# 只留 风格 / 氛围 / 动作 beats / 运镜 —— 这才是 i2v 该吃的形态。
_VID_STATIC = re.compile(r"^\s*(foreground|midground|background)\s*:", re.I)
_VID_TOD = re.compile(
    r"^\s*(urban night|city night|night|nighttime|daytime|day|dusk|dawn|noon|midnight|"
    r"evening|morning|sunset|sunrise|golden hour)\s*$", re.I)


def clean_video_prompt(text: str, *, max_len: int = 0, has_first_frame: bool = False) -> str:
    """视频提示词收口：剥别镜摘要/blocking/静帧词/快运镜 + 去重 + 补"不切不黑"约束。

    has_first_frame=True（i2v 双帧）时再剥掉"三层构图"与"时段"描述——画面已由首帧给定，
    文字再描述一次只会把背景重画成另一套（s10 实拍：白天走廊 → 夜景病房）。
    max_len>0 时按逗号边界截断（不切半句）。
    """
    p = str(text or "")
    p = _VID_PREV_PAREN.sub("", p)
    p = _VID_BLOCKING.sub("", p)
    p = _VID_LENS.sub("", p)
    p = p.replace("cinematic film still", "cinematic shot").replace("film still", "cinematic shot")
    segs = [s for s in p.split(",")]
    kept = []
    for seg in segs:
        seg = _soften_camera(seg)
        if any(r.match(seg.strip()) for r in _VID_STRIP):
            continue
        if has_first_frame and (_VID_STATIC.match(seg) or _VID_TOD.match(seg)):
            continue
        kept.append(seg)
    p = dedupe_prompt(",".join(kept))
    # 幂等：已带收尾约束就不再加（否则二次清洗会叠出重复段）
    if "one continuous take" not in p.lower():
        p = ", ".join(x for x in (p, _VID_TAIL) if x)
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