"""HTTP API and the web page. CoinGecko is called only from here, server-side."""
import logging
import os
import pathlib
import re
import threading
import time
from decimal import Decimal

import httpx

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from pydantic import BaseModel

from . import attacks
from . import replay as replay_mod
from . import inspect_tx
from . import cleanup as cleanup_mod
from . import contract as contract_mod
from . import guard as guard_mod
from . import delegates as delegates_mod
from . import prove as prove_mod
from . import payreq as payreq_mod
from . import history as history_mod
from . import db as dbmod
from . import jupiter
from . import portfolio as portfolio_mod
from . import send as send_mod
from . import sweep as sweep_mod
from . import signcheck
from . import solana_tx
from . import swap as swap_mod
from . import tokens as token_check
from .check import check_address
from .coingecko import CoinGecko
from .detect import build_contacts, find_lookalikes, is_dust, transfers_from_coingecko
from .twinscore import Graph, score_address
from .limits import RateLimiter, client_ip

WEB = pathlib.Path(__file__).resolve().parent.parent / "web"
B58 = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
SCAN_TTL = 300  # seconds a wallet's history is reused before reading CoinGecko again

_log = logging.getLogger("lookalike")
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

app = FastAPI(title="Lookalike")
_cg = None
_limits = RateLimiter()
UNLIMITED = {"/api/config", "/api/usage", "/api/attacks", "/api/cases", "/api/known-twins"}   # none of these call CoinGecko


# Limits by what a request costs. Transactions (submit, re-check, status) never touch CoinGecko and must never
# be refused mid-payment: their own, generous limit. Reads that can cost tens of CoinGecko calls for a new
# wallet get a tighter one, plus a daily cap per visitor, so one visitor can't spend everyone's allowance.
TX_PATHS = ("/api/tx/",)
HEAVY_PATHS = ("/api/scan/", "/api/tokens/", "/api/portfolio/", "/api/history/", "/api/sweep/", "/api/guard",
               "/api/inspect", "/api/marks/", "/api/check")
NO_COINGECKO = ("/api/tx/", "/api/prove", "/api/request", "/api/event", "/api/stats", "/api/txhistory/",
                "/api/balance/", "/api/reclaim", "/api/permissions/revoke", "/api/config", "/api/usage")
_tx_limits = RateLimiter(per_ip=int(os.environ.get("RATE_TX_PER_IP", 300)))
_heavy_limits = RateLimiter(per_ip=int(os.environ.get("RATE_HEAVY_PER_IP", 20)))
_heavy_daily = RateLimiter(per_ip=int(os.environ.get("RATE_HEAVY_PER_DAY", 200)), window_s=86400)


def _too_fast(limiter, ip):
    return JSONResponse({"detail": "You're going a bit fast. Wait a few minutes and try again."},
                        status_code=429, headers={"Retry-After": str(limiter.retry_after(ip))})


MAX_BODY = 64 * 1024        # the largest real request (a transaction, a guard check) is a few KB


@app.middleware("http")
async def guard_rails(request: Request, call_next):
    """Small bodies only (a few huge JSON posts could exhaust memory), and pages that can't be framed by another
    site (clickjacking a 'Pay' or 'Sign' button)."""
    if request.method in ("POST", "PUT", "PATCH"):
        n = request.headers.get("content-length")
        if n is None or not n.isdigit():
            return JSONResponse({"detail": "Send the request with its length."}, status_code=411)
        if int(n) > MAX_BODY:
            return JSONResponse({"detail": "That request is too large."}, status_code=413)
    resp = await call_next(request)
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'; object-src 'none'; base-uri 'self'")
    resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    return resp


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path not in UNLIMITED and not path.startswith("/api/cases/"):
        ip = client_ip(request.headers, request.client.host if request.client else "?")
        if path.startswith(TX_PATHS):
            if not _tx_limits.allow(ip):
                return _too_fast(_tx_limits, ip)
        else:
            if not _limits.allow(ip):
                return _too_fast(_limits, ip)
            if path.startswith(HEAVY_PATHS):
                for lim in (_heavy_limits, _heavy_daily):
                    if not lim.allow(ip):
                        return _too_fast(lim, ip)
        # Out of today's CoinGecko allowance: only what needs CoinGecko stops; transactions, proofs and
        # payment requests keep working.
        if _cg is not None and not path.startswith(NO_COINGECKO) and _limits.budget_left(_cg.calls) <= 0:
            return JSONResponse({"detail": "Lookalike has used today's data allowance. Please try again tomorrow."},
                                status_code=503)
    return await call_next(request)


def cg():
    global _cg
    if _cg is None:
        _cg = CoinGecko(cache=dbmod.get())
    return _cg


def _net(e, what="Couldn't reach the Solana network. Try again in a moment."):
    """A node error in words: 'busy' on its own when the node rate-limited us, else what failed."""
    return str(e) if str(e) == solana_tx.BUSY_MSG else f"{what} ({e})"


def _valid(addr):
    if not B58.match(addr or ""):
        raise HTTPException(400, "That doesn't look like a Solana address.")
    return addr


def _rows(wallet, pages, timings=None):
    key = f"scan:{wallet}:{pages}"
    rows = dbmod.get().cache_get(key)
    if rows is None:
        rows = cg().wallet_transfers(wallet, max_pages=pages, timings=timings)
        if not rows:
            rows = _node_rows(wallet)
        dbmod.get().cache_put(key, SCAN_TTL, rows)
    return rows


NODE_FALLBACK_TXS = 10


def _node_rows(wallet):
    """CoinGecko has no transfers for this wallet (a new or small wallet isn't in its index yet): read its latest
    transactions from the Solana node instead, as History does, so the scan doesn't say it checked 0 transfers
    when there are some. Only for wallets CoinGecko returns nothing for; each transaction is cached for good."""
    db = dbmod.get()
    try:
        out = history_mod.page(wallet, solana_tx.rpc, limit=NODE_FALLBACK_TXS, cache=(db.cache_get, db.cache_put),
                               batch=solana_tx.rpc_batch)
    except Exception:
        return []
    return history_mod.transfer_rows(wallet, out["entries"])


def _history(wallet, pages, timings=None):
    rows = _rows(wallet, pages, timings)
    return transfers_from_coingecko(wallet, rows), len(rows)


def _graph():
    """The attack graph from the live tracker (empty when it's off), for the Twin Score's network signal."""
    if not _tracker:
        return Graph(available=False)
    try:
        return _tracker.graph()
    except Exception:
        return Graph(available=False)


def _score(s):
    return {k: s[k] for k in ("score", "level", "reasons", "evidence", "engine", "not_checked")}


def _contact(c):
    return {"address": c.address, "first_seen": c.first_seen.isoformat(), "last_seen": c.last_seen.isoformat(),
            "received": c.n_in, "sent": c.n_out, "dust_only": c.only_dust_in}


SLOW_SCAN_S = 20


@app.get("/api/scan/{wallet}")
def scan(wallet: str, pages: int = Query(5, ge=1, le=5)):
    """A wallet's scan. One slower than SLOW_SCAN_S is logged with where the time went, never the wallet."""
    t0, pages_s, ok = time.monotonic(), [], False
    try:
        out = _scan(wallet, pages, pages_s)
        ok = True
        return out
    finally:
        total = time.monotonic() - t0
        if total >= SLOW_SCAN_S:
            history = (f"{len(pages_s)} CoinGecko pages " + ", ".join(f"{p:.1f}s" for p in pages_s)) if pages_s else "cached"
            _log.warning("slow scan%s: %.1fs total; history %s; the rest %.1fs",
                         "" if ok else " (failed)", total, history, total - sum(pages_s))


