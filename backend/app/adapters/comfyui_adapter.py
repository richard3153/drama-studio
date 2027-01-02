"""ComfyUI 适配器（D 范式为主 + B 局部覆盖为辅）。

D 范式：加载 API 格式 workflow JSON 模板 → 按 class_type 结构化定位关键节点
       （Loader / KSampler / SaveImage，prompt 节点经 KSampler 输入引用解析）
       → 结构化替换参数 → POST /prompt → 轮询 /history → /view 下载产物。
B 能力：OverrideSpec 支持任意 class_type 参数覆盖（运行时换模型档、改分辨率等）。

OverrideSpec 语法（值 = None 表示删除该输入键）：
  "CheckpointLoaderSimple.ckpt_name": "xxx.safetensors"
  "positive_text": "..."        # 自动解析 KSampler.positive 引用的 CLIPTextEncode
  "negative_text": "..."
  "KSampler.seed": 123
  "EmptyLatentImage.width": 832
  "EmptyLatentImage.batch_size": None
  "positive_text@1": "..."      # 多个同类节点时按索引
"""
import asyncio
import contextlib
import json
import random
import time
import uuid
from pathlib import Path

import httpx

from ..config import COMFYUI_URL, WORKFLOW_DIR

# ---------------------------------------------------------------- 生成中预览
# 【#309 借鉴 tela 的 `--preview`（TAEH3 9.9MB INT8 在终端里出生成途中的画）】
# ComfyUI 只有启动时带 `--preview-method auto|latent2rgb|taesd` 才会往 /ws 推二进制
# 预览帧（默认 none，所以我们以前收到二进制直接 continue 丢掉了）。
# 帧格式：4 字节小端事件类型（1=预览）+ 4 字节图片类型 + PNG/JPEG 字节。
# 落盘只保留"最后一帧"，节流 1.2s/帧 —— 用途是给前端看"它正在画什么"，
# 不做任何质检（预览是潜空间近似解码，细节不可信）。
PREVIEW_DIR = Path(__file__).resolve().parents[2] / "data" / "_preview"
_LAST_PREVIEW: dict = {"path": None, "ts": 0.0, "prompt_id": ""}

# ---------------------------------------------------------------- 单卡闸门（#326）
# 队列层已经有串行锁，但它只管**经过任务队列**的调用。预览、脚本修正、同步接口
# 这些直接调 adapter 的路径绕过了队列；两条 i2v 同时提交时，8G 卡会在主模型与
# 文本编码器之间反复换页，表现就是"一起跑、一起超时/中断"（P18 手工逐镜并发实测）。
# 这里是最后一层兜底：进程内同一时刻只允许一个 ComfyUI prompt 在飞。
# 按事件循环分别建锁（asyncio.Lock 绑循环，跨循环复用会在 Python 3.10+ 直接报错）。
_GATES: dict[int, asyncio.Lock] = {}
_GATE_INFO: dict = {"holder": "", "since": 0.0, "waits": 0}

# 【#384】轮询用的长连客户端（懒建、按事件循环绑定）。
# 原来 while 循环里 `async with httpx.AsyncClient(...)` **每 2 秒建一次**：
# 每建一次都会走 `ssl.create_default_context()`（读 Windows 证书库 + OpenSSL 初始化）。
# 本机 CPython 3.13 runtime 在这条路径上会随机 `Windows fatal exception: access violation`
# 把整个后端打死（实测第 2–3 张锚点图时整进程消失，前端只看到"服务重启导致中断"）。
# 复用同一个 client 后，SSL 上下文全进程只建一次，崩溃暴露面从"每 2 秒一次"降到"启动一次"，
# 顺带省掉每轮 2 次 TLS 初始化的开销。
_POLL_CLIENT: dict = {"client": None, "loop": None}


def _poll_client(timeout) -> httpx.AsyncClient:
    loop = asyncio.get_event_loop()
    cli = _POLL_CLIENT["client"]
    if cli is None or cli.is_closed or _POLL_CLIENT["loop"] is not loop:
        cli = httpx.AsyncClient(timeout=timeout,
                                limits=httpx.Limits(max_connections=4,
                                                    max_keepalive_connections=4))
        _POLL_CLIENT["client"] = cli
        _POLL_CLIENT["loop"] = loop
    return cli


def _gate_for_loop() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lk = _GATES.get(id(loop))
    if lk is None:
        lk = asyncio.Lock()
        _GATES[id(loop)] = lk
    return lk


def gpu_gate_status() -> dict:
    """闸门状态（面板/排查用）：有没有在跑、谁在跑、等了几次。"""
    return {"busy": any(lk.locked() for lk in _GATES.values()), **_GATE_INFO}


@contextlib.asynccontextmanager
async def _xproc_gpu(label: str = ""):
    """整机显卡锁（#429m）：跨进程，见 `scheduler/gpu_lockfile` 的说明。

    进程内的两道锁（队列 `_heavy_lock`、本文件的 `_GATES`）都只覆盖本后端进程；
    本机真实打崩的两次都是**跨进程**的——手工探针脚本与后端任务同时提交，
    或多个残留探针互相 `queue clear`。这里补上整机那一层。

    等不到就抛 ComfyUIError（→ 队列标 interrupted，可「继续」），
    不做"等不到也硬上"：硬上正是要防的那件事。
    """
    from .. import settings as _S
    from ..scheduler import gpu_lockfile as _GL
    try:
        wait = float(_S.get("server", "gpu_lock_wait_s", 300) or 300)
    except (TypeError, ValueError):
        wait = 300.0
    try:
        async with _GL.hold(label or "comfy", kind="comfy", wait_s=wait):
            yield
    except _GL.GpuBusy as e:
        raise ComfyUIError(str(e)) from e


def latest_preview(max_age: float = 900.0) -> Path | None:
    """最近一帧预览图；超过 max_age 视为过期（不返回旧任务的残帧）。

    年龄按**文件 mtime** 算，而不是只看进程内时间戳：后端重启后进程状态清空，
    但 last.png 还在，用 mtime 判新旧不会把昨天跑完那单的残帧当成"正在画"。
    """
    p = _LAST_PREVIEW.get("path") or str(PREVIEW_DIR / "last.png")
    try:
        pp = Path(str(p))
        if not pp.exists():
            return None
        if time.time() - pp.stat().st_mtime > max_age:
            return None
        return pp
    except Exception:
        return None

