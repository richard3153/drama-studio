"""风格词库（2026-11-22 新增）：按风格锁挂载领域提示词包。

方法论来源（网络搜索综合）：
- 动漫系：Danbooru 词系对动漫特化模型（Animagine/Illustrious 等）远比自然语句有效——
  cel shading / clean lineart / screentone / speed lines / flat colors 这类短标签，
  且必须配「禁摄影词」负面（photorealistic 会把动漫模型拉向中间态脏画风）。
- 仙侠/国风系：xianxia / flowing immortal robes / spiritual energy aura / cloud sea /
  glowing talisman runes——服饰飘逸感+灵气特效+山水意境三段式（AI Style Atlas /
  国风词库方法论：服饰具体、场景有氛围、风格定调）。
- 特效词库（VFX prompt formula）：特效=颜色+形状+粒子+动势四要素
  （glowing blue energy orb, sparks, pulsing light），氛围粒子（dust/petals/mist）
  是低成本高级感的关键。
- 3D 系：subsurface scattering / raytraced reflections / volumetric light。

结构：FAMILY_VOCAB（族级兜底，按 style_family）+ PRESET_VOCAB（风格级覆盖，
如 xianxia 属 paint 族但词库完全不同）。
每包四类：style（风格锚）/ atmosphere（氛围）/ fx（特效）/ negative（族专属负面）。
"""
from __future__ import annotations

FAMILY_VOCAB: dict[str, dict[str, list[str]]] = {
    "anime": {
        "style": ["anime screencap", "cel shading", "clean lineart", "flat colors",
                  "expressive eyes with highlights", "soft bloom on highlights"],
        "atmosphere": ["painted background", "stylized dramatic lighting"],
        "fx": ["speed lines on fast motion", "glowing particle effects",
               "light rays through openings"],
        "negative": ["photorealistic, photograph, realistic skin texture, 3d render"],
    },
    "3d": {
        "style": ["stylized 3D render", "soft global illumination", "PBR materials",
                  "subtle subsurface scattering"],
        "atmosphere": ["volumetric light", "soft ambient occlusion"],
        "fx": ["volumetric god rays", "floating dust particles", "soft glow effects"],
        "negative": ["flat 2d drawing, cel shading, ink sketch"],
    },
    "paint": {
        "style": ["painterly brushwork", "textured pigment", "expressive strokes"],
        "atmosphere": ["poetic negative space", "misty layered depth"],
        "fx": ["drifting petals", "drifting cloud wisps", "ink-wash gradients"],
        "negative": ["photograph, hyperrealistic photo texture"],
    },
    "photo": {
        # 写实族质感词已由 QUALITY_SUFFIX/lifelike 承担，这里只补氛围与特效词
        "style": [],
        "atmosphere": ["atmospheric haze", "natural volumetric light"],
        "fx": ["drifting dust particles in light beams", "subtle lens flare"],
        "negative": ["anime, cartoon, cel shading, illustration"],
    },
}

