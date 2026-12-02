"""Marktumfeld und Trends: S&P-500-Lage, Sektor-Stärke, Zahlen-Termine, Branchen und Watchlist.

- Marktfilter: SPY über/unter seinem 20-Tage-Schnitt, Tagesveränderung. Bei Abverkauf keine Käufe, im schwachen Markt halbe Größe.
- Sektor-Trend: Sektor-ETFs (XLK, XLF …, SMH für Halbleiter) gegenüber SPY über 20 Handelstage. Stärkste 3 bekommen einen Bonus,
  schwächste 3 einen Abzug. Welche Aktie zu welchem Sektor gehört, kommt aus dem Nasdaq-Aktienverzeichnis (einmal pro Woche).
- Zahlen-Termine: Nasdaq-Kalender für die nächsten Handelstage. Vor Quartalszahlen wird nicht neu gekauft.
- Watchlist: deine Depotwerte und Themen. Treffer bekommen einen Bonus, Aktien aus derselben Branche den halben Bonus.
Fällt eine Quelle aus, bleibt der jeweilige Teil einfach wirkungslos; der Bot läuft weiter.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
SECTOR_ETF = {
    "Technology": "XLK", "Finance": "XLF", "Energy": "XLE", "Health Care": "XLV",
    "Consumer Discretionary": "XLY", "Consumer Staples": "XLP", "Industrials": "XLI",
    "Basic Materials": "XLB", "Utilities": "XLU", "Real Estate": "XLRE", "Telecommunications": "XLC",
}
ETF_NAME = {"XLK": "Technologie", "XLF": "Finanzen", "XLE": "Energie", "XLV": "Gesundheit", "XLY": "Zykl. Konsum",
            "XLP": "Basiskonsum", "XLI": "Industrie", "XLB": "Rohstoffe", "XLU": "Versorger", "XLRE": "Immobilien",
            "XLC": "Kommunikation", "SMH": "Halbleiter"}
NASDAQ_H = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 Safari/605.1.15",
            "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}


def etf_for(sector: str | None, industry: str | None) -> str | None:
    if industry and "semiconductor" in industry.lower():
        return "SMH"
    return SECTOR_ETF.get(sector or "")


def regime_from(spy_bars: list, spy_last: float | None, spy_prev: float | None, selloff_pct: float) -> dict:
    """Marktlage aus SPY-Tageskerzen: gut | schwach | abverkauf."""
    closes = [b["c"] for b in spy_bars][-20:]
    if len(closes) < 15 or not spy_last:
        return {"state": "unbekannt", "factor": 1.0, "text": "keine SPY-Daten"}
    sma = sum(closes) / len(closes)
    day = (spy_last / spy_prev - 1) * 100 if spy_prev else 0.0
    if day <= -abs(selloff_pct):
        return {"state": "abverkauf", "factor": 0.0, "sma20": round(sma, 2), "day": round(day, 2), "price": spy_last,
                "text": f"S&P 500 heute {day:+.1f} %: keine neuen Käufe"}
    if spy_last < sma:
        return {"state": "schwach", "factor": 0.5, "sma20": round(sma, 2), "day": round(day, 2), "price": spy_last,
                "text": f"S&P 500 unter 20-Tage-Schnitt ({spy_last:.0f} < {sma:.0f}): halbe Positionen, kein Momentum"}
    return {"state": "gut", "factor": 1.0, "sma20": round(sma, 2), "day": round(day, 2), "price": spy_last,
            "text": f"S&P 500 über 20-Tage-Schnitt ({spy_last:.0f} > {sma:.0f}), heute {day:+.1f} %"}


def rank_sectors(bars: dict, n_days: int = 20) -> list[dict]:
    """Sektor-ETFs nach 20-Tage-Rendite minus SPY sortiert (stärkster zuerst)."""
    def ret(sym):
        b = bars.get(sym) or []
        if len(b) < n_days + 1:
            return None
        return (b[-1]["c"] / b[-1 - n_days]["c"] - 1) * 100
    spy = ret("SPY")
    if spy is None:
        return []
    out = []
    for etf, name in ETF_NAME.items():
        r = ret(etf)
        if r is not None:
            out.append({"etf": etf, "name": name, "ret20": round(r, 1), "vs_spy": round(r - spy, 1)})
    return sorted(out, key=lambda x: -x["vs_spy"])


def next_business_days(n: int, start: date | None = None) -> list[date]:
    d = start or datetime.now(NY).date()
    out = []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def watch_set(raw: str) -> set[str]:
    return {t.strip().upper() for t in (raw or "").replace(";", ",").split(",") if t.strip()}


class Market:
    """Hält Marktlage, Sektoren, Zahlen-Termine und Branchen aktuell und berechnet den Trend-Bonus je Aktie."""
    name = "markt"
    interval = 600

    def __init__(self, ctx):
        self.ctx = ctx

    # ---------- Daten holen
    async def _nasdaq(self, url, params=None):
        async with self.ctx.http.get(url, params=params, headers=NASDAQ_H) as r:
            if r.status >= 400:
                raise RuntimeError(f"Nasdaq {r.status}")
            return await r.json(content_type=None)

    async def _sector_map(self):
        db = self.ctx.db
        cached = db.get("sector_map") or {}
        if cached and time.time() - cached.get("ts", 0) < 7 * 86400:
            return
        try:
            j = await self._nasdaq("https://api.nasdaq.com/api/screener/stocks", {"tableonly": "true", "limit": "10000", "download": "true"})
            rows = ((j or {}).get("data") or {}).get("rows") or []
            m = {r["symbol"].strip().upper(): [r.get("sector") or "", r.get("industry") or ""] for r in rows if r.get("symbol")}
            if len(m) > 1000:
                db.set("sector_map", {"ts": time.time(), "map": m})
                db.log(f"Branchenverzeichnis geladen: {len(m)} Aktien")
        except Exception as e:
            if not cached:
                db.log(f"Branchenverzeichnis nicht erreichbar ({e}), Sektor-Trend vorerst aus", "warn")

    async def _earnings(self):
        db = self.ctx.db
        s = self.ctx.settings
        days = int(s.raw.get("earnings_block_days", 2) or 0)
        today = datetime.now(NY).date().isoformat()
        cached = db.get("earnings") or {}
        if days <= 0 or cached.get("day") == today:
            return
        out, ok = {}, False
        for d in next_business_days(days + 1):
            try:
                j = await self._nasdaq("https://api.nasdaq.com/api/calendar/earnings", {"date": d.isoformat()})
                ok = True
                for r in (((j or {}).get("data") or {}).get("rows") or []):
                    sym = (r.get("symbol") or "").strip().upper()
                    if sym:
                        out.setdefault(sym, d.isoformat())
            except Exception as e:
                db.log(f"Zahlen-Kalender {d}: {e}", "warn")
        if ok:
            db.set("earnings", {"day": today, "dates": out})
            db.log(f"Zahlen-Kalender geladen: {len(out)} Termine in den nächsten {days + 1} Handelstagen")

    async def run_once(self):
        c = self.ctx
        if not c.broker:
            return 0
        await self._sector_map()
        await self._earnings()
        syms = ["SPY"] + list(ETF_NAME)
        bars = await c.broker.daily_bars(syms, days=40)
        snap = (await c.broker.snapshots(["SPY"])).get("SPY") or {}
        today = (snap.get("dailyBar") or {})
        last = (snap.get("latestTrade") or {}).get("p") or today.get("c")
        prev = (snap.get("prevDailyBar") or {}).get("c")
        spy_hist = [b for b in bars.get("SPY", []) if b["t"][:10] != today.get("t", "")[:10]]
        reg = regime_from(spy_hist, last, prev, float(c.settings.raw.get("market_selloff_pct", 2.0)))
        sectors = rank_sectors(bars)
        old = c.db.get("market") or {}
        c.db.set("market", {"ts": time.time(), "regime": reg, "sectors": sectors})
        if old.get("regime", {}).get("state") != reg["state"]:
            c.db.log(f"Marktlage: {reg['text']}")
        return 0

    # ---------- Auswertung für den Handel
    def info(self, t: str) -> dict:
        """Branche, Sektor-ETF, Zahlen-Termin und Bonus für eine Aktie."""
        c = self.ctx
        s = c.settings
        raw = s.raw
        smap = (c.db.get("sector_map") or {}).get("map") or {}
        sector, industry = (smap.get(t) or ["", ""])
        etf = etf_for(sector, industry)
        bonus, why = 0.0, []
        wl = watch_set(raw.get("watchlist", ""))
        wb = float(raw.get("watchlist_bonus", 5) or 0)
        if t in wl:
            bonus += wb; why.append(f"Watchlist +{wb:g}")
        elif industry and wb and any((smap.get(w) or ["", ""])[1] == industry for w in wl):
            bonus += wb / 2; why.append(f"Branche wie Watchlist +{wb / 2:g}")
        sb = float(raw.get("sector_bonus", 5) or 0)
        sectors = (c.db.get("market") or {}).get("sectors") or []
        if etf and sb and len(sectors) >= 6:
            order = [x["etf"] for x in sectors]
            if etf in order[:3]:
                bonus += sb; why.append(f"starker Sektor {ETF_NAME[etf]} +{sb:g}")
            elif etf in order[-3:]:
                bonus -= sb; why.append(f"schwacher Sektor {ETF_NAME[etf]} −{sb:g}")
        tb = float(raw.get("trump_sector_bonus", 10) or 0)
        if etf and tb:
            from .collectors.trump import sector_effect
            eff, txt = sector_effect(c.db, etf)
            if abs(eff) >= 0.3:
                pts = round(eff / 3 * tb, 1)
                bonus += pts; why.append(f"Trump {ETF_NAME[etf]} {pts:+g}")
        er = ((c.db.get("earnings") or {}).get("dates") or {}).get(t)
        return {"sector": sector, "industry": industry, "etf": etf, "bonus": bonus, "bonus_why": ", ".join(why), "earnings": er}

    def regime(self) -> dict:
        if not self.ctx.settings.raw.get("market_filter", True):
            return {"state": "aus", "factor": 1.0, "text": "Marktfilter aus"}
        m = self.ctx.db.get("market") or {}
        reg = m.get("regime")
        if not reg or time.time() - m.get("ts", 0) > 3 * 3600:
            reg = {"state": "unbekannt", "factor": 1.0, "text": "Marktlage noch nicht geladen"}
        w = self.ctx.db.get("trump_market_warning")
        if w and reg["factor"] >= 1 and datetime.fromtimestamp(w["ts"], NY).date() == datetime.now(NY).date():
            reg = dict(reg, state="schwach", factor=0.5, text=f"Trump-Warnung heute: {w['text'][:120]} – halbe Positionen, kein Momentum")
        return reg
