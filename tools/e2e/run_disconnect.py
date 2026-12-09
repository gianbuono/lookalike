"""Disconnect, in Chromium against the local service (its own file: the scans of run_reconnect.py use up the rate
limit; restart web between files). The fake wallet still trusts the site after a Disconnect, so a reload that stays
read-only proves the site itself forgot the wallet.

    docker run --rm --network host -v "$PWD:/w" -w /w lk-pw python tools/e2e/run_disconnect.py
"""
from playwright.sync_api import sync_playwright

BASE = "http://localhost:8000"
W = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
WALLET = """
(() => {
  const accounts = [{address: "%s", publicKey: new Uint8Array(32), chains: ["solana:mainnet"], features: []}];
  const wallet = {version: "1.0.0", name: "MetaMask", icon: "data:,", chains: ["solana:mainnet"], accounts,
    get features() { return {"standard:connect": {version: "1.0.0", connect: async (input) => {
      if (input && input.silent) return {accounts: localStorage.getItem("fake-trusted") ? accounts : []};
      localStorage.setItem("fake-trusted", "1"); return {accounts};
    }}, "standard:disconnect": {version: "1.0.0", disconnect: async () => { localStorage.setItem("fake-disconnected", "1"); }}}; }};
  class E extends Event { #d; constructor(cb){ super("wallet-standard:register-wallet"); this.#d = cb; }
    get detail(){ return this.#d; } get type(){ return "wallet-standard:register-wallet"; } }
  window.addEventListener("wallet-standard:app-ready", ({detail: api}) => api.register(wallet));
  window.dispatchEvent(new E(({register}) => register(wallet)));
})();
""" % W


def mode(pg):
    pg.wait_for_selector("#results:not([hidden])", timeout=90000)
    pg.wait_for_function("document.getElementById('w-mode').textContent.length > 0")
    return pg.inner_text("#w-mode")


def main():
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context()
        ctx.add_init_script(WALLET)
        pg = ctx.new_page()
        pg.goto(BASE + "/")
        pg.click("#connect")
        assert mode(pg).lower() == "your wallet"
        print("ok  connected: your wallet, with a Disconnect button")

        # Disconnect: the wallet is told, the site forgets it, and a reload stays read-only even though this fake
        # wallet still trusts the site (the site must not reconnect on its own).
        assert pg.is_visible("#disconnect")
        pg.click("#disconnect")
        pg.wait_for_url(BASE + "/", timeout=10000)
        pg.wait_for_timeout(500)
        assert pg.evaluate("localStorage.getItem('fake-disconnected')") == "1"
        assert pg.evaluate("localStorage.getItem('lookalike-last-wallet')") is None
        assert "Connect" in pg.inner_text("#connect") and pg.is_hidden("#disconnect")
        pg.goto("about:blank")
        pg.goto(f"{BASE}/wallet/{W}")
        assert mode(pg).lower() == "read-only", "after Disconnect a reload must not reconnect"
        assert pg.is_hidden("#disconnect")
        print("ok  Disconnect: the wallet is told, the site forgets it, home page, a reload stays read-only")
        pg.goto(BASE + "/")
        pg.click("#connect")
        assert mode(pg).lower() == "your wallet" and pg.is_visible("#disconnect")
        print("ok  Connect again after a Disconnect: your wallet")

        b.close()
    print("disconnect e2e: all passed")


if __name__ == "__main__":
    main()
