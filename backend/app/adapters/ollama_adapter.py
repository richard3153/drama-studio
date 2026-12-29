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


# 【P44·2026-12-29】撞上限自动续写。用户口径："遇到模型文本上限，在新的里面自动续写"。
# 现象：Ollama 返回 `done_reason == "length"` 时，输出是被 num_predict 从中间砍断的——
# 大纲只收到 29 集、拆解 JSON 断在半个字符串上、剧本写到高潮就没了尾。旧行为把断稿当成品
# 返回，上层要么解析失败要么少内容，然后整段重跑（一次 20 分钟起）。
# 现在：把已写内容的尾部当 assistant 前缀，再要一次"从断点继续"，拼接后按轮次重复；
# 拼接前做重叠剪裁，避免模型重抄上一段。
_CONTINUE_INSTR = (
    "你上一段回答因为长度上限被截断了。请紧接着截断处继续写，不要重头开始、"
    "不要重复已经写过的内容、不要写任何说明或前缀，直接从下一个字写起，"
    "保持与上文相同的格式与语气。"
)
_CONTINUE_INSTR_JSON = (
    "你上一段 JSON 输出因为长度上限被截断了。请紧接着截断处继续输出剩余的 JSON 内容，"
    "不要重复已经输出过的部分、不要重新开新的 JSON 外壳、不要加代码块标记，"
    "直接从断点处的下一个字符继续。"
)


def _overlap_trim(prev: str, cont: str, min_k: int = 16, max_k: int = 1200) -> str:
    """剪掉续写中"重抄上段结尾"的重叠。

    模型被要求"接着写"时常常先复述最后一句；直接拼会出现同一句话两遍
    （散文里看得见，JSON 里直接解析失败）。这里取「上段后缀 == 续段前缀」的最长重合。
    """
    if not prev or not cont:
        return cont or ""
    hi = min(len(prev), len(cont), max_k)
    for k in range(hi, min_k - 1, -1):
        if prev.endswith(cont[:k]):
            return cont[k:]
    return cont


