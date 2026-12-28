"""图片 → 分镜（#395）：把用户上传的一组图读成"图片卡"，再串成一条能直接开拍的分镜。

【为什么放在「创意/大纲 → 生成分集」这一环】
这一环原来的输入只有文字（一句话 / 整本设定）。现场最常见的另一种起点是**手上一堆图**：
手绘草稿、别人家的参考图、自己拍的照着、AI 出的一批角色/场景图。用户要的不是"图生图"，
而是"这几张图连起来是个什么故事、该怎么拍成片子"。所以这里做的是**读图 + 串联 + 落分镜**，
不是图像处理。

【两段式，不让一个模型干完】
① 逐图取证（视觉模型，`qwen3-vl:2b`）：一张图两个极短问题 → 景别/主体/英文一句话描述、
   场景/道具/画面文字/情绪/可拍的运动。分成两问是 frame_qc 那条教训的延续：qwen3-vl 的
   thinking 通道关不掉，问题一长就把 num_predict 烧在思考上，JSON 一个字都出不来。
② 串联叙事（文本模型，走 `breakdown` 角色 → 现在是 `gemma4:e4b`）：拿到 N 张图片卡 +
   用户的一句话创意，输出 1 集的分镜表：每张图对应 1 个镜头（允许 1 图拆 2 镜），
   镜头之间要有动机（上一镜的结束状态是下一镜的起点），台词/时长/转场一并给出。

【落库口径：图直接当首帧】
分镜不是只写成文字给人看——每镜都建一条 `shots` 记录，`first_frame_path` 指向**用户那张图**
（复制进项目 shots 目录，命名同程序产物 `p{pid}_s{idx}_upload_*.png`），`status=first_ready`。
这样这条线立刻能往下走：出视频（i2v 直接吃这张图）、配音、剪辑、成片，不必先等出图。
副作用要写清：这些镜头的 `qc_status` 是空的（没跑质检），`image_prompt` 是"这张图是什么"
的英文摘要——若用户后来点"重出首帧"，出的是**同题材的新图**，不是这张原图的衍生。

【#397 多集切分】
一组图不再只能串一集。`episodes` 参数：0=自动、N=指定集数。
- 自动：≤6 张图维持老行为（一集）；≥7 张按 `ceil(n/4)` 集，边界交给模型按节拍定；
- 指定 N：模型定边界，硬保证「恰好 N 集、图号升序不重不漏、每集 ≥2 张」（图不够时自动压到 n//2 集）；
- 每集独立走一次串联，并把**上一集的 logline/hook 作为前情**传进去，避免各集自说自话；
- 模型给的分组不合法时退回均分（宁可靠均分，也不让一次坏输出把整组图吞掉）。

【#397 画幅自动适配】
上传图与项目画幅常常不一致（16:9 参考图进 9:16 竖屏项目）。以前原样复制，后果是 i2v
按竖屏出图时人物被拉扁、成片里要么两侧黑边要么被裁掉半张脸。现在落库前统一适配到
`aspect.frame_dims(项目画幅)`：
- `auto`（默认）：比例对数差 ≤12% 走**居中裁切**（几乎看不出，且不留黑边）；超过 12% 走
  **模糊补边**（同图放大虚化当背景，主体完整不丢），不会出现一块黑板；
- `crop` / `pad` / `keep` 可手动钉死；适配结果写进 `qc_note`，用户能看到"原图 16:9 已补边"。

【刻意不做的事】
- 不猜角色姓名：图里认不出人名，`characters_json` 留空，不硬编造（下游按人名检索资产会全错）。
- 不自动改项目风格锁：图可能是外包风格，但整片风格由用户的项目设定说了算。
- 不覆盖已有分集：只追加（idx = 现有最大 + 1），重跑就再追加，用户自己删。
"""
from __future__ import annotations

import base64
import io
import json
import re
import shutil
import time
from pathlib import Path

import httpx
from sqlalchemy import select

from ..config import ASSETS_ROOT, OLLAMA_URL
from ..db import AssetImage, Episode, Project, Shot

# 送进视觉模型的图：长边 768。ollama 强制每张图 ≥1024 视觉 token，缩得再小也不省，
# 但 768 能省编码/传输时间，且景别/主体/道具这些判断完全够用（560 是质检图的档，
# 这里要读"画面里有什么"，稍微给大一点）。
IMG_MAX_SIDE = 768
VISION_TIMEOUT = 180.0
VISION_NUM_PREDICT = 700
MAX_IMAGES = 24          # 一次串联的图片上限：多了 LLM 上下文塞不下，也会把一集撑成 24+ 镜
DEFAULT_DUR = 4

# ---- #397 多集切分 / 画幅适配 ----
EP_MAX = 12              # 一组图最多切几集（再多就是"每图一集"，没有叙事意义）
GROUP_MIN = 2            # 一集至少几张图（图不够时由调用方压集数，不硬造单图集）
AUTO_EP_MAX_IMGS = 6     # 自动模式下 ≤6 张仍串一集（保持 #395 老行为，不惊动小批量用法）
AUTO_IMGS_PER_EP = 4     # 自动模式下每集约几张图
FIT_MODES = ("auto", "crop", "pad", "keep")
CROP_AR_TOL = 0.12       # 比例对数差 ≤12%：裁切几乎看不出且不留黑边；超过就补边保内容

