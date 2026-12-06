"""恢复后 UI 复核：项目4 列表/资产/分镜三页截图 + 错误收集。"""
import asyncio
import os
from playwright.async_api import async_playwright

OUT = r"D:\WFMJ\drama-studio\docs\screenshots"
BASE = "http://127.0.0.1:8766"


async def shot(page, name, url, wait=3500):
    errs, bad = [], []
    page.on("pageerror", lambda e: errs.append(str(e)))
    page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
    await page.goto(url, wait_until="networkidle")
    await page.wait_for_timeout(wait)
    txt = await page.inner_text("body")
    await page.screenshot(path=os.path.join(OUT, name + ".png"), full_page=False)
    print(f"--- {name} {url}  body={len(txt)}")
    print("   文本片段:", txt.replace("\n", " | ")[:220])
    if errs:
        print("   pageerror:", errs[:4])
    if bad:
        print("   http>=400:", bad[:8])
    return errs, bad


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            headless=True,
            args=["--use-gl=angle", "--enable-webgl", "--ignore-gpu-blocklist",
                  "--disable-gpu-sandbox", "--window-size=1600,1000"],
        )
        page = await b.new_page(viewport={"width": 1600, "height": 1000})
        await shot(page, "70_restore_projects", BASE + "/")
        await shot(page, "71_restore_assets_p4", BASE + "/?stage=assets&project=4")
        await shot(page, "72_restore_storyboard_p4", BASE + "/?stage=storyboard&project=4")
        await shot(page, "73_restore_script_p4", BASE + "/?stage=script&project=4", 2500)
        await shot(page, "74_restore_canvas_p4", BASE + "/?stage=canvas&project=4", 4500)
        await shot(page, "75_restore_export_p4", BASE + "/?stage=export&project=4", 2500)
        await shot(page, "76_restore_storyboard_p5", BASE + "/?stage=storyboard&project=5", 3000)
        await b.close()

asyncio.run(main())