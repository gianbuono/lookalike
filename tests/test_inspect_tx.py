import base64

from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

from lookalike.inspect_tx import JUPITER_V6, inspect, intent_check
from lookalike.solana_tx import TOKEN_PROGRAM
from lookalike.swap import flows_check

OWNER = Pubkey.new_unique()
ACCT, OTHER = Pubkey.new_unique(), Pubkey.new_unique()


def b64(*ixs):
    msg = MessageV0.try_compile(OWNER, list(ixs), [], Hash.default())
    return base64.b64encode(bytes(VersionedTransaction.populate(msg, [Signature.default()]))).decode()


def jup():
    return Instruction(Pubkey.from_string(JUPITER_V6), bytes([1, 2, 3]), [AccountMeta(OWNER, True, True)])


def run(*ixs):
    return inspect(b64(*ixs), str(OWNER), lambda addr: [])


def test_a_plain_swap_passes():
    r = run(jup())
    assert r["ok"] and r["programs"] == ["Jupiter"] and intent_check(r)["level"] == "ok"


def test_an_approve_riding_along_blocks():
    approve = Instruction(TOKEN_PROGRAM, bytes([4]) + (10**9).to_bytes(8, "little"),
                          [AccountMeta(ACCT, False, True), AccountMeta(OTHER, False, False), AccountMeta(OWNER, True, False)])
    r = run(jup(), approve)
    assert r["ok"] is False and "permission to move tokens" in r["issues"][0]
    assert intent_check(r)["level"] == "block"


def test_an_unknown_program_and_sol_sent_away_block():
    odd = Instruction(Pubkey.new_unique(), b"\x00", [AccountMeta(OWNER, True, True)])
    send = transfer(TransferParams(from_pubkey=OWNER, to_pubkey=OTHER, lamports=500_000_000))
    r = run(jup(), odd, send)
    assert r["ok"] is False and any("unknown program" in i for i in r["issues"])
    assert any("sends 0.5 SOL" in i for i in r["issues"])


def test_closing_into_someone_else_blocks_but_into_the_owner_passes():
    close_other = Instruction(TOKEN_PROGRAM, bytes([9]), [AccountMeta(ACCT, False, True), AccountMeta(OTHER, False, True), AccountMeta(OWNER, True, False)])
    close_own = Instruction(TOKEN_PROGRAM, bytes([9]), [AccountMeta(ACCT, False, True), AccountMeta(OWNER, False, True), AccountMeta(OWNER, True, False)])
    assert run(jup(), close_other)["ok"] is False and run(jup(), close_own)["ok"] is True


def test_undecodable_is_couldnt_verify_never_a_pass():
    r = inspect("not-a-transaction", str(OWNER), lambda a: [])
    assert r["ok"] is None and intent_check(r)["level"] == "warn"


def test_outflows():
    assert flows_check(1_000_000, 1_000_000, 6, "USDC", False)["level"] == "ok"
    assert flows_check(1_500_000, 1_000_000, 6, "USDC", False)["level"] == "block"
    assert flows_check(100_000_000 + 2_100_000, 100_000_000, 9, "SOL", True)["level"] == "ok"   # fees + setup
    assert flows_check(200_000_000, 100_000_000, 9, "SOL", True)["level"] == "block"


def test_signing_refresh_simulates_again_and_refuses_a_failing_transaction(monkeypatch):
    from fastapi.testclient import TestClient
    from lookalike import api, solana_tx
    monkeypatch.setattr(solana_tx, "rpc", lambda m, p, url=None: {"value": {"blockhash": str(Hash.default())}})
    monkeypatch.setattr(api.solana_tx, "with_blockhash", lambda tx, bh: "FRESH")
    c = TestClient(api.app)
    monkeypatch.setattr(api.solana_tx, "simulate_b64", lambda tx, watch=(): {"ok": False, "error": "Not enough SOL."})
    r = c.post("/api/tx/fresh", json={"transaction": "x"}).json()
    assert r["transaction"] is None and "Checked again just now" in r["blocked"]
    monkeypatch.setattr(api.solana_tx, "simulate_b64", lambda tx, watch=(): {"ok": True, "error": None})
    assert c.post("/api/tx/fresh", json={"transaction": "x"}).json() == {"transaction": "FRESH"}
