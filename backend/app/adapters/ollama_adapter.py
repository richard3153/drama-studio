"""Ollama 适配器：剧本/拆解/续写走本地 LLM。"""
import asyncio
import json
import os
import re

import httpx

from ..config import OLLAMA_URL
from .. import settings as app_settings

_COMFY_BASE = os.getenv("COMFY_BASE", "http://127.0.0.1:8188")

# 【#306】首 token 看门狗：qwen3.5 的思考通道关不掉（think:false 只改输出字段），
# 提示词一长它可能在思考里空转，连接开着但一个 token 都不回。
# 90s 内连 thinking 都没吐，就当作卡死，立刻重试一次而不是白等到 600s。
FIRST_TOKEN_TIMEOUT = float(os.getenv("LLM_FIRST_TOKEN_TIMEOUT", "120"))
# 【#306 实测】显存被占（安卓模拟器 / ComfyUI 常驻）时这台 8G 卡掉到
# 1.7~4 t/s，4000 字的拆解提示词光 prefill 就要 1 分钟以上。
# 所以首 token 预算不能写死：按提示词长度估 prefill（3 t/s 保守档），
# 下限 120s、上限 480s，否则会把正常的慢 prefill 误判成卡死、反复重试反而更慢。
_PREFILL_TPS_FLOOR = 3.0


def _first_token_budget(*texts: str, floor: float | None = None) -> float:
    chars = sum(len(t or "") for t in texts)
    est = chars / 1.6 / _PREFILL_TPS_FLOOR      # 中文约 1.6 字/token
    return min(480.0, max(floor if floor is not None else FIRST_TOKEN_TIMEOUT, est))


async def _reset_runner(model: str) -> None:
    """卡死恢复：把模型从显存里踹掉，让下一次请求拉起干净的 runner。

    【#306 现场】卡死的那次连接里 ollama 进程 5 分钟只跑了 2 秒 CPU（等于没算），
    但连接一直 ESTABLISHED；手动 unload 之后同一提示词 63s 就正常出稿。
    说明 runner/slot 被前一次的僵尸请求占着，不踹掉就一直卡。
    """
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            await c.post(f"{OLLAMA_URL.rstrip('/')}/api/generate",
                         json={"model": model, "keep_alive": 0})
    except Exception:
        pass


async def _comfy_yield(max_wait: float = 60.0) -> None:
    """调 LLM 前先把 ComfyUI 的显存让出来（8GB 卡的硬约束）。

    【#193 实测】同一台 8GB 卡上：
      - ComfyUI 空闲时 qwen3.5:4b 跑 80 token 只要 4.8s（17.2 tok/s），加载 3 秒；
      - ComfyUI 出图中，连 80 token 的短请求都 300s 不返回（完全卡死，不是"慢"）。
    出图期间调 LLM 必然超时；拆解曾跑到 21 分钟、槽位补全必然超时，根因都在这。
    队列空闲时把 ComfyUI 模型 unload 掉（/free）让 LLM 独占显存；
    队列忙就等一会儿（最多 max_wait 秒），等不到照样发请求（上层有兜底）。
    """
    deadline = asyncio.get_event_loop().time() + max_wait
    while True:
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                q = (await c.get(f"{_COMFY_BASE}/queue")).json()
                busy = bool(q.get("queue_running")) or bool(q.get("queue_pending"))
                if not busy:
                    await c.post(f"{_COMFY_BASE}/free",
                                 json={"unload_models": True, "free_memory": True})
                    return
        except Exception:
            return  # ComfyUI 不一定在线；连不上就直跑 LLM
        if asyncio.get_event_loop().time() > deadline:
            return
        await asyncio.sleep(3)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def effective_model(role: str = "script", chars: int = 0) -> str:
    """当前生效的 LLM 档。

    【#394】以前就是"后台配置里那一个 ollama_model"，所有角色共用一个模型。
    现在交给 `llm_router.pick(role)`：按角色（剧本/拆解/切镜/质检/修补）+ 当前显存
    + 本机实测分来挑，面板里 `llm.<role>_model` 写了就钉死。
    Ollama 没起/一个模型都没装时，仍然回落到 `server.ollama_model`（默认 gemma4:e4b），
    行为与旧版一致，不会因为路由器自身出错把剧本环节拖死。
    """
    try:
        from ..services import llm_router
        model, _ctx, _why = llm_router.pick(role, chars)
        if model:
            return model
    except Exception:
        pass
    return (app_settings.get("server", "ollama_model") or "").strip() or "gemma4:e4b"


