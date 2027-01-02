# -*- coding: utf-8 -*-
"""#429k2 A/B（视频链路）：`--vram-headroom` 在 H3 / ref2va 上还有没有用。

单图 SDXL 的结论（`_ab429k_vram.py`）是：0.5G 让路有效、1.5G 过头。但视频链路的显存形态
完全不同——H3 要同时驻留 int8 底模 + 32B 文本编码器 + 视频 VAE + 音频 VAE，latent 还按
帧数线性涨（124 帧 ≈ 5s），所以单图的"临界点"结论不能直接搬过来。这个脚本量三件事：

  1) 一条视频跑多久（端到端）；
  2) 采样期间 `vram_free` 最低点（视频链路的真实峰值余量）；
  3) 可选 `--ollama`：**强制并行**一个本地 LLM 请求，看两边是不是互相踩死。
     注意这是"违规场景"——程序正常会靠 GPU 串行锁 + `_comfy_yield` 避开它。
     测它是因为它正好能把"余量到底够不够给 LLM"这件事量成数字。

用法：
  python _ab429k_video.py run auto_warm --wf turbo
  python _ab429k_video.py run auto_warm_ollama --wf turbo --ollama
  python _ab429k_video.py compare

口径提醒（与单图脚本一致）：
  · 每档至少 cold + warm 各一次，只用 warm 下结论；
  · 切档必须重启 ComfyUI，权重会重新加载，所以 cold 那次一定含加载开销。
"""
import faulthandler
import json
import os
import statistics
import sys
import threading
import time

import httpx

# 【#429k4 现场】长镜/慢档跑到 20 分钟以上时，探针进程会静默消失（exit -1073741819
# 访问冲突），连一行输出都不留——任务在 ComfyUI 侧其实跑成功了，数字却丢了。
# 所以：① native 崩溃栈写盘；② 采样过程**边跑边落盘**，崩了也还剩半份数据；
# ③ 采样复用同一个连接（原来每 0.4s 新建一个 Client，26 分钟就是 4000 次握手）。
try:
    _fh = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "_ab429k_video_crash.log"), "a", encoding="utf-8")
    faulthandler.enable(file=_fh, all_threads=True)
except Exception:
    pass
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

