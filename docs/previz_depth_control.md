# 白模 previz → H3 深度硬控制（#310）

> 目标：把 `#123` 的 3D 白模从"给人看的参考图"变成"喂给 H3 的几何硬条件"，
> 治 i2v 里反复出现的**站位漂移 / 机位漂移 / 同一场戏相邻镜人物比例不一致**。
> 这是 tela v0.5.20 补上的能力（ControlNet-Union v2 的 Depth 通道），见 `tela_borrowings.md` P2 首条。

---

## 一、链路总览

```
镜头卡(景别/角度/blocking/道具)
   └─ blender_previz.build_params ──► 同一套机位补偿（_SCRIPT_CAM_STATIC）
        └─ Cycles CPU + View Distance ──► 逐帧深度 PNG（成片 1/2 分辨率）
             └─ ffmpeg ──► *_depth_{w}x{h}_{length}_{几何指纹}[_scene].mp4
                  └─ ComfyUI: VHS_LoadVideoPath ─► MiniMaxH3FunControlNetApply ─► BasicGuider
                       └─ H3 出片（首帧仍锁第一帧，深度只管"几何站在哪"）
```

三条闸门，任何一条不过就**退回纯 i2v**（只记日志，不让视频挂掉）：

1. 开关：`settings.yaml → models.previz_control`（`auto` / `off`，默认 `off`）；
   单镜还能在 `fx_off` 里写 `no_previz` 摘掉。
2. 白模可信：`blocking` 非空才连**人**一起锁；没写 blocking 就只锁**场景壳体**
   （房间/地面/道具/机位），因为那时白模上的人只是"默认路人"。
3. 深度片自检：渲完先看帧数是否齐、中间帧灰度极差 `hi-lo ≥ 16`；
   整张纯白/纯黑（深度通道没生效）直接报错，不喂废片。

---

## 二、为什么深度直接在 Blender 里渲，不过 DepthAnything

体块场景是**实心几何**：估深器在纯灰块上会把相邻物体糊成一片，且多一道推理。
Blender 的 `Camera Data > View Distance` 是逐像素精确值、零推理成本、逐帧稳定。

代价是踩了 7 个坑，全部记在这里（都是"看起来能跑、结果全错"的类型）：

| # | 坑 | 现象 | 处理 |
|---|---|---|---|
| 1 | `View Distance` 是 **Cycles 专属**输出 | EEVEE 里恒 0 → MapRange 映到白 → 整张纯白深度片 | 深度必须走 **CYCLES CPU**（纯 emission、`max_bounces=0`、4 采样，544×960 每帧 < 0.1s） |
| 2 | `world.color` 是 3 分量 | 给 `(0,0,0,1)` 直接 `ValueError: expected a 3 items sequence` | 只给三元组 |
| 3 | Blender 帧名从 `f00001.png` 起 | ffmpeg 默认 `-start_number 0` 扫不到，报"帧不存在" | 固定 `-start_number 1` |
| 4 | 复用 `camera_rig._CAM_PATH` 的机位 | 远景镜（dist 9m、18mm）相机被夹进 `y_max=5.6` 的墙里，深度整片纯白 | 深度吃 `_SCRIPT_CAM_STATIC`（静帧机位那套），把 `_SCRIPT_STILL` / `_ANIM` 拆开 |
| 5 | 房间后墙在 `y=4.0`，静帧相机在 `ty+dist` | 人站 y=2、中景 3.8 米 → 相机在 y=5.8，**站到墙外面**，白模静帧本身就是一整张纯灰 | `room` 也夹在 `y≤3.85`，被吃掉的距离由焦段补偿换成广角（**这是 #123 就存在的缺陷，本次顺手修掉**） |
| 6 | 场景模板一律摆一张 1.6m 桌子 | 分镜没写道具时这张桌子是模板凭空加的，当硬几何喂进去会在画面正中长出一张桌子 | `no_table` 开关，只锁壳体时关掉 |
| 7 | 人名单为空时 `sum/len` | `ZeroDivisionError`，整条序列渲不出来 | 空名单退回原点；但机位必须继续瞄**原站位中心**（`aim_xy`），否则相机会掉头对着空地 |

