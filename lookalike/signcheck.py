"""Check before you sign (#20): any transaction, Blink or Solana Pay link, in plain words.

The core is the simulation, not a list of programs: the transaction is run as the signer's wallet, and every account
it writes is compared before and after. Whatever program does it, and however deep inside other programs, a token
account that changes owner, a new delegate, a wallet reassigned or value leaving shows up. On top of that, the
instructions are read for the few things that must never hide in a routine approval (Approve, SetAuthority, closing
an account into someone else's wallet, Assign) and for a durable nonce, which lets a signed transaction be held and
sent later. Programs Lookalike doesn't know are flagged "couldn't verify", never passed. Wallets that receive value
go through the Twin Score against the signer's own history.

Links are resolved first: a Solana Pay transfer request is read as a transfer, a Solana Pay transaction request or a
Blink (Solana Action) is asked for the transaction it would have the wallet sign. Fetching a link means the server
calls a URL a stranger chose, so `fetch` only speaks https to public addresses, pins the address it checked, follows
at most three redirects (each checked again) and reads at most 512 KB.
"""
import base64
import ipaddress
import json
import time
import threading
import socket
from urllib.parse import parse_qs, unquote, urljoin, urlsplit

import httpx
from solders.pubkey import Pubkey
from solders.transaction import VersionedTransaction

from .inspect_tx import NAMES as BASE_NAMES
from .solana_tx import SYSTEM_PROGRAM, TOKEN_2022_PROGRAM, TOKEN_PROGRAM

SYSTEM = str(SYSTEM_PROGRAM)
TOKENS = {str(TOKEN_PROGRAM), str(TOKEN_2022_PROGRAM)}
SOL = "SOL"
WSOL = "So11111111111111111111111111111111111111112"
STABLES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC", "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT"}
KNOWN = {**BASE_NAMES,
         "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium",
         "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "Raydium CLMM",
         "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "Raydium CPMM",
         "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca",
         "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora",
         "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P": "Pump.fun",
         "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s": "Metaplex",
         "Stake11111111111111111111111111111111111111": "Stake",
         "AddressLookupTab1e1111111111111111111111111": "Address lookup table"}
MAX_WATCH = 40                 # accounts compared before and after (signer, then the signer's token accounts first)
MAX_WRITABLE = 128
MAX_LOOKUP_TABLES = 4          # real transactions use 1-3; each one is a node read
FETCH_DEADLINE_S = 10          # a link's whole answer, redirects included
_FETCHES = threading.BoundedSemaphore(4)             # writable accounts read before simulating (a real transaction has far fewer)


class _TooMany(Exception):
    """More of the signer's accounts are writable than we compare: the check fails closed."""
MAX_RECIPIENTS = 3             # wallets put through the Twin Score
MAX_BYTES = 512 * 1024


class LinkError(Exception):
    """A link we couldn't or wouldn't resolve, in words a person can act on."""


def _short(a):
    return f"{a[:4]}…{a[-4:]}"


# -- links ----------------------------------------------------------------------------------------------------
def parse_link(link):
    """("transfer", fields) for a Solana Pay transfer request, ("request", url) for a Solana Pay transaction request,
    ("action", url) for a Blink / Solana Action."""
    s = (link or "").strip()
    if s.startswith("solana:"):
        rest = s[len("solana:"):]
        if rest.lower().startswith("https"):
            return "request", unquote(rest)
        recipient, _, query = rest.partition("?")
        q = {k: v[0] for k, v in parse_qs(query).items()}
        try:
            Pubkey.from_string(recipient)
        except Exception:
            raise LinkError("That Solana Pay link doesn't name a valid recipient.")
        return "transfer", {"recipient": recipient, "amount": q.get("amount"), "mint": q.get("spl-token"),
                            "label": q.get("label"), "message": q.get("message"), "memo": q.get("memo")}
    if s.startswith("solana-action:"):
        return "action", unquote(s[len("solana-action:"):])
    if s.startswith("https://"):
        action = parse_qs(urlsplit(s).query).get("action")          # dial.to/?action=solana-action:https://...
        if action and action[0].startswith("solana-action:"):
            return "action", action[0][len("solana-action:"):]
        return "action", s
    raise LinkError("Paste a transaction, a Blink, or a Solana Pay link (it starts with solana:).")


