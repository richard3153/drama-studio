# #329 P18 分镜"各演各的"修复与实测

> 投诉原话：**「冒烟 P18-电影写实-盗墓，所有的分镜完全没有关联性，各自演各自的，没有叙事逻辑，没有承接，完全不知道发生了什么。」**
> 本文记录根因（数据库实证）、四处代码改动、以及改动后在同一集（P18 ep5《流沙下的第一层谎言》20 镜）上的实测。

---

## 1. 为什么"每镜各演各的"——三层原因，逐层实证

### 层一：承接文案是空的

`shots.continuity_guidance` 在修前 20 镜里**全部是机位模板句**：

```
same staging as the previous shot; keep Chen Jiujin on frame left and the other
subject on frame right, camera stays on one side of the 180-degree line
```

`prev_summary` 的上一镜动作只在 `action` 是**纯 ASCII** 时才取用，而拆解产出的是中文动作 → 判定失败 → 退化成
`continuous scene from the previous shot, same location…`。
结果：**20 镜里有动作承接的 0 镜**。程序从来没有告诉模型"上一镜结束在什么姿势、手里拿着什么"。

### 层二：拆解本身缺因果

| 镜 | characters | subject_action | 问题 |
|---|---|---|---|
| s5 | `[]` | 无角色动作 | 空镜 |
| s6 | `[]` | **手握着铁锹疯狂挖掘** | 无人无道具，却写"手在挖土"——无主的手 |
| s7 | `[]` | 铁锹挖出半截发黑白骨 | 谁在挖没有主体 |
| s8 | `[]` | 白骨悬浮旋转 | 凭空出现 |

`transition_in` 机械混用 `match_cut / hard_cut`，没按"是否同一连续动作"判定；
`props_json` 多为 `[]`，道具首次入画没有任何铺垫。

### 层三：生成侧没有任何像素级约束

修前 `needs_end_frame` 几乎全 0、`end_frame_path` **全空** → 每镜都是单帧 i2v 自由演化。
镜头与镜头之间**没有任何一帧是相连的**，"各演各的"在物理上就成立——
文本再怎么写承接，画面也不会真的接上。

---

## 2. 四处修法

### ① 承接句改成"上一镜的结束状态"（`backend/app/services/continuity.py`）

- `en_act` 优先取翻译层 `_en.action`（中文动作翻译后的英文），不再只认 ASCII。
- `prev_summary` 新文案：
  `continues directly from the previous shot, which ended with: <上一镜 state;action，90 字>; pick up the same pose, same hand position, same props, same light and same character look`
- 新增**入口/出口**成对字段：`entry_state`（本镜入口=上一镜出口）/ `exit_state`（`ends with: …`），
  以及给中文界面用的 `entry_state_cn` / `exit_state_cn`。
- 占位动作（`无角色动作 / 无动作 / 静止`）不再被当成"上一镜在做什么"（`_real_act()`）。

落库：`shots` 新增 4 列（`db.py` 迁移 + 模型 + `api.py` 序列化），`script_service` 组装写回时同步写入。

### ② 拆解 prompt 加"叙事链自检" + 孤儿动作闸门

`script_service._breakdown_scene` 的要求段新增硬约束：

1. 同场相邻镜不许重复起手（"举起手"连写两镜 = 观众看到举了两次）；
2. 新道具/新人物第一次入画必须有上一镜铺垫，禁止凭空出现在画面中央；
3. **characters 为空（空镜）时，subject_action 不许出现手/手指/握/抓/提/拖等需要人的动作**；
4. 连续动作用 `match_cut`，只有真换时间/空间才 `hard_cut`。

代码侧新增 `shot_consistency.fix_orphan_action()`（三闸门的第四道）：
`characters` 为空但动作含肢体词 → ① 继承上一镜的人 → ② 退到全片首个出场角色 → ③ 一个角色都没有就改成环境动作。
文案也做了打理：`手握着铁锹…` → `陈九斤双手握着铁锹…`（不留"陈九斤的手握着"这种别扭句）。

同一套闸门**在 `rebuild-prompts` 路径也跑**（只跑不删镜的三项：越界/孤儿/定帧）——
否则老项目点"重组装提示词"会把错误原样保留。

### ③ 视频层：本镜尾帧 = 下一镜首帧（`shot_service._continuation_end_frame`）

同 episode、idx 紧邻、**同场**、人物有交集且人数差 ≤1、景别跨度 ≤1 档（wide/mid/close）、下镜首帧存在、
**且下镜首帧自己没被判 QC fail**
→ 把下镜首帧当本镜 `end_image`，走**双帧 i2v**。

最后那条是跑完端到端才补上的：s13 原本接了 s14 首帧，而 s14 首帧的质检结论是
"画面是分格拼版（约 2 格），不是单幅镜头"——拿废帧当尾帧，等于把拼版格线往 s13 末段拉。
补判据后命中从 6/20 收到 5/20（s2 / s7 / s10 / s18 / s19），s13 退回单帧。
判据放宽过一次：首版要求"景别同族 + cast 完全相同"，P18 只命中 1/20 镜——正常剪辑语言（全景→近景→特写）几乎永远接不上；
放宽到"跨度 ≤1 档 + 人有交集"后命中 6/20，剩下 14 镜是不同主体的正反打/空镜/跨场，本来就不该硬接。