def _scan(wallet, pages, pages_s):
    dbmod.get().bump("scan_started")
    tr, n_rows = _history(_valid(wallet), pages, pages_s)
    dbmod.get().bump("scan_completed")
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

    graph = _graph()
    out = []
    for f in findings:
        out.append({
            "verdict": f.verdict, "confidence": f.confidence, "victim": f.victim,
            "original": _contact(f.original) if f.original else None,
            "fakes": [dict(_contact(x), delay_s=delay(f, x), twin_score=_score(score_address(tr, x.address, graph=graph)),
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
        "source": "Data by CoinGecko API (onchain wallet transfers). Verdicts are Lookalike's.",
    }


def _verified(program):
    """OtterSec's verified-builds entry for a program (cached a day), or None."""
    key = f"osec:{program}"
    db = dbmod.get()
    v = db.cache_get(key)
    if v is None:
        try:
            r = httpx.get(f"https://verify.osec.io/status/{program}", timeout=6)
            v = r.json() if r.status_code == 200 else {}
        except Exception:
            return None
        db.cache_put(key, 86400, v)
    return v


def _contract(address):
    """The contract check (#38), cached for an hour: programs change rarely, and it costs 3-4 node calls."""
    key = f"contract:{address}"
    db = dbmod.get()
    c = db.cache_get(key)
    if c is None:
        c = contract_mod.inspect(address, solana_tx.rpc, verified=_verified)
        db.cache_put(key, 3600, c)
    return c


@app.get("/api/contract/{address}")
def contract(address: str):
    try:
        return _contract(_valid(address.strip()))
    except RuntimeError as e:
        raise HTTPException(502, _net(e))


class GuardRequest(BaseModel):
    address: str
    wallets: list[str] = []
    contacts: dict[str, list[str]] = {}
    names: dict[str, str] = {}
    verified: dict[str, str] = {}     # address -> name, proved by signature (#39)


def _known_twin(address):
    """A twin in the attack graph (the tracker's own table), or None. No CoinGecko call."""
    try:
        r = dbmod.get().one("SELECT imitates, (SELECT COUNT(*) FROM twin_targets WHERE twin=?) AS targets "
                            "FROM twins WHERE address=?", (address, address))
    except Exception:
        return None
    return dict(r) if r else None


@app.post("/api/guard")
def guard_address(req: GuardRequest):
    """The browser extension's check of a copied or pasted address, against every wallet it protects (#19)."""
    address = _valid(req.address.strip())
    wallets = [w for w in req.wallets if B58.match(w)][:guard_mod.MAX_WALLETS]
    contacts = {w: [c for c in v if B58.match(c)][:200] for w, v in req.contacts.items() if w in wallets}
    names = {w: str(n)[:24] for w, n in req.names.items() if w in wallets}
    verified = {a: str(n)[:24] for a, n in list(req.verified.items())[:500] if B58.match(a)}
    return guard_mod.guard(address, wallets, contacts, names=names, verified=verified,
                           history=lambda w: _history(w, 5)[0],
                           check=lambda tr, a, saved: check_address(tr, a, saved_contacts=saved, graph=_graph()),
                           known_twin=_known_twin, contract=_contract)


@app.get("/api/known-twins")
def known_twins():
    """Every twin in the attack graph with the address it copies, for the extension to mark on pages locally:
    the page's addresses never leave the browser. Read from the tracker's table; no CoinGecko call."""
    try:
        rows = dbmod.get().all("SELECT address, imitates FROM twins")
    except Exception:
        rows = []
    return {"at": int(time.time()), "twins": [[r["address"], r["imitates"]] for r in rows]}


@app.get("/api/marks/{wallet}")
def marks(wallet: str):
    """One wallet's contacts and the twins planted next to them: the extension keeps this list on the device and
    marks matching addresses on any page itself."""
    tr, _ = _history(_valid(wallet), 5)
    twins = [[x.address, f.original.address] for f in find_lookalikes(tr) if f.verdict == "fake" for x in f.fakes]
    fake = {t for t, _ in twins}
    contacts = [c.address for c in build_contacts(tr).values()
                if c.moved_value and not c.only_dust_in and c.address not in fake]
    return {"wallet": wallet, "twins": twins, "contacts": contacts[:500]}


@app.get("/api/check")
def check(wallet: str, address: str, pages: int = Query(5, ge=1, le=5)):
    address = _valid(address.strip())
    try:
        c = _contract(address)
    except Exception:
        c = {"program": False}
    if c.get("program"):                 # a program, not a person: its contract check instead of the Twin Score
        return {"verdict": "program", "address": address, "contract": c}
    tr, _ = _history(_valid(wallet), pages)
    return check_address(tr, address, graph=_graph(), known_twin=_known_twin)


@app.get("/api/tokens/{wallet}")
def tokens(wallet: str, pages: int = Query(5, ge=1, le=5)):
    rows = _rows(_valid(wallet), pages)
    verdicts = token_check.gather(cg(), rows)
    counts = {k: sum(v.verdict == k for v in verdicts) for k in ("IMPERSONATOR", "BAIT", "UNKNOWN", "REAL")}
    return {
        "wallet": wallet,
        "counts": counts,
        "tokens": [vars(v) for v in verdicts],
        "source": "Data by CoinGecko API (token info, listings, search). GT score is CoinGecko's; verdicts are Lookalike's.",
    }




@app.get("/api/portfolio/{wallet}")
def portfolio(wallet: str, fresh: bool = False):
    wallet = _valid(wallet)          # before anything: it goes into a LIKE pattern and CoinGecko's URL path
    db = dbmod.get()
    hit = None if fresh else db.cache_get(f"port:{wallet}")
    if hit is not None:
        return hit
    if fresh:   # after the user's own transaction: re-read balances (token verdicts stay cached in the client)
        db.run("DELETE FROM cache WHERE key LIKE ?", (f"scan:{wallet}:%",))
    rows = _rows(wallet, 5)
    p = portfolio_mod.gather(cg(), wallet, rows)
    p["wallet"] = wallet
    p["source"] = "Data by CoinGecko API (wallet balances, token info, listings). Verdicts are Lookalike's."
    db.cache_put(f"port:{wallet}", SCAN_TTL, p)
    return p


@app.get("/api/txhistory/{wallet}")
def tx_history(wallet: str, before: str | None = None, limit: int = Query(5, ge=1, le=10)):
    """This wallet's history in plain words (#53), a page at a time: what each transaction did to it. From the
    Solana node, each parsed transaction cached for good; token names from CoinGecko."""
    wallet = _valid(wallet)
    if before and not SIG.match(before):
        raise HTTPException(400, "That isn't a transaction signature.")
    db = dbmod.get()
    try:
        out = history_mod.page(wallet, solana_tx.rpc, before=before, limit=limit, cache=(db.cache_get, db.cache_put),
                               batch=solana_tx.rpc_batch)
    except RuntimeError as e:
        raise HTTPException(502, _net(e))
    names = {}
    for m in history_mod.symbols(out["entries"])[:8]:
        try:
            names[m] = (cg().token_info(m) or {}).get("symbol")
        except Exception:
            pass
    out["names"] = {m: n for m, n in names.items() if n}
    return out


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
    return {"wallet": wallet, "transfers": out, "source": "Data by CoinGecko API (onchain wallet transfers)."}


class SendRequest(BaseModel):
    sender: str
    to: str
    amount: str
    mint: str | None = None           # None or "SOL" for SOL
    saved_contacts: list[str] = []
    acknowledge: bool = False         # send to a flagged recipient on purpose
    reference: str | None = None      # Solana Pay reference of a payment request (#40), so it's found once paid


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
    try:
        verdict, symbol = _token_verdict(mint, rows) if mint else (None, "SOL")
    except Exception:
        verdict, symbol = {"verdict": "UNVERIFIED"}, "token"
    try:
        return send_mod.prepare(
            sender, to, req.amount, mint, history=transfers_from_coingecko(sender, rows), saved=saved,
            token_verdict=verdict, symbol=symbol, mint_info=solana_tx.mint_info, simulate=solana_tx.simulate,
            recipient_account_exists=lambda a: solana_tx.rpc("getAccountInfo", [a, {"encoding": "base64"}])["value"] is not None,
            account_info=lambda a: solana_tx.rpc("getAccountInfo", [a, {"encoding": "base64",
                                                 "dataSlice": {"offset": 0, "length": 0}}])["value"],
            acknowledge=req.acknowledge,
            # The wallet signs exactly what it gets, so the transaction carries a fresh blockhash (valid ~1 min)
            # and a priority fee, without which busy-network transfers get dropped.
            blockhash=solana_tx.rpc("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]["blockhash"],
            cu_price=solana_tx.priority_price([sender, to]), graph=_graph(), known_twin=_known_twin,
            reference=_valid(req.reference) if req.reference else None)
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, _net(e, "Couldn't reach the Solana network to simulate this. Try again in a moment."))


class SwapRequest(BaseModel):
    sender: str
    input_mint: str = "SOL"
    output_mint: str
    amount: str
    acknowledge: bool = False


def _market(mint):
    """A token's trading pools on CoinGecko (top 20): how many, total liquidity, 24 h volume, the biggest DEX."""
    body = cg().get(f"/onchain/networks/solana/tokens/{mint}/pools", ttl=600) or {}
    pools = body.get("data") or []
    liq = sum(float(p["attributes"].get("reserve_in_usd") or 0) for p in pools)
    vol = sum(float(((p["attributes"].get("volume_usd") or {}).get("h24")) or 0) for p in pools)
    top = max(pools, key=lambda p: float(p["attributes"].get("reserve_in_usd") or 0), default=None)
    dex = (((top or {}).get("relationships") or {}).get("dex") or {}).get("data", {}).get("id")
    return {"pools": len(pools), "liquidity_usd": round(liq, 2), "volume_24h_usd": round(vol, 2), "dex": dex}


def _sell_back(mint, raw):
    """Can Jupiter sell `raw` units of this token for SOL right now? {"ok", "out_sol", "route"}, or None if
    Jupiter itself didn't answer (busy, rate-limited), which isn't evidence either way."""
    try:
        q = jupiter.quote(mint, jupiter.WSOL, raw)
    except jupiter.NoRoute as e:
        if str(e).startswith("HTTP 5") or str(e).startswith("HTTP 429"):
            return None
        return {"ok": False}
    except Exception:
        return None
    return {"ok": True, "out_sol": format(Decimal(int(q["outAmount"])) / 10 ** 9, "f"), "route": jupiter.route_labels(q)}


def _usd_prices(mints):
    body = cg().get(f"/onchain/simple/networks/solana/token_price/{','.join(mints)}") or {}
    raw = ((body.get("data") or {}).get("attributes") or {}).get("token_prices") or {}
    return {m: float(p) for m, p in raw.items() if p is not None}


@app.post("/api/swap/prepare")
def swap_prepare(req: SwapRequest):
    sender = _valid(req.sender)
    in_m = "SOL" if req.input_mint in ("", "SOL", swap_mod.WSOL) else _valid(req.input_mint)
    out_m = "SOL" if req.output_mint in ("", "SOL", swap_mod.WSOL) else _valid(req.output_mint.strip())
    rows = _rows(sender, 5)
    try:
        if in_m == "SOL":
            in_dec, in_sym, in_prog = 9, "SOL", None
        else:
            in_dec, in_prog = solana_tx.mint_info(in_m)
            in_sym = (cg().token_info(in_m) or {}).get("symbol") or "token"
        if out_m == "SOL":
            out_flags, out_verdict, out_sym = None, None, "SOL"
        else:
            out_flags = solana_tx.mint_flags(out_m)
            out_verdict, out_sym = _token_verdict(out_m, rows)

        progs = {in_m: in_prog, out_m: (out_flags or {}).get("program")}

        def balance(owner, mint):
            if mint == swap_mod.WSOL:
                return owner, solana_tx.token_balance_raw(owner, "SOL", None)
            prog = progs.get(mint) or out_flags["program"]
            key = str(solana_tx.ata(solana_tx.Pubkey.from_string(owner), solana_tx.Pubkey.from_string(mint),
                                    solana_tx.Pubkey.from_string(prog)))
            return key, solana_tx.token_balance_raw(owner, mint, prog)

        def lookup_table(addr):
            acc = solana_tx.rpc("getAccountInfo", [addr, {"encoding": "jsonParsed"}])["value"]
            return acc["data"]["parsed"]["info"]["addresses"]

        def inspect(tx_b64, owner):
            return inspect_tx.intent_check(inspect_tx.inspect(tx_b64, owner, lookup_table))

        return swap_mod.prepare(
            sender, in_m, out_m, req.amount, in_decimals=in_dec, in_symbol=in_sym, out_symbol=out_sym,
            out_flags=out_flags, out_verdict=out_verdict, quote=jupiter.quote, swap_tx=jupiter.swap_transaction,
            simulate=solana_tx.simulate_b64, balance=balance, prices=_usd_prices, acknowledge=req.acknowledge,
            inspect=inspect)
    except jupiter.NoRoute:
        raise HTTPException(400, "There's no way to buy this token right now: no market has it, or it can't be traded.")
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, _net(e, "Couldn't reach the Solana network to check this. Try again in a moment."))


SIG = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{64,90}$")


class TxBody(BaseModel):
    transaction: str


@app.post("/api/tx/fresh")
def tx_fresh(body: TxBody):
    """The prepared transaction with a fresh blockhash, fetched right when the user taps Sign."""
    if len(body.transaction) > 3000:
        raise HTTPException(400, "That transaction is too large.")
    try:
        bh = solana_tx.rpc("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]["blockhash"]
        fresh = solana_tx.with_blockhash(body.transaction, bh)
        # The check the user saw may be minutes old: run it again now, and refuse to hand the wallet a
        # transaction that would fail (#36).
        sim = solana_tx.simulate_b64(fresh)
        if not sim["ok"]:
            _log.warning("tx blocked at signing: %s | %s", sim["error"], " / ".join(sim.get("logs_tail") or [])[:400])
            return {"transaction": None,
                    "blocked": f"Checked again just now, and it would fail: {sim['error'] or 'the network rejects it'} "
                               "Nothing was signed. Run the check again."}
        return {"transaction": fresh}
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, _net(e))


class InspectRequest(BaseModel):
    signer: str
    transaction: str | None = None    # base64, as a dApp hands it to the wallet
    link: str | None = None           # a Blink, a Solana Action or a Solana Pay link
    action: str | None = None         # the Blink action the person picked (its href, parameters filled in)
    saved_contacts: list[str] = []


def _accounts(keys):
    out = []
    for i in range(0, len(keys), 100):
        out += solana_tx.rpc("getMultipleAccounts", [keys[i:i + 100], {"encoding": "jsonParsed"}])["value"]
    return out


@app.post("/api/inspect")
def inspect_any(req: InspectRequest):
    """Check before you sign (#20): what a transaction, Blink or Solana Pay link would do to this wallet."""
    signer = _valid(req.signer.strip())
    saved = [s for s in req.saved_contacts if B58.match(s)]
    if req.transaction and len(req.transaction) > 3000:
        raise HTTPException(400, "That transaction is too large.")
    if req.link and len(req.link) > 2000 or req.action and len(req.action) > 2000:
        raise HTTPException(400, "That link is too long.")
    history = {}

    def recipient(addr):
        if "rows" not in history:
            history["rows"] = _rows(signer, 5)
        return send_mod.recipient_check(transfers_from_coingecko(signer, history["rows"]), addr, saved, _graph(), _known_twin)

    def token_names(mints):
        names = {}
        for m in mints[:4]:
            try:
                names[m] = (cg().token_info(m) or {}).get("symbol")
            except Exception:
                pass
        return {m: n for m, n in names.items() if n}

    def lookup_table(addr):
        acc = solana_tx.rpc("getAccountInfo", [addr, {"encoding": "jsonParsed"}])["value"]
        return acc["data"]["parsed"]["info"]["addresses"]

    try:
        source, tx = None, (req.transaction or "").strip() or None
        if not tx:
            if not (req.link or req.action):
                raise HTTPException(400, "Paste a transaction, a Blink or a Solana Pay link.")
            source = signcheck.resolve(req.link, signer, action=req.action)
            if source["kind"] == "transfer":
                def token(mint):
                    if not mint:
                        return send_mod.token_check(None, "SOL", None)
                    try:
                        verdict, symbol = _token_verdict(_valid(mint), history.setdefault("rows", _rows(signer, 5)))
                    except HTTPException:
                        raise
                    except Exception:
                        verdict, symbol = {"verdict": "UNVERIFIED"}, "token"
                    return send_mod.token_check(mint, symbol, verdict)
                return signcheck.transfer_request(source, signer, recipient_check=recipient, token_check=token)
            tx = source.pop("transaction", None)
            if not tx:
                return {"signer": signer, "source": source, "status": "choose" if source.get("actions") else "unverified",
                        "summary": "Pick an action to check." if source.get("actions")
                                   else "The link didn't return a transaction to check.",
                        "programs": [], "changes": [], "checks": []}
        return signcheck.check(tx, signer, lookup_table=lookup_table, get_accounts=_accounts,
                               simulate=solana_tx.simulate_b64, recipient_check=recipient, token_names=token_names,
                               source=source, contract=lambda p: contract_mod.as_check(_contract(p)),
                               prices=_usd_prices, market=_market, sell_back=_sell_back,
                               token_verdict=lambda m: _token_verdict(m, history.setdefault("rows", _rows(signer, 5))))
    except signcheck.LinkError as e:
        raise HTTPException(400, str(e))


@app.post("/api/tx/send")
def tx_send(body: TxBody):
    """Submit a transaction the user's wallet signed, and keep re-submitting it until it lands or expires."""
    if len(body.transaction) > 3000:
        raise HTTPException(400, "That transaction is too large.")
    try:
        sig = solana_tx.require_signed(body.transaction)       # its ID is known before it's sent
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    uncertain = False
    try:
        solana_tx.send_signed(body.transaction)
    except RuntimeError as e:
        msg = str(e)
        # Only a refusal we're sure of may tell the person "not sent": a node that didn't answer, or one that says
        # it already has it, may well land it. Then it's "submitted, not sure yet": keep sending and watch its ID,
        # never invite a second signature (a second payment).
        if isinstance(e, solana_tx.NodeDown) or "already been processed" in msg.lower() or "alreadyprocessed" in msg.lower():
            uncertain = True
        else:
            # Why the network refused a signed transaction: the reason only, never the transaction or an address.
            _log.warning("tx refused: %s", msg[:400])
            raise HTTPException(400, f"The network refused it: {solana_tx.explain(msg, [msg])}")
    threading.Thread(target=solana_tx.rebroadcast, args=(body.transaction, sig), daemon=True).start()
    return {"signature": sig, "uncertain": uncertain}


@app.get("/api/tx/{signature}")
def tx_status(signature: str):
    """Where a submitted transaction stands: pending (not seen yet), confirmed, finalized, or failed."""
    if not SIG.match(signature):
        raise HTTPException(400, "That doesn't look like a transaction signature.")
    try:
        st = solana_tx.rpc("getSignatureStatuses", [[signature], {"searchTransactionHistory": True}])["value"][0]
    except RuntimeError:
        return {"status": "unknown"}
    if st is None:
        return {"status": "pending"}
    if st.get("err"):
        return {"status": "failed", "error": solana_tx.explain(st["err"], [])}
    return {"status": st.get("confirmationStatus") or "processed"}


KNOWN_SYMBOLS = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT",
                 "So11111111111111111111111111111111111111112": "wrapped SOL", "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN": "JUP",
                 "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263": "BONK"}


def _empty_accounts(owner):
    accts = solana_tx.closable(solana_tx.token_accounts(owner), owner)
    for a in accts:
        a["symbol"] = KNOWN_SYMBOLS.get(a["mint"])
    return accts


@app.get("/api/reclaim/{wallet}")
def reclaim_list(wallet: str):
    """Empty token accounts this wallet could close to get their rent deposit back."""
    try:
        accts = _empty_accounts(_valid(wallet))
    except RuntimeError as e:
        raise HTTPException(502, _net(e))
    return {"wallet": wallet, "count": len(accts), "lamports": sum(a["lamports"] for a in accts),
            "accounts": [{k: a[k] for k in ("address", "mint", "symbol", "program", "lamports")} for a in accts]}


class ReclaimRequest(BaseModel):
    owner: str


@app.post("/api/reclaim/prepare")
def reclaim_prepare(req: ReclaimRequest):
    """Build and simulate closing the empty accounts (up to 20 per transaction)."""
    owner = _valid(req.owner)
    try:
        accts = _empty_accounts(owner)
        price, bh = solana_tx.priority_price([owner]), _fresh_blockhash()
        closes = lambda tx: sum(1 for ix in tx.message.instructions if bytes(ix.data) == bytes([9]))
        (tx, lamports), net, checks, skipped = _simulated_skipping(
            owner, lambda a: solana_tx.build_close(owner, a, cu_price=price, blockhash=bh), accts,
            lambda net: "We ran this exact transaction as your wallet: it closes empty accounts and returns "
                        f"{net:.6f} SOL to you after the network fee. Only empty accounts are closed; nothing you "
                        "hold is touched.")
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, _net(e))
    closing = closes(tx)
    remaining = len(accts) - len(skipped) - closing
    if net is None:
        return {"status": "blocked", "closing": closing, "remaining": remaining, "transaction": None, "checks": checks}
    return {"status": "ok", "closing": closing, "remaining": remaining, "transaction": solana_tx.tx_base64(tx),
            "reclaimed_sol": round(net, 9), "deposits_sol": lamports / 1e9, "checks": checks}


