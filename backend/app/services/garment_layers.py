"""人体素体 + 服装分层：用 SAM3D 人体网格当底模，生成可分解的服装层。

坐标约定与 GLB 一致：X 左右、Y 上、Z 朝前。所有层都是独立 mesh 节点，
导出后在 Three.js / Blender 里可按名字隐藏、单独赋材质。
"""
from __future__ import annotations

import math
import os
from pathlib import Path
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
HAIR = (0.235, 0.170, 0.135, 1.0)

# 服装坐标是按项目 5 角色 4 的 SAM3D 素体调的（Y-up、脚底约 y=0.01、身高 1.662m）。
# 换角色时素体身高/站位会变，直接套绝对坐标会让衣层悬空或穿模；build_layers 会按
# 身高做一次整体缩放，并把锚点平移到实际躯干中心。
REF_H = 1.662
REF_YMIN = 0.0098
REF_CX = -0.0211
REF_CZ = 0.0332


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
    levels = list(levels)          # 可能是生成器：下面既要 len() 又要多轮遍历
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


def _head_metrics(body: trimesh.Trimesh) -> tuple[np.ndarray, np.ndarray]:
    """按素体实测头骨包围盒（下巴以上 14% 身高），返回球心与半径。"""
    v = np.asarray(body.vertices, dtype=float)
    ymax = float(v[:, 1].max())
    h = ymax - float(v[:, 1].min())
    head = v[v[:, 1] > ymax - 0.14 * h]
    lo, hi = head.min(axis=0), head.max(axis=0)
    center = (lo + hi) / 2.0
    radii = np.maximum((hi - lo) / 2.0, 0.02)
    return center, radii


def _snap_hair_boundary(unit: np.ndarray) -> np.ndarray:
    """把开窗/下颌边界顶点夹到窗框曲线上，消除发缘锯齿。

    窗口在单位球上是「方位角 × 高度」的矩形：|a| < 0.95、-0.80 < y < 0.75。
    逐面裁切时边界顶点落在三角形上，会形成一圈梳齿；把边界点投影到矩形边界后，
    外/内两层边界重合于同一条光滑曲线，封边条带就整齐了。
    """
    y = float(unit[1])
    a = math.atan2(abs(float(unit[0])), float(unit[2]))
    y_lo, y_hi, a_hi = -0.80, 0.75, 0.95
    if not (y_lo < y < y_hi and a < a_hi):
        y = min(max(y, y_lo), y_hi)
        a = min(a, a_hi)
    else:
        # 顶点本身在窗内但被保留面带着：推到最近的一条窗边
        cand = [(y_hi - y, "y"), (y - y_lo, "yb"), (a_hi - a, "a")]
        cand.sort()
        if cand[0][1] == "y":
            y = y_hi
        elif cand[0][1] == "yb":
            y = y_lo
        else:
            a = a_hi
    n = math.sqrt(max(1e-6, 1.0 - y * y))
    sx = 1.0 if float(unit[0]) >= 0 else -1.0
    return np.array([sx * n * math.sin(a), y, n * math.cos(a)], dtype=float)