双帧会同时改三处口径：
- `has_end` 纳入接续判定（决定提示词用"首尾帧"措辞）；
- 不再受单帧 49 帧封顶（有尾帧约束不会末帧跑飞）；
- H3 / Wan 两条模板分支都接（H3 `LoadImage@1.image`，Wan `WanFirstLastFrameToVideo.end_image`）。

### ④ 分镜页把承接摊开（`frontend/src/App.jsx`）

卡片新增一行 **`切入：… / 转出：…`**（中文，hover 看英文原文），紧跟在 #323 的"↑ 上一镜 / ⇢ 接法 / ⇢ 下一镜"承接条下方。
只看一张卡也能读出"从哪接上、交到哪去"。

---

## 3. 实测（同一集，改动前后对比）

| 指标 | 修前 | 修后 |
|---|---|---|
| `continuity_guidance` 含动作承接 | 0 / 20 镜 | 17 / 20 镜（另 3 镜是跨场首镜） |
| `entry_state` / `exit_state` | 字段不存在 | 20 / 20 镜全部有值（中英各一份） |
| s6 无主的手 | `characters=[]`，`手握着铁锹疯狂挖掘` | `characters=["小满"]`，`小满双手握着铁锹疯狂挖掘` |
| 可走双帧接续的镜 | 0 / 20 | 5 / 20（s2 / s7 / s10 / s18 / s19；s13 因下镜首帧 QC fail 被剔除） |

`prev_summary` 实际落库样例（s3）：

```
continues directly from the previous shot, which ended with: as Chen Jiujin leans back and
retreats while Xiao Man points into the dark; pick up the same pose, same hand position,
same props, same light and same character look
```

界面证据：`docs/screenshots/p18_cont_bridge.png`（分镜页，每张卡下方的"切入/转出"两行）。

### 3.1 视频端到端：尾帧确实交给了模型，但 turbo 档收敛偏弱

不止看数据库，跑了真视频：`POST /api/shots/46/video {"duration":4}`（s13）→ task 1988，
15:36 起跑 / 15:54 完成，模型自动选 `vid_h3_turbo`，产物
`p18_s13_video_00002__lc.mp4`（4,193,305 B，960×544@24fps，107 帧，4.46 s，meta `end_frame: true`）。

**接线层是对的**（ComfyUI `/history` 里这条 prompt 的原始输入）：

```
110 LoadImage  drama_studio_in/p18_s13_first_00006_.png   → H3.first_frame
111 LoadImage  drama_studio_in/p18_s14_first_00002_.png   → H3.last_frame
104 MiniMaxH3ImageToVideo  width=960 height=544 length=107
```

首帧、尾帧、帧数三项都对得上，说明"本镜尾帧 = 下镜首帧"真的进了采样图，不是只写了日志。

**画面层偏弱**：`docs/screenshots/p18_s13_cont_endframe.png` 三联（新片末帧 / s14 首帧 / 旧片末帧）。
新片末帧仍是"陈九斤举灯半身"，没被拉到 s14 那张青铜灯静物特写——考虑到 s14 首帧本身是 QC fail 的拼版废帧，
模型"没被拉过去"反而是好事；但这也说明 **fl2v_turbo 4 步 LoRA 对 last_frame 的收敛力很弱**，
双帧接续在这档上只能保证"同人同场同光"，保不住"末帧构图精确等于下镜首帧"。
要像素级接缝，得用非 turbo 档（`vid_h3_int8` 全步数）或对末帧做 anchor 重采样，这一轮没做。

---

## 4. 边界与已知限制

- **接续不是万能胶**：不同主体的正反打、空镜插入、跨场切，判据会主动拒绝接续（硬接会把 A 的脸拉到 B 身上）。
  这类镜要靠"动作接戏/视线匹配"的文本承接，不是像素承接。
- **同场多主体来回切**时（s15↔s16↔s17 小满/空镜/陈九斤），仍只能靠文本承接 + 观众剪辑经验。
- **双帧接续的收敛力受模型档限制**：turbo 4 步只能保"同人同场同光"，别指望末帧构图精确落到下镜首帧
  （见 3.1）。真要像素级接缝，得走全步数档或末帧 anchor 重采样，本轮未做。
- **接续判据依赖 QC 结果**：下镜首帧判 fail 就不接，所以"先出首帧并质检、再出视频"这个顺序要守住；
  跳过质检直接批量出视频时，废帧会顺着尾帧链传下去。
- 拆解层的老问题（s5 空镜 `action=无角色动作`、s8 白骨凭空出现）本次只做"兜住"（补主体/改环境动作 + 提示词约束），
  **没有重写这一集的拆解**；新项目会从 prompt 层一次写对。
- `docs/screenshots/p18_cont_bridge.png` 里的 `#8` 仍标"质检不通过：画面里多出镜头卡没写的东西：骨头"——
  这是**修前**首帧的历史质检结论，本轮未重出首帧。