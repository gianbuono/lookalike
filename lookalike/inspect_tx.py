"""Inspect a transaction someone else built (today: Jupiter swaps) before the user signs it.

Bounded on purpose: Lookalike doesn't claim to understand every Solana program. It checks the top-level
instructions against the programs a swap should use, and looks for the few things that must never ride along
with a swap: granting someone power over your tokens (Approve), handing over an account (SetAuthority),
closing an account into someone else's wallet, sending SOL away, or reassigning your wallet. Address lookup
tables are resolved first. If the transaction can't be decoded, the answer is "couldn't verify", never a pass.
"""
import base64

from solders.transaction import VersionedTransaction

from .solana_tx import ATA_PROGRAM, SYSTEM_PROGRAM, TOKEN_2022_PROGRAM, TOKEN_PROGRAM, ata

COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111"
JUPITER_V6 = "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"
MEMO = {"MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr", "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo"}
WSOL = "So11111111111111111111111111111111111111112"

NAMES = {COMPUTE_BUDGET: "Compute budget", str(SYSTEM_PROGRAM): "System", str(TOKEN_PROGRAM): "Token",
         str(TOKEN_2022_PROGRAM): "Token-2022", str(ATA_PROGRAM): "Token account setup", JUPITER_V6: "Jupiter",
         **{m: "Memo" for m in MEMO}}
SWAP_PROGRAMS = set(NAMES)
TOKEN_PROGRAMS = {str(TOKEN_PROGRAM), str(TOKEN_2022_PROGRAM)}


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


def account_keys(msg, fetch_lookup_table):
    """Static keys, then the writable and read-only keys loaded from lookup tables, in Solana's order."""
    keys = [str(k) for k in msg.account_keys]
    writable, readonly = [], []
    for lk in getattr(msg, "address_table_lookups", None) or []:
        table = fetch_lookup_table(str(lk.account_key))
        writable += [table[i] for i in lk.writable_indexes]
        readonly += [table[i] for i in lk.readonly_indexes]
    return keys + writable + readonly


def inspect(tx_b64, owner, fetch_lookup_table, allowed=SWAP_PROGRAMS):
    """{"ok": bool | None, "programs": [names], "issues": [plain sentences]}. ok None = couldn't verify."""
    try:
        msg = VersionedTransaction.from_bytes(base64.b64decode(tx_b64)).message
        keys = account_keys(msg, fetch_lookup_table)
    except Exception as e:
        return {"ok": None, "programs": [], "issues": [f"couldn't decode the transaction ({type(e).__name__})"]}
    from solders.pubkey import Pubkey
    own_wsol = {str(ata(Pubkey.from_string(owner), Pubkey.from_string(WSOL), TOKEN_PROGRAM))}
    programs, issues = [], []
    for ix in msg.instructions:
        pid = keys[ix.program_id_index]
        accts = [keys[i] for i in ix.accounts]
        data = bytes(ix.data)
        name = NAMES.get(pid, f"unknown program {_short(pid)}")
        if name not in programs:
            programs.append(name)
        if pid not in allowed:
            issues.append(f"it calls {name}, which a swap doesn't need")
        if pid in TOKEN_PROGRAMS and data:
            op = data[0]
            if op in (4, 13):
                issues.append(f"it gives {_short(accts[2] if op == 13 else accts[1])} permission to move tokens from your account")
            elif op == 6:
                issues.append(f"it changes who controls the account {_short(accts[0])}")
            elif op == 9 and len(accts) > 1 and accts[1] != owner:
                issues.append(f"it closes an account and sends its balance to {_short(accts[1])}")
        if pid == str(SYSTEM_PROGRAM) and len(data) >= 4:
            op = int.from_bytes(data[:4], "little")
            if op == 2 and accts and accts[0] == owner and accts[1] not in own_wsol and accts[1] != owner:
                lamports = int.from_bytes(data[4:12], "little") if len(data) >= 12 else 0
                issues.append(f"it sends {lamports / 1e9:g} SOL from your wallet to {_short(accts[1])}")
            elif op in (1, 10) and accts and accts[0] == owner:
                issues.append("it hands your wallet to another program")
    return {"ok": not issues, "programs": programs, "issues": issues}


def intent_check(result):
    """The swap check row for an inspection result."""
    shown = ", ".join(result["programs"]) or "nothing"
    if result["ok"] is None:
        return {"name": "intent", "level": "warn", "title": "Couldn't verify the swap transaction",
                "detail": f"We couldn't read every instruction ({'; '.join(result['issues'])}). "
                          "The simulation still ran, but sign only if you trust the source."}
    if not result["ok"]:
        return {"name": "intent", "level": "block", "title": "The swap transaction does more than swap",
                "detail": "It " + "; it ".join(i[3:] if i.startswith("it ") else i for i in result["issues"]) +
                          f". Programs: {shown}. Don't sign it."}
    return {"name": "intent", "level": "ok", "title": "Inspected: it only swaps",
            "detail": f"Every instruction is one a swap needs ({shown}). Nothing grants permissions, "
                      "changes ownership or sends your SOL elsewhere."}
