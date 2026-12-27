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
② 串联叙事（文本模型，走 `breakdown` 角色 → 目前是 `gemma4:e2b`）：拿到 N 张图片卡 +
   用户的一句话创意，输出 1 集的分镜表：每张图对应 1 个镜头（允许 1 图拆 2 镜），
   镜头之间要有动机（上一镜的结束状态是下一镜的起点），台词/时长/转场一并给出。

【落库口径：图直接当首帧】
分镜不是只写成文字给人看——每镜都建一条 `shots` 记录，`first_frame_path` 指向**用户那张图**
（复制进项目 shots 目录，命名同程序产物 `p{pid}_s{idx}_upload_*.png`），`status=first_ready`。
这样这条线立刻能往下走：出视频（i2v 直接吃这张图）、配音、剪辑、成片，不必先等出图。
副作用要写清：这些镜头的 `qc_status` 是空的（没跑质检），`image_prompt` 是"这张图是什么"
的英文摘要——若用户后来点"重出首帧"，出的是**同题材的新图**，不是这张原图的衍生。

【刻意不做的事】
- 不猜角色姓名：图里认不出人名，`characters_json` 留空，不硬编造（下游按人名检索资产会全错）。
- 不自动改项目风格锁：图可能是外包风格，但整片风格由用户的项目设定说了算。
- 不覆盖已有分集：只追加一集（idx = 现有最大 + 1），重跑就再追加一集，用户自己删。
"""
from __future__ import annotations

import base64
import io
import json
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
                                "用一句英文描述这张画面（不超过 22 词，不写人名），"
                                "然后另起一行写：主体=中文主体叫什么")
        if plain:
            lines = [x.strip() for x in plain.replace("\r", "").split("\n") if x.strip()]
            if not desc_en and lines:
                desc_en = lines[0][:220]
            if not subject:
                hit = next((x for x in lines if x.startswith("主体")), "")
                subject = hit.split("=", 1)[-1].strip()[:40] if hit else ""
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
        '"characters":[{"name":"称谓","note":"一句话身份"}],'
        '"shots":[{"image":1,"beat":"hook|establish|pressure|turn|peak|cliffhanger",'
        '"action":"中文动作，≤20字","duration":3,"line":"台词(没有就空字符串)",'
        '"transition":"cut|dissolve|match_cut"}]}'
        "。shots 数组长度必须等于图片数量。"
    )


def _chain_prompt(cards: list[dict], idea: str, genre_txt: str) -> str:
    return (
        f"【图片卡】共 {len(cards)} 张，按用户给的顺序：\n{_cards_block(cards)}\n\n"
        f"【用户的一句话创意】（可为空；不为空时故事走向必须服从它）：{idea or '（无，请按图片自己判断）'}\n"
        f"【题材/风格】：{genre_txt or '不限'}\n"
        f"请按图号顺序把 {len(cards)} 张图串成一集 {DEFAULT_DUR}~6 秒一镜的竖屏短剧，输出 JSON。"
        "shots 必须恰好 {n} 个，image 依次为 1..{n}。".replace("{n}", str(len(cards)))
    )


async def chain_story(cards: list[dict], idea: str, genre_txt: str, on_stage=None) -> dict:
    from .script_service import _chat_json
    model = ""
    try:
        from .shot_pipeline import shot_model
        model = shot_model()
    except Exception:
        model = ""
    if on_stage:
        on_stage(f"串联 {len(cards)} 张图的叙事（{model or '默认档'}）")
    data = await _chat_json(_chain_prompt(cards, idea, genre_txt), _chain_system(),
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
    return {
        "title": str(data.get("title") or "").strip()[:30] or "图片分镜",
        "logline": str(data.get("logline") or "").strip()[:120],
        "characters": data.get("characters") or [],
        "shots": norm,
    }


# ---------------------------------------------------------------- 落库

def _copy_frame(pid: int, idx: int, src: str) -> Path:
    out_dir = ASSETS_ROOT / str(pid) / "shots"
    out_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(src).suffix.lower() or ".png"
    dst = out_dir / f"p{pid}_s{idx}_upload_{time.time_ns() // 1000000}{suffix}"
    shutil.copyfile(src, dst)
    return dst


def _outline_text(plan: dict, cards: list[dict]) -> str:
    lines = [plan["logline"] or plan["title"],
             f"【来源】用户上传的 {len(cards)} 张图串成一条分镜（每图一镜，图直接作首帧）"]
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
    """任务入口：图片 → 分镜。params: {project_id, asset_ids[], idea?, genre?}

    进度：读图 5%~55%，串联 55%~80%，落库 80%~100%。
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

    update_progress(db, task, 0.05, f"开始读图（{len(paths)} 张，模型 {_vision_model()}）")

    def _stage(i, n, name):
        update_progress(db, task, 0.05 + 0.5 * ((i - 1) / max(n, 1)), f"读图 {i}/{n}：{name}")

    cards = await describe_all(paths, on_stage=_stage)
    update_progress(db, task, 0.55, "图片已读成卡片，开始串联叙事")
    plan = await chain_story(cards, idea, genre_txt,
                            on_stage=lambda m: update_progress(db, task, 0.6, m))
    update_progress(db, task, 0.8, f"分镜已成型（{len(plan['shots'])} 镜），正在落库")

    # 只追加不覆盖：idx = 现有最大 + 1
    idx_next = max([int(e.idx or 0) for e in db.scalars(
        select(Episode).where(Episode.project_id == pid)).all()] or [0]) + 1
    ep = Episode(project_id=pid, idx=idx_next, title=plan["title"][:300],
                 outline=_outline_text(plan, cards), script_text=_script_text(plan, cards),
                 status="script")
    db.add(ep)
    db.commit()
    db.refresh(ep)

    made = []
    for sh, c in zip(plan["shots"], cards):
        dst = _copy_frame(pid, sh["image"], c["path"])
        row = Shot(project_id=pid, episode_id=ep.id, idx=sh["image"])
        row.scene_no = str(sh["image"])
        row.scene_name = c["scene"][:200] or "（图片分镜）"
        row.duration = int(sh["duration"])
        row.shot_size = c["shot_size"] or "中景"
        row.framing_start = row.shot_size
        row.camera_move = ("固定" if not c["motion"] or "静止" in c["motion"] or "固定" in c["motion"]
                           else ("推" if "推" in c["motion"] else
                                 "拉" if "拉" in c["motion"] else
                                 "摇" if "摇" in c["motion"] else "移"))
        row.camera_speed = "slow"
        row.task = "establish" if sh["image"] == 1 else "action"
        row.beat = sh["beat"][:16] if sh["beat"] else ""
        row.transition_in = "" if sh["image"] == 1 else sh["transition"]
        row.subject_action = sh["action"]
        row.composition = ""
        row.light = c["mood"]
        row.characters_json = "[]"          # 图里认不出人名，绝不编造（下游按人名检索资产）
        row.props_json = json.dumps(c["props"], ensure_ascii=False)
        row.dialogue = sh["line"]
        row.image_prompt = c["desc_en"] or c["subject"] or f"reference frame {sh['image']}"
        row.key_frame_prompt = row.image_prompt
        # 视频提示词：运动词翻译成英文运镜块；"静止"也要给静态话术，空提示词喂 i2v 会乱动
        row.video_prompt = _video_prompt_for(c["motion"])
        row.needs_end_frame = 0
        row.first_frame_path = str(dst)
        row.status = "first_ready"          # 已经有"首帧"（就是用户那张图）
        row.qc_status = ""                  # 没跑质检：这是素材不是产物，不冒充 pass
        row.qc_note = "用户上传图直接作首帧（未跑质检）"
        db.add(row)
        db.commit()
        db.refresh(row)
        made.append({"shot_id": row.id, "idx": row.idx, "image": sh["image"],
                     "action": sh["action"], "path": str(dst)})

    # 集数变了：片尾卡要不要改成「全剧终」得重判（失败不影响主流程）
    try:
        from . import episode_cards
        episode_cards.ensure_project(db, pid, force=False)
    except Exception as e:
        print(f"[#395] 图片分镜后刷新集数卡失败：{type(e).__name__} {e}", flush=True)

    update_progress(db, task, 1.0, f"图片分镜完成：第 {ep.idx} 集《{plan['title']}》{len(made)} 镜")
    return {"episode_id": ep.id, "episode_idx": ep.idx, "title": plan["title"],
            "logline": plan["logline"], "shots": made, "cards": cards}