"""MakeHuman 素体预处理：取 body 组 -> 测地线权重摆臂/并腿 -> 缩放落地 -> 导出 GLB。"""
import math
import os
import numpy as np
import trimesh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import dijkstra

SRC = r"D:\WFMJ\drama-studio\backend\data\sources\makehuman_base.obj"
DST = r"D:\WFMJ\drama-studio\backend\data\projects\5\shots\p5_c4_body_84308__preposed.glb"

verts, faces, cur = [], [], None
with open(SRC, 'r', encoding='utf-8', errors='ignore') as f:
    for line in f:
        if line.startswith('v '):
            verts.append([float(x) for x in line.split()[1:4]])
        elif line.startswith('g '):
            cur = line.split(None, 1)[1].strip()
        elif line.startswith('f '):
            faces.append((cur, [int(p.split('/')[0]) - 1 for p in line.split()[1:]]))

Vfull = np.array(verts, dtype=float)


def jpos(name):
    ids = [i for g, idx in faces if g == name for i in idx]
    return Vfull[np.unique(ids)].mean(axis=0)


body_faces = [idx for g, idx in faces if g == 'body']
used = np.unique(np.concatenate([np.array(i) for i in body_faces]))
remap = {int(v): k for k, v in enumerate(used)}
V = Vfull[used]
F = np.array([[remap[i] for i in tri] for tri in body_faces], dtype=np.int64)
print('body polys', len(F), 'verts', len(V))

E = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]], F[:, [1, 0]], F[:, [2, 1]], F[:, [0, 2]]])
E = E[E[:, 0] != E[:, 1]]
G = coo_matrix((np.linalg.norm(V[E[:, 0]] - V[E[:, 1]], axis=1), (E[:, 0], E[:, 1])),
               shape=(len(V), len(V))).tocsr()


def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3 - 2 * x)


def rodrigues(axis, ang):
    """轴角 → 旋转矩阵；轴退化成零向量时返回单位阵（否则归一化会除零出 NaN）。"""
    n = float(np.linalg.norm(axis))
    if not np.isfinite(n) or n < 1e-9 or abs(ang) < 1e-9:
        return np.eye(3)
    a = np.asarray(axis, dtype=float) / n
    c, s = math.cos(ang), math.sin(ang)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    return np.eye(3) * c + s * K + (1 - c) * np.outer(a, a)


def pose(tip, pivot, target, a_frac=0.10, b_frac=0.24, m1=0.88, m2=1.04, label=''):
    """以 pivot 为中心把 tip 方向旋到 target。

    权重 = 沿肢体轴的轴向斜坡（肩/髋处 10%~24% 长度内过渡）× 表面测地距离遮罩。
    遮罩窗口贴着 pivot 那一端（0.88~1.04 倍肩部测地距离），只在关节处起作用，
    腕/掌/指整圈都是满权重，不会被拧成锯齿。
    """
    u = np.asarray(tip, dtype=float) - np.asarray(pivot, dtype=float)
    L = float(np.linalg.norm(u))
    if not np.isfinite(L) or L < 1e-6:
        print(f'{label} 跳过：tip 与 pivot 重合')
        return V.copy(), np.zeros(len(V))
    u = u / L
    v = np.asarray(target, dtype=float)
    vn = float(np.linalg.norm(v))
    if not np.isfinite(vn) or vn < 1e-9:
        print(f'{label} 跳过：target 方向为零')
        return V.copy(), np.zeros(len(V))
    v = v / vn
    ang = math.acos(float(np.clip(u @ v, -1.0, 1.0)))
    if ang < 1e-4:
        print(f'{label} 跳过：角度≈0')
        return V.copy(), np.zeros(len(V))
    R = rodrigues(np.cross(u, v), ang)

    tip_id = int(np.argmin(np.linalg.norm(V - tip, axis=1)))
    gd = dijkstra(G, indices=tip_id)
    gd[~np.isfinite(gd)] = 1e9
    piv_id = int(np.argmin(np.linalg.norm(V - pivot, axis=1)))
    gp = float(gd[piv_id])
    mask = smoothstep((m2 * gp - gd) / max((m2 - m1) * gp, 1e-6))
    t = (V - pivot) @ u
    ramp = smoothstep((t - a_frac * L) / max((b_frac - a_frac) * L, 1e-6))
    w = ramp * mask

    d = V - pivot
    Vn = V + ((d @ R.T) - d) * w[:, None]
    print(f'{label} ang={math.degrees(ang):.1f} gp={gp:.2f} rot_verts={(w > 0.5).sum()}')
    return Vn, w


