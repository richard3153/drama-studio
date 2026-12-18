"""Wan2.2-Fun-5B-Control-Camera 配置档（#313 第②项 / #315 打通出图）。

【这颗权重是什么】`in_dim 100`（48 latent + 48 起始帧 latent + 4 mask）、`out_dim 48`、
`dim 3072 / 30 层`，官方仓库 `aigc-apps/VideoX-Fun` 的 `Wan2.2-Fun-5B-Control-Camera`。
ComfyUI 自带档位里 `WAN22_Camera` 写死 `in_dim 36`；`WAN21_Camera` 写死 32。见到
`control_adapter.conv` 时 `model_detection` 会硬判 `camera_2.2`，全字段匹配不中 →
`Could not detect model type`。所以这里运行时注册一档（改源码会被升级覆盖）。

【#315 修掉的两个真错判】
1. **相机入口不是 96 通道，是 24 通道**。旧版看权重 `control_adapter.conv.weight`
   是 `[3072, 6144, 2, 2]`，按 ComfyUI 硬编码的 `PixelUnshuffle(8)` 反推 6144/64=96。
   官方 `config.json` 写的是 `in_dim_control_adapter: 24` + `downscale_factor_control_adapter: 16`
   （`videox_fun/models/wan_camera_adapter.py` 的 `SimpleAdapter`：`nn.PixelUnshuffle(16)`
   后接 `conv(in_dim*256, ...)` → 24×256=6144）。所以正确的做法是**换 unshuffle 因子**，
   而不是把入口通道乘 4——按 96 通道喂 24 通道的嵌入会在 `PixelUnshuffle(8)` 后得到
   1536 通道，形状都不对，就算凑不出错，通道语义也是错的（6 条 plücker × 4 帧被打散）。
2. **档位基类必须是 `sm.WAN22_T2V`**。旧版挂 `sm.WAN21_T2V` → `latent_format` 是 16 通道
   Wan21，48 通道 latent 进不去。5B 是 Wan2.2 ti2v 口径：48 通道 latent、空间压缩 16、
   `WAN22` 模型包装（`denoise_mask` 当 cond、`process_timestep` 按 mask 取均值）。

【输出对齐关系（四层，逐层验过）】
- 像素 W×H →(VAE /16) latent W/16×H/16 →(patch 1,2,2) 网格 W/32×H/32；
- 相机条件：`WanCameraEmbedding` 产出 `[1, 24, T_lat, W, H]`（像素分辨率、6 plücker × 4 帧时域打包）；
- 适配器：`PixelUnshuffle(16)` → `[1, 6144, T_lat, W/16, H/16]` → `conv(k2,s2)` → `[1, 3072, T_lat, W/32, H/32]`；
- `CameraWanModel.forward_orig` 里 `x = patch_embedding(x) + control_adapter(camera_conditions)`，
  两边都是 `[B, 3072, T_lat, W/32, H/32]` 才算对。T_lat 必须等于 latent 帧数（适配器只把帧折进 batch，
  不做时域压缩）。

【配套节点】`WanCameraConditioning`：把相机嵌入塞进 pos/neg 的 conditioning。
latent 与 100 通道拼接直接复用 ComfyUI 自带的 `Wan22FunControlToVideo`（它已经按 48 通道
`repeat(1,2,...)` 拼出 96 通道、`concat_mask_index=48`，正是 `in_dim 100` 需要的形状）。
"""
from __future__ import annotations

import torch
import torch.nn as nn

import comfy.ldm.wan.model as wan_model
import comfy.model_base
import comfy.supported_models as sm

CAMERA_CH = 24          # 官方 config.json: in_dim_control_adapter
ADAPTER_DOWNSCALE = 16  # 官方 config.json: downscale_factor_control_adapter


class WanCamAdapter16(nn.Module):
    """官方 `SimpleAdapter(downscale_factor=16)` 的等价实现（参数名与 ComfyUI 的
    `WanCamAdapter` 完全一致：pixel_unshuffle / conv / residual_blocks.0.conv{1,2}，
    这样 `load_state_dict` 不需要任何改名）。"""

    def __init__(self, in_dim, out_dim, kernel_size, stride, num_residual_blocks=1,
                 operation_settings={}):
        super().__init__()
        operations = operation_settings.get("operations")
        self.pixel_unshuffle = nn.PixelUnshuffle(downscale_factor=ADAPTER_DOWNSCALE)
        self.conv = operations.Conv2d(
            in_dim * ADAPTER_DOWNSCALE * ADAPTER_DOWNSCALE, out_dim,
            kernel_size=kernel_size, stride=stride, padding=0,
            device=operation_settings.get("device"), dtype=operation_settings.get("dtype"))
        self.residual_blocks = nn.Sequential(
            *[wan_model.WanCamResidualBlock(out_dim, operation_settings=operation_settings)
              for _ in range(num_residual_blocks)])

    def forward(self, x):
        bs, c, f, h, w = x.size()
        x = x.permute(0, 2, 1, 3, 4).contiguous().view(bs * f, c, h, w)
        out = self.residual_blocks(self.conv(self.pixel_unshuffle(x)))
        out = out.view(bs, f, out.size(1), out.size(2), out.size(3))
        return out.permute(0, 2, 1, 3, 4)


