import pytest

from lookalike.jupiter import NoRoute
from lookalike.swap import WSOL, powers_check, prepare

SENDER = "8N2ssXZGJbvVLszanERuCJpLZd2nuADgpZwLkDDxwNnS"
TOKEN = "7t9nv4DTMKo8VSQ7SDzuT9xcsZ43LPFQbRNmzcxnhUBC"
PLAIN = {"decimals": 6, "program": "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "mint_authority": None,
         "freeze_authority": None, "extensions": [], "transfer_fee_bps": None}
REAL = {"verdict": "REAL", "reason": "listed on CoinGecko as x"}


def deps(out_amount=1_000_000_000, back_amount=990_000_000, sim_ok=True, received=1_000_000_000, sell_route=True,
         prices=None):
    def quote(i, o, raw):
        if i == TOKEN and not sell_route:
            raise NoRoute("no route")
        amt = out_amount if o == TOKEN else back_amount
        return {"outAmount": str(amt), "otherAmountThreshold": str(int(amt * 0.99)), "priceImpactPct": "0.004",
                "routePlan": [{"swapInfo": {"label": "Raydium"}}]}
    sim = lambda tx, watch: ({"ok": True, "error": None, "accounts_after": [
        {"data": {"parsed": {"info": {"tokenAmount": {"amount": str(received)}}}}}]}
        if sim_ok else {"ok": False, "error": "Not enough SOL to cover this amount plus the network fee."})
    return dict(in_decimals=9, in_symbol="SOL", out_symbol="TKN", quote=quote, swap_tx=lambda q, u: "dHg=",
                simulate=sim, balance=lambda owner, mint: ("ATA", 0),
                prices=lambda ms: prices if prices is not None else {WSOL: 72.0, TOKEN: 0.072})


def lv(r):
    return {c["name"]: c["level"] for c in r["checks"]}


def test_clean_swap_ok():
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL, **deps())
    assert r["status"] == "ok" and r["transaction"] == "dHg="
    assert lv(r) == {"token": "ok", "powers": "ok", "exit": "ok", "price": "ok", "simulation": "ok"}
    assert r["get"]["quoted"] == "1000"


def test_impersonator_blocks_but_can_be_overridden():
    v = {"verdict": "IMPERSONATOR", "imitates": {"name": "Claudia", "mint": "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM"}}
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=v, **deps())
    assert r["status"] == "blocked" and lv(r)["token"] == "block" and r["transaction"] is None
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=v, acknowledge=True, **deps())
    assert r["transaction"]


def test_no_way_to_sell_back_blocks():
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL, **deps(sell_route=False))
    assert lv(r)["exit"] == "block" and r["status"] == "blocked"


def test_quote_overstates_what_you_receive():
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL, **deps(received=900_000_000))
    sim = next(c for c in r["checks"] if c["name"] == "simulation")
    assert sim["level"] == "warn" and "less than quoted" in sim["title"] and "10.0%" in sim["detail"]


def test_failing_simulation_never_signable():
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL, acknowledge=True, **deps(sim_ok=False))
    assert lv(r)["simulation"] == "block" and r["transaction"] is None


def test_untradeable_token_still_gets_its_verdict():
    v = {"verdict": "IMPERSONATOR", "imitates": {"name": "Claudia", "mint": "2j5SaS7xy776qCBpyPQbZjyQSAtKiFgrwjfErthnW2ZM"}}
    d = deps()
    d["quote"] = lambda i, o, raw: (_ for _ in ()).throw(NoRoute("no route"))
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=v, **d)
    assert r["status"] == "blocked" and lv(r) == {"token": "block", "powers": "ok", "exit": "block"}
    assert r["transaction"] is None


