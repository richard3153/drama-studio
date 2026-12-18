# Kitten-TTS-2 接入与实测（#313 第③项）

## 一句话结论

**代码全链路通了（服务 / 常驻进程 / 路由 / 接口 / 115 个内置音色可直接调），但这颗 954 MB
的 `packed` 权重在本机的**中文合成塌成 0.16–0.24 s 的气音**，英文正常。所以默认**不接管**
IndexTTS-2 的中文档，需要时用 `KITTEN_TTS=1` 手动打开。这一项没有"换掉"，是"摸清了边界"。

## 装了什么、放在哪

| 物件 | 位置 | 体积 |
| --- | --- | --- |
| `kittenml==0.9.7` 及其依赖（含 torch/torchaudio，已移走） | `.kitten_deps` | 646 MB |
| 语言模型 `lm/model-ternary.safetensors`（1.74B，1.58 bit 折叠三值，加载时无损还原 bf16 3.47 GB） | `models/kitten/models--KittenML--kitten-tts-2/snapshots/<rev>/` | 954 MB |
| 声码器 `s3gen_meanflow.safetensors`（`ResembleAI/chatterbox-turbo`） | `models/kitten/` | 1016 MB |
| 内置音色（115 个，`voices/*.npz` + `*.wav`） | 同快照目录 `voices/` | ~90 MB |

三个关键判断：

1. **`.kitten_deps` 里的 torch 必须移走**。`pip install --target` 拖进来的 torch 2.16.0+cpu 会
   盖住 ComfyUI 的 torch 2.12，而 ComfyUI 自带 torchvision 是给 2.12 编的，
   一 import 就 `RuntimeError: operator torchvision::nms does not exist`。移到
   `.kitten_torch_bak/` 后直接复用 ComfyUI 的 torch（CUDA 也能用）。
2. **权重不用 `snapshot_download`**：HF 缓存里 243 个文件跑到第 243 个时那条 1 GB blob 的
   `.incomplete` 恒为 0 MB（60 s 零增长）。但**文件其实已经完整**（954,467,780 B，与
   Content-Length 一致）。于是改成"直接拿快照目录当本地仓库"（`KittenTTS(dir)` 走
   `os.path.isdir` 分支，完全不碰 Hub），声码器则用 `_hfdl.py` Range 续传单文件下到
   `models/kitten/`，进程内把 `hf_hub_download` 打桩成本地路径。
3. **`available_voices` / `available_decoders` 是 property 不是方法**（第一版按方法调，静默 0 条）。

## 接入点（与 IndexTTS-2 同构）

- `app/services/kitten_service.py`：`available()` / `warmup()` / `list_voices()` / `synthesize()`，
  asyncio 单锁、常驻子进程、`.mp3` 自动转码（转不了退 `.wav`）。
- `app/services/_kitten_worker.py`：stdin/stdout 一行一条 JSON，stdout 只走协议、库日志改道 stderr。
  环境变量：`KITTEN_PYTHON` / `KITTEN_DEPS` / `KITTEN_MODEL` / `KITTEN_DECODER` /
  `KITTEN_DEVICE`（默认 `cuda`）/ `KITTEN_REF_PROMPT`（默认 `0`）。
- `voice_service._tts_one()`：`kitten:<内置音色名>` 写法直接钉死走 Kitten（不看 provider）。
- `voice_service._tts_local()`：**中文台词 + 本机参考音频**时先试 Kitten，失败自动退回
  IndexTTS-2（不写 `print` 到 stdout，走日志），`KITTEN_TTS=0` 可整体关掉。
- `GET /api/tts/kitten/status`：就绪状态 + 内置音色清单（含 `Chinese` / `ChineseNewsCctv` /
  `ChineseLivestreamSeller` / `ChineseXianxiaMaster` 四档中文）。

## 实测（RTX 4070 Laptop 8 GB，torch 2.12.1+cu130）

