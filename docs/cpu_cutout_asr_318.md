# #315 集成：CPU 独立抠图通道 + 已有音轨 → 逐句字幕（#193 / #194）

两个缺口都来自研究雷达，共同点是**不该占显卡**：抠图是 1024² 单帧前向，字幕对齐是语音识别，
8G 卡在跑 i2v 批出时它们排队要等几十分钟，而它们的实际算力需求 CPU 就够。

---

## 一、#193 CPU 独立抠图通道（`engine=cpu`）

### 为什么另开一条

原来的抠图只有一条路：ComfyUI + BiRefNet。准是准，但**必须等显卡空**。抠一张图本身
0.5–1 秒，排队却要几十分钟。所以并一条纯 CPU 通道，两者并存、由 `engine` 选。

### 选型与权重

| 项 | 值 |
| --- | --- |
| 模型 | `briaai/RMBG-1.4`（ISNet 架构）ONNX 导出 |
| 全量权重 | `models/cutout/rmbg14.onnx` 168 MB |
| 量化权重 | `models/cutout/rmbg14_q.onnx` 42.3 MB |
| 来源 | hf-mirror（`/briaai/RMBG-1.4/resolve/main/onnx/model.onnx`） |
| 运行时 | backend 自带 venv 的 `onnxruntime 1.32.0`，**零新增依赖**、不碰 torch |

候选链：`CUTOUT_ONNX` 环境变量 → `rmbg14.onnx` → `rmbg14_q.onnx` → 目录内其它 `.onnx`，
逐个试加载，失败记错误串继续下一个（第一版硬编码全量权重时正好撞上 curl 还在写文件，
ORT 报 `system error number 13`，就是这么修掉的）。

### 全量 vs 量化：A/B 实测（`tools/_cut_ab.py`）

| 权重 | 512² 人像 | 1024² 道具 |
| --- | --- | --- |
| `rmbg14.onnx`（全量） | **506 ms** | **476 ms** |
| `rmbg14_q.onnx`（量化） | 902 ms | 942 ms |
| 蒙版一致性 | IoU 0.9980，差异像素 0.09% | IoU 0.9981，差异像素 0.03% |

量化版多一层 quantize/dequantize，CPU 上反而慢一倍；质量差在 0.03–0.09% 像素量级。
**结论：全量排第一，量化只做兜底。**（这条与"量化必快"的直觉相反，是本轮实测翻盘的判断。）

### 接口

```
POST /api/assets/{aid}/cutout
{"engine": "auto" | "cpu" | "comfy", "refine": true, "mask_blur": 2}
→ {"task_id": …, "cpu_channel": {"ready": true, "why": "ok"}}
```

- `auto`：CPU 权重在就落 CPU，CPU 出错自动退回 BiRefNet 通道（不吞掉任务）；
- `cpu`：只走 CPU；`comfy`：维持原 GPU 路径，`pick_model` 不变。

产物（CPU 通道）：透明 58.8%、半透明边 4.8%（asset 2114，源 2100 玄翎脸锁 512²）。
实拍品红底合成：发丝、羽饰边缘干净，玻璃灯罩本体保住。

---

## 二、#194 已有音轨 → 逐句 SRT

### 为什么

以前字幕时间轴**只能**来自 TTS 合成时的已知时长。外录人声、换配音、改台词之后没有任何
对齐手段，字幕和音轨只能整体错位。

### 依赖现实（三个坑）

1. 主 venv 是 Py3.13，`pip index versions ctranslate2` **无任何可用版本** → faster-whisper 路线直接死；
2. ComfyUI 的 `.venv`（也有 torch 2.12.1+cu130）+ `.tts_deps`（transformers 4.49.0）可用，
   本机 HF 缓存已有**完整** `openai/whisper-large-v3`（2944 MB）；
   `whisper-large-v3-turbo` 缓存只有 config.json，**权重没下，不可用**；
3. 因此仿 kitten 做常驻子进程：`_asr_worker.py`（stdin/stdout 一行一 JSON）+ `asr_service.py`。

### 算法：VAD → 压缩打包 → 句级还原

| 阶段 | 做法 | 为什么 |
| --- | --- | --- |
| VAD | 按 0.55 s 静音间隙切语音段 | 0.35 s 会把 TTS 逗号处的停顿切成碎句；不切则整条喂进去前 25 s 吐出「请不吝点赞 订阅 转发」幻觉 |
| 打包 | 语音段顺序压成 ≤20 s 的块，段间塞 0.5 s 静音，记录 `offsets`/`seps` | whisper 每段固定吃 30 s 窗口，逐段调用 147 s 音频要 120 s；窗口取 28 s 会被**静默截断**，末尾时间戳全挤到 135.35 |
| 分句 | 在 packed 时间轴按标点切句，按字权重摊时间（汉字 1 / 标点 0.3 / ASCII 0.6） | 中文词级时间戳在 transformers 4.49 下并不真的细到词 |
| 还原 | 逐句映射回原时间轴；落在静音区的边界 `_snap` 吸附；跨静音句子按两段语音时长切字（`hard_gap=0.80` 才算真断句） | 防句首/句尾漂到静音里 |
| 收尾 | 排序、去空、≥0.25 s、相邻不重叠、幻觉套话黑名单 | — |

### 验收（ep12 台词轨 147.21 s，语音占比 24.5%，3 个 pack，20 段 VAD）

- 与音轨**真实能量起点**比：20 句 |误差| 均值 **0.05 s**、最大 0.29 s；
- 与 TTS 时间戳 `final_ep12.srt`（19 行）比：配对 17/19、相似度均值 0.95，
  起点偏移**恒为 +2.72 s**（σ 0.43）→ 那份 SRT 出自更早的剪法，与这条音轨整体错位，
  不是对齐误差；因此 API 留 `offset` 参数整体平移；
- 速度：43 s 生成 / 49.5 s 含 8.5 s 加载，**RTF 0.29**；前端点一次 49.5 s 出 20 句。

### 接口

```
GET  /api/asr/status                       → {ready, model, why}
POST /api/episodes/{eid}/align-srt
     {"audio_path"?, "language":"zh", "max_line":18, "offset":0, "out_name"?}
     → task asr_align，产物落音轨同目录 <stem>_asr.srt（不动原字幕）
GET  /api/episodes/{eid}/asr-srt-file      → 下载识别出来的那份 SRT
```

默认音轨候选：`edit_ep{eid}/tracks/01_台词.wav` → `final_ep{eid}.mp4` → `final_ep{eid}_edit.mp4`。

### 前端（剪辑页，「分轨导出」之后）

「音轨 → 字幕」区块：一个按钮 + 整体平移输入 + 下载链接 + 统计（49.5 s / 147 s / RTF 0.29 /
语音 26% / 打包 3 块）+ 220 px 逐句结果表。轮询 `/api/tasks/{id}` 每 2 s，终态即展示。

![音轨 → 字幕](screenshots/318_asr_align.png)

---

## 三、并存的语义（待拍板）

- `auto` 现在是「有 CPU 权重就走 CPU，不等显卡」。若希望「GPU 空闲时仍优先 BiRefNet
  （边缘质量更好）」，改成探 ComfyUI 队列空闲再选即可，一行分支。
- 识别结果目前与 TTS 时间戳那份**并存**（`final_ep{eid}.srt` vs `*_asr.srt`），
  由前端下载按钮选择用哪份。要不要某天起烧录直接吃 `_asr.srt`，需要拍板。