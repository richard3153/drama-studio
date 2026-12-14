"""本地音色库（Local Voice Library）。

把公开试听样本（积木全景音色库 voice.jimu.chat，1248 款真实录音）抓成本地参考音频库：
- `data/voice_library/index.json`：元数据（名称 / 编号 / 性别 / 分类 / 情绪 / 标签 / relPath）
- `data/voice_library/media/*.wav|*.mp3`：原声样本（约 1GB，不进 git）
- 抓取脚本：`tools/fetch_jimu_library.py`

用途：本地 zero-shot TTS（GPT-SoVITS / CosyVoice 等）需要「参考音频」，这份库就是候选池。
面板「后台配置 → 音色源 → 本地音色库」分页浏览、播放原声、把挑中的加入配音清单
（加入时 voice 填参考音频的绝对路径，provider=local）。
"""
from __future__ import annotations

import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
LIB = DATA_DIR / "voice_library"
INDEX = LIB / "index.json"
MEDIA = LIB / "media"

GENDER_MAP = {"male": "m", "female": "f"}   # elder / child 性别不确定 → 空（配音不做性别强判）

_cache: dict = {"mtime": 0.0, "rows": []}

# ---------- 派生分类（facet）----------
# 索引里只有名称/标签/性别/分类/情绪，方言、年龄、职业、使用场景这四层是按词表推出来的：
# 只做"能确定才标"，推不出来就留空（前端显示"未标注"），不硬凑。
_AGE_WORDS = [
    ("child", ("儿童", "小孩", "宝宝", "童声", "佩奇", "喜羊羊", "可莉", "正太",
               "萝莉", "5岁", "6岁", "7岁", "8岁", "9岁", "10岁", "11岁", "12岁")),
    ("teen", ("少年", "少女", "学姐", "学长", "13岁", "14岁", "15岁", "16岁", "17岁", "18岁")),
    ("senior", ("老年", "长者", "老妇", "老汉", "奶奶", "爷爷", "大爷", "老太", "中老年",
                "花甲", "古稀", "60岁", "70岁")),
    ("middle", ("中年", "壮年", "主妇", "35岁", "40岁", "45岁", "50岁")),
    ("young", ("青年", "年轻", "小姐姐", "男友", "女友", "男青年", "女青年", "元气")),
]
_AGE_NAMES = [("child", "儿童"), ("teen", "少年"), ("young", "青年"), ("adult", "成年"),
              ("middle", "中年"), ("senior", "老年")]

# genderName 是源站受控字段（只有 7 个取值），比"名称里出现某词"可靠得多，优先采用。
# 注意：男声/女声只说性别不说年龄 → 不给年龄（仍算未标注，不硬凑）。
_GENDER_AGE = {
    "少年儿童": "child", "少年男声": "teen", "少年女声": "teen",
    "青年男声": "young", "青年女声": "young",
    "成熟男声": "adult", "成熟女声": "adult",
    "质感长者": "senior", "老年男声": "senior", "老年女声": "senior",
}

# 国际音色的具体语种（tags 里几乎逐条写明，可直接当一层筛选用）
_LANG_TAGS = ("英语", "西班牙语", "阿拉伯语", "法语", "德语", "泰米尔语", "荷兰语", "葡萄牙语",
              "孟加拉语", "意大利语", "斯瓦希里语", "乌尔都语", "韩语", "南非荷兰语",
              "阿尔巴尼亚语", "阿姆哈拉语", "阿塞拜疆语", "波斯尼亚语", "保加利亚语",
              "缅甸语", "加泰罗尼亚语", "克罗地亚语", "捷克语", "丹麦语", "爱沙尼亚语",
              "菲律宾语", "芬兰语", "加利西亚语", "格鲁吉亚语", "希腊语", "古吉拉特语",
              "希伯来语", "印地语", "匈牙利语", "冰岛语", "爱尔兰语", "日语", "爪哇语",
              "卡纳达语", "哈萨克语", "高棉语", "老挝语", "拉脱维亚语", "立陶宛语",
              "马其顿语", "马来语", "蒙古语", "尼泊尔语", "挪威语", "波兰语", "罗马尼亚语",
              "俄语", "塞尔维亚语", "僧伽罗语", "斯洛伐克语", "斯洛文尼亚语", "瑞典语",
              "泰语", "土耳其语", "乌克兰语", "越南语", "印尼语", "藏语", "维吾尔语")

