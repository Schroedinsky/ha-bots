"""ApeWisdom: Reddit-Erwähnungen der letzten 24 Std. im Vergleich zum Vortag (ohne Anmeldung).
Dient als Ersatz, solange keine Reddit-Zugangsdaten hinterlegt sind, und als Gegenprobe."""
from __future__ import annotations

import time


class ApeWisdom:
    name = "apewisdom"
    interval = 900

    def __init__(self, ctx):
        self.ctx = ctx

    async def run_once(self):
        c = self.ctx
        async with c.http.get("https://apewisdom.io/api/v1.0/filter/all-stocks/page/1") as r:
            r.raise_for_status()
            j = await r.json(content_type=None)
        hour = int(time.time() // 3600)
        new = 0
        snap = {}
        for x in j.get("results", [])[:100]:
            t = str(x.get("ticker", "")).upper()
            m, m24 = int(x.get("mentions") or 0), int(x.get("mentions_24h_ago") or 0)
            snap[t] = {"rank": int(x.get("rank") or 0), "mentions": m, "m24": m24, "rank24": x.get("rank_24h_ago"), "name": x.get("name", "")}
            ratio = (m + 1) / (m24 + 1)
            if m >= 15 and ratio >= 2:
                # ein Ereignis pro Ticker und Stunde, damit der Verlauf nachvollziehbar bleibt
                new += c.db.add_event(f"ape:{hour}:{t}", time.time(), t, "apewisdom", "mention_spike",
                                      min(3.0, ratio / 2), f"Reddit: {m} Erwähnungen in 24 Std. (davor {m24})",
                                      "https://apewisdom.io/", snap[t])
        c.db.set("apewisdom_snapshot", {"ts": time.time(), "rows": snap})
        return new
