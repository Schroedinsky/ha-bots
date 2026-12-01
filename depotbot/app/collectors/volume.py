"""Auffälliges Handelsvolumen: heutiges Volumen (hochgerechnet auf den ganzen Handelstag) gegenüber dem 20-Tage-Schnitt.

Geprüft werden nur Kandidaten, die bereits anderswo auffallen (Reddit, EDGAR, News), plus offene Positionen.
Die kostenlosen IEX-Daten bilden nur einen Teil des Gesamtmarkts ab; für das Verhältnis heute/Durchschnitt reicht das.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def session_fraction(now: datetime | None = None) -> float:
    n = (now or datetime.now(timezone.utc)).astimezone(NY)
    mins = (n.hour * 60 + n.minute) - (9 * 60 + 30)
    return max(0.05, min(1.0, mins / 390))


class Volume:
    name = "volume"
    interval = 600

    def __init__(self, ctx):
        self.ctx = ctx

    async def run_once(self):
        c = self.ctx
        if not c.broker or not c.market_open:
            return 0
        since = time.time() - 3 * 86400
        cands = {r["ticker"] for r in c.db.q("SELECT DISTINCT ticker FROM events WHERE ts>=? AND source!='volume'", (since,))}
        cands |= {p["symbol"] for p in c.positions}
        cands = sorted(t for t in cands if t.isalpha())[:150]
        if not cands:
            return 0
        bars = await c.broker.daily_bars(cands, days=30)
        snaps = await c.broker.snapshots(cands)
        frac = session_fraction()
        hour = int(time.time() // 3600)
        stats = c.db.get("volstats", {})
        new = 0
        for t in cands:
            b = bars.get(t) or []
            sn = snaps.get(t) or {}
            today = (sn.get("dailyBar") or {})
            if len(b) < 10 or not today:
                continue
            hist = [x for x in b if x["t"][:10] != today.get("t", "")[:10]][-20:]
            avg = sum(x["v"] for x in hist) / len(hist)
            if avg <= 0:
                continue
            rvol = (today.get("v", 0) / frac) / avg
            close5 = hist[-5]["c"] if len(hist) >= 5 else hist[0]["c"]
            px = (sn.get("latestTrade") or {}).get("p") or today.get("c")
            run5 = (px / close5 - 1) * 100 if close5 else 0
            stats[t] = {"rvol": round(rvol, 2), "run5": round(run5, 1), "price": px, "avg_vol_iex": int(avg), "ts": time.time()}
            if rvol >= 2:
                new += c.db.add_event(f"vol:{hour}:{t}", time.time(), t, "volume", "unusual_volume", min(3.0, rvol / 2),
                                      f"Volumen {rvol:.1f}× über dem Schnitt (Kurs {run5:+.1f} % in 5 Tagen)", "",
                                      stats[t])
        c.db.set("volstats", stats)
        return new