_DIALECT_WORDS = [
    ("粤语", ("粤语", "广东话", "广州话")),
    ("东北话", ("东北",)),
    ("四川话", ("四川", "川话", "成都")),
    ("重庆话", ("重庆", "渝")),
    ("上海话", ("上海", "沪语")),
    ("天津话", ("天津",)),
    ("山东话", ("山东",)),
    ("河南话", ("河南",)),
    ("湖南话", ("湖南", "福南", "长沙")),
    ("陕西话", ("陕西", "陕普", "西安")),
    ("潮汕话", ("潮汕",)),
    ("台湾腔", ("台湾", "台普")),
    ("广西话", ("广西",)),
    ("江浙话", ("江浙", "苏州", "杭州", "温州", "宁波")),
]
_FOREIGN_WORDS = ("英语", "日语", "韩语", "西班牙语", "法语", "德语", "俄语", "葡萄牙语",
                  "意大利语", "阿拉伯语", "印地语", "泰语", "越南语", "土耳其语", "荷兰语",
                  "波兰语", "瑞典语", "挪威语", "丹麦语", "芬兰语", "希腊语", "希伯来语",
                  "印尼语", "马来语", "菲律宾语", "泰米尔语", "孟加拉语", "乌尔都语",
                  "斯瓦希里语", "阿姆哈拉语", "缅甸语", "国际音色")

_JOB_WORDS = [
    ("商贩叫卖", ("叫卖", "商贩", "摊贩", "卖货")),
    ("军警", ("军士", "军人", "士兵", "将军", "警察", "警探", "警员", "特警", "老兵")),
    ("宫廷古装", ("皇帝", "帝王", "太监", "公公", "娘娘", "公主", "太子", "贵妃",
                  "王爷", "皇后", "丞相", "格格")),
    ("武侠仙侠", ("侠", "掌门", "师叔", "师尊", "剑仙", "仙尊", "尊者", "道长", "修士")),
    ("商界职场", ("总裁", "霸总", "高管", "董事", "老板", "经理", "秘书", "职场")),
    ("教师", ("老师", "教师", "讲师", "教授", "课件")),
    ("主播口播", ("主播", "口播", "带货", "博主", "vlog", "Vlog")),
    ("解说播音", ("解说", "旁白", "主持", "播音", "新闻", "播报", "CCTV", "联播")),
    ("农民乡土", ("农民", "乡村", "乡土", "庄稼", "村长")),
    ("医护", ("医生", "护士", "病人", "患者", "大夫")),
    ("学生青年", ("学生", "同学", "校园", "社团")),
    ("市井江湖", ("流氓", "地痞", "痞子", "混混", "江湖", "大佬", "少爷", "公子")),
    ("客服", ("客服", "接线", "话务")),
]

_SCENE_WORDS = {
    "口播带货": ("自媒体口播",),
    "影视角色": ("角色配音",),
    "旁白宣传": ("解说旁白", "商业影视", "宣传片", "专题片"),
    "有声书": ("有声故事", "有声书", "故事讲述"),
    "新闻播报": ("新闻", "CCTV", "联播", "播报"),
    "教学课件": ("教学", "课程", "课件", "讲课"),
    "客服播报": ("客服", "接线", "话务"),
}
_SCENE_NAMES = ["口播带货", "影视角色", "旁白宣传", "有声书", "新闻播报",
                "教学课件", "客服播报"]


def _derive(name: str, gender_name: str, category: str, tags: list, emotion_name: str,
            filename: str = "", sample_text: str = "") -> dict:
    """按词表推派生分类；推不出来留空，不做猜测性硬标。

    取值优先级：genderName（源站受控字段）> 名称/文件名词表 > 空。
    """
    text = " ".join([name or "", gender_name or "", filename or "",
                     " ".join(str(t) for t in (tags or []))])
    low = text.lower()

    # 年龄：受控字段 genderName 为主，但名称里更细的写法（中年/少年/老年）不被它盖掉，
    # 只有在两者互相矛盾时才信受控字段（如 "青年女声" 碰上名称里的 "儿童/萝莉"）。
    age = _GENDER_AGE.get((gender_name or "").strip(), "")
    by_name = ""
    for key, words in _AGE_WORDS:
        if any(w.lower() in low for w in words):
            by_name = key
            break
    if by_name:
        _COARSE = {"young", "adult"}                     # 受控字段只粗到"青年/成年"
        _FITS = {("teen", "young"), ("middle", "adult")}  # 细粒度与粗粒度相容的组合
        if not age or (by_name not in _COARSE and (by_name, age) in _FITS):
            age = by_name

    dialect = ""
    for dname, words in _DIALECT_WORDS:
        if any(w in text for w in words):
            dialect = dname
            break
    if category == "dialect" and not dialect:
        dialect = "其他方言"

    lang_name = next((L for L in _LANG_TAGS if L in " ".join(str(t) for t in (tags or []))
                      or L in (name or "")), "")

    if category == "international" or lang_name or any(w in text for w in _FOREIGN_WORDS):
        lang = "foreign"
    elif dialect:
        lang = "dialect"
    elif category in ("chinese", "character", "narration", "popular", "clone"):
        lang = "std"
    else:
        lang = ""

    job = ""
    for jname, words in _JOB_WORDS:
        if any(w.lower() in low for w in words):
            job = jname
            break
    if not job and category == "character":
        job = "虚构角色"
    if not job and category == "narration":
        job = "解说播音"

    scenes = [s for s, words in _SCENE_WORDS.items()
              if any(w in text for w in words)]

    return {"age": age, "lang": lang, "langName": lang_name, "dialect": dialect,
            "job": job, "scenes": scenes, "tone": emotion_name or ""}


