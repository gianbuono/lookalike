"""Payment requests with a verified address (#40): the flip side of "Prove it's your wallet" (#39).

Ana asks to be paid: an amount, a token, what it's for. She signs the request with the wallet that will receive the
money, so the link can only ever carry an address she controls. Marco opens the link and pays that address: never
one copied from his history. He can pay from the browser (Lookalike's checked send) or from his phone (Solana Pay).

Each request has a Solana Pay reference key, added to the transfer as a read-only account, so the payment can be
found on chain and the request marked paid by itself, whichever way it was paid.
"""
import secrets
import time
from decimal import Decimal, InvalidOperation

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.signature import Signature

from .prove import SITE, ProofError

TTL = 30 * 86400
NATIVE = "SOL"
TOKENS = {"SOL": None, "USDC": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
          "USDT": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}


def _amount(a):
    try:
        d = Decimal(str(a).replace(",", ".").strip())
    except (InvalidOperation, ValueError):
        raise ProofError("That amount isn't a number.")
    if d <= 0 or d > Decimal("1000000000"):
        raise ProofError("Pick an amount above zero.")
    return format(d.normalize(), "f")


def message(r):
    """The exact text the payee signs: what is being asked, to which address, and that it moves no money."""
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(r["created"]))
    what = f"For: {r['label']}\n" if r.get("label") else ""
    note = f"Note: {r['note']}\n" if r.get("note") else ""
    return (f"Lookalike payment request\n\n"
            f"Pay {r['amount']} {r['symbol']} to this wallet:\n{r['address']}\n\n"
            f"{what}{note}"
            f"Code: {r['code']}\nCreated: {when} on {SITE}\n\n"
            f"Signing this message proves this address is mine. It does not authorise any transaction.")


def start(db, address, amount, symbol, label="", note="", now=None):
    """An unsigned request: the payee signs `message` next, with the receiving wallet."""
    now = now or time.time()
    Pubkey.from_string(address)
    if symbol not in TOKENS:
        raise ProofError("Pick SOL, USDC or USDT.")
    r = {"code": secrets.token_urlsafe(9), "address": address, "amount": _amount(amount), "symbol": symbol,
         "mint": TOKENS[symbol], "label": (label or "").strip()[:60], "note": (note or "").strip()[:140],
         "reference": str(Keypair().pubkey()), "created": now, "expires": now + TTL}
    db.run("INSERT INTO pay_requests (code, address, amount, mint, symbol, label, note, reference, created, expires) "
           "VALUES (?,?,?,?,?,?,?,?,?,?)", (r["code"], r["address"], r["amount"], r["mint"], r["symbol"], r["label"],
                                             r["note"], r["reference"], r["created"], r["expires"]))
    return {**r, "message": message(r)}


def _row(db, code):
    r = db.one("SELECT * FROM pay_requests WHERE code=?", (code,))
    if not r:
        raise ProofError("This payment request doesn't exist. Ask for a new link.")
    return dict(r)


def sign(db, code, signature, now=None):
    """The payee's signature over the request makes it shareable."""
    r = _row(db, code)
    try:
        ok = Signature.from_bytes(bytes(signature)).verify(Pubkey.from_string(r["address"]), message(r).encode())
    except Exception:
        ok = False
    if not ok:
        raise ProofError("The signature doesn't match this wallet and request. Nothing was saved; try again.")
    db.run("UPDATE pay_requests SET signed=1 WHERE code=?", (code,))
    return status(db, code, now=now)


DECIMALS = {None: 9, TOKENS["USDC"]: 6, TOKENS["USDT"]: 6}


def _paid_by(tx, address, mint, amount):
    """Who paid at least `amount` of `mint` (None = SOL) to `address` in this transaction, or None. Exact to the
    token's smallest unit (one unit of slack for display rounding), never a percentage short."""
    from .watch import NATIVE as SOL_MINT, parse_tx
    p = parse_tx(tx, address)
    want = Decimal(amount) - Decimal(1) / (Decimal(10) ** DECIMALS.get(mint, 9))
    for payer, m, _, amt in p["in"]:
        if (m == (mint or SOL_MINT)) and Decimal(str(amt)) >= want:
            return payer
    return None


def find_payment(db, code, rpc, now=None, every=10):
    """Look for the payment on chain by the request's reference (at most every `every` seconds)."""
    now = now or time.time()
    r = _row(db, code)
    if r["paid_tx"] or (r["checked"] and now - r["checked"] < every):
        return
    db.run("UPDATE pay_requests SET checked=? WHERE code=?", (now, code))
    # Every transaction carrying the reference since the request was made (the reference is public: later ones
    # can't push the payment out of view), a few pages at most.
    sigs, before = [], None
    for _ in range(5):
        page = rpc("getSignaturesForAddress", [r["reference"], {"limit": 25, **({"before": before} if before else {})}]) or []
        sigs += page
        if len(page) < 25 or (page[-1].get("blockTime") or 0) < r["created"]:
            break
        before = page[-1]["signature"]
    for s in sigs:
        if s.get("err"):
            continue
        # one transaction pays one request: a payment already counted for another request isn't this one's
        if db.one("SELECT code FROM pay_requests WHERE paid_tx=? AND code<>?", (s["signature"], code)):
            continue
        tx = rpc("getTransaction", [s["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}])
        payer = tx and _paid_by(tx, r["address"], r["mint"], r["amount"])
        if payer:
            db.run("UPDATE pay_requests SET paid_tx=?, paid_by=?, paid_at=? WHERE code=?",
                   (s["signature"], payer, tx.get("blockTime") or now, code))
            return


def status(db, code, rpc=None, now=None):
    now = now or time.time()
    r = _row(db, code)
    if rpc and r["signed"] and not r["paid_tx"]:
        try:
            find_payment(db, code, rpc, now)
            r = _row(db, code)
        except Exception:
            pass
    state = "paid" if r["paid_tx"] else "unsigned" if not r["signed"] else "expired" if now > r["expires"] else "open"
    out = {k: r[k] for k in ("code", "address", "amount", "symbol", "mint", "label", "note", "reference")}
    out.update(status=state, created=int(r["created"]), expires=int(r["expires"]))
    if r["paid_tx"]:
        out.update(paid_tx=r["paid_tx"], paid_by=r["paid_by"], paid_at=int(r["paid_at"]))
    return out
