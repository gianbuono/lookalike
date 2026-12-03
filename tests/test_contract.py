import base64

from solders.keypair import Keypair
from solders.pubkey import Pubkey

from lookalike.contract import NATIVE, UPGRADEABLE, as_check, idl_address, inspect

NOW = 1_796_300_000
JUPITER = "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"


def chain(program, owner=UPGRADEABLE, authority=None, deployed=NOW - 400 * 86400, executable=True, idl=False):
    """A fake node holding one program: its account, its ProgramData (slot = deploy time) and maybe an IDL."""
    pd = "PD" + program[2:]
    raw = (3).to_bytes(4, "little") + deployed.to_bytes(8, "little") + \
        ((b"\x01" + bytes(Pubkey.from_string(authority))) if authority else b"\x00" + bytes(32))
    accounts = {
        program: {"owner": owner, "executable": executable,
                  "data": {"parsed": {"type": "program", "info": {"programData": pd}}} if owner == UPGRADEABLE else ["", "base64"]},
        pd: {"owner": UPGRADEABLE, "executable": False, "data": [base64.b64encode(raw).decode(), "base64"]},
    }
    if idl:
        accounts[idl_address(program)] = {"owner": program, "executable": False, "data": ["", "base64"]}

    def rpc(method, params):
        if method == "getBlockTime":
            return params[0]                   # the fake slot is the deploy time
        return {"value": accounts.get(params[0])}
    return rpc


def test_an_immutable_known_program_is_clear():
    c = inspect(JUPITER, chain(JUPITER, authority=None, idl=True), now=NOW)
    assert c["program"] and c["level"] == "clear" and c["name"] == "Jupiter" and c["upgradeable"] is False
    assert any("can't be changed" in r for r in c["reasons"]) and c["idl"] is True
    assert as_check(c)["level"] == "ok"


def test_a_new_unknown_program_one_key_can_change_is_suspicious():
    prog, key = str(Pubkey.new_unique()), str(Keypair().pubkey())
    c = inspect(prog, chain(prog, authority=key, deployed=NOW - 2 * 86400), now=NOW)
    assert c["level"] == "suspicious" and c["authority_kind"] == "key"
    assert any("One key can change it" in r for r in c["reasons"]) and any("2 days ago" in r for r in c["reasons"])
    row = as_check(c)
    assert row["level"] == "warn" and "updated in the last 7 days" in row["title"]


def test_an_unknown_program_held_by_a_multisig_is_unknown_not_suspicious():
    prog = str(Pubkey.new_unique())
    vault = str(Pubkey.find_program_address([b"vault"], Pubkey.new_unique())[0])     # off the curve, like a multisig
    c = inspect(prog, chain(prog, authority=vault, deployed=NOW - 86400), now=NOW)
    assert c["level"] == "unknown" and c["authority_kind"] == "program"
    assert any("not by a single key" in r for r in c["reasons"])


def test_an_old_unknown_single_key_program_is_unknown():
    prog, key = str(Pubkey.new_unique()), str(Keypair().pubkey())
    assert inspect(prog, chain(prog, authority=key, deployed=NOW - 90 * 86400), now=NOW)["level"] == "unknown"


def test_a_verified_build_counts_and_a_wallet_is_not_a_program():
    prog, key = str(Pubkey.new_unique()), str(Keypair().pubkey())
    c = inspect(prog, chain(prog, authority=key, deployed=NOW - 86400), now=NOW,
                verified=lambda p: {"is_verified": True, "repo_url": "https://github.com/x/y"})
    assert c["verified"] and c["level"] == "unknown" and c["repo"] == "https://github.com/x/y"
    wallet = str(Keypair().pubkey())
    assert inspect(wallet, lambda m, p: {"value": {"owner": "11111111111111111111111111111111", "executable": False}}) == \
        {"address": wallet, "program": False}


def test_a_native_program_is_built_into_solana():
    sysp = "11111111111111111111111111111111"
    c = inspect(sysp, lambda m, p: {"value": {"owner": NATIVE, "executable": True, "data": ["", "base64"]}}, now=NOW)
    assert c["level"] == "clear" and "built into Solana" in c["reasons"][0]
