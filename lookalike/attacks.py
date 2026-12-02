"""Live attacks: follow address-poisoning operations across Solana and catch the moment one works.

A planted fake exists to send dust to people. Its own history lists everyone it targeted, and if one of
them later sends it real value, that is a phished payment. So the tracker walks the attack network:

    target wallet --(its history: look-alike groups)--> fakes
    fake          --(its history)--> every wallet it dusted (more targets) + any payment back from them

Every attempt it sees goes into a stream; every payment back is a PAID victim, valued at CoinGecko prices.
It runs as one background thread at a fixed, gentle pace (one CoinGecko call per tick) and stops spending
well before the app's daily CoinGecko budget is reached, so visitors always come first.

`Tracker` is pure state plus `ingest_*` functions that take CoinGecko's transfer rows, so it can be tested
without the network; `Runner` adds fetching, pacing and saving.
"""
import json
import logging
import os
import pathlib
import random
import threading
import time
from collections import deque
from datetime import datetime, timezone
from decimal import Decimal

from .detect import NATIVE_SOL, find_lookalikes, transfers_from_coingecko

log = logging.getLogger("lookalike.attacks")

DUST_SOL = Decimal("0.0001")
NET = "/onchain/networks/solana"
WSOL = "So11111111111111111111111111111111111111112"
MAX_ATTEMPTS = 20_000          # kept in the stream (newest by chain time)
MAX_QUEUE = 3_000
TARGETS_PER_FAKE = 4           # dusted wallets queued from each fake: spreads the walk across attackers
REVISIT_S = 6 * 3600           # re-read a fake for new victims and payments
MIN_PAID_USD = 0.01            # below this a "payment" is noise (a dust reply, a worthless token)
SEEDS = [                      # where the walk starts: two real wallets under attack (the site's examples)
    "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS",
    "D1XkpG4C34xGrtwiEDL6evUBVRwy8U2PwmjV73Dp2vyt",
]


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_native(token):
    return token in NATIVE_SOL


