import bpy, os, math

glb = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\_fix_test.glb"
outdir = r"D:\WFMJ\drama-studio\docs\screenshots"
os.makedirs(outdir, exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=glb)
for obj in list(bpy.data.objects):
    if obj.type == 'MESH' and not obj.name.lower().startswith('body_skin'):
        bpy.data.objects.remove(obj, do_unlink=True)
for obj in bpy.data.objects:
    if obj.type != 'MESH':
        continue
    obj.color = (0.82, 0.80, 0.78, 1)
    for p in obj.data.polygons:
        p.use_smooth = True
    for mat in obj.data.materials:
        mat.diffuse_color = (0.82, 0.80, 0.78, 1)
        mat.roughness = 0.85

scene = bpy.context.scene
scene.render.engine = 'BLENDER_WORKBENCH'
scene.display.shading.light = 'STUDIO'
scene.display.shading.studio_light = 'paint.sl'
scene.display.shading.color_type = 'MATERIAL'
scene.display.shading.show_shadows = True
scene.display.shading.show_cavity = True
scene.display.shading.cavity_type = 'BOTH'
scene.display.shading.curvature_ridge_factor = 1.2
scene.render.resolution_x = 640
scene.render.resolution_y = 640
world = bpy.data.worlds.new("World")
scene.world = world
world.color = (0.10, 0.115, 0.135)


def cam(name, loc, ortho):
    d = bpy.data.cameras.new(name)
    d.type = 'ORTHO'
    d.ortho_scale = ortho
    c = bpy.data.objects.new(name, d)
    bpy.context.collection.objects.link(c)
    c.location = loc
    yaw = {"front": 0, "side": 90}[name]
    c.rotation_euler = (math.radians(90), 0, math.radians(yaw))
    return c


# 左手：x≈-0.29，y0.75~0.92，z≈0
for name, loc in {"front": (-0.29, -2.0, 0.845), "side": (1.2, 0, 0.845)}.items():
    scene.camera = cam(name, loc, 0.30)
    scene.render.filepath = os.path.join(outdir, f"_hand_{name}.png")
    bpy.ops.render.render(write_still=True)
print("hand render ok")
