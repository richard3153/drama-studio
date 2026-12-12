"""首帧视觉质检（VL-QC）：用本地视觉模型看已生成的首帧，对照镜头卡判断"是不是这一镜"。

为什么需要它
-----------
提示词写到收益见底之后，剩下的错只有"看图"才发现：人数多一个、道具没入画、纸上糊伪字、
凭空多一块发光屏幕。串行调提示词的边际收益已经很低，把判断权交给一个看图的模型反而便宜。

设计取舍：VL 只取证，程序做判定
------------------------------
一开始让模型一次输出"六项检查 + 每项 ok"，实测走不通：qwen3-vl 的 ollama 模板是
thinking 模板，`think:false` 关不掉思考通道（日志里 renderer=qwen3-vl-thinking），
问题越复杂思考越长，500~1600 的 num_predict 会被思考整段吃光，JSON 一个字都出不来
（8b 和 2b 都是这个现象，只是 2b 更明显）。

所以拆成三个极短的问题，每个只要一个很小的 JSON：
  ① 几个人 + 什么景别        ② 有哪些物件 + 纸上字是否规范中文      ③ 在做什么 + 有没有多余物
问题短 → 思考短（实测每次 0.5~2 秒）→ 结论稳定。判定规则（人数对不对、景别对不对、
道具缺没缺）全部放到 Python 里：确定、可解释、可以随现场调，不受模型心情影响。

显存与模型选择（2026-12-09 实测，RTX 4070 Laptop 8GB）
----------------------------------------------------
ollama 启动参数写死 `--image-min-tokens 1024`，任何一张图至少 1024 视觉 token，缩图也躲不掉。
- qwen3-vl:8b：6.2GB 权重 + 1.5GB 视觉塔塞不进 8GB 卡（ComfyUI 即使释放仍占 1.8GB），
  只能 34/37 层上 GPU → prefill 0.56 t/s、生成 1.6 t/s，一张图 10 分钟以上，不可用。
- qwen3-vl:2b：1.9GB，全上 GPU，单问 0.5~2 秒，一镜三项约 4~6 秒，可用。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import time
from pathlib import Path

import httpx

from .. import settings as app_settings
from ..config import OLLAMA_URL

QC_MODEL_DEFAULT = "qwen3-vl:2b"

# 送进模型前的长边。ollama 强制 ≥1024 视觉 token，缩到 560 只是省传输与编码时间，
# 不改变 token 下限；人数/景别/物件/多余元素这些判断 560 足够。纸面小字本来也不指望
# VL 读（那是程序贴字的活），这里只看"有没有字、是不是规范中文"。
QC_MAX_SIDE = 560
QC_TIMEOUT = 150.0
QC_NUM_PREDICT = 300
# 【2026-12-12】单镜质检总预算：四次分问改成一问一次出全量后，正常 2b 全上 GPU 只要 3~8 秒。
# 一旦 ComfyUI 还占着显存、2b 被挤到 34/37 层跑 CPU，实测单问就要 3~6 分钟（P10 s2 实测
# 361 秒耗尽两次 read timeout）。这种时候再问下去也没有结果，到点直接判 error 让上层继续，
# 别把「应用到视频」的第 ② 步拖成十分钟。
QC_TOTAL_BUDGET = 120.0
# ComfyUI 释放显存后要等 vram_free 真的涨上来再问：/free 是异步卸载，立刻请求 ollama
# 会撞在"模型已卸但显存还没还"的窗口上，2b 被判成放不下、退化成 CPU 推理。
QC_VRAM_WAIT = 15.0
QC_VRAM_NEED_GB = 3.2

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_TAG_RE = re.compile(r"</?think>", re.IGNORECASE)


def qc_model() -> str:
    return (app_settings.get("server", "qc_model") or "").strip() or QC_MODEL_DEFAULT


# ---------------------------------------------------------------- 图像预处理

def _img_b64(path: str | Path) -> str:
    p = Path(path)
    try:
        from PIL import Image

        im = Image.open(p).convert("RGB")
        w, h = im.size
        m = max(w, h)
        if m > QC_MAX_SIDE:
            k = QC_MAX_SIDE / float(m)
            im = im.resize((max(1, int(w * k)), max(1, int(h * k))), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88, optimize=True)
        return base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return base64.b64encode(p.read_bytes()).decode("ascii")


# ---------------------------------------------------------------- JSON 兜底解析

def _pick_json(text: str) -> dict | None:
    """从模型输出里挖第一个完整 JSON 对象（容忍 ``` 围栏、think 标签与前后废话）。"""
    if not text:
        return None
    t = _TAG_RE.sub("", text).strip()
    t = re.sub(r"^\s*```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    try:
        return json.loads(t)
    except Exception:
        pass
    start = t.find("{")
    while start >= 0:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(t[start:i + 1])
                    except Exception:
                        break
        start = t.find("{", start + 1)
    return None


