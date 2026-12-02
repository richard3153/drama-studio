import bpy, bmesh, math, os

SRC = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_body_84308_.glb"
DST = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_body_preposed.glb"

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=SRC)
body = [o for o in bpy.context.scene.objects if o.type == 'MESH'][0]
bpy.context.view_layer.objects.active = body
body.select_set(True)

# 切掉两只原始低模手（腕口故意留粗糙，交给最后体素重建融合）
me = body.data
bm = bmesh.new()
bm.from_mesh(me)
old = [f for f in bm.faces if all(abs(v.co.x) > 0.155 and 0.720 < v.co.z < 0.960 for v in f.verts)]
bmesh.ops.delete(bm, geom=old, context='FACES')
bm.to_mesh(me)
bm.free()
me.update()
print('cut old hand faces', len(old))

# 腕口和素体本身的开孔先补上，否则体素重建只会留下薄壳
bpy.ops.object.mode_set(mode='EDIT')
bpy.ops.mesh.select_all(action='SELECT')
bpy.ops.mesh.fill_holes(sides=0)
bpy.ops.object.mode_set(mode='OBJECT')

def ball(loc, scale):
    bpy.ops.mesh.primitive_uv_sphere_add(segments=24, ring_count=16, location=loc)
    o = bpy.context.object
    o.scale = scale
    o.select_set(True)
    return o

parts = []
for s in (-1.0, 1.0):
    parts.append(ball((s * 0.235, 0.0, 0.858), (0.044, 0.030, 0.062)))          # 握拳的掌
    parts.append(ball((s * 0.192, 0.0, 0.910), (0.045, 0.028, 0.040)))          # 腕
    parts.append(ball((s * 0.198, 0.020, 0.845), (0.011, 0.012, 0.034)))        # 拇指

bpy.ops.object.select_all(action='DESELECT')
body.select_set(True)
for p in parts:
    p.select_set(True)
bpy.context.view_layer.objects.active = body
bpy.ops.object.join()
mesh = bpy.context.object
print('joined faces', len(mesh.data.polygons))

vox = mesh.modifiers.new('vox', 'REMESH')
vox.mode = 'VOXEL'
vox.voxel_size = 0.0032
bpy.ops.object.modifier_apply(modifier=vox.name)

sm = mesh.modifiers.new('sm', 'SMOOTH')
sm.factor = 0.5
sm.iterations = 2
bpy.ops.object.modifier_apply(modifier=sm.name)

dec = mesh.modifiers.new('dec', 'DECIMATE')
dec.ratio = min(1.0, 80000 / max(1, len(mesh.data.polygons)))
bpy.ops.object.modifier_apply(modifier=dec.name)
print('final', len(mesh.data.polygons), len(mesh.data.vertices))

bpy.ops.export_scene.gltf(filepath=DST, export_format='GLB', use_selection=True)
print('saved', DST)



