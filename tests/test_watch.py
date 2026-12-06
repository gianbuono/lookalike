from lookalike.attacks import Tracker
from lookalike.db import DB
from lookalike.watch import NATIVE, Watcher, parse_tx

USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TWIN, REAL, VICTIM, OTHER, FUNDER = "TwinA" + "1" * 39, "TwinB" + "1" * 39, "Victim" + "1" * 38, "Other" + "1" * 39, "Fund" + "1" * 40


def tx(sig, keys, signers, pre, post, fee=5000, pre_tok=(), post_tok=(), err=None, t=1764600000):
    return {"blockTime": t, "transaction": {"signatures": [sig], "message": {
        "accountKeys": [{"pubkey": k, "signer": k in signers} for k in keys]}},
        "meta": {"err": err, "fee": fee, "preBalances": pre, "postBalances": post,
                 "preTokenBalances": [{"owner": o, "mint": m, "uiTokenAmount": {"uiAmount": a}} for o, m, a in pre_tok],
                 "postTokenBalances": [{"owner": o, "mint": m, "uiTokenAmount": {"uiAmount": a}} for o, m, a in post_tok]}}


PAY_USDC = tx("pay", [VICTIM, TWIN], [VICTIM], [10_000_000, 2_000_000], [9_995_000, 2_000_000],
              pre_tok=[(VICTIM, USDC, 300.0), (TWIN, USDC, 0.0)], post_tok=[(VICTIM, USDC, 50.0), (TWIN, USDC, 250.0)])
FUNDING = tx("fund", [FUNDER, TWIN], [FUNDER, TWIN], [1_000_000_000, 0], [982_995_000, 17_000_000])
BAIT = tx("bait", [TWIN, OTHER], [TWIN], [17_000_000, 5_000_000], [16_980_000, 5_010_000])
PAY_SOL = tx("paysol", [VICTIM, TWIN], [VICTIM], [3_000_000_000, 1_000_000], [1_999_995_000, 1_001_000_000])


def test_parse_token_payment_sol_payment_and_bait():
    p = parse_tx(PAY_USDC, TWIN)
    assert p["in"] == [(VICTIM, USDC, "USDC", 250.0)] and p["signers"] == [VICTIM]
    s = parse_tx(PAY_SOL, TWIN)
    assert s["in"][0][0] == VICTIM and abs(s["in"][0][3] - 1.0) < 1e-9          # the fee isn't counted as paid
    b = parse_tx(BAIT, TWIN)
    assert b["out"] == [(OTHER, NATIVE, "SOL", 0.00001)] and b["in"] == []


def watcher(sigs, txs):
    t = Tracker(DB(":memory:"))
    t._know_fake(TWIN, REAL)
    t.db.run("INSERT INTO twin_targets (twin, target) VALUES (?, ?)", (TWIN, VICTIM))
    t.db.run("INSERT INTO twin_targets (twin, target) VALUES (?, ?)", (TWIN, FUNDER))
    def rpc(method, params):
        if method == "getSignaturesForAddress":
            return [{"signature": s, "err": None} for s in sigs]
        return txs[params[0]]
    w = Watcher(t, rpc, price=lambda mint: 1.0 if mint == USDC else 140.0, rps=1000)
    w.check = w.read          # these tests are about reading a twin's transactions (the balance gate is tested below)
    return w


def test_a_victim_paying_the_twin_is_caught_and_valued():
    w = watcher(["pay"], {"pay": PAY_USDC})
    n, found = w.round()
    assert n == 1 and len(found) == 1 and found[0]["victim"] == VICTIM and found[0]["usd"] == 250.0
    assert w.t.snapshot()["stats"]["victims"] == 1


def test_the_twin_signing_its_own_funding_is_a_funder_not_a_victim():
    w = watcher(["fund"], {"fund": FUNDING})
    n, found = w.round()
    assert found == [] and FUNDER in w.t.funders() and w.t.payments() == []


def test_bait_going_out_feeds_the_stream_and_the_cursor_moves():
    w = watcher(["bait"], {"bait": BAIT})
    w.round()
    assert OTHER in w.t.targets_of(TWIN) and w.t.count("attempts") == 1
    assert w.t.twin(TWIN)["last_sig"] == "bait" and w.t.twin(TWIN)["backfilled"] == 1


def test_a_payment_from_someone_the_twin_never_baited_is_ignored():
    w = watcher(["pay"], {"pay": PAY_USDC})
    w.t.db.run("DELETE FROM twin_targets WHERE target=?", (VICTIM,))
    assert w.round()[1] == []


def test_a_wallet_paying_the_twin_three_times_means_it_was_the_real_address():
    pays = {f"pay{i}": dict(PAY_USDC, transaction={**PAY_USDC["transaction"], "signatures": [f"pay{i}"]}) for i in range(3)}
    w = watcher(list(pays), pays)
    n, found = w.round()
    assert found == [] and w.t.twin(TWIN) is None and w.t.twin(REAL)["imitates"] == TWIN and w.t.payments() == []


