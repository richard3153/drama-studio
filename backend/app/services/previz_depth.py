"""previz 白模 → 深度控制序列（H3 Fun-Control 用）。

为什么要有这个模块（#310）：

H3 的 i2v 只看首帧。首帧是"一张画"，模型不知道人站在画面哪个位置、占多大、
谁挡住谁——于是 5 秒里主体会自己漂位、横移、放大缩小。tela 的做法是给
ControlNet-Union 喂一张 **depth 序列**，把"几何"变成硬条件。我们手里正好有
全世界最便宜的深度源：自己的 3D 白模 previz（#123）与线控运镜轨迹（#213）。

所以链路是：
    镜头卡字段 → previz 几何（人/道具/场景体块） + camera_rig 相机轨迹
    → Blender 逐帧渲 View-Z 深度图（纯 emission，不需要灯光）
    → ffmpeg 合成 mp4 → workflow 里 VHS_LoadVideoPath 读它 → FunControlNet

为什么深度直接在 Blender 里出、不拿白模视频再过一遍 DepthAnything：
体块场景是"实心几何"，估深器在纯灰块上会把相邻两个物体的深度糊成一片；
而 Blender 的 View Distance 是逐像素精确值，零推理成本、零抖动。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..config import FFMPEG
from . import blender_previz, camera_rig

# Blender 端：把场景里所有网格换成一个"按相机距离出灰度"的自发光材质，逐帧写 PNG。
# 近 = 白（1.0）、远 = 黑（0.0），与 MiniMax H3 Fun-Control 的 depth 约定一致。
_MOTION = r'''
fps = int(P["fps"])
dur = float(P["duration"])
n = max(2, int(round(dur * fps)))
sc.frame_start = 1
sc.frame_end = n
sc.render.fps = fps


def ease(t):
    e = P["ease"]
    if e == "linear":
        return t
    if e == "ease_in":
        return t * t
    if e == "ease_out":
        return 1.0 - (1.0 - t) ** 2
    if e == "hold_then_move":
        u = max(0.0, (t - 0.45) / 0.55)
        return u * u * (3.0 - 2.0 * u)
    return t * t * (3.0 - 2.0 * t)


def lerp(a, b, t):
    return a + (b - a) * t


# 在 _SCRIPT_CAM_STATIC 已经摆好的**静帧机位**上叠运动，而不是另起一套机位公式。
# 静帧那套里有三件深度镜头同样需要的东西：按人数往后拉、场景夹墙、焦段反算。
# 运动量按"相对倍数"施加：rig 的距离从 d0 变到 d1，相机就从静帧距离乘 k=d_i/d0，
# 于是"没有运镜"（d0==d1）时逐帧位置与静帧完全重合，构图不会因为接了深度而变。
base_x, base_y, base_z = cam.location.x, cam.location.y, cam.location.z
base_lens = camp.lens
d0 = max(0.2, float(P["dist_start"]))
l0 = max(1.0, float(P["lens_start"]))
h0 = float(P["height_start"])
o0 = float(P["offset_start"])
y0 = float(P["yaw_start"])
shake = float(P.get("shake", 0.0))

for i in range(1, n + 1):
    t = ease((i - 1) / float(n - 1))
    kd = max(0.15, lerp(float(P["dist_start"]), float(P["dist_end"]), t) / d0)
    kl = lerp(float(P["lens_start"]), float(P["lens_end"]), t) / l0
    dy = lerp(float(P["height_start"]), float(P["height_end"]), t) - h0
    dx = lerp(float(P["offset_start"]), float(P["offset_end"]), t) - o0
    yaw = math.radians(lerp(float(P["yaw_start"]), float(P["yaw_end"]), t) - y0)
    D = max(0.35, (base_y - ty)) * kd
    x = tx + dx + math.sin(yaw) * D
    y = ty + math.cos(yaw) * D
    z = base_z + dy
    if shake > 0.0:
        amp = 0.035 * shake
        x += amp * math.sin(i * 0.9) * 0.6
        z += amp * math.sin(i * 1.7 + 1.1)
        y += amp * math.cos(i * 1.3) * 0.4
    cam.location = (x, y, z)
    camp.lens = round(base_lens * kl, 2)
    sc.frame_set(i)
    sc.render.filepath = P["out_dir"] + "/f%05d.png" % i
    bpy.ops.render.render(write_still=True)

with open(P["out_dir"] + "/geom.json", "w", encoding="utf-8") as f:
    json.dump({"frames": n, "fps": fps, "duration": dur, "spec": P["spec"],
               "cam_base": [round(v, 3) for v in (base_x, base_y, base_z)],
               "lens_base": round(base_lens, 2)}, f, ensure_ascii=False)
'''

_DEPTH = r'''
# 【关键】深度只能在 Cycles 里出：`Camera Data > View Distance` 是 Cycles 专属输出，
# EEVEE 里它恒为 0 —— 试过 EEVEE，渲出来是整张纯白（MapRange 把 0 映射到白），
# 拿去当深度图等于"告诉模型一切都贴在镜头上"，比不喂更糟。
# 场景只有体块/替身，纯 emission 无光照、max_bounces=0，CPU 4 采样足够，实测每帧 <1s。
sc.render.engine = 'CYCLES'
sc.cycles.device = 'CPU'
sc.cycles.samples = int(P.get("depth_samples", 4))
sc.cycles.use_adaptive_sampling = False
sc.cycles.use_denoising = False
sc.cycles.max_bounces = 0
sc.cycles.diffuse_bounces = 0
sc.cycles.glossy_bounces = 0
sc.cycles.transmission_bounces = 0
sc.cycles.transparent_max_bounces = 0
sc.render.film_transparent = False
sc.view_settings.view_transform = 'Standard'
sc.view_settings.look = 'None'
sc.view_settings.exposure = 0.0
sc.view_settings.gamma = 1.0

wd = sc.world
wd.use_nodes = True
wd.node_tree.nodes["Background"].inputs[0].default_value = (0, 0, 0, 1)
wd.node_tree.nodes["Background"].inputs[1].default_value = 0.0
wd.color = (0.0, 0.0, 0.0)   # World.color 是 3 分量（Workbench 视口色），给 4 个会报 ValueError

mat = bpy.data.materials.new("depth_emit")
mat.use_nodes = True
nt = mat.node_tree
nt.nodes.clear()
camd = nt.nodes.new("ShaderNodeCameraData")
mr = nt.nodes.new("ShaderNodeMapRange")
# 近裁到 0.15m（贴脸），远到 depth_far：超出远端的全黑，等于"背景忽略"。
mr.inputs["From Min"].default_value = float(P.get("depth_near", 0.15))
mr.inputs["From Max"].default_value = float(P.get("depth_far", 14.0))
mr.inputs["To Min"].default_value = 1.0
mr.inputs["To Max"].default_value = 0.0
mr.clamp = True
em = nt.nodes.new("ShaderNodeEmission")
em.inputs["Strength"].default_value = 1.0
om = nt.nodes.new("ShaderNodeOutputMaterial")
nt.links.new(camd.outputs["View Distance"], mr.inputs["Value"])
nt.links.new(mr.outputs["Result"], em.inputs["Color"])
nt.links.new(em.outputs["Emission"], om.inputs["Surface"])

for o in list(bpy.data.objects):
    if o.type != 'MESH':
        continue
    try:
        o.data.materials.clear()
        o.data.materials.append(mat)
    except Exception:
        pass
    # GLB 替身常带多个材质槽（皮肤/头发/衣服），槽位残留会盖掉我们的深度材质
    for slot in getattr(o, "material_slots", []):
        try:
            slot.material = mat
        except Exception:
            pass

sc.render.image_settings.file_format = 'PNG'
sc.render.image_settings.color_mode = 'BW'
sc.render.image_settings.color_depth = '8'
sc.render.image_settings.compression = 15
'''


def _key(shot, params: dict, w: int, h: int, length: int) -> str:
    """缓存键：只取会改变几何的字段。同一镜改了站位/机位就该重渲，改台词不该。"""
    blob = {
        "people": params.get("people"), "props": params.get("props"),
        "scene": params.get("scene_kind"), "aim_z": params.get("aim_z"),
        "aim_xy": params.get("aim_xy"), "dist": params.get("dist"),
        "lens": params.get("lens"), "pitch": params.get("pitch"),
        "cam_dz": params.get("cam_dz"), "w": w, "h": h, "n": length,
        "rig": params.get("spec"),
        "blocking": getattr(shot, "blocking", ""),
        "size": getattr(shot, "shot_size", ""),
        "angle": getattr(shot, "camera_angle", ""),
    }
    return hashlib.sha1(
        json.dumps(blob, ensure_ascii=False, sort_keys=True, default=str)
        .encode("utf-8")).hexdigest()[:10]


def render_depth_clip(shot, out_mp4: str | Path, w: int, h: int, length: int,
                      fps: int = 24, rig: dict | None = None,
                      timeout: int = 900, with_people: bool = True) -> Path:
    """渲一条 length 帧的深度控制片。w/h 是**成片**画幅，深度图按一半分辨率渲。

    rig：camera_rig 的归一化 spec；None 时按镜头卡字段推一个固定机位。
    """
    exe = blender_previz.blender_exe()
    if not exe:
        raise RuntimeError("没有找到 Blender：请在 设置 → blender_exe 填可执行文件路径")
    out = Path(out_mp4)
    out.parent.mkdir(parents=True, exist_ok=True)
    # 深度图不需要成片分辨率：FunControl 拿到后还会 resize 到 latent 尺寸，
    # 深度是低频信号，砍一半只省渲染时间、不损信息。
    dw = max(160, int(w // 2) // 2 * 2)
    dh = max(160, int(h // 2) // 2 * 2)
    duration = round(length / float(fps), 3)

    params = blender_previz.build_params(shot, str(out.with_suffix(".png")), dw, dh,
                                         glb="", bodies=None)
    # 【#310】`with_people=False` = 只锁"场景壳体"（房间/道具/机位），不锁演员。
    # 分镜里没写 blocking 时，白模上那个人是**默认路人**，把他当硬几何喂进去
    # 等于告诉模型"这一镜只有一个人站着别动"——双人对打镜的对手会被压掉。
    if not with_people:
        # 人拿掉，但**机位必须还对着原来的站位中心**：aim_xy 一空，tx/ty 会退回
        # 房间原点，相机直接掉头对着空地，锁出来的深度片和成片构图完全不搭。
        _orig = params.get("people") or []
        if _orig:
            params["aim_xy"] = [sum(p["x"] for p in _orig) / len(_orig),
                                sum(p["y"] for p in _orig) / len(_orig)]
        params["people"] = []
        # 只锁壳体时也不能带"房间模板凭空塞的那张桌子"（分镜没写道具就别把桌子锁进去）
        params["no_table"] = True
    params.pop("glb", None)
    params.pop("out", None)
    if rig:
        spec = dict(rig)
    else:
        # 没有线控运镜就"贴着 previz 静帧走"：距离/焦段取景别算出来的那套，
        # 只做极缓的呼吸式轻推（4% 距离、3mm 焦段），避免整条片子像一张静止图。
        d = float(params["dist"])
        ln = float(params["lens"])
        spec = {"preset": "static_breath", "duration": duration,
                "dist_start": d, "dist_end": round(d * 0.96, 3),
                "height_start": 1.15, "height_end": 1.15,
                "offset_start": 0.0, "offset_end": 0.0,
                "yaw_start": 0.0, "yaw_end": 0.0,
                "lens_start": ln, "lens_end": round(ln + 3.0, 2),
                "ease": "ease_in_out", "shake": 0.0, "lock": "face"}
    spec["duration"] = duration           # 轨迹必须正好铺满 length 帧
    params["spec"] = spec
    params["fps"] = int(fps)
    params.update({k: spec[k] for k in (
        "duration", "dist_start", "dist_end", "height_start", "height_end",
        "offset_start", "offset_end", "yaw_start", "yaw_end",
        "lens_start", "lens_end", "ease", "shake", "lock")})
    params["depth_far"] = max(6.0, float(params.get("dist") or 4.0) * 2.2)
    params["depth_near"] = 0.1

    script = (blender_previz._SCRIPT_HEAD + blender_previz._SCRIPT_SCENE
              + blender_previz._SCRIPT_PEOPLE + blender_previz._SCRIPT_PROPS
              + blender_previz._SCRIPT_CAM_STATIC + _DEPTH + _MOTION)

    tmp = Path(tempfile.mkdtemp(prefix="prevdepth_"))
    p = dict(params, out_dir=str(tmp).replace("\\", "/"), depth_samples=4)
    pj = tmp / "p.json"
    pj.write_text(json.dumps(p, ensure_ascii=False), encoding="utf-8")
    sp = tmp / "depth.py"
    sp.write_text(script, encoding="utf-8")
    try:
        r = subprocess.run([exe, "-b", "--factory-startup", "-noaudio",
                            "-P", str(sp), "--", str(pj)],
                           capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"Blender 深度渲染超时（>{timeout}s）")

    def _bad(why: str):
        tail = ((r.stderr or "") + (r.stdout or ""))[-400:].replace("\n", " ")
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError(f"Blender 没渲出可用的深度序列（{why}）：{tail[:300]}")

    frames = sorted(tmp.glob("f*.png"))
    if len(frames) < length:
        _bad(f"只出 {len(frames)}/{length} 帧")
    # 整张纯白/纯黑说明深度没接上（Camera Data 在不支持的引擎里恒为 0），
    # 这种废片喂进去等于"告诉模型一切都贴在镜头上"，比不喂更糟 —— 宁可报错。
    try:
        from PIL import Image
        with Image.open(frames[length // 2]) as im:
            lo, hi = im.convert("L").getextrema()
        if (hi - lo) < 16:
            _bad(f"画面没有远近层次（{lo}-{hi}），深度通道没生效")
    except RuntimeError:
        raise
    except Exception:
        pass

    try:
        # 帧名从 f00001 起（Blender 帧号 1 开始），ffmpeg 默认从 0 起扫会直接找不到文件
        cmd = [str(FFMPEG), "-y", "-framerate", str(int(fps)),
               "-start_number", "1",
               "-i", str(tmp / "f%05d.png"),
               "-frames:v", str(int(length)),
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
               "-pix_fmt", "yuv420p", str(out)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                           encoding="utf-8", errors="replace")
        if not out.is_file() or out.stat().st_size < 4096:
            raise RuntimeError("ffmpeg 合成深度片失败：" +
                               ((r.stderr or "")[-400:].replace("\n", " ")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def control_clip(shot, out_dir: str | Path, w: int, h: int, length: int,
                 fps: int = 24, rig: dict | None = None,
                 force: bool = False, with_people: bool | None = None) -> Path:
    """带缓存的入口：几何没变就直接复用上次那条深度片。

    文件名带几何指纹，改了站位/机位/画幅会自动换一条新文件，
    不用猜"这条是不是旧的"。
    """
    out_dir = Path(out_dir)
    if with_people is None:
        # 导演/分镜写了 blocking（站位是编排过的）才连人一起锁；没写就只锁场景。
        with_people = bool((getattr(shot, "blocking", "") or "").strip())
    spec = rig or camera_rig.normalize({}, round(length / float(fps), 3))
    probe = blender_previz.build_params(shot, "x.png", w, h, glb="")
    if not with_people:
        probe["people"] = []
    probe["spec"] = spec
    key = _key(shot, probe, w, h, length)
    tag = "" if with_people else "_scene"
    out = out_dir / f"p{shot.project_id}_s{shot.idx}_depth_{w}x{h}_{length}_{key}{tag}.mp4"
    if out.is_file() and out.stat().st_size > 4096 and not force:
        return out
    return render_depth_clip(shot, out, w, h, length, fps=fps, rig=spec,
                             with_people=with_people)