"""集数卡（片头卡 / 片尾卡）——把"第几集""未完待续/全剧终"做成**真分镜**。

【为什么做成镜头而不是成片特效】
成片特效层（`edit_fx.build_cards`）早就能在拼接前后各贴一张卡，但那张卡：
① 只在渲染那一刻存在，分镜页看不到、改不了、时间轴上也没有它；
② 文案只认 `next_hint` 手填，判不出"这一集是不是最后一集"，永远写「本集完」，
   既不敢写「未完待续」也不敢写「全剧终」——而平台审片和观众体感恰恰认这两个词；
③ 与配音/字幕/环境音的对位是"事后整体后移 offset"，卡片改时长就要重算。
所以这里落成两条真正的 `shots` 记录（idx=0 / max+1），卡面由程序画（PIL，不过模型、
不占显存、0.1 秒一张），首帧即卡面，随 EDL 一起进成片：时间轴、字幕、混音全部自动对齐。

【为什么不走 T2I】
卡面要的是**确定的中文文字**（剧名/第 N 集/集标题/未完待续）。扩散模型写中文必糊成
伪汉字（本程序 §伪字 判据就是为这个设的），所以卡面一律程序绘制，禁止送模型。
`shot_service.generate_shot_frame` 对卡镜直接拒绝，就是为了不让"顺手重出首帧"把
一个印刷级卡面换成一张糊字图。

【文案口径】
- 片头：剧名 / 第 N 集 / 本集标题（有则写）/ 共 M 集（M>1 时）
- 片尾：非末集 →「未完待续」+「下集 · 第 N+1 集（标题）」；末集 →「全剧终」+ 剧名 + 共 M 集
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..aspect import frame_dims

# 卡片时长（秒）：片头 1s（#426 起：前 3 秒要留给钩子镜，卡只当一个气口）、
# 片尾 3s 够读完"未完待续"。都可在项目级覆盖。
OPEN_SEC = 1
END_SEC = 3

KIND_OPEN = "open"       # 片头：集数卡
KIND_CONT = "end"        # 片尾：未完待续
KIND_FINALE = "finale"   # 片尾：全剧终（本剧最后一集）

CARD_KINDS = (KIND_OPEN, KIND_CONT, KIND_FINALE)

_LABEL = {KIND_OPEN: "片头卡", KIND_CONT: "未完待续", KIND_FINALE: "全剧终"}


def label(kind: str) -> str:
    return _LABEL.get(kind or "", "")


# ---------------------------------------------------------------- 画卡

def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    cands = ([r"C:\Windows\Fonts\msyhbd.ttc", r"C:\Windows\Fonts\msyh.ttc"]
             if bold else [r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc"])
    for p in cands:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    try:  # 非 Windows：Noto CJK 兜底
        for p in ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                  "/System/Library/Fonts/PingFang.ttc"):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    except Exception:
        pass
    return ImageFont.load_default()


def _text_w(dr, text: str, font) -> float:
    try:
        return dr.textlength(text, font=font)
    except Exception:
        return len(text) * getattr(font, "size", 12) * 0.6


def _wrap(dr, text: str, font, max_w: float) -> list[str]:
    """按像素宽折行（中文按字断，英文按空格断）。"""
    text = (text or "").strip()
    if not text:
        return []
    if _text_w(dr, text, font) <= max_w:
        return [text]
    lines, cur = [], ""
    for ch in text:
        if _text_w(dr, cur + ch, font) > max_w and cur:
            lines.append(cur)
            cur = ch
        else:
            cur += ch
    if cur:
        lines.append(cur)
    return lines


def _tracked(dr, x: float, y: float, text: str, font, fill, track: float = 0.0):
    """带字距的居中文字（剧名这类"要呼吸感"的行用）。返回总宽。"""
    if track <= 0:
        w = _text_w(dr, text, font)
        dr.text((x, y), text, font=font, fill=fill)
        return w
    w = sum(_text_w(dr, c, font) + track for c in text) - track
    cx = x
    for c in text:
        dr.text((cx, y), c, font=font, fill=fill)
        cx += _text_w(dr, c, font) + track
    return w


def _bg(w: int, h: int, top=(12, 14, 19), bottom=(3, 4, 7)):
    """深墨底：纵向渐变 + 中心柔光 + 椭圆暗角。

    【踩过的坑】第一版暗角是用 26 圈同色矩形描边叠出来的，缩略图和全屏看都像
    给卡面套了一个"画框"，一眼是 bug 而不是"深色底"。改成椭圆蒙版 + 高斯模糊。
    """
    from PIL import Image, ImageDraw, ImageFilter
    im = Image.new("RGB", (w, h), top)
    dr = ImageDraw.Draw(im)
    for y in range(h):
        t = y / max(1, h - 1)
        t = t * t * (3 - 2 * t)          # smoothstep：上下压得更深，中间留一点透
        dr.line([(0, y), (w, y)],
                fill=(int(top[0] + (bottom[0] - top[0]) * t),
                      int(top[1] + (bottom[1] - top[1]) * t),
                      int(top[2] + (bottom[2] - top[2]) * t)))
    # 中心柔光（给文字垫一层极淡的光台）
    glow = Image.new("L", (w, h), 0)
    ImageDraw.Draw(glow).ellipse([w * 0.06, h * 0.26, w * 0.94, h * 0.74], fill=30)
    glow = glow.filter(ImageFilter.GaussianBlur(max(10, w // 18)))
    im = Image.composite(Image.new("RGB", (w, h), (33, 29, 25)), im, glow)
    # 椭圆暗角：边缘压到 45%，中间不压
    vig = Image.new("L", (w, h), 255)
    ImageDraw.Draw(vig).ellipse([-w * 0.18, -h * 0.12, w * 1.18, h * 1.12], fill=0)
    vig = vig.filter(ImageFilter.GaussianBlur(max(12, w // 12)))
    dark = im.point(lambda v: int(v * 0.45))
    return Image.composite(dark, im, vig)


def render_png(path: Path, w: int, h: int, *, title_line: str, big: str,
               sub: str = "", foot: str = "", accent=(196, 160, 92)):
    """画一张卡面并落盘。版式：剧名（上）→ 大字（中）→ 副题（下）→ 细线 → 脚注。

    文字全部居中；所有尺寸按画面高度取比例，换画幅不会错位。
    """
    from PIL import ImageDraw
    im = _bg(w, h)
    dr = ImageDraw.Draw(im)
    ivory = (240, 235, 226)
    dim = (150, 146, 138)

    y = h * 0.15
    if title_line:
        f = _font(max(14, int(h * 0.026)), bold=False)
        tw = sum(_text_w(dr, c, f) + h * 0.006 for c in title_line) - h * 0.006
        _tracked(dr, (w - tw) / 2, y, title_line, f, dim, track=h * 0.006)

    # 大字（第 N 集 / 未完待续 / 全剧终）
    fbig = _font(max(28, int(h * 0.072)), bold=True)
    bw = _text_w(dr, big, fbig)
    dr.text(((w - bw) / 2, h * 0.42), big, font=fbig, fill=ivory)

    ysub = h * 0.42 + int(h * 0.072) * 1.45
    if sub:
        fsub = _font(max(13, int(h * 0.028)), bold=False)
        for ln in _wrap(dr, sub, fsub, w * 0.78)[:2]:
            tw = _text_w(dr, ln, fsub)
            dr.text(((w - tw) / 2, ysub), ln, font=fsub, fill=(214, 208, 198))
            ysub += int(h * 0.028) * 1.6

    # 细金线：压在文字块下方，把"卡面"与"画面"区分开
    ly = ysub + h * 0.035
    dr.rectangle([w * 0.42, ly, w * 0.58, ly + max(1, h * 0.0018)], fill=accent)

    if foot:
        ffoot = _font(max(11, int(h * 0.019)), bold=False)
        tw = _text_w(dr, foot, ffoot)
        dr.text(((w - tw) / 2, h * 0.86), foot, font=ffoot, fill=(120, 116, 108))

    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, optimize=True)
    return path


# ---------------------------------------------------------------- 文案

def _cn_count(n: int) -> str:
    return f"{n} 集" if n else ""


def _hook_line(shot) -> str:
    """【#426】片尾钩子句：只从**本集已有的文字**里取一句悬念，不另编剧情。

    优先末镜台词（观众刚听到的那句最勾人），没有台词就取末镜的可见动作；
    截到 18 字并补省略号，做成"未完待续 + 你刚才看到的最后一件事"。
    """
    if shot is None:
        return ""
    dlg = (getattr(shot, "dialogue", "") or "").strip()
    src = ""
    if dlg:
        # 台词可能是"林霄：你也想来试试？" 形式，去掉说话人前缀
        for sep in ("：", ":"):
            if sep in dlg:
                dlg = dlg.split(sep, 1)[1]
                break
        src = dlg
    if not src:
        src = (getattr(shot, "subject_action", "") or "").strip()
    src = src.strip().strip("。！？…，, ")
    if not src:
        return ""
    if len(src) > 18:
        cut = max(src.rfind("，", 0, 18), src.rfind("；", 0, 18), src.rfind(" ", 0, 18))
        src = src[:cut] if cut >= 8 else src[:18]
    return src + "……"


def plan_text(project, episode, *, is_last: bool, total_eps: int,
              next_episode=None, open_sec: int = OPEN_SEC,
              end_sec: int = END_SEC, hook_line: str = "") -> dict:
    """按项目/剧集算出两张卡的全部文案（纯函数，便于自检与前端预览）。"""
    name = (getattr(project, "name", "") or "").strip() or "未命名项目"
    idx = int(getattr(episode, "idx", 0) or 0)
    etitle = (getattr(episode, "title", "") or "").strip()
    total = max(int(total_eps or 0), idx)
    foot = f"共 {total} 集" if total > 1 else ""
    head = {
        "kind": KIND_OPEN,
        "title_line": name,
        "big": f"第 {idx} 集",
        "sub": etitle,
        "foot": foot,
        "sec": open_sec,
    }
    if is_last:
        tail = {
            "kind": KIND_FINALE,
            "title_line": name,
            "big": "全剧终",
            "sub": "",
            "foot": f"共 {total} 集 · 感谢观看" if total > 1 else "感谢观看",
            "sec": end_sec,
        }
    else:
        nxt = f"第 {idx + 1} 集"
        if next_episode is not None and (getattr(next_episode, "title", "") or "").strip():
            nxt = f"第 {idx + 1} 集 · {next_episode.title.strip()}"
        tail = {
            "kind": KIND_CONT,
            "title_line": name,
            "big": "未完待续",
            "sub": f"下集 · {nxt}",
            # 【#426】片尾钩子句：附件步骤五要求"结尾留钩子"，旧版只有"未完待续"，
            # 观众没有"必须看下一集"的理由。这里用末镜原句当钩子，不编新剧情。
            "foot": (hook_line or ""),
            "sec": end_sec,
        }
    return {"open": head, "end": tail}


def _card_path(project_id: int, episode_id: int, kind: str,
               text: dict, w: int, h: int) -> Path:
    """卡面文件名带内容指纹：文案/画幅/时长一变就出新文件，旧的自动不再被引用。"""
    from ..config import ASSETS_ROOT
    sig = "|".join([str(kind), text.get("title_line", ""), text.get("big", ""),
                    text.get("sub", ""), text.get("foot", ""), str(w), str(h)])
    tag = hashlib.md5(sig.encode("utf-8")).hexdigest()[:10]
    d = ASSETS_ROOT / str(project_id) / "shots"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"p{project_id}_e{episode_id}_{kind}_card_{tag}.png"


# ---------------------------------------------------------------- 落库



def ensure(db, episode_id: int, force: bool = False) -> dict:
    """给一集补齐片头/片尾卡（幂等）。返回 {"open": {...}, "end": {...}} 或 {}。

    - 本集还没有任何镜头（未拆解）→ 不动，返回 {}；
    - 已有卡且文案/文件都没变 → 只校正时长与文案，不重画；
    - force=True → 卡面重画（改了剧名/集名/集数之后用）。
    """
    from sqlalchemy import select
    from ..db import Episode, Project, Shot

    ep = db.get(Episode, episode_id)
    if not ep:
        return {}
    proj = db.get(Project, ep.project_id)
    if not proj:
        return {}
    real = db.scalars(select(Shot).where(Shot.episode_id == episode_id)).all()
    body = [s for s in real if not (getattr(s, "card_kind", "") or "")]
    body.sort(key=lambda s: int(s.idx or 0))   # 末镜钩子句取 idx 最大的正片镜
    if not body:
        return {}

    eps = db.scalars(select(Episode).where(Episode.project_id == proj.id)
                     .order_by(Episode.idx)).all()
    last_idx = max([int(e.idx or 0) for e in eps] or [int(ep.idx or 0)])
    is_last = int(ep.idx or 0) >= last_idx
    next_ep = next((e for e in eps if int(e.idx or 0) == int(ep.idx or 0) + 1), None)

    text = plan_text(proj, ep, is_last=is_last, total_eps=last_idx, next_episode=next_ep,
                     hook_line="" if is_last else _hook_line(body[-1]))
    aspect = (getattr(proj, "aspect_ratio", "") or "9:16")
    w, h = frame_dims(aspect)
    tail_idx = max([int(s.idx or 0) for s in body] or [0]) + 1

    out = {}
    for kind, idx, scene_name in ((KIND_OPEN, 0, "片头 · 集数卡"),
                                  (text["end"]["kind"], tail_idx, "片尾 · " + text["end"]["big"])):
        t = text["open"] if kind == KIND_OPEN else text["end"]
        png = _card_path(proj.id, ep.id, kind, t, w, h)
        if force or not png.is_file():
            try:
                render_png(png, w, h, title_line=t["title_line"], big=t["big"],
                           sub=t["sub"], foot=t["foot"],
                           accent=(196, 160, 92) if kind != KIND_FINALE else (208, 176, 104))
            except Exception as e:
                print(f"[#369] 卡面绘制失败 e{ep.id} {kind}: {e}", flush=True)
                continue
        # 同一个 idx 上若挂着上一版卡（比如上一集不是末集、这集变成末集），先清掉
        old = next((s for s in real if int(s.idx or 0) == idx and getattr(s, "card_kind", "")
                    and getattr(s, "card_kind") != kind), None)
        if old is not None:
            db.delete(old)
            db.flush()

        row = next((s for s in real if int(s.idx or 0) == idx
                    and getattr(s, "card_kind", "") == kind), None)
        if row is None:
            row = Shot(project_id=proj.id, episode_id=ep.id, idx=idx)
            db.add(row)
        row.project_id = proj.id
        row.card_kind = kind
        row.scene_no = "0" if kind == KIND_OPEN else "99"
        row.scene_name = scene_name
        row.int_ext = ""
        row.tod = ""
        row.duration = int(t["sec"])
        row.shot_size = "全景"
        row.camera_move = "固定"
        row.camera_speed = "slow"
        row.task = "transition"
        row.beat = ""
        row.state = ""
        row.transition_in = "" if kind == KIND_OPEN else "dissolve"
        # 卡面是程序画的印刷体，不参与任何画面生成/质检/特效叠加
        row.fx_off = "all"
        row.image_prompt = (f"程序绘制卡面：{t['title_line']} / {t['big']}"
                            f"{(' / ' + t['sub']) if t['sub'] else ''}"
                            f"{(' / ' + t['foot']) if t['foot'] else ''}")
        row.video_prompt = ""
        row.end_frame_prompt = ""
        row.key_frame_prompt = ""
        row.characters_json = "[]"
        row.props_json = "[]"
        row.dialogue = ""
        row.sfx = ""
        row.needs_end_frame = 0
        row.first_frame_path = str(png)
        row.video_path = ""
        row.composite_path = ""
        row.status = "first_ready"
        row.qc_status = "pass"
        row.qc_note = "程序绘制卡面（不经过模型），无需质检"
        row.qc_json = "{}"
        out["open" if kind == KIND_OPEN else "end"] = {
            "shot_id": row.id, "idx": idx, "kind": kind, "path": str(png),
            "big": t["big"], "sub": t["sub"], "sec": int(t["sec"]),
        }
    db.commit()
    return out


def ensure_project(db, project_id: int, force: bool = False) -> dict:
    """整项目补齐（每集各两张）。返回 {episode_idx: 结果}。"""
    from sqlalchemy import select
    from ..db import Episode
    eps = db.scalars(select(Episode).where(Episode.project_id == project_id)
                     .order_by(Episode.idx)).all()
    out = {}
    for e in eps:
        try:
            r = ensure(db, e.id, force=force)
            if r:
                out[e.idx] = r
        except Exception as ex:
            print(f"[#369] e{e.id} 卡片补齐失败：{type(ex).__name__} {ex}", flush=True)
    return out


def ensure_all(db) -> int:
    """启动扫描：给所有已拆解的剧集补卡（幂等、纯 CPU、单集 <0.2s）。返回补齐集数。"""
    from sqlalchemy import select
    from ..db import Shot
    eids = db.scalars(select(Shot.episode_id).distinct()).all()
    n = 0
    for eid in eids:
        try:
            # 全部是卡、没有正文镜头（已拆空的集）→ ensure 内部会返回 {}
            if ensure(db, int(eid)):
                n += 1
        except Exception as e:
            print(f"[#369] 启动补卡跳过 e{eid}：{type(e).__name__} {e}", flush=True)
    return n