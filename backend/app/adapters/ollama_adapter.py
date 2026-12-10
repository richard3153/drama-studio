"""Ollama 适配器：剧本/拆解/续写走本地 LLM。"""
import asyncio
import json
import os
import re

import httpx

from ..config import OLLAMA_URL
from .. import settings as app_settings

_COMFY_BASE = os.getenv("COMFY_BASE", "http://127.0.0.1:8188")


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


def effective_model() -> str:
    """当前生效的 LLM 档：后台配置面板 > 适配器默认（qwen3.5:4b）。"""
    return (app_settings.get("server", "ollama_model") or "").strip() or "qwen3.5:4b"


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
        if json_mode:
            payload["format"] = "json"
        if disable_think:
            payload["think"] = False  # 新版 Ollama 支持关闭思考模式；旧版会忽略/报错则走降级
        await _comfy_yield()
        try:
            try:
                content = await self._post_chat(payload, timeout)
            except httpx.HTTPStatusError as e:
                if disable_think and e.response.status_code == 400:
                    payload.pop("think", None)
                    content = await self._post_chat(payload, timeout)
                else:
                    raise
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

    async def _post_chat(self, payload: dict, timeout: float) -> str:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.post(f"{self.base}/api/chat", json=payload)
            r.raise_for_status()
            return r.json()["message"]["content"]

    async def list_models(self) -> list[str]:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{self.base}/api/tags")
            r.raise_for_status()
            return [m["name"] for m in r.json().get("models", [])]
