"""Portfolio: a wallet's holdings from CoinGecko, each token checked.

Holdings and values come from CoinGecko's wallet balances (top 50 by value, with price, 24h change and pool
liquidity). A holding CoinGecko lists (`coingecko_coin_id`) is REAL with no extra call; unlisted ones go through
the same fake-token check as received tokens (token info for the GT score, symbol search for impersonation),
using the wallet's own transfer history to see who sent them.
"""
from .detect import NATIVE_SOL
from .tokens import Received, classify, listed_for_symbol, received_tokens, worth_searching


def _f(x):
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def build(balances, received_by_mint, info_by_mint, listed_by_symbol):
    """Pure: merge CoinGecko balances with token verdicts. Returns {"holdings": [...], totals...}."""
    holdings = []
    for b in (balances or {}).get("balances") or []:
        mint, symbol = b["address"], b.get("symbol") or "?"
        value = _f(b.get("value_usd"))
        base = {
            "mint": mint, "symbol": symbol, "name": b.get("name") or "", "native": mint in NATIVE_SOL,
            "balance": _f(b.get("balance")), "price_usd": _f(b.get("price_usd")), "value_usd": value,
            "change_24h": _f(b.get("h24_price_change_percentage")), "liquidity_usd": _f(b.get("total_reserve_in_usd")),
            "coin_id": b.get("coingecko_coin_id"),
        }
        if mint in NATIVE_SOL or b.get("coingecko_coin_id"):
            base.update(verdict="REAL", reason=f"listed on CoinGecko as {b.get('coingecko_coin_id') or 'solana'}",
                        imitates=None, gt_score=None)
        else:
            rec = received_by_mint.get(mint) or Received(mint, symbol, base["name"])
            v = classify(rec, info_by_mint.get(mint), listed_by_symbol.get(symbol.upper(), []))
            base.update(verdict=v.verdict, reason=v.reason, imitates=v.imitates, gt_score=v.gt_score)
        holdings.append(base)

    order = {"IMPERSONATOR": 0, "BAIT": 1, "UNKNOWN": 2, "REAL": 3}
    holdings.sort(key=lambda h: (h["verdict"] == "REAL", order[h["verdict"]], -(h["value_usd"] or 0)))
    flagged = [h for h in holdings if h["verdict"] in ("IMPERSONATOR", "BAIT")]
    return {
        "holdings": holdings,
        "total_value_usd": round(sum(h["value_usd"] or 0 for h in holdings), 2),
        "flagged": len(flagged),
        "flagged_value_usd": round(sum(h["value_usd"] or 0 for h in flagged), 2),
        "unvalued": sum(h["value_usd"] is None for h in holdings),
        "total_holdings": (balances or {}).get("total_holdings"),
    }


MAX_UNLISTED = 25   # unlisted holdings checked per portfolio, most valuable first


def gather(cg, wallet, transfer_rows):
    balances = cg.wallet_balances(wallet) or {}
    received = {r.mint: r for r in received_tokens(transfer_rows)}
    unlisted = [b for b in balances.get("balances") or []
                if b["address"] not in NATIVE_SOL and not b.get("coingecko_coin_id")]
    unlisted.sort(key=lambda b: -(_f(b.get("value_usd")) or 0))
    info, listed = {}, {}
    for b in unlisted[:MAX_UNLISTED]:
        info[b["address"]] = cg.token_info(b["address"])
        sym = (b.get("symbol") or "").upper()
        rec = received.get(b["address"])
        if sym and sym not in listed and worth_searching(rec, info[b["address"]]):
            listed[sym] = listed_for_symbol(cg, sym)
    return build(balances, received, info, listed)
