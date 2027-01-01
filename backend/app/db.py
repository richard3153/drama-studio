"""SQLite + SQLAlchemy 初始化与 ORM 模型（M1 最小集，后续阶段扩展）。"""
import json
from datetime import datetime
from pathlib import Path

from sqlalchemy import (Integer, String, Text, Float, DateTime, ForeignKey,
                        create_engine)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import DB_PATH

engine = create_engine(
    f"sqlite:///{DB_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
    # 【#193】默认 QueuePool(5, 10) 只有 15 个连接。批量出首帧时 22 个 shot_frame 任务
    # 一起跑，每个都要落库/置进度，第 16 个请求就 `QueuePool limit of size 5 overflow 10
    # reached`，整套批量生成从中间开始全部 500。SQLite 多连接读没问题，池子放大即可；
    # 写冲突另有 busy_timeout=5000 兜底。
    pool_size=20, max_overflow=40, pool_timeout=20, pool_pre_ping=True,
    pool_recycle=1800)
SessionLocal = sessionmaker(bind=engine, autoflush=False)


class Base(DeclarativeBase):
    pass


def now():
    return datetime.now()


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    style_preset: Mapped[str] = mapped_column(String(40), default="anime_2d")  # 风格锁
    genre: Mapped[str] = mapped_column(String(40), default="")  # 题材锁（红果爆款题材词库 key，空=不挂题材词库）
    transition_bridge: Mapped[int] = mapped_column(Integer, default=0)  # 转场镜开关：场景切换边界用双帧 i2v 生成 1-2s 过渡镜
    transition_fx: Mapped[str] = mapped_column(String(20), default="")  # 成片兜底转场：''=不加 / fadeblack=黑场 / fadewhite=白闪（仅场景切换硬切边界）
    lifelike: Mapped[int] = mapped_column(Integer, default=1)      # 活人感提示词机制
    lifelike_full: Mapped[int] = mapped_column(Integer, default=0) # 全量瑕疵（含五官不完美，仅建议分镜用）
    auto_polish: Mapped[int] = mapped_column(Integer, default=1)   # 初图 10% 微调（按资产类型分级生效）
    grid_storyboard: Mapped[int] = mapped_column(Integer, default=1)  # 宫格故事板（仅动漫风格默认开）
    aspect_ratio: Mapped[str] = mapped_column(String(10), default="9:16")  # 全局画幅 16:9/21:9/4:3/1:1/3:4/9:16
    narrator_voice: Mapped[str] = mapped_column(String(80), default="")  # 旁白/无前缀台词音色（成片页锁定）
    light_grade: Mapped[str] = mapped_column(String(40), default="")   # 全片光影/色彩预设（RHTV 滤镜层，空=自动）
    beauty_level: Mapped[str] = mapped_column(String(12), default="")  # 颜值档（#307）：glow/fresh/raw，空=按题材自动
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Character(Base):
    """角色：BaseLook 定妆照 + 衣橱（M1 先建主体）。prompt_json=结构化槽位。"""
    __tablename__ = "characters"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    base_prompt: Mapped[str] = mapped_column(Text, default="")
    prompt_json: Mapped[str] = mapped_column(Text, default="{}")   # 槽位 {identity,appearance,hair,clothing,expression,palette}
    portrait_mode: Mapped[str] = mapped_column(String(20), default="sheet")  # sheet=三视图 / single=单人 / board=角色板
    gen_mode: Mapped[str] = mapped_column(String(24), default="auto")  # auto / compose(程序合成A) / board(角色板B) / layout(版式模型C)
    voice: Mapped[str] = mapped_column(String(80), default="")  # edge-tts 音色名（成片配音用；空=按性别自动分配）
    face_lock_path: Mapped[str] = mapped_column(Text, default="")  # 角色级默认脸锁：钉死 IPAdapter 参考版本（空=自动择优）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Scene(Base):
    """场景资产（BigBanana：概念图统一光影风格，跨镜头复用）。"""
    __tablename__ = "scenes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    base_prompt: Mapped[str] = mapped_column(Text, default="")
    prompt_json: Mapped[str] = mapped_column(Text, default="{}")   # 槽位 {space,era,elements,light,mood}
    anchor_path: Mapped[str] = mapped_column(Text, default="")     # 场景锚定图（缩略图法：镜头首帧注入此图锁环境一致性）
    # 【2026-12-12】同一物理空间的多个机位（深夜公交 / 公交车过道 / 公交车前门）共用一个组：
    # 组内共享外观锚文本 set_canon + 同一个 seed，出来的才是"同一辆车"而不是三辆新车。
    set_key: Mapped[str] = mapped_column(String(80), default="")   # 场景组键（空=独立场景）
    set_canon: Mapped[str] = mapped_column(Text, default="")       # 组外观锚：涂装/材质/灯具等固定描述
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Prop(Base):
    """道具资产（可复用：独立提示词 + 参考图）。"""
    __tablename__ = "props"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    base_prompt: Mapped[str] = mapped_column(Text, default="")
    prompt_json: Mapped[str] = mapped_column(Text, default="{}")   # 槽位 {subject,purpose,era,details,material}
    # 【#422】道具锚点：手动上传的设计图 / 手动指定的某张资产图，分镜生成时优先当参考。
    # 与场景 anchor_path 同构（空=按命名约定自动取 p{pid}_prop{eid}_main_*.png）。
    anchor_path: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class StashCandidate(Base):
    """候选暂存区（跨集资产复用）：拆解候选先暂存，后续集确认入库。
    脸不变原则：同名角色入库时跳过（脸部锁定），服饰/妆造变化走角色板变体。"""
    __tablename__ = "stash_candidates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    episode_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    entity_type: Mapped[str] = mapped_column(String(20))          # character/scene/prop
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    slots_json: Mapped[str] = mapped_column(Text, default="{}")
    portrait_mode: Mapped[str] = mapped_column(String(20), default="sheet")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Episode(Base):
    """分集剧本（P1）：outline→script_text→breakdown。"""
    __tablename__ = "episodes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=1)               # 第几集
    title: Mapped[str] = mapped_column(String(300), default="")
    outline: Mapped[str] = mapped_column(Text, default="")             # 本集大纲/梗概
    script_text: Mapped[str] = mapped_column(Text, default="")         # 剧本正文
    status: Mapped[str] = mapped_column(String(30), default="draft")   # draft/script/broken_down
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class AssetImage(Base):
    """生成的/导入的图片资产。kind: base_look / wardrobe / scene / prop / grid9 ..."""
    __tablename__ = "asset_images"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    character_id: Mapped[int | None] = mapped_column(ForeignKey("characters.id"),
                                                     nullable=True, index=True)
    kind: Mapped[str] = mapped_column(String(40), index=True)
    file_path: Mapped[str] = mapped_column(String(500))
    prompt: Mapped[str] = mapped_column(Text, default="")
    meta_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Shot(Base):
    """镜头卡（故事板数据层）：一条=一个可生成单元，喂首帧/尾帧/视频。
    动态字段（计划 A/B/C 落地）：运镜向量、人物轨迹、起落幅、焦点变化、needs_end_frame。
    M2.6 源码级增强：动作拍点、氛围、视效、模板绑定、轴线/承接字段（Jellyfish ShotDetail 同构）。"""
    __tablename__ = "shots"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    episode_id: Mapped[int] = mapped_column(ForeignKey("episodes.id"), index=True)
    idx: Mapped[int] = mapped_column(Integer, default=1)               # 本集内序号
    scene_no: Mapped[str] = mapped_column(String(20), default="")
    scene_name: Mapped[str] = mapped_column(String(200), default="")
    int_ext: Mapped[str] = mapped_column(String(10), default="")       # 内/外
    tod: Mapped[str] = mapped_column(String(10), default="")           # 日/夜
    duration: Mapped[int] = mapped_column(Integer, default=4)
    shot_size: Mapped[str] = mapped_column(String(20), default="中景")
    # —— 运镜向量 ——
    camera_move: Mapped[str] = mapped_column(String(40), default="固定")  # 固定/推/拉/横摇/移/跟/升降/环绕/手持
    # 【#429j】组合运镜的第二段。用户给的《剧本转分镜 AI 指令》允许组合运镜但
    # "单个镜头运镜组合不超过 2 种"——原来 camera_move 是单值，程序根本没有表达
    # "推 + 右摇"的能力，拆解模型只能退成固定。这里只开一个副位，结构上就锁死 ≤2。
    camera_move2: Mapped[str] = mapped_column(String(40), default="")
    camera_speed: Mapped[str] = mapped_column(String(20), default="normal")  # slow/normal/fast/whip
    camera_dir: Mapped[str] = mapped_column(String(24), default="")     # left/right/up/down/in/out
    # 动机性运镜（#172）：这一镜"为什么动、往哪动、什么时候动"。
    # 空 = 无由头，运镜会被降级成固定——宁可不动，也不要为了"电影感"乱推乱摇。
    camera_motivation: Mapped[str] = mapped_column(Text, default="")
    # 冲击力设计（#173）：命中发生在这一镜的第几秒。0=自动（按 duration*0.55）。
    # 只对打斗/碰撞镜有意义，顿帧/闪白/震屏都要对齐这个时刻。
    impact_at: Mapped[float] = mapped_column(Float, default=0.0)
    framing_start: Mapped[str] = mapped_column(String(40), default="")  # 起幅景别
    framing_end: Mapped[str] = mapped_column(String(40), default="")    # 落幅景别
    camera_angle: Mapped[str] = mapped_column(String(40), default="")   # 平视/俯拍/仰拍/过肩/POV/航拍
    focal_length: Mapped[str] = mapped_column(String(20), default="")
    focus_transition: Mapped[str] = mapped_column(String(24), default="none")  # none/rack-focus/pull-focus/follow-focus
    transition_in: Mapped[str] = mapped_column(String(24), default="")  # 与上镜的转场方式：''/hard_cut/match_cut/whip_pan/object_pass/light_flash/dissolve（拆解标注，驱动转场词注入）
    beat: Mapped[str] = mapped_column(String(16), default="")  # 叙事拍点：hook/pressure/escalation/turn/peak/cliffhanger/atmosphere（留存波形，驱动张力词注入）
    task: Mapped[str] = mapped_column(String(16), default="")  # 镜头叙事任务（一镜一事）：establish/reveal/action/reaction/insert/transition
    state: Mapped[str] = mapped_column(String(80), default="")  # 本镜结束时的持久状态（流血/湿透/持物），供同场景下一镜继承
    posture_json: Mapped[str] = mapped_column(Text, default="{}")
    # 每镜每人的外观短句（顺序同 characters_json）。供"先出单人再合成"重建单人提示词：
    # 不存这一列，运行时无法从拼好的整句里分辨哪一段外观属于谁。
    char_looks_json: Mapped[str] = mapped_column(Text, default="[]")
    # 每个角色一版"单人首帧提示词"（顺序同 characters_json），多人镜合成链路用
    solo_prompts_json: Mapped[str] = mapped_column(Text, default="[]")  # 每人体位 {"林默":"sit"}（sit/stand/kneel/crouch/lie/run/walk/lean）
    blocking: Mapped[str] = mapped_column(Text, default="")             # 人物画面占位关系
    character_path: Mapped[str] = mapped_column(Text, default="")       # 人物活动轨迹（起→终）
    subject_action: Mapped[str] = mapped_column(Text, default="")
    light: Mapped[str] = mapped_column(Text, default="")
    composition: Mapped[str] = mapped_column(Text, default="")
    characters_json: Mapped[str] = mapped_column(Text, default="[]")
    props_json: Mapped[str] = mapped_column(Text, default="[]")
    dialogue: Mapped[str] = mapped_column(Text, default="")
    sfx: Mapped[str] = mapped_column(Text, default="")
    image_prompt: Mapped[str] = mapped_column(Text, default="")          # 首帧图提示词
    end_frame_prompt: Mapped[str] = mapped_column(Text, default="")      # 尾帧图提示词
    video_prompt: Mapped[str] = mapped_column(Text, default="")          # 视频（运动）提示词
    needs_end_frame: Mapped[int] = mapped_column(Integer, default=0)     # 位移/运镜镜=1
    # —— M2.6 新增（对齐 Jellyfish ShotDetail）——
    action_beats_json: Mapped[str] = mapped_column(Text, default="[]")   # [{text,phase}] 动作拍点
    atmosphere: Mapped[str] = mapped_column(Text, default="")
    mood_tags_json: Mapped[str] = mapped_column(Text, default="[]")
    vfx_type: Mapped[str] = mapped_column(String(30), default="none")
    vfx_note: Mapped[str] = mapped_column(Text, default="")
    key_frame_prompt: Mapped[str] = mapped_column(Text, default="")      # 关键帧（峰值）提示词
    prompt_template_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    screen_direction: Mapped[str] = mapped_column(String(24), default="")
    # 180 度轴线（#174）：同一场里两个对位主体分居画面左右，**全场景不变**。
    # 存在镜头上而不是场景上，是因为拆解是逐场出 JSON、场景表没有稳定的"轴线"归属；
    # 程序按 scene_no 分组取本场基线再回填到每镜，等于每镜都自带一份答案。
    axis_left: Mapped[str] = mapped_column(String(40), default="")   # 固定占画面左侧的主体（中文名）
    axis_right: Mapped[str] = mapped_column(String(40), default="")  # 固定占画面右侧的主体
    axis_cross: Mapped[str] = mapped_column(Text, default="")        # 越轴由头（中文，空=守轴线）
    composition_anchor: Mapped[str] = mapped_column(Text, default="")
    prev_summary: Mapped[str] = mapped_column(Text, default="")
    next_goal: Mapped[str] = mapped_column(Text, default="")
    continuity_guidance: Mapped[str] = mapped_column(Text, default="")
    # 【#332】导演思维留痕：cut_reason = 为什么切到这一镜（≤12 字理由）；
    # scene_intent = 本场戏的意图（核心信息 + 观众情绪，只落在每场第 1 镜）。
    # 与 camera_motivation（为什么动）分开：执法层只认后者，两者混用会让
    # "没有运镜由头的推镜"借切镜理由逃过降级。
    cut_reason: Mapped[str] = mapped_column(Text, default="")
    scene_intent: Mapped[str] = mapped_column(Text, default="")
    # 【#329】入口/出口状态（承接的可读化）：entry_state 由上一镜 exit 生成
    entry_state: Mapped[str] = mapped_column(Text, default="")
    exit_state: Mapped[str] = mapped_column(Text, default="")
    entry_state_cn: Mapped[str] = mapped_column(Text, default="")
    exit_state_cn: Mapped[str] = mapped_column(Text, default="")
    ref_overrides_json: Mapped[str] = mapped_column(Text, default="{}")  # 手动指定参考：{"角色名": path, "__scene__": path}
    motion_json: Mapped[str] = mapped_column(Text, default="{}")  # 运动动作控制：{posture,gesture,expression,gaze,intensity,secondary}
    light_grade: Mapped[str] = mapped_column(String(40), default="")  # 单镜光影/色彩覆盖（空=跟随项目）
    # #175 光影连续性：本场主光基线（只第 1 镜写，其余由程序继承）。
    # 存在镜头上而非场景上，理由同 #174 轴线：拆解逐场出 JSON，场景表没有稳定归属。
    light_baseline: Mapped[str] = mapped_column(Text, default="")
    # #176 接触动力学：本镜核心接触的力学类型（grip/weight/open）+ 描述 + 时刻。
    # 与 #173 的 impact_at 分开：那个是"打击/撞击"的命中点（配闪白震屏），
    # 这个是"抓握/落地/推门"的受力点（配下沉回弹/微顿），两者不同时启用。
    contact_kind: Mapped[str] = mapped_column(String(12), default="")
    contact: Mapped[str] = mapped_column(Text, default="")
    contact_at: Mapped[float] = mapped_column(Float, default=0.0)
    # #177 镜头光晕：本镜有没有强光源直射镜头、在画面哪一侧、什么色。
    # 光晕是镜头对强光的反应（ghost/拉丝/雾化），不是场景内容——位置由镜头几何
    # 决定，模型画不了，只能程序叠。空串 = 本镜不加。
    flare: Mapped[str] = mapped_column(Text, default="")
    # 逐镜关闭特效层（逗号分隔）：all / vfx / rain / fog / lightning / flare /
    # light / impact / contact。程序层的增强默认全开，但有些镜头就是不该有——
    # 硬给"安静的对视镜"加震屏、给"静态空镜"加光影抖动，是帮倒忙。
    fx_off: Mapped[str] = mapped_column(Text, default="")
    # #213 线控运镜：本镜机位轨迹的物理参数（距离/高度/横移/环绕角/焦距/缓动/抖动）。
    # 空 {} 表示这一镜没有线控 spec，走 camera_move 那种形容词档。
    # 与 camera_move 并存但不同层：camera_move 是给模板/前端看的归类，
    # 这里是给 Blender 和视频提示词用的真实数值。
    camera_rig_json: Mapped[str] = mapped_column(Text, default="{}")
    camera_rig_video: Mapped[str] = mapped_column(Text, default="")   # 预览片路径（最近一次）
    first_frame_path: Mapped[str] = mapped_column(Text, default="")
    # 【#361】合成图（composition plate）：资产层产出的"基准图"——把该镜的
    # 角色/场景/道具资产按分镜需求先合成成一张，作为首帧 img2img 的底图。
    # 空 = 该镜还没跑合成图，首帧仍按老路子纯文生图（向后兼容）。
    composite_path: Mapped[str] = mapped_column(Text, default="")
    end_frame_path: Mapped[str] = mapped_column(Text, default="")
    video_path: Mapped[str] = mapped_column(Text, default="")
    # —— 首帧视觉质检（qwen3-vl:8b 看图对照镜头卡）——
    qc_status: Mapped[str] = mapped_column(String(12), default="")   # ""=未检 / pass / fail / error
    qc_note: Mapped[str] = mapped_column(Text, default="")           # 一句话中文结论（前端徽标直接用）
    qc_json: Mapped[str] = mapped_column(Text, default="{}")         # 完整判定：items/issues/score/elapsed/model
    # 【#245】候选制（candidates → selected，借鉴 Plotloom 的仓库式工作流）：
    # 同一镜出 N 个候选，逐张质检，AI 按分数排序、人再一眼挑定。存的是
    # [{"path","seed","score","verdict","note","selected"}]，选中那张同时写进 first_frame_path。
    candidates_json: Mapped[str] = mapped_column(Text, default="[]")
    # 【#369】集数卡：'' = 正常镜头；'open' = 片头集数卡；'end' = 片尾「未完待续」；
    # 'finale' = 片尾「全剧终」（本剧最后一集）。卡面由程序用 PIL 画（中文不糊），
    # 首帧即卡面，随 EDL 进成片；这类镜头禁止走模型出图/出视频/质检。
    card_kind: Mapped[str] = mapped_column(String(12), default="")
    status: Mapped[str] = mapped_column(String(24), default="planned")   # planned/first_ready/end_ready/video_ready
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class PromptTemplate(Base):
    """可编辑提示词模板（Jellyfish prompt_templates 表同构）。
    stage: asset_character/asset_scene/asset_prop/shot_first_frame/shot_end_frame/shot_video
    is_system=1 不允许删除；同 stage 至多一条 is_default。"""
    __tablename__ = "prompt_templates"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # None=全局
    stage: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text, default="")
    variables_json: Mapped[str] = mapped_column(Text, default="[]")
    is_default: Mapped[int] = mapped_column(Integer, default=0)
    is_system: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class CharacterAppearance(Base):
    """角色造型变体（waoowaoo CharacterAppearance 同构）：脸锁死，服饰/妆造/饰品按集可换。
    face_lock=1 表示该变体必须复用同一张脸参考图（跨集一致性）。"""
    __tablename__ = "character_appearances"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("projects.id"), index=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id"), index=True)
    episode_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(200), default="")      # 造型名：如"雨夜便装"
    costume: Mapped[str] = mapped_column(Text, default="")
    makeup: Mapped[str] = mapped_column(Text, default="")
    accessories: Mapped[str] = mapped_column(Text, default="")
    hair: Mapped[str] = mapped_column(Text, default="")
    face_lock: Mapped[int] = mapped_column(Integer, default=1)
    face_ref_path: Mapped[str] = mapped_column(String(500), default="")
    ref_images_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class TaskRecord(Base):
    """统一异步任务（Jellyfish 范式）：状态机 pending→running→done/failed/cancelled。"""
    __tablename__ = "tasks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(String(60), index=True)          # portrait / video / tts ...
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    stage: Mapped[str] = mapped_column(String(200), default="")        # 当前阶段描述
    params_json: Mapped[str] = mapped_column(Text, default="{}")
    result_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str] = mapped_column(Text, default="")
    model_key: Mapped[str] = mapped_column(String(120), default="")    # 实际使用的模型档位
    vram_gb: Mapped[float] = mapped_column(Float, default=0.0)
    # 所属项目（列化）：原先只靠 params_json 里的 project_id 反查，老任务大多没写这个键，
    # 删项目时清不掉 → 残留任务"继续"一跑就往已删项目写数据（id 复用后直接写进新项目）。
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Counter(Base):
    """单调递增计数器（项目 id 高水位用）。

    SQLite 的 INTEGER PRIMARY KEY 没有 AUTOINCREMENT 时，删掉表里最大的那行，
    下一次插入会**复用**这个 id。项目被删后同名/新项目拿到同一个 id，
    磁盘残留、外部任务、ComfyUI 输出前缀都会认到新项目头上 → 重名项目"资产和分镜混乱"。
    """
    __tablename__ = "counters"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)


