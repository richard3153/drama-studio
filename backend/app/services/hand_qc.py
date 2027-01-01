"""手部关键点数值判据（#315，借鉴 yakhyo/mediapipe-hand-landmark-onnx）。

为什么要有它
-----------
质检里凡是跟"手"有关的错，过去只能靠 VL 模型形容（"手指有点怪"）或人眼：
六指/手指融合/指骨折断/手掌大得离谱，这些都不改变头身比，⑨⑪ 全过。
这一层不猜语义，只量几何：BlazePalm 找手掌 → hand_landmark 出 21 点 →
用**指骨相对长度**、**指骨交叉**、**掌宽/掌长**三条数值判据给结论。

为什么默认只判"畸形"、不判"该有手却没手"
--------------------------------------
镜头卡写"她握紧剑柄"，但特写把剑柄切在画外是正常的；用"没检出手"判死会
直接把正确帧退回重跑（每次重跑 4–8 分钟）。所以：
  · 检出手 → 逐只手量畸形，畸形才 fail（换种子最有效）；
  · 检不出手 → 只在**本镜明确要求手在画面里**（近景/特写 + 动作词有手）时
    记一条 warn（ok=True 但 why 写明），不扣分、不触发重跑。

【#344】双引擎：BlazePalm 检不出时由 YOLO11n-Pose 兜底
----------------------------------------------------
BlazePalm 找的是**手掌**（比整只手刚性、好检），代价是"手掌正对镜头 / 手被道具挡住
一半 / 远景小手"这三类会**一只都检不出**——#315 上线后的实测盲区。补法不是换模型，
而是加一个**域外检测器做召回**：`ngc23333/handkeypointsyolov11` 的 YOLO11n-Pose
（手部框 + 21 点，训练在 X 光片上）对"像不像手"更宽容。它的 21 点点序没有官方语义，
所以**只借它的框**：框 → 四个正交朝向的 ROI → MediaPipe hand_landmark 回归 → 取
presence 最高的那份，几何判据仍然全部走 MediaPipe 的点序。
palm 检出 ≥1 只手时不开 YOLO（避免域外模型误报把正常帧判死），只记"另一引擎多看到
N 只手"的 warn。

依赖：onnxruntime + opencv + numpy（后端 venv 已有），不占 GPU、不用 torch。
权重：tools/hand_landmark/{palm_detection_full,hand_landmark_full}.onnx
      tools/hand_landmark/hand_yolo11n_pose.onnx（可选，缺了就退回单引擎）
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np

from .vendor.hand_landmark_onnx import HAND_CONNECTIONS, HandLandmark, PalmDetection
from .vendor.yolo_hand_pose import HandPoseYolo

# 权重目录：先看环境变量，再看仓库内外两个约定位置
_MODEL_DIRS = [os.environ.get("HAND_LANDMARK_DIR") or "",
               r"D:\WFMJ\tools\hand_landmark",
               str(Path(__file__).resolve().parents[2] / "data" / "models" / "hand")]
_YOLO_NAME = "hand_yolo11n_pose.onnx"
# 【#344 实测】X 光域训练的检测器搬到 AI 首帧上是**系统性低分**：112 帧里真正有手的帧
# 它只给 0.05–0.40，19 帧里 16 帧低于 0.30。所以阈值不能按常规 0.25 设——检测器只做
# 召回，**把关交给 hand_landmark 的 presence**（框里的东西不是手，landmark 会给低分）。
_YOLO_CONF = 0.08
_YOLO_MAX_BOX = 6          # 低阈值下的框数上限，4 朝向 × 6 = 24 次 landmark 推理（一次 batch）
_YOLO_MIN_W_FRAC = 0.015   # 框宽不到画面 1.5% 的不补检（远景噪点级别）
# 默认关：见 _detect 的注释与 docs/hand_integration.md（域外召回 0）
_YOLO_ON = (os.environ.get("HAND_QC_YOLO") or "").strip().lower() in ("1", "on", "true", "yes")
# 四象限裁片的重叠比例（#344 实测的 0.6 来自 P21：再小会把手切两半，再大裁片退化成全图）
_TILE_PAD = 0.6

# 指骨拓扑：每指从掌指关节(MCP)到指尖，含 3 段（拇指 2 段 + 掌骨）
_FINGERS = {"thumb": (1, 2, 3, 4), "index": (5, 6, 7, 8), "middle": (9, 10, 11, 12),
            "ring": (13, 14, 15, 16), "pinky": (17, 18, 19, 20)}
# 每条指骨一段线，判交叉用（拇指掌骨 0→1 不计，它本来就横穿掌心）
_BONES = [(a, b) for a, b in HAND_CONNECTIONS if (a, b) not in ((0, 1), (0, 17))]

_sessions: dict[str, object] = {}


def _find(name: str) -> str:
    for d in _MODEL_DIRS:
        if d:
            p = Path(d) / name
            if p.exists() and p.stat().st_size > 1024:
                return str(p)
    return ""


def available() -> tuple[bool, str]:
    """权重是否就位，没就位时给一句原因（UI 用来显示"未启用"）。

    判据只依赖 MediaPipe 两个权重；YOLO 那档是**可选加装**（缺了照样工作，只是
    少了一条"palm 检不出"的兜底），所以不计入 available 的结论。
    """
    palm, hand = _find("palm_detection_full.onnx"), _find("hand_landmark_full.onnx")
    if not palm or not hand:
        return False, "手部权重缺失（tools/hand_landmark/ 下缺 palm 或 hand onnx）"
    return True, ""


def engines() -> dict:
    """各档引擎的就位与生效情况，报告/接口用（#344）。"""
    return {"palm": bool(_find("palm_detection_full.onnx") and _find("hand_landmark_full.onnx")),
            "tiled": True,
            "yolo": bool(_find(_YOLO_NAME)),
            "yolo_on": _YOLO_ON,
            "yolo_model": _YOLO_NAME,
            "yolo_effective": False,
            "yolo_note": "训练域为手部 X 光片，P20/P21 实测 31 只真手 0 命中，默认关",
            "yolo_license": "权重内嵌 AGPL-3.0（Ultralytics 导出），仅本机使用、不入库"}


