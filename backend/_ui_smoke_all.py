"""全站 UI 冒烟：逐页打开，收集 pageerror / 4xx-5xx / 关键元素缺失。

页面：项目页 → 剧本页 → 资产页 → 分镜页 → 成片页 → 画布页（老入口 /?stage=canvas）
"""
import asyncio, sys
from playwright.async_api import async_playwright

OUT = r"D:\WFMJ\drama-studio\docs\screenshots\_smoke"
BASE = "http://127.0.0.1:8766"


async def run(page, name, url, wait=2500, expect=None):
    errs, bad, cons = [], [], []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("console", lambda m: cons.append(m.text) if m.type == "error" else None)
    page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    await page.goto(url, wait_until="networkidle")
    await page.wait_for_timeout(wait)
    txt = await page.inner_text("body")
    marker = ""
    if expect:
        marker = "ok" if expect in txt else f"MISSING[{expect}]"
    await page.screenshot(path=OUT + "\\" + name + ".png", full_page=False)
    print(f"--- {name} {url} len(body)={len(txt)} {marker}")
    if errs:
        print("   pageerror:", errs[:4])
    if cons:
        print("   console.error:", cons[:4])
    if bad:
        print("   http>=400:", bad[:6])
    page.remove_listener("pageerror", page.listeners("pageerror")[0]) if False else None
    return errs, bad


async def main():
    import os
    os.makedirs(OUT, exist_ok=True)
    async with async_playwright() as p:
        b = await p.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            headless=True,
            args=["--use-gl=angle", "--enable-webgl", "--ignore-gpu-blocklist",
                  "--disable-gpu-sandbox", "--window-size=1600,1000"],
        )
        page = await b.new_page(viewport={"width": 1600, "height": 1000})
        for name, url, expect in [
            ("01_projects", BASE + "/", "项目"),
            ("02_script", BASE + "/?stage=script&project=5", "剧本"),
            ("03_assets", BASE + "/?stage=assets&project=5", "资产"),
            ("04_storyboard", BASE + "/?stage=storyboard&project=5", "分镜"),
            ("05_export", BASE + "/?stage=export&project=5", "成片"),
            ("06_canvas", BASE + "/?stage=canvas&project=5", None),
        ]:
            await run(page, name, url, expect=expect)
        await b.close()

asyncio.run(main())