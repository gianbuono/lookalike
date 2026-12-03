"""Build unsigned transfers and simulate them as the sending wallet. We never hold keys: the wallet signs.

- SOL: a System Program transfer.
- Tokens (SPL Token or Token-2022): TransferChecked between associated token accounts, creating the
  recipient's account first if it doesn't exist (idempotent create, paid by the sender).
- Simulation runs the real transaction on a Solana node with signature checks off, so it works for any
  wallet without its keys, and reports what would actually happen (errors, fees, balance changes).
"""
import base64
import logging
import os
import threading
import time
from decimal import ROUND_DOWN, Decimal

import httpx
from solders.compute_budget import set_compute_unit_limit, set_compute_unit_price
from solders.hash import Hash
from solders.instruction import AccountMeta, Instruction
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.system_program import TransferParams, transfer
from solders.transaction import VersionedTransaction

logging.getLogger("httpx").setLevel(logging.WARNING)     # its request log would print the node URL, key included
PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
# Optional: a dedicated node (e.g. Helius) for what people ask for. Without it everything uses the public node.
RPC_URL = os.environ.get("SOLANA_RPC_URL") or PUBLIC_RPC
RPC_DAILY = int(os.environ.get("SOLANA_RPC_DAILY") or 20000)      # calls a day on the dedicated node, then public
SYSTEM_PROGRAM = Pubkey.from_string("11111111111111111111111111111111")
TOKEN_PROGRAM = Pubkey.from_string("TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA")
TOKEN_2022_PROGRAM = Pubkey.from_string("TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
ATA_PROGRAM = Pubkey.from_string("ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL")
NATIVE_MINTS = {"SOL", "11111111111111111111111111111111", "So11111111111111111111111111111111111111112"}
LAMPORTS = 10 ** 9
SLIPPAGE_MSG = "The price moved more than your 1% limit between the quote and now. Run the check again."


class SendError(ValueError):
    """A problem with the request that the user can fix (bad amount, unknown token...)."""


def to_raw(amount, decimals):
    """UI amount (string or number) -> integer base units, rounding down. Rejects zero and negatives."""
    try:
        d = Decimal(str(amount))
    except Exception as e:
        raise SendError("Enter the amount as a number.") from e
    if not d.is_finite():
        raise SendError("Enter the amount as a number.")
    if d <= 0:
        raise SendError("The amount has to be more than zero.")
    raw = int((d * (Decimal(10) ** decimals)).to_integral_value(rounding=ROUND_DOWN))
    if raw == 0:
        raise SendError(f"That amount is smaller than this token allows ({decimals} decimals).")
    if raw >= 2 ** 64:
        raise SendError("That amount is far larger than any balance.")
    return raw


def ata(owner, mint, token_program=TOKEN_PROGRAM):
    return Pubkey.find_program_address([bytes(owner), bytes(token_program), bytes(mint)], ATA_PROGRAM)[0]


def create_ata_idempotent(payer, owner, mint, token_program):
    return Instruction(ATA_PROGRAM, bytes([1]), [
        AccountMeta(payer, True, True), AccountMeta(ata(owner, mint, token_program), False, True),
        AccountMeta(owner, False, False), AccountMeta(mint, False, False),
        AccountMeta(SYSTEM_PROGRAM, False, False), AccountMeta(token_program, False, False),
    ])


def transfer_checked(owner, dest_owner, mint, raw, decimals, token_program):
    data = bytes([12]) + raw.to_bytes(8, "little") + bytes([decimals])
    return Instruction(token_program, data, [
        AccountMeta(ata(owner, mint, token_program), False, True), AccountMeta(mint, False, False),
        AccountMeta(ata(dest_owner, mint, token_program), False, True), AccountMeta(owner, True, False),
    ])


CU_LIMIT_SOL = 2_000          # a SOL transfer uses ~450 compute units with the budget instructions
CU_LIMIT_TOKEN = 40_000       # creating the recipient's token account (~25k) + TransferChecked (~6k)
PRIORITY_FLOOR = 100_000      # micro-lamports per compute unit: enough to not be dropped on a quiet network
PRIORITY_CAP = 2_000_000


def priority_price(accounts, url=None):
    """Priority fee (micro-lamports per compute unit): the network's recent 75th percentile for these
    accounts, within [PRIORITY_FLOOR, PRIORITY_CAP]. Without one, transfers get dropped when it's busy."""
    try:
        fees = sorted(f["prioritizationFee"] for f in rpc("getRecentPrioritizationFees", [list(accounts)], url))
    except RuntimeError:
        fees = []
    p75 = fees[int(len(fees) * 0.75)] if fees else 0
    return max(PRIORITY_FLOOR, min(PRIORITY_CAP, p75))


def build_transfer(sender, recipient, amount, mint=None, decimals=None, token_program=None,
                   blockhash=None, cu_price=None, reference=None):
    """Return (unsigned VersionedTransaction, details). For tokens, `decimals` and `token_program` come from
    the mint (see `mint_info`). `blockhash` defaults to a placeholder: simulation replaces it and the wallet
    refreshes it before signing."""
    try:
        frm, to = Pubkey.from_string(sender), Pubkey.from_string(recipient)
    except ValueError as e:
        raise SendError("That doesn't look like a Solana address.") from e
    if frm == to:
        raise SendError("That's the same wallet you're sending from.")

    if mint is None or mint in NATIVE_MINTS:
        raw = to_raw(amount, 9)
        ixs = [transfer(TransferParams(from_pubkey=frm, to_pubkey=to, lamports=raw))]
        details = {"kind": "SOL", "raw": raw, "decimals": 9}
    else:
        if decimals is None or token_program is None:
            raise SendError("Token details are missing.")
        m, prog = Pubkey.from_string(mint), Pubkey.from_string(str(token_program))
        raw = to_raw(amount, decimals)
        ixs = [create_ata_idempotent(frm, to, m, prog), transfer_checked(frm, to, m, raw, decimals, prog)]
        details = {"kind": "TOKEN", "raw": raw, "decimals": decimals, "token_program": str(prog),
                   "recipient_token_account": str(ata(to, m, prog))}

    if reference:
        # Solana Pay: a read-only key on the transfer instruction, so the payment can be found by it later.
        last = ixs[-1]
        ixs[-1] = Instruction(last.program_id, bytes(last.data),
                              list(last.accounts) + [AccountMeta(Pubkey.from_string(reference), False, False)])
        details["reference"] = reference
    if cu_price:
        limit = CU_LIMIT_SOL if details["kind"] == "SOL" else CU_LIMIT_TOKEN
        ixs = [set_compute_unit_limit(limit), set_compute_unit_price(int(cu_price))] + ixs
        details["priority_fee_lamports"] = limit * int(cu_price) // 1_000_000
    bh = Hash.from_string(blockhash) if blockhash else Hash.default()
    msg = MessageV0.try_compile(frm, ixs, [], bh)
    tx = VersionedTransaction.populate(msg, [Signature.default()])
    return tx, details


MAX_CLOSES_PER_TX = 20       # keeps the transaction well under Solana's 1232-byte limit
CU_PER_CLOSE = 4_000


_ta_cache, _ta_lock, _ta_locks = {}, threading.Lock(), {}
TA_TTL = 5.0        # seconds: one page load asks for the same wallet's accounts from several places at once


def token_accounts(owner, url=None):
    """Every token account the owner has, in both token programs, as plain dicts. Concurrent asks for the same
    wallet share one answer for a few seconds: it's the node's most limited call."""
    key = (owner, url)
    with _ta_lock:                       # held only to find this wallet's own lock: never during a node read
        lock = _ta_locks.setdefault(key, threading.Lock())
        if len(_ta_locks) > 2000:
            _ta_locks.clear()
            _ta_locks[key] = lock
    with lock:
        hit = _ta_cache.get(key)
        if hit and time.monotonic() - hit[0] < TA_TTL:
            return [dict(a) for a in hit[1]]
        out = _token_accounts(owner, url)
        _ta_cache[key] = (time.monotonic(), out)
        if len(_ta_cache) > 500:
            _ta_cache.clear()
        return [dict(a) for a in out]


def _token_accounts(owner, url=None, commitment=None):
    out = []
    opts = {"encoding": "jsonParsed", **({"commitment": commitment} if commitment else {})}
    for program in (TOKEN_PROGRAM, TOKEN_2022_PROGRAM):
        res = rpc("getTokenAccountsByOwner", [owner, {"programId": str(program)}, opts], url)
        for a in res["value"]:
            info = a["account"]["data"]["parsed"]["info"]
            out.append({"address": a["pubkey"], "mint": info["mint"], "program": str(program),
                        "amount": info["tokenAmount"]["amount"], "ui_amount": info["tokenAmount"]["uiAmountString"],
                        "decimals": info["tokenAmount"]["decimals"], "lamports": a["account"]["lamports"],
                        "state": info.get("state"), "close_authority": info.get("closeAuthority"),
                        "delegate": info.get("delegate"),
                        "delegated_amount": (info.get("delegatedAmount") or {}).get("uiAmountString"),
                        "extensions": [e.get("extension") for e in info.get("extensions") or []],
                        "withheld": next((int(e["state"].get("withheldAmount", 0)) for e in info.get("extensions") or []
                                          if e.get("extension") == "transferFeeAmount"), 0)})
    return out


def closable(accounts, owner):
    """Empty accounts the owner can close: zero balance, not frozen, and closable by the owner (no other close
    authority). Token-2022 transfer fees held in one are harvested to the mint first (see `close_ixs`)."""
    return [a for a in accounts if a["amount"] == "0" and a["state"] != "frozen"
            and a["close_authority"] in (None, owner)]


def harvest_ix(mint, accounts, program=None):
    """Token-2022: transfer fees held in token accounts go back to the coin's mint. Anyone may do this, and an
    account holding such fees can't be closed until it's done (TransferFeeExtension, HarvestWithheldTokensToMint)."""
    return Instruction(Pubkey.from_string(str(program or TOKEN_2022_PROGRAM)), bytes([26, 4]),
                       [AccountMeta(Pubkey.from_string(mint), False, True)] +
                       [AccountMeta(Pubkey.from_string(a), False, True) for a in accounts])


def close_ixs(a, owner):
    """Close one account, harvesting any Token-2022 fees it holds first."""
    pre = [harvest_ix(a["mint"], [a["address"]], a["program"])] if a.get("withheld") else []
    return pre + [close_account_ix(a["address"], owner, a["program"])]


def close_account_ix(account, owner, program):
    return Instruction(Pubkey.from_string(program), bytes([9]), [
        AccountMeta(Pubkey.from_string(account), False, True),   # the empty account
        AccountMeta(Pubkey.from_string(owner), False, True),     # its rent goes back to the owner
        AccountMeta(Pubkey.from_string(owner), True, False),     # the owner signs
    ])


def build_close(owner, accounts, cu_price=None, blockhash=None):
    """Unsigned transaction closing up to MAX_CLOSES_PER_TX empty accounts; returns (tx, reclaimed_lamports)."""
    accounts = accounts[:MAX_CLOSES_PER_TX]
    if not accounts:
        raise SendError("There are no empty token accounts to close.")
    bh = Hash.from_string(blockhash) if blockhash else Hash.default()

    def make(accts):
        ixs = [ix for a in accts for ix in close_ixs(a, owner)]
        if cu_price:
            ixs = [set_compute_unit_limit(1_000 + CU_PER_CLOSE * len(accts)), set_compute_unit_price(int(cu_price))] + ixs
        return VersionedTransaction.populate(MessageV0.try_compile(Pubkey.from_string(owner), ixs, [], bh),
                                             [Signature.default()])
    # as many as fit in Solana's 1,232 bytes (an account holding Token-2022 fees also needs its mint)
    n = len(accounts)
    while n > 1 and len(bytes(make(accounts[:n]))) > 1232:
        n -= 1
    return make(accounts[:n]), sum(a["lamports"] for a in accounts[:n])


def tx_base64(tx):
    return base64.b64encode(bytes(tx)).decode()


def with_blockhash(tx_b64, blockhash):
    """The same unsigned transaction with a new recent blockhash, so it's fresh at the moment of signing.
    Instructions, accounts and lookup tables are unchanged; signatures are reset."""
    try:
        tx = VersionedTransaction.from_bytes(base64.b64decode(tx_b64))
    except Exception as e:
        raise SendError("That isn't a valid transaction.") from e
    m = tx.message
    if not isinstance(m, MessageV0):
        raise SendError("Only versioned transactions can be refreshed.")
    new = MessageV0(m.header, m.account_keys, Hash.from_string(blockhash), m.instructions, m.address_table_lookups)
    return tx_base64(VersionedTransaction.populate(new, [Signature.default()] * m.header.num_required_signatures))


def require_signed(tx_b64):
    """Refuse anything that isn't fully and validly signed (some nodes accept unsigned transactions and
    answer with an all-zeros signature)."""
    try:
        tx = VersionedTransaction.from_bytes(base64.b64decode(tx_b64))
    except Exception as e:
        raise SendError("That isn't a valid transaction.") from e
    if not tx.signatures or any(s == Signature.default() for s in tx.signatures) or not all(tx.verify_with_results()):
        raise SendError("The transaction isn't signed by the wallet.")
    return str(tx.signatures[0])


def send_signed(tx_b64, url=None):
    """Submit a signed transaction; returns its signature. Preflight on, so obvious failures come back now."""
    require_signed(tx_b64)
    return rpc("sendTransaction", [tx_b64, {"encoding": "base64", "skipPreflight": False,
                                            "preflightCommitment": "confirmed", "maxRetries": 0}], url)


def rebroadcast(tx_b64, signature, seconds=75, every=2.0, url=None):
    """Re-submit until the network has it (confirmed) or the blockhash has surely expired. Run in a thread."""
    import time
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            st = rpc("getSignatureStatuses", [[signature]], url)["value"][0]
            if st and (st.get("err") or st.get("confirmationStatus") in ("confirmed", "finalized")):
                return
            rpc("sendTransaction", [tx_b64, {"encoding": "base64", "skipPreflight": True, "maxRetries": 0}], url)
        except Exception:
            pass
        time.sleep(every)


# -- RPC ------------------------------------------------------------------------------------------------------

BUSY_MSG = "The Solana network is busy right now. Try again in a few seconds."
RPC_RETRIES = 3


def _busy(r, body):
    msg = str(((body or {}).get("error") or {}).get("message") or "").lower()
    return r.status_code == 429 or "too many requests" in msg or "rate limit" in msg


class NodeDown(RuntimeError):
    """The node didn't serve the call (busy, unreachable, key refused or out of credits): another node may."""


_fast = {"day": None, "used": 0}
_fast_lock = threading.Lock()


def _take_fast(n):
    """Whether the dedicated node can take `n` more calls today (a daily budget, so a shared key isn't drained)."""
    if RPC_URL == PUBLIC_RPC:
        return False
    with _fast_lock:
        day = time.gmtime()[:3]
        if _fast["day"] != day:
            _fast.update(day=day, used=0)
        if _fast["used"] + n > RPC_DAILY:
            return False
        _fast["used"] += n
        return True


def _route(call, n, url):
    """The dedicated node first (one quick retry), then the public node; or just `url` when given."""
    if url:
        return call(url, RPC_RETRIES)
    if _take_fast(n):
        try:
            return call(RPC_URL, 1)
        except NodeDown:
            pass
    return call(PUBLIC_RPC, RPC_RETRIES)


def rpc(method, params, url=None):
    """One JSON-RPC call, on the dedicated node if there is one, else (or if it fails) on the public node."""
    return _route(lambda u, tries: _rpc(method, params, u, tries), 1, url)


def rpc_batch(method, params_list, url=None):
    """Several calls of one method in one JSON-RPC batch: the public node answers a batch of 10 transactions in
    about the time of two single calls. Results in order; None for any call that failed."""
    if not params_list:
        return []
    return _route(lambda u, tries: _rpc_batch(method, params_list, u, tries), len(params_list), url)


def _rpc(method, params, url, retries):
    """The public node limits each IP (and the twin watch shares ours): when it says it's busy, wait as it asks
    (or 0.6, 1.2, 2.4 s) and try again, a few times, before giving up."""
    for attempt in range(retries + 1):
        try:
            r = httpx.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=30)
        except httpx.HTTPError:                 # the node didn't answer at all: same as busy
            if attempt < retries:
                time.sleep(0.6 * 2 ** attempt)
                continue
            raise NodeDown(BUSY_MSG)
        try:
            body = r.json()
        except ValueError:
            body = None
        if _busy(r, body) and attempt < retries:
            try:
                wait = min(float(r.headers.get("retry-after") or 0), 5.0)
            except ValueError:
                wait = 0
            time.sleep(wait or 0.6 * 2 ** attempt)
            continue
        if _busy(r, body) or r.status_code in (401, 402, 403) or r.status_code >= 500:
            raise NodeDown(BUSY_MSG)
        if body is None:
            raise NodeDown(f"Solana RPC {method}: HTTP {r.status_code}")
        if "error" in body:
            raise RuntimeError(f"Solana RPC {method}: {body['error'].get('message')}")
        return body["result"]


