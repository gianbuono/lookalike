"""The Twin Score: a 0-100 risk score that an address is a planted copy (a "twin") of someone a wallet really pays.
It is a score, not a calibrated probability: see tools/eval_twinscore.py for how it measures on labelled data.

Five signals, each adding or removing evidence, read from the wallet's own history and Lookalike's attack graph:

    1. Shape      it shares the first and last characters of a real contact (luck: 1 in 58^(start+end))
    2. Timing     it first appeared seconds after a real payment to the contact it copies
    3. Behaviour  it only ever sent dust or bait, never anything real
    4. Forgery    the history shows "payments" to it in tokens spelled to look like real ones
    5. Network    the attack graph already knows it: a twin baiting other wallets, or a wallet that funds twins

Points are summed on a log-odds scale from a sceptical prior and turned into 0-100. Every point that counts comes
with a plain reason, so the score is never a black box. Pure: the caller passes the history and the graph.
"""
import math
from dataclasses import dataclass, field

from .detect import build_contacts

ENGINE = "twinscore-2"       # returned with every result: same input + same engine = same result
PRIOR = -3.0                 # most addresses are not twins
CORRELATED_CAP = 7.0
# What counts as real value received: SOL above dust, or stablecoins worth at least a cent. Tiny stablecoin
# amounts and tokens of unknown worth are how twins bait (0.001173 USDC, a million fake tokens), not value.
SOL_DUST = 0.0001
STABLES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}
NATIVE = {"11111111111111111111111111111111", "So11111111111111111111111111111111111111112"}
WINDOW_EDGE = 0.05           # a twin in the first 5% of the history read: its contact's past is out of view         # shape, timing and behaviour describe one planting event: don't let them inflate each other
TWIN_AT, SUSPICIOUS_AT = 80, 40
KNOWN_SYMBOLS = {"SOL", "WSOL", "USDC", "USDT", "JUP", "BONK", "ETH", "BTC", "WBTC", "WETH", "PYUSD", "JITOSOL", "MSOL"}

# Letters from other scripts that look like Latin ones (the ones seen in Solana bait tokens, plus common
# Cyrillic and Greek look-alikes). "SՕԼ" (Armenian) reads as SOL.
CONFUSABLE = str.maketrans({
    "Օ": "O", "օ": "o", "Լ": "L", "Ս": "U", "ս": "u", "Տ": "S", "Ց": "G", "Ⴝ": "S",
    "А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H", "І": "I", "Ј": "J", "К": "K", "М": "M", "О": "O",
    "Р": "P", "Ѕ": "S", "Т": "T", "Х": "X", "У": "Y", "а": "a", "с": "c", "е": "e", "о": "o", "р": "p",
    "ѕ": "s", "х": "x", "у": "y", "Α": "A", "Β": "B", "Ε": "E", "Η": "H", "Ι": "I", "Κ": "K", "Μ": "M",
    "Ν": "N", "Ο": "O", "Ρ": "P", "Τ": "T", "Χ": "X", "Υ": "Y", "Ζ": "Z", "ο": "o", "υ": "u", "ѵ": "v",
    "０": "0", "＄": "$",
})


@dataclass
class Graph:
    """What the attack tracker knows: twins (address -> wallets it baited) and wallets that fund twins."""
    twins: dict = field(default_factory=dict)
    funders: set = field(default_factory=set)
    available: bool = True       # False: the attack graph couldn't be read, so the network signal didn't run


def spoofs_symbol(symbol):
    """The real symbol a token name imitates with look-alike letters, or None. 'SՕԼ' -> 'SOL'."""
    s = (symbol or "").strip()
    if not s or s.isascii():
        return None
    skeleton = s.translate(CONFUSABLE)
    return skeleton.upper() if skeleton.isascii() and skeleton.upper() in KNOWN_SYMBOLS else None


def _shared(a, b):
    p = 0
    while p < min(len(a), len(b)) and a[p] == b[p]:
        p += 1
    q = 0
    while q < min(len(a), len(b)) - p and a[-1 - q] == b[-1 - q]:
        q += 1
    return p, q


def _odds(n_chars, n_contacts):
    v = 58 ** n_chars / max(1, n_contacts)
    for unit, name in ((1e18, "quintillion"), (1e15, "quadrillion"), (1e12, "trillion"), (1e9, "billion"),
                       (1e6, "million")):
        if v >= unit:
            return f"1 in {v / unit:,.0f} {name}"
    return f"1 in {v:,.0f}"


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


