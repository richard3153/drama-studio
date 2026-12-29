"""首帧视觉质检（VL-QC）：用本地视觉模型看已生成的首帧，对照镜头卡判断"是不是这一镜"。

为什么需要它
-----------
提示词写到收益见底之后，剩下的错只有"看图"才发现：人数多一个、道具没入画、纸上糊伪字、
凭空多一块发光屏幕。串行调提示词的边际收益已经很低，把判断权交给一个看图的模型反而便宜。

设计取舍：VL 只取证，程序做判定
------------------------------
一开始让模型一次输出"六项检查 + 每项 ok"，实测走不通：qwen3-vl 的 ollama 模板是
thinking 模板，`think:false` 关不掉思考通道（日志里 renderer=qwen3-vl-thinking），
问题越复杂思考越长，500~1600 的 num_predict 会被思考整段吃光，JSON 一个字都出不来
（8b 和 2b 都是这个现象，只是 2b 更明显）。

所以拆成三个极短的问题，每个只要一个很小的 JSON：
  ① 几个人 + 什么景别        ② 有哪些物件 + 纸上字是否规范中文      ③ 在做什么 + 有没有多余物
问题短 → 思考短（实测每次 0.5~2 秒）→ 结论稳定。判定规则（人数对不对、景别对不对、
道具缺没缺）全部放到 Python 里：确定、可解释、可以随现场调，不受模型心情影响。

显存与模型选择（2026-12-09 实测，RTX 4070 Laptop 8GB）
----------------------------------------------------
ollama 启动参数写死 `--image-min-tokens 1024`，任何一张图至少 1024 视觉 token，缩图也躲不掉。
- qwen3-vl:8b：6.2GB 权重 + 1.5GB 视觉塔塞不进 8GB 卡（ComfyUI 即使释放仍占 1.8GB），
  只能 34/37 层上 GPU → prefill 0.56 t/s、生成 1.6 t/s，一张图 10 分钟以上，不可用。
- qwen3-vl:2b：1.9GB，全上 GPU，单问 0.5~2 秒，一镜三项约 4~6 秒，可用。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import time
from pathlib import Path

import httpx

from .. import settings as app_settings
from ..config import OLLAMA_URL

QC_MODEL_DEFAULT = "qwen3-vl:2b"

# 送进模型前的长边。ollama 强制 ≥1024 视觉 token，缩到 560 只是省传输与编码时间，
# 不改变 token 下限；人数/景别/物件/多余元素这些判断 560 足够。纸面小字本来也不指望
# VL 读（那是程序贴字的活），这里只看"有没有字、是不是规范中文"。
QC_MAX_SIDE = 560
QC_TIMEOUT = 150.0
# 【#239】300 → 800：qwen3-vl 的 thinking 通道关不掉（think:false 只影响输出字段），
# 六个问题里 q1（人数/景别）最容易把预算全花在思考上，落到程序里就是
# "模型未给出人数/景别无法比对"——所有景别判据等于失效（P11 s1 实测）。
QC_NUM_PREDICT = 800
# 【2026-12-12】单镜质检总预算：四次分问改成一问一次出全量后，正常 2b 全上 GPU 只要 3~8 秒。
# 一旦 ComfyUI 还占着显存、2b 被挤到 34/37 层跑 CPU，实测单问就要 3~6 分钟（P10 s2 实测
# 361 秒耗尽两次 read timeout）。这种时候再问下去也没有结果，到点直接判 error 让上层继续，
# 别把「应用到视频」的第 ② 步拖成十分钟。
# 【#247】120 → 240：出图任务里的单镜质检是"紧接着生成"跑的，ComfyUI 刚跑完 Qwen，
# 2b 要先等它卸模型；120s 预算下实测只答完 1/5 项就判 error，repair 直接是空的
# （P11 s6 实测：score 82、verdict error、repair None，等于定点修复没触发）。
QC_TOTAL_BUDGET = 240.0
# ComfyUI 释放显存后要等 vram_free 真的涨上来再问：/free 是异步卸载，立刻请求 ollama
# 会撞在"模型已卸但显存还没还"的窗口上，2b 被判成放不下、退化成 CPU 推理。
QC_VRAM_WAIT = 30.0
QC_VRAM_NEED_GB = 3.2

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_TAG_RE = re.compile(r"</?think>", re.IGNORECASE)


def qc_model() -> str:
    """质检模型：【#394】走 `qc` 角色（必须 vision，且 8GB 卡上只有 2b 级能全上 GPU）。

    优先级：`server.qc_model` 手填 > `llm.qc_model` > 路由挑 > 默认 qwen3-vl:2b。
    路由挂掉也不会让质检停摆——直接回落默认档。
    """
    pinned = (app_settings.get("llm", "qc_model") or "").strip()
    if pinned and pinned.lower() != "auto":
        return pinned
    try:
        from . import llm_router
        return llm_router.pick("qc", 900)[0] or QC_MODEL_DEFAULT
    except Exception:
        return (app_settings.get("server", "qc_model") or "").strip() or QC_MODEL_DEFAULT


# ---------------------------------------------------------------- 图像预处理

def _img_b64(path: str | Path) -> str:
    p = Path(path)
    try:
        from PIL import Image

        im = Image.open(p).convert("RGB")
        w, h = im.size
        m = max(w, h)
        if m > QC_MAX_SIDE:
            k = QC_MAX_SIDE / float(m)
            im = im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return base64.b64encode(p.read_bytes()).decode("ascii")


# ---------------------------------------------------------------- 分格/拼版检测
# 【#303】S5 重出后成了一张竖排 3 格拼版（上：手+工牌 / 中：脸+长椅 / 下：手+工牌）。
# NO_PANEL_NEG 已经写在负向里，Qwen Image 仍然会退化成拼版；而 QC 十项里没有一项看版式，
# 于是"3 格拼版"以 style 不合格一条混过去，还照样被 i2v 拿去当驱动图。
# 这里不再求模型，直接用像素找"贯穿整幅的窄条分隔线"——拼版一定有条纯色横/竖分隔带，
# 正常画面几乎不可能有 >92% 宽度都是同一个近似纯色的窄条。

def detect_panels(path: str | Path) -> dict:
    """检测拼版分格线。返回 {"panels": 格数估计, "hbars": [...], "vbars": [...], "why": str}。

    判据（全部是像素统计，不调模型）：
    1. 分隔带那一行/列必须**几乎单色**（行内 90% 像素落在中位数 ±12 内）——
       夜空、玻璃、雨幕都有渐变或噪点，达不到；
    2. 带宽要**薄**（≤ 长边的 2.5%）——大块暗部不算；
    3. 与上下（左右）各 5~15 像素的平均亮度差 ≥14——真正的分隔带是"画一条线"；
    4. 位置必须在幅面内部（12%~88%），贴边的不算。
    """
    out = {"panels": 1, "hbars": [], "vbars": [], "why": ""}
    try:
        from PIL import Image
        import numpy as np
    except Exception:
        return out
    try:
        im = Image.open(path).convert("L")
        w, h = im.size
        k = 900.0 / max(w, h)
        if k < 1:
            im = im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.BILINEAR)
        a = np.asarray(im, dtype=np.int16)
    except Exception:
        return out
    L = max(a.shape)

    def _find(arr: np.ndarray, ratio: float = 0.025) -> list[tuple[int, int]]:
        # arr: (L, N) —— 每一行（或每一列）当一条带
        flat = np.abs(arr - np.median(arr, axis=1, keepdims=True)) <= 12
        frac = flat.mean(axis=1)
        lum = arr.mean(axis=1)
        cand = frac >= 0.90
        runs, cur = [], None
        for i, ok in enumerate(cand):
            if ok:
                cur = i if cur is None else cur
            else:
                if cur is not None:
                    runs.append((cur, i))
                cur = None
        if cur is not None:
            runs.append((cur, len(cand)))
        keep = []
        for s, e in runs:
            if not (1 <= e - s <= max(3, int(ratio * L))):
                continue
            mid = (s + e) / 2.0
            if not (0.12 * len(lum) <= mid <= 0.88 * len(lum)):
                continue
            above = lum[max(0, s - 15):max(1, s - 3)]
            below = lum[min(len(lum) - 1, e + 3):min(len(lum), e + 15)]
            if len(above) < 2 or len(below) < 2:
                continue
            ref = float((above.mean() + below.mean()) / 2.0)
            if abs(ref - float(lum[s:e].mean())) >= 14:
                # 【#303 四次现场】还要**沿带方向够平**：拼版的分隔带是"填色画出来的一条线"，
                # 整条带子上亮度几乎不变（std<8）；而画面里真实存在的暗竖条（站台棚下暗部、
                # 玻璃边、立杆）虽然行内够均匀，沿长度方向却有明暗起伏（s30 实测 std 12~17）。
                if float(arr[s:e].mean(axis=0).std()) <= 8:
                    keep.append((s, e))
        return keep

    def _seam(arr: np.ndarray) -> list[tuple[int, int]]:
        """接缝检测（第二判据）：相邻两行/列整体亮度断崖 + 方向一致。

        【#303 二次现场】P14 s22 重出后是上下两格拼版（上：掏芯片，下：掌心里的芯片），
        中间那条缝是**硬切**不是"画一条黑带"：缝的近旁仍是图像内容，行内均匀度
        只有 0.5~0.7，第一判据完全看不到它，QC 给了 100 分。
        硬切的真实特征在**跨缝差分**上：整行 80% 以上的像素同时变亮或变暗。
        """
        d = (arr[1:] - arr[:-1]).astype(np.int32)
        md = np.abs(d).mean(axis=1)
        cons = np.maximum((d > 0).mean(axis=1), (d < 0).mean(axis=1))
        # 【#347 实测】P21 s17 第 15 版（单幅全景，天花板与后墙的交界）被这里判成 2 格，
        # 好图被退回重出。差别在**跨缝的锐度**：真拼版是两张图硬贴，缝上几乎每个像素
        # 都跳变（逐像素差分中位数 20+）；真实场景的材质交界有 1~3 像素的过渡，
        # 中位数只有 5 上下（s17 实测 5.7）。均值够大是因为局部高光拉高了尾巴，
        # 所以必须再看中位数。
        _med = np.median(d, axis=1)
        cand = (md >= 14) & (cons >= 0.75) & (_med >= 12)
        idx = np.where(cand)[0]
        res = []
        for i in idx:
            mid = int(i + 1)
            if not (0.10 * len(arr) <= mid <= 0.90 * len(arr)):
                continue
            # 局部极值：±6 行内它必须是最强的那一条，避免纹理边缘连成片
            lo, hi = max(0, i - 6), min(len(md), i + 7)
            if md[i] < md[lo:hi].max() - 1e-6:
                continue
            # 【#340】同一场景内的结构边不是接缝。
            # P20 s9 是"双脚踩在石台边缘"的特写：台沿是一条贯穿全幅的横向硬边，
            # 跨行差分够大、方向一致，被 _seam 判成 2 格拼版，好图被退回重出。
            # 判据：缝下方是一条暗的、几乎没有内容的带（前景遮挡），且落在画面下 40%
            # → 是"台面/桌沿挡住画面下缘"，不是两格拼版（真拼版的下格有内容）。
            _below_mean = float(arr[i + 1:i + 13].mean()) if i + 12 < len(arr) else 255.0
            if _below_mean < 45 and mid >= 0.55 * len(arr):
                continue
            _a = arr[max(0, i - 12):i]
            _b = arr[i + 1:i + 13]
            if len(_a) >= 4 and len(_b) >= 4:
                _va = _a.mean(axis=1)
                _vb = _b.mean(axis=1)
                if _va.std() > 1e-6 and _vb.std() > 1e-6:
                    try:
                        _r = float(np.corrcoef(_va, _vb)[0, 1])
                    except Exception:
                        _r = 0.0
                    if _r >= 0.55:
                        continue
            res.append((mid, mid))
        return res

    hb = _find(a)
    # 竖带更严（1.2% 而不是 2.5%）：站牌立杆、玻璃边这类"一条窄的暗竖条"宽度常到
    # 1.5%~2%，落在 2.5% 阈值里就会把单幅画面判成 2 格（s9 00015 实测）。
    vb = _find(a.T, 0.012)
    # 接缝判据只用在**横向**：真实拼版都是上下切（s22 上下两格、s5 三条横带），
    # 而竖向接缝在正常画面里到处都是——公交站台的立柱、玻璃边、门框都是一条贯穿
    # 整幅的竖直硬边，跨列差分同样满足"整列一起变亮/变暗"。
    # 【#303 三次现场】s5 00021（x=456 立柱）和 s9 00015（x=428 站牌边）都被误判成 2 格，
    # 好图被当成拼版重出。竖带仍由上面更严的"几乎单色窄条"判据负责。
    for s, e in _seam(a):
        if not any(abs(s - x[0]) <= 12 for x in hb):
            hb.append((s, e))
    out["hbars"] = [list(x) for x in hb]
    out["vbars"] = [list(x) for x in vb]
    n = 1
    if hb or vb:
        n = (len(hb) + 1) * (len(vb) + 1)
    out["panels"] = n
    if n > 1:
        out["why"] = (f"检测到 {len(hb)} 条横分隔带、{len(vb)} 条竖分隔带，"
                      f"画面被切成约 {n} 格")
    return out


# ---------------------------------------------------------------- JSON 兜底解析

def _pick_json(text: str) -> dict | None:
    """从模型输出里挖第一个完整 JSON 对象（容忍 ``` 围栏、think 标签与前后废话）。"""
    if not text:
        return None
    t = _TAG_RE.sub("", text).strip()
    t = re.sub(r"^\s*```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    try:
        return json.loads(t)
    except Exception:
        pass
    start = t.find("{")
    while start >= 0:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(t[start:i + 1])
                    except Exception:
                        break
        start = t.find("{", start + 1)
    return None


# ---------------------------------------------------------------- 三次极简取证

# 本进程的质检模型是否只能走 CPU（见 _ask 里 #306 的说明）
_CPU_ONLY = False

_GPU_KERNEL_HINTS = (
    "device kernel image is invalid",
    "no kernel image is available",
    "CUDA error",
    "0xc0000409",
    "llama-server process has terminated",
)


def _is_gpu_kernel_error(exc: Exception) -> bool:
    """判断这次失败是不是「ollama 的 CUDA 后端坏了」这类一次性的环境故障。"""
    msg = str(getattr(exc, "response", "") or "") + " " + str(exc)
    try:
        msg += " " + str(exc.response.text)
    except Exception:
        pass
    return any(h.lower() in msg.lower() for h in _GPU_KERNEL_HINTS)

async def _ask(client: httpx.AsyncClient, model: str, b64: str, question: str,
               retries: int = 1) -> dict | None:
    """问一个极短问题，只要一个小 JSON。content 空则回读 thinking 兜底。

    2b 级模型偶尔会把小 JSON 写崩（少个括号/多塞一句），实测失败率约 20%，
    所以默认重发一次：重发成本 1~2 秒，比整条质检判成 error 便宜得多。

    【#306】GPU 内核失效自动降级 CPU：本机反复蓝屏（0x3B / 0x1）之后，
    ollama 的 CUDA 后端会整体坏掉（每次请求都返回 `CUDA error: device kernel
    image is invalid` + `0xc0000409`，连纯文本模型也一样），而 ComfyUI 的 torch
    CUDA 仍然正常。这时质检要么全判 error、要么整机都别想跑。做法：第一次撞到
    这类错误就把本进程标成 `_CPU_ONLY`，之后每个问题带 `num_gpu: 0` 走 CPU
    （2b 单问实测 8~15 秒，一轮 6 问约 1 分钟，比"全部判 error"有用）。
    """
    global _CPU_ONLY
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "format": "json",
        # 【#239】`/no_think` 软开关是唯一真正关掉 qwen3-vl 思考通道的办法：
        # `think:false` 只改输出字段，思考照样把 num_predict 吃光（q1 实测 800 token
        # 全花在思考上，content 为空 → 所有景别/人数判据静默失效）。
        # 加上这句之后同一问题 3.2 秒给出 {"people":8,"size":"全景"}。
        "messages": [{"role": "user", "content": "/no_think " + question,
                      "images": (b64 if isinstance(b64, list) else [b64])}],
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": QC_NUM_PREDICT},
    }
    if _CPU_ONLY:
        payload["options"]["num_gpu"] = 0

    async def _once(pl) -> dict | None:
        r = await client.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=pl)
        r.raise_for_status()
        msg = (r.json() or {}).get("message") or {}
        data = _pick_json((msg.get("content") or "").strip())
        if data is None:
            data = _pick_json((msg.get("thinking") or "").strip())
        return data

    last_err = None
    for attempt in range(retries + 1):
        try:
            data = await _once(payload)
            if data is not None:
                return data
        except Exception as e:
            last_err = e
            if _is_gpu_kernel_error(e) and not _CPU_ONLY:
                _CPU_ONLY = True
                print("[#306] 质检模型 CUDA 后端失效（device kernel image is invalid），"
                      "本次进程改用 CPU 推理", flush=True)
                payload["options"]["num_gpu"] = 0
                continue
            if attempt < retries:
                await __import__("asyncio").sleep(1.0)
    if last_err and not _CPU_ONLY:
        raise last_err
    return None


Q1 = (
    "只输出JSON，不写分析：{\"people\": 人数整数, \"size\": \"大特写/特写/近景/中景/全景/远景 选一个，"
    "没人填空镜\", "
    "\"style\": \"这张图的画风，从 赛璐璐平涂/手绘插画/写实/3D 里选一个\"}"
)

Q2_TMPL = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"seen": [下面这几样东西里、确实出现在画面中的，用原词照抄，没有就空数组]}\n'
    "候选：__PROPS__"
)

