"""Reddit: neue Beiträge und Kommentare aus Börsen-Subreddits über die offizielle API (App-Zugang ohne Benutzerlogin).

Ohne Reddit-Zugangsdaten springt ApeWisdom (nur Erwähnungszahlen) ein.
"""
from __future__ import annotations

import base64
import time

from ..textsignals import forum_rumor, sentiment

SUBS = ["wallstreetbets", "stocks", "investing", "options", "StockMarket", "pennystocks", "smallstreetbets",
        "Wallstreetbetsger", "mauerstrassenwetten", "SecurityAnalysis", "ValueInvesting"]


class Reddit:
    name = "reddit"
    interval = 300

    def __init__(self, ctx):
        self.ctx = ctx
        self.token = None
        self.token_exp = 0

    @property
    def ua(self):
        u = self.ctx.settings.reddit_username or "depotbot"
        return f"python:depotbot:1.0 (by /u/{u})"

    async def _auth(self):
        if self.token and time.time() < self.token_exp - 60:
            return
        s = self.ctx.settings
        basic = base64.b64encode(f"{s.reddit_client_id}:{s.reddit_client_secret}".encode()).decode()
        async with self.ctx.http.post("https://www.reddit.com/api/v1/access_token",
                                      data={"grant_type": "client_credentials"},
                                      headers={"Authorization": f"Basic {basic}", "User-Agent": self.ua}) as r:
            j = await r.json(content_type=None)
            if r.status != 200 or "access_token" not in j:
                raise RuntimeError(f"Reddit-Anmeldung fehlgeschlagen ({r.status}): {j}")
            self.token = j["access_token"]; self.token_exp = time.time() + int(j.get("expires_in", 3600))

    async def _listing(self, path):
        await self._auth()
        async with self.ctx.http.get(f"https://oauth.reddit.com{path}",
                                     headers={"Authorization": f"Bearer {self.token}", "User-Agent": self.ua}) as r:
            if r.status == 429:
                raise RuntimeError("Reddit-Limit erreicht")
            r.raise_for_status()
            j = await r.json(content_type=None)
        return [c["data"] for c in j.get("data", {}).get("children", [])]

    def ingest(self, item: dict, sub: str, is_comment: bool) -> int:
        c = self.ctx
        text = (item.get("title", "") + "\n" + (item.get("selftext") or item.get("body") or ""))[:6000]
        tickers = c.tickers.extract(text)
        if not tickers or len(tickers) > 6:  # Sammelposts mit vielen Tickern sind kein Signal
            return 0
        rumor = forum_rumor(text)
        senti = sentiment(text)
        ups = int(item.get("score") or item.get("ups") or 0)
        # Gewicht: Beiträge mehr als Kommentare, beliebte mehr als unbeachtete
        w = (2.0 if not is_comment else 1.0) * (1 + min(ups, 500) / 100)
        link = "https://www.reddit.com" + (item.get("permalink") or "")
        n = 0
        for t in tickers:
            n += c.db.add_event(f"reddit:{item['name']}:{t}", float(item.get("created_utc") or time.time()), t, "reddit",
                                "rumor_post" if rumor else "mention", w,
                                (item.get("title") or (item.get("body") or "")[:160]).strip(), link,
                                {"sub": sub, "ups": ups, "sent": senti, "comment": is_comment, "excerpt": text[:600]})
        return n

    async def run_once(self):
        new = 0
        for sub in SUBS:
            for it in await self._listing(f"/r/{sub}/new?limit=100&raw_json=1"):
                new += self.ingest(it, sub, False)
            for it in await self._listing(f"/r/{sub}/comments?limit=100&raw_json=1"):
                new += self.ingest(it, sub, True)
        return new
