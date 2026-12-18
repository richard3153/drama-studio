# 借鉴 tela 的新功能（#309）

> tela 是 sfumato-ai 出的 C++/CUDA 本地推理引擎，专门跑 MiniMax H3（视频 + 原生音频）；我们跑的正是 H3 + ComfyUI。它 12/12–12/16 连着发了 v0.5.20 → v0.5.23，五个版本里有一批"我们迟早要自己做"的能力。本文逐条对照：**它做了什么 → 我们现在什么状态 → 值不值得抄 → 怎么抄**。
>
> 已落地：`--preview`（生成中实时预览）。其余按 P1/P2/P3 排序，写清改哪个文件。

---

## 一、对照表

| # | tela 的能力 | 我们的现状 | 差距 | 结论 |
|---|---|---|---|---|
| 1 | **`--preview`**：用 9.9MB 的 TAEH3 INT8 把潜空间解码成小图，CLI 里直接看"正在画什么" | 只收到 ComfyUI `/ws` 的二进制帧**然后丢掉**；任务条只有一个百分比 | 生成 5–10 分钟全程看不见画面 | ✅ **本轮已抄**（见第二节） |
| 2 | **`--dub`**：视频潜在 100% 固定，只重算音轨，出片 `-c:v copy`，画面一个比特都不变 | 已经是这个结构：`edit_render` 先拼 `novoice.mp4`，再 `-filter_complex` 混音 + `-c:v copy` | 缺"只重配某一镜台词"的入口（现在重算全片 voice_bank） | P1，抄"只换一条轨"的思路 |
| 3 | **`--extend`**：把已有视频的前 N 帧锁成潜在，往后无缝生成（`--extend a.mp4:39 --frames 124`） | H3 单镜 124 帧 = 5.17s 硬上限；有 `chain`/尾帧接力，但要重跑整镜 | 没有"这一镜再长 3 秒"的按钮 | P1，用首帧/尾帧接力 + concat 实现等价（不需要新模型） |
| 4 | **`--guidance` / `--slg`**：CFG-Zero★ / APG / TCFG / 归一化 / Skip-Layer Guidance 叠在一起 | `video_h3_turbo.json` 是 `SamplerCustomAdvanced + BasicGuider`，**没有 CFG**，等于恒定 cfg=1 | 无从调"贴不贴提示词"，也没有负向 | P2，ComfyUI 侧换 `CFGGuider` + 负向，做 3 档质量预设 |
| 5 | **ControlNet-Union v2（Depth / Pose / Canny）** 挂在 H3 上 | 有 previz（Blender 白模，`#123`）和 `scene_ipadapter_cn`（图片侧），但 previz **只是给人看的参考**，没进视频条件 | "站位漂移 / 表演不延续"这个老问题只能靠提示词 | **P2 最高价值**：previz 渲成 depth 序列 → H3 ControlNet |
| 6 | **`--vram-budget`**：显存预算不足时**提前带理由拒绝**，不足就流式分块 | `#191` 已抄"显存安全线"（按实测显存建议 `h3_long_side`），OOM 后靠重试兜 | 排队前不预判，8G 卡上仍然会撞满 | P1，排队前置检查 + 自动降档（纯 Python） |
| 7 | **Comfy-Org 未剪枝权重直读 / HF、Civitai URL 直下**（`.part` 续传、SHA256） | 模型靠人手放到 `extra_model_paths`；缺文件就 500 | 换模型/补模型是纯手工 | P1（走 hf-mirror，见用户偏好）；P3 才考虑直连 |
| 8 | **`tela serve` 与 OpenAI Images / Videos API 100% 兼容**（含 `/v1/videos/{id}/remix`） | 只有自有 `/api/*` | 第三方工具（剪映、Open WebUI、脚本）接不进来 | P2，给 `/v1/images/generations`、`/v1/videos` 做兼容层 |
| 9 | **W4A8 文本编码器**：RTX 3090 上提示词编码 9.81s → 0.54s | 已用 `qwen3vl_32b_minimax_h3_nvfp4_awq`（4bit 权重） | 8G 卡上文本编码仍是最贵的一段之一 | P2，试 `text=int4` 的 W4A8 变体（先看本机有没有） |
| 10 | **Spectral Tracing**（v0.5.22）：前段用 0.65 倍分辨率跑，再在频域抬回；无额外权重，4090 全流程 1.23× | 只有 `h3_long_side` 一刀降分辨率 | 降分辨率 = 直接掉画质，没有"低分辨率起步再抬" | P2，两段式：0.7× latent 起步 → 潜空间放大 → 二次采样 |
| 11 | **自我审计 53 件 + compute-sanitizer/racecheck + 一键 `premerge_gate.py`** | 靠"全程序审查"人工过 + 冒烟脚本 | 没有可重复的门禁，回归靠记忆 | P3，`scripts/premerge.ps1`（ruff + import + 冒烟 API 探活） |
| 12 | **运行时版本可钉住**（Mie-Tela 选本地 tela 可执行文件，切换/卷回前先确认版本） | ComfyUI 版本被桌面版自动更新坑过一次（torch 被清） | 出问题难定位"哪个版本" | P3，启动时记录 ComfyUI commit 到日志/任务参数 |

