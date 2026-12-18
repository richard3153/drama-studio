"""Wan5B 配置档自检（#313 第②项）：档位注册 → 权重加载 → 通道拼接/相机适配器形状。

跑法（必须用 ComfyUI 自带的 torch 环境）：
  & "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe" -X utf8 ^
      D:\WFMJ\drama-studio\tools\check_wan5b_profile.py
期望输出三行：注册档位 / LOAD OK / x 通道 = 52（加噪声 48 = 100）。
"""
from __future__ import annotations

import importlib
import sys
import time

COMFY_ROOT = r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI"
WEIGHT = COMFY_ROOT + r"\models\diffusion_models\Wan2.2-Fun-5B-Control-Camera.safetensors"

sys.path.insert(0, COMFY_ROOT)
importlib.import_module("custom_nodes.wan_fun_camera_profile")   # noqa: E402  注册档位

import torch                                                    # noqa: E402
import comfy.sd                                                 # noqa: E402

t0 = time.time()
mdl = comfy.sd.load_diffusion_model(WEIGHT, model_options={"dtype": torch.bfloat16})
m, dm = mdl.model, mdl.model.diffusion_model
print(f"LOAD OK {type(dm).__name__} in_dim {dm.in_dim} "
      f"ca_in {tuple(dm.control_adapter.conv.weight.shape)} secs {round(time.time() - t0, 1)}")

dt = torch.bfloat16
out = m.concat_cond(noise=torch.zeros(1, 48, 2, 32, 32, dtype=dt), device="cpu",
                    concat_latent_image=torch.zeros(1, 96, 2, 32, 32, dtype=dt),
                    concat_mask=torch.ones(1, 1, 2, 32, 32, dtype=dt), concat_mask_index=48)
print("x 通道 =", None if out is None else tuple(out.shape), "| 期望 52（+48 噪声 = 100）")

with torch.no_grad():
    y = dm.control_adapter(torch.zeros(1, 96, 2, 64, 64, dtype=dt))
print("相机适配器输出 =", tuple(y.shape), "| 期望 (1, 3072, 2, 4, 4)")