"""只显示发壳，看底部边缘是否真的有齿（排除衣领遮挡造成的错觉）。"""
import bpy, math

glb = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\_layered_test.glb"
out = r"D:\WFMJ\drama-studio\docs\screenshots\_jaw_hair_only.png"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)
for obj in bpy.data.objects:
    if obj.type != 'MESH':
        continue
    nm = obj.name.lower()
    keep = nm.startswith('hair')
    obj.hide_render = not keep
    col = (0.05, 0.05, 0.06, 1) if keep else (0.6, 0.6, 0.6, 1)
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