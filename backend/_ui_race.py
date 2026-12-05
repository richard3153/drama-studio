import asyncio
from playwright.async_api import async_playwright

OUT = r"D:\WFMJ\drama-studio\docs\screenshots\_race_skin.png"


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

        async def slow_glb(route):
            await asyncio.sleep(1.5)
            await route.continue_()
        await page.route("**/layered-mesh-file**", slow_glb)

        await page.goto("http://127.0.0.1:8766/?stage=assets&project=5", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        await page.locator(".asset-card", has_text="林小满").first.click()
        await page.wait_for_timeout(800)
        await page.locator(".modal").first.hover()
        await page.mouse.wheel(0, 1800)
        await page.wait_for_timeout(500)
        btn = page.get_by_role("button", name="👕 环绕分层白模")
        if await btn.count() == 0:
            btn = page.get_by_role("button", name="👕 分层服装白模")
        await btn.first.click()
        # GLB 还在下载时点“只看衣层”，加载完成后应仍保持隐藏素体
        await page.wait_for_timeout(300)
        await page.get_by_role("button", name="👕 只看衣层").click()
        await page.wait_for_timeout(2600)
        await page.screenshot(path=OUT)
        print("viewer:", (await page.locator(".modal").last.inner_text())[:110].replace("\n", " | "))
        print("pageerrors:", len(errs), "http>=400:", len(bad))
        await b.close()


asyncio.run(main())