def _load():
    if "palm" in _sessions:
        return _sessions["palm"], _sessions["hand"]
    palm_path, hand_path = _find("palm_detection_full.onnx"), _find("hand_landmark_full.onnx")
    if not palm_path or not hand_path:
        raise FileNotFoundError("手部 ONNX 权重缺失")
    # 只用 CPU：这条判据不该跟 ComfyUI 抢显存，也不该让 ollama 被挤下去
    _sessions["palm"] = PalmDetection(palm_path, providers=["CPUExecutionProvider"])
    _sessions["hand"] = HandLandmark(hand_path, providers=["CPUExecutionProvider"])
    return _sessions["palm"], _sessions["hand"]


def _load_yolo():
    """YOLO 检测器（可选）。加载失败一律当"没有这一档"，不抛给上层。"""
    if "yolo" in _sessions:
        return _sessions["yolo"]
    _sessions["yolo"] = None
    path = _find(_YOLO_NAME)
    if not path:
        return None
    try:
        _sessions["yolo"] = HandPoseYolo(path, providers=["CPUExecutionProvider"])
    except Exception:
        _sessions["yolo"] = None
    return _sessions["yolo"]


# ---------------------------------------------------------------- 几何工具

def tip(i: str) -> int:
    return {"thumb": 4, "index": 8, "middle": 12, "ring": 16, "pinky": 20}[i]


def mcp(i: str) -> int:
    return {"thumb": 2, "index": 5, "middle": 9, "ring": 13, "pinky": 17}[i]


def _seg_cross(p1, p2, p3, p4) -> bool:
    """两线段是否真相交（严格交叉，共端点不算）。"""
    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return 0 if abs(v) < 1e-9 else (1 if v > 0 else -1)
    o1, o2 = orient(p1, p2, p3), orient(p1, p2, p4)
    o3, o4 = orient(p3, p4, p1), orient(p3, p4, p2)
    return o1 != o2 and o3 != o4


