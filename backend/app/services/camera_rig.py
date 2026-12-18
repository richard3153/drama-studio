# -*- coding: utf-8 -*-
"""线控运镜（wire-controlled camera rig）—— 把"运镜"从形容词变成可执行的机位轨迹。

为什么需要它
------------
`camera_move=推` 只有四个字，落到提示词里是 "dolly in"，扩散模型只能猜"推多快、推到哪、
机位多高、要不要横移"。同一条提示词十次能推出十个不同走法，而且没法验收。

线控运镜给的是**一台真的机位**：起点/终点各一组物理量（离主体的距离、机位高度、
横向偏移、水平环绕角、焦距），加时长、缓动曲线、手持抖动。同一份 spec 有三个出口：

  1. Blender 渲一条 previz 预览片（真几何 + 真相机，几秒一镜，先看构图再花钱出视频）；
  2. 组装成英文运镜段写进 video_prompt（精确到米/度/秒，替掉 "dolly in" 这种含糊词）；
  3. 回写 shots 的运镜字段（camera_move / framing_start / framing_end），
     让尾帧决策、前端徽标、下游模板都还能按老口径工作。

坐标约定沿用 blender_previz：+Y 场景纵深（车厢往车尾），+X 画面右，Z 向上，
相机站在主体 +Y 侧朝 -Y 看；`yaw` 是绕主体转的水平角（0=正前方，正值往画面右侧偏）。

调用方式
--------
    rig = normalize(spec, duration=shot.duration)
    prompt_en(rig, framing_start=..., framing_end=...)   # 提示词段
    render_preview(shot, rig, out.mp4, w, h)             # Blender 预览片
"""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path

from . import blender_previz

# ---------- 预设 ----------
# 每个预设就是一份完整的 spec 默认值；用户改完滑块后 `preset` 变成 "custom"。
# 数值都按"公交/房间这类室内空间"标定：车厢宽 2.55 米，机位横向超过 ±1.6 米就穿墙，
# 所以横移预设只给 ±1.2，靠透视而不是靠走位制造位移感。
PRESETS: list[dict] = [
    {"id": "track_in", "zh": "滑轨推进", "hint": "直线逼近主体，情绪收紧",
     "dist_start": 4.6, "dist_end": 2.2, "height_start": 1.15, "height_end": 1.05,
     "lens_start": 35, "lens_end": 50, "ease": "ease_in_out"},
    {"id": "track_out", "zh": "滑轨拉远", "hint": "退开交代环境",
     "dist_start": 2.2, "dist_end": 4.8, "height_start": 1.05, "height_end": 1.20,
     "lens_start": 50, "lens_end": 35, "ease": "ease_in_out"},
    {"id": "lateral_left", "zh": "横移向左", "hint": "轨道平移，保持距离",
     "dist_start": 3.4, "dist_end": 3.4, "offset_start": 1.2, "offset_end": -1.2,
     "lens_start": 50, "lens_end": 50, "ease": "linear"},
    {"id": "lateral_right", "zh": "横移向右", "hint": "轨道平移，露出另一侧",
     "dist_start": 3.4, "dist_end": 3.4, "offset_start": -1.2, "offset_end": 1.2,
     "lens_start": 50, "lens_end": 50, "ease": "linear"},
    {"id": "crane_up", "zh": "摇臂上升", "hint": "从脸抬到空间，压迫感翻转",
     "dist_start": 2.6, "dist_end": 3.6, "height_start": 1.00, "height_end": 2.60,
     "lens_start": 35, "lens_end": 35, "ease": "ease_in_out"},
    {"id": "crane_down", "zh": "摇臂下压", "hint": "从空间压回脸，逼视",
     "dist_start": 3.6, "dist_end": 2.6, "height_start": 2.40, "height_end": 1.00,
     "lens_start": 35, "lens_end": 50, "ease": "ease_in_out"},
    {"id": "orbit_left", "zh": "弧线环绕（左）", "hint": "绕主体划弧，立体感",
     "dist_start": 3.2, "dist_end": 3.2, "yaw_start": 0, "yaw_end": -55,
     "lens_start": 50, "lens_end": 50, "ease": "ease_in_out"},
    {"id": "orbit_right", "zh": "弧线环绕（右）", "hint": "反方向绕弧",
     "dist_start": 3.2, "dist_end": 3.2, "yaw_start": 0, "yaw_end": 55,
     "lens_start": 50, "lens_end": 50, "ease": "ease_in_out"},
    {"id": "push_zoom", "zh": "机位不动·变焦推", "hint": "脚下不动，只推焦段，压缩空间",
     "dist_start": 3.6, "dist_end": 3.6, "lens_start": 35, "lens_end": 85,
     "ease": "ease_in_out"},
    {"id": "hold_push", "zh": "静后推", "hint": "先不动，后段再推，延迟给情绪",
     "dist_start": 4.4, "dist_end": 2.4, "lens_start": 40, "lens_end": 55,
     "ease": "hold_then_move"},
    {"id": "handheld_follow", "zh": "手持跟拍", "hint": "微抖纪实，紧张真实",
     "dist_start": 2.8, "dist_end": 2.6, "offset_start": 0.2, "offset_end": -0.15,
     "lens_start": 35, "lens_end": 35, "ease": "linear", "shake": 0.55},
    {"id": "whip_pan", "zh": "甩镜", "hint": "急速扫过再急停，暴力切换",
     "dist_start": 3.0, "dist_end": 3.0, "yaw_start": -35, "yaw_end": 35,
     "lens_start": 35, "lens_end": 35, "ease": "ease_in"},
]

