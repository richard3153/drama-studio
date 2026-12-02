import bpy, os, math

SRC = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_body_84308_.glb"
DST = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_body_preposed.glb"

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=SRC)
mesh = [o for o in bpy.context.scene.objects if o.type == 'MESH'][0]
bpy.context.view_layer.objects.active = mesh
mesh.select_set(True)

# 先在原始壳上把手臂/双脚摆到位，再体素重建，避免运行时平移把干净网格拉裂
zs = [v.co.z for v in mesh.data.vertices]
zmin, zmax = min(zs), max(zs)
h = zmax - zmin

def clamp(x, a=0.0, b=1.0):
    return max(a, min(b, x))

for v in mesh.data.vertices:
    x, z = v.co.x, v.co.z
    ax = abs(x)
    sign = 1.0 if x >= 0 else -1.0
    wa = clamp((ax - 0.096 * h) / (0.021 * h)) * clamp(((zmin + 0.596 * h) - z) / (0.072 * h))
    v.co.x += sign * 0.040 * h * wa
    wf = clamp(((zmin + 0.235 * h) - z) / (0.060 * h))
    v.co.x += sign * 0.0132 * h * wf

vox = mesh.modifiers.new('vox', 'REMESH')
vox.mode = 'VOXEL'
vox.voxel_size = 0.0035
bpy.ops.object.modifier_apply(modifier=vox.name)
print('after remesh', len(mesh.data.polygons))

sm = mesh.modifiers.new('sm', 'SMOOTH')
sm.factor = 0.5
sm.iterations = 3
bpy.ops.object.modifier_apply(modifier=sm.name)

dec = mesh.modifiers.new('dec', 'DECIMATE')
dec.ratio = min(1.0, 80000 / max(1, len(mesh.data.polygons)))
bpy.ops.object.modifier_apply(modifier=dec.name)
print('final', len(mesh.data.polygons), len(mesh.data.vertices))

bpy.ops.export_scene.gltf(filepath=DST, export_format='GLB', use_selection=True)
print('saved', DST)

