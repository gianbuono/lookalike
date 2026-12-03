"""Prove it's your wallet (#39): a verified contact, by signature.

A twin can copy an address's first and last characters, but it can never sign for it. So the person you're about to
pay opens a link and signs a short message with their wallet: a message, not a transaction, so it can't move money.
Lookalike checks the ed25519 signature against the address and tells the requester that this address is controlled
by whoever opened their link.

Each link carries a one-time code that expires after 24 hours, and the message names the site and the code, so a
signature can't be reused anywhere else. The server keeps only the code, its times, the address it may be expected
to be, and the address that signed. The name of the person ("Ana") stays in the requester's browser.
"""
import os
import secrets
import time

from solders.pubkey import Pubkey
from solders.signature import Signature

TTL = 24 * 3600
SITE = os.environ.get("PUBLIC_HOST", "lookalike.webuo.it")


class ProofError(Exception):
    """Why a proof was refused, in words a person can act on."""


def create(db, expected=None, now=None):
    now = now or time.time()
    code = secrets.token_urlsafe(12)
    db.run("INSERT INTO proofs (code, expected, created, expires) VALUES (?, ?, ?, ?)",
           (code, expected or None, now, now + TTL))
    return status(db, code, now)


def _row(db, code):
    r = db.one("SELECT * FROM proofs WHERE code=?", (code,))
    if not r:
        raise ProofError("This link isn't valid. Ask for a new one.")
    return r


def status(db, code, now=None):
    now = now or time.time()
    r = _row(db, code)
    if r["address"]:
        state = "verified"
    elif now > r["expires"]:
        state = "expired"
    else:
        state = "waiting"
    out = {"code": code, "status": state, "expected": r["expected"], "expires": int(r["expires"]),
           "created": int(r["created"])}
    if r["address"]:
        out.update(address=r["address"], signed_at=int(r["signed_at"]),
                   matches=None if not r["expected"] else r["address"] == r["expected"])
    return out


def message(code, address, created):
    """The exact text the wallet shows and signs. It says what it is, and that it can't move money."""
    when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(created))
    return (f"Lookalike: prove you control this wallet\n\n"
            f"Someone asked you, through {SITE}, to prove this address is yours.\n\n"
            f"Address: {address}\n"
            f"Code: {code}\n"
            f"Requested: {when}\n\n"
            f"Signing this message does not authorise any transaction and can't move money.")


def message_for(db, code, address, now=None):
    now = now or time.time()
    r = _row(db, code)
    if r["address"]:
        raise ProofError("This link has already been used. Ask for a new one.")
    if now > r["expires"]:
        raise ProofError("This link has expired (links last 24 hours). Ask for a new one.")
    Pubkey.from_string(address)
    return message(code, address, r["created"])


def verify(db, code, address, signature, now=None):
    """Check the signature and mark the code used. `signature` is the 64 raw bytes."""
    now = now or time.time()
    text = message_for(db, code, address, now)
    try:
        ok = Signature.from_bytes(bytes(signature)).verify(Pubkey.from_string(address), text.encode())
    except Exception:
        ok = False
    if not ok:
        raise ProofError("The signature doesn't match this address and message. Nothing was saved; try again.")
    with db.tx():
        n = db.run("UPDATE proofs SET address=?, signed_at=? WHERE code=? AND address IS NULL", (address, now, code))
    if getattr(n, "rowcount", 1) == 0:
        raise ProofError("This link has already been used. Ask for a new one.")
    return status(db, code, now)
