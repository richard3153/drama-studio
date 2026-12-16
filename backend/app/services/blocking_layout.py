"""镜头站位布局（blocking layout）—— 多人镜的「先摆位、再给深度」层。

## 为什么要这一层

参考 bbs.monster 上 T8 的 Qwen Image 2.1 多人控制流程，它的三步是：
**① 人物站位 → ② 深度/线稿/Pose 引导 → ③ 从原图重建 3D 调视角**。
本项目对应用到的部分只有前两步，而且分工必须明确：

- **结构**（谁站在哪、离机位多远、谁挡谁）交给 ControlNet 的 depth hint；
- **身份**（这张脸是谁）交给 IPAdapter 的脸参考。

双人镜之所以会崩成"米色底大头立绘"（`p6_s3_first_00006`），就是这两件事没有分工：
两张脸参考各 0.72 权重往画面里抢，而结构通道是空的，模型只能选最省事的解——画一张肖像。

## 这里产出什么

纯程序生成，不依赖任何模型：

1. `parse_blocking()`：把 `Shot.blocking` 这种自由文本
   （`"passengers scattered, chen mo center right"`）解析成每人一个
   **归一化人体框**（x 中心 / 画面高度占比 / 纵深层）。
2. `build_depth_map()`：按人体框画一张灰度深度图——越近越亮、背景上亮下暗，
   人物是柔和胶囊体块（带脚下接触阴影）。直接喂给 SDXL ControlNet depth。
3. `blocking_tokens()`：把布局反过来写成提示词短语
   （`"chen mo at frame right, closer to camera"`），Qwen 这类没有 ControlNet
   的通道只能靠这一层拿空间关系。

## 边界

不是 3D 重建，也不打算是。文章的第三步（triposplat 从原图重建真 3D、调机位再出图）
需要额外模型与节点，本项目当前的落点是「用确定性布局图替代那一步的结构作用」。
好处是可复现、零显存、任何镜都能跑；代价是它只有"人在哪"这一层信息，
没有真实透视和遮挡关系。真要人物互相遮挡，得走白模 previz（见 shot_service）。
"""
from __future__ import annotations

import math
import re
from pathlib import Path

# 方位词 → 画面横向归一化中心（0 = 左边缘，1 = 右边缘）
_SIDE_WORDS = {
    "far left": 0.16, "left side": 0.22, "left": 0.24,
    "center left": 0.36, "centre left": 0.36,
    "center": 0.5, "centre": 0.5, "middle": 0.5,
    "center right": 0.64, "centre right": 0.64,
    "right side": 0.78, "right": 0.76, "far right": 0.84,
    "foreground": 0.5, "background": 0.5, "midground": 0.5,
}
# 纵深词 → (层号 0=最近, 纵深值 0~1)
_DEPTH_WORDS = {
    "extreme foreground": (0, 0.06),
    "foreground": (0, 0.12),
    "in front": (0, 0.14),
    "midground": (1, 0.42), "mid-ground": (1, 0.42), "middle ground": (1, 0.42),
    "behind": (2, 0.74), "background": (2, 0.8), "far background": (2, 0.9),
}
# 景别 → 单人时的人体占画面高度比例
_SIZE_SCALE = {
    "大特写": 0.92, "特写": 0.78, "近景": 0.62,
    "中景": 0.46, "中近景": 0.54, "全景": 0.3, "远景": 0.2, "大全景": 0.16,
}


def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "").strip().strip(",.;，；。"))


# 学习别名时要剔除的常见词：方位/纵深/景别/镜头语法/动词，避免把 "wide shot" 当成人名
_ALIAS_STOP = set("""
wide shot close closeup medium full extreme low high angle view shot scene frame
frame left right center centre middle side foreground background midground behind
passengers passenger people crowd person man woman girl boy he she they his her
turns turn looks look stares stare sits sit stands stand grips grab holds hold
scattered scramble balance squeezed aisle seat seats window windows light lights
flickering dim dark bright shadow shadows face eyes head hand hands body
screen door doors red blue green grey gray black white
modern tv anime style tone cel shading render palette cinematic film still
object object centered glow radio rise rises staring stare mirror figure
visible tip pen key pad panel glass shard shards wheel steering aisle seat
sharp detail reflecting off detail soft hard edge lines glow flare
the and with from into onto over under while as is are was were has have had
to of in on at by for its it them they him her their his
""".split())