def alloc_project_id(db) -> int:
    """分配一个**永不复用**的项目 id：高水位 + 1。

    高水位取三处最大值：counters（历史分配记录）、projects 表当前最大 id、
    data/projects 下遗留的数字目录。第三处很关键——老库没有 counters，
    删掉 id 最大的项目后磁盘目录可能还在，只按表算会又发同一个 id。
    """
    from sqlalchemy import func, select
    cur_max = db.scalar(select(func.max(Project.id))) or 0
    try:
        from .config import ASSETS_ROOT
        for d in Path(ASSETS_ROOT).iterdir():
            if d.is_dir() and d.name.isdigit():
                cur_max = max(cur_max, int(d.name))
    except OSError:
        pass
    row = db.get(Counter, "project_id")
    nxt = max(row.value if row else 0, cur_max) + 1
    if row is None:
        db.add(Counter(key="project_id", value=nxt))
    else:
        row.value = nxt
    db.flush()
    return nxt


def project_name_exists(db, name: str, exclude_id: int | None = None) -> int | None:
    """同名项目检查（首尾空白与全角空格归一）：返回占用的项目 id，没有则 None。

    项目名不做唯一约束（老库可能已有重名，加约束会迁移失败），
    改为在创建/改名入口拦。
    """
    from sqlalchemy import select
    norm = (name or "").replace("\u3000", " ").strip()
    if not norm:
        return None
    for p in db.scalars(select(Project)).all():
        if exclude_id is not None and p.id == exclude_id:
            continue
        if (p.name or "").replace("\u3000", " ").strip() == norm:
            return p.id
    return None