def _finger_straight(pts, idx) -> float:
    """手指伸直度 0–1：MCP→PIP→DIP→TIP 三个折角的平均"平直度"。

    用世界坐标（meter，尺度无关）算，避免透视把近处手指量得过长。
    """
    a, b, c, d = (pts[i] for i in idx[-4:]) if len(idx) == 4 else (pts[i] for i in idx)
    angs = []
    for p, q, r in ((a, b, c), (b, c, d)):
        v1 = np.array(q)[:3] - np.array(p)[:3]
        v2 = np.array(r)[:3] - np.array(q)[:3]
        n1, n2 = np.linalg.norm(v1), np.linalg.norm(v2)
        if n1 < 1e-6 or n2 < 1e-6:
            continue
        cos = float(np.dot(v1, v2) / (n1 * n2))
        angs.append(math.degrees(math.acos(max(-1.0, min(1.0, cos)))))
    if not angs:
        return 0.0
    # 夹角 180° = 完全伸直；把它映射成 0–1
    return float(np.mean([1.0 - (180.0 - a) / 180.0 for a in angs]))


def _measure_one(land, world) -> dict:
    """单只手的数值判据。

    **只量"与姿势无关"的几何**：指骨总长/掌长在蜷指、伸指、透视下都基本不变
    （骨头不会因为握拳变短），所以它才是判"六指/融合/折断"的稳定量。
    第一版量的是"指骨总长 / 腕到指尖的直线距离"，结果官方四张**正常手**全被判死：
    握拳时腕到指尖很短、比值自然飙到 1.4（thumbs_up 实测 1.03，被判"过长"）。
    """
    wrist = land[0]
    palm_2d = float(np.linalg.norm(land[9][:2] - wrist[:2]))     # 2D 掌长（画框尺度，仅报数）
    palm = float(np.linalg.norm(world[9][:3] - world[0][:3]))    # 3D 掌长（米，主尺度）
    wid = float(np.linalg.norm(world[17][:3] - world[5][:3]))
    spans, straight = {}, {}
    for name, idx in _FINGERS.items():
        chain = sum(float(np.linalg.norm(world[idx[i + 1]][:3] - world[idx[i]][:3]))
                    for i in range(len(idx) - 1))
        spans[name] = round(chain / palm, 3) if palm > 1e-6 else 0.0
        straight[name] = round(_finger_straight(world, idx), 3)
    # 指骨交叉只作"信息"记录：2D 投影下拇指横穿食指是**正常姿势**（官方 victory/
    # pointing_up 实测 3–5 处），拿它当失败条件必然误杀。
    cross = 0
    for i in range(len(_BONES)):
        for j in range(i + 1, len(_BONES)):
            a, b = _BONES[i]
            c, d = _BONES[j]
            if len({a, b, c, d}) < 4:
                continue
            if _seg_cross(land[a][:2], land[b][:2], land[c][:2], land[d][:2]):
                cross += 1
    ratio = round(wid / palm, 3) if palm > 1e-6 else 0.0
    # 【#338】指缝与指间夹角：指骨比量不出"两根手指在画面上粘成一根"——
    # 融合时 21 点仍然落在原位，spans 照常过关，只有"相邻指尖离得太近"能暴露它。
    # 同理"多长一根"在 21 点模型里表现为：两指长度几乎一样、指向几乎平行。
    gaps, angs = {}, {}
    for a, b in (("index", "middle"), ("middle", "ring"), ("ring", "pinky")):
        ta, tb = land[tip(a)][:2], land[tip(b)][:2]
        gaps[f"{a}-{b}"] = round(float(np.linalg.norm(ta - tb)) / palm_2d, 3) if palm_2d > 1e-6 else 0.0
        va = land[tip(a)][:2] - land[mcp(a)][:2]
        vb = land[tip(b)][:2] - land[mcp(b)][:2]
        na, nb = float(np.linalg.norm(va)), float(np.linalg.norm(vb))
        if na > 1e-6 and nb > 1e-6:
            cos = float(np.dot(va, vb) / (na * nb))
            angs[f"{a}-{b}"] = round(math.degrees(math.acos(max(-1.0, min(1.0, cos)))), 1)
    return {"spans": spans, "straight": straight, "cross": cross,
            "gaps": gaps, "angles": angs,
            "palm_ratio": ratio, "palm_2d": round(palm_2d, 1)}