---

## 三、ComfyUI 侧：H3 Fun-ControlNet 是原生能力

不是第三方节点，两处实现都在 `comfy_extras/`：

- `ModelPatchLoader`（`model/loaders`）：从 `models/model_patches/` 读，
  用 `comfy.ldm.minimax.controlnet.is_minimax_h3_fun_state_dict()` 识别 v1/v2；
  v1 = 每 10 层注入（5 个），v2 = 每 5 层（10 个）。
- `MiniMaxH3FunControlNetApply`（`model/patch/minimax`）：`model + model_patch + vae
  + strength(0.0-10, 默认 1.0) + start_percent + end_percent`，可选 `control_video`。
  `prepare_control_latent()` 用 `arange(frame_count).clamp(max=frames-1)` + bilinear
  `common_upscale` **自动对齐帧数与画幅** —— 控制片不必和成片同长同宽。

我们的模板 `backend/workflows/video_h3_funcontrol.json` = `video_h3_turbo.json` +
`120 ModelPatchLoader` → `121 MiniMaxH3FunControlNetApply` → `BasicGuider.model`，
`122 VHS_LoadVideoPath` 喂控制片（关键字段 `format: "None"`，否则会被重采样成
8fps、加黑边）。

权重（一律 hf-mirror，禁 huggingface.co 直连）：

| 档 | 文件 | 体积 | 注入层 |
|---|---|---|---|
| v1（默认） | `minimax_h3_fun_controlnet_union_pruned_int8_convrot.safetensors` | 2.14 GB | 5 |
| v2（可选） | `minimax_h3_fun_controlnet_union_2.0_pruned_int8_convrot.safetensors` | 4.22 GB | 10 |

底模本身 19.5 GB（`minimax_h3_fl2va_pruned_int8_convrot`），8 GB 卡靠流式换页跑，
所以默认 v1。

---

## 四、实测（P14 / shot 205，544×960，124 帧，seed 固定 20251218）

固定种子是为了让 A/B 的差异只能来自控制片，而不是噪声抖动 ——
`POST /api/shots/{id}/video` 现在接受 `seed`，落进 `.meta.json` 的 `seed` / `control_depth`。

| 组 | 控制片 | 墙钟 | 结果 |
|---|---|---|---|
| B 基线 | 无 | **≈ 6 min**（模型已热） | 单人中景开始，末段**凭空多出一个蓝衣男**、贴到镜头前半个身子出画，地面开裂、机位大幅推近 |
| A 连人一起锁 | 有（白模里 1 人） | **≈ 75 min**（冷启动，含 19.5 GB 底模 + 2.14 GB patch 首次换页） | 人物、比例、脚底落点全程稳定，但**对手没出现**、攻击动作退化成转身 —— 白模里就一个人，模型没敢加人 |
| C 只锁场景 | 有（壳体，无演员/无桌子） | **34 min 31 s**（13:50:35 → 14:25:06，模型已热） | **场景锚住了**：从头到尾同一间殿、同一根浮雕柱、同一盏长明灯、地面石板一致（B 组中段整场换成了月下巨石门）。人也确实多了两个蓝衣（第 72 帧左跑右立），但**位置从画面右侧漂到正中央**，尾段机位后拉变广、对手又消失；并带出一个**贯穿全片的黄色虚线方框伪影** |

![B 基线 vs C 只锁场景](screenshots/348_previz_control_B_vs_C.png)

上排 B（无控制）：首帧正常 → 中段整场换成月下巨石门、人物背影衣服糊成一团 → 末段机位猛推，
白靴占满下半幅。下排 C（只锁场景）：三帧都是同一间殿、柱子与灯不动，但人从右侧滑到中间、
尾段拉远，黄框伪影全程跟人。

