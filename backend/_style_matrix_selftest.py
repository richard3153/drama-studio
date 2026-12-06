# -*- coding: utf-8 -*-
"""风格矩阵自测：57 个风格预设逐个跑完整组装链路，查串味/缺词/预算超限。

不烧 GPU，只跑确定性代码：
  style_lock / style_family / shot_style_short / style_lock_for(4 kinds)
  style_vocab_positive(3 种上下文) / style_vocab_negative
  quality_suffix(3 变体) / anti_over_render_neg / assemble_shot_prompt

断言分两级：
  FAIL —— 会产生错画（正负互斥、人像词漏进道具/场景、链路返回空）
  WARN —— 会削弱画风（无专属词库、短锁超预算、词库孤儿）

用法：python _style_matrix_selftest.py [-v]
"""
import re
import sys

from app.style_presets import (SHOT_STYLE_SHORT, STYLE_FAMILY, STYLE_PRESETS,
                               _CHAR_WORD_RE, _SHOT_QUALITY_BY_FAM,
                               anti_over_render_neg, assemble_shot_prompt,
                               get_style, quality_suffix, shot_style_short,
                               style_family, style_lock_for)
from app.style_vocab import (FAMILY_VOCAB, GENRE_VOCAB, PRESET_VOCAB,
                             style_vocab_negative, style_vocab_positive)
from app.services.prompt_clean import dedupe_prompt

VERBOSE = "-v" in sys.argv
FAMS = {"anime", "3d", "paint", "photo"}

# 分镜上下文：外景/特效/内景，用来验"按镜头取类"是否缺词
CTX = {
    "内景特写": ("style",),
    "外景全景": ("style", "atmosphere"),
    "特效镜": ("style", "fx"),
}

SHOT_SLOTS = {
    "subject_action": "护士猛地抬头，手里的托盘滑落",
    "light": "冷白病房顶灯，床栏投死硬阴影",
    "shot_size": "中景",
    "camera": "handheld follow",
    "composition": "rule of thirds, subject left",
}
SCENE_CONCEPT = "ICU 病房，铝合金床栏，输液架，监护仪绿光"
CHAR_LOOKS = ["male, 30s, patient gown, messy black hair"]

ANIME_HINT = re.compile(r"anime|cel shad|manga|cartoon|lineart|line art", re.I)
PHOTO_HINT = re.compile(r"photoreal|photograph|raw photo|film grain|skin pores?", re.I)


def words(s: str) -> int:
    return len([w for w in (s or "").split(",") if w.strip()])


