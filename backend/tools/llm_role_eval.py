"""按角色评测本地 LLM：分集大纲 / 写本集剧本 / 结构化拆解。

为什么另开一份：`llm_bench.py` 的四道题（3 镜短 JSON / 12 镜长 JSON / 250 字 prose /
3200 字 prefill）是"通用能力"体检，它**不含**分集大纲与整集剧本，而这两件事恰好是
生产链路里最吃模型的两步（大纲决定集数与钩子，剧本决定后面拆解能拆出什么）。
本脚本直接拿生产提示词的口径出题，用**程序可判**的硬指标打分，不做主观审美。

三道题的判据（全部代码化，不靠人眼）：
  T1 大纲  —— 给定一句前提，出 6 集 {"ep","title","logline","hook"}。
             得分 = 40×JSON合法 + 20×集数正确 + 20×字段齐全率 + 10×logline 长度合规
                    + 10×(标题/钩子不重复)
  T2 剧本  —— 写第 1 集剧本 700–1100 字，含场景头与台词。
             得分 = 30×字数落区间 + 25×台词行数≥6 + 20×场景头≥3
                    + 15×(1-复读率) + 10×无 Markdown 列表/标题符号
  T3 拆解  —— 拿 T2 的产出（没有就用内置样本）拆 10 镜严格 JSON。
             得分 = 40×JSON合法 + 20×镜数正确 + 25×字段齐全率
                    + 10×景别词表合法 + 5×时长合计 30–70s

用法：
  python -m tools.llm_role_eval qwen3.5:4b gemma4:e4b
  python -m tools.llm_role_eval qwen3.5:4b --tasks t1,t3 --num-ctx 8192
结果落 `backend/data/llm_role_eval.json`（按模型名累积，重跑覆盖同名条目）。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.config import DATA_DIR                      # noqa: E402
import llm_bench as B                                # noqa: E402

OUT_FILE = DATA_DIR / "llm_role_eval.json"

PREMISE = ("现代都市悬疑：外卖骑手陈默每晚 23:40 都会接到同一个无人接听的订单，"
           "地址是他三年前失踪的姐姐最后出现的老楼。第 5 集他决定上楼。")

T1 = """你是竖屏短剧的策划。根据下面的前提，写 6 集的**分集大纲**，严格输出 JSON，不要解释。

前提：{premise}

要求：
1. 6 集，每集 8-15 秒一个钩子，最后一集留开放式悬念；
2. 每集 logline 必须 20-45 个汉字，写清"谁做了什么、结果如何"，不许写"本集讲述…"这类空话；
3. 6 集的 title 不许重名，hook 不许重复同一句话；
4. 只输出这个 JSON：{{"episodes":[{{"ep":1,"title":"四字以内标题","logline":"一句话剧情","hook":"结尾钩子"}}]}}
"""

T2 = """你是竖屏短剧编剧。按下面的大纲写**第 1 集完整剧本**。

大纲：{logline}

要求：
1. 700-1100 字，纯剧本正文，不要标题、不要分点、不要"第X场"以外的解释；
2. 场景头写成「场景一：老楼楼道·夜」这种格式，至少 3 个场景；
3. 台词独立成行，写成「陈默：这单我接了。」，全篇至少 6 句台词；
4. 画面动作与台词分开写，不许把动作塞进台词里；
5. 不许出现"（此处可加特效）"这类拍摄备注。
"""

T3 = """你是分镜师。把下面这段剧本拆成 **10 个镜头**，严格输出 JSON。

剧本：
{script}

