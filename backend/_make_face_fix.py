"""修复前后脸部对照图：左=asset123（旧，脸被 _smooth_face 磨平），右=asset124（不再平滑）。"""
from PIL import Image, ImageDraw, ImageFont

SHOTS = r"D:\WFMJ\drama-studio\docs\screenshots"
FONT = r"C:\Windows\Fonts\msyh.ttc"

# _layer_front.png 为 720x960；头部大约在 (250,80)-(470,260)
BOX = (245, 85, 475, 265)
SCALE = 3


def crop(path):
    im = Image.open(path).convert("RGB").crop(BOX)
    return im.resize((im.width * SCALE, im.height * SCALE), Image.LANCZOS)


left = crop(f"{SHOTS}\\_layer_front_old.png")
right = crop(f"{SHOTS}\\_layer_front_fix.png")

pad, head, foot = 24, 56, 74
W = left.width * 2 + pad * 3
H = head + left.height + foot
canvas = Image.new("RGB", (W, H), (28, 30, 34))
canvas.paste(left, (pad, head))
canvas.paste(right, (pad * 2 + left.width, head))

d = ImageDraw.Draw(canvas)
f_title = ImageFont.truetype(FONT, 26)
f_small = ImageFont.truetype(FONT, 19)
d.text((pad, 14), "修复前（asset123）：脸部被 SAM3D 阈值平滑，五官发糊", font=f_title, fill=(240, 240, 240))
d.text((pad * 2 + left.width, 14), "修复后（asset124）：精修素体跳过平滑，鼻唇眼窝保留",
       font=f_title, fill=(150, 225, 165))
d.text((pad, head + left.height + 12),
       "根因：build_layers 对 _preposed 素体也跑了 _smooth_face（阈值按 SAM3D 头写死 y1.440~1.700 / z>0.120 / |x|<0.095）；"
       "MakeHuman 细分后的脸在同一区间，3 次 λ=0.55 拉普拉斯把鼻梁、唇线抹平。",
       font=f_small, fill=(198, 202, 210))
d.text((pad, head + left.height + 40),
       "其余 15 层几何未变（150,204 面 / 75,124 顶点 / 2.6MB），仅素体表面顶点位置不同。",
       font=f_small, fill=(198, 202, 210))

out = f"{SHOTS}\\41_face_smooth_fix.png"
canvas.save(out)
print("saved", out, canvas.size)