def _public_ip(host):
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
    except socket.gaierror:
        raise LinkError(f"{host} doesn't exist.")
    if not ips or not all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in ips):
        raise LinkError("That link points to a private network address, so we won't open it.")
    return sorted(ips)[0]


def fetch(method, url, body=None):
    """JSON from a link a stranger chose: https to public addresses only, address pinned, small, bounded: a total
    deadline (a server dripping one byte at a time can't hold a worker), no compressed answers (no gzip bomb),
    and only a few fetches at once."""
    if not _FETCHES.acquire(timeout=5):
        raise LinkError("Too many links are being checked right now. Try again in a moment.")
    try:
        return _fetch_json(url, method, body)
    finally:
        _FETCHES.release()


def _fetch_json(url, method, body):
    deadline = time.monotonic() + FETCH_DEADLINE_S
    for _ in range(4):
        u = urlsplit(url)
        if u.scheme != "https" or not u.hostname:
            raise LinkError("Only https links can be checked.")
        if u.port not in (None, 443):
            raise LinkError("Only links on the standard https port can be checked.")
        ip = _public_ip(u.hostname)
        target = f"https://{'[' + ip + ']' if ':' in ip else ip}{u.path or '/'}" + (f"?{u.query}" if u.query else "")
        headers = {"Host": u.hostname, "Accept": "application/json", "User-Agent": "Lookalike-signcheck",
                   "Accept-Encoding": "identity"}
        content = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            content = json.dumps(body)
        try:
            with httpx.Client(timeout=min(8, max(1, deadline - time.monotonic())), follow_redirects=False) as c:
                req = c.build_request(method, target, headers=headers, content=content,
                                      extensions={"sni_hostname": u.hostname})
                r = c.send(req, stream=True)
                try:
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                        url = urljoin(url, r.headers["location"])
                        if r.status_code == 303:
                            method, body = "GET", None
                        continue
                    if r.headers.get("content-encoding", "identity").lower() != "identity":
                        raise LinkError("The link answered in a compressed form we don't read.")
                    data = b""
                    for chunk in r.iter_raw():
                        data += chunk
                        if len(data) > MAX_BYTES:
                            raise LinkError("The link's answer is too large to check.")
                        if time.monotonic() > deadline:
                            raise LinkError("The link took too long to answer.")
                finally:
                    r.close()
        except httpx.HTTPError as e:
            raise LinkError(f"Couldn't reach {u.hostname} ({type(e).__name__}).")
        try:
            out = json.loads(data)
        except ValueError:
            raise LinkError("The link didn't answer like a Solana action or payment request.")
        if r.status_code >= 400:
            msg = out.get("message") or out.get("error") if isinstance(out, dict) else None
            raise LinkError(f"The link's server refused ({r.status_code}){': ' + str(msg)[:160] if msg else ''}.")
        if not isinstance(out, dict):
            raise LinkError("The link didn't answer like a Solana action or payment request.")
        return out
    raise LinkError("The link redirects too many times.")


def resolve(link, signer, action=None, fetch=fetch):
    """What a link would have the wallet do: {"kind", ...} with a "transaction" (base64) when it builds one."""
    if action:                                   # the person picked one of a Blink's actions
        res = fetch("POST", action, {"account": signer})
        return {"kind": "blink", "url": action, "transaction": res.get("transaction"), "message": res.get("message")}
    kind, x = parse_link(link)
    if kind == "transfer":
        return {"kind": "transfer", **x}
    if kind == "request":
        try:
            meta = fetch("GET", x)
        except LinkError:
            meta = {}                            # the label is optional; the POST is what matters
        res = fetch("POST", x, {"account": signer})
        return {"kind": "solana-pay", "url": x, "label": meta.get("label"), "message": res.get("message"),
                "transaction": res.get("transaction")}
    meta = fetch("GET", x)
    out = {"kind": "blink", "url": x, "title": meta.get("title"), "description": meta.get("description"),
           "label": meta.get("label")}
    if meta.get("disabled"):
        out["actions"] = []
        return out
    links = (meta.get("links") or {}).get("actions") or [{"label": meta.get("label"), "href": x}]
    acts = [{"label": a.get("label"), "href": urljoin(x, a.get("href") or x),
             "parameters": [{"name": p.get("name"), "label": p.get("label") or p.get("name")}
                            for p in a.get("parameters") or []]} for a in links]
    out["actions"] = acts
    ready = [a for a in acts if not a["parameters"] and "{" not in a["href"]]
    if len(acts) == 1 and ready:
        res = fetch("POST", ready[0]["href"], {"account": signer})
        out.update(transaction=res.get("transaction"), message=res.get("message"), chosen=ready[0]["label"])
    return out


