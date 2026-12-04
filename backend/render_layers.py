import bpy, sys, os, math
from mathutils import Vector

glb = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\_layered_test.glb"
outdir = r"D:\WFMJ\drama-studio\docs\screenshots"
os.makedirs(outdir, exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)

colors = {
    "body_skin": (0.92, 0.89, 0.85, 1),
    "shirt": (0.97, 0.97, 0.96, 1),
    "shirt_pocket": (0.88, 0.88, 0.87, 1),
    "apron_waist": (0.20, 0.28, 0.47, 1),
    "apron_skirt": (0.26, 0.36, 0.56, 1),
    "apron_pocket": (0.20, 0.28, 0.47, 1),
    "apron_bow": (0.20, 0.28, 0.47, 1),
    "shoes": (0.95, 0.94, 0.92, 1),
    "sole": (0.48, 0.49, 0.52, 1),
    "hair": (0.20, 0.14, 0.11, 1),
}
for obj in bpy.data.objects:
    if obj.type != 'MESH':
        continue
    nm = obj.name.lower()
    col = (0.9, 0.9, 0.9, 1)
    for k, c in colors.items():
        if nm.startswith(k):
            col = c
            break
    obj.color = col
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    try:
        bpy.ops.mesh.customdata_custom_splitnormals_clear()
    except Exception as e:
        print("normals clear skipped", obj.name, e)
    obj.select_set(False)
    for p in obj.data.polygons:
        p.use_smooth = True
    if obj.data.materials:
        for mat in obj.data.materials:
            mat.diffuse_color = col
            mat.roughness = 0.8

# 相机 + 目标（Blender 导入 glTF 后是 Z-up）
bpy.ops.object.empty_add(location=(0, 0, 0.93))
target = bpy.context.object

def make_cam(name, loc):
    cam_data = bpy.data.cameras.new(name)
    cam_data.type = 'ORTHO'
    cam_data.ortho_scale = 1.9
    cam = bpy.data.objects.new(name, cam_data)
    bpy.context.collection.objects.link(cam)
    cam.location = loc
    # 相机默认朝 -Z、up +Y；先绕 X 转 90° 竖起来，再按方位绕 Z 转
    yaw = {"front": 0.0, "right": 90.0, "back": 180.0}.get(name, 0.0)
    cam.rotation_euler = (math.radians(90), 0.0, math.radians(yaw))
    return cam

def make_persp(name, loc, target=(0, 0, 0.90)):
    cam_data = bpy.data.cameras.new(name)
    cam_data.type = 'PERSP'
    cam_data.lens = 55
    cam = bpy.data.objects.new(name, cam_data)
    bpy.context.collection.objects.link(cam)
    cam.location = loc
    d = Vector(target) - Vector(loc)
    cam.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    return cam

# 灯光不影响 workbench，但保留
scene = bpy.context.scene
scene.render.engine = 'BLENDER_WORKBENCH'
scene.display.shading.light = 'STUDIO'
scene.display.shading.studio_light = 'paint.sl'
scene.display.shading.color_type = 'MATERIAL'
scene.display.shading.show_shadows = True
scene.display.shading.show_cavity = False
scene.display.shading.cavity_type = 'BOTH'
scene.display.shading.curvature_ridge_factor = 1.2
scene.render.resolution_x = 720
scene.render.resolution_y = 940
scene.render.film_transparent = False
world = bpy.data.worlds.new("World")
scene.world = world
world.color = (0.10, 0.115, 0.135)

views = {
    "front": (0, -4.2, 0.95),
    "right": (4.2, 0, 0.95),
    "back": (0, 4.2, 0.95),
}
for name, loc in views.items():
    cam = make_cam(name, loc)
    scene.camera = cam
    scene.render.filepath = os.path.join(outdir, f"_layer_{name}.png")
    bpy.ops.render.render(write_still=True)

cam = make_persp("three_quarter", (2.35, -3.35, 1.45))
scene.camera = cam
scene.render.filepath = os.path.join(outdir, "_layer_3q.png")
bpy.ops.render.render(write_still=True)
print("render ok")
