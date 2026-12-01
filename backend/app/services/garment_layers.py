"""人体素体 + 服装分层：用 SAM3D 人体网格当底模，生成可分解的服装层。

坐标约定与 GLB 一致：X 左右、Y 上、Z 朝前。所有层都是独立 mesh 节点，
导出后在 Three.js / Blender 里可按名字隐藏、单独赋材质。
"""
from __future__ import annotations

import math
from typing import Iterable

import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial
from trimesh.visual import TextureVisuals


SKIN = (0.905, 0.876, 0.838, 1.0)
SHIRT = (0.975, 0.972, 0.960, 1.0)
DENIM = (0.290, 0.385, 0.590, 1.0)
DENIM_DARK = (0.245, 0.330, 0.520, 1.0)
SHOE = (0.955, 0.948, 0.930, 1.0)
SOLE = (0.560, 0.565, 0.585, 1.0)
HAIR = (0.235, 0.170, 0.135, 1.0)


def _mat(name: str, color, rough=0.72):
    m = PBRMaterial(name=name, baseColorFactor=list(color),
                    metallicFactor=0.0, roughnessFactor=rough)
    try:
        m.doubleSided = True
    except Exception:
        pass
    return m


def _decorate(mesh: trimesh.Trimesh, name: str, color, rough=0.72):
    mesh.visual = TextureVisuals(material=_mat(name, color, rough))
    return mesh


def _region_shell(body: trimesh.Trimesh, face_mask: np.ndarray,
                  out_offset=0.014, thickness=0.008,
                  dir_mode: str = "axis", center=(0.0, 0.0, 0.03)) -> trimesh.Trimesh | None:
    """从人体表面抽一片区域，沿稳定的外扩方向生成有厚度的闭合薄壳。

    SAM3D 网格存在少量零法线和反向面，直接沿 vertex_normals 外扩会让身体
    从衣服里穿出来。默认改用绕轴/绕点的径向膨胀（axis/radial），法线只做兜底。
    """
    face_ids = np.where(face_mask)[0]
    if len(face_ids) < 20:
        return None
    faces = body.faces[face_ids]
    ids = np.unique(faces)
    remap = {int(v): i for i, v in enumerate(ids)}
    pts = body.vertices[ids].astype(float)
    if dir_mode == "normal":
        direction = body.vertex_normals[ids].astype(float)
        ln = np.linalg.norm(direction, axis=1)
        bad = ln < 1e-8
        direction[bad] = (0, 0, 1)
        direction = direction / np.maximum(np.linalg.norm(direction, axis=1, keepdims=True), 1e-8)
    elif dir_mode == "radial":
        direction = pts - np.asarray(center, dtype=float)
    else:
        direction = pts - np.asarray(center, dtype=float)
        direction[:, 1] = 0.0
    ln = np.linalg.norm(direction, axis=1)
    bad = ln < 1e-6
    direction[bad] = body.vertex_normals[ids][bad]
    ln = np.linalg.norm(direction, axis=1)
    bad2 = ln < 1e-8
    direction[bad2] = (0, 0, 1)
    direction = direction / np.maximum(np.linalg.norm(direction, axis=1, keepdims=True), 1e-8)

    outer = pts + direction * out_offset
    inner = pts + direction * max(0.0008, out_offset - thickness)
    n = len(ids)
    f = np.vectorize(remap.get)(faces).astype(np.int64)
    v = np.vstack([outer, inner])
    fo = f
    fi = f[:, ::-1] + n

    # 边界封边：每条只出现一次的边生成两片侧壁三角
    e = np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    es = np.sort(e, axis=1)
    uniq, cnt = np.unique(es, axis=0, return_counts=True)
    boundary = uniq[cnt == 1]
    rim = []
    for a, b in boundary:
        rim.append([a, b, b + n])
        rim.append([a, b + n, a + n])
    if rim:
        fs = np.vstack([fo, fi, np.asarray(rim, dtype=np.int64)])
    else:
        fs = np.vstack([fo, fi])
    m = trimesh.Trimesh(v, fs, process=True)
    trimesh.repair.fix_normals(m)
    return m