# ComfyUI 常见节点角色映射（结构化定位用）
SAMPLERS = {"KSampler", "KSamplerAdvanced", "SamplerCustom", "SamplerCustomAdvanced"}
IMAGE_SAVERS = {"SaveImage", "SaveImageWebsocket", "SaveAnimatedWEBP", "VHS_VideoCombine"}
AUDIO_SAVERS = {"SaveAudio", "SaveAudioMP3", "SaveAudioOpus", "SaveAudioFlac"}


def _stall_exceeded(alive: bool, idle_s: float, stall_min: float, ever: bool = False) -> bool:
    """无进度看门狗判定（2026-12-05，2026-12-07 修 ws 掉线盲区）。

    alive 表示 ComfyUI 的 /ws 还连着。原实现只在 alive=True 时判死，理由是
    "ws 断开靠轮询失败兜底"。现场证明这条兜底不成立：H3 长采样中途 ws 掉线后
    poll 一直 200（ComfyUI 活着），任务于是无限等下去——项目 7 冒烟测试里
    一条 3 秒视频跑到 70 分钟仍停在"采样 2/4"，`/interrupt` 也没反应，只能人工杀进程。

    现在按"有没有过事件"分层：
      · 曾经收到过 ws 事件（ever=True）→ 不管 ws 现在是否还连着，只要停满 stall_min
        就判 hang（进度确实停了，继续等只是白占 GPU）；
      · 从未收到过任何事件（ever=False）→ 不按 stall 判死，交给调用方的墙钟上限兜底，
        避免"老版本 ComfyUI 没有 ws、任务其实在健康跑"被误杀。
    """
    if stall_min <= 0 or idle_s <= stall_min * 60:
        return False
    return bool(alive) or bool(ever)
VIDEO_SAVERS = {"SaveVideo", "SaveWEBM", "SaveAnimatedWEBP"}
LOADERS = {"CheckpointLoaderSimple", "CheckpointLoader", "UnetLoaderGGUF",
           "CLIPLoader", "CLIPLoaderGGUF", "VAELoader", "LoraLoader"}


class ComfyUIError(RuntimeError):
    pass


def _brief_prompt_error(text: str) -> str:
    """把 ComfyUI 提交时的 400 校验失败翻成人话（#191，借鉴 Tela 的错误分层）。

    ComfyUI 拒绝 prompt 时返回一大坨 JSON：节点号 / 错误类型 / 一长串候选模型名。
    原实现直接 `f"/prompt 失败 {code}: {text[:500]}"` 甩给用户，看着像程序崩了；
    实际九成以上是「模型名不对（改名/没装/子目录变了）」，用户只需要知道是哪个
    字段、想要哪个文件、去哪装。这里按 node_errors 逐条抽出「节点类型 → 字段 → 值」，
    能认出这种情况就给中文指引，其余情况保留原文前 200 字便于排查。
    """
    try:
        data = json.loads(text)
    except Exception:
        return text[:300]

    _FIELD_DIR = {
        "unet_name": "models/diffusion_models 或 models/unet",
        "ckpt_name": "models/checkpoints",
        "vae_name": "models/vae",
        "clip_name": "models/text_encoders 或 models/clip",
        "clip_name1": "models/text_encoders",
        "clip_name2": "models/text_encoders",
        "lora_name": "models/loras",
        "control_net_name": "models/controlnet",
        "model_name": "models/upscale_models",
    }
    lines: list[str] = []
    for node_id, node in (data.get("node_errors") or {}).items():
        ntype = node.get("class_type") or f"节点{node_id}"
        for err in node.get("errors") or []:
            detail = str(err.get("details") or err.get("message") or "")
            # details 形如：unet_name: 'xxx.safetensors' not in [...]
            field, _, rest = detail.partition(":")
            field = field.strip()
            val = ""
            if "'" in rest:
                val = rest.split("'")[1]
            if err.get("type") == "value_not_in_list" and field in _FIELD_DIR:
                lines.append(
                    f"{ntype} 的 {field} 找不到 “{val}”：ComfyUI 的 "
                    f"{_FIELD_DIR[field]} 里没有这个文件（可能改名/未下载/换了子目录）")
            elif err.get("type") == "required_input_missing":
                lines.append(f"{ntype} 缺少必填输入 {detail[:80]}")
            else:
                lines.append(f"{ntype}：{detail[:120]}")
    if lines:
        return "；".join(lines[:4])
    msg = (data.get("error") or {})
    if isinstance(msg, dict):
        m = msg.get("message") or msg.get("type") or ""
        if m:
            return str(m)[:200]
    return text[:200]


def _brief_exec_error(status: dict) -> str:
    """从 ComfyUI 的 status.messages 里取最有用的一行。

    原始 messages 里塞着整段 traceback（有时还带权重张量 dump，几十 KB），
    直接灌进 stage/error 会把前端任务栏撑爆、也看不出到底哪个节点错了。
    这里只留「节点类型 + 异常类型 + 异常消息」。
    """
    for m in status.get("messages") or []:
        if isinstance(m, (list, tuple)) and len(m) == 2 and m[0] == "execution_error":
            d = m[1] or {}
            node_type = d.get("node_type") or f"node{d.get('node_id', '?')}"
            etype = d.get("exception_type") or ""
            emsg = str(d.get("exception_message") or "").strip().splitlines()[0] if d.get("exception_message") else ""
            return f"{node_type} 节点失败 {etype}: {emsg[:180]}"
    return "未知节点错误（ComfyUI 未返回 execution_error 详情）"


