# P23 玄幻仙侠冒烟 · 问题清单（#359）

- 项目：`project 23`「冒烟P23-玄幻仙侠」，`episode 11`「断剑破阵，虎啸惊雷」
- 画幅 16:9，`style_preset=xianxia`，`genre=xuanhuan_xianxia`
- 剧集规模：剧本 1037 字 / 9 场 / 25 镜 / 91 s（S 级标准 60–180 s）

本清单按"取证 → 定位 → 改代码 → 重启 → 复验"记录。每条含**证据（哪张图/哪段数据）
+ 根因（代码哪一句）+ 修法 + 复验结果**。

---

## 一、已修复并复验

### 1. 剧本过短（29 s，不到 S 级底线）

- 证据：第一版剧本 529 字 / 8 镜 / 29 s。
- 根因：`script_service.SCRIPT_FORMAT_SYSTEM` 只给"结构"，没给"体量"，本地 LLM 按最短路径交稿。
- 修法：两个 system 模板末尾加**字数硬下限**（650 / 600 字、场景 ≥5、必须有对白）；
  `write_episode_script` 首调用后若 `<560 字` 再要一版更长的（prompt 追加【补写要求】，
  `num_predict=2600`，取更长者，失败则沿用短版）。
- 复验：同一大纲 529 字 → **1037 字 / 9 场 / 25 镜 / 91 s**。

### 2. 拆解丢叙事（关键动作整段消失）

- 证据：第一版剧本 s4「墨瞳咬虎妖头颅」、s5「剑刺心脏化金光」在镜头表里消失，
  被替换成"林尘蹬腿站起 / 瞳孔收缩"这类无信息动作。
- 根因：规划模型只"挑好画的"动作，没有任何"必须覆盖全部动作行"的约束。
- 修法（`shot_pipeline.py`）两道闸：
  1. **covers 账**：动作行给全局编号〔n〕，`PLAN_SCHEMA` 增 `covers`，
     `_cover_gaps()` 找没人认领的动作行并要求补规划（最多 1 轮），`_sort_by_cover()`
     按最小号插回叙事位置。
  2. **内容对账**：实测模型会**虚报 covers**（把"咬虎妖 / 刺心脏"都填进去，画面却只有
     "尖牙微张 / 捏剑柄"）。`_beat_gap_detail()` 用 2 字词元比对 brief+subject_action，
     一个特有词元都没命中即判"事实未拍"，由 `_fallback_shots()` 零 LLM 直接造镜头表
     （brief=动作行原文，`covers` 写死该行号），并做血腥词合规替换（头颅→兽首等）。
- 复验：第二版剧本 25 镜里 s2「毒牙锁手腕」、s5「白光炼化虎妖残躯」、s23「剑指咽喉」、
  s24「任务书滑落」全部出现在画面描述里；漏拍账为空。

### 3. 把"构图"当"动作"（视频只能定格）

- 证据：s14 的 `subject_action` = "镇魔司少将上半身占据画面右侧三分之二"，零动作。
- 修法：合流处判据——含"占据画面/位于画面/约占/处于画面/画幅"且不含任何身体动作动词时，
  `act = brief`。
- 复验：编译 + 单元跑通，本轮 25 镜无纯构图动作。

### 4. 角色形态被人形化（黑蛇妖画成魅魔）

- 证据：墨瞳（剧本：盘在林尘肩头、鳞片泛幽光的黑蛇妖）被补全成
  `female, 20s, succubus spirit` + `translucent white silk robe` + 高跟凉鞋。
- 根因：①本地 LLM 对"妖"的先验就是魅魔；②形态约束只在"确认候选"里生效，
  「重铸槽位」这条路没接；③整行匹配会把同一句里另一个人（林尘）也判成妖物。
