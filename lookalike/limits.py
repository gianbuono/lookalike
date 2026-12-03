"""Rate limits for a public deployment, so the shared CoinGecko key can't be drained.

Two layers:
- Per visitor: a sliding window of requests to the API per IP (default 60 per 10 minutes).
- Daily budget: once the app has made `daily_budget` CoinGecko calls today (UTC), API requests that would
  call CoinGecko more are refused until tomorrow. Cached answers keep flowing.
"""
import os
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone


class RateLimiter:
    def __init__(self, per_ip=None, window_s=None, daily_budget=None, clock=time.time):
        self.per_ip = int(per_ip or os.environ.get("RATE_PER_IP", 60))
        self.window_s = int(window_s or os.environ.get("RATE_WINDOW_S", 600))
        self.daily_budget = int(daily_budget or os.environ.get("COINGECKO_DAILY_BUDGET", 12000))
        self.clock = clock
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()
        self._day = None
        self._day_start_calls = 0

    def allow(self, ip):
        """True if this visitor may make another API request now."""
        now = self.clock()
        with self._lock:
            q = self._hits[ip]
            while q and q[0] <= now - self.window_s:
                q.popleft()
            if len(q) >= self.per_ip:
                return False
            q.append(now)
            if len(self._hits) > 50_000:      # forget idle visitors
                for k in [k for k, v in self._hits.items() if not v or v[-1] <= now - self.window_s][:10_000]:
                    del self._hits[k]
            return True

    def prune(self):
        """Forget every visitor with no request inside the window (run on a timer: IPs never linger in memory)."""
        now = self.clock()
        with self._lock:
            for k in [k for k, v in self._hits.items() if not v or v[-1] <= now - self.window_s]:
                del self._hits[k]

    def retry_after(self, ip):
        q = self._hits.get(ip)
        return int(max(1, q[0] + self.window_s - self.clock())) if q else 1

    def budget_left(self, calls_total):
        """CoinGecko calls left today, given the client's running total."""
        day = datetime.fromtimestamp(self.clock(), timezone.utc).date()
        with self._lock:
            if day != self._day:
                self._day, self._day_start_calls = day, calls_total
            return self.daily_budget - (calls_total - self._day_start_calls)


def client_ip(headers, peer):
    """The visitor's IP. Behind our reverse proxy the first X-Forwarded-For entry is the client."""
    xff = headers.get("x-forwarded-for")
    return xff.split(",")[0].strip() if xff else peer