# -- the transaction ------------------------------------------------------------------------------------------
def decode(tx_b64, fetch_lookup_table):
    """(message, keys in Solana's order, signer keys, writable keys)."""
    msg = VersionedTransaction.from_bytes(base64.b64decode(tx_b64)).message
    static = [str(k) for k in msg.account_keys]
    h = msg.header
    n_sig, ro_sig, ro_unsig = h.num_required_signatures, h.num_readonly_signed_accounts, h.num_readonly_unsigned_accounts
    writable = static[:n_sig - ro_sig] + static[n_sig:len(static) - ro_unsig]
    lw, lr = [], []
    lookups = getattr(msg, "address_table_lookups", None) or []
    if len(lookups) > MAX_LOOKUP_TABLES:
        raise ValueError("too many lookup tables")
    tables = {}
    for lk in lookups:
        key = str(lk.account_key)
        table = tables[key] = tables.get(key) or fetch_lookup_table(key)
        lw += [table[i] for i in lk.writable_indexes]
        lr += [table[i] for i in lk.readonly_indexes]
    return msg, static + lw + lr, static[:n_sig], writable + lw


COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111"


def network_fee(msg, keys):
    """Lamports the fee payer pays: 5,000 per signature plus the priority fee the compute-budget instructions set."""
    price, limit, others = 0, None, 0
    for ix in msg.instructions:
        data = bytes(ix.data)
        if keys[ix.program_id_index] == COMPUTE_BUDGET and data:
            if data[0] == 3 and len(data) >= 9:
                price = int.from_bytes(data[1:9], "little")
            elif data[0] == 2 and len(data) >= 5:
                limit = int.from_bytes(data[1:5], "little")
        else:
            others += 1
    units = limit if limit is not None else 200_000 * others
    return 5000 * msg.header.num_required_signatures + price * units // 1_000_000


def read_instructions(msg, keys, signer):
    """Programs called, things that hand over control (blocks), and whether a durable nonce is used."""
    programs, blocks, nonce = [], [], False
    for n, ix in enumerate(msg.instructions):
        pid = keys[ix.program_id_index]
        accts = [keys[i] for i in ix.accounts]
        data = bytes(ix.data)
        if pid not in programs:
            programs.append(pid)
        if pid in TOKENS and data:
            op = data[0]
            if op in (4, 13) and len(accts) > (2 if op == 13 else 1):
                blocks.append(f"gives {_short(accts[2] if op == 13 else accts[1])} permission to move tokens from your account")
            elif op == 6 and accts:
                blocks.append(f"changes who controls the account {_short(accts[0])}")
            elif op == 9 and len(accts) > 1 and accts[1] != signer:
                blocks.append(f"closes an account and sends its balance to {_short(accts[1])}")
        if pid == SYSTEM and len(data) >= 4:
            op = int.from_bytes(data[:4], "little")
            if op in (1, 10) and accts and accts[0] == signer:
                blocks.append("hands your wallet to another program")
            elif op == 4 and n == 0:
                nonce = True
    return programs, blocks, nonce


def _token(acc):
    """The parsed token-account info of a jsonParsed account, or None."""
    if not acc or not isinstance(acc.get("data"), dict):
        return None
    parsed = acc["data"].get("parsed") or {}
    return parsed.get("info") if parsed.get("type") == "account" else None


def _on_curve(addr):
    try:
        return Pubkey.from_string(addr).is_on_curve()
    except Exception:
        return False


