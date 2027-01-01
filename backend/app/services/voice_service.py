"""配音与成片服务（决策拍板：edge-tts 在线 TTS + 拼接 + 配音混入 + SRT 字幕烧录）。

显存原则：TTS 走 edge-tts 在线（零显存，不与视频推理抢 GPU）；
拼接走 ffmpeg concat demuxer -c copy 无损（wan21 各段编码参数一致，实测可用）；
混音只重编码音频轨（aac），视频轨保持 copy；
字幕烧录必须重编码视频 → h264_nvenc 硬编（精简版 ffmpeg 无 libx264 但有 NVENC，4070 实测可用）。

闭环语义：本模块是纯下游聚合，不删除任何镜头产物；重合成幂等（同一输入重复执行结果一致）。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

import edge_tts
from sqlalchemy import select

from .. import voice_sources
from ..config import FFMPEG
from ..db import Character, Episode, Project, Shot, TaskRecord
from ..scheduler.queue import update_progress

FFPROBE = FFMPEG.with_name("ffprobe.exe")
ASSETS_ROOT = Path(__file__).resolve().parent.parent.parent / "data" / "projects"

# 音色清单已迁到 data/voice_sources.yaml（后台配置「音色源」选项卡可增删）：
# 内置 14 个 edge-tts 音色是默认种子（2026-11-21 用 edge_tts.list_voices() 实测，
# 旧菜单里 Xiaojian/Xiaoxuan/Yunfeng/Yunye 等在免费接口不存在、选了会失败，已剔除）；
# 自定义本地音色按 provider=local 走自建 HTTP TTS 服务。gender 标注 f/m：
# 角色音色必须与角色性别匹配（拆解描述猜性别 + 设置时强校验）。
def voice_menu() -> list[dict]:
    return voice_sources.menu()


def voice_gender(voice: str) -> str:
    return voice_sources.gender_map().get(voice, "")


NARRATOR_DEFAULT = "zh-CN-YunyangNeural"


def _proj_dir(pid: int) -> Path:
    d = ASSETS_ROOT / str(pid)
    (d / "audio").mkdir(parents=True, exist_ok=True)
    (d / "export").mkdir(parents=True, exist_ok=True)
    return d


def _assign_voices(db, project_id: int) -> dict[str, str]:
    """角色名 → 音色：只认 characters.voice 手动锁死的值，不再自动分配。"""
    chars = db.scalars(select(Character).where(Character.project_id == project_id)).all()
    return {c.name: c.voice for c in chars if getattr(c, "voice", "")}


def taken_voices(db, project_id: int, exclude_character_id: int | None = None) -> dict[str, str]:
    """项目内已占用的音色 → 占用者名（角色 + 旁白）。选新音色时必须避开。"""
    taken: dict[str, str] = {}
    proj = db.get(Project, project_id)
    nv = getattr(proj, "narrator_voice", "") if proj else ""
    # 旁白没锁音色时也要占住默认旁白音色（NARRATOR_DEFAULT）：
    # 新建项目往往先建角色后配旁白，若此时不预留，自动分配会把默认旁白音色
    # 发给第一个同性别角色（2026-12-11 冒烟 P10：林晚被锁成 Yunyang 组里的女声），
    # 等用户到配音页给旁白选音色就只剩"和角色同一个声音"这一条路。
    if not nv:
        nv = NARRATOR_DEFAULT
    if nv:
        taken[nv] = "旁白"
    chars = db.scalars(select(Character).where(Character.project_id == project_id)).all()
    for c in chars:
        v = getattr(c, "voice", "")
        if v and c.id != exclude_character_id:
            taken[v] = taken.get(v) or c.name
    return taken


def guess_gender(description: str) -> str | None:
    """从角色描述猜性别：f / m / None（猜不出不强判）。

    中英文双词表：拆解 LLM 的 identity 槽位常写 "female young adult" 这类英文。
    """
    d = (description or "").lower()
    # 英文用词边界匹配（避免 female 里的 male 子串误伤）
    import re
    is_f = bool(re.search(r'\b(female|woman|girl|lady|she)\b', d)) \
        or any(w in d for w in ("女", "她", "母", "姐", "妹", "妻", "婆", "娘", "妇", "姨", "奶"))
    is_m = bool(re.search(r'\b(male|man|boy|guy|he)\b', d)) \
        or any(w in d for w in ("男", "他", "父", "叔", "哥", "弟", "夫", "爷", "郎"))
    if is_f and not is_m:
        return "f"
    if is_m and not is_f:
        return "m"
    return None


def pick_free_voice(db, project_id: int, description: str = "",
                    exclude_character_id: int | None = None) -> str | None:
    """给新角色自动分配一个未被占用、且与性别匹配的音色。

    性别优先：描述能判性别 → 只在该性别组内找（该组耗尽再换另一组兜底）；
    **猜不出性别 → 返回 None，不分配**。

    为什么不再"猜不出就默认男声"（2026-12-11 真机事故）：拆解自动发现的角色
    描述永远是占位文案「剧本新角色（拆解自动发现，需补全槽位）」，一个性别词都没有，
    旧逻辑按"女→男"兜底其实走的是 else 分支（男组优先），于是 P9 的两个角色
    陈默/林晚**都被锁成男声**——林晚是 25 岁女性，配音页显示「云希 · 阳光青年（男主常用）」。
    错锁比空着更坏：空着会被出配音前的说话人校验拦下来提醒用户选，错锁则一路念到成片里。
    真正的性别信息要等「资产槽位补全」拿到 identity，那条路径会走 `reconcile_voice()` 纠偏。
    """
    g = guess_gender(description)
    if not g:
        return None
    taken = taken_voices(db, project_id, exclude_character_id).keys() if exclude_character_id is not None \
        else taken_voices(db, project_id).keys()
    taken = set(taken)
    menu = voice_menu()
    female_groups = [grp for grp in menu if grp["group"].endswith("女") or "女" in grp["group"]]
    male_groups = [grp for grp in menu if grp not in female_groups]
    ordered = (female_groups + male_groups) if g == "f" else (male_groups + female_groups)
    for item in [i for grp in ordered for i in grp["items"]]:
        if item["voice"] not in taken:
            return item["voice"]
    return None


def reconcile_voice(db, project_id: int, char, text: str = "") -> str:
    """按新拿到的性别信息复核角色音色，返回 "" / 新音色。

    只在**明确判出性别、且与现锁音色相反**时换（占位行当初没性别信息，锁的可能是错的）。
    同性别、判不出性别、或换不到空闲音色 → 一律不动，绝不把用户手动锁过的音色改掉。
    """
    g = guess_gender(text)
    cur = (getattr(char, "voice", "") or "").strip()
    if not g:
        return ""
    if cur and voice_gender(cur) == g:
        return ""
    new = pick_free_voice(db, project_id, text, exclude_character_id=char.id)
    if not new or new == cur:
        return ""
    char.voice = new
    return new


def _parse_lines(dialogue: str) -> list[tuple[str, str, str]]:
    """解析台词行 → (说话人, 语气, 台词)。

    支持格式：
    - 「角色名（语气）：台词」——语气标注（低语/急促/愤怒/悲伤…见 TONE_MAP）
    - 「角色名：台词」——语气默认平静
    - 无前缀行 → ("", "", text) 归旁白
    - 「【字幕】/【旁白】/【画外音】**前置标注**」——先剥掉再按上面规则解析。
      现场：P9 s11 是「【字幕】（林晚）：上车了，陈司机。」，标注里的"字幕"是汉字，
      旧正则的前缀位只吃非汉字，整行掉进旁白分支，于是林晚的台词被旁白音色念了、
      项目没设旁白音色时还会直接报"旁白没锁音色"。
    """
    out = []
    for raw in re.split(r"[\n；;]+", dialogue or ""):
        line = raw.strip().strip("。")
        if not line:
            continue
        line = _MARK_PREFIX.sub("", line).strip() or line
        # 2026-12-06：拆解产出的台词是「司机 (惊恐): 台词」——半角括号 + 括号前有空格，
        # 旧正则只认全角「（语气）：」且要求冒号紧贴名字，整行会掉进 else 归成旁白，
        # 于是配音在「旁白未选音色」处直接报错，而真正说话的角色音色其实早就锁好了。
        m = re.match(r"^[（(]?\s*([^\u4e00-\u9fa5\w（(]{0,4})([\u4e00-\u9fa5\w]{1,8})\s*"
                     r"(?:[（(]\s*([^）)]{1,8})\s*[）)])?\s*[）)]?\s*[:：]\s*(.+)$", line)
        if m and len(m.group(2)) <= 6:
            _tone = (m.group(3) or "").strip()
            # #402（P31 冒烟）：剧本写「山神(O.S.): …」——O.S./V.O. 是画外音标注，
            # 不是语气。旧逻辑把「山神」当真人说话人，配音阶段硬报"山神还没锁定音色"，
            # 而这个说话人压根没有角色行，用户无处可锁，整集配音直接卡死。
            # 画外音按既有口径走旁白音色。
            if _norm_tone(_tone) in _OFFSCREEN_TONES:
                out.append(("", _tone, m.group(4).strip()))
            else:
                out.append((m.group(2), _tone, m.group(4).strip()))
        else:
            # 无冒号的行归旁白，但开头的「（画外音）（低沉地）」是标注、不是台词，
            # 不剥掉 TTS 会把括号内容念出来（P9 s22 就是"（画外音）欢迎回家，陈默。"）。
            bare = re.sub(r"^[（(][^）)]{1,6}[）)]\s*", "", line) or line
            out.append(("", "", bare))
    return out


# 语气 → (语速, 音调)：映射到 edge-tts 的 rate/pitch，让同一音色说出不同情绪
TONE_MAP = {
    "": ("+0%", "+0Hz"), "平静": ("+0%", "+0Hz"),
    "低语": ("-12%", "-6Hz"), "紧张": ("-8%", "-4Hz"),
    "急促": ("+18%", "+0Hz"), "愤怒": ("+8%", "+12Hz"),
    "悲伤": ("-15%", "-10Hz"), "惊喜": ("+6%", "+16Hz"),
    "温柔": ("-6%", "-3Hz"), "迟疑": ("-20%", "-5Hz"),
    "兴奋": ("+10%", "+8Hz"), "冷峻": ("-8%", "-8Hz"),
    # 2026-12-11：P9 拆解实际产出的语气词，之前全落默认档，惊恐/震惊念得像平静陈述
    "惊恐": ("+12%", "+6Hz"), "震惊": ("+6%", "+8Hz"),
    "恐惧": ("+10%", "+4Hz"), "慌乱": ("+14%", "+2Hz"),
    "绝望": ("-18%", "-8Hz"), "嘲讽": ("-4%", "+4Hz"),
    "虚弱": ("-22%", "-6Hz"), "低沉的广播腔": ("-8%", "-6Hz"),
}

# 前置方括号标注（【字幕】【旁白】【画外音】【OS】…）：解析台词前先剥掉
_MARK_PREFIX = re.compile(r"^\s*(?:[【\[][^】\]]{0,10}[】\]]\s*)+")

# 画外音/旁白类**语气位标注**：#402 P31 现场剧本写「山神(O.S.): …」，括号里是 O.S.
# （off-screen）而不是语气，旧逻辑把它当普通语气、把「山神」当真人说话人 → 配音硬报
# "山神还没锁定音色"，而项目里根本没有这个角色行，用户无路可锁。
_OFFSCREEN_TONES = {"os", "o.s", "o.s.", "vo", "v.o", "v.o.", "画外音", "旁白",
                    "内心", "内心独白", "os画外音", "offscreen", "o.s.画外音"}


def _norm_tone(tone: str) -> str:
    return re.sub(r"[\s·・]+", "", (tone or "").lower())

# 非人声源 → 走旁白音色。"广播（女声）：…" 这类不该逼用户去建一个叫"广播"的角色资产；
# 真正的角色名缺音色仍然硬报错（音色必须锁死，这条口径不变）。
VOICE_ALIAS = {
    "广播": "", "广播员": "", "广播声": "", "电视": "", "电视机": "",
    "收音机": "", "新闻": "", "系统": "", "系统提示": "", "旁白": "",
    "画外音": "", "字幕": "", "片头": "", "预告": "", "监视器": "",
    "对讲机": "", "手机": "", "录音": "", "电话": "",
}


def _dialogue_jobs(dialogue: str) -> list[tuple[str, str, str]]:
    """台词 → 真正要配音/上字幕的行（TTS 与成片共用这一份口径）。

    #405（P31 冒烟）：TTS 先按「跳过（无）标注行」筛过一遍，成片却仍按 `_parse_lines`
    的原始行数去要 `vo{j}.mp3`，于是 s21 的「阿沅（无）」被跳过之后，成片直接报
    "缺少配音文件：s21#vo0"。两处必须共用同一份口径，序号才不会错位。
    """
    out: list[tuple[str, str, str]] = []
    for who, tone, text in _parse_lines(dialogue or ""):
        if who == "旁白" or who in VOICE_ALIAS:   # 旁白前缀行/非人声源 → 旁白音色
            who = ""
        if _NO_LINE.search(text or ""):           # 「阿沅（无）」这类无台词标注
            continue
        text = (text or "").strip()
        if not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", text):
            continue
        out.append((who, tone, text))
    return out


def _tone_params(tone: str) -> tuple[str, str]:
    t = (tone or "").strip()
    if t in TONE_MAP:
        return TONE_MAP[t]
    # #404（P31 冒烟）：拆解产出的语气位大量是**动作/神态描述**而不是语气词——
    # "居高临下""语气森寒""冷笑""低头，声音颤抖""向前一步，逼近" 全部落默认档，
    # 于是 9 条台词念得一模一样。这里按关键词归类兜底，命中即用该组语速/音调。
    for kw, key in _TONE_HINTS:
        if kw in t:
            return TONE_MAP[key]
    return ("+0%", "+0Hz")


# 语气关键词 → TONE_MAP 里的代表词（顺序即优先级：越具体的越靠前）
_TONE_HINTS = [
    ("冷笑", "嘲讽"), ("讥", "嘲讽"), ("嘲", "嘲讽"), ("嗤", "嘲讽"),
    ("寒", "冷峻"), ("冷", "冷峻"), ("冰", "冷峻"), ("森", "冷峻"),
    ("居高临下", "冷峻"), ("俯视", "冷峻"), ("睥睨", "冷峻"), ("蔑", "嘲讽"),
    ("怒", "愤怒"), ("喝", "愤怒"), ("吼", "愤怒"), ("厉", "愤怒"),
    ("颤", "紧张"), ("抖", "紧张"), ("紧张", "紧张"), ("慌", "慌乱"),
    ("急促", "急促"), ("急", "急促"), ("逼", "紧张"), ("顿", "迟疑"),
    ("低语", "低语"), ("轻声", "低语"), ("喃喃", "低语"), ("耳语", "低语"),
    ("悲", "悲伤"), ("泣", "悲伤"), ("哭", "悲伤"), ("哽", "悲伤"),
    ("惊", "惊恐"), ("惧", "恐惧"), ("恐", "恐惧"), ("怕", "恐惧"),
    ("虚弱", "虚弱"), ("无力", "虚弱"), ("虚弱地", "虚弱"),
    ("温柔", "温柔"), ("柔", "温柔"), ("笑", "惊喜"), ("喜", "惊喜"),
    ("兴奋", "兴奋"), ("激动", "兴奋"), ("大声", "兴奋"),
]

# 「阿沅（无）」这类"无台词"标注不该被念出来（P31 s21 现场：旁白把"阿沅（无）"念了一遍）
_NO_LINE = re.compile(r"[（(]\s*(无|无台词|无对白|沉默|静默|无语|不语|冷汗|NA|N/?A)\s*[）)]", re.I)


async def _tts_one(text: str, voice: str, out_path: Path, rate: str = "+0%",
                   pitch: str = "+0Hz"):
    """单条 TTS：按音色条目的 provider 分派（edge 在线 / local 自建 HTTP 服务）。

    rate/pitch 只有 edge-tts 认；本地服务不传（不同引擎参数不通用，强传会被拒）。
    `kitten:内置音色名` 写法直接钉死走 Kitten-TTS 内置音色（不看 provider）。
    """
    if (voice or "").lower().startswith("kitten:"):
        from . import kitten_service
        await kitten_service.synthesize(text, voice, out_path)
        return
    if voice_sources.provider_for(voice) == "local":
        await _tts_local(text, voice, out_path)
        return
    # #403（P31 冒烟）：edge-tts 偶发 NoAudioReceived（网络抖动/服务端限流），
    # 旧逻辑一次失败就整集配音 fail（4 条已出的 mp3 变成孤儿）。改成 3 次退避重试。
    last: Exception | None = None
    for attempt in range(3):
        try:
            await edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).save(str(out_path))
            return
        except Exception as e:          # noqa: BLE001
            last = e
            if attempt < 2:
                await asyncio.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"edge-tts 连续 3 次没拿到音频（voice={voice}，text={text[:24]}）：{last}")


def _kitten_on() -> bool:
    """Kitten 是否接管中文本地档：默认**关**（实测中文塌成气音），KITTEN_TTS=1 打开。"""
    if os.environ.get("KITTEN_TTS", "0") != "1":
        return False
    try:
        from . import kitten_service
    except Exception:
        return False
    ok, _ = kitten_service.available()
    return ok


def _tts_local_by_clone(voice: str) -> bool:
    try:
        from . import indextts_service
    except Exception:
        return False
    return indextts_service.is_reference_voice(voice)


async def _tts_local(text: str, voice: str, out_path: Path):
    """本地 TTS 出音频。通道按顺序试：

    1. **Kitten-TTS-2**（`kitten:` 内置音色；或中文台词 + 参考音频克隆）：
       CPU 跑、不占显存、24kHz，零样本克隆 5–30s 参考音。中文一律先试它。
    2. **IndexTTS-2 克隆**（voice 是本机参考音频文件，且不是中文/或 Kitten 不可用）：
       常驻子进程 zero-shot，零训练、不联网，直接拿参考音的音色念台词。
    3. gpt-sovits：POST {base}/tts，{text, text_lang, ref_audio_path=voice, media_type: mp3}
    4. openai：POST {base}/v1/audio/speech，{model, input, voice, response_format: mp3}

    产物落地仍用上层给定的 .mp3 路径（文件名是成片混音的约定，不可变）。
    """
    if (voice or "").lower().startswith("kitten:"):
        from . import kitten_service
        await kitten_service.synthesize(text, voice, out_path)
        return

    if _tts_local_by_clone(voice):
        cjk = bool(re.search(r"[\u4e00-\u9fff]", text or ""))
        if cjk and _kitten_on():
            from . import kitten_service
            try:
                await kitten_service.synthesize(text, voice, out_path)
                return
            except Exception as e:      # 崩了就退 IndexTTS-2，别让整集配音断掉
                print(f"[kitten] 中文克隆失败，退回 IndexTTS-2：{type(e).__name__}: {e}")
        from . import indextts_service
        await indextts_service.synthesize(text, voice, out_path)
        return

    import httpx
    conf = voice_sources.local_conf()
    base, api, timeout = conf["url"].rstrip("/"), conf["api"], conf["timeout"]
    if not base:
        raise RuntimeError("本地音色源未配置服务地址（后台配置 → 音色源）")
    if not voice:
        raise RuntimeError("音色 id 为空")
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            if api == "openai":
                r = await c.post(f"{base}/v1/audio/speech", json={
                    "model": "tts-1", "input": text, "voice": voice,
                    "response_format": "mp3", "speed": 1.0})
            else:
                r = await c.post(f"{base}/tts", json={
                    "text": text, "text_lang": "zh", "ref_audio_path": voice,
                    "prompt_text": "", "prompt_lang": "zh",
                    "media_type": "mp3", "streaming_mode": False})
    except Exception as e:
        raise RuntimeError(f"本地 TTS 服务连不上 {base}（{api}）：{type(e).__name__}: {e}")
    body = getattr(r, "content", b"") or b""
    if r.status_code >= 400:
        raise RuntimeError(f"本地 TTS 服务返回 {r.status_code}：{body[:200].decode('utf-8', 'ignore')}")
    if len(body) < 1000:
        raise RuntimeError(f"本地 TTS 返回音频过短（{len(body)} 字节）——检查服务端是否就绪、"
                           f"音色「{voice}」是否在服务里登记")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(body)


def audio_media_type(path: Path) -> str:
    """按文件头判音频 MIME（本地服务的 mp3 声明可能不靠谱，试听接口别硬写 audio/mpeg）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(4)
    except Exception:
        return "audio/mpeg"
    if head[:4] == b"RIFF":
        return "audio/wav"
    return "audio/mpeg"


