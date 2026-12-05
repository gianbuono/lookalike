"""Cases found by the live tracker, written up automatically (5 Dec).

When the tracker records a verified payment to a twin, the victim's transactions around the loss are read from the
Solana node and turned into a case like the hand-written ones in web/cases.json: a synopsis, the loss, the timeline
(real payments, bait, the payment to the twin) and where Lookalike would have stopped it.

A case is published only if it passes every check a hand-made case did (the 3 Dec false-victim lesson):
  1. before the loss, the victim paid the real address real value at least twice
  2. the twin only ever sent the victim dust, and at least once before the loss
  3. the payment to the twin was signed by the victim's own wallet
  4. Lookalike's own detector, run on the history as it stood just before the loss, flags the twin as a fake
Anything less certain stays unpublished, with the reason kept for review.
"""
import time
from datetime import datetime, timezone
from decimal import Decimal

from .detect import DUST_SOL, DUST_STABLE, NATIVE_SOL, STABLES

SCAN_BEFORE = 60           # the victim's transactions read before the loss (a few weeks for an ordinary wallet)
VALUE_STABLE = Decimal("1")
VALUE_SOL = Decimal("0.01")


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


def _apart(a, b):
    """How to write `a` so it can't be confused with its twin `b` (they share the start and end: that's the attack):
    a few characters past the shared start."""
    p = 0
    while p < min(len(a), len(b)) and a[p] == b[p]:
        p += 1
    return f"{a[:p + 2]}…{a[-4:]}"


def _amount(mint, amt):
    """Clean decimal text: the chain's units (9 for SOL, 6 for stables), no float noise."""
    d = Decimal(str(amt)).quantize(Decimal(10) ** -(9 if mint in NATIVE_SOL else 6))
    return format(d.normalize(), "f")


def _shared(a, b):
    p = 0
    while p < min(len(a), len(b)) and a[p] == b[p]:
        p += 1
    q = 0
    while q < min(len(a), len(b)) - p and a[-1 - q] == b[-1 - q]:
        q += 1
    return p, q


def _symbol(mint, sym):
    return "SOL" if mint in NATIVE_SOL else STABLES.get(mint) or sym or "?"


def _is_dust(mint, amount):
    if mint in NATIVE_SOL:
        return amount <= DUST_SOL
    return mint in STABLES and amount < DUST_STABLE


def _is_value(mint, amount):
    if mint in NATIVE_SOL:
        return amount >= VALUE_SOL
    return mint in STABLES and amount >= VALUE_STABLE


def events(tx, victim, real, twin, parse_tx):
    """The case's events in one transaction: the victim paying the real address, the twin sending the victim
    something, the victim paying the twin."""
    p = parse_tx(tx, victim)
    out = []
    for to, mint, sym, amt in p["out"]:
        if to in (real, twin):
            out.append({"at": _iso(p["at"]), "kind": "real" if to == real else "loss", "token": mint,
                        "symbol": _symbol(mint, sym), "amount": _amount(mint, amt),
                        "sig": p["sig"], "signed_by_victim": victim in p["signers"]})
    for frm, mint, sym, amt in p["in"]:
        if frm == twin:
            out.append({"at": _iso(p["at"]), "kind": "dust", "token": mint, "symbol": _symbol(mint, sym),
                        "amount": _amount(mint, amt), "sig": p["sig"],
                        "is_dust": _is_dust(mint, Decimal(str(amt)))})
    return out


