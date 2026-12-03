// The extension's eyes on the page (isolated from the site's own scripts):
//   - relays the page-level guard's signing checks to the background worker
//   - checks every Solana address you copy or paste, anywhere, against all the wallets this browser protects
//   - on Lookalike's own site, receives "Protect this browser" (your public wallet addresses and saved contacts)
// It sends Lookalike only the address you copied or pasted, or the transaction you're asked to sign, and only then.
(() => {
  const CH = "lookalike-ext";
  const send = msg => new Promise(resolve => {
    try { chrome.runtime.sendMessage(msg, r => resolve(chrome.runtime.lastError ? {error: chrome.runtime.lastError.message} : r)); }
    catch (e) { resolve({error: String(e)}); }
  });

  // -- relay for the page-level guard ------------------------------------------------------------------------------
  window.addEventListener("message", async e => {
    const d = e.data;
    if (e.source !== window || !d || d.ch !== CH || d.dir !== "toExt") return;
    if (d.kind === "inspect") {
      const result = await send({kind: "inspect", body: {signer: String(d.body.signer || ""), transaction: String(d.body.transaction || "")}});
      window.postMessage({ch: CH, dir: "toPage", id: d.id, result}, "*");
    } else if (d.kind === "copied") {
      checkCopied(String(d.body && d.body.text || ""));
    }
  });

  // -- the badge and the warning -------------------------------------------------------------------------------------
  const CSS = `
    :host{all:initial}
    .badge{position:fixed;z-index:2147483646;display:inline-flex;gap:6px;align-items:center;max-width:min(420px,90vw);padding:4px 9px;border-radius:999px;font:600 12px/1.3 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;box-shadow:0 4px 14px rgba(0,0,0,.25);cursor:default}
    .badge.ok{background:#0f2a20;color:#4ef0b0;border:1px solid rgba(20,241,149,.5)}
    .badge.info{background:#1a1f2d;color:#c3cae0;border:1px solid #2a3044}
    .badge.warn{background:#2c2208;color:#ffc94d;border:1px solid rgba(255,184,0,.6)}
    .badge.block{background:#3a0f1a;color:#ff8aa0;border:1px solid #ff4d6d}
    .badge i{font-style:normal;font-weight:800}
    .warnbox{position:fixed;right:16px;bottom:16px;z-index:2147483647;width:min(380px,calc(100vw - 32px));padding:12px 14px;border-radius:14px;background:#10131c;color:#e9ecf5;border:1px solid #ff4d6d;box-shadow:0 14px 40px rgba(0,0,0,.45);font:13px/1.45 system-ui,sans-serif}
    .warnbox.warn{border-color:#ffb800}
    .warnbox b{display:block;font-size:14px;margin-bottom:3px;color:#ff8aa0}
    .warnbox.warn b{color:#ffc94d}
    .warnbox p{margin:0;color:#aab2c8}
    .warnbox button{margin-top:8px;font:600 12.5px system-ui;border-radius:9px;padding:6px 11px;border:1px solid #2a3044;background:#1a1f2d;color:#e9ecf5;cursor:pointer}`;
  function mount(html) {
    const host = document.createElement("lookalike-badge");
    const root = host.attachShadow({mode: "closed"});
    root.innerHTML = `<style>${CSS}</style>${html}`;
    (document.body || document.documentElement).appendChild(host);
    return {host, root};
  }
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const MARK = {ok: "✓", info: "?", warn: "!", block: "✕"};

  function warnBox(r, what) {
    const m = mount(`<div class="warnbox ${r.level}"><b>Lookalike: ${esc(r.label)}</b><p>${esc(what)} ${esc(r.detail)}</p><button type="button">Got it</button></div>`);
    m.root.querySelector("button").addEventListener("click", () => m.host.remove());
    setTimeout(() => m.host.remove(), 20000);
  }

  let badge = null;
  function showBadge(el, r) {
    if (badge) badge.remove();
    const m = mount(`<span class="badge ${r.level}" title="${esc(r.detail)}"><i>${MARK[r.level] || "?"}</i>${esc(r.label)} · Lookalike</span>`);
    badge = m.host;
    const place = () => {
      const b = el.getBoundingClientRect(), s = m.root.querySelector(".badge");
      s.style.left = `${Math.max(8, b.left)}px`;
      s.style.top = `${Math.min(window.innerHeight - 30, b.bottom + 6)}px`;
    };
    place();
    const off = () => { window.removeEventListener("scroll", place, true); window.removeEventListener("resize", place); };
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    const watch = () => {
      const v = el.value != null ? el.value : el.textContent;
      if (!v || !v.includes(r.address)) { m.host.remove(); off(); el.removeEventListener("input", watch); }
    };
    el.addEventListener("input", watch);
  }

  // -- paste: badge on the field, and a warning at risk ----------------------------------------------------------------
  document.addEventListener("paste", e => {
    const addr = lookalikeIsAddress(e.clipboardData && e.clipboardData.getData("text"));
    if (!addr) return;
    const el = e.target && e.target.closest ? e.target.closest("input,textarea,[contenteditable='true'],[contenteditable='']") || e.target : e.target;
    send({kind: "guard", address: addr}).then(r => {
      if (!r || r.skip || r.error) return;
      if (el && el.getBoundingClientRect) showBadge(el, r);
      if (r.level === "block" || r.level === "warn") warnBox(r, "You just pasted it.");
    });
  }, true);

  // -- copy: warn as soon as a twin is copied, before it's pasted anywhere ---------------------------------------------
  function selectedText() {
    const a = document.activeElement;
    if (a && (a.tagName === "INPUT" || a.tagName === "TEXTAREA") && a.selectionStart != null) {
      return a.value.substring(a.selectionStart, a.selectionEnd);
    }
    return String(window.getSelection ? window.getSelection() : "");
  }
  function checkCopied(text) {
    const addr = lookalikeIsAddress(text);
    if (!addr) return;
    send({kind: "guard", address: addr}).then(r => {
      if (r && !r.skip && !r.error && (r.level === "block" || r.level === "warn")) warnBox(r, "You just copied it.");
    });
  }
  document.addEventListener("copy", () => checkCopied(selectedText()), true);

  // -- Lookalike's own site: "Protect this browser" ----------------------------------------------------------------------
  const SITES = ["https://lookalike.webuo.it", "http://localhost:8000", "http://127.0.0.1:8000"];
  if (SITES.includes(location.origin)) {
    document.documentElement.dataset.lookalikeExtension = chrome.runtime.getManifest().version;
    window.addEventListener("message", async e => {
      const d = e.data;
      if (e.source !== window || e.origin !== location.origin || !d || d.ch !== "lookalike-site" || d.type !== "protect") return;
      const r = await send({kind: "protect", wallets: d.wallets || [], contacts: d.contacts || {}, names: d.names || {}});
      window.postMessage({ch: "lookalike-site", type: "protected", result: r}, location.origin);
    });
  }
})();
