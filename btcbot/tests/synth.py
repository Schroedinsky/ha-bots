"""Künstliche BTC-Kurse mit Zyklus (Bulle, Blase, Bär, Seitwärts) für Tests ohne Netz."""
import math, random
from datetime import datetime, timedelta, timezone

def make(days=2200, seed=7, start=20000.0):
    rnd = random.Random(seed)
    t0 = datetime(2021, 1, 1, tzinfo=timezone.utc)
    bars4, px = [], start
    for k in range(days * 6):
        d = k / 6
        cyc = (d % 1400) / 1400  # Zyklus ~ 4 Jahre
        drift = 0.0035 if cyc < 0.35 else (-0.0045 if cyc < 0.55 else (0.0 if cyc < 0.8 else 0.0012))
        vol = 0.012 if cyc < 0.55 else 0.008
        o = px
        px = max(100, px * math.exp(drift / 6 + vol * rnd.gauss(0, 1)))
        hi = max(o, px) * (1 + abs(rnd.gauss(0, vol / 2)))
        lo = min(o, px) * (1 - abs(rnd.gauss(0, vol / 2)))
        bars4.append({"t": (t0 + timedelta(hours=4 * k)).strftime("%Y-%m-%dT%H:%M:%SZ"), "o": o, "h": hi, "l": lo, "c": px, "v": 1})
    daily = []
    for i in range(0, len(bars4), 6):
        g = bars4[i:i + 6]
        daily.append({"t": g[0]["t"][:10] + "T00:00:00Z", "o": g[0]["o"], "h": max(b["h"] for b in g), "l": min(b["l"] for b in g), "c": g[-1]["c"], "v": 1})
    return daily, bars4