# -- clean-up and permissions (#14, #15) ---------------------------------------------------------------------
def _fake_verdicts(owner):
    """{mint: {"verdict", "symbol"}} for tokens Lookalike rates as fake, from the portfolio (held) and the
    received-token check (history). Only these can be burned."""
    out = {}
    for t in tokens(owner, pages=5)["tokens"]:
        out[t["mint"]] = {"verdict": t["verdict"], "symbol": t.get("symbol")}
    for h in portfolio(owner).get("holdings", []):
        if h["verdict"] in cleanup_mod.FAKE_VERDICTS or h["mint"] not in out:
            out[h["mint"]] = {"verdict": h["verdict"], "symbol": h.get("symbol")}
    return out


def _sym(verdicts, mint):
    return (verdicts.get(mint) or {}).get("symbol") or KNOWN_SYMBOLS.get(mint) or "token"


def _fresh_blockhash():
    return solana_tx.rpc("getLatestBlockhash", [{"commitment": "confirmed"}])["value"]["blockhash"]


@app.get("/api/cleanup/{wallet}")
def cleanup_list(wallet: str):
    """Fake tokens this wallet could burn (getting their deposit back), and who can move its tokens."""
    owner = _valid(wallet)
    try:
        verdicts = _fake_verdicts(owner)
        accts = solana_tx.token_accounts(owner)
        clean, skipped = cleanup_mod.plan_cleanup(accts, verdicts, owner)
        clean, sold = _unsellable(clean)
        skipped += sold
        perm = cleanup_mod.permanent_delegates(accts)
    except RuntimeError as e:
        raise HTTPException(502, _net(e))
    pick = lambda a: {k: a.get(k) for k in ("address", "mint", "symbol", "verdict", "ui_amount", "lamports", "reason")}
    return {
        "wallet": owner,
        "fake": [pick(a) for a in clean], "skipped": [pick(a) for a in skipped],
        "deposits_sol": sum(a["lamports"] for a in clean) / 1e9,
        "delegates": [{"address": a["address"], "mint": a["mint"], "symbol": _sym(verdicts, a["mint"]),
                       "delegate": a["delegate"], "delegated_amount": a["delegated_amount"],
                       "who": _who(a["delegate"])}
                      for a in cleanup_mod.delegated(accts)[:40]],
        "permanent": [{"mint": m, "symbol": _sym(verdicts, m), "delegate": d,
                       "fake": (verdicts.get(m) or {}).get("verdict") in cleanup_mod.FAKE_VERDICTS}
                      for m, d in perm.items()],
        "source": "Data by CoinGecko API (listings, token info). Fake-token verdicts are Lookalike's.",
    }


