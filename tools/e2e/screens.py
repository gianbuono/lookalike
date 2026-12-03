"""README screenshots from the local service (same code as production).

    docker run --rm --network host -v "$PWD:/w" -w /w mcr.microsoft.com/playwright/python:v1.49.0-jammy \
        sh -c 'pip install -q playwright==1.49.0 && python tools/e2e/screens.py'
"""
import json
import pathlib
import shutil

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
IMG = ROOT / "docs" / "img"
E2E = ROOT / "tools" / "e2e"
BASE = "http://localhost:8000"
W = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1200, "height": 900}, color_scheme="dark")
        pg.goto(BASE + "/")
        pg.wait_for_timeout(2500)
        pg.screenshot(path=str(IMG / "landing.png"))
        pg.evaluate("document.querySelector('.ways').scrollIntoView({block:'start'}); window.scrollBy(0,-90)")
        pg.wait_for_timeout(500)
        pg.screenshot(path=str(IMG / "offer.png"))

        tx = json.loads((E2E / "txs.json").read_text())["approve"]
        pg.goto(BASE + "/sign")
        pg.fill("#sg-input", tx)
        pg.fill("#sg-wallet", W)
        pg.click("#sg-btn")
        pg.wait_for_selector("#sg-result .result", timeout=60000)
        pg.evaluate("document.getElementById('sg-result').scrollIntoView({block:'start'}); window.scrollBy(0,-90)")
        pg.wait_for_timeout(400)
        pg.screenshot(path=str(IMG / "sign.png"))
        b.close()
    for src, dst in (("1-approve-blocked.png", "extension.png"), ("9-request-pay.png", "request.png")):
        if (E2E / "out" / src).exists():
            shutil.copy(E2E / "out" / src, IMG / dst)
    print("screens written:", sorted(x.name for x in IMG.iterdir()))


if __name__ == "__main__":
    main()
