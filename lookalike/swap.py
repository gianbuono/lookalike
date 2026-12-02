"""Prepare a swap: check what you're buying, then simulate the real trade as your wallet before signing.

Checks:
1. token      Is the token you're buying the real one? (CoinGecko listing, impersonator, bait)
2. powers     What can its creator do? Take tokens back (permanent delegate), block transfers
              (non-transferable), run code on every transfer (transfer hook), charge a transfer fee,
              freeze accounts, mint more. Read from the mint on chain.
3. exit       Can you sell it back? A reverse quote for what you'd receive; no route means no buyers.
4. price      What you pay vs what you get, valued at CoinGecko market prices.
5. simulation The exact swap transaction, run as your wallet: does it succeed, and how much do you
              really receive compared with the quote? (A quote is not a promise.)

Blocks: an impersonator or bait token, creator powers that can take or lock your tokens, no way to sell
back, or a simulation that fails. All but the failing simulation can be overridden on purpose.
"""
from decimal import Decimal

from .jupiter import NoRoute
from .solana_tx import NATIVE_MINTS, SLIPPAGE_MSG, SendError, to_raw

WSOL = "So11111111111111111111111111111111111111112"


def _mint(m):
    return WSOL if (m is None or m in NATIVE_MINTS) else m


def _pct(x):
    return f"{abs(x) * 100:.1f}%"


def token_check(symbol, verdict):
    v = verdict or {}
    if v.get("verdict") == "REAL":
        return {"name": "token", "level": "ok", "title": f"Real {symbol}", "detail": v.get("reason", "")}
    if v.get("verdict") == "IMPERSONATOR":
        im = v.get("imitates") or {}
        return {"name": "token", "level": "block", "title": f"Fake {symbol}",
                "detail": f"It copies {im.get('name', 'a listed coin')}, whose official token is a different address "
                          f"({im.get('mint', '')[:4]}…{im.get('mint', '')[-4:]}). You'd be buying the copy."}
    if v.get("verdict") == "BAIT":
        return {"name": "token", "level": "block", "title": f"{symbol} looks like a bait token",
                "detail": "It isn't listed on CoinGecko and has a low safety score. Tokens like this are airdropped to lure people into trading."}
    return {"name": "token", "level": "warn", "title": f"{symbol} isn't listed on CoinGecko",
            "detail": "We can't confirm what it is. Check the token address with the project's official site."}


def powers_check(flags, listed):
    """Creator powers. For listed tokens (USDC and similar) freeze and mint authorities are normal."""
    ext = set(flags.get("extensions") or [])
    if "nonTransferable" in ext:
        return {"name": "powers", "level": "block", "title": "You couldn't move or sell it",
                "detail": "This token is non-transferable once you hold it."}
    if flags.get("paused"):
        return {"name": "powers", "level": "block", "title": "Transfers are paused right now",
                "detail": "The issuer has paused this token: you couldn't move or sell it until they resume it."}
    if "permanentDelegate" in ext and not listed:
        return {"name": "powers", "level": "block", "title": "The creator can take tokens out of your wallet",
                "detail": "This token has a permanent delegate: someone else can move or burn your balance at any time."}
    if flags.get("default_state") == "frozen" and not listed:
        return {"name": "powers", "level": "block", "title": "Your tokens would arrive frozen",
                "detail": "New accounts of this token start frozen until the creator approves them: you couldn't move or sell what you buy."}
    notes, level = [], "ok"
    if "permanentDelegate" in ext:          # listed: a regulated issuer's compliance power, said plainly
        notes.append("the issuer can move or burn tokens in any wallet (a permanent delegate), "
                     "which regulated tokens like tokenized stocks keep for compliance"); level = "warn"
    if flags.get("default_state") == "frozen":
        notes.append("new accounts start frozen until the issuer approves them"); level = "warn"
    if "pausableConfig" in ext:
        notes.append("the issuer can pause all transfers")
        level = level if listed else "warn"
    if "transferHook" in ext:
        notes.append("custom code runs on every transfer, and can change or stop them")
        level = level if listed else "warn"
    if flags.get("transfer_fee_bps"):
        notes.append(f"every transfer pays a {flags['transfer_fee_bps'] / 100:.2f}% fee to the creator"); level = "warn"
    if flags.get("freeze_authority"):
        notes.append("the creator can freeze your tokens")
        level = level if listed else "warn"
    if flags.get("mint_authority"):
        notes.append("the creator can create more tokens")
        level = level if listed else "warn"
    if not notes:
        return {"name": "powers", "level": "ok", "title": "No special creator powers",
                "detail": "No freeze or mint authority, no transfer fees or hooks."}
    detail = "; ".join(notes).capitalize() + "."
    if listed and level == "ok":
        detail += " That's normal for an issued token like this one."
    return {"name": "powers", "level": level, "title": "Creator powers" if level == "ok" else "Check the creator's powers",
            "detail": detail}


