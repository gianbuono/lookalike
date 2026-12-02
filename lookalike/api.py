"""HTTP API and the web page. CoinGecko is called only from here, server-side."""
import os
import pathlib
import re
import time

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel

from . import portfolio as portfolio_mod
from . import send as send_mod
from . import solana_tx
from . import tokens as token_check
from .check import check_address
from .coingecko import CoinGecko
from .detect import find_lookalikes, is_dust, transfers_from_coingecko

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
B58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
SCAN_TTL = 300  # seconds a wallet's history is reused before reading CoinGecko again

app = FastAPI(title="Lookalike")
_cg = None
_scans = {}


def cg():
    global _cg
    if _cg is None:
        _cg = CoinGecko()
    return _cg


def _valid(addr):
    if not B58.match(addr or ""):
        raise HTTPException(400, "That doesn't look like a Solana address.")
    return addr


def _rows(wallet, pages):
    hit = _scans.get((wallet, pages))
    if hit and hit[0] > time.time():
        return hit[1]
    rows = cg().wallet_transfers(wallet, max_pages=pages)
    _scans[(wallet, pages)] = (time.time() + SCAN_TTL, rows)
    return rows


def _history(wallet, pages):
    rows = _rows(wallet, pages)
    return transfers_from_coingecko(wallet, rows), len(rows)


def _contact(c):
    return {"address": c.address, "first_seen": c.first_seen.isoformat(), "last_seen": c.last_seen.isoformat(),
            "received": c.n_in, "sent": c.n_out, "dust_only": c.only_dust_in}


@app.get("/api/scan/{wallet}")
def scan(wallet: str, pages: int = Query(5, ge=1, le=5)):
    tr, n_rows = _history(_valid(wallet), pages)
    findings = find_lookalikes(tr)
    start = min((t.at for t in tr), default=None)
    end = max((t.at for t in tr), default=None)
    # If the real contact shows up at the very start of what we read, its true first appearance is probably
    # older, so the fake's delay can't be measured from this history.
    edge = (end - start) * 0.05 if start else None

    def delay(f, x):
        if f.original and f.original.first_seen - start <= edge:
            return None
        return f.delays_s.get(x.address)

    out = []
    for f in findings:
        out.append({
            "verdict": f.verdict, "confidence": f.confidence, "victim": f.victim,
            "original": _contact(f.original) if f.original else None,
            "fakes": [dict(_contact(x), delay_s=delay(f, x),
                           paid=[(s, str(a), at.isoformat()) for _, s, a, at in x.sent_to_it]) for x in f.fakes],
            "members": [_contact(m) for m in f.members] if f.verdict == "ask" else [],
        })
    out.sort(key=lambda f: (f["verdict"] != "fake", not f["victim"], f["confidence"] != "high"))
    return {
        "wallet": wallet,
        "transfers_read": n_rows,
        "from": start,
        "to": end,
        "contacts": len({t.counterparty for t in tr}),
        "fakes": sum(len(f["fakes"]) for f in out),
        "victim": any(f["victim"] for f in out),
        "findings": out,
        "source": "Data by Coingecko API (onchain wallet transfers). Verdicts are Lookalike's.",
    }


@app.get("/api/check")
def check(wallet: str, address: str, pages: int = Query(5, ge=1, le=5)):
    tr, _ = _history(_valid(wallet), pages)
    return check_address(tr, _valid(address.strip()))


@app.get("/api/tokens/{wallet}")
def tokens(wallet: str, pages: int = Query(5, ge=1, le=5)):
    rows = _rows(_valid(wallet), pages)
    verdicts = token_check.gather(cg(), rows)
    counts = {k: sum(v.verdict == k for v in verdicts) for k in ("IMPERSONATOR", "BAIT", "UNKNOWN", "REAL")}
    return {
        "wallet": wallet,
        "counts": counts,
        "tokens": [vars(v) for v in verdicts],
        "source": "Data by Coingecko API (token info, listings, search). GT score is CoinGecko's; verdicts are Lookalike's.",
    }


