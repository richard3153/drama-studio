# -*- coding: utf-8 -*-
"""#429k A/B：`--vram-headroom` 到底有没有用（实测，不靠文档推断）。

做法：同一台 ComfyUI、同一张图、同一套采样参数，只换启动档位，量三件事——
  1) 一张图跑多久（端到端秒数）；
  2) 采样期间 vram_free 的最低点（决定"会不会把 Ollama/系统挤到换页"）；
  3) 跑完之后 ComfyUI 自己让出多少（headroom 档应当一直留着那段余量）。

用法：
  python _ab429k_vram.py run auto            # 在当前进程上跑一次基准
  python _ab429k_vram.py run headroom0.5     # 把档位切到 headroom 0.5G 并重启 ComfyUI 后再跑
  python _ab429k_vram.py compare             # 把目录下所有 _ab429k_*.json 排成一张表

## 两条必须说清的口径（#429k 实测踩出来的）

1. **cold / warm 要分开记。** ComfyUI 进程重启后的第一次执行要背着 CUDA 上下文、
   cuDNN 算法选择、权重首次落盘这些一次性开销，同一档位能比第二次慢一倍
   （auto 档实测 39.4s vs 19.0s）。跨档位比冷态会把"档位差异"和"首次执行"
   混在一起。所以每档至少跑两次，只用 **warm** 那次数值下结论。
2. **结果文件自带档位元数据。** 通过 `GET /api/settings` 读当前 `comfy_vram.profile`
   与 `headroom_gb` 一起写进 JSON，避免"文件名写着 headroom 但其实是 auto 进程"。
"""
import glob
import json
import os
import statistics
import sys
import time

import httpx

COMFY = os.getenv("DRAMA_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
BACKEND = os.getenv("DRAMA_BACKEND_URL", "http://127.0.0.1:8766").rstrip("/")
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
CKPT = "RealVisXL_V5.0_fp16.safetensors"     # 本机已在位，SDXL 档，8G 卡上负担接近真实首帧
W, H, STEPS = 832, 1216, 20                  # 与 drama-studio 竖屏首帧同一档尺寸
SEED = 20270102
SAMPLE_S = 0.4                               # 显存采样间隔
PROMPT = ("a young woman standing in a rainy alley at night, cinematic lighting, "
          "35mm film still, shallow depth of field, detailed skin texture")

# 最简 SDXL 文生图（不含任何自定义节点，排除节点差异带来的噪声）
GRAPH = {
    "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": CKPT}},
    "2": {"class_type": "CLIPTextEncode",
          "inputs": {"text": PROMPT, "clip": ["1", 1]}},
    "3": {"class_type": "CLIPTextEncode",
          "inputs": {"text": "blurry, low quality, watermark, text, extra fingers",
                     "clip": ["1", 1]}},
    "4": {"class_type": "EmptyLatentImage",
          "inputs": {"width": W, "height": H, "batch_size": 1}},
    "5": {"class_type": "KSampler",
          "inputs": {"seed": SEED, "steps": STEPS, "cfg": 6.0,
                     "sampler_name": "dpmpp_2m", "scheduler": "karras",
                     "denoise": 1.0, "model": ["1", 0],
                     "positive": ["2", 0], "negative": ["3", 0],
                     "latent_image": ["4", 0]}},
    "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
    "7": {"class_type": "SaveImage",
          "inputs": {"filename_prefix": "_ab429k", "images": ["6", 0]}},
}


def vram() -> dict:
    with httpx.Client(timeout=6) as c:
        d = c.get(f"{COMFY}/system_stats").json()["devices"][0]
    return {"free_gb": d["vram_free"] / 1024 ** 3,
            "total_gb": d["vram_total"] / 1024 ** 3}


def live_profile() -> dict:
    """当前 ComfyUI 进程对应的档位（从后端设置读，读不到就留空，不编造）。"""
    try:
        with httpx.Client(timeout=8) as c:
            s = c.get(f"{BACKEND}/api/settings").json()
        cv = s.get("comfy_vram") or {}
        return {"profile": cv.get("profile"), "headroom_gb": cv.get("headroom_gb"),
                "launch_args": cv.get("args") or []}
    except Exception:
        return {"profile": None, "headroom_gb": None, "launch_args": []}


def wait_ready(limit_s: float = 900.0) -> bool:
    """等 ComfyUI 能真正回包（冷启动 7~14 分钟，宁可等也不误判）。"""
    t0 = time.time()
    while time.time() - t0 < limit_s:
        try:
            vram()
            return True
        except Exception:
            time.sleep(5)
    return False


def clear_queue() -> None:
    """清掉历史的待办，保证 A/B 只量一次单图。"""
    try:
        with httpx.Client(timeout=8) as c:
            c.post(f"{COMFY}/queue", json={"clear": True})
            c.post(f"{COMFY}/free", json={"unload_models": True, "free_memory": True})
    except Exception:
        pass


