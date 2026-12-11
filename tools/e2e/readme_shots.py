"""The README screenshots in docs/img/, taken from the live site (and, for the extension, Solana's own explorer).

    docker run --rm --network host -v "$PWD:/w" -w /w/tools/e2e lk-pw python readme_shots.py [wallet sign offer extension]
"""
import json
import pathlib
import sys
import tempfile

from playwright.sync_api import sync_playwright

SITE = "https://lookalike.webuo.it"
DEMO = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"      # the demo wallet: a real, heavily poisoned one
TX = json.load(open("txs.json"))["approve"]                  # a transaction hiding an Approve
LOSS_TX = "4ikbFxp4r2HfRxFBModNuHfQz6dEMEPNPS92PRoo8PsxkiFKiDAzDotetcB2P76teJCd2PhujL2jh4Wk75Pi1Mz6"   # 7 Dec case
IMG = pathlib.Path(__file__).resolve().parent.parent.parent / "docs" / "img"
EXT = pathlib.Path(__file__).resolve().parent.parent.parent / "extension"


def page(p, w, h):
    b = p.chromium.launch()
    return b, b.new_page(viewport={"width": w, "height": h}, color_scheme="dark")


def wallet(p):
    b, pg = page(p, 1280, 1000)
    pg.goto(SITE + "/")
    pg.wait_for_selector("#wallet")
    pg.fill("#wallet", DEMO)
    pg.click("#scan-btn")
    pg.wait_for_selector("#results:not([hidden])", timeout=90000)
    pg.wait_for_timeout(3000)
    pg.evaluate("window.scrollTo(0, document.querySelector('#wallet').getBoundingClientRect().top + scrollY - 90)")
    pg.wait_for_timeout(500)
    pg.screenshot(path=str(IMG / "wallet.png"))
    b.close()


def sign(p):
    b, pg = page(p, 1200, 900)
    pg.goto(SITE + "/sign")
    pg.wait_for_selector("#sg-input")
    pg.fill("#sg-input", TX)
    pg.fill("#sg-wallet", DEMO)
    pg.click("#sg-btn")
    pg.wait_for_function("document.querySelector('#sg-result').innerText.length > 80", timeout=90000)
    pg.wait_for_timeout(1500)
    pg.evaluate("window.scrollTo(0, document.querySelector('#sg-form').getBoundingClientRect().top + scrollY - 90)")
    pg.wait_for_timeout(500)
    pg.screenshot(path=str(IMG / "sign.png"))
    b.close()


def offer(p):
    b, pg = page(p, 1200, 900)
    pg.goto(SITE + "/")
    pg.wait_for_selector("#wallet")
    pg.evaluate("""() => { const h = [...document.querySelectorAll('h2.sec')].find(e => e.textContent.includes('Three ways'));
                           window.scrollTo(0, h.getBoundingClientRect().top + scrollY - 80); }""")
    pg.wait_for_timeout(800)
    pg.screenshot(path=str(IMG / "offer.png"))
    b.close()


def extension(p):
    """The extension's "Check this page" on the real 7 Dec loss: the twin that took 1,800 USDC, marked in red."""
    ctx = p.chromium.launch_persistent_context(
        tempfile.mkdtemp(), channel="chromium", headless=True, viewport={"width": 1100, "height": 760},
        color_scheme="dark", args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"])
    sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker")
    sw.evaluate("w => chrome.storage.local.set({wallets: [w], names: {[w]: 'My wallet'}})", DEMO)
    pg = ctx.new_page()
    pg.goto(f"https://explorer.solana.com/tx/{LOSS_TX}")
    pg.wait_for_selector("text=1,800.0011", timeout=60000)
    try:
        pg.get_by_text("OPT-OUT", exact=True).click(timeout=4000)     # the cookie banner: decline
    except Exception:
        pass
    r = sw.evaluate("""async () => { const [t] = await chrome.tabs.query({active: true});
                       return chrome.tabs.sendMessage(t.id, {kind: 'checkPage'}); }""")
    assert r["twins"] >= 1, r
    pg.wait_for_timeout(2500)                                          # it scrolls to the twin
    pg.screenshot(path=str(IMG / "extension.png"))
    ctx.close()


SHOTS = {"wallet": wallet, "sign": sign, "offer": offer, "extension": extension}

if __name__ == "__main__":
    with sync_playwright() as p:
        for name in sys.argv[1:] or SHOTS:
            SHOTS[name](p)
            print(name, "ok", flush=True)
