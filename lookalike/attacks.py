"""Live attacks: follow address-poisoning operations across Solana and catch the moment one works.

A planted fake exists to send dust to people. Its own history lists everyone it targeted, and if one of
them later sends it real value, that is a phished payment. So the tracker walks the attack network:

    target wallet --(its history: look-alike groups)--> fakes
    fake          --(its history)--> every wallet it dusted (more targets) + any payment back from them

Every attempt it sees goes into a stream; every payment back is a PAID victim, valued at CoinGecko prices,
once the Solana node confirms the fake didn't co-sign it (then the payer is the attacker's own funder).
It runs as one background thread at a fixed, gentle pace (one CoinGecko call per tick) and stops spending
well before the app's daily CoinGecko budget is reached, so visitors always come first.

Everything is stored in the database (lookalike/db.py). `Tracker` holds the graph logic and takes CoinGecko's
transfer rows, so it can be tested without the network; `Runner` adds fetching, pacing and the signer check.
"""
import json
import logging
import os
import pathlib
import random
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal

from .detect import DUST_STABLE, NATIVE_SOL, STABLES, find_lookalikes, transfers_from_coingecko

log = logging.getLogger("lookalike.attacks")

DUST_SOL = Decimal("0.0001")
NET = "/onchain/networks/solana"
WSOL = "So11111111111111111111111111111111111111112"
MAX_ATTEMPTS = 500_000         # kept in the stream (oldest dropped past this)
MAX_QUEUE = 3_000
TARGETS_PER_FAKE = 4           # dusted wallets queued from each fake: spreads the walk across attackers
REVISIT_S = 6 * 3600           # re-read a fake for new victims and payments
MIN_PAID_USD = 1.0             # below this a "payment" is noise (a dust reply, bait shuffled between attacker wallets)
REPEAT_PAYER = 3               # a wallet that paid the same "twin" this often is its customer: the twin is the real one
BIG_SOL = 5_000                # a "twin" holding this much SOL, or this much USDC+USDT, is an exchange or service
BIG_STABLE = 1_000_000         # wallet: bots keep their twins near empty and drain whatever lands on them


def too_big(bal):
    """A balance no twin keeps (the twin watch's {"sol", "usdc", "usdt"}): the pair was read the wrong way round."""
    return bool(bal) and (bal.get("sol", 0) >= BIG_SOL or bal.get("usdc", 0) + bal.get("usdt", 0) >= BIG_STABLE)


def too_big_why(bal):
    return (f"holds {bal['sol']:,.0f} SOL and {bal['usdc'] + bal['usdt']:,.0f} USDC/USDT: an exchange or service "
            "wallet, so this is the real address")
SEEDS = [                      # where the walk starts: two real wallets under attack (the site's examples)
    "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS",
    "D1XkpG4C34xGrtwiEDL6evUBVRwy8U2PwmjV73Dp2vyt",
]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_native(token):
    return token in NATIVE_SOL


def _dust(r):
    amt = Decimal(r.get("amount") or "0")
    if amt <= 0:
        return True
    if r["token_address"] in STABLES:
        return amt < DUST_STABLE
    return r["token_address"] in NATIVE_SOL and amt <= DUST_SOL


