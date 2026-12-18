"""人脸修复（#313）：GFPGAN v1.4，本地、零云端，走 ComfyUI 的 torch 环境。

【为什么有这个文件】#311 逐条评判 Warlock-Studio 时，它的放大/插帧我们都有更省的
独立 ONNX 方案（`edit_upscale.py` / `edit_motion.py`），唯一值得抄的就是 **GFPGAN
人脸修复**——成片/首帧放大后脸会"软掉"，补一层人脸重建比整体再放大一档更值。

【为什么不用 `pip install gfpgan`】它把 `basicsr` 拖进来，而 basicsr 仍在
`from torchvision.transforms.functional_tensor import ...`（该模块 torchvision 0.17
就删了），在 torch 2.12 环境里 import 必炸。所以推理只用 **网络结构 + 权重**：
`tools/face_restore_cli.py` 里把 basicsr 塞成空壳、从 `comfy_mtb/extern/GFPGAN`
导入 vendored 的 clean 架构，检测对齐用本机已有的 insightface SCRFD ONNX。

【为什么不在后端进程里跑】后端 venv 是纯 ONNX（numpy/cv2/onnxruntime，无 torch），
为了一个 GFPGAN 装 2.5GB 的 torch 不值；脚本走 ComfyUI 那个自带 torch 的 python，
和 `realesrgan_cli.py` 同一条路子。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from sqlalchemy.orm import Session

from ..db import AssetImage, TaskRecord
from ..config import ASSETS_ROOT
from . import voice_service as vs

ROOT = Path(__file__).resolve().parents[3]          # D:\WFMJ\drama-studio
CLI = ROOT / "tools" / "face_restore_cli.py"
FFMPEG = vs.FFMPEG
COMFY_ROOT = Path(r"D:\Comfy-Desktop\ComfyUI-Installs\ComfyUI\ComfyUI")
COMFY_PY = COMFY_ROOT / ".venv" / "Scripts" / "python.exe"
GAN_WEIGHT = COMFY_ROOT / "models" / "facerestore_models" / "GFPGANv1.4.pth"
DET_WEIGHT = COMFY_ROOT / "models" / "insightface" / "models" / "buffalo_l" / "det_10g.onnx"
NVENC = ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "20", "-pix_fmt", "yuv420p"]


def available() -> tuple[bool, str]:
    if not CLI.is_file():
        return False, f"缺失人脸修复脚本：{CLI}"
    if not COMFY_PY.is_file():
        return False, f"缺失 torch 环境：{COMFY_PY}"
    if not GAN_WEIGHT.is_file():
        return False, f"缺失 GFPGAN 权重：{GAN_WEIGHT.name}"
    if not DET_WEIGHT.is_file():
        return False, "缺失 SCRFD 人脸检测权重（models/insightface/models/buffalo_l/det_10g.onnx）"
    return True, f"GFPGAN v1.4（{GAN_WEIGHT.stat().st_size / 1e6:.0f}MB）"


def _run(args: list[str], timeout: int, log=print) -> dict:
    """跑 CLI 并解析最后一行 JSON。失败把 stderr 尾巴抛出去，别静默。"""
    r = subprocess.run([str(COMFY_PY), str(CLI)] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    tail = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        raise RuntimeError("GFPGAN 失败：" + " | ".join(tail.strip().splitlines()[-4:])[:400])
    for line in reversed(tail.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except Exception:
                break
    return {}


def restore_image(src: Path, dst: Path, weight: float = 0.7, only_center: bool = False,
                  timeout: int = 300) -> dict:
    src, dst = Path(src), Path(dst)
    if not src.is_file():
        raise RuntimeError(f"源图不存在：{src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = ["--in", str(src), "--out", str(dst), "--weight", f"{weight:.2f}"]
    if only_center:
        args.append("--only-center")
    return _run(args, timeout)


def restore_video(src: Path, dst: Path, weight: float = 0.7, work: Path | None = None,
                  log=print, on_progress=None, limit: int = 0, resume: bool = False,
                  only_center: bool = False) -> dict:
    """逐帧修脸再重编码（音轨 copy）。断点续跑同 `edit_upscale`：不删已修好的帧。"""
    ok, why = available()
    if not ok:
        raise RuntimeError(f"人脸修复未就绪：{why}")
    src, dst = Path(src), Path(dst)
    work = Path(work or src.parent / f"{src.stem}_face")
    frames, outs = work / "in", work / "out"
    frames.mkdir(parents=True, exist_ok=True)
    outs.mkdir(parents=True, exist_ok=True)
    if not resume:
        for d in (frames, outs):
            for p in d.glob("*.png"):
                p.unlink()

    fps = (vs._video_probe(src) or {}).get("fps") or 24.0
    if on_progress:
        on_progress(0.05, "抽帧…")
    args = ["-i", str(src), "-fps_mode", "passthrough", "-q:v", "1"]
    if limit:
        args += ["-frames:v", str(limit)]
    args += [str(frames / "f%05d.png")]
    vs._run_ff([str(FFMPEG), "-y"] + args, "人脸修复抽帧")

    if on_progress:
        on_progress(0.15, "GFPGAN 逐帧修脸…")
    cli_args = ["--dir", str(frames), "--out-dir", str(outs),
                "--weight", f"{weight:.2f}"]
    if resume:
        cli_args.append("--skip-existing")
    if only_center:
        cli_args.append("--only-center")
    res = _run(cli_args, timeout=60 * 60 * 6, log=log)

    if on_progress:
        on_progress(0.85, "重编码…")
    vs._run_ff([str(FFMPEG), "-y", "-framerate", f"{fps:.4f}",
                "-i", str(outs / "f%05d.png"), "-i", str(src),
                "-map", "0:v", "-map", "1:a?", *NVENC,
                "-c:a", "copy", "-shortest", str(dst)], "人脸修复重编码")
    for d in (frames, outs):
        for p in d.glob("*.png"):
            try:
                p.unlink()
            except OSError:
                pass
    res["output"] = str(dst)
    return res


async def run_face_restore(db: Session, task: TaskRecord, params: dict) -> dict:
    """任务入口：一张图 → GFPGAN → 落一张**新资产版本**（原图不动，可回退）。"""
    from ..scheduler.queue import update_progress

    src = Path(params.get("source_path") or "")
    if not src.is_file():
        raise RuntimeError(f"源图不存在：{src}")
    pid = int(params.get("project_id") or 0)
    weight = float(params.get("weight") if params.get("weight") is not None else 0.7)
    weight = max(0.0, min(1.0, weight))
    kind = params.get("kind") or "prop"

    out_dir = Path(ASSETS_ROOT) / str(pid) / "assets"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"p{pid}_face{params.get('asset_id') or ''}"
    n = 1
    while (out_dir / f"{stem}_{n:05d}_.png").exists():
        n += 1
    dst = out_dir / f"{stem}_{n:05d}_.png"

    update_progress(db, task, 0.2, f"GFPGAN 修脸（weight {weight:.2f}）…")
    res = restore_image(src, dst, weight, bool(params.get("only_center")))

    # 源图带 alpha（抠过的透明底）要把 Alpha 原样搬回来：GFPGAN 只改 RGB，
    # 不搬的话透明底资产会变成不透明黑底。
    try:
        from PIL import Image
        with Image.open(src) as im_s:
            if im_s.mode in ("RGBA", "LA"):
                alpha = im_s.getchannel("A")
                with Image.open(dst) as im_d:
                    im_d = im_d.convert("RGB")
                    alpha = alpha.resize(im_d.size, Image.LANCZOS)
                    im_d.putalpha(alpha)
                    im_d.save(dst)
    except Exception as e:      # Alpha 搬运失败不该让整单失败
        print(f"[face_restore] alpha 回填跳过：{e}")

    faces = int(res.get("faces") or 0)
    if faces <= 0:
        # 没检到脸不算错（可能是空镜/远景），但要如实记录，界面能看出来"这单什么都没改"
        print(f"[face_restore] 未检到人脸：{src}")

    img = AssetImage(
        project_id=pid,
        character_id=params.get("character_id"),
        kind=kind,
        file_path=str(dst),
        prompt="",
        meta_json=json.dumps({
            "model_key": "gfpgan_v14",
            "op": "face_restore",
            "parent_asset_id": params.get("asset_id"),
            "source_path": str(src),
            "entity_type": params.get("entity_type", ""),
            "entity_id": params.get("entity_id"),
            "weight": weight,
            "faces": faces,
            "secs": res.get("secs"),
            "local_only": True,
        }, ensure_ascii=False),
    )
    db.add(img)
    db.commit()
    db.refresh(img)

    # 镜头首帧/尾帧：产物同时指回镜头字段（原文件保留，超分/修脸都是"换指针不删旧图"）
    shot_id = params.get("shot_id")
    if shot_id:
        from ..db import Shot
        shot = db.get(Shot, int(shot_id))
        if shot:
            which = params.get("which") or "first"
            if which == "end":
                shot.end_frame_path = str(dst)
            else:
                shot.first_frame_path = str(dst)
            db.commit()

    update_progress(db, task, 1.0,
                    f"修脸完成（{faces} 张脸，{res.get('secs', '?')}s，weight {weight:.2f}）")
    return {"assets": [{"asset_id": img.id, "file_path": img.file_path, "kind": kind}],
            "faces": faces, "weight": weight, "local_only": True}