class Tracker:
    def __init__(self):
        self.attempts = {}       # key "tx:target" -> attempt
        self.fakes = {}          # fake -> {imitates, targets: [..], read_at, newest, paid}
        self.targets_done = set()
        self.payments = {}       # tx -> payment
        self.funders = {}        # wallet -> {fake, tx, at}: paid a fake in a transaction the fake itself signed
        self.pending = []        # payment candidates waiting for their on-chain check
        self.fakes_todo = deque()
        self.targets_todo = deque()
        self.started = _now()
        self.calls = 0
        self.last_tick = None
        self.last_error = None

    # -- ingesting what CoinGecko returned ---------------------------------------------------------------
    def ingest_target(self, wallet, rows):
        """A target's history: find look-alike groups, record their dust as attempts, queue new fakes.
        Returns the payment candidates (the target sent real value to a fake), for the runner to value."""
        self.targets_done.add(wallet)
        transfers = transfers_from_coingecko(wallet, rows)
        found = {}
        for f in find_lookalikes(transfers):
            if f.verdict != "fake":
                continue
            for c in f.fakes:
                found[c.address] = (f.original.address, f.delays_s.get(c.address))
        candidates = []
        for fake, (real, delay) in found.items():
            self._know_fake(fake, real)
            if wallet not in self.fakes[fake]["targets"]:
                self.fakes[fake]["targets"].append(wallet)
            for r in rows:
                if r["from_address"] == fake and r["to_address"] == wallet:
                    self._attempt(r, fake, real, wallet, delay)
                elif r["from_address"] == wallet and r["to_address"] == fake and not _dust(r):
                    candidates.append(self._candidate(r, fake, real, wallet))
        return candidates

    def ingest_fake(self, fake, rows):
        """A fake's own history: everyone it dusted (attempts, more targets) and anything they paid it."""
        info = self.fakes.get(fake) or self._know_fake(fake, None)
        info["read_at"] = time.time()
        if rows:
            info["newest"] = max(info.get("newest") or "", max(r["block_timestamp"] for r in rows))
        dusted = set(info["targets"])
        for r in rows:
            # What a fake sends is bait: dust SOL or a token. Real SOL leaving it is the attacker moving money
            # (a sweep, or funding the next fake), not an attempt on someone.
            if r["from_address"] == fake and r["to_address"] != fake and (_dust(r) or not _is_native(r["token_address"])):
                dusted.add(r["to_address"])
                self._attempt(r, fake, info["imitates"], r["to_address"], None)
        candidates = []
        for r in rows:
            if r["to_address"] == fake and r["from_address"] in dusted and not _dust(r) \
                    and r["from_address"] not in self.funders:
                candidates.append(self._candidate(r, fake, info["imitates"], r["from_address"]))
        new = [t for t in dusted if t not in info["targets"]]
        info["targets"].extend(new)
        random.shuffle(new)
        for t in new[:TARGETS_PER_FAKE]:
            if t not in self.targets_done and len(self.targets_todo) < MAX_QUEUE and t not in self.targets_todo:
                self.targets_todo.append(t)
        return candidates

    def record_payment(self, cand, usd):
        """A candidate becomes a PAID victim when it carried real value."""
        if usd is not None and usd < MIN_PAID_USD:
            return None
        if usd is None and not _is_native(cand["token"]):
            return None              # an unpriced token sent back is not a loss we can stand behind
        cand = dict(cand, usd=usd, verified=True)
        self.payments[cand["tx"]] = cand
        self.fakes[cand["fake"]]["paid"] = True
        return cand

    def record_funder(self, cand):
        """The fake co-signed this "payment": whoever paid it holds a key of the same operation. That is the
        attacker funding its twin, not a victim. Keep it as a funder (the attack graph) and drop any payment."""
        self.funders[cand["victim"]] = {"fake": cand["fake"], "tx": cand["tx"], "at": cand["at"]}
        self.payments.pop(cand["tx"], None)
        if cand["fake"] in self.fakes:
            self.fakes[cand["fake"]]["paid"] = any(p["fake"] == cand["fake"] for p in self.payments.values())

    # -- internals ----------------------------------------------------------------------------------------
    def _know_fake(self, fake, real):
        info = self.fakes.get(fake)
        if info is None:
            info = self.fakes[fake] = {"imitates": real, "targets": [], "read_at": None, "newest": None,
                                       "paid": False, "found": _now()}
            if len(self.fakes_todo) < MAX_QUEUE:
                self.fakes_todo.append(fake)
        elif real and not info["imitates"]:
            info["imitates"] = real
        return info

    def _attempt(self, r, fake, real, target, delay):
        key = f'{r["tx_hash"]}:{target}'
        if key in self.attempts:
            return
        self.attempts[key] = {
            "at": r["block_timestamp"], "target": target, "fake": fake, "imitates": real,
            "symbol": r.get("symbol") or "?", "amount": r.get("amount"), "tx": r["tx_hash"],
            "delay_s": delay, "seen": _now(),
        }
        if len(self.attempts) > MAX_ATTEMPTS * 1.1:
            keep = sorted(self.attempts.items(), key=lambda kv: kv[1]["at"])[-MAX_ATTEMPTS:]
            self.attempts = dict(keep)

    @staticmethod
    def _candidate(r, fake, real, victim):
        return {"at": r["block_timestamp"], "victim": victim, "fake": fake, "imitates": real,
                "token": r["token_address"], "symbol": r.get("symbol") or "?", "amount": r.get("amount"),
                "tx": r["tx_hash"], "seen": _now()}

    # -- reading -----------------------------------------------------------------------------------------
    def snapshot(self, limit=120):
        # A funder the fake "dusted" is the attacker's own wallet, not a target.
        att = sorted((a for a in self.attempts.values() if a["target"] not in self.funders),
                     key=lambda a: a["at"], reverse=True)
        paid_fakes = {p["fake"] for p in self.payments.values()}
        targets = {a["target"] for a in att}
        delays = sorted(a["delay_s"] for a in att if a["delay_s"] is not None and a["delay_s"] >= 0)
        stream = []
        for a in att[:limit]:
            stream.append(dict(a, paid=a["fake"] in paid_fakes and any(
                p["victim"] == a["target"] and p["fake"] == a["fake"] for p in self.payments.values())))
        pays = sorted(self.payments.values(), key=lambda p: p["at"], reverse=True)
        day_ago = datetime.fromtimestamp(time.time() - 86400, timezone.utc).isoformat()
        return {
            "stats": {
                "attempts": len(att),
                "attempts_24h": sum(a["at"] >= day_ago for a in att),
                "targets": len(targets),
                "fakes": len(self.fakes),
                "victims": len({p["victim"] for p in pays}),
                "lost_usd": round(sum(p["usd"] or 0 for p in pays), 2),
                "median_delay_s": delays[len(delays) // 2] if delays else None,
                "wallets_read": len(self.targets_done),
                "fakes_read": sum(1 for f in self.fakes.values() if f["read_at"]),
                "funders": len(self.funders),
            },
            "stream": stream,
            "payments": pays[:50],
            "tracker": {"started": self.started, "last_tick": self.last_tick, "calls": self.calls,
                        "queue": {"fakes": len(self.fakes_todo), "targets": len(self.targets_todo)},
                        "last_error": self.last_error},
        }

    # -- persistence -------------------------------------------------------------------------------------
    def to_json(self):
        return {"attempts": self.attempts, "fakes": self.fakes, "targets_done": sorted(self.targets_done),
                "payments": self.payments, "funders": self.funders, "pending": self.pending,
                "fakes_todo": list(self.fakes_todo),
                "targets_todo": list(self.targets_todo), "started": self.started, "calls": self.calls}

    @classmethod
    def from_json(cls, d):
        t = cls()
        t.attempts, t.fakes, t.payments = d.get("attempts", {}), d.get("fakes", {}), d.get("payments", {})
        t.funders, t.pending = d.get("funders", {}), d.get("pending", [])
        t.targets_done = set(d.get("targets_done", []))
        t.fakes_todo, t.targets_todo = deque(d.get("fakes_todo", [])), deque(d.get("targets_todo", []))
        t.started, t.calls = d.get("started", t.started), d.get("calls", 0)
        return t


def _dust(r):
    amt = Decimal(r.get("amount") or "0")
    if amt <= 0:
        return True
    return r["token_address"] in NATIVE_SOL and amt <= DUST_SOL


class Runner:
    """Fetches, paces and saves. One CoinGecko call per tick, at most `daily_calls` a day, and never while
    the app's own budget has less than `reserve` calls left."""

    def __init__(self, cg, budget_left, path, tick_s=20, daily_calls=4500, reserve=6000, signers=None):
        self.cg, self.budget_left, self.path = cg, budget_left, pathlib.Path(path)
        self.signers = signers or tx_signers     # tx -> list of signer addresses (Solana node, no CoinGecko)
        self.tick_s, self.daily_calls, self.reserve = tick_s, daily_calls, reserve
        self.lock = threading.Lock()
        self.t = self._load()
        self._day, self._day_calls, self._n = None, 0, 0
        if not self.t.fakes and not self.t.targets_todo:
            self.t.targets_todo.extend(SEEDS)

    def _load(self):
        try:
            return Tracker.from_json(json.loads(self.path.read_text()))
        except FileNotFoundError:
            return Tracker()
        except Exception as e:  # a corrupt file must not stop the app
            log.warning("attack state unreadable, starting fresh: %s", e)
            return Tracker()

    def save(self):
        with self.lock:
            data = json.dumps(self.t.to_json())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data)
        tmp.replace(self.path)

    def snapshot(self, limit=120):
        with self.lock:
            return self.t.snapshot(limit)

    def graph(self):
        """What the tracker knows, for the Twin Score's network signal."""
        from .twinscore import Graph
        with self.lock:
            return Graph(twins={f: len(i["targets"]) for f, i in self.t.fakes.items()}, funders=set(self.t.funders))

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
            with self.lock:
                self.t.last_error = f"{_now()} {type(e).__name__}: {str(e)[:160]}"
            did = "error"
        used = self.cg.calls - before
        self._day_calls += used
        with self.lock:
            self.t.calls += used
            self.t.last_tick = _now()
        self._n += 1
        if self._n % 5 == 0 or did.startswith("paid"):
            self.save()
        return did

    def _work(self):
        with self.lock:
            t = self.t
            # New fakes first (two of every three ticks): each one reveals many attempts and any payment.
            if t.fakes_todo and (self._n % 3 != 2 or not t.targets_todo):
                kind, item = "fake", t.fakes_todo.popleft()
            elif t.targets_todo:
                kind, item = "target", t.targets_todo.popleft()
            else:
                due = [f for f, i in t.fakes.items() if i["read_at"] and time.time() - i["read_at"] > REVISIT_S]
                kind, item = ("revisit", min(due, key=lambda f: t.fakes[f]["read_at"])) if due else ("seed", None)
        if kind == "fake":
            rows = self.cg.wallet_transfers(item, max_pages=1)
            with self.lock:
                cands = self.t.ingest_fake(item, rows)
        elif kind == "revisit":
            newest = self.t.fakes[item].get("newest")
            rows = self.cg.wallet_transfers(item, max_pages=1, stop_before=newest)
            with self.lock:
                cands = self.t.ingest_fake(item, rows)
        elif kind == "target":
            rows = self.cg.wallet_transfers(item, max_pages=1)
            with self.lock:
                cands = self.t.ingest_target(item, rows)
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
        with self.lock:
            for tr in trades.get("data", [])[:30]:
                w = tr["attributes"].get("tx_from_address")
                if w and w not in self.t.targets_done and w not in self.t.targets_todo:
                    self.t.targets_todo.append(w)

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
            with self.lock:
                self.t.record_funder(cand)
            log.info("not a victim: fake %s co-signed %s (funder %s)", cand["fake"], cand["tx"], cand["victim"])
            return False
        return True

    def reverify(self):
        """Re-check saved payments and pending candidates (payments recorded before the signer check existed)."""
        with self.lock:
            saved = [p for p in self.t.payments.values() if not p.get("verified")]
            pending, self.t.pending = list(self.t.pending), []
        for p in saved:
            ok = self.verify(p)
            if ok:
                with self.lock:
                    p["verified"] = True
        for c in pending:
            self._value(c)
        self.save()

    def _value(self, cand):
        """Value a payment candidate at today's CoinGecko price and record it if it carried real value."""
        ok = self.verify(cand)
        if ok is None:
            with self.lock:
                self.t.pending.append(cand)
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
        with self.lock:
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
        try:
            self.reverify()
        except Exception as e:
            log.warning("reverify failed: %s", e)
        while True:
            if self.t.pending and self._n % 15 == 0:
                try:
                    self.reverify()
                except Exception:
                    pass
            t0 = time.monotonic()
            did = self.step()
            log.info("attack tracker: %s", did)
            time.sleep(max(1.0, self.tick_s - (time.monotonic() - t0)))


def tx_signers(sig):
    """The addresses that signed a transaction, from the Solana node. None if the node doesn't have it."""
    from .solana_tx import rpc
    t = rpc("getTransaction", [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}])
    if not t:
        return None
    return [k["pubkey"] for k in t["transaction"]["message"]["accountKeys"] if k.get("signer")]


def from_env(cg, budget_left):
    """The runner configured from the environment, or None when the tracker is off (tests, local dev)."""
    if os.environ.get("ATTACK_TRACKER", "0") != "1":
        return None
    root = pathlib.Path(__file__).resolve().parent.parent
    return Runner(cg, budget_left,
                  path=os.environ.get("ATTACK_STATE", str(root / "data" / "attacks.json")),
                  tick_s=float(os.environ.get("ATTACK_TICK_S", 20)),
                  daily_calls=int(os.environ.get("ATTACK_DAILY_CALLS", 4500)),
                  reserve=int(os.environ.get("ATTACK_BUDGET_RESERVE", 6000)))