async def tts_episode(db, t: TaskRecord, params: dict) -> dict:
    """本集全部有台词镜头批量 TTS：audio/p{pid}_s{idx}_{seq}.mp3。

    音色必须已锁死（用户拍板）：角色看 characters.voice，旁白看 project.narrator_voice；
    缺哪个报哪个，不做自动兜底。
    """
    update_progress(db, t, 0.05, "收集台词")
    eid, pid = params["episode_id"], params["project_id"]
    from ..db import Project
    project = db.get(Project, pid)
    shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                       .order_by(Shot.idx)).all()
    voices = _assign_voices(db, pid)
    audio_dir = _proj_dir(pid) / "audio"
    # 清掉本集旧配音文件，避免残留孤儿音轨（重生成幂等）
    # 清掉本集旧配音文件，避免残留孤儿音轨（重生成幂等）。
    # 文件名必须带集号（e{eid}）：同项目各集镜头序号相同，不带集号会互相覆盖/误删
    for old in audio_dir.glob(f"p{pid}_e{eid}_s*_vo*.mp3"):
        old.unlink(missing_ok=True)

    jobs: list[tuple[Shot, int, str, str, str]] = []   # (shot, seq, tone, text, voice)
    missing = []
    for sh in shots:
        if not (sh.dialogue or "").strip():
            continue
        for seq, (who, tone, text) in enumerate(_dialogue_jobs(sh.dialogue)):
            v = voices.get(who) if who else None
            if not v and who:
                missing.append(who)
                continue
            if not who and not getattr(project, "narrator_voice", ""):
                if "【旁白】" not in missing:
                    missing.append("【旁白】")
                continue
            jobs.append((sh, seq, tone, text, v or project.narrator_voice))
    if missing:
        raise RuntimeError("以下说话人还没有锁定音色，请先试听并选择：" +
                           "、".join(sorted(set(missing))) +
                           "（若该行其实是画外音，台词写成「角色(O.S.)：…」即自动走旁白音色）")

    # 性别冲突防护（2026-12-11 P9 事故）：音色「锁死」不等于「锁对」——拆解占位行没有
    # 性别信息时曾被一律锁成男声（林晚 = 25 岁女性，却被锁了「云希 · 男主常用」）。
    # 这里在出配音前复核一遍：判得出性别且与音色相反，直接拦下，别让它一路念进成片。
    bad = []
    for c in db.scalars(select(Character).where(Character.project_id == pid)).all():
        v = (c.voice or "").strip()
        if not v or c.name not in {n for n in voices}:
            continue
        want = guess_gender(f"{c.description or ''} {getattr(c, 'prompt_json', '') or ''}")
        vg = voice_gender(v)
        if want and vg and want != vg:
            bad.append(f"{c.name}（当前 {v}，应为{'女声' if want == 'f' else '男声'}）")
    if bad:
        raise RuntimeError("以下角色音色性别与角色身份不符，请先在配音页改成对应性别：" +
                           "、".join(sorted(set(bad))))

    done = 0
    for sh, seq, tone, text, voice in jobs:
        out = audio_dir / f"p{pid}_e{eid}_s{sh.idx}_vo{seq}.mp3"
        rate, pitch = _tone_params(tone)
        await _tts_one(text, voice, out, rate=rate, pitch=pitch)
        done += 1
        update_progress(db, t, 0.05 + 0.9 * done / max(len(jobs), 1),
                        f"配音 {done}/{len(jobs)}：{text[:18]}")

    update_progress(db, t, 1.0, f"配音完成 {done} 条")
    return {"lines": done}


