import sys, time
from playwright.sync_api import sync_playwright
url = "http://127.0.0.1:8765/"
out = sys.argv[1]
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(viewport={"width": 1320, "height": 900}); errs = []
    pg.on("pageerror", lambda e: errs.append(str(e))); pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.goto(url + "#cleanup"); time.sleep(3)
    pg.click("[data-dx='0']"); time.sleep(.5)
    pg.screenshot(path=f"{out}/c1-dupes.png", full_page=True)
    pg.click("[data-sec='junk']"); time.sleep(1.5)
    pg.click("input.pk-all[data-g='j0']"); time.sleep(.3)
    pg.screenshot(path=f"{out}/c2-junk.png", full_page=True)
    pg.click("#clean-go"); time.sleep(.6); pg.screenshot(path=f"{out}/c3-confirm.png")
    pg.click("#m-go"); time.sleep(4)
    pg.click("[data-sec='big']"); time.sleep(1.5); pg.screenshot(path=f"{out}/c4-big.png", full_page=True)
    pg.click("[data-sec='trash']"); time.sleep(1.5); pg.screenshot(path=f"{out}/c5-trash.png", full_page=True)
    pg.click("[data-sec='downloads']"); time.sleep(1.5); pg.screenshot(path=f"{out}/c6-dl.png", full_page=True)
    print("errors:", errs); b.close()
