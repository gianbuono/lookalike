# Lookalike (beta) · send crypto without the fear

**A shield for your Solana wallet.** Scammers copy the addresses you pay and slip the copies into your history;
some sites ask your wallet to approve far more than they show. Lookalike checks who you're paying and what you're
approving, before your wallet does: on the website, and on every site with its browser extension. Your keys never
leave your wallet, and everything is free.

**Live: [lookalike.webuo.it](https://lookalike.webuo.it)**. Paste any Solana address to scan it, no connecting.

**Demo video (1 min): [youtu.be/Kt0r8onPJTU](https://youtu.be/Kt0r8onPJTU)**

Built from scratch for the CoinGecko × Superteam **Long Tail** hackathon, Consumer Apps track: the first commit
is from 2 Dec 2026, so everything here was built during the hackathon.

**Read more:** [Pitch deck](docs/lookalike-pitch-deck.pdf) (6 slides) · [Product overview](docs/lookalike-product-overview.pdf)
(14 slides, every tool explained from the user's side).

![A real wallet under attack, scanned with nothing connected: 17 twin addresses and 3 fake tokens, each one explained](docs/img/wallet.png)

---

## The problem: every send feels like it could be the one

Payments on Solana are final and addresses are 44 random characters, so people invent rituals to feel safe: check
the first and last characters, send $10 first, copy the address from their history. Address poisoning exploits
exactly those rituals:

1. You pay someone: an exchange deposit, a friend, a client.
2. Seconds later a bot sends you dust from an address with the **same first and last characters**.
3. Your wallet shortens both to `8SnD…GNKH`. One day you copy the wrong one from your history. You sign it
   yourself, nothing looks wrong, and it can't be undone.

```
Real  8SnDMnwnkKdKNtiL5Tq1Zxaf86Wig9oSNjKkW2cMGNKH   a Gate.io deposit address, paid 7 times
Fake  8SnDSTuTzYmBs69W39iaoGyGVjHjeuRjgegH7BEMGNKH   planted seconds after each payment
```

That pair cost someone **30,749.80 USDT** on 17 Nov 2025, 78 seconds after a $10 "test" to the fake arrived.

## What Lookalike does

Everything is free. What changes is how much of your wallet a feature needs:
**nothing** (paste an address or a link), **a signed message** (proves an address is yours, can't move money), or
**an approved transaction** (Lookalike prepares and checks it, your wallet asks you to approve).

| | What it does | Needs |
|---|---|---|
| **Scan a wallet** | Any address: the twins planted in its history, fake tokens, the portfolio valued with CoinGecko, SOL stuck in empty accounts | Nothing |
| **Alerts and History** | Each time a bot copied a contact or sent a fake token, with when and how; every transaction in plain words (CoinGecko for the money, the Solana node for what was signed: permissions, swaps, apps), spam hidden | Nothing |
| **Check an address** | Against the wallet's real contacts; a program address gets its contract check instead | Nothing |
| **[Check before you sign](https://lookalike.webuo.it/sign)** | Any transaction, Blink or Solana Pay link run as your wallet: what leaves and arrives in dollars, token approvals and ownership changes (even when another program makes them), who can change each program, tokens that are fakes or can't be sold, recipients through the Twin Score | Nothing |
| **[Browser extension](https://lookalike.webuo.it/extension)** | The same checks on every site, before your wallet's own prompt; every address you copy or paste, against all your wallets; "Check this page" on request | Nothing |
| **[Prove it's their wallet](https://lookalike.webuo.it/prove)** | Before paying someone new, send a link: they sign a message, and you know the address is theirs (and whether it matches the one you were given) | Their signed message |
| **[Request a payment](https://lookalike.webuo.it/request)** | A payment link signed by the receiving wallet (proof that the requester holds it), and when you pay, the address is still checked against your own history, so nobody pays a copy; paid from a browser or by Solana Pay QR, marked paid by itself | Your signed message |
| **Send, checked** | The recipient against your history, the token against CoinGecko, the exact transfer simulated as your wallet; offers the real contact in one tap | A transaction |
| **Swap, checked** | Impersonator tokens, creator powers, whether you could sell back, the rate against CoinGecko's price, and a simulation | A transaction |
| **Reclaim SOL, Clean up** | Close empty token accounts; burn fake tokens; list and revoke who can move your tokens | A transaction |
| **Leftovers** | Small real coins (under $20) found by the scan, with what they're worth; one tap to swap each to SOL | Nothing to see; a transaction to swap |
| **Sweep another wallet in** | Bring a second wallet's coins, deposits and SOL into the one you're logged in with, even across apps (MetaMask in, Phantom out). A choice per coin (swap, move, burn, leave) and for the SOL; each row says whether a token can really be sold (a Jupiter quote, not just a pool). Only the other wallet signs, and coins can only go to yours. Ends with a "Sweep complete" card of what landed | A transaction per step, from the other wallet |
| **[Live attacks](https://lookalike.webuo.it/attacks)** | A tracker follows the bots across Solana: every attempt, and whether anyone paid | Nothing |
| **[Case history](https://lookalike.webuo.it/cases)** | Real Solana losses verified transaction by transaction (two from published investigations, and the ones our tracker finds, written up automatically), with where Lookalike would have stopped them | Nothing |

Without a connected wallet, Send and Swap run as a labelled demo: every check and the simulation run, nothing can
be signed. Connected (Wallet Standard extensions such as MetaMask, Phantom, Solflare and Backpack, or phone wallets
through WalletConnect), everything sits on one wallet page (Overview, Alerts, Pay, Contacts, Protect) that stays
connected across reloads; Lookalike builds each transaction and your wallet signs it. Real send, swap and reclaim were
confirmed on mainnet on 2 Dec 2026, and real sweeps on 3 Dec (MetaMask in, Phantom out: a taxed Token-2022 coin
swapped, its held fees harvested, crumbs and a no-market token burned, the SOL moved or kept by choice).

| Check before you sign | The extension, on any page |
|---|---|
| ![An Approve hidden in a transaction, stopped before signing](docs/img/sign.png) | ![The extension's "Check this page" on Solana's explorer: the real 7 Dec 2026 loss, the twin that received 1,800 USDC marked in red](docs/img/extension.png) |

![Three ways to use it, and what needs your wallet](docs/img/offer.png)

## The Twin Score

Every address gets a 0–100 score that it's a planted copy of someone the wallet really pays, always with its
reasons. Five signals, summed on a log-odds scale ([`lookalike/twinscore.py`](lookalike/twinscore.py)):

1. **Shape:** shared first and last characters with a real contact. 4 + 5 characters is 1 in 7 quadrillion by luck.
2. **Timing:** it first appeared seconds after a real payment to the contact it copies.
3. **Behaviour:** it only ever sent dust or bait, never anything of value.
4. **Forgery:** history entries spelled to look like a real token, like a "payment" in "SՕԼ" (Armenian letters)
   the owner never made. Forged entries and fake-mint "USDC" airdrops never count as having dealt with an address.
5. **Network:** the attack graph already knows it, as a twin baiting other wallets or a wallet that funds twins.

```
99 · Twin
  Copies the first 4 and last 4 characters of your contact 3iAq…jbVK (by luck: 1 in 3 trillion)
  Appeared 2 min after a real payment to 3iAq…jbVK
  Only ever sent you dust or bait
```

Blocklists only know addresses someone reported. The score recognises a brand-new twin from its pattern, and the
attack graph grows with every scan.

## How well it works (measured)

This is our own internal evaluation, not an independent audit. [`tools/eval_twinscore.py`](tools/eval_twinscore.py)
scores real wallets against labels the score doesn't use:
**twins** are addresses the attack graph saw baiting 3 or more different wallets; **real contacts** exchanged real
value with the wallet and are unknown to the graph. "Real value" means the wallet sent it SOL above dust or any token,
or it sent the wallet SOL above dust or at least a cent in USDC/USDT. An address that only sent tokens of unknown
worth is left unlabelled. The network signal is switched off, so the graph that made the labels can't leak into the
score.

Run on 2 Dec 2026: 60 attacked wallets, 4,293 transfers, 310 twins, 786 real contacts (51 of them near-matches
sharing 3+ start and end characters with another contact). Old and new engine, same labels:

| Engine | Precision | Recall | False positives | Missed twins |
|---|---|---|---|---|
| twinscore-1 | 99.7% | 97.4% | 1 of 786 (0.13%) | 8 of 310 |
| **twinscore-2** (live) | **99.7%** | **99.4%** | 1 of 786 (0.13%) | 2 of 310 |

Threshold: score ≥ 80 ("Twin"). twinscore-2 stopped counting tiny stablecoin amounts (0.001 USDC, the bait we
caught a twin sending) as real value, and no longer penalises a twin that appears at the very start of the history
read. It also flagged about 50 twins the attack graph hadn't discovered yet.

**Limits.** The twins in the graph were first found by look-alike rules, so this measures how well the score
separates twins that copy a contact from real contacts. A twin that copies no contact isn't in the sample. Each
wallet's latest 100 transfers were read. The sample is attacked wallets found by the tracker, not a random draw
from Solana. The labels were refined once (the definition of real value above), and both engines are shown on the
same labels. The score is a risk score, not a calibrated probability. It was measured on the Twin Score alone; in
the product, a twin-level score overrides the older look-alike rules (since 3 Dec), and twins that bait with a fake
token rather than SOL/USDC/USDT dust were not in the sample.

## Evidence

- **Our data:** one ordinary wallet had 24 of its contacts copied; 11 of the twins arrived about 2 minutes after
  the real payment. Those 24 twins together baited 541 wallets. In a sample of 120 active wallets, 69% carried twins.
- **Live tracker:** by 6 Dec, 291,928 poisoning attempts recorded by 11,408 twins on 34,303 wallets: about 114,000
  since the tracker started on 2 Dec, the rest found in the histories it read. The bait lands a median 119 seconds
  after the real payment.
- **A victim found by the tracker:** on 29 Nov a wallet sent 1,595 USDT to a twin of an address it had paid 19 times
  (up to 15,000 USDT). The twin had planted 0.001 USDT bait about 2 minutes after its real payments since 4 Nov.
  Verified transaction by transaction; Lookalike's detector, on the history as it stood before the loss, flags the
  twin (Twin Score 98). It is written up on [/cases](https://lookalike.webuo.it/cases), automatically: cases the
  tracker finds are published only when every check passes (the victim really paid the real address, or was paid by
  it just before the bait, the twin only
  sent dust, the victim's wallet signed the payment, the detector flags it), badged "Caught live" when the loss
  happened after the tracker started, "Found" when it uncovered an earlier one. It did catch an attacker funding a twin and
  planting bait in one transaction (the twin co-signed it), which is how we learned to check signers before calling
  anything a payment. A twin watch also reads the busiest twins straight from a Solana node.
- **Caught live, 7 Dec:** the real address 2b6Er…PCH3 sent a fresh wallet 1 SOL; 71 seconds later a twin copying its
  first 4 and last 3 characters sent it dust; ten minutes on, the wallet sent 1,800 USDC and 0.9996 SOL ($1,863) to the
  twin, most likely meaning to pay back. The tracker verified both payments and wrote them up as one case. Lookalike's
  recipient check flags the twin (Twin Score 97) before the first one.
- **Two smaller payments, not written up:** by 6 Dec the tracker had also verified 6.76 USDT and 0.032 SOL ($1.88),
  both sent to twins on 29 Nov. /attacks counts all three ($1,607); neither of these became a case, because neither
  payer had paid the real address before, so there's no proof they were fooled by a copy.
- **A wrong twin, cleared:** on 6 Dec the twin watch showed a "twin" holding ~$98M and transacting every few seconds:
  an exchange-scale wallet, recorded the wrong way round on 3 Dec. A twin holding 5,000+ SOL or 1M+ USDC/USDT is now
  cleared automatically (never one with a theft on record).
- **Corrected in the open:** on 3 Dec the live page briefly claimed 35 victims and $55,060 lost. We checked every
  payment on chain: the tracker had flipped twin and real for two pairs (a poisoner's 0.001 USDT bait counted as
  value). We fixed the rule, the graph healed itself, and the page went back to 0 the same morning
  ([#45](https://github.com/gianbuono/lookalike/issues/45)).
- **Verified losses:** 30,749.80 USDT (17 Nov 2025) and 1,176.73 SOL, about $163,180 (3 Dec 2025), first reported by
  [Bitquery](https://bitquery.io/investigations/address-poisoning-solana) and re-checked by us on a Solana node.
  [`tests/test_cases.py`](tests/test_cases.py) runs Lookalike's detector on each victim's history as it stood
  before the money left: both fakes are flagged.
- **Scale:** Bitquery counts about 4.5M Solana wallets targeted by look-alike addresses, Oct 2025 – Oct 2026.
  On Ethereum and BNB Chain, Tsuchiya et al. ([USENIX Security 2025](https://www.usenix.org/conference/usenixsecurity25/presentation/tsuchiya))
  measured 270M attempts and at least $83.8M lost.

## How the CoinGecko API is used

CoinGecko is the data core. All calls are server-side with the key in `.env`; the key never reaches the browser.

| Endpoint | Used for |
|---|---|
| `/onchain/networks/solana/wallets/{wallet}/transfers` | The contact graph: who a wallet really pays, the dust, the timing. Also how the attack tracker walks from targets to twins and back |
| `/onchain/wallets/{wallet}/balances` | The portfolio, with prices, 24 h change and pool liquidity |
| `/onchain/networks/solana/tokens/{mint}/info` | CoinGecko listing, GeckoTerminal safety score, mint and freeze authority |
| `/coins/{id}` and `/search` | The real mint of a listed coin, to catch impersonators that copy its name |
| `/onchain/simple/networks/solana/token_price/{mints}` | The fair rate for swap checks; every balance change in Check before you sign in dollars; valuing losses and clean-ups |
| `/onchain/networks/solana/tokens/{mint}/pools` | Whether a token you'd receive has a real market: pools, liquidity, 24 h volume (Check before you sign) |
| `/onchain/networks/solana/trending_pools`, `/pools/{pool}/trades` | Fresh active wallets for the attack tracker |

The twins the tracker finds through these endpoints also feed the browser extension's known-twins list, so a copy
caught on one wallet is flagged for everyone. Calls are paced (0.5 s apart), cached in the database, and capped by a
daily budget; the tracker stops well before the budget so visitors come first. "Powered by CoinGecko API" is shown on
every view built on their data, in the extension too. Every score, label and verdict is Lookalike's own, and
CoinGecko's safety score is shown as theirs.

## How Solana is used

- **Simulation as the wallet** (`simulateTransaction`, signature checks off) before anything is signed: sends,
  swaps, reclaim, clean-up and revoke all show what really happens first.
- **Transactions** built server-side as versioned transactions with compute-budget priority fees, a fresh blockhash
  at signing time, and rebroadcast until confirmed: SPL and Token-2022 transfers, account closing, burning, revoking.
- **Swaps** through Jupiter, checked against CoinGecko's price and the token's on-chain powers.
- **Signer checks** on the attack tracker: a "payment" the twin itself co-signed is the attacker, not a victim.
- **Check before you sign:** Blinks (Solana Actions) and Solana Pay requests resolved to their transaction, then
  simulated with every writable account compared before and after; address lookup tables resolved; durable nonces
  spotted.
- **Contract check:** the BPF upgradeable loader's ProgramData read for the upgrade authority (single key, or one that
  only signs through a program) and the deploy slot; Anchor IDL accounts; OtterSec verified builds.
- **History in plain words:** `getSignaturesForAddress` and batched `getTransaction` (jsonParsed, versioned), each
  transaction cached for good, five per page.
- **Token-2022:** transfer fees held in an account are harvested to the mint (the permissionless
  `HarvestWithheldTokensToMint`) before it's closed, so taxed coins can be reclaimed, cleaned up and swept.
- **Sweep:** one transaction per step, each prepared from the chain at `confirmed` and simulated; the last moves all
  the SOL minus the exact fee, so the other wallet ends at zero. Phantom adds its Lighthouse checks and a few hundred
  lamports of fee as it signs, which would overdraw an exact amount: the page compares what the wallet signed with
  what it was given, and keeps 0.001 SOL of room when the wallet changed it.
- **Signed messages:** ed25519 signatures checked server-side for "Prove it's your wallet" and payment requests.
- **Solana Pay references** on payment requests and Lookalike's own transfers, so a payment is found on chain.
- **Twin watch:** `getSignaturesForAddress` and `getTransaction` on the busiest twins, with a cursor per twin.
- **Wallets:** Wallet Standard (`signTransaction`, `signMessage`; MetaMask, Phantom, Solflare, Backpack), older
  injected providers, and Reown AppKit with WalletConnect for phone wallets.

## Run it

Everything runs in Docker.

```bash
cp .env.example .env          # add your COINGECKO_API_KEY (and a WalletConnect project ID to connect phones)
docker compose up --build web # http://localhost:8000
docker compose run --rm dev pytest -q
```

No Solana key is needed: the app uses the public Solana node out of the box. For speed under load you can add a
dedicated node (any Solana RPC URL, e.g. a Helius free key) as `SOLANA_RPC_URL`. It serves what people ask for, up
to `SOLANA_RPC_DAILY` calls a day (20,000 by default), and the app falls back to the public node if it is busy, out of
credits or refuses the key. The twin watch always stays on the public node. Like the CoinGecko key, it stays on the
server: the page and the extension only talk to Lookalike's API.

The attack tracker spends CoinGecko calls, so it's off unless you start the app with `ATTACK_TRACKER=1`. State
lives in a SQLite file (`data/lookalike.db`, or `LOOKALIKE_DB`).

## Code map

| Path | |
|---|---|
| `lookalike/detect.py`, `check.py` | Contacts from history, look-alike groups, verdicts |
| `lookalike/twinscore.py` | The Twin Score |
| `lookalike/tokens.py`, `portfolio.py` | Fake and impersonator tokens, the valued portfolio |
| `lookalike/send.py`, `swap.py`, `jupiter.py`, `solana_tx.py` | Checked sends and swaps, transactions, simulation |
| `lookalike/cleanup.py`, `delegates.py` | Burn fake tokens, close accounts, revoke delegates, and who holds each permission |
| `lookalike/sweep.py` | Leftovers and the sweep: the plan per coin, the account and SOL steps |
| `lookalike/history.py` | History in plain words |
| `lookalike/signcheck.py`, `contract.py` | Check before you sign: links resolved, simulation diff, instructions, the contract check |
| `lookalike/guard.py`, `extension/` | The browser extension and the address check it asks for |
| `lookalike/prove.py`, `payreq.py` | Prove it's your wallet; payment requests with a verified address |
| `lookalike/watch.py` | The twin watch on the Solana node |
| `lookalike/attacks.py`, `autocases.py` | The live attack tracker and its graph; cases it finds, written up |
| `lookalike/db.py`, `coingecko.py`, `limits.py` | Database and caches, CoinGecko client, rate limits and budget |
| `lookalike/api.py`, `web/` | The HTTP API and the single-page app |
| `tests/`, `tools/e2e/` | 221 tests, including the real wallet and both verified cases; end to end in Chromium: the extension, proving a wallet, payment requests, the security checkup, reconnecting, leftovers, the sweep (two wallet apps, an account switch), and a phone pass of 42 screens |

## Safety

Read-only by default: a scan needs only a public address. Lookalike never asks for keys or seed phrases, and it
never signs. It builds a transaction, shows what the simulation says, and your wallet asks you to sign. It asks a
wallet to sign a message only to prove an address (a plain-text message that says it can't move money). Clean-up only
ever burns tokens Lookalike rates as fake. A sweep moves and burns only what you choose, sends coins only to the wallet
you're logged in with, and never burns a listed coin with a value (only fakes, unlisted tokens worth under $1, and
coins worth under a cent). Nothing that still sells is burned by default: Clean up and the sweep ask Jupiter first,
and a token you got in a swap is never rated bait. Send refuses a token account, a mint or a program as the
destination (anything sent there is lost for good). Rate limits are set by what a request costs (transactions have
their own, so a payment is never refused halfway), with a daily cap per visitor on the reads that spend the shared
CoinGecko key; links a stranger chose are fetched with a total deadline, no compressed answers and a few at a time;
request bodies are capped; pages can't be framed by another site.

**Reviewed before the freeze.** On 3 Dec, four independent reviews (security, every transaction Lookalike builds,
the front end, and every claim against the code) found 4 high-severity security issues, 3 in the money paths and 1
critical in detection. All are fixed with tests, and tracked in the open with the rest
([#57](https://github.com/gianbuono/lookalike/issues/57)).

## The browser extension

Install from [lookalike.webuo.it/extension](https://lookalike.webuo.it/extension) (download, then *Load unpacked* in
`chrome://extensions`). It ships as a zip for timing: Chrome Web Store reviews take days, and the store submission is in
progress. A page-level script wraps every Solana wallet a site can see (Wallet Standard wallets as they
register, and the older `window.solana` providers) and asks Lookalike before the wallet's own prompt; a content script
checks copied and pasted addresses, and on request ("Check this page") marks twins and contacts on the page, matched
on the device against lists the extension keeps; a background worker is the only part that talks to the API. The
page-level script and the content script talk through a private bridge set up before any page script runs, never
through window messages, so a page can't read a check or answer it with a fake verdict. The overlay lives in a
closed shadow root created with methods captured before the site's scripts run, and only real clicks and key presses
count, so a page can't press "Continue" for you.

Limits, said plainly: a guard that lives in the page can in principle be bypassed by a site written specifically to
defeat it (the only complete fix is inside the wallet); it protects against being tricked, not against a site that
targets Lookalike itself. Wallets that freeze their provider objects are still covered through Wallet Standard.
Some apps strip every wrapper off the wallet before signing on purpose, to stop extensions that add their own fees:
Jupiter (jup.ag) does, and warns "Fee Extension Detected". Lookalike doesn't try to slip past that, so on Jupiter the
signing check doesn't run (copy, paste and "Check this page" still do); Raydium and other Wallet Standard apps are
checked as usual.

What the signing checks (on `/sign` and in the extension) don't cover: permissions that live inside one app's own
accounts (a lending app's internal rules), staking and nonce-account authorities, messages a site asks you to sign
(only transactions are checked), and anything after you sign. Every token account of yours a transaction can
change is compared; if that's more than 40, it warns that it can't vouch for it instead of passing. In
Send and Swap, Lookalike blocks a flagged transaction unless you override it on purpose; in the extension and on
`/sign` it warns and you decide. A green result means no known threat in the checks performed, never "safe".

## Roadmap

Tracked on GitHub in the pinned Roadmap issue. Next: the extension on the Chrome Web Store (submission in progress),
alerts the moment a twin lands, then the shield everywhere people send: a public check API for wallets, exchanges and
AI agents, a dApp plugin, and a real-or-copy badge we'd like to propose to CoinGecko.