def _rpc_batch(method, params_list, url, retries):
    payload = [{"jsonrpc": "2.0", "id": i, "method": method, "params": p} for i, p in enumerate(params_list)]
    for attempt in range(retries + 1):
        try:
            r = httpx.post(url, json=payload, timeout=60)
        except httpx.HTTPError:
            if attempt < retries:
                time.sleep(0.6 * 2 ** attempt)
                continue
            raise NodeDown(BUSY_MSG)
        try:
            body = r.json()
        except ValueError:
            body = None
        busy = r.status_code == 429 or (isinstance(body, dict) and _busy(r, body)) or \
            (isinstance(body, list) and any(_busy(r, b) for b in body if isinstance(b, dict) and "error" in b))
        if busy and attempt < retries:
            time.sleep(0.6 * 2 ** attempt)
            continue
        if busy or r.status_code in (401, 402, 403) or r.status_code >= 500:
            raise NodeDown(BUSY_MSG)
        if not isinstance(body, list):
            raise NodeDown(f"Solana RPC {method}: unexpected answer to a batch")
        by_id = {b.get("id"): b.get("result") for b in body if isinstance(b, dict)}
        return [by_id.get(i) for i in range(len(params_list))]


def mint_info(mint, url=None):
    """(decimals, token_program) for a mint, read from the chain."""
    acc = rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}], url)["value"]
    if not acc:
        raise SendError("That token mint doesn't exist on Solana.")
    if acc["owner"] not in (str(TOKEN_PROGRAM), str(TOKEN_2022_PROGRAM)):
        raise SendError("That address isn't a token mint.")
    return acc["data"]["parsed"]["info"]["decimals"], acc["owner"]


