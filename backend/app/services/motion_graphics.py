# -*- coding: utf-8 -*-
"""动效渲染（#390）：HyperFrames 把 HTML 合成渲成片段。

为什么用 HyperFrames 而不是 ffmpeg 拼：贴纸卡片、等轴流程这类"包装动效"本质是
排版 + 缓动，用 drawtext / overlay 写只会写出 2010 年的电视包装。HyperFrames 把
合成当网页写（HTML + GSAP + CSS 3D），渲染时是**逐帧 seek 暂停时间线**再截图，
所以同输入必然同输出——这点对本项目的"定点重出"很有用，改一个字重渲不会整段飘。

三件事它替我们兜住了：
1. 帧确定性 —— 不是录屏，慢机器也不掉帧；
2. 透明通道 —— `--format mov` 出 ProRes 4444 + alpha，直接叠在成片上；
3. 字体/中文 —— 跑在本机 Chrome 里，Source Han Serif / 楷体都在，不用塞字库。

输出：`backend/data/projects/<pid>/motion/<job>/`（index.html + spec.json + cover.png
+ out.mp4|mov），job.json 记这条动效的模板与参数，界面上按列表回看。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from ..config import ASSETS_ROOT, BACKEND_DIR, FFMPEG

ROOT = BACKEND_DIR.parent                      # 仓库根
ENGINE = ROOT / "_hf" / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs"
MOTION_ASSETS = Path(__file__).resolve().parent.parent / "motion" / "assets"

_FFPROBE = FFMPEG.with_name("ffprobe.exe")

# 模板元数据：字段名与 templates.py 里读的 SPEC 键一一对应，界面按这个自动出表单
TEMPLATES = [
    {
        "id": "sticker_card",
        "name": "贴纸卡片出场",
        "desc": "模切白边卡片 + 封箱胶带 + 红章砸下，逐行从遮罩里推上来；透明底可直接叠在镜头上。",
        "sizes": ["portrait", "landscape", "square"],
        "fields": [
            {"k": "kicker", "label": "眉标", "type": "text", "hint": "卡片左上角的小字，如「设定 · 试剑台」"},
            {"k": "title", "label": "主标题", "type": "textarea", "hint": "可换行，一行一句"},
            {"k": "lines", "label": "正文行", "type": "lines", "hint": "每行一条，2–4 行最好读"},
            {"k": "stamp", "label": "红章字", "type": "text", "hint": "1–2 个字；留空则不盖"},
            {"k": "caption", "label": "卡外落款", "type": "text", "hint": "卡片下方一行小字"},
        ],
        "defaults": {"kicker": "设定 · 试剑台", "title": "血祭换命",
                     "lines": ["以命换命，只在试剑台应验", "百年一次，错过不候"],
                     "stamp": "禁", "caption": "第三集 · 记忆换首杀"},
    },
    {
        "id": "iso_flow",
        "name": "等轴 3D 流程",
        "desc": "斜置平板沿等轴阶梯逐个亮起，虚线依次接通；讲机制、讲工序、讲因果链都行。",
        "sizes": ["landscape", "portrait", "square"],
        "fields": [
            {"k": "kicker", "label": "顶部眉标", "type": "text", "hint": "如「染缸 · 三道工序」"},
            {"k": "nodes", "label": "步骤节点", "type": "nodes", "hint": "3–5 个，每项含主名与副标"},
            {"k": "caption", "label": "底部说明", "type": "text", "hint": "一句话收口"},
        ],
        "defaults": {"kicker": "染缸 · 三道工序",
                     "nodes": [{"label": "投料", "sub": "石灰与靛蓝", "badge": "壹"},
                               {"label": "沉缸", "sub": "七日不见光", "badge": "贰"},
                               {"label": "出染", "sub": "反复捶洗", "badge": "叁"}],
                     "caption": "一缸色，一辈子只做一件事"},
    },
    {
        "id": "title_card",
        "name": "标题冲出",
        "desc": "逐行遮罩揭示 + 细线拉开的片名/章节卡，做集数卡与章节过渡最稳。",
        "sizes": ["portrait", "landscape"],
        "fields": [
            {"k": "kicker", "label": "眉标", "type": "text"},
            {"k": "title", "label": "标题", "type": "textarea", "hint": "可换行"},
            {"k": "sub", "label": "副标题", "type": "text"},
        ],
        "defaults": {"kicker": "第一集", "title": "试剑台血祭",
                     "sub": "记忆换首杀"},
    },
]
_TMAP = {t["id"]: t for t in TEMPLATES}

SIZES = {
    "portrait": (1080, 1920),
    "landscape": (1920, 1080),
    "square": (1080, 1080),
}


def _node() -> str:
    return os.environ.get("DRAMA_NODE") or (shutil.which("node") or "node")


def ffprobe() -> Path | None:
    if _FFPROBE.is_file():
        return _FFPROBE
    alt = ROOT / "_of" / "bin" / "ffprobe.exe"
    return alt if alt.is_file() else None


def chrome_path() -> str | None:
    cands = [
        os.environ.get("DRAMA_CHROME"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        str(Path.home() / "AppData/Local/ms-playwright/chromium_headless_shell-1248"
            / "chrome-win/headless_shell.exe"),
    ]
    for c in cands:
        if c and Path(c).is_file():
            return c
    return None


def status() -> dict:
    """能力探测：缺哪一件都说清楚，界面上直接显示，不要等点了生成才报错。"""
    node = shutil.which("node") or os.environ.get("DRAMA_NODE") or ""
    eng = ENGINE.is_file()
    ff = Path(FFMPEG).is_file()
    pr = ffprobe()
    ch = chrome_path()
    ver = ""
    if node:
        try:
            ver = subprocess.run([node, "--version"], capture_output=True, text=True,
                                 timeout=15).stdout.strip()
        except Exception:
            ver = ""
    ok = bool(node and eng and ff and pr and ch)
    miss = []
    if not node:
        miss.append("node（需 22.19+）")
    if not eng:
        miss.append(f"HyperFrames（{ENGINE}）")
    if not ff:
        miss.append("ffmpeg")
    if not pr:
        miss.append("ffprobe")
    if not ch:
        miss.append("Chrome（或设 DRAMA_CHROME）")
    return {"ok": ok, "node": node, "node_version": ver, "engine": str(ENGINE),
            "ffmpeg": str(FFMPEG), "ffprobe": str(pr or ""), "chrome": ch or "",
            "missing": miss}


def _env() -> dict:
    e = dict(os.environ)
    e["HYPERFRAMES_NO_TELEMETRY"] = "1"
    e["HYPERFRAMES_FFMPEG_PATH"] = str(FFMPEG)
    pr = ffprobe()
    if pr:
        e["HYPERFRAMES_FFPROBE_PATH"] = str(pr)
    ch = chrome_path()
    if ch:
        e["HYPERFRAMES_BROWSER_PATH"] = ch
    e["PATH"] = str(Path(FFMPEG).parent) + os.pathsep + e.get("PATH", "")
    return e


def _slug(template: str) -> str:
    return f"{template}_{time.strftime('%Y%m%d_%H%M%S')}"


def spec_for(template: str, body: dict) -> dict:
    """把界面传上来的字段并到模板默认值上，顺手算时长与尺寸。"""
    meta = _TMAP.get(template)
    if not meta:
        raise RuntimeError(f"未知动效模板：{template}")
    spec = dict(meta["defaults"])
    spec.update({k: v for k, v in (body or {}).items() if v not in (None, "")})
    size = body.get("size") or meta["sizes"][0]
    w, h = SIZES.get(size, SIZES[meta["sizes"][0]])
    spec["w"], spec["h"], spec["size"] = w, h, size
    if body.get("duration"):
        dur = float(body["duration"])
    elif template == "sticker_card":
        dur = 1.05 + 0.36 * max(1, len(spec.get("lines") or [])) + 1.35 + 0.6
    elif template == "iso_flow":
        dur = 0.75 + 0.62 * max(1, len(spec.get("nodes") or [])) + 0.9
    else:
        dur = 1.5 + 0.13 * len(str(spec.get("title") or "").split("\n")) + 1.1
    spec["duration"] = round(max(1.6, min(20.0, dur)), 3)
    if body.get("caption") is not None:
        spec["caption"] = body["caption"]
    # 封面取哪一刻要看模板：贴纸卡片停在 0.5（还没开始出场），
    # 等轴流程要等最后一个节点亮完（0.9），标题卡 0.72 正好停住
    spec["cover_at"] = {"sticker_card": 0.50, "iso_flow": 0.90,
                        "title_card": 0.72}.get(template, 0.6)
    return spec


def _write_project(job: Path, template: str, spec: dict) -> Path:
    from ..motion import templates as T

    job.mkdir(parents=True, exist_ok=True)
    (job / "assets").mkdir(exist_ok=True)
    src = MOTION_ASSETS / "gsap.min.js"
    if src.is_file():
        shutil.copy2(src, job / "assets" / "gsap.min.js")
    else:
        raise RuntimeError("缺 assets/gsap.min.js（backend/app/motion/assets）")
    html = T.BUILDERS[template](spec)
    (job / "index.html").write_text(html, encoding="utf-8")
    (job / "spec.json").write_text(json.dumps(spec, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    return job / "index.html"


_PROG = re.compile(r"@hf-progress\s+(\{.*\})")


def _run_render(job: Path, fmt: str, fps: int, on_progress=None) -> Path:
    out = job / ("out." + fmt)
    args = [_node(), str(ENGINE), "render", str(job), "-o", str(out),
            "--fps", str(int(fps)), "--format", fmt,
            "--quality", "looks", "--workers", "4", "--no-wait"]
    log = job / "render.log"
    with open(log, "w", encoding="utf-8") as fh:
        fh.write(" ".join(args) + "\n")
        fh.flush()
        p = subprocess.Popen(args, cwd=str(job), env=_env(), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                             errors="ignore", bufsize=1)
        for line in p.stdout:
            fh.write(line)
            fh.flush()
            m = _PROG.search(line)
            if m and on_progress:
                try:
                    on_progress(float(json.loads(m.group(1)).get("pct", 0)) / 100.0)
                except Exception:
                    pass
        rc = p.wait()
    if rc != 0 or not out.is_file():
        tail = "\n".join(log.read_text(encoding="utf-8", errors="ignore").splitlines()[-6:])
        raise RuntimeError(f"HyperFrames 渲染失败（exit {rc}）：{tail}")
    return out


def _cover(src: Path, dur: float, dst: Path, at: float = 0.6) -> bool:
    """取一张停住时的封面，列表里当缩略图。"""
    t = max(0.2, min(dur - 0.08, dur * float(at)))
    try:
        subprocess.run([str(FFMPEG), "-y", "-v", "error", "-ss", f"{t:.3f}",
                        "-i", str(src), "-frames:v", "1", str(dst)],
                       capture_output=True, timeout=120)
        return dst.is_file()
    except Exception:
        return False


def render(db, t, params: dict) -> dict:
    """任务入口：task_queue 分发到这里（同步跑在线程里）。"""
    from ..scheduler.queue import update_progress

    pid = int(params.get("project_id") or 0)
    job_id = params.get("job_id") or _slug(params.get("template", "motion"))
    template = params.get("template") or "sticker_card"
    spec = params.get("spec") or spec_for(template, params.get("body") or {})
    fmt = (params.get("format") or "mp4").lower()
    fps = int(params.get("fps") or 30)

    st = status()
    if not st["ok"]:
        raise RuntimeError("动效引擎缺件：" + "、".join(st["missing"]))

    job = ASSETS_ROOT / str(pid) / "motion" / job_id
    update_progress(db, t, 0.05, f"写合成：{template} · {spec['w']}×{spec['h']}")
    _write_project(job, template, spec)

    update_progress(db, t, 0.15, "起 Chrome 逐帧截图")

    def prog(f: float):
        update_progress(db, t, 0.15 + max(0.0, min(1.0, f)) * 0.72,
                        f"渲染 {int(f * 100)}%")

    out = _run_render(job, fmt, fps, prog)
    update_progress(db, t, 0.9, "出封面")
    cover = job / "cover.png"
    _cover(out, float(spec["duration"]), cover, float(spec.get("cover_at", 0.6)))

    meta = {"job_id": job_id, "template": template, "spec": spec, "format": fmt,
            "fps": fps, "out": str(out), "cover": str(cover) if cover.is_file() else "",
            "bytes": out.stat().st_size, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            "status": "done"}
    (job / "job.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1),
                                  encoding="utf-8")
    update_progress(db, t, 1.0,
                    f"动效完成：{template} · {spec['duration']}s · "
                    f"{meta['bytes'] / 1024 / 1024:.2f} MB")
    return meta


def list_jobs(project_id: int) -> list[dict]:
    root = ASSETS_ROOT / str(project_id) / "motion"
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        f = d / "job.json"
        if not f.is_file():
            continue
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        j["dir"] = str(d)
        out.append(j)
    return out


def delete_job(project_id: int, job_id: str) -> bool:
    d = ASSETS_ROOT / str(project_id) / "motion" / job_id
    if not d.is_dir():
        return False
    shutil.rmtree(d, ignore_errors=True)
    return True