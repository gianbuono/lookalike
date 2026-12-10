"""End-to-end test of the browser extension in real Chromium, against the local Lookalike service.

    docker compose up -d web          # the API on localhost:8000
    docker run --rm --network host -v "$PWD:/w" -w /w mcr.microsoft.com/playwright/python:v1.49.0-jammy \
        python tools/e2e/run_extension.py

Screenshots land in tools/e2e/out/. Exits non-zero on the first failed expectation.
"""
import functools
import http.server
import json
import pathlib
import tempfile
import threading

from playwright.sync_api import sync_playwright

HERE = pathlib.Path(__file__).resolve().parent
EXT = HERE.parent.parent / "extension"
OUT = HERE / "out"
TXS = json.loads((HERE / "txs.json").read_text())
W = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
TWIN = "3iAqabkBrNd9pNzGei89F182okpYkdriJNEzkpWBjbVK"      # a twin planted in W's history
REAL = "3iAqDuNqJNxrapmdwiUtsM9jrgaiBLCFNzFeCA57jbVK"      # the contact it copies


def serve():
    h = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(HERE))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8765), h)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def main():
    OUT.mkdir(exist_ok=True)
    serve()
    with sync_playwright() as p, tempfile.TemporaryDirectory() as prof:
        ctx = p.chromium.launch_persistent_context(prof, channel="chromium", headless=True,
                                                   viewport={"width": 1100, "height": 760},
                                                   args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}"])
        sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker")
        sw.evaluate("""w => chrome.storage.local.set({api: 'http://localhost:8000', wallets: [w], names: {[w]: 'Example'}})""", W)
        print("extension loaded:", sw.url, flush=True)
        page = ctx.new_page()
        page.on("console", lambda m: print("  [page]", m.text) if "Lookalike" in m.text else None)
        page.goto("http://127.0.0.1:8765/wallet_page.html")
        # A hostile page listens to window messages to answer the guard before the real verdict: it must hear nothing.
        page.evaluate("""() => { window.__leak = 0; addEventListener('message', e => {
            if (e.data && String(e.data.ch || '').startsWith('lookalike')) window.__leak++; }); }""")
        page.wait_for_timeout(800)

        def sign(fn, tx, key, shot):
            page.evaluate(f"() => {{ window.r = {fn}({json.dumps(tx)}); }}")   # don't wait: it settles after the overlay
            page.wait_for_timeout(9000)                        # the API simulates on mainnet: a few seconds
            page.screenshot(path=str(OUT / shot))
            if key:
                page.keyboard.press(key)
            return page.evaluate("window.r")

        r = sign("signStd", TXS["approve"], "Escape", "1-approve-blocked.png")
        assert r.startswith("rejected: Lookalike"), r
        assert page.evaluate("stdSigned") == 0
        print("ok  Wallet Standard: an Approve is stopped and Cancel (Escape) never reaches the wallet")

        r = sign("signStd", TXS["transfer"], "Enter", "2-transfer-warn.png")
        assert r == "signed" and page.evaluate("stdSigned") == 1, r
        print("ok  Wallet Standard: a transfer to a new address warns, and Continue (Enter) reaches the wallet")

        r = sign("signLegacy", TXS["approve"], "Escape", "3-legacy-blocked.png")
        assert r.startswith("rejected: Lookalike") and page.evaluate("legacySigned") == 0, r
        print("ok  window.solana: the same Approve is stopped")

        page.evaluate(f"pasteInto({json.dumps(TWIN)})")
        page.wait_for_selector("lookalike-badge", state="attached", timeout=60000)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(OUT / "4-paste-twin.png"))
        print("ok  pasting a twin into a field shows the badge and the warning")
        # The chip under the field has a × to dismiss it (closed shadow root: find its right edge by hit-testing).
        n = page.locator("lookalike-badge").count()
        x, y = page.evaluate("""() => { const b = document.getElementById('to').getBoundingClientRect(), y = b.bottom + 17;
          let last = -1; for (let x = b.left; x < innerWidth; x += 2) if (document.elementFromPoint(x, y)?.tagName === 'LOOKALIKE-BADGE') last = x;
          return [last - 15, y]; }""")
        assert x > 0, "chip not found under the field"
        page.screenshot(path=str(OUT / "4b-chip-dismiss.png"), clip={"x": max(0, x - 300), "y": y - 40, "width": 340, "height": 70})
        page.mouse.click(x, y); page.wait_for_timeout(300)
        assert page.locator("lookalike-badge").count() == n - 1, "the chip didn't go away"
        print("ok  the chip under the field can be dismissed with its ×")
        # Nothing is marked until the person asks ("Check this page" in the menu or the right-click menu).
        assert page.locator("lookalike-mark").count() == 0
        # The wallet's recent history moves on (3iAq… dropped out by 9 Dec): use a twin and the contact it copies
        # from today's marks, written into the page the way a wallet's history shows them.
        m = sw.evaluate("w => fetch('http://localhost:8000/api/marks/' + w).then(r => r.json())", W)
        twin, real = next((t, r) for t, r in m["twins"] if r in m["contacts"])
        page.evaluate("""([t, r]) => { const li = document.querySelectorAll('li');
            li[0].innerHTML = `Received 0.00001 SOL from <a href="/account/${t}">${t.slice(0, 4)}…${t.slice(-4)}</a>`;
            li[1].textContent = `Sent 12 USDC to ${r}`; }""", [twin, real])
        r = sw.evaluate("""async () => { const [t] = await chrome.tabs.query({active: true});
                                          return chrome.tabs.sendMessage(t.id, {kind: 'checkPage'}); }""")
        page.wait_for_timeout(800)
        assert r["twins"] == 1 and r["contacts"] == 1, r
        assert page.locator('lookalike-mark[data-kind="twin"]').count() == 1
        page.screenshot(path=str(OUT / "5-check-page.png"))
        print("ok  'Check this page' marks the twin (by its link) and the real contact, only when asked")
        page.goto("http://127.0.0.1:8765/wallet_page.html")
        page.evaluate("""() => { window.__leak = 0; addEventListener('message', e => {
            if (e.data && String(e.data.ch || '').startsWith('lookalike')) window.__leak++; }); }""")
        r = sign("signStd", TXS["approve"], "Escape", "ext-leak.png")
        assert r.startswith("rejected: Lookalike") and page.evaluate("window.__leak") == 0, r
        print("ok  the guard's checks never pass through window messages: a page has nothing to read or answer")
        ctx.close()
    print("extension e2e: all passed")


if __name__ == "__main__":
    main()