def learn_aliases(records: list[tuple[list[str], str]]) -> dict[str, list[str]]:
    """从"单角色镜"的英文文本里学每个角色的英文指代（中文名 → `chen mo`）。

    **为什么需要**：角色表里只有中文名（`陈默`），而拆解出的 `blocking` 写的是拼音
    （`chen mo center right`）。原先的死板匹配永远命中不了 —— 实测 s3 的两段站位
    全被判成"未归属"，最后按出现顺序硬分配，把乘客的动作词安到了陈默头上。

    做法是数据驱动的：同一批镜头里，凡是"只有一个角色"的镜，其提示词里反复出现的
    两词英文短语，基本就是这个角色的名字（`chen mo` 在 4 个单镜里出现 4 次，
    而 `bus driver` 这类身份词也会出现 —— 用"在该角色镜里占比高、在别人镜里占比低"
    过滤掉公共词）。

    records: [(角色名列表, 该镜的英文文本)]，只喂**单角色**镜效果最好。
    """
    from collections import Counter, defaultdict

    per: dict[str, Counter] = defaultdict(Counter)
    for names, text in records:
        names = [str(n).strip() for n in (names or []) if str(n).strip()]
        if len(names) != 1:
            continue
        low = (text or "").lower()
        words = re.findall(r"[a-z][a-z'\-]+", low)
        for i in range(len(words) - 1):
            a, b = words[i], words[i + 1]
            if a in _ALIAS_STOP or b in _ALIAS_STOP:
                continue
            if len(a) < 2 or len(b) < 2:
                continue
            per[names[0]][f"{a} {b}"] += 1

    # 谁最强就归谁：一个短语同时出现在多个角色的单镜里（`modern tv`/`tv anime` 这种
    # 风格词，或 s6 司机镜里顺嘴提到的陈默），只在"第一名明显领先第二名"时才认领，
    # 否则当公共词整条丢掉 —— 宁可没别名，也不能把别人的人名安到自己头上。
    owner: dict[str, dict[str, int]] = defaultdict(dict)
    for name, cnt in per.items():
        for phrase, c in cnt.items():
            owner[phrase][name] = c

    picked: dict[str, list[tuple[str, int]]] = defaultdict(list)
    for phrase, dist in owner.items():
        ranked = sorted(dist.items(), key=lambda x: -x[1])
        best, bc = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0
        if bc < 2 or (second and bc < 2 * second):
            continue
        picked[best].append((phrase, bc))

    out: dict[str, list[str]] = {}
    for name, items in picked.items():
        items.sort(key=lambda x: -x[1])
        out[name] = [p for p, _ in items[:3]]
    return out


def _spread(layout: list[dict], min_gap: float = 0.26) -> list[dict]:
    """防重叠：同一层、横向太近的两人往两边推开，横向保持在 0.08~0.92。

    多人镜最容易犯的错是所有人物框叠在画面中央（模型据此画成一团），
    或者"未写方位"的人被分到和别人同一个 cx。
    """
    if len(layout) < 2:
        return layout
    # ① 先处理"没写方位"的人：给他一个离所有人最远的空位，别跟已知的人挤在一侧
    known = [it for it in layout
             if "方位:" in (it.get("source") or "") and "均分" not in (it.get("source") or "")]
    unknown = [it for it in layout if it not in known]
    if unknown and known:
        cands = [0.14, 0.3, 0.5, 0.7, 0.86]
        used = [it["cx"] for it in known]
        for it in unknown:
            best = max(cands, key=lambda x: min([abs(x - u) for u in used] or [1.0]))
            it["cx"] = best
            it["source"] = (it["source"] + ",空位重排") if it["source"] else "空位重排"
            used.append(best)
    for layer in (0, 1, 2):
        row = sorted([it for it in layout if it["layer"] == layer], key=lambda z: z["cx"])
        for i in range(1, len(row)):
            if row[i]["cx"] - row[i - 1]["cx"] < min_gap:
                row[i]["cx"] = round(min(0.92, row[i - 1]["cx"] + min_gap), 3)
        for i in range(len(row) - 2, -1, -1):
            if row[i + 1]["cx"] - row[i]["cx"] < min_gap:
                row[i]["cx"] = round(max(0.08, row[i + 1]["cx"] - min_gap), 3)
    return layout