def _tube(levels: Iterable[dict], seg=72, thickness=0.008) -> trimesh.Trimesh:
    """参数化裙/腰头：每层一个椭圆环，内外两层 + 上下封口，带布褶。"""
    outer, inner = [], []
    for lv in levels:
        cx, cz, y = lv["cx"], lv["cz"], lv["y"]
        rx, rz = lv["rx"], lv["rz"]
        amp, waves, phase = lv.get("amp", 0.0), lv.get("waves", 8), lv.get("phase", 0.0)
        radii = lv.get("radii")
        for j in range(seg):
            a = 2 * math.pi * j / seg
            k = 1.0 + amp * math.sin(waves * a + phase)
            r = float(radii[j]) if radii is not None else None
            if r is None:
                # 椭圆环：x/z 分别用 rx/rz
                outer.append((cx + rx * k * math.cos(a), y, cz + rz * k * math.sin(a)))
                inner.append((cx + max(0.03, rx - thickness) * k * math.cos(a), y,
                              cz + max(0.03, rz - thickness) * k * math.sin(a)))
            else:
                outer.append((cx + (r + 0.0) * math.cos(a), y, cz + (r + 0.0) * math.sin(a)))
                ri = max(0.02, r - thickness)
                inner.append((cx + ri * math.cos(a), y, cz + ri * math.sin(a)))
    outer = np.asarray(outer)
    inner = np.asarray(inner)
    nl = len(levels)
    v = np.vstack([outer, inner])
    off = nl * seg
    verts = v
    faces = []
    for i in range(nl - 1):
        for j in range(seg):
            jn = (j + 1) % seg
            a, b = i * seg + j, i * seg + jn
            c, d = (i + 1) * seg + jn, (i + 1) * seg + j
            faces.append([a, b, c])
            faces.append([a, c, d])
            ai, bi = off + a, off + b
            ci, di = off + c, off + d
            faces.append([ai, ci, bi])
            faces.append([ai, di, ci])
    # 上下口封边
    for i, rev in ((0, False), (nl - 1, True)):
        for j in range(seg):
            jn = (j + 1) % seg
            a, b = i * seg + j, i * seg + jn
            ai, bi = off + a, off + b
            if rev:
                faces.append([a, ai, bi])
                faces.append([a, bi, b])
            else:
                faces.append([a, bi, ai])
                faces.append([a, b, bi])
    m = trimesh.Trimesh(verts, np.asarray(faces, dtype=np.int64), process=True)
    trimesh.repair.fix_normals(m)
    return m


def _grid_patch(pts: np.ndarray, thick_dir: np.ndarray, thickness=0.005) -> trimesh.Trimesh:
    """二维网格片 → 有厚度的薄片。pts: (nu,nv,3)。"""
    nu, nv = pts.shape[:2]
    outer = pts.reshape(-1, 3)
    inner = outer - thick_dir.reshape(-1, 3) * thickness
    off = len(outer)
    v = np.vstack([outer, inner])
    faces = []
    for i in range(nu - 1):
        for j in range(nv - 1):
            a = i * nv + j
            b = a + 1
            c = (i + 1) * nv + j + 1
            d = (i + 1) * nv + j
            faces += [[a, b, c], [a, c, d]]
            faces += [[off + a, off + c, off + b], [off + a, off + d, off + c]]
    # 四周封边
    border = []
    for i in range(nu - 1):
        border.append((i * nv, (i + 1) * nv))
    for j in range(nv - 1):
        border.append(((nu - 1) * nv + j, (nu - 1) * nv + j + 1))
    for i in range(nu - 1, 0, -1):
        border.append((i * nv + nv - 1, (i - 1) * nv + nv - 1))
    for j in range(nv - 1, 0, -1):
        border.append((j, j - 1))
    for a, b in border:
        faces += [[a, b, off + b], [a, off + b, off + a]]
    m = trimesh.Trimesh(v, np.asarray(faces, dtype=np.int64), process=True)
    trimesh.repair.fix_normals(m)
    return m


def _torus(center, R, r, squash=0.55, seg=40, ring=12) -> trimesh.Trimesh:
    cx, cy, cz = center
    verts, faces = [], []
    for i in range(seg):
        u = 2 * math.pi * i / seg
        for j in range(ring):
            v = 2 * math.pi * j / ring
            rr = R + r * math.cos(v)
            verts.append((cx + rr * math.cos(u), cy + rr * math.sin(u),
                          cz + squash * r * math.sin(v)))
    for i in range(seg):
        for j in range(ring):
            a = i * ring + j
            b = i * ring + (j + 1) % ring
            c = ((i + 1) % seg) * ring + (j + 1) % ring
            d = ((i + 1) % seg) * ring + j
            faces += [[a, b, c], [a, c, d]]
    m = trimesh.Trimesh(verts, np.asarray(faces, dtype=np.int64), process=True)
    trimesh.repair.fix_normals(m)
    return m