# 【#320】单问复核：q1 把「人数 / 景别 / 画风」三件事塞进一个 JSON，2b 常三件全答歪。
# P17 s5 实测：画面里三个人、明显 3D 渲染，q1 回「0 人 / 远景 / 手绘插画」，
# 于是 people + size + identity + style 四项一起判 fail，白烧一次重掷。
# 只在这两项看起来明显不对时各补问一句（每句一个字段），答对了就覆盖 q1。
Q1B_PEOPLE = ("看这张图，只输出JSON，不写分析、不解释：{\"people\": 画面里一共几个真人或角色，填整数}"
              "。注意：只要能看到人脸或身体就算一个人，包括被前景挡住一部分的人；"
              "背景里的路人不算，画面里没有人物填 0。")
Q1B_STYLE = ("看这张图，只输出JSON，不写分析：{\"photo\": 是不是真人实拍的照片(true/false), "
             "\"cg3d\": 是不是电脑 CG/3D 渲染或三维动画(true/false), "
             "\"drawing\": 是不是二维手绘/平涂插画(true/false)}")

Q3 = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"has_text": 画面里有没有带字的纸、标牌或屏幕(true/false),'
    ' "carrier": "带字的东西是什么，从 纸张/单据/标牌/屏幕/手机平板/其他 里选一个；没有字填 无",'
    ' "text_ok": 那些字是不是清晰规范的汉字(true/false，没有字填 false)}'
)

Q4 = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"action": "画面里每个人各在做什么，按 谁+动作+朝向 写，一句中文30字内；'
    '没有人物就写 无主要人物",'
    ' "extra": [画面里明显突兀、像多余出现的东西，中文；没有就空数组],'
    ' "pose_ok": 画面里的人姿势是否符合人体结构和物理常理（五官齐全、四肢数量正常、'
    '关节不朝反方向弯、双脚踏实地不悬空、手不穿过道具），true/false,'
    ' "pose_why": "不符合时指出错在哪，8字内，如 手臂反折/双脚悬空；正常填空"}'
)

# 【#229】第 5 问：道具与人的尺寸比例。
# 为什么必须单独问：六项里没有一项看"尺寸"，于是"一张报纸大得像海报、把人挡到只剩头"
# 的首帧能满分通过（P10 s4 现场：纸高 428px 对 110px 的头，判 pass 100）。
# 问法要具体到"能不能一只手拿住"，泛问"比例是否合理"2b 级模型基本都答合理。
Q5_TMPL = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"item": "画面里的 __PROP__ 是什么，5字内；没有就填 无",'
    ' "hand_ok": 这样东西的尺寸，是不是一只手或两只手能自然拿住的(true/false),'
    ' "covers": "它遮住了人物的多少，从 很少/半个上身/整个上身及以上 里选一个；画面没人填 无",'
    ' "height_ratio": 这个东西的高度大约占画面里那个人身高的几分之几，'
    '给 0 到 1 之间的小数（例如占三分之一填 0.33，跟人一样高填 1.0）；画面没人或看不出填 -1}'
)


# 【#239】第 6 问：人物与角色资产是不是同一个人。
# 为什么单独问：七项质检里没有一项看"脸"，于是 P11 s2 里两个人和资产板完全不像，
# 质检照样 100 分放行，用户只能靠肉眼一张张挑。做法是把**角色脸参考图**一起喂给
# VL，让它做"同人比对"而不是"凭记忆猜长相"。
Q6_TMPL = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"present": 画面里有没有清晰可辨的人物(true/false),'
    ' "hair": "主要人物的发型和发色，6字内，如 黑色短发",'
    ' "top": "主要人物上衣的颜色和类型，8字内，如 黑色连帽衫",'
    ' "bottom": "主要人物下装的颜色和类型，8字内，如 灰色紧身裤"}'
)

# 【#258】第 9 项：人体比例（头身比）。
# 为什么必须加：八项判据里没有一项量"人长得像不像人"。p11 s20 的首帧是"脸放大到
# 肩宽两倍、头顶冲出画面"的漫画大头贴，八项全过、判 100 分 pass —— 因为①人数对、
# ②景别对（镜头卡就写的特写）、③道具对、⑧脸也确实是老陈。唯一错的那件事，
# 恰好没有任何一问在看。问法必须给**两个可量化的比例**，不能让 2b 概括"比例是否正常"
# （它会答"正常"）；拿回来在程序里做除法，阈值才可控。
Q7 = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"head_h": 画面正中那个人，从下巴到头顶的高度占画面高度的几分之几，0到1的小数，'
    '画面里没有清晰的人物填 -1,'
    ' "body_h": 同一个人从下巴到脚底的高度占画面高度的几分之几，0到1的小数；'
    '**人很小、只占画面一小块也要照实给**（例如坐在远处、只占画高四成就填 0.4），'
    '只有"脚或腿被画面边缘切掉、看不到全身"才填 -1,'
    # 【#388-AG P27 ep15 s10 现场】画面里她只手正常大小，前景却横着一只三倍大的手，
    # 指节还断开（没有前臂），看起来像"巨人把手伸进画面"。手掌检测器只抓到她的那只
    # （前景手被裁到边缘、红光下 0 命中），任何基于关键点的判据都够不到 —— 只能问 VL。
    ' "hand_scale": {"mismatch": 画面里是否有**与人身比例明显不符的手**（比画面里的人手大'
    '两倍以上、或只有一只手没有前臂接进画面、或两只手的尺寸差得离谱），true/false,'
    ' "why": 一句话说明是哪只手、差多少，没有就填空字符串}'
)


# 【#263】画风族：质检按"族"比，不按细分类比。
# 2 级模型分不清"赛璐璐平涂"和"手绘插画"（同族），但能一眼分清"平涂 vs 照片一样的人脸"。
VL_STYLE_FAMILY = {"赛璐璐平涂": "2d", "手绘插画": "2d", "写实": "photo", "3D": "3d"}
STYLE_FAMILY_CN = {"2d": "2D 动画", "photo": "写实摄影", "3d": "3D 渲染"}


def expect_style_family(preset: str | None) -> str:
    """项目风格锁 → 画风族。取不到返回空串（judge 里按"未指定"跳过）。"""
    p = (preset or "").strip()
    if not p:
        return ""
    try:
        from ..style_presets import get_style
        s = get_style(p) or {}
    except Exception:
        s = {}
    label = str(s.get("label") or "")
    cat = str(s.get("category") or "")
    # 【#391 真 bug】原先只认预设 key 里有没有 "3d"、label 里有没有 "3D"，
    # 其余一律 return "2d"。黏土定格（clay_stopmotion）、盲盒、绒偶、体素、iso_25d
    # 这些 key 里没有 3d 字样的 3D 族风格全被当成"要 2D 动画"——
    # P30 实测 s1/s2 首帧明明是标准的黏土定格，QC 却连判两轮
    # 「要 2D 动画，画面是 3D」，白烧两轮 9 分钟。
    # 现在先查 style_presets.STYLE_FAMILY（出图侧唯一权威的族表），
    # 只有查不到（或查表失败）才退回按 key/label 的启发式。
    try:
        from ..style_presets import style_family
        fam = style_family(p)
    except Exception:
        fam = ""
    if fam in ("3d", "photo", "anime", "paint"):
        return {"3d": "3d", "photo": "photo"}.get(fam, "2d")
    if "3d" in p.lower() or "3D" in label:
        return "3d"
    if cat == "摄影写实" or p in ("photoreal", "cinematic_film"):
        return "photo"
    return "2d"

_SIZE_ORDER = ["大特写", "特写", "近景", "中景", "全景", "远景"]


def _size_idx(s: str) -> int:
    s = (s or "").strip()
    for i, k in enumerate(_SIZE_ORDER):
        if k and k in s:
            return i
    return -1


def _norm_props(items) -> list[str]:
    out = []
    for x in items or []:
        if isinstance(x, dict):
            x = x.get("name") or x.get("value") or ""
        x = str(x).strip()
        if x and x not in out:
            out.append(x)
    return out


# 【#355】道具名中英别名：VL 报的是英文（"brown leather strap"），期望名是中文。
# 汉字重合为 0 时靠这张表兜一层，只收"一眼确定是同一件东西"的词。
_PROP_EN_WORDS = (
    (("背带", "挎带", "肩带"), ("strap", "sling")),
    (("收录机", "录音机"), ("cassette player", "boombox", "radio", "recorder")),
    (("卡带", "磁带", "录音带"), ("cassette", "tape")),
    (("纸片", "纸条", "纸"), ("paper", "note", "slip", "sheet")),
    (("车票", "票"), ("ticket",)),
    (("名单", "名册"), ("list", "roster", "register")),
    (("登记簿", "簿", "册"), ("ledger", "booklet", "register", "book")),
    (("工牌", "胸牌", "证件"), ("badge", "id card", "lanyard")),
    (("吉他",), ("guitar",)),
    (("手表", "腕表"), ("watch",)),
    (("雨伞", "伞"), ("umbrella",)),
    (("瓶子", "瓶"), ("bottle",)),
    (("刀具", "刀"), ("knife", "blade")),
    (("手机",), ("phone",)),
    (("眼镜",), ("glasses",)),
    (("钥匙",), ("key",)),
    (("信封", "信"), ("envelope", "letter")),
)


def _prop_hit(expected: str, seen: list[str]) -> bool:
    e = expected.strip()
    if not e:
        return True
    for s in seen:
        if not s:
            continue
        if e in s or s in e:
            return True
        # 至少 2 个连续汉字重合（"乘客名单" vs "名单"、"公交票" vs "车票"）
        for i in range(len(e) - 1):
            if e[i:i + 2] in s:
                return True
    # 【#355 P22 s7 现场】VL 用英文报道具（"brown leather strap"），
    # 期望名是中文"吉他背带" → 汉字重合为 0，判"道具没入画"，
    # 而那条背带明明压在肩上。中英别名兜一层。
    _el = e.lower()
    _seen_l = [str(x).lower() for x in seen if x]
    for zh, ens in _PROP_EN_WORDS:
        if any(z in _el for z in zh):
            # 中文同义：期望"吉他背带"、VL 答"肩带" —— 两个汉字不重合，仍算同一件
            if any(any(z in s for z in zh) for s in _seen_l):
                return True
            if any(w in s for s in _seen_l for w in ens):
                return True
    # 纸类宽容：期望是"名单/票/信/文件"，模型只要认出"纸/纸张/文件"就算它在画面里
    # （2b 级模型读不出纸上的具体名目，硬要求它会一律判缺件——实测"乘客名单"被
    # 认成"纸"就丢掉，整条质检因此误判 fail）。
    if _PAPER_RE.search(e):
        for s in seen:
            if _PAPER_HIT_RE.search(str(s)):
                return True
    return False


# 【#194 道具名/内容对齐】"死亡登记簿"这类**书册类**原来不在纸类宽容里：
# VL 在 560 分辨率下只会说"一本深色小册子"，判据要求它说出"登记簿"三个字，
# 于是 s4/s11 反复被判"道具没入画"（其实册子就在手里）。补 簿/册/卷宗/台账/名录，
# 让"册子/簿册/本子"这类粗粒度描述也能命中。
_PAPER_RE = re.compile(r"名单|车票|公交票|信|文件|协议|合同|证件|卡|纸|照片|单据|报表|清单"
                       r"|档案|簿|册|卷宗|台账|名录")
_PAPER_HIT_RE = re.compile(r"纸|纸张|文件|信件|信|单据|清单|名单|票|卡|照片|表格|笔记本"
                            r"|证件|簿|册|本子|书|卷宗|台账|名录")


# 【#388-AC 口径】大件固定陈设不算"逐镜道具"。
# P27 ep15 的「染缸」：拆解把它写进每镜 props（它是这场戏的场地主体），于是 QC 每镜都
# 要求画面里"辨出一口染缸"。中景/近景里染缸只露一段缸沿或干脆在画外，2b 级 VL 从来报不出
# 它 → s7/s9/s20/s22 连判「道具没入画」，重出一次还是同一个判词。这和 #388-W 的家具是
# 一类东西：**属于场景板（置景），不是随人走的道具**。
# 口径（本条生效后全片统一）：
#   1. 陈设类大件（缸/槽/池/罐/炉/管道/传送带/机床…）只在"本镜动作直接操作它"时硬判；
#      其余情况记进 issues 供人看，不判 fail、不扣分。
#   2. "直接操作"必须是同一句里既点名了它、又有接触类动词（伸进/塞进/捞出/舀/倒进…）。
#      只写"旁边""背景是"不算——那正是把置景当道具的老毛病。
_SET_DRESSING_RE = re.compile(r"缸|槽|池|罐|炉|锅炉|管道|管线|传送带|机床|车床|熔炉|反应釜")
_SET_DRESSING_VERBS = ("伸进", "探进", "摸进", "塞进", "塞入", "倒进", "灌进", "舀", "捞",
                       "拖进", "翻进", "爬上", "踢翻", "掀开", "砸", "靠在", "伏在", "趴在")


def _is_set_dressing(name: str) -> bool:
    """陈设类大件（场景置景）——按 #388-AC 口径不作为逐镜道具硬判。"""
    return bool(_SET_DRESSING_RE.search(name or ""))


def _set_dressing_in_action(shot, name: str) -> bool:
    """本镜动作是否**直接操作**这件陈设（伸手进缸、把尸体塞进缸里）。"""
    n = (name or "").strip()
    if not n:
        return False
    blob = " ".join(str(getattr(shot, k, "") or "") for k in
                    ("subject_action", "blocking", "state", "beat"))
    for seg in re.split(r"[。；;]", blob):
        if n in seg and any(v in seg for v in _SET_DRESSING_VERBS):
            return True
    return False


def _char_names(shot) -> list[str]:
    # 【#388-AF】纯物件/屏幕特写（提示词里带着"画面里只有这块屏/这件物"）在画面上
    # **不该有人**：名单里挂着的角色只是叙事关联，不是画内主体。这里返回空表，
    # 质检的"期望 1 人"才会变成"期望 0 人"，否则一张正确的屏幕特写会被判"缺人"，
    # 反过来一张"人举着手机"的中景反而算达标（s25 就是这么一路 84 分挂着的）。
    _pr = str(getattr(shot, "image_prompt", "") or "").lower()
    if ("the only subject in this frame" in _pr or "no person in frame" in _pr
            or "macro crop inside the bezel" in _pr):
        return []
    try:
        raw = json.loads(shot.characters_json or "[]")
    except Exception:
        raw = []
    out = []
    for c in raw:
        n = c.get("name") if isinstance(c, dict) else c
        n = str(n or "").strip()
        if n and n != "{}":
            out.append(n)
    return out


def _staged_chars(shot) -> list[str]:
    """【#247】这一镜**真正排进画面**的角色。

    characters_json 是全镜涉及名单，blocking 才是站位。P11 s7/s8 名单里有 3 人，
    blocking 只写"前景：老陈（左），中景偏右：中年男子"——林晚根本不在画里，
    拿 3 人去判人数，这两镜永远判"缺人"，VL 怎么数都不对。
    规则：blocking 里点到的才算；一个都没点到（blocking 只描述动作）时退回全名单。
    """
    names = _char_names(shot)
    if len(names) <= 1:
        return names
    blk = str(getattr(shot, "blocking", "") or "")
    staged = [n for n in names if n and n in blk]
    return staged or names


def _face_ref_path(db, shot, name: str) -> str:
    """取角色脸参考图（质检同人比对用）：face_lock → 资产 kind=face_ref → 整张设计板。

    【#239】比对必须喂"这张脸"本身，不能喂整张三视图设计板——板上还有正面/侧面/背面
    和色卡，2b 级 VL 会把"版式"当成人来比，判什么都说像。
    """
    try:
        from sqlalchemy import select

        from ..db import AssetImage, Character
        c = db.scalars(select(Character).where(
            Character.project_id == shot.project_id, Character.name == name)).first()
        if c is None:
            return ""
        p = str(getattr(c, "face_lock_path", "") or "")
        if p and Path(p).exists():
            return p
        r = db.scalars(select(AssetImage).where(
            AssetImage.character_id == c.id,
            AssetImage.kind.in_(("face_ref", "portrait"))).order_by(AssetImage.id.desc())).first()
        p = str(getattr(r, "file_path", "") or "") if r else ""
        return p if p and Path(p).exists() else ""
    except Exception:
        return ""


def _staged_props(shot) -> list[str]:
    """【#247】这一镜**排进画面**的道具：动作或站位里点到名的才算。

    props_json 是"本镜涉及的道具"清单，转场镜里常挂着上一镜留下的物件。
    P11 s7（老陈被扯手腕）清单里有车票，但动作/站位里一个字没提车票，
    判"缺车票"就是拿清单当构图，重跑多少轮都补不出来。
    一个道具名都没点到时按"本镜不用道具"处理，省掉一次注定失败的判据。
    """
    names = _prop_names(shot)
    if not names:
        return []
    src = " ".join(str(getattr(shot, k, "") or "") for k in
                   ("subject_action", "blocking", "state", "props_note"))
    staged = [p for p in names if p and p in src]
    return staged


def _prop_names(shot) -> list[str]:
    try:
        raw = json.loads(shot.props_json or "[]")
    except Exception:
        raw = []
    out = []
    for p in raw:
        n = p.get("name") if isinstance(p, dict) else p
        n = str(n or "").strip()
        if n and n != "{}":
            out.append(n)
    return out


_COLOR_EN2CN = {"black": "黑", "white": "白", "grey": "灰", "gray": "灰", "silver": "银",
                "navy": "深蓝", "blue": "蓝", "brown": "棕", "red": "红", "green": "绿",
                "beige": "米", "khaki": "卡其", "olive": "军绿", "pink": "粉", "yellow": "黄"}
