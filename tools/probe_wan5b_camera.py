"""#315 5B 相机档探针：不启服务，直接在 ComfyUI 的 python 里加载权重并计时前向。

为什么需要它：ComfyUI 服务端跑起来后 stdout/stderr 都停在启动横幅，没有任何进度行，
分不清"在慢慢采样"还是"卡死在某个算子"。这里把链路拆成可观测的几段：

  1) 权重加载 + 判定到的类/形状（相机适配器入口必须是 24 通道 / unshuffle 16）
  2) 相机适配器、patch_embedding 各自单算计时 + 形状是否严格一致
  3) 整网一次前向（单条 CFG）的秒数 —— 这是"能不能落地"的唯一硬指标

用法：
    & "D:\\Comfy-Desktop\\ComfyUI-Installs\\ComfyUI\\ComfyUI\\.venv\\Scripts\\python.exe" ^
      -X utf8 tools\\probe_wan5b_camera.py --dtype fp8 --height 480 --width 832 --length 33
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

COMFY_ROOT = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI")
sys.path.insert(0, str(COMFY_ROOT))
sys.path.insert(0, str(COMFY_ROOT / "custom_nodes"))

import torch  # noqa: E402

import comfy.model_management  # noqa: E402
import comfy.sd  # noqa: E402

import wan_fun_camera_profile as profile  # noqa: E402  注册 5B 相机档

UNET = COMFY_ROOT / "models" / "diffusion_models" / "Wan2.2-Fun-5B-Control-Camera.safetensors"

DTYPES = {
    "fp16": torch.float16,
    "bf16": torch.bfloat16,
    "fp8": torch.float8_e4m3fn,
    "fp8_fast": torch.float8_e4m3fn,   # 与 fp8 同存储，差别在 ComfyUI 是否开 fp8 快速路径
    "default": None,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dtype", default="fp8", choices=list(DTYPES))
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--width", type=int, default=832)
    ap.add_argument("--length", type=int, default=33)
    args = ap.parse_args()

    torch.set_grad_enabled(False)
    dev = comfy.model_management.get_torch_device()
    print(f"device={dev} 默认 dtype={comfy.model_management.unet_dtype()}", flush=True)

    opts = {}
    if args.dtype != "default":
        opts["dtype"] = DTYPES[args.dtype]
    t0 = time.time()
    model = comfy.sd.load_diffusion_model(str(UNET), model_options=opts) if opts \
        else comfy.sd.load_diffusion_model(str(UNET))
    base = model.model
    dm = base.diffusion_model
    print(f"[加载] {time.time()-t0:.1f}s  base={type(base).__name__} inner={type(dm).__name__} "
          f"latent_channels={base.latent_format.latent_channels} "
          f"image_to_video={getattr(base, 'image_to_video', None)}", flush=True)
    print(f"[形状] patch_embedding.in={dm.patch_embedding.weight.shape[1]} "
          f"adapter={type(dm.control_adapter).__name__} "
          f"conv={tuple(dm.control_adapter.conv.weight.shape)} "
          f"unshuffle={dm.control_adapter.pixel_unshuffle.downscale_factor} "
          f"conv_dtype={dm.control_adapter.conv.weight.dtype}", flush=True)

    H, W, L = args.height, args.width, args.length
    latent_t, latent_h, latent_w = (L - 1) // 4 + 1, H // 16, W // 16
    print(f"[尺寸] {H}x{W}/{L}帧 → latent 48x{latent_t}x{latent_h}x{latent_w}", flush=True)

    cam = torch.randn(1, profile.CAMERA_CH, latent_t, H, W, device="cpu")
    # in_dim 100 = 48 噪声 + 48 拼接(起始帧/零) + 4 mask
    x = torch.cat([torch.randn(1, 48, latent_t, latent_h, latent_w),
                   torch.zeros(1, 48, latent_t, latent_h, latent_w),
                   torch.zeros(1, 4, latent_t, latent_h, latent_w)], dim=1)

    dm.to(dev)
    dt = dm.patch_embedding.weight.dtype
    if dt in (torch.float8_e4m3fn, torch.float8_e5m2):
        dt = torch.bfloat16     # 激活/输入仍然用 bf16
    cam = cam.to(dev, dtype=dm.control_adapter.conv.weight.dtype
                 if dm.control_adapter.conv.weight.dtype not in (torch.float8_e4m3fn,) else torch.float32)
    xg = x.to(dev, dtype=dt)
    print(f"[显存] 权重上卡后 allocated={torch.cuda.memory_allocated()/2**30:.2f}GB "
          f"reserved={torch.cuda.memory_reserved()/2**30:.2f}GB", flush=True)

    with torch.no_grad():
        t = time.time()
        out = dm.control_adapter(cam)
        torch.cuda.synchronize()
        print(f"[适配器] {time.time()-t:.2f}s  out={tuple(out.shape)}", flush=True)

        t = time.time()
        pe = dm.patch_embedding(xg.float()).to(dt)
        torch.cuda.synchronize()
        print(f"[patch_embedding] {time.time()-t:.2f}s  out={tuple(pe.shape)}", flush=True)

        if tuple(pe.shape) != tuple(out.shape):
            print(f"[!!] 形状不一致：patch={tuple(pe.shape)} adapter={tuple(out.shape)}", flush=True)
            return 2
        print("[✓] patch 网格与相机适配器输出尺寸严格一致", flush=True)

        ctx = torch.zeros(1, 512, 4096, device=dev, dtype=dt)
        tvec = torch.tensor([500.0], device=dev, dtype=torch.float32)
        t = time.time()
        pred = dm(xg, tvec, ctx, camera_conditions=cam.to(dt))
        torch.cuda.synchronize()
        cost = time.time() - t
        print(f"[整网一次前向] {cost:.2f}s  out={tuple(pred.shape)}  "
              f"峰值={torch.cuda.max_memory_allocated()/2**30:.2f}GB", flush=True)
        print(f"[推算] 20 步 ≈ {cost*20/60:.1f} 分钟（未含编码/解码/换帧开销）", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())