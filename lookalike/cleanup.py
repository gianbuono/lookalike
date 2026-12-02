"""Clean-up and permissions: get rid of fake tokens, and see who can move your tokens.

Clean-up burns the tokens Lookalike rates as fake (impersonators and bait, from CoinGecko's listings) and
closes their accounts, so the rent deposit comes back. Only those verdicts are touched: a token we can't
judge is never burned. Accounts that can't be closed are listed with the reason instead of failing the
transaction.

Permissions lists token accounts with a delegate (an address allowed to move that token, which drainers
rely on) and builds one Revoke for them; it also flags tokens whose creator kept a permanent delegate,
which can move them out of any wallet and can't be revoked.
"""
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction
from solders.compute_budget import set_compute_unit_limit, set_compute_unit_price

from .solana_tx import SendError, TOKEN_2022_PROGRAM, close_account_ix, rpc

FAKE_VERDICTS = {"IMPERSONATOR", "BAIT"}
MAX_CLEAN_PER_TX = 8          # burn + close each: keeps the transaction well under 1232 bytes
CU_PER_CLEAN = 12_000
MAX_REVOKE_PER_TX = 20
CU_PER_REVOKE = 4_000


def burn_checked_ix(account, mint, owner, raw, decimals, program):
    data = bytes([15]) + int(raw).to_bytes(8, "little") + bytes([int(decimals)])
    return Instruction(Pubkey.from_string(program), data, [
        AccountMeta(Pubkey.from_string(account), False, True),
        AccountMeta(Pubkey.from_string(mint), False, True),
        AccountMeta(Pubkey.from_string(owner), True, False),
    ])


def revoke_ix(account, owner, program):
    return Instruction(Pubkey.from_string(program), bytes([5]), [
        AccountMeta(Pubkey.from_string(account), False, True),
        AccountMeta(Pubkey.from_string(owner), True, False),
    ])


def plan_cleanup(accounts, verdicts, owner):
    """Split the owner's accounts of fake tokens into (cleanable, skipped). `verdicts`: {mint: {"verdict",
    "symbol"}} from the portfolio. Anything not rated fake is left alone."""
    clean, skipped = [], []
    for a in accounts:
        v = verdicts.get(a["mint"])
        if not v or v.get("verdict") not in FAKE_VERDICTS:
            continue
        a = dict(a, symbol=v.get("symbol") or "?", verdict=v["verdict"])
        if a["state"] == "frozen":
            skipped.append(dict(a, reason="its creator froze it in your wallet, so it can't be burned or closed"))
        elif a["close_authority"] not in (None, owner):
            skipped.append(dict(a, reason="someone else controls closing this account"))
        elif a["withheld"]:
            skipped.append(dict(a, reason="it holds transfer fees its creator must collect first"))
        else:
            clean.append(a)
    return clean, skipped


def _tx(owner, ixs, cu, cu_price, blockhash):
    if cu_price:
        ixs = [set_compute_unit_limit(cu), set_compute_unit_price(int(cu_price))] + ixs
    bh = Hash.from_string(blockhash) if blockhash else Hash.default()
    msg = MessageV0.try_compile(Pubkey.from_string(owner), ixs, [], bh)
    return VersionedTransaction.populate(msg, [Signature.default()])


def build_cleanup(owner, accounts, cu_price=None, blockhash=None):
    """Burn each fake token's balance and close its account. Returns (tx, deposits_lamports, n)."""
    accounts = accounts[:MAX_CLEAN_PER_TX]
    if not accounts:
        raise SendError("There are no fake tokens to clean up.")
    ixs = []
    for a in accounts:
        if a["amount"] != "0":
            ixs.append(burn_checked_ix(a["address"], a["mint"], owner, a["amount"], a["decimals"], a["program"]))
        ixs.append(close_account_ix(a["address"], owner, a["program"]))
    tx = _tx(owner, ixs, 2_000 + CU_PER_CLEAN * len(accounts), cu_price, blockhash)
    return tx, sum(a["lamports"] for a in accounts), len(accounts)


def delegated(accounts):
    return [a for a in accounts if a.get("delegate")]


def build_revoke(owner, accounts, cu_price=None, blockhash=None):
    accounts = delegated(accounts)[:MAX_REVOKE_PER_TX]
    if not accounts:
        raise SendError("No one else is allowed to move your tokens.")
    tx = _tx(owner, [revoke_ix(a["address"], owner, a["program"]) for a in accounts],
             2_000 + CU_PER_REVOKE * len(accounts), cu_price, blockhash)
    return tx, len(accounts)


def permanent_delegates(accounts):
    """{mint: delegate} for Token-2022 mints held here whose creator kept a permanent delegate."""
    mints = sorted({a["mint"] for a in accounts if a["program"] == str(TOKEN_2022_PROGRAM)})
    out = {}
    for i in range(0, len(mints), 100):
        res = rpc("getMultipleAccounts", [mints[i:i + 100], {"encoding": "jsonParsed"}])["value"]
        for mint, acc in zip(mints[i:i + 100], res):
            try:
                exts = acc["data"]["parsed"]["info"].get("extensions") or []
            except (TypeError, KeyError):
                continue
            for e in exts:
                if e.get("extension") == "permanentDelegate" and (e.get("state") or {}).get("delegate"):
                    out[mint] = e["state"]["delegate"]
    return out
