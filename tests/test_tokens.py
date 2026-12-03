from lookalike.tokens import Received, classify, received_tokens

REAL_CLAUDIA = "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM"
FAKE_CLAUDIA = "7t9nv4DTMKo8VSQ7SDzuT9xcsZ43LPFQbRNmzcxnhUBC"
LISTED = [{"coin_id": "claudia-2", "name": "Claudia", "mint": REAL_CLAUDIA}]


def rec(mint, symbol="CLAUDIA", senders=("S1",), times=1):
    return Received(mint, symbol, symbol, times=times, senders=set(senders))


def test_listed_mint_is_real():
    v = classify(rec(REAL_CLAUDIA), {"coingecko_coin_id": "claudia-2", "gt_score": 93.2}, LISTED)
    assert v.verdict == "REAL" and v.coin_id == "claudia-2"


def test_real_case_claudia_impersonator():
    # Seen on 2 Dec 2026: the fake CLAUDIA, GT score 14, sent 10 times by one wallet.
    v = classify(rec(FAKE_CLAUDIA, times=10), {"coingecko_coin_id": None, "gt_score": 14.3}, LISTED)
    assert v.verdict == "IMPERSONATOR" and v.imitates["mint"] == REAL_CLAUDIA and v.times == 10


def test_same_ticker_without_airdrop_pattern_is_not_called_fake():
    v = classify(rec("Other111", senders=("A", "B", "C")), {"coingecko_coin_id": None, "gt_score": 71}, LISTED)
    assert v.verdict == "UNKNOWN" and v.imitates["coin_id"] == "claudia-2"


def test_bait_airdrop():
    v = classify(rec("Bait111", symbol="PAMP"), {"coingecko_coin_id": None, "gt_score": 38.7}, [])
    assert v.verdict == "BAIT"


def test_unlisted_from_many_senders_is_unknown_not_bait():
    v = classify(rec("Meme111", symbol="MEME", senders=("A", "B", "C")), {"gt_score": 20}, [])
    assert v.verdict == "UNKNOWN"


def test_unlisted_with_good_score_is_unknown():
    v = classify(rec("New111", symbol="NEW"), {"gt_score": 72}, [])
    assert v.verdict == "UNKNOWN"


def test_received_tokens_skips_sol_and_outbound():
    rows = [
        {"direction": "in", "token_address": "11111111111111111111111111111111", "symbol": "SOL", "name": "Solana",
         "from_address": "A", "block_timestamp": "2026-12-02T01:00:00Z"},
        {"direction": "out", "token_address": FAKE_CLAUDIA, "symbol": "CLAUDIA", "name": "Claudia",
         "from_address": "W", "block_timestamp": "2026-12-02T01:00:00Z"},
        {"direction": "in", "token_address": FAKE_CLAUDIA, "symbol": "CLAUDIA", "name": "Claudia",
         "from_address": "S", "block_timestamp": "2026-12-02T02:00:00Z"},
        {"direction": "in", "token_address": FAKE_CLAUDIA, "symbol": "CLAUDIA", "name": "Claudia",
         "from_address": "S", "block_timestamp": "2026-12-02T01:30:00Z"},
    ]
    (r,) = received_tokens(rows)
    assert r.mint == FAKE_CLAUDIA and r.times == 2 and r.senders == {"S"}



def test_a_token_bought_in_a_swap_is_never_bait():
    # QA round: one sender is normal for a DEX purchase (the pool); it used to read as an airdrop, then burnable
    from lookalike.tokens import classify, received_tokens
    rows = [{"direction": "out", "token_address": "So11111111111111111111111111111111111111112", "tx_hash": "T1",
             "from_address": "me", "to_address": "pool", "block_timestamp": "2026-12-01T00:00:00Z"},
            {"direction": "in", "token_address": "Meme1111111111111111111111111111111111111111", "symbol": "MEME",
             "tx_hash": "T1", "from_address": "pool", "to_address": "me", "block_timestamp": "2026-12-01T00:00:00Z"}]
    (rec,) = received_tokens(rows)
    assert rec.bought and classify(rec, {"gt_score": 10}, []).verdict == "UNKNOWN"