| 项目 | 数值 |
| --- | --- |
| 进程内加载（含 LM 解三值 + 声码器） | **10.7–16.8 s** |
| 英文 `"The gate is open. Come with me."` / `Bruno` | 0.38 s 音频 / 19.1 s（带参考上下文）→ **1.14 s 音频 / 17.5 s**（关掉参考上下文） |
| 中文 `"这一剑，我等了三百年。"` / `ChineseXianxiaMaster` | **0.16 s**（封顶 300 token，48.9 s） |
| 中文 `"这一剑，我等了三百年。"` / `Chinese` | **0.24 s**（59.9 s） |
| 中文 `"昭雪缓缓抬起手…"` / `ChineseNewsCctv` | 0.16 s |
| 中文 `"你终于来了。"`（克隆参考音） | 0.6 s |
| CPU 路径 | 一句 4 s×1000 token 跑了 **212 s**，不可用 |

### 两个真实的坑

1. **带 in-context 参考上下文会把短句压扁**。默认 `use_reference_prompt: true` 会在前面塞进
   近 300 token 的"参考文本 + 参考音频 token"，实测模型先吐一串文本 token 再进音频、
   40 来个 token 就 `<speech_end>`：`"The gate is open."` 只剩 0.66 s。关掉它（靠 `spk_proj`
   说话人嵌入定音色）英文恢复到 1.14 s。所以 worker 默认 `ref_prompt=False`。
2. **不封 `max_new_tokens` 会一直采样到 1000 token**。有一次 300 s 才回。现在上限 300，
   可用 `job.max_new_tokens` 调。

### 中文为什么塌（已定位到的边界，未解决）

`tokenizer.encode("这一剑，我等了三百年。")` 出 9 个正常 CJK id（100147 / 103954 / 3837 …），
`normalize_text` 也正常（只是多补了一个句号）。但同一句话：

- 中文文本 + 英文音色（`Bruno`）→ 同样塌 → **不是音色库的问题，是文本侧**；
- 英文文本 + 中文音色（`Chinese`）→ 正常 → 音色嵌入、声码器、采样器都没问题。

即：**这颗 `packed` 权重对中文只说得出 4–6 个音频 token 就收尾**。三种可能，下一轮按顺序试：

1. 换权重变体 `lm/model-tl2-emb4.safetensors`（仓库另一套打包，torch 后端可能是它训练的）；
2. 走官方 C++ 路线（`cpp/model-tq2_1.gguf` 1029 MB + `cpp/default/decoder.pt` 534 MB +
   `cpp/default/voices.json` 97 MB），这是仓库给 CPU 部署准备的通路，可能才是中文对齐的那套；
3. 等上游（Kitten-TTS-2 发布很新，中文在 issue 里可能会被修）。

## 第二轮：换 emb4 打包 + 参考音频 in-context 两条路都试了，仍不可用（2026-12-18 收档）

上一节列的"三条路"里，第 1 条（换权重变体）与一条当时没试的（把中文参考音频塞进上下文）
本轮都跑完了。结论：**Kitten-TTS-2 在这台机器上没有中文能力，收档，不再投入。**

### 试过什么

| # | 权重 | 参考上下文 | 中文结果 | 英文对照 |
|---|------|-----------|---------|---------|
| ① | `lm_packed`（ternary 910 MB） | `use_reference_prompt=False` | 0.16–0.24 s 气音 | 1.14 s 正常 |
| ② | `lm_emb4`（492,114,403 B） | `False` | 7724 B / 0.16 s；扫参最好一次 9644 B（0.20 s），生成耗时 308.6 s | `Bruno` 1.26 s 正常 |
| ③ | `lm_emb4` | `True` + `voices/zh_chinese.wav` | 900 token 上限跑满 **27 分钟不返回**，无输出文件 | 英文开 ref_prompt 也坏（早前已实测） |
| ④ | `lm_emb4` | `True` + `zh_chinese.wav`，上限压到 250 | 加载 34.3 s 后单条任务 **18.5 分钟不返回**，无输出文件 | — |

②里那次 308.6 s 说明：中文不是"短"，是一直采到上限才被截断 —— 模型在每个 token 上都没有
`<speech_end>` 的倾向，采样落在一个不收敛的区域。③④进一步说明：把中文音频放进上下文并不会
把分布拉回来，只会让每步上下文更长、更慢，仍然不收敛。