def _looks_restart(prev: str, cont: str) -> bool:
    """续段其实是"整篇重写"（开头与上段开头一致）——这种取更长的那份，别拼成两篇。"""
    head = (prev or "")[:60].strip()
    if not head or len(cont or "") < len(prev) * 0.6:
        return False
    return (cont or "").lstrip().startswith(head[:40])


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
                   disable_think: bool = True,
                   allow_split: bool = True) -> str:
        model = (model or "").strip() or effective_model()
        # 【#394】上下文按显存+提示词长度收口：调用方仍可传 8192，但真装不下时
        # 会自动压到装得下的档——宁可变小，也不要"46% 落 CPU、单次 >120s"的白等
        # （qwen3:8b 默认 40k 那次事故）。压不动的极端情况留给 Ollama 自己分页。
        num_ctx = ctx_for(model, len(prompt or "") + len(system or ""), num_ctx)
        # 【P44·2026-12-29】输入本身就装不下 → 分段处理（map-reduce，见 `_chunked`）。
        # 触发线 default 0.78：留给输出与模板的余量。切不动时按原样发，日志写明会被截。
        if allow_split and app_settings.as_bool("llm", "auto_chunk", True):
            try:
                from ..prompt_budget import est_tokens
                _ratio = float(app_settings.get("llm", "input_budget_ratio", 0.78) or 0.78)
                _need = est_tokens(prompt) + est_tokens(system)
                if _need > max(512, int(num_ctx * _ratio)):
                    _split_out = await self._chunked(
                        prompt, system, model=model, json_mode=json_mode,
                        temperature=temperature, num_ctx=num_ctx,
                        num_predict=num_predict, timeout=timeout,
                        disable_think=disable_think)
                    if _split_out is not None:
                        return _split_out
                    print(f"[分段] 输入 {_need} token 超过 num_ctx={num_ctx} 可用区，"
                          f"但没有可切的段落，按原样发送（尾部可能被截）", flush=True)
            except Exception as _e:
                print(f"[分段] 跳过：{_e}", flush=True)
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
        reason = ""
        try:
            try:
                content, reason = await self._post_chat(payload, timeout, ft)
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 400:
                    raise
                # 400 = Ollama 认定这次请求装不进 num_ctx。先按老办法去掉 `think` 重试
                # （新版模型不认这个字段时也报 400），仍然 400 就说明是长度问题。
                if disable_think and "think" in payload:
                    payload.pop("think", None)
                    try:
                        content, reason = await self._post_chat(payload, timeout, ft)
                        e = None
                    except httpx.HTTPStatusError as e2:
                        if e2.response.status_code != 400:
                            raise
                        e = e2
                # 【P44·2026-12-29】估算低于实际被 400 打回时，就地补一次分段兜底：
                # 宁可多跑几次，也不要整条任务因为"输入装不下"直接失败。
                if e is not None:
                    if allow_split and app_settings.as_bool("llm", "auto_chunk", True):
                        try:
                            _out = await self._chunked(
                                prompt, system, model=model, json_mode=json_mode,
                                temperature=temperature, num_ctx=num_ctx,
                                num_predict=num_predict, timeout=timeout,
                                disable_think=disable_think)
                        except Exception as _ce:
                            print(f"[分段] 400 兜底失败：{_ce}", flush=True)
                            _out = None
                        if _out is not None:
                            return _out
                    raise e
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
                content, reason = await self._post_chat(retry, timeout, ft)
        except httpx.TimeoutException as e:
            # httpx 的超时异常 str 是空串，直接往上抛会让任务错误变成一句空的
            # "LLM 结构化输出失败:"，查不出是超时还是解析失败。
            raise RuntimeError(
                f"本地 LLM 超时：模型 {model} 在 {timeout:.0f}s 内没有返回"
                f"（num_ctx={num_ctx}，输出预算 {num_predict or '默认'}）。"
                f"拆解这类长 JSON 建议减少单次镜头数或换更快的模型") from e
        # 【P44·2026-12-29】撞输出上限就自动续写（用户口径：在新的请求里接着写）。
        if reason == "length" and app_settings.as_bool("llm", "auto_continue", True):
            try:
                rounds = int(app_settings.get("llm", "continue_rounds", 3) or 3)
            except Exception:
                rounds = 3
            content = await self._continue_tail(
                payload, content, timeout=timeout, ft=ft,
                json_mode=json_mode, rounds=max(1, min(6, rounds)))
        # 不再在这里整段 json.loads 校验：模型常把 JSON 包在 ```json 里，
        # 硬校验会把本来能被 _extract_json 救回来的输出直接判死。解析交给上层。
        return content

    async def _continue_tail(self, payload: dict, content: str, *, timeout: float,
                             ft: float, json_mode: bool, rounds: int) -> str:
        """撞上限后续写并拼接（最多 `rounds` 轮）。

        做法：把已写内容的**尾部**（1500 字）当 assistant 消息塞回去，再补一句
        "紧接着断点继续、不要重复"，重新请求；把返回的增量按重叠剪裁后拼上。
        拼接而不是"重跑"的理由：重跑要花同样的 20 分钟，而且新一版未必更好。
        """
        total = content or ""
        for i in range(rounds):
            tail = total[-1500:]
            msgs = list(payload.get("messages") or []) + [
                {"role": "assistant", "content": tail},
                {"role": "user",
                 "content": _CONTINUE_INSTR_JSON if json_mode else _CONTINUE_INSTR},
            ]
            # 续写不再带 `format: json`：强制 JSON 外壳会让模型从 `{` 重新开头，
            # 拿到的就不是"断点后的字符"了。
            p = {k: v for k, v in payload.items() if k != "format"}
            p["messages"] = msgs
            try:
                piece, reason = await self._post_chat(p, timeout, ft)
            except Exception as e:
                print(f"[续写] 第 {i + 1} 轮失败，保留已收内容：{e}", flush=True)
                break
            piece = _strip_think(piece or "")
            if not piece.strip():
                print(f"[续写] 第 {i + 1} 轮空返回，停止", flush=True)
                break
            if _looks_restart(total, piece):
                # 模型整篇重写：取更长的那份，不再拼接
                if len(piece) > len(total):
                    print(f"[续写] 第 {i + 1} 轮判定为整篇重写，采用新版"
                          f"（{len(total)} → {len(piece)} 字）", flush=True)
                    total = piece
                else:
                    print(f"[续写] 第 {i + 1} 轮判定为整篇重写且更短，丢弃", flush=True)
                    break
            else:
                delta = _overlap_trim(total, piece)
                if not delta.strip():
                    print(f"[续写] 第 {i + 1} 轮无增量（重叠剪裁后为空），停止", flush=True)
                    break
                total += delta
                print(f"[续写] 第 {i + 1} 轮 +{len(delta)} 字，累计 {len(total)} 字"
                      f"（done_reason={reason or 'stop'}）", flush=True)
            if reason != "length":
                break
        return total

    async def _chunked(self, prompt: str, system: str, *, model: str, json_mode: bool,
                       temperature: float, num_ctx: int, num_predict: int | None,
                       timeout: float | None, disable_think: bool) -> str | None:
        """输入超上下文时的分段处理（map-reduce）。

        只切**最长的那一段**（段落 = `\\n\\n` 分隔），其余文本当"指令/背景"原样保留；
        每段单独跑一次同样的任务，最后再要一次"合并成一份结果"。
        切不动（整段没有空行 / 太短）时返回 None，交回调用方走原来的单次请求。
        """
        try:
            from ..prompt_budget import est_tokens
        except Exception:
            return None
        paras = (prompt or "").split("\n\n")
        if len(paras) < 2:
            return None
        li = max(range(len(paras)), key=lambda i: len(paras[i]))
        material = paras[li]
        if len(material) < 900:
            return None
        head = "\n\n".join(p for i, p in enumerate(paras) if i != li)
        # 每段留给模型的推理空间：预算按 num_ctx 的 45%，中文约 0.95 token/字
        chunk_chars = max(900, int(num_ctx * 0.45 / 0.95))
        parts: list[str] = []
        cur = ""
        for line in material.splitlines(keepends=True):
            if cur and len(cur) + len(line) > chunk_chars:
                parts.append(cur)
                cur = ""
            cur += line
        if cur:
            parts.append(cur)
        if len(parts) < 2:
            return None
        if len(parts) > 8:
            # 段数太多会把总耗时放大到不可接受：按等长合并回 8 段，宁可每段接近上限
            merged, step = [], (len(parts) + 7) // 8
            for i in range(0, len(parts), step):
                merged.append("".join(parts[i:i + step]))
            parts = merged
        k = len(parts)
        print(f"[分段] 输入 {est_tokens(prompt)} token 超过 num_ctx={num_ctx} 的可用区，"
              f"切成 {k} 段分别处理后再合并", flush=True)
        outs: list[str] = []
        for i, part in enumerate(parts, start=1):
            marker = (f"\n\n【材料第 {i}/{k} 段】下面只给你这段材料，"
                      f"请只针对这一段完成上面要求的任务，不要总结整篇、不要写说明。\n")
            try:
                out = await self.chat(head + marker + part, system=system, model=model,
                                      json_mode=json_mode, temperature=temperature,
                                      timeout=timeout, num_ctx=num_ctx,
                                      num_predict=num_predict,
                                      disable_think=disable_think, allow_split=False)
            except Exception as e:
                print(f"[分段] 第 {i}/{k} 段失败：{e}", flush=True)
                outs.append(f"（第 {i} 段处理失败：{e}）")
                continue
            outs.append(out)
            print(f"[分段] 第 {i}/{k} 段完成，{len(out)} 字", flush=True)
        merge_prompt = (
            f"{head}\n\n【分段处理结果（共 {k} 段）】\n"
            + "\n\n".join(f"--- 第 {i} 段 ---\n{o}" for i, o in enumerate(outs, 1))
            + "\n\n请把上面各段结果合并成一份完整、连贯、彼此不重复的最终结果，"
              "严格保持原任务要求的格式（要求 JSON 就只输出一个合法 JSON，"
              "要求分集列表就继续编号）。只输出结果本身，不要写合并说明。"
        )
        print(f"[分段] 开始合并（输入 {est_tokens(merge_prompt)} token）", flush=True)
        merged = await self.chat(merge_prompt, system=system, model=model,
                                 json_mode=json_mode, temperature=temperature,
                                 timeout=timeout, num_ctx=num_ctx,
                                 num_predict=num_predict,
                                 disable_think=disable_think, allow_split=False)
        print(f"[分段] 合并完成，{len(merged)} 字", flush=True)
        return merged

    async def _post_chat(self, payload: dict, timeout: float,
                         first_token_timeout: float = FIRST_TOKEN_TIMEOUT) -> tuple[str, str]:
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
        done_reason = ""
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
                        # 【P44】收下结束原因：`length` = 撞输出上限被砍断，需要续写。
                        done_reason = str(d.get("done_reason") or "")
                        break
                    if not seen_any and loop.time() - t0 > first_token_timeout:
                        raise httpx.ReadTimeout("first-token watchdog")
        return "".join(chunks), done_reason

    async def list_models(self) -> list[str]:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{self.base}/api/tags")
            r.raise_for_status()
            return [m["name"] for m in r.json().get("models", [])]
