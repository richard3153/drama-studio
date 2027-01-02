"""项目级风格预设（分类组织，覆盖动漫/国风/摄影写实/插画/复古等）。
词源：方法论第三、四章 + 网络风格词库整理（AI 短剧常用画风全谱）。
每个预设：style_lock 注入所有提示词头部；motion_hint 供视频提示词参考；category 用于前端分组。"""
import re
from pathlib import Path

STYLE_PRESETS = {
    # ---------- 动漫 / 卡通 ----------
    "anime_2d": {
        "category": "动漫卡通", "label": "二次元动漫",
        "style_lock": ("2D anime style, cel shading, clean sharp lineart, flat colors, "
                       "hard-edged shadows, expressive detailed eyes"),
        "motion_hint": "局部动态（头发飘动、衣角翻飞、眼神光），避免大幅全身运动",
    },
    "anime_soft": {
        "category": "动漫卡通", "label": "日系软萌动画",
        "style_lock": ("soft anime style, pastel color palette, gentle gradient shading, "
                       "rounded shapes, warm dreamy lighting"),
        "motion_hint": "软性微动态（呼吸、眨眼、发梢摆动），治愈节奏",
    },
    "ghibli": {
        "category": "动漫卡通", "label": "吉卜力手绘",
        "style_lock": ("Ghibli style hand-drawn animation, watercolor texture, soft warm palette, "
                       "dappled natural light, airy atmosphere"),
        "motion_hint": "风的流动、云的移动、光线缓变，节奏舒缓",
    },
    "manga_bw": {
        "category": "动漫卡通", "label": "黑白漫画",
        "style_lock": ("black and white manga style, bold ink linework, screentone shading, "
                       "high contrast, dramatic speed lines"),
        "motion_hint": "速度线、集中线强化动作，黑白对比切换",
    },
    "korean_webtoon": {
        "category": "动漫卡通", "label": "韩漫条漫",
        "style_lock": ("korean webtoon style, tall elegant figures, smooth clean lines, "
                       "porcelain skin, soft gradient coloring, glossy highlights"),
        "motion_hint": "都市恋爱感微动态（发丝光、侧脸转动、牵手特写）",
    },
    "american_comic": {
        "category": "动漫卡通", "label": "美漫英雄",
        "style_lock": ("american comic book style, bold inked linework, halftone dots, "
                       "dramatic lighting, exaggerated muscle structure, vibrant color grading"),
        "motion_hint": "强冲击动作（挥拳、跳跃、爆炸），分镜冲击感",
    },
    "chibi_q": {
        "category": "动漫卡通", "label": "Q版萌系",
        "style_lock": ("chibi style, big head small body, super deformed proportions, "
                       "kawaii rounded shapes, bright saturated colors, simple thick outlines"),
        "motion_hint": "夸张弹性小动作（跳跃、歪头、摆手），表情包式表演",
    },
    "disney_2d": {
        "category": "动漫卡通", "label": "迪士尼2D",
        "style_lock": ("Disney classic 2D animation style, smooth ink outlines, warm soft shading, "
                       "expressive eyes, storybook feel, musical-film color"),
        "motion_hint": "歌舞化肢体表演，弹性预备动作",
    },
    "pixar_3d": {
        "category": "动漫卡通", "label": "皮克斯3D",
        "style_lock": ("Pixar style 3D render, soft global illumination, exaggerated appealing shapes, "
                       "vivid colors, subsurface skin scattering"),
        "motion_hint": "弹性动画（预备动作、挤压拉伸），符合动画十二法则",
    },
    "guofeng_3d": {
        "category": "动漫卡通", "label": "3D国风动画",
        # 2026-11-26 修复：原写死 "flowing ornate hanfu" 会顶掉角色卡里的服装槽位
        # （林越设定是"破旧短上衣+松裤+草鞋"的落魄修士，出图却成白衣仙侠），
        # 服装交给角色槽位决定，风格锁只保留"有布料物理"这一层。
        "style_lock": ("3D chinese animation style, oriental stylized characters, smooth stylized skin, "
                       "flowing cloth simulation, glowing vfx, cinematic bloom, "
                       # 【#320】P17 s1 出成真人剧照：风格锁只写"3D 动画"在 init=场景图的高 denoise
                       # 出图里压不住写实倾向。原先是写 "not a photograph, no real skin pores"——
                       # 正向里写否定句会稀释正向权重（也违反"正向禁写 no X"的口径，见 #388-R）：
                       # 现在正向只留"渲染/雕塑化"的正面描述，照片与毛孔一律搬到 negative。
                       "hand-authored CG surfacing, sculpted stylized facial planes, "
                       "matte painted highlights"),
        "motion_hint": "衣袂飘飞、法术光效、发丝物理飘动",
    },
    # ---------- 国风 / 东方 ----------
    "guofeng_ink": {
        "category": "国风东方", "label": "水墨国风",
        "style_lock": ("Chinese ink painting style, xuan paper texture, ink wash gradients, "
                       "flying white brushwork, vast negative space"),
        "motion_hint": "泼墨气势、云雾流动，意境大于写实",
    },
    "gongbi": {
        "category": "国风东方", "label": "工笔重彩",
        "style_lock": ("chinese gongbi painting style, meticulous fine brushwork, mineral pigment "
                       "colors, silk scroll texture, elegant outlined details"),
        "motion_hint": "静态端庄、衣纹缓动，卷轴式场景推移",
    },
    "xianxia": {
        "category": "国风东方", "label": "古风仙侠",
        "style_lock": ("chinese xianxia fantasy style, sea of clouds and celestial mountains, "
                       "flowing immortal robes, glowing spiritual artifacts, ethereal bloom light"),
        "motion_hint": "御剑飞行、法术灵光、云海翻涌",
    },
    "guochao": {
        "category": "国风东方", "label": "国潮插画",
        "style_lock": ("chinese neo-traditional illustration, auspicious cloud and dragon motifs, "
                       "high saturation clashing colors, bold graphic shapes, modern poster design"),
        "motion_hint": "图形化平面动效（色块平移、纹样旋转）",
    },
    "ukiyoe": {
        "category": "国风东方", "label": "浮世绘",
        "style_lock": ("ukiyo-e woodblock print style, flat color planes, bold outlines, "
                       "wave and cloud patterns, aged paper texture, limited palette"),
        "motion_hint": "平面浪纹滚动、服饰图案流动",
    },
    # ---------- 摄影 / 写实 ----------
    "photoreal": {
        "category": "摄影写实", "label": "写实人像写真",
        "style_lock": ("photorealistic portrait photography, 85mm lens, shallow depth of field, "
                       "natural skin texture and pores, realistic hair strands, softbox lighting, "
                       "raw photo, film grain"),
        "motion_hint": "真实微表情与呼吸感，浅景深焦点转移",
    },
    "cinematic_film": {
        "category": "摄影写实", "label": "电影写实",
        # 注意：不写画幅词（2.39:1/widescreen）——竖屏出图时模型会把宽银幕构图
        # letterbox 进竖画布，剩余空间被人物特写填满，产生上下拼接画面（#78）
        "style_lock": ("cinematic film still, movie-grade lighting, anamorphic lens flare, "
                       "teal-orange color grading, dramatic rim light, "
                       "shallow depth of field, photorealistic detail"),
        "motion_hint": "电影运镜（推拉摇移）、光影氛围变化",
    },
    "hk_retro": {
        "category": "摄影写实", "label": "港风复古",
        "style_lock": ("1990s hong kong film style, retro film grain, faded warm tones, "
                       "green-yellow shadows, saturated reds, neon signs, nostalgic glamour, "
                       # 【#356】P22 现场：深水埗的霓虹招牌写成了简体（"音像器材"），
                       # 1997 年的香港街头必须是繁体。这条只锁文字体系，不锁内容。
                       "any visible signage in traditional Chinese characters"),
        "motion_hint": "胶片质感慢摇镜头、霓虹闪烁、雨夜反光",
    },
    "film_noir": {
        "category": "摄影写实", "label": "黑色电影",
        "style_lock": ("film noir, black and white, extreme chiaroscuro, venetian blind shadows, "
                       "high contrast, smoke haze, 1940s detective mood"),
        "motion_hint": "光影切割、烟雾流动、慢速追随镜头",
    },
    "jp_fresh": {
        "category": "摄影写实", "label": "日系清新",
        "style_lock": ("japanese fresh style photography, high brightness low contrast, "
                       "slightly cyan-green tint, transparent whites, airy backlit haze, "
                       "light film grain, healing mood"),
        "motion_hint": "逆光发丝光、慢门柔动、生活化小动作",
    },
    "fashion_edito": {
        "category": "摄影写实", "label": "时尚杂志大片",
        "style_lock": ("high fashion editorial photography, studio dramatic lighting, "
                       "glossy magazine retouch, bold styling, clean background, "
                       "confident posing, luxury color grading"),
        "motion_hint": "镜头围绕主体旋转、服装摆动、定点换姿",
    },
    "documentary": {
        "category": "摄影写实", "label": "纪实抓拍",
        "style_lock": ("documentary photography, candid unposed moments, natural available light, "
                       "photojournalism grain, authentic imperfections, muted color palette"),
        "motion_hint": "手持晃动跟拍、自然事件流",
    },
    # ---------- 插画 / 数字艺术 ----------
    "thick_paint": {
        "category": "插画数字", "label": "厚涂插画",
        "style_lock": ("digital thick painting style, visible brush strokes, canvas texture, "
                       "realistic soft lighting, rich color layers"),
        "motion_hint": "微动态（烛火摇曳、尘埃浮动、呼吸起伏），避免剧烈动作",
    },
    "watercolor": {
        "category": "插画数字", "label": "水彩绘本",
        "style_lock": ("children book watercolor illustration, soft wet-on-wet bleeds, "
                       "paper texture showing through, gentle pastel palette, handcrafted warmth"),
        "motion_hint": "水痕晕开、纸面平移、轻盈飘动",
    },
    "oil_painting": {
        "category": "插画数字", "label": "古典油画",
        "style_lock": ("classical oil painting, impasto brushwork, chiaroscuro lighting, "
                       "varnished canvas texture, old master composition, rich earthy palette"),
        "motion_hint": "光如烛火的缓变、庄重慢节奏",
    },
    "flat_vector": {
        "category": "插画数字", "label": "扁平插画",
        "style_lock": ("flat vector illustration, clean geometric shapes, solid color fills, "
                       "minimal shading, consistent stroke width, limited palette, modern infographic look"),
        "motion_hint": "图形化转场（色块滑入、图标动效）",
    },
    "game_cg": {
        "category": "插画数字", "label": "游戏CG",
        # 【#388-R】用户拍板：与 cinematic_film 区分度太低（P28 出图观感就是写实电影）。
        # 加"非照片的媒材锚"：只写正向的引擎渲染特征（物理着色、次表面缺席的雕塑面、
        # 屏幕空间光效、镜面锐利），照片/胶片/毛孔搬进 negative（见 STYLE_NEG_EXTRA）。
        "style_lock": ("AAA game engine cinematic, real-time engine render look, physically "
                       "based shaders, sculpted matte surfaces with crisp specular breakup, "
                       "screen-space reflections and bloom, stylized hero-asset modelling, "
                       "clearly engine-rendered CG rather than live-action footage"),
        "motion_hint": "剧烈环境互动、爆炸烟尘、动态模糊",
    },
    "fantasy_art": {
        "category": "插画数字", "label": "奇幻概念",
        "style_lock": ("epic fantasy concept art, volumetric god rays, intricate ornament design, "
                       "matte painting depth, dramatic scale contrast, artstation quality"),
        "motion_hint": "宏大场景运镜（升降、飞掠）、粒子特效",
    },
    # ---------- 复古 / 未来 ----------
    "cyberpunk": {
        "category": "复古未来", "label": "赛博朋克",
        "style_lock": ("cyberpunk style, neon lighting, cyan-magenta contrast, metallic textures, "
                       "rain-slick reflections, holographic signage, high contrast"),
        "motion_hint": "霓虹闪烁、数据流、雨夜反光",
    },
    "steampunk": {
        "category": "复古未来", "label": "蒸汽朋克",
        "style_lock": ("steampunk style, victorian machinery, brass gears and copper pipes, "
                       "leather and rivets, steam clouds, sepia warm palette"),
        "motion_hint": "齿轮转动、蒸汽喷发、机械缓动",
    },
    "synthwave": {
        "category": "复古未来", "label": "复古合成波",
        "style_lock": ("synthwave retro-futurism, neon sunset gradient, chrome grid horizon, "
                       "80s aesthetic, hot pink and electric blue, VHS scanlines"),
        "motion_hint": "网格地平线滚动、霓虹扫光、VHS 抖动",
    },
    "pixel_art": {
        "category": "复古未来", "label": "像素复古",
        "style_lock": ("16-bit pixel art, chunky visible pixels, limited color palette, "
                       "dithered shading, retro game sprite look"),
        "motion_hint": "逐帧跳切动作、屏幕滚动，游戏化运镜",
    },
    "low_poly": {
        "category": "复古未来", "label": "低多边形",
        "style_lock": ("low poly 3D art, faceted geometric shapes, flat vibrant colors, "
                       "isometric view, clean minimal composition"),
        "motion_hint": "等距视角平移、几何体缓旋",
    },
    # ---------- 风格库扩充（2026-11-28，参照 liblib.art 生图模型库分类补齐）----------
    # 选型原则：只收"能被底模听懂"的画风锚词（材质/笔触/渲染方式），不收具体模型名；
    # 每个新风格都在 STYLE_FAMILY 登记族（决定质感尾词与负向），否则会落到 anime 兜底。
    "anime_thick": {
        "category": "动漫卡通", "label": "日系厚涂2.5D",
        # 【#347 三轮】原文里 "semi-realistic anime rendering" 是毒的：SDXL 把半写实
        # 直接读成"照片级渲染"，P21 场景 14 主图因此出一张写实便利店，首帧再拿它当
        # init（denoise 0.85）就整条链都变写实，QC 判"画风跑偏"——根不在首帧而在风格词。
        # 改成"平面底 + 赛璐璐阴影 + 可见笔触"这类 2D 硬锚，并把"不是照片"写进锁里。
        "style_lock": ("japanese 2.5D thick-paint anime illustration, painterly brushwork "
                       "clearly visible, flat-color underpainting with cel-shaded shadow "
                       "blocks, rich color gradients, glowing rim light, "
                       "deliberate hand-painted illustration, not photorealistic, no camera lens"),
        "motion_hint": "光影缓移、发丝与衣料飘动，厚涂笔触质感",
    },
    "guoman": {
        "category": "动漫卡通", "label": "国漫新番",
        "style_lock": ("chinese donghua animation style, semi-realistic cel shading, "
                       "ornate chinese fantasy costume detail, glowing vfx particles, "
                       "cinematic bloom"),
        "motion_hint": "法术光效、衣袂翻飞，国漫式分镜节奏",
    },
    "anime_90s": {
        "category": "动漫卡通", "label": "90年代赛璐璐",
        "style_lock": ("1990s retro anime cel style, hand-painted cels, simple flat shading, "
                       "vintage film grain, muted nostalgic colors, VHS softness"),
        "motion_hint": "有限帧动画感、轻抖动，复古颗粒",
    },
    "illustrious": {
        "category": "动漫卡通", "label": "高精度二次元插画",
        "style_lock": ("highly detailed anime illustration, illustrator-grade rendering, "
                       "dramatic composition, intricate hair and fabric detail, "
                       "pastel-to-neon gradient lighting"),
        "motion_hint": "静态构图为主，光斑与粒子缓动",
    },
    "shonen": {
        "category": "动漫卡通", "label": "少年热血漫",
        "style_lock": ("shonen action anime style, bold dynamic composition, thick confident "
                       "linework, saturated flat colors, dramatic speed lines and impact "
                       "frames, high contrast cel shading"),
        "motion_hint": "冲刺/出拳提速，冲击帧与速度线爆发",
    },
    "colored_pencil": {
        "category": "插画数字", "label": "彩铅手绘",
        "style_lock": ("colored pencil drawing, visible waxy pencil strokes, layered hatching, "
                       "paper grain, soft blended shading"),
        "motion_hint": "手绘逐帧感，轻微笔触抖动",
    },
    "charcoal": {
        "category": "插画数字", "label": "炭笔素描",
        "style_lock": ("charcoal sketch, rough expressive smudges, grainy paper texture, "
                       "high contrast darks, visible erasure marks"),
        "motion_hint": "单色高对比，光影像炭粉一样过渡",
    },
    "marker_sketch": {
        "category": "插画数字", "label": "马克笔草图",
        "style_lock": ("alcohol marker sketch, translucent overlapping strokes, "
                       "bold graphic color blocks, loose confident linework, sketchbook feel"),
        "motion_hint": "设计稿式快速运镜，色块平移",
    },
    "riso_print": {
        "category": "插画数字", "label": "孔版印刷",
        "style_lock": ("risograph print, limited two-tone ink, visible misregistration offset, "
                       "coarse halftone dot grain, flat bold shapes"),
        "motion_hint": "套色偏移抖动、网点闪烁",
    },
    "linocut": {
        "category": "插画数字", "label": "木刻版画",
        "style_lock": ("linocut relief print, carved bold gouge lines, high contrast black ink, "
                       "coarse paper texture, limited color block print"),
        "motion_hint": "刀刻线条硬切，画面高对比",
    },
    "paper_cut": {
        "category": "插画数字", "label": "剪纸拼贴",
        "style_lock": ("layered paper cut collage, hand-cut edges with soft drop shadow, "
                       "flat colored paper shapes, craft texture"),
        "motion_hint": "纸片分层位移、投影变化",
    },
    "gouache": {
        "category": "插画数字", "label": "不透明水彩绘本",
        "style_lock": ("opaque gouache illustration, matte flat paint layers, visible brush "
                       "edges, muted storybook palette, paper texture"),
        "motion_hint": "绘本翻页感，色块稳定不闪烁",
    },
    "blind_box": {
        "category": "潮玩3D", "label": "盲盒潮玩",
        "style_lock": ("designer toy blind-box style, vinyl figure with glossy finish, "
                       "chunky stylized proportions, collectible display lighting, "
                       "clean pastel backdrop"),
        "motion_hint": "手办转台旋转、灯光扫过表面",
    },
    "clay_stopmotion": {
        "category": "潮玩3D", "label": "黏土定格",
        "style_lock": ("stop-motion clay animation look, hand-sculpted plasticine texture, "
                       "fingerprints and tool marks, miniature set lighting"),
        "motion_hint": "逐格定格微动，手工质感抖动",
    },
    "plush_toy": {
        "category": "潮玩3D", "label": "毛绒玩偶",
        "style_lock": ("plush toy look, soft fuzzy fabric texture, embroidered details, "
                       "huggable rounded shapes, soft studio light"),
        "motion_hint": "柔软挤压回弹，绒毛微动",
    },
    "voxel": {
        "category": "潮玩3D", "label": "体素方块",
        "style_lock": ("voxel art, everything built from visible cubes, blocky stepped edges, "
                       "limited palette, isometric game camera"),
        "motion_hint": "方块拼合/拆解动画，等距视角",
    },
    "iso_25d": {
        "category": "潮玩3D", "label": "等距2.5D",
        "style_lock": ("isometric 2.5D render, three-quarter top-down camera, clean geometric "
                       "environment, soft ambient occlusion, mobile-game diorama look"),
        "motion_hint": "等距视角平移推近，剖面展开",
    },
    "mecha_hard": {
        "category": "潮玩3D", "label": "硬表面机甲",
        "style_lock": ("hard-surface mecha design, panel-lined armor, industrial greebles, "
                       "metallic scratch wear, cool rim lighting, precise mechanical detail"),
        "motion_hint": "机械关节展开、液压缓动",
    },
    "y2k_gloss": {
        "category": "复古未来", "label": "Y2K千禧高光",
        "style_lock": ("Y2K aesthetic, chrome gradients, translucent plastic, bubble gloss "
                       "highlights, star sparkle accents, early-2000s digital optimism"),
        "motion_hint": "高光扫过、闪片爆闪",
    },
    "vaporwave": {
        "category": "复古未来", "label": "蒸汽波",
        "style_lock": ("vaporwave aesthetic, pastel magenta and cyan gradients, marble statue "
                       "motifs, grid floor, glow bloom, retro VHS overlay"),
        "motion_hint": "网格地平线滚动、VHS 抖动",
    },
    "dark_gothic": {
        "category": "暗黑废土", "label": "暗黑哥特",
        "style_lock": ("dark gothic fantasy art, ornate black iron filigree, desaturated cold "
                       "palette, candle-lit gloom, cathedral scale"),
        "motion_hint": "烛火摇曳、阴影缓慢爬动",
    },
    "wasteland": {
        "category": "暗黑废土", "label": "废土末世",
        "style_lock": ("post-apocalyptic wasteland look, rusted metal and dust, bleached harsh "
                       "sunlight, scavenged jury-rigged gear, desolate horizon"),
        "motion_hint": "风沙弥漫、镜头手持感",
    },
    "blueprint": {
        "category": "设计工程", "label": "工程蓝图",
        "style_lock": ("technical blueprint drawing, white linework on cyan-blue paper, precise "
                       "construction lines, dimension ticks, grid background, engineering schematic"),
        "motion_hint": "线条逐笔绘制、标注依次出现",
    },
    "tech_wire": {
        "category": "设计工程", "label": "科技线框",
        "style_lock": ("tech wireframe render, glowing holographic line lattice, translucent "
                       "surfaces, scanning grid, cyan-amber accent glow"),
        "motion_hint": "线框扫描、结构逐层展开",
    },
    "glass_neon": {
        "category": "设计工程", "label": "玻璃拟态霓虹",
        "style_lock": ("glassmorphism render, frosted translucent surfaces, neon edge glow, "
                       "gradient light refraction, minimal futuristic UI mood"),
        "motion_hint": "折射光斑缓移、边缘霓虹呼吸",
    },
}

