"""Contract check (#38): what is this Solana program, and can it change under you?

When a site asks your wallet to sign, the program it calls is what you're trusting. Read from the chain:

  - known or not: a short list of well-known programs, by name (being known is a name, not a guarantee)
  - can it change: built into Solana, immutable (no upgrade authority), or upgradeable, and by whom. An authority on
    the ed25519 curve is a single private key; one off the curve can only sign through a program, which is how
    multisigs and DAO votes hold upgrade rights
  - how new: when the code now on chain was deployed
  - published interface: an Anchor IDL account, so its instructions can be named
  - verified source: OtterSec's verified-builds registry, when it has an entry (most programs, even big ones,
    have none, so a missing entry is neutral)

Levels follow the Twin Score's words, never "safe": suspicious (unknown, one key can change it, deployed in the last
week: the drainer pattern), unknown, or clear ("no known threat in the checks performed").
"""
import base64
import time

from solders.pubkey import Pubkey

from .signcheck import KNOWN

UPGRADEABLE = "BPFLoaderUpgradeab1e11111111111111111111111"
NATIVE = "NativeLoader1111111111111111111111111111111"
OLD_LOADERS = {"BPFLoader1111111111111111111111111111111111", "BPFLoader2111111111111111111111111111111111"}
LOADER_V4 = "LoaderV411111111111111111111111111111111111"
NEW_DAYS = 7
MORE_KNOWN = {
    "MarBmsSgKXdrN1egZf5sqe1TMai9K1rChYNDJgjq7aD": "Marinade",
    "SQDS4ep65T869zMMBKyuUq6aD6EgTu8psMjkvj52pCf": "Squads multisig",
    "GovER5Lthms3bLBqWub97yVrMmEogzX7xNjdXpPPCVZw": "SPL Governance",
    "BGUMAp9Gq7iTEuizy4pqaxsTyUCBK68MDfK752saRPUY": "Metaplex Bubblegum",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "Pump.fun AMM",
    "PhoeNiXZ8ByJGLkxNfZRnkUfjvmuYqLR89jjFHGqdXY": "Phoenix",
    "dRiftyHA39MWEi3m9aunc5MzRF1JYuBsbn6VPcn33UH": "Drift",
    "KLend2g3cP87fffoy8q1mQqGKjrxjC8boSyAYavgmjD": "Kamino Lend",
    "MFv2hWf31Z9kbCa1snEPYctwafyhdvnV7FZnsebVacA": "marginfi",
    "SPoo1Ku8WFXoNDMHPsrGSTSG1Y47rzgn41SLUNakuHy": "Stake pool",
    "DCA265Vj8a9CEuX1eb1LWRnDT7uK6q1xMipnNyatn23M": "Jupiter DCA",
    "jupoNjAxXgZ4rjzxzPMP4oxduvQsQtZzyknqvzYNrNu": "Jupiter limit order",
    # common apps that used to get a needless "couldn't verify" (QA round)
    "M2mx93ekt1fmXSVkTrUL9xVFHkmME8HTUi5Cyc5aF7K": "Magic Eden",
    "TSWAPaqyCSx2KABk68Shruf4rp7CxcNi8hAsbdwmHbN": "Tensor swap",
    "TCMPhJdwDryooaGtiocG1u3xcYbRpiJzb283XfCZsDp": "Tensor marketplace",
    "T1pyyaTNZsKv2WcRAB8oVnk93mLJw2XzjtVYqCsaHqt": "Jito tips",
    "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s": "Metaplex token metadata",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "Raydium CLMM",
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "Raydium CPMM",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca Whirlpools",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora DLMM",
    "Eo7WjKq67rjJQSZxS6z3YkapzY3eMj6Xy8X5EQVn5UaB": "Meteora pools",
    "opnb2LAfJYbRMAHHvqjCwQxanZn7ReEHp1k81EohpZb": "OpenBook v2",
    "So1endDq2YkqhipRh3WViPa8hdiSpxWy6z3Z6tMCpAo": "Solend",
}
NAMES = {**KNOWN, **MORE_KNOWN}


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


