# -*- coding: utf-8 -*-
"""【#429t】把资产库的两个"人写的"槽位接进提示词：`characters.persona` / `props.usage`。

为什么是这一层：这两个字段 #429s 只落了库（供人看），生成链路完全没读过它们。用户拍板
"要接进表演与分镜提示链路"，于是这里负责把中文口径翻成**可读的英文短句**再挂到两个位置：

  · `persona`（表演口径）→ 视频层：`performance: self-mocking, impatient; 微表情，别做戏`
  · `persona` 里的姿态类（端着架子/精瘦/干惯力气活）→ 首帧层：`bearing: ...`
  · `usage`（操作口径）→ 分镜层：只在本镜账本里真有这件道具时才挂 `interaction: ...`

三条硬规则（对应 #429s 定下的口径）：
  1. **闭集映射**：值只可能来自 `asset_suggest` 的词表（建议器产出的就是这套词），所以
     映射表能和词表一一对上；对不上的中文**宁可丢掉也不塞进英文提示词**——中英混排会
     让 SDXL/H3 把中文当纹理画。
  2. **现象类不进分镜**：`光影包裹主体 / 屏幕显示文字 / 在画面中浮现 / 投影成像 / 文字闪烁`
     是外观，不是"被使用"，挂进 interaction 会变成一句外观描述。
  3. **空值零影响**：字段为空 → 返回空串 → 调用方什么都不追加。P47（已出成片）两个字段
     全为空，实测接入后提示词逐字不变。
"""
from __future__ import annotations

import json
import re

# ---------------------------------------------------------------- persona 词表
# kind="perf" 进视频层（表演），kind="post" 进首帧层（体态/气场）
PERSONA_EN: dict[str, tuple[str, str]] = {
    "爱自嘲": ("self-mocking", "perf"),
    "嘴硬嘲讽": ("sardonic, talks tough even when cornered", "perf"),
    "冷淡刻薄": ("cold and cutting", "perf"),
    "心里不买账": ("silently unconvinced", "perf"),
    "急躁": ("impatient", "perf"),
    "较劲硬扛": ("stubborn, gritting through pain", "perf"),
    "遇事先紧": ("tenses up the moment trouble starts", "perf"),
    "容易吃惊": ("easily startled", "perf"),
    "被戳中要害会慌": ("flustered when a nerve is hit", "perf"),
    "爱琢磨规律": ("always reading patterns, watchful eyes", "perf"),
    "内心戏多": ("busy inner monologue, expressions flicker across the face", "perf"),
    "压场": ("commands the room without raising his voice", "perf"),
    "端着架子": ("stiff, formal bearing, never slouches", "post"),
    "没有情绪": ("emotionless", "perf"),
    "不带感情": ("detached, flat delivery", "perf"),
    "只讲道理": ("reasoning tone, never emotional", "perf"),
    "说话扎人": ("sharp-tongued", "perf"),
    "瞧不起人": ("disdainful", "perf"),
    "会突然慌": ("panics suddenly", "perf"),
    "催人": ("hurry-up energy", "perf"),
    "认命": ("resigned", "perf"),
    "下得了狠心": ("capable of ruthless decisions", "perf"),
    "压不住火": ("quick to flare up", "perf"),
    "疲惫": ("weathered, tired eyes", "post"),
    "体量单薄": ("slight build", "post"),
    "不修边幅": ("rumpled, unkempt", "post"),
    "一丝不苟": ("immaculate, everything in its place", "post"),
    "精瘦": ("lean and wiry", "post"),
    "沉稳": ("composed, settled weight", "post"),
    "干惯力气活": ("moves like someone used to heavy manual labor, heavy hands", "post"),
    "按数据想事": ("reads like an analyst", "perf"),
    "有权威感": ("authoritative presence", "post"),
    "空落": ("hollow, vacant look", "post"),
}

# ---------------------------------------------------------------- usage 词表
# 只收"接触类"（手/身体真的碰上去）。建议器里 PHENOM 那五个现象词不在这里 → 自动被丢掉。
USAGE_EN: dict[str, str] = {
    "紧握提柄": "held firmly by its handle with both hands",
    "握持": "gripped in one hand",
    "拎提": "carried by its handle, arm hanging down",
    "扛在肩上": "carried on the shoulder",
    "举起": "raised up",
    "举着": "held up at chest height",
    "托在掌心": "resting in the open palm",
    "抱在怀里": "hugged against the chest",
    "手指点按": "tapped with a fingertip",
    "指尖点触": "touched with a fingertip",
    "手指滑动": "swiped with the fingertips",
    "手指划过": "dragged across with a finger",
    "递出手": "handed over",
    "塞进衣袋": "tucked into a pocket",
    "贴到眼前": "held up close to the eyes",
    "掏出": "pulled out",
    "收起": "put away",
    "摔落": "knocked to the ground",
    "扫过": "swept across",
    "打": "struck with the palm",
    "拍击": "struck with the palm",
    "凑近查看": "leaned in to look closely",
    "读屏": "read off the screen",
}

PHENOM_ZH = {"在画面中浮现", "文字闪烁", "光影包裹主体", "投影成像", "屏幕显示文字"}

_SPLIT = re.compile(r"[、,;；/|]")
_COUNT = re.compile(r"[（(]\s*\d+\s*镜\s*[）)]|…+")


