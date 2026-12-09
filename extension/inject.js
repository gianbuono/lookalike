// Runs in the page itself, before the site's own scripts, and wraps every Solana wallet the site can see:
//   - Wallet Standard wallets (MetaMask's Solana accounts, Phantom, Solflare, Backpack...), caught as they register
//   - the older injected providers (window.solana, window.phantom.solana, window.solflare, window.backpack)
// Before a wallet is asked to sign, the transaction goes to Lookalike (through the extension, never straight from
// the page) and the verdict is shown. Quiet when there's no known threat: a small green note, and the wallet opens.
// At risk, the person chooses: Cancel, or continue to the wallet's own prompt.
(() => {
  if (window.__lookalikeGuard) return;
  Object.defineProperty(window, "__lookalikeGuard", {value: true});
  const CH = "lookalike-ext";
  // Captured before any site script runs: a page that later patches these can't reach into the overlay.
  const attachShadow = Element.prototype.attachShadow;
  const createElement = Document.prototype.createElement;

  // -- talking to the extension (the content script relays to the background worker) --------------------------
  // A private bridge, never window.postMessage (any page script can read and answer those, so a hostile page
  // could fake the verdict): an element made here at document_start, before any page script runs. The content
  // script (also at document_start) picks it up, then it leaves the page. Events on it reach only the two of us.
  const addListener = EventTarget.prototype.addEventListener, fireOn = EventTarget.prototype.dispatchEvent;
  // Whichever of the two scripts runs first makes it; the second takes it off the page (both run before any page
  // script, so the page never sees it).
  let bridge = Document.prototype.querySelector.call(document, "lookalike-bridge");
  if (bridge) bridge.remove();
  else {
    bridge = createElement.call(document, "lookalike-bridge");
    (document.documentElement || document).appendChild(bridge);
    setTimeout(() => bridge.remove(), 0);               // never left on the page, even without the extension
  }
  let seq = 0;
  const pending = new Map();
  addListener.call(bridge, "lookalike:toPage", e => {
    let d; try { d = JSON.parse(e.detail); } catch (_) { return; }
    const done = pending.get(d.id);
    if (done) { pending.delete(d.id); done(d.result || {error: "no answer"}); }
  });
  const tell = (kind, body, id) => fireOn.call(bridge, new CustomEvent("lookalike:toExt", {detail: JSON.stringify({id, kind, body})}));
  function ask(kind, body) {
    return new Promise(resolve => {
      const id = `${++seq}:${Math.random().toString(36).slice(2)}`;
      pending.set(id, resolve);
      tell(kind, body, id);
      setTimeout(() => { if (pending.has(id)) { pending.delete(id); resolve({error: "Lookalike took too long to answer"}); } }, 30000);
    });
  }
  const toB64 = u8 => {
    let s = "";
    for (let i = 0; i < u8.length; i += 0x8000) s += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
    return btoa(s);
  };

  // -- the overlay (shadow DOM, so the site's styles can't reach it) -------------------------------------------
  const CSS = `
    :host{all:initial}
    .wrap{position:fixed;inset:0;z-index:2147483647;display:grid;place-items:center;background:rgba(6,8,15,.55);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
    .card{width:min(460px,calc(100vw - 24px));max-height:calc(100vh - 32px);overflow:auto;background:#10131c;color:#e9ecf5;border:1px solid #2a3044;border-radius:16px;box-shadow:0 20px 60px rgba(0,0,0,.5)}
    .head{display:flex;gap:.6rem;align-items:center;padding:14px 16px;font-weight:700;font-size:15px}
    .head img{width:22px;height:22px}
    .ok .head{background:linear-gradient(90deg,rgba(20,241,149,.16),transparent);color:#4ef0b0}
    .warn .head{background:linear-gradient(90deg,rgba(255,184,0,.16),transparent);color:#ffc94d}
    .blocked .head{background:linear-gradient(90deg,rgba(255,77,109,.2),transparent);color:#ff6b86}
    .sum{padding:0 16px 8px;color:#aab2c8}
    .chg{display:flex;flex-wrap:wrap;gap:6px;padding:4px 16px 10px}
    .chg span{font:600 12.5px ui-monospace,Menlo,monospace;padding:3px 8px;border-radius:8px;border:1px solid #2a3044}
    .chg .out{color:#ff7d93}.chg .in{color:#4ef0b0}
    .row{display:grid;grid-template-columns:18px 1fr;gap:2px 8px;padding:8px 16px;border-top:1px solid #1e2333}
    .dot{width:16px;height:16px;border-radius:50%;display:grid;place-items:center;font:700 10px system-ui;color:#0b0d14;margin-top:2px}
    .row.ok .dot{background:#14f195}.row.warn .dot{background:#ffb800}.row.block .dot{background:#ff4d6d;color:#fff}
    .row b{font-size:13.5px}.row p{grid-column:2;margin:0;font-size:12.5px;color:#9aa3bb}
    .btns{display:flex;gap:8px;justify-content:flex-end;padding:12px 16px;border-top:1px solid #1e2333}
    button{font:600 13.5px system-ui;border-radius:10px;padding:9px 14px;cursor:pointer;border:1px solid #2a3044;background:#1a1f2d;color:#e9ecf5}
    button.primary{background:linear-gradient(90deg,#9945ff,#14f195);border:0;color:#0b0d14}
    button.danger{background:#ff4d6d;border:0;color:#fff}
    .foot{padding:0 16px 12px;font-size:11px;color:#6f7891}
    .foot a{color:#8f98b0}
    .toast{position:fixed;right:16px;bottom:16px;z-index:2147483647;max-width:360px;display:flex;gap:8px;align-items:flex-start;padding:10px 12px;border-radius:12px;background:#10131c;color:#e9ecf5;border:1px solid #2a3044;box-shadow:0 10px 30px rgba(0,0,0,.4);font:13px/1.4 system-ui,sans-serif}
    .toast.ok{border-color:rgba(20,241,149,.5)}.toast.warn{border-color:rgba(255,184,0,.6)}
    .toast img{width:18px;height:18px;flex:none;margin-top:1px}
    .spin{width:16px;height:16px;border-radius:50%;border:2px solid #2a3044;border-top-color:#14f195;animation:s 0.8s linear infinite;flex:none}
    @keyframes s{to{transform:rotate(360deg)}}`;
  const ICON = "data:image/svg+xml," + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 28 28"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#9945ff"/><stop offset="1" stop-color="#14f195"/></linearGradient></defs><path d="M14 2.5L23.5 6v7c0 6-4 10.5-9.5 12.5C8.5 23.5 4.5 19 4.5 13V6z" fill="url(#g)"/><path d="M9.5 14l3.1 3.2 6.2-6.6" fill="none" stroke="#fff" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/></svg>');
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

  function mount(html) {
    const host = createElement.call(document, "lookalike-guard");
    const root = attachShadow.call(host, {mode: "closed"});
    root.innerHTML = `<style>${CSS}</style>${html}`;
    (document.body || document.documentElement).appendChild(host);
    return {host, root, close: () => host.remove()};
  }
  function toast(html, level, ms) {
    const t = mount(`<div class="toast ${level}"><img src="${ICON}" alt="">${html}</div>`);
    if (ms) setTimeout(t.close, ms);
    return t;
  }
  const money = v => v == null ? "" : v >= 100 ? ` $${Math.round(v).toLocaleString()}` : ` $${v.toFixed(2)}`;

  function verdictCard(results) {
    const rank = {blocked: 3, unverified: 2, warn: 2, choose: 2, ok: 1};
    const worst = results.reduce((a, r) => (rank[r.status] || 2) > (rank[a] || 0) ? r.status : a, "ok");
    const cls = worst === "blocked" ? "blocked" : worst === "ok" ? "ok" : "warn";
    const head = {blocked: "Lookalike: don't sign this", ok: "Lookalike: no known threat", warn: "Lookalike: check before you sign"}[cls];
    let body = "";
    results.forEach((r, k) => {
      if (results.length > 1) body += `<div class="sum"><b>Transaction ${k + 1} of ${results.length}</b></div>`;
      if (r.error) { body += `<div class="row warn"><span class="dot">!</span><b>Couldn't check it</b><p>${esc(r.error)}. Sign only if you trust this site.</p></div>`; return; }
      if (r.summary) body += `<div class="sum">${esc(r.summary)}</div>`;
      if (r.changes && r.changes.length) body += `<div class="chg">${r.changes.map(c => `<span class="${c.amount[0] === "-" ? "out" : "in"}">${esc(c.amount)} ${esc(c.symbol)}${esc(money(c.usd))}</span>`).join("")}</div>`;
      const order = {block: 0, warn: 1, ok: 2};
      body += [...(r.checks || [])].sort((a, b) => order[a.level] - order[b.level]).map(c =>
        `<div class="row ${c.level}"><span class="dot">${{ok: "✓", warn: "!", block: "✕"}[c.level]}</span><b>${esc(c.title)}</b><p>${esc(c.detail)}</p></div>`).join("");
    });
    const btns = cls === "blocked"
      ? `<button class="danger" data-go="0" autofocus>Cancel</button><button data-go="1">Continue anyway</button>`
      : `<button data-go="0">Cancel</button><button class="primary" data-go="1" autofocus>Continue to wallet</button>`;
    return {cls, html: `<div class="wrap"><div class="card ${cls}"><div class="head"><img src="${ICON}" alt="">${head}</div>${body}
      <div class="btns">${btns}</div><div class="foot">Checked as your wallet by <a href="https://lookalike.webuo.it/sign" target="_blank" rel="noopener">Lookalike</a> · <a href="https://www.coingecko.com/en/api" target="_blank" rel="noopener">Powered by CoinGecko API</a></div></div></div>`};
  }

  // -- the guard -------------------------------------------------------------------------------------------------
  const recent = new Map();     // transaction (base64) -> time it was approved: one check, even if two wrappers see it
  async function guardTxs(items) {
    const list = items.filter(i => i.tx && i.tx.length).map(i => ({signer: i.signer, transaction: toB64(i.tx)}));
    const now = Date.now();
    const fresh = list.filter(i => !(recent.has(i.transaction) && now - recent.get(i.transaction) < 20000));
    if (!fresh.length) return;
    const wait = toast(`<span class="spin"></span><span>Lookalike is checking what this would do to your wallet…</span>`, "ok");
    const results = await Promise.all(fresh.map(i => i.signer ? ask("inspect", i) : Promise.resolve({error: "No signing account given"})));
    wait.close();
    if (results.every(r => r.skip)) return;
    const card = verdictCard(results.filter(r => !r.skip));
    if (card.cls === "ok") {
      const r = results.find(r => r.changes) || {};
      const what = (r.changes || []).filter(c => c.amount[0] === "-").map(c => `${c.amount.slice(1)} ${c.symbol}`).join(", ");
      toast(`<span><b>No known threat</b> in Lookalike's checks${what ? ` · leaves your wallet: ${esc(what)}` : ""}.</span>`, "ok", 4500);
      fresh.forEach(i => recent.set(i.transaction, Date.now()));
      return;
    }
    const go = await new Promise(resolve => {
      const m = mount(card.html);
      const done = v => { m.close(); window.removeEventListener("keydown", key, true); resolve(v); };
      // Only real clicks and key presses count: a page can't press "Continue" for the person by script.
      m.root.addEventListener("click", e => {
        const b = e.target.closest("[data-go]");
        if (b && e.isTrusted) done(b.dataset.go === "1");
      });
      const key = e => {
        if (!e.isTrusted) return;
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); done(false); }
        else if (e.key === "Enter") {
          e.preventDefault(); e.stopPropagation();
          const f = m.root.activeElement || m.root.querySelector("[autofocus]");
          done(!!f && f.dataset.go === "1");
        }
      };
      window.addEventListener("keydown", key, true);
      const first = m.root.querySelector("[autofocus]");
      if (first) first.focus();
    });
    if (!go) throw new Error("Lookalike: you cancelled this transaction before signing.");
    fresh.forEach(i => recent.set(i.transaction, Date.now()));
  }

  // -- Wallet Standard ---------------------------------------------------------------------------------------------
  const wrappedWallets = new WeakMap();
  const wrappedFeatures = new WeakMap();
  function wrapFeatures(f) {
    if (!f || typeof f !== "object") return f;
    if (wrappedFeatures.has(f)) return wrappedFeatures.get(f);
    const out = Object.assign({}, f);
    for (const [key, method] of [["solana:signTransaction", "signTransaction"], ["solana:signAndSendTransaction", "signAndSendTransaction"]]) {
      const feat = f[key];
      if (!feat || typeof feat[method] !== "function") continue;
      out[key] = Object.assign({}, feat, {
        [method]: async (...inputs) => {
          await guardTxs(inputs.map(i => ({signer: i && i.account && i.account.address, tx: i && i.transaction})));
          return feat[method].apply(feat, inputs);
        }
      });
    }
    wrappedFeatures.set(f, out);
    return out;
  }
  function wrapWallet(w) {
    if (!w || typeof w !== "object") return w;
    if (wrappedWallets.has(w)) return wrappedWallets.get(w);
    const p = new Proxy(w, {
      get(t, k) {
        const v = Reflect.get(t, k, t);
        if (k === "features") return wrapFeatures(v);
        return typeof v === "function" ? v.bind(t) : v;
      }
    });
    wrappedWallets.set(w, p);
    return p;
  }
  // Wallets and apps find each other with two window events; both pass through here, so every wallet the app
  // receives is the wrapped one, whichever side loads first.
  const dispatch = window.dispatchEvent;
  const wrapApi = api => Object.assign({}, api, {register: (...ws) => api.register(...ws.map(wrapWallet))});
  window.dispatchEvent = function (ev) {
    try {
      if (ev && ev.type === "wallet-standard:register-wallet" && typeof ev.detail === "function") {
        const cb = ev.detail;
        ev = new CustomEvent(ev.type, {detail: api => cb(wrapApi(api))});
      } else if (ev && ev.type === "wallet-standard:app-ready" && ev.detail && typeof ev.detail.register === "function") {
        ev = new CustomEvent(ev.type, {detail: wrapApi(ev.detail)});
      }
    } catch (e) { /* never break the page */ }
    return dispatch.call(this, ev);
  };

  // -- older injected providers -----------------------------------------------------------------------------------
  function serialize(t) {
    if (t instanceof Uint8Array) return t;
    if (t && typeof t.serialize === "function") {
      try { return t.serialize({requireAllSignatures: false, verifySignatures: false}); }   // web3.js Transaction
      catch (e) { return t.serialize(); }                                                    // VersionedTransaction
    }
    return null;
  }
  function wrapProvider(p) {
    if (!p || typeof p !== "object" || p.__lookalike) return;
    for (const m of ["signTransaction", "signAllTransactions", "signAndSendTransaction"]) {
      const orig = p[m];
      if (typeof orig !== "function") continue;
      const wrapped = async function (...args) {
        const txs = m === "signAllTransactions" ? (args[0] || []) : [args[0]];
        const signer = p.publicKey && p.publicKey.toString();
        await guardTxs(txs.map(t => ({signer, tx: serialize(t)})));
        return orig.apply(p, args);
      };
      try { Object.defineProperty(p, m, {value: wrapped, configurable: true, writable: true}); }
      catch (e) { try { p[m] = wrapped; } catch (e2) { /* a frozen provider: Wallet Standard still covers it */ } }
    }
    try { Object.defineProperty(p, "__lookalike", {value: true}); } catch (e) {}
  }
  // "Copy address" buttons (Solscan, wallets' web pages) write to the clipboard without a copy event: tell the
  // extension what was copied, so a twin is caught there too.
  try {
    const cb = navigator.clipboard;
    const write = cb && cb.writeText;
    if (write) cb.writeText = function (text) {
      try { tell("copied", {text: String(text).slice(0, 100)}, "copy"); } catch (e) {}
      return write.call(cb, text);
    };
  } catch (e) {}

  const providers = () => [window.solana, window.phantom && window.phantom.solana, window.solflare, window.backpack];
  let tries = 0;
  const scan = () => { providers().forEach(wrapProvider); if (++tries < 40) setTimeout(scan, 250); };
  scan();
})();
