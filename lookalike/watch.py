"""Twin watch (#37): catch a payment that lands on a planted twin, from the Solana node directly.

A payment always lands ON a twin, and the attack graph knows hundreds of them. So instead of re-reading wallets
through CoinGecko, the watcher asks a Solana node what changed on each twin:

  - new transactions since the last one seen (a cursor per twin), busiest twins first (the ones that baited the
    most wallets, which is where copies of exchange deposit addresses sit)
  - once per twin, its full past history, so a payment made before we knew the twin is found too

Each transaction is parsed from its balance changes. Value arriving from a wallet the twin baited is a payment
candidate; if the twin itself signed it, it's the attacker funding its twin (a funder), never a victim. Dust going
out to new wallets is recorded as attempts, so the stream keeps growing without CoinGecko calls.
"""
import logging
import threading
import time

from .attacks import REPEAT_PAYER, too_big, too_big_why

log = logging.getLogger("lookalike.watch")

NATIVE = "11111111111111111111111111111111"
WSOL = "So11111111111111111111111111111111111111112"
STABLES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT"}
STABLE_MINTS = ["EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"]   # usdc, usdt
SOL_DUST = 0.0001
BACKFILL_MAX = 1000          # signatures read per twin in its one-time history search


def parse_tx(tx, twin):
    """{"sig", "at", "signers", "in": [(payer, mint, symbol, amount)], "out": [(to, mint, symbol, amount)]} for the
    value moving into and out of `twin` in one parsed transaction. SOL by account balance, tokens by owner."""
    msg, meta = tx["transaction"]["message"], tx["meta"]
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in msg["accountKeys"]]
    signers = [k["pubkey"] for k in msg["accountKeys"] if isinstance(k, dict) and k.get("signer")]
    fee_payer = keys[0]
    res = {"sig": tx["transaction"]["signatures"][0], "at": tx.get("blockTime"), "signers": signers, "in": [], "out": []}
    if meta.get("err"):
        return res
    # SOL: who lost and who gained, the fee taken back out of the fee payer's loss
    delta = {k: (meta["postBalances"][i] - meta["preBalances"][i]) / 1e9 for i, k in enumerate(keys)}
    if fee_payer in delta:
        delta[fee_payer] += meta.get("fee", 0) / 1e9
    if delta.get(twin, 0) > 0:
        payers = [k for k, d in delta.items() if d < 0 and k != twin]
        if payers:
            res["in"].append((min(payers, key=lambda k: delta[k]), NATIVE, "SOL", delta[twin]))
    elif delta.get(twin, 0) < 0:
        for k, d in delta.items():
            if d > 0 and k != twin:
                res["out"].append((k, NATIVE, "SOL", d))
    # tokens: changes per (owner, mint)
    tok = {}
    for side, sign in (("preTokenBalances", -1), ("postTokenBalances", 1)):
        for b in meta.get(side) or []:
            key = (b.get("owner"), b["mint"])
            tok[key] = tok.get(key, 0.0) + sign * float(b["uiTokenAmount"].get("uiAmount") or 0)
    for (owner, mint), d in tok.items():
        if owner == twin and d > 0:
            payers = [o for (o, m), x in tok.items() if m == mint and x < 0 and o != twin]
            if payers:
                res["in"].append((payers[0], mint, STABLES.get(mint, "token"), d))
        elif owner == twin and d < 0:
            for (o, m), x in tok.items():
                if m == mint and x > 0 and o != twin:
                    res["out"].append((o, mint, STABLES.get(mint, "token"), x))
    return res


def is_dust(mint, amount):
    return (mint == NATIVE and amount <= SOL_DUST) or (mint in STABLES and amount < 0.01)


