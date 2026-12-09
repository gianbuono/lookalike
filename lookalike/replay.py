"""Replay a verified case (web/cases.json): what Lookalike would have said about the twin at every step.

Each step's answer uses only the victim's history up to and including that step, with the same Twin Score
and recipient check as the live app. The replay stops being "what happened" at the first payment to the
twin: that is where Lookalike's send check blocks it. No CoinGecko or network calls: the timeline is the
verified on-chain data in the case file.
"""
import json
import pathlib
from datetime import datetime
from decimal import Decimal

from .check import check_address
from .detect import Transfer
from .twinscore import score_address

CASES = pathlib.Path(__file__).resolve().parent.parent / "web" / "cases.json"
SOL = "11111111111111111111111111111111"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
TO_TWIN = {"test", "loss"}


def load():
    return {c["id"]: c for c in json.loads(CASES.read_text())["cases"]}


def history(case, until=None, include=False):
    """The victim's transfers with the real and the fake address: before `until` (ISO time), or up to and
    including it when `include`."""
    out = []
    for e in case["timeline"]:
        if until is not None and (e["at"] > until if include else e["at"] >= until):
            break
        token = e.get("token") or (SOL if e["symbol"] == "SOL" else USDT)
        direction, cp = {"real": ("out", case["real"]), "received": ("in", case["real"]), "dust": ("in", case["fake"]),
                         "forged": ("out", case["fake"]), "test": ("out", case["fake"]),
                         "loss": ("out", case["fake"])}[e["kind"]]
        out.append(Transfer(direction, cp, token, e["symbol"], Decimal(e["amount"]), datetime.fromisoformat(e["at"]),
                            e["sig"]))
    return out


def replay(case):
    """[{step, at, kind, text, amount, symbol, sig, twin_known, score, level, reasons, verdict, blocked, happened}]"""
    steps, twin_seen, blocked_at = [], False, None
    for i, e in enumerate(case["timeline"]):
        if e["kind"] in TO_TWIN and blocked_at is None and twin_seen:
            # The user is about to pay the twin: this is the check Lookalike runs on the recipient.
            before = history(case, e["at"])
            v = check_address(before, case["fake"])
            s = v["twin_score"]
            blocked_at = i
            steps.append(dict(_base(i, e), twin_known=True, score=s["score"], level=s["level"], reasons=s["reasons"],
                              verdict=v["verdict"], blocked=v["verdict"] == "fake", happened=False))
            continue
        twin_seen = twin_seen or e["kind"] in ("dust", "forged")
        row = dict(_base(i, e), twin_known=twin_seen, blocked=False, happened=blocked_at is None)
        if twin_seen:
            upto = history(case, e["at"], include=True)
            s = score_address(upto, case["fake"])
            row.update(score=s["score"], level=s["level"], reasons=s["reasons"])
        steps.append(row)
    return {"id": case["id"], "headline": case["headline"], "real": case["real"], "fake": case["fake"],
            "real_label": case["real_label"], "stop": blocked_at, "steps": steps}


def _base(i, e):
    return {"step": i, "at": e["at"], "kind": e["kind"], "text": e["text"], "amount": e["amount"],
            "symbol": e["symbol"], "sig": e["sig"]}
