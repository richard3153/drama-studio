# -*- coding: utf-8 -*-
"""【G4 #429r】资产结构化槽位：场景的 space_type / tod / light_dir 从镜头账本派生。

## 为什么是"从镜头派生"而不是"让模型填"

`scenes.prompt_json` 现在只有 {space, era, elements, light, mood} 五个自由文本槽位，缺三个
**结构化**字段：室内外、时段、光向。直接往拆解 schema 里加三个键，按这一年的实拆记录
（#394 之后 26 镜 0 填、camera_move2 两轮 0 填）大概率还是空——本地小模型对"新增键"基本不填。

但这三个字段在同一个项目里**已经有确定性的源**：镜头账本是拆解自己产出的，且填得很稳
（P48 24 镜 int_ext/tod 全非空、P47 42 镜同）：

| 场景槽位 | 派生源 | 形态 |
|---|---|---|
| `space_type` | 该场景全部镜头的 `shots.int_ext`（内/外） | interior / exterior / mixed |
| `tod` | 该场景全部镜头的 `shots.tod`（日/夜） | day / night / dusk |
| `light_dir` | 该场景全部镜头的 `shots.light` / `light_baseline`（"侧光+冷色调+高对比度"） | 方向 + 色温 + 对比度 |

所以这里不调一次模型、不写一条新 prompt 规则：**统计镜头账本**。这也符合"硬凑就是臆造"的
底线——派生值全部带 `support`（样本数）与 `sources`（来自哪些镜头），冲突时只报警不写。

## 为什么写回去还要人点一下

结构值一旦进 `assemble_scene_prompt`，画面就变了（`space_type` 决定要不要补"封闭室内 +
完整天花板"那一大段，`light_dir` 决定光向词）。而派生值不是永远对：P48「虚空界面」的镜头
`int_ext=内`，但它是个数据虚空，按"室内"补天花板就是错的。

所以分两步：**先派生并落进 slots（不改画面）**，再由人在资产卡上点「采用」写 `space_lock` /
`light_lock`，只有这两个 lock 键存在时 `assemble_scene_prompt` 才用结构值替换关键词猜测。
与 `camera_suggest`（#429l）同一口径：程序给由头，人一键采纳，noop 不重算。

## 已知缺口（本轮不做，理由写在 CHANGELOG）

- `props.usage`：`prompt_json` 里已有的 `interaction` 键在 P44/P47/P48 全部实例上都是
  `category` 的复制品（都是 "core"），等于死字段；而"道具怎么被使用"在镜头账本里没有结构化
  位置（只有 image_prompt 自由文本），**没有可信派生源**，不硬凑。
- `characters.persona`：人设/性格只存在于 `characters.description`（自由文本），同样无结构化源。
"""
from __future__ import annotations

import json
import re
from collections import Counter

from sqlalchemy import select

from ..db import Shot

# 只派生这三键；`*_lock` 由人点「采用」写入，不进这里
SCENE_DERIVED_KEYS = ("space_type", "tod", "light_dir")

_INT_MAP = {
    "内": "interior", "内景": "interior", "int": "interior", "interior": "interior",
    "外": "exterior", "外景": "exterior", "ext": "exterior", "exterior": "exterior",
}
_TOD_MAP = {
    "日": "day", "白天": "day", "日间": "day", "day": "day",
    "夜": "night", "夜晚": "night", "夜间": "night", "night": "night",
    "黄昏": "dusk", "傍晚": "dusk", "dusk": "dusk", "sunset": "dusk",
}

# 光向词表：镜头 `light` 字段是中文短语（"侧光+冷色调+高对比度"），按词表命中，不靠模型
_LIGHT_DIRS = ("侧光", "顺光", "逆光", "顶光", "底光", "剪影", "轮廓光", "伦勃朗光",
               "side light", "side-lit", "backlight", "back-lit", "top light",
               "rim light", "silhouette", "key light from the side")
_LIGHT_TEMPS = {"冷": "cool", "暖": "warm", "冷色调": "cool", "暖色调": "warm",
                "cool": "cool", "warm": "warm"}
_LIGHT_CONTRAST = {"高对比度": "high", "低对比度": "low", "high contrast": "high",
                   "low contrast": "low"}

# 场景名的常识性室内词（仅用于"派生值 vs 关键词猜测"的一致性对照，不参与派生）
_SPACE_HINTS_IN = ("room", "studio", "office", "apartment", "loft", "warehouse", "storage",
                   "classroom", "hospital", "corridor", "hallway", "basement", "interior",
                   "indoor", "病房", "室内", "屋里", "房间", "画室", "办公室", "仓库",
                   "走廊", "教室", "大殿", "殿内", "车厢", "电梯")

# 场景提示词里"自带照明"的词表（只用来提示风险，不参与派生）：命中说明画面上有内置光源，
# 这时再补"侧光/逆光"的英文段会和内置光源抢主光，采用时就不写 light_lock。
_FIXTURE_WORDS = ("ceiling panel", "panel light", "ceiling light", "light fixture", "fluorescent",
                  "chandelier", "sconce", "ceiling lamp", "overhead light", "striplight",
                  "顶灯", "吊灯", "灯盘", "日光灯", "灯管", "壁灯")


