"""全局画幅比例：项目级设置，统一驱动资产图与分镜帧的分辨率。

两个桶系：
- ASSET_BUCKETS：场景/道具等资产图，用 SDXL 官方分辨率桶（约 1MP，长边 1344 上限），
  flux2 的 EmptyFlux2LatentImage 也接受这些值（均为 32 的倍数）。
- FRAME_BUCKETS：**分镜首尾帧的落盘分辨率**（2026-12-16 #288 新增）。Qwen 出图本来
  就在长边 1344（约 1MP，见 `shot_service._qwen_hires`），旧代码却在保存时把结果
  `resize` 回 SHOT_BUCKETS 的 480x832（0.4MP）—— 白丢 40% 细节，且这张低清帧还会
  被当成下一镜的锚图再放大，是"风格锁/人物锁一路漂移"的放大器。此桶与 ASSET_BUCKETS
  同级，出图成本为零（尺寸本来就是这个），只是不再降采样。
- SHOT_BUCKETS：**视频/宫格**用的画幅（H3/Wan i2v 的像素成本按此算）。原来 9:16 的
  480x832 理由是"IPA 通道压长边 ≤832"，SDXL/IPAdapter 分支早已删除，该限制对首帧
  不再适用（见 FRAME_BUCKETS），仅保留给视频通道做低清快速档。
角色定妆照/三视图固定竖版，不参与全局画幅。
"""

ASPECT_CHOICES = ("16:9", "21:9", "4:3", "1:1", "3:4", "9:16")

ASSET_BUCKETS = {
    "16:9": (1344, 768),
    "21:9": (1536, 640),
    "4:3":  (1152, 896),
    "1:1":  (1024, 1024),
    "3:4":  (896, 1152),
    "9:16": (768, 1344),
}

SHOT_BUCKETS = {
    "16:9": (832, 468),
    "21:9": (832, 360),
    "4:3":  (832, 624),
    "1:1":  (640, 640),
    "3:4":  (624, 832),
    "9:16": (480, 832),
}

# 首帧落盘分辨率：与资产图同级（约 1MP），等于 Qwen 的实际出图尺寸，保存时不降采样。
FRAME_BUCKETS = dict(ASSET_BUCKETS)


def normalize_aspect(value: str | None) -> str:
    v = (value or "").strip()
    return v if v in ASPECT_CHOICES else "9:16"


def asset_dims(aspect: str | None) -> tuple[int, int]:
    """场景/道具资产图分辨率（按项目全局画幅）。"""
    return ASSET_BUCKETS[normalize_aspect(aspect)]


def shot_dims(aspect: str | None) -> tuple[int, int]:
    """视频/宫格分辨率（按项目全局画幅，低清快速档）。"""
    return SHOT_BUCKETS[normalize_aspect(aspect)]


def frame_dims(aspect: str | None) -> tuple[int, int]:
    """分镜首尾帧的生成与落盘分辨率（约 1MP，与资产图同级）。"""
    return FRAME_BUCKETS[normalize_aspect(aspect)]
