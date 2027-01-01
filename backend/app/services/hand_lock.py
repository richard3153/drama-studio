"""#429e 手部局部重绘（hand lock）：只重画手框那一小块，不动构图。

问题背景（#429d 验手）：4 步蒸馏档下多人镜的手会崩——垂手只剩 3 根指、指根融成一团、
拇指被吞；而同一镜去掉 LoRA 走满 20 步，五指可分、有指甲、拇指位置正确。代价是整张
728s（墙钟）/ 282s（ComfyUI 侧），13.4 倍。也就是说"整张重出"能救手但太贵。

做法：手在画面里只占 4%~9% 宽度（`hand_qc` 的 `w_frac`），那就照 `face_lock.py` 那套
「裁片 → 局部 img2img → 贴回」只重绘手框：

  ① `hand_qc.analyze()` 找手框，**只挑 `issues` 非空的手**（好手不动，省时间也避免越修越坏）；
  ② 以手框中心取 2.2× 方形裁片（带住小臂与一点背景），上采样到 512；
  ③ 裁片同时当 init（image1）和参考（image2）——手没有"手部资产图"，用自参考等于
     告诉模型"就这张，把结构改对"；
  ④ 按羽化椭圆贴回，其余像素一个都不改；
  ⑤ 贴回后**再跑一遍 `hand_qc`**，把"修好没有"写进 meta（不自评就等于没修）。

为什么走 20 步而不是 4 步蒸馏：4 步/8 步都会把手画崩（#429d 实测），拿崩的画法去修崩的
手等于白做。好在底模是 `qwen_image_2.1` int8（不是 19GB 的 2511），512×512 上 20 步
实测约 15~25 秒/手，比整张 728s 便宜一个数量级。

已知边界：
  · 手框短边 < `HAND_MIN_PX`（24px）时上采样信息不足，跳过；
  · 贴回椭圆铺到裁片边界会被截成直边（#429b 老坑），所以统一过 `_edge_fade`；
  · 手与道具/他人手交叠时，蒙版会带进一点别人的手——只贴椭圆内，重叠区域可能被重画。
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from . import face_lock as FL

HAND_LOCK_WF = "face_lock_qwen.json"   # 与脸锁同一张工作流（qwen_image_2.1 + 参考图 + NAG）
HAND_SIDE = 512              # 手区上采样边长：手框 30~110px，512 实测复判零 issue（640 反而留 gap）
HAND_CROP_FACTOR = 2.2       # 裁片边长 / 手框长边：带住小臂与一圈背景，贴回才不"浮"
HAND_LOCK_DENOISE = 0.55     # 实测四档（#429e）：0.55 是唯一一档 hand_qc 复判零 issue；
                             # 0.72 留下 dup-index-middle，0.85 直接把手糊成半透明鬼影
HAND_LOCK_STEPS = 20         # 不挂 4 步蒸馏：蒸馏档本身就是手崩的来源（#429d）
HAND_MIN_PX = 30             # 手框短边下限（低于它 landmark 本身就不可信，重绘只会编出假指节）。
                             # #429e 实测的质量分界比这个门槛更高：**45px 以上**修完指缝清晰、
                             # 贴回几乎无痕；30px 左右那只（s1 垂手）只能从"三指厚手套"变成
                             # "四指但偏细"，手腕处留一条亮边。门槛取 30 是因为"已经崩了的手
                             # 修不好也不亏"，但别指望小手能修成参考级。
HAND_MAX_HANDS = 2           # 一镜最多修几只：两人镜各一只够用，再多耗时线性涨

HAND_POS = (
    "close-up of one hand, anatomically correct hand with exactly five separate fingers, "
    "thumb plus four fingers clearly separated from each other, natural knuckles and fingernails, "
    "relaxed natural pose, the same skin tone and the same light direction as the frame, "
    "sharp clean finger edges, realistic hand proportion"
)
HAND_NEG = (
    "deformed hand, six fingers, extra finger, missing finger, fused fingers, merged fingers, "
    "webbed fingers, claw hand, wrong finger count, extra knuckle, melted hand, blurry hand, "
    "stump, amputated fingers, twisted wrist, flattened palm, distorted anatomy, "
    "two hands, hand holding nothing, text, watermark"
)


# ---------------------------------------------------------------- 找手

def hand_targets(image_path: str | Path, *, only_bad: bool = True,
                 max_hands: int = HAND_MAX_HANDS) -> tuple[list[dict], dict]:
    """返回 (要修的手, 质检报告)。手框统一转成 (x, y, w, h) 以配合 `_square_crop`。

    `only_bad=True`（默认）只挑 `issues` **或 `suspect`** 非空的手。
    · `issues`＝hand_qc 报得出来的毛病（判死/告警）——#429d 证明它的 `ok` 不可靠
      （5 张肉眼全崩的图 ok 全是 True），所以这里按"有没有报具体毛病"筛，不按 ok 筛。
    · `suspect`＝【#429f】新增的"可疑"档：指缝窄于 0.16 但没窄到判死。它不参与
      hand_qc 的 ok（不改判死口径、不触发重出），专门用来把"3 根手指被套成 5 指"
      这类几何上抓不到的手送进重绘。#429e 时 591 的两只手 issues 全空、永远轮不到。
    """
    from . import hand_qc
    rep = hand_qc.analyze(image_path)
    out: list[dict] = []
    for m in rep.get("per_hand") or []:
        b = m.get("box")
        if not b or len(b) < 4:
            continue
        x1, y1, x2, y2 = [float(v) for v in b[:4]]
        w, h = x2 - x1, y2 - y1
        if min(w, h) < HAND_MIN_PX:
            continue
        if only_bad and not (m.get("issues") or m.get("suspect") or []):
            continue
        out.append({"box": (int(x1), int(y1), int(w), int(h)),
                    "score": m.get("score"), "issues": list(m.get("issues") or []),
                    "suspect": list(m.get("suspect") or []),
                    "w_frac": m.get("w_frac")})
    # 大的先修：手越大越显眼，预算不够时优先
    out.sort(key=lambda d: -(d["box"][2] * d["box"][3]))
    return out[:max_hands], rep


# ---------------------------------------------------------------- 贴回

def _match_tone(base_crop: Image.Image, gen_crop: Image.Image, mask: Image.Image) -> Image.Image:
    """把重绘区在 **LAB 空间**的均值/方差对齐到原图同一块区域。

    为什么必须做：手区裁片只有 178~240px，重绘是在 512/640 上做的，模型顺手把整套
    明暗关系也重画了一遍——贴回后蒙版内外明度差几级，肉眼就是"手上贴了一块补丁"
    （#429e 首轮 d0.55/d0.72 两档都是这个毛病，d0.85 更是整只手糊成半透明）。
    只对齐均值与方差（不动结构、不动色相），是把"补丁感"压下去最便宜的一招。
    """
    import numpy as np
    m = np.asarray(mask, dtype=np.float32) / 255.0
    if m.sum() < 32:
        return gen_crop
    try:
        import cv2
        b = cv2.cvtColor(np.asarray(base_crop, dtype=np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
        g = cv2.cvtColor(np.asarray(gen_crop, dtype=np.uint8), cv2.COLOR_RGB2LAB).astype(np.float32)
        w3 = m[..., None]
        denom = max(float(w3.sum()), 1e-6)
        for c in range(3):
            bs, gs = b[..., c], g[..., c]
            bm = float((bs * m).sum()) / denom
            gm = float((gs * m).sum()) / denom
            bv = float((((bs - bm) ** 2) * m).sum()) / denom
            gv = float((((gs - gm) ** 2) * m).sum()) / denom
            scale = (max(bv, 1e-3) / max(gv, 1e-3)) ** 0.5
            scale = min(max(scale, 0.75), 1.35)      # 限幅：别把对比度拉爆
            g[..., c] = (gs - gm) * scale + bm
        out = cv2.cvtColor(np.clip(g, 0, 255).astype(np.uint8), cv2.COLOR_LAB2RGB)
        return Image.fromarray(out)
    except Exception as e:
        print(f"[handlock] 色调对齐失败（按原样贴回）：{e}", flush=True)
        return gen_crop


def _paste_hand(frame: Image.Image, info, gen: Image.Image, box) -> Image.Image:
    """把手区重绘结果贴回原帧。

    与 `face_lock._paste_back` 三处差异：
      · median 用 5 而不是 7——手比脸小，7 会把指缝糊成一片；
      · 混合比 0.95 而不是 0.88——手区要的是"换结构"，保留原像素会让三指幽灵透出来；
      · 贴回前先做 LAB 色调对齐（`_match_tone`）——手区小、羽化半径小，蒙版内外几级
        明度差就是一块肉眼可见的补丁。
    蒙版 1.28w × 1.38h：#429e 实测蒙版一收小（1.20/1.30、1.10/1.18）反而更差——重绘出来的
    指头会伸到手框外侧，蒙版太小就把新画的指头裁掉，复判立刻留 gap-index-middle。
    "手腕断裂"那个观感问题改用 `_match_tone` 的色调对齐压，而不是靠收蒙版。
    """
    x0, y0, side = info
    g = gen.convert("RGB").filter(ImageFilter.MedianFilter(5))
    g = g.resize((side, side), Image.LANCZOS)
    mask = Image.new("L", (side, side), 0)
    bx, by, bw, bh = box
    pad = max(4, int(side * 0.06))
    ew = min(bw * 1.28, side - 2 * pad)
    eh = min(bh * 1.38, side - 2 * pad)
    cx = (bx + bw / 2) - x0
    cy = (by + bh / 2) - y0
    cx = min(max(cx, pad + ew / 2), side - pad - ew / 2)
    cy = min(max(cy, pad + eh / 2), side - pad - eh / 2)
    ImageDraw.Draw(mask).ellipse((cx - ew / 2, cy - eh / 2, cx + ew / 2, cy + eh / 2), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(max(2.0, min(bw, bh) * 0.22)))
    mask = FL._edge_fade(mask, side)          # #429b：铺到边界的蒙版一律淡出，避免直边接缝
    base = frame.convert("RGB").copy()
    base_crop = base.crop((x0, y0, x0 + side, y0 + side))
    g = _match_tone(base_crop, g, mask)
    softened = g.filter(ImageFilter.UnsharpMask(radius=1.0, percent=90, threshold=3))
    softened = Image.blend(base_crop, softened, 0.95)
    base.paste(softened, (x0, y0), mask)
    return base


# ---------------------------------------------------------------- 单只

async def _lock_one(comfy, frame: Image.Image, *, box, work: Path, save_root: Path,
                    tag: str, src_stem: str, denoise: float,
                    on_stage=None) -> tuple[Image.Image, dict]:
    x, y, w, h = box
    crop, info = FL._square_crop(frame, (x, y, w, h), factor=HAND_CROP_FACTOR)
    if on_stage:
        on_stage(f"修手{tag}：手框 {w}x{h}，裁片 {crop.size[0]}px，{HAND_LOCK_STEPS} 步")
    work.mkdir(parents=True, exist_ok=True)
    init_local = work / f"{src_stem}_{tag}_hand.png"
    crop.resize((HAND_SIDE, HAND_SIDE), Image.LANCZOS).save(init_local)
    ref_name = await comfy.upload_image(init_local)
    init_name = ref_name           # 自参考：同一张裁片既当 init 又当参考

    wf = comfy.load_template(HAND_LOCK_WF)
    wf["9"]["inputs"]["image"] = init_name
    wf["20"]["inputs"]["image"] = ref_name
    wf["10"]["inputs"]["width"] = HAND_SIDE
    wf["10"]["inputs"]["height"] = HAND_SIDE
    wf["4"]["inputs"]["prompt"] = HAND_POS
    wf["4"]["inputs"]["negative_prompt"] = HAND_NEG
    wf["5"]["inputs"]["denoise"] = float(denoise)
    wf["5"]["inputs"]["seed"] = 0
    wf["5"]["inputs"]["steps"] = HAND_LOCK_STEPS
    outs = await comfy.run(wf, filename_prefix="drama_studio/hand_lock",
                           save_root=save_root, on_stage=on_stage)
    if not outs:
        raise RuntimeError("ComfyUI 没有返回图")
    with Image.open(outs[0]) as g:
        merged = _paste_hand(frame, info, g, box=(x, y, w, h))
    return merged, {"hand_box": [x, y, w, h], "denoise": float(denoise),
                    "steps": HAND_LOCK_STEPS, "crop": list(info), "gen": str(outs[0])}


# ---------------------------------------------------------------- 对外入口

async def lock_hands(comfy, image_path: str | Path, *, denoise: float | None = None,
                     only_bad: bool = True, max_hands: int = HAND_MAX_HANDS,
                     on_stage=None) -> tuple[Path, dict]:
    """对一帧做手部重绘。返回 (新图路径, 说明)；跳过时返回原路径与 {"skipped": 原因}。

    **不改主链路**：新图另存 `*_handlock.png`，调用方决定要不要把它当首帧。
    """
    src = Path(image_path)
    if not src.exists():
        return src, {"skipped": "图不存在"}
    try:
        targets, qc0 = hand_targets(src, only_bad=only_bad, max_hands=max_hands)
    except Exception as e:
        return src, {"skipped": f"手部检测失败：{e}"}
    if not targets:
        # 【#429f】"均未报瑕疵"这句话以前是错的：报了瑕疵但手框短边 < HAND_MIN_PX 的手
        # 会被 hand_targets 静默丢掉，#429f 端到端（镜 591 新 seed）就撞到过——qc 明确
        # 报了 gap-index-middle，实际却有瑕疵的 25px 小手一只没修、文案却说"没毛病"。
        # 按真实原因分开报，别让"修不动"被读成"没问题"。
        _small = [m for m in (qc0.get("per_hand") or [])
                  if (m.get("issues") or m.get("suspect"))
                  and min(float(m["box"][2]) - float(m["box"][0]),
                          float(m["box"][3]) - float(m["box"][1])) < HAND_MIN_PX]
        if _small:
            _why = (f"有 {len(_small)} 只回报瑕疵但太小（短边 "
                    f"{min(min(m['box'][2] - m['box'][0], m['box'][3] - m['box'][1]) for m in _small):.0f}px"
                    f" < {HAND_MIN_PX}px），关键点不可信、重绘只会编指节，已跳过")
        else:
            _why = f"没有需要修的手（检出 {qc0.get('hands', 0)} 只，均未报瑕疵）"
        return src, {"skipped": _why, "qc_before": qc0.get("why")}
    with Image.open(src) as _im:
        frame = _im.convert("RGB")
    work = src.parent / "_handlock"
    stem = src.stem.rstrip("_")
    dn = float(denoise if denoise is not None else HAND_LOCK_DENOISE)
    infos = []
    for i, t in enumerate(targets):
        frame, info = await _lock_one(comfy, frame, box=t["box"], work=work,
                                      save_root=src.parent, tag=f"p{i + 1}", src_stem=stem,
                                      denoise=dn, on_stage=on_stage)
        info["issues_before"] = t["issues"]
        info["score_before"] = t["score"]
        infos.append(info)
    dst = src.with_name(f"{stem}_handlock{src.suffix or '.png'}")
    frame.save(dst)
    # 复判：不自评就等于没修
    try:
        from . import hand_qc
        qc1 = hand_qc.analyze(dst)
    except Exception as e:
        qc1 = {"why": f"复判失败：{e}"}
    out = {"path": str(dst), "denoise": dn, "hands": infos, "count": len(infos),
           "qc_before": qc0.get("why"), "qc_after": qc1.get("why"),
           "issues_after": sum(1 for m in (qc1.get("per_hand") or []) if m.get("issues"))}
    print(f"[handlock] 完成 {dst.name} 修了 {len(infos)} 只手；"
          f"前：{qc0.get('why')} / 后：{qc1.get('why')}", flush=True)
    return dst, out