def init_db():
    Base.metadata.create_all(engine)
    _migrate()


def _migrate():
    """轻量迁移：老库缺列时自动 ALTER TABLE ADD COLUMN。"""
    import sqlalchemy
    additions = {
        "projects": [
            ("style_preset", "VARCHAR(40) DEFAULT 'anime_2d'"),
            ("genre", "VARCHAR(40) DEFAULT ''"),
            ("transition_bridge", "INTEGER DEFAULT 0"),
            ("transition_fx", "VARCHAR(20) DEFAULT ''"),
            ("lifelike", "INTEGER DEFAULT 1"),
            ("lifelike_full", "INTEGER DEFAULT 0"),
            ("auto_polish", "INTEGER DEFAULT 1"),
            ("grid_storyboard", "INTEGER DEFAULT 1"),
            ("aspect_ratio", "VARCHAR(10) DEFAULT '9:16'"),
            ("narrator_voice", "VARCHAR(80) DEFAULT ''"),
            ("light_grade", "VARCHAR(40) DEFAULT ''"),
            ("beauty_level", "VARCHAR(12) DEFAULT ''"),
        ],
        "characters": [
            ("prompt_json", "TEXT DEFAULT '{}'"),
            ("portrait_mode", "VARCHAR(20) DEFAULT 'sheet'"),
            ("gen_mode", "VARCHAR(24) DEFAULT 'auto'"),
            ("voice", "VARCHAR(80) DEFAULT ''"),
            ("face_lock_path", "TEXT DEFAULT ''"),   # 角色级默认脸锁：钉死 IPAdapter 参考版本，100% 一致性
        ],
        "scenes": [("prompt_json", "TEXT DEFAULT '{}'"),
                   ("anchor_path", "TEXT DEFAULT ''"),
                   ("set_key", "VARCHAR(80) DEFAULT ''"),
                   ("set_canon", "TEXT DEFAULT ''")],
        "props": [("prompt_json", "TEXT DEFAULT '{}'"),
                  ("anchor_path", "TEXT DEFAULT ''")],   # 【#422】道具锚点（手动上传/指定）
        "tasks": [("project_id", "INTEGER")],
        "shots": [
            ("action_beats_json", "TEXT DEFAULT '[]'"),
            ("transition_in", "VARCHAR(24) DEFAULT ''"),
            ("beat", "VARCHAR(16) DEFAULT ''"),
            ("task", "VARCHAR(16) DEFAULT ''"),
            ("state", "VARCHAR(80) DEFAULT ''"),
            ("posture_json", "TEXT DEFAULT '{}'"),
            ("char_looks_json", "TEXT DEFAULT '[]'"),
            ("solo_prompts_json", "TEXT DEFAULT '[]'"),
            ("atmosphere", "TEXT DEFAULT ''"),
            ("mood_tags_json", "TEXT DEFAULT '[]'"),
            ("vfx_type", "VARCHAR(30) DEFAULT 'none'"),
            ("vfx_note", "TEXT DEFAULT ''"),
            ("key_frame_prompt", "TEXT DEFAULT ''"),
            ("prompt_template_id", "INTEGER"),
            ("screen_direction", "VARCHAR(24) DEFAULT ''"),
            ("composition_anchor", "TEXT DEFAULT ''"),
            ("prev_summary", "TEXT DEFAULT ''"),
            ("next_goal", "TEXT DEFAULT ''"),
            ("continuity_guidance", "TEXT DEFAULT ''"),
            ("cut_reason", "TEXT DEFAULT ''"),
            ("scene_intent", "TEXT DEFAULT ''"),
            # 【#329】镜头级"入口/出口"状态：上一镜结尾的可见状态 = 本镜入口，
            # 本镜结尾 = 下一镜入口。_cn 是给分镜页中文展示用的同一句话。
            ("entry_state", "TEXT DEFAULT ''"),
            ("exit_state", "TEXT DEFAULT ''"),
            ("entry_state_cn", "TEXT DEFAULT ''"),
            ("exit_state_cn", "TEXT DEFAULT ''"),
            ("ref_overrides_json", "TEXT DEFAULT '{}'"),
            ("motion_json", "TEXT DEFAULT '{}'"),
            ("light_grade", "VARCHAR(40) DEFAULT ''"),
            ("qc_status", "VARCHAR(12) DEFAULT ''"),
            ("qc_note", "TEXT DEFAULT ''"),
            ("qc_json", "TEXT DEFAULT '{}'"),
            ("candidates_json", "TEXT DEFAULT '[]'"),
            # 【#429j】组合运镜副位（≤2 种），见 Shot.camera_move2 注释
            ("camera_move2", "VARCHAR(40) DEFAULT ''"),
            ("camera_motivation", "TEXT DEFAULT ''"),
            ("impact_at", "FLOAT DEFAULT 0"),
            ("axis_left", "VARCHAR(40) DEFAULT ''"),
            ("axis_right", "VARCHAR(40) DEFAULT ''"),
            ("axis_cross", "TEXT DEFAULT ''"),
            ("light_baseline", "TEXT DEFAULT ''"),
            ("contact_kind", "VARCHAR(12) DEFAULT ''"),
            ("contact", "TEXT DEFAULT ''"),
            ("contact_at", "FLOAT DEFAULT 0"),
        ("flare", "TEXT DEFAULT ''"),
        ("fx_off", "TEXT DEFAULT ''"),
        ("camera_rig_json", "TEXT DEFAULT '{}'"),
        ("camera_rig_video", "TEXT DEFAULT ''"),
        # 【#361】合成图（资产→图生图→首帧→视频 里的第二步产物）
        ("composite_path", "TEXT DEFAULT ''"),
        # 【#369】集数卡标记（open/end/finale），空=正常镜头
        ("card_kind", "VARCHAR(12) DEFAULT ''"),
        ],
    }
    with engine.connect() as conn:
        for table, cols in additions.items():
            existing = {row[1] for row in conn.execute(
                sqlalchemy.text(f"PRAGMA table_info({table})"))}
            for col, ddl in cols:
                if col not in existing:
                    conn.execute(sqlalchemy.text(
                        f"ALTER TABLE {table} ADD COLUMN {col} {ddl}"))
        conn.commit()


