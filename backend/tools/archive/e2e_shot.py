"""按 stage 拍单页截图：python _e2e_shot.py <stage> <文件名> [--full]"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:8766"
OUT = r"D:\WFMJ\drama-studio\docs\screenshots\e2e"
PID = 6

stage = sys.argv[1]
name = sys.argv[2]
full = "--full" in sys.argv


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            headless=True,
            args=["--use-gl=angle", "--enable-webgl", "--ignore-gpu-blocklist",
                  "--disable-gpu-sandbox", "--window-size=1600,1000"])
        page = await b.new_page(viewport={"width": 1600, "height": 1000})
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)))
        await page.goto(f"{BASE}/?stage={stage}&project={PID}", wait_until="networkidle")
        await page.wait_for_timeout(4500)
        await page.screenshot(path=os.path.join(OUT, name), full_page=full)
        txt = await page.inner_text("body")
        print("正文片段:", txt.replace("\n", " | ")[:330])
        print("pageerror:", errs)
        await b.close()

asyncio.run(main())