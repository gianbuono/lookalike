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


def paid_back(bait_first=False, received=1.0):
    """9 Dec: the real address pays the victim, the twin dusts it a minute later, the victim "pays back" the twin."""
    SOL = "11111111111111111111111111111111"
    t = T0
    rx = {"sig": "rx", "at": t + (300 if bait_first else 0), "signers": [R], "out": [], "in": [(R, SOL, "SOL", received)]}
    bait = {"sig": "d0", "at": t + 71 - (0 if not bait_first else 0), "signers": [T], "out": [],
            "in": [(T, USDT, "USDT", 0.0001)]}
    loss = {"sig": "loss", "at": t + 664, "signers": [V], "out": [(T, USDT, "USDT", 1800.0)], "in": []}
    return {"rx": rx, "d0": bait, "loss": loss}


def test_the_copy_the_address_that_paid_you_trap_is_written_up():
    case, why = run(paid_back())
    assert why is None, why
    assert [e["kind"] for e in case["timeline"]] == ["received", "dust", "loss"]
    assert case["headline"].endswith("a twin of the address that had just paid it")
    assert case["real_label"] == "the address that paid this wallet" and "paid this wallet 1 SOL" in case["story"]
    r = replay.replay(case)
    assert r["steps"][r["stop"]]["blocked"]                           # Lookalike's own check stops the send


def test_paid_back_needs_the_bait_after_the_real_payment_and_real_value():
    assert run(paid_back(bait_first=True))[0] is None                 # the bait came before anyone paid them
    assert run(paid_back(received=0.001))[0] is None                  # the "payment" from the real one was dust


def test_several_payments_to_the_same_twin_are_one_case():
    SOL = "11111111111111111111111111111111"
    txs = paid_back()
    txs["loss2"] = {"sig": "loss2", "at": T0 + 687, "signers": [V], "out": [(T, SOL, "SOL", 0.999617)], "in": []}
    def rpc(method, params):
        if method == "getSignaturesForAddress":
            return [{"signature": s} for s in reversed(list(txs)) if s != "loss2"]
        return params[0]
    pay = {"tx": "loss2", "victim": V, "twin": T, "imitates": R, "usd": 59.9, "seen": "2026-12-08T22:36:00+00:00",
           "group": [{"tx": "loss", "usd": 1803.07}, {"tx": "loss2", "usd": 59.9}]}
    case, why = autocases.build(pay, rpc, lambda sig, wallet: txs[sig], replay.replay, pause=0)
    assert why is None, why
    assert case["headline"].startswith("1,800 USDT and 0.9996 SOL sent to a twin")
    assert case["loss"]["usd"] == 1863 and case["loss"]["symbol"] == "USDT"
    assert [e["kind"] for e in case["timeline"]] == ["received", "dust", "loss", "loss"]
    assert replay.replay(case)["stop"] == 2                          # blocked at the first of the two


def test_the_case_job_writes_one_case_for_a_group_and_lists_it_once(monkeypatch, tmp_path):
    from lookalike import api, db as dbmod
    d = dbmod.DB(str(tmp_path / "t.db"))
    from lookalike.attacks import Tracker
    Tracker(d)                                                       # creates the payments table
    for tx, at, usd in (("a", "2026-12-07T11:44:39Z", 1803.07), ("b", "2026-12-07T11:45:02Z", 59.9)):
        d.run("INSERT INTO payments (tx, at, victim, twin, imitates, token, symbol, amount, usd, verified, seen) "
              "VALUES (?,?,?,?,?,'t','X','1',?,1,'now')", (tx, at, V, T, R, usd))
    monkeypatch.setattr(dbmod, "get", lambda: d)
    seen = []
    def fake_build(p, *a, **k):
        seen.append(p)
        return {"id": "auto-2026-12-07-Vic1", "date": "2026-12-07"}, None
    monkeypatch.setattr(autocases, "build", fake_build)
    api.build_cases(limit=5)
    assert len(seen) == 1 and seen[0]["tx"] == "b" and [g["tx"] for g in seen[0]["group"]] == ["a", "b"]
    assert [c["id"] for c in api._auto_cases()] == ["auto-2026-12-07-Vic1"]
    api.build_cases(limit=5)
    assert len(seen) == 1                                            # written once
