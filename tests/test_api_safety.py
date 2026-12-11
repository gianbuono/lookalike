"""Server input safety (QA round, 3 Dec)."""
import pytest
from fastapi import HTTPException


def test_portfolio_refresh_rejects_a_pattern_instead_of_an_address():
    # '%' used to reach "DELETE FROM cache WHERE key LIKE 'scan:%:%'" and wipe every wallet's cache
    from lookalike import api
    for bad in ("%", "_", "x' OR 1=1", "a" * 60):
        with pytest.raises(HTTPException):
            api.portfolio(bad, fresh=True)


def test_transaction_calls_are_never_refused_by_the_general_limit(monkeypatch):
    # QA round: a 429 on /api/tx/{sig} made the page say "nothing left your wallet" while it may have landed
    from fastapi.testclient import TestClient
    from lookalike import api
    monkeypatch.setattr(api._limits, "allow", lambda ip: False)
    c = TestClient(api.app)
    assert c.post("/api/tx/send", json={"transaction": "AA"}).status_code == 400     # judged, not rate-limited
    assert c.get("/api/scan/8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS").status_code == 429


def test_heavy_reads_have_their_own_tighter_limit(monkeypatch):
    from fastapi.testclient import TestClient
    from lookalike import api
    monkeypatch.setattr(api._heavy_limits, "allow", lambda ip: False)
    monkeypatch.setattr(api._heavy_limits, "retry_after", lambda ip: 60)
    c = TestClient(api.app)
    assert c.get("/api/sweep/8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS?to=x").status_code == 429


def test_an_ambiguous_send_is_reported_as_submitted_not_refused(monkeypatch):
    from fastapi.testclient import TestClient
    from lookalike import api, solana_tx
    monkeypatch.setattr(solana_tx, "require_signed", lambda b: "SIG")
    def down(b): raise solana_tx.NodeDown(solana_tx.BUSY_MSG)
    monkeypatch.setattr(solana_tx, "send_signed", down)
    monkeypatch.setattr(solana_tx, "rebroadcast", lambda *a, **k: None)
    r = TestClient(api.app).post("/api/tx/send", json={"transaction": "AA"})
    assert r.status_code == 200 and r.json() == {"signature": "SIG", "uncertain": True}


def test_clean_up_never_burns_a_fake_rated_token_that_still_sells(monkeypatch):
    from lookalike import api, jupiter
    def quote(mint, out, raw):
        if mint == "Sells":
            return {"outAmount": "50000000"}           # 0.05 SOL: worth keeping
        raise jupiter.NoRoute()
    monkeypatch.setattr(jupiter, "quote", quote)
    accts = [{"mint": "Sells", "amount": "5"}, {"mint": "Junk", "amount": "5"}, {"mint": "Empty", "amount": "0"}]
    burn, kept = api._unsellable(accts)
    assert [a["mint"] for a in burn] == ["Junk", "Empty"] and [a["mint"] for a in kept] == ["Sells"]
    assert "can still be sold" in kept[0]["reason"]


def test_large_bodies_are_refused_and_pages_cannot_be_framed():
    from fastapi.testclient import TestClient
    from lookalike import api
    c = TestClient(api.app)
    assert c.post("/api/tx/send", content=b"x" * (api.MAX_BODY + 1),
                  headers={"content-type": "application/json"}).status_code == 413
    r = c.get("/api/config")
    assert r.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_a_transaction_with_too_many_lookup_tables_is_not_read():
    import base64
    import pytest
    from solders.address_lookup_table_account import AddressLookupTableAccount
    from solders.hash import Hash
    from solders.instruction import AccountMeta, Instruction
    from solders.keypair import Keypair
    from solders.message import MessageV0
    from solders.pubkey import Pubkey
    from solders.signature import Signature
    from solders.transaction import VersionedTransaction
    from lookalike import signcheck
    payer, prog = Keypair().pubkey(), Pubkey.new_unique()
    keys = [Pubkey.new_unique() for _ in range(signcheck.MAX_LOOKUP_TABLES + 1)]
    tables = [AddressLookupTableAccount(Pubkey.new_unique(), [k]) for k in keys]
    ix = Instruction(prog, b"", [AccountMeta(k, False, True) for k in keys])
    msg = MessageV0.try_compile(payer, [ix], tables, Hash.default())
    tx = base64.b64encode(bytes(VersionedTransaction.populate(msg, [Signature.default()]))).decode()
    reads = []
    with pytest.raises(ValueError):
        signcheck.decode(tx, lambda k: reads.append(k) or [])
    assert reads == []                         # refused before a single node read