def _scale_for(shot_size: str, n_people: int) -> float:
    base = 0.46
    for k, v in _SIZE_SCALE.items():
        if k in (shot_size or ""):
            base = v
            break
    # 人越多，单个越小；但按 sqrt 收敛，别把全景三人压成芝麻
    if n_people > 1:
        base = base * (1.0 / math.sqrt(n_people)) * 1.15
    return max(0.1, min(0.95, base))


def _match_person(chunk: str, names: list[str],
                  aliases: dict[str, list[str]] | None = None) -> str | None:
    low = chunk.lower()
    for n in names:
        if not n:
            continue
        if n.lower() in low:
            return n
    # 中文名对不上英文 blocking 时，用学到的英文别名（chen mo / the driver …）。
    # 取**最长命中**：`chen mo` 比顺带学到的 `to chen` 更可信。
    best, best_len = None, 0
    for who, alias_list in (aliases or {}).items():
        if who not in names:
            continue
        for a in alias_list:
            if a and a in low and len(a) > best_len:
                best, best_len = who, len(a)
    if best:
        return best
    return None


def parse_blocking(blocking: str, characters: list[str], shot_size: str = "",
                   aliases: dict[str, list[str]] | None = None) -> list[dict]:
    """把 blocking 文本解析成每人一个站位。

    返回 [{name, cx, size, depth, layer, source}]，cx/size/depth 全部归一化到 0~1。
    - 命中人名（中/英/拼音）的段落归给那个人；
    - 没点名的段落按出现顺序分给还没分配的人；
    - 完全没写方位的人，按人数均匀铺开（左/中/右），避免全叠在中间。
    """
    names = [str(x).strip() for x in (characters or []) if str(x).strip()]
    text = _clean(blocking)
    chunks = [c for c in re.split(r"[,;]| and ", text) if _clean(c)]
    assigned: dict[str, dict] = {}
    unclaimed: list[str] = []

    for c in chunks:
        who = _match_person(c, names, aliases)
        if who and who not in assigned:
            assigned[who] = {"_chunk": c}
        elif not who:
            unclaimed.append(c)

    # 没写进 blocking 的人：先看还有没有没归属的段落，再退回均匀铺开
    for n in names:
        if n in assigned:
            continue
        if unclaimed:
            assigned[n] = {"_chunk": unclaimed.pop(0)}
        else:
            assigned[n] = {"_chunk": ""}

    out: list[dict] = []
    n = max(1, len(assigned))
    order = [n for n in names if n in assigned] or list(assigned)
    for i, name in enumerate(order):
        chunk = assigned[name].get("_chunk", "")
        low = chunk.lower()
        cx, size, depth, layer, src = None, None, None, None, []

        # 方位：取最长的匹配，避免 "center right" 被 "right" 抢先
        for word in sorted(_SIDE_WORDS, key=len, reverse=True):
            if word in low:
                cx = _SIDE_WORDS[word]
                src.append(f"方位:{word}")
                break
        # 纵深：同样取最长匹配
        for word in sorted(_DEPTH_WORDS, key=len, reverse=True):
            if word in low:
                layer, depth = _DEPTH_WORDS[word]
                src.append(f"纵深:{word}")
                break

        if cx is None:
            # 没写方位：按人数均匀铺开，两人 0.35/0.65，三人 0.24/0.5/0.76
            cx = 0.5 if n == 1 else 0.5 + (i - (n - 1) / 2) * (0.52 / max(1, n - 1))
            src.append("方位:均分")
        if depth is None:
            # 没写纵深：按顺序排（先提到的更近），一律不低于中景
            depth = 0.16 + 0.28 * min(i, 2) if n > 1 else 0.2
            layer = 0 if depth < 0.3 else (1 if depth < 0.6 else 2)
            src.append("纵深:按序")

        s = size if size is not None else _scale_for(shot_size, n)
        # 英文标签：`image_prompt` 里写的是 `chen mo`/`passengers`，中文名塞进英文
        # 提示词等于没写（模型不认识），空间词必须用角色在镜头里的英文指代。
        al = (aliases or {}).get(name) or []
        label = al[0] if al else name
        out.append({
            "name": name,
            "label": label,
            "cx": round(max(0.05, min(0.95, cx)), 3),
            "size": round(s, 3),
            "depth": round(max(0.02, min(0.95, depth)), 3),
            "layer": int(layer if layer is not None else 1),
            "text": _clean(chunk),
            "source": ",".join(src) or "默认",
        })
    return _spread(out)


