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
        await page.wait_for_timeout(2500)
        # 打开林小满角色卡
        card = page.locator(".asset-card", has_text="林小满").first
        await card.click()
        await page.wait_for_timeout(1200)
        # 滚到弹窗底部，露出三个白模按钮
        await page.locator(".modal").first.hover()
        await page.mouse.wheel(0, 1800)
        await page.wait_for_timeout(600)
        await page.screenshot(path=OUT + r"\37_layered_asset_entry.png")
        btn = page.get_by_role("button", name="👕 环绕分层白模")
        if await btn.count() == 0:
            btn = page.get_by_role("button", name="👕 分层服装白模")
        await btn.first.click()
        await page.wait_for_timeout(4500)
        await page.screenshot(path=OUT + r"\38_layered_viewer_front.png")
        # 只看衣层
        skin = page.get_by_role("button", name="👕 只看衣层")
        if await skin.count():
            await skin.first.click()
            await page.wait_for_timeout(1200)
            await page.screenshot(path=OUT + r"\39_layered_viewer_layers.png")
        # 打印关键状态
        print("title:", await page.title())
        print("viewer text:", (await page.locator(".modal").last.inner_text())[:300])
        print("pageerrors:", len(errs), errs[:5])
        print("http>=400:", len(bad), bad[:5])
        await b.close()

asyncio.run(main())