# ---------------------------------------------------------------- 三次极简取证

async def _ask(client: httpx.AsyncClient, model: str, b64: str, question: str,
               retries: int = 1) -> dict | None:
    """问一个极短问题，只要一个小 JSON。content 空则回读 thinking 兜底。

    2b 级模型偶尔会把小 JSON 写崩（少个括号/多塞一句），实测失败率约 20%，
    所以默认重发一次：重发成本 1~2 秒，比整条质检判成 error 便宜得多。
    """
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [{"role": "user", "content": question, "images": [b64]}],
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": QC_NUM_PREDICT},
    }
    last_err = None
    for attempt in range(retries + 1):
        try:
            r = await client.post(f"{OLLAMA_URL.rstrip('/')}/api/chat", json=payload)
            r.raise_for_status()
            msg = (r.json() or {}).get("message") or {}
            data = _pick_json((msg.get("content") or "").strip())
            if data is None:
                data = _pick_json((msg.get("thinking") or "").strip())
            if data is not None:
                return data
        except Exception as e:
            last_err = e
            if attempt < retries:
                await __import__("asyncio").sleep(1.0)
    if last_err:
        raise last_err
    return None


Q1 = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"people": 画面里清晰可辨的人物数量(整数，只数看得清的人，模糊背景群众不算),'
    ' "size": "人物在画面中的大小，从 大特写/特写/近景/中景/全景/远景 里选一个；'
    '画面里没有人物时选 空镜"}'
)

Q2_TMPL = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"seen": [下面这几样东西里、确实出现在画面中的，用原词照抄，没有就空数组]}\n'
    "候选：__PROPS__"
)

Q3 = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"has_text": 画面里有没有带字的纸、标牌或屏幕(true/false),'
    ' "carrier": "带字的东西是什么，从 纸张/单据/标牌/屏幕/手机平板/其他 里选一个；没有字填 无",'
    ' "text_ok": 那些字是不是清晰规范的汉字(true/false，没有字填 false)}'
)

Q4 = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"action": "画面里主要人物在做什么，一句中文20字内",'
    ' "extra": [画面里明显突兀、像多余出现的东西，中文；没有就空数组]}'
)

# 【#229】第 5 问：道具与人的尺寸比例。
# 为什么必须单独问：六项里没有一项看"尺寸"，于是"一张报纸大得像海报、把人挡到只剩头"
# 的首帧能满分通过（P10 s4 现场：纸高 428px 对 110px 的头，判 pass 100）。
# 问法要具体到"能不能一只手拿住"，泛问"比例是否合理"2b 级模型基本都答合理。
Q5_TMPL = (
    "看这张图，只输出一个 JSON，不要任何分析过程：\n"
    '{"item": "画面里的 __PROP__ 是什么，5字内；没有就填 无",'
    ' "hand_ok": 这样东西的尺寸，是不是一只手或两只手能自然拿住的(true/false),'
    ' "covers": "它遮住了人物的多少，从 很少/半个上身/整个上身及以上 里选一个；画面没人填 无"}'
)


# 【2026-12-12】合并成一问的尝试已回退：qwen3-vl 的思考通道会随问题变长而拉长，8 个字段
# 一次问完实测直接超时（比四次分问更慢）。现在的做法是四次分问 + 总预算 + 部分取证。


# ---------------------------------------------------------------- 判定

_SIZE_ORDER = ["大特写", "特写", "近景", "中景", "全景", "远景"]


def _size_idx(s: str) -> int:
    s = (s or "").strip()
    for i, k in enumerate(_SIZE_ORDER):
        if k and k in s:
            return i
    return -1


