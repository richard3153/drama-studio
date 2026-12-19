"""dimensions.com 抓取器（#321b）：从 sitemap 选常用物品页 → 解析 meta description 里的真实尺寸。

只读页面 meta 描述里的公制数值（事实性尺寸），不下载图片、不复制正文文案。
用法：
    python tools/scrape_dimensions_com.py --test            # 5 条试跑，只打印
    python tools/scrape_dimensions_com.py --limit 600       # 正式跑，写 docs/dimensions_com_raw.json
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SITEMAP = Path(r"C:\Users\xuanc\AppData\Local\Temp\dimcom_sitemap.xml")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# 只抓与"出图比例守卫"相关的实体：家具 / 洁具 / 家电 / 工具 / 运动 / 交通 / 城市构件 / 日常器物
WANT = """
table desk chair stool bench sofa couch bed mattress dresser drawer cabinet wardrobe closet
shelf bookshelf bookcase sideboard credenza nightstand ottoman armchair recliner chaise
counter countertop island sink faucet toilet urinal bathtub shower stall mirror vanity
refrigerator fridge freezer oven stove cooktop range hood microwave dishwasher washer dryer
tv television monitor laptop tablet phone keyboard mouse printer speaker headphone camera
lamp chandelier sconce pendant ceiling-fan fan heater radiator air-conditioner thermostat
door doorway window staircase stair step railing handrail balcony ladder elevator escalator
ramp curb sidewalk crosswalk parking hydrant bench bollard sign traffic-light streetlight
trash dumpster mailbox kiosk bus-shelter bench bench phone-booth atm vending-machine
bottle can jar cup mug glass plate bowl pot pan kettle toaster blender mixer coffee-maker
rice-cooker grill barbeque cooler bucket basket crate box carton pallet ladder toolbox
hammer drill saw wrench screwdriver screw bolt nut washer bearing pipe valve
suitcase backpack luggage duffel bag purse wallet umbrella stroller wheelchair crutch
bicycle bike motorcycle scooter car bus truck van train tram airplane helicopter boat
surfboard skateboard snowboard ski tennis basketball soccer football volleyball racket bat golf baseball hockey
helmet glove boot shoe mask goggles
tree shrub planter flowerpot bench fence gate
""".replace("\n", " ").split()

WANT = sorted({w for w in WANT if w})

COLL = re.compile(r"(\d+(?:\.\d+)?)\s*(?:\"|”|in)\s*(?:x|×|\|)?\s*\(?(\d+(?:\.\d+)?)\s*cm\)?", re.I)
ANY_CM = re.compile(r"(\d+(?:\.\d+)?)\s*(?:\"|”|in)\s*(?:\(|（)\s*(\d+(?:\.\d+)?)\s*cm", re.I)
DESC = re.compile(r'<meta\s+content="([^"]*)"\s+name="description"', re.I)
DESC2 = re.compile(r'<meta\s+name="description"\s+content="([^"]*)"', re.I)
TITLE = re.compile(r"<title>([^<]*)</title>", re.I)
OVERALL = re.compile(
    r"overall\s+height\s+of\s+(\d+(?:\.\d+)?)\s*(?:\"|”)\s*\((\d+(?:\.\d+)?)\s*cm\)"
    r"(?:\s*,\s*(?:an?\s+)?(?:overall\s+)?width\s+of\s+(\d+(?:\.\d+)?)\s*(?:\"|”)\s*\((\d+(?:\.\d+)?)\s*cm\))?"
    r"(?:\s*,?\s*(?:and\s+)?(?:a\s+)?(?:total\s+)?depth\s+of\s+(\d+(?:\.\d+)?)\s*(?:\"|”)\s*\((\d+(?:\.\d+)?)\s*cm\))?",
    re.I)


SIZE_SUFFIX = {"large", "small", "medium", "xl", "xxl", "mini", "wide", "narrow",
               "short", "tall", "taller", "low", "long", "big", "compact", "slim",
               "standard", "double", "single", "king", "queen", "full", "twin"}


def slug_words(slug: str) -> list[str]:
    return [w for w in re.split(r"[-_]", slug) if w]


def base_slug(slug: str) -> str:
    words = slug_words(slug)
    while len(words) > 1 and (words[-1] in SIZE_SUFFIX or words[-1].isdigit()):
        words.pop()
    return "-".join(words)


def match_kw(words: list[str]) -> str | None:
    """整词 / 复数匹配，避免 bag→bilbo-baggins 这类噪声。"""
    for w in WANT:
        forms = {w, w + "s", w + "es"}
        for x in words:
            if x in forms:
                return w
    return None


def pick_urls(limit: int) -> list[tuple[str, str]]:
    xml = SITEMAP.read_text(encoding="utf-8", errors="ignore")
    urls = re.findall(r"<loc>(https://www\.dimensions\.com/element/[^<]+)</loc>", xml)
    buckets: dict[str, list[str]] = {w: [] for w in WANT}
    seen_base: set[str] = set()
    for u in urls:
        slug = u.rsplit("/", 1)[-1].lower()
        kw = match_kw(slug_words(slug))
        if not kw:
            continue
        b = base_slug(slug)
        if b in seen_base:          # 同一件物品的 large/small 变体只留一个
            continue
        seen_base.add(b)
        buckets[kw].append(u)
    # 关键词轮转取样，保证每个关键词都有机会
    picked: list[tuple[str, str]] = []
    seen: set[str] = set()
    keys = [k for k in WANT if buckets.get(k)]
    random.seed(20261219)
    idx = 0
    guard = 0
    while len(picked) < limit and guard < 200000:
        guard += 1
        k = keys[idx % len(keys)]
        idx += 1
        pool = buckets[k]
        take = 0
        while pool and take < 2:
            u = pool.pop(random.randrange(len(pool)))
            if u in seen:
                continue
            seen.add(u)
            picked.append((u, k))
            take += 1
    return picked[:limit]


def parse(page: str) -> dict:
    m = DESC.search(page) or DESC2.search(page)
    if not m:
        return {}
    desc = m.group(1).replace("&quot;", '"').replace("&#x27;", "'").replace("&amp;", "&")
    cms = [float(c) for _, c in ANY_CM.findall(desc)]
    ov = OVERALL.search(desc)
    overall = None
    if ov:
        tri = [float(ov.group(2))]
        if ov.group(4):
            tri.append(float(ov.group(4)))
        if ov.group(6):
            tri.append(float(ov.group(6)))
        overall = tri
    t = TITLE.search(page)
    title = (t.group(1).split("|")[0].strip() if t else "")
    return {"desc": desc, "cms": cms, "overall": overall, "title": title}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--limit", type=int, default=600)
    ap.add_argument("--sleep", type=float, default=0.9)
    ap.add_argument("--out", default=str(ROOT / "docs" / "dimensions_com_raw.json"))
    args = ap.parse_args()

    targets = pick_urls(5 if args.test else args.limit)
    print(f"目标 {len(targets)} 页", flush=True)
    rows, fails = [], 0
    for i, (u, kw) in enumerate(targets, 1):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9"})
            with urllib.request.urlopen(req, timeout=30) as r:
                page = r.read().decode("utf-8", "ignore")
            d = parse(page)
            if not d.get("cms"):
                fails += 1
                print(f"[{i}/{len(targets)}] 无尺寸 · {u}", flush=True)
            else:
                slug = u.rsplit("/", 1)[-1]
                rows.append({"url": u, "slug": slug, "kw": kw, **d})
                if args.test:
                    print(f"[{i}] {slug}\n    cms={d['cms'][:8]} overall={d['overall']}\n    {d['desc'][:220]}", flush=True)
        except urllib.error.HTTPError as e:
            fails += 1
            print(f"[{i}/{len(targets)}] HTTP {e.code} · {u}", flush=True)
        except Exception as exc:
            fails += 1
            print(f"[{i}/{len(targets)}] {type(exc).__name__} · {u}", flush=True)
        time.sleep(args.sleep)

    print(f"成功 {len(rows)} · 失败 {fails}", flush=True)
    if not args.test:
        Path(args.out).write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
        print("写出", args.out, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())