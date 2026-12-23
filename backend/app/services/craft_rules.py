"""S 级制作五条硬规矩（用户 2026-12-23 口径）——本文件的每个函数对应其中一条。

① 锁空间：`angles` —— 每个场景再出三张**空景定标**（正面 / 左前 45° / 右反打），
   分镜按 `camera_angle` 拿对应角度那张当环境参考，而不是永远拿同一张主视角。
   根因背景：一张主视角被 25 个镜头复用，反打镜只能靠文字猜"门在哪面墙"，
   于是同一个房间每换一次机位就换一次建筑（P24 画室就是这么长出砖柱的）。

② 稳走位：`take_groups` —— 同场、同人、同景别带的相邻镜归成一个"长镜头组"，
   组内优先接力而不是硬切（"能一镜到底，绝对不硬切"）。

③ 零色偏：`tail_frames` / `relay_start_frame` / `color_lut` ——
   下一镜的起点直接从上一镜**末尾 3~5 张清晰帧**里继承（续写），
   并给 conform 段一条按参考帧算的逐通道增益/偏置 LUT，段与段之间不再跳色。

④ 省成本：`retouch` —— 只把"有瑕疵的那一小块"（默认 5% 面积）裁出来做
   Qwen img2img（denoise 0.25~0.35），羽化贴回原图；同镜整图重出要 80s，
   局部精修 15~25s，且画面其余 95% 不会被重画（重画就会换脸、换家具）。

⑤ 声画合一：`anchor_lexicon` / `anchor_clause` + `NATIVE_MASTER_SEC`。
   锚点词库是**整集固定的一套英文措辞**（风格锁 / 空间 / 人物 / 道具），
   每次组装提示词都从库里取同一句，模型看到的描述不随改写漂移；
   "5 秒原声母带"= 每镜前 5 秒原生音轨按母带电平保留，之后才让位给 BGM/音效。

所有函数都允许失败返回空值——它们挂在生成链路上，任何一条判断出错都不该让出图挂掉。
"""
from __future__ import annotations

import json
import math
import re
import subprocess
import time
from pathlib import Path

from ..config import BASE_DIR
from ..db import Scene, Shot

ASSETS_ROOT = BASE_DIR / "data" / "projects"

# ---------------------------------------------------------------- ① 锁空间：三空景

ANGLES = ("front", "left45", "reverse")
ANGLE_ZH = {"front": "正面空景", "left45": "左前 45° 空景", "reverse": "右反打空景"}

_ANGLE_CLAUSE = {
    "front": ("camera placed on the centre axis of the room, looking straight at the set "
              "head-on, 24mm wide lens, camera height 1.55 m, eye level, one-point perspective, "
              "the back wall dead centre"),
    "left45": ("camera rotated 45 degrees to the left of the centre axis, three-quarter view of "
               "the room, 24mm wide lens, camera height 1.55 m, eye level, the left wall and the "
               "back wall both visible in perspective"),
    "reverse": ("reverse angle, 180-degree turn: the camera stands where the far end of the room "
                "is, with its back to the window and the window OUT of frame behind the lens, "
                "aiming back across the room at the entrance wall — the door / doorway wall is "
                "now the background directly ahead, the floor and the furniture between camera "
                "and door lead away from the lens, 24mm wide lens, camera height 1.55 m, eye "
                "level, same room same furniture same wall colour, lighting direction flipped"),
}

_EMPTY_CLAUSE = ("completely empty location, establishing plate, no people, no characters, "
                 "no human figures, nobody in frame, no silhouettes, no mannequins, "
                 "bare swept ground plane, uncluttered floor, "
                 "clean architectural plate of the set only")

# 反打要拍「进门那面墙」。场景设定里只要写了落地窗/城市夜景，模型无论机位怎么写都会
# 把那面窗端端正正画在背景（P24 画室连出两版都这样），所以反打这一张要把"窗"从句子里摘掉，
# 靠负向再压一遍，画面才真的转到房间另一头。
_WINDOW_SEG_RE = re.compile(
    r"window|skyline|city ?view|cityscape|glass wall|floor[- ]to[- ]ceiling|night view|"
    r"city lights|落地窗|大窗|窗景|窗外|夜景|城市天际", re.I)

REVERSE_WALL_CLAUSE = ("the wall directly ahead is the plain entrance wall of the same room: "
                       "painted plaster, a doorway, coat hooks, no glass, no view outside")