class FunCameraWanModel(wan_model.CameraWanModel):
    """相机入口 24 通道 + unshuffle 16（覆盖父子类写死的 8）。"""

    def __init__(self, **kwargs):
        kwargs.setdefault("in_dim_control_adapter", CAMERA_CH)
        in_dim_ca = kwargs["in_dim_control_adapter"]
        patch = kwargs.get("patch_size") or (1, 2, 2)
        operation_settings = {"operations": kwargs.get("operations"),
                              "device": kwargs.get("device"),
                              "dtype": kwargs.get("dtype")}
        super().__init__(**kwargs)
        self.control_adapter = WanCamAdapter16(
            in_dim_ca, self.dim, kernel_size=patch[1:], stride=patch[1:],
            operation_settings=operation_settings)


class WAN22_FunCam5B(comfy.model_base.WAN22):
    """`image_to_video=True`：`WAN21.concat_cond` 只有走这个分支才会把 96 通道的
    concat latent 裁到 48、再把 4 通道 mask 插到 `concat_mask_index=48` 上，
    拼出 48(噪声) + 48(起始帧) + 4(mask) = 100。"""

    def __init__(self, model_config, model_type=comfy.model_base.ModelType.FLOW,
                 image_to_video=True, device=None):
        # 绕开 WAN22.__init__（它把 unet_model 写死成 WanModel），直接给 BaseModel 指定模型类
        comfy.model_base.BaseModel.__init__(self, model_config, model_type, device=device,
                                            unet_model=FunCameraWanModel)
        self.image_to_video = image_to_video

    def extra_conds(self, **kwargs):
        out = super().extra_conds(**kwargs)
        camera_conditions = kwargs.get("camera_conditions", None)
        if camera_conditions is not None:
            out['camera_conditions'] = comfy.conds.CONDRegular(camera_conditions)
        return out

    def load_model_weights(self, sd, unet_prefix="", assign=False):
        out = super().load_model_weights(sd, unet_prefix=unet_prefix, assign=assign)
        # 【#315 实测踩到的坑】fp8 档会把相机适配器一起降到 fp8，而 6144 通道的卷积在
        # cuDNN 里没有 fp8 内核，退化成极慢路径——实测单次 `control_adapter.forward`
        # 超过 7 分钟（bf16 只要 7.9 s，稳态 0.2 s 级）。适配器只有 75M 参数，
        # 留在 bf16 完全吃得下（fp8 整网 5.22 GB + 适配器 0.15 GB），所以这里强制转回来。
        adapter = getattr(self.diffusion_model, "control_adapter", None)
        if adapter is not None:
            dt = getattr(getattr(adapter, "conv", None), "weight", None)
            if dt is not None and dt.dtype in (torch.float8_e4m3fn, torch.float8_e5m2):
                adapter.to(dtype=torch.bfloat16)
                print("[wan_fun_cam] 相机适配器已从 fp8 转回 bf16（fp8 卷积无内核，会拖成分钟级）")
        return out


class WAN22_FunControl_Camera_5B(sm.WAN22_T2V):
    """只匹配 `in_dim 100` 的 camera_2.2 权重；A14B 相机档（in_dim 36）不会命中这里。"""

    unet_config = {
        "image_model": "wan2.1",
        "model_type": "camera_2.2",
        "in_dim": 100,
        "out_dim": 48,
    }

    def get_model(self, state_dict, prefix="", device=None):
        return WAN22_FunCam5B(self, image_to_video=True, device=device)


class WanCameraConditioning:
    """把 `WanCameraEmbedding` 的输出塞进 pos/neg conditioning。"""

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "positive": ("CONDITIONING",),
            "negative": ("CONDITIONING",),
            "camera_conditions": ("WAN_CAMERA_EMBEDDING",),
        }}

    RETURN_TYPES = ("CONDITIONING", "CONDITIONING")
    RETURN_NAMES = ("positive", "negative")
    FUNCTION = "apply"
    CATEGORY = "model/conditioning/wan/camera"

    def apply(self, positive, negative, camera_conditions):
        def _put(cond):
            return [[t, {**kw, "camera_conditions": camera_conditions}] for t, kw in cond]
        return (_put(positive), _put(negative))


def _register():
    existing = [c.__name__ for c in sm.models]
    if WAN22_FunControl_Camera_5B.__name__ in existing:
        return
    sm.models.append(WAN22_FunControl_Camera_5B)
    print(f"[wan_fun_cam] 已注册 WAN22_FunControl_Camera_5B"
          f"（in_dim 100 / 相机入口 {CAMERA_CH}ch / unshuffle {ADAPTER_DOWNSCALE}），"
          f"共 {len(sm.models)} 档")


_register()

NODE_CLASS_MAPPINGS = {"WanCameraConditioning": WanCameraConditioning}
NODE_DISPLAY_NAME_MAPPINGS = {"WanCameraConditioning": "Wan Camera Conditioning (24ch)"}