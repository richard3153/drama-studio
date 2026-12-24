"""生成 backend/workflows/README.md：工作流清单（用途 / 节点数 / 用到的模型权重 / 调用位置）。

为什么要有这个脚本：`backend/workflows/*.json` 是**API 格式**（节点 id → class_type + inputs），
改一个节点 id 就会让代码里按 id 定位的赋值全部错位；而权重文件名散落在各节点 inputs 里，
换机器部署时最容易漏的就是"这个工作流到底要哪些 safetensors"。
所以这张表由脚本从 JSON 里直接读出来，不靠手抄。

用法：python scripts/gen_workflow_index.py
"""
import glob, io, json, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WFDIR = os.path.join(ROOT, "backend", "workflows")
APPDIR = os.path.join(ROOT, "backend", "app")

# 用途：人工口径（脚本读不出来）。新增工作流时在这里补一句。
PURPOSE = {
    "char_portrait": "角色立绘（SDXL 基线，兜底档）",
    "char_portrait_flux2": "角色立绘（FLUX.2，质感档）",
    "char_portrait_qwen": "角色设计图（Qwen-Image，三视图/设计板）",
    "char_portrait_qwen_2512": "角色设计图 2512 版节点组合（当前默认）",
    "char_qwen_img2img": "角色换装 / 局部改（Qwen 图生图，保脸）",
    "char_qwen_edit_multi": "多图参考合成：角色 + 场景 + 道具 → 合成图",
    "scene_sdxl": "场景概念图（SDXL 基线）",
    "scene_ipadapter": "场景 + 单张参考（IPAdapter 锁风格）",
    "scene_ipadapter_dual": "场景 + 双参考（风格 + 结构）",
    "scene_ipadapter_cn": "场景 + 参考 + ControlNet（深度/线稿锁构图）",
    "scene_ipadapter_dual_cn": "场景 + 双参考 + ControlNet（三空景定标）",
    "prop_sdxl": "道具单图（SDXL）",
    "prop_text_ideogram4": "带文字道具（Ideogram4 写中文字面）",
    "prop_text_moss": "带文字道具（MOSS 文字渲染档）",
    "prop_text_inpaint": "道具文字局部重写（只改字不动画面）",
    "grid_storyboard": "分镜拼版表（一版多格，审分镜节奏）",
    "refine_img2img": "局部精修（img2img 低强度，只改瑕疵）",
    "upscale_image": "单图超分（Real-ESRGAN 档）",
    "upscale_seedvr2": "单图超分（SeedVR2，细节优先）",
    "cutout_birefnet": "抠图 / 去背景（BiRefNet，CPU 通道）",
    "i2v_wan21_480p": "图生视频基线（Wan2.1 480p，快速验证）",
    "i2v_first_last": "首尾帧图生视频（定起落，防漂移）",
    "video_h3_i2v": "H3 图生视频（主力档）",
    "video_h3_turbo": "H3 图生视频 turbo（4 步，赶量档）",
    "video_h3_turbo8": "H3 turbo 8 步（质量与速度折中）",
    "video_h3_pi2": "pi-H3 2 帧适配（piFlow 轻量控制）",
    "video_h3_pi4": "pi-H3 4 帧适配（多关键帧控制）",
    "video_h3_r2v": "参考图生视频（r2v：角色/场景参考直接驱动）",
    "video_h3_retake": "Retake 重拍（整段按新提示重生成）",
    "video_h3_retake_turbo": "Retake turbo（局部段重拍，省时）",
    "video_h3_funcontrol": "H3 + Fun-ControlNet（深度序列控运镜）",
    "video_ltx23_i2v": "LTX-2.3 图生视频（另一条技术路线）",
    "hunyuan3d_shape": "图生 3D 白模（Hunyuan3D，比例校准）",
    "sam3d_body": "人体 3D（SAM3D，体型/姿态参考）",
    "infinitetalk_talk": "口播说话头（InfiniteTalk，对白镜头）",
}

WEIGHT_EXT = (".safetensors", ".gguf", ".pth", ".ckpt", ".onnx", ".bin")

py_src = {}
for p in glob.glob(os.path.join(APPDIR, "**", "*.py"), recursive=True):
    try:
        py_src[os.path.relpath(p, ROOT)] = io.open(p, encoding="utf-8").read()
    except Exception:
        pass


def weights_of(d):
    out = []
    for node in d.values():
        if not isinstance(node, dict):
            continue
        for v in (node.get("inputs") or {}).values():
            cand = v[0] if isinstance(v, list) and v and isinstance(v[0], str) else v
            if isinstance(cand, str) and cand.lower().endswith(WEIGHT_EXT) and "/" not in cand and cand not in out:
                out.append(cand)
    return out


rows, bad = [], []
for f in sorted(glob.glob(os.path.join(WFDIR, "*.json"))):
    base = os.path.basename(f)
    stem = base[:-5]
    try:
        d = json.load(io.open(f, encoding="utf-8"))
    except Exception as e:
        bad.append((base, f"JSON 解析失败：{e}"))
        continue
    if not isinstance(d, dict):
        bad.append((base, "不是 API 格式（顶层应为 dict）"))
        continue
    callers = [os.path.basename(rel) for rel, src in py_src.items() if base in src or stem in src]
    rows.append({
        "file": base,
        "purpose": PURPOSE.get(stem, ""),
        "nodes": len(d),
        "weights": weights_of(d),
        "callers": sorted(set(callers)),
    })

lines = [
    "# ComfyUI 工作流模板（`backend/workflows/`）",
    "",
    "程序按名字加载这里的 JSON，改写节点参数后提交给本机 ComfyUI（`127.0.0.1:8188`）。",
    "",
    "**三条规矩**",
    "",
    "1. 这些文件是 **API 格式**（`节点id → {class_type, inputs}`），代码按节点 id 定位赋值——",
    "   只改参数不改 id；要重画工作流请另存新文件并在 service 里换名字。",
    "2. 换机器部署时，`权重文件` 那一列就是必须放到 `backend/models/` 下的清单（模型只从 hf-mirror 取）。",
    "3. 新增工作流：JSON 放进来 → 在对应 service 里加 `workflow=` 与参数映射 →",
    "   在 `scripts/gen_workflow_index.py` 的 `PURPOSE` 里补一句用途 → 重跑脚本。",
    "",
    f"共 **{len(rows)}** 个工作流。",
    "",
    "| 文件 | 用途 | 节点 | 权重文件 | 调用位置 |",
    "|---|---|---|---|---|",
]
for r in rows:
    w = "<br>".join(f"`{x}`" for x in r["weights"]) or "—"
    c = "、".join(f"`{x}`" for x in r["callers"][:3]) or "—"
    lines.append(f"| `{r['file']}` | {r['purpose'] or '（待补）'} | {r['nodes']} | {w} | {c} |")

lines += ["", "> 由 `python scripts/gen_workflow_index.py` 生成；改完工作流重跑一次即可。", ""]
out = os.path.join(WFDIR, "README.md")
io.open(out, "w", encoding="utf-8", newline="\n").write("\n".join(lines))

print(f"wrote {out}：{len(rows)} 个工作流")
for b in bad:
    print("  [!]", b[0], b[1])
for r in rows:
    if not r["purpose"]:
        print("  待补用途:", r["file"])
    if not r["callers"]:
        print("  无代码引用:", r["file"])