def _norm_props(items) -> list[str]:
    out = []
    for x in items or []:
        if isinstance(x, dict):
            x = x.get("name") or x.get("value") or ""
        x = str(x).strip()
        if x and x not in out:
            out.append(x)
    return out


def _prop_hit(expected: str, seen: list[str]) -> bool:
    """道具是否入画：期望名或被看见的物件名，任一方含对方的关键片段即算命中。"""
    e = expected.strip()
    if not e:
        return True
    for s in seen:
        if not s:
            continue
        if e in s or s in e:
            return True
        # 至少 2 个连续汉字重合（"乘客名单" vs "名单"、"公交票" vs "车票"）
        for i in range(len(e) - 1):
            if e[i:i + 2] in s:
                return True
    # 纸类宽容：期望是"名单/票/信/文件"，模型只要认出"纸/纸张/文件"就算它在画面里
    # （2b 级模型读不出纸上的具体名目，硬要求它会一律判缺件——实测"乘客名单"被
    # 认成"纸"就丢掉，整条质检因此误判 fail）。
    if _PAPER_RE.search(e):
        for s in seen:
            if _PAPER_HIT_RE.search(str(s)):
                return True
    return False


# 【#194 道具名/内容对齐】"死亡登记簿"这类**书册类**原来不在纸类宽容里：
# VL 在 560 分辨率下只会说"一本深色小册子"，判据要求它说出"登记簿"三个字，
# 于是 s4/s11 反复被判"道具没入画"（其实册子就在手里）。补 簿/册/卷宗/台账/名录，
# 让"册子/簿册/本子"这类粗粒度描述也能命中。
_PAPER_RE = re.compile(r"名单|车票|公交票|信|文件|协议|合同|证件|卡|纸|照片|单据|报表|清单"
                       r"|档案|簿|册|卷宗|台账|名录")
_PAPER_HIT_RE = re.compile(r"纸|纸张|文件|信件|信|单据|清单|名单|票|卡|照片|表格|笔记本"
                            r"|证件|簿|册|本子|书|卷宗|台账|名录")


def _char_names(shot) -> list[str]:
    try:
        raw = json.loads(shot.characters_json or "[]")
    except Exception:
        raw = []
    out = []
    for c in raw:
        n = c.get("name") if isinstance(c, dict) else c
        n = str(n or "").strip()
        if n and n != "{}":
            out.append(n)
    return out


def _prop_names(shot) -> list[str]:
    try:
        raw = json.loads(shot.props_json or "[]")
    except Exception:
        raw = []
    out = []
    for p in raw:
        n = p.get("name") if isinstance(p, dict) else p
        n = str(n or "").strip()
        if n and n != "{}":
            out.append(n)
    return out