- 修法（`script_service.py`）：
  - `_NONHUMAN_FORMS` + `_nonhuman_form_hint()` 生成【形态硬约束】（identity 写物种与体型、
    禁人类设定词、clothing 只写真正穿戴物、pose 禁人形站姿）；
  - 判定口径改为**按标点切小句**，同一小句里名字与形态词同时出现才算，且形态词紧跟
    介词（从/被/向/朝/对/给/把/将/替/和/与/于/往）时跳过（"墨瞳从虎妖腹中爬出"的虎妖是宿主）；
  - `prefill_candidates_batch` / `rebuild_slots` / `confirm_candidates` 三处都接；
  - **确定性收口** `_nonhuman_slots_fix()`：本地 4B 怎么劝都不肯丢 `succubus` 这个词
    （带这个词出图必是魅魔女人），所以脚本已定性非人时，直接按判定把人类词从
    identity/appearance/face 里剃掉、把物种锚词放最前、人形站姿换掉、人形衣物删掉。
- 复验：墨瞳三视图 从"白衣魅魔女人"→ **带鳞、长尾、无衣、毒牙**的爬行类妖物
  （`backend/data/projects/23/assets/p23_portrait56_sheet_800492032.png`）。

### 5. 角色卡赤脚

- 证据：林尘重铸后 clothing 写成 `... bare feet`，三视图与所有全景镜光脚。
- 修法：`_slot_footwear_fix()` —— 剧本明写赤脚才保留，否则删掉赤脚说法补鞋
  （前现代 `dark cloth boots` / 现代 `black leather shoes`）；接在 rebuild / prefill 末尾。
- 复验：林尘 = `tattered dark robes, loose pants, worn leather boots`，三视图有靴。

### 6. 同一角色两张脸（少将 vs 镇魔司少将）

- 证据：人物表「镇魔司少将」与对白头「少将:(傲慢)」各建一行（id 57 / 58）。
- 修法：`api.confirm_candidates` 加别名归并（子串/超串视为同一人），跳过建行并同步改写
  全项目 `Shot.characters_json`；返回值增 `aliases`。
- 复验：P23 现场清理为单行，镜头表里不再出现"少将"。

### 7. 户外废墟长出书架、圈椅、条案（室内家具泄漏）

- 证据：场景 17「荒野废墟 [外][夜]」第一版场景板：实木书架 + 满架彩色书籍 + 圈椅 + 条案。
- 根因（两处一起）：
  1. 场景主图提示词**写死** `unoccupied interior space, empty set` —— 户外被当室内布置；
  2. 无条件注入 `signage and shelf labels / flat color blocks for shelves and packaging`
     —— 这两句等于在提示词里引入"货架 + 包装"概念，模型必然画一个货架。
- 修法：`design_board._is_interior()` 判内/外景（同串有"荒野/废墟/露天"优先外景），
  外景改写 `unoccupied open-air location ... no indoor furniture, no bookshelves,
  no armchairs, no indoor walls`；零售那两句只在场景本身是店/市/货架时才写。
- 复验：第三版场景板夜色废墟、石柱/断墙/枯根，无书架无家具
  （`p23_scene17_main_1206915203.png`）。

### 8. 军帐四面通透、看得见云海远山

- 证据：场景 18「镇魔司大帐 [内][夜]」第一版：没有帐壁，四周开阔，云海与群山。
- 根因：仙侠风格锁里的 `sea of clouds and celestial mountains`（以及词库里的
  `misty peaks / immortal realm / pavilion glow`）落进内景，等于把墙拆了。
- 修法：新增 `style_presets.env_scrub(text, interior)`——服装词
  （`flowing immortal robes` 等）与"云海"**一律**剔除，内景再剔远山/仙宫词；
  内景追加 `fully enclosed by walls and a roof, the sky is not visible`。
- 复验：第三版：穹顶星图、朱漆立柱、双层帷幔、兽皮地毡、兵器架、悬浮青铜油灯，
  只在帐门处透出一线远山（`p23_scene18_main_567354503.png`）。

