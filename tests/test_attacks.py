import json
import pathlib

from lookalike.attacks import Runner, Tracker
from lookalike.db import DB

FIX = json.loads((pathlib.Path(__file__).parent / "fixtures" / "poisoned_wallet.json").read_text())
SOL = "11111111111111111111111111111111"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def mem():
    return DB(":memory:")


def row(frm, to, amount="0.00001", token=SOL, symbol="SOL", at="2026-12-02T10:00:00Z", tx=None):
    return {"from_address": frm, "to_address": to, "amount": amount, "token_address": token, "symbol": symbol,
            "block_timestamp": at, "tx_hash": tx or f"tx-{frm[:4]}-{to[:4]}-{amount}-{at}"}


def test_target_history_yields_fakes_and_attempts():
    t = Tracker(mem())
    t.ingest_target(FIX["wallet"], FIX["transfers"])
    assert t.count("twins") == 24 and t.queue_len("fake") == 24
    assert all(r["imitates"] for r in t.db.all("SELECT imitates FROM twins"))
    s = t.snapshot()
    assert s["stats"]["attempts"] >= 24 and s["stats"]["targets"] == 1 and s["stats"]["victims"] == 0
    assert s["stream"][0]["at"] >= s["stream"][-1]["at"]


def test_fake_history_finds_targets_and_payment_back():
    t = Tracker(mem())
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
    targets = {r["target"] for r in t.db.all("SELECT target FROM attempts")}
    assert {"VictimA", "TargetB"} <= targets and "NextFake" not in targets
    p = t.record_payment(cands[0], 250.0)
    s = t.snapshot()
    assert p and s["stats"]["victims"] == 1 and s["stats"]["lost_usd"] == 250.0
    assert any(a["paid"] for a in s["stream"] if a["target"] == "VictimA")
    assert t.twin(fake)["paid"] == 1


def test_worthless_payments_are_not_victims():
    t = Tracker(mem())
    t._know_fake("F", "R")
    junk = {"victim": "V", "fake": "F", "imitates": "R", "token": "JunkMint", "symbol": "J", "amount": "1000",
            "tx": "x", "at": "2026", "seen": "x"}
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


def test_runner_respects_budget_and_the_database_keeps_everything(tmp_path):
    cg, path = FakeCG(), tmp_path / "l.db"
    r = Runner(cg, budget_left=lambda calls: 10_000, db=DB(path), daily_calls=3, reserve=6000)
    assert r.step().startswith("target")           # the seed wallet: finds the 24 fakes
    r.step(); r.step()
    assert r.step() == "resting"                    # its own daily cap
    again = Runner(cg, budget_left=lambda calls: 10_000, db=DB(path))   # a restart: nothing lost
    assert again.t.count("twins") == 24 and again.t.db.meta_get("calls") == 3
    low = Runner(FakeCG(), budget_left=lambda calls: 5_000, db=mem())
    assert low.step() == "resting"                  # the app's budget is close: visitors come first


def test_old_json_state_is_imported_once(tmp_path):
    old = tmp_path / "attacks.json"
    old.write_text(json.dumps({
        "fakes": {"F1": {"imitates": "R1", "targets": ["T1", "T2"], "read_at": 1.0, "newest": "2026", "paid": False}},
        "attempts": {"tx1:T1": {"tx": "tx1", "target": "T1", "fake": "F1", "imitates": "R1", "at": "2026-12-01",
                                "symbol": "SOL", "amount": "0.00001", "delay_s": 5, "seen": "x"}},
        "targets_done": ["T1"], "funders": {"FU": {"fake": "F1", "tx": "tx9", "at": "2026"}},
        "payments": {"tx9": {"victim": "FU"}}, "fakes_todo": ["F2"], "targets_todo": ["T3"], "calls": 181}))
    t = Tracker(mem())
    assert t.import_json(old) and not t.import_json(old)        # once
    assert t.count("twins") == 1 and t.targets_of("F1") == {"T1", "T2"} and t.funders() == {"FU"}
    assert t.queue_len("fake") == 1 and t.queue_len("target") == 1 and t.payments() == []
    assert t.db.meta_get("calls") == 181 and t.snapshot()["stats"]["attempts"] == 1