# 每指"三关节总长 / 掌长"的正常区间。区间来自两组实测：
#   真人照（官方 4 张测试图）thumb 0.97–1.08 · index 0.65–0.87 · middle 0.90–1.04 ·
#   ring 0.74–0.90 · pinky 0.61–0.75；
#   本机 AI 帧（P13/P14/P15 共 324 只手）thumb 0.71–1.02 · index 0.68–0.91 ·
#   middle 0.83–1.10 · ring 0.68–0.94 · pinky 0.50–0.73。
# 取两组并集再放一点余量。AI 帧的指骨比整体比真人短（模型不会画长手指），
# 所以下限必须按 AI 帧走，不然整批帧都会被判死。
_SPAN_RANGE = {"thumb": (0.60, 1.30), "index": (0.52, 1.05), "middle": (0.74, 1.22),
               "ring": (0.60, 1.08), "pinky": (0.42, 0.92)}
# 掌宽/掌长比只报数不判死：AI 帧实测中位数 0.47（真人 0.70），侧握、透视都会压扁，
# 拿它当失败条件会把"双手正抱着文书"这种正常帧判死（P13 s10 实测）。只在 info 里给值。
_PALM_RANGE = (0.15, 1.05)
# 判死要"超出一大截"。方向要区别对待：
#   短于下限 → 几乎都是**被遮挡/透视压缩**或关键点没落准（手指被道具挡住、手背朝镜头、
#              侧握），真畸形极少长这样，给 0.45 倍区宽的余量；
#   长于上限 → 骨头不会凭空变长，长了就是"巨手/多长出一节"。但关键点偶尔会拉飞
#              （P14 s8 跪姿那只手 0.888 置信，中指被量到 1.331，肉眼看没问题），
#              所以放到 0.30 倍区宽，只抓 P14 s12 那种 1.54 的量级。
_GROSS_SHORT = 0.45
_GROSS_LONG = 0.30
# 低于这个置信度的手只报数不判定：置信度低时关键点本身就飘，量出来的比值没有意义。
_JUDGE_MIN_SCORE = 0.75
# 手在首帧里占的宽度不到画面 6% 就不判定（远景小人物）。6% 是 P13/P14 上量出来的分界：
# 通过验收的手都在 8% 以上，被判死的异常见到的都在 10% 以上。
_MIN_W_FRAC = 0.06

# 【#338】换判据：原有三条判"骨节比例/次序"，量不出"手指融合"与"多长一根"。
# 补两条几何判据，阈值全部来自本机 P18 ep5 + P19 ep7 共 14 只**已验收正常手**的实测：
#   · 相邻指尖距/掌长：min 0.143，p50 0.372 → 粘连阈值取 0.10（对最小值留 30% 余量）；
#   · 相邻指长差：p50 0.169，最小 0.004（小指与无名指本来就接近）→ 单看长度差会误杀，
#     必须叠加"指向几乎平行"才判，且只记 warn（样本太少，不够格判死）。
_GAP_MIN = 0.10
_DUP_SPAN = 0.04
_DUP_ANG = 10.0
_DUP_GAP = 0.25

# 【#429f】"可疑"档（suspect）：**只喂 hand_lock，不参与 ok**。
# 为什么要有第二根线：#429d 拍了 5 张肉眼全崩的多人镜，`ok` 全 True、`issues` 只报得出
# 2 张；#429e 因此只能修"报得出来的手"，591 那种三指手永远轮不到。而 21 点几何已经
# 榨干了——全量 113 只手上把 `_GAP_MIN` 收到 0.15 会命中 39 只（34%），把 index/middle
# 收到 1.03 会命中 99 分位以上，两条都会大面积误报，所以**判死线不能动**。
# 于是分两级：`_GAP_MIN` 判死（`ok=False` → frame_qc 退回重出，一次 4–8 分钟，必须保守）；
# 本条判"值得花 25 秒局部重绘"（错了的代价只是 +25s，实测好手重绘后肉眼完全一致）。
# 阈值 0.16 来自 P47 上肉眼逐只标注的 10 只手：肉眼好的 min(gaps) 是 0.163/0.175/0.247/
# 0.268，肉眼崩的是 0.157/0.142/0.110/0.113/0.096/0.064 —— 0.16 正落在分界上，
# 6 只崩手全部命中、4 只好手全部放过。
_SUSPECT_GAP = 0.16
# 手占画面宽度超过这个比例且不是"手掌特写"时提示巨手：hand_qc 不知道景别，
# 所以只记 warn，让 QC 报告里能看见，由景别/构图判据决定要不要判死。
_BIG_W = 0.55


