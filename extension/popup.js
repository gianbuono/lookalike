const $ = id => document.getElementById(id);
// The same page serves the toolbar popup (fallback) and the side panel: the popup keeps its fixed width.
try { if (chrome.extension.getViews({type: "popup"}).includes(window)) document.documentElement.classList.add("popup"); } catch (e) {}
const short = a => `${a.slice(0, 4)}…${a.slice(-4)}`;
const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

async function load() {
  const s = await chrome.storage.local.get({wallets: [], names: {}, signing: true, addresses: true});
  $("ver").textContent = "v" + chrome.runtime.getManifest().version;
  const on = s.signing && s.addresses ? "Signing and address checks on" : s.signing ? "Signing checks on" :
    s.addresses ? "Address checks on" : "";
  $("status").className = "status" + (on ? "" : " off");
  $("status").lastChild.textContent = on ? on +
    (s.wallets.length ? ` · ${s.wallets.length} wallet${s.wallets.length > 1 ? "s" : ""} protected` : "") : "Checks are switched off";
  $("signing").checked = s.signing;
  $("addresses").checked = s.addresses;
  $("wallets").innerHTML = s.wallets.length ? s.wallets.map(w => `<div class="w"><code title="${esc(w)}">${esc(short(w))}</code>
      <input data-name="${esc(w)}" value="${esc(s.names[w] || "")}" placeholder="name it" maxlength="24">
      <button data-del="${esc(w)}">Remove</button></div>`).join("")
    : `<p class="muted">None yet. Signing checks still work for any wallet; copy and paste checks compare with these wallets' contacts.</p>`;
}

$("add").addEventListener("click", async () => {
  const a = lookalikeIsAddress($("new").value);
  $("err").textContent = "";
  if (!a) { $("err").textContent = "That isn't a Solana address."; return; }
  const s = await chrome.storage.local.get({wallets: []});
  if (s.wallets.length >= 5) { $("err").textContent = "Up to 5 wallets."; return; }
  await chrome.storage.local.set({wallets: [...new Set([...s.wallets, a])]});
  $("new").value = "";
  load();
});

// "Check this page": its own handler, set once (it used to be nested inside "Add", so it did nothing until a
// wallet was added, and each add stacked another copy).
$("page").addEventListener("click", async () => {
  $("page-res").textContent = "Checking…";
  const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
  let r = null;
  try { r = await chrome.tabs.sendMessage(tab.id, {kind: "checkPage"}); } catch (e) {}
  if (!r) { $("page-res").textContent = "This page can't be checked (browser pages and the extension store are off limits). Reload it if you just installed Lookalike."; return; }
  const parts = [];
  if (r.twins) parts.push(`${r.twins} twin${r.twins > 1 ? "s" : ""} (red)`);
  if (r.contacts) parts.push(`${r.contacts} of your contacts`);
  if (r.own) parts.push(`${r.own} of your wallets`);
  $("page-res").textContent = parts.length ? `Marked: ${parts.join(", ")}.` :
    (r.lists ? "Nothing on this page matches a known twin or your contacts." : "Add a wallet above first, so there's something to match against.");
});

$("wallets").addEventListener("click", async e => {
  const w = e.target.dataset && e.target.dataset.del;
  if (!w) return;
  const s = await chrome.storage.local.get({wallets: [], names: {}, contacts: {}});
  delete s.names[w]; delete s.contacts[w];
  await chrome.storage.local.set({wallets: s.wallets.filter(x => x !== w), names: s.names, contacts: s.contacts});
  load();
});

$("wallets").addEventListener("change", async e => {
  const w = e.target.dataset && e.target.dataset.name;
  if (!w) return;
  const s = await chrome.storage.local.get({names: {}});
  s.names[w] = e.target.value.trim();
  await chrome.storage.local.set({names: s.names});
});

for (const k of ["signing", "addresses"]) {
  $(k).addEventListener("change", () => chrome.storage.local.set({[k]: $(k).checked}));
}

$("go").addEventListener("click", async () => {
  const a = lookalikeIsAddress($("probe").value);
  if (!a) { $("res").innerHTML = `<div class="res warn">That isn't a Solana address.</div>`; return; }
  $("res").innerHTML = `<div class="res">Checking…</div>`;
  const r = await chrome.runtime.sendMessage({kind: "guard", address: a});
  if (!r || r.error) { $("res").innerHTML = `<div class="res warn">${esc((r && r.error) || "No answer")}</div>`; return; }
  if (r.skip) { $("res").innerHTML = `<div class="res">Address checks are switched off above.</div>`; return; }
  $("res").innerHTML = `<div class="res ${esc(r.level)}"><b>${esc(r.label)}</b><br>${esc(r.detail)}</div>`;
});

const PAGE_HINT = $("page-res").textContent;
// The side panel stays open: keep it current when settings change (e.g. "Protect this browser" on the site), and
// drop a page result when the person moves to another tab.
chrome.storage.onChanged.addListener((c, area) => {
  if (area === "local" && (c.wallets || c.names || c.signing || c.addresses) && !document.activeElement.matches("input[data-name]")) load();
});
if (chrome.tabs && chrome.tabs.onActivated) chrome.tabs.onActivated.addListener(() => {
  $("page-res").textContent = PAGE_HINT;
});
load();
