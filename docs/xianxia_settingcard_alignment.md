# 仙侠设定卡对齐验收（P15 / #308）

> 目的：`#307 颜值层` 只在「电影写实 + 现代悬疑」赛道上验证过（P14）。用户给出 6 张仙侠设定卡，要求另开一个仙侠项目，**按设定卡逐张对一遍**——看颜值层在非写实赛道能不能做出设定卡那种"通透、精致、有神"的定妆感。
>
> 结论先说：**脸部这一层达标了，服装平铺格有自己的坑（裤子），两人（星魔 / 琉璃）的脸型气质还差一档，靠槽位补词就能拉回来。**

---

## 一、项目配置（P15）

| 项 | 值 | 说明 |
|---|---|---|
| project id | 15 | 名「设定卡对齐·仙侠定妆」，无剧集/无剧本，只做定妆 |
| style_preset | `guofeng_3d` | 3D 国风动画。备选 `xianxia`（古风仙侠）/`guoman`（国漫）/`game_cg`（UE5 CG），本轮未试 |
| genre | `xuanhuan_xianxia` | 决定颜值层默认档 |
| beauty_level | `glow` | 仙气美型 |
| aspect_ratio | `9:16` | 竖屏 |
| lifelike / auto_polish | 1 / 1 | |
| 角色 | 28 昭雪 / 29 沈璃月 / 30 琉璃 / 31 宋玉 / 32 星魔 / 33 玄翎 | 每人 13 槽手写：identity / ethnicity / appearance / face / face_visual / hair / clothing / makeup / accessories / expression / pose / chibi / palette |
| 出图通道 | `gen_mode=auto` → board 通道 | 1480×1250 米黄纸底设计板（三视图 + 面部特写 + 服装拆解 + 材质细节 + 配色 + 随身道具 + 8 表情） |

建项目用脚本直接写库（`%TEMP%\make_xianxia_project.py`），不走 `POST /api/projects`——后者会顺带排队 6 个 portrait 任务。

**耗时**：单张板子 board 通道 5 次出图 + PIL 拼版，实测 **8–10 分钟/张**；6 人一轮约 55 分钟（RTX 4070 Laptop 8GiB，期间未蓝屏）。

---

## 二、服装平铺格：四轮才干净（本轮唯一的机制 bug）

第一轮 6 张板子全部出图，人脸质感已经明显好于 P14（通透、有眼神光），但**每一张的「服装（分层拆解）」格都多出一条米色长裤 + 一双平底鞋**。四个角色的 clothing 槽位里根本没有裤子。

| 轮次 | 改法 | 结果 |
|---|---|---|
| 0 | 正向写死清单 `one shirt, one pair of trousers, one pair of shoes` | 6/6 都出裤子——**裤子是提示词点名要的，不是模型乱加** |
| 1 | 按 ` - ` 切 clothing 取件 | 失败：仙侠槽位用逗号分隔，切完只剩 1 件，生成串自相矛盾（"exactly 1 item" + 一串逗号描述） |
| 2 | 主衣 = 首段，鞋 = 命中 `heel/boot/shoe/sandal` 的那段；件数写死 2；`no trousers...` 拼在**正向** | 5/6 干净（昭雪 / 沈璃月 / 琉璃 / 宋玉 / 星魔），**玄翎仍出米色长裤 + 牛仔短裤 + 两双鞋** |
| 3 | 第 2 轮 + 把整段 clothing 原文从正向摘掉，只留两件枚举 | 玄翎依旧有裤子（`p15_portrait33_board_634486949.png`）——判定为**否定词写在正向 = 反向招引** |
| 4 | 正向**纯肯定描述**；裤类禁加词迁到负向 `_outfit_neg_extra(slots)`，只在「裙装且槽位无裤」时生效 | **6/6 干净**，玄翎最后一次出图只剩「羽衣 + 羽披 + 水晶高跟」三件 |

修复后的正向（玄翎）：

```
flat lay product shot of exactly 2 items of clothing: white and lilac feather gown,
crystal high heels, laid out in a single row on warm beige parchment, top-down view,
only these pieces, empty parchment background, 3D chinese animation style, ...
```

负向（自动判定，裙装角色才加）：

```
trousers, pants, shorts, jeans, shirt, blazer, hoodie, sneakers, extra garment, duplicate garment
```

**教训（已写进代码注释）**：扩散模型对正向里的 `no trousers` 几乎不响应，反而把 `trousers` 也编进条件——**禁止项只能进负向，正向只描述"是什么"**。另外「件数硬编码」比「从槽位推导品类」危险：写实角色本来就穿衬衫长裤，全量禁裤会误伤，所以按 `clothing` 槽位的品类词开关。

对比图：`docs/screenshots/346_xuanling_outfit_before_after.png`（修复前 / 后两张整板）。

---

## 三、六人对齐评估

对照图：`docs/screenshots/345_xianxia_cards_vs_boards.png`（左设定卡 / 右程序生成板，3×2）。

