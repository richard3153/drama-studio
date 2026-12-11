# -*- coding: utf-8 -*-
"""MPFB（Blender 内的 MakeHuman 人体生成器）产出的参数化人体替身。

和另一条链路（`blender_character_mesh`，SAM3D / Hunyuan3D 网格 + 体素重采样 + 自动权重）
的分工：

  - 那条是"照这张图拟合"：能保住角色的体型特征，但输出是等值面壳，表面有块状伪影，
    骨架是后加的 19 骨，没有手指、没有 IK。
  - 这条是"参数化基座"：MPFB 直接生成**流形四边面人体**（约 1.9 万顶点 / 1.85 万面），
    自带 137 骨标准骨架（含手指、下颌、眼睛、表情骨）和现成权重，表面干净、无重采样、
    不需要自动权重也不会拉丝。代价是**脸是通用脸**，不是设计板上那个人——它只是身体替身。

所以定位写死在代码里：MPFB body 用于走位 / 构图 / 动作预演，不承担"像不像这个人"。

体型靠 MHM 宏参数（性别 / 年龄 / 肌肉 / 体重 / 身高 / 比例 / 三大人种）逼近角色槽位，
再整体缩放对齐目标身高。骨架导出的前半步会把 137 骨里的主链改成本项目的 19 个通用名
（hips / spine / chest / neck / head / shoulder / upper_arm / forearm / hand / thigh / shin / foot），
这样前端 `MeshViewer` 的姿势预设与关节拖拽在两条链路上通用；手指和表情骨保留原名不动。
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from . import blender_previz

MPFB_MODULE = "bl_ext.user_default.mpfb"

# 默认体型：成年男性、中等偏壮、身高按项目 1.72m 归一
# gender：0.5 为中性，>0.5 偏男、<0.5 偏女（MakeHuman 宏参数口径）
DEFAULT_PARAMS = {
    "gender": 0.86,
    "age": 0.55,
    "muscle": 0.62,
    "weight": 0.52,
    "proportions": 0.50,
    "height": 0.50,
    "asian": 0.55,
    "caucasian": 0.45,
    "african": 0.0,
    "target_height": 1.72,   # 导出后整体缩放到这个高度（米）
    # 胸肌压平：cupsize/firmness 设 0 之后仍有残余隆起（宏参数只保证"最小罩杯"，
    # 不是"无胸"），所以再叠一层负向 target 把胸型压回胸廓平面。0 = 不处理。
    "chest_flatten": 0.8,
}

# MakeHuman 标准骨架 → 本项目通用骨名（只改主链，手指 / 表情骨不动）
CANON_BONES = {
    "spine01": "hips", "spine02": "spine", "spine04": "chest",
    "neck01": "neck", "head": "head",
    "clavicle.L": "shoulder.L", "upperarm01.L": "upper_arm.L",
    "lowerarm01.L": "forearm.L", "wrist.L": "hand.L",
    "clavicle.R": "shoulder.R", "upperarm01.R": "upper_arm.R",
    "lowerarm01.R": "forearm.R", "wrist.R": "hand.R",
    "upperleg01.L": "thigh.L", "lowerleg01.L": "shin.L", "foot.L": "foot.L",
    "upperleg01.R": "thigh.R", "lowerleg01.R": "shin.R", "foot.R": "foot.R",
}

# 姿势预览：骨骼局部 XYZ 欧拉角（和 19 骨链路同一套写法）。
# 方向已实测：绕 X 正角 = 手臂/大腿向前抬，绕 Z 正角 = 左右转（yaw）。
# 注意只有第一段骨要动，第二段（upperarm02 等）会自动跟随，别叠加，否则会拧成麻花。
# 这 8 档必须和前端 frontend/src/App.jsx 的 MPFB_POSE_PRESETS 逐字一致：
# 视口里的姿势档、🖼 对照 的离线渲染、导出给 previz 的姿态，用的都是同一套角度。
# 特殊键 "__drop"：整身下落多少米（坐姿 = 公交车座高 0.42），压的是骨架根 root。
MPFB_POSE_PRESETS = {
    "rest": {},
    "turn": {"spine": (0, 0, 10), "neck": (0, 0, 14), "head": (0, 0, 26)},
    "step": {"thigh.L": (-35, 0, 0), "shin.L": (25, 0, 0),
             "thigh.R": (25, 0, 0), "shin.R": (-15, 0, 0),
             "upper_arm.L": (15, 0, 0), "upper_arm.R": (-15, 0, 0)},
    "wave": {"upper_arm.R": (55, 0, 0), "forearm.R": (60, 0, 0), "hand.R": (10, 0, 0)},
    # 坐姿：大腿水平前伸、小腿垂直向下、脚掌平放、手落在大腿上，头/颈/脊柱保持自然直立
    "sit": {"__drop": 0.42,
            "spine": (0, 0, 0), "chest": (0, 0, 0), "neck": (0, 0, 0), "head": (0, 0, 0),
            "thigh.L": (-90, 0, 3), "shin.L": (90, 0, 0), "foot.L": (0, 0, 0),
            "thigh.R": (-90, 0, -3), "shin.R": (90, 0, 0), "foot.R": (0, 0, 0),
            "upper_arm.L": (10, 0, -40), "forearm.L": (0, 0, 0),
            "upper_arm.R": (10, 0, 40), "forearm.R": (0, 0, 0)},
    "lean": {"spine": (9, 0, 0), "chest": (4, 0, 0),
             "upper_arm.L": (72, 0, 12), "forearm.L": (38, 0, 0),
             "upper_arm.R": (72, 0, -12), "forearm.R": (38, 0, 0)},
    "look": {"neck": (20, 0, 0), "head": (14, 0, 0),
             "upper_arm.R": (38, 0, 0), "forearm.R": (66, 0, 0), "hand.R": (8, 0, 0)},
    "talk": {"head": (0, 0, -7), "neck": (0, 0, -4),
             "upper_arm.R": (24, 0, 0), "forearm.R": (46, 0, 0), "hand.R": (0, 0, -14)},
}

# 槽位文字（项目里的 clothing / hair 是自由文本）→ MPFB 衣库资产关键字。
# 顺序 = 上身 → 下身 → 鞋 → 头发；每条 (类别, 关键词, "关键字|kind")，关键字按 mhclo 文件名模糊匹配。
# **同一类别只取第一条命中**：否则"leather shoes"会同时命中"皮鞋"和"鞋"，脚上套两双鞋。
GARMENT_WORDS = [
    ("top", ("衬衣", "衬衫", "shirt", "tee", "t恤", "top", "制服", "西装", "suit", "外套", "coat"),
     "shirt|clothes"),
    ("bottom", ("裤", "slack", "trouser", "pant", "jeans", "牛仔"), "pant|clothes"),
    ("bottom", ("裙", "skirt", "dress"), "skirt|clothes"),
    ("shoe", ("皮鞋", "leather", "boot", "靴"), "ankle_boots|clothes"),
    ("shoe", ("鞋", "shoe", "sneaker", "loafer"), "shoe|clothes"),
]
HAIR_WORDS = [
    (("短发", "short", "寸头", "buzz"), "short|hair"),
    (("长发", "long", "披"), "long|hair"),
    (("马尾", "ponytail", "扎"), "ponytail|hair"),
    (("卷发", "curly", "波浪"), "curly|hair"),
]


def garments_for(character, slots: dict | None = None) -> list[str]:
    """从角色槽位推断要套的衣库资产，返回 `["关键字|kind", ...]`。

    槽位是自由文本（"business shirt, slacks, leather shoes"），这里只做关键词命中；
    命中的条目之外**不加"兜底全裸"以外的任何东西**——宁可少穿一件，也不要在角色身上
    乱加它没有的衣服（否则角色卡上写的是睡衣，白模出来成西装，比不穿更难用）。

    一个关键词都没命中时返回空列表：着衣任务会明确报"衣库没有匹配到服装"，
    比默默套一件不相干的衣服好。
    """
    text = ""
    slots = slots or {}
    for k in ("clothing", "outfit", "look", "clothes", "hair", "hair_style"):
        v = slots.get(k)
        if isinstance(v, str):
            text += " " + v
        elif isinstance(v, (list, tuple)):
            text += " " + " ".join(str(x) for x in v)
    low = text.lower()

    specs: list[str] = []
    used_cats: set[str] = set()
    for cat, words, spec in GARMENT_WORDS:
        if cat in used_cats:
            continue
        if any(w in low for w in words):
            used_cats.add(cat)
            specs.append(spec)
    for words, spec in HAIR_WORDS:
        if any(w in low for w in words):
            specs.append(spec)
            break
    if not any(s.endswith("|hair") for s in specs) and ("发" in low or "hair" in low):
        specs.append("|hair")        # 有发型描述但没认出是哪种：兜底取一款短发
    return specs


_SCRIPT = r'''
import bpy
import addon_utils
import json
import math
import sys
import time
from pathlib import Path
from mathutils import Vector, Matrix, Quaternion

argv = sys.argv
P = json.load(open(argv[argv.index("--") + 1], encoding="utf-8"))
t0 = time.time()
stats = {"params": {k: P[k] for k in ("gender", "age", "muscle", "weight", "target_height", "chest_flatten")}}

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
addon_utils.enable(P["mpfb_module"], default_set=True)

# ---------- 1. 生成人体（直调 API，宏参数才真的生效） ----------
# 注意 1：`mpfb.human_from_mhm` 只解析 MakeHuman 的 .mhm 文本行，认不出简单 JSON 里的宏参数，
#         走那条路得到的是默认中性体型；`bpy.ops.mpfb.create_human()` 又不吃函数入参。
#         所以这里直接调 HumanService.create_human(macro_detail_dict=...)，参数一定落到网格上。
# 注意 2：create_human 的 gender 以 0.5 为中性，>0.5 偏男、<0.5 偏女（不是 0/1 二值）。
from bl_ext.user_default.mpfb.services import HumanService, TargetService

macro = TargetService.get_default_macro_info_dict()
macro["gender"] = float(P["gender"])
macro["age"] = float(P["age"])
macro["muscle"] = float(P["muscle"])
macro["weight"] = float(P["weight"])
macro["height"] = float(P["height"])
macro["proportions"] = float(P["proportions"])
macro["cupsize"] = 0.0
macro["firmness"] = 0.0
macro["race"] = {"asian": float(P["asian"]), "caucasian": float(P["caucasian"]),
                 "african": float(P["african"])}
stats["macro_applied"] = {k: macro[k] for k in ("gender", "age", "muscle", "weight")}

human = HumanService.create_human(
    mask_helpers=True, detailed_helpers=True, extra_vertex_groups=True,
    feet_on_ground=True, scale=0.1, macro_detail_dict=macro)
stats["mesh"] = human.name
# 人体网格统一叫 body_skin：前端 MeshViewer 靠这个名字把"素体 / 衣层"分开
# （👕 只看衣层 = 隐藏 body_skin，🧍 显示素体 = 显回来），衣层则各自叫 clothes_* / hair_*。
human.name = "body_skin"
human.data.name = "body_skin"

# ---------- 1b. 胸肌压平（宏参数 cupsize=0 只保证"最小罩杯"，仍是隆起） ----------
# 用 MPFB 自带的负向 target 叠一层再 bake 进网格：只挪顶点、不改拓扑，
# 必须 bake 掉——留着 shape key 导出 GLB 会变成 morph target，权重和姿势都不稳。
flatten = float(P.get("chest_flatten") or 0.0)
if flatten > 0.001:
    applied = []
    # 默认两条负向 target：体积 + 外扩。实测缩乳头的那两条反而会在乳晕留一圈"圆盘"边，
    # 所以不压乳头——保留自然凸起才像男性胸肌。0 = 不处理。
    stack = P.get("flatten_targets") or [
        ["breast-volume-vert-down", 1.0],
        ["breast-dist-decr", 0.6],
    ]
    for tname, wf in stack:
        tp = TargetService.target_full_path(tname)
        if not tp:
            continue
        w = flatten * float(wf)
        if w <= 0.001:
            continue
        TargetService.load_target(human, tp, weight=w, name=tname)
        applied.append([tname, round(w, 3)])
    if applied:
        TargetService.bake_targets(human)
    stats["chest_flatten_targets"] = applied

# ---------- 2. 标准骨架（自带权重，不需要 auto weights） ----------
# 顺序很重要：先绑骨（权重按顶点索引对齐导入），再删 helper 顶点。
# 反过来先删顶点会让索引整体错位，权重绑到邻居身上——摆姿时手臂直接飞出去。
# add_builtin_rig 直接返回它建的骨架对象；不要再"取场景里第一个骨架"，
# 那会拿到 MHM 流程遗留的另一副骨架，改名和摆姿全部落到错误的骨架上。
# 用 UI 的默认档 default_no_toes；写成 "default" 会拿到另一套骨架，权重文件对不上会撕网格
arm = HumanService.add_builtin_rig(human, "default_no_toes", import_weights=True)
if arm is None:
    raise RuntimeError("MPFB 没能生成骨架")
for o in [o for o in bpy.data.objects if o.type == "ARMATURE" and o is not arm]:
    bpy.data.objects.remove(o, do_unlink=True)
stats["bones_raw"] = len(arm.data.bones)

# ---------- 2b. 衣库：把 MPFB 的 mhclo 资产套到身上（可选） ----------
# 顺序死规矩：必须在**删 helper 顶点之前**加衣服。mhclo 里的顶点索引是对着
# "带 helper 的原始 basemesh" 存的，先删顶点再 fit，衣服会整体错位（和绑骨那个坑同源）。
# garments 里每项写成 "关键字|clothes" 或 "关键字|hair"，关键字按 mhclo 文件名模糊匹配。
garment_objs = []
garment_report = []
for spec in (P.get("garments") or []):
    key, _, kind = str(spec).partition("|")
    key = key.strip().lower()
    kind = (kind or "clothes").strip().lower()
    try:
        from bl_ext.user_default.mpfb.services import AssetService
        all_assets = []
        for root in AssetService.get_asset_roots(kind):
            all_assets.extend(Path(root).rglob("*.mhclo"))
        # key 为空 / "*" = 该 kind 下的兜底：取文件名最短的那个（通常是基础款 T 恤/便鞋）
        hits = ([p for p in all_assets if key in p.stem.lower()]
                if key and key != "*" else list(all_assets))
        if not hits:
            garment_report.append([spec, "MISSING", "asset pack 未安装"])
            continue
        # 同名命中一堆（shirts01 里带 shirt 的有 T 恤 / polo / 老头衫）：按"像不像正经衣服"排序。
        #   crude = 低模占位款（头发丝一样的布片），打 -40；
        #   male / female 按人体性别加分，反性别直接排除（男身套女装会顶破胸口）；
        #   polo / business / formal 这类词反而更像"衬衫"，加一点；
        #   最后才用文件名长度当稳定兜底（短名通常是作者主推的基础款）。
        male = float(P.get("gender") or 0.5) >= 0.5

        def _score(p):
            s = p.stem.lower()
            if "_female" in s and male:
                return None
            if "_male" in s and not male:
                return None
            v = 0
            if "crude" in s:
                v -= 40
            if "polo" in s:
                v += 12
            if ("_male" in s) == male and ("_male" in s or "_female" in s):
                v += 10
            return (-v, len(p.stem), str(p))

        ranked = [(sc, p) for p in hits for sc in [_score(p)] if sc is not None]
        if not ranked:
            garment_report.append([spec, "MISSING", "只有反性别款"])
            continue
        ranked.sort()
        hit = ranked[0][1]
        obj = HumanService.add_mhclo_asset(
            str(hit), human,
            asset_type=("Hair" if kind == "hair" else "Clothes"),
            subdiv_levels=0, material_type="MAKESKIN",
            set_up_rigging=True, interpolate_weights=True,
            import_subrig=False, import_weights=True)
        if obj is None:
            garment_report.append([spec, "MISSING"])
            continue
        # 对象名决定前端图层名与颜色：统一用小写英文，前端按关键字上色
        alias = key.replace(" ", "_") if (key and key != "*") else hit.stem.lower()[:24]
        obj.name = "%s_%s" % (kind, alias)
        garment_objs.append(obj)
        garment_report.append([spec, "OK", hit.stem, len(obj.data.vertices)])
    except Exception as e:  # 单件失败不连带整条人体失败
        garment_report.append([spec, "ERR", str(e)[:200]])
stats["garments"] = garment_report

# 只留"人"这一块：MPFB 的 basemesh 里还混着 helper 几何（眼球/牙/舌/关节球/衣物代理），
# 平时靠 MASK 修改器遮着，导出 GLB 与摆姿时容易露出来。权重已经导好了，这里删掉不影响绑定。
import bmesh


def _drop_verts(indices):
    if not indices:
        return
    bm = bmesh.new()
    bm.from_mesh(human.data)
    bm.verts.ensure_lookup_table()
    bmesh.ops.delete(bm, geom=[bm.verts[i] for i in indices], context='VERTS')
    bm.to_mesh(human.data)
    bm.free()
    human.data.update()


def _group_verts(name):
    g = human.vertex_groups.get(name)
    if not g:
        return set()
    return {v.index for v in human.data.vertices
            for gg in v.groups if gg.group == g.index and gg.weight > 0.01}


helper_idx = _group_verts("HelperGeometry") | _group_verts("JointCubes")
_drop_verts(sorted(helper_idx))
stats["helper_verts_removed"] = len(helper_idx)

bm = bmesh.new()
bm.from_mesh(human.data)
bm.verts.ensure_lookup_table()
seen = set()
islands = []
for v in bm.verts:
    if v.index in seen:
        continue
    stack = [v]
    comp = []
    seen.add(v.index)
    while stack:
        cur = stack.pop()
        comp.append(cur.index)
        for e in cur.link_edges:
            o = e.other_vert(cur)
            if o.index not in seen:
                seen.add(o.index)
                stack.append(o)
    islands.append(comp)
bm.free()
islands.sort(key=len, reverse=True)
if len(islands) > 1:
    rest = sorted(i for c in islands[1:] for i in c)
    _drop_verts(rest)
    stats["shell_islands_dropped"] = len(islands) - 1
    stats["shell_verts_removed"] = len(rest)

for m in [m for m in human.modifiers if m.type == 'MASK']:
    human.modifiers.remove(m)

stats["vertices"] = len(human.data.vertices)
stats["faces"] = len(human.data.polygons)

groups = {g.name: len([v for v in human.data.vertices if any(g.index == gg.group for gg in v.groups)])
          for g in human.vertex_groups}
stats["vertex_groups"] = len(human.vertex_groups)
stats["weighted_bones"] = len([k for k, n in groups.items() if n > 0])
if stats["weighted_bones"] < 10:
    print("WARN_LOW_WEIGHTS", stats["weighted_bones"])

# ---------- 3. 主链改名（前端预设 / 拖拽靠这套名字） ----------
renamed = {}
for old, new in P["canon"].items():
    b = arm.data.bones.get(old)
    if b is None:
        continue
    b.name = new
    renamed[old] = new
stats["renamed"] = renamed
stats["bones"] = sorted([b.name for b in arm.data.bones])

# ---------- 4. 归一高度 ----------
def world_bbox_z(o):
    zs = [(o.matrix_world @ Vector(c)).z for c in o.bound_box]
    return min(zs), max(zs)

zmin, zmax = world_bbox_z(human)
cur_h = zmax - zmin
stats["height_before"] = round(cur_h, 4)
if cur_h > 0.01:
    k = float(P["target_height"]) / cur_h
    # 人体一般是骨架的子物体：只缩骨架就够，两边都缩会变成 k²（1.555m → 1.90m 那种）
    arm.scale = (k, k, k)
    if human.parent is not arm:
        human.scale = (human.scale.x * k, human.scale.y * k, human.scale.z * k)
    bpy.context.view_layer.update()
    # bound_box 是缓存的，缩完量一次还会差几毫米，这里再按实测高度补一次
    zh1, zh2 = world_bbox_z(human)
    if (zh2 - zh1) > 0.01:
        k2 = float(P["target_height"]) / (zh2 - zh1)
        arm.scale = (arm.scale.x * k2, arm.scale.y * k2, arm.scale.z * k2)
        bpy.context.view_layer.update()
    # 落到地面：整体平移，让脚底在 z=0
    zmin2, _ = world_bbox_z(human)
    arm.location.z -= zmin2
    bpy.context.view_layer.update()
zmin3, zmax3 = world_bbox_z(human)
stats["height_after"] = round(zmax3 - zmin3, 4)

# ---------- 5. 导出 GLB ----------
bpy.ops.object.select_all(action='DESELECT')
human.select_set(True)
arm.select_set(True)
for g in garment_objs:
    g.select_set(True)
bpy.context.view_layer.objects.active = arm
bpy.ops.export_scene.gltf(
    filepath=P["out_glb"],
    export_format='GLB',
    use_selection=True,
    export_skins=True,
    export_apply=False,
    export_yup=True,
)

# ---------- 6. 姿势预览（复用 Workbench 黏土观感） ----------
if P.get("preview_dir"):
    sc.render.engine = 'BLENDER_WORKBENCH'
    sc.render.resolution_x = P["w"]
    sc.render.resolution_y = P["h"]
    sc.render.image_settings.file_format = 'PNG'
    sh = sc.display.shading
    sh.light = 'STUDIO'
    sh.color_type = 'OBJECT'
    sh.show_cavity = True
    sh.cavity_type = 'BOTH'
    sh.show_shadows = True
    sh.shadow_intensity = 0.3
    sh.show_object_outline = True
    sh.background_type = 'VIEWPORT'
    sh.background_color = (0.17, 0.18, 0.20)
    sc.view_settings.view_transform = 'Standard'
    sc.display.render_aa = '8'
    human.color = (0.72, 0.73, 0.75, 1)

    camp = bpy.data.cameras.new("cam")
    camp.sensor_fit = 'VERTICAL'
    camp.sensor_height = 24.0
    camp.lens = 42.0
    cam = bpy.data.objects.new("cam", camp)
    sc.collection.objects.link(cam)
    sc.camera = cam
    empty = bpy.data.objects.new("aim", None)
    sc.collection.objects.link(empty)
    empty.location = (0, 0, 0.95)
    con = cam.constraints.new('TRACK_TO')
    con.target = empty
    con.track_axis = 'TRACK_NEGATIVE_Z'
    con.up_axis = 'UP_Y'
    d = 3.4
    cam.location = (d * math.sin(math.radians(30)), -d * math.cos(math.radians(30)), 1.15)

    bpy.ops.object.select_all(action='DESELECT')
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode='POSE')

    def reset_pose():
        for pb in arm.pose.bones:
            pb.rotation_mode = 'XYZ'
            pb.rotation_euler = (0, 0, 0)
            pb.location = (0, 0, 0)

    shots = []
    for tag, rots in P["poses"].items():
        reset_pose()
        bpy.context.view_layer.update()
        # 整身下落（坐姿）：压骨架根 root 的位移，其他骨一律不动。
        # 单位是模型米，要换算到 root 的骨骼局部轴（骨架带 Z-up→Y-up 旋转，不能直接改 z）。
        drop = 0.0
        if isinstance(rots, dict):
            try:
                drop = float(rots.get("__drop") or 0.0)
            except (TypeError, ValueError):
                drop = 0.0
        if drop:
            rb = arm.pose.bones.get("root") or arm.pose.bones.get("hips")
            if rb:
                axis_local = (rb.bone.matrix_local.to_3x3().inverted() @ Vector((0.0, -drop, 0.0)))
                rb.location = axis_local
                bpy.context.view_layer.update()
        # 姿势写法两种：
        #   {"upper_arm.R": (0, 0, 55)}            → 骨骼局部 XYZ 欧拉角（和 19 骨链路一致）
        #   {"upper_arm.R": {"axis": "Y", "deg": 55}} → 绕世界轴摆，抬手/迈步方向可预期
        for bn, rot in rots.items():
            if str(bn).startswith("__"):      # __drop 等控制键已单独处理，别当骨头去查
                continue
            pb = arm.pose.bones.get(bn)
            if not pb:
                continue
            if isinstance(rot, dict) and "aim" in rot:
                # 把骨头指向给定方向（骨架空间）：算 axis-angle 再换到骨骼局部
                tgt = Vector(rot["aim"]).normalized()
                cur = pb.y_axis.normalized()
                axis = cur.cross(tgt)
                if axis.length > 1e-5:
                    axis.normalize()
                    ang = cur.angle(tgt)
                    axis_local = (pb.bone.matrix_local.to_3x3().inverted() @ axis).normalized()
                    pb.rotation_mode = 'QUATERNION'
                    pb.rotation_quaternion = Quaternion(axis_local, ang)
                    bpy.context.view_layer.update()
            elif isinstance(rot, dict):
                axis_v = Vector({"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}[str(rot.get("axis", "Z")).upper()])
                # 把世界轴换算到骨骼自己的局部坐标系里再设四元数：
                # 直接改 pb.matrix 会连带骨架的归一化缩放，导出去就是剪切/拉丝（第一版手臂被拉成一张膜）
                axis_local = (pb.bone.matrix_local.to_3x3().inverted() @ axis_v).normalized()
                pb.rotation_mode = 'QUATERNION'
                pb.rotation_quaternion = Quaternion(axis_local, math.radians(float(rot.get("deg", 0))))
                bpy.context.view_layer.update()
            else:
                pb.rotation_mode = 'XYZ'
                pb.rotation_euler = tuple(math.radians(v) for v in rot)
        bpy.context.view_layer.update()
        # 坐姿整身下沉后相机仍瞄 0.95m 就会俯视头顶：跟随下沉并退远一点，保证全身在画面里
        empty.location = (0, 0, 0.95 - drop * 0.6)
        dd = 3.4 + drop * 1.5
        cam.location = (dd * math.sin(math.radians(30)), -dd * math.cos(math.radians(30)),
                        1.15 - drop * 0.45)
        bpy.context.view_layer.update()
        fp = "%s/%s_%s.png" % (P["preview_dir"], P["prefix"], tag)
        sc.render.filepath = fp
        bpy.ops.render.render(write_still=True)
        shots.append(tag if Path(fp).is_file() else (tag + ":MISSING"))
        print("PREVIEW", fp, Path(fp).is_file())
    stats["previews"] = shots

out = Path(P["out_glb"])
stats["out_glb"] = P["out_glb"]
stats["out_bytes"] = out.stat().st_size if out.is_file() else 0
stats["seconds"] = round(time.time() - t0, 1)
with open(P["out_meta"], "w", encoding="utf-8") as f:
    json.dump(stats, f, ensure_ascii=False, indent=1)
print("OK", json.dumps(stats, ensure_ascii=False))
'''


def _run(params: dict, timeout: int = 600) -> dict:
    exe = blender_previz.blender_exe()
    if not exe:
        raise RuntimeError("没有找到 Blender：请在 设置 → blender_exe 填可执行文件路径")
    with tempfile.TemporaryDirectory(prefix="mpfb_") as td:
        pj = Path(td) / "p.json"
        pj.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
        sp = Path(td) / "run.py"
        sp.write_text(_SCRIPT, encoding="utf-8")
        try:
            r = subprocess.run([exe, "-b", "--factory-startup", "-noaudio", "-P", str(sp), "--", str(pj)],
                               capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"MPFB 生成超时（>{timeout}s）")
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "")[-800:]
        raise RuntimeError("MPFB 生成失败：" + tail.replace("\n", " ")[:500])
    meta = Path(params["out_meta"])
    if not meta.is_file():
        tail = (r.stdout or "")[-800:]
        raise RuntimeError("MPFB 没有产出 stats：" + tail.replace("\n", " ")[:500])
    return json.loads(meta.read_text(encoding="utf-8"))


def build(out_glb: str | Path, out_meta: str | Path,
          preview_dir: str | Path | None = None, prefix: str = "mpfb",
          w: int = 820, h: int = 1180, poses: dict | None = None,
          timeout: int = 600, **opts) -> dict:
    """生成参数化人体 + 标准骨架 + 导出带 skin 的 GLB（可选渲几档姿势图）。"""
    p = dict(DEFAULT_PARAMS)
    p.update({k: v for k, v in opts.items()
              if k in DEFAULT_PARAMS or k in ("target_height", "flatten_targets", "garments")})
    params = {
        "out_glb": str(Path(out_glb).resolve()), "out_meta": str(Path(out_meta).resolve()),
        "w": w, "h": h, "prefix": prefix,
        "preview_dir": str(Path(preview_dir).resolve()) if preview_dir else "",
        "poses": poses or MPFB_POSE_PRESETS,
        "mpfb_module": MPFB_MODULE,
        "canon": CANON_BONES,
    }
    params.update(p)
    return _run(params, timeout=timeout)