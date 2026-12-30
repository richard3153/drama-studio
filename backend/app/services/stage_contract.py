"""阶段交付契约（#414）——把「AI 漫剧工作流」12 个阶段的三段式落成可校验的东西。

来源：用户 2026-12-30 提供的 6 页工作流图（《荔枝的AI折腾日常 · AI漫剧工作流》01–12）。
每张卡片都是同一套三段式：

    给它什么   这一阶段开工前必须已经存在的东西
    它负责什么 这一阶段唯一该干的活（越界就是串阶段）
    最后拿到   这一阶段必须交出来的产物

以前的程序只有"阶段按钮"，点哪算哪：剧本没写完也能直接拆镜、资产没立绘也能出首帧，
出错之后只能回看图猜是哪一步缺料。这个模块把三段式变成可跑的判据：

  · `checks()`  逐阶段判"入口材料齐不齐、产物有没有、够不够量"
  · `measure()` 11/12 两个"审查"阶段要的量化指标：镜长分布、对白密度、状态覆盖率
  · `report()`  两者合成一份报告，`scripts/check_contract.py` 与
                `GET /api/projects/{pid}/contract` 共用

判据只读数据、不改任何东西，随时可以跑。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import Character, Episode, Project, Prop, Scene, Shot


# ---------------------------------------------------------------- 数据结构

@dataclass
class StageResult:
    """一个阶段的结论。`level` 三档：ok / warn（能往下走但有缺）/ block（缺入口材料）。"""
    no: str
    key: str
    title: str
    give: str
    duty: str
    deliver: str
    level: str = "block"
    detail: str = ""
    missing: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"no": self.no, "key": self.key, "title": self.title, "give": self.give,
                "duty": self.duty, "deliver": self.deliver, "level": self.level,
                "detail": self.detail, "missing": self.missing}


def _ok(s: StageResult, detail: str) -> StageResult:
    s.level, s.detail = "ok", detail
    return s


def _warn(s: StageResult, detail: str, missing: list[str] | None = None) -> StageResult:
    s.level, s.detail = "warn", detail
    s.missing = missing or []
    return s


def _block(s: StageResult, detail: str, missing: list[str] | None = None) -> StageResult:
    s.level, s.detail = "block", detail
    s.missing = missing or []
    return s


def _json(v, default):
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v or "")
    except Exception:
        return default


def _story_shots(db: Session, project_id: int) -> list[Shot]:
    """只取"剧作镜"。片头集数卡 / 片尾卡（`card_kind` 非空）是自动生成的固定卡片，
    没有景别运镜与视频提示词，算进缺料会把整张表常年刷成 warn。
    """
    shots = db.scalars(select(Shot).where(Shot.project_id == project_id)).all()
    return [x for x in shots if not (getattr(x, "card_kind", "") or "").strip()]


# ---------------------------------------------------------------- 12 个阶段

def _s01(db: Session, p: Project) -> StageResult:
    s = StageResult("01", "short-drama", "项目总入口：把创作组织起来",
                    "题材、画幅、创作目标和已有素材",
                    "初始化项目，选择后续技能，明确视觉方向",
                    "项目结构、创作设定和后续工作的入口")
    lack = [n for n, v in (("题材 genre", p.genre), ("画幅 aspect_ratio", p.aspect_ratio),
                           ("风格预设 style_preset", p.style_preset)) if not v]
    if lack:
        return _block(s, "创作设定没填全，后面的视觉方向无从谈起", lack)
    if not (p.description or "").strip():
        return _warn(s, "设定齐了，但没有一句话的项目说明/创作目标", ["创作目标 description"])
    return _ok(s, f"{p.genre} / {p.aspect_ratio} / {p.style_preset}")


def _s02(db: Session, p: Project) -> StageResult:
    s = StageResult("02", "short-drama-novel-analyze", "原著分析：先判断怎么改编",
                    "你拥有或获准改编的小说、故事原文",
                    "先抽样快评，再按需要分析章节和剧情单元",
                    "改编判断、剧情梳理与分集候选")
    eps = db.scalars(select(Episode).where(Episode.project_id == p.id)).all()
    if not eps:
        return _warn(s, "还没有任何分集；若有原著，先做抽样快评再定分集", ["原著/故事原文"])
    with_outline = [e for e in eps if (e.outline or "").strip()]
    if not with_outline:
        return _warn(s, f"已有 {len(eps)} 集骨架，但一集大纲都没写", ["分集大纲 outline"])
    return _ok(s, f"{len(with_outline)}/{len(eps)} 集有大纲（已具备改编判断的落点）")


def _s03(db: Session, p: Project) -> StageResult:
    s = StageResult("03", "short-drama-develop", "故事开发：把点子变分集方案",
                    "故事点子、梗概、改编材料或系列笔记",
                    "梳理人物目标、持续冲突和各集之间的衔接",
                    "创作简报、故事主线与分集规划")
    eps = db.scalars(select(Episode).where(Episode.project_id == p.id)).all()
    if not eps:
        return _block(s, "没有分集规划", ["分集 episodes"])
    with_outline = [e for e in eps if (e.outline or "").strip()]
    if len(with_outline) < len(eps):
        return _warn(s, f"{len(with_outline)}/{len(eps)} 集有大纲，其余还是空壳",
                     [f"第 {e.idx} 集大纲" for e in eps if not (e.outline or "").strip()][:5])
    # 衔接：每集大纲是否写了钩子/下一集指向（用"下一集/引出/留"这类词粗判）
    hook = [e for e in eps if any(k in (e.outline or "") for k in ("下一集", "引出", "悬念", "留"))]
    if len(hook) < max(1, len(eps) // 2):
        return _warn(s, f"大纲都有，但只有 {len(hook)} 集写了集间钩子", ["各集之间的衔接（钩子）"])
    return _ok(s, f"{len(eps)} 集全部有大纲，{len(hook)} 集写了钩子")


def _s04(db: Session, p: Project) -> StageResult:
    s = StageResult("04", "short-drama-write", "分集剧本：写出动作与台词",
                    "已定的故事方向、这一集的目标与情节",
                    "把当集冲突写成可拍的场景、动作和对白",
                    "单集剧本，供拆资产、分镜和审查使用")
    eps = db.scalars(select(Episode).where(Episode.project_id == p.id)).all()
    if not eps:
        return _block(s, "没有分集", ["分集"])
    done = [e for e in eps if (e.script_text or "").strip()]
    if not done:
        return _block(s, "一集剧本都没写", ["剧本 script_text"])
    if len(done) < len(eps):
        return _warn(s, f"{len(done)}/{len(eps)} 集有剧本",
                     [f"第 {e.idx} 集剧本" for e in eps if not (e.script_text or "").strip()][:5])
    return _ok(s, f"{len(done)} 集剧本齐全")


def _s05(db: Session, p: Project) -> StageResult:
    s = StageResult("05", "short-drama-assets", "资产设定：记录什么不变、什么变了",
                    "当前剧本、视觉方向和已有的角色设定",
                    "拆出人物、场景、道具，记录造型与状态",
                    "视觉设定文档，以及需要保持一致性的细节")
    chs = db.scalars(select(Character).where(Character.project_id == p.id)).all()
    scs = db.scalars(select(Scene).where(Scene.project_id == p.id)).all()
    prs = db.scalars(select(Prop).where(Prop.project_id == p.id)).all()
    if not chs:
        return _block(s, "没有任何角色资产", ["角色 characters"])
    if not scs:
        return _block(s, "没有任何场景资产", ["场景 scenes"])
    lack = []
    if not any(c.base_prompt for c in chs):
        lack.append("角色 base_prompt")
    if not any(x.anchor_path for x in scs):
        lack.append("场景锚图 anchor_path")
    tail = f"，道具 {len(prs)} 个" if prs else "，无道具"
    if lack:
        return _warn(s, f"角色 {len(chs)} / 场景 {len(scs)}{tail}，但设定不全", lack)
    return _ok(s, f"角色 {len(chs)} / 场景 {len(scs)}{tail}，设定与锚图齐")


def _s06(db: Session, p: Project) -> StageResult:
    s = StageResult("06", "short-drama-image-prompts", "图片提示词：把设定写成出图要求",
                    "已确认的视觉设定、画风和参考要求",
                    "为角色、场景、道具等编写图片提示词",
                    "图片提示词文档；实际出图另走生产环节")
    chs = db.scalars(select(Character).where(Character.project_id == p.id)).all()
    if not chs:
        return _block(s, "没有角色，无法写提示词", ["角色"])
    bare = [c.name for c in chs if not (_json(c.prompt_json, {}) or {})]
    if bare:
        return _warn(s, f"{len(bare)} 个角色只有 base_prompt、没有结构化槽位",
                     [f"{n} 的 prompt_json" for n in bare][:6])
    noprop = [x.name for x in db.scalars(select(Prop).where(Prop.project_id == p.id)).all()
              if not (_json(x.prompt_json, {}) or {})]
    if noprop:
        return _warn(s, "角色提示词齐了，有道具还没写提示词",
                     [f"{n} 的道具提示词" for n in noprop][:6])
    return _ok(s, f"{len(chs)} 个角色均有结构化提示词")


def _s07(db: Session, p: Project) -> StageResult:
    s = StageResult("07", "short-drama-storyboard", "分镜设计：把剧情落到每个镜头",
                    "当前剧本、视觉设定与目标画幅等要求",
                    "安排镜头起止、时长、景别、运镜和关键帧",
                    "分镜文档、关键帧提示词与参考图安排")
    shots = _story_shots(db, p.id)
    if not shots:
        return _block(s, "没有分镜", ["分镜 shots"])
    need = ("shot_size", "camera_angle", "camera_move", "duration",
            "subject_action", "composition")
    bad = [x for x in shots if any(not getattr(x, k, None) for k in need)]
    no_prompt = [x for x in shots if not (x.image_prompt or "").strip()]
    if bad:
        return _warn(s, f"{len(shots)} 镜，{len(bad)} 镜六字段没填全",
                     [f"s{x.idx} 缺景别/机位/运镜/时长/动作/构图" for x in bad][:6])
    if no_prompt:
        return _warn(s, f"{len(shots)} 镜字段齐，{len(no_prompt)} 镜没出关键帧提示词",
                     [f"s{x.idx} image_prompt" for x in no_prompt][:6])
    return _ok(s, f"{len(shots)} 镜，六字段与关键帧提示词齐全")


def _s08(db: Session, p: Project) -> StageResult:
    s = StageResult("08", "short-drama-video-prompts", "视频提示词：写清动作、运镜和声音",
                    "已定分镜、目标视频模型与参考图要求",
                    "逐镜描述动作、表演、摄影、声音与起止状态",
                    "可复制的视频提示词及逐镜参考图说明")
    shots = _story_shots(db, p.id)
    if not shots:
        return _block(s, "没有分镜", ["分镜"])
    no_vp = [x for x in shots if not (x.video_prompt or "").strip()]
    if no_vp:
        return _warn(s, f"{len(shots)} 镜里 {len(no_vp)} 镜没有视频提示词",
                     [f"s{x.idx} video_prompt" for x in no_vp][:6])
    no_sound = [x for x in shots if not (x.sfx or "").strip() and not (x.dialogue or "").strip()]
    if no_sound:
        return _warn(s, "视频提示词齐了，但这些镜既无台词也无音效（声音维度是空的）",
                     [f"s{x.idx} 声音" for x in no_sound][:6])
    return _ok(s, f"{len(shots)} 镜视频提示词与声音维度齐")


def _s09(db: Session, p: Project) -> StageResult:
    s = StageResult("09", "short-drama-produce", "素材生产：先看任务，再确认生成",
                    "已确认的提示词、参考素材与生成参数",
                    "展示任务预览，得到确认后调用生成服务",
                    "图片、视频、配音或音乐，以及生成记录")
    shots = _story_shots(db, p.id)
    if not shots:
        return _block(s, "没有分镜，无从生产", ["分镜"])
    got = [x for x in shots if x.first_frame_path and Path(x.first_frame_path).exists()]
    vids = [x for x in shots if x.video_path and Path(x.video_path).exists()]
    if not got:
        return _block(s, "一张首帧都还没生成", ["首帧 first_frame_path"])
    if len(got) < len(shots) or len(vids) < len(shots):
        return _warn(s, f"首帧 {len(got)}/{len(shots)}、视频 {len(vids)}/{len(shots)}",
                     [f"s{x.idx} 缺{'首帧' if x not in got else '视频'}" for x in shots][:6])
    return _ok(s, f"首帧与视频 {len(shots)}/{len(shots)} 全覆盖")


def _s10(db: Session, p: Project) -> StageResult:
    s = StageResult("10", "short-drama-edit", "剪辑成片：把已有镜头组织起来",
                    "已生成的镜头、剧本台词与剪辑要求",
                    "选择切点，安排镜序、字幕、声音与响度",
                    "剪辑单与成片；需 ffmpeg / ffprobe")
    shots = _story_shots(db, p.id)
    vids = [x for x in shots if x.video_path and Path(x.video_path).exists()]
    if not vids:
        return _block(s, "没有可用视频，剪不了", ["镜头视频"])
    eps = db.scalars(select(Episode).where(Episode.project_id == p.id)).all()
    done = [e for e in eps if (e.script_text or "").strip()]
    if len(vids) < len(shots):
        return _warn(s, f"可剪素材 {len(vids)}/{len(shots)} 镜，整集还串不起来",
                     ["缺镜头的视频"])
    return _ok(s, f"{len(vids)} 镜可剪，{len(done)} 集有台词底稿")


def _s11(db: Session, p: Project) -> StageResult:
    s = StageResult("11", "short-drama-breakdown", "对标拆解：看懂节奏与镜头安排",
                    "允许分析的参考视频、字幕和具体问题",
                    "测量镜长、对白密度等，与自己的作品对照",
                    "拆解报告、差距与可借鉴的做法")
    m = measure(db, p.id)
    if not m["shots"]:
        return _block(s, "没有分镜，量不出节奏", ["分镜"])
    return _warn(s, f"自有稿节奏：{m['shots']} 镜 / 均镜长 {m['avg_shot_s']}s / "
                    f"对白密度 {m['words_per_sec']} 字每秒（尚无参考片对照）",
                 ["参考片（用于对比）"])


def _s12(db: Session, p: Project) -> StageResult:
    s = StageResult("12", "short-drama-review", "内容审查：指出问题，再交回修改",
                    "要检查的剧本、设定、分镜、提示词或媒体",
                    "核对前后状态、引用与时长，给出修订意见",
                    "问题位置、审查结论和具体修订要求")
    shots = _story_shots(db, p.id)
    if not shots:
        return _block(s, "没有分镜可审", ["分镜"])
    passed = [x for x in shots if (x.qc_status or "") == "pass"]
    no_state = [x for x in shots if not (x.entry_state or "").strip()
                and not (x.exit_state or "").strip()]
    lack = []
    if no_state:
        lack.append(f"{len(no_state)} 镜没写起止状态 entry_state/exit_state")
    if len(passed) < len(shots):
        lack.append(f"{len(shots) - len(passed)} 镜未通过质检")
    if lack:
        return _warn(s, f"质检通过 {len(passed)}/{len(shots)}", lack)
    return _ok(s, f"{len(shots)} 镜全部通过质检")


_CHECKS: list[Callable[[Session, Project], StageResult]] = [
    _s01, _s02, _s03, _s04, _s05, _s06, _s07, _s08, _s09, _s10, _s11, _s12]


def checks(db: Session, project_id: int) -> list[StageResult]:
    p = db.get(Project, project_id)
    if not p:
        raise ValueError(f"项目 {project_id} 不存在")
    out: list[StageResult] = []
    for fn in _CHECKS:
        try:
            out.append(fn(db, p))
        except Exception as e:  # 单阶段炸了不影响其他阶段
            s = StageResult("?", fn.__name__, fn.__name__, "", "", "")
            out.append(_block(s, f"判据执行失败: {e}"))
    return out


# ---------------------------------------------------------------- 11/12 的量化

def measure(db: Session, project_id: int, episode_id: int | None = None) -> dict[str, Any]:
    """镜长分布 + 对白密度 —— 图上 11 号「测量镜长、对白密度」与 12 号「核对引用与时长」的量化底。
    """
    q = select(Shot).where(Shot.project_id == project_id)
    if episode_id:
        q = q.where(Shot.episode_id == episode_id)
    shots = db.scalars(q).all()
    if not shots:
        return {"shots": 0, "total_s": 0, "avg_shot_s": 0, "median_shot_s": 0,
                "min_shot_s": 0, "max_shot_s": 0, "dialogue_chars": 0,
                "words_per_sec": 0, "shot_len_hist": {}, "no_dialogue": 0,
                "duration_mismatch": []}
    durs = [float(x.duration or 0) for x in shots]
    total = round(sum(durs), 1)
    srt = sorted(durs)
    n = len(srt)
    med = srt[n // 2] if n % 2 else round((srt[n // 2 - 1] + srt[n // 2]) / 2, 2)
    chars = 0
    with_dlg = 0
    for x in shots:
        d = (x.dialogue or "").strip()
        if d:
            with_dlg += 1
            # 只统计说出口的字，去掉「角色（情绪）：」前缀
            body = d.split("：", 1)[-1] if "：" in d else d
            chars += len(body.replace(" ", ""))
    # 3 秒红线：无台词镜应为 3s（用户 2026-12-30 裁决）
    bad = [f"s{x.idx}={x.duration}s" for x in shots
           if not (x.dialogue or "").strip() and float(x.duration or 0) != 3.0]
    hist: dict[str, int] = {}
    for d in durs:
        k = "≤3s" if d <= 3 else "3–6s" if d <= 6 else "6–10s" if d <= 10 else ">10s"
        hist[k] = hist.get(k, 0) + 1
    return {"shots": n, "total_s": total,
            "avg_shot_s": round(total / n, 2), "median_shot_s": med,
            "min_shot_s": round(min(durs), 1), "max_shot_s": round(max(durs), 1),
            "dialogue_chars": chars, "words_per_sec": round(chars / total, 2) if total else 0,
            "shot_len_hist": hist, "no_dialogue": n - with_dlg,
            "duration_mismatch": bad[:20]}


def report(db: Session, project_id: int, episode_id: int | None = None) -> dict[str, Any]:
    stages = checks(db, project_id)
    counts = {"ok": 0, "warn": 0, "block": 0}
    for s in stages:
        counts[s.level] = counts.get(s.level, 0) + 1
    return {"project_id": project_id,
            "stages": [s.as_dict() for s in stages],
            "counts": counts,
            "measure": measure(db, project_id, episode_id)}