def run_once(tag: str) -> dict:
    clear_queue()
    base = vram()                      # 提交前的空闲显存（上一轮是否残留会影响这一项）
    free_base = base["free_gb"]
    prof = live_profile()
    t0 = time.time()
    with httpx.Client(timeout=30) as c:
        r = c.post(f"{COMFY}/prompt", json={"prompt": GRAPH})
        if r.status_code != 200:
            raise SystemExit(f"提交失败 {r.status_code}: {r.text[:400]}")
        pid = r.json()["prompt_id"]
    samples, first_done, last_node = [], None, ""
    with httpx.Client(timeout=8) as c:
        while time.time() - t0 < 1800:
            try:
                samples.append(vram()["free_gb"])
            except Exception:
                samples.append(None)
            h = c.get(f"{COMFY}/history/{pid}").json()
            if h and pid in h:
                st = h[pid].get("status") or {}
                if st.get("completed") or st.get("status_str") == "success":
                    first_done = time.time() - t0
                    msgs = st.get("messages") or []
                    last_node = ",".join(m[0] for m in msgs if m)[-120:]
                    break
                if st.get("status_str") == "error":
                    raise SystemExit(f"任务报错：{json.dumps(st)[:500]}")
            time.sleep(SAMPLE_S)
    if first_done is None:
        raise SystemExit("1800s 未完成，放弃")
    time.sleep(3)                      # 让 ComfyUI 完成收尾（可能触发一次卸载）
    after = vram()
    clean = [s for s in samples if s is not None]
    res = {
        "tag": tag,
        "profile": prof["profile"],
        "headroom_gb": prof["headroom_gb"],
        "launch_args": prof["launch_args"],
        "ckpt": CKPT, "size": [W, H], "steps": STEPS, "seed": SEED,
        "free_before_gb": round(free_base, 2),
        "total_gb": round(base["total_gb"], 2),
        "seconds": round(first_done, 1),
        "free_min_gb": round(min(clean), 2) if clean else None,
        "free_avg_gb": round(statistics.mean(clean), 2) if clean else None,
        "free_after_gb": round(after["free_gb"], 2),
        "samples": len(clean),
        "nodes": last_node,
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    p = os.path.join(OUT_DIR, f"_ab429k_{tag}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print(f"\n已写入 {p}")
    return res


def _load_all() -> list[dict]:
    rows = []
    for p in sorted(glob.glob(os.path.join(OUT_DIR, "_ab429k_*.json"))):
        try:
            rows.append(json.load(open(p, encoding="utf-8")))
        except Exception:
            pass
    return rows


def compare() -> None:
    rows = _load_all()
    if len(rows) < 2:
        print("还缺结果：目录下至少要有两份 _ab429k_*.json")
        return
    def _hdr(r):
        hr = f" {r['headroom_gb']}G" if r.get("headroom_gb") else ""
        return f"{r['tag']}{hr}"

    names = [_hdr(r) for r in rows]
    cols = [26] + [17] * len(rows)
    line = "=" * sum(cols)
    print(line)
    print(f"{'指标':<20}" + "".join(f"{n[:16]:>16}" for n in names))
    print("-" * sum(cols))

    def row(name, key, unit="", fmt="{:.2f}"):
        vals = [r.get(key) for r in rows]
        cells = []
        for i, v in enumerate(vals):
            if v is None:
                cells.append("—")
                continue
            s = fmt.format(v) + unit
            if i and vals[0] is not None:
                d = v - vals[0]
                pct = (d / vals[0] * 100) if vals[0] else 0
                s += f" ({'+' if d >= 0 else ''}{pct:.0f}%)"
            cells.append(s)
        print(f"{name:<20}" + "".join(f"{c:>16}" for c in cells))

    row("单图耗时", "seconds", "s")
    row("采样期最低空闲显存", "free_min_gb", "G")
    row("采样期平均空闲显存", "free_avg_gb", "G")
    row("跑完之后空闲显存", "free_after_gb", "G")
    row("提交前空闲显存", "free_before_gb", "G")
    print(line)
    for r in rows:
        print(f"  · {r['tag']}: {r['measured_at']}  采样点 {r.get('samples')}  "
              f"启动参数 {' '.join(r.get('launch_args') or []) or '（无）'}")
    print("读法：余量列（右侧）是相对第一行的变化。只比 warm（同进程第二次及以后）那几份；")
    print("      冷态那份含 CUDA 上下文/首次落盘的一次性开销，不能拿来判定档位好坏。")


if __name__ == "__main__":
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "").strip().lower()
    if cmd == "compare":
        compare()
    elif cmd in ("run", "auto", "headroom"):
        label = (sys.argv[2] if len(sys.argv) > 2 else "auto").strip() if cmd == "run" else cmd
        if not wait_ready():
            raise SystemExit("ComfyUI 900s 内没就绪")
        run_once(label)
    else:
        print(__doc__)
