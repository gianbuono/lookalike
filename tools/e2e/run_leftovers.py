"""Leftovers: small real coins found by a scan, with nothing connected, then one tap to swap each to SOL once the
wallet is connected (the Swap form opens filled in: that coin, its whole balance, to SOL).

    docker compose up -d web
    docker run --rm --network host -v "$PWD:/w" -w /w lk-pw python tools/e2e/run_leftovers.py
"""
import pathlib

from playwright.sync_api import sync_playwright

from phone_pass import WALLET, W

OUT = pathlib.Path(__file__).resolve().parent / "out"
BASE = "http://localhost:8000"


def main():
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        # 1. A scan with nothing connected: the leftovers show, with one button to connect.
        pg = b.new_page(viewport={"width": 1200, "height": 900}, color_scheme="dark")
        pg.goto(f"{BASE}/wallet/{W}")
        pg.wait_for_selector("#results:not([hidden])", timeout=90000)
        pg.wait_for_function("typeof S !== 'undefined' && S.port", timeout=90000)
        lo = pg.evaluate("S.port.leftovers")
        assert lo and lo["count"] > 0, lo
        assert "left over" in pg.inner_text("#summary")
        pg.evaluate("document.getElementById('t-clean').click()")
        pg.wait_for_selector("#leftovers:not([hidden]) .lo-row")
        head = pg.inner_text("#leftovers .rc b")
        assert "left over in" in head, head
        assert pg.locator("#leftovers [data-lo-swap]").count() == 0        # no wallet actions read-only
        assert pg.inner_text("#leftovers [data-connect]").strip() == "Connect to swap them"
        pg.screenshot(path=str(OUT / "leftovers-scan.png"))
        print(f"ok  scan, nothing connected: '{head}', one button offers to connect")
        pg.close()

        # 2. Connected as that wallet: Swap to SOL opens the Swap form filled in.
        ctx = b.new_context(viewport={"width": 1200, "height": 900}, color_scheme="dark")
        ctx.add_init_script(WALLET)
        pg = ctx.new_page()
        pg.goto(BASE + "/")
        pg.click("#connect")
        pg.wait_for_selector("#results:not([hidden])", timeout=90000)
        pg.wait_for_function("typeof S !== 'undefined' && S.port && S.own", timeout=90000)
        pg.evaluate("document.getElementById('t-clean').click()")
        pg.wait_for_selector("#leftovers .lo-row [data-lo-swap]")
        first = pg.locator("#leftovers [data-lo-swap]").first
        mint = first.get_attribute("data-lo-swap")
        assert first.inner_text().strip() == "Swap to SOL"
        first.click()
        pg.wait_for_function("Number(document.getElementById('swap-amount').value) > 0", timeout=30000)
        assert not pg.is_hidden("#swap-form")
        assert pg.input_value("#swap-in") == mint and pg.input_value("#swap-out") == "SOL"
        pg.screenshot(path=str(OUT / "leftovers-swap.png"))
        print("ok  connected: 'Swap to SOL' opens Swap with that coin, its whole balance, to SOL")
        b.close()
    print("leftovers e2e: all passed")


if __name__ == "__main__":
    main()