def diff(signer, watch, before, after):
    """Compare each watched account before and after: the signer's changes per asset (base units), what hands over
    control, and who receives value (wallets only: program-owned addresses such as pool vaults are not people)."""
    changes, blocks, received = {}, [], {}
    for addr, a, b in zip(watch, before, after):
        if addr == signer:
            changes[SOL] = (changes.get(SOL, (0, 9))[0] + (b or {}).get("lamports", 0) - (a or {}).get("lamports", 0), 9)
            if a and b and a.get("owner") == SYSTEM and b.get("owner") != SYSTEM:
                blocks.append(f"makes the program {_short(b.get('owner'))} the owner of your wallet")
            continue
        ta, tb = _token(a), _token(b)
        info = ta or tb
        if info:
            mint, dec = info["mint"], info["tokenAmount"]["decimals"]
            before_amt = int(ta["tokenAmount"]["amount"]) if ta else 0
            after_amt = int(tb["tokenAmount"]["amount"]) if tb else 0
            mine = (ta or {}).get("owner") == signer or (ta is None and tb.get("owner") == signer)
            if mine:
                changes[mint] = (changes.get(mint, (0, dec))[0] + after_amt - before_amt, dec)
                if tb and tb.get("owner") != signer:
                    blocks.append(f"hands your token account {_short(addr)} to {_short(tb['owner'])}")
                if tb and tb.get("delegate") and tb.get("delegate") != (ta or {}).get("delegate"):
                    blocks.append(f"gives {_short(tb['delegate'])} permission to move your {_sym(mint)}")
            elif after_amt > before_amt and _on_curve(tb.get("owner", "")):
                k = (tb["owner"], mint)
                received[k] = (received.get(k, (0, dec))[0] + after_amt - before_amt, dec)
            continue
        gained = (b or {}).get("lamports", 0) - (a or {}).get("lamports", 0)
        if gained > 0 and (b or {}).get("owner") == SYSTEM and _on_curve(addr):
            k = (addr, SOL)
            received[k] = (received.get(k, (0, 9))[0] + gained, 9)
    return changes, blocks, received


def _sym(mint, names=None):
    if mint == SOL:
        return "SOL"
    return (names or {}).get(mint) or STABLES.get(mint) or _short(mint)


def _usd(x):
    return f"${x:,.2f}" if x < 100 else f"${x:,.0f}"


def _token_row(v, sym, paying):
    """What arrives, judged against CoinGecko's listing (the same classifier as the wallet scan)."""
    v = v or {}
    kind = v.get("verdict")
    if kind == "REAL":
        return {"name": "token", "level": "ok", "title": f"Real {sym} arrives",
                "detail": f"It's {v.get('reason', 'listed on CoinGecko')}."}
    if kind == "IMPERSONATOR":
        im = v.get("imitates") or {}
        return {"name": "token", "level": "block", "title": f"You'd get a fake {sym}",
                "detail": f"It copies {im.get('name', 'a listed coin')}, whose official token is a different address "
                          f"({_short(im['mint']) if im.get('mint') else 'per CoinGecko'}). It's worthless."}
    if kind == "BAIT":
        return {"name": "token", "level": "block" if paying else "warn", "title": f"{sym} looks like a bait token",
                "detail": "It isn't listed on CoinGecko, has a low safety score and comes from a single wallet. "
                          "Tokens like this lure people into trades and fake sites."}
    if kind == "UNVERIFIED":
        return {"name": "token", "level": "warn", "title": f"Couldn't verify {sym}",
                "detail": "CoinGecko didn't answer just now. Run the check again in a moment."}
    if kind:
        return {"name": "token", "level": "warn", "title": f"{sym} isn't listed on CoinGecko",
                "detail": f"We can't confirm what it is ({v.get('reason', 'not listed')}). Check the token address "
                          "on the project's official site."}
    return None


