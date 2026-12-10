"""A read-only wallet page shows only what's public: never this browser's saved contacts, proof links or payment
requests, even for the address you saved them under, and no wallet actions (Pay, Ask to prove, Send to a contact).
Connected as that wallet, they're all there.

    docker run --rm --network host -v "$PWD:/w" -w /w lk-pw python tools/e2e/run_readonly.py
"""
import json
from playwright.sync_api import sync_playwright
from run_disconnect import BASE, W, WALLET, mode

SAVED = "FzSVfSHtxP7YcQhq6ojSVbhKLphDJn7ucYETsBJMZ8v5"
SEED = """(() => { if (localStorage.getItem('seeded')) return; localStorage.setItem('seeded', '1');
  localStorage.setItem('lookalike-contacts-%s', JSON.stringify(['%s']));
  localStorage.setItem('lookalike-proofs', JSON.stringify([{code: 'pTEST1', name: 'Alice', status: 'waiting', created: Date.now()}]));
  localStorage.setItem('lookalike-requests', JSON.stringify([{code: 'rTEST1', amount: '5', symbol: 'USDC', label: 'Logo', status: 'open', wallet: '%s', created: Date.now()}]));
})();""" % (W, SAVED, W)


def panels(pg):
    pg.evaluate("location.hash='#contacts'"); pg.wait_for_timeout(700)
    ct = pg.inner_text("#ct-box")
    pg.evaluate("location.hash='#prove'"); pg.wait_for_timeout(500)
    pv = pg.inner_text("#pv-list")
    pg.evaluate("location.hash='#request'"); pg.wait_for_timeout(500)
    rq = pg.inner_text("#rq-list")
    return SAVED in ct, "Saved" in ct, "Your links" in pv, "Your requests" in rq


def actions(pg):
    pg.evaluate("location.hash='#contacts'"); pg.wait_for_timeout(500)
    send, prove = pg.locator("[data-ct-send]").count() > 0, pg.is_visible("#t-prove")
    pg.evaluate("location.hash='#pay'"); pg.wait_for_timeout(500)
    return pg.is_visible("#t-trade"), prove, send, pg.is_visible("#p-send")


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        ro = b.new_context(); ro.add_init_script(SEED)
        pg = ro.new_page(); pg.goto(f"{BASE}/wallet/{W}")
        assert mode(pg).lower() == "read-only"
        r = panels(pg)
        print("read-only:", r)
        assert r[1:] == (False, False, False), r
        print("ok  read-only: no saved contacts, proof links or payment requests from this browser")
        a = actions(pg)
        print("read-only actions:", a)
        assert a == (False, False, False, False), a
        print("ok  read-only: no Pay tab, no Ask to prove, no Send on contacts, #pay lands elsewhere")
        ctx = b.new_context(); ctx.add_init_script(SEED); ctx.add_init_script(WALLET)
        pg = ctx.new_page(); pg.goto(BASE + "/"); pg.click("#connect")
        assert mode(pg).lower() == "your wallet"
        r = panels(pg)
        print("connected:", r)
        assert r == (True, True, True, True), r
        print("ok  connected as that wallet: they're all there")
        a = actions(pg)
        print("connected actions:", a)
        assert a == (True, True, True, True), a
        print("ok  connected: Pay, Ask to prove and Send are back")
        b.close()
    print("read-only e2e: all passed")


if __name__ == "__main__":
    main()
