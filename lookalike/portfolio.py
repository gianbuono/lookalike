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


def build(balances, received_by_mint, info_by_mint, listed_by_symbol, onchain=None):
    """Pure: merge CoinGecko balances with token verdicts. Returns {"holdings": [...], totals...}.

    `onchain` ({mint: balance}, SOL under "SOL") overrides CoinGecko's balances, which can lag the chain;
    values are then that balance times CoinGecko's price. Holdings that are empty on chain are dropped."""
    holdings = []
    for b in (balances or {}).get("balances") or []:
        mint, symbol = b["address"], b.get("symbol") or "?"
        balance, price, value = _f(b.get("balance")), _f(b.get("price_usd")), _f(b.get("value_usd"))
        if onchain is not None:
            # The chain is authoritative: a token CoinGecko still lists but the wallet no longer holds is gone.
            live = onchain.get("SOL" if mint in NATIVE_SOL else mint, 0.0)
            balance = live
            # Only re-value what CoinGecko itself values: it deliberately gives look-alike and bait tokens no
            # value, and balance x their nominal price would invent a fortune (a 0.68 $ wallet showed 307,335 $).
            value = round(live * price, 6) if (price is not None and value is not None) else None
            if not balance:
                continue
        base = {
            "mint": mint, "symbol": symbol, "name": b.get("name") or "", "native": mint in NATIVE_SOL,
            "balance": balance, "price_usd": price, "value_usd": value,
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
        "leftovers": leftovers(holdings),
    }


LEFTOVER_USD = 20.0                 # a real coin worth less than this is a leftover
ACCOUNT_DEPOSIT_SOL = 0.00203928    # the rent deposit of a token account, back when it's emptied and closed


def leftovers(holdings, under=LEFTOVER_USD):
    """Real coins worth a little, sitting unused: swapped to SOL, each one's account can then be closed and its
    deposit comes back too. Only coins CoinGecko lists: fake and bait tokens are for clean-up, never a swap."""
    small = [h for h in holdings if h["verdict"] == "REAL" and not h["native"] and h["value_usd"] is not None
             and 0 < h["value_usd"] < under]
    small.sort(key=lambda h: -h["value_usd"])
    return {"count": len(small), "under_usd": under, "value_usd": round(sum(h["value_usd"] for h in small), 2),
            "deposit_sol": round(len(small) * ACCOUNT_DEPOSIT_SOL, 6),
            "tokens": [{k: h[k] for k in ("mint", "symbol", "name", "balance", "value_usd")} for h in small]}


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
    try:
        live = onchain_balances(wallet)
    except Exception:
        live = None          # fall back to CoinGecko's balances if the node is unreachable
    p = build(balances, received, info, listed, onchain=live)
    p["balances_source"] = "on-chain" if live is not None else "CoinGecko"
    return p


def onchain_balances(wallet):
    """{mint: ui balance} read from the chain, with SOL under "SOL"."""
    from .solana_tx import rpc, token_accounts
    out = {"SOL": rpc("getBalance", [wallet])["value"] / 1e9}
    for a in token_accounts(wallet):
        out[a["mint"]] = out.get(a["mint"], 0.0) + float(a["ui_amount"] or 0)
    return out
