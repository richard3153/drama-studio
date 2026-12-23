# #362 角色衣橱（8 套服装）+ 全景优先喂全身立绘

两条同轮需求：

1. **全景优先喂全身立绘而不是胸像特写** —— 原来 `_outfit_ref_for` 想按「同版 hash」反查立绘
   （`p7_portrait5_face_<ver>` ↔ `p7_board_front_<ver>`），但 P23 立绘命名是
   `p23_view_front_00001..4.png`，不带 hash，永远查不到 → 全景镜一直拿到的是胸像特写。
2. **在角色「三视图 + 特写」图旁边再加一组关联角色的 8 张服装图**，用于不同场景换装。
   像场景设计图组合那样，是角色资产的第二块。

---

## 一、立绘反查与参考图排序

### 1. 落账索引（唯一精确关系）

生成三视图时（`asset_service.generate_portrait_composed` → `_compose_turn21` 之后）写
`ASSETS_ROOT/{pid}/assets/_view_index.json`：

```json
{ "55": {"front": ".../p23_view_front_00001_.png", "side": ..., "back": ...,
         "sheet": ".../p23_portrait55_sheet_1666678432.png",
         "face":  ".../p23_portrait55_face_1666678432.png"} }
```

索引有顺序好处：三视图是「正 → 侧 → 背 → 拼版 + 特写」按序出的，靠 mtime 猜 side/back
会错位（首轮就把 56/57/59 的 side 配错了）。P21/P22/P23 共回填 13 条。

### 2. `_outfit_ref_for(face_path)` 三级

1. **索引**：`_view_index_read(dir)` 命中 face → 直接取 front。
2. **同版 hash**（兼容老项目）：`p7_portrait5_face_<ver>` → `p7_board_front_<ver>`。
3. **mtime 兜底**：同目录 `*view_front*.png` 里取「生成时间最接近、且不晚于脸图」的那张
   （20 分钟窗口）。

关键判据修正 `_is_single_standing(cand)`：原为 `w < 600`，而三视图单视角出图是 **640×960**，
正好被自己排除——「全身立绘」这条支路在 640 档项目里从来没生效过。新判据
`w <= 900 and h > w * 1.1`（2520/1480 宽的拼版被排除）。

### 3. 按景别排序

`_refs_for_name` 返回顺序改成看景别：

- 全景/远景（`_WIDE_SIZES`：全景 / 远景 / wide / establish / long shot / full shot）→ `[立绘, 脸]`
- 其余 → `[脸, 立绘]`

并优先吃「本镜手动换装」：`ref_overrides_json[角色名]` > 脸锁反查立绘 > `_latest_front_board`。

`_prefer_outfit_first(refs)` 兜底：只在「第一张不是竖版立绘、第二张是」时交换，日志
`[#362] 全景优先：立绘 X 提到 image_1（脸 Y 降为 image_2）`。

### 实测

P23 s3（shot 144，全景单人）以合成图为底图精修：人占画高 **47% → 45%**。
**没有到「≤1/3」。** 结论：纯文本 + 参考图顺序对 Qwen 的景别控制在 ~45% 附近到平台期，
再往下要么改合成图（景别在合成图阶段锁死），要么走 previz 深度控制。参考图换序本身是
对的（少掉的 2 个百分点是它带来的），但别指望它单独解决 1/3。

---

## 二、8 套服装

### 设计

不做「平铺衣物图」——分镜要的是「这个人穿着这套衣服」，平铺进首帧只会画成一堆布料。
每张都是：**同一张脸、同一体型、同一画风、立姿正面全身、纯浅灰影棚底**，可直接当
首帧/合成图的换装参考。

两套时代词表（`WARDROBE_ANCIENT` / `WARDROBE_MODERN`），key 固定 8 个：

| key | 古代 | 现代 |
|---|---|---|
| daily | 日常常服 | 日常便装 |
| battle | 战斗劲装 | 行动装备 |
| formal | 礼宴华服 | 正装礼服 |
| night | 夜行黑衣 | 夜行黑衣 |
| sect | 宗门制服 | 职业制服 |
| worn | 粗布旧衣 | 旧衣磨破 |
| cloak | 厚裘斗篷 | 长风衣 |
| inner | 寝衣内衫 | 家居服 |

- 时代判定 `_era_of`：先问 `prompt_optimizer._premodern({scene_name, image_prompt, characters})`
  → 中文/英文服装词兜底 → 项目 `style_preset` 含 xianxia/wuxia/guofeng/ancient。
