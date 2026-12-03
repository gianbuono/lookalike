import pytest
from solders.pubkey import Pubkey

from lookalike.solana_tx import (ATA_PROGRAM, TOKEN_PROGRAM, SendError, ata, build_transfer, explain, to_raw)

A = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
B = "9b6fc49Jrwu3nRNBHw4vo4UuJy2QWKpqxKFtnEadqn7J"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def test_to_raw_rounds_down_and_validates():
    assert to_raw("1.5", 6) == 1_500_000
    assert to_raw("0.1234567", 6) == 123_456
    for bad in ("0", "-1", "abc"):
        with pytest.raises(SendError):
            to_raw(bad, 6)
    with pytest.raises(SendError):
        to_raw("0.0000001", 6)  # below the smallest unit


def test_sol_transfer_shape():
    tx, d = build_transfer(A, B, "0.25")
    assert d == {"kind": "SOL", "raw": 250_000_000, "decimals": 9}
    msg = tx.message
    keys = [str(k) for k in msg.account_keys]
    assert keys[0] == A and B in keys                   # sender pays the fee and signs
    ix = msg.instructions[0]
    assert str(keys[ix.program_id_index]) == "11111111111111111111111111111111"
    assert bytes(ix.data)[:4] == (2).to_bytes(4, "little")      # System Program: Transfer
    assert int.from_bytes(bytes(ix.data)[4:12], "little") == 250_000_000


def test_token_transfer_creates_recipient_account_then_transfer_checked():
    tx, d = build_transfer(A, B, "12.5", mint=USDC, decimals=6, token_program=str(TOKEN_PROGRAM))
    assert d["raw"] == 12_500_000 and d["kind"] == "TOKEN"
    keys = [str(k) for k in tx.message.account_keys]
    create, xfer = tx.message.instructions
    assert keys[create.program_id_index] == str(ATA_PROGRAM) and bytes(create.data) == b"\x01"
    assert keys[xfer.program_id_index] == str(TOKEN_PROGRAM)
    data = bytes(xfer.data)
    assert data[0] == 12 and int.from_bytes(data[1:9], "little") == 12_500_000 and data[9] == 6
    dest = ata(Pubkey.from_string(B), Pubkey.from_string(USDC))
    assert str(dest) == d["recipient_token_account"] and str(dest) in keys


def test_priority_fee_adds_compute_budget_first():
    tx, d = build_transfer(A, B, "0.25", cu_price=100_000)
    keys = [str(k) for k in tx.message.account_keys]
    progs = [keys[ix.program_id_index] for ix in tx.message.instructions]
    assert progs[:2] == ["ComputeBudget111111111111111111111111111111"] * 2
    assert progs[2] == "11111111111111111111111111111111"
    assert d["priority_fee_lamports"] == 2_000 * 100_000 // 1_000_000   # 200 lamports
    tx, d = build_transfer(A, B, "1", mint=USDC, decimals=6, token_program=str(TOKEN_PROGRAM), cu_price=100_000)
    assert d["priority_fee_lamports"] == 4_000 and len(tx.message.instructions) == 4


def test_with_blockhash_refreshes_only_the_blockhash():
    from solders.transaction import VersionedTransaction
    import base64
    from lookalike.solana_tx import tx_base64, with_blockhash
    tx, _ = build_transfer(A, B, "0.25", cu_price=100_000)
    new_bh = "EkSnNWid2cvwEVnVx9aBqawnmiCNiDgp3gUdkDPTKN1N"
    fresh = VersionedTransaction.from_bytes(base64.b64decode(with_blockhash(tx_base64(tx), new_bh)))
    assert str(fresh.message.recent_blockhash) == new_bh
    assert fresh.message.instructions == tx.message.instructions
    assert fresh.message.account_keys == tx.message.account_keys
    with pytest.raises(SendError):
        with_blockhash("bm90IGEgdHg=", new_bh)


def test_only_validly_signed_transactions_are_sent():
    from solders.keypair import Keypair
    from solders.transaction import VersionedTransaction
    from lookalike.solana_tx import require_signed, tx_base64
    kp = Keypair()
    tx, _ = build_transfer(str(kp.pubkey()), B, "0.01", cu_price=100_000)
    with pytest.raises(SendError):
        require_signed(tx_base64(tx))                          # unsigned placeholder signature
    signed = VersionedTransaction(tx.message, [kp])
    assert require_signed(tx_base64(signed)) == str(signed.signatures[0])
    forged = VersionedTransaction.populate(tx.message, [kp.sign_message(b"something else")])  # signature doesn't match
    with pytest.raises(SendError):
        require_signed(tx_base64(forged))