def check(key: str) -> tuple[list[str], list[str]]:
    """返回 (fails, warns)"""
    F, W = [], []
    st = get_style(key)
    lock = st["style_lock"]

    # --- 基础字段 ---
    for fld in ("style_lock", "label", "category", "motion_hint"):
        if not (st.get(fld) or "").strip():
            F.append(f"{fld} 为空")
    if not (60 <= len(lock) <= 230):
        W.append(f"style_lock 长度异常 {len(lock)}")

    # --- family 必须是显式登记，不能吃默认回落 ---
    if key not in STYLE_FAMILY:
        F.append("未登记 STYLE_FAMILY（会静默按 anime 族注入负面）")
    fam = style_family(key)
    if fam not in FAMS:
        F.append(f"family 非法 {fam}")

    # --- 分镜短锁 ---
    if key not in SHOT_STYLE_SHORT:
        W.append("无分镜短锁，回落 style_lock 前三块")
    sshort = shot_style_short(key)
    if not sshort:
        F.append("shot_style_short 为空")
    elif words(sshort) > 14:
        W.append(f"分镜短锁 {words(sshort)} 块，偏长（77-token 预算）")

    # --- 词库三上下文 ---
    for name, kinds in CTX.items():
        v = style_vocab_positive(key, kinds=kinds)
        if not v.strip():
            F.append(f"词库为空（{name}）")
        elif len(v) > 420:
            W.append(f"词库偏长（{name} {len(v)} 字符）")
    neg = style_vocab_negative(key)
    if not neg.strip():
        F.append("风格负向词为空")

    # --- 正负互斥（串味检查）---
    neg_l = neg.lower()
    if fam in ("anime", "3d", "paint"):
        if "anime, cartoon" in neg_l:
            F.append("动漫/3D/绘画族却用写实族的『禁动漫』负面（自压画风）")
    if fam == "photo":
        # 写实族正向不得带动漫锚，否则自己把自己画成动漫
        if ANIME_HINT.search(lock):
            F.append("写实族 style_lock 含动漫词")
    if fam == "3d":
        if re.search(r"cgi plastic|3d render look|plastic skin", neg_l):
            F.append("3D 族负面含反 CGI 词")
        # 真实生成时 style_vocab_negative 与 anti_over_render_neg 会合并注入，
        # 所以"反写实"兜底查两者并集，不要只看单张表
        if not re.search(r"photographic realism|live-action photo", (neg + " " + anti_over_render_neg(key)).lower()):
            F.append("3D 族负面缺『反写实』兜底（两表并集都没有）")

    # --- 人像词不得漏进道具/场景 ---
    for kind in ("prop", "scene"):
        lk = style_lock_for(kind, key)
        if not lk.strip():
            F.append(f"style_lock_for({kind}) 为空")
            continue
        leak = [w for w in lk.split(",") if w.strip() and _CHAR_WORD_RE.search(w)]
        # ENV_LOCK_TAIL 里 3d 场景允许 "stylized 3D animation render"，不含人形词
        if leak:
            F.append(f"{kind} 锁漏人物词：{leak[0].strip()[:40]}")
    ch_lock = style_lock_for("character", key)
    if not ch_lock.strip():
        F.append("style_lock_for(character) 为空")

    # --- 画质尾巴 / 去过度渲染 ---
    from app.style_presets import _QUALITY_OVERRIDE, quality_suffix as _qs
    for label, kw in (("human", {}), ("env", {"human": False}), ("compact", {"compact": True})):
        q = _qs(key, **kw)
        if not q.strip():
            F.append(f"quality_suffix({label}) 为空")
    compact = _qs(key, compact=True)
    if key not in _QUALITY_OVERRIDE and compact != _SHOT_QUALITY_BY_FAM[fam]:
        F.append("分镜精简画质尾与族不匹配")
    # 载体词回归锁：除油画/厚涂/数字插画系，尾巴里不该出现画布纹理
    CANVAS_OK = {"oil_painting", "thick_paint", "anime_thick", "fantasy_art",
                 "dark_gothic", "xianxia"}
    if key not in CANVAS_OK:
        for q in (_qs(key), _qs(key, human=False), compact):
            if "canvas" in q.lower():
                F.append(f"画质尾含 canvas 纹理（{key} 不是油画画种）")
                break
    aneg = anti_over_render_neg(key)
    if not aneg.strip():
        F.append("anti_over_render_neg 为空")
    elif fam == "3d" and re.search(r"cgi plastic|3d render look", aneg.lower()):
        F.append("3D 族去过度渲染负面含反 CGI 词")

    # --- 端到端：分镜首帧组装 ---
    p = assemble_shot_prompt(SHOT_SLOTS, key, SCENE_CONCEPT, CHAR_LOOKS)
    if not p.strip():
        F.append("assemble_shot_prompt 为空")
    else:
        if len(p) > 2200:
            W.append(f"首帧提示词 {len(p)} 字符，超预算")
        d = dedupe_prompt(p)
        if len(d) < len(p) * 0.93:
            W.append(f"组装串有 {len(p) - len(d)} 字符重复（去重后 {len(d)}）")

    # --- 空镜（无角色）也要能出 ---
    pe = assemble_shot_prompt(SHOT_SLOTS, key, SCENE_CONCEPT, [])
    if not pe.strip():
        F.append("空镜 assemble_shot_prompt 为空")

    # --- 另外三条资产出口：风格锚必须真的落到串里 ---
    from app.style_presets import (assemble_character_prompt,
                                   assemble_prop_prompt, assemble_scene_prompt)
    anchor = sshort.split(",")[0].strip()

    scene_slots = {"space": SCENE_CONCEPT, "era": "现代都市清晨",
                   "elements": "铝合金床栏, 输液架", "light": "冷白顶灯"}
    sp = assemble_scene_prompt(scene_slots, key)
    if not sp.strip():
        F.append("assemble_scene_prompt 为空")
    else:
        # 用"场景锁自己的首块"做锚，而不是分镜短锁：场景走的是完整锁，
        # 短锁是重写过的定调锚，两者本来就不是同一串
        scene_anchor = style_lock_for("scene", key).split(",")[0].strip()
        if scene_anchor and scene_anchor.lower() not in sp.lower():
            W.append(f"场景串里找不到场景锁首块『{scene_anchor[:36]}』")
    if "person" in sp.lower() or "character" in sp.lower():
        F.append("场景串里出现人物词")

    prop_slots = {"name": "碎屏手机", "desc": "黑色机身，屏幕裂纹如蛛网",
                  "material": "玻璃与金属", "context": "摊在病床床单上"}
    pp = assemble_prop_prompt(prop_slots, key)
    if not pp.strip():
        F.append("assemble_prop_prompt 为空")
    if "person" in pp.lower() or "character" in pp.lower():
        F.append("道具串里出现人物词")

    char_slots = {"identity": "24 岁中国青年，病号服，黑发凌乱，脸色苍白",
                  "build": "瘦削", "eyes": "疲惫双眼", "hair": "凌乱黑发",
                  "outfit": "蓝白条纹病号服", "palette": "冷白与灰蓝"}
    cp = assemble_character_prompt(char_slots, key)
    if not cp.strip():
        F.append("assemble_character_prompt 为空")
    if len(cp) > 4000:
        W.append(f"角色串 {len(cp)} 字符超长")

    # --- 词库覆盖 ---
    if key not in PRESET_VOCAB:
        W.append(f"无专属词库，吃 {fam} 族兜底")

    return F, W


