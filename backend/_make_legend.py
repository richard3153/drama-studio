from PIL import Image, ImageDraw, ImageFont

SS = r"D:\WFMJ\drama-studio\docs\screenshots"
F = "C:/Windows/Fonts/msyh.ttc"
FB = "C:/Windows/Fonts/msyhbd.ttc"


def font(path, size):
    return ImageFont.truetype(path, size)


W, H = 1640, 1180
canvas = Image.new("RGB", (W, H), (18, 20, 24))
d = ImageDraw.Draw(canvas)

# 标题
d.text((56, 34), "当前呈现 = asset 123（MakeHuman CC0 素体 · 真五指）", font=font(FB, 44), fill=(240, 242, 246))
d.text((56, 94), "任务 #511 done  ·  150,204 面 / 75,124 顶点 / 2.6MB / 15 层  ·  UI 0 pageerror · 0 个 ≥400",
       font=font(F, 24), fill=(150, 156, 168))

# 两个对比面板
CROP = (160, 112, 1282, 892)
PW = 720
panels = [
    ("上一版 · asset 121", "SAM3D 开口壳 + 体素握拳手 · 183,602 面 / 3.1MB", (222, 108, 96),
     f"{SS}\\_prev38_asset121.png"),
    ("当前 · asset 123", "MakeHuman 人体源 + 真五指拓扑 · 150,204 面 / 2.6MB", (96, 205, 143),
     f"{SS}\\38_layered_viewer_front.png"),
]
for i, (label, sub, color, path) in enumerate(panels):
    x = 56 + i * (PW + 88)
    im = Image.open(path).convert("RGB").crop(CROP).resize((PW, int(PW * (CROP[3] - CROP[1]) / (CROP[2] - CROP[0]))))
    ph = im.size[1]
    top = 216
    canvas.paste(im, (x, top))
    d.rectangle([x - 3, top - 3, x + PW + 3, top + ph + 3], outline=color, width=3)
    tag = label
    tw = d.textlength(tag, font=font(FB, 26))
    d.rounded_rectangle([x, top - 52, x + tw + 32, top - 8], radius=8, fill=color)
    d.text((x + 16, top - 48), tag, font=font(FB, 26), fill=(16, 18, 22))
    d.text((x, top + ph + 16), sub, font=font(F, 22), fill=(160, 166, 178))

# 手指特写 inset（贴在当前面板右下角）
hz = Image.open(f"{SS}\\_hand_zoom.png").convert("RGB")
hw = 190
hh = int(hz.size[1] * hw / hz.size[0])
hz = hz.resize((hw, hh))
hx = 56 + (PW + 88) + PW - hw - 14
hy = 170 + int(PW * (CROP[3] - CROP[1]) / (CROP[2] - CROP[0])) - hh - 14
canvas.paste(hz, (hx, hy))
d.rectangle([hx - 2, hy - 2, hx + hw + 2, hy + hh + 2], outline=(96, 205, 143), width=2)
d.text((hx, hy - 32), "手部放大：五指 + 指节", font=font(F, 20), fill=(96, 205, 143))

# 图例色块
y0 = 800
d.text((56, y0), "层色图例（15 层，可单独隐藏素体）", font=font(FB, 28), fill=(238, 240, 244))
items = [
    ((216, 198, 178), "body_skin 素体"),
    ((247, 247, 245), "shirt 白衬衫"),
    ((107, 138, 184), "apron 蓝围裙"),
    ((75, 53, 42), "hair 深棕短发"),
    ((242, 240, 233), "shoe 白鞋"),
]
for i, (c, name) in enumerate(items):
    x = 56 + i * 300
    d.rounded_rectangle([x, y0 + 52, x + 46, y0 + 98], radius=8, fill=c, outline=(90, 96, 108))
    d.text((x + 60, y0 + 60), name, font=font(F, 24), fill=(190, 196, 208))

# 关键差异说明
x2 = 56
y2 = 930
d.text((x2, y2), "这版和上一版的实质差别", font=font(FB, 28), fill=(238, 240, 244))
bullets = [
    "手：从「实体握拳 + 拇指」换成真实五指/掌骨/指节拓扑（另有脚趾）；",
    "身体：闭合流形一级 Loop 细分，26,756 → 107,024 面，表面不再有体素台阶；",
    "姿态：按 肩→手 向量摆到 11°，双腿内收 4.9°，自然站姿，不再靠贴图遮挡；",
    "衣层：衬衫/短袖/围裙/裙身/蝴蝶结按新体型实测截面重算，肩头不再戳出短袖。",
]
for i, t in enumerate(bullets):
    d.text((x2 + 6, y2 + 50 + i * 40), "· " + t, font=font(F, 23), fill=(168, 174, 188))

canvas.save(f"{SS}\\40_current_vs_prev.png")
print("saved", canvas.size)