DEFAULT_PRESET = "anime_2d"

# ---------- 风格可见范围（2026-11-28）：风格库只列 AI 短剧 / AI 漫剧用得上的 ----------
# 判断口径：这个风格能不能直接当"一集几分钟、连拍十几镜、角色要复用"的片子底色。
# 用不上的照样保留文字说明 + 示例缩略图（backend/data/style_samples/<key>.jpg 全 57 张都出），
# 只是不在列表里显示；哪天要放出来，从这个集合里删掉 key 即可，前端不用改。
STYLE_HIDDEN = frozenset({
    # 插画数字里偏"单张作品"的：纸张/笔触肌理太强，同一角色多镜之间纹理与手绘线条
    # 每镜都重画一遍，接戏时脸和衣服细节对不上
    "flat_vector", "charcoal", "marker_sketch", "riso_print", "linocut", "paper_cut",
    # 复古未来里偏"平面设计/游戏画面"的：像素、低多边形、Y2K 光面、蒸汽波都是
    # 一张海报/一个封面成立，连成戏就散架
    "synthwave", "pixel_art", "low_poly", "y2k_gloss", "vaporwave",
    # 潮玩 3D 里的"物件/机甲"类：主体是手办、玩偶、体素、机甲，不承接人物表演
    # （clay_stopmotion / iso_25d 留着：黏土定格与等距小景漫剧能用）
    "blind_box", "plush_toy", "voxel", "mecha_hard",
    # 设计工程：蓝图、线框、玻璃拟态是工程示意图的语汇，不适合叙事画面
    "blueprint", "tech_wire", "glass_neon",
})

# 隐性风格的"为什么不显示"（前端 hover 提示用，按分类给一句话）
STYLE_HIDDEN_NOTE = {
    "插画数字": "纸张/笔触肌理每镜重画，角色接戏对不上，暂不适用",
    "复古未来": "像素/低多边形/Y2K 是封面语汇，连成戏会散架，暂不适用",
    "潮玩3D": "主体是手办/玩偶/机甲，不承接人物表演，暂不适用",
    "设计工程": "工程示意语汇，不适合叙事画面，暂不适用",
}


def is_style_hidden(preset_key: str) -> bool:
    """该风格当前是否不进风格库列表（数据与缩略图仍保留）。"""
    return preset_key in STYLE_HIDDEN


def visible_presets() -> dict:
    """风格库列表该显示的预设（保持 STYLE_PRESETS 原有顺序）。"""
    return {k: v for k, v in STYLE_PRESETS.items() if k not in STYLE_HIDDEN}


# ---------- 风格示例缩略图（tools/gen_style_samples.py 生成） ----------
STYLE_SAMPLES_DIR = Path(__file__).resolve().parent.parent / "data" / "style_samples"


def style_sample_path(preset_key: str) -> Path | None:
    """示例缩略图本地路径；没生成过/非法 key 返回 None（前端退回渐变色块）。"""
    if preset_key in STYLE_PRESETS:          # 白名单挡 ../ 穿越
        p = STYLE_SAMPLES_DIR / f"{preset_key}.jpg"
        if p.exists():
            return p
    return None


# ---------- 画面规格（第二章/第四章 + 参考图角色板） ----------

# 三视图（2026-11-21 定稿版式，用户指定）：宽横幅一体成图 ——
# 左半：面部近景大特写（五官细节+微表情）；右半：全身正/侧/背三视图从左到右并排；
# 底部：窄信息栏（小字姓名+身高+关键配色色块）。固定横版 16:9（1344x768）出图。
# 旧版只写 "three views plus face close-up"，底模画成服装陈列板/肢体拼贴（实测两例崩坏），
# 必须把"同一个人物、每个视图全身、版式分区、信息栏"全部写死。
# 人物设计图（2026-11-27 用户拍板：不要三视图/四视图排排站，改成概念设计稿）
# 版式参考 RunningHub 上那类「人物设计图」：中心一张全身立绘，四周环绕服装分层、
# 表情、材质、随身物件，手绘箭头 + 手写标注，米黄纸纹底。竖版 3:4。
CHAR_SHEET_SPEC = ("character design sheet of ONE single character, vertical concept-art board "
                   "on warm beige textured parchment: center = one large full-body illustration "
                   "of the character standing in the outfit, head to feet, occupying about half "
                   "the canvas height, calm pose; upper left = the outfit disassembled into flat "
                   "separate pieces (outer garment, inner layer, belt, footwear) laid out neatly; "
                   "upper right = three head close-ups of the SAME face with different "
                   "expressions (calm, frowning, surprised), identical hairstyle; lower left = "
                   "two material detail close-ups (coarse cloth weave, leather and metal "
                   "accessory sheen); lower right = the character's personal props laid out as "
                   "small objects; thin hand-drawn arrows connecting each detail to the matching "
                   "part of the main figure; blank parchment, absolutely no text, no "
                   "letters, no labels, no writing anywhere on the board; a short row of four "
                   "color swatches along the bottom; ink-and-wash "
                   "concept art rendering, consistent face, hairstyle and outfit across every "
                   "element, no other characters")

# 写实底模专用：设计稿语气换成"现场概念设定板 + 实拍质感"，
# 否则 SDXL 会把 parchment/ink 画成插画纸感。
CHAR_SHEET_SPEC_PHOTO = ("photorealistic character design board of ONE single person, vertical "
                         "concept layout on a warm grey studio backdrop: center = one large "
                         "full-length photograph of the person standing in full outfit, head to "
                         "feet, occupying about half the canvas height; upper left = the outfit "
                         "as flat separate pieces (jacket, shirt, trousers, shoes) neatly laid "
                         "out; upper right = three head close-ups of the SAME face with different "
                         "expressions (calm, frowning, surprised); lower left = two material "
                         "detail close-ups (fabric weave, leather and metal accessory); lower "
                         "right = the person's personal props as small objects; thin hand-drawn "
                         "arrows beside each element; clean empty backdrop; a "
                         "short row of four color swatches along the bottom; consistent identity "
                         "and outfit in every panel, one person only, plain studio grey")

# 短版设计图版式（2026-11-27）：SDXL 同样吃 77 token 分块，版式规格放在 1800 字
# 长串末尾会被稀释成"单人立绘"（实测两版对比）。所以把版式写最前、只留 ~15 词。
CHAR_DESIGN_SPEC_SHORT = ("character design sheet, one large full-body figure in the center, "
                          "side panels of outfit pieces, expression heads and material "
                          "close-ups, warm parchment background, empty clean panels")
# 【#365 P25】原来写 "blank panels, no text, no labels"、"absolutely no text, no letters..."——
# 正向里的 no X 会被底模当名词画出来（P22 卡带 / P24 砖石柱同病），
# 板面文字统一交给 CHAR_SHEET_NEG（含 text/labels/letters 一整族）。

CHAR_SHEET_NEG = ("three view lineup, turnaround, orthogonal front side back views, "
                  "four views side by side, duplicate full-body figures of the same pose, "
                  "fashion catalog grid, lookbook spread, runway walk, moodboard, outfit grid, "
                  "cropped feet, cropped head, headless figure, disembodied body parts, floating "
                  "limbs, disconnected torso, different people in each panel, watermark, "
                  "gibberish text, garbled letters, text, letters, words, chinese characters, "
                  "handwritten label, annotation, caption, calligraphy, signature, logo, "
                  "empty white margin, square canvas")

# 方案 A（程序侧合成）：单视角出图规格 —— 每次只画一个方向，最后程序拼版
# 【防拼贴】实测底模会在单视角图里自由发挥出"特写+三视图"组合 → 前缀写死 one view，
# 配合 CHAR_VIEW_NEG 的 model sheet/collage 拦截双保险。
VIEW_SPEC = {
    "front": ("exactly one single view of one person, one figure only, no inset, no collage, "
              "full body photograph, entire body visible from head to feet, wide full-length "
              "framing, (front view:1.2), standing straight facing camera, arms relaxed at sides, "
              "solid plain light-gray studio backdrop"),
    "side": ("exactly one single view of one person, one figure only, no inset, no collage, "
             "full body photograph, entire body visible from head to feet, wide full-length "
             "framing, (side profile view:1.5), (facing left, 90 degree profile:1.3), "
             "standing straight, solid plain light-gray studio backdrop"),
    "back": ("exactly one single view of one person, one figure only, no inset, no collage, "
             "full body photograph, entire body visible from head to feet, wide full-length "
             "framing, (back view:1.5), (seen from behind, back of the head and body:1.3), "
             "the head faces away from the camera, only the back of the head and the hairline "
             "show, (facial features not visible:1.3), "
             "standing straight, solid plain light-gray studio backdrop"),
    # 【B3-②】左视（270°）单独出图，替掉"side 水平镜像"那条权宜路。理由：镜像会把
    # 交领/右衽、单侧配饰、衣摆开衩这类不对称结构整体翻反，而它们正是国风戏的身份细节。
    # 与 side 的差别只有朝向：side 写 facing left（镜头在人物右肩侧），left 写 facing right。
    "left": ("exactly one single view of one person, one figure only, no inset, no collage, "
             "full body photograph, entire body visible from head to feet, wide full-length "
             "framing, (left profile view:1.5), (facing right, 90 degree profile:1.3), "
             "standing straight, solid plain light-gray studio backdrop"),
}

# 【#391】背面必错项：实测 P30 老陈的背视图把脸转了 90° 朝镜头（连续两版），
# 正面词写"只看见后脑"压不住，必须在负向点名"背视图里出现脸"。
CHAR_VIEW_NEG_BACK = ("face visible from behind, head turned backward, looking over the "
                      "shoulder at the camera, profile face in the back view")
CHAR_VIEW_NEG = ("headshot, portrait crop, bust shot, close-up, upper body only, "
                 "cropped legs, cropped feet, two people, multiple characters, text, watermark, "
                 "clothing cutout collage, flat lay, moodboard, "
                 "mirrored prosthesis, prosthesis on both arms, asymmetric gear duplicated on "
                 "the wrong side, three legs, extra limb, tail counted as a leg, "
                 "model sheet, character sheet, turnaround, multiple views, split panels, "
                 "split screen, collage, grid layout, inset closeup, contact sheet, "
                 "convenience store interior, shop shelves, street, room interior, "
                 "background scenery, props in background")
# 单人立绘
CHAR_SINGLE_SPEC = ("single character, full body, front facing, plain background, "
                    "no other characters, no text")

# 【P44】性别锚：光写 "female"/"beautiful woman" 压不住 3D 国风底模的默认脸。
# P44 实测：苏见月槽位是 `female, senior disciple` + "beautiful woman, delicate refined
# facial features"，出图仍是与男主几乎同款的小生脸（同眉骨、同下颌、同肩宽）——
# 原因是槽位里的 `oval face, sharp features, stern expression` 与 "senior disciple"
# 一起把脸推向中性，而正向里没有任何"女性骨相"的硬词，负向也没有"男性特征"。
# 所以性别要双向钉：正向给骨相/体型词，负向点掉异性特征。
GENDER_CUES = {
    "female": ("female face, soft rounded jawline, delicate cheekbones, slender feminine "
               "figure, narrow shoulders, female body proportions"),
    "male": ("male face, defined jawline, flat chest, masculine figure, "
             "male body proportions, broader shoulders"),
}
GENDER_NEG = {
    "female": ("male, man, boy, boyish face, masculine jaw, beard, moustache, stubble, "
               "adam's apple, flat chest, broad shoulders, muscular male torso"),
    "male": ("female, woman, girl, feminine face, soft jawline, breasts, makeup, "
             "long eyelashes, slender female waist, wide hips"),
}


def gender_of(slots: dict) -> str:
    """从槽位 identity 读性别（male/female/空）。"""
    ident = str((slots or {}).get("identity") or "").strip().lower()
    if ident.startswith("female"):
        return "female"
    if ident.startswith("male"):
        return "male"
    return ""


def gender_clause(slots: dict) -> str:
    """性别正面锚（空性别返回空串）。"""
    return GENDER_CUES.get(gender_of(slots), "")


def gender_neg(slots: dict) -> str:
    """性别负面向（压掉异性骨相，空性别返回空串）。"""
    return GENDER_NEG.get(gender_of(slots), "")


# 【#388-R】风格级的"照片味"负向：正向提示词一律不写 no X（会稀释正向权重），
# 该被压掉的东西只走 negative。原来 guofeng_3d 把 "not a photograph, no real skin pores"
# 写在 style_lock 里，等于拿正向预算去说一句否定；game_cg 反过来缺这条，
# 出图跟 cinematic_film 几乎分不出来（用户拍板要加媒材锚）。
STYLE_NEG_EXTRA = {
    "guofeng_3d": ("photograph, photographic realism, film still, DSLR photo, "
                   "real skin pores, skin blemishes, live-action footage"),
    "pixar_3d": ("photograph, film still, DSLR photo, real skin pores"),
    "game_cg": ("live-action photograph, film still, DSLR photo, real skin pores, "
                "cinematic grade from a real camera, documentary footage"),
    # 【#391】黏土定格的第一批场景板出成了抛光 3D 渲染：前景"散落玩具残件"被画成
    # 亮色塑料积木块，墙面是干净的 CG 抹灰。黏土定格的反面必须点名"塑料/光滑塑胶/
    # 干净 CG 渲染"，否则 3D 族的正面词一推就回去了。
    "clay_stopmotion": ("glossy plastic toy, brightly colored plastic blocks, vinyl toy finish, "
                        "smooth airbrushed CG render, clean studio product render, "
                        "live-action photograph, film still"),
}


def style_neg_extra(preset_key: str) -> str:
    """风格级"照片味"负向词块（#388-R）。没配就回空串。"""
    return STYLE_NEG_EXTRA.get(str(preset_key or ""), "")
# 角色板（参考图提炼：主立绘+三视图+面部/妆造/饰品/服饰细节+表情集+Q版形象+配色卡）
CHAR_BOARD_SPEC = ("professional character design board layout: one large full-body main "
                   "illustration on the left, three views (front, side, back) top right, "
                   "face close-up with makeup details, four expression close-ups (neutral, "
                   "smiling, angry, surprised), hair and costume texture detail close-ups, "
                   "accessory close-ups, one chibi Q-version of the same character, "
                   "color palette swatch row, pure white background, clean sheet layout, "
                   "same character in every panel, no text, no other characters")

