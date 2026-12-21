# #344 手部检测集成立项记录（研究雷达口径）

> 2026-12-21。用户点名"结合研究雷达，集成 yakhyo/mediapipe-hand-landmark-onnx 与
> ngc23333/handkeypointsyolov11"。这份记录按雷达的**可行性 + 适配度 + 许可证**三档来写，
> 结论先行：**一个已经在用、一个不适用**；真正补上盲区的是第三条路（同模型裁片）。

---

## 一、结论表

| 项目 | 可行性 | 适配度（本程序） | 许可证 | 结论 |
|---|---|---|---|---|
| `yakhyo/mediapipe-hand-landmark-onnx` | 高：纯 ONNX Runtime，无需 torch/mediapipe 包，CPU 单帧 40–150 ms | 高：MediaPipe 官方 float32 权重导出，21 点点序有官方定义，与 `mp.solutions.hands` 逐点对齐（0.03–0.33 px） | Apache-2.0（权重与代码同源 Google） | **已采用**（#315 起就是它，本轮核对实现一致并补报告字段） |
| `ngc23333/handkeypointsyolov11` | 高：YOLO11n-Pose 静态 ONNX，纯 numpy 解码即可，不装 ultralytics | **低**：训练集是 300 张**手部 X 光片**，域外（实拍/AI 首帧）完全失效，见第四节实测 | 仓库 MIT，**但权重内嵌 `license: AGPL-3.0`**（Ultralytics 导出默认） | **装上但默认关**，权重不入库；只留架构与训练思路做参考 |

## 二、为什么 `hand_qc.py` 原本就已经在用 yakhyo

