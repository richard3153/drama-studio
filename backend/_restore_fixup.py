# -*- coding: utf-8 -*-
"""恢复库二次补全：角色/道具/资产索引/出场记录。

事故背景：data/drama_studio.sqlite3 被 DELETE /projects 级联清空，
freelist 里捞回的项目 4/5 镜头与素材已重建；本脚本补回三类关联数据：

1. characters —— 恢复集里混入了已不存在的 project 1/2 的行（李铁柱/王强/赵总/林越-p2），
   项目 4/5 的真实角色行反而丢了。按 assets 目录文件名 + 镜头 characters_json 顺序重建：
   p4: 1 林越(病号服) 2 护士 3 黑衣人A     p5: 4 林小满(店员) 5 陌生男人
   （p4_portrait1/2 已逐图核对：病床青年 / 医护帽听诊器护士；p5_portrait4 = 便利店蓝围裙店员，
   与 p5_c4_* 白模命名一致）
2. props —— 按 p4_prop1..3 / p5_prop4..7 文件名 + 恢复到的 image prompt 命名
   （p4_prop2 prompt 实测为「椅子」；p5_prop4..7 实测为 milk crate / coin / receipt / glass door）
3. asset_images —— 目录里 25 个文件只有 2 条索引，其余 23 个文件在库里没有记录（资产页看不见）。
   按文件名重建索引：portrait→base_look、prop→prop、scene→scene、glb→white_mesh。
   资产页靠 meta_json.entity_type/entity_id 关联，必须写进 meta。
4. character_appearances —— 190 行候选全是已不存在项目的，改为按镜头 characters_json 重建。
5. face_lock_path —— 指向已删除的 data/projects/2 目录，清空避免锁脸链路静默失败。

用法：python _restore_fixup.py [apply]     不带 apply 只打印计划
"""
import json
import re
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

DB = Path("data/drama_studio.sqlite3")
APPLY = "apply" in sys.argv
NOW = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

# ---------- 1. 角色 ----------
CHARACTERS = [
    # id, project_id, name, description, voice
    (1, 4, "林越", "《AI背叛我那天》男主，病床上的青年（p4_portrait1 = 病号服+输液，黑发凌乱）", "zh-CN-YunxiNeural"),
    (2, 4, "护士", "《AI背叛我那天》女护士，白衣+燕尾帽+听诊器，165cm，易惊愕（p4_portrait2）", "zh-CN-XiaoxiaoNeural"),
    (3, 4, "黑衣人 A", "《AI背叛我那天》40 多岁黑衣讨债人/送达员，黑西装黑领带，拿黑色文件夹（p4_portrait3）", "zh-CN-YunjianNeural"),
    (4, 5, "林小满", "《便利店》夜班店员，白短袖衬衫+蓝色围裙+白球鞋，动漫三调（p5_portrait4）", "zh-CN-XiaoyiNeural"),
    (5, 5, "陌生男人", "《便利店》深夜顾客，灰连帽衫+深蓝牛仔裤+黑胶靴（p5_portrait5）", "zh-CN-YunjianNeural"),
]
P5_STRANGER_PROMPT_KEEP = True   # 陌生男人原有 base_prompt 是真实的，保留

# ---------- 2. 道具 ----------
PROPS = [
    (1, 4, "手机", "林越的智能手机，屏幕常亮（镜头 1/3/4/6/7/8/12/13/14 反复出现）"),
    (2, 4, "椅子", "病房陪护椅（p4_prop2，image prompt 实测为椅子）"),
    (3, 4, "传票", "折叠的正式法律文书，抬头含法院字样（p4_prop3 + p4_refine14 + text3 传票字改写）"),
    (4, 5, "牛奶箱", "白色硬纸板牛奶箱，红色印刷字样（p5_prop4）"),
    (5, 5, "硬币", "单枚银色硬币，边缘磨损、刻字模糊（p5_prop5）"),
    (6, 5, "收据", "折叠小票，白纸黑字带条码（p5_prop6）"),
    (7, 5, "便利店玻璃门", "金属框双开玻璃门，雨夜反光（p5_prop7）"),
]