### 9. 外景被塞进"室内层高/桌椅高度"尺度锚

- 证据：荒野废墟提示词里有 `interior ceiling about 2.8-3.0 m, chair seat 0.45 m,
  table top 0.75 m` —— 这正是家具泄漏的第二推手。
- 修法：`real_scale.scene_clause(..., interior=False)` 返回露天参照
  （石块 0.4–0.6 m / 断墙 2–3 m / 成人 1.7 m）。
- 复验：第三版场景板提示词已替换。

---

### 10. 首帧照着"旧外观"出图（角色改版后分镜快照不刷新）

- 证据：s1 首帧里墨瞳还是**白衣长发的魅魔女人**，而角色板早已改成鳞甲蛇妖；
  林尘首帧穿灰麻布衣，角色板是黑袍金纹。
- 根因：`char_looks_json` 是拆解那一刻的外观快照，`backfill_char_looks()` 只在
  "缺人 / 缺年龄锚"时才重算 —— 角色槽位改版后没人触发它，快照就一直冻着。
- 修法：外观拼串是纯本地零成本操作，去掉触发门槛**每次都按当前资产重算再比对**；
  并在 `generate_shot_frame` 出图前调用一次（改版后重出图即生效）。
- 复验：25 镜外观锚全部刷新，s1 变成
  `slim and curvy, ... fully scaled tail and limbs`（无白衣、无高跟凉鞋）。

### 11. 零售货架词写死在通用全景锚里（第二次家具泄漏源）

- 证据：s1 荒野废墟首帧提示词里有 `empty shop floor stretching between the camera
  and the figure`、`the store interior and shelving dominate the picture`。
- 根因：这两句是 P21 便利店 sit-com 的现场补丁，被写死进 `_SIZE_ANCHOR["全景"]`
  与 `_ANCHOR_QUARTER`，于是所有项目所有外景都在提示词里召唤"店面 + 货架"。
- 修法：`_frame_fill_clause()` / `_floor_word()` 按场景类型给词——零售场景才提货架，
  其余场景写"环境本身占据画面，不要店面/货架/货柜"；`_framing_angle_short` 增 `ctx`
  形参，三个组装点都传场景+动作原文。
- 复验：见第 12 条（同批次首帧）。
### 12. 画风跑偏到日式二次元（与写实半厚涂资产板断裂）

- 证据：s1 首帧第一版出成赛璐璐平涂、眼睛高光、发丝成片，和人物三视图的厚涂写实完全不搭。
- 修法：`style_presets.SHOT_STYLE_SHORT["xianxia"]` 从 `chinese fantasy illustration` 扩成
  `..., thick painterly brushwork, semi-realistic proportions, painted shadows,
  not anime cel shading, not flat colors`。
- 复验：本批（task 2387）首帧。

### 13. 非人角色被"否定式"描述喂出衣服（白衣泄漏）

- 证据：墨瞳（蛇妖）首帧穿白衣、脚像高跟；提示词里写着 `no clothing` / `not humanoid` / `no limbs`。
- 根因：否定式会把名词本身喂给模型（提到 clothing 就画 clothing），四版资产板里
  "白衣+长裙"反复出现。
- 修法：`_NONHUMAN_EN` 全表改写为**纯肯定式**（只写 `scaled reptilian body`、
  `long tail`、`clawed hands` 这类正向形态），不出现任何衣物/肢体否定词；
  同时 `_nonhuman_slots_fix()` 做确定性收口：把人类词从 identity/appearance/face 剃掉、
  物种锚词置前、人形站姿换掉、人形衣物删除。
- 复验：墨瞳 identity → `fanged serpent demon, scaled body with a long tail, clawed hands`。

### 14. 单镜构图把主体打出画外（画面正中一只巨拳）

- 证据：s2 首帧：画面中央一只巨大拳头，被击者整个人在画外；提示词含 `empty shop floor`
  `the store interior and shelving dominate the frame` 这类零售语汇。
