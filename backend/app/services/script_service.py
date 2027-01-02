"""P1 剧本服务（M2.2 方法论重构，源自 4 篇方法论）：

- 大纲：高概念公式（熟悉设定+颠覆性反差）+ 每集强钩子（第三章）
- 剧本：影视标准格式（第一章）：场号题头[内/外][日/夜] + △可视化动作 + 紧凑对白
  + 【音效】【字幕】 + (V.O.)/(O.S.)，禁止心理描写
- 拆解：规则解析剧本（零 LLM，稳）→ 分场景拆镜（第一章导演切镜 8 原则）
  → 资产库强制引用（消灭二次理解）→ 代码模板组装提示词（第二/四章公式，LLM 只填槽位）
- 全程温度 0.3 + 内容级校验
"""
import asyncio
import hashlib
import json
import re
from pathlib import Path

from sqlalchemy import select

from ..adapters.ollama_adapter import OllamaAdapter, _strip_think, effective_model
from ..style_presets import (_clean, QUALITY_SUFFIX, QUALITY_SUFFIX_ENV,
                             quality_suffix, single_moment,
                             assemble_character_prompt,
                             assemble_end_frame_prompt, assemble_prop_prompt,
                             assemble_scene_prompt, assemble_shot_prompt, get_style,
                             strip_design_spec,
                             style_lock_for, lifelike_tokens, shot_style_short)
from .model_vocab import model_tokens, predict_video_family   # 模型提示词库（组装期按预判的下游模型组词）
from .action_vocab import detect_action, action_tokens   # 打斗词库（动作镜自动识别+编排词）
from .vfx_vocab import detect_vfx, vfx_tokens   # 特效词库（特效镜自动识别+编排词）
from .prompt_clean import clean_video_prompt, clean_image_prompt   # 提示词去重（2026-12-05）
from . import golden_structure as golden   # 爆款结构库（单集节拍表/题材五幕/镜头任务/状态账本）
from . import director_pass   # #323 导演执法层（运镜弧线/手性/落地/转场/光影）
from . import director_vocab  # 2026-12-30 导演级分镜词表 + 台词/音效硬指标
from . import shot_language   # #324 逐秒叙事 / 施法编排 / 动作分层 / 运动模糊 / 自发光分层
from . import director_thinking   # #332 导演思维：写本集/结构化拆解/切镜/单镜四层 prompt
from . import prompt_optimizer as _po0   # #350 接地比例句的唯一真源（无反向导入，不会循环）
from . import consistency_lib   # #420/#421 人物一致性：三锚点/识别点/三段式/姿态三轴
from . import direction_rules as _dr  # #428 轴线/视线/顺接：视线方向由轴位确定性派生
from . import asset_consume as _ac   # #429t persona/usage 接进提示词（闭集映射，空值零影响）

LLM_TEMP = 0.3


def _desc_skeleton(s: str) -> str:
    """把描述里的数字抹平，用来判断两句是不是"同一句话只差一个计数"。"""
    return re.sub(r"\d+", "#", (s or "").strip())


def _desc_count(s: str) -> int:
    m = re.search(r"(\d+)", s or "")
    return int(m.group(1)) if m else -1


def _merge_desc(d1: str, d2: str) -> str:
    """合并同名实体的描述，但**同义句只保留一条**。

    【#306】原来是无脑 `d1 + "；" + d2`，靠 `d2 not in d1` 去重。可是拆解占位描述
    带计数：「剧本关键道具（全片出现4次，自动晋升）」和「…（全片出现2次…）」字面
    不同，两句都留下，资产卡上就成了
    「剧本关键道具（全片出现4次，自动晋升）；剧本关键道具（全片出现2次，自动晋升）」
    ——用户看到的是同一句话说了两遍，还以为道具重了。现在按"去数字后的骨架"
    判定重复，重复时保留计数更大的那句。
    """
    parts: list[str] = [p for p in (d1 or "").split("；") if p.strip()]
    for p in (d2 or "").split("；"):
        p = p.strip()
        if not p:
            continue
        hit = next((i for i, q in enumerate(parts) if _desc_skeleton(q) == _desc_skeleton(p)), None)
        if hit is None:
            # 句子不同但已被某句包含（长句覆盖短句）时不重复追加
            if not any(p in q for q in parts):
                parts.append(p)
            continue
        if _desc_count(p) > _desc_count(parts[hit]):
            parts[hit] = p
    return "；".join(parts)[:200]

# ---------- 结构化槽位 schema（LLM 只填这些，不再自由发挥提示词） ----------

def _figure_slots_block() -> str:
    """【#419】人物形象卡的填写顺序（来自用户给的 5 张仙侠男主形象卡）。

    只做转发：顺序与必填口径都在 `look_library.FIGURE_SEQ` 一处维护，
    拆解 prompt 与资产体检读同一份，避免"提示词里写 13 项、体检只查 5 项"。
    """
    try:
        from .look_library import figure_template
        return figure_template()
    except Exception:
        return ""


def _consistency_block() -> str:
    """【#420】三张一致性图的纪律，直接写进拆解 prompt（图 03 / 图 01 / 图 04）。

    为什么放在拆解而不是只放在组装：这三个约束都是**写设定时**就该定的——
    拆解写歪了，后面组装再修也只能修字面，修不回"这个人本来该长什么样"。
    """
    return (
        "【角色一致性纪律（必须遵守）】\n"
        "1) 换场景时按三段式写：人物固定（脸型/五官/发缝刘海/肤色/服装单品/固定配饰）"
        "→ 镜头变化（景别/角度/动作/情绪/运镜）→ 场景变化（地点/时间/天气/光线/氛围色调）。"
        "人物描述放最前、权重最高，场景词放后半段，别让场景覆盖人物固定项。\n"
        "2) accessories 只填「每一镜都靠它认出这个人」的那一件配饰（如金色吊坠项链），"
        "每条镜头都要能写进提示词；武器/道具（剑柄、刀、令牌、灯笼、卷轴）**一律不许**填在这里。\n"
        "3) 同一角色跨镜只变表情、动作与镜头，脸型/发型/服装/配饰四项不动；"
        "真要修偏差也**一次只改一项**（定位问题 → 对照定妆 → 重出 → 再核验）。\n"
    )


CANDIDATE_SCHEMA = {
    "characters": [{        "name": "角色名（简体中文，如「陈默」）", "description": "身份定位+性格反差点（中文）",
        "identity": "性别,年龄段,职业/身份（英文填写，带数字年龄，如 22-year-old male, outer disciple）",
        "appearance": "身高参照+体型+年龄感，写到肩颈/锁骨/腰线（英文，如 tall and slim, graceful neck and shoulders, clean collarbone）",
        # 【#419】人物卡按参考图的顺序拆：肤色肤质 → 脸型 → 眉 → 眼 → 鼻 → 唇 → 下颌。
        # 原来只有一句 face，等于把六项压成一团，模型每镜都能自由发挥。
        "skin": "肤色+肤质（英文，如 pearl-white skin with a faint luminous sheen；冷白/暖白/麦色都写清）",
        "face_detail": "**按固定顺序**写：脸型 → 眉 → 眼(眼型+瞳色+瞳孔纹理) → 鼻 → 唇 → 下颌"
                       "（英文，如 soft oval face, straight dark eyebrows, clear peach-blossom eyes with "
                       "deep-blue iris and watery texture, slender nose bridge, thin coral lips, refined jawline）",
        "face": "上面没写到的面部记忆点：痣/疤/眉间纹等（英文填写，无则空串）",
        "hair": "发色+长度+发尾**渐变**+发丝质感+束法+刘海（英文，如 mist-blue waist-length hair, "
                "fading to silver at the tips, silky wet texture, loosely tied low, wavy long fringe）",
        "headdress": "发冠/发簪/头饰（英文填写，无则空串）",
        "clothing": "按上身-下装-鞋三段描述（英文填写，如 olive open coat over black tank top; dark pleated skirt; black boots）",
        "makeup": "妆造特点：眼妆/内眼线/面颊光泽/唇妆（英文填写，无则空串）",
        "accessories": "**固定识别点**：1 件每一镜都靠它认人的配饰（项链/玉佩/扳指/耳饰），"
                       "英文写成冠词+材质/颜色+名词（如 a gold pendant necklace）；"
                       "武器道具（剑柄、刀、令牌、灯笼）**不许**填这里；无则空串",
        "aura": "角色固有灵光/光效意象（英文，如 translucent water ribbons and tiny bubbles around him；"
                "**不是**剧情特效，无则空串）",
        "expression": "常见表情与气质（英文填写，写成五官动作如 lips pressed, gaze lowered）",
        "pose": "常态姿态（英文填写，如 hands in pockets, slight forward lean）",
        "chibi": "Q版形象特点（英文填写，无则空串）",
        "palette": "主色+辅助色（英文填写，如 olive green with black accents）",
    }],
    "scenes": [{
        "name": "场景名（简体中文，如「末班地铁车厢」「老式候车室」）", "description": "功能说明（中文）",
        "space": "空间类型+主要结构与物件（英文填写）",
        "era": "时代与风格（英文填写）",
        "elements": "关键陈设元素（英文填写）",
        "light": "光源,时段,色调（英文填写）",
        "mood": "氛围情绪（英文填写）",
    }],
    "props": [{
        "name": "道具名（简体中文，如「乘客名单」「车票」，禁止写成 system_list / bus_ticket 这类英文 key）", "description": "叙事功能（中文）",
        "category": "三选一枚举，必须按道具在本场戏里的实际作用判定，不要一律写 core："
                    "core=推动剧情转折的信物/武器（缺它剧情走不下去）；"
                    "bond=与某个角色强绑定的随身物（属性/身份标志）；"
                    "ambient=只做环境陈设、不参与情节（兵器架上的杂剑、桌椅、灯烛等）",
        "subject": "物品本体（英文填写）",
        "purpose": "剧情功能（英文填写）",
        "era": "时代标签（英文填写）",
        "details": "形状,纹理,铭刻细节（英文填写）",
        "material": "材质与色彩（英文填写）",
        "interaction": "与角色的交互方式（英文，如手指紧扣扳手；bond类必填）",
        # 【2026-12-09 #182】带字纸的牌面内容：写进这里才真的会被画在纸上
        # （design_board 用 PIL 直接渲染这段中文，不靠模型自己写）。
        # 不填的话 surface_text 只能拿道具名兜底，出图就是一张写着「乘客名单」四个字的纸。
        "text_content": "纸面/牌面上要印的中文（**带字纸必填**，其余留空串）："
                        "名单写 3-5 行「姓名 + 座位/站名 + 时间」，"
                        "票券写站名 + 票价 + 编号 + 日期，信件写称呼 + 正文首句，"
                        "合同写标题 + 双方姓名；只写纸面上真有的字，不要写描述。"
                        # 【#239】串戏源头：示例里写了具体线路号，模型就照着编「47 路」，
                        # 而本项目是地铁。地名/线路/机构名**一律从剧本里抄**，
                        # 抄不到就只写时间、编号这类中性信息，禁止自造线路号或公司名。
                        "站名/线路/机构名必须与本剧剧本一致，剧本没写就不许编造线路号，"
                        "只写时间、票价、编号即可",
    }],
}

SHOT_SCHEMA = {
    "shots": [{
        "duration": 4, "shot_size": "远景/全景/中景/近景/特写",
        "camera": "固定/缓推/拉/横摇/移/跟/升降/环绕/手持（中文）",
        "camera_move": ("固定|推|拉|移|跟|升|降|摇|环绕|旋转|甩镜|抖动|呼吸|俯仰|斜移|"
                        "遮挡|变焦眩晕|升降旋转|POV|穿梭|追随平移|背后跟拍|侧向平移|"
                        "仰拍推进|低位前冲|横向甩移|快速拉远|俯冲|环绕升空|静止特写|越肩|"
                        "对角站位|分离到同框|双人环绕|多维运动"),
        "camera_speed": "slow|normal|fast|whip",
        # 【#429j】组合运镜副位：用户口径「允许组合运镜，单个镜头组合不超过 2 种」。
        # 原来 camera_move 单值，程序根本没有"推+右摇"的表达位，拆解只能退成固定。
        # 下游 _camera_motion_seg 渲染成 "dolly in, then pan right"；审计在
        # camera_library.audit（同场景连固定 / 固定占比 / 覆盖率）。
        "camera_move2": "（可空）第二段运镜，取值同 camera_move；只有一段表达不完时才填，"
                        "且必须是同一动机的延续（推+右摇＝边靠近边转向）。一镜最多两段",
        "camera_dir": "left|right|up|down|in|out（无位移则空串）",
        "framing_start": "起幅景别（中文，如全景）",
        "framing_end": "落幅景别（中文，如近景；固定镜头可与起幅相同）",
        "camera_angle": "平视|俯拍|仰拍|过肩|POV|航拍|斜角",
        # 【2026-12-09】动机性运镜：运镜不是装饰，是"被画面里的东西带动的"。
        # 逼着 LLM 写这条，等于逼它先想清楚"为什么动"，写不出就是没动机、该固定。
        "camera_motivation": "这一镜镜头为什么动（**中文**，只能写画面内的由头，如 "
                             "他抬手时镜头跟着抬起/她转头看向门口，镜头随之摇过去/"
                             "信封被抽出的瞬间推近；镜头固定则空串）",
        # 【2026-12-09】冲击力设计：命中时刻。顿帧/闪白/震屏要精确对齐这一帧，
        # 靠提示词说"很有冲击力"没用，模型逐帧生成没有帧间节奏的概念。
        "impact_at": "命中的那一瞬在第几秒（数字，仅打斗/碰撞/打击镜填，如 1.8；"
                     "其他镜填空串。这是顿帧和闪白对齐的时间点）",
        "focal_length": "24mm/35mm/50mm/85mm（可空）",
        "focus_transition": "none|rack-focus|pull-focus|follow-focus",
        # 【2026-12-09】接触动力学：这一镜的"受力"是什么。和 impact_at（打击命中）
        # 分开：那个配闪白震屏，这个配下沉/回弹/卡顿，两者不同时启用。
        "contact_kind": "none|grip|weight|open（本镜核心接触的力学类型："
                        "grip=抓/攥/掐/拽/按住；weight=落地/坐下/跪下/摔倒/砸下/踩实；"
                        "open=推门/掀盖/拔刀/拉抽屉；无接触填 none）",
        "contact": "接触动力学（中文）：谁碰谁、碰哪个部位、力往哪个方向去、"
                   "受力方身体怎么跟着动（如 陈默右手攥住司机左腕，指节陷进皮肤，"
                   "司机小臂被拽向车窗、肩膀跟着转）。无接触填空串",
        "contact_at": "接触发生在第几秒（数字；无接触填空串）",
        "blocking": "人物在画面中的位置关系（中文，如 左侧男人、右侧女人、中间茶几）",
        # 【#332】导演思维：切这一刀的理由必须写在卡上，写不出就是"只是好看"的镜头。
        # 与 camera_motivation 分开——那条是"镜头为什么动"，这条是"为什么切到这一镜"。
        "why": "切这一刀的理由（中文 ≤12 字，从五问里挑最硬的那条：揭示信息/"
               "情绪转折/空间关系/节奏打断/观众判断变化；禁止写“好看/氛围/电影感”）",
        "scene_intent": "本场意图（中文 ≤30 字：这场戏讲什么 + 观众该感受到什么；"
                        "**只在该场第 1 镜填**，其余留空字符串）",
        # 【2026-12-09】180 度轴线：一场戏里"谁在左谁在右"是**场景级常量**，
        # 每镜都写会互相打架（正是跳轴的来源），所以只让每场第一镜填，程序继承。
        "axis_left": "本场画面左侧固定站谁（**中文角色名**；只在该场第 1 镜填，"
                     "其余镜头留空字符串，程序会自动继承）",
        "axis_right": "同 axis_left，画面右侧固定站谁（只在该场第 1 镜填，其余留空）",
        "axis_cross": "越轴由头（中文。只有本镜**故意**让两人左右互换时才填，"
                      "如 切进陈默主观视角/两人关系在这一刻逆转；守轴线一律留空）",
        # 【#428】视线方向：轴线规律里"两人朝哪边看"必须有字段可落，否则只是提示词里的一句好话。
        # 实测 P47 56 镜里只有 2 镜有值——因为 schema 里没有这个键，模型无处可写。
        # 口径：单人镜写 facing_left / facing_right（人物在画面里朝哪边看）；
        # 双人对话镜写 both_face_each_other（两人对视，左看右、右看左）；
        # 背对镜头写 away。同场同一角色方向必须前后一致，要改只能靠 axis_cross 声明。
        "screen_direction": "本镜人物的视线方向（facing_left|facing_right|both_face_each_other|away；"
                            "单人镜写朝画面哪边看，双人对话镜写 both_face_each_other，背对镜头写 away）",
        # 【2026-12-08】体位硬字段：Qwen 在 wide 镜里对"坐着"这类体位几乎不服从
        # （项目 7 s2 该坐着被门声惊到，反复重跑都是站姿/扭身）。文字描述进 action
        # 会被动作从句淹没，必须单独占一个字段，组装时前置到动作之前当构图约束。
        "posture": "每个入镜角色在这一镜的体位（对象，键=角色名，值只能取 sit|stand|kneel|crouch|lie|run|walk|lean 之一，如 {\"林默\": \"sit\", \"乘客\": \"stand\"}；多人镜每人都要写）",
        # 【#421】图 02「建立表情动作库」的三轴。与 posture 分工：
        # posture 是"坐着还是站着"（体位，跨题材通用），这三轴是"站着的时候是哪一格"
        # （转向/手势/站法，刻画人物性格）。**可以留空**——不是每镜都需要强调，
        # 填了就会进首帧动作段；空着程序不注入，也不会退回默认档硬塞。
        "pose_axis": "人物姿态三轴（对象，三个键都可空串，不填就留空对象 {}）："
                     "head=头部角度（face_on 正视 / head_turn 转头 / profile 侧面，"
                     "只在需要侧脸或回头的镜头填）；"
                     "gesture=手势（pocket 插兜 / chin 抬手思考 / explain 摆手说明）；"
                     "body=全身动作（upright 挺拔站姿 / observe 侧身观察 / gaze 优雅凝视）。"
                     "如 {\"head\": \"head_turn\", \"gesture\": \"pocket\", \"body\": \"upright\"}",
        "character_path": "人物活动轨迹（中文，如 从左边缘走到柜台前再转向镜头；无位移则空串）",
        "end_action": "动作结束时的姿态（中文，供尾帧使用）",
        "characters": ["入镜角色名，必须引用资产清单或新增候选"],
        "props": ["道具名"],
        "dialogue": "该镜头台词原文（无则空串）", "sfx": "【音效】内容（无则空串）",
        "subject_action": "谁在做什么，客观具体可视觉化（**中文**，禁止抽象形容词）",
        "light": "本镜头光影（中文，如 冷蓝月光从车窗斜切进来）",
        # 【2026-12-09】光影连续性：和轴线同一个道理——主光方向与色温是**场景级常量**。
        # 逐镜自由写光位，观众看到的就是"光从左边来，切一镜又从右边来"，空间立刻散架。
        "light_baseline": "本场主光基线（中文，一句话写死 主光方向+色温+明暗反差，"
                          "如 冷蓝光从左上方斜切、暗部压深；**只在该场第 1 镜填**，"
                          "其余镜头留空字符串，程序会自动继承）",
        "composition": "构图与角度（**中文**，如 过肩、仰视、三分构图）",
        "beat": "叙事拍点：hook|pressure|escalation|turn|peak|cliffhanger|atmosphere（按留存波形分配，见拆解要求）",
        "task": "镜头叙事任务（一镜一事）：establish|reveal|action|reaction|insert|transition（必填）",
        "state": "本镜结束时的持久状态（中文关键词即可，如 流血/湿透/攥着刀/跪地；无则空串，供跨镜继承）",
        "transition_in": "hard_cut|match_cut|whip_pan|object_pass|light_flash|dissolve（与上一镜的转场方式）",
        "atmosphere": "本镜头氛围描述（**中文**，如 阴冷黎明的办公室、蓝色冷影；无则空串）",
        "vfx_type": "none|slow_motion|time_freeze|glow|energy|explosion|lightning|rain|fog|petals|light_rays|wind|shatter|water|flashback（无特效填 none；每镜最多 2 种）",
        "vfx_note": "特效描述（**中文**：特效是什么+触发时机+环境反应，如 金光在反击瞬间炸开，照亮地面；无特效空串）",
        # 【2026-12-09】镜头光晕：只写"强光源在哪、什么色"，不写"加个光晕"。
        # 光晕是镜片组对强光的反应，位置由镜头几何决定——模型画不出来，程序叠。
        "flare": "镜头光晕（中文）：本镜有没有强光源直射镜头、在画面哪一侧、什么颜色"
                 "（如 公交车前车灯从画面左上直射镜头，冷白蓝；无强光直射填空串）。"
                 "**不要写「加光晕/加flare」这类指令**，只写光源本身",
    }],
    "new_characters": [], "new_scenes": [], "new_props": [],
}

# 判定“这个镜头必须出尾帧”的运镜集合（位移型）
# 【#418】30 种运镜里凡会移动机位/改变构图的都算位移型，否则尾帧不会出，
# 视频只能靠首帧硬推（甩镜/俯冲/穿梭这类尤其明显）。集合由 camera_library 派生。
from . import camera_library as _cam_lib  # noqa: E402  （放在常量前，供下面派生）

MOVING_CAMERA = set(_cam_lib.MOVING) | {"推", "拉", "横摇", "竖摇", "移", "跟", "升降", "环绕", "手持"}

# 景别/角度中→英（v2v/i2v 模型只认英文，避免中文残留）。
# 2026-11-22 影视语法强化：每条=「术语 + 可见构图后果」双锚点（Domer/AeliaVision
# 摄影机语言指南方法论）——只给术语时模型随机发挥，后果短语把取景钉死。
SHOT_SIZE_EN = {
    # 【#347】全景/远景加**量化占位**：原来只写 "full body visible with breathing room"，
    # 模型无从判断"多大算全景"，P21 s14 把一个人画成占画高 38%（贴进场景里的小人），
    # s17 把怪物纵向拉长、头高过货架。s13 那条 "less than one-fifth of the frame height"
    # 是唯一从没出过比例错的写法 —— 把比例写成数字，模型才知道往哪放。
    "远景": "extreme wide shot, the character is less than one-fifth of the frame height, "
            "environment dominates the frame",
    # 【#349】原来写 "spans about three quarters of the frame height, head near the top
    # edge and feet near the bottom edge" —— 站姿专属，遇到滑坐/蜷缩的镜会逼模型拉长身体
    # 去够画幅上下边（"人比收银台还长"）。改成不指定占比、只要求按真实比例不拉伸，
    # 与 `_SIZE_ANCHOR["全景"]` 同一口径。
    "全景": "wide establishing shot from a distance, the figure is small and occupies less than "
            "one third of the frame height, the character's whole body from head to feet inside "
            "the frame with margin above and below, the environment dominating the picture, "
            "life-size proportion, not stretched to the frame edges, "
            "blocking and spatial context readable",
    "中景": "medium shot, framed from the waist up, body language readable",
    "中全景": "cowboy shot, from mid-thigh up, the character fills two thirds of the frame height, hands at the sides",
    "中近景": "medium close-up, framed from the chest up, facial expression prominent",
    "近景": "medium close-up, chest and face fill most of the frame",
    "特写": "close-up, face fills the frame, subtle micro-expression visible",
    "大特写": "extreme close-up on a single detail, shallow depth of field, tactile texture",
}
ANGLE_EN = {
    "平视": "eye-level camera, natural grounded human perspective",
    "俯拍": "high angle looking down, subject feels observed and vulnerable",
    "仰拍": "slight low angle looking up, subject visually dominant",
    "过肩": "over-the-shoulder framing, viewer placed behind the character",
    "斜角": "dutch angle, horizon tilted about 20 degrees, unease",
    # 【#425d】贴脸镜专用：同场景连出多张近景/特写时，全给"平视正脸"等于一叠证件照。
    # 这一档把人物转过去 45 度，并要求头后仍有环境（定妆照是棚拍白底，转过去才逼得出来）。
    "侧45": "three-quarter view, face turned about 45 degrees from camera, cheekbone and "
           "jawline visible, head and shoulders angled away from the lens, environment "
           "visible behind the head, not a plain studio backdrop",
    "航拍": "bird's-eye view from directly above, geographic clarity",
    "POV": "first-person POV shot, immediate surroundings at frame edge",
    "主观": "first-person POV shot, immediate surroundings at frame edge",
}
# 机位短词（导演台按钮专用）：首帧短模板只有 77 token 预算，
# 机位只留"能被模型直接执行"的构图词，不带心理释义从句
ANGLE_SHORT = {
    "平视": "",
    "俯拍": "high-angle shot",
    "仰拍": "low-angle shot",
    "过肩": "over-the-shoulder shot",
    "斜角": "dutch angle",
    "侧45": "three-quarter view, head turned 45 degrees, environment behind the head",
    "航拍": "aerial view from directly above",
    "POV": "POV shot",
    "主观": "POV shot",
}
# 焦段词典（BFA/Domer 镜头语言）：焦距决定空间关系与透视，不是装饰词
LENS_EN = {
    "24mm": "24mm wide-angle lens, expanded space, slight edge distortion",
    "35mm": "35mm lens, natural documentary perspective",
    "50mm": "50mm lens, balanced human perspective, minimal distortion",
    "85mm": "85mm lens, compressed background, flattering facial perspective",
    "135mm": "135mm telephoto lens, strong compression, subject isolated from background",
}
# 视频 i2v 运动稳定性约束（Alibaba 官方 Wan I2V 指南：图定义实体/场景，文只管运动；
# 稳定词是必须的——模型默认倾向抖动与脚部滑移）
MOTION_STABILITY = ("smooth natural motion, stable framing, no jitter, no morphing, "
                    "no sudden speed changes, feet and objects do not slide, "
                    "one primary camera move per shot")


def _en_lens(v: str) -> str:
    """focal_length 槽位 → 带透视后果的镜头短语；未知值返回空串。"""
    v = (v or "").strip()
    if not v:
        return ""
    return LENS_EN.get(v, LENS_EN.get(f"{v.replace('mm', '')}mm", ""))


# ---------- 运动动作控制（2026-11-22 新模块：把"做什么"升级为"怎么做"） ----------
# 方法论（PoseGuide + 微表情 + 次级运动）：静态姿态=身体姿态+肢体细节（手级）+表情状态+视线方向；
# 视频运动=主动作幅度限定+次级联动（发丝/衣角/呼吸等物理规律的可见证据）。
_INTENSITY_EN = {"subtle": "subtle, minimal amplitude", "natural": "natural amplitude",
                 "strong": "broad, deliberate amplitude"}


def _motion_image_tokens(motion: dict) -> str:
    """运动动作控制 → 首帧/尾帧静态姿态 token。"""
    if not isinstance(motion, dict):
        return ""
    parts = []
    if _clean(motion.get("posture")):
        parts.append(f"body posture: {_clean(motion['posture'])}")
    if _clean(motion.get("gesture")):
        parts.append(f"hand action: {_clean(motion['gesture'])}")
    if _clean(motion.get("expression")):
        parts.append(f"facial state: {_clean(motion['expression'])}")
    if _clean(motion.get("gaze")):
        parts.append(f"gaze: {_clean(motion['gaze'])}")
    return _clean(", ".join(parts))


def _motion_video_tokens(motion: dict) -> str:
    """运动动作控制 → 视频运动 token：主动作 + 幅度 + 次级联动。"""
    if not isinstance(motion, dict):
        return ""
    parts = []
    for k in ("posture", "gesture", "expression", "gaze"):
        if _clean(motion.get(k)):
            parts.append(_clean(motion[k]))
    inten = _INTENSITY_EN.get(motion.get("intensity", ""), "")
    if inten:
        parts.append(f"action amplitude: {inten}")
    if _clean(motion.get("secondary")):
        parts.append(f"secondary motion: {_clean(motion['secondary'])}")
    return _clean(", ".join(parts))


def _camera_motion_seg(move: str, direction: str = "", speed: str = "",
                       framing_start: str = "", framing_end: str = "",
                       motivation: str = "", rig: dict | None = None,
                       move2: str = "") -> str:
    """运镜向量 → 英文段（统一版，两处组装共用）。

    环绕默认限幅 <45°（全环绕必甩出参照系）、手持带 subtle drift（手持≠乱晃）。
    #172 起多带一个"动机"：告诉模型**是什么在带动镜头**。扩散模型对
    "dolly in" 这种纯参数指令只当装饰，给上由头（他的手抬起来 / 她转头看向门）
    之后，运镜才会和画面里的动作咬合，而不是自顾自地推。

    #213：本镜挂了线控 spec 时**整段让位**——spec 里已经有距离/高度/缓动/时长，
    再叠一句 "dolly in" 就是同一件事说两遍，而且"推"这种归类词比数值更含糊，
    模型通常只会抓住它、把精确参数当装饰。动机仍保留（它解释因果，不与参数重复）。

    【#429j】`move2` = 组合运镜的第二段（≤2 种，用户口径见 camera_move2 注释）。
    上一轮取证发现：运镜库 35 种、真实拆解只用 3 种（固定 61%），
    根因之一就是 camera_move 单值、程序没有"推+右摇"的表达位。
    第二段接在主体运动之后、框定之前——先"怎么动"、再"接着怎么动"、最后"停在哪个景别"。
    """
    def _seg_of(mv: str) -> str:
        return _cam_lib.motion_en(mv, speed, direction) if mv else ""

    if rig:
        from . import camera_rig as _cr
        seg = _cr.prompt_en(rig, framing_start=_en_size(framing_start) if framing_start else "",
                            framing_end=_en_size(framing_end) if framing_end else "")
        if seg:
            if move2:
                _s2 = _seg_of(move2)
                if _s2:
                    seg += f", then {_s2}"
            if motivation:
                seg += f", the move is triggered by {motivation}"
            return seg
        # 【#323】线控 rig 存在但渲染不出可用段（空 rig / 只有默认值）时，
        # 旧版直接把整段运镜吞掉 —— 现场 s6/s13 都是"写了推、视频提示词里没有 camera"。
        # 这里退回向量版，宁可给一句常规推镜，也不要让镜头语言凭空消失。
    if not move or _cam_lib.resolve(move) in ("", "固定"):
        # 主运镜是固定但配了副运镜时，副运镜就是唯一运动来源，不能一起吞掉
        _only2 = _seg_of(move2) if move2 else ""
        if _only2:
            seg = _only2
            fs0 = _en_size(framing_start) if framing_start else ""
            fe0 = _en_size(framing_end) if framing_end else ""
            if fs0 and fe0:
                seg += (f", framed as {fs0}" if fs0 == fe0 else f", from {fs0} to {fe0}")
            elif fs0 or fe0:
                seg += f", framed as {fs0 or fe0}"
            if motivation and re.search(r"[\u4e00-\u9fff]", motivation):
                pass  # 主运镜是固定时没有对应的动机表，保留原动机不动
            if motivation:
                seg += f", the move is triggered by {motivation}"
            return seg
        return ""
    # 【#418】运镜向量统一走 camera_library：30 种运镜（含甩镜/旋转/俯仰/斜移/遮挡/
    # 希区柯克变焦/POV/穿梭/低位前冲/环绕升空/越肩/双人环绕…）都在那里有英文口径，
    # 旧 10 词的写法由 LEGACY_EN 原样保留，避免既有镜头卡的提示词整体变脸。
    seg = _cam_lib.motion_en(move, speed, direction)
    if not seg:
        return ""
    # 【#429j】组合运镜第二段：接在主体运动后，读作 "dolly in, then pan right"
    if move2:
        _s2 = _seg_of(move2)
        if _s2 and _s2 != seg:
            seg += f", then {_s2}"
    # #323：中文动机在英文模板里是噪音（实测 s13 输出 "triggered by 开场先交代空间"），
    # 而且"开场"这套动机被中段镜头复用时解释不了任何事——有 CJK 就换成本镜真由头。
    if motivation and re.search(r"[\u4e00-\u9fff]", motivation):
        motivation = director_pass._MOVE_EN_MOTIVE.get(move, "")
    # 2026-12-05：起止景别相同时还写 "from X to X"，等于把同一段景别描述写两遍
    # （现场 s10："from medium shot, framed from the waist up, body language readable
    #   to medium shot, framed from the waist up, body language readable"）。
    # 同景别没有"推拉景别"这回事，只留一次静态框定。
    fs = _en_size(framing_start) if framing_start else ""
    fe = _en_size(framing_end) if framing_end else ""
    if fs and fe:
        seg += (f", framed as {fs}" if fs == fe else f", from {fs} to {fe}")
    elif fs or fe:
        seg += f", framed as {fs or fe}"
    # 动机放在最后：先给"怎么动"，再给"为什么动"，模型按顺序读，动机成了
    # 这次运动的因果尾巴，不会被前面的速度词吃掉。
    if motivation:
        seg += f", the move is triggered by {motivation}"
    return seg


def _en_size(v: str) -> str:
    return SHOT_SIZE_EN.get((v or "").strip(), (v or "").strip())


# 机位别名：本地模型并不守 `camera_angle` 的枚举，实测给出过「低角」「高角」
# 「平拍」「正拍」这些不在表里的写法。旧行为是查不到就原样输出，
# 于是英文提示词里直接出现中文「低角」（P24 s6 现场）。
_ANGLE_ALIAS = {
    "低角": "仰拍", "低机位": "仰拍", "仰视": "仰拍", "低角度": "仰拍",
    "高角": "俯拍", "高机位": "俯拍", "俯视": "俯拍", "高角度": "俯拍",
    "平拍": "平视", "正拍": "平视", "正面": "平视", "水平": "平视",
    "斜拍": "斜角", "荷兰角": "斜角", "倾角": "斜角",
    "肩后": "过肩", "过肩镜": "过肩", "主观镜头": "POV",
}


def _en_angle(v: str) -> str:
    a = (v or "").strip()
    a = _ANGLE_ALIAS.get(a, a)
    if a in ANGLE_EN:
        return ANGLE_EN[a]
    # 表里没有、也不是别名：宁可不出机位词，也不往英文提示词里灌中文
    return "" if any("\u4e00" <= ch <= "\u9fff" for ch in a) else a


def _s(v) -> str:
    """拆解字段归一成字符串。

    本地模型对小字段的类型并不稳定：`sfx` 实测返回过 ["雨声","电流声"]、
    `mood_tags` 有时是逗号串有时是 list。任何下游的 `" ".join(...)` 或
    `in` 判断都会因为一个 list 直接抛 TypeError（实测崩在 0.95 进度，
    前面整轮拆解算力全废）。
    """
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple, set)):
        return "，".join(_s(x) for x in v if x is not None)
    if isinstance(v, dict):
        return "，".join(_s(x) for x in v.values() if x is not None)
    return str(v)


def _to_impact_at(v, duration: int) -> float:
    """命中时刻归一：LLM 可能给 "1.8" / "1.8s" / "第2秒" / ""。

    解析不出来、或者落在镜头时长之外，一律返回 0 —— 0 的意思是"交给程序按
    duration*0.55 自动取"。宁可自动，也不要拿一个错的时间点去做顿帧，
    那会让顿帧卡在完全没有冲突发生的画面上。
    """
    m = re.search(r"\d+(?:\.\d+)?", _s(v))
    if not m:
        return 0.0
    try:
        t = float(m.group())
    except (TypeError, ValueError):
        return 0.0
    dur = max(1, int(duration))
    if t <= 0 or t >= dur:
        return 0.0
    return round(t, 2)


def _balance_json(raw: str) -> str | None:
    """把被截断的 JSON 补全成合法串：闭合未结束的字符串、丢掉悬空键值、补齐括号。

    本地 4B 模型输出长 JSON（分镜 12~18 镜）时经常写到上下文上限被切断，
    典型报错 `Unterminated string starting at ...`。整批任务因此失败太亏——
    已经写完的镜头是完整的，能救回来就不该全丢。
    """
    stack, in_str, esc = [], False, False
    for ch in raw:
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
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
    out = raw
    if in_str:
        out += '"'
    # 悬空 "key": 或 "key": 值残缺：砍掉最后一个逗号之后的碎片
    out = out.rstrip()
    out = re.sub(r',\s*$', '', out)
    out = re.sub(r',\s*"[^"]*"\s*:?\s*$', '', out)
    out = re.sub(r'"\s*:\s*$', '"', out)
    for opener in reversed(stack):
        out += "}" if opener == "{" else "]"
    return out


def _salvage_json(raw: str) -> dict | None:
    """截断 JSON 抢救：①先直接补齐括号；②再从后往前找完整对象边界切一刀再补。"""
    cand = _balance_json(raw)
    if cand:
        try:
            v = json.loads(cand)
            if isinstance(v, dict):
                return v
        except json.JSONDecodeError:
            pass
    # 正向扫一遍记录"括号栈回到空"的位置（完整对象的收尾点），从后往前试
    stack, in_str, esc, cuts = [], False, False, []
    for i, ch in enumerate(raw):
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
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
            if not stack:
                cuts.append(i)
    for i in reversed(cuts[:-1] if cuts else []):
        frag = _balance_json(raw[:i + 1])
        if not frag:
            continue
        try:
            v = json.loads(frag)
            if isinstance(v, dict):
                return v
        except json.JSONDecodeError:
            continue
    return None


def _extract_json(text: str) -> dict:
    text = _strip_think(text).strip()
    if text.startswith("```"):
        text = text.split("```")[1].lstrip("json").strip()
    start = text.find("{")
    if start < 0:
        raise ValueError("LLM 输出中未找到 JSON 对象")
    end = text.rfind("}")
    body = text[start:end + 1] if end > start else text[start:]
    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        # 被截断（最常见）/尾逗号/单引号之类：先抢救完整对象
        fixed = _salvage_json(body)
        if fixed is not None:
            return fixed
        raise



def _flatten_slots(entity: dict) -> str:
    """槽位 → 英文外貌/概念短句（用于镜头提示词的角色外貌引用）。

    【#419】补 skin / face_detail（只取前 3 段）与 headdress：镜头提示词里没有"肤+五官"
    就等于每镜重新长一张脸——image_prompt 的角色串是首帧里唯一的人物外观来源。
    """
    keys = ("identity", "appearance", "skin", "face_detail", "hair", "headdress",
            "clothing", "expression")
    out = []
    for k in keys:
        v = _clean(entity.get(k))
        if not v:
            continue
        if k == "face_detail":  # 六项全塞会顶掉服装与动作，取前三段（脸型/眉/眼）
            v = ", ".join([x.strip() for x in v.split(",")][:3])
        out.append(v)
    return ", ".join(out)


_NONHUMAN_RE = re.compile(
    r"monster|creature|faceless|no face|no facial|undead|corpse|claw|bony|"
    # 【#420】原来是裸 `pale skin`——它把"冷白皮的人类"整类打成非人：图 45 男主的
    # 身份锚点第一条就是"冷白肤色"，喂进 `_char_short` 后整段被换成
    # "the claws and hands are bare bone… no robotic arm…"（实测），人直接变成骨爪怪物。
    # 非人的苍白必须是**带灰/蓝/绿的无血色**，普通冷白皮不算。
    r"pale (?:grey|gray|blue|green|dead) skin|灰白皮肤|灰皮肤|"
    r"灰色皮肤|怪物|灰人|无脸|无五官|骨爪|无皮|非人|"
    # 【P45·2026-12-29】英文 identity 写 `non-human, ageless, sea spirit` 时旧表一处都不命中，
    # 于是走了人类模板：P45 ep1 s1 的水鬼被配上 `light warm skin tone` 画成一个有皮肤的女人。
    r"\bnon-?human\b|\bspirit\b|\bghost\b|\bwraith\b|\bapparition\b|\bphantom\b|"
    r"\belemental\b|\bdemon\b|\bbeast\b|\bskeleton\b|妖|鬼|灵体|魂魄", re.I)

# 【#388-AE】非人爪约束的两道闸（见 `_nonhuman_clause`）
_NONHUMAN_CLAUSE_MARK = "the claws and hands are bare bone"

# 【#409】物件特写的"场景槽"替换句。原来写死 `nothing of the room appears on the glass`
# （监控/手机屏幕镜的语汇），于是 P45 ep1 s13（特写 insert：断剑剑尖刺入水柱）的提示词里
# 出现"玻璃上没有房间"——一镜没有玻璃的道具，模型只能自己发明一块屏。
# 改成场景无关的写法。
_OBJ_SCENE_EN = "the set falls away into darkness behind the object"
_HUMAN_LOOK_RE = re.compile(
    r"uniform|shirt|suit|jacket|coat|dress|jacket|blazer|tie|badge|raincoat|trench|"
    r"trousers|jeans|skirt|boots|shoes|vest|sweater|hoodie"
    r"|制服|衬衫|西装|外套|大衣|警服|雨衣|夹克|皮鞋", re.I)

# 【#388-AF】"这帧根本没有人"的标记串（物件/屏幕特写专用）。
# `_NONHUMAN_RE` 里有 `no face`，物件特写写一句"不出现脸"就会被当成非人镜，
# 末尾追加骨爪约束 —— s25 的骨爪人就是这么来的。凡命中本串，非人分支整段跳过。
_NO_PERSON_FRAME_RE = re.compile(
    r"no person in frame|object only|the only subject in (this|the) frame|"
    r"macro product shot", re.I)

# 【#388-AF】纯物件镜里的"人体守卫"逐个摘掉（含旧串存量的清理）
_PERSON_GUARD_RE = re.compile(
    r"(?:,\s*)?(?:anatomically correct hands|five fingers on each hand|"
    r"hands consistent with body pose|no extra limbs|catchlight in eyes|"
    r"seven-and-a-half-head-tall adult figure)\b[^,，]*", re.I)


def _strip_person_guards(p: str) -> str:
    """物件/屏幕特写：把人体守卫从句整段摘掉（它们是"该画一个人"的信号）。"""
    if not p:
        return p
    out = _PERSON_GUARD_RE.sub("", p)
    out = re.sub(r"\s*,\s*,+", ", ", out).strip(" ,")
    return out


_HUMAN_ONLY_SLOT = {
    "male", "female", "man", "woman", "boy", "girl",
    "handsome", "beautiful", "pretty", "youthful face", "delicate features",
    "light warm skin tone", "warm skin tone", "fair skin", "pale skin",
    "porcelain skin", "porcelain white skin", "glowing skin", "dewy skin",
    "narrow almond eyes", "almond eyes", "almond-shaped eyes",
    "gray irises", "grey irises", "black irises", "clear eyes",
}


def _strip_human_words(look: str) -> str:
    """【#347】非人角色的外观里不许再有"人类美颜词"。

    #342 只做了"给爪加有机约束"，没摘掉上游拼进来的
    `male, …, light warm skin tone, narrow almond eyes, gray irises`——
    于是怪物那一镜的提示词前半是帅哥、后半是骨爪，模型按前半画了个人。
    这里按**整项**过滤（不做子串替换，避免把 `grey-white skin` 这种真实设定删掉）。
    """
    parts = [p.strip() for p in (look or "").split(",") if p.strip()]
    kept = [p for p in parts if p.lower() not in _HUMAN_ONLY_SLOT]
    return ", ".join(kept)


def _nonhuman_anchor_fix(p: str) -> str:
    """【#347】非人镜里的人类人体锚要换成它自己的比例锚。

    上游守卫（`prompt_optimizer.hand_guard / proportion_guard`）是为人类写的，
    会给每一镜追加 `five fingers on each hand` 与 `seven-and-a-half-head-tall adult figure`。
    这两句落在 2 米高、四肢拉长的灰人镜里，等于**直接对抗**它自己的设定
    （卡写 `over two meters tall, elongated limbs`），P21 s17 就是被这两句一起
    拉成"拉长条的瘦人"。只加爪的约束不摘人体锚，等于没修（与 #342 同一种漏法）。
    """
    if not p:
        return p
    out = re.sub(r"seven-and-a-half-head-tall adult figure", _NH_ANCHOR_MARK, p, flags=re.I)
    out = re.sub(r"five fingers on each hand", "each claw carrying the digit count of a hand",
                 out, flags=re.I)
    # "眼里的高光"是美颜词：无脸/无眼球的怪物镜里它只会把脸往"人"上拉
    out = re.sub(r"(?:,\s*)?catchlight in eyes", "", out, flags=re.I)
    out = re.sub(r",\s*,+", ",", out)
    return out.strip(" ,")


_NH_ANCHOR_MARK = "non-human creature proportions consistent with its own design"


# 【#349/#350】接地镜的比例句：站姿的 "both feet planted with real weight" 落在"滑坐在地"
# 的镜里是硬矛盾，模型只能把腿拉长去凑一个站得住的姿势（P21 s14：人比整条收银台还长）。
# 文本的**唯一真源在 `prompt_optimizer`**（`proportion_guard` 与这里必须逐字一致，
# 否则两条路径一边有一边没有，幂等判断就失效）。
_GROUNDED_BODY = _po0.GROUNDED_BODY
_GROUNDED_FURNITURE = _po0.GROUNDED_FURNITURE
_GROUNDED_TAIL = _po0.GROUNDED_TAIL
# 上一版串的迁移器（追加型守卫自己不会更新已入库的串），见 prompt_optimizer。
_migrate_grounded = _po0.migrate_grounded_tail
_STAND_TAIL = "both feet planted with real weight"

# 【#351】脚在画内的镜要穿鞋：设定卡里根本没写鞋，"赤脚"就成了一种合法解。
_SHOE_WORDS_RE = re.compile(r"shoe|shoes|boot|boots|sneaker|loafer|sandal|footwear|slipper",
                            re.I)
_BAREFOOT_RE = re.compile(r"赤脚|光脚|赤足|裸足|barefoot|bare feet|袜", re.I)
_FEET_VISIBLE_SIZES = ("全景", "远景")


def _slot_footwear_fix(clothing: str, period: bool = True, excerpt: str = "") -> str:
    """角色卡 clothing 里"赤脚"的收口（#359 冒烟 P23 现场）。

    林尘重铸后 clothing 写成 "tattered dark robes, loose pants, bare feet" ——
    设定卡自己写了赤脚，后面 `_footwear_fix` 的"给鞋"兜底就不生效了（它见赤脚就放行），
    于是三视图和所有全景镜里这个宗门弟子都光脚踩泥。用户明确不接受"没理由的赤脚"。
    规则：剧本明写赤脚（光脚/赤足/受伤）才保留；否则把赤脚说法换成与年代配套的鞋。
    """
    c = (clothing or "").strip()
    if not c:
        return c
    if _BAREFOOT_RE.search(excerpt or ""):
        return c
    bare = re.search(r"(,|;|\s)*(bare feet|barefoot|no shoes|赤脚|光脚|赤足)", c, re.I)
    if not bare and _SHOE_WORDS_RE.search(c):
        return c
    c = re.sub(r"(,|;|\s)*(bare feet|barefoot|no shoes|赤脚|光脚|赤足)", "", c, flags=re.I)
    c = c.strip(" ,;-")
    shoe = "dark cloth boots" if period else "black leather shoes"
    return f"{c}; {shoe}" if c else shoe


def _footwear_fix(p: str, shot=None) -> str:
    """全景/远景里补一句"穿与服装配套的鞋"（幂等）。"""
    if not p or shot is None:
        return p
    if str(getattr(shot, "shot_size", "") or "") not in _FEET_VISIBLE_SIZES:
        return p
    if _SHOE_WORDS_RE.search(p):
        return p
    # 【#391】空镜没有人，写"脚上穿着配套鞋、不许赤脚"只会往画面里招人
    # （P30 s22 是阁楼空镜，提示词尾巴上却带着 no bare feet）。
    if str(getattr(shot, "characters_json", "") or "").strip() in ("", "[]", "null", "None"):
        return p
    blob = " ".join(str(getattr(shot, k, "") or "") for k in
                    ("subject_action", "composition", "state"))
    if _BAREFOOT_RE.search(blob) or _BAREFOOT_RE.search(p):
        return p
    return f"{p}, the feet are covered by shoes that match the outfit, no bare feet"

# 中文动作原文里真正"身体压在地/靠在家具上"的一族（比 `_GROUNDED_RE` 窄：
# 后者还认提示词里的 kneeling/crouching，那对"撞向垃圾桶""撞向墙壁"这类
# 站立前冲镜是误伤，只配短版"地面承重"，不该拿到"不比家具长"那句）。
_SEAT_CN_RE = re.compile(r"坐|瘫|蜷|弓着|靠墙|倚|跪|蹲|趴|伏地|撑地|躺|卧")
_SEAT_FURNITURE_RE = re.compile(r"坐|瘫|蜷|弓着|靠墙|倚")

# 通用全景锚里的占比句（要就地替换的那半句）
_ANCHOR_THIRD = "the figure is small and takes up less than one third of the frame height"
# 接地镜的更狠版：四分之一 + 前景空地板（把机位往后推，人自然变小）
_ANCHOR_QUARTER = ("the figure sits small and low in the frame, about a quarter of the frame "
                   "height, {floor} stretching between the camera and the figure")

# 【#359e】"货架/店面"只属于零售场景：这两类句子写死成通用锚，P23 荒野废墟的首帧里
# 就带着 "empty shop floor / the store interior and shelving dominate"，出来一片书架。
_RETAIL_CTX_RE = re.compile(r"店|超市|便利店|货架|商品|柜台|收银|市集|市场|摊位|药铺|"
                            r"shop|store|supermarket|shelf|shelves|counter|checkout|goods", re.I)


def _frame_fill_clause(ctx: str = "") -> str:
    """全景镜"什么在填充画面"：零售场景写货架，其余场景写环境本身。

    【#409】非零售场景原来还带一句负向 `no shop shelves, no product displays,
    no store counter`——负向词照样是"货架"的强先验，P45 ep1 s20/s21（海崖全景）的
    提示词里因此一直挂着"没有货架/收银台"，等于替模型把便利店摆在手边。
    非零售场景改成"远景里没有室内陈设"这种不点名的写法。
    """
    if _RETAIL_CTX_RE.search(ctx or ""):
        return "the store interior and shelving dominate the picture"
    return ("the surrounding environment dominates the picture, no indoor furnishings visible")


def _floor_word(ctx: str = "") -> str:
    return "empty shop floor" if _RETAIL_CTX_RE.search(ctx or "") else "empty bare ground"


def _grounded_scale(p: str) -> str:
    """接地镜把"三分之一"再收紧到"四分之一"（幂等）。

    P21 s14 实测：占比句放在全景锚里、写 "less than one third"，出图仍是 39%
    （第 14 版）、50%（第 12 版）、45%（第 10 版）—— 模型对"三分之一"这类**上界**
    当软建议，尤其画面里还有大货架时。坐在地上的人必须明显低于身边柜台台面，
    所以这一族直接降一档，并补"前景空地板"给它一个把人推远的理由。
    """
    if not p or "stretching between the camera and the figure" in p:
        return p
    if _ANCHOR_THIRD in p:
        return p.replace(_ANCHOR_THIRD,
                         _ANCHOR_QUARTER.replace("{floor}", _floor_word(p)), 1)
    return p


def _grounded_anchor_fix(p: str, shot=None) -> str:
    """把已写进提示词的站姿比例句换成接地版（幂等）。

    为什么要在收口处替换、而不是只改 `proportion_guard`：`ensure_shot_guards` 是**追加**型，
    库里 s14 的 image_prompt 早就带着上一版追加的 `both feet planted with real weight`，
    `_ratio_claimed` 因此为真、不会再追加新句，于是"改了生成函数、rebuild 三次一字不变"。
    这里按本镜动作判接地，命中就把旧句整段换掉。

    分两档：动作原文属于坐/靠/蜷一族才加"不比所坐的家具长"；躺/跪/蹲只加地面承重
    与真实体长（P21 s4 躺泥水、s11/s19 站立前冲，都不该出现"家具"字样）。
    """
    if not p:
        return p
    if not shot:
        return p
    try:
        from .prompt_optimizer import _grounded as _is_grounded
    except Exception:
        return p
    blob = " ".join(str(getattr(shot, k, "") or "") for k in
                    ("subject_action", "blocking", "state", "action"))

    def _norm(t: str) -> str:
        return re.sub(r",\s*,+", ",", t).strip(" ,")

    # 先把上一版（#349）的旧串迁到新口径：追加型守卫不会自己更新，靠这里收口。
    p = _migrate_grounded(p)

    if not _SEAT_CN_RE.search(blob):
        # 中文动作里没有接地语义，只是提示词带了 kneeling/crouching 才让 `_grounded` 为真
        # （P21 s11 撞垃圾桶、s19 撞墙，真实动作是站立前冲）。把上一轮写进去的接地尾巴
        # 还原成站姿，否则"不比所坐的家具长"会落到撞墙镜上。
        for t in (_GROUNDED_TAIL, _GROUNDED_BODY):
            if t in p:
                return _norm(p.replace(t, _STAND_TAIL, 1))
        return p
    if not _is_grounded({"action": blob}):
        return p
    # 【#351 第五轮】"缩到三分之一以下"对**坐/靠一族**还要再狠一档：
    # 通用全景锚写的是"三分之一"，实测落地仍是 39%~50%（模型把"三分之一"当软建议），
    # 而一个坐在地上的人，视觉上本来就该明显矮于身边的柜台台面。
    # 所以接地镜把前段的占比句就换成"四分之一 + 前景空地板"，把机位往后退。
    if str(getattr(shot, "shot_size", "") or "") in _FEET_VISIBLE_SIZES:
        p = _grounded_scale(p)
    # 【#359e 收口】旧提示词里已经躺着"店面/货架"字样的，按本镜场景就地改写，
    # 否则重组装只是原样保留（P23 s1 重算后仍带 "empty shop floor"）。
    try:
        ctx = " ".join(str(getattr(shot, k, "") or "") for k in
                       ("scene_name", "subject_action", "composition", "action"))
        if not _RETAIL_CTX_RE.search(ctx):
            p = re.sub(r"empty shop floor", "empty bare ground", p)
            p = re.sub(r"the store interior and shelving dominate the picture",
                       "the surrounding environment dominates the picture", p)
            p = re.sub(r"store interior[^,]*,?\\s*", "", p)
    except Exception:
        pass
    tail = _GROUNDED_TAIL if _SEAT_FURNITURE_RE.search(blob) else _GROUNDED_BODY
    has_long = _GROUNDED_TAIL in p
    has_body = (not has_long) and (_GROUNDED_BODY in p)
    if has_long:
        if tail == _GROUNDED_TAIL:
            return p
        return _norm(p.replace(_GROUNDED_TAIL, _GROUNDED_BODY, 1))
    if has_body:
        if tail == _GROUNDED_BODY:
            return p
        return _norm(p.replace(_GROUNDED_BODY, _GROUNDED_TAIL, 1))
    if _STAND_TAIL in p:
        return _norm(p.replace(_STAND_TAIL, tail))
    return _norm(f"{p}, {tail}")


def _nonhuman_clause(look: str, slots: dict) -> str:
    """【#342】非人角色的"爪"必须写明是有机的。

    P21 s17/s18/s20 三镜（怪物）连续两轮被 QC 判"多出机械手臂 / 灰色机械手"：
    提示词里只有 `long bony silver, grey claws on both hands`，"bony claws"在动漫语料里
    大量对应"机械义肢/赛博爪"，模型于是画出一条带关节的金属手臂。
    这类否定只能正向写（Qwen 的负向节点是 ConditioningZeroOut，写进负向等于没写）。

    【#347】同时摘掉人类美颜词（见 `_strip_human_words`）：只加约束不摘词，等于没修。
    """
    txt = " ".join(str(v) for v in (slots or {}).values())
    if not look or not _NONHUMAN_RE.search(txt):
        return look
    # 【#388-AE P27 ep15 s14 现场】这条兜底会自我投毒：
    # `_nonhuman_clause(x, {"_self": x})` 拿外观串本身当判据，而它的输出里就写着
    # `bare bone / grey skin / claw` —— 写回 char_looks_json 后，下一轮再读这条串，
    # 正则命中自己，于是又追加一遍，同时 `_strip_human_words` 把
    # "gaunt features / grey button-down shirt" 这类人类词一点点吃掉。
    # 调度员（人类、灰衬衫）就这样长出了一双"骨爪"，还带着 no metal / no cybernetic parts，
    # 三镜特写全被这套非人约束带偏。两条闸：
    #   ① 幂等：串里已经有这句话就不再追加；
    #   ② 人类闸：串里有明确的服装/职业/年龄词 → 这是人，不是兽人。
    if _NONHUMAN_CLAUSE_MARK in look:
        return look
    if _HUMAN_LOOK_RE.search(look):
        return look
    look = _strip_human_words(look) or look
    return (f"{look}, the claws and hands are bare bone and living grey skin, organic growth, "
            "no metal, no mechanical joints, no robotic arm, no cybernetic parts, "
            "the whole body reads as one non-human creature with consistent anatomy")


_TWOMOMENT_RE = re.compile(
    r"(?:change[sd]?\s+)?from\s+([0-9]{1,3}[:：][0-9]{2})\s+(?:to|into)\s+([0-9]{1,3}[:：][0-9]{2})",
    re.I)


def _freeze_moment(p: str) -> str:
    """【#342】把"从 A 变到 B"的双时刻句压成单帧能画的一刻（取终值）。

    P21 s24 的镜头卡写的是 `numbers on electronic screen change from 00:45 to 00:44`，
    单帧出图被画成"一块牌子上并排两个数字 00:45 / 00:44"——这帧真走进成片就是个笑话。
    单帧只能是一刻，变化交给 i2v；所以这里统一改写成 `reads B`。
    """
    if not p:
        return p
    return _TWOMOMENT_RE.sub(lambda m: f"reads {m.group(2)}", p)


def _look_of(slots: dict, base_prompt: str = "") -> str:
    """角色外貌取词：槽位优先，槽位为空则回落到角色基础设定词。

    实测教训：角色槽位没补全时，镜头提示词里角色段直接消失，底模会给你一张空镜。
    所以这里必须有兜底，并把 base_prompt 截断成可读片段（去掉画风/版式词）。"""
    look = _flatten_slots(slots or {})
    if look:
        return _nonhuman_clause(look, slots)
    bp = (base_prompt or "").strip()
    if not bp:
        return ""
    cut = bp.split(", character reference sheet")[0]
    parts = [x.strip() for x in cut.split(",")]
    # 去掉纯画风/版式词，只保留人物描述
    skip = ("style", "render", "reference sheet", "concept art", "character design",
            "8k", "highres", "masterpiece", "game cg", "unreal")
    keep = [x for x in parts if x and not any(s in x.lower() for s in skip)]
    return _nonhuman_clause(", ".join(keep[:6]), slots or {"_bp": bp})


_TAIL_STOP = {"with", "and", "of", "in", "on", "at", "under", "over", "for", "to",
              "a", "an", "the", "from", "by", "into", "onto", "is", "are"}


def _clip_words(text: str, n: int) -> str:
    """按逗号段截到不超过 n 个词（短提示词的 token 预算控制）。

    2026-12-05：原来纯按空格切，会把一个短语切成半截——实测 s10 的角色短外观
    切出 "all black suit jacket, black shirt, thin black"（thin black 后面
    本该是 tie），模型会把这半截当独立名词画进去。现在优先在逗号段边界收尾，
    只有首个短语本身就超预算时才退回词级截断并剃掉悬空虚词。
    """
    text = (text or "").strip()
    if not text:
        return ""
    segs = [s.strip() for s in text.split(",") if s.strip()]
    out, cnt = [], 0
    for seg in segs:
        w = len(seg.split())
        if out and cnt + w > n:
            break
        out.append(seg)
        cnt += w
        if cnt >= n:
            break
    if not out:
        words = text.split()[:n]
        while words and words[-1].strip(",;:").lower() in _TAIL_STOP:
            words.pop()
        return " ".join(words).strip(" ,;:")
    return ", ".join(out).strip(" ,;:")


_GENDER_RE = re.compile(r"\b(male|female|man|woman|boy|girl|adult|teen|elder|youth|child)\b", re.I)
_SCENE_STOP = ("fantasy cultivation world", "modern system overlay")


def _char_budget(n: int) -> int:
    """多人同框时每个角色分到的词数（单人 22 词 = 历史行为，不变）。

    多人镜的词必须按人数摊，否则三份 22 词的服装描述吃光 CLIP 77 token 预算，
    景别与场景描述被整段截掉（2026-12-05 s10：提示词写着 "medium shot"，
    画出来是贴脸大特写）。
    """
    if n <= 1:
        return 22
    if n == 2:
        return 12
    return 9 if n == 3 else 7


_LOWER_BODY_RE = re.compile(
    r"\b(shoes?|boots?|sandals?|slippers?|socks?|trousers?|pants?|jeans|skirt|slacks|"
    r"leggings|stockings?|heels?|sneakers?)\b", re.I)


def _head_shot_clothes(text: str) -> str:
    """【#307 实测】特写/近景镜把"下半身"从外观串里摘掉。

    现场（P14 S9，特写"瞳孔收缩"）：外观串是
    `white silk robe - flowing white skirt - white cloth shoes` —— 正向又要
    "close-up fills the frame edge to edge"。两条指令互相打架，模型于是画了
    **一颗巨大的头 + 一个站在地上的小人**（头身比彻底崩）。摘掉裙子/鞋子后，
    模型只剩"上半身 + 脸"可画，特写才落得下来。中景及更松的景别不动。
    """
    if not text:
        return text
    # 【#357】分隔符必须是"独立的 -"（前后有空格）或逗号。旧写法 `\s*-\s*` 会把
    # 词内的连字符也当分隔符：`white button-down shirt` → `white button` + `down shirt`，
    # s2/s3/s4 的提示词里因此出现 "white button, down shirt"（模型会读成两件衣服）。
    segs = [s.strip() for s in re.split(r"\s+-\s+|\s*,\s*", text) if s.strip()]
    keep = [s for s in segs if not _LOWER_BODY_RE.search(s)]
    return ", ".join(keep)


def _is_head_shot(framing: str) -> bool:
    f = (framing or "").lower()
    return any(k in f for k in ("特写", "近景", "close-up", "close up", "closeup",
                                "medium close", "extreme close"))


def _is_extreme_close(framing: str) -> bool:
    """只有「特写 / 大特写」才走 #388-AD 的外观收窄（近景仍可能是半身，服装有用）。"""
    f = (framing or "").lower()
    return any(k in f for k in ("特写", "大特写", "extreme close"))


# 【#388-AD】特写里还有视觉意义的外观词：脸/五官/皮肤/头发/年龄/性别。
# 其余（身高、体型、制服形制、徽章证件、鞋）在特写里画不下，只会把构图往中景拽。
_FACE_KEEP_RE = re.compile(
    r"脸|面|眼|眉|鼻|唇|嘴|肤|皮|发|发型|胡|鬓|痣|疤|皱纹|年龄|岁|男|女|少年|中年|老"
    r"|male|female|skin|hair|eye|face|brow|lip|beard|scar|mole|aged|young|old", re.I)


def _closeup_face_only(text: str, action: str = "") -> str:
    """特写/部位特写：外观串只留头面部锚，去掉服装、配饰、身高、鞋（#388-AD）。

    P27 ep15 现场（s11/s14/s25，三镜都是特写却出成中景）：
      - s25 动作是"手机屏幕倒计时跳 0"，props 只有手机，却被 `_PART_FACE_ZH` 里的
        单字 **眼**（"刺眼的红光"）拦下，没走物件特写 → 全套 bible 外观（肤色/发型/
        制服/badge）进了提示词，模型看到"穿什么戴什么"就按半身构图给；
      - s14 是"嘴角 + 手指在屏幕边缘"，同样带着身高/体型/灰衬衫，
        出图是半身人 + 手机在角上。
    口径：特写里画不下衣服和鞋，写上去只有一个效果——把景别往外推。
    """
    t = (text or "").strip()
    if not t:
        return t
    body = (action or "")
    if not (_PART_FACE_ZH.search(body) or _PART_ANATOMY_ZH.search(body)
            or _SCREEN_PROP_RE.search(body)):
        return t          # 全身姿态类的"特写"（少见）不擅自改
    segs = [s.strip() for s in re.split(r"\s+-\s+|\s*,\s*", t) if s.strip()]
    keep = [s for s in segs if _FACE_KEEP_RE.search(s)]
    # 全部被摘空说明这条外观串里本来就没脸（纯服装串），保留原串更安全
    return ", ".join(keep) if keep else t


def _soften_looks(level: str, looks: list) -> list:
    """【#307】把外观短句里的「破 / 脏」软化（tattered→simple、grimy→删除）。

    只动形容词，服装形制与颜色原文不变——跨镜一致性靠的正是那串形制词。
    """
    if level not in ("glow", "fresh"):
        return looks
    try:
        from ..beauty import soften
        return [soften(x) for x in looks]
    except Exception:
        return looks


_ORD_FIGURE = ("the first figure", "the second figure",
               "the third figure", "the fourth figure")


def _labeled_cast_looks(looks: list[str]) -> list[str]:
    """多人镜：给每个角色的外观短句加一句序数归属标签。

    【P45·2026-12-30】`rebuild-prompts` 走的是这条组装链（`reassemble_episode_prompts`），
    和 `shot_service._look_tokens` 是**两条并行的提示词通道**。上一轮只修了后者，
    于是代码改了、`POST /api/episodes/65/rebuild-prompts` 跑完 s2/s3 仍然没有标签
    ——提示词长这样：

        medium close-up, Shen Yan 's lips move, refined elegant form, luminous detail,
        clear highlights, male, simple dark robe, warm skin, short, non-human, ageless,
        sea spirit, amorphous …

    前半截是沈砚（人类男性），后半截是水鬼（非人海灵），中间没有归属标记，
    `male / warm skin / short` 被读成水鬼的外观。标签只用序数，不加角色名
    （底模不认中文名，英文名又会和动作句里的人名重复占预算）。
    """
    looks = list(looks or [])
    if len(looks) < 2:
        return looks
    out = []
    for i, x in enumerate(looks):
        out.append(f"{_ORD_FIGURE[i]}: {x}" if i < len(_ORD_FIGURE) else x)
    return out


def _beauty_short_for(level: str, names: list, chars: dict) -> str:
    """【#307】颜值层短词（分镜首帧用）：单人镜按该角色性别取，多人/未知取通用。

    只加一次、不按人数叠加（三人镜加三份等于把 CLIP 预算全花在"漂亮"上，
    景别与服装会被截掉）。raw/空档返回空串，行为与 #306 完全一致。
    """
    if level not in ("glow", "fresh") or not names:
        return ""
    try:
        from ..beauty import subject_tokens
        slots = (chars.get(names[0]) or {}) if len(names) == 1 else {}
        # 【#342】非人角色不许吃人类美颜词：P21 s18（怪物骨爪扣喉）的槽位里带着
        # `male`，`subject_tokens` 于是给出 "handsome, sharp refined features,
        # luminous skin" —— 结果这一镜的提示词前半段是帅哥、后半段是骨爪，
        # 模型交了一张"俊美青年 + 机械手臂掐脖子"（QC：多出机械手臂 / 头大 2.6 头身）。
        _txt = " ".join(str(v) for v in (slots or {}).values()).lower()
        if re.search(r"monster|creature|faceless|no face|no facial|undead|corpse|"
                     r"claw|bony|pale skin|灰色皮肤|怪物|灰人|无脸|无五官|骨爪|无皮|非人", _txt):
            return ""
        # 【P45·2026-12-30】多人镜的 slots 是空 dict（只按"第一个人"取性别就不成立了），
        # 于是 `subject_tokens(level, {}, short=True)` 退回**通用人类**美颜词
        # "refined elegant form, luminous detail, clear highlights"。这一镜里只要有一个
        # 非人（水鬼/妖/灵体），这句就会把整帧往"俊美活人"方向拉——ep1 s2/s3 的水鬼
        # 画成人形男子，一半账要记在这里。口径：多人镜里有非人 → 不给美颜短词。
        if len(names) > 1:
            from ..beauty import is_nonhuman as _is_nh
            if any(_is_nh(chars.get(n) or {}) for n in names):
                return ""
        return subject_tokens(level, slots, short=True)
    except Exception:
        return ""


def _with_beauty_light(light_text: str, level: str, human: bool) -> str:
    """【#307】把"亮面主光 + 眼神光 + 发丝轮廓光"接到短光词后面（仅人物镜）。

    旧版 photo 族短光词写死 `no studio rim light`，而"人好看"在摄影上就靠眼神光与
    轮廓光；glow/fresh 档在这里补回，raw 档原样返回。
    """
    if not human or level not in ("glow", "fresh"):
        return light_text
    try:
        from ..beauty import light_tokens
        add = light_tokens(level, short=True)
    except Exception:
        add = ""
    if not add:
        return light_text
    base = (light_text or "").strip(" ,")
    # 词面去重：已经写了 catchlight / rim light 就不再重复
    low = base.lower()
    add = ", ".join(w.strip() for w in add.split(",")
                    if w.strip() and w.strip().lower() not in low)
    return ", ".join(x for x in (base, add) if x)


def _costume_short(clothing: str, budget: int = 10) -> str:
    """把长服装描述压成一句能塞进 12 词预算的形制句（不带逗号、不截半截词）。

    【#357 P22 现场】阿俊的服装槽是
    `dark navy school uniform: navy blazer over a plain white short-sleeve shirt
    buttoned to the collar, straight navy school trousers, ...`，
    直接被 `_clip_words` 按词硬裁，裁出 `plain white short, sleeve shirt` 这种
    半截短语——逗号一插，底模会把它当成"白短裤 + 袖子衬衫"两件东西。
    这里改成：① 只留第一个逗号段；② "X uniform: A over B" 拆成 `<颜色> school A`；
    ③ 以词为界裁剪，不插逗号。
    """
    c = _clean(clothing)
    if not c:
        return ""
    seg = c.split(",")[0].strip()
    m = re.search(r"^(.*?)\buniform\s*:\s*(.+)$", seg, re.I)
    if m:
        head, tail = m.group(1), m.group(2)
        color = " ".join(w for w in head.split()
                         if w.lower() not in ("school", "uniform", "a", "the"))
        gm = re.search(r"((?:[\w-]+\s+){0,3}?(?:blazer|jacket|sweater|coat|dress|shirt))",
                       tail, re.I)
        wear = gm.group(1).strip() if gm else tail
        # 颜色词在 head 里已经给过（dark navy）→ tail 开头的同色词去掉，别出 "navy school navy"
        _cw = {w.lower() for w in color.split()}
        wear = " ".join(w for w in wear.split() if w.lower() not in _cw)
        seg = f"{color} school {wear}".strip()
    # 去掉修饰从句（buttoned to the collar / with ...）后按词裁，绝不插逗号
    seg = re.split(r"\b(?:buttoned|with|and a|tucked)\b", seg)[0].strip(" ,")
    words = seg.split()
    out = []
    for w in words:
        if len(" ".join(out + [w]).split()) > max(4, budget):
            break
        # 压句时会出现 "dark navy school navy blazer" 这种颜色词重复，去重
        if out and out[-1].lower() == w.lower():
            continue
        out.append(w)
    return " ".join(out)


def _seg_first(v) -> str:
    """【#419】取第一段（中英文逗号都算分隔符）。给"肤色"这类首段即结论的槽位用。"""
    segs = [x.strip() for x in re.split(r"[,，、;；]", str(v or "")) if x.strip()]
    return segs[0] if segs else ""


def _seg_front(v, n: int = 3) -> str:
    """【#419】取前 n 段（逗号分段，不用词数截断，避免半句残词进提示词）。"""
    segs = [x.strip() for x in re.split(r"[,，、;；]", str(v or "")) if x.strip()]
    return ", ".join(segs[:n])


def _face_anchor_segs(v, n: int = 3) -> str:
    """【#419】六项面部串 → 镜头提示词用的锚点：**脸型 + 眼 + 眉**。

    为什么不直接取前三段：图里的顺序是 脸型→眉→眼→鼻→唇→下颌，但 28 词预算下
    取三段正好在"眼"上被裁掉——而眼型+瞳色是跨镜锁脸的第一锚点（`audit_figure`
    也是这么判的）。这里显式把眼提到第二位，眉第三位。
    """
    segs = [x.strip() for x in re.split(r"[,，、;；]", str(v or "")) if x.strip()]
    if not segs:
        return ""
    eyes = next((x for x in segs[1:] if re.search(r"\beyes?\b|eye |眼", x, re.I)), "")
    pick = [segs[0]]
    if eyes:
        pick.append(eyes)
    pick += [x for x in segs[1:] if x != eyes]
    return ", ".join(pick[:n])


def _clip_segs(v: str, max_words: int) -> str:
    """【#419】按**逗号段**裁剪到 max_words 词：宁可少一段，不给半句残词。"""
    segs = [x.strip() for x in re.split(r"[,，、;；]", str(v or "")) if x.strip()]
    out, used = [], 0
    for s in segs:
        w = len(s.split())
        if used + w > max_words:
            break
        out.append(s)
        used += w
    res = ", ".join(out)
    # 单段就超预算时不要整段消失（那是服装/头部锚，丢了一层就丢一组词）
    return res or _clip_words(v, max(2, max_words))


def _skin_short(v) -> str:
    """【#419】肤色槽 → 短肤色词（截到"skin/complexion/tone"为止，最多 4 词）。

    "pearl-white skin with a faint luminous sheen" 在 28 词的镜头预算里是 8 词，
    把发冠与眉挤掉。肤色锚只需要颜色+皮肤，肤质细节留给资产三视图。
    """
    words = str(v or "").split()
    out: list[str] = []
    for w in words:
        out.append(w)
        if re.search(r"skin|complexion|tone|肤色", w, re.I) or len(out) >= 4:
            break
    return " ".join(out)


def _hair_short(v, max_words: int = 4) -> str:
    """【#420】发型锚：取到"含 hair/发"的那一段为止，最多 max_words 词。

    【现场】旧写法是 `_clean(slots["hair"]).split(",")[0]`——只取第一段。
    P45 沈砚的 hair 槽是 `short, silver-white hair, half-tied ...`，第一段就是
    "short"，于是 29 镜的提示词里发型锚只有 **一个 "short"**：
    它既没说是发色也没说是发长（"short" 还能被读成"个子矮"），
    正是图 45「发型：发缝/发长/蓬松度」这一项判不动的直接原因。
    """
    segs = [x.strip() for x in re.split(r"[,，、;；]", str(v or "")) if x.strip()]
    if not segs:
        return ""
    pick = [segs[0]]
    if not re.search(r"hair|发", segs[0], re.I) and len(segs) > 1:
        pick.append(segs[1])
    # 用空格而不是逗号连接：`_clip_segs` 是按逗号段裁的，"long" 与 "dark hair tied back"
    # 分成两段时，余量只够 3 词就会把后一段整段扔掉，发型锚又只剩一个 "long"。
    return _clip_words(" ".join(pick), max_words)


def _carry_short(slots: dict) -> str:
    """【#420】固定识别点（配饰）→ 英文短语。图 01「每镜必带」。

    认不出配饰（槽位为空 / 写的其实是武器道具 / 只有"无"）一律返回空，
    不占预算——旧版是"accessories 有任何字就排进配额最后一位"，两个后果都不对：
    真配饰被裁掉，道具（如 `broken sword hilt`）反而被当成配饰每镜带上。
    """
    try:
        from .consistency_lib import carry_clause
        return _clip_words(carry_clause(slots or {}, 4), 4)
    except Exception:
        return ""


def _rest_accessories(slots: dict) -> str:
    """【#420】识别点之外的其它配饰（同一件东西不在同一句里写两遍）。"""
    try:
        from .consistency_lib import carry_of, carry_rest
        if carry_of(slots or {}):
            return _clip_words(_clean(carry_rest(slots or {})), 3)
    except Exception:
        pass
    return _clip_words(_clean((slots or {}).get("accessories")), 3)


def _char_short(slots: dict, budget: int = 22) -> str:
    """角色短外观（≤22 词）：性别年龄 + 发型 + 服装 + 关键道具体征。
    角色名（林越）底模不认，一律用外观短语指代；服装必须是带颜色/材质的形制描述，
    否则模型每次按先验换一身（实测一集 13 镜出 4 套衣服）。

    `budget`：多人同框时按人数分摊词数（2026-12-05）。三人镜各给 22 词会占满
    CLIP 的 77 token，把景别/场景全挤出去（s10 出成贴脸特写）。小预算模式按
    「性别 > 服装 > 发型」分配，服装优先——它是跨镜身份一致性最关键的锚。
    """
    slots = slots or {}
    # 【#342】非人角色不能走人类的"性别+发型+浅肤色+五官"这套模板。
    # P21 s17/s18/s20 三镜（怪物）的首帧提示词里出现的正是本函数手搓的
    # `male, …, light warm skin tone, narrow almond eyes, gray irises`——
    # 怪物槽位里带 `male`，于是这里给它配了人类肤色和五官，最后画出来是个帅哥；
    # 库里 `char_looks_json` 明明是对的（non-human entity / skinless grey-white flesh）。
    # 非人一律走"整串外观 + 骨爪正向约束"，不裁掉身份词。
    _all_txt = " ".join(str(v) for v in slots.values())
    if _NONHUMAN_RE.search(_all_txt):
        _flat = _flatten_slots(slots) or _clean(slots.get("appearance")) or _clean(slots.get("identity"))
        return _nonhuman_clause(_clip_words(_flat, max(28, budget + 8)), slots)
    ident = [x.strip() for x in _clean(slots.get("identity")).split(",") if x.strip()]
    # 【#302】面部识别锚（肤色 + 痣/疤）先算出来，后面按余量分，
    # 绝不允许被 `_clip_words(..., 22)` 截尾吃掉：这是「同一集里脸上的痣时有时无、
    # 肤色一镜深一镜浅」的唯一原因——旧版把它排在外形/服装之后，22 词一裁就没了。
    _face = str(slots.get("face") or "")
    _mk = []
    _m = re.search(r"(small mole[^,，]*)", _face, re.I)
    if _m:
        _mk.append(_m.group(1).strip())
    _s = re.search(r"(small scar[^,，]*)", _face, re.I)
    if _s:
        _mk.append(_s.group(1).strip())
    _skin = ("porcelain skin" if "porcelain" in (_face + str(slots.get("makeup") or "")).lower()
             else "light warm skin tone")
    # 【P44·2026-12-29】肤色不能一律写"浅暖色"：陆小满的资产板是晒成麦色的杂役，
    # 提示词里"light warm skin tone"与"sun-tanned"对冲，首帧脸比资产板白两档。
    # 槽位写了晒黑/橄榄/古铜/风霜，就按槽位写，只有完全没写时才用中性浅暖色。
    _skin_blob = (_face + " " + str(slots.get("appearance") or "") + " "
                  + str(slots.get("makeup") or "") + " "
                  + str(slots.get("skin") or "")).lower()
    for _k, _en in (("sun-tanned", "sun-tanned skin"), ("tanned", "sun-tanned skin"),
                    ("bronze", "bronze skin"), ("olive", "olive skin"),
                    ("weathered", "weathered skin"), ("dark skin", "dark tan skin")):
        if _k in _skin_blob:
            _skin = _en
            break
    # 【#419】槽位里单独写了 skin（"珍珠冷白 / 冷月白通透 / 暖瓷白"）就直接用它的第一段，
    # 不再走上面那套五选一。旧口径只有 face 一整句时可推断的肤色太少，
    # 于是默认给 `light warm skin tone`——穿白衣的冷白角色被画成暖皮，脸一眼是另一个人。
    _skin_col = _seg_first(slots.get("skin"))
    if _skin_col:
        _skin = _skin_short(_skin_col)
    _mk.append(_skin)
    marks = ", ".join(_mk)
    if budget < 22:
        sex_age = [x for x in ident if _GENDER_RE.search(x)]
        head = _clip_words(sex_age[0] if sex_age else (ident[0] if ident else ""), 2)
        clothing = _costume_short(slots.get("clothing"), max(4, min(8, budget - 6)))
        hair = _hair_short(slots.get("hair"), 2)
        # 【#420】多人同框也带固定识别点：图 01 写的是"每镜必带"，没有"人多就不算"的例外。
        # 只给 3 词（"a pendant necklace" 正好 3 词），排在服装之后、痣疤之前——
        # 多人镜里脸小，配饰反而是最快认出"还是这个人"的那一处。
        carry = _clip_words(_carry_short(slots), 3)
        # 多人同框预算只有 12 词，痣/疤/肤色用短形也要在场：
        # 「small mole under left eye」压成「mole under left eye」，「light warm skin tone」压成「warm skin」。
        _mk_short = []
        for x in _mk:
            x2 = re.sub(r"^(small|a small|light)\s+", "", x, flags=re.I)
            x2 = re.sub(r" skin tone$", " skin", x2, flags=re.I)
            _mk_short.append(x2)
        # 【#357 P22 现场】原来拼的是 head, hair, marks, clothing 再整体裁到 budget+6，
        # 服装排在最后 → 多人镜（budget=12）里衣服**总被裁掉**：s8/s9/s12 三镜的
        # 阿俊只剩 "male, messy black hair"，底模按先验给他套了灰西装+领带，
        # 一个 17 岁校服学生在同一集里换了三套衣服。函数自己的 docstring 写的是
        # "服装优先"，装配顺序却没照做——这里改成 head > clothing > marks > hair。
        out = ", ".join(x for x in (head, clothing, carry, ", ".join(_mk_short), hair) if x)
        return _clip_words(out, budget + 6)
    # 【#306 现场·写实玄幻 P14】旧版是「先拼再硬裁 24 词」，而 #302 把 marks 插在
    # 发型之后、服装之前 → 发型 + 五官 + 痣/疤/肤色 已经吃掉 24 词，**服装整段被裁掉**。
    # 31 镜的 image_prompt 里因此一句话都没写衣服（实测林九只剩
    # "male, messy black hair..., light warm skin tone"），身份完全交给 IPAdapter 猜，
    # 于是出现「上衣要灰、画面是黑色长袍」「下装要黑、画面是灰色紧身裤」7 镜 identity 判错。
    # 现在改成**按优先级配额填**：性别(3) > 服装(10) > marks(6) > 发型(3) > 五官(5) > 配件(3)，
    # 服装排第二，任何裁剪都不会先把衣服扔掉。
    sex_age = [x for x in ident if _GENDER_RE.search(x)]
    head = _clip_words(sex_age[0] if sex_age else (ident[0] if ident else ""), 3)
    # 【#419】五官段改读 face_detail（六项顺序串），按**逗号分段**取前三段（脸型/眉/眼），
    # 不用词数截断：按词截会把"soft oval face, straight dark-blue eyebrows, clear sea-blue"
    # 半句残词写进提示词（#321 踩过）。没有 face_detail 时退回老的 face_visual。
    _fd_short = _face_anchor_segs(slots.get("face_detail"), 3) or _clip_words(
        _clean(slots.get("face_visual")), 5)
    quota = [
        (head, 3),
        (_costume_short(slots.get("clothing"), 10), 10),
        # 【#420】固定识别点（项链/玉佩/戒指…）紧跟穿搭锚点：图 05 的"穿搭锚点"
        # 一栏里就有金色吊坠项链，图 01 更写明"固定识别点每镜必带"。
        # 旧版把它排在配额最后一位（quota 末尾的 accessories），前面几段一占满就被
        # 整套裁掉——等于"锁"了个不存在的东西。
        (_carry_short(slots), 4),
        (marks, 5),
        (_fd_short, 8),
        (_hair_short(slots.get("hair"), 4), 4),
        # 【#419】发冠是独立槽（不是随身配饰）：图里 5 张男主卡都写在发型之后。
        # 混进 accessories 会被"特写只留头面部锚"那道闸门连带摘掉。
        (_clip_words(_clean(slots.get("headdress")), 3), 3),
        (_rest_accessories(slots), 3),
    ]
    cap = budget + 6
    out, used = [], 0
    for seg, cap_w in quota:
        seg = (seg or "").strip(" ,")
        if not seg:
            continue
        w = len(seg.split())
        if used + w > cap:
            # 还剩余量就截断塞进去（宁可只留半个服装句，也不能一件不写）
            # 【#419】按段裁，不按词裁：`_clip_words` 会把"clear sea-blue peach-blossom"
            # 这种半句留给模型，等于把瞳色写丢。
            room = cap - used
            if room >= 3:
                seg = _clip_segs(seg, room)
                w = len(seg.split())
            else:
                continue
        out.append(seg)
        used += w
    return ", ".join(out)


def _scene_short(scene_concept: str) -> str:
    """场景主体（≤12 词）：取第一个空间描述块，世界观修饰词不进短提示词。"""
    blocks = [c.strip() for c in _clean(scene_concept).split(",") if c.strip()]
    if not blocks:
        return ""
    main = blocks[0]
    if len(main.split()) < 5 and len(blocks) > 1:
        main = f"{main}, {blocks[1]}"
    return _clip_words(main, 12)


_PAPER_LIKE_RE = re.compile(
    r"\b(paper|list|ticket|letter|photo|note|card|document|roster|manifest|receipt|form|"
    r"newspaper|page|sheet|book|certificate)\b", re.I)


def _props_short(props: str) -> str:
    """道具短槽（≤12 词，最多 2 件）。

    【2026-12-09 现场】原实现"只留第一个道具"，s1 的 props=["钢笔","乘客名单"]
    于是名单被整件丢掉，首帧只剩一只握笔的手——纸凭空消失（用户反复报的
    "纸不见了 / 资产图没被用上"）。现在保留 2 件，并让**纸类/信物**优先占位：
    纸是叙事证据，钢笔只是次要动作件，被截断时该舍的是后者。
    """
    p = _clean(props)
    if not p:
        return ""
    p = re.sub(r"^props in scene:\s*", "", p, flags=re.I)
    p = p.split(", characters naturally")[0]
    subs = []
    for chunk in p.split(";"):
        s = chunk.split(",")[0].strip()
        s = re.sub(r"\bprops? in scene:\s*", "", s, flags=re.I)
        # "a crumpled piece of paper resembling a currency voucher" → "a currency voucher"
        s = re.sub(r"\ba [\w\s]{1,40}?resembling (?:an? )?", "a ", s, flags=re.I)
        # 【#303】每件压到 4 词：两件合起来才塞得进 12 词预算。
        # 原来每件 5 词，P14 s16（工牌 + 文件）6+11 词直接超预算，
        # `_clip_words` 在第一件就 break —— 文件整件消失，画面只剩工牌。
        s = _clip_words(re.sub(r"\s+", " ", s).strip(" ,"), 4)
        if s and s not in subs:
            subs.append(s)
    if not subs:
        return ""
    # 纸优先也分档：documents/paper 比 "plastic card" 更像叙事证据，
    # 否则 `card` 会先占位把文件挤掉（s16 实测）。
    _paper_hi = re.compile(r"\b(paper|document|letter|note|list|roster|ticket|photo|contract)\b", re.I)
    paper = ([s for s in subs if _paper_hi.search(s)]
             or [s for s in subs if _PAPER_LIKE_RE.search(s)])
    keep = []
    if paper:
        keep.append(paper[0])
    for s in subs:
        if s not in keep:
            keep.append(s)
        if len(keep) >= 2:
            break
    return _clip_words(", ".join(keep[:2]), 12)


_CHINESE_RE = re.compile(r"[\u4e00-\u9fff]")


# 【#202】动作句里混进来的运镜必须摘掉。
# 现场（P9 s19）：subject_action 被拆解层写成"镜头拉远展现林晚站在车窗边…"，
# 译成英文后首帧提示词第 4 段成了 "the camera pulls back to show Lin Wan standing…"。
# 首帧是**静态帧**，里面出现运镜，模型只有两条路：画运动模糊，或者干脆按
# "拉远之后"的景别构图——实测就是后者，起幅中景被画成一整条空车厢里的小人。
# 运镜有它自己的槽位（camera / camera_move / character_path），这里只留人物动作。
_CAM_HEAD_EN = re.compile(
    r"^\s*(?:the\s+)?(?:camera|shot|lens)\s+"
    r"(?:pulls?\s+back|pushes?\s+in|doll(?:y|ies)\s+(?:in|out|back)|"
    r"zooms?\s+(?:in|out)|tracks?|cranes?\s+(?:up|down)|tilts?\s+(?:up|down)|"
    r"pans?|orbits?|circles?|rises?|descends?)\b"
    r"[^,.;]*?"
    r"(?:\bto\s+(?:show|reveal|frame|include)|,?\s*\b(?:revealing|showing|framing|including)\b"
    r"|\bas\b|,)\s*",
    re.I)
_CAM_HEAD_ZH = re.compile(
    r"^\s*镜头\s*(?:从[^，,。；;]{0,10})?"
    r"(?:拉远|推近|推进|拉开|后拉|前推|摇|移|升|降|跟随|跟|环绕|旋转)"
    r"[，,]?\s*(?:展现|露出|显示|呈现|揭示|看|拍)?[，,]?\s*")


def _strip_camera_cue(text: str) -> str:
    """把"镜头拉远展现…"这类运镜前缀剥掉，只留人物动作。

    只剥句首、只剥明确的运镜动词。整句就是运镜时返回空串——**不保留**：
    首帧是静态帧，留一句运镜在里面只会让模型按"拉远之后"的景别构图，
    不如让它按 posture + layout 自己站好。
    """
    s = (text or "").strip()
    if not s:
        return s
    for pat in (_CAM_HEAD_EN, _CAM_HEAD_ZH):
        m = pat.match(s)
        if m:
            return s[m.end():].strip(" ,;:")
    return s


_MICRO_HAND_RE = re.compile(
    r"(?:index|middle|ring|little|pinky|fore)?\s*"
    r"(?:finger\s*tips?|fingertips?|finger\s*pads?|knuckles?|finger\s*joints?)",
    re.I)


def _action_short(text: str, char_names: list[str] | None = None,
                  pronoun: str = "he", keep_multi: bool = True) -> str:
    """动作短句（≤10 词）：中文角色名换成代词、删残留中文、只留单一时刻。
    底模不认中文，"林越 grips..." 里的名字只会变成噪声 token。

    【#202】代词按角色性别传（女角色要 she），并把"删完中文只剩标点"这种
    残句清成空串——翻译层失败时动作句会回退中文，删中文后剩下 "he，"
    这种串进提示词，比没有动作更糟。

    【#342】双人镜的第二人动作不能被 10 词上限吃掉。P21 s1 的 ACT 是
    「林默站在画面左侧俯视；陈老站在画面右侧，撑开雨伞面向林默」，
    裁剪后只剩 "Lin Mo stands on the left side ... leaning forward to look down"，
    陈老的手和那把伞整条消失，出图就是"一个人站着、旁边杵着个折伞的老头"。
    双人 ACT 按分号切段各取一句，拼起来保留两个主语各自的动作。
    """
    _names = [str(n) for n in (char_names or []) if str(n).strip()]
    if keep_multi and len(_names) > 1:
        _segs = [x.strip() for x in re.split(r"[;；]", str(text or "")) if x.strip()]
        if len(_segs) > 1:
            _outs = []
            for _i, _seg in enumerate(_segs[:len(_names)]):
                _one = _action_short(_seg, [_names[_i]], pronoun, keep_multi=False)
                if _one:
                    _outs.append(_one)
            if len(_outs) > 1:
                return _clip_words(", ".join(_outs), 24)
    t = _strip_camera_cue(_clean(single_moment(text or "")))
    if not t:
        return ""
    for n in (char_names or []):
        if n:
            t = t.replace(n, pronoun)
    t = _CHINESE_RE.sub("", t)
    t = re.sub(r"[（(]\s*[)）]", "", t)
    # 【#339】手部微观词降级：P20 s1/s3 的动作是「右手食指指尖按在剑柄上」
    # 「双手按在剑柄上，指节泛白」，提示词里是 "index finger tip presses on the hilt"
    # "knuckles turn white"。这类词等于给模型下"拍手部大特写"的指令，景别词
    # （medium shot / framed from the waist up）全被它们盖过去：成图前景是半幅巨手，
    # 人物的头被裁在画框外。手一旦被点名到"指尖/指节"粒度，手就必然占满画幅。
    # 改成 hand 粒度后动作还在（presses on the hilt / grips the hilt），构图回到人身上。
    t = _MICRO_HAND_RE.sub(" hand", t)
    t = re.sub(r"\s+", " ", t).strip(" ,;:，；：")
    # 只剩代词/标点/单字（"he"、"he，"）＝ 原句几乎全是中文，翻译没成功
    if len(t.split()) < 2:
        return ""
    return _clip_words(t, 10)


_PRONOUN_RE = re.compile(
    r"\b(he|she|they|his|her|their|man|men|woman|women|character|characters|"
    r"figure|figures|person|persons|people|crowd|group|kid|child|children)s?\b", re.I)


_PROPER_RE = re.compile(r"\b([A-Z][a-z]{1,12}\s+[A-Z][a-z]{1,12})\b")


def _split_by_names(text: str, names: list[str]) -> list[str]:
    """按角色名在句中出现的先后切段（每人一段）。

    【#342】多人镜的动作句一旦拍点化就按逗号切碎，`pick_beat(trigger)` 只取第一拍，
    第二个人连同他手里的道具整条丢失（P21 s1 陈老撑伞消失）。这里回到"名字"这个
    稳定锚点：谁先出现谁先开场，切出来的段各自还带自己的动作。

    中文名对不上英文译名（库里存 `陈老`、提示词里是 `Chen Lao`）时退一步：
    把"连续两个首字母大写的词"当人名候选，取前 N 个切段——译名总是这么生成的。
    """
    t = str(text or "")
    marks: list[tuple[int, str]] = []
    for n in (names or []):
        n = str(n or "").strip()
        if not n:
            continue
        i = t.find(n)
        if i >= 0:
            marks.append((i, n))
    if len(marks) < 2:
        marks = []
        _seen: set[str] = set()
        for m in _PROPER_RE.finditer(t):
            nm = m.group(1)
            if nm in _seen:
                continue
            _seen.add(nm)
            marks.append((m.start(), nm))
            if len(marks) >= len([x for x in (names or []) if str(x).strip()]):
                break
    marks.sort()
    # 只取前 len(names) 个标记，避免句尾复述主角时多切一段
    marks = marks[:len([x for x in (names or []) if str(x).strip()])]
    if len(marks) < 2:
        return []
    segs = []
    for k, (i, _n) in enumerate(marks):
        j = marks[k + 1][0] if k + 1 < len(marks) else len(t)
        seg = t[i:j].strip(" ,;，；。")
        if seg:
            segs.append(seg)
    return segs


def _shot_action(best: str, beats: list[dict] | None, char_names: list[str] | None,
                 pronoun: str = "he") -> str:
    """首帧动作句：单人走 `_action_short`，双人保留每人各自一句。

    「两个人在一个画面里」不等于「两个人的动作都写进去了」：P21 s1 的卡是
    「林默前倾俯视；陈老在他右边撑开伞」，成品只有林默，陈老像个路人杵着，
    伞也折着——因为第二句在拍点化时就被丢掉了。
    """
    names = [str(n) for n in (char_names or []) if str(n).strip()]
    if len(names) > 1:
        full = " ".join(str((b or {}).get("text") or "") for b in (beats or [])).strip() or best
        segs = _split_by_names(full, names)
        if len(segs) > 1:
            outs = []
            for _seg in segs:
                _one = _action_short(_seg, [], pronoun, keep_multi=False)
                if _one:
                    # 每人最多 12 词（两人合计 24，压得住 CLIP 预算），
                    # 截断后剃掉尾部悬空虚词，避免 "leaning forward to" 这种半句
                    _w = _one.split()[:12]
                    while _w and _w[-1].strip(",;:").lower() in _TAIL_STOP:
                        _w.pop()
                    if len(_w) >= 2:
                        outs.append(" ".join(_w))
            if len(outs) > 1:
                return _clip_words(", ".join(outs), 28)
    return _action_short(best, names, pronoun)


_ENV_REACTIONS = (
    (("door", "doors", "hatch", "gate"), "{p} turns toward the door, startled, shoulders tense"),
    (("light", "lights", "flicker", "glow"), "{p} glances up at the flickering light, uneasy"),
    (("sound", "noise", "whisper", "voice", "scream", "static"), "{p} freezes, head turning toward the sound"),
    (("rain", "downpour", "drizzle"), "{p} hunches slightly against the rain"),
    (("wind", "gust", "cold air", "draft"), "{p} braces against the gust, eyes narrowing"),
    (("shadow", "silhouette", "figure"), "{p} backs away, eyes fixed on the shadow"),
    (("glass", "window", "crack", "shatter"), "{p} flinches back from the cracking glass"),
    (("brake", "jolt", "shake", "lurch", "tremble"), "{p} grabs the nearest rail to steady himself"),
    (("smoke", "fog", "mist"), "{p} squints through the haze, one hand raised"),
)


def _reaction_phrase(action: str, pronoun: str = "he") -> str:
    """环境事件（门/灯/声/雨/影）→ 人物的具体反应动作。

    【2026-12-08 现场（项目 7 s2）】这一镜的动作主语是"车门弹开"，
    补了 `he reacting in frame` 之后模型仍然画出"双腿大开、手握拳"的迎战站姿——
    因为"reacting"没有告诉他手往哪放、脸朝哪看。换成 "he turns toward the door,
    startled, shoulders tense"，模型才有可执行的画面：人朝向门、耸肩、警觉。

    【#202】代词不能写死 he：原先整张表都是 "he …"，P9 s19 的林晚（female）
    首帧提示词里因此出现 "he glances up at the flickering light"，出来就是一张男人的脸。
    """
    low = (action or "").lower()
    for keys, phrase in _ENV_REACTIONS:
        if any(k in low for k in keys):
            return phrase.replace("{p}", pronoun)
    # 【#340】认不出环境事件就**不加**通用反应。
    # 旧兜底 `he reacts with a visible startle, weight shifting back` 是在动作句
    # 确实没有人物主语时补的"他对此有反应"，但这条路径经常在有人物、有明确动作
    # 的镜头上被触发（P20 s7 血气裹身、s10 垂直下坠），于是提示词里出现
    # "下坠" 与 "受惊后仰" 并存，QC 判内容不符、首帧画成一张惊脸。
    # 宁可不写，也不写反。
    return ""


def _bind_subject(action: str, char_names: list[str] | None, size_raw: str = "",
                  pronoun: str = "he") -> str:
    """把动作句挂到画面里的人身上——动作的主语不能只有环境物件。

    【2026-12-08 现场（项目 7 s2）】拆解给这一镜的 trigger 是
    "subway door swings open violently, cold air rushes into the car"，
    通篇没有一个"人"。于是模型只从外形锚词知道"画面里有个黑发男"，
    动作全靠自己编——出成双手握拳、双腿大开的迎战站姿，和"车门弹开"毫无关系。
    用户看到的"画面跟提示词对不上"就是这么来的：不是提示词太短，是**主语缺失**。

    处理规则：
    - 特写/近景不绑：这类镜的主体本来就是脸或手，硬塞"他在场"会把构图拽远；
    - 动作句里已经有 he/she/they/man/character 这类指代时不重复绑；
    - 其余（中景/全景/远景）补一句"{动作}，他在画面里对此作出反应"，
      让人物与环境事件发生关系，而不是各画各的。
    """
    t = (action or "").strip()
    names = [n for n in (char_names or []) if str(n).strip()]
    if not t or not names:
        return t
    size = str(size_raw or "")
    if any(k in size for k in ("特写", "近景", "close", "detail")):
        return t
    if _PRONOUN_RE.search(t):
        return t
    # 【#340】句中已有角色名就是有主语了，不该再补"他对此作出反应"。
    # P20 s7 的提示词成了
    # `Shen Yan is enveloped in a layer of dark red blood qi with a clear outline,
    #  he reacts with a visible startle, weight shifting back`——
    # 名字没被 `_PRONOUN_RE` 认出来，于是被当成"无主语的环境事件"，硬塞一句受惊后仰，
    # 与"血气裹身、身体前倾"反向，QC 判内容不符、首帧画成一张惊脸。
    if any(str(n).strip() and str(n).strip() in t for n in names):
        return t
    # 多人镜不绑：layout 槽已经给出"two people in frame, male 30s left..."的站位，
    # 再补一句 "they reacting in frame" 只是重复占预算（实测 s3 出成
    # "lin mo turns head sharply to left, they reacting in frame"）。
    if len(names) > 1:
        return t
    # 这里**不能**过 _clip_words：动作句本身已占 10 词左右，再按 15 词预算收尾
    # 会把刚补上的主语整段丢掉（实测 s2 拼完还是原句，"he" 根本没进去）。
    # 【2026-12-08 二修】"he reacting in frame" 太抽象——模型拿它没得可画，
    # 只能摆一个"迎战"姿势来凑"反应"。改成按环境事件给**具体反应**：
    # 门开 → 转身看向门；灯闪 → 抬头；有声音 → 僵住转头。
    return f"{t}, {_reaction_phrase(t, pronoun)}".rstrip(" ,")


_STATE_VISUAL = ("hold", "holding", "grip", "gripping", "clutch", "sit", "sitting", "seated",
                 "stand", "standing", "kneel", "crouch", "lean", "leaning", "lie", "lying",
                 "wet", "soaked", "blood", "bruise", "wound", "bandage",
                 "in hand", "hands", "hand", "clothes", "coat", "shirt", "tie", "bag",
                 "paper", "phone", "blanket", "on the floor", "in the aisle", "by the door",
                 "seat", "against the wall", "backpack", "umbrella")
_STATE_ABSTRACT = ("atmosphere", "tension", "uncertainty", "silence", "suspense", "dread",
                   "calm", "alert", "mood", "presence", "mystery", "fear", "panic", "shock",
                   "unease", "ominous", "stillness")


def _state_is_visual(t: str) -> bool:
    """state 只有写成"看得见的东西"才有承接价值。

    【2026-12-08】拆解产出的 state 分两类：`wet clothes, holding evidence`（可视，有用）
    和 `disrupted atmosphere` / `uncertainty remains` / `fearful alertness`（抽象，无用）。
    后一类塞进首帧提示词只是白吃 token，还会让模型去画"氛围"而不是"人"：
    s3 拼出 `medium shot, still disrupted atmosphere, lin mo turns head…`，
    "still disrupted atmosphere" 对构图毫无约束力。
    """
    low = (t or "").lower()
    if any(k in low for k in _STATE_VISUAL):
        return True
    if any(k in low for k in _STATE_ABSTRACT):
        return False
    return False


_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,4}")
_FRAME_POS = re.compile(r"\b(at|in) (the )?frame (center|left|right)\b", re.I)
_IN_CENTER = re.compile(r"\bin (the )?center\b", re.I)


def _blocking_brief(bk: str | None, nchar: int = 1) -> str:
    """从上一镜的 blocking 里抠出"人在哪、在干什么"。

    【2026-12-08 为什么要有这个】`shots.state` 27 镜里只有 2 镜写成可视状态
    （s1 "wet clothes, holding evidence"、s5 "paper destroyed"），其余都是
    "disrupted atmosphere"/"fearful alertness"/"uncertainty remains" 这类抽象情绪。
    真正带姿势和位置的是 `blocking`："林默 at frame center, hands gripping paper tightly"、
    "lin mo running towards driver's seat"、"Lin Mo shouting into walkie-talkie"。
    所以 state 不可视时回落到 blocking：删构图定位词、中文名换代词、剔掉纯中文句。
    """
    t = (bk or "").strip().strip(" ,.;")
    if not t:
        return ""
    # 空镜 blocking（"empty subway car, rain hitting windows"）里没有人可承接，
    # 直接塞进下一镜会拼出 `still empty subway car` 与"画面里有主角"自相矛盾
    if re.search(r"\b(empty|no one|nobody|vacant|unoccupied|deserted)\b", t, re.I):
        return ""
    t = _FRAME_POS.sub("", t)
    t = _IN_CENTER.sub("", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,.;")
    t = _CJK_RUN.sub("they" if nchar > 1 else "he", t)
    t = t.strip(" ,.;")
    # 剩下的中文（"指甲在玻璃上留下红印"）英文编码器吃不消，整句放弃
    if re.search(r"[\u4e00-\u9fff]", t):
        return ""
    # 句首代词删掉：主语已由 action 槽（he reacting in frame）承担
    t = re.sub(r"^(he|she|they)\s+", "", t, flags=re.I).strip(" ,.;")
    # 中文名被替换后常留下 " , " 这种空格逗号，统一收干净
    t = re.sub(r"\s+,", ",", t)
    t = re.sub(r",\s*,", ",", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" ,.;")
    # 只有名字的碎段（"passenger" / "Lin Mo"）单独留着没信息，
    # 拼出 `still passenger, Lin Mo, report between them` 这种半截英文
    segs = [x.strip() for x in t.split(",") if x.strip()]
    segs = [x for x in segs if len(x.split()) >= 3 or re.search(r"\w+ing\b", x)]
    t = ", ".join(segs)
    return t


_STOP_TAIL = {"the", "a", "an", "as", "at", "of", "to", "and", "with", "in", "on",
              "his", "her", "their", "its", "into", "from"}


def _trim_state(t: str, max_words: int = 9) -> str:
    """按逗号段贪心截断承接句，避免出现 "looking up as the" 这种残句。

    【2026-12-08】s3 的承接拼出来是
    `still sitting, still holding the paper, looking up as the` —— 按词数硬截断把
    一个段切成半句，既没信息又会被底模当成乱码描述。改成整段取舍，并且
    段内重复的 "still " 去掉（整句前缀已经有一个 still）。
    """
    segs = [x.strip() for x in (t or "").split(",") if x.strip()]
    segs = [s[6:].strip() if s.lower().startswith("still ") and len(s) > 6 else s
            for s in segs]
    out, n = [], 0
    for s in segs:
        ws = s.split()
        if out and n + len(ws) > max_words:
            break
        out.append(s)
        n += len(ws)
        if n >= max_words:
            break
    if not out:
        return ""
    # 单段超长：截词后去掉介词/冠词收尾
    ws = out[0].split()
    if len(ws) > max_words:
        ws = ws[:max_words]
        while ws and ws[-1].lower() in _STOP_TAIL:
            ws.pop()
        # 【#340】截断不能留悬空从句：P20 s8 拼出
        # `still both hands grip the sword hilt while dark red`——"while dark red"
        # 是半句话，模型会当成颜色指令乱上色。从最后一个连词处切断。
        _CONJ = ("while", "whereas", "because", "and", "with", "but", "which", "that", "as")
        cut = None
        for _i, _w in enumerate(ws):
            if _w.lower() in _CONJ and _i >= 3:
                cut = _i
        if cut:
            ws = ws[:cut]
        out = [" ".join(ws)] if ws else []
    return ", ".join(out)


_POSTURE_KEYS = ("sit", "stand", "kneel", "crouch", "lie", "run", "walk", "lean")
_POSTURE_HINTS = {
    "sit": ("sit", "sitting", "seated", "seat", "坐", "座"),
    "kneel": ("kneel", "kneeling", "knees", "跪"),
    "crouch": ("crouch", "crouching", "squat", "蹲"),
    "lie": ("lie", "lying", "lying down", "on the floor", "躺"),
    "run": ("run", "running", "runs", "跑", "奔"),
    "walk": ("walk", "walking", "walks", "走"),
    "lean": ("lean", "leaning", "leaned", "靠"),
    "stand": ("stand", "standing", "stands", "站"),
}
_POSTURE_EN = {"sit": "sitting", "stand": "standing", "kneel": "kneeling",
               "crouch": "crouching", "lie": "lying down", "run": "running",
               "walk": "walking", "lean": "leaning"}

# 【#204d】"起身/坐下"这类明确动作短语。它们比 LLM 写的 posture 字段可信：
# 项目 9 s22 拆解给的是 posture=sit，而动作写着「陈默静止站立在驾驶座上」，
# 组装后提示词里 `sitting` 与 `stands still` 同时出现，模型只能折中画半坐半站。
# 只在出现明确动词短语时才覆盖（"驾驶座"里的"座"不算），避免误伤真坐着的镜。
_POS_STRONG = {
    "stand": ("站起来", "站起身", "起身", "站起", "站立", "站着", "直起身", "立起",
              "stand up", "stands up", "stood up", "gets up", "get up"),
    "sit": ("坐下", "坐回", "坐倒", "跌坐", "瘫坐", "落座", "坐着", "坐在",
            "sits down", "sits back", "sinks into the seat"),
}


def _detect_strong_posture(text: str) -> str:
    """从文字里认"明确的起身/坐下"动作，未命中返回空串。"""
    if not text:
        return ""
    low = text.lower()
    for key, words in _POS_STRONG.items():
        if any(w in low for w in words):
            return key
    return ""


def _detect_posture(*texts: str) -> str:
    """从一段文字里认出体位（先精确词，再中文）。未命中返回空串。"""
    blob = " ".join(t for t in texts if t).lower()
    if not blob:
        return ""
    for key in _POSTURE_KEYS:
        for w in _POSTURE_HINTS[key]:
            if w in blob:
                return key
    return ""


def _norm_posture(raw, names: list[str], *fallback_texts: str) -> dict[str, str]:
    """归一每人体位：LLM 的 posture → blocking/action 兜底 → 默认 stand。

    【2026-12-08 为什么要这个字段】Qwen 在 wide 镜里对体位的服从度几乎为零：
    项目 7 s2（"坐着被门声惊到"）先后给出 `he turns toward the door, startled`
    + wide 姿势负面词，连跑三版全是站立/扭腰。原因是**数据层根本没有体位**
    ——`state` 是"湿衣服、攥着纸"，`blocking` 是"at frame center, hands gripping"，
    模型只能按"青年男性"先验摆一个最能出画幅的站姿。体位变成硬字段后，
    组装时前置到动作之前（`sitting, subway door swings open`），才会真的改构图。
    """
    out: dict[str, str] = {}
    if isinstance(raw, dict):
        for n in names:
            v = str(raw.get(n) or "").strip().lower()
            out[n] = v if v in _POSTURE_KEYS else ""
    elif isinstance(raw, str) and raw.strip():
        v = raw.strip().lower()
        if v in _POSTURE_KEYS:
            for n in names:
                out[n] = v
    for n in names:
        out.setdefault(n, "")
    # 缺的用 blocking/action 兜底（同一段文字只能推出一个体位，先给主角）
    if names and not out.get(names[0]):
        out[names[0]] = _detect_posture(*fallback_texts)
    # 【#204d】动作里的"起身/坐下"压过字段标注：只动主角，只在动词明确时动。
    # 多人镜里不同角色体位不同，拿同一段文字去改所有人会串味，所以只覆盖第一位。
    if names:
        _strong = _detect_strong_posture(" ".join(t for t in fallback_texts if t))
        if _strong and out.get(names[0]) and out[names[0]] != _strong:
            out[names[0]] = _strong
    # 【不要默认 stand】未识别时留空。硬塞 "standing" 会把本来就该坐着的镜头
    # （项目 7 s1：坐在座位上捧纸，但 blocking 只写 "at frame center"）改坏，
    # 而 wide 镜需要的正是"别站"——宁可不写，也不能写错。
    # 【#323】多人镜逐人补体位：动作句里"阿昭站在灯架下…，小满停在灯架前…"，
    # 旧逻辑只给主角一个体位，其余人留空 → `_posture_phrase` 输出
    # "one standing, one walking"（"walking" 是从上一镜状态抄来的），
    # 首帧于是画出一个人半走半停，视频跟着原地蹭（P17 s1 现场）。
    if names and len(names) > 1:
        for n, v in (_posture_by_name(list(fallback_texts), names) or {}).items():
            if v:
                out[n] = v
    return out


_NAME_POSTURE = [
    (re.compile(r"^[^，。；,;]{0,10}(站|立|停|伫|定住)"), "stand"),
    (re.compile(r"^[^，。；,;]{0,10}(坐|蹲|跪|趴|躺)"), ""),
    (re.compile(r"^[^，。；,;]{0,10}(走|穿行|行过|迈步|跑|奔)"), "walk"),
]


def _posture_by_name(texts: list[str], names: list[str]) -> dict[str, str]:
    """按"名字 + 紧随其后的体位动词"逐人判体位；判不出就不填。"""
    blob = "，".join(t for t in texts if t)
    out: dict[str, str] = {}
    for n in names:
        pos = blob.find(n)
        if pos < 0:
            continue
        tail = blob[pos + len(n): pos + len(n) + 14]
        for pat, val in _NAME_POSTURE:
            if pat.match(tail):
                if val:
                    out[n] = val
                break
    return out


_SOLO_ALIAS = {"林默": "lin mo", "乘客": "passenger", "司机": "driver", "列车员": "conductor"}
_SOLO_BODY = re.compile(r"\b(hand|hands|throat|eyes|pupils|mouth|lips|face|fingers)\b", re.I)


def _solo_action(blocking: str | None, action: str | None = "",
                 own_name: str = "", size: str = "") -> str:
    """单人版里属于"这个人"的那半句动作；判不准就只留体位，不硬塞。

    【2026-12-08 现场（项目 7 s7）】配角（乘客）的单人图被画成了林默——因为
    单人提示词的 action 槽直接搬了整句 `lin mo turns and runs towards the
    driver's seat`，乘客那版里照样写着"林默跑向驾驶座"，模型只能照字面画林默。

    【二修】一开始按"第几段"（pos）切，结果 8 个多人镜里 blocking 的顺序并不
    跟 characters_json 一致：s16 的 blocking 是 `passenger at frame center,
    holding yellow report`，乘客排第一却是被描述的主体；s20 是 `Lin Mo at
    frame center holding walkie-talkie`，布局词一过滤整段就没了。改成**按名字
    匹配**：段里出现本人的英文别称才采用。

    【三修】判不到名字时不再"猜第一段"，直接返回空——单人图只需要一张清晰
    全身像，动作交给合成指令；猜错动作会让合成把纸/对讲机安到错的人身上。
    """
    alias = _SOLO_ALIAS.get(str(own_name or "").strip(), "")
    segs = [x.strip() for x in (blocking or "").split(",") if x.strip()]
    cleaned = []
    for s in segs:
        s2 = re.sub(r"\bat frame (center|left|right)\b|\bin frame\b|\bin (the )?background\b"
                    r"|\bbetween them\b|\bat (left|right)\b", " ", s, flags=re.I)
        s2 = re.sub(r"\s{2,}", " ", s2).strip(" ,")
        if not s2:
            continue
        low = s2.lower()
        if any(k in low for k in ("shadow", "silhouette", "figure", "stranger",
                                  "unknown", "unclear", "back to camera")):
            continue
        cleaned.append(s2)
    if alias:
        for s in cleaned:
            if alias in s.lower():
                # 局部特写（手/喉/眼）只在本人就是这一镜的主体时才用；
                # 否则单人图会变成"一只手"，合成就没法摆人。
                if _SOLO_BODY.search(s) and not any(k in str(size) for k in ("特写", "近景")):
                    continue
                return _clip_words(s, 10)
        return ""
    return _clip_words(cleaned[0], 10) if cleaned else ""


# 【#292】部位特写（手/指/掌/腕/拳/脚/踝）在**组装层**就要改口径。
# P14 s32「左手手指掐进掌心、指节泛白」连续三版都是苏芮大头照：运行时的守卫
# （撤脸参考图、不插外形锚词、正向写「脸出画」）都改不动，因为 `image_prompt`
# 是在拆解/重组装阶段落库的，里面已经把 `female, long dark brown hair tied in a
# messy low bun` 写死在动作后面 —— Qwen 读到"这个人"，就画这个人。
# 所以口径放到这里：部位特写不写外观锚词（`char_short` 置空、服装交给立绘参考图），
# 景别槽直接写死"只手"，动作句前面补主语短语。
_PART_NOUN_ZH = re.compile(r"手|指|掌|腕|拳|脚|踝")
_PART_ANATOMY_ZH = re.compile(r"指节|指尖|手指|食指|拇指|中指|无名指|小指|掌心|手掌|手腕|"
                             r"拳头|指甲|手背|虎口|脚|踝|双手|只手")
_PART_FACE_ZH = re.compile(r"脸|面部|眼睛|眼眶|眼角|眼底|目光|眼神|视线|双眼|表情|嘴|嘴角|"
                           r"眉|五官|泪|脸颊|下巴|头发")
# 物件/别处为主的近景：喉结、手机屏、屏幕这些虽然带"手"字，画面主体不是手
_PART_OFF_ZH = re.compile(r"喉|脖|颈|手机|屏幕|键盘")
# 【#388-AD】屏幕类道具：特写要"屏幕填满画面"，不写人
_SCREEN_PROP_RE = re.compile(r"手机|屏幕|平板|显示器|监视器|电视|电脑|笔记本|显示屏|导航仪")
# 【#355 P22 s7 现场】「吉他背带勒进瘦削的肩膀、指腹在皮革上磨出红痕」——动作里
# **一个角色名都没有**，却是拍人的局部，`_prop_closeup_vars` 只看"有没有点名角色"
# 就判成纯物件特写，追加 `object only, no person in frame`，出图是一条背带平铺在
# 纸面上（还带印刷字）。所以"物件特写"的判据必须再加一条：动作里出现身体部位，
# 就说明人得在画内（只是局部构图），不能按空镜处理。
_BODY_CONTACT_ZH = re.compile(r"肩|后背|背|手臂|胳膊|小臂|前臂|臂|肘|腕|手背|手掌|掌心|"
                              r"指腹|指节|指尖|手指|食指|拇指|中指|无名指|小指|指甲|"
                              r"胸口|胸|腰|腹|颈|脖|腿|膝|脚|踝|"
                              r"皮肤|发梢|鬓|耳根|虎口")
# 动作里点名的道具：这类"手+物"特写要把物件留在画内，不能拍成空拳
_PART_PROP_ZH = re.compile(r"工牌|文件|芯片|手机|信封|钥匙|书|册|票|卡|药|刀|绳|"
                           r"笔|钢笔|红笔|铅笔|毛笔|"
                           r"灯|灯笼|纱灯|兔子灯|剪纸|红纸|纸|鼓|伞|扇|簪|符|镜|碗|盏|杯|卷轴")


def _part_shot_vars(zh_action: str, shot_size: str, props: str = "") -> dict | None:
    """返回部位特写的槽位覆盖（不是部位特写返回 None）。

    判据只看**中文动作原文**：英文/模板词里永远有 "hands"/"wrist"，拿拼好的提示词
    去判会把每张近景都当手部特写（#287d 踩过）。另需命中解剖词（指节/掌心/指尖…），
    否则「手中的工牌泛着冷光」这种物件镜会被误判成手部特写。
    """
    z = (zh_action or "").strip()
    if not z:
        return None
    # 【#302】只有**真特写**才允许把人裁掉。旧版把「近景」也算进来，于是
    # P14 s5（近景：周城把滑落的工牌推回口袋）、s11/s22（近景双人夺文件 / 掏芯片）
    # 全被改写成「只有手和物件、脸和头出画」——观众看到一只凭空的手，
    # 比例、解剖、剧情三样一起崩。近景/中景里手是动作的一部分，不是画面主体。
    if "特写" not in (shot_size or ""):
        return None
    if (_PART_OFF_ZH.search(z) or _PART_FACE_ZH.search(z)
            or not _PART_NOUN_ZH.search(z) or not _PART_ANATOMY_ZH.search(z)):
        return None
    _foot = bool(re.search(r"脚|踝|靴|鞋", z))
    _grip = bool(re.search(r"掐|攥|握|捏|抓|扣|拳|掐进|抠", z))
    _hasprop = bool(_PART_PROP_ZH.search(z))
    # 【#293】「攥住某人的手腕」不是单只手：拆成单拳会丢掉被抓的那只腕，
    # 观众看到的是一只凭空攥紧的拳头（P14 s13 实测）。单独一档：两只手都在画内，
    # 一只手扣在另一只手腕上，手指绕腕一圈——也顺带绕开了"数手指"。
    # 【#359f P23 s2 现场】原动词表只有 攥/抓/握/掐，剧本写的是「利爪**扣**住林尘的手腕」，
    # 于是掉进下面的 `_grip` 分支变成「一只攥紧的拳头」——画面正中一只巨拳，
    # 被抓的人被裁出画外。扣/钳/箍/锁/擒/扼 同样是"我的手扣住他人的腕"，必须同档。
    _wrist_grab = bool(re.search(r"(攥|抓|握|掐|扣|钳|箍|锁|擒|扼|拽)住.{0,8}手腕|"
                                 r"手腕被(攥|抓|握|掐|扣|钳|箍|锁|擒|扼)", z))
    # 【#293】纸类/牌类道具拍背面时，得让模型真的翻过去：正面那行「工牌」字样
    # 属于正面信息，背面是编号/磁条（用户口径：正反面不能混）。
    _back_side = bool(re.search(r"背面|反面|翻过来|翻转", z))
    if _wrist_grab:
        # 【#359f】原句 "the two hands fill the frame" 把两只手放大到占满画面（P23 s2
        # 出来一只占 45% 的巨拳），且没有任何"属于谁的身体"的线索。
        # 【#359j 第二版现场】手缩到 1/4 之后暴露出更根本的问题：**这个底模画不了手**。
        # s2 第二版是一只编织在一起、指节连通、爪子从腕部长出来的"握手怪手"——
        # 双人手腕特写属于"手越多越糊"的构图。导演口径：交代"扣住手腕"这种**关系动作**，
        # 用近景双人（上半身同框、手在中部下侧）比手部大特写可靠得多；特写留给情绪。
        # 所以这一档不再走"只有手"，而是抬到近景，并保留人物外观串（拦住白衣泄漏）。
        return {
            "char_short": None,          # None = 保留原外观串（衣服/性别锚不能丢）
            "part_only": False,
            "framing_short": "medium close-up on the two people, waist up",
            "prefix": ("medium close-up on the two people from the waist up, both upper "
                       "bodies and faces inside the frame, one clawed hand clamped around "
                       "the other person's wrist between them at chest height, the grip "
                       "clearly readable, both hands small in the frame and visibly "
                       "attached to their own arms"),
            "suffix": ("no floating limbs, anatomically correct hands, both people attached "
                       "to their own bodies"),
        }
    # 【#323】双手（握/捧/托/掐）：手性必须写死。旧版把"双手握住 X"压成
    # "a single clenched fist"，于是 s3 与 s6 各猜一只手，左右手与正反面互相翻转——
    # 观众看到的是"这只手上一镜是右手这一镜成了左手、大拇指还跑到另一边"。
    # 解剖学固定写法：右手手背朝镜头时拇指在画面左缘，左手手背朝镜头时拇指在右缘。
    _both = bool(re.search(r"双手|两手|两只手|双手合|合拢", z))
    if _both:
        _obj = "the object" if not _hasprop else "the prop"
        return {
            "char_short": "",
            "part_only": True,
            "framing_short": "close-up on both hands holding the prop",
            "prefix": ("close-up detail shot of both hands gripping the prop in front of the "
                       "body, the backs of both hands turned toward the camera, exactly five "
                       "fingers on each hand with normal proportions, the two hands mirror each "
                       "other and stay attached at the same wrist line, the prop held level"),
            "suffix": ("left hand on the left of frame with its thumb along the upper right edge, "
                       "right hand on the right of frame with its thumb along the upper left edge, "
                       "wrists aligned, faces and heads out of frame, cropped at both wrists"),
        }
    if _foot:
        return {
            "char_short": "",
            "part_only": True,
            "framing_short": "extreme close-up on the feet only",
            "prefix": "extreme close-up detail shot of a foot in a shoe, the foot fills the frame",
            "suffix": "feet only, face and head out of frame, cropped at the ankle",
        }
    if _grip and not _hasprop:
        # 抓握类动作：拍「攥紧的拳头」，指头收进掌心——开口手掌必然被数手指，
        # Qwen 在 768 竖幅上几乎每次都多数一根（s32 两版 6 指）。
        # 【#323】手性写死：固定用"右手手背朝镜头"，右手手背朝镜头时拇指在画面左缘。
        # 不写这一句，模型每镜自己挑手，跨镜就会出现左右手/正反面翻转。
        return {
            "char_short": "",
            "part_only": True,
            "framing_short": "extreme close-up on a clenched right hand",
            "prefix": ("close-up shot of a single clenched fist, the fingers "
                       "curl tightly into the palm, fingertips hidden inside the palm, "
                       "knuckles and the back of the right hand in sharp focus, "
                       "the fist occupies about a third of the frame with realistic size"),
            "suffix": ("one hand only, the back of the hand faces the camera, the thumb sits "
                       "along the left edge of the frame, face and head out of frame, "
                       "cropped at the wrist"),
        }
    if _hasprop:
        # 手+道具（攥着工牌/拿着文件/捏着芯片）：物件必须留在画内，才是这一幕的信息。
        # 【#295】原句写死「only the thumb, two or three fingers and the object」，
        # 模型把"两三根手指"当**事实**执行——s1/s3/s5 三镜全部只有三根指头，
        # 用户看到的就是"手畸形"。数手指的写法一律删掉，改成"手指被物件挡住一部分"，
        # 并把解剖学正向锚写进 prefix（五指分明、指节比例正常、手的尺寸与物件匹配）。
        _suf = ("hand and object only, face and head out of frame, cropped at the wrist, "
                "the fingers are partly hidden behind the object, the visible knuckles "
                "read as a normal human hand, the right hand holds it, the back of the hand "
                "faces the camera and the thumb sits along the left edge of the frame")
        if _back_side:
            _suf += (", the object is turned so its back side faces the camera, "
                     "no logo or title printed on this side")
        return {
            "char_short": "",
            "part_only": True,
            "framing_short": "medium close-up on the hand and the object it holds",
            # 【#295】原 prefix 写「hand and object fill most of the frame」——9:16 竖幅上
            # 这句直接把一只手放大到占满整幅，用户看到的是"巨手 + 工牌悬在掌心"（s3/s5/s26）。
            # 真实手持工牌的比例：手占画面 1/4～1/3，袖口从下缘入画，背景仍可读。
            "prefix": ("medium close-up shot of a hand holding the object at arm's length, "
                       "five fingers with normal proportions, the hand occupies about a "
                       "third of the frame, the sleeve and wrist enter from the bottom edge, "
                       "the object sits at natural pocket size, background of the location "
                       "readable behind the hand"),
            "suffix": _suf,
        }
    return {
        "char_short": "",
        # 【#347】P21 s15 现场：原模板 `extreme close-up on the hand only` +
        # `the hand and fingers fill most of the frame` + `hand only` 三件套，
        # 出来是一只没有身体、没有玻璃的巨拳冲向镜头，指节还多了一节。
        # 三处病根：① 没有任何承载物，手只能悬在空中 → 手必须连同它按着/握着的东西一起入画；
        # ② "fill most of the frame" 把一只手放大到整幅 → 固定成 1/3，剩下的留给那个物件；
        # ③ "exactly four fingers and one thumb, five digits total" 是 #295 已经踩过的坑
        # （数指头会让模型真去数，s1/s3/s5 全出三指），这里同样删掉，交给正向解剖锚。
        "framing_short": "close-up of the hand pressed against the surface it is touching",
        "prefix": ("close-up shot of a single hand pressed flat against the surface it touches, "
                   "the surface is in the same frame as the hand, in focus where they meet, "
                   "the hand occupies about a third of the frame with realistic size, "
                   "palm and knuckles in sharp focus"),
        "suffix": ("cropped at the wrist, the face stays out of frame, the hand carries the "
                   "action it is doing and the surface it touches enters the frame with it, "
                   "the wrist and forearm connect to the edge of the frame so the hand has a body"),
    }


# 物件"贴身"的部位（#355 P22 s7）：动作拍的是"身体某处 + 压在它上面的东西"，
# 既不是整张脸的特写，也不是只有物件的空镜。
# 【#363 P24 现场】顺序=优先级，远端小部位优先：
# s23 动作写「手掌包裹着变红的红笔，手指关节扣死在笔杆上，手臂青筋凸起」，
# 旧顺序把最靠前的「手臂」当锚点，出图成了"上臂特写"——观众看不到笔，也看不到手。
# 有掌心/手背/指腹/手腕可拍时，绝不退到上臂/肩。
_BODY_ANCHOR_ZH = ("掌心", "手掌", "手背", "指腹", "指节", "指尖", "手指",
                   "手腕", "拳头", "手臂", "小臂", "肩膀", "肩头", "肩", "后背", "背部",
                   "胸口", "胸膛", "腰", "腰侧", "膝盖", "脖颈", "脖子")
_BODY_ANCHOR_EN = {
    "肩膀": "shoulder", "肩头": "shoulder", "肩": "shoulder",
    "后背": "upper back", "背部": "back", "胸口": "chest", "胸膛": "chest",
    "腰": "waist", "腰侧": "side of the waist", "膝盖": "knee", "手腕": "wrist",
    "脖颈": "back of the neck", "脖子": "neck", "手臂": "upper arm",
    "小臂": "forearm", "手背": "back of the hand", "掌心": "palm", "手掌": "palm",
    "指腹": "fingertip pad", "指节": "knuckles", "指尖": "fingertip",
    "手指": "fingers", "拳头": "fist",
}


def _outfit_of(looks: str) -> str:
    """从角色外观串里抽出服装片段（只留衣物词所在的逗号分段）。

    【#355 第三版现场】局部特写把 char_short 清空后，服装只剩"参考图"这一条线索，
    写实底模把灰西装画成蓝色衬衫（QC 判 identity fail）。服装必须写进文字。
    """
    _CLOTH = ("blazer", "jacket", "shirt", "t-shirt", "tee", "coat", "trench",
              "sweater", "hoodie", "vest", "uniform", "dress", "skirt", "trousers",
              "pants", "jeans", "shorts", "sneakers", "shoes", "boots", "loafers",
              "scarf", "apron", "西装", "衬衫", "外套", "大衣", "毛衣", "校服",
              "长裤", "牛仔裤", "裙", "鞋")
    out = []
    for seg in str(looks or "").split(","):
        s = seg.strip()
        if s and any(w in s.lower() for w in _CLOTH):
            out.append(s)
    return ", ".join(out)


def _body_detail_vars(zh_action: str, shot_size: str, props, char_names,
                      looks: str = "") -> dict | None:
    """物件贴在身上的**局部特写**（背带勒肩、纸片贴胸口、绳子缠手腕）。

    【#355 P22 s7 现场】镜头卡是「吉他背带勒进瘦削的肩膀，指腹在皮革上磨出红痕」，
    但没有任何现成模板管这一类：`_part_shot_vars` 只管手/脚，落不进来；
    `_prop_closeup_vars` 只管"没有人的纯物件"，也落不进来。两条都不接，
    于是退回通用 `close-up, the subject fills the frame edge to edge, POV shot`——
    Qwen 把"subject"理解成整个人，出成"阿俊伸手冲着镜头"，五指还糊在一起。

    这类镜的正解是**把脸挤出画外、只留那一个部位与压在它上面的物件**：
    既保住"人在场"（不是空镜），又不会把整张脸放大成肖像。
    """
    z = (zh_action or "").strip()
    if not z or "特写" not in (shot_size or ""):
        return None
    if not props or not [c for c in (char_names or []) if str(c).strip()]:
        return None
    part = ""
    for w in _BODY_ANCHOR_ZH:
        if w in z:
            part = w
            break
    if not part:
        return None
    # 【#363 P24 s11/s19 现场】动作是「陈野持刀抵住**林默**的肩膀」，特写却按
    # characters=['陈野'] 组装，锚点部位其实是**另一个角色**的肩 —— 出图会把
    # 凶手的肩当成受害者的肩来拍，观众读不出"刀抵在谁身上"。
    # 判据：锚点前面紧贴「X的」且 X 不在本镜 cast 里 → 这不是本镜的人体局部特写，
    # 退回普通构图（刀 + 两人关系由景别/站位去表达）。
    _m = re.search(r"([\u4e00-\u9fff]{2,3})的\s*" + re.escape(part), z)
    if _m and _m.group(1) not in [str(c).strip() for c in (char_names or [])]:
        return None
    en = _BODY_ANCHOR_EN.get(part) or "shoulder"
    # 【#355】服装写死：只靠参考图会被换成别的颜色/款式（灰西装→蓝衬衫）。
    _fit = _outfit_of(looks) or "the same outfit as the character reference sheet"
    return {
        "char_short": "",
        "framing_short": f"close-up on the {en} only",
        "prefix": (f"close-up detail shot of the {en} only, the prop pressed against the {en}, "
                   f"the material of the prop and the skin meet in sharp focus, "
                   # 【#355 第一版现场】写"部位占满画面"会把衣服一起脱掉（灰西装变裸肩），
                   # 改成"紧但留住领口与衣边"，服装锚不能丢。
                   f"the frame is tight on the {en} while the collar and the garment edge stay visible, "
                   f"the body part is attached to a torso that leaves the frame, "
                   f"a single hand rests on the prop, only the palm and the fingertips in frame, "
                   f"the person wears exactly the garment of the character reference sheet, "
                   f"wardrobe: {_fit}, "
                   f"the prop keeps its real size against the body, no wider than two fingers, "
                   f"it never covers the torso"),
        "suffix": (f"the face and the head stay out of frame, cropped above the collarbone, "
                   f"only that one hand is visible, no other hands, no disembodied limb, "
                   f"the prop keeps its real width against the body, "
                   f"the outfit is unchanged from the character sheet"),
    }


def _prop_closeup_vars(zh_action: str, shot_size: str, props, char_names) -> dict | None:
    """物件特写：动作句里根本没提人，但拆解仍挂着角色 → 画面里就不该有人。

    P14 s24（半截金属芯片在雨中静止悬浮）chars 挂着周城，渲染出来是周城的脸、
    芯片不在画内。判据要求「动作零角色名 + 有道具 + 特写/近景」，人一旦被点名就不动。
    """
    z = (zh_action or "").strip()
    if not z:
        return None
    if not any(k in (shot_size or "") for k in ("特写", "近景", "close")):
        return None
    # 【#388-AH P27 ep15 s24 现场】「未知调度员手指悬在屏幕上方两毫米」——卡片点名了屏幕，
    # 但 props 是空的（拆解没登记手机），于是这条既进不了下面的物件分支（`not props`
    # 直接退货），也不在部位特写里（_PART_OFF_ZH 的"屏幕"先拦），最后只剩
    # `_closeup_face_only` 把服装剥成"male, 40 years old, messy black hair"——
    # 一个跟画面无关的头部锚，屏幕从头到尾没进提示词。出图就是一只没有前臂的
    # 干裂老手悬在缸口上方（用户问"这是什么"）。
    # 判据：动作里有屏幕词 + 有手部词 + 没有面部词 → 屏幕特写，人只以指尖入画。
    if (_SCREEN_PROP_RE.search(z) and _PART_ANATOMY_ZH.search(z)
            and not _PART_FACE_ZH.search(z)):
        return {"char_short": "",
                "suffix": ("the phone screen fills the frame edge to edge, the display surface "
                           "is the only subject in this frame, a tight macro crop inside the "
                           "bezel, a single adult fingertip enters from the top edge of the "
                           "frame and connects to a forearm that stays outside the frame, "
                           "the fingertip hovers two millimetres above the digits without "
                           "touching the glass, a dark interface with a red digital countdown "
                           "glows at the centre of the screen, the digits in sharp focus, "
                           "nothing of the room appears on the glass, "
                           "object only, no person in frame")}
    if not props:
        return None
    if any(n and n in z for n in (char_names or [])):
        return None
    if _PART_FACE_ZH.search(z) or _PART_ANATOMY_ZH.search(z) or _BODY_CONTACT_ZH.search(z):
        return None
    # 【#388-AD P27 ep15 s25 现场】屏幕类道具特写：动作是"手机屏幕上的倒计时从 00:59
    # 跳到 00:00"，道具只有手机，结果判据被"刺眼的红光"里的**眼**字拦了下来（当成
    # 拍脸），于是特写里塞进了程小雨全套外观锚（bible 长串：肤色/发型/制服/badge），
    # 模型看到"穿什么、戴什么"就按中景给构图——要特写，画面却是半身。
    # 单字判据的老坑（同 #388-AA 的"坐标"撞"坐"）。这里给屏幕类单独一条更硬的表述：
    # 画面被屏幕/屏幕内容填满，不出现脸与服装。
    _screen = any(_SCREEN_PROP_RE.search(str(p or "")) for p in props)
    # 【#388-AF】屏幕特写的后缀一度写成 `no face, no clothing, no hands crossing the screen`
    # —— 两句都踩坑：
    #   ① 正向里的否定从句 Qwen 基本无视（用户口径早就定了：否定只走 negative）；
    #   ② 更要命的是它命中了 `_NONHUMAN_RE`（正则里有 `no face`），于是这条"纯屏幕镜"
    #      在组装末尾被当成非人镜，追加 `the claws and hands are bare bone ...`。
    #      s25 因此画出一双骨爪 + 一个穿制服的人（钳在屏幕前），要特写出成中景。
    # 改成纯肯定式，并且不再出现任何"人"的否定/肯定词。
    # 【#388-AF 二修】后缀里必须保留 `object only, no person in frame` 这条**老标记**：
    # `_obj_only_shot`（决定要不要喂脸锁/立绘参考图）、`_char_names`（质检期望人数）
    # 全都认它。只留"只有屏幕"的自然语言，参考图会照旧喂进去 —— 脸锁一进编辑通道，
    # 就等于下单"画这个人"，提示词再写"画面里只有屏"也压不住（s25 又出成她举着手机）。
    return {"char_short": "",
            "suffix": ("the phone screen fills the frame edge to edge, the display surface is "
                       "the only subject in this frame, a tight macro crop inside the bezel, "
                       "screen content in sharp focus, object only, no person in frame"
                       if _screen else
                       "object only, no person in frame, macro product shot")}


def _best_action(beat: str, full: str) -> str:
    """挑动作句：beat 是 full 的开头时，用 full（beat 常常只有半个动作）。

    【2026-12-08 现场（项目 7 s7/s3）】拆解给的 trigger beat 是
    `lin mo turns`，而 subject_action 是
    `lin mo turns and runs towards the driver's seat, passenger follows closely`。
    只取 beat，"跑向驾驶座"这个本镜的核心动作整段消失，提示词剩两个人在原地"转头"。
    beat 本来就该是 full 的浓缩版，所以只要它出现在 full 开头，就用 full。
    """
    b = (beat or "").strip()
    f = (full or "").strip()
    if not b:
        return f
    if not f:
        return b
    norm = lambda x: re.sub(r"[\s,.;:]+", " ", x.lower()).strip()
    nb, nf = norm(b), norm(f)
    # 【#303】拍到一半是中文就等于没动作：翻译漏项时 beat 仍是中文原句，
    # 而英文 full 已经译好（P14 s14 实测）。这种情况下必须选英文那句。
    if _has_cn(b) and not _has_cn(f):
        return f
    if len(nb.split()) < 8 and nf.startswith(nb):
        return f
    return b


def _posture_ok(phrase: str, action_en: str, action_cn: str = "") -> str:
    """体位短语与本镜动作冲突时丢弃（#340）。

    【P20 现场】s5 是"拔剑、剑尖指咽喉"，提示词里却是
    `wide shot, …, running, Han Duo pulls the long sword three inches out`——
    体位的 run 是拆解模型随手给的，与"拔剑对峙"反向，QC 判内容不符。
    s8 半蹲撑地却写 `both standing`，s12 悬浮抛剑却写 `standing`，同一种撞车。
    """
    if not phrase or not (action_en or action_cn):
        return phrase
    low = f"{action_en} {action_cn}".lower()
    clash = (
        ("standing", r"(squat|kneel|crouch|lying|lies|drops?|dropping|falls?|falling|"
                     r"jumps?|jumping|leaps?|leaping|springs?|hops?|"
                     r"hovers?|hovering|floats?|floating|suspended|半蹲|蹲|跪|坠|浮|悬|跃|纵身)"),
        ("standing", r"\bpulls? the (long )?sword\b"),
        ("running", r"(pulls?|draws?|grips?|gripping|points?|holds?|squat|drops?|"
                    r"falls?|hovers?|拔剑|对峙|坠落|悬)"),
        ("lying down", r"(stands?|standing|squat|hovers?)"),
    )
    for key, pat in clash:
        if phrase.strip().lower().endswith(key) and re.search(pat, low):
            return ""
    return phrase


def _posture_phrase(posture: dict[str, str], names: list[str], size: str = "") -> str:
    """体位短句：单人直接给 sitting；多人逐人给 one sitting, one standing。

    特写/近景不注入：这类镜主体是脸或手，"sitting" 只会把构图往全身拽
    （与 `_carry_state` 同一条规则）。
    多人同体位合并成 both running —— 逐人写会输出 "one running, one running"，
    模型读到两个 one 容易理解成"两个人各自跑向两边"，画面反而散。
    """
    if any(k in (size or "") for k in ("特写", "近景", "close", "detail")):
        return ""
    seq = [posture.get(n, "") for n in names if posture.get(n)]
    if not seq:
        return ""
    if len(seq) == 1:
        return _POSTURE_EN.get(seq[0], "")
    if len(set(seq)) == 1:
        return f"both {_POSTURE_EN.get(seq[0], seq[0])}"
    return ", ".join(f"one {_POSTURE_EN.get(k, k)}" for k in seq)


def _state_has_person(t: str, names: list[str] | None = None) -> bool:
    """承接句里有没有"人"。纯道具/空镜状态不能当人物承接锚。

    【2026-12-08 现场（项目 7 s7）】s6 是碎纸特写，state 写成
    `shattered paper pieces floating in air, text visible`。s7 是"两人跑向驾驶座"，
    却把碎纸整句搬成 `still shattered paper pieces floating in air` ——
    前一句还在拍纸片，下一句就要求两人狂奔，画面必然对不上。
    """
    low = (t or "").lower()
    if not low:
        return False
    for n in names or []:
        if str(n).strip() and str(n).strip().lower() in low:
            return True
    for w in ("hand", "finger", "face", "eye", "body", "clothes", "shirt", "coat",
              "jacket", "hair", "knee", "shoulder", "fist", "arm", "leg", "throat",
              "breath", "he ", "she ", "his ", "her ", "they ", "wearing", "holding"):
        if w in low:
            return True
    return False


def _carry_state(prev_state: str | None, cur_state: str | None = None,
                 prev_blocking: str | None = None, nchar: int = 1,
                 cur_size: str = "", names: list[str] | None = None,
                 prev_names: list[str] | None = None) -> str:
    """把上一镜"结束状态"搬进本镜首帧，作为承接锚。

    【2026-12-08 现场（项目 7 s1→s2）】短版模板只有 9 个槽，**没有 prev/state**，
    于是相邻两镜之间没有任何"上一镜结束时他在哪、在干什么"的信息：
    s1 林默坐在座位上双手捧纸，s2 直接变成站在过道中央、双腿大开地摆迎战姿势。
    画面单看都还行，接起来就是两个人、两个时刻——用户说的"接不起来"就是这个。

    取值优先级：可视 state > 上一镜 blocking > 空。
    输出插在景别之后、动作之前：`wide shot, still hands gripping paper tightly, …`
    用 still 明示"延续"，避免模型把它当成这一镜新发生的事。
    """
    # 特写/近景不加承接：主体就是脸或手，char_short/props 已经锁死内容，
    # 再塞"上一镜的站位"只会把构图拽远（s10、s27 实测会把背景里的人和手一起画进来）
    if any(k in (cur_size or "") for k in ("特写", "近景", "close", "detail")):
        return ""
    # 上一镜的人不是本镜的人 → 没有可承接的对象。
    # 【2026-12-08 现场（项目 7 s8→s9）】s8 是乘客的脸在暗处、眼睛发光（特写），
    # s9 是林默在全景里听到广播。s9 却承接到 "still passenger's face in shadow,
    # eyes glowing faintly" —— 画面要求的是"乘客的脸"，实际要拍的是林默站过道，
    # 两者对不上。承接只在两镜有共同角色时才成立。
    _pn = [str(x) for x in (prev_names or []) if str(x).strip()]
    _cn = [str(x) for x in (names or []) if str(x).strip()]
    # 【#263】本镜是空镜/纯道具镜，就没有"谁的什么状态"可承接——承接只会把上一镜的
    # 人搬进空镜（ep9 的 s15 空车厢里站着两个人，就是这么来的）。
    if not _cn:
        return ""
    if _pn and _cn and not (set(_pn) & set(_cn)):
        return ""
    t = (prev_state or "").strip().strip(" ,.;")
    if not (_state_is_visual(t) and _state_has_person(t, names)):
        t = ""
    if not t and _state_has_person(prev_blocking or "", names):
        t = _blocking_brief(prev_blocking, nchar)
    if not t:
        return ""
    # 【#263】承接句只继承"身外之物"，不继承"上镜的姿势"。
    # 现场（ep9 成片）：连续几镜的首帧几乎一样，追下去是这里——
    # state 常写成"坐在窗边/站在过道/手里攥着票"，整句搬成 "still Lin Wan sits by the
    # window" 之后，下一镜的**构图主语**就变成了上一镜的动作，模型照着画同一张图，
    # 只把镜头推近一点。承接应该带的是"票还在她手里/衣服还湿着"这类状态，
    # 姿势属于本镜自己的动作句，不该由上一镜指定。
    _POSE_V = re.compile(
        r"\b(sits?|sitting|stands?|standing|walks?|walking|runs?|running|turns?|turning|"
        r"looks?|looking|gazes?|leans?|leaning|kneels?|kneeling|lies?|lying|"
        r"reaches?|lifting|lifts|raising|raises|stops?|stopping)\b", re.I)
    _KEEP_V = re.compile(r"\b(holding|holds|grip\w*|clutch\w*|carrying|wearing|wear|"
                         r"blood\w*|wet|damp|torn|bandage\w*)\b", re.I)
    # 【#304】构图词也一起剔除：上一镜是手部特写时，它的 blocking 常常整句就是
    # "Close-up of Zhou Cheng's lowered hand at center"，照抄进下一镜等于命令模型
    # 把镜头推到手上去（S5 拆成中全景后提示词里还带着这句，模型继续出巨手）。
    _FRAMEY = re.compile(r"\b(only|frame|capture|in shot|fills the frame|composition|"
                         r"close-?ups?|medium shot|wide shot|extreme wide|two-shot|"
                         r"framed from|in frame|at center|centered)\b", re.I)
    # 【#340】面部表情不进承接。P20 s5 的承接串成了
    # `still blood on lips, eyes burning with determination`：上一镜写了"嘴角溢血、
    # 眼神燃起决绝火光"，`_KEEP_V` 认领了 blood 于是整段被搬进本镜——可这一镜拍的是
    # 拔剑对峙，模型却先画一张带血的怒脸，QC 直接判"内容与动作不符"。
    # 规则：段里出现面部词且没有手持/衣物/伤情对象 → 属于表情，丢弃。
    _FACEY = re.compile(r"\b(lips?|mouth|eyes?|gaze|brows?|eyebrows?|teeth|cheeks?|"
                        r"eyelids?|expression|stares?|glare|glares?)\b", re.I)
    _PROPISH = re.compile(r"\b(holding|holds|grip\w*|clutch\w*|carrying|wearing|wear|"
                          r"wet|damp|torn|bandage\w*|wrapped|draped|stained)\b", re.I)
    _segs_keep = []
    for _sg in [x.strip() for x in t.split(",") if x.strip()]:
        if _FRAMEY.search(_sg):
            continue
        if _FACEY.search(_sg) and not _PROPISH.search(_sg):
            continue
        if _POSE_V.search(_sg) and not _KEEP_V.search(_sg):
            continue
        _segs_keep.append(_sg)
    t = ", ".join(_segs_keep).strip(" ,.;")
    if not t:
        return ""
    # 只出现在特写里才看得清的部位（眼睛/脸/喉结/屏幕）不能当全景的承接锚：
    # s23（林默翻白眼特写）→ s24（仰拍全景）会拼出 "still Lin Mo's eyes,
    # rolling violently, one standing, one lying down"，等于要求全景里画一对眼睛。
    if not any(k in (cur_size or "") for k in ("中景",)):
        if re.match(r"^(?:(?:the|his|her|their)\s+|\w+(?: \w+)?'s\s+)?"
                    r"(eyes?|face|mouth|lips|throat|screen|pupils?)\b", t, re.I):
            return ""
    # 与当前镜同状态时不重复写（连续同状态镜会白吃 6 个词的预算）
    if cur_state and t.lower() == (cur_state or "").strip().strip(" ,.;").lower():
        return ""
    # 首段若是纯体位（still sitting），交给 posture 槽去说，避免
    # "still sitting, holding the paper, one sitting, one standing" 这种连说两遍
    _segs = [x.strip() for x in t.split(",") if x.strip()]
    if _segs and _segs[0].lower().split()[0] in (
            "sitting", "standing", "lying", "kneeling", "crouching", "leaning",
            "running", "walking"):
        _segs = _segs[1:]
        t = ", ".join(_segs)
    if not t:
        return ""
    words = t.split()
    if len(words) > 9:
        t = _trim_state(t, 9) or " ".join(words[:9])
    if not t:
        return ""
    # 状态本身已带 still（"still holding paper tightly"）时不要叠成 "still still"
    if t.lower().startswith("still "):
        return t
    return f"still {t}"


_SIZE_WORDS = ("wide view", "wide shot", "wide angle", "extreme long shot", "long shot",
               "full shot", "full body", "medium shot", "medium close-up", "close-up",
               "extreme close-up", "establishing shot", "aerial view")


_EMPTY_SCENE_WORDS = ("empty", "no one", "nobody", "vacant", "deserted", "abandoned",
                      "unmanned")


def _fix_empty_blocking(shots: list[dict]) -> None:
    """拆解层的自相矛盾：characters 里有人，blocking 却写"空车厢"。

    项目 7 全片 27 镜里有 2 例（s2/s9，而且都是全景）：
      characters = ["林默"]，blocking = "empty subway car, rain hitting windows"
    后果是这一镜**根本没有任何"人在哪、什么姿态"的信息**，wide 镜里模型只能
    自己摆一个姿势——s2 就是这么出成"过道中央双腿大开迎战"的。

    这类矛盾数据一旦进到 video_prompt 的 blocking 槽也会继续污染，所以在
    拆解阶段就修正：用 action 派生一句"谁在画面里、在做什么"。
    """
    for sh in shots:
        bk = (sh.get("blocking") or "").strip()
        names = [str(n).strip() for n in (sh.get("characters") or []) if str(n).strip()]
        if not bk or not names:
            continue
        low = bk.lower()
        if not any(k in low for k in _EMPTY_SCENE_WORDS):
            continue
        act = (sh.get("action") or "").strip()
        subj = " and ".join(names[:2])
        sh["blocking"] = f"{subj} in frame, {act}" if act else f"{subj} in frame"


def _strip_dup_size(composition: str, framing: str) -> str:
    """删掉构图槽里与景别槽重复的词（"wide shot, ..., wide view, ..."）。

    【2026-12-08】s2 的首帧提示词里 "wide shot"（景别槽）和 "wide view"
    （构图槽）同时出现，还叠了一句 "full spatial layout readable"。
    这类重复不增加信息，只挤掉后面的动作/光位预算；SDXL 通道更是直接吃 77 token。
    """
    f = (framing or "").lower()
    out = []
    for p in (composition or "").split(","):
        pl = p.strip().lower()
        if not pl:
            continue
        # 景别槽已经有景别了，构图槽里的景别词一律让位。
        # 第一版写成 "同时出现在 framing 里才删"，实测 "wide view" 与 "wide shot"
        # 字符串不同→一个也删不掉，等于没生效。
        if pl in _SIZE_WORDS and f:
            continue
        out.append(p.strip())
    return ", ".join(out)


# 【#306 现场·写实玄幻 P14】景别只剩一个形态词时，底模对「远景/全景/特写」的
# 理解会往中间退：S1 写着 "extreme wide shot" 却交出中景（人占满画幅、环境看不见），
# S17/S22 写着 "close-up" 却交出中景。原因是形态词没有给出**画幅占比**这个唯一
# 能被扩散模型执行的信息。这里给三档补一句占比锚（≤9 词，不挤爆 77 token）。
_SIZE_ANCHOR = {
    # 第一版只有 "subject small in frame"，VL 仍读作中景（人物占到画高 40%）：
    # 补「远距离 / 极小占比 / 只占画高几分之几」这组可数的信息，再压一次机位。
    "远景": ("the figure is tiny and far away in the distance, seen from far, "
           "the character is less than one-fifth of the frame height, "
           "the empty environment fills most of the picture"),
    # 【#349】第二版写的是 "the body spans about three quarters of the frame height,
    # head near the top edge and feet near the bottom edge" —— 这是**站姿专属**的指令，
    # 一旦本镜是「背靠墙壁滑坐在地、身体蜷缩成弓形」，它就变成了硬矛盾：
    # 蜷着的人只占画高四成多，要满足"占四分之三、头贴上边、脚贴下边"，
    # 模型唯一的解法是**把腿拉长摊开**——于是出了"人比整条收银台还长"（P21 s14 第 4 版）。
    # 现在只要求"整个人在画内、上下有留白、不被拉长去够边"，不再规定占画高多少：
    # 站姿自然落在六成上下，坐姿/跪姿按真实折叠比例走，模型没有拉长的动机。
    # 【#351】占比句必须放在**景别锚里**（提示词最前面），不能只写在尾巴上：
    # s14 第 10 版把"不到三分之一"写在末尾，模型直接忽略，出图人占 45% 且脚被裁出画外。
    # 长提示词的后段会被忽略（P9 s20 的旧账），所以定量约束要跟着景别词一起出现。
    # 【#351 第四轮】"about one third"写在句中还被当成软建议（第 12 版实测占 50%）。
    # 改法：把"人小"提到**句首、紧跟景别词**，并换成"less than one third"这种上界表述；
    # 同时把"远景机位"（seen from a distance）作为语境，模型才会把镜头往后拉。
    # 【#359e】"the store interior and shelving dominate the picture" 原本是为 P21
    # 便利店 sit-com 场景写的，写死在通用全景锚里 → 荒野废墟/军帐的首帧提示词里
    # 全带着"店面与货架主导画面"，模型据此在废墟里画书架（P23 s1 实测）。
    # 现在由 `_frame_fill_clause()` 按场景类型给：零售场景才提货架货柜。
    "全景": ("the figure is small and takes up less than one third of the frame height, the whole "
             "figure from head to feet entirely inside the frame with margin above the head and "
             "below the feet, {fill}, natural "
             "life-size body length in real proportion, never stretched or elongated to reach the "
             "frame edges"),
    # 【#425e】原句 "the subject fills the frame edge to edge, no empty room around it"
    # 是为"特写被画成全景"写的（#306）。但配上「定妆照当 init」这条链路之后，它把
    # 背景也一起抹掉了：P47 ep1 s3/s7/s12/s23 四镜全是灰底正面大头，接成片像证件照翻页。
    # 现在保留"头肩占满"的构图指令，但**要求头后的空间仍在**，并显式否掉棚拍白底。
    "特写": ("the head and shoulders fill the frame, the space behind the subject stays "
             "visible in soft focus, natural depth of field, not a plain studio backdrop"),
}


def _framing_short(size_raw: str, ctx: str = "") -> str:
    """景别短语（只留第一个形态词，如 "close-up"）。
    _en_size 会带解释从句（"close-up, face fills the frame, subtle micro-expression visible"），
    短提示词里只要景别本身；远景/全景/特写再补一句画幅占比锚（#306）。
    ctx：本镜的场景/动作原文，用来判断"填充画面的是什么"（#359e）。"""
    head = _clip_words(_en_size(size_raw or "").split(",")[0], 4)
    anchor = _SIZE_ANCHOR.get((size_raw or "").strip())
    if anchor:
        anchor = anchor.replace("{fill}", _frame_fill_clause(ctx))
    return f"{head}, {anchor}" if head and anchor else head


def _strip_hand_macro(comp: str, size_raw: str) -> str:
    """非特写镜的构图里删掉"强调手部动作"这类微距指令。

    【#303 现场】P14 s5 构图原文是「近景构图，强调手部动作与工牌落地的动态关系」。
    构图槽是模型最当真的指令，于是它照着"强调手部"拍了只手的大特写，
    景别槽（medium close-up）被完全无视。手部强调只对特写成立，其余镜删掉这半句。
    """
    if not comp or any(k in (size_raw or "") for k in ("特写", "大特写")):
        return comp
    out = []
    for part in comp.split(","):
        if re.search(r"手部|手指|手掌|指尖|\bhand\b|\bhands\b|\bfingers?\b|\bpalm\b",
                     part, re.I):
            continue
        if part.strip():
            out.append(part.strip())
    return ", ".join(out)


_HAND_SUBJ_RE = re.compile(
    r"^([A-Z][\w'\-]*(?:\s+[A-Z][\w'\-]*)?)'s\s+(?:right\s+|left\s+)?"
    r"(hand|hands|fingers|fingertips|thumb|palm|arm)\b\s*(.*)$", re.S)


def _dehand_subject(action: str, size_raw: str) -> str:
    """把「某某的手在做…」改写成「某某用一只手做…」。

    【#303 第三次现场】P14 s5 / s22 连改三轮提示词都还是巨手：
    action 槽的主语本身就是 hand（"Zhou Cheng's right hand slowly pulls out…"），
    Qwen Image 见到"手 + 具体微动作"就当手部微距来拍，景别槽写 medium close-up 也没用。
    主语换成人以后，"手"退回工具位，模型才会按景别画上半身。
    特写镜不改：特写本来就该拍手。
    """
    if not action or any(k in (size_raw or "") for k in ("特写", "大特写")):
        return action
    m = _HAND_SUBJ_RE.match(action.strip())
    if not m:
        return action
    name, _part, rest = m.group(1), m.group(2), m.group(3).strip()
    if not rest:
        return action
    rest = rest[0].lower() + rest[1:] if rest[:1].isupper() else rest
    return f"{name} {rest}, using one hand"


def _empty_prompt_clean(prompt: str, n_people: int) -> str:
    """空镜提示词里不许留 close-up。

    【#303 二次现场】S9 的景别槽已经换成 "detail shot of the empty space"，
    但动作句原文 "Empty shot at the last bus station, close-up" 里的 close-up 还在，
    Qwen 依旧交了张人脸侧脸大特写。空镜的 close-up 一律降级成 detail view。
    """
    if n_people or not prompt:
        return prompt
    out = re.sub(r"\b(?:extreme\s+|medium\s+|macro\s+)?close-?up\b", "detail view",
                 prompt, flags=re.I)
    return out


# 【#342】"物质自己在动"的动作词：泥/水/血/火星/尘/雨帘/纸片这类被搅动的碎片，
# 空镜特写要贴着它们拍，不能退成环境全景。
_SUBSTANCE_ACT_RE = re.compile(
    r"splash|spray|spatter|scatter|suspend|suspends|settle|drip|drift|swirl|flutter|"
    r"tumble|rolls?|spill|ripple|shatter|burst|flare|vibrat|"          # 英文
    r"溅|洒|扬|飘|散|浮|坠|滴|晃|碎|翻涌|腾起|蒸|洒落",                 # 中文（中文槽也传进来）
    re.I)


def _closeup_scene(scene_concept: str, framing: str, n_people: int, int_ext: str = "") -> str:
    """【#342】空镜特写不许把整条场景概念写进提示词。

    P21 s24 是「便利店电子屏数字跳变·特写」，场景锚写着
    `unattended convenience store interior, neat rows of fully stocked shelves`，
    模型照着这条交了一张收银台+货架全景（QC：要特写、画面接近全景；画风还滑成写实照片）。
    `detail view` 这类景别词压不过一条完整的空间描述——空镜特写只需要
    "那块表面 + 光"，地点退成虚化背景，由前后镜交代。
    """
    txt = str(scene_concept or "")
    if n_people or not txt:
        return txt
    if not re.search(r"\bclose-?up\b|detail view|tight insert|特写", str(framing or ""), re.I):
        return txt
    bg = "a dark blurred street behind the detail" if str(int_ext or "").strip() == "外" \
        else "a dark blurred interior behind the detail"
    # 注意：这里不能带 "close-up/detail view" 字样——下游 `_scene_short` 会再改一次，
    # 拼出 `an detail view detail of the place` 这种坏词（P21 s24 实测）。
    return f"{bg}, the location itself is out of focus and not readable"


def _empty_shot_framing(framing: str, n_people: int, props=None, action: str = "") -> str:
    """空镜不许用 close-up 当景别。

    【#303 现场】P14 s9 是「空镜·末班站台特写」，提示词因此写成
    "Empty shot at the last bus station, close-up"。Qwen Image 读到 close-up 就交了一张
    占满画面的**人脸大特写**——空镜的 close-up 在模型语料里几乎只对应"人脸特写"，
    负向里的 people/face 压不住（Qwen 对负向本来就钝）。
    空镜要"特写"，正确说法是"空场地的细节"（长椅、站牌、积水），不是 close-up。

    【#340】但空镜里**有道具**时，写"空场地的细节"会把画面推成环境全景：
    P20 s19 是「断剑表面血字迸光」的道具特写，模板给了 "detail shot of the empty space,
    the place itself is the subject"，模型交了一张整条洞窟的远景，QC 判"要特写、画面接近全景"。
    有道具的时候，景别要落到**物件表面**上。
    """
    if n_people or not framing:
        return framing
    # 【#391】空镜 + 远景/全景：`_SIZE_ANCHOR["全景"]` 那句"人只占不到三分之一画高、
    # 从头到脚都要在画内"是给"人在广景里"写的。空镜没有人却照样带着这句 →
    # 模型只能往画面里凭空塞一个人（P30 s22 是「阁楼全景 + 灯光晕 + 木偶」，提示词里
    # 却写着 the figure is small…，一跑就是一屋子人）。空镜的广景要讲"空间与陈设占画面"。
    if re.search(r"establishing|wide shot|long shot", framing, re.I) and "figure" in framing.lower():
        return ("wide establishing shot of the empty space, no person in frame, "
                "the set itself fills the frame, full spatial layout readable, "
                "props and furniture carry the scale, nothing cropped at the edges")
    if re.search(r"\bclose-?up\b|\bmedium\b", framing, re.I):
        _is_close = bool(re.search(r"\bclose-?up\b", framing, re.I))
        if props:
            return ("macro close-up on the object surface, the object fills the frame edge to edge, "
                    "shallow depth of field, the surroundings fall out of focus")
        if not _is_close:
            # 空镜"中景"：留一点空间，但不给广角全景。
            return ("medium detail view of the spot where this beat happens, one surface or object "
                    "dominates the frame, the space beyond it falls out of focus, "
                    "no wide establishing view of the location")
        # 【#342】没有任何道具、但画面主体是**物质在动**（泥点溅起 / 水花 / 火星 / 尘埃）时，
        # "detail shot of the empty space, the place itself is the subject" 会把场景整条画出来：
        # P21 s3 是「泥点溅起·特写」，模型交了一张整条雨巷的广角（QC 判"要特写、画面接近全景"）。
        # 空镜的"特写"必须落在**那块地面**上，并且明确禁止广角街景。
        if _SUBSTANCE_ACT_RE.search(str(action or "")):
            return ("extreme close-up on the patch of ground where the motion happens, the stirred "
                    "substance and the flying particles fill the whole frame, no hands, no arms, "
                    "no person in the frame, the "
                    "wet surface texture fills the lower half edge to edge, the background dissolves "
                    "into a soft out-of-focus wall, no wide street view, no readable architecture")
        # 【#342】空镜特写的主体是**电子屏**时，必须点名"那块屏"本身。
        # P21 s24 是「便利店电子屏数字跳变·特写」，"the detail that carries this beat"
        # 这种泛化说法让模型把整个便利店画了出来（QC：要特写、画面接近全景）；
        # 一次真机出图更离谱——画成一块巨大的"头顶双屏"，两个数字并排。
        if re.search(r"\bscreen\b|\bdisplay\b|\bmonitor\b|屏|数字", str(action or ""), re.I):
            return ("extreme close-up on one small electronic display panel, the panel itself fills "
                    "the middle of the frame, its glowing digits are the only thing in focus, the "
                    "plastic housing edge is visible around the digits, everything else dissolves "
                    "into soft green bokeh, no wide view of the room, no readable shelves, "
                    "only one screen in frame")
        # 【#342】剩下的空镜特写（没有道具、动作也不是物质飞散）仍然不能退回
        # "the place itself is the subject"——P21 s24 是「电子屏数字跳变·特写」，
        # 那句话把它画成了室内全景（QC：要特写、画面接近全景）。
        # 空镜说"特写"必须是**承载这个 beat 的那块表面**，空间只能虚着暗示。
        # 【#401 P31 s12/s14/s16 现场】旧句写 `fills most of the frame at arm's length`——
        # "臂长距离"被底模读成"有人在举着它"，于是空镜特写里长出一只巨手/一条手臂
        # （QC：本镜是空镜，画面却有 1 人；手部尺度失真：左手比正常大两倍以上）。
        # 空镜应该只承诺"这块表面自己占满画面"，并显式把人和手排除在画面外。
        # 【P47·2026-12-31】兜底句原来只有 "the detail that carries this beat" 这种泛称。
        # P47 ep1 s2/s8/s9 三镜（瞳孔血光/符文浮现/巨浪拍崖）都落到这条分支：
        # 提示词里没有任何具体主体，出图只能瞎猜，等于白烧一次 GPU。
        # 这里把本镜动作原文补成"这拍的主体"，让兜底也有内容可画。
        # 【#425c P47 ep1 s6/s9/s22 现场】上面这条"把动作原文当主体"的补丁，前提是
        # 动作槽已经是**英文**。实际这三镜的动作槽是中文原文（"巨浪拍击断魂崖岩壁"、
        # "无主体动作"），于是英文提示词里长出 "namely 中景/居中 巨浪拍击断魂崖岩壁"——
        # Qwen 见到中文原样照抄，出图既不是浪也不是崖。含中日韩字符一律不注入，
        # 宁可退回通用兜底句，也不让中文污染提示词。
        _act = str(action or "").strip().rstrip("。.")
        if _act and len(_act) <= 140 and not _CJK_RE.search(_act):
            return ("extreme close-up on the subject of this beat, namely "
                    + _act +
                    ", that subject fills the whole frame edge to edge, its surface is legible, "
                    "no hands, no arms, no fingers, no person in the frame, the space behind it "
                    "dissolves into soft out-of-focus depth, no wide view of the room, "
                    "no readable architecture beyond the immediate foreground")
        return ("extreme close-up on the detail that carries this beat, that detail fills the "
                "whole frame edge to edge, its surface is legible, no hands, no arms, no fingers, "
                "no person in the frame, the space behind it dissolves into soft out-of-focus "
                "depth, no wide view of the room, "
                "no readable architecture beyond the immediate foreground")
    return framing


# 【#338】道具当施动者时，动作句主语会被译文吃掉。
# 现场（P18 ep5 s7）：中文「铁锹挖出半截发黑白骨，白骨卡在土里」→ 译文
# "half-bone emerges from earth"。施动者（铁锹）在译文里整个消失，只在后方的
# 道具槽出现 "a rust-pitted spade ..."。CLIP 读前 30 token 的动作句，看到的是一个
# 无人称事件，于是画出"白骨自己从土里浮出来"，锹把只剩半根在画面边缘。
# 中文原文里"谁在动"是明确的（道具名打头），这里按这个事实把主语补回句首。
_TOOL_LEAD_RE = re.compile(r"^(?:那|这)?\s*(?:一|两|三|半)?\s*(?:把|柄|根|只|盏|块|张|截|面|枚|个|条)?")


def _prop_short_en(base_prompt: str) -> str:
    """道具英文外观串里取最短的可读名词短语（"a rust-pitted spade with ..." → "a rust-pitted spade"）。"""
    head = (base_prompt or "").split(",")[0].strip()
    if not head:
        return ""
    return " ".join(head.split()[:4]).strip()


def _restore_tool_subject(action_zh: str, action_en: str, props, props_db,
                          characters) -> str:
    """道具打头的中文动作，译文丢了道具主语时补回句首（#338）。

    只在空镜（无角色）里做：有人拿道具时主语是那个人，`_bind_subject` 已负责。
    """
    if not action_zh or not action_en or characters or not props:
        return action_en
    body = _TOOL_LEAD_RE.sub("", str(action_zh).strip())
    for name in props:
        if not body.startswith(str(name)):
            continue
        p = props_db.get(name)
        short = _prop_short_en(getattr(p, "base_prompt", "") if p is not None else "")
        if not short:
            continue
        if short.lower() in action_en.lower() or str(name) in action_en:
            return action_en
        # 动作句已经很长时不再加词：CLIP 77 token 里前段权重最高，加词会把动词挤掉
        if len(action_en.split()) > 10:
            return action_en
        return f"{short} in action, {action_en}"
    return action_en


def _two_shot_framing(framing: str, n_people: int, props=None, action: str = "") -> str:
    """双人「特写」改写成「双人特写 two-shot」。

    【#303 现场】P14 s16 镜头卡写的是「特写」，画面里却要同时装下周城和苏芮——
    "close-up + 两个人的全身锚" 是自相矛盾的指令，模型只能往中景退，
    QC 判「要特写、画面是中景」，重跑再多遍也过不了。
    双人特写本来就该是 "two-shot"：两个头肩占满画幅，不是把两个人拍成远景。
    """
    if n_people < 2 or not framing:
        return _empty_shot_framing(framing, n_people, props, action)
    if re.search(r"\bclose-?up\b", framing, re.I) and "medium" not in framing.lower():
        return framing.replace("close-up", "close-up two-shot").replace("closeup", "close-up two-shot")
    return framing


_HAND_RE = re.compile(r"手部|手指|手掌|指尖|手腕|手背|hand|finger|palm|thumb", re.I)


def _hand_safe_framing(framing: str, hand_centric: bool) -> str:
    """手部动作镜的景别退回「中全景」。

    【#303 六次现场】P14 s5 镜头卡是「近景 + 把滑落的工牌掖回口袋」，构图槽原文
    "强调手部动作与工牌落地的动态关系"。手部在这类镜里一旦进画就必须**很近**才算
    "讲清楚动作"，于是 Qwen 每次都交一张"人物正常 + 画面底部一只占半幅的巨手"：
    构图槽去手部、动作主语降级、contact 段整段删空、负向堆到 6 个 hand 词组，全都没用
    —— 因为"近景 + 手上动作"本身就把手推到了镜头前。
    手进近景就一定会被放大；解法不是继续骂手，而是把景别退回中全景（膝盖以上），
    手自然落回正常比例。代价是这镜少了一点压迫感，换来解剖正确、可进 i2i。
    """
    if not hand_centric or not framing:
        return framing
    if re.search(r"\b(?:extreme\s+|medium\s+)?close-?up\b", framing, re.I):
        return "medium full shot, framed from mid-thigh up"
    return framing


def _apply_hand_safe(framing: str, hand_text: str, size_raw: str) -> str:
    """组合判据：非特写 + 文本里提到手 → 景别退回中全景。"""
    if "特写" in (size_raw or ""):
        return framing
    return _hand_safe_framing(framing, bool(_HAND_RE.search(hand_text or "")))


def _framing_angle_short(size_raw: str, angle_raw: str = "", ctx: str = "") -> str:
    """景别 + 机位短语（导演台"机位"按钮的画面后果）。

    机位决定心理关系（仰拍=主角强势 / 俯拍=被观察 / 斜角=不安 / 过肩=站在身后），
    但平视是默认基准不写（省 token，也给 77 token 预算留位置）。
    """
    size = _framing_short(size_raw, ctx)
    a = (angle_raw or "").strip()
    if not a or a == "平视":
        return size
    ang = ANGLE_SHORT.get(a) or _clip_words(_en_angle(a).split(",")[0], 3)
    return f"{size}, {ang}" if size else ang


# 【2026-12-08 现场（项目 7 s22）】"背景凭空加元素"第一大来源：`light` 槽里写着
# "red glow from earlier scene still lingering in the background" 这种**承接叙事**。
# 它读起来像照明说明，实际是上一镜的剧情残留，进提示词后模型照字面画了一片火光，
# 掐喉特写的背景被烧成橙色。光位槽只允许物理光（方向/性质/色温），凡是"从前一镜
# 留下来的""还没散去"这类相对时间的描述一律不认，换成中性室内光。
_LIGHT_STORY_RE = re.compile(
    r"(from (the )?(earlier|previous|last|prior) (scene|shot|frame|moment)"
    r"|still lingering|lingering|left over from|leftover|remains? from|remaining from"
    r"|after (the )?(previous|last) (scene|shot)|carried over|from before)", re.I)
_LIGHT_NEUTRAL = "dim interior lighting"
# 【2026-12-08】第二类非光位句：写的是"变化/对比"而不是光源。
# 项目 7 s2 的 light 是 `sudden contrast between warm interior and dark exterior`
# —— "sudden" 是时间副词，"contrast between A and B" 是修辞结构，模型读不出
# "顶灯是什么颜色、窗光从哪来"。改写成 "A against B" 保留冷暖对照，去掉叙事外壳。
_LIGHT_VAGUE_RE = re.compile(
    r"(?:a |the )?(?:sudden|abrupt|sharp|stark)\s+contrast\s+between\s+"
    r"([^,]+?)\s+and\s+([^,]+)", re.I)


def _light_detemporal(base: str) -> str:
    if not base:
        return base
    # 用 sub 而不是 search+重建：这个函数也会被拿整条长提示词调用（运行时兜底），
    # 直接返回 m.group 会把句子里除了这一小段以外的内容全部丢掉。
    return _LIGHT_VAGUE_RE.sub(
        lambda m: f"{m.group(1).strip()} against {m.group(2).strip()}", base)


def _light_short(light: str) -> str:
    """光位（≤7 词）：只留光源方向与性质，删掉解释性从句。"""
    return _clip_words(_clean(light).split(",")[0], 7)


_TOD_EN = {"夜": "night", "夜晚": "night", "深夜": "late night", "凌晨": "late night",
           "黎明": "dawn", "清晨": "early morning", "早": "morning", "白天": "day",
           "日": "day", "午后": "afternoon", "黄昏": "dusk", "傍晚": "dusk"}
_TIME_WORDS = ("night", "midnight", "dawn", "dusk", "evening", "afternoon", "morning",
               "daylight", "sunset", "sunrise", "noon")


def _light_short_grade(light: str, grade_key: str, tod: str = "") -> str:
    """短版光位 + 光影预设短词 + 时间锚（分镜首帧/尾帧模板只引用 light_short）。

    为什么还要单独加时间锚：`shots.tod` 全片都是"夜"，但 tod 从来不进提示词，
    而 light 槽写的多是"shadows elongate across the floor"「冷蓝灯光打在玻璃上」
    这类**不带时间**的描述。底模看到"中景 + 两个人 + 车厢 + 灯"就会画白天车厢
    （项目 7 s3 实测：整片唯一"开灯日戏"的镜头，前后两镜全是雨夜）。
    这里在 light 首段前补一个 night/dusk，成本 2~3 个 token，换来曝光语义一致。

    为什么不直接复用 _light_short(apply_grade(...))：那个函数只取第一个逗号前的
    片段（刻意压预算），滤镜词块拼在逗号后面会被整段丢掉（实测 golden_hour 完全
    不进 image_prompt）。所以这里显式拼"时间锚 + 原光位首段 + 预设短词"，预算放宽到 12 词。
    """
    from ..light_grades import grade_short
    gs = grade_short(grade_key)
    base = _clean(light).split(",")[0].strip()
    # 承接叙事型"光"（"上一镜的红光还留在背景"）不是光位：整段换成中性室内光，
    # 否则模型会照着字面在背景里画火光/爆炸余烬（项目 7 s22 实测）。
    if base and _LIGHT_STORY_RE.search(base):
        base = _LIGHT_NEUTRAL
    base = _light_detemporal(base)
    t = ""
    low = (base or "").lower()
    if tod and not any(w in low for w in _TIME_WORDS):
        for k, v in _TOD_EN.items():
            if k in str(tod):
                t = v
                break
    if not gs:
        # 注意用 base 而不是 _light_short(light)：base 才带上面那道承接叙事过滤，
        # 早前这里回读原句，s22 的 "red glow from earlier scene…" 照样进提示词。
        return ", ".join(x for x in (t, _clip_words(base, 7)) if x)
    # 预算分配：时间 1 词 + 光位 5 词 + 预设 5 词。原光位那句常很长（"harsh overhead
    # sunlight casting deep shadows under nose and chin"），不先裁就会把预设整段
    # 挤出窗口（实测 golden_hour 只活下来一个 "golden hour"）。
    return ", ".join(x for x in (t, _clip_words(base, 5), _clip_words(gs, 5)) if x)


def _slots_for(n: int) -> list[str]:
    return (["left", "right"] if n == 2 else
            ["left", "center", "right"] if n == 3 else
            ["left", "left of center", "right of center", "right"])


# 【#339】双人镜「谁持武器」必须写死，否则底模按"主角拿剑"的构图先验自己分配。
# P20 现场：s5 动作是「韩铎拔剑出鞘三分，剑尖刺出逼近沈砚咽喉」，提示词只写了
# "Han Duo draws sword three inches"，出图却是**沈砚**举剑指着韩铎——主体整体反转，
# 观众读到的剧情变成"少年反制长老"。
# 判据取自中文动作句（中文人名在动作文本里是可靠的锚，英文名是 LLM 音译，回指不可靠）：
# 武器词向左 30 字窗口内最近出现的人名 = 持械者，再按 characters 顺序翻成站位词。
_WEAPON_WORDS = ("剑", "刀", "匕首", "长枪", "铁枪", "矛", "杖", "拂尘", "弓", "戟", "锤")
#: 【#411】武器"不在手里"的说法。动作里写了这些，"谁握着"就不成立——
#: 现场：P45 ep1 s23 动作是「断剑斜插在礁石上」，提示词却硬写
#: "the weapon is gripped in the hand of the figure at left"，出图成了两人各持一剑对峙。
_NOT_HELD = ("插在", "插着", "斜插", "戳在", "嵌在", "搁在", "落在", "落地",
             "脱手", "丢在", "扔在", "掷在", "放在", "靠在", "断成两截")


def _weapon_owner_clause(names: list[str], action: str) -> str:
    names = [n for n in (names or []) if n]
    if len(names) < 2 or len(names) > 4 or not action:
        return ""
    slots = _slots_for(len(names))
    for m in re.finditer("|".join(_WEAPON_WORDS), action):
        window = action[max(0, m.start() - 30):m.start()]
        near = action[max(0, m.start() - 10): m.end() + 10]
        if any(k in near for k in _NOT_HELD):
            # 武器固定在场景里：不写持有者，改写成"没人握着"
            return (", the weapon is not in anyone's hand in this frame, "
                    "it stays exactly where the action puts it")
        owner, best = "", -1
        for name in names:
            k = window.rfind(name)
            if k > best:
                owner, best = name, k
        if not owner:
            continue
        i = names.index(owner)
        others = [slots[j] for j in range(len(names)) if j != i]
        return (f", the weapon is gripped in the hand of the figure at {slots[i]}, "
                f"the figure at {others[0]} is empty-handed")
    return ""


def _multi_layout_hint(names: list[str], looks: list[str], blocking: str = "",
                       action: str = "", part_only: bool = False,
                       size: str = "") -> str:
    """双人/多人同框的空间锚点（自带前导逗号，模板里直接 {{ layout }}）。

    实测：链式双 IPA 已把两张脸都锁住，但提示词没有布局词时底模只画一个人
    （构图语义单主体）。加上站位词后多人才有明确的空间锚点：
    第一人=左（对应 IPA 参考图 A）…顺序与 _char_ref_paths 一致。
    布局词必须英文（底模不认中文角色名），且要**短**——2026-12-05 实测
    长句版（"arranged at different depths ... group shot composition" 40 词）
    把 CLIP 的 77 token 预算吃光，后面的景别/场景全被截掉。
    """
    n = len(looks)
    if n <= 1:
        return ""
    # 【#359f P23 s2 现场】部位特写（只手/腕/脚）里画面没有脸，却还被塞进
    # "only two people in frame, male 20s at left, fanged serpent at right, clear gaps"
    # 和轴线站位——两句互相打架，出来就是"一只巨拳 + 两个被裁掉半身的人"。
    # 这类镜的构图已经在 framing/action 里写死了，站位句一律不写。
    if part_only:
        return ""
    # 武器归属只在"look 数与 characters 数一致"时才可信（槽位顺序靠这个对齐）
    _w = _weapon_owner_clause(names, action) if len(names or []) == n else ""

    def _tag(look: str) -> str:
        # 取外貌短语的前两个实词做指代（剔除冠词/介词收尾），如 "male 20s" / "female 30s"
        stops = {"with", "in", "on", "the", "a", "an", "of", "and", "wearing", "holding"}
        words = [w for w in (look or "").replace(",", " ").split() if w]
        # 【#359g P23 s2 现场】墨瞳的 looks 以 "fanged serpent demon" 开头，
        # 取前两词就成了 "fanged serpent"——**性别丢了**，同一角色 s1 出女形、s2 出男形。
        # 性别/物种是跨镜唯一的一致性锚，优先级提到"前两词"之上。
        _sex = next((w for w in words
                     if w.strip(".,").lower() in {"female", "male", "woman", "man",
                                                  "girl", "boy", "succubus"}), "")
        _kind = next((w for w in words
                      if w.strip(".,").lower() in {"serpent", "demon", "beast", "dragon",
                                                   "fox", "ghost", "spirit", "wolf"}), "")
        if _sex and _kind and _sex != _kind:
            return f"{_sex} {_kind}"
        if _sex:
            return _sex
        if _kind:
            return _kind
        out = []
        for w in words:
            if w.lower() in stops:
                if out:
                    break
                continue
            out.append(w)
            if len(out) >= 2:
                break
        return " ".join(out) or "character"

    num = {2: "two", 3: "three", 4: "four", 5: "five"}.get(n, str(n))
    slots = ["left", "right"] if n == 2 else (
        ["left", "center", "right"] if n == 3 else
        ["left", "left of center", "right of center", "right"])
    # 【2026-12-08 定稿】人数必须写成 "only N people"：项目 7 s3 是"林默 + 乘客"两人，
    # 旧写法 "two people in frame, male 30s left, male 40s right" 出来后画面里站着三个
    # 同款黑发年轻男人——底模把 age tag 当成了"路人描述"，自己又补了一个。加 only/
    # no other characters 之后计数才有硬约束，同时保留 age tag 做区分（同质化主要
    # 来自"两个人都是青年男性"这个组合，age 反而是唯一可用的区分维度）。
    if n > 4:
        return (f", only {num} people in frame, no other characters, "
                "spread across the room, clear gaps between them")
    # 【2026-12-08】"影子/身影入场"类配角不能和阿主角并列成左右两个主体。
    # 项目 7 s3 的 blocking 写的是 "shadowy figure enters from left"（一个还没看清的
    # 人影），但 layout 输出 "male 30s at left, male 40s at right" 把配角升成并列
    # 主体，Qwen 直接画出三个清晰帅哥并排站。这类镜头改为"前景清晰主体 + 后方虚影"。
    _ghost = re.search(r"\b(shadowy|shadow|silhouette|figure|stranger|unknown|unclear)\b",
                       (blocking or ""), re.I)
    if n == 2 and _ghost:
        return (f", only {num} people in frame, no other characters, "
                f"{_tag(looks[0])} in sharp focus in the foreground, "
                f"{_tag(looks[1])} blurred and shadowed further back in the aisle" + _w)
    groups = [f"{_tag(look)} at {slot}" for look, slot in zip(looks, slots)]
    # 【#391】多人镜的"多出一只巨手"：P30 s1 是"小满一只手提灯、老陈伸手拦"，
    # 画面右下角凭空多出一只比头还大的前景手（三只手）。负向在 Qwen 通道
    # 是 ConditioningZeroOut（cfg 2.5 等于不做负向），写 giant hand 无效，
    # 只能正向把构图与手的位置说死。
    # 【#391 二修】第一版写的是 "the foreground stays clear"，实测直接把两个人
    # 从画面里写没了（s1 出成一张空阁楼全景，QC 判 0 人）。改成"人物填满画面"的正向构图句。
    # 【2026-12-29 站位法】上面那套 `male at left / female at right` 是**同一平面**的左右排布，
    # 正好是站位指南点名的"站成一条线 / 班级合影"。改成按人数+剧情挑一个真站位
    # （双人：并排/面对面/一前一后/前景后景/背靠背/斜侧；三人：三角错落，不许挤成一排；
    # 4 人以上：双层/半圆/中轴对称），带纵深、带朝向、带间距、带视线。
    from .staging import clause as _stg_clause, note_zh as _stg_note
    _stg_text = f"{blocking or ''} {action or ''}"
    _stg = _stg_clause([_tag(l) for l in looks], n, _stg_text,
                       tail="clear gaps between them, no one hiding another", size=size)
    try:
        print(f"[站位] {_stg_note(n, _stg_text)}", flush=True)
    except Exception:
        pass
    # 【#411】"the two figures fill the frame, hands at chest height" 原本无条件加，
    # 落在中景/近景里自相矛盾：两个人 1.2 米分开还要"填满画幅"，模型只能退回全身全景
    # （P45 ep1 s16/s23 两个中景都画成全身对峙，QC 判"景别不符/动作不符"）。
    # 景别是硬约束，必须由景别决定收口词；近景还要顺手把手挡出画外——
    # 手在画面里但没有动作要求，就是 s18 那种"指缝粘连"的来源。
    _sz = (size or "").strip()
    _tight = _sz in ("中近景", "近景", "特写", "大特写")
    _mid = _sz in ("中景", "中全景")
    if _tight:
        _fill = ", framed from the chest up, no feet and no waist in frame"
    elif _mid:
        _fill = ", framed from the waist up, feet stay out of frame"
    else:
        _fill = f", the {num} figures fill the frame"
    _hands = "" if _tight else ", hands at chest height"
    return (f", only {num} people in frame, no other characters"
            + (_stg or ", " + ", ".join(groups) + ", clear gaps between them")
            + _fill + _hands + _w)


async def _chat_json(prompt: str, system: str, *, model: str = "",
                     retries: int = 2, on_stage=None,
                     num_ctx: int = 8192, num_predict: int | None = None,
                     recover_hint: str = "", cache_tag: str = "") -> dict:
    """调 LLM 并解析 JSON。

    返回的 JSON 被截断（本地 4B 写长分镜很容易撞上下文上限）时，
    第一次先靠 `_salvage_json` 抢救已写完的部分；连抢救都失败就带着
    `recover_hint`（"压短字段"）重试，而不是整批任务直接失败。
    """
    ollama = OllamaAdapter()
    model = (model or "").strip() or effective_model()
    # 【#306】拆解断点续跑：相机表/单镜画面这类「同一输入必然同一输出」的结构化调用
    # 落一份磁盘缓存（data/llm_cache）。8G 卡被别的程序占着时 tg 只有 1~4 t/s，
    # 重新点一次拆解 = 白等半小时；有缓存后重跑只补没跑完的那几段。
    cache_fp = None
    if cache_tag:
        import hashlib
        from pathlib import Path
        key = hashlib.sha1(
            f"{cache_tag}|{model}|{num_ctx}|{prompt}|{system}".encode("utf-8")).hexdigest()[:20]
        cdir = Path(__file__).resolve().parent.parent.parent / "data" / "llm_cache"
        try:
            cdir.mkdir(parents=True, exist_ok=True)
            cache_fp = cdir / f"{key}.json"
            if cache_fp.exists():
                hit = json.loads(cache_fp.read_text("utf-8"))
                if isinstance(hit, dict) and hit:
                    if on_stage:
                        on_stage("命中本地缓存，跳过这次 LLM")
                    return hit
        except Exception:
            cache_fp = None
    last_err = None
    for attempt in range(retries + 1):
        p = prompt if not (attempt and recover_hint) else f"{prompt}\n\n{recover_hint}"
        try:
            raw = await ollama.chat(p, system=system, model=model,
                                    json_mode=True, temperature=LLM_TEMP,
                                    num_ctx=num_ctx, num_predict=num_predict)
            data = _extract_json(raw)
            if cache_fp is not None and isinstance(data, dict) and data:
                try:
                    cache_fp.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
                except Exception:
                    pass
            return data
        except Exception as e:
            # 【#193】str(e) 可能是空串（httpx.TimeoutException），必须带类型名，
            # 否则任务错误只剩 "LLM 结构化输出失败:" 一个空尾巴，现场无从定位。
            last_err = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            # 超时不要拿同样的预算再等一轮（12288 token × 3 次 = 半小时纯浪费）：
            # 把输出预算砍半逼模型写短，并强制走压短字段的 recover 提示。
            if "超时" in str(e) and num_predict:
                num_predict = max(2048, int(num_predict) // 2)
            if on_stage:
                on_stage(f"JSON 解析失败（第 {attempt + 1} 次），重试：{str(last_err)[:80]}")
    raise RuntimeError(f"LLM 结构化输出失败: {last_err}")


# ---------- 1. 大纲（第三章：高概念 + 强钩子） ----------

# 【#355】哪些题材不该吃「耳光 + 血人抬头笑」那套钩子规则。
# 判据：1) 命中怀旧/文艺模板；2) 题材键属于年代/悬疑情感向；3) 创意文本明显是散文/歌曲/告别向。
_RESTRAINED_GENRES = ("niandai",)
_RESTRAINED_IDEA_KW = ("歌", "磁带", "卡带", "唱片", "旧物", "告别", "回忆", "怀旧",
                       "老照片", "毕业", "祖父", "母亲", "父亲", "信")


def _restrained_genre(genre, idea: str, tpl: str = "") -> bool:
    """→ True 表示用「克制式钩子」规则，不套爽剧结构。"""
    g = str(genre or "").strip()
    if g in _RESTRAINED_GENRES or "怀旧" in str(tpl or ""):
        return True
    text = str(idea or "")
    # 至少两个怀旧/情感关键词才算（单个「歌」字太容易误判爽剧里的一句台词）
    return sum(1 for k in _RESTRAINED_IDEA_KW if k in text) >= 2


# 【P44】基调锁：喜剧/沙雕类创意，批次续写时最容易丢调性。
# 实测 60 集 3D 国风玄幻喜剧：前 22 集还是「抢灵果 / 御剑科目三」的土味闹剧，
# 第 23 集起被写成「维度坍塌 / 共振频率 / 熵增的终极代价」——因为补齐批次只带
# 「最近 6 集摘要 + genre key」，摘要越抽象越滚越抽象，创意里的喜剧基调整段丢失。
_COMEDY_KW = ("喜剧", "搞笑", "轻喜", "沙雕", "爆笑", "欢乐", "笑点", "闹剧")


def _comedy_tone(idea: str) -> str:
    """创意里带喜剧诉求时返回基调锁文本，否则空串（不干扰正剧/悬疑题材）。"""
    text = str(idea or "")
    if not any(k in text for k in _COMEDY_KW):
        return ""
    return (
        "\n基调锁（最高优先级，与设定守恒同级，违反即废稿）：\n"
        "· 本剧是喜剧。每一集必须落地成一个**具体场景里的具体闹剧**"
        "（谁抢了谁的灵果、膳堂断粮怎么凑、御剑考试挂科、灵兽走丢满山找），"
        "笑点靠人物对话、反应和物理闹剧（摔、滑、砸、认错人）产生；\n"
        "· 严禁用「维度 / 频率 / 共振 / 熵增 / 虚空 / 高维 / 维度坍塌 / 血脉觉醒」"
        "这类抽象科幻词替代剧情，也不许把冲突升级成宇宙级灾难；\n"
        "· 反派可以强、可以狠，但落点仍是宗门日常里的琐事（考核、名额、灵田、门规），"
        "不许中途改写成正剧或末世向；\n"
        "· 每集标题要具体、带物件或动作（「御剑的尴尬」可以，「维度回响」不行）；"
        "标题句式必须变化，禁止连续用「X的『Y』与Z的W」这一种模板。"
    )


# 【P44】创意文本里的英文双引号会把「输出 JSON」带歪：
# 创意写「佩剑名"昭雪"」，模型照抄进 JSON 字符串 → 裸引号把字段切断，
# 解析只能保住前半句（实测人物表停在「佩剑名」）。这里成对替换成中文引号。
_DQ_RE = re.compile(r'"([^"\n]{1,40})"')


def _dequote_dq(s: str) -> str:
    return _DQ_RE.sub(lambda m: f"「{m.group(1)}」", str(s or ""))


def _title_key(s: str) -> str:
    """标题归一化：去引号/标点/空白，用于查重。"""
    t = re.sub(r"[\s“”\"'‘’「」『』：:，,、。.！!？?—\-（）()《》]+", "", str(s or ""))
    return t


# 标题里的「场景词 + 虚词」：剥掉后剩下的才是事件本体（灵果争夺战 / 烟火失控）。
_SCENE_WORDS = ("藏经阁", "试炼场", "御剑场", "膳堂", "灵田", "山门", "宗门大比", "大比",
                "秘境", "祭典", "外门", "内门", "山下", "后山", "禁地")


def _title_core(k: str) -> str:
    t = str(k or "")
    for w in _SCENE_WORDS:
        t = t.replace(w, "")
    for w in ("的", "与", "和", "上", "中", "里", "再", "之", "了", "又", "前", "后"):
        t = t.replace(w, "")
    return t


def _lcs_len(a: str, b: str) -> int:
    """最长公共子串长度（60 集规模下 O(n*m) 足够快）。"""
    if not a or not b:
        return 0
    best = 0
    prev = [0] * (len(b) + 1)
    for ch in a:
        cur = [0] * (len(b) + 1)
        for j, bc in enumerate(b, 1):
            if ch == bc:
                cur[j] = prev[j - 1] + 1
                if cur[j] > best:
                    best = cur[j]
        prev = cur
    return best


def _title_taken(title: str, taken: set[str]) -> bool:
    """标题是否与已有分集撞车（同场景换词也算撞车）。

    判据分两层：① 归一化后完全同名/互相包含；② 先剥掉场景词与虚词
    （「膳堂的灵果争夺战」→「灵果争夺战」），再比公共子串。
    只比原名会漏掉「山门祭典上的烟火失控」vs「山门祭典的烟火失控与青砖的最终归宿」这类。
    """
    k = _title_key(title)
    if not k:
        return True
    if k in taken:
        return True
    core = _title_core(k)
    for t in taken:
        if k in t or t in k:
            return True
        if _lcs_len(k, t) >= 7:
            return True
        tc = _title_core(t)
        if core and tc and (core in tc or tc in core or _lcs_len(core, tc) >= 6):
            return True
    return False


async def generate_outline(db, task, params: dict) -> dict:
    """一句话/大纲 → 高概念 + 人物小传 + 分集大纲。params: {project_id, idea, num_episodes, genre?}

    数量硬保证（实测：qwen 4B 对"共 N 集"只给一半，60 集更不可能单次生成）：
    按 6 集/批循环生成，每批带已有分集摘要做上下文防重复，直到凑满 N 或连续补不齐。
    """
    from ..scheduler.queue import update_progress
    from ..db import Episode

    n = max(1, min(int(params.get("num_episodes") or 3), 60))
    update_progress(db, task, 0.05, "调用本地 LLM 生成高概念与分集大纲")
    # idea 空时回落到项目一句话描述（前端已自动带入，这里兜底防其他入口漏传）
    idea = (params.get("idea") or "").strip()
    if not idea:
        from ..db import Project
        p = db.get(Project, params.get("project_id"))
        idea = (getattr(p, "description", "") or "").strip()
    if not idea:
        raise RuntimeError("缺少创意输入：请在大纲输入框填写一句话描述或大纲")
    idea = _dequote_dq(idea)
    _tpl = golden.match_template(str(params.get("genre") or ""), idea)
    _label = ""
    try:
        from ..style_vocab import GENRE_LABELS
        _label = GENRE_LABELS.get(str(params.get("genre") or ""), "")
    except Exception:
        _label = ""
    _genre_txt = (f"{_label}（{params.get('genre')}）" if _label
                  else (params.get("genre") or "不限"))
    _tone = _comedy_tone(idea)
    system = (
        "你是资深短剧策划。第一步用高概念公式提炼卖点：熟悉设定 + 颠覆性反差 = 高概念。"
        "第二步按三幕剧逻辑拆分集：每集解决一个具体矛盾（小反转），结尾设强钩子。\n"
        + golden.outline_rules(restrained=_restrained_genre(params.get("genre"), idea, _tpl)) + "\n"
        + _tone + "\n"
        '输出 JSON：{"high_concept":"一句话卖点","characters":[{"name":"","brief":"性别+年龄，身份+性格反差+欲望"}],'
        '"episodes":[{"idx":1,"title":"","summary":"150-300字梗概","hook":"本集结尾钩子一句话"}]}'
        "episodes 数组必须恰好包含要求的集数，一集都不能少。\n"
        # 【P44】人物表 brief 必须以「男/女 + 年龄」开头：下游拆解按这段文字判性别，
        # 创意里没明写性别时（如「陆小满十九岁」）模型会默认写成女性，角色板与首帧全错。
        "人物表硬指标：每个 characters[].brief 必须以「男，XX岁，」或「女，XX岁，」开头"
        "（如「男，十九岁，碎霞宗外门杂役弟子，…」），创意没写性别就按人物设定合理定一个并全剧一致。\n"
        # 【P44】summary 长度是硬指标：不给这条，模型 60 集会写成 80 字一句话，
        # 下游剧本只能照着一句话编，整集没有事件密度。
        "硬指标：每集 summary 必须 150-300 字，写清「谁要什么 · 谁挡 · 怎么闹 · 结果」四拍；"
        "少于 150 字算不合格稿。\n"
        # 【#355】设定守恒：P22 冒烟时用户给的 1997 唱片行 / 阿珊 / 阿俊 / 一盘磁带，
        # 大纲直接换成了「林晚 + 阿哲 + 旧木箱日记本」的悬疑怪谈——模型把 idea 当灵感而不是设定。
        # 这类改写下游全链都会跟着错（角色资产、场景、道具、提示词都要按人名检索）。
        "设定守恒（最高优先级，违反即废稿）：\n"
        "· 创意里出现的**每一个人名、年龄、物件名、年代、地点**都必须逐字沿用，不得改名、不得换成同类物件"
        "（写成「磁带」就不能改成「木箱/日记本」，写成「唱片行」就不能改成「旧货铺」）；\n"
        "· 创意里已经指定的人物就是全剧全部主要人物，不得新增未提及的男主/反派/亲属；\n"
        "· 创意里已经写好的结局方向与情绪基调（如克制、告别、不煽情）不得篡改；\n"
        "· 你只负责补足「怎么分集、每集推进什么」，不负责重新设计人物与道具。"
    )
    _tpl = golden.match_template(str(params.get("genre") or ""), idea)
    _label = ""
    try:
        from ..style_vocab import GENRE_LABELS
        _label = GENRE_LABELS.get(str(params.get("genre") or ""), "")
    except Exception:
        _label = ""
    _genre_txt = (f"{_label}（{params.get('genre')}）" if _label
                  else (params.get("genre") or "不限"))
    prompt = (
        f"创意/大纲（设定基线，逐字遵守，不得改写人名与道具）：\n{idea}\n\n"
        f"题材/风格：{_genre_txt}\n"
        f"全剧共 {n} 集，每集 1-3 分钟竖屏短剧。\n"
        f"{golden.template_block(_tpl)}\n"
        "请按上面的创意拆集，输出 JSON。"
    )

    # 首批：高概念 + 人物小传 + 第一批分集
    # num_predict 必须给：不给时模型一直写到 8192 上下文塞满为止，
    # 首批的【人物表】会被切在半句（P44 实测 ep1 结尾停在「佩剑名）」）。
    first = await _chat_json(prompt, system, num_predict=4096,
                             on_stage=lambda m: update_progress(db, task, 0.1, m))
    high_concept = str(first.get("high_concept", ""))
    chars_brief = first.get("characters", [])
    batch_eps = first.get("episodes", [])
    all_eps: list[dict] = []
    seen_titles: set[str] = set()
    for e in batch_eps:
        t = str(e.get("title", "")).strip()
        # 【P44】查重从「完全同名」升级成「归一化 + 公共子串」：
        # 60 集实测模型会交「山门祭典上的烟火失控」和「山门祭典的烟火失控与青砖的最终归宿」，
        # 精确比较放过去，用户在分集列表里看到的就是两条几乎一样的集名。
        if e.get("summary") and t and not _title_taken(t, seen_titles):
            seen_titles.add(_title_key(t))
            all_eps.append({"title": t, "summary": str(e.get("summary", "")),
                            "hook": str(e.get("hook", ""))})

    # 补齐循环：每批 6 集，带最近分集摘要做上下文，LLM 偷懒就继续催
    # 轮次上限按集数放宽：60 集 + 撞名被退回的批次，12 轮跑不满（P44 实测 7 轮才 29 集）。
    BATCH = 6
    rounds = 0
    while len(all_eps) < n and rounds < max(12, (n // BATCH) * 3):
        rounds += 1
        start = len(all_eps) + 1
        want = min(n - len(all_eps), BATCH)
        update_progress(db, task, 0.1 + 0.8 * (len(all_eps) / max(n, 1)),
                        f"分集 {len(all_eps) + 1}-{len(all_eps) + want}/{n}（第 {rounds} 轮补齐）")
        ctx = "已有分集（严禁重复，剧情线顺延）:\n" + "\n".join(
            f"- 第{i + 1}集《{e['title']}》: {e['summary'][:70]}"
            for i, e in enumerate(all_eps[-6:]))
        p2 = (
            f"创意/大纲（设定基线，逐字遵守，不得改写人名与道具）：\n{idea[:900]}\n\n"
            f"题材/风格：{_genre_txt}\n"
            f"全剧共 {n} 集；高概念：{high_concept}\n{ctx}\n\n"
            f"请继续创作第 {start} 集到第 {start + want - 1} 集，"
            f"共 {want} 集（episodes 数组必须恰好 {want} 个元素，idx 从 {start} 开始连续编号）。"
            "每集推进一个新矛盾，钩子强度递进；每集 summary 必须 150-300 字，"
            "写清「谁要什么 · 谁挡 · 怎么闹 · 结果」四拍，少于此长度算不合格稿。"
            # 【P44】场景/句式复用是 60 集最显眼的崩坏：第 31-60 集全变成
            # 「膳堂的X与灵田的Y」同模板换词，用户一眼就是"复制粘贴"。
            "同一地点（膳堂/灵田/藏经阁/试炼场/山门）全剧不要超过 8 集出现；"
            "标题句式每 6 集必须换一种写法，禁止「X的『Y』与Z的W」这种模板连用。"
            + ("每集都必须仍是一个具体的仙门日常闹剧，标题与梗概里要看得见具体物件和具体动作。"
               if _tone else "")
            + "只输出 JSON。"
        )
        data = await _chat_json(p2, system, num_predict=4096)
        got = 0
        for e in data.get("episodes", []):
            t = str(e.get("title", "")).strip()
            if e.get("summary") and t and not _title_taken(t, seen_titles):
                seen_titles.add(_title_key(t))
                all_eps.append({"title": t, "summary": str(e.get("summary", "")),
                                "hook": str(e.get("hook", ""))})
                got += 1
        if got == 0:   # 一轮颗粒无收：LLM 卡死，放弃避免死循环
            break

    # 落库（idx 统一重排 1..k，防止 LLM 乱编 idx）
    # 重生成 = 整体覆盖：先清本项目旧分集与镜头（大纲重走即流程重走，与重拆覆盖镜头同一闭环哲学）
    from ..db import Shot
    pid = params["project_id"]
    for s in db.scalars(select(Shot).join(
            Episode, Shot.episode_id == Episode.id).where(Episode.project_id == pid)).all():
        db.delete(s)
    for e in db.scalars(select(Episode).where(Episode.project_id == pid)).all():
        db.delete(e)
    db.commit()
    created = []
    # 【#355】人物表必须跟着大纲一起落库。
    # 以前 characters_brief 只回给前端、不落库，写剧本时模型看不到年龄与外貌，
    # P22 实测把「38 岁老板娘」写成「50 岁佝偻老妇」，角色资产与年龄 QC 全部跟着漂。
    cast_txt = ""
    try:
        rows = [c for c in (chars_brief or []) if isinstance(c, dict) and c.get("name")]
        if rows:
            cast_txt = "\n【人物表】" + " / ".join(
                f"{c['name']}（{str(c.get('brief') or '').strip()}）" for c in rows)
    except Exception:
        cast_txt = ""
    for i, e in enumerate(all_eps[:n]):
        summary, hook = e["summary"], e["hook"]
        ep = Episode(project_id=params["project_id"], idx=i + 1,
                     title=e["title"][:300],
                     outline=(summary + (f"\n【钩子】{hook}" if hook else "") + cast_txt),
                     status="outline")
        db.add(ep)
        db.commit()
        db.refresh(ep)
        created.append({"id": ep.id, "idx": ep.idx, "title": ep.title,
                        "summary": summary, "hook": hook})
    if len(created) < n:
        note = f"（要求 {n} 集，模型 {rounds} 轮后产出 {len(created)} 集——可在分集列表查看，重新生成会覆盖）"
        update_progress(db, task, 1.0, f"大纲完成 {len(created)} 集{note}")
    else:
        update_progress(db, task, 1.0, f"大纲完成 {len(created)}/{n} 集")
    # 【#369】大纲重出后集数变了：片尾卡的「未完待续/全剧终」要跟着重判。
    try:
        from . import episode_cards as _cards
        _cards.ensure_project(db, params["project_id"], force=False)
    except Exception as e:
        print(f"[#369] 大纲后刷新集数卡失败（不影响大纲）：{type(e).__name__} {e}", flush=True)
    return {"high_concept": high_concept,
            "characters_brief": chars_brief,
            "episodes": created}


async def continue_outline(db, task, params: dict) -> dict:
    """续写分集：保留已有分集，从第 N+1 集继续生成 add 集，并逐集 AI 写剧本。
    params: {project_id, add_episodes?=10, genre?, model?}
    与 generate_outline（重建式）不同：只追加不清理，idx 接续已有分集。
    """
    from ..scheduler.queue import update_progress
    from ..db import Episode, Project

    pid = params["project_id"]
    add = max(1, min(int(params.get("add_episodes") or 10), 60))
    existing = db.scalars(select(Episode).where(Episode.project_id == pid)
                          .order_by(Episode.idx)).all()
    if not existing:
        raise RuntimeError("暂无分集，请先用「生成分集大纲」创建，再续写")
    if len(existing) + add > 60:
        add = 60 - len(existing)
        if add <= 0:
            raise RuntimeError("已达 60 集上限，无法续写")
    start_idx = existing[-1].idx + 1

    idea = (params.get("idea") or "").strip()
    if not idea:
        p = db.get(Project, pid)
        idea = (getattr(p, "description", "") or "").strip()
    if not idea:
        raise RuntimeError("缺少创意输入：项目一句话描述为空，请在续写时传入 idea")

    system = (
        "你是资深短剧策划。按三幕剧逻辑拆分集：每集解决一个具体矛盾（小反转），结尾设强钩子。"
        '输出 JSON：{"episodes":[{"idx":1,"title":"","summary":"150-300字梗概","hook":"本集结尾钩子一句话"}]}'
        "episodes 数组必须恰好包含要求的集数，一集都不能少，严禁与已有分集重复。\n"
        + _comedy_tone(idea) + "\n"
    )
    all_new: list[dict] = []
    seen_titles = {e.title.strip() for e in existing if e.title}
    recent = [f"- 第{e.idx}集《{e.title}》: {(e.outline or '')[:70]}" for e in existing]
    BATCH = 6
    rounds = 0
    while len(all_new) < add and rounds < 12:
        rounds += 1
        want = min(add - len(all_new), BATCH)
        idx_from = start_idx + len(all_new)
        update_progress(db, task, 0.05 + 0.6 * (len(all_new) / add),
                        f"续写分集 {idx_from}-{idx_from + want - 1}（第 {rounds} 轮）")
        ctx = "已有分集（剧情线顺延）:\n" + "\n".join(recent[-6:])
        p2 = (
            f"题材/风格：{params.get('genre') or '不限'}\n"
            f"全剧创意：{idea[:900]}\n{ctx}\n\n"
            f"请继续创作第 {idx_from} 集到第 {idx_from + want - 1} 集，"
            f"共 {want} 集（episodes 数组必须恰好 {want} 个元素，idx 从 {idx_from} 开始连续编号）。"
            "每集推进一个新矛盾，钩子强度递进。只输出 JSON。"
        )
        data = await _chat_json(p2, system, num_predict=4096)
        got = 0
        for e in data.get("episodes", []):
            t = str(e.get("title", "")).strip()
            if e.get("summary") and t and t not in seen_titles:
                seen_titles.add(t)
                cur_idx = start_idx + len(all_new)
                all_new.append({"title": t, "summary": str(e.get("summary", "")),
                                "hook": str(e.get("hook", ""))})
                recent.append(f"- 第{cur_idx}集《{t}》: {str(e.get('summary', ''))[:70]}")
                got += 1
        if got == 0:   # 一轮颗粒无收：LLM 卡死，放弃避免死循环
            break
        # 每批立即落库：中断不丢已完成批次
        base = start_idx + len(all_new) - got
        for j, e in enumerate(all_new[-got:]):
            db.add(Episode(project_id=pid, idx=base + j,
                           title=e["title"][:300],
                           outline=(e["summary"] + (f"\n【钩子】{e['hook']}" if e["hook"] else "")),
                           status="outline"))
        db.commit()

    new_eps = db.scalars(select(Episode).where(Episode.project_id == pid)
                         .order_by(Episode.idx)).all()[-len(all_new):]
    # 逐集 AI 写剧本（单集失败不炸任务，保留 status=outline 可单独重写）
    created, failed = [], []
    for i, ep in enumerate(new_eps):
        update_progress(db, task, 0.7 + 0.28 * i / max(len(new_eps), 1),
                        f"写第 {ep.idx} 集剧本（{i + 1}/{len(new_eps)}）")
        try:
            prompt = f"本集标题：{ep.title}\n本集大纲：\n{ep.outline}\n\n请写本集完整剧本。"
            text = await OllamaAdapter().chat(prompt, system=SCRIPT_FORMAT_SYSTEM,
                                              model=params.get("model") or effective_model(),
                                              temperature=LLM_TEMP)
            ep.script_text, _ = _trim_degenerate_tail(text)
            ep.status = "script"
            db.commit()
            created.append({"id": ep.id, "idx": ep.idx, "title": ep.title})
        except Exception as exc:
            db.rollback()
            failed.append({"idx": ep.idx, "error": str(exc)[:200]})
    update_progress(db, task, 1.0,
                    f"续写完成：新增 {len(new_eps)} 集（第 {start_idx}-{start_idx + len(new_eps) - 1} 集），"
                    f"剧本 {len(created)}/{len(new_eps)} 集" + ("，失败集可单独点「AI 写本集剧本」重试" if failed else ""))
    # 【#369】续写之后"上一集"不再是最后一集：把原「全剧终」卡改回「未完待续」。
    try:
        from . import episode_cards as _cards
        _cards.ensure_project(db, pid, force=False)
    except Exception as e:
        print(f"[#369] 续写后刷新片尾卡失败（不影响续写）：{type(e).__name__} {e}", flush=True)
    return {"added_episodes": len(new_eps), "start_idx": start_idx,
            "scripts_done": len(created), "scripts_failed": failed,
            "episodes": created}


# ---------- 2. 剧本（第一章：影视标准格式） ----------

_SCRIPT_RULES = (
    "你是拥有20年经验的短剧编剧。根据分集大纲写完整剧本，严格遵循以下影视标准格式，"
    "不要输出任何解释或 JSON：\n"
    "1. 场景题头行：场号-场景名[内/外][日/夜]，如：1-1 废弃仓库[内][夜]（不要写「场号」「场景」这些字，"
    "题头行里只有编号和场景名）；"
    "场号 = 本集第几场戏，同一地点同一时间段的连续内容只写一个题头，"
    "仅在场景切换（地点变化或时间跳跃）时新增题头，一集 2-4 个场景，严禁每个节拍都开新场。\n"
    "2. 动作行以△开头：只写可视化动作/表情/环境，严禁心理描写（如“他心里想”），"
    "必须转换为动作或表情。\n"
    "3. 对白紧凑格式：角色名:(情绪/动作)台词内容。\n"
    "4. 重要音效用【音效】标注，屏幕文字用【字幕】标注。\n"
    "5. 画外音标(O.S.)，内心独白标(V.O.)。\n"
)

SCRIPT_FORMAT_SYSTEM = (
    _SCRIPT_RULES
    +
    "6. 单集结构必须按秒卡点排布（爆款短剧反向解析的留存波形），"
    "开场 3 秒即冲突、结尾停在未解释的一帧，禁止用背景铺垫或人物独白开场：\n"
    + golden.episode_beat_plan(90) + "\n"
    "（若本集按 60s 剪，把 pressure/turn 各压一镜、cliff 提前到 50s 即可，"
    "但 0-3s 钩子与集尾卡点都不可省。）\n"
    # 【P45·2026-12-29】时长口径从"只认 2 分钟"放宽到 1-3 分钟：
    # 旧文案写死「2分钟约 800-1200 字」，用户在项目里要 1-3 分钟时模型只会写 2 分钟的量，
    # 三分钟集只能靠拆解硬拉镜头，节奏就塌了。90 秒仍是卡点基线（beat_plan(90)），
    # 长集按下面第二句各加一拍。
    "1-3 分钟竖屏短剧：2 分钟量约 800-1200 字，1-3 分钟档按 800-1800 字写，"
    "2-4 个场景，结尾必须留强钩子。直接输出剧本文本。\n"
    "（要做 2-3 分钟的长集，就把 pressure/turn 各加一拍、cliff 后移到 150s 附近，"
    "0-3s 钩子与集尾卡点都不可省。）\n"
    # 【#359】字数硬下限：P23 玄幻仙侠只写了 529 字（8 个动作行、一条对白都没有），
    # 拆解出 8 镜、成片 29 秒 —— S 级精品短剧要求 60~180 秒，一集戏根本立不起来。
    # 光写"约 800-1200 字"小模型会当成建议，所以要写成不许破的底线，并给出"怎么补"。
    "**字数硬下限：正文不少于 650 字（≈90 秒成片），场景不少于 5 场，必须有对白**；"
    "不足就补冲突的中间段（加人、加阻挠、加一次失败），禁止用形容词灌水、禁止复读同一动作。\n"
    # 【#332】导演思维：先定意图（核心信息/观众情绪/立场），再写可拍的动作与空间关系
    + director_thinking.SCRIPT_BLOCK
)

# 【#355】年代怀旧/文艺/歌曲向的剧本约束。
# 实测（P22）：套用爽剧那套「开场 3 秒即冲突 + 爆款留存波形」，模型会把
# 「38 岁老板娘 + 17 岁少年 + 一盘磁带」写成「50 岁佝偻老妇、呼吸急促、眼神死死盯着」的
# 剧场腔悬疑——年龄被改、表演过载，下游角色资产与 QC 年龄判据全部跟着错。
SCRIPT_FORMAT_RESTRAINED = (
    _SCRIPT_RULES
    +
    "6. 结构按情绪累积排布，不套爽剧卡点：开场就是日常（环境音 + 一个重复的动作），"
    "本集只让这段关系往前走一小步；结尾停在一个没做完的动作上（手悬在播放键上方 / "
    "门口风铃响了人没进来 / 歌到一半断了），不要耳光、不要吼、不要追车。\n"
    "7. 表演一律克制：禁止嚎哭、甩头、仰天大喊、跪地、呼吸急促、眼神死死盯着；"
    "情绪只能通过「停顿、放下手、把东西放回去、看向别处」这类小动作表达。\n"
    "8. 台词总量每集 2–6 句：不得为 0（一句台词都没有的集，成片没有音轨、情绪也落不下来），"
    "也不超过 6 句，其余交给画面、环境音与那首歌；同一空间里反复出现的"
    "物件（磁带/唱片/收音机/风扇）每场都要露一次。\n"
    "9. 2 分钟短剧约 600-900 字，2-3 个场景；**正文字数硬下限 600 字**（≈90 秒成片），"
    "不足就多给一个日常场景的细节，不许靠形容词灌水。直接输出剧本文本，不要解释。\n"
    + director_thinking.SCRIPT_BLOCK
)


def _cast_ages(cast_line: str) -> dict[str, int]:
    """从【人物表】行里抽 {名字: 年龄}。格式：阿珊（38 岁，短发…） / 阿俊（17 岁，…）"""
    out: dict[str, int] = {}
    for m in re.finditer(r"([\u4e00-\u9fa5A-Za-z]{1,6})\s*[（(]\s*(\d{1,3})\s*岁", cast_line or ""):
        name, age = m.group(1), int(m.group(2))
        if 1 <= age <= 120:
            out[name] = age
    return out


def _age_repair(text: str, cast_line: str) -> tuple[str, int]:
    """【#355】剧本里的「名字（N 岁）」与人物表对不上就改回人物表的年龄。

    实测（P22）：人物表写 38 岁，模型在剧本里写成「阿珊（50 岁）佝偻着背」——
    这一处会被下游角色资产（年龄→皮肤/皱纹）、frame_qc 的 cast_age 判据一路继承，
    一个数字错，整条链的图和质检都跟着错。年龄是硬设定，不允许模型自由发挥。
    """
    ages = _cast_ages(cast_line)
    if not ages or not text:
        return text, 0
    fixed = 0
    for name, age in ages.items():
        pat = re.compile(rf"({re.escape(name)}\s*[（(]\s*)(\d{{1,3}})(\s*岁)")

        def _rep(m):
            nonlocal fixed
            if int(m.group(2)) != age:
                fixed += 1
                return f"{m.group(1)}{age}{m.group(3)}"
            return m.group(0)
        text = pat.sub(_rep, text)
    return text, fixed


def _trim_degenerate_tail(text: str) -> tuple[str, int]:
    """【#339】砍掉小模型写剧本时的"尾部整块复读"退化。

    P20 首跑实测：qwen3.5:4b 写到第 3 场后开始整块复读
    （△镜头急速拉远…/韩铎的身影…/【音效】…/沈砚台词/【字幕】 连重复 7 遍），
    2347 字里 1100 字是同一块的复读——拆解会把它当 7 个独立镜头，
    直接烧掉 7 次 GPU。

    两级检测：
    ① 场次块级：用题头行（`3-7 剑冢禁地·内·夜`）切场，从尾部往前，
       若某场正文前 3 行与上一场完全相同，就判定为复读删掉（题头不同也算同一块，
       模型复读时会顺手续场号，这是首跑的真实形态）。
    ② 行块级兜底：某场内部整块复读（长度 4-20 行、含 △ 动作行、前面已出现过）。
    返回 (新文本, 砍掉的行数)。
    """
    lines = (text or "").splitlines()
    n = len(lines)
    if n < 12:
        return text, 0
    hdr = [i for i, l in enumerate(lines) if _SCENE_HDR_RE.match(l)]
    if len(hdr) >= 3:
        ends = hdr[1:] + [n]

        def _sig(k: int) -> str:
            """场次正文指纹：去 △/标点后取前 40 字。
            复读时模型会丢掉 △、改几个标点（P20 实测 3-3 有 △、3-4 没有），
            逐行严格相等会漏判，所以归一化后再比。"""
            a, b = hdr[k], ends[k]
            body = "".join(l.strip().lstrip("△").strip() for l in lines[a + 1:b] if l.strip())
            return re.sub(r"[\s，。、,；;：:！!？?“”\"'…—·]", "", body)[:24]

        drop_from = len(hdr)
        for k in range(len(hdr) - 1, 0, -1):
            cur = _sig(k)
            if len(cur) < 20:
                break
            if _sig(k - 1) == cur:
                drop_from = k
            else:
                break
        if drop_from < len(hdr):
            cut = hdr[drop_from]
            return "\n".join(lines[:cut]).rstrip(), n - cut
    for p in range(20, 3, -1):
        if n < p * 2:
            continue
        tail = lines[n - p:]
        if sum(1 for t in tail if t.strip()) < 3:
            continue
        if not any(t.lstrip().startswith("△") for t in tail):
            continue
        for i in range(0, n - 2 * p + 1):
            if lines[i:i + p] == tail:
                cut = i + p
                if cut < n:
                    return "\n".join(lines[:cut]).rstrip(), n - cut
                break
    return text, 0


# 【P47·2026-12-31】空台词行：形如「林霄:(虚弱地喘息)」——只有表演提示、没有说话正文。
# 本地 4B 写 60 秒短集时高频出现（P47 ep1 第 1 场、ep2 第 2 场各一处）。
# 落进拆解后变成一镜 `dialogue="林霄:(虚弱地喘息)"`：TTS 没有可念的正文，
# 分镜台词表多出一条"只有括号"的假台词，正反打也少一个说话人。
# 判据只认"整行 = 角色名 + 冒号 + 一个括号块"，且括号后没有正文；
# 有正文的（「林霄:(低声)我不会就这样结束！」）一律不动。
_EMPTY_DLG_RE = re.compile(
    r"^(?P<role>[^\s:：()（）△【】]{1,12})\s*[:：]\s*[（(](?P<hint>[^（()）]{1,40})[)）]\s*$")


def fix_empty_dialogue_lines(text: str) -> tuple[str, int]:
    """把"只有表演提示、没有台词"的角色行改成 △ 动作行。返回 (新文本, 改写行数)。

    改成动作行而不是删掉：括号里的提示（虚弱地喘息 / 呼吸一滞）本身就是可拍的动作，
    交给拆解当动作镜处理；直接删会丢掉这拍表演，剧本节奏会断。

    两行式台词（角色行 + 下一行台词正文）**不能动**：
    「林霄:(低沉地嘶吼)\\n我不会就这样结束！」是标准写法，
    判据必须看下一非空行——只有下一行是空行/△/【/题头/另一个角色行时才算空台词。
    """
    lines = (text or "").splitlines()

    def _next_meaningful(i: int) -> str:
        for j in range(i + 1, len(lines)):
            s = lines[j].strip()
            if s:
                return s
        return ""

    def _is_empty_dlg_follower(s: str) -> bool:
        if not s:
            return True
        if s.startswith("△") or s.startswith("【"):
            return True
        if _SCENE_HDR_RE.match(s):
            return True
        # 紧跟另一个"角色:台词"行，说明本条没有正文
        return bool(re.match(r"^[^\s:：()（）△【】]{1,12}\s*[:：]", s))

    n = 0
    for i, l in enumerate(lines):
        m = _EMPTY_DLG_RE.match(l.strip())
        if not m:
            continue
        if not _is_empty_dlg_follower(_next_meaningful(i)):
            continue          # 下一行就是台词正文，属于合法两行式，跳过
        hint = m.group("hint").strip()
        role = m.group("role").strip()
        lines[i] = f"△{role}（{hint}）"
        n += 1
    return ("\n".join(lines), n) if n else (text or "", 0)


async def write_episode_script(db, task, params: dict) -> dict:
    """分集大纲 → 本集剧本正文（标准格式）。params: {episode_id, model?}"""
    from ..scheduler.queue import update_progress
    from ..db import Episode

    ep = db.get(Episode, params["episode_id"])
    update_progress(db, task, 0.2, "按影视标准格式写剧本")
    # 【#355】人物表从大纲里捞出来前置，年龄/身份/服装以它为准（不再让模型自己编岁数）
    from ..db import Project
    proj = db.get(Project, ep.project_id) if ep else None
    _cast = ""
    _m = re.search(r"【人物表】(.+)", ep.outline or "") if ep else None
    if _m:
        _cast = f"人物表（年龄/身份/服装以这里为准，严禁改岁数、严禁改称谓）：\n{_m.group(1).strip()}\n\n"
    prompt = (f"{_cast}本集标题：{ep.title}\n本集大纲：\n{ep.outline}\n\n请写本集完整剧本。")
    # 【#416】目标时长配额：`target_seconds` 有值时把"3 分钟"翻译成模型能执行的量化指标
    # （场数 / 可拆镜节拍数 / 正文字数 / num_predict）。
    # 为什么必须给配额：P45 ep1 实测 1244 字 → 拆解 26 镜 86.0s，均镜长 3.3s；三分钟集要
    # 约 55 镜、2500 字。system 里那句"2-4 个场景"是按 90 秒集写的，模型会照它写，
    # 于是时长永远只有目标的一半——所以配额必须显式给，并在 system 末尾声明优先级。
    _tgt = 0.0
    try:
        _tgt = float(params.get("target_seconds") or 0)
    except Exception:
        _tgt = 0.0
    _quota, _np = "", 1800
    if _tgt >= 60:
        # 系数来自 P46 ep1 三次实测（game_cg / 玄幻仙侠，2026-12-30）：
        #   A 第 1 版 1244 字 5 场 43 行 → 26 镜 86.0s（0.60 镜/行）
        #   B 第 2 版 2893 字 9 场 86 行 → 38 镜 125.0s（0.44 镜/行）
        #   C 第 3 版 4119 字 13 场 117 行 → 220 镜（1.9 镜/行，超账三倍）
        # A/B 与 C 的差别不在字数，而在 **每行写了几个动作**：C 版每行是
        # "握紧残柄，指关节泛白"这种双动作句，拆解会一行出两镜。
        # 所以配额必须同时卡"行数 ≈ 镜数"和"一行一个动作"，否则时长翻倍。
        _sph = 3.3
        _nshot = int(round(_tgt / _sph))
        _nscene = max(3, int(round(_nshot / 4.2)))
        _lines = _nshot
        _words = int(_lines * 33)
        _quota = (
            f"\n\n【本集时长配额（硬指标，优先于 system 里任何场景数建议）】"
            f"目标成片 {int(_tgt)} 秒：\n"
            f"- 必须分 {_nscene} 场，每场场景题头独立编号（1-1、1-2…）；\n"
            f"- 全集合计 {_lines} 个 `△` 动作行（每场 {max(3, _lines // _nscene)} 行）；\n"
            f"- **每个 △ 行只写一个可拍动作**：禁止用逗号/顿号并列两个动作"
            f"（不写「握紧残柄，指关节泛白」，只写「握紧残柄」；第二个动作另起一行）。"
            f"一行两动作会拆成两镜，时长直接翻倍；\n"
            f"- 正文 {int(_words * 0.9)}~{_words} 字，对白不少于 {max(5, _nshot // 8)} 句；\n"
            f"- 每场都要有空间变化或动作推进（走进来/转身/抬手/东西掉地/浪打过来）。")
        _np = max(1800, min(6000, int(_words * 1.6)))
    _restrained = _restrained_genre(getattr(proj, "genre", ""), ep.outline or "")
    # 【#358】合规底线随 system 走：16 号令第 25/26 条 + 台词句长的最小可执行集。
    # 只加「不许写什么」，不加题材偏好，避免把创作风格带偏。
    from . import manhua_team as _mt
    _sys = (SCRIPT_FORMAT_RESTRAINED if _restrained else SCRIPT_FORMAT_SYSTEM) + \
        "\n\n" + _mt.compliance_block() + " /no_think"
    # 【#306】两条硬约束（实测得来）：
    # 1) 必须给 num_predict。不给时 Ollama 一直写到上下文塞满，800-1200 字的剧本
    #    会在中途被切断或整段卡在思考通道里（实测 600s 零 token，任务只报"超时"）。
    # 2) system 末尾挂 /no_think：qwen3.5 的 think:false 只改输出字段，
    #    思考照样吃预算；/no_think 才是真正让首 token 立刻出来的软开关。
    prompt += _quota
    text = await OllamaAdapter().chat(prompt, system=_sys,
                                      model=params.get("model") or effective_model(),
                                      temperature=LLM_TEMP, num_predict=_np)
    if len((text or "").strip()) < 200:
        # 空/半截剧本以前会被当成功写进库，后面拆解拿到空剧本直接 0 镜。
        update_progress(db, task, 0.5, "剧本过短，换档重试")
        text = await OllamaAdapter().chat(
            prompt, system=_sys,
            model=params.get("model") or effective_model(),
            temperature=min(0.9, LLM_TEMP + 0.15), num_predict=2200)
    if len((text or "").strip()) < 200:
        raise RuntimeError(
            f"剧本生成失败：模型两次返回都短于 200 字（本次 {len((text or '').strip())} 字），"
            "多半是思考通道把输出预算吃光了，可重试或换 LLM 档")
    # 【#359】字数地板：低于 560 字（≈80 秒）的剧本会被拆成 6~8 镜、成片不到 40 秒，
    # 是"跑通了但没法看"的典型。这里再要一版更长的，谁长用谁——不覆盖已有结果，
    # 所以最坏情况也只是白跑一次调用，不会把能用的剧本弄坏。
    _short = len((text or "").strip())
    # 【#416】地板随目标时长走：不传 target_seconds 仍是 560 字（≈80 秒），
    # 传了 180 秒就该按 180 秒的地板判——否则 1200 字的"三分钟集"会被当合格直接落库，
    # 拆解出来只有 26 镜 86 秒（P45 ep1 实测）。
    _floor = max(560, int(_tgt * 9)) if _tgt >= 60 else 560
    _need = max(700, int(_tgt * 11)) if _tgt >= 60 else 700
    if _short < _floor:
        update_progress(db, task, 0.4, f"剧本只有 {_short} 字，补写一版更完整的")
        try:
            longer = await OllamaAdapter().chat(
                prompt + (f"\n\n【补写要求】上一版只有 {_short} 字，太少：本集必须写到 "
                          f"{_need} 字以上，场景至少 {_nscene if _quota else 5} 场，必须有对白；"
                          "补齐冲突的中间段（加阻挠、加一次失败、加一次反转），"
                          "禁止复读上一版已有的动作与台词。"),
                system=_sys, model=params.get("model") or effective_model(),
                temperature=min(0.95, LLM_TEMP + 0.1), num_predict=max(2600, _np))
            if len((longer or "").strip()) > _short:
                text = longer
        except Exception as e:
            print(f"[#359] 剧本补写失败，沿用短版：{type(e).__name__}: {e}", flush=True)
    text, degenerate_cut = _trim_degenerate_tail(text)
    text, age_fixed = _age_repair(text, _m.group(1) if _m else "")
    # 【P47】空台词行（只有括号提示没有说话正文）落库前转成动作行，
    # 否则 TTS 与台词表都会多出一条念不出来的假台词。
    text, empty_dlg_fixed = fix_empty_dialogue_lines(text)
    # 【#388-J】落库前就把题头规范化：前端显示干净，拆解不再因畸形题头 0 场
    _ep_idx = 0
    try:
        _ep_idx = int(ep.idx or 0)
    except Exception:
        _ep_idx = 0
    text, hdr_fixed = normalize_scene_headings(text, _ep_idx)
    ep.script_text = text
    ep.status = "script"
    db.commit()
    return {"episode_id": ep.id, "script_length": len(text),
            "degenerate_cut_lines": degenerate_cut,
            "age_fixed": age_fixed,
            "empty_dialogue_fixed": empty_dlg_fixed,
            "headings_normalized": hdr_fixed,
            "scenes_found": len(parse_script(text))}



class _SceneStub:
    """新拆出的场景（尚未入库）的最小占位对象。"""

    def __init__(self, d: dict):
        self.prompt_json = json.dumps(d, ensure_ascii=False)
        self.base_prompt = ""


def _scene_concept_cjk_fallback(scene_name: str, scenes_rows: dict) -> str:
    """本场景槽位是中文时，借同母场景的英文概念（#323）。

    「青铜灯·灯芯特写」是「灯架下·青铜灯旁」的细节变体，母场景的英文概念
    比"特写镜头/青铜灯本体与灯芯"这种中文拆镜术语有用得多。
    """
    name = re.sub(r"[·・\-\s]", "", scene_name or "")
    best = ""
    for other_name, row in (scenes_rows or {}).items():
        if not other_name or other_name == scene_name:
            continue
        on = re.sub(r"[·・\-\s]", "", other_name)
        shared = 0
        for n in range(min(len(name), len(on)), 2, -1):
            if any(name[i:i + n] in on for i in range(0, len(name) - n + 1)):
                shared = n
                break
        if shared < 3:
            continue
        slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
        concept = _slots_concept(slots) or strip_design_spec(getattr(row, "base_prompt", "") or "")
        if concept and not _CJK_RE.search(concept) and shared > len(best):
            best = concept
    return best


def _scene_concept_for(scene_name: str, scenes_rows: dict) -> str:
    """场景概念解析：精确名 > 包含关系 > base_prompt > 原场景名。
    老资产 slots 为空时直接用已生成的英文 base_prompt，避免中文场景名进提示词。"""
    if not scene_name:
        return ""
    row = scenes_rows.get(scene_name)
    if row is None:
        for name, r in scenes_rows.items():
            if name and (name in scene_name or scene_name in name):
                row = r
                break
    if row is None:
        return "" if not re.search(r"[A-Za-z]", scene_name or "") else scene_name
    slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
    concept = _slots_concept(slots)
    if concept and _CJK_RE.search(concept):
        # 【#323】槽位还是中文 = 这个场景资产的槽位翻译没跑到（P17 「青铜灯·灯芯特写」
        # 就是这样：space="特写镜头/青铜灯本体与灯芯"）。中文 token 进英文提示词是纯噪声，
        # 而且会把"特写镜头/"这种拆镜术语直接糊进画面。两步兜底：
        # ① 找一个同名的母场景（共享 ≥3 字前缀）用它的英文概念；
        # ② 都不行就丢掉含中文的逗号段。
        concept = _scene_concept_cjk_fallback(scene_name, scenes_rows) or \
            ", ".join(x.strip() for x in concept.split(",") if x.strip() and not _CJK_RE.search(x.strip()))
    if concept:
        return concept
    base = getattr(row, "base_prompt", "") or ""
    if base:
        # 场景资产自 2026-11-28 起是「场景设计图」，base_prompt 里带多面板版式；
        # 它进分镜首帧会把镜头画成设定板 —— 复用前剥掉设计图版式段。
        return strip_design_spec(base)
    # 没匹配到资产且场景名是纯中文：丢掉（中文 token 对 CLIP 是噪声）
    return "" if not re.search(r"[A-Za-z]", scene_name or "") else scene_name


# ---------- 3. 规则解析剧本（零 LLM，第一章格式） ----------

_SCENE_RE = re.compile(
    r"^\s*(?:场号|场次|场景|第)?\s*(\d+\s*[-－]\s*\d+|[一二三四五六七八九十]+)\s*[、.．]?\s*"
    r"(.+?)\s*[\[【［]\s*(内|外)\s*[\]】］]\s*[\[【［]\s*(日|夜|晨|黄昏|傍晚|凌晨)\s*[\]】］]\s*$")
# 【#339】宽松题头：小模型爱写 `3-7 剑冢禁地·内·夜`（缺方括号）。
# P20 首跑就是这种形态，标准正则全放过 → parse_script 返回 0 场，拆解无从下手。
# 【#355】再放宽一层：模型会写 `场号 1-1 永声唱片行 [内][夜]`——多两个字，
# P22 实测 scenes_found=0，拆解直接拿不到场（下游 0 镜、0 资产）。
_SCENE_RE_LOOSE = re.compile(
    r"^\s*(?:场号|场次|场景|第)?\s*(\d+\s*[-－]\s*\d+|[一二三四五六七八九十]+)\s*[、.．]?\s*"
    r"(.+?)\s*[·\-—/｜|]?\s*(内|外)\s*[·\-—/｜|]\s*(日|夜|晨|黄昏|傍晚|凌晨)\s*$")
# 场次题头行（只认"场号 空格"，用于剧本退化检测切块）
_SCENE_HDR_RE = re.compile(r"^\s*\d+\s*[-－]\s*\d+[\s、.．]")
# 【#388-J P29】小模型把题头写成 `场号 -1-镇口广场 [外][日]`（编号只有一段数字、
# 前后各一个连字符），标准正则与宽松正则都要求 `\d+-\d+`，于是 parse_script 返回 0 场、
# 拆解在第 5% 直接抛「未解析到任何场景题头」，整集卡死。
# 修法不再堆正则：先做一遍**题头规范化**（把任意形态的场次行改写成 `E-S 场景[内][夜]`），
# 再交给 parse_script。规范化同时回写剧本正文，前端看到的也是干净题头。
_HEAD_ANY_RE = re.compile(
    r"^\s*(?:场号|场次|场景|第|SCENE|INT|EXT)?[\s:：.、]*"
    r"(?P<a>\d+)?\s*[-－—–.]?\s*(?P<b>\d+)?\s*[-－—–.]?\s*"
    r"(?P<name>[^\[\]【】（）()※△【】]{1,40}?)\s*"
    r"(?:[\[【（(]\s*(?P<ie>内|外|室内|室外|INT|EXT)\s*[\]】）)])?\s*"
    r"(?:[\[【（(]\s*(?P<tod>日|夜|晨|黄昏|傍晚|凌晨|白天|夜晚|DAY|NIGHT)\s*[\]】）)])?\s*$",
    re.I,
)
_IE_NORM = {"室内": "内", "INT": "内", "室外": "外", "EXT": "外"}
_TOD_NORM = {"白天": "日", "夜晚": "夜", "DAY": "日", "NIGHT": "夜"}


def normalize_scene_headings(text: str, ep_idx: int = 0) -> tuple[str, int]:
    """把各种畸形场次题头改写成 `E-S 场景[内][夜]`。返回 (新文本, 改写条数)。

    只处理"同时带内外景与日夜标记"的行，动作/台词/音效行一律不碰（防误伤）。
    """
    if not text:
        return text, 0
    out: list[str] = []
    fixed = 0
    seq = 0
    for raw in text.splitlines():
        s = raw.strip()
        if (not s or s[0] in "△【※" or "：" in s or ":" in s.replace("::", "")
                or s.startswith("#")):
            out.append(raw)
            continue
        m = _HEAD_ANY_RE.match(s)
        if not m or not m.group("ie") or not m.group("tod"):
            out.append(raw)
            continue
        name = re.sub(r"^[\s\-－—–.、:：]+|[\s\-－—–.、]+$", "", m.group("name") or "")
        if not name or len(name) < 2:
            out.append(raw)
            continue
        seq += 1
        a, b = m.group("a"), m.group("b")
        if a and b:                     # 已是 `1-1`
            no = f"{a}-{b}"
        elif a and not b:               # `1-镇口广场`：a 当集号
            no = f"{a}-{seq}"
        else:                           # `-1-镇口广场`：只有场次序号
            no = f"{ep_idx or 1}-{b or seq}"
        ie = _IE_NORM.get(m.group("ie").upper(), _IE_NORM.get(m.group("ie"), m.group("ie")))
        tod = _TOD_NORM.get(m.group("tod").upper(), _TOD_NORM.get(m.group("tod"), m.group("tod")))
        canon = f"{no} {name}[{ie}][{tod}]"
        if canon != s:
            fixed += 1
        out.append(canon)
    return "\n".join(out), fixed
_SFX_RE = re.compile(r"^【音效】\s*(.+)$")
_SUB_RE = re.compile(r"^【字幕】\s*(.+)$")
_ACTION_RE = re.compile(r"^△\s*(.+)$")
_DIALOG_RE = re.compile(
    r"^([^\s:：（(]{1,12})\s*(?:[（(]([^:：（)]{0,20})[)）])?\s*[:：]\s*"
    r"(?:[（(](.+?)[)）]\s*)?(.+)$")


def parse_script(text: str) -> list[dict]:
    """标准格式剧本 → 结构化场景块（规则解析，不依赖 LLM）。"""
    # 【#388-J】先规范化题头，畸形写法（`场号 -1-镇口广场[外][日]`）不再导致 0 场
    text, _hdr_fixed = normalize_scene_headings(text)
    if _hdr_fixed:
        print(f"[#388-J] 剧本题头规范化：改写 {_hdr_fixed} 条", flush=True)
    scenes: list[dict] = []
    cur: dict | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        line = re.sub(r"^\((V\.O\.|O\.S\.)\)\s*", "", line)   # 画外音/独白前缀剥离
        m = _SCENE_RE.match(line) or _SCENE_RE_LOOSE.match(line)
        if m:
            cur = {"no": m.group(1).replace("－", "-").replace(" ", ""),
                   "name": m.group(2).strip(), "int_ext": m.group(3),
                   "tod": m.group(4), "blocks": []}
            scenes.append(cur)
            continue
        if cur is None:
            continue
        if m := _SFX_RE.match(line):
            cur["blocks"].append({"type": "sfx", "text": m.group(1)})
        elif m := _SUB_RE.match(line):
            cur["blocks"].append({"type": "subtitle", "text": m.group(1)})
        elif m := _ACTION_RE.match(line):
            cur["blocks"].append({"type": "action", "text": m.group(1)})
        elif m := _DIALOG_RE.match(line):
            cur["blocks"].append({"type": "dialogue", "speaker": m.group(1),
                                  "emotion": (m.group(2) or m.group(3) or "").strip(),
                                  "text": (m.group(4) or "").strip()})
        else:
            cur["blocks"].append({"type": "action", "text": line})
    # 合并连续同名同时空场景（LLM 有时把每个节拍都开新场）
    merged: list[dict] = []
    for sc in scenes:
        if merged and (sc["name"], sc["int_ext"], sc["tod"]) == \
                (merged[-1]["name"], merged[-1]["int_ext"], merged[-1]["tod"]):
            merged[-1]["blocks"].extend(sc["blocks"])
        else:
            merged.append(sc)
    # 【#282】同一地点被剧本写成两个名字（P14 实测「1-1 末班公交站台」+「2-1 公交站台」）
    # → 会建两份场景资产、出两张场景板，两张板画风/景深对不上，就直接反映成成片里
    # 「同一地点两套空间」的穿帮（P13 的便利店风格断裂同源）。按"同内外景+同时段+
    # 去掉时间修饰语后同名"归并成一场。
    return _merge_same_place(merged)


# 只剥"时间/天气"这一类修饰语：它们不改变地点本身。
# "旧仓库/新仓库" 这类实质限定不能剥，否则两个不同地点会被并成一场。
_PLACE_TIME_PREFIX = ("末班", "深夜", "凌晨", "雨夜", "雪夜", "黄昏", "破晓",
                      "清晨", "白天", "夜晚", "午夜", "雨中的", "雨里")


def _place_key(name: str) -> str:
    s = _norm_scene_name(name)
    changed = True
    while changed:
        changed = False
        for p in _PLACE_TIME_PREFIX:
            if s.startswith(p) and len(s) - len(p) >= 3:
                s = s[len(p):]
                changed = True
                break
    return s


def _merge_same_place(scenes: list[dict]) -> list[dict]:
    """同地点两名归并：**相邻**才合并 blocks；不相邻的只统一名字（保叙事顺序）。

    【#363 P24 现场】原实现把所有同名地点一律 `prev["blocks"].extend(...)` 塞进
    第一次出现的那一场，于是「2-1 画室门口 → 3-1 画室中央 → 4-1 画室角落 →
    5-1 画室中央 → 6-1 画室地面 → 7-1 画室门口 → …」被压成
    2-1(吃掉 7-1 的戏) → 3-1(吃掉 5-1/8-1) → …，pp24 拆出来第 6 镜就是
    「警察 B：都别动！谁先动手谁死！」（7-1 的台词跑到第 2 场），叙事顺序整段错乱。
    现在：只有**紧挨着的上一场**是同地点才合并（LLM 把每个节拍开新场的场景）；
    非相邻同名场保留独立场次（顺序、台词都不动），只把名字统一到第一次出现的写法，
    场景资产仍按名字复用同一张设计图，不会多建一套空间。
    """
    out: list[dict] = []
    seen: dict[tuple, dict] = {}
    for sc in scenes:
        key = (_place_key(sc.get("name") or ""), sc.get("int_ext"), sc.get("tod"))
        prev = seen.get(key)
        if prev is None:
            seen[key] = sc
            out.append(sc)
            continue
        if out and out[-1] is prev:
            prev["blocks"].extend(sc.get("blocks") or [])
            prev.setdefault("_merged_from", []).append(sc.get("no"))
            continue
        # 非相邻：独立成场，名字沿用首场（资产复用），并记下"同一地点"
        if prev.get("name"):
            sc["name"] = prev["name"]
        sc.setdefault("_same_place_as", prev.get("no"))
        out.append(sc)
    return out


def _scene_script_text(scene: dict) -> str:
    return _blocks_text(scene, scene.get("blocks") or [])


def _blocks_text(scene: dict, blocks: list[dict]) -> str:
    """场景头 + 指定叙事行的文本（分段拆镜时只喂本段）。"""
    out = [f"{scene['no']}-{scene['name']}[{scene['int_ext']}][{scene['tod']}]"]
    for b in blocks:
        if b["type"] == "dialogue":
            emo = f"({b['emotion']})" if b.get("emotion") else ""
            out.append(f"{b['speaker']}{emo}:{b['text']}")
        elif b["type"] == "sfx":
            out.append(f"【音效】{b['text']}")
        elif b["type"] == "subtitle":
            out.append(f"【字幕】{b['text']}")
        else:
            out.append(f"△{b['text']}")
    return "\n".join(out)


# 【#193】分段拆镜：本地 4B 模型一次出 15~25 镜会被写成超长输出，
# 12288 token 预算跑满 1536s 还没收尾，3 次重试白等 48 分钟、整集拆解作废。
# 改成按叙事行切段（每段 6 行），每段独立拆 3~6 镜再合并——单次输出短、能收尾、
# 进度可回报，而且段落之间用"上一段最后一镜"做承接提示，不丢连续性。
_CHUNK_BLOCKS = 4


def _scene_chunks(blocks: list[dict], per: int = _CHUNK_BLOCKS) -> list[list[dict]]:
    if not blocks:
        return [[]]
    if len(blocks) <= per:
        return [blocks]
    out, cur = [], []
    for b in blocks:
        cur.append(b)
        # 尽量在"动作行"（△）后断开，对白不拦腰截断
        if len(cur) >= per and b.get("type") != "dialogue":
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def _split_oversized_scenes(scenes: list[dict], max_blocks: int = 24,
                            per: int = 10) -> list[dict]:
    """【#417】超长单场 → 虚拟子场（拆解前切，不改剧本原文）。

    P46 现场（2026-12-31）：模型把整集写成「一场 100 行」的剧本（ep5）、
    「一场 53 行」（ep9），拆解时一场被切成 20 段一次性下发，段段报
    `400 Bad Request`，两集各落 0 镜，任务却仍标 done。同一档剧本被写成
    12~13 场时（ep1/ep4/ep7）稳定出 33~37 镜、顺利落库。
    结论：不是字数问题，是"单场太长 → 段数过多 + 每段上下文互相挤兑"。
    这里按动作行把超长场切成子场（默认 10 行/子场），让每个子场独立走
    pipeline/chunk：一段失败只丢一小块，不会把整集打成 0 镜。
    场景名保持原样（带后缀会新建出 5 份场景资产），只给场号加 `-k`。
    """
    out: list[dict] = []
    for sc in scenes:
        blocks = sc.get("blocks") or []
        if len(blocks) <= max_blocks:
            out.append(sc)
            continue
        parts = _scene_chunks(blocks, per=per)
        for k, part in enumerate(parts):
            sub = dict(sc)
            sub["blocks"] = part
            sub["no"] = f"{sc.get('no')}-{k + 1}"
            sub["_virtual_split"] = True
            out.append(sub)
        print(f"[#417] 超长单场切子场：《{sc.get('name')}》{len(blocks)} 行 → "
              f"{len(parts)} 个子场（每场 {per} 行）", flush=True)
    return out


# ---------- 4. 拆解（分场景 + 资产强制引用 + 代码组装提示词） ----------

CUTTING_RULES = (
    "切镜原则（20年经验导演的 coverage 覆盖语法，必须遵守）：\n"
    "1. 情绪显著转变处切镜，情绪积累用2-3个镜头铺垫\n"
    "2. 复杂动作拆“准备→执行→结果”多个镜头，剪接点优先落在动作中（cut on action）\n"
    "3. 人物增减/位置关系/主导关系变化时切新镜\n"
    "4. 场景或时间切换必须新镜，转场可用1-2s专用镜头；场景开场用定场镜"
    "（establishing，全景/远景交代空间），长场景中段可回插一次 re-establishing 重定场\n"
    "5. 对话遵循正反打（shot/reverse-shot）+过肩（OTS）：说话者→聆听者交替切镜，"
    "相邻两镜保持在同一 180° 轴线一侧，视线方向（eyeline）必须匹配，禁止越轴乱跳\n"
    "6. 情绪揭示优先给反应镜（reaction shot）：关键台词/消息落地后，切听者面部特写——"
    "重场戏的戏眼常在听者脸上而非说者\n"
    "7. 关键证据/道具/手机屏幕/信件用插入镜（insert）独占特写并给足时长，"
    "插入镜前后留衔接帧\n"
    "8. 景别/角度/运镜有意义变化即新镜；景别循序渐进（远→全→中→近→特）不跳切，"
    "高潮段落允许特写↔全景大跨度对切制造冲击\n"
    "9. 每 45 秒至少安排一个 mini-climax 小爆点镜（打脸/揭露/冲突顶点），"
    "爆点镜用最强镜头语言（特写+慢推+fast）\n"
    "10. 每镜头3-6秒（用户口径，3-8 秒已废）；节拍错开：爽点刚落立刻抛新麻烦，不给观众松劲离场的空档\n"
    "11. 【尺度阶梯·硬约束】相邻两镜景别至少差一级（远→全→中→近→特），"
    "禁止连续 3 镜同一景别；同一场戏里特写占比不得超过 40%——"
    "连续人脸特写硬切是“AI 味/跳帧感”的头号来源\n"
    "12. 【换气镜·配额】每 4-6 镜必须有一个 task=insert 的插入镜：手部动作、道具、"
    "手机/屏幕、环境细节之一，独占 1.5-3s。它的作用不是叙事，是让眼睛换气、"
    "并用“看→物”把前后镜缝起来\n"
    "13. 【视线即连接】人物“看向/盯着某物”之后，下一镜必须切到该物的插入镜或主观镜；"
    "反过来，插入镜之后回到人物反应镜。这条比任何转场特效都管用\n"
    "14. 【动作可见性·硬约束】每一镜的 subject_action 里必须有一个**拍得出来**的可见动作："
    "位移（走/转身/退后/跪下/起身/靠近）、大肢体（抬手/推门/拔剑/递物/按住）、"
    "或可读的物件变化（灯灭/门开/纸落）。只写“胸部起伏 / 瞳孔收缩 / 嘴唇微张 / 咬牙 / "
    "眼神变冷”这类亚秒级微表情**不算动作**——视频模型画不出来，只能让人物站定摆姿势，"
    "成片就变成一张张定妆照在切。微表情只能作为可见动作的伴随（“他按住剑柄，指节泛白，"
    "瞳孔骤缩”），且这类镜的景别必须是近景/特写，不许用中景以上\n"
    # 【#426】附件《AI 漫剧 28 天流程》步骤五：前 3 秒一定要抓人、开场抛冲突。
    # 旧口径把片头卡放在第 0 位，最贵的三秒给了剧名；这条要求全片第 1 镜自己就是钩子。
    "15. 【开场钩子·硬约束】第 1 镜必须是全片最有冲突/悬念的画面（冷开场）："
    "不写定场全景、不写人物背身空站、不写环境空镜；"
    "优先“人物已处在麻烦里”的瞬间（刀已架在脖子上、手已伸向禁物、门已被踹开、"
    "血已滴在纸上），且必须有一个可见动作正在进行中。"
    "第 1 镜时长 3 秒（快、狠、不留呼吸），用于在片头卡之前抓住观众\n"
)

# 竖屏留存波形（猫斯卡/DramaCanvas/Lollipop 方法论）：单集情绪蓄压释放循环。
# #77 补充：钩子四型轮换（头条拉片结论：连续两集同款钩子完播率掉）+ 每集三件套。
RHYTHM_RULES = (
    "剧情节奏（竖屏短剧留存波形，硬性遵守）：\n"
    "- 每个场景按留存波形分配镜头拍点 beat 字段：hook（开场钩子，3秒内截停：耳光/摔门/"
    "证据出现/一句狠话，禁止背景铺垫、慢镜空镜、人物独白开场）→ pressure（反派施压/"
    "主角隐忍）→ escalation（激化：证物/第三方/交锋，矛盾指数升级）→ turn/peak"
    "（反转与情绪峰值）→ cliffhanger（集尾留扣：门被推开/真相到嘴边/反击刚要开始/"
    "角色遇险——绝不给圆满收尾，把危机截断在半空）→ atmosphere（氛围过渡镜）\n"
    "- hook 四型轮换（连续两集同款钩子完播率会掉）：冲突前置（离婚协议拍桌/耳光甩脸/"
    "孕检单被撕）、极致反差（婚纱女主蹲菜市场/战神满身血抬头笑）、强悬念（DNA报告落地/"
    "手机亮着倒计时）、情绪爆发（红眼痛哭/跪地咆哮——最险，第4秒必须接具体事件）\n"
    "- 每集三件套：至少一个新冲突 + 一处旧伏笔回收 + 一个情绪爆点；"
    "三段递进钩子（信息反转→动机暴露→关系张力）比单点钩子留存更高\n"
    "- 每场首镜若承担 hook，直接从冲突最糟时刻切入（in medias res），不从事件之前演起\n"
    "- 镜头语言服务拍点：hook/peak/cliffhanger 用特写+强光比+手持或 fast；"
    "pressure 用中景+平视+normal；atmosphere 用全景+slow\n"
    "- 禁止原地对话堆积：连续3镜以上无新信息/新动作/新冲突即为失败拆解，"
    "必须合并或砍掉；每个镜头删掉后剧情若不受影响，这个镜头就不该存在\n"
    # 【#428】上面已规定 beat 的次序，但实测拆解常把 beat 当"气氛标签"填：
    # P47 ep1 23 镜里出现 8 次"加压之后又回到 pressure"（beat 回退），一集看下来像原地打转。
    # 所以这里补三条执法口径 + 验收判据（`direction_rules.audit_story`）。
    "- 【#428 beat 只许前进】同一场里 beat 必须按 hook→pressure→escalation→turn/peak→"
    "cliffhanger 单向前进，**不许回退**（写完 escalation 又回到 pressure = 原地打转，"
    "观众会觉得这一场白看了）。要让矛盾再涨一档，就往上走一格，不要重复上一格\n"
    "- 【#428 集末钩子必须落一型】集末那镜的钩子要么写在台词里、要么写在动作里，"
    "并且必须能归到五型之一：动作中断（手刚碰到门把/话没说完）、信息差（观众知道而人物不知道）、"
    "选择（两个代价二选一）、反转（身份/立场翻面）、证据（关键物件刚出现还没被公开）。"
    "归不进任何一型的，只是「停下来」，不是钩子——重写\n"
    "- 【#428 静音测试】第 1 镜关掉声音也要看得懂：画面里必须有一个具体动作或一件出现在"
    "不该出现位置的物件，让人问出「他要干什么」。只写了「站着看」「沉默」这类状态的，重写"
)


# 拍点 → 镜头张力 token。2026-11-27 改写：原来的抽象情绪词
# （"charged opening tension, something visibly wrong in the frame" /
# "pivot moment energy"）模型无法转译成画面，只会画成怪异表情 + 头顶发光爆炸。
# 换成"身体/表情能看到的动作"——同样表达张力，但每一条都能落到像素上。
BEAT_TOKENS: dict[str, str] = {
    # 【#339】hook 那格原来是 "body caught mid-motion"——整个人被写成"正在运动"。
    # P20 s1 首帧是「一只手捏着断剑残片」的近景，镜里连全身都不在画内，
    # i2v 收到"身体在动作中"就往打斗方向自编（后 1.5 秒换成挥剑加剑光）。
    # 改成不依赖全身、也不预设运动方向的静态张力，特写/近景/全景都成立。
    "hook": "eyes locked on the trigger object, shoulders tight, breath held",
    "turn": "expression shifting from guarded to decisive, chin lifting",
    "peak": "jaw clenched, brow furrowed, raw emotion breaking through",
    "cliffhanger": "breath held, eyes wide at the brink, body frozen before the reveal",
}
BEAT_SET = set(BEAT_TOKENS) | {"pressure", "escalation", "atmosphere"}


def _beat_tokens(beat: str) -> str:
    return BEAT_TOKENS.get((beat or "").strip().lower(), "")


def _act_level(shot: dict) -> str:
    """动作镜识别（打斗词库）：看 subject_action/blocking/dialogue 命中打击/追逐词。

    2026-12-09：镜头卡内容已改中文，词库仍是英文 → 一律读 `_en` 英文副本。
    【#203b】**不听 sfx**。现场 P9 s3「陈默撕下登记簿一页」的 sfx 是
    「纸张撕裂声、急促翻动声」，被 detect_action 判成打斗，于是这一镜的提示词里
    多出 "wind-up then strike path then contact" "debris kick up around the feet"
    —— 一个人坐着撕纸的镜头被写成对打。声音不是画面，和 vfx 那条同源。
    """
    return detect_action(_en_of(shot, "action", shot.get("action", "")),
                         _en_of(shot, "blocking", shot.get("blocking", "")),
                         shot.get("dialogue", ""))


def _vfx_tokens(shot: dict, kind: str) -> str:
    """特效镜识别（特效词库 #81）：vfx_type/vfx_note 显式标注优先，正文关键词兜底。
    允许多特效并存但封顶 2 个（词库层控制），词序稳定可断言。

    【#203】室内镜不做正文兜底。现场 P9 s20「末班公交[内]、特写、握方向盘」：
    atmosphere 写的是"压抑的紧张感，**雷声**掩盖了车内嘈杂声"——这是一个**声音**，
    但正文兜底把它读成了 lightning_storm，于是视频提示词里塞进
    "a lightning bolt splitting the dark sky… glass shattering mid-air"，出片变成
    雨夜街道 + 满屏玻璃碎片。室内只认显式 `vfx_type`（天气类已由
    `_gate_vfx_indoor` 清成 none），雷声交给音频层，不进画面。
    """
    if _dict_indoor(shot):
        return vfx_tokens(detect_vfx(str(shot.get("vfx_type") or ""),
                                     "", "", "", "", "", ""), kind)
    # 【#203】同样不把 sfx 喂给画面特效判定：s20 的 sfx 是「雷声炸响，伴随玻璃碎裂的
    # 细微声响」，纯声音描写，被读成 shatter_debris 后首帧糊满碎玻璃。
    return vfx_tokens(detect_vfx(shot.get("vfx_type", ""),
                                 _en_of(shot, "vfx_note", shot.get("vfx_note", "")),
                                 _en_of(shot, "action", shot.get("action", "")),
                                 _en_of(shot, "blocking", shot.get("blocking", "")),
                                 _en_of(shot, "atmosphere", shot.get("atmosphere", "")),
                                 "",
                                 shot.get("dialogue", "")), kind)


_EXT_VALUES = {"外", "外景", "ext", "exterior", "outdoor"}
_OPEN_SIZES = {"全景", "远景", "大全景", "空镜", "wide", "extreme wide", "long shot"}


def _dict_indoor(sh: dict) -> bool:
    """这条镜头是不是室内（拆解 dict 版，供提示词闸门用）。判不出返回 False：
    宁可放过一条判不出的镜，也不要把室外镜的雨删掉（室外下雨是剧情）。"""
    v = str(sh.get("int_ext") or "").strip().upper()
    if not v:
        return False
    if "INT/EXT" in v or "内/外" in v or "内外" in v:
        return False
    ind = any(m in v for m in ("内", "INT", "INTERIOR"))
    ext = any(m in v for m in ("外", "EXT", "EXTERIOR"))
    return ind and not ext


def _gate_weather_on_save(text: str, sh: dict) -> str:
    """#183 入库前就摘掉室内镜的降水/湿身词——存量镜头卡改不了历史，
    但重拆出来的新镜头不该再从模板里继承一场室内暴雨。"""
    if not text or not _dict_indoor(sh):
        return text
    try:
        from .weather_gate import strip_indoor_weather
        new, hits = strip_indoor_weather(text)
        if hits:
            print(f"[#183] s{sh.get('idx')} 室内镜提示词剔除天气词 {len(hits)} 段", flush=True)
        return new
    except Exception as e:
        print(f"[#183] 天气闸门失败 s{sh.get('idx')}: {e}", flush=True)
        return text


# 室内镜一律清掉的"天气类"特效（#193）。#183 只摘提示词文本，`vfx_type` 是
# 独立枚举字段，fx 层照样会把 lightning 叠成全屏闪电——项目 9 s21 就是
# 「末班公交[内]」+ vfx=lightning。天气只属于室外镜。
_WEATHER_VFX = {"rain", "lightning", "fog", "wind", "petals"}


def _gate_vfx_indoor(sh: dict) -> None:
    """室内镜的天气类特效直接清成 none（就地改 dict，落库前调用）。"""
    if not _dict_indoor(sh):
        return
    raw = str(sh.get("vfx_type") or "").strip()
    if not raw or raw.lower() == "none":
        return
    keep = [x.strip() for x in re.split(r"[|,，/]", raw)
            if x.strip() and x.strip().lower() not in _WEATHER_VFX]
    new = "|".join(keep) if keep else "none"
    if new != raw:
        print(f"[#193] s{sh.get('idx')} 室内镜清掉天气特效 {raw} → {new}", flush=True)
        sh["vfx_type"] = new


def _shot_has_vfx(shot: dict) -> bool:
    vtype = str(shot.get("vfx_type") or "").strip().lower()
    return vtype not in ("", "none", "无")


# ---------------------------------------------------------------- 年代守卫（#325）
# 现场（P18 盗墓·汉墓）：20 镜视频提示词里都带着 "flickering fluorescent lamp"。
# 它来自**题材词库** xuanyi（悬疑）的 hooks——那套词是按都市刑侦写的
# （荧光灯管/证物袋/警戒线），套进汉代墓道就变成"汉墓里挂着日光灯"，
# 光影基线也跟着跑偏。规则：场景概念里出现古代/墓葬/宫殿一类词时，
# 把现代电气/办公/刑侦类 token 整条摘掉（只摘命中词的那一段，不牵连整组）。
_MODERN_TOKENS = re.compile(
    r"fluorescent|neon|led\b|monitor|screens?\b|cctv|elevator|subway|office|smartphone|"
    r"\bphones?\b|laptop|air conditioner|streetlight|headlight|police tape|evidence bag|"
    r"\bbadge\b|computer|wi-?fi|airport", re.I)
_PREMODERN_CUES = re.compile(
    r"ancient|tomb|dynasty|\bhan\b|\btang\b|\bsong\b|\bming\b|\bqing\b|palace|temple|"
    r"\binn\b|hanfu|yamen|古代|汉|唐|宋|明|清|墓|宫|殿|客栈|衙门|寺院")


def _era_guard(text: str, *scene_texts: str) -> str:
    """前现代场景里摘掉现代电气/办公/刑侦词（题材词库的都市 hooks）。"""
    if not text:
        return text
    blob = " ".join(str(x or "") for x in scene_texts)
    if not _PREMODERN_CUES.search(blob):
        return text
    segs = [s for s in str(text).split(",") if s.strip()]
    kept = [s for s in segs if not _MODERN_TOKENS.search(s)]
    if len(kept) != len(segs):
        print(f"[#325] 年代守卫摘掉现代词：{[s.strip() for s in segs if s not in kept]}",
              flush=True)
    return ", ".join(x.strip() for x in kept)


def _preset_kinds_for(shot: dict) -> tuple:
    """按镜头上下文决定风格词库取哪几类（2026-11-27）。

    事故：内景特写（杂役房、一个少年脸）也被注入
    immortal mountain vistas / spiritual energy ribbons / glowing rune circles /
    drifting petals，模型只能把灵光糊到头顶——头发炸开像着火，背景强塞远山云雾。
    规则：style 恒定；atmosphere（仙山云海/丝雾）只给外景或大远景；fx（灵光/符阵/花瓣）
    只给显式特效镜或打斗/追逐镜。"""
    kinds = ["style"]
    int_ext = str(shot.get("int_ext") or "").strip().lower()
    size = str(shot.get("shot_size") or "").strip().lower()
    if int_ext in _EXT_VALUES or size in _OPEN_SIZES:
        kinds.append("atmosphere")
    if _shot_has_vfx(shot) or _act_level(shot):
        kinds.append("fx")
    return tuple(kinds)


def _uniq_names(names) -> list[str]:
    """角色/道具名去重保序（2026-12-05）。

    现场 s10 的 characters_json 是 ["林越","护士","黑衣人 A","黑衣人 A"]——
    拆镜模型把同一个角色写了两次。重复项会让 IPA 参考图占两个槽位、
    也让"双人分列"布局词把人数算错（画出一堆脸），必须在落库前收口。
    """
    seen, out = set(), []
    for n in (names or []):
        k = str(n or "").strip()
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(k)
    return out


_PRONOUN_NAMES = {"她", "他", "它", "ta", "TA", "Ta", "她/他", "他/她", "此人", "对方"}

# 【#404】集体/职能名词：画不出一张脸，不该占一个角色资产槽位。
# 与 shot_service.CHAR_ROLE_LABELS 的群像词保持同一口径（那边用于 preflight 警告）。
_GROUP_NOUN_NAMES = {
    "工作组", "工作队", "检查组", "施工队", "剧组", "军队", "官兵", "士兵", "士兵们",
    "村民", "村民们", "乡亲", "乡亲们", "群众", "群众们", "人群", "工人们", "工友",
    "伙计们", "学生们", "学生", "孩子们", "宾客", "宾客们", "记者", "记者们",
    "保安", "保镖们", "仆人", "仆人们", "侍女", "侍从", "家丁", "护卫", "守卫",
    "衙役", "族人", "族人们", "众人", "路人", "群演",
}


def _resolve_character_pronouns(shots: list[dict]) -> tuple[list[dict], int]:
    """把 `characters` 里的代词落成真实人名（P31 现场）。

    拆镜模型偶尔把人写成"她"：P31 的 s13 `characters=["她"]`、s15 `["阿沅","她"]`。
    代词进不了资产清单——preflight 报"缺角色"、IPA 参考图少一个槽、这个人的外观词
    一个字也进不了提示词（等于把"阿沅湿透的杂役服"这一镜写成无脸替身）。

    【为什么不用性别猜】中文"她/他"在拆解产出里经常与资产名对不上（有时整段都是"她"），
    猜性别会把名字张冠李戴。所以只走三条确定性规则：
      ① 全集只出现一个人名 → 代词一律指它（P31 正是这种：只有阿沅、师兄、师姐三人，
         而 s13/s15 所在场次只有阿沅一人）；
      ② 本镜已有真人名 → 代词并入第一个真人名（`["阿沅","她"]` → `["阿沅"]`）；
      ③ 取**上一镜**最近出现的真人名；再取不到就删掉该代词（宁可少一个槽，也不要假名）。
    """
    real = []
    for sh in shots:
        for n in (sh.get("characters") or []):
            k = str(n or "").strip()
            if k and k not in _PRONOUN_NAMES and k not in real:
                real.append(k)
    fixed = 0
    last = ""
    for sh in shots:
        names = [str(n or "").strip() for n in (sh.get("characters") or [])]
        names = [n for n in names if n]
        if not any(n in _PRONOUN_NAMES for n in names):
            last = names[-1] if names else last
            continue
        own = [n for n in names if n not in _PRONOUN_NAMES]
        target = ""
        if own:
            target = own[0]
        elif len(real) == 1:
            target = real[0]
        elif last:
            target = last
        out = []
        for n in names:
            if n in _PRONOUN_NAMES:
                fixed += 1
                if target and target not in out:
                    out.append(target)
            elif n not in out:
                out.append(n)
        sh["characters"] = out
        last = out[-1] if out else last
    if fixed:
        print(f"[#397] characters 里的代词已落成真名 {fixed} 处：" + "、".join(real), flush=True)
    return shots, fixed


def _hp(shot: dict) -> tuple[int, str]:
    """题材 hooks 策略（2026-12-05）：写实镜 0 条，特效镜只留与特效同名的那 1 条。"""
    from .prompt_clean import hook_policy
    return hook_policy(str(shot.get("vfx_type") or ""))


def _dedupe_tokens(texts: list[str]) -> str:
    """合并多段 token 串并按小写去重（保持首次出现顺序）。
    修的是画质词重复：soft global illumination / crisp silhouette 等
    在 lifelike 与 quality 里各出现一次，等于同一句话加了双倍权重。"""
    seen, out = set(), []
    for blob in texts:
        for tok in (blob or "").split(","):
            t = tok.strip()
            if not t:
                continue
            k = t.lower()
            if k in seen:
                continue
            seen.add(k)
            out.append(t)
    return ", ".join(out)


def _dedupe_pair(a: str, b: str) -> tuple[str, str]:
    """两段 token 串互相去重：b 剔除 a 里已出现的 token，返回 (a, b')。
    画质词在 lifelike 与 quality 各出现一次时，等于给同一句加了双倍权重。"""
    seen = {t.strip().lower() for t in (a or "").split(",") if t.strip()}
    kept = [t.strip() for t in (b or "").split(",")
            if t.strip() and t.strip().lower() not in seen]
    return a, ", ".join(kept)


# 转场方式（Domer/Versely AI 转场方法论）：transition_in 标注在本镜上，
# 描述本镜如何从上一镜过渡。tail 词进上一镜视频提示词（镜尾），head 词进本镜视频提示词（镜首）。
# 图片提示词不注入转场词——首帧/尾帧必须是干净可用的静帧，模糊/白闪只发生在视频运动里。
TRANSITIONS: dict[str, dict[str, str]] = {
    # ''/hard_cut 不注入任何词（同场景连续镜头直接切，接力 img2img 保证背景连续）
    "match_cut": {
        "tail": "composition settles on the match point, subject scale and position locked",
        "head": "match cut from previous shot, same composition geometry and subject scale, continuity preserved",
    },
    "whip_pan": {
        "tail": "camera whips rapidly sideways, strong directional motion blur, frame smears into streaks of color",
        "head": "camera decelerating from a fast whip pan, motion blur settling into a stable sharp frame",
    },
    "object_pass": {
        "tail": "a foreground silhouette sweeps across the frame, briefly obscuring the view",
        "head": "background revealed as the foreground silhouette finishes passing, camera already stable",
    },
    "light_flash": {
        "tail": "the frame brightens into a blooming burst of light",
        "head": "the new scene emerges from a receding bloom of light, exposure settling to normal",
    },
    # #323 插入镜：人物 → 物件细节。上一镜的视线把观众带进这处细节，
    # 本镜从第一个画格就已经贴在物件上，镜头本身不移动（不写"从人切到手"的硬跳）。
    "insert_cut": {
        "tail": "the subject's eyes drop to the detail, focus narrowing onto it",
        "head": "insert detail cutaway, the frame already tight on the object at the start, "
                "no camera travel, the cut is motivated by the look in the previous shot",
    },
}
TRANSITION_SET = set(TRANSITIONS) | {"hard_cut", "dissolve", ""}
TRANSITION_GUIDE = (
    "- transition_in 字段标注本镜与上一镜的转场方式（按动作语义选，不许全部默认 hard_cut）：\n"
    "  同场景 + 同一动作跨镜延续（递/接/推门/转身）= match_cut（动作接戏，剪在动作中段）；\n"
    "  同场景 + 上镜有人物视线指向 = match_cut（视线匹配，下镜是插入/主观镜）；\n"
    "  同场景 + 相邻景别跨两级以上 = match_cut（构图匹配）；同场景平尺度 = hard_cut；\n"
    "  地点切换 = object_pass（前景遮挡物扫过）或 whip_pan（甩镜）或 light_flash（光闪过场，跨时段首选）；\n"
    "  情绪转折/回忆闪回 = dissolve（剪辑层叠化，不注入提示词）\n"
    "- 【配额】镜头数 ≥8 时，hard_cut 不得超过 55%，其余必须落到上面几种真能注入提示词的转场；"
    "全部 hard_cut 的拆解视为不合格"
)


def _transition_tokens(transition: str) -> tuple[str, str]:
    """返回 (head_tokens, tail_tokens)。head 注入本镜视频提示词，tail 注入上一镜视频提示词。"""
    t = TRANSITIONS.get((transition or "").strip().lower())
    if not t:
        return "", ""
    return t["head"], t["tail"]


def _load_asset_lists(db, project_id: int) -> dict:
    """已确认资产清单（拆解必须引用，消灭二次理解）。"""
    from ..db import Character, Prop, Scene
    chars = db.scalars(select(Character)
                       .where(Character.project_id == project_id)).all()
    scenes = db.scalars(select(Scene)
                        .where(Scene.project_id == project_id)).all()
    props = db.scalars(select(Prop)
                       .where(Prop.project_id == project_id)).all()

    def _prop_brief(p):
        """道具清单额外带上 subject 与"是不是纸"。

        【2026-12-09 #167】一镜一事硬闸要在**英文动作句**里找道具，只给中文名
        永远匹配不上（"乘客名单" vs `list`），结果 10 镜 props 被清一空。
        带上 subject 槽位（如 `blank system list with red pen circle`）才能按
        "物体本体词 + 纸类通用词"匹配。
        """
        try:
            slots = json.loads(p.prompt_json or "{}")
        except Exception:
            slots = {}
        return {"name": p.name,
                "subject": str(slots.get("subject") or ""),
                "paper": isinstance(slots.get("paper_spec"), dict)}

    return {
        "characters": [{"name": c.name, "look": _flatten_slots(
            json.loads(c.prompt_json or "{}")) or c.base_prompt[:120]} for c in chars],
        "scenes": [{"name": s.name,
                    "concept": _slots_concept(json.loads(s.prompt_json or "{}")) or s.base_prompt[:120]}
                   for s in scenes],
        "props": [_prop_brief(p) for p in props],
    }


_PROP_STOPWORDS = {"black", "white", "large", "small", "modern", "metal", "metallic",
                   "wooden", "plastic", "digital", "glass", "with", "and", "the", "of",
                   "blue", "light", "screen", "standard", "matte", "silver", "finish",
                   "transparent", "projection", "pattern", "motion", "facial", "expression",
                   "repetitive", "avatar", "figure",
                   # 【#203】方位/形状/状态/材质这类"描写词"不算道具指纹。
                   # 踩过的坑：P9 s20「特写 陈默握方向盘」props_json 为空，兜底匹配却因为
                   # 动作里的 "with **right** hand"命中死亡登记簿 subject 里的
                   # "large rectangular tear on the **upper right** corner"，于是这张
                   # 死亡登记簿被注进一个根本没道具的镜头，画面上凭空多出一张飘着的纸。
                   # 这类词在道具描述里几乎每件都有，判别力为零。
                   "right", "left", "center", "centre", "upper", "lower", "bottom", "top",
                   "edge", "edge", "margin", "corner", "near", "along", "behind", "front",
                   "side", "middle", "off", "out", "into", "onto", "over", "under", "between",
                   "visible", "slight", "faint", "aged", "dense", "heavy", "frequent",
                   "featuring", "bearing", "arranged", "indicating", "handling", "stamped",
                   "printed", "single", "folded", "curled", "rectangular", "circular",
                   "square", "round", "flat", "texture", "surface", "fiber", "paper", "sheet",
                   "cream", "colored", "colored", "crease", "creases", "lines", "line",
                   "slightly", "edges", "down", "text", "columns", "page", "printed",
                   # 【#203b】颜色词同样是零判别力：P9 三件道具的 subject 里都带 "red"
                   # （红色圆印章/红色小戳），于是 s19、s22 只因背景写着「隧道尽头红灯
                   # red light」就把「死亡登记簿」「乘客名单」「纸条」全注进画面，画面里
                   # 凭空多出一张纸、质检反复报「道具没入画」。颜色永远不可能是道具指纹。
                   "red", "green", "yellow", "golden", "amber", "crimson", "brown",
                   "gray", "grey", "dark", "bright", "orange", "purple", "pink", "warm",
                   "cool", "off", "white"}

# 弱词：即使命中也不足以判定"这件道具在本镜里"——印章/油墨/官方/撕裂是纸类道具的
# 通用属性，动作句里随便一个 "official" "stamp" 都能撞上。必须另有强词（ledger /
# roster / knife / phone 这类具名词）才算命中。
_PROP_WEAK = {"ink", "seal", "stamp", "official", "torn", "tissue"}

# 【#278b】道具兜底匹配的「手艺词」黑名单。
# 踩过的坑（P12 实测，比 #275 的词表补丁更根本）：
# 空 props 镜走兜底匹配，道具 subject 里的 frame / camera / body / from 会在
# 「centered in frame」「camera pushes in」「arms clasped across chest body leans」
# 这类纯摄影/形体描述里命中——于是泛黄照片被注进每一句带 "frame" 的镜头（手机被画成
# 货架上的照片）、老式照相机被注进每一句带 "body/from/camera" 的镜头（s17–s25 凭空出相机）。
# 这些词在影视语言里到处都是，判别力为零，必须整词剔除。
_PROP_CRAFT = {"frame", "frames", "framed", "camera", "cameras", "shot", "shots",
               "angle", "angles", "body", "from", "focus", "zoom", "lens", "light",
               "shadow", "shadows", "reflection", "reflecting", "surface", "texture",
               "scene", "background", "foreground", "profile", "closeup", "view",
               "center", "centred", "motion", "movement", "facing", "toward", "towards"}
# subject 里出现这些词之后的部分是"附加描述"（with/encased in…），不是道具本体
_PROP_HEAD_BREAK = (" with ", " encased ", " wrapped ", " covered ", " attached ",
                    " protruding ", " showing ", " displaying ", " holding ",
                    " resting ", " sitting ", " hanging ", " mounted ", " in ", " of ")


# 【#357】道具指纹的一格近义互认（只对"同一件东西的两种叫法"生效，
# 不扩大到泛词，否则又会回到"红灯把登记簿注进画面"那条老坑）。
_PROP_EN_SYN = {"deck": ("recorder",), "recorder": ("deck",),
                "strap": ("belt",), "paper": ("sheet",)}


def _prop_head_nouns(subject: str) -> set[str]:
    """取道具本体短语的尾部名词作为指纹（「rectangular vintage photograph」→ photograph）。

    只看本体，不看 with/encased/attached 后面的附加部件描述——附加描述里的
    frame/strap/body 全是可复用词。
    """
    s = (subject or "").lower()
    # 【#357】括号里的补充说明不算本体：P22「卡带」的 subject 是
    # "a single compact audio cassette (the common 1990s music cassette, not an
    # 8mm video tape), …"，不去括号时本体被截到 "white paper label through the
    # transparent window"，指纹变成 label/through/window —— 卡带自己反而匹配不上，
    # 而 window/label 这类词几乎每件道具都有。
    s = re.sub(r"\([^)]*\)", " ", s)
    # 截断位置取**最早**出现的附加短语（原来按词表顺序取第一个命中的，
    # " with " 排在 " of " 前面，于是卡带的本体被截到 "…white paper label"）。
    _cut = min([s.find(br) for br in _PROP_HEAD_BREAK if s.find(br) >= 0] or [-1])
    if _cut > 0:
        s = s[:_cut]
    words = [w for w in re.findall(r"[a-z]{3,}", s)
             if w not in _PROP_STOPWORDS and w not in _PROP_CRAFT]
    # 【#357】取**本体全部名词**而不是尾部 3 个：「卡带」的本体是
    # "a single compact audio cassette, clear frosted plastic shell"，
    # 只取尾部 3 个会得到 clear/frosted/shell，真正的名字 cassette 反而丢了。
    # 跨道具共有的词由 _match_prop_names 的 df 过滤负责剔，不靠截短来防误命中。
    return set(words)


def _match_prop_names(texts: list[str], props_db: dict) -> list[str]:
    """props_json 为空时的兜底：用道具**本体名词**在动作/走位文本里做词边界匹配。

    【#278b】原来拿整个 subject 的所有词去匹配，frame/camera/body/from 这类
    摄影与形体词会全局误命中（见 _PROP_CRAFT 上的说明）。现在只认本体名词，
    且手艺词一律剔除；中文正文里的道具匹配走 _prop_hit_strict（_zh_core 剥前缀）。
    """
    blob = " ".join(t or "" for t in texts).lower()
    if not blob.strip():
        return []
    # 【#357】跨道具共有的指纹词一律不算判别依据：P22 的「卡带」与「双卡收录机」
    # 两件道具的 subject 都带 cassette（"a single compact audio cassette" /
    # "dual-cassette recorder"），于是 s2（只是捏着卡带、画面里没有机器）也会
    # 把收录机注进画面。收成并集后这个问题从"漏件"变成"多件"，必须在词级拦一次。
    _df: dict[str, int] = {}
    for _n, _row in props_db.items():
        try:
            _sl = json.loads(getattr(_row, "prompt_json", "{}") or "{}")
        except Exception:
            continue
        for _k in _prop_head_nouns(_sl.get("subject") or ""):
            _df[_k] = _df.get(_k, 0) + 1
    hits: list[str] = []
    for n, row in props_db.items():
        slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
        kws = {k for k in _prop_head_nouns(slots.get("subject") or "")
               if _df.get(k, 0) <= 1}
        # 【#357】同义互认：镜头卡写 "dual-cassette recorder slot"，道具槽位里叫
        # "cassette deck"——一个词都不重合，收录机就永远补不进来（s3 出成 CRT 电视）。
        # 只做一格近义扩展，别的词照样按原指纹严格匹配。
        kws = kws | {v for k in kws for v in _PROP_EN_SYN.get(k, ())}
        _hits = [k for k in kws if re.search(rf"\b{re.escape(k)}\b", blob)]
        # 【#203b】只有弱词命中不算：道具描述里几乎每件纸都带 ink/seal/stamp/official，
        # 必须有一个具名强词，否则「红灯」就会把登记簿注进画面。
        if not _hits or not any(k not in _PROP_WEAK for k in _hits):
            continue
        hits.append(n)
    return hits


def _shot_props_for(declared, zh_action: str, en_action: str, en_blocking: str,
                    props_db: dict) -> list:
    """这一镜到底该带哪些道具：镜头卡声明 ∪ 动作原文强命中的，被点名者排前。

    【#357 P22 s3 现场】s3 卡写「拇指食指捏卡带边缘，推进双卡收录机卡座」，
    props_json 只声明了「卡带」——收录机没进参考图，模型就自由发挥把卡座画成
    一台银灰 CRT 电视（画面里根本没收录机）。根因是原来只有 props_json **为空**
    时才走 `_match_prop_names` 兜底，非空就完全信任镜头卡，拆解漏项永远发现不了。
    现在改成并集，并用 `_props_named_first` 的语义排序（点名的排前），但不丢弃其余。
    """
    names = [n for n in (declared or []) if n]
    matched = _match_prop_names([en_action or "", en_blocking or ""], props_db)
    for n in matched:
        if n and n not in names:
            names.append(n)
    if len(names) <= 1:
        return names
    za = zh_action or ""
    ea = (en_action or "").lower()
    hit = [n for n in names if (n in za) or (n.lower() and n.lower() in ea)]
    return hit + [n for n in names if n not in hit]


def _props_named_first(names: list, zh_action: str, en_action: str = "") -> list:
    """动作原文点名的道具优先；没点名就用全列表。

    【#303】P14 s16 的 props 是「工牌 + 文件」，动作是"抽出信封夹层露出文件"，
    但道具槽按 props 顺序把工牌写成了主体（“rectangular plastic card”），
    文件被挤掉 → 画面变成一只巨手攥着一张卡，用户看到的就是"道具奇怪 / 巨手"。
    点名判据用中文动作（拆解原文）＋英文动作（译文）各查一遍。
    """
    names = [n for n in (names or []) if n]
    if len(names) <= 1:
        return names
    za = zh_action or ""
    ea = (en_action or "").lower()
    hit = [n for n in names if (n in za) or (n.lower() and n.lower() in ea)]
    return hit or names


def _paper_text_seg(prop_names, props_db) -> str:
    """纸类道具上到底该写什么字 —— 从道具槽位的 text_content / paper_spec.title 取。

    【#355 P22 s6 现场】s6 是"阿俊举着一张泛黄纸片"的近景，提示词里只有
    "a single sheet of aged yellowed paper"，一个字都没指定，模型自由发挥出
    "陈默：磁带已备好，地址在…"（片内根本没这个人）。s10 之所以对，是因为它走了
    "纯物件纸类特写"分支，那条分支才带 paper_spec。凡有人的镜一律漏。
    """
    if not prop_names or not props_db:
        return ""
    texts = []
    for n in prop_names:
        row = props_db.get(n)
        if row is None:
            for name, r in props_db.items():
                if name and (name in n or n in name):
                    row = r
                    break
        if row is None:
            continue
        try:
            slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
        except Exception:
            continue
        if not isinstance(slots.get("paper_spec"), dict) and not slots.get("text_content"):
            continue
        t = _clean(slots.get("text_content") or "")
        if not t:
            sp = slots.get("paper_spec")
            t = _clean(sp.get("title") or "") if isinstance(sp, dict) else ""
        if t:
            texts.append(t)
    if not texts:
        return ""
    return ('the paper reads "' + " / ".join(texts) + '" written in neat handwriting, '
            'only these words, no other writing anywhere on it')


def _prop_tokens_for(prop_names: list[str] | None, props_rows: dict) -> str:
    """镜头引用道具 → 英文 token + 角色-道具互动整合词。

    此前 props_json 只存在镜头卡里、从未进提示词——角色与道具结合差的根因。
    token 来源：道具槽位 subject/details/material（interaction 槽位若有则带上互动方式）；
    未确认入库的道具名跳过（噪声不入）。
    """
    toks, interacts = [], []
    for n in prop_names or []:
        if not (n or "").strip():
            continue
        row = props_rows.get(n)
        if row is None:
            for name, r in props_rows.items():
                if name and (name in n or n in name):
                    row = r
                    break
        if row is None:
            continue
        slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
        t = _clean(", ".join(v for k in ("subject", "details", "material")
                             if (v := _clean(slots.get(k)))))
        if not t:
            t = _clean(getattr(row, "base_prompt", "") or "")
        if t and re.search(r"[A-Za-z]", t):
            toks.append(t)
        it = _clean(slots.get("interaction") or "")
        if it and re.search(r"[A-Za-z]", it):
            interacts.append(it)
    if not toks:
        return ""
    out = "props in scene: " + "; ".join(toks)
    if interacts:
        out += ", " + "; ".join(interacts)
    out += (", characters naturally holding and using the props, "
            "props and characters integrated in one coherent scene")
    # 【2026-12-09 #167】纸类道具必须"被手捏住"。
    # 现场：s10 全景里那张名单被模型摆在半空、离开手 40px，像贴上去的。
    # 只写 holding 不够（远景里模型会省略手），要把"手指压住纸边、纸接触手掌"写死，
    # 并显式否定"漂浮/悬空/放在桌面"。
    _flat = []
    for n in prop_names or []:
        row = props_rows.get(n)
        if row is None:
            continue
        try:
            slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
        except Exception:
            continue
        if isinstance(slots.get("paper_spec"), dict):
            _flat.append(n)
    if _flat:
        out += (", the sheet is gripped in the character's hand with fingers curled "
                "over its edge, paper touching the palm, not floating, not suspended "
                "in the air, not lying on a surface")
        # 【#355 P22 s6 现场】纸面文字只挂在"纯物件纸类特写"那条分支上，
        # 凡是有人的近景/中景出现纸类道具，提示词里只有 "a single sheet of aged
        # yellowed paper"，一个字都没指定 → 模型自由发挥，出成
        # "陈默：磁带已备好，地址在…"（"陈默"这个人剧本里根本没有）。
        _texts = []
        for n in _flat:
            try:
                _s = json.loads(getattr(props_rows.get(n), "prompt_json", "{}") or "{}")
            except Exception:
                continue
            _t = _clean(_s.get("text_content") or "")
            if not _t:
                _spec = _s.get("paper_spec")
                _t = _clean(_spec.get("title") or "") if isinstance(_spec, dict) else ""
            if _t:
                _texts.append(_t)
        if _texts:
            out += (', the paper reads "' + " / ".join(_texts) +
                    '" written in neat handwriting, only these words, '
                    'no other writing anywhere on it')
    return out


def _slots_concept(slots: dict) -> str:
    parts = []
    for k in ("space", "era", "elements", "light", "mood"):
        v = slots.get(k)
        if isinstance(v, (list, tuple)):   # elements 等槽位可能是数组（防 str(list) 泄漏进提示词）
            v = ", ".join(str(x).strip() for x in v if str(x).strip())
        v = _clean(v)
        if v:
            parts.append(v)
    return ", ".join(parts)


def _entity_concept(entity_row, fallback_name: str) -> str:
    slots = json.loads(entity_row.prompt_json or "{}") if entity_row else {}
    return _slots_concept(slots)


async def _breakdown_scene(scene: dict, assets: dict, project_name: str,
                           model: str, on_chunk=None, constitution: str = "",
                           pace: str = "") -> dict:
    """单场景 → 镜头 JSON + 本场景新增实体候选（槽位化）。"""
    # 【#426】节奏档：慢节奏档把"每镜头3-6秒"整条替换成"每镜头6-8秒"，
    # 让 LLM 按 6-10 镜/分钟出戏（附件《28 天流程》步骤三口径），而不是被 3-6 秒
    # 的老口径逼成 18 镜/分钟的碎切——这是"每镜脱节"的生成层根因之一。
    _cut_rules = CUTTING_RULES
    if str(pace or "").lower() == "slow":
        _cut_rules = _cut_rules.replace(
            "10. 每镜头3-6秒（用户口径，3-8 秒已废）；",
            "10. 每镜头6-8秒（慢节奏档：每分钟 6-10 镜，宁少勿碎）；",
        )
        # 【#427】台词密集的场次：允许一镜两句台词（同一场景内衔接对话），
        # 写成两行（每行一条「角色（语气）：台词」）即被配音/字幕按两句处理。
        # 不写这条，LLM 会为每句台词各开一镜，18 镜/集根本装不进 60 秒。
        _cut_rules += (
            "\n16. 【慢节奏·一镜两句】同一场景里的连续对话可以并进一镜："
            "dialogue 写成两行（换行分隔），每行一条「角色（语气）：台词」，"
            "整镜时长按两句词的总字数算（3 字/秒 + 1 秒起拍）。"
            "两句由不同角色说出时，景别用中景（两人同框），不要用特写/近景；"
            "一镜最多两句，不许三句以上。\n"
        )
    asset_lines = (
        "【已确认角色资产（镜头 characters 只能引用以下名字或列入 new_characters）】\n" +
        ("\n".join(f"- {c['name']}: {c['look']}" for c in assets["characters"]) or "（无）") +
        "\n【已确认场景资产（scene 字段必须引用以下名字）】\n" +
        ("\n".join(f"- {s['name']}: {s['concept'][:80]}" for s in assets["scenes"]) or "（无）") +
        "\n【已确认道具资产（props 引用以下名字或列入 new_props）】\n" +
        ("\n".join(f"- {p['name']}" for p in assets["props"]) or "（无）")
    )
    schema = json.dumps({**SHOT_SCHEMA, "new_characters": CANDIDATE_SCHEMA["characters"],
                         "new_scenes": CANDIDATE_SCHEMA["scenes"],
                         "new_props": CANDIDATE_SCHEMA["props"]}, ensure_ascii=False)
    from . import shot_grammar as _gram
    system = (
        f"你是拥有20年资历的影视导演与分镜设计师，为短剧《{project_name}》拆解分镜。\n"
        # 【#333】视觉宪法：整集共用同一套色调/风格 token/画幅/镜头语言基线
        + (f"{constitution}\n\n" if constitution else "")
        # 【#332】导演思维：先定这场戏的意图，再让每一刀都有理由（why）
        + f"{director_thinking.BREAKDOWN_BLOCK}\n\n{director_thinking.CUT_BLOCK}\n\n"
        # 【#429j】运镜不得退化：固定≤40% / 同场景不连 3 镜同运镜 / 组合≤2 段
        f"{director_thinking.CAMERA_VARIETY_BLOCK}\n\n"
        f"{_cut_rules}\n\n{RHYTHM_RULES}\n\n{_gram.profile_text()}\n\n"
        f"{TRANSITION_GUIDE}\n\n{golden.tasks_guide()}\n"
        # 【2026-12-30 用户口径】台词字数/无台词镜 3 秒/动作具象/音效必填/正反打，
        # 见 services/director_vocab.py（四张《小说转分镜·导演级提示词》蒸馏）
        f"\n{director_vocab.rules_block()}\n"
        f"\n{golden.episode_beat_plan(90)}\n"
        "输出 JSON，结构严格遵守：\n" + schema +
        "\n要求：\n"
        "- characters/scene/props 只能引用资产清单中的名字；清单没有的新实体放入 new_*（同样格式）\n"
        # 【#387】P26 现场：拆解只回 name + description，下游 `_char_short` 拼不出外观，
        # 26 镜的 char_looks 实质为空，人物的脸和肤色跨镜漂移。槽位必须当场写满。
        # 【#419】槽位顺序按用户给的 5 张男主形象卡（见 look_library.FIGURE_SEQ）。
        "- **new_characters 的槽位必填（按下面这个顺序逐项写）**：\n"
        + _figure_slots_block() + "\n"
        "  identity / appearance / skin / face_detail / hair / clothing 六项一个都不能留空"
        "（英文短语，如 `22-year-old male, male-lead handsome` / `slender build, graceful neck, "
        "clean collarbone` / `pearl-white skin with a faint luminous sheen` / "
        "`soft oval face, straight dark-blue eyebrows, clear sea-blue peach-blossom eyes with watery "
        "iris texture, slender nose bridge, thin coral lips, refined jawline` / "
        "`mist-blue waist-length hair fading to silver at the tips, silky wet texture, loosely tied low`），"
        "headdress / makeup / aura / accessories / expression / pose / palette 按需填；"
        "只给 name + description 的角色下游会变成「没有长相的人」\n"
        # 【#426】随身物锚：附件步骤二要求"每个角色有一个一眼认得出的随身物件"，
        # 它比脸更抗机位变化（远/背身/侧脸时脸认不出，玉佩还认得出）。走
        # consistency_lib 的 `carry_accessory` 显式槽——`_char_short` 里 #420 已经把
        # 它排在服装之后必带。这里是拆解侧的唯一入口：不写，下游就没得带。
        "- **carry_accessory（随身物锚）**：每个主要角色必须给 1 件**穿过全剧都不换**的"
        "小物件（玉佩 / 断令牌 / 木簪 / 旧铜镜 / 指环 / 缠腕红绳），写成一句英文短语"
        "`a cracked jade pendant on a black cord`；不要写武器（那是 props），不要写"
        "“无”。同一场里两个角色不许用同一件，否则观众会认错人\n"
        # 【#420】三张一致性图的纪律（图 03 三段式 / 图 01 配饰识别点 / 图 04 一次只改一项）
        + _consistency_block() + "\n"
        "- new_props 只列核心叙事道具（推动剧情的信物/武器）与角色连接道具（与人物强绑定的随身物），"
        "并给 category=core/bond；货架、门窗等环境陈设一律不列（它们属于场景槽位 elements）\n"
        "- **带字的纸一律列进 props（硬性要求，2026-12-09 用户口径）**：名单 / 名册 / 车票 / 票据 / "
        "信件 / 合同 / 证件 / 报纸 / 告示 / 病历 / 账单 这类**纸面本身就是信息**的道具，"
        "哪怕全片只出现一次、只有一秒钟，也必须列进 props（category=core），"
        "并在 description 里写清纸上该有什么（谁的名字、哪一站、多少钱、什么日期），"
        "**同时把纸上真正要印的字填进 text_content**（3-5 行，姓名/站名/座位/时间），"
        "这是后面出图时程序直接画在纸上的那几行字，留空就会变成一张白纸或只写个标题；"
        "**不要**把它当成环境陈设省掉——省掉之后演员就成了空手做动作，画面里那张纸也会变成白纸\n"
        "- scene 字段填该镜头所在场景名；\n"
        "- **室内镜不许写降水（硬性要求，2026-12-10 用户口径）**：int_ext=内 的镜头"
        "（车厢内、房间、走廊、电梯、地下车库……），画面里**不能出现**雨丝 / 雨点 / 雨幕 / "
        "积水 / puddles / wet ground / soaked clothes / rain streaks 这类描述——"
        "模型会一丝不苟照着画，于是车厢里下起雨来。室外正在下雨、而本镜在室内时："
        "室内写「玻璃上有水痕／窗外雨声」，**不要**写雨落在人物身上、地上，也别写湿透（state 里的"
        "「湿透」指衣服状态，可以保留，但不要写「雨水顺着下巴滴」这类动态）；"
        "下雪、雷电、狂风同理，只在室外镜才写\n"
        "- **真实场景逻辑（硬性要求，2026-12-10 用户口径）**：每一镜落笔前先自问『这在现实里成立吗』——"
        "室内 / 车厢 / 电梯 / 地下车库不写降水、不写『露天』『头顶天光直射』；"
        "夜戏不写正午烈日、日戏不写月光；写『画面里只有一个人』之前先数一遍 characters 有几个人；"
        "单镜 3~6 秒。**宁可不写，也不要为了气氛编一个物理上不可能的画面**——"
        "这类矛盾落库前会被程序闸门直接改掉并记进体检报告，但改出来的句子通常不如一次写对\n"
        "- **一镜一事**：每一镜的 task 必须与其内容一致——只交代空间填 establish，只让观众看清证据/信物"
        "填 reveal 或 insert，关键台词后的听者脸填 reaction，一个完整动作回合填 action，换场专用镜填 transition；"
        "同一镜不允许同时承担两个以上叙事任务（多任务镜头是把构图、动作、情绪挤进一张图，是人物变脸与构图崩坏的第一来源）\n"
        "- **时间预算**：单镜 3~6 秒，镜数不设上下限；hook 与 cliffhanger 段镜头短而狠（3~4s），"
        "establish/insert 可给足 4~6s；整集不要前松后紧，也不要把 30 秒塞进一镜\n"
        "- **状态账本**：state 只写会延续到后续镜头的持久状态（流血/湿透/衣衫破损/跪地/手里一直攥着的东西），"
        "瞬时动作不写；同一场戏里状态变了（包扎了、换了衣服）要在该镜 state 里写明\n"
        "- **叙事链自检（硬性要求，2026-12-20 用户口径）**：写完一镜先自问两句——"
        "『上一镜结束在什么状态？这一镜从哪里接上？』『这一镜结束后，下一镜能接住什么？』"
        "同一场戏的镜头必须是一条连续的动作链：**上一镜的结尾姿势/手的位置/手里的东西，就是本镜的起点**，"
        "不许每镜重新站好、重新开场。具体做法：\n"
        "  ① 同一个连续动作不许在同场相邻镜里重复起手（'举起手'两镜各写一次 = 观众看到举了两次）；\n"
        "  ② 新道具/新人物第一次入画，必须有**上一镜的铺垫**（看见了、伸手去拿、画外传来声音），"
        "禁止凭空出现在画面中央；\n"
        "  ③ **characters 为空（空镜）时，subject_action 不许出现手/手指/手臂/握/抓/提/拖这类"
        "需要人才能做的动作**——空镜只写环境在动（沙尘浮动、火把跳动、水纹扩散）；"
        "要拍'手在挖土'就把挖土的人写进 characters，人和手一起出现；\n"
        "  ④ 同一场戏的转场用 match_cut 而不是 hard_cut：只有真的换时间/换空间/跳切才用 hard_cut；"
        "连续动作被切断会让观众觉得'跳片了'\n"
        # 【#428b】实测教训：光在 SHOT_SCHEMA 里加 screen_direction 键不够——
        # ep136 慢档重拆 9 个正片镜只填了 1 个。模型把 schema 里的值当"示例"，不点名就不写。
        # 所以必须在"要求"里像 carry_accessory 那样点名 + 给正例 + 给反例。
        "- **screen_direction 每镜必填（硬性要求，2027-01-01 用户口径）**：它写的是"
        "『本镜人物的眼睛朝画面哪一侧看』。**有人的镜头一个都不许空**——空着等于让模型自己猜，"
        "猜出来的常态是『直视镜头』，于是两个人明明在对话，画面却像各自对着观众讲话：\n"
        "  ① 一个人对着画外的另一个人说话 → facing_left / facing_right"
        "（对方在轴线哪一侧，他就看哪一侧；同一场里 A 看左、B 就必须看右）；\n"
        "  ② 两人同框对视 → both_face_each_other（左看右、右看左），"
        "**不要**写成单方向（双人镜写 facing_left 会被审计判缺陷）；\n"
        "  ③ 背身、走远、只给背影 → away；\n"
        "  ④ 同一场里同一角色朝哪边看必须前后一致；真要换边，必须在 axis_cross 写清由头；\n"
        "  ⑤ 空镜（characters 为空）不填\n"
        "- **beat 里的 hook 只许给本集最后一镜（硬性要求，2027-01-01）**：hook 是『留扣』，"
        "一集只有一个，必须落在集末那一镜；中间的加压写 escalation、翻盘写 turn、"
        "铺垫写 pressure。**中间镜用 hook 会把后面变成『加压之后又回铺垫』**，"
        "观众看到的就是原地打转（审计会逐场报 beat 回退）\n"
        "- subject_action/light/composition **一律用中文**（英文由后台统一转换，不需要你写）、"
        "客观具体、可视觉化，禁止抽象形容词（帅气/霸气）\n"
        "- subject_action 必须写到身体部位级（谁+身体部位+做什么+朝向），"
        "如 '她死死攥住钢笔，指节发白，眼睛盯住合同'；"
        "禁止整段氛围式描写；表情写微表情状态不写形容词\n"
        # 【#416 Q2 现场】s1 的 subject_action 写成了"禾禾的目光扫视着周围的工作组成员"——
        # "目光扫视"没有任何可拍的身体动作，首帧只能拍成"两人对看"，
        # 视觉质检随即判 content fail（卡写扫视一群组员、画面是两人对视）。
        # 内心活动不是镜头内容：要么写成身体动作，要么把心理活动挪到 beat。
        "- 禁止把内心活动写成 subject_action："
        "'目光/眼神扫视'→'转头看向…'、'打量着'→'上下看…'、'意识到/想起/暗自/心中…'"
        "一律改写成能拍到的身体动作（转头/低头/后退半步/抓紧某物），"
        "心理活动只写进 beat，不要写进 subject_action；"
        "'眼睛锁定/凝视/注视/盯住某人'这类视线镜也要落到身体动作上"
        "（写成'转头面向某人'或'与某人面对面站着'），否则两个人各看一边就判不符\n"
        "- 打斗/追逐镜头的 subject_action 必须写成可执行的动作分解："
        "谁用什么部位/武器打向谁哪里、对方如何格挡或受击（如 '他挥右拳砸向对方面门，"
        "对方抬起前臂格挡'）；"
        "禁止只写'激烈打斗/扭打在一起'这类不可执行的概括；每镜一个完整动作回合\n"
        "- **冲击点（打斗/碰撞镜必填）**：impact_at 写命中的那一瞬在本镜的第几秒"
        "（如 1.8），顿帧和冲击闪要对齐这一帧；非打斗镜填空串。"
        "不要在 subject_action 里写'画面剧烈震动''闪白''有冲击力'——"
        "这些帧间效果由后期程序做，写进提示词只会让模型每帧乱抖\n"
        "- **180 度轴线（硬性要求，2026-12-09 用户口径）**：一场戏里两个对位的人"
        "分居画面左右，**整场不变**——A 一直在左、B 一直在右，摄影机不跨过两人连线。"
        "越轴（同一个人从左边跳到右边）观众会瞬间迷失方位，是短剧里最伤观感的错误之一。"
        "具体做法：**每场第 1 镜**填 axis_left / axis_right（写角色名），"
        "其余镜头**留空**，程序会继承本场基线；正反打不是越轴——"
        "A 的过肩镜里 A 在左前景、B 在右，B 的过肩镜里 B 在右前景、A 在左，"
        "「谁在左」始终没变，变的只是谁在前景。"
        "真要越轴必须在 axis_cross 写具体由头（切进某人主观视角、两人关系在这一刻逆转、"
        "镜头进入另一个空间），写「为了更有张力」「换个角度」「避免单调」这类空话无效，"
        "程序会把你改回轴线位置\n"
        "- **光影连续性（硬性要求，2026-12-09 用户口径）**：同一场戏里"
        "**主光方向 + 色温 + 明暗反差是场景级常量**，整场不变。"
        "观众看不出镜头编号，只看得出'这屋里光是怎么来的'——"
        "上一镜光从左边斜切、下一镜光从右边来，等于告诉观众换了个地方。"
        "具体做法：**每场第 1 镜**填 light_baseline（一句话写死主光方向、色温、反差），"
        "其余镜头**留空**，程序继承本场基线；本镜自己的 light 只写这一镜特有的局部光源"
        "（闪电扫过车窗、手机屏幕从下方照亮脸、警灯红蓝交替），"
        "不要再自己重新指定主光方向。"
        "唯一允许换光的是**剧情给出的光源变化**（灯被关掉、走进另一间屋子、闪回），"
        "这种情况把新光源写进本镜 light，并在 atmosphere 里说明原因\n"
        "- **接触动力学（硬性要求，2026-12-09 用户口径）**：凡是画面里"
        "**有物体碰到物体**的镜（抓手腕、按住肩、坐下、跪地、落地、砸下、推门、拔刀），"
        "都要在 contact_kind 标类型、在 contact 写清**力的链条**："
        "谁施力 → 碰到哪个部位 → 力往哪去 → 受力方身体怎么跟着动。"
        "只写「他抓住她」不算写清，要写「他右手攥住她左腕，指节陷进皮肤，"
        "她小臂被拽向车窗、肩膀跟着转」。"
        "同时不准写「有重量感」「很有力」这类空话——那是结果不是描述。"
        "注意区分：**打击/撞击**（拳头、撞击、刀锋入体、急刹）走 impact_at，"
        "不写 contact；contact 只管抓握、承重、开合这三类接触\n"
        "- **镜头光晕（flare，不要写进 vfx_note）**：只写「强光源在哪、什么色」，"
        "如「车灯从画面左上直射镜头，冷白」；没有强光直射镜头就填空串。"
        "**禁止写「加光晕」「加 flare」「镜头里有光斑」**——光晕是镜片对强光的反应，"
        "由后期按你给的光源方位叠上去；写指令只会让模型把光斑画在物体表面，一眼假\n"
        "- 有特效的镜头必须填 vfx_type（none/slow_motion/time_freeze/glow/energy/"
        "explosion/lightning/rain/fog/petals/light_rays/wind/shatter/water/flashback）"
        "并在 vfx_note 写清楚：特效是什么+什么时机触发+环境如何反应"
        "（如 '金光在反击瞬间爆发，照亮地面'）；每镜特效不超过 2 种，堆特效画面必糊\n"
        "- shot_size 服从信息量原则：交代空间用远景/全景、对话用中景/近景、情绪转折用特写；"
        "camera_angle 服务于心理表达（仰拍=压迫/俯拍=弱势/平视=客观记录），禁止随机选；"
        "focal_length 按透视需要选（24mm/35mm 空间感、50mm 客观、85mm/135mm 人物压缩），没有把握就留空\n"
        "- dialogue 用中文台词原文；多句台词每行一句，格式「角色名（语气）：台词」，"
        "语气从【平静/低语/紧张/急促/愤怒/悲伤/惊喜/温柔/迟疑/兴奋/冷峻】中按剧情选一个，"
        "如「小安（低语）：欢迎光临」；旁白行不用前缀直接写；shot_size/camera 用中文\n"
        "- **动机性运镜（硬性要求，2026-12-09 用户口径）**：镜头动必须有画面里的由头——"
        "人物在移动（跟）、人物视线转移（摇过去看他看的东西）、关键道具或信息被揭示（推近）、"
        "巨响/喊声/光从画外来（甩或摇向声源）、开场交代空间（缓推或拉）。"
        "**动因必须写进 camera_motivation**。写不出由头就填「固定」——"
        "固定不丢人，为了好看乱推乱摇才毁片。"
        "「为了更有张力」「营造氛围」「电影感」「节奏感」「更有冲击力」这类空话不算动机，"
        "写了也会被降级成固定。禁止连续 3 个镜头使用相同的 camera_move+camera_speed 组合\n"
        "- camera_speed 由动机的急迫度决定，不是由「想要多酷」决定："
        "跟着人慢慢走=slow、被巨响惊动=fast 或 whip、信息揭示=slow、"
        "日常对话通常固定、真要动也只是极缓推。不要全片 slow，也不要全片 fast\n"
        "- **单镜时长 3~6 秒（2026-12-09 用户口径）**：镜数**不设上限也不设下限**，"
        "该拆几镜就拆几镜——戏多就多拆，戏少就少拆，不许为了凑数注水、也不许把两件事压进一镜省镜头。"
        "一个 90 秒的场正常就是 15~25 镜，别只出 6 镜。"
        "subject_action / composition / light 各 ≤ 20 个汉字；"
        "focal_length / vfx_note / state / posture / notes 没有把握就留空字符串，"
        "**不要为了填满字段写解释**；dialogue 只写台词行、不加注释。"
        "宁可某镜少写一个可选字段，也绝不能把 JSON 写断（写断=整次拆解作废，实测一次要跑 9 分钟）\n"
        "- **一镜一件事（2026-12-09 硬规则）**：一个镜头里只允许**一个**人物动作回合 + "
        "**一个**入场事件。不要把「车滑进站」和「司机持刀上车」写进同一句 subject_action。"
        # 【#420 Q2 现场】s7 卡片写"推眼镜，指着校舍方向"（两个微动作），首帧只能命中一个，
        # 质检看到"男子指向前方"就判 content fail；s6 同形态（握拳 + 身体颤抖）。
        # 单帧是一个瞬间，"甲、又乙"必有一个拍不到——第二个动作要么删，要么另起一镜。
        "**同一句里不许并列两个不同动作**（'推眼镜，指着校舍方向'/'握拳，身体颤抖'都算违例）："
        "一个动作只能是一件事，第二个动作请另起一镜（宁可多拆一镜，也不要把两个动作压进一张卡）"
        "本镜动作里真的出现（拿着/摊开/指着/看着/被用上）的道具，**必须**写进 props，"
        "否则下游拿不到道具参考图；没出现的道具一个都不要写\n"
        "- 只输出 JSON"
    )
    blocks = scene.get("blocks") or []
    chunks = _scene_chunks(blocks)
    merged = {"shots": [], "new_characters": [], "new_scenes": [], "new_props": []}
    seen = {"new_characters": set(), "new_scenes": set(), "new_props": set()}
    prev_tail = ""
    for i, chunk in enumerate(chunks):
        if on_chunk and len(chunks) > 1:
            on_chunk(i + 1, len(chunks))
        text = _blocks_text(scene, chunk) if len(chunks) > 1 else _scene_script_text(scene)
        head = ""
        if len(chunks) > 1:
            head = (f"【分段拆镜】本场景共 {len(chunks)} 段，这是第 {i + 1} 段，"
                    f"**只拆下面这段剧本**，只输出 3~6 镜（全场的镜数由各段累加，"
                    f"不要再按「一场 15~25 镜」凑数）；no 从 1 开始编号（程序会统一重排），"
                    f"段落边境的镜头不要重复别人的动作。\n")
            if prev_tail:
                head += f"【承接】上一段最后一镜：{prev_tail}\n"
        prompt = f"剧本场景：\n{text}\n\n{asset_lines}\n\n{head}请输出本段分镜 JSON。"
        # 分段后单次只需 3~6 镜：num_ctx 8192 / num_predict 3072 就够。
        # 原来 12288/6144 在 8GB 卡上 prefill+生成能把 600s 超时吃干净
        # （#193 实测第 6 段连 2048 预算都 600s 不返回）。
        try:
            data = await _chat_json(
                prompt, system, model=model, num_ctx=8192, num_predict=1536,
                retries=1,
                recover_hint=("上次输出在 JSON 中途被截断。请重新输出**完整闭合**的 JSON："
                              "每镜的 subject_action/composition/light 各压到 10 词以内，"
                              "只填必需字段（no/shot_size/camera/subject_action/characters/props/beat/dialogue），"
                              "其余字段一律留空字符串，务必写完最后的 }。"))
        except Exception as e:
            # 单段失败不能拖垮整集：记下来继续下一段，最后镜头数够就照常入库。
            print(f"[#193] 第 {i + 1}/{len(chunks)} 段拆解失败：{e}", flush=True)
            if len(chunks) == 1:
                raise
            # 【#417】`400 Bad Request` 是 ollama 侧的瞬时故障（8G 卡换档/显存不够时
            # 会连续几百毫秒内拒掉所有请求），P46 ep5/ep9 就是 20 段、14 段全挂。
            # 退避 4s 再问一次，成功就继续用，失败才把这一段记成失败。
            await asyncio.sleep(4)
            try:
                data = await _chat_json(
                    prompt, system, model=model, num_ctx=8192, num_predict=1536,
                    retries=0,
                    recover_hint=("上次输出在 JSON 中途被截断。请重新输出**完整闭合**的 JSON："
                                  "每镜的 subject_action/composition/light 各压到 10 词以内，"
                                  "只填必需字段（no/shot_size/camera/subject_action/characters/props/beat/dialogue），"
                                  "其余字段一律留空字符串，务必写完最后的 }。"))
                print(f"[#193] 第 {i + 1}/{len(chunks)} 段退避重试成功", flush=True)
            except Exception as e2:
                print(f"[#193] 第 {i + 1}/{len(chunks)} 段重试仍失败：{e2}", flush=True)
                merged.setdefault("_chunk_failed", []).append(i + 1)
                continue
        for k in ("shots", "new_characters", "new_scenes", "new_props"):
            if not isinstance(data.get(k), list):
                data[k] = []
        for sh in data["shots"]:
            if isinstance(sh, dict):
                merged["shots"].append(sh)
        for k in ("new_characters", "new_scenes", "new_props"):
            for it in data[k]:
                if not isinstance(it, dict):
                    continue
                nm = str(it.get("name") or "").strip()
                if not nm or nm in seen[k]:
                    continue
                seen[k].add(nm)
                merged[k].append(it)
        if data["shots"]:
            tail = data["shots"][-1]
            prev_tail = (f"{str(tail.get('shot_size') or '')}"
                         f"{str(tail.get('subject_action') or '')[:30]}")
    # 段号重排
    for j, sh in enumerate(merged["shots"], 1):
        sh["no"] = j
    # 【#417】整场全段失败时必须报错：原来这里 return 空 shots，上层照常落 0 镜并
    # 把任务标成 done（P46 ep5/ep9 就是这样静默归零的，界面上看不出任何异常）。
    if not merged["shots"] and merged.get("_chunk_failed"):
        raise RuntimeError(
            f"分段拆解整场无镜头：《{scene.get('name')}》"
            f"失败 {len(merged['_chunk_failed'])}/{len(chunks)} 段")
    return merged


_CAMERA_MOVE_EN2CN = {
    "fixed": "固定", "static": "固定", "push": "推", "push in": "推", "dolly in": "推",
    "pull": "拉", "pull back": "拉", "dolly out": "拉", "pan": "横摇", "pan left": "横摇",
    "pan right": "横摇", "tilt": "竖摇", "tilt up": "竖摇", "tilt_up": "竖摇",
    "tilt down": "竖摇", "tilt_down": "竖摇", "move": "移", "truck": "移",
    "tracking": "移", "follow": "跟", "tracking shot": "跟", "crane": "升降",
    "crane up": "升降", "orbit": "环绕", "handheld": "手持",
}


def _normalize_camera_values(shots: list[dict]) -> None:
    """运镜值域归一：LLM 偶发输出英文（fixed/push/follow…）映射回中文枚举，
    否则前端下拉与视频提示词的运镜映射双双失配。

    【#418】改走 `camera_library.resolve`：原来只认 10 个值，模型写「甩镜 / 跟拍 /
    环绕升空 / 希区柯克变焦 / POV」全被降级成「固定」——用户给的 30 种运镜在成片里
    一个都不会出现。现在先按别名表认（含图里被误写成「眼镜」的跟镜），认不出的才固定。
    """
    for s in shots:
        mv = str(s.get("camera_move") or "").strip()
        got = _cam_lib.resolve(mv)
        if got:
            s["camera_move"] = got
        elif mv:
            s["camera_move"] = "固定"
        # 【#429j】组合运镜副位同样归一；解决两件事：
        # ① 模型把副运镜写成英文/别名（pan/right push）也能认出来；
        # ② 副运镜与主运镜重复（写了"推"当副位）时清空——同一段运镜说两遍是噪音。
        m2 = str(s.get("camera_move2") or "").strip()
        if m2:
            g2 = _cam_lib.resolve(m2)
            if not g2 or g2 in ("固定", s["camera_move"]):
                s["camera_move2"] = ""
            else:
                s["camera_move2"] = g2
        sp = (s.get("camera_speed") or "").strip().lower()
        if sp not in ("slow", "normal", "fast", "whip"):
            s["camera_speed"] = "normal"


# 动机空话表：这些词堆在一起不构成"由头"。判据是"剥掉这些词之后还剩多少"，
# 而不是"有没有出现这些词"——「她被门响惊到，镜头跟着摇过去」里也有"惊"，
# 但那是有由头的，剥完还剩一串具体描述。
_MOTIVE_FLUFF = ("为了", "营造", "增强", "提升", "渲染", "烘托", "强调", "突出",
                 "张力", "氛围", "气氛", "电影感", "节奏感", "冲击力", "震撼",
                 "高级感", "好看", "情绪", "沉浸", "代入", "压迫感", "史诗感")


def _motivation_valid(text: str) -> bool:
    """动机是不是一个真正的"画面内由头"。"""
    t = (text or "").strip()
    if len(t) < 4:
        return False
    rest = t
    for w in _MOTIVE_FLUFF:
        rest = rest.replace(w, "")
    rest = re.sub(r"[，,。.、；;：:\s的得地了]", "", rest)
    return len(rest) >= 3


def _enforce_motivated_camera(shots: list[dict]) -> int:
    """把"没由头的运镜"降级成固定镜，返回降级了几镜。

    这是动机性运镜的执法环节：拆解指令只是"要求"，LLM 照样会为了"电影感"
    给一堆无动机推拉摇。程序这边不认动机就直接砍掉运动——固定镜最多是"平"，
    无由头的运动会让观众出戏，孰轻孰重很清楚。
    """
    dropped = 0
    for s in shots:
        mv = (s.get("camera_move") or "固定").strip()
        mot = (s.get("camera_motivation") or "").strip()
        if mv == "固定":
            s["camera_motivation"] = ""
            # 【#429j】主运镜被复位成固定时，副运镜也不能留着——否则会渲染出
            # "镜头不动，然后又摇了一下"这种自相矛盾的运镜段。
            s["camera_move2"] = ""
            continue
        if _motivation_valid(mot):
            continue
        s["camera_move"] = "固定"
        s["camera_move2"] = ""
        s["camera_dir"] = ""
        s["camera_speed"] = "normal"
        s["camera_motivation"] = ""
        s["framing_end"] = ""       # 固定镜没有落幅景别，留着会写出 "framed as 近景" 的空运镜
        dropped += 1
    return dropped


def _motive_anchor(s: dict) -> str:
    """给兜底运镜挑一个"本镜看得见的东西"当动机锚点。

    【#429j3】拆解模型对 `camera_motivation` 的填充率实测是 **0**
    （P48 ep1 26 镜全空：11 条非空文案逐字等于本文件兜底那四句）。
    也就是说整个运镜动机层一直由兜底逻辑代笔，而旧兜底只有 4 条固定句，
    26 镜里同一句重复 6 次——运镜审计报"理由模板填充"是对的，病根在这里。

    锚点优先级：台词里的动作点 > 人物+状态 > 画面里的人物 > 景别关系。
    只读已经填好的相邻字段，不编新内容。
    """
    dlg = _s(s.get("dialogue")).strip()
    if dlg:
        for sep in ("：", ":"):
            if sep in dlg:
                dlg = dlg.split(sep, 1)[1]
                break
        dlg = dlg.strip().strip("“”\"'「」 ").strip()
        if 2 <= len(dlg) <= 14:
            return f"「{dlg}」这句"
    who = []
    for c in (s.get("characters") or [])[:2]:
        n = c if isinstance(c, str) else _s((c or {}).get("name"))
        if n:
            who.append(n)
    st = _s(s.get("state")).strip()
    if who and st:
        # 括号而不是"的"：state 常是动宾短语（"攥着手机"/"扶住床栏"），
        # 写成"林越的攥着手机"读起来是病句，实测 P48 ep1 s2 就是这样。
        return f"{'、'.join(who)}（{st[:10]}）"
    if who:
        return "、".join(who)
    fs, fe = _s(s.get("framing_start")), _s(s.get("framing_end"))
    if fs and fe and fs != fe:
        return f"从{fs}到{fe}的这段空间关系"
    return _s(s.get("scene_name")).strip() or "这一处画面"


def _diversify_cameras(shots: list[dict]) -> None:
    """运镜兜底：只给"画面本身就有运动钩子"的镜头补运镜，并且连动机一起写。

    这一版把原来的"轮换 推/横摇/竖摇"删掉了。那套逻辑是为了满足"每场至少
    2 个移动镜"的指标，纯装饰性运动——正是 #172 要治的病：镜头动起来，但
    画面里没有任何东西在带动它，观众只会觉得"这机器在瞎晃"。

    现在只补三种有真实由头的：
    - 人物有位移 → 跟（跟着走）
    - 开场定场 → 缓推（从空间推进入人物）
    - 收场 → 拉（把人物留在环境里）
    - 信息揭示/情绪转折 → 缓推（揭盖子的时候给压力）
    其余一律留在固定。宁可整场安静，也不给无由头的运动。
    """
    n = len(shots)
    for i, s in enumerate(shots):
        mv = (s.get("camera_move") or "固定").strip()
        # 【#429j】只填了副运镜、主运镜留固定的镜头：副运镜就是本镜唯一的运动来源，
        # 直接提上来当主运镜，别再按 hook 补一个——一镜两个运动来源只会互相打架。
        _m2 = (s.get("camera_move2") or "").strip()
        if mv == "固定" and _m2:
            s["camera_move"] = _m2
            s["camera_move2"] = ""
            mv = _m2
        if mv != "固定":
            if _motivation_valid(s.get("camera_motivation") or ""):
                continue
            # 已经有运镜但没动机：交给 _enforce_motivated_camera 统一砍
            continue
        path = (s.get("character_path") or "").strip()
        if path:
            s.update(camera_move="跟", camera_dir="", camera_speed="normal",
                     camera_motivation=f"{_motive_anchor(s)}在画面里移动（{path[:16]}），镜头按同一速度跟着")
            continue
        if i == 0 and n >= 2:
            _fs = s.get("framing_start") or s.get("shot_size", "")
            _fe = _hook_end(_fs, "推")
            s.update(camera_move="推", camera_dir="in", camera_speed="slow",
                     camera_motivation=(f"开场先把{_s(s.get('scene_name')).strip() or '这场戏'}的空间立住，"
                                        f"再从{_fs}{('推到' + _fe) if _fe else '缓推'}带进人物"))
            s["framing_start"] = _fs
            # #323：落幅必须**更紧**才有"推"可言。旧版一律写死"近景"，
            # 于是特写开场的镜头被写成 "from close-up to medium close-up"——
            # 推近却落到更宽景别，观众看到"推上去又弹回来"（P17 s13/s16）。
            s["framing_end"] = _fe
            continue
        if i == n - 1 and n >= 3:
            _fs = s.get("framing_start") or s.get("shot_size", "")
            _fe = _hook_end(_fs, "拉")
            s.update(camera_move="拉", camera_dir="out", camera_speed="slow",
                     camera_motivation=(f"{_s(s.get('scene_name')).strip() or '这场戏'}这一段落定，"
                                        f"镜头从{_fs}拉开{('到' + _fe) if _fe else '收场'}，把人物留在环境里"))
            s["framing_start"] = _fs
            s["framing_end"] = _fe
            continue
        if (s.get("task") or "") == "reveal" or (s.get("beat") or "") in ("turn", "peak"):
            _fs = s.get("framing_start") or s.get("shot_size", "")
            _fe = _hook_end(_fs, "推")
            s.update(camera_move="推", camera_dir="in", camera_speed="slow",
                     camera_motivation=(f"{_motive_anchor(s)}是本镜的题眼，镜头从{_fs}压"
                                        f"{('到' + _fe) if _fe else '近'}，让观众看清这一下"))
            s["framing_start"] = _fs
            s["framing_end"] = _fe


def _hook_end(start_size: str, move: str) -> str:
    """给兜底运镜一个"物理上成立"的落幅景别（#323）。

    推：往紧走一档，已在特写就留空（原地微推，不写落幅）。
    拉：往宽走一档，已在远景就留空。
    """
    fs = (start_size or "中景").strip()
    if move == "推":
        nxt = director_pass._tighter(fs)
        return "" if nxt == fs or director_pass.size_idx(fs) >= director_pass.size_idx("特写") else nxt
    if move == "拉":
        nxt = director_pass._wider(fs)
        return "" if nxt == fs else nxt
    return ""


# 【#388】切镜理由兜底用的景别序（与 post_pipeline / director_pass 同一套）
_SIZE_RANK = {"远景": 0, "全景": 1, "中景": 2, "近景": 3, "特写": 4}


def _backfill_why(shots: list[dict]) -> int:
    """切镜理由兜底：小模型会把 why 整列省掉（P23、P27 都是 25/25 全空）。

    审计（#335/#332）拿 no_why 当"这刀只是好看"的判据，整列空掉之后报告就失去
    分辨力——分不清"导演没想清楚"和"模型忘了填"。这里用镜头表里**已经成立的事实**
    （开场 / 换景 / 景别收紧或放宽 / 拍点）写一条结构性理由，字数与格式跟 LLM 一致；
    真正的创作理由仍由 LLM 给，这里只保证空位不再污染审计。

    返回补了几镜，调用点写进 prop_notes 便于复核。
    """
    prev = None
    n = 0
    for s in shots:
        why = str(s.get("why") or s.get("cut_reason") or "").strip()
        if why:
            s["why"] = why
            prev = s
            continue
        beat = str(s.get("beat") or "")
        if prev is None:
            why = "开场交代空间"
        elif str(prev.get("scene_no") or "") != str(s.get("scene_no") or ""):
            why = "换景交代新空间"
        elif beat in ("turn", "peak"):
            why = "情绪转折加压"
        else:
            a = _SIZE_RANK.get(str(prev.get("shot_size") or "").strip(), 2)
            b = _SIZE_RANK.get(str(s.get("shot_size") or "").strip(), 2)
            if b > a:
                why = "同景贴近细节"
            elif b < a:
                why = "同景拉开留白"
            elif str(s.get("task") or "") == "reaction":
                why = "接反应镜头"
            else:
                why = "承接上一动作"
        s["why"] = why
        prev = s
        n += 1
    return n


def _validate_scene_result(data: dict, assets: dict) -> list[str]:
    """内容级校验：只检查提示词槽位完整性；未知实体由 _promote_unknown 自动晋升。"""
    problems = []
    for i, shot in enumerate(data.get("shots", [])):
        if not shot.get("subject_action"):
            problems.append(f"镜头{i + 1}缺 subject_action")
    return problems


# ---------- 180 度轴线（#174） ----------

# 越轴理由里的空话：剥完之后不剩具体信息，就判定"没由头"，强制归位轴线。
_AXIS_FLUFF = (
    "为了更有张力", "更有张力", "为了张力", "营造氛围", "营造紧张", "电影感",
    "节奏感", "冲击力", "更有冲击", "换個角度", "换个角度", "避免单调", "不单调",
    "更丰富", "更动感", "更有层次", "视觉上", "感觉",
)


def _axis_cross_valid(text: str) -> bool:
    """越轴是不是有具体由头。判据同 #172 的动机校验：剥掉空话后还剩多少东西。"""
    t = (text or "").strip()
    if len(t) < 4:
        return False
    rest = t
    for w in _AXIS_FLUFF:
        rest = rest.replace(w, "")
    rest = re.sub(r"[，,。.、；;：:\s的得地了是]", "", rest)
    return len(rest) >= 4


_SIDE_HINTS = [("左", "left"), ("右", "right")]


def _side_of(name: str, text: str) -> str:
    """在 blocking 这类自由文本里判断某个名字被放在哪一侧（左/右/''）。

    做法是"就近匹配"：找出所有方位词与名字的位置，取最近且在同一短句内的那个。
    "左侧男人、右侧女人"能分出谁在左谁在右；"陈默在过道中，神秘人在靠窗位置"
    （没有方位词）返回空——**不猜**。

    两个必须排除的假阳性（实测踩到）：
    - "陈默缓缓抬头看向右前方"里的"右"是**视线方向**不是位置，判据是方位词前一个字
      是"向/朝/往"就跳过；
    - 英文 "Chen on the left" 距离 12 个字符，中文阈值 10 会漏掉，所以按 token
      是否 ASCII 分开给阈值。
    """
    if not name or not text:
        return ""
    low = text.lower()
    _facing = "向朝往"
    for i in range(len(low)):
        if not low.startswith(name.lower(), i):
            continue
        best, best_d = "", 999
        for cn, en in _SIDE_HINTS:
            for token in (cn, en):
                limit = 18 if token.isascii() else 10
                start = 0
                while True:
                    j = low.find(token, start)
                    if j < 0:
                        break
                    start = j + len(token)
                    if not token.isascii() and j > 0 and low[j - 1] in _facing:
                        continue          # "看向右前方" = 视线方向，不是站位
                    d = abs(j - i)
                    if d < best_d and d <= limit:
                        best, best_d = cn, d
        if best:
            return best
    return ""


def _guess_axis(shots: list[dict]) -> tuple[str, str]:
    """在没有 LLM 给的 axis 时，给本场定一条轴线。

    两级：
    1. **优先读 blocking**：谁的旁边写着"左侧/right"，就用谁。这是最可靠的。
    2. blocking 里一个方位词都没有时（实测项目 6 ep1 的 15 镜全是这种情况），
       退回"出场最多的两个人"：次数最多的站左、次多的站右。

    第 2 级听起来很粗暴，但 180 度法则的要害**不是**"谁必须在左"，而是
    "谁必须一直在同一边"——观众靠跨镜的一致性建立方位，不靠某个方向的含义。
    所以只要全片统一，从哪边起都成立。

    红线：**纯单人场不造轴**（没有对位关系，造出来的"左"没有意义）；
    一镜只有一个人的场次里也不会凭空出现第二个名字。
    """
    for s in shots:
        bk = s.get("blocking") or ""
        names = s.get("characters") or []
        if len(names) < 2 or not bk:
            continue
        left = [n for n in names if _side_of(n, bk) == "左"]
        right = [n for n in names if _side_of(n, bk) == "右"]
        if len(left) == 1 and len(right) == 1 and left[0] != right[0]:
            return left[0], right[0]

    # 全场是否真的有过"同框"——没有同框就没有轴线可言
    if not any(len(s.get("characters") or []) >= 2 for s in shots):
        return "", ""
    count: dict[str, int] = {}
    first: dict[str, int] = {}
    for s in shots:
        for n in (s.get("characters") or []):
            count[n] = count.get(n, 0) + 1
            first.setdefault(n, s.get("idx") or 0)
    ranked = sorted(count, key=lambda n: (-count[n], first[n]))
    if len(ranked) < 2:
        return "", ""
    return ranked[0], ranked[1]


def _enforce_axis(shots: list[dict]) -> dict:
    """把 180 度轴线从"每镜各写一句"变成"每场一条基线，全镜服从"。

    这是本功能的执法环节。为什么要执法：拆镜模型每一镜独立生成，同一场里
    「谁在左」它每镜都可能写反，而这恰恰是观众唯一会立刻察觉的错误——
    人从画面左边跳到右边，方位感就崩了。程序这边按 scene_no 分组取本场基线，
    与之冲突的镜头一律改回基线；只有 axis_cross 写了具体由头才放行。

    返回 {"inherited": 继承了几镜, "fixed": 纠正了几镜, "crossed": 越轴放行几镜,
          "undecided": 几场没推出来（留空）}
    """
    stats = {"inherited": 0, "fixed": 0, "crossed": 0, "undecided": 0}
    by_scene: dict = {}
    for s in shots:
        # scene_no 缺失的路径（rebuild 从库里重建的字典）退回 scene_name 分组，
        # 用 None 当键会把整集塞成一场，轴线基线就全乱了。
        by_scene.setdefault(s.get("scene_no") or s.get("scene_name"), []).append(s)

    for _no, group in by_scene.items():
        base_l, base_r = "", ""
        for s in group:                       # 1) LLM 自己写的基线（通常在场次首镜）
            l, r = (s.get("axis_left") or "").strip(), (s.get("axis_right") or "").strip()
            if l and r and l != r:
                base_l, base_r = l, r
                break
        if not (base_l and base_r):           # 2) 退回 blocking 推断
            base_l, base_r = _guess_axis(group)

        for s in group:
            l = (s.get("axis_left") or "").strip()
            r = (s.get("axis_right") or "").strip()
            cross = (s.get("axis_cross") or "").strip()
            if not (base_l and base_r):
                # 本场轴线定不下来：不硬填，清掉空的越轴理由免得后面误用
                if not (l and r):
                    s["axis_left"] = s["axis_right"] = ""
                if not _axis_cross_valid(cross):
                    s["axis_cross"] = ""
                continue
            if l and r and l != r and (l, r) != (base_l, base_r):
                if _axis_cross_valid(cross):
                    s["_axis_crossed"] = True     # 有由头的越轴，放行
                    stats["crossed"] += 1
                    continue
                s["axis_left"], s["axis_right"] = base_l, base_r
                s["axis_cross"] = ""
                stats["fixed"] += 1
                continue
            # 守轴线（或本镜根本没写）：一律写成本场基线
            if (l, r) != (base_l, base_r):
                stats["inherited"] += 1
            s["axis_left"], s["axis_right"] = base_l, base_r
            if not _axis_cross_valid(cross):
                s["axis_cross"] = ""
        if not (base_l and base_r):
            stats["undecided"] += 1
    return stats


def _staging_seg(shot: dict, en_of) -> str:
    """轴线 → 一句英文站位约束，喂给首帧和 i2v。

    为什么必须写"who is on which side"这种笨话：Qwen/H3 都只吃一句英文，
    它不知道上一镜谁在左。把左右写成硬约束，是唯一能让跨镜方位对齐的办法。
    单人镜只写这个人自己占哪侧，不硬凑第二个人。

    【#294】纯物件特写（拆解层已落 "object only, no person in frame"）**不写站位**：
    站位句的主语是人名，而正向里同时写着"画内无人"——模型只会听更具体的那句，
    于是 s24「芯片悬浮」每次都多出一个人（P14 实测两版都是一张大脸 + 悬浮芯片）。
    """
    if shot.get("_obj_only"):
        return ""
    l = (shot.get("axis_left") or "").strip()
    r = (shot.get("axis_right") or "").strip()
    names = shot.get("characters") or []
    # 【#411】单人镜不写轴位：没有相对位置可言，写了 `X on frame left` 只会把主体
    # 推到画面一角、再为了留出右侧空间把画幅拉宽（P45 s2 近景被画成全身的直接原因之一）。
    if len(names) <= 1:
        # 【#428】不写轴位，但**视线**必须写：单人镜里有画外对手时，"他朝画面哪边看"
        # 就是"他在跟谁说话"。缺这句，模型默认画成直视镜头（像在对观众讲话）——
        # 这也是成片里"两个人各演一段"的机制来源之一。
        sd = (shot.get("screen_direction") or "").strip().lower()
        if "left" in sd and "right" not in sd:
            return ("looking toward frame left, the person he is talking to is off-frame "
                    "on the left, eyes level, not looking at the camera")
        if "right" in sd and "left" not in sd:
            return ("looking toward frame right, the person he is talking to is off-frame "
                    "on the right, eyes level, not looking at the camera")
        if sd in ("away", "back", "away_from_camera"):
            return "seen from behind, facing away from the camera, no eye contact with the camera"
        return ""
    if not (l and r):
        return ""
    _l = en_of(shot, "axis_left", l) or l
    _r = en_of(shot, "axis_right", r) or r
    if _axis_cross_valid(shot.get("axis_cross") or ""):
        # 越轴只在这一镜成立，下镜必须回到基线，所以这里要显式写出"回到另一侧"
        return (f"deliberate axis break for this shot only: {_l} on frame right, "
                f"{_r} on frame left, the next shot returns to the opposite side")
    if l in names and r in names:
        return (f"{_l} stays on frame left, {_r} stays on frame right, "
                f"camera holds one side of the 180-degree line")
    if l in names:
        return f"{_l} on frame left, camera holds the 180-degree line"
    if r in names:
        return f"{_r} on frame right, camera holds the 180-degree line"
    return ""


# ---------- 光影连续性（#175） ----------
# 主光方向分三对互斥轴：左右 / 顶底 / 逆正。只认这三对，因为它们决定阴影方向，
# 也就是观众唯一能"看见"的空间线索；"柔光/硬光"这类质感词不算方向，不参与判定。
_LIGHT_DIR_PAIRS = (
    (("左上", "左侧", "左边", "左前方", "左"), ("右上", "右侧", "右边", "右前方", "右")),
    (("顶光", "顶灯", "自上", "上方", "头顶"), ("底光", "自下", "下方", "地面反光")),
    (("逆光", "背光"), ("正面光", "面光", "正打")),
)
# 局域光源：这些是"剧情里真的亮了一下"的光，允许与主光方向不同，
# 硬把它归到基线方向反而会让闪电、手机屏光消失。
_LIGHT_LOCAL = ("闪电", "车灯", "车顶灯", "屏", "手机", "烛", "火", "霓虹", "手电",
                "警灯", "应急灯", "月光", "窗外", "台灯", "打火机", "血迹反光", "反光")


def _light_dir_set(text: str) -> set[int]:
    """这一句光描述命中了哪几条方向轴（返回轴序号集合，左/右都算命中同一条轴）。"""
    t = text or ""
    hit = set()
    for i, (a, b) in enumerate(_LIGHT_DIR_PAIRS):
        if any(k in t for k in a) or any(k in t for k in b):
            hit.add(i)
    return hit


def _light_side(text: str) -> dict[int, int]:
    """方向 → 具体是哪一侧（0=前者 左/顶/逆，1=后者 右/底/正）。冲突判定要用。"""
    t = text or ""
    out = {}
    for i, (a, b) in enumerate(_LIGHT_DIR_PAIRS):
        ha = any(k in t for k in a)
        hb = any(k in t for k in b)
        if ha != hb:
            out[i] = 0 if ha else 1
    return out


def _light_conflict(a: str, b: str) -> bool:
    """两条光描述的主光方向是否互斥（同一轴上指向相反两侧）。"""
    sa, sb = _light_side(a), _light_side(b)
    return any(k in sa and k in sb and sa[k] != sb[k] for k in sa)


def _light_accent(text: str) -> str:
    """取一段光描述里的局域光源短句（逗号段级），用于基线冲突时保留"剧情光源"。"""
    segs = [s.strip() for s in re.split(r"[，,；;]", text or "") if s.strip()]
    keep = [s for s in segs if any(k in s for k in _LIGHT_LOCAL)]
    return "，".join(keep[:2])


def _enforce_light(shots: list[dict]) -> dict:
    """把光影从"每镜各写一套"变成"每场一条基线，全镜服从"。

    为什么必须执法：拆镜模型每镜独立生成，同一场里光位每镜都可能换边。
    观众看不出镜号，只看得出"这屋里的光是从哪来的"——光从左边斜切，切一镜又从
    右边来，就等于告诉观众换了地方。i2v 还会把这个错误放大：首帧光位一变，
    整镜的阴影方向、色温、氛围全部换一套。

    规则：本镜 light 为空 → 直接继承基线；本镜只写了局部光源（闪电/手机屏/警灯）
但没提主光 → 基线打底 + 本镜局部光补在后面（**这一条最容易漏**：不补底的话
这一镜就只剩一团闪电，背景的主光整个丢了，Qwen 会把车厢重画一遍）；
与基线主光方向互斥 → 用基线替换，同样保留本镜的局域光源。
方向一致的镜头原样保留，不做多余改写。

    返回 {"inherited": n, "fixed": n, "ok": n, "no_base": 几场没基线}
    """
    stats = {"inherited": 0, "fixed": 0, "ok": 0, "no_base": 0}
    by_scene: dict = {}
    for s in shots:
        by_scene.setdefault(s.get("scene_no") or s.get("scene_name"), []).append(s)

    for _no, group in by_scene.items():
        base = ""
        for s in group:                                  # 1) LLM 写的场景基线
            b = (s.get("light_baseline") or "").strip()
            if b:
                base = b
                break
        if not base:                                     # 2) 退回本场首镜的 light
            for s in group:
                l = (s.get("light") or "").strip()
                if l:
                    base = l
                    break
        if not base:
            stats["no_base"] += 1
            continue

        for s in group:
            cur = (s.get("light") or "").strip()
            if not cur:
                s["light"] = base
                stats["inherited"] += 1
            elif _light_conflict(base, cur):
                accent = _light_accent(cur)
                s["light"] = f"{base}，{accent}" if accent and accent not in base else base
                stats["fixed"] += 1
            elif not (_light_dir_set(base) & _light_dir_set(cur)):
                # 本镜没提主光（只写了局部光源或纯质感词）：基线打底，本镜补在后面。
                # 不补底的话这一镜的 light 就只剩"闪电扫过"，主光整个丢掉，
                # Qwen 会把场景按自己的理解重画一遍——这正是光影断裂的来源。
                if cur not in base:
                    s["light"] = f"{base}，{cur}"
                    stats["topped"] = stats.get("topped", 0) + 1
                else:
                    stats["ok"] += 1
            else:
                stats["ok"] += 1
            s["light_baseline"] = base                   # 全镜回填，前端/重组装都看得到
            # image_slots 是在拆解流程更早的地方快照出来的，不回写的话执法结果
            # 进不了组装的 light 槽（落库读的也是 slot），等于白改
            if isinstance(s.get("image_slots"), dict):
                s["image_slots"]["light"] = s["light"]
    return stats


def _light_video_seg() -> str:
    """喂 i2v 的光影保持句（**只写"保持"，不描述光**）。

    这里有个容易踩反的地方：`light_grades.py` 早就确认过，视频提示词里塞调色词
    会让 H3 每帧重新"想"颜色，反而更闪。所以视频侧不能写"冷蓝月光从左上方来"
    这种**内容**，只能写"保持首帧的光"这种**约束**——约束不会触发重新设计，
    内容会。
    """
    return ("keep the exact lighting, exposure and color temperature of the first frame, "
            "no relight, no brightness flicker, shadows stay in the same direction")


# ---------- 接触动力学（#176） ----------
# 每种接触给一句"物理后果"的英文，接在接触描述后面。
# 为什么要加这一句：光写"他抓住她的手腕"，模型会画成"两只手贴在一起"——
# 没有力的痕迹。补一句后果（皮肤凹陷/身体被带走/重量压下去），
# 才是"接触动力学"和"接触"的区别。
_CONTACT_CONSEQ = {
    "grip": ("the grip deforms skin and cloth, the pulled body follows the force "
             "and its shoulders turn with it"),
    "weight": ("the body's weight lands on the surface, the support compresses and "
               "the whole posture sinks before settling"),
    "open": ("the pushed object swings on its hinge with momentum, then settles back"),
}


def _contact_seg(shot: dict, en_of) -> str:
    """接触 → 一句英文"力的链条"，喂首帧和 i2v。

    首帧尤其需要：i2v 只能从首帧里已经存在的接触关系往下演，
    首帧画成"两只手悬在一起"，后面 3 秒也补不回来。
    """
    kind = (shot.get("contact_kind") or "").strip().lower()
    desc = (shot.get("contact") or "").strip()
    # 【#295】空镜不许有接触物理。P14 s9 是「空镜·站台特写」（characters=[]），
    # 但 contact 字段还挂着「苏芮右手拇指与食指捏住纸条一角、从衣领内抽出递给周城」，
    # 首帧于是画出一只手 + 一层衣领，用户看到的是「空镜里凭空多了半个人、衣服像两层」。
    # 无人物的镜头没有任何接触可言，整段跳过。
    if not (shot.get("characters") or []):
        return ""
    if kind not in _CONTACT_CONSEQ:
        return ""
    en = (en_of(shot, "contact", desc) or desc) if desc else ""
    # 【#303 二次现场】P14 s5 重出后**依旧**是"一只手占满下半幅 + 前景多一只巨手"。
    # 查因：光把 contact 截到 14 词没用——"right thumb digs hard at badge edge"
    # 这半句本身就是一个手部微距指令，模型读到它就切微距，contact physics 的尾巴
    # （"the pushed object swings…"）再强化一次"物件是主体"。近景的景别承诺是
    # "人物上半身入画"，和手部微距天然冲突，正确做法是**近景不写接触微距**，
    # 只留一句中性的手部位置锚，把"手多大、在哪"说死，不给微距解读空间。
    _size = (shot.get("framing_start") or shot.get("shot_size") or "")
    if not any(k in _size for k in ("特写", "大特写")):
        # 中性手部锚也没用：只要有 "hands" 这个词，Qwen 就会在画面底部再补一只巨手
        #（S5 第三次重出实测：人物已经正确按腰以上入画，前景仍多出一只占半幅的手）。
        # 近景的接触信息本来就由动作句承担，这里直接不写。
        return ""
    tail = _CONTACT_CONSEQ[kind]
    if en:
        return f"contact physics: {en}, {tail}"
    return f"contact physics: {tail}"


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 【#323】手性锚（非特写镜）：近景/中景里手也是画面的一部分（s3 双手攥着兔子灯），
# 不写清哪只手、哪面朝镜头，模型每镜自己猜，跨镜就会出现"左右手与正反面翻转"。
_GRIP_ZH = re.compile(r"双手|两手|单手|手(握|攥|捧|托|拿|提|捏|抓|递|举|按|扶|合拢)")


def _hand_seg(shot: dict) -> str:
    """返回手性锚（无手部动作返回空）。特写交给 _part_shot_vars，不在这里重复。"""
    act = (shot.get("subject_action") or shot.get("action") or "").strip()
    if not act or not _GRIP_ZH.search(act):
        return ""
    if not (shot.get("characters") or []):
        return ""
    if "特写" in (shot.get("shot_size") or shot.get("framing_start") or ""):
        return ""     # 特写镜由部位特写分支独占手部描述，两处都写会互相打架
    if re.search(r"双手|两手", act):
        return ("handedness: both hands on the prop, the backs of both hands toward the "
                "camera, the left hand on the left of frame and the right hand on the "
                "right, thumbs on the outer edges, both wrists at the same height")
    return ("handedness: one hand only, the right hand, the back of the hand toward the "
            "camera, the thumb along the left edge of the frame")


async def _localize_prop_names(all_shots: list[dict], new_props: list[dict],
                               ref_counts: dict, assets: dict, db=None,
                               project_id: int | None = None) -> dict:
    """拆解出的道具名一律中文化，并对齐资产库里已有的中文名。

    【2026-12-08 现场】拆镜模型给的是英文 slug（system_list / bus_ticket），而资产库
    早被改成中文（乘客名单 / 公交票）。后果有三层：① 分镜卡上显示英文；② `_finalize_props`
    按名字比对库内道具，英文名一个都对不上，于是「库内道具」被当成库外幽灵道具，
    引用 1 次的直接删掉、引用 ≥2 次的又新建一个英文资产——分镜从此拿不到资产库的图，
    画风就整段跑偏；③ confirm-candidates 再翻译一次，同一个道具在库里出现两条。
    所以在 finalize 之前先统一：英→中，并把译文对齐到库内已有名字（互相包含即同一物）。
    """
    import asyncio as _aio
    from .design_board import cn_name

    hints: dict[str, str] = {}
    for p in new_props:
        n = (p.get("name") or "").strip()
        if n:
            hints[n] = str(p.get("description") or p.get("category") or "")[:80]
    cand: list[str] = []
    for sh in all_shots:
        for x in (sh.get("props") or []):
            if isinstance(x, str) and x.strip():
                cand.append(x.strip())
    cand += list(hints) + [k for k in ref_counts if k]
    uniq = [n for n in dict.fromkeys(cand) if n and not _CJK_RE.search(n)]
    if not uniq:
        return {}

    known = [(p.get("name") or "").strip() for p in (assets.get("props") or [])]

    # 库内道具的英文别名：`subject` 槽位 slug（blank system list with red pen circle →
    # _blank_system_list_with_red_pen_circle_）。只靠中文译名对齐并不可靠
    # （system_list 会译成"系统名单"，库里叫"乘客名单"），英文槽位才是同一个东西。
    aliases: dict[str, str] = {}
    if db is not None and project_id:
        try:
            from ..db import Prop
            for p in db.scalars(select(Prop).where(Prop.project_id == project_id)).all():
                sl = json.loads(p.prompt_json or "{}")
                blob = f" {sl.get('subject', '')} ".lower()
                aliases[p.name] = re.sub(r"[^a-z0-9]+", "_", blob)
        except Exception as e:
            print(f"[breakdown] prop alias build failed: {e}")

    def _match_known(n: str, cn: str) -> str:
        key = re.sub(r"[^a-z0-9]+", "_", f" {n} ".lower()).strip("_")
        # 只让**多词短语**（system_list / bus_ticket）走 subject 匹配。单词名（pen / knife）
        # 会撞进 subject 的修饰语里——"blank system list with red pen circle" 含 "pen"，
        # 实测把「钢笔」错判成「乘客名单」。单词名一律靠中文名对齐。
        if key and "_" in key:
            for k, slug in aliases.items():
                if f"_{key}_" in slug:
                    return k
        if _CJK_RE.search(cn or ""):
            for k in known:
                if not k or not _CJK_RE.search(k):
                    continue
                if k == cn or k in cn or cn in k:
                    return k
        return ""

    async def one(n: str):
        try:
            cn = (await cn_name(n, hints.get(n, ""))) or n
        except Exception:
            cn = n
        cn = cn.strip()
        hit = _match_known(n, cn)
        if hit:
            return n, hit
        return n, cn

    pairs = await _aio.gather(*[one(n) for n in uniq])
    mp = {a: b for a, b in pairs if b and b != a}
    if not mp:
        return {}

    for sh in all_shots:
        arr = sh.get("props") or []
        if not arr:
            continue
        out: list[str] = []
        for x in arr:
            y = mp.get(x, x) if isinstance(x, str) else x
            if y not in out:
                out.append(y)
        sh["props"] = out
    for p in new_props:
        n = (p.get("name") or "").strip()
        if n in mp:
            p["name"] = mp[n]
    # 同名合并计数（两个英文 slug 可能都译成同一个中文名）
    merged: dict[str, int] = {}
    for k, v in ref_counts.items():
        kk = mp.get((k or "").strip(), k)
        merged[kk] = merged.get(kk, 0) + v
    ref_counts.clear()
    ref_counts.update(merged)
    print(f"[breakdown] 道具名中文化 {len(mp)} 条：{mp}")
    return mp


# ---------- 【#388】道具时代闸 + 部件合并 ----------
# P26 现场（民国二十三年）：8 个道具里抽出「手机（全片出现 7 次）」，资产图里就这样画出
# 一台翻盖手机；「枪口」还被当成独立道具与「枪」并列，等于让模型造一支只有枪口的枪。
# 抽取只按词频排序，没有任何时代/整体性判定 —— 这不是模型的问题，是缺一道闸。

_ERA_ANCIENT_KW = ("仙侠", "玄幻", "古装", "武侠", "宫廷", "修真", "修仙", "古代", "三国",
                   "江湖", "神话", "山海", "聊斋", "先秦", "唐宋", "大明", "大清", "王朝")
_ERA_REPUBLIC_KW = ("民国", "年代", "抗战", "旧上海", "租界", "军阀", "知青")
# 古代/仙侠：电器、现代工业品、现代服装配饰一律不许当道具
_ERA_BLOCK_ANCIENT = (
    "手机", "智能手机", "电话", "平板", "电脑", "笔记本", "电视", "耳机", "充电", "数据线",
    "U盘", "存储卡", "自拍杆", "无人机", "相机", "照相", "摄像", "监控", "对讲机",
    "空调", "冰箱", "洗衣机", "微波炉", "电灯", "路灯", "电梯", "手电", "打火机",
    "汽车", "摩托", "自行车", "火车", "飞机", "塑料", "矿泉水", "易拉罐",
    "圆珠笔", "钢笔", "铅笔", "手表", "眼镜", "西装", "领带", "衬衫", "牛仔裤", "运动鞋",
    "二维码", "银行卡", "身份证", "发票",
)
# 民国/年代：可以有电话、相机、汽车，但不能有数字化/当代电子品
_ERA_BLOCK_REPUBLIC = (
    "手机", "智能手机", "平板", "电脑", "笔记本", "电视", "耳机", "充电", "数据线",
    "U盘", "存储卡", "自拍杆", "无人机", "二维码", "银行卡", "身份证",
    "空调", "微波炉", "矿泉水", "易拉罐", "圆珠笔",
)
# 部件后缀：命中且去掉后缀正好是已有道具名时，判为"某道具的一部分"，并回并
_PROP_PART_SUFFIX = ("口", "尖", "柄", "刃", "盖", "顶部", "底部", "边缘", "末端", "侧面")


def _era_of(project, ep) -> str:
    """判定本剧时代档：ancient / republic / modern（判不出就当 modern，不乱删）。"""
    g = str(getattr(project, "genre", "") or "")
    d = str(getattr(project, "description", "") or "")
    head = (getattr(ep, "script_text", "") or "")[:800]
    gd = g + " " + d
    if any(k in gd for k in _ERA_ANCIENT_KW):
        return "ancient"
    if any(k in gd for k in _ERA_REPUBLIC_KW):
        return "republic"
    # 题材没写时代时，只在剧本前 800 字里找强信号（避免一句回忆杀就误判全剧）
    if any(k in head for k in ("仙侠", "修仙", "剑气", "灵根", "宗门", "道长", "御剑")):
        return "ancient"
    if any(k in head for k in ("民国", "法租界", "巡捕", "军阀")):
        return "republic"
    return "modern"


def _prop_name_of(x) -> str:
    if isinstance(x, dict):
        return str(x.get("name") or "").strip()
    return str(getattr(x, "name", "") or x or "").strip()


def _set_shot_props(sh, names: list[str]) -> None:
    """把镜头的 props 写回（保留 dict 形态的条目结构）。"""
    old = sh.get("props") or []
    keep = [p for p in old if _prop_name_of(p) in names]
    sh["props"] = keep
    if isinstance(sh.get("props_json"), str):
        sh["props_json"] = json.dumps([_prop_name_of(p) for p in keep], ensure_ascii=False)


def _guard_prop_era(project, ep, assets, new_props: list[dict],
                    all_shots: list[dict], prop_notes: dict) -> list[str]:
    """道具时代闸：剔除与时代不符的道具，并把"部件"归并到本体。

    返回值是给人看的处置清单（`手机`、`枪口→枪` 这种），写进 prop_notes 供前端提示。
    """
    era = _era_of(project, ep)
    blocked = () if era == "modern" else (
        _ERA_BLOCK_REPUBLIC if era == "republic" else _ERA_BLOCK_ANCIENT)
    acted: list[str] = []
    keep: list[dict] = []
    for p in (new_props or []):
        nm = _prop_name_of(p)
        if not nm:
            continue
        hit = next((b for b in blocked if b and b in nm), "")
        if hit:
            acted.append(nm)
            continue
        keep.append(p)
    if blocked:
        for sh in all_shots:
            for p in (sh.get("props") or []):
                nm = _prop_name_of(p)
                if nm and any(b and b in nm for b in blocked):
                    _set_shot_props(sh, [_prop_name_of(x) for x in (sh.get("props") or [])
                                         if _prop_name_of(x) != nm])
    # 部件合并：`枪口` → 已有 `枪`
    base = {_prop_name_of(p) for p in (assets.get("props") or [])}
    base |= {_prop_name_of(p) for p in keep}
    base.discard("")
    final: list[dict] = []
    for p in keep:
        nm = _prop_name_of(p)
        merged = ""
        for suf in _PROP_PART_SUFFIX:
            if nm.endswith(suf) and len(nm) > len(suf) and nm[:-len(suf)] in base:
                merged = nm[:-len(suf)]
                break
        if not merged:
            final.append(p)
            continue
        acted.append(f"{nm}→{merged}")
        # 注意：这里要**就地改名**再写回，不能先算名字集合再按集合过滤——
        # `_set_shot_props` 按名字白名单过滤，而旧条目还叫「枪口」，会被整条滤掉，
        # 结果"把部件并回本体"变成"把本体也删了"（单测里 s.props 直接少了「枪」）。
        for sh in all_shots:
            items = []
            changed = False
            for x in (sh.get("props") or []):
                if _prop_name_of(x) == nm:
                    items.append(merged if isinstance(x, str) else dict(x, name=merged))
                    changed = True
                else:
                    items.append(x)
            if changed:
                sh["props"] = items
                if isinstance(sh.get("props_json"), str):
                    sh["props_json"] = json.dumps([_prop_name_of(p) for p in items],
                                                  ensure_ascii=False)
    if acted:
        new_props[:] = final
        prop_notes.setdefault("era_guard", []).extend(acted)
    return acted


def _finalize_props(all_shots: list[dict], assets: dict, new_props: list[dict],
                    ref_counts: dict, prop_notes: dict) -> list[str]:
    """全片口径的道具收尾（必须放在所有场景拆完之后，统一判定一次）。

    两个历史 bug 都出在这里：
    1. 原实现按**单个场景**统计引用次数，于是"每场出现 1 次、全片出现 3 次"的
       关键道具全部被当成环境陈设丢掉；现在改成全片累计。
    2. 被丢弃的库外道具名**没有从 props_json 里删掉**，分镜卡上就挂着一批
       资产库里根本不存在的幽灵道具（bus_seats / handrails / blood …），
       它们拿不到任何参考图，用户看到的就是"资产库的图在分镜里完全没用上"。
       现在一律从镜头里剔除，只保留库内道具与本片晋升的新道具。

    #182 补第三个口子：**带字的纸不该走"出现 ≥2 次"的门槛**。
    名单/车票/信件这类纸质道具全片往往只出现一次（拆开看只有那一个特写镜），
    但它恰恰是这一集的叙事证据——旧规则把它当环境陈设丢掉，镜头上就只剩
    演员空手做动作，或者纸上什么都没有。所以纸张文字类道具 cnt>=1 直接晋升，
    并且在 description 里点名"纸面必须写真实内容"，给后面补槽位的 LLM 一个硬提示。
    """
    known = {p.get("name", "") for p in assets.get("props", [])} | \
            {p.get("name", "") for p in new_props}
    known.discard("")
    # 【#327】同一件东西两个名字先归一：碎玉 / 断玉 / 半块断玉 是同一块玉，
    # 各按 1 次计数就会被逐个丢掉（P19 ep7 现场：全片主线道具"断玉"直接消失）。
    _renames = _merge_prop_name_variants(all_shots, ref_counts)
    if _renames:
        prop_notes.setdefault("prop_alias", []).extend(
            f"{k}→{v}" for k, v in sorted(_renames.items()))
    # 【#331】词表补登记：镜头里"真的出现、却被 LLM 漏在 props 字段外"的可搬实物，
    # 从这个词表捞回来。没有这一层，资产库里就只剩剧本台词点名的关键道具
    # （P18 全片只有青铜灯/罗盘），而画面上反复出现的铁锹、油灯、火把、白骨
    # 每出一镜都被底模重新发明一次形状，跨镜形象必然不一致。
    # 词表只收"一个人能拿起来放下摔碎"的东西，石门/石棺/石壁这类结构件不收。
    try:
        from . import prop_lexicon
        _lex = prop_lexicon.scan([json.dumps(sh, ensure_ascii=False) for sh in all_shots])
        for _n, _c in _lex.items():
            if _n in known or _n in ref_counts:
                continue
            ref_counts[_n] = _c
            prop_notes.setdefault("lexicon", []).append(f"{_n}({_c})")
        if _lex:
            print(f"[#331] 词表扫到 {len(_lex)} 件实物：" +
                  "、".join(f"{k}×{v}" for k, v in sorted(_lex.items(), key=lambda kv: -kv[1])),
                  flush=True)
    except Exception as e:
        print(f"[#331] 词表补登记失败（不影响拆解）：{e}", flush=True)
    promoted = []
    for name, cnt in sorted(ref_counts.items(), key=lambda kv: (-kv[1], kv[0])):
        if name in known:
            continue
        # 【#327】长在身上的特效（青纹/利爪）不是道具：不进库、不出图、不合成。
        if _is_body_vfx_prop(name):
            prop_notes.setdefault("body_vfx", []).append(f"{name}({cnt})")
            continue
        # 【#193】车窗玻璃 / 方向盘 / 隧道尽头红灯 这类"长在场景上"的东西不能被
        # "全片出现 ≥2 次"晋升成道具——它一旦成道具，资产库会多一张诡异的玻璃
        # 设计图，分镜还会把它当参考图注入（项目 9 的 s17/s18/s21 就是这样）。
        if _is_ambient_structure(name):
            prop_notes.setdefault("ambient_structure", []).append(
                f"{name}({cnt})")
            continue
        # 【#342】地面/空气里的物质（泥水/积水/血迹/烟雾/垃圾）不是道具：
        # 不可拿取的东西一旦成 core 道具，会白出一张设计板并作为参考图注入首帧。
        if _is_ambient_substance(name):
            prop_notes.setdefault("ambient_substance", []).append(f"{name}({cnt})")
            continue
        # 【#388-W】家具/陈设件（桌/椅/柜/沙发）属于场景置景，不是道具；被拿起来砸人
        # 的那种（抄起凳子）由 _held_in_action 放行。
        _furn = _is_ambient_furniture(name)
        _furn_act = _furn and _furniture_in_action(all_shots, name)
        if _furn and not _furn_act:
            prop_notes.setdefault("ambient_furniture", []).append(f"{name}({cnt})")
            continue
        # 【#388-W】手持镜里被攥/举/托的道具，只出现一次也是叙事道具（断玉只被掏出来一次，
        # 按"出现≥2次"的旧口径会连人带玉一起丢掉，镜头里就剩空手做动作）。
        # 家具另算一档：`_furniture_in_action` 放行的家具（抄起凳子砸人）用的动词是
        # "抄起/抡/砸/掀翻"，压根不在 `_HOLD_VERBS` 里 —— 上一步刚放行，这一步又因为
        # cnt<2 被丢掉（#388-W 实数据实测：凳子进了 skipped，镜头里只剩空手挥动）。
        if (cnt >= 2 or _is_text_paper_prop(name)
                or _held_in_action(all_shots, name) or _furn_act):
            # 【#355 冒烟实测（P22 港风歌曲）】原来 description 只有"全片出现 N 次"
            # 这句元数据，**一个外观字都没有**。后果：同一台「双卡收录机」在 s3 是银白
            # 卧式机、s11 变成绿黄机、s13 干脆画成电子秤形状的白盒；「卡带」「吉他背带」
            # 同样每镜换一次形。资产图与每镜提示词都从 description 取外观，描述为空
            # 等于把形状交给模型自由发明。所以晋升时必须把「长什么样」一起写进去：
            # 词表里有稳定外观就取词表，没有就显式要求按本项目年代/风格定一次并锁死。
            _ap = ""
            _cat = "core"
            try:
                from . import prop_lexicon as _plx
                _ap = _plx.appearance(name)
                _cat = _plx.category(name) or "core"
            except Exception:
                pass
            if _ap:
                desc = (f"{name}：{_ap}。剧本关键道具（全片出现 {cnt} 次），"
                        "形状/颜色/材质按此描述锁定，跨镜必须完全一致")
            elif cnt >= 2:
                desc = (f"{name}（剧本关键道具，全片出现 {cnt} 次）：外观按本项目年代与"
                        "风格设定，形状/颜色/材质一经定稿即锁定，跨镜必须完全一致")
            elif _held_in_action(all_shots, name):
                desc = (f"{name}（全片仅 {cnt} 次，但被人物手持/举起，按「手持即道具」晋升）："
                        "外观按本项目年代与风格设定，尺寸按实物比例锚、必须能被一只手拿住，"
                        "跨镜形状一致")
            else:
                desc = ("纸质文本道具（全片出现 1 次，按「带字纸」规则直接晋升）："
                        "牌面必须有真实内容——按本集剧本里的姓名 / 站名 / 金额 / 时间写，"
                        "text_content 槽位给出 3-5 行可读文字，禁止画成空白纸")
            new_props.append({"name": name, "description": desc, "category": _cat})
            known.add(name)
            promoted.append(name)
    drop = {n for n in ref_counts if n not in known}
    if drop:
        for sh in all_shots:
            props = [p for p in (sh.get("props") or []) if p not in drop]
            if len(props) != len(sh.get("props") or []):
                sh["props"] = props
        prop_notes.setdefault("skipped", []).extend(sorted(drop))
    return promoted


# 带字纸张识别（#182）：命中即"纸面必须有字"，不参与"出现≥2 次"的晋升门槛。
# 词表跟 text_prop.TEXT_PROP_WORDS 保持同源（那边管"出图时把字写上去"，
# 这边管"别在拆解阶段把它当环境陈设扔掉"），但这里只收**纸张/票券/证件**，
# 不收匾额碑刻这类固定物——那些属于场景槽位，不是能拿在手里的道具。
_TEXT_PAPER_WORDS = (
    "名单", "名录", "名册", "花名册", "清单", "表格", "登记表", "签到表",
    "座位表", "排班表", "值班表", "台账", "登记簿", "病历", "处方", "诊断书",
    "车票", "公交票", "门票", "机票", "船票", "火车票", "月票", "乘车证",
    "票据", "小票", "收据", "发票", "账单", "汇款单", "转账单",
    "通行证", "工作证", "学生证", "身份证", "出入证", "工牌", "胸牌", "名片",
    "信件", "书信", "信纸", "便签", "纸条", "字条", "手札", "遗嘱", "密令",
    "合同", "契约", "协议", "档案", "卷宗", "文件", "报告", "报纸", "剪报",
    "告示", "通知", "通告", "启事", "通缉令", "寻人", "地图", "舆图",
    "征召", "文书", "公文", "诏书", "圣旨", "符纸", "符箓",
    # 【#193】"折叠纸"这类连词表都没进的名字（subject 常写成 "folded paper"），
    # 名字里带"纸"就按带字纸处理：宁可多重一张，也不能让它出成白纸。
    "纸",
)
_TEXT_PAPER_EN = (
    "list", "roster", "manifest", "ledger", "register", "ticket", "receipt",
    "invoice", "bill", "form", "document", "contract", "letter", "note",
    "memo", "report", "newspaper", "clipping", "notice", "permit", "pass",
    "badge", "certificate", "map", "chart", "file", "dossier",
)


# 长在场景上、不可能是"拿在手里的道具"的东西（#193）：车窗玻璃 / 方向盘 /
# 隧道尽头红灯 被"全片出现 ≥2 次"自动晋升成 core 道具，会多出一张诡异设计图，
# 还会被当参考图注入首帧。它们属于场景槽位 elements，不是道具。
_AMBIENT_STRUCTURE_WORDS = (
    "车窗", "玻璃", "车门", "车头", "车尾", "后视镜", "方向盘", "座椅", "座位",
    "扶手", "雨刷", "轮胎", "轮毂", "车牌", "顶灯", "吊灯", "路灯", "街灯",
    "站牌", "招牌", "广告牌", "闸机", "门把", "窗框", "窗台", "护栏", "栏杆",
    "地板", "地面", "天花板", "墙壁", "墙面", "台阶", "地毯", "窗帘", "门槛",
    "电子屏", "显示屏", "大屏", "红灯", "绿灯", "信号灯", "指示灯",
)


def _is_ambient_structure(name: str) -> bool:
    n = (name or "").strip()
    return bool(n) and any(w in n for w in _AMBIENT_STRUCTURE_WORDS)


# 【#327】长在身上的特效不是道具。
# P19 ep7 现场：道具库里冒出「青纹」「青色利爪」两张 core 道具（各被引用 2 次），
# 它们是林晚手背青纹变的肢体特效，一旦成道具就会：①白出一张道具设计图；
# ②首帧合成按"道具参考图"把它贴成一个独立物体（爪贴在人身上）。
# 判据只认"明确是身体标记"的词，普通道具名不受影响。
_BODY_VFX_WORDS = ("青纹", "剑纹", "血纹", "魔纹", "纹路", "利爪", "鬼手", "鳞片", "骨刺", "触手")


def _is_body_vfx_prop(name: str) -> bool:
    n = (name or "").strip()
    return bool(n) and any(w in n for w in _BODY_VFX_WORDS)


# 【#342】环境物质不是道具。P21 ep9 现场：镜头里写了「泥水」，全片出现 2 次，
# 于是被晋升成 core 道具候选 —— 如果用户全选确认，资产库会多出一张「泥水设计板」，
# 首帧还会把它当道具参考图注入（一摊泥水当信物摆）。
# 判据：不可拿取、无边界、属于地面/空气/天气的物质。它们属于场景槽位 elements。
_AMBIENT_SUBSTANCE_WORDS = (
    "泥水", "积水", "雨水", "水洼", "水渍", "血迹", "血泊", "血污", "油污",
    "灰尘", "尘土", "烟尘", "烟雾", "雾气", "薄雾", "蒸汽", "水汽", "灰烬",
    "垃圾", "碎玻璃", "纸屑", "落叶", "污渍", "霉斑", "锈迹", "裂痕",
)
_AMBIENT_SUBSTANCE_EN = ("muddy water", "puddle", "rainwater", "blood pool", "stain",
                         "dust cloud", "mist", "steam", "ash", "trash", "debris")


def _is_ambient_substance(name: str) -> bool:
    n = (name or "").strip()
    if not n:
        return False
    nl = n.lower()
    return (any(w in n for w in _AMBIENT_SUBSTANCE_WORDS)
            or any(w in nl for w in _AMBIENT_SUBSTANCE_EN))


# 【#388-W P27 现场】家具/陈设件不是道具。拆解 LLM 把"审讯室的桌子"写进 props，
# 全片出现 ≥2 次 → 直接晋升成 core 道具，资产库白出一张桌子设计板，首帧还会
# 把这张桌子当参考图贴进每一镜（桌子开始"跟着人走"）。
# 判据：家具是场景置景的一部分，属于场景槽位；只有当镜头里把它拿/举/砸（_held_in_action
# 命中）时才算道具——"抄起凳子砸人"那根凳子确实是叙事道具。
# 只收明确的家具体，不收"案"这类会和案件/档案撞的字。
_FURNITURE_WORDS = ("桌子", "书桌", "餐桌", "办公桌", "课桌", "案几", "条案", "供桌",
                    "椅子", "凳子", "长凳", "沙发", "茶几", "架子床", "罗汉床", "行军床",
                    "柜子", "书柜", "衣柜", "鞋柜", "文件柜", "橱柜", "书架", "博古架",
                    "屏风", "梳妆台",
                    # 单字兜底：「审讯桌」「靠背椅」这类带定语的名字也要命中
                    "桌", "椅", "凳", "柜")
_FURNITURE_EN = ("table", "chair", "stool", "sofa", "couch", "cabinet", "bookshelf", "wardrobe")


def _is_ambient_furniture(name: str) -> bool:
    n = (name or "").strip()
    if not n:
        return False
    if any(w in n for w in _FURNITURE_WORDS):
        return True
    nl = n.lower()
    return any(w in nl for w in _FURNITURE_EN)


# 家具只有当被"抄起来当武器/搬动"时才算叙事道具；"手按在桌上""坐在椅子上"都不算。
# 用 `_HOLD_VERBS` 里宽泛的"按在"会误放行整屋家具，所以家具另用一套硬动词。
_FURNITURE_ACTION_VERBS = ("抄起", "举起", "抡", "砸", "掀翻", "掀开", "摔", "推倒", "扛", "搬")


def _furniture_in_action(all_shots: list[dict], name: str) -> bool:
    n = (name or "").strip()
    if not n:
        return False
    for sh in all_shots or []:
        blob = json.dumps(sh, ensure_ascii=False)
        if n not in blob:
            continue
        for seg in blob.split("。"):
            if n in seg and any(v in seg for v in _FURNITURE_ACTION_VERBS):
                return True
    return False


# 手持动词：道具在这句里被"拿/托/举"，哪怕全片只出现一次也是叙事道具，不能当陈设丢掉
_HOLD_VERBS = ("掏", "托", "递", "举", "捧", "攥", "拎", "拿", "捏", "抓", "扯", "甩", "握", "按在")

# 同物异名的修饰字："碎玉 / 断玉 / 半块断玉" 去掉修饰都是"玉"
_PROP_MODIFIERS = ("破碎的", "半块的", "断裂的", "染血的", "沾血的", "破碎", "半块",
                   "断裂", "染血", "碎", "断", "破", "旧", "残")


def _prop_core(name: str) -> str:
    n = (name or "").strip()
    for m in _PROP_MODIFIERS:
        if n.startswith(m) and len(n) > len(m):
            return n[len(m):]
    return n


def _merge_prop_name_variants(all_shots: list[dict], ref_counts: dict) -> dict:
    """同一件道具的多个叫法先合并计数，再谈晋升（只合"短名同核"，避免误合长名）。"""
    groups: dict = {}
    for n in list(ref_counts):
        if len(n) <= 4:
            groups.setdefault(_prop_core(n), []).append(n)
    renames: dict = {}
    for core, names in groups.items():
        if len(names) < 2:
            continue
        keep = max(names, key=lambda n: (ref_counts.get(n, 0), len(n)))
        for n in names:
            if n == keep:
                continue
            renames[n] = keep
            ref_counts[keep] = ref_counts.get(keep, 0) + ref_counts.pop(n, 0)
    if renames:
        for sh in all_shots:
            props, new = sh.get("props") or [], []
            for p in props:
                p2 = renames.get(p, p)
                if p2 not in new:
                    new.append(p2)
            sh["props"] = new
    return renames


def _held_in_action(all_shots: list[dict], name: str) -> bool:
    import re as _re
    for sh in all_shots or []:
        act = str(sh.get("action") or "")
        if not act or name not in act:
            continue
        for m in _re.finditer(re.escape(name), act):
            head = act[max(0, m.start() - 6):m.start()]
            if any(v in head for v in _HOLD_VERBS):
                return True
    return False


# 【#403 Q2 水墨冒烟现场】"纸"这个兜底词把**纸艺造型物**也吞了：
# 本剧关键道具是「剪纸」「剪好的窗花」，命中兜底后按"带字纸"处理 —— 要求 text_content
# 给 3-5 行可读文字，出图就会在一朵窗花上写满伪汉字，道具卡还会被当成"纸质文本道具"。
# 判据：这些是"剪纸/纸扎/折纸"这类**用纸做的造型**，纸上不该有字；带字的是文书类。
_NOT_TEXT_PAPER_WORDS = (
    "剪纸", "窗花", "纸人", "纸马", "纸钱", "纸扎", "纸灯", "纸伞", "纸花",
    "折纸", "纸鹤", "纸船", "纸飞机", "纸片人", "纸雕", "纸牌", "纸风车",
    "paper cut", "paper-cut", "papercut", "origami", "paper lantern",
)


def _is_text_paper_prop(name: str) -> bool:
    """这个道具名是不是"带字的纸"（名单/车票/信/合同…）。

    判据故意只用**名字**：拆解阶段这个名字就是镜头里被引用的那个词，
    description 还没补全，拿槽位去判会跟 text_prop.looks_textual 重复且更松。
    英文名按整词匹配（strip 掉复数 s），避免 "list" 命中 "playlist of …" 这类。
    """
    n = (name or "").strip()
    if not n:
        return False
    nl = n.lower()
    # 【#403】纸艺造型物优先排除：窗花上不能写字，纸人不该有台词牌
    if any(w in n for w in _NOT_TEXT_PAPER_WORDS) or \
            any(w in nl for w in _NOT_TEXT_PAPER_WORDS):
        return False
    if any(w in n for w in _TEXT_PAPER_WORDS):
        return True
    if any("a" <= ch.lower() <= "z" for ch in n):
        import re as _re
        words = {w.rstrip("s") for w in _re.findall(r"[a-z]+", nl)}
        return bool(words & {w.rstrip("s") for w in _TEXT_PAPER_EN})
    return False


# ============================================================
# 2026-12-09 #167 拆解层「一镜一事」硬闸
# ------------------------------------------------------------
# `_breakdown_scene` 的 system prompt 里"同一镜不允许同时承担两个以上叙事任务"
# 已经写了一整年，LLM 仍然稳定违反。项目 6 s10（全景·黑车滑入）就是标本：
#   action = "black car slides silently into bus, driver enters with bloody knife"
#   props  = ["乘客名单"]
# 两件事挤一镜 → 模型只能各画一半：车画了、人画了、**纸被摆在半空**。
# 名单在这句动作里根本没出现，也没人持有它。
# 这一层不靠提示词，落库前用代码判两条：
#   ① 道具不在本镜动作/构图文本里 → 从本镜剔除（"背景凭空加元素"的根治位）；
#   ② 同镜出现 ≥2 个"入场事件" → 只留第一个，其余删掉并记进 prop_notes（可追溯）。
# 裁剪只针对入场/离场动词，不碰普通动作从句（"grips the pen, knuckles white,
# eyes fixed on the contract" 这种三从句描写是合法的，不能被误伤）。
# ============================================================

_ENTRANCE_RE = re.compile(
    r"\b(enters?|entering|arrives?|arriving|shows?\s+up|leaves?|exits?)\b"
    r"|\b(walks?|steps?|comes?|slides?|drives?|bursts?|appears?|fades?|moves?)\b"
    r"[^,.;]{0,20}?\b(in|into|inside|out|through|forward|toward|towards)\b", re.I)
# 注意别把 approaches/advances 算入场："walks forward with knife, approaches man"
# 是同一主体的动作延续，算成两个事件会把一镜切成两镜（实测误裁）。

# 道具英文同义词：分镜动作句里常说 blade / dagger，而资产里叫 knife。
# 不认这层同义，s11「a blade presses against his throat」会把「染血匕首」剔掉。
_EN_PROP_SYN = {
    "knife": ("blade", "dagger"),
    "pen": ("ballpoint", "fountain pen"),
    "list": ("roster", "manifest", "ledger"),
    "ticket": ("pass", "fare"),
    "sheet": ("page", "folio"),
    "mirror": ("rearview",),
}

# 中文角色名 ←→ 英文动作句里的代称（英文 action 不会写中文名）
# 【P47·2026-12-31】这个表原来也叫 `_ROLE_EN`，与 8400 行那版「职业名→英文称谓」
# 同名。Python 里后定义覆盖前定义，运行时 `_chars_in_text` 拿到的是**后一版**
# （值从 tuple 变成 str）：`"司机" → "driver"` 被当序列迭代成 d/r/i/v/e/r 六个单字母，
# `"陈默"` 直接查不到。表现为"动作句里的英文代称认不出本镜角色"，静默退化。
# 改名 `_ROLE_ALIAS` 并让两处用途各自独立。
_ROLE_ALIAS = {
    "司机": ("driver",),
    "陈默": ("chen mo", "chen", "the man"),
    "乘客": ("passenger",),
    "神秘人": ("ghostly figure", "figure", "stranger", "silhouette"),
    "林默": ("lin mo", "lin"),
    "林跃": ("lin yue", "yue"),
    "林秋": ("lin qiu", "qiu"),
}

# 坑（2026-12-09 实测）：真实拆解出的 subject_action 是**中文**，
# 只写英文正则在真机上一条也命中不了（s5「黑色轿车无声滑入车厢，神秘人手持
# 染血匕首走向陈默」两个事件照样同镜）。这里补中文入场/离场动词。
_ENTRANCE_ZH = ("走进", "走入", "步入", "踏入", "迈入", "进入", "进来", "滑入",
                "驶入", "冲进", "闯进", "闯入", "冲入", "现身",
                "出现", "登场", "走来", "走近", "靠近", "逼近", "走向",
                "扑向", "直逼", "冲到", "跨进", "跨出",
                "走出", "出去", "离开", "退场", "上车", "下车")

# 道具中文名里的"类别字"→ 中文动作句里可能出现的同义表达。
# 例：道具「乘客名单」的动作句写"手握着钢笔在纸上快速书写"——
# 字面上没有"名单"三个字，但"纸/书写"足以说明这张纸在本镜里。
_ZH_PROP_HINTS = (
    ("名单", ("名单", "纸", "单子", "表格", "名册", "写着", "书写", "写下", "写", "念", "读", "翻")),
    ("票", ("票", "纸", "车票", "打孔", "撕", "攥着票")),
    ("纸", ("纸", "纸张", "纸面", "纸片")),
    ("刀", ("刀", "匕首", "刀刃", "刀身")),
    ("笔", ("笔", "钢笔", "笔尖", "书写", "写下", "写")),
    ("镜", ("镜", "后视镜", "镜面", "倒影")),
)

_PAPER_WORDS = ("paper", "sheet", "list", "roster", "manifest", "document",
                "report", "ticket", "slip", "memo", "form", "contract",
                "letter", "page", "card", "notice")
_ZH_PAPER_WORDS = ("纸", "名单", "单子", "表格", "名册", "车票", "票", "文件",
                   "报告", "信", "卡", "书写", "写下", "写着", "念", "读", "翻")

# 动作句里"人拿起了道具"的通用动词（中英）。命中即视为道具确实在本镜画面里。
_HOLD_RE = re.compile(
    r"(hold|holds|holding|held|grip|grips|gripping|clutch|clutching|hand|hands|"
    r"carry|carrying|read|reads|reading|unfold|unfolds|unfolding|raise|raises|"
    r"raise it|wave|waves|press|presses|trace|traces|scrutinize|scan|scans|"
    r"拿|握|攥|捏|递|翻|摊|举|读|按|夹|插|别)", re.I)


def _prop_visual_words(name: str, prop_pool: dict) -> list[str]:
    """道具名 → 用于动作文本匹配的关键词（**只取物体本体词**）。

    坑（2026-12-09 实测）：最初把 `base_prompt` 整段拆词，结果道具里出现
    `bus` / `night` 这类场景词 —— s10 的动作句写着 "black car slides into bus"，
    于是「乘客名单」被判成"在动作里出现过"，硬闸整条失效（名单照样被摆到半空）。
    现在只从 subject/details/material 取，并且只取**名词短语的最后一个词**
    （`blank system list with red pen circle` → `list`，`bloody knife` → `knife`）。
    """
    words: list[str] = []
    if name:
        words.append(name)
    row = prop_pool.get(name)
    raw = ""
    if row is not None:
        try:
            slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
            raw = " ".join(str(slots.get(k) or "") for k in
                           ("subject", "details", "material"))
        except Exception:
            raw = ""
    head = re.split(r"[;,]", raw)[0]
    head = re.split(r"\b(?:with|in|on|at|for|to|from|holding|attached)\b", head)[0]
    toks = [w for w in re.findall(r"[A-Za-z]{3,}", head.lower())]
    stop = {"blank", "plain", "white", "red", "black", "blue", "grey", "gray",
            "dark", "light", "small", "large", "big", "old", "new", "used",
            "torn", "crumpled", "stained", "bloody", "the", "and", "paper",
            "system", "simple", "thin", "thinly", "folded", "stack", "piece"}
    body = [w for w in toks if w not in stop]
    if body:
        words.append(body[-1])          # 名词短语尾词 = 物体本体
        if len(body) >= 2:
            words.append(" ".join(body[-2:]))
    return [w for w in words if w]


def _prop_zh_words(name: str) -> list[str]:
    """道具中文名 → 中文动作句里的同义关键词（中文匹配用）。"""
    zh = [name] if name else []
    for key, syns in _ZH_PROP_HINTS:
        if key in (name or ""):
            zh.extend(syns)
    seen, out = set(), []
    for w in zh:
        if w and w not in seen:
            seen.add(w)
            out.append(w)
    return out


def _prop_hit(name: str, text: str, prop_pool: dict) -> bool:
    """本镜动作文本里是否真的出现了该道具（中文优先，英文兜底）。"""
    if not name or not text:
        return False
    if str(name) in text:
        return True
    for w in _prop_zh_words(str(name)):
        if w and w in text:
            return True
    low = text.lower()
    for w in _prop_visual_words(str(name), prop_pool):
        # 必须词边界：子串匹配时 pen 会命中 "door bursts open"（open 里就有 pen）
        for cand in (w.lower(),) + tuple(_EN_PROP_SYN.get(w.lower(), ())):
            if len(cand) >= 3 and re.search(rf"\b{re.escape(cand)}\b", low):
                return True
    return False


def _chars_in_text(seg: str, char_pool: list[str]) -> list[str]:
    """从动作句里认出角色：中文名直接匹配，英文代称走 `_ROLE_ALIAS`。"""
    out = []
    low = seg.lower()
    for nm in char_pool:
        if nm and nm in seg:
            out.append(nm)
            continue
        for alias in _ROLE_ALIAS.get(nm, ()):
            if re.search(rf"\b{re.escape(alias)}\b", low):
                out.append(nm)
                break
    return out


def _get_act(sh: dict) -> str:
    """取本镜动作句。

    坑（2026-12-09 实测）：拆解中间结构里动作句落在 **`action`** 键上
    （`_breakdown_scene` 组装时 `"action": _s(shot.get("subject_action"))`），
    顶层根本没有 `subject_action`。阶段 1 一开始只读后者，`act` 恒为空字符串，
    「多事件裁剪」在真机上一次都没触发过（离线测试用例手写了 subject_action，
    所以测试全绿、真机空转）。
    """
    return str(sh.get("action") or sh.get("subject_action") or "")


def _set_act(sh: dict, val: str) -> None:
    sh["action"] = val
    sh["subject_action"] = val


def _shot_action_text(sh: dict) -> str:
    """本镜的"动作文本"：拆解中间结构里主体动作叫 `action`，落库后才改名
    `subject_action`。两个都必须读——只读 `subject_action` 时这里恒为空，
    道具全被判成"不在动作里"（2026-12-09 实测：10 镜 props 被清一空）。

    被"一镜一事"裁过的镜头（`_beat_cut`）只认裁剪后的动作句：blocking /
    state 里还留着被裁掉的旧事件（"手持染血匕首走向陈默"），读进来会让
    道具校验把匕首又挂回只剩"轿车滑入"的空镜上。
    """
    if sh.get("_beat_cut"):
        return _get_act(sh).lower()
    return " ".join(str(sh.get(k) or "") for k in
                    ("action", "subject_action", "blocking", "beat",
                     "dialogue", "state")).lower()


def _prop_hit_strict(name: str, text: str, prop_pool: dict) -> bool:
    """补漏用的严格命中：道具中文名整体 / 英文本体词（词边界）。

    为什么补漏不能用宽松词表：`公交票` 的类别词里有「纸」，`后视镜` 有「镜」，
    "在纸上书写"会把车票补进来、"抵住镜面"会把后视镜补进来——全是错的。
    也不用中文 2-gram：`公交票` 的「公交」会撞上"公交车"。
    """
    if not name or not text:
        return False
    nm = str(name)
    if nm in text:
        return True
    # #278：道具名常带形容词前缀（`泛黄照片` / `过期牛奶`），动作句里只会写本体词。
    # 不剥前缀的话这类道具永远补不进 props（P12 s2–s4 照片因此从图里消失），
    # 而带前缀的英文槽位词在中文动作句里也匹配不到。
    core = _zh_core(nm)
    if core and core != nm and len(core) >= 2 and core in text:
        return True
    low = text.lower()
    for w in _prop_visual_words(nm, prop_pool):
        for cand in (w.lower(),) + tuple(_EN_PROP_SYN.get(w.lower(), ())):
            if len(cand) >= 3 and re.search(rf"\b{re.escape(cand)}\b", low):
                return True
    return False


def _entrance_count(text: str) -> int:
    """文本里的入场/离场事件数（中文按长词优先吃掉，避免"走向"被"走"重复计）。"""
    if not text:
        return 0
    n = len(_ENTRANCE_RE.findall(text))
    t = text
    for w in sorted(_ENTRANCE_ZH, key=len, reverse=True):
        if w in t:
            n += t.count(w)
            t = t.replace(w, "　")
    return n


def _spawn_shot(base: dict, seg: str, char_pool: list[str]) -> dict:
    """把"被裁掉的第二个事件"补成一个独立镜头。

    只裁不补会把剧情丢掉（"轿车滑入 + 神秘人持刀走向"裁完只剩空镜，持刀爆点没了），
    所以裁下来的那一段直接升格成下一镜：中景、固定机位、承接同场景同光影。
    """
    new = dict(base)
    new["subject_action"] = seg
    new["action"] = seg
    new["shot_size"] = "中景"
    new["framing_start"] = "中景"
    new["framing_end"] = "中景"
    new["camera_move"] = "固定"
    new["camera"] = "固定"
    new["blocking"] = ""
    new["character_path"] = ""
    new["end_action"] = ""
    new["props"] = []
    new["dialogue"] = ""
    new["sfx"] = ""
    try:
        new["duration"] = max(2.0, round(float(base.get("duration") or 4) / 2, 1))
    except Exception:
        new["duration"] = 3.0
    new["needs_end_frame"] = False
    new["transition_in"] = "承接"
    slots = dict(base.get("image_slots") or {})
    slots.update({"subject_action": seg, "shot_size": "中景", "framing_end": "中景"})
    new["image_slots"] = slots
    # 只保留在这段里真出现的角色，识别不出来就留原镜第一人
    chars = _chars_in_text(seg, char_pool)
    if not chars:
        chars = [c for c in (base.get("characters") or []) if c][:1]
    new["characters"] = chars
    new["_split_from"] = True
    return new


def _clamp_durations(all_shots: list[dict], prop_notes: dict) -> None:
    """单镜时长钳到 3~6 秒（用户 2026-12-09 口径）。

    为什么需要：`_spawn_shot` 生成的承接镜按"时长减半"处理，12s 以上的镜头
    会掉到 2s 甚至 1s；LLM 偶尔也直接写 2。硬钳比事后手改可靠。
    """
    fixed = []
    for sh in all_shots:
        try:
            d = int(round(float(sh.get("duration") or 4)))
        except Exception:
            d = 4
        nd = max(3, min(6, d))
        if nd != d:
            fixed.append({"idx": sh.get("idx"), "from": d, "to": nd})
            sh["duration"] = nd
    if fixed:
        prop_notes.setdefault("duration_clamped", []).extend(
            f's{ x["idx"]}: {x["from"]}s→{x["to"]}s' for x in fixed)


def _nonhuman_name(name: str) -> bool:
    """【#355】名字本身就是器物 → 绝不当角色。

    剧本里「△……收录机发出咔哒声」这种写法，拆解会把「收录机」抽进 characters，
    而道具候选里写的是「双卡收录机」——名字对不上，旧的"在道具候选里"判据就漏过去，
    结果候选角色表里多一台家电：按人物设计图渲染出一台机器、白占一个配音音色，
    首帧还会给它做脸锁。这里用器物词尾兜底（人不会被叫「机/柜/簿/伞」）。
    """
    nm = str(name or "").strip()
    if len(nm) < 2:
        return False
    return nm.endswith(_NONHUMAN_TAILS)


# 器物/载体词尾。宁可漏判也不要误杀真人名（真人名极少以这些字收尾）。
_NONHUMAN_TAILS = (
    "机", "器", "柜", "桌", "椅", "凳", "门", "窗", "灯", "车", "伞", "箱", "盒",
    "簿", "册", "本", "纸", "照片", "相片", "票", "钟", "表", "镜", "刀", "枪",
    "绳", "带", "袋", "瓶", "杯", "碟", "盘", "带子", "磁带", "卡带", "耳机", "唱片",
)


def _sync_cast_from_action(all_shots: list[dict], assets: dict) -> list[str]:
    """动作里点名、`characters` 却漏登的**片内角色**，补回本镜演员表。

    【#355 P22 s9 现场】剧本 3-1 场「阿珊终于抬起头…她看着阿俊，嘴唇微张又闭上」，
    拆解只把阿珊登记进 `characters`，动作句里却写着"看着阿俊"。单人构图画不出
    "看着另一个人"——出图是一帧阿珊对着空气张嘴，QC 判内容不符，
    视频层也会把这一镜演成独角戏。

    判据只认**片内已登记的角色名**（不会凭空造人），每镜补到 2 人为止：
    三人以上同框在 i2v 里必然糊成"并排站着不动"，那不是这一层要解决的事。
    纯空镜（characters 本来就空）不动——那是道具特写，补人反而把纸片拍成人像。
    """
    cast: list[str] = []
    for c in (assets.get("characters") or []):
        n = (c.get("name") if isinstance(c, dict) else getattr(c, "name", "")) or ""
        n = str(n).strip()
        if n and not _nonhuman_name(n):
            cast.append(n)
    if len(cast) < 2:
        return []
    out: list[str] = []
    for sh in all_shots:
        chars = [str(c).strip() for c in (sh.get("characters") or []) if str(c).strip()]
        if not chars or len(chars) >= 2:
            continue
        blob = " ".join(str(sh.get(k) or "") for k in
                        ("action", "blocking", "trigger", "end_action", "subject_action"))
        if not blob.strip():
            continue
        missing = [n for n in cast if n not in chars
                   and (n in blob or n.replace("阿", "A ") in blob)]
        if not missing:
            continue
        for n in missing:
            if len(chars) >= 2:
                break
            chars.append(n)
            out.append(f"s{sh.get('idx')}·{n}")
        sh["characters"] = chars
    return out


def _demote_props_from_cast(all_shots: list[dict], assets: dict,
                            new_chars: list[dict], new_props: list[dict],
                            prop_notes: dict) -> list[str]:
    """镜头把道具写进 characters 时，把演员表里那条挪回 props。

    2026-12-10 冒烟 P9 实测：剧本「特写：撕下的纸上写着林晚死于三年前车祸」被拆成
    `characters=["死亡登记簿"]`、`props=[]`。连锁后果有三层，每一层都会毁掉这一镜：
      ① 候选里多一个"叫道具名的角色"→ 按人物设计图渲染，会画出一个穿衣服的登记簿；
      ② 首帧把登记簿当角色做脸锁 / IPAdapter → 本该是纸张特写的镜头里出一个人；
      ③ props 反而是空的 → 纸上没有字，用户看到一张空白纸。
    判据只用"道具侧证据"（已在道具候选 / 已在资产库 / 命中带字纸词表），
    不靠名字长短猜——"系统""名单"这类两字道具名同样要能认出来。
    """
    prop_names: set[str] = set()
    for p in (new_props or []):
        n = str((p or {}).get("name") or "").strip()
        if n:
            prop_names.add(n)
    for p in (assets.get("props") or []):
        n = (p.get("name") if isinstance(p, dict) else getattr(p, "name", "")) or ""
        n = str(n).strip()
        if n:
            prop_names.add(n)
    if not prop_names:
        return []

    moved: list[str] = []
    for sh in all_shots:
        chars = [c for c in (sh.get("characters") or []) if str(c).strip()]
        if not chars:
            continue
        keep, add = [], []
        for c in chars:
            nm = str(c).strip()
            if nm in prop_names or _nonhuman_name(nm):
                # 名字对不上资产库道具时（剧本「收录机」 vs 道具候选「双卡收录机」），
                # 用器物词尾兜底判非人：P22 实测「收录机」被列成角色，
                # 会按人物设计图渲染出一台"穿衣服的收录机"，还白占一个配音音色。
                add.append(nm)
            else:
                keep.append(c)
        if not add:
            continue
        sh["characters"] = keep
        props = [p for p in (sh.get("props") or []) if str(p).strip()]
        for nm in add:
            if nm not in props:
                props.append(nm)
        sh["props"] = props
        # 体位表里的同名条目要一起清，否则后面会给"登记簿"补一个 sit/stand
        try:
            ps = sh.get("posture")
            if isinstance(ps, dict):
                for nm in add:
                    ps.pop(nm, None)
                sh["posture"] = ps
        except Exception:
            pass
        tag = f"s{sh.get('no', sh.get('idx', '?'))}"
        moved.extend(f"{tag}·{nm}" for nm in add)

    if moved:
        drop = {m.split("·", 1)[1] for m in moved}
        new_chars[:] = [c for c in new_chars
                        if str((c or {}).get("name") or "").strip() not in drop]
        prop_notes.setdefault("cast_prop_demoted", []).extend(moved)
    return moved


def _tidy_shot_text(all_shots: list[dict], assets: dict, prop_notes: dict) -> list[str]:
    """【#391】拆解产出的三道收口清理：台词归属 / 景别前缀 / 复读语病。

    来自 P30（黏土定格）首轮拆解的三个真实现场：
    1. **台词挂错人**：s15 的 `characters=['小满']`，动作却是
       「嘴部微张吐出台词，老陈:(绝望/后退) 滚出去！别碰我的宝贝！」——说话人是老陈，
       角色卡却挂着小满。这种镜会先被"多人同框"逻辑按一个演员来构图，再让那张脸说别人的台词，
       表演与口型全错。判据：`名字:(情绪) 台词` 的说话人必须在 cast 里；若动作正文里
       除了台词之外没再提到原来那个角色，cast 直接换成说话人。
    2. **景别前缀混进动作句**：「近景老陈死死盯着光」——景别是镜头卡字段，写进动作句会被
       翻译成 `medium close-up, close-up Lao Chen stares...`，同一句话里两个景别，模型按第一个走。
    3. **复读 + 截断**：s22 动作句是
       「……雨丝持续斜落，衣角与发丝被风扯动，画面不，雨丝持续斜落，衣角与发丝被风扯动，画面不」
       —— LLM 输出被截断后重启，尾巴重复了两遍且停在一个不完整的"画面不"上。
       判据：连续重复的子句（≥2 段）只留一份；结尾短于 6 字且没有句末标点的残句整段删掉。
    """
    pool: set[str] = set()
    try:
        for c in assets.get("characters", []) or []:
            nm = c.get("name") if isinstance(c, dict) else getattr(c, "name", "")
            if nm:
                pool.add(str(nm))
    except Exception:
        pool = set()
    for sh in all_shots:
        pool.update(str(x) for x in (sh.get("characters") or []) if x)

    _size_re = re.compile(r"^(?:大远景|远景|全景|中全景|中景|中近景|近景|特写|大特写|微距)"
                          r"\s*[，,：:]?\s*")
    _dlg_re = re.compile(r"([\u4e00-\u9fa5]{2,4})\s*[:：]\s*[（(][^）)]{0,14}[）)]\s*")
    _tail_ok = ("。", "！", "？", "…", "!", "?", "”")

    notes: list[str] = []
    for sh in all_shots:
        act = _get_act(sh)
        if not act.strip():
            continue
        tag = f"s{sh.get('no', sh.get('idx', '?'))}"
        new = act

        # ① 景别前缀
        stripped = _size_re.sub("", new, count=1)
        if stripped and stripped != new and len(stripped) >= 6:
            notes.append(f"{tag}·去景别前缀「{new[: len(new) - len(stripped)]}」")
            new = stripped

        # ② 复读 + 截断
        segs = [x.strip() for x in re.split(r"[，,]", new) if x.strip()]
        dup_cut = False
        for k in range(len(segs) // 2, 0, -1):
            if segs[-k:] == segs[-2 * k:-k]:
                segs = segs[:-k]
                dup_cut = True
                notes.append(f"{tag}·去重复尾巴")
                break
        # 残句只在两种签名下删：①同一句刚被去重（截断重启的典型形态）；
        # ②尾巴停在一个纯虚词上（「画面不」「以及」「将」）。
        # 不能一律按"短且无句末标点"删——「后退半步」这种合法短句会被误杀（已实测踩过）。
        if segs and len(segs[-1].rstrip("。！？…!?.”")) <= 5 \
                and segs[-1][-1] not in _tail_ok \
                and (dup_cut or segs[-1][-1] in "不的而以及将在把与和就都"):
            notes.append(f"{tag}·删残句「{segs[-1]}」")
            segs = segs[:-1]
        if segs:
            new = "，".join(segs)

        # ③ 台词归属
        speakers = [s for s in _dlg_re.findall(new) if s in pool]
        if speakers:
            cast = [str(c) for c in (sh.get("characters") or []) if str(c).strip()]
            body = _dlg_re.sub("", new)
            body = re.sub(r"[“”\"「」][^”\"」]{0,80}[”\"」]", "", body)
            others = [c for c in cast if c not in speakers and c in body]
            if others:
                final = list(dict.fromkeys(cast + speakers))
            else:
                final = list(dict.fromkeys(speakers + [c for c in cast if c in body]))
            if final and final != cast:
                notes.append(f"{tag}·台词归属 {cast}→{final}")
                sh["characters"] = final

        if new != act:
            _set_act(sh, new)
    if notes:
        prop_notes.setdefault("dialogue_or_text_fixed", []).extend(notes)
    return notes


def _enforce_one_beat(all_shots: list[dict], assets: dict,
                      new_props: list[dict], prop_notes: dict) -> None:
    prop_pool = {}
    try:
        for p in assets.get("props", []) or []:
            nm = p.get("name") if isinstance(p, dict) else getattr(p, "name", "")
            if nm:
                prop_pool[nm] = p if not isinstance(p, dict) else _MiniRow(p)
    except Exception:
        prop_pool = {}
    # 本次新晋升的道具必须一起进池子（2026-12-10 冒烟 P9 实测）：
    # 池子只装资产库旧道具时，"死亡登记簿"这种本集才晋升的道具在 _prop_hit 里
    # 永远查不到，连"纸/票据"的纸类兜底也走不到（_is_paper_prop 依赖池子里的行），
    # 结果 3 处引用被全部剔成空数组，镜头卡上纸就凭空消失了。
    for p in (new_props or []):
        nm = str((p or {}).get("name") or "").strip()
        if nm and nm not in prop_pool:
            prop_pool[nm] = _MiniRow(p)
    char_pool: list[str] = []
    try:
        for c in assets.get("characters", []) or []:
            nm = c.get("name") if isinstance(c, dict) else getattr(c, "name", "")
            if nm:
                char_pool.append(str(nm))
    except Exception:
        char_pool = []
    dropped_props: list[str] = []
    trimmed: list[str] = []
    spawned: list[str] = []
    refilled: list[str] = []
    duplicated: list[str] = []

    # ---- 阶段 1：裁事件（同镜 ≥2 个入场/离场 → 只留第一个，其余收集待补镜）
    inserts: list[tuple[int, list[str]]] = []
    for i, sh in enumerate(all_shots):
        tag = f"s{sh.get('no', sh.get('idx', '?'))}"
        act = _get_act(sh)
        if not act or _entrance_count(act) < 2:
            continue
        parts = [p.strip() for p in re.split(r"[，,。；;]+", act) if p.strip()]
        # 从**第一个入场事件段之后**全部切走：中间夹着的修饰短语（"walking
        # directly towards chen mo"）跟着后一段走，否则留在前镜会变成病句
        # （实测 s9 裁完剩 "a black car slides into the bus，walking towards chen mo"）
        cut_at = None
        for idx, seg in enumerate(parts):
            if _entrance_count(seg) >= 1:
                cut_at = idx + 1
                break
        if cut_at is None or cut_at >= len(parts):
            continue
        kept, spill = parts[:cut_at], parts[cut_at:]
        if kept:
            _set_act(sh, "，".join(kept))
        if spill:
            # 清掉"and / then"这类连接词开头，否则新镜头动作句是 "and a figure steps out…"
            spill = [re.sub(r"^(and|then|but|随后|然后|接着)\s+", "", s, flags=re.I)
                     for s in spill]
            spill = [s for s in spill if s]
            if not spill:
                continue
            spill_act = "，".join(spill)
            trimmed.append(f"{tag}·{spill_act}")
            sh["_beat_cut"] = True
            inserts.append((i, [spill_act]))

    # ---- 阶段 2：倒序插入承接镜（倒着插，前面的下标不会被顶偏）
    for i, segs in reversed(inserts):
        base = all_shots[i]
        for k, seg in enumerate(segs):
            all_shots.insert(i + 1 + k, _spawn_shot(base, seg, char_pool))
            spawned.append(f"s{i + 1}→{seg}")

    # ---- 阶段 2a：完全重复的镜头去重
    # 实测 task 690 出现 s10/s12 与 s11/s13 两组逐字相同的 subject_action，
    # 13 镜里有 4 镜是复制品，等于白占时长与渲染预算。
    seen_act: dict[str, int] = {}
    dup_idx: list[int] = []
    for i, sh in enumerate(all_shots):
        key = re.sub(r"\s+", " ", _get_act(sh).strip().lower())
        if not key:
            continue
        if key in seen_act:
            dup_idx.append(i)
            duplicated.append(f"s{i + 1}·{key[:40]}")
        else:
            seen_act[key] = i
    for i in reversed(dup_idx):
        all_shots.pop(i)

    # ---- 阶段 2b：镜号重排（插镜后必须连续；persist_shots 按 idx 落库/继承）
    for i, sh in enumerate(all_shots):
        sh["idx"] = i + 1
        sh["no"] = i + 1

    # ---- 阶段 3：道具双向对齐
    # 剔除：挂在镜上但动作里没有（纸被凭空摆进半空的主因）
    # 补漏：动作里明确写了但 props 没列（插出来的承接镜、以及模型漏给的道具）
    for sh in all_shots:
        tag = f"s{sh.get('no', sh.get('idx', '?'))}"
        text = _shot_action_text(sh)
        props = [p for p in (sh.get("props") or []) if str(p).strip()]
        if not text.strip():
            continue
        keep = []
        for p in props:
            hit = _prop_hit(str(p), text, prop_pool)
            if not hit:
                # 纸类道具允许被"纸/表格/票据"这类通用词（中英）代指
                if _is_paper_prop(p, prop_pool) and (
                        any(a in text for a in _ZH_PAPER_WORDS)
                        or any(re.search(rf"\b{a}\b", text) for a in _PAPER_WORDS)):
                    hit = True
            if hit:
                keep.append(p)
            else:
                dropped_props.append(f"{tag}·{p}")
        for name in prop_pool:
            if name in keep:
                continue
            if _prop_hit_strict(str(name), text, prop_pool):
                keep.append(name)
                refilled.append(f"{tag}·{name}")
        if keep != props:
            sh["props"] = keep

    # ---- 阶段 4：结果记账
    if dropped_props:
        prop_notes.setdefault("prop_not_in_action", []).extend(dropped_props)
    if trimmed:
        prop_notes.setdefault("multi_event_trimmed", []).extend(trimmed)
    if spawned:
        prop_notes.setdefault("multi_event_spawned", []).extend(spawned)
    if refilled:
        prop_notes.setdefault("prop_refilled", []).extend(refilled)
    if duplicated:
        prop_notes.setdefault("duplicate_shot_removed", []).extend(duplicated)


# ---------- #278 手持道具空间分离：一镜只许一件"在手里" ----------
# 现场（P12 第 3 轮）：s2–s4 剧本写「手指伸向照片」，s5 起改成「手机屏幕亮起」，
# s22–s24 手里又举回一张照片——成片里 s6–s16 那 11 镜的「手机」全被画成
# 「举着一张货架照片」。模型只学会了一件事：「这个人手上有一张纸」，于是每镜都贴。
# 加负向词（#275）已实测无效，所以从镜头卡上消除歧义：一镜最多一件近身手持物，
# 多出来的写死放在平面上；上一镜的手持物不是本镜这件时，明说「已放下」。
_HANDHELD_HINTS = (
    "手机", "电话", "平板", "相机", "照相机", "摄像", "照片", "相片", "相框", "纸条",
    "便签", "信", "信封", "名单", "登记簿", "文件", "票", "卡", "钱包", "钥匙",
    "刀", "匕首", "枪", "杯", "瓶", "牛奶", "伞", "书", "本子", "笔记本", "对讲机",
    "录音笔", "遥控", "药瓶", "剪刀", "手电",
)
_HAND_VERBS = ("拿", "握", "攥", "举", "捂", "抓", "按", "递", "托", "捏", "抱", "提", "夹")
_SURFACE_WORDS = ("货架", "货箱", "柜台", "收银台", "台面", "桌面", "脚边", "地上")
_PAPERISH_CORE = ("照片", "相片", "纸", "图纸", "名单", "信", "票", "登记簿", "文件", "资料", "报纸")

# 中文道具名前面的修饰词：`泛黄照片` 在动作句里只会写成「照片」，不剥前缀就永远
# 匹配不上——P12 s2–s4 的 props 因此是空的，照片既没进提示词也没进道具参考图。
_ZH_PROP_PREFIX = ("泛黄的", "泛黄", "过期的", "过期", "老式的", "老式", "破旧的", "破旧",
                   "陈旧的", "陈旧", "染血的", "染血", "带血的", "黑色的", "黑色", "白色的",
                   "白色", "红色的", "红色", "蓝色的", "蓝色", "绿色的", "绿色", "银色的",
                   "银色", "金色的", "金色", "木质的", "木质", "金属的", "金属", "塑料的",
                   "塑料", "纸质的", "透明", "生锈的", "生锈", "褪色的", "褪色", "半瓶", "一瓶")


def _zh_core(name: str) -> str:
    """剥掉中文道具名前面的形容词，只留物体本体（`泛黄照片` → `照片`）。"""
    s = str(name or "").strip()
    for _ in range(2):
        for p in _ZH_PROP_PREFIX:
            if s.startswith(p) and len(s) - len(p) >= 2:
                s = s[len(p):]
                break
    return s


def _is_handheld_prop(name: str) -> bool:
    nm = _s(name)
    return bool(nm) and any(w in nm for w in _HANDHELD_HINTS)


def _held_near(core: str, text: str) -> bool:
    """动作句里是否把该道具写成「在手里」：本体词出现在手部动词 ±8 字内。"""
    if not core or not text:
        return False
    for m in re.finditer(re.escape(core), text):
        lo, hi = max(0, m.start() - 8), min(len(text), m.end() + 8)
        window = text[lo:hi]
        if any(v in window for v in _HAND_VERBS):
            return True
    return False


def _held_in_shot(core: str, text: str) -> bool:
    """这镜里该道具算不算「拿在手里」。

    先看手部动词邻域；没有手部动词时，只要写成"手机屏幕亮起"这种直接作用于本体、
    且邻域里没有平面词（货架/柜台/地上），也按在手里处理——否则
    「手机屏幕突然亮起，冷光照亮林默的脸」会被判成空手，跨镜"已放下"交代永远不写。
    """
    if not core or not text:
        return False
    if _held_near(core, text):
        return True
    for m in re.finditer(re.escape(core), text):
        window = text[max(0, m.start() - 8):m.end() + 8]
        if not any(s in window for s in _SURFACE_WORDS):
            return True
    return False


def _merge_prop_aliases(all_shots: list[dict], new_props: list[dict],
                        prop_notes: dict) -> list[str]:
    """同一件道具被拆成两个名字时归并（#282b，P14 冒烟实测）。

    现场：剧本里同一件东西写成「半截金属芯片」（动作行）和「金属芯片」（台词/候选），
    拆解把两个名字都当候选 → 建两份道具资产、各出一套设计图，同一件东西在相邻镜头
    里比例和纹理对不上。规则只认「名字互为子串」这一条硬证据（短的 ≥2 字）：
    规范名取引用次数多的那个，平票取更长（信息量大）；互不包含的名字（「加密密钥」
    与「金属芯片」）一律不猜，宁可多一件也不张冠李戴。
    """
    names: list[str] = []
    for p in (new_props or []):
        nm = _s(p.get("name")).strip()
        if nm and nm not in names:
            names.append(nm)
    if len(names) < 2:
        return []
    cnt = {nm: 0 for nm in names}
    for sh in all_shots:
        for nm in (sh.get("props") or []):
            nm = _s(nm).strip()
            if nm in cnt:
                cnt[nm] += 1

    parent = {n: n for n in names}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if (len(a) >= 2 and a in b) or (len(b) >= 2 and b in a):
                ra, rb = find(a), find(b)
                if ra != rb:
                    parent[rb] = ra

    groups: dict[str, list[str]] = {}
    for n in names:
        groups.setdefault(find(n), []).append(n)
    alias: dict[str, str] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        canon = max(members, key=lambda n: (cnt.get(n, 0), len(n)))
        for n in members:
            if n != canon:
                alias[n] = canon
    if not alias:
        return []

    def _canon(n: str) -> str:
        return alias.get(n, n)

    for sh in all_shots:
        if not sh.get("props"):
            continue
        out, changed = [], False
        for n in sh["props"]:
            c = _canon(_s(n).strip())
            if c != _s(n).strip():
                changed = True
            if c and c not in out:
                out.append(c)
        if changed:
            sh["props"] = out

    keep: dict[str, dict] = {}
    order: list[str] = []
    for p in (new_props or []):
        nm = _s(p.get("name")).strip()
        if not nm:
            continue
        c = _canon(nm)
        if c in keep:
            d1 = _s(keep[c].get("description"))
            d2 = _s(p.get("description"))
            if d2 and d2 not in d1:
                keep[c]["description"] = _merge_desc(d1, d2)
            continue
        item = dict(p)
        item["name"] = c
        keep[c] = item
        order.append(c)
    new_props[:] = [keep[n] for n in order]
    merged = sorted(f"{a}→{b}" for a, b in alias.items())
    prop_notes.setdefault("merged_props", []).extend(merged)
    print(f"[#282b] 道具同物异名归并：{merged}", flush=True)
    return merged


def _separate_handheld_props(all_shots: list[dict], prop_notes: dict) -> list[str]:
    """一镜只留一件「手里拿着」的道具，其余挪到平面上，并显式交代「上一件已放下」。"""
    changed: list[str] = []
    prev_held: str | None = None
    for sh in all_shots:
        tag = f"s{sh.get('no', sh.get('idx', '?'))}"
        props = [p for p in (sh.get("props") or []) if _s(p).strip()]
        act = _get_act(sh)
        bk = _s(sh.get("blocking"))
        text = act + " " + bk
        held = [p for p in props if _is_handheld_prop(p) and _held_in_shot(_zh_core(p), text)]
        if len(held) >= 2:
            focus = held[0]
            surface = next((s for s in _SURFACE_WORDS if s in bk), "货架")
            for p in held[1:]:
                props.remove(p)
                clause = f"{_zh_core(p)}放在{surface}上（不在手里，也不在画面中心）"
                if clause in bk:      # 幂等：重复跑不叠句子
                    continue
                bk = (bk.rstrip("。，, ") + "；" + clause)
                changed.append(f"{tag}·{p}→{surface}")
            sh["props"] = props
            sh["blocking"] = bk
            held = [focus]
        cur = held[0] if held else None
        # 跨镜交接：上一镜手里是纸类（照片/名单…），本镜换了别的或空手 → 明说放下，
        # 否则 i2v 会照着首帧继续把那张纸举在手里。
        if prev_held and cur != prev_held and _zh_core(prev_held) in _PAPERISH_CORE:
            clause = f"上一镜手里的{_zh_core(prev_held)}已放下（本镜不在手里）"
            cur_bk = _s(sh.get("blocking"))
            if clause in cur_bk:      # 幂等：重复跑不叠句子
                prev_held = cur or prev_held
                continue
            sh["blocking"] = (cur_bk.rstrip("。，, ") + "；" + clause)
            changed.append(f"{tag}·交代放下{prev_held}")
        if cur:
            prev_held = cur
        elif any(_is_handheld_prop(p) for p in props) is False and act:
            prev_held = None
    if changed:
        prop_notes.setdefault("handheld_separated", []).extend(changed)
    return changed


# ---------- #279 重互动镜：两人挤一镜 → 拆成「发起 + 结果」两镜 ----------
# P12 s21「男人突然张开双臂，瞬间将林默完全包围在货架通道中央」只有 3 秒，
# 却要在一个 i2v 里演完"逼近"和"被围住"两件事，成片里出的是三个人并排站着不动。
# 一镜一个动作（与「一镜一事」同源），但这条针对的是**多人同框的重互动**：
# 有对手戏字样 + 时长短 + 两个以上角色 → 切开，前镜给动作发起，后镜给结果/反应。
_HEAVY_INTERACT = ("包围", "抱住", "扑", "掐", "扭打", "抓住", "拽", "推倒", "扇", "拉进",
                   "张开双臂", "一把", "锁喉", "按在", "压在", "撞进", "同时")
_MOVE_VERBS = ("走", "站", "伸", "张", "抬", "转", "冲", "扑", "退", "扑向", "逼近", "逼进")


def _split_heavy_interaction_shots(all_shots: list[dict], prop_notes: dict) -> list[str]:
    inserts: list[tuple[int, dict]] = []
    for i, sh in enumerate(all_shots):
        chars = [_s(c) for c in (sh.get("characters") or []) if _s(c).strip()]
        act = _get_act(sh)
        if len(set(chars)) < 2 or not act:
            continue
        if not any(k in act for k in _HEAVY_INTERACT):
            continue
        try:
            dur = float(sh.get("duration") or 0)
        except Exception:
            dur = 0.0
        if dur <= 0 or dur > 4.5:      # 长镜留够时间演完，不拆
            continue
        segs = [x.strip() for x in re.split(r"[，,；;。]", act) if x.strip()]
        if len(segs) < 2:
            continue
        # 切点：第一段里出现了角色名或位移动词才切在它后面，否则往后找
        cut = None
        for k in range(1, len(segs)):
            head = "，".join(segs[:k])
            if any(c in head for c in chars) or any(v in head for v in _MOVE_VERBS):
                cut = k
                break
        if cut is None:
            continue
        head, tail_segs = "，".join(segs[:cut]), segs[cut:]
        # 丢掉纯修饰的开头段（「动作幅度极大」），它单独成镜没有主体
        while tail_segs and not any(c in tail_segs[0] for c in chars) \
                and not any(v in tail_segs[0] for v in _MOVE_VERBS):
            tail_segs.pop(0)
        if not tail_segs:
            continue
        tail = "，".join(tail_segs)
        b = dict(sh)
        for _k in [k for k in b if str(k).startswith("_row")]:
            b.pop(_k, None)          # 拆出来的 B 是新镜，不能带 A 的持久化句柄
        b["subject_action"] = tail
        b["action"] = tail
        b["shot_size"] = "全景" if any(w in tail for w in ("包围", "笼罩", "围住", "合围")) else "近景"
        b["framing_start"] = b["shot_size"]
        b["framing_end"] = b["shot_size"]
        b["camera_move"] = "固定"
        b["camera"] = "固定"
        b["character_path"] = ""
        b["end_action"] = ""
        b["dialogue"] = ""
        b["sfx"] = ""
        b["needs_end_frame"] = False
        b["transition_in"] = "承接"
        b["blocking"] = _s(sh.get("blocking"))
        if b["blocking"]:
            b["blocking"] += "（承接上一镜的姿态与站位，不再重新走位）"
        else:
            b["blocking"] = "承接上一镜的姿态与站位（居中构图，人物不重新走位）"
        _gap = ("包围", "笼罩", "合围", "围住", "环抱")
        if any(g in tail for g in _gap) and any(g in _s(sh.get("blocking")) for g in _gap):
            # A 镜只到起势，别让构图词把"已被包围"的终态写进起手帧
            sh_block = _s(sh.get("blocking")).rstrip("；;，, ")
            sh["blocking"] = (sh_block + "；本镜为起势，两人尚未贴身合围").strip("；")
        try:
            b["duration"] = max(2.0, round(dur / 2, 1))
            sh["duration"] = max(2.0, round(dur - b["duration"], 1))
        except Exception:
            b["duration"] = 2.0
        b["characters"] = chars          # 保留全部在场角色：动作句里常用称谓代替姓名
        b["props"] = [p for p in (sh.get("props") or []) if _s(p)]
        slots = dict(sh.get("image_slots") or {})
        slots.update({"subject_action": tail, "shot_size": b["shot_size"],
                      "framing_end": b["shot_size"]})
        b["image_slots"] = slots
        b["_split_from"] = True
        _set_act(sh, head)
        sh["_beat_cut"] = True
        inserts.append((i, b))
    if not inserts:
        return []
    done: list[str] = []
    for i, b in reversed(inserts):
        all_shots.insert(i + 1, b)
        done.append(f"s{i + 1}·{_get_act(b)[:24]}")
    for i, sh in enumerate(all_shots):
        sh["idx"] = i + 1
        sh["no"] = i + 1
    prop_notes.setdefault("heavy_interaction_split", []).extend(done)
    return done


def _is_paper_prop(name: str, prop_pool: dict) -> bool:
    # 【2026-12-10 #193】名字本身命中"纸张/票券/证件"词表就够，不必等槽位里长出
    # paper_spec。本集新晋升的道具还没有槽位（要等 confirm 后 LLM 补），旧实现在这
    # 一步恒返回 False，「死亡登记簿」因此在 s4「撕下的纸」特写里被剔出 props。
    if _is_text_paper_prop(str(name)):
        return True
    row = prop_pool.get(name)
    if row is not None and getattr(row, "_paper", False):
        return True
    raw = ""
    if row is not None:
        try:
            slots = json.loads(getattr(row, "prompt_json", "{}") or "{}")
            if isinstance(slots.get("paper_spec"), dict):
                return True
            raw = " ".join(str(slots.get(k) or "") for k in ("subject", "details"))
        except Exception:
            raw = ""
        raw += " " + str(getattr(row, "base_prompt", "") or "")
    raw = raw.lower()
    return any(w in raw for w in ("paper", "sheet", "list", "ticket", "document",
                                  "report", "card", "form", "letter"))


class _MiniRow:
    """把 props 候选 dict 包成有属性的对象，兼容 _prop_visual_words 的读取方式。"""

    def __init__(self, d: dict):
        self.subject = str(d.get("subject") or "")
        self._paper = bool(d.get("paper"))
        self.prompt_json = json.dumps(
            {"subject": d.get("subject"), "details": d.get("details"),
             "material": d.get("material"),
             "paper_spec": ({"_": 1} if d.get("paper") else None)},
            ensure_ascii=False)
        self.base_prompt = str(d.get("base_prompt") or d.get("description") or "")


def _finalize_scenes(all_shots: list[dict], assets: dict,
                     new_scenes: list[dict], notes: dict) -> list[str]:
    """场景候选收尾：没有被任何镜头引用的场景候选直接丢掉（2026-12-07 冒烟实测）。

    现场：剧本只有「末班车车厢 / 末班车驾驶室」两场，拆镜模型却额外声明了一个
    「末班 47 路公交」（从题材联想出来的公交场景）。它没有任何镜头引用，留下来
    等于让用户为一张永远不用的场景板等 6 分钟，资产库里还多一张对不上的图。
    库内已有场景一律保留（可能被别集使用），只清理本次新声明的。
    """
    used = {_s(sh.get("scene_name")).strip() for sh in all_shots}
    known = {_s(s.get("name")).strip() for s in (assets.get("scenes") or [])}
    drop = []
    keep = []
    for s in new_scenes:
        nm = _s(s.get("name")).strip()
        if not nm:
            continue
        if nm in used or nm in known:
            keep.append(s)
        else:
            drop.append(nm)
    if drop:
        new_scenes[:] = keep
        notes.setdefault("skipped_scenes", []).extend(sorted(set(drop)))
    return drop


def _merge_character_aliases(all_shots: list[dict], assets: dict,
                            new_chars: list[dict]) -> list[str]:
    """同一角色被拆成两个名字时归并（2026-12-07 冒烟测试实测）。

    现场：剧本里反派先叫「隐形乘客」后叫「乘客」，拆镜模型就按两种写法分别标注
    （乘客 ×8、隐形乘客 ×3）。两套名字会被 confirm-candidates 建成**两个独立角色
    资产**，各自出一张脸，分镜里同一个反派就有两张完全不同的脸——比"完全不锁脸"
    更难解释。这里在落库前按「后缀包含 + 频次优先」归并：短名是长名的后缀
    （隐形乘客 / 乘客）、长度差 ≤ 4 字、短名出现次数不低，才认为是同一个人的
    不同称呼；"司机 / 司机母亲"这类前缀差异不合并（可能是两个角色）。
    """
    counts: dict[str, int] = {}
    for sh in all_shots:
        for n in (sh.get("characters") or []):
            k = _s(n).strip()
            if k:
                counts[k] = counts.get(k, 0) + 1
    if len(counts) < 2:
        return []
    for c in assets.get("characters", []) or []:
        nm = _s(c.get("name")).strip()
        if nm:
            counts[nm] = counts.get(nm, 0) + 100   # 库内已有角色名权重最高，永远是规范名
    alias: dict[str, str] = {}
    names = list(counts)
    for a in names:
        best, best_cnt = None, -1
        for b in names:
            if a == b or len(b) >= len(a) or not a.endswith(b):
                continue
            if len(a) - len(b) > 4:
                continue
            if counts[b] < 2:      # 只说了一次的短名不足以当规范名
                continue
            if counts[b] > best_cnt:
                best, best_cnt = b, counts[b]
        if best:
            alias[a] = best
    if not alias:
        return []
    # 解析链式映射（A→B→C）
    def _canon(n: str) -> str:
        seen = set()
        while n in alias and n not in seen:
            seen.add(n)
            n = alias[n]
        return n
    merged: list[str] = []
    for sh in all_shots:
        if not sh.get("characters"):
            continue
        newlist, changed = [], False
        for n in sh["characters"]:
            c = _canon(_s(n).strip())
            if c != _s(n).strip():
                changed = True
            if c and c not in newlist:
                newlist.append(c)
        if changed:
            sh["characters"] = newlist
    # 候选合并：别名条目并入规范名条目，描述拼接，避免建两份资产
    canon_names = {_canon(n) for n in alias}
    keep: dict[str, dict] = {}
    for c in new_chars:
        nm = _canon(_s(c.get("name")).strip())
        if not nm:
            continue
        if nm in keep:
            d1 = _s(keep[nm].get("description"))
            d2 = _s(c.get("description"))
            if d2 and d2 not in d1:
                keep[nm]["description"] = _merge_desc(d1, d2)
        else:
            c = dict(c)
            c["name"] = nm
            keep[nm] = c
            merged.append(nm)
    new_chars[:] = list(keep.values())
    return sorted({f"{a}→{_canon(a)}" for a in alias if _canon(a) in canon_names})


async def _merge_character_aliases_llm(all_shots: list[dict], new_chars: list[dict],
                                      assets: dict) -> list[str]:
    """「同一个人被叫了两个互不包含的名字」交给本地 LLM 判并归并（#272）。

    后缀规则（`_merge_character_aliases`）只能处理「乘客 / 隐形乘客」这种包含关系。
    实测 P12 又撞到反例：同一集里同一个人先被写成「西装男」、后写成「男人」，两个名字
    互不包含 → 被建成两个角色资产、各出一张脸，钩子里的反派因此有两副面孔。

    做法：把候选名 + 它在镜头里的一次真实用法交给本地 LLM 判同指，只接受
    「别名与规范名都在候选/已知角色里」的映射；任何异常（LLM 超时、JSON 不合法、
    映射成环）都原样返回、绝不阻断拆解——这一步是锦上添花，不是必须项。
    """
    cand = [c for c in (new_chars or []) if _s(c.get("name")).strip()]
    if len(cand) < 2:
        return []
    known = {_s(c.get("name")).strip() for c in (assets.get("characters") or []) if c.get("name")}
    names = [_s(c.get("name")).strip() for c in cand]
    # 每个名字给最多 3 条镜头用法当证据：只给一条时 4B 判不出「男人」就是「西装男」
    uses: dict[str, list[str]] = {nm: [] for nm in names}
    for i, sh in enumerate(all_shots):
        cast = [_s(x) for x in (sh.get("characters") or [])]
        for nm in cast:
            if nm in uses and len(uses[nm]) < 3:
                use = _s(sh.get("subject_action") or sh.get("state") or sh.get("blocking"))
                others = "、".join(x for x in cast if x != nm) or "无"
                uses[nm].append(f"镜{sh.get('idx') or i + 1}·{_s(sh.get('scene_name'))}"
                                f"（同镜人物：{others}）：{use[:70]}")
    ctx = {nm: "\n    ".join(v) for nm, v in uses.items()}
    listing = "\n".join(f"- {nm}：\n    {ctx.get(nm) or '（镜头里没有动作描写）'}" for nm in names)
    prompt = (f"下面是同一集短剧拆解出来的角色称谓，以及它们在镜头里的实际用法：\n\n"
              f"{listing}\n\n"
              "请判断哪些称谓其实是同一个人。判据两条：\n"
              "1）同一场景、前后相邻的镜头里，两个称谓在做同一段戏的同一件事（例如镜17 写「穿着笔挺西装的男人"
              "从阴影中走出」，几镜之后同一场景又写「男人张开双臂」，那是同一个人，应合并）；\n"
              "2）两个称谓在同一镜的「同镜人物」里同时出现，说明他们同框，是两个人，绝不能合并。\n"
              "只输出 JSON："
              '{"same": [["别名", "规范名"], ...]}。'
              "规范名必须是清单里已有的称谓；拿不准的不要合并，一个都合并不了就输出 {\"same\": []}。")
    system = "你是影视剧的角色统筹，只做称谓归并，不发明新角色。只输出 JSON。"
    try:
        data = await _chat_json(prompt, system, num_ctx=4096, num_predict=512, retries=1)
    except Exception as e:
        print(f"[#272] 角色同指判定跳过（LLM 不可用：{type(e).__name__}）", flush=True)
        return []
    pairs = (data or {}).get("same") or []
    valid = set(names) | known
    alias: dict[str, str] = {}

    # 规范名优先取信息量大的那个：「男人 / 西装男」保留「西装男」当角色名
    generic = {"男人", "女人", "老人", "年轻人", "中年人", "孩子", "小孩", "陌生人",
               "路人", "路人甲", "店员", "顾客", "乘客", "保安", "服务员", "男人甲", "女人甲"}

    for pair in pairs:
        try:
            a, b = _s(pair[0]).strip(), _s(pair[1]).strip()
        except Exception:
            continue
        if not (a and b and a != b):
            continue
        if b in generic and a not in generic:
            a, b = b, a
        if a in names and b in valid:
            alias[a] = b
    if not alias:
        return []
    # 解链 + 防环
    def _canon(n: str) -> str:
        seen = set()
        while n in alias and n not in seen:
            seen.add(n)
            n = alias[n]
        return n

    # 【#388-L P29】LLM 仍会把同框的两个人并成一个：P29 把主角「沈拾」并进了「少年」
    # （两人在同一场对峙、轮流说台词），结果主角没建资产、25 镜全指向反派，
    # candidates 里只剩「少年 / 孩童 A」两个人，整集没有主角。
    # 提示词里已经写了"同镜出现就是两个人"，4B 仍不遵守 → 这里加确定性否决：
    # 只要两个称谓在任意一镜的「同镜人物」里同时出现过，就不许合并。
    cooc: set[tuple[str, str]] = set()
    for sh in all_shots:
        cast = {_s(x).strip() for x in (sh.get("characters") or []) if _s(x).strip()}
        for x in cast:
            for y in cast:
                if x != y:
                    cooc.add((x, y))
    if cooc:
        for a, b in list(alias.items()):
            ca, cb = _canon(a), _canon(b)
            if (a, b) in cooc or (a, cb) in cooc or (ca, cb) in cooc:
                print(f"[#388-L] 否决角色合并「{a}→{b}」：两者曾同镜出现", flush=True)
                alias.pop(a, None)
        if not alias:
            return []

    for sh in all_shots:
        if not sh.get("characters"):
            continue
        out, changed = [], False
        for n in sh["characters"]:
            c = _canon(_s(n).strip())
            if c != _s(n).strip():
                changed = True
            if c and c not in out:
                out.append(c)
        if changed:
            sh["characters"] = out
    keep: dict[str, dict] = {}
    order: list[str] = []
    for c in cand:
        nm = _canon(_s(c.get("name")).strip())
        if not nm:
            continue
        if nm in keep:
            d1 = _s(keep[nm].get("description"))
            d2 = _s(c.get("description"))
            if d2 and d2 not in d1:
                keep[nm]["description"] = _merge_desc(d1, d2)
        else:
            item = dict(c)
            item["name"] = nm
            keep[nm] = item
            order.append(nm)
    new_chars[:] = [keep[n] for n in order]
    merged = sorted({f"{a}→{_canon(a)}" for a in alias})
    print(f"[#272] 角色同指归并：{merged}", flush=True)
    return merged


def _promote_unknown(data: dict, assets: dict, scene_name: str = "",
                     shared_counts: dict | None = None) -> list[str]:
    """实体晋升（第二章道具三分类 + 核心叙事阈值）：
    - 未知角色/场景 → 自动晋升候选占位
    - LLM 已声明的道具：core/bond 保留；ambient（环境氛围）不独立生成，记入 prop_notes
    - 镜头引用但未声明的道具：出现 ≥2 次才晋升（核心叙事阈值），否则视为环境陈设跳过
    """
    warns = []
    notes = data.setdefault("_prop_notes", {"merged_ambient": [], "skipped": []})
    if scene_name:
        known_scenes = ({_norm_scene_name(s["name"]) for s in assets["scenes"]}
                        | {_norm_scene_name(s.get("name", "")) for s in data.get("new_scenes", [])})
        sname = _norm_scene_name(scene_name)
        if sname and sname not in known_scenes:
            data.setdefault("new_scenes", []).append(
                {"name": sname, "description": "剧本新场景（拆解自动发现，需补全槽位）"})
            warns.append(f"新场景「{sname}」自动进入候选")
    known_chars = ({c["name"] for c in assets["characters"]}
                   | {c.get("name", "") for c in data.get("new_characters", [])})
    known_chars.discard("")
    for shot in data.get("shots", []):
        names = shot.get("characters") or []
        for i, cname in enumerate(names):
            if not isinstance(cname, str) or not cname.strip():
                continue
            if cname in known_chars:
                continue
            # 名字笔误归一：LLM 在镜头里写「李跃柱」、正文/候选里是「李铁柱」时
            # 不能另建一个角色（会变成同一个人两份资产、两套脸）
            alt = _near_char_name(cname, known_chars)
            if alt:
                names[i] = alt
                warns.append(f"角色名「{cname}」疑为笔误，按「{alt}」处理")
                continue
            data.setdefault("new_characters", []).append(
                {"name": cname, "description": "剧本新角色（拆解自动发现，需补全槽位）"})
            known_chars.add(cname)
            warns.append(f"新角色「{cname}」自动进入候选")
    known_props = ({p["name"] for p in assets["props"]}
                   | {p.get("name", "") for p in data.get("new_props", [])})
    # LLM 声明的环境氛围道具 → 并入场景，不独立生成
    kept_props = []
    for p in data.get("new_props", []):
        if (p.get("category") or "core") == "ambient":
            notes["merged_ambient"].append(p.get("name", ""))
            warns.append(f"环境氛围道具“{p.get('name')}”并入场景底板")
        else:
            kept_props.append(p)
    data["new_props"] = kept_props
    # 镜头引用但未声明的道具：只在这里**累计全片计数**，不逐场拍板。
    # 逐场判定会把跨场景复现的关键道具误杀成环境陈设（见 _finalize_props 注释）；
    # 最终晋升/剔除在 break-down 末尾由 _finalize_props 统一处理。
    counts = shared_counts if shared_counts is not None else {}
    for shot in data.get("shots", []):
        for pname in shot.get("props", []):
            if isinstance(pname, str) and pname.strip():
                counts[pname] = counts.get(pname, 0) + 1
    if shared_counts is None:      # 兼容单独调用：没有 episode 级容器时按本场景口径收尾
        for shot in data.get("shots", []):
            shot["props"] = [p for p in (shot.get("props") or []) if p in known_props]
    return warns


async def breakdown_episode(db, task, params: dict) -> dict:
    """剧本正文 → 分场景拆镜 + 候选实体（槽位化）+ 组装好的每镜头提示词。"""
    from ..scheduler.queue import update_progress
    from ..db import Episode, Project

    ep = db.get(Episode, params["episode_id"])
    project = db.get(Project, ep.project_id)
    preset = project.style_preset if project else "anime_2d"
    model = params.get("model") or effective_model()
    # #301 拆解模式："" = 跟随后台配置；pipeline / chunk 可由任务参数强制指定
    mode = str(params.get("mode") or "").strip().lower()
    if mode not in ("pipeline", "chunk"):
        mode = ""

    update_progress(db, task, 0.05, "规则解析剧本场景块（零 LLM）")
    scenes = parse_script(ep.script_text)
    if not scenes:
        raise RuntimeError("未解析到任何场景题头（应形如“1-1 仓库[内][夜]”）。"
                           "请在剧本页检查格式或重写剧本。")
    # 【#417】超长单场先切子场：ep5（单场 100 行）/ep9（单场 53 行）就是在这里
    # 一次性切 20/14 段下发，段段 400 → 整集 0 镜。切开后每场 10 行、2~3 段。
    scenes = _split_oversized_scenes(scenes)
    assets = _load_asset_lists(db, ep.project_id)
    # 【#333】视觉宪法：整集只生成一次（画幅/风格 token/色调/镜头语言基线），
    # 层 2 切镜与 chunk 拆解两个 system 都注入，保证"整集一套视觉策略"而不是每场各自为政。
    from . import storyboard_skill as _sb
    _constitution = _sb.constitution(db, project)

    all_shots: list[dict] = []
    new_chars, new_scenes, new_props = [], [], []
    prop_notes = {"merged_ambient": [], "skipped": []}
    prop_refs: dict[str, int] = {}      # 全片道具引用计数（跨场景累计）
    # 【#416】目标镜数：`target_shots` 优先；没给就由 `target_seconds / 3.3` 换算。
    # 换算完全是实测值（P46 ep1：均镜长 3.3s）。镜数再按各场动作行数占比分到每一场，
    # 这样"戏多的场多分几刀、戏少的场少分"，而不是全场平均。
    _tsh = 0
    try:
        _tsh = int(params.get("target_shots") or 0)
    except Exception:
        _tsh = 0
    if not _tsh:
        try:
            _tsec = float(params.get("target_seconds") or 0)
        except Exception:
            _tsec = 0.0
        if _tsec >= 60:
            # 【#426】节奏档：慢节奏按均镜 7.0s 换算（附件「每分钟 6-10 镜」口径）。
            # 标准档沿用实测值 3.3s（P46 ep1 均镜长）。
            _avg = 7.0 if str(params.get("pace") or "").lower() == "slow" else 3.3
            _tsh = int(round(_tsec / _avg))
    _rows_tot = max(1, sum(len(s.get("blocks") or []) for s in scenes))
    if _tsh:
        print(f"[#416] 拆解镜数预算：目标 {_tsh} 镜，动作行 {_rows_tot} 行，"
              f"{len(scenes)} 场", flush=True)
    for si, scene in enumerate(scenes):
        update_progress(db, task, 0.1 + 0.8 * si / max(len(scenes), 1),
                        f"拆解场景 {si + 1}/{len(scenes)}：{scene['name']}")
        _base = 0.1 + 0.8 * si / max(len(scenes), 1)
        _span = 0.8 / max(len(scenes), 1)
        _budget = (max(3, int(round(_tsh * len(scene.get("blocks") or []) / _rows_tot)))
                   if _tsh else 0)

        def _onchunk(i, n, _b=_base, _s=_span, _nm=scene["name"], _si=si):
            # 分段拆镜每段都报进度，否则一个长场景 20 分钟里进度条一动不动
            update_progress(db, task, _b + _s * (i - 1) / max(n, 1),
                            f"拆解场景 {_si + 1}/{len(scenes)}：{_nm} 第 {i}/{n} 段")

        # 【#301】两条拆解路径：pipeline（层2 镜头表 + 层3 单镜画面）/ chunk（老的分段拆解）。
        # pipeline 任何一步抛错都回落到 chunk，绝不让新链路把整集拆解带死。
        from . import shot_pipeline as _pipe
        _mode = mode or _pipe.breakdown_mode()

        async def _run_scene():
            # 【#388-Z】`_nm` 只是 `_onchunk` / `_onpipe` 的默认参数，不在本函数作用域里；
            # 原来 6865/6867/6869 直接引用 → 一旦落进 except 分支就 NameError，
            # 把"LLM 连不上"变成"流水线失败"，真正的错因被盖掉（任务 2671 实测）。
            _nm = scene["name"]
            if _mode == "pipeline":
                def _onpipe(phase, done, total, _b=_base, _s=_span, _nm=scene["name"], _si=si):
                    label = {"plan": "镜头表", "candidates": "新实体补全",
                             "detail": "单镜画面"}.get(phase, phase)
                    # 【#363 P24 现场】原公式 (done-1)/total 让两个阶段各自从 0 起算：
                    # 镜头表跑到 2/2（=0.45 段内进度）后切到单镜画面 1/14（=0），
                    # 进度条从 29% 掉回 23%，用户看起来像任务重跑了。
                    # 现在把一场的进度切成「镜头表 0→25% + 单镜画面 25%→95%」。
                    _frac = {"plan": 0.25 * (done - 1) / max(total, 1),
                             "candidates": 0.25,
                             "detail": 0.25 + 0.70 * (done - 1) / max(total, 1),
                             }.get(phase, 0.0)
                    update_progress(db, task, _b + _s * _frac,
                                    f"拆解场景 {_si + 1}/{len(scenes)}：{_nm} {label} {done}/{total}")
                try:
                    _sec = sum(len(str(b.get("text") or "")) for b in (scene.get("blocks") or [])) / 4.0
                    got = await _pipe.breakdown_scene(scene, assets,
                                                      project.name if project else "",
                                                      on_progress=_onpipe,
                                                      constitution=_constitution,
                                                      scene_sec=_sec,
                                                      shots_budget=_budget)
                    if got.get("shots"):
                        for _f in got.get("_detail_failed") or []:
                            prop_notes.setdefault("detail_fallback", []).append(f"{_nm}#{_f}")
                        return got
                    print(f"[#301] 层2 未产出镜头，回落分段拆解：{_nm}", flush=True)
                except Exception as _e:
                    print(f"[#301] 流水线失败，回落分段拆解：{_nm} "
                          f"{type(_e).__name__}: {_e}", flush=True)
            return await _breakdown_scene(scene, assets, project.name if project else "",
                                          model, on_chunk=_onchunk,
                                          constitution=_constitution,
                                          pace=str(params.get("pace") or ""))

        try:
            data = await _run_scene()
        except Exception as _se:
            # 【#417】子场级容错：一集被切成 9~10 个子场后，个别子场被 ollama 连拒
            # （400）不该把整集打成 failed——ep5 第一轮就是第 2 子场两段全挂、整集归零。
            # 记进账本、跳过这一块继续跑，最后只要整集有镜头就照常落库；
            # 只有整集一个镜头都没有才抛错（见下面 len(all_shots) 检查）。
            if len(scenes) > 1:
                print(f"[#417] 子场放弃：{scene['name']}（{scene.get('no')}）"
                      f"{type(_se).__name__}: {_se}", flush=True)
                prop_notes.setdefault("skipped_scenes", []).append(
                    f"{scene.get('no')}·{scene['name']}")
                continue
            raise
        # 【#359】漏拍账要留痕：补镜之后仍未成镜的动作行，在这里汇总进 prop_notes，
        # 前端拆解面板能直接看到"哪几条剧本动作没被拍"（否则它只是日志里一行 print）。
        if data.get("_uncovered") or data.get("_beat_gaps"):
            prop_notes.setdefault("uncovered_beats", []).extend(
                [f"{scene['name']}#b{x}" for x in (data.get("_uncovered") or [])])
            prop_notes.setdefault("beat_gaps", []).extend(
                [f"{scene['name']}#b{x}" for x in (data.get("_beat_gaps") or [])])
        # 【#388-X】软覆盖账：这些动作行没独立成镜，但已并进既有镜头的 extra_action
        if data.get("_soft_cover"):
            prop_notes.setdefault("soft_covered_beats", []).extend(
                [f"{scene['name']}#b{x}(并入)" for x in data["_soft_cover"]])
        # 【#388-AA】不可演行（音效/镜头说明/物件自显）不计入漏拍，单独记账
        if data.get("_soft_skip"):
            prop_notes.setdefault("soft_skipped_beats", []).extend(
                [f"{scene['name']}#b{x}(非动作行)" for x in data["_soft_skip"]])
        _promote_unknown(data, assets, scene["name"], shared_counts=prop_refs)
        problems = _validate_scene_result(data, assets)
        # 【#193】原来是"有任何 problem 就整场重跑一次"。分段拆镜后整场 = 8 次 LLM 调用，
        # 为了补几个空 subject_action 再全跑一遍＝白等 8 分钟（实测第 2 遍又从头开始）。
        # 现在只有"一条镜头都没出"才值得重跑；其余就地补占位（中文）。
        if problems and not data.get("shots"):
            try:
                data = await _run_scene()
                _promote_unknown(data, assets, scene["name"], shared_counts=prop_refs)
            except Exception as _se2:
                # 【#417】重跑一次仍失败：子场级跳过，别让整集归零
                if len(scenes) > 1:
                    print(f"[#417] 子场重跑失败，放弃：{scene['name']} "
                          f"{type(_se2).__name__}: {_se2}", flush=True)
                    prop_notes.setdefault("skipped_scenes", []).append(
                        f"{scene.get('no')}·{scene['name']}")
                    data = {"shots": []}
                else:
                    raise
        for shot in data["shots"]:
            if not shot.get("subject_action"):
                _who = "、".join(shot.get("characters") or []) or "空镜"
                shot["subject_action"] = f"{_who}在{scene['name']}，{shot.get('shot_size') or '中景'}"
        if data.get("_chunk_failed"):
            prop_notes.setdefault("chunk_failed", []).extend(
                [f"{scene['name']}#{x}" for x in data["_chunk_failed"]])
        _normalize_camera_values(data["shots"])
        _diversify_cameras(data["shots"])
        # #172 动机性运镜执法：补完运镜之后立刻校验由头，没由头的直接降级成固定，
        # 否则后面所有环节（尾帧决策/提示词/前端）都会把这段无由头的运动当真。
        dropped = _enforce_motivated_camera(data["shots"])
        if dropped:
            update_progress(db, task, 0.62,
                            f"运镜降级：{dropped} 镜无由头，改固定（{scene['name']}）")
        _base_idx = len(all_shots)          # 【#345】本场第一镜的全局 idx 起点
        _n_local = len(data["shots"])
        for _li, shot in enumerate(data["shots"], 1):
            # 这几个字段一律先归一成 str：LLM 会给出 list（如 camera_dir 给
            # ["左","前"]），直接 .strip()/in 判断就 TypeError。
            move = (_s(shot.get("camera_move")) or "固定").strip()
            path = _s(shot.get("character_path")).strip()
            beat = _s(shot.get("beat")).strip().lower()
            if beat not in BEAT_SET:
                beat = ""   # LLM 偶发编造拍点值 → 丢弃，宁缺勿错
            trans = _s(shot.get("transition_in")).strip().lower()
            if trans not in TRANSITION_SET:
                trans = ""
            # 决策：位移/运镜镜自动出尾帧，纯对话镜不出
            needs_end = 1 if (move in MOVING_CAMERA or path) else 0
            # 注意：变量名不能叫 task——会覆盖函数入参 TaskRecord，
            # 后面 update_progress(db, task, ...) 直接 AttributeError（'str' 没有 .progress）
            shot_task = golden.normalize_task(_s(shot.get("task")))
            if not shot_task:   # LLM 漏填 → 按内容兜底，保证每镜都有叙事任务
                if _s(shot.get("shot_size")) in ("远景", "全景") and not shot.get("subject_action"):
                    shot_task = "establish"
                elif _s(shot.get("dialogue")):
                    shot_task = "reaction"
                else:
                    shot_task = "action"
            try:
                dur = max(1, int(float(_s(shot.get("duration")) or 4)))
            except (TypeError, ValueError):
                dur = 4
            # #176 接触动力学：LLM 可能给 "Grip"/"抓握"/"weight(下沉)" 之类，
            # 只认三个干净值，其余当无接触（宁可漏渲，不要拿错档去位移画面）
            _ck_raw = (_s(shot.get("contact_kind")) or "").strip().lower()
            _ck = next((k for k in ("grip", "weight", "open") if k in _ck_raw), "")
            all_shots.append({
                "idx": len(all_shots) + 1,
                "scene_no": scene["no"], "scene_name": scene["name"],
                "int_ext": scene["int_ext"], "tod": scene["tod"],
                "duration": dur,
                "beat": beat,
                "task": shot_task,
                "state": _s(shot.get("state"))[:80],
                "transition_in": trans,
                "shot_size": _s(shot.get("shot_size")) or "中景",
                "camera": _s(shot.get("camera")) or "固定",
                "camera_move": move,
                # 【#429j】组合运镜第二段：LLM 原始结果里带了这个键，
                # 但这里若不透传，归一化/去重/落库三层都拿不到它（= 字段形同不存在）
                "camera_move2": _s(shot.get("camera_move2")).strip(),
                "camera_speed": _s(shot.get("camera_speed")) or "normal",
                "camera_dir": _s(shot.get("camera_dir")),
                "camera_motivation": _s(shot.get("camera_motivation"))[:120],
                "impact_at": _to_impact_at(shot.get("impact_at"), dur),
                "framing_start": _s(shot.get("framing_start")) or _s(shot.get("shot_size")),
                "framing_end": _s(shot.get("framing_end")) or _s(shot.get("shot_size")),
                "camera_angle": _s(shot.get("camera_angle")),
                "focal_length": _s(shot.get("focal_length")),
                "focus_transition": _s(shot.get("focus_transition")) or "none",
                "blocking": _s(shot.get("blocking")),
                # 【#301】体位表透传：老链路里 posture 只存在 LLM 原始结果里，
                # 落进 all_shots 时被丢掉，组装阶段只能靠 `_norm_posture` 猜；
                # 流水线的层 2 明确产出体位，丢了等于白问一次。
                "posture": shot.get("posture") if isinstance(shot.get("posture"), dict) else {},
                # 【#421】图 02 三轴透传：与 posture 同一个道理——存在 LLM 原始结果里、
                # 落进 all_shots 时被丢掉，组装阶段就再也拿不到（只能硬塞默认档）。
                "pose_axis": shot.get("pose_axis") if isinstance(shot.get("pose_axis"), dict) else {},
                "axis_left": _s(shot.get("axis_left"))[:40],
                "axis_right": _s(shot.get("axis_right"))[:40],
                "axis_cross": _s(shot.get("axis_cross"))[:120],
                # #175 光影基线：LLM 只在场次首镜给，`_enforce_light` 之后全镜回填
                "light_baseline": _s(shot.get("light_baseline"))[:200],
                # #176 接触动力学
                "contact_kind": _ck,
                "contact": _s(shot.get("contact"))[:200],
                "contact_at": _to_impact_at(shot.get("contact_at"),
                                            float(shot.get("duration") or 4) or 4.0),
                # #177 镜头光晕：显式描述优先，没有就让 shot_service 从 light/atmosphere 兜底
                "flare": _s(shot.get("flare"))[:160],
                "character_path": path,
                "end_action": _s(shot.get("end_action")),
                "action": _s(shot.get("subject_action")),
                "characters": shot.get("characters", []),
                "props": shot.get("props", []),
                "dialogue": _s(shot.get("dialogue")),
                "sfx": _s(shot.get("sfx")),
                # 【#345】镜头账本三字段（层 2 产出 → persist_shots 写 shot_ledger）。
                # depends_on 在这里就映射成全局 idx：层 2 是逐场拆的，它写的"第 3 镜"
                # 是本场第 3 镜，不是全集第 3 镜；不映射会让账本指向完全无关的镜。
                "visible_evidence": _s(shot.get("visible_evidence"))[:60],
                "size_limit": _s(shot.get("size_limit"))[:40],
                "depends_on": _deps_global(shot.get("depends_on"), _base_idx, _n_local, _li),
                "atmosphere": _s(shot.get("atmosphere")),
                "mood_tags": shot.get("mood_tags", []),
                "vfx_type": _s(shot.get("vfx_type")) or "none",
                "vfx_note": _s(shot.get("vfx_note")),
                "needs_end_frame": needs_end,
                "image_slots": {"subject_action": _s(shot.get("subject_action")),
                                "end_action": _s(shot.get("end_action")),
                                "light": _s(shot.get("light")),
                                "shot_size": _s(shot.get("shot_size")),
                                "framing_end": _s(shot.get("framing_end")),
                                "camera": _s(shot.get("camera")),
                                "composition": _s(shot.get("composition"))},
            })
        new_chars += [c for c in data.get("new_characters", []) if c.get("name")]
        new_scenes += [s for s in data.get("new_scenes", []) if s.get("name")]
        new_props += [p for p in data.get("new_props", []) if p.get("name")]
        notes = data.get("_prop_notes", {})
        prop_notes["merged_ambient"] += notes.get("merged_ambient", [])
        prop_notes["skipped"] += notes.get("skipped", [])

    # 【#417】整集一个镜头都没有时必须报错：否则照样落 0 镜并把任务标 done，
    # 界面上完全看不出异常（P46 ep5/ep9 第一轮就是这样静默归零的）。
    if not all_shots:
        _sk = "；".join(prop_notes.get("skipped_scenes") or []) or "全部场景"
        raise RuntimeError(f"整集拆解无镜头（{_sk}）：LLM 连续拒绝或空返回，未落库")
    update_progress(db, task, 0.92, "道具名中文化：英文代号 → 中文名，并对齐资产库既有道具")
    await _localize_prop_names(all_shots, new_props, prop_refs, assets,
                               db=db, project_id=ep.project_id)

    # 【#388】道具时代闸 + 部件合并：必须排在 `_finalize_props` 之前——
    # 收尾阶段会按全片引用计数决定"晋升还是丢弃"，先剔除时代错的道具，计数才是干净的。
    _era_acted = _guard_prop_era(project, ep, assets, new_props, all_shots, prop_notes)
    if _era_acted:
        update_progress(db, task, 0.928,
                        f"道具时代闸：处置 {len(_era_acted)} 项"
                        f"（{'、'.join(_era_acted[:4])}）")

    update_progress(db, task, 0.93, "道具口径收尾：全片引用计数 → 晋升核心道具 / 剔除幽灵道具")
    _finalize_props(all_shots, assets, new_props, prop_refs, prop_notes)

    # 【#327】拆解三闸门：主体越界 / 近重复镜 / 定帧。
    # 位置很关键——必须在轴线、光影、导演执法、镜头语法之前：
    # 这几个执法层都是"就地改字段并跨镜看"，先合并镜号才不会让执法层基于已删掉的镜算基线。
    from . import shot_consistency
    _sc = shot_consistency.apply(all_shots, cap=24)
    all_shots = _sc["shots"]
    _orph = _sc.get("orphan_action_fixed") or []
    if _sc["offcast_fixed"] or _sc["dropped"] or _sc["freeze_fixed"] or _orph:
        update_progress(db, task, 0.935,
                        f"拆解闸门：主体越界改 {len(_sc['offcast_fixed'])} 镜 / "
                        f"无主动作补主体 {len(_orph)} 镜 / "
                        f"近重复合并 {len(_sc['dropped'])} 镜 / 定帧改微动 "
                        f"{len(_sc['freeze_fixed'])} 镜")
    for _i, _a, _w in _orph:
        print(f"[#329] s{_i} 无主动作「{_a}」→ {_w}", flush=True)
    for _i, _n in _sc["offcast_warn"]:
        print(f"[#327] s{_i} {_n}", flush=True)

    # 【#355】动作里点名、characters 漏登的片内角色补回去——必须在轴线/光影/导演执法
    # 之前，否则双人镜会按单人构图攒完提示词，补人也补不回构图。
    _cast_add = _sync_cast_from_action(all_shots, assets)
    if _cast_add:
        update_progress(db, task, 0.936,
                        f"演员表补登：{len(_cast_add)} 处动作点名但未登记的角色已补"
                        f"（{_cast_add[0]}…）")

    # #174 180 度轴线执法：全片跑完再统一按场取基线。放在这里是因为要跨场次看，
    # 且必须在提示词组装（_translate_shot_slots / _assemble_shot_prompts）之前，
    # 否则翻译过的是"每镜自己写的左右"，翻译完再改就白翻了。
    _ax = _enforce_axis(all_shots)
    if _ax["fixed"] or _ax["crossed"]:
        update_progress(db, task, 0.94,
                        f"轴线执法：纠正 {_ax['fixed']} 镜跳轴 / 放行 {_ax['crossed']} 镜有由头的越轴")

    # #175 光影连续性执法：与轴线同位置、同理由（要跨场看，且必须在翻译之前）
    _lt = _enforce_light(all_shots)
    if _lt["fixed"]:
        update_progress(db, task, 0.945,
                        f"光影执法：{_lt['fixed']} 镜主光跑偏已拉回本场基线 / "
                        f"{_lt['inherited']} 镜继承基线")

    # #323 导演执法：运镜弧线 / 转场 / 光位统一 / 落地。必须排在光影之后
    # （基线统一优先于单镜自己写的光），且在翻译与提示词组装之前。
    _dp = director_pass.apply(all_shots)
    update_progress(db, task, 0.946,
                    f"导演执法：推镜弧线修正 {_dp['arc_fixed']} 镜 / 特写原地微推 "
                    f"{_dp['push_hold']} 镜 / 转场补齐 {_dp['trans_filled']} 镜 / "
                    f"光位统一 {_dp['light_reset'] + _dp['light_inherited']} 镜 / "
                    f"落地约束 {_dp['ground']} 镜")

    # 【2026-12-10 #193】实体类型纠偏：镜头把道具写进 characters 时挪回 props。
    # 必须在 one-beat 之前——one-beat 按 props 判定"道具是否真在动作里"，
    # 先纠偏才能让这条道具参与判定而不是被当成演员留在画面外。
    _demoted = _demote_props_from_cast(all_shots, assets, new_chars, new_props, prop_notes)
    if _demoted:
        update_progress(db, task, 0.947,
                        f"实体纠偏：{len(_demoted)} 处「道具被当角色」已归位（{_demoted[0]}…）")

    # 【2026-12-09 #167】一镜一事硬闸：道具必须真在本镜动作里（否则纸被凭空摆进画面），
    # 同镜最多一个入场事件（黑车滑入 + 司机持刀入场挤一镜 → 模型各画一半）。
    _enforce_one_beat(all_shots, assets, new_props, prop_notes)

    # 【#391】台词归属 / 景别前缀 / 复读语病：拆解文本的最后一道收口。
    # 放在 one-beat 之后——它只改文本与 cast，不参与道具判定，但改完 cast 之后
    # 后面的"多人同框"与"角色锚"才是按正确的人算的。
    _tidy = _tidy_shot_text(all_shots, assets, prop_notes)
    if _tidy:
        update_progress(db, task, 0.9472,
                        f"拆解文本收口：{len(_tidy)} 处（台词归属/景别前缀/复读）")

    # 【#282b】同一件道具两个名字先归并，再谈"一镜只拿一件"——否则拆分对象本身就是
    # 同一件东西的两份拷贝，拆了也不解决问题。
    _palias = _merge_prop_aliases(all_shots, new_props, prop_notes)
    if _palias:
        update_progress(db, task, 0.9475,
                        f"道具同物异名归并：{len(_palias)} 处（不再为一件东西出两套资产）")

    # 【#279】多人同框的重互动镜（3 秒里又要逼近又要围住）拆成两镜：
    # i2v 一镜只能演一件事，挤在一起就变成"三个人并排站着不动"。
    _split = _split_heavy_interaction_shots(all_shots, prop_notes)
    if _split:
        update_progress(db, task, 0.9485,
                        f"重互动镜拆分：{len(_split)} 处两人挤一镜已拆成「发起 + 结果」两镜")

    # 【#278】一镜只许一件手持道具：两件以上挪到平面，跨镜交接明说"已放下"。
    # 必须在拆镜之后——拆出来的结果镜继承了 props，要先拆完再统一分离。
    _sep = _separate_handheld_props(all_shots, prop_notes)
    if _sep:
        update_progress(db, task, 0.949,
                        f"手持道具分离：{len(_sep)} 处（同一镜不再同时拿着手机和照片）")

    # 【2026-12-09】单镜 3~6 秒硬钳：拆镜时"承接镜时长减半"会产出 2 秒镜
    # （task 696 的 s13 只有 2s）。用户口径是单镜 3~6 秒，这里兜底钳死。
    _clamp_durations(all_shots, prop_notes)

    # 同一角色的两种称呼合并（否则会建两个角色资产、两张脸）
    merged_chars = _merge_character_aliases(all_shots, assets, new_chars)
    if merged_chars:
        prop_notes.setdefault("merged_characters", []).extend(merged_chars)

    # 互不包含的同指称谓（「男人」/「西装男」）交给本地 LLM 判一次（#272）
    update_progress(db, task, 0.935, "角色称谓查重：判断哪些是同一个人的不同叫法（本地 LLM）")
    try:
        merged_llm = await _merge_character_aliases_llm(all_shots, new_chars, assets)
    except Exception as _e:     # 这一步只做提质，任何异常都不能毁掉整次拆解
        merged_llm = []
        print(f"[#272] 角色同指判定异常已忽略：{type(_e).__name__}: {_e}", flush=True)
    if merged_llm:
        prop_notes.setdefault("merged_characters", []).extend(merged_llm)

    # 没有任何镜头引用的场景候选 → 丢弃，不为它白跑一次场景板
    _finalize_scenes(all_shots, assets, new_scenes, prop_notes)

    # 【#387/#388】候选实体槽位补全：必须赶在 `_assemble_shot_prompts` 之前，
    # 否则 char_looks 是空的、道具/场景也没有外观词，镜头提示词等于没写这些东西。
    # 这里是拆解流程里唯一一次"补设计"的调用点（与 confirm-candidates 同一套 prefill）。
    update_progress(db, task, 0.938, "候选槽位补全：角色外观 / 场景空间 / 道具本体（本地 LLM）")
    _pf = await prefill_new_entities(
        db, ep.project_id, preset, getattr(project, "genre", "") or "",
        new_chars=new_chars, new_scenes=new_scenes, new_props=new_props,
        ep_label=f"（ep{ep.id}）")
    if any(_pf.values()):
        prop_notes.setdefault("prefilled_entities", []).extend(
            f"{k}×{v}" for k, v in _pf.items() if v)

    update_progress(db, task, 0.94, "镜头语法体检：尺度阶梯 / 转场配额 / 补镜清单")
    from . import shot_grammar
    grammar = shot_grammar.apply(all_shots)   # 就地重标 transition_in，产出体检与补镜建议

    # 【#335】后处理仲裁：所有"改字段"的层都跑完了，这里做最终收口——
    # 固定机位不许在动作句里藏运镜、景别统一以 shot_size 为准、固定镜不留落幅。
    # 放在组装提示词之前，否则提示词读到的是没收口的旧值。
    from . import post_pipeline
    _ppr = post_pipeline.finalize(all_shots, pace=str(params.get("pace") or ""),
                                  target_sec=int(params.get("target_seconds") or 0),
                                  target_shots=int(_tsh or 0))
    # 【#388】切镜理由兜底：必须在审计之前，否则 no_why 仍是 25/25 的无效报告
    _why_n = _backfill_why(all_shots)
    if _why_n:
        prop_notes.setdefault("why_backfilled", []).append(f"{_why_n}镜")
    _pp_msg = post_pipeline.report(_ppr)
    if _pp_msg:
        update_progress(db, task, 0.947, _pp_msg)
        print(f"[#335] {_pp_msg}", flush=True)

    # 【#425】finalize 改过景别（面部动作收近 / 位移动作放远 / 同景别拉档），
    # 而转场判定依据里就有"尺度差"这一项：必须重标一遍，否则 match_cut / 硬切
    # 是按旧尺度算出来的。apply 幂等（每次按当前语义重算，不在旧值上累加）。
    grammar = shot_grammar.apply(all_shots)

    update_progress(db, task, 0.95, "组装每镜头首帧/尾帧/视频提示词（风格锁+运动向量+活人感）")
    lip = bool(project.lifelike) if project else True
    lfull = bool(getattr(project, "lifelike_full", 0)) if project else False
    await _assemble_shot_prompts(db, ep.project_id, preset, all_shots, new_chars, new_scenes,
                                 lifelike=lip, lifelike_full=lfull, episode_id=ep.id)
    # 【#425c】必须放在组装之后：这里改的是拼好的 image_prompt 文本本身。
    _face_var = _vary_face_framing(all_shots)
    if _face_var:
        print(f"[#425c] 近景/特写换机位 {_face_var} 镜（防证件照连排）", flush=True)
    persist_shots(db, ep.id, ep.project_id, all_shots)

    # 【#333】整集 QA：单场 QA 看不出的"全片都在动 / 全是特写"在这层才暴露。
    # 只报告不改镜——QA 的价值是让人看见代价，不是替导演做决定。
    _audit_res: dict = {}
    try:
        from . import storyboard_skill as _sbq
        _total = sum(float(_s.get("duration") or 0) for _s in all_shots)
        # 【#335】整集走合并审计：单场看不出的"全片都在动/全是特写"+ 缺理由 + 套话，一条日志。
        _r = _sbq.audit(all_shots, total_sec=_total, name="整集")
        _t = _sbq.format_report(_r)
        if _t:
            print(_t, flush=True)
            # 单独返回，不塞进 prop_notes——那里会被 sorted(set(...)) 压成 key 列表
            _audit_res = {k: _r.get(k) for k in
                          ("shots", "sizes", "move_ratio", "no_why",
                           "weak_why", "dup_briefs", "duration_sum")}
    except Exception as _e:
        print(f"[#335] 审计跳过：{type(_e).__name__}: {_e}", flush=True)

    # 【#418】运镜审计：故事板审计只看"运镜占比"，判断不了"是不是 14 刀全在缓推"。
    # 这里按 30 种运镜的分布看三件事：连用同款、全片静止、炫技超标。
    try:
        _crep = _cam_lib.audit(all_shots)
        _ctxt = _cam_lib.format_audit(_crep)
        if _ctxt:
            print(_ctxt, flush=True)
        if _crep:
            _audit_res["camera"] = {k: _crep.get(k) for k in
                                    ("dist", "longest_run", "still_run", "still_frozen_run",
                                     "motif_repeat", "skipped_cards", "still_ratio",
                                     "coverage", "premium_ratio", "warnings")}
    except Exception as _e:
        print(f"[#418] 运镜审计跳过：{type(_e).__name__}: {_e}", flush=True)

    ep.status = "broken_down"
    db.commit()
    prop_notes = {k: sorted(set(v)) for k, v in prop_notes.items()}
    # 【#397】候选里也不许出现代词：P31 现场拆解把"她"既写进了 s13 的 characters，
    # 又当成新角色候选塞进来 →「确认候选」会凭空建一个叫"她"的角色资产，
    # 占一张立绘、还会进 IPA 参考图池。镜头侧已在 persist_shots 归名，这里把候选剔掉。
    _pron_cand = [c.get("name") for c in (new_chars or [])
                  if str(c.get("name") or "").strip() in _PRONOUN_NAMES]
    if _pron_cand:
        new_chars = [c for c in (new_chars or [])
                     if str(c.get("name") or "").strip() not in _PRONOUN_NAMES]
        prop_notes.setdefault("pronoun_candidates_dropped",
                              []).append("、".join(str(x) for x in _pron_cand))
    # 【#404 Q2 现场】集体名词同样不许变成角色资产：拆解把「工作组」写进 s1–s8 的
    # characters，`_promote_unknown` 于是把它当新角色报上来 —— 点「确认候选」
    # 会凭空建一个叫「工作组」的角色（一张立绘、一组 IPA 参考图），
    # 而镜头要的只是"几名穿工装的成员"。镜头侧的名单保留（那是群像站位），
    # 只把候选剔掉，并在 prop_notes 里留痕。
    _grp_cand = [c.get("name") for c in (new_chars or [])
                 if str(c.get("name") or "").strip() in _GROUP_NOUN_NAMES]
    if _grp_cand:
        new_chars = [c for c in (new_chars or [])
                     if str(c.get("name") or "").strip() not in _GROUP_NOUN_NAMES]
        prop_notes.setdefault("group_candidates_dropped",
                              []).append("、".join(str(x) for x in _grp_cand))
    return {
        "style_preset": preset,
        "scenes": [{"no": s["no"], "name": s["name"], "int_ext": s["int_ext"],
                    "tod": s["tod"],
                    "shot_count": sum(1 for sh in all_shots
                                      if sh["scene_no"] == s["no"])} for s in scenes],
        "shots": all_shots,
        "candidates": {"characters": _dedup(new_chars), "scenes": _dedup(new_scenes),
                       "props": _dedup(new_props)},
        "prop_notes": prop_notes,
        "grammar": grammar,
        "audit": _audit_res,
        "known_assets": {k: [x["name"] for x in v] for k, v in assets.items()},
    }


_SCENE_NO_RE = re.compile(r"^\s*\d+\s*[-\u2013\u2014_]\s*\d+\s*[-\u2013\u2014\s.\u3001]*")
# 尾部内景/外景/时段标注：[内][夜] / 【外景·日】 / （夜景） / (INT. NIGHT)
_SCENE_TAG_RE = re.compile(r"\s*[\[【(（][^\]】)）]{0,14}[\]】)）]\s*$")
_SCENE_TAG_KW = ("内", "外", "日", "夜", "晨", "昏", "景", "int", "ext", "day", "night", "dawn", "dusk")


def _norm_scene_name(name: str) -> str:
    """去掉剧本场号前缀与尾部内外景/时段标注（"1-1 公司年会大厅" → "公司年会大厅"）。

    剧本题头本身就是 "场号 场景名 [内][夜]"，拆解会把它整个当场景名，而 LLM 声明的
    候选又是剥掉标注的同名场景 → 同一场景建两份资产（实测 "末班 47 路公交 [内][夜]"
    与 "末班 47 路公交" 并存：一份有 2 张图、一份是空占位，而镜头 scene_name 恰好
    指向空占位那份，场景锚图因此永远解析不到）。
    """
    s = _SCENE_NO_RE.sub("", (name or "").strip()).strip(" -_.")
    changed = True
    while changed:
        changed = False
        m = _SCENE_TAG_RE.search(s)
        if not m:
            break
        inner = m.group(0).strip("[]【】()（） ")
        # 只剥带"内外景/时段"语义的尾巴；"医院（旧楼）"这类实质限定保留
        if any(k in inner.lower() for k in _SCENE_TAG_KW):
            s = s[:m.start()].strip(" -_.")
            changed = True
    return s


def norm_scene_name(name: str) -> str:
    """公开别名：confirm_candidates 建资产前必须用同一个归一，否则又会建出带场号的脏名字。"""
    return _norm_scene_name(name)


def _near_char_name(name: str, known: set[str]) -> str:
    """LLM 把角色名写错一个字时（"李铁柱"/"李跃柱"）归一到已声明的名字。

    只对 ≥3 字、同首字、同长度、仅差 1 字的组合生效——两字名（"王强"/"王刚"）
    差一个字就是完全不同的角色，宁可新建也不合并。
    """
    if not name or name in known:
        return ""
    for k in known:
        if k and len(k) == len(name) >= 3 and k[0] == name[0]:
            if sum(1 for a, b in zip(k, name) if a != b) == 1:
                return k
    return ""


def _dedup(items: list[dict]) -> list[dict]:
    """按名字去重（场景先剥场号前缀，避免 "1-1-公司年会大厅" 与 "公司年会大厅" 并存）。"""
    seen, out = set(), []
    for it in items:
        name = _norm_scene_name(it.get("name") or "") if it.get("name") else ""
        if name:
            if name in seen:
                continue
            seen.add(name)
            it["name"] = name
            out.append(it)
    return out


def _has_cn(s: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", s or ""))


def _strip_cn_glue(s: str) -> str:
    """把译文里残留的汉字摘掉并收干净标点。

    【#303 现场】本地小模型翻「裂开的牛皮纸信封」会给 `torn牛皮纸 envelope`——
    夹着一个词，整句就被 `_has_cn` 判死、丢掉，动作槽随之变空（P14 s14 实测：
    首帧提示词整条动作消失，画面出成"年轻人拿着纸回望"）。
    宁可掉一个修饰词，也不能把整句动作丢掉。
    """
    t = re.sub(r"[\u4e00-\u9fff]+", " ", s or "")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s+([,.;:])", r"\1", t)
    t = re.sub(r",\s*,+", ",", t)
    t = re.sub(r"\b(the|a|an)\s+\1\b", r"\1", t, flags=re.I)
    return t.strip(" ,.;")


# 镜头卡上"内容描述"字段：前端/数据库一律中文，组装英文提示词时读 `_en` 副本。
_EN_SLOT_FIELDS = ("action", "blocking", "light", "composition", "end_action",
                   "state", "atmosphere", "vfx_note", "character_path",
                   "camera_motivation", "axis_left", "axis_right", "axis_cross", "light_baseline",
                   "contact")


_EN_CACHE_PATH = Path(__file__).resolve().parents[2] / "data" / "zh2en_cache.json"


def _zh2en_cache_load() -> dict:
    try:
        return json.loads(_EN_CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _zh2en_cache_save(cache: dict) -> None:
    try:
        _EN_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _EN_CACHE_PATH.write_text(json.dumps(cache, ensure_ascii=False, indent=0),
                                  encoding="utf-8")
    except Exception:
        pass


def _zh2en_key(text: str, name_sig: str = "") -> str:
    # 【#355】加版本盐：翻译规则变了（人名走占位符）就整体失效一次旧缓存，
    # 否则 `阿俊` 被译成 `A Xian` 的旧译文会一直命中缓存，改代码也修不动画面。
    # 【#363 升到 n2】职业化角色名改走 `_ROLE_EN`（警察 A → police officer A）：
    # 缓存的**整句译文**里已经把 "Jing Cha A" 烘进去了，光改人名表不生效，
    # 必须换盐让这些句子重新翻一遍。
    # 【P47·2026-12-31】盐不能整体再升一版：那会把 3000+ 条与角色名无关的译文
    # 全部作废，在纯 CPU 的 4B 上重翻一集就是半小时。改成**只给含人名的句子**
    # 追加人名指纹（`name_sig`）——人名表一变，只有受影响的那几句换 key，
    # 其余句子继续命中旧缓存。P47 现场：`_ROLE_EN` 补了古装身份词之后，
    # "长老甲" 该是 "Elder A"，但整句译文仍从旧缓存里拿 "Zhang Lao"，画面修不动。
    salt = "n2|" + (f"{name_sig}|" if name_sig else "")
    return hashlib.sha1((salt + text.strip()).encode("utf-8")).hexdigest()[:16]


def _name_sig(text: str, name_en: dict) -> str:
    """句子里出现的角色名 → "中文=英文" 指纹（不含人名时返回空串，缓存不受影响）。"""
    if not text or not name_en:
        return ""
    hit = sorted(f"{k}={v}" for k, v in name_en.items() if k and k in text)
    return ",".join(hit)


_NAME_PH_RE = re.compile(r"[@＠]+\s*N\s*(\d+)\s*[@＠]+", re.I)
# 模型可能把占位符写坏（`@@N0@@` → `@N0@` / `@@ N 0 @@`），一律宽容还原；
# 实在认不出就退化成"这半句没有人名"，也不要把别人的名字塞进来。


def _mask_names(text: str, names: list) -> tuple:
    """把中文人名换成 `@@N0@@` 占位符，返回 (脱敏文本, {序号: 人名})。

    【#355 P22 s9 现场】动作「阿珊…目光从双卡收录机移到阿俊脸上」被译成
    `woman named A Xian's eyes … gaze shifts from dual-cassette recorder to
    man named A Xian` —— 两个人名都以 A 开头，翻译模型把**阿俊**写成了 **A Xian**，
    于是这一镜"看的是自己"，QC 判内容不符，视频层也会把两个人的身份搅在一起。
    根因：以前让人名直接进翻译器（期望它"按拼音"，但它每次都可能给不同拼法、
    还可能张冠李戴）。现在人名先换成不可译的占位符，译完再按**固定名表**还原，
    翻译器就没有机会改名字了。
    """
    if not text or not names:
        return text, {}
    mp, out = {}, text
    # 长名先换，避免「阿珊」吃掉「阿珊姐」的前缀
    for i, n in enumerate(sorted([x for x in names if x], key=len, reverse=True)):
        if n and n in out:
            mp[i] = n
            out = out.replace(n, f"@@N{i}@@")
    return out, mp


def _repair_glued_names(text: str, names: list[str]) -> str:
    """修"人名被粘在下一个词上"的英文（"Lao Chenstares" → "Lao Chen stares"）。

    【#391】根因在 `_unmask_names`：占位符被模型紧贴下一个词写（`@@N0@@stares`），
    还原后名字与动词连成一个不存在的词。当场已经补空格，但**老译文还在
    zh→en 缓存里**，rebuild 命中缓存就又读到粘连版。所以读缓存时也过一道。
    """
    if not text:
        return text
    for nm in sorted({n for n in names if n and len(n) >= 3}, key=len, reverse=True):
        text = re.sub(re.escape(nm) + r"(?=[a-z])", nm + " ", text)
    return text


def _unmask_names(text: str, idx2name: dict, name_en: dict) -> str:
    if not text:
        return text
    def _rep(m):
        n = idx2name.get(int(m.group(1)))
        if not n:
            return m.group(0)
        nm = name_en.get(n) or n
        # 【#391】占位符被模型直接粘在下一个词上（`@@N0@@stares`）时，还原后是
        # "Lao Chenstares fixedly"——一个不存在的词，模型按字母去理解这句动作。
        # 还原时若右侧紧跟字母/数字，补一个空格。
        # 【P47·2026-12-31】撇号不能算"粘连"：右侧是 `'` 时是在写所有格（'s / 're），
        # 补空格会拼出 "Zhang Lao 's lips open" / "Elder A 's" —— 英文里这是病句，
        # 底模会把它当成"一个叫 Lao 的人 + 另一个东西"。撇号必须紧贴人名。
        tail = text[m.end():m.end() + 1]
        if tail == "'":
            return nm
        if tail and (tail.isalnum() or tail == "_"):
            return nm + " "
        return nm
    return _NAME_PH_RE.sub(_rep, text)


# 职业/身份类角色名 → 英文称谓。剧本（尤其都市/刑侦/职场题材）大量用
# 「警察 A」「特警队」「护士 2」这种功能性名字，这类名字不能转拼音：
# "Jing Cha A" 在英文提示词里是一个叫 Jing Cha 的人，模型会照字面画。
# 匹配规则：从长到短找前缀，剩下的「A / B / 2 / 甲」当编号拼在后面。
_ROLE_EN = {
    "特警队": "SWAT team", "特警": "SWAT officer", "警察": "police officer",
    "刑警": "detective", "警探": "detective", "法医": "forensic examiner",
    "画像师": "police sketch artist", "法官": "judge", "律师": "lawyer",
    "检察官": "prosecutor", "医生": "doctor", "护士": "nurse", "保安": "security guard",
    "保镖": "bodyguard", "司机": "driver", "乘客": "passenger", "记者": "reporter",
    "主持人": "host", "服务员": "waiter", "店长": "shop manager", "店员": "shop assistant",
    "秘书": "secretary", "助理": "assistant", "管家": "butler", "保姆": "nanny",
    "快递员": "courier", "外卖员": "delivery rider", "工人": "worker", "士兵": "soldier",
    "军官": "officer", "路人": "bystander", "群众": "bystander", "学生": "student",
    "老师": "teacher", "同学": "classmate", "同事": "colleague", "邻居": "neighbour",
    # 【P47·2026-12-31】古装/仙侠/玄幻身份词。P47 ep1 现场：剧本里「长老甲 / 长老乙」
    # 走 LLM 拼音，双双被译成 "Zhang Lao" —— 英文提示词里两个不同的人同名同拼，
    # 出图必然被画成同一张脸，正反打变成一个人的独角戏；台词也跟着串了人。
    # 这批词按「前缀 + 编号」直译：长老甲 → Elder A、长老乙 → Elder B。
    "外门弟子": "outer-sect disciple", "内门弟子": "inner-sect disciple",
    "长老": "Elder", "掌门": "sect leader", "宗主": "sect master",
    "师尊": "Master", "师父": "Master", "弟子": "disciple", "护法": "guardian",
    "执事": "steward", "侍卫": "guard", "家丁": "servant", "宫人": "palace attendant",
    "师兄": "senior brother", "师姐": "senior sister",
    "师弟": "junior brother", "师妹": "junior sister",
    "修士": "cultivator", "散修": "rogue cultivator", "剑修": "sword cultivator",
    "丹师": "alchemy master", "魔修": "demonic cultivator", "刺客": "assassin",
    "黑衣人": "figure in black", "黑影": "shadowy figure", "蒙面人": "masked figure",
    "掌柜": "shopkeeper", "小二": "waiter", "镖师": "escort guard",
    "将军": "general", "王爷": "prince", "公主": "princess", "太子": "crown prince",
    "御医": "imperial physician", "太监": "eunuch", "信使": "messenger",
}
_ROLE_TAIL_RE = re.compile(r"^[\s\-_·]*([A-Za-z0-9甲乙丙丁一二三四五])?$")
# 中文序号 → 英文编号：长老甲 → Elder A、弟子二 → disciple 2。
# 不映射的话会拼出 "Elder 甲"，英文提示词里等于一个名字里带汉字的陌生人。
_CN_ORD = {"甲": "A", "乙": "B", "丙": "C", "丁": "D",
           "一": "1", "二": "2", "三": "3", "四": "4", "五": "5"}


def _role_en(name: str) -> str:
    """「警察 A」→ "police officer A"；不是职业名的返回 ""。"""
    n = str(name or "").strip()
    if not n or not _has_cn(n):
        return ""
    for zh in sorted(_ROLE_EN, key=len, reverse=True):
        if not n.startswith(zh):
            continue
        tail = n[len(zh):]
        m = _ROLE_TAIL_RE.match(tail)
        if not m:
            return ""
        en = _ROLE_EN[zh]
        tag = (m.group(1) or "").strip()
        if tag:
            tag = _CN_ORD.get(tag, tag)
            en = f"{en} {tag.upper() if tag.isascii() else tag}"
        return en
    return ""


async def _en_name_map(shots: list, cache: dict, model: str = "") -> dict:
    """片内人名 → 英文名，一次译完并缓存（不同的人必须不同拼法）。

    【#363 P24 现场】原实现把所有中文名一律丢给 LLM「转拼音」，于是剧本里的
    **职业化角色名**「警察 A」被译成 "Jing Cha A"、"警察 B" 被译成 "police officer B"
    （同片两种写法，且前者在英文提示词里等于一个叫 Jing Cha 的人）。
    职业/身份类角色名先按 `_ROLE_EN` 表直译（警察 A → police officer A），
    只有真正的姓名才走拼音。
    """
    names: list = []
    for sh in shots:
        for n in (sh.get("characters") or []):
            n = str(n).strip()
            if n and _has_cn(n) and n not in names:
                names.append(n)
    if not names:
        return {}
    out, miss = {}, []
    for n in names:
        # 职业名先判、且优先于缓存：旧缓存里存过拼音版（"Jing Cha A"），
        # 一旦先读缓存，角色称谓映射永远不生效（P24 s5 现场）。
        role = _role_en(n)
        if role:
            out[n] = role
            cache["name::" + n] = role
            continue
        v = cache.get("name::" + n)
        if isinstance(v, str) and v.strip() and not _has_cn(v):
            out[n] = v.strip()
            continue
        miss.append(n)
    if not miss:
        return out
    payload = {f"n{i}": n for i, n in enumerate(miss)}
    sys_p = ("把每个中文人名转成英文拼音名：姓在前、名在后，首字母大写，用空格分开，"
             "不加引号、不加句号、不加任何说明。**不同的人必须给出不同的拼法**。"
             "只输出一个 JSON 对象，键与输入完全一致。")
    try:
        data = await _chat_json(json.dumps(payload, ensure_ascii=False), sys_p,
                                model=model, num_ctx=2048, num_predict=512)
    except Exception:
        data = {}
    if isinstance(data, dict):
        for i, n in enumerate(miss):
            v = data.get(f"n{i}")
            if isinstance(v, str) and v.strip() and not _has_cn(v):
                v = v.strip().strip(".").strip()
                # 两个人拿到同一个拼法等于没修，直接弃用
                if v and v not in out.values():
                    out[n] = v
                    cache["name::" + n] = v
    return out


def _gender_of(chars: dict, name: str) -> str:
    """角色性别（male / female / 空）——从角色卡 identity 首段读。

    角色表没有 gender 列，性别写在 `prompt_json.identity` 里（"female, 25 years old"）。
    """
    j = (chars or {}).get(name) or {}
    ident = str(j.get("identity") or "").lower()
    if "female" in ident or "woman" in ident or "girl" in ident:
        return "female"
    if "male" in ident or "man" in ident or "boy" in ident:
        return "male"
    return ""


def _pronoun_en(chars: dict, names: list[str] | None) -> str:
    """本镜主角的英文代词（女 she / 男 he）。

    【#202】原先动作句、补绑句、反应短语三处全是写死的 "he"。
    P9 s19 领衔的是林晚（female），首帧提示词里因此写成
    "he glances up at the flickering light"，出来就是一张男人的脸——
    用户看到的是"画错人"，本质是代词没跟性别走。
    """
    names = [n for n in (names or []) if n]
    if not names:
        return "he"
    return "she" if _gender_of(chars, names[0]) == "female" else "he"


async def _translate_shot_slots(shots: list[dict], model: str = "") -> None:
    """把镜头卡的中文内容字段批量翻成英文，写进 shot['_en']（后台用，不落库）。

    用户口径（2026-12-09）：提示词输入全中文、英文只做后台转换、前端不显示英文。
    所以拆解输出中文 → 组装英文提示词前在这里统一过一次翻译；翻译失败时
    各取值点自动回退中文原值（宁可能力弱一点，也不能整条链路断掉）。
    译文按「中文原文 hash」落盘缓存：rebuild-prompts 反复重组装时不再调 LLM。
    """
    cache = _zh2en_cache_load()
    # 【#355】先把片内人名译成固定英文名，再拿它当「还原表」
    name_en = await _en_name_map(shots, cache, model=model)
    items: dict[str, str] = {}
    masked: dict[str, dict] = {}
    orig: dict[str, str] = {}
    for i, sh in enumerate(shots):
        slots = sh.get("image_slots") or {}
        for f in _EN_SLOT_FIELDS:
            if f in ("light", "composition"):
                v = str(slots.get(f) or "")
            elif f == "action":
                v = str(sh.get("action") or "")
            else:
                v = str(sh.get(f) or "")
            v = v.strip()
            if not v:
                continue
            if not _has_cn(v):
                sh.setdefault("_en", {})[f] = v      # 本来就是英文，直接用
                continue
            mv, idx2name = _mask_names(v, list(name_en))
            # 整格就是一个人名（轴线左右位）时不必问翻译器，直接用固定名
            _only = _NAME_PH_RE.fullmatch(mv.strip())
            if _only:
                _nm = idx2name.get(int(_only.group(1)))
                if _nm and name_en.get(_nm):
                    sh.setdefault("_en", {})[f] = name_en[_nm]
                    continue
            k = _zh2en_key(v, _name_sig(v, name_en))
            if cache.get(k):
                # 【#391】缓存里的老译文可能带着"人名粘连"（见 _repair_glued_names）
                sh.setdefault("_en", {})[f] = _repair_glued_names(
                    cache[k], list(name_en.values()))
            else:
                items[f"{i}|{f}"] = mv
                masked[f"{i}|{f}"] = idx2name
                orig[f"{i}|{f}"] = v
    for sh in shots:
        sh.setdefault("_en", {})
    if not items:
        _zh2en_cache_save(cache)
        return
    sys_p = ("你是影视分镜的中文→英文译者。把中文镜头描述译成简洁、具体、可视觉化的英文短语："
             "保留人名/地名并用拼音，动词具体，不加评论、不加引号、不加句号。"
             # 【#338】动作句的主语不许丢：中文"铁锹挖出白骨"译成 "half-bone emerges
             # from earth" 之后，画面就只剩骨头自己浮出来（见 _restore_tool_subject）。
             "动作句必须保留**施动者**（人、手、工具、道具）作主语，不许改成被动句或无主语句："
             "铁锹挖出白骨 → a spade digs out a half-bone，不是 a half-bone emerges from earth；"
             "青铜灯亮起照亮鬼影 → a bronze lamp flares up and lights the ghostly figure。"
             "键名为 camera_motivation 的项要译成「as / when / after + 具体动作事件」的从句，"
             "只描述是什么事件带动了镜头（如 as he looks down at the list），"
             "不要写成 shot type、不要写成运镜指令、不要出现 camera 这个词。"
             "键名为 axis_left / axis_right 的项**只输出人名拼音**，不加任何描述词、"
             "不加 on the left 之类的方位短语（方位由程序拼）。"
             "键名为 axis_cross 的项译成「because / as + 具体原因」的从句"
             "（如 because we cut into his point of view），只写越轴的理由，"
             "不要复述谁在左谁在右。"
             "键名为 light_baseline 的项是**本场主光基线**，译成一句可执行的英文光位描述："
             "光源方向 + 色温 + 明暗反差（如 cool blue key light raking in from upper left, "
             "deep crushed shadows），不要写成 lighting: 前缀、不要写成调色预设名。"
             "译文里**绝对不能出现汉字**：道具名拿不准就用英文通用名"
             "（牛皮纸信封 → kraft paper envelope，工牌 → ID badge），人名用拼音。"
             # 【#355】人名已换成占位符，翻译器不许再自己起名（见 _mask_names）
             "文本里形如 `@@N0@@` 的占位符是**人名**，必须**原样保留**，"
             "位置不变、不译、不改写、不省略。"
             "只输出一个 JSON 对象，键与输入完全一致，值为英文字符串。")
    prompt = json.dumps(items, ensure_ascii=False)
    # 【#303】批量翻译会漏项：P14 s14 的动作「周城松开被攥住的手腕，目光死死盯着裂开的
    # 牛皮纸信封」在 34 镜一次批量里没被译出来，于是 `_action_short` 吃中文返回空串，
    # 首帧提示词**整条动作消失**，模型只能照着道具和 "key object centered" 瞎画
    # （s14 出成"年轻人拿着纸回望"）。
    # 挖到两层原因，都已修：
    # a) 小模型会把长 sys_p 里那几个"键名规则"当成模板，**只回 camera_motivation/
    #    axis_left/light_baseline 三个键**，输入键被整组丢弃（插桩实测三次全这样）；
    #    → 重问时改用极短 sys_p，并把"只有一个待译项时取任意一个非空值"作为兜底。
    # b) 译文里夹汉字（`torn牛皮纸 envelope`）会被 `_has_cn` 整句判死；
    #    → 改成 `_strip_cn_glue` 摘字重收。
    sys_p_short = ("你是影视分镜的中文→英文译者。把输入 JSON 里每个值译成简洁、具体、"
                   "可视觉化的英文短语（人名用拼音，动词具体，不加引号句号）。"
                   "译文里绝对不能出现汉字。"
                   "形如 `@@N0@@` 的占位符是人名，必须原样保留，不译不改不省略。"
                   "**输出的键必须与输入完全一致，不要增删键、不要换键名**。"
                   "只输出一个 JSON 对象。")
    for _round in range(3):
        if not items:
            break
        _sys = sys_p if (_round == 0 and len(items) > 3) else sys_p_short
        try:
            data = await _chat_json(json.dumps(items, ensure_ascii=False), _sys,
                                    model=model, num_ctx=8192, num_predict=6144)
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        # 兜底：只问一项、模型却换了键名——只要它回了唯一一个像译文的字符串就认。
        if len(items) == 1 and not any(k in data for k in items):
            _vals = [v for v in data.values() if isinstance(v, str)]
            if len(_vals) == 1:
                data = {list(items)[0]: _vals[0]}
        still: dict[str, str] = {}
        for k, zh in items.items():
            i_s, f = k.split("|", 1)
            v = data.get(k)
            if isinstance(v, str) and v.strip():
                v2 = v.strip()
                if _has_cn(v2):
                    # 译文里夹了汉字就摘掉再收，别整句扔掉（见 _strip_cn_glue）
                    v2 = _strip_cn_glue(v2)
                # 【#355】占位符还原成固定英文名（见 _mask_names）
                v2 = _unmask_names(v2, masked.get(k) or {}, name_en)
                v2 = _repair_glued_names(v2, list(name_en.values()))
                if v2 and not _has_cn(v2) and len(v2.split()) >= 2:
                    shots[int(i_s)].setdefault("_en", {})[f] = v2
                    cache[_zh2en_key(orig.get(k) or zh, _name_sig(orig.get(k) or zh, name_en))] = v2
                    continue
            still[k] = zh
        items = still
    _zh2en_cache_save(cache)


def _translate_shot_slots_sync(shots: list[dict]) -> None:
    """同步包装（供 rebuild-prompts 这类同步路由用；缓存命中时不产生 LLM 调用）。

    【#325 P18 现场】原实现只在"没有事件循环"时才 `asyncio.run`，有循环就直接返回。
    `confirm-candidates` 是 async 路由，它内部会调 `reassemble_episode_prompts`
    重组装 20 镜提示词——于是翻译整步被静默跳过，英文提示词里漏进了中文：
      视频层 `action beats: [0s-1s] 陈九斤满脸血污死死拽住惊恐徒弟`
      图像层 `night, 冷蓝主光 + 低反差`
    H3/Qwen-Image 对混语提示词的理解会明显变差（同一镜其它英文词被稀释）。
    现在：已有事件循环时，另开线程跑一个独立 loop，等它跑完再继续。
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(_translate_shot_slots(shots))
        except Exception:
            pass
        return
    import threading
    box: dict = {}

    def _work() -> None:
        try:
            asyncio.run(_translate_shot_slots(shots))
        except Exception as e:      # 翻译失败要让调用方回退中文，而不是炸掉重组装
            box["err"] = e

    th = threading.Thread(target=_work, name="zh2en", daemon=False)
    th.start()
    th.join()
    if box.get("err"):
        print(f"[#325] 重组装翻译失败（提示词保留中文原值）：{box['err']}", flush=True)


def _en_of(shot: dict, field: str, fallback: str = "") -> str:
    """取某字段的英文本（无则回退原值）。"""
    v = ((shot.get("_en") or {}).get(field) or "").strip()
    return v or (fallback or "")


def _rig_of_row(row) -> dict | None:
    """镜头行上的线控运镜 spec（#213）。

    空串/坏 JSON/空字典一律返回 None —— 组装时就退回 camera_move 那套形容词，
    不能让一条脏 spec 把整镜视频提示词的运镜段变成空。
    """
    raw = getattr(row, "camera_rig_json", "") or ""
    if not raw.strip():
        return None
    try:
        d = json.loads(raw)
    except Exception:
        return None
    return d if isinstance(d, dict) and d else None


_RAIN_CUE = ("暴雨", "大雨", "小雨", "雨夜", "雨幕", "下着雨", "淋雨", "雨水", "雷雨")
_RAIN_TOKEN_RE = re.compile(r"\b(rain|rainy|rainfall|downpour|drizzle|shower|rain\s?streaks?)",
                            re.I)


def _prop_scale_guard(prompt: str, framing: str, n_cast: int, n_props: int = -1) -> str:
    """【#357】"揭示镜"的道具语汇不能在中/全景里当主角用。

    现场（P22 s5）：镜头卡是「阿俊冲进唱片行，柜台上的双卡收录机」，
    走的是"揭示"镜任务，于是模板给了 `key object centered, sharp detail`；
    与全景"人要占不到 1/3 画高、店面和货架主导画面"直接打架，
    出图变成**一台占满半个画幅的巨型收录机 + 一个站在后面的人**
    （QC：收录机占身高 100%，上限 16%，prop_scale fail）。
    口径：只要画面里有人、且景别是中景或更松，就把"物件居中特写"换成
    "按真实尺寸摆在画面里、和家具/人做尺度对照"。
    """
    p = str(prompt or "")
    if not p or "key object centered" not in p:
        return p
    # 【#405 Q2 现场】这一镜压根没有道具（`props=[]`），模板却照样吐了
    # `key object centered` —— s9「阿婆与禾禾对谈」的首帧提示词里于是出现
    # "the key object keeps its true real-world size …, measured against the person"，
    # 模型只能自己发明一个物件摆在两人之间（水墨冒烟首帧果然多出一件东西）。
    # 没有道具就把这半句整段删掉，而不是换成"按真实尺寸摆"。
    if n_props == 0:
        for _clause in ("key object centered, sharp detail",
                        "the key object keeps its true real-world size in the scene, "
                        "measured against the architecture around it and the person "
                        "standing beside it, occupying only a small part of the frame"):
            p = p.replace(f"{_clause}, ", "").replace(f", {_clause}", "").replace(_clause, "")
        p = re.sub(r"\s{2,}", " ", p)
        p = re.sub(r"\s*,\s*(?=,)", "", p)      # ", ," → ","
        p = re.sub(r",\s*,", ",", p)            # 兜底再压一次
        return p.strip(" ,")
    if n_cast <= 0:
        return p
    from . import director_pass as _dp
    idx = _dp.size_idx(framing or "")
    # 近景/特写（idx>=3）允许物件占画面；中景及更松一律按真实尺寸摆位
    if idx >= 3:
        return p
    fixed = p.replace(
        "key object centered, sharp detail",
        "the key object keeps its true real-world size in the scene, measured against "
        "the architecture around it and the person standing beside it, occupying only a "
        "small part of the frame")
    return fixed


def _weather_guard(prompt: str, int_ext: str, rainy: bool) -> str:
    """【#342】室外镜的降雨持续性守卫（只补词，不改别的）。

    只对**室外**生效：室内镜的天气由 `_gate_weather_on_save` 反向清掉，
    两边口径必须互斥，否则刚补上就被门禁删。
    """
    p = str(prompt or "")
    if not rainy or str(int_ext or "").strip() != "外":
        return p
    if _RAIN_TOKEN_RE.search(p):
        return p
    return (f"{p}, heavy rain falling through the frame, visible rain streaks in the air, "
            "soaked wet ground mirroring the light, rain splashing off surfaces")


_UMBRELLA_OPEN_CN = ("撑开雨伞", "撑伞", "撑开伞", "打开伞", "举伞", "伞撑开")
# 【#359i P23 s2 现场】废墟/荒野是**近地外景**，画面里不该出现"云海 + 明月 + 仙山"。
# 仙侠风格锁里剔过 "sea of clouds"，但剔词只是"不再说"，模型仍会按题材先验自己补上：
# s1（同一场）是夜雨泥地，s2 变成云海明月——同一场戏的光与天光都不连续。
# 所以对这类近地外景补一句否定，把天空压回"阴沉/夜色"。
# 【#415 Q2 现场】这串天空否定原来写死"夜"，套到**白天**的近地外景上就自相矛盾：
# s1 提示词里同时出现 `day, side light natural light` 和 `overcast night sky … storm-lit`，
# 出图直接把白天的校门口拍成深夜，还顺手拉出一根 LED 路灯杆（年代也对不上）。
# 口径：天空否定只负责"压掉云海仙山明月"，昼夜由镜头卡自己说——卡片是白天就给白天的天。
_CLOUD_NEG_NIGHT = (", overcast night sky with heavy low cloud, the sky dark and storm-lit, "
                    "no sea of clouds, no floating peaks in the distance, no moon")
_CLOUD_NEG_DAY = (", overcast pale grey sky with heavy low cloud, flat diffuse daylight, "
                  "no sea of clouds, no floating peaks in the distance, no moon, no sun disc")
_CLOUD_NEG = _CLOUD_NEG_NIGHT
_DAY_CUE_RE = re.compile(r"\b(day|daylight|daytime|morning|noon|afternoon|sunny)\b", re.I)
_NIGHT_CUE_RE = re.compile(r"\b(night|nightfall|dusk|midnight|evening|dawn)\b", re.I)


def _cloud_neg_for(prompt: str) -> str:
    """【#415】按镜头卡已有的昼夜线索挑天空否定串；说不清时按夜（原口径）。"""
    p = str(prompt or "")
    if _NIGHT_CUE_RE.search(p):
        return _CLOUD_NEG_NIGHT
    if _DAY_CUE_RE.search(p):
        return _CLOUD_NEG_DAY
    return _CLOUD_NEG_NIGHT
# 【#359k P23 s8/s10 现场】内景（军帐）反过来漏天：帐后敞开着一大片雪山云海。
# 场景概念里没有"封闭"这句（那句话只写在场景板模板里），分镜提示词就只剩"帐内+夜"，
# 模型按仙侠先验把后墙去掉。内景必须写死"有墙有顶、天空不可见、只一个门帘"，
# 并补一句"内景是亮的、能看清结构"——s7/s9 两镜因为只有冷蓝主光，整个帐内被压成纯黑。
_INTERIOR_CLOSE = (", the space is fully enclosed by walls and a roof, the sky is not visible, "
                   "only one narrow doorway and no window, no landscape inside the "
                   "room, the interior is lit and readable, the set dressing clearly visible")
# 【#406 P31 s16 现场】原来这句写死「doorway closed by a felt curtain」（毡帘门）——
# 它本来是给军帐写的，套到**崖洞深处**这类派生内景上，模型就在岩壁上挂了一幅垂帘、
# 还给洞口加了门槛，铜镜特写被画成"殿内挂帘的屋子"。内景守卫只该管"有墙有顶、
# 没有窗、有光可读"，门是什么门交给场景概念本身。
# 【#391】原来这句尾巴写死了仙侠陈设：「warm bronze oil lamps, carved beams and draped
# fabric clearly visible」。它对军帐成立，套到**现代/古装民居/阁楼**上就是凭空加料——
# P30 废弃阁楼 25 镜全带着"雕梁 + 垂幔 + 青铜油灯"，模型照着画帷幔和青铜灯，
# 而这一场的唯一光源是道具「陶土油灯」。内景守卫只管"有墙有顶、有光可读"，
# 陈设交给场景概念，不在这里替导演加家具。
_LOW_GROUND_RE = re.compile(r"废|荒|野|战场|山道|林间|村|镇|墓|洞|谷底")


def _sky_guard(prompt: str, scene_text: str, int_ext: str) -> str:
    """天空/空间守卫：近地外景压云海仙山，内景写死"封闭 + 有光"。

    【#359i 第二版现场】外景只写否定（no sea of clouds）没用：s2 照样是云海 + 明月 +
    悬浮山峰。底模对否定的响应远弱于题材先验，所以改成**正向描述**（heavy low cloud /
    dark storm light）再带两句否定，让它画一个具体的天。

    【#359k】内景走反向的同一原理：不写"墙"，模型就自己开窗。内景补"四面有墙体有顶、
    天空不可见、只一道门帘"，并补"内景是亮的"，否则夜景内景会被压成黑底剪影。
    """
    p = str(prompt or "")
    _ie = str(int_ext or "").strip()
    if not p:
        return p
    # 【#388-AH 三修】纯物件帧不写空间：内景守卫那串"四面有墙有顶、只一道门帘、
    # 油灯照出雕梁"会被当成"要拍这个房间"，而物件特写（屏幕/道具微距）根本没有房间——
    # s24 的屏幕里就整块画成了染缸房（一块监控画面）。带物件标记的串直接跳过。
    if (_NO_PERSON_FRAME_RE.search(p)
            or "object only, no person in frame" in p.lower()):
        return p
    if _ie == "外":
        if "heavy low cloud" in p.lower():
            return p
        if not _LOW_GROUND_RE.search(str(scene_text or "")):
            return p
        # 【#415】昼夜由镜头卡决定：白天补白天的天，别再一律写"夜"
        return p + _cloud_neg_for(p)
    if _ie == "内":
        if "fully enclosed by walls" in p:
            return p
        return p + _INTERIOR_CLOSE
    return p


def _umbrella_guard(prompt: str, cn_text: str) -> str:
    """【#342】"撑开雨伞"必须真的撑开。

    P21 s1 的卡写着「陈老撑开雨伞面向林默」，翻译器只给了 `holding an umbrella`，
    道具槽又是折伞设定（`a compact black folding umbrella`），出图就是一把折着的伞，
    暴雨里撑着把收好的伞——动作与道具都没错，语义整体错了。
    这里只在中文写了"撑开/撑/打开"且英文没写 open 时补一句姿态。
    """
    p = str(prompt or "")
    cn = str(cn_text or "")
    if not p or not any(k in cn for k in _UMBRELLA_OPEN_CN):
        return p
    if "umbrella" not in p.lower():
        return p
    # 【#342 二修】只"追加"没用：同一段提示词里还留着两处折伞事实——
    # ① 道具槽 `a compact black folding umbrella`（设定给的是折伞），
    # ② 动作句 `holding an umbrella`（状态被翻译丢掉）。
    # 追加句的权重压不过这两处，P21 s1 第三版依旧画一把折着的伞（刚剔了参考图也一样）。
    # 所以这里就地改写：把 folding 改成 open，把动作句补成"举过头顶"。
    out = re.sub(r"(?i)\b(?:a|an|the)\s+(?:\w+\s+){0,3}?folding umbrella\b",
                 "an open black umbrella", p)
    out = re.sub(r"(?i)holding an umbrella\b(?![^,]{0,14}\bopen\b)",
                 "holding an open umbrella up over the head", out)
    if re.search(r"\bopen(ed)?\b[^,]{0,24}\bumbrella|umbrella\b[^,]{0,30}\b(open|spread|unfolded)|open black umbrella",
                 out, re.I):
        return out
    return (f"{out}, the umbrella is held open overhead, its canopy spread above the character, "
            "the shaft gripped in one raised hand")


# 【#419】补上 skin/face_detail/headdress：老项目里某角色写了 identity+clothing 就算"不弱"，
# 于是"肤/六项五官"永远是空的；这两项是跨镜锁脸的主锚，缺了就等于没有脸。
_CAND_LOOK_KEYS = ("identity", "appearance", "skin", "face_detail", "face", "hair",
                   "headdress", "clothing")


def cand_slots_weak(c: dict) -> bool:
    """候选角色的外观槽位是否"等于没有"。

    只判"能不能拼出外观锚"，不判设计好坏：identity/appearance/face/hair/clothing
    全空时 `_flatten_slots` 返回空串，`_char_short` 只剩一个肤色词，
    这种镜头提示词等于没写人长什么样。
    """
    return not any(_clean((c or {}).get(k)) for k in _CAND_LOOK_KEYS)


# 【#388 P28 现场】道具候选永远带着 `category: "core"`（拆解层必填），
# 而 category 不是"外观槽"——把它算进判据，`_cand_weak` 永远返回 False，
# 道具就永远不进补全队列：B 轮两个道具（机械臂 / 操纵杆）到最后仍是
# 只有 name + description，镜头提示词里的道具等于没写外观。
_WEAK_SKIP_FIELDS = {"prop": ("category",)}


def _cand_weak(etype: str, c: dict) -> bool:
    """候选实体是否"只有名字+描述"（该类型的槽位一个都没填）。"""
    if etype == "character":
        return cand_slots_weak(c)
    fields = tuple(f for f in (SLOT_FIELDS.get(etype) or ())
                   if f not in _WEAK_SKIP_FIELDS.get(etype, ()))
    return not any(_clean((c or {}).get(k)) for k in fields)


_G_MALE = ("少年", "少年郎", "小子", "师兄", "师弟", "汉子", "小伙", "他")
_G_FEMALE = ("少女", "姑娘", "师姐", "师妹", "妇人", "女子", "女弟子", "她")


def _gender_of_text(text: str) -> str:
    """从一段中文里判性别：男/女线索谁多听谁的，平手返回空串。"""
    t = str(text or "")
    m = sum(t.count(w) for w in _G_MALE)
    f = sum(t.count(w) for w in _G_FEMALE)
    if m > f:
        return "male"
    if f > m:
        return "female"
    return ""


def _gender_evidence(db, project_id: int, name: str) -> str:
    """按剧本里「名字所在行」的人称/称呼判角色性别（P44）。

    为什么必须用代码判：本地 4B/8B 模型在名字中性（陆小满/小满/林安）时稳定猜成女性，
    连写进提示词也照猜；而剧本原文里「他决定先适应」「他蹲在角落」是硬证据。
    证据不足返回空串，交给模型。
    """
    from ..db import Episode
    nm = str(name or "").strip()
    if not nm:
        return ""
    try:
        rows = db.scalars(select(Episode).where(Episode.project_id == project_id)).all()
    except Exception:
        return ""
    m = f = 0
    for ep in rows:
        for line in (ep.script_text or "").splitlines():
            if nm not in line:
                continue
            m += sum(line.count(w) for w in _G_MALE)
            f += sum(line.count(w) for w in _G_FEMALE)
    if m > f:
        return "male"
    if f > m:
        return "female"
    return ""


_FEM_HAIR = ("braid", "bun", "hairpin", "ponytail", "tied up", "updo")
_MALE_HAIR = "short black hair, roughly tied back"


def _force_gender(slots: dict, gender: str) -> dict:
    """把判定出的性别钉进 identity / hair，清掉与性别冲突的发饰词。"""
    if not gender or not isinstance(slots, dict):
        return slots
    other = "female" if gender == "male" else "male"
    ident = _clean(slots.get("identity")) or ""
    if not ident.lower().startswith(gender):
        rest = ident[len(other):].lstrip(", ") if ident.lower().startswith(other) else ident
        slots["identity"] = f"{gender}, {rest}".strip(", ") if rest else gender
    hair = _clean(slots.get("hair")) or ""
    if gender == "male" and any(w in hair.lower() for w in _FEM_HAIR):
        slots["hair"] = _MALE_HAIR
    if gender == "female" and "beard" in hair.lower():
        slots["hair"] = "neatly tied back, black"
    return slots


async def prefill_new_entities(db, project_id: int, preset: str, genre: str,
                               new_chars: list[dict] | None = None,
                               new_scenes: list[dict] | None = None,
                               new_props: list[dict] | None = None,
                               ep_label: str = "") -> dict:
    """【#387/#388】拆解尾段：把只有名字+描述的候选实体补成可渲染的设计。

    #387 只补了角色（char_looks 必须有外观锚）。#388 扩到场景与道具，原因在 P27 现场：
    拆解返回的 7 个道具全是 `{name, description, category}`、3 个场景只有 name + description，
    `subject` / `space` / `light` 全空 →
      · 装配镜头提示词时 `_prop_tokens_for` / `_scene_concept_for` 拿不到任何外观词，
        首帧提示词里的道具与场景等于没描述（模型自由发挥）；
      · 「确认候选」阶段再同步补这 10 个实体，实测 >60 s，客户端必超时（README #386 第 ③ 条）。

    现在在拆解尾段一次性补完，装配提示词时就有词，确认候选也不必再补。
    失败/超时只影响词粗细，不阻断拆解。
    return: {"character": n, "scene": n, "prop": n}
    """
    buckets: list[dict] = []
    for etype, lst in (("character", new_chars), ("scene", new_scenes), ("prop", new_props)):
        for c in (lst or []):
            nm = _s((c or {}).get("name")).strip()
            if nm and _cand_weak(etype, c):
                buckets.append({"entity_type": etype, "name": nm,
                                "description": c.get("description") or "",
                                "_ref": c})
    out = {"character": 0, "scene": 0, "prop": 0}
    if not buckets:
        return out
    try:
        from .. import settings as _settings
        _cpu = str(_settings.get("server", "ollama_num_gpu", "") or "").strip() == "0"
    except Exception:
        _cpu = False
    bs, to = (3, 300) if _cpu else (6, 120)
    got: dict = {}
    for i in range(0, len(buckets), bs):
        chunk = buckets[i:i + bs]
        payload = [{"entity_type": b["entity_type"], "name": b["name"],
                    "description": b["description"]} for b in chunk]
        try:
            part = await asyncio.wait_for(
                prefill_candidates_batch(db, project_id, payload,
                                         genre=genre, style_hint=preset), timeout=to)
        except asyncio.TimeoutError:
            print(f"[#388] 槽位补全超时（{to}s，第 {i // bs + 1} 批）{ep_label}", flush=True)
            part = {}
        except Exception as e:
            print(f"[#388] 槽位补全失败（第 {i // bs + 1} 批）："
                  f"{type(e).__name__}: {e}{ep_label}", flush=True)
            part = {}
        if part:
            got.update(part)
    for b in buckets:
        slots = got.get((b["entity_type"], b["name"])) or {}
        ref = b["_ref"]
        if isinstance(slots, dict) and slots:
            # 【P44】角色性别先用剧本原文定死，再让模型词落地：
            # 模型对中性名字稳定猜 female（陆小满→female/braid），换成提示词也照猜。
            if b["entity_type"] == "character":
                _g = _gender_evidence(db, project_id, b["name"])
                if _g:
                    slots = _force_gender(dict(slots), _g)
                    print(f"[P44] 性别按剧本判定：{b['name']} → {_g}{ep_label}", flush=True)
            for k, v in slots.items():
                if v and not _clean(ref.get(k)):
                    ref[k] = v
        if not _cand_weak(b["entity_type"], ref):
            out[b["entity_type"]] += 1
    if any(out.values()):
        print(f"[#388] 拆解阶段补齐槽位：角色 {out['character']} / 场景 {out['scene']} / "
              f"道具 {out['prop']}（候选 {len(buckets)} 个）{ep_label}", flush=True)
    else:
        print(f"[#388] 槽位补全未生效：{len(buckets)} 个候选仍只有名字{ep_label}", flush=True)
    return out


async def prefill_new_characters(db, project_id: int, preset: str, genre: str,
                                 new_chars: list[dict], ep_label: str = "") -> int:
    """兼容旧签名：只补角色（#387 起用 `prefill_new_entities` 一次补三类）。"""
    r = await prefill_new_entities(db, project_id, preset, genre,
                                   new_chars=new_chars, ep_label=ep_label)
    return int(r.get("character") or 0)


async def _assemble_shot_prompts(db, project_id: int, preset: str, shots: list[dict],
                                 new_chars: list[dict], new_scenes: list[dict],
                                 lifelike: bool = True, lifelike_full: bool = False,
                                 episode_id: int | None = None):
    """每镜头首帧/尾帧/视频提示词组装（M2.6 源码级增强版）。

    流程（借鉴 Jellyfish shot_video_prompt_pack + ArcReel 模板引擎）：
    1. 先做镜头连续性计算（动作拍点 / 屏幕朝向 / 前后承接）；
    2. 每个 stage 取可编辑模板（项目默认 > 全局默认 > 内置），变量由代码算好注入；
    3. 模板缺失/写坏时回退到原代码组装函数，保证链路不断。
    """
    from ..db import Character, Prop, Scene
    from .continuity import apply_continuity, beats_text, pick_beat, split_beats
    from .prompt_templates import render, resolve
    from . import post_pipeline as _pp
    from ..style_vocab import combined_shot_vocab
    from ..light_grades import apply_grade
    from ..db import Project as _Proj
    # 室内镜的天气类特效必须在**组装提示词之前**清掉，否则闪电/雨的 token
    # 已经写进 image/video prompt，落库时再改 vfx_type 也捞不回来（#193）。
    for _sh in shots:
        _gate_vfx_indoor(_sh)
    _proj = db.get(_Proj, project_id)
    _genre = (getattr(_proj, "genre", "") if _proj else "") or ""
    # 【#342】本集是否"在雨里"：优先看剧本正文，其次看场景名。
    _rainy_episode = False
    try:
        _script_txt = ""
        if episode_id:
            from ..db import Episode as _Ep
            _ep = db.get(_Ep, episode_id)
            _script_txt = (_ep.script_text or "") if _ep else ""
        _rainy_episode = bool(
            any(k in _script_txt for k in _RAIN_CUE)
            or any("雨" in str(sh.get("scene_name") or "") for sh in shots))
    except Exception:
        _rainy_episode = False
    # 全片光影/色彩预设（RHTV 节点底部那类滤镜层）：只写提示词，不耗 token、不调云端
    _proj_grade = (getattr(_proj, "light_grade", "") if _proj else "") or ""
    # 【#307】颜值档：glow/fresh/raw。glow 时人物镜要"美型脸 + 亮面主光 + 眼神光"，
    # 否则叠上 photo 族的减分链（细斑/妆不匀/无轮廓光）人物会被压成灰的。
    try:
        from ..beauty import level_of_project as _level_of_project
        _beauty = _level_of_project(_proj) if _proj else ""
    except Exception:
        _beauty = ""

    chars = {c.name: json.loads(c.prompt_json or "{}")
             for c in db.scalars(select(Character)
                                 .where(Character.project_id == project_id)).all()}
    scenes_db = {s.name: s for s in db.scalars(select(Scene)
                 .where(Scene.project_id == project_id)).all()}
    props_db = {p.name: p for p in db.scalars(select(Prop)
                .where(Prop.project_id == project_id)).all()}
    base_looks = {c.name: (c.base_prompt or "")
                  for c in db.scalars(select(Character)
                                      .where(Character.project_id == project_id)).all()}
    for c in new_chars:
        chars.setdefault(c["name"], c)
    for s in new_scenes:
        if s.get("name"):
            scenes_db.setdefault(s["name"], _SceneStub(s))

    s = get_style(preset)

    # 中文内容字段 → 英文副本（后台翻译；前端/数据库仍保留中文）
    await _translate_shot_slots(shots)

    # 0) 连续性预计算：动作拍点 + 屏幕朝向 + 承接关系（就地写入 shots）
    for shot in shots:
        shot["action_beats"] = split_beats(_en_of(shot, "action", shot.get("action", "")))
        shot.setdefault("atmosphere", "")
    golden.inherit_states(shots)   # 跨镜持久状态账本（伤/湿/手持物）→ carried_state
    # #174 轴线执法也在这里跑一遍：rebuild-prompts 不经过拆解流程，从库里读出来的
    # 轴线可能是历史数据（没有 axis 字段的旧镜头全空），这里能顺手补齐+纠偏。
    _enforce_axis(shots)
    # #175 光影连续性：与轴线同一位置、同一理由（跨场取基线，且要赶在提示词组装之前）
    _enforce_light(shots)
    apply_continuity(shots)
    _fix_empty_blocking(shots)     # "characters 有人、blocking 写空镜" 的自相矛盾数据
    # 跨镜承接锚：上一镜 (结束状态, 站位, 人数)。必须在 inherit_states 之后建，
    # 否则账本刚补上的伤/湿/手持物进不了表。
    _state_by_idx = {(x.get("idx") or 0): (_en_of(x, "state", x.get("state") or ""),
                                           _en_of(x, "blocking", x.get("blocking") or ""),
                                           len(x.get("characters") or []),
                                           list(x.get("characters") or []))
                     for x in shots}

    tpl_ff, tid_ff = resolve(db, project_id, "shot_first_frame")
    tpl_ef, tid_ef = resolve(db, project_id, "shot_end_frame")
    tpl_vd, tid_vd = resolve(db, project_id, "shot_video")
    trans_by_idx = {sh["idx"]: (sh.get("transition_in") or "").strip().lower() for sh in shots}

    for shot in shots:
        scene_concept = _scene_concept_for(shot["scene_name"], scenes_db)
        shot["characters"] = _uniq_names(shot.get("characters"))
        char_looks = [_look_of(chars.get(n, {}), base_looks.get(n, '')) for n in shot["characters"]]
        char_looks = [x for x in char_looks if x]
        # 【#342】兜底再过一道非人爪约束：char_looks 可能是库里旧串，_look_of 改不到它
        char_looks = [_nonhuman_clause(x, {"_self": x}) for x in char_looks]
        # 【#388-AD】特写/大特写：外观串只留头面部锚，服装配饰身高一概不写
        if _is_extreme_close(shot.get("shot_size") or ""):
            char_looks = [_closeup_face_only(x,
                                             str(shot.get("action") or shot.get("subject_action") or ""))
                          for x in char_looks]
        # 【#325 P18 现场】"这一镜有没有人"必须看 characters，不能看 char_looks。
        # 拆解刚跑完时资产行还没确认（`confirm-candidates` 在后），char_looks 全空，
        # 20 个有人物的镜头被整段当成**空镜**：
        #   · 风格锁换成场景锁 → 特写镜里塞进 "wide establishing view"
        #   · `strip_empty_set` 不生效 → "unoccupied interior space" 与人物互相抵消
        #   · 提示词里一个角色外观词都没有（只剩 "warm skin, warm skin"）
        # 资产缺失只影响"写成什么样子"，不影响"有没有人"这个事实。
        _has_cast = bool(shot["characters"])
        beats = shot["action_beats"]

        slots_en = dict(shot["image_slots"])
        slots_en["shot_size"] = _en_size(slots_en.get("shot_size", ""))
        slots_en["framing_end"] = _en_size(slots_en.get("framing_end", ""))
        # 【#202】首帧提示词的景别取**起幅** framing_start，不是整镜的 shot_size。
        # 现场（P9 s19）：按"中景 → 远景"拉远，shot_size 记的是远景，于是首帧提示词
        # 第 3 段写 extreme wide shot，而画面按构图只能画中景 —— 提示词与镜头卡
        # 自相矛盾，模型折中，质检再判 fail，两边都对不上。
        slots_en["framing_start"] = _en_size(
            slots_en.get("framing_start", "") or shot.get("framing_start", ""))

        # 活人感词 + 画质尾互相去重：同一句画质词在两边各出现一次等于加了双倍权重
        _lf, _q = _dedupe_pair(
            lifelike_tokens(preset, human=_has_cast, pose=False,
                            consistent=not lifelike_full, beauty=_beauty) if lifelike else "",
            _dedupe_tokens([quality_suffix(preset, human=_has_cast, compact=True,
                                           beauty=_beauty),
                            model_tokens("sdxl", "image")]))
        _props = single_moment(_prop_tokens_for(
            _shot_props_for(
                shot.get("props"),
                shot.get("action") or shot.get("subject_action") or "",
                _en_of(shot, "action", shot.get("action", "")),
                _en_of(shot, "blocking", shot.get("blocking", "")),
                props_db),
            props_db))
        # 【#304】拆分出来的「人物镜」（contact_kind=prop_out）：道具在上一镜就掉地上了，
        # 这镜只拍人。`_match_prop_names` 会从动作文本里把"工牌"重新匹配回来，于是
        # 道具外观串又进提示词，模型就又去画手举工牌——直接清空道具槽。
        if str(shot.get("contact_kind") or "") == "prop_out":
            _props = ""
        # 短版变量（分镜走 77-token 一块，见 prompt_templates.shot_first_frame）
        # 【P45·2026-12-30】拆两件事做：
        #   `_cs_raw` —— 每个角色一条，**不过滤空串、不带标签**，按 characters 顺序落库
        #                （`_char_looks` 要与名单对齐，合成/单人链路按索引取自己的外观）
        #   `_cs`     —— 进提示词的那串：空串剔除 + 多人加序数标签
        # 旧写法 `_cs = [x for x in _cs if x]` 之后再 `[beauty] + _cs`，把这两件事
        # 揉在一个 list 里：既因为过滤空串错位，又把美颜词塞成"第一个人的外观"，
        # 于是 `_look_map[names[0]]` 取到的是美颜词，第二个角色取到第一个人的衣服。
        _cs_raw = [_char_short(chars.get(n, {}), _char_budget(len(shot["characters"])))
                   for n in shot["characters"]]
        _cs = _labeled_cast_looks([x for x in _cs_raw if x])
        # 【#307】颜值层短词：只给人物镜，且只加一次（多人镜不按人数叠加）。
        _beauty_short = _beauty_short_for(_beauty, shot["characters"], chars)
        if _beauty_short:
            _cs = [_beauty_short] + _cs
        _cs = _soften_looks(_beauty, _cs)
        # 【#307】特写/近景摘下半身词（见 _head_shot_clothes：白裙+白鞋会把特写拉成"巨头小人"）
        # 【#322 修】这里原来写的是 `r.framing_start or r.shot_size`——外层循环变量叫 `shot`，
        # `r` 是别处的局部名，拆解走到这一步直接 NameError（整集拆解在 0.95 掉成 failed）。
        if _is_head_shot(slots_en.get("framing_start", "")
                         or slots_en.get("shot_size", "")
                         or shot.get("framing_start", "")
                         or shot.get("shot_size", "")):
            _cs = [_head_shot_clothes(x) for x in _cs]
        # 【#388-AD】特写/大特写：短版外观串也只留头面部锚（模板引用的是这一串）
        _act_zh = str(shot.get("action") or shot.get("subject_action") or "")
        if _is_extreme_close(slots_en.get("shot_size", "") or shot.get("shot_size")
                             or slots_en.get("framing_start", "") or shot.get("framing_start", "")):
            _cs = [_closeup_face_only(x, _act_zh) for x in _cs]
        # 角色名 → 外观短句（供同一循环里渲染"单人版"提示词）
        # 预算放 30 词：22 词会把 age/职业先挤掉（s3 的 solo 只剩
        # "male, short black hair, ..."），而单人图正是合成时唯一的同脸依据。
        _cs_map = {n: _char_short(chars.get(n, {}), 30) for n in shot["characters"]}
        # 每人外观短句按 characters 顺序落库，供"先出单人再合成"重建单人提示词
        # （从拼好的整句里无法回推哪一段属于谁）。这里必须用**未过滤、无标签**的
        # `_cs_raw`：落库串要一人一条且与名单同序，标签只属于整句提示词。
        shot["_char_looks"] = _cs_raw
        _char_short_join = ", ".join(_cs)
        # 承接锚：上一镜结束时的人在哪、在做什么（state 可视就用 state，否则用 blocking）
        _pv_state, _pv_blk, _pv_n, _pv_names = _state_by_idx.get(
            (shot.get("idx") or 0) - 1, ("", "", 1, []))
        _state_short = _carry_state(_pv_state, _en_of(shot, "state", shot.get("state") or ""),
                                    _pv_blk, _pv_n,
                                    slots_en.get("shot_size", ""),
                                    names=shot.get("characters") or [],
                                    prev_names=_pv_names)
        # 体位硬字段：LLM 的 posture → blocking/action 兜底 → 默认 stand
        _posture = _norm_posture(shot.get("posture"), shot.get("characters") or [],
                                 shot.get("action", ""), shot.get("blocking", ""))
        shot["_posture"] = _posture
        # 【#202】同上：代词按性别（女 she / 男 he），别把女角色写成 he
        _pn = _pronoun_en(chars, shot.get("characters"))

        # 【#359f】部位特写在 common 之前就要判出来：characters/layout 两个槽在下面先组装，
        # 等 _pv 算完再塞 flag 已经晚了（实测 s2 仍带着 "only two people ... at right"）。
        _pv_pre = _part_shot_vars(
            str(shot.get("action") or shot.get("subject_action") or ""),
            shot.get("shot_size") or slots_en.get("shot_size", "") or "")
        _part_pre = bool(_pv_pre and _pv_pre.get("part_only", True))
        common = {
            # 空镜（无角色入镜）按场景适配风格锁，禁止人像专用词进入无人画面
            "style_lock": s["style_lock"] if _has_cast else style_lock_for("scene", preset),
            # #323：含人物的镜头不许带"空场/无人"词（unoccupied interior space / empty set）。
    # 这类词与人形互相抵消，是"人物锁不住"的稳定来源之一。
    "scene": (_closeup_scene(_clean(scene_concept),
                                     slots_en.get("framing_start") or slots_en.get("shot_size", ""),
                                     len(shot.get("characters") or []), shot.get("int_ext", ""))
                      if not _has_cast else director_pass.strip_empty_set(_clean(scene_concept))),
            # 【#359f】部位特写不写人物外观串：画面里没有脸，一长串 looks 只会把整人拽进画。
            "characters": ("" if _part_pre
                           else ", ".join(_clean(x) for x in char_looks)
                           + _multi_layout_hint(shot.get("characters"), char_looks,
                                                action=shot.get("action") or "",
                                                part_only=False,
                                                size=shot.get("shot_size") or "")),
            # props 互动句常写成"抓着票 before 跌倒掉落"双时刻 → 首帧只保留前一刻，
            # 否则 SDXL 会把两个时刻画成上下两格同样的脸（2026-11-26 s1 现场）
            "props": _props,
            # 短版槽位：分镜首帧/尾帧的 templates 只引用这几项（内容优先、压进 77 token）
            "style_short": shot_style_short(preset),
            "char_short": _char_short_join,
            # 多人同框的空间锚点（2026-12-05）：短版模板原来只有外观串没有站位，
            # 三人镜被底模压成并排大头；此槽自带前导逗号，模板里直接 {{ layout }}
            "layout": _multi_layout_hint(shot.get("characters"), char_looks,
                                                _en_of(shot, "blocking", shot.get("blocking") or ""),
                                                action=shot.get("action") or "",
                                                part_only=_part_pre,
                                                size=shot.get("shot_size") or ""),
            "scene_short": _scene_short(_closeup_scene(
                _clean(scene_concept),
                slots_en.get("framing_start") or slots_en.get("shot_size", ""),
                len(shot.get("characters") or []), shot.get("int_ext", ""))
                if not _has_cast else _clean(scene_concept)),
            "props_short": _props_short(_props),
            "light_short": _with_beauty_light(
                _light_short_grade(_en_of(shot, "light", slots_en.get("light", "")),
                                   (shot.get("light_grade") or "") or _proj_grade,
                                   shot.get("tod", "")),
                _beauty, _has_cast),
            "framing_short": _apply_hand_safe(
                _two_shot_framing(
                    _framing_angle_short(
                        slots_en.get("framing_start") or slots_en.get("shot_size", ""),
                        shot.get("camera_angle", ""),
                        f"{scene_concept} {shot.get('action') or ''} {shot.get('subject_action') or ''}"),
                    len(shot.get("characters") or []), _props,
                    " ".join(str(x or "") for x in (
                        shot.get("composition"), shot.get("action"),
                        shot.get("blocking"), shot.get("subject_action")))),
                " ".join(str(x or "") for x in (shot.get("composition"), shot.get("action"),
                                                shot.get("blocking"), shot.get("subject_action"))),
                shot.get("shot_size", "")),
            "framing_end_short": _framing_angle_short(
                slots_en.get("framing_end", "") or slots_en.get("shot_size", ""),
                shot.get("camera_angle", ""),
                f"{scene_concept} {shot.get('action') or ''}"),
            # 承接上一镜的结束状态（s1 坐着捧纸 → s2 不能突然站到过道摆姿态）
            "state_short": _state_short,
            "lifelike": _lf,
            # 动作镜识别（打斗词库）：命中打击/追逐词 → 注入动态姿态词
            # 特效镜识别（特效词库 #81）：金光/慢镜/雨夜等 → 注入特效编排词
            # 风格词库按镜头上下文取类（内景特写不塞仙山云海/灵光/花瓣，2026-11-27）
            # #325 年代守卫：古代/墓葬场景摘掉题材词库里的都市电气词（荧光灯/证物袋）
            "vocab": _era_guard(", ".join(x for x in (combined_shot_vocab(
                preset, _genre, preset_kinds=_preset_kinds_for(shot),
                genre_kinds=(("mood", "hooks") if _hp(shot)[0] else ()),
                rotate=int(shot.get("idx") or 0),
                max_hooks=_hp(shot)[0], hook_hint=_hp(shot)[1]),
                _beat_tokens(shot.get("beat")),
                golden.task_tokens(shot.get("task"), "video"),   # 镜头叙事任务（视频完整句）
                action_tokens(_act_level(shot), "image"),
                _vfx_tokens(shot, "image")) if x),
                scene_concept, shot.get("scene_name"), shot.get("action")),
            # 叙事任务的短词（首帧/尾帧模板末尾用；action/reaction 返回空，不注水）
            # 【2026-12-08】任务词里自带景别（establish → "wide view, full spatial
            # layout readable"），和 framing_short 的 "wide shot" 撞车。短版模板里
            # 根本没有 composition 槽，重复只能在这里删——s2 的提示词
            # "wide shot, ..., wide view, full spatial layout readable" 就是这么来的。
            "task": _strip_dup_size(
                golden.task_tokens(shot.get("task")),
                _framing_angle_short(slots_en.get("framing_start") or slots_en.get("shot_size", ""),
                                     shot.get("camera_angle", ""))),
            # 首帧/尾帧/关键帧恒走 SDXL（scene_sdxl/IPA 链路）→ 组装期就喂 SDXL 方言
            # 分镜用精简画质尾（画质词瘦身，2026-11-27）
            "quality": _q,
        }

        # 运动动作控制（分镜调整项）：静态姿态锚 + 视频运动 token
        motion_ctl = shot.get("motion") or {}
        motion_img = _motion_image_tokens(motion_ctl)
        motion_vid = _motion_video_tokens(motion_ctl)
        lens_tok = _en_lens(shot.get("focal_length", ""))

        # 1) 首帧：动作起拍（trigger），构图/景别/光影
        # 手部动作镜（非特写）景别退回中全景，见 _hand_safe_framing 的现场记录
        _handish = bool(_HAND_RE.search(" ".join([
            str(shot.get("composition") or ""), str(shot.get("action") or ""),
            str(shot.get("composition_anchor") or ""), str(slots_en.get("subject_action") or "")]))
        ) and "特写" not in str(shot.get("shot_size") or "")
        _fr = _hand_safe_framing(
            _two_shot_framing(_en_size(slots_en.get("shot_size", "")),
                              len(shot.get("characters") or []), _props), _handish)
        _comp = _clean(", ".join(x for x in [
            _en_of(shot, "composition", slots_en.get("composition", "")),
            shot.get("composition_anchor", "")] if x))
        _comp = _strip_hand_macro(_comp, slots_en.get("shot_size", ""))
        # 【#421】图 02 三轴（头部角度/手势/全身动作）：填了才注入，空着不占预算。
        # 位置在体位之后、动作之前——体位与姿态是"构图约束"，动作是"这一镜在干什么"，
        # 约束先立住，动作才不会把姿态带跑。
        # 首帧模板没有 {motion} 槽（`vars_ff["motion"]` 实际不会渲染），
        # 所以三轴必须并进 action 段才能真正落进画面。
        _pose_seg = consistency_lib.pose_clause(motion_ctl, with_lock=True)
        vars_ff = dict(common)
        _act_ff = ", ".join(x for x in (_posture_phrase(_posture, shot.get("characters") or [], slots_en.get("shot_size", "")),
                                        _pose_seg,
                                        _bind_subject(
            _shot_action(_best_action(pick_beat(beats, "trigger"),
                                      _en_of(shot, "action", slots_en.get("subject_action", ""))),
                         beats, shot.get("characters"), _pn),
            shot.get("characters"), slots_en.get("shot_size", ""), _pn)) if x)
        # 【#286 真 bug】动作翻译/拍点两头都空时，_act_ff 会变成空串，整条首帧提示词里
        # **一个主语都没有**（P14 s29/s32 实测："close-up, key object centered, sharp detail"
        # 就是全部内容），模型只能把承接锚上一镜的"腿"放大成画面。宁可写一句粗定位，
        # 也不能让"有人的镜头"出成没有主体的画面。
        if not _act_ff.strip() and (shot.get("characters") or []):
            _nm0 = shot["characters"][0]
            _act_ff = f"{_nm0} is in frame, upper body in view, facing the other party"
        _act_ff = _dehand_subject(_act_ff, slots_en.get("shot_size", ""))
        # 【#338】空镜动作句的道具主语还原（铁锹挖出白骨 → 不能只剩 "half-bone emerges"）
        _act_ff = _restore_tool_subject(
            str(shot.get("action") or shot.get("subject_action") or ""),
            _act_ff, shot.get("props") or [], props_db, shot.get("characters") or [])
        vars_ff.update({
            # 动作必须挂住人（见 _bind_subject 的现场记录：s2 动作只有"门弹开"，
            # 模型只好自己编姿势，出成迎战站姿）
            "action": _act_ff,
            "motion": motion_img,
            "lens": lens_tok,
            "atmosphere": _clean(_en_of(shot, "atmosphere", shot.get("atmosphere", ""))),
            "prev": _clean(shot.get("prev_summary", "")),
            "framing": _fr,
            "angle": _en_angle(shot.get("camera_angle", "")),
            "light": _clean(apply_grade(_en_of(shot, "light", slots_en.get("light", "")),
                                        (shot.get("light_grade") or "") or _proj_grade)),
            "composition": _strip_dup_size(_comp, _fr),
        })
        # 【#303】手部尺度守卫：近景/中景里"手 + 道具"的镜头（S5 把工牌推回口袋、
        # S22 掏芯片）模型会把手当主体放大（实测出一只占满下半幅的巨手）。
        # 触发条件放宽到"有接触或手里有道具"，因为动作原文常常只写 push/hold、不写 hand。
        _sz_ff = slots_en.get("shot_size", "") or ""
        # 【#342】`slots_en["shot_size"]` 已经是**英文**（"wide shot, full body visible…"），
        # 下面用中文景别做的排除条件（特写/大特写/远景/全景）拿它比对永远不成立，
        # 于是全景镜也被灌 `framed from the waist up`——P21 s1（全景）实测同时出现
        # "wide shot" 与 "framed from the waist up"，模型只认后者，全景被画成半身。
        # 排除条件必须读中文原值。
        _sz_cn = str(shot.get("shot_size") or "")
        _prop_out = str(shot.get("contact_kind") or "") == "prop_out"
        if _prop_out:
            # 拆分出来的人物镜：手在身侧、空着，动作里明确"低头看地面"
            vars_ff["action"] = ", ".join(x for x in (
                vars_ff.get("action") or "",
                "looking down at the ground") if x)
        # 【#396】`SHOT_SIZE_EN` 里每个景别都已经自带裁剪锚（中景 "framed from the
        # waist up"、中近景 "framed from the chest up"、近景 "chest and face fill"、
        # 中全景 "from mid-thigh up"）。原来只在特写/大特写/远景/全景时跳过，中景/
        # 中近景/中全景就会**重复灌一遍**腰以上——P30 s4 同时写着 "medium close-up"
        # 与 "framed from the waist up"，中近景被拉回半身；s15 中景里两句完全同义。
        # 景别锚与裁剪锚只能留一个：已知景别一律不再补，只有景别缺字段时才兜底。
        if (not SHOT_SIZE_EN.get(_sz_cn)
                and not any(k in _sz_cn for k in ("特写", "大特写", "远景", "全景"))
                and not _prop_out   # 道具出画镜不写"腰以上"（会和中全景打架）
                and not _handish   # 已退回中全景时不能再写"腰以上"，两句会打架
                # 【#306】远景/全景更不能写"腰以上"：S1 提示词里同时有
                # "extreme wide shot" 与 "framed from the waist up"，模型只认后者，
                # 于是远景被画成中景（QC 判 fail）。景别锚与裁剪锚只能留一个。
                # 【#325】空镜（无角色入镜）也不能写"腰以上"：P18 S6 是"空墓道上
                # 铲子挖土"的中景，被灌了一句"the whole upper body and face stay inside
                # the frame"，画面里根本没人的上半身——模型只好硬塞半个人进去。
                and _has_cast
                and (shot.get("contact_kind") or shot.get("props"))):
            vars_ff["action"] = ", ".join(x for x in (
                vars_ff.get("action") or "",
                "framed from the waist up, the whole upper body and face stay inside the frame") if x)
        # 【#355】物件贴身的局部特写（背带勒肩 / 纸片贴胸口）先接管：这类镜要的是
        # "只留一个部位 + 压在上面的东西"，交给下面两档都会被判成别的类型。
        # 【#355】两档特写模板都吃**中文景别**：`slots_en["shot_size"]` 已是英文
        # （"close-up…"），拿它比 "特写" 永远不成立，这两档等于长期空转。
        _bv = _body_detail_vars(
            str(shot.get("action") or shot.get("subject_action") or ""),
            _sz_cn, shot.get("props") or [], shot.get("characters") or [],
            " ".join(str(x) for x in (shot.get("char_looks") or shot.get("looks") or [])
                     if x) if isinstance(shot.get("char_looks") or shot.get("looks"), list)
            else str(shot.get("char_looks") or shot.get("looks") or ""))
        if _bv:
            vars_ff["char_short"] = _bv["char_short"]
            vars_ff["framing_short"] = _bv["framing_short"]
            vars_ff["task"] = ""
            vars_ff["action"] = ", ".join(x for x in (
                _bv["prefix"], vars_ff.get("action") or "", _bv["suffix"]) if x)
        # 【#292】部位特写改口径：外观锚词让位给"只手"，动作句前补画面主语。
        _pv = None if _bv else _part_shot_vars(
            str(shot.get("action") or shot.get("subject_action") or ""),
            _sz_cn)
        if _pv:
            if _pv.get("char_short") is not None:
                vars_ff["char_short"] = _pv["char_short"]
            vars_ff["framing_short"] = _pv["framing_short"]
            vars_ff["task"] = ""
            # 【#359f】部位特写：不写多人站位/轴线/外观串（见 _multi_layout_hint 注释）
            shot["_part_only"] = bool(_pv.get("part_only"))
            shot["_obj_only"] = True
            vars_ff["action"] = ", ".join(x for x in (
                _pv["prefix"], vars_ff.get("action") or "", _pv["suffix"]) if x)
            # 【#295】部位特写里只留**动作真正拿着**的那件道具。
            # s22（苏芮从袖口抽出半截芯片）的 props 挂着「金属芯片 + 工牌」两件，
            # 提示词把两件都写进去，模型把芯片和工牌糊成一张"写着工牌的金属卡"——
            # 用户看到的就是"道具奇怪"。
            try:
                _act_zh2 = str(shot.get("action") or shot.get("subject_action") or "")
                _keep2 = [n for n in (shot.get("props") or []) if n and n in _act_zh2]
                if _keep2 and len(_keep2) < len(shot.get("props") or []):
                    vars_ff["props_short"] = single_moment(
                        _prop_tokens_for(_keep2, props_db))
                    print(f"[#295] 部位特写道具收窄：{_keep2}", flush=True)
            except Exception as _e:
                print(f"[#295] 部位特写道具收窄失败: {_e}", flush=True)
        else:
            _ov = None if _bv else _prop_closeup_vars(
                str(shot.get("action") or shot.get("subject_action") or ""),
                slots_en.get("shot_size", ""),
                shot.get("props") or [], shot.get("characters") or [])
            if _ov:
                vars_ff["char_short"] = _ov["char_short"]
                vars_ff["action"] = ", ".join(x for x in (
                    vars_ff.get("action") or "", _ov["suffix"]) if x)
                shot["_obj_only"] = True   # 【#294】纯物件特写：后面不写轴线站位
                shot["_obj_scene_strip"] = True
                vars_ff["scene"] = _OBJ_SCENE_EN
                vars_ff["scene_short"] = _OBJ_SCENE_EN
        rendered = render(tpl_ff, vars_ff)
        shot["image_prompt"] = rendered if len(rendered) > 20 else assemble_shot_prompt(
            {**slots_en, "light": apply_grade(_en_of(shot, "light", slots_en.get("light", "")),
                                              (shot.get("light_grade") or "") or _proj_grade)},
            preset, scene_concept, char_looks, lifelike, lifelike_full)
        # 【#388-AH 二修】物件特写不写空间：场景串照旧被注入，模型会把**整间房**
        # 画进屏幕里（s24 第一版就是一块"监控画面"，屏幕里是染缸房）。render 之后摘。
        if shot.get("_obj_scene_strip"):
            for _sk in ("scene_short", "scene"):
                _sv = str(vars_ff.get(_sk) or "").strip()
                if len(_sv) > 12 and _sv in shot["image_prompt"]:
                    shot["image_prompt"] = shot["image_prompt"].replace(
                        _sv, _OBJ_SCENE_EN)
        shot["image_prompt"] = _empty_prompt_clean(shot["image_prompt"],
                                                   len(shot.get("characters") or []))
        # 【#420】顺序闸门（图 03 规则②「场景词放后半段，避免覆盖人物固定项」）：
        # 模板是前端可改的，有人把 scene_short 提到 char_short 前面没人拦得住。
        # 这里每镜比一次"人物段/场景段"的先后，**只报不改**——擅自重排会推翻
        # 2026-12-05 那次"景别前移"的验收结论（CLIP 77 token 截断顺序很敏感）。
        if _has_cast:
            try:
                from .consistency_lib import order_gate as _order_gate
                _g = _order_gate(shot["image_prompt"],
                                 str(vars_ff.get("char_short") or ""),
                                 str(vars_ff.get("scene_short") or ""))
                if not _g.get("ok"):
                    print(f"[#420] 顺序闸门违序：s{shot.get('idx')} {_g.get('why')}"
                          f"（人物段@{_g.get('at_figure')} 场景段@{_g.get('at_scene')}）",
                          flush=True)
            except Exception:
                pass
        # 【#355】纸面文字：有人的镜也要把"该写什么字"写死
        _pt = _paper_text_seg(shot.get("props") or [], props_db)
        if _pt and "the paper reads" not in shot["image_prompt"]:
            shot["image_prompt"] = f"{shot['image_prompt']}, {_pt}"
        # 每人一版"单人首帧提示词"（供多人镜"先出单人再合成"）。
        # 【为什么在组装层做】运行时从拼好的整句里回剥另一人的外观并不可靠：
        # `_look_tokens` 会在 `_gen_frame` 里把**所有**登场角色的外观再插一遍，
        # 两份外观混在一起，按段匹配删哪一份都可能删错（实测把乘客的单人图
        # 画成了林默）。组装这一层手里有每人的外观短句、单人布局、本人动作和本人体位，
        # 直接用同一套模板再渲染一遍，才是干净的。
        if len(shot["characters"]) == 2:
            _solo = []
            for _i, _nm in enumerate(shot["characters"]):
                _v = dict(vars_ff)
                _v["char_short"] = (_clip_words(char_looks[_i], 30) if _i < len(char_looks)
                                    else _cs_map.get(_nm, ""))
                _v["layout"] = ", only one person in frame, no other characters"
                _v["state_short"] = _state_short if _i == 0 else ""
                _v["light_short"] = re.sub(r"\bas they\b", "as the figure",
                                           str(_v.get("light_short") or ""))
                # 道具槽只给主角：s4（乘客单人特写）出成两个人，就是道具槽里挂着
                # 别人的"白纸"把第二个人诱导进来了。
                if _i > 0:
                    _v["props_short"] = ""
                _v["action"] = ", ".join(x for x in (
                    _posture_phrase({_nm: _posture.get(_nm, "")}, [_nm],
                                    slots_en.get("shot_size", "")),
                    _solo_action(_en_of(shot, "blocking", shot.get("blocking") or ""),
                                 _en_of(shot, "action", slots_en.get("subject_action")),
                                 _nm, slots_en.get("shot_size", ""))) if x)
                _solo.append(render(tpl_ff, _v))
            shot["_solo_prompts"] = [x for x in _solo if len(x) > 20]
        shot["prompt_template_id"] = tid_ff

        # 180 度轴线（#174）：站位约束追加到首帧提示词尾部。首帧决定这一镜的左右，
        # 后面 i2v 只是承接它，所以**先管住首帧**才是治本。模板没有 staging 槽，
        # 用追加而不是改模板，保证用户自定义模板不受影响。
        _stg = _staging_seg(shot, _en_of)
        if _stg:
            shot["image_prompt"] = f"{shot['image_prompt']}, {_stg}"
        # 接触动力学（#176）：首帧尤其要有——i2v 只能从首帧已有的接触关系往下演，
        # 首帧画成"两只手悬在一起"，后面几秒也补不回来
        _ct = _contact_seg(shot, _en_of)
        if _ct:
            shot["image_prompt"] = f"{shot['image_prompt']}, {_ct}"
            _hd = _hand_seg(shot)      # #323 手性锚：双手镜写死左右手与拇指侧
            if _hd:
                shot["image_prompt"] = f"{shot['image_prompt']}, {_hd}"

        # 【#286b 特写镜的取景守卫】特写/近景一旦提示词里没写"脸上/眼里"，模型会顺着
        # 承接锚（上一镜同角色同景别图，denoise 0.6）把画幅里最显眼的东西放大——
        # P14 s21–s25 连出 5 张"只剩靴子和小腿"就是这么来的。这里补一句硬约束。
        _size_ff = (slots_en.get("framing_start") or slots_en.get("shot_size") or "").lower()
        _p_ff = shot.get("image_prompt") or ""
        # 只守"人像特写"：手/手指/掌心/腿脚的特写是本就有意为之（s22 袖口掏芯片、
        # s32 手指掐掌心），补"取景在脸上"会把它们改坏。
        _is_part_shot = bool(re.search(
            r"\b(hands?|fingers?|palm|wrist|thumb|foot|feet|boots?|legs?|knee)\b", _p_ff, re.I))
        if shot.get("characters") and not _is_part_shot and any(
                k in _size_ff for k in ("close-up", "close up", "medium close")) and \
                not re.search(r"\b(face|faces|eyes|eye|mouth|lips|cheek|jaw)\b", _p_ff, re.I):
            _fm = ("framing sits on the face and shoulders, the whole head stays inside "
                   "the frame, eyes and expression are the subject")
            shot["image_prompt"] = f"{_p_ff}, {_fm}"

        # #325 景别对齐：中景及更紧的镜头不许留"wide establishing view / spatial layout
        # fully readable"（空镜用场景锁时必然带进来），否则提示词自相矛盾。
        shot["image_prompt"] = director_pass.fit_framing(
            shot.get("image_prompt", ""),
            slots_en.get("framing_start") or shot.get("shot_size", ""),
            n_cast=len(shot.get("characters") or []))
        # 【#409】举械镜（举起/挥/劈）在中近景里要留出兵器：否则"头肩必入画"会把
        # 举过头顶的断剑裁掉（P45 ep1 s4/s12/s16 的 QC 判词就是"缺断剑"）。
        shot["image_prompt"] = director_pass.lift_guard(
            shot.get("image_prompt", ""),
            slots_en.get("framing_start") or shot.get("shot_size", ""),
            str(shot.get("subject_action") or ""))
        # 【#409】道具特写镜不许被角色整段外观拽成人像中景（P45 ep1 s13 剑尖触水柱）
        shot["image_prompt"] = director_pass.object_focus_guard(
            shot.get("image_prompt", ""),
            slots_en.get("framing_start") or shot.get("shot_size", ""),
            str(shot.get("task") or ""),
            n_props=len(shot.get("props") or []))
        # 【#357】揭示镜的道具语汇：中/全景里有人时不能把道具当主角（P22 s5 巨型收录机）
        # 【#405】`n_props` 让"这一镜没有道具"时整段删掉 key object 语汇
        shot["image_prompt"] = _prop_scale_guard(
            shot.get("image_prompt", ""),
            slots_en.get("framing_start") or shot.get("shot_size", ""),
            len(shot.get("characters") or []),
            n_props=len(shot.get("props") or []))

        # 【#342】天气持续性守卫：整集在暴雨里的戏，室外镜不许"雨停了"。
        # P21 ep9 现场：1-1/1-2 两场 12 个外景镜里 s1–s4、s9 提示词只有场景锚的
        # `puddles`（湿地面），没有一句降雨——"暴雨夜巷口"出成了"雨后夜巷口"。
        # 拆解 LLM 写不写雨完全随机，靠它自觉等于放弃；这里按本集剧本 + 内外景补。
        shot["image_prompt"] = _weather_guard(
            shot.get("image_prompt", ""), shot.get("int_ext", ""), _rainy_episode)
        shot["image_prompt"] = _umbrella_guard(
            shot.get("image_prompt", ""), str(shot.get("subject_action") or ""))
        # 【#359i】近地外景的天空词守卫（同一场戏不许一会儿云海明月、一会儿夜雨泥地）
        shot["image_prompt"] = _sky_guard(
            shot.get("image_prompt", ""), str(shot.get("scene_name") or ""),
            shot.get("int_ext", ""))

        # 2) 尾帧：动作收束（aftermath）
        if shot.get("needs_end_frame"):
            _fr_end = _en_size(slots_en.get("framing_end", "")) or _fr
            vars_ef = dict(common)
            vars_ef.update({
                # 尾帧同样要挂人：只写"冷气涌入"的话，模型会把人物再编一遍
                "end_action": _bind_subject(
                    _clean(pick_beat(beats, "aftermath")
                           or _en_of(shot, "end_action", slots_en.get("end_action", ""))),
                    shot.get("characters"), slots_en.get("framing_end", "") or slots_en.get("shot_size", ""),
                    _pn),
                "motion": motion_img,
                "prev": _clean(shot.get("prev_summary", "")),
                "framing_end": _fr_end,
                "composition": _strip_dup_size(
                    _clean(_en_of(shot, "composition", slots_en.get("composition", ""))), _fr_end),
            })
            rendered = render(tpl_ef, vars_ef)
            shot["end_frame_prompt"] = rendered if len(rendered) > 20 else assemble_end_frame_prompt(
                {**slots_en, "light": apply_grade(_en_of(shot, "light", slots_en.get("light", "")),
                                                  (shot.get("light_grade") or "") or _proj_grade)},
                preset, scene_concept, char_looks, lifelike, lifelike_full)
            # #325 同上：尾帧按落幅景别对齐取景词
            shot["end_frame_prompt"] = director_pass.fit_framing(
                shot["end_frame_prompt"], _fr_end or shot.get("shot_size", ""),
                n_cast=len(shot.get("characters") or []))
        else:
            shot["end_frame_prompt"] = ""

        # 3) 关键帧：动作峰值（peak），供宫格故事板/补帧使用
        vars_kf = dict(common)
        vars_kf.update({
            "action": _clean(pick_beat(beats, "peak")
                             or _en_of(shot, "action", slots_en.get("subject_action", ""))),
            "atmosphere": _clean(_en_of(shot, "atmosphere", shot.get("atmosphere", ""))),
            "prev": _clean(shot.get("prev_summary", "")),
            "framing": _en_size(slots_en.get("shot_size", "")),
            "angle": _en_angle(shot.get("camera_angle", "")),
            "light": _clean(apply_grade(_en_of(shot, "light", slots_en.get("light", "")),
                                        (shot.get("light_grade") or "") or _proj_grade)),
            "composition": _clean(_en_of(shot, "composition", slots_en.get("composition", ""))),
        })
        shot["key_frame_prompt"] = render(tpl_ff, vars_kf)

        # 4) 视频：三拍时间轴 + 运镜向量 + 站位 + 连续性（I2V 公式：图定实体，文只管运动）
        cam_seg = _camera_motion_seg(shot.get("camera_move", ""), shot.get("camera_dir", ""),
                                     shot.get("camera_speed", ""),
                                     # #323：空镜/道具镜用物件景别词，别把道具特写写成"一张脸"
                                     (shot.get("framing_start", "") if shot.get("characters")
                                      else (director_pass.en_size_obj(shot.get("framing_start", "") or shot.get("shot_size", "")) or "")),
                                     (shot.get("framing_end", "") if shot.get("characters")
                                      else (director_pass.en_size_obj(shot.get("framing_end", "")) if shot.get("framing_end") else "")),
                                     (shot.get("camera_motivation") or ""),   # #323 原样传中文，由 _camera_motion_seg 换成英文由头
                                     rig=shot.get("camera_rig") or None,
                                     move2=(shot.get("camera_move2") or ""))  # #429j 组合运镜第二段
        vars_vd = dict(common)
        vfamily = predict_video_family()
        vars_vd.update({
            # 视频不喂图像画质尾词：H3/wan 都是 I2V，画质由首帧定；尾巴里的
            # "visible pores and flyaway hairs" 是贴图诱导词、"no plastic gloss" 是否定句
            # （H3 cfg=1 无负面通道，否定句无效反而占预算）
            "quality": "",
            # 图像"活人感/抗过曝"锁也不进视频层（同属图像质感锁，且含多条否定句）
            "lifelike": "",
            # #324 逐秒叙事：一拍一秒，长拍按分句铺开；施法拍先拆成"掐诀→翻掌→推掌"，
            # 模型才知道第 2 秒手在哪、第 3 秒臂推到哪（旧版一拍三秒只有一句笼统描述）
            "beats": shot_language.second_timeline(
                shot_language.concretize_beats(beats, shot.get("duration", 4)),
                shot.get("duration", 4)),
            "motion_cues": motion_vid,
            "camera": cam_seg,
            # 视频默认走 MiniMax H3（#87）：组装期就喂 H3 方言（运镜短语/动作分解/氛围音），
            # cfg=1 无负面通道；说话镜生成期再叠 infinitalk 词；
            # 动作镜追加打斗编排词（重量感三要素：发力→命中→受击）
            # H3 不吃 MOTION_STABILITY：那串含 no jitter/no morphing 否定句（cfg=1 无效），
            # 且其稳定性短语 H3 方言与词库已覆盖，重复注入只会挤占预算
            "motion_constraints": ", ".join(x for x in (
                (MOTION_STABILITY if vfamily != "minimax_h3" else ""),
                model_tokens(vfamily, "video"),
                action_tokens(_act_level(shot), "video"),
                (shot.get("motion_ground") or ""),
                # #324 分层渲染：次级动作/跟随、受控运动模糊、自发光三层（都带门控）
                shot_language.video_layers({**shot, "action_beats": beats}),
                _vfx_tokens(shot, "video")) if x),
            # #323 落地约束：站定的人物不许原地踏步，行走的人物必须真的走过地面
            "blocking": _clean(_en_of(shot, "blocking", shot.get("blocking", ""))),
            # 【#202】人物轨迹也会被拆解层写成运镜（s19："镜头从人物面部向外拉远"）。
            # 视频模板里它是 "character movement"，与 camera 段撞车且语义相反——人物没动，
            # 镜头在动。剥空就留空，让 camera 段单独说运镜。
            "character_path": _strip_camera_cue(
                _clean(_en_of(shot, "character_path", shot.get("character_path", "")))),
            "focus": shot.get("focus_transition", "") if shot.get("focus_transition") != "none" else "",
            "prev": _clean(shot.get("prev_summary", "")),
            "continuity": _clean(shot.get("continuity_guidance", "")),
            "duration": shot.get("duration", 4),
        })
        rendered = render(tpl_vd, vars_vd)
        if len(rendered) > 20:
            shot["video_prompt"] = rendered
        else:
            shot["video_prompt"] = ", ".join(x for x in [
                s["style_lock"] if char_looks else style_lock_for("scene", preset), scene_concept,
                _clean(_en_of(shot, "action", shot["image_slots"].get("subject_action"))),
                motion_vid, cam_seg, MOTION_STABILITY, _en_size(shot["shot_size"]),
                _en_angle(shot.get("camera_angle", "")), s["motion_hint"]] if x)
        # 转场词注入（方案三）：head=本镜如何从上镜过渡，tail=本镜镜尾如何过渡到下镜。
        # 只进视频提示词（运动层），不进图片提示词——静帧必须干净可用。
        _t_head, _ = _transition_tokens(shot.get("transition_in"))
        _, _t_tail = _transition_tokens(trans_by_idx.get(shot["idx"] + 1, ""))
        _t_extra = ", ".join(x for x in (_t_head, _t_tail) if x)
        if _t_extra:
            shot["video_prompt"] = f"{shot['video_prompt']}, {_t_extra}"
        # 2026-12-05：style_lock 与 vocab 的 style 组是同一套词（cinematic film still /
        # shallow depth of field / teal-orange color grading 各出现两遍），
        # 落库前统一去重，避免每镜都带着重复 token 去采样。
        shot["video_prompt"] = clean_video_prompt(shot["video_prompt"])
        # 两条硬约束必须在 clean 之后追加：clean 里的 blocking 正则非贪婪吃到结尾，
        # 会把追加在末尾的站位/光影句当 blocking 残余一并剥掉（#174 实测一次）。
        _tail_segs = []
        _stg_v = _staging_seg(shot, _en_of)   # 轴线站位：i2v 会自己"重新构图"
        if _stg_v:
            _tail_segs.append(_stg_v)
        if (shot.get("light_baseline") or "").strip():
            # 光影只写"保持首帧"，不描述光本身——描述会触发每帧重新设计光照
            _tail_segs.append(_light_video_seg())
        _ct_v = _contact_seg(shot, _en_of)
        if _ct_v:
            _tail_segs.append(_ct_v)
            _hd_v = _hand_seg(shot)
            if _hd_v:
                _tail_segs.append(_hd_v)
        if _tail_segs:
            shot["video_prompt"] = f"{shot['video_prompt']}, {', '.join(_tail_segs)}"
        # 【#335】空镜判据统一走 post_pipeline.visual_has_people：
        # 只看 characters 非空会把"名单里挂着人、画面其实是空镜"判成有人，
        # 于是 #334 给它补手部约束、这一层又给它剥人物词，两条规则互相抹。
        if not _pp.visual_has_people(shot):
            # #323 空镜去人物词（视频层）：空景里带着 "face fills the frame" 就会长出人脸
            shot["video_prompt"] = director_pass.strip_human_tokens(shot["video_prompt"])
        # #325 景别对齐（放在最后：站位/光影尾段之外，避免被后续追加绕过）
        shot["video_prompt"] = director_pass.fit_framing(
            shot["video_prompt"], shot.get("shot_size", ""),
            n_cast=len(shot.get("characters") or []))
        shot["video_template_id"] = tid_vd

    # 【#334】提示词体检：组装完立刻看一遍，手部结构约束缺失时自动补（纯解剖补丁），
    # 其余问题只写 qc_note + 日志——自动"修好"叙事会让"这镜为什么一直画不对"失去线索。
    try:
        from . import prompt_optimizer as _po
        _r = _po.enforce(shots, preset)
        if _r["guard"]:
            print(f"[#334] 手部约束补齐 {_r['guard']} 处（正向，含五指定量）", flush=True)
        if _r["bad"]:
            print(f"[#334] 提示词体检：{len(_r['bad'])} 处问题 {_r['bad'][:8]}", flush=True)
    except Exception as _e:
        print(f"[#334] 体检跳过：{type(_e).__name__}: {_e}", flush=True)


def _dedupe_saved(txt: str) -> str:
    """入库前过一遍段落去重。

    【#342】出图口（shot_service 约 4335 行）一直有 dedupe 兜底，但**库里存的是脏文本**：
    P21 24 镜的 image_prompt 全带 `warm skin, warm skin`（颜值层肤色句 + _face_marks 肤色锚
    各写一次）。界面卡、提示词复检、导出的提示词文件看到的都是重复词，用户会以为提示词层
    没修好。入库前统一去一次，出图口径不变、显示口径也干净。
    """
    try:
        from .prompt_clean import dedupe_prompt
        return dedupe_prompt(str(txt or ""))
    except Exception:
        return txt


def _deps_global(raw, base: int, n_local: int, self_local: int) -> list[int]:
    """层 2 的 `depends_on` 是"**本场**第几镜"（每场 no 从 1 起），
    而镜头账本用全局 idx（跨场连续编号，`"idx": len(all_shots) + 1`）。

    所以这里做一次映射：场内号 n → 全局 base + n。超出本场范围的号
    （模型偶尔直接写全局号，或引用上一场）原样保留，交给 `shot_guard`
    报「本集没有 sN」，不在这里猜。
    """
    from .shot_ledger import parse_deps
    out: list[int] = []
    for n in parse_deps(raw):
        if n == self_local:
            continue
        g = base + n if 1 <= n <= n_local else n
        if g != base + self_local and g not in out:
            out.append(g)
    return out


# 【#425c】P47 ep1 重出首帧现场：把「中景拍微表情」收成近景/特写之后，21 张首帧里
# 有 7 张是同一个人正面平视的胸像（背景还退化成灰底）——景别对了，构图却成了证件照连排，
# 观众看到的仍然是"一张脸接一张脸"。根因不在景别，在**机位**：整场 camera_angle 全是"平视"，
# 提示词里又写着 clear readable facial features + no empty room around it。
# 所以贴脸镜必须强制换机位：3/4 侧 → 侧脸 → 过肩 → 略仰，并保留一句"环境仍在焦外"，
# 既解决正面重复，也不让背景被抹成纯色。
_FACE_ANGLE_VARIANTS = (
    # 【#425d】第一档改走 `camera_angle="侧45"`（词表见 ANGLE_EN）：**只改字段、不拼句子**。
    # 原因：单镜出图时后端会按镜头卡重新组装提示词，往 `image_prompt` 里追加的句子
    # 会在下一次出图时被覆盖（P47 s3 实测：改完库再出图，变体句整个消失）。
    # 机位字段是结构化入参，组装时会翻译成英文并稳定进提示词，不会被洗掉。
    ("侧45", ""),
    ("斜角", "; profile view, head turned to the side, eye line off camera, "
             "environment kept in soft focus behind the shoulder"),
    ("过肩", "; three-quarter back view shot from just behind the shoulder, "
             "near shoulder soft and out of focus"),
    ("仰拍", "; slight low angle, camera just below eye level looking up at the face, "
             "environment kept in soft focus"),
)


def _vary_face_framing(shots: list[dict]) -> int:
    """同场景第 2 个起的贴脸镜（近景/特写 + 平视）换机位，返回改动镜数。

    必须跑在提示词组装之后（改的是拼好的 image_prompt 文本），落库之前。
    只动 `camera_angle` 为空/平视的镜——已经写了俯拍/仰拍/过肩的是导演有意为之，不覆盖。
    """
    by_scene: dict = {}
    for s in shots:
        by_scene.setdefault(str(s.get("scene_no") or s.get("scene_name") or ""), []).append(s)
    changed = 0
    for group in by_scene.values():
        group = sorted(group, key=lambda x: x.get("idx") or 0)
        k = 0
        for s in group:
            if str(s.get("card_kind") or "").strip():
                k = 0
                continue
            if str(s.get("shot_size") or "").strip() not in ("近景", "特写"):
                continue                   # 尺度拉开的镜不参与编号，但也不重置（同场景累计）
            if not [x for x in (s.get("characters") or []) if str(x).strip()]:
                continue                   # 空镜不算贴脸镜
            if str(s.get("camera_angle") or "").strip() not in ("", "平视"):
                continue
            k += 1
            new_ang, suffix = _FACE_ANGLE_VARIANTS[(k - 1) % len(_FACE_ANGLE_VARIANTS)]
            p = str(s.get("image_prompt") or "")
            if suffix and p and not any(t in p for t in ("three-quarter view", "profile view",
                                                         "just behind the shoulder")):
                head = "AAA game cinematic CG, "
                if p.startswith(head):
                    s["image_prompt"] = head + suffix.lstrip("; ") + ", " + p[len(head):]
                else:
                    s["image_prompt"] = p.rstrip() + suffix
            if new_ang:
                s["camera_angle"] = new_ang
            note = str(s.get("qc_note") or "")
            tag = "机位:防证件照(%s)" % (new_ang or "平视")
            if tag not in note:
                s["qc_note"] = (note + " | " + tag).strip(" |")
            changed += 1
    return changed


def _shot_signature(action, size) -> str:
    """重拆继承判据：动作（去标点前 12 字）+ 景别。

    只比动作不比景别是不够的——把「中景拍微表情」改成「近景拍微表情」时动作没变，
    但构图必须重画，继承旧图等于把缺陷焊死。所以景别进签名。
    """
    a = re.sub(r"[\s，,。；;：:、“”\"'（）()！!？?、…—\-]", "", str(action or ""))
    return "%s|%s" % (a[:12], str(size or "").strip())


def persist_shots(db, episode_id: int, project_id: int, shots: list[dict]):
    """镜头卡落库（故事板数据层）：重建本集 shots（重拆即覆盖，保留已生成首尾帧路径）。"""
    from ..db import Shot
    # 【#397】代词先落成人名：`characters` 里留着"她"，资产清单就匹配不上，
    # 这一镜会变成"有台词却没脸的替身"（提示词里没有该角色外观）。
    try:
        shots, _pron = _resolve_character_pronouns(shots)
    except Exception as e:
        print(f"[#397] 代词归名失败（原样落库）：{e}", flush=True)
    # 【#186】真实场景逻辑闸门：拆解是 LLM 写的，它只顺着语气编，不管物理与生活常识。
    # 凡是有唯一正确答案的矛盾（室内下雨、室内写露天、夜戏写正午烈日、说"只有一个人"
    # 却有两个角色、单镜 9 秒）在这里直接改；需要人判断的只记问题不擅自动。
    try:
        from .scene_logic import audit_shots, format_report
        shots, _issues = audit_shots(shots)
        if _issues:
            print(format_report(_issues), flush=True)
    except Exception as e:      # 闸门自身失败不能挡住落库
        print(f"[#186] 场景逻辑闸门失败（原样落库）：{e}", flush=True)
    old = db.scalars(select(Shot).where(Shot.episode_id == episode_id)).all()
    keep = {(o.idx): o for o in old}
    _dropped: list[int] = []          # 【#425b】内容变了、旧资产不能继承的镜号
    for o in old:
        db.delete(o)
    db.flush()
    for sh in shots:
        _pose_mj = consistency_lib.pose_norm(sh.get("pose_axis"))
        row = Shot(
            project_id=project_id, episode_id=episode_id, idx=sh["idx"],
            scene_no=sh["scene_no"], scene_name=sh["scene_name"],
            int_ext=sh["int_ext"], tod=sh["tod"], duration=sh["duration"],
            shot_size=sh["shot_size"], camera_move=sh.get("camera_move", "固定"),
            camera_move2=sh.get("camera_move2", ""),   # #429j 组合运镜第二段（≤2 段）
            camera_speed=sh.get("camera_speed", "normal"),
            camera_dir=sh.get("camera_dir", ""),
            camera_motivation=sh.get("camera_motivation", ""),
            impact_at=float(sh.get("impact_at") or 0.0),
            framing_start=sh.get("framing_start", ""), framing_end=sh.get("framing_end", ""),
            camera_angle=sh.get("camera_angle", ""), focal_length=sh.get("focal_length", ""),
            focus_transition=sh.get("focus_transition", "none"),
            blocking=sh.get("blocking", ""), character_path=sh.get("character_path", ""),
            axis_left=sh.get("axis_left", ""), axis_right=sh.get("axis_right", ""),
            axis_cross=sh.get("axis_cross", ""),
            light_baseline=sh.get("light_baseline", ""),
            # 【#332】导演思维：切这一刀的理由 + 本场意图（缺字段的老链路安全落空串）
            cut_reason=(sh.get("cut_reason") or sh.get("why") or "").strip()[:60],
            scene_intent=(sh.get("scene_intent") or "").strip()[:120],
            contact_kind=sh.get("contact_kind", "") or "",
            contact=sh.get("contact", "") or "",
            contact_at=float(sh.get("contact_at") or 0) or None,
            flare=sh.get("flare", "") or "",
            char_looks_json=json.dumps(sh.get("_char_looks") or [], ensure_ascii=False),
            solo_prompts_json=json.dumps(sh.get("_solo_prompts") or [], ensure_ascii=False),
            posture_json=json.dumps(_norm_posture(
                sh.get("posture"), _uniq_names(sh.get("characters", []) or []),
                sh.get("action", ""), sh.get("blocking", "")), ensure_ascii=False),
            # 【#421】三轴落进 motion_json（与用户在 UI 里手改的动作控制同一个容器，
            # 这样既有的 PATCH /shots/{id} 白名单一扩就能改，不需要再加一列）。
            motion_json=json.dumps(_pose_mj, ensure_ascii=False) if _pose_mj else "{}",
            subject_action=sh.get("action", ""), light=sh.get("image_slots", {}).get("light", ""),
            composition=sh.get("image_slots", {}).get("composition", ""),
            characters_json=json.dumps(_uniq_names(sh.get("characters", [])), ensure_ascii=False),
            props_json=json.dumps(_uniq_names(sh.get("props", [])), ensure_ascii=False),
            dialogue=sh.get("dialogue", ""), sfx=sh.get("sfx", ""),
            image_prompt=_dedupe_saved(_gate_weather_on_save(sh.get("image_prompt", ""), sh)),
            end_frame_prompt=_dedupe_saved(_gate_weather_on_save(sh.get("end_frame_prompt", ""), sh)),
            video_prompt=_dedupe_saved(_gate_weather_on_save(sh.get("video_prompt", ""), sh)),
            key_frame_prompt=_dedupe_saved(sh.get("key_frame_prompt", "")),
            action_beats_json=json.dumps(sh.get("action_beats", []), ensure_ascii=False),
            atmosphere=sh.get("atmosphere", ""),
            mood_tags_json=json.dumps(sh.get("mood_tags", []), ensure_ascii=False),
            vfx_type=sh.get("vfx_type", "none"), vfx_note=sh.get("vfx_note", ""),
            # 【#428b】视线方向：模型整集不填（ep136 慢档重拆两次都只有 1/9 有值，
            # 原始输出里连这个键都不出现），但轴位 axis_left/axis_right 是稳定的 9/9。
            # "谁在画面左、谁在画面右"本身就把视线定死了，所以这里由轴位确定性派生，不再等模型。
            screen_direction=((sh.get("screen_direction") or "").strip()
                              or _dr.derive_screen_direction(sh.get("characters") or [],
                                                             sh.get("axis_left") or "",
                                                             sh.get("axis_right") or "")),
            composition_anchor=sh.get("composition_anchor", ""),
            prev_summary=sh.get("prev_summary", ""), next_goal=sh.get("next_goal", ""),
            continuity_guidance=sh.get("continuity_guidance", ""),
            transition_in=sh.get("transition_in", ""),
            beat=(sh.get("beat") or "").strip().lower(),
            task=golden.normalize_task(sh.get("task") or ""),
            state=(sh.get("state") or "")[:80],
            needs_end_frame=int(sh.get("needs_end_frame", 0)))
        # 闭环保护：同序号镜头已生成过首帧/尾帧/视频 → 继承成果引用与状态。
        # 重拆是"回退重走流程"，不是丢弃已生成的产物；提示词变了用户可手动重新生成。
        # 【#425b】但只在该镜"还真的是同一镜"时继承：P47 重拆把 18 镜变 25 镜，
        # 旧 s3（全景·林霄站立）的立绘视频被挂到新 s3（近景·脸部特写）上——
        # 16 条旧片全错配，成片里人人对错镜。判据用「动作签名 + 景别」，
        # 只改提示词不动动作的常规重拆照旧继承，内容变了就当新镜重出。
        prev = keep.get(sh["idx"])
        if prev is not None and _shot_signature(prev.subject_action, prev.shot_size) == \
                _shot_signature(sh.get("action", ""), sh.get("shot_size", "")):
            if prev.first_frame_path and Path(prev.first_frame_path).exists():
                row.first_frame_path = prev.first_frame_path
            if prev.end_frame_path and Path(prev.end_frame_path).exists():
                row.end_frame_path = prev.end_frame_path
            if prev.video_path and Path(prev.video_path).exists():
                row.video_path = prev.video_path
            if row.first_frame_path:
                row.status = "video_ready" if row.video_path else "first_ready"
        elif prev is not None:
            _dropped.append(int(sh["idx"]))
        db.add(row)
    db.commit()
    if _dropped:
        print(f"[#425b] 重拆后画面不再匹配，已丢弃 {len(_dropped)} 镜旧资产"
              f"（{','.join('s%d' % i for i in _dropped)}），需重出首帧/视频", flush=True)

    # 【#345】镜头账本：三字段旁挂到 shot_ledger（(episode_id, idx) 主键，重拆后按 idx 自动对上）。
    # 落库失败不能挡住拆解——账本只是"约束的载体"，丢了等于没有约束，不影响出图。
    try:
        from . import shot_ledger as _ledger
        n = _ledger.save(db, episode_id, project_id,
                         [_ledger.from_shot_dict(sh) for sh in shots])
        print(f"[#345] 镜头账本写入 {n} 行（依赖/可见证据/景别限制）", flush=True)
        # 立刻校验一次：结构性错误在"拆完"这一刻就报，不必等出图后被 QC 兜
        from . import shot_guard as _guard
        _res = _guard.check(db, episode_id)
        print(_guard.report(_res), flush=True)
    except Exception as e:
        print(f"[#345] 账本写入/校验失败（不影响出图）：{type(e).__name__} {e}", flush=True)

    # 【#369】集数卡：拆完立刻补「片头集数卡 + 片尾未完待续/全剧终卡」两条分镜。
    # 放在账本之后：账本按 LLM 出的镜头建（卡不是 LLM 产的镜，不该进依赖图）。
    try:
        from . import episode_cards as _cards
        _made = _cards.ensure(db, episode_id)
        if _made:
            print(f"[#369] 集数卡已补：{_made.get('open', {}).get('big', '')} / "
                  f"{_made.get('end', {}).get('big', '')}", flush=True)
    except Exception as e:
        print(f"[#369] 集数卡补齐失败（不影响拆解）：{type(e).__name__} {e}", flush=True)


# ---------- 6. 就地重组装提示词（不重跑 LLM，改模板/改运镜后秒级生效） ----------

def reassemble_episode_prompts(db, episode_id: int, project_id: int, preset: str,
                               lifelike: bool = True, lifelike_full: bool = False,
                               only_shot_id: int | None = None) -> int:
    """从已有镜头卡重建首帧/尾帧/关键帧/视频提示词（零 LLM 调用）。

    改提示词模板、改运镜向量、勾尾帧之后，用这个接口让结果立刻重算，
    不必再等一次 2 分钟的拆解——这是压住随机性的关键操作。

    【#429l】`only_shot_id`：只重算指定镜头。界面上"点一下给运镜"是交互动作，
    整集重算实测 33s（P48 26 镜）——用户点完按钮要等半分钟，体验上等于没有。
    单镜过滤后走的是同一套 render 逻辑，结果与整集重算的该镜逐字一致
    （`_probe_cam429l.py` H1/H2 对比断言）。
    """
    from ..db import Character, Prop, Scene, Shot
    from .continuity import apply_continuity, beats_text, pick_beat, split_beats
    from .prompt_templates import render, resolve
    from ..style_vocab import combined_shot_vocab
    from ..light_grades import apply_grade
    from ..db import Project as _Proj
    _proj = db.get(_Proj, project_id)
    _genre = (getattr(_proj, "genre", "") if _proj else "") or ""
    # 【#307】颜值档（重算提示词也走同一档，否则改完档位重算出来的还是旧脸）
    try:
        from ..beauty import level_of_project as _level_of_project
        _beauty = _level_of_project(_proj) if _proj else ""
    except Exception:
        _beauty = ""
    # 全片光影/色彩预设（RHTV 节点底部那类滤镜层）：只写提示词，不耗 token、不调云端
    _proj_grade = (getattr(_proj, "light_grade", "") if _proj else "") or ""

    rows = db.scalars(select(Shot).where(Shot.episode_id == episode_id)
                      .order_by(Shot.idx)).all()
    # 【#369】集数卡不参与提示词重算：它们没有角色/场景/运镜，重算只会把
    # "程序绘制卡面：剧名/第 N 集"这句说明覆盖成一串无意义的风味词。
    rows = [r for r in rows if not (getattr(r, "card_kind", "") or "").strip()]
    if only_shot_id:            # 【#429l】单镜重算（点一下给运镜用），见函数 docstring
        rows = [r for r in rows if r.id == int(only_shot_id)]
    if not rows:
        return 0
    # 【#356】道具名归一：镜头卡里写「收录机」、道具库叫「双卡收录机」，名字对不上，
    # 下游按名取参考图/外观全部落空 → 每镜重新发明一台机器。重算提示词时统一改名。
    try:
        _props = db.scalars(select(Prop).where(Prop.project_id == project_id)).all()
        _pnames = [p.name for p in _props if p.name]
        try:
            from . import prop_lexicon as _plx
            _alias = dict(_plx._ALIASES)
        except Exception:
            _alias = {}

        def _canon(nm: str) -> str:
            nm = str(nm or "").strip().strip("「」【】 ")
            if not nm or nm in _pnames:
                return nm
            if _alias.get(nm) in _pnames:
                return _alias[nm]
            cands = [p for p in _pnames if nm in p or p in nm]
            return sorted(cands, key=len, reverse=True)[0] if cands else nm

        for sh in rows:
            try:
                _raw = json.loads(sh.props_json or "[]") if isinstance(sh.props_json, str) \
                    else (sh.props_json or [])
            except Exception:
                continue
            _new = []
            for x in _raw:
                _n = x.get("name") if isinstance(x, dict) else x
                _c = _canon(_n)
                if isinstance(x, dict):
                    x = dict(x)
                    x["name"] = _c
                    _new.append(x)
                else:
                    _new.append(_c)
            if _new != _raw:
                sh.props_json = json.dumps(_new, ensure_ascii=False)
    except Exception as _e:
        print(f"[#356] 道具名归一失败（不影响重算）：{_e}", flush=True)
    # 【#342】本集是否"在雨里"（同拆解路径口径）
    _rainy_ep = False
    try:
        from ..db import Episode as _Ep2
        _ep2 = db.get(_Ep2, episode_id)
        _txt2 = (_ep2.script_text or "") if _ep2 else ""
        _rainy_ep = bool(
            any(k in _txt2 for k in _RAIN_CUE)
            or any("雨" in str(getattr(x, "scene_name", "") or "") for x in rows))
    except Exception:
        _rainy_ep = False
    chars = {c.name: json.loads(c.prompt_json or "{}")
             for c in db.scalars(select(Character)
                                 .where(Character.project_id == project_id)).all()}
    scenes_db = {s.name: s for s in db.scalars(select(Scene)
                 .where(Scene.project_id == project_id)).all()}
    props_db = {p.name: p for p in db.scalars(select(Prop)
                .where(Prop.project_id == project_id)).all()}
    base_looks = {c.name: (c.base_prompt or "")
                  for c in db.scalars(select(Character)
                                      .where(Character.project_id == project_id)).all()}
    s = get_style(preset)

    # 用行数据重建可计算的镜头字典，跑一次连续性与拍点
    dicts = []
    for r in rows:
        dicts.append({
            "row": r, "idx": r.idx, "scene_name": r.scene_name,
            "scene_no": getattr(r, "scene_no", None),
            "action": r.subject_action, "blocking": r.blocking,
            "character_path": r.character_path, "duration": r.duration,
            "characters": json.loads(r.characters_json or "[]"),
            "props": json.loads(r.props_json or "[]"),
            # 【#203】重组装必须带 int_ext：`_vfx_tokens` 靠它判室内，缺了字段就
            # 一律当室外，室内镜照样吃正文兜底的闪电/玻璃特效词（s20 就这么中招）。
            "int_ext": getattr(r, "int_ext", "") or "",
            "motion": json.loads(getattr(r, "motion_json", "") or "{}"),
            "transition_in": (getattr(r, "transition_in", "") or "").strip().lower(),
            "beat": (getattr(r, "beat", "") or "").strip().lower(),
            "task": (getattr(r, "task", "") or "").strip().lower(),
            "state": (getattr(r, "state", "") or "").strip(),
            # 运镜动机也要进翻译层：英文提示词里 "triggered by ..." 那段要用它
            "camera_motivation": (getattr(r, "camera_motivation", "") or "").strip(),
            # 180 度轴线（#174）：rebuild 必须带上，否则 enforce 看不到库里已有的轴线
            "axis_left": (getattr(r, "axis_left", "") or "").strip(),
            "axis_right": (getattr(r, "axis_right", "") or "").strip(),
            "axis_cross": (getattr(r, "axis_cross", "") or "").strip(),
            # 【#428】视线方向：单人镜的"朝画面哪边看"要靠它，重组装时才写得出
            # 「他在跟画外的人说话」——没有这句，单人镜会被画成直视镜头（像在对观众讲话）。
            # 【#428b】库里为空时（#428 之前拆的集）同样按轴位派生，否则老数据永远缺这一句。
            "screen_direction": ((getattr(r, "screen_direction", "") or "").strip()
                                 or _dr.derive_screen_direction(
                                     json.loads(getattr(r, "characters_json", "") or "[]"),
                                     getattr(r, "axis_left", "") or "",
                                     getattr(r, "axis_right", "") or "")),
            # 光影连续性（#175）：本镜光 + 本场基线，都要带进来，否则重组装看不到库里已定的基线
            "light": (getattr(r, "light", "") or "").strip(),
            "light_baseline": (getattr(r, "light_baseline", "") or "").strip(),
            # 接触动力学（#176）：同上，不带给下游就每次重组装都丢一次接触
            "contact_kind": (getattr(r, "contact_kind", "") or "").strip(),
            "contact": (getattr(r, "contact", "") or "").strip(),
            "contact_at": float(getattr(r, "contact_at", 0) or 0),
            # 镜头光晕（#177）：不给下游，每次重组装就丢一次光晕来源
            "flare": (getattr(r, "flare", "") or "").strip(),
            "posture": json.loads(getattr(r, "posture_json", "") or "{}"),
            "dialogue": r.dialogue or "", "sfx": r.sfx or "",
            "atmosphere": getattr(r, "atmosphere", "") or "",
            "vfx_type": getattr(r, "vfx_type", "") or "",
            "vfx_note": getattr(r, "vfx_note", "") or "",
            "focal_length": getattr(r, "focal_length", "") or "",
            # 【#323】镜头语言字段也要带进来：旧版这里只给了 action/blocking/light，
            # 于是 rebuild 渲染时 `d.get("camera_move")` 全空 → 视频提示词里
            # "camera:" 整段消失（S6/S13 现场："写了推，视频里没有运镜"），
            # 而导演执法层拿不到 shot_size 也就无法判断推镜落幅是否变宽。
            "shot_size": (r.shot_size or "").strip(),
            "camera_angle": (getattr(r, "camera_angle", "") or "").strip(),
            "camera_move": (getattr(r, "camera_move", "") or "").strip(),
            # 【#429j】重建链也要带第二段运镜，否则 rebuild 渲染出来的视频提示词
            # 只剩第一段（与 #323 那次「camera 段整段消失」同类：字段在库里、链路没透传）
            "camera_move2": (getattr(r, "camera_move2", "") or "").strip(),
            "camera_dir": (getattr(r, "camera_dir", "") or "").strip(),
            "camera_speed": (getattr(r, "camera_speed", "") or "").strip(),
            "framing_start": (getattr(r, "framing_start", "") or "").strip(),
            "framing_end": (getattr(r, "framing_end", "") or "").strip(),
            "tod": (getattr(r, "tod", "") or "").strip(),
            "image_slots": {"subject_action": r.subject_action, "light": r.light,
                            "composition": r.composition, "shot_size": r.shot_size,
                            "framing_end": r.framing_end},
        })
    # 中文内容字段 → 英文副本（缓存优先；缓存全命中时仍是零 LLM）
    # 轴线执法必须在翻译之前：#174 的 staging 段要用英文名，若先翻译再执法，
    # 翻译时 axis_* 还是空、拿不到译文，提示词里就会出现「陈默 on frame left」（2026-12-09 实测）
    golden.inherit_states(dicts)   # 跨镜持久状态账本
    # 【#329】就地闸门（rebuild 也要跑）：老项目里那些"characters=[] 却写手在挖土"
    # 的孤儿动作，只在拆解时修的话，重算提示词会把错误原样保留。这里只跑不删镜的
    # 三项（越界/孤儿动作/定帧），dedupe 会删镜——rebuild 阶段不能删，跳过。
    try:
        from . import shot_consistency as _sc
        _orph = _sc.fix_orphan_action(dicts)
        _off = _sc.fix_offcast_subjects(dicts)
        _fz = _sc.de_freeze(dicts)
        for _d in dicts:
            _row = _d.get("row")
            if _row is None:
                continue
            _row.subject_action = _d.get("action", _row.subject_action)
            _row.characters_json = json.dumps(_d.get("characters") or [], ensure_ascii=False)
            _row.state = _d.get("state", getattr(_row, "state", "") or "")
        if _orph or _off["fixed"] or _fz:
            print(f"[#329] rebuild 闸门：孤儿动作 {len(_orph)} / 越界 {_off['fixed']} / "
                  f"定帧 {_fz}", flush=True)
    except Exception as _e:
        print(f"[#329] rebuild 闸门跳过：{_e}", flush=True)
    _enforce_axis(dicts)           # #174 轴线执法（rebuild 路径）
    _enforce_light(dicts)          # #175 光影执法（同一位置、同一理由：要赶在翻译之前）
    # 【#418】运镜值归一也要跑：库里/hand 填的「希区柯克变焦」「跟拍」「pov」这类写法，
    # 不归一会让 rebuild 出来的 video_prompt 拿到一个 resolve 不出的词、运镜段直接消失。
    _normalize_camera_values(dicts)
    director_pass.apply(dicts)     # #323 导演执法：运镜弧线/转场/光位/落地（同一位置）
    # 【#335】重建链路同样要收口：不跑这一步，rebuild 出来的 framing/运镜仍是执法前的状态
    from . import post_pipeline as _pp2
    _pp2.finalize(dicts)
    _translate_shot_slots_sync(dicts)
    for d in dicts:
        d["action_beats"] = split_beats(_en_of(d, "action", d["action"]))
    apply_continuity(dicts)
    # 承接锚查表：idx → (该镜结束状态, 站位描述, 人数)，供下一镜 state_short 使用
    _state_by_idx = {d0["idx"]: (_en_of(d0, "state", d0.get("state") or ""),
                                 _en_of(d0, "blocking", d0.get("blocking") or ""),
                                 len(d0.get("characters") or []),
                                 list(d0.get("characters") or []))
                     for d0 in dicts}

    tpl_ff, tid_ff = resolve(db, project_id, "shot_first_frame")
    tpl_ef, _ = resolve(db, project_id, "shot_end_frame")
    tpl_vd, _ = resolve(db, project_id, "shot_video")

    for d in dicts:
        r = d["row"]
        # 【#304】道具定格镜（motion_json 带 still_prop）**不组装提示词**：
        # 它的首帧直接落道具纯净主视图，一次模型都不碰；硬组装出来会是
        # "detail shot of the empty space, no people"——空镜模板套在道具镜上，
        # 既不对也没用，还容易被人当成"这镜要出空镜"。
        try:
            _mj = json.loads(getattr(r, "motion_json", "") or "{}")
        except Exception:
            _mj = {}
        if isinstance(_mj, dict) and str(_mj.get("still_prop") or "").strip():
            r.image_prompt = (f"props only, no people, no hands, {_mj['still_prop']} centered, "
                              f"product still on a blurred night background")
            r.video_prompt = ""
            continue
        # 单镜头可挂自己的模板（特殊镜头：开场、定格、空镜等），未挂则回落到项目默认
        tpl_ff_shot, tid_x = (resolve(db, project_id, "shot_first_frame", r.prompt_template_id)
                              if getattr(r, "prompt_template_id", None) else (tpl_ff, tid_ff))
        scene_concept = _scene_concept_for(d["scene_name"], scenes_db)
        d["characters"] = _uniq_names(d.get("characters"))
        char_looks = [_look_of(chars.get(n, {}), base_looks.get(n, '')) for n in d["characters"]]
        char_looks = [x for x in char_looks if x]
        # 【#342】兜底再过一道非人爪约束
        char_looks = [_nonhuman_clause(x, {"_self": x}) for x in char_looks]
        # 【#388-AD】重组装路径同一口径：特写/大特写只留头面部锚
        if _is_extreme_close(r.shot_size or ""):
            char_looks = [_closeup_face_only(x, str(d.get("action") or "")) for x in char_looks]
        _has_cast = bool(d["characters"])   # #325 有人与否看 characters，不看外观槽
        _lf, _q = _dedupe_pair(
            lifelike_tokens(preset, human=_has_cast, pose=False,
                            consistent=not lifelike_full, beauty=_beauty) if lifelike else "",
            _dedupe_tokens([quality_suffix(preset, human=_has_cast, compact=True,
                                           beauty=_beauty),
                            model_tokens("sdxl", "image")]))
        _plist = _shot_props_for(
            d.get("props"), d.get("action") or "",
            _en_of(d, "action", d.get("action", "")),
            _en_of(d, "blocking", d.get("blocking", "")), props_db)
        if _plist != [n for n in (d.get("props") or [])]:
            # 【#357】补进来的道具必须落库：shot_service 按 props_json 取参考图，
            # 只写进提示词的话模型手里还是没有这台收录机的样子，照样画成电视。
            d["props"] = _plist
            try:
                r.props_json = json.dumps(_plist, ensure_ascii=False)
            except Exception:
                pass
        _props = single_moment(_prop_tokens_for(_plist, props_db))
        if str(d.get("contact_kind") or "") == "prop_out":   # 同上：拆分出的人物镜不写道具槽
            _props = ""
        # 【P45·2026-12-30】同一套：raw 落库对齐名单，进提示词的加序数标签。
        # rebuild-prompts 走的就是这一段——上一轮只改 shot_service 时这里没动，
        # 所以"标签"永远进不了落库提示词。
        _cs_raw = [_char_short(chars.get(n, {}), _char_budget(len(d["characters"])))
                   for n in d["characters"]]
        _cs = _labeled_cast_looks([x for x in _cs_raw if x])
        # 【#307】颜值层短词（与拆解组装同一套规则）
        _beauty_short = _beauty_short_for(_beauty, d["characters"], chars)
        if _beauty_short:
            _cs = [_beauty_short] + _cs
        _cs = _soften_looks(_beauty, _cs)
        # 【#307】特写/近景摘下半身词（否则"close-up"与"白裙+白鞋"打架，出一颗巨头）
        if _is_head_shot(r.framing_start or r.shot_size or ""):
            _cs = [_head_shot_clothes(x) for x in _cs]
        # 【#388-AD】特写/大特写：短版外观串只留头面部锚
        if _is_extreme_close(r.shot_size or r.framing_start or ""):
            _cs = [_closeup_face_only(x, str(d.get("action") or "")) for x in _cs]
        _char_short_join = ", ".join(_cs)
        _cs_map = {n: _char_short(chars.get(n, {}), 30) for n in d["characters"]}

        _pv_state, _pv_blk, _pv_n, _pv_names = _state_by_idx.get(
            (d.get("idx") or 0) - 1, ("", "", 1, []))
        _state_short = _carry_state(_pv_state, _en_of(d, "state", d.get("state") or ""),
                                    _pv_blk, _pv_n,
                                    r.shot_size or "",
                                    names=d.get("characters") or [],
                                    prev_names=_pv_names)
        _posture = _norm_posture(d.get("posture"), d.get("characters") or [],
                                 d.get("action", ""), d.get("blocking", ""))
        # 【#202】本镜主角的代词：动作句/补绑句/反应短语三处共用，跟角色性别走
        _pn = _pronoun_en(chars, d.get("characters"))
        # 【#359f】部位特写在 common 之前就要判出来：characters/layout 两个槽在下面先组装，
        # 等 _pv 算完再塞 flag 已经晚了（实测 s2 仍带着 "only two people ... at right"）。
        _pv_pre = _part_shot_vars(str(d.get("action") or ""), r.shot_size or "")
        _part_pre = bool(_pv_pre and _pv_pre.get("part_only", True))
        common = {
            # 空镜（无角色入镜）按场景适配风格锁，禁止人像专用词进入无人画面
            "style_lock": s["style_lock"] if _has_cast else style_lock_for("scene", preset),
            # #323：含人物的镜头不许带"空场/无人"词（unoccupied interior space / empty set）。
    # 这类词与人形互相抵消，是"人物锁不住"的稳定来源之一。
    "scene": (_closeup_scene(_clean(scene_concept),
                                     r.framing_start or r.shot_size or "",
                                     len(d.get("characters") or []),
                                     getattr(r, "int_ext", "") or "")
                      if not _has_cast else director_pass.strip_empty_set(_clean(scene_concept))),
            # 【#359f】部位特写不写外观串与站位（同 _multi_layout_hint 注释）
            "characters": ("" if _part_pre
                           else ", ".join(_clean(x) for x in char_looks)
                           + _multi_layout_hint(d.get("characters"), char_looks,
                                                action=d.get("action") or "",
                                                size=d.get("shot_size") or getattr(r, "shot_size", "") or "")),
            "props": _props,
            # 短版槽位（与拆解组装同一套规则）：分镜模板只引用这几项
            "style_short": shot_style_short(preset),
            "char_short": _char_short_join,
            "layout": _multi_layout_hint(d.get("characters"), char_looks, 
                                           _en_of(d, "blocking", d.get("blocking", "")),
                                           action=d.get("action") or "",
                                           part_only=_part_pre,
                                           size=d.get("shot_size") or getattr(r, "shot_size", "") or ""),
            "scene_short": _scene_short(_closeup_scene(
                _clean(scene_concept), r.framing_start or r.shot_size or "",
                len(d.get("characters") or []), getattr(r, "int_ext", "") or "")
                if not _has_cast else _clean(scene_concept)),
            "props_short": _props_short(_props),
            "light_short": _with_beauty_light(
                _light_short_grade(_en_of(d, "light", r.light or ""),
                                   (r.light_grade or "") or _proj_grade,
                                   getattr(r, "tod", "") or ""),
                _beauty, _has_cast),
            # 【#202】同上：首帧景别取起幅 framing_start，理由见拆解组装处
            "framing_short": _apply_hand_safe(
                _two_shot_framing(
                    _framing_angle_short(r.framing_start or r.shot_size or "", r.camera_angle or "",
                                        f"{scene_concept} {d.get('action') or ''} {r.subject_action or ''}"),
                    len(d.get("characters") or []), d.get("props") or [],
                    " ".join(str(x or "") for x in (r.composition, d.get("action"),
                                                    d.get("blocking"), r.subject_action))),
                " ".join(str(x or "") for x in (r.composition, d.get("action"),
                                                d.get("blocking"), r.subject_action)),
                r.shot_size or ""),
            "framing_end_short": _framing_angle_short(
                r.framing_end or r.shot_size or "", r.camera_angle or "",
                f"{scene_concept} {d.get('action') or ''}"),
            "lifelike": _lf,
            # 风格词库+题材词库 + 拍点张力 token（hook/peak/cliffhanger 镜头获得
            # 更强的表演张力词，把留存波形落到提示词层面）
            # 动作镜识别（打斗词库）：命中打击/追逐词 → 注入动态姿态词（与拆解组装一致）
            # 特效镜识别（特效词库 #81）：与拆解组装一致
            # 风格词库按镜头上下文取类（2026-11-27，与拆解组装同一规则）
            # #325 年代守卫（同上）
            "vocab": _era_guard(", ".join(x for x in (combined_shot_vocab(
                preset, _genre, preset_kinds=_preset_kinds_for(d),
                genre_kinds=(("mood", "hooks") if _hp(d)[0] else ()),
                rotate=int(d.get("idx") or 0),
                max_hooks=_hp(d)[0], hook_hint=_hp(d)[1]),
                _beat_tokens(d.get("beat")),
                golden.task_tokens(d.get("task"), "video"),
                action_tokens(_act_level(d), "image"),
                _vfx_tokens(d, "image")) if x),
                scene_concept, d.get("scene_name"), d.get("action")),
            # 同上：任务词的景别与 framing_short 撞车时让位（短版模板没有 composition 槽）
            "task": _strip_dup_size(
                golden.task_tokens(d.get("task")),
                _framing_angle_short(r.framing_start or r.shot_size or "", r.camera_angle or "",
                                     f"{scene_concept} {d.get('action') or ''}")),
            # 同上：重组装也喂 SDXL 方言（与拆解组装保持一致）+ 精简画质尾
            "quality": _q,
            # 承接上一镜的结束状态（模板插在景别之后、动作之前）
            "state_short": _state_short,
        }
        v = dict(common)
        # 【#421】图 02 三轴：**重组装这条路才是 rebuild-prompts 真正走的那一条**，
        # 只在 `_assemble_shot_prompts`（拆解后组装）里加等于没加——实测挂了三轴的
        # 镜头过 rebuild 后提示词一字不变，就是漏在这里。
        _pose_seg2 = consistency_lib.pose_clause(d.get("motion") or {}, with_lock=True)
        _handish2 = bool(_HAND_RE.search(" ".join([
            str(r.composition or ""), str(d.get("action") or ""),
            str(r.subject_action or ""), str(r.composition_anchor or "")]))
        ) and "特写" not in str(r.shot_size or "")
        _fr2 = _hand_safe_framing(
            _two_shot_framing(_en_size(r.shot_size), len(d.get("characters") or [])), _handish2)
        v.update({
            # 与拆解组装同一套规则（_bind_subject / _strip_dup_size）：
            # 重组装是"就地重算全部镜头提示词"的入口，两处不一致的话，
            # 点了「重组装提示词」也改不动主语缺失和景别重复（2026-12-08 实测踩到）
            "action": ", ".join(x for x in (
                _posture_ok(_posture_phrase(_posture, d.get("characters") or [], r.shot_size or ""),
                            _en_of(d, "action", d.get("action") or "")
                            + " " + _en_of(d, "subject_action", ""),
                            " ".join(str(x or "") for x in (d.get("action"), r.subject_action))),
                                             _pose_seg2,
                                             _bind_subject(
                _shot_action(_best_action(pick_beat(d["action_beats"], "trigger"),
                                          _en_of(d, "action", d["action"])),
                             d["action_beats"], d.get("characters"), _pn),
                d.get("characters"), r.shot_size or "", _pn)) if x),
            "motion": _motion_image_tokens(d.get("motion") or {}),
            "lens": _en_lens(d.get("focal_length", "")),
            "atmosphere": _clean(_en_of(d, "atmosphere", r.atmosphere or "")), "framing": _fr2,
            "prev": _clean(d.get("prev_summary", "")),
            "angle": _en_angle(r.camera_angle), "light": _clean(apply_grade(
                _en_of(d, "light", r.light or ""), (r.light_grade or "") or _proj_grade)),
            "composition": _strip_dup_size(_clean(", ".join(x for x in [
                _en_of(d, "composition", r.composition or ""),
                d.get("composition_anchor", "")] if x)), _fr2),
        })
        # 【#303】构图槽里"强调手部"这类微距指令：手部强调只对特写成立
        v["composition"] = _strip_hand_macro(v.get("composition") or "", r.shot_size or "")
        # 【#303】手部主语降级：action 主语是"某某的手"时改写成"某某用一只手…"
        v["action"] = _dehand_subject(v.get("action") or "", r.shot_size or "")
        # 模型会把手当主体放大成巨手；动作原文常只写 push/hold、不含 hand 一词，
        # 所以判据看"有无接触 / 手里有无道具"，不看动词。
        _prop_out2 = str(d.get("contact_kind") or "") == "prop_out"
        if _prop_out2:
            v["action"] = ", ".join(x for x in (
                v.get("action") or "",
                "looking down at the ground") if x)
        # 【#396】同拆解路径：景别锚已自带裁剪时不再补"腰以上"（P30 s15 中景重复）
        if (not SHOT_SIZE_EN.get(str(r.shot_size or "").strip())
                and not any(k in (r.shot_size or "") for k in ("特写", "大特写", "远景", "全景"))
                and not _prop_out2
                and not _handish2   # 已退回中全景时不能再写"腰以上"
                # 【#325】空镜别写"腰以上"（同拆解路径，P18 S6 现场）
                and bool(d.get("characters"))
                and (d.get("contact_kind") or d.get("contact") or (d.get("props") or []))):
            v["action"] = ", ".join(x for x in (
                v.get("action") or "",
                "framed from the waist up, the whole upper body and face stay inside the frame") if x)
        # 【#355】与拆解组装同一处口径：物件贴身的局部特写优先接管（脸出画，只留部位）
        _bv2 = _body_detail_vars(str(d.get("action") or ""), r.shot_size or "",
                                 d.get("props") or [], d.get("characters") or [],
                                 " ".join(str(x) for x in (json.loads(r.char_looks_json or "[]") or [])
                                          if x))
        if _bv2:
            v["char_short"] = _bv2["char_short"]
            v["framing_short"] = _bv2["framing_short"]
            v["task"] = ""
            v["action"] = ", ".join(x for x in (
                _bv2["prefix"], v.get("action") or "", _bv2["suffix"]) if x)
        # 【#292】与拆解组装同一处口径：部位特写不写外观锚词，只写"一只手"。
        _pv2 = None if _bv2 else _part_shot_vars(str(d.get("action") or ""), r.shot_size or "")
        if _pv2:
            if _pv2.get("char_short") is not None:
                v["char_short"] = _pv2["char_short"]
            v["framing_short"] = _pv2["framing_short"]
            v["task"] = ""
            # 【#359f】重组装路径同样：部位特写不写多人站位/轴线/外观串
            d["_part_only"] = bool(_pv2.get("part_only"))
            d["_obj_only"] = True
            v["action"] = ", ".join(x for x in (
                _pv2["prefix"], v.get("action") or "", _pv2["suffix"]) if x)
        else:
            _ov2 = None if _bv2 else _prop_closeup_vars(str(d.get("action") or ""), r.shot_size or "",
                                                        d.get("props") or [], d.get("characters") or [])
            if _ov2:
                v["char_short"] = _ov2["char_short"]
                v["action"] = ", ".join(x for x in (
                    v.get("action") or "", _ov2["suffix"]) if x)
                d["_obj_only"] = True   # 【#294】纯物件特写：不写轴线站位
                d["_obj_scene_strip"] = True
                # 场景槽直接换掉（置空会留空段，换一句"玻璃上什么都没有"更稳）
                v["scene"] = _OBJ_SCENE_EN
                v["scene_short"] = _OBJ_SCENE_EN
        r.image_prompt = render(tpl_ff_shot, v)
        # 【#388-AH】物件特写不写空间：场景串照旧进提示词，模型会把**整间房**画进屏幕里
        # （s24 第一版就是一块"监控画面"，屏幕里是染缸房）。必须在 render 之后摘。
        if d.get("_obj_scene_strip"):
            for _sk in ("scene_short", "scene"):
                _sv = str(v.get(_sk) or "").strip()
                if len(_sv) > 12 and _sv in r.image_prompt:
                    r.image_prompt = r.image_prompt.replace(
                        _sv, _OBJ_SCENE_EN)
        r.image_prompt = _empty_prompt_clean(r.image_prompt, len(d.get("characters") or []))
        # 【#355】与拆解组装同一处口径：纸面文字必须写死
        _pt2 = _paper_text_seg(d.get("props") or [], props_db)
        if _pt2 and "the paper reads" not in r.image_prompt:
            r.image_prompt = f"{r.image_prompt}, {_pt2}"
        # 180 度轴线（#174）：与拆解组装同一处追加，保证「重组装」也能把站位打进去
        _stg_r = _staging_seg(d, _en_of)
        if _stg_r:
            r.image_prompt = f"{r.image_prompt}, {_stg_r}"
        _ct_r = _contact_seg(d, _en_of)
        if _ct_r:
            r.image_prompt = f"{r.image_prompt}, {_ct_r}"
            _hd_r = _hand_seg(d)
            if _hd_r:
                r.image_prompt = f"{r.image_prompt}, {_hd_r}"
        # #325 景别对齐（重组装路径与拆解路径同一处收口）：中景及更紧不许宽景词
        r.image_prompt = director_pass.fit_framing(
            r.image_prompt, r.framing_start or r.shot_size or "",
            n_cast=len(d.get("characters") or []))
        # 【#409】重组装路径同一处收口：举械镜留出兵器（拆解路径同款，缺一处就白改）
        r.image_prompt = director_pass.lift_guard(
            r.image_prompt, r.framing_start or r.shot_size or "",
            str(getattr(r, "subject_action", "") or ""))
        r.image_prompt = director_pass.object_focus_guard(
            r.image_prompt, r.framing_start or r.shot_size or "",
            str(getattr(r, "task", "") or ""),
            n_props=len(_plist or []))
        # 【#357】重组装路径同样过道具尺度守卫（与拆解组装同一口径）
        r.image_prompt = _prop_scale_guard(
            r.image_prompt, r.framing_start or r.shot_size or "",
            len(d.get("characters") or []),
            n_props=len(_plist or []))
        # 【#342】重组装路径同样要过天气持续性守卫（与拆解路径同一判据），
        # 否则「重组装提示词」点一次就把补上的降雨词弄丢。
        r.image_prompt = _weather_guard(
            r.image_prompt, getattr(r, "int_ext", "") or "", _rainy_ep)
        r.image_prompt = _umbrella_guard(
            r.image_prompt, str(getattr(r, "subject_action", "") or ""))
        r.image_prompt = _sky_guard(
            r.image_prompt,
            getattr(r, "scene_name", "") or "", getattr(r, "int_ext", "") or "")
        # 【#334】重组装也必须过手部体检：这条路径不经过 _assemble_shot_prompts，
        # 漏掉就会出现"重建了提示词但畸形手照旧"（首版实测正是如此）。
        from . import prompt_optimizer as _po
        if (d.get("characters") or []) and not _po.has_hand_guard(r.image_prompt or ""):
            r.image_prompt = f"{r.image_prompt}, {_po.hand_guard()}"
        # 【#340】重组装同样要补构图/比例/时代三层约束——这条路径不经过 enforce，
        # 漏掉就出现"提示词重建了但现代工装靴、头顶被裁照旧"（与 #334 手部同一种漏法）。
        # 【#342】时代词只在 `_premodern` 为真时加：现代都市题材（外卖员/便利店）曾被
        # 无条件追加 `period-accurate ancient Chinese wardrobe … no sneakers`，等于让当代角色穿古装布靴。
        _pm = _po._premodern(d)
        _gnd = _po._grounded(d)
        if _gnd:
            # 躺/跪/坐镜里残留的"双脚落地"要就地改写，否则段认领会让守卫跳过它
            r.image_prompt = _po.fix_grounded_stance(r.image_prompt or "")
        _blade = any(re.search(r"剑|刀|sword|blade", str(x), re.I) for x in (d.get("props") or []))
        # 【#388-AF】纯物件/屏幕特写不加人体守卫：`ensure_shot_guards` 会补
        # `anatomically correct hands, five fingers on each hand` —— 这句话落在
        # "画面只有一块手机屏"的镜里，等于点名要画一双手（s25 因此出成"人举着手机"）。
        _g = "" if _NO_PERSON_FRAME_RE.search(r.image_prompt or "") else \
            _po.ensure_shot_guards(r.image_prompt or "", r.shot_size or "",
                                   len(d.get("characters") or []), _blade, premodern=_pm,
                                   grounded=_gnd)
        if _NO_PERSON_FRAME_RE.search(r.image_prompt or ""):
            # 库里已有的旧串还带着人体守卫（上一轮 rebuild 追加的），这里就地摘掉，
            # 否则"不加新的"也救不了存量提示词。
            r.image_prompt = _strip_person_guards(r.image_prompt or "")
        if _g:
            r.image_prompt = f"{r.image_prompt}, {_g}"
        # 【#340】前现代题材的鞋型串帮词（`a foot in a shoe` → 布靴）：enforce 只在
        # 拆解路径跑，这条重组装路径得自己过一遍，否则 s9 出图仍是现代工装靴。
        _wear = _po.fix_era_wear(r.image_prompt or "") if _pm else (r.image_prompt or "")
        if _wear != (r.image_prompt or ""):
            r.image_prompt = _wear
        # 【#351】赤脚收口：林默的设定卡只写"黑色雨衣 + 蓝工装裤"，从来没写鞋，
        # 于是全景镜偶尔画成赤脚（s14 `00009` 就是光脚坐地）。脚在画内的镜补一句
        # 与服装配套的鞋；剧情真需要赤脚（洗澡/受伤/床戏）时不加。
        r.image_prompt = _footwear_fix(r.image_prompt or "", r)
        # 【#342】非人爪收口：无论 char_looks 从哪条路径进来（库里的旧串 / _look_of 新算的），
        # 只要最终提示词里出现 claw，就把"有机骨爪"钉死。P21 s17/s18/s20 连续两轮
        # 被判"多出机械手臂 / 灰色机械手"，全部出在这一处没兜住。
        # 【#347】非人镜无条件先摘人体锚。**不能放在"还没钉爪"的条件里**：
        # s17 上一版已经带 `no robotic arm`，于是整段被跳过，七头身成人留在提示词里
        # （rebuild 三次长度一字不变就是这个原因）。
        if _NONHUMAN_RE.search(r.image_prompt or "") \
                and not _NO_PERSON_FRAME_RE.search(r.image_prompt or ""):
            r.image_prompt = _nonhuman_anchor_fix(r.image_prompt or "")
            if "no robotic arm" not in (r.image_prompt or ""):
                r.image_prompt = (f"{r.image_prompt}, the claws and hands are bare bone and "
                                  "living grey skin, organic growth, no metal, "
                                  "no mechanical joints, no robotic arm, no cybernetic parts")
            # 【#409】非人镜最稳的一类失败是"画风漂成 3D"（P45 ep1 水鬼 s9 重出后仍被判
            # 写实摄影项目里出现 3D）。非人+发光/流体形态特别吃 CG 先验，只能正向钉死
            # "实拍特效"这条路径：实体模型 + 湿表面 + 现场打光。
            if "practical creature effects" not in r.image_prompt:
                r.image_prompt = (f"{r.image_prompt}, practical creature effects built as a "
                                  "physical prop on set, real wet organic surface, "
                                  "photographed under practical set lighting")
        # 【#342】双时刻动作压成单帧一刻（"00:45 变 00:44" 曾出成并排两个数字）
        r.image_prompt = _freeze_moment(r.image_prompt or "")
        # 【#349】接地姿态的比例锚收口：`ensure_shot_guards` 只负责"追加"，
        # 而库里已经躺着上一版追加的 `both feet planted with real weight`——
        # 只改生成函数不改存量串，等于每次 rebuild 都把"双脚落地"留着，
        # 和"滑坐在地"直接对抗（s14 的腿就是这么被拉长的）。
        # 这里就地换成接地版：体重压在接触面、折叠姿态保持真实体长。
        r.image_prompt = _grounded_anchor_fix(r.image_prompt or "", r)
        # 【#429t】把资产库两个"人写的"槽位接进画面：persona 的体态/气场 → `bearing:`，
        # 本镜真出场的道具 usage → `interaction:`。空值什么都不追加（P47 实测逐字不变）。
        if _ac.enabled():
            _bear = _ac.bearings_of(db, project_id, d.get("characters") or [])
            if _bear and _bear.lower() not in (r.image_prompt or "").lower():
                r.image_prompt = f"{r.image_prompt}, {_bear}"
            _use = _ac.usages_of_shot(db, r)
            if _use and _use.lower() not in (r.image_prompt or "").lower():
                r.image_prompt = f"{r.image_prompt}, {_use}"
        # 重组装同样回写每人外观短句（顺序同 characters_json）
        r.char_looks_json = json.dumps(char_looks or [], ensure_ascii=False)
        if len(d.get("characters") or []) == 2:
            _solo2 = []
            for _i, _nm in enumerate(d.get("characters") or []):
                _v2 = dict(v)
                _v2["char_short"] = (_clip_words(char_looks[_i], 30) if _i < len(char_looks)
                                     else _cs_map.get(_nm, ""))
                _v2["layout"] = ", only one person in frame, no other characters"
                _v2["state_short"] = _state_short if _i == 0 else ""
                _v2["light_short"] = re.sub(r"\bas they\b", "as the figure",
                                            str(_v2.get("light_short") or ""))
                if _i > 0:
                    _v2["props_short"] = ""
                _v2["action"] = ", ".join(x for x in (
                    _posture_phrase({_nm: _posture.get(_nm, "")}, [_nm], r.shot_size or ""),
                    _solo_action(_en_of(d, "blocking", d.get("blocking") or ""),
                                 _en_of(d, "action", d.get("action") or ""),
                                 _nm, r.shot_size or "")) if x)
                _solo2.append(render(tpl_ff_shot, _v2))
            r.solo_prompts_json = json.dumps([x for x in _solo2 if len(x) > 20],
                                             ensure_ascii=False)
        v2 = dict(common)
        _fr_end2 = _en_size(r.framing_end or r.shot_size)
        v2.update({"end_action": _bind_subject(
                       _action_short(pick_beat(d["action_beats"], "aftermath")
                                     or _en_of(d, "action", d["action"]),
                                     d.get("characters"), _pn),
                       d.get("characters"), r.framing_end or r.shot_size or "", _pn),
                   "motion": _motion_image_tokens(d.get("motion") or {}),
                   "prev": _clean(d.get("prev_summary", "")),
                   "framing_end": _fr_end2,
                   "composition": _strip_dup_size(
                       _clean(_en_of(d, "composition", r.composition or "")), _fr_end2)})
        r.end_frame_prompt = render(tpl_ef, v2) if r.needs_end_frame else ""
        v3 = dict(common)
        v3.update({
            "action": _bind_subject(_clean(pick_beat(d["action_beats"], "peak")
                                          or _en_of(d, "action", d["action"] or "")),
                                    d.get("characters"), r.shot_size or "", _pn),
            "atmosphere": _clean(_en_of(d, "atmosphere", r.atmosphere or "")),
            "prev": _clean(d.get("prev_summary", "")),
            "framing": _en_size(r.shot_size), "angle": _en_angle(r.camera_angle),
            "light": _clean(apply_grade(_en_of(d, "light", r.light or ""),
                                        (r.light_grade or "") or _proj_grade)),
            "composition": _strip_dup_size(
                _clean(_en_of(d, "composition", r.composition or "")), _en_size(r.shot_size)),
        })
        r.key_frame_prompt = render(tpl_ff, v3)

        cam_seg = _camera_motion_seg(d.get("camera_move") or "", d.get("camera_dir") or "",
                                     d.get("camera_speed") or "",
                                     # #323：① 用执法后的 d 值（r 是旧值，直接读 r 会把
                                     # 刚修好的落幅又写成 "to medium close-up"）
                                     # ② 空镜/道具镜用物件景别词，不写"face fills the frame"
                                     ((d.get("framing_start") or d.get("shot_size") or "")
                                      if d.get("characters")
                                      else (director_pass.en_size_obj(d.get("framing_start") or d.get("shot_size") or "") or "")),
                                     ((d.get("framing_end") or "") if d.get("characters")
                                      else (director_pass.en_size_obj(d.get("framing_end") or "") if d.get("framing_end") else "")),
                                     (d.get("camera_motivation") or ""),   # #323 同上：不吃翻译缓存（历史上翻成过 Chen Mo）
                                     rig=_rig_of_row(r),
                                     move2=(d.get("camera_move2") or ""))  # #429j 组合运镜第二段
        v4 = dict(common)
        vfamily = predict_video_family()
        v4.update({
            "quality": "",   # 同上：视频不喂图像画质尾词（贴图诱导词 + 否定句，H3 cfg=1 无效）
            "lifelike": "",  # 同上：图像质感锁（含否定句）不进 I2V 视频提示词
            "beats": shot_language.second_timeline(
                shot_language.concretize_beats(d["action_beats"], r.duration),
                r.duration),
            "motion_cues": _motion_video_tokens(d.get("motion") or {}),
            "camera": cam_seg,
            "motion_constraints": ", ".join(x for x in (
                (MOTION_STABILITY if vfamily != "minimax_h3" else ""),
                model_tokens(vfamily, "video"),
                action_tokens(_act_level(d), "video"),
                (d.get("motion_ground") or ""),
                shot_language.video_layers({**d, "action_beats": d["action_beats"]}),
                _vfx_tokens(d, "video")) if x),
            "blocking": _clean(_en_of(d, "blocking", r.blocking or "")),
            "character_path": _strip_camera_cue(
                _clean(_en_of(d, "character_path", r.character_path or ""))),
            "focus": r.focus_transition if r.focus_transition != "none" else "",
            "prev": _clean(d.get("prev_summary", "")),
            "continuity": _clean(d.get("continuity_guidance", "")),
            "duration": r.duration,
        })
        r.video_prompt = render(tpl_vd, v4)
        # 转场词注入（方案三，重组装链路）：head=本镜承接上镜，tail=本镜过渡到下镜
        _t_head, _ = _transition_tokens(d.get("transition_in"))
        _nxt = next((x for x in dicts if x["idx"] == d["idx"] + 1), None)
        _, _t_tail = _transition_tokens((_nxt or {}).get("transition_in", ""))
        _t_extra = ", ".join(x for x in (_t_head, _t_tail) if x)
        if _t_extra:
            r.video_prompt = f"{r.video_prompt}, {_t_extra}"
        # 轴线站位也进视频层（与拆解组装同一处追加）
        # 必须放在 clean_video_prompt 之后：clean 里的 blocking 正则非贪婪吃到结尾，
        # 会把追加在末尾的站位段当 blocking 残余一并剥掉（2026-12-09 实测）
        r.video_prompt = clean_video_prompt(r.video_prompt)
        _stg_v2 = _staging_seg(d, _en_of)
        if _stg_v2:
            r.video_prompt = f"{r.video_prompt}, {_stg_v2}"
        if (d.get("light_baseline") or "").strip():
            r.video_prompt = f"{r.video_prompt}, {_light_video_seg()}"
        _ct_v2 = _contact_seg(d, _en_of)
        if _ct_v2:
            r.video_prompt = f"{r.video_prompt}, {_ct_v2}"
        if not (d.get("characters") or []):
            r.video_prompt = director_pass.strip_human_tokens(r.video_prompt)
        _hd_v2 = _hand_seg(d)
        if _hd_v2:
            r.video_prompt = f"{r.video_prompt}, {_hd_v2}"
        # #325 景别对齐（最后一道收口，站位/光影/手性尾段也不许带回宽景词）
        r.video_prompt = director_pass.fit_framing(
            r.video_prompt, r.shot_size or "",
            n_cast=len(d.get("characters") or []))
        # 【#429t】表演口径落在最后：`persona` → `performance: ...`（微表情，别做戏）。
        # 放在 fit_framing 之后，免得被景别收口改写；空 persona 不追加任何东西。
        if _ac.enabled():
            _perf = _ac.personas_of(db, project_id, d.get("characters") or [])
            if _perf and "performance:" not in (r.video_prompt or "").lower():
                r.video_prompt = f"{r.video_prompt}, {_perf}"

        r.action_beats_json = json.dumps(d["action_beats"], ensure_ascii=False)
        r.screen_direction = d.get("screen_direction", "")
        # 轴线也要写回：否则每次重组装都从库里读回空白、重新猜一遍，
        # 前端也看不到「左：陈默 / 右：神秘人」这个已经定下来的结果
        r.axis_left = d.get("axis_left", "")
        r.axis_right = d.get("axis_right", "")
        r.axis_cross = d.get("axis_cross", "")
        # 光影同理：#175 执法可能改写本镜 light（拉回本场基线），不写回就等于下次
        # 重组装又从库里读回跑偏的光位，再改一遍、再翻译一遍
        r.light = d.get("light") or r.light
        r.light_baseline = d.get("light_baseline", "")
        # #323：导演执法改写了运镜弧线与转场（推镜落幅变宽、人→物硬切），
        # 不回写的话前端看到的还是旧运镜，下次重组装又读回旧值再改一遍。
        r.camera_move = d.get("camera_move") or r.camera_move
        r.camera_dir = d.get("camera_dir", "") or ""
        r.camera_speed = d.get("camera_speed") or r.camera_speed
        r.framing_start = d.get("framing_start") or r.framing_start
        r.framing_end = d.get("framing_end", "") or ""
        r.camera_motivation = d.get("camera_motivation", "") or ""
        r.transition_in = d.get("transition_in", "") or ""
        # #323：落地修正会把"走"的姿态改回"站"（动作里已经写明停住），不回写就白改
        if d.get("posture") is not None:
            r.posture_json = json.dumps(d.get("posture") or {}, ensure_ascii=False)
        # #176 接触动力学同理：写回，否则重组装读回空白，等于每跑一次就丢一次接触
        r.contact_kind = d.get("contact_kind", "") or ""
        r.contact = d.get("contact", "") or ""
        r.contact_at = float(d.get("contact_at") or 0) or None
        r.flare = d.get("flare", "") or ""
        r.composition_anchor = d.get("composition_anchor", "")
        r.prev_summary = d.get("prev_summary", "")
        r.next_goal = d.get("next_goal", "")
        r.continuity_guidance = d.get("continuity_guidance", "")
        # 【#329】入口/出口状态落库：分镜页要能一眼看到"上一镜怎么结束、本镜从哪里接"，
        # 光靠提示词里的英文句子在库里看不到。
        r.entry_state = d.get("entry_state", "") or ""
        r.exit_state = d.get("exit_state", "") or ""
        r.entry_state_cn = d.get("entry_state_cn", "") or ""
        r.exit_state_cn = d.get("exit_state_cn", "") or ""
        # 注意：prompt_template_id 已在上方按"单镜自定义 > 默认"写为 tid_x，
        # 此处不得再用 tid_ff 无条件覆盖（否则单镜特殊模板被重组操作抹掉）。
    # 【#342】重组装同样要把重复段清掉（`warm skin, warm skin` 这类）：
    # 出图口有 dedupe 兜底，但库里存脏文本时界面卡与提示词复检都会误报。
    for r in rows:
        r.image_prompt = _dedupe_saved(r.image_prompt or "")
        r.video_prompt = _dedupe_saved(r.video_prompt or "")
        r.end_frame_prompt = _dedupe_saved(r.end_frame_prompt or "")
    db.commit()
    return len(dicts)


# ---------- 5. 候选 → 正式资产提示词组装（供 api.confirm_candidates 调用） ----------

def build_candidate_prompts(preset: str, cands: dict) -> dict:
    """槽位 → base_prompt（代码组装，LLM 不再自由发挥）。"""
    return {
        "characters": [(c, assemble_character_prompt(c, preset,
                                                     c.get("portrait_mode", "sheet")))
                       for c in cands.get("characters", [])],
        "scenes": [(s, assemble_scene_prompt(s, preset, fallback_subject=s.get("name", "")))
                   for s in cands.get("scenes", [])],
        "props": [(p, assemble_prop_prompt(p, preset, fallback_subject=p.get("name", "")))
                  for p in cands.get("props", [])],
    }


SLOT_FIELDS = {
    "character": ("identity", "ethnicity", "appearance", "face", "hair", "clothing", "makeup",
                  "accessories", "expression", "pose", "chibi", "palette"),
    "scene": ("space", "era", "elements", "light", "mood"),
    "prop": ("category", "subject", "purpose", "era", "details", "material", "interaction",
             "text_content"),
}

SLOT_GUIDE = {
    "character": ("按第二章九段式角色公式：identity=性别,年龄段,职业/身份；"
                  "ethnicity=国家/地区形象，必须从固定枚举中按角色背景选一个（有就写，没有则空串）："
                  "chinese/korean/japanese/american/european/african/indian/southeast asian/"
                  "middle eastern/latin/russian，如韩国财阀→korean、印度程序员→indian；"
                  "appearance=身高参照,体型,年龄感"
                  "（要具体，如接近180cm/比同龄人矮半个头）；face=脸型+**骨相**+五官+记忆点："
                  "必须写到 cheekbones(颧骨支撑) / jawline(下颌线) / nose bridge(鼻梁) / 眼型"
                  "（phoenix eye 丹凤 / almond eye 杏眼）/ 唇形，再给 1 个记忆点（痣/疤/耳洞/卧蚕）；"
                  "**只写 oval face, black eyes, straight nose 这种平均脸等于没写**——"
                  "底模只会交一张记不住的路人脸（2026-12-30 用户现场：角色都太普通）；"
                  "hair=发型发色+发丝层次（face-framing strands / loose strands at temples）；"
                  "clothing=按上身-下装-鞋三段描述（基础着装要具体到款式，如风衣/制服/机能服/军靴）；"
                  "makeup=妆造，**不许留空**（清透底妆+眉形+唇色三段即可）；"
                  "accessories=1-2个标志性配件（宁缺勿多，配件是辨识度关键）；expression=常见表情"
                  "（写成五官动作：嘴角微翘/眉头微皱/眼神冷淡，禁止抽象词如帅气/冷酷）；pose=常态姿态（双手插兜/抱臂/"
                  "站姿笔直）；chibi=Q版形象特点；palette=主色+辅助色（如黑金/白蓝）。"
                  "信息聚焦：每个角色保留1-2个核心设计重点；抽象形容词一律转成可视觉化的五官或服饰符号。"
                  "全部用英文短语填写，禁止整句、禁止中文、无信息则空串。"
                  "禁止用 figure/silhouette 等模糊主体词，身份必须写明性别与年龄。"),
    "scene": ("按第二章场景公式：space=空间类型+主要结构与物件；era=时代与风格；"
              "elements=关键陈设元素（前景/中景/远景层次）；light=光源,时段,色调；mood=氛围情绪。英文短语。"),
    "prop": ("按第二章道具公式：category=core/bond/ambient；"
             "subject=物品本体的可画描述——必须写清它**是什么物件**（外形/尺寸/结构/表面标记），"
             "禁止把中文名字原样当 subject（实测「传票」只写名字，画面生成出一口铜钟）；"
             "purpose=剧情功能；era=时代标签；details=形状,纹理,铭刻；material=材质与色彩；"
             "interaction=与角色的交互方式（core/bond 必填）。英文短语，subject/details/material 必填。"
             "text_content=这张纸/这块牌面上**实际印着什么**（中文，仅名单/车票/票证/报告/"
             "牌子类道具填写）：要写出条目本身，如名单→「序号 姓名 座位 备注 + 六行姓名」、"
             "车票→「线路 47 路·夜班 / 日期 / 票价 / 票号」；**禁止填英文代号**"
             "（bus_ticket / system_list 这种），非纸类道具留空串。"
             "纸类铁律：名单/车票/协议/报告一律是**纸**，subject 只能写 paper sheet / "
             "printed paper list / paper ticket 这类纸质描述，"
             "严禁写成 tablet / ipad / phone / screen / display / interface / hud 等电子设备词"
             "（实测写 tablet 会画出满屏乱码的发光平板，整条链路都救不回来）。"
             "正反面铁律（2026-12-09）：一张纸有两个面，**只有正面印着正文**；"
             "背面印什么按剧情定，但**绝不能与正面相同**——名单背面是调度批注+公章、"
             "车票背面是乘车须知、报告背面是复检记录，认不出的纸背面直接留白。"
             "back_content=背面印什么（中文短语；留空串表示背面纯白）。"
             "镜头朝向也归拆解管：写 subject_action 时明确观众看到的是正面还是背面"
             "（背面要写出 turn over / flip the sheet over 之类的动作）。"
             "**剧情需要观众读清纸上的字时，单独出一个正面特写镜**（俯拍或平视正对纸面、"
             "纸占画面 1/3 以上），不要指望中景里那张巴掌大的纸能看清字。"),
}


def link_sub_scenes(items: list, all_names: list | None = None) -> list:
    """把「同一间屋里的分景」绑回母场景（P24 #363）。

    【现场】剧本把一场戏拆成 林默画室 / 画室门口 / 画室中央 / 画室角落 / 画室地面 /
    画室特写，拆解为每个分景各补一套槽位。补全模型不知道它们是**同一间画室**，
    于是「画室地面」被写成 `wet muddy patches, distorted reflections on polished
    concrete` —— 出图成**深夜室外工地**：砖柱、积水倒影、远景小树，和母场景里的
    落地窗画室完全不是一个地方。分镜在同一场戏里来回切，观众直接看出穿帮。

    规则：分景名以某个母场景名的一部分开头（「画室地面」←「林默画室」）时，
    给它的 space 前置室内锚，并把母场景的空间/光线当成硬上下文，
    末尾加一句"室内、不是室外街道"的强约束。

    `items` = [(name, slots), ...]，就地改 slots 并返回同一个列表。
    `all_names` 可显式给出同场的全部场景名（逐个补全时用），缺省取 items 里的名字。
    """
    names = [str(n or "").strip() for n in (all_names or [])] or \
            [str(n or "").strip() for n, _ in items]
    for nm, slots in items:
        if not nm or not isinstance(slots, dict):
            continue
        # 找母场景：另一个以本名前 2~3 字**结尾**的场景名
        # （「画室地面」←「林默画室」；而同为 4 字的「画室中央」不算，它不以「画室」结尾）
        parent = ""
        for other in names:
            if other == nm or len(other) < 2:
                continue
            if other.endswith(nm[:2]) or (len(nm) >= 3 and other.endswith(nm[:3])):
                parent = other
                break
        if not parent:
            continue
        space = str(slots.get("space") or "").strip()
        # 【#399】幂等判据要同时认新旧两种锚句：老行写的是 "same room as"，新行写
        # "same location as"。只认旧句会让重出/重跑把锚句再叠一遍，出图提示词里
        # 出现「同一间屋…same window…interior slice of the same location…」两套说法。
        _low = space.lower()
        if space and ("same room as" in _low or "same location as" in _low):
            continue
        slots["space"] = (f"interior slice of the same location as 「{parent}」, "
                          f"strictly indoors, same architecture and materials, "
                          f"{space}" if space else
                          f"interior slice of the same location as 「{parent}」, strictly indoors")
        el = str(slots.get("elements") or "").strip()
        # 【#399 P31 现场】旧锚句写的是 "same walls, same window, same floor"——
        # 对后山崖洞这种本来没有窗、没有地板的露天岩洞，这句等于命令模型给洞
        # 凿一扇窗、铺一层石砖地板：P31「崖洞深处」因此出成带窗棂/宫灯的殿内。
        # 母场景锚只能承诺"结构、材质、光线连续"，不能替它添加具体构件。
        _add = (f"identical architecture and materials to 「{parent}」, camera is inside "
                f"that location looking at one part of it, continuous space")
        slots["elements"] = (el + "; " + _add) if el and "identical architecture" not in el else (el or _add)
        slots["_parent_scene"] = parent
    return items


# 【#422】资产卡描述摘要的槽位名单。放在模块级是为了能被零 LLM 脚本直接调，
# 也避免"新增槽位只改提示词、忘改卡面"这种再犯一次（#419 就是这么漏的）。
_DESC_SLOT_KEYS = {
    # 槽序同 #419 的 14 张形象卡：身份→身材→肤→六项五官→发型→发冠→服装→饰品→灵光
    "character": ("identity", "appearance", "skin", "face_detail", "hair",
                  "headdress", "clothing", "accessories", "aura"),
    "scene": ("space", "elements", "light", "mood"),
    "prop": ("subject", "details", "material"),
}


def asset_desc_from_slots(etype: str, slots: dict, limit: int = 90) -> str:
    """槽位 → 资产卡上的可读描述摘要（返回空串表示"没东西可写"）。

    【#419 遗留 / #422】确认候选时这张卡只认 identity / appearance / hair /
    clothing / accessories 五项，新拆出来的 skin / face_detail / headdress 写了也
    进不了卡面——用户看到的是"补全没生效"，实际提示词里早就有。
    这里把名单收进 `_DESC_SLOT_KEYS`，并允许 list 值（配饰/道具常是数组）。
    超长从尾部截：描述只是索引，完整槽位在提示词里。
    """
    keys = _DESC_SLOT_KEYS.get(str(etype or ""), ())
    if not isinstance(slots, dict) or not keys:
        return ""
    parts = []
    for k in keys:
        v = slots.get(k)
        if isinstance(v, str):
            if v.strip():
                parts.append(v.strip())
        elif isinstance(v, list) and v:
            j = "，".join(str(x).strip() for x in v if str(x).strip())
            if j:
                parts.append(j)
    if not parts:
        return ""
    return "，".join(parts)[:limit] if limit else "，".join(parts)


def sanitize_asset_slots(etype: str, slots: dict, evidence: str = "") -> dict:
    """槽位的**代码侧兜底清洗**（提示词写了规则，模型照样会违反）。

    2026-12-07 冒烟实测：新项目的「林默」槽位被补成
    `expression: eyes wide with terror, mouth open in shock`、
    `pose: standing rigid, fingers white from gripping object`、
    `accessories: crumpled printed paper in hand`。
    角色设计图是**静态设定稿**，这三段一路带进三视图 → 三视图里全是"举着一张纸、
    满脸惊恐"的立绘，再把 expression 注入分镜，每个镜头的人都在演同一个表情。
    道具同理：`dense black printed legal text / clearly legible` 会直接画出一屏伪字。
    这里按关键词判定并替换成中性/空白描述，不追求改写质量，只求不再污染下游。
    """
    if not isinstance(slots, dict):
        return slots or {}
    out = dict(slots)

    # 【#400 P31 s13/s14 现场】模型把"没有内容"写成 JSON null，落库后成了字符串 "null"，
    # 于是 `_paper_text_seg` 组装出 `the paper reads "null" written in neat handwriting`
    # —— 首帧真的在纸上画了 "null" 五个字母（P31 s14）。空值词在槽位里一律清成空串。
    _NULLISH = {"null", "none", "undefined", "nil", "n/a", "na", "nan", "false", "-"}
    _NULLISH_ZH = {"无", "空", "没有", "暂无", "未知"}
    for _k, _v in list(out.items()):
        if isinstance(_v, str):
            _s = _v.strip()
            if _s.lower() in _NULLISH or _s in _NULLISH_ZH:
                out[_k] = ""
    # 【#400】`a round, ancient bronze mirror ...` 这类"冠词+形容词, 名词"的逗号切法，
    # 被 `_clip_words` 按逗号段截断后只剩 `a round`——首帧提示词里出现"一个圆的"
    # 这种没名词的碎片（P31 s11~s21 全部命中）。把冠词后的逗号并成空格，保住名词。
    for _k in ("subject", "details"):
        _v = out.get(_k)
        if isinstance(_v, str) and _v:
            out[_k] = re.sub(r"^(a|an|the)\s+([A-Za-z][A-Za-z\-]*),\s+", r"\1 \2 ", _v.strip())

    if etype == "character":
        # 【#325 P18 现场】年龄写法归一：剧本写「12 岁哑巴徒弟」，补全模型照 40s 的模子
        # 写成 `female, 12s, apprentice`——底模把 `12s` 当成年复数，三视图出成 20+ 岁
        # 成年女性（150cm / childlike proportions 完全被无视），后面首帧、视频全线年龄错位。
        # 这里只改"未成年"的写法：`12s` → `12-year-old child`，并补一条比例锚；
        # 成年人的 `40s` 保持原样（它本来就是"四十来岁"的正确写法）。
        _ident = str(out.get("identity") or "")

        def _age_rep(m):
            n = int(m.group(1))
            return f"{n}-year-old child" if n < 18 else m.group(0)

        if _ident:
            out["identity"] = re.sub(r"\b(\d{1,2})\s*s\b", _age_rep, _ident)
        _blob = " ".join(str(out.get(k) or "") for k in ("identity", "appearance", "face"))
        _ages = [int(m.group(1)) for m in re.finditer(r"\b(\d{1,2})[-\s]*(?:s\b|岁|years?[- ]old\b)", _blob)]
        _ages = [a for a in _ages if 3 <= a <= 99]
        _age = min(_ages) if _ages else 0
        if _age and _age < 18:
            _app = str(out.get("appearance") or "")
            if "child" not in _app.lower():
                out["appearance"] = ", ".join(x for x in (
                    _app, "child body proportions, narrow shoulders, roughly six heads tall") if x)
        emo = ("terror", "terrified", "panic", "shock", "screaming", "scream", "cry",
               "tear", "rage", "furious", "angry", "fear", "shaking", "trembl",
               "wide-eyed", "eyes wide", "horror", "grief", "despair")
        act = ("gripping", "grip", "holding", "hold ", "clutch", "white knuckle",
               "hunch", "running", "crouch", "lying", "sitting", "kneel", "reach",
               "clench", "stride", "drive", "hand ", "in hand")
        for k, fb in (("expression", "calm neutral expression, relaxed brows, steady gaze"),
                      ("pose", "natural standing pose, arms relaxed at side"),
                      ("chibi", "simplified cute proportions, calm neutral face")):
            v = (out.get(k) or "").lower()
            if v and any(w in v for w in emo + act):
                out[k] = fb
        # face 里的"非人化"描述：实测「乘客」被补成
        # `pale skin, deadly calm eyes, no visible mouth features`，出图是**全白眼、
        # 几乎没有嘴**的脸，三视图/特写/8 表情全是这一张怪脸，后续分镜也没法用。
        # 这类词只保留"正常五官"，去掉否定式描述。
        fv = out.get("face") or ""
        if fv:
            segs = []
            for s in fv.split(","):
                t = s.strip()
                low = t.lower()
                if not t:
                    continue
                if any(w in low for w in ("no visible", "featureless", "faceless",
                                          "no mouth", "no eyes", "no eyebrows",
                                          "no facial", "eyeless", "mouthless")):
                    continue
                t = t.replace("deadly calm", "calm steady").replace("lifeless", "calm")
                segs.append(t)
            if segs:
                out["face"] = ", ".join(segs)
        acc = out.get("accessories") or ""
        if acc:
            segs = [s.strip() for s in acc.split(",") if s.strip()
                    and not any(w in s.lower() for w in (" in hand", "holding", "gripping",
                                                         "clutch", "grip", "hand-held"))]
            # 【#363 P24 现场】补全模型爱给角色"送"配饰：林默（刑侦画像师）被加了
            # `silver pocket watch chain around neck`、陈野被加了 `silver chain necklace`、
            # 警察 B 被加了 `tactical watch` —— 剧本里一个字都没提。这些词一旦进
            # base_prompt，就会在**每一张**三视图、首帧、视频里出现，等于给全片换造型，
            # 而且和"孤僻、冷硬"的人物气质打架。
            # 判据：配饰的词根在 evidence（人物描述 + 全剧剧本）里出现过才留；
            # 没给 evidence 时保持旧行为（不动），避免误删用户手写的配饰。
            _ev = str(evidence or "").strip()
            if segs and _ev:
                _ACC_GROUP = {
                    "necklace": ("necklace", "chain", "pendant", "locket", "choker",
                                 "项链", "挂坠", "项圈"),
                    "watch": ("watch", "wristwatch", "timepiece", "表", "手表"),
                    "ring": ("ring", "band on finger", "戒指", "指环"),
                    "earring": ("earring", "earrings", "耳环", "耳钉"),
                    "bracelet": ("bracelet", "bangle", "手链", "手镯"),
                    "glasses": ("glasses", "spectacles", "eyewear", "眼镜", "墨镜"),
                    "earphone": ("earphone", "earbuds", "headphone", "headset",
                                 "耳机", "耳麦"),
                    "brooch": ("brooch", "胸针"),
                    "scarf": ("scarf", "muffler", "围巾"),
                }
                _keep = []
                for s in segs:
                    low = s.lower()
                    grp = next((g for g, ws in _ACC_GROUP.items()
                                if any(w in low for w in ws)), "")
                    if grp and not any(w in _ev.lower() for w in _ACC_GROUP[grp]
                                       if len(w) > 1):
                        continue        # 剧本里没有 → 这是模型自己加的
                    _keep.append(s)
                segs = _keep
            if segs:
                out["accessories"] = ", ".join(segs)
            else:
                out.pop("accessories", None)
    elif etype == "prop":
        # 用正则而不是固定短语：实测模型写成 "dense black printed legal text"、
        # "clearly legible rows"、"small handwritten annotations" 等各种变体，
        # 固定短语表永远漏。凡是「可读字符」的语义都清掉。
        import re as _re
        bad_re = _re.compile(r"(legibl|readabl|handwrit|typograph|lettering|"
                             r"printed|dense\s+type|readable\s+letters)", _re.I)
        # (b) 2026-12-07 冒烟实测：对讲机 subject 里带 "held in a trembling grip by a
        # pale hand"，道具板上主视角/多视角/材质三格**每格都有一只假手**（五指僵硬、
        # 皮肤惨白）。道具设计图画的是"物件本身"，手属于分镜里的持物状态，放进设定板
        # 既难看也没法当参考图用。凡是「被谁握着」的从句一律清掉。
        hand_re = _re.compile(r"\b(held|holding|holds|gripped|gripping|grasped|"
                              r"clutched|clutching|in\s+(a\s+|the\s+)?(pale\s+)?(hand|hands|"
                              r"grip|palm)|by\s+a\s+(pale\s+)?hand)\b", _re.I)
        # (c) 屏幕读数：对讲机 details 写了「绿滚动数字」，模型在 LCD 上写出 `[-3306`
        # 这种伪字——屏幕上只要出现数字就一定糊，且这是零伪字硬约束。屏幕一律压成
        # 熄灭/无读数。
        scr_re = _re.compile(r"(digit|number|numbers|readout|countdown|rolling\s+\d|"
                             r"数显|数字|读数|倒计时|秒数|计时)", _re.I)
        # (d) 纸类道具被写成电子设备：实测「乘客名单」subject 是
        # `handheld tablet with glitching interface`，资产板和首帧都成了发光平板，
        # 后面"纸上贴中文"整条链路全部落空（检测不到白纸）。有 text_content
        # （纸/牌面类）或 subject 带纸类词时，设备词一律改回纸质描述。
        _subj0 = str(out.get("subject") or "")
        _paperish = bool(str(out.get("text_content") or "").strip()) or bool(
            _re.search(r"paper|sheet|card|ticket|receipt|report|document|form|notice|"
                       r"list|roster|memo|纸|单|票|券|协议|报告|名单", _subj0, _re.I))
        if _paperish and _subj0:
            _dev_re = _re.compile(r"\b(?:tablet|ipad|touchscreen|touch screen|smartphone|"
                                  r"phone screen|display panel|led panel|lcd panel)\b", _re.I)
            if _dev_re.search(_subj0):
                _fixed = _dev_re.sub("paper sheet", _subj0)
                _fixed = _re.sub(r"\s*with\s+(?:a\s+|an\s+|the\s+)?"
                                 r"(?:glitching|glowing|scrolling|digital|flickering)?\s*"
                                 r"interface\b", "", _fixed, flags=_re.I)
                out["subject"] = _re.sub(r"\s{2,}", " ", _fixed).strip(" ,")
        for k in ("subject", "details", "material"):
            orig = out.get(k) or ""
            if not orig:
                continue
            # 幂等性：本函数会往槽位里追加固定短语（no readable letters / display panel
            # is dark 等），这些短语本身含 digit / readable，二次清洗会命中自己的输出，
            # 越洗越长（实测跑两遍就出现两段 "the display panel is dark..."）。做法：
            # 判断前先把**自己注入的每个短语**逐条剥掉，剥之前记下原本有没有，末尾再补回。
            had_letters = "no readable letters" in orig.lower()
            had_fibre = "faint fibre texture" in orig.lower()
            had_screen = "the display panel is dark" in orig.lower()
            v = orig
            for _p in ("unmarked surface", "faint fibre texture", "no readable letters",
                       "the display panel is dark and unlit", "no digits", "no numbers",
                       "no readout"):
                v = _re.sub(r"(^|\,)\s*" + _re.escape(_p) + r"\s*(?=,|$)", r"\1", v,
                            flags=_re.I)
            v = _re.sub(r"\s{2,}", " ", v)
            v = _re.sub(r"(,\s*){2,}", ", ", v).strip(" ,")
            if not v:
                continue
            if k == "subject":
                if bad_re.search(v) or hand_re.search(v):
                    # 主体词不能整句丢掉（那是"这件东西是什么"），只砍掉"写着字/被握着"
                    # 的从句："a folded A4 paper with dense printed text" → "a folded A4 paper"
                    head = _re.split(r"\bwith\b|\bcontaining\b|\bcovered in\b|,",
                                     v)[0].strip()
                    if bad_re.search(v):
                        head += ", unmarked surface, no readable letters"
                    out[k] = head
                continue
            keep = [s.strip() for s in v.split(",") if s.strip()
                    and not bad_re.search(s) and not hand_re.search(s) and not scr_re.search(s)]
            seen, dedup = set(), []
            for s in keep:
                if s.lower() not in seen:
                    seen.add(s.lower())
                    dedup.append(s)
            keep = dedup
            if (bad_re.search(v) or had_letters) and not any("letter" in s.lower() for s in keep):
                paperlike = _re.search(r"paper|sheet|card|document|page|ticket|photo|"
                                       r"note|label|book|纸|券|票|页", (v + " " +
                                       str(out.get("subject") or "")), _re.I)
                keep.append("faint fibre texture, no readable letters" if paperlike
                            else "no readable letters")
            elif had_fibre and not any("faint fibre texture" in s.lower() for s in keep):
                keep.append("faint fibre texture")
            if scr_re.search(v) or had_screen:
                keep.append("the display panel is dark and unlit, no digits, no numbers, "
                            "no readout")
            if keep:
                out[k] = ", ".join(keep)
    # 【2026-12-30 用户现场】「生成的角色都太普通了，不符合人类审美」。
    # 槽位清洗是**所有角色槽位唯一的收口**（拆解确认、槽位重铸、资产补全都过这里），
    # 所以短剧角色原型库（cast_templates）并进来的位置就在这里：
    # 只补空槽、只升级"没有骨相词"的平均脸，已有的具体设定一律不覆盖。
    if etype == "character":
        try:
            from .cast_templates import harmonize as _ct_harmonize
            out, _ct_key = _ct_harmonize(out, str(evidence or ""))
            if _ct_key:
                print(f"[cast_tpl] 命中角色原型：{_ct_key}", flush=True)
        except Exception as _e:
            print(f"[cast_tpl] 原型合并失败：{_e}", flush=True)
    return out


def _strip_unspecified(slots: dict) -> dict:
    """清掉 LLM 的占位词段（"unspecified bottom" / "none" / "n/a"）。

    实测：重铸时 LLM 对未知信息会填 "color unspecified, style unspecified"，
    原样进提示词既稀释权重又教坏底模。按逗号分段剔除，保留有效段。
    """
    out = {}
    for k, v in slots.items():
        if not isinstance(v, str):
            out[k] = v
            continue
        segs = [s.strip() for s in v.split(",")
                if s.strip() and "unspecified" not in s.lower()
                and s.lower() not in ("none", "n/a", "not specified", "unknown")]
        if segs:
            out[k] = ", ".join(segs)
    return out


_NONHUMAN_FORMS = (
    # (剧本里的形态词, 给补全模型的形态判词) —— 按"先具体后泛化"排列
    ("黑蛇", "非人：黑蛇妖本体（长条形蛇身、无四肢、缠着金线）"),
    ("蛇妖", "非人：蛇形妖物本体（长条蛇身、无四肢）"),
    # 只写"鳞片/毒牙/吐信"也足以判定不是人（P23 新剧本：墨瞳从虎妖腹中爬出、鳞片泛幽光）
    ("鳞片", "非人：带鳞妖物（蛇/蛟一类长身躯体，无四肢，绝不是人形）"),
    ("毒牙", "非人：妖兽本体（有獠牙/毒牙，按剧本物种设计，不是人形）"),
    ("吐信", "非人：蛇形（吞吐蛇信，无四肢）"),
    ("蛇身", "非人：蛇形躯体（无四肢）"),
    ("蛟", "非人：蛟形妖物（长身、鳞甲、独角）"),
    ("虎妖", "非人：虎形妖兽本体（四足兽形）"),
    ("狼妖", "非人：狼形妖兽本体（四足兽形）"),
    ("狐妖", "非人：狐形妖兽本体（或狐耳狐尾的人形半妖，剧本写明化人才可人形）"),
    ("妖身", "非人：妖物本体（按剧本写明的物种设计，不是人类）"),
    ("兽形", "非人：妖兽四足形态"),
    ("灵体", "非人：半透灵体（无实体阴影、边缘虚化）"),
    ("虚影", "非人：虚影/残像（半透、无实体）"),
    ("残魂", "非人：残魂形态（半透、边缘消散）"),
    ("鬼影", "非人：鬼影（半透、无脚）"),
    ("骷髅", "非人：骷髅骨架"),
    ("傀儡", "非人：傀儡/木偶（关节可见）"),
    ("器灵", "非人：器灵（从器物里浮出的灵光人形，仍非肉身）"),
)


_NONHUMAN_EN = {
    # 全部写**肯定式**：否定词（no limbs / not humanoid / no clothing）在正向提示词里
    # 反而把 limbs、humanoid、clothing 这些 token 喂给模型（P23 s2/s4 实测被套上白袍）。
    "黑蛇": "black serpent demon, long scaled body coiling on the ground, forked tongue",
    "蛇妖": "serpent demon, long scaled body, scales from throat to tail tip",
    "蛇身": "serpentine body, long scaled torso and tail",
    "鳞片": "scaled serpent demon, iridescent black scales over the whole body, long tail",
    "毒牙": "fanged serpent demon, scaled body with a long tail, clawed hands",
    "吐信": "serpent demon, forked tongue flicking, long scaled body",
    "蛟": "jiaolong water dragon, long scaled body, horns, clawed limbs",
    "虎妖": "tiger demon, striped fur, four-legged beast body, heavy paws",
    "狼妖": "wolf demon, grey fur, four-legged beast body",
    "狐妖": "fox demon, fox ears, bushy tail, fine fur",
    "妖身": "demon beast body, fur and scales, beast anatomy",
    "兽形": "beast form, four-legged body, claws and fur",
    "灵体": "translucent spirit entity, faint glow, soft edges",
    "虚影": "ghostly afterimage, semi-transparent body",
    "残魂": "residual soul wisp, semi-transparent drifting form",
    "鬼影": "ghost shadow, semi-transparent, hovering above the ground",
    "骷髅": "skeleton, bare bones, empty ribcage",
    "傀儡": "puppet, wooden joints, painted face",
    "器灵": "artifact spirit, luminous humanoid silhouette made of light",
}
_HUMAN_WORDS = ("succubus", "spirit", "female", "male", "human", "girl", "woman", "boy",
                "man", "lady", "魅魔", "少女", "女性", "男性", "精怪", "cm")


def _nonhuman_kw(name: str, excerpt: str) -> str:
    """返回命中的非人形态词（判定口径见 `_nonhuman_form_hint`）。"""
    seg = (excerpt or "").strip()
    nm = (name or "").strip()
    if not seg or not nm:
        return ""
    for line in seg.splitlines():
        for clause in re.split(r"[，,、；;。！？!?]", line):
            if nm not in clause:
                continue
            for kw, _verdict in _NONHUMAN_FORMS:
                pos = clause.find(kw)
                while pos >= 0:
                    if clause[max(0, pos - 1):pos] in "从被向朝对给把将替和与于往":
                        pos = clause.find(kw, pos + 1)
                        continue
                    return kw
    return ""


def _nonhuman_slots_fix(slots: dict, name: str, excerpt: str) -> dict:
    """非人形态的确定性收口（本地 4B 怎么劝都不肯丢掉 "succubus spirit"）。

    P23 实测：形态硬约束写进提示词、小句判定也正确，但模型 identity 仍回
    "succubus spirit / scaled form" —— 拿着 succubus 这个词去出图，出来必然是魅魔女人。
    既然剧本已经定性（蛇/兽/灵体），这里直接按判定把人类词从 identity/appearance/face
    里剃掉，并把物种锚词放到最前面；pose 用人形站姿也换成该物种的姿态。
    只有脚本明写非人才会走到这里，不会误伤人形角色。
    """
    kw = _nonhuman_kw(name, excerpt)
    if not kw:
        return slots
    en = _NONHUMAN_EN.get(kw, "non-human creature, non-humanoid body")
    out = dict(slots or {})
    for k in ("identity", "appearance", "face", "hair"):
        v = str(out.get(k) or "").strip()
        if not v:
            continue
        parts = [p.strip() for p in re.split(r"[/,;]", v) if p.strip()]
        kept = [p for p in parts
                if not any(w.lower() in p.lower() for w in _HUMAN_WORDS)]
        out[k] = ", ".join(kept)[:160]
    out["identity"] = (en + ("; " + out["identity"] if out.get("identity") else ""))[:160]
    pose = str(out.get("pose") or "")
    if any(w in pose.lower() for w in ("standing straight", "arms relaxed", "站")):
        out["pose"] = "coiled, body resting on the ground" if kw in (
            "黑蛇", "蛇妖", "蛇身", "鳞片", "吐信", "蛟") else "standing on four legs"
    cloth = str(out.get("clothing") or "")
    if cloth and not any(w in cloth.lower() for w in ("scale", "chain", "金线", "鳞")):
        out.pop("clothing", None)
    # 【#359h】"no human clothing / no legs or footwear" 这类**否定句式**进正向提示词
    # 等于把 clothing/footwear/robe 这些词亲手喂给模型：P23 s2/s4 的蛇妖被套上
    # 白袍/蓝灰长裙，就是这两句的功劳。非人形态的衣着槽只允许**肯定式**描述。
    _neg = re.compile(r"no (human )?(clothing|clothes|garment|footwear|legs|shoes?)"
                      r"|nothing worn|bare(?! )", re.I)
    cloth = str(out.get("clothing") or "")
    if (not cloth) or _neg.search(cloth):
        out["clothing"] = ("bare scaled body, iridescent dark scales covering chest, "
                           "arms and tail")
    # 【#359g P23 s1/s2 现场】非人角色被"人形化"修好后冒出一个新病：**性别跨镜漂移**。
    # 剧本里墨瞳一次都没被叫"她/女"，`_HUMAN_WORDS` 又会把 female/male 从 identity 剃掉，
    # 于是模型每镜自己挑——s1 出女形、s2 出男形，同一集里同一个角色换了个性别。
    # 站位 tag 也跟着只有 "fanged serpent"，连性别的线索都不剩。
    # 口径：形态可以做非人，性别必须**恒定**。剧本没写性别时取资产板已确立的默认（女形），
    # 剧本明写雌/母/女 或 雄/公 时以剧本为准。这条锚放在剥离之后加，绕开 _HUMAN_WORDS。
    _seg = excerpt or ""
    _sex = "male" if re.search(r"雄|公蛇|公妖|雄性", _seg) else "female"
    _id = re.sub(r"^(female|male)\s+", "", str(out.get("identity") or ""))
    out["identity"] = f"{_sex} {_id}"[:160]
    return out


def _nonhuman_form_hint(name: str, excerpt: str, others=()) -> str:
    """剧本明写"非人形态"时给补全模型的硬约束（#359 冒烟 P23 现场）。

    P23 里墨瞳在剧本是「盘踞在他肩头，黑蛇妖身缠金线，双眼泛着幽绿寒光」，
    补全却把她写成 human/succubus spirit + translucent white silk robe + 高跟凉鞋——
    一条盘在肩上的蛇被画成了站在地上的性感女人。剧本的动作（盘肩、毒牙咬虎妖）
    在新形态下根本演不出来，角色卡再漂亮也是废的。
    线索就在剧本原文里，不该指望小模型自己抓到，所以这里做零 LLM 的关键词判定。

    【#359b】判定窗口必须是"名字所在的那一小句"，不能是整行：P23 第二版剧本里
    「利爪抓向林尘，却被墨瞳毒牙瞬间封住」这一行同时出现林尘和墨瞳的蛇妖线索，
    整行匹配把**林尘也判成了带鳞妖物**，于是 LLM 给的槽位整个人形字段全崩
    （clothing 直接不填），鞋子兜底也被跳过。第一版改成"名字后 24 字窗口"仍然中招，
    因为「墨瞳凑近林尘手腕，吐信轻咬」里的"吐信"就在林尘后面。
    最终口径：按标点切成小句，只有**同一小句里同时出现名字和形态词**才算。
    """
    seg = (excerpt or "").strip()
    nm = (name or "").strip()
    if not seg or not nm:
        return ""
    for line in seg.splitlines():
        for clause in re.split(r"[，,、；;。！？!?]", line):
            if nm not in clause:
                continue
            for kw, verdict in _NONHUMAN_FORMS:
                pos = clause.find(kw)
                while pos >= 0:
                    # 形态词在介词后面 = 它是"宾语/来源"，不是这个角色的本体：
                    # 「墨瞳从虎妖腹中爬出」里的虎妖是宿主，不是墨瞳的形态。
                    _prev = clause[max(0, pos - 1):pos]
                    if _prev in "从被向朝对给把将替和与于往":
                        pos = clause.find(kw, pos + 1)
                        continue
                    return (
                        f"【形态硬约束】剧本原文写的是「{clause.strip()[:24]}」→ 这个角色是{verdict}。"
                        f"identity 必须写清该形态与体型比例（如 species / body length / 是否有四肢），"
                        "**identity 里不许出现人类设定词**（human / female / male / 女性 / 少女 / "
                        "身高 xx cm / succubus / 魅魔 之类），也不许写 'spirit / 精怪' 这种退路词；"
                        "clothing 只在它真的穿戴时才写（蛇身可写缠在身上的金线、鳞片纹样，"
                        "**不许写人形衣物与鞋**），appearance 写该形态的真实质感；"
                        "pose 写该形态自己的姿态（coiled / slithering / hovering），"
                        "**禁止写 standing straight / arms relaxed at sides 这类人形站姿**"
                        "（都写「无四肢」了还让它「双臂垂放」是最典型的自相矛盾）；"
                        "**禁止改成人形美女/美男，也禁止给非人形态配人类服装和鞋子**。")
    return ""


def _entity_script_excerpt(db, project_id: int, name: str, max_lines: int = 30) -> str:
    """从项目已写剧本正文中抽取实体出场的动作行/对白行（槽位重铸的上下文兜底）。

    只扫 script_text 非空的分集（拆解发现的实体必然在已写剧本里出现过）；
    每行截断 160 字符，最多 max_lines 行，避免长剧本撑爆本地小模型上下文。
    """
    from ..db import Episode
    name = (name or "").strip()
    if not name:
        return ""
    episodes = db.scalars(select(Episode)
                          .where(Episode.project_id == project_id)
                          .order_by(Episode.idx)).all()
    lines: list[str] = []
    for ep in episodes:
        text = ep.script_text or ""
        if not text or name not in text:
            continue
        for line in text.splitlines():
            line = line.strip()
            if line and name in line:
                lines.append(line[:160])
                if len(lines) >= max_lines:
                    return "\n".join(lines)
    return "\n".join(lines)


_ERA_MODERN_WORDS = ("modern", "city", "urban", "apartment", "office", "school", "hospital",
                     "street", "subway", "convenience", "smartphone", "car", "internet",
                     "campus", "neon", "factory", "dormitory")
_ERA_PERIOD_WORDS = ("ancient", "imperial", "dynasty", "sect", "palace", "temple", "jianghu",
                     "martial", "immortal", "cultivation", "medieval", "warrior", "wuxia")
# 现代族题材的硬禁清单：只写"现代"不够，模型会把「伞」升级成「油纸伞」。
_ERA_MODERN_BAN = ("oil-paper umbrella", "paper umbrella", "brass ribs", "bronze vessel",
                   "bamboo slip", "paper lantern", "hanfu", "ancient costume", "silk robe",
                   "cloth boots", "puttees", "horse-drawn", "oil lamp", "wooden hairpin",
                   "油纸伞", "铜器", "竹简", "灯笼", "汉服", "古装")


def _era_family(genre_key: str) -> str:
    """项目年代族：modern / period / any（统一走 style_vocab.era_family）。"""
    from ..style_vocab import era_family as _ef
    return _ef(genre_key)


def _era_world_ctx(genre_key: str, genre_label: str, preset_label: str) -> str:
    """槽位重铸的世界观上下文：年代约束**双向**。"""
    fam = _era_family(genre_key)
    head = f"项目题材：{genre_label or '未指定'}；画风：{preset_label}\n"
    if fam == "modern":
        return (head + "年代族：现代现实（当代都市）。所有年代/世界观字段必须是当下真实世界的器物——"
                "手机、电动车、便利店、白炽灯/霓虹灯、现代服装与现代鞋靴、现代建筑材料。"
                "**严禁**出现任何古装或前现代器物：" + "、".join(_ERA_MODERN_BAN[:12]) + "；"
                "「伞」只能写 modern folding umbrella / black nylon umbrella with metal shaft，"
                "不得写 oil-paper；金属件写 stainless steel / aluminum，不得写 brass / bronze。\n")
    if fam == "period":
        return (head + "年代族：前现代（古装/玄幻/民国等）。所有年代/世界观字段必须与题材一致："
                "玄幻/仙侠/古装题材不得写出现代都市、现代器物（手机/汽车/霓虹/电灯）或当代服装。\n")
    return (head + "所有年代/世界观字段必须与上面的题材画风一致：玄幻/仙侠/古装题材不得写出现代都市、"
            "现代器物或当代服装；现代都市题材不得写油纸伞/铜器/古装等前现代器物。\n")


async def rebuild_slots(db, task, params: dict):
    """旧资产槽位重铸：从「名称+描述」按方法论模板反推结构化槽位（本地 LLM）。"""
    from ..db import Character, Scene, Prop, Project
    from ..scheduler.queue import update_progress

    etype = params["entity_type"]
    table = {"character": Character, "scene": Scene, "prop": Prop}[etype]
    row = db.get(table, params["entity_id"])
    if not row:
        raise RuntimeError("实体不存在")
    project = db.get(Project, row.project_id)
    preset = project.style_preset if project else "anime_2d"

    fields = SLOT_FIELDS[etype]
    schema = ",\n".join(f'    "{f}": "英文短语（无信息填空串）"' for f in fields)
    system = ("你是影视美术指导，负责把一句资产描述拆成结构化设计槽位。"
              "只输出 JSON，键为 slots，值是英文字段；不得编造描述里没有的关键设定。")
    # 【#339】把项目题材/画风喂给槽位重铸。不给上下文时 LLM 会按通用先验猜：
    # P20 玄幻仙侠的「断剑」被写成 "现代都市配历史文物"，道具板信息栏直接标错年代。
    from ..style_vocab import GENRE_VOCAB
    from ..style_presets import STYLE_PRESETS as _SP
    _genre_key = (getattr(project, "genre", "") or "") if project else ""
    _genre_label = (GENRE_VOCAB.get(_genre_key) or {}).get("label", "") if _genre_key else ""
    _preset_label = (_SP.get(preset) or {}).get("label", preset)
    # 【#342】年代守卫必须是**双向**的。原来只写了「玄幻/仙侠不得写现代」，
    # 于是反向闸门完全敞开：P21（奇幻脑洞·现代都市）的「雨伞」被写成
    # "classic black oil-paper umbrella … brass ribs"（油纸伞+铜伞骨），
    # 现代外卖员撑一把古装伞。这里按题材 setting 判年代族，两个方向都给硬约束。
    world_ctx = _era_world_ctx(_genre_key, _genre_label, _preset_label)
    prompt = (f"{world_ctx}资产类型：{etype}\n名称：{params['name']}\n描述：{params['description']}\n\n"
              f"填写规则：{SLOT_GUIDE[etype]}\n"
              f"额外要求：{_PREFILL_RULES.get(etype, '')}\n\n"
              f"输出 JSON：\n{{\n  \"slots\": {{\n{schema}\n  }}\n}}")
    if etype == "character":
        # 【2026-12-30】原型库提示：把"别写平均脸、要写骨相"这条硬要求随任务带进去，
        # 否则 4B 本地模型永远回 `oval face, black eyes, straight nose`。
        try:
            from .cast_templates import guide_line as _ct_guide
            prompt += f"\n{_ct_guide()}\n"
        except Exception:
            pass

    # 【槽位重铸增强】描述是占位文案（拆解自动发现的候选）时，自动从项目剧本正文
    # 抽取该实体出场的动作行/对白行作为上下文喂给 LLM——否则占位描述反推不出
    # 任何有效槽位，角色 base_prompt 仍为空 → 渲染守卫拦截，用户卡死。
    desc = (params.get("description") or "").strip()
    if not desc or "拆解自动发现" in desc or "需补全槽位" in desc:
        excerpt = _entity_script_excerpt(db, row.project_id, params["name"])
        if excerpt:
            prompt = (f"{world_ctx}资产类型：{etype}\n名称：{params['name']}\n"
                      f"（描述缺失/占位，以下为剧本正文中该实体出场的片段，从中提取外观与设定信息）\n"
                      f"剧本片段：\n{excerpt}\n\n"
                      f"填写规则：{SLOT_GUIDE[etype]}\n\n"
                      f"输出 JSON：\n{{\n  \"slots\": {{\n{schema}\n  }}\n}}")
    else:
        # 【#342】非占位描述也要喂剧本片段。P21 ep9 的「怪物」描述只写了
        # "便利店门外的灰人本体，动作迟缓"，LLM 于是按名字通用先验画成一个
        # 獠牙肌肉野人（皮背心+破洞牛仔裤）；而剧本原文是"灰人炸裂成碎片、
        # 在空中重组、更高大狰狞、面目全非、面部完全对称、利爪"。
        # 造型归剧本不归名字——有出场片段就必须给 LLM 看。
        excerpt = _entity_script_excerpt(db, row.project_id, params["name"])
        if excerpt:
            prompt = (f"{world_ctx}资产类型：{etype}\n名称：{params['name']}\n"
                      f"描述：{params['description']}\n"
                      f"（以下为剧本中该实体出场的原文片段，造型/材质/体量以剧本为准，"
                      f"不要按名字的通用印象发挥）\n剧本片段：\n{excerpt}\n\n"
                      f"填写规则：{SLOT_GUIDE[etype]}\n"
                      f"额外要求：{_PREFILL_RULES.get(etype, '')}\n\n"
                      f"输出 JSON：\n{{\n  \"slots\": {{\n{schema}\n  }}\n}}")

    update_progress(db, task, 0.1, "调用本地 LLM 反推槽位")
    # 【#359】形态硬约束也必须进重铸通道：prefill 里加了、重铸里没加，
    # 于是"墨瞳＝黑蛇妖"在确认时被纠正、一按重铸又变回 succubus 人形美女。
    if etype == "character":
        _others = [str(r.name or "") for r in db.query(Character)
                   .filter(Character.project_id == row.project_id).all()]
        _hint = _nonhuman_form_hint(params["name"],
                                    _entity_script_excerpt(db, row.project_id, params["name"]),
                                    others=_others)
        if _hint:
            prompt += f"\n{_hint}\n"
    data = await _chat_json(prompt, system)
    slots = data.get("slots") or {}
    slots = {k: _clean(v) for k, v in slots.items() if k in fields and v}
    slots = _strip_unspecified(slots)
    if etype == "character" and slots.get("clothing"):
        # 赤脚收口（见 _slot_footwear_fix）：非人形态不进这里（蛇身没有鞋）
        if not _hint:
            slots["clothing"] = _slot_footwear_fix(
                slots["clothing"], period=_era_family(_genre_key) != "modern",
                excerpt=_entity_script_excerpt(db, row.project_id, params["name"]))
    if etype == "character":
        slots = _nonhuman_slots_fix(slots, params["name"],
                                    _entity_script_excerpt(db, row.project_id, params["name"]))
        # 【2026-12-30】短剧角色原型库：反推出来的槽位往往还是"平均脸"
        # （oval face, black eyes），这里按名字/描述命中一个原型，只补空、只升级空洞。
        try:
            from .cast_templates import harmonize as _ct_harmonize, guide_line as _ct_guide
            _ct_text = f"{params['name']} {params.get('description') or ''}"
            slots, _ct_key = _ct_harmonize(slots, _ct_text)
            if _ct_key:
                update_progress(db, task, 0.75, f"按角色原型「{_ct_key}」补骨相与妆造")
            else:
                print(f"[cast_tpl] 未命中原型（{params['name']}），仅按骨相规则清洗", flush=True)
            slots = sanitize_asset_slots("character", slots, evidence=_ct_text)
        except Exception as _e:
            print(f"[cast_tpl] 重铸期原型合并失败：{_e}", flush=True)

    row.prompt_json = json.dumps(slots, ensure_ascii=False)
    lifelike = bool(project.lifelike) if project else True
    lfull = bool(getattr(project, "lifelike_full", 0)) if project else False
    from ..style_presets import assemble_character_design_prompt
    if etype == "character":
        # 【硬性要求】角色资产必须三视图：重建槽位时归一 portrait_mode 并按 sheet 重组
        row.portrait_mode = "sheet"
        # 用「人物设计图」短版组装（与 confirm_candidates 同一条通道）：
        # 九段式长串会超过 SDXL 的 77-token 块被切块池化，版式词与服装词全被稀释（#91 实测）
        row.base_prompt = assemble_character_design_prompt(slots, preset, lifelike,
                                                          fallback_subject=row.name)
    elif etype == "scene":
        # LLM 再漏 space 时回退场景名，保证提示词永远有空间主体词
        if not (slots.get("space") or "").strip():
            slots.setdefault("space", row.name or "")
            row.prompt_json = json.dumps(slots, ensure_ascii=False)
        row.base_prompt = assemble_scene_prompt(slots, preset, lifelike,
                                                fallback_subject=row.name)
    else:
        # LLM 再漏 subject 时回退道具名，保证提示词永远有物品本体词
        if etype == "prop" and _subject_weak(slots.get("subject", ""), row.name):
            # 只回 category / 把名字当主体词 → 专门补一次「这物件长什么样」
            # （实测「传票」只写名字，Qwen-Image 出了一口青铜钟，见 README #115）
            slots = await _fill_prop_visual(db, row.project_id, row.name, slots, row.description or "")
        if etype == "prop" and not (slots.get("subject") or "").strip():
            slots.setdefault("subject", row.name or "")
        # 纸类道具：这里同样要定死"纸上印什么"（与 confirm_candidates 一条口径）。
        # 不加这条，重铸出来的剪纸/告示只有"红纸 + 白色图案"这种伪纹样。
        try:
            from .design_board import ensure_paper_slots
            slots = ensure_paper_slots(row.name, slots)
        except Exception:
            pass
        row.prompt_json = json.dumps(slots, ensure_ascii=False)
        row.base_prompt = assemble_prop_prompt(slots, preset, lifelike,
                                               fallback_subject=row.name)
    # 占位描述（"剧本新角色（拆解自动发现，需补全槽位）"）在槽位真正补全后必须换掉，
    # 否则资产卡永远显示"需补全槽位"，用户以为补全没生效。
    # 【#422】这份 keymap 原来在 api.py 的 confirm_candidates 和这里各抄了一份，
    # 改一处漏一处（skin/face_detail/headdress/aura 就是这么漏的）→ 统一走纯函数。
    d = (row.description or "").strip()
    if not d or "拆解自动发现" in d or "需补全槽位" in d:
        _desc = asset_desc_from_slots(etype, slots)
        if _desc:
            row.description = _desc
    db.commit()
    update_progress(db, task, 1.0, "槽位重铸完成")
    return {"entity_type": etype, "entity_id": row.id, "slots": slots,
            "base_prompt": row.base_prompt}


# ---------- 5b. 拆解自动发现候选的「设计补全」（确认批量生图前的必经一步） ----------

_PREFILL_RULES = {
    "character": ("剧本没写外观时按身份与题材做**合理设计**（HR 经理=深色衬衣打领、企业高管=西装、"
                  "保安=深蓝制服配大盖帽），不要留空、不要套古代装束；"
                  "clothing 必须写三段（上身-下装-鞋）；保留 1-2 个记忆点（痣/疤/眼镜/腕表）。"
                  # 【P44】性别默认成 female 是这个程序最贵的错：P44 实测十九岁男主陆小满被写成
                  # 「female, simple braid, simple jade disc」，三视图、首帧、视频全跟着变成女弟子，
                  # 只能整集重出。判据必须从文本里读，不能凭名字"小满"这种中性感猜。
                  "**性别必须先判后写，禁止默认 female**：identity 第一个词只能是 male 或 female；"
                  "判据优先看剧本原文的人称与称呼（他/少年/小子/师兄/师弟/汉子/小伙 → male；"
                  "她/少女/姑娘/师姐/师妹/妇人 → female），其次看现有描述里的年龄与身份；"
                  "剧本里的人称与描述冲突时以剧本原文为准。"
                  "发型与配饰必须与判定的性别一致（male 不写 braid/发簪/耳坠，female 不写胡须/喉结）。"
                  "**剧本已明确写出的服装/配饰/身体状态必须照写**：例如「领带歪斜」→ 衬衫+歪斜的领带，"
                  "但不得改成 T 恤工装裤这类与剧本冲突的造型。"
                  "**身份要按剧本里的行为定**：例如「黑衣人 A」在剧本里是拿黑色文件夹上门逼债/送法院传票的人 → "
                  "identity 写 process server / debt enforcer（冷酷上门催收的打手），"
                  "clothing 写全身黑衣（黑西装或黑夹克+黑衬衫），不得写成斯文体面的律师、也不得凭空加公文包。"
                  "**身份词不许升级成更帅的职业**（#359）：宗门的杂役弟子 ≠ assassin/杀手，"
                  "山门童子 ≠ 少年侠客；剧本给的职业/门派身份是唯一依据。"
                  "**非人存在不走人形模板**：妖/兽/灵体/残魂/傀儡这类角色按剧本写的本体设计"
                  "（蛇妖=蛇身、妖兽=四足兽形、灵体=半透无脚），不要顺手给它配人形身体、"
                  "人类服装和高跟鞋；只有剧本明确写「化人/人形/少女形态」才做成人。"
                  "**最关键：这是「角色设计图」的静态设定，不是某一镜的剧情截图**——"
                  "expression 只能写**中性常态**（calm neutral expression / faint smug smile / cold steady gaze），"
                  "禁止写 terrified/shocked/screaming/crying/angry 这类情绪峰值；"
                  "pose 只能写**标准站姿**（standing straight, arms relaxed at sides / hands in pockets），"
                  "禁止写 gripping/holding/white knuckles/hunched/running/crouching；"
                  "accessories 只能是**佩戴类**小物（眼镜/腕表/项链/耳钉/戒指/胸牌），"
                  "禁止写「手里拿着某物」「in hand」「holding X」——手持物属于分镜道具，"
                  "写进设定会让三视图里每个人都举着一张纸、表情全都惊惶。"),
    "scene": ("剧本只给了名字时，按名字与题材补全空间类型、关键陈设、光源与氛围"
              "（如「公司年会大厅」=现代企业宴会厅：落地窗夜景、全息投影幕、圆桌酒水台、冷白顶光）。"),
    "prop": ("按名字与剧情功能补出物品本体、材质、细节与交互方式；"
             "**subject 必须写成 8~20 个英文词的可画描述**，说清它到底是什么物件"
             "（例：法院传票 → 'a folded A4 court summons document, blank white paper with a red official seal, slightly creased edges'），"
             "绝不能只写一个中文名词、也不能只回 category；details/material 必填；"
             "**先按剧本判断时代**（本项目是现代都市+手机系统，传票/文件夹/手机都是现代物件，"
             "不要画成木匣、铜钟、法器、古代诏书）；"
             "**物件是独立摆件**：subject/details 不得写「被谁握着 / held in a hand / by a pale hand」，"
             "手属于分镜里的持物状态，写进设定板每格都会多一只假手；"
             "core/bond 要能看出它在故事里干什么（谁在什么时刻怎么用它）。"
             "**纸上/屏幕上不许写可读文字或数字**：subject/details 里禁止出现 "
             "'dense printed text' / 'legible' / 'readable' / 'handwriting' / 'handwritten rows' / "
             "'rolling digits' / 'countdown numbers' —— "
             "底模只会画出一屏伪字。要么写 'blank surface with faint printed texture, no readable letters'，"
             "要么只描述纸纹、折痕、一处红色印章、一行看不清楚的墨迹；屏幕写成 'display dark and unlit'。"
             "**text_content 是唯一例外，也是带字纸的硬要求（#182）**："
             "名单 / 名录 / 车票 / 票据 / 信件 / 合同 / 证件 / 报纸 / 告示 / 病历 / 账单 这类"
             "「纸面本身就是信息」的道具，text_content **必须填中文正文 3-5 行**"
             "（名单写「姓名 + 座位/站名 + 时间」，票券写「站名 + 票价 + 编号 + 日期」，"
             "信写「称呼 + 正文首句」，合同写「标题 + 双方姓名」），"
             "内容要来自剧本片段里的人名、站名、时间，不要编造剧本外的角色；"
             "**便条/纸条/字条**要写成「称呼或抬头 + 一句正文 + 落款」，每行不超过 12 个汉字、最多 4 行"
             "（例：「陈默：名单在你座位下。别回头。——晚」）；"
             "禁止把剧情解释写成纸面字（如「XX 真相线索：他曾是…」这类旁白不是当事人会写下的话）；"
             "这串中文**不进底模提示词**，是由程序直接画在纸面上的，所以写具体内容不会产生伪字；"
             "其余普通器物（对讲机、手电、方向盘）text_content 一律留空串。"
             "**category 沿用输入里给的那个**（core=推动剧情、bond=角色随身物），"
             "不要改判成 ambient——叙事地位由拆解判定，这里只补外观。"),
}


def _subject_weak(subject: str, name: str) -> bool:
    """道具主体词是否站不住：空 / 等于名字 / 没有英文词 / 少于 3 个词。

    实测（2026-11-29）：LLM 对「传票」「椅子」这类中文名词只回 `category: core`，
    主体词回落到名字本身 → Qwen-Image 把「传票」画成了一口青铜钟。宁可多花一次
    LLM 调用把物件长什么样问清楚，也不要拿名字去赌底模的常识。
    """
    s = _clean(subject or "")
    if not s:
        return True
    if s.strip().lower().replace(" ", "") == (name or "").strip().lower():
        return True
    if not any(ch.isascii() and ch.isalpha() for ch in s):
        return True
    return len(s.split()) < 3


async def _fill_prop_visual(db, project_id: int, name: str, slots: dict | None,
                            description: str = "") -> dict:
    """道具「主体词补全」：专门问一次这件东西在画面里长什么样。"""
    slots = dict(slots or {})
    excerpt = _entity_script_excerpt(db, project_id, name, max_lines=10)
    system = ("你是影视道具设计师。只输出 JSON。禁止只回分类；必须把物品本体写清楚："
              "它是什么物件、外形尺寸、结构、材质、表面标记，英文短语，服务于画图。"
              "**剧本片段里已经写明的东西必须照写**（写了「法院的传票」就是现代纸质传唤文书，"
              "不得改成木匣/铜钟/法器；写了「黑色的文件夹」就照写文件夹），"
              "剧本没写的部分才按题材合理设计；先判断时代，不要把现代物件画成古代器物。")
    prompt = (f"道具名称：{name}\n现有描述：{(description or '（无）')[:100]}\n"
              f"剧本片段：\n{excerpt or '（剧本里没有更多描写）'}\n\n"
              "要求：subject 写成 8~20 个英文词的可画描述（例：'a folded A4 court summons "
              "document, white paper with a completely blank surface, a red official seal, "
              "slightly creased edges'）；details 写形状/纹理/铭刻；material 写材质与颜色；"
              "purpose 写剧情功能；era 写时代标签。\n"
              '输出 {"subject": "", "details": "", "material": "", "purpose": "", "era": ""}')
    try:
        data = await _chat_json(prompt, system, num_ctx=4096)
    except Exception:
        return slots
    for k in ("subject", "details", "material", "purpose", "era"):
        v = _clean(data.get(k) or "")
        if not v:
            continue
        if k == "subject" and _subject_weak(v, name):
            continue
        slots[k] = v
    if not (slots.get("category") or "").strip():
        slots["category"] = "core"
    return slots


_FOREIGN_MARKERS = {
    "korean": ("韩国", "韩系", "财阀", "韩籍"),
    "japanese": ("日本", "日系", "和服", "日籍"),
    "american": ("美国", "美籍", "老外", "外国", "洋人"),
    "european": ("欧洲", "欧美", "英国", "法国", "德国", "意大利"),
    "indian": ("印度",),
    "southeast asian": ("东南亚", "泰国", "越南", "缅甸"),
    "middle eastern": ("中东", "阿拉伯", "迪拜"),
    "latin": ("拉丁", "墨西哥", "巴西"),
    "russian": ("俄罗斯", "俄籍", "苏联"),
}


def _harmonize_ethnicity(items: list[dict], out: dict) -> None:
    """同一部剧的角色国家形象按多数票统一（就地改 out 里的 slots）。

    剧本明写外国身份的角色（韩国财阀 / 印度程序员）保留自己那一个值。
    """
    chars = [(k, v) for k, v in out.items() if k[0] == "character"]
    if len(chars) < 2:
        return
    votes: dict[str, int] = {}
    for _, v in chars:
        e = (v.get("ethnicity") or "").strip().lower()
        if e:
            votes[e] = votes.get(e, 0) + 1
    if not votes:
        return
    best = ""
    for e, n in votes.items():
        if not best or n > votes[best] or (n == votes[best] and e == "chinese"):
            best = e
    for (etype, name), slots in chars:
        cur = (slots.get("ethnicity") or "").strip().lower()
        if not cur or cur == best:
            continue
        desc = next((it.get("description") or "" for it in items
                     if (it.get("name") or "").strip() == name), "")
        if any(m in desc for m in _FOREIGN_MARKERS.get(cur, ())):
            continue
        slots["ethnicity"] = best


async def _fill_char_look(need: list[tuple], genre: str = "", style_hint: str = "",
                          idea: str = "") -> dict[str, dict]:
    """【#325】给缺 face / hair / clothing 的角色单独补一次外观（一次 LLM 调用）。

    need: [(name, slots, missing_keys, description)]
    return: {name: {field: value}}；失败返回 {}（调用方保留原槽位）。
    """
    blocks = []
    for i, (name, slots, missing, desc) in enumerate(need[:6]):
        have = ", ".join(f"{k}={slots.get(k)}" for k in ("identity", "appearance")
                         if str(slots.get(k) or "").strip())
        schema = "".join(f'      "{f}": "",\n' for f in missing)
        blocks.append(f"{i + 1}. 角色：{name}\n   已知：{have or '（无）'}\n"
                      f"   剧情描述：{(desc or '（无）')[:100]}\n"
                      f"   只填这些字段（英文短语，具体可画）：\n  {{\n{schema}  }}")
    prompt = (f"题材：{genre or '通用'}｜设定：{(idea or '')[:160] or '（无）'}"
              f"｜画面风格：{style_hint or '不限'}\n"
              "以下是短剧角色外观的缺失项，请按身份/年代/题材合理设计，"
              "**只输出给定字段**，不要复述剧情，不要写表情或动作。\n\n"
              + "\n".join(blocks)
              + '\n\n输出 JSON：{"items":[{"name":"","slots":{}}]}')
    system = "你是影视造型指导，只输出 JSON。"
    try:
        data = await _chat_json(prompt, system)
    except Exception as e:
        print(f"[#325] 角色外观补全失败：{e}")
        return {}
    out: dict[str, dict] = {}
    _emo = ("terror", "terrified", "fear", "fearful", "panic", "shock", "scream",
            "cry", "tear", "wide-eyed", "eyes wide", "horror", "rage", "angry",
            "nervous", "anxious", "worried", "trembl")
    _handy = ("carrying", "holding", "in hand", "clutching", "gripping", "satchel",
              "backpack", "bag slung")
    for it in (data.get("items") or []):
        nm = (it.get("name") or "").strip()
        raw = it.get("slots") or {}
        vals = {k: _clean(v) for k, v in raw.items()
                if k in ("face", "hair", "clothing") and isinstance(v, str) and v.strip()}
        if vals.get("face"):
            # 定妆照的 face 只准写骨相/肤色/五官，写进来的"惊恐睁大眼"会一路带进三视图
            segs = [s.strip() for s in vals["face"].split(",")
                    if s.strip() and not any(w in s.lower() for w in _emo)]
            vals["face"] = ", ".join(segs)
            if not vals["face"]:
                vals.pop("face")
        if vals.get("clothing"):
            # 三视图/定妆照"双手空着"是这个项目的硬规矩（#280b：随身道具会画进立绘），
            # 服装槽里"carrying a satchel of tools"这类句子必须就地摘掉。
            segs = [s.strip() for s in vals["clothing"].split(",")
                    if s.strip() and not any(w in s.lower() for w in _handy)]
            vals["clothing"] = ", ".join(segs)
            if not vals["clothing"]:
                vals.pop("clothing")
        if nm and vals:
            out[nm] = vals
    return out


async def prefill_candidates_batch(db, project_id: int, items: list[dict],
                                   genre: str = "", style_hint: str = "",
                                   max_items: int = 8, max_lines: int = 8) -> dict:
    """拆解自动发现的候选（只有名字+占位描述）→ 批量补全结构化槽位（一次 LLM 调用）。

    为什么必须做：拆解兜底晋升的实体没有槽位，确认候选时 base_prompt 为空 →
    生成守卫直接拒绝 → 整批任务 failed（实测 4 个角色全挂）。补全后才有主体词。

    items: [{"entity_type": "character|scene|prop", "name": str, "description": str}]
    return: {(entity_type, name): slots}；失败返回 {}，调用方必须自带兜底。
    """
    from ..db import Project

    project = db.get(Project, project_id)
    genre = genre or (getattr(project, "genre", "") or "")
    idea = (getattr(project, "description", "") or "") if project else ""

    blocks: list[str] = []
    keys: list[tuple[str, str]] = []
    _all_names = [(it.get("name") or "").strip() for it in items]
    for it in items[:max_items]:
        etype = it.get("entity_type") or ""
        name = (it.get("name") or "").strip()
        if etype not in SLOT_FIELDS or not name:
            continue
        fields = SLOT_FIELDS[etype]
        excerpt = _entity_script_excerpt(db, project_id, name, max_lines=max_lines)
        field_list = fields
        hint = (_nonhuman_form_hint(name, excerpt, others=_all_names)
                if etype == "character" else "")
        schema = "".join(f'      "{f}": "",\n' for f in field_list)
        blocks.append(
            f"实体 {len(blocks) + 1}：\n"
            f"  type: {etype}\n  name: {name}\n"
            f"  现有描述：{(it.get('description') or '（无）')[:120]}\n"
            f"  剧本片段：\n{excerpt or '（剧本中没有更具体的描写）'}\n"
            + (f"  {hint}\n" if hint else "")
            + f"  该类型填写规则：{SLOT_GUIDE[etype]}\n"
            f"  额外要求：{_PREFILL_RULES[etype]}\n"
            f"  输出该实体的 slots 结构（英文短语；确实无信息的字段填空串）：\n  {{\n{schema}  }}")
        keys.append((etype, name))
    if not blocks:
        return {}

    system = ("你是影视概念设计师，为剧本自动发现的资产做**设计补全**（不是复述描述）。"
              "剧本没写的外观要按身份、题材与时代**合理设计**，但要与该实体在剧本中的行为一致；"
              "只输出 JSON，不要解释。")
    prompt = (f"项目题材：{genre or '通用'}\n一句话设定：{idea[:200] or '（无）'}\n"
              f"画面风格：{style_hint or '（不限）'}\n\n"
              # 【#306】时代口径必须由题材硬推：冒烟 P15（玄幻仙侠·九幽长明灯）里
              # 场景卡的「时代」被填成"现代都市配古风元素"，设计板标题跟着打出来，
              # 角色随身道具格里还躺着一整套现代钱包/钥匙/圆珠笔。时代混用是画风
              # 崩坏的源头，直接写成硬约束。
              "【时代硬约束】时代/服饰/器物必须与题材一致，不得混用：\n"
              "  玄幻仙侠 / 古装 / 宫廷 → 架空古代（汉服、道袍、法器、油灯、铜器；"
              "禁止现代都市、现代文具、家电、汽车、塑料制品）；\n"
              "  都市 / 霸总 / 豪门 → 当代（西装、手机、车钥匙）；\n"
              "  年代 / 民国 → 对应年代（旗袍、电车、旧式文具）。\n"
              "  时代槽位只写一个时代，不要出现「A 配 B」这类混搭描述。\n\n"
              "以下是需要补全的资产（可能角色名是缩写/称谓，如「赵总」「保安」，按身份设计）：\n\n"
              + "\n\n".join(blocks) +
              "\n\n输出 JSON（顺序与上面一致）：\n"
              '{"items": [{"type": "", "name": "", "slots": { ... }}]}')

    try:
        data = await _chat_json(prompt, system)
    except Exception:
        return {}
    out: dict = {}
    for it in (data.get("items") or []):
        etype = (it.get("type") or "").strip()
        name = (it.get("name") or "").strip()
        if etype not in SLOT_FIELDS or not name:
            continue
        raw = it.get("slots") or {}
        fields = SLOT_FIELDS[etype]
        slots = {k: _clean(v) for k, v in raw.items()
                 if k in fields and isinstance(v, str) and v.strip()}
        slots = sanitize_asset_slots(etype, _strip_unspecified(slots))
        if slots:
            out[(etype, name)] = slots
    # 名字可能被模型改写（大小写/标点），按位置兜底对齐
    if len(keys) == len(data.get("items") or []):
        for k, it in zip(keys, data["items"]):
            if k in out:
                continue
            raw = (it.get("slots") or {})
            slots = {kk: _clean(v) for kk, v in raw.items()
                     if kk in SLOT_FIELDS[k[0]] and isinstance(v, str) and v.strip()}
            slots = sanitize_asset_slots(k[0], _strip_unspecified(slots))
            if slots:
                out[k] = slots
    # 同一部剧的角色国家形象必须一致（实测 P12：林默=chinese、西装男=japanese，
    # 同一场戏两张脸一半像中国人一半像日本人）。按多数票统一，剧本明写外国人（韩国财阀/
    # 印度程序员）的保留原值。
    _harmonize_ethnicity(items, out)
    # 【#325】角色外观必修字段补全：P18 小满（12 岁哑巴徒弟）补全只回了 identity +
    # appearance，没有 face / hair / clothing —— 于是三视图里的衣服是模型现编的，
    # 分镜里这个角色只剩「female, warm skin」两个词，跨镜根本锁不住人。
    # 面部/发型/服装是"角色能不能被认出来"的最低三件套，缺一件就单独再问一次。
    _cast_need = []
    for etype, name in keys:
        if etype != "character":
            continue
        cur = out.get((etype, name)) or {}
        missing = [k for k in ("face", "hair", "clothing") if not str(cur.get(k) or "").strip()]
        if missing:
            desc = next((it.get("description") or "" for it in items
                         if (it.get("name") or "").strip() == name), "")
            _cast_need.append((name, cur, missing, desc))
    if _cast_need:
        _filled = await _fill_char_look(_cast_need, genre=genre, style_hint=style_hint, idea=idea)
        for (name, cur, missing, _d) in _cast_need:
            add = _filled.get(name) or {}
            if add:
                merged = dict(cur)
                merged.update({k: v for k, v in add.items() if k in missing and v})
                out[("character", name)] = sanitize_asset_slots("character", merged)
    # 道具主体词兜底：本地小模型对中文名词经常只回一个 category（实测「传票」→ 青铜钟），
    # 主体词站不住就单独再问一次「这件东西长什么样」，再落库组装提示词。
    for etype, name in keys:
        if etype != "prop":
            continue
        cur = out.get((etype, name)) or {}
        if _subject_weak(cur.get("subject", ""), name):
            desc = next((it.get("description") or "" for it in items
                         if (it.get("name") or "").strip() == name), "")
            out[(etype, name)] = await _fill_prop_visual(db, project_id, name, cur, desc)
    # 【#359】赤脚收口：非人形态不进（蛇身没有鞋），剧本明写赤脚不进
    _period = _era_family(genre) != "modern"
    for (etype, name), slots in list(out.items()):
        if etype != "character":
            continue
        _ex = _entity_script_excerpt(db, project_id, name, 8)
        if _nonhuman_form_hint(name, _ex, others=_all_names):
            # 非人形态：不做穿鞋收口（蛇身没有鞋），只做形态确定性收口
            out[(etype, name)] = _nonhuman_slots_fix(slots, name, _ex)
            continue
        if slots.get("clothing"):
            slots["clothing"] = _slot_footwear_fix(slots["clothing"], period=_period, excerpt=_ex)
    return out


async def refine_text(db, task, params: dict) -> dict:
    """续写/润色。params: {text, action: 'polish'|'continue', model?} → {text}"""
    action = params.get("action", "polish")
    system = ("你是短剧编剧编辑。" + ("润色给定剧本文本，保持标准剧本格式与人物。" if action == "polish"
              else "续写给定剧本文本约300字，保持标准剧本格式与风格连贯。") + "直接输出文本。")
    text = await OllamaAdapter().chat(params["text"], system=system,
                                      model=params.get("model") or effective_model(),
                                      temperature=LLM_TEMP)
    return {"text": text}



