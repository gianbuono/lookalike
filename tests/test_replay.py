from lookalike.replay import load, replay

CASES = load()


def test_gate_replay_blocks_the_first_payment_to_the_twin():
    r = replay(CASES["gate-2025-11-17"])
    steps = r["steps"]
    stop = steps[r["stop"]]
    assert stop["kind"] == "test" and stop["at"].startswith("2025-11-17T10:32:58")
    assert stop["blocked"] and stop["verdict"] == "fake" and stop["level"] == "twin" and stop["score"] >= 95
    assert all(s["happened"] for s in steps[:r["stop"]]) and not any(s["happened"] for s in steps[r["stop"]:])
    assert not steps[0]["twin_known"] and "score" not in steps[0]          # before the twin exists
    first_dust = next(s for s in steps if s["kind"] == "dust")
    assert first_dust["twin_known"] and first_dust["level"] == "twin"       # flagged the moment it's planted


def test_cryptocom_replay_sees_the_forgery_then_blocks():
    r = replay(CASES["cryptocom-2025-12-03"])
    forged = next(s for s in r["steps"] if s["kind"] == "forged")
    assert any("SՕԼ" in x for x in forged["reasons"])
    assert r["steps"][r["stop"]]["kind"] == "loss" and r["steps"][r["stop"]]["blocked"]
