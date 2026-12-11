"""A wallet's history in plain words (#53): what each transaction did to this wallet.

The Solana node describes each instruction (jsonParsed), and balance changes say what moved. One transaction becomes
one entry: money sent or received, a swap, a permission given or taken back, accounts closed or burned, an app used,
or a danger (your account handed to someone else). Spam (dust, bait) is marked so the page can hide it.

Paginated on purpose: a page is one signatures call plus one call per transaction, and each parsed transaction is
cached for good (transactions never change), so the public node is asked as little as possible.
"""
import time

from .contract import NAMES
from .watch import NATIVE, STABLES, is_dust, parse_tx

PLUMBING = {"ComputeBudget111111111111111111111111111111", "11111111111111111111111111111111",
            "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
            "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL", "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
            "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo"}
MAX_PAGE = 25
LIGHTHOUSE = "L2TExMFKdjpN9kozasaurPirfHy9P8sbXoAN1qA3S95"     # Phantom adds its own checks to what it signs


def _all_instructions(tx):
    """Top-level instructions, then those other programs made on its behalf (inner), in order."""
    top = tx["transaction"]["message"]["instructions"]
    inner = [i for group in (tx["meta"] or {}).get("innerInstructions") or [] for i in group.get("instructions") or []]
    return top, top + inner


def classify(tx, wallet):
    """One entry for one parsed transaction, seen from `wallet`."""
    msg, meta = tx["transaction"]["message"], tx["meta"] or {}
    keys = msg["accountKeys"]
    signers = [k["pubkey"] for k in keys if isinstance(k, dict) and k.get("signer")]
    e = {"sig": tx["transaction"]["signatures"][0], "at": tx.get("blockTime"), "ok": meta.get("err") is None,
         "signed": wallet in signers, "fee_sol": (meta.get("fee") or 0) / 1e9 if keys and
         (keys[0]["pubkey"] if isinstance(keys[0], dict) else keys[0]) == wallet else 0,
         "out": [], "in": [], "approvals": [], "revokes": 0, "handed": [], "closed": 0, "burned": [],
         "programs": [], "unknown_programs": [], "nonce": False}
    top, every = _all_instructions(tx)

    for i, ins in enumerate(top):
        pid = ins.get("programId")
        if pid and pid not in PLUMBING and pid not in e["programs"]:
            e["programs"].append(pid)
        p = ins.get("parsed") if isinstance(ins.get("parsed"), dict) else {}
        if pid == "11111111111111111111111111111111" and p.get("type") == "advanceNonce" and i <= 2:
            e["nonce"] = True
    e["unknown_programs"] = [p for p in e["programs"] if p not in NAMES]
    e["programs"] = [NAMES.get(p, p) for p in e["programs"]]

    for ins in every:
        p = ins.get("parsed") if isinstance(ins.get("parsed"), dict) else {}
        t, info = p.get("type"), p.get("info") or {}
        owner = info.get("owner") or info.get("authority") or info.get("multisigOwner")
        if t in ("approve", "approveChecked") and owner == wallet:
            amt = (info.get("tokenAmount") or {}).get("uiAmountString") or info.get("amount")
            e["approvals"].append({"delegate": info.get("delegate"), "account": info.get("source"),
                                   "mint": info.get("mint"), "amount": amt})
        elif t == "revoke" and owner == wallet:
            e["revokes"] += 1
        elif t == "setAuthority" and info.get("authority") == wallet and info.get("newAuthority") not in (None, wallet):
            e["handed"].append({"account": info.get("account"), "to": info.get("newAuthority"),
                                "what": info.get("authorityType")})
        elif t == "assign" and info.get("account") == wallet:
            e["handed"].append({"account": wallet, "to": info.get("owner"), "what": "wallet"})
        elif t == "closeAccount" and owner == wallet:
            e["closed"] += 1
        elif t in ("burn", "burnChecked") and owner == wallet:
            amt = (info.get("tokenAmount") or {}).get("uiAmountString") or info.get("amount")
            e["burned"].append({"mint": info.get("mint"), "amount": amt})

    if e["ok"]:
        moved = parse_tx(tx, wallet)
        e["out"] = [{"to": to, "mint": m, "amount": round(a, 9)} for to, m, _, a in moved["out"]]
        e["in"] = [{"from": fr, "mint": m, "amount": round(a, 9)} for fr, m, _, a in moved["in"]]

    e["kind"] = _kind(e)
    e["spam"] = e["kind"] == "receive" and not e["signed"] and all(
        is_dust(x["mint"], x["amount"]) for x in e["in"])
    return e


