"""ComfyUI 显存档位：把「低显存怎么让路」做成可切换的启动参数档。

## 为什么不照抄网上那套 A/B/C

那份清单给的三档是 `--gpu-memory-utilization 0.85 / --lowvram / --novram --fast-disk`。
本机逐条核过（`D:\\Comfy-Desktop\\...\\comfy\\cli_args.py`），两个硬问题：

1. **`--gpu-memory-utilization` 在 ComfyUI 里根本不存在**（那是 vLLM / PyTorch 的参数）。
   传给 ComfyUI 的 argparse 会直接 `unrecognized arguments` 退出，ComfyUI 起不来。
2. **`--lowvram` 在本机是空操作**。本版本 ComfyUI 自带 DynamicVRAM 且默认开启，官方 help
   原文：`--lowvram`: "Doesn't do anything if dynamic vram is enabled."
   `enables_dynamic_vram()` 的判定也写死了 `not args.disable_dynamic_vram and not args.highvram
   and not args.gpu_only and not args.novram and not args.cpu`。
   也就是说照抄 `--lowvram` 只会在面板上显示"已开低显存档"，实际一个行为都不会变。

真正对 DynamicVRAM 有控制力的是这几只旋钮：

| 参数 | 真正的作用 | 什么时候用 |
|---|---|---|
| `--vram-headroom N` | 让 DynamicVRAM 额外保持 N GB 完全空闲（**会把其他进程的占用算进来**） | 想给 Ollama / 系统 / 浏览器让路，压住 ComfyUI 的峰值 |
| `--fast-disk` | 强制把权重走 NVMe 磁盘换页，而不是走未固定的内存 | 连系统内存都紧（实测过 64G 只剩 3.2G 可用），宁可慢 |
| `--disable-dynamic-vram` + `--lowvram` | 关掉 DynamicVRAM，回到老的估算式加载，此时 `--lowvram` **才**生效 | 只有 DynamicVRAM 自己出问题时才用（正常配置下更慢） |

## 设计约束

- **档位只影响下次拉起**：ComfyUI 的显存模式是启动参数，进程跑起来就改不了。
  所以改档后必须点「重启 ComfyUI」才生效——`describe()` 会把这句话带给前端。
- **参数自检**：ComfyUI 升级可能改名/删参数。`args_for()` 会读 cli_args.py 把不存在于本机
  的 flag 过滤掉并写进 notes，而不是让 argparse 报错把 ComfyUI 打死、也不是静默传一个没用的参数。
"""
from __future__ import annotations

import re
from pathlib import Path

# 档位 → (中文名, 何时用, 代价)
PROFILES: dict[str, dict] = {
    "auto": {
        # 【#429k4 后的文案校正】默认已改成 headroom，这一档不再标「默认」——
        # 否则面板上显示 headroom 被选中、而下拉里另一项写着「默认」，自相矛盾。
        "label": "自适（不额外留余量）",
        "args": [],
        "when": "什么都不加，完全交给 ComfyUI 的 DynamicVRAM 自己调度",
        "cost": "无。但不出余量给 Ollama/系统——本机实测并行 LLM 时吞吐只有 headroom 档的 65%",
    },
    "headroom": {
        "label": "让路 0.5G 给 LLM/系统（默认）",
        "args": ["--vram-headroom", "{headroom}"],
        "when": "默认档。主要跑视频（H3/ref2va）、或要和 Ollama 并行时：视频链路实测更快且余量翻倍；"
                "单图会慢约 9%，只出图的日子可以切回 auto",
        "cost": "实测（8G 卡）：单图 832×1216 +1.8s（0.5G 时）；H3 turbo 持平、ref2va −7%，"
                "采样期最低空闲 0.31→0.89G；并行 LLM 吞吐 9.8→15.2 tok/s。1.5G 反而慢 35% 且余量更低，别填大",
    },
    "disk": {
        "label": "磁盘卸载（内存也紧时）",
        "args": ["--fast-disk"],
        "when": "系统内存也见底（可用物理内存低于 4G），权重常驻内存会被系统换页",
        "cost": "所有换页走 NVMe，明显更慢；适合把一条跑完，不适合批量",
    },
    "nodynamic": {
        "label": "关掉 DynamicVRAM（排障用）",
        "args": ["--disable-dynamic-vram", "--lowvram"],
        "when": "怀疑 DynamicVRAM 本身调度异常（显存莫名不释放、换页抖动）时的对照档",
        "cost": "回到老的估算式加载，正常配置下比 auto 慢；`--lowvram` 只在关掉 DynamicVRAM 后才有意义",
    },
}

# 【#429k4】默认档位 auto → headroom（用户 2027-01-02 拍板）。
# 单图 A/B（#429k2）只看到"headroom 要多付 9%"，所以当时保守留在 auto；
# 视频 A/B（#429k3）把账算清了：H3 turbo 耗时持平、ref2va 反而快 7%，
# 采样期最低空闲 0.31→0.89G，并行 LLM 吞吐 +55%。程序主要产出是视频，这笔交易是赚的。
DEFAULT_PROFILE = "headroom"
# 默认 0.5 而不是 1.5：8G 卡上 1.5G 会把 SDXL 挤出驻留临界点，
# 变成频繁换页——单图 +35%，采样期最低空闲反而从 0.67G 掉到 0.60G。
# 0.5G 才是"抬高峰值余量、代价可接受"的那个点（+9% 换 0.67→1.07G）。
DEFAULT_HEADROOM_GB = 0.5