# 风格级覆盖（命中即整包替换族兜底）
PRESET_VOCAB: dict[str, dict[str, list[str]]] = {
    "xianxia": {
        "style": ["xianxia fantasy aesthetic", "flowing immortal robes with wide sleeves",
                  "ink-wash undertones", "ancient Chinese architecture details"],
        "atmosphere": ["sea of clouds and misty peaks", "ethereal immortal realm",
                      "moonlit pavilion glow"],
        "fx": ["spiritual energy aura", "glowing talisman runes",
               "sword qi light trails", "floating glowing petals",
               "drifting cloud wisps", "soft spirit-fire glow"],
        "negative": ["photorealistic photograph, modern clothing, western fantasy armor"],
    },
    "guofeng_ink": {
        "style": ["Chinese ink wash painting", "five shades of ink",
                  "flying-white brush strokes", "generous negative space"],
        "atmosphere": ["misty mountains and water", "minimal poetic composition"],
        "fx": ["ink splatter dynamics", "bleeding ink edges", "brush gradient washes"],
        "negative": ["photorealistic photograph, saturated neon colors"],
    },
    "gongbi": {
        "style": ["gongbi meticulous painting", "fine ink outlines",
                  "mineral pigment layering", "silk scroll texture"],
        "atmosphere": ["ornate decorative composition", "classical elegance"],
        "fx": ["gold leaf accents", "delicate pattern details"],
        "negative": ["photorealistic photograph, loose sketchy brushwork"],
    },
    "guochao": {
        "style": ["guochao illustration style", "bold flat shapes with traditional motifs",
                  "vibrant red-gold palette accents"],
        "atmosphere": ["festive graphic energy", "modern-traditional fusion"],
        "fx": ["stylized auspicious cloud patterns", "decorative light bursts"],
        "negative": ["photorealistic photograph"],
    },
    "cyberpunk": {
        "style": ["cyberpunk aesthetic", "neon-lit night city", "high-tech low-life details"],
        "atmosphere": ["wet asphalt reflections", "atmospheric fog with neon spill"],
        "fx": ["holographic UI overlays", "neon glow and rim light",
               "electric arcs", "drifting illuminated particles"],
        "negative": ["rural pastoral setting, soft pastel palette"],
    },
    "steampunk": {
        "style": ["steampunk aesthetic", "brass gears and riveted copper", "victorian machinery"],
        "atmosphere": ["coal haze and warm lamplight", "workshop clutter"],
        "fx": ["steam bursts", "glowing pressure gauges", "sparks from mechanisms"],
        "negative": ["sleek modern minimalism"],
    },
    "film_noir": {
        "style": ["film noir aesthetic", "high contrast black and white", "hard shadows"],
        "atmosphere": ["smoky haze", "venetian blind light slats", "rain-slicked streets"],
        "fx": ["cigarette smoke wisps", "dramatic chiaroscuro shadows"],
        "negative": ["bright cheerful palette, flat even lighting"],
    },
    "hk_retro": {
        "style": ["1990s Hong Kong film look", "anamorphic widescreen feel",
                  "teal-orange grade with warm tungsten"],
        "atmosphere": ["neon street signs in rain", "crowded urban night"],
        "fx": ["practical neon glow", "smoky bar haze"],
        "negative": ["modern minimalist interiors"],
    },
    "ghibli": {
        "style": ["whimsical hand-painted animation look", "painterly backgrounds",
                  "warm natural palette"],
        "atmosphere": ["gentle diffuse daylight", "lush lived-in nature"],
        "fx": ["floating pollen and petals", "soft wind-blown grass motion"],
        "negative": ["photorealistic photograph, harsh neon lighting"],
    },
    "manga_bw": {
        "style": ["black and white manga panel", "screentone dot shading",
                  "bold ink lines", "heavy ink blacks"],
        "atmosphere": ["high contrast dramatic framing"],
        "fx": ["radial speed lines", "impact frame flashes", "halftone gradients"],
        "negative": ["full color, photorealistic photograph"],
    },
    "korean_webtoon": {
        "style": ["webtoon color style", "clean semi-painterly rendering",
                  "soft gradient shading"],
        "atmosphere": ["trendy urban or romantic lighting"],
        "fx": ["soft bloom highlights", "sparkle accents on emotion beats"],
        "negative": ["rough sketch lines, photorealistic photograph"],
    },
    "chibi_q": {
        "style": ["chibi proportions, big head small body", "thick clean outlines",
                  "simple flat colors"],
        "atmosphere": ["cute rounded shapes", "playful bright palette"],
        "fx": ["sparkle and star accents", "bouncy motion smears"],
        "negative": ["realistic anatomy, photorealistic photograph"],
    },
    "pixel_art": {
        "style": ["16-bit pixel art", "visible pixel grid", "limited palette with dithering"],
        "atmosphere": ["retro console game aesthetic"],
        "fx": ["pixel sparkle effects", "parallax background layers"],
        "negative": ["smooth anti-aliased rendering, photorealistic photograph"],
    },
    "american_comic": {
        "style": ["western comic book art", "bold inking", "halftone print texture",
                  "dynamic foreshortening"],
        "atmosphere": ["high contrast action lighting"],
        "fx": ["impact bursts", "action motion lines"],
        "negative": ["soft anime pastel palette"],
    },
    "synthwave": {
        "style": ["synthwave aesthetic", "chrome gradients", "sunset grid horizon"],
        "atmosphere": ["retro-futuristic neon dusk"],
        "fx": ["glowing wireframe grid", "neon laser lines", "scanline shimmer"],
        "negative": ["natural daylight realism"],
    },
    "game_cg": {
        "style": ["AAA game cinematic CG", "raytraced reflections", "detailed material shaders"],
        "atmosphere": ["epic scale environment lighting", "volumetric fog"],
        "fx": ["volumetric god rays", "ember particles", "energy glow effects"],
        "negative": ["flat cel shading, rough sketch"],
    },
    "pixar_3d": {
        "style": ["family-friendly stylized 3D animation", "appealing rounded shapes",
                  "soft subsurface scattering skin"],
        "atmosphere": ["warm inviting key light", "clean appealing color harmony"],
        "fx": ["soft sparkle particles", "bouncy squash-stretch energy"],
        "negative": ["photorealistic photograph, gritty realism"],
    },
    "guofeng_3d": {
        "style": ["Chinese fantasy 3D render", "guofeng ornament detail",
                  "soft cel-leaning shading on 3D forms"],
        "atmosphere": ["immortal mountain vistas", "flowing silk and cloud mist"],
        "fx": ["spiritual energy ribbons", "glowing rune circles", "drifting petals"],
        # 【#320】P17 s1 实测：只写 "photorealistic photograph" 挡不住 Qwen 编辑通道
        # （init=场景图、denoise 0.92 时它会把写实照片的材质一起抄过来），
        # 首帧出成真人夜街剧照。补足"实拍/真皮/毛孔/纪录片"这一族词。
        "negative": ["photorealistic photograph, live-action film still, DSLR photo, "
                     "real human skin texture, visible pores, documentary footage, "
                     "realistic costume fabric photo"],
    },
    "disney_2d": {
        "style": ["classic hand-drawn feature animation look", "expressive squash-and-stretch shapes",
                  "rich painted backgrounds"],
        "atmosphere": ["storybook warm lighting"],
        "fx": ["magical sparkle trails", "exaggerated motion flourishes"],
        "negative": ["photorealistic photograph"],
    },
    "anime_soft": {
        "style": ["soft anime illustration", "delicate lineart", "pastel palette",
                  "light bloom"],
        "atmosphere": ["gentle warm glow", "airy soft focus background"],
        "fx": ["soft sparkle particles", "petals drifting"],
        "negative": ["hard noir shadows, photorealistic photograph"],
    },
    "anime_2d": {
        "style": ["modern TV anime style", "3-tone cel shading", "thin clean lineart"],
        "atmosphere": ["crisp highlights", "stylized directional lighting"],
        "fx": ["speed lines on fast motion", "glowing particle effects"],
        "negative": ["photorealistic photograph, realistic skin texture, 3d render"],
    },
    "ukiyoe": {
        "style": ["ukiyo-e woodblock print", "flat color planes with bold outlines",
                  "wood grain texture"],
        "atmosphere": ["stylized wave and cloud motifs"],
        "fx": ["stylized wind swirls", "carved line accents"],
        "negative": ["photorealistic photograph, 3d render"],
    },
    "thick_paint": {
        "style": ["thick impasto digital painting", "visible bold brushstrokes",
                  "rich layered colors"],
        "atmosphere": ["dramatic painterly light"],
        "fx": ["paint splatter energy", "palette-knife texture strokes"],
        "negative": ["flat vector shapes, photorealistic photograph"],
    },
    "watercolor": {
        "style": ["watercolor painting", "bleeding wet edges", "translucent washes",
                  "visible paper texture"],
        "atmosphere": ["soft organic edges", "airy light atmosphere"],
        "fx": ["color bloom accidents", "granulating pigment texture"],
        "negative": ["hard digital outlines, photorealistic photograph"],
    },
    "jp_fresh": {
        "style": ["fresh Japanese film look", "airy high-key exposure", "clean gentle palette"],
        "atmosphere": ["soft daylight windows", "breezy summer mood"],
        "fx": ["gentle lens flare", "dust motes in sunlight"],
        "negative": ["heavy noir shadows"],
    },
    "fashion_edito": {
        "style": ["high fashion editorial photography", "controlled studio styling",
                  "graphic composition"],
        "atmosphere": ["sculpted directional light"],
        "fx": ["subtle wind on fabric"],
        "negative": ["anime, cartoon, illustration"],
    },
    "documentary": {
        "style": ["documentary photography feel", "available-light realism",
                  "unposed candid framing"],
        "atmosphere": ["authentic location atmosphere"],
        "fx": ["natural ambient particles"],
        "negative": ["anime, cartoon, dramatic studio lighting"],
    },
    "cinematic_film": {
        # 不用 anamorphic widescreen framing：竖屏画布下会诱发上下拼接构图（#78）
        "style": ["cinematic film still", "shallow depth of field",
                  "teal-orange color grading"],
        "atmosphere": ["motivated practical lighting", "atmospheric depth"],
        "fx": ["subtle anamorphic lens flare", "drifting dust in light beams"],
        "negative": ["flat tv drama lighting, anime"],
    },
    "shonen": {
        "style": ["shonen action anime style", "dynamic composition", "saturated colors",
                  "high contrast"],
        # 氛围词保持中性：原 "intense battle energy" 灌进空镜概念图会让模型凭空造打斗
        "atmosphere": ["heroic high-energy mood"],
        "fx": ["radial speed lines", "impact sparks", "energy burst shockwaves"],
        "negative": ["photorealistic photograph"],
    },
    # ---------- 风格库扩充（2026-11-28，配合 style_presets 新增 24 风格）----------
    # 只给"画风差异大、需要独立特效/氛围语言"的风格建包；其余新风格走族兜底即可
    # （兜底不会串味：族负向已按 3d/动漫/绘画分开，见 _ANTI_NEG_BY_FAM）。
    "anime_thick": {
        "style": ["2.5D thick-paint anime rendering", "soft digital brush blending",
                  "rim-lit glossy highlights"],
        "atmosphere": ["dramatic colored key light", "soft gradient background"],
        "fx": ["glowing rim light bloom", "floating light particles"],
        # 【#342】P21 s3 实测：空镜（无人物/无参考图、只靠文字）时，原来这条负向
        # 挡不住 Qwen 把巷子画成写实照片（QC 判「要 2D 动画、画面是写实」）。
        # 补足「实拍/真皮/毛孔/纪录片/沥青照片」这一族（同 guofeng_3d #320 的教训）。
        "negative": ["flat cel shading, photorealistic photograph, live-action film still, "
                     "DSLR photo, real human skin texture, visible pores, documentary footage, "
                     "realistic asphalt photo texture, 3d render, octane render"],
    },
    "guoman": {
        "style": ["chinese donghua animation style", "semi-realistic cel shading",
                  "ornate fantasy costume embroidery"],
        "atmosphere": ["immortal mountain backdrop", "cinematic bloom haze"],
        "fx": ["glowing spell sigils", "spirit energy ribbons", "floating embers"],
        "negative": ["japanese school uniform, western fantasy armor"],
    },
    "illustrious": {
        "style": ["highly detailed anime illustration", "intricate hair strands",
                  "layered fabric folds", "illustrator-grade rendering"],
        "atmosphere": ["pastel-to-neon gradient lighting", "bokeh light dots"],
        "fx": ["sparkle highlights", "soft lens bloom"],
        "negative": ["rough sketch, flat colors, photorealistic photograph"],
    },
    "blind_box": {
        "style": ["designer toy vinyl figure", "glossy toy surface", "chunky stylized shape"],
        "atmosphere": ["clean pastel studio backdrop", "softbox product lighting"],
        "fx": ["specular highlight sweep", "floating sparkle accents"],
        "negative": ["realistic human skin, gritty realism, photograph of a real person"],
    },
    "clay_stopmotion": {
        "style": ["plasticine clay sculpture", "hand-sculpted texture", "visible fingerprints"],
        "atmosphere": ["miniature set lighting", "warm practical lamps"],
        "fx": ["dust motes on miniature set", "subtle frame-by-frame jitter"],
        "negative": ["smooth cgi render, photorealistic photograph"],
    },
    "iso_25d": {
        "style": ["isometric 2.5D render", "clean geometric shapes", "soft ambient occlusion"],
        "atmosphere": ["diorama studio lighting", "plain gradient backdrop"],
        "fx": ["floating UI markers", "soft contact shadows"],
        "negative": ["first-person perspective, photorealistic photograph, cluttered detail"],
    },
    "blueprint": {
        "style": ["technical blueprint linework", "white lines on cyan paper",
                  "precise construction grid"],
        "atmosphere": ["flat schematic presentation", "no shading, value from line weight"],
        "fx": ["dimension ticks and arrows", "section hatch marks"],
        "negative": ["painterly brush texture, photorealistic photograph, colored rendering"],
    },
    "wasteland": {
        "style": ["post-apocalyptic realism", "rusted metal and dust film",
                  "bleached sunlight, high contrast"],
        "atmosphere": ["dust haze horizon", "abandoned industrial ruin"],
        "fx": ["blowing sand and ash", "heat shimmer"],
        "negative": ["clean modern city, lush green paradise"],
    },
    "dark_gothic": {
        "style": ["dark gothic art", "ornate black iron filigree", "cold desaturated palette"],
        "atmosphere": ["candle-lit gloom", "vast cathedral shadow"],
        "fx": ["drifting ash", "flickering candle glow"],
        "negative": ["bright cheerful palette, cute cartoon"],
    },
    "linocut": {
        "style": ["linocut relief print", "carved gouge linework", "flat ink blocks"],
        "atmosphere": ["high contrast print composition"],
        "fx": ["ink texture grain", "carved hatch marks"],
        "negative": ["smooth digital gradient, photorealistic photograph"],
    },
    # ---------- 补齐（2026-12-06）：19 个风格原本吃族兜底会串味 ----------
    # 判据：族兜底的 style/atmosphere/fx 与本风格画种冲突（例：扁平矢量吃
    # paint 族的 brushwork/花瓣特效；炭笔吃 ink-wash 渐变），给整包替换
    "photoreal": {
        # photo 族的 style 段是空的（质感交给 QUALITY_SUFFIX），这里补场景中性的
        # 写实锚词，避免"内景特写"镜头一个风格词都不注入。
        # 注意：不许写死光源/时段（早先写成 "natural window daylight"，夜景镜头
        # 被强行改成白天，实测出图直接丢了 night 氛围）
        "style": ["documentary photography", "shallow depth of field",
                  "true-to-life color science", "35mm prime lens look"],
        "atmosphere": ["unposed real-world ambience", "practical light sources in frame"],
        "fx": ["fine airborne dust in light shafts", "subtle sensor noise"],
        "negative": ["anime, cartoon, cel shading, illustration, 3d render"],
    },
    "oil_painting": {
        "style": ["classical oil painting", "thick impasto brushwork",
                  "deep glazed color layers", "canvas weave texture"],
        "atmosphere": ["chiaroscuro stage light", "rich varnished tonality"],
        "fx": ["visible palette-knife ridges", "glowing varnish sheen"],
        "negative": ["flat vector graphic, digital airbrush, anime lineart"],
    },
    "flat_vector": {
        # "clean crisp edges" 原本和画质尾撞词，双重强化几何后实测把公交站画成大楼幕墙
        "style": ["flat vector illustration", "geometric simplified shapes",
                  "solid unmodulated color fills"],
        "atmosphere": ["poster-like flat background", "restrained duotone palette"],
        "fx": ["subtle geometric shape accents", "soft flat drop shadows"],
        "negative": ["painterly brush texture, oil paint, photorealistic photograph, 3d render"],
    },
    "fantasy_art": {
        "style": ["epic fantasy digital painting", "dramatic volumetric light shafts",
                  "ornate armor and rune motifs", "sweeping scale"],
        "atmosphere": ["mythic storm-lit sky", "ancient ruin grandeur"],
        "fx": ["glowing ember motes", "arcane glyph glow"],
        "negative": ["flat vector, corporate minimalism, photorealistic photograph"],
    },
    "low_poly": {
        "style": ["low poly 3D art", "faceted flat-shaded polygons",
                  "clean triangulated silhouettes", "limited vibrant palette"],
        "atmosphere": ["minimal geometric environment", "soft gradient backdrop"],
        "fx": ["polygonal shard drift", "flat ambient occlusion patches"],
        "negative": ["photorealistic texture, high-poly detail, painterly brushwork"],
    },
    "anime_90s": {
        "style": ["1990s retro anime cel", "hand-painted cel shading",
                  "simple two-tone shadows", "soft VHS color bleed"],
        "atmosphere": ["nostalgic muted sunset", "grainy TV broadcast look"],
        "fx": ["VHS scanline jitter", "film grain dust"],
        "negative": ["modern 3d render, glossy digital airbrush, photorealistic photograph"],
    },
    "colored_pencil": {
        "style": ["colored pencil drawing", "waxy layered hatching",
                  "visible pencil tooth grain", "soft blended shading"],
        "atmosphere": ["sketchbook warm paper tone", "gentle diffused lighting"],
        "fx": ["pencil stroke texture noise", "eraser smudge haze"],
        "negative": ["oil paint impasto, photorealistic photograph, 3d render, digital airbrush"],
    },
    "charcoal": {
        "style": ["charcoal sketch", "rough expressive smudges",
                  "grainy paper tooth", "high contrast black darks"],
        "atmosphere": ["monochrome chiaroscuro", "raw unfinished edge"],
        "fx": ["charcoal dust smudge", "erasure streaks"],
        "negative": ["colorful palette, ink wash gradient, photorealistic photograph"],
    },
    "marker_sketch": {
        "style": ["alcohol marker sketch", "translucent overlapping strokes",
                  "bold graphic color blocks", "loose confident linework"],
        "atmosphere": ["sketchbook design sheet feel"],
        "fx": ["marker bleed edges", "highlighter glow patch"],
        "negative": ["oil paint, photorealistic photograph, 3d render, fine airbrush"],
    },
    "riso_print": {
        "style": ["risograph print", "limited two-tone spot ink",
                  "visible misregistration offset", "coarse halftone dots"],
        "atmosphere": ["bold flat poster composition"],
        "fx": ["misprint ghosting", "halftone dot shimmer"],
        "negative": ["smooth gradient, photorealistic photograph, painterly brushwork"],
    },
    "paper_cut": {
        "style": ["layered paper cut collage", "hand-cut torn edges",
                  "flat colored paper shapes", "soft physical drop shadows"],
        "atmosphere": ["depth-stacked paper layers"],
        "fx": ["paper fiber texture", "layer parallax shift"],
        "negative": ["painterly brush texture, photorealistic photograph, 3d render"],
    },
    "gouache": {
        "style": ["opaque gouache illustration", "matte flat paint layers",
                  "visible brush edges", "muted storybook palette"],
        "atmosphere": ["soft storybook daylight"],
        "fx": ["matte pigment granulation", "dry-brush edge"],
        "negative": ["glossy oil impasto, photorealistic photograph, 3d render"],
    },
    "plush_toy": {
        "style": ["plush toy look", "soft fuzzy fabric fibers",
                  "embroidered stitch details", "rounded huggable shapes"],
        "atmosphere": ["soft studio softbox light", "pastel seamless backdrop"],
        "fx": ["fabric fiber fuzz", "gentle squash bounce"],
        "negative": ["hard plastic surface, glossy vinyl, photorealistic photograph"],
    },
    "voxel": {
        "style": ["voxel art", "everything built from visible cubes",
                  "blocky stepped edges", "limited palette"],
        "atmosphere": ["isometric game camera", "crisp cube-shadow grid"],
        "fx": ["cube assembly burst", "blocky particle debris"],
        "negative": ["smooth curved surface, photorealistic texture, painterly brushwork"],
    },
    "mecha_hard": {
        "style": ["hard-surface mecha CG", "panel-lined mechanical detail",
                  "matte gunmetal and caution decals", "industrial greebles"],
        "atmosphere": ["hangar floodlight", "steam and hydraulic haze"],
        "fx": ["thruster heat bloom", "spark and coolant spray"],
        "negative": ["organic soft shapes, plush fabric, painterly brushwork"],
    },
    "y2k_gloss": {
        "style": ["Y2K chrome gloss aesthetic", "liquid metal reflections",
                  "bubble translucent plastic", "electric blue and silver"],
        "atmosphere": ["fisheye wide-angle pop energy", "studio ring-light sheen"],
        "fx": ["chrome flare bloom", "bubble refraction glint"],
        "negative": ["matte paper texture, vintage film grain, painterly brushwork"],
    },
    "vaporwave": {
        "style": ["vaporwave pastel aesthetic", "marble statue and palm motif",
                  "soft pink and cyan gradient", "low-fi VHS texture"],
        "atmosphere": ["endless mall emptiness", "dreamy slow-motion haze"],
        "fx": ["VHS tracking glitch", "floating geometric primitives"],
        "negative": ["gritty realism, harsh contrast, photorealistic photograph"],
    },
    "tech_wire": {
        "style": ["holographic wireframe render", "glowing mesh topology lines",
                  "dark void background", "cyan and magenta data glow"],
        "atmosphere": ["floating schematic void", "scanning grid horizon"],
        "fx": ["data stream particles", "wireframe build-up sweep"],
        "negative": ["solid painted texture, painterly brushwork, photorealistic photograph"],
    },
    "glass_neon": {
        "style": ["glassmorphism UI render", "frosted translucent panels",
                  "neon rim light refraction", "clean gradient backdrop"],
        "atmosphere": ["soft bokeh neon glow", "layered depth of glass panes"],
        "fx": ["glass refraction caustics", "neon bloom halo"],
        "negative": ["rough handmade texture, oil paint, photorealistic photograph"],
    },
}


