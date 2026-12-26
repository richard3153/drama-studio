# -*- coding: utf-8 -*-
"""动效模板（#390）：HyperFrames 合成的 HTML 源。

一个模板 = 一份自包含 index.html（GSAP 已 vendor 到 assets/），文字全部由
`const SPEC = {...}` 注入，Python 侧只负责把 spec 序列化进去——不拼 HTML 字符串，
就不存在转义地狱，也不会因为文案里有引号把合成写坏。

三套模板：
- sticker_card：贴纸卡片出场（模切白边 + 封箱胶带 + 红章砸下）
- iso_flow：等轴 3D 流程（斜置平板逐个亮起，斜向虚线依次接通）
- title_card：标题冲出（逐行遮罩揭示 + 细线拉开）

都按 CSS 变量 --w/--h 定尺度，同一份模板 1080×1920 与 1920×1080 通用；
标题一律在加载时按容器宽自适应字号（见 FIT），否则竖版六个字就会被折成两行。
"""
from __future__ import annotations

import json

_SHELL = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=__W__, height=__H__">
<title>__TITLE__</title>
<script src="assets/gsap.min.js"></script>
<style>
:root{
  --w:__W__px; --h:__H__px;
  --paper:#f8f5ec; --vermilion:#bf3a2b; --gold:#e8c37a;
}
*{margin:0;padding:0;box-sizing:border-box}
html,body{width:__W__px;height:__H__px;overflow:hidden;background:__BODYBG__}
#root{width:100%;height:100%;position:relative;overflow:hidden}
.clip{position:absolute;inset:0}
.stage{position:absolute;inset:0;overflow:hidden}
.grain{position:absolute;inset:0;pointer-events:none;opacity:.045;
  background-image:url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='160' height='160'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='3'/></filter><rect width='160' height='160' filter='url(%23n)' opacity='0.55'/></svg>");}
__CSS__
</style>
</head>
<body>
__BODY__
<script>
const SPEC = {};
window.__timelines = window.__timelines || {};
__SCRIPT__
</script>
</body>
</html>
"""


def shell(w: int, h: int, dur: float, css: str, body: str, script: str,
          *, title: str = "motion", body_bg: str = "#0b0e12") -> str:
    return (_SHELL
            .replace("__W__", str(int(w)))
            .replace("__H__", str(int(h)))
            .replace("__TITLE__", title)
            .replace("__BODYBG__", body_bg)
            .replace("__CSS__", css)
            .replace("__BODY__", body)
            .replace("__SCRIPT__", script))


def _finish(html: str, spec: dict) -> str:
    return html.replace("const SPEC = {};",
                        "const SPEC = " + json.dumps(spec, ensure_ascii=False) + ";")


# 公共 JS：转义、时长钉死、按容器宽自适应字号
_COMMON_JS = """
const ESC = (s) => String(s == null ? "" : s).replace(/[&<>]/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]));
const PIN = (tl, dur) => { tl.set({}, {}, dur - 0.001); return tl; };

/* 自适应字号：容器宽固定，行太长就缩，直到不折行。
   注意必须临时 nowrap 再量 scrollWidth —— 块级元素换行后 scrollWidth 永远等于
   容器宽，量不出"超了"（第一版就是这么漏的，13 个字照样折成两行）。
   加载时算一次，之后 seek 不改字号，所以逐帧渲染仍然是确定的。 */
