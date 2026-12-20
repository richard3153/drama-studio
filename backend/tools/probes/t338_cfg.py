"""把 char_qwen_img2img.json 的 KSampler.cfg 从 1.0 抬到 2.5（与首帧模板对齐）。"""
import json
from pathlib import Path

p = Path(r"D:\WFMJ\drama-studio\backend\workflows\char_qwen_img2img.json")
d = json.loads(p.read_text(encoding="utf-8"))
n = 0
for k, v in d.items():
    if v.get("class_type") in ("KSampler", "KSamplerAdvanced"):
        ins = v.setdefault("inputs", {})
        if "cfg" in ins and float(ins["cfg"]) == 1.0:
            ins["cfg"] = 2.5
            n += 1
            print(f"  node {k}: cfg 1.0 → 2.5")
p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
print("改动节点数", n)

# 复核
d2 = json.loads(p.read_text(encoding="utf-8"))
for k, v in d2.items():
    if v.get("class_type") in ("KSampler", "KSamplerAdvanced"):
        print(f"  复核 {k} cfg = {v['inputs'].get('cfg')}")