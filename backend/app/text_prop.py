"""带文字道具的判定词表（纯本地，无任何云端调用）。

历史：这里曾经是一条 GPT-Image 2.5 云端整图通道。已按用户要求移除——
GPT-Image 2.5 是闭源 API 模型，**没有任何可下载的本地权重**（ComfyUI 里只有走
OpenAI API 的 Partner Node），而整图重渲又会换掉构图/纸纹/光影，不满足"只把字改对"。
现在带文字道具的链路是：

1. 本地底模出整图（Qwen-Image 2.1），`style_presets.assemble_prop_prompt` 把
   `text_content` 槽位里的中文塞进提示词（实测五字竖排一次写对）；
2. 字写错/写糊 → 资产卡「📝 改字」，在原图上框住文字区做 mask 局部重绘
   （`services/text_edit_service.py` + `workflows/prop_text_inpaint.json`）。

本文件只剩两件事：判断"这个道具是不是画面主体就是文字"，以及在没填
`text_content` 时用道具名兜底当要写的字。
"""
from __future__ import annotations

# —— 识别词（命中即判定"画面主体是文字"）——
# 只收"文字本身就是物件"的类别：牌子、文书、票券、符箓、经卷、碑刻、账簿…
# 刻意不用单字（"字/刻/印/票/签"）：实测单字会把"签字笔""数字时钟""印刷机"这类
# 普通道具误判成带文字。
TEXT_PROP_WORDS = (
    "铭文", "刻字", "题字", "字迹", "字样", "带字", "有字",
    "匾额", "牌匾", "令牌", "腰牌", "木牌", "门牌", "招牌", "招贴",
    "符箓", "符纸", "符咒", "黄符", "灵符",
    "诏书", "圣旨", "榜文", "告示", "公文", "文书", "度牒", "通关文牒", "路引",
    "经卷", "经书", "秘籍", "功法卷", "卷轴", "手札", "书信", "密令", "遗嘱",
    "玉简", "竹简", "简牍", "木牍", "石刻",
    "契约", "地契", "房契", "契书", "账簿", "账册", "账本", "名录", "花名册",
    # 现代都市题材的"带字纸"（#182）：短剧里最常见的叙事证据就是这类纸，
    # 漏了它们等于纸上什么都不写——名单画成白纸、车票画成白卡纸。
    "名单", "清单", "名册", "登记表", "签到表", "座位表", "排班表", "价目表",
    # 【#356】"泛黄纸片"这类只有材质没有用途的纸，同样按带字纸处理（P22 的歌名就写在上面）
    "纸片", "纸条", "字条", "便条", "纸页", "纸笺", "信纸",
    "表格", "申请单", "登记簿", "台账", "值班记录", "病历", "诊断书", "处方",
    "车票", "公交票", "门票", "机票", "船票", "火车票", "月票", "乘车证",
    "小票", "收据", "发票", "账单", "水单", "汇款单", "转账单",
    "通行证", "工作证", "学生证", "身份证", "出入证", "访客证", "工牌", "胸牌",
    "名片", "报纸", "剪报", "通知", "通告", "启事", "寻人启事", "招聘启事",
    "票据", "兑换券", "银票", "票号", "票据簿",
    "印章", "官印", "玉玺", "印玺", "封条",
    "舆图", "地图", "阵图", "图谱", "碑刻", "石碑", "墓志",
    "牌位", "灵位", "谥册", "册封",
)
# 反例：自带这些词但其实是普通物件（先剔除再判定）
TEXT_PROP_EXCLUDE = ("字典", "书桌", "书架", "文具", "签字笔", "标签纸", "印泥盒", "印刷机",
                     "表格软件", "票据夹", "名单夹",
                     # 【#356】载体类实物不是"带字纸"：P22 的「卡带」因为 subject 里写着
                     # "white paper label"，被 `_has_en_word` 的 "label" 判成文字道具，
                     # 于是 text_content 被自动填成道具名，卡带标签上真的写出「卡带」两个大字；
                     # 这张参考图进分镜后，s1 里阿珊手里多出一张印着「卡带」的纸牌。
                     # 这些名字本身就是"东西"，牌面文字不该由名字顶替。
                     "卡带", "磁带", "录音带", "录像带", "录像", "唱片", "黑胶", "光盘",
                     "收录机", "录音机", "随身听", "耳机", "音箱", "相机", "胶卷",
                     "吉他", "背带", "肩带", "腰带", "皮带", "手表", "怀表", "眼镜",
                     "钥匙", "打火机", "香烟", "酒瓶", "玻璃瓶")
# 描述型触发："details 里写着刻着…" —— 比单字精确
TEXT_PROP_PATTERNS = ("刻着", "刻有", "写着", "写有", "印着", "印有", "题着", "题有",
                      "铭着", "铭刻", "镌刻", "上书", "字样", "带字", "刻满", "写满")