function FIT(rows, maxW, minScale) {
  rows.forEach((el) => {
    el.style.whiteSpace = "nowrap";
    let size = parseFloat(getComputedStyle(el).fontSize);
    const floor = size * (minScale || 0.55);
    let guard = 0;
    while (el.scrollWidth > maxW && size > floor && guard++ < 240) {
      size -= 1;
      el.style.fontSize = size + "px";
    }
    el.style.whiteSpace = "";
  });
}
"""

# ---------------------------------------------------------------- 1. 贴纸卡片

_STICKER_CSS = """
.stage{display:flex;align-items:center;justify-content:center;background:__BG__;}
.halo{position:absolute;width:calc(var(--h)*0.88);height:calc(var(--h)*0.88);border-radius:50%;
  background:radial-gradient(circle,#e8c37a2e 0%,#e8c37a00 64%);}
.card{position:relative;width:calc(var(--w)*0.715);
  padding:calc(var(--h)*0.026);
  background:var(--paper);border-radius:calc(var(--h)*0.015);
  box-shadow:0 calc(var(--h)*0.012) calc(var(--h)*0.042) #000000b8,
             0 0 0 calc(var(--h)*0.0074) #ffffff,
             0 0 0 calc(var(--h)*0.0090) #00000024;
  transform-origin:50% 44%;}
.inner{position:relative;z-index:2;padding:calc(var(--h)*0.030) calc(var(--h)*0.026);
  border:calc(var(--h)*0.0015) solid #1c1a1626;border-radius:calc(var(--h)*0.008);}
.kicker{display:flex;align-items:center;gap:calc(var(--h)*0.013);
  font-family:"Microsoft YaHei","PingFang SC",sans-serif;
  font-size:calc(var(--h)*0.0160);letter-spacing:.30em;color:#8c6b3f;}
.kicker i{display:block;width:calc(var(--h)*0.050);height:2px;background:#c8a06a;}
.title{font-family:"Source Han Serif SC Heavy","STSong","SimSun",serif;
  font-size:calc(var(--h)*0.066);line-height:1.18;color:#15120f;
  letter-spacing:.015em;margin-top:calc(var(--h)*0.019);}
.title .row{overflow:hidden;}
.title .row > span{display:block;}
.lines{margin-top:calc(var(--h)*0.020);display:flex;flex-direction:column;
  gap:calc(var(--h)*0.013);padding-right:calc(var(--w)*0.075);}
.row{overflow:hidden;}
.row > span{display:block;
  font-family:"Microsoft YaHei","PingFang SC",sans-serif;
  font-size:calc(var(--h)*0.0222);line-height:1.52;color:#332e26;}
.tape{position:absolute;z-index:3;left:calc(var(--w)*0.050);top:calc(var(--h)*-0.021);
  width:calc(var(--w)*0.180);height:calc(var(--h)*0.041);
  background:linear-gradient(180deg,#f4e7b2d6,#e0cd8cc4);
  box-shadow:0 2px 8px #0000001f;transform-origin:50% 50%;}
.tape::after{content:"";position:absolute;inset:0;
  background-image:repeating-linear-gradient(90deg,#ffffff26 0 6px,#ffffff00 6px 14px);}
.stamp{position:absolute;z-index:4;right:calc(var(--w)*-0.028);bottom:calc(var(--h)*-0.030);
  width:calc(var(--h)*0.104);height:calc(var(--h)*0.104);border-radius:50%;
  border:calc(var(--h)*0.0048) solid var(--vermilion);color:var(--vermilion);
  display:flex;align-items:center;justify-content:center;
  font-family:"STKaiti","KaiTi",serif;font-size:calc(var(--h)*0.038);
  transform:rotate(-12deg);opacity:.9;
  background:radial-gradient(circle,#f8f5ecdd 60%,#f8f5ec00 72%);}
.stamp::before{content:"";position:absolute;inset:calc(var(--h)*0.008);
  border:1px solid var(--vermilion);border-radius:50%;opacity:.5;}
.foot{position:absolute;left:0;right:0;bottom:calc(var(--h)*0.082);text-align:center;
  font-family:"Microsoft YaHei",sans-serif;font-size:calc(var(--h)*0.0150);
  letter-spacing:.24em;color:#8b8272;}
"""

_STICKER_BODY = """
<div id="root" data-composition-id="main" data-start="0" data-duration="__DUR__"
     data-width="__W__" data-height="__H__">
  <div class="clip" data-start="0" data-duration="__DUR__" data-track-index="0">
    <div class="stage">
      <div class="halo" id="halo"></div>
      <div class="grain"></div>
      <div class="card" id="card">
        <div class="tape" id="tape"></div>
        <div class="inner">
          <div class="kicker" id="kicker"><i></i><span id="kickerText"></span></div>
          <div class="title" id="title"></div>
          <div class="lines" id="lines"></div>
        </div>
        <div class="stamp" id="stamp"><span id="stampText"></span></div>
      </div>
      <div class="foot" id="foot"><span id="footText"></span></div>
    </div>
  </div>
</div>
"""

_STICKER_JS = _COMMON_JS + """
const D = SPEC.duration;
const card = document.getElementById("card");
const tape = document.getElementById("tape");
const stamp = document.getElementById("stamp");
const foot = document.getElementById("foot");

document.getElementById("kickerText").textContent = SPEC.kicker || "";
const titleEl = document.getElementById("title");
titleEl.innerHTML = (SPEC.title || "").split("\\n").map((l) =>
  `<div class="row"><span>${ESC(l)}</span></div>`).join("");
const linesEl = document.getElementById("lines");
(SPEC.lines || []).forEach((txt) => {
  const row = document.createElement("div");
  row.className = "row";
  row.innerHTML = `<span>${ESC(txt)}</span>`;
  linesEl.appendChild(row);
});
if (SPEC.stamp) {
  document.getElementById("stampText").textContent = SPEC.stamp;
} else {
  stamp.style.display = "none";
}
document.getElementById("footText").textContent = SPEC.caption || "";

// 标题与正文都按容器宽收一次，避免"13 个字折成两行、遮罩跟着露半行"
FIT([...titleEl.querySelectorAll(".row > span")], card.clientWidth * 0.86, 0.62);
FIT([...linesEl.querySelectorAll(".row > span")],
    linesEl.clientWidth - parseFloat(getComputedStyle(linesEl).paddingRight || 0), 0.80);

const rows = [...document.querySelectorAll(".row > span")];
const tl = gsap.timeline({ paused: true });

// 卡片砸下来：画外偏下、缩放 0.55、斜 13 度，带回弹落到 -3 度
tl.fromTo(card,
  { scale: 0.55, rotation: -13, y: SPEC.h * 0.05, opacity: 0 },
  { scale: 1, rotation: -3, y: 0, opacity: 1, duration: 0.62, ease: "back.out(1.75)" }, 0);
tl.fromTo(document.getElementById("halo"),
  { scale: 0.72, opacity: 0 }, { scale: 1, opacity: 1, duration: 0.7, ease: "power2.out" }, 0);

// 胶带最后一下贴上去
tl.fromTo(tape,
  { scaleX: 0.2, rotation: -26, opacity: 0 },
  { scaleX: 1, rotation: -7, opacity: 1, duration: 0.26, ease: "back.out(2.4)" }, 0.40);

// 内容逐行揭示：用 clip-path 而不是 yPercent —— 换行了也不会露出半行
rows.forEach((el, i) => {
  tl.fromTo(el, { clipPath: "inset(0 0 105% 0)", yPercent: 26 },
    { clipPath: "inset(0 0 -5% 0)", yPercent: 0, duration: 0.52, ease: "power3.out" },
    0.38 + i * 0.11);
});

if (SPEC.stamp) {
  tl.fromTo(stamp,
    { scale: 2.1, opacity: 0, rotation: -28 },
    { scale: 1, opacity: 0.9, rotation: -12, duration: 0.22, ease: "power4.in" }, 1.02);
  tl.to(stamp, { rotation: -9, duration: 0.05, yoyo: true, repeat: 1, ease: "none" }, 1.24);
}

// 停住时的呼吸幅度只有 0.6%，只是别让画面死掉
tl.to(card, { scale: 1.006, duration: Math.max(0.4, D - 2.1), ease: "sine.inOut" }, 1.05);
tl.fromTo(foot, { opacity: 0, y: 14 }, { opacity: 1, y: 0, duration: 0.5 }, 1.32);

// 出场：抬起 + 淡出，硬切也不突兀
tl.to(card, { y: -SPEC.h * 0.05, opacity: 0, rotation: -6,
              duration: 0.52, ease: "power2.in" }, Math.max(1.6, D - 0.56));
tl.to(foot, { opacity: 0, duration: 0.3 }, Math.max(1.6, D - 0.56));

PIN(tl, D);
window.__timelines["main"] = tl;
tl.seek(0);
"""


def sticker_card(spec: dict) -> str:
    w, h = int(spec["w"]), int(spec["h"])
    dur = float(spec["duration"])
    bg = spec.get("bg_css") or "linear-gradient(160deg,#12161d,#05070a 74%)"
    css = _STICKER_CSS.replace("__BG__", bg)
    body = (_STICKER_BODY
            .replace("__DUR__", f"{dur:.3f}")
            .replace("__W__", str(w))
            .replace("__H__", str(h)))
    html = shell(w, h, dur, css, body, _STICKER_JS,
                 title="sticker-card", body_bg="#0b0e12")
    return _finish(html, spec)


# ---------------------------------------------------------------- 2. 等轴流程

_ISO_CSS = """
.stage{background:radial-gradient(120% 92% at 50% 6%,#1c2735 0%,#0a1018 64%,#05090d 100%);}
.grid{position:absolute;left:-14%;right:-14%;top:4%;bottom:-20%;
  background-image:linear-gradient(#ffffff1a 1px,transparent 1px),
                   linear-gradient(90deg,#ffffff1a 1px,transparent 1px);
  background-size:calc(var(--h)*0.070) calc(var(--h)*0.070);
  transform:perspective(calc(var(--h)*1.2)) rotateX(58deg) scale(1.75);
  transform-origin:50% 50%;
  mask-image:radial-gradient(58% 58% at 50% 48%,#000 26%,#0000 76%);}
.head{position:absolute;top:calc(var(--h)*0.070);left:0;right:0;text-align:center;
  font-family:"Microsoft YaHei","PingFang SC",sans-serif;
  font-size:calc(var(--h)*0.0225);letter-spacing:.42em;color:#c9b489;text-indent:.42em;}
.headline{position:absolute;top:calc(var(--h)*0.112);left:50%;transform:translateX(-50%);
  width:calc(var(--h)*0.085);height:2px;
  background:linear-gradient(90deg,#0000,#c9b489,#0000);}
.iso{position:absolute;inset:0;perspective:calc(var(--h)*1.6);transform-style:preserve-3d;}
.node{position:absolute;width:calc(var(--h)*0.200);height:calc(var(--h)*0.200);
  transform:translate(-50%,-50%);}
.plate{position:absolute;inset:0;border-radius:calc(var(--h)*0.016);
  transform:rotateX(55deg) rotateZ(-45deg);
  background:linear-gradient(148deg,#41526a 0%,#222d3b 54%,#141c26 100%);
  box-shadow:calc(var(--h)*0.012) calc(var(--h)*0.012) 0 calc(var(--h)*-0.002) #070b10,
             0 0 0 1.5px #ffffff20 inset,
             0 calc(var(--h)*0.030) calc(var(--h)*0.040) #00000070;}
.plate::after{content:"";position:absolute;inset:0;border-radius:inherit;
  background:linear-gradient(148deg,#ffffff28,#ffffff00 46%);}
/* 文字不做反向旋转：父层已被压平，再 rotateX(-55) 只会把字纵向挤扁（第一版就糊了）。
   直接放在节点的中心，做屏幕空间的"广告牌"，任何尺寸都清楚。 */
.face{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);
  display:flex;flex-direction:column;align-items:center;gap:calc(var(--h)*0.004);
  text-align:center;white-space:nowrap;}
.face .num{font-family:"Cormorant Garamond",Georgia,serif;font-weight:700;
  font-size:calc(var(--h)*0.0205);color:#e8c37a;letter-spacing:.14em;opacity:.92;}
.face b{font-family:"Microsoft YaHei","PingFang SC",sans-serif;font-weight:600;
  font-size:calc(var(--h)*0.0290);color:#f2f6fa;letter-spacing:.06em;line-height:1.16;
  text-shadow:0 2px 10px #00000099;}
.face i{font-style:normal;font-family:"Microsoft YaHei",sans-serif;
  font-size:calc(var(--h)*0.0142);color:#a3b1c2;letter-spacing:.01em;}
.badge{position:absolute;left:50%;top:calc(var(--h)*-0.108);transform:translateX(-50%);
  font-family:"Microsoft YaHei",sans-serif;font-size:calc(var(--h)*0.0135);
  letter-spacing:.24em;color:#7f8fa2;white-space:nowrap;}
.links{position:absolute;inset:0;overflow:visible;pointer-events:none;}
.foot{position:absolute;left:0;right:0;bottom:calc(var(--h)*0.058);text-align:center;
  font-family:"Microsoft YaHei",sans-serif;font-size:calc(var(--h)*0.0170);
  letter-spacing:.18em;color:#98a5b4;}
"""

_ISO_BODY = """
<div id="root" data-composition-id="main" data-start="0" data-duration="__DUR__"
     data-width="__W__" data-height="__H__">
  <div class="clip" data-start="0" data-duration="__DUR__" data-track-index="0">
    <div class="stage">
      <div class="grid"></div>
      <div class="head" id="head"><span id="headText"></span></div>
      <div class="headline" id="headline"></div>
      <svg class="links" id="links"></svg>
      <div class="iso" id="iso"></div>
      <div class="foot" id="foot"><span id="footText"></span></div>
      <div class="grain"></div>
    </div>
  </div>
</div>
"""

_ISO_JS = _COMMON_JS + """
const D = SPEC.duration;
const iso = document.getElementById("iso");
const links = document.getElementById("links");
const NS = "http://www.w3.org/2000/svg";
document.getElementById("headText").textContent = SPEC.kicker || "";
document.getElementById("footText").textContent = SPEC.caption || "";

const nodes = SPEC.nodes || [];
// 沿一条等轴阶梯从右下走到左上；3–5 个都成立（间距够大，文字不会互相压）
const SLOTS = {
  3: [[0.30, 0.68], [0.50, 0.51], [0.70, 0.34]],
  4: [[0.26, 0.70], [0.42, 0.575], [0.58, 0.45], [0.74, 0.325]],
  5: [[0.22, 0.72], [0.36, 0.605], [0.50, 0.49], [0.64, 0.375], [0.78, 0.26]],
};
const slots = SLOTS[Math.min(5, Math.max(3, nodes.length))] || SLOTS[3];
const use = slots.slice(slots.length - nodes.length);

const els = [];
nodes.forEach((n, i) => {
  const [x, y] = use[i];
  const wrap = document.createElement("div");
  wrap.className = "node";
  wrap.style.left = (x * 100).toFixed(3) + "%";
  wrap.style.top = (y * 100).toFixed(3) + "%";
  wrap.innerHTML = `
    <div class="badge">${ESC(n.badge || "")}</div>
    <div class="plate"></div>
    <div class="face">
      <span class="num">${String(i + 1).padStart(2, "0")}</span>
      <b>${ESC(n.label || "")}</b>
      <i>${ESC(n.sub || "")}</i>
    </div>`;
  iso.appendChild(wrap);
  els.push(wrap);
});

/* 连线走"边到边"的等轴斜线：节点中心共线，所以从 A 沿方向退一个半径、
   到 B 前进一个半径，剩下那一段正好落在两块板之间的空隙里。 */
const segs = [];
for (let i = 0; i < els.length - 1; i++) {
  const ra = els[i].querySelector(".plate").getBoundingClientRect();
  const rb = els[i + 1].querySelector(".plate").getBoundingClientRect();
  const ax = ra.left + ra.width / 2, ay = ra.top + ra.height / 2;
  const bx = rb.left + rb.width / 2, by = rb.top + rb.height / 2;
  const dx = bx - ax, dy = by - ay;
  const len = Math.hypot(dx, dy) || 1;
  const ux = dx / len, uy = dy / len;
  // 菱形两个尖角正对连线方向：半径按“中心距/2 减常数”取，线段恒为定长，
  // 两端塞进板下（.iso 在 .links 之上，会被盖住），看起来才是“接通”
  const r = Math.max(0, len / 2 - 62);
  const x1 = ax + ux * r, y1 = ay + uy * r;
  const x2 = bx - ux * r, y2 = by - uy * r;
  const d = `M ${x1} ${y1} L ${x2} ${y2}`;

  const base = document.createElementNS(NS, "path");
  base.setAttribute("d", d);
  base.setAttribute("fill", "none");
  base.setAttribute("stroke", "#63788f");
  base.setAttribute("stroke-width", 1.5);
  base.setAttribute("stroke-dasharray", "6 10");
  base.setAttribute("opacity", ".38");
  links.appendChild(base);

  const flow = document.createElementNS(NS, "path");
  flow.setAttribute("d", d);
  flow.setAttribute("fill", "none");
  flow.setAttribute("stroke", SPEC.accent || "#e8c37a");
  flow.setAttribute("stroke-width", 2.6);
  flow.setAttribute("stroke-linecap", "round");
  links.appendChild(flow);
  segs.push(flow);
}

const tl = gsap.timeline({ paused: true });
tl.fromTo(document.getElementById("head"),
  { opacity: 0, y: -12 }, { opacity: 1, y: 0, duration: 0.4 }, 0);
tl.fromTo(document.getElementById("headline"),
  { scaleX: 0, opacity: 0 }, { scaleX: 1, opacity: 1, duration: 0.5, ease: "power2.out" }, 0.18);

const STEP = 0.62;
els.forEach((el, i) => {
  const t0 = 0.28 + i * STEP;
  tl.fromTo(el,
    { opacity: 0, y: SPEC.h * 0.040, scale: 0.84 },
    { opacity: 1, y: 0, scale: 1, duration: 0.52, ease: "power3.out" }, t0);
  tl.fromTo(el.querySelector(".plate"),
    { filter: "brightness(0.5) saturate(0.6)" },
    { filter: "brightness(1) saturate(1)", duration: 0.46, ease: "power2.out" }, t0);
  if (i < segs.length) {
    const p = segs[i];
    const len = p.getTotalLength();
    p.style.strokeDasharray = len;
    p.style.strokeDashoffset = len;
    tl.to(p, { strokeDashoffset: 0, duration: 0.40, ease: "power2.inOut" }, t0 + 0.32);
  }
});

tl.fromTo(document.getElementById("foot"),
  { opacity: 0 }, { opacity: 1, duration: 0.55 }, 0.5 + els.length * STEP);

PIN(tl, D);
window.__timelines["main"] = tl;
tl.seek(0);
"""


def iso_flow(spec: dict) -> str:
    w, h = int(spec["w"]), int(spec["h"])
    dur = float(spec["duration"])
    body = (_ISO_BODY
            .replace("__DUR__", f"{dur:.3f}")
            .replace("__W__", str(w))
            .replace("__H__", str(h)))
    html = shell(w, h, dur, _ISO_CSS, body, _ISO_JS,
                 title="iso-flow", body_bg="#05090d")
    return _finish(html, spec)


# ---------------------------------------------------------------- 3. 标题冲出

_TITLE_CSS = """
.stage{display:flex;flex-direction:column;justify-content:center;
  padding:calc(var(--h)*0.095) calc(var(--w)*0.085);
  background:radial-gradient(120% 100% at 16% 10%,#1e2733 0%,#0a0f15 60%,#04070a 100%);}
.kicker{display:flex;align-items:center;gap:calc(var(--h)*0.014);
  font-family:"Microsoft YaHei",sans-serif;font-size:calc(var(--h)*0.0170);
  letter-spacing:.40em;color:#c9b489;}
.kicker i{display:block;width:calc(var(--h)*0.058);height:1.5px;background:#c9b489;opacity:.72;}
.title{font-family:"Source Han Serif SC Heavy","STSong","SimSun",serif;
  font-size:calc(var(--h)*0.098);line-height:1.10;color:#f6f2ea;
  letter-spacing:.03em;margin-top:calc(var(--h)*0.020);}
.title .row{overflow:hidden;}
.title .row > span{display:block;}
.rule{height:2px;width:calc(var(--h)*0.28);margin-top:calc(var(--h)*0.030);
  background:linear-gradient(90deg,#e8c37a,#e8c37a00);transform-origin:0 50%;}
.sub{margin-top:calc(var(--h)*0.022);
  font-family:"Microsoft YaHei",sans-serif;font-size:calc(var(--h)*0.0225);
  line-height:1.6;color:#b9c2cd;letter-spacing:.05em;}
"""

_TITLE_BODY = """
<div id="root" data-composition-id="main" data-start="0" data-duration="__DUR__"
     data-width="__W__" data-height="__H__">
  <div class="clip" data-start="0" data-duration="__DUR__" data-track-index="0">
    <div class="stage">
      <div class="kicker" id="kicker"><i></i><span id="kickerText"></span></div>
      <div class="title" id="title"></div>
      <div class="rule" id="rule"></div>
      <div class="sub" id="sub"></div>
      <div class="grain"></div>
    </div>
  </div>
</div>
"""

_TITLE_JS = _COMMON_JS + """
const D = SPEC.duration;
document.getElementById("kickerText").textContent = SPEC.kicker || "";
document.getElementById("sub").textContent = SPEC.sub || "";
const titleEl = document.getElementById("title");
titleEl.innerHTML = (SPEC.title || "").split("\\n").map((l) =>
  `<div class="row"><span>${ESC(l)}</span></div>`).join("");
const rows = [...titleEl.querySelectorAll(".row > span")];
// 竖版六个字按 0.098h 会折行：按可用宽缩到不折；留 4% 余量，末字别顶到安全边
FIT(rows, titleEl.clientWidth * 0.96, 0.52);

const tl = gsap.timeline({ paused: true });
tl.fromTo(document.getElementById("kicker"),
  { opacity: 0, x: -16 }, { opacity: 1, x: 0, duration: 0.45, ease: "power2.out" }, 0.05);
rows.forEach((el, i) => {
  tl.fromTo(el, { clipPath: "inset(0 0 105% 0)", yPercent: 30 },
    { clipPath: "inset(0 0 -5% 0)", yPercent: 0, duration: 0.66, ease: "power3.out" },
    0.20 + i * 0.11);
});
tl.fromTo(document.getElementById("rule"),
  { scaleX: 0 }, { scaleX: 1, duration: 0.55, ease: "power2.inOut" }, 0.52);
tl.fromTo(document.getElementById("sub"),
  { opacity: 0, y: 12 }, { opacity: 1, y: 0, duration: 0.5, ease: "power2.out" }, 0.70);

PIN(tl, D);
window.__timelines["main"] = tl;
tl.seek(0);
"""


def title_card(spec: dict) -> str:
    w, h = int(spec["w"]), int(spec["h"])
    dur = float(spec["duration"])
    body = (_TITLE_BODY
            .replace("__DUR__", f"{dur:.3f}")
            .replace("__W__", str(w))
            .replace("__H__", str(h)))
    html = shell(w, h, dur, _TITLE_CSS, body, _TITLE_JS,
                 title="title-card", body_bg="#04070a")
    return _finish(html, spec)


BUILDERS = {
    "sticker_card": sticker_card,
    "iso_flow": iso_flow,
    "title_card": title_card,
}
