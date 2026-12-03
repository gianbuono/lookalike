import pytest
from solders.keypair import Keypair

from lookalike import payreq
from lookalike.db import DB
from lookalike.prove import ProofError
from lookalike.solana_tx import build_transfer

NOW = 1_796_300_000
USDC = payreq.TOKENS["USDC"]


def signed_request(db, ana, amount="25", symbol="USDC"):
    r = payreq.start(db, str(ana.pubkey()), amount, symbol, "Logo design", "Invoice 12", now=NOW)
    assert "does not authorise any transaction" in r["message"] and f"Pay 25 USDC" in r["message"]
    return payreq.sign(db, r["code"], bytes(ana.sign_message(r["message"].encode())), now=NOW)


def test_a_request_is_shareable_only_once_its_wallet_signed_it():
    db, ana, thief = DB(":memory:"), Keypair(), Keypair()
    r = payreq.start(db, str(ana.pubkey()), "25", "USDC", now=NOW)
    assert payreq.status(db, r["code"], now=NOW)["status"] == "unsigned"
    with pytest.raises(ProofError, match="doesn't match"):
        payreq.sign(db, r["code"], bytes(thief.sign_message(r["message"].encode())), now=NOW)
    ok = payreq.sign(db, r["code"], bytes(ana.sign_message(r["message"].encode())), now=NOW)
    assert ok["status"] == "open" and ok["mint"] == USDC and ok["amount"] == "25"


def test_amounts_and_tokens_are_checked():
    db, ana = DB(":memory:"), Keypair()
    for bad in ("0", "-1", "abc"):
        with pytest.raises(ProofError):
            payreq.start(db, str(ana.pubkey()), bad, "SOL")
    with pytest.raises(ProofError, match="SOL, USDC or USDT"):
        payreq.start(db, str(ana.pubkey()), "1", "BONK")
    assert payreq.start(db, str(ana.pubkey()), "1,5", "SOL")["amount"] == "1.5"


def test_the_reference_rides_on_the_transfer():
    a, b, ref = Keypair().pubkey(), Keypair().pubkey(), str(Keypair().pubkey())
    tx, details = build_transfer(str(a), str(b), "0.1", reference=ref)
    keys = [str(k) for k in tx.message.account_keys]
    assert ref in keys and details["reference"] == ref


def test_the_payment_is_found_by_its_reference_and_must_be_the_full_amount():
    db, ana, marco = DB(":memory:"), Keypair(), Keypair()
    r = signed_request(db, ana)
    A, M = str(ana.pubkey()), str(marco.pubkey())

    def tx(amount):
        return {"blockTime": NOW + 60, "transaction": {"signatures": ["paysig"], "message": {
            "accountKeys": [{"pubkey": M, "signer": True}, {"pubkey": A, "signer": False}]}},
            "meta": {"err": None, "fee": 5000, "preBalances": [10**9, 10**9], "postBalances": [10**9 - 5000, 10**9],
                     "preTokenBalances": [{"owner": M, "mint": USDC, "uiTokenAmount": {"uiAmount": 100.0}},
                                          {"owner": A, "mint": USDC, "uiTokenAmount": {"uiAmount": 0.0}}],
                     "postTokenBalances": [{"owner": M, "mint": USDC, "uiTokenAmount": {"uiAmount": 100.0 - amount}},
                                           {"owner": A, "mint": USDC, "uiTokenAmount": {"uiAmount": amount}}]}}
    for paid, expect in ((10.0, "open"), (25.0, "paid")):
        def rpc(method, params, paid=paid):
            if method == "getSignaturesForAddress":
                assert params[0] == r["reference"]
                return [{"signature": "paysig", "err": None}]
            return tx(paid)
        db.run("UPDATE pay_requests SET checked=NULL")
        s = payreq.status(db, r["code"], rpc=rpc, now=NOW + 120)
        assert s["status"] == expect, (paid, s)
    assert s["paid_by"] == M and s["paid_tx"] == "paysig"
