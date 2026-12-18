# 实物比例锚库（#318）

目的：让「这东西到底多大」不再由模型随机决定。常用物品、建筑场景、人体比例各有一组
**真实世界的正常区间**，在三条链路上复用同一份数据：

| 用途 | 位置 | 效果 |
| --- | --- | --- |
| 道具设计板 | `design_board.prop_part_prompt` → `real_scale.object_clause()` | hero/ortho 格写入「a pocket watch is 4–5.6 cm across, coin-sized」 |
| 场景设计板 | `design_board.scene_part_prompt` → `real_scale.scene_clause()` | 主视角/第二角度写入「ceiling 4–9 m、roller door 3–5 m、成人 1.7 m」 |
| 角色三视图 | `style_presets.character_view_prompt` → `real_scale.person_clause()` | 7.5 头身、头高 = 身高/7.5、肩宽 2 头宽（chibi 等风格化预设跳过） |
| 首帧道具尺度 | `character_bible.prop_size_class()/prop_scale_clause()` | 设定没写尺寸时按锚库补真实 cm，再换算成「占身高几分之几」 |
| 全景首帧 | `shot_service` 提示词组装 → `scene_clause()` | 门 2.1 m / 层高 2.8–3.3 m，防止门画成半人高 |
| 质检 | `frame_qc._prop_expect()` → `prop_size_class()` | 用同一条边界判"道具是不是画大了" |
| 查看 | `GET /api/scale-anchors?q=&kind=`；⚙️ 配置 → **实物比例锚** | 78 条可搜索 |

代码：`backend/app/services/real_scale.py`（纯函数、无网络、无 DB 依赖）。

## 数据来源

| 类别 | 数值 | 出处 |
| --- | --- | --- |
| 人体头身比 | 成人平均 7.5 头身，理想 8 头身；腿长 3.5–4 头、臂长≈3 头、手长≈脸长 | Wikipedia *Body proportions*（现代人体绘画惯例，Polykleitos/Richer 体系） |
| 头高比例 | 头高/身高 0.097–0.153（均值≈0.13，约 7.7 头身） | Mather G. *Head-body ratio as a visual cue for stature*, Perception 2010（4,789 名男性实测） |
| 成人头身 | 正常 7–7.5 头长，时装画 8–10 头长 | 清华大学出版社《时装画的人体比例》第 3 章 |
| A4 / A5 | 210×297 mm / 148×210 mm，比例 1:√2 | ISO 216 |
| 居民身份证 | 85.60×54.00×1.00 mm，圆角 R3.18 | GA 458-2013《居民身份证质量要求》 |
| 门洞 | 优先尺寸高 2100/2200/2300 mm，卧室门宽 900/1000 mm | 地方标准《住宅设计标准》门优先尺寸表 |
| 室内净高 | 卧室净高 ≥2.40 m，局部 ≥2.10 m；灯具底距地 ≥2.10 m | GB 50096《住宅设计规范》、JGJ 367-2015 |
| 家具 | 单人床 2000×800×450、双人床 2000×1500×450、书桌 900–1200×500–600×700–800、衣柜高 ≥1800 | GB/T 3328-2016、地方《全装修住宅室内装修设计标准》表 1 |
| 常见家具 | 沙发 126–196 cm、餐桌高 75–78 cm、茶几 60–135 cm | 室内设计常用尺寸手册 |
| 怀表 | 表径 4.5–4.7 cm、厚 1.0–1.2 cm；故宫大表直径 6 cm | 商品参数标注 / 故宫博物院藏品说明 |
| 眼镜 | 镜片 4.3×3.2 cm、镜盒长 14 cm | 故宫博物院「金丝眼镜」藏品说明 |
| 钞票 | 155×77 mm | 人民币第五套 100 元券 |

其余条目（手机 14–17 cm、纸杯 7.5–12 cm、背包 45 cm、汽车 4.3–5.2 m、公交车 9–13 m、
仓库层高 4–9 m 等）按同类商品的公开规格区间取值，写在 `Anchor.src` 字段里。

## 人工核对

```powershell
cd D:\WFMJ\drama-studio\backend
.\.venv\Scripts\python.exe ..\tools\_scale_selftest.py
```

输出会打印每条样例命中的锚、边界区间，以及真正写进提示词的那句英文。

## 已知边界

- 只覆盖「有稳定公开尺寸」的常见物；抽象道具（碎片、不明包裹）查不到锚，沿用原有
  类目先验（hand / sheet / large 三档），不会因此误判。
- 中文别名按子串匹配、取最长命中，`笔记本电脑` 不会退化成 `笔`，`书桌` 不会命中 `书`。
- 场景数值是"层高/门高"这类硬参照，不描述美术风格；风格仍由风格锁负责。

## 实测记录（P16 s2 近景托怀表）