def test_twins_with_a_payment_are_rechecked_first():
    w = watcher([], {})
    w.t._know_fake("Busy" + "1" * 40, "Busy" + "2" * 40)
    w.t.db.many("INSERT INTO twin_targets (twin, target) VALUES (?, ?)", [("Busy" + "1" * 40, f"t{i}") for i in range(9)])
    w.t.db.run("UPDATE twins SET paid=1 WHERE address=?", (TWIN,))
    assert w.queue()[0]["address"] == TWIN


def test_a_long_round_reports_its_progress_as_it_goes():
    # QA (5 Dec): with 6,811 twins a pass never finished between deploys, so the status was never written
    from lookalike.watch import Watcher
    class T:
        def __init__(self):
            self.meta = []
            self.db = type("D", (), {"meta_set": lambda _s, k, v: self.meta.append(v)})()
    t = T()
    w = Watcher.__new__(Watcher)
    w.t = t
    w.queue = lambda: [{"address": f"tw{i}"} for i in range(45)]
    w.check = lambda twin: []
    n, found = w.round()
    assert n == 45 and [m["twins"] for m in t.meta] == [20, 40, 45]
    assert t.meta[0]["done"] is False and t.meta[-1]["done"] is True and t.meta[-1]["of"] == 45



def test_only_a_balance_move_beyond_bait_triggers_reading_the_twin():
    # 5 Dec: one read per twin (its balances); its transactions only when money moved
    from solders.keypair import Keypair
    t = Tracker(DB(":memory:"))
    t._know_fake(str(Keypair().pubkey()), str(Keypair().pubkey()))       # real keys: its token accounts are derived
    bal = {"sol": 0.5, "usdc": 2.0, "usdt": 0.0}
    calls = []
    def rpc(method, params):
        calls.append(method)
        if method == "getMultipleAccounts":
            acct = lambda amt: {"data": {"parsed": {"info": {"tokenAmount": {"uiAmount": amt}}}}}
            return {"value": [{"lamports": int(bal["sol"] * 1e9)}, acct(bal["usdc"]), acct(bal["usdt"])]}
        return []
    w = Watcher(t, rpc, price=lambda m: 1.0, rps=1000)
    w.round()                                            # first visit: the baseline
    bal["usdc"] = 1.995                                  # five baits of 0.001: nothing to read
    w.round()
    assert "getSignaturesForAddress" not in calls and calls.count("getMultipleAccounts") == 2
    bal["usdt"] = 1595.0                                 # a payment arrived
    w.round()
    assert "getSignaturesForAddress" in calls


def _balance_watcher(bal):
    from solders.keypair import Keypair
    t = Tracker(DB(":memory:"))
    twin, real = str(Keypair().pubkey()), str(Keypair().pubkey())
    t._know_fake(twin, real)
    def rpc(method, params):
        if method == "getMultipleAccounts":
            acct = lambda amt: {"data": {"parsed": {"info": {"tokenAmount": {"uiAmount": amt}}}}}
            return {"value": [{"lamports": int(bal["sol"] * 1e9)}, acct(bal["usdc"]), acct(bal["usdt"])]}
        return []
    return Watcher(t, rpc, price=lambda m: 1.0, rps=1000), twin, real


def test_a_twin_holding_an_exchange_balance_on_two_visits_is_cleared_and_the_pair_flipped():
    # 6 Dec: a ~$98M wallet transacting every few seconds was recorded as the twin of the bot's empty copy
    bal = {"sol": 252_390.0, "usdc": 13_000.0, "usdt": 30_000_000.0}
    w, twin, real = _balance_watcher(bal)
    w.round()                                            # first visit: big, but one sighting isn't enough
    assert w.t.twin(twin)
    w.round()                                            # still big, nothing stolen found on it
    assert not w.t.twin(twin) and twin in w.t.cleared()
    assert w.t.twin(real)["imitates"] == twin            # the empty one is learned as the twin instead


def test_a_twin_big_only_once_or_with_a_payment_on_record_stays():
    bal = {"sol": 0.5, "usdc": 0.0, "usdt": 2_000_000.0}     # a fresh theft landed
    w, twin, real = _balance_watcher(bal)
    w.round()
    bal["usdt"] = 0.0                                    # drained: it was a twin all along
    w.round()
    assert w.t.twin(twin)
    bal["usdt"] = 2_000_000.0
    w.round()
    w.t.db.run("INSERT INTO payments (tx, at, victim, twin, imitates, token, symbol, amount, usd, verified, seen) "
               "VALUES ('p','2026-12-06',?,?,?,'t','USDT','2000000',2000000,1,'now')", ("V" * 44, twin, real))
    w.round()                                            # big twice, but a theft is recorded on it
    assert w.t.twin(twin)


def test_heal_clears_a_twin_last_seen_holding_an_exchange_balance():
    import json
    w, twin, real = _balance_watcher({"sol": 0, "usdc": 0, "usdt": 0})
    w.t.db.run("UPDATE twins SET watch_bal=? WHERE address=?",
               (json.dumps({"sol": 252_390.0, "usdc": 13_000.0, "usdt": 30_000_000.0}), twin))
    assert w.t.heal()["cleared"] == 1
    assert not w.t.twin(twin) and w.t.twin(real)["imitates"] == twin