### 顺带定位到的中文文本前端缺陷（与模型无关，真实存在）

读了 `.kitten_deps/kittenml/kittentts2/text.py` 的全文，这个前端是**纯英文视角**：

1. `_SENT_END = re.compile(r'(?<=[.!?])["’”\')\]]*\s+')` —— **只认 ASCII 句末标点**。
   中文的 `。！？` 不参与切句。一段 600 字中文会走进"超预算长句"分支，而那里的
   `rfind(", ")` / `rfind("; ")` 也找不到中文 `，；` → 直接在 380 字处**硬切**，
   切口既不在句读也不在从句边界。
2. `_capitalize_and_terminate()` 不看中文标点：`_ALREADY_TERMINATED` 只有 `.!?"’")]`，
   所以以 `。` 结尾的中文会被再补一个 `.`，变成 `……代价。。.`。
3. `kitten_text_processing` 负责"书面语→口语"（数字、货币、日期、缩写），是英文文法；
   中文数字（"三百年"）不会被读成数字，只按字面过。
4. 表达标记（`[joyful]`、`<sigh>`、`(((emphasis)))`）只对英文有语义，中文台词里加这些
   等于往 token 流里塞分布外内容。

即：**就算模型侧哪天支持中文，这颗前端也得先改（切句、标点、数字）**，否则长中文台词
一定被硬切。这三处是可以独立修的低风险改动，但当前模型侧不通，修了也没有收益，记在这里待用。

### 现在的状态

- `KITTEN_TTS` 仍默认 `0`：中文档继续走 IndexTTS-2，零回归风险。
- 新增 `KITTEN_WEIGHTS`（`packed` / `emb4` / `full`）到 `_kitten_worker.py`，A/B 换权重
  不用改代码；`docs` 与本表就是选型依据。
- 英文档可用，但比 IndexTTS-2 更慢更重，暂不切换。

### 复现

```powershell
cd D:\WFMJ\tools
# 打包 A/B（packed vs emb4）
& "D:\WFMJ\drama-studio\backend\.venv\Scripts\python.exe" -X utf8 _kitten_zh_test.py
# 音色 × ref_prompt × preset 扫参
& "D:\WFMJ\drama-studio\backend\.venv\Scripts\python.exe" -X utf8 _kitten_zh_sweep.py emb4
# 中文 + 参考音频 in-context（有界版，250 token 上限）
& "D:\WFMJ\drama-studio\backend\.venv\Scripts\python.exe" -X utf8 _kitten_zh_bounded.py
```
## 怎么用（现在就能用的部分）

```powershell
# 状态 + 内置音色
curl http://127.0.0.1:8766/api/tts/kitten/status

# 让中文档优先走 Kitten（默认关）
$env:KITTEN_TTS="1"
# 想用原汁原味的参考上下文
$env:KITTEN_REF_PROMPT="1"
# 显存紧张时退回 CPU（很慢，仅应急）
$env:KITTEN_DEVICE="cpu"
```

音色源里加一条 `voice: kitten:ChineseXianxiaMaster`（provider 随便，`kitten:` 前缀会直接改道），
角色/旁白就能选到仙侠宗主那档；点"试听"走的就是 Kitten。

## 复现

```powershell
cd D:\WFMJ\drama-studio\backend
$env:PYTHONPATH="D:\WFMJ\drama-studio\.kitten_deps"
& "D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI\.venv\Scripts\python.exe" -X utf8 -c @"
from kittenml.get_model import KittenTTS
M = r'D:\WFMJ\drama-studio\models\kitten\models--KittenML--kitten-tts-2\snapshots\c93cb7c271baa51d9ae8204d5277988906f235a2'
m = KittenTTS(M, backend='torch', device='cuda')
a = m.generate('The gate is open.', voice='Bruno', max_new_tokens=300, use_reference_prompt=False)
print(len(a)/m.sample_rate)
"@
```