def rows() -> list[dict]:
    """索引行（带下载状态），按文件 mtime 缓存。"""
    if not INDEX.exists():
        return []
    mtime = INDEX.stat().st_mtime
    if _cache["rows"] and _cache["mtime"] == mtime:
        return _cache["rows"]
    try:
        raw = json.loads(INDEX.read_text(encoding="utf-8"))
    except Exception:
        return []
    out = []
    for it in raw if isinstance(raw, list) else []:
        rel = it.get("relPath") or ""
        fname = Path(rel).name
        p = MEDIA / fname
        row = {
            "code": it.get("code") or "",
            "name": it.get("name") or "",
            "gender": GENDER_MAP.get(it.get("gender") or "", ""),
            "genderName": it.get("genderName") or "",
            "category": it.get("category") or "",
            "categoryName": it.get("categoryName") or "",
            "emotionName": it.get("emotionName") or "",
            "tags": it.get("tags") or [],
            "sampleText": it.get("sampleText") or "",
            "file": fname,
            "ext": p.suffix.lower(),
            "size": p.stat().st_size if p.exists() else 0,
            "downloaded": p.exists() and p.stat().st_size > 1024,
        }
        row.update(_derive(row["name"], row["genderName"], row["category"],
                           row["tags"], row["emotionName"],
                           filename=fname, sample_text=row["sampleText"]))
        out.append(row)
    _cache.update(mtime=mtime, rows=out)
    return out


def stats() -> dict:
    rs = rows()
    cats: dict = {}
    for r in rs:
        k = r["category"] or "other"
        c = cats.setdefault(k, {"key": k, "name": r["categoryName"] or k,
                                "count": 0, "downloaded": 0})
        c["count"] += 1
        c["downloaded"] += 1 if r["downloaded"] else 0
    return {
        "total": len(rs),
        "downloaded": sum(1 for r in rs if r["downloaded"]),
        "bytes": sum(r["size"] for r in rs),
        "categories": list(cats.values()),
        "file": str(INDEX),
    }


def _facet_list(base: list[dict], getter, names: dict | None = None,
                extra: list[tuple[str, str]] | None = None) -> list[dict]:
    """按取值统计数量，按数量降序；names 给中文显示名，extra 补固定候选（如"未标注"）。"""
    counts: dict = {}
    for r in base:
        v = getter(r)
        if isinstance(v, list):
            for x in v:
                counts[x] = counts.get(x, 0) + 1
        else:
            counts[v or "none"] = counts.get(v or "none", 0) + 1
    out = [{"key": k, "name": (names or {}).get(k, k), "count": c}
           for k, c in sorted(counts.items(), key=lambda kv: -kv[1])]
    return out


def facets(base: list[dict]) -> dict:
    """筛选项 + 情绪 + 方言细目 + 语种细目，计数以关键词筛过的集合为基准。"""
    return {
        "age": _facet_list(base, lambda r: r["age"],
                           dict(_AGE_NAMES, none="未标注")),
        "lang": _facet_list(base, lambda r: r["lang"], {"std": "普通话", "dialect": "方言",
                                                        "foreign": "外语", "none": "未标注"}),
        "langName": _facet_list([r for r in base if r["langName"]], lambda r: r["langName"]),
        "dialect": _facet_list([r for r in base if r["dialect"]], lambda r: r["dialect"]),
        "job": _facet_list(base, lambda r: r["job"], {"none": "未标注"}),
        "scene": _facet_list([r for r in base if r["scenes"]], lambda r: r["scenes"]),
        "tone": _facet_list(base, lambda r: r["tone"]),
    }


AGE_CN = dict(_AGE_NAMES)


