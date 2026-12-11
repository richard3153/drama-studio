"""室内天气闸门（#183，2026-12-10）。

现场：项目 8 镜 1（`int_ext=内`、`vfx_type=none`）的成片里，车厢内有雨丝、湿发、
湿肩、地上的雨点。程序层并没有叠雨（fx 层被 #182 的室内判据摘掉了），雨是**模型
按提示词自己画的**——`video_prompt` 里明明写着

    heavy rain streaks visible against the light, wet hair and soaked shoulders,
    raindrops bouncing off the ground, ... through rain-streaked windows,
    steady heavy rain falls through the whole shot, raindrops splash on shoulders
    and the wet ground, damp cloth clings and drips

#182 只在 `_vfx_tokens()` 里剔了特效词库的 token，管不到镜头卡里已经写死成句的
天气描述。所以"室内不下雨"这条要落在**文本层**：生成前把户外降水/湿身词摘掉。

规则：
- 室内镜（`int_ext=内`）摘掉降水与湿身词，但**带室外语境的整句放行**（#204g）：
  车窗/车门/后视镜/玻璃上/隧道口/远处 这些位置上的雨雪，是"看得见的室外天气"，
  不是室内在下雨。用户口径（P9 s6 车门被撞开、风灌入；s22 隧道尽头红灯前的雨幕）
  明确要求保留——它们是小成本的气氛来源，删了画面反而变棚拍。
- 没有遮蔽物的室内降水（`rain falling through the whole shot`、`soaked shoulders`）
  照旧摘掉：模型分不清窗内窗外，这种写法它会直接往车厢里下。
- 判不出内外景（空值 / INT-EXT 双值）**不动**：宁可漏治一镜，也不要给室外镜
  误删雨（室外下雨是剧情本身）。
- 英文段按"删掉多少"判：一段里删完之后实词不到原来的 40%，说明整段就是天气
  描写（`rain streaks visible against the light`），整段丢掉，不留 `visible
  against the light` 这种碎片。中文段只做替换，保住人名与场景名。
- 纯文本操作，不改业务语义；摘完走 `prompt_clean.dedupe_prompt` 收尾。
"""
from __future__ import annotations

import re

# ---------- 英文：整词短语，一律删成空格 ----------
# 刻意按"多词短语"写而不是裸 `\brain\b`：裸词会把 "brain" 之类误伤，
# 也会把 "no rain"（本身就是负面意愿）删成 "no"。
_EN_PATTERNS = (
    r"\bheavy (?:rain|rainfall|showers?|downpour|precipitation)\b",
    r"\brain[- ]?streaked\b",
    r"\brain[- ]?slick(?:ed)?\b",
    r"\brain[- ]?washed\b",
    r"\brain ?(?:streaks?|drops?|droplets?|drizzle|drizzling|showers?|storm)\b",
    r"\brain(?:ing|s|fall|falling|pouring|pounding|lashing|beating)\b",
    r"\b(?:through|against|in) (?:the )?rain\b",
    r"\bdrizzle\b|\bdrizzling\b|\bdrizzly\b",
    r"\bdownpour\b|\bmonsoon\b|\btyphoon\b",
    # 【2026-12-10 #186 修】lightning 单独处理（见 _LIGHTNING_PATTERNS）：
    # 室内"窗外闪电把屏幕照成黑白"是合理叙事，一刀切会把句子删成 "by flash"。
    r"\bthunder(?:storm|ous|s)?\b",
    r"\bpuddles?\b",
    r"\bwet (?:ground|street|streets|pavement|asphalt|road|floor)\b",
    r"\bwet (?:hair|shoulders?|clothes?|clothing|jacket|coat|shirt|uniform)\b",
    r"\bsoaked (?:shoulders?|clothes?|clothing|hair|jacket|coat|shirt|uniform)\b",
    r"\bdamp (?:cloth|clothes|clothing) clings?\b",
    r"\bclings? and drips?\b",
    r"\bsplash(?:es|ing)? (?:on|off|against|across)\b",
    r"\bbouncing off (?:the )?(?:ground|floor|umbrellas?|roof)\b",
    # 【#186 修】原来是 `\bon (?:the )?(?:wet )?ground\b`，把
    # "kneeling position on ground"（跪地）也算成降水删了。只认明确"湿的地面"。
    r"\bon (?:the )?wet ground\b",
    r"\bdripping wet\b|\bsodden\b|\bdrenched\b",
    r"\bsnow(?:fall|falls|falling|flakes?|ing|y)?\b",
    r"\bblizzard\b|\bsleet\b|\bhail(?:stone|storm)?s?\b",
    r"\bflooded\b|\bflood(?:ing)?\b",
)

# 室内"全屏闪电"才删：bolt / storm / sky 里劈下来的那种。
# `lightning flash` / `lightning through the window` 保留——那是室内真实会看到的光。
_LIGHTNING_PATTERNS = (
    r"\blightning (?:bolt|bolts|storm|strikes?|striking|splits?|splitting)\b",
    r"\blightning (?:in|across) the sky\b",
    r"\blightning (?:lights? up|illuminates?) the (?:sky|room|whole)\b",
)

# ---------- 中文：命中即替换（"雨夜"保留夜色，不能整句抹掉夜景） ----------
_ZH_PATTERNS = (
    (r"暴雨|大雨|小雨|细雨|阵雨|雷雨|雨幕|雨丝|雨点|雨滴|雨水|落雨|下雨|飘雨|雨中|淋雨", ""),
    (r"雨?[丝点滴]?(?:打|落|洒|飘)在(?:车窗|窗户|窗|玻璃)上", ""),
    (r"雨夜", "夜"),
    (r"电闪雷鸣|闪电|雷电", ""),
    (r"浑身湿透|浑身湿|淋湿|湿透|湿漉漉|衣服湿", ""),
    (r"积水|水洼", ""),
    (r"雪花|飘雪|下雪|大雪|小雪", ""),
)

