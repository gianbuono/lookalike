"""Fake-token check: is each token a wallet received the real one, an impersonator, or a bait airdrop?

CoinGecko decides what's real:
- REAL: token info names a CoinGecko coin (`coingecko_coin_id`), i.e. this mint is listed.
- IMPERSONATOR: unlisted, and its symbol belongs to a listed coin whose official Solana mint is a different
  address. Found via CoinGecko search (symbol -> coins) and each coin's Solana platform address.
- BAIT: unlisted, low CoinGecko GT score, and sent by a single sender (the airdrop pattern).
- UNKNOWN: anything else.

`classify` is pure; `gather` does the CoinGecko calls (cached in the client).
"""
from dataclasses import dataclass, field

from .detect import NATIVE_SOL

BAIT_GT_SCORE = 40
MAX_TOKENS = 40          # per scan, to stay gentle with the API key
MAX_SEARCH_COINS = 3     # listed coins checked per symbol


@dataclass
class Received:
    mint: str
    symbol: str
    name: str
    times: int = 0
    senders: set = field(default_factory=set)
    first: str = ""
    last: str = ""
    bought: bool = False          # it arrived in a transaction where the wallet also sent something: a swap


@dataclass
class TokenVerdict:
    mint: str
    symbol: str
    name: str
    verdict: str              # REAL, IMPERSONATOR, BAIT, UNKNOWN
    reason: str
    coin_id: str | None       # CoinGecko coin this mint is listed as
    imitates: dict | None     # {"coin_id", "name", "mint"} for impersonators
    gt_score: float | None    # CoinGecko's GT score (theirs, not ours)
    times: int
    senders: int
    first: str = ""           # first time this wallet received it (ISO)
    last: str = ""


def received_tokens(transfers_rows):
    """Inbound non-SOL tokens from CoinGecko transfer rows, newest first."""
    out = {}
    # Transactions where the wallet sent something: a token arriving in one of them was bought (a swap), not dropped.
    sent_in = {a.get("tx_hash") for a in transfers_rows if a["direction"] == "out" and a.get("tx_hash")}
    for a in transfers_rows:
        if a["direction"] != "in" or a["token_address"] in NATIVE_SOL:
            continue
        r = out.get(a["token_address"])
        if r is None:
            r = out[a["token_address"]] = Received(a["token_address"], a.get("symbol") or "?", a.get("name") or "",
                                                   last=a["block_timestamp"])
        r.times += 1
        r.senders.add(a["from_address"])
        r.bought = r.bought or (a.get("tx_hash") in sent_in)
        r.first = a["block_timestamp"]
    return list(out.values())


def classify(rec, info, listed_mints_for_symbol):
    """rec: Received. info: CoinGecko token info dict (or None).
    listed_mints_for_symbol: [{"coin_id", "name", "mint"}] for listed coins sharing rec's symbol."""
    info = info or {}
    coin = info.get("coingecko_coin_id")
    gt = info.get("gt_score")
    base = dict(mint=rec.mint, symbol=rec.symbol, name=rec.name, coin_id=coin, gt_score=gt,
                times=rec.times, senders=len(rec.senders), first=rec.first, last=rec.last)
    if coin:
        return TokenVerdict(verdict="REAL", reason=f"listed on CoinGecko as {coin}", imitates=None, **base)
    other = next((c for c in listed_mints_for_symbol if c["mint"] and c["mint"] != rec.mint), None)
    airdrop_like = len(rec.senders) == 1 or gt is None or gt < 50
    if other and airdrop_like:
        return TokenVerdict(verdict="IMPERSONATOR", imitates=other,
                            reason=f"uses the symbol of {other['name']}, whose official mint is a different address",
                            **base)
    if other:
        # Memecoins share tickers by coincidence; without the airdrop pattern we don't call it a fake.
        return TokenVerdict(verdict="UNKNOWN", imitates=other,
                            reason=f"shares the symbol of {other['name']} but may be a different project",
                            **base)
    if getattr(rec, "bought", False):
        # A single sender is normal for a purchase (the pool): bought, it's not an airdrop.
        return TokenVerdict(verdict="UNKNOWN", imitates=None, reason="not listed on CoinGecko; you got it in a swap",
                            **base)
    if (gt is None or gt < BAIT_GT_SCORE) and len(rec.senders) == 1:
        return TokenVerdict(verdict="BAIT", imitates=None,
                            reason="not listed, low safety score, sent by a single wallet", **base)
    return TokenVerdict(verdict="UNKNOWN", imitates=None, reason="not listed on CoinGecko", **base)


def worth_searching(rec, info):
    """Only look for an impersonated coin when the token looks like an airdrop: the search costs API calls,
    and classify() won't call a token an impersonator without that pattern anyway."""
    if (info or {}).get("coingecko_coin_id"):
        return False
    gt = (info or {}).get("gt_score")
    return gt is None or gt < 50 or (rec is not None and len(rec.senders) == 1)


def gather(cg, transfers_rows):
    """Classify every token a wallet received (up to MAX_TOKENS, most frequent first)."""
    recs = sorted(received_tokens(transfers_rows), key=lambda r: -r.times)[:MAX_TOKENS]
    verdicts = []
    for rec in recs:
        info = cg.token_info(rec.mint)
        listed = []
        if rec.symbol and rec.symbol != "?" and worth_searching(rec, info):
            listed = listed_for_symbol(cg, rec.symbol)
        verdicts.append(classify(rec, info, listed))
    order = {"IMPERSONATOR": 0, "BAIT": 1, "UNKNOWN": 2, "REAL": 3}
    return sorted(verdicts, key=lambda v: (order[v.verdict], -v.times))


def listed_for_symbol(cg, symbol):
    """Listed CoinGecko coins with exactly this symbol that have an official Solana mint."""
    body = cg.get("/search", ttl=86400, query=symbol) or {}
    coins = [c for c in body.get("coins", []) if (c.get("symbol") or "").lower() == symbol.lower()]
    coins.sort(key=lambda c: c.get("market_cap_rank") or 10 ** 9)
    out = []
    for c in coins[:MAX_SEARCH_COINS]:
        mint = cg.coin_solana_mint(c["id"])
        if mint:
            out.append({"coin_id": c["id"], "name": c.get("name") or c["id"], "mint": mint})
    return out
