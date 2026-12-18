"""#315 Wan2.2-Fun-5B-Control-Camera 出图驱动：直接打 ComfyUI /prompt，跑完把产物落到 docs/screenshots。

用法（在 D:\\WFMJ\\drama-studio\\backend 下）：
    .venv\\Scripts\\python.exe -X utf8 ..\\tools\\run_wan5b_camera.py --pose "Zoom In" --out 353_wan5b_zoomin.mp4

节点链：
    UNETLoader -> CLIPLoader(umt5 fp8) -> CLIPTextEncode ×2
    VAELoader(wan2.2_vae)
    Wan22FunControlToVideo   48ch latent(/16) + 96ch concat + mask index 48  → 拼出 in_dim 100
    WanCameraEmbedding       24ch 相机嵌入（6 plücker × 4 帧，像素分辨率）
    WanCameraConditioning    把相机嵌入塞进 pos/neg（本仓库插件提供）
    KSampler → VAEDecode → SaveImage / SaveWEBM(可选)
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

COMFY = "http://127.0.0.1:8188"
UNET = "Wan2.2-Fun-5B-Control-Camera.safetensors"
CLIP = "umt5_xxl_fp8_e4m3fn_scaled.safetensors"
VAE = "wan2.2_vae.safetensors"
OUT_DIR = Path(__file__).resolve().parent.parent / "docs" / "screenshots"


def _post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(COMFY + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def _get(path: str) -> dict:
    with urllib.request.urlopen(COMFY + path, timeout=60) as r:
        return json.loads(r.read().decode())


def build(args) -> dict:
    g: dict = {}
    g["1"] = {"class_type": "UNETLoader",
              "inputs": {"unet_name": UNET, "weight_dtype": args.weight_dtype}}
    g["2"] = {"class_type": "CLIPLoader",
              "inputs": {"clip_name": CLIP, "type": "wan", "device": "default"}}
    g["3"] = {"class_type": "VAELoader", "inputs": {"vae_name": VAE}}
    g["4"] = {"class_type": "CLIPTextEncode",
              "inputs": {"text": args.prompt, "clip": ["2", 0]}}
    g["5"] = {"class_type": "CLIPTextEncode",
              "inputs": {"text": args.negative, "clip": ["2", 0]}}

    fun_inputs = {"positive": ["4", 0], "negative": ["5", 0], "vae": ["3", 0],
                  "width": args.width, "height": args.height,
                  "length": args.length, "batch_size": 1}
    if args.start_image:
        g["6a"] = {"class_type": "LoadImage", "inputs": {"image": args.start_image}}
        fun_inputs["start_image"] = ["6a", 0]
    g["6"] = {"class_type": "Wan22FunControlToVideo", "inputs": fun_inputs}

    g["7"] = {"class_type": "WanCameraEmbedding",
              "inputs": {"camera_pose": args.pose, "width": args.width,
                         "height": args.height, "length": args.length,
                         "speed": args.speed, "fx": 0.5, "fy": 0.5, "cx": 0.5, "cy": 0.5}}
    g["8"] = {"class_type": "WanCameraConditioning",
              "inputs": {"positive": ["6", 0], "negative": ["6", 1],
                         "camera_conditions": ["7", 0]}}
    g["9"] = {"class_type": "KSampler",
              "inputs": {"model": ["1", 0], "positive": ["8", 0], "negative": ["8", 1],
                         "latent_image": ["6", 2], "seed": args.seed,
                         "steps": args.steps, "cfg": args.cfg,
                         "sampler_name": args.sampler, "scheduler": args.scheduler,
                         "denoise": 1.0}}
    g["10"] = {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["3", 0]}}
    g["11"] = {"class_type": "SaveImage",
               "inputs": {"images": ["10", 0], "filename_prefix": args.prefix}}
    return g


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pose", default="Zoom In")
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--width", type=int, default=832)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--length", type=int, default=33)
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--cfg", type=float, default=5.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--sampler", default="euler")
    ap.add_argument("--scheduler", default="simple")
    ap.add_argument("--weight-dtype", default="fp8_e4m3fn",
                    choices=["default", "fp8_e4m3fn", "fp8_e4m3fn_fast"])
    ap.add_argument("--start-image", default=None, help="ComfyUI input 目录下的文件名")
    ap.add_argument("--prefix", default="wan5b_cam")
    ap.add_argument("--out", default=None, help="把第一张产物拷贝到这个本地路径")
    ap.add_argument("--timeout", type=int, default=2400)
    ap.add_argument("--comfy", default="http://127.0.0.1:8188",
                    help="ComfyUI 地址；8G 卡建议另起一个 --lowvram 实例走 8189")
    ap.add_argument("--prompt", default="一位穿青色道袍的年轻剑客站在云海山巅，身后长剑悬空轻鸣，"
                                        "衣袂被风吹起，晨光穿过薄雾，电影级画面，高细节")
    ap.add_argument("--negative", default="色调艳丽，过曝，静态，细节模糊不清，字幕，风格，作品，"
                                          "画作，画面，静止，整体发灰，最差质量，低质量，JPEG压缩残留，"
                                          "畸形的肢体，手指融合，静止不动的画面，杂乱的背景")
    args = ap.parse_args()

    global COMFY
    COMFY = args.comfy.rstrip("/")
    if not _get("/system_stats"):
        print("ComfyUI 不在线")
        return 1

    prompt = build(args)
    resp = _post("/prompt", {"prompt": prompt, "client_id": "drama-studio-315"})
    pid = resp.get("prompt_id")
    print(f"提交 prompt_id={pid}", flush=True)
    if not pid:
        print(json.dumps(resp, ensure_ascii=False)[:2000])
        return 1

    t0 = time.time()
    last = None
    while time.time() - t0 < args.timeout:
        time.sleep(5)
        hist = _get(f"/history/{pid}")
        if pid in hist:
            entry = hist[pid]
            status = entry.get("status", {})
            print(f"[{time.time()-t0:.0f}s] status={status.get('status_str')}", flush=True)
            if status.get("status_str") == "error":
                for msg in status.get("messages", []):
                    print(json.dumps(msg, ensure_ascii=False)[:1500])
                return 2
            outs = entry.get("outputs", {})
            files = []
            for node_out in outs.values():
                for im in node_out.get("images", []):
                    files.append(im)
            print(f"完成，用时 {time.time()-t0:.0f}s，产物 {len(files)} 个", flush=True)
            if files:
                f = files[0]
                src = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\output") / f.get("subfolder", "") / f["filename"]
                print(f"ComfyUI 产物：{src}")
                if args.out and src.exists():
                    dst = Path(args.out)
                    if not dst.is_absolute():
                        dst = OUT_DIR / dst
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    print(f"已拷贝到 {dst}")
            return 0
        q = _get("/queue")
        running = len(q.get("queue_running", []))
        pending = len(q.get("queue_pending", []))
        if (running, pending) != last:
            print(f"[{time.time()-t0:.0f}s] running={running} pending={pending}", flush=True)
            last = (running, pending)
    print("超时")
    return 3


if __name__ == "__main__":
    sys.exit(main())