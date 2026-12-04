import re, json, numpy as np

SRC = r"D:\WFMJ\drama-studio\backend\data\sources\makehuman_base.obj"

verts = []
groups = {}
cur = None
faces = []

with open(SRC, 'r', encoding='utf-8', errors='ignore') as f:
    for line in f:
        if line.startswith('v '):
            verts.append([float(x) for x in line.split()[1:4]])
        elif line.startswith('g '):
            cur = line.split(None, 1)[1].strip()
            groups.setdefault(cur, [])
        elif line.startswith('f '):
            idx = [int(p.split('/')[0]) - 1 for p in line.split()[1:]]
            faces.append((cur, idx))

V = np.array(verts)
print('verts', V.shape)
print('groups', len(groups))

body_faces = [idx for g, idx in faces if g == 'body']
print('body faces', len(body_faces))

joints = {}
for g in groups:
    if g.startswith('joint-'):
        vs = set()
        for gg, idx in faces:
            pass
        # collect vertices used by that group
        ids = [i for gg, idx in faces if gg == g for i in idx]
        if ids:
            joints[g] = V[np.unique(ids)].mean(axis=0)

def p(name):
    v = joints.get(name)
    return None if v is None else np.round(v, 2).tolist()

for k in ['joint-l-shoulder', 'joint-l-elbow', 'joint-l-wrist', 'joint-l-hand-1',
          'joint-r-shoulder', 'joint-r-elbow', 'joint-r-wrist',
          'joint-pelvis', 'joint-spine-1', 'joint-l-ankle', 'joint-head']:
    print(k, p(k))

body_ids = np.unique(np.concatenate([np.array(i) for i in body_faces]))
B = V[body_ids]
print('body bounds', np.round([B.min(axis=0), B.max(axis=0)], 2).tolist())

# 头部区域（Y 最高 15%）的 Z 分布，判断正脸朝向
head = B[B[:, 1] > B[:, 1].max() - 0.15 * (B[:, 1].max() - B[:, 1].min())]
print('head z range', round(head[:, 2].min(), 3), round(head[:, 2].max(), 3))
print('head z mean', round(head[:, 2].mean(), 3))