def strip_window_segments(prompt: str) -> str:
    """把提示词里提到窗/夜景的分句整段摘掉（反打专用）。"""
    segs = [s.strip() for s in str(prompt or "").replace("；", ",").split(",")]
    keep = [s for s in segs if s and not _WINDOW_SEG_RE.search(s)]
    return ", ".join(keep)


def assets_dir(pid: int) -> Path:
    return ASSETS_ROOT / str(int(pid)) / "assets"


def angles_index_path(pid: int, eid: int) -> Path:
    return assets_dir(pid) / f"p{int(pid)}_scene{int(eid)}_angles.json"


def load_angles(pid: int, eid: int) -> dict:
    p = angles_index_path(pid, eid)
    if not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_angles(pid: int, eid: int, data: dict) -> dict:
    p = angles_index_path(pid, eid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return data


def angle_of(camera_angle: str) -> str:
    """把镜头卡里的 `camera_angle` 归到三空景之一。认不出来就按正面走。"""
    t = str(camera_angle or "").lower()
    if not t:
        return "front"
    if re.search(r"反打|reverse|背面|背后|过肩|over[- ]the[- ]shoulder|ots|back angle|"
                 r"from behind|背身|后侧", t):
        return "reverse"
    if re.search(r"45|侧|斜|three[- ]quarter|quarter|侧面|侧前|侧后|profile", t):
        return "left45"
    return "front"


# 【#365】空景里不能有"剧情道具"：P25 试剑台三张空景全在地上躺一把两米长剑。
# 根因是场景 `elements` 里写了 "a floating broken sword in the center"，空景直接继承
# 主视角提示词，于是把**手持/剧情道具**当成固定陈设画进了定标图 —— 定标图是给分镜
# 锁空间的底图，底图自带一把巨剑，后面 33 镜的环境参考就都错位了。
# 只摘"可移动的剧情道物"这一类；松树、山、石阶、栏杆、灯笼、烛台属于环境陈设，保留。
_PROP_SEG_RE = re.compile(
    r"\b(swords?|blades?|sab(?:re|er)|daggers?|knives|knife|spears?|halberds?|axes|"
    r"bows?|arrows?|jade (?:slip|tablet|pendant)|scrolls?|books?|letters?|envelopes?|"
    r"photographs?|photos?|portraits? photo|maps?|talismans?|amulets?|tokens?|"
    r"cups?|goblets?|bowls?|jars?|vases?|pouches?|bells?|mirrors?|fans?|masks?|"
    r"crowns?|hairpins?|necklaces?|rings?|bracelets?|pendants?)\b|"
    r"(剑|刀|匕首|长枪|戟|弓箭|玉佩|玉简|卷轴|书卷|信件|照片|地图|符|令牌|"
    r"杯|碗|坛|罐|香炉|铜镜|面具|珠钗|项链)", re.I)


def strip_prop_segments(prompt: str) -> str:
    """把提示词里"剧情道具"那一段整句摘掉（空景定标专用）。"""
    segs = [s.strip() for s in str(prompt or "").replace("；", ",").split(",")]
    keep = [s for s in segs if s and not _PROP_SEG_RE.search(s)]
    return ", ".join(keep)


def empty_plate_prompt(base: str, angle: str) -> str:
    """空景定标提示词：原场景提示词（摘掉剧情道具）+ 机位句 + 绝对无人句。"""
    a = angle if angle in _ANGLE_CLAUSE else "front"
    body = strip_prop_segments(str(base or "")).strip().rstrip(", ")
    return ", ".join(x for x in (body, _ANGLE_CLAUSE[a], _EMPTY_CLAUSE) if x)


def scene_angle_paths(db, eid: int) -> dict:
    """返回 {angle: path}，只保留真实存在的文件。"""
    try:
        sc = db.get(Scene, int(eid))
        if sc is None:
            return {}
        idx = load_angles(int(sc.project_id), int(eid))
        out = {}
        for a in ANGLES:
            p = str((idx.get(a) or {}).get("path") or "")
            if p and Path(p).is_file():
                out[a] = p
        return out
    except Exception:
        return {}


def pick_scene_angle(db, shot) -> str:
    """按本镜 `camera_angle` 取对应的空景定标；没有对应角度就回落到正面，再没有返回空。"""
    try:
        nm = str(getattr(shot, "scene_name", "") or "").strip()
        if not nm:
            return ""
        rows = db.query(Scene).filter(Scene.project_id == shot.project_id).all()
        hit = None
        for sc in rows:
            sn = str(getattr(sc, "name", "") or "").strip()
            if sn and (sn in nm or nm in sn):
                hit = sc
                break
        if hit is None:
            return ""
        paths = scene_angle_paths(db, hit.id)
        if not paths:
            return ""
        want = angle_of(getattr(shot, "camera_angle", "") or "")
        return paths.get(want) or paths.get("front") or ""
    except Exception:
        return ""


# ---------------------------------------------------------------- ② 稳走位：长镜头组

TAKE_CLAUSE = ("single continuous take, the camera keeps rolling and follows the subject "
               "through the space, camera moves instead of cutting, no cut, no scene change, "
               "the background stays the same room from first frame to last")

_SIZE_FAMILY = {"远": "wide", "全景": "wide", "中": "mid", "近": "mid", "特写": "close", "大特写": "close"}
_SIZE_ORDER = {"wide": 0, "mid": 1, "close": 2}
_GROUNDED_RE = re.compile(
    r"(撑地|伏地|躺|卧|跪|蹲|趴|蜷|弓着|坐地|坐在地上|瘫坐|滑坐|靠墙坐|席地|"
    r"lies on|lying|kneels?|crouch|sits? on the (floor|ground)|slumped|curled up)", re.I)


def _size_family(text: str) -> str:
    t = str(text or "")
    for k, v in _SIZE_FAMILY.items():
        if k in t:
            return v
    return ""


def _cast(shot) -> list[str]:
    try:
        raw = shot.characters_json or "[]"
        return [str(x).strip() for x in json.loads(raw) if str(x).strip()]
    except Exception:
        return []


def take_groups(shots: list, max_take_sec: float = 12.0) -> dict[int, dict]:
    """把相邻镜归成"长镜头组"：同场 + 人物集合相同 + 景别带相邻 + 累计时长不超上限。

    返回 {idx: {"take": n, "head": bool}}。head=True 表示这是这一组的第一个镜（要出首帧），
    其余是接力镜（起点可以直接用上一镜的末帧续写）。
    """
    out: dict[int, dict] = {}
    take, acc = 0, 0.0
    prev = None
    for s in shots:
        idx = int(getattr(s, "idx", 0) or 0)
        dur = float(getattr(s, "duration", 0) or 4)
        join = False
        if prev is not None:
            same_scene = (getattr(s, "scene_name", "") or "") == (getattr(prev, "scene_name", "") or "")
            c1, c2 = _cast(prev), _cast(s)
            same_cast = (sorted(c1) == sorted(c2)) if (c1 or c2) else True
            f1, f2 = _size_family(getattr(prev, "shot_size", "")), _size_family(getattr(s, "shot_size", ""))
            near = (not f1 or not f2) or abs(_SIZE_ORDER[f1] - _SIZE_ORDER[f2]) <= 1
            grounded = bool(_GROUNDED_RE.search(f"{getattr(s, 'subject_action', '') or ''} "
                                                f"{getattr(s, 'state', '') or ''}"))
            join = bool(same_scene and same_cast and near and not grounded
                        and (acc + dur) <= max_take_sec)
        if join:
            acc += dur
            out[idx] = {"take": take, "head": False}
        else:
            take += 1
            acc = dur
            out[idx] = {"take": take, "head": True}
        prev = s
    return out


# ---------------------------------------------------------------- ③ 零色偏：尾段接力

def _ffmpeg():
    from .voice_service import FFMPEG
    return str(FFMPEG)


def _run_ff(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run([_ffmpeg(), "-y", "-hide_banner", "-loglevel", "error"] + args,
                          capture_output=True, timeout=timeout)


def _probe_dur(p: Path) -> float:
    try:
        r = subprocess.run([_ffmpeg().replace("ffmpeg", "ffprobe"), "-v", "error",
                            "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(p)],
                           capture_output=True, timeout=60)
        return float((r.stdout or b"0").decode().strip() or 0)
    except Exception:
        return 0.0


def _sharpness(p: Path) -> float:
    """拉普拉斯方差：清晰度。同时把"几乎全黑/全白"的帧判死（淡出尾帧不能当续写起点）。"""
    try:
        import cv2
        img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if img is None:
            return -1.0
        mean = float(img.mean()) / 255.0
        if mean < 0.10 or mean > 0.94:
            return -1.0
        return float(cv2.Laplacian(img, cv2.CV_64F).var())
    except Exception:
        return -1.0


def tail_frames(video: str | Path, keep: int = 3, scan: int = 6,
                work: Path | None = None) -> list[Path]:
    """从视频**末尾**抽 scan 帧，按清晰度筛出 keep 张，按时间顺序返回。

    抽帧口径：从结尾往前 0.35s 之内（≈8 帧 @24fps），这样拿到的都是"这一段演完"的画面，
    不会把转场前的一两帧黑场算进来（黑场有专门的均值判据踢掉）。
    """
    src = Path(str(video or ""))
    if not src.is_file():
        return []
    out_dir = Path(work) if work else src.parent / f".tail_{int(time.time() * 1000)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    pattern = out_dir / "f_%02d.png"
    try:
        r = _run_ff(["-sseof", "-0.45", "-i", str(src), "-fps_mode", "passthrough",
                     "-q:v", "2", str(pattern)], timeout=180)
        frames = sorted(out_dir.glob("f_*.png"))
        if not frames and r.returncode != 0:
            return []
        scored = [(p, _sharpness(p)) for p in frames[:scan]]
        scored = [(p, s) for p, s in scored if s > 0]
        if not scored:
            return []
        best = max(s for _, s in scored)
        # 清晰度达到最好的 70% 就算"清晰帧"，再取其中**最靠后**的 keep 张
        # （越靠近结尾，和下一镜的接缝越连续）
        good = [p for p, s in scored if s >= best * 0.7]
        good = good[-keep:] if len(good) > keep else good
        return sorted(good)
    except Exception:
        return []
    finally:
        # 只有临时目录才清；调用方指定 work 时由调用方管理
        if work is None:
            for p in out_dir.glob("*"):
                p.unlink(missing_ok=True)
            try:
                out_dir.rmdir()
            except Exception:
                pass


def relay_start_frame(db, shot) -> tuple[str, dict]:
    """③ 续写起点：本镜能否直接用上一镜的末帧开拍（返回 (path, meta)）。"""
    try:
        prev = db.query(Shot).filter(Shot.episode_id == shot.episode_id,
                                     Shot.idx == shot.idx - 1).first()
        if prev is None:
            return "", {}
        if (getattr(prev, "scene_name", "") or "") != (getattr(shot, "scene_name", "") or ""):
            return "", {}
        c1, c2 = _cast(prev), _cast(shot)
        if (c1 or c2):
            if sorted(c1) != sorted(c2):
                return "", {}
        f1, f2 = _size_family(getattr(prev, "shot_size", "")), _size_family(getattr(shot, "shot_size", ""))
        if f1 and f2 and abs(_SIZE_ORDER[f1] - _SIZE_ORDER[f2]) > 1:
            return "", {}
        if (getattr(prev, "qc_status", "") or "") == "fail":
            return "", {}
        vp = str(getattr(prev, "video_path", "") or "")
        if not vp or not Path(vp).is_file():
            return "", {}
        groups = take_groups(db.query(Shot).filter(Shot.episode_id == shot.episode_id)
                             .order_by(Shot.idx).all())
        grp = groups.get(int(shot.idx or 0)) or {}
        frames = tail_frames(vp, keep=3, scan=6)
        if not frames:
            return "", {}
        pick = frames[-1]
        return str(pick), {"from": prev.idx, "prev_video": str(vp),
                           "take": grp.get("take"), "frames": [str(x) for x in frames]}
    except Exception:
        return "", {}


def color_lut(ref_frame: str | Path, clip_frame: str | Path,
              strength: float = 0.7) -> str:
    """按参考帧给 clip 算一条逐通道 `lutrgb` 式子（Reinhard 均值/方差对齐的线性近似）。

    返回可直接拼进 filter_complex 的 `lutrgb=...` 字符串；算不出来返回空串。
    只对齐**增益与偏置**（不动 gamma），因为 i2v 段与段之间跳的主要就是整体色温与亮度，
    动曲线容易把肤色/灯光形状改坏。
    """
    try:
        import cv2
        import numpy as np
        a = cv2.imread(str(ref_frame))        # 参考（上一镜末帧）
        b = cv2.imread(str(clip_frame))       # 当前（本镜首帧）
        if a is None or b is None:
            return ""
        expr = {"r": "", "g": "", "b": ""}
        names = {"r": 2, "g": 1, "b": 0}      # BGR
        for ch, ci in names.items():
            ma, sa = float(a[:, :, ci].mean()), float(a[:, :, ci].std() + 1e-6)
            mb, sb = float(b[:, :, ci].mean()), float(b[:, :, ci].std() + 1e-6)
            gain = 1.0 + (sa / sb - 1.0) * strength
            off = (ma - mb * gain) * strength
            gain = max(0.85, min(1.18, gain))
            off = max(-26.0, min(26.0, off))
            if abs(gain - 1.0) < 0.012 and abs(off) < 2.0:
                continue
            expr[ch] = f"clip(val*{gain:.4f}{off:+.2f}\\,0\\,255)"
        parts = [f"{k}='{v}'" for k, v in expr.items() if v]
        if not parts:
            return ""
        return "lutrgb=" + ":".join(parts)
    except Exception:
        return ""


def _frame_at(video: str | Path, t: float, out: Path) -> Path | None:
    src = Path(str(video or ""))
    if not src.is_file():
        return None
    try:
        r = _run_ff(["-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-frames:v", "1",
                     "-q:v", "2", str(out)], timeout=120)
        return out if out.is_file() else None
    except Exception:
        return None


def color_lut_for_clips(prev_clip: dict, cur_clip: dict, work: Path) -> str:
    """③ 段间接力：拿上一段的**末帧**当参考，给当前段算一条 LUT 式子。

    只在同一场（scene 相同）时算——跨场本来就是导演要的换光，抹平了反而假。
    """
    try:
        if not prev_clip or not cur_clip:
            return ""
        if str(prev_clip.get("scene") or "") != str(cur_clip.get("scene") or ""):
            return ""
        if str(prev_clip.get("kind") or "") != "video":
            return ""
        pin = float(prev_clip.get("in") or 0)
        pout = float(prev_clip.get("out") or 0)
        cin = float(cur_clip.get("in") or 0)
        a = _frame_at(prev_clip.get("src"), max(pin, pout - 0.12), work / "_cm_ref.png")
        b = _frame_at(cur_clip.get("src"), cin + 0.04, work / "_cm_cur.png")
        if not a or not b:
            return ""
        return color_lut(a, b, strength=0.7)
    except Exception:
        return ""


# ---------------------------------------------------------------- ④ 省成本：局部精修

def _feather_mask(size: tuple[int, int], box: tuple[int, int, int, int],
                  feather: int = 24):
    """框内 255、**只往框内羽化**的单通道遮罩。

    【#364 实测修】直接高斯模糊矩形会把 alpha 洇到框外（P24 s9 实测差集
    15.4%、框外还有零星像素被改），"只改 5%~8% 面积"这条验收就不成立。
    这里模糊后再乘一张硬框——边界处 alpha 从 0 起坡，框外恒为 0：
    贴回去之后**框外像素与原图逐位相同**。
    """
    from PIL import Image, ImageDraw, ImageFilter, ImageChops
    w, h = size
    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    d.rectangle(box, fill=255)
    if feather > 0:
        m = m.filter(ImageFilter.GaussianBlur(feather))
        hard = Image.new("L", (w, h), 0)
        ImageDraw.Draw(hard).rectangle(box, fill=255)
        m = ImageChops.multiply(m, hard)
    return m


async def retouch(db, task, params: dict) -> dict:
    """④ 局部精修：只重画框内的那一小块，其余像素原样保留。

    params:
      shot_id      必填
      target       "frame"（首帧，默认）| "plate"（合成图）
      box          [x0, y0, x1, y1]，**归一化 0~1**；省略则取画面中下部 5% 区域
      prompt       这一小块应该长什么样（英文最稳）
      denoise      默认 0.32（0.25~0.4 之间；再高就会把边框里的东西整个换掉）
      negative     可选
    """
    import random
    from PIL import Image
    from ..adapters.comfyui_adapter import ComfyUIAdapter
    from ..scheduler.queue import update_progress
    from ..scheduler.vram import pick_model
    from .shot_service import _write_meta_sidecar

    shot = db.get(Shot, int(params["shot_id"]))
    if shot is None:
        raise RuntimeError("镜头不存在")
    target = str(params.get("target") or "frame")
    src_path = (shot.first_frame_path if target == "frame" else shot.composite_path) or ""
    if not src_path or not Path(src_path).is_file():
        src_path = shot.first_frame_path or shot.composite_path or ""
    if not src_path or not Path(src_path).is_file():
        raise RuntimeError("这镜还没有可精修的图（先出首帧或合成图）")
    src = Path(src_path)
    im = Image.open(src).convert("RGB")
    W, H = im.size

    box = params.get("box") or []
    if isinstance(box, (list, tuple)) and len(box) == 4:
        x0, y0, x1, y1 = [float(x) for x in box]
    else:
        x0, y0, x1, y1 = 0.34, 0.46, 0.66, 0.72       # 默认画面中下 5% 面积
    x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))
    px0, py0, px1, py1 = int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H)

    # 上下文边距：只给框本身、不给周围上下文，模型会不知道自己在画什么；
    # 留 35% 边距既够它理解，又保证贴回的区域仍是很小一块。
    mx = max(24, int((px1 - px0) * 0.35))
    my = max(24, int((py1 - py0) * 0.35))
    cx0, cy0 = max(0, px0 - mx), max(0, py0 - my)
    cx1, cy1 = min(W, px1 + mx), min(H, py1 + my)
    crop = im.crop((cx0, cy0, cx1, cy1))
    cw, ch = crop.size
    # 缩到 16 的倍数、长边不超过 1024（8G 卡的安全区）
    scale = min(1.0, 1024.0 / max(cw, ch))
    tw = max(256, int(cw * scale) // 16 * 16)
    th = max(256, int(ch * scale) // 16 * 16)
    work = src.parent / f".rt_{shot.id}_{int(time.time())}"
    work.mkdir(parents=True, exist_ok=True)
    crop_path = work / "crop.png"
    crop.resize((tw, th), Image.LANCZOS).save(crop_path)

    prompt = str(params.get("prompt") or "").strip() or (
        "keep the same framing, same lighting, same colour, repair only the tiny defect, "
        "photoreal continuity, no text")
    neg = str(params.get("negative") or "").strip() or (
        "nsfw, lowres, text, watermark, jpeg artifacts, worst quality, blurry, deformed, "
        "extra limbs, extra fingers, duplicate objects")
    denoise = float(params.get("denoise") or 0.32)
    denoise = max(0.15, min(0.45, denoise))

    model_key, model = await pick_model("scene", "high", model_key="img_qwen_image",
                                        allowed_families=frozenset(("qwen_image",)))
    task.model_key = model_key
    comfy = ComfyUIAdapter()
    update_progress(db, task, 0.25, f"局部精修 s{shot.idx}：框内 {px1-px0}×{py1-py0}px，"
                                    f"denoise={denoise:.2f}")
    up = await comfy.upload_image(crop_path)
    wf = comfy.apply_overrides(comfy.load_template("char_qwen_img2img.json"), {
        "positive_text": prompt,
        "LoadImage.image": up,
        "ImageScale.width": tw, "ImageScale.height": th,
        "KSampler.seed": int(params.get("seed") or random.randint(0, 2**31 - 1)),
        "KSampler.denoise": denoise,
        "KSampler.steps": 20,
        "UNETLoader.unet_name": model["weight"],
    })
    out = await comfy.run(wf, filename_prefix=f"p{shot.project_id}_s{shot.idx}_rt",
                          save_root=work, timeout=600)
    if not out:
        raise RuntimeError("局部精修没有返回文件")
    patch = Image.open(out[0]).convert("RGB").resize((cw, ch), Image.LANCZOS)

    merged = im.copy()
    # 只把**框内**的补丁贴回去：框外的上下文像素一律用原图，避免"精修把周围也换了"
    inner_box = (px0 - cx0, py0 - cy0, px1 - cx0, py1 - cy0)
    mask = _feather_mask((cw, ch), inner_box, feather=max(8, int(min(cw, ch) * 0.06)))
    merged.paste(patch, (cx0, cy0), mask)

    save_root = Path(src).parent
    n = len(list(save_root.glob(f"p{shot.project_id}_s{shot.idx}_*_rt_*.png"))) + 1
    tag = "first" if target == "frame" else "comp"
    out_path = save_root / f"p{shot.project_id}_s{shot.idx}_{tag}_rt_{n:02d}_.png"
    merged.save(out_path)
    _write_meta_sidecar(out_path, {
        "shot_id": shot.id, "shot_idx": shot.idx, "kind": "local_retouch",
        "target": target, "source": str(src), "box_norm": [x0, y0, x1, y1],
        "box_px": [px0, py0, px1, py1], "crop_px": [cx0, cy0, cx1, cy1],
        "area_ratio": round((px1 - px0) * (py1 - py0) / float(W * H), 4),
        "denoise": denoise, "prompt": prompt, "model_key": model_key,
    })
    await comfy.free_memory()
    try:
        for p in work.glob("*"):
            p.unlink(missing_ok=True)
        work.rmdir()
    except Exception:
        pass
    update_progress(db, task, 0.95, f"局部精修落库：{out_path.name}")
    applied = False
    if params.get("apply", True):
        # 直接写回：首帧精修就换 first_frame_path，合成图精修就换 composite_path。
        # 旧图不删——`*_rt_*.png` 版本号自增，随时能翻回去对照。
        try:
            if target == "frame":
                shot.first_frame_path = str(out_path)
            else:
                shot.composite_path = str(out_path)
            from ..db import AssetImage as _AI
            db.add(_AI(project_id=shot.project_id,
                       kind="shot_frame" if target == "frame" else "shot_composite",
                       file_path=str(out_path), prompt=prompt,
                       meta_json=json.dumps({"shot_id": shot.id, "local_retouch": True,
                                             "target": target, "area_ratio":
                                             round((px1 - px0) * (py1 - py0) / float(W * H), 4),
                                             "denoise": denoise}, ensure_ascii=False)))
            db.commit()
            applied = True
        except Exception as e:
            db.rollback()
            print(f"[#364] 局部精修写回失败（产物仍在）：{e}", flush=True)
    return {"shot_id": shot.id, "path": str(out_path), "target": target,
            "area_ratio": round((px1 - px0) * (py1 - py0) / float(W * H), 4),
            "applied": applied, "model_key": model_key}


# ---------------------------------------------------------------- ⑤ 声画合一

NATIVE_MASTER_SEC = 5.0          # 每镜前 5 秒原生音轨按母带电平保留


def native_master_af(sec: float = NATIVE_MASTER_SEC, drop_db: float = -5.0) -> str:
    """ffmpeg 音量包络：前 sec 秒 0dB（母带），之后降到 drop_db，让位给 BGM/音效。"""
    k = 10 ** (drop_db / 20.0)
    return f"volume=volume='if(lt(t\\,{sec:.3f})\\,1.0\\,{k:.4f})':eval=frame"


def anchor_path(pid: int) -> Path:
    return ASSETS_ROOT / str(int(pid)) / "anchor_lexicon.json"


def _short(text: str, n: int = 220) -> str:
    s = " ".join(str(text or "").split())
    return s[:n]


def _seg_join(*parts, limit: int = 260) -> str:
    """按**逗号分句**拼锚点句：去重、去空、去 ", ,"，并且不把最后一个词切一半。

    【#365】原版用 `_short(..., 260)` 直接砍字符，P25 的空间锚点被切成
    "wind blowing dust ac"——半个单词进提示词，模型只会当成乱码。
    """
    segs: list[str] = []
    for p in parts:
        for s in str(p or "").replace("；", ",").split(","):
            s = " ".join(s.split())
            if s and s not in segs:
                segs.append(s)
    out: list[str] = []
    for s in segs:
        if len(", ".join(out + [s])) > limit:
            break
        out.append(s)
    return ", ".join(out)


# 角色板版式语汇：这些句子属于"设定板怎么排版"，一旦混进锚点，分镜里就会
# 长出拼版（P25 s1 合成图提示词里就带着 "character design sheet, side panels of
# outfit pieces, blank panels, no text, no labels"，模型于是把人物画成板子）。
_BOARD_LAYOUT_RE = re.compile(
    r"character design sheet|design sheet|turnaround sheet|side panels?|outfit pieces|"
    r"expression heads?|material close-?ups?|warm parchment|parchment background|"
    r"blank panels?|character sheet|model sheet|三视图|设定板", re.I)


def strip_board_layout(text: str) -> str:
    """摘掉"设定板版式"分句（角色锚点专用）。"""
    segs = [s.strip() for s in str(text or "").replace("；", ",").split(",")]
    keep = [s for s in segs if s and not _BOARD_LAYOUT_RE.search(s)]
    return ", ".join(keep)


def build_anchor_lexicon(db, project) -> dict:
    """从资产库抽一套**整集固定**的英文锚点词，落盘供每次组装提示词复用。

    只放"必须一模一样"的东西：风格锁、每个空间的固定陈设句、每个角色的固定外观句、
    关键道具的固定外观句。不放动作/情绪/机位——那些本来就该逐镜变。

    【#365】两条根因修复：
    ① 角色锚点原来直接取 `characters.base_prompt`（那是**角色设定板**的出图提示词，
       开头就是 "character design sheet, ... blank panels, no text, no labels"），
       于是每个镜头的提示词都在要求模型画拼版、并且把 "no text" 当名词画。现在改取
       槽位里的长相/发型/服装（identity / appearance / face / hair / clothing）。
    ② 空间锚点把场景 `elements` 原样搬进来，而 elements 里有剧情道具
       （试剑台： "a floating broken sword in the center"）→ 每个镜头都凭空多一把巨剑。
       现在先摘掉道具分句再加进来。
    """
    from ..db import Character, Prop
    from ..style_presets import style_lock_for
    pid = int(project.id)
    try:
        style = _seg_join(style_lock_for("shot", project.style_preset) or "", limit=320)
    except Exception:
        style = ""
    lx: dict = {"style": style, "space": {}, "characters": {}, "props": {},
                "updated": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        for sc in db.query(Scene).filter(Scene.project_id == pid).all():
            try:
                slots = json.loads(sc.prompt_json or "{}")
            except Exception:
                slots = {}
            elems = strip_prop_segments(str(slots.get("elements") or ""))
            body = _seg_join(slots.get("space"), elems, slots.get("material"),
                             slots.get("light"), limit=260)
            if body:
                lx["space"][str(sc.name)] = body
    except Exception:
        pass
    try:
        for ch in db.query(Character).filter(Character.project_id == pid).all():
            try:
                slots = json.loads(ch.prompt_json or "{}")
            except Exception:
                slots = {}
            body = _seg_join(*[slots.get(k) for k in
                               ("identity", "ethnicity", "appearance", "face", "hair",
                                "clothing")], limit=240)
            if not body:
                # 老数据没有槽位：退回去从 base_prompt 里摘掉版式句与"no text"补丁
                body = _seg_join(strip_board_layout(_strip_neg_sentences(
                    ch.base_prompt or ch.description or "")), limit=240)
            if body:
                lx["characters"][str(ch.name)] = body
    except Exception:
        pass
    try:
        for pr in db.query(Prop).filter(Prop.project_id == pid).all():
            try:
                slots = json.loads(pr.prompt_json or "{}")
            except Exception:
                slots = {}
            body = _seg_join(strip_board_layout(str(slots.get("subject")
                                                     or pr.description or "")), limit=200)
            if body:
                lx["props"][str(pr.name)] = body
    except Exception:
        pass
    p = anchor_path(pid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(lx, ensure_ascii=False, indent=1), encoding="utf-8")
    return lx


_NEG_SENT_RE = re.compile(r"(?:^|,)\s*(?:absolutely\s+)?(?:no|never|without|not)\s[^,]*", re.I)


def _strip_neg_sentences(text: str) -> str:
    """把 "no text, no labels, never X" 这类否定分句整段删掉（不属于外观描述）。"""
    segs = [s.strip() for s in str(text or "").replace("；", ",").split(",")]
    keep = [s for s in segs if s and not re.match(r"^(?:absolutely\s+)?(?:no|never|without|not)\b",
                                                  s, re.I)]
    return ", ".join(keep)


def anchor_lexicon(db, project) -> dict:
    """读词库；没有就现建一份（首次跑整集会建，之后复用同一份措辞）。"""
    p = anchor_path(int(project.id))
    if p.is_file():
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict) and d.get("characters") is not None:
                return d
        except Exception:
            pass
    return build_anchor_lexicon(db, project)


def anchor_clause(db, shot, kind: str = "plate") -> str:
    """取本镜要用的固定锚点句（风格 + 空间 + 在场人物 + 道具），整集同一套措辞。"""
    try:
        from ..db import Project
        project = db.get(Project, shot.project_id)
        if project is None:
            return ""
        lx = anchor_lexicon(db, project)
        bits = []
        if kind in ("plate", "frame") and lx.get("style"):
            bits.append(lx["style"])
        nm = str(getattr(shot, "scene_name", "") or "")
        for key, body in (lx.get("space") or {}).items():
            if key and (key in nm or nm in key):
                bits.append(body)
                break
        try:
            names = [str(x).strip() for x in json.loads(shot.characters_json or "[]")]
        except Exception:
            names = []
        for n in names[:2]:
            body = (lx.get("characters") or {}).get(n)
            if body:
                bits.append(body)
        try:
            pnames = [str(x.get("name") if isinstance(x, dict) else x).strip()
                      for x in json.loads(shot.props_json or "[]")]
        except Exception:
            pnames = []
        for n in pnames[:2]:
            body = (lx.get("props") or {}).get(n)
            if body:
                bits.append(body)
        return ", ".join(b for b in bits if b)
    except Exception:
        return ""