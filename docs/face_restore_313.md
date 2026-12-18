# #313 GFPGAN 人脸修复：从"值得抄"到能用

`#311` 逐条评判研究雷达里七个外部项目时，Warlock-Studio 的放大与插帧我们都有更省的独立
ONNX 方案（`edit_upscale.py` 的 Real-ESRGAN、`edit_motion.py` 的 RIFE 4.9），**唯一值得
抄的就是 GFPGAN 人脸修复**。这篇记它怎么落地、踩了什么、实测到什么程度。

## 为什么不是 `pip install gfpgan`

| 路线 | 结果 |
| --- | --- |
| `pip install gfpgan` | 拖 `basicsr`，它还在 `from torchvision.transforms.functional_tensor import rgb_to_grayscale`（该模块 torchvision 0.17 已删）→ torch 2.12 环境 import 直接炸 |
| `comfy_mtb` 的 `MTB_RestoreFace` 节点 | 内部 `from gfpgan import GFPGANer`，且模型查找路径是 `models/face_restore`（不存在）或 `upscale_models`（GFPGAN 不在那里），节点本身也标了 DEPRECATED |
| 后端 venv 直接装 torch | 为一个 350MB 的人脸模型引入 2.5GB torch，而 ComfyUI 那边已经有了 |
| **自写 CLI（采用）** | 只用 **网络结构 + 权重**，跑在 ComfyUI 自带 torch 的 python 上，与 `realesrgan_cli.py` 同一条路子 |

## 实现要点（`tools/face_restore_cli.py`）

1. **basicsr 打桩**：造 `basicsr` / `basicsr.utils.registry` / `basicsr.archs` / `basicsr.archs.arch_util` 四个假模块；`ARCH_REGISTRY.register` 原样返回被装饰的类，`default_init_weights` 空实现（`stylegan2_clean_arch.py` 会 import 它）。
2. **包伪装**：`gfpgan/__init__.py` 会拉一堆重依赖，所以用 `types.ModuleType` 造 `gfpgan` 与 `gfpgan.archs` 两个假包，`__path__` 分别指向 `comfy_mtb/extern/GFPGAN/gfpgan` 与 `.../gfpgan/archs`，再 `importlib.import_module("gfpgan.archs.gfpganv1_clean_arch")`。**注意少一层目录就 ModuleNotFoundError**（曾把 `__path__` 指到 `extern/GFPGAN`）。
3. **构造参数**：`out_size=512, num_style_feat=512, channel_multiplier=2, decoder_load_path=None, fix_decoder=True, num_mlp=8, input_is_latent=True, different_w=True, narrow=1, sft_half=True`；权重 key 取 `params_ema`（回退 `params`），`strict=True` 能干净加载。
4. **`forward` 返回元组** `(image, out_rgbs)` → 必须 `out, _ = net(...)`，否则 `can't multiply sequence by non-int of type 'float'`。
5. **人脸检测**（insightface SCRFD `det_10g.onnx`，640 输入）：输出 9 个张量（3 stride × score/bbox/kps），score 已过 sigmoid；**bbox/kps 是"到锚点中心的距离"不是坐标**，需 `x1=cx-d0, y1=cy-d1, x2=cx+d2, y2=cy+d3`，并按 `scores.size/(gx*gy)` 复制锚点中心（80×80×2=12800）。第一版把距离当坐标 + 没处理锚点数 → 一张 1344 高的首帧检出 0 张脸。kps 广播要写成 `np.stack([c[:,0:1]+kp[:,0::2], c[:,1:2]+kp[:,1::2]], -1)`，用 `c[:,0]` 会 `(8,)` 对 `(8,5)` 失败。
6. **贴回**：arcface 112 模板五点 → `estimateAffinePartial2D(..., LMEDS)` 求仿射 → 512 修复图逆变换回全图 → 掩膜 `rectangle((10,10),(501,501))` + `GaussianBlur(31,31)` 羽化 → `out = img*(1-m·w) + back*(m·w)`。
7. **过滤**：score ≥ 0.45、NMS 0.4、最多 8 张脸、**边长 < 24px 的脸跳过**（小脸 GFPGAN 只会糊出塑料感）。

## 接进程序

