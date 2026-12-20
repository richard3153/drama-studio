import json
import sys
import time
import urllib.request

NAMES = [
    "Outline Armchair", "IKEA Perjohan Stool", "Rheem Performance 30 Gallon Gas Water Heater",
    "IKEA Dimpa Recycling Bag", "Bathroom Sink", "Double Bed", "Washing Machine",
    "Toilet", "Bookshelf", "Dining Table", "Street Light", "Traffic Cone",
    "Basketball", "Refrigerator", "Kitchen Sink", "Bar Stool", "Coffee Table",
    "Shower Stall", "Water Bottle", "Mailbox", "Fire Hydrant", "Parking Space",
    "Ladder", "Wheelchair",
]

PROMPT = (
    "把下面英文物品名逐条翻译成简洁的中文名词（不超过 12 个字，不要解释、不要品牌型号，"
    "只保留物品类型和关键限定词）。严格输出 JSON 对象，键是原英文名，值是中文名。\n"
    + json.dumps(NAMES, ensure_ascii=False)
)


def call(model: str, prompt: str) -> str:
    body = json.dumps({
        "model": model, "prompt": prompt, "stream": False,
        "options": {"temperature": 0, "num_predict": 1200},
    }).encode()
    req = urllib.request.Request("http://127.0.0.1:11434/api/generate", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode())["response"]


for model in sys.argv[1:] or ["qwen3:8b"]:
    t0 = time.time()
    out = call(model, PROMPT)
    print(f"=== {model}  {time.time()-t0:.1f}s")
    print(out[:1600])