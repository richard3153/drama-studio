# -*- coding: utf-8 -*-
"""角色白模的 Blender 后处理 + 自动绑骨（服务层）。

为什么需要这一层：Hunyuan3D 出来的角色网格是**体素等值面**——表面是一级级梯田状台阶，
没有真实拓扑、没有 UV、没有骨架，只能看体块，进不了任何需要"动起来"的环节。
Blender 在离线侧能做的恰好是三件事：

  1. 后处理（`postprocess`）：归一 1.72m → Voxel Remesh 4mm → Smooth 3 次 → Decimate
     到 15 万面 → shade smooth。保守档是实测出来的：4mm / 3 次能把台阶抹平而保住
     衣领袖口褶和鞋型；激进档（6.5mm / 12 次）会变成橡皮泥，五官和衣领全糊。
  2. 绑骨（`rig`）：19 骨人形骨架 + ARMATURE_AUTO 自动权重，导出带 skin 的 GLB。
  3. 姿势预览：按预设摆几个姿势渲出来，前端 MeshViewer 里可以直接切换看。

绑骨有一条硬限制，必须在使用侧说清楚：**只能绑素体（SAM3D / MHR 那种四肢分离的
人体拓扑），不能绑 Hunyuan3D 的衣服外壳**。外壳的双臂是贴在躯干上的实心块，腋下
和袖子连成一片，自动权重分不开——实测抬到 62° 时手臂就被拽成面条、肩袖出现缺口。
外壳的正确定位是 previz 体块和外观参考，不是可动角色。

姿势幅度同理：素体上超过 60° 的外展仍会拉丝，所以预设都压在 45° 以内（转头 30°、
迈步 18°、招手 45°）。要真正的表演动作，交给视频模型，不要在这里硬拗。
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

from . import blender_previz

# 保守档：实测最优，改这三个数之前先看本文档开头的说明。
DEFAULT_PARAMS = {
    "height": 1.72,          # 归一高度（米）
    "voxel": 0.004,          # Voxel Remesh 体素尺寸（米）
    "smooth_factor": 0.30,   # Smooth 强度
    "smooth_iter": 3,        # Smooth 次数
    "target_faces": 150000,  # 减面目标
}

# 姿势预设：键 = 前端开关名，值 = {骨名: (rx, ry, rz) 角度}。幅度都压在安全区。
POSE_PRESETS = {
    "rest": {},
    "turn": {"head": (0, 0, 30), "neck": (0, 0, 12), "chest": (0, 0, 8)},
    "step": {"thigh.L": (18, 0, 0), "shin.L": (-12, 0, 0),
             "thigh.R": (-14, 0, 0), "shin.R": (18, 0, 0),
             "upper_arm.L": (-10, 0, 0), "upper_arm.R": (10, 0, 0)},
    # 绕骨骼局部 Z 轴才是"摆动"（绕 Y 是扭转）。.R 在 -X 侧，外展要用正角度；
    # 负角度是内收，手会插进躯干里——第一版就是这么错的。
    "wave": {"upper_arm.R": (0, 0, 55), "forearm.R": (0, 0, 20), "head": (0, -8, 0)},
}

_SCRIPT = r'''
import bpy
import json
import math
import sys
import time
from pathlib import Path
from mathutils import Vector

argv = sys.argv
P = json.load(open(argv[argv.index("--") + 1], encoding="utf-8"))
t0 = time.time()
H = float(P["height"])

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.render.engine = 'BLENDER_WORKBENCH'
sc.render.resolution_x = P["w"]
sc.render.resolution_y = P["h"]
sc.render.resolution_percentage = 100
sc.render.image_settings.file_format = 'PNG'

sh = sc.display.shading
sh.light = 'STUDIO'
sh.color_type = 'OBJECT'
sh.show_cavity = True
sh.cavity_type = 'BOTH'
sh.curvature_ridge_factor = 1.2
sh.curvature_valley_factor = 1.0
sh.show_shadows = True
sh.shadow_intensity = 0.3
sh.show_object_outline = True
sh.background_type = 'WORLD'
sc.view_settings.view_transform = 'Standard'
sc.view_settings.exposure = 0.1
sc.display.render_aa = '8'

wd = bpy.data.worlds.new("W")
wd.use_nodes = True
wd.color = (0.72, 0.73, 0.76)
wd.node_tree.nodes["Background"].inputs[0].default_value = (0.86, 0.87, 0.90, 1)
wd.node_tree.nodes["Background"].inputs[1].default_value = 1.0
sc.world = wd


def bbox(o):
    pts = [Vector(c) for c in o.bound_box]
    return (Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts))),
            Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts))))


bpy.ops.import_scene.gltf(filepath=P["glb"])
objs = [o for o in sc.objects if o.type == 'MESH']
if not objs:
    print("NO_MESH")
    sys.exit(1)
bpy.ops.object.select_all(action='DESELECT')
for o in objs:
    o.select_set(True)
bpy.context.view_layer.objects.active = objs[0]
if len(objs) > 1:
    bpy.ops.object.join()
obj = bpy.context.view_layer.objects.active
obj.name = "char"
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

# 归一：身高 H、脚底 z=0、水平居中
mn, mx = bbox(obj)
s = H / max(mx.z - mn.z, 1e-6)
obj.scale = (s, s, s)
bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
mn, mx = bbox(obj)
obj.location = (-(mn.x + mx.x) / 2, -(mn.y + mx.y) / 2, -mn.z)
bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
mn, mx = bbox(obj)
stats = {"height": round(mx.z - mn.z, 3), "width": round(mx.x - mn.x, 3),
         "depth": round(mx.y - mn.y, 3), "faces_in": len(obj.data.polygons)}

# 后处理：素体本来就有干净拓扑，跳过体素重采样免得把指节糊掉
if P.get("remesh", True):
    obj.data.remesh_voxel_size = float(P["voxel"])
    obj.data.remesh_voxel_adaptivity = 0.0
    bpy.ops.object.voxel_remesh()
if P.get("smooth_iter", 0):
    m = obj.modifiers.new("sm", 'SMOOTH')
    m.factor = float(P["smooth_factor"])
    m.iterations = int(P["smooth_iter"])
    bpy.ops.object.modifier_apply(modifier=m.name)
faces = len(obj.data.polygons)
target = int(P.get("target_faces") or 0)
if target and faces > target:
    d = obj.modifiers.new("dec", 'DECIMATE')
    d.decimate_type = 'COLLAPSE'
    d.ratio = target / float(faces)
    bpy.ops.object.modifier_apply(modifier=d.name)
bpy.ops.object.shade_smooth()
try:
    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(45))
except Exception:
    pass
stats["faces"] = len(obj.data.polygons)
stats["verts"] = len(obj.data.vertices)

# ---------- 绑骨 ----------
# 比例按身高取：hips 0.50 / 胸 0.66-0.78 / 颈 0.78 / 头 0.845-0.96，手臂外 0.15、腿内侧 0.085。
# 角色正面朝 -Y，.L 在 +X 侧。
RATIO = {
    "hips": (0.00, 0.0, 0.500, 0.00, 0.0, 0.580),
    "spine": (0.00, 0.0, 0.580, 0.00, 0.0, 0.660),
    "chest": (0.00, 0.0, 0.660, 0.00, 0.0, 0.780),
    "neck": (0.00, 0.0, 0.780, 0.00, 0.0, 0.845),
    "head": (0.00, 0.0, 0.845, 0.00, 0.0, 0.960),
    "shoulder.L": (0.030, 0.0, 0.775, 0.150, 0.0, 0.775),
    "upper_arm.L": (0.150, 0.0, 0.775, 0.175, 0.0, 0.630),
    "forearm.L": (0.175, 0.0, 0.630, 0.190, 0.0, 0.500),
    "hand.L": (0.190, 0.0, 0.500, 0.195, 0.0, 0.440),
    "thigh.L": (0.085, 0.0, 0.500, 0.090, 0.0, 0.280),
    "shin.L": (0.090, 0.0, 0.280, 0.092, 0.0, 0.060),
    "foot.L": (0.092, 0.0, 0.060, 0.092, 0.120, 0.020),
}
PARENT = {
    "hips": None, "spine": "hips", "chest": "spine", "neck": "chest", "head": "neck",
    "shoulder.L": "chest", "upper_arm.L": "shoulder.L", "forearm.L": "upper_arm.L", "hand.L": "forearm.L",
    "thigh.L": "hips", "shin.L": "thigh.L", "foot.L": "shin.L",
}
for name in list(RATIO):
    if name.endswith(".L"):
        r = name[:-2] + ".R"
        v = RATIO[name]
        RATIO[r] = (-v[0], v[1], v[2], -v[3], v[4], v[5])
        p = PARENT[name]
        PARENT[r] = (p[:-2] + ".R") if p and p.endswith(".L") else p

arm_data = bpy.data.armatures.new("rig")
arm = bpy.data.objects.new("rig", arm_data)
sc.collection.objects.link(arm)
bpy.ops.object.select_all(action='DESELECT')
arm.select_set(True)
bpy.context.view_layer.objects.active = arm
bpy.ops.object.mode_set(mode='EDIT')
eb = arm_data.edit_bones
for name, (hx, hy, hz, tx, ty, tz) in RATIO.items():
    b = eb.new(name)
    b.head = Vector((hx * H, hy * H, hz * H))
    b.tail = Vector((tx * H, ty * H, tz * H))
for name, p in PARENT.items():
    if p:
        eb[name].parent = eb[p]
        eb[name].use_connect = (eb[name].head - eb[p].tail).length < 0.02
bpy.ops.object.mode_set(mode='OBJECT')

bpy.ops.object.select_all(action='DESELECT')
obj.select_set(True)
arm.select_set(True)
bpy.context.view_layer.objects.active = arm
try:
    bpy.ops.object.parent_set(type='ARMATURE_AUTO')
    stats["rig"] = "auto_weights"
except Exception as e:
    print("AUTO_WEIGHT_FAILED", e)
    bpy.ops.object.parent_set(type='ARMATURE_NAME')
    stats["rig"] = "name_weights"
# Bone Heat 在实心体块上常常只解出部分骨骼（日志里的 "failed to find solution for
# one or more bones"）：它会建出顶点组但权重几乎全 0，摆姿时对应肢体纹丝不动，
# 光看"组存在"是查不出来的。这里按**权重和**判定：某根骨的总权重低于 0.05，
# 就当它没绑上。缺骨超过 1/3 就改用骨骼包络重算一遍——包络对体块类网格更稳。
totals = {}
for b in arm_data.bones:
    vg = obj.vertex_groups.get(b.name)
    totals[b.name] = 0.0
    if vg is None:
        continue
    gi = vg.index
    s = 0.0
    for v in obj.data.vertices:
        for g in v.groups:
            if g.group == gi:
                s += g.weight
                break
    totals[b.name] = s
empty_bones = [n for n, s in totals.items() if s < 0.05]
stats["empty_bones"] = empty_bones
if len(empty_bones) > len(arm_data.bones) // 3:
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.parent_clear(type='CLEAR_KEEP_TRANSFORM')
    for b in arm_data.bones:
        b.envelope_distance = 0.07
        b.head_radius = 0.06
        b.tail_radius = 0.05
    bpy.ops.object.parent_set(type='ARMATURE_ENVELOPE')
    stats["rig"] = "envelope_fallback"
stats["bones"] = len(arm_data.bones)

bpy.ops.object.select_all(action='DESELECT')
obj.select_set(True)
arm.select_set(True)
bpy.context.view_layer.objects.active = arm
bpy.ops.export_scene.gltf(filepath=P["out_glb"], export_format='GLB',
                          use_selection=True, export_apply=False,
                          export_skins=True, export_yup=True)
g = Path(P["out_glb"])
stats["out_glb"] = P["out_glb"]
stats["out_bytes"] = g.stat().st_size if g.is_file() else 0

# ---------- 姿势预览 ----------
if P.get("preview_dir"):
    camp = bpy.data.cameras.new("cam")
    camp.sensor_fit = 'VERTICAL'
    camp.sensor_height = 24.0
    camp.lens = 42.0
    cam = bpy.data.objects.new("cam", camp)
    sc.collection.objects.link(cam)
    sc.camera = cam
    empty = bpy.data.objects.new("aim", None)
    sc.collection.objects.link(empty)
    empty.location = (0, 0, H * 0.52)
    con = cam.constraints.new('TRACK_TO')
    con.target = empty
    con.track_axis = 'TRACK_NEGATIVE_Z'
    con.up_axis = 'UP_Y'
    d = 3.4
    cam.location = (d * math.sin(math.radians(35)), -d * math.cos(math.radians(35)),
                    H * 0.52 + d * math.tan(math.radians(6)))
    obj.color = (0.72, 0.73, 0.75, 1)

    def reset_pose():
        for pb in arm.pose.bones:
            pb.rotation_mode = 'XYZ'
            pb.rotation_euler = (0, 0, 0)
            pb.location = (0, 0, 0)

    bpy.ops.object.select_all(action='DESELECT')
    arm.select_set(True)
    bpy.context.view_layer.objects.active = arm
    bpy.ops.object.mode_set(mode='POSE')
    shots = []
    for tag, rots in P["poses"].items():
        reset_pose()
        for bn, rot in rots.items():
            pb = arm.pose.bones.get(bn)
            if pb:
                pb.rotation_mode = 'XYZ'
                pb.rotation_euler = tuple(math.radians(v) for v in rot)
        bpy.context.view_layer.update()
        fp = "%s/%s_%s.png" % (P["preview_dir"], P["prefix"], tag)
        sc.render.filepath = fp
        bpy.ops.render.render(write_still=True)
        shots.append(tag)
    stats["previews"] = shots

stats["seconds"] = round(time.time() - t0, 1)
with open(P["out_meta"], "w", encoding="utf-8") as f:
    json.dump(stats, f, ensure_ascii=False, indent=1)
print("OK", json.dumps(stats, ensure_ascii=False))
'''


def _run(params: dict, timeout: int = 900) -> dict:
    """把参数 + 内嵌脚本丢给 headless Blender，返回 stats。"""
    exe = blender_previz.blender_exe()
    if not exe:
        raise RuntimeError("没有找到 Blender：请在 设置 → blender_exe 填可执行文件路径")
    with tempfile.TemporaryDirectory(prefix="charmesh_") as td:
        pj = Path(td) / "p.json"
        pj.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
        sp = Path(td) / "run.py"
        sp.write_text(_SCRIPT, encoding="utf-8")
        try:
            r = subprocess.run([exe, "-b", "--factory-startup", "-noaudio",
                                "-P", str(sp), "--", str(pj)],
                               capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Blender 处理超时（>{timeout}s）")
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "")[-600:]
        raise RuntimeError("Blender 处理失败：" + tail.replace("\n", " ")[:400])
    meta = Path(params["out_meta"])
    if not meta.is_file():
        tail = (r.stdout or "")[-600:]
        raise RuntimeError("Blender 没有产出 stats：" + tail.replace("\n", " ")[:400])
    return json.loads(meta.read_text(encoding="utf-8"))


def postprocess(glb_in: str | Path, out_glb: str | Path, out_meta: str | Path,
                preview_dir: str | Path | None = None, prefix: str = "mesh",
                w: int = 820, h: int = 1180, remesh: bool = True,
                timeout: int = 900, **opts) -> dict:
    """保守档后处理 + 绑骨 + 姿势预览，一次跑完。

    remesh=False 用于 SAM3D 素体（本来就有干净拓扑）；Hunyuan3D 外壳必须 remesh。
    preview_dir 为空则不渲姿势图（只要 GLB 的场合）。
    """
    p = dict(DEFAULT_PARAMS)
    p.update({k: v for k, v in opts.items() if k in DEFAULT_PARAMS})
    params = {
        "glb": str(glb_in), "out_glb": str(out_glb), "out_meta": str(out_meta),
        "w": w, "h": h, "remesh": remesh, "prefix": prefix,
        "preview_dir": str(preview_dir) if preview_dir else "",
        "poses": POSE_PRESETS,
    }
    params.update(p)
    return _run(params, timeout=timeout)