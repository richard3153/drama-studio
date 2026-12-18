"""Wan2.2-Fun-5B-Control-Camera 配置档（#313 第②项）。

【问题】这颗权重 `in_dim 100`（48 latent ×2 + 4 mask）、`out_dim 48`、`dim 3072 / 30 层`。
ComfyUI 自带档位里 `WAN22_Camera` 写死 `in_dim 36`，而 `model_detection` 见到
`control_adapter.conv` 又硬判成 `camera_2.2` → 全字段匹配不中，加载即
`Could not detect model type`。这不是显存问题，是缺档。

【为什么不改 ComfyUI 源码】改 `comfy/supported_models.py` 会在下次升级时被覆盖，
而且要重新记一遍改了什么。这里用自定义节点**运行时注册**：
`comfy.supported_models.models.append(...)`，升级后只要 `matches()` 语义没变就继续有效。

【相机适配器的入口通道】官方 `config.json` 写 `in_dim_control_adapter: 24`，但权重里
`control_adapter.conv.weight` 是 `[3072, 6144, 2, 2]`，而 ComfyUI 的 `WanCamAdapter`
按 `in_dim × 64` 算入口（`PixelUnshuffle(8)` 后接 `conv(k=2,s=2)`）→ 6144/64 = **96**。
也就是说这颗权重的相机嵌入是 **96 通道**（6 条 plücker 射线 × 4 帧时域打包，再 ×4，
与 A14B 相机档的 24 通道不同源）。适配器本身不用改，只要把 `in_dim_control_adapter`
传成 96；`WanCameraEmbedding` 节点当前产出的是 24 通道，**需要另配 96 通道的相机嵌入**
才能端到端跑通——见 `docs/wan5b_camera_profile_313.md`。
"""
from __future__ import annotations

import comfy.ldm.wan.model as wan_model
import comfy.model_base
import comfy.supported_models as sm


class FunCameraWanModel(wan_model.CameraWanModel):
    """5B Fun-Camera：相机适配器入口 96 通道（权重实测 6144 = 96×8²）。"""

    def __init__(self, **kwargs):
        kwargs.setdefault("in_dim_control_adapter", 96)
        super().__init__(**kwargs)


class WAN22_FunCam5B(comfy.model_base.WAN21):
    """image_to_video=True 是这里的关键：`concat_cond` 只有在这个分支才会把 96 通道的
    concat latent 裁到 `extra_channels-4`(=48)、再把 4 通道 mask 插到 `concat_mask_index`
    (=48) 上，拼出 48(噪声) + 48(控制) + 4(mask) = 100。走 False 会原样返回 96 通道，
    对不上 `in_dim 100`。"""

    def __init__(self, model_config, model_type=comfy.model_base.ModelType.FLOW,
                 image_to_video=True, device=None):
        # 绕开 WAN21.__init__（它把 unet_model 写死成 WanModel），直接给 BaseModel 指定模型类
        comfy.model_base.BaseModel.__init__(self, model_config, model_type, device=device,
                                           unet_model=FunCameraWanModel)
        self.image_to_video = image_to_video

    def extra_conds(self, **kwargs):
        out = super().extra_conds(**kwargs)
        camera_conditions = kwargs.get("camera_conditions", None)
        if camera_conditions is not None:
            out['camera_conditions'] = comfy.conds.CONDRegular(camera_conditions)
        return out


class WAN22_FunControl_Camera_5B(sm.WAN21_T2V):
    """只匹配 `in_dim 100` 的 camera_2.2 权重；A14B 相机档（in_dim 36）不会命中这里。"""

    unet_config = {
        "image_model": "wan2.1",
        "model_type": "camera_2.2",
        "in_dim": 100,
    }

    def get_model(self, state_dict, prefix="", device=None):
        return WAN22_FunCam5B(self, image_to_video=True, device=device)


def _register():
    existing = [c.__name__ for c in sm.models]
    if WAN22_FunControl_Camera_5B.__name__ in existing:
        return
    sm.models.append(WAN22_FunControl_Camera_5B)
    print(f"[wan_fun_cam] 已注册 WAN22_FunControl_Camera_5B（in_dim 100 / 相机入口 96ch），"
          f"共 {len(sm.models)} 档")


_register()

NODE_CLASS_MAPPINGS = {}
NODE_DISPLAY_NAME_MAPPINGS = {}