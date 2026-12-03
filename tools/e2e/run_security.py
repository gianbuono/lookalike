"""Security checkup and per-permission revoke, in Chromium against the local service. The clean-up answer is
crafted (three permissions: a known app, a personal wallet, a known twin) because real wallets with active
permissions are rare; the revoke request is captured to check it names only the chosen token account.

    docker run --rm --network host -v "$PWD:/w" -w /w mcr.microsoft.com/playwright/python:v1.49.0-jammy \
        sh -c 'pip install -q playwright==1.49.0 && python tools/e2e/run_security.py'
"""
import json
import pathlib

from playwright.sync_api import sync_playwright

OUT = pathlib.Path(__file__).resolve().parent / "out"
BASE = "http://localhost:8000"
W = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
CLEANUP = {"wallet": W, "fake": [], "skipped": [], "deposits_sol": 0, "permanent": [], "source": "",
           "delegates": [
               {"address": "AcctJup1111111111111111111111111111111111111", "mint": "m1", "symbol": "USDC",
                "delegate": "Dg1JupAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "delegated_amount": "250",
                "who": {"kind": "app", "level": "ok", "label": "An app: Jupiter limit order",
                        "detail": "Controlled by Jupiter limit order, a known program."}},
               {"address": "AcctWal1111111111111111111111111111111111111", "mint": "m2", "symbol": "BONK",
                "delegate": "Dg2WalBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB", "delegated_amount": "all",
                "who": {"kind": "wallet", "level": "warn", "label": "A personal wallet",
                        "detail": "Whoever holds this wallet's key can move these tokens."}},
               {"address": "AcctTwn1111111111111111111111111111111111111", "mint": "m3", "symbol": "JUP",
                "delegate": "Dg3TwnCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCCC", "delegated_amount": "1000",
                "who": {"kind": "twin", "level": "block", "label": "A known twin: revoke now",
                        "detail": "Lookalike's attack tracker caught this address planting bait."}}]}
WALLET = """
(() => {
  const wallet = {version: "1.0.0", name: "MetaMask", icon: "data:,", chains: ["solana:mainnet"],
    accounts: [{address: "%s", publicKey: new Uint8Array(32), chains: ["solana:mainnet"], features: []}],
    get features() { return {"standard:connect": {version: "1.0.0", connect: async () => ({accounts: this.accounts})}}; }};
  class E extends Event { #d; constructor(cb){ super("wallet-standard:register-wallet"); this.#d = cb; }
    get detail(){ return this.#d; } get type(){ return "wallet-standard:register-wallet"; } }
  window.addEventListener("wallet-standard:app-ready", ({detail: api}) => api.register(wallet));
  window.dispatchEvent(new E(({register}) => register(wallet)));
})();
""" % W


def main():
    OUT.mkdir(exist_ok=True)
    sent = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1000, "height": 1000})
        ctx.add_init_script(WALLET)
        pg = ctx.new_page()
        pg.route("**/api/cleanup/*", lambda r: r.fulfill(json=CLEANUP))

        def revoke(route):
            sent.append(json.loads(route.request.post_data))
            route.fulfill(json={"status": "ok", "revoking": len(sent[-1].get("accounts") or [1, 2, 3]),
                                "transaction": "AA==", "checks": [{"level": "ok", "title": "Simulated", "detail": "ok"}]})
        pg.route("**/api/permissions/revoke", revoke)

        pg.goto(BASE + "/security")
        assert "Security checkup" in pg.inner_text("#sec-title")
        assert "There's no login to log out of" in pg.inner_text("#sec-view")
        pg.screenshot(path=str(OUT / "11-security.png"), full_page=True)
        print("ok  /security: the four sections render")

        pg.fill("#sec-wallet", W)                 # not connected: the checkup opens the wallet read-only on Protect
        pg.click("#sec-go")
        pg.wait_for_selector("#p-clean:not([hidden]) .pm", timeout=90000)
        rows = pg.locator(".pm")
        assert rows.count() == 3
        assert "Jupiter limit order" in rows.nth(0).inner_text() and "known twin" in rows.nth(2).inner_text()
        print("ok  'Run the checkup' opens Clean up with each permission and who holds it")

        pg.click("#p-clean button[data-connect]")  # "Connect to revoke": back on Protect, with Revoke buttons
        pg.wait_for_selector("#p-clean:not([hidden]) [data-rvone]", timeout=90000)
        pg.click('[data-rvone="1"]')
        pg.wait_for_selector("#rvo1-out .result", timeout=30000)
        assert sent and sent[-1]["accounts"] == [CLEANUP["delegates"][1]["address"]], sent
        pg.screenshot(path=str(OUT / "12-revoke-one.png"))
        print("ok  'Connect to revoke' returns to Protect; one Revoke sends only that token account")
        pg.goto("about:blank"); pg.goto(BASE + "/security")
        pg.wait_for_url(f"**/wallet/{W}#protect", timeout=20000)
        print("ok  /security while connected opens your wallet page on Protect")
        b.close()
    print("security e2e: all passed")


if __name__ == "__main__":
    main()
