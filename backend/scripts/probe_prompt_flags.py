"""只读体检：检查某一集若干镜的 image_prompt 是否带齐四件事。

四件事（都是本机实测过的失败来源）：
  1. 景别：prompt 里有没有与 `shot_size` 对应的英文景别词，有没有被更宽的景别词污染；
  2. 道具：卡片里的 props 是否在 prompt 里点名（缺道具是 QC 高频判决）；
  3. 风格锁：尾段有没有写实摄影的风格词（漂成 3D 的直接原因）；
  4. 多人镜的角色标签：`the first figure` 这类指代是否出现（否则模型自由分配脸）。

用法：.venv\\Scripts\\python.exe scripts\\probe_prompt_flags.py 65 [--idx 4,12,16]
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select          # noqa: E402
from sqlalchemy.orm import Session                   # noqa: E402

from app.db import Shot                              # noqa: E402

DB = "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "data", "drama_studio.sqlite3")

SIZE_WORDS = {
    "特写": ["extreme close-up", "close-up", "close up", "macro", "detail view"],
    "近景": ["close-up", "close up", "medium close", "bust shot"],
    "中景": ["medium shot", "mid shot", "medium full", "framed from the waist up"],
    # 【#409】`wide establishing shot` 是不连续写法（"wide shot" 匹配不到），
    # 旧判据对全景一律报"景别词缺"——那是探针假阴性，不是提示词的错。
    "全景": ["wide shot", "full shot", "long shot", "wide establishing",
             "establishing wide", "wide frame", "less than one third of the frame"],
    "远景": ["extreme wide", "very wide", "establishing shot", "long shot",
             "wide establishing"],
}
# 【#409】中文道具名 → 英文提示词里的实际写法（拆解会把道具翻成英文，旧判据拿中文名
# 去英文串里找，于是整集都报"道具没点名"，也是假阳性）。
PROP_EN = {
    "断剑": ["sword", "blade", "hilt"],
    "剑": ["sword", "blade"],
    "刀": ["knife", "blade", "saber"],
    "灯": ["lantern", "lamp"],
    "信": ["letter", "note", "paper"],
    "药": ["medicine", "vial", "bottle"],
    "手机": ["phone"],
    "照片": ["photo", "photograph"],
}
WIDER = {  # 更宽的景别词：出现在"特写/近景"里就是污染
    "特写": ["wide shot", "full shot", "long shot", "establishing", "medium shot"],
    "近景": ["wide shot", "full shot", "long shot", "establishing"],
    "中景": ["wide shot", "long shot", "establishing"],
    "全景": [],
    "远景": [],
}
STYLE_HINTS = ["cinematic", "film still", "35mm", "photograph", "photoreal",
               "realistic", "anamorphic", "shot on"]


def main() -> None:
    eid = int(sys.argv[1]) if len(sys.argv) > 1 else 65
    want = set()
    for a in sys.argv:
        if a.startswith("--idx"):
            continue
        if re.fullmatch(r"[\d,]+", a) and "," in a:
            want = {int(x) for x in a.split(",") if x}
    eng = create_engine(DB)
    with Session(eng) as db:
        rows = db.scalars(select(Shot).where(Shot.episode_id == eid)
                          .order_by(Shot.idx)).all()
    for s in rows:
        if want and s.idx not in want:
            continue
        if (s.card_kind or "").strip():
            continue
        p = s.image_prompt or ""
        low = p.lower()
        size = (s.shot_size or "").strip()
        size_ok = any(w in low for w in SIZE_WORDS.get(size, []))
        dirty = [w for w in WIDER.get(size, []) if w in low]
        props = []
        try:
            import json
            props = [str(x) for x in json.loads(s.props_json or "[]")]
        except Exception:
            props = []
        miss_props = []
        unknown = []
        for x in props:
            if not x:
                continue
            if x.lower() in low or x in p:
                continue
            alts = PROP_EN.get(x)
            if alts is None:
                alts = [v for k, v in PROP_EN.items() if k in x for v in v]
            if alts:
                if not any(a in low for a in alts):
                    miss_props.append(x)
            else:
                unknown.append(x)
        style = any(h in low for h in STYLE_HINTS)
        n_cast = 0
        try:
            import json
            n_cast = len(json.loads(s.characters_json or "[]"))
        except Exception:
            pass
        labels = len(re.findall(r"the (first|second|third|leftmost|rightmost) figure", low))
        flags = []
        if not size_ok:
            flags.append(f"景别词缺({size})")
        if dirty:
            flags.append(f"景别污染({','.join(dirty[:3])})")
        if miss_props:
            flags.append(f"道具没点名({','.join(miss_props)})")
        if unknown:
            flags.append(f"道具无词表({','.join(unknown)})")
        if not style:
            flags.append("风格锁缺")
        if n_cast >= 2 and labels == 0:
            flags.append(f"多人无指代({n_cast}人)")
        print(f"s{s.idx:<3} {size:<4} {len(p):>4}字  {'; '.join(flags) if flags else 'OK'}")


if __name__ == "__main__":
    main()
