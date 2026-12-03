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
