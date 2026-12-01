"""SQLite-Ablage: Rohsignale, Kandidaten, Freigaben, Trades und ein Protokoll aller Entscheidungen."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS events(
  id TEXT PRIMARY KEY,           -- eindeutige Quelle-ID (z. B. reddit:t3_abc, edgar:0001-..)
  ts REAL NOT NULL,              -- Zeitpunkt des Ereignisses (Unix)
  ticker TEXT NOT NULL,
  source TEXT NOT NULL,          -- reddit | apewisdom | edgar_13d | edgar_form4 | edgar_8k | news | volume | claude
  kind TEXT NOT NULL,            -- mention | rumor | confirmed | insider_buy | stake | unusual_volume | ...
  weight REAL DEFAULT 1,
  title TEXT, url TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS ev_ticker_ts ON events(ticker, ts);
CREATE INDEX IF NOT EXISTS ev_ts ON events(ts);
CREATE TABLE IF NOT EXISTS scores(
  ticker TEXT PRIMARY KEY, ts REAL, score REAL, state TEXT, types INTEGER, parts TEXT, ai TEXT
);
CREATE TABLE IF NOT EXISTS approvals(
  id TEXT PRIMARY KEY, ts REAL, ticker TEXT, side TEXT, qty REAL, limit_price REAL,
  reason TEXT, status TEXT, decided_ts REAL, data TEXT
);
CREATE TABLE IF NOT EXISTS trades(
  id TEXT PRIMARY KEY, ts REAL, ticker TEXT, side TEXT, qty REAL, price REAL,
  order_id TEXT, reason TEXT, data TEXT
);
CREATE TABLE IF NOT EXISTS positions_meta(
  ticker TEXT PRIMARY KEY, entry_ts REAL, entry_price REAL, high_price REAL, score REAL, reason TEXT
);
CREATE TABLE IF NOT EXISTS log(
  ts REAL, level TEXT, msg TEXT
);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, path: Path):
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        self.con.commit()

    # --- Ereignisse
    def add_event(self, id, ts, ticker, source, kind, weight=1.0, title="", url="", data=None) -> bool:
        cur = self.con.execute(
            "INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?,?,?)",
            (id, ts, ticker.upper(), source, kind, weight, title[:500], url, json.dumps(data or {})),
        )
        self.con.commit()
        return cur.rowcount > 0

    def events_since(self, since: float, ticker: str | None = None):
        if ticker:
            return self.con.execute("SELECT * FROM events WHERE ts>=? AND ticker=? ORDER BY ts DESC", (since, ticker)).fetchall()
        return self.con.execute("SELECT * FROM events WHERE ts>=? ORDER BY ts DESC", (since,)).fetchall()

    def prune(self, days=60):
        self.con.execute("DELETE FROM events WHERE ts<?", (time.time() - days * 86400,))
        self.con.execute("DELETE FROM log WHERE ts<?", (time.time() - 30 * 86400,))
        self.con.commit()

    # --- Key/Value (Not-Aus, Zähler, Merker)
    def get(self, k, default=None):
        r = self.con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def set(self, k, v):
        self.con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v)))
        self.con.commit()

    # --- Protokoll
    def log(self, msg, level="info"):
        self.con.execute("INSERT INTO log VALUES(?,?,?)", (time.time(), level, msg))
        self.con.commit()
        print(f"[{level}] {msg}", flush=True)

    def recent_log(self, n=80):
        return [dict(r) for r in self.con.execute("SELECT * FROM log ORDER BY ts DESC LIMIT ?", (n,))]

    def q(self, sql, args=()):
        return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def x(self, sql, args=()):
        self.con.execute(sql, args)
        self.con.commit()