FILE_RE = re.compile(r"^p(\d+)_(portrait|prop|scene)(\d+)_(\d+)_\.(png|jpg|jpeg|webp)$", re.I)
MESH_RE = re.compile(r"^p(\d+)_c(\d+)_(.*)\.glb$", re.I)


def scan_assets():
    """扫 data/projects/{4,5}/assets，产出待补的 asset_images 记录。"""
    out = []
    for pid in (4, 5):
        folder = Path(f"data/projects/{pid}/assets")
        if not folder.is_dir():
            continue
        for f in sorted(folder.iterdir()):
            if not f.is_file():
                continue
            name = f.name
            m = FILE_RE.match(name)
            if m:
                mpid, role, idx, _seq = int(m.group(1)), m.group(2).lower(), int(m.group(3)), m.group(4)
                if role == "portrait":
                    kind, ent = "base_look", "character"
                elif role == "prop":
                    kind, ent = "prop", "prop"
                else:
                    kind, ent = "scene", "scene"
                out.append((mpid, idx if ent == "character" else None, kind,
                            str(f.resolve()), {"entity_type": ent, "entity_id": idx,
                                               "restored": True, "render_session": f"restore-{name}"}))
                continue
            m = MESH_RE.match(name)
            if m:
                mpid, cid, tag = int(m.group(1)), int(m.group(2)), m.group(3)
                meta = {"entity_type": "character", "entity_id": cid, "restored": True}
                if "layered" in tag:
                    meta["layered_mesh"] = True
                elif "body" in tag:
                    meta["body_base"] = True
                out.append((mpid, cid, "white_mesh", str(f.resolve()), meta))
    return out