def _outline_prism(points_xz: np.ndarray, y0: float, y1: float) -> trimesh.Trimesh:
    """XZ 平面轮廓 → 沿 Y 挤出的柱体（鞋底）。"""
    from scipy.spatial import ConvexHull
    pts = np.asarray(points_xz)
    c = pts.mean(axis=0)
    pts = c + (pts - c) * 1.08
    hull = ConvexHull(pts)
    poly = pts[hull.vertices]
    n = len(poly)
    v = np.vstack([np.c_[poly, np.full(n, y0)], np.c_[poly, np.full(n, y1)]])
    faces = []
    for i in range(n):
        j = (i + 1) % n
        faces += [[i, j, n + j], [i, n + j, n + i]]
    # 上下盖用扇形三角化
    for i in range(1, n - 1):
        faces += [[0, i + 1, i]]
        faces += [[n, n + i, n + i + 1]]
    m = trimesh.Trimesh(v, np.asarray(faces, dtype=np.int64), process=True)
    trimesh.repair.fix_normals(m)
    return m


def _front_patch(body: trimesh.Trimesh, x0, x1, y0, y1, offset=0.014,
                 nu=8, nv=8) -> trimesh.Trimesh | None:
    from scipy.spatial import cKDTree
    vs = body.vertices
    sel = (body.vertex_normals[:, 2] > 0.25) & (vs[:, 2] > -0.05)
    front = vs[sel][:, [0, 1, 2]]
    if len(front) < 30:
        return None
    tree = cKDTree(front[:, :2])
    xs = np.linspace(x0, x1, nu)
    ys = np.linspace(y0, y1, nv)
    pts = np.zeros((nu, nv, 3))
    for i, x in enumerate(xs):
        for j, y in enumerate(ys):
            _, k = tree.query([x, y])
            p = front[k]
            pts[i, j] = (x, y, p[2] + offset)
    return _grid_patch(pts, np.tile([0, 0, 1.0], (nu, nv, 1)), 0.004)


def _profile_at(levels, y):
    for i in range(len(levels) - 1):
        a, b = levels[i], levels[i + 1]
        if b["y"] <= y <= a["y"]:
            t = (a["y"] - y) / max(1e-6, a["y"] - b["y"])
            return {k: a[k] + (b[k] - a[k]) * t for k in ("cx", "cz", "rx", "rz")}
    return levels[0] if y > levels[0]["y"] else levels[-1]


def _ellipse_patch(levels, x0, x1, y0, y1, offset=0.005, nu=8, nv=8):
    """贴着椭圆衣身的前胸贴片（口袋/门襟）。"""
    xs = np.linspace(x0, x1, nu)
    ys = np.linspace(y0, y1, nv)
    pts = np.zeros((nu, nv, 3))
    for i, x in enumerate(xs):
        for j, y in enumerate(ys):
            pr = _profile_at(levels, y)
            k = max(0.0, 1.0 - ((x - pr["cx"]) / max(pr["rx"], 1e-4)) ** 2)
            z = pr["cz"] + pr["rz"] * math.sqrt(k) + offset
            pts[i, j] = (x, y, z)
    return _grid_patch(pts, np.tile([0, 0, 1.0], (nu, nv, 1)), 0.004)


def _hair_cap() -> trimesh.Trimesh:
    """顺着头型的短发壳：球面外扩，前脸挖洞，头顶留刘海。"""
    sph = trimesh.creation.uv_sphere(radius=1.0, count=[48, 32])
    v = sph.vertices.copy()
    v[:, 0] *= 0.105
    v[:, 1] *= 0.125
    v[:, 2] *= 0.136
    v += np.array([0.0, 1.566, 0.132])
    faces = sph.faces
    cen = v[faces].mean(axis=1)
    face_hole = ((cen[:, 1] > 1.498) & (cen[:, 1] < 1.708)
                 & (cen[:, 2] > 0.190) & (np.abs(cen[:, 0]) < 0.064))
    low = cen[:, 1] < 1.462
    keep = ~(face_hole | low)
    return trimesh.Trimesh(v, faces[keep], process=True)


