"""Sweep (#55): bring what's left in another wallet you own into the wallet you're logged in with.

The destination is always the logged-in wallet, taken from the session and never pasted, so a poisoned address can't
redirect it. Only the other wallet signs (the main one doesn't need to, to receive). It runs in steps, each prepared
from the chain as it is right then:

  1. swaps:    small real coins to SOL (Lookalike's checked swap, as the other wallet), chosen per coin
  2. accounts: real coins moved to the main wallet; fake ones burned; every emptied account closed, its deposit
               back to the other wallet so it can pay the next fees (a few transactions if there are many)
  3. sol:      all the SOL left, minus the exact network fee, to the main wallet: the other wallet ends at zero.
               Some wallets (Phantom) raise the fee as they sign, which would overdraw an exact amount: then the
               other wallet keeps KEEP_LAMPORTS (above the rent minimum, so the network accepts it either way)

Coins are never sent anywhere but the main wallet. Only what the person chooses is burned, and only fakes, unlisted
tokens worth under $1, or coins worth under a cent; nothing that still sells is burned by default.
"""
from solders.compute_budget import set_compute_unit_limit, set_compute_unit_price
from solders.hash import Hash
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

from .cleanup import FAKE_VERDICTS, burn_checked_ix
from .portfolio import LEFTOVER_USD
from .solana_tx import (SendError, close_ixs, create_ata_idempotent, transfer_checked)

MAX_TX_BYTES = 1232
CU_MOVE, CU_BURN, CU_CLOSE = 45_000, 12_000, 4_000
CU_SOL = 2_000                 # a plain SOL transfer with the two budget instructions
BASE_FEE = 5_000               # lamports per signature
NO_VALUE_USD = 0.01            # crumbs: what's left of a swapped coin below this is burned so the account closes
UNLISTED_BURN_MAX_USD = 1.0    # an unlisted token worth less than this may be burned, if you choose it
WSOL_MINT = "So11111111111111111111111111111111111111112"
RENT_MIN = 890_880             # an account holding SOL must keep at least this, or exactly zero
KEEP_LAMPORTS = 1_000_000      # left when the wallet may change the fee: rent minimum + ~0.0001 SOL of room
                               # (Phantom adds ~300-500 lamports and its Lighthouse checks as it signs)


def _ui(a):
    """The balance in whole tokens, from the raw amount and decimals: never the node's display string, which for a
    Token-2022 coin with an interest or scaled-amount multiplier isn't raw / 10^decimals."""
    from decimal import Decimal
    return format((Decimal(a["amount"]) / (Decimal(10) ** int(a["decimals"]))).normalize(), "f")


def _stuck(a, owner):
    if a["state"] == "frozen":
        return "its creator froze it in that wallet, so it can't move or be closed"
    if a["close_authority"] not in (None, owner):
        return "someone else controls closing this account"
    return None                  # Token-2022 fees held in an account are harvested before it closes


def plan(source, accounts, holdings, fake, dest_mints, sol_lamports, under=LEFTOVER_USD, sells=None):
    """What a sweep would do, before anything is signed. `holdings` = {mint: portfolio holding}, `fake` = mints
    Lookalike rates as fake, `dest_mints` = mints the main wallet already holds (moving those is free)."""
    items, empties, stuck = [], [], []
    no_value = burnable_unlisted(holdings)
    for a in accounts:
        why = _stuck(a, source)
        if a["amount"] == "0":
            (stuck if why else empties).append(a if not why else dict(a, reason=why))
            continue
        h = holdings.get(a["mint"]) or {}
        it = {"account": a["address"], "mint": a["mint"], "symbol": h.get("symbol") or a.get("symbol") or "token",
              "ui_amount": _ui(a), "value_usd": h.get("value_usd"), "verdict": h.get("verdict") or "UNKNOWN",
              "deposit_lamports": a["lamports"]}
        if why:
            stuck.append(dict(it, reason=why))
            continue
        if a["mint"] in fake or it["verdict"] in FAKE_VERDICTS:
            # Rated fake, but if it still sells, burning it would destroy money: swap it by default instead.
            can = sells is not None and sells(a["mint"], int(a["amount"]))
            it.update(verdict=it["verdict"] if it["verdict"] in FAKE_VERDICTS else "BAIT", sellable=can,
                      action="swap" if can else "burn", options=(["swap", "burn", "leave"] if can else ["burn", "leave"]))
        elif it["verdict"] == "REAL":
            small = it["value_usd"] is not None and it["value_usd"] < under
            if it["value_usd"] is not None and it["value_usd"] < NO_VALUE_USD:
                # crumbs of a real coin (worth under a cent): too small to swap; burned, the account closes
                it.update(action="burn", options=["burn", "swap", "move", "leave"])
            else:
                it.update(action="move" if a["mint"] in dest_mints or not small else "swap",
                          options=["swap", "move", "leave"])
        else:                    # unlisted and not rated fake: left by default, so no unknown token lands in the main wallet
            # swap only if it really sells: `sells(mint, raw)` asks the market (a pool alone isn't enough)
            can = bool(it["value_usd"]) and sells is not None and sells(a["mint"], int(a["amount"]))
            it.update(action="leave", sellable=can, options=["leave"] + (["swap"] if can else []) + ["move"]
                      + (["burn"] if a["mint"] in no_value else []))
        items.append(it)
    items.sort(key=lambda i: (["swap", "move", "burn", "leave"].index(i["action"]), -(i["value_usd"] or 0)))
    return {"source": source, "sol_lamports": sol_lamports,
            "empties": {"count": len(empties), "lamports": sum(a["lamports"] for a in empties)},
            "items": items, "stuck": [{k: s.get(k) for k in ("account", "address", "mint", "symbol", "reason")}
                                      for s in stuck]}