# ---------------------------------------------------------------- 主入口

def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 1e-6 else 0.0


def _palms_from_box(box, score, min_side):
    """检测框 → 4 个正交朝向的 palm 行（#344）。

    `hand_landmark` 的 ROI 由"框中心 + wrist→MCP 单位向量"决定：单位向量朝哪，手就被
    旋到哪（MediaPipe 让 wrist→MCP 竖直朝上）。YOLO 只给框，没给朝向，所以四个方向
    各来一次，谁的手部 presence 高就用谁——一次 batch 四份，CPU 上多花 3×8ms，
    比猜错朝向（landmark 直接回归到别处）便宜得多。
    """
    x1, y1, x2, y2 = box
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    w = max(x2 - x1, y2 - y1, min_side)
    rows = []
    for ux, uy in ((0.0, -1.0), (1.0, 0.0), (0.0, 1.0), (-1.0, 0.0)):
        rows.append([score, cx, cy, w,
                     cx - ux * w / 2.0, cy - uy * w / 2.0,   # wrist 侧
                     cx + ux * w / 2.0, cy + uy * w / 2.0])  # MCP 侧（朝指尖）
    return rows


def _detect_yolo(img, presence: float = 0.5, max_hands: int = 4) -> tuple[list, int]:
    """用 YOLO 的框驱动 MediaPipe landmark，补"BlazePalm 一只都检不出"（#344）。

    Returns: (cand 列表, YOLO 原始检出数)。YOLO 未安装时返回 ([], 0) 且不报错。
    """
    ym = _load_yolo()
    if ym is None:
        return [], 0
    dets = ym.detect(img, conf=_YOLO_CONF)
    if not dets:
        return [], 0
    raw_n = len(dets)
    ih = float(img.shape[1]) or 1.0
    dets = [d for d in dets
            if (d["box"][2] - d["box"][0]) / ih >= _YOLO_MIN_W_FRAC][:_YOLO_MAX_BOX]
    if not dets:
        return [], raw_n
    _, hand_m = _load()
    palms, owner = [], []
    for i, d in enumerate(dets):
        for row in _palms_from_box(d["box"], d["score"], 8.0):
            palms.append(row)
            owner.append(i)
    land, world, scores, handed = hand_m.predict(img, np.array(palms, dtype=np.float32))
    best: dict[int, int] = {}
    for k, oi in enumerate(owner):
        if oi not in best or float(scores[k]) > float(scores[best[oi]]):
            best[oi] = k
    out = []
    for oi, k in best.items():
        if float(scores[k]) < presence:
            continue
        box = [float(land[k][:, 0].min()), float(land[k][:, 1].min()),
               float(land[k][:, 0].max()), float(land[k][:, 1].max())]
        out.append({"score": float(scores[k]), "handed": float(handed[k]),
                    "land": land[k], "world": world[k], "box": box,
                    "src": "yolo", "det": round(float(dets[oi]["score"]), 3)})
    return out, raw_n


