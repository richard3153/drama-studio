"""剪辑工程（EDL）：成片侧的单一事实来源。

设计口径（#264 第 0 轮）：
- **只存元数据，不存像素**。clip 记的是「哪个源文件、用哪一段、多快、怎么和上一镜接」，
  渲染成什么由 edit_render 决定。这样界面怎么改都不会动到镜头产物，重渲染幂等。
- **EDL 与分镜解耦**：镜头重新出图/出视频只会让 clip 的 `src_ver` 变旧，不会静默替换，
  由界面列出「可升级」让用户点确认（用户 2026-12-15 拍板）。
- 落盘在 `data/projects/{pid}/edit/ep{eid}.json`，不进数据库：这类文档的写入频率高、
  结构还在长，走 JSON 文件比迁移列省事（与 canvas 文档同一思路）。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import select

from ..db import Shot
from . import voice_service as vs

EDIT_VERSION = 1
SPEED_MIN, SPEED_MAX = 0.25, 4.0
XFADE_MAX = 1.0
MIN_CLIP_SEC = 0.4          # 短于这个的入出区间等于空镜，直接抬到 0.4s


def edit_dir(pid: int) -> Path:
    d = vs._proj_dir(pid) / "edit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def edl_path(pid: int, eid: int) -> Path:
    return edit_dir(pid) / f"ep{eid}.json"


# ---------------------------------------------------------------- 构建

def _lines_of(pid: int, eid: int, shot) -> list[dict]:
    """台词行 + 对应配音文件名。配音没生成时 vo_dur 留空，渲染阶段会报缺文件。"""
    out = []
    for j, (who, _tone, text) in enumerate(vs._parse_lines(shot.dialogue or "")):
        out.append({
            "who": who, "text": text,
            "vo": f"p{pid}_e{eid}_s{shot.idx}_vo{j}.mp3",
        })
    return out


def _clip_from_shot(pid: int, eid: int, shot) -> dict | None:
    """一个镜头 → 一个 clip。素材优先级与 export_final 完全一致：
    有可用的视频就用视频，否则用首帧做静图段（时长取 shot.duration 兜底 3s）。

    【#297】视频比镜头时长短时**不再截断成更短的镜**，而是按 speed 慢放铺满——
    i2v 在 8G 卡上只跑 2s，镜位是 4s，截断会让整集节奏乱掉；慢放配合渲染端的
    光学插帧（minterpolate）出来是"顺滑慢镜"，比长度不够直接切更接近导演意图。
    """
    src = clip_kind = None
    dur_hint = 0.0
    speed = 1.0
    vp = (shot.video_path or "").strip()
    if vp and Path(vp).is_file() and Path(vp).stat().st_size > 1024:
        src, clip_kind = vp, "video"
        dur_hint = vs._ffprobe_duration(Path(vp))
        slot = float(shot.duration or 0) or dur_hint or 3.0
        if dur_hint > 0.3 and dur_hint < slot * 0.85:
            speed = max(0.35, round(dur_hint / slot, 3))
    else:
        fp = (shot.first_frame_path or "").strip()
        if fp and Path(fp).is_file():
            src, clip_kind = fp, "still"
            dur_hint = max(float(shot.duration or 0) or vs.SEG_STILL_DEFAULT, 1.0)
    if not src:
        return None
    return {
        "id": f"s{shot.idx}",
        "shot_idx": shot.idx,
        "shot_id": shot.id,
        "kind": clip_kind,
        # 【#369】集数卡（open/end/finale）：成片里按静帧段处理，且不加推拉——
        # 对着一行"第 3 集"做缓推，字边会先糊掉。
        "card": (getattr(shot, "card_kind", "") or ""),
        "src": src,
        "src_ver": Path(src).name,
        "in": 0.0,
        "out": round(dur_hint, 3),
        "src_dur": round(dur_hint, 3),   # 源文件总长：界面滑块的上界靠它，不靠 out（out 会被裁短）
        "speed": speed,
        "xfade": 0.0,          # 与上一镜的交叉淡化重叠时长；0 = 硬切
        "scene": shot.scene_name or "",
        "lines": _lines_of(pid, eid, shot),
    }


def build(db, pid: int, eid: int) -> dict:
    """从分镜重建 EDL（覆盖式）。用户在手改过的字段会被冲掉，所以界面只在「重置」时调。"""
    shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                       .order_by(Shot.idx)).all()
    clips = [c for c in (_clip_from_shot(pid, eid, s) for s in shots) if c]
    # 【#339】画布按项目画幅算，不再写死 544×960。P20 是 16:9 + 960 长边，成片渲染端
    # 本来就会按视频真实尺寸出 960×544，但剪辑页预览按 544×960 竖屏画框——
    # 页面上看到的是竖条、导出的却是横幕，两边对不上，用户没法在时间线上判断构图。
    canvas = {"w": 544, "h": 960}
    try:
        from ..db import Project
        p = db.get(Project, pid)
        asp = (getattr(p, "aspect_ratio", "") or "") if p else ""
        long_side = int(getattr(p, "h3_long_side", 0) or 0) if p else 0
        if asp:
            aw, ah = [int(x) for x in asp.replace("：", ":").split(":")]
            ls = long_side or 960
            canvas = {"w": int(round(ls * aw / max(aw, ah) / 2)) * 2,
                      "h": int(round(ls * ah / max(aw, ah) / 2)) * 2}
    except Exception:
        pass
    doc = {
        "version": EDIT_VERSION,
        "project_id": pid,
        "episode_id": eid,
        "canvas": canvas,
        "clips": clips,
        "subtitles": {"burn": True},
        "updated": datetime.now().isoformat(timespec="seconds"),
    }
    return normalize(doc, db=db, pid=pid)


# ---------------------------------------------------------------- 校验

def normalize(doc: dict, db=None, pid: int | None = None) -> dict:
    """把外部传进来的 EDL 收成可控范围：区间不出片、速度不越界、重叠不超过任一镜的一半。

    这里**不重算素材**（不探测文件），只做数值与结构校验——界面连续拖动时会被调用很多次，
    每次都 ffprobe 一遍会把交互拖垮。
    """
    pid = int(doc.get("project_id") or pid or 0)
    eid = int(doc.get("episode_id") or 0)
    clips_out = []
    for i, c in enumerate(doc.get("clips") or []):
        kind = "still" if c.get("kind") == "still" else "video"
        try:
            cin = max(0.0, float(c.get("in") or 0))
            cout = float(c.get("out") or 0)
        except (TypeError, ValueError):
            cin, cout = 0.0, 0.0
        if cout - cin < MIN_CLIP_SEC:
            cout = cin + MIN_CLIP_SEC
        try:
            speed = float(c.get("speed") or 1.0)
        except (TypeError, ValueError):
            speed = 1.0
        speed = max(SPEED_MIN, min(SPEED_MAX, speed))
        try:
            xf = float(c.get("xfade") or 0)
        except (TypeError, ValueError):
            xf = 0.0
        xf = max(0.0, min(XFADE_MAX, xf))
        if i == 0:
            xf = 0.0                       # 第一镜前面没有东西可交叉
        lines = []
        for ln in (c.get("lines") or []):
            text = str(ln.get("text") or "").strip()
            if not text:
                continue
            lines.append({"who": str(ln.get("who") or ""), "text": text,
                          "vo": str(ln.get("vo") or "")})
        try:
            src_dur = float(c.get("src_dur") or cout)
        except (TypeError, ValueError):
            src_dur = cout
        src_dur = max(src_dur, cout)
        clips_out.append({
            "id": str(c.get("id") or f"c{i + 1}"),
            # 【#369 真 bug】这里原来是 `int(c.get("shot_idx") or i+1)`——片头卡 idx=0 被
            # 当成"没给"，回落成 1，于是卡镜顶着第 1 镜的镜号：渲染端 shots.get(1) 拿到
            # 的是真第 1 镜（没有 card_kind），卡就不再被识别成卡，缓推照样加上去。
            # 0 是合法镜号，必须用"是不是 None"判，不能用真假值判。
            "shot_idx": (int(c["shot_idx"]) if c.get("shot_idx") not in (None, "") else i + 1),
            "shot_id": c.get("shot_id"),
            "kind": kind,
            # 【#369】卡镜标记必须原样穿过 normalize：渲染端靠它决定"这张图不要缓推"。
            # 漏掉一层的后果是卡镜被当成普通静帧镜头，对着一行"第 3 集"做缩放，
            # 字先糊再抖——查了半天以为是字体问题。
            "card": str(c.get("card") or ""),
            "src": str(c.get("src") or ""),
            "src_ver": str(c.get("src_ver") or Path(str(c.get("src") or "")).name),
            "in": round(cin, 3),
            "out": round(cout, 3),
            "src_dur": round(src_dur, 3),
            "speed": round(speed, 3),
            "xfade": round(xf, 3),
            "scene": str(c.get("scene") or ""),
            "lines": lines,
        })
    # 第二镜起，重叠不能吃掉整段：夹到相邻两镜较短时长的一半以内
    for i in range(1, len(clips_out)):
        a, b = clips_out[i - 1], clips_out[i]
        da = (a["out"] - a["in"]) / a["speed"]
        db_ = (b["out"] - b["in"]) / b["speed"]
        clips_out[i]["xfade"] = round(min(clips_out[i]["xfade"], da * 0.5, db_ * 0.5), 3)
    doc["clips"] = clips_out
    # 【#393】时间线标记（借 Premiere 的 marker 概念）：导演/审片在时间线上打点写一句话，
    # 导出 FCPXML 时落成 PR 里的标记。存进 EDL 而不是另开表：标记是"这条时间线的批注"，
    # 和入出点、速度同源；剪辑工程被重置时一起重来也符合直觉。
    mk = []
    for m in (doc.get("markers") or []):
        if not isinstance(m, dict):
            continue
        label = str(m.get("label") or "").strip()
        if not label:
            continue
        try:
            mt = max(0.0, float(m.get("t") or 0))
        except (TypeError, ValueError):
            mt = 0.0
        mk.append({"t": round(mt, 3), "label": label[:80],
                   "kind": str(m.get("kind") or "note")[:16]})
    mk.sort(key=lambda x: x["t"])
    doc["markers"] = mk[:200]        # 200 条上限：这是批注，不是数据库
    doc["version"] = EDIT_VERSION
    doc.setdefault("subtitles", {"burn": True})
    doc["project_id"] = pid
    doc["episode_id"] = eid
    return doc


# ---------------------------------------------------------------- 读写

def load(db, pid: int, eid: int) -> dict:
    """读 EDL；没有就按分镜建一份并落盘（首次进成片页不必先点「重置」）。"""
    p = edl_path(pid, eid)
    if p.is_file():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if (doc.get("clips") or []) and doc.get("version") == EDIT_VERSION:
                return normalize(doc, db=db, pid=pid)
        except Exception as e:
            print(f"[#264] EDL 读取失败，按分镜重建：{e}", flush=True)
    doc = build(db, pid, eid)
    save(pid, eid, doc)
    return doc


def save(pid: int, eid: int, doc: dict) -> dict:
    doc = normalize(doc, pid=pid)
    doc["updated"] = datetime.now().isoformat(timespec="seconds")
    p = edl_path(pid, eid)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)                        # 原子替换，避免界面读到半截 JSON
    return doc


def timeline(doc: dict) -> list[dict]:
    """算每个 clip 在成片时间轴上的起点/时长（重叠会被扣掉）。渲染与界面预览共用这一份算法。"""
    out, cur = [], 0.0
    for i, c in enumerate(doc.get("clips") or []):
        dur = max(0.05, (float(c["out"]) - float(c["in"])) / float(c["speed"]))
        xf = float(c.get("xfade") or 0) if i else 0.0
        start = max(0.0, cur - xf)
        out.append({**c, "start": round(start, 3), "dur": round(dur, 3),
                    "end": round(start + dur, 3)})
        cur = start + dur
    return out


def upgrade_report(db, pid: int, eid: int) -> list[dict]:
    """列出「镜头产物已更新、但 EDL 还指着旧文件」的 clip，供界面点确认后逐个升级。

    【为什么不自动替换】用户 2026-12-15 明确要「列出来点确认」——自动替换会让成片
    在无人察觉的情况下变样，出问题时分不清是模型变了还是剪辑工程被人动过。

    【#299】补一类以前完全查不出来的升级：**静图段 → 视频段**。上一版 `want` 按
    clip 自己的 kind 去挑文件（still 只比首帧），所以 33 镜补出了 i2v 视频之后，
    升级报告一条都不报，渲染照旧用静图铺满（`motion:{video:1,still:33}`）——
    用户看到的就是"图片没动起来"。
    """
    doc = load(db, pid, eid)
    shots = {s.idx: s for s in db.scalars(
        select(Shot).where(Shot.episode_id == eid)).all()}
    out = []
    for i, c in enumerate(doc.get("clips") or []):
        s = shots.get(c["shot_idx"])
        if not s:
            continue
        kind = "video" if c.get("kind") != "still" else "still"
        vp = (s.video_path or "").strip()
        fp = (s.first_frame_path or "").strip()
        # 静图段：镜头已经有视频了，就提议升成视频段（这就是"真的动起来"）
        if kind == "still" and vp and Path(vp).is_file() and Path(vp).stat().st_size > 1024:
            want, to_kind = vp, "video"
        else:
            want = vp if kind == "video" else fp
            to_kind = kind
        if not want or not Path(want).is_file():
            continue
        cur_ver = c.get("src_ver") or Path(c.get("src") or "").name
        if Path(want).name != cur_ver or to_kind != c.get("kind"):
            out.append({"clip_id": c["id"], "clip_index": i, "shot_idx": c["shot_idx"],
                        "old": cur_ver, "new": Path(want).name, "path": want,
                        "kind": c.get("kind"), "to_kind": to_kind})
    return out