def _acct(addr, amount="0", state="initialized", withheld=0, close_authority=None, program=str(TOKEN_PROGRAM)):
    return {"address": addr, "mint": USDC, "program": program, "amount": amount, "ui_amount": "0", "decimals": 6,
            "lamports": 2_039_280, "state": state, "close_authority": close_authority, "extensions": [],
            "withheld": withheld}


def test_closable_filters_what_cant_be_closed():
    from lookalike.solana_tx import closable
    accts = [_acct("E1"), _acct("Full", amount="5"), _acct("Frozen", state="frozen"),
             _acct("Fees", withheld=3), _acct("OtherAuth", close_authority=B), _acct("MyAuth", close_authority=A)]
    assert [a["address"] for a in closable(accts, A)] == ["E1", "Fees", "MyAuth"]      # fees: harvested, then closed


def test_held_token2022_fees_are_harvested_before_closing():
    from solders.keypair import Keypair
    from lookalike.solana_tx import TOKEN_2022_PROGRAM, close_ixs
    owner, mint, acc = (str(Keypair().pubkey()) for _ in range(3))
    a = {"address": acc, "mint": mint, "program": str(TOKEN_2022_PROGRAM), "withheld": 40}
    harvest, close = close_ixs(a, owner)
    assert bytes(harvest.data) == bytes([26, 4]) and [str(m.pubkey) for m in harvest.accounts] == [mint, acc]
    assert all(m.is_writable and not m.is_signer for m in harvest.accounts)     # anyone may harvest: no signature
    assert bytes(close.data) == bytes([9])
    assert len(close_ixs(dict(a, withheld=0), owner)) == 1


def test_build_close_shape_and_reclaimed_total():
    from lookalike.solana_tx import MAX_CLOSES_PER_TX, TOKEN_2022_PROGRAM, build_close
    accts = [_acct(str(Pubkey.new_unique())), _acct(str(Pubkey.new_unique()), program=str(TOKEN_2022_PROGRAM))]
    tx, lamports = build_close(A, accts, cu_price=100_000)
    keys = [str(k) for k in tx.message.account_keys]
    progs = [keys[ix.program_id_index] for ix in tx.message.instructions]
    assert progs == ["ComputeBudget111111111111111111111111111111"] * 2 + [str(TOKEN_PROGRAM), str(TOKEN_2022_PROGRAM)]
    assert all(bytes(ix.data) == b"\x09" for ix in tx.message.instructions[2:])
    assert keys[0] == A and lamports == 2 * 2_039_280
    many = [_acct(str(Pubkey.new_unique())) for _ in range(MAX_CLOSES_PER_TX + 5)]
    tx, lamports = build_close(A, many, cu_price=100_000)
    assert len(tx.message.instructions) == MAX_CLOSES_PER_TX + 2 and len(bytes(tx)) <= 1232
    with pytest.raises(SendError):
        build_close(A, [])


def test_same_wallet_and_bad_address_rejected():
    with pytest.raises(SendError):
        build_transfer(A, A, "1")
    with pytest.raises(SendError):
        build_transfer(A, "not-an-address", "1")


def test_errors_are_explained():
    assert "Not enough SOL" in explain({"InstructionError": [0, {"Custom": 1}]},
                                       ["Transfer: insufficient lamports 5, need 100"])
    assert "Not enough of this token" in explain({"InstructionError": [1, {"Custom": 1}]},
                                                 ["Program log: Error: insufficient funds"])
    assert explain(None, []) is None


def test_a_busy_node_is_retried_then_answered(monkeypatch):
    import lookalike.solana_tx as st

    class R:
        def __init__(self, code, body):
            self.status_code, self._b, self.headers = code, body, {}
        def json(self):
            return self._b
    replies = [R(429, {"jsonrpc": "2.0", "error": {"code": 429, "message": "Too many requests for a specific RPC call"}}),
               R(200, {"jsonrpc": "2.0", "result": 42})]
    monkeypatch.setattr(st.httpx, "post", lambda *a, **k: replies.pop(0))
    monkeypatch.setattr(st.time, "sleep", lambda s: None)
    assert st.rpc("getSlot", []) == 42 and replies == []


def test_a_node_that_stays_busy_says_so_in_plain_words(monkeypatch):
    import pytest
    import lookalike.solana_tx as st

    class R:
        status_code, headers = 429, {}
        def json(self):
            return {"error": {"message": "Too many requests"}}
    monkeypatch.setattr(st.httpx, "post", lambda *a, **k: R())
    monkeypatch.setattr(st.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="busy"):
        st.rpc("getSlot", [])


def test_token_accounts_are_shared_for_a_few_seconds(monkeypatch):
    import lookalike.solana_tx as st
    calls = []
    monkeypatch.setattr(st, "rpc", lambda m, p, url=None: calls.append(m) or {"value": []})
    st._ta_cache.clear()
    st.token_accounts("Owner1111111111111111111111111111111111111")
    st.token_accounts("Owner1111111111111111111111111111111111111")
    assert calls == ["getTokenAccountsByOwner", "getTokenAccountsByOwner"]     # two programs, asked once


