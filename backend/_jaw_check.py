"""下颌/衣领接缝近景：body 红、hair 黑、shirt 绿，用来定位台阶到底是哪一层。"""
import bpy, math, os

glb = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\_layered_test.glb"
out = r"D:\WFMJ\drama-studio\docs\screenshots\_jaw_closeup.png"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)
for obj in bpy.data.objects:
    if obj.type != 'MESH':
        continue
    nm = obj.name.lower()
    if nm.startswith('body_skin'):
        col = (0.85, 0.12, 0.12, 1)
    elif nm.startswith('hair'):
        col = (0.02, 0.02, 0.02, 1)
    elif nm.startswith('shirt'):
        col = (0.10, 0.55, 0.15, 1)
    else:
        col = (0.5, 0.5, 0.5, 1)
    obj.color = col
    for m in obj.data.materials:
        m.diffuse_color = col

cam_data = bpy.data.cameras.new('c')
cam_data.type = 'ORTHO'
cam_data.ortho_scale = 0.20
cam = bpy.data.objects.new('c', cam_data)
bpy.context.collection.objects.link(cam)
cam.location = (0.0, -2.0, 1.442)
cam.rotation_euler = (math.radians(90), 0, 0)
scene = bpy.context.scene
scene.camera = cam
scene.render.engine = 'BLENDER_WORKBENCH'
sd = scene.display.shading
sd.light = 'STUDIO'
sd.color_type = 'OBJECT'
sd.show_cavity = False
scene.render.resolution_x = 900
scene.render.resolution_y = 700
scene.render.filepath = out
bpy.ops.render.render(write_still=True)
print("ok", out)