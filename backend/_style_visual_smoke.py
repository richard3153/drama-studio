# -*- coding: utf-8 -*-
"""风格视觉抽检：拿 assemble_scene_prompt 的真实输出，走 ComfyUI 裸 SDXL 出一张场景图。

用途：确定性矩阵（_style_matrix_selftest.py）只能证明"提示词组装对"，
本脚本补上"模型能不能听懂"这一层。同一段场景描述 + 不同风格预设，
出图能看出画种是否真的分开（扁平矢量 vs 炭笔 vs 油画 vs 写实）。

产物：docs/screenshots/style_matrix/<key>.png

用法：python _style_visual_smoke.py flat_vector charcoal photoreal shonen
"""
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

from app.style_presets import assemble_scene_prompt
from app.style_vocab import style_vocab_negative

COMFY = "http://127.0.0.1:8188"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots" / "style_matrix"
WF = json.loads((Path(__file__).resolve().parent / "workflows" / "scene_sdxl.json").read_text("utf-8"))

SLOTS = {
    "space": "night bus stop, wet asphalt, glass shelter, empty bench",
    "era": "contemporary city",
    "elements": "flickering streetlight, distant tail lights",
    "light": "cold streetlight from above",
}
BASE_NEG = ("nsfw, lowres, bad anatomy, bad hands, text, watermark, signature, "
            "jpeg artifacts, worst quality, blurry, deformed")


def post(url: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read().decode())


def run_one(key: str, seed: int = 777) -> Path | None:
    pos = assemble_scene_prompt(SLOTS, key)
    neg = ", ".join(x for x in (style_vocab_negative(key), BASE_NEG) if x)
    wf = json.loads(json.dumps(WF))
    wf["2"]["inputs"]["text"] = pos
    wf["3"]["inputs"]["text"] = neg
    wf["5"]["inputs"]["seed"] = seed
    wf["7"]["inputs"]["filename_prefix"] = f"drama_studio/style_matrix_{key}"

    pid = post(f"{COMFY}/prompt", {"prompt": wf})["prompt_id"]
    t0 = time.time()
    img = None
    while time.time() - t0 < 300:
        h = get(f"{COMFY}/history/{pid}")
        if pid in h:
            st = h[pid].get("status", {})
            if st.get("completed"):
                for node in h[pid]["outputs"].values():
                    for im in node.get("images", []):
                        img = im
                break
            if st.get("status_str") == "error":
                print(f"  ✗ {key} 执行报错：{st}")
                return None
        time.sleep(1.5)
    if not img:
        print(f"  ✗ {key} 超时（{time.time() - t0:.0f}s）")
        return None

    q = urllib.parse.urlencode({"filename": img["filename"],
                                "subfolder": img.get("subfolder", ""),
                                "type": img.get("type", "output")})
    with urllib.request.urlopen(f"{COMFY}/view?{q}", timeout=60) as r:
        data = r.read()
    OUT.mkdir(parents=True, exist_ok=True)
    dst = OUT / f"{key}.png"
    dst.write_bytes(data)
    print(f"  ✓ {key:16s} {time.time() - t0:4.0f}s  {len(data) // 1024}KB  → {dst.name}")
    return dst


def main() -> int:
    keys = sys.argv[1:] or ["flat_vector", "charcoal", "photoreal", "shonen"]
    print(f"视觉抽检 {len(keys)} 个风格（场景描述一致，只换风格预设）\n")
    ok = 0
    for k in keys:
        if run_one(k):
            ok += 1
    print(f"\n完成 {ok}/{len(keys)}")
    return 0 if ok == len(keys) else 1


if __name__ == "__main__":
    sys.exit(main())