"""The extension's address guard (#19): one answer for an address copied or pasted anywhere.

It answers against all the wallets this browser protects at once, and says which wallet it concerns:
  - one of your own wallets
  - a known twin in the attack graph (no wallet needed: the bots' own addresses)
  - a program, not a person (with its contract check)
  - per wallet: a twin of one of its contacts, a contact, or a suspicious address (Twin Score)
  - otherwise unknown

Levels: "block" (a twin), "warn" (suspicious, a program), "ok" (yours or a contact), "info" (unknown). The label
is short enough for a badge on an input field; the detail is the sentence behind it.
"""

MAX_WALLETS = 5


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


def guard(address, wallets, contacts, *, history, check, known_twin=None, contract=None, names=None, verified=None):
    """`history(wallet)` -> transfers; `check(transfers, address, saved)` -> check_address result;
    `known_twin(address)` -> {"imitates", "targets"} or None; `contract(address)` -> contract check or
    {"program": False}; `names` -> {wallet: label} the person chose (e.g. "Phantom")."""
    wallets = [w for w in dict.fromkeys(wallets or []) if w][:MAX_WALLETS]
    names = names or {}

    def wname(w):
        return names.get(w) or f"wallet {_short(w)}"

    if address in wallets:
        return {"address": address, "kind": "own", "level": "ok", "label": f"Your {wname(address)}",
                "detail": "This is one of the wallets this browser protects.", "wallet": address}

    # A known twin is checked before "verified": a twin's owner holds its key, so they can sign a proof too.
    if known_twin:
        t = known_twin(address)
        if t:
            imit = f" It copies {_short(t['imitates'])}." if t.get("imitates") else ""
            return {"address": address, "kind": "known_twin", "level": "block",
                    "label": f"Known twin{' of ' + _short(t['imitates']) if t.get('imitates') else ''}",
                    "detail": f"Lookalike's attack tracker caught this address planting bait in {t.get('targets', 0)} "
                              f"wallets.{imit} Don't send to it.", "imitates": t.get("imitates")}

    if verified and address in verified:      # proved by its owner's signature (#39)
        who = verified[address] or "a contact"
        return {"address": address, "kind": "verified", "level": "ok", "label": f"Verified · {who}",
                "detail": f"{who} proved this address is theirs by signing with it. Still check you sent the "
                          "request to the right person."}

    if contract:
        try:
            c = contract(address)
        except Exception:
            c = {"program": False}
        if c.get("program"):
            name = c.get("name") or "a program Lookalike doesn't know"
            return {"address": address, "kind": "program", "level": "warn" if c.get("level") != "clear" else "info",
                    "label": f"A program: {c.get('name') or _short(address)}",
                    "detail": f"This is {name}, a smart contract, not a person's wallet. Money sent straight to it "
                              "is usually lost. " + " ".join(c.get("reasons") or []), "contract": c}

    best = None
    for w in wallets:
        try:
            r = check(history(w), address, frozenset(contacts.get(w) or []))
        except Exception:
            continue
        s = r.get("twin_score") or {}
        if r["verdict"] == "fake":
            return {"address": address, "kind": "twin", "level": "block",
                    "label": f"Copy of {_short(r['imitates'])}, a contact of your {wname(w)}",
                    "detail": f"It imitates {_short(r['imitates'])}: it {r.get('reason', 'only ever sent dust')}. "
                              "Use the real contact, and never copy addresses from your history.",
                    "imitates": r["imitates"], "wallet": w, "twin_score": s}
        if r["verdict"] == "unknown" and r.get("lookalike_of") and (best is None or best["level"] == "ok"):
            o = r["lookalike_of"][0]
            best = {"address": address, "kind": "suspicious", "level": "warn",
                    "label": f"Looks like {_short(o)}", "imitates": o,
                    "detail": f"Same start and end as {_short(o)}, an address your {wname(w)} deals with. One of them "
                              "may be a planted copy: confirm which one is theirs.", "wallet": w, "twin_score": s}
        if r["verdict"] == "unknown" and r.get("dust_only") and best is None:
            best = {"address": address, "kind": "suspicious", "level": "warn",
                    "label": "Only ever sent you dust",
                    "detail": "That's how twins are planted; the contact it copies may be older than the history we "
                              "read. Confirm the address with the person directly.", "wallet": w, "twin_score": s}
        if r["verdict"] == "known" and (best is None or best["level"] != "warn"):
            how = "a saved contact" if r.get("saved") else f"paid {r.get('sent_to', 0)}× before"
            best = {"address": address, "kind": "contact", "level": "ok",
                    "label": f"Your contact · {wname(w)}", "detail": f"A contact of your {wname(w)}: {how}.",
                    "wallet": w, "twin_score": s}
        elif s.get("level") == "suspicious":
            best = {"address": address, "kind": "suspicious", "level": "warn",
                    "label": f"Suspicious · Twin Score {s.get('score')}",
                    "detail": "It " + "; it ".join(s.get("reasons") or ["shows warning signs"]) +
                              ". Confirm it with the person directly.", "wallet": w, "twin_score": s}
    if best:
        return best
    return {"address": address, "kind": "unknown", "level": "info", "label": "Unknown address",
            "detail": ("It isn't in the recent history we read for your wallets, and it doesn't copy any contact in it. "
                       if wallets else "Add your wallet in the extension to compare it with your contacts. ") +
                      "Confirm it with the person directly."}
