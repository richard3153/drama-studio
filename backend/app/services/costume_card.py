"""B1 服装拆解卡：把"形制"从一句自由文本变成可校验的卡面。

问题现场（P24/P25 实拍）：角色槽位里的 `clothing` 只写"浅灰长衫，深色腰带"，出图时
模型自由发挥——领口从右衽漂到对襟、袖子从宽袖漂到窄袖、鞋子从布履漂到运动鞋。
一句话描述里没有"哪几处不能改"的信息，模型就每镜重新设计一次。

拆解卡要解决的是：**把这一套衣服拆成 11 个必须逐项满足的部件**，让
  · 出图提示词拿到「部件拼接句」而不是一句概述；
  · 负面词拿到这张卡专属的"时代错位清单"（现代拉链/搭扣/印花/运动鞋）；
  · 验收有据可查：镜头的 qc_note 里能写"袖型=窄袖，卡面要求宽袖 → 不符"。

存储不建新表：卡面就落在 `Character.prompt_json["costume_card"]`（同一份槽位 JSON），
老项目没有这张卡时一切照旧（纯增量，不影响既有提示词）。

用法（服务层）：
    from .costume_card import ensure_cards, card_of, clause_of, neg_of
    ensure_cards(db, project_id)        # 逐角色补卡（幂等，已有卡不重跑）
    card = card_of(char)                # dict 或 None
    clause_of(card) / neg_of(card)      # 英文拼接句 / 负面词
"""
from __future__ import annotations

import json
import logging
import re

import httpx
from sqlalchemy.orm import Session

from ..config import OLLAMA_URL
from ..db import Character

logger = logging.getLogger(__name__)

CARD_KEYS = ("形制", "领型", "袖型", "层次", "腰束", "下装", "裙型", "鞋",
             "材质", "主色", "辅色", "纹样", "配饰", "气质", "禁止")

# 每项的验收口径（写进提示词，也写进文档，给人工核对用）
KEY_NOTE = {
    "形制": "整体廓形+朝代/年代制式，如「明代交领右衽长袍，及踝」",
    "领型": "交领右衽 / 立领盘扣 / 圆领 / 翻领 / 无领",
    "袖型": "宽袖(垂手过腕) / 窄袖(贴腕) / 短袖 / 无袖 / 广袖",
    # 【#419】以下三项来自用户给的 9 张古风服饰卡：它们是"同一套衣服漂成另一套"的高发点，
    # 旧卡里没有这三项，于是每次出图都在"外披当内搭/腰封漂成布带/塔裙漂成直筒"上重掷一次。
    "层次": "外罩 / 外披 / 半臂 / 披帛 / 护肩（外穿在什么上面）",
    "腰束": "腰封 / 束腰 / 草绳 / 布带 / 腰链（含挂饰）",
    "下装": "长裤 / 裙 / 袍摆 / 靴裤一体",
    "裙型": "塔形轻纱裙 / 多层大摆 / 直筒（下装为裙时填）",
    "鞋": "布履 / 皂靴 / 皮鞋 / 运动鞋 / 赤足",
    "材质": "棉麻 / 丝绸 / 粗布 / 呢料 / 皮革",
    "主色": "主色一个词，不许写渐变",
    "辅色": "辅色一个词，可空",
    "纹样": "云纹 / 暗纹 / 素面 / 织金团花；最好带上载体（银线绣/金线织/暗纹压）",
    "配饰": "腰带/玉佩/围裙/工牌等，可空",
    "气质": "清冷淡雅 / 温婉坚毅 / 冷艳邪魅 / 英姿飒爽（这套衣服给人的气质）",
    "禁止": "该卡专属的时代错位清单（现代拉链、反光条、运动鞋…）",
}

