"""Prepare a send: run every check, then (unless blocked) hand back the transaction to sign.

Checks, in order:
1. Recipient: a saved or known contact (ok), unknown (warn: confirm it with the person), or a planted
   look-alike of a real contact (block).
2. Token: listed on CoinGecko (ok), unlisted (warn), or an impersonator / bait token (warn).
3. Simulation: the real transfer run as the sending wallet. A failure blocks it, with the reason.

Dependencies are passed in, so the logic is tested without a network.
"""
from decimal import Decimal
from urllib.parse import quote, urlencode

from .check import check_address
from .solana_tx import NATIVE_MINTS, SendError, build_transfer, tx_base64

BASE_FEE_SOL = Decimal("0.000005")
ATA_RENT_SOL = Decimal("0.00203928")


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


def recipient_check(history, to, saved, graph=None, known_twin=None):
    r = check_address(history, to, saved_contacts=frozenset(saved), graph=graph, known_twin=known_twin)
    score = r["twin_score"]
    out = _recipient(r, to)
    if not r.get("known_twin"):           # a known twin is the tracker's fact, not a score: no gauge to contradict it
        out["twin_score"] = score
    if out["level"] == "warn" and score["level"] == "suspicious":
        out.update(title=f"Suspicious address · Twin Score {score['score']}",
                   detail="It " + "; it ".join(score["reasons"]) + ". Confirm it with the person directly before sending.")
    return out


def _recipient(r, to):
    if r["verdict"] == "fake" and r.get("known_twin"):
        paid = " This wallet has already paid it." if r.get("paid_before") else ""
        cp = f" It copies {_short(r['imitates'])}." if r.get("imitates") else ""
        n = r.get("targets") or 0
        return {"name": "recipient", "level": "block", "title": "This is a known twin",
                "detail": f"Lookalike's attack tracker caught it planting bait in {n} wallet{'s' if n != 1 else ''}.{cp}{paid} "
                          "Don't send to it: confirm the real address with the person.",
                "imitates": r.get("imitates"), "known_twin": True}
    if r["verdict"] == "fake":
        paid = " This wallet has already paid it once." if r.get("paid_before") else ""
        return {"name": "recipient", "level": "block", "title": "This is a fake address",
                "detail": f"It imitates your contact {_short(r['imitates'])}: it {r['reason']}.{paid} "
                          "Send to the real contact instead.", "imitates": r["imitates"]}
    if r["verdict"] == "known":
        if r.get("saved"):
            how = "a saved contact"
        elif r.get("sent_to"):
            how = f"someone this wallet has paid {r['sent_to']}× before"
        else:
            how = f"a known contact: it has sent this wallet {r['received_from']}×"
        return {"name": "recipient", "level": "ok", "title": "Known recipient",
                "detail": f"{_short(to)} is {how}."}
    if r.get("lookalike_of"):
        o = r["lookalike_of"][0]
        return {"name": "recipient", "level": "warn", "title": f"It looks like {_short(o)}, another address you deal with",
                "detail": f"Same start and end as {_short(o)}. One of them may be a planted copy. Confirm with the person "
                          "which one is theirs before sending.", "imitates": o}
    if r.get("dust_only"):
        return {"name": "recipient", "level": "warn", "title": "It only ever sent you dust",
                "detail": "That's how twins are planted. It doesn't copy any contact in the transfers we read, but "
                          "the one it copies may be older than those. Confirm the address with the person directly, "
                          "never from your history."}
    return {"name": "recipient", "level": "warn", "title": "New address",
            "detail": "It isn't in the transfers we read from this wallet's history, and it doesn't imitate any "
                      "contact in them. Confirm it with the person directly, not from a chat or your history."}


def token_check(mint, symbol, token_verdict):
    if mint is None or mint in NATIVE_MINTS:
        return {"name": "token", "level": "ok", "title": "Sending SOL", "detail": "Solana's native token."}
    v = token_verdict or {}
    if v.get("verdict") == "UNVERIFIED":
        return {"name": "token", "level": "warn", "title": "Couldn't verify the token",
                "detail": "CoinGecko didn't answer just now, so we couldn't check this token. Run the check again in a moment."}
    if v.get("verdict") == "REAL":
        return {"name": "token", "level": "ok", "title": f"Real {symbol}", "detail": v.get("reason", "")}
    if v.get("verdict") in ("IMPERSONATOR", "BAIT"):
        return {"name": "token", "level": "warn", "title": f"{symbol} looks fake",
                "detail": f"It {v.get('reason')}. The recipient may not be able to use or sell it."}
    return {"name": "token", "level": "warn", "title": f"{symbol} isn't listed on CoinGecko",
            "detail": "We can't confirm it's the token the recipient expects."}