- 根因：接地比例句（`GROUNDED_*`）把 retail 场景词写死进通用尾巴，任何镜都在召唤"店面与货架"。
- 修法：`prompt_optimizer` 新增 `_TAIL_V5`（中性环境句）、保留 `GROUNDED_BODY_V4/TAIL_V4`
  进迁移表（旧提示词可整体认领升级），`GROUNDED_BODY = GROUNDED_HEAD + _TAIL_V5`；
  `_SIZE_ANCHOR["全景"]` 的 `{fill}` 占位 + `_frame_fill_clause(ctx)` 按场景给词。
- 复验：25 镜提示词里 `store` 只剩 `no store counter` 这类否定残句，不再有"货架主导画面"。

### 15. 手部畸形（多指/指节融合）

- 证据：s4 首帧手持物特写，手指数目与关节明显错误。
- 现状：负向词里已有手部条目，但仍会出。**本轮未修**，待视频/成片阶段用 frame_qc 兜住 +
  局部重出（inpaint）解决。
### 16. 部位特写把"只有手"的画面塞满两个人（画面正中一只巨拳）

- 证据：s2 首帧第一版——画面正中一只占 45% 的巨拳，被抓的人被裁出画外，背景凭空长出云海与远山。
- 根因（三处叠加）：①动作写的是「利爪**扣**住手腕」，`_wrist_grab` 动词表只有攥/抓/握/掐，
  于是掉进 `_grip` 分支变成"一只攥紧的拳头"；②该分支写着 `the two hands fill the frame`；
  ③`_multi_layout_hint` 仍往"只有手"的镜里注 `only two people in frame, male 20s at left,
  fanged serpent at right` 与轴线句——两句互相抵消。
- 修法：动词表补 扣/钳/箍/锁/擒/扼/拽；手腕档改成"抓着的那只占约四分之一、两条前臂与袖口
  从画缘对向入画"；`_part_shot_vars` 全分支带 `part_only`，并在**组装前**判出来置空
  `characters` / `layout` 两个槽（旧写法是组装后塞 flag，实测无效）。
- 复验：25 镜重组装后 s2 里 `only two people` / `at left` / `at right` 全部消失。

### 17. 同一角色跨镜性别漂移（s1 女形、s2 男形）

- 证据：s1 与 s2 的墨瞳一个是女性鳞身、一个是有胸腹肌肉 + 腰布的男性躯干。
- 根因：剧本全篇没写"她/女"，`_HUMAN_WORDS` 为了压 succubus 会把 female/male 从 identity 剃掉，
  站位 tag 又只取 looks 前两词（`fanged serpent`）——三处都不带性别，模型每镜自己挑。
- 修法：**形态可以非人，性别必须恒定**。`_nonhuman_slots_fix` 末尾（剥离之后）补一条性别锚，
  剧本明写雌/母/女 或 雄/公 时以剧本为准，否则取资产板已确立的默认；`_tag` 取词优先级改为
  "性别词 > 物种词 > 前两实词"。
- 复验：墨瞳 identity → `female fanged serpent demon, ...`。

### 18. 同一场戏的天空不连续（s1 夜雨泥地，s2 云海明月远山）

- 证据：两镜同属「荒野废墟 [外][夜]」，天光与天气完全不是一场戏。
- 根因：`env_scrub` 只做到"不再说 sea of clouds"，模型按仙侠题材先验自己补上云海与远山。
- 修法：新增 `_sky_guard()`——废墟/荒野/山道/村镇这类**近地外景**追加
  `no sea of clouds, no floating peaks in the distance, no misty mountain ridges`。
- 复验：s2 提示词尾部已带该否定，待本批出图确认画面。

### 19. 内景反过来漏天（军帐后墙敞开、看见雪山云海）

