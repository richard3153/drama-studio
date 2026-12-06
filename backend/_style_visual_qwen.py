# -*- coding: utf-8 -*-
"""真实底模视觉抽检：Qwen-Image（业务默认图片通道），跑场景设计图。

与 _style_visual_smoke.py（SDXL 裸跑）的区别：那个通道的底模是 AnythingXL，
对"场景设计图版式"的响应就是多格拼贴，容易把版式问题误判成风格串味。
本脚本走真实底模 + 真实 design_sheet 版式，产物才代表用户看到的图。

用法：python _style_visual_qwen.py flat_vector shonen photoreal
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
WF = json.loads((Path(__file__).resolve().parent / "workflows" / "char_portrait_qwen.json").read_text("utf-8"))

SLOTS = {
    "space": "night bus stop, wet asphalt, glass shelter, empty bench",
    "era": "contemporary city",
    "elements": "flickering streetlight, distant tail lights",
    "light": "cold streetlight from above",
}
BASE_NEG = ("nsfw, lowres, text, watermark, jpeg artifacts, worst quality, "
            "blurry, deformed")


def post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read())


def run_one(key: str, seed: int = 777, wide: bool = True) -> bool:
    pos = assemble_scene_prompt(SLOTS, key)
    neg = ", ".join(x for x in (style_vocab_negative(key), BASE_NEG) if x)
    wf = json.loads(json.dumps(WF))
    wf["4"]["inputs"]["prompt"] = pos
    wf["4"]["inputs"]["negative_prompt"] = neg
    wf["5"]["inputs"]["seed"] = seed
    if wide:
        wf["8"]["inputs"]["width"], wf["8"]["inputs"]["height"] = 1216, 832
    wf["7"]["inputs"]["filename_prefix"] = f"drama_studio/qwen_style_{key}"

    pid = post(f"{COMFY}/prompt", {"prompt": wf})["prompt_id"]
    t0 = time.time()
    img = None
    while time.time() - t0 < 400:
        h = json.loads(urllib.request.urlopen(f"{COMFY}/history/{pid}", timeout=20).read())
        if pid in h:
            st = h[pid].get("status", {})
            if st.get("completed"):
                for n in h[pid]["outputs"].values():
                    for im in n.get("images", []):
                        img = im
                break
            if st.get("status_str") == "error":
                print(f"  ✗ {key} 报错：{st.get('messages')}")
                return False
        time.sleep(2)
    if not img:
        print(f"  ✗ {key} 超时 {time.time() - t0:.0f}s")
        return False
    q = urllib.parse.urlencode({"filename": img["filename"],
                                "subfolder": img.get("subfolder", ""),
                                "type": img.get("type", "output")})
    data = urllib.request.urlopen(f"{COMFY}/view?{q}", timeout=90).read()
    OUT.mkdir(parents=True, exist_ok=True)
    dst = OUT / f"qwen_{key}.png"
    dst.write_bytes(data)
    print(f"  ✓ {key:16s} {time.time() - t0:4.0f}s  {len(data) // 1024}KB  → {dst.name}")
    return True


def main() -> int:
    keys = sys.argv[1:] or ["flat_vector", "shonen", "photoreal"]
    print(f"Qwen-Image 真实底模抽检 {len(keys)} 个风格（场景设计图版式）\n")
    ok = sum(1 for k in keys if run_one(k))
    print(f"\n完成 {ok}/{len(keys)}")
    return 0 if ok == len(keys) else 1


if __name__ == "__main__":
    sys.exit(main())