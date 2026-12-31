# -*- coding: utf-8 -*-
"""P47 全界面截图（Playwright + 本机 Chrome）。

用法：
    python scripts/shot_p47.py stages      # 10 个阶段页
    python scripts/shot_p47.py config      # ⚙️ 配置面板各分区
    python scripts/shot_p47.py probe       # 只打印 DOM 线索，不截图

产物：docs/screenshots/p47/NN_<name>.png（1440×900，与 p46 同规格）
"""
import io
import os
import sys
import time

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8766"
PID = 47
OUT = "docs/screenshots/p47"
VIEW = {"width": 1600, "height": 1000}
DPR = 1.5   # 与 README「界面一览」既有口径一致：1600×1000 视口、1.5× 设备像素 → 2400×1500

STAGES = [
    ("01", "projects", "项目"),
    ("02", "script", "剧本"),
    ("03", "assets", "资产"),
    ("04", "storyboard", "分镜"),
    ("05", "canvas", "画布"),
    ("06", "voice", "配音"),
    ("07", "edit", "剪辑"),
    ("08", "export", "成片"),
    ("09", "skills", "技能"),
    ("10", "radar", "雷达"),
]


def log(s):
    print(s, flush=True)


def shot(page, name, full=False):
    os.makedirs(OUT, exist_ok=True)
    p = f"{OUT}/{name}.png"
    page.screenshot(path=p, full_page=full)
    log(f"  -> {p}")


def boot(page, stage, project=PID):
    url = f"{BASE}/?stage={stage}" + (f"&project={project}" if project else "")
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_load_state("networkidle", timeout=20000)
    except Exception:
        pass
    time.sleep(2.5)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "stages"
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        ctx = b.new_context(viewport=VIEW, device_scale_factor=DPR,
                            locale="zh-CN")
        page = ctx.new_page()

        if mode == "probe":
            boot(page, "projects")
            log("title: " + page.title())
            # 导航项
            items = page.eval_on_selector_all(
                ".stage-item, .stage-config",
                "els => els.map(e => (e.className + ' | ' + (e.innerText||'').replace(/\\n/g,' ').trim()))")
            log("nav:\n" + "\n".join(items))
            # 所有 button 文本（前 80）
            btns = page.eval_on_selector_all(
                "button", "els => els.map(e => (e.innerText||'').replace(/\\n/g,' ').trim()).filter(Boolean)")
            log("buttons(" + str(len(btns)) + "):\n" + " | ".join(btns[:80]))
            # 顶部标题
            h = page.eval_on_selector_all("h1,h2,h3", "els => els.map(e => (e.innerText||'').trim())")
            log("headings: " + " | ".join(h[:20]))

        elif mode == "stages":
            only = set(sys.argv[2].split(",")) if len(sys.argv) > 2 else None
            for no, key, lbl in STAGES:
                if only and key not in only:
                    continue
                boot(page, key)
                time.sleep(1.0)
                shot(page, f"{no}_{key}_{lbl}")
                log(f"{key} ok")

        elif mode == "config":
            boot(page, "projects")
            el = page.query_selector(".stage-config")
            if not el:
                log("没找到 .stage-config")
            else:
                el.click()
                # 后端在跑批量任务时配置接口会慢（实测 >2s 才回来），
                # 必须等页签真的渲染出来，否则截到的是「正在读取配置…」
                try:
                    page.wait_for_selector(".cfg-tab", timeout=90000)
                except Exception:
                    log("等 .cfg-tab 超时（90s）")
                time.sleep(2.0)
                shot(page, "11_config_01_模型档位")
                # tab 的类名是 cfg-tab（探测确认），按顺序点最稳：
                # 模型档位 / LoRA 与加速 / 任务队列 / 实物比例锚 / 服务与路径 /
                # 工作流体检 / 音色源（本地）
                names = ["12_config_02_LoRA", "13_config_03_队列", "14_config_04_比例锚",
                         "15_config_05_服务与路径", "16_config_06_工作流体检",
                         "17_config_07_音色源"]
                for i, nm in enumerate(names):
                    tabs = page.query_selector_all(".cfg-tab")
                    if i + 1 >= len(tabs):
                        log(f"{nm} 失败：cfg-tab 只有 {len(tabs)} 个")
                        continue
                    tabs[i + 1].click()
                    time.sleep(1.5)
                    shot(page, nm)
                    log(f"{nm} ok")

        b.close()


if __name__ == "__main__":
    main()
