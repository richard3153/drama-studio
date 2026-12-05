"""验证「↻ 重算」入口：打开分层白模视口 → 点重算 → 读提示条 → 截图。"""
import asyncio
from playwright.async_api import async_playwright

OUT = r"D:\WFMJ\drama-studio\docs\screenshots"


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            headless=True,
            args=["--use-gl=angle", "--enable-webgl", "--ignore-gpu-blocklist",
                  "--disable-gpu-sandbox", "--window-size=1440,1000"],
        )
        page = await b.new_page(viewport={"width": 1440, "height": 1000})
        errs, bad = [], []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        await page.goto("http://127.0.0.1:8766/?stage=assets&project=5", wait_until="networkidle")
        await page.wait_for_timeout(2200)
        await page.locator(".asset-card", has_text="林小满").first.click()
        await page.wait_for_timeout(1000)
        await page.locator(".modal").first.hover()
        await page.mouse.wheel(0, 1800)
        await page.wait_for_timeout(500)
        btn = page.get_by_role("button", name="👕 环绕分层白模")
        if await btn.count() == 0:
            btn = page.get_by_role("button", name="👕 分层服装白模")
        await btn.first.click()
        await page.wait_for_timeout(4500)
        regen = page.get_by_role("button", name="↻ 重算")
        print("regen button count:", await regen.count())
        await regen.first.click()
        await page.wait_for_timeout(2500)
        await page.screenshot(path=OUT + r"\_regen_banner.png")
        txt = await page.locator(".modal").last.inner_text()
        for line in txt.splitlines():
            if "入队" in line or "重算" in line or "任务" in line:
                print("banner:", line)
        print("pageerrors:", len(errs), errs[:5])
        print("http>=400:", len(bad), bad[:5])
        await b.close()


asyncio.run(main())