# 场景设计图 / 道具设计图版式（2026-11-28 用户要求：对齐 RunningHub 无限画布 RHTV 的资产范式，
# 场景不再出"单张空镜照"、道具不再出"白底单品"，一律出概念设定板/设计稿）：
#   · 一张主图占中心 + 环绕侧面视图 / 顶视图 / 材质特写面板
#   · 手绘箭头 + 手写标注 + 尺寸线 + 底部色卡
#   · 米黄纸纹底（Qwen-Image 对 parchment/annotation 响应好，实测角色设计图已成立）
# SDXL 会把这种长版式稀释（77 token 分块），所以另留一个 ~15 词的短版兜底。
SCENE_DESIGN_SPEC = ("environment design sheet, one large main establishing view of the location "
                     "occupying the center, secondary panels around it showing the same space from "
                     "a second angle and a simple top-down floor plan sketch, close-up panels of "
                     "key material, lighting and set-dressing details, thin hand-drawn arrows "
                     "connecting each detail to its place in the main view, small handwritten "
                     "annotation labels beside the panels, a short row of color swatches at the "
                     "bottom, warm beige parchment concept-board background, unoccupied space, "
                     "consistent architecture and lighting across all panels")
SCENE_DESIGN_SPEC_SHORT = ("environment design sheet, main view centered, side panels of "
                           "another angle plus floor plan and material close-ups, handwritten "
                           "labels, parchment board, unoccupied space")

PROP_DESIGN_SPEC = ("prop design sheet, one large three-quarter view of the single item "
                    "centered and dominating the sheet, smaller panels around it showing the "
                    "same item in front view, side view and top view, close-up panels of surface "
                    "ornament, carving and material texture, thin dimension lines with "
                    "measurement ticks, small handwritten annotation labels beside each panel, "
                    "a short row of color swatches at the bottom, warm beige parchment "
                    "concept-board background, consistent shape and material in every panel")
PROP_DESIGN_SPEC_SHORT = ("prop design sheet, main three-quarter view centered, front side "
                          "and top view panels, material close-ups, dimension lines, handwritten "
                          "labels, parchment board")

# —— 扁平道具设计板（2026-12-06）——
# 上面那套 PROP_DESIGN_SPEC 是"立体器物"的语汇：three-quarter view（四分之三视角）、
# surface ornament, carving（表面雕花）、dimension lines with measurement ticks（尺寸线）。
# 对"一张纸/一份名单/一张车票"这种 0.1mm 厚的扁平物件，它会把底模带到"雕花陶瓷器皿"
# 的语义空间：实测「乘客名单」出成一只带尺寸标注和色卡的古董花瓶，换 seed、加负面都无效
# —— 因为模板本身在描述一件"有体积、有雕花、要量尺寸"的东西。
# 扁平道具要的是"正面俯视摊平、纸面留白、只量边长"。
# 【2026-12-07 冒烟实测回修】上一版这里写着 "the printed layout, the handwritten rows
# and the stamp marks all clearly legible" + "small handwritten annotation labels"，
# 等于直接命令底模在纸上写满字：新项目「无赔偿免责协议」出图整张纸糊着小字。
# 现在纸面只留"浅印痕/折痕/一枚红章"，文字层交给 PIL 拼版，模型一个字都不写。
PROP_FLAT_DESIGN_SPEC = ("prop design sheet for a flat paper item, one large top-down front view "
                         "of the single sheet lying flat and centered, the sheet is left mostly "
                         "blank with only faint unreadable ink smudges, crease lines and a single "
                         "red stamp mark, no letters or numbers anywhere, a smaller inset showing "
                         "the paper edge thickness and fibre texture at a shallow angle, thin "
                         "dimension lines marking only the sheet width and height, blank label "
                         "panels beside the view, a short row of paper colour swatches at the "
                         "bottom, warm beige parchment concept-board background, identical paper "
                         "stock, same wear in every panel, flat printed artwork, no "
                         "three-dimensional body, no sculptural volume")
PROP_FLAT_DESIGN_SPEC_SHORT = ("flat paper item design sheet, one top-down front view centered, "
                               "blank sheet with faint unreadable marks and one red stamp, "
                               "no letters, paper edge and fibre inset panel, width and height "
                               "dimension lines, blank labels, parchment board, no sculptural volume")

# 【#388】有文字内容时的纸面版式：P27「排班表」的现场是——槽位给了 text_content，
# 但版式模板仍写着 "left mostly blank ... no letters or numbers anywhere"，
# 两句话直接对冲，模型只画了一块带表头的黑亮空板，剧情要读的名字一个都没有。
# 用户口径是"纸面文字直接让模型写"（#196），所以有原文时用这一版版式。
PROP_FLAT_DESIGN_SPEC_TEXT = ("prop design sheet for a flat printed paper item, one large "
                              "top-down front view of the single sheet lying flat and centered, "
                              "the sheet is matte uncoated paper, printed with sharp correctly "
                              "spelled Chinese text in aligned rows with wide clean margins, "
                              "a smaller inset showing the paper edge thickness and fibre "
                              "texture at a shallow angle, thin dimension lines marking only "
                              "the sheet width and height, blank label panels beside the view, "
                              "a short row of paper colour swatches at the bottom, warm beige "
                              "parchment concept-board background, identical paper stock, same "
                              "wear in every panel, flat printed artwork, no three-dimensional "
                              "body, no sculptural volume, no plastic, no glossy laminate, "
                              "no tablet, no screen")

# 纸面道具的"材质冲突词"：槽位里带这些说明模型被引到塑料/金属/屏幕的语义上。
# 排班表槽位原话是 "laminated plastic roster board mounted on a wall, glossy black surface"，
# 于是整块纸被画成黑亮亚克力板——判定成纸了，词还在往反方向拉。
_PAPER_CONFLICT = ("plastic", "laminated", "laminate", "acrylic", "glossy black",
                   "screen", "tablet", "metal", "aluminium", "aluminum",
                   "no readable letters", "no letters", "unreadable letters")

# 扁平道具判定词：命中即认为"这张图上该看到的是一张平面的纸/卡/票/照片"，
# 而不是一只有体积的器物。刻意不收 bottle/bag/box 这类本身有立体的形状词之外的东西。
FLAT_PROP_WORDS = (
    "paper", "sheet", "list", "document", "documents", "letter", "note", "notes",
    "ticket", "card", "photo", "photograph", "polaroid", "book", "booklet", "notebook",
    "manuscript", "map", "poster", "form", "ledger", "receipt", "newspaper", "flyer",
    "certificate", "manifest", "roster", "page", "leaflet", "sticker", "label",
)
# 反例：出现这些说明是"纸做的东西但本身是立体/被装裱"，别按扁平处理
FLAT_PROP_EXCLUDE = ("bookend", "bookshelf", "bottle", "bag", "box", "case", "frame",
                     "album", "chest", "stand", "holder")

# —— 硬质卡片类（2026-12-16，#285）——
# 工牌/门禁卡/证件/银行卡这类"平的但不是纸"：判进纸类会把它们按"纸张样张"出图
# —— 提示词写 "the sheet is printed with Chinese text ... arranged in aligned rows"，
# 模型就给一张**印着"条目/内容"表格的卡片**（P14 s5 特写镜直接把这表格当画面）。
# 卡片要的是正面证件版式（照片框 + 姓名 + 编号 + 部门）与背面（磁条/条码），
# 且不许出现样张、色卡、羊皮纸底、尺寸线。
CARD_PROP_WORDS = ("工牌", "门禁卡", "工作证", "员工证", "学生证", "身份证", "证件",
                   "通行证", "银行卡", "信用卡", "会员卡", "名片", "驾照", "驾驶证",
                   "id card", "id badge", "badge", "access card", "credit card",
                   "bank card", "business card", "passport", "driver licence",
                   "driver license", "key card")
# 反例：写着"卡"但其实是纸片/票券，仍按纸类走
CARD_PROP_EXCLUDE = ("卡纸", "卡片纸", "paper", "sheet")


def is_card_prop(name: str = "", subject: str = "", details: str = "") -> bool:
    """道具是不是"硬质卡片"（工牌/证件/银行卡…）：平的，但不是纸。"""
    import re as _re
    blob = " ".join(str(x or "") for x in (name, subject, details)).lower()
    if not blob.strip():
        return False
    if any(_re.search(rf"\b{_re.escape(w)}\b", blob) for w in CARD_PROP_EXCLUDE):
        return False
    return any(w in blob for w in CARD_PROP_WORDS)


# —— 服装 / 服饰类（2026-12-18）——
# 角色板上的「服装分层拆解」格挪到道具域后，服装作为一类道具出现（可以独立重渲、
# 独立改字、被分镜按道具引用）。它不是"器物"也不是"纸面"，要走平铺 + 正背两面 +
# 面料微距的服饰版式，否则会被器物语汇画成雕花摆件。
COSTUME_PROP_WORDS = ("服装", "服饰", "戏服", "长袍", "礼袍", "法袍", "披风", "斗篷",
                      "裙", "长裙", "礼服", "旗袍", "汉服", "制服", "西装", "套装",
                      "外套", "大衣", "风衣", "衬衫", "铠甲", "甲胄", "战甲", "道袍",
                      "头冠", "发冠", "靴", "绣鞋", "costume", "garment", "robe", "gown",
                      "dress", "cloak", "cape", "hanfu", "uniform", "suit", "jacket",
                      "coat", "armor", "armour", "veil", "headdress", "boots")
# 反例：写着"裙/袍"但不是身上穿的（裙摆石阶、旗袍店招牌之类）
COSTUME_PROP_EXCLUDE = ("纹", "pattern", "motif", "招牌", "sign", "图", "画")


def is_costume_prop(name: str = "", subject: str = "", details: str = "") -> bool:
    """道具是不是「服装/服饰」：走道具设计图的服饰版式（平铺 + 正背 + 面料）。"""
    blob = " ".join(str(x or "") for x in (name, subject, details)).lower()
    if not blob.strip():
        return False
    if any(w in blob for w in COSTUME_PROP_EXCLUDE):
        return False
    return any(w in blob for w in COSTUME_PROP_WORDS)


def _cjk_paper_name(name: str):
    """中文名本身是否有"纸面"语义 → True / False / None（名字里没有汉字时返回 None）。

    【#355 P22 现场】英文槽位判纸会误伤：
      · 双卡收录机 subject 里写了 "a crumpled paper sleeve partially protruding"
        → 命中 `paper`，收录机被判成纸 → 生成 paper_spec + text_content="双卡收录机"，
        出图有往机身上写道具名的风险；
      · 吉他背带 subject 里的 "label / patch" 同理，最后连 text_content="吉他背带"
        都被当成纸面要写的字，s10 的纸片文字里就混进了"吉他背带"四个字。
    中文道具名是**人写的、语义最准的一槽**，所以：名字有汉字时以名字为准，
    英文 subject/details 只在没有中文名（或中文名判不出）时兜底。
    """
    n = (name or "").strip()
    if not n or not any("\u4e00" <= c <= "\u9fa5" for c in n):
        return None
    # 【#388】"表"这类字既是纸（排班表/值班表）也是硬物（手表/电表）。
    # 先排硬物，再判纸——否则 P27 的「排班表」被判成非纸，出成一块黑亮塑料板
    # （道具板标题写着"排班表"，画面却是一片不可读的黑面，剧情完全读不到）。
    if any(t in n for t in NONPAPER_NAME_ZH):
        return False
    if any(t in n for t in PAPER_NAME_ZH):
        return True
    if n.endswith("卡"):
        return True
    return False


# 纸面类中文名token（判"这个名字是不是纸/卡/册/票据"）
PAPER_NAME_ZH = (
    "纸", "信封", "信纸", "信件", "条子", "字条", "纸条", "名单", "清单", "单子", "单据",
    "车票", "门票", "发票", "票据", "票", "证件", "执照", "证", "册", "簿", "本子", "日记",
    "笔记", "账本", "账页", "书页", "页", "报纸", "海报", "告示", "公告", "招贴", "传单",
    "启事", "通知", "地图", "图纸", "图样", "照片", "相片", "牌", "匾", "签名", "帖", "符",
    "状纸", "稿纸", "手稿", "协议", "契约", "合同", "函", "卷宗", "卷", "笔录", "菜单",
    "乐谱", "曲谱", "字据", "借条", "收据", "回执", "便签", "便条", "贴纸", "标签",
    "说明书", "手册", "竹简", "帛书", "绢帛", "婚书", "证书", "书信", "手书", "遗书", "血书",
    # 【#388】表格类：P27 的「排班表」不在表里，被判成非纸 → 出成黑亮塑料板。
    "表", "表格", "报表", "表单", "台账", "名册", "花名册", "记录", "签到", "考勤",
    "档", "档案", "值班", "排班", "日程", "工单", "报价", "病历", "处方", "工资条",
    # 【#388】纸片类：P27 的「画片」（撕破的画心残片）判成非纸，纸面文字没注入 → 出成空白纸。
    "画片", "纸片", "残页", "残片", "画纸", "卡片", "相纸", "底片",
)

# 名字里带"表/单/牌"但本体是硬件的，必须先排除（否则手表、电表会被当成纸）
NONPAPER_NAME_ZH = ("手表", "怀表", "秒表", "电表", "水表", "气表", "仪表", "钟表",
                    "表壳", "表带", "表盘", "表链", "温度计", "血压计")


def is_flat_prop(subject: str = "", details: str = "", name: str = "") -> bool:
    """道具是不是"扁平纸面类"（纸/卡/票/照/书页/地图）。

    只看 subject/details/name 三个槽位，不看 purpose/interaction——
    purpose 里常出现 "marks the name on the manifest" 这种"引用别的道具"的句子，
    拿它判定会把圆珠笔、匕首也判成纸。
    """
    blob = " ".join(str(x or "") for x in (subject, details, name)).lower()
    if not blob.strip():
        return False
    # 【#355】中文名有汉字时以名字为准（见 _cjk_paper_name 的现场说明）
    _by_name = _cjk_paper_name(name)
    if _by_name is not None:
        return _by_name
    import re as _re
    # 【2026-12-09 坑】反例原来是 `w in blob` 子串匹配，"standard A5 paper" 里的
    # "standard" 命中 "stand"，把一张标准纸判成非扁平 → 正反面样张不出、又退回
    # 单行 text_strip（多行即崩）。反例也必须是整词。
    if any(_re.search(rf"\b{_re.escape(w)}s?\b", blob) for w in FLAT_PROP_EXCLUDE):
        return False
    return any(_re.search(rf"\b{_re.escape(w)}\b", blob) for w in FLAT_PROP_WORDS)

# 设计图负向：拦"多物件重复/两套主角"和"衣物目录拼贴"。
# 注意不能把裸 text 放进来——设计图本来就要写标注（与角色设计图同一处理）。
DESIGN_SHEET_NEG = ("two different objects, duplicated main object, clone of the same item "
                    "twice, product catalog grid, clothing catalog, lookbook spread, "
                    "watermark, cropped dimension line, empty white margin, square canvas")

# 从提示词里剥掉设计图版式（分镜/镜头复用场景概念时用：
# 版式词进了首帧提示词会把镜头画成设定板）。
def strip_design_spec(text: str) -> str:
    t = text or ""
    for spec in (SCENE_DESIGN_SPEC, PROP_DESIGN_SPEC,
                 SCENE_DESIGN_SPEC_SHORT, PROP_DESIGN_SPEC_SHORT,
                 PROP_FLAT_DESIGN_SPEC, PROP_FLAT_DESIGN_SPEC_SHORT):
        t = t.replace(spec, "")
    return ", ".join(x.strip() for x in t.split(",") if x.strip())


# 场景（空镜）规格 —— 2026-11-23 改为"纯正向空场表述"：
# SDXL 对正向否定句（no people / no human figure）几乎不响应，反而会因 "people" 这个词
# 把人物拉进画面（实测「废弃矿洞」出成少女侧身像）。人形排除一律交给 NEGATIVE_ENV 负向词。
SCENE_EMPTY_SPEC = ("unoccupied interior space, empty set, environment concept art, "
                    "wide establishing shot, clear foreground-midground-background layers, "
                    "high detail")

# 道具（白底单品）规格 —— 同理只留正向：单品、居中、纯白底、柔光
PROP_SPEC = ("single product shot, one isolated item, centered composition, "
             "seamless pure white studio background, soft top light with subtle contact shadow, "
             "macro material detail")

# 2026-11-22 强化（hyper-realism 方法论）：去掉泛化赞美词（masterpiece/8K 类只抬高饱和度
# 与塑料感），换成摄影机/材质语言——给模型"怎么拍"而不是"拍得好"。
QUALITY_SUFFIX = ("natural texture, authentic detail, subtle film grain, realistic fabric "
                  "weight, visible pores and flyaway hairs, natural color grade, "
                  "unretouched look, restrained rendering")

# 无人像画质尾巴（场景/道具/空镜专用）：去掉了 pores and flyaway hairs / fabric weight
# ——皮肤毛孔+发丝是"这里有人"的最强诱导词，实测场景/道具出人形的主因之一。
QUALITY_SUFFIX_ENV = ("natural texture, authentic detail, subtle film grain, "
                      "natural color grade, unretouched look, restrained rendering")

# ---------- 活人感机制（去 AI 塑料感） ----------
# 依据：生活化瑕疵 + 真实光影 + 非模板姿态 + 10%微调 + 规避过度渲染
STYLE_FAMILY = {
    "photoreal": "photo", "cinematic_film": "photo", "hk_retro": "photo",
    "film_noir": "photo", "jp_fresh": "photo", "fashion_edito": "photo",
    "documentary": "photo", "cyberpunk": "photo", "steampunk": "photo",
    "anime_2d": "anime", "anime_soft": "anime", "ghibli": "anime", "manga_bw": "anime",
    "korean_webtoon": "anime", "american_comic": "anime", "chibi_q": "anime",
    "disney_2d": "anime", "pixel_art": "anime",
    "pixar_3d": "3d", "guofeng_3d": "3d", "game_cg": "3d", "low_poly": "3d",
    "synthwave": "3d",
    "guofeng_ink": "paint", "gongbi": "paint", "xianxia": "paint", "guochao": "paint",
    "ukiyoe": "paint", "thick_paint": "paint", "watercolor": "paint",
    "oil_painting": "paint", "flat_vector": "paint", "fantasy_art": "paint",
    # 风格库扩充（2026-11-28）：不登记会落到 anime 兜底，质感尾词/负向会串味
    "anime_thick": "paint", "guoman": "anime", "anime_90s": "anime",
    "illustrious": "anime",
    "shonen": "anime",
    "colored_pencil": "paint", "charcoal": "paint", "marker_sketch": "paint",
    "riso_print": "paint", "linocut": "paint", "paper_cut": "paint", "gouache": "paint",
    "blind_box": "3d", "clay_stopmotion": "3d", "plush_toy": "3d", "voxel": "3d",
    "iso_25d": "3d", "mecha_hard": "3d", "y2k_gloss": "3d", "vaporwave": "3d",
    "dark_gothic": "paint", "wasteland": "photo",
    "blueprint": "paint", "tech_wire": "3d", "glass_neon": "3d",
}

