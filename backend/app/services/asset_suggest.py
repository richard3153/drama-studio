# -*- coding: utf-8 -*-
"""道具用途 / 角色人设建议器 —— 把 `props.usage` 与 `characters.persona` 从死字段变成"点一下就能填"。

为什么不用模型填
----------------
拆解 prompt 里这两个字段两轮实拆都是空（见经验 `new-schema-field-needs-derivation-not-prompt.md`）：
本地小模型不填，再加措辞也没用；而"用途/人设"写错了会直接进资产提示词，等于往设计图里塞臆造的性格与
动作。所以这条路按既定口径改**纯规则建议器 + 人工一键写回**：零 LLM 调用、零显存、毫秒级。

派生源（都有实证，不是猜）
--------------------------
· `props.usage`  ← **镜头账本**：`shots.props_json` 明确记着每个道具出现在哪些镜头，这些镜头的
  `subject_action` 里就有"怎么被拿/怎么被按"的原句。P48 水桶在 #14 是"双手紧握水桶提柄，身体前倾"，
  灵枢AI在 #21/#24 是"右手食指按下…按钮 / 手指在虚拟界面上快速滑动"。
· `characters.persona` ← **台词里的表演提示 + 人物描述**：拆解把每一句写成
  `林越（自嘲）：…`，括号里那一两个词就是导演给的性格注脚（自嘲/嗤笑/不耐烦/咬牙/撇嘴）；
  描述里的英文外形词（exhausted look / slicked back）也能对上一两条性格倾向。

两条都要人点一下才写回，因为规则只会"词表命中"，命中率不等于准确率：不点就只显示建议。

写回只动 `prompt_json`，**不动 base_prompt**：persona 是表演口径、usage 是操作口径，
两者进外观提示词只会污染设计图（颜色/发型那类槽位才负责画面）。将来分镜/表演链路要用，从这里读。
"""
from __future__ import annotations

import json
import re

# ---------------------------------------------------------------- 道具：怎么被使用
# 手部/接触动词 → 归一短语。只收"能在画面里看出来"的动作，抽象用途（承载剧情）不在此列。
HAND_VERBS: list[tuple[str, str]] = [
    ("紧握", "紧握提柄"), ("握", "握持"), ("提", "拎提"), ("拎", "拎提"), ("扛", "扛在肩上"),
    ("举起", "举起"), ("托", "托在掌心"), ("抱", "抱在怀里"), ("按", "手指点按"),
    ("点", "指尖点触"), ("滑", "手指滑动"), ("划", "手指划过"), ("递", "递出手"),
    ("塞", "塞进衣袋"), ("贴", "贴到眼前"), ("举着", "举着"), ("掏", "掏出"),
    ("收", "收起"), ("摔", "摔落"), ("扫", "扫过"), ("打", "拍击"), ("看", "凑近查看"),
    ("读", "读屏"), ("显示", "屏幕显示文字"), ("浮现", "在画面中浮现"), ("包裹", "光影包裹主体"),
    ("投影", "投影成像"), ("闪烁", "文字闪烁"),
]
# 只由"身体部位 + 动作"构成、单独当 usage 读起来缺主语的，补一个介词短语
_KEEP = 16          # 单条 usage 最长字数（超了截断，避免把整句动作描述塞进去）

# "现象类"（自己发光/浮现/显示）不是"被使用"。灵枢AI 这类道具两类都会命中，
# 排序时接触动作要压过现象，否则建议会变成一句外观描述。
PHENOM = {"在画面中浮现", "光影包裹主体", "投影成像", "文字闪烁", "屏幕显示文字"}


def _char_names(db, project_id: int) -> list[str]:
    from ..db import Character
    rows = db.query(Character).filter(Character.project_id == project_id).all()
    return [c.name for c in rows if (c.name or "").strip()]


def _strip_names(text: str, names: list[str]) -> str:
    """去掉开头的角色名前缀（"林越的右手食指" → "右手食指"）。"""
    out = (text or "").strip()
    for n in sorted(names, key=len, reverse=True):
        if not n:
            continue
        out = re.sub(rf"^{re.escape(n)}的?", "", out)
        out = out.replace(n, "")
    return out.strip(" ，,。、的")


def _clauses(text: str) -> list[str]:
    return [c for c in re.split(r"[，,。；;、]", text or "") if c.strip()]


def _verb_of(clause: str) -> tuple[str, str]:
    """从句子里认出接触动作，返回 (命中词, 归一短语)。取最长的命中词，避免"提"吃掉"紧握"。"""
    best = ("", "")
    for word, phrase in HAND_VERBS:
        if word in clause and len(word) > len(best[0]):
            best = (word, phrase)
    return best


