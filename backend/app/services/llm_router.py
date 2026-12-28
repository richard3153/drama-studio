"""本地 LLM 选型路由（#394）：把「用哪个模型」从写死档位改成**按角色 + 硬件自适应**。

【为什么需要】
程序里 LLM 只在三处出现，但每处的需求完全不同，用一个 `ollama_model` 顶所有角色必然拧巴：
- 剧本/大纲：要**文笔与长段连贯**（qwen3.5:4b 写到第 3 场就开始整块复读，README 已记）；
- 拆解/切镜：要**长 JSON 结构化**，一次 4k 字提示词 + 12~25 镜输出，最吃 prefill 与上下文；
- 质检：要**看图**，8GB 卡上只有 2b 级 VL 能全上 GPU（8b 会掉到 0.56 t/s）。

【本模块的口径】
1. **只认真实装在 Ollama 里的模型**（`/api/tags`），不做"配置文件里写了就等于有"的假设——
   没下载就自动往下一档回落，任务不会因为一个模型名写错就整条链路崩。
2. **显存优先**：先算「权重 + KV + 激活缓冲」能不能塞进当前空闲显存，能塞的排前面；
   塞不进就降 `num_ctx`（这是最划算的旋钮），还不成就走 CPU 分页但把上下文压到 4k。
   `qwen3:8b` 默认 40k 上下文实占 11GB / 46% 落 CPU 那次事故（`docs/local-agents.md`）
   就是"不算这笔账"的代价。
3. **实测优于猜测**：`backend/tools/llm_bench.py` 会把每个模型在**本机**跑出来的
   `json_ok / tps / prefill_tps` 写进 `data/llm_bench.json`，选型时优先用实测分排序；
   没实测的模型退回家族先验（表在 `FAMILY_PRIOR`）。
4. **可在面板里钉死**：`settings.llm.<role>_model` 写了就用它（仍需已安装），
   写 `auto`/留空才交给路由。

【和旧配置的关系】
`server.ollama_model` 仍然是"全局默认档"，也是 `script` 角色的兜底；
`server.breakdown_plan_model`、`server.qc_model` 同理各自兜底。行为上：
**不改任何配置时，选出来的就是原来那个模型**（除非它没装）。
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .. import settings as app_settings
from ..config import DATA_DIR, OLLAMA_URL

BENCH_FILE = DATA_DIR / "llm_bench.json"

# 角色定义：need_json / need_vision / 典型提示词长度 / 家族先验顺序（越前越合适）
ROLE_SPEC: dict[str, dict[str, Any]] = {
    "script": {
        "label": "剧本/大纲（长文创意）",
        "need_json": False,
        "need_vision": False,
        "chars": 2500,
        # 创意长文：指令遵循 + 不复读 + 中文文笔。R1 类推理模型会把预算烧在思考上、
        # 正文变"分析报告"，所以排最后。
        "prior": ["gemma4", "qwen3.5", "gemma3", "qwen3", "deepseek-r1"],
        # 【用户口径 2026-12-27】分集大纲/本集剧本默认 gemma4:e4b，qwen3.5:4b 备选。
        # 依据 `data/llm_role_eval.json`：三道生产题（大纲/剧本/拆解）gemma4:e4b 合计 93 分、
        # decode 53~87 tok/s；qwen3.5:4b 85 分、11~13 tok/s（T2 剧本只写 422 字就自己收尾）。
        # 路由仍不自动按分切换文笔角色，只按这条**固定优先链**走，保证"今天写的和昨天一样"。
        # 【用户口径 2026-12-28】第三档挂 qwen4:35b-a3b-iq2xs（方案 A，只挂 script，不碰拆解）：
        # 想写得更像人时在面板 `llm.script_model` 钉死它，日常仍走 gemma。
        # 代价（`docs/qwen4_35b_a3b_eval.md` 实测，纯 CPU 档）：本集剧本 1407 字 97.6s，
        # gemma 旧记录 10s 级 ⇒ 每次剧本多等约 80s；大纲 6 集 120s（约 7 倍）；
        # 拆解 5 场 24 镜要 3306s（3.97 倍）——所以拆解/切镜的链**故意不加它**。
        # 链尾的位置含义：只有在 gemma 与 qwen3.5 都没装时才会自动落到它，平时必须手动钉。
        # 【用户口径 2026-12-28（第二次收敛）】本机只留两档文本模型：gemma4:e4b + qwen4 手动档。
        # qwen3.5:4b 已连同 qwen3.5:2b / gemma4:e2b / deepseek-r1:7b 一起移除——它原本唯一
        # 不可替代的位置是 `shot_service._zh_to_en`（中文动作句→英文合成指令），实测
        # gemma4:e4b 翻译质量更好、热态每条 0.3~0.4s（首条含加载 11s），已改走 `repair` 角色。
        "prefer": ["gemma4:e4b", "qwen4:35b-a3b-iq2xs"],
        "auto": False,
        "setting": "script_model",
        "fallback": "ollama_model",
    },
    "breakdown": {
        "label": "拆解（长 JSON，一次 12~25 镜）",
        "need_json": True,
        "need_vision": False,
        "chars": 4200,
        # 拆解是"4k 字提示词 + 12~25 镜输出"，prefill 权重给足（差 8 倍实测见 _score）
        "prefill_w": 0.01,
        "prior": ["gemma4", "qwen3.5", "gemma3", "qwen3", "deepseek-r1"],
        # 同上：结构化拆解默认 gemma4:e4b（T3 100 分，prefill 241 tok/s 是 qwen3.5 的 1.5 倍）。
        # 2026-12-28 起本机不再留备选文本档（qwen3.5:4b 已移除），所以链上只剩它一个。
        "prefer": ["gemma4:e4b"],
        "setting": "breakdown_model",
        "fallback": "breakdown_plan_model",
    },
    "plan": {
        "label": "切镜表（短 JSON，1800 token 左右）",
        "need_json": True,
        "need_vision": False,
        "chars": 1600,
        "prefill_w": 0.008,
        "prior": ["gemma4", "qwen3.5", "gemma3", "qwen3", "deepseek-r1"],
        # `breakdown_mode=pipeline` 时，**场次→镜头这张主表就是这一层出的**，
        # 所以"结构化拆解默认 gemma4:e4b"必须落到这里。
        # 原来还能钉 `gemma4:e2b` 换速度（163 tok/s），e2b 移除后这一层只有 e4b 一档；
        # 真要快，只能靠 `llm.plan_model` 钉 qwen4 之外的现有档——目前没有更快的文本档。
        "prefer": ["gemma4:e4b"],
        "setting": "plan_model",
        "fallback": "breakdown_plan_model",
    },
    "qc": {
        "label": "首帧质检（看图）",
        "need_json": True,
        "need_vision": True,
        "chars": 900,
        # 视觉档：8GB 卡上只有 2b 级能全上 GPU；8b 是"能跑但一张图十分钟"。
        # gemma4:e2b 已移除（它当年只作 qc 的第二顺位，且实测跑质检会系统性误杀），
        # 现在视觉档就 qwen3-vl:2b 一个，prior 只留同族名字。
        "prior": ["qwen3-vl:2b", "qwen3-vl"],
        # 质检是"已经在跑的判据"，换模型比对错更危险 → 家族信任权重给到最大，
        # 且排序不看文本速度分（见 _score 里 vision_rank 分支）
        "rank_weight": 22,
        "vision_rank": True,
        "setting": "qc_model",
        "fallback": "qc_model",
    },
    "repair": {
        "label": "JSON 修补/短字段回填/短翻译",
        "need_json": True,
        "need_vision": False,
        "chars": 700,
        # 【2026-12-28】这是"短小任务"档：JSON 修补、字段回填，以及
        # `shot_service._zh_to_en`（中文动作句→英文合成指令）都走它。
        # 原来挂 gemma4:e2b（163 tok/s），e2b 移除后由 gemma4:e4b 兼——实测翻译质量更好，
        # 热态每条 0.3~0.4s（首条含加载 11s），且译文进 `data/zh2en_cache.json` 3209 条缓存。
        # 注意：`qwen3-vl:2b` 顶不了这个位置——纯文本 prompt 会被思考通道吃光预算，返回空串（实测 4/4 空）。
        "prior": ["gemma4", "qwen3.5", "qwen4"],
        "prefer": ["gemma4:e4b"],
        "setting": "repair_model",
        "fallback": "",
    },
}

# 家族先验：显存/JSON 能力的默认印象（没有实测数据时用）
#   json: 长 JSON 一次成型的概率（0~1）；prose: 中文长文文笔（0~1）
FAMILY_PRIOR = {
    "gemma4": {"json": 0.78, "prose": 0.88, "ctx": 131072},
    "gemma3": {"json": 0.66, "prose": 0.80, "ctx": 131072},
    "qwen3.5": {"json": 0.86, "prose": 0.72, "ctx": 262144},
    "qwen3": {"json": 0.74, "prose": 0.66, "ctx": 40960},
    "qwen3-vl": {"json": 0.70, "prose": 0.40, "ctx": 262144, "vision": True},
    "deepseek-r1": {"json": 0.62, "prose": 0.74, "ctx": 131072, "think": True},
    # qwen4 目前只装了 35B-A3B 的 IQ2_XS（22.8GB 两片，纯 CPU 档 decode 14.4 tok/s）。
    # json 给 0.80：T1 大纲 / T3 十镜拆解都 100 分，12 镜长 JSON 12/12 合法，比 gemma4 略高；
    # prose 给 0.86：T2 剧本 rubric 67~80（gemma 79），但人眼读着更像人写的——
    # 文笔本来不可自动评分，这条先验只用于面板排序，真选型靠 prefer 链或面板钉死。
    "qwen4": {"json": 0.80, "prose": 0.86, "ctx": 262144},
}

# 实测「装了但 chat 通道挂死」的模型：自动选型必须排除，否则整条链路会卡死在请求里。
#   判定方法：`POST /api/chat` 空跑 180s 零 token（连 4 token 的 prompt 都不出），
#   而同一模型 `POST /api/generate`（raw:true）能在 86s 内出 24 token —— 说明权重与显存都没问题，
#   坏的是它自带的 GGUF chat 模板（ollama 日志：go_template="[completion thinking]"，
#   llama-server 起来了但 slot 一直空转）。Ollama 0.40.26 下无解，只能换包或换档。
CHAT_BROKEN = {
    "deepseek-r1:8b": "chat 通道零 token（180s 无输出，generate 正常）→ GGUF chat 模板与本机 Ollama 不兼容",
}

# KV 缓存估算：每 1k 上下文占多少 GB，按"权重体积"折算（实测标定点见注释）
#   标定：qwen3:8b q4 = 5.2GB，8k ctx 的 KV 约 0.5GB  → 0.5/8/5.2 ≈ 0.012
#   另一档：qwen3-vl:8b = 6.2GB，8k ctx KV 约 0.6GB   → 0.0121
KV_GB_PER_KCTX_PER_GB_W = 0.012
CTX_OVERHEAD_GB = 0.55        # 计算缓冲/图缓存/框架开销
MIN_CTX, MAX_CTX = 2048, 8192
GPU_RESERVE_GB = 1.2          # 留给显示与驱动（laptop 卡还要给桌面合成）

_TAGS: dict[str, Any] = {"t": 0.0, "v": []}
TAGS_TTL = 20.0


# ---------------------------------------------------------------- 基础探测

def _get(path: str, timeout: float = 5.0) -> Any:
    req = urllib.request.Request(OLLAMA_URL.rstrip("/") + path)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def _post(path: str, body: dict, timeout: float = 10.0) -> Any:
    data = json.dumps(body).encode()
    req = urllib.request.Request(OLLAMA_URL.rstrip("/") + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def installed(force: bool = False) -> list[dict]:
    """真实装在 Ollama 里的模型：[{name, size_gb}]。带 20s 缓存（选型是高频调用）。"""
    now = time.time()
    if not force and _TAGS["v"] and now - _TAGS["t"] < TAGS_TTL:
        return _TAGS["v"]
    try:
        raw = _get("/api/tags")
        out = [{"name": str(m.get("name") or ""),
                "size_gb": round(float(m.get("size") or 0) / 1e9, 2)}
               for m in (raw.get("models") or []) if m.get("name")]
        _TAGS.update(t=now, v=out)
        return out
    except Exception:
        return _TAGS["v"] or []


def show(model: str) -> dict:
    """模型元信息：能力（completion/vision/tools）、上下文长度、参数量、量化。"""
    try:
        raw = _post("/api/show", {"model": model})
    except Exception:
        return {}
    info = raw.get("model_info") or {}
    caps = raw.get("capabilities") or []
    ctx = next((int(v) for k, v in info.items() if k.endswith(".context_length")), 0)
    params = next((int(v) for k, v in info.items() if k.endswith(".parameter_count")), 0)
    quant = str(raw.get("details", {}).get("quantization_level") or "")
    fam = str(raw.get("details", {}).get("family") or "")
    return {"caps": caps, "ctx": ctx, "params": params, "quant": quant, "family": fam}


def family(model: str) -> str:
    """'gemma4:e2b' → 'gemma4'；'qwen3-vl:2b' → 'qwen3-vl'。"""
    base = (model or "").split(":")[0].lower()
    for fam in sorted(FAMILY_PRIOR, key=len, reverse=True):
        if base == fam or base.startswith(fam):
            return fam
    if base.startswith("qwen3-vl"):
        return "qwen3-vl"
    return base


def gpu() -> dict:
    """显存实况（MB→GB）。没有 nvidia-smi 就返回空，路由会退化成"只看体积"。"""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6).stdout.strip().splitlines()
        tot, used, free = (float(x) for x in out[0].split(","))
        return {"total_gb": round(tot / 1024, 2), "used_gb": round(used / 1024, 2),
                "free_gb": round(free / 1024, 2)}
    except Exception:
        return {}


def _bench() -> dict:
    try:
        return json.loads(BENCH_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ---------------------------------------------------------------- 显存/上下文

def _weights_gb(model: str) -> float:
    """纯文本推理时真正要装进显存的权重体积。

    【实测修正】gemma4:e2b 的 `ollama list` 体积 4.6GB，看着塞进不 8GB 卡；
    但其中 0.9GB 是视觉投影器（clip 475M fp16），**跑文本时不加载**。
    实测该模型在只剩 3.9GB 空闲显存的卡上跑到 145+ tok/s，就是这条原因。
    所以带 vision 的模型要先把投影器从权重里扣掉，否则会被判成"塞不下"而降级误选。
    """
    size = next((m["size_gb"] for m in installed() if m["name"] == model), 0.0)
    if size <= 0:
        return 0.0
    caps = (show(model).get("caps") or [])
    if "vision" in caps:
        size = max(0.5, size - 0.9)
    return size


def kv_gb(weights_gb: float, ctx: int) -> float:
    return KV_GB_PER_KCTX_PER_GB_W * max(0.5, weights_gb) * (ctx / 1000.0)


def est_gb(model: str, ctx: int) -> float:
    """粗估跑这个模型要占多少显存：权重 + KV + 固定开销。"""
    w = _weights_gb(model)
    return round(w + kv_gb(w, ctx) + CTX_OVERHEAD_GB, 2)


def free_budget_gb() -> float:
    """可用于 LLM 的显存预算。

    两个修正（都是实测教训）：
    1. 适配器调 LLM 前会 `POST /free` 把 ComfyUI 的模型卸掉（见 `_comfy_yield`），
       所以选型时要按"卸完以后"的账算。否则 ComfyUI 常驻 4.5GB 时永远只有一个 2b
       能"塞得下"，好模型全被判死，等于白装。
    2. 但也不能假设全空：桌面合成 + 驱动要吃掉 1.6GB 左右（laptop 卡实测），
       再留 `GPU_RESERVE_GB` 余量，别把卡塞到 OOM。
    """
    g = gpu()
    if not g:
        return 0.0
    free = g["free_gb"] - GPU_RESERVE_GB
    if g["used_gb"] > 2.0:            # 有别的进程占卡（多半是 ComfyUI）
        free = max(free, g["total_gb"] - 1.6 - GPU_RESERVE_GB)
    return max(0.0, free)


def cpu_mode() -> bool:
    """本机是否被钉成"纯 CPU 跑 LLM"（`server.ollama_num_gpu = 0`）。

    为什么单列一个函数：显存账在 CPU 档下**完全不适用**。P29 现场就是 `num_gpu: '0'`
    （GPU 路径曾崩在 `CUDA error: device kernel image is invalid`），而 `fit_ctx` 只看
    显存 → gemma4:e4b 权重 6.6GB 比可用预算 5.2GB 大，直接被压到 2048 上下文。
    拆解一次要吃 4k 字提示词（≈2.6k token）+ 4k 输出，2048 会把它截成半截 JSON。
    CPU 档下改看内存（本机 63.6GB），够就按需求给满。
    """
    return (app_settings.get("server", "ollama_num_gpu") or "").strip() == "0"


def fit_ctx(model: str, want: int = MAX_CTX) -> int:
    """把 num_ctx 压到"塞得进显存"的最大值。

    这是这套链路里**最划算的一个旋钮**：同样是 qwen3:8b，40k 上下文要 11GB（46% 落 CPU、
    单次 >120s），压到 8k 就全上 GPU。上下文不是越大越好，够装提示词 + 输出预算就够。

    CPU 档（`num_gpu=0`）不走显存账：给满 `want`（上限 MAX_CTX），见 `cpu_mode()`。
    """
    want = int(max(MIN_CTX, min(want, MAX_CTX)))
    if cpu_mode():
        return int(want // 512 * 512)
    budget = free_budget_gb()
    if budget <= 0:
        return min(max(MIN_CTX, 4096), max(want, MIN_CTX))
    w = _weights_gb(model)
    if w == 0:
        return max(MIN_CTX, min(want, MAX_CTX))
    room = budget - w - CTX_OVERHEAD_GB
    if room <= 0:
        return MIN_CTX                      # 权重都塞不满 → 分页跑，上下文给最小
    ctx = int(room / (KV_GB_PER_KCTX_PER_GB_W * max(0.5, w)) * 1000)
    ctx = max(MIN_CTX, min(want, ctx, MAX_CTX))
    return int(ctx // 512 * 512)            # 对齐 512，避免每次算出零碎值导致重载


def need_ctx(chars: int, out_tokens: int = 4096) -> int:
    """按提示词字数推上下文：中文约 1.6 字/token，再留输出预算与 15% 余量。"""
    return int(max(MIN_CTX, min(MAX_CTX, (chars / 1.6 + out_tokens) * 1.15)))


# ---------------------------------------------------------------- 选型

def _score(model: str, role: str) -> tuple[float, str]:
    """角色适配分（越大越好）+ 理由。实测优先，没实测用家族先验。

    【视觉角色的特例】QC 不能用"文本 JSON 分"来排：实测 gemma4:e2b 文本结构化又准又快
    （json_ok=1.0 / 114 tok/s，是 qwen3.5:4b 的两倍），但拿它跑首帧质检会**系统性误杀**——
    对黏土定格的三张 PASS 帧里判掉两张，理由都是"要 3D 渲染，画面是手绘插画"这种画风误读。
    质检是"已经在守门的判据"，换模型必须拿人工比对的 `qc_ok` 说话，而不是文本分；
    没有这个数据时按家族信任顺序排，不给速度加分。
    """
    fam = family(model)
    spec = ROLE_SPEC[role]
    prior = FAMILY_PRIOR.get(fam, {"json": 0.5, "prose": 0.5})
    b = _bench().get(model) or {}
    if spec.get("vision_rank"):
        qc_ok = b.get("qc_ok")
        base = (float(qc_ok) * 100.0) if qc_ok is not None else prior["json"] * 100.0
        why = (f"人工比对 qc_ok={qc_ok}" if qc_ok is not None
               else f"无质检实测，按 {fam} 家族信任度排（不看文本速度分）")
        return base, why
    json_ok = b.get("json_ok")
    lj_ok = b.get("long_json_ok")
    tps = b.get("tps") or 0.0
    if spec["need_json"]:
        # 短 JSON（3 镜）与长 JSON（12 镜）分开算：真实拆解的失败模式是"漏镜"，
        # 3 镜题全对不代表 12 镜能交满（实测 qwen3.5:4b 12 镜题只给 3 镜）。
        if lj_ok is not None and json_ok is not None:
            w_long = 0.65 if role in ("breakdown", "plan") else 0.35
            base = ((json_ok * (1 - w_long) + lj_ok * w_long)) * 100.0
        else:
            base = (json_ok if json_ok is not None else prior["json"]) * 100.0
        # 速度进分：8GB 卡上 t/s 就是"能不能用"。上限 160 是防某一版快到失真
        # （实测 gemma4:e2b 114~212 t/s，qwen3.5:4b 55 t/s；原来上限写 40 会把两者拉平，
        #  结果"又快又准"的那个反而因为体积大被让位——这就背离了选型的初衷）。
        base += min(tps, 160.0) * 0.25
        # 长提示词场景（拆解/切镜）再给 prefill 加权：4k 字提示词的 prefill 差 8 倍
        # （实测 gemma4 3950 tok/s vs qwen3.5 503 tok/s），这一项直接决定"30s 还是 5 分钟"。
        if spec.get("prefill_w"):
            base += min(float(b.get("prefill_tps") or 0.0), 4000.0) * float(spec["prefill_w"])
        why = (f"实测 json_ok={json_ok}" if json_ok is not None
               else f"未实测，按 {fam} 家族先验 json={prior['json']}")
        if b.get("prefill_tps"):
            why += f"，{tps:.0f} tok/s / prefill {b['prefill_tps']:.0f}"
    else:
        base = prior["prose"] * 100.0
        if b.get("prose_ok") is not None:
            base = float(b["prose_ok"]) * 100.0
        base += min(tps, 160.0) * 0.15
        why = f"家族先验 prose={prior['prose']}"
        if b.get("prose_ok") is not None:
            why += f"，实测 prose_ok={b['prose_ok']}，{tps:.0f} tok/s"
    # 之前实测过"结构崩/复读"的模型直接扣分（bench 里写 notes）
    if b.get("broken"):
        base -= 150.0
        why += "；实测有结构崩坏记录"
    return base, why


def candidates(role: str) -> list[dict]:
    """该角色所有可用候选（已按分排序），含显存适配信息。给面板/接口用。"""
    spec = ROLE_SPEC[role]
    ins = installed()
    if not ins:
        return []
    banned = {b.strip() for b in (app_settings.get("llm", "ban") or "").split(",") if b.strip()}
    rank_w = float(spec.get("rank_weight", 12))
    budget = free_budget_gb()
    rows = []
    for m in ins:
        if m["name"] in banned or m["name"] in CHAT_BROKEN:
            continue
        meta = show(m["name"])
        caps = meta.get("caps") or []
        has_vision = ("vision" in caps) or bool(
            FAMILY_PRIOR.get(family(m["name"]), {}).get("vision"))
        if spec["need_vision"] and not has_vision:
            continue
        sc, why = _score(m["name"], role)
        # 家族先验顺序的微调：同分时按 prior 表先后（这一项是"经验信任"，qc 上权重最大）
        prior = spec["prior"]
        rank = next((i for i, p in enumerate(prior)
                     if m["name"] == p or m["name"].split(":")[0] == p.split(":")[0]), len(prior))
        ctx = fit_ctx(m["name"], need_ctx(spec["chars"]))
        est = est_gb(m["name"], ctx)
        rows.append({
            "model": m["name"], "size_gb": m["size_gb"], "vision": has_vision,
            "score": round(sc - rank * rank_w, 2), "prior_rank": rank, "why": why,
            "num_ctx": ctx, "est_gb": est,
            "fits_gpu": est <= max(budget, 0.01),
            "overflow_gb": round(max(0.0, est - budget), 2),
            "bench": _bench().get(m["name"]) or {},
        })
    rows.sort(key=lambda r: (-r["score"], r["overflow_gb"], r["size_gb"]))
    return rows


def pick(role: str, chars: int = 0) -> tuple[str, int, str]:
    """选一个角色该用的模型 → (model, num_ctx, 理由)。

    优先级：面板钉死 > 角色固定优先链（`prefer`，只认装了的）> 能全上显存的高分 > 全局默认档。
    永不抛异常：Ollama 挂了就返回配置里的默认名，让上层照旧报它自己的错。
    """
    spec = ROLE_SPEC.get(role) or ROLE_SPEC["script"]
    ins = {m["name"] for m in installed()}

    # 1) 面板钉死（且真的装了）
    want = (app_settings.get("llm", spec["setting"]) or "").strip()
    if want and want.lower() not in ("auto", ""):
        if not ins or want in ins:
            ctx = fit_ctx(want, need_ctx(chars or spec["chars"]))
            return want, ctx, f"面板指定 {role}_model={want}（num_ctx 按显存压到 {ctx}）"

    # 1.5) 角色固定优先链：默认档 → 备选档，写死顺序、不参与打分排序。
    #      为什么单独一层：这三件事（大纲/剧本/拆解）要的是"稳定出同一种东西"，
    #      不是"每次跑分最高的那个"。装了就按链走，一个都没装才往后面的逻辑落。
    prefer = [m for m in (spec.get("prefer") or []) if m]
    if prefer:
        for i, name in enumerate(prefer):
            if ins and name not in ins:
                continue
            ctx = fit_ctx(name, need_ctx(chars or spec["chars"]))
            tag = "默认档" if i == 0 else f"备选档 {i}"
            why = f"{spec['label']}：{tag} {name}"
            if i:
                why += f"（首选 {prefer[0]} 未安装）"
            why += f"，num_ctx {ctx}"
            return name, ctx, why

    rows = candidates(role)

    # 2) 不自动切的角色（script）：文笔没法自动评分，沿用全局档，路由只给推荐
    if not spec.get("auto", True):
        base = (app_settings.get("server", "ollama_model") or "").strip() or "gemma4:e4b"
        ctx = fit_ctx(base, need_ctx(chars or spec["chars"]))
        rec = rows[0]["model"] if rows else "—"
        return base, ctx, (f"{spec['label']}：默认沿用全局档 {base}"
                           f"（文笔不可自动评分；路由推荐 {rec}，要换请在 llm.script_model 写死）")

    if rows:
        # 能全上 GPU 的里面选分最高的；一个都塞不下时选"溢出最少"的
        #    （分页跑也比降到 2b 出垃圾强——但溢出量要真的小，不然就是 5 分钟一条）
        fit_rows = [r for r in rows if r["fits_gpu"]]
        best = (fit_rows or sorted(rows, key=lambda r: (r["overflow_gb"], -r["score"])))[0]
        note = (f"{spec['label']}：{best['why']}；"
                f"估 {best['est_gb']}GB / 可用 {free_budget_gb():.1f}GB"
                + ("" if best["fits_gpu"] else
                   f"（溢出 {best['overflow_gb']}GB，会分页，已压上下文）"))
        ctx = fit_ctx(best["model"], need_ctx(chars or spec["chars"]))
        return best["model"], ctx, note

    # 3) 全局默认档兜底（配置里那个名字）
    base = (app_settings.get("server", spec["fallback"]) or "").strip() \
        if spec["fallback"] else ""
    base = base or (app_settings.get("server", "ollama_model") or "").strip() or "gemma4:e4b"
    return base, max(MIN_CTX, min(MAX_CTX, need_ctx(chars or spec["chars"]))), \
        f"没有可用候选，回落全局档 {base}"


def report() -> dict:
    """给面板/接口的完整视图：每个角色的推荐 + 每个模型的适配分 + 实测数据。"""
    g = gpu()
    roles = {}
    for role, spec in ROLE_SPEC.items():
        model, ctx, why = pick(role)
        roles[role] = {"label": spec["label"], "model": model, "num_ctx": ctx,
                       "why": why, "candidates": candidates(role)[:6]}
    return {
        "ollama": OLLAMA_URL,
        "gpu": g,
        "free_budget_gb": round(free_budget_gb(), 2),
        "installed": installed(force=True),
        # 装了但被判定「chat 通道不可用」的：面板要能看到原因，而不是发现它凭空消失
        "unusable": [{"model": m["name"], "reason": CHAT_BROKEN[m["name"]]}
                     for m in installed(force=True) if m["name"] in CHAT_BROKEN],
        "roles": roles,
        "bench": _bench(),
        "bench_file": str(BENCH_FILE),
    }