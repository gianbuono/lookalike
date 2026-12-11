from lookalike.history import classify, page, transfer_rows

W, ANA, BOT, POOL = "Me" + "1" * 42, "Ana" + "1" * 41, "Bot" + "1" * 41, "Pool" + "1" * 40
USDC, BONK = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v", "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
JUP = "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"
SYS, TOKEN = "11111111111111111111111111111111", "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


def tx(keys, signers, pre, post, instructions=(), inner=(), pre_tok=(), post_tok=(), err=None, sig="s1"):
    return {"blockTime": 1796300000, "transaction": {"signatures": [sig], "message": {
        "accountKeys": [{"pubkey": k, "signer": k in signers} for k in keys], "instructions": list(instructions)}},
        "meta": {"err": err, "fee": 5000, "preBalances": pre, "postBalances": post,
                 "innerInstructions": [{"index": 0, "instructions": list(inner)}] if inner else [],
                 "preTokenBalances": [{"owner": o, "mint": m, "uiTokenAmount": {"uiAmount": a}} for o, m, a in pre_tok],
                 "postTokenBalances": [{"owner": o, "mint": m, "uiTokenAmount": {"uiAmount": a}} for o, m, a in post_tok]}}


def parsed(program_id, type_, **info):
    return {"programId": program_id, "parsed": {"type": type_, "info": info}}


def test_a_send_and_spam_dust():
    send = classify(tx([W, ANA], [W], [5 * 10**9, 0], [4 * 10**9 - 5000, 10**9],
                       [parsed(SYS, "transfer", source=W, destination=ANA, lamports=10**9)]), W)
    assert send["kind"] == "send" and send["out"] == [{"to": ANA, "mint": SYS, "amount": 1.0}] and not send["spam"]
    dust = classify(tx([BOT, W], [BOT], [10**9, 10**9], [10**9 - 15000, 10**9 + 10000],
                       [parsed(SYS, "transfer", source=BOT, destination=W, lamports=10000)]), W)
    assert dust["kind"] == "receive" and dust["spam"] and not dust["signed"]


def test_a_swap_through_jupiter():
    e = classify(tx([W, POOL], [W], [5 * 10**9, 10**12], [4 * 10**9 - 5000, 10**12 + 10**9],
                    [{"programId": JUP, "accounts": [], "data": "x"}],
                    pre_tok=[(W, BONK, 0.0), (POOL, BONK, 10**6)], post_tok=[(W, BONK, 4970.0), (POOL, BONK, 10**6 - 4970)]), W)
    assert e["kind"] == "swap" and e["programs"] == ["Jupiter"] and e["in"][0]["mint"] == BONK


def test_an_approval_inside_another_program_is_a_permission():
    e = classify(tx([W], [W], [10**9], [10**9 - 5000], [{"programId": "Unknown" + "1" * 37, "accounts": [], "data": "x"}],
                    inner=[parsed(TOKEN, "approve", source="Acct" + "1" * 40, delegate=BOT, owner=W, amount="1000")]), W)
    assert e["kind"] == "approve" and e["approvals"][0]["delegate"] == BOT and e["unknown_programs"]


def test_an_account_handed_over_is_danger_and_cleanup_and_failures_read_plainly():
    d = classify(tx([W], [W], [10**9], [10**9 - 5000],
                    [parsed(TOKEN, "setAuthority", account="Acct" + "1" * 40, authority=W, newAuthority=BOT,
                            authorityType="accountOwner")]), W)
    assert d["kind"] == "danger" and d["handed"][0]["to"] == BOT
    c = classify(tx([W], [W], [10**9], [10**9 + 2_000_000], [parsed(TOKEN, "closeAccount", account="A" * 44, destination=W, owner=W)]), W)
    assert c["kind"] == "cleanup" and c["closed"] == 1
    f = classify(tx([W, ANA], [W], [10**9, 0], [10**9 - 5000, 0], [parsed(SYS, "transfer", source=W, destination=ANA, lamports=5)],
                    err={"InstructionError": [0, "x"]}), W)
    assert f["kind"] == "failed" and f["out"] == []


def test_pages_are_cached_and_continue_where_they_stopped():
    calls, store = [], {}
    txs = {f"sig{i}": tx([W, ANA], [W], [5 * 10**9, 0], [4 * 10**9, 10**9],
                         [parsed(SYS, "transfer", source=W, destination=ANA, lamports=10**9)], sig=f"sig{i}") for i in range(3)}

    def rpc(method, params):
        calls.append(method)
        if method == "getSignaturesForAddress":
            return [{"signature": s} for s in ["sig0", "sig1"]][: params[1]["limit"]]
        return txs[params[0]]
    cache = (lambda k: store.get(k), lambda k, ttl, v: store.__setitem__(k, v))
    first = page(W, rpc, limit=2, cache=cache)
    assert [e["sig"] for e in first["entries"]] == ["sig0", "sig1"] and first["next"] == "sig1"
    calls.clear()
    page(W, rpc, limit=2, cache=cache)
    assert calls == ["getSignaturesForAddress"]          # transactions already read cost nothing


def test_unseen_transactions_are_read_in_one_batch():
    batches = []
    txs = {f"s{i}": tx([W, ANA], [W], [5 * 10**9, 0], [4 * 10**9, 10**9],
                       [parsed(SYS, "transfer", source=W, destination=ANA, lamports=10**9)], sig=f"s{i}") for i in range(3)}
    rpc = lambda m, p: [{"signature": s} for s in txs]
    def batch(method, params_list):
        batches.append(len(params_list))
        return [txs[p[0]] for p in params_list]
    out = page(W, rpc, limit=3, batch=batch)
    assert len(out["entries"]) == 3 and batches == [3]


def test_transfer_rows_look_like_coingecko_rows():
    pay = lambda sig, out=(), in_=(), **k: {"sig": sig, "at": 1796300000, "ok": True, "kind": "send" if out else "receive",
                                            "closed": 0, "burned": [], "programs": [], "out": list(out), "in": list(in_), **k}
    entries = [pay("a", out=[{"to": ANA, "mint": SYS, "amount": 0.5}], programs=["L2TExMFKdjpN9kozasaurPirfHy9P8sbXoAN1qA3S95"]),
               pay("b", in_=[{"from": BOT, "mint": USDC, "amount": 12.0}]),
               pay("c", out=[{"to": BOT, "mint": SYS, "amount": 1}], ok=False),                 # failed
               pay("d", out=[{"to": W, "mint": SYS, "amount": 1}]),                             # to itself
               pay("e", out=[{"to": POOL, "mint": SYS, "amount": 1}], programs=["Jupiter"]),    # an app
               pay("f", in_=[{"from": POOL, "mint": SYS, "amount": 0.002}], closed=2),          # rent back
               pay("g", out=[{"to": POOL, "mint": USDC, "amount": 1}], kind="swap")]
    rows = transfer_rows(W, entries)
    assert [(r["direction"], r["from_address"], r["to_address"], r["token_address"], r["symbol"]) for r in rows] == [
        ("out", W, ANA, SYS, "SOL"), ("in", BOT, W, USDC, None)]
    assert rows[0]["block_timestamp"].endswith("Z") and rows[0]["amount"] == "0.5" and rows[0]["tx_hash"] == "a"
