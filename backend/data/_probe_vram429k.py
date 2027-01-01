# -*- coding: utf-8 -*-
"""#429k 验收：ComfyUI 显存档位 + 提交前腾显存（不拦任务）。

背景：另开的对话给了一份「显存不足时用内存/硬盘替代」的清单（Ollama 量化参数、
ComfyUI 三档启动参数、阶段卸载、显存预检熔断、系统页面文件…）。逐条对本机核实后，
大部分程序早就有（`/free` 阶段卸载 25 处、keep_alive、num_gpu、pick_model 自动降档、
串行 GPU 锁、free_budget_gb 按实况选档）——真正能落地的只有两块，
而且清单里 ComfyUI 那三档有两条**照抄会出问题**，本轮按本机真实参数重做。

判据 A~F。
"""
import asyncio
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.getcwd())
sys.path.insert(0, ROOT)

from app.adapters import comfy_vram_profile as P    # noqa: E402
from app.scheduler import vram as V                 # noqa: E402
from app import settings as S                       # noqa: E402

fails, passes = [], []
COMFY = S.get("server", "comfyui_dir", "") or r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI"


def check(tag, ok, why):
    (passes if ok else fails).append(f"{tag} {why}")


# ---- A 档位映射到本机真实存在的参数 ----
a_auto, _ = P.args_for("auto", 1.5, COMFY)
check("A1", a_auto == [], "auto 档不追加任何参数（现状行为不变）")

a_hr, n_hr = P.args_for("headroom", 1.5, COMFY)
check("A2", a_hr[:1] == ["--vram-headroom"] and a_hr[1] == "1.5",
      f"headroom 档 → {' '.join(a_hr)}")

a_disk, _ = P.args_for("disk", 1.5, COMFY)
check("A3", a_disk == ["--fast-disk"], f"disk 档 → {' '.join(a_disk)}")

a_nd, _ = P.args_for("nodynamic", 1.5, COMFY)
check("A4", "--disable-dynamic-vram" in a_nd and "--lowvram" in a_nd,
      f"nodynamic 档 → {' '.join(a_nd)}（--lowvram 只有在这一档才真的生效）")

# ---- B 参数自检：解释清单里哪条是错的 ----
flags = P.supported_flags(COMFY)
check("B1", len(flags) > 20, f"读到本机 cli_args.py 的 {len(flags)} 个参数")
check("B2", "--gpu-memory-utilization" not in flags,
      "本机 ComfyUI 没有 --gpu-memory-utilization（那是 vLLM 的参数，传了 argparse 直接退出）")
check("B3", "--lowvram" in flags and "--vram-headroom" in flags,
      "--lowvram 与 --vram-headroom 都在（前者在 DynamicVRAM 下是空操作，后者才是真旋钮）")
check("B4", P.has_dynamic_vram(COMFY) is True,
      "本机是 DynamicVRAM 版本 → 官方 help 写明 --lowvram 此时 does nothing")

# B5 伪造一个只认部分参数的安装目录：不认识的必须被过滤掉、而不是传进去
_bogus = os.path.join(ROOT, "data", "_probe_vram_fake")
os.makedirs(os.path.join(_bogus, "ComfyUI", "comfy"), exist_ok=True)
with open(os.path.join(_bogus, "ComfyUI", "comfy", "cli_args.py"), "w", encoding="utf-8") as f:
    f.write('p.add_argument("--enable-dynamic-vram", action="store_true")\n'
            'p.add_argument("--vram-headroom", type=float)\n')
P._flag_cache.pop(str(P.cli_args_path(_bogus)), None)
_fa, _fn = P.args_for("disk", 1.5, _bogus)
check("B5", _fa == [] and any("--fast-disk" in x for x in _fn),
      f"本机不认识的参数被跳过并记说明（{'；'.join(_fn) or '空'}）")
P._flag_cache.pop(str(P.cli_args_path(_bogus)), None)

# ---- C 非法档位回落 auto，headroom 数值收口 ----
check("C1", P.normalize("乱写的档") == P.DEFAULT_PROFILE,
      f"未知档位回落到默认档 {P.DEFAULT_PROFILE}，不会把 ComfyUI 起不来")
a_big, _ = P.args_for("headroom", 99, COMFY)
check("C2", float(a_big[1]) <= 8.0, f"headroom 超出范围被收口（99 → {a_big[1]}）")

# ---- D ensure_room：只腾空间，不拦任务 ----
class _Fake:
    def __init__(self, frees, busy=False, unload_ok=True):
        self.frees, self.busy, self.unload_ok = list(frees), busy, unload_ok
        self.unloads = 0

    async def free_gb(self):
        return self.frees.pop(0) if len(self.frees) > 1 else self.frees[0]

    async def queue_busy(self):
        return self.busy

    async def unload(self):
        self.unloads += 1
        return self.unload_ok