def exit_check(back_raw, in_raw, in_symbol, no_route, unavailable=False):
    if unavailable:
        return {"name": "exit", "level": "warn", "title": "Couldn't verify you can sell it back",
                "detail": "The quote service didn't answer just now, so we couldn't test selling it back. "
                          "That's not a sign the token is bad: run the check again in a moment."}
    if no_route:
        return {"name": "exit", "level": "block", "title": "You couldn't sell it back",
                "detail": "There's no market to sell this token right now. Tokens nobody can sell are a common trap."}
    loss = 1 - back_raw / in_raw
    level = "warn" if loss > 0.2 else "ok"
    return {"name": "exit", "level": level, "title": "You can sell it back" if level == "ok" else "Selling back would cost a lot",
            "detail": f"Selling it straight back would return {100 * (1 - loss):.1f}% of your {in_symbol} "
                      f"(round-trip cost {_pct(loss)}, mostly fees and price impact)."}


def price_check(in_usd, out_usd):
    if not in_usd or not out_usd:
        return {"name": "price", "level": "warn", "title": "Couldn't verify the rate",
                "detail": "CoinGecko has no current price for one side (or didn't answer), so we can't tell if the rate is fair."}
    diff = out_usd / in_usd - 1
    level = "warn" if diff < -0.05 else "ok"
    return {"name": "price", "level": level,
            "title": "Fair rate" if level == "ok" else f"You'd get {_pct(diff)} less than market value",
            "detail": f"You pay about ${in_usd:,.2f} and get about ${out_usd:,.2f} at CoinGecko prices."}


def simulation_check(sim, received_raw, quoted_raw, min_raw, out_decimals, out_symbol):
    if not sim["ok"]:
        return {"name": "simulation", "level": "block", "title": "Simulated: it would fail", "detail": sim["error"]}
    if received_raw is None:
        return {"name": "simulation", "level": "ok", "title": "Simulated: it goes through",
                "detail": "We ran this exact swap as your wallet and it succeeds."}
    got = Decimal(received_raw) / (Decimal(10) ** out_decimals)
    gap = received_raw / quoted_raw - 1 if quoted_raw else 0
    level = "warn" if (received_raw < min_raw or gap < -0.03) else "ok"
    title = "Simulated: you'd receive what was quoted" if level == "ok" else "Simulated: you'd receive less than quoted"
    return {"name": "simulation", "level": level, "title": title,
            "detail": f"Run as your wallet, this swap delivers {got.normalize():f} {out_symbol}"
                      f" ({'+' if gap >= 0 else '−'}{_pct(gap)} vs the quote)."}


SOL_OVERHEAD = 10_000_000      # lamports a SOL swap may spend beyond the amount: fees, priority, account setup


def flows_check(spent_raw, in_raw, in_decimals, in_symbol, is_sol):
    fmt = lambda raw: format((Decimal(raw) / (Decimal(10) ** in_decimals)).normalize(), "f")
    limit = in_raw + (SOL_OVERHEAD if is_sol else 0)
    if spent_raw > limit:
        return {"name": "flows", "level": "block", "title": "It takes more than you asked",
                "detail": f"Run as your wallet, this transaction takes {fmt(spent_raw)} {in_symbol}, more than the "
                          f"{fmt(in_raw)} {in_symbol} you asked to swap. Don't sign it."}
    extra = " including network fees and any account setup" if is_sol else ""
    return {"name": "flows", "level": "ok", "title": "What leaves your wallet",
            "detail": f"Run as your wallet, it takes {fmt(max(spent_raw, 0))} {in_symbol}{extra}, and nothing else."}


