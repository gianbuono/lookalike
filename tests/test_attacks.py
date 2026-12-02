import json
import pathlib

from lookalike.attacks import Runner, Tracker

FIX = json.loads((pathlib.Path(__file__).parent / "fixtures" / "poisoned_wallet.json").read_text())
SOL = "11111111111111111111111111111111"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def row(frm, to, amount="0.00001", token=SOL, symbol="SOL", at="2026-12-02T10:00:00Z", tx=None):
    return {"from_address": frm, "to_address": to, "amount": amount, "token_address": token, "symbol": symbol,
            "block_timestamp": at, "tx_hash": tx or f"tx-{frm[:4]}-{to[:4]}-{amount}-{at}"}


def test_target_history_yields_fakes_and_attempts():
    t = Tracker()
    t.ingest_target(FIX["wallet"], FIX["transfers"])
    assert len(t.fakes) == 24 and len(t.fakes_todo) == 24
    assert all(i["imitates"] for i in t.fakes.values())
    s = t.snapshot()
    assert s["stats"]["attempts"] >= 24 and s["stats"]["targets"] == 1 and s["stats"]["victims"] == 0
    assert s["stream"][0]["at"] >= s["stream"][-1]["at"]


def test_fake_history_finds_targets_and_payment_back():
    t = Tracker()
    fake, real = "FAKEaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaXYZ1", "FAKEbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbXYZ1"
    t._know_fake(fake, real)
    rows = [
        row(fake, "VictimA", at="2026-12-01T10:00:00Z"),               # dust to A
        row(fake, "TargetB", at="2026-12-01T10:01:00Z"),               # dust to B
        row("VictimA", fake, amount="250", token=USDC, symbol="USDC", at="2026-12-02T09:00:00Z"),  # A pays
        row("Funder", fake, amount="0.01", at="2026-12-01T09:59:00Z"),  # attacker funds fees: not a victim
        row(fake, "Collector", amount="249.9", token=USDC, symbol="USDC", at="2026-12-02T09:01:00Z"),
        row(fake, "NextFake", amount="0.5", at="2026-12-01T09:00:00Z"),  # SOL sweep: not an attempt
    ]
    cands = t.ingest_fake(fake, rows)
    assert [c["victim"] for c in cands] == ["VictimA"]
    targets = {a["target"] for a in t.attempts.values()}
    assert {"VictimA", "TargetB"} <= targets and "NextFake" not in targets
    p = t.record_payment(cands[0], 250.0)
    s = t.snapshot()
    assert p and s["stats"]["victims"] == 1 and s["stats"]["lost_usd"] == 250.0
    assert any(a["paid"] for a in s["stream"] if a["target"] == "VictimA")


def test_worthless_payments_are_not_victims():
    t = Tracker()
    t._know_fake("F", "R")
    junk = {"victim": "V", "fake": "F", "token": "JunkMint", "amount": "1000", "tx": "x", "at": "2026"}
    assert t.record_payment(junk, None) is None and t.record_payment(dict(junk, tx="y"), 0.001) is None
    assert t.snapshot()["stats"]["victims"] == 0


class FakeCG:
    def __init__(self):
        self.calls = 0

    def wallet_transfers(self, wallet, max_pages=1, stop_before=None):
        self.calls += 1
        return FIX["transfers"] if wallet == FIX["wallet"] else []

    def get(self, path, ttl=0, **params):
        self.calls += 1
        return {}


def test_runner_respects_budget_and_saves(tmp_path):
    cg = FakeCG()
    r = Runner(cg, budget_left=lambda calls: 10_000, path=tmp_path / "a.json", daily_calls=3, reserve=6000)
    assert r.step().startswith("target")           # the seed wallet: finds the 24 fakes
    r.step(); r.step()
    assert r.step() == "resting"                    # its own daily cap
    r.save()
    again = Runner(cg, budget_left=lambda calls: 10_000, path=tmp_path / "a.json")
    assert len(again.t.fakes) == 24
    low = Runner(FakeCG(), budget_left=lambda calls: 5_000, path=tmp_path / "b.json")
    assert low.step() == "resting"                  # the app's budget is close: visitors come first