def query(q: str = "", gender: str = "", category: str = "",
          page: int = 1, size: int = 20, age: str = "", lang: str = "",
          job: str = "", scene: str = "", tone: str = "", lang_name: str = "") -> dict:
    rs = rows()
    q = (q or "").strip().lower()
    if q:
        # 搜索覆盖派生层：输"东北""太监""老年""口播""英语"都能命中，不必只靠原名
        def hay(r):
            return " ".join([r["name"], r["code"], r["categoryName"], r["genderName"],
                             r["job"], r["dialect"], r["langName"], AGE_CN.get(r["age"], ""),
                             r["tone"], " ".join(r["scenes"]),
                             " ".join(str(t) for t in r["tags"]),
                             r["sampleText"]]).lower()
        rs = [r for r in rs if q in hay(r)]
    base = rs                      # 下拉计数用 q 筛过的集合，选了其他层也不会把候选清空
    fac = facets(base)
    if gender:
        rs = [r for r in rs if r["gender"] == gender]
    if category:
        rs = [r for r in rs if r["category"] == category or r["categoryName"] == category]
    if age:
        rs = [r for r in rs if (not r["age"] if age == "none" else r["age"] == age)]
    if lang:
        if lang.startswith("d:"):
            rs = [r for r in rs if r["dialect"] == lang[2:]]
        else:
            rs = [r for r in rs if r["lang"] == lang]
    if lang_name:
        rs = [r for r in rs if r["langName"] == lang_name]
    if job:
        rs = [r for r in rs if (not r["job"] if job == "none" else r["job"] == job)]
    if scene:
        rs = [r for r in rs if scene in r["scenes"]]
    if tone:
        rs = [r for r in rs if r["tone"] == tone]
    total = len(rs)
    size = max(1, min(100, int(size or 20)))
    pages = max(1, (total + size - 1) // size)
    page = max(1, min(pages, int(page or 1)))
    start = (page - 1) * size
    return {"total": total, "page": page, "pages": pages, "size": size,
            "stats": stats(), "facets": fac, "items": rs[start:start + size]}


def find(code: str) -> dict | None:
    code = (code or "").strip().upper()
    return next((r for r in rows() if r["code"].upper() == code), None)


def audio_path(code: str) -> Path | None:
    r = find(code)
    if not r or not r["downloaded"]:
        return None
    return MEDIA / r["file"]


def add_to_sources(code: str, group: str | None = None) -> dict:
    """把库里的一条加入配音清单（provider=local，voice=参考音频绝对路径）。"""
    from . import voice_sources
    r = find(code)
    if not r:
        raise ValueError(f"音色库中没有编号 {code}")
    if not r["downloaded"]:
        raise ValueError(f"{r['code']} 的音频还没下载完（{r['file']}）")
    path = MEDIA / r["file"]
    label = f"{r['name'] or r['code']}（{r['code']}）"
    grp = group or f"积木音色库 · {r['categoryName'] or '未分类'}"
    voice_sources.add_item(grp, label, str(path), r["gender"], provider="local")
    return voice_sources.public()


def add_batch(codes: list[str]) -> dict:
    """批量加入（前端「批量加入本页」用）：逐条加，重复/缺失不阻塞，返回统计与失败原因。"""
    return _add_many([c for c in (codes or []) if c], limit=200)


def add_category(category: str, gender: str = "") -> dict:
    """按分类整批写入：把该分类下已下载的全部条目一次加入配音清单。

    分类可传 key（chinese/popular/...）或中文名（中文真人感/...）。
    """
    cat = (category or "").strip()
    if not cat:
        raise ValueError("分类不能为空")
    rs = [r for r in rows()
          if (r["category"] == cat or r["categoryName"] == cat)
          and (not gender or r["gender"] == gender)]
    if not rs:
        raise ValueError(f"音色库中没有分类 {cat}")
    ready = [r for r in rs if r["downloaded"]]
    if not ready:
        raise ValueError(f"分类 {cat} 的音频还没下载完")
    out = _add_many([r["code"] for r in ready], limit=len(ready))
    out.update(category=cat, matched=len(rs), ready=len(ready))
    return out


def remove_library() -> dict:
    """清空「积木音色库」分组（撤销整批写入用，只动本地音色，不碰内置 edge 音色）。"""
    from . import voice_sources
    return voice_sources.remove_groups_by_prefix("积木音色库", provider="local")


def _add_many(codes: list[str], limit: int = 200) -> dict:
    # 批量写入：一次读写 YAML（逐条 add_item 是 O(n^2)，上千条要几分钟）
    from . import voice_sources
    entries, failed = [], []
    for code in codes[:limit]:
        r = find(code)
        if not r:
            failed.append(f"{code}: 音色库中没有该编号")
            continue
        if not r["downloaded"]:
            failed.append(f"{code}: 音频还没下载完（{r['file']}）")
            continue
        entries.append({
            "group": f"积木音色库 · {r['categoryName'] or '未分类'}",
            "label": f"{r['name'] or code}（{r['code']}）",
            "voice": str(MEDIA / r["file"]),
            "gender": r["gender"],
        })
    out = voice_sources.add_items_bulk(entries, provider="local")
    return {"added": out["added"], "skipped": out["skipped"],
            "failed": failed[:10], "state": out["state"]}


