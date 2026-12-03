"""Sweep (#55): logged in with a main wallet, connect an old one (an account switch, as in Phantom), see what would
move, change a choice, start. The fake wallet can't really sign, so the run stops at the first approval: what's
checked is that the first step is prepared and handed to the OTHER account, never the main one.

    docker compose up -d web
    docker run --rm --network host -v "$PWD:/w" -w /w/tools/e2e lk-pw sh -c 'pip install -q solders; python run_sweep.py'
"""
import pathlib

from playwright.sync_api import sync_playwright
from solders.keypair import Keypair

from phone_pass import W as OLD

OUT = pathlib.Path(__file__).resolve().parent / "out"
BASE = "http://localhost:8000"
MAIN = str(Keypair().pubkey())          # a fresh, empty wallet: the one you're logged in with
WALLET = """
(() => {
  window.__acct = "%s"; window.__signs = [];
  const wallet = {
    version: "1.0.0", name: "Phantom", icon: "data:,", chains: ["solana:mainnet"],
    get accounts() { return [{address: window.__acct, publicKey: new Uint8Array(32), chains: ["solana:mainnet"], features: []}]; },
    get features() { return {
      "standard:connect": {version: "1.0.0", connect: async () => ({accounts: this.accounts})},
      "solana:signTransaction": {version: "1.0.0", signTransaction: async ({account, transaction}) => {
        window.__signs.push(account.address); return [{signedTransaction: transaction}]; }}
    }; }
  };
  class E extends Event { #d; constructor(cb){ super("wallet-standard:register-wallet"); this.#d = cb; }
    get detail(){ return this.#d; } get type(){ return "wallet-standard:register-wallet"; } }
  window.addEventListener("wallet-standard:app-ready", ({detail: api}) => api.register(wallet));
  window.dispatchEvent(new E(({register}) => register(wallet)));
})();
""" % MAIN


METAMASK = """
(() => {
  window.__mmSigns = [];
  const wallet = {
    version: "1.0.0", name: "MetaMask", icon: "data:,", chains: ["solana:mainnet"],
    accounts: [{address: "%s", publicKey: new Uint8Array(32), chains: ["solana:mainnet"], features: []}],
    get features() { return {
      "standard:connect": {version: "1.0.0", connect: async () => ({accounts: this.accounts})},
      "solana:signTransaction": {version: "1.0.0", signTransaction: async ({account, transaction}) => {
        window.__mmSigns.push(account.address); return [{signedTransaction: transaction}]; }}
    }; }
  };
  class E extends Event { #d; constructor(cb){ super("wallet-standard:register-wallet"); this.#d = cb; }
    get detail(){ return this.#d; } get type(){ return "wallet-standard:register-wallet"; } }
  window.addEventListener("wallet-standard:app-ready", ({detail: api}) => api.register(wallet));
  window.dispatchEvent(new E(({register}) => register(wallet)));
})();
""" % OLD


def mixed(b):
    """Logged in with Phantom, the other wallet in MetaMask: pick MetaMask, nothing to switch."""
    ctx = b.new_context(viewport={"width": 1200, "height": 1000}, color_scheme="dark")
    ctx.add_init_script(WALLET)
    ctx.add_init_script(METAMASK)
    pg = ctx.new_page()
    pg.goto(BASE + "/")
    pg.click("#connect")
    pg.click("#wallet-pick .pick:has-text('Phantom')")
    pg.wait_for_function("typeof S !== 'undefined' && S.own && S.port", timeout=90000)
    pg.evaluate("document.getElementById('t-clean').click()")
    pg.click("[data-sw-w]:has-text('MetaMask')")
    pg.wait_for_selector("#sweep-box .sw-sel", timeout=120000)
    assert f"Sweep {OLD[:4]}" in pg.inner_text("#sweep-box") and "approve each step" in pg.inner_text("#sweep-box")
    pg.click("#sw-go")
    pg.wait_for_function("window.__mmSigns.length > 0", timeout=120000)
    assert set(pg.evaluate("window.__mmSigns")) == {OLD} and pg.evaluate("window.__signs") == []
    assert pg.evaluate("window.__acct") == MAIN, "Phantom stays on the main account"
    print("ok  mixed apps: logged in with Phantom, the other wallet in MetaMask signs; Phantom is never asked")
    ctx.close()


