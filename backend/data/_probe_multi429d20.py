"""#429d 干净 20 步基线：关掉蒸馏开关 + yaml 回 20步/2.5，同镜同 seed 再出一张。

上一次用"删 lora_weight"来求得 20 步是**无效改法**：`_distill_of()` 在 lora_weight 缺失时
会落到 family 内置默认 `_DISTILL_DEFAULTS`（qwen_image_edit → 4 步），LoRA 又挂回去了，
实测耗时 54.5s 与 4 步一致。真正的开关是 settings `accel.image_distill_lora`。

用法：python _probe_multi429d20.py
"""
import io
import sqlite3
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
YAML = ROOT / "backend" / "data" / "models.yaml"
DB = ROOT / "backend" / "data" / "drama_studio.sqlite3"
API = "http://127.0.0.1:8766/api"

SHOT = 585
SEED = 429785
OLD = "    steps: 4\n    cfg: 1.0"
NEW = "    steps: 20\n    cfg: 2.5"


def main() -> None:
    bak = YAML.read_text(encoding="utf-8")
    assert OLD in bak, "models.yaml 里没找到 4步/1.0 段，先核对"
    try:
        with httpx.Client(timeout=30) as c:
            c.put(f"{API}/settings", json={"accel": {"image_distill_lora": False}})
            print("已关 accel.image_distill_lora", flush=True)
            YAML.write_text(bak.replace(OLD, NEW, 1), encoding="utf-8", newline="\n")
            r = c.post(f"{API}/shots/{SHOT}/frame", json={"frame_type": "first", "seed": SEED})
            r.raise_for_status()
            tid = r.json()["task_id"]
            print(f"task {tid} 已排队", flush=True)
            t0 = time.time()
            st = ""
            for _ in range(200):
                time.sleep(6)
                st = c.get(f"{API}/tasks/{tid}").json().get("status")
                if st in ("done", "failed", "error", "cancelled"):
                    break
            print(f"task {tid} -> {st}  {time.time()-t0:.0f}s", flush=True)
    finally:
        YAML.write_text(bak, encoding="utf-8", newline="\n")
        with httpx.Client(timeout=30) as c:
            c.put(f"{API}/settings", json={"accel": {"image_distill_lora": True}})
        print("yaml 与开关均已还原", flush=True)
    with sqlite3.connect(DB) as con:
        p = con.execute("select first_frame_path from shots where id=?", (SHOT,)).fetchone()[0]
    print("RESULT 20step =", p)


if __name__ == "__main__":
    main()