def _kind(e):
    if not e["ok"]:
        return "failed"
    if e["handed"]:
        return "danger"
    if e["approvals"]:
        return "approve"
    out_m = {x["mint"] for x in e["out"]}
    in_m = {x["mint"] for x in e["in"]}
    if e["signed"] and out_m and in_m and out_m != in_m:
        return "swap"
    if e["out"] and not e["in"]:
        return "send"
    if e["in"] and not e["out"]:
        return "receive"
    if e["revokes"]:
        return "revoke"
    if e["closed"] or e["burned"]:
        return "cleanup"
    if e["programs"]:
        return "app"
    return "other"


def page(wallet, rpc, before=None, limit=5, cache=None, batch=None, chunk=5, pause=1.5):
    """{"entries": [...], "next": <signature to continue from> or None}. Transactions not yet seen are read in
    batches (`batch(method, params_list)`) and cached for good (`cache` = (get, put)), so a page already seen costs
    one call."""
    limit = max(1, min(int(limit), MAX_PAGE))
    params = {"limit": limit}
    if before:
        params["before"] = before
    sigs = [s["signature"] for s in rpc("getSignaturesForAddress", [wallet, params]) or []]
    got = {}
    for sig in sigs:
        e = cache[0](f"htx:{wallet}:{sig}") if cache else None
        if e is not None:
            got[sig] = e
    todo = [sig for sig in sigs if sig not in got]
    opts = {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}
    for i in range(0, len(todo), chunk):
        if i:
            time.sleep(pause)                    # small bursts: the public node limits each IP
        part = todo[i:i + chunk]
        txs = batch("getTransaction", [[sig, opts] for sig in part]) if batch else \
            [rpc("getTransaction", [sig, opts]) for sig in part]
        for sig, tx in zip(part, txs):
            if not tx:
                continue
            got[sig] = classify(tx, wallet)
            if cache:
                cache[1](f"htx:{wallet}:{sig}", 30 * 86400, got[sig])
    return {"entries": [got[s] for s in sigs if s in got], "next": sigs[-1] if len(sigs) == limit else None}


def transfer_rows(wallet, entries):
    """Entries -> rows shaped like CoinGecko's wallet transfers, newest first: the fallback when CoinGecko has no
    transfers for a wallet (new or small wallets aren't in its index yet), so the scan reads the same history the
    History tab shows. Only plain payments, like CoinGecko's transfers: swaps, apps and account clean-ups move
    money to pools, fee and token accounts, which aren't people this wallet deals with."""
    from datetime import datetime, timezone
    rows = []
    for e in entries:
        if not e.get("ok") or not e.get("at") or e.get("kind") not in ("send", "receive") or e.get("closed") \
                or e.get("burned") or [p for p in e.get("programs") or [] if p != LIGHTHOUSE]:
            continue
        ts = datetime.fromtimestamp(e["at"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for d, key, items in (("out", "to", e.get("out") or []), ("in", "from", e.get("in") or [])):
            for x in items:
                cp = x.get(key)
                if not cp or cp == wallet:
                    continue
                sol = x.get("mint") == NATIVE
                rows.append({"direction": d, "from_address": cp if d == "in" else wallet,
                             "to_address": cp if d == "out" else wallet, "token_address": x.get("mint"),
                             "symbol": "SOL" if sol else None, "name": "Solana" if sol else "",
                             "amount": str(x.get("amount")), "block_timestamp": ts, "tx_hash": e.get("sig", "")})
    return rows


def symbols(entries):
    """Mints that need a name on this page (SOL and stablecoins are named here)."""
    out = set()
    for e in entries:
        for x in e["out"] + e["in"] + e["burned"] + e["approvals"]:
            if x.get("mint") and x["mint"] != NATIVE and x["mint"] not in STABLES:
                out.add(x["mint"])
    return sorted(out)