def ctx_for(model: str, chars: int = 0, want: int = 8192) -> int:
    """按显存给 num_ctx 收口（#394）。见 llm_router.fit_ctx 里的标定与取舍。"""
    try:
        from ..services import llm_router
        return llm_router.fit_ctx(model, min(want, llm_router.need_ctx(chars)))
    except Exception:
        return want


def _strip_think(text: str) -> str:
    """qwen3 思考模式输出剥离 <think>...</think>。"""
    return _THINK_RE.sub("", text).strip()


class OllamaAdapter:
    def __init__(self, base_url: str = OLLAMA_URL):
        self.base = base_url.rstrip("/")

    async def chat(self, prompt: str, *, system: str = "", model: str = "",
                   json_mode: bool = False, temperature: float = 0.7,
                   timeout: float | None = None, num_ctx: int = 8192,
                   num_predict: int | None = None,
                   disable_think: bool = True) -> str:
        model = (model or "").strip() or effective_model()
        # 【#394】上下文按显存+提示词长度收口：调用方仍可传 8192，但真装不下时
        # 会自动压到装得下的档——宁可变小，也不要"46% 落 CPU、单次 >120s"的白等
        # （qwen3:8b 默认 40k 那次事故）。压不动的极端情况留给 Ollama 自己分页。
        num_ctx = ctx_for(model, len(prompt or "") + len(system or ""), num_ctx)
        # 【#193 现场】超时原来写死 600s，拆解一次要出 12~25 镜 JSON（num_predict=12288），
        # 本地 4B 模型写满这段预算要 20 分钟以上 → 连接读超时 → 重试 3 次共 32 分钟，
        # 最后报错只有一个空的 "LLM 结构化输出失败:"（httpx.TimeoutException 的 str 是空串）。
        # 现在按输出预算自适应：8 token/s 保守估，下限 600s、上限 3600s。
        if timeout is None:
            timeout = max(600.0, min(3600.0, float(num_predict or 4096) / 8.0))
        payload = {
            "model": model,
            "stream": False,
            # 保留 2 分钟：模型加载实测只要 3 秒（17 tok/s），长时间占 3.4GB
            # 反而会把 ComfyUI 出图挤到 OOM / 极慢（8GB 卡）。
            "keep_alive": "2m",
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": prompt}],
            "options": {"temperature": temperature, "num_ctx": num_ctx},
        }
        # 显式给输出预算：不写 num_predict 时 Ollama 会一直写到上下文塞满，
        # 长 JSON（分镜拆解 12~18 镜）就是在这一步被切断成 Unterminated string。
        if num_predict:
            payload["options"]["num_predict"] = int(num_predict)
        # 【#322】num_gpu 可配：留空不写（Ollama 自动分层）。填 0 = 纯 CPU——
        # 现场 GPU 路径崩在 `CUDA error: device kernel image is invalid`，
        # CPU 档能保剧本/拆解/槽位这些文本环节继续跑通。
        _ng = (app_settings.get("server", "ollama_num_gpu") or "").strip()
        if _ng:
            try:
                payload["options"]["num_gpu"] = int(_ng)
            except ValueError:
                pass
        if json_mode:
            payload["format"] = "json"
        if disable_think:
            payload["think"] = False  # 新版 Ollama 支持关闭思考模式；旧版会忽略/报错则走降级
        await _comfy_yield()
        # 首 token 预算按提示词长度自适应（见 _first_token_budget）
        ft = _first_token_budget(prompt, system)
        try:
            try:
                content = await self._post_chat(payload, timeout, ft)
            except httpx.HTTPStatusError as e:
                if disable_think and e.response.status_code == 400:
                    payload.pop("think", None)
                    content = await self._post_chat(payload, timeout, ft)
                else:
                    raise
            except httpx.ReadTimeout as e:
                # 【#306】看门狗判定卡死：踹掉僵尸 runner 后重试一次，
                # system 末尾挂 /no_think 软开关（实测能把首 token 压到 0.1s）。
                if "first-token" not in str(e):
                    raise
                await _reset_runner(model)
                retry = json.loads(json.dumps(payload))
                msgs = retry.get("messages") or []
                if msgs and msgs[0].get("role") == "system":
                    msgs[0]["content"] = msgs[0]["content"].rstrip() + " /no_think"
                elif msgs:
                    msgs.insert(0, {"role": "system", "content": "/no_think"})
                content = await self._post_chat(retry, timeout, ft)
        except httpx.TimeoutException as e:
            # httpx 的超时异常 str 是空串，直接往上抛会让任务错误变成一句空的
            # "LLM 结构化输出失败:"，查不出是超时还是解析失败。
            raise RuntimeError(
                f"本地 LLM 超时：模型 {model} 在 {timeout:.0f}s 内没有返回"
                f"（num_ctx={num_ctx}，输出预算 {num_predict or '默认'}）。"
                f"拆解这类长 JSON 建议减少单次镜头数或换更快的模型") from e
        # 不再在这里整段 json.loads 校验：模型常把 JSON 包在 ```json 里，
        # 硬校验会把本来能被 _extract_json 救回来的输出直接判死。解析交给上层。
        return content

    async def _post_chat(self, payload: dict, timeout: float,
                         first_token_timeout: float = FIRST_TOKEN_TIMEOUT) -> str:
        """流式收 token。

        【#306 现场】非流式下整段等一条 JSON，模型把预算全烧在思考通道时
        连接一直开着、一个字节都不回：任务卡在 0.2 进度，600s 后只报
        "本地 LLM 超时"，看不出是"慢"还是"根本没吐字"。改成流式后可以
        用「首 token 看门狗」把这种卡死提前定性（默认 90s 无任何 token 即判卡死），
        顺便把 thinking 通道与正文分开收，只有 content 进返回值。
        """
        payload = dict(payload)
        payload["stream"] = True
        chunks: list[str] = []
        seen_any = False
        loop = asyncio.get_event_loop()
        t0 = loop.time()
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=15.0)) as c:
            async with c.stream("POST", f"{self.base}/api/chat", json=payload) as r:
                if r.status_code >= 400:
                    await r.aread()
                    r.raise_for_status()
                # 【#306 关键】不能靠 `async for` + 事后检查：完全没有字节时
                # aiter_lines 会一直挂在读上，看门狗根本没机会跑（实测卡了 10 分钟）。
                # 改成逐行 wait_for 轮询，每 15s 醒一次看有没有吐过东西。
                it = r.aiter_lines().__aiter__()
                while True:
                    try:
                        line = await asyncio.wait_for(anext(it), timeout=15.0)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        if not seen_any and loop.time() - t0 > first_token_timeout:
                            raise httpx.ReadTimeout("first-token watchdog")
                        continue
                    if not line.strip():
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    msg = d.get("message") or {}
                    if msg.get("thinking"):
                        seen_any = True
                    if msg.get("content"):
                        seen_any = True
                        chunks.append(msg["content"])
                    if d.get("done"):
                        break
                    if not seen_any and loop.time() - t0 > first_token_timeout:
                        raise httpx.ReadTimeout("first-token watchdog")
        return "".join(chunks)

    async def list_models(self) -> list[str]:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{self.base}/api/tags")
            r.raise_for_status()
            return [m["name"] for m in r.json().get("models", [])]