def _detect_tiled(img, palm_m, hand_m, det_threshold=0.5, presence=0.5,
                  max_hands=4) -> list:
    """四象限裁片再跑一遍 BlazePalm（#344 实测最有效的一条召回）。

    `PalmDetection.detect` 把整帧 letterbox 进 192×192，宽画幅里"贴边/占画幅一小块"的
    手会被压到 10 像素以下，直接掉到检测分辨率之外（README 的 limitations 也写了这条）。
    把它切成 4 块 60% 重叠的裁片再检，手在裁片里就大了 —— P21 实测：112 帧里
    **10 帧从"一只都没检出"变成检出**，presence 0.77–0.997，指骨比全在正常区间，
    没有一帧触发畸形判据（说明补出来的都是真手，不是背景纹理）。
    同模型、同判据、零新依赖，所以排在 YOLO 之前用。
    """
    h, w = img.shape[:2]
    cw, ch = int(w * _TILE_PAD), int(h * _TILE_PAD)
    cand = []
    for ox, oy in ((0, 0), (w - cw, 0), (0, h - ch), (w - cw, h - ch)):
        sub = img[oy:oy + ch, ox:ox + cw]
        palms = palm_m.detect(sub, threshold=det_threshold)
        if not len(palms):
            continue
        land, world, scores, handed = hand_m.predict(sub, palms[:max_hands])
        for i in range(len(scores)):
            if float(scores[i]) < presence:
                continue
            l = land[i].copy()
            l[:, 0] += ox
            l[:, 1] += oy
            box = [float(l[:, 0].min()), float(l[:, 1].min()),
                   float(l[:, 0].max()), float(l[:, 1].max())]
            cand.append({"score": float(scores[i]), "handed": float(handed[i]),
                         "land": l, "world": world[i], "box": box, "src": "tile"})
    return cand


def _detect(img, det_threshold=0.5, presence=0.5, max_hands=4, use_yolo=False,
            use_tile=True) -> list:
    """检出手 → 过滤低置信 → 去掉"同一只手被检出两次"。

    BlazePalm 在密集手势上会对同一只手出两个锚点，两次解码的骨架一正一歪；
    歪的那次会把指骨比量得离谱（P13 s11 实测 index 0.387 就是这么来的）。
    取置信度高的一份，同一区域其余丢弃。

    召回顺序（每一档只在上一档**一只都没检出**时才跑）：
      ① 全图 BlazePalm（原行为）
      ② 四象限裁片 BlazePalm（#344，实测补回 10/112 帧，同模型零风险）
      ③ YOLO11n-Pose 框 → MediaPipe landmark（#344，**默认关**：训练域是手部 X 光片，
         P20/P21 共 31 只真手 0 命中，112 帧 0 补检，开了只多 180ms，
         见 docs/hand_integration.md。要试就 use_yolo=True 或设 HAND_QC_YOLO=1）
    """
    palm_m, hand_m = _load()
    palms = palm_m.detect(img, threshold=det_threshold)
    cand = []
    if len(palms):
        land, world, scores, handed = hand_m.predict(img, palms[:max_hands])
        for i in range(len(scores)):
            if float(scores[i]) < presence:
                continue
            box = [float(land[i][:, 0].min()), float(land[i][:, 1].min()),
                   float(land[i][:, 0].max()), float(land[i][:, 1].max())]
            cand.append({"score": float(scores[i]), "handed": float(handed[i]),
                         "land": land[i], "world": world[i], "box": box, "src": "palm"})
    if not cand and use_tile:
        cand = _detect_tiled(img, palm_m, hand_m, det_threshold, presence, max_hands)
    if not cand and (use_yolo or _YOLO_ON):
        cand, _raw = _detect_yolo(img, presence=presence, max_hands=max_hands)
    cand.sort(key=lambda c: -c["score"])
    keep = []
    for c in cand:
        if any(_iou(c["box"], k["box"]) > 0.5 for k in keep):
            continue
        keep.append(c)
    return keep


