"""Find look-alike (poisoning) addresses in a wallet's transfer history.

Pure functions over transfer records: no network here. Input is CoinGecko's onchain wallet-transfer rows;
output is a list of findings, each a group of addresses that share their first and last characters, with the
original, the fakes imitating it, how long the fake took to appear, and whether the wallet ever paid a fake.

Rules (v1):
- Look-alike group: two or more counterparties with the same first k and last k characters (k=4 high
  confidence, k=3 low confidence).
- Fake: everything it ever sent this wallet was dust (or tokens the caller marks as bait), and it is not a
  saved contact.
- Original: the earliest group member that moved real value, or a saved contact.
- Victim: the wallet sent something to a fake.
- A group with no clear original (no saved contact, nobody moved real value, or two members moved real
  value) is returned with verdict "ask": the user decides which one is theirs.
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

NATIVE_SOL = {"11111111111111111111111111111111", "So11111111111111111111111111111111111111112"}
DUST_SOL = Decimal("0.0001")
STABLES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT"}
DUST_STABLE = Decimal("0.01")         # 0.001 USDT is the poisoners' favourite bait: never value
# Symbols poisoners copy onto their own mints ("USDC" from a fake mint): with any other mint, it's bait, not value.
COPIED_SYMBOLS = {"SOL", "WSOL", "USDC", "USDT"}


def spoofed(t):
    """A token that pretends to be another: look-alike letters in its symbol ('SՕԼ'), or a copied symbol on a
    mint that isn't the real one. Received, it's bait; 'sent', it's a forged history entry, not a payment."""
    sym = (t.symbol or "").strip()
    if not sym.isascii():
        return True
    return sym.upper() in COPIED_SYMBOLS and t.token not in NATIVE_SOL and t.token not in STABLES


@dataclass(frozen=True)
class Transfer:
    direction: str            # "in" or "out", seen from the wallet
    counterparty: str
    token: str                # mint address (native SOL included)
    symbol: str
    amount: Decimal
    at: datetime
    tx: str


@dataclass
class Contact:
    address: str
    first_seen: datetime
    last_seen: datetime
    first_in: datetime | None = None      # first time it sent the wallet anything
    n_in: int = 0
    n_out: int = 0
    n_in_dust: int = 0                    # inbound transfers that were dust or bait
    n_forged: int = 0                     # "outbound" entries in a spoofed token: forged, never a real payment
    sent_to_it: list = field(default_factory=list)   # outbound transfers: (token, symbol, amount, at)

    @property
    def only_dust_in(self):
        return self.n_in > 0 and self.n_in_dust == self.n_in

    @property
    def moved_value(self):
        return self.n_out > 0 or self.n_in > self.n_in_dust


@dataclass
class Finding:
    confidence: str                       # "high" (4+4 characters) or "low" (3+3)
    verdict: str                          # "fake" or "ask"
    original: Contact | None
    fakes: list                           # Contacts judged fake
    members: list                         # every Contact in the look-alike group
    delays_s: dict = field(default_factory=dict)   # fake address -> seconds after the original's first sight
    victim: bool = False                  # the wallet sent something to one of the fakes


def _ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def _dec(s):
    try:
        return Decimal(str(s))
    except (InvalidOperation, TypeError):
        return Decimal(0)


def transfers_from_coingecko(wallet, rows):
    """CoinGecko wallet-transfer attribute dicts -> Transfers seen from `wallet`."""
    out = []
    for a in rows:
        inbound = a["direction"] == "in"
        cp = a["from_address"] if inbound else a["to_address"]
        if not cp or cp == wallet:
            continue
        out.append(Transfer(direction="in" if inbound else "out", counterparty=cp, token=a["token_address"],
                            symbol=a.get("symbol") or "?", amount=_dec(a.get("amount")),
                            at=_ts(a["block_timestamp"]), tx=a.get("tx_hash", "")))
    return out


def is_dust(t, bait_tokens=frozenset()):
    """A transfer that only exists to plant an address: tiny SOL, or a token the caller rates as bait."""
    if t.token in NATIVE_SOL:
        return t.amount <= DUST_SOL
    if t.token in STABLES and t.amount < DUST_STABLE:
        return True
    return t.token in bait_tokens or spoofed(t)


def build_contacts(transfers, bait_tokens=frozenset()):
    contacts = {}
    for t in sorted(transfers, key=lambda x: x.at):
        c = contacts.get(t.counterparty)
        if c is None:
            c = contacts[t.counterparty] = Contact(t.counterparty, t.at, t.at)
        c.last_seen = t.at
        if t.direction == "in":
            c.n_in += 1
            c.first_in = c.first_in or t.at
            if is_dust(t, bait_tokens):
                c.n_in_dust += 1
        elif spoofed(t):
            c.n_forged += 1                 # a fake entry planted in the history: the wallet never paid it
        else:
            c.n_out += 1
            c.sent_to_it.append((t.token, t.symbol, t.amount, t.at))
    return contacts


def _groups(addresses, k):
    by_shape = {}
    for a in addresses:
        if len(a) > 2 * k:
            by_shape.setdefault((a[:k], a[-k:]), []).append(a)
    return [g for g in by_shape.values() if len(g) > 1]


def _judge(members, saved, confidence):
    members = sorted(members, key=lambda c: c.first_seen)
    saved_here = [c for c in members if c.address in saved]
    valued = [c for c in members if c.moved_value and not c.only_dust_in]
    # A saved address only wins if the history doesn't say otherwise: a twin's owner can sign a proof or a
    # payment request (they hold its key), so a saved one that only ever sent dust, next to a contact that
    # moved real value, is a question for the person, never "the original".
    if len(saved_here) == 1 and (saved_here[0] in valued or not valued):
        original = saved_here[0]
        fakes = [c for c in members if c is not original]
    elif len(saved_here) == 1:
        return Finding(confidence, "ask", None, [], members)
    else:
        valued = [c for c in members if c.moved_value and not c.only_dust_in]
        dusty = [c for c in members if c.only_dust_in]
        if len(valued) == 1 and dusty:
            original, fakes = valued[0], dusty
        else:
            return Finding(confidence, "ask", None, [], members)
    delays = {f.address: ((f.first_in or f.first_seen) - original.first_seen).total_seconds() for f in fakes}
    victim = any(f.n_out > 0 for f in fakes)
    return Finding(confidence, "fake", original, fakes, members, delays, victim)


def find_lookalikes(transfers, saved_contacts=frozenset(), bait_tokens=frozenset()):
    """All look-alike groups in a history, high-confidence (4+4) first, then low-confidence (3+3) ones
    that aren't already part of a high-confidence group."""
    contacts = build_contacts(transfers, bait_tokens)
    findings, used = [], set()
    for k, conf in ((4, "high"), (3, "low")):
        for group in _groups([a for a in contacts if a not in used], k):
            f = _judge([contacts[a] for a in group], set(saved_contacts), conf)
            findings.append(f)
            used.update(group)
    return findings