# 英文道具名（英文短剧/双语项目）：按整词匹配，避免 "tabletop" 命中 "tablet" 之类的子串误判
TEXT_PROP_WORDS_EN = (
    "token", "plaque", "tablet", "stele", "sign", "signboard", "banner", "poster",
    "certificate", "decree", "edict", "warrant", "manifest", "contract", "deed",
    "scroll", "manuscript", "grimoire", "ledger", "register", "roster",
    "ticket", "voucher", "coupon", "passport", "permit", "badge",
    "talisman", "charm", "seal", "stamp", "label", "notice", "map", "chart",
)


def _has_en_word(text: str) -> bool:
    import re
    words = set(re.findall(r"[a-z]+", str(text or "").lower()))
    return bool(words & set(TEXT_PROP_WORDS_EN))


def strip_carrier_text(name: str, slots: dict) -> dict:
    """载体类道具（卡带/收录机/背带…）身上**不该有牌面文字**：清掉历史遗留。

    【#357 P22 现场】修好判定之前，旧代码已经把 `text_content="卡带"` 和一份
    `paper_spec`（标题「卡带」、表格行「道具｜卡带」）写进了 prompt_json；
    只改判定不会回滚这份脏数据——重出时 `surface_text` 取显式槽位，卡带标签上
    照样印出「卡带」，参考图再把它带进分镜（s1 里阿珊手里多一张印「卡带」的纸牌）。
    这里在出图入口做一次"载体类清字"，把等于道具名的 text_content / paper_spec 剔掉。
    """
    out = dict(slots or {})
    if not looks_textual(name, {}):
        _n = str(name or "").strip()
        if str(out.get("text_content") or "").strip() == _n:
            out.pop("text_content", None)
            out.pop("text", None)
        _ps = out.get("paper_spec")
        if isinstance(_ps, dict) and str(_ps.get("title") or "").strip() == _n:
            out.pop("paper_spec", None)
        if isinstance(_ps, dict) and str(_ps.get("kind") or "") == "generic" \
                and str(_ps.get("note") or "").find("未识别纸面类型") >= 0:
            # 这条 paper_spec 是"名字被当纸面"时代的产物，没有任何真实文本，直接丢
            out.pop("paper_spec", None)
    return out


def looks_textual(name: str = "", slots: dict | None = None) -> bool:
    """这个道具是不是"带文字"的（名字/用途/细节里出现牌榜契约类词，或英文词）。"""
    # 【#356】名字本身就是实物（卡带/收录机/背带…）时直接判否：
    # 描述里的 "paper label" 这类词不该把它变成"牌面"，否则卡带标签会被写上「卡带」。
    _nm = str(name or "")
    for _w in TEXT_PROP_EXCLUDE:
        if _w in _nm and all(x not in _nm for x in ("纸", "单", "票", "簿", "册", "证")):
            return False
    text = " ".join([str(name or "")] + [str(v or "") for v in (slots or {}).values()])
    if any(w in text for w in TEXT_PROP_EXCLUDE):
        for w in TEXT_PROP_EXCLUDE:
            text = text.replace(w, "")
    return (any(w in text for w in TEXT_PROP_WORDS)
            or any(p in text for p in TEXT_PROP_PATTERNS)
            or _has_en_word(text))


def detect_lang(text: str = "") -> str:
    """要写的字走哪条文字渲染通道：含汉字 → zh（MOSS），纯拉丁 → en（Ideogram4）。

    2026-11-28 用户拍板的分工：中文文字渲染用 moss_image_sft_int8_convrot
    （Qwen3.5-9B 编码器 + 8 步 DMD 蒸馏，中文竖排一次写对），英文文字渲染用
    ideogram4_fp8_scaled（Ideogram v4 双模型 + Qwen3-VL 8B 编码器，英文排版最强）。
    两者都是本地权重，不触任何云端 API。
    """
    t = str(text or "")
    if any("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in t):
        return "zh"
    if any("a" <= ch.lower() <= "z" for ch in t):
        return "en"
    # 纯数字/符号（"07"、"№7"）：默认走中文档，别丢给英文排版
    return "zh"


def surface_text(name: str = "", slots: dict | None = None) -> str:
    """要写在道具表面上的字：优先 text_content 槽位，否则用道具名兜底。

    中文名 ≤12 字；英文名按词算 ≤6 词（"QING YUN SECT TOKEN" 这类 4 词长名也要收）。

    2026-12-06 修正：兜底**只看名字自己**是不是牌面类，不再看 slots。
    旧写法 `looks_textual(n, s)` 会把任何槽位里的 manifest/ledger 字样算进来——
    「圆珠笔」的 purpose 里写了 "marks the name on the manifest"（说的是**名单**要写字，
    不是笔要写字），于是笔被判成文字道具、名字 "pen" 被当牌面文字写进提示词，
    出图就往笔杆上刻了 "pen" 三个字母。文字是否要渲染由 text_content 明确决定。
    """
    s = slots or {}
    explicit = str(s.get("text_content") or s.get("text") or "").strip()
    if explicit:
        return explicit
    n = str(name or "").strip()
    if not n or not looks_textual(n):
        return ""
    if len(n) <= 12:
        return n
    if all(ch.isascii() for ch in n) and len(n.split()) <= 6:
        return n
    return ""
