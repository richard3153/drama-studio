import bpy, math, os

glb = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\_fix_test.glb"
out = r"D:\WFMJ\drama-studio\docs\screenshots\_head_check.png"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)
for obj in bpy.data.objects:
    if obj.type != 'MESH':
        continue
    nm = obj.name.lower()
    if nm.startswith('body_skin'):
        col = (1.0, 0.05, 0.05, 1)
    elif nm.startswith('hair'):
        col = (0.05, 0.02, 0.01, 1)
    else:
        col = (0.5, 0.5, 0.5, 1)
    obj.color = col
    for m in obj.data.materials:
        m.diffuse_color = col

cam_data = bpy.data.cameras.new('c')
cam_data.type = 'ORTHO'
cam_data.ortho_scale = 0.48
cam = bpy.data.objects.new('c', cam_data)
bpy.context.collection.objects.link(cam)
cam.location = (0.0, -2.0, 1.56)
cam.rotation_euler = (math.radians(90), 0, 0)
scene = bpy.context.scene
scene.camera = cam
scene.render.engine = 'BLENDER_WORKBENCH'
scene.display.shading.light = 'STUDIO'
scene.display.shading.color_type = 'MATERIAL'
scene.display.shading.show_cavity = False
scene.render.resolution_x = 600
scene.render.resolution_y = 600
scene.render.film_transparent = False
scene.world = bpy.data.worlds.new('W')
scene.world.color = (0.1, 0.1, 0.1)
scene.render.filepath = out
bpy.ops.render.render(write_still=True)
print('ok', out)
