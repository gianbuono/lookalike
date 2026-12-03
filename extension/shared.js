// Shared by the content script and the popup: what counts as a Solana address.
// A real address is base58 that decodes to exactly 32 bytes, so Bitcoin addresses (25 bytes), transaction
// signatures (64 bytes) and ordinary words don't trigger anything.
const LOOKALIKE_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";

function lookalikeDecodedLength(s) {
  if (!/^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(s)) return -1;
  const bytes = [];
  for (const ch of s) {
    let carry = LOOKALIKE_B58.indexOf(ch);
    for (let j = 0; j < bytes.length; j++) {
      carry += bytes[j] * 58;
      bytes[j] = carry & 0xff;
      carry >>= 8;
    }
    while (carry > 0) { bytes.push(carry & 0xff); carry >>= 8; }
  }
  for (const ch of s) { if (ch === "1") bytes.push(0); else break; }
  return bytes.length;
}

function lookalikeIsAddress(text) {
  const s = (text || "").trim();
  return lookalikeDecodedLength(s) === 32 ? s : null;
}

if (typeof module !== "undefined") module.exports = { lookalikeIsAddress, lookalikeDecodedLength };
