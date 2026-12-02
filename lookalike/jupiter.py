"""Jupiter (swap aggregator) client: quotes and swap transactions. Free public API, no key."""
import httpx

BASE = "https://lite-api.jup.ag/swap/v1"
WSOL = "So11111111111111111111111111111111111111112"


class NoRoute(Exception):
    """Jupiter found no way to trade this pair: no market, or a token that can't be traded."""


def quote(input_mint, output_mint, raw_amount, slippage_bps=100):
    r = httpx.get(f"{BASE}/quote", timeout=20, params={
        "inputMint": input_mint, "outputMint": output_mint, "amount": str(int(raw_amount)),
        "slippageBps": slippage_bps, "restrictIntermediateTokens": "true"})
    body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    if r.status_code != 200 or "outAmount" not in body:
        raise NoRoute(body.get("error") or f"HTTP {r.status_code}")
    return body


def swap_transaction(quote_response, user):
    """Unsigned swap transaction (base64) built by Jupiter for `user`, with a recent blockhash."""
    r = httpx.post(f"{BASE}/swap", timeout=30, json={
        "quoteResponse": quote_response, "userPublicKey": user, "wrapAndUnwrapSol": True,
        "dynamicComputeUnitLimit": True,
        # A priority fee sized by Jupiter from current conditions, capped, so the swap isn't dropped.
        "prioritizationFeeLamports": {"priorityLevelWithMaxLamports": {"maxLamports": 200_000, "priorityLevel": "high"}}})
    body = r.json()
    if r.status_code != 200 or "swapTransaction" not in body:
        raise NoRoute(body.get("error") or f"HTTP {r.status_code}")
    return body["swapTransaction"]


def route_labels(q):
    return [p["swapInfo"]["label"] for p in q.get("routePlan", [])]