IMPERFECTION = {
    "photo": ("natural skin texture with subtle pores and fine blemishes, "
              "slightly asymmetric facial features, a few stray hairs out of place, "
              "faint nasolabial and under-eye detail, tiny fabric wrinkles, "
              "slight uneven makeup, natural skin shine"),
    "anime": ("hand-drawn line weight variation, slight color bleeding at edges, "
              "subtle paper grain, imperfect brush edges, small proportion quirks"),
    "3d": ("subtle surface imperfections, micro scratches and wear, "
           "slight asymmetry in features, soft ambient occlusion, "
           "non-uniform material response"),
    "paint": ("visible brush texture, uneven pigment density, canvas grain, "
              "slightly imperfect outlines, hand-painted irregularities"),
}

# 身份安全版：只保留“质感层”瑕疵，不动五官与脸型（用于三视图/角色板，跨集一致优先）
IMPERFECTION_SAFE = {
    "photo": ("natural skin texture with visible pores, fine fabric wrinkles, "
              "slight uneven makeup, a few stray hairs"),
    "anime": "hand-drawn line weight variation, subtle paper grain",
    "3d": "subtle surface imperfections, soft ambient occlusion",
    "paint": "visible brush texture, canvas grain",
}

PHYSICAL_LIGHT = {
    "photo": ("physically plausible lighting: single dominant practical light source "
              "matching the location, realistic falloff, soft natural shadow edges, "
              "mixed color temperature between key and ambient, no studio rim light"),
    "anime": "lighting consistent with the location, soft ambient bounce, simple cast shadows",
    "3d": ("lighting consistent with the location, soft global illumination, "
           "believable shadow softness, no overdone rim glow"),
    "paint": "lighting consistent with the location, painterly light direction, soft value shifts",
}

NATURAL_POSE = ("captured mid-action, natural off-balance stance, asymmetric shoulders, "
                "relaxed irregular hand gestures, candid unposed moment, "
                "gaze slightly off-camera, believable body weight shift")

ANTI_OVER_RENDER_POS = ("unretouched photography feel, natural contrast, "
                        "restrained highlights, matte midtones, no plastic gloss")
ANTI_OVER_RENDER_NEG = ("over-sharpened, hdr halo, oversaturated, plastic skin, waxy skin, "
                        "airbrushed, poreless glass skin, beauty filter, instagram filter, "
                        "cgi plastic look, 3d render look, flawless doll face, dead glassy eyes, "
                        "glossy over-polished, perfect symmetry, "
                        "stiff symmetrical pose, mannequin posture, t-pose, "
                        "perfectly centered portrait")


def style_family(preset_key: str) -> str:
    return STYLE_FAMILY.get(preset_key, "anime")


# ---------- 质感尾巴 / 去过度渲染词按族分支（2026-11-26 修复角色不一致） ----------
# 现场事故：项目风格锁是 guofeng_3d（3D 国风），但拼出的 prompt 同时含
#   ① 正向无条件注入的 "subtle film grain / realistic fabric weight / visible pores /
#      unretouched photography feel"（写实摄影词）
#   ② 负向无条件注入的 "cgi plastic look / 3d render look / plastic skin / waxy skin"
#   → 两套词把 3D 国风硬拽成写实电影风，s1 出"写实中年学者"、s2 出"不属于角色板的仙侠脸"。
# 修法：三条尾巴全部按风格族取值，3D/动漫/绘画族禁入写实摄影词，负向也禁"反 CGI"词，
# 反而把 "photographic realism / live-action photo" 加进它们的负向。
_QUALITY_BY_FAM = {
    "photo": QUALITY_SUFFIX,
    "3d": ("clean CG surface with subtle micro-imperfections, physically based shading, "
           "subsurface scattering on skin, soft global illumination, "
           "accurate material response, crisp silhouette, high detail"),
    "anime": ("clean line art, cel shading with soft gradation, consistent flat colors, "
              "crisp silhouette, high detail"),
    "paint": ("layered brushwork, pigment variation, canvas texture, painterly detail"),
}

# 无人画面版（场景/道具/空镜）：去掉一切"这里有人"的皮肤/发丝诱导词
_QUALITY_ENV_BY_FAM = {
    "photo": QUALITY_SUFFIX_ENV,
    "3d": ("clean CG surface, physically based shading, soft global illumination, "
           "accurate material response, crisp detail"),
    "anime": "clean line art, consistent flat colors, crisp detail",
    "paint": "layered brushwork, canvas texture, painterly detail",
}

_ANTI_POS_BY_FAM = {
    "photo": ANTI_OVER_RENDER_POS,
    "3d": ("consistent global illumination, believable specular response, "
           "restrained highlights, matte-to-glossy material contrast"),
    "anime": "consistent shading direction, restrained highlights, clean color separation",
    "paint": "consistent light direction, restrained highlights, painterly value structure",
}

# 【#391】"去过度渲染"正向词里的 "believable specular response / matte-to-glossy"
# 是往"有高光的干净材质"上引的；黏土定格要的是**哑光、有手印、有实拍灯影**。
# 预设级覆盖（未列的风格继续吃族兜底）。
_ANTI_POS_OVERRIDE = {
    "clay_stopmotion": ("practical miniature lighting, hard small-source shadows, "
                        "matte surface response with no glossy sheen, real dust in the air"),
}

_ANTI_NEG_BY_FAM = {
    "photo": ANTI_OVER_RENDER_NEG,
    "3d": ("over-sharpened, hdr halo, oversaturated, airbrushed, beauty filter, "
           "instagram filter, photographic realism, live-action photo, film grain noise, "
           "deformed face, asymmetric eyes, extra limbs, bad hands, blurry, low detail"),
    "anime": ("photographic realism, live-action photo, film grain noise, muddy colors, "
              "sketchy messy lines, deformed face, extra limbs, bad hands, blurry, low detail"),
    "paint": ("photographic realism, live-action photo, muddy colors, deformed face, "
              "extra limbs, bad hands, blurry, low detail"),
}


# 分镜镜头专用精简版（2026-11-27）：只留"材质/渲染色"锚点。
# 分镜首帧本来就 1900+ 字，画质尾巴再堆 7-8 段会把服装与动作词挤出注意力；
# 实测同一角色 13 镜出现 4 套不同衣服，画质词稀释是主因之一。
_SHOT_QUALITY_BY_FAM = {
    "photo": "natural texture, authentic detail, natural color grade",
    "3d": "clean CG surface, physically based shading, crisp silhouette",
    "anime": "clean line art, flat colors, crisp silhouette",
    "paint": "layered brushwork, painterly detail",
}

# 预设级画质尾覆盖（2026-12-06 风格矩阵自测暴露）
# ----------
# paint 族 20 个风格统一吃 "layered brushwork, canvas texture, painterly detail"，
# 这是油画/厚涂的载体描述。套到别的画种上会和它自己的专属词库直接对打：
#   flat_vector 正向 "solid unmodulated color fills" ← 撞 → 尾巴 "layered brushwork"
#   charcoal    正向 "grainy paper tooth"           ← 撞 → 尾巴 "canvas texture"
# 所以按"这一画种真实落在什么载体上"给独立尾巴（human / env / shot 三态）。
# 只覆盖载体确实不对的画种；油画、厚涂、奇幻概念、暗黑、修仙保持族兜底。
_QUALITY_OVERRIDE: dict[str, dict[str, str]] = {
    # 【#391】黏土定格吃 3D 族的 "clean CG surface / physically based shading /
    # subsurface scattering"，那句"干净 CG 表面"与手捏黏土正好相反——P30 首轮
    # 角色板/道具板上都在往光滑 CG 玩具上跑。三态（人/无人/分镜）全部换成媒材词。
    "clay_stopmotion": {
        # 【#391 第二轮】P30 s2 首帧出一颗"大头娃娃"（头顶到脚只有 3 个头高），
        # 定格语汇天生带 Aardman 式漫画比例先验。人形比例必须写成正向数字约束，
        # 负向在 Qwen 通道是 ConditioningZeroOut，写 chibi 等于没写。
        "human": ("hand-sculpted plasticine figure with adult human proportions, "
                  "head about one seventh of the figure height, matte clay surface with "
                  "fingerprints and tool marks, practical miniature set lighting"),
        "env": ("hand-sculpted plasticine miniature set, matte clay surfaces with fingerprints "
                "and tool marks, practical miniature set lighting, real dust and wear"),
        "shot": ("adult human proportions, head about one seventh of the figure height, "
                 "matte plasticine clay surface, visible fingerprints and tool marks"),
    },
    "flat_vector": {
        "human": "crisp vector edges, flat unmodulated color, clean shapes",
        "env": "crisp vector edges, flat color blocks",
        "shot": "crisp vector edges, flat colors",
    },
    "charcoal": {
        "human": "paper tooth grain, smudged charcoal tone, high contrast darks",
        "env": "paper tooth grain, smudged charcoal tone, high contrast darks",
        "shot": "paper tooth grain, charcoal tone",
    },
    "colored_pencil": {
        "human": "waxy pencil grain, layered hatching, paper tooth",
        "env": "waxy pencil grain, layered hatching, paper tooth",
        "shot": "waxy pencil grain, paper tooth",
    },
    "marker_sketch": {
        "human": "smooth marker bleed, sketchbook paper, clean line weight",
        "env": "smooth marker bleed, sketchbook paper",
        "shot": "marker bleed, sketchbook paper",
    },
    "watercolor": {
        "human": "wet-on-wet paper bloom, soft pigment bleed, cold-press paper",
        "env": "wet-on-wet paper bloom, soft pigment bleed, cold-press paper",
        "shot": "wet paper bloom, pigment bleed",
    },
    "gouache": {
        "human": "matte pigment granulation, paper tooth, opaque even coverage",
        "env": "matte pigment granulation, paper tooth",
        "shot": "matte pigment, paper tooth",
    },
    "riso_print": {
        "human": "coarse halftone dot grain, slight ink misregistration",
        "env": "coarse halftone dot grain, slight ink misregistration",
        "shot": "halftone dot grain",
    },
    "linocut": {
        "human": "carved ink grain, printmaking paper, bold ink coverage",
        "env": "carved ink grain, printmaking paper",
        "shot": "carved ink grain",
    },
    "paper_cut": {
        "human": "paper fiber texture, crisp cut edges, layered drop shadow",
        "env": "paper fiber texture, crisp cut edges, layered drop shadow",
        "shot": "paper fiber texture",
    },
    "ukiyoe": {
        "human": "woodblock ink grain, washi paper fiber, flat color planes",
        "env": "woodblock ink grain, washi paper fiber, flat color planes",
        "shot": "woodblock ink grain, washi fiber",
    },
    "gongbi": {
        "human": "fine even brushwork, mineral pigment sheen, silk-like surface",
        "env": "fine even brushwork, mineral pigment sheen",
        "shot": "fine brushwork, mineral pigment",
    },
    "guochao": {
        "human": "saturated flat poster color, clean graphic edges",
        "env": "saturated flat poster color, clean graphic edges",
        "shot": "flat poster color, clean edges",
    },
    "blueprint": {
        "human": "precise thin linework, cyanotype paper, no shading",
        "env": "precise thin linework, cyanotype paper, no shading",
        "shot": "precise linework, cyanotype",
    },
    "guofeng_ink": {
        "human": "xuan paper fiber, ink diffusion edge, dry brush texture",
        "env": "xuan paper fiber, ink diffusion edge, dry brush texture",
        "shot": "xuan paper, ink diffusion",
    },
    "fashion_edito": {
        # photo 族的"unretouched / natural color grade"与时尚大片的精修诉求相反；
        # 但也不能写死"棚拍光"，否则夜景/外景镜头被改成摄影棚
        "human": "editorial magazine finish, controlled highlights, fine skin retouch",
        "env": "editorial magazine finish, controlled highlights",
        "shot": "editorial finish, controlled highlights",
    },
}


# 场景资产图允许吃"特效词"的白名单（2026-12-06）
# ----------
# assemble_scene_prompt 早先给场景吃 style+atmosphere+fx 全量。问题：动作类风格的
# fx 是"给镜头用的动态词"（shonen 的 radial speed lines / impact sparks /
# energy burst shockwaves），灌进一张空镜概念图，模型直接凭空造一个角色在画面里
# 爆发——实测夜间公交站被画成冲出画面的机甲人。
# 只放行"材质/介质型"特效（雾、光斑、网点、辉光、网点偏移、纸纹），凡是
# 速度线/冲击/爆裂/剑气一类"必须有动作者"的特效，留给分镜镜头。
_SCENE_FX_OK = {
    "vaporwave", "synthwave", "tech_wire", "glass_neon", "y2k_gloss", "pixel_art",
    "voxel", "low_poly", "riso_print", "linocut", "paper_cut", "blueprint",
    "guofeng_ink", "guochao", "mecha_hard", "plush_toy", "gongbi", "charcoal",
    "colored_pencil", "marker_sketch", "watercolor", "gouache", "oil_painting",
    "flat_vector", "fantasy_art", "photoreal", "dark_gothic", "wasteland",
}


def _scene_vocab(preset_key: str) -> str:
    """场景资产图的词库取法：白名单外只取 style+atmosphere，不吃 fx。"""
    from .style_vocab import style_vocab_positive
    kinds = ("style", "atmosphere", "fx") if preset_key in _SCENE_FX_OK \
        else ("style", "atmosphere")
    return style_vocab_positive(preset_key, kinds=kinds)


# ---------- 【#284】场景资产的"媒材锁"：光有正向画风词压不住写实 ----------
# 现场（P13 s18/s19、P14 场景板主格）：anime_2d 项目的场景主图出成 UE5/写实渲染，
# 空镜首帧以它为底图，于是同一集里角色是动漫、场景是照片。正向风格锁已经在句首
# （#280c）仍然无效——环境类底模对"雨夜街道、湿地反光、高对比阴影"的写实先验
# 极强，必须用**媒材负向**把它按住（角色板一直没这问题，因为它不提这些词）。
_MEDIUM_NEG_BY_FAM = {
    "anime": ("3d render, cgi render, unreal engine 5, octane render, ray tracing, "
              "photorealistic photograph, hyperrealistic, architectural visualization, "
              "3d screenshot, rendered mesh, subsurface scattering skin"),
    "paint": ("3d render, cgi render, unreal engine 5, photorealistic photograph, "
              "hyperrealistic, 3d screenshot, rendered mesh"),
    "3d": "",
    "photo": "",
}
_MEDIUM_POS_BY_FAM = {
    # 【#284b】Qwen 模板的负向是 ConditioningZeroOut（cfg 2.5 下等于不做负向），
    # 所以媒材只能靠正向反复重申：把"线稿"这个最能让观众一眼认出是动画的特征写实，
    # 并明确"不是照片/不是 3D 渲染"（正向句里否定，模型也吃）。
    "anime": ("2D anime background art, japanese animation background painting, "
              "cel-shaded with visible ink lineart outlines on every edge, "
              "flat color areas with minimal gradients, illustrated artwork, "
              "not a photograph, not a 3d render"),
    "paint": "hand-painted illustration background, brushwork visible, not a photograph",
    "3d": "",
    "photo": "",
}


def medium_neg(preset_key: str) -> str:
    """场景/环境类资产的媒材负向（非写实族才有内容）。"""
    return _MEDIUM_NEG_BY_FAM.get(style_family(preset_key), "")


def medium_pos(preset_key: str) -> str:
    """场景/环境类资产的媒材正向锚（贴在风格锁后面再强调一次）。"""
    return _MEDIUM_POS_BY_FAM.get(style_family(preset_key), "")


def quality_suffix(preset_key: str, human: bool = True, compact: bool = False,
                   beauty: str = "") -> str:
    """按风格族取质感尾巴。human=False 用无人版（场景/道具/空镜）。
    compact=True 返回分镜镜头用精简版（分镜提示词已很长，画质词只留锚点）。

    预设级覆盖优先（2026-12-06）：paint 族的"油画三件套"套到非油画画种上会
    与专属词库对打，见 _QUALITY_OVERRIDE。

    `beauty`（#307）：颜值档。glow/fresh 会摘掉"细斑 / 妆不匀"这类减分项
    （`beauty.quality_fix`），raw 完全保持旧行为。"""
    ov = _QUALITY_OVERRIDE.get(preset_key)
    if ov:
        txt = ov["shot" if compact else ("human" if human else "env")]
    elif compact:
        txt = _SHOT_QUALITY_BY_FAM[style_family(preset_key)]
    else:
        txt = (_QUALITY_BY_FAM if human else _QUALITY_ENV_BY_FAM)[style_family(preset_key)]
    if beauty:
        from .beauty import quality_fix
        txt = quality_fix(beauty, txt, human=human)
    return txt


def anti_over_render_neg(preset_key: str, beauty: str = "") -> str:
    """按风格族取"去过度渲染"负向词。3D/动漫族不得含 cgi/3d render 类词。

    `beauty`（#307）：photo 族原本把 `beauty filter / flawless doll face /
    poreless glass skin / airbrushed / dead glassy eyes` 全列为负向——本意是防塑料感，
    实际效果是**禁止好看的脸**。glow/fresh 档把这些词摘掉（塑料感仍由
    `plastic skin / waxy skin / over-sharpened` 守住）；raw 档原样返回。"""
    txt = _ANTI_NEG_BY_FAM[style_family(preset_key)]
    if beauty:
        from .beauty import neg_clean
        txt = neg_clean(beauty, txt)
    return txt


# ---------- 单时刻化（2026-11-26 修复首帧上下分格/双人复制） ----------
# 现场：s1 的 subject_action 是 "clutches it tightly to his chest before dropping it
# when he falls"——一句话里塞了"抓在胸口"和"跌倒掉落"两个时刻，SDXL 直接把画面画成
# 上下两格（两组同样的脸）。首帧只能是一个瞬间，动作演变交给 video_prompt。
_DUAL_MOMENT_RE = re.compile(
    r"\s*(?:,\s*)?(?:before|after|then|and then|until|later|afterwards)\s+", re.I)