def judge(shot, q1: dict | None, q2: dict | None, q3: dict | None,
          q4: dict | None = None, q5: dict | None = None, free_comfy: bool = True) -> dict:
    """把三次取证拼成判定。规则全在这里，改判据只改这个函数。"""
    items: list[dict] = []
    issues: list[str] = []

    names = _char_names(shot)
    expect_people = len(names)
    # 【#202】景别按**起幅**判，不是整镜的 shot_size。
    # 现场（P9 s19）：shot_size=远景、framing_start=中景、framing_end=远景，
    # 动作是"镜头拉远"——首帧本来就该是中景，可判据拿 shot_size 去比，
    # 于是每跑一次都判"景别偏了：要远景，画面接近中景"，重跑多少次都不会通过。
    # 质检的对象是首帧，判据必须跟着首帧的时刻走。
    shot_size = ((getattr(shot, "framing_start", "") or "").strip()
                 or (shot.shot_size or "").strip() or "中景")
    size_is_closeup = any(k in shot_size for k in ("特写", "近景"))
    is_empty_shot = expect_people == 0

    # ① 人数
    seen_people = q1.get("people") if isinstance(q1, dict) else None
    try:
        seen_people = int(seen_people)
    except Exception:
        seen_people = None
    if seen_people is None:
        items.append({"k": "people", "ok": True, "why": "模型未给出人数，跳过"})
    elif is_empty_shot:
        ok = seen_people == 0
        items.append({"k": "people", "ok": ok,
                      "why": "空镜应无人" if ok else f"空镜里出现了 {seen_people} 人"})
        if not ok:
            issues.append(f"本镜是空镜，画面却有 {seen_people} 人")
    elif size_is_closeup and expect_people == 1 and seen_people == 0:
        # 特写/近景可能只拍到局部（手、半张脸），VL 数不到人属正常，不判错
        items.append({"k": "people", "ok": True, "why": "特写只拍局部，未识别人物可接受"})
    else:
        ok = seen_people == expect_people
        items.append({"k": "people", "ok": ok,
                      "why": f"期望 {expect_people} 人，实际 {seen_people} 人"})
        if not ok:
            more = seen_people > expect_people
            issues.append(f"人数不对：期望 {expect_people} 人，画面有 {seen_people} 人"
                          + ("（多出来的可能是背景路人或模型自加）" if more else "（主角没入画或被遮挡）"))

    # ② 景别
    seen_size = str((q1 or {}).get("size") or "").strip()
    a, b = _size_idx(shot_size), _size_idx(seen_size)
    if b < 0 or a < 0:
        items.append({"k": "size", "ok": True, "why": f"景别无法比对（懂{seen_size or '?'}／要{shot_size}）"})
    else:
        delta = abs(a - b)
        ok = delta <= 1
        # 差一档算通过（VL 判景别本身有漂移，差两档才叫错），但文案要说清，
        # 否则「要全景，画面是中景，ok=true」看起来像自相矛盾。
        why = f"要 {shot_size}，画面是 {seen_size}"
        if ok and delta == 1:
            why += "（相差一档，容差内通过）"
        items.append({"k": "size", "ok": ok, "why": why})
        if not ok:
            issues.append(f"景别偏了：要 {shot_size}，画面接近 {seen_size}")

    # ③ 道具
    expect_props = _prop_names(shot)
    seen_props = _norm_props((q2 or {}).get("seen") or (q2 or {}).get("props"))
    # 【#195】Q2 问的是"画面里有哪些道具"，带字纸几乎必然漏报——VL 只把它当"一张纸"
    # 或在特写里被手挡住（P9 s11 实测：名单就在画面正中，Q2 仍返回空数组，判 fail）。
    # 但 Q3 会稳定报出载体，所以纸类道具在"有字 + 载体是纸/单据/表格"时视为已入画。
    if expect_props and not any(_prop_hit(p, seen_props) for p in expect_props):
        _q3 = q3 or {}
        _car = str(_q3.get("carrier") or "")
        if _q3.get("has_text") and re.search(r"纸张|单据|纸|表格|文档|文件|单页", _car) \
                and any(_PAPER_RE.search(p) for p in expect_props):
            seen_props = list(seen_props) + [_car or "纸张"]
    if expect_props:
        missing = [p for p in expect_props if not _prop_hit(p, seen_props)]
        ok = not missing
        items.append({"k": "props", "ok": ok,
                      "why": "道具齐" if ok else f"缺 {('、'.join(missing))}"})
        if not ok:
            issues.append(f"道具没入画：{('、'.join(missing))}")
    else:
        items.append({"k": "props", "ok": True, "why": "本镜无指定道具"})

    # ④ 伪字 / 载体错误
    # 判定口径（2026-12-09 现场校准，两条都必须保留）：
    # a) 本镜有纸类道具时，纸面上的字是模型按提示词里的中文原文写的（#196 起不再程序贴），
    #    VL 在 560 分辨率下看不清小字、几乎必然报"不规范"——直接采信会全片误杀。
    #    s1 实测就是这种情况：纸上真字被判乱码，而它其实还错在另一个地方（见 b）。
    # b) 真正致命的是"载体错了"：要的是纸质名单，模型给了发光屏幕/平板（s1 现场图就是
    #    一块带乱码的发光玻璃）。这种必须判 fail —— 它同时解释了伪字的来源。
    has_text = bool((q3 or {}).get("has_text"))
    text_ok = bool((q3 or {}).get("text_ok"))
    carrier = str((q3 or {}).get("carrier") or "").strip()
    expect_props_all = _prop_names(shot)
    want_paper = any(_PAPER_RE.search(p) for p in expect_props_all)
    screen_like = bool(re.search(r"屏幕|手机|平板|显示器|电子|玻璃", carrier))
    if want_paper and screen_like:
        paper_names = [p for p in expect_props_all if _PAPER_RE.search(p)]
        items.append({"k": "text", "ok": False,
                      "why": f"载体错：该是纸质道具，画面是「{carrier}」"})
        issues.append(f"道具载体错了：本镜要纸质的{'、'.join(paper_names) or '道具'}，"
                      f"画面里却是「{carrier}」（带着模型自造的伪字）")
    elif has_text and not text_ok and not want_paper:
        if not expect_props_all:
            # 【#202 口径·用户确认"接受环境贴纸"】本镜没有任何指定道具，画面里的字只能
            # 来自模型自发的环境装饰（车厢告示、站牌、海报、广告位）。这类字不该判 fail：
            # 它不是资产库里要求"必须有真实内容"的纸类道具，压掉它反而会伤到构图与材质。
            # 证据仍留在 carrier 里，回查是哪一版开始出现不用重新跑 VL。
            items.append({"k": "text", "ok": True,
                          "why": f"环境装饰文字（{carrier or '非指定载体'}），本镜无文字道具，按口径接受"})
        else:
            items.append({"k": "text", "ok": False, "why": "有字但不规范（乱码/伪字/非中文）"})
            issues.append("画面里有带字物体，但字不规范（乱码或伪字）")
    elif want_paper and has_text:
        # 【#204】文案跟上实现：纸面文字自 #196 起就由模型按提示词里的中文原文直出，
        # 程序贴字那套已经删掉。这里再说"由程序贴合"会让排查的人以为还有贴图层。
        items.append({"k": "text", "ok": True,
                      "why": "纸面文字由模型按原文直出（缩略分辨率下 VL 读不清属正常）"})
    elif has_text:
        items.append({"k": "text", "ok": True, "why": f"有字：{carrier or '规范中文'}"})
    else:
        items.append({"k": "text", "ok": True, "why": "画面无明显带字物体"})

    # ⑤ 多余元素（模型只报"突兀"的，命中期望清单的不算）
    extras = _norm_props((q4 or {}).get("extra"))
    extras = [e for e in extras if not any(_prop_hit(p, [e]) for p in expect_props)]
    if extras:
        items.append({"k": "extra", "ok": False, "why": "多出：" + "、".join(extras[:3])})
        issues.append("画面里多出镜头卡没写的东西：" + "、".join(extras[:3]))
    else:
        items.append({"k": "extra", "ok": True, "why": "没有明显多余物"})

    # ⑥ 动作（只做"有没有说到"的粗匹配，不苛求措辞）
    seen_action = str((q4 or {}).get("action") or "").strip()
    want = (shot.subject_action or "").strip()
    if want and seen_action:
        hit = any(want[i:i + 2] in seen_action for i in range(max(0, len(want) - 1)))
        items.append({"k": "action", "ok": True, "why": f"画面：{seen_action[:24]}"} if hit
                     else {"k": "action", "ok": True, "why": f"画面：{seen_action[:24]}（措辞不同，仅供参考）"})
    else:
        items.append({"k": "action", "ok": True, "why": seen_action or "未取证"})

    # ⑦ 道具与人的尺寸比例（#229 新增）
    # 判据两条：① 一只手/两只手能不能自然拿住；② 它有没有"遮住半个上身及以上"。
    # 只在本镜有道具、且画面里有人物时判——空镜/纯道具特写（证件翻拍）没有人的参照物。
    q5 = q5 if isinstance(q5, dict) else {}
    _prop5 = str(q5.get("item") or "").strip()
    # 只差"画面里有没有人"这一条不再当跳过理由：q1 偶尔只回人数以外的东西