def test_database_cache_expires(monkeypatch):
    import lookalike.db as dbm
    d = mem()
    d.cache_put("k", 60, {"a": 1})
    assert d.cache_get("k") == {"a": 1}
    now = dbm.time.time()
    monkeypatch.setattr(dbm.time, "time", lambda: now + 61)
    assert d.cache_get("k") is None


# 28 Nov 2026: the tracker's first "victim" was the attacker funding its own twin. The fake co-signed the
# transaction (0.017 SOL in, then 0.001173 USDC of bait out to a target). Real data from the Solana node.
FUNDING_TX = "5p1UrNVRMUZv4adRszQfCLgitXeauF246whVYN339vF5Lzfw8Xumprqk2cBu7CGCWnmG7yWVCWr8SoiLc5bzsbEi"
FUNDER = "7TgUg5Uv3nbJtMazuiZR8mmWbbnx7J4p9oaxvRQ8VLoY"
TWIN = "2NW78CbDRFdNGBvqzFMfcogEwgqn95kWHcQv2wVdP8rn"
REAL = "2NW7G6ykHGzExi9t9gsWuiZKLaYitbAofagq4wV2P8rn"
SIGNERS = {FUNDING_TX: [FUNDER, TWIN, "25tTwiqunmzQvLXTB4zydzL1G8xsjJosc7H2pEyyucmh"],
           "victim-tx": ["VictimWallet"]}


def funding_candidate():
    return {"at": "2026-11-28T05:56:59Z", "victim": FUNDER, "fake": TWIN, "imitates": REAL,
            "token": SOL, "symbol": "SOL", "amount": "0.01697156", "tx": FUNDING_TX, "seen": "x"}


class PriceCG(FakeCG):
    def get(self, path, ttl=0, **params):
        self.calls += 1
        mint = path.rsplit("/", 1)[-1]
        return {"data": {"attributes": {"token_prices": {mint: "72.5"}}}}


def runner(signers=SIGNERS.get):
    r = Runner(PriceCG(), lambda c: 10_000, mem(), signers=signers)
    r.t._know_fake(TWIN, REAL)
    return r


def test_a_payment_the_fake_cosigned_is_the_attacker_not_a_victim():
    r = runner()
    assert r._value(funding_candidate()) is None
    s = r.snapshot()
    assert s["stats"]["victims"] == 0 and s["stats"]["funders"] == 1 and FUNDER in r.t.funders()
    # the funder is no longer counted as a target, and its later payments to the twin aren't candidates
    r.t._attempt(row(TWIN, FUNDER), TWIN, REAL, FUNDER, None)
    assert all(a["target"] != FUNDER for a in r.snapshot()["stream"])
    assert r.t.ingest_fake(TWIN, [row(TWIN, FUNDER), row(FUNDER, TWIN, amount="0.5")]) == []
    assert r.graph().funders == {FUNDER}


def test_a_payment_signed_only_by_the_victim_counts():
    r = runner()
    p = r._value(dict(funding_candidate(), victim="VictimWallet", tx="victim-tx", amount="2"))
    assert p and p["verified"] and p["usd"] == 145.0 and r.snapshot()["stats"]["victims"] == 1


def test_node_unavailable_keeps_the_candidate_for_later():
    def down(sig):
        raise RuntimeError("node down")
    r = runner(down)
    assert r._value(funding_candidate()) is None and len(r.t.pending()) == 1 and r.t.payments() == []
    r.signers = SIGNERS.get
    r.retry_pending()
    assert r.t.pending() == [] and FUNDER in r.t.funders()
