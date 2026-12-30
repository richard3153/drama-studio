"""给某一集的镜头补 `atmosphere`（只补空、绝不覆盖已有内容）。

`atmosphere` 是分镜卡的"空间质感"：地点 + 时间/天气 + 色温。它同时被三处读：
画面提示词（氛围词）、音效补全（环境声的来源）、光影连续性（与 light 配合）。
P45 ep1 这一列 27/27 全空，导致环境音只能靠场景名硬猜。

写法与 `backfill_sfx.py` 一致：一镜一问、只改一列、跳过集数卡、只补空。
输出约定：中文 ≤ 28 字，写成「地点/天象 + 色温质感」，例：
    海雾压岸、湿冷青蓝、浪沫反白
不要写情绪形容词（紧张/压抑/震撼），那是表演层，不是空间层。

用法：
    .venv\\Scripts\\python.exe scripts\\backfill_atmosphere.py 65 --dry
    .venv\\Scripts\\python.exe scripts\\backfill_atmosphere.py 65
    .venv\\Scripts\\python\\python.exe scripts\\backfill_atmosphere.py 65 --idx 4,7 --overwrite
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

MAX_LEN = 28

SYSTEM = (
    "你是电影美术指导，只负责写**空间氛围**这一项。输出一个 JSON 对象，不要解释、不要代码块。\n"
    "格式：{\"atmosphere\": \"<一句话>\"}\n"
    "硬要求：\n"
    "1. 结构固定为「地点 + 色温 + 空气质感」三段，用顿号分隔，总长 8~28 个汉字；\n"
    "   **第二段只写色温/明暗（如 冷月清寂、暖黄偏低、青灰发闷），第三段只写空气里的东西"
    "（如水汽凝重、尘粒悬浮、浪沫反白）**；\n"
    "2. 例：海雾压岸、湿冷青蓝、浪沫反白 / 破庙内、烛火偏暖、尘埃浮游 / 崖顶夜半、冷月惨白、风沙打面；\n"
    "3. 只写空间里的东西：不写人物情绪（紧张/压抑/震撼/气势），不写剧情，不写镜头运动；\n"
    "4. **不许编天气**：雨/雪/雷/大风/雾这类，只有在「已有光影」或「动作」里出现了才准写，"
    "否则只写地点 + 色温 + 空气质感（如 尘粒悬浮、水汽偏重）；\n"
    "5. 同一集同一场景的多个镜头，可以在后半段（色温/细节）上略有差别，不要每镜一字不差。"
)

# 兜底：场地词 → 氛围。顺序有意义。
_PLACE = [
    (("海", "潮", "浪", "滩", "礁", "岸", "港", "渡"), "海雾压岸、湿冷青蓝、浪沫反白"),
    (("崖", "山", "峰", "岭", "谷"), "崖壁高峙、天光灰白、风沙打面"),
    (("林", "树", "草", "田", "圃"), "枝叶密垂、绿调发闷、湿土气息"),
    (("雾", "夜", "月"), "夜雾弥漫、冷月惨白、远景溶进黑"),
    (("殿", "屋", "室", "房", "阁", "堂", "牢", "塔", "楼", "庙", "祠"), "室内回声、烛火偏暖、尘埃浮游"),
    (("街", "市", "集", "巷", "铺"), "市声隐约、暖黄灯火、湿石板反光"),
    (("洞", "窟", "穴", "井", "渊"), "洞壁潮湿、微光幽绿、水珠坠响"),
]


_ACTIONISH = ("扑击", "扑来", "挥", "刺", "斩", "劈", "跪", "抬头", "低头", "转身",
              "攥", "握", "走", "跑", "扑向", "嘶鸣", "翕动")


def sanitize(val: str, row: dict) -> str:
    """把混进氛围里的"动作/人物"段剔掉：氛围只描述空间，动作留给 subject_action。"""
    names = [n for n in (row.get("cast") or "").split("、") if n.strip()]
    props = [p for p in (row.get("props") or "").split("、") if p.strip()]
    keep = []
    for seg in [s for s in val.split("、") if s.strip()]:
        if any(n in seg for n in names) or any(p in seg for p in props):
            continue
        if any(w in seg for w in _ACTIONISH):
            continue
        keep.append(seg)
    if not keep:
        return ""
    # 只剩一段时，用兜底文的最后一段（空气质感）补上，保证「地点 + 质感」两段结构
    if len(keep) == 1:
        keep.append(fallback(row).split("、")[-1])
    return "、".join(keep)[:MAX_LEN]


def fallback(row: dict) -> str:
    src = " ".join(str(row.get(k) or "") for k in
                   ("scene", "light", "composition", "subject_action"))
    for keys, txt in _PLACE:
        if any(k in src for k in keys):
            return txt
    return "开阔空间、中性冷调、颗粒感空气"


def clean(txt: str) -> str:
    s = (txt or "").strip().strip("。；;，,、 \"'")
    for w in ("紧张", "压抑", "震撼", "气势", "情绪激动", "充满"):
        s = s.replace(w, "")
    s = s.replace("，", "、").replace(",", "、")
    s = re.sub(r"、、+", "、", s)
    return s.strip("。；;，,、 ")


def normalize(text: str, row: dict) -> str:
    t = (text or "").strip()
    if "```" in t:
        part = t.split("```")
        t = part[1] if len(part) > 2 else t.replace("```", "")
    t = t.strip()
    if t.lower().startswith("json"):
        t = t[4:].strip()
    val = ""
    for cut in (t[t.find("{"):t.rfind("}") + 1], t):
        try:
            data = json.loads(cut)
        except Exception:
            continue
        if isinstance(data, list) and data:
            data = data[0]
        if isinstance(data, dict):
            val = str(data.get("atmosphere") or data.get("氛围") or "").strip()
            if val:
                break
    if not val:
        val = t
    val = clean(val)
    val = sanitize(val, row)
    if not val or len(val) > MAX_LEN:
        return fallback(row)
    return val


def build_prompt(row: dict, scenes: str) -> str:
    return (
        f"本集场景：{scenes or '（未指定）'}\n"
        f"镜 s{row['idx']}｜{row['task']}｜{row['shot_size']}\n"
        f"人物：{row['cast'] or '无'}｜道具：{row['props'] or '无'}\n"
        f"动作：{row['subject_action'] or '（空）'}\n"
        f"已有光影：{row['light'] or '（空）'}\n"
        f"构图：{row['composition'] or '（空）'}\n"
        f"特效：{row['vfx_type'] or 'none'}\n"
        f"台词：{row['dialogue'] or '（无台词）'}\n\n"
        "只写这一镜的空间氛围，输出 JSON。"
    )


def _names(raw) -> str:
    try:
        v = json.loads(raw or "[]")
        return "、".join(str(x) for x in v if str(x).strip())
    except Exception:
        return str(raw or "")


async def fill(rows: list[dict], scenes: str, use_llm: bool = True) -> tuple[dict, dict]:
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
                    json_mode=True, temperature=0.5, num_ctx=4096,
                    num_predict=120, timeout=180)
                got = normalize(txt, r)
            except Exception as e:
                print(f"  [LLM] s{r['idx']} 失败，转兜底：{e}", flush=True)
        fb = fallback(r)
        if got and got != fb:
            out[r["idx"]] = got
            src[r["idx"]] = "llm"
        else:
            out[r["idx"]] = fb
            src[r["idx"]] = "fallback"
        if n % 5 == 0 or n == len(rows):
            print(f"  [LLM] {n}/{len(rows)} 完成", flush=True)
    return out, src


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("eid", type=int)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--idx", default="")
    ap.add_argument("--overwrite", action="store_true")
    a = ap.parse_args()

    eng = create_engine(DB)
    with Session(eng) as db:
        shots = db.scalars(select(Shot).where(Shot.episode_id == a.eid)
                           .order_by(Shot.idx)).all()
        shots = [s for s in shots if not (getattr(s, "card_kind", "") or "").strip()]
        want = {int(x) for x in re.findall(r"\d+", a.idx)} if a.idx else set()
        if want:
            todo = [s for s in shots if s.idx in want and
                    (a.overwrite or not (s.atmosphere or "").strip())]
        else:
            todo = [s for s in shots if not (s.atmosphere or "").strip()]
        print(f"ep{a.eid}：{len(shots)} 镜，已有 atmosphere "
              f"{len(shots) - len(todo)} 镜，待补 {len(todo)} 镜")
        if a.limit:
            todo = todo[:a.limit]
        if not todo:
            print("没有要补的镜头。")
            return

        first = db.get(Shot, shots[0].id) if shots else None
        pid = getattr(first, "project_id", None)
        scenes = ""
        if pid:
            names = [s.name for s in db.scalars(
                select(Scene).where(Scene.project_id == pid)).all() if s.name]
            scenes = "、".join(dict.fromkeys(names))

        rows = [{
            "idx": s.idx, "task": s.task or "", "shot_size": s.shot_size or "",
            "cast": _names(s.characters_json), "props": _names(s.props_json),
            "subject_action": s.subject_action or "", "light": s.light or "",
            "composition": s.composition or "", "vfx_type": s.vfx_type or "",
            "dialogue": s.dialogue or "", "scene": scenes,
        } for s in todo]

        got, src = asyncio.run(fill(rows, scenes, use_llm=not a.no_llm))

        for s in todo:
            s.atmosphere = got.get(s.idx, "")
        if a.dry:
            db.rollback()
        else:
            db.commit()

        print(f"\n{'镜':>4}  来源      氛围")
        for r in rows:
            print(f"s{r['idx']:<3}  {src.get(r['idx'], ''):<9} {got.get(r['idx'], '')}")
        n_llm = sum(1 for v in src.values() if v == "llm")
        print(f"\n{'（dry-run，未写库）' if a.dry else '已写库'}：{len(todo)} 镜"
              f"（模型生成 {n_llm} / 兜底 {len(todo) - n_llm}）")


if __name__ == "__main__":
    main()