DEFAULT_SPEC = {
    "preset": "track_in",
    "duration": 0.0,        # 0 = 跟镜头卡 duration 走
    "dist_start": 4.6, "dist_end": 2.2,
    "height_start": 1.15, "height_end": 1.05,
    "offset_start": 0.0, "offset_end": 0.0,
    "yaw_start": 0.0, "yaw_end": 0.0,
    "lens_start": 35.0, "lens_end": 50.0,
    "ease": "ease_in_out",
    "shake": 0.0,
    "lock": "face",
}

# 滑块边界：超出这些值不是"更有冲击力"，而是相机穿墙 / 主体出画
_LIMITS = {
    "dist_start": (1.0, 12.0), "dist_end": (1.0, 12.0),
    "height_start": (0.4, 3.2), "height_end": (0.4, 3.2),
    "offset_start": (-2.0, 2.0), "offset_end": (-2.0, 2.0),
    "yaw_start": (-180.0, 180.0), "yaw_end": (-180.0, 180.0),
    "lens_start": (18.0, 135.0), "lens_end": (18.0, 135.0),
    "shake": (0.0, 1.0), "duration": (0.0, 8.0),
}
EASES = {"linear", "ease_in", "ease_out", "ease_in_out", "hold_then_move"}

_FRAMING_BY_DIST = [     # 距离 → 景别（只用于回写字段与描述，不参与几何）
    (2.2, "特写"), (2.9, "近景"), (4.0, "中景"), (5.6, "全景"), (99.0, "远景"),
]
# 景别的英文（提示词用）。中文原样传进来也认，避免调用方为了一个词去 import 词典。
_FRAMING_EN = {
    "远景": "wide shot", "全景": "full shot", "中景": "medium shot",
    "中近景": "medium close-up", "近景": "close shot",
    "特写": "close-up", "大特写": "extreme close-up",
}


def _framing_en(name: str) -> str:
    n = (name or "").strip()
    return _FRAMING_EN.get(n, n)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _num(spec: dict, key: str, default: float) -> float:
    try:
        v = float(spec.get(key, default))
    except (TypeError, ValueError):
        v = float(default)
    lo, hi = _LIMITS.get(key, (-1e9, 1e9))
    return round(_clamp(v, lo, hi), 3)