def blocking_tokens(layout: list[dict], shot_size: str = "",
                    looks: dict[str, str] | None = None) -> str:
    """布局 → 一句**连贯英文**（不是逗号碎片），给提示词用。

    【2026-12-07 重写】原来是 `标签 + frame left + full body` 的逗号堆叠，
    实测（`p6_s3_first_00012` ～ `00015`）SDXL 和 Qwen 都读不懂这种碎片：
    画出来的要么是两团色块，要么是座椅状的人偶。换成自然句之后，
    同一句提示词在 Qwen 上一次就出对了（`probe_multi_00001`：车厢纵深 + 司机右前 + 乘客左后）。

    产出形如：
    `two people in the scene: chen mo in dark grey uniform shirt stands frame right
     closer to camera, person 2 in dark tailored suit stands frame left further back`

    looks: {角色名: "dark grey uniform shirt"}，由调用方从角色资产槽位取。
    """
    if not layout:
        return ""
    looks = looks or {}
    segs = []
    for i, it in enumerate(layout):
        label = it.get("label") or it["name"]
        if not re.search(r"[a-zA-Z]", str(label)):
            label = f"person {i + 1}"
        look = str(looks.get(it["name"]) or "").strip().strip(",")
        # 【#295】别名解析偶尔把**道具**当成人的标签：P14 s30 的段落里出现过
        # "2 people in the scene: female long ... , id badge in dark grey oversized hoodie"，
        # 模型读成"有一个人叫 id badge"。标签一旦命中道具名词，改用性别指代。
        if re.search(r"\b(badge|card|phone|document|papers?|envelope|chip|key|screen)\b",
                     str(label), re.I):
            if "woman" in look.lower():
                label = "the woman"
            elif "man" in look.lower():
                label = "the man"
            else:
                label = f"person {i + 1}"
        who = f"{label} in {look}" if look else label
        cx = it["cx"]
        side = "frame right" if cx > 0.6 else ("frame left" if cx < 0.4 else "center frame")
        depth = it["depth"]
        near = ("closer to camera" if depth < 0.3
                else ("further back" if depth > 0.6 else "mid distance"))
        segs.append(f"{who} stands {side} {near}")
    if len(layout) == 1:
        return segs[0]
    return f"{len(layout)} people in the scene: " + ", ".join(segs)