def prepare(sender, in_mint, out_mint, amount, *, in_decimals, in_symbol, out_symbol, out_flags, out_verdict,
            quote, swap_tx, simulate, balance, prices, acknowledge=False, inspect=None):
    in_m, out_m = _mint(in_mint), _mint(out_mint)
    if in_m == out_m:
        raise SendError("Pick two different tokens.")
    in_raw = to_raw(amount, in_decimals)
    out_is_sol = out_m == WSOL
    out_decimals = 9 if out_is_sol else out_flags["decimals"]

    checks = []
    if not out_is_sol:
        listed = (out_verdict or {}).get("verdict") == "REAL"
        checks += [token_check(out_symbol, out_verdict), powers_check(out_flags, listed)]

    def blocked_no_market():
        checks.append({"name": "exit", "level": "block", "title": "No market for this token",
                       "detail": "Nobody is trading it: you couldn't buy it, and if you hold it you couldn't sell it. "
                                 "Tokens like this are usually airdropped as bait."})
        return {"status": "blocked", "checks": checks, "from": sender,
                "pay": {"mint": in_m, "symbol": in_symbol, "amount": str(amount)},
                "get": {"mint": out_m, "symbol": out_symbol, "quoted": None, "minimum": None},
                "price_impact_pct": None, "route": [], "transaction": None}

    # Quote, build and simulate; if the price moved past the slippage limit, try once more with a fresh quote.
    for attempt in range(2):
        try:
            q = quote(in_m, out_m, in_raw)
        except NoRoute:
            return blocked_no_market()
        out_raw, min_raw = int(q["outAmount"]), int(q["otherAmountThreshold"])
        tx_b64 = swap_tx(q, sender)
        watch_key, pre = balance(sender, out_m)
        in_key, in_pre = balance(sender, in_m)
        sim = simulate(tx_b64, watch=[watch_key, in_key])
        if sim["ok"] or sim.get("error") != SLIPPAGE_MSG:
            break

    try:
        back = quote(out_m, in_m, out_raw)
        checks.append(exit_check(int(back["outAmount"]), in_raw, in_symbol, False))
    except NoRoute:
        checks.append(exit_check(0, in_raw, in_symbol, True))
    except Exception:                                   # a network blip is not evidence against the token
        checks.append(exit_check(0, in_raw, in_symbol, False, unavailable=True))

    try:
        px = prices([in_m, out_m])
    except Exception:
        px = {}
    in_usd = px.get(in_m) and float(Decimal(in_raw) / (Decimal(10) ** in_decimals)) * px[in_m]
    out_usd = px.get(out_m) and float(Decimal(out_raw) / (Decimal(10) ** out_decimals)) * px[out_m]
    checks.append(price_check(in_usd, out_usd))

    received = None
    if sim["ok"] and sim.get("accounts_after") and sim["accounts_after"][0]:
        a = sim["accounts_after"][0]
        if out_is_sol:
            received = a.get("lamports", 0) - pre
        else:
            parsed = (a.get("data") or {}).get("parsed") if isinstance(a.get("data"), dict) else None
            if parsed:
                received = int(parsed["info"]["tokenAmount"]["amount"]) - pre
    checks.append(simulation_check(sim, received, out_raw, min_raw, out_decimals, out_symbol))

    # What leaves the wallet, from the same simulation: never more than asked (SOL also pays fees and setup).
    spent = None
    after = sim.get("accounts_after") or []
    if sim["ok"] and len(after) > 1 and after[1]:
        b = after[1]
        if in_m == WSOL:
            spent = in_pre - b.get("lamports", in_pre)
        else:
            parsed = (b.get("data") or {}).get("parsed") if isinstance(b.get("data"), dict) else None
            if parsed:
                spent = in_pre - int(parsed["info"]["tokenAmount"]["amount"])
    if spent is not None:
        checks.append(flows_check(spent, in_raw, in_decimals, in_symbol, in_m == WSOL))

    if inspect is not None:
        checks.append(inspect(tx_b64, sender))

    blocked = any(c["level"] == "block" for c in checks)
    sim_failed = not sim["ok"]
    status = "blocked" if blocked else "warn" if any(c["level"] == "warn" for c in checks) else "ok"
    signable = not sim_failed and (not blocked or acknowledge)
    return {
        "status": status, "checks": checks, "from": sender,
        "pay": {"mint": in_m, "symbol": in_symbol, "amount": str(amount)},
        "get": {"mint": out_m, "symbol": out_symbol,
                "quoted": format((Decimal(out_raw) / (Decimal(10) ** out_decimals)).normalize(), "f"),
                "minimum": format((Decimal(min_raw) / (Decimal(10) ** out_decimals)).normalize(), "f")},
        "price_impact_pct": float(q.get("priceImpactPct") or 0) * 100,
        "route": [p["swapInfo"]["label"] for p in q.get("routePlan", [])],
        "transaction": tx_b64 if signable else None,
    }