def _days(seconds):
    d = int(seconds // 86400)
    return "today" if d == 0 else "yesterday" if d == 1 else f"{d} days ago"


def idl_address(program):
    """Where Anchor keeps a program's published interface (IDL)."""
    pid = Pubkey.from_string(program)
    base = Pubkey.find_program_address([], pid)[0]
    return str(Pubkey.create_with_seed(base, "anchor:idl", pid))


def inspect(address, rpc, verified=None, now=None):
    """The contract check for one address, or {"program": False} when it isn't a program."""
    now = now or time.time()
    acc = rpc("getAccountInfo", [address, {"encoding": "jsonParsed"}])["value"]
    if not acc or not acc.get("executable"):
        return {"address": address, "program": False}
    out = {"address": address, "program": True, "name": NAMES.get(address), "loader": acc["owner"],
           "upgradeable": None, "authority": None, "authority_kind": None, "deployed_at": None, "idl": None,
           "verified": None, "repo": None}
    reasons = []

    if acc["owner"] == NATIVE:
        out.update(upgradeable=False, authority_kind="solana")
        reasons.append("It's built into Solana itself.")
    elif acc["owner"] in OLD_LOADERS:
        out["upgradeable"] = False
        reasons.append("It can't be changed: it was deployed with Solana's original loader, which has no upgrades.")
    elif acc["owner"] == UPGRADEABLE:
        info = ((acc.get("data") or {}).get("parsed") or {}).get("info") or {}
        pd = info.get("programData")
        raw = b""
        if pd:
            d = rpc("getAccountInfo", [pd, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 45}}])["value"]
            raw = base64.b64decode(d["data"][0]) if d else b""
        if len(raw) >= 13:
            slot = int.from_bytes(raw[4:12], "little")
            auth = str(Pubkey.from_bytes(raw[13:45])) if raw[12] and len(raw) >= 45 else None
            try:
                t = rpc("getBlockTime", [slot])
            except Exception:
                t = None
            if t:
                out["deployed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
                out["deployed_days"] = round((now - t) / 86400, 1)
            out["authority"] = auth
            out["upgradeable"] = auth is not None
            if auth is None:
                reasons.append("It can't be changed: nobody holds its upgrade key.")
            elif Pubkey.from_string(auth).is_on_curve():
                out["authority_kind"] = "key"
                reasons.append(f"One key can change it at any time: its upgrade authority {_short(auth)} is a single wallet.")
            else:
                out["authority_kind"] = "program"
                reasons.append(f"It can be changed, but not by a single key: its upgrade authority {_short(auth)} "
                               "signs only through a program, which is how multisigs and DAO votes hold it.")
            if t:
                reasons.append(f"The code now on chain was deployed {_days(now - t)} "
                               f"({time.strftime('%d %b %Y', time.gmtime(t))}).")
    elif acc["owner"] == LOADER_V4:
        out["upgradeable"] = None
        reasons.append("It uses Solana's newer loader; we can't yet read who can change it.")

    if acc["owner"] not in (NATIVE,):
        try:
            idl = rpc("getAccountInfo", [idl_address(address), {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}])["value"]
            out["idl"] = bool(idl)
            if idl:
                reasons.append("It publishes its interface (Anchor IDL), so its instructions can be named.")
            elif out["name"] is None:            # a known program's instructions we name ourselves
                reasons.append("It doesn't publish an interface, so its instructions can't be named.")
        except Exception:
            pass
    if verified:
        try:
            v = verified(address) or {}
        except Exception:
            v = {}
        if v.get("is_verified"):
            out.update(verified=True, repo=v.get("repo_url") or None)
            reasons.append("Its source is publicly verified (OtterSec verified builds): the code on chain matches "
                           + (v["repo_url"] if v.get("repo_url") else "a public repository") + ".")

    known = out["name"] is not None or acc["owner"] == NATIVE
    new = out.get("deployed_days") is not None and out["deployed_days"] < NEW_DAYS
    if not known and out["authority_kind"] == "key" and new and not out["verified"]:
        level, title = "suspicious", f"A program one key can change, updated in the last {NEW_DAYS} days"
    elif not known:
        level, title = "unknown", "A program Lookalike doesn't know"
    else:
        level, title = "clear", f"Known program: {out['name'] or 'Solana'}"
    out.update(level=level, title=title, reasons=reasons)
    return out


def as_check(c):
    """A check row (ok / warn) for Check before you sign."""
    who = c["name"] or _short(c["address"])
    detail = " ".join(c["reasons"])
    if c["level"] == "suspicious":
        return {"name": "contract", "level": "warn", "title": f"{who}: {c['title'].lower()}", "contract": c,
                "detail": detail + " An unknown program, deployed days ago, that one person can rewrite at will is "
                                   "how drainers operate. Don't sign unless you know exactly who made it."}
    if c["level"] == "unknown":
        return {"name": "contract", "level": "warn", "title": f"{who}: a program Lookalike doesn't know",
                "contract": c, "detail": detail}
    return {"name": "contract", "level": "ok", "title": f"{who}: known program", "contract": c, "detail": detail}