def build_depth_map(layout: list[dict], w: int, h: int, out_path: str | Path,
                    bg_image: str | Path | None = None) -> Path:
    """按布局画一张灰度深度图（近亮远暗），给 SDXL ControlNet depth 当 hint。

    画法刻意保持"糊"：ControlNet depth 只需要大色块关系，边缘一锐利，
    模型就会去描那张图的边（出成剪影/体块人）。所以人物用软边胶囊、
    底部叠接触阴影、整体再加一次轻微模糊。

    `bg_image`：**用场景主视图当背景**，压到低调灰阶后再叠人物块。
    这是本项目的"程序化 previz"：场景图只做结构底图、不进 IPAdapter ——
    实测把场景图当 IPA 参考会跟 depth 抢构图（s3 出成"座椅状人形"），
    合成进 hint 之后结构只有一个来源，环境纵深和人物站位同时就位。
    """
    from PIL import Image, ImageDraw, ImageFilter, ImageOps

    if bg_image and Path(bg_image).exists():
        try:
            base = ImageOps.grayscale(Image.open(bg_image).convert("RGB"))
            base = ImageOps.fit(base, (w, h), method=Image.LANCZOS)
            # 压缩动态范围：场景只保留"哪里远哪里近"的大关系，细节全压掉，
            # 否则模型会去描场景图里的线条（座椅、窗框）而不是画人。
            base = base.filter(ImageFilter.GaussianBlur(radius=max(2, round(min(w, h) * 0.01))))
            base = ImageOps.autocontrast(base, cutoff=2)
            base = base.point(lambda p: int(60 + p * 0.42))
            img = base.convert("L")
            d = ImageDraw.Draw(img)
        except Exception:
            bg_image = None
    if not bg_image:
        img = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(img)
        # 背景：上亮下暗的垂直渐变（地面更近 = 更亮，天花板更远 = 更暗）
        for y in range(h):
            t = y / max(1, h - 1)
            d.line([(0, y), (w, y)], fill=int(46 + 96 * (t ** 0.85)))
        # 左右压暗，制造纵深聚拢感
        vig = Image.new("L", (w, h), 0)
        vd = ImageDraw.Draw(vig)
        for x in range(w):
            t = abs(x / max(1, w - 1) - 0.5) * 2
            vd.line([(x, 0), (x, h)], fill=int(26 * (t ** 1.6)))
        img = Image.composite(img, img.point(lambda p: max(0, p - 22)),
                              vig.point(lambda p: 255 if p > 0 else 0))
        # 【必须】composite 返回的是**新图像对象**，上面那个 `d` 还绑在旧图上。
        # 不重建的话人物会画进一张被丢弃的图里 —— 实测 hint 图只剩背景渐变，
        # ControlNet 拿到"空场景"，模型就靠 IPAdapter 画了一张大头脸。
        d = ImageDraw.Draw(img)
    else:
        # 场景底图再压一次暗角，让画面边缘往后退，人物不至于贴边
        vig = Image.new("L", (w, h), 0)
        vd = ImageDraw.Draw(vig)
        for x in range(w):
            t = abs(x / max(1, w - 1) - 0.5) * 2
            vd.line([(x, 0), (x, h)], fill=int(26 * (t ** 1.6)))
        img = Image.composite(img, img.point(lambda p: max(0, p - 22)),
                              vig.point(lambda p: 255 if p > 0 else 0))
        d = ImageDraw.Draw(img)

    # 人物：CAPSULE 体块，亮 = 近
    for it in sorted(layout, key=lambda z: -z["depth"]):  # 远的先画，近的盖上去
        bh = it["size"] * h
        bw = bh * 0.42
        cx = it["cx"] * w
        # 脚底落在画面 78%~96% 之间：越远越靠上
        foot = h * (0.96 - 0.2 * it["depth"])
        x0, x1 = cx - bw / 2, cx + bw / 2
        y0, y1 = foot - bh, foot
        val = int(236 - 120 * it["depth"])
        # 腿部/躯干：一个胶囊 + 一个头球，避免"一根柱子"
        d.rounded_rectangle([x0, y0 + bh * 0.16, x1, y1], radius=bw * 0.42, fill=val)
        head_r = bw * 0.34
        hcx, hcy = cx, y0 + bh * 0.12
        d.ellipse([hcx - head_r, hcy - head_r, hcx + head_r, hcy + head_r], fill=min(255, val + 8))
        # 接触阴影：脚下一块暗椭圆，把人和地面绑在一起
        sw, sh2 = bw * 0.9, bh * 0.06
        d.ellipse([cx - sw / 2, foot - sh2 / 2, cx + sw / 2, foot + sh2 / 2], fill=int(val * 0.45))

    img = img.filter(ImageFilter.GaussianBlur(radius=max(2, round(min(w, h) * 0.006))))
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    img.convert("L").save(p)
    return p