def _shots_of_prop(db, prop) -> list:
    """这个道具出现在哪些镜头：先认 props_json，认不出再退回文本匹配。"""
    from ..db import Shot
    shots = db.query(Shot).filter(Shot.project_id == prop.project_id).order_by(Shot.idx).all()
    name = (prop.name or "").strip()
    hit = []
    for s in shots:
        try:
            arr = json.loads(getattr(s, "props_json", "") or "[]")
        except Exception:
            arr = []
        names = [str(x).strip() for x in arr] if isinstance(arr, list) else []
        if names:
            if name in names:
                hit.append(s)
            continue
        if name and (name in (s.subject_action or "") or name in (s.image_prompt or "")):
            hit.append(s)
    return hit


def suggest_usage(db, prop) -> dict:
    """给一个道具出"怎么被使用"的建议（不写库）。"""
    names = _char_names(db, prop.project_id)
    name = (prop.name or "").strip()
    shots = _shots_of_prop(db, prop)
    groups: dict[str, dict] = {}
    evidence: list[dict] = []
    for s in shots:
        raw = s.subject_action or ""
        for cl in _clauses(raw):
            if name and name not in cl:
                continue
            word, phrase = _verb_of(cl)
            if not word:
                continue
            who = next((n for n in names if n in cl), "")
            g = groups.setdefault(phrase, {"text": phrase, "shots": [], "holder": set(), "sample": ""})
            g["shots"].append(s.idx)
            if who:
                g["holder"].add(who)
            if not g["sample"]:
                g["sample"] = _strip_names(cl, names)[:_KEEP]
            break
        if len(evidence) < 3 and name and name in raw:
            evidence.append({"idx": s.idx, "text": raw[:60]})
    ranked = sorted(groups.values(),
                    key=lambda g: -(len(g["shots"]) * (3 if g["text"] not in PHENOM else 1)))
    for g in ranked:
        g["holder"] = sorted(g["holder"])
        g["weight"] = len(g["shots"]) * (3 if g["text"] not in PHENOM else 1)
    text = "；".join(f"{g['text']}（{len(g['shots'])} 镜）" for g in ranked[:2])
    if not text:
        # 账本里没有出现镜头 → 退一步用 `purpose`（英文 "To display …" 只取动词短语）。
        # 这条要明说"无镜头支撑"，不能让人误以为是实拍证据。
        purpose = ""
        try:
            purpose = (json.loads(prop.prompt_json or "{}").get("purpose") or "").strip()
        except Exception:
            purpose = ""
        if purpose:
            p = re.sub(r"^(to|for)\s+", "", purpose, flags=re.I)
            if len(p) > _KEEP * 2:
                p = p[:_KEEP * 2].rsplit(" ", 1)[0] + "…"   # 按词截断，不切半个单词
            text = p.rstrip(" ,.;")
            why = f"镜头账本里没有这个道具的出现镜头；建议取自 purpose 原文（{purpose[:50]}），无镜头支撑"
        else:
            why = "镜头账本里没有这个道具的出现镜头，purpose 也空着——没有可用派生源"
    else:
        why = (f"从 {len(shots)} 个出现镜头的 subject_action 里认出接触动作"
               f"（{'、'.join(g['text'] for g in ranked[:3])}）")
    return {"text": text, "groups": ranked, "evidence": evidence,
            "why": why, "n_shots": len(shots), "shot_idx": [s.idx for s in shots]}


# ---------------------------------------------------------------- 角色：什么脾气
# 台词表演提示 → 性格标签（拆解写的括号词就是导演注脚）
TIP_TRAITS: dict[str, str] = {
    "自嘲": "爱自嘲", "嗤笑": "嘴硬嘲讽", "冷笑": "冷淡刻薄", "撇嘴": "心里不买账",
    "不耐烦": "急躁", "咬牙": "较劲硬扛", "紧张": "遇事先紧", "惊愕": "容易吃惊",
    "瞳孔骤缩": "被戳中要害会慌", "观察": "爱琢磨规律", "OS": "内心戏多",
    "低沉": "压场", "巡视": "端着架子", "冰冷": "没有情绪", "冷漠": "不带感情",
    "理性": "只讲道理", "毒舌": "说话扎人", "嘲讽": "瞧不起人", "惊慌": "会突然慌",
    "催促": "催人", "无奈": "认命", "决绝": "下得了狠心", "嘶吼": "压不住火",
}
# 人物描述里的英文外形词 → 性格倾向（只收能对上脾气的，纯外观词不进）
DESC_TRAITS: dict[str, str] = {
    "exhausted": "疲惫", "slight build": "体量单薄", "messy": "不修边幅",
    "slicked": "一丝不苟", "lean": "精瘦", "mature": "沉稳", "laborer": "干惯力气活",
    "analyst": "按数据想事", "elder": "有权威感", "hollow": "空落",
}


