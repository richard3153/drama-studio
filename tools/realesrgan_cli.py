"""Real-ESRGAN 逐帧超分（#297 第 14 项）。

为什么自己带一份模型代码：本机没有 torch 的 venv 只有 onnxruntime，而 ComfyUI 的
python 里有 torch+cuda。这个脚本用 **ComfyUI 的 python** 跑，权重直接吃
`models/upscale_models/*.pth`（RRDBNet 结构，BasicSR 同构），不需要额外下载任何东西。

用法（由 edit_upscale.py 调用）：
    <comfyui python> realesrgan_cli.py --in frames --out up --model 4x-ESRGAN.pth \
        --scale 2 --tile 256
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image


class ResidualDenseBlock(nn.Module):
    def __init__(self, nf=64, gc=32):
        super().__init__()
        self.conv1 = nn.Conv2d(nf, gc, 3, 1, 1)
        self.conv2 = nn.Conv2d(nf + gc, gc, 3, 1, 1)
        self.conv3 = nn.Conv2d(nf + 2 * gc, gc, 3, 1, 1)
        self.conv4 = nn.Conv2d(nf + 3 * gc, gc, 3, 1, 1)
        self.conv5 = nn.Conv2d(nf + 4 * gc, nf, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(0.2, inplace=True)

    def forward(self, x):
        x1 = self.lrelu(self.conv1(x))
        x2 = self.lrelu(self.conv2(torch.cat((x, x1), 1)))
        x3 = self.lrelu(self.conv3(torch.cat((x, x1, x2), 1)))
        x4 = self.lrelu(self.conv4(torch.cat((x, x1, x2, x3), 1)))
        x5 = self.conv5(torch.cat((x, x1, x2, x3, x4), 1))
        return x5 * 0.2 + x


class RRDB(nn.Module):
    def __init__(self, nf=64, gc=32):
        super().__init__()
        self.rdb1 = ResidualDenseBlock(nf, gc)
        self.rdb2 = ResidualDenseBlock(nf, gc)
        self.rdb3 = ResidualDenseBlock(nf, gc)

    def forward(self, x):
        out = self.rdb3(self.rdb2(self.rdb1(x)))
        return out * 0.2 + x


class RRDBNet(nn.Module):
    def __init__(self, scale=4, nf=64, nb=23, gc=32):
        super().__init__()
        self.scale = scale
        self.conv_first = nn.Conv2d(3, nf, 3, 1, 1)
        self.body = nn.Sequential(*[RRDB(nf, gc) for _ in range(nb)])
        self.conv_body = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_up1 = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_up2 = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_hr = nn.Conv2d(nf, nf, 3, 1, 1)
        self.conv_last = nn.Conv2d(nf, 3, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(0.2, inplace=True)

    def forward(self, x):
        feat = self.conv_first(x)
        feat = feat + self.conv_body(self.body(feat))
        if self.scale >= 2:
            feat = self.lrelu(self.conv_up1(F.interpolate(feat, scale_factor=2, mode="nearest")))
        if self.scale >= 4:
            feat = self.lrelu(self.conv_up2(F.interpolate(feat, scale_factor=2, mode="nearest")))
        return self.conv_last(self.lrelu(self.conv_hr(feat)))


def _remap(k: str) -> str:
    """兼容三种命名（踩过的坑：`4x-ESRGAN.pth` 用的是 Sequential 索引命名）。

    - BasicSR / RealESRGAN 官方：`conv_first.*`、`body.0.rdb1.conv1.*`、`conv_body.*`
    - ESRGAN 原版 Sequential：`model.0`=conv_first、`model.1.sub.{i}.RDB{k}.conv{j}.0`、
      `model.1.sub.23`=trunk_conv、`model.3/6/8/10`=conv_up1/up2/hr/last
    - DataParallel 包裹：去掉 `module.`
    """
    k = k.replace("module.", "", 1)
    if not k.startswith("model."):
        return k
    parts = k.split(".")
    if parts[1] == "1" and len(parts) >= 4 and parts[2] == "sub":
        i = parts[3]
        if i == "23":
            return "conv_body." + ".".join(parts[4:])
        # sub.{i}.RDB{k}.conv{j}.0.weight → body.{i}.rdb{k}.conv{j}.weight
        rest = parts[4:]
        if rest and rest[0].startswith("RDB"):
            rest = [rest[0].lower()] + rest[1:]
            if len(rest) > 1 and rest[1].startswith("conv"):
                rest = [rest[0], rest[1], *rest[2:]]
                # 去掉 BasicSR 里 conv 后面的 "0"（Sequential 包装的残影）
                if len(rest) > 2 and rest[2] == "0":
                    rest = [rest[0], rest[1], *rest[3:]]
        return f"body.{i}." + ".".join(rest)
    idx = {"0": "conv_first", "3": "conv_up1", "6": "conv_up2",
           "8": "conv_hr", "10": "conv_last"}.get(parts[1])
    return (idx + "." + ".".join(parts[2:])) if idx else k


def load(model_path: Path, scale: int, device: str) -> RRDBNet:
    # 结构必须按**权重自身**的倍数建（4x 权重建 2x 结构会少一层上采样，键全错位）
    net = RRDBNet(scale=scale).to(device).eval()
    sd = torch.load(str(model_path), map_location="cpu", weights_only=True)
    sd = sd.get("params_ema") or sd.get("params") or sd
    clean = {}
    for k, v in sd.items():
        clean[_remap(k)] = v
    missing, unexpected = net.load_state_dict(clean, strict=False)
    if missing or unexpected:
        raise RuntimeError(f"权重与结构不匹配：缺 {len(missing)}（{list(missing)[:3]}）"
                           f" 多 {len(unexpected)}（{list(unexpected)[:3]}）")
    return net


@torch.no_grad()
def upscale(net, im: Image.Image, device: str, tile: int = 256, overlap: int = 16) -> Image.Image:
    """分块推理：8G 卡整图跑会 OOM，256 块 + 16 像素重叠够用，接缝靠重叠融。"""
    arr = torch.from_numpy(
        __import__("numpy").array(im.convert("RGB"), dtype="float32") / 255.0
    ).permute(2, 0, 1).unsqueeze(0).to(device)
    _, _, h, w = arr.shape
    if h * w <= tile * tile * 4:
        return _to_pil(net(arr))
    out = torch.zeros(1, 3, h * net.scale, w * net.scale, device=arr.device)
    step = tile - overlap
    for y in range(0, h, step):
        for x in range(0, w, step):
            y2, x2 = min(y + tile, h), min(x + tile, w)
            patch = arr[:, :, y:y2, x:x2]
            out[:, :, y * net.scale:y2 * net.scale, x * net.scale:x2 * net.scale] = \
                net(patch)
    return _to_pil(out)


def _to_pil(t: torch.Tensor) -> Image.Image:
    import numpy as np
    a = t.clamp(0, 1).squeeze(0).permute(1, 2, 0).float().cpu().numpy()
    return Image.fromarray((a * 255.0 + 0.5).astype("uint8"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="src", required=True)
    ap.add_argument("--out", dest="dst", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--scale", type=int, default=2, help="目标倍数（与模型倍数不同时做二次缩放）")
    ap.add_argument("--model_scale", type=int, default=4)
    ap.add_argument("--tile", type=int, default=256)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--skip-existing", action="store_true",
                    help="#299 断点续跑：输出目录里已存在的同名图直接跳过（超分整片要 3 小时，"
                         "中途重启不该从头再来）")
    a = ap.parse_args()
    src, dst = Path(a.src), Path(a.dst)
    dst.mkdir(parents=True, exist_ok=True)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    net = load(Path(a.model), a.model_scale, device)
    files = sorted(p for p in src.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg"))
    if a.limit:
        files = files[: a.limit]
    total = len(files)
    skipped = 0
    if a.skip_existing:
        todo = [p for p in files if not (dst / p.name).exists()]
        skipped = total - len(todo)
        if skipped:
            print(f"跳过已完成 {skipped}/{total}", flush=True)
        files = todo
    for i, p in enumerate(files, 1):
        im = Image.open(p).convert("RGB")
        out = upscale(net, im, device, a.tile)
        if a.scale != a.model_scale:
            tw, th = im.width * a.scale, im.height * a.scale
            if out.size != (tw, th):
                out = out.resize((tw, th), Image.LANCZOS)
        out.save(dst / p.name)
        if i % 25 == 0 or i == len(files):
            print(f"{i}/{len(files)}", flush=True)
    print(f"done (跳过 {skipped})", flush=True)


if __name__ == "__main__":
    sys.exit(main())