def build(payment, rpc, parse_tx, replay, pause=0.12):
    """(case, None) when it passes every check, else (None, reason). `payment` is a tracker payments row."""
    victim, real, twin, loss_sig = payment["victim"], payment["imitates"], payment["twin"], payment["tx"]
    opts = {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}
    sigs = [loss_sig] + [s["signature"] for s in rpc("getSignaturesForAddress", [victim, {"limit": SCAN_BEFORE,
                                                                                         "before": loss_sig}]) or []
                         if not s.get("err")]
    ev = []
    for sig in sigs:
        tx = rpc("getTransaction", [sig, opts])
        if tx:
            ev += events(tx, victim, real, twin, parse_tx)
        time.sleep(pause)
    ev.sort(key=lambda e: e["at"])
    loss = next((e for e in ev if e["sig"] == loss_sig and e["kind"] == "loss"), None)
    if not loss:
        return None, "the payment to the twin wasn't found in its own transaction"
    before = [e for e in ev if e["at"] < loss["at"]]
    reals = [e for e in before if e["kind"] == "real" and _is_value(e["token"], Decimal(e["amount"]))]
    baits = [e for e in ev if e["kind"] == "dust"]
    if len(reals) < 2:
        return None, f"the victim paid the real address real value {len(reals)} time(s) before the loss (need 2+)"
    if not any(e["at"] < loss["at"] for e in baits):
        return None, "no bait from the twin before the loss"
    if not all(e["is_dust"] for e in baits):
        return None, "the twin sent the victim more than dust"
    if not loss["signed_by_victim"]:
        return None, "the payment to the twin wasn't signed by the victim"

    # the timeline: everything up to and including the loss (what the replay steps through)
    timeline = []
    for e in ev:
        if e["at"] > loss["at"]:
            break
        if e["kind"] == "loss" and e["sig"] != loss_sig:
            e = dict(e, kind="test")              # an earlier payment to the twin: a "test" that arrived
        text = {"real": "Pays the real address", "dust": "The twin plants bait",
                "test": "Sends to the twin", "loss": "Sends to the twin"}[e["kind"]]
        timeline.append({"at": e["at"], "kind": e["kind"], "text": text, "amount": e["amount"],
                         "symbol": e["symbol"], "token": e["token"], "sig": e["sig"]})
    p, q = _shared(real, twin)
    R, T = _apart(real, twin), _apart(twin, real)
    first_bait = next(e for e in baits if e["at"] < loss["at"])
    delays = []
    for b in baits:
        prev = [r for r in reals if r["at"] <= b["at"]]
        if prev:
            d = (datetime.fromisoformat(b["at"]) - datetime.fromisoformat(prev[-1]["at"])).total_seconds()
            if 0 <= d <= 3600:
                delays.append(d)
    delays.sort()
    med = delays[len(delays) // 2] if delays else None
    when = datetime.fromisoformat(loss["at"])
    usd = payment.get("usd")
    case = {
        "id": f"auto-{when.date().isoformat()}-{victim[:4]}", "auto": True, "date": when.date().isoformat(),
        "found": (payment.get("seen") or "")[:10],
        "headline": f"{Decimal(loss['amount']):,} {loss['symbol']} sent to a twin of an address it had paid {len(reals)} times",
        "loss": {"amount": loss["amount"], "symbol": loss["symbol"], "usd": round(usd) if usd else None,
                 "price_note": "valued with CoinGecko's price when found"},
        "victim": victim, "real": real, "real_label": f"the address this wallet paid {len(reals)} times",
        "fake": twin, "copied": {"start": p, "end": q},
        "source": {"name": "Lookalike's live tracker, verified on chain", "url": "https://lookalike.webuo.it/attacks"},
        "story": (f"This wallet paid {R} {len(reals)} times, up to "
                  f"{max(Decimal(r['amount']) for r in reals):,} {reals[0]['symbol']}. A twin copying its first {p} and "
                  f"last {q} characters planted bait {len([b for b in baits if b['at'] < loss['at']])} times"
                  + (f", usually about {max(1, round(med / 60))} minute{'s' if round(med / 60) > 1 else ''} after a "
                     "real payment" if med else "")
                  + f". On {when:%d %b %Y} at {when:%H:%M} UTC the owner sent {loss['amount']} {loss['symbol']} to the "
                  f"twin, {T}, most likely copied from the history where it sat next to the real one."),
        "notable": f"The twin first baited this wallet on {datetime.fromisoformat(first_bait['at']):%d %b}, "
                   "and only ever sent it dust.",
        "stop_at": loss["at"],
        "stop_text": (f"The {loss['amount']} {loss['symbol']} would never have left: Lookalike's recipient check flags "
                      f"{T} as a fake of {R}, the address this wallet had paid {len(reals)} "
                      f"times. It copies the first {p} and last {q} characters and only ever sent dust."),
        "timeline": timeline,
    }
    # 4. our own detector, on the history just before the loss, must have stopped it
    r = replay(case)
    if r.get("stop") is None or not r["steps"][r["stop"]].get("blocked"):
        return None, "Lookalike's detector wouldn't have flagged the twin at the moment of the loss"
    return case, None
