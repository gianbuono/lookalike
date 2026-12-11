"""Check one address against a wallet's history: a known contact, a fake of one, or unknown."""
from .detect import build_contacts, find_lookalikes
from .twinscore import score_address


def _shared(a, b):
    p = 0
    while p < min(len(a), len(b)) and a[p] == b[p]:
        p += 1
    q = 0
    while q < min(len(a), len(b)) - p and a[-1 - q] == b[-1 - q]:
        q += 1
    return p, q


def check_address(transfers, address, saved_contacts=frozenset(), bait_tokens=frozenset(), graph=None, known_twin=None):
    """Return {"verdict": "fake" | "known" | "unknown", ..., "twin_score": {...}} for `address` as seen from this
    history. The rules give the verdict; the Twin Score adds its probability and reasons, and when the rules
    don't know an address but the score's evidence is strong (forgery, the attack graph), it becomes "fake".
    `known_twin(address)` -> {"imitates", "targets"} or None: the tracker's memory of every twin it caught. A known
    twin is a fake even when it has left this wallet's recent history (or never was in it)."""
    r = _rule_verdict(transfers, address, saved_contacts, bait_tokens)
    s = score_address(transfers, address, graph=graph, saved_contacts=saved_contacts, bait_tokens=bait_tokens)
    r["twin_score"] = s
    # The score overrides "unknown", and also a "known" the person didn't save themselves: a history can be
    # made to look like dealings (forged entries, bait tokens), and a twin-level score has the evidence.
    if s["level"] == "twin" and (r["verdict"] == "unknown" or (r["verdict"] == "known" and not r.get("saved"))):
        r.update(verdict="fake", imitates=s["imitates"], confidence="high", delay_s=None, paid_before=False,
                 reason="; ".join(s["reasons"][:2]))
    t = known_twin(address) if known_twin and r["verdict"] != "fake" else None     # even if saved: like the extension
    if t:
        n = t.get("targets") or 0
        r.update(verdict="fake", imitates=t.get("imitates"), confidence="high", delay_s=None, known_twin=True, targets=n,
                 paid_before=bool(r.get("sent_to")),
                 reason=f"is a known twin: Lookalike's attack tracker caught it planting bait in {n} wallet{'s' if n != 1 else ''}")
    return r


def _rule_verdict(transfers, address, saved_contacts, bait_tokens):
    contacts = build_contacts(transfers, bait_tokens)
    findings = find_lookalikes(transfers, saved_contacts, bait_tokens)

    for f in findings:
        if f.verdict == "fake" and any(x.address == address for x in f.fakes):
            fake = next(x for x in f.fakes if x.address == address)
            return {"verdict": "fake", "imitates": f.original.address, "confidence": f.confidence,
                    "delay_s": f.delays_s.get(address), "paid_before": bool(fake.sent_to_it),
                    "reason": "only ever sent dust, appeared after the contact it copies"}

    # Two addresses with the same start and end that both moved value: a twin sending a little more than dust
    # can look like a contact. Never "known": the person is told it looks like another address they deal with.
    # (An address this wallet has paid stays known: the copy is the one it never paid.)
    for f in findings:
        me = next((x for x in f.members if x.address == address), None)
        if f.verdict == "ask" and me and not me.n_out and address not in saved_contacts:
            others = [x.address for x in f.members if x.address != address]
            return {"verdict": "unknown", "lookalike_of": others, "confidence": f.confidence}

    c = contacts.get(address)
    if address in saved_contacts and c and c.only_dust_in and not c.moved_value:
        # Saved (or "verified" by a signature, which a twin's owner can give) yet it only ever sent dust, and it
        # copies someone this wallet really paid: that's the twin pattern, whatever it was saved as.
        for x in contacts.values():
            if x.address != address and x.moved_value and not x.only_dust_in:
                p, q = _shared(address, x.address)
                if p >= 3 and q >= 3:
                    return {"verdict": "fake", "imitates": x.address, "confidence": "high" if p >= 4 and q >= 4 else "low",
                            "delay_s": None, "paid_before": False,
                            "reason": "only ever sent dust, and copies a contact you really paid (it was saved, but "
                                      "a twin's owner can sign for it)"}
    if address in saved_contacts or (c and c.moved_value and not c.only_dust_in):
        return {"verdict": "known", "sent_to": c.n_out if c else 0, "received_from": c.n_in if c else 0,
                "last_seen": c.last_seen.isoformat() if c else None,
                "saved": address in saved_contacts}

    real = [x.address for x in contacts.values() if x.moved_value and not x.only_dust_in] + \
           [s for s in saved_contacts if s not in contacts]
    for r in real:
        p, q = _shared(address, r)
        if p >= 3 and q >= 3 and address != r:
            return {"verdict": "fake", "imitates": r, "confidence": "high" if p >= 4 and q >= 4 else "low",
                    "delay_s": None, "paid_before": bool(c and c.sent_to_it),
                    "reason": f"copies the first {p} and last {q} characters of a real contact"}

    # Not a contact in what we read. If it only ever sent dust, that's how twins are planted: the contact it
    # copies may simply be older than the transfers read.
    return {"verdict": "unknown", "dust_only": bool(c and c.only_dust_in and not c.moved_value)}
