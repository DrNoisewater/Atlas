import sys, time
from playwright.sync_api import sync_playwright
url = "http://127.0.0.1:8765/"
out = sys.argv[1]
with sync_playwright() as p:
    b = p.chromium.launch()
    pg = b.new_page(viewport={"width": 1320, "height": 880})
    errs = []
    pg.on("console", lambda m: errs.append(m.text) if m.type == "error" else None)
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(url); time.sleep(4)
    pg.screenshot(path=f"{out}/1-overview.png", full_page=True)
    pg.fill("#q", "find my stage hand logo."); time.sleep(1.2)
    pg.screenshot(path=f"{out}/2-search.png")
    pg.fill("#q", ""); pg.goto(url + "#coverage"); time.sleep(2)
    pg.check("#all"); pg.click("[data-x='0']"); time.sleep(0.6)
    pg.screenshot(path=f"{out}/3-coverage.png", full_page=True)
    pg.click("#review"); time.sleep(1)
    pg.screenshot(path=f"{out}/4-plan-modal.png")
    pg.click("#m-go"); time.sleep(4)
    pg.goto(url + "#overview"); time.sleep(2)
    pg.screenshot(path=f"{out}/5-after.png", full_page=True)
    pg.goto(url + "#plan"); time.sleep(2); pg.screenshot(path=f"{out}/6-plan.png", full_page=True)
    pg.goto(url + "#dupes"); time.sleep(1.5); pg.screenshot(path=f"{out}/7-dupes.png", full_page=True)
    pg.goto(url + "#settings"); time.sleep(1.5); pg.screenshot(path=f"{out}/8-settings.png", full_page=True)
    print("errors:", errs)
    b.close()
