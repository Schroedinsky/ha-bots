"""SQLite-Ablage: Trades, Merker (Töpfe, Zustände, Backtest) und Protokoll."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades(
  id TEXT PRIMARY KEY, ts REAL, model TEXT, side TEXT, qty REAL, price REAL, usd REAL,
  order_id TEXT, reason TEXT, pnl_usd REAL, data TEXT
);
CREATE TABLE IF NOT EXISTS equity(ts REAL PRIMARY KEY, total REAL, cycle REAL, swing REAL, price REAL);
CREATE TABLE IF NOT EXISTS log(ts REAL, level TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


class DB:
    def __init__(self, path: Path):
        self.con = sqlite3.connect(path, check_same_thread=False)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        self.con.commit()

    def get(self, k, default=None):
        r = self.con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def set(self, k, v):
        self.con.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v)))
        self.con.commit()

    def log(self, msg, level="info"):
        self.con.execute("INSERT INTO log VALUES(?,?,?)", (time.time(), level, msg))
        self.con.commit()
        print(f"[{level}] {msg}", flush=True)

    def recent_log(self, n=120):
        return [dict(r) for r in self.con.execute("SELECT * FROM log ORDER BY ts DESC LIMIT ?", (n,))]

    def add_trade(self, **t):
        self.con.execute("INSERT OR REPLACE INTO trades VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         (t["id"], t.get("ts", time.time()), t["model"], t["side"], t["qty"], t["price"], t["usd"],
                          t.get("order_id"), t.get("reason", ""), t.get("pnl_usd"), json.dumps(t.get("data") or {})))
        self.con.commit()

    def add_equity(self, total, cycle, swing, price):
        self.con.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?,?,?)", (time.time(), total, cycle, swing, price))
        self.con.commit()

    def prune(self):
        self.con.execute("DELETE FROM log WHERE ts<?", (time.time() - 30 * 86400,))
        self.con.commit()

    def q(self, sql, args=()):
        return [dict(r) for r in self.con.execute(sql, args).fetchall()]