CARD_PROMPT = """你是影视服装组。为下面这个角色写一张**服装拆解卡**，严格输出 JSON。

角色：{name}
设定：{desc}
题材：{era}
剧情时代基调：{preset}

要求：
1. 只写**这一套**登场服装（不是备选方案），每项一个短语，不许写"或""可能"；
2. 「禁止」要写 3-5 项**与这个时代明显矛盾**的东西（例：古装写"现代拉链、尼龙反光条、
   运动鞋、印花T恤"；现代戏写"古装宽袖、绣花鞋、发冠"）；
3. 形制必须带**朝代/年代**（古装）或**当代品类**（现代戏），例如"明代交领右衽长袍"、
   "当代外卖骑手冲锋衣"；
4. 层次写清"外穿在什么上面"（如"外罩半透明纱衣"），腰束写清"什么束的+挂了什么"，
   下装是裙就填裙型（塔形轻纱裙 / 多层大摆 / 直筒），气质写这套衣服给人的第一印象；
5. 只输出这个 JSON，15 个键一个都不能少：
{{"形制":"","领型":"","袖型":"","层次":"","腰束":"","下装":"","裙型":"","鞋":"",
"材质":"","主色":"","辅色":"","纹样":"","配饰":"","气质":"","禁止":""}}
"""

# 部件 → 英文（写负面词用）。单一口径在 `look_library.OUTFIT_EN`（正句拼装也走它），
# 这里只做别名，避免同一件衣服在两处译成两个词。
from .look_library import OUTFIT_EN as _EN  # noqa: E402
from .look_library import KEY_ALIASES as _KEY_ALIASES  # noqa: E402
from .look_library import en_of as _look_en_of  # noqa: E402


def _en(v: str) -> str:
    """中文部件值 → 英文短语（负面词用）。

    走 `look_library.en_of`：整值命中直接英文，命中关键词则"英文锚点 + 中文原句"。
    负面词里中文原句照样起作用（Qwen 认中文），但英文锚点让它不跑偏。
    """
    return _look_en_of(v or "")


def _norm_card(raw: dict) -> dict:
    """把模型输出收敛成 15 键字符串卡面。缺键补空，超长截断，别名键归一到标准键。"""
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for k in CARD_KEYS:
        v = raw.get(k)
        if v in (None, "") or (isinstance(v, str) and not v.strip()):
            # 【#419】别名回退：图的标题写"腰封/外罩/裙摆型"，模型也常自造同义键，
            # 首轮验证里 `腰封` 整条丢失 → 卡面缺"腰束"。先按别名补齐。
            for a in _KEY_ALIASES.get(k, ()):
                if raw.get(a) not in (None, ""):
                    v = raw.get(a)
                    break
        if isinstance(v, (list, tuple)):
            v = "、".join(str(x) for x in v if str(x).strip())
        v = re.sub(r"\s+", " ", str(v or "")).strip(" ，,、;；")
        out[k] = v[:80]
    return out


def card_ok(card: dict) -> bool:
    """一张卡是否可用：至少形制/领型/袖型/鞋 四项有值。"""
    return bool(card) and all(str(card.get(k, "")).strip() for k in ("形制", "领型", "袖型", "鞋"))


def card_missing(card: dict) -> list[str]:
    return [k for k in CARD_KEYS if not str((card or {}).get(k, "")).strip()]


def clause_of(card: dict) -> str:
    """卡面 → 出图用的部件拼接句（英文，逗号分隔）。空卡返回空串（调用方保持旧行为）。

    【#419】改走 `look_library.outfit_clause`：顺序按用户给的服饰卡（领→袖→**层次→腰束**
    →下装→**裙型**→鞋→材质→色→纹样→配饰→**气质**）。老卡这四项为空时输出与旧版等价，
    新卡才会多出"外罩/腰束/裙型/气质"四段——纯增量，不翻新既有项目的成片。
    """
    if not card_ok(card):
        return ""
    from . import look_library as _look
    return _look.outfit_clause(card)


def neg_of(card: dict) -> str:
    """卡面「禁止」→ 负面词。中英都给：正向提示词是英文，负面词混写模型也认。"""
    ban = (card or {}).get("禁止", "").strip()
    if not ban:
        return ""
    items = [x.strip() for x in re.split(r"[、,;；]", ban) if x.strip()]
    en = [_en(x) for x in items]
    return ", ".join(dict.fromkeys([*items, *en]))


# 只问"看到的"，不许它推测朝代——朝代/制式由文本卡负责
LOOK_PROMPT = """看这张角色全身照，只描述**你看到的这套衣服**，输出 JSON：
{"形制":"","主色":"","辅色":"","鞋":"","材质":"","袖型":"","层次":"","腰束":"","裙型":"","配饰":""}
每项一个短语（≤8 字），看不见的留空字符串。不要推测朝代、不要写"可能"。
「层次」写外穿在什么上面（外罩/外披/半臂/披帛），「腰束」写用什么束的+挂了什么，
「裙型」写下装是裙时的形状（塔形/多层大摆/直筒），看不见就不写。"""

