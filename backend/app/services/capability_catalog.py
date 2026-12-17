"""能力总览（#298）：把整个程序里"已经能用的技能"按生产链路收成一份目录。

为什么单独建一份而不是让前端扫代码：能力和模块不是一一对应的（一个能力可能横跨
2–3 个模块，一个模块也可能只服务某个能力的边角），机器猜不准。这里用**人工口径 +
机器校验**：条目手写（名称/一句话/边界），`where` 指向真实模块路径，导入时逐个
`Path.exists()`，缺文件就在 `integrity.missing` 里报出来——目录不会悄悄过期。

状态四档（照实写，不美化）：
  on   实装：默认就能用，不依赖额外安装
  soft 实装但有边界：能用，但能力有限制（例：插帧用 minterpolate 不是 RIFE）
  dep  需依赖：要装 Blender / 本地权重 / 本地 TTS / ComfyUI 才能跑
  off  默认关：成本高或会改变既有语义，需要人点头才开（例：成片超分）
"""
from __future__ import annotations

from pathlib import Path

SERV = Path(__file__).resolve().parent

STATUS_LABEL = {
    "on": "实装",
    "soft": "实装 · 有边界",
    "dep": "需依赖",
    "off": "默认关",
}

STAGES = [
    {"id": "script", "name": "剧本与结构", "ico": "📝",
     "desc": "一句话 → 高概念 → 分集大纲 → 标准剧本；管的是「讲什么、按什么节拍讲」。"},
    {"id": "prompt", "name": "提示词与词库", "ico": "🧩",
     "desc": "把「要什么画面」翻译成下游模型听得懂的方言；分正向词库、负面底板、模板三层。"},
    {"id": "asset", "name": "资产与一致性", "ico": "🎭",
     "desc": "角色定妆、场景/道具设计板、纸面字形、3D 白模与站位——先有资产再谈分镜。"},
    {"id": "shot", "name": "分镜与画面", "ico": "🎞️",
     "desc": "拆解、语法约束、首帧生成与质检；这一层决定「这一镜对不对」。"},
    {"id": "video", "name": "视频与配音", "ico": "🎙️",
     "desc": "i2v 运动、口型对齐、TTS 与音色克隆。"},
    {"id": "finish", "name": "成片与剪辑", "ico": "✂️",
     "desc": "EDL 时间线、两遍渲染、特效层、运镜/插帧/音效/超分、BGM 与分轨。"},
    {"id": "eng", "name": "工程与治理", "ico": "🛠️",
     "desc": "跨项目隔离、脏数据闸门、工作流导入、批量编排——不出画面但决定这套能不能长期用。"},
]

