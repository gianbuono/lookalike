from lookalike.portfolio import build
from lookalike.tokens import Received

FAKE_CLAUDIA = "7t9nv4DTMKo8VSQ7SDzuT9xcsZ43LPFQbRNmzcxnhUBC"
REAL_CLAUDIA = "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM"

BALANCES = {"total_holdings": 3, "balances": [
    {"address": "11111111111111111111111111111111", "symbol": "SOL", "name": "Solana", "token_type": "native",
     "coingecko_coin_id": "solana", "balance": "2.5", "price_usd": "72.2", "value_usd": "180.5",
     "h24_price_change_percentage": "-1.7", "total_reserve_in_usd": "16101334000.0"},
    {"address": FAKE_CLAUDIA, "symbol": "CLAUDIA", "name": "Claudia", "token_type": "spl",
     "coingecko_coin_id": None, "balance": "1000", "price_usd": "0.0001", "value_usd": "0.1",
     "h24_price_change_percentage": None, "total_reserve_in_usd": "40.0"},
    {"address": "Unpriced111", "symbol": "ZZZ", "name": "Zed", "token_type": "spl",
     "coingecko_coin_id": None, "balance": "5", "price_usd": None, "value_usd": None},
]}


def test_listed_and_native_are_real_without_lookups():
    p = build(BALANCES, {}, {}, {})
    sol = next(h for h in p["holdings"] if h["symbol"] == "SOL")
    assert sol["verdict"] == "REAL" and sol["native"] and sol["value_usd"] == 180.5


def test_impersonator_holding_flagged_first():
    received = {FAKE_CLAUDIA: Received(FAKE_CLAUDIA, "CLAUDIA", "Claudia", times=10, senders={"S"})}
    info = {FAKE_CLAUDIA: {"coingecko_coin_id": None, "gt_score": 14.3}}
    listed = {"CLAUDIA": [{"coin_id": "claudia-2", "name": "Claudia", "mint": REAL_CLAUDIA}]}
    p = build(BALANCES, received, info, listed)
    assert p["holdings"][0]["mint"] == FAKE_CLAUDIA and p["holdings"][0]["verdict"] == "IMPERSONATOR"
    assert p["flagged"] == 1 and p["flagged_value_usd"] == 0.1


def test_onchain_balances_override_lagging_coingecko():
    # CoinGecko says 2.5 SOL; the chain says 0.0349 and the fake CLAUDIA is gone.
    p = build(BALANCES, {}, {}, {}, onchain={"SOL": 0.0349, "Unpriced111": 5.0})
    sol = next(h for h in p["holdings"] if h["symbol"] == "SOL")
    assert sol["balance"] == 0.0349 and abs(sol["value_usd"] - 0.0349 * 72.2) < 1e-6
    assert not any(h["mint"] == FAKE_CLAUDIA for h in p["holdings"])
    assert abs(p["total_value_usd"] - round(0.0349 * 72.2, 2)) < 0.01


def test_tokens_coingecko_wont_value_stay_unvalued_on_chain():
    # Bait/look-alike tokens: CoinGecko returns a nominal price but no value. Never multiply them up.
    bal = {"balances": [{"address": "Bait111", "symbol": "BAIT", "name": "Bait", "coingecko_coin_id": None,
                         "balance": "1000000", "price_usd": "0.3", "value_usd": None}]}
    p = build(bal, {}, {}, {}, onchain={"SOL": 0.0, "Bait111": 1_000_000.0})
    assert p["holdings"][0]["value_usd"] is None and p["total_value_usd"] == 0


def test_totals_and_unvalued():
    p = build(BALANCES, {}, {}, {})
    assert p["total_value_usd"] == 180.6 and p["unvalued"] == 1 and p["total_holdings"] == 3


def _bal(addr, sym, value, coin_id="listed"):
    return {"address": addr, "symbol": sym, "name": sym, "token_type": "spl", "coingecko_coin_id": coin_id,
            "balance": "1", "price_usd": str(value), "value_usd": str(value)}


def test_leftovers_are_small_real_coins_only():
    bal = {"balances": [BALANCES["balances"][0],                       # SOL: never a leftover
                        _bal("Bonk111", "BONK", 3.2), _bal("Wif111", "WIF", 0.45),
                        _bal("Jup111", "JUP", 250.0),                  # worth keeping
                        _bal("Fake111", "USDC", 4.0, coin_id=None)]}   # unlisted: clean-up, never a swap
    lo = build(bal, {}, {}, {})["leftovers"]
    assert [t["symbol"] for t in lo["tokens"]] == ["BONK", "WIF"]
    assert lo["count"] == 2 and lo["value_usd"] == 3.65 and lo["deposit_sol"] == round(2 * 0.00203928, 6)


def test_no_leftovers_when_nothing_small():
    lo = build(BALANCES, {}, {}, {})["leftovers"]
    assert lo == {"count": 0, "under_usd": 20.0, "value_usd": 0, "deposit_sol": 0, "tokens": []}