def analyze(path: str | Path, *, det_threshold: float = 0.5,
            presence: float = 0.5, max_hands: int = 4, use_yolo: bool = False,
            use_tile: bool = True) -> dict:
    """检出手并量畸形。永不多抛异常的上层请自行包 try。

    返回：{"ok": bool, "hands": n, "per_hand": [...], "why": str, "ms": float}
    ok=False 表示**检出畸形**（不是"没检出手"）。
    `use_yolo=True` 才走 YOLO 那一档（默认关，理由见 _detect 的注释）。
    """
    import time

    import cv2
    t0 = time.time()
    img = cv2.imread(str(path))
    if img is None:
        return {"ok": True, "hands": 0, "per_hand": [], "why": "读不到图", "ms": 0.0}
    hands = _detect(img, det_threshold, presence, max_hands,
                    use_yolo=use_yolo, use_tile=use_tile)
    if not hands:
        return {"ok": True, "hands": 0, "per_hand": [], "why": "未检出手掌（全图+四象限裁片）",
                "warn": [], "suspect": [], "engines": engines(),
                "ms": round((time.time() - t0) * 1000, 1)}
    per, bad, warn = [], [], []
    ih = float(img.shape[1]) or 1.0
    n_yolo = n_tile = 0
    for h in hands:
        m = _measure_one(h["land"], h["world"])
        m["score"] = round(h["score"], 3)
        m["left_prob"] = round(h["handed"], 3)
        m["box"] = [round(v, 1) for v in h["box"]]
        # 【#344】这只有没有走兜底、走了哪一档，报告里要能看出来
        m["src"] = h.get("src") or "palm"
        if m["src"] == "yolo":
            n_yolo += 1
            m["det"] = h.get("det")
        elif m["src"] == "tile":
            n_tile += 1
        # 手在画面里太小的时候不做判定：关键点精度随手变小迅速恶化，
        # 量出来的指骨比是"关键点噪音"而不是"手畸形"（远处小人物的手一律跳过）。
        m["w_frac"] = round((h["box"][2] - h["box"][0]) / ih, 3)
        trusted = m["score"] >= _JUDGE_MIN_SCORE and m["w_frac"] >= _MIN_W_FRAC
        m["issues"] = []
        # 【#429f】"可疑"独立于 bad/warn：它不改变 ok，只告诉 hand_lock 值不值得重绘。
        m["suspect"] = []
        bucket = bad if trusted else warn
        # ① 指骨比：短侧放宽、长侧收紧（见 _GROSS_SHORT/_GROSS_LONG 注释）
        for f, v in m["spans"].items():
            lo, hi = _SPAN_RANGE[f]
            w = hi - lo
            if v < lo - w * _GROSS_SHORT or v > hi + w * _GROSS_LONG:
                bucket.append(f"{f} 指骨比 {v}（正常 {lo}–{hi}）")
                m["issues"].append(f)
            elif not (lo <= v <= hi):
                warn.append(f"{f} 指骨比 {v} 轻微出界")
        # ② 手指长短次序：中指该最长、小指该最短。次序反了说明骨节错位/多指融合，
        # 这条比单指比值更能抓"六指"（第 6 根手指会顶掉小指的位置）。
        sp = m["spans"]
        if sp.get("pinky", 0) > sp.get("middle", 0) * 1.02:
            bucket.append("小指比中指长（指序错位）")
            m["issues"].append("order-pinky")
        if sp.get("index", 0) > sp.get("middle", 0) * 1.12:
            bucket.append("食指明显长过中指（指序错位）")
            m["issues"].append("order-index")
        # ③ 掌宽/掌长比：只报数当证据，不参与判定（AI 帧系统性偏小，见 _PALM_RANGE 注释）
        if m["palm_ratio"] and not (_PALM_RANGE[0] <= m["palm_ratio"] <= _PALM_RANGE[1]):
            warn.append(f"掌宽/掌长比 {m['palm_ratio']}（参考 {_PALM_RANGE[0]}–{_PALM_RANGE[1]}）")
            m["issues"].append("palm")
        # ④ 【#338】指缝粘连：两指在画面上贴成一根（融合手），21 点仍在原位、
        #    指骨比照常过关，只有"相邻指尖太近"能抓到。
        for k, g in (m.get("gaps") or {}).items():
            if g and g < _GAP_MIN:
                bucket.append(f"指缝粘连 {k}（指尖距/掌长 {g} < {_GAP_MIN}）")
                m["issues"].append(f"gap-{k}")
        # ④b 【#429f】可疑档：指缝窄于 0.16 但还没窄到判死 → 进 suspect，只触发修手。
        # 不 append 到 issues（那是 frame_qc 判 fail 的依据），也不改 ok。
        _gmin = min([g for g in (m.get("gaps") or {}).values() if g] or [1.0])
        if _gmin < _SUSPECT_GAP:
            m["suspect"].append(f"narrow-{_gmin}")
        # ⑤ 【#338】疑似重复指：两指长度几乎一样 + 指向几乎平行 + 指尖又挨得近，
        #    很可能是同一根手指被画了两遍（多指）。只记 warn——正常人手的小指与
        #    无名指长度差可以小到 0.004，单看长度差会误杀。
        for k, ang in (m.get("angles") or {}).items():
            a, b = k.split("-")
            d = abs((m["spans"].get(a) or 0) - (m["spans"].get(b) or 0))
            g = (m.get("gaps") or {}).get(k) or 0
            if d < _DUP_SPAN and ang < _DUP_ANG and g < _DUP_GAP:
                warn.append(f"疑似重复指 {k}（长差 {round(d, 3)} / 夹角 {ang}° / 指尖距 {g}）")
                m["issues"].append(f"dup-{k}")
        # ⑥ 【#338】巨手：判据不知道景别，只在宽度大得离谱时提示，供报告取证
        if m["w_frac"] > _BIG_W:
            warn.append(f"手占画面宽度 {m['w_frac']:.2f}（>{_BIG_W}，疑似巨手/贴脸特写）")
            m["issues"].append("big-hand")
        per.append(m)
    ok = not bad
    why = "手型正常" if ok else "；".join(bad[:3])
    if ok and warn:
        why = "手型正常（" + "；".join(warn[:2]) + "）"
    # 【#429f】可疑手汇总（只给 hand_lock，不进 ok、不进 why —— 免得改坏判死口径）
    suspect = [f"#{i}:{s}" for i, mm in enumerate(per) for s in (mm.get("suspect") or [])]
    if n_tile:
        why += f"［裁片补检 {n_tile} 只］"
    if n_yolo:
        why += f"［YOLO 补检 {n_yolo} 只］"
    return {"ok": ok, "hands": len(per), "per_hand": per, "why": why,
            "warn": warn[:6], "suspect": suspect[:8], "engines": engines(),
            "tile_hands": n_tile, "yolo_hands": n_yolo,
            "ms": round((time.time() - t0) * 1000, 1)}


