"""从 SQLite 空闲页(freelist)里捞回被删除的行。

背景：2026-12-06 14:51 前后，活动库 data/drama_studio.sqlite3 里
projects / episodes / shots / characters / scenes / props / asset_images 被清空
（tasks 只剩 project_id 为 NULL 的 17 条，符合 DELETE /projects/{pid} 的级联特征）。
SQLite 的 DELETE 只把页挂回 freelist，不覆写内容，所以数据还在文件里：
  freelist_count=835 / page_count=874 —— 96% 的页是空闲页。

用法：
  python _recover_db.py scan          只扫描，打印各表能捞回多少行 + 样例
  python _recover_db.py dump <out>   把捞回的行导出成 JSON（人工核对）
"""
import json
import struct
import sys
from pathlib import Path

PAGE = 4096
SRC = Path("data/_recover_src.sqlite3")


def varint(buf, off):
    v = 0
    for i in range(9):
        c = buf[off + i]
        if i == 8:
            return (v << 8) | c, off + 9
        v = (v << 7) | (c & 0x7F)
        if not (c & 0x80):
            return v, off + i + 1
    return v, off + 9


def read_overflow(buf, first, need):
    out = b""
    p = first
    seen = set()
    while p and len(out) < need and p not in seen:
        seen.add(p)
        start = (p - 1) * PAGE
        if start < 0 or start + PAGE > len(buf):
            break
        nxt = struct.unpack(">I", buf[start:start + 4])[0]
        out += buf[start + 4:start + PAGE]
        p = nxt
    return out[:need]


def parse_record(payload):
    hlen, _ = varint(payload, 0)
    types = []
    o = varint(payload, 0)[1]
    while o < hlen:
        t, o = varint(payload, o)
        types.append(t)
    vals = []
    vo = hlen
    for t in types:
        if t == 0:
            vals.append(None)
        elif t <= 6:
            size = [0, 1, 2, 3, 4, 6, 8][t]
            raw = payload[vo:vo + size]
            vals.append(int.from_bytes(raw, "big", signed=True) if size else 0)
            vo += size
        elif t == 7:
            vals.append(struct.unpack(">d", payload[vo:vo + 8])[0])
            vo += 8
        elif t == 8:
            vals.append(0)
        elif t == 9:
            vals.append(1)
        elif t in (10, 11):
            vals.append(None)
        else:
            size = (t - 12) // 2
            raw = payload[vo:vo + size]
            vo += size
            if t % 2 == 1:
                vals.append(raw.decode("utf-8", "replace"))
            else:
                vals.append(raw)
    return vals


def iter_cells(buf, npages):
    """遍历所有 table-leaf 页，产出 (page, rowid, values, ok)。"""
    for p in range(2, npages + 1):
        start = (p - 1) * PAGE
        if buf[start] != 0x0D:
            continue
        ncell = struct.unpack(">H", buf[start + 3:start + 5])[0]
        cstart = struct.unpack(">H", buf[start + 5:start + 7])[0]
        if cstart < 8 or cstart + 2 * ncell > PAGE:
            continue
        # cell pointer array 紧跟在 8 字节页头之后（不是从 content start 开始）
        for i in range(ncell):
            ptr = start + 8 + 2 * i
            if ptr + 2 > len(buf):
                break
            cp = struct.unpack(">H", buf[ptr:ptr + 2])[0]
            cell = start + cp
            try:
                plen, o = varint(buf, cell)
                rowid, o = varint(buf, o)
            except (IndexError, struct.error):
                continue
            if plen <= 0 or plen > 4 * PAGE * 64:
                continue
            X = PAGE - 35
            if plen <= X:
                local, ovf = plen, 0
            else:
                M = ((PAGE - 12) * 32) // 255 - 23
                K = M + (plen - M) % (PAGE - 4)
                local = K if K <= X else M
                ovf = 0
                if o + local + 4 <= len(buf):
                    ovf = struct.unpack(">I", buf[o + local:o + local + 4])[0]
            payload = buf[o:o + local]
            if plen > local and ovf:
                payload += read_overflow(buf, ovf, plen - local)
            try:
                yield p, rowid, parse_record(payload), True
            except Exception:
                yield p, rowid, [], False


def schema_cols():
    import sqlite3
    con = sqlite3.connect(f"file:{SRC}?mode=ro", uri=True)
    out = {}
    for (name,) in con.execute("select name from sqlite_master where type='table'"):
        cols = con.execute(f"pragma table_info([{name}])").fetchall()
        out[name] = [c[1] for c in cols]
    con.close()
    return out


def scan():
    buf = SRC.read_bytes()
    npages = len(buf) // PAGE
    cols = schema_cols()
    by_len = {}
    for name in cols:
        by_len.setdefault(len(cols[name]), []).append(name)

    hits = {name: {} for name in cols}
    total = bad = 0
    for page, rowid, vals, ok in iter_cells(buf, npages):
        total += 1
        if not ok:
            bad += 1
            continue
        for cand in by_len.get(len(vals), []):
            hits[cand].setdefault(rowid, (page, vals))

    print(f"pages={npages} cells={total} 解析失败={bad}")
    for name, rows in hits.items():
        if not rows:
            continue
        sample = next(iter(rows.values()))[1]
        prev = [str(v)[:28] for v in sample[:4]]
        print(f"  {name:24s} 候选 {len(rows):4d} 行   样例: {prev}")
    return hits, cols


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "scan"
    hits, cols = scan()
    if mode == "dump" and len(sys.argv) > 2:
        out = {}
        for name, rows in hits.items():
            out[name] = {str(r): v for r, (page, v) in rows.items()}
        Path(sys.argv[2]).write_text(json.dumps(out, ensure_ascii=False, default=str),
                                     encoding="utf-8")
        print("已导出", sys.argv[2])