def _hair_cap(center, radii, thickness=0.008) -> trimesh.Trimesh:
    """顺着头型的短发壳：外层椭球 + 内层 + 边界封边，前脸挖洞、下颌以下裁掉。

    中心与半径由素体头部实测得到，换人体源（SAM3D / MakeHuman）都能自动贴合。
    """
    center = np.asarray(center, dtype=float)
    radii = np.asarray(radii, dtype=float) + np.array([0.019, 0.021, 0.017])
    cx, cy, cz = center
    rx, ry, rz = radii
    sph = trimesh.creation.icosphere(subdivisions=5)
    inner_radii = np.maximum(0.015, radii - thickness)
    sv = sph.vertices
    faces = sph.faces
    cen = (sv[faces].mean(axis=1)) * radii + center
    face_hole = ((np.abs(cen[:, 1] - cy) < 0.75 * ry)
                 & (cen[:, 1] > cy - 0.80 * ry)
                 & (np.arctan2(np.abs(cen[:, 0] - cx), cen[:, 2] - cz) < 0.95))
    low = cen[:, 1] < cy - 0.80 * ry
    keep = ~(face_hole | low)
    kept_faces = faces[keep]
    ids = np.unique(kept_faces)
    remap = {int(v): i for i, v in enumerate(ids)}
    f = np.vectorize(remap.get)(kept_faces).astype(np.int64)
    n = len(ids)
    # 先把边界顶点夹到窗框曲线上，再做外/内两层与封边
    unit = sv[ids].copy()
    es = np.sort(np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    uniq, cnt = np.unique(es, axis=0, return_counts=True)
    boundary = uniq[cnt == 1]
    for vi in np.unique(boundary):
        unit[int(vi)] = _snap_hair_boundary(unit[int(vi)])
    outer = unit * radii + center
    inner = unit * inner_radii + center
    v = np.vstack([outer, inner])
    fs = [f, f[:, ::-1] + n]
    for a, b in boundary:
        fs.append([[a, b, b + n], [a, b + n, a + n]])
    fs = np.vstack(fs)
    # 不能 process=True：吸附后相邻边界点会被按容差焊在一起，焊出多重边（非流形）
    m = trimesh.Trimesh(v, np.asarray(fs, dtype=np.int64), process=False)
    trimesh.repair.fix_normals(m)
    return m


def _body_frame(body: trimesh.Trimesh) -> dict:
    """按素体求身高/脚底/躯干锚点，用于把参考坐标的衣层贴到实际素体上。"""
    v = np.asarray(body.vertices, dtype=float)
    if len(v) < 100 or not np.isfinite(v).all():
        raise RuntimeError("人体素体顶点为空或包含非法坐标")
    ymin = float(v[:, 1].min())
    ymax = float(v[:, 1].max())
    h = ymax - ymin
    if h < 0.3:
        raise RuntimeError(f"人体素体高度异常（{h:.3f}m），可能不是 Y-up 网格")
    band = v[(v[:, 1] > ymin + 0.55 * h) & (v[:, 1] < ymin + 0.85 * h)
             & (np.abs(v[:, 0]) < 0.09 * h)]
    if len(band) < 30:
        band = v[(v[:, 1] > ymin + 0.55 * h) & (v[:, 1] < ymin + 0.85 * h)]
    cx = float(np.median(band[:, 0]))
    cz = float(np.median(band[:, 2]))
    return {"h": h, "ymin": ymin, "cx": cx, "cz": cz}


def _fit_garments(layers: dict[str, trimesh.Trimesh], frame: dict):
    """衣层按身高等比缩放，再平移到实际躯干的脚底/左右/前后中心。

    只变换衣层，不动 body_skin：短个子角色衣层跟着缩，高个子跟着放，
    不会出现头穿出头发、肩穿出衬衫，或围裙挂在小腿上的情况。
    """
    s = frame["h"] / REF_H
    for name, m in layers.items():
        if name == "body_skin" or name == "hair" or name.startswith("shoe_"):
            # 鞋按实际脚型建、头发按实测头型建，都已在素体坐标，不能再套参考坐标变换
            continue
        m.apply_translation((-REF_CX, -REF_YMIN, -REF_CZ))
        m.apply_scale(s)
        m.apply_translation((frame["cx"], frame["ymin"], frame["cz"]))


def _boundary_count(m: trimesh.Trimesh) -> int:
    if not len(m.faces):
        return 0
    es = np.sort(np.vstack([m.faces[:, [0, 1]], m.faces[:, [1, 2]],
                            m.faces[:, [2, 0]]]), axis=1)
    uniq, cnt = np.unique(es, axis=0, return_counts=True)
    return int(np.count_nonzero(cnt == 1))


def _validate_layers(layers: dict[str, trimesh.Trimesh]):
    """衣层必须是闭合实体；body_skin 直接沿用素体拓扑，允许开口（SAM3D 原始壳就不闭合）。"""
    for name, m in layers.items():
        if name == "body_skin":
            continue
        b = _boundary_count(m)
        if b:
            raise RuntimeError(f"衣层 {name} 未闭合：{b} 条边界边")


def _shoe_hull(body: trimesh.Trimesh, side: str, frame: dict) -> trimesh.Trimesh:
    """按脚部实际顶点做凸包；阈值跟着素体脚底/身高走，不写死 y<0.095。

    鞋是直接按实际脚型建的，已经处在素体坐标里，后续 _fit_garments 不再二次变换。
    """
    ymin, h = frame["ymin"], frame["h"]
    span = 0.078 * (h / REF_H)
    pts = body.vertices[body.vertices[:, 1] < ymin + 0.06 * h]
    if len(pts) < 8:
        raise RuntimeError("脚部顶点不足，无法生成鞋层")
    split = float((pts[:, 0].min() + pts[:, 0].max()) / 2)
    half = pts[(pts[:, 0] < split) if side == "l" else (pts[:, 0] >= split)]
    if len(half) < 4:
        raise RuntimeError(f"鞋层 {side} 脚部顶点不足")
    hull = trimesh.convex.convex_hull(half)
    v = hull.vertices.copy()
    c = v.mean(axis=0)
    v[:, 0] = c[0] + (v[:, 0] - c[0]) * 1.13
    v[:, 2] = c[2] + (v[:, 2] - c[2]) * 1.10
    v[:, 1] = np.clip(v[:, 1], ymin - 0.0098 * (h / REF_H), ymin + span)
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


def _smooth_face(body: trimesh.Trimesh, iterations: int = 3, lamb: float = 0.55):
    """素体脸面是 SAM3D 的碎面片，白模近看不干净；只对脸部做保边拉普拉斯平滑。"""
    v = np.asarray(body.vertices, dtype=float)
    sel = ((v[:, 1] > 1.440) & (v[:, 1] < 1.700)
           & (v[:, 2] > 0.120) & (np.abs(v[:, 0]) < 0.095))
    if sel.sum() < 50:
        return
    nbrs = body.vertex_neighbors
    for _ in range(iterations):
        out = v.copy()
        for i in np.where(sel)[0]:
            ns = [j for j in nbrs[i] if sel[j]]
            if ns:
                out[i] = v[i] * (1.0 - lamb) + v[ns].mean(axis=0) * lamb
        v = out
    body.vertices = v


def _clean_body(body: trimesh.Trimesh, min_faces: int = 5) -> trimesh.Trimesh:
    parts = body.split(only_watertight=False)
    kept = [p for p in parts if len(p.faces) >= min_faces]
    if not kept:
        return body
    if len(kept) == 1:
        body.vertices = kept[0].vertices
        body.faces = kept[0].faces
        return body
    return trimesh.util.concatenate(kept)


def _smooth_hands(body: trimesh.Trimesh, iterations: int = 3, lamb: float = 0.30):
    v = np.asarray(body.vertices, dtype=float).copy()
    sel = ((np.abs(v[:, 0]) > 0.225)
           & (v[:, 1] > 0.740) & (v[:, 1] < 0.950))
    if sel.sum() < 50:
        return
    nbrs = body.vertex_neighbors
    for _ in range(iterations):
        out = v.copy()
        for i in np.where(sel)[0]:
            ns = [j for j in nbrs[i] if sel[j]]
            if ns:
                out[i] = v[i] * (1.0 - lamb) + v[ns].mean(axis=0) * lamb
        v = out
    body.vertices = v


def _pose_arms(body: trimesh.Trimesh, frame: dict):
    """把垂在身侧的前臂/手向外带开，露出围裙轮廓。

    不做整臂旋转（SAM3D 手臂与胯部贴在一起，旋转会把胯/肘拧成鼓包），
    只在小臂高度做一次平滑的 X 向外偏移：肩和上臂不动，越往下、越靠外侧
    偏移越大，手落到围裙外；胯部外沿只轻微移动，仍被裙身盖住。
    阈值按实际身高归一化，短个子/高个子素体同样生效。
    """
    v = np.asarray(body.vertices, dtype=float).copy()
    h, ymin = frame["h"], frame["ymin"]
    absx = np.abs(v[:, 0])
    w = np.clip((absx - 0.096 * h) / (0.021 * h), 0.0, 1.0)
    w *= np.clip((ymin + 0.596 * h - v[:, 1]) / (0.072 * h), 0.0, 1.0)
    v[:, 0] += np.sign(v[:, 0]) * 0.054 * h * w
    body.vertices = v


def _pose_feet(body: trimesh.Trimesh, frame: dict):
    """只在脚踝以下把左右脚向外挪，让正面看得到两个独立的脚/鞋。

    不做整腿旋转（髋部按 x 符号切分会撕开大腿连接面），只平移完全分开的
    脚段，过渡从脚底上方 0.235h 到 0.175h，避免在膝/小腿上产生薄片。
    """
    v = np.asarray(body.vertices, dtype=float).copy()
    h, ymin = frame["h"], frame["ymin"]
    w = np.clip((ymin + 0.235 * h - v[:, 1]) / (0.060 * h), 0.0, 1.0)
    v[:, 0] += np.sign(v[:, 0]) * 0.0132 * h * w
    body.vertices = v


def _pick_body(body_path: str) -> tuple[str, str]:
    """挑素体：同目录 `<stem>_preposed.glb` 更新或同样新才用，否则用原始素体。

    直接“存在即优先”会让素体重建后的旧 _preposed 静默盖住新素体（本轮踩过）。
    `DRAMA_BODY_PREPOSED=0` 可强制忽略精修件。
    """
    p = Path(body_path)
    alt = p.with_name(p.stem + "_preposed.glb")
    if not alt.exists() or os.environ.get("DRAMA_BODY_PREPOSED", "1") == "0":
        return str(p), "raw"
    try:
        if alt.stat().st_mtime + 1.0 < p.stat().st_mtime:
            return str(p), "raw"
    except OSError:
        pass
    return str(alt), "preposed"


def build_layers(body_path: str, out_path: str) -> dict:
    """素体 + 程序化衣层 → 单个 GLB（每层一个节点）。

    body_path 同目录若存在 `<stem>_preposed.glb`（离线精修/摆好姿态的素体），
    且它不比原素体旧，则优先用它；否则回退到原始素体。`DRAMA_BODY_PREPOSED=0`
    可强制走原始素体。
    """
    body_path, body_source = _pick_body(body_path)
    body = trimesh.load(body_path, force="mesh")
    if not hasattr(body, "faces") or len(body.faces) < 5000:
        raise RuntimeError("人体网格为空或面数不足")
    preposed = body_source == "preposed"
    # 素体已在离线脚本里 merge 过；这里再 merge 会把细分后的共享顶点焊接出折痕（法线断裂）
    body = _clean_body(body)
    if not preposed:
        # 只有 SAM3D 原始壳的碎面脸需要补救；精修素体的脸已经是干净拓扑，再平滑会把五官磨平
        _smooth_face(body)
    pre = _body_frame(body)
    if not preposed:
        _pose_arms(body, pre)
        _smooth_hands(body)
        _pose_feet(body, pre)
    frame = _body_frame(body)
    layers: dict[str, trimesh.Trimesh] = {}

    layers["body_skin"] = body.copy()
    _decorate(layers["body_skin"], "body_skin", SKIN, 0.65)

    # 白衬衫：衣身用平滑椭圆截面，短袖单独沿手臂包（数值按 MakeHuman 素体实测躯干截面）
    shirt_levels = [
        {"cx": -0.0211, "cz": -0.004, "y": 1.455, "rx": 0.100, "rz": 0.076},
        {"cx": -0.0211, "cz": -0.002, "y": 1.440, "rx": 0.114, "rz": 0.084},
        {"cx": -0.0211, "cz": 0.002, "y": 1.425, "rx": 0.132, "rz": 0.092},
        {"cx": -0.0211, "cz": 0.006, "y": 1.410, "rx": 0.148, "rz": 0.098},
        {"cx": -0.0211, "cz": 0.008, "y": 1.395, "rx": 0.157, "rz": 0.104},
        {"cx": -0.0211, "cz": 0.010, "y": 1.360, "rx": 0.158, "rz": 0.108},
        {"cx": -0.0211, "cz": 0.012, "y": 1.320, "rx": 0.156, "rz": 0.112},
        {"cx": -0.0211, "cz": 0.016, "y": 1.280, "rx": 0.154, "rz": 0.120},
        {"cx": -0.0211, "cz": 0.022, "y": 1.240, "rx": 0.150, "rz": 0.126},
        {"cx": -0.0211, "cz": 0.028, "y": 1.200, "rx": 0.142, "rz": 0.128},
        {"cx": -0.0211, "cz": 0.030, "y": 1.160, "rx": 0.136, "rz": 0.122},
        {"cx": -0.0211, "cz": 0.034, "y": 1.120, "rx": 0.132, "rz": 0.114},
        {"cx": -0.0211, "cz": 0.032, "y": 1.080, "rx": 0.132, "rz": 0.110},
        {"cx": -0.0211, "cz": 0.026, "y": 1.040, "rx": 0.138, "rz": 0.112},
        {"cx": -0.0211, "cz": 0.016, "y": 0.990, "rx": 0.148, "rz": 0.120},
        {"cx": -0.0211, "cz": 0.012, "y": 0.962, "rx": 0.157, "rz": 0.126},
    ]
    torso = _tube(shirt_levels, seg=72, thickness=0.008)
    collar = _tube([
        {"cx": -0.0211, "cz": -0.004, "y": 1.466, "rx": 0.100, "rz": 0.074},
        {"cx": -0.0211, "cz": 0.000, "y": 1.436, "rx": 0.108, "rz": 0.080},
    ], seg=60, thickness=0.010)
    sleeves = []
    for side in ("l", "r"):
        sgn = -1.0 if side == "l" else 1.0
        sleeve = _tube([
            {"cx": sgn * 0.148, "cz": -0.014, "y": 1.420, "rx": 0.022, "rz": 0.022},
            {"cx": sgn * 0.158, "cz": -0.015, "y": 1.404, "rx": 0.046, "rz": 0.046},
            {"cx": sgn * 0.170, "cz": -0.016, "y": 1.386, "rx": 0.064, "rz": 0.064},
            {"cx": sgn * 0.180, "cz": -0.014, "y": 1.352, "rx": 0.067, "rz": 0.067},
            {"cx": sgn * 0.189, "cz": -0.012, "y": 1.320, "rx": 0.062, "rz": 0.062},
            {"cx": sgn * 0.196, "cz": -0.010, "y": 1.290, "rx": 0.057, "rz": 0.057},
        ], seg=44, thickness=0.008)
        sleeves.append(sleeve)
    shirt = trimesh.util.concatenate([torso, collar] + sleeves)
    layers["shirt"] = _decorate(shirt, "shirt", SHIRT, 0.78)

    # 衬衫口袋（左胸）
    pocket = _ellipse_patch(shirt_levels, -0.144, -0.061, 1.268, 1.348, offset=0.007)
    layers["shirt_pocket"] = _decorate(pocket, "shirt_pocket", (0.88, 0.88, 0.87, 1), 0.8)

    # 蓝色高腰围裙：腰头 + A 字裙身
    waist = _tube([
        {"cx": -0.0211, "cz": 0.030, "y": 1.078, "rx": 0.145, "rz": 0.100},
        {"cx": -0.0211, "cz": 0.030, "y": 1.030, "rx": 0.150, "rz": 0.104},
    ], seg=72, thickness=0.008)
    layers["apron_waist"] = _decorate(waist, "apron_waist", DENIM_DARK, 0.75)

    skirt_levels = [
        {"cx": -0.0211, "cz": 0.030, "y": 1.050, "rx": 0.148, "rz": 0.100, "amp": 0.003, "waves": 12},
        {"cx": -0.0211, "cz": 0.028, "y": 0.980, "rx": 0.178, "rz": 0.112, "amp": 0.005, "waves": 12},
        {"cx": -0.0211, "cz": 0.022, "y": 0.900, "rx": 0.198, "rz": 0.126, "amp": 0.006, "waves": 11},
        {"cx": -0.0211, "cz": 0.014, "y": 0.810, "rx": 0.204, "rz": 0.134, "amp": 0.007, "waves": 11},
        {"cx": -0.0211, "cz": 0.006, "y": 0.720, "rx": 0.212, "rz": 0.142, "amp": 0.008, "waves": 10},
        {"cx": -0.0211, "cz": 0.000, "y": 0.620, "rx": 0.220, "rz": 0.150, "amp": 0.010, "waves": 10},
        {"cx": -0.0211, "cz": -0.004, "y": 0.520, "rx": 0.228, "rz": 0.156, "amp": 0.012, "waves": 9},
        {"cx": -0.0211, "cz": -0.006, "y": 0.468, "rx": 0.234, "rz": 0.160, "amp": 0.013, "waves": 9},
    ]
    skirt = _tube(skirt_levels, seg=80, thickness=0.012)
    layers["apron_skirt"] = _decorate(skirt, "apron_skirt", DENIM, 0.7)

    # 两个前口袋：按裙面参数化贴片，角度收在正前方（±20°），不再偏到胯侧
    for side, ang0 in (("L", math.pi / 2 + 0.46), ("R", math.pi / 2 - 0.46)):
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
    zfront = 0.132
    for side, ang in (("l", 0.34), ("r", -0.34)):
        loop = trimesh.creation.uv_sphere(radius=1.0, count=[24, 14])
        loop.apply_scale((0.052, 0.030, 0.011))
        loop.apply_transform(trimesh.transformations.rotation_matrix(ang, [0, 0, 1]))
        loop.apply_translation((-0.044 - 0.0211 if side == "l" else 0.044 - 0.0211, 1.022, zfront))
        layers[f"apron_bow_loop_{side}"] = _decorate(
            loop, f"apron_bow_loop_{side}", DENIM_DARK, 0.75)
    knot = trimesh.creation.uv_sphere(radius=0.021, count=[20, 12])
    knot.apply_translation((-0.0211, 1.022, zfront + 0.004))
    layers["apron_bow_knot"] = _decorate(knot, "apron_bow_knot", DENIM_DARK, 0.75)
    for side, ang in (("l", 0.22), ("r", -0.22)):
        tail = trimesh.creation.box(extents=(0.030, 0.150, 0.010))
        tail.apply_translation((0, -0.075, 0))
        tail.apply_transform(trimesh.transformations.rotation_matrix(ang, [0, 0, 1]))
        tail.apply_translation((-0.012 - 0.0211 if side == "l" else 0.012 - 0.0211, 0.960, zfront))
        layers[f"apron_bow_tail_{side}"] = _decorate(
            tail, f"apron_bow_tail_{side}", DENIM_DARK, 0.75)

    # 白球鞋：每只脚做凸包鞋面，凸包本身闭合，不再额外加薄片鞋底
    for side in ("l", "r"):
        shoe = _shoe_hull(body, side, frame)
        layers[f"shoe_{side}"] = _decorate(shoe, f"shoe_{side}", SHOE, 0.8)

    # 深棕短发：有厚度的闭合 bob 壳，尺寸按素体头部实测，前脸挖洞，下颌以下裁掉
    layers["hair"] = _decorate(_hair_cap(*_head_metrics(body)), "hair", HAIR, 0.85)

    _fit_garments(layers, frame)
    _validate_layers(layers)

    scene = trimesh.Scene()
    for name, m in layers.items():
        scene.add_geometry(m, geom_name=name, node_name=name)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.stem + ".tmp.glb")
    try:
        scene.export(str(tmp))
        os.replace(tmp, out)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass
    stats = {
        "faces": int(sum(len(m.faces) for m in layers.values())),
        "vertices": int(sum(len(m.vertices) for m in layers.values())),
        "body_source": body_source,
        "layers": [{"name": k, "faces": int(len(v.faces)), "vertices": int(len(v.vertices)),
                    "watertight": bool(v.is_watertight)}
                   for k, v in layers.items()],
    }
    return stats