# 删完之后只剩这些虚词的段，整段丢掉（"the"、"visible against the light" 之类碎片）
_STOP = {
    "the", "a", "an", "of", "with", "and", "or", "in", "on", "at", "to", "from",
    "visible", "against", "through", "whole", "shot", "falls", "fall", "drips",
    "drip", "clings", "cling", "steady", "softly", "each", "every", "off",
}

# 中文虚词/方位词：一段里删完只剩这些，说明整段是天气描写的壳（"地面有""车窗上"）
_ZH_FILLER = re.compile(r"地面|地上|车窗|窗户|玻璃|窗|有|的|在|上|下|着|了|是|和|里|中|"
                        r"打|落|洒|飘|被|都|也|一片|满")

# 室内镜的负面词：模型很爱吃"湿润氛围"，正面摘干净了还得在负面挡一道
INDOOR_WEATHER_NEG = ("rain, raindrops, rain streaks, falling rain, wet hair, wet clothes, "
                      "soaked clothes, puddles, wet ground, snow, snowfall, lightning")

# 【#204g 室外语境白名单】雨雪发生在这些位置上是"看得见的室外天气"，整句放行。
# 判在**分句**粒度：一句里只要点了窗口/车门/镜面/隧道口，就不再当室内降水处理。
# 英文一律带词边界——`indoor` 的 door、`outdoor` 的 door 不能被误认成门。
_OUTDOOR_ZH = ("车窗", "窗外", "窗户", "玻璃上", "后视镜", "镜中", "镜子里",
               "车门", "门口", "车外", "室外", "外面", "车顶", "车篷",
               "隧道口", "隧道尽头", "隧道外", "洞口", "出口", "远处")
_OUTDOOR_EN = re.compile(
    r"\b(?:windows?|windshields?|windscreens?|mirrors?|rear-?view|"
    r"door(?:s|way|ways)?|outside|beyond|glass|distance|exit|mouth|tunnel)\b", re.I)

_EN_WORD = re.compile(r"[a-z']+")
_ZH_CHAR = re.compile(r"[\u4e00-\u9fff]")

# 英文段删除比例超过这个就算"整段都是天气"，整段丢
_DROP_RATIO = 0.4


def _apply(seg: str) -> tuple[str, bool]:
    """对单段做替换，返回 (新段, 是否命中)。"""
    hit = False
    t = seg
    for pat in _EN_PATTERNS:
        t2, n = re.subn(pat, " ", t, flags=re.I)
        if n:
            hit = True
            t = t2
    for pat in _LIGHTNING_PATTERNS:
        t2, n = re.subn(pat, " ", t, flags=re.I)
        if n:
            hit = True
            t = t2
    for pat, rep in _ZH_PATTERNS:
        t2, n = re.subn(pat, rep, t)
        if n:
            hit = True
            t = t2
    return t, hit


def _seg_alive(seg: str) -> bool:
    words = _EN_WORD.findall(seg.lower())
    if not words:
        # 纯中文段：剩下的字里若还有实义（"夜"、"末班车车厢"）就留，全是方位/虚词就丢
        rest = _ZH_FILLER.sub("", seg)
        return bool(_ZH_CHAR.search(rest))
    return not all(w in _STOP for w in words)


def _in_outdoor_ctx(seg: str) -> bool:
    """这句话里的天气是不是发生在窗外/车门/镜面/隧道口这类"室外可及"位置。"""
    if any(m in seg for m in _OUTDOOR_ZH):
        return True
    return bool(_OUTDOOR_EN.search(seg))


def strip_indoor_weather(text: str, keep_outdoor: bool = True) -> tuple[str, list[str]]:
    """摘掉室内镜不该有的降水/湿身词。返回 `(新文本, 命中项说明)`。

    `keep_outdoor=True`（默认）时，带室外语境的分句原样保留——见模块顶部的 #204g 口径。
    没命中时原样返回（同一对象），方便调用方判断"是否要记日志"。
    """
    if not text:
        return text or "", []
    t = str(text)
    segs = [s.strip(" .;、·") for s in re.split(r"[,;，；]", t)]
    out: list[str] = []
    hits: list[str] = []
    for seg in segs:
        if not seg:
            continue
        if keep_outdoor and _in_outdoor_ctx(seg):
            out.append(seg)     # 窗外雨 / 车门灌风 / 隧道口雨幕：保留
            continue
        new, hit = _apply(seg)
        if hit:
            hits.append(seg)
            is_en = bool(re.search(r"[a-zA-Z]", seg))
            if is_en:
                before = len(_EN_WORD.findall(seg.lower()))
                after = len([w for w in _EN_WORD.findall(new.lower()) if w not in _STOP])
                # 整段就是天气描写 → 丢，不留半句碎片
                if after == 0 or after <= max(1, int(before * _DROP_RATIO)):
                    continue
            seg = new
        seg = re.sub(r"\s{2,}", " ", seg).strip(" .;、·")
        if seg and _seg_alive(seg):
            out.append(seg)
    if not hits:
        return text, []
    joined = re.sub(r"\s{2,}", " ", ", ".join(out)).strip(" ,;、")
    try:
        from .prompt_clean import dedupe_prompt
        joined = dedupe_prompt(joined)
    except Exception:
        pass
    return joined, hits


def indoor_weather_negative(extra: str = "") -> str:
    return (INDOOR_WEATHER_NEG + (", " + extra if extra else "")) if extra else INDOOR_WEATHER_NEG