def task_desc(type_: str, params: dict) -> str:
    """任务一句话中文描述（任务队列详细列表用）。"""
    p = params or {}
    eid = p.get("episode_id")
    eidx = p.get("episode_idx")
    # 优先用集号 idx：episode_id 是数据库主键，用它显示会把第 1 集（id=21）写成「第21集」
    ep = f"第{eidx}集" if eidx else (f"第{eid}集" if eid else "")
    sid = p.get("shot_id")
    sidx = p.get("shot_idx")
    shot_lbl = f"镜头 s{sidx}" if sidx else (f"镜头 #{sid}" if sid else "镜头")
    try:
        n = int(p.get("num_episodes") or 0)
    except (TypeError, ValueError):
        n = 0
    from_ = p.get("from_idx")
    m = {
        "outline": lambda: f"生成分集大纲（{n or '?'} 集）",
        "continue_outline": lambda: f"续写分集大纲（{ep or '追加 10 集'}）",
        "script": lambda: f"写{ep}剧本",
        "breakdown": lambda: f"{ep}分镜拆解",
        "refine": lambda: "润色文本",
        "rebuild_slots": lambda: "重建资产槽位",
        "portrait": lambda: f"角色「{p.get('entity_name', '')}」定妆照（Qwen 整张版式）",
        "asset": lambda: f"生成资产（{p.get('entity_type', '')}）",
        "asset_compose": lambda: f"角色「{p.get('entity_name', '')}」三视图拼版",
        "ref_redraw": lambda: "实物参考图重绘",
        "upscale": lambda: "图片超分放大",
        "polish": lambda: "资产微调重生成",
        # 2026-11-29：text_edit 一直在分发字典里跑，但漏了中文描述 →
        # 任务栏里显示裸类型名 "text_edit"，用户不知道这是什么任务
        "text_edit": lambda: "图片文字局部重绘（框内改字，框外不动）",
        "shot_frame": lambda: f"{shot_lbl} {p.get('frame_type', 'first')} 帧",
        "previz3d": lambda: f"{shot_lbl} Blender 3D previz（真机位体块）",
        "camera_rig": lambda: f"{shot_lbl} 线控运镜预览片（Blender 逐帧机位）",
        "character_white_mesh": lambda: "角色全身 3D 白模（Blender 式黏土）",
        "character_layered_mesh": lambda: "角色 MPFB 着衣（衣库衬衫/裤/鞋/发）",
        "character_blender_mesh": lambda: "角色 Blender 后处理 + 绑骨",
        "character_mpfb_body": lambda: "MPFB 参数化人体 + 标准骨架",
        "shot_video": lambda: f"{shot_lbl} i2v 视频",
        "shot_retake": lambda: (f"{shot_lbl} 区间重拍 "
                                f"{p.get('start', 0)}s–{p.get('end', 0)}s"),
        "shot_talk": lambda: f"{shot_lbl} 口型说话（InfiniteTalk，耗时较长）",
        "shot_chain": lambda: "末帧接力首帧（承上一镜）",
        "shot_extend": lambda: f"镜头 #{p.get('shot_id', '?')} 镜内延长",
        "grid9": lambda: "九宫格故事板",
        "scene_anchor": lambda: "场景锚图补齐（45° iso 布局图→设锚）",
        "tts": lambda: f"{ep}台词配音（edge-tts）",
        "stitch": lambda: f"{ep}成片合成（拼接/混音/烧字幕）",
        "edit_render": lambda: f"{ep}剪辑工程成片（逐段 conform → 拼接/混音/字幕）",
        "batch_frames": lambda: f"{ep}批量首帧（链式接力）",
        "batch_transitions": lambda: f"{ep}批量转场镜（场景切换边界双帧过渡）",
        "batch_videos": lambda: f"{ep}批量视频",
        "rechain_from": lambda: f"{ep}向后重链（从 s{from_ or 1} 起）",
        "full_pipeline": lambda: f"{ep}一键全流程（首帧→视频→配音→剪辑→成片）",
        "export_jianying": lambda: f"{ep}导出剪映草稿",
        "export_fcpxml": lambda: f"{ep}导出 FCPXML",
    }
    fn = m.get(type_)
    return fn() if fn else type_