def main():
    OUT.mkdir(exist_ok=True)
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(viewport={"width": 1200, "height": 1000}, color_scheme="dark")
        ctx.add_init_script(WALLET)
        pg = ctx.new_page()
        pg.goto(BASE + "/")
        pg.click("#connect")
        pg.wait_for_function("typeof S !== 'undefined' && S.own && S.port", timeout=90000)
        pg.evaluate("document.getElementById('t-clean').click()")
        pg.wait_for_selector("#sweep-box:not([hidden]) [data-sw-w]")
        assert MAIN[:4] in pg.inner_text("#sweep-box")
        print("ok  logged in: Protect offers to bring another wallet's leftovers here")

        pg.click("[data-sw-w]")
        pg.wait_for_function("document.getElementById('sw-err').textContent.length > 0")
        assert "same wallet" in pg.inner_text("#sw-err")
        print("ok  connecting without switching accounts is caught: 'gave this same wallet'")

        pg.evaluate(f"window.__acct = '{OLD}'")
        before = pg.evaluate("document.getElementById('sweep-box').offsetHeight")
        pg.click("[data-sw-w]")
        pg.wait_for_selector("#sweep-box .loadnote", timeout=10000)
        during = pg.evaluate("document.getElementById('sweep-box').offsetHeight")
        assert during >= before - 1, f"the card shrank while loading: {before} -> {during}"
        print(f"ok  while it reads the other wallet the card keeps its height ({before} -> {during} px): nothing jumps")
        pg.wait_for_selector("#sweep-box .sw-sel", timeout=120000)
        text = pg.inner_text("#sweep-box")
        assert f"Sweep {OLD[:4]}" in text and "This wallet gets" in text and "ends at zero SOL" in text, text
        assert "not listed on CoinGecko" in text and " · not listed" in text
        # the SOL is a choice too: leave it, and the other wallet keeps it
        pg.select_option("#sw-sol", "leave")
        assert "keeps its SOL" in pg.inner_text("#sweep-box .sw-sum")
        pg.select_option("#sw-sol", "move")
        assert "ends at zero SOL" in pg.inner_text("#sweep-box .sw-sum")
        n_swap = pg.evaluate("Object.values(SW.choice).filter(a => a === 'swap').length")
        assert n_swap > 0
        first = pg.locator("#sweep-box .sw-sel[data-sw-mint]").first
        first.select_option("leave")
        assert pg.evaluate("Object.values(SW.choice).filter(a => a === 'swap').length") == n_swap - 1
        pg.screenshot(path=str(OUT / "sweep-plan.png"), full_page=True)
        print(f"ok  other wallet read: {n_swap} coins to swap by default, unlisted tokens left; a choice can change")

        pg.click("#sw-go")
        pg.wait_for_function("window.__signs.length > 0", timeout=120000)
        assert set(pg.evaluate("window.__signs")) == {OLD}, "only the other wallet is ever asked to sign"
        pg.wait_for_selector("#sw-steps .sw-step.bad", timeout=60000)
        assert "nothing else was signed" in pg.inner_text("#sw-steps") or "Stopped" in pg.inner_text("#sw-steps")
        assert pg.is_hidden("#sw-go") and pg.locator("#sw-steps .spin").count() == 0, "the run is over: nothing looks busy"
        pg.wait_for_timeout(8000)          # the balances refresh after a run: the steps and the error must stay
        assert pg.locator("#sw-steps .sw-step.bad").count() > 0 and "Stopped" in pg.inner_text("#sw-steps")
        pg.screenshot(path=str(OUT / "sweep-run.png"), full_page=True)
        # the completion card (a real run can't land with a fake wallet: drawn with what a run reports)
        pg.evaluate("""() => { SW.sol = 'move'; sweepDone({swap: 1, move: 0, burn: 2, close: 3, sol: 0.0051, kept: 0.001},
                                                      document.getElementById('sw-steps')); }""")
        card = pg.inner_text("#sw-steps .sw-done")
        assert "Sweep complete" in card and "1 coin swapped to SOL · 2 tokens burned · 3 accounts closed" in card, card
        assert "0.005100 SOL sent to" in card and "keeps 0.0010 SOL" in card, card
        pg.locator("#sw-steps .sw-done").screenshot(path=str(OUT / "sweep-done.png"))
        print("ok  a finished run ends with a 'Sweep complete' card saying what landed")
        print("ok  start: the first step is prepared and handed to the other account; an unsigned one is refused, and it stops")
        ctx.close()
        mixed(b)
        b.close()
    print("sweep e2e: all passed")


if __name__ == "__main__":
    main()
