"""#338 ep5 s1/s9/s13 定点放开景别：特写 → 近景（不整集 rebuild）。

用法：
    python _t338_open3.py            # 只打印将要做的改动（dry-run）
    python _t338_open3.py --apply    # 落库（先把原文备份到 _t338_backup.json）
"""
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

DB = r"D:\WFMJ\drama-studio\backend\data\drama_studio.sqlite3"
BK = Path(r"D:\WFMJ\drama-studio\backend\_t338_backup.json")
APPLY = "--apply" in sys.argv

# 每镜：景别短语替换（只动景别相关措辞，别的字一个不碰）
PATCH = {
    34: [  # s1 双人对峙：头肩 → 胸上
        ("close-up two-shot, heads and shoulders of both figures share the frame",
         "medium close-up two-shot, chest-up framing of both figures, both figures share the frame"),
    ],
    42: [  # s9 青铜灯照亮鬼影：微距产品图 → 带环境的近景
        ("detail shot of the empty space, no people, the place itself is the subject",
         "close shot of the empty space, no people, the place itself is the subject"),
        ("bronze lamp glows illuminating ghostly figure",
         "bronze lamp glows, illuminating a ghostly figure at the edge of the light"),
        ("macro product shot", "tight product shot with surrounding context visible"),
    ],
    46: [  # s13 推开尸体露灯：特写铺满 → 近景留一点环境
        ("close-up, the subject fills the frame edge to edge, no empty room around it",
         "medium close-up, the subject occupies most of the frame with a little surrounding space"),
    ],
}

QNOTE = "景别:开场放开(特写→近景)#338"

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row
backup, plans = [], []

for sid, rules in PATCH.items():
    r = dict(c.execute("select * from shots where id=?", (sid,)).fetchone())
    assert r["episode_id"] == 5, f"{sid} 不是 ep5 的镜"
    p = r["image_prompt"] or ""
    hit = []
    for old, new in rules:
        if old in p:
            p = p.replace(old, new)
            hit.append(old[:32])
        else:
            print(f"  ! s{sid} 未命中片段：{old[:40]!r}")
    backup.append({"id": sid, "idx": r["idx"], "shot_size": r["shot_size"],
                   "framing_start": r["framing_start"], "framing_end": r["framing_end"],
                   "image_prompt": r["image_prompt"], "qc_note": r["qc_note"]})
    plans.append((sid, r, p, hit))
    print(f"\ns{sid} (id={sid}) 命中 {len(hit)}/{len(rules)} 段")
    for h in hit:
        print(f"   ✓ {h}")
    print(f"   景别 {r['shot_size']} → 近景，落幅清空")

if not APPLY:
    print("\n[dry-run] 加 --apply 落库")
    sys.exit(0)

BK.write_text(json.dumps(backup, ensure_ascii=False, indent=1), encoding="utf-8")
print(f"\n备份 → {BK}")

for sid, r, p, hit in plans:
    note = (r["qc_note"] or "").strip()
    note = (note + " | " + QNOTE).strip(" |")
    c.execute("""update shots set shot_size='近景', framing_start='近景', framing_end='',
                 image_prompt=?, qc_note=?, qc_status='stale'
                 where id=?""", (p, note, sid))
c.commit()

for sid, r, p, hit in plans:
    row = dict(c.execute("select idx, shot_size, framing_start, framing_end, qc_note, qc_status from shots where id=?", (sid,)).fetchone())
    print(f"  s{row['idx']}: {row['shot_size']} / start={row['framing_start']} / end={row['framing_end']!r} / qc={row['qc_status']}")
    print(f"    note: {row['qc_note']}")