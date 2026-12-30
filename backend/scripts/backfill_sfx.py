"""给某一集的镜头补 `sfx`（只补空、绝不覆盖已有内容）。

为什么单独一个脚本：`sfx` 是 #408 才被当回事的字段，之前的拆镜几乎整集不写
（P45 ep1 实测 27/27 全空）。重拆整集会连带打乱已有首帧/视频的对应关系，
所以走**逐镜补字段**这条路：只改 `shots.sfx` 一列。

三种来源，写进同一个字段：
  1. 主路：本地 LLM（Ollama）**一镜一问**写「环境音效 + 动作音效」两段；
  2. 半兜底：模型只给出一半（常见）→ 缺的那一半按关键词表补齐，格式永远合规；
  3. 全兜底：LLM 不可用 / 输出不可解析 → 两段都查表（零 LLM，宁可朴素也不留空）。

用法：
    .venv\\Scripts\\python.exe scripts\\backfill_sfx.py 65 --dry     # 只看会写什么
    .venv\\Scripts\\python.exe scripts\\backfill_sfx.py 65           # 真写库
    .venv\\Scripts\\python.exe scripts\\backfill_sfx.py 65 --no-llm  # 只走兜底表
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import create_engine, select                    # noqa: E402
from sqlalchemy.orm import Session                             # noqa: E402

from app.adapters.ollama_adapter import OllamaAdapter, effective_model  # noqa: E402
from app.db import Scene, Shot                                 # noqa: E402

DB = "sqlite:///" + os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "data", "drama_studio.sqlite3")

MAX_LEN = 70                    # 一条 sfx 的字数上限（分镜卡一行能看完）

SYSTEM = (
    "你是短剧的拟音师。为给定的一镜写音效，只输出一个 JSON 对象，不要解释、不要代码块。\n"
    "格式：{\"sfx\": \"环境音效：<空间里的声音>；动作音效：<人物或物件动作的声音>\"}\n"
    "硬要求：\n"
    "1. 两段都要有，顺序固定：「环境音效：」在前，「动作音效：」在后，用中文分号隔开；\n"
    "2. 每条 3~14 个汉字，顿号分隔 1~3 个具体声源（如 海浪拍岸、碎石滚动、衣料摩擦、剑刃破风、符纸燃烧）；\n"
    "3. 只写画面里真实存在的声音：不写台词内容、不写 BGM/音乐、不写情绪词（紧张、压抑、震撼都不行）；\n"
    "4. 没有人物动作的空镜，「动作音效：」写 无。"
)

# 兜底查表：关键词 → 声音。顺序有意义（先命中先用）。
_AMB = [
    (("海", "潮", "浪", "滩", "礁", "岸", "港", "渡"), "海浪拍岸、潮水退涌"),
    (("雨", "湿", "水汽", "檐"), "雨声绵密、檐下滴水"),
    (("崖", "山", "林", "谷", "旷野", "荒"), "山风过石、草木窸窣"),
    (("雾", "夜", "月"), "夜风低回、虫声稀疏"),
    (("殿", "屋", "室", "房", "阁", "堂", "牢", "塔", "楼", "庙"), "室内回声、木梁轻响"),
    (("火", "灯", "烛", "炉", "焰"), "灯芯爆响、火苗舔舐"),
    (("街", "市", "集", "巷", "渡口"), "远处人声隐约、杂物轻碰"),
]
_ACT = [
    (("剑", "刀", "刃", "斩", "劈", "刺", "挑"), "剑刃破风、金属摩擦"),
    (("符", "纸人", "咒", "阵", "诀", "术"), "符纸燃烧、低频嗡鸣"),
    (("扑", "冲", "跃", "撞", "砸", "击"), "衣料破空、闷响撞击"),
    (("跪", "倒", "摔", "跌", "瘫"), "衣摆扫过地面、闷响"),
    (("握", "攥", "抓", "捏", "撕", "翻", "掀"), "布料绷紧、纸张翻动"),
    (("走", "步", "踏", "跑", "追", "退"), "脚步落地、衣料摩擦"),
    (("抬手", "转身", "回头", "低头", "抬眼", "抬眸", "伸手"), "衣料摩擦"),
    (("水", "涉", "潜", "沉", "淌"), "水花翻动"),
    (("灯", "焰", "火"), "火焰忽然窜高"),
]


def _amb(text: str) -> str:
    for keys, snd in _AMB:
        if any(k in text for k in keys):
            return snd
    return "空旷底噪、远处回声"


def _act(text: str) -> str:
    for keys, snd in _ACT:
        if any(k in text for k in keys):
            return snd
    return "衣料摩擦"


def fallback(row: dict) -> tuple[str, str]:
    """零 LLM 兜底：环境看场景/氛围/光影，动作看动作/特效/道具。"""
    amb_src = " ".join(str(row.get(k) or "") for k in
                       ("scene", "atmosphere", "light", "composition"))
    act_src = " ".join(str(row.get(k) or "") for k in
                       ("subject_action", "vfx_type", "vfx_note", "props", "dialogue"))
    return _amb(amb_src), _act(act_src)


def compose(amb: str, act: str) -> str:
    return f"环境音效：{amb}；动作音效：{act}"


def clean_half(s: str) -> str:
    """把模型给的一小段收拾成「顿号分隔的声源」：去前缀、去句末标点、去情绪词。"""
    s = (s or "").strip().strip("。；;，,、 ")
    s = re.sub(r"^[：:，,\s]*", "", s)
    for w in ("紧张", "压抑", "震撼", "氛围", "气势", "情绪", "充满"):
        s = s.replace(w, "")
    s = s.replace("，", "、").replace(",", "、")     # 统一顿号：分镜卡一行读起来才顺
    return s.strip("。；;，,、 ")


def normalize(text: str, row: dict) -> str:
    """模型输出 → 合规两段式。缺哪段补哪段（这是小模型最常见的失败形态）。"""
    t = (text or "").strip()
    if "```" in t:
        part = t.split("```")
        t = part[1] if len(part) > 2 else t.replace("```", "")
    t = t.strip()
    if t.lower().startswith("json"):
        t = t[4:].strip()
    raw = ""
    for cut in (t[t.find("{"):t.rfind("}") + 1], t[t.find("["):t.rfind("]") + 1], t):
        try:
            data = json.loads(cut)
        except Exception:
            continue
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            raw = str(data.get("sfx") or data.get("音效") or "").strip()
            if raw:
                break
    if not raw:
        raw = t

    amb, act = "", ""
    m_amb = re.search(r"环境(?:音效)?[：:]\s*(.*?)(?=动作|$)", raw, re.S)
    m_act = re.search(r"动作(?:音效)?[：:]\s*(.*)$", raw, re.S)
    if m_amb:
        amb = clean_half(m_amb.group(1))
    if m_act:
        act = clean_half(m_act.group(1))
    if not amb and not act:                     # 一整段没分段：当动作声用（多半是动作描述）
        only = clean_half(raw)
        if only:
            act = only
    f_amb, f_act = fallback(row)
    amb = amb if (amb and len(amb) <= 30) else f_amb
    act = act if (act and len(act) <= 30) else f_act
    # 模型爱偷懒写「动作音效：无」——但这一镜真写了动作就不该是无声镜，
    # 用兜底表按动作关键词补一条（P45 ep1 的 s18/s24 就是这么空出来的）。
    if act in ("无", "无。", "无声", "无动作") and (row.get("subject_action") or "").strip():
        act = f_act
    out = compose(amb, act)
    return out[:MAX_LEN]


def ok_fmt(sfx: str) -> bool:
    s = (sfx or "").strip()
    return bool(s) and len(s) <= MAX_LEN and "环境" in s and "动作" in s


def _names(raw) -> str:
    try:
        v = json.loads(raw or "[]")
        return "、".join(str(x) for x in v if str(x).strip())
    except Exception:
        return str(raw or "")


def build_prompt(row: dict, scenes: str) -> str:
    return (
        f"本集场景：{scenes or '（未指定）'}\n"
        f"镜 s{row['idx']}｜{row['duration']:g}s｜{row['task']}｜{row['shot_size']}\n"
        f"人物：{row['cast'] or '无'}\n"
        f"道具：{row['props'] or '无'}\n"
        f"动作：{row['subject_action'] or '（空）'}\n"
        f"环境：{row['atmosphere'] or '（空）'}｜光：{row['light'] or '（空）'}\n"
        f"特效：{row['vfx_type'] or 'none'}{('｜' + row['vfx_note']) if row['vfx_note'] else ''}\n"
        f"台词：{row['dialogue'] or '（无台词）'}\n\n"
        "为这一镜输出 JSON。"
    )


async def fill(rows: list[dict], scenes: str, use_llm: bool = True) -> tuple[dict, dict]:
    """返回 ({idx: sfx}, {idx: 来源})。来源 ∈ llm / llm+fallback / fallback。"""
    out: dict[int, str] = {}
    src: dict[int, str] = {}
    model = effective_model("script")
    print(f"  [LLM] 模型 {model}，共 {len(rows)} 镜，一镜一问", flush=True)
    ollama = OllamaAdapter() if use_llm else None
    for n, r in enumerate(rows, 1):
        got = ""
        if ollama is not None:
            try:
                txt = await ollama.chat(
                    build_prompt(r, scenes), system=SYSTEM, model=model,
                    json_mode=True, temperature=0.25, num_ctx=4096,
                    num_predict=160, timeout=180)
                got = normalize(txt, r)
            except Exception as e:
                print(f"  [LLM] s{r['idx']} 失败，转兜底：{e}", flush=True)
        if got and ok_fmt(got):
            fully = ("环境音效：" in got) and ("动作音效：" in got)
            # 判「有没有真用上模型」：两段里至少一段不等于兜底文案
            f_amb, f_act = fallback(r)
            used = (f"环境音效：{f_amb}" not in got) or (f"动作音效：{f_act}" not in got)
            out[r["idx"]] = got
            src[r["idx"]] = "llm" if used else "fallback"
            if fully and not used:
                pass
        else:
            f_amb, f_act = fallback(r)
            out[r["idx"]] = compose(f_amb, f_act)
            src[r["idx"]] = "fallback"
        if n % 5 == 0 or n == len(rows):
            print(f"  [LLM] {n}/{len(rows)} 完成", flush=True)
    return out, src


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("eid", type=int)
    ap.add_argument("--dry", action="store_true", help="只打印，不写库")
    ap.add_argument("--no-llm", action="store_true", help="只走关键词兜底表")
    ap.add_argument("--limit", type=int, default=0, help="最多处理多少镜（0=全部）")
    ap.add_argument("--idx", default="", help="只处理这些镜号，逗号分隔（如 18,24）")
    ap.add_argument("--overwrite", action="store_true",
                    help="连已有的 sfx 一起重写（只对 --idx 指定的小范围用）")
    a = ap.parse_args()

    eng = create_engine(DB)
    with Session(eng) as db:
        shots = db.scalars(select(Shot).where(Shot.episode_id == a.eid)
                           .order_by(Shot.idx)).all()
        # 与 shot_guard / director-audit 同口径：集数卡不是剧作镜头
        shots = [s for s in shots if not (getattr(s, "card_kind", "") or "").strip()]
        # 只补空，绝不覆盖人工/上一轮已经写过的内容；--overwrite 只配合 --idx 定向重写
        want = {int(x) for x in re.findall(r"\d+", a.idx)} if a.idx else set()
        if want:
            todo = [s for s in shots if s.idx in want and
                    (a.overwrite or not (s.sfx or "").strip())]
        else:
            todo = [s for s in shots if not (s.sfx or "").strip()]
        print(f"ep{a.eid}：{len(shots)} 镜，已有 sfx {len(shots) - len(todo)} 镜，待补 {len(todo)} 镜")
        if a.limit:
            todo = todo[:a.limit]
        if not todo:
            print("没有要补的镜头。")
            return

        pid = shots[0].episode_id if shots else 0
        ep = db.get(Shot, shots[0].id) if shots else None
        project_id = getattr(ep, "project_id", None)
        scenes = ""
        if project_id:
            names = [s.name for s in db.scalars(
                select(Scene).where(Scene.project_id == project_id)).all() if s.name]
            scenes = "、".join(dict.fromkeys(names))
        _ = pid

        rows = [{
            "idx": s.idx, "duration": float(s.duration or 3), "task": s.task or "",
            "shot_size": s.shot_size or "", "cast": _names(s.characters_json),
            "props": _names(s.props_json), "subject_action": s.subject_action or "",
            "atmosphere": s.atmosphere or "", "light": s.light or "",
            "vfx_type": s.vfx_type or "", "vfx_note": s.vfx_note or "",
            "dialogue": s.dialogue or "", "composition": s.composition or "",
            "scene": scenes,
        } for s in todo]

        got, src = asyncio.run(fill(rows, scenes, use_llm=not a.no_llm))

        for s in todo:
            s.sfx = got.get(s.idx, "")
        if a.dry:
            db.rollback()
        else:
            db.commit()

        print(f"\n{'镜':>4} {'时长':>5}  来源      音效")
        for r in rows:
            print(f"s{r['idx']:<3} {r['duration']:>4g}s  {src.get(r['idx'], ''):<9} "
                  f"{got.get(r['idx'], '')}")
        n_llm = sum(1 for v in src.values() if v == "llm")
        print(f"\n{'（dry-run，未写库）' if a.dry else '已写库'}：{len(todo)} 镜"
              f"（模型生成 {n_llm} / 兜底 {len(todo) - n_llm}）")


if __name__ == "__main__":
    main()