class OwnerRequest(BaseModel):
    owner: str
    accounts: list[str] | None = None     # revoke: only these token accounts (one permission), else all


SELLS_ABOVE_LAMPORTS = 2_100_000      # worth more than its account deposit plus a fee: not something to burn
MAX_SELL_QUOTES = 12


def _unsellable(accts):
    """Split fake-rated accounts into (burnable, kept). Before anything is burned, the market is asked (a Jupiter
    quote for the whole balance): a token that still sells for more than its deposit is kept and named, never
    burned. Beyond MAX_SELL_QUOTES quotes, the rest wait for the next clean-up (never burned unchecked)."""
    burn, kept, asked = [], [], 0
    for a in accts:
        if a["amount"] == "0":
            burn.append(a)
            continue
        if asked >= MAX_SELL_QUOTES:
            continue
        asked += 1
        try:
            out = int(jupiter.quote(a["mint"], jupiter.WSOL, int(a["amount"])).get("outAmount") or 0)
        except Exception:
            out = 0                       # no route: it can't be sold
        if out > SELLS_ABOVE_LAMPORTS:
            kept.append(dict(a, reason=f"it can still be sold, for about {out / 1e9:.4f} SOL: swap it instead of burning it"))
        else:
            burn.append(a)
    return burn, kept


