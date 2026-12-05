"""下巴台阶修复前后对照：左=asset128（裁断版），右=asset129（整壳收口版）。"""
import bpy, math, sys, os

OLD = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_layered_23024_.glb"
NEW = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_layered_94529_.glb"
OUT = r"D:\WFMJ\drama-studio\docs\screenshots\_jaw_old.png"


def render(glb, out):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=glb)
    for obj in list(bpy.data.objects):
        if obj.type != 'MESH':
            continue
        nm = obj.name.lower()
        col = (0.6, 0.6, 0.6, 1)
        if nm.startswith('body'):
            col = (0.55, 0.12, 0.12, 1)
        elif nm.startswith('hair'):
            col = (0.03, 0.03, 0.04, 1)
        elif nm.startswith('shirt'):
            col = (0.10, 0.42, 0.16, 1)
        else:
            obj.hide_render = True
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
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.engine = 'BLENDER_WORKBENCH'
    sd = sc.display.shading
    sd.light = 'STUDIO'
    sd.color_type = 'OBJECT'
    sd.show_cavity = False
    sc.render.resolution_x = 900
    sc.render.resolution_y = 700
    sc.render.filepath = out
    bpy.ops.render.render(write_still=True)
    print("ok", out)


render(OLD, OUT)