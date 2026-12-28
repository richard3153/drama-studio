# P31 冒烟报告 · 3D 国风动画（仙侠）

- 项目：`冒烟P31-3D国风-仙侠`（id=41，9:16，`style_preset=guofeng_3d`，`genre=xuanhuan_xianxia`）
- 数据：1 集 / 24 镜（22 个内容镜 + 片头集数卡 #0 + 片尾全剧终卡 #23）/ 3 场
- 剧本：《灶房的诬陷与血色月光》，1107 字（师兄诬陷偷丹 → 罚后山砍柴 → 崖洞铜镜映出二十年前血案）
- 场次：1-1 灶房 内/夜（10 镜）、2-1 后山崖洞 外/夜（3 镜）、3-1 崖洞深处 内/夜（9 镜）
- 驱动脚本：`backend/tools/smoke_guofeng3d.py`（`--resume` 可复用已有项目）
- 日志：`backend/data/smoke_p31.json`

## 一、逐阶段耗时（本机 8G 显存 / 纯 CPU 跑本地 LLM）

| 阶段 | 耗时 | 备注 |
| --- | --- | --- |
| 建项目 | 秒级 | `POST /projects` |
| 大纲（1 集） | ~2 min | gemma4:e4b |
| 本集剧本（1107 字） | 分钟级 | gemma4:e4b |
| 结构化拆解（24 镜） | ~9 min | 纯 CPU |
| 资产 7 项（3 角色 + 3 场景 + 1 道具） | ~28 min | 角色三视图 ~4 min/个、场景板 ~5 min/个 |
| 首帧 22 镜 | ~95 min | 约 2.3–4 min/镜，多人镜走 solo→merge 会翻倍 |
| QC 整集 | 分钟级 | 14 pass / 10 fail（明细见第四节） |
| 视频 22 镜（含 9 镜尾帧） | 见下 | batch_videos |
| TTS + 成片 | 见下 | |

## 二、本轮发现并已修复的缺陷（代码已改，py_compile 通过）

### #397 characters 里出现代词「她」

拆解把「她」写进了 s13/s15 的 `characters_json`，后果是三连击：资产清单匹配不上 → preflight 报缺角色 → 该镜没有角色外观词。

修法（`script_service.py`）：新增 `_PRONOUN_NAMES` + `_resolve_character_pronouns()`，三条确定性规则（全集只有一个人名→指它；本镜已有真人名→并入；否则取上一镜最近真人名），`persist_shots()` 落库前执行。

**同一处还有第二个出口**：代词不只进了镜头，还进了拆解候选——`candidates.characters` 里出现一个名叫「她」的角色，点「确认候选」会凭空建第 4 个角色资产（占一张立绘、进 IPA 参考池）。已补：候选里剔除代词名并记入 `prop_notes.pronoun_candidates_dropped`。

### #399 派生场景锚句替母场景"承诺"了不存在的构件

分景绑定（`_bind_sub_scenes`）给「崖洞深处」写的是 `interior of the same room as 「后山崖洞」, strictly indoors, same walls, same window, same floor`。后山崖洞是露天岩洞，本来没有窗、没有地板——这句等于命令模型给洞凿一扇木窗、铺一层石砖，实拍结果就是带窗棂、宫灯、地砖的**殿内**（见 `docs/img` 对照：修复前 vs 修复后）。

修法：锚句只承诺"结构、材质、光线连续"——`interior slice of the same location as 「X」, strictly indoors, same architecture and materials`；并顺手把幂等判据从只认 `same room as` 扩到同时认 `same location as`（否则重出/重跑会把锚句再叠一遍，出现两套自相矛盾的描述，本轮确实叠出来过一次）。

### #400 槽位里的空值被当成文字画到画面上

模型把"没有内容"写成 JSON `null`，落库成字符串 `"null"`，`_paper_text_seg` 于是组装出 `the paper reads "null" written in neat handwriting` —— 首帧真的在纸上写了 `null`（`p41_s14_first_00002_.png`）。

修法：`sanitize_asset_slots()` 统一把 `null / none / undefined / nil / n/a / nan / - / 无 / 暂无` 清成空串。

同一函数里还修了**道具名词被逗号切碎**：`a round, ancient bronze mirror …` 经 `_clip_words` 按逗号段截断后只剩 `a round`（"一个圆的"），9 个铜镜镜头的提示词全中。修法：冠词后的逗号并成空格（`a round ancient bronze mirror`），保住名词。