def mint_flags(mint, url=None):
    """Risky powers and Token-2022 extensions of a mint, read from the chain.

    Returns {"decimals", "program", "mint_authority", "freeze_authority", "extensions": [...],
    "transfer_fee_bps"}. Classic SPL mints have no extensions."""
    acc = rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}], url)["value"]
    if not acc or acc["owner"] not in (str(TOKEN_PROGRAM), str(TOKEN_2022_PROGRAM)):
        raise SendError("That address isn't a token mint.")
    info = acc["data"]["parsed"]["info"]
    exts = info.get("extensions") or []
    fee_bps, default_state, paused = None, None, None
    for e in exts:
        st = e.get("state") or {}
        if e.get("extension") == "transferFeeConfig":
            fee_bps = (st.get("newerTransferFee") or {}).get("transferFeeBasisPoints")
        elif e.get("extension") == "defaultAccountState":
            default_state = st.get("accountState")
        elif e.get("extension") == "pausableConfig":
            paused = bool(st.get("paused"))
    return {"decimals": info["decimals"], "program": acc["owner"], "mint_authority": info.get("mintAuthority"),
            "freeze_authority": info.get("freezeAuthority"), "extensions": [e.get("extension") for e in exts],
            "transfer_fee_bps": fee_bps, "default_state": default_state, "paused": paused}