# ---- 手臂：五个手指带出来，摆到体侧近垂直 ----
soft = np.zeros(len(V), dtype=bool)
for side, sj_name in ((1.0, 'joint-l-shoulder'), (-1.0, 'joint-r-shoulder')):
    sj = jpos(sj_name)
    band = (V[:, 1] > 0.3) & (V[:, 1] < 5.0) & (np.sign(V[:, 0]) == side)
    cand = np.where(band)[0]
    tip = V[int(cand[np.argmax(V[cand, 0] * side)])]
    target = np.array([side * math.sin(math.radians(11.0)), -math.cos(math.radians(11.0)), 0.07])
    V, w = pose(tip, sj, target, 0.10, 0.26, 0.86, 1.02, f'arm{int(side)}')
    soft |= (w > 0.03) & (w < 0.97)

# ---- 双腿：踝关节收拢到自然站姿（内收 ~5°）----
for side, kneename, anklename in ((1.0, 'joint-l-knee', 'joint-l-ankle'),
                                  (-1.0, 'joint-r-knee', 'joint-r-ankle')):
    ankle = jpos(anklename)
    hip = np.array([side * 0.95, 0.10, 0.12])
    tip = np.array([side * 2.05, -8.05, 0.30])   # 脚掌中点，保证整只脚跟着走
    target = np.array([side * math.sin(math.radians(3.0)), -1.0, 0.0])
    V, _ = pose(tip, hip, target, 0.06, 0.20, 0.86, 1.02, f'leg{int(side)}')

# ---- 肩部过渡带松弛（去掉摆臂造成的折痕/棱）----
acc = np.zeros_like(V)
cnt = np.zeros(len(V))
for _ in range(3):
    acc[:] = 0.0
    cnt[:] = 0.0
    np.add.at(acc, E[:, 0], V[E[:, 1]])
    np.add.at(cnt, E[:, 0], 1.0)
    avg = acc / np.maximum(cnt, 1.0)[:, None]
    V[soft] = V[soft] * 0.55 + avg[soft] * 0.45
print('relaxed', int(soft.sum()), 'verts')

# ---- 女性化微调：收肩、收腰、放胯（纯按高度的 X 缩放，不改拓扑）----
def band(y, lo, hi, edge):
    return smoothstep((y - lo) / edge) * (1.0 - smoothstep((y - hi) / edge))

yy = V[:, 1]
fx = np.ones(len(V))
if not os.environ.get('MH_NOFEM'):
    # 只在躯干/胯范围内生效（|x| 小的区域），手臂与手不参与，避免手腕被剪出折痕
    torso_only = 1.0 - smoothstep((np.abs(V[:, 0]) - 0.115) / 0.045)
    fx *= 1.0 + (1.0 - 0.085 * band(yy, 1.215, 1.335, 0.075) - 1.0) * torso_only   # 肩 -8.5%
    fx *= 1.0 + (1.0 - 0.045 * band(yy, 1.020, 1.120, 0.060) - 1.0) * torso_only   # 腰 -4.5%
    fx *= 1.0 + (1.0 + 0.070 * band(yy, 0.800, 0.930, 0.070) - 1.0) * torso_only   # 胯 +7%
V[:, 0] *= fx
print('feminize x factor range', round(float(fx.min()), 3), round(float(fx.max()), 3))

# ---- 缩放 / 落地 / 居中 ----
h1 = V[:, 1].max() - V[:, 1].min()
V *= 1.662 / h1
V[:, 1] -= V[:, 1].min() - 0.010
V[:, 0] -= (V[:, 0].min() + V[:, 0].max()) / 2
print('bounds', np.round([V.min(axis=0), V.max(axis=0)], 4).tolist())

mesh = trimesh.Trimesh(vertices=V, faces=F, process=True)
mesh.merge_vertices()
if mesh.is_watertight and not os.environ.get('MH_NOSUB'):
    # 闭合流形才能安全细分：一级 Loop 细分把 2.7 万面提到 10 万级，手指轮廓更顺
    mesh = mesh.subdivide()
    mesh = trimesh.Trimesh(vertices=mesh.vertices, faces=mesh.faces, process=False)
    mesh.fix_normals()
    mesh.vertex_normals  # 触发重算
print('mesh', len(mesh.faces), len(mesh.vertices), 'watertight', mesh.is_watertight)
mesh.export(DST)
print('saved', DST)