def single_moment(text: str) -> str:
    """把"前一刻…然后…"的双动作描述截成单一瞬间（取第一段）。"""
    t = _clean(text or "")
    if not t:
        return t
    head = _DUAL_MOMENT_RE.split(t, maxsplit=1)[0].strip(" ,")
    return head or t


# ---------- 风格锁按资产类型适配 ----------
# 实测坑：photoreal 的 style_lock 是人像摄影模板（85mm 人像、皮肤毛孔、发丝、
# 柔光箱打脸光），直接套在道具上时"勺子"这种弱主体词被人像词堆淹没，
# SDXL 直接产出人脸特写（道具墙"勺子→人脸"事故）。道具必须用静物摄影版，
# 场景必须用环境摄影版——人像专用词一律不得进入非角色资产。
_PORTRAIT_ONLY_RE = re.compile(
    r"portrait photography|skin texture and pores|realistic hair strands|softbox lighting", re.I)

# ---------- 非角色资产的人像词语块剔除（2026-11-23 #84） ----------
# 事故：场景「2-1-青云界·废弃矿洞」出成二次元少女侧身像、道具「系统提示框」出成少女+悬浮框。
# 提示词主体词齐全、也带了空镜约束，真正的源头是风格锁里的人像词——
#   anime_2d: expressive detailed eyes（"在画眼睛"=画人）
#   guofeng_3d: oriental stylized characters / smooth glossy skin / hanfu cloth simulation
#   korean_webtoon: tall elegant figures, porcelain skin
#   pixar_3d: subsurface skin scattering；chibi_q: big head small body
# 这些词在角色上是对的，落到场景/道具上就把人形拽进画面。这里逐词块剔除，只留画风与光效。
_CHAR_WORD_RE = re.compile(
    r"(expressive|detailed)\s+(eyes?|faces?)|"
    r"(stylized\s+)?\bcharacters?\b|character design|"
    r"(smooth\s+)?glossy skin|porcelain skin|skin texture|skin pores?|"
    r"subsurface skin scattering|"
    # 服饰词必须带词边界：裸 dress 会连 set dressing / address 一起吃掉，
    # 场景锁里的 "set dressing"（置景）是正当词，被剔掉后场景就没有陈设细节了
    r"hanfu|cloth simulation|\bcostumes?\b|\boutfits?\b|\bclothing\b|\bdress(?:es)?\b|"
    r"(tall\s+)?elegant figures?|big head small body|"
    r"facial features|beautiful face|handsome|"
    r"\bperson\b|\bpeople\b|\bhuman\b|portrait|silhouette|hair strands?", re.I)

# 剔除人像词后，按"资产类型 + 风格族"补回画风锚词（防止锁变得没有画风倾向）
ENV_LOCK_TAIL = {
    "scene": {
        "photo": "environmental photography, wide establishing view, natural location lighting",
        "anime": "anime background art, cel-shaded environment painting, detailed background scenery",
        "3d": ("stylized 3D animation render, toon-shaded 3D environment, "
               "clean stylized geometry, carved ornament detail, physically based materials, "
               "volumetric lighting, set dressing"),
        "paint": "painterly environment painting, atmospheric perspective, visible brush texture",
    },
    "prop": {
        "photo": "product still life, macro material detail, natural location lighting",
        "anime": "anime object illustration, cel-shaded still object, thin clean lineart",
        "3d": ("stylized 3D animation asset, toon-shaded 3D object, clean stylized geometry, "
               "physically based materials, soft studio lighting"),
        "paint": "painterly object study, visible brush texture, even value shifts",
    },
}

PROP_PHOTO_LOCK = ("photorealistic product photography, 60mm macro lens, studio softbox lighting, "
                   "raw photo, film grain")
SCENE_PHOTO_LOCK = ("photorealistic environmental photography, wide angle lens, natural location "
                    "lighting, raw photo, film grain")

# 预设级场景/道具画风锚覆盖（2026-12-06 风格矩阵自测暴露）
# ----------
# paint 族 20 个风格统一补 "painterly environment painting, atmospheric perspective,
# visible brush texture"。这对油画/厚涂对，对扁平矢量是灾难：实测 flat_vector 的
# 场景串里同时出现 "flat vector illustration, solid color fills" 与 "visible brush
# texture"，出图直接糊成建筑效果图，既不扁平也不矢量。
# 载体不同的画种在这里给各自的话术；未列的风格继续吃族兜底。
_CARRIER_TAIL = {
    # 【#391】3D 族的载体话术（"stylized 3D animation render / toon-shaded 3D
    # environment / clean stylized geometry / physically based materials"）套在黏土定格上
    # 会把微缩手工场景拉成光滑 CG 场景。黏土的载体是"手捏的微缩布景 + 实拍灯光"。
    "clay_stopmotion": {
        "scene": ("hand-sculpted plasticine miniature set, matte clay surfaces with fingerprints "
                  "and tool marks, practical miniature set lighting, real dust and wear, "
                  "everything in the set made of clay, wood and cloth"),
        "prop": ("hand-sculpted plasticine prop, matte clay surface with fingerprints and tool "
                 "marks, slightly uneven hand-cut edges, made of clay, wood and cloth"),
    },
    "flat_vector": {
        "scene": "flat color poster layout, hard graphic edges, no texture grain",
        "prop": "flat vector product illustration, solid fills, no texture grain",
    },
    "charcoal": {
        "scene": "charcoal tonal rendering on grainy paper, smudged masses",
        "prop": "charcoal object study on grainy paper",
    },
    "colored_pencil": {
        "scene": "colored pencil rendering, visible paper tooth",
        "prop": "colored pencil object study, waxy grain",
    },
    "marker_sketch": {
        "scene": "marker rendering, translucent overlaps on sketchbook paper",
        "prop": "marker object sketch, sketchbook paper",
    },
    "watercolor": {
        "scene": "watercolor wash landscape, wet bleeding pigment",
        "prop": "watercolor object study, wet wash",
    },
    "gouache": {
        "scene": "opaque gouache painting, matte pigment layers",
        "prop": "gouache object study, matte pigment",
    },
    "riso_print": {
        "scene": "risograph poster print, halftone dots, spot ink",
        "prop": "risograph print object, halftone dots",
    },
    "linocut": {
        "scene": "relief print landscape, carved ink blocks",
        "prop": "relief print object, carved ink",
    },
    "paper_cut": {
        "scene": "paper collage landscape, layered cut shapes",
        "prop": "paper craft object, layered cut paper",
    },
    "ukiyoe": {
        "scene": "ukiyo-e woodblock landscape, flat color planes",
        "prop": "ukiyo-e woodblock object, flat ink",
    },
    "gongbi": {
        "scene": "gongbi fine-brush landscape, mineral pigment",
        "prop": "gongbi fine-brush object study",
    },
    "guochao": {
        "scene": "guochao poster illustration, auspicious graphics",
        "prop": "guochao illustrated object, bold outline",
    },
    "blueprint": {
        "scene": "technical blueprint layout, line drawing only",
        "prop": "technical blueprint of the object",
    },
    "guofeng_ink": {
        "scene": "chinese ink wash landscape, xuan paper",
        "prop": "ink wash object study, xuan paper",
    },
}


def _env_lock(lock_text: str) -> str:
    """逐词块剔除人像词（眼睛/皮肤/发丝/服饰/人物），保留画风与光效词块。"""
    keep = [c.strip() for c in lock_text.split(",")
            if c.strip() and not _CHAR_WORD_RE.search(c)
            and not _ROBE_RE.search(c) and not _SKY_ALWAYS_RE.search(c)]
    return ", ".join(keep)


# 【#359c】场景/道具被"角色用语"与"天空用语"污染：
#  - `flowing immortal robes`（仙侠锁里的服装词）落进荒野废墟，只会把画面拽向人形；
#  - `sea of clouds and celestial mountains` 落进帐内/殿内，模型就把墙拆了、露出云海远山
#    （P23 场景 18 大帐四面通透、能看见山）。
# 这两类词块单列出来，场景侧按内/外景各自剔除。
_ROBE_RE = re.compile(r"robes?|sleeves?|hanfu|costumes?|outfits?|clothing", re.I)
# "sea of clouds" 是无条件剔除的仙侠陈词：它压过场景自己的 light 槽（P23 荒野夜戏
# 被它照成蓝天白云的白天）。"celestial mountains / immortal realm / pavilion glow"
# 这类远山与仙宫词只在内景剔除——内景里出现它们就等于把墙拆了。
_SKY_ALWAYS_RE = re.compile(r"sea of clouds", re.I)
_SKY_INTERIOR_RE = re.compile(r"celestial mountains|immortal realm|pavilion glow|"
                              r"misty peaks|open sky|endless horizon", re.I)


def env_scrub(text: str, interior: bool) -> str:
    """场景/道具侧的风格词块清理：服装词与"云海"一律剔除，内景再剔远山与仙宫词。"""
    if not text:
        return text
    out = []
    for c in str(text).split(","):
        c = c.strip()
        if not c or _ROBE_RE.search(c) or _SKY_ALWAYS_RE.search(c):
            continue
        if interior and _SKY_INTERIOR_RE.search(c):
            continue
        out.append(c)
    return ", ".join(out)


# ---------- 分镜短锁（2026-11-27）：SDXL 单块只有 77 token，分镜提示词必须压进一块 ----------
# 事故：分镜首帧提示词 1867 字（约 380 token）被 ComfyUI 切成 5 个 77-token 块再平均，
# 每个概念权重只剩 1/5——服装/道具/场景全部失效，模型按底模先验自由编（一集换 4 套衣服）。
# 修法：分镜走"短模板"，画风只留定调锚点，其余交给角色外观+动作+场景主体。
SHOT_STYLE_SHORT = {
    "guofeng_3d": "3D chinese animation, guofeng stylized characters",
    "pixar_3d": "stylized 3D animation, rounded appealing shapes",
    "game_cg": "AAA game cinematic CG",
    "low_poly": "low-poly 3D render",
    "photoreal": "photorealistic photo",
    "cinematic_film": "cinematic film still, 35mm film photography, natural skin texture",
    "film_noir": "black and white film noir",
    "documentary": "documentary photography",
    "anime_2d": "modern TV anime, 3-tone cel shading",
    "anime_soft": "soft anime illustration",
    "ghibli": "hand-drawn anime",
    "korean_webtoon": "korean webtoon art",
    "guofeng_ink": "chinese ink painting",
    # 【#359g】只写 "chinese fantasy illustration" 时，Qwen 落到二次元赛璐璐：
    # P23 s1 首帧出成日式动画（平涂、黑描边），与写实半厚涂的角色板/场景板断裂。
    # 补上媒材词（厚涂笔触 + 非动画）把镜头拉回资产板那一套。
    "xianxia": ("chinese fantasy illustration, thick painterly brushwork, semi-realistic "
                "proportions, painted shadows"),
    # 【#365 P25】原来这条尾巴写着 "not anime cel shading, not flat colors"——
    # 正向里带 not X，底模会把 X 当名词画出来（P22 卡带同病）。改由
    # shot_service.PRESET_EXTRA_NEG["xianxia"] 走 negative_text。
    # 风格库扩充（2026-11-28）：分镜只留一个定调锚，防止 77-token 块被画风词挤爆
    "anime_thick": "japanese 2.5D thick-paint anime",
    "guoman": "chinese donghua animation",
    "anime_90s": "1990s retro anime cel",
    "illustrious": "detailed anime illustration",
    "shonen": "shonen action anime",
    "blind_box": "designer toy 3D render",
    # 【#391】原来只写 "clay stop-motion look"：这一句既没有媒材（黏土/指纹/工具痕），
    # 也没有"微缩布景"的尺度暗示，底模会按"光滑 3D 玩具"的先验出图，跟贴纸/盲盒族撞车。
    # 分镜短锁只留定调锚，所以这里把**媒材**压进这十几个 token 里。
    "clay_stopmotion": ("stop-motion clay animation, hand-sculpted plasticine figures with "
                        "fingerprints, miniature set"),
    "plush_toy": "plush toy 3D",
    "voxel": "voxel art",
    "iso_25d": "isometric 2.5D render",
    "mecha_hard": "hard-surface mecha CG",
    "y2k_gloss": "Y2K chrome gloss",
    "vaporwave": "vaporwave pastel",
    "synthwave": "synthwave 80s neon",
    "dark_gothic": "dark gothic art",
    "wasteland": "post-apocalyptic wasteland",
    "blueprint": "technical blueprint",
    "tech_wire": "holographic wireframe",
    "glass_neon": "glassmorphism neon",
    "colored_pencil": "colored pencil drawing",
    "gouache": "gouache storybook illustration",
    "riso_print": "risograph print",
    "linocut": "linocut print",
    "charcoal": "charcoal sketch",
    "marker_sketch": "marker sketch",
    "paper_cut": "paper cut collage",
    # 补齐（2026-12-06）：这 18 个原本无短锁，回落 style_lock 前三块后
    # 实测 53~105 字符（显式短锁平均仅 21），会把 77-token 分镜块挤爆
    "american_comic": "american comic ink style",
    "chibi_q": "chibi super-deformed cute",
    "cyberpunk": "cyberpunk neon night",
    "disney_2d": "Disney 2D animation cel",
    "fantasy_art": "epic fantasy concept art",
    "fashion_edito": "fashion editorial photo",
    "flat_vector": "flat vector illustration",
    "gongbi": "chinese gongbi fine brush",
    "guochao": "chinese guochao illustration",
    "hk_retro": "1990s hong kong film",
    "jp_fresh": "japanese fresh airy photo",
    "manga_bw": "black and white manga ink",
    "oil_painting": "classical oil painting impasto",
    "pixel_art": "16-bit pixel art",
    "steampunk": "steampunk brass victorian",
    "thick_paint": "digital thick paint strokes",
    "ukiyoe": "ukiyo-e woodblock print",
    "watercolor": "children book watercolor",
}


def shot_style_short(preset_key: str) -> str:
    """分镜短画风（≤3 块）。未登记的 preset 回落 style_lock 前三块。"""
    v = SHOT_STYLE_SHORT.get(preset_key)
    if v:
        return v
    lock = get_style(preset_key)["style_lock"]
    return ", ".join(c.strip() for c in lock.split(",")[:3] if c.strip())


def style_lock_for(kind: str, preset_key: str) -> str:
    """按资产类型适配风格锁。kind: character / prop / scene / shot。
    角色与人像镜头沿用原 style_lock；
    道具/场景：人像摄影锁换成静物/环境摄影版，并把所有人像/皮肤/服饰词块剔除，
    再补回该风格族的画风锚词（避免非角色资产被风格锁带出人物）。"""
    lock = get_style(preset_key)["style_lock"]
    if kind not in ("scene", "prop"):
        return lock
    if _PORTRAIT_ONLY_RE.search(lock):
        lock = PROP_PHOTO_LOCK if kind == "prop" else SCENE_PHOTO_LOCK
    fam = style_family(preset_key)
    tail = _CARRIER_TAIL.get(preset_key, {}).get(kind) or ENV_LOCK_TAIL[kind][fam]
    return ", ".join(x for x in (_env_lock(lock), tail) if x)


# ---------- 国家/地区形象（ethnicity）预设：value=槽位值（英文 token），label=前端显示 ----------

ETHNICITY_PRESETS = {
    "chinese": ("中国人", "East Asian Chinese ethnicity, Chinese facial features"),
    "korean": ("韩国人", "East Asian Korean ethnicity, Korean facial features"),
    "japanese": ("日本人", "East Asian Japanese ethnicity, Japanese facial features"),
    "american": ("美国人", "American, Caucasian facial features"),
    "european": ("欧洲人", "European, Caucasian facial features"),
    "african": ("非洲人", "African, Black facial features, dark skin tone"),
    "indian": ("印度人", "South Asian Indian ethnicity, Indian facial features, warm brown skin tone"),
    "southeast asian": ("东南亚人", "Southeast Asian ethnicity, Southeast Asian facial features"),
    "middle eastern": ("中东人", "Middle Eastern ethnicity, Middle Eastern facial features"),
    "latin": ("拉丁裔", "Latin American Hispanic ethnicity, Latino facial features"),
    "russian": ("俄罗斯人", "Slavic Eastern European ethnicity, Slavic facial features"),
}


def ethnicity_token(slots: dict) -> str:
    """槽位 ethnicity → 画面词块：预设值展开成完整外貌描述，自由文本原样用。

    【#388-K P28】槽位漏填 ethnicity 时原来直接返回空串，底模就按自己的默认脸出图：
    同一部「中国科幻」里的阿岩/赵铁柱（ethnicity=chinese）是中国面孔，林婉（漏填）
    却出成银发欧美面孔——同一集里两套人种，观众第一眼就出戏。
    补一条兜底：人类体型角色未标族裔时默认中国人；写了洋人/别国族裔的照旧，
    兽形/机械这类非人脸角色不注入（避免把"虎妖"画成人脸）。
    """
    v = (slots.get("ethnicity") or "").strip()
    if v:
        return ETHNICITY_PRESETS.get(v.lower(), (v, v))[1]
    blob = _slot_blob(slots) if "_slot_blob" in globals() else ""
    low = blob.lower()
    _FOREIGN = ("american", "european", "caucasian", "white skin", "african", "black skin",
                "russian", "slavic", "korean", "japanese", "indian", "latin", "hispanic",
                "arab", "middle eastern", "欧美", "白人", "黑人", "俄罗斯", "韩国", "日本")
    if any(w in low for w in _FOREIGN):
        return ""
    _CREATURE = ("quadruped", "four-legged", "beast", "dragon", "robot", "android", "mecha",
                 "四足", "兽形", "龙", "机器人", "机甲")
    if any(w in low for w in _CREATURE):
        return ""
    if any(w in low for w in ("male", "female", "man", "woman", "girl", "boy", "男", "女")):
        return ETHNICITY_PRESETS["chinese"][1]
    return ""


