import bpy, os, math

GLB = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_body_84308__preposed.glb"
OUT = r"D:\WFMJ\drama-studio\docs\screenshots"

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=GLB)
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
scene.display.shading.show_cavity = not os.environ.get("MH_FLAT")
scene.display.shading.cavity_type = 'BOTH'
scene.display.shading.curvature_ridge_factor = 1.2
scene.render.resolution_x = 720
scene.render.resolution_y = 940
world = bpy.data.worlds.new("World")
scene.world = world
world.color = (0.10, 0.115, 0.135)

def cam(name, loc, ortho=1.9, rx=720, ry=940):
    d = bpy.data.cameras.new(name)
    d.type = 'ORTHO'
    d.ortho_scale = ortho
    c = bpy.data.objects.new(name, d)
    bpy.context.collection.objects.link(c)
    c.location = loc
    yaw = {"front": 0, "right": 90, "back": 180}[name]
    c.rotation_euler = (math.radians(90), 0, math.radians(yaw))
    scene.render.resolution_x = rx
    scene.render.resolution_y = ry
    return c

scene.render.resolution_x = 900
scene.render.resolution_y = 1180
for name, loc in {"front": (0, -4.2, 0.95), "right": (4.2, 0, 0.95), "back": (0, 4.2, 0.95)}.items():
    scene.camera = cam(name, loc)
    scene.render.filepath = os.path.join(OUT, f"_voxel_{name}.png")
    bpy.ops.render.render(write_still=True)

q = bpy.data.objects.new("3qcam", bpy.data.cameras.new("3qcam"))
bpy.context.collection.objects.link(q)
q.data.type = 'ORTHO'
q.data.ortho_scale = 1.9
q.location = (3.0, -3.0, 0.95)
q.rotation_euler = (math.radians(90), 0, math.radians(45))
scene.camera = q
scene.render.filepath = os.path.join(OUT, "_voxel_3q.png")
bpy.ops.render.render(write_still=True)
print("voxel render ok")