def _pack(preset_key: str) -> dict[str, list[str]]:
    from .style_presets import style_family   # 延迟导入，避免与 style_presets 循环
    p = PRESET_VOCAB.get((preset_key or "").strip())
    if p:
        return p
    return FAMILY_VOCAB.get(style_family(preset_key), FAMILY_VOCAB["photo"])


def style_vocab_positive(preset_key: str, kinds: tuple = ("style", "atmosphere", "fx")) -> str:
    """风格词库正向 token 串。kinds 控制取哪几类：角色三视图只要 style（特效词
    会让设定图出现剑气/灵光，污染参考图），场景/镜头取全量。"""
    pack = _pack(preset_key)
    parts = []
    for k in kinds:
        parts.extend(x for x in pack.get(k, []) if x)
    return ", ".join(parts)


def style_vocab_negative(preset_key: str) -> str:
    """风格词库负面 token 串（防风格串味：动漫禁摄影词、写实禁动漫词等）。"""
    return ", ".join(x for x in _pack(preset_key).get("negative", []) if x)


# ============================================================
# 题材词库（GENRE_VOCAB，2026-11-22 新增）：红果短剧爆款反向解析。
# 与风格词库正交：风格锁管「画什么画风」，题材锁管「画面像不像这个题材的爆款」。
# 数据来源（网络搜索）：
# - 母题分布（电影界 2026-10 全平台统计）：复仇 1053 部 > 隐身份 526 > 豪门言情 520
#   > 奇幻超自然 425 > 强势女主 412 > 契约婚姻 345 > 再度逆袭 334 > 草根翻身 296；
# - 红果官方激励六大品类：玄幻仙侠/历史古代/都市玄幻/悬疑犯罪/都市种田/奇幻脑洞；
# - 800 部红果剧名高频词：重生/逆袭/闪婚/总裁/战神/神医/打脸/赘婿/团宠；
# - 光比公式（抖音 AI 短剧方法论）：甜宠 1-2:1 高调柔光 / 剧情 3:1 中调 /
#   悬疑复仇 6:1 低调侧逆光 / 权谋伦勃朗 10:1 三角光 / 惊悚剪影 16:1+；
# - 场景语言（竖店/横店基地实测）：总裁家黑白灰轻奢+真皮沙发+石纹墙、
#   豪门「亿级观感」双层楼梯别墅、灰姑娘低顶出租屋、年代厂区暖钨丝。
# 每包五类：setting（典型场景）/ wardrobe（服化道）/ mood（光比情绪）/
#           hooks（名场面视觉钩子）/ negative（题材反串味）。
# ============================================================
GENRE_VOCAB: dict[str, dict[str, list[str]]] = {
    # ---------- 男频 ----------
    "war_god": {  # 战神归来/隐身份强者（男频第一大母题）
        "setting": ["opulent banquet hall with chandelier", "corporate boardroom",
                    "underground fight club", "luxury hotel lobby"],
        "wardrobe": ["military-style long coat with insignia", "sharp tailored black suit",
                     "subtle medal ribbon and scar details"],
        "mood": ["low-key dramatic lighting with deep shadows", "hero reveal backlight",
                 "cold steel-blue grade with warm highlight accents"],
        "hooks": ["low-angle hero entrance stepping out of a black car",
                  "slow-motion crowd turning their heads in awe",
                  "insignia or ring close-up reveal", "former bullies frozen mid-sneer"],
        "negative": ["childish cartoonish props, playful bright pastel set dressing"],
    },
    "zhuixu": {  # 赘婿逆袭
        "setting": ["wealthy family mansion dining hall", "cramped in-laws living room",
                    "modern corporate office"],
        "wardrobe": ["worn grey hoodie (hidden identity phase)",
                     "transformation into tailored designer suit",
                     "cheap slippers contrast with luxury surroundings"],
        "mood": ["humiliating cool fluorescent tone shifting to triumphant warm backlight",
                 "medium contrast with strong single-source key"],
        "hooks": ["contract torn in half close-up", "family heirloom ring reveal",
                  "in-laws' shocked gasping reaction shots",
                  "luxury motorcade arriving at humble doorway"],
        "negative": ["openly heroic heroic costume, fantasy armor"],
    },
    "shenhao": {  # 神豪/都市异能
        "setting": ["penthouse with skyline view", "supercar showroom",
                    "luxury shopping mall atrium", "private jet cabin"],
        "wardrobe": ["designer streetwear with luxury watch",
                     "limited sneakers and statement accessories"],
        "mood": ["neon night reflections on wet streets", "high-contrast glamour lighting",
                 "rich gold-teal commercial grade"],
        "hooks": ["black metal credit card placed on table", "cash raining down",
                  "luxury goods macro beauty shots", "envious onlookers whispering"],
        "negative": ["shabby rundown environment, poor rural setting"],
    },
    "dushi_xuanhuan": {  # 都市玄幻/天师捉妖
        "setting": ["old taoist temple with incense smoke", "modern city night alley",
                    "haunted old apartment", "antique shop interior"],
        "wardrobe": ["taoist robe hem peeking under modern jacket",
                     "brass compass and cinnabar brush props"],
        "mood": ["cold blue night with golden talisman glow accents",
                 "flickering practical lights, uneasy green casts"],
        "hooks": ["glowing yellow talisman paper burning with spirit flame",
                  "evil aura wisps recoiling from light", "brass bell ringing close-up"],
        "negative": ["pastoral idyllic countryside, bright daylight cheerfulness"],
    },
    "xuanhuan_xianxia": {  # 玄幻仙侠（漫剧第一大品类，配合 xianxia 风格锁）
        "setting": ["immortal sect hall with floating platforms",
                    "thunder tribulation peak", "spirit beast forest",
                    "cultivation cave with glowing pools"],
        "wardrobe": ["sect disciple robes with jade belt", "elder robes with cloud patterns"],
        "mood": ["awe-inspiring vast scale lighting", "storm light before breakthrough"],
        "hooks": ["cultivation aura burst with ground-crack shockwave",
                  "giant spirit beast silhouette behind mist",
                  "lightning tribulation column from dark clouds",
                  "level-up light pillar enveloping the body"],
        "negative": ["modern city buildings, everyday casual clothing, "
                     # 【#339】P20 s1/s9：地下室先验会自己补光源，出来两盏玻璃罩煤油灯
                     # （黄铜底座 + 玻璃灯罩），玄幻墓室直接穿帮成民国道具。
                     "glass oil lamp, kerosene lantern, gas lamp, electric lamp, "
                     "modern lantern, plastic, glass shards"],
    },
    "lishi_quanmou": {  # 历史权谋/家国
        "setting": ["imperial court hall with dragon pillars", "war military tent",
                    "candle-lit night study with maps"],
        "wardrobe": ["historical court robes with rank embroidery", "lamellar armor",
                     "scholar robe with hair crown"],
        "mood": ["Rembrandt triangle lighting at 10:1 contrast",
                 "candlelight pools in vast dark halls"],
        "hooks": ["imperial edict scroll unrolling close-up",
                  "chess pieces being placed as power metaphor",
                  "kneeling ministers rows in depth", "secret letter by candlelight"],
        "negative": ["modern furniture, contemporary clothing"],
    },
    "niandai": {  # 年代逆袭（80/90 年代）
        "setting": ["1980s state factory dormitory", "old street with bicycles",
                    "factory office with enamel mugs", "family home with checkered tablecloth"],
        "wardrobe": ["era-accurate worker jacket and padded coat",
                     "twin braids and plain cotton dress"],
        "mood": ["warm tungsten nostalgia grade", "sunlit dust in old rooms",
                 "faded film-color palette"],
        "hooks": ["bicycle streams on morning street", "black-and-white TV glow",
                  "grain ration tickets and enamel basin close-ups",
                  "family confrontation around dinner table"],
        "negative": ["smartphones, modern appliances, contemporary fashion"],
    },
    "xuanyi": {  # 悬疑犯罪
        "setting": ["interrogation room with single lamp", "rain-slick night alley",
                    "taped-off crime scene", "evidence-board covered wall"],
        "wardrobe": ["dark trench coat", "plain detective casual wear"],
        "mood": ["low-key 6:1 side backlight", "cold desaturated grade",
                 "hard chiaroscuro with deep blacks"],
        "hooks": ["flickering fluorescent lamp", "evidence bag close-up",
                  "silhouette standing in doorway", "rain streaks on window glass"],
        "negative": ["bright cheerful pastel palette, comedy props"],
    },
    "zhongtian": {  # 都市种田/乡村致富
        "setting": ["sunlit village farmland", "farmhouse courtyard with harvest",
                    "rural market stalls", "greenhouse rows"],
        "wardrobe": ["plain practical rural workwear", "straw hat and rolled sleeves"],
        "mood": ["golden-hour warm abundance", "fresh morning haze over fields"],
        "hooks": ["overflowing harvest baskets close-up", "chickens and livestock bustle",
                  "first money bundle counted at market", "villagers' amazed gathering"],
        "negative": ["neon cyberpunk city, luxury penthouse"],
    },
    # ---------- 女频 ----------
    "zongcai": {  # 霸总甜宠/闪婚契约（女频基本盘）
        "setting": ["glass-walled CEO office overlooking city", "luxury penthouse living room",
                    "grand wedding venue", "five-star hotel suite"],
        "wardrobe": ["haute couture three-piece suit", "elegant evening dress",
                     "silky slip dress and robe details"],
        "mood": ["bright soft high-key glamour at 1-2:1 light ratio",
                 "honey-warm romantic grade", "window sheer diffused daylight"],
        "hooks": ["wall-slam silhouette shadow", "marriage contract papers on desk",
                  "diamond ring sparkle close-up", "jealous rival reaction cutaway"],
        "negative": ["grimy slum environment, violent gore"],
    },
    "danvzhu": {  # 大女主复仇/打脸虐渣
        "setting": ["luxury banquet confrontation", "boardroom takeover scene",
                    "rooftop at dusk", "rain-soaked street outside mansion"],
        "wardrobe": ["sharp-shouldered power suit", "scarlet evening gown",
                     "red lipstick and minimal jewelry"],
        "mood": ["cold elegant grade with dramatic rim light",
                 "strong contrast confrontation lighting"],
        "hooks": ["slow-motion entrance with hair flip", "champagne glass set down sharply",
                  "exposed evidence on projector screen",
                  "former betrayers' faces draining of color"],
        "negative": ["damsel-in-distress helpless pose, frumpy plain wardrobe"],
    },
    "gongdou": {  # 宫斗重生
        "setting": ["imperial palace chamber with silk drapes", "throne hall",
                    "palace garden with plum blossoms", "cold-side palace courtyard"],
        "wardrobe": ["court concubine dress with gold hairpins", "phoenix embroidery details",
                     "formal audience robes"],
        "mood": ["candle-lit intrigue with deep red-gold palette",
                 "shaft of light through lattice window"],
        "hooks": ["poisoned tea ripple close-up", "kneeling palace maids in rows",
                  "phoenix hairpin glinting ominously",
                  "rebirth flashback desaturation contrast"],
        "negative": ["modern clothing, contemporary architecture"],
    },
    "mengbao": {  # 萌宝/团宠甜宠
        "setting": ["warm bright family home", "kindergarten classroom",
                    "sunny park playground", "cozy bakery cafe"],
        "wardrobe": ["matching family casual outfits", "adorable kids' designer clothes"],
        "mood": ["airy high-key daylight", "soft pastel warm grade"],
        "hooks": ["cute kid tugging parent's sleeve", "heart-warming family meal",
                  "surprise gift box reveal", "tiny matching accessories close-up"],
        "negative": ["dark horror atmosphere, violence"],
    },
    "qihuan_naodong": {  # 奇幻脑洞/系统流
        "setting": ["modern city overlaid with holographic interface",
                    "ordinary apartment with glowing system portal"],
        "wardrobe": ["everyday casual clothes with glowing tech accessory"],
        "mood": ["cyan-magenta system glow against ordinary lighting",
                 "semi-transparent UI reflections on face"],
        "hooks": ["floating translucent system panel with quest text",
                  "level-up golden glow sweep", "inventory pop-up cards in air",
                  "countdown timer hologram"],
        "negative": ["fully fantasy medieval world, no-system setting cues"],
    },
}

