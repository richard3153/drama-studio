import bpy, math, os
from mathutils import Vector

SRC = r"D:\WFMJ\drama-studio\backend\data\sources\makehuman_base.obj"
OUT = r"D:\WFMJ\drama-studio\docs\screenshots"

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.wm.obj_import(filepath=SRC, forward_axis='NEGATIVE_Z', up_axis='Y')
objs = [o for o in bpy.context.scene.objects if o.type == 'MESH']
print('objects', len(objs))
for o in objs:
    print(' obj', o.name, len(o.data.polygons), len(o.data.vertices))

# 合并成一个网格
bpy.ops.object.select_all(action='SELECT')
bpy.context.view_layer.objects.active = objs[0]
bpy.ops.object.join()
body = bpy.context.object
print('joined', len(body.data.polygons), len(body.data.vertices))
print('bounds', [round(v, 3) for v in body.dimensions])