def _carrier_safe(text: str, preset_key: str) -> str:
    """非油画画种：把族兜底里的 painterly / 笔刷话术换成载体中性表述。

    扁平矢量、炭笔、孔版、剪纸这些画种没有"油彩堆叠/画笔走向"，但 paint 族的
    活人感词与去过度渲染词都带着 painterly 口径，会与它们的专属词库打架。
    """
    if preset_key not in _CARRIER_TAIL:
        return text
    for a, b in (("painterly light direction", "even graphic light"),
                 ("painterly value structure", "clean value blocks"),
                 ("soft value shifts", "flat value blocks"),
                 ("brush texture", "carrier texture")):
        text = text.replace(a, b)
    return text


def lifelike_tokens(preset_key: str, *, human: bool = True, pose: bool = False,
                    consistent: bool = False, beauty: str = "") -> str:
    """组装活人感词块。
    consistent=True（三视图/角色板/定妆照）→ 只用身份安全版瑕疵，保证跨集五官稳定；
    human=False 为空镜（不加皮肤瑕疵）；pose=True 才加姿态词。

    `beauty`（#307）：glow 档会把「细斑 / 妆不匀 / 无轮廓光」换成正向的
    「通透皮肤 / 干净妆面 / 发丝轮廓光」——**人物好看**在摄影上就是靠眼神光与轮廓光，
    旧版把 `no studio rim light` 写死，等于把这两样一起禁掉。"""
    fam = style_family(preset_key)
    parts = []
    if human:
        parts.append((IMPERFECTION_SAFE if consistent else IMPERFECTION)[fam])
    parts.append(_carrier_safe(PHYSICAL_LIGHT[fam], preset_key))
    if human and pose and not consistent:
        parts.append(NATURAL_POSE)
    parts.append(_carrier_safe(
        _ANTI_POS_OVERRIDE.get(preset_key) or _ANTI_POS_BY_FAM[fam], preset_key))
    out = ", ".join(parts)
    if beauty:
        from .beauty import quality_fix
        out = quality_fix(beauty, out, human=human)
    return out


def _minor_clause(slots: dict) -> str:
    """【#325 P18 现场】未成年角色的比例压条。

    剧本写「12 岁哑巴徒弟」，槽位被补成 `female, 12s, apprentice` + `150cm, slim frame,
    childlike proportions`，三视图仍出成 20+ 岁成年女性——成人模板把"150cm / childlike"
    两句话直接盖掉了。三视图是全片标尺，这里错了后面首帧/视频全线年龄错位。
    命中未成年（<18）时返回一段强描述，附在提示词尾部再压一次。
    """
    import re as _re
    blob = " ".join(str((slots or {}).get(k) or "")
                    for k in ("identity", "appearance", "face"))
    ages = [int(m.group(1)) for m in _re.finditer(
        r"\b(\d{1,2})[-\s]*(?:s\b|岁|years?[- ]old\b)", blob)]
    if not any(3 <= a <= 17 for a in ages):
        return ""
    return ("clearly a child, young adolescent build, narrow shoulders, small hands, "
            "roughly six heads tall, not an adult, no adult physique")


def minor_clause(slots: dict) -> str:
    """`_minor_clause` 的公开别名（#388-Q：三视图整图通道也要用它）。"""
    return _minor_clause(slots)


# 【#388-G P28 实测】单侧配饰在四视角里翻边：
# 赵铁柱「左小臂机械义肢」，正面图义肢在画面右侧（=人物左手）没问题，
# 背面图义肢又画在画面右侧（=人物右手）——四视角拼板后同一件义肢换了一只手。
# 底模对"换到背面后左右镜像"这条几何关系没概念，必须显式写出。
_SIDE_ITEM_ZH = ("义肢", "假肢", "机械臂", "机械手", "金属臂", "机械腿", "护肩", "肩甲",
                 "单肩", "眼罩", "刀疤", "伤疤", "疤痕", "绷带", "石膏", "单耳",
                 "臂环", "袖箍", "肩章", "面纱", "单边", "左臂", "右臂", "左腿", "右腿")
_LEFT_ZH = ("左", "left")
_RIGHT_ZH = ("右", "right")

# 【#388-H】非人角色（兽人/半兽/妖）四视角肢体数目对不上：黑煞正视图是
# 人类双腿，侧/背视图是反关节兽腿，背视图还多出一条从尾根伸出的"第三条腿"。
_NONHUMAN_ZH = ("兽人", "半兽", "妖", "虎", "狼", "狐", "豹", "狮", "熊", "龙",
                "爪", "尾巴", "尾", "翅膀", "羽翼", "鳞", "獠牙", "触手")


def _slot_blob(slots: dict) -> str:
    return " ".join(str((slots or {}).get(k) or "") for k in
                    ("identity", "appearance", "face", "body", "build",
                     "clothing", "accessories", "makeup", "description"))


def single_side_clause(slots: dict) -> str:
    """单侧配饰/义肢的同侧锁定（#388-G）。命中返回一句强约束，否则空串。"""
    blob = _slot_blob(slots)
    if not blob:
        return ""
    low = blob.lower()
    hit = next((t for t in _SIDE_ITEM_ZH if t in blob), None)
    if not hit and not any(t in low for t in ("prosthe", "bionic", "cyber arm", "shoulder pad",
                                              "eye patch", "scar", "gauntlet", "vambrace",
                                              "arm guard", "bracer")):
        return ""
    has_l = any(t in blob for t in _LEFT_ZH) or "left" in low
    has_r = any(t in blob for t in _RIGHT_ZH) or "right" in low
    if has_l and not has_r:
        side = "left"
        detail = ("the single-sided gear (prosthesis / shoulder guard / scar) sits on the "
                  "character's LEFT side only, bare on the right side; in the front view it "
                  "appears on the right of the frame and in the back view on the left of the "
                  "frame, same anatomical limb in every view")
    elif has_r and not has_l:
        side = "right"
        detail = ("the single-sided gear (prosthesis / shoulder guard / scar) sits on the "
                  "character's RIGHT side only, bare on the left side; in the front view it "
                  "appears on the left of the frame and in the back view on the right of the "
                  "frame, same anatomical limb in every view")
    else:
        side = "one"
        detail = ("one-sided gear (prosthesis / shoulder guard / scar) stays on the same "
                  "anatomical side in every view, correctly mirrored when seen from behind, "
                  "the opposite limb stays bare")
    return detail


# 【#388-P P28 实测】槽位没写肩甲，底模自己给人物加了一块金属肩甲，而且正/背
# 视角各在一边（正面在画面左=人物右肩，背面在画面左=人物左肩）——凭空多出的
# 装甲还会翻边。正向提示词已按"禁写 no X"的口径不带否定，只能走 negative：
# 槽位里没提到肩甲/护肩/肩章时，把"未描述的肩部装甲"整类压掉。
_SHOULDER_ZH = ("肩甲", "护肩", "肩章", "肩部装甲", "单肩", "肩铠")
_SHOULDER_EN = ("pauldron", "spaulder", "shoulder pad", "shoulder guard",
                "shoulder armour", "shoulder armor", "shoulder plate",
                "shoulder cape", "epaulette")


_BARE_BODY_MARK = ("bare ", "bare-", "bare chest", "shirtless", "topless",
                   "scaled body", "covered in scales", "scales covering",
                   "fur covering", "exposed torso", "裸露", "赤膊", "鳞甲", "兽身")
_ARMOUR_MARK = ("pauldron", "armour", "armor", "shoulder guard", "vambrace", "gauntlet",
                "cuirass", "cybernetic", "mechanical arm", "prosthetic", "甲", "护肩", "义肢")


def is_bare_body(slots: dict) -> bool:
    """槽位明确写"裸身/鳞甲/毛皮覆盖" → 不是穿布料的角色（#388-Y）。"""
    low = _slot_blob(slots).lower()
    return any(t in low for t in _BARE_BODY_MARK)


def char_view_neg_extra(slots: dict, preset_key: str = "") -> str:
    """四视角负面补充：压掉槽位里没有的肩部装甲（#388-P）。无补充返回空串。"""
    blob = _slot_blob(slots)
    low = blob.lower()
    out = []
    if not (any(t in blob for t in _SHOULDER_ZH) or any(t in low for t in _SHOULDER_EN)):
        out.append("shoulder pauldron, spaulder, shoulder armour plate, shoulder guard, "
                   "asymmetrical armour, armour on both arms")
        # 【#388-Y】裸身兽人：肩甲压掉还不够，实测会长出一块机械肩甲（正/背各偏一边）。
        # 槽位里根本没写护具/义肢时，把机械件一并压死。
        if is_bare_body(slots) and not any(t in low for t in _ARMOUR_MARK):
            out.append("mechanical shoulder joint, cybernetic implant, metal harness, "
                       "robot parts, bolted armour plate, power armour")
    # 【#388-T P29 现场】草鞋出成现代皮质凉鞋：鞋是"时代感"最容易漏的一处，
    # 正向写死编织稻草/麻绳的具体做法，现代鞋只走负向。
    if _is_straw_shoe(slots, preset_key):
        out.append("modern leather sandals, rubber flip-flops, sneakers, dress shoes, "
                   "branded sports shoes, plastic straps")
    return ", ".join(out)


_STRAW_SHOE_ZH = ("草鞋", "稻草鞋", "麻鞋", "芒鞋", "布鞋", "草履")
_STRAW_SHOE_EN = ("straw sandal", "straw shoe", "woven sandal", "hemp sandal",
                  "cloth shoe", "espadrille")
# 古装/仙侠题材里「sandals」「凉鞋」这种笼统写法，默认就是草鞋（P29 孩童A 槽位写
# "flat sandals"，出成皮质凉鞋）。但这套话术只在古装/仙侠的风格档里成立：现代剧写
# sandals 就是真的凉鞋，不能给它套草鞋。
_PREINDUSTRIAL_PRESETS = {"guofeng_3d", "guofeng_ink", "gongbi", "xianxia", "guochao",
                          "guoman", "ukiyoe"}
_GENERIC_SANDAL = ("sandal", "sandals", "凉鞋", "slip-on shoe", "slipper")
_MODERN_SHOE_MARK = ("sneaker", "running shoe", "running sandal", "trail sandal",
                     "sport", "athletic", "high heel",
                     "soccer", "football boot")


def _is_straw_shoe(slots: dict, preset_key: str = "") -> bool:
    blob = _slot_blob(slots)
    low = blob.lower()
    if any(t in blob for t in _STRAW_SHOE_ZH) or any(t in low for t in _STRAW_SHOE_EN):
        return True
    if str(preset_key or "") in _PREINDUSTRIAL_PRESETS:
        if any(t in low for t in _GENERIC_SANDAL) and not any(t in low for t in _MODERN_SHOE_MARK):
            return True
    return False


def footwear_clause(slots: dict, preset_key: str = "") -> str:
    """前工业/古装剧的鞋（#388-T）。命中草鞋/布鞋时给具体做法，否则空串。"""
    if not _is_straw_shoe(slots, preset_key):
        return ""
    return ("footwear is hand-braided woven straw sandals: flat plaited straw sole, "
            "hemp cord toe straps tied in a knot, natural straw colour with slight "
            "uneven braiding, worn dark at the toe edge")


# 【#388-S 用户拍板】兽形角色统一走「人形兽人」：三视图是站姿三格版式，
# 四足体型表达不出来（P28 黑煞槽位写 four-legged，出图永远人形直立、还多一条腿）。
# 约定：槽位先经 humanize_beast_slots() 改写成"直立兽人"，再看肢体数。
# 想恢复四足，把 _QUAD_AS_BIPED 设成 False 并单独做四足侧视版式。
_QUAD_AS_BIPED = True

_QUAD_REPL = (
    ("four-legged beast body", "anthropomorphic bipedal beast body standing upright"),
    ("four legged beast body", "anthropomorphic bipedal beast body standing upright"),
    ("quadruped form", "anthropomorphic bipedal form"),
    ("massive quadruped", "massive anthropomorphic biped"),
    ("four-legged", "bipedal"),
    ("four legged", "bipedal"),
    ("quadrupedal", "bipedal"),
    ("quadruped", "anthropomorphic biped"),
    # 【#388-S 复测】只改 identity 不够：P28 黑煞的 appearance 里另写了 "four legs"，
    # 于是提示词同时出现"直立兽人"和"四条腿"，底模照样多画一条腿。
    ("four legs", "two legs"),
    ("four arms", "two arms"),
    ("4 legs", "two legs"),
    ("四条腿", "两条腿"),
    ("六条腿", "两条腿"),
    ("多足", "两足"),
    ("on all fours", "standing upright on two digitigrade legs"),
    ("四足兽形", "人形直立兽人"),
    ("四足", "人形直立"),
    ("兽形", "兽人形态"),
    ("四脚着地", "双脚着地"),
    ("四脚", "两脚"),
    ("爬行", "直立行走"),
)


def humanize_beast_slots(slots: dict) -> dict:
    """把"四足兽形"类槽位改写成"人形直立兽人"（#388-S）。

    P28 黑煞：槽位 `four-legged beast body, massive quadruped form`，三视图却永远是
    人形站立（站姿三格版式不表达四足），还多次多出一条腿。槽位与画面互相打架时，
    观众看到的是"设定写猛兽、画面是人"，而且每次重渲都在两种形态之间跳。
    这里在**出图入口**把槽位统一成人形兽人，设定、资产、分镜从此同一套。
    """
    if not _QUAD_AS_BIPED or not isinstance(slots, dict) or not slots:
        return slots
    out = dict(slots)
    changed = False
    for k in ("identity", "appearance", "body", "build", "face"):
        v = out.get(k)
        if not isinstance(v, str) or not v:
            continue
        nv = v
        for a, b in _QUAD_REPL:
            if a in nv:
                nv = nv.replace(a, b)
        if nv != v:
            out[k] = nv
            changed = True
    if changed:
        out["_quad_to_biped"] = True
    return out


def creature_limb_clause(slots: dict) -> str:
    """非人角色的肢体计数锁定（#388-H）。命中返回约束句，否则空串。

    默认按「人形兽人」写（#388-S）：两臂两腿一尾、反关节腿四视角同一组。
    只有把 _QUAD_AS_BIPED 关掉、且槽位仍是四足时，才走四足分支。
    """
    blob = _slot_blob(slots)
    if not blob:
        return ""
    low = blob.lower()
    _QUAD = ("four-legged", "four legged", "quadruped", "on all fours", "四足", "兽形",
             "四脚", "爬行")
    if (not _QUAD_AS_BIPED) and (any(w in low for w in _QUAD)
                                 or any(w in blob for w in ("四足", "兽形", "四脚"))):
        return ("non-human quadruped anatomy with a fixed limb count: exactly four legs "
                "planted on the ground and one tail, four-legged stance in front, side and "
                "back views alike, the same four legs visible in every view, no human arms, "
                "no upright bipedal stance, no third pair of legs")
    if not (any(t in blob for t in _NONHUMAN_ZH)
            or any(t in low for t in ("beast", "were", "anthro", "fur", "claw", "tail"))):
        return ""
    return ("non-human anthropomorphic anatomy standing upright on two digitigrade legs, "
            "fixed limb count: exactly two arms, two legs and one tail, the same two "
            "digitigrade hind legs in front, side and back views, same number of limbs in "
            "every view, tail attached at the base of the spine, no third leg")


def stylized_register_clause(preset_key: str) -> str:
    """3D 族的"同片同一造型寄存器"约束（#388-M P29）。

    P29 同一部 3D 国风片里，『少年』出成 CG 卡通脸，『沈拾』却出成真人剧照脸
    （槽位里 gaunt / sunken eyes / pale skin 这类写实词把底模拽回照片）。
    观众看到的是"两个角色来自两部片子"，比单张不精致更伤。
    这里给 3D 族补一句正向造型锚：把写实词解释成**造型化的**写法，而不是照片毛孔。
    """
    if style_family(preset_key) != "3d":
        return ""
    # game_cg / mecha_hard 的设计取向本来就是"影院级写实 CG"，加卡通化锚会改掉它们
    # 的既定观感（P28 的取舍留给你拍板），这里只对"动画片"取向的 3D 生效。
    if preset_key in ("game_cg", "mecha_hard", "sci_fi_real"):
        return ""
    return ("unified 3D animation feature register shared by every character of the film: "
            "simplified geometric facial planes, matte stylized skin shading, gaunt or aged "
            "features expressed with sculpted simplified forms, the same stylization level "
            "as an animated feature cast")


def character_view_prompt(slots: dict, preset_key: str, view: str,
                          lifelike: bool = True, full_identity: bool = False) -> str:
    """方案 A 用：单视角（front/side/back）定妆图提示词。视角/构图规格放最前（权重最高）。"""
    s = get_style(preset_key)
    # 【#318】人体比例锚放在视角规格之后（第 2 位，权重高）：三视图是后续所有
    # 首帧的"标尺"，三视图里的人 6 头身，后面所有镜头就都跟着矮胖。
    # 数据取自体比例实测（成人 7.5 头身、头高 ≈ 身高/7.5）；chibi 等风格化预设跳过。
    try:
        from .services.real_scale import person_clause as _person_clause
        _prop_anchor = _person_clause(preset_key)
    except Exception:
        _prop_anchor = ""
    parts = [VIEW_SPEC[view], _prop_anchor, s["style_lock"]]
    eth = ethnicity_token(slots)
    _gcue = gender_clause(slots)          # 【P44】性别骨相锚紧跟 identity，权重够高
    _gput = False
    for key in ("identity", "appearance", "face", "hair", "clothing", "makeup",
                "accessories", "expression", "pose"):
        v = _take(slots, key)
        if v:
            parts.append(v)
        if key == "identity":
            if eth:
                parts.append(eth)
            if _gcue and not _gput:
                parts.append(_gcue)
                _gput = True
    palette = _take(slots, "palette")
    if palette:
        parts.append(f"color palette: {palette}")
    if lifelike:
        parts.append(lifelike_tokens(preset_key, human=True, pose=False,
                                     consistent=not full_identity))
    _minor = _minor_clause(slots)
    if _minor:
        parts.append(_minor)
    # 【#388】四视角拼板前先锁两件容易翻车的事实：单侧配饰的同侧性、非人角色肢体数
    for _extra in (single_side_clause(slots), creature_limb_clause(slots),
                   stylized_register_clause(preset_key), footwear_clause(slots, preset_key)):
        if _extra:
            parts.append(_extra)
    parts.append(quality_suffix(preset_key, human=True))
    return ", ".join(p for p in parts if p)