def _wrap(fake):
    old = (V.comfy_free_vram_gb, V.comfy_queue_busy, V.comfy_unload)
    V.comfy_free_vram_gb = fake.free_gb
    V.comfy_queue_busy = fake.queue_busy
    V.comfy_unload = fake.unload
    return old


def _restore(old):
    V.comfy_free_vram_gb, V.comfy_queue_busy, V.comfy_unload = old


# D1 本来就够：直接 ok，不卸载
f1 = _Fake([5.0])
o = _wrap(f1)
r1 = asyncio.run(V.ensure_room(4.0, wait_s=1.0, step_s=0.1))
_restore(o)
check("D1", r1["ok"] is True and r1["unloaded"] is False and f1.unloads == 0,
      "显存够时不折腾（不发 /free，不打扰上一条）")

# D2 不够 + 队列空闲：卸载后腾上来
f2 = _Fake([1.0, 1.2, 6.0])
o = _wrap(f2)
r2 = asyncio.run(V.ensure_room(5.0, wait_s=2.0, step_s=0.01))
_restore(o)
check("D2", r2["ok"] is True and r2["unloaded"] is True,
      f"腾之前 {r2['free_before_gb']}GB → 腾之后 {r2['free_gb']}GB，ok={r2['ok']}")

# D3 不够 + 队列忙：不卸载（卸载会打断在跑的活）
f3 = _Fake([1.0], busy=True)
o = _wrap(f3)
r3 = asyncio.run(V.ensure_room(5.0, wait_s=1.0, step_s=0.1))
_restore(o)
check("D3", r3["ok"] is False and f3.unloads == 0 and "队列还在跑" in r3["note"],
      "队列忙时不抢显存（宁可不腾，也不打断在跑的工作流）")

# D4 腾完仍不够：返回实况，不抛错、不拦
f4 = _Fake([1.0, 1.5])
o = _wrap(f4)
r4 = asyncio.run(V.ensure_room(9.0, wait_s=0.3, step_s=0.05))
_restore(o)
check("D4", r4["ok"] is False and r4["free_gb"] == 1.5 and "腾完仍不够" in r4["note"],
      "腾不出来只报数字（不按预估/时间掐任务，符合低显存跑得久是正常的口径）")

# D5 ComfyUI 不在线：不炸，标成无法体检
async def _boom():
    raise RuntimeError("refused")
f5 = _Fake([1.0])
old = _wrap(f5)
V.comfy_free_vram_gb = _boom
r5 = asyncio.run(V.ensure_room(4.0, wait_s=0.1, step_s=0.05))
_restore(old)
check("D5", r5["ok"] is None and "不在线" in r5["note"], "ComfyUI 不在线时不影响主流程")

# ---- E 设置项与启动参数拼装 ----
check("E1", S.get("server", "comfy_vram_profile", None) == "headroom",
      f"默认档位 {S.get('server', 'comfy_vram_profile')}")
check("E2", "comfy_vram_profile" in S._ALLOWED["server"], "白名单放行（否则面板存不进）")

sys.path.insert(0, os.path.join(ROOT, "app"))
from app.adapters import comfy_supervisor as CS     # noqa: E402
d, py, args = CS._launch_spec()
_joined = " ".join(args)
check("E3", "--gpu-memory-utilization" not in _joined,
      f"_launch_spec 真实输出不含不存在的参数（{len(args)} 项）")
check("E4", "main.py" in _joined, "原有启动参数未被破坏")

# ---- F /api/system 快照 —— 用 describe 直接核（不打 HTTP，免依赖服务在跑）----
desc = P.describe("headroom", 1.5, COMFY)
check("F1", desc["profile"] == "headroom" and desc["args"][:1] == ["--vram-headroom"],
      f"快照 {desc['label']} → {' '.join(desc['args'])}")
check("F2", len(desc["profiles"]) == 4 and desc["dynamic_vram"] is True,
      "四档齐全且标明本机是 DynamicVRAM")
check("F3", any("重启" in x for x in desc["notes"]), "快照里写明「要点重启 ComfyUI 才生效」")

# ---- G A/B 结论钉进探针（防止后人把 1.5 改回去、或 ComfyUI 升级后行为悄悄变了）----
check("G1", P.DEFAULT_HEADROOM_GB == 0.5,
      f"headroom 默认值 {P.DEFAULT_HEADROOM_GB}（A/B 实测 0.5 有效、1.5 净负）")
check("G2", S.DEFAULTS["server"]["comfy_vram_headroom_gb"] == 0.5,
      "设置项默认值与档位模块一致（两处别写成不一样）")
