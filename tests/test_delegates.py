from solders.keypair import Keypair
from solders.pubkey import Pubkey

from lookalike.delegates import who

JUP_LIMIT = "jupoNjAxXgZ4rjzxzPMP4oxduvQsQtZzyknqvzYNrNu"


def rpc_owned_by(owner):
    return lambda method, params: {"value": {"owner": owner}} if owner else {"value": None}


def pda():
    return str(Pubkey.find_program_address([b"order"], Pubkey.new_unique())[0])     # off the curve


def test_a_known_twin_must_go():
    d = str(Keypair().pubkey())
    r = who(d, rpc_owned_by(None), known_twin=lambda a: {"targets": 12} if a == d else None)
    assert r["kind"] == "twin" and r["level"] == "block"


def test_a_personal_wallet_is_a_red_flag():
    r = who(str(Keypair().pubkey()), rpc_owned_by(None))
    assert r["kind"] == "wallet" and r["level"] == "warn"


def test_a_known_app_is_named_and_can_stay():
    r = who(pda(), rpc_owned_by(JUP_LIMIT))
    assert r["kind"] == "app" and r["level"] == "ok" and "Jupiter limit order" in r["label"]


def test_an_unknown_program_gets_its_contract_check():
    prog = str(Pubkey.new_unique())
    r = who(pda(), rpc_owned_by(prog), contract=lambda p: {"level": "suspicious", "reasons": ["One key can change it."]})
    assert r["kind"] == "program" and r["level"] == "block" and "One key" in r["detail"]
    assert who(pda(), rpc_owned_by(None))["kind"] == "unknown"
