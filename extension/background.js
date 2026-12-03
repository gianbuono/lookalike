// The extension's only door to the network: it asks Lookalike's API, and nothing else.
// Settings and the protected wallets live in chrome.storage.local, on this device only.
const DEFAULTS = {
  api: "https://lookalike.webuo.it",
  wallets: [],          // addresses this browser protects (public, never keys)
  names: {},            // wallet -> a label the person chose ("Phantom")
  contacts: {},         // wallet -> saved contacts, from the site
  signing: true,        // check signing requests
  addresses: true       // check copied and pasted addresses
};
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
    const result = await post(s.api, "/api/guard", {address: msg.address, wallets: s.wallets, contacts: s.contacts, names: s.names});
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
    await chrome.storage.local.set({wallets, contacts, names});
    guardCache.clear();
    return {ok: true, wallets};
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

chrome.storage.onChanged.addListener(() => guardCache.clear());
