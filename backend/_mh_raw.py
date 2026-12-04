"""不摆姿势，只把 body 组抽出来落成 GLB，用来隔离“源网格本身是否有问题”。"""
import numpy as np
import trimesh

SRC = r"D:\WFMJ\drama-studio\backend\data\sources\makehuman_base.obj"
DST = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\_mh_raw_body.glb"

verts, faces, cur = [], [], None
with open(SRC, 'r', encoding='utf-8', errors='ignore') as f:
    for line in f:
        if line.startswith('v '):
            verts.append([float(x) for x in line.split()[1:4]])
        elif line.startswith('g '):
            cur = line.split(None, 1)[1].strip()
        elif line.startswith('f '):
            faces.append((cur, [int(p.split('/')[0]) - 1 for p in line.split()[1:]]))

V = np.array(verts, dtype=float)
body = [idx for g, idx in faces if g == 'body']
used = np.unique(np.concatenate([np.array(i) for i in body]))
remap = {int(v): k for k, v in enumerate(used)}
V = V[used]
F = np.array([[remap[i] for i in tri] for tri in body], dtype=np.int64)

V *= 1.662 / (V[:, 1].max() - V[:, 1].min())
V[:, 1] -= V[:, 1].min() - 0.010
V[:, 0] -= (V[:, 0].min() + V[:, 0].max()) / 2

m = trimesh.Trimesh(vertices=V, faces=F, process=True)
print('raw', len(m.faces), len(m.vertices), m.is_watertight)
m.export(DST)
print('saved', DST)