`backend/app/services/hand_qc.py` 从 #315 起就 `from .vendor.hand_landmark_onnx import ...`，
vendor 里那份是 yakhyo 的 `models/onnx_model.py`（Apache-2.0，**非** AGPL），
权重 `palm_detection_full.onnx`(4.6 MB) / `hand_landmark_full.onnx`(10.9 MB) 落在
`D:\WFMJ\tools\hand_landmark\`。本轮做的是三件补强，而不是"从零接入"：

1. `available()` 拆出 `engines()`，把"哪一档在跑、权重在不在、许可证是什么"变成接口可读的数据；
2. 新增四象限裁片召回（第三节），把 #315 的已知盲区补掉；
3. 新增 YOLO 档（第四节），并实测证明它对我们的场景无效，默认关闭。

## 三、真正的盲区补强：四象限裁片

**问题**：`PalmDetection.detect` 会把整帧 letterbox 进 192×192。宽画幅里手只占一小块时，
手的等效像素掉到 10 以下，直接掉出检测分辨率——上游 README 的 limitations 也写了这条。

**做法**（`hand_qc._detect_tiled`）：全图检出 0 只手时，切 4 块 60% 重叠的裁片各再跑一次
BlazePalm，手在裁片里变大就能检出来；坐标按裁片偏移贴回原图，后续 `hand_landmark` 与
几何判据**完全不变**（同一套点序、同一套阈值）。

**实测**（`backend/_t344_hand_ab.py`，P20+P21 共 191 帧首帧）：

| 档位 | 检出帧数 | 平均单帧耗时 | 由过转败 |
|---|---|---|---|
| 全图 BlazePalm（原行为） | 66 | 75 ms | — |
| **+ 四象限裁片** | **93（+27，+41%）** | 144 ms | **0** |
| + 裁片 + YOLO | 93（YOLO 再补 **0**） | 265 ms | 0 |

补回来的 27 帧里，P21 的 10 帧指骨比全部落在正常区间、无一条畸形判据触发（说明补的是真手，
不是把背景纹理当手）。典型样本见 `docs/screenshots/p21/p21_hand_tile_qc.jpg`：
握剑大特写（`p20_s3`，手掌正对镜头）、两人对峙各出一只手（`p20_s5/s12`）、
动漫脸旁托腮手（`p21_s16`）、雨夜远景小人物的手（`p21_s11`）——全部由"0 只"变成 0.97–0.99
presence 的完整 21 点。

## 四、ngc23333 那个 YOLO：能跑，但不认我们的画面

**接入情况**（`backend/app/services/vendor/yolo_hand_pose.py`，190 行，纯 numpy+cv2+ort）：
`letterbox(640)` → `output0 [1,68,8400]` 解码 → 置信度过滤 → 硬 NMS → 坐标反变换。
21 点随结果带出但**不参与任何判据**（作者 README 写明"仅提供 0–20 编号，未提供解剖名称对照表"，
拿未标定的点序算指骨比必然算错）。

**解码正确性**（训练域内）：仓库自带 X 光示例图 `s100-hand-demo/test.png`，
模型给 **score 0.936**、框正好框住手、21 点落在指骨关节上
（`docs/screenshots/p21/p21_yolo_probe_test.png`）。→ 解码没问题。

**域外失效**（我们的场景）：

| 测试 | 结果 |
|---|---|
| MediaPipe 官方 3 张真实手照（victory / pointing_up / woman_hands） | YOLO 框最高 IoU **0.12**，真手上 0 命中 |
| P21 112 帧首帧 | 与 mp 框 IoU **全 0** |
| P20 写实帧 8 只手 | IoU **全 0** |
| P20+P21 31 只真手 | 命中 **0 只** |
| 低阈值（conf 0.05）放开后的框 | 4 朝向 × 多尺度喂给 hand_landmark，presence 0.001–0.44，全被 landmark 否掉 |

**结论**：它只认 X 光那种灰度骨影纹理。低分框全是噪声（多个框贴在画面四角）。
所以这一档 `use_yolo=False` 默认关，只有 `HAND_QC_YOLO=1` 或显式传参才跑；
开了只是多 120 ms，召回不增。它的价值在**方法论**：labelme 标 21 点 → 导出静态 ONNX →
纯 numpy 后处理，这条链子将来给"我们自己的手部数据"训专用小模型时可以照抄。

## 五、落地方案与开关

`hand_qc._detect` 的召回顺序（每一档只在上一档**一只都没检出**时才跑）：

1. 全图 BlazePalm + hand_landmark（原行为，绝大多数帧命中，75 ms）
2. **四象限裁片**（新增，默认开，零新依赖，+69 ms 只在零检出帧上付）
3. YOLO11n-Pose 框 → MediaPipe landmark（默认关，`HAND_QC_YOLO=1` 开）

结果里新增字段：

- `per_hand[i].src`：`palm` / `tile` / `yolo`，这只是一只从哪条路检出的；
- `tile_hands` / `yolo_hands`：各档补了几只；
- `why` 末尾追加 `［裁片补检 N 只］`，QC 报告与 `qc_json` 里直接可见；
- `engines()`：`palm / tiled / yolo / yolo_on / yolo_note / yolo_license`。

## 六、许可证与运维

- **yakhyo 权重（Apache-2.0）**：可随程序分发。实际落盘在**仓库外**的
  `D:\WFMJ\tools\hand_landmark\`（`palm_detection_full.onnx` 4.6 MB + `hand_landmark_full.onnx` 10.9 MB），
  所以进不了 git；换机器时用 `tools/fetch_hand_weights.py` 拉（脚本入库，权重不）。
- **ngc23333 权重（AGPL-3.0，Ultralytics 导出）**：**绝对不入库、不随产物分发**；
  同样放在 `D:\WFMJ\tools\hand_landmark\hand_yolo11n_pose.onnx`（12.2 MB），只做本机对照实验。
  如果将来真要用 YOLO 系列权重，必须用非 Ultralytics 导出（或自训）的模型替换，否则整个程序会被 AGPL 传染。
- 下载通道实测（2026-12-21，本机）：`raw.githubusercontent.com` / `github.com` SSL 被重置，
  `ghfast.top` / `raw.gitmirror.com` / `github.moeyy.xyz` DNS 不通，
  **`gcore.jsdelivr.net/gh/<repo>@main/<path>` 可用**（12.2 MB 权重一次拉通）。
  国内镜像纪律不变：HuggingFace 系模型一律 `hf-mirror.com`，不直连。
- ⚠ 一个坑：yakhyo 的权重**只挂在 GitHub Releases**（仓库 `weights/` 里只有 `.gitkeep`），
  jsDelivr 镜像不了 release 资产 → `.../weights/palm_detection_full_Nx3x192x192.onnx` 走 jsDelivr 是 **404**。
  所以 `tools/fetch_hand_weights.py` 对这两个文件只能尝试 releases 直链 / `ghproxy.net` 前缀，
  国内大概率失败；换机器时建议用 `--from-dir <已有权重目录>` 直接拷（脚本已支持），
  或手动从任何能出网的环境下好再放进来。YOLO 那个在仓库内，走 jsDelivr 没问题。

## 六·五、生效节奏

新代码（`_detect_tiled` / `engines()` / `src` 字段）**要重启后端才在 8766 进程里生效**。
本轮落地时 task 2243 正在跑 P21 视频（`vid_h3_turbo`，单条 15–40 分钟），重启会让它变
`interrupted`（可续跑但会重排 GPU 队列），因此**没有立即重启**，等视频队列跑完再重启验证。
离线侧已用三档 A/B 脚本证明逻辑正确，不依赖服务进程。

## 七、复现命令

```powershell
cd D:\WFMJ\drama-studio\backend
# 三档 A/B（P20+P21 全部首帧）
.\.venv\Scripts\python.exe _t344_hand_ab.py --only 20 21
# YOLO 原始召回探针（区分"真没手"与"域外失效"）
.\.venv\Scripts\python.exe _t344_yolo_probe.py 21
# 解码正确性（训练域内 X 光图 + 真实手照对照）
.\.venv\Scripts\python.exe _t344_unit_real.py
.\.venv\Scripts\python.exe _t344_yolo_indomain.py
# 补检骨架对照表
.\.venv\Scripts\python.exe _t344_vis.py
```

产物：`docs/screenshots/p21/p21_hand_ab.json`（逐帧三档证据）、
`p21_yolo_probe.json`、`p21_multiscale_probe.json`、`p21_hand_tile_qc.jpg`、
`p21_yolo_probe_*.png`。

## 八、还没做的（下一轮候选）

- 裁片档目前只在"全图 0 手"时启用。若某镜"全图只检出一只手、其实有两只"，裁片不会补——
  要做需要"手数 vs 人数"的镜头卡对账（`frame_qc` 已有 `people` 判据可借）。
- 两档的耗时都在 CPU 上，多人镜（4 人 8 手）单帧接近 600 ms；QC 总预算是够的，
  但批量回放（几百帧）会明显变慢，需要的话把裁片档做成"只在近景/特写启用"。
- YOLO 若要用，正确路径是给我们自己的手部数据做标注微调（labelme → YOLO11n-pose），
  用非 ultralytics 的导出器（ONNX 自写导出）避开 AGPL。