要求：
1. framing 只能取：大全景/全景/中景/近景/特写/大特写；
2. 每个镜头 duration_s 取 2-8 的整数，10 镜合计 30-70 秒；
3. dialogue 没有台词写空字符串；
4. 只输出这个 JSON：
{{"shots":[{{"idx":1,"framing":"中景","camera":"固定|推|拉|摇|移|跟","action":"一句话画面动作","dialogue":"台词或空","duration_s":4}}]}}
"""

FRAMINGS = {"大全景", "全景", "中景", "近景", "特写", "大特写"}
CAMERAS = {"固定", "推", "拉", "摇", "移", "跟"}
SHOT_KEYS = {"idx", "framing", "camera", "action", "dialogue", "duration_s"}
FALLBACK_SCRIPT = ("场景一：老楼楼道·夜\n陈默提着外卖箱站在楼梯口，声控灯一明一灭。\n"
                   "陈默：三单元四楼，就是这个门牌。\n他把手机举到灯下，屏幕上那行字还在跳。\n"
                   "场景二：四楼走廊·夜\n走廊尽头一扇门虚掩着，门缝里透出显示屏的蓝光。\n"
                   "陈默：姐？\n没有人应。他推开门，屋里只有一台亮着的旧显示器。\n"
                   "场景三：屋内·夜\n显示器上是一段监控回放，画面里正是他自己，站在这个门口。\n")


def _json_or_none(txt: str):
    s = re.sub(r"^```(?:json)?|```$", "", (txt or "").strip(), flags=re.M).strip()
    try:
        return json.loads(s)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", s)
        if not m:
            return None
        try:
            return json.loads(m.group(0))
        except Exception:
            return None


def _cn_len(s: str) -> int:
    return len(re.sub(r"[^\u4e00-\u9fff]", "", s or ""))


def score_t1(txt: str) -> dict:
    j = _json_or_none(txt)
    note, score = [], 0
    eps = (j or {}).get("episodes") if isinstance(j, dict) else None
    if not isinstance(eps, list):
        return {"score": 0, "ok": False, "note": "没有 episodes 数组"}
    score += 40
    if len(eps) == 6:
        score += 20
    else:
        note.append(f"要 6 集给了 {len(eps)}")
    need = {"ep", "title", "logline", "hook"}
    full = sum(1 for e in eps if isinstance(e, dict) and not (need - set(e)))
    score += round(20 * full / max(1, len(eps)))
    if full < len(eps):
        note.append(f"{len(eps) - full} 集缺字段")
    good_len = sum(1 for e in eps if isinstance(e, dict)
                   and 18 <= _cn_len(e.get("logline", "")) <= 48)
    score += round(10 * good_len / max(1, len(eps)))
    if good_len < len(eps):
        note.append(f"{len(eps) - good_len} 集 logline 长度不合")
    titles = [str(e.get("title", "")).strip() for e in eps if isinstance(e, dict)]
    hooks = [str(e.get("hook", "")).strip() for e in eps if isinstance(e, dict)]
    dup = (len(titles) - len(set(titles))) + (len(hooks) - len(set(hooks)))
    score += 10 if dup == 0 else 0
    if dup:
        note.append(f"标题/钩子重复 {dup} 处")
    return {"score": min(100, score), "ok": score >= 70, "note": "；".join(note),
            "episodes": len(eps)}


def score_t2(txt: str) -> dict:
    t = (txt or "").strip()
    note, score = [], 0
    n = _cn_len(t)
    if 700 <= n <= 1100:
        score += 30
    elif 480 <= n <= 1400:
        score += 18
        note.append(f"字数 {n} 偏离 700-1100")
    else:
        note.append(f"字数 {n} 严重偏离")
    lines = [ln.strip() for ln in t.splitlines() if ln.strip()]
    # 台词行 = "名字：内容"，但要排掉「场景一：…」这类场景头（同样长得像台词）
    dia = sum(1 for ln in lines
              if re.match(r"^[\u4e00-\u9fff]{2,6}[：:]", ln) and not ln.startswith("场景"))
    score += 25 if dia >= 6 else round(25 * dia / 6)
    if dia < 6:
        note.append(f"台词 {dia} 行（要 ≥6）")
    scenes = len(re.findall(r"场景[一二三四五六七八九十\d]", t))
    score += 20 if scenes >= 3 else round(20 * scenes / 3)
    if scenes < 3:
        note.append(f"场景头 {scenes} 个（要 ≥3）")
    rep = B._repeat_ratio(t)
    score += round(15 * max(0.0, 1 - rep * 4))
    if rep > 0.2:
        note.append(f"复读率 {rep}")
    bad = len(re.findall(r"^\s*(?:[-*•]|\d+[.)]|#{1,6}\s)", t, flags=re.M))
    score += 10 if bad == 0 else 0
    if bad:
        note.append(f"出现 {bad} 处 Markdown 符号")
    return {"score": min(100, max(0, score)), "ok": score >= 70, "note": "；".join(note),
            "chars": n, "dialogue_lines": dia, "scenes": scenes}


def score_t3(txt: str) -> dict:
    j = _json_or_none(txt)
    note, score = [], 0
    shots = (j or {}).get("shots") if isinstance(j, dict) else None
    if not isinstance(shots, list):
        return {"score": 0, "ok": False, "note": "没有 shots 数组"}
    score += 40
    if len(shots) == 10:
        score += 20
    else:
        note.append(f"要 10 镜给了 {len(shots)}")
        score += round(20 * min(len(shots), 10) / 10 * 0.6)
    full = sum(1 for s in shots if isinstance(s, dict) and not (SHOT_KEYS - set(s)))
    score += round(25 * full / max(1, len(shots)))
    if full < len(shots):
        note.append(f"{len(shots) - full} 镜缺字段")
    ok_fr = sum(1 for s in shots if isinstance(s, dict) and str(s.get("framing", "")) in FRAMINGS)
    ok_cm = sum(1 for s in shots if isinstance(s, dict) and str(s.get("camera", "")) in CAMERAS)
    score += round(10 * (ok_fr + ok_cm) / max(1, 2 * len(shots)))
    if ok_fr < len(shots) or ok_cm < len(shots):
        note.append(f"景别合法 {ok_fr}/{len(shots)}、运镜合法 {ok_cm}/{len(shots)}")
    try:
        total = sum(int(float(s.get("duration_s") or 0)) for s in shots if isinstance(s, dict))
    except Exception:
        total = 0
    if 30 <= total <= 70:
        score += 5
    else:
        note.append(f"时长合计 {total}s（要 30-70）")
    return {"score": min(100, max(0, score)), "ok": score >= 70, "note": "；".join(note),
            "shots": len(shots), "secs": total}


def run(model: str, tasks: list[str], num_ctx: int, num_predict: int,
        temperature: float, timeout: float) -> dict:
    out: dict = {"model": model, "ts": time.strftime("%Y-%m-%d %H:%M"),
                 "num_ctx": num_ctx, "tasks": {}}
    script = FALLBACK_SCRIPT
    if "t1" in tasks:
        r = B._chat(model, T1.format(premise=PREMISE), num_ctx=num_ctx,
                    num_predict=num_predict, temperature=temperature,
                    json_mode=True, timeout=timeout)
        sc = score_t1(r["text"])
        out["tasks"]["t1_outline"] = {**r, **sc}
        print(f"  T1 大纲   {sc['score']:>3} 分 tps={r['tps']:>6} {sc['note']}")
    if "t2" in tasks:
        logline = (out.get("tasks", {}).get("t1_outline", {}).get("text") or "")[:0]
        if not logline:
            logline = ("陈默接到无人接听的订单，地址是姐姐失踪的老楼；第 1 集他上楼，"
                       "在四楼发现一台亮着的显示器，上面正放着他自己的监控画面。")
        r = B._chat(model, T2.format(logline=logline), num_ctx=num_ctx,
                    num_predict=num_predict, temperature=temperature, timeout=timeout)
        sc = score_t2(r["text"])
        out["tasks"]["t2_script"] = {**r, **sc}
        print(f"  T2 剧本   {sc['score']:>3} 分 tps={r['tps']:>6} {sc['note']}")
        if sc.get("chars", 0) >= 400:
            script = r["text"]
    if "t3" in tasks:
        r = B._chat(model, T3.format(script=script[:2600]), num_ctx=num_ctx,
                    num_predict=num_predict, temperature=temperature,
                    json_mode=True, timeout=timeout)
        sc = score_t3(r["text"])
        out["tasks"]["t3_breakdown"] = {**r, **sc}
        print(f"  T3 拆解   {sc['score']:>3} 分 tps={r['tps']:>6} {sc['note']}")
    scores = [v.get("score", 0) for v in out["tasks"].values()]
    out["total"] = round(sum(scores) / len(scores)) if scores else 0
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="+")
    ap.add_argument("--tasks", default="t1,t2,t3")
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--num-predict", type=int, default=3072)
    ap.add_argument("--temperature", type=float, default=0.4)
    ap.add_argument("--timeout", type=float, default=1200.0)
    ap.add_argument("--free-comfy", action="store_true", help="开测前先释放 ComfyUI 显存")
    a = ap.parse_args()
    tasks = [x.strip().lower() for x in a.tasks.split(",") if x.strip()]
    if a.free_comfy:
        print("释放 ComfyUI 显存 …")
        B._free_comfy()
    data = json.loads(OUT_FILE.read_text(encoding="utf-8")) if OUT_FILE.exists() else {}
    print(f"GPU {B._gpu()}")
    for m in a.models:
        print(f"\n== {m} ==")
        try:
            r = run(m, tasks, a.num_ctx, a.num_predict, a.temperature, a.timeout)
        except Exception as e:
            print(f"  失败：{type(e).__name__}: {e}")
            data[m] = {"model": m, "error": f"{type(e).__name__}: {e}",
                       "ts": time.strftime("%Y-%m-%d %H:%M")}
            continue
        data[m] = r
        print(f"  合计 {r['total']} 分")
    OUT_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n结果已写入 {OUT_FILE}")
    print("\n| 模型 | T1 大纲 | T2 剧本 | T3 拆解 | 合计 |")
    print("|---|---|---|---|---|")
    for m, v in data.items():
        if "error" in v:
            print(f"| {m} | - | - | - | 失败 |")
            continue
        t = v.get("tasks", {})
        g = lambda k: t.get(k, {}).get("score", "-")            # noqa: E731
        print(f"| {m} | {g('t1_outline')} | {g('t2_script')} | {g('t3_breakdown')} | {v.get('total')} |")


if __name__ == "__main__":
    main()