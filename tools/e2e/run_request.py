"""End-to-end test of payment requests with a verified address (#40) in Chromium, against the local service.

    docker compose up -d web
    docker run --rm --network host -v "$PWD:/w" -w /w mcr.microsoft.com/playwright/python:v1.49.0-jammy \
        sh -c 'pip install -q playwright==1.49.0 solders && python tools/e2e/run_request.py'

Ana's wallet is a fake MetaMask (Wallet Standard) signing with a real key; Marco's is a fake wallet on the example
address. The payment itself is marked in the local database (the on-chain lookup is covered by unit tests).
"""
import pathlib
import subprocess

from playwright.sync_api import sync_playwright
from solders.keypair import Keypair

OUT = pathlib.Path(__file__).resolve().parent / "out"
BASE = "http://localhost:8000"
ANA = Keypair()
MARCO = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"


def wallet(address, can_sign=True):
    sign = """,
      "solana:signMessage": {version: "1.0.0", signMessage: async ({message}) => {
        const sig = await window.pySign(Array.from(message));
        return [{signedMessage: message, signature: new Uint8Array(sig)}];
      }}""" if can_sign else ""
    return """
(() => {
  const wallet = {
    version: "1.0.0", name: "MetaMask", icon: "data:,", chains: ["solana:mainnet"],
    accounts: [{address: "%s", publicKey: new Uint8Array(32), chains: ["solana:mainnet"], features: []}],
    get features() { return {
      "standard:connect": {version: "1.0.0", connect: async () => ({accounts: this.accounts})}%s
    }; }
  };
  class E extends Event { #d; constructor(cb){ super("wallet-standard:register-wallet"); this.#d = cb; }
    get detail(){ return this.#d; } get type(){ return "wallet-standard:register-wallet"; } }
  window.addEventListener("wallet-standard:app-ready", ({detail: api}) => api.register(wallet));
  window.dispatchEvent(new E(({register}) => register(wallet)));
})();
""" % (address, sign)


def main():
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        actx = b.new_context(viewport={"width": 1000, "height": 900})
        actx.expose_function("pySign", lambda arr: list(bytes(ANA.sign_message(bytes(arr)))))
        actx.add_init_script(wallet(str(ANA.pubkey())))
        ana = actx.new_page()
        ana.goto(f"{BASE}/request")
        ana.fill("#rq-amount", "0.25")
        ana.select_option("#rq-token", "USDC")
        ana.fill("#rq-label", "Logo design")
        ana.fill("#rq-note", "Invoice 12")
        ana.click("#rq-go")
        link = ana.locator("#rq-done .pv-link code").first.inner_text(timeout=15000)
        assert ana.is_hidden("#rq-form") and "Payment link ready: 0.25 USDC for Logo design" in ana.inner_text("#rq-done")
        assert "/r/" in link, link
        code = link.split("/r/")[1]
        print("ok  Ana: request signed with her wallet, link created")

        mctx = b.new_context(viewport={"width": 1000, "height": 1000})
        mctx.add_init_script(wallet(MARCO, can_sign=False))
        marco = mctx.new_page()
        marco.goto(link)
        marco.wait_for_selector(".py-amt", timeout=15000)
        assert marco.inner_text(".py-amt") == "0.25 USDC" and str(ANA.pubkey()) in marco.inner_text(".py-addr")
        assert "Signed by the wallet that receives the money" in marco.inner_text(".py-ok") and "still checks the address" in marco.inner_text(".py-ok")
        marco.wait_for_selector("#py-qr svg", timeout=15000)
        marco.screenshot(path=str(OUT / "9-request-pay.png"))
        print("ok  Marco: amount, verified address and Solana Pay QR shown")

        marco.click("#py-browser")
        marco.wait_for_function("document.getElementById('send-to') && document.getElementById('send-to').value.length > 30", timeout=60000)
        assert marco.input_value("#send-to") == str(ANA.pubkey()) and marco.input_value("#send-amount") == "0.25"
        assert "Paying a signed request" in marco.inner_text("#send-mode")
        assert marco.is_visible("#send-to"), "the Send panel should be the one showing"
        marco.screenshot(path=str(OUT / "10-request-send-filled.png"))
        print("ok  Marco: 'Pay with my wallet' opens Send filled in, labelled as a signed request")

        subprocess.run(["true"])  # the payment is marked below, from the host
        (OUT / "mark_paid.txt").write_text(code)
        b.close()
    print("request e2e (part 1): all passed; code", code)


if __name__ == "__main__":
    main()