---

## 二、本轮已落地：生成中实时预览

**为什么先做这个**：`--preview` 是 tela 这波里"投入最小、感知最强"的一项——我们把 5–10 分钟的单镜渲染当成黑盒在等，任务条只有一个百分比。

**改法（4 处）**：

1. `backend/app/adapters/comfy_supervisor.py` —— 拉起 ComfyUI 时补 `--preview-method auto --preview-size 384`。
   ComfyUI 的 `--preview-method` **默认是 `none`**（已在本机 `comfy/cli_args.py` 里核对过），所以以前 `/ws` 一个预览帧都不会推。`auto` = latent2rgb 纯数学近似，**不加载任何模型、几乎不吃显存**，384px 足够看构图和动作。
2. `backend/app/adapters/comfyui_adapter.py` —— 原来收到二进制帧直接 `continue` 丢掉，现在解析帧头（4 字节事件类型 + 4 字节图片类型 + PNG/JPEG）落 `backend/data/_preview/last.png`，节流 1.2 秒/帧，原子替换；`latest_preview()` 按文件 mtime 判新旧（后端重启也不会把昨天的残帧当"正在画"）。
3. `backend/app/api.py` —— `GET /api/preview/latest` 返回最近一帧（`no-store`），拿不到就 404。
4. `frontend/src/App.jsx` —— 任务条右下浮窗 `LivePreview`：有 running 任务时每 2.5 秒取一帧；没有任务/没开预览就显示"暂无预览帧"，不报错不打扰。

**验证（真跑，不是看代码）**：

- `GET /api/preview/latest` 无帧时 404；投喂一帧后 200 `image/png`，字节头 `\x89PNG`。
- 拿最小 SD1.5 图（384²，12 步，`dreamshaper_8`）走**程序自己的 `ComfyUIAdapter.run()`**：ws 连上、采样途中收到二进制帧并落盘 `data/_preview/last.png`（27.9 KB）。1.2 秒节流下 12 步只留 1 帧，H3 那种几十步/几分钟的采样会持续刷新。
- ComfyUI 重启后进程命令行确认带 `--preview-method auto --preview-size 384`，8188 正常。

**两个踩出来的坑（都写进代码注释了）**：

1. **帧头是大端**：ComfyUI 用 `struct.pack(">I", event)`，预览事件是 `00 00 00 01` + 4 字节图片类型（PNG=2 或 JPEG=1）+ 图字节。第一版按小端判断 `01 00 00 00`，条件永远不成立，帧全被丢掉，日志里看不出任何异常。
2. **必须先连 ws 再提交**：先 `POST /prompt` 再连 `/ws`，一条 progress/预览都收不到（实测 45 秒内只收到连上瞬间的 1 条 status，`bin=0`）。所以 `run()` 改成"先建连 → 等 ready → 再提交 → 回填 prompt_id"。同时把 ws 订阅从"有进度回调才挂"改成**无条件挂**——否则不传 `on_progress` 的调用（工具/测试）永远拿不到预览。

**边界（写进 UI 提示）**：预览是潜空间近似解码，**颜色偏、细节糊是正常的**，只能用来判断"构图对不对、人有没有跑掉"，不能当质检依据——这一点和 tela 文档里的口径一致。

