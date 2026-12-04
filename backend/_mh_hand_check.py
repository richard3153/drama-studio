"""只留左手（x>0.14）单独渲染，检查五指形态与手腕过渡。"""
import bpy, bmesh, os, math

GLB = os.environ.get("MH_GLB") or r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_body_84308__preposed.glb"
OUT = r"D:\WFMJ\drama-studio\docs\screenshots"
TAG = os.environ.get("MH_TAG") or ""
CX = float(os.environ.get("MH_CAMX") or 0.20)

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=GLB)
obj = [o for o in bpy.data.objects if o.type == 'MESH'][0]
bpy.context.view_layer.objects.active = obj

me = obj.data
bm = bmesh.new()
bm.from_mesh(me)
bm.verts.ensure_lookup_table()
# 从最外端（手）出发，沿边做有限跳数 BFS，只保留手 + 一段前臂
seed = max(bm.verts, key=lambda v: v.co.x)
keep = {seed}
frontier = [seed]
HOPS = 26
for _ in range(HOPS):
    nxt = []
    for v in frontier:
        for e in v.link_edges:
            w = e.other_vert(v)
            if w not in keep:
                keep.add(w)
                nxt.append(w)
    frontier = nxt
kill = [f for f in bm.faces if not all(v in keep for v in f.verts)]
bmesh.ops.delete(bm, geom=kill, context='FACES')
bm.to_mesh(me)
bm.free()
print("left hand faces", len(me.polygons))

obj.color = (0.82, 0.80, 0.78, 1)
for p in me.polygons:
    p.use_smooth = True
for mat in me.materials:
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
world = bpy.data.worlds.new("W")
scene.world = world
world.color = (0.10, 0.115, 0.135)
scene.render.resolution_x = 720
scene.render.resolution_y = 720

views = {"front": ((CX, -3.0, 0.95), (90, 0, 0)),
         "side": ((3.0, 0.0, 0.95), (90, 0, 90)),
         "top": ((CX, 0.0, 3.0), (0, 0, 0))}
for name, (loc, rot) in views.items():
    cam = bpy.data.objects.new(name, bpy.data.cameras.new(name))
    bpy.context.collection.objects.link(cam)
    cam.data.type = 'ORTHO'
    cam.data.ortho_scale = 0.34
    cam.location = loc
    cam.rotation_euler = tuple(math.radians(a) for a in rot)
    scene.camera = cam
    scene.render.filepath = os.path.join(OUT, f"_mh_hand{TAG}_{name}.png")
    bpy.ops.render.render(write_still=True)
print("hand check ok")