def normalize(spec: dict | None, duration: int | float = 4) -> dict:
    """把任意来源的 spec 归一成一份可渲染的规范值（缺项补默认、越界夹回）。"""
    src = dict(DEFAULT_SPEC)
    src.update(spec or {})
    out = {"preset": str(src.get("preset") or "custom")}
    for k in _LIMITS:
        out[k] = _num(src, k, DEFAULT_SPEC.get(k, 0.0))
    if out["duration"] <= 0:      # 0 = 跟随镜头卡时长
        out["duration"] = round(float(duration or 4), 2)
    out["duration"] = _clamp(out["duration"], 1.0, 8.0)
    out["ease"] = str(src.get("ease") or "ease_in_out")
    if out["ease"] not in EASES:
        out["ease"] = "ease_in_out"
    out["lock"] = str(src.get("lock") or "face")
    return out


def preset_spec(preset_id: str, duration: int | float = 4) -> dict:
    """预设 id → 完整 spec（找不到就回落滑轨推进）。"""
    base = dict(DEFAULT_SPEC)
    for p in PRESETS:
        if p["id"] == preset_id:
            base.update({k: v for k, v in p.items() if k not in ("id", "zh", "hint")})
            break
    base["preset"] = preset_id
    return normalize(base, duration)


def _framing(dist: float) -> str:
    for edge, name in _FRAMING_BY_DIST:
        if dist <= edge:
            return name
    return "远景"


def describe_zh(rig: dict) -> str:
    """中文一句话（前端展示 / 镜头说明用）。"""
    d = rig
    parts = []
    if abs(d["dist_end"] - d["dist_start"]) >= 0.2:
        parts.append(f"距离 {d['dist_start']:.1f}→{d['dist_end']:.1f} 米")
    if abs(d["height_end"] - d["height_start"]) >= 0.1:
        parts.append(f"机位 {d['height_start']:.2f}→{d['height_end']:.2f} 米")
    if abs(d["offset_end"] - d["offset_start"]) >= 0.15:
        parts.append(f"横移 {d['offset_start']:+.1f}→{d['offset_end']:+.1f} 米")
    if abs(d["yaw_end"] - d["yaw_start"]) >= 3:
        parts.append(f"绕主体 {d['yaw_start']:+.0f}°→{d['yaw_end']:+.0f}°")
    if abs(d["lens_end"] - d["lens_start"]) >= 5:
        parts.append(f"焦段 {d['lens_start']:.0f}→{d['lens_end']:.0f}mm")
    if d["shake"] > 0.05:
        parts.append(f"手持抖动 {int(d['shake'] * 100)}%")
    ease_zh = {"linear": "匀速", "ease_in": "缓起急停", "ease_out": "急起缓停",
               "ease_in_out": "两端缓", "hold_then_move": "先静后动"}.get(d["ease"], d["ease"])
    body = "，".join(parts) or "机位固定（仅缓动微调）"
    # 只有距离真的变了才谈"景别变化"：纯环绕/纯升降不改景别，
    # 硬写一个"中景"会把镜头卡原本的"特写"顶掉（apply_fields 里同一个坑）。
    if abs(d["dist_end"] - d["dist_start"]) >= 0.2:
        head = (f"{_framing(d['dist_start'])}→{_framing(d['dist_end'])}"
                if _framing(d["dist_start"]) != _framing(d["dist_end"])
                else _framing(d["dist_start"]))
        head += "；"
    else:
        head = ""
    return f"{head}{body}；{d['duration']:.1f} 秒，{ease_zh}"


# 预设 id → 英文轨道名（写进提示词时模型认得的说法）
_MODE_EN = {
    "track_in": "wire-controlled dolly push-in on a straight rail",
    "track_out": "wire-controlled dolly pull-back on a straight rail",
    "lateral_left": "wire-controlled lateral truck to the left",
    "lateral_right": "wire-controlled lateral truck to the right",
    "crane_up": "wire-controlled crane rise",
    "crane_down": "wire-controlled crane descend",
    "orbit_left": "wire-controlled arc move to the left",
    "orbit_right": "wire-controlled arc move to the right",
    "push_zoom": "locked-off camera with a smooth zoom push",
    "hold_push": "camera holds still first, then a slow dolly push-in",
    "handheld_follow": "handheld follow with subtle drift",
    "whip_pan": "fast whip pan with a hard stop",
}

