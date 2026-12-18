# -*- coding: utf-8 -*-
"""真 3D previz 后端（Blender headless）。

历史：#123 曾有过一条 `white_model` 通道（把首帧 img2img 洗成灰模观感，几何没变），
#206 起已整体删除 —— 镜头级体块只保留这一条真几何通道，并且它同时导出场景 GLB，
画布的 3D 环绕视口直接读这个 GLB（原 `white_mesh` 单图重建通道一并下线）。

与那条旧通道的区别：
  · 旧通道是**假 3D** —— 首帧洗灰，机位/站位还是画里的。
  · 这里是**真几何** —— Blender 里按镜头卡参数（景别/机位角/blocking/场景类型）搭一个粗略
    空间，摆上灰模人形替身，用真相机渲一张。它能回答"这个机位到底能不能装下这两个人"，
    也能作为下游视频的深度/构图参考；`glb=` 参数还会把同一套几何导成 glTF 供 3D 视口用。

为什么用 Workbench 而不是 EEVEE/Cycles：
  previz 要的是"体块 + 遮挡 + 站位"，不要材质和光。Workbench 的 studio 光 + cavity
  正好就是这个观感，单帧 1-2 秒，8G 卡上不吃显存，也不跟 ComfyUI 抢资源。

坐标约定：+Y 是场景纵深（车厢往车尾），+X 是画面右，Z 向上。相机在 -Y 侧看向 +Y。
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

from .. import settings as settings_mod

BLENDER_FALLBACK = r"D:\WFMJ\tools\blender-4.2.23-windows-x64\blender.exe"

# 景别 → (相机距离米, 焦距 mm, 相机高度修正)
_SIZE_CAM = {
    # 特写不能真的贴到 1.15 米：85mm 在那个距离视野只有 32cm，整张画面就是一截
    # 圆柱侧壁（s4 渲出来就是一板竖条纹，没有任何信息）。所以拉远 + 长焦做"头肩特写"。
    # 2026-12-12 修正：aim_z 后来统一抬到 1.5（瞄脸）之后，这里的 +0.48 就成了**重复抬升**——
    # 相机 z 变成 1.98m、水平往前看，1.72m 高的人整颗头被压到画面下沿，上半张全是空顶棚
    # （P10 第 1 镜就是这么废的：previz 图里人只剩个头顶，首帧继承同一构图）。
    # 现在特写/近景不再额外抬相机，抬升只留给全景/远景（那是为了看清地面调度）。
    "特写": (3.40, 70.0, 0.0),
    "近景": (2.40, 50.0, 0.06),
    "中景": (3.80, 35.0, 0.0),
    "全景": (6.20, 24.0, 0.15),
    "远景": (9.00, 18.0, 0.35),
}


def blender_exe() -> str:
    """Blender 可执行文件：设置项 > 本机默认路径 > 空（调用方报错）。"""
    try:
        p = str(settings_mod.get("server", "blender_exe", "") or "")
    except Exception:
        p = ""
    if p and Path(p).is_file():
        return p
    if Path(BLENDER_FALLBACK).is_file():
        return BLENDER_FALLBACK
    return ""


def _scene_kind(scene_name: str) -> str:
    n = (scene_name or "").lower()
    if any(k in n for k in ("公交", "巴士", "地铁", "bus", "subway", "车厢")):
        return "bus"
    if any(k in n for k in ("隧道", "tunnel")):
        return "tunnel"
    return "room"


# posture 硬字段 / blocking 里的姿势词 → 姿势档名（键与前端 MPFB_POSE_PRESETS 一致）
_POSTURE_ALIAS = {
    "sit": "sit", "sitting": "sit", "seated": "sit", "sitdown": "sit",
    "坐": "sit", "坐姿": "sit", "落座": "sit",
    "stand": "sheet", "standing": "sheet", "standup": "sheet", "站": "sheet", "站姿": "sheet",
    "lean": "lean", "leaning": "lean", "靠": "lean", "扶": "lean", "倚": "lean",
    "look": "look", "lookdown": "look", "低头": "look", "看手机": "look",
    "talk": "talk", "speaking": "talk", "speak": "talk", "说话": "talk",
    "walk": "step", "walking": "step", "走": "step", "迈步": "step",
    "wave": "wave", "挥手": "wave", "抬手": "wave",
}

# blocking 里的短语级判据（单个"坐"字会误伤"空座椅"这种名词，必须按短语匹配）
_POSE_PHRASES = (
    ("sit", ("坐在", "坐着", "坐姿", "落座", "坐下", "入座", "坐到", "seated", "sitting")),
    ("lean", ("靠在", "靠着", "倚在", "扶着", "扶住", "扶杆", "撑着", "leaning")),
    ("look", ("低头", "看手机", "看报", "翻看", "翻阅", "looking down")),
    ("talk", ("说话", "开口", "交谈", "低声", "耳语", "talking", "speaking")),
    ("step", ("后退", "逼近", "走向", "迈步", "walking")),
)

# 公交车座椅：座面中心 x=±0.93、座面顶 z=0.80，六排座位的 y 坐标（与 _SCRIPT_SCENE 对齐）
BUS_SEAT_X = 0.86
BUS_SEAT_YS = [-2.6 + i * 1.05 for i in range(6)]


# ── blocking 空间语义（写实化，#312） ───────────────────────────────────────
# 原先只认「左/右」两个字，所有人一律摆到 ±0.55（相距 1.1 m）、朝向一律正对镜头。
# 渲出来是"塑料人偶合影"：贴着说话的人隔着一米、背身离去的人还笑着看镜头。
# 这一层把 blocking 里导演真正写了的四件事读出来——**站在画面多偏、彼此多远、
# 朝哪边、谁挡谁**——再换算成米，落到 Blender 世界坐标。
#
# 方位档（屏幕归一化 0=左边缘 … 1=右边缘）。相机在 +Y 朝 -Y 看，屏幕右 = 世界 -X，
# 所以下面换算时统一取反；档位按"取最长匹配"用，避免「右侧」被「右」抢走。
_SIDE_GRADES = (
    ("画面最左", 0.08), ("最左侧", 0.10), ("最左边", 0.10), ("最左", 0.10),
    ("左侧", 0.24), ("左边", 0.24), ("左前方", 0.26), ("左后方", 0.22),
    ("左中", 0.34), ("偏左", 0.34), ("靠左", 0.30),
    ("画面中央", 0.5), ("画面正中", 0.5), ("正中", 0.5), ("居中", 0.5),
    ("中央", 0.5), ("中间", 0.5), ("中心", 0.5),
    ("右中", 0.66), ("偏右", 0.66), ("靠右", 0.70),
    ("右侧", 0.76), ("右边", 0.76), ("右前方", 0.74), ("右后方", 0.78),
    ("画面最右", 0.92), ("最右侧", 0.90), ("最右边", 0.90), ("最右", 0.90),
)

# 人与人之间的**真实间距**（米）。这是"写实"的核心：导演写"并肩/贴身"不是修辞，
# 是物理距离。按短语匹配，命中即用（先长后短）。
_GAP_WORDS = (
    (("贴在他", "贴在她", "贴在身", "紧贴", "贴着", "耳语", "相拥", "抱住", "搂",
      "搀扶", "搀着", "扶着", "扶住", "吻", "靠在怀", "极近", "几乎贴上", "鼻尖"), 0.30),
    (("并肩", "并排", "并坐", "挨着", "靠着", "身边", "身旁", "凑近", "贴近"), 0.45),
    # 有肢体接触的争抢/拉扯：手臂够得着，必须比"对峙"近
    (("伸手", "拽", "抓住", "抢", "夺", "扯", "拉住", "抓向"), 0.50),
    (("一臂", "半步", "抬手可及"), 0.60),
    # 有实体隔挡（柜台/桌子）比"对峙"更硬，排在它前面
    (("隔着", "一桌", "桌前", "柜台", "吧台", "隔开", "隔着一"), 1.25),
    (("对峙", "对视", "相对", "对面", "面对面", "交谈", "对话", "说话", "低声"), 0.90),
    (("几步", "数步", "两三步", "三五步"), 1.90),
    (("远处", "远端", "另一头", "对角", "尽头"), 2.80),
)
_GAP_DEFAULT = 1.00        # 没写关系时的默认社交距离（约一步）
_GAP_MAX = 3.20

# 纵深：m 为**相对基准线 2.0 m 的米数**（+ 靠机位近 / - 靠后）
_DEPTH_M = (
    (("最前景", "极前景"), 1.80),
    (("前景", "近处", "靠近镜头", "镜前"), 1.20),
    (("中景", "中部"), 0.0),
    (("后景", "背景", "远处背景", "最远处"), -1.60),
)

# 朝向（度，绕竖轴；0 = 正对镜头，180 = 背对，+90 = 转向画面右）。
# 分三组：背身给死角、正对镜头给 0、侧身只给"是侧身"，正负等坐标定下来再算。
_BACK_WORDS = ("背对镜头", "背对画面", "背身", "背朝", "背向", "背过身",
               "转身离开", "转身离去", "走出画面")
_FACE_CAM = ("面对镜头", "面向镜头", "直视镜头", "正视镜头", "望向镜头", "看着镜头", "盯住镜头")
_SIDE_BODY = ("侧身", "侧对", "侧面", "半侧", "斜对")
# 「看向/转向/面向某人」：朝向由"另一个人相对自己在哪边"算，不猜。
_FACE_PERSON = ("面向", "转向", "看向", "望向", "盯着", "注视着", "对着")
# 「挡在某人前面 / 站在某人身后」
_BLOCK_WORDS = ("挡在", "拦在", "身挡", "遮住")
_BEHIND_WORDS = ("身后", "背后", "后面")
# 过肩：一个人背对镜头在前景边角，另一个在画心面向镜头
_OTS_WORDS = ("过肩", "肩后", "肩头", "越肩")

_WORLD_BASE_Y = 2.0       # 站位基准线（与相机距离 dist 相加得到真实米数）


def _side_grade(seg: str) -> float | None:
    """这一小句里写的方位 → 屏幕归一化横向值；没写返回 None。"""
    low = (seg or "").lower()
    for word, cx in _SIDE_GRADES:      # 已按长度从长到短排在字面上
        if word in low:
            return cx
    return None


def _gap_m(seg: str) -> float | None:
    low = (seg or "").lower()
    for words, g in _GAP_WORDS:
        if any(w in low for w in words):
            return g
    return None


def _depth_m(seg: str) -> float | None:
    low = (seg or "").lower()
    for words, d in _DEPTH_M:
        if any(w in low for w in words):
            return d
    return None


def _yaw_for(seg: str, me: str, others: list[str], pos: dict[str, tuple[float, float]]) -> float | None:
    """朝向：背身 > 面向某人 > 正对镜头 > 侧身（侧身的正负交给调用方按对方方位定）。

    返回 None 表示"这一镜没写朝向"——调用方保持正对镜头（旧行为）。
    """
    low = (seg or "").lower()
    if any(w in low for w in _BACK_WORDS):
        return 180.0
    if "背影" in low:
        return 165.0
    # 面向某个人：先看这句里有没有点名，再退回"这一镜唯一的另一个人"
    if any(w in low for w in _FACE_PERSON):
        target = next((n for n in others if n and n in low), None)
        if target is None and len(others) == 1:
            target = others[0]
        if target and target in pos and me in pos:
            mx, my = pos[me]
            tx, ty = pos[target]
            dx, dy = tx - mx, ty - my
            if abs(dx) > 1e-6 or abs(dy) > 1e-6:
                # 面向方向 (-sin yaw, cos yaw) = (dx, dy) 归一化后解 yaw
                return math.degrees(math.atan2(-dx, dy))
    if any(w in low for w in _FACE_CAM):
        return 0.0
    if any(w in low for w in _SIDE_BODY):
        return None       # 侧身：朝向正负由调用方按"对方在哪一侧"定
    return None


def _is_side(seg: str) -> bool:
    """这一小句写了侧身/侧面（朝向的**正负**要等坐标定下来才知道）。"""
    low = (seg or "").lower()
    return any(w in low for w in _SIDE_BODY)


def _ots_pair(blk: str, names: list[str]) -> tuple[str, str] | None:
    """过肩镜里"谁扛肩（前景/背身）、谁是被拍的人"。

    规则：**"过肩"字样前最近出现的那个名字**扛肩——「右侧苏芮、左侧周城（过肩视角）」
    里周城离"过肩"更近，扛肩的是他；再往后那位才是被拍的（正对镜头说话）。
    站位与机位两处都要用这个判据，写两份必然漂，所以收在这里。
    """
    if len(names) != 2 or not any(w in blk for w in _OTS_WORDS):
        return None
    near, far = names[0], names[1]
    tok = min((blk.find(w) for w in _OTS_WORDS if w in blk), default=-1)
    if tok > 0:
        before = [(blk.rfind(o, 0, tok), o) for o in names if o in blk[:tok]]
        if before:
            near = max(before)[1]
            far = next(o for o in names if o != near)
    return near, far


def _pose_for(name: str, posture: dict, seg: str) -> str:
    """这个人这一镜该用哪一档姿势。

    优先级：posture 硬字段（拆解层写死的 sit/stand/…）> blocking 里的短语 > 站姿。
    单独看 blocking 不够：站着的镜头里常出现"空座椅""靠窗"这种名词，
    单纯匹配"坐/靠"会把站着的人摆成坐姿（P10 s2 就是这样）。
    """
    raw = str(posture.get(name) or "").strip().lower()
    if raw:
        key = "".join(ch for ch in raw if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
        if key in _POSTURE_ALIAS:
            return _POSTURE_ALIAS[key]
    for pose, words in _POSE_PHRASES:
        if any(w in seg for w in words):
            return pose
    # 没写姿势 = 站着：用设计图站姿（手自然垂在身侧），不是 A 形 rest。
    return "sheet"


def _people(shot) -> list[dict]:
    """从 characters_json + posture_json + blocking 推每个人的站位（x, y）、朝向与姿势档。

    【#312 写实化】不再"左/右二选一 + 一律 ±0.55"。现在的口径是：

    1. **横向**：读 `_SIDE_GRADES` 里的方位档（最左/左/左中/居中/右中/右/最右），
       换算成屏幕归一化位置；再用这一镜里**导演写的真实间距**（`_GAP_WORDS`：
       并肩 0.45 m、对峙 0.90 m、隔桌 1.25 m…）作为比例尺落到世界 X。
       这样"并肩耳语"的两个人是真的贴着，"隔着柜台"是真的隔开一桌。
    2. **纵深**：前景/中景/背景按米推进（`_DEPTH_M`），不再是凭空的 ±1.2/1.6。
    3. **朝向**：背对 = 180°、背影 = 165°、侧身 = 65°、面向某人 = 按两人连线解算，
       没写才正对镜头。人不再全是"笑着看镜头"的塑料人偶。
    4. **遮挡**：「挡在/拦在某人前」「在某人身后」把前后关系落到 0.9 m。

    判不出来的一律退回旧行为（均分铺开、面对镜头），保证任何镜都能渲。
    """
    try:
        names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")
                 if str(x).strip()]
    except Exception:
        names = []
    try:
        posture = json.loads(getattr(shot, "posture_json", "") or "{}")
        if not isinstance(posture, dict):
            posture = {}
    except Exception:
        posture = {}
    blk = str(getattr(shot, "blocking", "") or "")
    kind = _scene_kind(str(getattr(shot, "scene_name", "") or ""))
    size = str(getattr(shot, "shot_size", "") or "")
    n = len(names)
    # 按"这个名字所在的那一小句"判方位，而不是按出场序号硬分：
    # s9「陈默位于右侧前景，林晚位于左侧背景」按序号分会把两人摆反；
    # 也不能用"名字后 12 字"窗口 —— s3「左侧林晚（右肩入画），右侧老陈」会跨进下一个人的"右"。
    clauses = [c for c in re.split(r"[，,；;。、]", blk) if c.strip()]

    def _seg_score(c: str) -> int:
        """这一小句带了多少"导演真的写了"的空间语义，用来在多个小句里挑最有信息的那句。"""
        s = 0
        if _side_grade(c) is not None:
            s += 2
        if _gap_m(c):
            s += 2
        if _depth_m(c) is not None:
            s += 2
        if _is_side(c):
            s += 3
        if any(w in c for w in _FACE_PERSON):
            s += 3
        if any(w in c for w in _BACK_WORDS):
            s += 3
        if any(w in c for w in _BLOCK_WORDS) or any(w in c for w in _BEHIND_WORDS):
            s += 2
        return s

    segs: dict[str, str] = {}
    for nm in names:
        mine = [c for c in clauses if nm and nm in c]
        if not mine:
            segs[nm] = blk          # 整段都没点名：退到全文（旧行为）
            continue
        # 【#312】原先取"第一句含名字的"，会漏掉真正写了站位的那句：
        # 「陈默与林晚并肩站在柜台前，林晚侧身面向陈默」——林晚的有效信息在第二句。
        # 但也不能只看关键词密度：第二句里"陈默"是**宾语**（林晚面向陈默），
        # 把他判成主语就会把"并肩 0.45 m"丢掉、退回默认一米。所以先把
        # "名字前面还出现了别人"的句子排除（那是别人在做动作），再按信息量挑。
        subject = [c for c in mine
                   if not any(o != nm and o and o in c and c.find(o) < c.find(nm)
                              for o in names)]
        pick = subject or mine
        segs[nm] = max(pick, key=lambda c: (_seg_score(c), -pick.index(c)))

    # ── ① 横向：方位档 → 屏幕归一化；没写方位的人按人数均分（旧行为） ──────
    grades: dict[str, float] = {}
    for nm in names:
        g = _side_grade(segs[nm])
        grades[nm] = 0.5 if (g is None and n == 1) else g
    for i, nm in enumerate(names):
        if grades[nm] is None:
            grades[nm] = 0.5 + (i - (n - 1) / 2) * (0.52 / max(1, n - 1))

    # ── ② 比例尺：这一镜的"真实间距"决定世界坐标跨度 ───────────────────────
    # 间距可能写在"另一句"里（「画面左侧周城、右侧苏芮，两人距离极近」）——
    # 那种句子不含任何角色名，只看每人那一小句会漏掉，所以还要回查整段。
    gap = next((g for g in (_gap_m(segs[nm]) for nm in names) if g), None) or _gap_m(blk)
    if gap is None:
        # 全篇没写距离：按景别给"社交距离"——特写不会隔一米，全景也不会贴着站
        gap = (0.75 if "特写" in size else 0.80 if "近景" in size else
               1.00 if "中景" in size else 1.20 if "全景" in size else
               1.50 if "远景" in size else _GAP_DEFAULT)
    if n > 1:
        lo, hi = min(grades.values()), max(grades.values())
        if hi - lo < 0.2:
            # 全场都只写了"居中"（或全没写方位）：退回均分铺开，别让所有人叠在一个点上
            for i, nm in enumerate(names):
                grades[nm] = 0.5 + (i - (n - 1) / 2) * (0.52 / max(1, n - 1))
            lo, hi = min(grades.values()), max(grades.values())
        spread = max(hi - lo, 1e-6)
        # 关键：**跨度归一化到真实间距**。两个人在画面里离得越开，世界坐标也拉得越开，
        # 但"最左到最右"这一段永远正好等于导演写的米数（并肩 0.45 / 对峙 0.90 / 隔桌 1.25）。
        metres = min(_GAP_MAX, gap) / spread
    else:
        metres = 0.0

    def _wx(cx: float) -> float:
        # 屏幕右 = 世界 -X（相机在 +Y 朝 -Y 看）
        return round(-(cx - 0.5) * metres, 3) if n > 1 else 0.0

    xs = {nm: _wx(grades[nm]) for nm in names}

    # ── ③ 纵深 & 遮挡 ─────────────────────────────────────────────────────
    ys: dict[str, float] = {}
    for nm in names:
        d = _depth_m(segs[nm])
        ys[nm] = _WORLD_BASE_Y + (d if d is not None else 0.0)
    for nm in names:
        low = segs[nm]
        # 名词点名优先，其次"他/她/其"（"陈默站在她身后"里的"她"就是另一个角色）
        other = next((o for o in names if o != nm and o and o in low), None)
        if not other and len(names) == 2:
            if any(p in low for p in ("他", "她", "其")):
                other = next(o for o in names if o != nm)
        if not other:
            continue
        if any(w in low for w in _BLOCK_WORDS):
            ys[nm] = ys[other] + 0.9            # 挡在前面 = 更靠机位
        elif any(w in low for w in _BEHIND_WORDS):
            ys[nm] = ys[other] - 0.9            # 在其身后 = 更靠后
    ys = {k: round(v, 3) for k, v in ys.items()}

    # ── ④ 朝向（依赖最终 xy，放最后算） ────────────────────────────────────
    pos = {nm: (xs[nm], ys[nm]) for nm in names}
    yaws: dict[str, float] = {}
    for nm in names:
        others = [o for o in names if o != nm]
        y = _yaw_for(segs[nm], nm, others, pos)
        if y is None:
            # 只写了"侧身"没写朝哪边：跟着对方在哪一侧倒（+90 = 转向画面右）
            if _is_side(segs[nm]) and others:
                o = others[0]
                y = 65.0 if pos[o][0] < pos[nm][0] else -65.0
            else:
                y = 0.0
        y = ((y + 180.0) % 360.0) - 180.0
        yaws[nm] = round(y, 1)

    # ── ⑤ 过肩镜（OTS）：这一档位姿与别处完全不同，单独收口 ────────────────
    # 拆解里写的「右侧苏芮、左侧周城（过肩视角）」不是两个人并排站着，
    # 而是**一个人背对镜头占前景边角、另一个人面向镜头在画心**。
    # 原先两人都正对镜头同深度，渲出来像合影，首帧继承这套构图后对话感全无。
    if n == 2 and any(w in blk for w in _OTS_WORDS):
        near, far = _ots_pair(blk, names)
        # 前景那位占画幅一侧（按其方位档保号），背身 165°；对手退到后方 1.2 m
        sx = -1.0 if grades[near] >= 0.5 else 1.0
        xs[near] = round(sx * 0.38, 3)
        xs[far] = round(-sx * 0.10, 3)
        ys[near] = _WORLD_BASE_Y + 0.90
        ys[far] = _WORLD_BASE_Y - 0.30
        yaws[near] = 165.0
        yaws[far] = 0.0

    out: list[dict] = []
    for nm in names:
        x, y = xs[nm], ys[nm]
        seg = segs[nm]
        pose = _pose_for(nm, posture, seg)
        # "站在驾驶位"这类词要覆盖方位推断：驾驶位在车头（-Y），不盖住就会被摆到车厢中央，
        # 渲出来像站在过道中间，和 blocking 描述对不上。
        if "驾驶" in blk:
            y = -3.0
            x = 0.55 if ("左" in blk) else (-0.55 if "右" in blk else 0.0)
        # 坐姿要真的"落到座位上"：座面中心 x=±0.86，y 吸附到最近一排座位。
        # 不这么做，坐姿的人会悬在过道里屈膝，看着像蹲着——正是用户说的"违背人体常态"。
        if pose == "sit":
            if kind == "bus":
                x = BUS_SEAT_X if x >= 0 else -BUS_SEAT_X
                y = min(BUS_SEAT_YS, key=lambda sy: abs(sy - y))
            else:
                y = min(y, 1.2)
        out.append({"name": nm, "x": round(x, 3), "y": round(y, 3),
                    "pose": pose, "yaw": yaws[nm]})
    if not out:
        out = [{"name": "", "x": 0.0, "y": _WORLD_BASE_Y, "pose": "rest", "yaw": 0.0}]
    return out


# ── 道具体块 ────────────────────────────────────────────────────────────────
# previz 里必须给道具留几何。P10 第 4 镜（旧报纸浮在咖啡杯口）就是这么废的：
# 场景里只有人，机位只能瞄到头肩，首帧继承头肩构图，提示词写
# "extreme close-up … no face in frame" 也压不过底图，推镜终点落在脸上。
# 给道具一个体块之后：①「特写」有东西可瞄，机位真按道具取景；② 渲出的投影四边形
# 还能给首帧的纸面合成当对齐依据（`props` 字段，见 _SCRIPT_STILL）。
_PROP_KIND = (
    ("paper", ("报", "纸", "信", "照片", "文件", "单据", "海报", "告示", "书", "册", "日记")),
    ("cup",   ("杯", "瓶", "罐", "碗", "壶", "咖啡", "奶茶")),
    ("plate", ("手机", "电话", "平板", "屏幕")),
    ("cyl",   ("伞", "杖", "杆", "笔", "刀", "棍")),
)
# 体块尺寸（米）：宽 × 厚 × 高。
# 【#229】报纸/通报按「对折后一张 A4 能单手持住」的尺寸来：0.21 × 0.30。
# 原来写的 0.30 × 0.42 是对折 A3（整版报纸摊开），配上道具特写机位，渲出来
# 纸比人物的上半身还大，用户一眼就看出"谁家警方通报有海报那么大"。
_PROP_SIZE = {"paper": (0.21, 0.010, 0.30), "cup": (0.09, 0.09, 0.13),
              "plate": (0.075, 0.012, 0.15), "cyl": (0.05, 0.05, 0.60)}
# 机位到道具的距离：按"竖直视野 = 24/lens × dist"倒推
_PROP_DIST = {"paper": 1.35, "cup": 0.62, "plate": 0.66, "cyl": 1.10}
# 道具在画幅里占的比例。0.40 是"整张纸占满四成画幅"，那是微距翻拍证件/报纸排版的
# 口径；这里做的是**剧情镜**（她举着通报给镜头看），纸要跟人同框、看得出手，
# 0.26 折出来约等于"胸上景里一张 A4"，纸高约人物头高的 1.3 倍。
_PROP_COVER = 0.26
_PROP_Z = 1.12          # 手持高度（胸前）：攥杯子/举报纸的落点
# 【#233】"拿着东西"的姿态不能只服务于纸：杯子、手机、伞、包在分镜里同样是手持物，
# 用设计板站姿（手垂体侧）渲出来，体块就悬在身前，扩散模型只能画成浮空物。
# 这三档按道具体量选：纸张＝两手在胸前端平；杯/手机等小件＝单手抬到胸前；伞/包＝手垂身侧提着。
_HOLD_WORDS = ("手拿", "拿着", "拿起", "握着", "攥着", "端着", "端", "捧", "举着", "举起",
               "提着", "拎着", "抱着", "捏着", "托着", "夹着", "递", "手里", "手中")
_SURFACE_WORDS = ("桌上", "桌面", "吧台", "柜台", "地面", "地上", "脚下",
                  # 摆/放类：在场景里当陈设而不是被拿着（"手机在左侧前景"也是这一档）
                  "前景", "置于", "放在", "摆在", "立在", "贴在墙上", "挂在墙上")


def _hand_pose(kind: str, x: float = 0.0) -> str:
    """按道具体量 + 手持侧选手持姿态档（blocking 的"左"= 世界 +X，见 _props）。"""
    left = float(x) < 0
    if kind == "paper":
        return "hold"
    if kind in ("cup", "plate"):
        return "hold_one_l" if left else "hold_one"
    return "carry_l" if left else "carry"


def prop_cover() -> float:
    """当前道具体块占画幅的比例（质检判定"纸像海报"时会临时调小再重渲）。"""
    return float(_PROP_COVER)


def set_prop_cover(v) -> None:
    global _PROP_COVER
    try:
        f = float(v)
    except Exception:
        return
    _PROP_COVER = max(0.10, min(0.60, f))


def _prop_kind(name: str) -> str:
    n = (name or "").lower()
    for kind, words in _PROP_KIND:
        if any(w in n for w in words):
            return kind
    return "box"


def _props(shot, people: list[dict]) -> list[dict]:
    """本镜该出现的道具体块。

    除了 props_json，还收 blocking 里提到、但拆解层没列进 props_json 的常见道具——
    第 4 镜的「咖啡杯」就只在 blocking 里（"旧报纸平铺在咖啡杯口"），漏掉它 previz
    就只剩一张纸，机位照样对不准"杯口"这个关系。
    """
    try:
        names = [str(x).strip() for x in json.loads(getattr(shot, "props_json", "") or "[]")
                 if str(x).strip()]
    except Exception:
        names = []
    blk = str(getattr(shot, "blocking", "") or "")
    for w in ("咖啡杯", "纸杯", "杯子", "奶茶", "手机", "雨伞"):
        if w in blk and not any(w in nm for nm in names):
            names.append(w)
    if not names:
        return []
    ys = [float(p["y"]) for p in people] or [2.0]
    base_y = round(sum(ys) / len(ys) + 0.32, 3)   # 人前 0.32m（相机侧）
    out = []
    for nm in names:
        kind = _prop_kind(nm)
        w, d, h = _PROP_SIZE.get(kind, (0.16, 0.10, 0.16))
        x = 0.0
        li, ri = blk.find("左"), blk.find("右")
        if li >= 0 or ri >= 0:
            # 与人物同一套符号约定：blocking 的"左"= 世界 +X（相机在 +Y 朝 -Y 看）
            x = 0.35 if (li >= 0 and (ri < 0 or li < ri)) else -0.35
        z = _PROP_Z
        on_surface = any(k in blk for k in ("桌上", "桌面", "吧台", "柜台"))
        on_floor = any(k in blk for k in ("地面", "地上", "脚下"))
        if on_surface:
            z = 0.78 + h / 2
        elif on_floor:
            z = 0.06 + h / 2
        elif kind == "cup":
            z = _PROP_Z - 0.10          # 杯子压在纸下方：报纸是"搭在杯口"
        # 【#233】手持物的落点必须跟手一致，否则 previz 里就是"浮在身前的方块"。
        # 纸张：胸前端平；杯/手机：单手抬到胸前（右手，见 POSE_PRESETS["hold_one"]）；
        # 伞/包：手垂身侧提着。
        # 【#233】"是不是拿在手里"不能只按"没放在桌面/地面"推：`手机在左侧前景`
        # 这种 blocking 里手机是前景陈设，不是手持物，判成 held 就会硬塞进手里。
        # 判据：纸默认手持（这类镜的纸基本都在手上）；其余道具必须 block 里有持物词。
        _hold_hit = any(w in blk for w in _HOLD_WORDS)
        _loose = any(k in blk for k in _SURFACE_WORDS)
        held = (not on_surface) and (not on_floor) and (kind == "paper" or (_hold_hit and not _loose))
        hand = ""
        y = base_y
        if held:
            if kind == "paper":
                y, z = base_y, _PROP_Z     # 纸仍然停在 #232 校准过的高度（1.12），别动
            elif kind in ("cup", "plate"):
                y, z = round(base_y - 0.04, 3), 1.20
                x = 0.26 if x >= 0 else -0.26
                hand = "L" if x < 0 else "R"
            else:
                y, z = round(base_y - 0.10, 3), 0.74
                x = 0.26 if x >= 0 else -0.26
                hand = "L" if x < 0 else "R"
        # 【#233】上面的 x/y/z 只是"没有骨架时的估值"：真人替身一摆姿势，手的真实
        # 位置和这几个常量差挺远（实测 `hold_one` 抬起的那只手在 z≈1.32、离身 0.1m，
        # 常量给的 1.20 直接埋进小臂袖子里）。带 `hand` 的体块在 Blender 端按骨架
        # 世界坐标贴到手上（见 _SCRIPT_PROPS），这里的数值只当兜底与元数据。
        out.append({"name": nm, "kind": kind, "x": x, "y": y, "z": round(z, 3),
                    "dims": [w, d, h], "held": held, "hand": hand})
    # "报纸搭在杯口"这类组合：杯子要往镜头侧挪 3cm，否则整只杯子被纸挡住，
    # previz 里看不出"纸是插在杯子里"这层关系，机位也没法按这个关系取景。
    if any(p["kind"] == "paper" for p in out):
        for p in out:
            if p["kind"] in ("cup", "plate"):
                p["y"] = round(p["y"] + 0.03, 3)
        # 【#231】但"纸 + 杯"在胸前一齐悬空是不成立的：体块没有手托、也没有桌面，
        # 渲出来就是一只浮在空中的杯子，扩散模型会老老实实把它画成悬空杯
        #（P10 s4 的 00022 就是这样）。带字纸的手持镜只保留纸这一块体块，
        # 其余小道具交给提示词（真需要杯子时它在手里，不会飘）。
        _air = [p for p in out if p["kind"] != "paper"]
        if _air:
            out = [p for p in out if p not in _air]
    return out


# 姿势档：与前端 MPFB_POSE_PRESETS 逐字一致（单位=度，键=MPFB 骨名，__ 开头是控制键）。
# previz 渲图时按这个把人摆成"坐着/靠着/看手机"，导出 GLB 前会复位成 bind 姿态——
# GLB 里必须保持站姿，否则前端视口里"站姿"档会变成第二个坐姿（rest 已经被烘成坐姿了）。
POSE_PRESETS = {
    "rest": {},
    # 设计图站姿（standing straight, arms relaxed at sides）：把 A 形外张的上臂收到体侧。
    # previz 里没人指定姿势时的默认档，渲出来的取景/截图与角色设计板一致。
    "sheet": {"upper_arm.L": [0, 0, -34], "upper_arm.R": [0, 0, 34]},
    # 【#231】"举一张纸给镜头看"：大臂前抬 + 小臂回收，两只手在胸前合到纸后。
    # 之前纸镜沿用的是 `sheet`（手臂贴体侧的设计板站姿），previz 里手垂在胯边，
    # 提示词却写着"双手举在胸前" —— 模型于是**多画一双手**，画面上变成四只手
    #（P10 s4 的 00022）。纸镜必须用这一档，体块和手在同一高度上。
    # 【#232】手间距按"举一张 A4 的短边"收窄：原来 z 给到 ±34，两只手摊到肩宽，
# 合成纸只有 0.21m 宽，手够不到纸边，看着就是"虚空捏着"（P10 s4 00025）。
# 现在上臂只外展 18°、小臂收到 78°，两只手落在纸左右边线上。
    "hold": {"upper_arm.L": [14, 0, -18], "forearm.L": [78, 0, -12], "hand.L": [0, 0, -6],
             "upper_arm.R": [14, 0, 18], "forearm.R": [78, 0, 12], "hand.R": [0, 0, 6],
             "chest": [5, 0, 0]},
    # 【#233】单手端小件（杯/手机/证件）：右臂抬到胸前，小臂内收 70°，手略内旋，
    # 体块落在 (x=+0.26, z=1.20) 上——与 `_props()` 的手持锚点同一套数。
    "hold_one": {"upper_arm.R": [22, 0, 12], "forearm.R": [70, 0, 10], "hand.R": [0, 0, 8],
                 "upper_arm.L": [4, 0, -10], "forearm.L": [10, 0, 0],
                 "chest": [4, 0, 0]},
    # 镜像（物体在画面左/世界 -X 时用左手）。mirror 规则：左右骨互换、Z 角反号。
    "hold_one_l": {"upper_arm.L": [22, 0, -12], "forearm.L": [70, 0, -10], "hand.L": [0, 0, -8],
                   "upper_arm.R": [4, 0, 10], "forearm.R": [10, 0, 0],
                   "chest": [4, 0, 0]},
    # 【#233】提/拎（伞、包、行李）：手垂在体侧、略前送，体块落在 (x=+0.26, z=0.74)。
    "carry": {"upper_arm.R": [8, 0, 6], "forearm.R": [16, 0, 6], "hand.R": [0, 0, 2],
              "upper_arm.L": [4, 0, -10], "forearm.L": [10, 0, 0]},
    "carry_l": {"upper_arm.L": [8, 0, -6], "forearm.L": [16, 0, -6], "hand.L": [0, 0, -2],
                "upper_arm.R": [4, 0, 10], "forearm.R": [10, 0, 0]},
    "turn": {"spine": [0, 0, 10], "neck": [0, 0, 14], "head": [0, 0, 26]},
    "step": {"thigh.L": [-35, 0, 0], "shin.L": [25, 0, 0],
             "thigh.R": [25, 0, 0], "shin.R": [-15, 0, 0],
             "upper_arm.L": [15, 0, 0], "upper_arm.R": [-15, 0, 0]},
    "wave": {"upper_arm.R": [55, 0, 0], "forearm.R": [60, 0, 0], "hand.R": [10, 0, 0]},
    "sit": {"__drop": 0.42,
            "spine": [0, 0, 0], "chest": [0, 0, 0], "neck": [0, 0, 0], "head": [0, 0, 0],
            "thigh.L": [-90, 0, 3], "shin.L": [90, 0, 0], "foot.L": [0, 0, 0],
            "thigh.R": [-90, 0, -3], "shin.R": [90, 0, 0], "foot.R": [0, 0, 0],
            "upper_arm.L": [10, 0, -40], "forearm.L": [0, 0, 0],
            "upper_arm.R": [10, 0, 40], "forearm.R": [0, 0, 0]},
    "lean": {"spine": [9, 0, 0], "chest": [4, 0, 0],
             "upper_arm.L": [72, 0, 12], "forearm.L": [38, 0, 0],
             "upper_arm.R": [72, 0, -12], "forearm.R": [38, 0, 0]},
    "look": {"neck": [20, 0, 0], "head": [14, 0, 0],
             "upper_arm.R": [38, 0, 0], "forearm.R": [66, 0, 0], "hand.R": [8, 0, 0]},
    "talk": {"head": [0, 0, -7], "neck": [0, 0, -4],
             "upper_arm.R": [24, 0, 0], "forearm.R": [46, 0, 0], "hand.R": [0, 0, -14]},
}


def build_params(shot, out_png: str, w: int, h: int, glb: str = "",
                 bodies: dict | None = None, overrides: list | dict | None = None) -> dict:
    """overrides：视口里手工调过的"人整体朝向 + 站位偏移"，按姓名覆盖自动推断值。

    结构 `[{name, yaw, dx, dy}]`（yaw 单位度，顺时针为正，看的是人物自身朝向；
    dx/dy 是在自动站位上的**增量米数**，Blender 坐标系）。也可以传
    `{name: {...}}` 的字典。缺省时行为与加这个参数之前一模一样。
    """
    _ov = {}
    try:
        _items = overrides.items() if isinstance(overrides, dict) else (overrides or [])
        for it in _items:
            if isinstance(it, dict) and it.get("name"):
                _ov[str(it["name"]).strip()] = it
            elif isinstance(it, tuple) and len(it) == 2 and isinstance(it[1], dict):
                _ov[str(it[0]).strip()] = dict(it[1], name=str(it[0]).strip())
    except Exception:
        _ov = {}
    size = str(getattr(shot, "shot_size", "") or "")
    dist, lens, dz = 2.2, 50.0, 0.0
    for k, v in _SIZE_CAM.items():
        if k in size:
            dist, lens, dz = v
            break
    angle = str(getattr(shot, "camera_angle", "") or "")
    pitch = 0.0
    if any(k in angle for k in ("俯", "down", "high")):
        pitch = 0.55
    elif any(k in angle for k in ("仰", "up", "low")):
        pitch = -0.45
    people = _people(shot)
    bodies = bodies or {}
    for p in people:
        # 每个人的 GLB 在参数里就定好，Blender 端不查库（脚本要保持无依赖）
        p["glb"] = str(bodies.get(p["name"]) or "")
        ov = _ov.get(str(p["name"]).strip())
        if not ov:
            continue
        try:
            yaw = float(ov.get("yaw") if ov.get("yaw") is not None else p.get("yaw") or 0.0)
        except Exception:
            yaw = float(p.get("yaw") or 0.0)
        # yaw 只取 ±360 内，防止前端传进来一个荒谬值把人转成麻花
        yaw = max(-360.0, min(360.0, yaw))
        p["yaw"] = round(yaw, 2)
        for k, dst in (("dx", "x"), ("dy", "y")):
            try:
                d = float(ov.get(k) or 0.0)
            except Exception:
                d = 0.0
            d = max(-6.0, min(6.0, d))
            p[dst] = round(float(p[dst]) + d, 4)
    # 瞄准高度跟着景别走：真人 1.72m，特写还按 1.05m 瞄胸口会把人头整颗切出框
    aim_z = 1.50
    if any(k in size for k in ("全景", "远景")):
        aim_z = 1.05
    elif "中景" in size:
        aim_z = 1.20
    # 坐姿的人矮一截（头顶 1.14m）：还按站姿的 1.5m 瞄，人整块沉在画面下沿，
    # 上半张全是空墙。取"坐姿占比过半"就压到 1.05。
    if people and sum(1 for p in people if p.get("pose") == "sit") * 2 > len(people):
        aim_z = min(aim_z, 1.05)
    # 道具特写镜：aim 从人脸挪到道具，机位距离按道具尺寸定。
    # 只在这类镜里挪——普通特写对话镜（"她眼睛一红"）还是要瞄脸。
    props = _props(shot, people)
    blk = str(getattr(shot, "blocking", "") or "")
    # 【#231】带字纸的手持镜：人必须"举着纸"，不能是设计板站姿（手贴体侧）。
    # 否则 previz 里手在胯边、提示词却写"双手在胸前"，模型会再补一双手。
    # 【#233】推广到所有手持物：纸＝两手持、杯/手机＝单手胸前、伞/包＝手垂身侧。
    # 姿态由"最主要的那件手持物"的体量决定，不再写死纸。
    _held = [p for p in props if p.get("held")]
    if _held:
        _h0 = _held[0] or {}
        _pose = _hand_pose(_h0.get("kind") or "box", float(_h0.get("x") or 0.0))
        for p in people:
            if (p.get("pose") or "rest") in ("", "rest", "sheet", "stand"):
                p["pose"] = _pose
    prop_focus = bool(props) and (any(k in size for k in ("特写", "微距"))
                                  or "画面中央" in blk)
    aim_xy = None
    # 【#312】过肩镜的机位不能按"两人均值"架：那正好落在前景者的脊背上。
    # P13 s8 实测渲出来是两根粗柱子——前景者 2.3m 外就把画幅吃满了。
    # 真正的过肩是：相机贴在前景者**肩后 0.9m**，横向朝对手那侧让 28%（前景者只吃
    # 画幅一条边），瞄对手的脸。视距和焦距都按这个关系重算。
    ots = None
    _pair = _ots_pair(blk, [p["name"] for p in people])
    if _pair and not prop_focus:
        _by = {p["name"]: p for p in people}
        if _pair[0] in _by and _pair[1] in _by:
            _near, _far = _by[_pair[0]], _by[_pair[1]]
            # 机位退到前景区身后 **2.0m**，横向朝对手那侧让 0.24m：前景区在画幅里
            # 只占一侧约四成（0.34m 宽的身体在 2m 处约 9.8° 角宽，画幅 19°）；
            # 要是贴到 0.9m 拍，人体角宽 22° 就把整个画幅吃满（实测过，满屏一根柱子）。
            _cy = float(_near["y"]) + 2.00
            _sgn = 1.0 if float(_near["x"]) < float(_far["x"]) else -1.0
            _cx = float(_near["x"]) + _sgn * 0.24
            _d = max(0.8, _cy - float(_far["y"]))
            # 取景以对手为准：特写 1.25m 高、近景 1.80、中景 2.60。瞄两人 x 的中点，
            # 让对手稍微偏中线一点，前景区才挤得进画幅一侧（全瞄对手会让前景整块出框）。
            _cov = (1.25 if "特写" in size else 1.80 if "近景" in size else
                    2.60 if "中景" in size else 2.20)
            aim_z = 1.52 if "特写" in size else 1.48
            dist = _d
            lens = round(max(18.0, min(85.0, 2.0 * _d * 12.0 / _cov)), 1)
            aim_xy = [round((float(_near["x"]) + float(_far["x"])) / 2.0, 3),
                      round(float(_far["y"]), 3)]
            ots = {"near": _pair[0], "far": _pair[1],
                   "cam_dx": round(_cx - aim_xy[0], 3)}
    if prop_focus:
        # 有纸就瞄纸（"带字纸"是本项目最容易糊的主体），否则瞄第一个道具
        prim = next((p for p in props if p["kind"] == "paper"), props[0])
        aim_z = float(prim["z"])
        aim_xy = [float(prim["x"]), float(prim["y"])]
        dist = float(_PROP_DIST.get(prim["kind"], 0.90))
        # 焦距按道具尺寸反算：道具在画幅里占 `_PROP_COVER`（0.26，见上），纵向/横向都装得下取小的一档。
        # 不能沿用景别焦距——"特写"的 70mm 是给人头定的，对着 0.30m 的纸会把纸缩成
        # 画面中间一小块；也不能让 _lens_fit 按人站位的横向跨度往下压（那条会压成广角）。
        _sw_mm = 24.0 * (float(w) / float(h))
        _pw, _ph = float(prim["dims"][0]), float(prim["dims"][2])
        lens = round(min(24.0 * dist * _PROP_COVER / max(_ph, 0.02),
                         _sw_mm * dist * _PROP_COVER / max(_pw, 0.02)), 1)
    return {
        "w": int(w), "h": int(h), "out": str(out_png), "glb": glb or "",
        "scene_kind": _scene_kind(str(getattr(shot, "scene_name", "") or "")),
        "people": people, "aim_z": aim_z,
        "props": props, "prop_focus": prop_focus, "aim_xy": aim_xy,
        "poses": POSE_PRESETS,
        "dist": dist, "lens": lens, "cam_dz": dz, "pitch": pitch, "ots": ots,
        "cam_dx": (ots or {}).get("cam_dx") or 0.0,
        "wide": any(k in size for k in ("全景", "远景")),
    }


# Blender 端脚本：只做"搭空间 → 摆人 → 架相机 → 渲一张"，刻意保持无依赖。
#
# 2026-12-12 拆成四段（#213 线控运镜要复用同一套几何）：
#   _SCRIPT_HEAD    渲染器/着色/世界/体块工具      —— 与镜头无关
#   _SCRIPT_SCENE   按场景类型搭空间（bus/tunnel/room）
#   _SCRIPT_PEOPLE  摆人形替身 + 建 aim 空物体
#   _SCRIPT_PROPS   道具体块（纸/杯/手机……），道具特写镜的机位靠它落地
#   _SCRIPT_STILL   固定机位渲静帧（原 previz 行为，一字节不动）
# 拼接顺序不变，老调用方（render_previz）行为完全一致；相机模块只取前三段再挂自己的动画相机。
_SCRIPT_HEAD = r'''
import bpy, json, sys, math
from mathutils import Vector

argv = sys.argv
P = json.load(open(argv[argv.index("--") + 1], encoding="utf-8"))

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
sc.render.engine = 'BLENDER_WORKBENCH'
sc.render.resolution_x = P["w"]
sc.render.resolution_y = P["h"]
sc.render.resolution_percentage = 100
sc.render.image_settings.file_format = 'PNG'
sc.render.film_transparent = False

sh = sc.display.shading
sh.light = 'STUDIO'
sh.color_type = 'OBJECT'
sh.show_cavity = True
sh.cavity_type = 'BOTH'
sh.curvature_ridge_factor = 1.4
sh.curvature_valley_factor = 1.0
sh.show_shadows = True
sh.shadow_intensity = 0.35
sh.show_object_outline = True
# 默认 background_type='THEME' 渲的是主题深灰，previz 会像关灯的房间；显式用 VIEWPORT 色。
sh.background_type = 'WORLD'
sc.view_settings.view_transform = 'Standard'
sc.view_settings.exposure = 0.15
sc.display.render_aa = '8'

wd = bpy.data.worlds.new("W")
wd.use_nodes = True
# Workbench 的 WORLD 背景读的是 world.color，不是节点树里的 Background 色；
# 只改节点会让没天花板的地方留一片近黑。
wd.color = (0.72, 0.73, 0.76)
wd.node_tree.nodes["Background"].inputs[0].default_value = (0.86, 0.87, 0.90, 1)
wd.node_tree.nodes["Background"].inputs[1].default_value = 1.0
sc.world = wd

TONE = {
    "floor": (0.42, 0.43, 0.46, 1), "ceiling": (0.60, 0.61, 0.64, 1),
    "wall": (0.66, 0.67, 0.70, 1), "seat": (0.50, 0.51, 0.55, 1),
    "dash": (0.36, 0.37, 0.40, 1), "body": (0.74, 0.75, 0.78, 1),
    # 衣层/头发单独一档灰度：以前全体发同一个 body 灰，紧身 T 恤贴在皮肤上，
    # 渲出来像裸模——用户直接问"她怎么没穿衣服"。
    "cloth": (0.52, 0.53, 0.57, 1), "hairp": (0.28, 0.29, 0.32, 1),
}


def box(name, dims, loc):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=loc)
    o = bpy.context.object
    o.name = name
    o.scale = dims
    for k, c in TONE.items():
        if name.startswith(k):
            o.color = c
            break
    return o
'''

# 场景体块：bus / tunnel / room 三选一（几何与相机无关，动画相机共用）
_SCRIPT_SCENE = r'''

kind = P["scene_kind"]
if kind == "bus":
    L, W, H = 11.0, 2.55, 2.45
    box("floor", (W, L, 0.12), (0, 0, -0.06))
    # 不做 ceiling：Workbench 的 studio 光打不到朝下的面，一整块天花板会渲成纯黑，
    # 占掉画面上半张。改用两条顶灯槽暗示车顶高度，顶部留 world 浅灰。
    for lx in (-0.55, 0.55):
        box("lamp", (0.16, L - 1.2, 0.08), (lx, 0, H - 0.18))
    box("wall_l", (0.10, L, H), (-W / 2, 0, H / 2))
    box("wall_r", (0.10, L, H), (W / 2, 0, H / 2))
    box("wall_back", (W, 0.10, H), (0, L / 2, H / 2))
    box("wall_front", (W, 0.10, H), (0, -L / 2, H / 2))
    box("dash", (1.9, 0.9, 0.95), (0, -L / 2 + 0.85, 0.48))
    box("wheel", (0.42, 0.10, 0.42), (-0.55, -L / 2 + 1.15, 1.02))
    for i in range(6):
        y = -2.6 + i * 1.05
        for sx in (-0.93, 0.93):
            # 座面 0.46 高（原来 0.80 是把"座垫+靠背"叠成一块，等于吧凳）。
            # 坐姿的人髋关节在 0.49，座面 0.80 会让他半截身子埋进座椅体块里；
            # 0.46 才和 MPFB 坐姿的髋高对齐，也是真实公交座椅的高度。
            box("seat", (0.50, 0.50, 0.46), (sx, y, 0.23))
            box("seatback", (0.50, 0.11, 0.55), (sx, y + 0.24, 0.735))
    for i in range(5):
        y = -2.0 + i * 1.9
        for sx in (-0.62, 0.62):
            bpy.ops.mesh.primitive_cylinder_add(radius=0.022, depth=H - 0.2, location=(sx, y, H / 2))
elif kind == "tunnel":
    box("floor", (6.0, 40.0, 0.12), (0, 15, -0.06))
    box("wall_l", (0.3, 40.0, 4.2), (-3.0, 15, 2.1))
    box("wall_r", (0.3, 40.0, 4.2), (3.0, 15, 2.1))
    for i in range(9):
        bpy.ops.mesh.primitive_torus_add(location=(0, 2 + i * 4.0, 3.6), major_radius=3.0, minor_radius=0.12, rotation=(math.pi / 2, 0, 0))
else:
    box("floor", (8.0, 8.0, 0.12), (0, 0, -0.06))
    box("wall_back", (8.0, 0.12, 3.0), (0, 4.0, 1.5))
    box("wall_l", (0.12, 8.0, 3.0), (-4.0, 0, 1.5))
    box("wall_r", (0.12, 8.0, 3.0), (4.0, 0, 1.5))
    # 默认摆一张桌子当"房间里有件家具"的尺度参照；但 #310 的深度控制片不能带它——
    # 分镜没写道具时这张桌子是模板凭空加的，当硬几何喂给 H3 会在画面正中长出一张桌子。
    if not P.get("no_table"):
        box("table", (1.6, 0.8, 0.75), (0.0, 1.6, 0.37))
'''

# 人形：优先导入角色真身（MPFB 人体 / 着衣 GLB），拿不到才退回圆柱+球体替身。
# 真身的价值：景别与遮挡是按真人肩宽/头身比算的，圆柱 0.17m 半径既量不准特写的头肩，
# 也看不出"这个人会不会挡到那个人"；但 import 失败（没生成过人体、文件坏了）时必须还能出图。
_SCRIPT_PEOPLE = r'''
BODY_H = float(P.get("body_h") or 1.72)   # MPFB 人体默认 1.72m，缩放只为跟车体、座椅对齐
BODY_YAW = float(P.get("body_yaw") if P.get("body_yaw") is not None else math.pi)
POSES = P.get("poses") or {}
# 摆过姿势的骨架/根物体要记下来：渲完图导 GLB 之前必须复位成 bind 姿态，
# 否则前端视口里"站姿"档会变成第二个坐姿（rest 已经被烘成坐姿了）。
POSED_ARMS = []
POSED_ROOTS = []


def apply_pose(arms, preset, nm):
    """把姿势档按骨骼局部欧拉角打上去（与前端 setPose 同一套数值/顺序）。"""
    if not preset:
        return
    for arm in arms:
        for pb in arm.pose.bones:
            pb.rotation_mode = 'XYZ'
        miss = []
        for bn, deg in preset.items():
            if str(bn).startswith("__"):
                continue
            pb = arm.pose.bones.get(bn)
            if not pb:
                miss.append(bn)
                continue
            try:
                pb.rotation_euler = tuple(math.radians(float(a)) for a in deg)
            except Exception:
                pass
        if miss:
            print("POSE_MISS", nm, "bones", miss)
    bpy.context.view_layer.update()


def place_human(nm, x, y, gp, pose="", yaw=0.0):
    """导入角色 GLB，缩到 BODY_H、脚底落地、正面转向相机侧（+Y）。失败返回 False。

    yaw：整人绕竖轴的额外转角（度，顺时针为正，落在 BODY_YAW 之上）。视口里
    转过的角度就是这样烘进图和 GLB 的——GLB 里的朝向 = 视口里看到的朝向。
    """
    before = set(o.name for o in bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=gp)
    new = [o for o in bpy.data.objects if o.name not in before]
    if not new:
        return False
    # 只认骨架底下的网格。着衣 GLB 里混着生成时留下的杂物体（实测有一个半径 1m 的
    # Icosphere），拿它一起算包围盒会把人体缩到 1.09m、位置还被拉偏，人看着像悬在座椅里。
    arms = [o for o in new if o.type == 'ARMATURE']

    def under_arm(o):
        p = o.parent
        while p:
            if p in arms:
                return True
            p = p.parent
        return False

    bags = [o for o in new if o.type == 'MESH' and len(o.data.polygons)
            and not o.hide_render]
    rigged = [o for o in bags if under_arm(o)] if arms else []
    stray = [o for o in bags if rigged and o not in rigged]
    for o in stray:      # 杂物体不进包围盒，也别出现在导出的 GLB 里
        o.hide_render = True
        o.hide_viewport = True
    bags = rigged or bags
    if not bags:
        return False
    root = bpy.data.objects.new("human_" + (nm or "x"), None)
    sc.collection.objects.link(root)
    for o in new:
        if o.parent is None:
            o.parent = root
        # 衣层 / 补件给不同灰度，否则 T 恤和皮肤一个色，渲出来像裸模
        _on = o.name.lower()
        if "cloth" in _on or "skirt" in _on:
            o.color = TONE["cloth"]
        elif "hair" in _on:
            o.color = TONE["hairp"]
        else:
            o.color = TONE["body"]
    bpy.context.view_layer.update()
    zs = [(o.matrix_world @ Vector(c)).z for o in bags for c in o.bound_box]
    h = max(zs) - min(zs)
    s = BODY_H / h if h > 0.05 else 1.0
    root.scale = (s, s, s)
    # BODY_YAW 是"GLB 自带的朝向偏差"（导入后人物默认背对相机），yaw 是人在视口里
    # 手工转过的角度。两者相加才是最终朝向——少加 BODY_YAW 会让人一转就背过去。
    root.rotation_euler = (0, 0, BODY_YAW + math.radians(float(yaw or 0.0)))
    root.location = (x, y, 0)
    bpy.context.view_layer.update()
    print("HUMAN", nm, "bags", [o.name for o in bags], "H", round(h, 3), "S", round(s, 3))
    zmin = min((o.matrix_world @ Vector(c)).z for o in bags for c in o.bound_box)
    root.location.z -= zmin
    bpy.context.view_layer.update()
    # 姿势：先摆骨，再按 __drop 把整个人往下压（坐姿落座；压的是根物体，
    # 压骨骼会把上半身塞进骨盆——前端踩过这个坑，这里同一套结论）。
    pset = POSES.get(pose) or {}
    if pset:
        apply_pose(arms, pset, nm)
        drop = pset.get("__drop")
        if drop:
            # drop 按模型米写（0.42m ≈ 公交座高）。root 已按 BODY_H/s 缩放过，
            # 它的 location 是世界单位，所以直接减 drop 就是真实米的沉降。
            root.location.z -= float(drop)
            bpy.context.view_layer.update()
        POSED_ARMS.extend(arms)
        POSED_ROOTS.append((root, root.location.z + float(drop or 0)))
        print("POSE", nm, pose, "drop", drop)
    return True


def clear_poses():
    """导出前复位：骨回到 bind、根物体回到"摆姿势前"的高度。"""
    for arm in POSED_ARMS:
        for pb in arm.pose.bones:
            pb.rotation_euler = (0.0, 0.0, 0.0)
            pb.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
            pb.location = (0.0, 0.0, 0.0)
            pb.scale = (1.0, 1.0, 1.0)
    for root, z in POSED_ROOTS:
        root.location.z = z
    bpy.context.view_layer.update()


for p in P["people"]:
    x, y = p["x"], p["y"]
    nm = p["name"] or "x"
    gp = p.get("glb") or ""
    done = False
    if gp:
        try:
            done = place_human(nm, x, y, gp, p.get("pose") or "", p.get("yaw") or 0.0)
        except Exception as _e:
            print("HUMAN_IMPORT_FAILED", nm, _e)
            done = False
    if done:
        continue
    # 退化路径：圆柱躯干 + 方肩 + 球头（老 previz 体块，保证没人体资产时仍能验机位）
    bpy.ops.mesh.primitive_cylinder_add(radius=0.17, depth=1.45, location=(x, y, 0.75))
    o = bpy.context.object
    o.name = "body_" + nm
    o.color = TONE["body"]
    box("shoulder_" + nm, (0.44, 0.22, 0.22), (x, y, 1.40)).color = TONE["body"]
    bpy.ops.mesh.primitive_uv_sphere_add(radius=0.13, location=(x, y, 1.60))
    h = bpy.context.object
    h.name = "head_" + nm
    h.color = (0.88, 0.88, 0.90, 1)

pts = P["people"]
# 空名单（#310 的"只锁场景"深度片就是故意不出人）：瞄点退回原点/场景中心，
# 否则 sum/len 会 ZeroDivisionError，整条深度序列渲不出来。
tx = sum(p["x"] for p in pts) / len(pts) if pts else 0.0
ty = sum(p["y"] for p in pts) / len(pts) if pts else 0.0
# 道具特写镜由 build_params 直接指定瞄准点（道具中心），不按人群均值瞄
if P.get("aim_xy"):
    tx, ty = float(P["aim_xy"][0]), float(P["aim_xy"][1])
tgt = bpy.data.objects.new("aim", None)
sc.collection.objects.link(tgt)
tgt.location = (tx, ty, (P.get("aim_z") or 1.05) + P["cam_dz"])
'''

# 道具体块：纸=薄板、杯=圆柱、手机/钥匙=小砖块。灰度比人体深一档，
# 渲出来能一眼分清"这是道具不是人"。纸面另存投影四边形，供首帧做纸面合成。
_SCRIPT_PROPS = r'''
PROP_OBJS = {}


def _hand_world(side):
    """摆过姿势的骨架里那只手的**手心位置**（世界坐标）。拿不到返回 None。

    previz 的手持锚点以前是手写常量（杯 z=1.20），可手到底落在哪儿取决于姿势档的
    三段旋转，常量对不上就把杯子埋进袖子——模型随后会把它画成"悬空的杯"。这里直接
    读 pose bone 的尾端，姿势怎么改，物体都跟着手走。
    """
    if not POSED_ARMS:
        return None
    for _arm in POSED_ARMS:
        for _bn in ("hand." + side, "wrist." + side, "forearm." + side):
            _b = _arm.pose.bones.get(_bn)
            if _b is not None:
                return _arm.matrix_world @ _b.tail
    return None


for pr in (P.get("props") or []):
    _k = pr.get("kind") or "box"
    _d = pr.get("dims") or [0.16, 0.10, 0.16]
    _loc = (pr["x"], pr["y"], pr["z"])
    if _k == "cup":
        bpy.ops.mesh.primitive_cylinder_add(radius=_d[0] / 2.0, depth=_d[2], location=_loc)
        o = bpy.context.object
        o.color = (0.30, 0.31, 0.34, 1)
    else:
        o = box("prop_" + str(pr.get("name") or "x"), _d, _loc)
        # 纸要浅、要能看出"一张纸"的正面；其他道具有个疙瘩就够
        o.color = (0.90, 0.89, 0.86, 1) if _k == "paper" else (0.36, 0.37, 0.40, 1)
    o.name = "prop_" + str(pr.get("name") or "x")
    if _k == "paper":
        o.rotation_euler = (math.radians(-7.0), 0, 0)   # 稍后仰，正面朝相机
    # 【#233】手持物贴着那只手放：小件（杯/手机）托在手心前方，提物（伞/包）吊在手下方。
    # 偏移量按"物体落在手心前面一点、别穿进袖子"取；相机在 +Y 侧，所以前景方向是 +Y。
    _side = str(pr.get("hand") or "")
    if pr.get("held") and _side and _k != "paper":
        _hp = _hand_world(_side)
        if _hp is not None:
            if _k in ("cup", "plate"):
                _hp = _hp + Vector((0.0, 0.055, 0.03))
            else:
                # 提物（伞/包/行李）不是抱在胸前：人在 y=2.0、外套前襟到 2.15，
                # 只往前推 6cm 的体块会整根埋进外套里（实测渲出来"伞不见了"）。
                # 往外侧 + 前各让一截，挂在小臂外侧才看得见。
                _out = 0.14 if str(pr.get("hand") or "R") == "R" else -0.14
                _hp = _hp + Vector((_out, 0.10, -float(_d[2]) / 2.0 + 0.02))
            o.location = _hp
            pr["x"], pr["y"], pr["z"] = round(_hp.x, 3), round(_hp.y, 3), round(_hp.z, 3)
            print("PROP_HAND", pr.get("name"), _side, [round(v, 3) for v in _hp])
    PROP_OBJS[str(pr.get("name") or "")] = o

# 道具特写镜的瞄准点：贴手之后物体的真实位置才定下来，瞄点得跟着挪，
# 否则机位还在按常量瞄（差 10cm 在 0.62m 的机距上就是半个画幅）。
if P.get("prop_focus") and P.get("props"):
    _pf = next((p for p in P["props"] if p.get("kind") == "paper"), P["props"][0])
    tgt.location = (float(_pf["x"]), float(_pf["y"]), float(_pf["z"]))
    P["aim_z"] = float(_pf["z"])   # 相机高度也跟到物体上（_SCRIPT_STILL 读这个值）
    print("AIM_PROP", _pf.get("name"), [round(float(_pf[k]), 3) for k in ("x", "y", "z")])
'''

# 固定机位静帧：原 previz 行为（车厢退不到位的焦距补偿也留在这里）
_SCRIPT_CAM_STATIC = r'''
camp = bpy.data.cameras.new("cam")
camp.lens = P["lens"]
camp.sensor_fit = 'VERTICAL'
camp.sensor_height = 24.0
cam = bpy.data.objects.new("cam", camp)
sc.collection.objects.link(cam)
# 双人/三人镜按人数把机位往后拉：竖屏水平视角窄，两人只隔 1.5 米贴在 3.8 米处
# 会各自顶到画框边（s9 就是这样把人头切掉的），拉远一半才装得下。
_n = max(1, len(P["people"]))
dist = P["dist"] * (1.0 + 0.5 * (_n - 1))
# 道具特写镜不按人数往外拉：那套补偿是为了"装下两个人"，而这里人要退成背景
if P.get("prop_focus") or P.get("ots"):
    dist = P["dist"]
cz = (P.get("aim_z") or 1.05) + P["cam_dz"] + P["pitch"] * dist
# 相机永远站在人物的 +Y 侧朝 -Y 看（车厢里就是"从车尾看向车头"）。
# 早期版本站在 -Y 侧，结果整台相机嵌进了驾驶台里，渲染出一张纯灰。
cy = ty + dist
if P["scene_kind"] == "bus":
    cy = min(cy, 5.2)
elif P["scene_kind"] == "tunnel":
    cy = min(cy, 34.0)
else:
    # room：#310 才发现的坑 —— 房间后墙在 y=4.0（内表面约 3.94），而相机在 ty+dist
    # （人站 y=2、中景 3.8 米 → y=5.8）直接站到墙外面去了，渲出来是一整张纯灰。
    # 这里跟车厢一样夹在墙内侧，下面的 `_actual` 焦段补偿会自动把被吃掉的
    # 距离换成广角，构图密度不会塌。
    cy = min(cy, 3.85)
# 车厢只有 11 米，全景想要的 6.2 米机位根本退不到——相机被墙夹住后按实际距离
# 反算焦距补偿（广角补距离），构图密度才不会一进车厢就从"全景"变成"半身"。
_actual = abs(cy - ty)
if _actual > 0.05 and _actual < dist:
    camp.lens = round(P["lens"] * _actual / dist, 1)
# 横向必须装得下所有人：竖屏的水平视野只有垂直的一半多一点，两个人往走道两侧一站
# （间距 1.4m）就会被切到画框外——s3 渲出来一个人都没有，就是这个原因。
# 装不下时只能压焦距（广角补），因为车厢里退不动了。
_sw = 24.0 * (float(P["w"]) / float(P["h"]))   # sensor_fit=VERTICAL 下的等效横向片幅
if P.get("prop_focus") and P.get("props"):
    # 道具镜横向只装道具：还按"人站到走道两侧"算，会把焦距压成广角、道具缩回画面中央一小块
    _half_w = max(abs(float(pr["x"]) - tx) + float(pr["dims"][0]) / 2.0
                  for pr in P["props"]) + 0.06
else:
    _half_w = max([abs(p["x"] - tx) for p in P["people"]] + [0.0]) + 0.32
if _half_w > 0.05 and _actual > 0.05 and not P.get("prop_focus") and not P.get("ots"):
    _lens_fit = _sw * 0.5 * _actual / _half_w
    if _lens_fit < camp.lens:
        camp.lens = round(max(10.0, _lens_fit), 1)
# 【#312】过肩镜横向只装"对手"一个人：还按"把两个人都塞进画幅"算，焦距会被压成
# 广角，前景者的肩膀就退回成中景里的一根柱子。cam_dx 由 build_params 按肩后机位给。
cam.location = (tx + float(P.get("cam_dx") or 0.0), cy, cz)
con = cam.constraints.new('TRACK_TO')
con.target = tgt
con.track_axis = 'TRACK_NEGATIVE_Z'
con.up_axis = 'UP_Y'
sc.camera = cam
'''

# 【#310】静帧相机与"渲一张"分开：深度控制序列（previz_depth.py）要复用**同一套
# 机位补偿**（按人数拉远 / 场景夹墙 / 焦段反算），只是把"渲一帧"换成"沿轨迹渲 N 帧"。
# 机位数学写两份必然漂，所以这里切开，两边都吃同一段。
_SCRIPT_STILL = r'''
sc.render.filepath = P["out"]
bpy.ops.render.render(write_still=True)

# 顺带导出场景 GLB：画布的 3D 环绕视口以前靠"2D 白模 → Hunyuan3D 单图重建"，
# 这堆体块本来就是程序生成的，直接导真几何既准又快（不会把圆柱和球体重新猜一遍）。
# GLB 要导出"站姿的 bind 姿态"：2D 图里的人是坐着的，但 3D 视口里姿势由前端按
# 每个人的 pose 实时套（还能切档/改姿势）。把坐姿烘进 GLB，视口的"站姿"档就废了。
clear_poses()

if P.get("glb"):
    try:
        # export_apply 必须关：真身模型带 armature + 蒙皮，开"应用修改器"会把骨架形变
        # 烘进网格、3D 视口里关节把手（拖骨骼摆姿势）就整根消失了。体块本身没有修改器。
        bpy.ops.export_scene.gltf(filepath=P["glb"], export_format='GLB',
                                  use_selection=False, export_apply=False)
    except Exception as _e:  # 导出失败不该连带丢掉已经渲好的 2D 图
        print("GLB_EXPORT_FAILED", _e)

# 附带一份机位元数据，便于事后核对（不参与出图）
# props 里每张"纸"带一组屏幕坐标四边形：首帧出图后按这个四边形把道具主图的纸面
# 透视贴回去，字形只来自资产图，不再让模型重画一遍汉字（P10 s4 的视频就是被重画
# 成伪字的）。四边形缺失时合成那条会直接跳过，不影响出图。
_quads = []
_occl = []
try:
    from bpy_extras.object_utils import world_to_camera_view as _w2c

    def _proj(_v):
        _uv = _w2c(sc, cam, _v)
        return [_uv.x * float(P["w"]), (1.0 - _uv.y) * float(P["h"])]

    for _pr in (P.get("props") or []):
        _ob = PROP_OBJS.get(str(_pr.get("name") or ""))
        if _ob is None:
            continue
        if _pr.get("kind") != "paper":
            # 非纸道具（杯子/手机）当"前景遮挡"：合成纸面时要把这块挖掉，
            # 否则纸面会把画面里那只杯子整块盖住，"报纸插在杯口"的关系就没了。
            _bb = [_proj(_ob.matrix_world @ Vector(c)) for c in _ob.bound_box]
            _occl.append({"name": _pr.get("name"),
                          "rect": [round(min(p[0] for p in _bb), 1),
                                   round(min(p[1] for p in _bb), 1),
                                   round(max(p[0] for p in _bb), 1),
                                   round(max(p[1] for p in _bb), 1)]})
            continue
        # 取"朝镜头那一面"必须用**局部坐标**的 +Y（纸的薄轴就是 Y）：
        # 纸为了接光会绕 X 转几度，此时世界 Y 最大的 4 个角落在同一条**边**上，
        # 投出来是一条 2px 的横线（实测就是这么废的）。局部 +Y 的 4 个角才是那张纸面。
        _face = [c for c in _ob.bound_box if c[1] > 0] or list(_ob.bound_box)[:4]
        _pts = [_proj(_ob.matrix_world @ Vector(c)) for c in _face]
        _cx = sum(p[0] for p in _pts) / 4.0
        _cy = sum(p[1] for p in _pts) / 4.0
        _pts.sort(key=lambda p: math.atan2(p[1] - _cy, p[0] - _cx))
        _k0 = min(range(4), key=lambda i: _pts[i][0] + _pts[i][1])   # 从左上起头
        _pts = _pts[_k0:] + _pts[:_k0]
        _quads.append({"name": _pr.get("name"), "quad": [[round(p[0], 1), round(p[1], 1)]
                                                        for p in _pts]})
except Exception as _e:
    print("PROP_PROJ_FAILED", _e)

with open(P["out"].rsplit(".", 1)[0] + ".json", "w", encoding="utf-8") as f:
    json.dump({"camera": [round(c, 3) for c in cam.location],
               "aim": [round(tx, 3), round(ty, 3), round((P.get("aim_z") or 1.05) + P["cam_dz"], 3)],
               "lens_mm": round(camp.lens, 2), "pitch": P["pitch"], "people": pts,
               "props": P.get("props") or [], "prop_focus": bool(P.get("prop_focus")),
               "prop_quads": _quads, "prop_occluders": _occl}, f, ensure_ascii=False)
'''

# 老入口保持原样：五段拼回去，等价于拆分前的单块脚本（中间多了道具体块）
_SCRIPT = (_SCRIPT_HEAD + _SCRIPT_SCENE + _SCRIPT_PEOPLE + _SCRIPT_PROPS
           + _SCRIPT_CAM_STATIC + _SCRIPT_STILL)


def render_previz(shot, out_png: str | Path, w: int, h: int,
                  timeout: int = 180, glb: str | Path | None = None,
                  bodies: dict | None = None,
                  overrides: list | dict | None = None) -> Path:
    """搭场景 → 渲染 →（可选）导 GLB → 返回 PNG 路径。失败抛 RuntimeError。

    bodies：角色名 → 该角色的人体/着衣 GLB，previz 里用真人替身；缺省时退回体块替身。
    overrides：视口里手工调过的整人朝向/站位偏移（见 build_params）。
    """
    exe = blender_exe()
    if not exe:
        raise RuntimeError("没有找到 Blender：请在 设置 → blender_exe 填可执行文件路径")
    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)
    glb_s = str(glb) if glb else str(out.with_suffix(".glb"))
    params = build_params(shot, str(out), w, h, glb_s, bodies=bodies, overrides=overrides)
    with tempfile.TemporaryDirectory(prefix="previz_") as td:
        pj = Path(td) / "p.json"
        pj.write_text(json.dumps(params, ensure_ascii=False), encoding="utf-8")
        sp = Path(td) / "render.py"
        sp.write_text(_SCRIPT, encoding="utf-8")
        try:
            r = subprocess.run([exe, "-b", "--factory-startup", "-noaudio",
                                "-P", str(sp), "--", str(pj)],
                               capture_output=True, text=True, timeout=timeout,
                               encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Blender 渲染超时（>{timeout}s）")
    if not out.is_file() or out.stat().st_size < 1024:
        tail = (r.stderr or r.stdout or "")[-600:]
        raise RuntimeError("Blender 没有产出图片：" + tail.replace("\n", " ")[:400])
    return out