| 版本 | 提示词里有没有 cm 尺度句 | 画面里怀表的样子 |
| --- | --- | --- |
| `p16_s2_first_00004_` | 没有 | 几乎占满整只手掌，像一块怀表大小的饼 |
| `p16_s2_first_00005_` | 有（`(real size 4-5.6 cm), no larger than the palm of one hand`） | 正常怀表大小，约为掌宽的三分之一 |

**尺度句没进提示词的根因（已修）**：`shot_service._prop_scale_tokens` 的准入条件原先只有
`_prop_in_action(subj, act)`，而 `_prop_in_action` 用的是 `re.findall(r"[a-z]{4,}")`，
只认英文关键词——中文道具名（怀表 / 碎片）永远匹配不上，于是整条尺度句被丢弃。
现补两条：道具名中文子串出现在 `subject_action` 里也算命中；`prop_scale_clause` 在
槽位为空、只剩中文描述时改用锚库英文名当主语，避免把中文原样塞进英文提示词。

判定口径：首帧里道具的最大尺寸不应超过「掌长」（约 18–19 cm）的锚库上限，且近景中
道具占画面面积不应与人物头部相当。人工复核即可，不纳入自动 QC 分数。

## 可编辑层（#319）

锚库分三层，查找时合成为一张表：

| 层 | 位置 | 说明 |
| --- | --- | --- |
| 手工条目 | `backend/app/services/real_scale.py` 的 `OBJECTS` / `SCENES` | 78 条高频道具与城市/室内场景，逐条带来源 |
| 批量条目 | `backend/app/services/real_scale_families.py` | 按真实规格系列生成（纸张 ISO 216、邮政纸箱、鞋码、屏幕尺寸、DN 管径、门窗洞、家具、车辆、家电、乐器、动物……） |
| 用户层 | `backend/data/scale_anchors.json` | 前端改的值。`overrides` 存内置条目的改动、`custom` 存新增、`deleted` 存隐藏 |

合计 **920 条**（872 物品 + 48 场景）。用户层改动立即重建倒排索引，不需要重启后端。

接口：

```text
GET    /api/scale-anchors?q=&kind=&page=1&size=50   分页列表（size<=0 全量）
GET    /api/scale-anchors/match?text=怀表           看命中哪条 + 即将注入的句子
POST   /api/scale-anchors                           新增（id 可选，自动生成）
PUT    /api/scale-anchors/{id}                      改值（zh/en/lo/hi/typ/hint/src/kind）
DELETE /api/scale-anchors/{id}                      删除（内置=隐藏，可恢复）
POST   /api/scale-anchors/{id}/restore              内置条目恢复出厂值
POST   /api/scale-anchors/import                    {"csv": "..."} 或 {"rows": [...]}，replace 可选
GET    /api/scale-anchors/export?fmt=csv            导出 CSV / JSON
```

前端：⚙️ 配置 →「实物比例锚」。表格里名称、下限、上限、典型、参照、来源都能就地改，
改过的行会高亮；有「＋ 新增 / 保存 / 删除 / 导入导出 / 分页」。

### 关于 10,000 条

现库 919 条，是"每个都能核对来源"的量级。再往上加只有两条路：

1. **导真实规格表**（推荐）：国标件尺寸表、电商 SKU 规格、道具库清单，做成
   `zh,en,lo,hi,typ,hint,src,kind` 的 CSV，一次 `import` 即可灌到任意条数，
   建议把 `src` 写成"来源+批次"，方便整批回滚。
2. **按规格系列自动展开**（如 M2~M24 每种长度、6000 系列每个内径）：能迅速堆到万条，
   但这类条目对画面帮助很小，且会稀释"最长别名命中"——除非明确要，不默认展开。

匹配是"最长别名优先"，所以灌进来的条目别名要写具体（"18寸行李箱"而不是"箱"），
否则会抢走更准确条目的命中。总条数与自定义条数在配置面板顶部实时显示。
### 配置页检索与分页（#320）

- 搜索：输入即查（260ms 防抖），走后端 `q`，按"中文子串 / 英文词边界"匹配，回到第 1 页。
- 筛选：类型下拉（全部 / 只看物品 / 只看场景）与搜索叠加生效。
- 分页：每页固定 100 条，页码条按 10 页一组渲染（`pageRange`），带 `‹ 上一页` / `下一页 ›`
  与夹页文案"第 X / Y 页 · 每页 100 条 · 共 N 条"。
- 摆放：分页条放在表格**上方**、表格包进 `.cfg-scale-wrap`（`max-height:58vh` 自滚、表头 sticky），
  否则 100 行会把分页条顶出模态框可视区。
- 顺手修掉一个真 bug：手工条目 `carton_1`（1号纸箱/大纸箱 50–55cm）与邮政系列生成的
  `carton_1`（51.9–53cm）**id 重复**，落在同一页时 React key 冲突会多渲染一行（100 行显示成 101 行），
  全库 920 条里只有 919 个唯一 id。已删掉手工那条、把"大纸箱"别名并入邮政条目，
  现库 **919 条**、id 全唯一。
