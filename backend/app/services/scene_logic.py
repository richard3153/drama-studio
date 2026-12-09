"""真实场景逻辑闸门（#186）：拆解层落库前的"常识体检 + 脏数据清洗"。

## 为什么需要这一层

拆解是 LLM 写的，它不懂"物理"和"生活常识"，只会顺着剧情的语气往下编：
车厢里下雨（#183）、室内镜写"头顶露天"、夜戏写"正午烈日"、说"只有一个人"
可镜头卡里是两个角色、单镜写 9 秒……这些不是审美问题，是**事实性错误**：
观众一眼看出不对，画面再精致也废。

提示词里写规则只能降低概率（模型会漏），所以这一层是**兜底的程序闸门**：
凡是有唯一正确答案的矛盾，程序直接改；凡是需要人来判断的，只记问题不擅自改。

## 两条原则

1. **只改有唯一答案的**。室内不能下雨、夜晚不该有正午太阳——改。
   "他该不该在这里""这个动作合不合理"——不改，只报。
2. **宁可漏报，不可误伤**。判不出内外景就不动（`_indoor` 返回 None 时全部跳过），
   宁可放过一条判不出的镜，也不要把室外下雨的戏删掉。

## 规则表

| 规则 | 级别 | 说明 |
|---|---|---|
| indoor_weather | fix | 室内镜剔除降水/湿身/风沙（复用 weather_gate） |
| indoor_open_sky | fix | 室内镜剔除"露天天光"类短语 |
| night_sun | fix | 夜戏剔除正午烈日/白昼强光，换成夜色环境光 |
| day_moon | fix | 日戏剔除月光 |
| headcount_conflict | fix | "只有一个人"与人数字段冲突时按人数字段纠正 |
| duration_range | fix | 单镜时长收进 3~6 秒（用户明确口径） |
| wet_without_water | warn | 全镜无水却写"湿透"，需人判断（可能是汗） |
| paper_in_rain | warn | 室外雨中的纸类道具，纸会湿、字看不清，建议定格镜（#185） |
| axis_conflict | warn | 同一角色在同一镜里同时被写在画面左和画面右（越轴） |
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# ── 内外景判定（与 script_service._dict_indoor 同口径，判不出返回 None）──
_IND = ("内", "INT", "INTERIOR")
_EXT = ("外", "EXT", "EXTERIOR")

# ── 室内不该出现的"露天"表达 ──
_OPEN_SKY = (
    "under the open sky", "open sky above", "the open sky", "open sky",
    "under the sky", "sky above", "open air", "in the open air",
    "overhead sky", "direct sunlight from above", "sunlight pours down from above",
    "露天", "头顶的天空", "露天光", "天光直射",
)

# ── 夜戏里不该出现的白昼光源 ──
_SUN_WORDS = (
    "midday sun", "noon sun", "harsh noon", "high noon", "blazing sun",
    "sun overhead", "overhead sun", "bright daylight floods", "daylight floods",
    "bright midday", "afternoon sun", "morning sun pours",
    "正午烈日", "烈日当空", "正午阳光", "中午的强光",
)
# ── 日戏里不该出现的月光 ──
_MOON_WORDS = (
    "moonlight", "moon light", "pale moonlight", "moonbeams", "moon beams",
    "月光", "月色",
)

# ── 人数表达 ──
_ONE_PERSON = (
    r"\bonly one person\b", r"\bone person in frame\b", r"\bsingle person in frame\b",
    r"\bonly a single person\b", r"画面里只有一个人", r"只有一个人", r"仅一人",
)
_NUM_WORDS = {1: ("one", "一"), 2: ("two", "两"), 3: ("three", "三"), 4: ("four", "四")}

# ── 水/湿 判据 ──
# 只列「水的来源」，不列 wet/damp/湿：那些是结果，拿来当"有没有水"的判据会自己说服自己
# （state 写"浑身湿透"里的"湿"会让"全镜无水"永远判不出来）。
_WATER = ("rain", "water", "splash", "river", "pool", "sea", "ocean",
          "shower", "bath", "sweat", "tear", "blood", "puddle", "河", "水", "雨",
          "汗", "泪", "血")
_DRENCHED = ("drenched", "soaked", "soaking wet", "wet through", "湿透", "浑身湿",
             "湿淋淋")

# ── 纸类道具（纸怕水：雨里纸会烂、字会糊）──
_PAPER_HINTS = ("名单", "名册", "清单", "车票", "票据", "信件", "合同", "证件",
                "报纸", "告示", "病历", "账单", "纸", "表格", "协议", "档案")


@dataclass
class Issue:
    idx: int
    rule: str
    level: str          # fix / warn
    where: str          # 字段名
    before: str = ""
    after: str = ""
    why: str = ""

    def line(self) -> str:
        tag = "已修" if self.level == "fix" else "待判"
        head = f"[{tag}] s{self.idx} {self.rule} @{self.where}：{self.why}"
        if self.level == "fix" and self.before != self.after:
            return f"{head}\n      - {self.before[:90]}\n      + {self.after[:90]}"
        return head


def _int_ext(sh: dict):
    """内外景：True=内 / False=外 / None=判不出。"""
    v = str(sh.get("int_ext") or "").strip().upper()
    if not v:
        return None
    if "INT/EXT" in v or "内/外" in v or "内外" in v:
        return None
    ind = any(m in v for m in _IND)
    ext = any(m in v for m in _EXT)
    if ind and not ext:
        return True
    if ext and not ind:
        return False
    return None


def _is_night(sh: dict) -> bool:
    t = str(sh.get("tod") or "").strip().lower()
    return any(k in t for k in ("夜", "night", "深夜", "凌晨", "黎明前", "midnight"))


def _is_day(sh: dict) -> bool:
    t = str(sh.get("tod") or "").strip().lower()
    return any(k in t for k in ("日", "白天", "day", "daylight", "正午", "中午", "下午"))


def _drop_phrases(text: str, phrases) -> tuple[str, list[str]]:
    """删短语（不区分大小写），删完清掉重复标点与空白。返回 (新文本, 命中项)。"""
    if not text:
        return text, []
    new, hits = text, []
    for p in phrases:
        if not p:
            continue
        pat = re.compile(re.escape(p), re.I)
        if pat.search(new):
            hits.append(p)
            new = pat.sub(" ", new)
    if hits:
        new = re.sub(r"\s{2,}", " ", new)
        new = re.sub(r"\s+,", ",", new)
        new = re.sub(r",\s*,", ",", new)
        new = re.sub(r"^[\s,;]+", "", new)
        new = re.sub(r"[\s,;]+$", "", new)
        new = re.sub(r"\(\s*\)", "", new)
    return new.strip(), hits


def _replace_phrases(text: str, mapping: list[tuple[str, str]]) -> tuple[str, list[str]]:
    new, hits = text or "", []
    for old, rep in mapping:
        if not old:
            continue
        pat = re.compile(re.escape(old), re.I)
        if pat.search(new):
            hits.append(old)
            new = pat.sub(rep, new)
    if hits:
        new = re.sub(r"\s{2,}", " ", new)
    return new.strip(), hits


def _headcount(sh: dict) -> int:
    try:
        chars = sh.get("characters") or []
        if isinstance(chars, str):
            import json
            chars = json.loads(chars)
        names = [str(x).strip() for x in chars if str(x).strip()]
        # 去重：同一角色写两次不算两个人（_uniq_names 的同一套口径）
        seen, uniq = set(), []
        for n in names:
            if n not in seen:
                seen.add(n)
                uniq.append(n)
        return len(uniq)
    except Exception:
        return 0


def _text_fields(sh: dict) -> list[str]:
    return ("image_prompt", "video_prompt", "end_frame_prompt",
            "blocking", "subject_action", "action", "state", "light_grade")


def audit_shot(sh: dict, prev: dict | None = None) -> tuple[dict, list[Issue]]:
    """单镜体检。返回 (清洗后的 dict, 问题清单)。不改原对象。"""
    idx = int(sh.get("idx") or 0)
    out = dict(sh)
    issues: list[Issue] = []
    ind = _int_ext(sh)
    night, day = _is_night(sh), _is_day(sh)

    # ── R1 室内降水（复用 #183 的 weather_gate）──
    if ind is True:
        try:
            from .weather_gate import strip_indoor_weather
            for f in ("image_prompt", "video_prompt", "end_frame_prompt"):
                src = str(out.get(f) or "")
                if not src:
                    continue
                new, hits = strip_indoor_weather(src)
                if hits:
                    out[f] = new
                    issues.append(Issue(idx, "indoor_weather", "fix", f,
                                        src[:120], new[:120],
                                        f"室内镜剔除 {len(hits)} 段降水/湿身描述：{'/'.join(hits[:4])}"))
        except Exception as e:      # 闸门本身不能把拆解搞挂
            print(f"[#186] weather_gate 失败 s{idx}: {e}", flush=True)

    # ── R2 室内"露天天光"──
    if ind is True:
        for f in _text_fields(sh):
            src = str(out.get(f) or "")
            new, hits = _drop_phrases(src, _OPEN_SKY)
            if hits:
                out[f] = new
                issues.append(Issue(idx, "indoor_open_sky", "fix", f, src, new,
                                    f"室内镜写了露天/天光直射：{'/'.join(hits[:3])}"))

    # ── R3 夜戏写正午烈日 ──
    if night:
        for f in ("image_prompt", "video_prompt", "end_frame_prompt", "light_baseline"):
            src = str(out.get(f) or "")
            mapping = [(w, "cool night ambient light") for w in _SUN_WORDS]
            new, hits = _replace_phrases(src, mapping)
            if hits:
                out[f] = new
                issues.append(Issue(idx, "night_sun", "fix", f, src, new,
                                    f"夜戏写了白昼强光：{'/'.join(hits[:3])}"))

    # ── R4 日戏写月光 ──
    if day and not night:
        for f in ("image_prompt", "video_prompt", "light_baseline"):
            src = str(out.get(f) or "")
            new, hits = _drop_phrases(src, _MOON_WORDS)
            if hits:
                out[f] = new
                issues.append(Issue(idx, "day_moon", "fix", f, src, new,
                                    f"日戏写了月光：{'/'.join(hits[:3])}"))

    # ── R5 人数与"只有一个人"冲突 ──
    n = _headcount(sh)
    if n >= 2:
        for f in ("image_prompt", "video_prompt", "blocking", "composition"):
            src = str(out.get(f) or "")
            new = src
            for pat in _ONE_PERSON:
                m = re.search(pat, new, re.I)
                if not m:
                    continue
                word = _NUM_WORDS.get(min(n, 4), (str(n), str(n)))[0] if f.startswith("v") \
                    else _NUM_WORDS.get(min(n, 4), (str(n), str(n)))[1]
                rep = f"only {word} people" if f.startswith("v") else f"只有{word}个人"
                if f == "composition":
                    rep = f"only {word} people in frame"
                new = new[:m.start()] + rep + new[m.end():]
            if new != src:
                out[f] = new
                issues.append(Issue(idx, "headcount_conflict", "fix", f, src, new,
                                    f"文案写'只有一个人'，但镜头卡有 {n} 个角色"))

    # ── R6 单镜时长 3~6 秒 ──
    try:
        d = int(out.get("duration") or 0)
        if d and (d < 3 or d > 6):
            nd = max(3, min(6, d))
            out["duration"] = nd
            issues.append(Issue(idx, "duration_range", "fix", "duration",
                                str(d), str(nd), "单镜时长收进 3~6 秒"))
    except Exception:
        pass

    # ── R7 全镜无水却"湿透"（只报）──
    blob = " ".join(str(out.get(f) or "") for f in _text_fields(sh)).lower()
    if any(w in blob for w in _DRENCHED) and not any(w in blob for w in _WATER):
        issues.append(Issue(idx, "wet_without_water", "warn", "state",
                            "", "", "写'湿透'但整镜找不到水（雨/水/汗/泪），请确认来源"))

    # ── R8 室外雨中的纸（只报，建议定格镜）──
    if ind is False:
        props = out.get("props") or []
        if isinstance(props, str):
            try:
                import json
                props = json.loads(props)
            except Exception:
                props = []
        paper = [str(p) for p in props if any(h in str(p) for h in _PAPER_HINTS)]
        rainy = any(w in blob for w in ("rain", "雨", "downpour", "storm"))
        if paper and rainy:
            issues.append(Issue(idx, "paper_in_rain", "warn", "props",
                                "/".join(paper), "",
                                "室外雨中拿纸会湿透、字看不清；如需观众读字，另拆定格镜（#185）"))

    # ── R9 同一角色同时在左和右（越轴）──
    try:
        chars = out.get("characters") or []
        if isinstance(chars, str):
            import json
            chars = json.loads(chars)
        for c in {str(x).strip() for x in chars if str(x).strip()}:
            l = re.search(re.escape(c) + r"[^。；;]{0,12}(在画面左|画面左侧|left)", blob, re.I)
            r = re.search(re.escape(c) + r"[^。；;]{0,12}(在画面右|画面右侧|right)", blob, re.I)
            if l and r:
                issues.append(Issue(idx, "axis_conflict", "warn", "blocking",
                                    "", "", f"「{c}」在同一镜里既在左又在右（越轴）"))
                break
    except Exception:
        pass

    return out, issues


def audit_shots(shots: list[dict]) -> tuple[list[dict], list[Issue]]:
    """整集体检。逐镜清洗，最后按 idx 汇总问题清单。"""
    outs, all_issues = [], []
    for sh in shots or []:
        cleaned, iss = audit_shot(sh, None)
        outs.append(cleaned)
        all_issues.extend(iss)
    return outs, all_issues


def format_report(issues: list[Issue]) -> str:
    if not issues:
        return "真实场景逻辑体检：未发现问题"
    fixes = [i for i in issues if i.level == "fix"]
    warns = [i for i in issues if i.level == "warn"]
    head = (f"真实场景逻辑体检：共 {len(issues)} 项"
            f"（已修 {len(fixes)} / 待判 {len(warns)}）")
    return head + "\n" + "\n".join(i.line() for i in issues)