# ------------------------------------------------------------------ 条目
# fields: id / stage / name / does（一句话）/ detail（口径或边界）/ where（模块）/ status / tags
ITEMS = [
    # ---------------- script
    dict(id="script_chain", stage="script", name="一句话 → 分集大纲 → 标准剧本",
         does="按「场号 / △动作行 / 紧凑对白 / 音效字幕」的固定格式出稿，集数硬保证（最高 60 集），失败自动补齐。",
         detail="LLM 偷懒没写满会被抓出来重写；续写只保留已有集、往后接 10 集。",
         where="script_service.py", status="on", tags=["大纲", "分集", "续写"]),
    dict(id="script_beats", stage="script", name="留存波形节拍表",
         does="0–300s 八段节拍（冷开场→信息缺口→压迫→反转→代价→爽点→余震→钩子），每 15–20s 必须给新信息。",
         detail="节拍直接决定分镜的 beat 字段，再决定张力词注入位置。",
         where="director_skills.py", status="on", tags=["节奏", "钩子"]),
    dict(id="golden_structure", stage="script", name="爆款结构库",
         does="反向解析头部短剧/漫剧的结构模板，按题材给「第几秒该发生什么」。",
         detail="结构库给骨架，节拍表给秒数，两者分开写。",
         where="golden_structure.py", status="on", tags=["题材", "留存"]),
    dict(id="entity_state", stage="script", name="实体状态账本",
         does="给人物/道具记「此刻是什么状态」（湿透、流血、手里拿着什么），跨镜继承，防止前后矛盾。",
         detail="writer / verifier / retriever 三角色；镜头卡的 state 字段就是它的落点。",
         where="entity_state.py", status="on", tags=["连续性"]),

    # ---------------- prompt
    dict(id="director_skills", stage="prompt", name="十套导演 / 表演 Skill",
         does="剧本/一致性/分镜/打斗/微表情/情绪/ACTING 八维/连续视频/九宫格/漫剧打斗，共十套方法论。",
         detail="进提示词的只有 ≤28 词修饰语（打斗镜 38 词）；节拍表、一致性栈这类是流程约束，不塞进画面描述。九宫格目前只有词库、未接设计板。",
         where="director_skills.py", status="soft", tags=["方法论", "表演"]),
    dict(id="model_vocab", stage="prompt", name="模型方言层",
         does="生成前先判断下游是哪个模型（Qwen Image / MiniMax H3 / WAN），按该模型的习惯组词与给参数。",
         detail="同一句中文意图，落到 Qwen 与落到 H3 的句式不一样；方言层负责这件翻译。",
         where="model_vocab.py", status="on", tags=["Qwen", "H3"]),
    dict(id="prompt_bank", stage="prompt", name="自强化提示词库",
         does="在固定方言之上叠加可学习词块：哪句词出现过、出图被接受还是被打回，跟着记。",
         detail="只记「词块 × 结果」，不改方言层本体。",
         where="prompt_bank.py", status="on", tags=["自学习"]),
    dict(id="negative_lib", stage="prompt", name="负面提示词底板",
         does="按指南分三层：通用底板 + 风格族 + 镜型，日常 15–35 词，手部/多人可到 40+，正负不打架。",
         detail="要显示中文的纸面镜不会压 text/letters；Qwen 通道的负向在同一节点上，写法另行适配。",
         where="negative_lib.py", status="on", tags=["畸形手", "水印"]),
    dict(id="action_vocab", stage="prompt", name="打斗 / 动作词库",
         does="动作镜自动识别 + 受力因果链（谁施力、受力方怎么倒）+ 冲击帧白名单。",
         detail="不是每拳都加特效：只给决定性那一下。",
         where="action_vocab.py", status="on", tags=["打斗"]),
    dict(id="vfx_vocab", stage="prompt", name="特效镜词库",
         does="特效镜自动识别 + 编排词双层注入（模型侧写风格，程序侧算物理）。",
         detail="与动作词库同构，互不抢预算。",
         where="vfx_vocab.py", status="on", tags=["特效"]),
    dict(id="prompt_templates", stage="prompt", name="可编辑提示词模板",
         does="首帧 / 尾帧 / 视频三类模板可在界面里改，变量占位由程序填。",
         detail="模板引擎只做变量替换与预算裁剪，不做语义判断。",
         where="prompt_templates.py", status="on", tags=["模板"]),
    dict(id="prompt_clean", stage="prompt", name="去重与瘦身",
         does="同一句里重复的风格词、画质词去重，按模型 token 预算裁到不挤掉叙事。",
         detail="画幅锁死类词已被移除——它们会让竖屏被拼成上下两半。",
         where="prompt_clean.py", status="on", tags=["token"]),

    # ---------------- asset
    dict(id="character_bible", stage="asset", name="角色圣经（六层固化）",
         does="把角色散槽位规范成脸型/发型/肤色/服装/配饰/体态六层锚词，逐镜复用。",
         detail="痣、疤、肤色单列成句，不参与截断——切半句就会变成「小痣在下巴左边」这类漂移。",
         where="character_bible.py", status="on", tags=["锁脸", "定妆"]),
    dict(id="design_board", stage="asset", name="场景 / 道具设计板",
         does="模型只画格内画面，版面、编号、中文标签由程序拼——避免模型把字画成伪字。",
         detail="一格一视角：主视/反打/俯拍/局部，出图后拼成一张板。",
         where="design_board.py", status="on", tags=["设计板", "拼版"]),
    dict(id="paper_compose", stage="asset", name="纸面字形合成",
         does="道具主图的纸面透视图贴回首帧，汉字字形不从扩散模型取。",
         detail="位置由 previz 写出的 3D 纸面四边形给出；纸类道具区分正反面，读字要单独出正面特写。",
         where="paper_compose.py", status="on", tags=["文字", "道具"]),
    dict(id="text_edit_loop", stage="asset", name="改字自动迭代",
         does="OCR 读字 → 判定是否还错 → 只重画文字区域，循环到读对为止。",
         detail="不整图重绘，避免把已经对了的脸和构图洗掉。",
         where="text_edit_service.py", status="on", tags=["OCR", "inpaint"]),
    dict(id="previz3d", stage="asset", name="镜头级 3D previz",
         does="按镜头卡参数在 Blender 里搭粗略空间、摆灰模替身、用真相机渲一张，回答「这个机位装不装得下」。",
         detail="同时导 GLB 给画布 3D 环绕视口；旧的白模 img2img 假 3D 已下线。",
         where="blender_previz.py", status="dep", tags=["Blender", "机位"]),
    dict(id="character_mesh", stage="asset", name="角色白模 + 自动绑骨",
         does="网格后处理（4mm 重采样 / 3 次平滑 / 15 万面）+ 19 骨自动权重 + 姿势预览。",
         detail="表面是等值面壳，只能看体块与姿势；要流形手指用 MPFB 那条。",
         where="blender_character_mesh.py", status="dep", tags=["Blender", "绑骨"]),
    dict(id="mpfb_body", stage="asset", name="MPFB 参数化人体替身",
         does="生成流形四边面人体（1.9 万顶点 / 137 骨，含手指与表情骨），自带权重。",
         detail="脸是通用脸，只做身体替身，不替代角色定妆。",
         where="blender_mpfb_body.py", status="dep", tags=["MPFB", "人体"]),
    dict(id="blocking_layout", stage="asset", name="多人站位布局",
         does="先摆位再给深度：谁在画左/画右、前后景遮挡关系、视线方向，落成 blocking 字段。",
         detail="多人镜先生成单人再合成，站位决定合成时的相对尺寸。",
         where="blocking_layout.py", status="on", tags=["多人", "站位"]),

    # ---------------- shot
    dict(id="shot_grammar", stage="shot", name="镜头语法硬约束",
         does="把「衔接生硬」变成可计算规则：180° 轴线、正反打、反应镜、cut-on-action、景别递进。",
         detail="运镜要有动机，空 = 无由头，会被降级成固定——宁可不动也不乱推。",
         where="shot_grammar.py", status="on", tags=["轴线", "运镜"]),
    dict(id="shot_split", stage="shot", name="导演级拆解",
         does="剧本 → 镜头卡：景别/时长/机位/起落幅/拍点/一镜一事/状态账本，含 12 条覆盖语法。",
         detail="按留存波形编排节奏；多人镜自动拆成单人镜再合成。",
         where="shot_service.py", status="on", tags=["拆解", "分镜"]),
    dict(id="scene_logic", stage="shot", name="场景逻辑闸门",
         does="拆解落库前做常识体检与脏数据清洗：道具是不是库外幽灵、人物是不是空镜却写了动作。",
         detail="拦的是「逻辑上不可能」的镜头卡，不是审美。",
         where="scene_logic.py", status="on", tags=["校验"]),
    dict(id="weather_gate", stage="shot", name="室内天气闸门",
         does="室内镜不许下雨/起雾，除非场景文本明确写了穿堂雨。",
         detail="曾经 34 镜里 9 镜室内飘雨，这条闸门就是为此加的。",
         where="weather_gate.py", status="on", tags=["天气"]),
    dict(id="physics_guard", stage="shot", name="物理与人体结构守卫",
         does="首帧与视频共用：手指数、指节比例、道具物理尺寸锚、重力方向、并排比例。",
         detail="道具按真实尺寸换算成画面占比，超限就报，不靠「看起来怪」这种主观判断。",
         where="physics_guard.py", status="soft", tags=["畸手", "比例"]),
    dict(id="frame_qc", stage="shot", name="首帧视觉质检（VL-QC）",
         does="用本地视觉模型看已生成的首帧，对照镜头卡判「是不是这一镜」，输出分类问题清单。",
         detail="分类结果直接喂定点修复（比例回退 / 重出 / 换参考），不是只报个分。",
         where="frame_qc.py", status="dep", tags=["质检", "VL"]),
    dict(id="split_prop", stage="shot", name="手+小道具镜拆两镜",
         does="把「手握小物件」的动作镜拆成人物镜（手在身侧、道具不入画）+ 道具定格特写两镜，总时长守恒。",
         detail="巨手/畸形手在提示词层面修不掉（七轮实测），拆镜是从结构上消掉它；道具镜走 #185 定格，文字不过模型。"
                "目前只有接口 POST /shots/{sid}/split-prop，前端还没有入口按钮。",
         where="shot_service.py", status="on", tags=["巨手", "拆镜", "道具特写"]),
    dict(id="fx_engine", stage="shot", name="程序化元素特效",
         does="光晕、接触动力学、光影连续性去闪、色偏回正——这几类在渲染侧用程序算，不喂模型。",
         detail="程序层管「物理上该有什么」，模型侧词库管「风格上像什么」。",
         where="fx_engine.py", status="on", tags=["光晕", "去闪"]),
    dict(id="impact_fx", stage="shot", name="冲击力设计",
         does="命中瞬间的顿帧、冲击闪、震屏、径向拉伸，按 impact_at 时刻对齐。",
         detail="只给决定性那一下；每拳都加会糊成光污染。",
         where="impact_fx.py", status="on", tags=["打斗"]),
    dict(id="camera_rig", stage="shot", name="线控运镜机位",
         does="把「推/拉/摇」变成可执行机位轨迹：起止距离、高度、横向偏移、环绕角、焦距、缓动。",
         detail="同一份 spec 三个出口（Blender previz / 提示词 / EDL 变速），因此能验收。",
         where="camera_rig.py", status="on", tags=["机位", "previz"]),
    dict(id="continuity", stage="shot", name="镜头连续性服务",
         does="镜间承接：同场景接力、转场词、轴线保持、动作接续，避免「上一秒在左下一秒在右」。",
         detail="拆解层落字段，提示词层再翻译成模型听得懂的承接句。",
         where="continuity.py", status="on", tags=["承接", "转场"]),

    # ---------------- video
    dict(id="i2v", stage="video", name="i2v 图生视频",
         does="首帧/尾帧驱动：WAN2.1/2.2、MiniMax H3（int8 / turbo）、LTX 蒸馏多档，按显存自选。",
         detail="8G 卡单条 15–60 分钟；34 镜串行是一整天的量，这是「分镜还没动起来」的真实成本。",
         where="shot_service.py", status="dep", tags=["ComfyUI", "i2v"]),
    dict(id="lipsync", stage="video", name="口型对齐说话镜",
         does="说话镜单独走口型通道，把嘴型对齐到配音音轨。",
         detail="只有真说话镜才走，避免给侧脸/背身镜做无意义对齐。",
         where="shot_service.py", status="dep", tags=["口型", "配音"]),
    dict(id="tts", stage="video", name="配音（edge-tts + 本地克隆）",
         does="默认 edge-tts 免费音色，可在音色源里一键切本地 IndexTTS-2 zero-shot 克隆。",
         detail="本地克隆要权重；两条都出 WAV，后续按镜对齐、按台词闪避。",
         where="voice_service.py", status="dep", tags=["TTS", "克隆"]),

    # ---------------- finish
    dict(id="edl", stage="finish", name="剪辑工程（EDL）",
         does="入出点 / 整镜变速 / 镜间叠化 / 顺序调整，是成片侧唯一事实来源。",
         detail="字幕、混音、时间轴全部从 EDL 重算，渲染期不偷偷变速。",
         where="edit_edl.py", status="on", tags=["时间线"]),
    dict(id="render", stage="finish", name="两遍渲染器",
         does="逐段 conform → 拼接 / 混音 / 字幕烧录；NVENC 硬编，34 段 148s 约 1 分钟。",
         detail="返回值带 motion / sfx / upscale 计数，静图兜底会显形，不再静默。",
         where="edit_render.py", status="on", tags=["NVENC", "字幕"]),
    dict(id="fx_layer", stage="finish", name="成片特效层",
         does="调色 LUT / 颗粒暗角 / 高光泛光 / 按情绪转场 / 环境音床 / 片头尾卡，逐项可关。",
         detail="参数可按本集剧情自动匹配，也可手调；每项都有「改什么 / 影响什么」的悬停说明。",
         where="edit_fx.py", status="on", tags=["调色", "转场"]),
    dict(id="still_motion", stage="finish", name="定格兜底运镜",
         does="没生成视频的镜不再死定格：按镜号轮换缓推/缓拉/左移/右移，先放大 2 倍再 zoompan。",
         detail="有真视频的镜完全不生效；实测 0.6s 帧差从 0.0 抬到 2.9–5.5。",
         where="edit_motion.py", status="on", tags=["动起来"]),
    dict(id="interp", stage="finish", name="慢放光学插帧",
         does="短素材铺满镜位时用 minterpolate 补中间帧，顺序是先插帧后拉长。",
         detail="等价替代而非 RIFE 本体：RIFE 的发行包当前下不动，慢镜够顺但不如 RIFE 干净。",
         where="edit_motion.py", status="soft", tags=["插帧", "慢放"]),
    dict(id="sfx", stage="finish", name="音效点（脚步/开关门/手机/翻纸/撞击）",
         does="本地音效库（4127 条）优先，命中不到用 numpy 合成九种；按台词与动作折算出贴点位置。",
         detail="只叠不替：原生环境音保留，音效按镜内相对位置贴，每镜最多 3 个点。",
         where="edit_sfx.py", status="on", tags=["音效", "本地库"]),
    dict(id="bgm", stage="finish", name="BGM 自动剪辑",
         does="节拍检测 + 场景/台词边界吸附 + 循环拼接 + 说话时自动闪避。",
         detail="闪避按台词时间算，渲染时生效；BGM 与台词的差值会进对账报告。",
         where="edit_bgm.py", status="on", tags=["BGM", "闪避"]),
    dict(id="tracks", stage="finish", name="四轨分轨导出（整体 / 按分镜）",
         does="台词 / BGM / 音效 / 环境音四条独立 WAV，长度一致、相加≈成片音轨。"
              "两种口径：#302 整体导出（4 条与成片等长）与按分镜批量导出（每镜 s01…sNN 各 4 条 + manifest）。",
         detail="逐镜切片是从全长 stems 上按样本切下来的，与整体导出逐字节一致；切片必须 +片头卡偏移，"
                "否则每镜都提前一整个片头卡。对账口径：四条相加与成片音轨相关 ≥0.999 才算出片。",
         where="edit_tracks.py", status="on", tags=["分轨", "重混", "按镜"]),
    dict(id="upscale", stage="finish", name="成片超分（Real-ESRGAN）",
         does="只对最终 mp4 跑一次：抽帧 → 分块推理 → 按原 fps 重编码 → 音轨直拷。",
         detail="默认关：416×704→832×1408 实测 2.7s/帧，整片 148s 约 2.7 小时。",
         where="edit_upscale.py", status="off", tags=["超分", "耗时"]),

    # ---------------- eng
    dict(id="scope", stage="eng", name="跨项目隔离闸门",
         does="资产、镜头、任务全部按项目作用域取，杜绝「新项目读到旧项目的图」。",
         detail="缓存头一并处理：同 id 不同项目不再命中旧图。",
         where="project_scope.py", status="on", tags=["隔离"]),
    dict(id="workflow_import", stage="eng", name="ComfyUI 工作流导入与体检",
         does="解析工作流 JSON，检查节点/模型/参数是否本机齐备，缺什么直接说。",
         detail="导入即体检，避免跑到一半才报缺模型。",
         where="workflow_import.py", status="on", tags=["ComfyUI"]),
    dict(id="pipeline", stage="eng", name="批量编排（一键推全流程）",
         does="把本集所有镜头按 首帧 → 质检 → 视频 → 成片 串行推进，带任务队列与可取消。",
         detail="8G 卡串行是设计约束，不是没做并行。",
         where="pipeline_service.py", status="on", tags=["队列", "批量"]),
    dict(id="selfdoc", stage="eng", name="能力自省（本页）",
         does="能力目录与代码同仓，`where` 指向真实模块；导入时校验文件存在，缺了就报。",
         detail="口径随代码走，避免文档写成「曾经做过」。",
         where="capability_catalog.py", status="on", tags=["文档"]),
]