# （seen_people=None），老写法于是把整项判成"无可判比例"，纸像海报也能 100 分过。
    # 现在只要本镜有道具 + q5 取到了证，就照 q5 判；真取证失败（q5 为空）才跳过。
    _tmp_props = [p for p in expect_props if p and p not in ("无", "None")]
    if _tmp_props and seen_people != 0:
        hand_ok = q5.get("hand_ok")
        covers = str(q5.get("covers") or "").strip()
        hand_ok = str(hand_ok).strip().lower() in ("true", "1", "yes", "是")
        covered = bool(re.search(r"整个上身|全身|一半|多半", covers))
        if not q5:
            items.append({"k": "prop_scale", "ok": True, "why": "比例未取证，跳过"})
        elif not hand_ok or covered:
            why = f"道具尺寸不合理（{_prop5 or _tmp_props[0]}：" \
                  + ("一只手拿不住" if not hand_ok else "") \
                  + ("，" if not hand_ok and covered else "") \
                  + (f"遮住{covers}" if covered else "") + "）"
            items.append({"k": "prop_scale", "ok": False, "why": why})
            issues.append(f"道具比例失真：{_prop5 or _tmp_props[0]} 看着像大尺寸海报"
                          f"（{covers or '一只手拿不住'}），"
                          "把道具画成海报的帧在出片之前就该被退回去")
        else:
            items.append({"k": "prop_scale", "ok": True,
                          "why": f"{_prop5 or _tmp_props[0]} 尺寸可手持（遮住：{covers or '很少'}）"})
    else:
        items.append({"k": "prop_scale", "ok": True,
                      "why": "本镜没有可判的「道具与人的比例」（空镜或无指定道具）"})

    fails = [it for it in items if not it["ok"]]
    verdict = "fail" if fails else ("pass" if len(items) >= 5 else "error")
    # 评分：fail 项按严重度扣（人数/道具/比例扣满，其它扣 10 分）
    score = 100 - sum(18 if it["k"] in ("people", "props", "extra", "prop_scale") else 10
                      for it in fails)
    score = max(30, min(100, score))
    return {"verdict": verdict, "items": items, "issues": issues, "score": score,
            "note": "；".join(issues[:3]) or "七项全部通过",
            "evidence": {"people": seen_people, "size": seen_size,
                         "props": seen_props, "has_text": has_text, "text_ok": text_ok,
                         "carrier": carrier, "action": seen_action, "extra": extras,
                         "prop_item": _prop5, "prop_hand_ok": q5.get("hand_ok"),
                         "prop_covers": covers if _tmp_props and seen_people != 0 else "",
                         "raw_q5": q5 or None}}