def _norm(name: str) -> str:
    """场景名归一（与拆解/资产入库同一套，避免"病房 "带空格就对不上）。"""
    from . import script_service
    return script_service.norm_scene_name(name or "") or (name or "").strip()


def _map_int(v: str) -> str:
    return _INT_MAP.get((v or "").strip().lower(), "") or _INT_MAP.get((v or "").strip(), "")


def _map_tod(v: str) -> str:
    s = (v or "").strip()
    return _TOD_MAP.get(s, "") or _TOD_MAP.get(s.lower(), "")


def parse_light(text: str) -> dict:
    """把镜头 `light` 短语拆成 {dir, temp, contrast}（缺项留空，不猜）。"""
    t = (text or "").strip()
    out = {"dir": "", "temp": "", "contrast": ""}
    if not t:
        return out
    low = t.lower()
    for w in _LIGHT_DIRS:
        if w in low or w in t:
            out["dir"] = w
            break
    for w, v in _LIGHT_TEMPS.items():
        if w in low or w in t:
            out["temp"] = v
            break
    for w, v in _LIGHT_CONTRAST.items():
        if w in low or w in t:
            out["contrast"] = v
            break
    return out


def guess_space_type(space_text: str) -> str:
    """按场景名/space 文本里的常识词猜室内外（现有 assemble_scene_prompt 就是这么做的）。"""
    low = (space_text or "").lower()
    return "interior" if any(w in low for w in _SPACE_HINTS_IN) else ""


def _mode(counter: Counter) -> tuple[str, int, bool]:
    """众数 + 样本数 + 是否混（出现两种以上取值）。"""
    if not counter:
        return "", 0, False
    items = counter.most_common()
    top, n = items[0]
    mixed = len(items) > 1
    return top, n, mixed


def derive_scene(db, scene) -> dict:
    """派生一个场景的结构化槽位。

    返回 {space_type, tod, light_dir, support, sources, conflicts[], agree}
    - `support`：命中的镜头数（0 表示这个场景还没有镜头，只能人工指定）
    - `conflicts`：两源不一致 / 内与外混在这类情况，**有冲突就不写**
    """
    key = _norm(getattr(scene, "name", ""))
    shots = db.scalars(select(Shot).where(Shot.project_id == scene.project_id)).all()
    mine = [s for s in shots if _norm(getattr(s, "scene_name", "")) == key]

    slots = {}
    try:
        slots = json.loads(getattr(scene, "prompt_json", "") or "{}")
    except Exception:
        slots = {}

    ints = Counter(_map_int(getattr(s, "int_ext", "")) for s in mine)
    ints.pop("", None)
    tods = Counter(_map_tod(getattr(s, "tod", "")) for s in mine)
    tods.pop("", None)
    lights = Counter()
    for s in mine:
        d = parse_light(getattr(s, "light_baseline", "") or getattr(s, "light", ""))
        if d["dir"]:
            lights[d["dir"]] += 1

    out = {"space_type": "", "tod": "", "light_dir": "", "support": len(mine),
           "sources": {}, "conflicts": [], "agree": {}}
    if not mine:
        out["conflicts"].append("该场景还没有镜头，无派生源")
        return out

    st, st_n, st_mixed = _mode(ints)
    if st_mixed:
        out["conflicts"].append(
            f"镜头里既有室内也有室外（{dict(ints)}），不写 space_type")
    else:
        out["space_type"] = st
        out["sources"]["space_type"] = f"shots.int_ext（{st_n}/{len(mine)} 镜 {dict(ints)}）"

    tod, tod_n, tod_mixed = _mode(tods)
    if tod_mixed:
        out["conflicts"].append(f"镜头里时段不一致（{dict(tods)}），不写 tod")
    else:
        out["tod"] = tod
        out["sources"]["tod"] = f"shots.tod（{tod_n}/{len(mine)} 镜 {dict(tods)}）"

    ld, ld_n, ld_mixed = _mode(lights)
    if ld and not ld_mixed:
        out["light_dir"] = ld
        out["sources"]["light_dir"] = f"shots.light（{ld_n}/{len(mine)} 镜）"
    elif ld_mixed:
        out["conflicts"].append(f"镜头里光向不一致（{dict(lights)}），不写 light_dir")

    # 与关键词猜测对照：不一致 = 场景资产图上最可能出错的那一类（模型照 space 词画露天）
    guess = guess_space_type((slots.get("space") or "") + " " + getattr(scene, "name", ""))
    if st and guess:
        out["agree"]["space_type"] = (st == guess)
    # 与 light 槽里的时段词对照（"Night, dim, sickly green" → night）
    _lw = (slots.get("light") or "").lower()
    _light_tod = ("night" if ("night" in _lw or "夜" in _lw) else
                  "day" if ("day" in _lw or "daylight" in _lw or "日" in _lw) else "")
    if tod and _light_tod:
        out["agree"]["tod"] = (tod == _light_tod)
        if tod != _light_tod:
            out["conflicts"].append(
                f"镜头时段={tod} 但场景 light 槽写的是 {_light_tod}（{slots.get('light','')[:40]}）")

    # 自带照明的场景（顶灯盘/吊灯/灯管）：再叠"侧光锁"会跟内置光源打架。
    # P48 病房实测就是这样——加了侧光段重出后，画面被天花板灯盘压住，看不出主光方向（#429r 验收）。
    _pt = f"{getattr(scene, 'base_prompt', '') or ''} {slots.get('light') or ''}".lower()
    out["fixtures"] = [w for w in _FIXTURE_WORDS if w in _pt][:3]
    out["notes"] = []
    if out["fixtures"] and out["light_dir"]:
        out["notes"].append(
            "场景自带照明（" + "/".join(out["fixtures"]) + "）：光向锁会跟内置光源打架，采用时不写 light_lock")
    return out


