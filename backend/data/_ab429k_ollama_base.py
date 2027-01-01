# -*- coding: utf-8 -*-
"""#429k2：本地 LLM 单独跑（无 ComfyUI 抢卡）的吞吐基线。

用途只有一个——给"视频 + LLM 真并行"那一行数据当参照物。口径与
`_ab429k_video.py` 里的 `OllamaProbe` 完全一致（同 prompt、同 num_predict、
同 keep_alive、客户端侧计时），否则两个数字不可比。

先后测两个状态：
  1) 空载：先把 ComfyUI 的模型 /free 掉；
  2) 驻留：只留 ComfyUI 自己占的那点（不重置），看残留对 LLM 的影响。
"""
import json
import sys
import time

import httpx

COMFY = "http://127.0.0.1:8188"
OLLAMA = "http://127.0.0.1:11434"
MODEL = sys.argv[1] if len(sys.argv) > 1 else "gemma4:e4b"
N = 400


def one() -> dict:
    t0 = time.time()
    tokens = 0
    err = ""
    try:
        with httpx.Client(timeout=600) as c:
            with c.stream("POST", f"{OLLAMA}/api/generate",
                          json={"model": MODEL, "prompt":
                                "用中文写一段 400 字的武侠场景描写，不要标题，不要解释。",
                                "stream": True, "keep_alive": "2m",
                                "options": {"num_predict": N}}) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if not line:
                        continue
                    try:
                        d = json.loads(line)
                    except Exception:
                        continue
                    tokens = d.get("eval_count") or tokens
                    if d.get("done"):
                        break
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    el = time.time() - t0
    return {"state": None, "seconds": round(el, 1), "tokens": tokens,
            "tok_per_s": round(tokens / el, 2) if el and tokens else None, "error": err}


def free_comfy() -> None:
    try:
        with httpx.Client(timeout=15) as c:
            c.post(f"{COMFY}/free", json={"unload_models": True, "free_memory": True})
    except Exception:
        pass


if __name__ == "__main__":
    free_comfy()
    time.sleep(4)
    a = one()
    a["state"] = "空载（ComfyUI 模型已卸载）"
    print(json.dumps(a, ensure_ascii=False, indent=1))
    b = one()
    b["state"] = "连续第二次（LLM 自己已驻留）"
    print(json.dumps(b, ensure_ascii=False, indent=1))
    with open("_ab429k_ollama_base.json", "w", encoding="utf-8") as f:
        json.dump({"model": MODEL, "runs": [a, b]}, f, ensure_ascii=False, indent=1)