# 景别归一：视觉模型会把选项原样抄回来（实测出现过"全景或中景或近景或特写"直接进库），
# 这里按"最先出现的那个词"取，取不到才回中景。
_SIZES = ("大特写", "特写", "近景", "中景", "全景", "远景")


def _norm_size(s) -> str:
    s = str(s or "")
    best, pos = "中景", 10 ** 9
    for k in _SIZES:
        i = s.find(k)
        if 0 <= i < pos:
            best, pos = k, i
    return best


# 运动词 → 英文运镜词块（`video_prompt` 走的是英文短片语料，塞中文进去等于噪声）
_MOTION_EN = (("推近", "slow push in"), ("拉远", "slow pull out"),
              ("横摇", "slow pan"), ("环绕", "slow orbit"), ("跟", "slow tracking"),
              ("升", "slow crane up"), ("降", "slow crane down"),
              ("俯", "slow tilt down"), ("仰", "slow tilt up"),
              ("推", "slow push in"), ("摇", "slow pan"))


def _motion_en(m: str) -> str:
    """"静止/固定"这类明确不动的，返回空串（由调用方给静态镜头话术），不要硬翻成 "still"。"""
    m = str(m or "").strip()
    if not m or any(k in m for k in ("静止", "固定", "不动", "无")):
        return ""
    for k, en in _MOTION_EN:
        if k in m:
            return en
    return ""


def _video_prompt_for(motion: str) -> str:
    en = _motion_en(motion)
    # 空提示词喂 i2v 会让模型乱动；静态镜头也要给一句"只做微动"的话术。
    return (f"camera {en}, natural subtle motion of the subject"
            if en else "static locked-off camera, only natural subtle micro motion, no camera move")


# ---------------------------------------------------------------- 画幅适配（#397）

def _ar(size: tuple[int, int]) -> float:
    return float(size[0]) / float(max(1, size[1]))


def _ar_err(src: tuple[int, int], dst: tuple[int, int]) -> float:
    import math
    return abs(math.log(max(1e-6, _ar(src)) / max(1e-6, _ar(dst))))


def frame_size(aspect: str | None) -> tuple[int, int]:
    """项目画幅对应的首帧落盘分辨率（与出图同桶，见 app/aspect.py）。"""
    from .. import aspect as _asp
    return _asp.frame_dims(aspect)