class Tracker:
    """The attack graph in the database, and how CoinGecko's transfer rows grow it."""

    def __init__(self, db):
        self.db = db
        if self.db.meta_get("started") is None:
            self.db.meta_set("started", _now())

    # -- reading the graph --------------------------------------------------------------------------------
    def twin(self, address):
        return self.db.one("SELECT * FROM twins WHERE address=?", (address,))

    def targets_of(self, twin):
        return {r["target"] for r in self.db.all("SELECT target FROM twin_targets WHERE twin=?", (twin,))}

    def funders(self):
        return {r["address"] for r in self.db.all("SELECT address FROM funders")}

    def payments(self):
        return self.db.all("SELECT * FROM payments ORDER BY at DESC")

    def pending(self):
        return [json.loads(r["body"]) for r in self.db.all("SELECT body FROM pending")]

    def queue_len(self, kind):
        return self.db.value("SELECT COUNT(*) FROM queue WHERE kind=?", (kind,))

    def count(self, table):
        return self.db.value(f"SELECT COUNT(*) FROM {table}")      # table names are ours, never user input

    def graph_counts(self):
        """twin -> wallets it baited, for the Twin Score's network signal."""
        rows = self.db.all("SELECT t.address a, COUNT(tt.target) n FROM twins t "
                           "LEFT JOIN twin_targets tt ON tt.twin=t.address GROUP BY t.address")
        return {r["a"]: r["n"] for r in rows}

    # -- ingesting what CoinGecko returned ---------------------------------------------------------------
    def ingest_target(self, wallet, rows):
        """A target's history: find look-alike groups, record their dust as attempts, queue new fakes.
        Returns the payment candidates (the target sent real value to a fake), for the runner to verify."""
        transfers = transfers_from_coingecko(wallet, rows)
        found = {}
        for f in find_lookalikes(transfers):
            if f.verdict != "fake":
                continue
            for c in f.fakes:
                found[c.address] = (f.original.address, f.delays_s.get(c.address))
        candidates = []
        cleared = self.cleared()
        with self.db.tx():
            self.db.run("INSERT OR IGNORE INTO targets_done (address, at) VALUES (?, ?)", (wallet, _now()))
            for fake, (real, delay) in found.items():
                if fake in cleared:
                    continue
                self._know_fake(fake, real)
                self.db.run("INSERT OR IGNORE INTO twin_targets (twin, target) VALUES (?, ?)", (fake, wallet))
                for r in rows:
                    if r["from_address"] == fake and r["to_address"] == wallet:
                        self._attempt(r, fake, real, wallet, delay)
                    elif r["from_address"] == wallet and r["to_address"] == fake and not _dust(r):
                        candidates.append(self._candidate(r, fake, real, wallet))
        return candidates

    def ingest_fake(self, fake, rows):
        """A fake's own history: everyone it dusted (attempts, more targets) and anything they paid it."""
        if fake in self.cleared():
            return []
        with self.db.tx():
            info = self.twin(fake) or self._know_fake(fake, None)
            newest = max([info.get("newest") or ""] + [r["block_timestamp"] for r in rows])
            self.db.run("UPDATE twins SET read_at=?, newest=? WHERE address=?", (time.time(), newest or None, fake))
            known = self.targets_of(fake)
            funders = self.funders()
            dusted = set(known)
            for r in rows:
                # What a fake sends is bait: dust SOL or a token. Real SOL leaving it is the attacker moving
                # money (a sweep, or funding the next fake), not an attempt on someone.
                if r["from_address"] == fake and r["to_address"] != fake and (_dust(r) or not _is_native(r["token_address"])):
                    dusted.add(r["to_address"])
                    self._attempt(r, fake, info.get("imitates"), r["to_address"], None)
            candidates = [self._candidate(r, fake, info.get("imitates"), r["from_address"]) for r in rows
                          if r["to_address"] == fake and r["from_address"] in dusted and not _dust(r)
                          and r["from_address"] not in funders]
            customer = self.repeat_payer(fake, candidates)
            new = [t for t in dusted if t not in known]
            self.db.many("INSERT OR IGNORE INTO twin_targets (twin, target) VALUES (?, ?)", [(fake, t) for t in new])
            random.shuffle(new)
            for t in new[:TARGETS_PER_FAKE]:
                self._enqueue("target", t)
        if customer:
            self.clear_twin(fake, f"{customer} paid it {REPEAT_PAYER}+ times: a customer, so this is the real address")
            return []
        return candidates

    # -- telling a twin from the address it copies ---------------------------------------------------------
    def cleared(self):
        """Addresses once taken for twins that turned out to be the real ones. Never learned again."""
        return set(self.db.meta_get("cleared", {}) or {})

    def repeat_payer(self, twin, cands):
        """A wallet that keeps paying the same address is its customer, not someone tricked once. If one did
        (counting payments already recorded, each transaction once), the "twin" is the real address and the one
        it "copies" is the twin."""
        paid = {r["tx"]: r["victim"] for r in self.db.all("SELECT tx, victim FROM payments WHERE twin=?", (twin,))}
        paid.update({c["tx"]: c["victim"] for c in cands})
        n = {}
        for v in paid.values():
            n[v] = n.get(v, 0) + 1
        return next((v for v, k in n.items() if k >= REPEAT_PAYER), None)

    def clear_twin(self, address, why):
        """Take back a wrong twin: drop it and everything learned through it (attempts, targets, payments), and
        learn the address it supposedly copied as the twin instead, since one of the two is the bot's."""
        info = self.twin(address) or {}
        other = info.get("imitates")
        with self.db.tx():
            for table, col in (("payments", "twin"), ("attempts", "twin"), ("twin_targets", "twin"),
                               ("twins", "address"), ("queue", "address")):
                self.db.run(f"DELETE FROM {table} WHERE {col}=?", (address,))     # names are ours
            cleared = self.db.meta_get("cleared", {}) or {}
            cleared[address] = {"at": _now(), "why": why, "copied": other}
            self.db.meta_set("cleared", cleared)
        log.warning("twin cleared: %s (%s)", address, why)
        if other and other not in cleared:
            self._know_fake(other, address)

    def heal(self):
        """Re-check what's recorded against the current rules (run at startup). Returns what changed."""
        small = self.db.all("SELECT tx, twin FROM payments WHERE usd IS NOT NULL AND usd < ?", (MIN_PAID_USD,))
        with self.db.tx():
            for p in small:
                self.db.run("DELETE FROM payments WHERE tx=?", (p["tx"],))
            self.db.run("UPDATE twins SET paid=EXISTS(SELECT 1 FROM payments p WHERE p.twin=twins.address)")
        wrong = [r["twin"] for r in self.db.all("SELECT twin FROM payments GROUP BY twin, victim HAVING COUNT(*) >= ?",
                                                 (REPEAT_PAYER,))]
        for t in dict.fromkeys(wrong):
            self.clear_twin(t, f"a wallet paid it {REPEAT_PAYER}+ times: a customer, so this is the real address")
        big = []
        try:                            # the balance the twin watch last saw (its column may not exist yet)
            rows = self.db.all("SELECT address, watch_bal FROM twins WHERE watch_bal IS NOT NULL AND paid=0")
        except Exception:
            rows = []
        for r in rows:
            bal = json.loads(r["watch_bal"])
            if too_big(bal):
                big.append(r["address"])
                self.clear_twin(r["address"], too_big_why(bal))
        return {"small_payments": len(small), "cleared": len(set(wrong)) + len(big)}

    def record_payment(self, cand, usd):
        """A verified candidate becomes a PAID victim when it carried real value."""
        if usd is not None and usd < MIN_PAID_USD:
            return None
        if usd is None and not _is_native(cand["token"]):
            return None              # an unpriced token sent back is not a loss we can stand behind
        cand = dict(cand, usd=usd, verified=True)
        with self.db.tx():
            self.db.run("INSERT OR REPLACE INTO payments (tx, at, victim, twin, imitates, token, symbol, amount, "
                        "usd, verified, seen) VALUES (?,?,?,?,?,?,?,?,?,1,?)",
                        (cand["tx"], cand["at"], cand["victim"], cand["fake"], cand["imitates"], cand["token"],
                         cand["symbol"], cand["amount"], usd, cand["seen"]))
            self.db.run("UPDATE twins SET paid=1 WHERE address=?", (cand["fake"],))
        return cand

    def record_funder(self, cand):
        """The fake co-signed this "payment": whoever paid it holds a key of the same operation. That is the
        attacker funding its twin, not a victim. Keep it as a funder (the attack graph) and drop any payment."""
        with self.db.tx():
            self.db.run("INSERT OR REPLACE INTO funders (address, twin, tx, at) VALUES (?,?,?,?)",
                        (cand["victim"], cand["fake"], cand["tx"], cand["at"]))
            self.db.run("DELETE FROM payments WHERE tx=?", (cand["tx"],))
            self.db.run("UPDATE twins SET paid=EXISTS(SELECT 1 FROM payments WHERE twin=?) WHERE address=?",
                        (cand["fake"], cand["fake"]))

    def add_pending(self, cand):
        self.db.run("INSERT OR REPLACE INTO pending (tx, body) VALUES (?, ?)", (cand["tx"], json.dumps(cand)))

    def take_pending(self):
        with self.db.tx():
            out = self.pending()
            self.db.run("DELETE FROM pending")
        return out

    def next_job(self, prefer_fake):
        """Pop the next queued fake or target (fakes first when asked)."""
        order = ("fake", "target") if prefer_fake else ("target", "fake")
        with self.db.tx():
            for kind in order:
                r = self.db.one("SELECT address FROM queue WHERE kind=? ORDER BY added LIMIT 1", (kind,))
                if r:
                    self.db.run("DELETE FROM queue WHERE kind=? AND address=?", (kind, r["address"]))
                    return kind, r["address"]
        return None, None

    def due_revisit(self):
        r = self.db.one("SELECT address, newest FROM twins WHERE read_at IS NOT NULL AND read_at < ? "
                        "ORDER BY read_at LIMIT 1", (time.time() - REVISIT_S,))
        return (r["address"], r["newest"]) if r else (None, None)

    def add_targets(self, wallets):
        for w in wallets:
            self._enqueue("target", w)

    # -- internals ----------------------------------------------------------------------------------------
    def _enqueue(self, kind, address):
        if kind == "target" and self.db.value("SELECT 1 FROM targets_done WHERE address=?", (address,)):
            return
        if self.queue_len(kind) >= MAX_QUEUE:
            return
        self.db.run("INSERT OR IGNORE INTO queue (kind, address, added) VALUES (?, ?, ?)", (kind, address, time.time()))

    def _know_fake(self, fake, real):
        info = self.twin(fake)
        if info is None:
            self.db.run("INSERT INTO twins (address, imitates, found) VALUES (?, ?, ?)", (fake, real, _now()))
            self._enqueue("fake", fake)
            return self.twin(fake)
        if real and not info["imitates"]:
            self.db.run("UPDATE twins SET imitates=? WHERE address=?", (real, fake))
            info["imitates"] = real
        return info

    def _attempt(self, r, fake, real, target, delay):
        self.db.run("INSERT OR IGNORE INTO attempts (tx, target, twin, imitates, at, symbol, amount, delay_s, seen) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    (r["tx_hash"], target, fake, real, r["block_timestamp"], r.get("symbol") or "?", r.get("amount"),
                     delay, _now()))

    @staticmethod
    def _candidate(r, fake, real, victim):
        return {"at": r["block_timestamp"], "victim": victim, "fake": fake, "imitates": real,
                "token": r["token_address"], "symbol": r.get("symbol") or "?", "amount": r.get("amount"),
                "tx": r["tx_hash"], "seen": _now()}

    def prune(self):
        n = self.count("attempts")
        if n > MAX_ATTEMPTS:
            self.db.run("DELETE FROM attempts WHERE rowid IN (SELECT rowid FROM attempts ORDER BY at LIMIT ?)",
                        (n - MAX_ATTEMPTS,))

    # -- the page's view ----------------------------------------------------------------------------------
    def snapshot(self, limit=120):
        db = self.db
        # A funder the fake "dusted" is the attacker's own wallet, not a target.
        live = "FROM attempts WHERE target NOT IN (SELECT address FROM funders)"
        day_ago = datetime.fromtimestamp(time.time() - 86400, timezone.utc).isoformat()
        stream = db.all(f"SELECT tx, target, twin AS fake, imitates, at, symbol, amount, delay_s, seen, "
                        f"EXISTS(SELECT 1 FROM payments p WHERE p.victim=attempts.target AND p.twin=attempts.twin) AS paid "
                        f"{live} ORDER BY at DESC LIMIT ?", (limit,))
        for a in stream:
            a["paid"] = bool(a["paid"])
        n_delays = db.value(f"SELECT COUNT(*) {live} AND delay_s >= 0")
        median = db.value(f"SELECT delay_s {live} AND delay_s >= 0 ORDER BY delay_s LIMIT 1 OFFSET ?",
                          (n_delays // 2,)) if n_delays else None
        pays = [dict(p, fake=p["twin"], verified=bool(p["verified"])) for p in self.payments()]
        return {
            "stats": {
                "attempts": db.value(f"SELECT COUNT(*) {live}"),
                "attempts_24h": db.value(f"SELECT COUNT(*) {live} AND at >= ?", (day_ago,)),
                # The tracker also finds older attempts when it reads a target's history: count apart those that
                # happened since it started, so "since 2 Dec" means since 2 Dec.
                "attempts_since_start": db.value(f"SELECT COUNT(*) {live} AND at >= ?",
                                                 ((db.meta_get("started") or "2026-12-02")[:10],)),
                "targets": db.value(f"SELECT COUNT(DISTINCT target) {live}"),
                "fakes": self.count("twins"),
                "victims": len({p["victim"] for p in pays}),
                "lost_usd": round(sum(p["usd"] or 0 for p in pays), 2),
                "median_delay_s": median,
                "wallets_read": self.count("targets_done"),
                "fakes_read": db.value("SELECT COUNT(*) FROM twins WHERE read_at IS NOT NULL"),
                "funders": self.count("funders"),
            },
            "stream": stream,
            "payments": pays[:50],
            "tracker": {"started": db.meta_get("started"), "last_tick": db.meta_get("last_tick"),
                        "calls": db.meta_get("calls", 0),
                        "queue": {"fakes": self.queue_len("fake"), "targets": self.queue_len("target")},
                        "last_error": db.meta_get("last_error"), "watch": db.meta_get("watch_last_round")},
        }

    # -- one-time import of the old JSON state ------------------------------------------------------------
    def import_json(self, path):
        """Bring a pre-database attacks.json into the database, once (only into an empty graph)."""
        p = pathlib.Path(path)
        if not p.exists() or self.count("twins"):
            return False
        d = json.loads(p.read_text())
        with self.db.tx():
            for f, i in d.get("fakes", {}).items():
                self.db.run("INSERT OR IGNORE INTO twins (address, imitates, found, read_at, newest, paid) "
                            "VALUES (?,?,?,?,?,?)", (f, i.get("imitates"), i.get("found"), i.get("read_at"),
                                                     i.get("newest"), int(bool(i.get("paid")))))
                self.db.many("INSERT OR IGNORE INTO twin_targets (twin, target) VALUES (?, ?)",
                             [(f, t) for t in i.get("targets", [])])
            for a in d.get("attempts", {}).values():
                self.db.run("INSERT OR IGNORE INTO attempts (tx, target, twin, imitates, at, symbol, amount, delay_s, "
                            "seen) VALUES (?,?,?,?,?,?,?,?,?)", (a["tx"], a["target"], a["fake"], a.get("imitates"),
                                                                 a["at"], a.get("symbol"), a.get("amount"),
                                                                 a.get("delay_s"), a.get("seen")))
            self.db.many("INSERT OR IGNORE INTO targets_done (address, at) VALUES (?, ?)",
                         [(w, None) for w in d.get("targets_done", [])])
            for w, f in d.get("funders", {}).items():
                self.db.run("INSERT OR IGNORE INTO funders (address, twin, tx, at) VALUES (?,?,?,?)",
                            (w, f.get("fake"), f.get("tx"), f.get("at")))
            for c in d.get("pending", []):
                self.add_pending(c)
            now = time.time()
            self.db.many("INSERT OR IGNORE INTO queue (kind, address, added) VALUES ('fake', ?, ?)",
                         [(f, now + i * 1e-3) for i, f in enumerate(d.get("fakes_todo", []))])
            self.db.many("INSERT OR IGNORE INTO queue (kind, address, added) VALUES ('target', ?, ?)",
                         [(w, now + i * 1e-3) for i, w in enumerate(d.get("targets_todo", []))])
        # Payments are not imported: any saved before the signer check get verified again as they're found.
        for k in ("started", "calls"):
            if d.get(k) is not None:
                self.db.meta_set(k, d[k])
        return True


class Runner:
    """Fetches, paces and checks. One CoinGecko call per tick, at most `daily_calls` a day, and never while
    the app's own budget has less than `reserve` calls left."""

    def __init__(self, cg, budget_left, db, tick_s=20, daily_calls=4500, reserve=6000, signers=None):
        self.cg, self.budget_left = cg, budget_left
        self.tick_s, self.daily_calls, self.reserve = tick_s, daily_calls, reserve
        self.signers = signers or tx_signers     # tx -> list of signer addresses (Solana node, no CoinGecko)
        self.t = Tracker(db)
        self._day, self._day_calls, self._n = None, 0, 0
        if not self.t.count("twins") and not self.t.queue_len("target"):
            self.t.add_targets(SEEDS)

    def snapshot(self, limit=120):
        return self.t.snapshot(limit)

    def graph(self):
        """What the tracker knows, for the Twin Score's network signal."""
        from .twinscore import Graph
        return Graph(twins=self.t.graph_counts(), funders=self.t.funders())

    # -- one step -----------------------------------------------------------------------------------------
    def _allowed(self):
        day = datetime.now(timezone.utc).date()
        if day != self._day:
            self._day, self._day_calls = day, 0
        return self._day_calls < self.daily_calls and self.budget_left(self.cg.calls) > self.reserve

    def step(self):
        """Do one unit of work. Returns what it did, for logs and tests."""
        if not self._allowed():
            return "resting"
        before = self.cg.calls
        try:
            did = self._work()
        except Exception as e:
            self.t.db.meta_set("last_error", f"{_now()} {type(e).__name__}: {str(e)[:160]}")
            did = "error"
        used = self.cg.calls - before
        self._day_calls += used
        self.t.db.meta_set("calls", self.t.db.meta_get("calls", 0) + used)
        self.t.db.meta_set("last_tick", _now())
        self._n += 1
        if self._n % 50 == 0:
            self.t.prune()
        return did

    def _work(self):
        # New fakes first (two of every three ticks): each one reveals many attempts and any payment.
        kind, item = self.t.next_job(prefer_fake=self._n % 3 != 2)
        if kind is None:
            item, newest = self.t.due_revisit()
            kind = "revisit" if item else "seed"
        if kind == "fake":
            cands = self.t.ingest_fake(item, self.cg.wallet_transfers(item, max_pages=1))
        elif kind == "revisit":
            cands = self.t.ingest_fake(item, self.cg.wallet_transfers(item, max_pages=1, stop_before=newest))
        elif kind == "target":
            cands = self.t.ingest_target(item, self.cg.wallet_transfers(item, max_pages=1))
        else:
            self._seed()
            return "seed"
        paid = [p for p in (self._value(c) for c in cands) if p]
        return f"paid {len(paid)} via {kind}" if paid else f"{kind} {item[:6]}"

    def _seed(self):
        """Fresh targets when the walk runs dry: wallets trading on a trending Solana pool right now."""
        body = self.cg.get(f"{NET}/trending_pools", ttl=1800, duration="1h") or {}
        pools = [p["attributes"]["address"] for p in body.get("data", [])[:10]]
        if not pools:
            return
        trades = self.cg.get(f"{NET}/pools/{random.choice(pools)}/trades") or {}
        self.t.add_targets([w for w in (tr["attributes"].get("tx_from_address") for tr in trades.get("data", [])[:30]) if w])

    def verify(self, cand):
        """Check a payment candidate on chain. True: a real payment by someone else. False: the fake co-signed it,
        so it's the attacker funding its twin (recorded as a funder). None: the node couldn't say; retry later."""
        try:
            signers = self.signers(cand["tx"])
        except Exception:
            signers = None
        if signers is None:
            return None
        if cand["fake"] in signers:
            self.t.record_funder(cand)
            log.info("not a victim: fake %s co-signed %s (funder %s)", cand["fake"], cand["tx"], cand["victim"])
            return False
        return True

    def retry_pending(self):
        for c in self.t.take_pending():
            self._value(c)

    def _value(self, cand):
        """Verify a payment candidate, value it at today's CoinGecko price and record it if it carried value."""
        ok = self.verify(cand)
        if ok is None:
            self.t.add_pending(cand)
            return None
        if not ok:
            return None
        usd = None
        try:
            mint = WSOL if _is_native(cand["token"]) else cand["token"]
            body = self.cg.get(f"/onchain/simple/networks/solana/token_price/{mint}", ttl=600) or {}
            price = (body.get("data", {}).get("attributes", {}).get("token_prices") or {}).get(mint)
            if price is not None:
                usd = round(float(cand["amount"]) * float(price), 2)
        except Exception:
            pass
        p = self.t.record_payment(cand, usd)
        if p:
            log.warning("PAID: %s sent %s %s ($%s) to fake %s copying %s (tx %s)", p["victim"], p["amount"],
                        p["symbol"], usd, p["fake"], p["imitates"], p["tx"])
        return p

    # -- thread -------------------------------------------------------------------------------------------
    def start(self):
        th = threading.Thread(target=self._loop, name="attack-tracker", daemon=True)
        th.start()
        return th

    def _loop(self):
        time.sleep(5)
        while True:
            t0 = time.monotonic()
            if self._n % 15 == 0:
                try:
                    self.retry_pending()
                except Exception:
                    pass
            did = self.step()
            log.info("attack tracker: %s", did)
            time.sleep(max(1.0, self.tick_s - (time.monotonic() - t0)))


def tx_signers(sig):
    """The addresses that signed a transaction, from the Solana node. None if the node doesn't have it."""
    from .solana_tx import PUBLIC_RPC, rpc        # background work: the public node, never the dedicated one
    t = rpc("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}], url=PUBLIC_RPC)
    if not t:
        return None
    return [k["pubkey"] for k in t["transaction"]["message"]["accountKeys"] if k.get("signer")]


def from_env(cg, budget_left, db):
    """The runner configured from the environment, or None when the tracker is off (tests, local dev).
    On first start with an empty graph, the old JSON state (ATTACK_STATE) is imported into the database."""
    if os.environ.get("ATTACK_TRACKER", "0") != "1":
        return None
    runner = Runner(cg, budget_left, db,
                    tick_s=float(os.environ.get("ATTACK_TICK_S", 20)),
                    daily_calls=int(os.environ.get("ATTACK_DAILY_CALLS", 4500)),
                    reserve=int(os.environ.get("ATTACK_BUDGET_RESERVE", 6000)))
    old = os.environ.get("ATTACK_STATE")
    if old and runner.t.import_json(old):
        log.warning("imported attack state from %s into the database", old)
    log.warning("attack graph healed: %s", runner.t.heal())
    return runner