def assemble_end_frame_prompt(shot_slots: dict, preset_key: str, scene_concept: str,
                              char_looks: list[str], lifelike: bool = True,
                              full_identity: bool = False) -> str:
    """尾帧提示词：动作完成后的静止状态（位移/运镜镜必出，供双帧 i2v 收束）。"""
    s = get_style(preset_key)
    # 空镜尾帧（无角色入镜）：风格锁按场景适配，禁止人像专用词（同勺子错配）
    parts = [style_lock_for("scene", preset_key) if not char_looks else s["style_lock"]]
    if scene_concept:
        parts.append(_clean(scene_concept))
    parts.extend(_clean(x) for x in char_looks if x)
    end_action = _take(shot_slots, "end_action") or _take(shot_slots, "subject_action")
    if end_action:
        parts.append(f"final pose after the action: {_clean(end_action)}")
    size = _take(shot_slots, "framing_end") or _take(shot_slots, "shot_size")
    if size:
        parts.append(f"{size} shot")
    camera = _take(shot_slots, "camera")
    if camera:
        parts.append(f"camera: {camera}")
    light = _take(shot_slots, "light")
    if light:
        parts.append(light)
    if lifelike:
        parts.append(lifelike_tokens(preset_key, human=bool(char_looks),
                                     consistent=not full_identity))
    parts.append(quality_suffix(preset_key, human=bool(char_looks)))
    return ", ".join(p for p in parts if p)

# 道具三分类（第二章：核心叙事/角色连接/环境氛围）
PROP_CATEGORY_LABEL = {"core": "核心叙事道具", "bond": "角色连接道具", "ambient": "环境氛围道具"}


def _clean(v) -> str:
    """清洗 LLM 填的槽位值：剥掉“EN:”提示前缀与空白。"""
    s = str(v or "").strip()
    if s[:3].upper() == "EN:":
        s = s[3:].strip()
    return s


def _take(slots: dict, key: str) -> str:
    return _clean(slots.get(key))


def _clip_n(v: str, n: int = 6) -> str:
    """截取前 n 个**语义段**（逗号分句），而不是前 n 个单词。

    2026-12-07 冒烟实测：按单词截会把 "oval face, wide eyes with a scar above left
    brow" 切成 "oval face, wide eyes with" —— 半句残词原样进提示词，既没描述清楚
    又占额度。改成分句截断后，最后一段若被截掉就整段不要，剩下的都是完整描述。
    """
    segs = [s.strip() for s in _clean(v).split(",") if s.strip()]
    if not segs:
        return ""
    # 分句本身超过 n 个单词时，退化为"按词截断但去掉末尾连接词"
    out = []
    budget = n
    for s in segs:
        w = s.split()
        if len(w) <= budget:
            out.append(s)
            budget -= len(w)
        else:
            if budget >= 3 and not out:
                tail = w[:budget]
                while tail and tail[-1].lower() in ("with", "and", "of", "a", "an", "the", "in"):
                    tail.pop()
                if tail:
                    out.append(" ".join(tail))
            break
        if budget <= 0:
            break
    return ", ".join(out)


def get_style(preset_key: str) -> dict:
    return STYLE_PRESETS.get(preset_key) or STYLE_PRESETS[DEFAULT_PRESET]


def assemble_character_design_prompt(slots: dict, preset_key: str,
                                     lifelike: bool = True,
                                     fallback_subject: str = "",
                                     beauty: str = "") -> str:
    """人物设计图版式的短组装（2026-11-27 版式改版专用）。

    为什么不是走九段式长串：SDXL 超过 77 token 会切成多块再池化平均，1200 字以上的
    九段式会让末尾的"设计图版式"退化成一张普通立绘（实测 1800 字那版完全没出面板）。
    所以顺序固定为「版式 → 风格 → 人 → 穿什么 → 细节」：
      design sheet spec(15 词) + style_short + identity/ethnicity + hair + clothing
      + 版式细节（色卡/材质）
    目标 55-70 词，落在一个 77-token 块内。
    """
    parts = [CHAR_DESIGN_SPEC_SHORT, shot_style_short(preset_key)]
    # 【#307】颜值层：设计图版式是"定妆照"，人物美型词紧跟版式进正向（不是加在末尾，
    # 末尾会被 77-token 截断吃掉），服装槽的脏破词同步软化（形制与颜色不动）。
    if beauty in ("glow", "fresh"):
        from .beauty import light_tokens, soften, subject_tokens
        _bt = ", ".join(x for x in (subject_tokens(beauty, slots), light_tokens(beauty)) if x)
        if _bt:
            parts.append(_bt)
    eth = ethnicity_token(slots)
    # 【兜底主体词】槽位全空（拆解自动发现的候选）时，用「名字 + 身份」补一个主体，
    # 否则提示词只剩版式与风格 → 出成空设计板或无关人物（Qwen-Image 吃中文，
    # 名字直接写中文可读，不再强行翻英文）。
    if fallback_subject and not any(_take(slots, k) for k in ("identity", "clothing", "hair")):
        parts.append(fallback_subject)
    # 服装紧跟版式与身份：放到第三位，避免被发型/配色词稀释成"现代T恤"
    for key in ("identity", "clothing", "hair"):
        v = _take(slots, key)
        if v and beauty in ("glow", "fresh") and key == "clothing":
            from .beauty import soften
            v = soften(v)
        # 【#307】身份串里的「athletic build / tall stature」在写实底模上会画出
        # 骨架偏宽、下颌偏方的硬朗脸（沈离实测）——glow 档只换形容词，身高不动。
        if v and beauty == "glow" and key == "identity":
            from .beauty import body_soften
            v = body_soften(v)
        if v:
            parts.append(v)
        if key == "identity" and eth:
            parts.append(eth)
        if key == "identity":                      # 【P44】性别骨相锚紧跟身份
            _gc = gender_clause(slots)
            if _gc:
                parts.append(_gc)
    # palette 不再注入：原设配色（青/绯）与"灰粗布"服装词冲突，
    # 实测会把粗布长衫染成青色/墨绿（2026-11-27）
    #
    # 人物调节（RHTV 面部/表情/妆容/体型/姿态/饰物）必须能落到图上：
    # 六槽各留前 6 词追加在尾部——他们在参考图里本就是"表情头 + 材质 + 随身物件"
    # 的信息来源，不给它们位置等于按钮点了不出效果。六槽全空时不占 token。
    for key, label in (("face", ""), ("expression", "expression: "),
                       ("makeup", "makeup: "), ("appearance", "build: "),
                       ("pose", "posture: "), ("accessories", "accessory: ")):
        v = _clip_n(_take(slots, key), 6)
        if v and beauty == "glow" and key == "appearance":
            from .beauty import body_soften
            v = body_soften(v)
        if v:
            parts.append((label + v).strip())
    # 材质尾：原先硬编码"古代中国农夫装"只适配林越一个角色，
    # 其他角色/现代题材会被强行染成古装，改成通用布料质感。
    # 【#388-Y P28 复测】但"裸身/鳞甲/毛皮"的兽人不该吃这句：黑煞槽位是
    # `bare scaled body, iridescent dark scales covering chest, arms and tail`，
    # 尾部却挂着 `coarse cloth texture, fabric folds visible` —— 模型顺着布料词
    # 给一只裸身兽人加了肩甲/护具（正背面还各偏一边）。
    if not is_bare_body(slots):
        parts.append("coarse cloth texture, fabric folds visible")
    return ", ".join(p for p in parts if p)


def assemble_character_prompt(slots: dict, preset_key: str, mode: str = "sheet",
                              lifelike: bool = True, full_identity: bool = False) -> str:
    """角色提示词组装（第二章九段式公式：风格定位→身份→身材→五官→发型→服装→饰品→
    配色→表情气质→姿态→画面规格）。活人感：单人立绘加自然姿态；三视图/角色板保持静态规范。
    full_identity=True 时连三视图也用全量瑕疵（仅用户显式开启）。

    【硬性要求 2026-11-21】角色资产必须三视图版式：mode 参数一律强制 "sheet"，
    无论调用方传 single/board——单人立绘与角色板通道已废弃，防止任何入口漏网。"""
    mode = "sheet"
    s = get_style(preset_key)
    parts = [s["style_lock"]]
    # 国家/地区形象：紧跟 identity 段（权重顺序第二位）
    eth = ethnicity_token(slots)
    # 【#419】槽序按用户给的 14 张形象卡：身份→身材→肤→六项五官→发型→发冠→服装→妆造→饰品。
    # 新增的 skin/face_detail/headdress 三段原来是空的（槽位都没有），所以老项目输出不变。
    for key in ("identity", "appearance", "skin", "face", "face_detail", "hair",
                "headdress", "clothing", "makeup", "accessories"):
        v = _take(slots, key)
        if key == "face_detail" and v:
            # 六项顺序串：加一句"按此顺序、逐项不得改"，否则模型只取其中两三项
            v = (f"facial features in this exact order (face shape, brows, eyes, nose, "
                 f"lips, jaw): {v}")
        if v:
            parts.append(v)
        if key == "identity" and eth:
            parts.append(eth)
    palette = _take(slots, "palette")
    if palette:
        parts.append(f"color palette: {palette}")
    expr = _take(slots, "expression")
    if expr:
        parts.append(f"expression: {expr}")
    pose = _take(slots, "pose")
    if pose:
        parts.append(f"usual posture: {pose}")
    if mode == "board":
        chibi = _take(slots, "chibi")
        if chibi:
            parts.append(f"chibi version: {chibi}")
        parts.append(CHAR_BOARD_SPEC)
    else:
        if mode == "sheet" and style_family(preset_key) == "photo":
            parts.append(CHAR_SHEET_SPEC_PHOTO)
        else:
            parts.append(CHAR_SHEET_SPEC if mode == "sheet" else CHAR_SINGLE_SPEC)
    if lifelike:
        # 设计图版式（sheet）不堆活人感长串：一张图里要塞立绘+细节+标注，
        # 20 段光照/瑕疵词会把"版式+服装"稀释掉（2026-11-27 实测：2165 字里
        # 服装词失效，出成别的衣服）。只留一条材质真实感。
        if mode == "sheet":
            parts.append("realistic material rendering, subtle surface texture")
        else:
            parts.append(lifelike_tokens(preset_key, human=True,
                                         pose=(mode == "single"),
                                         consistent=(mode != "single") and not full_identity))
    from .style_vocab import style_vocab_positive
    # 风格词库（只取 style 锚词）：特效/氛围词留给镜头，设定图保持干净版式
    parts.append(style_vocab_positive(preset_key, kinds=("style",)))
    parts.append(quality_suffix(preset_key, human=True, compact=(mode == "sheet")))
    return ", ".join(p for p in parts if p)


def scene_negative_extra(slots: dict) -> str:
    """场景专用负向追加（2026-12-23 #363 P24）。

    两次现场都证明：把 "no exposed brickwork / no open sky" 写进**正向**提示词，
    底模会把它当名词画出来（画室长砖石柱、屋顶开口见月）。否向词必须走 negative。
    """
    if not isinstance(slots, dict):
        return ""
    space = str(slots.get("space") or "")
    era = str(slots.get("era") or "")
    blob = (space + " " + era).lower()
    neg = []
    _IN = ("interior", "indoor", "room", "studio", "office", "apartment", "loft",
           "warehouse", "storage", "classroom", "hospital", "corridor", "hallway",
           "basement", "室内", "屋里", "房间", "画室", "办公室", "仓库", "走廊", "教室")
    _MOD = ("modern", "contemporary", "modern-day", "present day", "urban",
            "当代", "现代", "都市")
    if any(w in blob for w in _IN):
        neg.append("open sky, night sky overhead, visible moon, rooftop, missing roof, "
                   "open-air courtyard, unfinished wall top, cutaway roofless box")
    if any(w in blob for w in _MOD):
        neg.append("exposed brickwork, rough stone masonry, stacked rubble columns, "
                   "broken concrete, construction debris, wet pavement puddle, "
                   "abandoned site, antique oil lamp, kerosene lamp, carved wooden ceiling "
                   "beams, chinese antique furniture, lace tablecloth, period drama set")
    # 【#388-I P28】场景 35「废弃轨道炮台」槽位写的是"生锈金属屋顶 + 装甲台"，
    # 出图却整面墙糊上高亮蓝瓷砖（观感像泳池/公共浴室）。工业类室内默认排除釉面瓷砖；
    # 浴室/厨房/泳池/地铁等确有瓷砖的场景不排除。
    _IND = ("industrial", "factory", "plant", "hangar", "bunker", "battery", "silo",
            "machine", "mechanical", "armory", "depot", "工业", "厂房", "机库", "基地",
            "炮台", "仓库", "车间", "机械")
    _TILE_OK = ("bathroom", "kitchen", "pool", "swimming", "shower", "subway", "metro",
                "浴", "厨", "泳", "淋浴", "地铁", "瓷砖")
    if any(w in blob for w in _IND) and not any(w in blob for w in _TILE_OK):
        neg.append("glossy blue ceramic wall tiles, tiled swimming pool wall, bathroom tiles, "
                   "glazed tile cladding, clean white tiled corridor")
    return ", ".join(neg)


def assemble_scene_prompt(slots: dict, preset_key: str, lifelike: bool = True,
                          fallback_subject: str = "", design_sheet: bool = True) -> str:
    """场景提示词组装（第二章公式）；空镜不加皮肤瑕疵，只加真实光影与去过度渲染。

    2026-11-28 版式改版：场景资产从"单张空镜概念图"改为 **场景设计图**
    （对齐 RunningHub 无限画布 RHTV 的资产范式）：主视角 + 第二角度 + 平面草图 +
    材质/光影特写 + 手绘箭头与手写标注 + 色卡，米黄纸纹底。
    design_sheet=False 用于 iso 布局图等"单张成图"的兜底通道（版式会与
    isometric diorama 打架）。

    与道具同病同治：拆解 LLM 偶发漏掉 space 槽位时用场景名顶上，
    避免提示词没有空间主体词导致出图不对题。
    """
    s = get_style(preset_key)
    # 权重顺序：空间主体词前置（SDXL 前 75 token 权重最高），版式紧随其后，
    # 风格锁再次——主体弱、风格锁里的人像词靠前，就会出人（#84 事故）。
    head = []
    if not (slots.get("space") or "").strip() and fallback_subject:
        head.append(fallback_subject.strip())
    space = _take(slots, "space")
    if space:
        head.append(space)
    parts = head
    if design_sheet:
        parts.append(SCENE_DESIGN_SPEC)
    parts.append(style_lock_for("scene", preset_key))
    era_v = ""
    for key in ("era", "elements", "light"):
        v = _take(slots, key)
        if v:
            parts.append(v)
            if key == "era":
                era_v = v          # #363：_take 会 pop，下面判现代时必须用这里留的副本
    mood = _take(slots, "mood")
    if mood:
        parts.append(f"mood: {mood}")
    # 【#363 P24 现场】现代室内必踩的坑：底模把 "modern studio / loft / warehouse"
    # 一律画成**工业废墟风**（裸露砖石柱、碎砖、水泥碴、室外湿地面倒影），
    # P24 的"林默画室"五张分景里三张是工地。这里对现代/当代场景补一句完成面约束，
    # 只在 era 明确是现代时加，古装/废土/战争场景不受影响。
    _era_l = (era_v or "").lower() + " " + space.lower()
    if any(w in _era_l for w in ("modern", "contemporary", "modern-day", "present day",
                                 "urban", "当代", "现代", "都市")):
        # 只写"要什么"：否定从句留在正向文本里会被底模当名词画出来
        # （"no exposed brickwork" 反而长出砖柱，与 #357 卡带同名病灶一致）。
        # 否向词统一走 scene_negative_extra() → negative_text。
        parts.append("renovated working interior, smooth painted plaster walls in muted "
                     "teal and off-white, smooth cast concrete or painted steel columns, "
                     "sealed clean floor, ordinary studio furniture in real human scale, "
                     "modern electric light fixtures")
    # 【#363 P24 二次现场】"室内"被底模画成**露天屋顶平台**：画室/仓储间三张分景头顶
    # 一片夜空 + 月亮 + 断墙，室内没有天花板。凡是 space 明确是室内（room/studio/
    # 画室/办公室/室内…），统一补"封闭空间 + 完整天花板 + 镜头在室内"；
    # open sky / moon / rooftop 进负向；外景（街道/山野/天台）不受影响。
    _IN_DOOR = ("interior", "indoor", "room", "studio", "office", "apartment", "loft",
                "warehouse", "storage", "classroom", "hospital", "corridor", "hallway",
                "basement", "室内", "屋里", "房间", "画室", "办公室", "仓库", "走廊", "教室")
    # 【G4 #429r】结构化槽位：场景的室内外原来只能从 space 文本里猜关键词，猜错就是上面那个
    # "露天屋顶平台"事故的根因。镜头账本里其实有确定值（shots.int_ext），由
    # services/asset_slots.py 派生后**等人点「采用」**才写 space_lock —— 派生值也会错
    # （P48「虚空界面」镜头标的是"内"，但它是个数据虚空，补天花板反而毁画面），所以这里
    # 只认人确认过的 lock，没有 lock 就完全按原来的关键词判断，行为不变。
    _lock = str(slots.get("space_lock") or "").strip().lower()
    if _lock in ("interior", "exterior"):
        _is_indoor = _lock == "interior"
    else:
        _is_indoor = any(w in _era_l for w in _IN_DOOR)
    if _is_indoor:
        parts.append("a fully enclosed interior space, a solid continuous ceiling overhead "
                     "covering the whole room, camera standing inside the room looking "
                     "across it at eye level, window openings set into solid walls")
        # 现场三连：室内画室的地面上总会凭空长出 2–3 块"粗石块/废石墩"（把 studio 读成
        # 废墟片场），负向词条压不住。改成**正向枚举地面陈设**：把"地上有什么"说死，
        # 模型就没有空位塞石头。
        parts.append("the floor is kept clear, all set dressing stands on easels, shelves, "
                     "tables or leans against the walls, a plain sealed concrete floor")
    # 【G4 #429r】光向：镜头 `light` 里写的是"侧光+冷色调"，场景资产图里却一个字都没有，
    # 于是每个场景的出图光向随 seed 漂。同样只认人点过「采用」的 lock。
    _llock = str(slots.get("light_lock") or "").strip()
    if _llock:
        _ldir = _llock.lower()
        if ("侧" in _llock) or ("side" in _ldir):
            parts.append("single dominant key light from the side, clear falloff across the "
                         "space, shadows falling away from the camera in one consistent "
                         "direction")
        elif ("逆" in _llock) or ("back" in _ldir):
            parts.append("backlit from the far end of the space, silhouetted foreground, "
                         "glowing haze around objects, shadows coming toward the camera")
        elif ("顶" in _llock) or ("top" in _ldir):
            parts.append("overhead light straight down from ceiling fixtures, pools of light "
                         "on the floor, shadows directly under objects")
        elif ("顺" in _llock):
            parts.append("flat frontal light from the camera side, minimal shadow, even "
                         "illumination across the space")
    # 场景里出现的牌匾/招牌/门额文字：把字写进提示词，生成时就争取写对，
    # 写不对再用资产卡「📝 改字」局部重绘（中文/英文都支持）。
    text_content = (_take(slots, "text_content") or _take(slots, "text") or "").strip()
    if text_content:
        parts.append(f'Chinese characters "{text_content}" written on a plaque, signboard '
                     'or door lintel in the scene, accurate strokes, correctly spelled, '
                     'no gibberish lettering')
    parts.append(SCENE_EMPTY_SPEC)
    if lifelike:
        parts.append(lifelike_tokens(preset_key, human=False))
    parts.append(_scene_vocab(preset_key))   # 场景只吃 style+atmosphere（见 _SCENE_FX_OK）
    parts.append(quality_suffix(preset_key, human=False))
    return ", ".join(p for p in parts if p)