| 层 | 文件 | 说明 |
| --- | --- | --- |
| CLI | `tools/face_restore_cli.py` | `--in/--out`、`--dir/--out-dir`、`--weight`、`--only-center`、`--skip-existing`、`--selftest`；每 10 帧打一行进度，结束打 `{"frames","faces","secs"}` |
| 服务 | `backend/app/services/face_restore_service.py` | `available()` 四件套自检；`restore_image()` / `restore_video()` / `run_face_restore()`（任务入口，产物落新 `AssetImage`，`meta_json` 记 `op=face_restore`、`parent_asset_id`、`faces`、`weight`） |
| 视频 | 同上 `restore_video()` | `_video_probe` 取 fps → ffmpeg 抽 `frames/f%05d.png` → CLI `--dir` → `h264_nvenc -preset p4 -cq 20` 重编码 + `-c:a copy -shortest`，清帧；`resume` 走 `--skip-existing` |
| 接口 | `backend/app/api.py` | `POST /api/assets/{aid}/face-restore`；`POST /api/shots/{sid}/face-restore`（`which=first/end/video`） |
| 前端 | `frontend/src/App.jsx` | 角色资产卡「🙂 人脸修复」+ 强度滑杆；分镜卡「🙂 修脸」（首帧）与「🙂 修脸(视频)」 |

约定沿用抠图那套：**产物是新的资产版本，原图不动**；镜头帧/视频是"换指针不删旧文件"，随时可回退。

**Alpha 必须搬回来**：GFPGAN 只改 RGB，抠过图（带 Alpha）的资产直接写回会变成不透明黑底，
所以 `run_face_restore` 里从源图取 Alpha、`LANCZOS` 缩到输出尺寸后 `putalpha` 再存。

## 实测（RTX 4070 Laptop 8GB / torch 2.12.1+cu130）

| 场景 | 输入 | 结果 | 耗时 |
| --- | --- | --- | --- |
| 加载自检 | `--selftest` | det_10g + GFPGANv1.4 就绪，ONNX 只有 CPU provider（警告可忽略） | 3.4 s |
| 资产图 | P14 角色板（768×768） | 1 张脸 | 2.9 s |
| 资产图（带 Alpha） | asset 2082 `p14_cut2049` | 新资产 2097，仍 **RGBA**、alpha 0–255 保留 | 2.9 s |
| 镜头首帧 | P13 s1（416×704） | **0 张脸**（空镜/中远景），不报错，如实记 `faces=0` | 2.6 s |
| 镜头视频 | P13 s1，106 帧 | 106 帧 / 106 张脸；输出 416×704@24fps + AAC，`shot.video_path` 已接替 | **19.1 s（0.18 s/帧）** |

对比图 `docs/screenshots/351_face_restore_video.png`（同一帧的 ORIGINAL / w0.7 / w0.9 / w1.0 四联）。

## 效果的真实边界（别抱错期望）

- 416×704 的画面里中远景脸只有约 90px，**0.7 / 0.9 / 1.0 三档肉眼差别很小**：皮肤更匀、五官边缘更实、脸上小瑕疵被抹平，**不是"换脸级"提升**。
- 它的价值在**脸够大的画面**：放大后的近景/特写帧、角色设定卡与定妆照。小脸只会被"合理化"成塑料感，所以脚本主动跳过 <24px 的脸。
- 动漫风会略微丢笔触质感（皮肤对比度被压低一档）；写实风收益更明显。
- 视频逐帧独立修脸，**理论上会有帧间闪烁**——这台机器上 106 帧未观察到明显跳变（GFPGAN 输出确定性高 + weight 0.7 融合保守），但长镜头/快速运动未验证。
- 成片（整片 3533 帧级）可按 `restore_video()` 同一入口跑，本机估算 0.18 s/帧 → **约 11 分钟**（不含编解码）；未在整片上实跑。

## 复现

```powershell
# 单图
& "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe" `
  tools\face_restore_cli.py --in <图> --out <输出> --weight 0.7
# 目录
... --dir <帧目录> --out-dir <输出目录> --skip-existing
# 接口
curl -X POST http://127.0.0.1:8766/api/shots/164/face-restore -H "Content-Type: application/json" -d '{"which":"video","weight":0.7}'
```

环境变量 `COMFY_ROOT` 可覆盖 ComfyUI 根目录（默认 `D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI`）。