_COLOR_CN = set(_COLOR_EN2CN.values()) | {"黑", "白", "灰", "蓝", "棕", "红", "绿", "米", "卡其"}
_GARMENT_WORDS = ("sweater", "hoodie", "shirt", "blazer", "suit", "jacket", "coat", "dress",
                  "t-shirt", "tee", "uniform", "vest", "trench")
# 【#239】VL 用中文答（"黑色连帽衫"），资产槽位是英文（"black oversized sweater"）。
# 形制比对必须做中英对照，否则"毛衣 vs 连帽衫"这种同义/近义永远判不像（s1 实测误杀）。
_GARMENT_CN = {"sweater": ("毛衣", "针织衫", "针织", "卫衣", "连帽衫", "长袖", "套头", "毛衫", "上衣"),
               "hoodie": ("连帽衫", "卫衣", "连帽卫衣", "长袖"),
               "shirt": ("衬衫", "衬衣"), "blazer": ("西装", "西服外套", "西装外套"),
               "suit": ("西装", "套装"), "jacket": ("夹克", "外套", "外衣", "皮衣", "冲锋衣"),
               "coat": ("大衣", "外套", "风衣"), "dress": ("连衣裙", "裙子"),
               "t-shirt": ("T恤", "体恤"), "tee": ("T恤",),
               "uniform": ("制服", "校服", "工作服"), "vest": ("马甲", "背心"),
               "trench": ("风衣",)}
# 【#247】服装形制"归一"：VL 只有一句口头描述（"黑色长袖"），资产槽位写的是
# "black oversized sweater"。原实现拿 "毛衣" 去子串匹配 "黑色长袖"，同一个人被判换了衣。
# 这里给每个形制配一组"等价说法"，任一命中即视为相符（上衣类通用词放进来，
# 但冷暖季/正式度差异大的（西装 vs 卫衣）仍分开，避免把制服换成毛衣也放过）。
_GARMENT_SYN = {
    "sweater": ("毛衣", "针织", "长袖", "套头", "毛衫", "卫衣", "连帽",
                "oversized", "knit", "sweater", "hoodie"),
    "hoodie": ("连帽", "卫衣", "长袖", "hoodie"),
    "shirt": ("衬衫", "衬衣", "shirt"),
    "blazer": ("西装", "西服", "jacket", "blazer"),
    "suit": ("西装", "套装", "suit"),
    "jacket": ("夹克", "外套", "外衣", "皮衣", "冲锋衣", "jacket", "coat"),
    "coat": ("大衣", "风衣", "外套", "coat"),
    "dress": ("连衣裙", "裙子", "dress"),
    "t-shirt": ("t恤", "体恤", "短袖", "tee"),
    "tee": ("t恤", "短袖", "tee"),
    "uniform": ("制服", "校服", "工作服", "uniform"),
    "vest": ("马甲", "背心", "vest"),
    "trench": ("风衣", "trench"),
}
_GENERIC_TOPS = ("上衣", "上装", "衣服", "短袖", "长袖")


def _colors_in(text: str) -> set[str]:
    """从中文/英文描述里抽出颜色词（"黑色短发" → {黑}；"black sweater" → {黑}）。

    【#247】英文必须按**单词边界**匹配：老写法 `en in t` 让 "tatte**red** denim jacket"
    抽出"红"，于是 s18 每轮都判"上衣要红、画面是黑色牛仔夹克"，重出多少版都过不去。
    同类坑：greyed/blackish 里的 red、black；hereditary 里的 red。
    """
    t = (text or "").lower()
    out = set()
    for en, cn in _COLOR_EN2CN.items():
        if re.search(r"(?<![a-z])" + en + r"(?![a-z])", t):
            out.add(cn)
    out |= {cn for cn in _COLOR_CN if cn in (text or "")}
    # "深蓝" 同时含 "蓝"，保留具体色即可，不必再补上位色
    return out


def _look_expect(db, shot) -> dict:
    """角色槽位 → 质检比对面的期望值（六层圣经里的可判层）。

    【#247】改成**返回本镜所有角色的期望**，判定时"命中任意一个"即算相符。
    原因（P11 实测）：s5/s6 里 VL 描述的是林晚（黑色短发/黑上衣），
    但 `_char_names(shot)[0]` 取到的是老陈（灰发/蓝上衣）→ 每镜必判"不像"。
    单人镜只有一个角色，行为不变；多人镜不再因为"先写了谁"而误杀。
    【#241】分层走 `character_bible.bible_of()`，与生成侧共用同一份实现。
    """
    try:
        from sqlalchemy import select

        from ..db import Character
        from . import character_bible as cb
        names = _char_names(shot)
        if not names or db is None:
            return {}
        rows = db.scalars(select(Character).where(
            Character.project_id == shot.project_id,
            Character.name.in_(names[:4]))).all()
        by_name = {c.name: c for c in rows}
        chars = []
        for nm in names[:4]:
            c = by_name.get(nm)
            if c is None:
                continue
            try:
                slots = json.loads(c.prompt_json or "{}")
            except Exception:
                slots = {}
            if not isinstance(slots, dict) or not slots:
                continue
            bible = cb.bible_of(slots)
            top, bottom, shoe = bible.get("top") or "", bible.get("bottom") or "", \
                bible.get("shoe") or ""
            clo = " ".join(x for x in (top, bottom, shoe) if x)
            garments = [w for w in _GARMENT_WORDS if w in clo.lower()]
            chars.append({"name": nm,
                          "hair_color": list(_colors_in(bible.get("hair") or "")),
                          "top_color": list(_colors_in(top)),
                          "bottom_color": list(_colors_in(bottom)),
                          "shoe_color": list(_colors_in(shoe)),
                          "garments": garments[:3],
                          "garment_cn": [cn for g in garments[:3] for cn in _GARMENT_CN.get(g, ())],
                          "layers": {"hair": bible.get("hair") or "", "top": top,
                                     "bottom": bottom, "shoe": shoe,
                                     "accessory": bible.get("accessory") or "",
                                     "palette": bible.get("palette") or ""}})
        if not chars:
            return {}
        first = dict(chars[0])
        first["chars"] = chars
        return first
    except Exception:
        return {}


def _prop_expect(db, shot) -> tuple[float, str, str]:
    """本镜主角道具的尺寸期望：(允许占身高比例上限, 道具名, 尺寸档位)。

    【#242】治"一张 21×15cm 的通报被画成挡半身的海报"：设定里本来就写了物理尺寸，
    质检不再只靠"一只手能不能拿住"这种主观判断，而是拿 VL 报出的 `height_ratio`
    跟档位上限做数值比较。取不到道具就返回 (0, "", "")。
    """
    try:
        from sqlalchemy import select

        from ..db import Prop
        from . import character_bible as cb
        names = _prop_names(shot)
        if not names or db is None:
            return 0.0, "", ""
        rows = db.scalars(select(Prop).where(Prop.project_id == shot.project_id)).all()
        by_name = {p.name: p for p in rows}
        obj = by_name.get(names[0])
        if obj is None:
            return 0.0, names[0], ""
        try:
            pj = json.loads(obj.prompt_json or "{}")
        except Exception:
            pj = {}
        subj = str((pj or {}).get("subject") or obj.description or obj.base_prompt or "")
        cls, ratio = cb.prop_size_class(subj)
        return float(ratio), names[0], cls
    except Exception:
        return 0.0, "", ""


# ---------------------------------------------------------------- 角色年龄表（#326）

# VL 取证回的是"一个成年男人拉住一个女孩"，它不会叫角色名。内容判据先把这些人称说法
# 归一到同一个符号，再比 2-gram——否则「卡写陈九斤、画面写成年男性」永远零重合，
# 被判成"画面讲的是另一件事"（P18 S1 实测：连跑 4 轮、白烧 20 分钟仍 fail，
# 而画面本身是对的）。长词在前，避免"中年男人"先被"男人"吃掉。
_PERSON_REFS = (
    "上了年纪的男人", "上了年纪的女人", "中年男性", "中年女性", "中年男子", "中年女子",
    "中年男人", "中年女人", "老年男性", "老年女性", "老年男人", "老年女人",
    "年轻男性", "年轻女性", "年轻男子", "年轻女子", "年轻男人", "年轻女人",
    "成年男性", "成年女性", "成年男子", "成年女子", "成年男人", "成年女人",
    "小男孩", "小女孩", "男童", "女童", "男孩", "女孩", "少年", "少女",
    "老头", "老太太", "老人", "大爷", "大妈", "孩子", "儿童", "小孩",
    "男性", "女性", "男子", "女子", "男人", "女人", "男士", "女士",
    "人影", "身影", "人",
)
_PERSON_RE = re.compile("|".join(sorted(_PERSON_REFS, key=len, reverse=True)))
# 年龄表冲突判定用：画面里出现"成年/中年/老年"称谓 = 成人说法
_ADULT_REF_RE = re.compile(r"成年|中年|老年|男人|女人|男性|女性|男子|女子|老人|老头|老太太|大爷|大妈")
_MINOR_REF_RE = re.compile(r"男孩|女孩|男童|女童|少年|少女|孩子|儿童|小孩")

# 近义动词归一：用户口径是"措辞差异不算错"。卡里写"拽住"，VL 复述成"拉住"，
# 原来的 2-gram 比对零命中→误判内容无关（P18 S1 的另一个来源）。这里把它们
# 归到同一个动作词，只归一语义确实相同的组，不碰"推/拉"这种方向相反的。
_VERB_GROUPS = {
    "抓": ("拽住", "拉住", "抓住", "扯住", "揪住", "攥住", "握住", "拖住",
           "拽", "拉", "扯", "揪", "攥", "握", "抓", "拖"),
    "跑": ("奔跑", "疾走", "快跑", "跑", "奔", "冲"),
    "走": ("行走", "迈步", "踱步", "走"),
    "站": ("站立", "站着", "伫立", "站", "立着"),
    "坐": ("坐下", "瘫坐", "盘坐", "坐"),
    "蹲": ("蹲下", "蹲伏", "蹲身", "蹲"),
    "俯身": ("俯身", "弯腰", "弓身"),
    "看": ("注视", "凝视", "打量", "盯着", "看着", "望", "盯", "看"),
    "说": ("低语", "嘀咕", "喊叫", "说话", "说", "讲", "喊", "叫", "念"),
    "推": ("推开", "推搡", "推"),
    "举": ("举起", "抬高", "托起", "端起", "举", "抬", "托", "端"),
    "转身": ("转身", "回头", "扭身"),
    "递": ("递给", "交给", "递过", "递"),
    "打开": ("掀开", "翻开", "打开"),
    "挖": ("挖掘", "刨", "掘", "挖"),
    "扶": ("扶住", "扶"),
    "挡": ("挡住", "拦住", "挡", "拦"),
}
_VERB_CANON = {w: c for c, ws in _VERB_GROUPS.items() for w in ws}
_VERB_RE = re.compile("|".join(sorted(_VERB_CANON, key=len, reverse=True)))
_PUNCT_RE = re.compile(r"[，,。.;；：:、\s\"'“”‘’（）()【】\[\]]")


def _norm_action(text: str, names=None) -> str:
    """动作描述归一：角色名 → 人，人称 → 人，近义动词 → 同一动作词，去标点。

    归一后两边只留"谁做了什么"，2-gram 才有意义。`names` 是本镜角色名
    （陈九斤/小满…），必须先按名字换掉，否则名字两个字会当成动作词去比。
    """
    t = str(text or "")
    if not t:
        return ""
    for n in sorted([str(x) for x in (names or []) if x], key=len, reverse=True):
        if len(n) >= 2:
            t = t.replace(n, "人")
    t = _PERSON_RE.sub("人", t)
    t = _VERB_RE.sub(lambda m: _VERB_CANON[m.group(0)], t)
    return _PUNCT_RE.sub("", t)


def _verbs_in(text: str) -> set[str]:
    """描述里出现的动作词（已归一）；"没抓到任何动作"返回空集。"""
    return {_VERB_CANON[m.group(0)] for m in _VERB_RE.finditer(str(text or ""))}


# 【P44】"道具被正确使用"也算动作对上。镜头卡写"双手握住扫帚柄，刷毛接触石板地面"，
# 取证模型复述成"蹲着扫地" —— 握（抓组）与扫（不在动词表）八竿子打不着，
# 2-gram 也零命中（扫地 / 扫帚 不共享二连），于是首帧被判"拍的不是镜头卡写的事"。
# 判据：卡里点了某件道具 + 画面出现"用这件道具的动词" → 认作同一件事。
_USE_VERBS = ("扫", "擦", "拭", "拖", "掸", "刷", "挥", "捧", "托", "抱", "举", "端",
              "夹", "提", "拎", "背", "扛", "推", "拉", "翻", "写", "读", "端详")


def _prop_use_hit(want: str, seen: str, props) -> str:
    """道具被正确使用则返回道具名，否则空串。"""
    w, s = str(want or ""), str(seen or "")
    if not w or not s:
        return ""
    for p in (props or []):
        name = str(p or "").strip()
        if len(name) < 1 or name in ("无", "None"):
            continue
        if name not in w:
            continue
        # 道具名在卡里，画面里出现它的使用动词（或道具名本身）即认对
        if name in s or any(v in s for v in _USE_VERBS):
            return name
    return ""


def _cast_age_table(db, shot) -> list[dict]:
    """本镜角色的年龄表：名字 / 年龄 / 性别 / 是否未成年。

    【#326】内容判据接这张表：VL 把 12 岁的小满读成"成年女性"时，不再判
    "画面内容与镜头卡无关"（那是把取证模型的年龄误读当画面错误），改为记一条
    取证偏差；年龄本身对不对由 identity/角色参考图那条线管。
    取不到角色或槽位就返回空表，判据退回老行为。
    """
    try:
        from sqlalchemy import select

        from ..db import Character
        from . import character_bible as cb
    except Exception:
        return []
    names = _char_names(shot)
    if not names or db is None:
        return []
    try:
        rows = db.scalars(select(Character).where(
            Character.project_id == shot.project_id,
            Character.name.in_(names[:4]))).all()
    except Exception:
        return []
    out: list[dict] = []
    for c in rows:
        try:
            slots = json.loads(c.prompt_json or "{}")
        except Exception:
            slots = {}
        if not isinstance(slots, dict):
            slots = {}
        bible = cb.bible_of(slots)
        who = str(bible.get("who") or "")
        m = re.search(r"\b(\d{1,2})-year-old\b", who)
        age = int(m.group(1)) if m else 0
        gender = "female" if re.search(r"\b(woman|girl)\b", who) else (
            "male" if re.search(r"\b(man|boy)\b", who) else "")
        out.append({"name": c.name, "age": age, "gender": gender,
                    "minor": bool(age and age < 18)})
    return out


def _age_conflict(seen: str, table: list[dict] | None) -> str:
    """VL 的人称与年龄表冲突时给一句话；无冲突/无表返回空串。

    只抓"表里有未成年、画面却全用成年称谓"这一种：多人镜里成人与儿童同框时，
    画面描述里通常两者都会出现（"男人……女孩"），不算冲突。
    """
    if not table or not seen:
        return ""
    minors = [c for c in table if c.get("minor")]
    if not minors:
        return ""
    if not _ADULT_REF_RE.search(seen) or _MINOR_REF_RE.search(seen):
        return ""
    nm = minors[0]
    _age = nm.get("age") or 0
    return (f"年龄表：{nm['name']}设定为{_age}岁儿童，画面描述全用成年称谓"
            if _age else f"年龄表：{nm['name']}设定为未成年人，画面描述全用成年称谓")