_FLAG_RE = re.compile(r'add_argument\(\s*"(--[a-z0-9][a-z0-9-]*)"')
_flag_cache: dict[str, set[str]] = {}


def cli_args_path(comfy_dir: str | Path) -> Path:
    """cli_args.py 的实际路径（安装目录下面还有一层 ComfyUI/）。"""
    return Path(str(comfy_dir)) / "ComfyUI" / "comfy" / "cli_args.py"


def supported_flags(comfy_dir: str | Path) -> set[str]:
    """本机 ComfyUI 真正认识的 flag 集合。读不到就返回空集（= 全部按不支持处理）。"""
    p = cli_args_path(comfy_dir)
    key = str(p)
    if key in _flag_cache:
        return _flag_cache[key]
    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        _flag_cache[key] = set()
        return set()
    flags = set(_FLAG_RE.findall(text))
    # 有些参数在别的文件里注册（main.py / server.py），补齐一遍，宁可多认不可漏认
    for extra in (Path(str(comfy_dir)) / "ComfyUI" / "main.py",
                  Path(str(comfy_dir)) / "ComfyUI" / "comfy" / "cli_args.py"):
        try:
            flags |= set(_FLAG_RE.findall(extra.read_text(encoding="utf-8", errors="ignore")))
        except Exception:
            pass
    _flag_cache[key] = flags
    return flags


def normalize(profile: str | None) -> str:
    p = str(profile or "").strip().lower()
    return p if p in PROFILES else DEFAULT_PROFILE


def has_dynamic_vram(comfy_dir: str | Path) -> bool:
    """本机是不是 DynamicVRAM 版本（决定 `--vram-headroom` 之类能不能用）。"""
    return "--enable-dynamic-vram" in supported_flags(comfy_dir)


def args_for(profile: str | None, headroom_gb: float | int | None = None,
             comfy_dir: str | Path = "") -> tuple[list[str], list[str]]:
    """返回 (要追加给 ComfyUI 的参数, 说明行)。

    说明行会进后端日志：档位名、追加了什么、哪些参数因本机不支持被跳过。
    """
    p = normalize(profile)
    spec = PROFILES[p]
    try:
        hr = float(headroom_gb if headroom_gb not in (None, "") else DEFAULT_HEADROOM_GB)
    except (TypeError, ValueError):
        hr = DEFAULT_HEADROOM_GB
    hr = max(0.0, min(8.0, hr))

    out: list[str] = []
    notes: list[str] = []
    supported = supported_flags(comfy_dir) if comfy_dir else set()
    for a in spec["args"]:
        flag = a.format(headroom=f"{hr:g}")
        # 只有以 -- 开头的那一项才是 flag 名；占位符替换出来的纯数值（如 "1.5"）不是
        name = flag.split()[0]
        if name.startswith("--") and supported and name not in supported:
            notes.append(f"{name} 本机 ComfyUI 不认识（cli_args.py 里没有），已跳过")
            continue
        out.append(flag)
    if p == "headroom" and not out:
        notes.append("本机不支持 --vram-headroom（老版 ComfyUI？），该档等同 auto")
    if p == "nodynamic" and not supported:
        notes.append("读不到 cli_args.py，无法确认参数是否被支持，按原样传入")
    if p != "auto":
        notes.append("显存档位只在下一次拉起 ComfyUI 时生效，改完要点「重启 ComfyUI」")
    return out, notes


def describe(profile: str | None, headroom_gb: float | int | None,
             comfy_dir: str | Path = "") -> dict:
    """给 /api/system 与面板看的一份快照：当前档、会追加什么、本机支不支持。"""
    p = normalize(profile)
    spec = PROFILES[p]
    args, notes = args_for(p, headroom_gb, comfy_dir)
    return {
        "profile": p,
        "label": spec["label"],
        "when": spec["when"],
        "cost": spec["cost"],
        "args": args,
        "notes": notes,
        "headroom_gb": float(headroom_gb) if str(headroom_gb or "").strip() else DEFAULT_HEADROOM_GB,
        "dynamic_vram": has_dynamic_vram(comfy_dir) if comfy_dir else None,
        "profiles": [{"key": k, "label": v["label"], "when": v["when"], "cost": v["cost"]}
                     for k, v in PROFILES.items()],
    }


def format_notes(profile: str | None, notes: list[str], args: list[str]) -> str:
    p = normalize(profile)
    head = f"[vram-profile] 档位 {p}（{PROFILES[p]['label']}）"
    tail = f" 追加参数：{' '.join(args)}" if args else " 不追加任何参数"
    return head + tail + ("；" + "；".join(notes) if notes else "")
