"""dimensions.com 抓取结果 → 我们自己的锚数据（#321b 第 2 步）。

三个产出：
  docs/dimensions_com_elements.csv  逐件明细（自己的原始数据集，可复查）
  docs/scale_anchors_dimcom.csv     可直接 import 的锚（中文类型名 + 限定词，如"双人沙发""立柱洗手盆"）
  stdout                            与现库同类型的数值对比（看偏差）

规则：
  * 类型 = slug 里最后一个可识别名词；再取一个限定词（double/corner/wall…）组合成中文名
  * 同名中文类型需 ≥2 件样本，且落在该类型的合理尺寸带内（避免"窗 7.6cm"这种单条坏数据）
  * 与现库重名的直接跳过（不覆盖出厂值）
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import statistics
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "docs" / "dimensions_com_raw.json"
OUT_ELEM = ROOT / "docs" / "dimensions_com_elements.csv"
OUT_ANCHOR = ROOT / "docs" / "scale_anchors_dimcom.csv"

# 类型名词（会进中文名，且是"守比例"的对象）
NOUN = {
    "armchair": "扶手椅", "bench": "长凳", "sofa": "沙发", "couch": "沙发", "ottoman": "脚凳",
    "chaise": "贵妃榻", "stool": "凳子", "bed": "床", "crib": "婴儿床", "table": "桌子",
    "desk": "书桌", "island": "中岛", "shelf": "搁架", "bookcase": "书架", "bookshelf": "书架",
    "wardrobe": "衣柜", "dresser": "斗柜", "closet": "衣橱", "vanity": "梳妆台", "mirror": "镜子",
    "sink": "洗手盆", "washbasin": "洗手盆", "toilet": "马桶", "urinal": "小便器",
    "bathtub": "浴缸", "tub": "浴缸", "faucet": "龙头", "refrigerator": "冰箱", "fridge": "冰箱",
    "oven": "烤箱", "stove": "灶台", "hood": "抽油烟机", "microwave": "微波炉",
    "dishwasher": "洗碗机", "washer": "洗衣机", "dryer": "烘干机", "television": "电视",
    "monitor": "显示器", "laptop": "笔记本", "tablet": "平板", "speaker": "音箱",
    "printer": "打印机", "camera": "相机", "sconce": "壁灯", "chandelier": "吊灯",
    "door": "门", "window": "窗", "staircase": "楼梯", "railing": "栏杆", "ladder": "梯子",
    "elevator": "电梯", "escalator": "扶梯", "hydrant": "消防栓", "bollard": "石墩",
    "mailbox": "信箱", "kiosk": "报刊亭", "basketball": "篮球", "volleyball": "排球",
    "helmet": "头盔", "suitcase": "行李箱", "backpack": "背包", "stroller": "婴儿车",
    "wheelchair": "轮椅", "bicycle": "自行车", "motorcycle": "摩托车", "car": "汽车",
    "bus": "公交车", "truck": "卡车", "train": "火车", "airplane": "飞机",
    "surfboard": "冲浪板", "skateboard": "滑板", "snowboard": "滑雪板",
}

# 限定词（拼在名词前）
QUAL = {
    "double": "双人", "triple": "三人", "single": "单人", "twin": "单人", "queen": "大号",
    "king": "特大", "kids": "儿童", "children": "儿童", "corner": "转角", "sectional": "组合",
    "wall": "壁挂", "mounted": "壁挂", "pedestal": "立柱", "undermount": "台下",
    "drop": "台上", "freestanding": "独立", "folding": "折叠", "round": "圆形", "oval": "椭圆",
    "square": "方形", "rectangular": "长方形", "bar": "吧台", "dining": "",
    "coffee": "茶几", "side": "边几", "end": "边几", "night": "床头", "bunk": "上下铺",
    "loft": "高架", "changing": "换尿布", "outdoor": "户外", "bathroom": "浴室",
    "kitchen": "厨房", "ceiling": "吊顶", "portable": "便携", "stackable": "可叠放",
}

# 每类允许的尺寸带 (lo 下界, hi 上界, 最大外形至少要多大) —— 防单条坏数据
BAND = {
    "扶手椅": (60, 130, 70), "长凳": (30, 250, 35), "沙发": (60, 400, 70), "脚凳": (30, 120, 35),
    "贵妃榻": (60, 220, 70), "凳子": (25, 120, 30), "床": (80, 250, 90), "婴儿床": (60, 180, 70),
    "桌子": (40, 350, 50), "书桌": (60, 250, 70), "中岛": (80, 400, 90), "搁架": (40, 300, 45),
    "书架": (50, 300, 55), "衣柜": (50, 350, 60), "斗柜": (40, 250, 45), "衣橱": (50, 350, 60),
    "梳妆台": (40, 220, 45), "镜子": (20, 250, 25), "洗手盆": (20, 120, 25), "马桶": (30, 120, 50),
    "小便器": (30, 120, 45), "浴缸": (30, 250, 90), "龙头": (10, 60, 12), "冰箱": (40, 250, 90),
    "烤箱": (30, 120, 40), "灶台": (30, 150, 40), "抽油烟机": (40, 150, 50), "微波炉": (25, 90, 30),
    "洗碗机": (40, 120, 45), "洗衣机": (40, 120, 45), "烘干机": (30, 120, 40), "电视": (20, 400, 25),
    "显示器": (15, 120, 20), "笔记本": (20, 60, 25), "平板": (15, 45, 18), "音箱": (5, 150, 8),
    "打印机": (15, 150, 20), "相机": (5, 40, 8), "壁灯": (5, 100, 8), "吊灯": (20, 200, 25),
    "门": (60, 350, 190), "窗": (40, 400, 50), "楼梯": (40, 600, 60), "栏杆": (40, 200, 60),
    "梯子": (40, 400, 60), "电梯": (80, 400, 90), "扶梯": (50, 400, 60), "消防栓": (30, 120, 35),
    "石墩": (20, 120, 25), "信箱": (20, 150, 25), "报刊亭": (80, 400, 90), "篮球": (15, 30, 18),
    "排球": (15, 30, 18), "头盔": (15, 40, 18), "行李箱": (30, 100, 35), "背包": (20, 80, 25),
    "婴儿车": (40, 140, 45), "轮椅": (40, 140, 45), "自行车": (40, 220, 50),
    "摩托车": (80, 260, 90), "汽车": (100, 700, 120), "公交车": (200, 1500, 250),
    "卡车": (200, 2000, 250), "火车": (200, 3000, 250), "飞机": (500, 9000, 600),
    "冲浪板": (40, 400, 50), "滑板": (30, 150, 35), "滑雪板": (40, 250, 45),
}

EN_OF = {v: k for k, v in NOUN.items()}
BAD_TOKENS = {"heights", "height", "dimensions", "sizes", "size", "distance", "slope",
              "clearance", "guide", "standards", "typical", "profile", "templates",
              "layout", "layouts", "drawings", "drawing", "plan", "plans", "spacing",
              "clearances", "turn", "turning", "radius", "clearances"}


def fmt(x: float) -> str:
    return str(int(round(x))) if abs(x - round(x)) < 0.05 else f"{x:.1f}"


def name_and_type(slug: str) -> tuple[str, str] | None:
    """返回 (中文类型名, 类型名词)。"""
    words = [w for w in re.split(r"[-_]", slug.lower()) if w and not w.isdigit()]
    noun_i = None
    for i in range(len(words) - 1, -1, -1):
        if words[i] in NOUN:
            noun_i = i
            break
    if noun_i is None:
        return None
    noun = NOUN[words[noun_i]]
    # 固定搭配（不能简单拼接的）
    PHRASE = {("coffee", "table"): "茶几", ("side", "table"): "边几",
              ("end", "table"): "边几", ("night", "stand"): "床头柜",
              ("vanity", "table"): "梳妆台", ("double", "sink"): "双盆洗手盆",
              ("double", "vanity"): "双盆梳妆台", ("double", "washbasin"): "双盆洗手盆"}
    qual = ""
    for i in range(max(0, noun_i - 2), noun_i):
        pair = (words[i], words[noun_i])
        if pair in PHRASE:
            return PHRASE[pair], noun
    for w in words[:noun_i]:
        if QUAL.get(w):
            qual = QUAL[w]
            break
    return qual + noun, noun


def cue(typ: float) -> str:
    if typ < 35:
        return "hand-sized"
    if typ < 60:
        return "knee-high"
    if typ < 95:
        return "waist-high"
    if typ < 130:
        return "waist to chest height"
    if typ < 190:
        return "near an adult's height"
    return "taller or wider than a person"


def main() -> int:
    raw = json.loads(RAW.read_text(encoding="utf-8"))
    elems, groups = [], {}
    for r in raw:
        slug = r["slug"]
        if set(re.split(r"[-_]", slug.lower())) & BAD_TOKENS:
            continue
        overall = r.get("overall") or []
        vals = [v for v in overall if v > 0] or [v for v in r.get("cms", []) if v > 0]
        if not vals or max(vals) > 6000:
            continue
        nt = name_and_type(slug)
        if not nt:
            continue
        zh, noun = nt
        band = BAND.get(noun)
        if not band:
            continue
        lo, hi = min(vals), max(vals)
        # 进锚库的条件：≥2 个方向有数（只有高度会把"长凳 45cm"当成整体尺寸）+ 落在类型尺寸带内
        used = (len(vals) >= 2 and lo >= band[0] * 0.9 and hi <= band[1] * 1.2
                and hi >= band[2] * 0.7)
        title = re.sub(r"\s*Dimensions?\s*&?\s*Drawings?\s*$", "", r.get("title") or "", flags=re.I).strip()
        title = title or slug.replace("-", " ").title()
        elems.append({"slug": slug, "name": title, "type_zh": zh, "noun_zh": noun,
                      "h_w_d_cm": "×".join(fmt(v) for v in overall) if overall else "",
                      "lo_cm": round(lo, 1), "hi_cm": round(hi, 1), "dims_count": len(vals),
                      "used_in_anchor": "Y" if used else "", "url": r["url"]})
        if used:
            groups.setdefault(zh, []).append({"span": hi, "lo": lo, "title": title,
                                              "noun": noun, "url": r["url"]})

    anchors = []
    for zh, items in groups.items():
        if len(items) < 2:
            continue
        spans = sorted(i["span"] for i in items)
        med = statistics.median(spans)
        kept = [i for i in items if med / 2.5 <= i["span"] <= med * 2.5]
        if len(kept) < 2:
            continue
        kspans = sorted(i["span"] for i in kept)
        lo, hi = min(kspans), max(kspans)
        typ = statistics.median(kspans)
        noun = kept[0]["noun"]
        sizes = " / ".join(fmt(s) for s in kspans)
        anchors.append({
            "id": "dimc_" + re.sub(r"[^a-z0-9]+", "_", EN_OF.get(noun, noun)).strip("_")
                   + ("_" + hashlib.md5(zh.encode()).hexdigest()[:4] if zh != noun else ""),
            "kind": "object", "zh": zh, "en": EN_OF.get(noun, noun),
            "lo": round(lo, 1), "hi": round(hi, 1), "typ": round(typ, 1),
            "hint": f"{cue(typ)}, overall {fmt(typ)} cm typical ({len(kept)} real products)",
            "src": f"dimensions.com 实测 {len(kept)} 件（{sizes} cm）",
            "_n": len(kept), "_noun": noun,
        })
    anchors.sort(key=lambda a: (-a["_n"], a["zh"]))

    try:
        with urllib.request.urlopen("http://127.0.0.1:8766/api/scale-anchors/export?fmt=json", timeout=30) as r:
            cur = json.loads(r.read().decode("utf-8"))["items"]
    except Exception:
        cur = []
    cur = [a for a in cur if not str(a.get("id", "")).startswith("dimc_")]   # 自己的 dimc_ 条目不算重名
    have = {re.sub(r"[\s_\-]", "", x) for a in cur for x in (a.get("zh") or [])}
    new = [a for a in anchors if re.sub(r"[\s\-]", "", a["zh"]) not in have]

    # 与现库同名条目的数值对比（看我们的出厂区间是否偏离实测）
    by_zh_cur = {}
    for a in cur:
        for x in a.get("zh") or []:
            by_zh_cur.setdefault(re.sub(r"[\s_\-]", "", x), a)
    cmp_rows = []
    for a in anchors:
        old = by_zh_cur.get(re.sub(r"[\s\-]", "", a["zh"]))
        if not old:
            continue
        d_lo = a["lo"] - old["lo"]
        d_hi = a["hi"] - old["hi"]
        cmp_rows.append({
            "zh": a["zh"], "samples": a["_n"],
            "dimcom_lo": a["lo"], "dimcom_hi": a["hi"], "dimcom_typ": a["typ"],
            "lib_lo": old["lo"], "lib_hi": old["hi"], "lib_typ": old["typ"],
            "delta_lo_pct": round(d_lo / max(old["lo"], 0.1) * 100, 1),
            "delta_hi_pct": round(d_hi / max(old["hi"], 0.1) * 100, 1),
            "flag": "偏离>30%" if (abs(d_lo) / max(old["lo"], 0.1) > 0.3
                                  or abs(d_hi) / max(old["hi"], 0.1) > 0.3) else "基本一致",
        })
    cmp_rows.sort(key=lambda r: -max(abs(r["delta_lo_pct"]), abs(r["delta_hi_pct"])))

    OUT_ELEM.parent.mkdir(parents=True, exist_ok=True)
    with OUT_ELEM.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["slug", "name", "type_zh", "noun_zh", "h_w_d_cm",
                                          "lo_cm", "hi_cm", "dims_count", "used_in_anchor", "url"])
        w.writeheader()
        w.writerows(elems)
    with OUT_ANCHOR.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id", "kind", "zh", "en", "lo", "hi", "typ", "hint", "src"])
        w.writeheader()
        w.writerows([{k: a[k] for k in ("id", "kind", "zh", "en", "lo", "hi", "typ", "hint", "src")} for a in new])

    print(f"逐件明细 {len(elems)} 件 → {OUT_ELEM}")
    print(f"类型组 {len(anchors)} 组；重名跳过 {len(anchors) - len(new)}；待导入 {len(new)} 条 → {OUT_ANCHOR}")
    for a in anchors:
        tag = "✅新" if a in new else "⏭已有"
        print(f"   {a['zh']:<8} n={a['_n']:<2} {a['lo']:>7}~{a['hi']:<7} typ {a['typ']:<6} {tag}")
    if cmp_rows:
        p_cmp = ROOT / "docs" / "dimensions_com_vs_library.csv"
        with p_cmp.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(cmp_rows[0].keys()))
            w.writeheader()
            w.writerows(cmp_rows)
        print(f"\n与现库同名对比 {len(cmp_rows)} 条 → {p_cmp}")
        for r in cmp_rows:
            print(f"   {r['zh']:<8} 实测 {r['dimcom_lo']}~{r['dimcom_hi']} / 库 {r['lib_lo']}~{r['lib_hi']}"
                  f"  Δ{r['delta_lo_pct']:+.0f}%/{r['delta_hi_pct']:+.0f}%  {r['flag']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())