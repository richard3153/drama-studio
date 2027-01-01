"""显存感知选档：读 models.yaml + ComfyUI /system_stats，挑能跑的最高质量档。"""
import asyncio
import functools
import os

import httpx
import yaml

from ..config import COMFYUI_URL, MODELS_YAML
from .. import settings as app_settings


def load_registry() -> dict:
    with open(MODELS_YAML, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


@functools.lru_cache(maxsize=8)
def _registry_cached(mtime: float) -> dict:
    return load_registry()


# 最后一次解析成功的结果：models.yaml 被写坏 / 读不到时退回它，
# 不让 /api/system（前端每 2 秒轮询一次）把异常抛到接口层。
_LAST_GOOD: dict | None = None


def registry() -> dict:
    """按 mtime 缓存解析结果（原来每次调用都现读现解析，轮询把风险放大到每秒多次）。"""
    global _LAST_GOOD
    try:
        mtime = os.stat(MODELS_YAML).st_mtime
    except OSError:
        return _LAST_GOOD or {"models": {}, "defaults": {}}
    try:
        data = _registry_cached(mtime)
    except Exception:
        return _LAST_GOOD or {"models": {}, "defaults": {}}
    if isinstance(data, dict):
        _LAST_GOOD = data
    return _LAST_GOOD or {"models": {}, "defaults": {}}


async def comfy_free_vram_gb() -> float:
    """经 ComfyUI 查询空闲显存（比 nvidia-smi 更贴近 torch 实际可用量）。"""
    async with httpx.AsyncClient(timeout=5) as c:
        r = await c.get(f"{COMFYUI_URL}/system_stats")
        r.raise_for_status()
        return r.json()["devices"][0]["vram_free"] / 1024**3


async def comfy_queue_busy() -> bool | None:
    """ComfyUI 队列里有没有活（None = 连不上）。

    为什么要问：`/free` 会把模型从显存卸掉，正在跑的工作流会因此被打断/重载。
    空闲时卸载是纯收益，忙的时候卸载是捣乱——所以调用方必须先问这一句。
    """
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            q = (await c.get(f"{COMFYUI_URL}/queue")).json()
        return bool(q.get("queue_running")) or bool(q.get("queue_pending"))
    except Exception:
        return None


async def comfy_unload() -> bool:
    """调官方 `/free` 把 ComfyUI 驻留的模型卸掉（等价于 torch.cuda.empty_cache + 卸权重）。"""
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.post(f"{COMFYUI_URL}/free",
                             json={"unload_models": True, "free_memory": True})
        return r.status_code == 200
    except Exception:
        return False


async def ensure_room(need_gb: float, *, unload: bool = True,
                      wait_s: float = 12.0, step_s: float = 1.5) -> dict:
    """提交重活前尽量把显存腾够，并把实况原样报给调用方。

    ## 为什么不在这里拦任务

    用户口径（2026-11-29）：「低显存卡跑得久是正常的，不要按时间掐」。
    所以这里**只腾空间、只报数字，不判定该不该跑**——腾不出来就把实况交回去，
    由调用方决定降档还是照跑（`pick_model` 的做法是降档，代码写死跑完为止）。

    ## 为什么不是每条任务都调

    只在「选到的档装不下」时才值得腾：装得下时多问一次 /system_stats 纯属浪费，
    而且 `/free` 会把上一条的模型卸掉，下一条又要重新加载（冷启动 7~14 分钟那套代价）。

    返回：{need_gb, free_before_gb, free_gb, ok, unloaded, waited_s, note}
    """
    need = float(need_gb or 0)
    out = {"need_gb": round(need, 2), "free_before_gb": None, "free_gb": None,
           "ok": None, "unloaded": False, "waited_s": 0.0, "note": ""}
    try:
        free0 = await comfy_free_vram_gb()
    except Exception:
        out["note"] = "ComfyUI 不在线，无法体检"
        return out
    out["free_before_gb"] = round(free0, 2)
    out["free_gb"] = round(free0, 2)
    if free0 + 1e-6 >= need:
        out["ok"] = True
        return out
    if not unload:
        out["ok"] = False
        return out
    busy = await comfy_queue_busy()
    if busy is None:
        out["note"] = "查不到队列状态，不擅自卸载"
        out["ok"] = False
        return out
    if busy:
        # 队列里还有活：卸载会打断它，收益是负的
        out["note"] = "队列还在跑，不卸载（等它自己结束）"
        out["ok"] = False
        return out
    if not await comfy_unload():
        out["note"] = "/free 调用失败"
        out["ok"] = False
        return out
    out["unloaded"] = True
    t0 = asyncio.get_event_loop().time()
    while True:
        await asyncio.sleep(step_s)
        waited = asyncio.get_event_loop().time() - t0
        out["waited_s"] = round(waited, 1)
        try:
            free = await comfy_free_vram_gb()
        except Exception:
            break
        out["free_gb"] = round(free, 2)
        if free + 1e-6 >= need or waited >= wait_s:
            break
    out["ok"] = bool((out["free_gb"] or 0) + 1e-6 >= need)
    if not out["ok"]:
        out["note"] = f"腾完仍不够（{out['free_gb']}GB < 需 {need:.1f}GB）"
    return out



async def pick_model(role: str, prefer_tier: str | None = None,
                     model_key: str | None = None,
                     style_family: str | None = None,
                     allowed_families: set | frozenset | None = None) -> tuple[str, dict]:
    """按 role 选模型。
    - 显式 model_key：用户手动指定，直接使用（不做显存判断，调度器串行兜底）
    - style_family：风格族（photo/anime/3d/paint），风格锁与底模强绑定（避免写实风格落到动漫底模）
    - prefer_tier：指定档位（若该档位模型存在）
    - allowed_families：只在该集合内选（用于排除"没有对应工作流模板"的家族，
      避免选中后加载模板直接报错——实测 flux2_klein 选中但 char_portrait_flux2.json 不存在）
    - 默认：显存足够者中质量档最高；全都放不下则取最小显存者
    返回 (model_key, model_info)。"""
    reg = registry()
    candidates = {k: v for k, v in reg["models"].items() if role in v.get("role", [])}
    if not candidates:
        raise RuntimeError(f"registry 中没有 role={role} 的模型")

    if model_key:
        if model_key not in candidates:
            raise RuntimeError(f"模型 {model_key} 不支持 role={role}")
        _mk = candidates[model_key]
        if _mk.get("broken"):
            # models.yaml 标 broken 的档实测废片（ref2va_w6a8 出 8×8 块噪）。
            # 下拉里已经不列了，但老任务/脚本还会点名，这里必须硬拦：
            # 放过去就是白白采样 14 分钟再吐一条噪声片。
            raise RuntimeError(f"模型 {model_key} 已被禁用：{_mk.get('broken_reason') or '实测出片损坏'}")
        return model_key, _mk

    # 自动选档排除专用档（auto: false）：文字渲染档（MOSS 中文 / Ideogram4 英文）体积
    # 15-26GB，只有「带文字道具」链路按语言显式点名才用；自动选档选中它们只会拖慢一切。
    # 注意：过滤只作用于"自动挑档"，必须放在后台配置 override / defaults 之后——
    # 否则面板里选了 auto:false 的档（如 Qwen-Image 2512）会被静默丢掉、退回旧默认档。
    all_candidates = candidates
    candidates = {k: v for k, v in candidates.items() if v.get("auto", True)}

    # 全局底模（defaults.default_models，2026-11-24 拍板：图片=Qwen-Image / 视频=MiniMax H3）：
    # 未显式指定 model_key 且未指定 prefer_tier 时直取。辅助链路（首帧 IPA/宫格/微调）
    # 显式传 prefer_tier="low" 走 SDXL，不受此表影响；显式 prefer_tier 视为用户点名档位。
    # 后台配置面板的商品位（data/settings.yaml）：优先级高于 models.yaml 的 defaults，
    # 但低于显式 model_key / 显式 prefer_tier。改完即时生效（每次选档都重读 yaml）。
    override = (app_settings.model_overrides() or {}).get(role)
    if not prefer_tier and override and override in all_candidates:
        # 【2026-12-12】override 仍按原样生效（面板点名就是用户的选择），但装不下时要留一行
        # 日志：20GB 的 H3 在 8G 卡上靠动态换页硬跑，P10 s2 实测 45 分钟 4 步都没走完
        # （任务 1193 被看门狗按"卡死"中断）。日志是给排查用的，不改用户的选择。
        _om = all_candidates[override]
        _margin = reg.get("scheduler", {}).get("vram_safety_margin_gb", 0.5)
        try:
            _free = await comfy_free_vram_gb()
        except Exception:
            _free = None
        if _free is not None and float(_om.get("vram_gb") or 0) > (_free - _margin):
            # 【#429k】先试着腾一次再下结论：上一镜的模型常常还驻留着，直接按残留值
            # 判定会把"其实放得下"的档报成"走动态换页"。腾不出来才照原样打警告。
            _r = await ensure_room(float(_om.get("vram_gb") or 0) + _margin)
            if _r.get("ok"):
                print(f"[vram] {role} 面板指定 {override}（{_om.get('vram_gb')}GB）一开始不够，"
                      f"卸载上一条残留后腾到 {_r.get('free_gb')}GB，够跑，不必换页", flush=True)
            else:
                print(f"[vram] {role} 面板指定 {override} ({_om.get('vram_gb')}GB) 超过可用显存"
                      f"（{_free - _margin:.1f}GB）：走动态换页，单条会更慢"
                      + (f"（{_r.get('note')}）" if _r.get("note") else ""), flush=True)
        return override, _om

    default_key = (reg.get("defaults", {}).get("default_models") or {}).get(role)
    if not prefer_tier and default_key and default_key in all_candidates:
        # 【#194 8GB 卡自动降档】原实现在这里**直接 return**，完全绕过下面的
        # `fits = vram_gb <= free - margin` 检查：8GB 卡上无脑取 13.5GB 的 Qwen-Image，
        # 每次都靠 ComfyUI 逐层 offload 硬撑（出图 ~50s 起、偶发 OOM），
        # 而 registry 里明明有 6~8GB 档能整块进显存。
        # 现在直取前补一次显存核对：放得下就走默认档（行为不变），放不下自动降到
        # "能放下的最高档"，并打一行中文日志说明降到了哪一档，便于排查。
        _dm = all_candidates[default_key]
        try:
            _free = await comfy_free_vram_gb()
        except Exception:
            _free = None          # ComfyUI 没起/查不到 → 不做判断，保持原行为
        if _free is not None:
            _margin = reg.get("scheduler", {}).get("vram_safety_margin_gb", 0.5)
            _usable = _free - _margin
            if float(_dm.get("vram_gb") or 0) <= _usable:
                return default_key, _dm
            # 【#429k】装不下时先腾一次再决定降不降档。原先直接按残留值降档，
            # 等于让"上一条还没卸掉"替这一条选了个更小/更差的模型。
            # 腾得出来 → 保住默认档（画质不掉）；腾不出来 → 照旧降到能放下的最高档。
            _need = float(_dm.get("vram_gb") or 0) + _margin
            _r = await ensure_room(_need)
            if _r.get("ok"):
                print(f"[vram] {role} 默认档 {default_key}（{_dm.get('vram_gb')}GB）一开始装不下"
                      f"（{_free - _margin:.1f}GB），卸载上一条残留后腾到 {_r.get('free_gb')}GB，"
                      f"保持默认档不降", flush=True)
                return default_key, _dm
            if _r.get("free_gb") is not None:
                _usable = float(_r["free_gb"]) - _margin
            _fit = {k: v for k, v in candidates.items()
                    if float(v.get("vram_gb") or 0) <= _usable}
            if _fit:
                _rank = {"low": 0, "mid": 1, "high": 2}
                _k = max(_fit, key=lambda k: (_rank.get(_fit[k].get("tier", "low"), 0),
                                              float(_fit[k].get("vram_gb") or 0)))
                print(f"[vram] {role} 默认档 {default_key} ({_dm.get('vram_gb')}GB) 装不下"
                      f"（可用 {_usable:.1f}GB），自动降档 → {_k} "
                      f"({_fit[_k].get('vram_gb')}GB)"
                      + (f"（{_r.get('note')}）" if _r.get("note") else ""), flush=True)
                return _k, _fit[_k]
            print(f"[vram] {role} 默认档装不下且无可降档（可用 {_usable:.1f}GB），"
                  f"按原档 {default_key} 尝试，由调度器等待卸载", flush=True)
        return default_key, _dm

    if not candidates:
        raise RuntimeError(f"registry 中没有可自动选档的 role={role} 模型")

    if allowed_families:
        supported = {k: v for k, v in candidates.items()
                     if v.get("family") in allowed_families}
        if supported:
            candidates = supported

    if style_family:
        styled = {k: v for k, v in candidates.items()
                  if style_family in (v.get("styles") or [])}
        if styled:
            candidates = styled


    free = await comfy_free_vram_gb()
    margin = reg.get("scheduler", {}).get("vram_safety_margin_gb", 0.5)
    usable = free - margin

    tier_rank = {"low": 0, "mid": 1, "high": 2}
    fits = {k: v for k, v in candidates.items() if v["vram_gb"] <= usable}
    if prefer_tier:
        tier_models = {k: v for k, v in candidates.items()
                       if v.get("tier") == prefer_tier}
        if tier_models:
            fits = tier_models
    if fits:
        key = max(fits, key=lambda k: tier_rank.get(fits[k].get("tier", "low"), 0))
        return key, fits[key]
    # 全都放不下：显存最省者（由调度器等待/卸载后重试）
    key = min(candidates, key=lambda k: candidates[k]["vram_gb"])
    return key, candidates[key]
