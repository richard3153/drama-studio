"""Qwen4-35B-A3B 本地可用性探针（只测、不接线路由）。

背景：#396 之后本地 LLM 档位走 `models.yaml` + `llm_router.pick()`。要不要再加一档
30B 级 MoE，取决于两个**硬数字**——decode 速度与内存占用——而不是"能不能跑起来"。
本脚本只做三件事：导入 GGUF 成 ollama 模型 → 跑三道贴近生产的题 → 按判据给 PASS/FAIL。

判据（用户 2026-12-27 口径，代码常量见 CRITERIA）：
  1. decode ≥ 10 tok/s —— 低于这个数，写一集剧本 2000 字要 3 分钟以上，交互上不可用；
  2. 峰值常驻内存 ≤ 总内存 85% —— 超了会被 Windows 换页，速度断崖式掉（n-gram 表也吃内存）；
  3. 三道题里至少 T1/T3 两道 JSON 题合法 —— 结构输出坏掉的模型不能进生产链路。

注意：本脚本**不下载**任何权重。GGUF 需要人工按 docs/llm_local_tiers.md 的 hf-mirror
链接下好，再 `--gguf` 指过去（用户口径：等点头才拉模型）。
跑完会自动 `ollama rm` 清掉临时模型，不留垃圾；`--keep` 可保留。

用法：
  python -m tools.qwen4_probe --gguf D:\\WFMJ\\models\\Qwen4-35B-A3B-Q4_K_M.gguf
  python -m tools.qwen4_probe --gguf ... --num-ctx 8192 --keep
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import llm_bench as B                                    # noqa: E402
import llm_role_eval as E                                # noqa: E402

CRITERIA = {"min_tps": 10.0, "max_mem_frac": 0.85, "need_json_tasks": 2}
PROBE_NAME = "qwen4-probe:temp"


def total_ram_gb() -> float:
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command",
                              "(Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory"],
                             capture_output=True, text=True, timeout=20).stdout.strip()
        return round(float(out) / 1024 ** 3, 1)
    except Exception:
        return 0.0


def _rss_mb() -> float:
    """当前 ollama 推理进程常驻内存（MB）。拿不到就返回 0。"""
    total = 0.0
    for img in ("llama-server.exe", "ollama_llama_server.exe", "ollama.exe"):
        try:
            out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {img}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                parts = [p.strip('"') for p in line.split('","')]
                if len(parts) >= 5 and parts[-1].replace(",", "").replace(" K", "").isdigit():
                    total += float(parts[-1].replace(",", "").replace(" K", "")) / 1024
        except Exception:
            pass
    return round(total, 0)


class MemWatch(threading.Thread):
    """后台每 2s 采一次常驻内存，记录峰值（跑完取 max 而不是取瞬时）。"""

    def __init__(self):
        super().__init__(daemon=True)
        self.peak = 0.0
        self._stop = False

    def run(self):
        while not self._stop:
            self.peak = max(self.peak, _rss_mb())
            time.sleep(2)

    def stop(self):
        self._stop = True


def make_model(gguf: Path, num_ctx: int) -> None:
    mf = gguf.parent / f"{gguf.stem}.Modelfile"
    # 分片 GGUF（-00001-of-000NN）必须 FROM 所在目录，让引擎自己拼齐其余分片；
    # 只指第一片会漏掉 engram 表（Qwen4 的第二片就是 PLE 的 n-gram 表）。
    src = gguf
    if "-00001-of-" in gguf.name:
        src = gguf.parent
    mf.write_text(
        f'FROM "{src}"\n'
        f'PARAMETER num_ctx {num_ctx}\n'
        'PARAMETER temperature 0.4\n'
        'PARAMETER stop "<|im_end|>"\n',
        encoding="utf-8")
    r = subprocess.run(["ollama", "create", PROBE_NAME, "-f", str(mf)],
                       capture_output=True, text=True, timeout=1800)
    if r.returncode != 0:
        raise RuntimeError(f"ollama create 失败：{r.stderr.strip()[:400]}")
    print(f"已导入 {PROBE_NAME}（FROM {gguf.name}）")


def drop_model() -> None:
    subprocess.run(["ollama", "rm", PROBE_NAME], capture_output=True, text=True, timeout=300)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gguf", required=True)
    ap.add_argument("--num-ctx", type=int, default=8192)
    ap.add_argument("--num-predict", type=int, default=1024)
    ap.add_argument("--num-gpu", type=int, default=0,
                    help="默认 0（纯 CPU）：Qwen4 的 PLE/engram 在 8GB 显卡上混合offload 会崩"
                         "（0xc0000005），量产档也是 num_gpu=0")
    ap.add_argument("--keep", action="store_true", help="跑完不删临时模型")
    a = ap.parse_args()
    extra = {"num_gpu": a.num_gpu}

    gguf = Path(a.gguf)
    if not gguf.exists():
        print(f"找不到 GGUF：{gguf}\n（本脚本不下载权重，请先按 hf-mirror 链接手工下好再指过来）")
        sys.exit(2)
    size_gb = round(gguf.stat().st_size / 1024 ** 3, 2)
    ram = total_ram_gb()
    print(f"GGUF {gguf.name} {size_gb} GB / 系统内存 {ram} GB")

    B._free_comfy()
    make_model(gguf, a.num_ctx)
    watch = MemWatch()
    watch.start()
    t0 = time.time()
    try:
        r1 = B._chat(PROBE_NAME, E.T1.format(premise=E.PREMISE), num_ctx=a.num_ctx,
                     num_predict=a.num_predict, temperature=0.4, json_mode=True, timeout=2400,
                     extra_options=extra)
        s1 = E.score_t1(r1["text"])
        print(f"  T1 大纲 {s1['score']:>3} 分 tps={r1['tps']:>6} {s1['note']}")
        r3 = B._chat(PROBE_NAME, E.T3.format(script=E.FALLBACK_SCRIPT), num_ctx=a.num_ctx,
                     num_predict=a.num_predict, temperature=0.4, json_mode=True, timeout=2400,
                     extra_options=extra)
        s3 = E.score_t3(r3["text"])
        print(f"  T3 拆解 {s3['score']:>3} 分 tps={r3['tps']:>6} {s3['note']}")
        r2 = B._chat(PROBE_NAME, E.T2.format(logline="陈默上楼，在四楼发现亮着的显示器放着他自己的监控。"),
                     num_ctx=a.num_ctx, num_predict=a.num_predict, temperature=0.4, timeout=2400,
                     extra_options=extra)
        s2 = E.score_t2(r2["text"])
        print(f"  T2 剧本 {s2['score']:>3} 分 tps={r2['tps']:>6} {s2['note']}")
    finally:
        watch.stop()
        time.sleep(2)
        if not a.keep:
            drop_model()

    tps = min(x["tps"] for x in (r1, r3) if x["tps"]) if r1["tps"] or r3["tps"] else 0.0
    peak_gb = round(watch.peak / 1024, 2)
    json_ok = sum(1 for s in (s1, s3) if s["ok"])
    verdict = {
        "decode_tps_min": tps,
        "tps_pass": tps >= CRITERIA["min_tps"],
        "peak_mem_gb": peak_gb,
        "mem_frac": round(peak_gb / ram, 3) if ram else None,
        "mem_pass": (peak_gb / ram <= CRITERIA["max_mem_frac"]) if ram else None,
        "json_tasks_ok": json_ok,
        "json_pass": json_ok >= CRITERIA["need_json_tasks"],
        "wall_s": round(time.time() - t0, 1),
    }
    verdict["PASS"] = bool(verdict["tps_pass"] and verdict["mem_pass"] and verdict["json_pass"])
    print("\n" + json.dumps(verdict, ensure_ascii=False, indent=1))
    print("\n结论：" + ("可以接档（三判据全过）" if verdict["PASS"]
                      else "不接（至少一条判据不过，按用户口径直接放弃）"))
    out = Path(__file__).resolve().parent.parent / "data" / "qwen4_probe.json"
    out.write_text(json.dumps({"gguf": str(gguf), "size_gb": size_gb, "ram_gb": ram,
                               "ts": time.strftime("%Y-%m-%d %H:%M"), **verdict},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"结果写入 {out}")


if __name__ == "__main__":
    main()