def fit_frame(src: str | Path, dst: str | Path, aspect: str | None = "9:16",
              mode: str = "auto") -> dict:
    """把一张用户图适配到项目画幅，返回「怎么改的」给界面与 qc_note 用。

    | 模式 | 做什么 | 什么时候是对的 |
    | --- | --- | --- |
    | auto | 比例差 ≤12% 裁切，超过补边 | 默认。细节不丢、也不留黑边 |
    | crop | 居中裁切（内容铺满） | 主体在画面中部、边缘可舍 |
    | pad  | 原图完整 + 同图虚化补边 | 主体贴边/构图不能裁（横幅进竖屏） |
    | keep | 原样复制 | 用户明确要"就用这张，别动" |

    补边不用纯黑：黑边在成片里像"图贴错"，用同图放大 1.18 倍 + 高斯虚化 + 压暗当底，
    观感接近"主体后面的环境"，这也是 `shot_service` 里纸质道具备用同一套手法。
    """
    from PIL import Image, ImageFilter

    src, dst = Path(src), Path(dst)
    want = (mode or "auto").strip().lower()
    if want not in FIT_MODES:
        want = "auto"
    tw, th = frame_size(aspect)
    try:
        with Image.open(src) as im0:
            im0.load()
            sw, sh = im0.size
            err = _ar_err((sw, sh), (tw, th))
    except Exception:
        shutil.copyfile(src, dst)
        return {"mode": "keep", "src": [0, 0], "dst": [0, 0], "ar_err": 0.0,
                "note": "读不出尺寸，原样复制"}
    if want == "keep" or err < 0.004:
        shutil.copyfile(src, dst)
        same = err < 0.004
        return {"mode": "keep", "src": [sw, sh], "dst": [sw, sh], "ar_err": round(err, 3),
                "note": ("画幅本就一致" if same else
                         f"按要求原样保留（{sw}×{sh}，与项目画幅不一致）")}
    use = want
    if want == "auto":
        use = "crop" if err <= CROP_AR_TOL else "pad"
    try:
        with Image.open(src) as im0:
            im = im0.convert("RGB")
            if use == "crop":
                k = max(tw / im.width, th / im.height)
                nw, nh = max(tw, int(round(im.width * k))), max(th, int(round(im.height * k)))
                im = im.resize((nw, nh), Image.LANCZOS)
                x, y = (nw - tw) // 2, (nh - th) // 2
                out = im.crop((x, y, x + tw, y + th))
            else:                     # pad：虚化同图铺底 + 完整主体居中
                bg = im.copy()
                k = max(tw / bg.width, th / bg.height) * 1.18
                bg = bg.resize((max(1, int(bg.width * k) + 2), max(1, int(bg.height * k) + 2)),
                               Image.LANCZOS)
                bg = bg.filter(ImageFilter.GaussianBlur(radius=max(14, tw / 15)))
                bx, by = max(0, (bg.width - tw) // 2), max(0, (bg.height - th) // 2)
                canvas = bg.crop((bx, by, bx + tw, by + th)).point(lambda v: int(v * 0.72))
                k2 = min(tw / im.width, th / im.height)
                fg = im.resize((max(1, int(im.width * k2)), max(1, int(im.height * k2))),
                               Image.LANCZOS)
                canvas.paste(fg, ((tw - fg.width) // 2, (th - fg.height) // 2))
                out = canvas
    except Exception as e:
        shutil.copyfile(src, dst)
        return {"mode": "keep", "src": [sw, sh], "dst": [sw, sh], "ar_err": round(err, 3),
                "note": f"适配失败原样复制（{type(e).__name__}）"}
    suffix = dst.suffix.lower()
    if suffix in (".jpg", ".jpeg"):
        out.save(dst, quality=95, subsampling=0)
    else:
        out.save(dst)
    label = {"crop": "居中裁切", "pad": "模糊补边", "keep": "原样"}.get(use, use)
    return {"mode": use, "src": [sw, sh], "dst": [tw, th], "ar_err": round(err, 3),
            "note": f"{sw}×{sh}→{tw}×{th} {label}"}


# ---------------------------------------------------------------- 多集切分（#397）

def _even_groups(n: int, k: int) -> list[list[int]]:
    """均分兜底：n 张图分 k 段，前几段各多一张。"""
    k = max(1, min(k, n))
    base, extra = divmod(n, k)
    out, cur = [], 1
    for i in range(k):
        size = base + (1 if i < extra else 0)
        out.append(list(range(cur, cur + size)))
        cur += size
    return out


def want_groups(n: int, want: int = 0) -> int:
    """这次要切几集（不含模型意见，只算约束下的目标数）。"""
    try:
        want = int(want or 0)
    except Exception:
        want = 0
    if want > 1:
        # 图不够时压集数（每集至少 GROUP_MIN 张），不硬造"一图一集"
        return max(1, min(want, EP_MAX, n // GROUP_MIN))
    if want == 1:
        return 1
    if n <= AUTO_EP_MAX_IMGS:
        return 1
    return max(1, min(EP_MAX, -(-n // AUTO_IMGS_PER_EP)))


def _norm_groups(raw, n: int, k: int) -> list[dict] | None:
    """校验/修补模型的分组：不合法返回 None（调用方走均分）。

    允许它写 `images:[1,2]` 或 `from:1,to:2`；不允许重、漏、乱序、空组。
    """
    if not isinstance(raw, list) or not raw:
        return None
    groups: list[dict] = []
    seen: set[int] = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        nums = item.get("images")
        if not isinstance(nums, list):
            lo, hi = item.get("from"), item.get("to")
            try:
                nums = list(range(int(lo), int(hi) + 1))
            except Exception:
                return None
        idxs: list[int] = []
        for v in nums:
            try:
                i = int(v)
            except Exception:
                continue
            if 1 <= i <= n and i not in seen:
                seen.add(i)
                idxs.append(i)
        if not idxs:
            continue
        groups.append({"images": sorted(idxs),
                       "title": str(item.get("title") or "").strip()[:30],
                       "logline": str(item.get("logline") or "").strip()[:120],
                       "hook": str(item.get("hook") or "").strip()[:60]})
    if not groups:
        return None
    # 漏图：剩下的一律并进最后一段（"少了三张"比"多出一集空洞"更不能接受）
    missing = [i for i in range(1, n + 1) if i not in seen]
    if missing:
        groups[-1]["images"] = sorted(groups[-1]["images"] + missing)
    if len(groups) != k:
        return None
    if any(len(g["images"]) < 1 for g in groups):
        return None
    return groups


def _split_prompt(cards: list[dict], idea: str, genre_txt: str, k: int) -> str:
    n = len(cards)
    return (
        f"【图片卡】共 {n} 张，顺序即故事顺序：\n{_cards_block(cards)}\n\n"
        f"【用户的一句话创意】（可为空）：{idea or '（无，请按图片自己判断）'}\n"
        f"【题材/风格】：{genre_txt or '不限'}\n"
        f"请把 {n} 张图**切成 {k} 集**竖屏短剧，输出 JSON：\n"
        '{"episodes":[{"images":[1,2,3],"title":"本集标题≤12字",'
        '"logline":"本集一句话故事≤40字","hook":"本集结尾钩子≤25字"}]}\n'
        f"硬规则：恰好 {k} 个元素；图号连续升序、每张图只出现一次、不许漏（1..{n} 全要到）；"
        "切点要落在**节拍转折**上（换场景/换时间/矛盾升级/一次反转之后），"
        "不要按张数平均切；每集要能独立看懂，且结尾留钩子。只输出 JSON。"
    )


async def plan_split(cards: list[dict], idea: str, genre_txt: str, want: int = 0,
                     on_stage=None) -> list[dict]:
    """决定「这几张图怎么分集」→ [{images, title, logline, hook}]。

    分两档：小批量（≤6 张且没指定集数）直接一集，不多烧一次调用；
    要分集时才问模型，模型不给合法答案就均分兜底（永远返回可用的分组）。
    """
    n = len(cards)
    k = want_groups(n, want)
    if k <= 1:
        return [{"images": list(range(1, n + 1)), "title": "", "logline": "", "hook": ""}]
    if on_stage:
        on_stage(f"给 {n} 张图分集（目标 {k} 集）")
    model = ""
    try:
        from .shot_pipeline import shot_model
        model = shot_model()
    except Exception:
        model = ""
    try:
        from .script_service import _chat_json
        data = await _chat_json(_split_prompt(cards, idea, genre_txt, k),
                                "你是短剧总编剧。你只做一件事：把一组已经画好的图切成若干集，"
                                "切点必须落在节拍转折上，不按张数平均切。只输出 JSON，不要解释。",
                                model=model, num_ctx=8192, num_predict=1600,
                                recover_hint="上一版不合法。只输出 JSON，episodes 恰好 "
                                             f"{k} 个，images 覆盖 1..{n} 不重不漏。")
        got = _norm_groups(data.get("episodes"), n, k)
        if got:
            return got
        print(f"[#397] 分集结构不合法，退回均分（{n} 图 / {k} 集）", flush=True)
    except Exception as e:
        print(f"[#397] 分集失败，退回均分：{type(e).__name__} {e}", flush=True)
    return [{"images": g, "title": "", "logline": "", "hook": ""}
            for g in _even_groups(n, k)]


# ---------------------------------------------------------------- 视觉取证

def _vision_model() -> str:
    """走 `qc` 角色（必须是 vision 档，8G 卡上只有 2b 级能全上 GPU）。"""
    try:
        from .frame_qc import qc_model
        return qc_model()
    except Exception:
        return "qwen3-vl:2b"


def _img_b64(path: str | Path) -> str:
    p = Path(path)
    try:
        from PIL import Image
        im = Image.open(p).convert("RGB")
        w, h = im.size
        m = max(w, h)
        if m > IMG_MAX_SIDE:
            k = IMG_MAX_SIDE / float(m)
            im = im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return base64.b64encode(p.read_bytes()).decode("ascii")


def _pick_json(txt: str) -> dict | None:
    s = (txt or "").strip()
    if not s:
        return None
    import re
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    try:
        v = json.loads(s)
        return v if isinstance(v, dict) else None
    except Exception:
        m = re.search(r"\{[\s\S]*\}", s)
        if not m:
            return None
        try:
            v = json.loads(m.group(0))
            return v if isinstance(v, dict) else None
        except Exception:
            return None


async def _ask(client: httpx.AsyncClient, model: str, b64: str, question: str) -> dict | None:
    """问一个极短问题，只要一个小 JSON。content 空则回读 thinking 兜底。

    `/no_think` 前缀是 qwen3-vl 唯一真正关掉思考通道的办法（同 frame_qc 的结论）。
    """
    payload = {
        "model": model, "stream": False, "think": False, "format": "json",
        "messages": [{"role": "user", "content": "/no_think " + question, "images": [b64]}],
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": VISION_NUM_PREDICT},
    }
    for _ in range(2):          # 2b 级模型写崩小 JSON 的概率约 20%，重发一次最便宜
        try:
            r = await client.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=payload)
            r.raise_for_status()
            msg = (r.json() or {}).get("message") or {}
            data = _pick_json(msg.get("content") or "") or _pick_json(msg.get("thinking") or "")
            if data:
                return data
        except Exception:
            continue
    return None


Q_SHOT = ('看这张图，只输出 JSON（不要解释）：{"shot_size":"全景或中景或近景或特写",'
          '"subject":"画面主体，中文，20 字内","desc_en":"one English sentence describing this frame, '
          'max 22 words, no names"}')


async def _ask_text(client: httpx.AsyncClient, model: str, b64: str, question: str) -> str:
    """兜底问法：不要 JSON、只要一段话。

    实测 qwen3-vl:2b 偶有整张图两次都写崩 JSON 的情况（`format:"json"` 下思考吃掉预算），
    这时改用纯文本问法基本都能拿到内容；比在库里留一句 "reference frame 3" 有用得多。
    """
    payload = {
        "model": model, "stream": False, "think": False,
        "messages": [{"role": "user", "content": "/no_think " + question, "images": [b64]}],
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 220},
    }
    try:
        r = await client.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=payload)
        r.raise_for_status()
        msg = (r.json() or {}).get("message") or {}
        return ((msg.get("content") or "") or (msg.get("thinking") or "")).strip()
    except Exception:
        return ""


Q_CONTEXT = ('看这张图，只输出 JSON（不要解释）：{"scene":"场景，中文，15 字内",'
             '"props":["画面里能看见的物件，中文，最多 4 个"],'
             '"text":"画面里出现的文字，原样抄，没有就空字符串",'
             '"mood":"光线与情绪，中文，12 字内","motion":"这一帧适合怎么动，中文，如 缓慢推近/静止/横摇"}')


_THINK_RE = re.compile(r"</?think>", re.I)


_META_RE = re.compile(
    r"(用户(现在)?(需要|要|要求)|^首先|^然后|^我(需要|得|们|来)|^让我|这张图(需要|要)|"
    r"不超过\s*22|22\s*words|最多\s*\d+|不要解释|不要复述|另起一行|第二是|"
    # 注意：不要把 `主体=` 当元信息过滤掉——那正是兜底问法里我们要取的那一行。
    r"分析画面|仔细看|输出(两行|格式)|英文句子|描述这个帧|句子，|单词|简洁)")


def _clean_plain(t: str) -> list[str]:
    """纯文本兜底通道的清洗：#397 实测兜底会把"复述任务"当成描述返回。

    两个真实故障（同一个根因：兜底问法没有约束输出形状）：
      ① `desc_en` 被写成字面量 ` thinking`；
      ② 画面是后台截图时，JSON 通道崩了→兜底通道返回**模型的自我规划**
         "用户现在需要完成两个任务：第一是用一句英文描述画面，不超过22词…"，
         这段字垃圾被当作 `image_prompt` 落库，喂给视频模型等于喂了一段元指令。
    处理：去 think 标记；丢弃"复述任务/规划"行（`_META_RE`）；要求每行至少有 2 个汉字
    或 3 个英文单词。清洗后为空 → 调用方回落到 `reference frame N`。
    """
    s = _THINK_RE.sub("", t or "")
    out = []
    for ln in (x.strip() for x in s.replace("\r", "").split("\n")):
        if not ln or not re.search(r"[\u4e00-\u9fff]|[A-Za-z]", ln):
            continue
        if len(re.findall(r"[\u4e00-\u9fff]", ln)) < 2 and \
                len(re.findall(r"[A-Za-z]{2,}", ln)) < 3:
            continue
        if _META_RE.search(ln):
            continue
        out.append(ln)
    return out


async def describe_image(client: httpx.AsyncClient, model: str, path: str, order: int) -> dict:
    """一张图 → 图片卡。两问都失败也不抛：给一张只有文件名的卡，让串联那一步照常跑。"""
    b64 = _img_b64(path)
    a = await _ask(client, model, b64, Q_SHOT) or {}
    b = await _ask(client, model, b64, Q_CONTEXT) or {}
    props = b.get("props") or []
    if not isinstance(props, list):
        props = []
    desc_en = str(a.get("desc_en") or "").strip()
    subject = str(a.get("subject") or "").strip()
    if not desc_en or not subject:
        # JSON 通道崩了就换纯文本通道补一次（`image_prompt` 全靠这两个字段）
        plain = await _ask_text(client, model, b64,
                                "只输出两行，不要解释、不要复述问题、不要分析过程：\n"
                                "DESC: one English sentence describing this frame, max 22 words, no names\n"
                                "主体=画面的中文主体名（4-10 字）")
        if plain:
            lines = _clean_plain(plain)
            desc_line = next((x for x in lines if x.upper().startswith("DESC:")), "")
            if desc_line:
                desc_line = desc_line.split(":", 1)[-1].strip()
            if not desc_en:
                desc_en = (desc_line or (lines[0] if lines else ""))[:220]
            if not subject:
                hit = next((x for x in lines if x.startswith("主体")), "")
                subject = hit.split("=", 1)[-1].strip()[:40] if hit else ""
    # 二次兜底：desc_en 里可能还残留 think 标记或纯符号，落到 image_prompt 前再洗一遍
    desc_en = _THINK_RE.sub("", desc_en).strip(" ,、;；")
    if desc_en and not re.search(r"[\u4e00-\u9fff]|[A-Za-z]{2,}", desc_en):
        desc_en = ""
    return {
        "image": order,
        "path": str(path),
        "name": Path(path).name,
        "shot_size": _norm_size(a.get("shot_size")),
        "subject": subject,
        "desc_en": desc_en,
        "scene": str(b.get("scene") or "").strip(),
        "props": [str(x).strip() for x in props if str(x).strip()][:4],
        "text": str(b.get("text") or "").strip(),
        "mood": str(b.get("mood") or "").strip(),
        "motion": str(b.get("motion") or "").strip(),
    }


async def describe_all(paths: list[str], on_stage=None) -> list[dict]:
    """逐图取证。on_stage(i, n, name) 回调给进度用。"""
    model = _vision_model()
    cards: list[dict] = []
    n = len(paths)
    async with httpx.AsyncClient(timeout=VISION_TIMEOUT) as client:
        for i, p in enumerate(paths, 1):
            if on_stage:
                on_stage(i, n, Path(p).name)
            card = await describe_image(client, model, p, i)
            if not card["desc_en"] and not card["subject"]:
                card["desc_en"] = f"reference frame {i}"
            cards.append(card)
    return cards


# ---------------------------------------------------------------- 串联叙事

def _cards_block(cards: list[dict]) -> str:
    rows = []
    for c in cards:
        bits = [f"图{c['image']}", f"景别={c['shot_size']}"]
        if c["subject"]:
            bits.append(f"主体={c['subject']}")
        if c["scene"]:
            bits.append(f"场景={c['scene']}")
        if c["props"]:
            bits.append("道具=" + "、".join(c["props"]))
        if c["mood"]:
            bits.append(f"光影情绪={c['mood']}")
        if c["motion"]:
            bits.append(f"可拍运动={c['motion']}")
        if c["text"]:
            bits.append(f"画面文字={c['text'][:30]}")
        if c["desc_en"]:
            bits.append(f"en={c['desc_en']}")
        rows.append("｜".join(bits))
    return "\n".join(rows)


def _chain_system() -> str:
    return (
        "你是短剧分镜师。用户给了一组**已经画好的图**，要你判断它们连起来是个什么故事，"
        "并拆成一集竖屏短剧的分镜。硬规则：\n"
        "1) 一张图 = 一个镜头，镜头顺序必须与图号递增一致（图1→图2→…），不得打乱、不得漏图；\n"
        "2) 每镜只做一件事（一镜一事），动作写**画面里正在发生**的，不要写「他想起十年前」这类拍不出来的；\n"
        "3) 镜头之间必须有因果：上一镜的结果是下一镜的原因，禁止每镜各说各的；\n"
        "4) 相邻两镜不许写同一个动作或同一句描述，每镜必须带来一个新信息"
        "（新人/新物件/新位置/新情绪），否则观众会觉得原地踏步；\n"
        "5) 不许新增图里没有的人物与道具，不许给人物编造姓名（写「男人」「女孩」「店主」这种称谓）；\n"
        "6) 结尾要有一个钩子；全片情绪基调由图片本身决定，不要强行煽情。\n"
        '只输出 JSON：{"title":"本集标题(≤12字)","logline":"一句话故事(≤40字)",'
        '"hook":"本集结尾钩子(≤25字)",'
        '"characters":[{"name":"称谓","note":"一句话身份"}],'
        '"shots":[{"image":1,"beat":"hook|establish|pressure|turn|peak|cliffhanger",'
        '"action":"中文动作，≤20字","duration":3,"line":"台词(没有就空字符串)",'
        '"transition":"cut|dissolve|match_cut"}]}'
        "。shots 数组长度必须等于图片数量。"
    )


def _chain_prompt(cards: list[dict], idea: str, genre_txt: str,
                  part: tuple[int, int] | None = None, prev: str = "") -> str:
    head = ""
    if part and part[1] > 1:
        head = (f"【这是第 {part[0]}/{part[1]} 集】本集只覆盖下面 {len(cards)} 张图，"
                "不是全片。"
                + (f"上一集结束在：{prev}。本集开头必须接住这个状态（人物在哪、手里有什么、"
                   "情绪到哪一步），不要重新开场。\n" if prev else "\n"))
    return (
        head +
        f"【图片卡】共 {len(cards)} 张，按用户给的顺序：\n{_cards_block(cards)}\n\n"
        f"【用户的一句话创意】（可为空；不为空时故事走向必须服从它）：{idea or '（无，请按图片自己判断）'}\n"
        f"【题材/风格】：{genre_txt or '不限'}\n"
        f"请按图号顺序把 {len(cards)} 张图串成一集 {DEFAULT_DUR}~6 秒一镜的竖屏短剧，输出 JSON。"
        "shots 必须恰好 {n} 个，image 依次为 1..{n}。".replace("{n}", str(len(cards)))
    )


async def chain_story(cards: list[dict], idea: str, genre_txt: str, on_stage=None,
                      part: tuple[int, int] | None = None, prev: str = "") -> dict:
    from .script_service import _chat_json
    model = ""
    try:
        from .shot_pipeline import shot_model
        model = shot_model()
    except Exception:
        model = ""
    if on_stage:
        on_stage(f"串联 {len(cards)} 张图的叙事（{model or '默认档'}）")
    data = await _chat_json(_chain_prompt(cards, idea, genre_txt, part=part, prev=prev),
                            _chain_system(),
                            model=model, num_ctx=8192, num_predict=6144,
                            recover_hint="上一版输出不合法。请只输出 JSON，shots 恰好 N 条，字段一个都不能少。")
    shots = data.get("shots") or []
    if not isinstance(shots, list) or not shots:
        raise RuntimeError("串联失败：模型没有给出 shots 数组")
    # 图号归一：模型爱乱写 order，这里按出现顺序重排成 1..N，缺的补空壳
    norm = []
    for i, c in enumerate(cards, 1):
        hit = next((s for s in shots if str(s.get("image") or "").strip() in (str(i), f"图{i}")), None)
        if hit is None and i - 1 < len(shots):
            hit = shots[i - 1]
        hit = hit or {}
        norm.append({
            "image": i,
            "beat": str(hit.get("beat") or "").strip(),
            "action": str(hit.get("action") or c.get("subject") or "").strip()[:60],
            "duration": max(4, min(6, int(float(hit.get("duration") or DEFAULT_DUR)))),
            "line": str(hit.get("line") or "").strip()[:80],
            "transition": (str(hit.get("transition") or "cut").strip()
                           if str(hit.get("transition") or "").strip() in
                           ("cut", "dissolve", "match_cut") else "cut"),
        })
    _t = str(data.get("title") or "").strip()[:30]
    if not _t:
        _t = f"图片分镜·第{part[0]}集" if part and part[1] > 1 else "图片分镜"
    return {
        "title": _t,
        "logline": str(data.get("logline") or "").strip()[:120],
        "hook": str(data.get("hook") or "").strip()[:60],
        "characters": data.get("characters") or [],
        "shots": norm,
    }


# ---------------------------------------------------------------- 落库

def _copy_frame(pid: int, idx: int, src: str, aspect: str | None = None,
                fit: str = "auto") -> tuple[Path, dict]:
    """把用户图复制进项目 shots 目录，并**按项目画幅适配**（#397）。

    适配不是为了好看，是为了下游：i2v 按项目画幅出图、EDL 按 540×960 渲，
    首帧比例不对就会变成"人被压扁"或"两侧黑边"，这两样在成片里都是明显瑕疵。
    """
    out_dir = ASSETS_ROOT / str(pid) / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(src).suffix.lower() or ".png"
    dst = out_dir / f"p{pid}_s{idx}_upload_{time.time_ns() // 1000000}{suffix}"
    info = fit_frame(src, dst, aspect=aspect, mode=fit)
    if not Path(dst).is_file():          # fit_frame 任何分支失败都要留一张能用的图
        shutil.copyfile(src, dst)
        info = {"mode": "keep", "src": [0, 0], "dst": [0, 0], "ar_err": 0.0,
                "note": "适配失败原样复制"}
    return dst, info


def _outline_text(plan: dict, cards: list[dict], part: tuple[int, int] | None = None,
                  prev: str = "") -> str:
    lines = [plan["logline"] or plan["title"]]
    if part and part[1] > 1:
        lines.append(f"【第 {part[0]}/{part[1]} 集】本集覆盖图 {cards[0]['image']}–{cards[-1]['image']}"
                     f"（共 {len(cards)} 张，每图一镜）")
        if prev:
            lines.append(f"【前情】{prev}")
    lines.append(f"【来源】用户上传的 {len(cards)} 张图串成一条分镜（每图一镜，图直接作首帧）")
    if plan.get("hook"):
        lines.append(f"【钩子】{plan['hook']}")
    for sh, c in zip(plan["shots"], cards):
        bits = [f"镜{sh['image']}（图{sh['image']}）", c["shot_size"], f"{sh['duration']}s", sh["action"]]
        if c["props"]:
            bits.append("道具:" + "、".join(c["props"]))
        if sh["line"]:
            bits.append(f"台词:{sh['line']}")
        lines.append("｜".join(bits))
    return "\n".join(lines)


def _script_text(plan: dict, cards: list[dict]) -> str:
    """写成分镜脚本（可读），不冒充对话剧本——它本来就是从图反推的镜头表。"""
    out = [f"# {plan['title']}", plan["logline"], ""]
    for sh, c in zip(plan["shots"], cards):
        out.append(f"【镜 {sh['image']}】{c['scene'] or '（场景见图）'} / {c['shot_size']} / "
                   f"{sh['duration']}s / {sh['transition']}")
        out.append(f"  画面：{sh['action']}")
        if c["props"]:
            out.append(f"  道具：{'、'.join(c['props'])}")
        if sh["line"]:
            out.append(f"  台词：{sh['line']}")
        if c["mood"]:
            out.append(f"  光影：{c['mood']}")
        out.append("")
    return "\n".join(out)


async def outline_from_images(db, task, params: dict) -> dict:
    """任务入口：图片 → 分镜（可切多集）。params:

        {project_id, asset_ids[], idea?, genre?, episodes?=0, fit?="auto"}

    `episodes`：0=自动（≤6 张三张一集、≥7 张按每集约 4 图切），N=指定集数。
    `fit`：auto/crop/pad/keep，上传图与项目画幅不一致时怎么适配。

    进度：读图 5%~50%，分集 50%~58%，逐集串联+落库 58%~98%。
    """
    from ..scheduler.queue import update_progress

    pid = int(params.get("project_id") or 0)
    proj = db.get(Project, pid)
    if proj is None:
        raise RuntimeError("项目不存在")
    ids = [int(x) for x in (params.get("asset_ids") or [])][:MAX_IMAGES]
    if not ids:
        raise RuntimeError("没有收到图片：请先上传至少 1 张图")
    rows = {int(r.id): r for r in db.scalars(
        select(AssetImage).where(AssetImage.id.in_(ids),
                                 AssetImage.project_id == pid)).all()}
    paths = [rows[i].file_path for i in ids if i in rows and Path(rows[i].file_path).is_file()]
    if not paths:
        raise RuntimeError("上传的图片文件都不在了，请重新上传")
    idea = str(params.get("idea") or "").strip()
    genre = str(params.get("genre") or "").strip() or (getattr(proj, "genre", "") or "")
    genre_txt = genre
    try:
        from ..style_vocab import GENRE_LABELS
        genre_txt = GENRE_LABELS.get(genre, genre) or genre
    except Exception:
        pass
    # 项目画幅：上传图按这个比例适配（图不对它，下游 i2v/成片就会压扁或出黑边）
    aspect = getattr(proj, "aspect_ratio", "") or "9:16"
    fit_mode = str(params.get("fit") or "auto").strip().lower()
    if fit_mode not in FIT_MODES:
        fit_mode = "auto"
    try:
        want_ep = int(params.get("episodes") or 0)
    except Exception:
        want_ep = 0

    update_progress(db, task, 0.05, f"开始读图（{len(paths)} 张，模型 {_vision_model()}）")

    def _stage(i, n, name):
        update_progress(db, task, 0.05 + 0.45 * ((i - 1) / max(n, 1)), f"读图 {i}/{n}：{name}")

    cards = await describe_all(paths, on_stage=_stage)
    update_progress(db, task, 0.5, f"图片已读成卡片（{len(cards)} 张），开始分集")
    groups = await plan_split(cards, idea, genre_txt, want=want_ep,
                              on_stage=lambda m: update_progress(db, task, 0.52, m))
    k = len(groups)
    update_progress(db, task, 0.58,
                    f"分集完成：{len(cards)} 张图 → {k} 集" +
                    ("（模型给的分组不合法，已均分兜底）" if k > 1 else ""))

    # 只追加不覆盖：idx 从现有最大 + 1 起顺序排
    idx_next = max([int(e.idx or 0) for e in db.scalars(
        select(Episode).where(Episode.project_id == pid)).all()] or [0]) + 1

    eps_out = []
    prev_log = ""
    for gi, g in enumerate(groups, 1):
        g_cards = [cards[i - 1] for i in g["images"]]
        part = (gi, k)
        base_p = 0.58 + 0.38 * ((gi - 1) / max(k, 1))
        update_progress(db, task, base_p,
                        f"第 {gi}/{k} 集：串联 {len(g_cards)} 张图")
        plan = await chain_story(g_cards, idea, genre_txt,
                                 part=part, prev=prev_log if gi > 1 else "",
                                 on_stage=lambda m, _b=base_p: update_progress(
                                     db, task, _b, m))
        title = (plan["title"] or g.get("title") or "").strip() or f"图片分镜·第{gi}集"
        ep = Episode(project_id=pid, idx=idx_next, title=title[:300],
                     outline=_outline_text(plan, g_cards, part=part,
                                           prev=prev_log if gi > 1 else ""),
                     script_text=_script_text(plan, g_cards),
                     status="script")
        db.add(ep)
        db.commit()
        db.refresh(ep)
        idx_next += 1

        made = []
        for local_i, (sh, c) in enumerate(zip(plan["shots"], g_cards), 1):
            dst, finfo = _copy_frame(pid, local_i, c["path"], aspect=aspect, fit=fit_mode)
            row = Shot(project_id=pid, episode_id=ep.id, idx=local_i)
            row.scene_no = str(local_i)
            row.scene_name = c["scene"][:200] or "（图片分镜）"
            row.duration = int(sh["duration"])
            row.shot_size = c["shot_size"] or "中景"
            row.framing_start = row.shot_size
            row.camera_move = ("固定" if not c["motion"] or "静止" in c["motion"] or "固定" in c["motion"]
                               else ("推" if "推" in c["motion"] else
                                     "拉" if "拉" in c["motion"] else
                                     "摇" if "摇" in c["motion"] else "移"))
            row.camera_speed = "slow"
            row.task = "establish" if local_i == 1 else "action"
            row.beat = sh["beat"][:16] if sh["beat"] else ""
            row.transition_in = "" if local_i == 1 else sh["transition"]
            row.subject_action = sh["action"]
            row.composition = ""
            row.light = c["mood"]
            row.characters_json = "[]"      # 图里认不出人名，绝不编造（下游按人名检索资产）
            row.props_json = json.dumps(c["props"], ensure_ascii=False)
            row.dialogue = sh["line"]
            row.image_prompt = c["desc_en"] or c["subject"] or f"reference frame {c['image']}"
            row.key_frame_prompt = row.image_prompt
            # 视频提示词：运动词翻译成英文运镜块；"静止"也要给静态话术，空提示词喂 i2v 会乱动
            row.video_prompt = _video_prompt_for(c["motion"])
            row.needs_end_frame = 0
            row.first_frame_path = str(dst)
            row.status = "first_ready"      # 已经有"首帧"（就是用户那张图）
            row.qc_status = ""              # 没跑质检：这是素材不是产物，不冒充 pass
            row.qc_note = "用户上传图直接作首帧（未跑质检）"
            if finfo.get("mode") != "keep" and finfo.get("note"):
                row.qc_note += f"；画幅已适配：{finfo['note']}"
            elif finfo.get("note"):
                row.qc_note += f"；画幅：{finfo['note']}"
            db.add(row)
            db.commit()
            db.refresh(row)
            made.append({"shot_id": row.id, "idx": row.idx, "image": c["image"],
                         "action": sh["action"], "path": str(dst), "fit": finfo.get("mode")})
        prev_log = plan.get("logline") or plan.get("hook") or prev_log
        eps_out.append({"episode_id": ep.id, "episode_idx": ep.idx, "title": title,
                        "logline": plan["logline"], "hook": plan.get("hook") or "",
                        "images": g["images"], "shots": made,
                        "card_title": g.get("title") or "", "card_hook": g.get("hook") or ""})

    # 集数变了：片尾卡要不要改成「全剧终」得重判（失败不影响主流程）
    try:
        from . import episode_cards
        episode_cards.ensure_project(db, pid, force=False)
    except Exception as e:
        print(f"[#395] 图片分镜后刷新集数卡失败：{type(e).__name__} {e}", flush=True)

    _n_shot = sum(len(e["shots"]) for e in eps_out)
    update_progress(db, task, 1.0,
                    f"图片分镜完成：{k} 集 / {_n_shot} 镜"
                    + ("" if k == 1 else f"（第 {eps_out[0]['episode_idx']}–"
                                         f"{eps_out[-1]['episode_idx']} 集）"))
    first = eps_out[0]
    return {"episodes": eps_out, "episode_count": k,
            # 兼容旧前端/旧调用方：单集时这些字段与 #395 完全一致
            "episode_id": first["episode_id"], "episode_idx": first["episode_idx"],
            "title": first["title"], "logline": first["logline"],
            "shots": first["shots"], "cards": cards,
            "plan": [{"idx": e["episode_idx"], "title": e["title"],
                      "images": e["images"], "shots": len(e["shots"])} for e in eps_out],
            "fit": {"mode": fit_mode, "aspect": aspect}}