_ports = {}


@app.get("/api/portfolio/{wallet}")
def portfolio(wallet: str):
    hit = _ports.get(_valid(wallet))
    if hit and hit[0] > time.time():
        return hit[1]
    rows = _rows(wallet, 5)
    p = portfolio_mod.gather(cg(), wallet, rows)
    p["wallet"] = wallet
    p["source"] = "Data by Coingecko API (wallet balances, token info, listings). Verdicts are Lookalike's."
    _ports[wallet] = (time.time() + SCAN_TTL, p)
    return p


@app.get("/api/history/{wallet}")
def history(wallet: str, limit: int = Query(200, ge=1, le=500)):
    """The wallet's recent transfers, newest first, with fake senders/recipients marked."""
    rows = _rows(_valid(wallet), 5)
    tr = transfers_from_coingecko(wallet, rows)
    fake_of = {}
    for f in find_lookalikes(tr):
        if f.verdict == "fake":
            for x in f.fakes:
                fake_of[x.address] = f.original.address
    out = []
    for t in sorted(tr, key=lambda t: t.at, reverse=True)[:limit]:
        out.append({"at": t.at.isoformat(), "direction": t.direction, "counterparty": t.counterparty,
                    "token": t.token, "symbol": t.symbol, "amount": str(t.amount), "tx": t.tx,
                    "dust": is_dust(t), "fake_of": fake_of.get(t.counterparty)})
    return {"wallet": wallet, "transfers": out, "source": "Data by Coingecko API (onchain wallet transfers)."}


class SendRequest(BaseModel):
    sender: str
    to: str
    amount: str
    mint: str | None = None           # None or "SOL" for SOL
    saved_contacts: list[str] = []
    acknowledge: bool = False         # send to a flagged recipient on purpose


def _token_verdict(mint, rows):
    info = cg().token_info(mint) or {}
    symbol = info.get("symbol") or "token"
    recs = {r.mint: r for r in token_check.received_tokens(rows)}
    rec = recs.get(mint) or token_check.Received(mint, symbol, info.get("name") or "")
    listed = token_check.listed_for_symbol(cg(), symbol) if token_check.worth_searching(rec, info) else []
    return vars(token_check.classify(rec, info, listed)), symbol


@app.post("/api/send/prepare")
def send_prepare(req: SendRequest):
    sender, to = _valid(req.sender), _valid(req.to.strip())
    saved = [s for s in req.saved_contacts if B58.match(s)]
    rows = _rows(sender, 5)
    mint = None if (req.mint in (None, "", "SOL")) else _valid(req.mint)
    verdict, symbol = _token_verdict(mint, rows) if mint else (None, "SOL")
    try:
        return send_mod.prepare(
            sender, to, req.amount, mint, history=transfers_from_coingecko(sender, rows), saved=saved,
            token_verdict=verdict, symbol=symbol, mint_info=solana_tx.mint_info, simulate=solana_tx.simulate,
            recipient_account_exists=lambda a: solana_tx.rpc("getAccountInfo", [a, {"encoding": "base64"}])["value"] is not None,
            acknowledge=req.acknowledge,
            # The wallet signs exactly what it gets, so the transaction carries a fresh blockhash (valid ~1 min).
            blockhash=solana_tx.rpc("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]["blockhash"])
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, f"Couldn't reach the Solana network to simulate this. Try again in a moment. ({e})")


@app.get("/api/config")
def config():
    """Public client config. The WalletConnect project ID is not a secret: it identifies the app to the relay."""
    return {"walletconnect_project_id": os.environ.get("WALLETCONNECT_PROJECT_ID", "").strip()}


@app.get("/api/usage")
def usage():
    return {"coingecko_calls_since_start": cg().calls if _cg else 0}


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=WEB), name="static")
