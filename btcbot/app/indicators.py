"""Technische Kennzahlen ohne Zusatzbibliotheken. Jede Funktion liefert eine Liste gleicher Länge,
fehlende Werte am Anfang sind None. Gleich für Backtest und Live-Betrieb."""
from __future__ import annotations

import math


def sma(xs, n):
    out, s = [None] * len(xs), 0.0
    for i, x in enumerate(xs):
        s += x
        if i >= n:
            s -= xs[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(xs, n):
    out, k, e = [None] * len(xs), 2 / (n + 1), None
    for i, x in enumerate(xs):
        if i == n - 1:
            e = sum(xs[:n]) / n
        elif i >= n:
            e = x * k + e * (1 - k)
        out[i] = e
    return out


def stdev(xs, n):
    out = [None] * len(xs)
    for i in range(n - 1, len(xs)):
        w = xs[i - n + 1:i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((v - m) ** 2 for v in w) / n)
    return out


def true_range(h, l, c):
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]


def wilder(xs, n):
    """Geglätteter Durchschnitt nach Wilder (für ATR, RSI, ADX)."""
    out, v = [None] * len(xs), None
    for i, x in enumerate(xs):
        if x is None:
            continue
        if v is None:
            start = next((j for j in range(len(xs)) if xs[j] is not None), 0)
            if i - start == n - 1:
                v = sum(xs[start:i + 1]) / n
                out[i] = v
            continue
        v = (v * (n - 1) + x) / n
        out[i] = v
    return out


def atr(h, l, c, n=14):
    return wilder(true_range(h, l, c), n)


def rsi(c, n=14):
    gains = [None] + [max(c[i] - c[i - 1], 0) for i in range(1, len(c))]
    losses = [None] + [max(c[i - 1] - c[i], 0) for i in range(1, len(c))]
    ag, al = wilder(gains, n), wilder(losses, n)
    out = [None] * len(c)
    for i in range(len(c)):
        if ag[i] is not None and al[i] is not None:
            out[i] = 100.0 if al[i] == 0 else 100 - 100 / (1 + ag[i] / al[i])
    return out


def adx(h, l, c, n=14):
    up = [None] + [h[i] - h[i - 1] for i in range(1, len(c))]
    dn = [None] + [l[i - 1] - l[i] for i in range(1, len(c))]
    pdm = [None] + [up[i] if up[i] > dn[i] and up[i] > 0 else 0.0 for i in range(1, len(c))]
    mdm = [None] + [dn[i] if dn[i] > up[i] and dn[i] > 0 else 0.0 for i in range(1, len(c))]
    tr = [None] + true_range(h, l, c)[1:]
    atr_, sp, sm = wilder(tr, n), wilder(pdm, n), wilder(mdm, n)
    dx = [None] * len(c)
    for i in range(len(c)):
        if atr_[i]:
            pdi, mdi = 100 * sp[i] / atr_[i], 100 * sm[i] / atr_[i]
            dx[i] = 0.0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi)
    return wilder(dx, n)


def rolling_max(xs, n):
    return [max(xs[i - n + 1:i + 1]) if i >= n - 1 else None for i in range(len(xs))]


def rolling_min(xs, n):
    return [min(xs[i - n + 1:i + 1]) if i >= n - 1 else None for i in range(len(xs))]


def rolling_median(xs, n):
    out = [None] * len(xs)
    for i in range(n - 1, len(xs)):
        w = sorted(v for v in xs[i - n + 1:i + 1] if v is not None)
        if len(w) >= n // 2:
            out[i] = w[len(w) // 2]
    return out


def bars_to_cols(bars):
    """Alpaca-Kerzen [{t,o,h,l,c,v}] → Spalten."""
    return {k: [b[k] for b in bars] for k in ("t", "o", "h", "l", "c")}