- 证据：s8 / s10 都是「镇魔司大帐 [内][夜]」，背景敞开着一大片雪山云海。
- 根因：`fully enclosed by walls and a roof` 这句只写在**场景板模板**（`design_board`）里，
  分镜提示词从来没带过；模型按仙侠先验把后墙去掉了。
- 修法：`_sky_guard` 增内景分支——补 `the space is fully enclosed by walls and a roof,
  the sky is not visible, only one narrow doorway closed by a felt curtain,
  no landscape inside the room`。

### 20. 内景被压成黑底剪影（s7 / s9 只有两个人浮在黑场里）

- 证据：s7、s9 帐内两两对峙，背景纯黑，穹顶帷幔地毡全没了。
- 根因：两镜 light 槽是「冷蓝主光 + 高反差 + 剑光强补」，夜景内景只有冷蓝侧光时，
  环境细节全掉进黑里；再叠一句"人只占画面三分之一"，模型索性只画人。
- 修法：同一处内景句补"the interior is lit and readable, warm bronze oil lamps,
  carved beams and draped fabric clearly visible"。

### 21. 手部畸形（s4 伸手镜五指粘连、s5 手与剑融合）

- 现状：负向词与正向解剖锚都在，但"伸手/握剑"这类镜仍出粘连。
- 判断：当前底模的手部上限，靠提示词到顶了。下一轮应走**局部重出（inpaint）+ hand_qc 拦截**，
  而不是继续加形容词。


---

| # | 问题 | 状态 |
|---|---|---|
| 1 | 林尘 identity 仍是 `rogue assassin`（剧本是宗门杂役弟子） | 未修：`_PREFILL_RULES` 的"身份词不许升级"只对新补全生效，已有行不重铸就不变 |
| 2 | 墨瞳仍是"有尾的类人躯干"，不是纯蛇形 | 部分修：物种锚与鳞/尾/毒牙已对，但底模对"妖"的先验仍偏人形；需专用蛇形版式 |
| 3 | Scene 16「废弃虎穴」已废但仍留在资产库 | 未清 |
| 4 | s12「林尘手持任务书」疑似道具归属错误（应为少将持有） | 待核 |
| 5 | 场景板里"书架/货架"模板词的历史污染（P21 场景 14 等） | 仅新生成生效，旧图未重出 |
| 6 | 手部畸形（s4 多指/融合） | 未修，待 frame_qc + 局部重出 |
| 7 | 非人角色仍偏人形躯干（底模先验） | 需专用蛇形版式，本轮未做 |

---

## 三、复验命令备忘

```powershell
# 重启（PowerShell 的 Invoke-* 会把 shell 打崩，HTTP 一律用 python urllib）
$py = "D:\WFMJ\drama-studio\backend\.venv\Scripts\python.exe"
$c = Get-NetTCPConnection -LocalPort 8766 -State Listen; if ($c) { Stop-Process -Id $c.OwningProcess -Force }
Start-Process $py -ArgumentList "-m","uvicorn","app.main:app","--host","127.0.0.1","--port","8766" `
  -WorkingDirectory "D:\WFMJ\drama-studio\backend" -WindowStyle Hidden
```| 8 | s5 首帧永远是**白袍**（林尘应为墨黑袍），连续 3 轮复现 | 本轮定位到根因：该镜提示词**一条服装锚都没有**（只有 `blinding white light`），服装全靠参考图 → 模型按白光先验给白袍。修法：特写/近景镜补 `wearing the same ink-black layered hanfu as image_1`（待定） |
| 9 | s5/s3 云海 + 明月回涌（`no sea of clouds / no moon` 已进 neg） | 未修：Qwen 对 neg 的服从度低，`_sky_guard` 只能靠正向改写压制，需换措辞或换镜位 |
| 10 | 全景"人占画高 ≤1/3"做不到 | 平台期：纯文本最好 49%，下一步改喂全身立绘 / previz 深度控制 |