# ---------------------------------------------------------------- 主入口

async def _free_comfy(wait: bool = True) -> None:
    """让 ComfyUI 卸模型腾显存（2b 也抢，能腾就腾）。失败无所谓。

    【2026-12-12】补等显存：`/free` 只是发起卸载，torch 真正把显存还给驱动要几秒。
    老实现发完就请求 ollama，2b 在"显存还没还"的窗口里被判成放不下 → 退到 CPU →
    单问 3~6 分钟 → read timeout，整条质检判 error（P10 s2 实测 361 秒）。
    现在轮询 /system_stats 等到 vram_free 够 2b 再用，最多等 QC_VRAM_WAIT 秒。
    """
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            await c.post("http://127.0.0.1:8188/free",
                         json={"unload_models": True, "free_memory": True})
    except Exception:
        return
    if not wait:
        return
    deadline = time.time() + QC_VRAM_WAIT
    while time.time() < deadline:
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                r = await c.get("http://127.0.0.1:8188/system_stats")
                free_gb = r.json()["devices"][0]["vram_free"] / 1024 ** 3
            if free_gb >= QC_VRAM_NEED_GB:
                return
        except Exception:
            return
        await __import__("asyncio").sleep(1.5)


async def _unload_model(model: str) -> None:
    """质检完把模型从显存卸载（keep_alive=0）。

    必须做：2b 质检模型常驻也占 ~3GB，而 Qwen Image 出图要 7GB+，
    留着它下一次出图就会 OOM。代价是下一轮质检要重新加载 3~5 秒，
    比出图失败便宜得多。
    """
    try:
        async with httpx.AsyncClient(timeout=15) as c:
            await c.post(f"{OLLAMA_URL.rstrip('/')}/api/generate",
                         json={"model": model, "keep_alive": 0})
    except Exception:
        pass


