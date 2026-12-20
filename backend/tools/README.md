# backend/tools 索引

原来这里和 `backend/` 根目录散着 100 多个 `_` 前缀的临时脚本，没人分得清哪个还能跑、哪个跑了会出事。
2026-12-21 按**能不能重跑**分了三档，全部入库。

运行约定：**工作目录一律是 `backend/`**（脚本里 `sys.path.insert(0, ".")` 与相对路径都按这个前提写的）。

```powershell
cd D:\WFMJ\drama-studio\backend
.\.venv\Scripts\python.exe tools\selftest\grammar_selftest.py
```

## selftest/ —— 纯内存自检，随时可跑，无副作用

改完对应模块后必跑。全部不碰业务库、不调 ComfyUI、不写磁盘（除打印）。

| 脚本 | 覆盖 |
|---|---|
| `cn_selftest.py` / `cn_selftest_e2e.py` / `cn_ipa_selftest.py` | 中文提示词链路（中文槽位 → 英文、IPA 参考） |
| `grammar_selftest.py` | `shot_grammar.apply`：景别阶梯、转场、时长预算 |
| `prompt_clean_selftest.py` | 提示词去重 + 无进度看门狗（`_stall_exceeded`） |
| `queue_selftest.py` | 任务队列串行锁、同镜去重 |
| `style_matrix_selftest.py` | 风格预设 × 资产类型矩阵（哪族能进哪类提示词） |

## probes/ —— 连真实数据的验收探针

多数是**只读**（读 DB / 读图，改只改内存），用来复现某次验收结论。跑之前先看文件头的"用法"。

| 脚本 | 用途 |
|---|---|
| `t332_plan_probe.py <pid>` / `t332_script_probe.py` | 导演思维四块 prompt 与 `plan_lint` |
| `t333_plan_probe.py <pid>` | 带视觉宪法跑层 2 切镜（真机，含耗时） |
| `t333_sb.py` | 视觉宪法与分镜 QA 打印 |
| `t334_probe.py` | 提示词体检：手部约束缺失扫描（扫 ep5 20 镜） |
| `t335_probe.py <pid> <eid>` | 后处理仲裁层：运镜剥离 / 景别回写 / 开场景别闸 |
| `t338_open3.py` | ep5 s1/s9/s13 开场景别放开的执行脚本（`--apply` 才落库） |
| `t338_hand_probe.py [ep...]` | 手部判据标定：指缝间距 / 指间夹角分布 |
| `t338_status.py` | 某集素材与成片状态盘点 |
| `t338_cfg.py` | 把 `char_qwen_img2img.json` 的 cfg 与首帧模板对齐 |
| `diag_prompt.py` / `diag_qwen.py` | 单镜提示词、Qwen 出图链路诊断 |
| `p18_diag.py` / `p18_diag2.py` / `p18_verify_cont.py` / `p18_cont_frame.py` | P18 承接与连续性诊断 |
| `check_stage_order.py` / `probe_tasks.py` / `probe_multi.py` | 阶段顺序、任务表、多人合成自检 |

## archive/ —— 一次性脚本，**禁止重跑**

这批已经跑过、改动已落到代码或数据库里。再跑一遍会**二次修改源码**（`patch_*`、`fix_*` 按原文匹配替换，第二次匹配不到会静默跳过，也可能改坏）或**覆盖已验收的数据**（`p18*`、`p19_*`、`rerun_*`、`reset_*`）。

留着只为考古：某条数据为什么长这样，回来翻对应的脚本。

| 前缀 | 做了什么 |
|---|---|
| `patch_*` / `fix_*` | 直接改 `app/**/*.py` 源码（字符串替换式补丁） |
| `p18*.py` / `p19_*.py` | P18/P19 冒烟期间的数据修补、重跑、清空、出图 |
| `import_*` / `clean_*` / `probe_dimcom.py` / `probe_overall_max.py` / `probe_translate.py` | 一次性数据导入与量纲查询 |
| `dump_*` / `sheet.py` / `save_board.py` / `rebuild_*board*.py` | 当时的导出与看板重建 |
| `test_*` | 当时的临时验证（已被 selftest/ 里的正式自检取代） |