def _who(delegate):
    """Who holds a permission to move this wallet's tokens (cached a day: it rarely changes)."""
    key = f"who:{delegate}"
    db = dbmod.get()
    w = db.cache_get(key)
    if w is None:
        w = delegates_mod.who(delegate, solana_tx.rpc, known_twin=_known_twin, contract=_contract)
        db.cache_put(key, 86400, w)
    return w


def _failing(tx, sim, accts):
    """The account whose instruction made a simulation fail, when one can be named."""
    err = (sim or {}).get("err")
    if not (isinstance(err, dict) and "InstructionError" in err):
        return None
    try:
        m = tx.message
        keys = [str(k) for k in m.account_keys]
        used = {keys[j] for j in m.instructions[err["InstructionError"][0]].accounts}
    except Exception:
        return None
    return next((a for a in accts if a["address"] in used), None) or next((a for a in accts if a["mint"] in used), None)


def _simulated_skipping(owner, build, accts, ok_detail, tries=4):
    """build(accts) -> (tx, ...). Simulate it as the owner; when one account's instruction fails (a coin with a
    transfer hook, a paused or frozen mint, special rules), leave that account out and build again, so one bad coin
    never jams the rest, and name it. Returns (built, net, checks, skipped); net None = it would fail."""
    skipped = []
    while True:
        built = build(accts)
        tx = built[0]
        pre = solana_tx.rpc("getBalance", [owner])["value"]
        sim = solana_tx.simulate(tx, watch=[owner])
        if sim["ok"]:
            post = (sim.get("accounts_after") or [{}])[0].get("lamports", pre)
            net = (post - pre) / 1e9
            checks = [{"name": "simulation", "level": "ok", "title": "Simulated: it goes through", "detail": ok_detail(net)}]
            if skipped:
                names = ", ".join(a.get("symbol") or f"{a['mint'][:4]}…" for a in skipped)
                checks.append({"name": "skipped", "level": "warn", "title": f"Left out: {names}",
                               "detail": "This token has rules of its own (frozen, paused, a transfer hook…), so its "
                                         "account can't be handled right now. Everything else goes ahead."})
            return built, net, checks, skipped
        bad = _failing(tx, sim, accts) if len(skipped) < tries else None
        rest = [a for a in accts if a is not bad] if bad else []
        if not bad or not rest:
            what = f" The coin that fails: {bad.get('symbol') or bad['mint'][:4] + '…'}." if bad else ""
            return built, None, [{"name": "simulation", "level": "block", "title": "Simulated: it would fail",
                                  "detail": (sim["error"] or "The network rejects it.") + what}], skipped + ([bad] if bad else [])
        skipped.append(bad)
        accts = rest


def _simulated(owner, tx, ok_detail):
    pre = solana_tx.rpc("getBalance", [owner])["value"]
    sim = solana_tx.simulate(tx, watch=[owner])
    if not sim["ok"]:
        return None, [{"name": "simulation", "level": "block", "title": "Simulated: it would fail", "detail": sim["error"]}]
    post = (sim.get("accounts_after") or [{}])[0].get("lamports", pre)
    net = (post - pre) / 1e9
    return net, [{"name": "simulation", "level": "ok", "title": "Simulated: it goes through", "detail": ok_detail(net)}]


@app.post("/api/cleanup/prepare")
def cleanup_prepare(req: OwnerRequest):
    """Build and simulate burning the fake tokens and closing their accounts (up to 8 per transaction)."""
    owner = _valid(req.owner)
    try:
        clean, _ = cleanup_mod.plan_cleanup(solana_tx.token_accounts(owner), _fake_verdicts(owner), owner)
        clean, _ = _unsellable(clean)
        price, bh = solana_tx.priority_price([owner]), _fresh_blockhash()
        (tx, _, n), net, checks, skipped = _simulated_skipping(
            owner, lambda a: cleanup_mod.build_cleanup(owner, a, cu_price=price, blockhash=bh), clean, lambda net: (
            f"We ran this exact transaction as your wallet: it burns {n} fake token{'s' if n != 1 else ''}, closes "
            f"their account{'s' if n != 1 else ''} and returns {net:.6f} SOL to you after the network fee. "
            "Only tokens Lookalike rates as fake are touched."))
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, _net(e))
    clean = [a for a in clean if a not in skipped]
    return {"status": "ok" if net is not None else "blocked", "cleaning": n, "remaining": len(clean) - n,
            "symbols": [a["symbol"] for a in clean[:n]], "reclaimed_sol": round(net or 0, 9),
            "transaction": solana_tx.tx_base64(tx) if net is not None else None, "checks": checks}