| 角色 | 对上的 | 还差的 |
|---|---|---|
| 昭雪 | 冰蓝白发、层叠薄纱长裙、羽冠、水晶高跟、冰凤翅形披风、整体冷蓝配色 | 设定卡的深色夜景底 + 冷光质感被 `glow` 提亮，板上更"浅"更亮，少了冰的体量 |
| 沈璃月 | 月白 + 霜蓝双色袍、立领、星月长剑（随身道具格）、素净发冠 | 设定卡的银蓝刺绣纹样与剑鞘细节在板上被简化成纯色面料 |
| 琉璃 | 蓝金舞衣、露腰两件式、金头冠 + 额坠、宝石耳坠、深色长发 | **脸型气质差一档**：设定卡是浓颜、暖调、有轮廓，板上是偏甜的娃娃脸 + 更白的皮；珠宝密度不足 |
| 宋玉 | 青白渐变汉服、披帛、月下竹林氛围的配色、素雅发式 | 层叠纱的通透感在板上偏"实"，设定卡的多层透纱没完全还原 |
| 星魔 | 紫黑纱裙、弯月双角、深紫发、冷紫配色 | **第一版脸型偏娃娃**（浓颜、冷艳感丢失，板底表情格 8 张全是甜妹脸）——见第四节 |
| 玄翎 | 白紫羽衣、羽翼披风、羽冠 + 羽毛耳坠、银紫长发、水晶高跟 | 服装格曾多出裤子（已修）；设定卡的巨型羽披体量在板上略收 |

**共性结论（三档差距）**：

1. **脸部通透度 / 眼神光是达标的**——`glow` 的美型词块 + 亮面主光 + 眼神光在 3D 国风下生效，6 人皮肤都是通透的、眼睛有高光，没有 P14 那种"灰脸"。
2. **统一偏"甜"**——`glow` 的正向词（`delicate refined facial features`）默认往幼态/甜妹推，设定卡里琉璃、星魔这类"浓颜冷艳"角色会掉味。这是**槽位能救的**，不是模型上限（第四节实证）。
3. **配色被提亮一档**——设定卡的深底 + 强冷光在 `glow` 下变浅。若要做"暗调仙侠"，需要配色/光影走 `raw` + 单独打光，或用 `light_grades` 的 `beauty_soft`/`fairy_glow` 收着用。本轮未做该分支实验。

---

## 四、星魔：槽位补「骨相 + 冷感」

第一版星魔（`p15_portrait32_board_2138249137.png`）脸部是标准甜妹脸：圆脸、大眼、唇色粉，与设定卡的"苍白、深眼窝、冷艳"差得最远。**模型没换、风格没换、档位没换，只改三个槽位**：

| 槽位 | 前 | 后 |
|---|---|---|
| face | `pale exquisite face, violet eyes` | `pale porcelain skin with a cool violet undertone, deep-set eyes, refined bony facial structure` |
| face_visual | `violet eyes, delicate features` | `sharp jawline, high defined cheekbones, slender straight nose, cool detached gaze, faint shadow under the eyes, still strikingly beautiful` |
| makeup | `dark violet eye makeup` | `smoky violet eyeshadow, matte pale rose lips, soft cool contour` |

重出（task 1783，`p15_portrait32_board_385462322.png`）：**脸型从圆变长、下颌线出来、眼神变冷、8 张表情格不再是同一个甜妹**，与设定卡的冷艳气质基本对上。对比图 `docs/screenshots/347_xingmo_face_before_after.png`。

> 结论：`glow` 给的是"底子"（通透皮肤、亮眼、亮光），**气质由槽位决定**。浓颜/冷艳角色必须在 `face_visual` 里显式写骨相词，否则默认落甜妹。

**副作用**：星魔这一版服装平铺格变成了 5 件同款裙并排（读作"分层拆解"也说得通，但与其它 5 人的"主衣 + 鞋"不一致）。属模型把"分层"理解成"多版本"，未再追。

---

## 五、复现步骤

```powershell
# 1) 建项目 + 6 角色（直接写库，避免排队 portrait 任务）
cd D:\WFMJ\drama-studio\backend; $env:PYTHONPATH="."
.\.venv\Scripts\python.exe -X utf8 "$env:TEMP\make_xianxia_project.py"

# 2) 逐人出板（每人 8–10 分钟）
$b = @{ project_id = 15; entity_type = "character"; entity_id = 33 } | ConvertTo-Json
Invoke-WebRequest http://127.0.0.1:8766/api/regenerate -Method POST -ContentType application/json -Body $b -UseBasicParsing

# 3) 取产物
#    GET /api/tasks/{id} → result.assets[] 中 kind=base_look 是整板，kind=face_ref 是面部特写
```

任务号：昭雪 1775 / 沈璃月 1776 / 琉璃 1777 / 宋玉 1778 / 星魔 1779→**1783（补骨相后）** / 玄翎 1780→**1782（服装格修好后）**；首轮 1769–1774。

---

## 六、遗留

- 未跑 `xianxia` / `guoman` / `game_cg` 三种风格对照（每种 6 张 ≈ 1 小时）。当前判断：`guofeng_3d` 的 CG 通透感最接近设定卡，但脸部偏 2D 娃娃；`game_cg` 可能更贴"高精 CG 定妆"。
- 琉璃的浓颜/暖调未做同款"骨相补词"实验（星魔已证有效，可直接照做）。
- `glow` 是否应该**自动**给浓颜角色补骨相词（而不是靠人手写槽位）尚未定，属产品决策。
- 项目 15 的数据留着当对照集，未清理旧版本板子。