def preview(db, project_id: int) -> list[dict]:
    """整个项目的场景槽位预览（只读，不改任何东西）。"""
    from ..db import Scene
    rows = db.scalars(select(Scene).where(Scene.project_id == project_id)).all()
    out = []
    for sc in rows:
        d = derive_scene(db, sc)
        try:
            slots = json.loads(sc.prompt_json or "{}")
        except Exception:
            slots = {}
        out.append({
            "scene_id": sc.id, "name": sc.name,
            "space": slots.get("space", ""), "light": slots.get("light", ""),
            "space_type": d["space_type"], "tod": d["tod"], "light_dir": d["light_dir"],
            "support": d["support"], "sources": d["sources"],
            "conflicts": d["conflicts"], "agree": d["agree"],
            "fixtures": d.get("fixtures") or [], "notes": d.get("notes") or [],
            # 已落库的采用状态
            "space_lock": (slots.get("space_lock") or ""),
            "light_lock": (slots.get("light_lock") or ""),
            "has_derived": all(k in slots for k in ("space_type", "tod")),
        })
    return out


def apply_scene(db, scene, *, adopt: bool = False, revert: bool = False) -> dict:
    """把派生值写进 scene.prompt_json。

    adopt=False（默认）：只**记录**派生值（space_type/tod/light_dir），不改画面；
    adopt=True：额外写 `space_lock` / `light_lock`，让 assemble_scene_prompt 用结构值
                替代关键词猜测（这一步会改提示词，返回 diff 供核对）；
    revert=True：把派生键与 lock 全部摘掉，回到原样。
    """
    from ..db import Project
    from ..style_presets import assemble_scene_prompt

    try:
        slots = json.loads(scene.prompt_json or "{}")
    except Exception:
        slots = {}
    before = scene.base_prompt or ""
    d = derive_scene(db, scene)

    if revert:
        for k in ("space_type", "tod", "light_dir", "space_lock", "light_lock", "_derived"):
            slots.pop(k, None)
    else:
        for k in SCENE_DERIVED_KEYS:
            if d.get(k):
                slots[k] = d[k]
            else:
                slots.pop(k, None)      # 冲突/无源的键不留在 slots 里冒充
        slots["_derived"] = {k: v for k, v in (d.get("sources") or {}).items()}
        if adopt:
            if d.get("space_type") in ("interior", "exterior"):
                slots["space_lock"] = d["space_type"]
            # 自带照明的场景不写 light_lock（写了会跟顶灯盘抢主光，P48 病房实测）
            if d.get("light_dir") and not d.get("fixtures"):
                slots["light_lock"] = d["light_dir"]
            else:
                slots.pop("light_lock", None)
        else:
            slots.pop("space_lock", None)
            slots.pop("light_lock", None)

    scene.prompt_json = json.dumps(slots, ensure_ascii=False)
    p = db.get(Project, scene.project_id)
    preset = (p.style_preset if p else "") or "anime_2d"
    lifelike = bool(p.lifelike) if p else True
    scene.base_prompt = assemble_scene_prompt(
        dict(slots), preset, lifelike, fallback_subject=scene.name or "")
    after = scene.base_prompt
    return {
        "scene_id": scene.id, "name": scene.name, "derived": d,
        "changed": before.strip() != after.strip(),
        "before_len": len(before), "after_len": len(after),
        "fixtures": d.get("fixtures") or [], "notes": d.get("notes") or [],
        # 只回差异段，避免整段提示词刷屏
        "added": _added_fragments(before, after),
    }


def _added_fragments(before: str, after: str) -> list[str]:
    """按逗号切段，找出 after 里新增的段（用于人眼核对"到底加了什么"）。"""
    a = {x.strip() for x in re.split(r"[，,]", before or "") if x.strip()}
    b = [x.strip() for x in re.split(r"[，,]", after or "") if x.strip()]
    return [x for x in b if x not in a][:6]