### #401 空镜特写模板自带"臂长距离"，等于点名要一只手

`s12/s14/s16` QC 全判「本镜是空镜，画面却有 1 人；手部尺度失真：左手比正常大两倍以上」。根因在模板句 `that detail fills most of the frame at arm's length` —— "臂长距离"被底模读成"有人举着它"。

修法：改成 `fills the whole frame edge to edge, … no hands, no arms, no fingers, no person in the frame`（同时修了物质飞散分支里的同一句）。

### #398 预览接口 404 刷屏

ComfyUI 不带 `--preview-method` 启动时 `/api/preview/latest` 必然 404，前端每 2.5 秒取一次，整集出图能刷出 400+ 条 404（后端日志被淹、DevTools 一片红）。

修法（`frontend/src/App.jsx`）：连续 3 次拿不到就停轮询，等下一个任务再试。

## 三、修复前后对照

| 项 | 修复前 | 修复后 |
| --- | --- | --- |
| 崖洞深处场景板 | 木窗、宫灯、地砖的殿内 | 岩壁、苔痕、灵光洞窟 |
| s13 铜镜特写 | 纸上写着 `null` | 无文字，铜镜背纹占主体 |
| 铜镜提示词 | `a round, the back features intricate` | `a round ancient bronze mirror …` |

## 四、QC 明细（整集 24 镜）

- 通过 14 / 失败 10。
- 失败分布：内容与动作不符 7 镜（s2/s5/s8/s9/s10/s14/s16）、空镜有人 3 镜（s12/s14/s16）、手部畸形或尺度失真 2 镜（s12/s19）、景别偏 2 镜（s13/s19）、道具外形畸形 1 镜（s9 的锅）。
- 这些不是同一个 bug：`content_mismatch` 集中在"9 连镜全拍铜镜"这段，属于**分镜设计重复**（见第五节），不是提示词写错。

## 五、未修问题（口径待定，建议下一轮处理）

1. **服装/年龄漂移**（用户最在意的"形制漂移"）：师兄立绘是朴素绿袍 + 深褐腰带 + 黑布靴，s4 首帧变成青绿纱质长袍 + 玉坠 + 青靴；阿沅立绘是 12–13 岁粗布少女，s6 首帧被画成 8 岁大眼萌娃。根因是首帧的外观注入被 `_clip_words` 预算截断（`rough hemp tunic-worn patched trousers-simple cloth sandals` 只剩上衣），且阿沅 identity 槽写成 `woman / large round eyes`。可行修法：`_costume_short()` 按 `-` 也切分并保留下装与鞋，同时把未成年角色的 identity 归一为 `girl/boy`。
2. **char_looks 有 16 镜为空**，靠 preflight 从角色圣经回填（`looks_filled: 16`）。#387 在 gemma 拆解上没生效，回填后必须再点一次「重建提示词」，否则首帧拿不到外观锚。
3. **跨场光线串味**：3-1 崖洞深处的 9 镜 light 仍写 `Faint stove fire light`（灶房火塘光），这是第 1 场的 light_baseline 被继承下去。
4. **9 连镜同拍一件铜镜**：拆解把"镜中血案"拆成 9 个"镜面/背面/光芒"特写，观众看到的是同一张图重复 9 次。属于拆解判据问题（一个 beat 最多 2–3 个物件镜），不是出图问题。
5. **夜戏天光过亮**：s13 标 `night`，画面天空却是一片灰亮雨幕。
6. **资产页 base_prompt 与槽位不同步**：改了 `prompt_json` 后资产卡仍显示旧锚句（`interior of the same room as … same window, same floor`），因为 `base_prompt` 是建行时写死的快照。

## 六、界面截图

见 `docs/img/p31_*.png`：

| 文件 | 界面 |
| --- | --- |
| `p31_01_assets.png` | 资产库（角色/场景/道具设计图，含渲染次数与版本） |
| `p31_02_storyboard.png` | 分镜镜头卡（24 镜时间轴、首帧/尾帧/视频/质检） |
| `p31_03_script.png` | 剧本 |
| `p31_04_canvas.png` | 画布 |
| `p31_05_voice.png` | 配音 |
| `p31_06_edit.png` | 剪辑 |
| `p31_07_final.png` | 成片 |
| `p31_08_projects.png` | 项目中心 |
| `p31_09_cfg_models.png` | 配置 · 模型档位 |
| `p31_10_cfg_services.png` | 配置 · 服务与路径 |
| `p31_11_cfg_queue.png` | 配置 · 任务队列 |