def task_to_dict(t: TaskRecord) -> dict:
    # params 只解析一次：task_to_dict 会被 SSE 每条进度事件调用（28 镜重链 = 上千次），
    # 之前 json.loads 同一串解析两遍，纯浪费
    params = json.loads(t.params_json or "{}")
    return {
        "id": t.id, "type": t.type, "status": t.status, "progress": t.progress,
        "stage": t.stage, "desc": task_desc(t.type, params),
        "params": params,
        "result": json.loads(t.result_json or "{}"), "error": t.error,
        "model_key": t.model_key, "vram_gb": t.vram_gb,
        "created_at": str(t.created_at),
        # 已跑多久：H3 在 8G 上单条能跑 10-30 分钟、进度长时间停在 0.3，
        # 没有 elapsed 用户只能以为"卡死了"（2026-11-26 #365 现场）
        "started_at": str(t.started_at) if t.started_at else None,
    }


def snapshot_and_selfcheck(keep: int = 6) -> None:
    """启动时给数据库留快照，并检查"库空但磁盘有项目目录"这种静默事故。

    2026-12-07 现场：某次外部清理把 data/projects/6 整个移进回收站，同时
    drama_studio.sqlite3 被换成一份 11-29 的旧库（projects 表 0 行）。
    后端一切正常启动，所有接口 200，但 /api/projects 返回 []、资产页全空，
    磁盘上的角色/场景/道具图其实都还在——纯靠人眼对比才发现。
    两个动作：① 每次启动落一份 db 快照，库被覆盖时有最近一份可回滚；
    ② 项目表为空而 assets 目录仍有项目文件夹时打 ERROR 日志，不再静默。
    """
    import sqlite3
    import time
    from .config import ASSETS_ROOT, DB_PATH
    try:
        cur = sqlite3.connect(str(DB_PATH))
        n_rows = 0
        for _t in ("projects", "shots", "asset_images"):
            n_rows += cur.execute(f"select count(*) from {_t}").fetchone()[0]

        bdir = DB_PATH.parent / "backups"
        bdir.mkdir(exist_ok=True)
        olds = sorted(bdir.glob("db_*.sqlite3"))
        need = True
        if olds:
            last = olds[-1]
            # 半小时内且文件大小一致，认为库没动过，不重复落盘
            if last.stat().st_size == DB_PATH.stat().st_size and \
                    time.time() - last.stat().st_mtime < 1800:
                need = False
        if need and n_rows > 0:
            dst = bdir / f"db_{time.strftime('%Y%m%d_%H%M%S')}.sqlite3"
            with sqlite3.connect(str(dst)) as out:
                cur.backup(out)
            olds = sorted(bdir.glob("db_*.sqlite3"))
            for old in olds[:-keep]:
                try:
                    old.unlink()
                except OSError:
                    pass
            print(f"[startup] 数据库快照 -> {dst.name}")

        n_proj = cur.execute("select count(*) from projects").fetchone()[0]
        cur.close()
        if n_proj == 0 and ASSETS_ROOT.exists():
            dirs = sorted(d.name for d in ASSETS_ROOT.iterdir() if d.is_dir())
            if dirs:
                print(f"[startup][ERROR] projects 表为空，但 {ASSETS_ROOT} 下仍有项目目录 {dirs}"
                      f"——极可能是数据库被旧版本覆盖了，先看 data/backups/ 回滚，别急着重建项目")
    except Exception as e:  # 自检失败绝不能挡住服务启动
        print(f"[startup] 快照/自检跳过：{e}")