_EASE_EN = {"linear": "constant speed", "ease_in": "accelerating",
            "ease_out": "decelerating", "ease_in_out": "ease in and out",
            "hold_then_move": "static for the first half, then move"}


def prompt_en(rig: dict, framing_start: str = "", framing_end: str = "") -> str:
    """线控运镜 → 英文运镜段（进 video_prompt 的 camera 槽）。

    写法刻意"先路径、再速度、后落点"：扩散模型对镜头句的注意力按位置衰减，
    把最容易出错的落点（终点距离/景别）放在最后反而更容易被读到。
    """
    d = rig
    mode = _MODE_EN.get(d.get("preset", ""), "wire-controlled camera move")
    bits = [f"{mode} over {d['duration']:.1f}s"]
    dist_delta = d["dist_end"] - d["dist_start"]
    if abs(dist_delta) >= 0.2:
        bits.append(f"from {d['dist_start']:.1f} to {d['dist_end']:.1f} meters from the subject")
    if abs(d["height_end"] - d["height_start"]) >= 0.1:
        bits.append(f"camera height {d['height_start']:.2f} to {d['height_end']:.2f} meters")
    if abs(d["offset_end"] - d["offset_start"]) >= 0.15:
        bits.append(f"lateral offset {d['offset_start']:+.1f} to {d['offset_end']:+.1f} meters")
    if abs(d["yaw_end"] - d["yaw_start"]) >= 3:
        bits.append(f"arc {d['yaw_start']:+.0f} to {d['yaw_end']:+.0f} degrees around the subject")
    if abs(d["lens_end"] - d["lens_start"]) >= 5:
        bits.append(f"focal length {d['lens_start']:.0f} to {d['lens_end']:.0f} mm")
    bits.append(_EASE_EN.get(d["ease"], "ease in and out"))
    if d["shake"] > 0.05:
        bits.append("subtle handheld jitter, no rubbery warp")
    if d.get("lock") == "face":
        bits.append("keep the subject's face locked near frame center")
    fs = _framing_en(framing_start)
    fe = _framing_en(framing_end)
    if abs(dist_delta) >= 0.2:
        # 距离变了才有"景别迁移"这回事；调用方没给就按距离推算
        fs = fs or _framing_en(_framing(d["dist_start"]))
        fe = fe or _framing_en(_framing(d["dist_end"]))
    if fs and fe:
        bits.append(f"start framed as {fs}" if fs == fe else f"start framed as {fs}, end framed as {fe}")
    elif fs:
        bits.append(f"framed as {fs}")
    return ", ".join(bits)


def apply_fields(rig: dict) -> dict:
    """线控 spec → shots 字段（让尾帧决策/前端徽标/老模板继续工作）。"""
    d = rig
    dist_delta = d["dist_end"] - d["dist_start"]
    yaw_delta = d["yaw_end"] - d["yaw_start"]
    off_delta = d["offset_end"] - d["offset_start"]
    lens_delta = d["lens_end"] - d["lens_start"]
    move, direction = "固定", ""
    if abs(dist_delta) >= 0.2:
        move, direction = ("推", "in") if dist_delta < 0 else ("拉", "out")
    elif abs(yaw_delta) >= 3:
        move, direction = "环绕", ""
    elif abs(off_delta) >= 0.15:
        move, direction = "移", ("right" if off_delta > 0 else "left")
    elif abs(d["height_end"] - d["height_start"]) >= 0.1:
        move = "升降"
        direction = "up" if d["height_end"] > d["height_start"] else "down"
    elif abs(lens_delta) >= 5:
        move, direction = "推", "in"
    speed = "slow"
    if d["ease"] == "ease_in" or (d.get("preset") == "whip_pan"):
        speed = "fast"
    elif d["duration"] <= 2.0:
        speed = "fast" if d["shake"] > 0.3 else "normal"
    out = {
        "camera_move": move, "camera_dir": direction, "camera_speed": speed,
    }
    # 只有距离真的变了才回写景别：纯环绕/纯横移/纯升降不改构图密度，
    # 把镜头卡原本的"特写"按 3.2 米算成"中景"是纯伤害（擦掉 LLM 拆解时的判断）。
    if abs(dist_delta) >= 0.2:
        out["framing_start"] = _framing(d["dist_start"])
        out["framing_end"] = _framing(d["dist_end"])
    # 只有变焦才写焦段：定焦移动是"位置在变"，写一个 50mm 会覆盖掉镜头卡原本的焦段选择
    if abs(lens_delta) >= 5:
        out["focal_length"] = f"{int(round(d['lens_end']))}mm"
    return out