class Watcher:
    """Walks the known twins with the Solana node. `rpc(method, params)` is the node; `price(mint)` a USD price
    (CoinGecko, cached) used only when a payment is found."""

    def __init__(self, tracker, rpc, price, rps=2.0):
        self.t, self._rpc, self.price, self.gap = tracker, rpc, price, 1.0 / rps
        self._last = 0.0
        db = tracker.db
        for col, ddl in (("last_sig", "TEXT"), ("backfilled", "INTEGER DEFAULT 0"), ("watch_bal", "TEXT")):
            try:
                db.run(f"ALTER TABLE twins ADD COLUMN {col} {ddl}")
            except Exception:
                pass                     # already there

    def rpc(self, method, params):
        """The node, paced: the app's own sends and simulations need the same node, so the watcher stays gentle."""
        for attempt in range(4):
            wait = self._last + self.gap - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                return self._rpc(method, params)
            except Exception as e:
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)

    def queue(self):
        """Twins with a recorded payment first (their whole history double-checks it), then the busiest: the more
        wallets a twin baited, the likelier one of them pays it."""
        return self.t.db.all("SELECT t.address, t.last_sig, t.backfilled, t.imitates, t.watch_bal, COUNT(tt.target) n FROM twins t "
                             "LEFT JOIN twin_targets tt ON tt.twin=t.address GROUP BY t.address "
                             "ORDER BY t.paid DESC, n DESC")

    # -- only check for payments: one read per twin, the full history only when money moved ---------------
    MOVED_STABLE = 1.0          # USDC/USDT in or out: far beyond what a twin spends on bait (0.001 a wallet)
    MOVED_SOL = 0.05            # SOL in or out: far beyond its fees and dust

    def balances(self, address):
        """{"sol", "usdc", "usdt"} for a twin in ONE node request (the wallet and its two stablecoin accounts)."""
        from solders.pubkey import Pubkey
        from .solana_tx import ata
        owner = Pubkey.from_string(address)
        keys = [address] + [str(ata(owner, Pubkey.from_string(m))) for m in STABLE_MINTS]
        vals = (self.rpc("getMultipleAccounts", [keys, {"encoding": "jsonParsed"}]) or {}).get("value") or [None] * 3
        out = {"sol": (vals[0] or {}).get("lamports", 0) / 1e9}
        for name, acc in zip(("usdc", "usdt"), vals[1:]):
            info = (((acc or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
            out[name] = float((info.get("tokenAmount") or {}).get("uiAmount") or 0)
        return out

    def moved(self, before, now):
        """Did money move (in, or out after coming in) since the last visit, beyond bait and fees?"""
        if before is None:
            return False                # first visit: just the baseline
        return (abs(now["usdc"] - before["usdc"]) >= self.MOVED_STABLE or abs(now["usdt"] - before["usdt"]) >= self.MOVED_STABLE
                or abs(now["sol"] - before["sol"]) >= self.MOVED_SOL)

    def check(self, twin):
        """One balance read; the twin's recent transactions are read only when money moved. Returns payments found."""
        import json
        now = self.balances(twin["address"])
        before = json.loads(twin["watch_bal"]) if twin["watch_bal"] else None
        self.t.db.run("UPDATE twins SET watch_bal=? WHERE address=?", (json.dumps(now), twin["address"]))
        found = []
        if self.moved(before, now):
            log.warning("twin watch: money moved on %s (%s -> %s), reading it", twin["address"][:6], before, now)
            found = self.read(twin)
        # A balance no twin keeps, on two visits, and nothing stolen found on it: an exchange or service wallet
        # recorded the wrong way round. Read first, so a twin holding a fresh theft keeps its payment and stays.
        if (too_big(before) and too_big(now) and not found
                and not self.t.db.value("SELECT COUNT(*) FROM payments WHERE twin=?", (twin["address"],))):
            self.t.clear_twin(twin["address"], too_big_why(now))
        return found

    def read(self, twin):
        """Read what's new on one twin (and, once, its whole past). Returns the payments found."""
        sigs, cursor = [], twin["last_sig"]
        params = {"limit": 100}
        if cursor and twin["backfilled"]:
            params["until"] = cursor
        page = self.rpc("getSignaturesForAddress", [twin["address"], params]) or []
        sigs += page
        if not twin["backfilled"]:
            while len(page) == 100 and len(sigs) < BACKFILL_MAX:
                page = self.rpc("getSignaturesForAddress", [twin["address"], {"limit": 100, "before": page[-1]["signature"]}]) or []
                sigs += page
        found, cands = [], []
        targets = self.t.targets_of(twin["address"])
        funders = self.t.funders()
        for s in reversed(sigs):                         # oldest first
            if s.get("err"):
                continue
            tx = self.rpc("getTransaction", [s["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}])
            if not tx:
                continue
            p = parse_tx(tx, twin["address"])
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p["at"] or 0))
            for to, mint, sym, amt in p["out"]:
                if is_dust(mint, amt) or mint not in (NATIVE, *STABLES):
                    self.t.db.run("INSERT OR IGNORE INTO twin_targets (twin, target) VALUES (?, ?)", (twin["address"], to))
                    self.t._attempt({"tx_hash": p["sig"], "block_timestamp": at, "symbol": sym, "amount": f"{amt:g}"},
                                    twin["address"], twin["imitates"], to, None)
                    targets.add(to)
            for payer, mint, sym, amt in p["in"]:
                if payer not in targets or payer in funders or is_dust(mint, amt):
                    continue
                cand = {"at": at, "victim": payer, "fake": twin["address"], "imitates": twin["imitates"],
                        "token": mint, "symbol": sym, "amount": f"{amt:.9g}", "tx": p["sig"], "seen": at}
                if twin["address"] in p["signers"]:
                    self.t.record_funder(cand)           # the twin signed its own "payment": the attacker
                    funders.add(payer)
                    continue
                cands.append((cand, mint, amt))
        customer = self.t.repeat_payer(twin["address"], [c for c, _, _ in cands])
        if customer:                                     # someone keeps paying it: it's the real address
            self.t.clear_twin(twin["address"], f"{customer} paid it {REPEAT_PAYER}+ times (twin watch): "
                                               f"a customer, so this is the real address")
            return []
        for cand, mint, amt in cands:
            usd = None
            try:
                px = self.price(WSOL if mint == NATIVE else mint)
                usd = round(amt * px, 2) if px is not None else None
            except Exception:
                pass
            rec = self.t.record_payment(cand, usd)
            if rec:
                found.append(rec)
                log.warning("PAID (twin watch): %s sent %s %s ($%s) to twin %s (tx %s)", cand["victim"], cand["amount"],
                            cand["symbol"], usd, twin["address"], cand["tx"])
        newest = sigs[0]["signature"] if sigs else cursor
        self.t.db.run("UPDATE twins SET last_sig=?, backfilled=1 WHERE address=?", (newest, twin["address"]))
        return found

    def round(self, limit=None):
        """One pass over the twins, busiest first. Returns (twins checked, payments found). With thousands of twins a
        pass takes hours, so progress is recorded as it goes (every 20 twins), not only when a pass ends."""
        n, found = 0, []
        todo = self.queue()[:limit]
        started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        def status(done):
            self.t.db.meta_set("watch_last_round", {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                     "round_started": started, "twins": n, "of": len(todo),
                                                     "payments": len(found), "done": done})
        for twin in todo:
            try:
                found += self.check(twin)
            except Exception as e:
                log.info("twin watch: %s skipped (%s)", twin["address"][:6], type(e).__name__)
            n += 1
            if n % 20 == 0:
                status(False)
        status(True)
        return n, found

    def start(self):
        def loop():
            time.sleep(30)
            while True:
                try:
                    self.round()
                except Exception as e:
                    log.warning("twin watch round failed: %s", e)
                time.sleep(60)
        th = threading.Thread(target=loop, name="twin-watch", daemon=True)
        th.start()
        return th
