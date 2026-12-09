"""Silent reconnect after a reload, in Chromium against the local service. The fake wallet behaves like a real one:
a silent connect answers only if the site is already trusted (here: a flag the wallet sets on a normal connect).

    docker run --rm --network host -v "$PWD:/w" -w /w lk-pw python tools/e2e/run_reconnect.py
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
        print("ok  connected once: your wallet")

        pg.goto("about:blank")                                       # a real reload, not a hash change
        pg.goto(f"{BASE}/wallet/{W}#pay")
        assert mode(pg).lower() == "your wallet", "should reconnect silently after a reload"
        pg.wait_for_timeout(500)
        assert pg.evaluate("location.hash") == "#pay" and pg.is_visible("#send-to")
        print("ok  reload of /wallet/<address>#pay: reconnected silently, still your wallet, on Pay")

        pg.goto(BASE + "/sign")
        pg.wait_for_function("document.getElementById('connect').textContent.includes('wNnS')", timeout=10000)
        print("ok  another page: the header shows the remembered connection")
        pg.click("#connect")
        assert mode(pg).lower() == "your wallet"
        print("ok  the header button opens your wallet page")

        pg.goto("about:blank")
        pg.goto(BASE + "/prove")                                     # connected: /prove belongs to your wallet page
        pg.wait_for_url(f"**/wallet/{W}#prove", timeout=20000)
        pg.wait_for_selector("#p-prove:not([hidden]) #pv-form", timeout=90000)
        print("ok  /prove while connected opens your wallet page on Contacts › Ask to prove")

        pg.evaluate("location.hash='#contacts'")
        pg.wait_for_function("!document.getElementById('p-contacts').hidden", timeout=5000)
        print("ok  changing the # switches section (back button, links)")

        pg.evaluate("localStorage.removeItem('fake-trusted')")        # the wallet no longer trusts the site
        pg.goto("about:blank")
        pg.goto(f"{BASE}/wallet/{W}")
        assert mode(pg).lower() == "read-only", "an untrusted silent connect must leave the page read-only"
        print("ok  a wallet that no longer trusts the site: read-only, no popup")
        b.close()
    print("reconnect e2e: all passed")


if __name__ == "__main__":
    main()
