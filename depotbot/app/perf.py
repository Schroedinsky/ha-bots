"""Erfolgskontrolle: Welche Signalquelle bringt wirklich etwas?

Für jeden Kauf des Bots wird das Ergebnis ermittelt:
  - Einstieg: ausgeführter Kurs der Kauforder bei Alpaca
  - Ausstieg: Stop-Loss/Gewinnziel beim Broker (Bracket-Teilorder), sonst ein Verkauf durch den Bot, sonst offen (aktueller Kurs)
  - Vergleich: S&P 500 (SPY) im selben Zeitraum
Gruppiert nach den Signaltypen, die beim Kauf beteiligt waren (Reddit, News, SEC, Volumen, Gerüchte-Radar),
außerdem Momentum, Watchlist/Sektor-Bonus und alle zusammen.
"""
from __future__ import annotations

import json
import time

LABELS = {"social": "Reddit", "filing": "SEC-Meldung", "news": "News-Gerücht", "volume": "Volumen", "claude": "Gerüchte-Radar",
          "politik": "Trump", "momentum": "🚀 Momentum", "bonus": "mit Trend-Bonus", "alle": "Alle Käufe"}


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def exit_from_order(o: dict) -> tuple[float | None, str | None]:
    """Ausgeführter Ausstieg aus den Bracket-Teilorders (Gewinnziel oder Stop)."""
    for leg in o.get("legs") or []:
        if leg.get("status") == "filled" and leg.get("side") == "sell":
            return _f(leg.get("filled_avg_price")), leg.get("filled_at")
    return None, None


def spy_close_on(spy: list, iso_ts: str | None) -> float | None:
    """Schlusskurs von SPY am Tag des Zeitstempels (oder dem letzten Handelstag davor)."""
    if not spy:
        return None
    if not iso_ts:
        return spy[-1]["c"]
    day = iso_ts[:10]
    best = None
    for b in spy:
        if b["t"][:10] <= day:
            best = b["c"]
    return best or spy[0]["c"]


def summarize(rows: list[dict]) -> list[dict]:
    groups: dict[str, list] = {}
    for r in rows:
        keys = ["alle"] + [k for k, v in (r.get("parts") or {}).items() if v and v > 0]
        if r.get("momentum"):
            keys.append("momentum")
        if r.get("bonus"):
            keys.append("bonus")
        for k in keys:
            groups.setdefault(k, []).append(r)
    out = []
    for k, rs in groups.items():
        closed = [r for r in rs if not r["open"]]
        wins = [r for r in closed if r["pct"] > 0]
        vs = [r["vs_spy"] for r in rs if r.get("vs_spy") is not None]
        out.append({
            "key": k, "name": LABELS.get(k, k), "trades": len(rs), "closed": len(closed),
            "hit_rate": round(100 * len(wins) / len(closed)) if closed else None,
            "avg_pct": round(sum(r["pct"] for r in rs) / len(rs), 2),
            "avg_win": round(sum(r["pct"] for r in wins) / len(wins), 2) if wins else None,
            "avg_loss": round(sum(r["pct"] for r in closed if r["pct"] <= 0) / max(1, len(closed) - len(wins)), 2) if len(closed) > len(wins) else None,
            "pl_usd": round(sum(r["pl"] for r in rs), 2),
            "avg_vs_spy": round(sum(vs) / len(vs), 2) if vs else None,
        })
    order = ["alle", "momentum", "bonus", "politik", "social", "news", "filing", "volume", "claude"]
    return sorted(out, key=lambda x: order.index(x["key"]) if x["key"] in order else 99)


async def compute(ctx, force=False) -> dict:
    db = ctx.db
    cached = db.get("perf_cache")
    if cached and not force and time.time() - cached.get("ts", 0) < 600:
        return cached
    if not ctx.broker:
        return {"ts": time.time(), "rows": [], "groups": []}
    buys = db.q("SELECT * FROM trades WHERE side='buy' AND order_id!='' ORDER BY ts")
    sells = db.q("SELECT * FROM trades WHERE side='sell' ORDER BY ts")
    pos = {p["symbol"]: p for p in ctx.positions}
    try:
        spy = (await ctx.broker.daily_bars(["SPY"], days=200)).get("SPY", [])
    except Exception:
        spy = []
    rows = []
    for b in buys:
        key = "order:" + b["order_id"]
        o = db.get(key)
        if not o:
            try:
                o = await ctx.broker._req("GET", f"{ctx.broker.base}/v2/orders/{b['order_id']}", params={"nested": "true"})
            except Exception:
                continue
            if o.get("status") in ("canceled", "expired", "rejected") or (exit_from_order(o)[0] is not None):
                db.set(key, o)  # endgültig, nicht erneut abfragen
        if o.get("status") not in ("filled", "partially_filled") and not _f(o.get("filled_qty")):
            continue
        entry = _f(o.get("filled_avg_price")) or b["price"]
        qty = _f(o.get("filled_qty")) or b["qty"]
        ex, ex_at = exit_from_order(o)
        open_ = False
        if ex is None:
            s = next((x for x in sells if x["ticker"] == b["ticker"] and x["ts"] > b["ts"]), None)
            if s:
                ex, ex_at = s["price"], time.strftime("%Y-%m-%d", time.gmtime(s["ts"]))
            elif b["ticker"] in pos:
                ex, open_ = _f(pos[b["ticker"]].get("current_price")), True
        if not ex:
            continue
        meta = json.loads(b.get("data") or "{}")
        pct = (ex / entry - 1) * 100
        s0 = spy_close_on(spy, o.get("filled_at"))
        s1 = spy_close_on(spy, None if open_ else ex_at)
        vs = pct - (s1 / s0 - 1) * 100 if s0 and s1 else None
        rows.append({"ticker": b["ticker"], "ts": b["ts"], "entry": entry, "exit": ex, "qty": qty, "open": open_,
                     "pct": round(pct, 2), "pl": round((ex - entry) * qty, 2), "vs_spy": round(vs, 2) if vs is not None else None,
                     "parts": meta.get("parts") or {}, "momentum": meta.get("momentum"), "bonus": meta.get("bonus"),
                     "regime": meta.get("regime")})
    out = {"ts": time.time(), "rows": rows[::-1], "groups": summarize(rows)}
    db.set("perf_cache", out)
    return out
