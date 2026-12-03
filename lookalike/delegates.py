"""Who holds a permission to move your tokens: enough to decide whether to keep it or revoke it.

A token approval names a delegate. That address is one of:
  - a known twin from the attack tracker: revoke now
  - a plain wallet (on the ed25519 curve): a person's key can move your tokens; rare on purpose, common in drains
  - an address a program controls (off the curve): the program is what you trusted. Known apps are named (a Jupiter
    limit order, a recurring buy); an unknown one gets its contract check
"""
from solders.pubkey import Pubkey

from .contract import NAMES


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


def who(delegate, rpc, known_twin=None, contract=None):
    """{"kind", "level", "label", "detail"} for the address holding a token permission."""
    if known_twin:
        t = known_twin(delegate)
        if t:
            return {"kind": "twin", "level": "block", "label": "A known twin: revoke now",
                    "detail": f"Lookalike's attack tracker caught this address planting bait in {t.get('targets', 0)} "
                              "wallets. It should never be allowed to move your tokens."}
    try:
        on_curve = Pubkey.from_string(delegate).is_on_curve()
    except Exception:
        on_curve = False
    if on_curve:
        return {"kind": "wallet", "level": "warn", "label": "A personal wallet",
                "detail": "Whoever holds this wallet's key can move these tokens. Apps almost never ask for this; "
                          "unless you gave it to someone you know, revoke it."}
    owner = None
    try:
        acc = (rpc("getAccountInfo", [delegate, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}])
               or {}).get("value")
        owner = acc and acc.get("owner")
    except Exception:
        pass
    if owner and owner in NAMES and owner not in ("11111111111111111111111111111111",):
        return {"kind": "app", "level": "ok", "label": f"An app: {NAMES[owner]}",
                "detail": f"Controlled by {NAMES[owner]}, a known program. Keep it if you set up something there "
                          "(an order, a recurring buy); revoke it if you didn't."}
    if owner and owner != "11111111111111111111111111111111":
        c = None
        if contract:
            try:
                c = contract(owner)
            except Exception:
                c = None
        extra = " ".join((c or {}).get("reasons") or [])
        risky = (c or {}).get("level") == "suspicious"
        return {"kind": "program", "level": "block" if risky else "warn",
                "label": "A recently updated program one key can change" if risky else "A program Lookalike doesn't know",
                "detail": f"Controlled by the program {_short(owner)}. {extra} Revoke it unless you know this app."}
    return {"kind": "unknown", "level": "warn", "label": "An address controlled by a program",
            "detail": "No program could be identified behind it. Revoke it unless you know why it's there."}