def judge(shot, q1: dict | None, q2: dict | None, q3: dict | None,
          q4: dict | None = None, q5: dict | None = None, q6: dict | None = None,
          expect_look: dict | None = None, free_comfy: bool = True,
          expect_prop_ratio: float = 0.0, q7: dict | None = None,
          expect_style: str = "", panels: dict | None = None,
          hands: dict | None = None, expect_cast: list | None = None,
          body: dict | None = None) -> dict:
    """把三次取证拼成判定。规则全在这里，改判据只改这个函数。"""
    items: list[dict] = []
    issues: list[str] = []
    # 【#347】未取证清单：该查却没查到的判据（VL 空答、返回 -1）。
    # 这些不判 fail（2b 偶尔空答，一空答就重出会白烧 8 分钟显卡），但**不许再记满分**，
    # 也不许再写"ok=True 未取证"这种自相矛盾的记录——"没查"必须看得见。
    _unverified: list[str] = []

    names = _staged_chars(shot)
    expect_people = len(names)
    # 【#239】人群镜不按精确人数判：镜头卡写的就是"整车乘客一起举手"，
    # 背景群众本来就该在画面里（P11 s2 实测 VL 数到 8 人）。
    # 只在这种镜头里放宽，普通镜头多一个人照样 fail。
    _crowd_src = " ".join(str(getattr(shot, k, "") or "") for k in
                          ("subject_action", "blocking", "state"))
    _crowd = bool(re.search(r"众|人群|群众|乘客|众人|围观|一群|许多人|所有人|一起|multiple|several|crowd|passengers",
                            _crowd_src))
    # 【#202】景别按**起幅**判，不是整镜的 shot_size。
    # 现场（P9 s19）：shot_size=远景、framing_start=中景、framing_end=远景，
    # 动作是"镜头拉远"——首帧本来就该是中景，可判据拿 shot_size 去比，
    # 于是每跑一次都判"景别偏了：要远景，画面接近中景"，重跑多少次都不会通过。
    # 质检的对象是首帧，判据必须跟着首帧的时刻走。
    shot_size = ((getattr(shot, "framing_start", "") or "").strip()
                 or (shot.shot_size or "").strip() or "中景")
    size_is_closeup = any(k in shot_size for k in ("特写", "近景"))
    is_empty_shot = expect_people == 0
    # 【#247】道具期望与人数校验同层使用，必须先于 ① 求值
    expect_props = _staged_props(shot)

    # ① 人数
    seen_people = q1.get("people") if isinstance(q1, dict) else None
    try:
        seen_people = int(seen_people)
    except Exception:
        seen_people = None
    if seen_people is None:
        items.append({"k": "people", "ok": True, "why": "模型未给出人数，跳过"})
    elif is_empty_shot:
        # 【#247】空镜里只出现"手/手臂/局部"不算违规：镜头卡写的就是"手攥住车票"
        # （P11 s9），VL 数到"1 人"其实是那只手。物件镜（本镜有道具）且 VL 没描述头发
        # （只有手没有头）时同样放过——道具不可能自己悬空，必然有一只手。
        _local = re.search(r"手|手臂|指节|指|腕|局部|脚尖",
                           " ".join(str(getattr(shot, k, "") or "") for k in
                                    ("subject_action", "blocking")))
        # 【#303 真 bug】P14 s9（空镜·站台）出成一张男性侧脸大特写，QC 却给了 100 分：
        # 因为镜头卡的 blocking 里带"局部"二字，`_local` 于是放行——判据看的是**镜头卡
        # 怎么写**，而不是**画面里是什么**。改成看 VL 对画面的描述：只要描述里出现
        # 脸/头/眼/人，就不再是"局部"，空镜必须判 fail。
        # 【#306 真 bug】这里写成了 `" ".join(a, b)`——`str.join` 只收一个可迭代对象，
        # 于是每个"空镜 + VL 描述了动作"的镜都会抛 TypeError，整条质检任务直接 failed
        # （P15 ep13 补检跑到第 15 镜炸掉，前 14 镜的结论白跑）。判定逻辑本身没变，
        # 只是把两个字符串先放进一个列表。
        _desc = " ".join([str((q4 or {}).get("action") or ""),
                          str((q4 or {}).get("pose_why") or "")])
        if re.search(r"脸|头|眼|面容|表情|眉毛|嘴|侧脸|正脸|men|man|woman|person|face|head", _desc, re.I):
            _local = None
        _prop_hand = (bool(expect_props) and seen_people <= 1
                      and not str((q6 or {}).get("hair") or "").strip())
        ok = seen_people == 0 or bool(_local) or _prop_hand
        # 【#330 P18 s12 现场】镜头卡写的是「同伴尸体眼眶流出黑血滴落地面」，画面给的正是
        # 一颗带血的死人头，VL 却按"有脸 → 1 人"判死。尸体不是活人：
        # 卡片正文点了尸体类物、且 VL 描述里也是尸/血/闭眼这类死人特征时才放过。
        if (not ok) and seen_people == 1:
            _card_txt = " ".join(str(getattr(shot, k, "") or "") for k in
                                 ("subject_action", "blocking", "state", "composition", "task"))
            # 卡片写明是尸体类时，画面里"1 人"就是死人本身。VL 对死人的描述经常只有
            # "一张脸/闭着眼/半张脸"（P18 s12 实测），所以不强制要求描述里带"尸"字。
            if re.search(r"尸体|尸骸|尸身|骸骨|骷髅|遗骸|白骨|人骨|残肢", _card_txt):
                ok = True
        items.append({"k": "people", "ok": ok,
                      "why": "空镜应无人" if seen_people == 0 else
                             (f"空镜只拍局部（手/物件），识别到 {seen_people} 人不作硬判"
                              if ok else f"空镜里出现了 {seen_people} 人")})
        if not ok:
            issues.append(f"本镜是空镜，画面却有 {seen_people} 人")
    elif size_is_closeup and expect_people == 1 and seen_people == 0:
        # 特写/近景可能只拍到局部（手、半张脸），VL 数不到人属正常，不判错
        items.append({"k": "people", "ok": True, "why": "特写只拍局部，未识别人物可接受"})
    elif _crowd and seen_people >= expect_people:
        items.append({"k": "people", "ok": True,
                      "why": f"人群镜：主角 {expect_people} 人在画，背景群众 {seen_people} 人不作硬判"})
    elif seen_people == expect_people + 1 and any(k in shot_size for k in ("全景", "远景")):
        # 【#347】单人镜的全景里多出 1 人：镜头卡只登记主体，可同场景的另一个角色
        # 站在画里完全正常（P21 s17：卡写"怪物"，画面是林默 + 灰人，两人都在便利店）。
        # 但也不能记满分——单帧分不清"配角在场"和"模型自加路人"。
        items.append({"k": "people", "ok": True, "st": "unknown",
                      "why": f"全景多出 1 人（期望 {expect_people}、数到 {seen_people}）："
                             "若是同场景其他角色在场属正常，需人工确认是不是模型自加"})
        _unverified.append("people")
    elif expect_people >= 2 and seen_people > expect_people:
        # 【#247】多人镜不因"多出来的人"判死：VL 把背景路人/模型自加的路人算进人数是常态
        # （P11 s7 期望 3 人、VL 数到 4 人，重跑两轮都是 4 人）。主角齐了就算过，
        # 缺人（seen < expect）仍然 fail —— 那才是主角被挤出画面的真错。
        items.append({"k": "people", "ok": True,
                      "why": f"多人镜：{expect_people} 位主角已在画（VL 共数到 {seen_people} 人，多出的按背景路人处理）"})
    else:
        ok = seen_people == expect_people
        items.append({"k": "people", "ok": ok,
                      "why": f"期望 {expect_people} 人，实际 {seen_people} 人"})
        if not ok:
            more = seen_people > expect_people
            issues.append(f"人数不对：期望 {expect_people} 人，画面有 {seen_people} 人"
                          + ("（多出来的可能是背景路人或模型自加）" if more else "（主角没入画或被遮挡）"))

    # ② 景别
    seen_size = str((q1 or {}).get("size") or "").strip()
    a, b = _size_idx(shot_size), _size_idx(seen_size)
    if b < 0 or a < 0:
        items.append({"k": "size", "ok": True, "why": f"景别无法比对（懂{seen_size or '?'}／要{shot_size}）"})
    else:
        delta = abs(a - b)
        # 【#303】双人「特写」的容差放到两档：镜头卡要「特写」却塞两个人，
        # 画面必然是双人中景（two-shot），差两档是镜头卡自身的矛盾，不算出图错。
        _tol = 2 if (expect_people >= 2 and "特写" in (shot_size or "")) else 1
        # 【#330 P18 s5/s7 现场】空镜里没有人物可当"身高尺"，VL 判景别只能凭纵深猜，
        # 15 度仰角的墓道全景被判成"近景"、白骨前景被判成"全景"都是实测误判。
        # 空镜放宽到两档：景别本身仍要对比，但不再用它判死一张构图正确的空镜。
        if expect_people == 0:
            _tol = max(_tol, 2)
        ok = delta <= _tol
        # 【#347】全景/远景 ↔ 中景 这一档不再互相容差。
        # P21 s14 写着"全景 full body"，画面是中景、人只占画高 38%，判据却记
        # "相差1档，容差内通过"。全/中/近三档之间差一档就换了叙事功能（交代空间 vs 演动作），
        # 而且实测这一档的漂移正是"人和场景比例不协调"的同一处病根。
        # 特写/近景之间、近景/中景之间仍给 1 档（VL 对这两档最不可靠）。
        _WIDE = ("远景", "全景")
        _MID = ("中景",)
        _size_unknown = False
        _size_note = ""
        if delta == 1 and expect_people > 0 and (
                (shot_size in _WIDE and seen_size in _MID)
                or (shot_size in _MID and seen_size in _WIDE)):
            # 【#347 三轮】这里原来一律判死，实测误伤：P21 s14 第 4 版人物从头到脚
            # 完整入画、占画高 52%、纵深也够，VL 读成"中景"就被判 fail 84，
            # 可这恰恰是标准全景构图（全 = 人在环境里而且看得清，不是"人必须很小"）。
            # 改成**用占高仲裁**：全景的人占 25%~78% 都算正常；拿不到占高证据时
            # 不下结论（记 unknown），而不是直接判死。
            # 真正"人比景别该有的小"由 ⑨ anatomy 的 body_h < 0.50 拦，那条是量出来的。
            _bh = -1.0
            try:
                _bh = float((q7 or {}).get("body_h"))
            except Exception:
                _bh = -1.0
            if _bh > 0:
                if 0.25 <= _bh <= 0.78:
                    _size_note = (f"，人占画高 {_bh:.0%}，落在全景的正常范围"
                                  "（25%~78%）内")
                else:
                    ok = False
            else:
                _size_unknown = True
                _size_note = "，占高未取证，这一档差需人工看"
        # 差一档算通过（VL 判景别本身有漂移，差两档才叫错），但文案要说清，
        # 否则「要全景，画面是中景，ok=true」看起来像自相矛盾。
        why = f"要 {shot_size}，画面是 {seen_size}"
        if ok and delta >= 1:
            why += _size_note or f"（相差{_tol if _tol == 1 else '一~两'}档，容差内通过）"
        if _size_unknown:
            items.append({"k": "size", "ok": True, "st": "unknown", "why": why})
            _unverified.append("size")
        else:
            items.append({"k": "size", "ok": ok, "why": why})
        if not ok:
            issues.append(f"景别偏了：要 {shot_size}，画面接近 {seen_size}")

    # ②b 【#352】人体占画幅**量测**判据（像素级，不依赖 VL）
    # 为什么单列一条：`size` 只能拿 q7（VL 目测）仲裁占高，而 q7 在 P21 上长期返回 -1，
    # 于是"人比收银台还高""人占画高 60%"这类缺陷永远记 unknown、永远拦不住。
    # 这里用 COCO 姿态模型量真实像素占比。**只对接地（坐/躺/靠）的全景/远景设硬门槛**：
    #   - 站着的人在全景里本来就可能占 60%（双人对峙、近距对话），套门槛会大面积误伤；
    #   - 坐/躺的人视觉上必须明显矮于身边柜台台面，超过 42% 就是 #349~#351 连着四轮的
    #     同一个病（P21 s14：50% / 44% / 39% 三版实测，只有 39% 那版看起来对）。
    _body = body if isinstance(body, dict) else {}
    _occ = float(_body.get("occ") or -1.0)
    # 总开关：$env:SIZE_OCC_GATE="0" 一行关掉这条判据（不用回退代码就能停用）
    if (os.environ.get("SIZE_OCC_GATE") or "").strip().lower() in ("0", "off", "false", "no"):
        _occ = -1.0
    if (_occ > 0 and expect_people > 0 and shot_size in ("远景", "全景")):
        _act_blob = " ".join(str(getattr(shot, k, "") or "") for k in
                            ("subject_action", "blocking", "state"))
        if re.search(r"坐|瘫|蜷|弓着|靠墙|倚|跪|蹲|趴|伏地|躺|卧", _act_blob):
            # 阈值可用环境变量临时压紧/放宽（做"重投闭环"的压测时不必改代码）：
            #   $env:SIZE_OCC_MAX_GATE="0.30" → 故意把门槛压到 30%，看它会不会自动换种子重掷
            try:
                _lim = float(os.environ.get("SIZE_OCC_MAX_GATE") or 0.42)
            except Exception:
                _lim = 0.42
            if _occ > _lim:
                items.append({"k": "size_occ", "ok": False,
                              "why": f"坐/躺的全景里人占画高 {_occ:.0%}，超过量测上限 "
                                     f"{_lim:.0%}——人和柜台/货架的比例会失真"})
                issues.append(f"人与环境比例失真：人占画高 {_occ:.0%}（坐/躺的全景应低于 "
                              f"{_lim:.0%}）")
            else:
                items.append({"k": "size_occ", "ok": True,
                              "why": f"人占画高 {_occ:.0%}，低于坐/躺全景的上限 {_lim:.0%}"})
        else:
            items.append({"k": "size_occ", "ok": True, "st": "unknown",
                          "why": f"站姿全景不设占高门槛（量测占高 {_occ:.0%}，仅记录）"})
    elif _occ > 0 and shot_size not in ("远景", "全景"):
        items.append({"k": "size_occ", "ok": True, "st": "unknown",
                      "why": f"{shot_size}不做占高判据（量测占高 {_occ:.0%}，仅记录）"})

    # ③ 道具
    seen_props = _norm_props((q2 or {}).get("seen") or (q2 or {}).get("props"))
    # 【#195】Q2 问的是"画面里有哪些道具"，带字纸几乎必然漏报——VL 只把它当"一张纸"
    # 或在特写里被手挡住（P9 s11 实测：名单就在画面正中，Q2 仍返回空数组，判 fail）。
    # 但 Q3 会稳定报出载体，所以纸类道具在"有字 + 载体是纸/单据/表格"时视为已入画。
    if expect_props and not any(_prop_hit(p, seen_props) for p in expect_props):
        # 【#355 P22 s7】Q2（道具列表）会整题空答（raw_q4=null → seen=[]），
        # 而 Q5 明确报出 item="肩带"。列表取不到时用 Q5 的 item 兜底，
        # 否则一张"背带压在肩上"完全正确的图被判"道具没入画"（连续两版复现）。
        _q5i = str((q5 or {}).get("item") or "").strip() if isinstance(q5, dict) else ""
        if not seen_props and _q5i and _q5i.lower() not in (
                "无", "none", "没有", "无道具", "null", "-", "n/a"):
            seen_props = [_q5i]
    if expect_props and not any(_prop_hit(p, seen_props) for p in expect_props):
        _q3 = q3 or {}
        _car = str(_q3.get("carrier") or "")
        if _q3.get("has_text") and re.search(r"纸张|单据|纸|表格|文档|文件|单页", _car) \
                and any(_PAPER_RE.search(p) for p in expect_props):
            seen_props = list(seen_props) + [_car or "纸张"]
    if expect_props:
        missing = [p for p in expect_props if not _prop_hit(p, seen_props)]
        # 【#388-AC】陈设类大件（染缸/水槽/管道…）不在本镜被直接操作时，缺了也不判 fail：
        # 它是场景板里的置景，中近景本来就只露一角或整块在画外。
        _dress = [p for p in missing if _is_set_dressing(p)
                  and not _set_dressing_in_action(shot, p)]
        if _dress:
            missing = [p for p in missing if p not in _dress]
            issues.append(f"陈设未单独辨出：{('、'.join(_dress))}（场景置景，不判 fail）")
        ok = not missing
        # 【#320】全景/远景里的道具是"背景陈设"（灯市两侧挂的纱灯、远处灯架上的青铜灯），
        # 2b 视觉模型在 560 分辨率下基本认不出小物件，P17 s1 实测就判「缺 青铜灯、纱灯」
        # 而画面里灯架和灯笼都在——一判 fail 就白烧一次 GPU 重掷。全景/远景改软判：
        # 记进 issues 供人看，但不据此判 fail（中景以内照旧硬判，那里道具占比够大）。
        _wide = _size_idx(shot_size) >= 4
        if not ok and _wide:
            items.append({"k": "props", "ok": True,
                          "why": f"缺 {('、'.join(missing))}（全景/远景背景陈设，软判不扣）"})
            issues.append(f"道具未辨出：{('、'.join(missing))}（全景/远景背景小物，不判 fail）")
        else:
            items.append({"k": "props", "ok": ok,
                          "why": "道具齐" if ok else f"缺 {('、'.join(missing))}"})
            if not ok:
                issues.append(f"道具没入画：{('、'.join(missing))}")
    else:
        items.append({"k": "props", "ok": True, "why": "本镜无指定道具"})

    # ④ 伪字 / 载体错误
    # 判定口径（2026-12-09 现场校准，两条都必须保留）：
    # a) 本镜有纸类道具时，纸面上的字是模型按提示词里的中文原文写的（#196 起不再程序贴），
    #    VL 在 560 分辨率下看不清小字、几乎必然报"不规范"——直接采信会全片误杀。
    #    s1 实测就是这种情况：纸上真字被判乱码，而它其实还错在另一个地方（见 b）。
    # b) 真正致命的是"载体错了"：要的是纸质名单，模型给了发光屏幕/平板（s1 现场图就是
    #    一块带乱码的发光玻璃）。这种必须判 fail —— 它同时解释了伪字的来源。
    has_text = bool((q3 or {}).get("has_text"))
    text_ok = bool((q3 or {}).get("text_ok"))
    carrier = str((q3 or {}).get("carrier") or "").strip()
    expect_props_all = _prop_names(shot)
    want_paper = any(_PAPER_RE.search(p) for p in expect_props_all)
    screen_like = bool(re.search(r"屏幕|手机|平板|显示器|电子|玻璃", carrier))
    if want_paper and screen_like:
        paper_names = [p for p in expect_props_all if _PAPER_RE.search(p)]
        items.append({"k": "text", "ok": False,
                      "why": f"载体错：该是纸质道具，画面是「{carrier}」"})
        issues.append(f"道具载体错了：本镜要纸质的{'、'.join(paper_names) or '道具'}，"
                      f"画面里却是「{carrier}」（带着模型自造的伪字）")
    elif has_text and not text_ok and not want_paper:
        if not want_paper:
            # 【#202 口径·用户确认"接受环境贴纸"】本镜没有任何**带字道具**，画面里的字只能
            # 来自模型自发的环境装饰（车厢告示、站牌、海报、广告位）。这类字不该判 fail：
            # 它不是资产库里要求"必须有真实内容"的纸类道具，压掉它反而会伤到构图与材质。
            # 【#248】口径扩到"有道具但不是纸"的镜：s21 只有警棍，车顶告示被 VL 读成伪字，
            # 于是 2 人 + 警棍全对的帧仍被扣 18 分。只有"本镜要纸类道具却没给对载体"才判死。
            items.append({"k": "text", "ok": True,
                          "why": f"环境装饰文字（{carrier or '非指定载体'}），本镜无文字道具，按口径接受"})
        else:
            items.append({"k": "text", "ok": False, "why": "有字但不规范（乱码/伪字/非中文）"})
            issues.append("画面里有带字物体，但字不规范（乱码或伪字）")
    elif want_paper and has_text:
        # 【#204】文案跟上实现：纸面文字自 #196 起就由模型按提示词里的中文原文直出，
        # 程序贴字那套已经删掉。这里再说"由程序贴合"会让排查的人以为还有贴图层。
        items.append({"k": "text", "ok": True,
                      "why": "纸面文字由模型按原文直出（缩略分辨率下 VL 读不清属正常）"})
    elif has_text:
        items.append({"k": "text", "ok": True, "why": f"有字：{carrier or '规范中文'}"})
    else:
        items.append({"k": "text", "ok": True, "why": "画面无明显带字物体"})

    # ⑤ 多余元素（模型只报"突兀"的，命中期望清单的不算）
    extras = _norm_props((q4 or {}).get("extra"))
    extras = [e for e in extras if not any(_prop_hit(p, [e]) for p in expect_props)]
    # 【#330 P18 s7/s8 现场】火把/油灯/蜡烛这类**照明载体**在墓室、车厢、客栈里本来就有，
    # 场景卡写着 dim flickering torchlight，镜头卡正文却不需要逐镜点名。它们不该算"多余物"，
    # 否则每一镜都要因为"画面里有盏灯"被判死。
    _LIGHT_CARRIER = re.compile(r"火把|油灯|灯笼|蜡烛|烛台|灯台|火盆|壁灯|提灯|马灯|灯")
    extras = [e for e in extras if not _LIGHT_CARRIER.search(str(e or ""))]
    # 【P45 s1 现场·2026-12-29】发光/光斑类一律不算多余物。
    # 归墟海畔的镜，场景卡写着 `distant spectral lights drifting over the water`，
    # 镜头卡正文是英文，VL 却把远处的幽绿光点报成「远处绿色光点」这个中文多余物——
    # 中英不互通于是 2-gram 兜不住。光点/光斑/幽光属于**氛围层**，和火把同一性质：
    # 它们几乎不可能是"拍错的东西"，判死只会让每一镜都白烧一次重出。
    _GLOW_WORD = re.compile(r"光点|光斑|光晕|灯火|磷光|幽光|鬼火|微光|亮光|流光|光")
    extras = [e for e in extras if not _GLOW_WORD.search(str(e or ""))]
    # 【#342】非人角色的「爪」不算多余物、也不算"人工机械件"。
    # P21 s20（怪物骨爪扣喉·特写）连续两轮被判"多出机械手 / 机械手是人工的"，
    # 而提示词里早就写了 `the claws are bare bone and living grey skin, organic growth,
    # no metal, no mechanical joints, no robotic arm`，真机出图也确实是有机灰皮骨爪。
    # VL 把"灰色细长爪"读成机械手是它的固有偏差，对非人镜只能整体放过，
    # 否则每一轮都在这条上误杀（宁可放过，不误杀）。
    _CLAW_WORD = re.compile(r"手|臂|爪|指|机械|金属|人工")
    _nonhuman_shot = bool(re.search(
        r"monster|creature|faceless|claw|bony|怪物|灰人|无脸|骨爪",
        str(getattr(shot, "char_looks_json", "") or "")
        + str(getattr(shot, "characters_json", "") or "")))
    if extras and _nonhuman_shot:
        extras = [e for e in extras if not _CLAW_WORD.search(str(e or ""))]
    # 【#274】镜头卡正文里点到的东西不算多余。P12 s1 的动作就是"牛奶瓶从货架滑落"，
    # 但 props 列表为空（牛奶是摆设不是核心道具），于是「倒牛奶瓶」被判成多余物。
    # 判据放宽：这个词在 subject_action/blocking/composition/state 里出现过就放过。
    _scene_text = "".join(str(getattr(shot, f, "") or "") for f in
                          ("subject_action", "blocking", "composition", "state", "sfx", "task"))
    if extras and _scene_text:
        _SKIP_CHARS = set("的了着过是有在和与及一个两只块根条张这那些他她它我你把被让给")
        def _named_in_card(word: str) -> bool:
            w = str(word or "").strip()
            if len(w) < 2:
                return False
            if w in _scene_text or any(w[i:i + 2] in _scene_text for i in range(len(w) - 1)):
                return True
            # 【#330 P18 s7/s8 现场】镜头卡写的是「铁锹挖出半截发黑白骨」，VL 报的多余物是
            # 「骨头」——两字词里只有一个「骨」对得上，2-gram 匹配落空，剧情必需物被判多余。
            # 同义物共享实字（白骨/骨头、油灯/灯笼）即放过：判据方向必须是"宁可放过不误杀"。
            return any(c in _scene_text for c in w if c not in _SKIP_CHARS)
        extras = [e for e in extras if not _named_in_card(e)]
    if extras:
        items.append({"k": "extra", "ok": False, "why": "多出：" + "、".join(extras[:3])})
        issues.append("画面里多出镜头卡没写的东西：" + "、".join(extras[:3]))
    else:
        items.append({"k": "extra", "ok": True, "why": "没有明显多余物"})

    # ⑥ 动作（#248 起从"仅供参考"改成真判据）
    # 旧写法无论如何都 ok=True，于是"镜头卡是车窗外雨痕、画面是一团带手臂的怪东西"
    # 能拿 100 分（P11 s3 实测）。现在拿 VL 的复述句跟镜头卡动作做 2-gram 实体比对：
    # **一个二元片段都不重合**才算"画面讲的是另一件事"，措辞不同不影响（阈值故意极松，
    # 只拦"完全无关"，不拦同义改写）。
    seen_action = str((q4 or {}).get("action") or "").strip()
    want = (shot.subject_action or "").strip()
    # 【#248】空镜的 VL 复述只有"无主要人物"这一句（问的是"画面里的人在做什么"，
    # 本来就没人在做）。s3（雨痕车窗）重出正确后仍被判 content fail 54→82 就是这么来的：
    # 图对了，取证问错了对象。空镜只要 VL 报"无人"就不再用动作判据，
    # 改看它有没有跟动作/场景对得上的名词（雨/玻璃/车厢…），对不上也只记提示。
    _empty_desc = bool(re.search(r"无主要人物|没有人物|无人|无人物|看不到人|only the (scene|environment)",
                                 seen_action))
    # 【P45 s1 现场·2026-12-29】纯声音动作不是"一帧能拍的事"。
    # 镜头卡写的是「水鬼发出尖锐的、如同水流摩擦的嘶鸣」——这是一条**声音**指令，
    # 画面上合理的做法就是走向镜头张着嘴，于是内容判据必然判"拍的不是卡写的事"。
    # 口径与 #203（音效不驱动画面）一致：把声音片段从卡里剔掉，剩下的视觉核太短
    # 就记 unknown（不计满分、进待复核），不判死。
    _SOUND_ONLY = re.compile(r"尖啸|嘶鸣|嘶吼|嚎叫|惨叫|长鸣|低吟|呜咽|作响|响起|轰响|"
                             r"发出.{0,8}(声|响|鸣|吼|啸)|(声|响)(响|起)|"
                             # 【P45 实测】拆解产出的动作句是**英文**，中文词表一条都命中不了
                             # （ep1 s1 的卡就是 "Shui Gui emits a sharp hiss like water friction"）。
                             r"hiss|shriek|screech|scream|roar|howl|wail|groan|moan|mutter|"
                             r"whisper|murmur|rumble|clang|thud|splash|echo|creak|"
                             r"\bsounds? of\b|\bthe sound\b|\bnoise\b", re.I)
    _want_visual = ""
    if want:
        # 【P45 s1 二次未过】先按「发出……声/响/鸣」整段剔，再分段过滤。
        # 原实现只按标点切段，"发出尖锐的、如同水流摩擦的嘶鸣声"被切在逗号上，
        # 前半段「水鬼发出尖锐的」不含声音字、被当成视觉内容留下，长度又够，门限形同失效。
        # 注意结尾必须是 声/响/鸣/吼/啸 —— 不能连"发出光/发出幽蓝微光"一起剔掉（那是画面）。
        _core = re.sub(r"发出[^；;。]{0,24}?(声|响|鸣|吼|啸)", "", want)
        _core = re.sub(r"\b(emits?|lets? out|gives?)\b[^；;。.]{0,40}?\b(hiss|shriek|screech|scream|"
                       r"roar|howl|wail|groan|moan|rumble|clang|thud|creak)\w*", "", _core, flags=re.I)
        _segs = [s for s in re.split(r"[，,；;。、]", _core) if s.strip()]
        _vis = [s for s in _segs if not _SOUND_ONLY.search(s)
                and not re.fullmatch(r".{0,3}[声响]", s.strip())]
        _want_visual = "，".join(_vis).strip()
    # 视觉核长度：中文按字（阈值 10），英文按词（阈值 6）。s1 剔掉声音后只剩
    # 「古老灯塔矗立」6 字，卡在原来的 6 字门限上没过，重判依旧 content fail。
    # 声音节拍镜的视觉核通常只剩一句"某物在哪儿"，这个长度上的东西单帧根本无从取证。
    _vis_core = re.sub(r"[\s，,；;。、!?！？]", "", _want_visual)
    _vis_len = len(_vis_core) if re.search(r"[\u4e00-\u9fff]", _vis_core) else \
        len(_want_visual.split())
    _vis_thr = 10 if re.search(r"[\u4e00-\u9fff]", _vis_core) else 6
    _sound_only = bool(want) and bool(_SOUND_ONLY.search(want)) and _vis_len < _vis_thr
    if is_empty_shot and (_empty_desc or len(seen_action) < 8):
        items.append({"k": "content", "ok": True,
                      "why": "空镜：VL 未描述画面内容（问的是人物动作），内容判据不适用"})
    elif _empty_desc and size_is_closeup:
        # 【#347】特写只拍一个局部，问"人在做什么"必然得到"无主要人物"——
        # 用它判内容等于拿错尺子。P21 s15 的新版（手按在玻璃上、玻璃有裂纹、五指正常、
        # 手连着袖口）就是这么被判"画面内容与镜头卡无关"的：图对了，取证问错了对象。
        # 不判死，但也不许记满分（动作到底有没有做到，2B 答不出来）。
        items.append({"k": "content", "ok": True, "st": "unknown",
                      "why": f"特写只拍局部，VL 读作「{seen_action[:12]}」，"
                             "动作有没有做到需人工看这一帧"})
        _unverified.append("content")
    elif want and seen_action:
        # 【#326】两边先归一再比：人称（陈九斤 / 成年男人）→「人」，近义动词
        # （拽住 / 拉住 / 抓住）→ 同一动作词。原来的实现是**裸文本** 2-gram 比对，
        # 措辞一换就零命中，于是"画面讲的是另一件事"（P18 S1 连判 4 轮 fail）。
        _w = _norm_action(want, names)
        _s = _norm_action(seen_action, names)
        _grams = {_w[i:i + 2] for i in range(max(0, len(_w) - 1))}
        _hit = {g for g in _grams if g in _s}
        # 近义改写：归一后仍零重合，但两边落在同一个动作组里（拉/拽 → 抓），也算对。
        _same_verb = sorted(_verbs_in(want) & _verbs_in(seen_action))
        # 年龄表：表里有未成年、画面描述却全用成年称谓 → 是取证模型的年龄误读，
        # 不是"拍错了事"。与内容判据分开记，不污染 fail。
        _age_note = _age_conflict(seen_action, expect_cast)
        # 阈值仍按**原句**长度判（归一后长度会缩水，拿它量会把"有细节的描述"量成笼统）
        _s_raw = _PUNCT_RE.sub("", seen_action)
        _generic = len(_s_raw) < 14 and bool(re.search(r"站立|站着|站在|静止|不动|看向|看着", _s_raw))
        # 【#347】"静止词"只有在本镜本来就是静止动作时才准豁免。
        # 旧实现无条件把"短 + 含静止词"当笼统描述放行，于是 P21 s15（卡写"食指按玻璃划出
        # 裂痕"，画出来是一只巨拳冲镜头）被记录成「画面：坐在地上的人看向远处（取证描述
        # 过于笼统，内容判据放行）」—— 动作完全不符也拿 100 分。
        if _generic and not re.search(r"坐|躺|站|静止|不动|看向|看着|注视|等待", want):
            _generic = False
        if not _hit and _same_verb:
            items.append({"k": "action", "ok": True,
                          "why": f"近义改写成同一动作（{'、'.join(_same_verb)}）：{seen_action[:24]}"})
        elif not _hit and _sound_only:
            items.append({"k": "content", "ok": True, "st": "unknown",
                          "why": f"卡写的是声音（{want[:16]}），单帧取证不到，声音归音频层"})
            _unverified.append("content")
        elif not _hit and _prop_use_hit(want, seen_action, expect_props):
            # 【P44】卡写"双手握住扫帚柄，刷毛接触地面"，VL 复述成"蹲着扫地" ——
            # 握（抓组）与扫（不在动词表）不同组，2-gram 也零命中（扫地/扫帚 不共享二连），
            # 于是首帧被判"拍的不是镜头卡写的事"。改判：点了道具 + 画面在用它 = 对。
            items.append({"k": "content", "ok": True,
                          "why": f"画面在正确地使用道具（{_prop_use_hit(want, seen_action, expect_props)}）："
                                 f"{seen_action[:24]}"})
        elif not _hit and _age_note:
            items.append({"k": "content", "ok": True,
                          "why": f"{_age_note}；按取证偏差处理，不判内容无关"})
        elif not _hit and re.search(r"撞|砸|爆|炸|崩|刺穿|穿透|掀翻|击碎|打碎|踹|轰", want):
            # 【#347】瞬时冲击类动作（撞碎玻璃门、砸开石板、一拳打爆）根本不是"一帧"能装的事：
            # 首帧合理的画法就是冲击前的那一瞬（对峙、起势、玻璃还没碎），
            # 真语义要交给 i2v。P21 s17 卡写"身体撞向玻璃门并使其破碎"，
            # 首帧出成两人对峙被 content 判死 —— 这属于拿错尺子，不是拍错。
            items.append({"k": "content", "ok": True, "st": "unknown",
                          "why": f"卡写的是瞬时冲击（{want[:14]}），首帧只能拍到冲击前一瞬，"
                                 "该语义靠 i2v 补，不在单帧上判死"})
            _unverified.append("content")
        elif not _hit and len(want) >= 6 and not _generic:
            # 【#347】去掉"描述必须 ≥12 字"的门槛：短描述不等于对。
            # s15 的画面描述"一只拳头朝镜头砸来"只有 10 字，恰恰是最明确的错——
            # 越短的描述越可能是"只看到一样东西"，而不是"看到了正确的动作"。
            items.append({"k": "content", "ok": False,
                          "why": f"画面内容与镜头卡无关：卡写「{want[:20]}」，画面是「{seen_action[:20]}」"})
            issues.append("画面内容与动作不符：这一帧拍的不是镜头卡写的事（措辞差异除外）")
        else:
            _why = f"画面：{seen_action[:24]}"
            if _age_note:
                _why += f"（{_age_note}）"
            items.append({"k": "action", "ok": True,
                          "why": _why if _hit else
                                 f"{_why}（取证描述过于笼统，内容判据放行）"})
    elif want and not seen_action and not is_empty_shot:
        # 【#347】该有动作证却没取到：不能记 pass。
        # 这一镜有角色、镜头卡也写了动作，VL 却一个字都没答 —— 等于这一项根本没查。
        # 记 unknown（不计满分、进待复核清单），但不直接判死：2b 偶尔空答，
        # 一空答就 fail 会白烧一次 8 分钟重出。
        items.append({"k": "action", "ok": True, "st": "unknown",
                      "why": f"动作未取证（VL 没答），无法确认拍的是不是「{want[:16]}」，需人工复核"})
        _unverified.append("action")
    else:
        items.append({"k": "action", "ok": True, "why": seen_action or "未取证"})

    # ⑦ 道具与人的尺寸比例（#229 新增）
    # 判据两条：① 一只手/两只手能不能自然拿住；② 它有没有"遮住半个上身及以上"。
    # 只在本镜有道具、且画面里有人物时判——空镜/纯道具特写（证件翻拍）没有人的参照物。
    q5 = q5 if isinstance(q5, dict) else {}
    _prop5 = str(q5.get("item") or "").strip()
    # 只差"画面里有没有人"这一条不再当跳过理由：q1 偶尔只回人数以外的东西