---

## 三、下一步（按性价比排序）

### P1 · 不需要新模型，一天内能落地

- **单镜延长（抄 `--extend`）**：`shot_service` 加 `extend_shot(shot, seconds=3)` —— 取已有片段最后一帧当 `first_frame`，`length` 按 17k+5 对齐，提示词沿用本镜 + `continuing the same action`；出片后用 ffmpeg concat（同分辨率同编码，`-c copy`）。本质是 `chain` 的"单镜版"，不动模型。
- **只重配一条台词（抄 `--dub`）**：`voice_bank` 现在每次重算全片；改成按 `shot_id` 缓存 TTS，改哪句只重跑哪句，再走现有 `-c:v copy` 混音。
- **显存预算前置闸门（抄 `--vram-budget`）**：`POST /shots/{id}/video` 之前用 `width×height×frames + 模型常驻` 估一次，超预算就自动 `h3_long_side -= 128` 并在任务 desc 里写"因显存从 960 降到 832"，而不是撞 OOM 再重试。
- **模型清单直下（走 hf-mirror）**：`workflow_import` 已经能列出"这份工作流缺哪些模型"，再往前一步：给每个模型一条 hf-mirror URL，缺了就后台下载（`.part` 续传），与 tela 的 URL 直下同思路，但按用户要求只走国内镜像。

### P2 · 要装节点或下权重，但收益大

- **previz → Depth ControlNet（最值得做）**：`#123` 已经能出逐镜白模，现在只当参考图。把白模渲成 depth 序列喂 H3 ControlNet-Union，等于把"站位、走位、运镜"从提示词里搬到几何层——这是 tela v0.5.20 补上的能力，也正好治我们反复出现的"站位漂移/多人生成乱"。
  → **已落地（#310）**：见 [`previz_depth_control.md`](previz_depth_control.md)。链路、7 个坑、A/B 实测与"默认关、按镜开"的结论都在里面。
- **CFG / SLG 质量档**：`video_h3_turbo.json` 换成 `CFGGuider`（cfg 3.0–4.5）+ 负向，turbo 4 步只用于草稿，终稿走"8 步 + cfg"。SLG 需要对应节点，暂列可选。
- **W4A8 文本编码器**：先确认本机 ComfyUI 是否已支持 `--quant text=int4` 等价物；编码提速对"批量 31 镜"是直接的墙钟收益。
- **两段式超分（抄 Spectral Tracing 的思路）**：0.7× 起步 → 潜空间放大 → 二次采样，比"整片 ESRGAN 后处理"便宜，也比一刀降 `h3_long_side` 保画质。

### P3 · 工程化

- `scripts/premerge.ps1`：ruff + `python -c "import app.main"` + 冒烟探活（8766 / 8188 / 关键 GET），作为每次提交前的一键门禁。
- ComfyUI 运行时版本记录进任务参数（出问题能回查"这次跑的是哪个 commit"）。

---

## 四、不抄的部分（说明理由）

- **自建推理引擎**（C++/CUDA 直接跑 H3）：收益是 1.2–1.5× 速度和更低显存，成本是把 ComfyUI 生态（IPA、自定义节点、控制网）全丢掉。我们的瓶颈是**一致性**而不是纯速度。
- **NVFP4 / Hessian 量化流水线**：tela 的量产意义在"自己发布量化权重"；我们只是使用方，用现成的 int8/nvfp4 权重足够。
- **终端 Kitty 图像协议预览**：我们是 Web UI，用 Web 预览即可。

---

## 参考

- tela 仓库与 CLI 文档：<https://github.com/sfumato-ai/tela>
- v0.5.21 新功能（extend / dub / guidance / 未剪枝权重 / URL 直下 / 8 节点）：make-profit.net 生成AI研究室(201)
- 12/15 master（TAEH3 预览 / OpenAI 兼容 serve / 量化 v2 / 审计 53 件）：生成AI研究室(210)
- v0.5.22/0.5.23（Spectral Tracing，4090 1.23×）：生成AI研究室(215)
- v0.5.20（ControlNet-Union v2 Depth/Pose/Canny、3D-Conv 潜空间放大、`--dial`、16GB 流式预算）：生成AI研究室(186)