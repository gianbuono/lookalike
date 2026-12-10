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
  // The private bridge the page-level guard made at document_start (see inject.js): taken before any page script
  // runs, so only the guard and this script hold it. Window messages are never used: a page can read and answer them.
  let bridge = document.querySelector("lookalike-bridge");
  if (bridge) bridge.remove();                          // the guard made it first: take it off the page
  else {
    bridge = document.createElement("lookalike-bridge");
    (document.documentElement || document).appendChild(bridge);
    setTimeout(() => bridge.remove(), 0);
  }
  {
    bridge.addEventListener("lookalike:toExt", async e => {
      let d; try { d = JSON.parse(e.detail); } catch (_) { return; }
      if (d.kind === "inspect") {
        const result = await send({kind: "inspect", body: {signer: String(d.body.signer || ""), transaction: String(d.body.transaction || "")}});
        bridge.dispatchEvent(new CustomEvent("lookalike:toPage", {detail: JSON.stringify({id: d.id, result})}));
      } else if (d.kind === "copied") {
        checkCopied(String(d.body && d.body.text || ""));
      }
    });
  }

  // -- the badge and the warning -------------------------------------------------------------------------------------
  const CSS = `
    :host{all:initial}
    .badge{position:fixed;z-index:2147483646;display:inline-flex;gap:6px;align-items:center;max-width:min(420px,90vw);padding:4px 9px;border-radius:999px;font:600 12px/1.3 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;box-shadow:0 4px 14px rgba(0,0,0,.25);cursor:default}
    .badge.ok{background:#0f2a20;color:#4ef0b0;border:1px solid rgba(20,241,149,.5)}
    .badge.info{background:#1a1f2d;color:#c3cae0;border:1px solid #2a3044}
    .badge.warn{background:#2c2208;color:#ffc94d;border:1px solid rgba(255,184,0,.6)}
    .badge.block{background:#3a0f1a;color:#ff8aa0;border:1px solid #ff4d6d}
    .badge i{font-style:normal;font-weight:800}
    .badge button{all:unset;cursor:pointer;margin-left:2px;padding:0 4px;border-radius:999px;font:700 13px/1 system-ui,sans-serif;opacity:.7}
    .badge button:hover,.badge button:focus-visible{opacity:1;background:rgba(255,255,255,.12)}
    .warnbox{position:fixed;right:16px;bottom:16px;z-index:2147483647;width:min(380px,calc(100vw - 32px));padding:12px 14px;border-radius:14px;background:#10131c;color:#e9ecf5;border:1px solid #ff4d6d;box-shadow:0 14px 40px rgba(0,0,0,.45);font:13px/1.45 system-ui,sans-serif}
    .warnbox.warn{border-color:#ffb800}
    .warnbox.ok{border-color:rgba(20,241,149,.6)} .warnbox.ok b{color:#4ef0b0}
    .warnbox.info{border-color:#2a3044} .warnbox.info b{color:#e9ecf5}
    .warnbox b{display:block;font-size:14px;margin-bottom:3px;color:#ff8aa0}
    .warnbox.warn b{color:#ffc94d}
    .warnbox p{margin:0;color:#aab2c8}
    .warnbox ul{margin:6px 0 0;padding:0;list-style:none}
    .warnbox li{margin:3px 0;font:12px ui-monospace,Menlo,monospace;color:#ffb3c1}
    .warnbox li span{font-family:system-ui,sans-serif;color:#8f98b0}
    .warnbox button + button{margin-left:6px}
    .warnbox button.go{background:#ff4d6d;border:0;color:#fff}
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

  let lastBox = null;
  function warnBox(r, what, extra) {
    if (lastBox) lastBox.remove();          // one warning at a time: the newest
    const m = mount(`<div class="warnbox ${r.level}"><b>Lookalike: ${esc(r.label)}</b><p>${esc(what)} ${esc(r.detail)}</p>${(extra && extra.html) || ""}${extra && extra.action ? `<button type="button" class="go">${esc(extra.action)}</button>` : ""}<button type="button" class="ok">Got it</button></div>`);
    lastBox = m.host;
    m.root.querySelector("button.ok").addEventListener("click", () => m.host.remove());
    if (extra && extra.action) m.root.querySelector("button.go").addEventListener("click", extra.fn);
    setTimeout(() => m.host.remove(), extra ? 60000 : 20000);
  }

  let badge = null;
  function showBadge(el, r) {
    if (badge) badge.remove();
    const m = mount(`<span class="badge ${r.level}" title="${esc(r.detail)}"><i>${MARK[r.level] || "?"}</i>${esc(r.label)} · Lookalike<button type="button" aria-label="Dismiss" title="Dismiss">×</button></span>`);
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
    m.root.querySelector("button").addEventListener("click", () => { m.host.remove(); off(); el.removeEventListener("input", watch); });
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

  // -- "Check this page": twins in red, your contacts with a small green tick --------------------------------------------
  // Only on request. Matched on this device against lists the extension keeps (known twins from the attack tracker,
  // and each protected wallet's contacts and their twins): no address on the page is sent anywhere.
  const ADDR = /(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])/g;
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEXTAREA", "INPUT", "SELECT", "CODE-EDITOR", "LOOKALIKE-MARK", "LOOKALIKE-BADGE", "LOOKALIKE-GUARD"]);
  const MARK_CSS = `:host{all:initial;display:inline}
    span{display:inline-flex;align-items:center;gap:3px;margin:0 3px;padding:0 6px;border-radius:999px;font:700 11px/1.6 system-ui,sans-serif;vertical-align:middle;white-space:nowrap;cursor:help}
    .twin{background:#ff4d6d;color:#fff}
    .contact{padding:0 4px;background:rgba(20,241,149,.16);color:#0e9f66;border:1px solid rgba(20,241,149,.5)}
    .own{padding:0 4px;background:rgba(153,69,255,.14);color:#7d4dff;border:1px solid rgba(153,69,255,.45)}`;
  let MAP = null, NAMES = {};
  const marked = new WeakSet();
  const shortA = a => `${a.slice(0, 4)}…${a.slice(-4)}`;
  // How to write a twin so it can't be confused with the address it copies (they share the start and end)
  const apart = (a, b) => { let p = 0; while (b && p < Math.min(a.length, b.length) && a[p] === b[p]) p++;
                            return `${a.slice(0, Math.max(4, p + 2))}…${a.slice(-4)}`; };
  // Highlight the address itself too: explorers truncate addresses in narrow cells that clip anything placed next
  // to them, but a highlight drawn inside the element is always visible.
  const HL = {twin: ["inset 0 0 0 2px #ff4d6d", "rgba(255,77,109,.2)"], contact: ["inset 0 -2px 0 rgba(20,241,149,.8)", ""],
              own: ["inset 0 -2px 0 rgba(153,69,255,.8)", ""]};
  const FOUND = [];                         // [element, address, kind] of each address marked, for the warning box
  function highlight(el, kind, addr) {
    const [shadow, bg] = HL[kind] || HL.contact;
    el.style.setProperty("box-shadow", shadow, "important");
    if (bg) el.style.setProperty("background-color", bg, "important");
    el.style.setProperty("border-radius", "4px", "important");
    FOUND.push([el, addr, kind]);
  }

  function markEl(hit, addr) {
    const [kind, real, wallet] = hit;
    const host = document.createElement("lookalike-mark");
    const root = host.attachShadow({mode: "closed"});
    const wname = wallet ? (NAMES[wallet] || `wallet ${shortA(wallet)}`) : "";
    let cls, text, title;
    if (kind === "twin" || kind === "known") {
      cls = "twin"; text = "✕ twin";                // what it copies: in the tooltip and the warning box
      title = kind === "twin"
        ? `Lookalike: this address copies ${shortA(real)}, a contact of your ${wname}. It was planted in your history. Don't copy it.`
        : `Lookalike: a known twin, caught by Lookalike's attack tracker planting bait${real ? " as a copy of " + shortA(real) : ""}. Don't send to it.`;
    } else if (kind === "own") {
      cls = "own"; text = "✓ yours"; title = `Lookalike: your ${wname}.`;
    } else {
      cls = "contact"; text = "✓"; title = `Lookalike: a contact of your ${wname}.`;
    }
    root.innerHTML = `<style>${MARK_CSS}</style><span class="${cls}" title="${esc(title)}">${esc(text)}</span>`;
    host.dataset.kind = cls;
    return host;
  }

  function markPage(root) {
    if (!MAP || !root) return;
    let budget = 4000;
    // Links: explorers show short addresses but link the full one (/account/<address>).
    for (const a of (root.querySelectorAll ? root.querySelectorAll("a[href]") : [])) {
      if (marked.has(a) || --budget < 0) continue;
      const m = (a.getAttribute("href") || "").match(ADDR);
      const addr = m && m.find(x => MAP[x]);
      if (!addr) continue;
      marked.add(a);
      const mk = markEl(MAP[addr], addr);
      a.before(mk);                         // before the address: a truncating cell cuts off what comes after it
      highlight(a, mk.dataset.kind, addr);
    }
    // Text: full addresses written out on the page.
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: n => (n.parentElement && !SKIP.has(n.parentElement.tagName) && !n.parentElement.closest("a,lookalike-mark")
                        && n.nodeValue.length >= 32) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT
    });
    let n;
    while ((n = walker.nextNode()) && --budget > 0) {
      if (marked.has(n)) continue;
      const addr = (n.nodeValue.match(ADDR) || []).find(x => MAP[x]);
      if (!addr) continue;
      marked.add(n);
      const mk = markEl(MAP[addr], addr);
      n.parentNode.insertBefore(mk, n);
      if (n.parentElement.textContent.length < 120) highlight(n.parentElement, mk.dataset.kind, addr);
    }
  }

  // Only when the person asks (the extension's menu or the right-click menu): never on its own.
  async function checkPage() {
    let st = await chrome.storage.local.get({marks: null, names: {}, wallets: []});
    if (!st.marks || Date.now() - st.marks.at > 12 * 3600 * 1000 || st.marks.wallets !== st.wallets.join(",")) {
      await send({kind: "marks"});
      st = await chrome.storage.local.get({marks: null, names: {}});
    }
    MAP = (st.marks && st.marks.map) || {}; NAMES = st.names || {};
    markPage(document.body);
    follow();
    const count = k => document.querySelectorAll(`lookalike-mark[data-kind="${k}"]`).length;
    const r = {twins: count("twin"), contacts: count("contact"), own: count("own"), lists: Object.keys(MAP).length};
    if (r.twins) {
      // Which ones: each twin once, written past the characters it shares with the address it copies
      const seen = new Map();
      for (const [, a, k] of FOUND) if (k === "twin") seen.set(a, (seen.get(a) || 0) + 1);
      const items = [...seen].slice(0, 4).map(([a, n]) => { const real = MAP[a][1];
        return `<li>${esc(apart(a, real))}<span>${real ? " · copies " + esc(apart(real, a)) : ""}${n > 1 ? ` · ${n} places` : ""}</span></li>`; });
      if (seen.size > 4) items.push(`<li><span>and ${seen.size - 4} more</span></li>`);
      warnBox({level: "block", label: `${seen.size} twin address${seen.size > 1 ? "es" : ""} on this page`,
               detail: "Highlighted in red. Don't copy them: use your real contacts."}, "",
              {html: `<ul>${items.join("")}</ul>`, action: "Show me", fn: showNext});
    }
    if (r.twins) showNext();
    return r;
  }
  // Scroll to the next twin and make it blink, so it's seen even on a long page
  let nextAt = 0;
  function showNext() {
    const twins = FOUND.filter(([el, , k]) => k === "twin" && el.isConnected);
    if (!twins.length) return;
    const [el] = twins[nextAt++ % twins.length];
    el.scrollIntoView({behavior: "smooth", block: "center"});
    try { el.animate([{outline: "3px solid #ff4d6d", outlineOffset: "4px"}, {outline: "3px solid transparent", outlineOffset: "0px"}],
                     {duration: 700, iterations: 3}); } catch (e) {}
  }
  // Explorers load rows as you scroll or page through: keep marking new ones for a few minutes after a check
  let follower = null;
  function follow() {
    if (follower) return;
    let t = null;
    follower = new MutationObserver(() => { clearTimeout(t); t = setTimeout(() => markPage(document.body), 400); });
    follower.observe(document.body, {childList: true, subtree: true});
    setTimeout(() => { follower.disconnect(); follower = null; }, 3 * 60 * 1000);
  }
  chrome.runtime.onMessage.addListener((msg, sender, reply) => {
    if (msg.kind === "checkPage") { checkPage().then(reply); return true; }
    if (msg.kind === "checkSelection") {
      const addr = lookalikeIsAddress(msg.text);
      if (!addr) { warnBox({level: "warn", label: "That isn't a Solana address", detail: ""}, ""); return; }
      send({kind: "guard", address: addr}).then(r => { if (r && !r.error && !r.skip) warnBox(r, ""); });
    }
  });

  // -- Lookalike's own site: "Protect this browser" ----------------------------------------------------------------------
  const SITES = ["https://lookalike.webuo.it", "http://localhost:8000", "http://127.0.0.1:8000"];
  if (SITES.includes(location.origin)) {
    document.documentElement.dataset.lookalikeExtension = chrome.runtime.getManifest().version;
    window.addEventListener("message", async e => {
      const d = e.data;
      if (e.source !== window || e.origin !== location.origin || !d || d.ch !== "lookalike-site" || d.type !== "protect") return;
      const r = await send({kind: "protect", wallets: d.wallets || [], contacts: d.contacts || {}, names: d.names || {}, verified: d.verified || {}});
      window.postMessage({ch: "lookalike-site", type: "protected", result: r}, location.origin);
    });
  }
})();