def main() -> int:
    keys = sorted(STYLE_PRESETS)
    print(f"风格预设 {len(keys)} 个 · family 分布 "
          f"{ {f: sum(1 for k in keys if style_family(k) == f) for f in sorted(FAMS)} }\n")

    total_f = total_w = 0
    rows = []
    for k in keys:
        F, W = check(k)
        total_f += len(F)
        total_w += len(W)
        rows.append((k, F, W))
        if F or (VERBOSE and W):
            tag = "FAIL" if F else "warn"
            print(f"[{tag}] {k:22s} {STYLE_PRESETS[k]['label']}")
            for x in F:
                print(f"       ✗ {x}")
            for x in W:
                print(f"       · {x}")
    print(f"\n汇总：{len(keys)} 风格，FAIL {total_f} 条，WARN {total_w} 条")

    # --- 数据一致性（词库/预设互为子集）---
    print("\n=== 数据一致性 ===")
    orphan = sorted(set(PRESET_VOCAB) - set(STYLE_PRESETS))
    if orphan:
        print(f"  FAIL PRESET_VOCAB 有孤儿（预设不存在）: {orphan}")
        total_f += len(orphan)
    fam_orphan = sorted(set(STYLE_FAMILY) - set(STYLE_PRESETS))
    if fam_orphan:
        print(f"  WARN STYLE_FAMILY 有孤儿: {fam_orphan}")
    short_orphan = sorted(set(SHOT_STYLE_SHORT) - set(STYLE_PRESETS))
    if short_orphan:
        print(f"  WARN SHOT_STYLE_SHORT 有孤儿: {short_orphan}")
    no_vocab = [k for k in keys if k not in PRESET_VOCAB]
    print(f"  无专属词库 {len(no_vocab)} 个：{no_vocab}")
    print(f"  题材词库 {len(GENRE_VOCAB)} 个；族词库 {sorted(FAMILY_VOCAB)}")

    # --- 题材 × 风格 交叉：任意组合不得抛异常且非空 ---
    print("\n=== 题材×风格 交叉（抽查全组合不抛错） ===")
    bad = 0
    from app.style_vocab import combined_shot_vocab
    for k in keys:
        for g in GENRE_VOCAB:
            try:
                v = combined_shot_vocab(k, g, preset_kinds=("style",), rotate=3, max_hooks=1)
            except Exception as e:
                print(f"  FAIL {k} × {g}: {e}")
                bad += 1
                continue
            if not v.strip():
                print(f"  FAIL {k} × {g}: 空 vocab")
                bad += 1
    print(f"  {len(keys)}×{len(GENRE_VOCAB)} = {len(keys) * len(GENRE_VOCAB)} 组合，"
          f"异常/空 {bad} 个")

    print(f"\n最终：FAIL {total_f} · WARN {total_w} · 交叉异常 {bad}")
    return 1 if (total_f or bad) else 0


if __name__ == "__main__":
    sys.exit(main())