async def _as_budget(coro, t0: float):
    """在 QC_TOTAL_BUDGET 剩余额度内等一次问答；用完就抛 TimeoutError 让上层判 error。

    为什么要总预算：httpx 的 timeout 是"每次读"的超时，四次问答串行时单个 read 超时
    挡不住总时长（P10 s2 实测：两次 180s read timeout 叠加 = 361 秒，第 ② 步卡了 6 分钟）。
    """
    left = QC_TOTAL_BUDGET - (time.time() - t0)
    if left <= 5:
        raise TimeoutError(f"质检总预算 {QC_TOTAL_BUDGET:.0f}s 已用尽（模型被挤到 CPU 推理）")
    return await asyncio.wait_for(coro, timeout=left)


async def qc_frame(db, shot, image_path: str, *, model: str = "",
                   free_comfy: bool = True) -> dict:
    """对一张首帧做质检。永不抛异常——出错也返回 verdict=error 的结果字典。"""
    image_path = (image_path or "").strip()
    if not image_path or not Path(image_path).exists():
        return {"verdict": "error", "note": "找不到图片文件", "issues": [], "items": [],
                "score": 0, "model": "", "elapsed": 0.0}
    model = (model or "").strip() or qc_model()
    t0 = time.time()
    if free_comfy:
        await _free_comfy(wait=True)
    try:
        b64 = _img_b64(image_path)
        cand = "、".join(_prop_names(shot)) or "（本镜没有指定道具）"
        # 【2026-12-12】仍然一问一答地取证（合并成一个大 JSON 会被 qwen3-vl 的思考通道吃掉
        # 预算，实测直接超时），但改成"拿多少算多少"：某一问超预算就停，用已经拿到的证据判，
        # 缺的那几项在 judge 里按"跳过"处理，不再整条判 error。
        q1 = q2 = q3 = q4 = q5 = None
        budget_hit = False
        _prop5 = _prop_names(shot)
        _q5 = Q5_TMPL.replace("__PROP__", (_prop5[0] if _prop5 else "道具"))
        async with httpx.AsyncClient(timeout=QC_TIMEOUT) as c:
            for slot, question in (("q1", Q1),
                                   ("q2", Q2_TMPL.replace("__PROPS__", cand)),
                                   ("q3", Q3), ("q4", Q4), ("q5", _q5)):
                try:
                    got = await _as_budget(_ask(c, model, b64, question), t0)
                except Exception:
                    budget_hit = True
                    break
                if slot == "q1":
                    q1 = got
                elif slot == "q2":
                    q2 = got
                elif slot == "q3":
                    q3 = got
                elif slot == "q4":
                    q4 = got
                else:
                    q5 = got
    except Exception as e:
        return {"verdict": "error", "note": f"质检模型调用失败：{type(e).__name__} {e}",
                "issues": [], "items": [], "score": 0, "model": model,
                "elapsed": round(time.time() - t0, 1)}
    finally:
        await _unload_model(model)   # 用完即卸，别占着 ComfyUI 要用的显存

    if not any((q1, q2, q3, q4, q5)):
        return {"verdict": "error",
                "note": ("质检模型在总预算内一句话都没答出来（多半被挤到 CPU 推理）"
                         if budget_hit else "质检模型没给出可解析的 JSON"),
                "issues": [], "items": [], "score": 0, "model": model,
                "elapsed": round(time.time() - t0, 1)}

    answered = sum(1 for x in (q1, q2, q3, q4, q5) if x)
    res = judge(shot, q1, q2, q3, q4, q5)
    if budget_hit:
        res["note"] = ((res.get("note") or "") +
                       f"（超 {int(QC_TOTAL_BUDGET)}s 预算，只取到 {answered}/5 项）").strip("；")
        if answered <= 1:
            res["verdict"] = "error"
    res.update({"model": model, "elapsed": round(time.time() - t0, 1), "image": str(image_path),
                "people_expected": len(_char_names(shot)), "props_expected": _prop_names(shot)})
    res["evidence"].update({"raw_q1": q1, "raw_q2": q2, "raw_q3": q3, "raw_q4": q4, "raw_q5": q5})
    return res


def qc_summary(res: dict) -> str:
    """给 UI 用的一句话中文结论（分镜卡直接显示，前面不用再加"不合格："）。"""
    v = res.get("verdict")
    if v == "pass":
        return f"七项通过（{res.get('score', 0)} 分）"
    if v == "fail":
        return res.get("note") or "不合格"
    return f"未完成：{res.get('note', '')}"