# ---------- Blender 动画 ----------
# 复用 blender_previz 的前三段（着色/场景/人形），只把"架一台不动相机"换成
# "按 spec 逐帧驱动一台相机"。逐帧算位置而不是交给 Blender 的 F 曲线，
# 是因为缓动曲线要跟提示词里写的"两端缓/先静后动"严格一致，独立实现保证可解释。
#
# 【#310】拆成 `_CAM_PATH`（建相机 + 逐帧算轨迹，渲什么由调用方接）与 `_RENDER_MP4`：
# previz 深度控制序列（previz_depth.py）要的是**同一条相机轨迹**、只是把工作台着色
# 换成深度图。相机数学写两份迟早会漂，所以轨迹只留一份。
_CAM_PATH = r'''
fps = int(P["fps"])
dur = float(P["duration"])
n = max(2, int(round(dur * fps)))
sc.frame_start = 1
sc.frame_end = n
sc.render.fps = fps
# 动画预览不需要 8 采样抗锯齿：Workbench 在这种纯体块场景里 5 采样已经看不出差别，
# 但一镜 100+ 帧，AA 从 8 降到 5 能省掉近四成渲染时间。
sc.display.render_aa = '5'

camp = bpy.data.cameras.new("cam")
camp.sensor_fit = 'VERTICAL'
camp.sensor_height = 24.0
camp.lens = float(P["lens_start"])
cam = bpy.data.objects.new("cam", camp)
sc.collection.objects.link(cam)
con = cam.constraints.new('TRACK_TO')
con.target = tgt
con.track_axis = 'TRACK_NEGATIVE_Z'
con.up_axis = 'UP_Y'
if P.get("lock") == "none":
    con.mute = True
sc.camera = cam

def ease(t):
    e = P["ease"]
    if e == "linear":
        return t
    if e == "ease_in":
        return t * t
    if e == "ease_out":
        return 1.0 - (1.0 - t) ** 2
    if e == "hold_then_move":
        # 前 45% 完全不动，后段用 smoothstep 推完：给"先静住、再压上来"的叙事节奏
        u = max(0.0, (t - 0.45) / 0.55)
        return u * u * (3.0 - 2.0 * u)
    return t * t * (3.0 - 2.0 * t)

def lerp(a, b, t):
    return a + (b - a) * t

shake = float(P.get("shake", 0.0))
# 车厢/隧道的物理边界：相机不许穿出外壳（previz 静帧也做同样限制）
if P["scene_kind"] == "bus":
    y_max = 5.2
elif P["scene_kind"] == "tunnel":
    y_max = 34.0
else:
    y_max = 5.6

path = []
for i in range(1, n + 1):
    t = ease((i - 1) / float(n - 1))
    dist = lerp(P["dist_start"], P["dist_end"], t)
    hgt = lerp(P["height_start"], P["height_end"], t)
    off = lerp(P["offset_start"], P["offset_end"], t)
    yaw = math.radians(lerp(P["yaw_start"], P["yaw_end"], t))
    x = tx + off + math.sin(yaw) * dist
    y = ty + math.cos(yaw) * dist
    if y > y_max:
        y = y_max
    z = hgt
    if shake > 0.0:
        # 两条不同频率的正弦叠加当抖动：比 random 更"像手持"，不会逐帧跳变
        amp = 0.035 * shake
        x += amp * math.sin(i * 0.9) * 0.6
        z += amp * math.sin(i * 1.7 + 1.1)
        y += amp * math.cos(i * 1.3) * 0.4
    cam.location = (x, y, z)
    cam.keyframe_insert(data_path="location", frame=i)
    camp.lens = round(lerp(P["lens_start"], P["lens_end"], t), 2)
    camp.keyframe_insert(data_path="lens", frame=i)
    if i % max(1, n // 12) == 1 or i == n:
        path.append([i, round(x, 2), round(y, 2), round(z, 2), round(camp.lens, 1)])
'''