COMFY = os.getenv("DRAMA_COMFYUI_URL", "http://127.0.0.1:8188").rstrip("/")
BACKEND = os.getenv("DRAMA_BACKEND_URL", "http://127.0.0.1:8766").rstrip("/")
OLLAMA = os.getenv("DRAMA_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
WF_DIR = os.path.join(os.path.dirname(OUT_DIR), "workflows")

FIRST_FRAME = os.path.join(OUT_DIR, "projects", "47", "shots", "p47_s9_first_00014_handlock.png")
PROMPT = ("an ancient chinese swordsman standing on a cliff at dusk, wind moving his robe, "
          "slow camera push in, cinematic, photorealistic")
SEED = 20270102
SAMPLE_S = 1.0                   # 0.4s 太密：长镜跑 20 分钟就是 3000+ 次握手，实测会把进程拖崩
VIDEO_TIMEOUT_S = 3600          # 8G 卡跑一条 124 帧是"很久"的量级，别用短超时误判失败


def vram() -> dict:
    with httpx.Client(timeout=6) as c:
        d = c.get(f"{COMFY}/system_stats").json()["devices"][0]
    return {"free_gb": d["vram_free"] / 1024 ** 3,
            "total_gb": d["vram_total"] / 1024 ** 3}


def live_profile() -> dict:
    try:
        with httpx.Client(timeout=8) as c:
            s = c.get(f"{BACKEND}/api/settings").json()
        cv = s.get("comfy_vram") or {}
        return {"profile": cv.get("profile"), "headroom_gb": cv.get("headroom_gb"),
                "launch_args": cv.get("args") or []}
    except Exception:
        return {"profile": None, "headroom_gb": None, "launch_args": []}


def wait_ready(limit_s: float = 900.0) -> bool:
    """就绪判据不是 `/system_stats`。

    【#429k4 现场】冷启动时 `/system_stats` 早就应答了，但自定义节点还在逐个加载，
    这时提交的 prompt 会被吞掉（队列空、history 空、显存全程空闲）。所以改成等
    `/object_info` 里能查到 H3 的两个核心节点——那才是"能接活"的时刻。
    """
    t0 = time.time()
    while time.time() - t0 < limit_s:
        try:
            with httpx.Client(timeout=30) as c:
                oi = c.get(f"{COMFY}/object_info").json()
            if "MiniMaxH3ImageToVideo" in oi and "MiniMaxH3ReferenceToVideo" in oi:
                vram()
                return True
        except Exception:
            pass
        time.sleep(10)
    return False


def upload_first_frame() -> str:
    p = FIRST_FRAME
    if not os.path.exists(p):
        raise SystemExit(f"首帧不存在：{p}")
    with httpx.Client(timeout=120) as c:
        with open(p, "rb") as f:
            r = c.post(f"{COMFY}/upload/image",
                       files={"image": (os.path.basename(p), f, "image/png")},
                       data={"overwrite": "true", "subfolder": "drama_studio_in"})
        r.raise_for_status()
        d = r.json()
    sub = d.get("subfolder") or ""
    return f"{sub}/{d['name']}" if sub else d["name"]


def build_graph(wf: str, img_name: str, length: int, steps: int,
                w: int, h: int) -> dict:
    """在真实模板上只改这几处：提示词、尺寸、帧数、步数、首帧、seed。

    【#429k4】补三档，覆盖用户点名的"没测"部分：
      · `r2v`        —— 纯 r2v（`video_h3_r2v.json`，ReferenceToVideo 25 步、无 LoRA 无 AddGuide）
      · `pika6`      —— i2v + pika LoRA + lcm 6 步（`video_h3_pika6.json`）
      · `pika6_r2v`  —— ref2va + pika LoRA + lcm 6 步（`video_h3_pika6_ref2va.json`）
    口径与 `shot_service` 一致：r2v 系列模板里**没有 LoadImage**，参考图靠
    `video_refs.attach` 追加 200+ 节点、`ref_images` 必须是嵌套 dict。
    """
    path = os.path.join(WF_DIR, f"video_h3_{wf}.json")
    g = json.load(open(path, encoding="utf-8"))
    # 模板里可能带 `_note` 说明键（不是节点）。留着它提交会 500：
    # ComfyUI 的 on_prompt_handler 会对每个 value 调 .get()，撞上 str 就炸。
    g.pop("_note", None)
    if wf == "turbo":
        n = g["104"]["inputs"]
        n.update({"prompt": PROMPT, "width": w, "height": h, "length": length,
                  "first_frame": ["110", 0], "last_frame": None})
        g["110"]["inputs"]["image"] = img_name
        g["105"]["inputs"]["noise_seed"] = SEED
        g["107"]["inputs"]["steps"] = steps or 4
    elif wf == "r2v":
        # 纯 r2v：参考图当"唯一依据"，不锁首帧。25 步是模板默认（无 4 步蒸馏 LoRA），
        # 逐档都要跑满，所以默认沿用模板步数——这里只在显式给了 --steps 时覆盖。
        n = g["104"]["inputs"]
        n.update({"prompt": "<Picture 1> the swordsman in the reference image. " + PROMPT,
                  "width": w, "height": h, "length": length})
        g["200"] = {"class_type": "LoadImage", "inputs": {"image": img_name}}
        n["ref_images"] = {"ref_image_0": ["200", 0]}
        g["105"]["inputs"]["noise_seed"] = SEED
        if steps:
            g["107"]["inputs"]["steps"] = steps
        steps = steps or int(g["107"]["inputs"].get("steps") or 25)
    elif wf in ("pika6", "pika6_ref2va"):
        # pika6 家族：lcm + ManualSigmas（7 个 sigma = 6 步），步数由 sigmas 决定，
        # 传 --steps 不生效（这里如实打印实际步数，别让人误以为跑的是 4 步）。
        n = g["104"]["inputs"]
        if wf == "pika6":
            n.update({"prompt": PROMPT, "width": w, "height": h, "length": length,
                      "first_frame": ["110", 0], "last_frame": None})
            g["110"]["inputs"]["image"] = img_name
        else:
            n.update({"prompt": "<Picture 1> the swordsman in the reference image. " + PROMPT,
                      "width": w, "height": h, "length": length})
            g["200"] = {"class_type": "LoadImage", "inputs": {"image": img_name}}
            n["ref_images"] = {"ref_image_0": ["200", 0]}
        g["105"]["inputs"]["noise_seed"] = SEED
        sig = str(g.get("107", {}).get("inputs", {}).get("sigmas") or "")
        steps = max(0, len([x for x in sig.split(",") if x.strip()]) - 1) or steps
    elif wf == "ref2va":
        # 用项目真实在跑的 ref2va 档：guide_lora4（参考图 + AddGuide 锁首帧 + 4 步蒸馏 LoRA）。
        # 【#385b 现场】ReferenceToVideo 没有 first_frame 输入，首帧要经 MiniMaxH3AddGuide
        # 写进 minimax_keyframes[0]；没有真尾帧时**必须把 121 摘掉**并把 BasicGuider 直接
        # 接到 120，否则 121 会退回首帧、等于把末帧也钉在起手构图上。
        g = json.load(open(os.path.join(WF_DIR, "video_h3_ref2va_guide_lora4.json"),
                           encoding="utf-8"))
        n = g["104"]["inputs"]
        n.update({"prompt": "<Picture 1> the swordsman in the reference image. " + PROMPT,
                  "width": w, "height": h, "length": length})
        g["110"]["inputs"]["image"] = img_name
        g.pop("121", None)
        g["108"]["inputs"]["conditioning"] = ["120", 0]
        # autogrow 输入必须是嵌套 dict（写成扁平的 ref_image_0 会过校验、跑起来才炸）
        n["ref_images"] = {"ref_image_0": ["110", 0]}
        g["105"]["inputs"]["noise_seed"] = SEED
        g["107"]["inputs"]["steps"] = steps or 4
    else:
        raise SystemExit(f"未知工作流 {wf}")
    return g, steps


class OllamaProbe(threading.Thread):
    """并行打一个本地 LLM 请求，量它在 ComfyUI 吃满显存时的真实吞吐。"""

    def __init__(self, model: str, num_predict: int = 400):
        super().__init__(daemon=True)
        self.model, self.num_predict = model, num_predict
        self.t0 = self.t1 = None
        self.tokens = 0
        self.error = ""
        self.done = False

    def run(self) -> None:
        self.t0 = time.time()
        try:
            with httpx.Client(timeout=600) as c:
                with c.stream("POST", f"{OLLAMA}/api/generate",
                              json={"model": self.model, "prompt":
                                    "用中文写一段 400 字的武侠场景描写，不要标题，不要解释。",
                                    "stream": True, "keep_alive": "2m",
                                    "options": {"num_predict": self.num_predict}}) as r:
                    r.raise_for_status()
                    for line in r.iter_lines():
                        if not line:
                            continue
                        try:
                            d = json.loads(line)
                        except Exception:
                            continue
                        self.tokens = d.get("eval_count") or self.tokens
                        if d.get("done"):
                            break
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
        self.t1 = time.time()
        self.done = True


def run_once(tag: str, wf: str = "turbo", length: int = 124, steps: int = 0,
             w: int = 768, h: int = 1344, with_ollama: bool = False,
             ollama_model: str = "") -> dict:
    img = upload_first_frame()
    graph, steps = build_graph(wf, img, length, steps, w, h)
    # 长镜（362 帧 = 15s）是按帧数线性涨的，超时要跟着放大，否则会被脚本自己掐断
    limit_s = VIDEO_TIMEOUT_S * max(1.0, length / 124.0)
    prof = live_profile()
    try:
        with httpx.Client(timeout=30) as c:
            c.post(f"{COMFY}/queue", json={"clear": True})
            c.post(f"{COMFY}/free", json={"unload_models": True, "free_memory": True})
    except Exception:
        pass
    time.sleep(2)
    base = vram()
    ol = OllamaProbe(ollama_model) if with_ollama and ollama_model else None
    if ol:
        ol.start()
        time.sleep(1.5)                    # 让 Ollama 先把权重拉上卡，形成真争抢
    t0 = time.time()
    with httpx.Client(timeout=60) as c:
        r = c.post(f"{COMFY}/prompt", json={"prompt": graph})
        if r.status_code != 200:
            raise SystemExit(f"提交失败 {r.status_code}: {r.text[:600]}")
        pid = r.json()["prompt_id"]
    samples, done_at, nodes = [], None, ""
    part = os.path.join(OUT_DIR, f"_ab429k_video_{tag}.part.json")

    def _queued(p: str) -> bool:
        """提交 ≠ 开跑。冷启动期 ComfyUI 的 /system_stats 早就能应答（节点还没加载完），
        此时提交的 prompt 会被吞掉——队列空、history 空、显存全程空闲，看起来像"跑完了没数字"。"""
        try:
            with httpx.Client(timeout=8) as cc:
                q = cc.get(f"{COMFY}/queue").json()
                for it in (q.get("queue_running") or []) + (q.get("queue_pending") or []):
                    if len(it) > 1 and it[1] == p:
                        return True
                h = cc.get(f"{COMFY}/history/{p}").json()
                return bool(h)
        except Exception:
            return True                     # 查询本身失败时不要误判成"没进队列"

    _tq = time.time()
    while not _queued(pid) and time.time() - _tq < 60:
        time.sleep(3)
    if not _queued(pid):
        raise SystemExit("提交被吞（60s 内没进队列，多半是 ComfyUI 冷启动没就绪）")

    def _dump_part(extra: dict | None = None) -> None:
        """边跑边落盘：进程再怎么炸，至少还剩一条显存曲线可用。"""
        ok = [s for s in samples if s is not None]
        pr = {"tag": tag, "workflow": wf, "pid": pid, "steps": steps,
              "length": length, "size": [w, h],
              "profile": prof["profile"], "launch_args": prof["launch_args"],
              "free_before_gb": round(base["free_gb"], 2),
              "elapsed_s": round(time.time() - t0, 1),
              "samples": len(ok),
              "free_min_gb": round(min(ok), 2) if ok else None,
              "free_avg_gb": round(statistics.mean(ok), 2) if ok else None,
              "series_gb": [round(x, 2) for x in ok],
              "partial": True,
              "written_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        if extra:
            pr.update(extra)
        with open(part, "w", encoding="utf-8") as f:
            json.dump(pr, f, ensure_ascii=False, indent=1)

    with httpx.Client(timeout=10) as c:      # 采样全程复用同一条连接
        while time.time() - t0 < limit_s:
            try:
                dv = c.get(f"{COMFY}/system_stats").json()["devices"][0]
                samples.append(dv["vram_free"] / 1024 ** 3)
            except Exception:
                pass
            if len(samples) % 30 == 1:
                try:
                    _dump_part()
                except Exception:
                    pass
            try:
                hh = c.get(f"{COMFY}/history/{pid}").json()
            except Exception:
                hh = {}
            if hh and pid in hh:
                st = hh[pid].get("status") or {}
                if st.get("completed") or st.get("status_str") == "success":
                    done_at = time.time() - t0
                    nodes = ",".join(m[0] for m in (st.get("messages") or []) if m)[-160:]
                    break
                if st.get("status_str") == "error":
                    _dump_part({"error": json.dumps(st)[:800]})
                    raise SystemExit(f"任务报错：{json.dumps(st)[:800]}")
            time.sleep(SAMPLE_S)
    if done_at is None:
        _dump_part({"error": "timeout"})
        raise SystemExit(f"{limit_s}s 未完成，放弃")
    time.sleep(3)
    after = vram()
    if ol:
        for _ in range(120):               # 先等 LLM 自己收尾（最多 60s），别拿没跑完的数字
            if ol.done:
                break
            time.sleep(0.5)
    clean = [s for s in samples if s is not None]
    res = {
        "tag": tag, "workflow": wf,
        "profile": prof["profile"], "headroom_gb": prof["headroom_gb"],
        "launch_args": prof["launch_args"],
        "size": [w, h], "length": length, "steps": steps, "seed": SEED,
        "free_before_gb": round(base["free_gb"], 2),
        "total_gb": round(base["total_gb"], 2),
        "seconds": round(done_at, 1),
        "free_min_gb": round(min(clean), 2) if clean else None,
        "free_avg_gb": round(statistics.mean(clean), 2) if clean else None,
        "free_after_gb": round(after["free_gb"], 2),
        "samples": len(clean),
        "nodes": nodes,
        "ollama": None,
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if ol:
        el = (ol.t1 - ol.t0) if ol.t0 and ol.t1 else None
        res["ollama"] = {
            "model": ol.model, "seconds": round(el, 1) if el else None,
            "tokens": ol.tokens,
            "tok_per_s": round(ol.tokens / el, 2) if el and ol.tokens else None,
            "done": ol.done, "error": ol.error,
        }
    p = os.path.join(OUT_DIR, f"_ab429k_video_{tag}.json")
    with open(p, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=1)
    try:
        os.remove(part)                    # 正式结果已落盘，半成品不带出去
    except OSError:
        pass
    print(json.dumps(res, ensure_ascii=False, indent=1))
    print(f"\n已写入 {p}")
    return res


def compare() -> None:
    import glob
    rows = []
    for p in sorted(glob.glob(os.path.join(OUT_DIR, "_ab429k_video_*.json"))):
        try:
            rows.append(json.load(open(p, encoding="utf-8")))
        except Exception:
            pass
    if len(rows) < 2:
        print("还缺结果：至少两份 _ab429k_video_*.json")
        return
    print("=" * 108)
    hdr = [f"{r['tag'][:18]:<19}" for r in rows]
    print(f"{'指标':<20}" + "".join(hdr))
    print("-" * 108)
    for name, key, unit in (("单条视频耗时", "seconds", "s"),
                            ("采样期最低空闲显存", "free_min_gb", "G"),
                            ("采样期平均空闲显存", "free_avg_gb", "G"),
                            ("跑完之后空闲显存", "free_after_gb", "G")):
        cells = []
        for r in rows:
            v = r.get(key)
            cells.append(f"{v}{unit}" if v is not None else "—")
        print(f"{name:<20}" + "".join(f"{c:<19}" for c in cells))
    ol = []
    for r in rows:
        o = r.get("ollama")
        ol.append(f"{(o['tok_per_s'] or 0):.2f}t/s" + (" ERR" if o.get("error") else "")
                  if o else "—")
    print(f"{'并行 LLM 吞吐':<20}" + "".join(f"{c:<19}" for c in ol))
    print("=" * 108)
    for r in rows:
        print(f"  · {r['tag']}: {r['workflow']} {r['size'][0]}x{r['size'][1]} "
              f"{r['length']}f {r['steps']}步  {r['measured_at']}  "
              f"{' '.join(r.get('launch_args') or []) or '（无附加参数）'}")
    print("读法：视频链路的峰值余量看最低空闲显存；并行 LLM 吞吐那一行是'真抢'的证据。")


if __name__ == "__main__":
    args = sys.argv[1:]
    cmd = args[0].strip().lower() if args else ""
    if cmd == "compare":
        compare()
    elif cmd == "run":
        tag = args[1] if len(args) > 1 else "auto_warm"
        opts = {}
        for i, a in enumerate(args):
            if a == "--wf" and i + 1 < len(args):
                opts["wf"] = args[i + 1]
            elif a == "--len" and i + 1 < len(args):
                opts["length"] = int(args[i + 1])
            elif a == "--steps" and i + 1 < len(args):
                opts["steps"] = int(args[i + 1])
            elif a == "--wh" and i + 1 < len(args):
                w, h = args[i + 1].lower().split("x")
                opts["w"], opts["h"] = int(w), int(h)
            elif a == "--model" and i + 1 < len(args):
                opts["ollama_model"] = args[i + 1]
        with_ollama = "--ollama" in args
        if not wait_ready():
            raise SystemExit("ComfyUI 900s 内没就绪")
        # 【#429m】抢整机显卡锁再开跑：后端正在出图时等它，而不是两边同时提交。
        # 本轮两次把 ComfyUI 打崩（362 帧 OOM、qwen4 并行）以及"探针互相清队列"
        # 造成的假失败，都是缺这一层——见 app/scheduler/gpu_lockfile.py。
        sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        from app.scheduler import gpu_lockfile as _GL
        try:
            with _GL.hold_sync(f"probe:{tag}", kind="probe", wait_s=600):
                run_once(tag, opts.get("wf", "turbo"), opts.get("length", 124),
                         opts.get("steps", 0), opts.get("w", 768), opts.get("h", 1344),
                         with_ollama, opts.get("ollama_model", ""))
        except _GL.GpuBusy as e:
            raise SystemExit(f"显卡被占：{e}")
    else:
        print(__doc__)
    # 结果已落盘，别让解释器退出阶段（httpx/线程 teardown）再把进程带崩
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)
