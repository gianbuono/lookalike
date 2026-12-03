import pytest
from solders.keypair import Keypair

from lookalike import prove
from lookalike.db import DB
from lookalike.prove import ProofError

NOW = 1_796_300_000


def signed(db, code, kp, now=NOW, address=None):
    address = address or str(kp.pubkey())
    text = prove.message_for(db, code, address, now)
    return prove.verify(db, code, address, bytes(kp.sign_message(text.encode())), now)


def test_a_valid_signature_verifies_and_says_what_it_proves():
    db, ana = DB(":memory:"), Keypair()
    p = prove.create(db, now=NOW)
    assert p["status"] == "waiting" and len(p["code"]) >= 16
    text = prove.message_for(db, p["code"], str(ana.pubkey()), NOW)
    assert "does not authorise any transaction" in text and p["code"] in text and str(ana.pubkey()) in text
    r = signed(db, p["code"], ana)
    assert r["status"] == "verified" and r["address"] == str(ana.pubkey()) and r["matches"] is None


def test_the_expected_address_is_compared():
    db, ana, chat_copy = DB(":memory:"), Keypair(), Keypair()
    good = prove.create(db, expected=str(ana.pubkey()), now=NOW)
    assert signed(db, good["code"], ana)["matches"] is True
    bad = prove.create(db, expected=str(chat_copy.pubkey()), now=NOW)       # the address you were given in a chat
    assert signed(db, bad["code"], ana)["matches"] is False


def test_a_signature_from_another_wallet_is_refused():
    db, ana, thief = DB(":memory:"), Keypair(), Keypair()
    p = prove.create(db, now=NOW)
    text = prove.message_for(db, p["code"], str(ana.pubkey()), NOW)
    with pytest.raises(ProofError, match="doesn't match"):
        prove.verify(db, p["code"], str(ana.pubkey()), bytes(thief.sign_message(text.encode())), NOW)
    assert prove.status(db, p["code"], NOW)["status"] == "waiting"


def test_a_code_works_once_and_expires_after_a_day():
    db, ana, other = DB(":memory:"), Keypair(), Keypair()
    p = prove.create(db, now=NOW)
    signed(db, p["code"], ana)
    with pytest.raises(ProofError, match="already been used"):
        signed(db, p["code"], other)
    old = prove.create(db, now=NOW)
    assert prove.status(db, old["code"], NOW + prove.TTL + 1)["status"] == "expired"
    with pytest.raises(ProofError, match="expired"):
        signed(db, old["code"], ana, now=NOW + prove.TTL + 1)
    with pytest.raises(ProofError, match="isn't valid"):
        prove.status(db, "nope")


def test_a_signature_for_another_code_cant_be_replayed():
    db, ana = DB(":memory:"), Keypair()
    a, b = prove.create(db, now=NOW), prove.create(db, now=NOW)
    sig = bytes(ana.sign_message(prove.message_for(db, a["code"], str(ana.pubkey()), NOW).encode()))
    with pytest.raises(ProofError, match="doesn't match"):
        prove.verify(db, b["code"], str(ana.pubkey()), sig, NOW)
