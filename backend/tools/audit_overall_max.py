"""比例锚"最大外形"口径审计（#322）。

口径：`lo/hi/typ` 量的必须是**整体最大外形**（长/宽/高里最大的那一条边，cm），
不是"名字里写的那条边"。历史条目里有一批是按"宽"或"深"填的（书架 120 而高 200、
冰箱 55~75 而高 170），跟 dimensions.com 实测的"overall"放在一起就打架。

本脚本做两件事：
1. 从每条 `src` 里把写明的尺寸（`120×40×200cm`、`宽 55~75cm`、`高 2100mm` …）解析出来，
   取最大外形，与库里 lo/hi 比，吐出"需要改"的清单；
2. 把清单按可自动推导（src 里就写了更大那条边）/ 需人工定值（src 没写）分开。

用法：
    python backend/tools/audit_overall_max.py            # 打印摘要 + 写 docs/overall_max_audit.csv
    python backend/tools/audit_overall_max.py --list 40  # 多打印几条
"""

from __future__ import annotations

import csv
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.services import real_scale as rs  # noqa: E402

OUT = ROOT.parent / "docs" / "overall_max_audit.csv"

UNIT = {"mm": 0.1, "cm": 1.0, "m": 100.0}
LABEL = r"(?:宽|高|深|长|厚|直径|内径|外径|面宽|桌高|宽度|高度|深度|长度|层高|净高|面宽|跨度)"

TRIPLE = re.compile(r"(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)(?:\s*[×xX*]\s*(\d+(?:\.\d+)?))?\s*(mm|cm|m)")
LABELED = re.compile(LABEL + r"\s*[=:：约]?\s*(\d+(?:\.\d+)?)(?:\s*[~\-—至]\s*(\d+(?:\.\d+)?))?\s*(mm|cm|m)")
INCH = re.compile(r"(\d+(?:\.\d+)?)\s*(?:\"|”|英寸)")


def parse_max(src: str) -> tuple[float | None, str, bool]:
    """返回 (src 里能推出的最大外形 cm, 命中片段, 是否有完整三/双联规格)。

    有 `120×40×200cm` 这种规格时，最大那条边就是整体外形，能判"库值偏小/偏大"；
    只有 `宽 55~70cm` 这种单标注时，只能判"库值比它小"（说明整体至少这么大），
    不能反推下限 —— 钢管写的是直径、螺母写的是厚度，都不是整体长度。
    """
    s = (src or "").replace("（", "(").replace("）", ")")
    s = re.sub(r"\s+", " ", s)
    vals: list[float] = []
    hits: list[str] = []
    has_triple = False
    for m in TRIPLE.finditer(s):
        k = UNIT[m.group(4)]
        for g in m.groups()[:3]:
            if g:
                vals.append(float(g) * k)
        hits.append(m.group(0))
        has_triple = True
    for m in LABELED.finditer(s):
        k = UNIT[m.group(3)]
        for g in (m.group(1), m.group(2)):
            if g:
                vals.append(float(g) * k)
        hits.append(m.group(0))
    vals = [v for v in vals if v > 0]
    if not vals:
        return None, "", has_triple
    return max(vals), " / ".join(dict.fromkeys(hits))[:120], has_triple


def main() -> int:
    limit = 20
    if "--list" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--list") + 1])

    rows = []
    for a in rs._ALL:
        if a.kind != "object":
            continue
        mx, frag, triple = parse_max(a.src)
        if mx is None:
            rows.append({"id": a.id, "zh": "/".join(a.zh), "kind": a.kind, "lo": a.lo, "hi": a.hi,
                         "typ": a.typ, "src_max": "", "frag": frag, "verdict": "no-spec",
                         "delta": ""})
            continue
        delta = round((mx - a.hi) / max(a.hi, 0.1) * 100, 1)
        if mx > a.hi * 1.05:
            verdict = "hi-too-small"      # src 里就有更大那条边 → 必须抬 hi
        elif triple and mx < a.lo * 0.95:
            verdict = "lo-too-big"        # 三联规格算出的整体外形都小于下限 → 下限要降
        else:
            verdict = "ok"
        rows.append({"id": a.id, "zh": "/".join(a.zh), "kind": a.kind, "lo": a.lo, "hi": a.hi,
                     "typ": a.typ, "src_max": round(mx, 1), "frag": frag, "verdict": verdict,
                     "delta": delta})

    bad = [r for r in rows if r["verdict"] in ("hi-too-small", "lo-too-big")]
    bad.sort(key=lambda r: -abs(float(r["delta"] or 0)))
    nospec = [r for r in rows if r["verdict"] == "no-spec"]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    print(f"对象条目 {len(rows)} 条：口径冲突 {len(bad)} 条，src 无规格 {len(nospec)} 条")
    print(f"明细 -> {OUT}")
    for r in bad[:limit]:
        print(f"  [{r['verdict']}] {r['id']:<22} {r['zh'][:16]:<18} 库 {r['lo']}~{r['hi']} "
              f"(typ {r['typ']})  src 最大 {r['src_max']}  Δ{r['delta']}%  «{r['frag']}»")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())