def token_balance_raw(owner, mint, program, url=None):
    """The owner's balance of a token in base units (its associated account), or of SOL in lamports."""
    if mint in NATIVE_MINTS:
        return rpc("getBalance", [owner], url)["value"]
    acct = str(ata(Pubkey.from_string(owner), Pubkey.from_string(mint), Pubkey.from_string(program)))
    try:
        return int(rpc("getTokenAccountBalance", [acct], url)["value"]["amount"])
    except RuntimeError:
        return 0  # no account yet


def simulate_b64(tx_b64, watch=(), url=None):
    res = rpc("simulateTransaction", [tx_b64, {
        "encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True, "commitment": "confirmed",
        "accounts": {"addresses": list(watch), "encoding": "jsonParsed"},
    }], url)["value"]
    logs = res.get("logs") or []
    return {"ok": res.get("err") is None, "error": explain(res.get("err"), logs), "units": res.get("unitsConsumed"),
            "accounts_after": res.get("accounts"), "logs_tail": logs[-4:], "err": res.get("err")}


def simulate(tx, watch=(), url=None):
    """Simulate as the fee payer, signatures off, with a fresh blockhash. Returns a plain dict."""
    res = rpc("simulateTransaction", [tx_base64(tx), {
        "encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True, "commitment": "confirmed",
        "accounts": {"addresses": list(watch), "encoding": "jsonParsed"},
    }], url)["value"]
    logs = res.get("logs") or []
    return {
        "ok": res.get("err") is None,
        "error": explain(res.get("err"), logs),
        "units": res.get("unitsConsumed"),
        "accounts_after": res.get("accounts"),
        "logs_tail": logs[-4:],
        "err": res.get("err"),
    }


def explain(err, logs):
    """A sentence a person can act on, from a Solana error."""
    if err is None:
        return None
    text = " ".join(logs).lower() + " " + str(err).lower()
    if "0x1771" in text or "'custom': 6001" in text:     # Jupiter: SlippageToleranceExceeded
        return SLIPPAGE_MSG
    if "insufficientfundsforrent" in text and "'account_index': 0" in text:
        return ("This wallet needs a little more SOL first: Solana keeps about 0.0009 SOL in every wallet, and "
                "paying the network fee would take it below that. Add about 0.001 SOL and try again.")
    if "insufficient lamports" in text or "insufficientfundsforrent" in text:
        return "Not enough SOL to cover this amount plus the network fee."
    if "error: insufficient funds" in text:          # the token program's own message
        return "Not enough of this token in the wallet."
    if "insufficientfundsforfee" in text or "insufficient funds" in text:
        return "Not enough SOL to pay the network fee."
    if "accountnotfound" in text:
        return "The sending wallet has no SOL to pay the network fee."
    if "invalidaccountdata" in text or "owner does not match" in text:
        return "The wallet doesn't hold this token."
    return f"The transaction would fail: {err}"