# 【#429k4】默认档位 auto → headroom（用户拍板）。两处默认值必须一致，
# 否则"设置面板显示 headroom、实际没开"这种事故会静默发生。
check("G6", getattr(P, "DEFAULT_PROFILE", "") == "headroom"
      and S.DEFAULTS["server"]["comfy_vram_profile"] == "headroom",
      f"默认档位 headroom（模块 {getattr(P, 'DEFAULT_PROFILE', '?')} / "
      f"设置 {S.DEFAULTS['server']['comfy_vram_profile']}）——视频链路实测更快且余量翻倍")
_ab = {}
for _t in ("auto_warm", "hr05_warm", "hr15_warm"):
    _p = os.path.join(ROOT, "data", f"_ab429k_{_t}.json")
    if os.path.exists(_p):
        _ab[_t] = json.load(open(_p, encoding="utf-8"))
if len(_ab) == 3:
    _m0 = _ab["auto_warm"]["free_min_gb"]
    _m05 = _ab["hr05_warm"]["free_min_gb"]
    _m15 = _ab["hr15_warm"]["free_min_gb"]
    _s0 = _ab["auto_warm"]["seconds"]
    _s05 = _ab["hr05_warm"]["seconds"]
    check("G3", _m05 > _m0 + 0.2,
          f"0.5G 把最低空闲从 {_m0}G 抬到 {_m05}G（A/B 的主结论）")
    check("G4", _m15 < _m0,
          f"1.5G 反而更低（{_m15}G < {_m0}G）——数值不是越大越好")
    check("G5", (_s05 - _s0) / _s0 < 0.25,
          f"0.5G 的耗时代价 {( _s05 - _s0):+.1f}s（上限 25%，实测约 9%）")
else:
    check("G3", False, "缺 A/B 结果文件，无法复核 headroom 收益")

# ---- H 视频链路与真并行（#429k3）：结论不能靠单图外推，必须由视频实测钉住 ----
_vid = {}
for _t in ("auto_warm", "hr05_warm", "auto_ref2va", "hr05_ref2va",
           "auto_warm_ollama", "hr05_warm_ollama"):
    _p = os.path.join(ROOT, "data", f"_ab429k_video_{_t}.json")
    if os.path.exists(_p):
        _vid[_t] = json.load(open(_p, encoding="utf-8"))
if len(_vid) >= 6:
    check("H1", _vid["auto_warm"]["free_avg_gb"] < 1.2,
          f"视频链路 auto 档平均只剩 {_vid['auto_warm']['free_avg_gb']}G"
          f"（单图是 {_ab.get('auto_warm', {}).get('free_avg_gb')}G）→ 本来就在换页")
    check("H2", _vid["hr05_ref2va"]["free_min_gb"] > _vid["auto_ref2va"]["free_min_gb"] + 0.3,
          f"ref2va 最低空闲 {_vid['auto_ref2va']['free_min_gb']}→"
          f"{_vid['hr05_ref2va']['free_min_gb']}G，headroom 在视频链路上真的抬余量")
    check("H3", _vid["hr05_ref2va"]["seconds"] <= _vid["auto_ref2va"]["seconds"] * 1.05,
          f"ref2va 耗时 {_vid['auto_ref2va']['seconds']}→{_vid['hr05_ref2va']['seconds']}s"
          f"（视频链路上留余量不该变慢；单图那套'慢 35%'不能外推）")
    _o_a = (_vid["auto_warm_ollama"].get("ollama") or {}).get("tok_per_s") or 0
    _o_h = (_vid["hr05_warm_ollama"].get("ollama") or {}).get("tok_per_s") or 0
    check("H4", _o_h > _o_a * 1.2,
          f"并行时 LLM 吞吐 auto {_o_a} vs headroom {_o_h} tok/s → headroom 少挨抢")
    check("H5", _vid["auto_warm_ollama"]["free_min_gb"] < 0.3,
          f"并行把显存压到 {_vid['auto_warm_ollama']['free_min_gb']}G（OOM 边缘）"
          "→ GPU 串行锁是前提，不是优化")
else:
    check("H1", False, "缺视频 A/B 结果文件，无法复核视频链路结论")

# 清理伪造目录
try:
    import shutil
    shutil.rmtree(_bogus, ignore_errors=True)
except Exception:
    pass

print("=" * 70)
for p in passes:
    print("  PASS", p)
for f in fails:
    print("  FAIL", f)
print("=" * 70)
print(f"{len(passes)} passed, {len(fails)} failed ->",
      "ALL PASS" if not fails else "HAS FAILURES")
sys.exit(0 if not fails else 1)
