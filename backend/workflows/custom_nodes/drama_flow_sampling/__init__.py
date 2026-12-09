# WanFlowVelocity · 视频采样模式补丁节点

部署位置（ComfyUI 侧，不在本仓库的 Python 环境里跑）：

```
<ComfyUI>/custom_nodes/drama_flow_sampling/__init__.py
```

本文件是源码副本，改完要同步过去并重启 ComfyUI 才会生效。

## 为什么不用内置的 ModelSamplingAuraFlow

`ModelSamplingAuraFlow` 的 `patch_aura()` 把 `multiplier` 写死成 **1.0**（AuraFlow 的
timestep 是 0~1 归一化）。而 Wan / SD3 系的 `timestep = sigma * multiplier`，Wan2.1 的
`sampling_settings` 里没有 multiplier，默认是 **1000**。把 AuraFlow 那个节点直接接到
Wan 上，模型收到的时间步会被压到 0~1，conditioning 完全失真。

所以本节点固定 `multiplier=1000`，只把 `sampling` 暴露成可选输入。

## 两种模式

| 模式 | noise_scaling 行为 | 起点 |
|---|---|---|
| `flow`（默认） | `latent + noise*sigma` | 纯噪声 |
| `img_to_img_velocity` | 原样返回 latent | 参考 latent |

## 实测结论（2026-12-09，项目 6 / s2 首帧 / 33 帧 480x832 / 4 步 / seed 777001）

| 模式 | 逐帧标准差 | 结果 |
|---|---|---|
| flow, shift 8.0 | 35.9 → 43.3 → 31.2 | 正常，人物动作连贯 |
| flow, shift 5.0 | 27.8 ~ 43.6 | 正常，动作幅度略大 |
| img_to_img_velocity | 42.0 → 18.1 → **4.x 一路到底** | **崩：第 3 帧起整片变纯色** |

**根因**：`WanFirstLastFrameToVideo` 造的主 latent 是 `torch.zeros`（首尾帧走的是
concat 通道，不在主 latent 里）。`img_to_img_velocity` 不叠噪，起点就成了零场 ——
不是合法的 sigma=1 样本，模型立刻失效。

**结论**：i2v 链路不要开 velocity。它对"参考 latent 是真实图编码"的链路（img2img、
或将来换成用真实首帧 latent 起跑的 i2v 模板）才有意义，届时再回来重测。