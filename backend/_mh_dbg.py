import numpy as np

SRC = r"D:\WFMJ\drama-studio\backend\data\sources\makehuman_base.obj"
verts, faces = [], []
cur = None
with open(SRC, encoding='utf-8', errors='ignore') as f:
    for line in f:
        if line.startswith('v '):
            verts.append([float(x) for x in line.split()[1:4]])
        elif line.startswith('g '):
            cur = line.split(None, 1)[1].strip()
        elif line.startswith('f '):
            faces.append((cur, [int(p.split('/')[0]) - 1 for p in line.split()[1:]]))

V = np.array(verts)
body_ids = np.unique(np.concatenate([np.array(i) for g, i in faces if g == 'body']))
B = V[body_ids]

joint = {}
for g in ('joint-l-shoulder', 'joint-l-elbow', 'joint-l-hand', 'joint-r-shoulder',
          'joint-r-elbow', 'joint-r-hand'):
    ids = [i for gg, idx in faces if gg == g for i in idx]
    joint[g] = V[np.unique(ids)].mean(axis=0)
    print(g, np.round(joint[g], 2).tolist(), 'n', len(np.unique(ids)))

# 手臂顶点：x > 2.2 的部分
for th in (1.8, 2.2, 2.6):
    sel = B[:, 0] > th
    print('x>', th, int(sel.sum()), 'y', np.round([B[sel, 1].min(), B[sel, 1].max()], 2).tolist(),
          'z', np.round([B[sel, 2].min(), B[sel, 2].max()], 2).tolist())

# 距离到 肩-肘-手 折线
pts = [joint['joint-l-shoulder'], joint['joint-l-elbow'], joint['joint-l-hand']]
best = np.full(len(B), np.inf)
for a, b in zip(pts[:-1], pts[1:]):
    seg = b - a
    L = np.linalg.norm(seg)
    u = seg / L
    d = B - a
    t = np.clip(d @ u, 0, L)
    dist = np.linalg.norm(d - np.outer(t, u), axis=1)
    best = np.minimum(best, dist)
print('dist percentiles on x>2.2:', np.round(np.percentile(best[B[:, 0] > 2.2], [10, 50, 90]), 2).tolist())
print('count dist<0.85 all:', int((best < 0.85).sum()), 'of', len(B))