GENRE_LABELS: dict[str, str] = {
    "war_god": "战神归来/隐身份强者", "zhuixu": "赘婿逆袭", "shenhao": "神豪/都市异能",
    "dushi_xuanhuan": "都市玄幻/天师捉妖", "xuanhuan_xianxia": "玄幻仙侠",
    "lishi_quanmou": "历史权谋", "niandai": "年代逆袭", "xuanyi": "悬疑犯罪",
    "zhongtian": "种田致富", "zongcai": "霸总甜宠/闪婚", "danvzhu": "大女主复仇/打脸",
    "gongdou": "宫斗重生", "mengbao": "萌宝团宠", "qihuan_naodong": "奇幻脑洞/系统流",
}


def era_family(genre_key: str) -> str:
    """【#342】项目年代族：modern / period / any。

    年代守卫过去只在镜头层（prompt_optimizer._premodern）按画面线索判断，
    资产槽位层完全没判：P21（奇幻脑洞·现代都市）的「雨伞」被 LLM 槽位写成
    `classic black oil-paper umbrella … brass ribs`（油纸伞 + 铜伞骨），
    现代外卖员撑古装伞。这里从题材 setting/wardrobe 词表判年代族，
    让拆解宪法与槽位重铸都能拿到同一个判据。
    """
    spec = GENRE_VOCAB.get(genre_key or "") or {}
    bag = " ".join(str(x) for k in ("setting", "wardrobe")
                   for x in (spec.get(k) or [])).lower()
    if not bag:
        return "any"
    if any(w in bag for w in ("modern", "city", "urban", "apartment", "office", "school",
                              "hospital", "street", "subway", "convenience", "smartphone",
                              "car", "internet", "campus", "neon", "factory", "dormitory")):
        return "modern"
    if any(w in bag for w in ("ancient", "imperial", "dynasty", "sect", "palace", "temple",
                              "jianghu", "martial", "immortal", "cultivation", "medieval",
                              "warrior", "wuxia")):
        return "period"
    return "any"