def test_one_coin_that_cant_be_handled_is_left_out_not_a_jam(monkeypatch):
    # Money-path review: a transfer-hook or paused coin failed the whole batch, forever, naming no coin
    from lookalike import api, solana_tx
    a_ok = {"address": "OK1", "mint": "MintOK", "symbol": "GOOD"}
    a_bad = {"address": "BAD1", "mint": "MintBAD", "symbol": "HOOK"}

    class Ix:
        def __init__(self, idx): self.accounts = [idx]

    class Msg:
        def __init__(self, accts):
            self.account_keys = [a["address"] for a in accts]
            self.instructions = [Ix(i) for i in range(len(accts))]

    class Tx:
        def __init__(self, accts): self.message = Msg(accts); self.accts = accts

    def simulate(tx, watch):
        bad = [i for i, a in enumerate(tx.accts) if a is a_bad]
        return {"ok": not bad, "error": "custom program error", "err": {"InstructionError": [bad[0], {"Custom": 1}]} if bad else None,
                "accounts_after": [{"lamports": 2_000_000}]}
    monkeypatch.setattr(solana_tx, "simulate", simulate)
    monkeypatch.setattr(solana_tx, "rpc", lambda m, p, url=None: {"value": 1_000_000})
    built, net, checks, skipped = api._simulated_skipping("OWNER", lambda accts: (Tx(accts),), [a_bad, a_ok],
                                                          lambda net: "ok")
    assert net is not None and skipped == [a_bad] and built[0].accts == [a_ok]
    assert any(c["name"] == "skipped" and "HOOK" in c["title"] for c in checks)



def test_housekeeping_deletes_expired_proofs_and_requests_and_forgets_idle_ips(monkeypatch):
    from lookalike import api, db as dbmod
    from lookalike.db import DB
    d = DB(":memory:")
    monkeypatch.setattr(dbmod, "get", lambda: d)
    now = 10_000_000
    d.run("INSERT INTO proofs (code, created, expires) VALUES ('old', 1, ?)", (now - 8 * 86400,))
    d.run("INSERT INTO proofs (code, created, expires) VALUES ('new', 1, ?)", (now - 86400,))
    d.run("INSERT INTO pay_requests (code, address, amount, reference, created, expires) VALUES ('oldr','a','1','r',1,?)",
          (now - 8 * 86400,))
    api._limits._hits["1.2.3.4"].append(0)
    api.housekeeping(now)
    assert [r["code"] for r in d.all("SELECT code FROM proofs")] == ["new"]
    assert d.all("SELECT code FROM pay_requests") == []
    assert "1.2.3.4" not in api._limits._hits


def test_a_paid_attempt_links_to_its_written_up_case(monkeypatch):
    from lookalike import api, db as dbmod
    from lookalike.db import DB
    d = DB(":memory:")
    monkeypatch.setattr(dbmod, "get", lambda: d)
    d.cache_put("autocase:T1", 3600, {"id": "auto-2026-11-29-89Fb"})
    snap = {"stats": {}, "stream": [], "payments": [{"tx": "T1"}, {"tx": "T2"}]}
    monkeypatch.setattr(api, "_tracker", type("Tr", (), {"snapshot": lambda self, limit: snap})())
    out = api.attack_stream(limit=1)
    assert out["payments"][0]["case_id"] == "auto-2026-11-29-89Fb" and "case_id" not in out["payments"][1]