def burnable_unlisted(holdings):
    """Unlisted tokens worth under UNLISTED_BURN_MAX_USD (or with no value): burning one, if the person chooses it,
    gets the account deposit back. Only tokens in the portfolio view count; a listed (real) coin is never burnable."""
    return {m for m, h in holdings.items() if h.get("verdict") == "UNKNOWN"
            and (h.get("value_usd") is None or h["value_usd"] < UNLISTED_BURN_MAX_USD)}


def crumbs(accounts, holdings):
    """Coins whose remaining balance is worth under a cent: what a swap can leave behind (Jupiter took 479,999,810
    of 480,000,000 units of a taxed coin). Burned only if the person chose to swap that coin, so the account closes."""
    out = set()
    for a in accounts:
        h = holdings.get(a["mint"]) or {}
        price = h.get("price_usd")
        if a["amount"] != "0" and price is not None and float(a["ui_amount"] or 0) * price < NO_VALUE_USD:
            out.add(a["mint"])
    return out


def _tx(payer, ixs, cu, cu_price, blockhash):
    if cu_price:
        ixs = [set_compute_unit_limit(min(cu, 1_400_000)), set_compute_unit_price(int(cu_price))] + ixs
    bh = Hash.from_string(blockhash) if blockhash else Hash.default()
    msg = MessageV0.try_compile(Pubkey.from_string(payer), ixs, [], bh)
    return VersionedTransaction.populate(msg, [Signature.default()])


def _ops(source, dest, a, op):
    s, d = Pubkey.from_string(source), Pubkey.from_string(dest)
    m, prog = Pubkey.from_string(a["mint"]), Pubkey.from_string(a["program"])
    close = close_ixs(a, source)            # harvests any Token-2022 fees it holds, then closes
    if op == "close":
        return close, CU_CLOSE + (6_000 if a.get("withheld") else 0)
    if op == "burn":
        return [burn_checked_ix(a["address"], a["mint"], source, a["amount"], a["decimals"], a["program"])] + close, CU_BURN
    # move: the main wallet's account for this coin (made if missing, paid by the other wallet), all of it, then close
    return [create_ata_idempotent(s, d, m, prog), transfer_checked(s, d, m, int(a["amount"]), int(a["decimals"]), prog)] \
        + close, CU_MOVE


def build_accounts_step(source, dest, accounts, fake, move=(), burn=(), cu_price=None, blockhash=None, no_value=()):
    """One transaction doing as much of the accounts step as fits in Solana's size limit. Returns (tx, done, left):
    `done` lists {"op", "mint"} for what it does, `left` how many accounts still need a transaction after it.
    Nothing is assumed: only coins in `move` move, only fakes in `burn` are burned, every empty account is closed,
    and everything else stays. Only the other wallet's own associated accounts are moved."""
    if source == dest:
        raise SendError("That's the wallet you're logged in with: pick another one to sweep.")
    from .solana_tx import ata
    work = []
    for a in accounts:
        if _stuck(a, source):
            continue
        if a["amount"] == "0":
            work.append((a, "close"))
        elif a["mint"] in burn and (a["mint"] in fake or a["mint"] in no_value):
            work.append((a, "burn"))
        elif a["mint"] in move and a["mint"] not in fake and str(ata(
                Pubkey.from_string(source), Pubkey.from_string(a["mint"]), Pubkey.from_string(a["program"]))) == a["address"]:
            work.append((a, "move"))
    # wrapped SOL can't be burned, and moving it is pointless: closing its account returns the SOL itself
    work = [(a, "close" if a["mint"] == WSOL_MINT and op in ("burn", "move") else op) for a, op in work]
    if not work:
        return None, [], 0
    # closes and burns first: their deposits come back before a move has to pay for the main wallet's account
    work.sort(key=lambda w: w[1] == "move")
    ixs, cu, done, tx = [], 2_000, [], None
    for a, op in work:
        more, c = _ops(source, dest, a, op)
        trial = _tx(source, ixs + more, cu + c, cu_price, blockhash)
        if len(bytes(trial)) > MAX_TX_BYTES or cu + c > 1_400_000:
            break
        ixs, cu, tx = ixs + more, cu + c, trial
        done.append({"op": op, "mint": a["mint"], "account": a["address"]})
    if tx is None:
        raise SendError("This account can't fit in a transaction.")
    return tx, done, len(work) - len(done)


def sol_fee(cu_price):
    """The exact fee of the final SOL transfer: one signature plus the priority fee (rounded up, as Solana does)."""
    return BASE_FEE + (-(-CU_SOL * int(cu_price or 0) // 1_000_000))


def build_sol_step(source, dest, lamports, cu_price=None, blockhash=None, exact=True):
    """All the other wallet's SOL to the main wallet, minus the exact fee, so it ends at exactly zero (an account
    may hold zero, never an amount below the rent minimum). With `exact` off (a wallet that changes the fee as it
    signs), it keeps KEEP_LAMPORTS instead. Returns (tx, amount_lamports, fee_lamports)."""
    if source == dest:
        raise SendError("That's the wallet you're logged in with: pick another one to sweep.")
    fee = sol_fee(cu_price)
    amount = int(lamports) - fee - (0 if exact else KEEP_LAMPORTS)
    if amount <= 0:
        return None, 0, fee
    ix = transfer(TransferParams(from_pubkey=Pubkey.from_string(source), to_pubkey=Pubkey.from_string(dest),
                                 lamports=amount))
    return _tx(source, [ix], CU_SOL, cu_price, blockhash), amount, fee