def _market_row(m, sym, paying):
    """CoinGecko's pools for a token: none means you could never sell it; thin means selling moves the price."""
    n, liq, vol = m.get("pools", 0), m.get("liquidity_usd") or 0, m.get("volume_24h_usd") or 0
    if n == 0:
        sb = m.get("sell_back")
        if sb and sb.get("ok"):
            via = f" (via {', '.join(sb['route'])})" if sb.get("route") else ""
            return {"name": "market", "level": "warn", "title": f"{sym} isn't on CoinGecko's markets yet",
                    "detail": f"CoinGecko lists no trading pool for it, but Jupiter can sell it back right now{via}"
                              + (f", for about {sb['out_sol']} SOL" if sb.get("out_sol") else "") + ". New tokens "
                              "often trade before they're indexed; still, there's little to go on."}
        both = sb is not None and not sb.get("ok")
        return {"name": "market", "level": "block" if paying else "warn", "title": f"No market for {sym}",
                "detail": "Neither CoinGecko nor Jupiter can find a way to sell it: once you hold it, you couldn't."
                          if both else "CoinGecko lists no trading pool for it, and Jupiter didn't answer: once you "
                                       "hold it, you may not be able to sell it."}
    where = f"{_usd(liq)} of liquidity across {n} pool{'s' if n != 1 else ''}" + \
            (f", {_usd(vol)} traded in 24 h" if vol else "") + f" (CoinGecko{', ' + m['dex'] if m.get('dex') else ''})"
    if liq < 10_000:
        return {"name": "market", "level": "warn", "title": f"Thin market for {sym}",
                "detail": f"{where}. Selling even a little would move the price a lot, and pools this small are "
                          "easy to pull."}
    return {"name": "market", "level": "ok", "title": f"{sym} has a real market", "detail": where + "."}


def _amount(raw, dec):
    s = f"{abs(raw) / 10 ** dec:.{dec}f}".rstrip("0").rstrip(".")
    return s or "0"


