// The extension's only door to the network: it asks Lookalike's API, and nothing else.
// Settings and the protected wallets live in chrome.storage.local, on this device only.
const DEFAULTS = {
  api: "https://lookalike.webuo.it",
  wallets: [],          // addresses this browser protects (public, never keys)
  names: {},            // wallet -> a label the person chose ("Phantom")
  contacts: {},         // wallet -> saved contacts, from the site
  verified: {},         // address -> name, proved by signature on the site (#39)
  signing: true,        // check signing requests
  addresses: true       // check copied and pasted addresses
};
const MARKS_TTL = 12 * 60 * 60 * 1000;

// The lists the content script marks pages with, kept on this device: every known twin from Lookalike's attack
// tracker, and each protected wallet's contacts with the twins planted next to them. Pages are matched against
// these locally; no address on a page is ever sent anywhere.
async function get(api, path) {
  const r = await fetch(api + path);
  if (!r.ok) throw new Error(`Lookalike answered ${r.status}`);
  return r.json();
}
async function refreshMarks() {
  const s = await settings();
  const map = {};
  try {
    for (const [twin, real] of (await get(s.api, "/api/known-twins")).twins || []) map[twin] = ["known", real || null, null];
  } catch (e) {}
  for (const w of s.wallets) {
    try {
      const m = await get(s.api, `/api/marks/${w}`);
      for (const c of m.contacts || []) if (!map[c]) map[c] = ["contact", null, w];
      for (const [twin, real] of m.twins || []) map[twin] = ["twin", real, w];
    } catch (e) {}
    for (const c of s.contacts[w] || []) if (!map[c] || map[c][0] === "contact") map[c] = ["contact", null, w];
  }
  for (const w of s.wallets) map[w] = ["own", null, w];
  const marks = {at: Date.now(), wallets: s.wallets.join(","), map};
  await chrome.storage.local.set({marks});
  return marks;
}
const GUARD_TTL = 10 * 60 * 1000;
const guardCache = new Map();   // address -> {at, result}

async function settings() {
  return Object.assign({}, DEFAULTS, await chrome.storage.local.get(Object.keys(DEFAULTS)));
}

async function post(api, path, body) {
  const r = await fetch(api + path, {method: "POST", headers: {"content-type": "application/json"}, body: JSON.stringify(body)});
  let d = null;
  try { d = await r.json(); } catch (e) {}
  if (!r.ok) return {error: (d && d.detail) || `Lookalike answered ${r.status}`};
  return d;
}

async function handle(msg, sender) {
  const s = await settings();
  if (msg.kind === "inspect") {
    if (!s.signing) return {skip: true};
    const signer = msg.body.signer;
    return post(s.api, "/api/inspect", {signer, transaction: msg.body.transaction,
                                        saved_contacts: s.contacts[signer] || []});
  }
  if (msg.kind === "guard") {
    if (!s.addresses) return {skip: true};
    const hit = guardCache.get(msg.address);
    if (hit && Date.now() - hit.at < GUARD_TTL) return hit.result;
    const result = await post(s.api, "/api/guard", {address: msg.address, wallets: s.wallets, contacts: s.contacts, names: s.names, verified: s.verified});
    if (!result.error) guardCache.set(msg.address, {at: Date.now(), result});
    return result;
  }
  if (msg.kind === "protect") {          // from lookalike's own site: "Protect this browser"
    // Only the Lookalike site itself (or the popup) may hand over wallets: any other page could otherwise
    // plant addresses of its choosing as "your own".
    const from = sender && sender.tab ? new URL(sender.url).origin : null;
    if (from !== null && from !== new URL(s.api).origin) return {error: "not allowed from this site"};
    const wallets = [...new Set([...(s.wallets || []), ...(msg.wallets || [])])].slice(0, 5);
    const contacts = Object.assign({}, s.contacts, msg.contacts || {});
    const names = Object.assign({}, s.names, msg.names || {});
    const verified = Object.assign({}, s.verified, msg.verified || {});
    await chrome.storage.local.set({wallets, contacts, names, verified});
    guardCache.clear();
    return {ok: true, wallets};
  }
  if (msg.kind === "marks") {            // the content script found the lists missing or stale
    const m = (await chrome.storage.local.get("marks")).marks;
    if (!msg.force && m && Date.now() - m.at < MARKS_TTL && m.wallets === s.wallets.join(",")) return {ok: true};
    await refreshMarks();
    return {ok: true};
  }
  if (msg.kind === "status") {
    return {wallets: s.wallets, names: s.names, signing: s.signing, addresses: s.addresses, api: s.api,
            version: chrome.runtime.getManifest().version};
  }
  return {error: "unknown request"};
}

chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  handle(msg, sender).then(reply, e => reply({error: String(e && e.message || e)}));
  return true;   // answer asynchronously
});

chrome.storage.onChanged.addListener(changes => {
  guardCache.clear();
  if (changes.wallets || changes.contacts) refreshMarks();
});
chrome.runtime.onInstalled.addListener(() => {
  refreshMarks();
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({id: "lookalike-page", title: "Lookalike: check this page", contexts: ["page", "link"]});
    chrome.contextMenus.create({id: "lookalike-selection", title: "Lookalike: check this address", contexts: ["selection"]});
  });
});
chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (!tab || tab.id == null) return;
  if (info.menuItemId === "lookalike-page") chrome.tabs.sendMessage(tab.id, {kind: "checkPage"});
  if (info.menuItemId === "lookalike-selection") chrome.tabs.sendMessage(tab.id, {kind: "checkSelection", text: info.selectionText || ""});
});

// The toolbar button opens Lookalike in the browser's side panel: full height, docked on the right, like a wallet.
// Where there's no side panel (older Chrome, other browsers), the manifest's popup stays.
if (chrome.sidePanel && chrome.sidePanel.setPanelBehavior) {
  chrome.action.setPopup({popup: ""});
  chrome.sidePanel.setPanelBehavior({openPanelOnActionClick: true}).catch(() => chrome.action.setPopup({popup: "popup.html"}));
}