def solana_pay_url(to, amount, mint, label="Lookalike", message=None, reference=None):
    params = {"amount": format(Decimal(str(amount)).normalize(), "f")}
    if mint and mint not in NATIVE_MINTS:
        params["spl-token"] = mint
    if reference:
        params["reference"] = reference
    params["label"] = label
    if message:
        params["message"] = message
    return f"solana:{to}?{urlencode(params, quote_via=quote)}"


TOKEN_PROGRAMS = {"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"}
SYSTEM_PROGRAM = "11111111111111111111111111111111"


def destination_check(account):
    """What the recipient address IS on chain. A token account or a mint isn't a wallet: tokens sent to it land
    in an account nobody can ever sign for, and are lost. `account` = getAccountInfo value (None = new address)."""
    if not account:
        return None
    owner, executable = account.get("owner"), account.get("executable")
    if owner in TOKEN_PROGRAMS:
        return {"name": "destination", "level": "block", "title": "This is a token account, not a wallet",
                "detail": "The address you pasted holds a token for someone; it can't receive payments. Anything sent "
                          "to it would be lost for good. Ask for their wallet address (the one their wallet app shows)."}
    if executable:
        return {"name": "destination", "level": "block", "title": "This is a program, not a wallet",
                "detail": "Programs can't receive payments this way: anything sent would be lost. Ask for a wallet address."}
    if owner and owner != SYSTEM_PROGRAM:
        return {"name": "destination", "level": "warn", "title": "This address is controlled by a program",
                "detail": "It isn't a plain wallet (a shared vault, an app's account…). Only send if the person told "
                          "you to use exactly this address."}
    return None


def prepare(sender, to, amount, mint, *, history, saved=(), token_verdict=None, symbol="SOL",
            mint_info=None, simulate=None, recipient_account_exists=None, acknowledge=False, blockhash=None,
            cu_price=None, graph=None, reference=None, account_info=None, known_twin=None):
    checks = [recipient_check(history, to, saved, graph, known_twin), token_check(mint, symbol, token_verdict)]
    dest = destination_check(account_info(to)) if account_info else None
    if dest:
        checks.insert(0, dest)

    kw = {}
    if mint and mint not in NATIVE_MINTS:
        dec, prog = mint_info(mint)
        kw = {"mint": mint, "decimals": dec, "token_program": prog}
    tx, details = build_transfer(sender, to, amount, blockhash=blockhash, cu_price=cu_price, reference=reference, **kw)

    sim = simulate(tx, watch=[sender]) if simulate else None
    if sim is not None:
        if sim["ok"]:
            fee = BASE_FEE_SOL + Decimal(details.get("priority_fee_lamports", 0)) / Decimal(10 ** 9)
            extra = ""
            if details["kind"] == "TOKEN" and recipient_account_exists is not None and not recipient_account_exists(details["recipient_token_account"]):
                fee += ATA_RENT_SOL
                extra = f" It includes {ATA_RENT_SOL} SOL to open the recipient's {symbol} account, which they don't have yet."
            checks.append({"name": "simulation", "level": "ok", "title": "Simulated: it goes through",
                           "detail": f"We ran this exact transfer as your wallet. Cost about {format(fee.normalize(), 'f')} SOL "
                                     f"including a small priority fee so the network doesn't drop it.{extra}"})
        else:
            checks.append({"name": "simulation", "level": "block", "title": "Simulated: it would fail",
                           "detail": sim["error"]})

    blocked = any(c["level"] == "block" for c in checks)
    sim_failed = any(c["name"] == "simulation" and c["level"] == "block" for c in checks)
    status = "blocked" if blocked else "warn" if any(c["level"] == "warn" for c in checks) else "ok"
    # A fake recipient can be overridden only on purpose; a failing simulation never can.
    # a destination that can never sign (token account, program) is never overridable: the funds would be lost
    signable = not sim_failed and (not blocked or acknowledge) and not (dest and dest["level"] == "block")
    return {
        "status": status,
        "checks": checks,
        "amount": str(amount), "symbol": symbol, "to": to, "from": sender, "mint": mint,
        "raw": details["raw"], "decimals": details["decimals"],
        "transaction": tx_base64(tx) if signable else None,
        "solana_pay": solana_pay_url(to, amount, mint, message=f"Checked by Lookalike: {symbol} to {_short(to)}",
                                     reference=reference)
                      if signable else None,
    }


__all__ = ["prepare", "SendError"]