def test_a_node_that_does_not_answer_is_retried_then_reported_plainly(monkeypatch):
    import httpx
    import pytest
    import lookalike.solana_tx as st
    def boom(*a, **k):
        raise httpx.ConnectTimeout("timed out")
    monkeypatch.setattr(st.httpx, "post", boom)
    monkeypatch.setattr(st.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="busy"):
        st.rpc("getSlot", [])
    with pytest.raises(RuntimeError, match="busy"):
        st.rpc_batch("getTransaction", [["x"]])


class _Reply:
    def __init__(self, status, body):
        self.status_code, self._body, self.headers = status, body, {}

    def json(self):
        return self._body


def _two_nodes(monkeypatch, fast_reply, daily=100):
    import lookalike.solana_tx as st
    seen = []

    def post(url, json=None, timeout=None):
        seen.append("fast" if url == "https://fast.example" else "public")
        if url == "https://fast.example":
            return fast_reply(json)
        return _Reply(200, [{"id": c["id"], "result": "public"} for c in json] if isinstance(json, list)
                      else {"result": "public"})
    monkeypatch.setattr(st, "RPC_URL", "https://fast.example")
    monkeypatch.setattr(st, "RPC_DAILY", daily)
    monkeypatch.setattr(st, "_fast", {"day": None, "used": 0})
    monkeypatch.setattr(st.httpx, "post", post)
    monkeypatch.setattr(st.time, "sleep", lambda s: None)
    return st, seen


def test_the_dedicated_node_answers_first(monkeypatch):
    st, seen = _two_nodes(monkeypatch, lambda j: _Reply(200, {"result": "fast"}))
    assert st.rpc("getSlot", []) == "fast" and seen == ["fast"]


def test_a_refused_key_falls_back_to_the_public_node(monkeypatch):
    st, seen = _two_nodes(monkeypatch, lambda j: _Reply(401, {"error": {"message": "invalid api key provided"}}))
    assert st.rpc("getSlot", []) == "public" and seen == ["fast", "public"]
    assert st.rpc_batch("getTransaction", [["a"], ["b"]]) == ["public", "public"]


def test_a_busy_dedicated_node_is_tried_once_more_then_public(monkeypatch):
    st, seen = _two_nodes(monkeypatch, lambda j: _Reply(429, {"error": {"message": "rate limited"}}))
    assert st.rpc("getSlot", []) == "public" and seen == ["fast", "fast", "public"]


def test_the_daily_budget_keeps_a_shared_key_from_draining(monkeypatch):
    st, seen = _two_nodes(monkeypatch, lambda j: _Reply(200, {"result": "fast"}), daily=2)
    assert [st.rpc("getSlot", []) for _ in range(3)] == ["fast", "fast", "public"]
    assert st.rpc_batch("getTransaction", [["a"], ["b"]]) == ["public", "public"]


def test_a_wrong_request_is_not_retried_on_another_node(monkeypatch):
    st, seen = _two_nodes(monkeypatch, lambda j: _Reply(200, {"error": {"message": "Invalid param"}}))
    with pytest.raises(RuntimeError, match="Invalid param"):
        st.rpc("getBalance", ["x"])
    assert seen == ["fast"]


def test_background_work_can_pin_the_public_node(monkeypatch):
    st, seen = _two_nodes(monkeypatch, lambda j: _Reply(200, {"result": "fast"}))
    assert st.rpc("getSlot", [], url=st.PUBLIC_RPC) == "public" and st._fast["used"] == 0


def test_reclaim_packs_by_real_size_even_with_held_fees():
    # Money-path review: 20 Token-2022 empties holding fees came to 1,780 bytes, refused forever as a "network" error
    from solders.keypair import Keypair
    from lookalike.solana_tx import TOKEN_2022_PROGRAM, build_close
    owner = str(Keypair().pubkey())
    accts = [{"address": str(Keypair().pubkey()), "mint": str(Keypair().pubkey()), "program": str(TOKEN_2022_PROGRAM),
              "lamports": 2_157_600, "withheld": 5} for _ in range(20)]
    tx, lamports = build_close(owner, accts, cu_price=100_000)
    assert len(bytes(tx)) <= 1232 and 0 < lamports < 20 * 2_157_600


def test_amounts_that_arent_finite_or_fit_are_refused_plainly():
    from lookalike.solana_tx import SendError, to_raw
    for bad in ("NaN", "Infinity", "-Infinity", "1e30"):
        with pytest.raises(SendError):
            to_raw(bad, 9)