# （seen_people=None），老写法于是把整项判成"无可判比例"，纸像海报也能 100 分过。
    # 现在只要本镜有道具 + q5 取到了证，就照 q5 判；真取证失败（q5 为空）才跳过。
    _tmp_props = [p for p in expect_props if p and p not in ("无", "None")]
    # 【#247】道具根本没入画时不能再判比例：③ 已经因为"缺道具"扣过 18 分，
    # 这里再拿一个不存在的道具判"像海报"是二次扣分（P11 s20–22 实测 46 分就是这么来的）。
    _prop_missing = bool(expect_props) and any(
        not _prop_hit(p, seen_props) for p in expect_props)
    # VL 没报道具时会填空话（"无"/"none"），不能拿它当道具名去比尺寸
    _prop5_real = bool(_prop5) and _prop5.strip().lower() not in (
        "无", "none", "没有", "无道具", "null", "-", "n/a")
    # 【#247】先给默认值：跳过比例判据的分支也要写 evidence，不能留未绑定变量
    # 【#347】q5 的取证结果**无条件**先读出来：以前只在"镜头卡有道具"分支里读，
    # 于是"卡上没道具、画面里却有个巨大拳头"的镜连 hand_ok/covers 都拿不到。
    hand_ok, covers, covered = None, "", False
    if isinstance(q5, dict):
        _h5 = q5.get("hand_ok")
        hand_ok = str(_h5).strip().lower() in ("true", "1", "yes", "是")
        covers = str(q5.get("covers") or "").strip()
        covered = bool(re.search(r"整个上身|全身|一半|多半", covers))
    if _tmp_props and seen_people != 0 and not _prop_missing and _prop5_real:
        # 【#242】量化判据：VL 报"道具高度占人物身高几分之几"，跟资产设定的物理尺寸档位比。
        # 这是把"看着像海报"从主观感受变成数值：一辆 A5 通报上限 0.30，占 0.5 就一定错。
        _ratio = -1.0
        try:
            _ratio = float(q5.get("height_ratio"))
        except Exception:
            _ratio = -1.0
        _limit = float(expect_prop_ratio or 0)
        # 【#342】载具（电动车/摩托/自行车）不走"一只手拿得住"这条判据：
        # P21 s2 人站车边、车到腰、比例完全正确，VL 仍答 hand_ok=no、
        # 判"一只手拿不住 → 像大尺寸海报"，把一张对的图判死。
        # 载具的长度本来就可以超过人体身高，上限放到 1.30，hand_ok/covered 都不参与。
        _veh = False
        try:
            from .character_bible import prop_size_class as _psc
            _veh = _psc(_prop5 or (_tmp_props[0] if _tmp_props else ""))[0] == "vehicle"
        except Exception:
            _veh = False
        if _veh:
            _limit = max(_limit, 1.30)
            covered = False
        # 【#355 P22 s7】穿戴类（back带/腰带/围巾/绳…）不走"一只手拿得住"：
        # 它本来就不是拿在手里的东西，VL 必然答 hand_ok=no。
        # 斜挎时也会横跨躯干，"遮住一半/多半"同样不该算错——只认"整个上身/全身"。
        _wear = False
        try:
            from .character_bible import is_wearable as _is_wearable
            _wear = _is_wearable(_prop5 or (_tmp_props[0] if _tmp_props else ""))
        except Exception:
            _wear = False
        if _wear:
            _limit = max(_limit, 0.95)
            covered = bool(re.search(r"整个上身|全身", covers))
        # 容差：特写镜里道具本来就占画面大（镜头怼着票面拍），不能按全景的比例尺判。
        # 所以取 max(1.5×上限, 0.45) 当阈值——0.45 以下一律不判错，避免误杀真实特写。
        # 【#247】特写/近景一律不算"占身高"：画面里没有完整人体，VL 只能拿局部估比例，
        # s12（车票特写）报"占身高 50%"就是拿半张脸当身高算出来的。
        over_size = bool(_limit and _ratio > 0 and _ratio > max(_limit * 1.5, 0.45)
                         and not size_is_closeup)
        if not q5:
            items.append({"k": "prop_scale", "ok": True, "st": "unknown",
                          "why": "比例未取证（VL 没答），跳过"})
            _unverified.append("prop_scale")
        # 【#355 P22 s1 现场】全景里 VL 会把"插在货架上的卡带"报成 hand_ok=false，
        # 而量化占高只有 5%（远在上限内）。占高已经证明它拿得住，hand_ok 就不该单独定死。
        _ratio_ok = bool(_limit and 0 < _ratio <= _limit)
        if ((not hand_ok and not _veh and not _wear and not _ratio_ok)
                or covered or over_size):
            _bits = []
            if not hand_ok and not _veh and not _wear and not _ratio_ok:
                _bits.append("一只手拿不住")
            if covered:
                _bits.append(f"遮住{covers}")
            if over_size:
                _bits.append(f"占身高 {_ratio:.0%}（上限 {_limit:.0%}）")
            why = f"道具尺寸不合理（{_prop5 or _tmp_props[0]}：" + "，".join(_bits) + "）"
            items.append({"k": "prop_scale", "ok": False, "why": why})
            # 【#342】措辞按档位走：只有真的"大板/海报"档才说海报，伞/纸/小件说
            # "比实物锚偏大"——以前所有档位共用一句"看着像大尺寸海报"，
            # 一把雨伞被判"像海报"，看报告的人只会以为判据坏了。
            _what = "看着像大尺寸海报" if _limit >= 0.5 else "比实物比例锚偏大"
            issues.append(f"道具比例失真：{_prop5 or _tmp_props[0]} {_what}"
                          f"（{'，'.join(_bits)}），"
                          "按实物尺寸重出这一帧再进入出片")
        else:
            _r = f"，占身高 {_ratio:.0%}" if _ratio > 0 else ""
            items.append({"k": "prop_scale", "ok": True,
                          "why": f"{_prop5 or _tmp_props[0]} 尺寸可手持（遮住：{covers or '很少'}{_r}）"})
    else:
        _why = "本镜没有可判的「道具与人的比例」（空镜或无指定道具）"
        # 【#347】镜头卡没写道具、画面里却有个"大到把人盖住"的东西 —— 这依然是比例失真。
        # P21 s15：本镜道具为空，VL 却报了 item=拳头 / covers=整个上身及以上 / height_ratio=1.0，
        # 三个信号全指向"一只巨拳占满画面"，而 prop_scale 因为"镜头卡无道具"整段跳过，
        # 于是这张图拿了 100 分。判据不能只看镜头卡的清单，要看画面里实际出现的大物件。
        _cov_raw = str(q5.get("covers") or "")
        _r5 = -1.0
        try:
            _r5 = float(q5.get("height_ratio"))
        except Exception:
            _r5 = -1.0
        _veh5 = False
        try:
            from .character_bible import prop_size_class as _psc5
            _veh5 = _psc5(_prop5)[0] == "vehicle"
        except Exception:
            _veh5 = False
        _too_big = bool(_prop5_real and seen_people != 0 and not _veh5
                        and (re.search(r"整个上身|全身", _cov_raw) or _r5 >= 0.8))
        # 特写里"东西占满画面"是常态（手部/眼部大特写本来就该占满），尺幅不判；
        # 但"这个东西不像实物"照判 —— 特写把畸形放大了，恰恰最该拦。
        # 【#357 P22 s11 现场】空镜道具特写（画面里一个人都没有，只有收录机），
        # VL 对"这台机器一只手拿得住吗"必然答 no（机器本来就不是拿在手上的），
        # 于是 s11 连着两版都被判"外形畸形"。hand_ok 只在**画面里有人**时才有判别力。
        _bad_shape = bool(_prop5_real and not hand_ok and not _veh5 and size_is_closeup
                          and seen_people != 0)
        if _too_big and size_is_closeup:
            _too_big = False
        if _too_big:
            items.append({"k": "prop_scale", "ok": False,
                          "why": f"画面里的{_prop5}大到失常：遮住{_cov_raw or '整个人'}"
                                 f"（占身高 {_r5:.0%}），本镜卡上并没有这件道具"})
            issues.append(f"比例失真：{_prop5} 占满画面且镜头卡里没有它"
                          f"（遮住{_cov_raw or '整个人'}），主体尺度失控，必须重出")
        elif _bad_shape:
            items.append({"k": "prop_scale", "ok": False,
                          "why": f"特写里的{_prop5}外形不对（VL 判手型异常），"
                                 "特写会把畸形放大，这一帧不能用"})
            issues.append(f"{_prop5} 外形畸形（局部特写放大了它），重出这一帧")
        elif expect_props and _prop_missing:
            _why = "道具未入画，比例不另判（缺道具已在③扣分）"
        elif expect_props and not _prop5_real:
            _why = "视觉模型没报出道具，比例不另判"
        elif not expect_props and _prop5_real:
            _why = f"画面里另有{_prop5}，尺度未超（遮住：{_cov_raw or '很少'}），不另判"
        # 【#347 真 bug】这句原来在 if 链**外面**，于是判了一次 fail 之后又追加一条
        # "ok=True 本镜没有可判的道具"，同一项在报告里出现两次、一假一真（s15 实测）。
        # 现在只在没判 fail 的分支里追加。
        if _too_big or _bad_shape:
            pass
        else:
            items.append({"k": "prop_scale", "ok": True, "why": _why})

    # ⑧ 人物与角色资产是否一致（#239 新增）
    # 用户第 N 次反馈"分镜里的人和资产图不像"之后补的：前七项没有一项看脸/衣着，
    # 于是"两个人都不像资产"的帧照样满分过。
    # 做法是**取证 + 程序比对**（与整个模块口径一致）：让 VL 只描述主角的发型/上衣/
    # 下装，程序再拿它跟角色槽位比对。不让 2b 直接下"像不像"的结论——实测双图问法
    # 它会去比"场景和姿势"，P11 s1 直接给 same=false（其实那张脸是对的）。
    q6 = q6 if isinstance(q6, dict) else {}
    _exp = expect_look if isinstance(expect_look, dict) else {}
    if q6 and _exp:
        _present = str(q6.get("present")).strip().lower() in ("true", "1", "yes", "是")
        _seen = {"hair": str(q6.get("hair") or ""), "top": str(q6.get("top") or ""),
                 "bottom": str(q6.get("bottom") or "")}
        if not _present:
            # 【#247】镜头卡自己写了"只拍局部"（"前景模糊处可见林晚的手部轮廓"）时，
            # VL 找不到人属正常（P11 s13 因此连判两轮"角色没入画"）。
            _local_shot = re.search(r"手部|手指|手臂|局部|轮廓|背影|脚",
                                    " ".join(str(getattr(shot, k, "") or "") for k in
                                             ("subject_action", "blocking")))
            if _local_shot and len(_char_names(shot)) <= 1:
                items.append({"k": "identity", "ok": True,
                              "why": "本镜只拍角色局部（手/轮廓），未识别到人脸属正常"})
            elif size_is_closeup and len(_char_names(shot)) <= 1:
                # 【#306】与 ① 人数同口径：特写/近景本来就可能只拍到半张脸或一只手，
                # 角色槽位问的是「发型/上衣/下装」，这些字段在局部镜里必然问不出来。
                # P15 S2（手部近景）因此被判「角色没入画」，重跑多少次都不会变。
                items.append({"k": "identity", "ok": True,
                              "why": f"本镜是{shot_size}局部构图，没露脸不判外形一致"})
            else:
                items.append({"k": "identity", "ok": False, "why": "角色没入画（画面里找不到人）"})
                issues.append("角色没入画：这一镜要的人没有出现在画面里")
        else:
            seen_all = " ".join(x for x in _seen.values() if x)
            _chars = _exp.get("chars") or [(_exp if _exp.get("hair_color") else {})]
            _chars = [c for c in _chars if c]
            best_bad = None      # 记下"最少不符"的那个角色，全体不符时报它
            matched = None
            for _ch in _chars:
                bad = []
                soft = []       # 只算"提示级"的不符：记进理由，但不扣分
                for key, label, sk in (("hair_color", "发型发色", "hair"),
                                       ("top_color", "上衣", "top"),
                                       ("bottom_color", "下装", "bottom")):
                    want = set(_ch.get(key) or ())
                    if not want:
                        continue
                    # 【#338b】近景/特写装配时会把下半身词摘掉（`_head_shot_clothes`，防
                    # "一颗巨头 + 一个站地上的小人"），提示词里根本没写下装；质检再拿下装
                    # 资产去比就是自相矛盾 —— P18 ep5 s13（近景）连判"下装要黑，画面是
                    # 灰色长裤"，图里那条裤子从没被要求过。与 #307 同口径：没让画的不判。
                    if key == "bottom_color" and size_is_closeup:
                        continue
                    seen_set = _colors_in(_seen[sk])
                    # 【#247】颜色只判"说了、且明确不是期望色"。VL 常只写"黑色长袖"
                    # 不写发色，此时 seen_set 为空 —— 不能当"不符"。
                    if not seen_set or (want & seen_set):
                        continue
                    # 【#247】深发色不硬判：棕/灰发在暗部（地铁车厢、夜戏）VL 一律报"黑色"，
                    # s7/s8/s18 连续三轮都卡在"要灰/棕、画面是黑"。期望里没有纯黑时，
                    # 黑色描述只当参考，不当不认识这个人。
                    # 【#338】同一条口径要管到衣服：P18 ep5 s1 是暖光洞窟，深灰汉服
                    # 被 VL 报成"黑色衬衫"，连判两轮 fail（图里两件都是灰的、小满还是
                    # 蓝裤，与资产一致）。深色（灰/蓝/褐/棕）在暗部一律往黑读，
                    # 与发色同性质；期望是白/红这类亮色时不豁免，真换了衣服照样判死。
                    if seen_set == {"黑"} and not (want & {"黑"}):
                        if key == "hair_color" or (want & {"灰", "蓝", "褐", "棕", "深"}):
                            soft.append(f"{label}偏深（要{'/'.join(sorted(want))}，画面读作黑）")
                            continue
                    # 【#342】同色系不算换衣：P21 s20 怪物风衣期望"米"，VL 读作"卡其"，
                    # 连判两轮"这一帧会让观众认不出是同一个人"。米/卡其/浅棕/驼/沙在
                    # 卡其色系里是同一个读法，判死它没有意义。
                    _NEAR = ({"米", "卡其", "浅棕", "驼", "杏", "沙", "浅黄", "奶"},
                             {"灰", "银", "白"}, {"棕", "褐", "咖啡", "赭"})
                    _w_all = "".join(sorted(want))
                    _s_all = _seen[sk] or ""
                    if any(any(x in _w_all for x in g) and any(x in _s_all for x in g)
                           for g in _NEAR):
                        soft.append(f"{label}同色系（要{'/'.join(sorted(want))}，画面读作{_s_all}）")
                        continue
                    bad.append(f"{label}要{'/'.join(sorted(want))}，画面是{_seen[sk] or '?'}")
                garments = [g for g in (_ch.get("garments") or []) if g]
                _gcn = [g for g in (_ch.get("garment_cn") or []) if g]
                if garments and seen_all and not bad:
                    # 【#247】形制按"同义组"判：毛衣/针织/长袖/卫衣 都算同一件上衣，
                    # 只有明显换了类别（西装 vs 毛衣）才判不符。
                    syn = set()
                    for g in garments:
                        syn.update(_GARMENT_SYN.get(g, ()))
                    _low = seen_all.lower()
                    _hit = any(s in _low for s in syn) or any(s in seen_all for s in _gcn)
                    if not _hit and not any(w in seen_all for w in _GENERIC_TOPS):
                        # 【#247】形制只算提示级：VL 把"深蓝制服外套"读成"蓝色衬衫"是常态
                        # （P11 s20 实测），而颜色对得上就说明衣服没换。形制单独不符不判死。
                        soft.append(f"服装形制读作{seen_all[:12]}，与要的{'/'.join(_gcn[:2] or garments[:2])}接近")
                if not bad:
                    matched = _ch
                    break
                if best_bad is None or len(bad) < len(best_bad[1]):
                    best_bad = (_ch, bad)
            if matched is not None:
                _nm = matched.get("name") or "主角"
                items.append({"k": "identity", "ok": True,
                              "why": f"外观与资产一致（{_nm}：{_seen['hair'] or '?'} / {_seen['top'] or '?'}）"})
            else:
                _nm, bad = (best_bad or ({}, ["外观对不上"]))
                if seen_people > expect_people >= 1:
                    # 【#347】画面里的人比镜头卡登记的多：q6 只报一套外观，
                    # 很可能报的是"多出来的那个人"。P21 s17 卡上只有怪物（灰发米色风衣），
                    # 取证报的却是林默（棕发米色风衣），于是判"与资产不像"——
                    # 图里怪物没错，错的是拿谁去比。这种情况不下结论。
                    items.append({"k": "identity", "ok": True, "st": "unknown",
                                  "why": f"画面 {seen_people} 人、卡上 {expect_people} 人，"
                                         f"取证外观（{_seen.get('hair') or '?'} / "
                                         f"{_seen.get('top') or '?'}）可能取自另一个角色，"
                                         "同人比对不成立，需人工看主体长相"})
                    _unverified.append("identity")
                else:
                    items.append({"k": "identity", "ok": False,
                                  "why": "与资产不像：" + "；".join(bad[:2])})
                    issues.append(f"人物与角色资产不一致（{'；'.join(bad[:2])}），"
                                  "这一帧会让观众认不出是同一个人")
    else:
        # 【#347】分两种"没比对"：空镜本来就无人可对（真跳过）；
        # 本镜有角色却没比对（VL 没答 / 资产表空），那是漏查——必须记 unknown。
        if expect_people > 0:
            items.append({"k": "identity", "ok": True, "st": "unknown",
                          "why": "本镜有角色，但同人比对没做成（VL 没答或资产表空），"
                                 "长得像不像没查，需人工看"})
            _unverified.append("identity")
        else:
            items.append({"k": "identity", "ok": True,
                          "why": "空镜无角色，不做同人比对"})

    # ⑨ 人体比例（#258 新增）：头身比失真
    # 只看"头 / 整个人"这一个比值，且**要求下巴到脚底都在画面里**才判——特写/近景
    # 本来就把腿切在画外，那种帧 body_h 会是 -1，直接跳过，不会误杀真特写。
    # 阈值定在 1:3.6（头占身高 28%）以上算畸形：正常成人 1:7~1:8，赛璐璐夸张也只到
    # 1:5.5 左右；p11 s20 那张大头贴实测头几乎占身高四成，属于一眼能看出错的量级。
    q7 = q7 if isinstance(q7, dict) else {}
    try:
        _hh = float(q7.get("head_h"))
        _bh = float(q7.get("body_h"))
    except Exception:
        _hh = _bh = -1.0
    # 【#417】姿态检测实测的人物占画高（像素级），用来给 VL 自报的 body_h 做可信性校验
    _occ_m = float(_body.get("occ") or -1.0) if isinstance(_body, dict) else -1.0
    # 【#274】近景/特写一律不判头身比。2B 视觉模型不会老实填 -1，它会给一个瞎估的
    # body_h（P12 s1 实测 head 0.5 / body 0.7 → 判 2.4 头身），把本来正确的裁切帧判死、
    # 触发换种子重跑白烧显卡。景别本身是特写就不可能拍到全身，这项判据在这里没有意义。
    if size_is_closeup:
        items.append({"k": "anatomy", "ok": True,
                      "why": f"{shot_size}构图会切掉身体，头身比不判"})
    elif any(k in shot_size for k in ("全景", "远景")):
        # 【#347】全景/远景里"人太小"本身就是错，不能反过来当成"所以不用判比例"的理由。
        # P21 s14（全景·林默坐地）：人占画高约 38%，判据写的是"人物没占满画高，头身比不判"
        # —— 把需要判的信号（人小）变成了免除判定的理由，于是这张图 100 分过。
        # s17 怪物：头顶高过 1.8m 货架、躯干四肢却按 1.7m 人画，纵向拉成"拉长条的瘦人"。
        _floor = 0.18 if "远景" in shot_size else 0.50
        _name_cn = "远景" if "远景" in shot_size else "全景"
        # 可信性校验：先用 head/body 比把"瞎估的数"筛掉（#305 的教训：2B 会编 body_h）
        _hr_chk = (_hh / max(0.02, _hh + _bh)) if (_hh > 0 and _bh > 0) else -1.0
        _trust = 0.055 <= _hr_chk <= 0.30
        # 【#417 Q2 现场】P43 ep1 s2（全景·贩子站在村口广场）：人物实测只有画高 39%，
        # 2B 目测报了 head=0.19 / body=0.50，于是判"2.6 头身、头大得离谱"——
        # 打开图看，人就是正常的七头身，是把'头+肩胛'当成头、'半身'当成全身量出来的。
        # 口径：VL 自报的 body_h 与姿态检测**实测**占高差超过 15 个点，就认定是编数，不判比例。
        if _trust and _occ_m > 0 and abs(_bh - _occ_m) > 0.15:
            _trust = False
            _bh_note = (f"VL 报身高占画高 {_bh:.0%}，姿态实测 {_occ_m:.0%}，"
                        f"差 {abs(_bh - _occ_m):.0%}，判为模型瞎估")
            items.append({"k": "anatomy", "ok": True, "st": "unknown",
                          "why": f"{_name_cn}头身比未取证：{_bh_note}，需人工看这一帧"})
            _unverified.append("anatomy")
            _trust = None
        if _trust is None:
            pass
        elif _bh <= 0 or _bh > 1.2 or _hh <= 0:
            items.append({"k": "anatomy", "ok": True, "st": "unknown",
                          "why": f"{_name_cn}该拍到全身，但头/身占画高没取到证"
                                 f"（head={_hh}, body={_bh}），人是否太小无法核对，需人工看这一帧"})
            _unverified.append("size")
        elif _trust and _bh < _floor:
            items.append({"k": "anatomy", "ok": False,
                          "why": f"人比景别该有的小：{_name_cn}里人物只占画高 {_bh:.0%}"
                                 f"（应 ≥{_floor:.0%}），人与场景比例不协调"})
            issues.append(f"人和场景比例不协调：{_name_cn}里人物只占画高 {_bh:.0%}"
                          f"（该 ≥{_floor:.0%}），空间被放大、人像贴进去的")
        elif _trust:
            _hr = _hr_chk
            _heads = 1.0 / _hr if _hr > 0 else 0.0
            if _hr > 0.28:
                items.append({"k": "anatomy", "ok": False,
                              "why": f"头身比失真：头约占身高 {_hr:.0%}，只有 {_heads:.1f} 头身"})
                issues.append(f"人体比例失真：头大得离谱（约 {_heads:.1f} 头身，正常 7 头身左右），"
                              "这种帧在出片之前就该退回")
            elif _hr < 0.055:
                items.append({"k": "anatomy", "ok": False,
                              "why": f"头身比失真：头只占身高 {_hr:.0%}，约 {_heads:.0f} 头身"})
                issues.append(f"人体比例失真：头小得不像人（约 {_heads:.0f} 头身）")
            else:
                items.append({"k": "anatomy", "ok": True,
                              "why": f"{_name_cn}人物占画高 {_bh:.0%}，头身比正常（约 {_heads:.1f} 头身）"})
        else:
            items.append({"k": "anatomy", "ok": True, "st": "unknown",
                          "why": f"{_name_cn}头/身 = {_hh}/{_bh}（{_hr_chk:.0%}）不像正常头身比，"
                                 "判定为模型瞎估，比例不判"})
            _unverified.append("anatomy")
    elif _occ_m > 0 and _bh > 0 and abs(_bh - _occ_m) > 0.15:
        # 【#417 Q2 现场】中景全身帧（P43 ep1 s2）：姿态实测人只占画高 46%，
        # 2B 报 body=0.80/head=0.30 → 判"2.6 头身、头大得离谱"，图上看是正常七头身。
        # 差 34 个点说明这是编数，比例不判，交人工看。
        items.append({"k": "anatomy", "ok": True, "st": "unknown",
                      "why": f"{shot_size}头身比未取证：VL 报身高占画高 {_bh:.0%}，"
                             f"姿态实测 {_occ_m:.0%}，差 {abs(_bh - _occ_m):.0%}，"
                             f"判为模型瞎估，需人工看这一帧"})
        _unverified.append("anatomy")
    elif _hh <= 0 or _bh <= 0 or _hh > 0.95 or _bh > 1.2 or _bh < 0.78:
        # 【#305】_bh 抬到 0.78：这一项要判"全身"，人物必须真的占满画高（≥78%）。
        # 0.45 的老阈值放过了两例瞎估——P12 s1（head 0.5 / body 0.7）和 P14 s5
        # 00028（中景，全景人物只占画高四成，2B 报 head 0.5 / body 0.7 → 判 2.4 头身），
        # 两次都是模型编数，结果触发换种子重跑白烧 8 分钟显卡。
        items.append({"k": "anatomy", "ok": True,
                      "why": "比例未取证（人物没占满画高，多半是半身/远景，头身比不判）"})
    else:
        _hr = _hh / max(0.02, _hh + _bh)
        _heads = 1.0 / _hr if _hr > 0 else 0.0
        if _hr > 0.28:
            items.append({"k": "anatomy", "ok": False,
                          "why": f"头身比失真：头约占身高 {_hr:.0%}，只有 {_heads:.1f} 头身"})
            issues.append(f"人体比例失真：头大得离谱（约 {_heads:.1f} 头身，正常 7 头身左右），"
                          "这种帧在出片之前就该退回")
        elif _hr < 0.055:
            items.append({"k": "anatomy", "ok": False,
                          "why": f"头身比失真：头只占身高 {_hr:.0%}，约 {_heads:.0f} 头身"})
            issues.append(f"人体比例失真：头小得不像人（约 {_heads:.0f} 头身）")
        else:
            items.append({"k": "anatomy", "ok": True,
                          "why": f"头身比正常（约 {_heads:.1f} 头身）"})

    # ⑩ 画风一致性（#263 新增）：项目的风格锁有没有守住。
    # 用户看 ep9 成片的第一句话就是"好几个分镜没锁死，写实 CG 穿插在赛璐璐里"。
    # 九项判据里没有任何一项看画风——人数、景别、道具、脸全对，风格却已经换了一部片。
    # 判据按**族**比，不按细分类比：赛璐璐平涂/手绘插画都算 2D，写实与 3D 各自成族，
    # 只有跨族才判死（2D 片里冒出写实人脸 = 一眼能看出的错）。
    _q1d = q1 if isinstance(q1, dict) else {}
    _vl_style = str(_q1d.get("style") or "").strip()
    _vl_fam = VL_STYLE_FAMILY.get(_vl_style, "")
    if not expect_style:
        items.append({"k": "style", "ok": True,
                      "why": f"项目没设风格锁，画风不判（读作 {_vl_style or '?'}）"})
    elif not _vl_fam:
        # 【#347】项目有风格锁、VL 却没报出可识别的画风 → 这一项没查，记 unknown
        items.append({"k": "style", "ok": True, "st": "unknown",
                      "why": f"画风未取证（读作 {_vl_style or '?'}，期望 {expect_style}），"
                             "是不是同一部片没查，需人工看"})
        _unverified.append("style")
    elif _vl_fam == expect_style:
        items.append({"k": "style", "ok": True,
                      "why": f"画风与风格锁一致（{_vl_style}）"})
    elif is_empty_shot:
        # 【#330 P18 s5 现场】空镜（墓道、烛台、地面）里没有皮肤/织物这些写实参照物，
        # VL 把一张暖光冷调的空景判成"3D"是常态。空镜不再用画风判死，只记提示——
        # 画风锁真正要靠人物镜守（有皮肤、毛孔、布纹可对照）。
        # 【#391 P30 s7 现场】同上：黏土定格的**道具特写**（一只陶油盏占满画面）
        # 被 VL 读成"写实"、判"要 3D 渲染"，可这张图恰恰是本片材质的标准答案。
        # 物件镜一律不做画风判死。
        items.append({"k": "style", "ok": True,
                      "why": f"空镜/物件镜不做画风判死（读作 {_vl_style}，期望 {expect_style}）"})
    else:
        # 【#347 真 bug】这里原来只往 issues 里写，**没有 append 对应的 item**——
        # 于是"画风跑偏"永远进不了 `fail_cats`、永远不让 verdict 变 fail，
        # 只在 note 里留一句话（P21 s14 第一张新图实测：note 写着"画风与风格锁不一致…"，
        # verdict 却是 pass 88）。判死必须落成 item，否则等于没判。
        items.append({"k": "style", "ok": False,
                      "why": f"画风跑偏：要 {STYLE_FAMILY_CN.get(expect_style, expect_style)}，"
                             f"画面是 {_vl_style}"})
        issues.append(f"画风与项目风格锁不一致（要{STYLE_FAMILY_CN.get(expect_style, expect_style)}，"
                      f"画面是{_vl_style}），剪进成片会与其它镜头不是同一部片")

    # ⑪ 姿势与人体结构（#263 新增）：光有头身比还不够。
    # #258 只量了"头占身高多少"，治的是大头贴；用户说的"姿势怪异"是另一类错——
    # 手臂反折、双脚悬空、手穿过道具、多一条腿。这些都不改变头身比，⑨ 全过。
    _q4d = q4 if isinstance(q4, dict) else {}
    _pose_ok = _q4d.get("pose_ok")
    # 【#342】非人镜的"姿势"判据同样要松：VL 会把有机骨爪的指节读成"机械手是人工的"
    # 而判 pose false，可这恰恰是设定本身。非人镜只在"四肢数量异常"时才算真错。
    _pose_why_raw = str(_q4d.get("pose_why") or "")
    if _nonhuman_shot and _pose_ok is not None and not bool(_pose_ok) \
            and _CLAW_WORD.search(_pose_why_raw) and "数量" not in _pose_why_raw \
            and "多条" not in _pose_why_raw and "缺" not in _pose_why_raw:
        _pose_ok = True
    if _pose_ok is None or is_empty_shot:
        # 【#347】有角色的镜里"模型没答"等于这一项没查（P21 24 镜里 7 镜如此），
        # 记 unknown 而不是 pass：橡皮人是最容易被放过、又最毁成片的一类。
        if _pose_ok is None and not is_empty_shot:
            items.append({"k": "pose", "ok": True, "st": "unknown",
                          "why": "姿势未取证（VL 没答），手脚有没有反折不知道，需人工看"})
            _unverified.append("pose")
        else:
            items.append({"k": "pose", "ok": True, "why": "姿势未取证（空镜）"})
    elif bool(_pose_ok):
        items.append({"k": "pose", "ok": True, "why": "姿势与人体结构正常"})
    else:
        _pw = str(_q4d.get("pose_why") or "结构不对").strip()[:12]
        items.append({"k": "pose", "ok": False, "why": f"姿势不符合人体/物理：{_pw}"})
        issues.append(f"姿势与人体结构不对（{_pw}），这种帧一动起来就是橡皮人")

    # ⑫ 【#303】分格/拼版（像素级判定，不依赖模型）：首帧一旦是 2~4 格拼版，
    # i2v 会照着格线运动，成片直接废掉。这一项必须 fail，否则它会以"画风跑偏"
    # 一条混过去，重出链路也只当风格问题调负向、不改种子。
    if isinstance(panels, dict) and panels:
        _pn = int(panels.get("panels") or 1)
        ok = _pn <= 1
        items.append({"k": "panel", "ok": ok,
                      "why": "单幅完整画面" if ok else (panels.get("why") or f"画面被切成 {_pn} 格")})
        if not ok:
            issues.append(f"画面是分格拼版（约 {_pn} 格），不是单幅镜头："
                          f"i2v 会照着格线运动，必须重出")

    # ⑬ 【#315】手部畸形（21 点关键点数值判据，CPU，不占 GPU）
    # 补的是"手指畸形/六指/巨手只能靠人眼"这个缺口：VL 看不见指骨比例，
    # 也数不清手指。判据只抓"超出一大截"的量级（见 hand_qc 的注释），
    # 阈值在 661 帧真实 AI 首帧上标定过：只有 P14 s12 那只巨手被判死，
    # 真人四张标准手图全部通过，正常帧不会被误伤重跑。
    if isinstance(hands, dict) and "ok" in hands:
        _hok = bool(hands.get("ok"))
        _hn = int(hands.get("hands") or 0)
        # 【#388-AH P27 ep15 s24 现场】"未检出手，跳过"放过了一张废帧：
        # 镜头卡是"手指悬在屏幕上方两毫米"（手就是主体），画面里只有一只没有前臂的
        # 干裂老手悬在缸口，关键点一只都没检到，判据却写"未检出手，跳过"→ 82 分过。
        # 补：真特写 + 动作里点明了手 + 不是纯物件帧 + 不是空镜，却一只都检不到 →
        # 说明手根本没成形（断手/糊成一团），判 fail。
        _hp = str(getattr(shot, "image_prompt", "") or "")
        _obj_frame = bool(re.search(r"object only, no person in frame|"
                                    r"the only subject in this frame|macro crop inside the bezel",
                                    _hp))
        _hand_named = bool(re.search(r"手指|指尖|指节|指腹|手掌|掌心|手背|指甲|拳头|双手|一只手|手腕|"
                                     r"虎口|拇指|食指", str(getattr(shot, "subject_action", "") or "")))
        _hand_expected = bool(_hand_named and not _obj_frame and not is_empty_shot
                              and "特写" in (shot_size or ""))
        if _hn == 0 and _hand_expected:
            _hok = False
        items.append({"k": "hands", "ok": _hok,
                      "why": (hands.get("why") or ("手型正常" if _hok else "手型异常"))
                             if _hn else ("一只手都没检出来，可这镜拍的正是手——"
                                          "手没成形（断手/糊成一团），必须重出"
                                          if _hand_expected else "未检出手，跳过")})
        if not _hok:
            issues.append(f"手部畸形：{hands.get('why') or '指骨比例异常'}——"
                          f"这种帧一出特写就露馅，必须重出")

    # ⑭ 【#388-AG】手部尺度（VL 取证）：关键点判据够不到"根本没检出来的那只手"。
    # P27 ep15 s10 现场：程小雨自己的手 0.12 画宽（正常），画面右下却横着一只约三倍大的手、
    # 没有前臂接进来（红光下 palm 检测 0 命中，hands 判据只看到 1 只手、判"手型正常"，
    # 整镜 82 分过）。这项只认"手与人身比例明显不符"这一个量级，不做细节推断。
    _hs = (q7 or {}).get("hand_scale") if isinstance(q7, dict) else None
    if isinstance(_hs, dict) and _hs.get("mismatch") is not None:
        _bad = _hs.get("mismatch")
        if isinstance(_bad, str):
            _bad = _bad.strip().lower() in ("true", "yes", "1", "是")
        _why_hs = str(_hs.get("why") or "").strip()
        items.append({"k": "hand_scale", "ok": not _bad,
                      "why": (f"手与人不成比例：{_why_hs}" if _bad else "手部尺度正常")})
        if _bad:
            issues.append(f"手部尺度失真：{_why_hs or '画面里有与人身比例明显不符的手'}"
                          f"——剪影上读作'巨人伸手'，出片必露")
    else:
        items.append({"k": "hand_scale", "ok": True, "st": "unknown",
                      "why": "质检模型没答手部尺度，这项未取证，需人工看这一帧"})
        _unverified.append("hand_scale")

    fails = [it for it in items if not it["ok"]]
    # 【#347】"没查到"不是"查过了没问题"。未取证的判据照样记 0 扣分项，
    # 单列一份 unknown 清单：不影响 verdict（不判死、不触发重出），但
    # ① 扣分（每项 6 分，让满分 100 不再是"什么都没查"的奖章）
    # ② 结论里必须写明"这一项没查"，报告不许再出现"ok=True 未取证"的假通过。
    _unknown = [it["k"] for it in items
                if it["ok"] and (it.get("st") == "unknown" or it["k"] in _unverified)]
    verdict = "fail" if fails else ("pass" if len(items) >= 5 else "error")
    # 评分：fail 项按严重度扣（人数/道具/比例扣满，其它扣 10 分）
    score = 100 - sum(18 if it["k"] in ("people", "props", "extra", "prop_scale",
                                        "identity", "content", "anatomy",
                                        "style", "pose", "panel", "hands",
                                        "hand_scale") else 10
                      for it in fails) - 6 * len(set(_unknown))
    score = max(30, min(100, score))
    # 【#241】"先分类、再定点修"（DramaAgent 的做法）：把失败项翻成**修复动作**，
    # 而不是一律"换颗种子重掷"。identity 要动参考图/身份句，prop_scale 要动体块或尺度句，
    # people/extra 要加负面，size 要改构图句——换种子对这几类基本无效。
    _ACT = {"identity": "identity_boost", "prop_scale": "prop_rescale",
            "people": "people_boost", "extra": "neg_boost",
            "size": "framing_boost", "text": "text_route", "props": "prop_boost",
            # 【#258】头身比失真多半是"特写 + 脸锚当构图"把脸放大了，
            # 换构图句比换种子有效，跟 size 走同一个修复动作。
            "anatomy": "framing_boost",
            # 【#263】画风跑偏不是换种子能修的，要动风格头/负向；
            # 姿势崩了则要动构图与人体约束句，跟 anatomy 走同一条修复动作。
            "style": "neg_boost", "pose": "framing_boost",
            # 【#303】分格是"版式退化"，换种子最有效；负向已经写了 panel 词也没挡住，
            # 所以主修法是 reseed，并顺手加强负向。
            "panel": "reseed",
            # 【#315】手部畸形：多出/长出一节手指基本是这一个种子的偶发，换种子最省；
            # 巨手那种（手占满画面）还得同时改构图句，所以跟 anatomy 一样带上 framing_boost。
            "hands": "reseed",
            # 【#388-AG】手与人不成比例（巨手/断手）：构图句与负向都要动，
            # 换种子只会再掷一只大手出来。
            "hand_scale": "framing_boost",
            # 【#352】占高量测超限：提示词那条杠杆已经饱和（36% 见底），换种子重掷
            # 才是唯一还能动的一档——同一套提示词实测 36%~50% 都掷得出来。
            "size_occ": "reseed"}
    repair = []
    for it in fails:
        act = _ACT.get(it["k"])
        if act and act not in repair:
            repair.append(act)
    return {"verdict": verdict, "items": items, "issues": issues, "score": score,
            "repair": repair,
            "fail_cats": [it["k"] for it in fails],
            "unknown_cats": sorted(set(_unknown)),
            "unknown_why": [it["why"] for it in items
                            if it["ok"] and it["k"] in _unknown][:4],
            "note": "；".join(issues[:3]) or (
                f"没有判死项，但 {len(set(_unknown))} 项未取证/未比对（"
                + "、".join(sorted(set(_unknown))) + "），这几项等于没查，别当成通过"
                if _unknown else "全部判据通过"),
            "evidence": {"people": seen_people, "size": seen_size,
                         "props": seen_props, "has_text": has_text, "text_ok": text_ok,
                         "carrier": carrier, "action": seen_action, "extra": extras,
                         # 【#326】内容判据用到的角色年龄表与归一后的动作句，随结论一起存，
                         # 复盘时不用再拿镜头卡和 VL 原文重跑一遍
                         "cast_age": expect_cast or [],
                         "action_norm": {"card": _norm_action(want, names),
                                         "seen": _norm_action(seen_action, names)},
                         "prop_item": _prop5, "prop_hand_ok": q5.get("hand_ok"),
                         "prop_covers": covers if _tmp_props and seen_people != 0 else "",
                         "head_ratio": (round(_hh / max(0.02, _hh + _bh), 3)
                                        if (_hh > 0 and _bh > 0) else None),
                         "raw_q5": q5 or None, "raw_q7": q7 or None}}


