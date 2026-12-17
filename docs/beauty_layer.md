# 角色颜值层（#307）：让生成出来的人「美」「帅」，而不是「灰」「脏」

> 起因：用户拿着 6 张仙侠设定卡（昭雪 / 宋玉 / 琉璃 / 沈璃月 / 星魔 / 玄翎）说：「塑造的角色人物，尽可能提示词往"美"和"帅"上靠，新的冒烟测试生成的人物太阴暗了，会降低观看群众对该剧的期待。」
> 结论：这**不是**"再加几个 `beautiful`"能解决的。程序里有三处**写死的压暗机制**，它们合起来等于在提示词层面明文禁止「好看的脸」。

## 1. 根因：三处系统性压暗

| 位置 | 原文（节选） | 实际效果 |
| --- | --- | --- |
| `style_presets.ANTI_OVER_RENDER_NEG`（photo 族，`cinematic_film` / `photoreal` 都在族内） | `beauty filter, instagram filter, flawless doll face, poreless glass skin, airbrushed, dead glassy eyes` | 负向里写着「不要无瑕脸 / 不要玻璃肌 / 不要眼神光」，等于把"好看"当缺陷压制 |
| `IMPERFECTION["photo"]` / `IMPERFECTION_SAFE["photo"]` | `subtle pores and fine blemishes, slight uneven makeup, a few stray hairs out of place` | 每一镜正向都主动往脸上撒瑕疵 |
| `PHYSICAL_LIGHT["photo"]` | `no studio rim light` | 轮廓光、眼神光被禁；而"人好看"靠的恰恰是这两样 |
| 角色槽位 `soften()` 之前 | `tattered grey linen shirt / grimy` | 服装词自带脏旧，叠夜雨冷蓝 → 人物被压成灰的 |

所以在 photo 族（含本轮 P14 用的 `cinematic_film`）里，**越"写实"越丑**，这是设计意图造成的，不是模型不行。

## 2. 做法：三档「颜值层」，可切、可回退

不做孤立赞美词（`masterpiece / beautiful` 对底模反应弱、还会抬饱和度变塑料），而是**一整层开关**，同时决定四件事：正向美型词块、皮肤质感、主光是否给亮面与眼神光、负向是否保留反美词。

| 档位 | 标签 | 正向美型词（女 / 男） | 皮肤 | 光 | 负向 | 适用 |
| --- | --- | --- | --- | --- | --- | --- |
| `glow` | 仙气美型 | `beautiful woman, delicate refined facial features, luminous translucent skin, bright expressive eyes with clear catchlight, glossy healthy long hair` / `handsome man, refined masculine facial features…` | 通透发光，无瑕疵词 | 加眼神光 + 轮廓光 | **摘掉** `flawless doll face / poreless glass skin / dead glassy eyes / airbrushed` | 玄幻仙侠、古偶、甜宠（默认） |
| `fresh` | 清透自然 | 同上但弱一档 | 保留细微肤理 | 允许柔光 | 部分摘除 | 都市、现实向 |
| `raw` | 粗粝写实 | 不注入 | 保留毛孔瑕疵 | `no studio rim light` 不变 | 全保留 | 犯罪、战争、纪录片、废土 |

- **`raw` 与 #306 之前完全一致**——不想变好看的项目不会被动到。
- 自动选档：`beauty.level_for(style, genre, explicit)`，`xuanhuan_xianxia / gu_ou / sweet` 等题材落 `glow`，犯罪/战争/废土落 `raw`，其余 `fresh`；也可在项目上显式指定（`projects.beauty_level`）。
- 生效范围：角色 `base_prompt`、角色设计板（主立绘 / 服装平铺 / 表情头 / 材质 / 道具五格）、分镜 `image_prompt`、首帧负向、光影预设（新增「美颜」组：`beauty_soft` 柔光美颜、`fairy_glow` 仙光通透）。

## 3. 接口与前端

| 用途 | 接口 |
| --- | --- |
| 列档位（含中文标签与提示） | `GET /api/beauty-levels` |
| 一键切档（重算资产 + 全片镜头提示词） | `POST /api/projects/{id}/beauty-level {"level":"glow"}` → `{assets, episodes, shots}` |
| 随项目更新一起改 | `PUT /api/projects/{id} {"beauty_level":"glow"}` |

前端：脚本页配置区「角色颜值层」下拉，选项自带 `title` 悬停说明（**改的是啥 / 影响什么**），切档后回显「已重算 N 条资产 / M 镜提示词」。

## 4. 实测（P14「冒烟P15-写实玄幻-九幽灯」，31 镜）

提示词层面：角色 26 沈离 `base_prompt` 变为
`… beautiful woman, delicate refined facial features, luminous translucent skin, bright expressive eyes with clear catchlight, glossy healthy long hair, graceful elegant presence … soft bright key light, catchlight in eyes, hair rim light`，
负向已无 `flawless doll face / poreless glass skin / dead glassy eyes / airbrushed`，`tattered` → `simple`。31 镜 `image_prompt` 全部带美型短词（男 `handsome, sharp refined features` / 女 `beautiful, delicate features`）。

画面层面（对比图 `docs/screenshots/343_beauty_before_after.png`）：

- **S6（女中景持剑）**：旧图人在暗处、脸发灰，右下角一只占画幅 1/3 的前景手；新图人物占画更大、脸明亮精致、有眼神光，**前景巨手顺带消失**，QC pass。
- **S9（瞳孔收缩特写）**：旧图脸偏灰、对比低；新图脸占满画幅、皮肤通透、眼神有光。
  - 中间踩过两个坑，都写进了代码：
    1. **巨头 + 小人**：外观串里的 `white silk robe - flowing white skirt - white cloth shoes` 与正向 `close-up, the subject fills the frame edge to edge` 打架，模型画了全身又把头放大 → `_head_shot_clothes()` 在特写/近景摘掉下半身词，负向补 `detached head / oversized head / tiny body`。
    2. **景别跑偏**：只挡住"巨头"之后，S9 变成一张站着的全身中景 —— 与镜头卡的"特写"不是一个景别。正向写死裁切位（`head and shoulders framing only, cropped at the chest, no legs, no feet`），负向挡 `full body / legs / feet / standing figure / wide shot`，第三版才落到正确特写。

> 教训：**"变好看"和"景别正确"会互相拉扯**。特写镜的美型必须同时管住「裁切位」和「下半身服装词」，否则模型会为了展示裙子把镜头拉远，或者为了塞满画幅把头放大。

## 5. 已知取舍

- 角色设计板单张 20–25 分钟，本轮只用 `glow` 重出了沈离一张做验证，其余 3 张仍是旧档（同一项目内新旧混排，属预期）。
- `raw` 档的负向、瑕疵、`no studio rim light` 一律不动，保证「粗粝写实」赛道不被这层污染。
- 2b 视觉质检对写实夜景/特写有已知误判（判成「3D 渲染」「像海报」），没有为了让报表好看而放宽判据。