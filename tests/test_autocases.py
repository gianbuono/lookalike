"""Cases the live tracker writes up: published only when every check passes (5 Dec)."""
from lookalike import autocases, replay

V, R, T = "Vic11111111111111111111111111111111111111111", "FzSVfSHtxP7YcQhq6ojSVbhKLphDJn7ucYETsBJMZ8v5", \
    "FzSVtJJLfyKX2FKmWCixzuW965g3q9n71Tra4xnaZ8v5"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
T0 = 1_793_000_000


def world(real_payments=3, bait_amount=0.001, victim_signs=True):
    """sig -> parsed transaction, oldest first: payments to R, bait from T two minutes later, then the loss."""
    txs, t = {}, T0
    for i in range(real_payments):
        txs[f"r{i}"] = {"sig": f"r{i}", "at": t, "signers": [V], "out": [(R, USDT, "USDT", 500.0)], "in": []}
        txs[f"d{i}"] = {"sig": f"d{i}", "at": t + 120, "signers": [T], "out": [], "in": [(T, USDT, "USDT", bait_amount)]}
        t += 86400
    txs["loss"] = {"sig": "loss", "at": t, "signers": [V] if victim_signs else [T], "out": [(T, USDT, "USDT", 1595.0)], "in": []}
    return txs


def run(txs):
    def rpc(method, params):
        if method == "getSignaturesForAddress":
            return [{"signature": s} for s in reversed(list(txs)) if s != "loss"]
        return params[0]
    pay = {"tx": "loss", "victim": V, "twin": T, "imitates": R, "usd": 1595.0, "seen": "2026-12-04T08:00:00+00:00"}
    return autocases.build(pay, rpc, lambda sig, wallet: txs[sig], replay.replay, pause=0)


def test_a_clear_case_is_written_up_with_a_timeline_and_the_stop():
    case, why = run(world())
    assert why is None and case["auto"] and case["fake"] == T and case["real"] == R
    assert [e["kind"] for e in case["timeline"]][-1] == "loss" and case["loss"]["amount"] == "1595"
    assert "FzSVtJ…Z8v5" in case["stop_text"] and "FzSVfS…Z8v5" in case["stop_text"]     # told apart


def test_anything_less_certain_is_never_published():
    assert run(world(real_payments=1))[0] is None                  # paid the real one only once
    assert run(world(bait_amount=5.0))[0] is None                  # the "twin" sent real value
    assert run(world(victim_signs=False))[0] is None               # the victim didn't sign the payment