# ---------------------------------------------------------------- 主入口

async def _free_comfy(wait: bool = True) -> None:
    """让 ComfyUI 卸模型腾显存（2b 也抢，能腾就腾）。失败无所谓。

    【2026-12-12】补等显存：`/free` 只是发起卸载，torch 真正把显存还给驱动要几秒。
    老实现发完就请求 ollama，2b 在"显存还没还"的窗口里被判成放不下 → 退到 CPU →
    单问 3~6 分钟 → read timeout，整条质检判 error（P10 s2 实测 361 秒）。
    现在轮询 /system_stats 等到 vram_free 够 2b 再用，最多等 QC_VRAM_WAIT 秒。
    """
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            await c.post("http://127.0.0.1:8188/free",
                         json={"unload_models": True, "free_memory": True})
    except Exception:
        return
    if not wait:
        return
    deadline = time.time() + QC_VRAM_WAIT
    while time.time() < deadline:
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get("http://127.0.0.1:8188/system_stats")
                free_gb = r.json()["devices"][0]["vram_free"] / 1024 ** 3
            if free_gb >= QC_VRAM_NEED_GB:
                return
        except Exception:
            return
        await __import__("asyncio").sleep(1.5)


async def _unload_model(model: str) -> None:
    """质检完把模型从显存卸载（keep_alive=0）。

    必须做：2b 质检模型常驻也占 ~3GB，而 Qwen Image 出图要 7GB+，
    留着它下一次出图就会 OOM。代价是下一轮质检要重新加载 3~5 秒，
    比出图失败便宜得多。
    """
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            await c.post(f"{OLLAMA_URL.rstrip('/')}/api/generate",
                         json={"model": model, "keep_alive": 0})
    except Exception:
        pass


