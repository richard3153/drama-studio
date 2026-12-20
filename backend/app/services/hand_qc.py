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

依赖：onnxruntime + opencv + numpy（后端 venv 已有），不占 GPU、不用 torch。
权重：tools/hand_landmark/{palm_detection_full,hand_landmark_full}.onnx
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import numpy as np

from .vendor.hand_landmark_onnx import HAND_CONNECTIONS, HandLandmark, PalmDetection

# 权重目录：先看环境变量，再看仓库内外两个约定位置
_MODEL_DIRS = [os.environ.get("HAND_LANDMARK_DIR") or "",
               r"D:\WFMJ\tools\hand_landmark",
               str(Path(__file__).resolve().parents[2] / "data" / "models" / "hand")]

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
    """权重是否就位，没就位时给一句原因（UI 用来显示"未启用"）。"""
    palm, hand = _find("palm_detection_full.onnx"), _find("hand_landmark_full.onnx")
    if not palm or not hand:
        return False, "手部权重缺失（tools/hand_landmark/ 下缺 palm 或 hand onnx）"
    return True, ""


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


def _detect(img, det_threshold=0.5, presence=0.5, max_hands=4):
    """检出手 → 过滤低置信 → 去掉"同一只手被检出两次"。

    BlazePalm 在密集手势上会对同一只手出两个锚点，两次解码的骨架一正一歪；
    歪的那次会把指骨比量得离谱（P13 s11 实测 index 0.387 就是这么来的）。
    取置信度高的一份，同一区域其余丢弃。
    """
    palm_m, hand_m = _load()
    palms = palm_m.detect(img, threshold=det_threshold)
    if len(palms) == 0:
        return []
    land, world, scores, handed = hand_m.predict(img, palms[:max_hands])
    cand = []
    for i in range(len(scores)):
        if float(scores[i]) < presence:
            continue
        box = [float(land[i][:, 0].min()), float(land[i][:, 1].min()),
               float(land[i][:, 0].max()), float(land[i][:, 1].max())]
        cand.append({"score": float(scores[i]), "handed": float(handed[i]),
                     "land": land[i], "world": world[i], "box": box})
    cand.sort(key=lambda c: -c["score"])
    keep = []
    for c in cand:
        if any(_iou(c["box"], k["box"]) > 0.5 for k in keep):
            continue
        keep.append(c)
    return keep


def analyze(path: str | Path, *, det_threshold: float = 0.5,
            presence: float = 0.5, max_hands: int = 4) -> dict:
    """检出手并量畸形。永不多抛异常的上层请自行包 try。

    返回：{"ok": bool, "hands": n, "per_hand": [...], "why": str, "ms": float}
    ok=False 表示**检出畸形**（不是"没检出手"）。
    """
    import time

    import cv2
    t0 = time.time()
    img = cv2.imread(str(path))
    if img is None:
        return {"ok": True, "hands": 0, "per_hand": [], "why": "读不到图", "ms": 0.0}
    hands = _detect(img, det_threshold, presence, max_hands)
    if not hands:
        return {"ok": True, "hands": 0, "per_hand": [], "why": "未检出手掌",
                "warn": [], "ms": round((time.time() - t0) * 1000, 1)}
    per, bad, warn = [], [], []
    ih = float(img.shape[1]) or 1.0
    for h in hands:
        m = _measure_one(h["land"], h["world"])
        m["score"] = round(h["score"], 3)
        m["left_prob"] = round(h["handed"], 3)
        m["box"] = [round(v, 1) for v in h["box"]]
        # 手在画面里太小的时候不做判定：关键点精度随手变小迅速恶化，
        # 量出来的指骨比是"关键点噪音"而不是"手畸形"（远处小人物的手一律跳过）。
        m["w_frac"] = round((h["box"][2] - h["box"][0]) / ih, 3)
        trusted = m["score"] >= _JUDGE_MIN_SCORE and m["w_frac"] >= _MIN_W_FRAC
        m["issues"] = []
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
    return {"ok": ok, "hands": len(per), "per_hand": per, "why": why,
            "warn": warn[:6], "ms": round((time.time() - t0) * 1000, 1)}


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
        label = "%s p=%.2f x%d" % ("L" if h["handed"] > 0.5 else "R", h["score"], m.get("cross", 0))
        cv2.putText(img, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(img, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 120), 1, cv2.LINE_AA)
    cv2.imwrite(str(out), img)
    res["out"] = str(out)
    return res
