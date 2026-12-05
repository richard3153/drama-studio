"""画布改造验证：端口/连线/节点控件/参考面板 + 截图。"""
import asyncio
from playwright.async_api import async_playwright

OUT = r"D:\WFMJ\drama-studio\docs\screenshots"
BASE = "http://127.0.0.1:8766"


async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(
            executable_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            headless=True,
            args=["--use-gl=angle", "--enable-webgl", "--ignore-gpu-blocklist",
                  "--disable-gpu-sandbox", "--window-size=1600,1000"],
        )
        page = await b.new_page(viewport={"width": 1600, "height": 1000})
        errs, bad = [], []
        page.on("pageerror", lambda e: errs.append(str(e)))
        page.on("response", lambda r: bad.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        await page.goto(BASE + "/?stage=canvas&project=5", wait_until="networkidle")
        await page.wait_for_timeout(2500)
        for label in ("铺满素材", "自动连线", "整理布局"):
            btn = page.locator("button", has_text=label).first
            if await btn.count():
                await btn.click()
                await page.wait_for_timeout(1400)
        await page.wait_for_timeout(1200)
        before = await page.locator(".cv-edge").count()
        src = page.locator(".cv-node.k-frame .cv-port.out").first
        dst = page.locator(".cv-node.k-video").first
        if await src.count() and await dst.count():
            ob = await src.bounding_box()
            tb = await dst.bounding_box()
            await page.mouse.move(ob["x"] + ob["width"] / 2, ob["y"] + ob["height"] / 2)
            await page.mouse.down()
            await page.mouse.move(tb["x"] + tb["width"] * 0.4, tb["y"] + 80, steps=16)
            await page.mouse.up()
            await page.wait_for_timeout(900)
            after = await page.locator(".cv-edge").count()
            print(f"拖端口连线：{before} -> {after}")
        await page.screenshot(path=OUT + r"\45_canvas_nodes.png")
        node = page.locator(".cv-node").first
        if await node.count():
            box = await node.bounding_box()
            await page.mouse.move(box["x"] + 100, box["y"] + 13)
            await page.mouse.down()
            await page.mouse.up()
            await page.wait_for_timeout(700)
            await page.screenshot(path=OUT + r"\46_canvas_selected.png")
        chip = page.locator("button.cv-chip", has_text="参考").first
        if await chip.count():
            await chip.click()
            await page.wait_for_timeout(2200)
            await page.screenshot(path=OUT + r"\47_canvas_refs.png")
        print("pageerror:", errs[:5])
        print("http>=400:", [x for x in bad if "/api/log" not in x][:8])
        print("nodes:", await page.locator(".cv-node").count(),
              "edges:", await page.locator(".cv-edge").count(),
              "ports:", await page.locator(".cv-port").count())
        await b.close()

asyncio.run(main())