**C 组为什么 34 分钟**：124 帧 × 544×960 下 ControlNet patch（2.14 GB）+ 底模 19.5 GB 的工作集
超过 8 GB 显存，每步都要换页；25 帧时是 96 s（比基线还快），124 帧是 2071 s，**超线性约 5.7 倍**
（B 组 360 s）。所以长镜的瓶颈不是算力而是显存。

**黄框伪影的来处（推断，未复现验证）**：`_scene` 版把人也拿掉了，深度图正中只剩长剑那个
小方体块（`%TEMP%\scene3_f0.png` 里那个亮方块）。一个悬空的近处方块被 control 当成"画面结构"，
模型就近解释成了画框/选框。可行的修法是 scene 模式下把道具体块也排除、或对深度图做一次
形态学闭运算把孤立小块融掉。

25 帧同尺寸对照（热态、同种子）：基线 129 s vs 控制 96 s ——**热态下控制片几乎不额外收费**，
A 组的 75 分钟主要是冷启动 + 换页，不是 ControlNet 本身。

**结论（决定默认值）**：链路能跑、热态成本可接受，但**白模不准确时会锁错东西**。
自动全开等于把"模板里的默认路人 + 默认桌子"焊进成片，所以：

- `models.previz_control` 默认 **`off`**，按镜开；
- 只锁壳体是更安全的默认形态（人由提示词决定，几何由 Blender 定）——
  C 组证明了这条路真的管用：无控制时整场会换，锁了壳体之后殿、柱、灯、地面一块没动；
- 真正要吃满这项能力，得先把**blocking 写实**（站几个人、各在哪、手上拿什么），
  白模有编排才值得连人一起锁 —— 只锁壳体治"环境漂移"，治不了"人在画面里乱走"。

---

## 五、怎么用

```yaml
# backend/data/settings.yaml
models:
  previz_control: "auto"        # off=全片关；auto=每镜按闸门自动判断
  previz_control_patch: minimax_h3_fun_controlnet_union_pruned_int8_convrot.safetensors
  previz_control_strength: 0.7  # 0.5–0.8 是"管站位不管造型"的区间，1.0 会把方头方肩画进成片
  previz_control_end: 0.75      # 后 25% 放手，让细节/表情自己长
```

单镜摘掉：`fx_off` 里加 `no_previz`。

深度片落在 `backend/data/projects/{pid}/shots/`，文件名带几何指纹
（`p14_s6_depth_544x960_124_0ed006d7ad_scene.mp4`），改了站位/机位/画幅会自动换新文件，
不用猜"这条是不是旧的"。产物已被 `.gitignore` 的 `backend/data/*` 覆盖，不入库。

---

## 六、还没做的

- **分镜页开关**：现在只能改 settings 或 `fx_off`，缺一个"这镜用白模锁几何"的勾选。
- **blocking → 人数**：白模人数目前不读分镜人物清单（`characters` 为空就退回 1 人），
  双人对打镜因此锁不出对手。
- **Pose 通道**：同一份 ControlNet 还支持 pose/canny/HED/MLSD，
  白模骨架直接出 pose 片（比 depth 更管得住四肢），列下一轮。
- **v2 权重**：只下到 1.78/4.22 GB 就停了，8 GB 卡暂不需要。
- **124 帧的显存换页**：现在只能拿时间换（2071 s）。可选降档路线：先把控制分辨率降到
  384 长边的浅灰序列只做低分辨率控制、或每 2 帧一张控制图交叠给 124 帧、或分两段 62 帧
  各跑一遍再 concat —— 都没测，谁先试谁先受益。
- **黄框伪影**：scene 模式下深度图里孤立的道具体块会被画成方框，需要把 props 也从深度图里
  摘掉，或对深度序列做形态学闭运算。跟着"blocking 写实"一起修更划算。