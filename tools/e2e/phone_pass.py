"""Phone pass (#8): every screen at phone sizes, inside a simulated wallet browser (a Solana wallet injected, as in
Phantom's or MetaMask's in-app browser). Flags what breaks on a phone:
  - anything wider than the screen (sideways scrolling)
  - tap targets smaller than 36 px (buttons, links, inputs)
  - text that overflows its box (long addresses)
and saves a full-page screenshot of each screen to tools/e2e/out/phone/.

    docker compose up -d web
    docker run --rm --network host -v "$PWD:/w" -w /w mcr.microsoft.com/playwright/python:v1.49.0-jammy \
        sh -c 'pip install -q playwright==1.49.0 && python tools/e2e/phone_pass.py'
"""
import json
import pathlib
import urllib.request

from playwright.sync_api import sync_playwright

OUT = pathlib.Path(__file__).resolve().parent / "out" / "phone"
BASE = "http://localhost:8000"
W = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
TXS = json.loads((pathlib.Path(__file__).resolve().parent / "txs.json").read_text())
PHONES = {"iphone-se": {"width": 375, "height": 667}, "android-360": {"width": 360, "height": 780}}
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
      "Version/17.0 Mobile/15E148 Safari/604.1")
WALLET = """
(() => {
  const wallet = {
    version: "1.0.0", name: "Phantom", icon: "data:,", chains: ["solana:mainnet"],
    accounts: [{address: "%s", publicKey: new Uint8Array(32), chains: ["solana:mainnet"], features: []}],
    get features() { return {
      "standard:connect": {version: "1.0.0", connect: async () => ({accounts: this.accounts})},
      "solana:signMessage": {version: "1.0.0", signMessage: async ({message}) => [{signedMessage: message, signature: new Uint8Array(64)}]}
    }; }
  };
  class E extends Event { #d; constructor(cb){ super("wallet-standard:register-wallet"); this.#d = cb; }
    get detail(){ return this.#d; } get type(){ return "wallet-standard:register-wallet"; } }
  window.addEventListener("wallet-standard:app-ready", ({detail: api}) => api.register(wallet));
  window.dispatchEvent(new E(({register}) => register(wallet)));
})();
""" % W

AUDIT = """() => {
  const vw = document.documentElement.clientWidth, out = {overflow: null, small: [], clipped: []};
  if (document.documentElement.scrollWidth > vw + 1) {
    const wide = [...document.querySelectorAll('body *')].filter(e => {
      const r = e.getBoundingClientRect(); return r.width && r.right > vw + 1 && getComputedStyle(e).position !== 'fixed';
    }).slice(0, 5).map(e => `${e.tagName.toLowerCase()}${e.id ? '#' + e.id : ''}.${[...e.classList].join('.')} right=${Math.round(e.getBoundingClientRect().right)}`);
    out.overflow = {scrollWidth: document.documentElement.scrollWidth, vw, wide};
  }
  for (const e of document.querySelectorAll('button, a, input, select, summary, [role=tab]')) {
    if (!e.offsetParent) continue;
    const r = e.getBoundingClientRect();
    if (!r.width || !r.height) continue;
    const inText = e.tagName === 'A' && e.closest('p, li, dd, span.sub, .sub, footer, .freecheck, .seelive');
    if (!inText && (r.height < 36 || r.width < 36))
      out.small.push(`${e.tagName.toLowerCase()}${e.id ? '#' + e.id : ''} "${(e.textContent || e.placeholder || '').trim().slice(0, 28)}" ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  for (const e of document.querySelectorAll('.addr-t, .py-addr, code, .mono, .finput, .pv-link code')) {
    if (e.offsetParent && e.scrollWidth > e.clientWidth + 2 && getComputedStyle(e).overflowX === 'visible')
      out.clipped.push(`${e.tagName.toLowerCase()}.${[...e.classList].join('.')} ${e.scrollWidth}>${e.clientWidth}`);
  }
  out.small = [...new Set(out.small)].slice(0, 12);
  return out;
}"""


def post(path, body):
    r = urllib.request.Request(BASE + path, data=json.dumps(body).encode(), headers={"content-type": "application/json"})
    return json.loads(urllib.request.urlopen(r).read())


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    proof = post("/api/prove", {})["code"]
    report = {}
    with sync_playwright() as p:
        b = p.chromium.launch()
        for phone, vp in PHONES.items():
            ctx = b.new_context(viewport=vp, user_agent=UA, is_mobile=True, has_touch=True, device_scale_factor=2)
            ctx.add_init_script(WALLET)
            pg = ctx.new_page()

            def shot(name, settle=900):
                pg.wait_for_timeout(settle)
                report[f"{phone}/{name}"] = pg.evaluate(AUDIT)
                pg.screenshot(path=str(OUT / f"{phone}-{name}.png"), full_page=name not in ("wallet-activity", "wallet-alerts", "wallet-overview"))

            for name, path in [("home", "/"), ("sign", "/sign"), ("extension", "/extension"), ("prove", "/prove"),
                               ("proof-link", f"/p/{proof}"), ("request", "/request"), ("attacks", "/attacks"),
                               ("cases", "/cases"), ("privacy", "/privacy")]:
                pg.goto(BASE + path)
                shot(name, 2500 if name in ("attacks", "home") else 900)

            pg.goto(BASE + "/sign")
            pg.fill("#sg-input", TXS["approve"])
            pg.fill("#sg-wallet", W)
            pg.click("#sg-btn")
            pg.wait_for_selector("#sg-result .result", timeout=60000)
            shot("sign-result")

            # Inside a wallet's browser: Connect opens the wallet's own view, then every tab.
            pg.goto(BASE + "/")
            pg.click("#connect")
            pg.wait_for_selector("#results:not([hidden])", timeout=90000)
            pg.wait_for_timeout(6000)
            shot("wallet-overview")
            for tab, name in [("t-alert", "wallet-alerts"), ("t-act", "wallet-activity"), ("t-trade", "wallet-send"),
                              ("t-swap", "wallet-swap"), ("t-req", "wallet-request"), ("t-contacts", "wallet-contacts"),
                              ("t-chk", "wallet-check"), ("t-prove", "wallet-prove"), ("t-clean", "wallet-protect")]:
                pg.evaluate(f"document.getElementById('{tab}').click()")
                shot(name, 700)
            pg.evaluate("document.getElementById('t-trade').click()")
            pg.fill("#send-to", "3iAqabkBrNd9pNzGei89F182okpYkdriJNEzkpWBjbVK")
            pg.fill("#send-amount", "0.001")
            pg.evaluate("document.getElementById('send-form').requestSubmit()")
            pg.wait_for_selector("#send-result .result", timeout=60000)
            shot("wallet-send-twin")
            ctx.close()
        b.close()
    (OUT / "report.json").write_text(json.dumps(report, indent=1))
    bad = 0
    for k, v in report.items():
        issues = [f"overflow {v['overflow']}" if v["overflow"] else None,
                  f"small: {v['small']}" if v["small"] else None,
                  f"clipped: {v['clipped']}" if v["clipped"] else None]
        issues = [i for i in issues if i]
        bad += bool(v["overflow"] or v["clipped"])
        print(("!! " if v["overflow"] or v["clipped"] else "ok ") + k + ("" if not issues else "  " + " | ".join(issues)))
    print(f"phone pass: {len(report)} screens, {bad} with overflow or clipped text")


if __name__ == "__main__":
    main()
