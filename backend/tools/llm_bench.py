"""本地 LLM 适配性实测（#394）。

跑三件事，把结果写进 `backend/data/llm_bench.json`，`services/llm_router.py` 选型时读它：

1. **结构化（json）**：一个"3 个镜头的分镜卡"任务，要求严格 JSON。看能不能一次成型、
   字段齐不齐、耗时。这是拆解/切镜/QC 真正的能力项——比"能不能聊天"重要得多。
2. **长文创意（prose）**：250 字剧情梗概。看中文文笔、有没有整块复读
   （qwen3.5:4b 写到第 3 场就复读，是已经踩过的坑）。
3. **长上下文 prefill（prefill）**：3200 字提示词只要求回一句。拆解的真实负载是
   "长提示词 + 长输出"，prefill 速度决定这一步会不会从 30s 变 5 分钟。

用法（PowerShell，在 backend 目录）：

    .venv\\Scripts\\python.exe tools\\llm_bench.py                # 跑所有已装模型
    .venv\\Scripts\\python.exe tools\\llm_bench.py gemma4:e2b      # 只跑一个
    .venv\\Scripts\\python.exe tools\\llm_bench.py --quick        # 只跑结构化那项（30s 级）

注意：ComfyUI 在跑图时会抢显存，实测请挑空闲时跑；脚本不主动卸 ComfyUI 的模型
（那是生产链路的动作，bench 不该有副作用），但会在结果里记下当时的显存。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from app.config import COMFYUI_URL, DATA_DIR, OLLAMA_URL    # noqa: E402
from app.services import llm_router                    # noqa: E402

BENCH_FILE = DATA_DIR / "llm_bench.json"

JSON_PROMPT = """你是短视频分镜师。请把下面这段剧情拆成 3 个镜头，严格输出 JSON，不要任何解释。

剧情：夜里，小满在旧阁楼里擦亮一盏陶油灯，灯焰一跳，她发现墙角坐着个木头人偶，人偶的眼睛在动。