@app.post("/api/permissions/revoke")
def permissions_revoke(req: OwnerRequest):
    """Build and simulate revoking every delegate on this wallet's token accounts (up to 20 per transaction)."""
    owner = _valid(req.owner)
    try:
        accts = solana_tx.token_accounts(owner)
        if req.accounts:
            accts = [a for a in accts if a["address"] in set(req.accounts)]
        price, bh = solana_tx.priority_price([owner]), _fresh_blockhash()
        (tx, n), net, checks, _ = _simulated_skipping(
            owner, lambda a: cleanup_mod.build_revoke(owner, a, cu_price=price, blockhash=bh),
            [a for a in accts if a.get("delegate")], lambda net: (
            f"We ran this exact transaction as your wallet: it removes {n} permission{'s' if n != 1 else ''} to move "
            f"your tokens. Nothing is moved; the network fee is {abs(net):.6f} SOL."))
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, _net(e))
    return {"status": "ok" if net is not None else "blocked", "revoking": n,
            "transaction": solana_tx.tx_base64(tx) if net is not None else None, "checks": checks}


# -- sweep another wallet into the logged-in one (#55) ----------------------------------------------------------
def _sweep_pair(source, to):
    source, to = _valid(source), _valid(to)
    if source == to:
        raise HTTPException(400, "That's the wallet you're logged in with: connect the other one to sweep it.")
    return source, to


def _fake_mints(owner):
    return {m for m, v in _fake_verdicts(owner).items() if v.get("verdict") in cleanup_mod.FAKE_VERDICTS}


@app.get("/api/sweep/{source}")
def sweep_plan(source: str, to: str):
    """What sweeping `source` into `to` (the logged-in wallet) would do, per coin, before anything is signed."""
    source, to = _sweep_pair(source, to)
    try:
        accts = solana_tx.token_accounts(source)
        holdings = {h["mint"]: h for h in portfolio(source).get("holdings", [])}
        dest = solana_tx.Pubkey.from_string(to)
        dest_mints = {a["mint"] for a in solana_tx.token_accounts(to)
                      if a["address"] == str(solana_tx.ata(dest, solana_tx.Pubkey.from_string(a["mint"]),
                                                           solana_tx.Pubkey.from_string(a["program"])))}
        lamports = solana_tx.rpc("getBalance", [source])["value"]
        def sells(mint, raw, n=[0]):
            """Whether this token can be sold for SOL right now (a Jupiter quote), for at most 10 per plan."""
            n[0] += 1
            if n[0] > 10:
                return False
            try:
                return int(jupiter.quote(mint, jupiter.WSOL, raw).get("outAmount") or 0) > 0
            except Exception:
                return False
        p = sweep_mod.plan(source, accts, holdings, _fake_mints(source), dest_mints, lamports, sells=sells)
    except RuntimeError as e:
        raise HTTPException(502, _net(e))
    for it in p["items"]:
        it["dest_has"] = it["mint"] in dest_mints
    p.update(to=to, source_note="Data by CoinGecko API (holdings, values, listings). Verdicts are Lookalike's.")
    return p


class SweepRequest(BaseModel):
    source: str
    to: str
    step: str                              # "accounts" or "sol"
    move: list[str] = []                   # coins to move to the logged-in wallet (nothing else moves)
    burn: list[str] = []                   # fake tokens to burn (only ones Lookalike rates as fake)
    exact: bool = False                    # the wallet signed earlier steps unchanged: the other wallet can end at zero
    skip: list[str] = []                   # coins an earlier step left out (they can't be handled): not tried again


@app.post("/api/sweep/prepare")
def sweep_prepare(req: SweepRequest):
    """Build and simulate the next transaction of the sweep, from the chain as it is now. Swaps go through
    /api/swap/prepare first; then the accounts step (repeat until it says done); then the SOL step."""
    source, to = _sweep_pair(req.source, req.to)
    if req.step not in ("accounts", "sol"):
        raise HTTPException(400, "Unknown step.")
    try:
        price, bh = solana_tx.priority_price([source]), _fresh_blockhash()
        if req.step == "accounts":
            # straight from the chain at "confirmed": the step before this one has just landed
            accts = [a for a in solana_tx._token_accounts(source, commitment="confirmed") if a["mint"] not in set(req.skip)]
            held = {h["mint"]: h for h in portfolio(source).get("holdings", [])}
            # burnable when chosen: unlisted with no value, and the sub-cent crumbs a swap left of a coin
            no_value = sweep_mod.burnable_unlisted(held) | sweep_mod.crumbs(accts, held)
            fake = _fake_mints(source)
            build = lambda a: sweep_mod.build_accounts_step(source, to, a, fake, set(req.move), set(req.burn),
                                                            price, bh, no_value=no_value)
            if build(accts)[0] is None:
                return {"status": "done", "transaction": None, "done": [], "left": 0}
            # one coin that can't be handled (transfer hook, paused mint…) is left out and named, never a jam
            (tx, done, left), net, checks, skipped = _simulated_skipping(
                source, build, accts, lambda net: (
                    f"We ran this exact transaction as the other wallet. Coins go only to {to[:4]}…{to[-4:]}; the "
                    f"deposits come back to the other wallet ({net:+.6f} SOL there), and move with the last step."))
            return {"status": "ok" if net is not None else "blocked", "done": done, "left": left,
                    "skipped": [a.get("symbol") or a["mint"] for a in skipped], "skipped_mints": [a["mint"] for a in skipped],
                    "transaction": solana_tx.tx_base64(tx) if net is not None else None, "checks": checks}
        lamports = solana_tx.rpc("getBalance", [source, {"commitment": "confirmed"}])["value"]
        tx, amount, fee = sweep_mod.build_sol_step(source, to, lamports, price, bh, exact=req.exact)
        kept = 0 if req.exact else min(sweep_mod.KEEP_LAMPORTS, max(0, lamports - fee))
        if tx is None:
            return {"status": "done", "transaction": None, "amount_sol": 0, "fee_sol": fee / 1e9}
        sim = solana_tx.simulate(tx, watch=[source, to])
        if not sim["ok"]:
            return {"status": "blocked", "transaction": None, "checks": [
                {"name": "simulation", "level": "block", "title": "Simulated: it would fail", "detail": sim["error"]}]}
        return {"status": "ok", "transaction": solana_tx.tx_base64(tx), "amount_sol": amount / 1e9, "fee_sol": fee / 1e9,
                "kept_sol": kept / 1e9,
                "checks": [{"name": "simulation", "level": "ok", "title": "Simulated: it goes through",
                            "detail": f"We ran this exact transaction as the other wallet: {amount / 1e9:.6f} SOL goes to "
                                      f"{to[:4]}…{to[-4:]}, {fee / 1e9:.6f} SOL is the network fee, and the other wallet "
                                      + ("ends at zero." if req.exact else
                                         f"keeps {kept / 1e9:.4f} SOL, room for any fee your wallet adds as it signs.")}]}
    except solana_tx.SendError as e:
        raise HTTPException(400, str(e))
    except RuntimeError as e:
        raise HTTPException(502, _net(e))