def test_slippage_failure_retries_once_with_a_fresh_quote():
    from lookalike.solana_tx import SLIPPAGE_MSG
    calls = {"n": 0}
    def sim(tx, watch):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"ok": False, "error": SLIPPAGE_MSG}
        return {"ok": True, "error": None, "accounts_after": [
            {"data": {"parsed": {"info": {"tokenAmount": {"amount": "1000000000"}}}}}]}
    d = deps(); d["simulate"] = sim
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL, **d)
    assert calls["n"] == 2 and r["status"] == "ok" and r["transaction"]


def test_bad_rate_vs_market_warns():
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL,
                **deps(prices={WSOL: 72.0, TOKEN: 0.05}))   # 1000 tokens * $0.05 = $50 for $72 of SOL
    assert lv(r)["price"] == "warn"


def test_same_token_rejected():
    from lookalike.solana_tx import SendError
    with pytest.raises(SendError):
        prepare(SENDER, "SOL", WSOL, "1", out_flags=PLAIN, out_verdict=REAL, **deps())


def test_creator_powers():
    assert powers_check(dict(PLAIN, extensions=["permanentDelegate"]), False)["level"] == "block"   # unlisted
    assert powers_check(dict(PLAIN, extensions=["nonTransferable"]), False)["level"] == "block"
    assert powers_check(dict(PLAIN, extensions=["transferHook"]), False)["level"] == "warn"         # unlisted
    fee = powers_check(dict(PLAIN, transfer_fee_bps=500), False)
    assert fee["level"] == "warn" and "5.00%" in fee["detail"]
    usdc_like = powers_check(dict(PLAIN, freeze_authority="X", mint_authority="Y"), True)
    assert usdc_like["level"] == "ok" and "normal" in usdc_like["detail"]
    assert powers_check(dict(PLAIN, freeze_authority="X"), False)["level"] == "warn"


def test_a_network_failure_is_couldnt_verify_never_an_accusation_or_a_crash():
    d = deps()
    real_quote = d["quote"]

    def flaky(i, o, raw):
        if i == TOKEN:                       # the sell-back quote: the service doesn't answer
            raise RuntimeError("timeout")
        return real_quote(i, o, raw)

    def prices_down(ms):
        raise RuntimeError("CoinGecko unavailable")
    d.update(quote=flaky, prices=prices_down)
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL, **d)
    checks = {c["name"]: c for c in r["checks"]}
    assert checks["exit"]["level"] == "warn" and "Couldn't verify" in checks["exit"]["title"]
    assert checks["price"]["level"] == "warn" and "Couldn't verify" in checks["price"]["title"]
    assert r["status"] == "warn"                                   # not ok, and not a false block


def test_no_route_still_blocks():
    r = prepare(SENDER, "SOL", TOKEN, "1", out_flags=PLAIN, out_verdict=REAL, **deps(sell_route=False))
    assert lv(r)["exit"] == "block"


def _flags(**kw):
    return dict(PLAIN, **kw)


def test_permanent_delegate_blocks_unlisted_but_is_explained_on_listed_tokens():
    pd = _flags(extensions=["permanentDelegate"])
    assert powers_check(pd, listed=False)["level"] == "block"
    c = powers_check(pd, listed=True)
    assert c["level"] == "warn" and "compliance" in c["detail"]


def test_frozen_by_default_and_paused_tokens():
    frozen = _flags(extensions=["defaultAccountState"], default_state="frozen")
    assert powers_check(frozen, listed=False)["level"] == "block"
    assert powers_check(frozen, listed=True)["level"] == "warn"
    assert powers_check(_flags(extensions=["pausableConfig"], paused=True), listed=True)["level"] == "block"
    c = powers_check(_flags(extensions=["pausableConfig"], paused=False), listed=False)
    assert c["level"] == "warn" and "pause" in c["detail"]


def test_transfer_hook_warns_only_on_unlisted():
    hook = _flags(extensions=["transferHook"])
    assert powers_check(hook, listed=False)["level"] == "warn" and powers_check(hook, listed=True)["level"] == "ok"