async def _as_budget(coro, t0: float):
    """在 QC_TOTAL_BUDGET 剩余额度内等一次问答；用完就抛 TimeoutError 让上层判 error。

    为什么要总预算：httpx 的 timeout 是"每次读"的超时，四次问答串行时单个 read 超时
    挡不住总时长（P10 s2 实测：两次 180s read timeout 叠加 = 361 秒，第 ② 步卡了 6 分钟）。

    CPU 档要给足时间：`_CPU_ONLY` 时单问 15~40 秒（GPU 只要 2~4 秒），6~7 问
    按 240s 根本不够，实测 S3 就撞预算直接判 error。这里按 4 倍放宽。
    """
    total = QC_TOTAL_BUDGET * (4 if _CPU_ONLY else 1)
    left = total - (time.time() - t0)
    if left <= 5:
        raise TimeoutError(f"质检总预算 {total:.0f}s 已用尽"
                           + ("（CPU 推理档）" if _CPU_ONLY else "（模型被挤到 CPU 推理）"))
    return await asyncio.wait_for(coro, timeout=left)


async def _hand_check(image_path: str) -> dict | None:
    """【#315】手部关键点判据（CPU，ONNX，不占显存、不排 ComfyUI 队列）。

    权重缺失/依赖缺失就返回 None（这一项跳过，不影响其它判据）。单帧 20~500 ms，
    相对 VL 取证的分钟级开销可以忽略，所以**每帧都跑**，不再按景别/动作词筛：
    实测 661 帧里只有 1 帧被判死，筛了反而漏掉"远景里伸过来一只巨手"这种。
    """
    try:
        from . import hand_qc
        _ok, _why = hand_qc.available()
        if not _ok:
            return None
        return await asyncio.to_thread(hand_qc.analyze, image_path)
    except Exception as e:      # 判据出问题不能把整条质检带崩
        return {"ok": True, "hands": 0, "per_hand": [],
                "why": f"手部判据不可用（{type(e).__name__}）", "skip": True}