def integrity() -> dict:
    """校验每条目的 where 是否真实存在（目录不会悄悄过期）。"""
    checked, missing = 0, []
    for it in ITEMS:
        checked += 1
        if not (SERV / it["where"]).is_file():
            missing.append({"id": it["id"], "where": it["where"]})
    return {"checked": checked, "missing": missing}


def catalog() -> dict:
    """按阶段分组的能力目录 + 汇总计数。"""
    items = []
    for it in ITEMS:
        items.append({**it,
                      "status_label": STATUS_LABEL.get(it["status"], it["status"]),
                      "where_rel": f"backend/app/services/{it['where']}"})
    stages = []
    for st in STAGES:
        sub = [x for x in items if x["stage"] == st["id"]]
        if not sub:
            continue
        counts: dict[str, int] = {}
        for x in sub:
            counts[x["status"]] = counts.get(x["status"], 0) + 1
        stages.append({**st, "count": len(sub), "by_status": counts, "items": sub})
    by_status: dict[str, int] = {}
    for it in items:
        by_status[it["status"]] = by_status.get(it["status"], 0) + 1
    return {
        "total": len(items),
        "stages": stages,
        "by_status": by_status,
        "status_label": STATUS_LABEL,
        "integrity": integrity(),
        "note": "能力＝程序里已落地的技能，按生产链路分组；状态四档照实写："
                "实装 / 实装但有边界 / 需依赖 / 默认关。",
    }