def _ago(seconds):
    if seconds < 120:
        return f"{seconds:.0f} s"
    if seconds < 7200:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def score_address(transfers, address, *, graph=None, saved_contacts=frozenset(), bait_tokens=frozenset()):
    """Score `address` as seen from a wallet's history. Returns
    {"score", "level": "twin"|"suspicious"|"clear", "imitates", "reasons": [...], "signals": {...}}."""
    graph = graph or Graph()
    saved = set(saved_contacts)
    contacts = build_contacts(transfers, bait_tokens)
    cand = contacts.get(address)
    points, reasons, signals, evidence = PRIOR, [], {}, []

    def add(signal, pts, reason=None, **extra):
        nonlocal points
        points += pts
        signals[signal] = dict(points=pts, **extra)
        if reason:
            reasons.append(reason)

    if address in saved:
        add("saved", -8.0, "it's one of your saved contacts")

    # 1. Shape: the closest real contact it copies.
    real = [c.address for c in contacts.values()
            if c.address != address and (c.address in saved or (c.moved_value and not c.only_dust_in))]
    real += [s for s in saved if s not in contacts and s != address]
    best = None
    for r in real:
        p, q = _shared(address, r)
        if p >= 3 and q >= 3 and (best is None or p + q > best[1] + best[2]):
            best = (r, p, q)
    imitates = best[0] if best else None
    if best:
        n = best[1] + best[2]
        pts = 4.0 if n >= 8 else 3.0 if n == 7 else 2.0
        add("shape", pts, f"copies the first {best[1]} and last {best[2]} characters of your contact "
                          f"{_short(imitates)} (by luck: {_odds(n, len(real))})", start=best[1], end=best[2])

    # 2. Timing: how soon after a real exchange with that contact it first showed up.
    if best and cand:
        appeared = cand.first_in or cand.first_seen
        t_start = min(t.at for t in transfers)
        t_end = max(t.at for t in transfers)
        at_edge = t_end > t_start and (appeared - t_start) <= (t_end - t_start) * WINDOW_EDGE
        before = [t for t in transfers if t.counterparty == imitates and t.at <= appeared]
        planted = min((t for t in transfers if t.counterparty == address and t.direction == "in"),
                      key=lambda t: t.at, default=None)
        if before:
            real_tx = max(before, key=lambda t: t.at)
            evidence.append({"what": f"real payment to {_short(imitates)}", "tx": real_tx.tx, "at": real_tx.at.isoformat()})
            if planted:
                evidence.append({"what": "the twin's first transfer to you", "tx": planted.tx, "at": planted.at.isoformat()})
            d = (appeared - real_tx.at).total_seconds()
            if d <= 60:
                add("timing", 2.5, f"appeared {_ago(d)} after a real payment to {_short(imitates)}", delay_s=d)
            elif d <= 600:
                add("timing", 1.5, f"appeared {_ago(d)} after a real payment to {_short(imitates)}", delay_s=d)
            else:
                add("timing", 0.5, None, delay_s=d)
        elif at_edge:
            add("timing", 0.0, None, delay_s=None, unknown="the history read starts here")
        else:
            add("timing", -1.5, f"was in your history before {_short(imitates)} was", delay_s=None)

    # 3. Behaviour: what it ever sent this wallet.
    if cand:
        inbound = [t for t in transfers if t.counterparty == address and t.direction == "in"]
        real_in = [t for t in inbound if (t.token in NATIVE and float(t.amount) > SOL_DUST)
                   or (t.token in STABLES and float(t.amount) >= 0.01)]
        if inbound and not real_in:
            add("behaviour", 2.0, f"only ever sent you dust or bait ({len(inbound)}×)", dust=len(inbound))
        elif real_in:
            add("behaviour", -4.0, None, real_in=len(real_in))

    # 4. Forgery: "payments" to it in tokens spelled like real ones, which the attacker can move itself.
    forged = sorted({(t.symbol, spoofs_symbol(t.symbol)) for t in transfers
                     if t.counterparty == address and t.direction == "out" and spoofs_symbol(t.symbol)})
    if forged:
        sym, real_sym = forged[0]
        add("forgery", 2.5, f"your history shows a payment to it in “{sym}”, a token spelled to look like "
                            f"{real_sym}: an entry you probably never made", symbols=[s for s, _ in forged])

    # 5. Network: what the attack graph already knows.
    if address in graph.funders:
        add("network", 3.5, "it funds twins: a known attacker wallet", role="funder")
    elif address in graph.twins:
        n = graph.twins[address]
        add("network", 3.0 if n >= 3 else 2.0, f"a known twin, seen baiting {n} wallet{'s' if n != 1 else ''}",
            role="twin", baited=n)

    correlated = sum(signals[k]["points"] for k in ("shape", "timing", "behaviour") if k in signals)
    if correlated > CORRELATED_CAP:
        points -= correlated - CORRELATED_CAP
    score = round(100 / (1 + math.exp(-points)))
    level = "twin" if score >= TWIN_AT else "suspicious" if score >= SUSPICIOUS_AT else "clear"
    # No evidence either way (never in this wallet's history, copies no contact, unknown to the graph) is not a
    # pass: absence of evidence is reported as unknown, never as "clear".
    if level == "clear" and cand is None and not best and not signals:
        level = "unknown"
        reasons.append("it has never appeared in this wallet's history, so there is nothing to judge it by")
    not_checked = [] if graph.available else ["network: the attack graph wasn't available"]
    return {"score": score, "level": level, "imitates": imitates, "reasons": reasons, "signals": signals,
            "not_checked": not_checked,
            "evidence": [e for e in evidence if e["tx"]], "engine": ENGINE}