# 这几项以「照片里看到的」为准：它们是像素事实，文本设定容易与已出的图脱节
# 【#419】补 层次/腰束/裙型：这三项是"同一套衣服漂成另一套"的高发点，而照片是唯一读数
LOOK_WINS = ("主色", "辅色", "鞋", "材质", "配饰", "袖型", "层次", "腰束", "裙型")


async def read_look(path: str, model: str = "", timeout: float = 180.0) -> dict:
    """读定妆照里的实际着装（视觉模型）。

    为什么必须做这一步：文本卡是按"设定"写的，出的图却可能早就不一样了。P29 真跑
    就撞上：沈拾画的是蓝灰立领短衫 + 麻编凉鞋，文本卡写的是"深黑主色、布鞋"——卡面
    与画面矛盾，再拿这张卡去约束出图，只会把画面往设定拽，等于自己制造漂移。
    所以主色/辅色/鞋/材质/配饰/袖型以图片读数为准，文本值留档在 `_text` 里备查。
    """
    from pathlib import Path
    try:
        from .image_story import _ask, _img_b64, _vision_model
    except Exception as e:      # 视觉通道不可用不该阻断建卡
        logger.info("[B1] 视觉通道不可用，跳过读图：%s", e)
        return {}
    if not path or not Path(path).exists():
        return {}
    mdl = model or _vision_model()
    b64 = _img_b64(path)
    if not b64:
        return {}
    async with httpx.AsyncClient(timeout=timeout) as client:
        got = await _ask(client, mdl, b64, LOOK_PROMPT)
    return {k: str(v or "").strip()[:40] for k, v in (got or {}).items() if str(v or "").strip()}


def merge_look(card: dict, look: dict) -> dict:
    """把"看到的"并进卡面：可见项以图为凖，冲突记进 `_conflict`。"""
    if not look:
        return card
    card = dict(card)
    text = {k: card.get(k, "") for k in LOOK_WINS}
    conflict = []
    for k in LOOK_WINS:
        v = (look.get(k) or "").strip()
        if not v:
            continue
        old = (card.get(k) or "").strip()
        if old and old != v and v not in old and old not in v:
            conflict.append(f"{k}: 设定「{old}」→ 图中「{v}」")
        card[k] = v
    card["_look"] = {k: look[k] for k in LOOK_WINS if look.get(k)}
    card["_text"] = {k: v for k, v in text.items() if v}
    # 【#423 实测】视觉模型会把「鞋」原样写进「配饰」（禾禾卡面出过 配饰=麻绳鞋、
    # 鞋=草编凉鞋，等于给提示词塞了一件不存在的配饰，还会被 clause_of 拼进正句）。
    # 重复项一律丢弃，回落到文本设定；没有再留空。
    acc = (card.get("配饰") or "").strip()
    if acc:
        _dup = False
        for other in ("鞋", "下装", "形制"):
            ov = (card.get(other) or "").strip()
            if ov and (acc == ov or acc in ov or ov in acc):
                _dup = True
                break
        # 同义重复也要拦：读数把鞋写进配饰时用词不一定一样（禾禾 = 配饰「麻绳鞋」/ 鞋「草编凉鞋」），
        # 只要配饰以 鞋/靴/履/屐 结尾且「鞋」这一项非空，就按重复处理。
        if not _dup and (card.get("鞋") or "").strip() and re.search(r"(鞋|靴|履|屐)$", acc):
            _dup = True
        if _dup:
            card["配饰"] = (text.get("配饰") or "").strip()
            conflict.append(f"配饰: 读数「{acc}」与鞋/下装重复，已丢弃")
    if conflict:
        card["_conflict"] = conflict
    return card


