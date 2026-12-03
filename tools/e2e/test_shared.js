// Address detection (#19): only text that decodes to a real 32-byte Solana address counts.
//   docker run --rm -v "$PWD:/w:ro" -w /w node:20-alpine node tools/e2e/test_shared.js
const assert = require("assert");
const { lookalikeIsAddress, lookalikeDecodedLength } = require("../../extension/shared.js");

const cases = [
  ["11111111111111111111111111111111", true, "the System program (all ones)"],
  ["EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", true, "USDC mint"],
  ["  8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS\n", true, "a wallet, with spaces around"],
  ["1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", false, "a Bitcoin address (25 bytes)"],
  ["5njTA5sJ1RzVFGZWbXTkHoYfgMPS5JmdrNLmzcqAxaBjRL1vJz8VdMB7r3Xmv4ZLWUjsS3wP7tYH7dCqyALXfYkh", false, "a transaction signature"],
  ["0xdAC17F958D2ee523a2206206994597C13D831ec7", false, "an Ethereum address"],
  ["hello world", false, "words"],
  ["EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1O", false, "a typo with O (not base58)"],
];
for (const [text, ok, what] of cases) {
  assert.strictEqual(!!lookalikeIsAddress(text), ok, `${what}: expected ${ok}, decoded ${lookalikeDecodedLength(text.trim())} bytes`);
}
console.log(`address detection: ${cases.length} cases pass`);