def style_genre_positive(genre_key: str,
                         kinds: tuple = ("setting", "wardrobe", "mood", "hooks"),
                         max_hooks: int | None = None,
                         rotate: int = 0,
                         hook_hint: str = "") -> str:
    """题材词库正向 token 串。默认全量（setting+wardrobe+mood+hooks）；
    镜头层可按需收缩，如只要 mood+hooks。

    max_hooks / rotate / hook_hint（2026-12-05）：hooks 是"名场面视觉钩子"，
    一个题材有 3-4 条，每镜全塞会把互不相干的东西画进同一帧——现场 s10
    （ICU 病房两男进门、无特效）被塞了"浮空系统面板 + 升级金光 + 空中背包卡片 +
    倒计时全息"四件套，画面直接错戏。现在：
      max_hooks=0 → 本镜不要任何题材钩子（写实镜、纯对话镜）；
      max_hooks=1 + hook_hint → 只留与本体特效类型对应的那 1 条（glow / panel …），
      没有对应项就一条都不给，绝不用无关钩子凑数。
    """
    pack = GENRE_VOCAB.get((genre_key or "").strip())
    if not pack:
        return ""
    parts = []
    for k in kinds:
        vals = [x for x in pack.get(k, []) if x]
        if k == "hooks" and max_hooks is not None:
            if max_hooks <= 0:
                vals = []
            elif hook_hint:
                vals = [h for h in vals if hook_hint.lower() in h.lower()][:max_hooks]
            elif vals:
                vals = [vals[rotate % len(vals)]]
        parts.extend(vals)
    return ", ".join(parts)