def _lines_of_char(db, char) -> list[str]:
    from ..db import Shot
    shots = db.query(Shot).filter(Shot.project_id == char.project_id).order_by(Shot.idx).all()
    name = (char.name or "").strip()
    out = []
    for s in shots:
        line = (s.dialogue or "").strip()
        if not line or not name:
            continue
        try:
            arr = [str(x) for x in (json.loads(s.characters_json or "[]") or [])]
        except Exception:
            arr = []
        if name in arr or line.startswith(name):
            out.append(line)
    return out


def _tips(line: str) -> list[str]:
    """`林越（自嘲）：…` → ["自嘲"]；兼容中文/英文括号、无冒号写法。"""
    m = re.match(r"^[^（(]{0,12}[（(]([^）)]{1,20})[）)]", line)
    if not m:
        return []
    return [t.strip() for t in re.split(r"[，,、/]", m.group(1)) if t.strip()]


def suggest_persona(db, char) -> dict:
    """给一个角色出人设建议（不写库）。"""
    lines = _lines_of_char(db, char)
    tally: dict[str, dict] = {}
    evidence: list[dict] = []
    for ln in lines:
        for tip in _tips(ln):
            key = tip
            trait = TIP_TRAITS.get(tip)
            if not trait:
                # 词表没收录：仍然把原词当线索（限 6 个，避免长句混进来）
                if len(tip) > 6:
                    continue
                trait = tip
            g = tally.setdefault(trait, {"trait": trait, "n": 0, "tips": set(), "shots": []})
            g["n"] += 1
            g["tips"].add(key)
            if len(evidence) < 3:
                evidence.append({"line": ln[:50]})
    desc = (char.description or "").lower()
    desc_hits = [zh for en, zh in DESC_TRAITS.items() if en in desc]
    for zh in desc_hits:
        g = tally.setdefault(zh, {"trait": zh, "n": 1, "tips": set(), "shots": []})
        g["tips"].add("description")
    ranked = sorted(tally.values(), key=lambda g: (-g["n"], -len(g["tips"])))
    for g in ranked:
        g["tips"] = sorted(g["tips"])
    traits = [g["trait"] for g in ranked]
    text = "、".join(traits[:5])
    why = (f"{len(lines)} 条台词的表演提示 + 人物描述（{('、'.join(desc_hits)) or '无外形线索'}）"
           f"归纳出 {'、'.join(traits[:5]) or '无'}") if lines else \
          "这个角色还没有台词，没有可用派生源（人设得先有戏）"
    return {"text": text, "traits": ranked, "evidence": evidence, "why": why,
            "n_lines": len(lines), "desc_hits": desc_hits}


# ---------------------------------------------------------------- 对外
def preview(db, project_id: int) -> dict:
    """整项目的两项建议（只读）。"""
    from ..db import Prop, Character
    props = []
    for p in db.query(Prop).filter(Prop.project_id == project_id).all():
        try:
            slots = json.loads(p.prompt_json or "{}")
        except Exception:
            slots = {}
        s = suggest_usage(db, p)
        props.append({"id": p.id, "name": p.name, "current": slots.get("usage") or "",
                      "suggest": s})
    chars = []
    for c in db.query(Character).filter(Character.project_id == project_id).all():
        try:
            slots = json.loads(c.prompt_json or "{}")
        except Exception:
            slots = {}
        s = suggest_persona(db, c)
        chars.append({"id": c.id, "name": c.name, "current": slots.get("persona") or "",
                      "suggest": s})
    return {"props": props, "characters": chars}


def apply(db, obj, key: str, text: str = "", use_suggest: bool = False) -> dict:
    """把 usage/persona 写回 `prompt_json[key]`（**不碰 base_prompt**）。

    text 为空且 use_suggest=True 时取建议值；text 为空且 !use_suggest 时清空该键。
    """
    if key not in ("usage", "persona"):
        raise ValueError("key 只能是 usage / persona")
    try:
        slots = json.loads(obj.prompt_json or "{}")
    except Exception:
        slots = {}
    before = slots.get(key) or ""
    if use_suggest:
        new = (suggest_usage(db, obj) if key == "usage" else suggest_persona(db, obj))["text"]
    else:
        new = (text or "").strip()
    if new:
        slots[key] = new
    else:
        slots.pop(key, None)
    obj.prompt_json = json.dumps(slots, ensure_ascii=False)
    return {"id": obj.id, "key": key, "before": before, "after": new,
            "changed": before != new}