def _shoe_hull(body: trimesh.Trimesh, side: str) -> trimesh.Trimesh:
    pts = body.vertices[(body.vertices[:, 1] < 0.095)]
    pts = pts[(pts[:, 0] < 0.0) if side == "l" else (pts[:, 0] >= 0.0)]
    hull = trimesh.convex.convex_hull(pts)
    v = hull.vertices.copy()
    c = v.mean(axis=0)
    v[:, 0] = c[0] + (v[:, 0] - c[0]) * 1.13
    v[:, 2] = c[2] + (v[:, 2] - c[2]) * 1.10
    v[:, 1] = np.clip(v[:, 1], 0.0, 0.105)
    hull.vertices = v
    return hull


def _slice_radii(body, y, seg=72, cx=0.0, cz=0.030, max_abs_x=0.19, offset=0.018):
    """按人体横截面提取一圈径向轮廓，并做环向平滑，得到贴身的衣身环。"""
    v = body.vertices
    sel = (np.abs(v[:, 1] - y) < 0.012) & (np.abs(v[:, 0] - cx) < max_abs_x)
    p = v[sel]
    if len(p) < 20:
        return None
    dx = p[:, 0] - cx
    dz = p[:, 2] - cz
    r = np.hypot(dx, dz)
    a = (np.arctan2(dz, dx) + 2 * math.pi) % (2 * math.pi)
    bins = np.floor(a / (2 * math.pi) * seg).astype(int) % seg
    prof = np.zeros(seg)
    for i in range(seg):
        rr = r[bins == i]
        if len(rr):
            prof[i] = np.percentile(rr, 88)
    # 空 bin 用邻近值线性填，再做两轮环向平滑
    if (prof == 0).any():
        good = np.where(prof > 0)[0]
        if len(good) == 0:
            return None
        prof = np.interp(np.arange(seg), good, prof[good], period=seg)
    for _ in range(4):
        prof = (np.roll(prof, 1) + 2 * prof + np.roll(prof, -1)) / 4.0
    return prof + offset


def _body_profile(body, ys, seg=72, max_abs_x=0.19):
    levels = []
    for y in ys:
        radii = _slice_radii(body, y, seg=seg, max_abs_x=max_abs_x)
        if radii is not None:
            levels.append({"cx": 0.0, "cz": 0.030, "y": y, "rx": 0.0, "rz": 0.0,
                           "radii": radii})
    return levels


def _limb_hull(body, y0, y1, side, x_limit=0.160, pad=1.10):
    pts = body.vertices[(body.vertices[:, 1] >= y0) & (body.vertices[:, 1] <= y1)]
    pts = pts[(pts[:, 0] < -x_limit) if side == "l" else (pts[:, 0] > x_limit)]
    hull = trimesh.convex.convex_hull(pts)
    v = hull.vertices.copy()
    c = v.mean(axis=0)
    v[:, 0] = c[0] + (v[:, 0] - c[0]) * pad
    v[:, 2] = c[2] + (v[:, 2] - c[2]) * pad
    hull.vertices = v
    return hull


