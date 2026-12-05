import bpy, os
from mathutils import Vector
glb = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\_layered_test.glb"
out = r"D:\WFMJ\drama-studio\docs\screenshots\_debug_shirt.png"
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)
for obj in bpy.data.objects:
    if obj.type != 'MESH':
        continue
    nm = obj.name.lower()
    if nm.startswith("body_skin"):
        col = (0.85, 0.05, 0.05, 1)
    elif nm.startswith("shirt"):
        col = (0.95, 0.95, 0.95, 1)
    else:
        obj.hide_render = True
        continue
    for p in obj.data.polygons:
        p.use_smooth = True
    if obj.data.materials:
        for mat in obj.data.materials:
            mat.diffuse_color = col
    obj.color = col

bpy.ops.object.empty_add(location=(0, 0, 1.22))
cam_data = bpy.data.cameras.new("cam")
cam_data.type = 'ORTHO'; cam_data.ortho_scale = 0.75
cam = bpy.data.objects.new("cam", cam_data)
bpy.context.collection.objects.link(cam)
loc = (0, -4.2, 1.22)
cam.location = loc
cam.rotation_euler = (Vector((0,0,1.22)) - Vector(loc)).to_track_quat('-Z','Z').to_euler()
scene = bpy.context.scene
scene.camera = cam
scene.render.engine = 'BLENDER_WORKBENCH'
scene.display.shading.light = 'STUDIO'
scene.display.shading.studio_light = 'paint.sl'
scene.display.shading.color_type = 'MATERIAL'
scene.display.shading.show_shadows = True
scene.render.resolution_x = 700
scene.render.resolution_y = 700
world = bpy.data.worlds.new("w"); scene.world = world; world.color=(0.08,0.09,0.1)
scene.render.filepath = out
bpy.ops.render.render(write_still=True)
print("ok")
