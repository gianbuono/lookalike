"""CoinGecko API client, server-side only.

The key is read from the environment and sent as a header; it never reaches a browser or the repo.
Calls are paced well under the plan's limit, cached where the answer changes slowly, and counted so the
monthly credit (500k on the hackathon key) can be watched.
"""
import os
import threading
import time

import httpx

BASE_URL = "https://pro-api.coingecko.com/api/v3"
SOLANA = "solana"


class CoinGeckoError(RuntimeError):
    def __init__(self, status, path, body):
        super().__init__(f"CoinGecko {status} on {path}: {str(body)[:200]}")
        self.status = status


class CoinGecko:
    def __init__(self, api_key=None, min_interval=0.5, timeout=20, transport=None, cache=None):
        key = (api_key or os.environ.get("COINGECKO_API_KEY", "")).strip()
        if not key:
            raise RuntimeError("COINGECKO_API_KEY is not set")
        self._http = httpx.Client(base_url=BASE_URL, headers={"x-cg-pro-api-key": key},
                                  timeout=timeout, transport=transport)
        self.min_interval = min_interval  # 0.5 s = at most 120 calls/min, a quarter of the 500/min limit
        self.calls = 0
        self._last = 0.0
        self._lock = threading.Lock()
        self._cache = {}
        self.store = cache          # the database (cache_get/cache_put); in-memory when None (tests)

    # -- plumbing ---------------------------------------------------------------------------------------
    def _pace(self):
        with self._lock:
            wait = self._last + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            self.calls += 1

    def get(self, path, ttl=0, **params):
        """GET a path and return its JSON. 404 returns None. Retries 429 and 5xx with backoff."""
        key = (path, tuple(sorted(params.items())))
        skey = "cg:" + path + "?" + "&".join(f"{k}={v}" for k, v in key[1])
        if ttl and self.store is not None:
            hit = self.store.cache_get(skey)
            if hit is not None:
                return hit
        else:
            hit = self._cache.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
        r = None
        for attempt in range(4):
            self._pace()
            try:
                r = self._http.get(path, params=params)
            except httpx.TransportError:
                # Network blips (DNS, connection resets): back off and retry.
                if attempt == 3:
                    raise
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 200:
                body = r.json()
                if ttl and self.store is not None:
                    self.store.cache_put(skey, ttl, body)
                elif ttl:
                    self._cache[key] = (time.monotonic() + ttl, body)
                return body
            if r.status_code == 404:
                return None
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(2 ** attempt)
                continue
            raise CoinGeckoError(r.status_code, path, r.text)
        raise CoinGeckoError(r.status_code, path, r.text)

    # -- endpoints --------------------------------------------------------------------------------------
    def wallet_transfers(self, wallet, max_pages=5, stop_before=None, timings=None):
        """A wallet's token transfers, newest first, as CoinGecko's attribute dicts.

        Pages back through the cursor up to `max_pages` (100 per page). `stop_before` (ISO timestamp) stops
        once older transfers are reached, so a rescan only reads what's new. `timings`, when given, gets the
        seconds each page took.
        """
        rows, cursor = [], None
        for _ in range(max_pages):
            params = {"cursor": cursor} if cursor else {}
            t0 = time.monotonic()
            body = self.get(f"/onchain/networks/{SOLANA}/wallets/{wallet}/transfers", **params) or {}
            if timings is not None:
                timings.append(time.monotonic() - t0)
            page = [r["attributes"] for r in body.get("data") or []]
            if stop_before:
                fresh = [a for a in page if a["block_timestamp"] > stop_before]
                rows += fresh
                if len(fresh) < len(page):
                    break
            else:
                rows += page
            cursor = (body.get("meta") or {}).get("next_cursor")
            if not cursor:
                break
        return rows

    def token_info(self, mint):
        """Token info: CoinGecko listing (coingecko_coin_id), GT score, authorities, holders. Cached 1 h."""
        body = self.get(f"/onchain/networks/{SOLANA}/tokens/{mint}/info", ttl=3600)
        return (body or {}).get("data", {}).get("attributes")

    def coin_solana_mint(self, coin_id):
        """The official Solana mint CoinGecko lists for a coin, or None. Cached 1 day."""
        body = self.get(f"/coins/{coin_id}", ttl=86400, localization="false", tickers="false",
                        market_data="false", community_data="false", developer_data="false")
        return ((body or {}).get("platforms") or {}).get(SOLANA) or None

    def wallet_balances(self, wallet):
        body = self.get("/onchain/wallets/" + wallet + "/balances", networks=SOLANA)
        return (body or {}).get("data", {}).get("attributes")