@app.get("/api/balance/{wallet}")
def balance(wallet: str, mint: str = "SOL"):
    """The exact on-chain balance of SOL or a token (CoinGecko's balance view can lag)."""
    _valid(wallet)
    try:
        if mint in ("SOL", "", "11111111111111111111111111111111"):
            lamports = solana_tx.rpc("getBalance", [wallet])["value"]
            return {"mint": "SOL", "amount": format(Decimal(lamports) / Decimal(10 ** 9), "f"), "decimals": 9}
        _valid(mint)
        accts = solana_tx.rpc("getTokenAccountsByOwner", [wallet, {"mint": mint}, {"encoding": "jsonParsed"}])["value"]
        raw = sum(int(a["account"]["data"]["parsed"]["info"]["tokenAmount"]["amount"]) for a in accts)
        dec = accts[0]["account"]["data"]["parsed"]["info"]["tokenAmount"]["decimals"] if accts else 0
        return {"mint": mint, "amount": format((Decimal(raw) / Decimal(10 ** dec)).normalize(), "f") if raw else "0",
                "decimals": dec}
    except RuntimeError as e:
        raise HTTPException(502, _net(e))


# -- anonymous counters (#31) -------------------------------------------------------------------------------
EVENTS = {"connect", "first_result", "signed_send", "signed_swap", "signed_reclaim", "signed_cleanup", "signed_revoke", "sign_checked", "ext_protect", "prove_link", "prove_signed", "request_created", "request_paid", "signed_sweep"}


class Event(BaseModel):
    name: str
    ms: float | None = None


@app.post("/api/event")
def event(e: Event):
    """Count one anonymous event. Only names from a fixed list are accepted; nothing about the visitor is kept."""
    if e.name not in EVENTS:
        raise HTTPException(400, "Unknown event.")
    db = dbmod.get()
    if e.name == "first_result":
        ms = max(0, min(int(e.ms or 0), 600_000))
        db.bump("first_result"); db.bump("first_result_ms_sum", ms)
        if ms < 60_000:
            db.bump("first_result_under_60s")
    else:
        db.bump(e.name)
    return {"ok": True}


@app.get("/api/stats")
def stats(days: int = Query(14, ge=1, le=90)):
    """Daily anonymous totals, with the funnel and time to first result worked out."""
    per_day = dbmod.get().counters(days)
    tot = {}
    for d in per_day.values():
        for k, v in d.items():
            tot[k] = tot.get(k, 0) + v
    div = lambda a, b: round(a / b, 3) if b else None
    signed = sum(v for k, v in tot.items() if k.startswith("signed_"))
    return {"days": per_day, "totals": tot, "funnel": {
        "scan_completion": div(tot.get("scan_completed", 0), tot.get("scan_started", 0)),
        "connect_per_scan": div(tot.get("connect", 0), tot.get("scan_completed", 0)),
        "signed_per_connect": div(signed, tot.get("connect", 0)),
        "first_result_avg_s": div(tot.get("first_result_ms_sum", 0) / 1000, tot.get("first_result", 0)),
        "first_result_under_60s": div(tot.get("first_result_under_60s", 0), tot.get("first_result", 0))},
        "note": "Anonymous daily totals only: no addresses, no IPs, no visitor ids."}


@app.get("/api/config")
def config():
    """Public client config. The WalletConnect project ID is not a secret: it identifies the app to the relay."""
    return {"walletconnect_project_id": os.environ.get("WALLETCONNECT_PROJECT_ID", "").strip()}


@app.get("/api/usage")
def usage():
    return {"coingecko_calls_since_start": cg().calls if _cg else 0}


_tracker = None


KEEP_AFTER_EXPIRY_S = 7 * 86400     # proofs and payment requests are deleted a week after they expire


def housekeeping(now=None):
    """What the privacy page promises: expired proofs and payment requests are deleted a week after they expire,
    and rate-limit memory forgets idle visitors."""
    now = now or time.time()
    db = dbmod.get()
    db.run("DELETE FROM proofs WHERE expires < ?", (now - KEEP_AFTER_EXPIRY_S,))
    db.run("DELETE FROM pay_requests WHERE expires < ?", (now - KEEP_AFTER_EXPIRY_S,))
    for lim in (_limits, _tx_limits, _heavy_limits, _heavy_daily):
        lim.prune()
    if os.environ.get("ATTACK_TRACKER") == "1":
        build_cases()


def _housekeeping_loop():
    while True:
        try:
            housekeeping()
        except Exception as e:
            _log.warning("housekeeping: %s", e)
        time.sleep(600)


@app.on_event("startup")
def _start_housekeeping():
    if os.environ.get("LOOKALIKE_HOUSEKEEPING", "1") == "1":
        threading.Thread(target=_housekeeping_loop, daemon=True).start()


@app.on_event("startup")
def _start_tracker():
    """The live-attacks tracker runs in the background when ATTACK_TRACKER=1 (production), never in tests."""
    global _tracker
    _tracker = attacks.from_env(cg(), _limits.budget_left, dbmod.get()) if os.environ.get("ATTACK_TRACKER") == "1" else None
    if _tracker:
        _tracker.start()
        if os.environ.get("ATTACK_WATCH") == "1":
            from . import watch

            def price(mint):
                body = cg().get(f"/onchain/simple/networks/solana/token_price/{mint}", ttl=600) or {}
                p = ((body.get("data") or {}).get("attributes") or {}).get("token_prices", {}).get(mint)
                return float(p) if p is not None else None
            # Twin watch (#37): reads the known twins from the Solana node, no CoinGecko calls except a price
            # when a payment is found.
            # It runs all day, so it stays on the public node and never spends the dedicated node's credits.
            watch.Watcher(_tracker.t, lambda m, p: solana_tx.rpc(m, p, url=solana_tx.PUBLIC_RPC), price, rps=float(os.environ.get("ATTACK_WATCH_RPS", 2))).start()


@app.get("/api/attacks")
def attack_stream(limit: int = Query(120, ge=1, le=300)):
    """Poisoning attempts the tracker has seen across Solana, newest first, and any that got paid."""
    if _tracker is None:
        return {"off": True, "stats": None, "stream": [], "payments": []}
    snap = _tracker.snapshot(limit)
    db = dbmod.get()
    for p in snap.get("payments") or []:
        c = db.cache_get(f"autocase:{p['tx']}")
        if c:
            p["case_id"] = c["id"]          # written up on /cases, with its replay
        elif (no := db.cache_get(f"autocase-no:{p['tx']}")):
            p["case_no"] = _case_no(no.get("reason") or "")
    return snap


def _case_no(reason):
    """Why a verified payment wasn't written up as a case, in the page's words (autocases keeps the technical one)."""
    m = re.search(r"paid the real address real value (\d+) time", reason)
    if m:
        n = int(m.group(1))
        return ("they had never paid the real address, or been paid by it, before the bait, so nothing shows a "
                "copy fooled them" if n == 0 else
                f"they had paid the real address only {n} time before, too little to show a copy fooled them")
    for key, words in (("no bait", "the twin hadn't baited them before the payment"),
                       ("more than dust", "the twin had sent them more than dust, so they may know each other"),
                       ("signed", "their own wallet didn't sign the payment"),
                       ("detector", "Lookalike's detector wouldn't have flagged the twin at that moment"),
                       ("wasn't found", "the payment couldn't be matched in its own transaction")):
        if key in reason:
            return words
    return "it didn't pass every check"


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/attacks")
def attacks_page():
    return FileResponse(WEB / "index.html")


TRACKER_STARTED = "2026-12-02"
AUTOCASE_TTL = 10 * 365 * 86400