def test_a_slow_scan_is_logged_with_its_timings_but_never_the_wallet(monkeypatch, caplog, tmp_path):
    import logging
    from lookalike import api, db as dbmod
    wallet = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
    monkeypatch.setattr(dbmod, "get", lambda d=dbmod.DB(str(tmp_path / "t.db")): d)

    class SlowCG:
        def wallet_transfers(self, w, max_pages=5, timings=None, **_):
            timings += [1.5, 2.25]
            return []
    monkeypatch.setattr(api, "cg", lambda: SlowCG())
    monkeypatch.setattr(api, "_node_rows", lambda w: [])       # no network in tests
    monkeypatch.setattr(api, "SLOW_SCAN_S", 0)
    with caplog.at_level(logging.WARNING, logger="lookalike"):
        api.scan(wallet, pages=2)
    line = next(r.getMessage() for r in caplog.records if "slow scan" in r.getMessage())
    assert "2 CoinGecko pages 1.5s, 2.2s" in line and wallet not in line and wallet[:4] not in line

    monkeypatch.setattr(api, "SLOW_SCAN_S", 999)
    caplog.clear()
    api.scan(wallet, pages=2)
    assert not any("slow scan" in r.getMessage() for r in caplog.records)


def test_a_payment_without_a_case_says_why_in_plain_words():
    from lookalike.api import _case_no
    assert _case_no("the victim paid the real address real value 0 time(s) before the loss (need 2+)").startswith("they had never paid")
    assert "only 1 time" in _case_no("the victim paid the real address real value 1 time(s) before the loss (need 2+)")
    assert "dust" in _case_no("the twin sent the victim more than dust")
    assert _case_no("something new") == "it didn't pass every check"


def test_a_wallet_coingecko_has_no_transfers_for_is_read_from_the_node(monkeypatch, tmp_path):
    # A new or small wallet isn't in CoinGecko's index yet: the scan reads the node instead of "0 transfers".
    from lookalike import api, db as dbmod
    wallet, friend = "Ew27TZEomVnSN4nZQHPs6tcWJn2z2ES7CGKrDR2RhLRX", "DNLm" + "1" * 40
    monkeypatch.setattr(dbmod, "get", lambda d=dbmod.DB(str(tmp_path / "t.db")): d)

    class EmptyCG:
        def wallet_transfers(self, w, max_pages=5, timings=None, **_):
            return []
    base = {"ok": True, "closed": 0, "burned": [], "programs": []}
    entries = [{**base, "sig": "s1", "at": 1796300000, "kind": "send", "out": [{"to": friend, "mint": "1" * 32, "amount": 0.0001}], "in": []},
               {**base, "sig": "s2", "at": 1796200000, "kind": "receive", "out": [], "in": [{"from": friend, "mint": "1" * 32, "amount": 0.0388}]}]
    calls = []
    monkeypatch.setattr(api, "cg", lambda: EmptyCG())
    monkeypatch.setattr(api.history_mod, "page", lambda w, rpc, **k: calls.append(k["limit"]) or {"entries": entries, "next": None})
    tr, n = api._history(wallet, 5)
    assert n == 2 and calls == [api.NODE_FALLBACK_TXS]
    assert [(t.direction, t.counterparty, t.symbol) for t in tr] == [("out", friend, "SOL"), ("in", friend, "SOL")]

    class BusyCG(EmptyCG):
        def wallet_transfers(self, w, max_pages=5, timings=None, **_):
            return [{"direction": "in", "from_address": friend, "to_address": w, "token_address": "1" * 32,
                     "symbol": "SOL", "amount": "1", "block_timestamp": "2026-12-01T00:00:00Z", "tx_hash": "x"}]
    monkeypatch.setattr(api, "cg", lambda: BusyCG())
    api._history("Busy" + "1" * 40, 5)
    assert calls == [api.NODE_FALLBACK_TXS]          # CoinGecko had rows: the node isn't asked