def _measure_body(image_path: str) -> dict:
    """【#352】像素级"人占画高"量测（COCO 姿态 ONNX，CPU，单帧约 40~120 ms）。

    缺权重 / 缺依赖 / 图读不到时返回 `{"ok": False, ...}`，判据侧只当"没取证"，
    **不判死**——装不上模型不该让画面全废。
    """
    try:
        from . import body_qc
        _ok, _why = body_qc.available()
        if not _ok:
            return {"ok": False, "occ": -1.0, "reason": _why}
        return body_qc.measure(image_path)
    except Exception as e:      # 判据出问题不能把整条质检带崩
        return {"ok": False, "occ": -1.0, "reason": f"量测不可用（{type(e).__name__}）"}


async def qc_frame(db, shot, image_path: str, *, model: str = "",
                   free_comfy: bool = True) -> dict:
    """对一张首帧做质检。永不抛异常——出错也返回 verdict=error 的结果字典。"""
    image_path = (image_path or "").strip()
    if not image_path or not Path(image_path).exists():
        return {"verdict": "error", "note": "找不到图片文件", "issues": [], "items": [],
                "score": 0, "model": "", "elapsed": 0.0}
    model = (model or "").strip() or qc_model()
    t0 = time.time()
    if free_comfy:
        await _free_comfy(wait=True)
    try:
        b64 = _img_b64(image_path)
        cand = "、".join(_prop_names(shot)) or "（本镜没有指定道具）"
        # 【2026-12-12】仍然一问一答地取证（合并成一个大 JSON 会被 qwen3-vl 的思考通道吃掉
        # 预算，实测直接超时），但改成"拿多少算多少"：某一问超预算就停，用已经拿到的证据判，
        # 缺的那几项在 judge 里按"跳过"处理，不再整条判 error。
        q1 = q2 = q3 = q4 = q5 = q7 = None
        budget_hit = False
        _prop5 = _prop_names(shot)
        _q5 = Q5_TMPL.replace("__PROP__", (_prop5[0] if _prop5 else "道具"))
        # 【#239】同人比对：单图取证（只描述主角外观），比对交给 judge 的程序规则。
        # 双图问法实测被 2b 模型理解成"这两张图是不是同一张照片"，一律回 same=false。
        _names6 = _char_names(shot)
        _q6 = Q6_TMPL if _names6 else ""
        _expect_look = _look_expect(db, shot) if _names6 else {}
        _prop_ratio, _prop_name, _prop_cls = _prop_expect(db, shot)
        # 【#326】角色年龄表（名字→年龄/性别/是否未成年）：内容判据与 identity 共用
        _cast_age = _cast_age_table(db, shot) if _names6 else []
        q6 = None   # 【#247】空镜没有 _q6，不预置会 UnboundLocalError（P11 s3/s9/s15 实测）
        # 【#320】期望画风族先算出来：下面的"画风复核"要靠它判断 q1 是不是答歪了
        _style_fam = ""
        try:
            from ..db import Project as _PJ
            _pid0 = getattr(shot, "project_id", None)
            _proj0 = db.get(_PJ, _pid0) if (_pid0 and db is not None) else None
            _style_fam = expect_style_family(getattr(_proj0, "style_preset", None))
        except Exception:
            _style_fam = ""
        async with httpx.AsyncClient(timeout=QC_TIMEOUT) as c:
            for slot, question in (("q1", Q1),
                                   ("q2", Q2_TMPL.replace("__PROPS__", cand)),
                                   ("q3", Q3), ("q4", Q4), ("q5", _q5), ("q7", Q7)):
                try:
                    got = await _as_budget(_ask(c, model, b64, question), t0)
                except Exception:
                    budget_hit = True
                    break
                if slot == "q1":
                    q1 = got
                elif slot == "q2":
                    q2 = got
                elif slot == "q3":
                    q3 = got
                elif slot == "q4":
                    q4 = got
                elif slot == "q7":
                    q7 = got
                else:
                    q5 = got
            # 【#320】q1 复核（单问单字段）：
            #   · 人数缺失/为 0 但镜头卡有人 → 问"一共几个人"，答对就覆盖；
            #   · 画风族与项目风格锁不一致 → 问"实拍/3D/手绘"三选，按族覆盖 label。
            try:
                _q1d = dict(q1) if isinstance(q1, dict) else {}
                _need_people = bool(_char_names(shot)) and (
                    not isinstance(_q1d.get("people"), int) or int(_q1d.get("people") or 0) <= 0)
                if _need_people:
                    _gp = await _as_budget(_ask(c, model, b64, Q1B_PEOPLE), t0)
                    _n = _gp.get("people") if isinstance(_gp, dict) else None
                    if isinstance(_n, int) and _n > int(_q1d.get("people") or 0):
                        _q1d["people"] = _n
                        _q1d["people_refixed"] = True
                _vs = str(_q1d.get("style") or "")
                _vfam = VL_STYLE_FAMILY.get(_vs, "")
                if _style_fam and _vfam and _vfam != _style_fam:
                    _gs = await _as_budget(_ask(c, model, b64, Q1B_STYLE), t0)
                    if isinstance(_gs, dict):
                        if _gs.get("cg3d") and _style_fam == "3d":
                            _q1d["style"] = "3D"
                            _q1d["style_refixed"] = "cg3d"
                        elif _gs.get("photo") and _style_fam == "photo":
                            _q1d["style"] = "写实"
                            _q1d["style_refixed"] = "photo"
                        elif _gs.get("drawing") and _style_fam == "2d":
                            _q1d["style"] = "手绘插画"
                            _q1d["style_refixed"] = "drawing"
                q1 = _q1d or q1
            except Exception:
                pass
            # ⑧ 同人比对放在最后：它是"锦上添花"的一项，预算不够就跳过，
            # 不能因为它把前面几项已经拿到的证据浪费掉。
            if _q6:
                try:
                    q6 = await _as_budget(_ask(c, model, b64, _q6), t0)
                except Exception:
                    q6 = None
    except Exception as e:
        return {"verdict": "error", "note": f"质检模型调用失败：{type(e).__name__} {e}",
                "issues": [], "items": [], "score": 0, "model": model,
                "elapsed": round(time.time() - t0, 1)}
    finally:
        await _unload_model(model)   # 用完即卸，别占着 ComfyUI 要用的显存

    _pn = detect_panels(image_path)   # 【#303】像素判据，模型一句话没答也要有结论
    _hands = await _hand_check(image_path)   # 【#315】同样不依赖 VL
    if not any((q1, q2, q3, q4, q5, q7)):
        if _pn.get("panels", 1) > 1:
            # 分格是"版式坏了"，不需要 VL 也能定案：直接判 fail 让上层换种子重出，
            # 别落成 error（error 不触发重跑，坏帧会被留在盘上）。
            return {"verdict": "fail",
                    "note": f"{_pn.get('why') or '画面是分格拼版'}（质检模型未答，按版式直接判）",
                    "issues": [f"画面是分格拼版（约 {_pn.get('panels')} 格）"],
                    "items": [{"k": "panel", "ok": False,
                               "why": _pn.get("why") or "画面被切成多格"}],
                    "score": 60, "repair": ["reseed"], "fail_cats": ["panel"],
                    "evidence": {"panels": _pn, "hands": _hands}, "model": model,
                    "elapsed": round(time.time() - t0, 1)}
        # 【#315】手部判据同样不依赖 VL：巨手是"画面级硬缺陷"，模型没答也照样判。
        if isinstance(_hands, dict) and _hands.get("hands") and not _hands.get("ok"):
            return {"verdict": "fail",
                    "note": f"手部畸形：{_hands.get('why')}（质检模型未答，按关键点直接判）",
                    "issues": [f"手部畸形：{_hands.get('why')}"],
                    "items": [{"k": "hands", "ok": False, "why": _hands.get("why")}],
                    "score": 60, "repair": ["reseed"], "fail_cats": ["hands"],
                    "evidence": {"panels": _pn, "hands": _hands}, "model": model,
                    "elapsed": round(time.time() - t0, 1)}
        return {"verdict": "error",
                "note": ("质检模型在总预算内一句话都没答出来（多半被挤到 CPU 推理）"
                         if budget_hit else "质检模型没给出可解析的 JSON"),
                "issues": [], "items": [], "score": 0, "model": model,
                "elapsed": round(time.time() - t0, 1)}

    answered = sum(1 for x in (q1, q2, q3, q4, q5, q7) if x)
    # 【#263】期望画风族：从镜头所属项目的 style_preset 取。
    _style_fam = ""
    try:
        from ..db import Project
        _pid = getattr(shot, "project_id", None)
        _proj = db.get(Project, _pid) if (_pid and db is not None) else None
        _style_fam = expect_style_family(getattr(_proj, "style_preset", None))
    except Exception:
        _style_fam = ""
    res = judge(shot, q1, q2, q3, q4, q5, q6, expect_look=_expect_look,
                expect_prop_ratio=_prop_ratio, q7=q7, expect_style=_style_fam,
                panels=detect_panels(image_path), hands=_hands,
                # 【#326】角色年龄表：内容判据区分"拍错事"与"取证模型把年龄读错"
                expect_cast=_cast_age,
                # 【#352】像素级占高量测（COCO 姿态），不依赖 VL；缺权重时 ok=False，
                # 判据自动退回"仅记录"，不会因为装不上模型把画面判死。
                body=_measure_body(image_path))
    if budget_hit:
        res["note"] = ((res.get("note") or "") +
                       f"（超 {int(QC_TOTAL_BUDGET)}s 预算，只取到 {answered}/6 项）").strip("；")
        if answered <= 1:
            res["verdict"] = "error"
    res.update({"model": model, "elapsed": round(time.time() - t0, 1), "image": str(image_path),
                "people_expected": len(_char_names(shot)), "props_expected": _prop_names(shot)})
    res["evidence"].update({"raw_q1": q1, "raw_q2": q2, "raw_q3": q3, "raw_q4": q4,
                            "raw_q5": q5, "raw_q6": q6, "expect_look": _expect_look,
                            "hands": _hands,
                            # 【#352】占高量测原始数据（occ / 框 / 置信度 / 不可用原因）
                            "body": _measure_body(image_path)})
    return res


def qc_summary(res: dict) -> str:
    """给 UI 用的一句话中文结论（分镜卡直接显示，前面不用再加"不合格："）。"""
    v = res.get("verdict")
    if v == "pass":
        return f"全部判据通过（{res.get('score', 0)} 分）"
    if v == "fail":
        return res.get("note") or "不合格"
    return f"未完成：{res.get('note', '')}"