def _auto_cases():
    """Cases the live tracker found and wrote up (lookalike/autocases.py), newest first."""
    db = dbmod.get()
    out = []
    for r in db.all("SELECT tx FROM payments WHERE verified=1 ORDER BY at DESC"):
        c = db.cache_get(f"autocase:{r['tx']}")
        if c and all(o["id"] != c["id"] for o in out):          # a case covering several payments, listed once
            # caught live: the loss happened after the tracker started; else found later, in a history it read
            out.append(dict(c, caught_live=c["date"] >= TRACKER_STARTED))
    return out


def build_cases(limit=1):
    """Write up verified payments that have no case yet (a few node reads each); a rejected one is retried daily."""
    from . import autocases
    from .watch import parse_tx
    db = dbmod.get()
    built = 0
    # One case per victim and twin: payments to the same twin by the same wallet are one loss (newest carries it)
    groups = {}
    for r in db.all("SELECT * FROM payments WHERE verified=1 ORDER BY at"):
        groups.setdefault((r["victim"], r["twin"]), []).append(dict(r))
    for rows in sorted(groups.values(), key=lambda g: g[-1]["at"], reverse=True):
        if built >= limit:
            break
        txs = [r["tx"] for r in rows]
        no = db.cache_get(f"autocase-no:{txs[-1]}")
        if all(db.cache_get(f"autocase:{t}") for t in txs) or (no and no.get("rules") == autocases.RULES):
            continue
        built += 1
        latest = dict(rows[-1], group=[{"tx": r["tx"], "usd": r["usd"]} for r in rows])
        try:
            case, why = autocases.build(latest, solana_tx.rpc, parse_tx, replay_mod.replay)
        except Exception as e:
            case, why = None, f"couldn't read it ({type(e).__name__})"
        for t in txs:
            if case:
                db.cache_put(f"autocase:{t}", AUTOCASE_TTL, case)
            else:
                db.cache_put(f"autocase-no:{t}", 86400, {"reason": why, "rules": autocases.RULES})
        if case:
            _log.warning("case written up: %s (%d payment%s)", case["id"], len(txs), "s" if len(txs) > 1 else "")
        else:
            _log.warning("case not published (%s): %s", txs[-1][:8], why)


@app.get("/api/cases")
def cases_list():
    """The hand-written cases (web/cases.json, from published reports) and the ones Lookalike's tracker found."""
    import json as _json
    static = _json.loads(replay_mod.CASES.read_text())
    return {"note": static["note"], "cases": _auto_cases() + static["cases"]}


@app.get("/api/cases/{case_id}/replay")
def case_replay(case_id: str):
    """Step through a verified case: what Lookalike would have said about the twin at each moment."""
    case = replay_mod.load().get(case_id) or next((c for c in _auto_cases() if c["id"] == case_id), None)
    if not case:
        raise HTTPException(404, "No such case.")
    return replay_mod.replay(case)


EXT_DIR = WEB.parent / "extension"
_ext_zip = None


@app.get("/extension")
def extension_page():
    return FileResponse(WEB / "index.html")


@app.get("/lookalike-extension.zip")
def extension_zip():
    """The browser extension as a zip, built from the repo's extension/ folder (load unpacked in Chrome)."""
    global _ext_zip
    if _ext_zip is None:
        import io
        import zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(EXT_DIR.rglob("*")):
                if f.is_file():
                    z.write(f, f"lookalike-extension/{f.relative_to(EXT_DIR)}")
        _ext_zip = buf.getvalue()
    from fastapi import Response
    return Response(_ext_zip, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="lookalike-extension.zip"'})


class ProveCreate(BaseModel):
    expected: str | None = None       # the address you were given, to compare with the one that signs


class ProveSign(BaseModel):
    address: str
    signature: str                    # base64 (Wallet Standard) or base58


@app.post("/api/prove")
def prove_create(req: ProveCreate):
    """Prove it's your wallet (#39): a one-time link for the person you're about to pay."""
    expected = _valid(req.expected.strip()) if req.expected and req.expected.strip() else None
    return prove_mod.create(dbmod.get(), expected)


@app.get("/api/prove/{code}")
def prove_status(code: str):
    try:
        return prove_mod.status(dbmod.get(), code[:40])
    except prove_mod.ProofError as e:
        raise HTTPException(404, str(e))


@app.get("/api/prove/{code}/message")
def prove_message(code: str, address: str):
    try:
        return {"message": prove_mod.message_for(dbmod.get(), code[:40], _valid(address.strip()))}
    except prove_mod.ProofError as e:
        raise HTTPException(400, str(e))


@app.post("/api/prove/{code}")
def prove_sign(code: str, req: ProveSign):
    import base64
    raw = None
    try:
        raw = base64.b64decode(req.signature, validate=True)
    except Exception:
        pass
    if raw is None or len(raw) != 64:
        try:
            from solders.signature import Signature
            raw = bytes(Signature.from_string(req.signature))
        except Exception:
            raise HTTPException(400, "That signature isn't readable.")
    try:
        return prove_mod.verify(dbmod.get(), code[:40], _valid(req.address.strip()), raw)
    except prove_mod.ProofError as e:
        raise HTTPException(400, str(e))


class PayRequestCreate(BaseModel):
    address: str
    amount: str
    symbol: str = "SOL"
    label: str = ""
    note: str = ""


class PayRequestSign(BaseModel):
    signature: str


def _sig_bytes(text):
    import base64
    try:
        raw = base64.b64decode(text, validate=True)
        if len(raw) == 64:
            return raw
    except Exception:
        pass
    try:
        from solders.signature import Signature
        return bytes(Signature.from_string(text))
    except Exception:
        raise HTTPException(400, "That signature isn't readable.")


@app.post("/api/request")
def payreq_create(req: PayRequestCreate):
    """A payment request (#40): the payee signs it with the receiving wallet next."""
    try:
        return payreq_mod.start(dbmod.get(), _valid(req.address.strip()), req.amount, req.symbol.upper(), req.label, req.note)
    except prove_mod.ProofError as e:
        raise HTTPException(400, str(e))


@app.post("/api/request/{code}/sign")
def payreq_sign(code: str, req: PayRequestSign):
    try:
        return payreq_mod.sign(dbmod.get(), code[:40], _sig_bytes(req.signature))
    except prove_mod.ProofError as e:
        raise HTTPException(400, str(e))


@app.get("/api/request/{code}")
def payreq_status(code: str):
    try:
        return payreq_mod.status(dbmod.get(), code[:40], rpc=solana_tx.rpc)
    except prove_mod.ProofError as e:
        raise HTTPException(404, str(e))


@app.get("/wallet/{address}")
def wallet_page(address: str):
    """The wallet page: any address read-only, yours once connected (#51)."""
    return FileResponse(WEB / "index.html")


@app.get("/security")
def security_page():
    return FileResponse(WEB / "index.html")


@app.get("/request")
def payreq_page():
    return FileResponse(WEB / "index.html")


@app.get("/r/{code}")
def payreq_link_page(code: str):
    return FileResponse(WEB / "index.html")


@app.get("/prove")
def prove_page():
    return FileResponse(WEB / "index.html")


@app.get("/p/{code}")
def prove_link_page(code: str):
    return FileResponse(WEB / "index.html")


@app.get("/sign")
def sign_page():
    return FileResponse(WEB / "index.html")


@app.get("/privacy")
def privacy_page():
    return FileResponse(WEB / "index.html")


@app.get("/cases")
def cases_page():
    return FileResponse(WEB / "index.html")


@app.get("/cases/{case_id}")
def case_page(case_id: str):
    """One case on its own page (the list is /cases)."""
    if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", case_id):
        raise HTTPException(404, "No such case.")
    return FileResponse(WEB / "index.html")


app.mount("/static", StaticFiles(directory=WEB), name="static")
