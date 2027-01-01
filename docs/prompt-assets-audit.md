# 提示词资产接线审计（2027-01-01）

问题：早前"预备"的提示词资产，在生成链路里到底有没有被引用、被借用、被调用。

结论：**三层资产里，只有"自强化词库"是真正活着的；模板层的 6 个 stage 有 3 个从未被读取；
固定方言表里有 3 组词在任何路径下都取不到。** 下面是逐项的取证。

---

## 一、台账总览

| 资产 | 存放 | 注入点 | 状态 |
|---|---|---|---|
| 模板 · 镜头首帧 / 尾帧 / 视频 | `prompt_templates.py` + `prompt_templates` 表 | `script_service.py:9282-9284` → `9638 / 9790 / 9815 / 9868`、`10621 / 10770 / 10784 / 10823` | **生效** |
| 模板 · 角色 / 场景 / 道具资产图 | 同上（`asset_character` `asset_scene` `asset_prop`） | **无** | **空转**（UI 可改，永不读） |
| 模板 · 负面基线 | `prompt_templates.NEG_BASE` | `shot_service.py:1417 neg_for(stage)` | 只 3 档生效，`asset_*` 三档永不取 |
| 自强化词库 | `backend/data/prompt_bank.json` | `model_vocab.model_tokens()` ← `script_service:9325/9462/9850/10810` | **生效**（见第二节计数） |
| 固定方言 | `model_vocab.MODEL_PROMPT_VOCAB` | 同上 + `asset_service:735 image_dialect()` | 部分死分支（见 D3） |
| 负面库 | `negative_lib.KIND` | `shot_service.py:3662 _neg_add_kind()` | **生效** |
| 风格词表 | `style_vocab.combined_shot_vocab()` | `script_service:9462 / 10508`、`shot_service:1204` | **生效** |
| 角色锚点库（#381） | 前端锚点面板 + 后端锚点表 | 首帧提示词锚句 | 生效（#381 已实测） |

## 二、自强化词库的实测计数（prompt_bank.json）

| family | 词块数 | 高频命中（kept>60） | 从未命中（kept≤1） | 最高权重示例 |
|---|---|---|---|---|
| `qwen_image` | 20 | 6 | 3 | fine material texture detail… [70/7] |
| `minimax_h3` | 12 | 6 | 0 | consistent character appearance… [387/32] |
| `sdxl` `flux2_klein` `wan22` `moss_image` `ideogram4` `ltx` | **0** | 0 | 0 | — |

`kept` 是由 `reinforce_from_prompt()` 在产物提示词里反查命中后累加的（`prompt_bank.py:177` 起），
所以 **kept=387 说明 H3 视频链路每一镜都在借这 6 条**；`qwen_image` 的 70 次则全部来自
**资产图**链路（`asset_service:735` 走的是真实 family）。分镜首帧链路一次都没借到 `qwen_image`
的词块——原因见 D1。

## 三、三个具体缺陷

### D1 分镜首帧/尾帧把图像方言硬编码成 `sdxl`，而实际出图是 `img_qwen_image`

```
script_service.py:9325   model_tokens("sdxl", "image")     # 首帧
script_service.py:10401  model_tokens("sdxl", "image")     # 重算首帧
```

实测本项目 21 次 `shot_frame` 任务的 `model_key` 全是 `img_qwen_image`。
后果有两层：

- 固定方言取到 `sharp focus, coherent composition, clean edges`（tag 式短词）——
  这是 CLIP 双编码器时代的写法，而 Qwen-Image 吃的是自然语言长描述；
- `sdxl` 的 bank 池是 **0 条**，所以 `qwen_image` 池里那 6 条实战验证过的词块
  （kept 70）在分镜首帧上 **一条都没被借用**。

视频侧没有这个问题：`predict_video_family()` 默认返回 `minimax_h3`，实测 `vid_h3_turbo` 正属该族。

### D2 `asset_character / asset_scene / asset_prop` 三个模板从头到尾没人读

`resolve()` 全库只有 6 处调用，全部在 `script_service`，stage 只出现
`shot_first_frame` / `shot_end_frame` / `shot_video`。资产提示词是 `asset_service` 用
`base_prompt + slots + 槽位拼装` 硬组装的，**不经过模板引擎**。

于是前端「提示词模板」面板里那三行是**可以编辑、永远不生效**的。同一个原因，
`NEG_BASE` 里 `asset_*` 三条负面基线也从未被取。

### D3 三个死分支 + 一处"改了会丢"

| 项 | 问题 |
|---|---|
| `MODEL_PROMPT_VOCAB["wan"]` | 键名是 `wan`，bank 里的 family 是 `wan22`，`predict_video_family()` 又只会返回 `minimax_h3 / ltx / infinitalk` —— **`wan` 这组词在任何路径下都取不到** |
| `MODEL_PROMPT_VOCAB["ltx"]` | 组装期 `predict_video_family()` 是**无参调用**（`9828`、`10799`），恒返回 `minimax_h3`；只有出片时才知道是不是 LTX，所以切到 LTX 档后，提示词仍按 H3 组词 |
| `MODEL_PROMPT_VOCAB["infinitalk"]` | 组装期同样取不到，只有生成期 `shot_service:11659` 硬塞一次（这一处是对的，但属于补丁不是设计） |
| 系统模板的编辑 | `seed_templates()` 每次启动把 `is_system=1` 行的 `content` 覆盖回代码里的 `SYSTEM_TEMPLATES`。前端直接改系统模板 → **重启后端即回滚**；只有「复制为可编辑模板」新建的 `is_system=0` 行改得动，且必须它 `is_default=1` 才会被 `resolve()` 选中 |

## 四、建议（按性价比排序）

1. **D1 改成按项目实际图片档取 family**：`model_tokens(_img_family(project), "image")`，
   与 `asset_service` 同源。一行改动，立刻让 6 条 kept=70 的词块进入分镜首帧，且方言从 tag 式换成 Qwen 的自然语言式。**风险最低、收益最直接。**
2. **D2 二选一**：要么把资产提示词也接进 `render/resolve`（模板真生效），要么在面板上把这三档标成「当前未接线」并隐藏编辑框。不能维持"能改但不生效"。
3. **D3 键名统一**：`wan` ↔ `wan22` 取同一个名字；把 `predict_video_family()` 的调用点补上 `model_key`
   （`script_service` 里项目/任务的视频档是拿得到的），让 ltx / talk 在组装期就能对上。
4. 系统模板的编辑语义：要么在 UI 上提示"系统模板随版本升级会被覆盖，请复制后改"，
   要么只对 `is_system=0` 保留编辑。

---

取证脚本与数据：`backend/data/prompt_bank.json`（计数直读）；
模板行数：`select stage, project_id, is_system, is_default, count(*) from prompt_templates`
→ 12 行，全部 `is_system=1 / is_default=1`，**没有任何一条自定义模板存在**。