- 色系 `_palette_of`：从角色 clothing/appearance/identity 抽颜色词（默认 `deep ink and off-white`），
  8 套与角色原设定同色系，避免「一人八色」。

### 生成通道（踩了三轮）

| 版本 | 通道 | 结果 |
|---|---|---|
| v1 | `char_qwen_edit_multi.json`（Edit-2511 FP8，staged 19.5GB）+ 2 图 | 8G 卡 **18~30 s/it**，20 步 6~10 分钟/张；第二张起 RAM/VRAM 反复换页，**卡死不返回** |
| v2 | `char_qwen_img2img.json`（Qwen-Image 2.1 int8，~75s/张），init=立绘 denoise 0.6 | 快，但 **0.6 去噪把立绘底子里的仙山、云雾、背后长剑整片带过来**，衣服还是原来那件 |
| v3（采用） | `_qwen_t2i`（纯文生图 + 2 张参考图） | ~75~115s/张，背景/构图/服装全部由文字重建，身份由 image_1/image_2 锁 |

### 参考图顺序

`imgs = [face, front]`——**脸裁图当 image_1**，立绘当 image_2。Qwen 对第一张参考图权重明显更重，
反过来（立绘在前）重出夜行黑衣时脸直接换成了另一个人（asset 3229 那一版）。

### 负向词

`_WARDROBE_NEG` + `_era_neg(era)`。两条硬教训：

1. **负向里堆「脸」相关词会把脸画成空白椭圆。** 第一版负向同时含 `different face` +
   `face covered / veil over the face`，正负互相拽，asset 3230 是一张**没有五官的白椭圆**。
   现在负向只留「换人 / 多余人 / 画幅 / 排版」四类，服装问题全靠正向词条解决。
2. **时代感必须靠负向硬压。** 古代夜行衣词条里写「胸前一对手工布带」，模型照样画成
   现代战术背带 + 钉扣皮带 + 军靴（asset 3224）。`_era_neg("ancient")` 补
   `modern tactical gear, nylon webbing, plastic buckles, D-rings, zippers, cargo trousers,
   combat boots, tactical vest, shoulder holster, wristwatch`。

### 文件名与槽位

`p{pid}_wardrobe_{cid}_{slot:02d}`，`slot` 来自 `_WARDROBE_SLOT`（固定 key→序号）。
**不能拿循环下标**：`keys=["night"]` 时循环下标是 0，夜行衣被写成 `_01`，和日常常服撞名。

刻意不含 `_face` / `_portrait` / `_board`，避免被 `_qwen_frame` 里「部位/物件特写撤脸」的
关键词过滤器误删。

### 取消要真停

任务被置 `cancelled` 后，旧协程曾继续把剩下 7 套全排进 ComfyUI 队列（上一版实测：取消后
仍有一张 20 s/it 的孤儿作业占满 GPU）。循环顶部加 `db.refresh(task)` 判 `cancelled/failed`
即 return。

---

## 三、API 与前端

| 端点 | 说明 |
|---|---|
| `GET /api/characters/{cid}/wardrobe` | 返回 8 套（按 key 去重保留最新，按古代顺序排） |
| `POST /api/characters/{cid}/wardrobe` | body `{redo, keys?}`；`redo=false` 只补缺的 key，八套齐时返回 `{"task_id":null,"skipped":…}` |
| `POST /api/shots/{sid}/outfit` | body `{path}`，写该镜 `ref_overrides_json[首个角色名]`，传空串取消；**复用既有手动参考通道，只对本镜生效** |

`/api/shots/{sid}/refs` 的 `characters[]` 每条新增 `outfits`（过滤文件不存在的）。

前端（`App.jsx`）：

- `WardrobeModal`：资产页角色卡左上「👗 服装」→「🎽 补齐 8 套 / 🔁 全部重出」，轮询进度。
- 分镜页「参考溯源」每个角色块下「👗 换装」一行缩略图，点一套即 `POST /shots/{sid}/outfit`，
  在用的一套描金边 + 标注「（本镜在用）」。

队列：`queue._GPU_TYPES` 加 `character_wardrobe`，`api._run_task` 派发表同名接线。
端点必须是 `async def`——同步 `def` 里 `spawn_bg()` 会抛 `no running event loop`。

---

## 四、已知限制

- 8 套脸的一致性：单张 832×1216、两图参考，同一角色不同套之间会有「同一个演员不同角度」
  级别的偏差；要求严格同一张脸时需要人工挑（每套重出一次的成本 ~2 分钟）。
- 衣橱出图不经过 QC，没有手部/比例检测。
- 全景「人占画高 ≤1/3」仍未达成，见上文实测。