def main():
    if not DB.exists():
        print("找不到活动库:", DB)
        return 1
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row

    print("=== 当前状态 ===")
    for t in ("projects", "episodes", "shots", "characters", "props", "scenes", "asset_images",
              "character_appearances"):
        n = con.execute(f"select count(*) from [{t}]").fetchone()[0]
        print(f"  {t:24s} {n}")

    print("\n=== 计划 1：角色（5 行，覆盖已不存在项目的行） ===")
    for cid, pid, name, desc, voice in CHARACTERS:
        old = con.execute("select name,project_id from characters where id=?", (cid,)).fetchone()
        old_s = f"旧[{old['name']}@p{old['project_id']}]" if old else "新建"
        print(f"  id={cid} → {name} @项目{pid}  {old_s}")

    print("\n=== 计划 2：道具（7 行） ===")
    for pid_, proj, name, desc in PROPS:
        old = con.execute("select name,project_id from props where id=?", (pid_,)).fetchone()
        old_s = f"旧[{old['name']}@p{old['project_id']}]" if old else "新建"
        print(f"  id={pid_} → {name} @项目{proj}  {old_s}")

    rows = scan_assets()
    have = {r["file_path"] for r in con.execute("select file_path from asset_images")}
    new_rows = [r for r in rows if r[3] not in have]
    print(f"\n=== 计划 3：资产索引  目录文件 {len(rows)} 个，库里缺 {len(new_rows)} 条 ===")
    for pid_, cid, kind, path, meta in new_rows:
        print(f"  + {Path(path).name:28s} kind={kind:11s} pid={pid_} cid={cid}")

    print("\n=== 计划 4：出场记录（按镜头 characters_json 重建） ===")
    by_name = {c[2]: c[0] for c in CHARACTERS}
    seen, appear = set(), []
    for r in con.execute("select project_id,episode_id,characters_json from shots"):
        try:
            names = json.loads(r["characters_json"] or "[]")
        except Exception:
            continue
        for n in names:
            cid = by_name.get(str(n).strip())
            if not cid:
                continue
            key = (r["project_id"], r["episode_id"], cid)
            if key in seen:
                continue
            seen.add(key)
            appear.append((r["project_id"], r["episode_id"], cid, str(n).strip()))
    for pid_, eid, cid, name in appear:
        print(f"  + project{pid_} ep{eid} 角色#{cid} {name}")

    print("\n=== 计划 5：失效 face_lock_path ===")
    bad = [(r["id"], r["name"], r["face_lock_path"]) for r in con.execute("select id,name,face_lock_path from characters")
           if r["face_lock_path"] and not Path(r["face_lock_path"]).exists()]
    for cid, name, p in bad:
        print(f"  - #{cid} {name}: {p}")

    if not APPLY:
        print("\n（预演完成，加 apply 参数执行）")
        return 0

    bak = DB.with_name(f"drama_studio.pre_fixup_{datetime.now():%H%M%S}.sqlite3")
    con.close()
    shutil.copy2(DB, bak)
    print(f"\n已备份 → {bak}")

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    n = 0

    # 1. 角色
    for cid, pid, name, desc, voice in CHARACTERS:
        row = con.execute("select base_prompt,prompt_json,portrait_mode,gen_mode from characters where id=?",
                          (cid,)).fetchone()
        keep_bp = (row["base_prompt"] if row else "") or ""
        if cid == 3:
            # 黑衣人 A：asset_images 里保留了完整的三视图 prompt，直接复用
            hit = con.execute("select prompt from asset_images where kind='base_look' and character_id=3 "
                              "and prompt like 'character design sheet%' order by id desc").fetchone()
            if hit and hit["prompt"]:
                keep_bp = hit["prompt"]
        con.execute(
            "insert or replace into characters (id,project_id,name,description,base_prompt,created_at,"
            "prompt_json,portrait_mode,gen_mode,voice,face_lock_path) values (?,?,?,?,?,?,?,?,?,?,?)",
            (cid, pid, name, desc, keep_bp, (row and con.execute(
                "select created_at from characters where id=?", (cid,)).fetchone()["created_at"]) or NOW,
             (row["prompt_json"] if row else "") or "", (row["portrait_mode"] if row else "sheet") or "sheet",
             (row["gen_mode"] if row else "auto") or "auto", voice, ""))
        n += 1
    print(f"characters 写入 {n} 行")

    # 2. 道具
    n = 0
    for pid_, proj, name, desc in PROPS:
        con.execute("insert or replace into props (id,project_id,name,description,base_prompt,created_at,prompt_json) "
                    "values (?,?,?,?,?,?,?)", (pid_, proj, name, desc, "", NOW, ""))
        n += 1
    print(f"props 写入 {n} 行")

    # 3. 资产索引
    n = 0
    for pid_, cid, kind, path, meta in new_rows:
        con.execute("insert into asset_images (project_id,character_id,kind,file_path,prompt,meta_json,created_at) "
                    "values (?,?,?,?,?,?,?)",
                    (pid_, cid, kind, path, "", json.dumps(meta, ensure_ascii=False), NOW))
        n += 1
    print(f"asset_images 新增 {n} 行")

    # 4. 出场记录
    con.execute("delete from character_appearances")
    n = 0
    for pid_, eid, cid, name in appear:
        con.execute("insert into character_appearances (project_id,character_id,episode_id,name,costume,makeup,"
                    "accessories,hair,face_lock,face_ref_path,ref_images_json,created_at) "
                    "values (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid_, cid, eid, name, "", "", "", "", "", "", "[]", NOW))
        n += 1
    print(f"character_appearances 重建 {n} 行")

    # 5. 清失效脸锁
    n = 0
    for cid, name, p in bad:
        con.execute("update characters set face_lock_path='' where id=?", (cid,))
        n += 1
    print(f"face_lock_path 清理 {n} 行")

    con.commit()

    print("\n=== 复核 ===")
    for t in ("projects", "episodes", "shots", "characters", "props", "scenes", "asset_images",
              "character_appearances", "tasks"):
        c_ = con.execute(f"select count(*) from [{t}]").fetchone()[0]
        print(f"  {t:24s} {c_}")
    print("  孤儿资产索引:", con.execute(
        "select count(*) from asset_images a where not exists(select 1 from projects p where p.id=a.project_id)").fetchone()[0])
    print("  孤儿镜头:", con.execute(
        "select count(*) from shots s where not exists(select 1 from episodes e where e.id=s.episode_id)").fetchone()[0])
    print("  角色→项目:", con.execute("select project_id,count(*) from characters group by project_id").fetchall())
    print("  道具→项目:", con.execute("select project_id,count(*) from props group by project_id").fetchall())
    con.close()
    print("\n完成。请重启后端：杀 8766 端口进程后重新 uvicorn 启动。")
    return 0


if __name__ == "__main__":
    sys.exit(main())