def _tokens(text: str) -> list[str]:
    """按顿号/逗号/斜杠切词，再去掉"（1 镜）""…"这类记账尾巴。"""
    out = []
    for t in _SPLIT.split(_COUNT.sub("", text or "")):
        t = t.strip()
        if t:
            out.append(t)
    return out


def _match(table, token: str):
    """长词优先：'紧握提柄' 不能被 '握持' 或 '紧握' 抢走。"""
    if token in table:
        return table[token]
    for k in sorted(table, key=len, reverse=True):
        if k in token:
            return table[k]
    return None


def persona_clauses(persona: str) -> dict:
    """中文人设 → {"perf": 英文表演短句, "post": 英文体态短句, "skipped": [...]}。

    skipped 里是被丢掉的词（表里没有 / 太抽象），前端可以直接显示"这句没进提示词"，
    而不是让人以为写了就一定生效。
    """
    perf, post, skipped = [], [], []
    for tok in _tokens(persona):
        hit = _match(PERSONA_EN, tok)
        if not hit:
            skipped.append(tok)
            continue
        en, kind = hit
        bucket = perf if kind == "perf" else post
        if en not in bucket:
            bucket.append(en)
    return {"perf": ", ".join(perf), "post": ", ".join(post), "skipped": skipped}


def usage_clauses(usage: str) -> dict:
    """中文道具用途 → {"en": 英文操作短句, "skipped": [...], "phenom": [...]}。"""
    hit_en, skipped, phenom = [], [], []
    for tok in _tokens(usage):
        if tok in PHENOM_ZH:
            phenom.append(tok)          # 现象类：记下来给人看，但不进分镜
            continue
        en = _match(USAGE_EN, tok)
        if not en:
            skipped.append(tok)
            continue
        if en not in hit_en:
            hit_en.append(en)
    return {"en": ", ".join(hit_en), "skipped": skipped, "phenom": phenom}


def performance_seg(persona: str) -> str:
    """视频层要的那一句：`performance: ... , subtle micro-expressions, no pantomime`。"""
    c = persona_clauses(persona)
    if not c["perf"]:
        return ""
    return (f"performance: {c['perf']}, subtle micro-expressions, "
            "no exaggerated pantomime")


def bearing_seg(persona: str) -> str:
    """首帧层要的那一句：`bearing: ...`（体态/气场，属于画面里看得见的东西）。"""
    c = persona_clauses(persona)
    if not c["post"]:
        return ""
    return f"bearing: {c['post']}"


def interaction_seg(usage: str) -> str:
    """分镜层要的那一句：`interaction: ...`。"""
    c = usage_clauses(usage)
    if not c["en"]:
        return ""
    return f"interaction: {c['en']}"


# ---------------------------------------------------------------- 从库里取
def _pj(obj) -> dict:
    try:
        v = json.loads(getattr(obj, "prompt_json", "") or "{}")
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


def personas_of(db, project_id: int, names: list[str]) -> str:
    """本镜出场角色的 persona 合成一段（最多 3 人，去重）。"""
    if not names:
        return ""
    from ..db import Character                    # 延迟导入，避免循环
    rows = db.query(Character).filter(Character.project_id == project_id).all()
    by_name = {r.name: r for r in rows}
    seen, parts = [], []
    for nm in names:
        r = by_name.get(nm)
        if not r:
            continue
        p = (_pj(r).get("persona") or "").strip()
        if p and p not in seen:
            seen.append(p)
            parts.append(p)
        if len(parts) >= 3:
            break
    if not parts:
        return ""
    perf = [performance_seg(p) for p in parts]
    perf = [x for x in perf if x]
    if not perf:
        return ""
    # 多人时只留每人一条，避免长串；主语用 "the cast"
    return perf[0] if len(perf) == 1 else ", ".join(perf)


def bearings_of(db, project_id: int, names: list[str]) -> str:
    """首帧层的体态短句（多个角色各自一句，去重后最多两段）。"""
    if not names:
        return ""
    from ..db import Character
    rows = db.query(Character).filter(Character.project_id == project_id).all()
    by_name = {r.name: r for r in rows}
    out = []
    for nm in names:
        r = by_name.get(nm)
        if not r:
            continue
        seg = bearing_seg((_pj(r).get("persona") or "").strip())
        if seg and seg not in out:
            out.append(seg)
        if len(out) >= 2:
            break
    return ", ".join(out)


def usages_of_shot(db, shot) -> str:
    """本镜账本里真出现的道具，取它的 usage 合成一段。props_json 为空就不挂。"""
    try:
        names = json.loads(getattr(shot, "props_json", "") or "[]")
    except Exception:
        names = []
    if not isinstance(names, list) or not names:
        return ""
    from ..db import Prop
    row_map = {r.name: r for r in
               db.query(Prop).filter(Prop.project_id == shot.project_id).all()}
    out, used = [], set()
    for nm in names:
        r = row_map.get(nm)
        if not r:
            continue
        seg = interaction_seg((_pj(r).get("usage") or "").strip())
        if seg and seg not in used:
            used.add(seg)
            out.append(seg)
        if len(out) >= 2:
            break
    return ", ".join(out)


def enabled() -> bool:
    """总开关 `accel.persona_usage`（默认 on）。关掉 = 两个字段谁都不读，链路回到 #429s。"""
    from .. import settings as S
    return S.as_bool("accel", "persona_usage", True)