async def voice_preview(voice: str, pid: int) -> Path:
    """试听：生成一句样音返回文件路径（同音色缓存复用）。"""
    audio_dir = _proj_dir(pid) / "audio"
    safe = re.sub(r"[^A-Za-z0-9]", "_", voice)
    out = audio_dir / f"preview_{safe}.mp3"
    if out.exists() and out.stat().st_size > 1000:
        return out
    await _tts_one("这是我的声音。深夜的街口，故事刚刚开始。", voice, out)
    return out


def _ffprobe_duration(path: Path) -> float:
    r = subprocess.run([str(FFPROBE), "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


_AAC_FAST = ["-aac_coder", "fast"]


def _norm_ff_args(args: list) -> list:
    """给 `-c:a aac` 补 `-aac_coder fast`（本机 ffmpeg 的默认 twoloop 会死循环）。

    实测（2026-12-31，ffmpeg N-128273 / 2026-11-01 自编译版）：
      `-i final_ep135_ambient.m4a -c:a aac -b:a 192k` → 稳定停在 time=00:00:02.97，
      CPU 空转 20 分钟不结束，输出文件 44 字节；进度 fps 一路从 5.5 掉到 2.8 说明
      主循环在等编码器。同一输入换 `-aac_coder fast` → 30 秒内出 1.4 MB 正常文件；
      `-c:a copy`、`-c:a pcm_s16le` 都不卡，`-threads 1/2` 都不解，所以问题只在
      aac 的 twoloop 实现，与线程数无关。
    成片导出（混音 → 烧字幕）原来会卡在「混入台词配音」0.35 永不返回，根因就是它。
    """
    if not isinstance(args, list) or "-aac_coder" in args:
        return args
    out = []
    for i, a in enumerate(args):
        out.append(a)
        if a == "aac" and i >= 1 and str(args[i - 1]) in ("-c:a", "-codec:a", "-acodec"):
            out += _AAC_FAST
    return out


def _run_ff(args: list, stage_hint: str, timeout: int = 1800):
    """ffmpeg 调用统一包装：失败时把 stderr 尾部带进异常，避免黑盒。

    超时同样带 stderr 尾部——"挂死"和"真失败"要能一眼区分：挂死的 stderr 会停在
    某一帧的进度行上（正是这次 twoloop 卡死的症状）。
    """
    args = _norm_ff_args(list(args))
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        tail = e.stderr or ""
        if isinstance(tail, bytes):
            tail = tail.decode("utf-8", "ignore")
        raise RuntimeError(f"ffmpeg {stage_hint} 超时（{timeout}s 未结束），stderr 尾部：{tail[-800:]}")
    if r.returncode != 0:
        tail = (r.stderr or "")[-800:]
        raise RuntimeError(f"ffmpeg {stage_hint} 失败(rc={r.returncode}): {tail}")
    return r


def _srt_ts(sec: float) -> str:
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _video_size(path: Path) -> tuple[int, int]:
    """探测视频宽高（字幕字号/边距按分辨率自适应的基准）。"""
    r = subprocess.run([str(FFPROBE), "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height",
                        "-of", "csv=p=0:s=x", str(path)], capture_output=True, text=True)
    try:
        w, h = r.stdout.strip().split("x")
        return int(w), int(h)
    except Exception:
        return (1280, 720)


def _video_probe(path: Path) -> dict:
    """探测视频宽高/帧率/编码（拼接前判参：wan 480x832@16fps 旧片 × H3 768x1344@24fps
    新片混拼时 concat demuxer 必坏，需走 concat filter 统一缩放重编码）。"""
    r = subprocess.run([str(FFPROBE), "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=width,height,r_frame_rate,codec_name",
                        "-of", "json", str(path)], capture_output=True, text=True)
    try:
        st = json.loads(r.stdout)["streams"][0]
        num, den = st["r_frame_rate"].split("/")
        return {"w": int(st["width"]), "h": int(st["height"]),
                "fps": round(float(num) / float(den), 3), "codec": st.get("codec_name", "")}
    except Exception:
        return {"w": 0, "h": 0, "fps": 0.0, "codec": ""}


def _segments_uniform(segs: list) -> bool:
    """全段分辨率/帧率一致 → 可走 -c copy 无损快路。"""
    probes = [_video_probe(s["video"]) for s in segs]
    first = probes[0]
    return all(p["w"] == first["w"] and p["h"] == first["h"]
               and abs(p["fps"] - first["fps"]) < 0.01 for p in probes[1:])


def _has_audio(path: Path) -> bool:
    """这一段有没有音轨（H3/LTX 原生出 aac，静图段/转场段没有）。"""
    r = subprocess.run([str(FFPROBE), "-v", "error", "-select_streams", "a:0",
                        "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    return "audio" in (r.stdout or "")


# 画面转场分档（#424）：拆解阶段每镜已经产出了 transition_in（hard_cut / match_cut /
# light_flash / dissolve），但成片导出以前**完全没读这个字段**——除了项目级
# transition_fx= fadeblack/fadewhite 的跨场景边界，其余一律 concat 硬切。结果就是用户
# 看到的现象："每一镜都脱节、像翻幻灯片"。
# 现在按"同场景 / 跨场景 + transition_in"给每个边界定一个叠化时长与曲线：
#   同场景 hard_cut 也给 0.12s 极短叠化（视觉上仍是硬切，但缝合了 AI 独立出镜的构图跳变）
#   场景切换给 0.22s 起步，dissolve 0.45s、light_flash 用 fadewhite
# 这些时长会从总时长里扣掉（真叠化，不是插卡），所以时间轴/配音/字幕/SRT 全部按
# `dur - ov` 重算——三者错位是成片最致命的错，必须同源。
_TRANS_MIN = 0.04          # 任何边界至少 40ms 交叉（消爆音，肉眼仍是切）
_TRANS_CAP = 0.60
_TRANS_BY_TIN = {
    "dissolve": (0.45, "fade"),
    "crossfade": (0.45, "fade"),
    "soft_dissolve": (0.45, "fade"),
    "light_flash": (0.28, "fadewhite"),
    "flash": (0.28, "fadewhite"),
    "fadewhite": (0.28, "fadewhite"),
    "fadeblack": (0.40, "fadeblack"),
    "fade_black": (0.40, "fadeblack"),
    "match_cut": (0.18, "fade"),
}


def _plan_transitions(segs: list) -> None:
    """给每个 seg 写 `ov`（与前段的叠化秒数）与 `xf`（xfade 曲线）。原地修改。

    第一段 ov=0（没有前段）。卡片段（片头集数卡/片尾卡）用 fade，别用闪白。
    """
    for i, s in enumerate(segs):
        if i == 0:
            s["ov"], s["xf"] = 0.0, "fade"
            continue
        prev = segs[i - 1]
        tin = (s.get("tin") or "").strip().lower()
        same_scene = (s.get("scene") or "") == (prev.get("scene") or "")
        card = bool(s.get("card")) or bool(prev.get("card"))
        if card:
            d, fx = 0.24, "fade"
        elif tin in _TRANS_BY_TIN:
            d, fx = _TRANS_BY_TIN[tin]
            if same_scene and d > 0.45:
                d = 0.45
        elif same_scene:
            d, fx = 0.16, "fade"      # 同场景没写转场：短缝合（比 0.12 更能压住构图跳变）
        else:
            d, fx = 0.26, "fade"      # 跨场景：给一点时间让观众换空间
        # 叠化不能吃掉整段：取两段里较短那段的 35%，再压到上限
        short = min(float(prev.get("dur") or 1.0), float(s.get("dur") or 1.0))
        d = max(_TRANS_MIN, min(d, short * 0.35, _TRANS_CAP))
        s["ov"], s["xf"] = round(d, 3), fx


def _xfade_concat(segs: list, out: Path, fps: float = 24.0) -> float:
    """按每段的 ov 做 xfade 链拼接，返回新总时长（= Σ(dur - ov)）。"""
    base = _video_probe(segs[0]["video"])
    w = int(base.get("w") or 768)
    h = int(base.get("h") or 1344)
    w, h = (w // 2 * 2), (h // 2 * 2)
    args = [str(FFMPEG), "-y"]
    for s in segs:
        args += ["-i", str(s["video"])]
    parts = []
    for i, s in enumerate(segs):
        # 统一到首段的画幅/帧率/像素格式：H3 新片与静图段（6M/24fps）能混；xfade 要求
        # 两输入时间基一致，settb=AVTB 是必须的，否则 offset 会按各自的 1/24 或 1/12288 解释
        parts.append(
            f"[{i}:v]fps={fps},scale={w}:{h}:force_original_aspect_ratio=decrease,"
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p,"
            f"settb=AVTB,setpts=PTS-STARTPTS[v{i}]")
    acc = float(segs[0].get("dur") or 1.0)
    last = "[v0]"
    for i in range(1, len(segs)):
        s = segs[i]
        ov = float(s.get("ov") or 0.0)
        off = max(acc - ov, 0.0)
        parts.append(f"{last}[v{i}]xfade=transition={s.get('xf') or 'fade'}"
                     f":duration={ov:.3f}:offset={off:.3f}[x{i}]")
        last = f"[x{i}]"
        acc = off + float(s.get("dur") or 1.0)
    args += ["-filter_complex", ";".join(parts), "-map", last,
             "-c:v", "h264_nvenc", "-preset", "p4", "-b:v", "8M",
             "-pix_fmt", "yuv420p", "-an", str(out)]
    _run_ff(args, "拼接（xfade 叠化）")
    return acc


def _build_ambient(segs: list, out: Path) -> Path | None:
    """按镜头顺序把各段原生环境音拼成一条与成片等长的音轨，无音轨段补静音。

    背景：成片拼接一直是 `-an`（视频母版不要音轨），混音只混台词/BGM/贴片音，
    于是 H3、LTX 原生出的雨声、雷声、引擎声在成片里全没了——画面在下雨，声音是干的。
    这里逐段取 a:0，统一到 44100/stereo，`apad`+`atrim` 掐到该段时长后 concat，
    交给混音当一路底噪（台词区间做轻闪避）。全段都没音轨时返回 None，
    行为与老 wan21 无声片完全一致。
    """
    if not any(_has_audio(s["video"]) for s in segs):
        return None
    args = [str(FFMPEG), "-y"]
    chains = []
    for i, s in enumerate(segs):
        dur = max(float(s["dur"] or 0), 0.04)
        if _has_audio(s["video"]):
            args += ["-i", str(s["video"])]
        else:
            # 静图段/转场段：补一段等长静音，否则拼起来会把后面的音轨整体前移
            args += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
        chains.append(f"[{i}:a]aresample=44100,"
                      f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                      f"apad,atrim=0:{dur:.3f},asetpts=PTS-STARTPTS[a{i}]")
    # 【#424】环境音必须跟着画面的叠化一起交叉淡入淡出：以前是 concat（段段硬贴），
    # 画面改成 xfade 后每处叠化会吃掉 ov 秒，音频若还按原时长 concat，18 段能漂 2–4 秒，
    # 海浪拍岸会与画面错开。这里逐对 acrossfade=d=ov，d 与视频 xfade 完全同源。
    last = "[a0]"
    for i in range(1, len(segs)):
        ov = float(segs[i].get("ov") or 0.0)
        ov = max(ov, 0.02)      # acrossfade 不接受 d=0
        chains.append(f"{last}[a{i}]acrossfade=d={ov:.3f}:c1=tri:c2=tri[ax{i}]")
        last = f"[ax{i}]"
    fc = ";".join(chains)
    args += ["-filter_complex", fc, "-map", last,
             "-c:a", "aac", "-b:a", "192k", str(out)]
    _run_ff(args, "拼接原生环境音（随叠化交叉）")
    return out


def _duck_gain_expr(vol: float, duck_db: float, iv: list, ramp: float = 0.10) -> str:
    """台词区间压低增益的 volume 表达式（BGM 与环境音共用）。

    只用 volume 表达式、不引侧链压缩：这条长 filtergraph 上侧链会把底噪压成数字静音。
    """
    level = 10 ** (-duck_db / 20.0)
    parts = []
    for a, b in iv:
        s0 = max(a - ramp, 0.0)
        parts.append(f"min(1,max(0,(t-{s0:.3f})/{ramp}))"
                     f"*min(1,max(0,({b + ramp:.3f}-t)/{ramp}))")
    gain = parts[0]
    for p in parts[1:]:
        gain = f"max({gain},{p})"
    return f"{vol}*(1-{1 - level:.4f}*({gain}))".replace(",", "\\,")


def _subtitle_font_px(w: int, h: int) -> float:
    """字幕字号像素值（横屏贴画高 / 竖屏贴画宽）。"""
    return h * 0.038 if w >= h else w * 0.048


_CJK_RE = re.compile(r"[\u2e80-\u9fff\uff00-\uffef\u3000-\u303f]")


def _char_units(ch: str) -> float:
    """字符宽度估算：CJK 全角 ≈ 1 个字宽，西文 ≈ 0.55。"""
    return 1.0 if _CJK_RE.match(ch) else 0.55


def _split_subtitle_line(text: str, w: int, h: int) -> list[str]:
    """字幕单行硬约束：按成片宽度估算一行容量，超宽的台词切成多段顺序显示。

    容量 = 画面宽的 92% ÷ 字宽；分段优先在标点/空格处断，西文单词不拆字母。
    """
    if not (text or "").strip():
        return [text or ""]
    max_units = max(8.0, (w * 0.92) / _subtitle_font_px(w, h))
    # 切 token：CJK 单字一枚，西文连续串（单词+尾随标点）一枚
    tokens = re.findall(r"[A-Za-z0-9]+[\.,!?'’]*|.", text)
    lines, cur, cur_u = [], "", 0.0
    for tk in tokens:
        u = sum(_char_units(c) for c in tk)
        if cur and cur_u + u > max_units:
            lines.append(cur.strip())
            cur, cur_u = "", 0.0
        cur += tk
        cur_u += u
    if cur.strip():
        lines.append(cur.strip())
    return lines or [text]


def _subtitle_style(w: int, h: int) -> str:
    """按画幅算字幕样式：字号 = 画面高的 ~3.8%（横）/ 宽的 4.8%（竖），底部居中留安全边距。

    ffmpeg 把 SRT 转 ASS 时 PlayRes 固定 384x288，force_style 的 FontSize/MarginV
    都在 288 高的坐标系里，随视频高度线性放大 → 换算 px * 288 / h。
    WrapStyle=2 禁止 libass 自动折行（超宽已在 _split_subtitle_line 里分段）。
    """
    font_px = _subtitle_font_px(w, h)
    if w >= h:                                  # 横屏：字号贴视频高度
        margin_px = h * 0.045                   # 贴底但留出安全区
    else:                                       # 竖屏：位置略抬高避 UI 遮挡
        margin_px = h * 0.085
    font_size = max(8, round(font_px * 288 / h))
    margin_v = max(4, round(margin_px * 288 / h))
    return (f"FontName=Microsoft YaHei,FontSize={font_size},Alignment=2,MarginV={margin_v},"
            "WrapStyle=2,"
            "PrimaryColour=&H00FFFFFF&,OutlineColour=&H000000&,BackColour=&H80000000&,"
            "BorderStyle=1,Outline=1.1,Shadow=0,Spacing=0.4")


def _make_fade_seg(a_video: Path, b_img: str, out_dir: Path, style: str,
                   a_idx: int, b_idx: int) -> Path | None:
    """兜底转场段（方案四）：A 末帧淡出 → B 首帧淡入（黑场/白闪），0.8s NVENC 编码。

    幂等：同边界产物已存在直接复用。失败抛异常由调用方吞掉退化硬切。
    """
    out = out_dir / f"transition_fade_{style}_s{a_idx}_s{b_idx}.mp4"
    # [2026-12-07] 幂等判断不能只看 exists：项目 7 现场留了两个 **0 字节** 的
    # transition_fade_*.mp4（抽帧成功、编码那步没产出帧但 rc=0），拼接时 ffmpeg 报
    # "moov atom not found" 把整集成片炸掉，而报错指向的是转场文件、不是生成环节。
    # 现在"存在且够大"才算可复用，坏文件直接删掉重做。
    if out.exists() and out.stat().st_size > 1024:
        return out
    out.unlink(missing_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    a_png = out_dir / f".tfade_{style}_s{a_idx}_s{b_idx}_a.png"
    _run_ff([str(FFMPEG), "-y", "-sseof", "-0.2", "-i", str(a_video),
             "-frames:v", "1", str(a_png)], "抽A末帧")
    color = "white" if style == "fadewhite" else "black"
    # [2026-12-07] 两路必须先归到同一画布：A 视频可能是旧档出的 480x832，
    # B 首帧是项目画幅 544x960，concat 直接报
    # "Input link in0:v0 parameters (size 480x832) do not match ... (544x960)" 然后写 0 字节。
    # 现在统一按 A 的尺寸 scale+pad（偶数对齐），两段永远同尺寸。
    aw, ah = _video_size(a_video)
    aw = max(2, int(aw) - int(aw) % 2)
    ah = max(2, int(ah) - int(ah) % 2)
    _fit = f"scale={aw}:{ah}:force_original_aspect_ratio=decrease," \
           f"pad={aw}:{ah}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
    _run_ff([str(FFMPEG), "-y",
             "-loop", "1", "-t", "0.4", "-i", str(a_png),
             "-loop", "1", "-t", "0.4", "-i", str(b_img),
             "-filter_complex",
             f"[0:v]{_fit},fade=t=out:st=0.2:d=0.2:color={color}[a];"
             f"[1:v]{_fit},fade=t=in:st=0:d=0.3:color={color}[b];"
             f"[a][b]concat=n=2:v=1:a=0,setsar=1",
             "-r", "16", "-c:v", "h264_nvenc", "-preset", "p4", "-b:v", "8M",
             str(out)], "生成兜底转场段")
    a_png.unlink(missing_ok=True)
    if out.exists() and out.stat().st_size > 1024:
        return out
    out.unlink(missing_ok=True)
    return None


SEG_STILL_DEFAULT = 3.0


def _make_still_seg(frame: Path, dur: float, out: Path, card: bool = False) -> Path | None:
    """首帧 → 静图段（2026-12-06）。

    原来 `export_final` 只收 `video_path` 存在的镜头，**有首帧但还没出视频的镜头被整段丢掉**：
    16 镜只出了 1 条视频时，成片只有 3 秒，成片页时间线明明把"仅首帧"标成黄色。
    现在没视频但有首帧的镜头用首帧编码一段静图（时长取镜头卡 duration），
    宁可画面是静的，也不要在成片里"缺一场"。产物按 mtime 幂等复用。
    """
    try:
        if out.exists() and out.stat().st_mtime >= frame.stat().st_mtime:
            return out
        # 【#297】静图段不再死定格：加缓推/缓拉/左右移（按镜号轮换），
        # 让"没视频的镜"也是动的。失败就退回原来的纯定格，别让整条成片因为
        # 一个滤镜名不存在而挂掉。
        vf = "scale=trunc(iw/2)*2:trunc(ih/2)*2,fps=24,setsar=1"
        # 【#369】集数卡不做缓推：卡面是一行中文，缩放会把字边先糊掉，
        # 而卡本来就该是"钉住的"（和剪辑页 _conform_video(card=True) 口径一致）。
        if not card:
            try:
                from PIL import Image
                from . import edit_motion
                with Image.open(frame) as im:
                    w, h = im.size
                w, h = int(w // 2 * 2), int(h // 2 * 2)
                vf = (edit_motion.still_filter(w, h, 24.0, max(float(dur), 1.0),
                                               zoom=0.10, pan=0.4, mode="in")
                      + ",setsar=1")
            except Exception as e:
                print(f"[#297] 静图运镜不可用，退回定格：{e}", flush=True)
        _run_ff([str(FFMPEG), "-y", "-loop", "1", "-framerate", "24", "-i", str(frame),
                 "-t", f"{max(float(dur), 1.0):.2f}",
                 "-vf", vf,
                 "-c:v", "h264_nvenc", "-preset", "p4", "-b:v", "6M",
                 "-pix_fmt", "yuv420p", str(out)], "生成静图段")
        return out if out.exists() else None
    except Exception as e:      # 静图段失败不该炸整条成片
        print(f"[export_final] 静图段生成失败 {frame.name}: {e}", flush=True)
        return None


def export_final(db, t: TaskRecord, params: dict) -> dict:
    """成片合成：拼接 → 混音 → SRT → NVENC 烧字幕。全同步 ffmpeg，fn 内直接跑。"""
    update_progress(db, t, 0.02, "收集镜头")
    eid, pid = params["episode_id"], params["project_id"]

    # 【#331】剪辑工程版优先：剪辑（edit_render）在配音之后就把"调色/转场/变速/入点效果/
    # BGM/片头卡 + 台词轨 + 烧录字幕"整条渲完了（final_ep{eid}_edit.mp4）。
    # 本函数若再从 shots 硬拼一遍，等于把一份更完整的成片丢掉、产出一条更差的。
    # 所以：有剪辑版 → 直接采用为成片；没有（没跑剪辑/剪辑失败）→ 落回老路径。
    _ed = _proj_dir(pid) / "export" / f"final_ep{eid}_edit.mp4"
    if _ed.is_file() and _ed.stat().st_size > 1024:
        import shutil
        _out = _proj_dir(pid) / "export" / f"final_ep{eid}.mp4"
        update_progress(db, t, 0.5, "采用剪辑工程版成片")
        shutil.copyfile(_ed, _out)
        _dur = _ffprobe_duration(_out)
        _srt = _ed.with_suffix(".srt")
        if not _srt.is_file():
            _srt = _proj_dir(pid) / "export" / f"final_ep{eid}.srt"
        update_progress(db, t, 1.0, f"成片完成 {_dur:.1f}s（剪辑工程版）")
        return {"file": str(_out), "source": "edit", "duration": round(_dur, 2),
                "segments": 0, "skipped": [], "still_segs": 0,
                "inserts": 0, "srt": str(_srt) if _srt.is_file() else ""}

    shots = db.scalars(select(Shot).where(Shot.episode_id == eid)
                       .order_by(Shot.idx)).all()
    export_dir0 = _proj_dir(pid) / "export"       # 静图段/转场段都落这里，收集阶段就要用
    export_dir0.mkdir(parents=True, exist_ok=True)
    segs = []   # {idx, video, dur, lines:[(seq,text)], scene}
    skipped = []
    stills = 0
    for sh in shots:
        # [2026-12-07] 只认「存在且非空」的视频：0 字节的坏产物以前照样进拼接列表，
        # ffmpeg 读到 "moov atom not found" 直接把整条成片导出打挂。
        if sh.video_path and Path(sh.video_path).is_file() and Path(sh.video_path).stat().st_size > 1024:
            segs.append({"idx": sh.idx, "video": Path(sh.video_path),
                         "dur": _ffprobe_duration(Path(sh.video_path)),
                         "scene": sh.scene_name or "",
                         "first_frame": sh.first_frame_path or "",
                         "tin": (getattr(sh, "transition_in", "") or ""),
                         "card": bool(getattr(sh, "card_kind", "")),
                         "card_kind": (getattr(sh, "card_kind", "") or ""),
                         "lines": _dialogue_jobs(sh.dialogue or "")})
        elif sh.first_frame_path and Path(sh.first_frame_path).is_file():
            # 还没出视频但有首帧：补一段静图，保证成片覆盖到这一镜
            dur = max(float(sh.duration or 0) or SEG_STILL_DEFAULT, 1.0)
            # 【#369】卡镜单独一个文件名：旧的无缓推版本按 mtime 幂等会被复用，
            # 换个名字才能保证"改了规则就真的重出一段"。
            _card = bool(getattr(sh, "card_kind", ""))
            still = export_dir0 / f"still_ep{eid}_s{sh.idx}{'_card' if _card else ''}.mp4"
            made = _make_still_seg(Path(sh.first_frame_path), dur, still, card=_card)
            if made:
                segs.append({"idx": sh.idx, "video": made,
                             "dur": _ffprobe_duration(made) or dur,
                             "scene": sh.scene_name or "",
                             "first_frame": sh.first_frame_path,
                             "tin": (getattr(sh, "transition_in", "") or ""),
                             "card": _card,
                             "card_kind": (getattr(sh, "card_kind", "") or ""),
                             "lines": _dialogue_jobs(sh.dialogue or "")})
                stills += 1
            else:
                skipped.append(sh.idx)
        elif (sh.dialogue or "").strip() or sh.video_path:
            skipped.append(sh.idx)
    if not segs:
        raise RuntimeError("本集没有任何可用素材（既没有镜头视频也没有首帧），先去分镜页生成首帧或视频")
    # 【#426】钩子镜先行：片头集数卡从第 1 位挪到「第 1 个正片段」之后。
    # 附件《28 天流程》要求前 3 秒抓人，而集数卡占了最贵的三秒。配音/字幕落点
    # 是按 segs 顺序累加出来的，所以顺序一改，音轨与字幕自动跟着后移。
    if len(segs) > 2 and segs[0].get("card_kind") == "open":
        _ni = next((i for i, s in enumerate(segs[1:], 1) if not s.get("card")), None)
        if _ni:
            segs.insert(_ni, segs.pop(0))
            print(f"[#426] 钩子镜先行：片头卡移到第 {_ni + 1} 位", flush=True)
    total_dur = sum(s["dur"] for s in segs)

    # 转场插入（方案二/四）：场景切换边界优先用已生成的双帧转场镜；
    # 没有转场镜且项目配了兜底转场（fadeblack/fadewhite）→ 用 A 末帧淡出+B 首帧淡入
    # 生成插入段（0.8s，NVENC 编码）。插入段无台词无字幕，时长计入游标，配音起点自动后移。
    from .shot_service import transition_clip_path
    proj = db.get(Project, pid)
    fx = (getattr(proj, "transition_fx", "") or "").strip().lower() if proj else ""
    inserts = 0
    i = 0
    while i < len(segs) - 1:
        a, b = segs[i], segs[i + 1]
        same_scene = (a["scene"] or "") == (b["scene"] or "")
        # 转场镜优先：同场景边界也可能有（#136 scope=all 补的软衔接），
        # 只要产物存在就插进去——存在即表示是显式要的过渡件。
        bridge = transition_clip_path(pid, a["idx"], b["idx"])
        if bridge.exists() and bridge.stat().st_size <= 1024:
            bridge.unlink(missing_ok=True)   # 坏的转场件直接清掉，别让它拖垮整条成片
        if bridge.exists():
            segs.insert(i + 1, {"idx": a["idx"], "video": bridge,
                                "dur": _ffprobe_duration(bridge) or 1.0,
                                "scene": "", "first_frame": "", "lines": []})
            inserts += 1
            i += 2   # 跳过刚插入的转场段（A→转场段→B）：转场段 scene="" 会被误判成新边界造成死循环
            continue
        if same_scene:
            i += 1
            continue
        if fx in ("fadeblack", "fadewhite") and b.get("first_frame"):
            try:
                seg = _make_fade_seg(a["video"], b["first_frame"], export_dir0,
                                     fx, a["idx"], b["idx"])
                if seg:
                    segs.insert(i + 1, {"idx": a["idx"], "video": seg,
                                        "dur": _ffprobe_duration(seg) or 0.8,
                                        "scene": "", "first_frame": "", "lines": []})
                    inserts += 1
                    i += 2   # 同上：跳过插入段，防重复插入死循环
                    continue
            except Exception:
                pass   # 兜底段生成失败不阻塞成片，退化为硬切
        i += 1
    if inserts:
        update_progress(db, t, 0.06, f"插入转场段 {inserts} 处")

    # [2026-12-07] 拼接前统一体检：空文件/不存在的段一律剔除。
    # 现场教训——两个 0 字节 transition_fade_*.mp4 混进 29 段里，ffmpeg 直接
    # "moov atom not found" 退出，报错里只提转场文件名，很难定位到"生成环节没产出"。
    dead = [s for s in segs
            if not s["video"].is_file() or s["video"].stat().st_size <= 1024]
    if dead:
        segs = [s for s in segs if s not in dead]
        skipped.extend(f"坏段s{s['idx']}" for s in dead)
        if not segs:
            raise RuntimeError("拼接素材全是空文件，重新生成视频后再导出")

    export_dir = _proj_dir(pid) / "export"
    novoice = export_dir / f"final_ep{eid}_mute.mp4"
    final = export_dir / f"final_ep{eid}.mp4"
    srt_path = export_dir / f"final_ep{eid}.srt"
    # 【#319 定档】烧录字幕的唯一来源是 TTS 合成时间戳（本函数按台词轨算出这些行列），
    # 识别字幕 `*_asr.srt` 只作"外录音轨 / 校对"用，任何情况下都不参与烧录——
    # 两边混用会让同一集出现"字幕比声音早 2.7 秒"这种整体错位。

    # 1) 拼接（#424）：每处边界按 transition_in 定叠化，统一 xfade 链重编码一次。
    #    以前这里三个分支（混合参数 concat filter / 含转场段 copy / 无损 copy）全是硬切，
    #    "每一镜都脱节、像翻幻灯片"就是这条路径造成的：拆解明明写了 match_cut / light_flash /
    #    dissolve，成片却一个都没用上。叠化失败时退回硬切，保证一定有可用产物。
    _plan_transitions(segs)
    _ov_sum = sum(float(s.get("ov") or 0) for s in segs)
    update_progress(db, t, 0.1,
                    f"拼接 {len(segs)} 段（{len(segs) - 1} 处叠化，共 {_ov_sum:.2f}s）")
    lst = export_dir / "concat_list.txt"
    lst.write_text("".join(f"file '{s['video'].as_posix()}'\n" for s in segs),
                   encoding="utf-8")
    try:
        total_dur = _xfade_concat(segs, novoice) or total_dur
    except Exception as e:
        print(f"[export_final] 叠化拼接失败，退回硬切 concat：{e}", flush=True)
        for s in segs:
            s["ov"] = 0.0
        mixed_params = not _segments_uniform(segs)
        if mixed_params:
            # 【#204h】基准画幅取**面积最大**的段，不再取首段：短镜头现在会落到 LTX
            # 448×768，若它刚好排在第一位，整片会被压到 448 宽（H3 的 544×960 全白瞎）。
            probes = [_video_probe(s["video"]) for s in segs]
            base = max(probes, key=lambda p: (p["w"] or 0) * (p["h"] or 0))
            base_w, base_h = base["w"] or 544, base["h"] or 960
            base_fps = _video_probe(segs[0]["video"])["fps"] or 24.0
            chains = []
            for i, s in enumerate(segs):
                chains.append(
                    f"[{i}:v]scale={base_w}:{base_h}:force_original_aspect_ratio=increase,"
                    f"crop={base_w}:{base_h},setsar=1,"
                    f"fps={base_fps},format=yuv420p[v{i}]")
            fc = ";".join(chains) + ";" + \
                "".join(f"[v{i}]" for i in range(len(segs))) + \
                f"concat=n={len(segs)}:v=1:a=0[vout]"
            _run_ff([str(FFMPEG), "-y"] +
                    [x for s in segs for x in ("-i", str(s["video"]))] +
                    ["-filter_complex", fc, "-map", "[vout]",
                     "-c:v", "h264_nvenc", "-preset", "p4", "-b:v", "8M",
                     "-pix_fmt", "yuv420p", "-an", str(novoice)], "拼接（混合参数，concat filter）")
        elif inserts:
            _run_ff([str(FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                     "-c:v", "h264_nvenc", "-preset", "p4", "-b:v", "8M",
                     "-pix_fmt", "yuv420p", "-an", str(novoice)], "拼接（含转场段）")
        else:
            _run_ff([str(FFMPEG), "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                     "-c", "copy", "-an", str(novoice)], "无损拼接")
        total_dur = _ffprobe_duration(novoice) or total_dur
    total_dur = _ffprobe_duration(novoice) or total_dur
    sub_w, sub_h = _video_size(novoice)   # 字幕单行容量基准（成片实际分辨率）

    # 2) 台词音频 + SRT：按镜头起点 adelay 混入；镜内多行平分时长
    # 配音文件必须已由「生成台词配音」产出（音色已锁死校验过），缺失直接报错而不是自动兜底
    update_progress(db, t, 0.35, "混入台词配音")
    audio_dir = _proj_dir(pid) / "audio"
    missing_audio = [f"s{s['idx']}#vo{j}" for s in segs for j in range(len(s["lines"]))
                     if not (audio_dir / f"p{pid}_e{eid}_s{s['idx']}_vo{j}.mp3").exists()]
    if missing_audio:
        raise RuntimeError("缺少配音文件（先点「生成台词配音」）：" + "、".join(missing_audio[:8]))
    filters, mix_inputs, cursor, srt_rows, n = [], [], 0.0, [], 0
    fx_labels: list[str] = []
    duck_iv: list[tuple[float, float]] = []   # 台词时间区间（供 BGM 闪避用）
    bgm_on = False
    shot_starts: list[float] = []
    for s in segs:
        shot_starts.append(cursor)
        shot_end = cursor + max(s["dur"] - float(s.get("ov") or 0), 0.04)
        # 【#424】J-cut（声音先行）：除第一段外，台词起点提前 0.22s——上一镜的画面还没走完，
        # 下一镜的声音已经进来，观众被声音带着跨过切点，这是"切换不突兀"最便宜的一招
        # （剪过片的人叫 J-cut；单纯靠叠化反而会显得黏）。字幕与 ducking 区间同源跟随。
        _jcut = 0.22 if shot_starts[-1] > 0.01 else 0.0
        cur_line = cursor + max(0.15 - _jcut, 0.0)
        for j, (who, tone, text) in enumerate(s["lines"]):
            mp3 = audio_dir / f"p{pid}_e{eid}_s{s['idx']}_vo{j}.mp3"
            adur = _ffprobe_duration(mp3) or 2.0
            # 行开始按实际音频时长顺序排布（不再是镜内平分），越过镜尾则贴到镜尾
            start = max(min(cur_line, max(cursor, shot_end - adur)), 0.0)
            remain = max(shot_end - start, 0.5)
            # 【#328】这里以前写的是 atrim=0:remain —— 先 adelay 再按"镜内可用时长"
            # 从 0 开始截。镜头起点在 0.15s 之后的台词，adelay 出来的前 N 秒是静音，
            # 于是被截掉的正好是台词本身：整片只剩前几秒有声音（实测 103s 成片
            # 混完只有 4.79s 音轨）。正确做法是截到「起点+本行时长」。
            filters.append(
                f"[{len(mix_inputs) + 1}:a]aresample=44100,"
                f"aformat=channel_layouts=stereo,"
                f"adelay={int(start * 1000)}|{int(start * 1000)},"
                f"atrim=0:{start + adur:.3f},asetpts=PTS-STARTPTS[a{n}]")
            mix_inputs.append(f"[a{n}]")
            n += 1
            # 字幕只放台词本身，不带说话人名（说话人由配音音色区分）；
            # 单行硬约束：超宽台词按段长加权切成多段顺序显示（各段区间不重叠）
            chunks = _split_subtitle_line(text, sub_w, sub_h)
            span = min(start + adur, shot_end) - start
            if len(chunks) == 1:
                srt_rows.append((start, start + span, text))
            else:
                weights = [sum(_char_units(c) for c in ch) for ch in chunks]
                total_w = sum(weights) or 1
                cur = start
                for k, ch in enumerate(chunks):
                    end_k = start + span if k == len(chunks) - 1 \
                        else cur + span * weights[k] / total_w
                    srt_rows.append((cur, end_k, ch))
                    cur = end_k
            cur_line = start + adur + 0.35   # 行间 0.35s 呼吸间隔
            duck_iv.append((start, min(start + adur, shot_end)))
        # 【#424】叠化吃掉的时长必须从时间轴里扣：配音 adelay、字幕区间、SRT 全部按
        # 这个 cursor 算，若还按原 dur 累加，18 段后会整体错位 2–4 秒（字幕比声音早/晚）。
        cursor += max(s["dur"] - float(s.get("ov") or 0), 0.04)

    # 分轨：BGM 铺底（整集循环 + 首尾淡入淡出）+ 每镜动作音/环境音（贴镜头起点）。
    # 台词轨是上面 n 条 adelay 输入；这里追加的输入排在它们之后，索引按顺序算。
    vo_paths = _collect_vo_audio(segs, pid, eid, audio_dir)
    inputs: list[dict] = [{"path": p} for p in vo_paths]
    try:
        from ..audio_mix import load as _load_mix
        from .. import sfx_library as _sfx
        mixcfg = _load_mix(pid, eid)
    except Exception as e:
        # 分轨配置读不出来不该让整条成片链路失败，但必须留痕（否则用户以为挂了 BGM 却没混进去）
        print(f"[export_final] 音频分轨配置读取失败（{e}），本集按纯台词轨合成", flush=True)
        mixcfg, _sfx = {"bgm": {}, "shots": {}}, None

    # 台词闪避（ducking）：BGM 在台词区间内按增益曲线压低（区间由上面排布台词时收集，
    # 只用 volume 表达式，不引侧链第二路——侧链压缩在这条长 filtergraph 上会把 BGM 压成数字静音）。
    duck = (mixcfg.get("duck") or {}) if isinstance(mixcfg, dict) else {}
    try:
        duck_amt = max(0.0, min(float(12.0 if duck.get("amount_db") is None else duck.get("amount_db")), 30.0))
    except (TypeError, ValueError):
        duck_amt = 12.0
    duck_on = bool(duck.get("enabled")) and n > 0 and bool(duck_iv)
    duck_note = ""

    bgm = (mixcfg.get("bgm") or {}) if isinstance(mixcfg, dict) else {}
    bgm_path = _sfx.resolve(bgm.get("ref")) if (_sfx and bgm.get("ref")) else None
    if bgm_path:
        idx = len(inputs) + 1
        inputs.append({"path": bgm_path, "loop": True})
        vol = float(bgm.get("volume") or 0.22)
        fi = max(min(float(bgm.get("fade_in") or 0.8), total_dur), 0.0)
        fo = max(min(float(bgm.get("fade_out") or 2.0), total_dur), 0.0)
        vol_arg = f"{vol}"
        if duck_on:
            vol_arg = f"{_duck_gain_expr(vol, duck_amt, duck_iv)}:eval=frame"
            duck_note = f" + BGM（台词闪避 -{duck_amt:.0f}dB）"
        filters.append(
            f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume={vol_arg},"
            f"atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d={fi},afade=t=out:st={max(total_dur - fo, 0):.3f}:d={fo}[bgmraw]")
        bgm_on = True

    # 原生环境音：H3/LTX 生成时自带的雨声、雷声、引擎声，之前被拼接的 -an 整条丢掉。
    # 现在拼成一条与成片等长的音轨当底噪，台词区间轻闪避（默认 -6dB，比 BGM 的 -12dB 轻，
    # 环境音是氛围不是干扰，压太狠雨天就变棚内了）。
    amb_cfg = (mixcfg.get("ambient") or {}) if isinstance(mixcfg, dict) else {}
    amb_on = bool(amb_cfg.get("enabled", True))
    amb_label = None
    amb_note = ""
    if amb_on:
        amb_path = _build_ambient(segs, export_dir / f"final_ep{eid}_ambient.m4a")
        if amb_path:
            idx = len(inputs) + 1
            inputs.append({"path": amb_path})
            vol = float(amb_cfg.get("volume") or 0.55)
            try:
                # #269：原 0.6/-6dB 实测台词只领先 3dB（糊在一起），改 0.55/-8dB
                amb_duck = float(8.0 if amb_cfg.get("duck_db") is None else amb_cfg.get("duck_db"))
            except (TypeError, ValueError):
                amb_duck = 8.0
            amb_duck = max(0.0, min(amb_duck, 24.0))
            vol_arg = f"{vol}"
            if n > 0 and duck_iv and amb_duck > 0:
                vol_arg = f"{_duck_gain_expr(vol, amb_duck, duck_iv)}:eval=frame"
                amb_note = f"（台词期间 -{amb_duck:.0f}dB）"
            filters.append(
                f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume={vol_arg},"
                f"apad,atrim=0:{total_dur:.3f},asetpts=PTS-STARTPTS[ambraw]")
            amb_label = "[ambraw]"
        else:
            print("[export_final] 本集各镜都没有原生音轨，跳过环境音混入", flush=True)

    if _sfx:
        for k, (s, st) in enumerate(zip(segs, shot_starts)):
            item = (mixcfg.get("shots") or {}).get(str(s["idx"])) or {}
            p = _sfx.resolve(item.get("ref")) if item.get("ref") else None
            if not p:
                continue
            idx = len(inputs) + 1
            inputs.append({"path": p})
            vol = float(item.get("volume") or 0.6)
            off = max(float(item.get("offset") or 0), 0.0)
            start = st + off
            name = f"fx{k}"
            filters.append(
                f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume={vol},"
                f"adelay={int(start * 1000)}|{int(start * 1000)},"
                f"atrim=0:{start + s['dur']:.3f},asetpts=PTS-STARTPTS[{name}]")
            fx_labels.append(f"[{name}]")

    vo_labels = [f"[a{i}]" for i in range(n)]
    mix_inputs = (vo_labels + (["[bgmraw]"] if bgm_on else [])
                  + ([amb_label] if amb_label else []) + fx_labels)
    mix_note = (duck_note if (duck_on and bgm_on) else (" + BGM" if bgm_on else ""))
    if amb_label:
        mix_note += " + 环境音" + amb_note

    if len(mix_inputs) == 1:
        # amix 至少要两路输入：只剩 BGM（或只剩一条台词）时先 asplit 成两路，否则 ffmpeg 报错
        filters.append(f"{mix_inputs[0]}asplit=2[mixA][mixB]")
        mix_inputs = ["[mixA]", "[mixB]"]

    if mix_inputs:
        head = ";".join(filters)
        # 【#328】混音结果掐到成片总长：amix 取最长输入，台词行贴镜尾时可能多出零点几秒，
        # 容器时长会被音频撑长，跟画面最后一帧对不齐（剪辑软件里表现为尾巴黑帧）。
        fc = (head + ";" if head else "") + "".join(mix_inputs) + \
             f"amix=inputs={len(mix_inputs)}:duration=longest:normalize=0[mixraw];" \
             f"[mixraw]atrim=0:{total_dur:.3f}[mixout]"
        mixed = export_dir / f"final_ep{eid}_mix.mp4"
        cmd = [str(FFMPEG), "-y", "-i", str(novoice)]
        for it in inputs:
            if it.get("loop"):
                cmd += ["-stream_loop", "-1"]
            cmd += ["-i", str(it["path"])]
        cmd += ["-filter_complex", fc, "-map", "0:v", "-map", "[mixout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(mixed)]
        _run_ff(cmd, "音频分轨混音（台词" + mix_note +
                (f" + {len(fx_labels)} 条贴片音" if fx_labels else "") + "）")
    else:
        mixed = novoice

    # 3) SRT
    update_progress(db, t, 0.7, f"写字幕 SRT（{len(srt_rows)} 行）")
    srt_path.write_text("".join(
        f"{i + 1}\n{_srt_ts(a)} --> {_srt_ts(b)}\n{text}\n\n"
        for i, (a, b, text) in enumerate(srt_rows)), encoding="utf-8")

    # 4) 烧字幕：NVENC 硬编重编码（无 libx264 的替代）；无台词时只拼不烧。
    #    字号/边距按成片分辨率自适应，底部居中（横竖屏各自基准，见 _subtitle_style）
    if srt_rows:
        update_progress(db, t, 0.85, "烧录字幕（h264_nvenc）")
        sub_arg = str(srt_path).replace("\\", "/").replace(":", "\\:")
        w, h = _video_size(mixed)
        style = _subtitle_style(w, h)
        _run_ff(
            [str(FFMPEG), "-y", "-i", str(mixed), "-vf",
             f"subtitles='{sub_arg}':force_style='{style}'", "-c:v", "h264_nvenc",
             "-preset", "p4", "-cq", "23", "-c:a", "copy", str(final)],
            "烧录字幕")
    else:
        final.write_bytes(mixed.read_bytes())

    # 【#297】不许静默：定格兜底多的时候必须让人一眼看到，而不是"成片完成"了事。
    _note = f"（{stills} 镜为静图运镜兜底，没视频）" if stills else ""
    update_progress(db, t, 1.0, f"成片完成 {_ffprobe_duration(final):.1f}s{_note}")
    return {"file": str(final), "srt": str(srt_path), "segments": len(segs),
            "stills": stills, "subtitles": len(srt_rows), "skipped_shots": skipped,
            "duration": round(_ffprobe_duration(final), 2),
            "motion": {"video": len(segs) - stills, "still_kenburns": stills}}


def _collect_vo_audio(segs, pid, eid, audio_dir):
    out = []
    for s in segs:
        for j in range(len(s["lines"])):
            out.append(audio_dir / f"p{pid}_e{eid}_s{s['idx']}_vo{j}.mp3")
    return out
