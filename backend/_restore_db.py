"""把 freelist 捞回的数据写进一个**独立的**恢复库，不动活动库。

为什么单独建库：数据是被 `DELETE /projects/{pid}` 清掉的，不能百分百确定是误触
还是有意删除，所以恢复结果先落 `drama_studio_restored.sqlite3`，核对无误后再由人决定
是否替换活动库（脚本最后会打印替换命令）。

数据来源优先级：
  1. `_recovered.json` —— 从 freelist 页里解析出来的原始行（shots/assets/characters/...）
  2. 磁盘文件 —— `data/projects/{4,5}/...`（已由 _restore_files.py 从 ComfyUI output 回填）
  3. 残留字节 —— `AI背叛我那天` 的 description 等只能从文件里捞
"""
import json
import shutil
import sqlite3
from pathlib import Path

SRC_DB = Path("data/drama_studio.sqlite3")          # 当前空库，仅用来抄 schema
OUT_DB = Path("data/drama_studio_restored.sqlite3")
REC = Path("data/_recovered.json")
DATA = Path("data/projects")

P4_DESC = (
    "1）题材定位 类型：男频穿越修仙 + AI外挂 + 都市智斗逆袭 + 高密度无厘头喜剧；"
    "基调：3分钟一集、每集结尾强反转（以身份反转为主）；现代梗乱入修仙界、允许打破第四堵墙；"
    "笑完就压绝症倒计时。2）核心卖点 一句话：绝症少年带毒舌AI在修仙界用算力玩梗逆袭。"
)

d = json.loads(REC.read_text(encoding="utf-8"))
cols = {}
con = sqlite3.connect(f"file:{SRC_DB}?mode=ro", uri=True)
for (name,) in con.execute("select name from sqlite_master where type='table'"):
    cols[name] = [c[1] for c in con.execute(f"pragma table_info([{name}])")]
con.close()

if OUT_DB.exists():
    OUT_DB.unlink()
shutil.copy2(SRC_DB, OUT_DB)

out = sqlite3.connect(OUT_DB)
for t in ("projects", "episodes", "shots", "characters", "scenes", "props",
          "asset_images", "character_appearances", "stash_candidates"):
    out.execute(f"delete from [{t}]")


def insert(table, rows):
    """rows: [(id, {列名: 值})]；NOT NULL 且无默认值的列，缺失时按类型补空值。"""
    if not rows:
        return 0
    cs = cols[table]
    meta = {c[1]: (c[2], c[3], c[4]) for c in out.execute(f"pragma table_info([{table}])")}
    sql = (f"insert or replace into [{table}] ({','.join(cs)}) "
           f"values ({','.join('?' * len(cs))})")
    n = 0
    for rid, kv in rows:
        vals = []
        for c in cs:
            v = rid if c == "id" else kv.get(c)
            if v is None and c != "id":
                typ, notnull, dflt = meta.get(c, ("", 0, None))
                if notnull and dflt is None:
                    low = (typ or "").upper()
                    if "DATE" in low or "TIME" in low or c.endswith("_at"):
                        v = "2026-11-30 12:00:00"   # SQLAlchemy 的 DateTime 不接受空串
                    elif "INT" in low or "REAL" in low or "NUM" in low:
                        v = 0
                    else:
                        v = ""
            vals.append(v)
        out.execute(sql, vals)
        n += 1
    return n


def rows_as_dicts(table, keep=None):
    cs = cols[table]
    res = []
    for r in d.get(table, []):
        v = r["vals"]
        kv = {}
        for i, c in enumerate(cs):
            if i < len(v):
                kv[c] = v[i]
        if keep and not keep(kv):
            continue
        res.append((r["rowid"], kv))
    return res


# ---- 1. 项目（projects 行在 freelist 里已被覆盖，按残留字节 + 输出物重建） ----
projects = [
    (4, {"name": "AI背叛我那天", "description": P4_DESC, "created_at": "2026-11-30 12:00:00",
         "style_preset": "cinematic_film", "aspect_ratio": "16:9",
         "genre": "xianxia_system", "lifelike": 1, "auto_polish": 1,
         "transition_bridge": 1, "grid_storyboard": 0}),
    (5, {"name": "便利店（恢复）", "description": "原始项目名与描述在删除时丢失，"
         "此处为占位；角色/道具/镜头数据均已按原样恢复，改个名字即可。",
         "created_at": "2026-11-29 22:00:00", "style_preset": "anime_2d",
         "aspect_ratio": "9:16", "genre": "", "lifelike": 1, "auto_polish": 1,
         "transition_bridge": 1, "grid_storyboard": 0}),
]
print("projects:", insert("projects", projects))

