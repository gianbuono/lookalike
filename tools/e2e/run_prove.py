"""End-to-end test of 'Prove it's your wallet' (#39) in Chromium, against the local Lookalike service.

    docker compose up -d web
    docker run --rm --network host -v "$PWD:/w" -w /w mcr.microsoft.com/playwright/python:v1.49.0-jammy \
        sh -c 'pip install -q playwright==1.49.0 solders && python tools/e2e/run_prove.py'

The signer's wallet is a fake Wallet Standard wallet (named MetaMask, as the extension registers on Solana) whose
signMessage is a real ed25519 key held here, in Python.
"""
import pathlib

from playwright.sync_api import sync_playwright
from solders.keypair import Keypair

OUT = pathlib.Path(__file__).resolve().parent / "out"
BASE = "http://localhost:8000"
ANA = Keypair()
WALLET = """
(() => {
  const address = "%s";
  const wallet = {
    version: "1.0.0", name: "MetaMask", icon: "data:,", chains: ["solana:mainnet"],
    accounts: [{address, publicKey: new Uint8Array(32), chains: ["solana:mainnet"], features: []}],
    get features() { return {
      "standard:connect": {version: "1.0.0", connect: async () => ({accounts: this.accounts})},
      "solana:signMessage": {version: "1.0.0", signMessage: async ({account, message}) => {
        window.lastMessage = new TextDecoder().decode(message);
        const sig = await window.pySign(Array.from(message));
        return [{signedMessage: message, signature: new Uint8Array(sig)}];
      }}
    }; }
  };
  class E extends Event { #d; constructor(cb){ super("wallet-standard:register-wallet"); this.#d = cb; }
    get detail(){ return this.#d; } get type(){ return "wallet-standard:register-wallet"; } }
  window.addEventListener("wallet-standard:app-ready", ({detail: api}) => api.register(wallet));
  window.dispatchEvent(new E(({register}) => register(wallet)));
})();
""" % ANA.pubkey()


def main():
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1000, "height": 900})
        req = ctx.new_page()
        req.goto(f"{BASE}/prove")
        req.fill("#pv-name", "Ana")
        req.fill("#pv-expected", str(ANA.pubkey()))
        req.click("#pv-create")
        link = req.locator("#pv-done .pv-link code").first.inner_text(timeout=10000)
        assert "/p/" in link, link
        assert req.is_hidden("#pv-form") and "Link ready: send it to Ana" in req.inner_text("#pv-done")
        print("ok  requester: a one-time link was created:", link.split("/p/")[1][:6] + "…")

        signer_ctx = b.new_context(viewport={"width": 420, "height": 860})
        signer_ctx.expose_function("pySign", lambda arr: list(bytes(ANA.sign_message(bytes(arr)))))
        signer_ctx.add_init_script(WALLET)
        sp = signer_ctx.new_page()
        sp.goto(link)
        sp.click("#pf-go")
        sp.wait_for_selector("#pf-result .answer.known", timeout=15000)
        msg = sp.evaluate("window.lastMessage")
        assert "does not authorise any transaction" in msg and str(ANA.pubkey()) in msg, msg
        sp.screenshot(path=str(OUT / "6-prove-signed.png"))
        assert sp.inner_text("#connect").strip().endswith(str(ANA.pubkey())[-4:]), sp.inner_text("#connect")
        print("ok  signer: MetaMask (fake) connected, signed the message, done; the header shows the connection")

        # The finished link moves to "Your links" as one line, opened once so the result is seen in full.
        req.wait_for_selector("#pv-list .pv-row.ok[open] .pv-req.ok", timeout=15000)
        assert "Ana" in req.inner_text("#pv-list .pv-row.ok summary") and "verified" in req.inner_text("#pv-list .pv-row.ok summary")
        assert "Verified: Ana" in req.inner_text(".pv-row.ok .pv-req.ok h3")
        assert "matches the address you were given" in req.inner_text(".pv-row.ok .pv-req.ok")
        req.screenshot(path=str(OUT / "7-prove-verified.png"))
        print("ok  requester: 'Verified: Ana', matching the expected address, saved as verified")

        sp.goto(link)
        sp.wait_for_selector("#pf-result .answer", timeout=10000)
        assert "already been used" in sp.inner_text("#pf-result")
        print("ok  the link can't be used twice")

        # A link where the expected address is a copy: Ana proves her real one, the requester is warned.
        assert req.is_visible("#pv-form"), "once verified, the form comes back by itself"
        req.fill("#pv-name", "Ana again")
        req.fill("#pv-expected", str(Keypair().pubkey()))
        req.click("#pv-create")
        req.wait_for_selector("#pv-done:not([hidden]) .pv-link code", timeout=10000)
        link2 = req.locator("#pv-done .pv-link code").first.inner_text()
        assert link2 != link
        assert "Your links" in req.inner_text("#pv-list")       # the first one moved below
        sp.goto(link2)
        sp.click("#pf-go")
        sp.wait_for_selector("#pf-result .answer.known", timeout=15000)
        req.wait_for_selector("#pv-list .pv-row.bad[open]", timeout=15000)
        assert "proved a different address" in req.inner_text("#pv-list .pv-row.bad summary")
        assert "different address" in req.inner_text(".pv-row.bad .pv-req.bad h3")
        assert req.locator("#pv-list .pv-row.ok[open]").count() == 0, "older lines stay folded"
        req.screenshot(path=str(OUT / "8-prove-mismatch.png"))
        print("ok  a mismatch with the address you were given is flagged in red")
        n = req.locator("#pv-list .pv-row").count()
        req.locator("#pv-list [data-pv-del]").first.click()
        assert req.locator("#pv-list .pv-row").count() == n - 1
        print("ok  finished links return the form by themselves and can be dismissed")
        b.close()
    print("prove e2e: all passed")


if __name__ == "__main__":
    main()
