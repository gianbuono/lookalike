"""Lookalike's database: one SQLite file (in production on the /data volume).

Holds the attack tracker's graph (twins, their targets, attempts, payments, funders, its work queue) and a
cache of CoinGecko responses and wallet scans, so nothing important lives only in memory and a restart loses
nothing. One connection shared by the app's threads behind a lock; WAL so reads don't block the tracker.
"""
import json
import os
import pathlib
import sqlite3
import threading
import time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, expires REAL NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS twins (
  address TEXT PRIMARY KEY, imitates TEXT, found TEXT, read_at REAL, newest TEXT, paid INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS twin_targets (twin TEXT, target TEXT, PRIMARY KEY (twin, target));
CREATE TABLE IF NOT EXISTS attempts (
  tx TEXT, target TEXT, twin TEXT, imitates TEXT, at TEXT, symbol TEXT, amount TEXT, delay_s REAL, seen TEXT,
  PRIMARY KEY (tx, target));
CREATE INDEX IF NOT EXISTS attempts_at ON attempts (at);
CREATE TABLE IF NOT EXISTS targets_done (address TEXT PRIMARY KEY, at TEXT);
CREATE TABLE IF NOT EXISTS queue (kind TEXT, address TEXT, added REAL, PRIMARY KEY (kind, address));
CREATE TABLE IF NOT EXISTS payments (
  tx TEXT PRIMARY KEY, at TEXT, victim TEXT, twin TEXT, imitates TEXT, token TEXT, symbol TEXT, amount TEXT,
  usd REAL, verified INTEGER DEFAULT 0, seen TEXT);
CREATE TABLE IF NOT EXISTS funders (address TEXT PRIMARY KEY, twin TEXT, tx TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS pending (tx TEXT PRIMARY KEY, body TEXT);
-- Anonymous daily totals (#31): event name and a count per UTC day. Never an address, an IP or a visitor id.
CREATE TABLE IF NOT EXISTS proofs (
    code TEXT PRIMARY KEY, expected TEXT, created REAL NOT NULL, expires REAL NOT NULL,
    address TEXT, signed_at REAL);
CREATE TABLE IF NOT EXISTS pay_requests (
    code TEXT PRIMARY KEY, address TEXT NOT NULL, amount TEXT NOT NULL, mint TEXT, symbol TEXT, label TEXT,
    note TEXT, reference TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, signed INTEGER DEFAULT 0,
    paid_tx TEXT, paid_by TEXT, paid_at REAL, checked REAL);
CREATE TABLE IF NOT EXISTS counters (day TEXT, name TEXT, n INTEGER DEFAULT 0, PRIMARY KEY (day, name));
"""


class DB:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            pathlib.Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            if self.path != ":memory:":
                self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.executescript(SCHEMA)

    # -- queries ------------------------------------------------------------------------------------------
    def run(self, sql, args=()):
        with self.lock:
            return self.conn.execute(sql, args)

    def many(self, sql, rows):
        with self.lock:
            self.conn.executemany(sql, rows)

    def all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
            return dict(r) if r else None

    def value(self, sql, args=()):
        with self.lock:
            r = self.conn.execute(sql, args).fetchone()
            return r[0] if r else None

    @contextmanager
    def tx(self):
        """A transaction, holding the lock: many writes, one commit."""
        with self.lock:
            self.conn.execute("BEGIN")
            try:
                yield self
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    # -- small key/value and cache ------------------------------------------------------------------------
    def meta_get(self, key, default=None):
        v = self.value("SELECT value FROM meta WHERE key=?", (key,))
        return default if v is None else json.loads(v)

    def meta_set(self, key, value):
        self.run("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, json.dumps(value)))

    def bump(self, name, n=1):
        """Add n to today's anonymous total for `name`."""
        day = time.strftime("%Y-%m-%d", time.gmtime())
        self.run("INSERT INTO counters (day, name, n) VALUES (?, ?, ?) "
                 "ON CONFLICT(day, name) DO UPDATE SET n = n + excluded.n", (day, name, int(n)))

    def counters(self, days=14):
        since = time.strftime("%Y-%m-%d", time.gmtime(time.time() - days * 86400))
        out = {}
        for r in self.all("SELECT day, name, n FROM counters WHERE day > ? ORDER BY day", (since,)):
            out.setdefault(r["day"], {})[r["name"]] = r["n"]
        return out

    def cache_get(self, key):
        r = self.one("SELECT expires, body FROM cache WHERE key=?", (key,))
        if r and r["expires"] > time.time():
            return json.loads(r["body"])
        return None

    def cache_put(self, key, ttl, value):
        self.run("INSERT OR REPLACE INTO cache (key, expires, body) VALUES (?, ?, ?)",
                 (key, time.time() + ttl, json.dumps(value)))
        if hash(key) % 50 == 0:      # now and then, drop what has expired
            self.run("DELETE FROM cache WHERE expires < ?", (time.time(),))


_db = None


def get():
    """The app's database, at LOOKALIKE_DB (default data/lookalike.db in the repo)."""
    global _db
    if _db is None:
        root = pathlib.Path(__file__).resolve().parent.parent
        _db = DB(os.environ.get("LOOKALIKE_DB", str(root / "data" / "lookalike.db")))
    return _db
