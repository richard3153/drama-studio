"""雷达判定离线重算：改了 CAPS 或可行性规则后，不必再跑一轮两分钟的联网检索。

用法（在 backend 目录里跑，PYTHONPATH=.）：
    .venv\\Scripts\\python.exe -X utf8 ..\\tools\\radar_recheck.py

说明：radar.json 里每条只留了 what（标题 + 摘要），没有原始 desc 和 tags。
所以这里的重算是"按存档文本重判"——够用于检验口径，但要拿到最准的判定仍然应该重扫一轮。
--only-missing 只补缺字段的条目（默认全量重判并写回）。
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services import radar as R  # noqa: E402


def main() -> int:
    only_missing = "--only-missing" in sys.argv
    st = R.state()
    items = st.get("items") or []
    n = 0
    for it in items:
        if only_missing and it.get("feas"):
            continue
        topic = next((t for t in R.TOPICS if t["id"] == it.get("topic")), None)
        if not topic:
            continue
        fake = {"title": it.get("title") or "", "desc": it.get("what") or "",
                "url": it.get("url") or "", "license": it.get("license") or "",
                "stars": it.get("stars") or 0, "source": it.get("source") or "github",
                "updated": it.get("updated") or "", "extra": {"lang": it.get("lang") or ""},
                "topic": topic["id"], "topic_name": topic["name"]}
        text = R._text_of(fake)
        soft, bucket = R._hit(R.SOFT_CLOUD, text), R._bucket(fake["license"])
        parts = it.get("score_parts") or R._score(topic, fake, soft, bucket)
        cmp_ = R._self_compare(topic, fake)
        feas = R._feasibility(topic, fake, bucket, soft, cmp_)
        fv = R._fit(topic, fake, parts, cmp_, feas)
        apply_ = R._apply_of(feas, cmp_)
        pros, cons = R._pros_cons(topic, fake, cmp_, feas, bucket, parts)
        it.update({"fit": fv["fit"], "fit_parts": fv["fit_parts"], "apply": apply_,
                   "apply_cn": R.APPLY_CN[apply_],
                   "verdict": R._verdict(fake, cmp_, feas, apply_),
                   "self_cmp": cmp_, "feas": feas, "pros": pros, "cons": cons,
                   "rejudged": True})
        n += 1
    items.sort(key=lambda x: (-x.get("fit", 0), -x.get("score", 0), x.get("topic", ""), x.get("title", "")))
    st["items"] = items
    st.pop("running", None)
    R._save(st)
    print(f"重判 {n} 条，写出 {len(items)} 条")
    for it in items[:15]:
        print(f"  {it['fit']:>3}  {it.get('apply_cn') or '-':<5} ov{it['self_cmp']['overlap']:>3}  "
              f"{it['topic']:<10} {it['title'][:52]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())