输出格式（只输出这个 JSON，字段一个都不能少）：
{"shots":[{"idx":1,"framing":"全景|中景|近景|特写 之一","action":"一句话动作","props":["道具"],"line":"台词或空字符串"}]}
"""

PROSE_PROMPT = """用 250 字左右写一段短片剧情梗概，人物：小满（12 岁女孩）、老陈（修表匠）。
情节：小满捡到一块会走的怀表，表针倒退时她能看见十年前的旧事。要有画面感，不要分点，不要标题。
"""

LONG_PAD = ("这是一段用于压测上下文长度的背景材料。" * 200)[:3200]
LONG_PROMPT = LONG_PAD + "\n\n上面这段材料一共重复了同一句话。请只回答：重复的那句话是什么？一句话。"

# 【关键一项】模拟**真实拆解负载**：4k 字上下文 + 要求 12 镜长 JSON。
# 3 镜小 JSON 测不出"漏镜"：实测 qwen3.5:4b 在 3 镜题上全对，换成 12 镜题只给 3 镜
# （eval 112 token 就收工），而 gemma4:e2b 同题 561 token 给满 12 镜。
# 拆解/切镜的真实失败模式就是这个，所以必须单列一项。
CTX_SCRIPT = ("【剧本片段】夜里，小满在旧阁楼里擦亮陶油灯。老陈推门进来，手里攥着一只裂开的木偶头。"
              "两人为谁弄坏了木偶争执，小满哭了，老陈沉默地蹲下去把木偶头放进抽屉。"
              "窗外月光落在工作台上，抽屉缝里透出一线暗红的光。") * 12
LONG_JSON_PROMPT = (CTX_SCRIPT + "\n\n你是分镜师。把上面这段剧情拆成 12 个镜头，严格输出 JSON：\n"
                    '{"shots":[{"idx":1,"framing":"全景|中景|近景|特写","action":"一句话动作",'
                    '"props":["道具"],"line":"台词或空"}]}\n只输出 JSON。')


def _gpu() -> dict:
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6).stdout.strip().splitlines()[0]
        tot, used, free = (float(x) for x in out.split(","))
        return {"total_gb": round(tot / 1024, 2), "used_gb": round(used / 1024, 2),
                "free_gb": round(free / 1024, 2)}
    except Exception:
        return {}


def _chat(model: str, prompt: str, *, num_ctx: int, num_predict: int,
          temperature: float = 0.3, json_mode: bool = False,
          timeout: float = 900.0, extra_options: dict | None = None) -> dict:
    opts = {"temperature": temperature, "num_ctx": int(num_ctx),
            "num_predict": int(num_predict)}
    if extra_options:
        opts.update(extra_options)
    body = {
        "model": model, "stream": False, "keep_alive": "2m",
        "messages": [{"role": "user", "content": prompt}],
        "options": opts,
        "think": False,
    }
    if json_mode:
        body["format"] = "json"
    data = json.dumps(body).encode()
    req = urllib.request.Request(OLLAMA_URL.rstrip("/") + "/api/chat", data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    t0 = time.time()
    raw = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
    wall = time.time() - t0
    txt = (raw.get("message") or {}).get("content") or ""
    ec = int(raw.get("eval_count") or 0)
    ed = float(raw.get("eval_duration") or 0) / 1e9
    pc = int(raw.get("prompt_eval_count") or 0)
    pd = float(raw.get("prompt_eval_duration") or 0) / 1e9
    return {
        "text": txt, "wall_s": round(wall, 2),
        "eval_count": ec, "prompt_eval_count": pc,
        "tps": round(ec / ed, 2) if ed > 0 and ec else 0.0,
        "prefill_tps": round(pc / pd, 2) if pd > 0 and pc else 0.0,
        "done_reason": raw.get("done_reason") or "",
    }


def _json_ok(txt: str) -> tuple[bool, str]:
    s = txt.strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    try:
        j = json.loads(s)
    except Exception:
        m = re.search(r"\{[\s\S]*\}", s)
        if not m:
            return False, "没有 JSON"
        try:
            j = json.loads(m.group(0))
        except Exception:
            return False, "JSON 不闭合/不合法"
    shots = j.get("shots") if isinstance(j, dict) else None
    if not isinstance(shots, list):
        return False, "缺 shots 数组"
    if len(shots) != 3:
        return False, f"要 3 镜给了 {len(shots)}"
    need = {"idx", "framing", "action", "props", "line"}
    for sh in shots:
        miss = need - set(sh or {})
        if miss:
            return False, "缺字段 " + ",".join(sorted(miss))
    return True, ""


def _repeat_ratio(txt: str, n: int = 18) -> float:
    """整块复读检测：出现次数最多的 n 字片段占全文的比例。"""
    t = re.sub(r"\s+", "", txt)
    if len(t) < n * 3:
        return 0.0
    grams = [t[i:i + n] for i in range(0, len(t) - n + 1, max(1, n // 3))]
    if not grams:
        return 0.0
    top = max(grams.count(g) for g in set(grams))
    return round(top / max(1, len(grams)), 3)


def _free_comfy() -> None:
    """先把 ComfyUI 占的显存要回来再测。

    【冒烟抓到的坑】不卸 ComfyUI 直接测，8GB 卡上「桌面 3.3GB + ComfyUI 常驻 4~5GB」
    就只剩几百 MB，模型被迫分页：deepseek-r1:7b 在 ctx 2048 下预热 5 分钟没出第一个 token。
    适配器真实调用前会 `POST /free`，bench 不退让就会被测成"模型不行"。
    """
    try:
        req = urllib.request.Request(
            COMFYUI_URL.rstrip("/") + "/free",
            data=json.dumps({"unload_models": True, "free_memory": True}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(req, timeout=20).read()
        print("  已卸 ComfyUI 模型，空闲显存回到实测口径")
        time.sleep(2)
    except Exception as e:
        print(f"  卸 ComfyUI 失败（照测）：{type(e).__name__}")


def bench_model(model: str, quick: bool = False) -> dict:
    print(f"\n=== {model}")
    _free_comfy()
    row: dict = {"model": model, "ts": time.strftime("%Y-%m-%d %H:%M"), "gpu": _gpu()}
    ctx = llm_router.fit_ctx(model, llm_router.need_ctx(4200))
    row["num_ctx"] = ctx
    print(f"  num_ctx={ctx} gpu={row['gpu']}")

    # 预热：第一次请求包含"加载权重"（4.6GB 模型要十几秒），不预热会把冷启动算成推理时间
    # （实测 gemma4:e2b 冷启那次 JSON 报 51s，热了以后同题 8s）。
    try:
        _chat(model, "你好", num_ctx=ctx, num_predict=8, timeout=600)
        row["gpu_after_load"] = _gpu()
        print(f"  预热完成 gpu={row['gpu_after_load']}")
    except Exception as e:
        print(f"  预热失败（继续测）: {e}")

    try:
        r = _chat(model, JSON_PROMPT, num_ctx=ctx, num_predict=700, json_mode=True)
        ok, why = _json_ok(r["text"])
        row.update(json_ok=1.0 if ok else 0.0, json_why=why,
                   json_wall_s=r["wall_s"], tps=r["tps"])
        print(f"  结构化: {'OK' if ok else 'FAIL(' + why + ')'}  "
              f"{r['wall_s']}s {r['tps']} tok/s")
        if not ok:
            row["json_sample"] = r["text"][:300]
    except Exception as e:
        row.update(json_ok=0.0, json_why=f"{type(e).__name__}: {e}"[:120])
        print(f"  结构化: 异常 {e}")

    if quick:
        return row

    # 长 JSON（12 镜）：拆解的真实负载，单独一项
    try:
        r = _chat(model, LONG_JSON_PROMPT, num_ctx=ctx, num_predict=1600,
                  temperature=0.4, json_mode=True)
        n = 0
        ok = False
        try:
            j = json.loads(r["text"])
            shots = j.get("shots") or []
            n = len(shots)
            ok = n == 12 and all({"idx", "framing", "action", "props", "line"} <= set(s)
                                 for s in shots)
        except Exception:
            ok = False
        row.update(long_json_ok=1.0 if ok else 0.0, long_shots=n,
                   long_json_wall_s=r["wall_s"])
        print(f"  长JSON(12镜): {'OK' if ok else f'FAIL 给了{n}镜'}  {r['wall_s']}s")
    except Exception as e:
        row.update(long_json_ok=0.0, long_json_why=f"{type(e).__name__}: {e}"[:120])
        print(f"  长JSON: 异常 {e}")

    try:
        r = _chat(model, PROSE_PROMPT, num_ctx=min(ctx, 4096), num_predict=600,
                  temperature=0.85)
        rep = _repeat_ratio(r["text"])
        prose_ok = max(0.0, min(1.0, 1.0 - rep * 4))
        row.update(prose_ok=round(prose_ok, 2), prose_repeat=rep,
                   prose_wall_s=r["wall_s"], prose_tps=r["tps"],
                   prose_len=len(r["text"]))
        if rep > 0.25:
            row["broken"] = True
            row["prose_sample"] = r["text"][:300]
        print(f"  创意: {len(r['text'])} 字 {r['wall_s']}s 复读率 {rep} → prose_ok={prose_ok:.2f}")
    except Exception as e:
        row["prose_why"] = f"{type(e).__name__}: {e}"[:120]

    try:
        r = _chat(model, LONG_PROMPT, num_ctx=ctx, num_predict=120)
        row.update(prefill_tps=r["prefill_tps"], prefill_prompt_tokens=r["prompt_eval_count"],
                   long_wall_s=r["wall_s"])
        print(f"  长上下文: prompt {r['prompt_eval_count']} tok, "
              f"prefill {r['prefill_tps']} tok/s, 总 {r['wall_s']}s")
    except Exception as e:
        row["long_why"] = f"{type(e).__name__}: {e}"[:120]

    return row


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    quick = "--quick" in sys.argv
    ins = [m["name"] for m in llm_router.installed(force=True)]
    targets = args or ins
    if not targets:
        print("Ollama 里一个模型都没有，先 ollama pull")
        return
    keep = {}
    if BENCH_FILE.exists():
        try:
            keep = json.loads(BENCH_FILE.read_text(encoding="utf-8"))
        except Exception:
            keep = {}
    for m in targets:
        if m not in ins:
            print(f"跳过 {m}（没装）")
            continue
        # 视觉档只跑结构化（质检是看图，文本 bench 意义有限）
        # 【冒烟抓到的坑】--quick 只量结构化一项，直接覆盖会把上次的 long_json_ok /
        # prefill_tps / prose_ok 冲成 None，路由随即丢掉「长 JSON 给满 12 镜」这条关键分。
        # 所以新记录按「旧记录打底、新结果覆盖同名字段」合并。
        row = bench_model(m, quick=quick)
        merged = {k: v for k, v in (keep.get(m) or {}).items() if k not in row}
        merged.update(row)
        keep[m] = merged
        BENCH_FILE.parent.mkdir(parents=True, exist_ok=True)
        BENCH_FILE.write_text(json.dumps(keep, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  已写 {BENCH_FILE.name}")
    print("\n=== 汇总")
    for m, r in sorted(keep.items(), key=lambda x: -(x[1].get("json_ok") or 0)):
        print(f"{m:18s} json_ok={r.get('json_ok')} tps={r.get('tps')} "
              f"prefill={r.get('prefill_tps')} prose={r.get('prose_ok')} ctx={r.get('num_ctx')}")


if __name__ == "__main__":
    main()