"""#429 首帧出图提速探针：同一张脸参考 + 同一提示词，只换"模型档/步数/NAG/分辨率"。

背景（都是实测取证，不是猜测）：
- ComfyUI 日志：`Model QwenImage prepared for dynamic VRAM loading. 19483MB Staged`
  —— 生产首帧档用的是 `qwen_image_edit_2511_fp8_e4m3fn`（19.5GB），本机显存只有 8GB，
  必须靠 dynamic VRAM loading（每步把权重从内存搬进显存），这是"单张二十分钟"的根因。
- 工作流 `face_lock_qwen.json` 默认 `steps=25`，且 `NAGuidance(nag_scale=4.0)` 挂在 model 上，
  每一步额外多一次条件前向。
- 现成可用的加速件：`loras/Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors`（25 步 → 4 步）。

档位（A 是生产现状，作为基准）：
  A 现状        : fp8 edit 2511 + steps 25 + NAG on  + 848
  B 4步LoRA     : A + Lightning 4 步 LoRA，steps 4
  C 4步无NAG    : B 去掉 NAG
  D 4步无NAG 768: C 降到 768（只看分辨率对耗时的影响）

用法（ComfyUI 需已在 8188 运行）：
    python backend/data/_probe_qwen_speed.py A B C D
    python backend/data/_probe_qwen_speed.py B C D --timeout 900
"""
import sys
import os
import json
import time
import copy
import urllib.request

API = "http://127.0.0.1:8188"
WF = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "workflows", "face_lock_qwen.json")

UNET = "qwen_image_edit_2511_fp8_e4m3fn.safetensors"
CLIP = "qwen_2.5_vl_7b_fp8_scaled.safetensors"
VAE = "qwen_image_vae.safetensors"
LORA4 = "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"

PROMPT = ("cinematic game CG still, young xianxia cultivator in mist-blue robe, "
          "close-up on his face, looking toward frame left, the person he is talking to "
          "is off-frame on the left, eyes level, not looking at the camera, "
          "soft rim light, shallow depth of field, highly detailed")
NEG = "blurry, low quality, extra limbs, deformed face, text, watermark"

CASES = {
    "A": dict(unet=UNET, steps=25, nag=True, lora=None, res=848),
    "B": dict(unet=UNET, steps=4, nag=True, lora=LORA4, res=848),
    "C": dict(unet=UNET, steps=4, nag=False, lora=LORA4, res=848),
    "D": dict(unet=UNET, steps=4, nag=False, lora=LORA4, res=768),
    # E/F：分别在"生产 25 步无 LoRA"和"4 步有 LoRA"下只把分辨率降到 768，
    # 用来隔离"是分辨率还是步数/LoRA 决定耗时"。
    "E": dict(unet=UNET, steps=25, nag=True, lora=None, res=768),
    "F": dict(unet=UNET, steps=4, nag=True, lora=LORA4, res=768),
    # G/H：继续下探分辨率，确认 768 是否已在"便宜区"平台段。
    "G": dict(unet=UNET, steps=4, nag=False, lora=LORA4, res=704),
    "H": dict(unet=UNET, steps=4, nag=False, lora=LORA4, res=640),
}


def build(cfg, seed=20270101):
    w = copy.deepcopy(json.load(open(WF, encoding="utf-8")))
    w["1"]["inputs"]["unet_name"] = cfg["unet"]
    w["2"]["inputs"]["clip_name"] = CLIP
    w["3"]["inputs"]["vae_name"] = VAE
    w["4"]["inputs"]["prompt"] = PROMPT
    w["4"]["inputs"]["negative_prompt"] = NEG
    w["20"]["inputs"]["image"] = "probe_face_ref.png"
    w["9"]["inputs"]["image"] = "probe_init.png"
    w["10"]["inputs"]["width"] = cfg["res"]
    w["10"]["inputs"]["height"] = cfg["res"]
    w["5"]["inputs"]["steps"] = cfg["steps"]
    w["5"]["inputs"]["seed"] = seed
    w["5"]["inputs"]["denoise"] = 0.7
    model_src = ["1", 0]
    if cfg["lora"]:
        w["30"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": ["1", 0], "lora_name": cfg["lora"],
                              "strength_model": 1.0}}
        model_src = ["30", 0]
    if cfg["nag"]:
        w["12"]["inputs"]["model"] = model_src
        w["5"]["inputs"]["model"] = ["12", 0]
    else:
        w["5"]["inputs"]["model"] = model_src
        w.pop("12", None)
    w["7"]["inputs"]["filename_prefix"] = f"probe_qwen/{cfg.get('tag', 'x')}"
    return w


def post(api, path, obj):
    data = json.dumps(obj).encode()
    req = urllib.request.Request(api + path, data=data,
                                headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


def get(api, path, timeout=20):
    with urllib.request.urlopen(api + path, timeout=timeout) as r:
        return json.loads(r.read())


def run_case(tag, cfg, timeout=900):
    cfg = dict(cfg, tag=tag)
    wf = build(cfg)
    print(f"\n===== {tag} unet={cfg['unet'].split('/')[-1]} steps={cfg['steps']} "
          f"nag={cfg['nag']} lora={'yes' if cfg['lora'] else 'no'} res={cfg['res']} =====", flush=True)
    t0 = time.time()
    pid = post(API, "/prompt", {"prompt": wf, "client_id": "probe429"})["prompt_id"]
    status = "timeout"
    out = []
    while True:
        time.sleep(4)
        el = time.time() - t0
        try:
            h = get(API, f"/history/{pid}")
        except Exception:
            h = {}
        if pid in h:
            e = h[pid]
            st = e.get("status") or {}
            if st.get("completed") or st.get("status_str") == "error":
                status = "done" if st.get("completed") else "error"
                for node_out in (e.get("outputs") or {}).values():
                    for im in node_out.get("images", []) or []:
                        out.append(im.get("filename", ""))
                if status == "error":
                    print(json.dumps(st.get("messages"), ensure_ascii=False)[-600:], flush=True)
                break
        if el > timeout:
            try:
                post(API, "/interrupt", {})
            except Exception:
                pass
            break
        if int(el) % 60 < 4:
            print(f"  ...{int(el)}s", flush=True)
    el = time.time() - t0
    print(f"  -> {status}  {el:.1f}s  {out}", flush=True)
    return dict(tag=tag, status=status, sec=round(el, 1), files=out, **{
        k: cfg[k] for k in ("steps", "nag", "res")}, lora=bool(cfg["lora"]))


def main(argv):
    timeout = 900
    if "--timeout" in argv:
        i = argv.index("--timeout")
        timeout = int(argv[i + 1])
    tags = [a for a in argv if a in CASES] or list(CASES)
    rows = []
    for t in tags:
        rows.append(run_case(t, CASES[t], timeout=timeout))
    print("\n\n===== 汇总 =====")
    print(f"{'档':<2} {'步数':>4} {'NAG':>4} {'LoRA':>5} {'分辨率':>6} {'耗时(s)':>9} {'状态':>8}")
    for r in rows:
        print(f"{r['tag']:<2} {r['steps']:>4} {str(r['nag']):>4} {str(r['lora']):>5} "
              f"{r['res']:>6} {r['sec']:>9.1f} {r['status']:>8}")
    print(json.dumps(rows, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