def style_genre_negative(genre_key: str) -> str:
    """题材词库负面 token 串（防题材串味：霸总剧禁贫民窟、种田剧禁赛博都市等）。"""
    pack = GENRE_VOCAB.get((genre_key or "").strip())
    if not pack:
        return ""
    return ", ".join(x for x in pack.get("negative", []) if x)


def combined_shot_vocab(preset_key: str, genre_key: str,
                        genre_kinds: tuple = ("mood", "hooks"),
                        preset_kinds: tuple = ("style", "atmosphere", "fx"),
                        max_hooks: int | None = 1,
                        rotate: int = 0,
                        hook_hint: str = "") -> str:
    """风格词库 + 题材词库合并成镜头层 vocab 串（模板 {{ vocab }} 单变量注入）。
    题材默认只取 mood+hooks——setting/wardrobe 由场景图与角色图承担，
    镜头里重复写会让提示词臃肿稀释权重。

    preset_kinds 控制风格词库取哪几类（2026-11-27 修复「头冒火」）：
    事故：室内杂役房特写镜也被无条件注入 fx/atmosphere
    （spiritual energy ribbons / glowing rune circles / drifting petals /
     immortal mountain vistas / flowing silk and cloud mist），
    模型无法在"一个人的脸"里表现这些，就把灵光糊到头顶 → 头发炸开发光像着火，
    背景也硬塞远山云雾。调用方应按 int_ext / vfx / 打斗强度只传 style，
    外景才补 atmosphere、特效镜才补 fx。"""
    parts = [style_vocab_positive(preset_key, kinds=preset_kinds),
             style_genre_positive(genre_key, genre_kinds,
                                  max_hooks=max_hooks, rotate=rotate,
                                  hook_hint=hook_hint)]
    return ", ".join(x for x in parts if x)