def paperize_prop_slots(name: str, slots: dict) -> dict:
    """把"纸面道具"的槽位从塑料/金属/屏幕语义里拉回纸。

    【#388 P27 现场】排班表的拆解槽位写的是 "laminated plastic roster board mounted on
    a wall, glossy black surface" + "no readable letters"。判定层（is_flat_prop）已经
    认定它是纸，但槽位词还在往反方向拉：纸面设计图的版式是"俯视一张纸"，主体词却是
    一块黑亮塑料板，模型照词出图——标题写着"排班表"，画面上是一块读不出一个字的黑板。
    这里在**槽位层**统一改词，让 assemble_prop_prompt 与道具板的分格提示词
    （prop_part_prompt 直接读 subject/material）看到同一份干净槽位。
    """
    if not isinstance(slots, dict) or not slots:
        return slots
    subject = str(slots.get("subject") or "")
    details = str(slots.get("details") or "")
    material = str(slots.get("material") or "")
    if not is_flat_prop(subject, details, name):
        return slots
    blob = f"{subject} {details} {material}".lower()
    if not any(w in blob for w in _PAPER_CONFLICT):
        return slots
    out = dict(slots)
    out["subject"] = ("a single matte printed paper sheet, the printed rows are laid out "
                      "the way a real form is laid out")
    out["material"] = ("matte uncoated printed paper, ink slightly sunk into the fibres")
    for w in ("no readable letters", "unreadable letters", "no letters",
              "no lettering", "no printed words"):
        details = details.replace(w, "")
    d = details.strip(" ,;，；")
    if d:
        out["details"] = d
    else:
        out.pop("details", None)
    return out


# 【#388-U 用户拍板】古装一律不许出现"金属冲压件"：薄铁皮桶、白铁皮箱、冲压成型
# 的铁皮盒在古装剧里一眼就是现代工业货（P29 铁皮油桶就是这条的样本）。
# 铁在古装里当然可以有——但必须是**锻打/铸造**的形态，不是冲压折边、不是铆钉拼接。
_STAMPED_METAL = ("stamped steel", "stamped metal", "stamped sheet", "sheet metal",
                  "sheet-metal", "galvanized", "galvanised", "tin can", "tin box",
                  "tinplate", "enamel basin machine-pressed", "riveted sheet",
                  "rivet seams", "folded seam", "rolled seam", "press-formed",
                  "冲压", "白铁", "铁皮", "镀锌", "马口铁", "铆钉", "卷边")


def _ancient_era(era: str) -> bool:
    e = str(era or "").lower()
    return ("ancient" in e) or ("古" in e) or ("仙" in e) or ("朝" in e)


def eraize_prop_slots(name: str, slots: dict, era: str) -> dict:
    """古代/仙侠剧里把"现代工业器物"的槽位改成前工业器物（#388-O / #388-U）。

    P29（仙侠）的「油桶」槽位：era 写 "fictional ancient dynasty"，但 subject 是
    "large rectangular iron oil drum with ... metal latch mechanism"——一块现代铁皮油桶
    就这样被画进 3D 国风仙侠的道具板（黑色方桶 + X 形加强筋，一眼是加油站货）。
    时代闸（`_guard_prop_era`）只按**名字**拦道具，槽位里的现代词它管不到。

    #388-U 起口径收紧：古装剧里凡是"薄铁皮 + 冲压/卷边/铆钉"的写法一律改成
    锻铁/木/陶/铜的手作形态；民国（republic）只拦现代容器那一档（旧物仍有铁皮制品）。
    """
    if not isinstance(slots, dict) or not slots:
        return slots
    _e = str(era or "").lower()
    _is_anc = _ancient_era(era)
    # #388-U 复测：民国（republic）原来也走"整件改陶罐"，把民国该有的铁皮油桶/白铁箱
    # 一起改掉了 —— 用户口径只限"古装一律不许金属冲压件"。民国只拦塑料/不锈钢这类
    # 明确晚于时代的材质，金属冲压件在这个年代是合理的。
    if not (_is_anc or _e == "republic"):
        return slots
    blob = " ".join(str(slots.get(k) or "") for k in
                    ("subject", "material", "details", "appearance")).lower()
    _MODERN_CAN = ("jerry can", "iron drum", "oil drum", "steel drum", "metal drum",
                   "fuel can", "canister", "galvanized", "sheet metal", "stamped steel",
                   "metal latch mechanism", "plastic container")
    if _is_anc:
        hit_can = any(w in blob for w in _MODERN_CAN)
        hit_stamp = any(w in blob for w in _STAMPED_METAL)
    else:
        hit_can = any(w in blob for w in ("plastic container", "stainless steel",
                                          "jerry can", "fuel can", "canister"))
        hit_stamp = False
    if not (hit_can or hit_stamp):
        return slots
    out = dict(slots)
    # #388-U 复测：整件改成陶罐只适用于**桶/罐/壶**这类容器；「铁皮箱」「铁皮盒」被整件
    # 换成油罐等于把剧情里的方箱删了（箱里要藏东西），只换工艺不换器物。
    _blob_all = (str(name or "") + " " + str(slots.get("subject") or "")).lower()
    _drum = any(w in _blob_all for w in ("桶", "罐", "壶", "can", "drum", "barrel", "jerry"))
    if hit_can and _drum:
        out["subject"] = ("a hand-built large glazed ceramic oil jar with a fitted wooden lid, "
                          "bound with two forged iron hoops")
        out["material"] = ("coarse glazed stoneware, matte wood lid, blackened forged iron hoops")
        det = str(slots.get("details") or "")
        for w in ("rusted", "dented", "industrial", "sheet metal", "latch mechanism"):
            det = det.replace(w, "")
        det = det.strip(" ,;，；")
        out["details"] = (det + ", pre-industrial handcraft, uneven hand-thrown surface"
                          if det else "pre-industrial handcraft, uneven hand-thrown surface")
        out["_era_can_fixed"] = True
        return out
    # 只有"冲压件"命中：保留器物本体，只把工业成型工艺换成锻打/木作，
    # 否则「铁皮箱」会被整件改成陶罐，剧情里的方箱就不见了。
    _sub = str(slots.get("subject") or "")
    for a, b in (("stamped steel", "hand-forged iron"), ("stamped metal", "hand-forged iron"),
                 ("stamped sheet", "hand-forged iron plate"),
                 ("sheet metal", "hand-forged iron plate"),
                 ("sheet-metal", "hand-forged iron plate"),
                 ("galvanized", "blackened"), ("galvanised", "blackened"),
                 ("tinplate", "blackened iron"), ("tin box", "wooden chest banded with iron"),
                 ("tin can", "clay jar"), ("riveted sheet", "iron plates joined with forged nails"),
                 ("rivet seams", "forged nail seams"), ("folded seam", "hammered edge"),
                 ("rolled seam", "hammered edge"), ("press-formed", "hand-beaten"),
                 ("冲压", "锻打"), ("白铁", "锻铁"), ("铁皮", "锻铁板"),
                 ("镀锌", "发黑锻铁"), ("马口铁", "锻铁"), ("铆钉", "锻钉"),
                 ("卷边", "锤打边")):
        _sub = _sub.replace(a, b)
    out["subject"] = _sub
    _mat = str(slots.get("material") or "")
    for a, b in (("stamped steel", "hand-forged iron"), ("galvanized steel", "blackened iron"),
                 ("sheet metal", "hand-forged iron plate"), ("tin", "blackened iron"),
                 ("铁皮", "锻铁"), ("镀锌", "发黑锻铁")):
        _mat = _mat.replace(a, b)
    out["material"] = _mat
    det = str(slots.get("details") or "")
    for a in ("folded seam", "rolled seam", "rivet seams", "冲压", "卷边", "铆钉缝"):
        det = det.replace(a, "")
    det = det.strip(" ,;，；")
    out["details"] = (det + ", hand-forged pre-industrial metalwork, hammer marks visible"
                      if det else "hand-forged pre-industrial metalwork, hammer marks visible")
    out["_era_stamp_fixed"] = True
    return out


# 【#388-V P27 现场】警徽出成"通用别针"：槽位只写 "a gold shield-shaped badge"，
# 底模给了一枚光面铜片 + 安全别针扣。徽章是"工艺感"极强的物件，不给工艺就没有可信度。
_BADGE_ZH = ("警徽", "徽章", "肩章", "胸章", "臂章", "证章", "帽徽", "奖章", "勋章")
_BADGE_EN = ("badge", "insignia", "shield pin", "chest pin", "emblem patch")


def badge_spec_text(name: str, slots: dict) -> str:
    """徽章/警徽的工艺与佩戴锚（#388-V）。不是徽章返回空串。"""
    blob = f"{name} {slots.get('subject') or ''} {slots.get('details') or ''}".lower()
    if not (any(t in f"{name} {slots.get('subject') or ''}{slots.get('details') or ''}"
                for t in _BADGE_ZH) or any(t in blob for t in _BADGE_EN)):
        return ""
    return ("die-struck brass badge with crisp raised relief edges, hard-fired enamel "
            "inlay in deep blue and red, slightly worn gold plating on the high points, "
            "flat pin back with a straight hinged pin and a rolled catch, "
            "mounted flat against the uniform chest")


def assemble_prop_prompt(slots: dict, preset_key: str, lifelike: bool = True,
                         fallback_subject: str = "", design_sheet: bool = True,
                         era: str = "") -> str:
    """道具提示词组装（第二章道具三分类理论）。

    2026-11-28 版式改版：道具资产从"白底单品图"改为 **道具设计图**
    （对齐 RHTV）：三视图 + 材质/纹样特写 + 尺寸线 + 手写标注 + 色卡，米黄纸纹底。
    白底单品规格 PROP_SPEC 只在 design_sheet=False 的旧通道保留。

    实测坑：本地 LLM 拆解偶发漏掉 subject 槽位，导致提示词里没有物品本体词，
    底模自由发挥出完全无关的物品（监控屏幕→皮球）。两层兜底：
    ① slots["subject"] 缺失时用 fallback_subject（道具名/描述）顶上；
    ② 中文名对 SDXL 无效但对 qwen_image 有效，且 rebuild-slots 会补英文槽位。
    """
    s = get_style(preset_key)
    category = _take(slots, "category") or "core"
    # 【#388】纸面道具槽位先过一遍"去塑料化"，否则下面的版式与主体词互相打架
    slots = paperize_prop_slots(fallback_subject, slots or {})
    # 【#388-O】古代剧里槽位写成现代工业容器的，先改成前工业器物
    if era:
        slots = eraize_prop_slots(fallback_subject, slots, era)
    subject = _take(slots, "subject") or (fallback_subject or "").strip()
    # 物品主体词前置（同场景：主体弱 → 风格锁/质感动词把人形拽进画面）
    head = [subject] if subject else []
    parts = head
    if design_sheet:
        # 扁平纸面道具（名单/车票/照片/信）不能套用"立体器物设计板"——
        # 那套 three-quarter view + carving 会把纸画成雕花器皿（实测「乘客名单」→ 古董花瓶）
        flat = is_flat_prop(subject, str(_take(slots, "details") or ""), fallback_subject)
        if flat:
            # 【#388】纸面道具的词面清洗：
            # ① subject 里带塑料/亚克力/屏幕/挂墙板 → 换成一张印刷纸，否则"判定是纸、
            #    但词说塑料"，模型出的是黑亮硬板（P27 排班表）；
            # ② details 里 "no readable letters" 与"文字要写出来"直接冲突，剔除；
            # ③ material 同理，纸面统一写"matte printed paper"。
            _conf = [w for w in _PAPER_CONFLICT
                     if w in f"{subject} {_take(slots, 'details')} {_take(slots, 'material')}".lower()]
            if _conf:
                subject = ("a single matte printed paper sheet, the printed rows are laid out "
                           "the way a real form is laid out")
                parts = [subject]
                slots = dict(slots or {})
                slots["material"] = ("matte uncoated printed paper, ink slightly sunk into "
                                     "the fibres")
                _d = str(_take(slots, "details") or "")
                for w in ("no readable letters", "unreadable letters", "no letters"):
                    _d = _d.replace(w, "")
                slots["details"] = _d.strip(" ,;")
        _has_text = bool((_take(slots, "text_content") or _take(slots, "text") or "").strip())
        if _has_text and flat:
            # 【#388】纸面道具的"正文"不能是道具名本身：`looks_textual()` 会把
            # 「画片」「排班表」这类名字自动补成 text_content，于是纸面印着"画片"两个大字。
            # paper_spec.blank=true（本来就该是空白/残迹的那类纸）时，名字不当正文用。
            _tc0 = (_take(slots, "text_content") or "").strip()
            _ps0 = slots.get("paper_spec") if isinstance(slots.get("paper_spec"), dict) else {}
            if _ps0.get("blank") and _tc0 and _tc0 == (fallback_subject or "").strip():
                slots = dict(slots or {})
                slots["text_content"] = ""
                _has_text = False
        parts.append((PROP_FLAT_DESIGN_SPEC_TEXT if _has_text else PROP_FLAT_DESIGN_SPEC)
                     if flat else PROP_DESIGN_SPEC)
    parts.append(style_lock_for("prop", preset_key))
    purpose = _take(slots, "purpose")
    if purpose:
        parts.append(f"story function: {purpose}")
    for key in ("era", "details"):
        v = _take(slots, key)
        if v:
            parts.append(v)
    # 牌面/券面/铭文上的具体文字：必须把文字本身写进提示词。
    # 实测（项目2「灵石兑换券」1024×1024，Qwen-Image）：只要提示词明确给出
    # "四个竖排汉字 灵石兑换券"，五个字全部写对；不给文字内容时只能出伪字。
    # 这是本地底模/云端通道共用的"准字"关键，所以放在道具组装里而不是某个模型分支。
    # 设计图模式下这段字同时是"牌面文字 + 面板旁的手写标注"，措辞要照顾两处。
    text_content = (_take(slots, "text_content") or _take(slots, "text") or "").strip()
    if text_content:
        parts.append(
            f'Chinese characters "{text_content}" visibly rendered on the surface '
            'and repeated as a hand-written annotation label beside the panel, '
            'accurate strokes, correctly spelled, no gibberish lettering')
    material = _take(slots, "material")
    if material:
        parts.append(f"material & color: {material}")
    # 【#388-V】徽章类补工艺锚：不给工艺，底模只会给一枚光面铜片 + 安全别针
    _badge = badge_spec_text(fallback_subject or "", slots)
    if _badge:
        parts.append(_badge)
    if category == "bond":
        interaction = _take(slots, "interaction")
        parts.append(f"interaction: {interaction or 'held and used by its owner'}")
    if category == "ambient" and not design_sheet:
        # 环境氛围道具在旧通道里要"虚化融进环境"；设计图模式必须主体清晰、居中可读，
        # 否则连轮廓都画不清（面板/标注全部失效）
        parts.append("worn aged patina, shallow depth of field, background blurred, "
                     "blended into environment")
    if not design_sheet:
        parts.append(PROP_SPEC)
    if lifelike:
        parts.append(lifelike_tokens(preset_key, human=False))
    from .style_vocab import style_vocab_positive
    parts.append(style_vocab_positive(preset_key, kinds=("style",)))
    parts.append(quality_suffix(preset_key, human=False))
    return ", ".join(p for p in parts if p)


def assemble_shot_prompt(shot_slots: dict, preset_key: str,
                         scene_concept: str, char_looks: list[str],
                         lifelike: bool = True, full_identity: bool = False) -> str:
    """分镜首帧提示词组装（第四章 6 模块公式 + 活人感机制）。"""
    s = get_style(preset_key)
    # 空镜（无角色入镜）：风格锁按场景适配，禁止人像专用词——
    # 无人画面带"皮肤毛孔/发丝/85mm 人像"词会让 SDXL 硬塞人或出油光材质
    parts = [style_lock_for("scene", preset_key) if not char_looks else s["style_lock"]]
    if scene_concept:
        parts.append(_clean(scene_concept))
    parts.extend(_clean(x) for x in char_looks if x)
    for key in ("subject_action", "light"):
        v = _take(shot_slots, key)
        if v:
            # 首帧只画一个瞬间："A before B" 会被画成上下两格同样的脸（2026-11-26 s1 现场）
            parts.append(single_moment(v) if key == "subject_action" else v)
    size = _take(shot_slots, "shot_size")
    if size:
        parts.append(f"{size} shot")
    camera = _take(shot_slots, "camera")
    if camera:
        parts.append(f"camera: {camera}")
    comp = _take(shot_slots, "composition")
    if comp:
        parts.append(comp)
    if lifelike:
        # 分镜永远用全量瑕疵（这是"活人感"主战场）；full_identity 只影响角色定妆资产
        parts.append(lifelike_tokens(preset_key, human=bool(char_looks), pose=bool(char_looks)))
    parts.append(quality_suffix(preset_key, human=bool(char_looks)))
    return ", ".join(p for p in parts if p)