# ---- 2. 集（shots.episode_id 引用 1 / 61，按引用重建） ----
episodes = [
    (1, {"project_id": 4, "idx": 1, "title": "第1集（标题丢失）", "status": "breakdown",
         "outline": "", "script_text": ""}),
    (61, {"project_id": 5, "idx": 1, "title": "第1集（标题丢失）", "status": "breakdown",
          "outline": "", "script_text": ""}),
]
print("episodes:", insert("episodes", episodes))

# ---- 3. 镜头（55 列完整行，26 条） ----
shots = rows_as_dicts("shots", keep=lambda kv: kv.get("project_id") in (4, 5))
print("shots:", insert("shots", shots))

# ---- 4. 角色 / 道具 ----
chars = rows_as_dicts("characters")
print("characters:", insert("characters", chars))
props = rows_as_dicts("props")
print("props:", insert("props", props))

# ---- 5. 资产图（只要 project 4/5 且文件真的在） ----
def asset_ok(kv):
    if kv.get("project_id") not in (4, 5):
        return False
    fp = kv.get("file_path")
    return bool(fp) and Path(fp).exists()


assets = rows_as_dicts("asset_images", keep=asset_ok)
print("asset_images:", insert("asset_images", assets), f"（原候选 {len(d.get('asset_images', []))}）")

# ---- 6. 出场记录 ----
apps = rows_as_dicts("character_appearances",
                     keep=lambda kv: kv.get("project_id") in (4, 5))
print("character_appearances:", insert("character_appearances", apps))

# ---- 7. 场景（按 shots 里的 scene_no/scene_name 去重重建） ----
sc_by_key = {}
for r in d.get("shots", []):
    v = r["vals"]
    kv = {c: v[i] for i, c in enumerate(cols["shots"]) if i < len(v)}
    pid = kv.get("project_id")
    if pid not in (4, 5):
        continue
    key = (pid, str(kv.get("scene_no")), kv.get("scene_name") or "")
    sc_by_key.setdefault(key, 0)
    sc_by_key[key] += 1

scenes = []
for i, ((pid, sno, sname), n) in enumerate(sorted(sc_by_key.items()), start=1):
    anchor = ""
    cand = sorted((DATA / str(pid) / "assets").glob(f"p{pid}_scene*"))
    if cand:
        anchor = str(cand[-1])
    scenes.append((i, {"project_id": pid, "name": sname or f"场景{sno}",
                       "description": f"镜头 {n} 个", "base_prompt": "", "anchor_path": anchor,
                       "created_at": "2026-11-29 22:00:00"}))
print("scenes:", insert("scenes", scenes))

out.commit()

# ---- 校验 ----
print("\n=== 校验 ===")
checks = [
    ("projects", "select count(*) from projects"),
    ("episodes", "select count(*) from episodes"),
    ("shots", "select count(*) from shots"),
    ("shots p4", "select count(*) from shots where project_id=4"),
    ("shots p4 有首帧", "select count(*) from shots where project_id=4 and first_frame_path is not null"),
    ("shots p4 有视频", "select count(*) from shots where project_id=4 and video_path is not null"),
    ("characters", "select count(*) from characters"),
    ("props", "select count(*) from props"),
    ("scenes", "select count(*) from scenes"),
    ("asset_images", "select count(*) from asset_images"),
    ("character_appearances", "select count(*) from character_appearances"),
]
for label, sql in checks:
    print(f"  {label:22s} {out.execute(sql).fetchone()[0]}")

print("\n=== 外键一致性 ===")
print("  孤儿镜头(ep 不存在):",
      out.execute("select count(*) from shots s left join episodes e on s.episode_id=e.id "
                  "where e.id is null").fetchone()[0])
print("  孤儿资产(项目不存在):",
      out.execute("select count(*) from asset_images a left join projects p on a.project_id=p.id "
                  "where p.id is null").fetchone()[0])

print("\n=== 首帧路径存在性（p4） ===")
miss = []
for (fp,) in out.execute("select first_frame_path from shots where project_id=4 and first_frame_path is not null"):
    if not Path(fp).exists():
        miss.append(fp)
print(f"  缺失 {len(miss)} / {out.execute('select count(*) from shots where project_id=4 and first_frame_path is not null').fetchone()[0]}")
for m in miss[:5]:
    print("   ", m)

out.close()
print(f"\n→ {OUT_DB}")
print("核对无误后替换活动库：")
print("  Copy-Item data\\drama_studio.sqlite3 data\\drama_studio.pre_restore.sqlite3")
print("  Move-Item data\\drama_studio_restored.sqlite3 data\\drama_studio.sqlite3 -Force")