def draw(path: str | Path, out: str | Path, *, det_threshold: float = 0.5) -> dict:
    """把 21 点骨架画到图上（验收/截图用），返回 analyze 的结果。

    画的是 `_detect` 过滤/去重后的那批手，跟 analyze 的口径严格一致（否则图上有骨架、
    结果里却没有这只手，验收时看不出问题出在哪）。
    """
    import cv2

    img = cv2.imread(str(path))
    res = analyze(path, det_threshold=det_threshold)
    if img is None:
        return res
    hands = _detect(img, det_threshold)
    for i, h in enumerate(hands):
        land = h["land"]
        cls = img.copy()
        for a, b in HAND_CONNECTIONS:
            p1 = tuple(int(v) for v in land[a][:2])
            p2 = tuple(int(v) for v in land[b][:2])
            cv2.line(cls, p1, p2, (0, 220, 255), 2, cv2.LINE_AA)
        for k in range(21):
            p = tuple(int(v) for v in land[k][:2])
            cv2.circle(cls, p, 3, (60, 60, 255), -1, cv2.LINE_AA)
        img = cv2.addWeighted(cls, 0.85, img, 0.15, 0)
        m = res["per_hand"][i] if i < len(res["per_hand"]) else {}
        x, y = int(land[:, 0].min()), max(18, int(land[:, 1].min()) - 8)
        _tag = "YOLO " if (h.get("src") or "palm") == "yolo" else ""
        label = "%s%s p=%.2f x%d" % (_tag, "L" if h["handed"] > 0.5 else "R",
                                     h["score"], m.get("cross", 0))
        cv2.putText(img, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(img, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 120), 1, cv2.LINE_AA)
    cv2.imwrite(str(out), img)
    res["out"] = str(out)
    return res