def build_layers(body_path: str, out_path: str) -> dict:
    body = trimesh.load(body_path, force="mesh")
    if not hasattr(body, "faces") or len(body.faces) < 5000:
        raise RuntimeError("人体网格为空或面数不足")
    body.vertex_normals  # 触发计算
    c = body.triangles_center
    layers: dict[str, trimesh.Trimesh] = {}

    layers["body_skin"] = body.copy()
    _decorate(layers["body_skin"], "body_skin", SKIN, 0.65)

    # 白衬衫：衣身按人体横截面包一圈（不再用椭圆硬套），短袖单独沿手臂包
    shirt_levels = [
        {"cx": 0.0, "cz": 0.105, "y": 1.458, "rx": 0.104, "rz": 0.086},
        {"cx": 0.0, "cz": 0.092, "y": 1.450, "rx": 0.122, "rz": 0.098},
        {"cx": 0.0, "cz": 0.075, "y": 1.442, "rx": 0.150, "rz": 0.108},
        {"cx": 0.0, "cz": 0.060, "y": 1.432, "rx": 0.165, "rz": 0.114},
        {"cx": 0.0, "cz": 0.052, "y": 1.420, "rx": 0.168, "rz": 0.118},
        {"cx": 0.0, "cz": 0.040, "y": 1.400, "rx": 0.172, "rz": 0.120},
        {"cx": 0.0, "cz": 0.038, "y": 1.360, "rx": 0.166, "rz": 0.124},
        {"cx": 0.0, "cz": 0.034, "y": 1.300, "rx": 0.163, "rz": 0.134},
        {"cx": 0.0, "cz": 0.038, "y": 1.260, "rx": 0.164, "rz": 0.146},
        {"cx": 0.0, "cz": 0.032, "y": 1.220, "rx": 0.164, "rz": 0.132},
        {"cx": 0.0, "cz": 0.028, "y": 1.180, "rx": 0.164, "rz": 0.130},
        {"cx": 0.0, "cz": 0.026, "y": 1.140, "rx": 0.164, "rz": 0.124},
        {"cx": 0.0, "cz": 0.024, "y": 1.100, "rx": 0.164, "rz": 0.118},
        {"cx": 0.0, "cz": 0.024, "y": 1.050, "rx": 0.164, "rz": 0.118},
        {"cx": 0.0, "cz": 0.022, "y": 1.000, "rx": 0.164, "rz": 0.118},
        {"cx": 0.0, "cz": 0.022, "y": 0.962, "rx": 0.165, "rz": 0.121},
    ]
    torso = _tube(shirt_levels, seg=72, thickness=0.008)
    collar = _tube([
        {"cx": 0.0, "cz": 0.106, "y": 1.466, "rx": 0.108, "rz": 0.089},
        {"cx": 0.0, "cz": 0.101, "y": 1.432, "rx": 0.113, "rz": 0.094},
    ], seg=60, thickness=0.010)
    sleeves = []
    for side, cx in (("l", -0.192), ("r", 0.192)):
        sleeves.append(_tube([
            {"cx": -0.163 if side == "l" else 0.163, "cz": 0.024, "y": 1.428,
             "rx": 0.060, "rz": 0.060},
            {"cx": -0.185 if side == "l" else 0.185, "cz": 0.020, "y": 1.395,
             "rx": 0.078, "rz": 0.078},
            {"cx": cx, "cz": 0.020, "y": 1.340, "rx": 0.078, "rz": 0.078},
            {"cx": cx, "cz": 0.022, "y": 1.230, "rx": 0.072, "rz": 0.072},
        ], seg=44, thickness=0.008))
    shirt = trimesh.util.concatenate([torso, collar] + sleeves)
    layers["shirt"] = _decorate(shirt, "shirt", SHIRT, 0.78)

    # 衬衫口袋（左胸）
    pocket = _ellipse_patch(shirt_levels, -0.123, -0.040, 1.268, 1.348, offset=0.007)
    layers["shirt_pocket"] = _decorate(pocket, "shirt_pocket", (0.88, 0.88, 0.87, 1), 0.8)

    # 蓝色高腰围裙：腰头 + A 字裙身
    waist = _tube([
        {"cx": -0.002, "cz": 0.016, "y": 1.078, "rx": 0.202, "rz": 0.120},
        {"cx": -0.002, "cz": 0.016, "y": 1.030, "rx": 0.206, "rz": 0.124},
    ], seg=72, thickness=0.008)
    layers["apron_waist"] = _decorate(waist, "apron_waist", DENIM_DARK, 0.75)

    skirt_levels = [
        {"cx": -0.002, "cz": 0.016, "y": 1.050, "rx": 0.210, "rz": 0.128, "amp": 0.003, "waves": 12},
        {"cx": -0.002, "cz": 0.017, "y": 0.980, "rx": 0.214, "rz": 0.134, "amp": 0.005, "waves": 12},
        {"cx": -0.003, "cz": 0.018, "y": 0.900, "rx": 0.222, "rz": 0.144, "amp": 0.007, "waves": 11},
        {"cx": -0.004, "cz": 0.019, "y": 0.810, "rx": 0.234, "rz": 0.156, "amp": 0.009, "waves": 11},
        {"cx": -0.005, "cz": 0.020, "y": 0.720, "rx": 0.247, "rz": 0.169, "amp": 0.011, "waves": 10},
        {"cx": -0.006, "cz": 0.021, "y": 0.620, "rx": 0.259, "rz": 0.181, "amp": 0.013, "waves": 10},
        {"cx": -0.007, "cz": 0.022, "y": 0.520, "rx": 0.269, "rz": 0.191, "amp": 0.014, "waves": 9},
        {"cx": -0.008, "cz": 0.023, "y": 0.468, "rx": 0.273, "rz": 0.195, "amp": 0.015, "waves": 9},
    ]
    skirt = _tube(skirt_levels, seg=80, thickness=0.012)
    layers["apron_skirt"] = _decorate(skirt, "apron_skirt", DENIM, 0.7)

    # 两个前口袋：按裙面参数化贴片
    for side, ang0 in (("L", math.pi / 2 + 0.58), ("R", math.pi / 2 - 0.58)):
        nu, nv = 8, 8
        pts = np.zeros((nu, nv, 3))
        for i in range(nu):
            a = ang0 + (i / (nu - 1) - 0.5) * 0.38
            for j in range(nv):
                y = 0.620 + (j / (nv - 1)) * 0.145
                pr = _profile_at(skirt_levels, y)
                pts[i, j] = (pr["cx"] + (pr["rx"] + 0.008) * math.cos(a), y,
                             pr["cz"] + (pr["rz"] + 0.008) * math.sin(a))
        nrm = np.zeros((nu, nv, 3))
        for i in range(nu):
            for j in range(nv):
                nrm[i, j] = (math.cos(ang0), 0, math.sin(ang0))
        layers[f"apron_pocket_{side}"] = _decorate(
            _grid_patch(pts, nrm, 0.005),
            f"apron_pocket_{side}", DENIM_DARK, 0.75)

    # 腰前系带蝴蝶结：两个布片环 + 结 + 两条飘带
    zfront = 0.158
    for side, ang in (("l", 0.34), ("r", -0.34)):
        loop = trimesh.creation.uv_sphere(radius=1.0, count=[24, 14])
        loop.apply_scale((0.052, 0.030, 0.011))
        loop.apply_transform(trimesh.transformations.rotation_matrix(ang, [0, 0, 1]))
        loop.apply_translation((-0.044 if side == "l" else 0.044, 1.022, zfront))
        layers[f"apron_bow_loop_{side}"] = _decorate(
            loop, f"apron_bow_loop_{side}", DENIM_DARK, 0.75)
    knot = trimesh.creation.uv_sphere(radius=0.021, count=[20, 12])
    knot.apply_translation((0, 1.022, zfront + 0.004))
    layers["apron_bow_knot"] = _decorate(knot, "apron_bow_knot", DENIM_DARK, 0.75)
    for side, ang in (("l", 0.22), ("r", -0.22)):
        tail = trimesh.creation.box(extents=(0.030, 0.150, 0.010))
        tail.apply_translation((0, -0.075, 0))
        tail.apply_transform(trimesh.transformations.rotation_matrix(ang, [0, 0, 1]))
        tail.apply_translation((0.012 if side == "r" else -0.012, 0.960, zfront))
        layers[f"apron_bow_tail_{side}"] = _decorate(
            tail, f"apron_bow_tail_{side}", DENIM_DARK, 0.75)

    # 白球鞋：每只脚做凸包鞋面，凸包本身闭合，不再额外加薄片鞋底
    for side in ("l", "r"):
        shoe = _shoe_hull(body, side)
        layers[f"shoe_{side}"] = _decorate(shoe, f"shoe_{side}", SHOE, 0.8)

    # 深棕短发：顺着头型的球壳，前脸挖洞，头顶留刘海
    layers["hair"] = _decorate(_hair_cap(), "hair", HAIR, 0.85)

    scene = trimesh.Scene()
    for name, m in layers.items():
        scene.add_geometry(m, geom_name=name, node_name=name)
    scene.export(out_path)
    stats = {
        "faces": int(sum(len(m.faces) for m in layers.values())),
        "vertices": int(sum(len(m.vertices) for m in layers.values())),
        "layers": [{"name": k, "faces": int(len(v.faces)), "vertices": int(len(v.vertices))}
                   for k, v in layers.items()],
    }
    return stats
