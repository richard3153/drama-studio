import bpy, math, os
from mathutils import Vector

SRC = r"D:\WFMJ\drama-studio\backend\data\sources\makehuman_base.obj"
OUT = r"D:\WFMJ\drama-studio\docs\screenshots"

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.wm.obj_import(filepath=SRC, forward_axis='NEGATIVE_Z', up_axis='Y')
body = bpy.context.selected_objects[0]
bpy.context.view_layer.objects.active = body
bpy.ops.object.select_all(action='SELECT')
if len(bpy.context.selected_objects) > 1:
    bpy.ops.object.join()

# 统一到 Z 轴朝上
body.rotation_euler = (math.radians(90), 0, 0)
bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
print('dims', [round(v, 2) for v in body.dimensions])

for p in body.data.polygons:
    p.use_smooth = True
mat = bpy.data.materials.new('skin')
mat.diffuse_color = (0.82, 0.80, 0.78, 1)
mat.roughness = 0.85
body.data.materials.clear()
body.data.materials.append(mat)

h = body.dimensions.z
cx = (body.bound_box[0][0] + body.bound_box[6][0]) / 2
scene = bpy.context.scene
scene.render.engine = 'BLENDER_WORKBENCH'
scene.display.shading.light = 'STUDIO'
scene.display.shading.studio_light = 'paint.sl'
scene.display.shading.color_type = 'MATERIAL'
scene.display.shading.show_cavity = True
scene.world = bpy.data.worlds.new('W')
scene.world.color = (0.10, 0.115, 0.135)
scene.render.resolution_x = 640
scene.render.resolution_y = 900

def shoot(name, rot_z, ortho, res=(640, 900), target_z=None, cam_dist=60):
    d = bpy.data.cameras.new(name)
    d.type = 'ORTHO'
    d.ortho_scale = ortho
    c = bpy.data.objects.new(name, d)
    bpy.context.collection.objects.link(c)
    c.rotation_euler = (math.radians(90), 0, math.radians(rot_z))
    c.location = (0, 0, h * 0.5 if target_z is None else target_z)
    # 沿 -Y 看向物体，再按 rot_z 旋转
    c.location = (0, -cam_dist, c.location.z)
    c.location = (
        c.location.x * math.cos(math.radians(rot_z)) - c.location.y * math.sin(math.radians(rot_z)),
        c.location.x * math.sin(math.radians(rot_z)) + c.location.y * math.cos(math.radians(rot_z)),
        c.location.z)
    scene.camera = c
    scene.render.resolution_x, scene.render.resolution_y = res
    scene.render.filepath = os.path.join(OUT, f'_mh_{name}.png')
    bpy.ops.render.render(write_still=True)

shoot('front', 0, h * 1.15)
shoot('side', 90, h * 1.15)
shoot('back', 180, h * 1.15)

# 手部特写：先找手的位置（x 最大处）
vs = [body.matrix_world @ v.co for v in body.data.vertices]
maxx = max(v.x for v in vs)
hand_vs = [v for v in vs if v.x > maxx - 1.2]
hz = sum(v.z for v in hand_vs) / len(hand_vs)
hy = sum(v.y for v in hand_vs) / len(hand_vs)
print('hand center', round(maxx, 2), round(hy, 2), round(hz, 2), len(hand_vs))
shoot('hand', 0, 3.2, res=(640, 640), target_z=hz)
print('ok')