"""#429d 多人镜验手 A/B：同一镜、同一 seed，跑 4 / 8 / 20 步三档，比手指。

背景：#429c 把首帧主力通道（2511 编辑档）压到 4 步 37s。用户要求先抽 3~5 个多人镜
验手指。肉眼复查发现 s1（林霄+弟子，双手合十）垂手那只有明显粘连/缺指，而 hand_qc
给了 ok=True。所以需要严格 A/B：同镜同 seed，只换采样步数，看手部质量的代价曲线。

用法：
    python _probe_multi429d.py            # 跑 steps 8 与 20 两档（4 步用现产物）
    python _probe_multi429d.py 8          # 只跑 8 步
    python _probe_multi429d.py 20         # 只跑 20 步（去掉蒸馏 LoRA，cfg 2.5）

约束：脚本自己备份/还原 models.yaml；中途异常也会还原（finally）。
"""
import io
import re
import sqlite3
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
YAML = ROOT / "backend" / "data" / "models.yaml"
DB = ROOT / "backend" / "data" / "drama_studio.sqlite3"
API = "http://127.0.0.1:8766/api"

SHOT = 585          # P47 ep2 s1 林霄+弟子（双手合十 + 一只垂手）
SEED = 429785       # 4 步产物的 seed（任务 342 用的 429200+585）
LORA_LINE = "    lora_weight: Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"
STEPS_LINE = "    steps: 4\n    cfg: 1.0"


def read_yaml() -> str:
    return io.open(YAML, encoding="utf-8").read()


def write_yaml(s: str) -> None:
    io.open(YAML, "w", encoding="utf-8", newline="\n").write(s)


def set_tier(src: str, steps: int, cfg: float, keep_lora: bool) -> str:
    """把 2511 档改成指定的 steps/cfg（keep_lora=False 时摘掉 lora_weight 行）。"""
    out = src.replace(STEPS_LINE, f"    steps: {steps}\n    cfg: {cfg}", 1)
    if not keep_lora:
        out = out.replace(LORA_LINE + "\n", "", 1)
    else:
        out = out.replace(LORA_LINE + "\n", "", 1).replace(
            f"    steps: {steps}", LORA_LINE + f"\n    steps: {steps}", 1)
    return out


def run_once(tag: str) -> Path | None:
    with httpx.Client(timeout=30) as c:
        r = c.post(f"{API}/shots/{SHOT}/frame", json={"frame_type": "first", "seed": SEED})
        r.raise_for_status()
        tid = r.json()["task_id"]
    print(f"[{tag}] task {tid} 已排队（seed {SEED}）", flush=True)
    t0 = time.time()
    for _ in range(240):
        time.sleep(5)
        with httpx.Client(timeout=15) as c:
            t = c.get(f"{API}/tasks/{tid}").json()
        st = t.get("status")
        if st in ("done", "failed", "error", "cancelled"):
            print(f"[{tag}] {st}  {time.time()-t0:.0f}s  {t.get('message') or t.get('error') or ''}", flush=True)
            break
    else:
        print(f"[{tag}] 超时", flush=True)
        return None
    with sqlite3.connect(DB) as con:
        row = con.execute("select first_frame_path from shots where id=?", (SHOT,)).fetchone()
    return Path(row[0]) if row and row[0] else None


def main() -> None:
    want = sys.argv[1:] or ["8", "20"]
    bak = read_yaml()
    (ROOT / "backend" / "data" / "models.yaml.bak429d").write_text(bak, encoding="utf-8")
    got = {}
    try:
        for flag in want:
            if flag == "8":
                write_yaml(set_tier(bak, 8, 1.0, True))
                p = run_once("8步+Lightning")
            elif flag == "20":
                write_yaml(set_tier(bak, 20, 2.5, False))
                p = run_once("20步基线")
            else:
                print("未知档", flag)
                continue
            got[flag] = str(p) if p else "(无)"
            print(f"[{flag}] 产物 -> {got[flag]}", flush=True)
    finally:
        write_yaml(bak)
        print("models.yaml 已还原", flush=True)
    for k, v in got.items():
        print(f"RESULT {k} = {v}")


if __name__ == "__main__":
    main()