_RENDER_MP4 = r'''
sc.render.image_settings.file_format = 'FFMPEG'
sc.render.ffmpeg.format = 'MPEG4'
sc.render.ffmpeg.codec = 'H264'
sc.render.ffmpeg.constant_rate_factor = 'MEDIUM'
sc.render.use_file_extension = True
sc.render.filepath = P["out"]
bpy.ops.render.render(animation=True)

with open(P["out"] + ".path.json", "w", encoding="utf-8") as f:
    json.dump({"frames": n, "fps": fps, "duration": dur, "spec": P["spec"],
               "path": path}, f, ensure_ascii=False)
'''

_ANIM = _CAM_PATH + _RENDER_MP4


def render_preview(shot, rig: dict, out_mp4: str | Path, w: int, h: int,
                   fps: int = 24, timeout: int = 900,
                   bodies: dict | None = None) -> Path:
    """线控运镜预览片：同一套 previz 几何 + 逐帧驱动的相机 → mp4。

    bodies：角色名 → 人体/着衣 GLB；与静帧 previz 共用同一套"真人替身"逻辑。
    失败抛 RuntimeError；成功返回 mp4 路径（Blender 会自己补扩展名，这里按 glob 兜底）。
    """
    exe = blender_previz.blender_exe()
    if not exe:
        raise RuntimeError("没有找到 Blender：请在 设置 → blender_exe 填可执行文件路径")
    out = Path(out_mp4)
    out.parent.mkdir(parents=True, exist_ok=True)
    # 先复用静帧那套参数（场景类型/人物站位/机位高度），再覆盖成动画需要的字段
    params = blender_previz.build_params(shot, str(out.with_suffix(".mov")), w, h,
                                         glb="", bodies=bodies)
    params.pop("glb", None)
    params.update({
        "out": str(out.with_suffix("")),      # 不带扩展名，交给 Blender 按容器补 .mp4
        "fps": int(fps),
        "spec": rig,
    })
    params.update({k: rig[k] for k in (
        "duration", "dist_start", "dist_end", "height_start", "height_end",
        "offset_start", "offset_end", "yaw_start", "yaw_end",
        "lens_start", "lens_end", "ease", "shake", "lock")})
    script = (blender_previz._SCRIPT_HEAD + blender_previz._SCRIPT_SCENE
              + blender_previz._SCRIPT_PEOPLE + blender_previz._SCRIPT_PROPS
              + _ANIM)
    with tempfile.TemporaryDirectory(prefix="camrig_") as td:
        pj = Path(td) / "p.json"
        pj.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
        sp = Path(td) / "anim.py"
        sp.write_text(script, encoding="utf-8")
        try:
            r = subprocess.run([exe, "-b", "--factory-startup", "-noaudio",
                                "-P", str(sp), "--", str(pj)],
                               capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Blender 动画渲染超时（>{timeout}s）")
    # Blender 的 FFMPEG 输出会把 filepath 当基名，并在后面追加帧范围
    # （`xxx_00001_` → `xxx_00001_0001-0096.mp4`），所以不能只按 ".mp4" 精确名找。
    base = out.with_suffix("")
    cands = [out] + [p for p in out.parent.glob(base.name + "*.mp4")]
    cands = [p for p in cands if p.is_file() and p.stat().st_size > 0]
    if not cands:
        tail = ((getattr(r, "stderr", "") or "") + (getattr(r, "stdout", "") or ""))[-900:]
        raise RuntimeError("Blender 没有产出视频：" + tail.replace("\n", " ")[-600:])
    got = max(cands, key=lambda p: p.stat().st_size)
    if got.stat().st_size < 2048:
        raise RuntimeError(f"渲染出的视频过小（{got.stat().st_size} B），疑似踩到相机穿墙")
    if got != out:
        got.replace(out)
        got = out
    return got