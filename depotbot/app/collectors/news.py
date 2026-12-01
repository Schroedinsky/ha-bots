"""Nachrichten (Alpaca/Benzinga): erkennt Gerüchte-Formulierungen und bestätigte Deals bzw. gute Nachrichten."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..textsignals import classify_headline


class News:
    name = "news"
    interval = 120

    def __init__(self, ctx):
        self.ctx = ctx

    async def run_once(self):
        c = self.ctx
        if not c.broker:
            return 0
        since = (datetime.now(timezone.utc) - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        items = await c.broker.news(since_iso=since, limit=50)
        new = 0
        for n in items:
            head = n.get("headline", "")
            kind = classify_headline(head + " " + (n.get("summary") or ""))
            syms = [s for s in (n.get("symbols") or []) if c.tickers.known(s)]
            if not syms or len(syms) > 4:
                continue
            ts = datetime.fromisoformat(n["created_at"].replace("Z", "+00:00")).timestamp()
            for s in syms:
                new += c.db.add_event(f"news:{n['id']}:{s}", ts, s, "news", kind or "headline",
                                      1.0 if kind else 0.2, head, n.get("url", ""),
                                      {"source": n.get("source"), "summary": (n.get("summary") or "")[:400]})
        return new