def check(tx_b64, signer, *, lookup_table, get_accounts, simulate, recipient_check=None, token_names=None, source=None,
          contract=None, prices=None, token_verdict=None, market=None, sell_back=None):
    """The verdict for one transaction, run as `signer`. Every dependency is passed in (tests use fakes)."""
    checks = []
    out = {"signer": signer, "source": source, "programs": [], "changes": [], "checks": checks}
    try:
        msg, keys, signers, writable = decode(tx_b64, lookup_table)
    except Exception as e:
        checks.append({"name": "decode", "level": "warn", "title": "Couldn't read this transaction",
                       "detail": f"It isn't a Solana transaction we can decode ({type(e).__name__}). Don't sign "
                                 "something nobody can explain."})
        return dict(out, status="unverified", summary="Couldn't read this transaction.")
    programs, blocks, nonce = read_instructions(msg, keys, signer)
    fee = network_fee(msg, keys) if signers and signers[0] == signer else 0
    out["fee_sol"] = _amount(fee, 9)
    out["programs"] = [KNOWN.get(p, f"unknown program {_short(p)}") for p in programs]

    if signer not in signers:
        checks.append({"name": "signer", "level": "warn", "title": "Your wallet isn't asked to sign this",
                       "detail": f"It's signed by {', '.join(_short(s) for s in signers)}. What follows is what it "
                                 "would do to your wallet, which may be nothing."})

    # Simulate as the signer and compare accounts before and after: the signer, then EVERY token account of the
    # signer's that the transaction can write (wherever it sits in the list: lookup tables let an attacker push it
    # past any fixed cut-off), then the other writable accounts up to MAX_WATCH. If the signer's own accounts alone
    # don't fit, fail closed: we can't vouch for what we didn't compare.
    uniq = list(dict.fromkeys([signer] + [k for k in writable if k != signer]))[:MAX_WRITABLE]
    sim, changes, sim_blocks, received, watch, before = None, {}, [], {}, [signer], []
    too_many = len(dict.fromkeys(writable)) > MAX_WRITABLE
    try:
        before_all = get_accounts(uniq)
        mine = [k for k, acc in zip(uniq[1:], before_all[1:]) if (_token(acc) or {}).get("owner") == signer]
        rest = [k for k in uniq[1:] if k not in set(mine)]
        too_many = too_many or 1 + len(mine) > MAX_WATCH
        watch = ([signer] + mine + rest)[:MAX_WATCH]
        idx = {k: i for i, k in enumerate(uniq)}
        before = [before_all[idx[k]] for k in watch]
        if too_many:
            raise _TooMany()
        sim = simulate(tx_b64, watch)
    except _TooMany:
        checks.append({"name": "accounts", "level": "warn", "title": "Too many of your accounts to compare",
                       "detail": f"This transaction can change more accounts of yours than we compare ({MAX_WATCH}), so "
                                 "we can't say what it would move. Real apps rarely do this: don't sign it unless you "
                                 "know exactly why."})
    except Exception as e:
        checks.append({"name": "simulation", "level": "warn", "title": "Couldn't simulate it",
                       "detail": f"The Solana network didn't answer ({type(e).__name__}), so we can't say what it "
                                 "would move. Try again in a moment before signing."})
    if sim is not None:
        if sim["ok"]:
            changes, sim_blocks, received = diff(signer, watch, before, sim.get("accounts_after") or [None] * len(watch))
            if SOL in changes:                   # the fee is shown on its own, not as value leaving
                raw, dec = changes[SOL]
                changes[SOL] = (raw + min(fee, max(-raw, 0)), dec)
                if changes[SOL][0] == 0:
                    del changes[SOL]
        else:
            checks.append({"name": "simulation", "level": "warn", "title": "It would fail right now",
                           "detail": f"{sim.get('error') or 'The simulation failed.'} A failing transaction moves "
                                     "nothing, but it also shows nothing: don't sign it until it's explained."})

    names = token_names([m for m in changes if m != SOL]) if token_names and changes else {}
    leaves = [(m, r, d) for m, (r, d) in changes.items() if r < 0]
    arrives = [(m, r, d) for m, (r, d) in changes.items() if r > 0]
    # CoinGecko prices: every change in dollars, so "what leaves" reads as money.
    px = {}
    if prices and changes:
        try:
            got = prices([WSOL if m == SOL else m for m in changes])
            px = {m: got.get(WSOL if m == SOL else m) for m in changes}
        except Exception:
            px = {}
    usd = {m: abs(r) / 10 ** d * px[m] for m, r, d in leaves + arrives if px.get(m) is not None}
    out["changes"] = [{"mint": m, "symbol": _sym(m, names), "amount": ("-" if r < 0 else "+") + _amount(r, d),
                       "usd": round(usd[m], 2) if m in usd else None} for m, r, d in leaves + arrives]
    if sim is not None and sim["ok"]:
        def says(items):
            return ", ".join(f"{_amount(r, d)} {_sym(m, names)}" + (f" ({_usd(usd[m])})" if m in usd else "")
                             for m, r, d in items)
        if not leaves and not arrives:
            detail = "Nothing leaves or arrives in your wallet."
        else:
            detail = (f"Leaves your wallet: {says(leaves)}" if leaves else "Nothing leaves your wallet") + \
                     (f". Arrives: {says(arrives)}." if arrives else ". Nothing arrives.")
        if fee:
            detail += f" Network fee: about {_amount(fee, 9)} SOL."
        if px:
            detail += " Prices: CoinGecko."
        checks.insert(0, {"name": "changes", "level": "ok", "title": "What leaves and what arrives",
                          "detail": "Run as your wallet right now. " + detail})
        # A trade that hands back far less than it takes is the Blink scam in one line.
        out_usd = sum(usd.get(m, 0) for m, _, _ in leaves)
        in_usd = sum(usd.get(m, 0) for m, _, _ in arrives)
        priced = leaves and arrives and all(m in usd for m, _, _ in leaves + arrives)
        if priced and out_usd >= 5 and in_usd < 0.5 * out_usd:
            checks.append({"name": "value", "level": "warn", "title": "You'd get far less than you give",
                           "detail": f"At CoinGecko prices you'd give about {_usd(out_usd)} and get about "
                                     f"{_usd(in_usd)} back. Sign only if that's what you meant to do."})

    # Every token that would arrive: is it the real one (CoinGecko listing), and could you ever sell it (pools)?
    for m, r, d in [a for a in arrives if a[0] != SOL][:3]:
        sym = _sym(m, names)
        verdict = None
        if token_verdict:
            try:
                verdict, sym = token_verdict(m)
                sym = sym or _sym(m, names)
                for c in out["changes"]:
                    if c["mint"] == m:
                        c["symbol"] = sym
            except Exception:
                verdict = None
        row = _token_row(verdict, sym, paying=bool(leaves))
        if row:
            checks.append(row)
        if market and m not in STABLES and (verdict or {}).get("verdict") not in ("IMPERSONATOR", "BAIT"):
            try:
                mk = market(m)
                if mk.get("pools", 0) == 0 and sell_back:   # not on CoinGecko yet: can Jupiter sell it back?
                    try:
                        mk["sell_back"] = sell_back(m, r)
                    except Exception:
                        mk["sell_back"] = None
                checks.append(_market_row(mk, sym, paying=bool(leaves)))
            except Exception:
                pass

    named = " ".join(sim_blocks)
    hands = list(dict.fromkeys(sim_blocks + [b for b in blocks
                                             if not ("permission" in b and b.split(" ")[1] in named)]))
    if hands:
        checks.append({"name": "control", "level": "block", "title": "It hands over control",
                       "detail": "It " + "; it ".join(hands) + ". Approvals like these are how drainers empty a "
                                 "wallet later, long after the signature. Don't sign it."})
    elif sim is not None and sim["ok"]:
        checks.append({"name": "control", "level": "ok", "title": "No permissions or ownership change",
                       "detail": "No one gets permission to move your tokens, and nothing changes who controls your "
                                 "wallet or its accounts."})

    if nonce:
        checks.append({"name": "nonce", "level": "warn", "title": "It can be held and sent later",
                       "detail": "It uses a durable nonce, so it doesn't expire after a minute like a normal "
                                 "transaction: whoever holds it can send it hours or days from now, when your "
                                 "balances may differ. Drainers use this. Sign only if you expected it."})

    unknown = [p for p in programs if p not in KNOWN]
    rows = []
    for p in unknown[:3] if contract else []:   # each unknown program gets its contract check (#38)
        try:
            rows.append(contract(p))
        except Exception:
            pass
    checks += rows
    unexplained = [p for p in unknown if p not in {r["contract"]["address"] for r in rows}]
    if unexplained:
        checks.append({"name": "programs", "level": "warn", "title": "Couldn't verify a program it calls",
                       "detail": f"It calls {', '.join(_short(p) for p in unexplained)}, which Lookalike doesn't know. "
                                 "The simulation shows its effect on your wallet as of now, but not what the program "
                                 "is. Sign only if you trust the site that gave you this."})
    elif not unknown:
        checks.append({"name": "programs", "level": "ok", "title": "Known programs",
                       "detail": "It only calls " + ", ".join(dict.fromkeys(out["programs"])) + "."})

    # Wallets that receive value when yours sends it: the Twin Score against your own history.
    if recipient_check and leaves:
        sent = {m for m, _, _ in leaves}
        top = sorted(((k, v) for k, v in received.items() if k[1] in sent), key=lambda kv: -kv[1][0])
        for (who, mint), (raw, dec) in top[:MAX_RECIPIENTS]:
            c = dict(recipient_check(who))
            c["title"] = f"{c['title']}: {_short(who)} gets {_amount(raw, dec)} {_sym(mint, names)}"
            checks.append(c)

    levels = {c["level"] for c in checks}
    out["status"] = "blocked" if "block" in levels else "warn" if "warn" in levels else "ok"
    out["summary"] = _summary(out["status"], checks, "sign")
    return out


def _summary(status, checks, verb):
    if status == "blocked":
        t = next(c["title"] for c in checks if c["level"] == "block")
        return f"Don't {verb}: " + t[:1].lower() + t[1:] + "."
    return f"Check the warnings before you {verb}." if status == "warn" else "No known threat in the checks performed."


def transfer_request(fields, signer, *, recipient_check, token_check):
    """A Solana Pay transfer request: the wallet builds the transfer itself, so the questions are who and what."""
    checks = [recipient_check(fields["recipient"]), token_check(fields.get("mint"))]
    what = f"{fields.get('amount') or 'an amount you choose'} {'SOL' if not fields.get('mint') else _sym(fields['mint'])}"
    checks.insert(0, {"name": "request", "level": "ok", "title": "A payment request",
                      "detail": f"It asks your wallet to send {what} to {_short(fields['recipient'])}"
                                + (f" for {fields['label']}" if fields.get("label") else "") + "."})
    levels = {c["level"] for c in checks}
    status = "blocked" if "block" in levels else "warn" if "warn" in levels else "ok"
    return {"signer": signer, "source": {"kind": "transfer", **fields}, "programs": [], "changes": [],
            "checks": checks, "status": status, "summary": _summary(status, checks, "pay")}