class ComfyUIAdapter:
    def __init__(self, base_url: str = COMFYUI_URL):
        self.base = base_url.rstrip("/")
        self.client_id = str(uuid.uuid4())

    # ---------- 模板加载与解析（D 范式） ----------

    @staticmethod
    def load_template(name: str) -> dict:
        p = WORKFLOW_DIR / name
        if not p.exists():
            raise FileNotFoundError(f"workflow 模板不存在: {p}")
        wf = json.loads(p.read_text(encoding="utf-8"))
        if "nodes" in wf and "links" in wf:
            raise ValueError("这是 UI 格式工作流，请在 ComfyUI 用『导出(API)』保存 API 格式")
        return wf

    @staticmethod
    def index_by_class(wf: dict) -> dict[str, list[str]]:
        idx: dict[str, list[str]] = {}
        for nid, node in wf.items():
            # 【#403f】模板里可能带 "_comment"/"_note" 这类字符串说明项（人写的备注），
            # 不能当成节点去 .get()，否则整个模板一提交就 AttributeError。
            if not isinstance(node, dict):
                continue
            idx.setdefault(node.get("class_type", ""), []).append(nid)
        return idx

    @staticmethod
    def _resolve_prompt_nodes(wf: dict, idx: dict) -> tuple[str | None, str | None]:
        """从任一 KSampler 的 positive/negative 输入引用解析出提示词节点 id。
        Wan 双帧链路里 sampler 的 conditioning 来自 WanFirstLastFrameToVideo，
        需要顺着 link 继续往回找真正的 CLIPTextEncode（条件节点本身没有文本字段）。"""
        pos = neg = None
        for cls in SAMPLERS:
            for nid in idx.get(cls, []):
                ref = wf[nid].get("inputs", {}).get("positive")
                if isinstance(ref, list) and ref:
                    pos = ref[0]
                ref = wf[nid].get("inputs", {}).get("negative")
                if isinstance(ref, list) and ref:
                    neg = ref[0]
                if pos or neg:
                    return (ComfyUIAdapter._walk_to_text(wf, pos, "positive"),
                            ComfyUIAdapter._walk_to_text(wf, neg, "negative"))
        # SamplerCustomAdvanced 家族没有 positive/negative：它的 conditioning 挂在 guider 上
        # （DualModelGuider / BasicGuider）。Ideogram 4 本地链就是这种结构，多走一层。
        for cls in ("SamplerCustomAdvanced", "SamplerCustom"):
            for nid in idx.get(cls, []):
                g = wf[nid].get("inputs", {}).get("guider")
                if not (isinstance(g, list) and g and g[0] in wf):
                    continue
                gin = wf[g[0]].get("inputs", {})
                pos = gin["positive"][0] if isinstance(gin.get("positive"), list) and gin["positive"] else None
                neg = gin["negative"][0] if isinstance(gin.get("negative"), list) and gin["negative"] else None
                if pos or neg:
                    return (ComfyUIAdapter._walk_to_text(wf, pos, "positive"),
                            ComfyUIAdapter._walk_to_text(wf, neg, "negative"))
        return pos, neg

    @staticmethod
    def _walk_to_text(wf: dict, nid: str | None, prefer: str = "positive",
                      depth: int = 0) -> str | None:
        """顺着 conditioning 链路找到带文本字段的节点（最多 4 层）。
        prefer 决定优先沿 positive 还是 negative 的 link 走，避免正负两类
        条件都被解析到同一个文本节点。"""
        if not nid or depth > 4 or nid not in wf:
            return nid
        node = wf[nid]
        inputs = node.get("inputs", {})
        for f in ("text", "prompt", "positive", "negative"):
            v = inputs.get(f)
            if isinstance(v, str):
                return nid
        order = [prefer] + [k for k in ("positive", "negative", "conditioning",
                                        "conditioning_1", "conditioning_2")
                            if k != prefer]
        for f in order:
            v = inputs.get(f)
            if isinstance(v, list) and v:
                found = ComfyUIAdapter._walk_to_text(wf, v[0], prefer, depth + 1)
                if found:
                    return found
        return nid

    # 提示词节点可能出现的文本字段（QwenImage 系用 prompt/negative_prompt）
    PROMPT_FIELDS_POS = ("text", "prompt", "positive")
    PROMPT_FIELDS_NEG = ("text", "negative_prompt", "negative")

    @classmethod
    def _set_prompt(cls, node: dict, value: str, fields: tuple[str, ...]):
        for f in fields:
            if f in node.get("inputs", {}):
                node["inputs"][f] = value
                return True
        # 兜底：写入第一个字符串型输入
        for k, v in node.get("inputs", {}).items():
            if isinstance(v, str):
                node["inputs"][k] = value
                return True
        return False

    # 潜空间节点别名：不同底模家族用不同 EmptyLatent 节点，
    # 业务层统一写 "EmptyLatentImage.width"，这里按家族自动映射
    LATENT_ALIASES = {
        "EmptyLatentImage": ("EmptyLatentImage", "EmptyFlux2LatentImage", "EmptySD3LatentImage"),
    }

    # 【#397】视频首帧节点别名：Wan2.2 TI2V-5B 用 Wan22ImageToVideoLatent（单输出 latent，
    # 没有 end_image），与 14B 的 WanFirstLastFrameToVideo（三输出 pos/neg/latent）签名不同。
    # 业务层统一写 "WanFirstLastFrameToVideo.width/height/length"，这里按家族映射过去，
    # 于是 5B 档不用在 shot_service 里再开一条分支。
    NODE_ALIASES = {
        "WanFirstLastFrameToVideo": ("WanFirstLastFrameToVideo", "Wan22ImageToVideoLatent"),
    }

    def apply_overrides(self, wf: dict, overrides: dict) -> dict:
        """D 范式核心：按 class_type 结构化覆盖，不依赖节点编号。"""
        idx = self.index_by_class(wf)
        pos_id, neg_id = self._resolve_prompt_nodes(wf, idx)

        for key, value in overrides.items():
            key = key.strip()
            if key == "positive_text":
                if not pos_id:
                    raise ComfyUIError("模板中未找到 KSampler→positive 提示词节点")
                if not self._set_prompt(wf[pos_id], value, self.PROMPT_FIELDS_POS):
                    raise ComfyUIError(f"提示词节点 {wf[pos_id]['class_type']} 无文本字段")
                continue
            if key == "negative_text":
                if not neg_id:
                    raise ComfyUIError("模板中未找到 KSampler→negative 提示词节点")
                if not self._set_prompt(wf[neg_id], value, self.PROMPT_FIELDS_NEG):
                    raise ComfyUIError(f"提示词节点 {wf[neg_id]['class_type']} 无文本字段")
                continue

            if "@" in key:
                # 格式：Class@序号.字段（如 UnetLoaderGGUF@1.unet_name）
                cls, rest = key.split("@", 1)
                sel, _, field = rest.partition(".")
                n = int(sel or 0)
            else:
                cls, field = key.split(".", 1) if "." in key else (key, "")
                n = 0

            ids = idx.get(cls)
            if not ids and cls in self.LATENT_ALIASES:
                # 家族别名：EmptyLatentImage → EmptyFlux2LatentImage 等
                for alias in self.LATENT_ALIASES[cls]:
                    if alias in idx:
                        cls, ids = alias, idx[alias]
                        break
            if not ids and cls in self.NODE_ALIASES:
                for alias in self.NODE_ALIASES[cls]:
                    if alias in idx:
                        cls, ids = alias, idx[alias]
                        break
            if not ids:
                raise ComfyUIError(f"模板中不存在节点 class_type={cls}")
            nid = ids[n] if n < len(ids) else ids[-1]
            node_inputs = wf[nid]["inputs"]
            if field and field not in node_inputs:
                # value is None = 要求"摘掉这个输入"。节点本来就没有该字段（如 5B 的
                # Wan22ImageToVideoLatent 没有 end_image）时视为已满足，静默跳过。
                if value is None:
                    continue
                raise ComfyUIError(f"节点 {cls} 无输入字段 {field}（现有: {list(node_inputs)}）")
            if field:
                if value is None:
                    node_inputs.pop(field, None)
                else:
                    node_inputs[field] = value
            else:
                node_inputs.update(value or {})
        return wf

    # ---------- 执行 ----------

    async def _abort_prompt(self, prompt_id: str):
        """放弃等待时把 ComfyUI 侧一起收尾：pending 删掉，正在跑就中断。

        没有这步就是本轮"任务停住"的根因：adapter 超时/失联抛错后，ComfyUI 仍在
        算那个没人等的 prompt（8G 上一条 H3 视频 15-30 分钟），后端又提交下一个
        → 队列越堆越深、GPU 一直 100%、每个请求都把排队时间算进自己的超时预算，
        于是首帧 900s 永远不够，永远超时、永远不落终态。
        """
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                await c.post(f"{self.base}/queue", json={"delete": [prompt_id]})
                q = (await c.get(f"{self.base}/queue")).json()
                running = [it[1] for it in q.get("queue_running", [])]
                if prompt_id in running:
                    await c.post(f"{self.base}/interrupt")
        except Exception:
            pass

    async def purge_queue(self) -> int:
        """清空 ComfyUI 队列（中断当前执行 + 删所有 pending），返回清掉的条数。

        只在"后端没有任何正在跑的任务"时调用（进程刚重启、DB 已全部收尸为
        interrupted），此时队列里的 prompt 一定没人认领。
        """
        cleared = 0
        try:
            async with httpx.AsyncClient(timeout=10) as c:
                q = (await c.get(f"{self.base}/queue")).json()
                pend = [it[1] for it in q.get("queue_pending", [])]
                run = [it[1] for it in q.get("queue_running", [])]
                if run:
                    await c.post(f"{self.base}/interrupt")
                    cleared += len(run)
                if pend:
                    await c.post(f"{self.base}/queue", json={"delete": pend})
                    cleared += len(pend)
        except Exception:
            pass
        return cleared

    async def _await_server(self, timeout: float = 900.0, on_stage=None) -> None:
        """提交前等 ComfyUI 就绪。

        8G 上 H3 长采样会把 ComfyUI 进程打崩，守护重启要 7-14 分钟；用户此刻点
        「继续」如果直接提交，只会立刻再撞一次 connection failed，看着像"怎么点都报错"。
        这里把等待吃掉：就绪了再提交，等待时间不计入任务自身的推理 timeout。
        """
        t0 = asyncio.get_event_loop().time()
        announced = False
        while True:
            try:
                async with httpx.AsyncClient(timeout=5) as c:
                    await c.get(f"{self.base}/system_stats")
                return
            except httpx.HTTPError:
                if asyncio.get_event_loop().time() - t0 > timeout:
                    raise ComfyUIError(
                        f"连不上 ComfyUI（{self.base} 无响应）：等待 {int(timeout)}s 仍未就绪，"
                        "请检查 ComfyUI 是否在运行")
                if not announced and on_stage:
                    on_stage("ComfyUI 未就绪，等待其启动（守护会自动拉起，冷启动约 7-14 分钟）")
                    announced = True
                await asyncio.sleep(15)

    async def _history_all(self, limit: int = 5) -> dict:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=120.0)) as c:
            return (await c.get(f"{self.base}/history?max_items={limit}")).json()

    async def _queue_idle(self) -> bool:
        async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=60.0)) as c:
            q = (await c.get(f"{self.base}/queue")).json()
        return not q.get("queue_running") and not q.get("queue_pending")

    async def _prompt_still_queued(self, prompt_id: str) -> bool:
        """这个 prompt 是否还在 ComfyUI 队列里（running 或 pending）。"""
        async with httpx.AsyncClient(timeout=httpx.Timeout(10, read=60.0)) as c:
            q = (await c.get(f"{self.base}/queue")).json()
        for it in (q.get("queue_running") or []) + (q.get("queue_pending") or []):
            if isinstance(it, (list, tuple)) and len(it) > 1 and it[1] == prompt_id:
                return True
        return False

    async def queue_state(self) -> dict:
        """当前队列快照（面板重启 ComfyUI 前判断是否忙）。"""
        async with httpx.AsyncClient(timeout=10) as c:
            return (await c.get(f"{self.base}/queue")).json()

    async def run(self, *args, **kwargs):
        """进程级单卡闸门（#326）：不论谁调用，同一时刻只有一个 prompt 在跑。

        队列层的串行锁按任务类型判定，走的是 `run_task`；这里再兜一层的原因见
        文件头 `_GATES` 的注释。等锁期间不写 stage（调用方自己会推"等待 GPU"），
        但会把 `_GATE_INFO["waits"]` 记一笔，面板上能看出"被谁挡过"。
        """
        gate = _gate_for_loop()
        if gate.locked():
            _GATE_INFO["waits"] = int(_GATE_INFO.get("waits") or 0) + 1
        async with gate:
            _GATE_INFO["holder"] = str(kwargs.get("filename_prefix") or "comfy")
            _GATE_INFO["since"] = time.time()
            try:
                # 【#429m】进程内闸门之后再抢整机锁：拦住别的进程（探针脚本、回填脚本）
                async with _xproc_gpu(str(kwargs.get("filename_prefix") or "comfy")):
                    return await self._run_locked(*args, **kwargs)
            finally:
                _GATE_INFO["holder"] = ""
                _GATE_INFO["since"] = 0.0

    async def _run_locked(self, wf: dict, *, filename_prefix: str = "drama_studio/out",
                          save_root: str | Path = "data/downloads",
                          timeout: float = 900.0, poll_interval: float = 1.0,
                          on_stage=None, on_progress=None) -> list[Path]:
        """提交并等待完成，下载输出文件，返回本地路径列表。

        on_stage：文案回调（"已提交/等待执行"）。
        on_progress：采样步回调 `(value, max)`，来自 ComfyUI 的 /ws 进度事件。
        8G 上一条 H3 视频 6-7 分钟只走 4 步，没有它，界面在整段采样里只会显示一个
        不动的百分比（#121 用户投诉的"视频阶段 UI 长期停住"）。
        """
        self.save_root = Path(save_root)
        await self._await_server(on_stage=on_stage)
        # 提交用：连接短超时、读宽松（ComfyUI 忙时响应可能数分钟才回）
        submit_to = httpx.Timeout(30, read=300.0)
        # 轮询用：读超时放宽 + 循环内容错，单次慢响应不杀任务
        poll_to = httpx.Timeout(30, read=600.0)
        async with httpx.AsyncClient(timeout=submit_to) as c:
            wf_json = json.dumps(wf)
            # 注入 SaveImage 输出目录前缀（D 范式定位 saver 节点）
            for cls in IMAGE_SAVERS | AUDIO_SAVERS | VIDEO_SAVERS:
                for nid in self.index_by_class(wf).get(cls, []):
                    wf[nid]["inputs"]["filename_prefix"] = filename_prefix

            # 加速方法（后台配置）：关掉步数蒸馏 LoRA 就把它旁路掉，同时把采样步数抬回去，
            # 否则 4 步采样会出糊图。只对"本身挂了 LoRA 的工作流"生效，不碰首帧 SDXL 模板。
            from .. import settings as _S
            _idx = self.index_by_class(wf)
            _lora_nodes = (_idx.get("LoraLoaderModelOnly") or []) + (_idx.get("LoraLoader") or [])
            # 文字渲染档的 LoRA 是 MOSS 的 8 步 DMD 蒸馏 LoRA（不是视频加速 LoRA）：
            # 关掉它会直接把 8 步图像烧糊，所以按文件名跳过「加速」这一层治理。
            # 【#429】图像档的步数蒸馏 LoRA（Qwen-Image / Qwen-Image-Edit 的 Lightning 4 步、
            # 2512 的 Lightning）同理：这是"图像少步出图"的正主，被视频治理按 0 强度旁路
            # 并抬回 20 步，等于把刚做好的提速直接抹掉。一律豁免，只治理视频加速 LoRA。
            _text_lora = any(("moss" in str(wf[n].get("inputs", {}).get("lora_name") or "").lower()
                              or "lightning" in str(wf[n].get("inputs", {}).get("lora_name") or "").lower()
                              or "qwen-image" in str(wf[n].get("inputs", {}).get("lora_name") or "").lower())
                             for n in _lora_nodes)
            if _lora_nodes and not _text_lora and not _S.get("lora", "enable_video_step_lora", True):
                for nid in _lora_nodes:
                    ins = wf[nid].get("inputs", {})
                    ins["strength_model"] = 0.0
                    if "strength_clip" in ins:
                        ins["strength_clip"] = 0.0
                _steps = int(_S.get("accel", "video_steps", 20) or 20)
                for cls in ("KSampler", "KSamplerAdvanced"):
                    for nid in _idx.get(cls, []):
                        wf[nid]["inputs"]["steps"] = _steps
                        if cls == "KSampler" and "cfg" in wf[nid]["inputs"]:
                            wf[nid]["inputs"]["cfg"] = max(5.0, float(wf[nid]["inputs"]["cfg"]))

            # 步数蒸馏 LoRA 文件选择（面板「LoRA 与加速」里选的那个）。
            # 只接管 wan2.1 480P 蒸馏族（lightx2v_I2V_14B_480p…）：双帧模板的
            # wan2.2 高低噪双 LoRA、H3 turbo 模板的 fl2v_turbo 都有配套文件，
            # 按全局一个名字硬换会直接把模板换崩（模型/步数全错配）。
            _pick_lora = (_S.get("lora", "video_step_lora") or "").strip()
            if _pick_lora:
                for nid in _lora_nodes:
                    cur = str(wf[nid].get("inputs", {}).get("lora_name") or "")
                    if cur and cur != _pick_lora and "lightx2v_I2V_14B_480p" in cur:
                        wf[nid]["inputs"]["lora_name"] = _pick_lora

            _prog_task = None
            _beat = {"t": asyncio.get_event_loop().time(), "ever": False}

            def _beat_touch():
                _beat["t"] = asyncio.get_event_loop().time()
                _beat["ever"] = True

            # 【#309】ws 订阅必须**在提交之前**建立，而且要**无条件挂**。
            # 两个实测结论：
            # ① 提交之后再连 /ws，一条 progress/预览帧都收不到（实测 txt=1、bin=0，
            #    只有连上瞬间的 status），排队期间连也没用 —— 必须先连后交；
            # ② 以前只在有 on_progress 时挂，于是"不要进度条"的调用一个预览帧也没有。
            # 它现在同时承担三件事：步进回调、生成中预览帧、无进度看门狗的心跳。
            _holder = {"pid": ""}
            _ws_ready = asyncio.Event()
            _prog_task = asyncio.create_task(
                self._watch_progress(_holder, on_progress, beat=_beat_touch, ready=_ws_ready))
            try:
                await asyncio.wait_for(_ws_ready.wait(), 10)
            except asyncio.TimeoutError:
                pass                     # 连不上也照常提交，只是没有进度/预览

            payload = {"prompt": wf, "client_id": self.client_id}
            try:
                r = await c.post(f"{self.base}/prompt", json=payload)
            except httpx.ConnectError as e:
                # ComfyUI 进程不在（8G 上 H3 长采样被打崩是常态）：别把 glancing 的
                # "All connection attempts failed" 原样甩给用户，说清是什么、下一步干嘛。
                raise ComfyUIError(
                    f"连不上 ComfyUI（{self.base} 无响应）：进程可能已退出，"
                    "后端守护会自动拉起，等 8188 起来后再点「继续」") from e
            except httpx.TimeoutException:
                raise ComfyUIError("提交 ComfyUI 超时（排队过长或进程卡死）")
            if r.status_code != 200:
                raise ComfyUIError(f"提交被 ComfyUI 拒绝（{r.status_code}）：{_brief_prompt_error(r.text)}")
            prompt_id = r.json()["prompt_id"]
            _holder["pid"] = prompt_id

            if on_stage:
                on_stage(f"已提交 ComfyUI 任务 {prompt_id[:8]}，等待执行")

            try:
                # timeout<=0 表示不设总时长上限（8G 显存跑 14B 双帧镜，一条几百秒/步是常态，
                # 用墙钟超时掐掉只会白烧 GPU）。这种模式下靠两层判定收场：
                #   ① 轮询连续失败 60 次 → ComfyUI 失联；
                #   ② 队列里已经没有这个 prompt 且 history 也落空 → 任务丢失（进程重启/队列被清）。
                deadline = (asyncio.get_event_loop().time() + timeout) if timeout and timeout > 0 else None
                history = None
                poll_fail = 0
                lost_rounds = 0
                while deadline is None or asyncio.get_event_loop().time() < deadline:
                    await asyncio.sleep(poll_interval)
                    # [2026-12-05] 无进度看门狗：timeout=0 模式下原来是"只要 prompt 还在
                    # 队列里就永远等"。H3 turbo 有两次现场（#518 视频 s10 / #521 s10）采样
                    # 彻底不动、ws 一条事件都不发、进程也不报错，任务只能靠人工取消。
                    # [2026-12-07] 补 ws 掉线盲区：必须先看"有没有过事件"再决定是否判死，
                    # 见 _stall_exceeded 的注释（项目 7 一条 3s 视频卡到 70 分钟）。
                    try:
                        _stall_min = float(_S.get("models", "video_stall_minutes", 100) or 0)
                    except Exception:
                        _stall_min = 45.0
                    _never_min = max(120.0, _stall_min * 3)
                    if _stall_min > 0 and on_progress:
                        idle = asyncio.get_event_loop().time() - _beat["t"]
                        # 【#309】pid 在连上时可能还是 "__pending__"，心跳标记按"任意 key 存活"判：
                        # 串行队列下一台机器只有一个 prompt 在跑，不会串台。
                        _alive_map = getattr(self, "_ws_alive", {}) or {}
                        alive = bool(_alive_map.get(prompt_id)) or bool(_alive_map.get("__pending__"))
                        if _stall_exceeded(alive, idle, _stall_min, ever=_beat["ever"]):
                            await self._abort_prompt(prompt_id)
                            raise ComfyUIError(
                                f"推理连续 {int(_stall_min)} 分钟没有任何进度事件"
                                f"（{'ws 正常' if alive else 'ws 已掉线，按最后一次进度计'}，疑似卡死）；"
                                "已中断并释放显存，可直接重试")
                        # 一条事件都没收到过：可能是 ws 不可用的老 ComfyUI，也可能是任务
                        # 从没真正开始。给一个更宽的墙钟上限，到点同样中断，不让它无限占卡。
                        if (not _beat["ever"]) and _never_min > 0 and idle > _never_min * 60:
                            await self._abort_prompt(prompt_id)
                            raise ComfyUIError(
                                f"等待 {int(idle / 60)} 分钟仍没有任何执行事件（未收到 ws 进度），"
                                "已中断；请检查 ComfyUI 是否卡在模型加载或换页")
                    try:
                        # 复用长连 client（见 _poll_client 注释：每 2 秒新建会随机把进程打崩）
                        r = await _poll_client(poll_to).get(f"{self.base}/history/{prompt_id}",
                                                            timeout=poll_to)
                        poll_fail = 0
                    except httpx.HTTPError:
                        # ComfyUI 重推理时偶发慢响应/瞬断，跳过本次轮询
                        poll_fail += 1
                        if poll_fail >= 60:
                            await self._abort_prompt(prompt_id)
                            raise ComfyUIError("轮询连续失败（约 60 次），疑似 ComfyUI 无响应")
                        continue
                    data = r.json()
                    if prompt_id in data:
                        entry = data[prompt_id]
                        status = entry.get("status", {})
                        if status.get("completed") or status.get("status_str") == "success":
                            history = entry
                            break
                        if status.get("status_str") == "error":
                            await self._abort_prompt(prompt_id)
                            raise ComfyUIError("ComfyUI 执行出错：" + _brief_exec_error(status))
                    elif not data:
                        # [drama-studio patch] 看守进程重拉 ComfyUI 后其 history 会被截断，
                        # 按 prompt_id 查询会一直落空：任务永远停在"推理中"，产物其实已落盘。
                        # 队列已空时按产物认领——取最近一条 completed 且文件名对得上本前缀的记录。
                        try:
                            if await self._queue_idle():
                                full = await self._history_all(4)
                                tag = filename_prefix.split("/")[-1]
                                for pid, entry in list(full.items())[::-1]:
                                    st = entry.get("status", {})
                                    if not (st.get("completed") or st.get("status_str") == "success"):
                                        continue
                                    outs = [it for node in entry.get("outputs", {}).values()
                                            for key in ("images", "audio", "gifs", "videos", "3d")
                                            for it in (node.get(key) or [])]
                                    if outs and any(tag in (it.get("filename") or "") for it in outs):
                                        history = entry
                                        if on_stage:
                                            on_stage(f"按产物认领任务 {pid[:8]}（history 按 id 落空，队列已空）")
                                        break
                        except httpx.HTTPError:
                            pass
                        if history is not None:
                            break
                        # [2026-11-29] 队列里也已经没有这个 prompt → 任务丢失（重启/清队列），
                        # 不能干等。连续 3 次（约 3 个 poll_interval）确认后才报，避免瞬断误判。
                        try:
                            still = await self._prompt_still_queued(prompt_id)
                        except httpx.HTTPError:
                            still = True
                        if still:
                            lost_rounds = 0
                        else:
                            lost_rounds += 1
                            if lost_rounds >= 3:
                                raise ComfyUIError("任务已从 ComfyUI 队列消失（进程重启或队列被清空）")
                if history is None:
                    await self._abort_prompt(prompt_id)
                    raise ComfyUIError(f"执行超时（{timeout}s）")

                return await self._download_outputs(c, history)
            except asyncio.CancelledError:
                # 界面「取消」或 watchdog 收尸把协程 cancel 掉时，ComfyUI 那边这个 prompt
                # 没有任何人在等，却仍在占 GPU（8G 上 WAN 一条 108s、H3 15-30 分钟）。
                # 不收尾它就堆在 ComfyUI 队列里，把后面任务的排队时间算进自己的超时预算。
                # 必须在释放 _heavy_lock 之前完成（否则下一个任务已提交，interrupt 会误杀它），
                # 所以用 shield：取消标记已消费，这里要等收尾真正做完。
                await asyncio.shield(self._abort_prompt(prompt_id))
                raise
            finally:
                if _prog_task is not None:
                    _prog_task.cancel()

    async def _watch_progress(self, holder, cb=None, beat=None, ready=None):
        """订阅 ComfyUI /ws：步进回调 + 生成中预览帧 + 心跳。

        holder 是 {"pid": "<prompt_id>"}，**必须在提交 /prompt 之前建连**——
        实测提交之后再连 /ws 收不到任何 progress/预览事件（只有连上瞬间的 status）。
        连上之前 pid 为空，此时只收预览帧（预览帧本身不带 prompt_id）。

        beat：每收到一条 ws 消息就调用一次（含非 progress 事件），供 run() 的
        无进度看门狗判断"连接活着但执行不动"（2026-12-05）。
        失败一律静默：进度/预览是体验层，绝不能因为它把生成任务搞挂。
        """
        try:
            import websockets
        except Exception:
            return
        holder = holder if isinstance(holder, dict) else {"pid": str(holder)}
        key = holder.get("pid") or "__pending__"
        url = self.base.replace("http://", "ws://").replace("https://", "wss://")
        url = f"{url.rstrip('/')}/ws?clientId={self.client_id}"
        if not hasattr(self, "_ws_alive"):
            self._ws_alive: dict[str, bool] = {}
        self._ws_alive[key] = False
        try:
            async with websockets.connect(url, open_timeout=8, close_timeout=2,
                                          max_size=None) as ws:
                self._ws_alive[key] = True
                if ready is not None:
                    ready.set()
                while True:
                    raw = await ws.recv()
                    if beat:
                        try:
                            beat()
                        except Exception:
                            pass
                    if isinstance(raw, (bytes, bytearray)):
                        self._save_preview(holder.get("pid") or "", bytes(raw))
                        continue                    # 预览帧（二进制），与步进无关
                    try:
                        msg = json.loads(raw)
                    except Exception:
                        continue
                    if msg.get("type") != "progress":
                        continue
                    d = msg.get("data") or {}
                    pid = holder.get("pid") or ""
                    if pid and d.get("prompt_id") and d.get("prompt_id") != pid:
                        continue
                    if cb:
                        try:
                            cb(int(d.get("value") or 0), int(d.get("max") or 0))
                        except Exception:
                            pass
        except asyncio.CancelledError:
            raise
        except Exception:
            return
        finally:
            self._ws_alive[key] = False
            if ready is not None:
                ready.set()          # 连不上也要放行提交，别让 run() 干等 10 秒

    def _save_preview(self, prompt_id: str, raw: bytes) -> None:
        """把一帧预览落到 data/_preview/last.png（节流 1.2 秒，原子替换）。

        失败一律静默：预览只是显示层，绝不能因为它把生成任务搞挂。
        """
        try:
            if len(raw) < 64:
                return
            if raw[:8] == b"\x89PNG\r\n\x1a\n":
                payload = raw                                  # 老版本直接发 PNG
            elif raw[:4] in (b"\x00\x00\x00\x01", b"\x01\x00\x00\x00"):
                # 【坑】ComfyUI 的帧头是 `struct.pack(">I", event)`，**大端**：
                # 预览事件 = b"\x00\x00\x00\x01"，后面再跟 4 字节图片类型（PNG=2）。
                # 一开始按小端解析，条件永远不成立，预览帧全被丢掉。
                payload = raw[8:]
            else:
                return
            if len(payload) < 64 or (payload[:3] != b"\xff\xd8\xff"
                                     and payload[:8] != b"\x89PNG\r\n\x1a\n"):
                return
            now = time.monotonic()
            if now - float(self.__dict__.get("_preview_at") or 0.0) < 1.2:
                return
            self._preview_at = now
            PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
            tmp = PREVIEW_DIR / "last.tmp"
            tmp.write_bytes(payload)
            dst = PREVIEW_DIR / "last.png"
            tmp.replace(dst)
            _LAST_PREVIEW.update(path=str(dst), ts=time.time(), prompt_id=prompt_id)
        except Exception:
            return

    async def _download_outputs(self, client: httpx.AsyncClient,
                                history_entry: dict) -> list[Path]:
        saved: list[Path] = []
        for node_out in history_entry.get("outputs", {}).values():
            for key in ("images", "audio", "gifs", "videos", "3d"):
                for item in node_out.get(key, []):
                    params = {
                        "filename": item["filename"],
                        "subfolder": item.get("subfolder", ""),
                        "type": item.get("type", "output"),
                    }
                    content = b""
                    # 【#365】后端在 8G 上高负载时会 0xc0000005 崩溃（libcrypto），
                    # 崩在 write_bytes 中间就留下一个**长度正确、内容全 0** 的 png：
                    # 任务被记成成功、库里写了路径，后端重启后首帧拿它当 init 直接黑图。
                    # P25 s1 合成图就是这么坏掉的（1539748 字节，全部 0x00）。
                    # 现在：① 先校验字节（非空、不是全零、图片有魔数），不合格就重取；
                    #       ② 写临时文件再原子替换，中途崩溃不会污染正式文件。
                    for attempt in range(3):
                        r = await client.get(f"{self.base}/view", params=params)
                        r.raise_for_status()
                        content = r.content or b""
                        if self._bytes_look_valid(item.get("filename", ""), content):
                            break
                        print(f"[#365] /view 取到的 {item.get('filename')} 不可用"
                              f"（{len(content)}B，前 8 字节 {content[:8].hex()}），重取"
                              f"第 {attempt + 1} 次", flush=True)
                        content = b""
                    if not content:
                        raise RuntimeError(f"ComfyUI 取图失败（内容为空或全零）：{item.get('filename')}")
                    local = Path(self.save_root) / item["filename"]
                    local.parent.mkdir(parents=True, exist_ok=True)
                    tmp = local.with_suffix(local.suffix + ".part")
                    tmp.write_bytes(content)
                    tmp.replace(local)
                    saved.append(local)
        return saved

    @staticmethod
    def _bytes_look_valid(name: str, content: bytes) -> bool:
        """判下载内容是否可用：非空、不是全零、图片要有正确魔数**且能整张解码**。

        【#366】只查魔数是不够的：P25 实测有 4 张“头 8 字节完全正确、中间被截断”的图
        （`p25_portrait65_face/sheet` 报 broken data stream、两张合成图连 PIL 都不认），
        魔数校验一路放行，直到 ComfyUI 的 LoadImage 去读它才炸：
        `av.error.ExternalError: avcodec_receive_frame()`（PIL 读不了就退到 av 解码）。
        所以这里改成**真解码一遍**：`Image.open(...).load()` 过不去就当取图失败、自动重取。
        """
        if not content or len(content) < 64:
            return False
        if not any(content[:512]):
            return False
        low = str(name or "").lower()
        magic_ok = True
        if low.endswith(".png"):
            magic_ok = content[:8] == b"\x89PNG\r\n\x1a\n"
        elif low.endswith((".jpg", ".jpeg")):
            magic_ok = content[:2] == b"\xff\xd8"
        elif low.endswith(".webp"):
            magic_ok = content[:4] == b"RIFF"
        if not magic_ok:
            return False
        if low.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
            try:
                from io import BytesIO
                from PIL import Image
                with Image.open(BytesIO(content)) as im:
                    im.load()
                return True
            except Exception as e:
                print(f"[#366] 图片解码失败（将重取）：{name} {len(content)}B {e}", flush=True)
                return False
        return True

    # ---------- 显存治理 ----------

    async def upload_image(self, path: str | Path, subfolder: str = "drama_studio_in") -> str:
        """上传本地图片到 ComfyUI input 目录，返回 LoadImage 可用的文件名。

        【#366】上传前先自己解码一遍：损坏的参考图传上去只会在 ComfyUI 里炸成
        `LoadImage 节点失败 avcodec_receive_frame()`，完全看不出是哪张图坏了；
        在这里拦住并点名文件，用户才知道该重出哪张资产。
        """
        p = Path(path)
        try:
            from PIL import Image as _Img
            with _Img.open(p) as _im:
                _im.load()
        except Exception as e:
            raise RuntimeError(f"参考图损坏，需重出该资产：{p.name}（{e}）")
        async with httpx.AsyncClient(timeout=60) as c:
            with open(p, "rb") as f:
                r = await c.post(f"{self.base}/upload/image",
                                 files={"image": (p.name, f, "image/png")},
                                 data={"overwrite": "true", "subfolder": subfolder})
            r.raise_for_status()
            data = r.json()
            name = data["name"]
            sub = data.get("subfolder") or ""
            return f"{sub}/{name}" if sub else name

    async def upload_file(self, path: str | Path, subfolder: str = "drama_studio_in") -> str:
        """把任意文件拷进 ComfyUI input 目录，返回 LoadVideo/LoadAudio 的 COMBO 可用相对名。
        【#354】LoadVideo 的 file 是 video_upload 的 COMBO，只认 input 目录里的相对路径，
        走 /upload/image 会被扩展名拦下，所以这里直接落盘。"""
        import shutil
        from ..config import COMFYUI_INPUT_DIR
        p = Path(path)
        dest = Path(COMFYUI_INPUT_DIR) / subfolder
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest / p.name)
        return f"{subfolder}/{p.name}"

    async def upload_audio(self, path: str | Path, subfolder: str = "drama_studio_in") -> str:
        """上传本地音频到 ComfyUI input 目录，返回 LoadAudio 可用的文件名。
        新版 ComfyUI 有 /upload/audio；老版本 405/404 时退回直写 input 目录。"""
        p = Path(path)
        async with httpx.AsyncClient(timeout=60) as c:
            with open(p, "rb") as f:
                r = await c.post(f"{self.base}/upload/audio",
                                 files={"audio": (p.name, f, "audio/mpeg")},
                                 data={"overwrite": "true", "subfolder": subfolder})
            if r.status_code < 400:
                data = r.json()
                name = data["name"]
                sub = data.get("subfolder") or ""
                return f"{sub}/{name}" if sub else name
        # fallback：直写 ComfyUI input 目录（--input-directory 指向的共享目录）
        import shutil
        from ..config import COMFYUI_INPUT_DIR
        dest = Path(COMFYUI_INPUT_DIR) / subfolder
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest / p.name)
        return f"{subfolder}/{p.name}"

    async def free_memory(self):
        """阶段结束调用 /free 卸载模型释放显存（低显存调度约束 3）。"""
        async with httpx.AsyncClient(timeout=30) as c:
            await c.post(f"{self.base}/free",
                         json={"unload_models": True, "free_memory": True})

    async def system_stats(self) -> dict:
        async with httpx.AsyncClient(timeout=5) as c:
            r = await c.get(f"{self.base}/system_stats")
            r.raise_for_status()
            return r.json()