async def build_card(name: str, desc: str, era: str, preset: str,
                     model: str, timeout: float = 300.0) -> dict | None:
    """问一次模型拿卡面。JSON 坏掉重试一次，仍坏就返回 None（不写空卡）。"""
    payload = {
        "model": model, "stream": False, "think": False, "format": "json",
        "messages": [{"role": "user", "content": CARD_PROMPT.format(
            name=name, desc=(desc or "")[:400], era=era or "未指定",
            preset=preset or "未指定")}],
        "options": {"temperature": 0.2, "num_ctx": 4096, "num_predict": 700},
    }
    async with httpx.AsyncClient(timeout=timeout) as client:
        for attempt in range(2):
            try:
                r = await client.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=payload)
                r.raise_for_status()
                msg = (r.json() or {}).get("message") or {}
                txt = (msg.get("content") or "") or (msg.get("thinking") or "")
                s = re.sub(r"^```(?:json)?|```$", "", (txt or "").strip(), flags=re.M).strip()
                try:
                    raw = json.loads(s)
                except Exception:
                    m = re.search(r"\{[\s\S]*\}", s)
                    raw = json.loads(m.group(0)) if m else None
                card = _norm_card(raw or {})
                if card_ok(card):
                    return card
                logger.info("[B1] 卡面不完整（缺 %s），第 %d 次重试",
                            ",".join(card_missing(card)), attempt + 1)
            except Exception as e:
                logger.warning("[B1] 卡面生成失败：%s", e)
    return None


def _load_slots(c: Character) -> dict:
    try:
        d = json.loads(c.prompt_json or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_slots(c: Character, d: dict) -> None:
    c.prompt_json = json.dumps(d, ensure_ascii=False)


def card_of(c: Character) -> dict | None:
    card = _load_slots(c).get("costume_card")
    return card if isinstance(card, dict) and card_ok(card) else None


def _era_of(db: Session, project_id: int, c: Character) -> tuple[str, str]:
    """取 (era, preset)：先看项目设定，再看槽位，最后空。"""
    era = preset = ""
    try:
        from ..db import Project
        p = db.get(Project, project_id)
        if p is not None:
            preset = getattr(p, "style_preset", "") or ""
            era = getattr(p, "era", "") or ""
    except Exception:
        pass
    slots = _load_slots(c)
    era = era or str(slots.get("era") or "")
    return era, preset


def ensure_cards(db: Session, project_id: int, *, force: bool = False,
                 model: str | None = None) -> dict:
    """逐角色补卡（幂等）。返回 {已建, 跳过, 失败, 明细[]}。"""
    from . import shot_pipeline
    mdl = model or shot_pipeline.shot_model()
    chars = db.query(Character).filter(Character.project_id == project_id).all()
    created, skipped, failed = 0, 0, 0
    detail = []
    for c in chars:
        slots = _load_slots(c)
        if not force and card_ok(slots.get("costume_card") or {}):
            skipped += 1
            continue
        era, preset = _era_of(db, project_id, c)
        desc = c.description or slots.get("appearance") or ""
        card = _run_sync(build_card(c.name, desc, era, preset, mdl))
        if not card:
            failed += 1
            detail.append({"id": c.id, "name": c.name, "ok": False})
            continue
        # 有定妆照就先读图：可见项以画面为准（见 read_look 的注释）
        front = ""
        try:
            from .orbit_check import front_view_of
            front = front_view_of(db, c) or ""
        except Exception as e:
            logger.info("[B1] 取正面立绘失败：%s", e)
        look = _run_sync(read_look(front)) if front else {}
        card = merge_look(card, look)
        # 形制漂移高发项：记录是"谁按卡生成"，也记模型名，便于回溯
        card["_model"] = mdl
        if look:
            card["_from_image"] = front
        slots["costume_card"] = card
        _save_slots(c, slots)
        created += 1
        detail.append({"id": c.id, "name": c.name, "ok": True,
                       "from_image": bool(look),
                       "conflict": card.get("_conflict") or []})
    db.commit()
    return {"created": created, "skipped": skipped, "failed": failed, "detail": detail}


def _run_sync(coro):
    """同步上下文里跑一次协程（API 的同步端点会用到）。"""
    import asyncio
    try:
        loop = asyncio.get_event_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
    if loop.is_running():          # 已在事件循环里（async 端点）：新建线程跑
        import concurrent.futures
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
            return ex.submit(asyncio.run, coro).result()
    return loop.run_until_complete(coro)


def cards_summary(db: Session, project_id: int) -> list[dict]:
    """给前端/文档看的卡面清单。"""
    out = []
    for c in db.query(Character).filter(Character.project_id == project_id).all():
        card = card_of(c)
        out.append({"id": c.id, "name": c.name,
                    "has_card": bool(card),
                    "card": card or {},
                    "missing": card_missing(card or {}) if card else list(CARD_KEYS)})
    return out